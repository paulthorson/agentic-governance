#!/usr/bin/env node
// tho315-fk-overlay.mjs — THO-315 (Epic C / THO-188): doctor canonical-key repair FK-clean.
//
// WHY an overlay and not a direct edit:
//   THO-278 established the approved local pattern for this host: the deployed install
//   (/opt/homebrew/lib/node_modules/openclaw, v2026.9.3) ships ONLY dist/ — no source
//   tree, no build toolchain. A change is therefore declared HERE as the SOURCE OF
//   TRUTH and EMITTED into dist by this generator ("declared patch, deterministic
//   apply"). The dist is produced by this tool, never typed into by hand; the tool is
//   idempotent, hash-checked, and reversible.
//
// THE DEFECT
//   dist/session-accessor.sqlite-entry-store-C1QYq1qV.mjs, deleteSessionEntryRows():
//     if (options.deleteOwnedWindows) {
//       deleteSessionDeliveryArtifacts(...);
//       deleteSessionNodeArtifacts(...);              // pending_inputs, progress_cards,
//                                                     // members, participants, suggestions
//       DELETE FROM session_nodes WHERE session_key=?; // <-- session_windows row SURVIVES
//       ...
//     }
//   `session_windows.session_key` has FOREIGN KEY -> session_nodes(session_key)
//   ON DELETE CASCADE. The cascade only fires if the transaction commits with
//   foreign_keys enforcement. doctor runs the repair under
//   `PRAGMA defer_foreign_keys = ON` and, on a mid-repair kill with the gateway
//   stopped, the transaction never commits — leaving session_windows (and any child
//   the artifact sweep missed) permanently parentless. Next boot then refuses with
//   `PRAGMA foreign_key_check failed`.
//
// THE FIX (minimal, in the same function, before the node delete)
//   Delete every `session_windows` row still owned by the removed key that was NOT
//   rehomed onto a surviving node (the loop above already rehomes those onto
//   `survivingNode.session_key`). After that delete, the surviving window rows for
//   this key are exactly the rehomed ones, so `DELETE ... WHERE session_key = ?`
//   removes nothing and the node delete is FK-safe by construction — even if the
//   surrounding transaction is interrupted after this point.
//
// Usage:
//   node scripts/tho315/tho315-fk-overlay.mjs apply     # emit the fix into dist
//   node scripts/tho315/tho315-fk-overlay.mjs revert    # restore pristine dist
//   node scripts/tho315/tho315-fk-overlay.mjs verify    # assert applied + hashes
//
// P0: no secret values are read, written, or logged by this tool.

import { readFileSync, writeFileSync, existsSync, mkdirSync, copyFileSync } from "node:fs";
import { createHash } from "node:crypto";
import { join } from "node:path";

const INSTALL = process.env.THO315_INSTALL || "/opt/homebrew/lib/node_modules/openclaw";
const TARGET = join(INSTALL, "dist/session-accessor.sqlite-entry-store-C1QYq1qV.mjs");
const BACKUP_DIR = join(INSTALL, "dist/.tho315-overlay");
const BACKUP = join(BACKUP_DIR, "session-accessor.sqlite-entry-store.orig.mjs");

// Pristine hash of the shipped artifact (pre-overlay). Recorded 2026-10-20.
const PRISTINE_SHA256 =
  "f86eb9368463e3f0349a7f6c27dd25c400fc4dd0bac272a2aa9b6da29e52983e";

const MARKER = "tho315-fk-clean-windows";

const sha256 = (buf) => createHash("sha256").update(buf).digest("hex");

// ---------------------------------------------------------------------------
// Anchors — exact text from the pristine 2026.9.3 build (verified by hash).
// ---------------------------------------------------------------------------

// 1. The deleteOwnedWindows branch inside deleteSessionEntryRows.
const DELETE_BRANCH_BEFORE = `	if (options.deleteOwnedWindows) {
		deleteSessionDeliveryArtifacts(database, sessionKey, options.deliveryCleanupKeys);
		deleteSessionNodeArtifacts(database, sessionKey);
		executeSqliteQuerySync(database.db, db.deleteFrom("session_nodes").where("session_key", "=", sessionKey));
		publishSessionEntryCacheInvalidation(database);
		return;
	}`;

const DELETE_BRANCH_AFTER = `	if (options.deleteOwnedWindows) {
		deleteSessionDeliveryArtifacts(database, sessionKey, options.deliveryCleanupKeys);
		deleteSessionNodeArtifacts(database, sessionKey);
		// ${MARKER}: remove every window still owned by this key BEFORE the node delete.
		// The loop above already rehomed shared windows onto a surviving node; what
		// remains here is exclusively owned and must not outlive its parent, otherwise
		// an interrupted doctor repair leaves parentless session_windows and the next
		// boot fails PRAGMA foreign_key_check.
		executeSqliteQuerySync(database.db, db.deleteFrom("session_windows").where("session_key", "=", sessionKey));
		executeSqliteQuerySync(database.db, db.deleteFrom("session_nodes").where("session_key", "=", sessionKey));
		publishSessionEntryCacheInvalidation(database);
		return;
	}`;

