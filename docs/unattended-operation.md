# Unattended operation, the medic, and the review fallback

How to let agents keep working while you are offline, fix a broken install, and keep reviews running when the adversary MCP server can't be reached. The decisions behind this are in [ADR-0014](adr/0014-unattended-operation-medic-and-review-fallback.md) and the spec addendum, sections A25 to A27 ([`spec-addendum-01.md`](spec-addendum-01.md)).

## The rule in one line

A gate stops the ticket it is on, never the team and never the night. The bot finishes the reversible part, stages the irreversible step, queues the decision, and takes the next piece of work. You answer the queue in the morning.

What still waits for you, every time: clearing a veto, anything on the mandatory escalation list, irreversible actions (send, publish, delete, spend, production, permissions), operator approval checkpoints, and changes to the constitution, harnesses, or config.

## Before the first unattended night

Each team runs its own install, so each team does this once.

1. Run the setup wizard and answer quiet hours, the quiet-hours P0 behavior, the retry budget, the night-shift runner (`local` or `cursor-cloud`), and commit sign-off (`auto`, `always`, or `never`). The medic warns if any is missing.
2. Set the starting autonomy level to 3 in the wizard. Only a Level 3 bot may start from a schedule (A2.1); the framework default is 1, so this is a deliberate operator choice.
3. Run `python3 scripts/medic.py` and clear every error.
4. Schedule the night shift (below).

## The night shift

One command does every scheduled job, wherever it runs:

```bash
python3 scripts/night_shift.py                   # one tick: recover stuck tickets, medic, brief when due
python3 scripts/night_shift.py --print-schedule  # how to schedule it for your configured runner
```

- **Local** (a runner on the operator's machine, or a local runner agent): cron or launchd calls it every 15 to 30 minutes. `--print-schedule` prints the crontab line with your paths.
- **Cursor Cloud** (no local runner): a scheduled agent in the team's Cursor Cloud project runs it first thing each session, then checks its own level with `autonomy.py may-run`. Cloud workspaces are usually fresh each run, so make `runs/` a symlink to storage that persists (or set `AG_RUNS_DIR` when the MCP server doesn't run in that workspace), or the queue, tickets, and autonomy log reset every night. The medic warns when neither is set up.

The tick never starts agents. Your runtime starts them; each one checks `python3 scripts/autonomy.py may-run <agent>` first and stands down below Level 3.

## Autonomy: everyone starts at 3, failure costs a level

- A bot that fails at its level drops one level, with no human decision (A2.3). This happens automatically when its retry budget runs out (`decisions.py add --kind retry_exhausted --agent ...`) and when the MCP review overturns a fallback verdict it recorded. The CEO bot demotes for any other failure with `autonomy.py demote`.
- Below Level 3, a bot does not start from a schedule. The morning brief lists every demoted bot.
- Only a human gives a level back, with approval and the evidence: `python3 scripts/autonomy.py restore <agent> --to 3 --by "<you>" --reason "<evidence>"`. A restore never goes above the wizard's starting level.

## Commit sign-off

Before an agent commits, it runs `python3 scripts/commit_policy.py --repo <repo>`. With `auto`, it signs off only where that repo's own rules ask for it (a DCO bot config, a DCO file, or contributing docs that ask for `Signed-off-by`). `always` and `never` override the repo. A sign-off certifies the Developer Certificate of Origin for the person whose git identity is on the commit, so the wizard answer is that person's choice.

## The decision queue

Any agent can queue a decision. Only a human can answer one.

```bash
python3 scripts/decisions.py add --kind irreversible --ticket T-12 \
  --question "Publish the release notes for 1.3?" \
  --option "A: publish now" --option "B: hold for the docs review" \
  --recommend B --why "the docs adversary has not run" \
  --approve-does "pushes release notes to the public site" --blocks "T-12 release" --agent docs-1

python3 scripts/decisions.py list --open
python3 scripts/decisions.py resolve D-4 --answer B --by "Your Name"   # needs operator approval
```

Kinds: `veto`, `irreversible`, `escalation`, `major_event`, `retry_exhausted`, `rereview`, `repair`, `other`. A `--priority P0` item pages you during quiet hours only if your P0 behavior is `interrupt`, and only through the alert channel's own network and approval gates. With `defer` it waits at the top of the brief.

## The morning brief

`python3 scripts/morning_brief.py` writes `runs/briefs/<date>.md` with:

- **Needs you**: every open decision and every blocked or escalated ticket nobody queued, each with its options, the recommendation (none on a veto), what approving does, and the command that records your answer
- **Overnight**: what finished, what moved, kick-backs, stalls, what is still open
- **Health**: review-fallback state and re-review debt, the medic's findings, framework-unit spend

The Chief of Staff merges duplicates and orders by consequence. It never drops an item or answers one.

## The medic

```bash
python3 scripts/medic.py                       # diagnose
python3 scripts/medic.py --project ~/code/app  # also check that repo's .cursor/mcp.json and .mcp.json
python3 scripts/medic.py --symptom "<the exact error the client shows>"
python3 scripts/medic.py --fix                 # repo repairs; outside/install repairs need approval
python3 scripts/medic.py --lint --json         # read-only, for CI or another agent
```

It checks Python and tools, the repo layout, the generated flat layer, the MCP server's dependencies (`--probe` also imports the server), client wiring (placeholder paths, wrong folders, a bare `uv` a desktop app can't see), setup answers, integrity, the review fallback, and the decision queue.

Some causes are outside the machine. A client admin policy that blocks the MCP server (for example an MCP allow list) cannot be seen or changed locally. The medic says so, names who has to act, and points to the review fallback for the meantime.

## The review fallback

For when the adversary MCP server can't be reached. It is switched per project: one install can serve several client projects (for example several Cursor projects), and the human turns fallback on for exactly the ones that can't reach the server. Each project's agents run with `AG_PROJECT=<project name>` set, or pass `--project`.

```bash
# operator, per project, with approval; at most 14 days
python3 scripts/adversary_fallback.py on --project checkout-web --reason "client policy blocks the MCP server" --by "Your Name" --days 7
python3 scripts/adversary_fallback.py status --all

# reviewer agent, per review
python3 scripts/adversary_fallback.py review --domain ux --work-file draft.md --artifact "T-12 checkout copy" --ticket T-12
#   -> KICK_BACK on a veto hit (blocked; only a human clears it)
#   -> otherwise writes runs/adversary-fallback/FB-n.prompt.md; run the adversaries
#      in a separate reviewer context against it, then:
python3 scripts/adversary_fallback.py record FB-3 --verdict PASS --summary "critic and cx advocate allow"

# once the server is back for that project
python3 scripts/adversary_fallback.py off --project checkout-web
python3 scripts/adversary_fallback.py pending --project checkout-web
python3 scripts/adversary_fallback.py rereviewed FB-3 --mcp-verdict PASS
```

Every fallback verdict is provisional. Reversible work moves on; irreversible steps stay staged until the MCP review passes. Turning fallback off does not forget the re-review list. If the MCP review disagrees with a provisional verdict, the agent that recorded it drops one autonomy level.

Chain operations do not need the MCP server: `scripts/ticket.py` claims, submits, and records verdicts directly, with the same rules.
