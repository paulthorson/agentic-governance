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
folders and re-symlinks them into Cursor (`~/.cursor/`) and Claude
(`~/.claude/`). Idempotent. Run after editing any plugin:

```bash
python3 scripts/consolidate-adversarial.py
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

## See also

- [[Architecture]] · [[Calibration]] · [[MCP]] · [[Roadmap]]
