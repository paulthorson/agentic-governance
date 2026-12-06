# Unattended operation, the medic, and the review fallback

How to let agents keep working while you are offline, fix a broken install, and keep reviews running when the adversary MCP server can't be reached. The decisions behind this are in [ADR-0014](adr/0014-unattended-operation-medic-and-review-fallback.md) and the spec addendum, sections A25 to A27 ([`spec-addendum-01.md`](spec-addendum-01.md)).

## The rule in one line

A gate stops the ticket it is on, never the team and never the night. The bot finishes the reversible part, stages the irreversible step, queues the decision, and takes the next piece of work. You answer the queue in the morning.

What still waits for you, every time: clearing a veto, anything on the mandatory escalation list, irreversible actions (send, publish, delete, spend, production, permissions), operator approval checkpoints, and changes to the constitution, harnesses, or config.

## Before the first unattended night

1. Run the setup wizard and answer quiet hours, the quiet-hours P0 behavior, and the retry budget. The medic warns if any is missing.
2. Set the autonomy level for each bot that should start from a schedule to Level 3 (A2.1). Nothing starts above Level 2 unless you set it.
3. Run `python3 scripts/medic.py` and clear every error.
4. Give your runtime's scheduler the three jobs below.

## What to schedule

The framework provides what each run calls; your runtime (cron, a background agent, its own scheduler) provides the clock.

```bash
# every 30 minutes: release expired claims, escalate stuck tickets, flag stalls
python3 scripts/ticket.py recover
# every hour: diagnose the install; approval-gated repairs are queued, never attempted, at night
python3 scripts/medic.py --fix --unattended --json > /dev/null
# every 15 minutes: writes the brief once, after quiet hours end
python3 scripts/morning_brief.py --if-due
```

Your agents themselves run on whatever loop your runtime gives them. The harness text tells each role what to do at a gate.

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

For when the adversary MCP server can't be reached.

```bash
# operator, once, with approval; at most 14 days
python3 scripts/adversary_fallback.py on --reason "client policy blocks the MCP server" --by "Your Name" --days 7

# reviewer agent, per review
python3 scripts/adversary_fallback.py review --domain ux --work-file draft.md --artifact "T-12 checkout copy" --ticket T-12
#   -> KICK_BACK on a veto hit (blocked; only a human clears it)
#   -> otherwise writes runs/adversary-fallback/FB-n.prompt.md; run the adversaries
#      in a separate reviewer context against it, then:
python3 scripts/adversary_fallback.py record FB-3 --verdict PASS --summary "critic and cx advocate allow"

# once the server is back
python3 scripts/adversary_fallback.py off
python3 scripts/adversary_fallback.py pending
python3 scripts/adversary_fallback.py rereviewed FB-3 --mcp-verdict PASS
```

Every fallback verdict is provisional. Reversible work moves on; irreversible steps stay staged until the MCP review passes. Turning fallback off does not forget the re-review list.

Chain operations do not need the MCP server: `scripts/ticket.py` claims, submits, and records verdicts directly, with the same rules.
