#!/usr/bin/env node
// tho315-replay-harness.mjs — THO-315 replay proof: doctor canonical-key repair must end FK-clean.
//
// WHAT THIS PROVES
//   Reproduces the exact defect surface with a real SQLite database built from the
//   shipped session schema shape (session_nodes -> session_windows /
//   session_pending_inputs / session_progress_cards, all ON DELETE CASCADE), then
//   replays `deleteSessionEntryRows(..., { deleteOwnedWindows: true })` as the
//   installed build emits it, and runs `PRAGMA foreign_key_check`.
//
//   BASELINE (RED)  — pristine 2026.9.3 sequence: artifact sweep then node delete,
//                     no window cleanup => orphaned session_windows => violations > 0.
//   PATCHED (GREEN) — THO-315 sequence: window cleanup before node delete => 0.
//
//   The two sequences are the literal statement order of the shipped function and of
//   the overlay-applied function; they are not a simulation of unrelated behaviour.
//
// Usage:
//   node scripts/tho315/tho315-replay-harness.mjs            # compare RED vs GREEN
//   node scripts/tho315/tho315-replay-harness.mjs --json     # machine-readable
//
// Uses node:sqlite (built into Node 22+, host runs Node 24). No external deps.
// P0: no secrets, no PII, temp DBs only, cleaned up on exit.

import { DatabaseSync } from "node:sqlite";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const SCHEMA = `
CREATE TABLE session_nodes (
  session_key TEXT NOT NULL PRIMARY KEY,
  current_session_id TEXT NOT NULL
);
CREATE TABLE session_windows (
  session_id TEXT NOT NULL PRIMARY KEY,
  session_key TEXT NOT NULL,
  FOREIGN KEY (session_key) REFERENCES session_nodes(session_key) ON DELETE CASCADE
);
CREATE TABLE session_pending_inputs (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  session_key TEXT NOT NULL,
  FOREIGN KEY (session_key) REFERENCES session_nodes(session_key) ON DELETE CASCADE
);
CREATE TABLE session_progress_cards (
  session_key TEXT NOT NULL PRIMARY KEY,
  FOREIGN KEY (session_key) REFERENCES session_nodes(session_key) ON DELETE CASCADE
);
CREATE TABLE session_participants (
  session_key TEXT NOT NULL,
  actor_id TEXT NOT NULL,
  PRIMARY KEY (session_key, actor_id),
  FOREIGN KEY (session_key) REFERENCES session_nodes(session_key) ON DELETE CASCADE
);
`;

// Two canonical-key groups:
//   alias A  -> agent:main:old  (loses the canonical race; its node is removed)
//   winner W -> agent:main:new  (survives; nothing of A is rehomed onto it)
const ALIAS = "agent:main:old";
const WINNER = "agent:main:new";

function seed(db) {
  db.exec(SCHEMA);
  const ins = db.prepare("INSERT INTO session_nodes (session_key, current_session_id) VALUES (?, ?)");
  ins.run(ALIAS, "s-old");
  ins.run(WINNER, "s-new");
  const win = db.prepare("INSERT INTO session_windows (session_id, session_key) VALUES (?, ?)");
  win.run("s-old", ALIAS);
  win.run("s-new", WINNER);
  db.prepare("INSERT INTO session_pending_inputs (session_key) VALUES (?)").run(ALIAS);
  db.prepare("INSERT INTO session_progress_cards (session_key) VALUES (?)").run(ALIAS);
  db.prepare("INSERT INTO session_participants (session_key, actor_id) VALUES (?, ?)").run(ALIAS, "owner");
}

// deleteSessionNodeArtifacts() as shipped: sweeps these children, never session_windows.
function deleteSessionNodeArtifacts(db, key) {
  db.prepare("DELETE FROM session_pending_inputs WHERE session_key = ?").run(key);
  db.prepare("DELETE FROM session_progress_cards WHERE session_key = ?").run(key);
  db.prepare("DELETE FROM session_participants WHERE session_key = ?").run(key);
}

// PRISTINE 2026.9.3 statement order (baseline RED).
function deletePristine(db, key) {
  deleteSessionNodeArtifacts(db, key);
  db.prepare("DELETE FROM session_nodes WHERE session_key = ?").run(key);
}

// THO-315 overlay statement order (patched GREEN).
function deletePatched(db, key) {
  deleteSessionNodeArtifacts(db, key);
  db.prepare("DELETE FROM session_windows WHERE session_key = ?").run(key);
  db.prepare("DELETE FROM session_nodes WHERE session_key = ?").run(key);
}

function childCounts(db) {
  const q = (t) => db.prepare(`SELECT COUNT(*) AS n FROM ${t}`).get().n;
  return {
    session_nodes: q("session_nodes"),
    session_windows: q("session_windows"),
    session_pending_inputs: q("session_pending_inputs"),
    session_progress_cards: q("session_progress_cards"),
    session_participants: q("session_participants"),
  };
}