// 2. The final node-delete branch (no remaining window). Same hazard: artifact sweep
//    then node delete, with no explicit window cleanup.
const FINAL_DELETE_BEFORE = `	executeSqliteQuerySync(database.db, db.deleteFrom("session_nodes").where("session_key", "=", sessionKey));
	publishSessionEntryCacheInvalidation(database);
}
/** Remove the logical entry while retaining its node-owned transcript windows. */`;

const FINAL_DELETE_AFTER = `	executeSqliteQuerySync(database.db, db.deleteFrom("session_windows").where("session_key", "=", sessionKey));
	executeSqliteQuerySync(database.db, db.deleteFrom("session_nodes").where("session_key", "=", sessionKey));
	publishSessionEntryCacheInvalidation(database);
}
/** Remove the logical entry while retaining its node-owned transcript windows. */`;

const STEPS = [
  ["delete-owned-windows-branch", DELETE_BRANCH_BEFORE, DELETE_BRANCH_AFTER],
  ["final-node-delete", FINAL_DELETE_BEFORE, FINAL_DELETE_AFTER],
];

function applyTargets(text) {
  let out = text;
  const results = [];
  for (const [name, before, after] of STEPS) {
    const idx = out.indexOf(before);
    if (idx === -1) {
      results.push({ name, ok: false, reason: "anchor-not-found" });
      continue;
    }
    if (out.indexOf(before, idx + 1) !== -1) {
      results.push({ name, ok: false, reason: "anchor-not-unique" });
      continue;
    }
    out = out.slice(0, idx) + after + out.slice(idx + before.length);
    results.push({ name, ok: true });
  }
  return { out, results };
}

function main() {
  const cmd = process.argv[2] || "verify";

  if (!existsSync(TARGET)) {
    console.error(`TARGET not found: ${TARGET}`);
    process.exit(2);
  }

  if (cmd === "apply") {
    const orig = readFileSync(TARGET);
    const origHash = sha256(orig);
    if (orig.toString().includes(MARKER)) {
      console.log(JSON.stringify({ status: "already-applied", sha256: origHash }));
      return;
    }
    if (origHash !== PRISTINE_SHA256) {
      console.error(
        JSON.stringify({
          status: "refused",
          reason: "pristine-hash-mismatch",
          expected: PRISTINE_SHA256,
          got: origHash,
        }),
      );
      process.exit(3);
    }
    mkdirSync(BACKUP_DIR, { recursive: true });
    if (!existsSync(BACKUP)) copyFileSync(TARGET, BACKUP);

    const { out, results } = applyTargets(orig.toString());
    const failed = results.filter((r) => !r.ok);
    if (failed.length) {
      console.error(JSON.stringify({ status: "apply-failed", failed }));
      process.exit(4);
    }
    writeFileSync(TARGET, out);
    const deployed = readFileSync(TARGET);
    console.log(
      JSON.stringify({
        status: "applied",
        steps: results,
        pristine_sha256: origHash,
        deployed_sha256: sha256(deployed),
      }),
    );
    return;
  }

  if (cmd === "revert") {
    if (!existsSync(BACKUP)) {
      console.error(JSON.stringify({ status: "no-backup", backup: BACKUP }));
      process.exit(5);
    }
    copyFileSync(BACKUP, TARGET);
    console.log(JSON.stringify({ status: "reverted", sha256: sha256(readFileSync(TARGET)) }));
    return;
  }

  // verify — determinism proof: apply(pristine) must reproduce the deployed bytes.
  const text = readFileSync(TARGET).toString();
  const applied = text.includes(MARKER);
  const deployedHash = sha256(readFileSync(TARGET));
  let deterministic = null;
  if (existsSync(BACKUP)) {
    const pristine = readFileSync(BACKUP).toString();
    const pristineHash = sha256(Buffer.from(pristine));
    const { out } = applyTargets(pristine);
    deterministic =
      pristineHash === PRISTINE_SHA256 && sha256(Buffer.from(out)) === deployedHash;
  }
  console.log(
    JSON.stringify({
      status: applied ? "applied" : "pristine",
      sha256: deployedHash,
      pristine_sha256: PRISTINE_SHA256,
      hasBackup: existsSync(BACKUP),
      deterministic,
    }),
  );
  if (!applied || deterministic === false) process.exit(6);
}

main();
