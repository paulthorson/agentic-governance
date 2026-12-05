# Tooling

The scripts and CI that keep the framework from decaying.

## `scripts/validate.py`

The structure validator. Checks:

- All 5 plugin folders exist with the required skeleton (agents/, skills/,
  references/, commands/, assets/templates/).
- Every agent and skill has valid frontmatter.
- Flat-layer names are namespaced by domain (no collisions).
- References files (constitution, standard, personas, calibration-ledger)
  exist per plugin.

Run locally:

```bash
python3 scripts/validate.py
```

## CI workflow (`.github/workflows/validate.yml`)

Runs on push to `main` and pull requests:

1. **Structure validation** — `python3 scripts/validate.py --root.`
2. **Secret scan** — `gitleaks` (blocks accidental credential commits)

## `scripts/consolidate-adversarial.py`

Rebuilds the flat namespaced `agents/` and `skills/` layers from the plugin
folders: adds the domain prefix to each `name:` and re-points relative paths
so they resolve from the flat location. Writes nothing outside the repo.
Idempotent. Run after editing any plugin:

```bash
python3 scripts/consolidate-adversarial.py          # rebuild
python3 scripts/consolidate-adversarial.py --check  # CI: fail on drift
```

## `scripts/check-doc-refs.py`

Checks every tracked markdown file for paths that point at nothing: `scripts/`
mentions that do not exist, `../` harness paths that do not resolve, relative
links to missing files, and any use of the retired per-plugin constitution
path. Runs in CI on every PR.

```bash
python3 scripts/check-doc-refs.py
```

## `scripts/stuck-review-watchdog.py`

Detects `in_review` tickets that have been sitting without a verdict past the
staleness threshold (default 120 min) — the assigned adversary is down, paused,
or stalled. Alerts via Discord with dedupe state. Wired into a 30-min cron.

```bash
python3 scripts/stuck-review-watchdog.py --stale-minutes 120 --dry-run
```

**Fail closed on an unreadable source.** `load_issues` returns `(issues, error)`
and the human-readable path treats a non-empty `error` as *unknown*, never as
*clear*. A blocked or failed query prints
`WATCHDOG-BLOCKED: could not read in_review tickets (<reason>)` and exits without
the "All clear" line, so a data-source failure can never be mistaken for a clean
sweep. The `--json` path reports the same distinction as
`{"status":"error","error":{"reason":...}}`.

Reason codes: `approval_required`, `query_failed`, `parse_error`,
`read_failed`, `shape_error` (per source), plus `hard_failure` and
`no_in_review_backend` from the outer runner. Interpreter: the script uses
`X | None` annotations, so it needs Python 3.10+ — on macOS run it with
Homebrew's `python3.12`, not the system `python3` (3.9).

## `scripts/gen-plugin.py`

Generates a new adversarial plugin from a spec (domain, prefix, agent name,
checks, skills, veto keywords, personas). Reusable — creates the full plugin
structure mirroring the existing plugins. Used to build the security, privacy,
compliance, and product plugins.

```bash
python3 scripts/gen-plugin.py <domain> <prefix> <agent> --title. --desc. \
  --checks "." --skills "." --veto "." --personas "."
```

## `mcp/`

The MCP server (see [[MCP]]). Managed with `uv`; pinned to `mcp<2`.

## `scripts/tho315/`

Three scripts that land the doctor canonical-key repair FK-clean on a
packaged install, and prove it without touching source:

| Script | Role |
|---|---|
| `tho315-fk-overlay.mjs` | **Source of truth.** Declares the patch and emits it into `dist/session-accessor.sqlite-entry-store-*.mjs`. Idempotent, hash-checked, reversible. |
| `tho315-replay-harness.mjs` | Replays the delete path against a fixture DB: red on a pristine install, green on a patched one. |
| `tho315-integration-proof.mjs` | End-to-end check against a real session store. |

Apply mode writes one change into the delete path: rows in `session_windows`
still owned by the removed key are deleted *before* the `session_nodes`
delete, in both the `deleteOwnedWindows` branch and the final node-delete
branch. Windows already rehomed onto a surviving node are untouched.

```bash
node scripts/tho315/tho315-fk-overlay.mjs verify   # -> {"status":"applied","deterministic":true}
node scripts/tho315/tho315-replay-harness.mjs      # -> red=true green=true
node scripts/tho315/tho315-integration-proof.mjs
```

Verify is byte-exact: applying the generator to a pristine module reproduces
the deployed module. The original is kept at `dist/.tho315-overlay/` as the
revert path. Never hand-edit the `dist` module — change the generator.

