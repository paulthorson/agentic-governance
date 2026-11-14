# MCP failure isolation — what the proof shows

A single failing MCP server must degrade only that server. This page states the
claim, how it is tested, and how to re-run it.

Harness: [`scripts/mcp_isolation_proof.py`](../../scripts/mcp_isolation_proof.py)

## The claim

If one MCP server cannot start, or dies mid-session, every other server keeps
initializing, keeps listing tools, and keeps serving calls. No shared failure
path exists between stdio servers.

## How it is tested

The harness spawns its own set of stdio servers from the real commands in
`~/.openclaw/openclaw.json`, one client per server. It never touches the live
gateway, so a crash in the proof cannot degrade the running agent session.

Two experiments per server:

- **Phase 1 — broken neighbour.** Every server is launched concurrently with the
  target's command pointed at a path that cannot execute. The run passes for that
  target when the broken server does not come up and every *other* server still
  initializes and lists tools.
- **Phase 2 — mid-session kill.** A healthy set is launched, tools are listed on
  all of them, the target's child is `SIGKILL`ed, and survivors must still list
  tools afterwards. This catches cascade-on-death.

## Reading the result

| Output | Meaning |
|---|---|
| `ISOLATED` | target failed as intended; all others healthy |
| `CASCADE` | a failure reached another server — a real defect |
| `PASS` | exit 0: every tested server isolated |
| exit 1 | a shared-failure path was found |
| exit 2 | harness could not run (bad config, missing venv) |

`broken_ok=False` on every row is the expected value: it records that the
sabotaged server correctly failed to start. It is not a failure of the proof.

## Run it

```sh
# fast servers only (no stateful spawns)
~/adversarial-agents/mcp/.venv/bin/python \
    ~/adversarial-agents/scripts/mcp_isolation_proof.py --only filesystem,git

# include slow / stateful servers
... mcp_isolation_proof.py --include-slow

# phase 1 only, no kills
... mcp_isolation_proof.py --only filesystem,git --no-kill

# machine-readable artifact
... mcp_isolation_proof.py --only filesystem,git --json-out /tmp/proof.json
```

## Last recorded run

2026-11-13 22:01 ET — `filesystem`, `git` (2 wired, both stdio):

- Phase 1: both targets `ISOLATED`, no cascade.
- Phase 2: both kills survived, `survivors 1/1`.
- Result: **PASS**, exit 0.

Slow and stateful servers (`postgres`, `browser`, `semantica`,
`agentic-governance`, `mempalace`) are skipped by default because spawning them
is expensive and mutates live state. Run them with `--include-slow` when that
cost is acceptable.
