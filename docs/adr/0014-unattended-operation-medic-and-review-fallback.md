# ADR-0014: Unattended Operation, the Medic, and the Review Fallback

- **Status:** Proposed
- **Date:** 2026-12-06
- **Builds on:** ADR-0009, ADR-0010, ADR-0012

## Context

Three problems showed up when teams started installing the framework and
leaving agents to run on their own.

1. **Installs fail in ordinary ways, and the failures look identical.** A
   placeholder path left in `mcp.json`, a desktop client that can't find
   `uv`, a system Python that is too old, a client admin policy that blocks
   the MCP server: each one reads as "the framework doesn't work." There was
   no tool that turned that into a cause and an owner. `ticket.py doctor`
   reports what is enforced, not why a client can't connect.
2. **When the MCP server is unreachable, review stops or gets skipped.** In
   particular, a client whose admin policy blocks the server leaves agents
   with no adversary at all, for as long as the policy change takes.
3. **A gate at night stops the night.** Quiet hours queued escalations, but
   nothing said what a bot does next. A bot that stopped at a veto at 1 a.m.
   effectively waited for morning, and so did its team.

## Decision

Four small, standard-library-only scripts and three harness changes:

- **`scripts/medic.py`**: a doctor-style check list (id, severity, message,
  fix hint, optional repair), a read-only `--lint`, a `--json` report at
  `runs/medic/last-report.json`, and `--symptom` matching against known
  causes. Repairs are scoped: `repo` (applied by `--fix`, backed up),
  `outside` and `install` (operator approval). In quiet hours or with
  `--unattended` it queues approval-gated repairs instead of attempting them.
  New harness: `harnesses/medic.md`.
- **`scripts/adversary_fallback.py`**: the same review from repo files when
  the server is unreachable. Operator turns it on with approval and an expiry
  (max 14 days). Every verdict is provisional; a veto hit cannot be passed;
  every review is logged as a re-review debt until closed against an MCP
  verdict. The veto list moves to `mcp/adversarial_mcp/veto_terms.py` so
  server and fallback scan with one list.
- **`scripts/decisions.py`**: an append-only decision queue under `runs/`.
  Any agent can queue; resolving needs operator approval. P0 items page
  through `messaging.py` only when the quiet-hours P0 behavior is `interrupt`.
- **`scripts/morning_brief.py`**: the Chief of Staff's brief, built from
  local state when quiet hours end.
- **`scripts/autonomy.py`**: runtime autonomy levels. An unattended install
  starts every bot at Level 3 by operator choice; demotion on failure is
  automatic and in code; a human restores.
- **`scripts/night_shift.py`**: one scheduled tick for a local runner or a
  Cursor Cloud project. **`scripts/commit_policy.py`**: sign-off per the
  operator's answer and each repo's DCO rules.
- The review fallback is switched per project, so one install can serve
  several client projects with only the blocked ones degraded.
- **Harnesses**: producing roles get "a stop is not a wait"; the CEO gets an
  unattended-operation section; the Chief of Staff owns the morning brief.
- **Spec**: addendum sections A25 (unattended operation), A26 (degraded
  review), A27 (the medic role).

## Consequences

- Teams get a named cause and owner for the common install failures in one
  command, and agents get a scripted way to ask for help.
- Review continues during an MCP outage without becoming optional: the
  fallback is visible, temporary, and leaves a re-review list behind it.
- Agents can work through quiet hours without waiting, and the human gets one
  list in the morning instead of a stalled team.
- More runtime state under `runs/` (decision queue, fallback log, briefs,
  medic reports). All of it is gitignored and append-only where it records
  decisions.
- Blind review in fallback is instruction, as it is for MCP reviews outside
  the chain. The code parts are the scan, the expiry, the approvals, the
  refusal to pass a veto hit, and the re-review ledger.
- Scheduling is still the runtime's job (cron, a background agent, a
  runtime's own scheduler). The framework supplies what each scheduled run
  calls, not the scheduler.

## Alternatives considered

- **Let agents turn the fallback on themselves when the server is down.**
  Rejected: an agent that can choose a weaker review for its own work has
  no review. The operator decision is one command and lasts up to 14 days.
- **Skip review while the server is down and catch up later.** Rejected:
  "later" never has an owner, and unreviewed work moves down the chain.
- **Keep agents waiting at gates during quiet hours.** Rejected: it trades
  safety nothing (the gate still holds either way) for a stalled team.
- **Fold the medic into `ticket.py doctor`.** Rejected: that command reports
  enforcement on the ticket store. Client wiring, dependencies, and symptom
  matching are a different job; the medic calls the doctor and includes its
  findings.

## References

- `docs/spec-addendum-01.md` A1, A2, A3, A13, A25, A26, A27
- `docs/unattended-operation.md`
- `tests/test_unattended_ops.py`