function orphans(db) {
  const q = (t) =>
    db
      .prepare(`SELECT COUNT(*) AS n FROM ${t} c WHERE NOT EXISTS (SELECT 1 FROM session_nodes n WHERE n.session_key = c.session_key)`)
      .get().n;
  return {
    session_windows: q("session_windows"),
    session_pending_inputs: q("session_pending_inputs"),
    session_progress_cards: q("session_progress_cards"),
    session_participants: q("session_participants"),
  };
}

function runVariant(dir, name, deleter, foreignKeysOn) {
  const path = join(dir, `${name}.sqlite`);
  const db = new DatabaseSync(path);
  db.exec(`PRAGMA foreign_keys = ${foreignKeysOn ? "ON" : "OFF"};`);
  seed(db);
  const before = childCounts(db);

  // THE INCIDENT SHAPE (reproduced faithfully): the gateway is STOPPED, so the
  // repair connection runs with FK enforcement OFF — the same condition under which
  // doctor's deferred cascade cannot fire. The parent delete commits; any child row
  // the repair did not explicitly remove survives as a permanent orphan.
  db.exec("BEGIN;");
  deleter(db, ALIAS);
  db.exec("COMMIT;");

  // Measure on a fresh connection, exactly as the next gateway boot would
  // (PRAGMA foreign_key_check on the durable file).
  db.close();
  const probe = new DatabaseSync(path);
  const fk = probe.prepare("PRAGMA foreign_key_check;").all();
  const after = childCounts(probe);
  const orph = orphans(probe);
  probe.close();
  return { variant: name, foreignKeysOn, violations: fk.length, foreignKeyCheck: fk, before, after, orphans: orph };
}

function main() {
  const json = process.argv.includes("--json");
  const dir = mkdtempSync(join(tmpdir(), "tho315-"));
  try {
    // THE INCIDENT SHAPE: gateway stopped => the repairing connection has FK
    // enforcement OFF, so no ON DELETE CASCADE rescues the child rows. This is the
    // only configuration in which the shipped code loses rows, and therefore the
    // only honest baseline for a RED proof.
    const baseline = runVariant(dir, "baseline-pristine", deletePristine, false);
    const patched = runVariant(dir, "patched-overlay", deletePatched, false);

    // CONTROL (not a red claim): with FK enforcement ON at the repairing connection,
    // SQLite's cascade already removes session_windows, so the pristine code is
    // clean. Included to show the fix is not relying on that cascade, and to keep
    // the harness from overstating the blast radius.
    const baselineFkOn = runVariant(dir, "baseline-pristine-fk-on", deletePristine, true);
    const patchedFkOn = runVariant(dir, "patched-overlay-fk-on", deletePatched, true);

    const result = {
      scenario: "gateway-stopped-repair (foreign_keys=OFF)",
      baseline_red: baseline,
      patched_green: patched,
      control_fk_on_pristine: baselineFkOn,
      control_fk_on_patched: patchedFkOn,
      verdict: {
        baseline_violations: baseline.violations,
        patched_violations: patched.violations,
        control_pristine_violations: baselineFkOn.violations,
        control_patched_violations: patchedFkOn.violations,
        red_reproduced: baseline.violations > 0,
        green_proven: patched.violations === 0 && patched.before.session_windows > 0,
        control_unchanged: baselineFkOn.violations === 0 && patchedFkOn.violations === 0,
      },
    };

    if (json) {
      console.log(JSON.stringify(result, null, 2));
    } else {
      const line = (r, tag) =>
        `${r.variant.padEnd(26)} fk=${r.foreignKeysOn ? "ON " : "OFF"}  ` +
        `foreign_key_check=${r.violations}  ` +
        `orphans(windows=${r.orphans.session_windows}, pending=${r.orphans.session_pending_inputs}, ` +
        `cards=${r.orphans.session_progress_cards}, participants=${r.orphans.session_participants})` +
        (tag ? `   <-- ${tag}` : "");
      console.log("THO-315 replay harness — deleteSessionEntryRows(deleteOwnedWindows:true)");
      console.log("scenario: gateway stopped (repairing connection has foreign_keys=OFF)\n");
      console.log("BEFORE repair:", JSON.stringify(baseline.before));
      console.log("");
      console.log(line(baseline, "BASELINE RED"));
      console.log(line(patched, "PATCHED GREEN"));
      console.log("");
      console.log("control (foreign_keys=ON at repair connection, cascade still fires):");
      console.log(line(baselineFkOn, "pristine, clean"));
      console.log(line(patchedFkOn, "patched, clean"));
      console.log("");
      console.log(
        `verdict: red_reproduced=${result.verdict.red_reproduced}  green_proven=${result.verdict.green_proven}  control_unchanged=${result.verdict.control_unchanged}`,
      );
    }

    const v = result.verdict;
    if (!(v.red_reproduced && v.green_proven && v.control_unchanged)) process.exit(1);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

main();