### The revert backup does not survive an `npm install`

The backup is written by `apply`, not by `verify`. The first `apply` copies the
module it is about to rewrite to `dist/.tho315-overlay/`; later `apply` runs
reuse that file. `verify` only reads it — it never creates or restores it, and
it reports `"hasBackup": false` while continuing to judge the deployed module
on its own. An `npm install` or upgrade that replaces `dist/` takes the backup
directory with it: the patch is gone, but so is the revert path. Nothing is
left to restore from and `revert` exits with `{"status":"no-backup"}`.

After any upgrade, re-run `apply` before relying on `revert` again — the newly
installed module is pristine, so `apply` re-creates the backup and rewrites the
delete path; `revert` is then a working path once more. If you need to revert a
running install and the backup is missing, `apply` first and then `revert`. Do
not reach for an older copy of the module: the pristine hash pinned in the
generator is what makes `apply` refuse a build it does not recognise, and that
check is the reason a stale file is not a substitute for the backup.

## Cross-layer recall — operator tooling (not shipped here)

The `scripts/recall/` harness described below runs on the operator's machine and
is **not part of this repository**; there is nothing to clone or run from this
tree. The design notes are kept because the merge and confidence rules are a
worked example of layered retrieval, not because these paths resolve here.

One question, three layers, one merged answer with visible provenance.
`recall.py` queries the knowledge graph, the vector/episodic stores and the
dated chunk log, normalizes every row to a common `Hit`, then merges on a
subject join key.

```bash
python3 <recall-root>/prove.py           # three-case proof harness (runs on the operator machine)
```

Confidence is **agreement-derived, not distance-derived**: a claim repeated by
independent layers ranks above a single layer's nearest neighbour. Bands:
`high` (>=2 layers agree), `medium` (single layer), `low` (layers disagree).
A contradictory case shows both sides and is never auto-resolved.

**Contract** (operator machine): hit shape, layer registry and extension
point, merge algorithm, confidence formula, and the add-a-layer checklist.

## Credential posture drift — operator tooling (not shipped here)

Credential posture check — the operator-machine half of this design. Nothing to run from this tree; the design is documented because a
fail-closed posture check is reusable.

Presence and file-mode check against a baseline
(`/tmp/openclaw/credential-posture-baseline.tsv`), run every 5 minutes by
`bridge-guard.sh` check 4. Alerts through `alert_bar` source
`credential-posture-drift` at two strikes with a 24-hour cooldown; a clean run
retires the open keys. **No credential value is ever read or printed** — only
path, existence and mode.

Credential directories are env-overridable (`CREDENTIAL_AUDIT_CRED_DIR`,
`_KEYS_DIR`, `_SECRETS_DIR`) with the live paths as defaults, so the check is
provable against a temporary fixture without touching live state.

## `scripts/mcp_isolation_proof.py` — MCP failure isolation

Proves one failing MCP server degrades only that server. Spawns its own stdio
children from the real `openclaw.json` commands — the live gateway is never
touched, so a crash in the harness cannot degrade the session running it.

```bash
~/adversarial-agents/mcp/.venv/bin/python \
    ~/adversarial-agents/scripts/mcp_isolation_proof.py --only filesystem,git
```

Two phases per server: **broken neighbour** (every server launched with the
target's slot pointed at an unrunnable command — all others must still
initialize and list tools) and **mid-session kill** (healthy set, then SIGKILL
the target's child — survivors must still list tools). Exit `0` isolation
holds, `1` a shared-failure path was found, `2` the harness could not run.

`--json-out <path>` writes a machine-readable artifact. Claim, method, and
result-reading table: [`docs/mcp/isolation-proof.md`](mcp/isolation-proof.md).

## Alert policy — two strikes, one cooldown

Every guard alerts through `alert_bar` and none of them alert on a first
transient. Two consecutive strikes, then a cooldown; a green run clears the
bank so the next regression starts from zero.

- Per-check keys, never one shared key — otherwise one failing condition rides
  another's open key and the second strike is not real.
- Gates do not stack. If a script gates in-process, `alert_bar` gets
  `--strikes 1` and the script stays the authority; two gates multiply into a
  four-check delay.
- A declared exception is documented at the call site. `THO-277` first-error is
  one strike by design: the key itself is `first_error:<agent>:<utc-day>`, so
  one post per agent per day *is* the strike count.

Re-runnable proof: a shell harness that prints `PASS` (operator machine).

## See also

- [[Architecture]] · [[Calibration]] · [[MCP]] · [[Roadmap]]
