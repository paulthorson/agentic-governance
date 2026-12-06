# Agentic Governance

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)

This project is free and open source under the [Apache License 2.0](LICENSE). No acceptance of any terms is required to use it. The Apache License is the only thing governing use of the software. See also [NOTICE](NOTICE).

A **bring-your-own-agent (BYOA)** governance **framework**: role harnesses, a directed production chain, constitutions, a calibration ledger, an MCP server, and a setup wizard. You bring agents you already run; the wizard maps them to roles and writes config.

Claims in this file trace to the [`docs/capability-report.md`](docs/capability-report.md); if you find a discrepancy, open an issue.

---

## Governance limits

This project is a set of **instructions, review tools, and a few code gates**. It is not a sandbox, not a compliance certification, and not a guarantee that agents will obey harness text. See [what “governance” does not mean](docs/capability-report.md#127-what-governance-does-not-mean).

## Operational warning

Running AI agents can spend money, exfiltrate data, modify systems, and cause harm. Operators are responsible for provider billing limits, network controls, secrets, and human oversight. **This software does not provide a safety guarantee.**

## Code vs instruction controls

| Kind | Examples (see capability report) |
|---|---|
| **Code** | Chain transitions, reviewer independence, and the close rule for writes through `chain.py` (CLI + MCP `ticket_*`); blind review views for chain tickets (no worker summary or earlier verdict reasons); agent identity once a registry exists; tamper detection on the ticket store and event log; on the hardened macOS install, OS-level separation of agents from governance files; framework-unit spend refuse on gated MCP reviews; messaging egress only when `network_permission=allow`; approval checkpoints on listed subprocess/outbound/outside-write sites; MCP HTTP default bind `127.0.0.1` |
| **Instruction / process** | CEO pacing language; blind-review isolation for adversary reviews outside the ticket chain; human-only veto clearing; append-only ledger norms |

Detail: [`docs/capability-report.md` §12.8](docs/capability-report.md#128-code-vs-instruction-controls-summary).

## Independent personal project

This is an independent personal project. It is not a product of, or endorsed by, any employer or cloud vendor unless separately stated by that party in writing.

---

## What you get

| Layer | Job | Evidence |
|---|---|---|
| **Constitution** (`constitution/`) | Written veto rules and domain law | Files in tree |
| **Harnesses** (`harnesses/`) | Role instructions (own / never / stop conditions) | Files in tree |
| **Chain** | Research → PM → UX → Engineer → QA as a state machine: team-scoped claims with leases, reviewer independence, kick-back routing, stuck-ticket recovery (CEO routing remains instruction). The deliverable and the latest verdict's reasons travel on the ticket. | `scripts/chain.py`, ADR-0010, capability report §12.13, §12.17 |
| **Event log** | Append-only, versioned, hash-chained record of every governed action (`runs/events.jsonl`) | `scripts/events.py`, ADR-0009, ADR-0012, capability report §12.12 |
| **Identity** | Operator-registered agents with tokens, teams, roles, and principals; reviewer and worker must differ by principal | `scripts/identity.py`, ADR-0011, capability report §12.14 |
| **Integrity** | Signed head record; direct edits to tickets or the log stop all writes until an operator accepts | `scripts/integrity.py`, ADR-0012, capability report §12.15 |
| **Hardened install** (macOS) | A hidden service user owns governance files; agents reach the framework only over MCP on 127.0.0.1; operator actions need `sudo` | `scripts/macos/`, ADR-0013, capability report §12.16, [hardened deployment](docs/deployment-hardened.md) |
| **Calibration ledger** (`ledger/`) | Precedent records (ordinary files) | Files in tree |
| **Config** (`config/`) | Wizard output: roster, budget units, network permission, alerts | Wizard writes; see capability report §12.1–12.3 |
| **Plugins** (`adversarial-*/`) | Adversary agents and skills | Files in tree |
| **Engine** (`mcp/` + `scripts/`) | MCP tools, wizard, tickets, watchdog, telemetry, messaging | capability report |

Telemetry and alerts are local unless the operator configures a destination; no destination ships configured; nothing is sent to the project author, ever.

**Plugins vs harnesses.** Plugins add adversary capabilities. Harnesses define roles. A plugin must not claim a role.

---

## Who is who (documented roles)

```
HUMAN
│ clears vetoes; applies governance diffs; owns provider billing
│
└── CHIEF OF STAFF (multi-team mode only) — human funnel (instruction)
    └── CEO BOT(s) — route, advise pacing, resolve by ledger precedent (instruction)
        └── RESEARCH → PM → UX → ENGINEER → QA
```

| Role | Owns (harness text) |
|---|---|
| Researcher | Evidence; does not recommend |
| PM | Problem brief with options |
| UX | User stories + rationale |
| Engineer | Code / diffs |
| QA | Test plans / gates |
| CEO | Routing, advisory resource pacing, precedent resolutions |
| Chief of Staff | Multi-team human funnel |

CEO “pacing” is **advisory** unless a gated MCP path refuses under the framework-unit meter ([§12.1](docs/capability-report.md#121-spend)).

---

## Spend (honest limits)

The framework can refuse gated MCP operations when recorded framework-visible units meet a wizard-configured numeric ceiling ([`spend.py`](mcp/adversarial_mcp/spend.py); [§12.1](docs/capability-report.md#121-spend)). This framework cannot see or limit what you spend with your model provider. Set a hard spending cap in your provider's billing console. This cap counts framework units only.

---

## Network and bind

- Wizard asks `network_permission`: `allow` | `deny` | `unknown`. **Unknown = no egress** ([§12.3](docs/capability-report.md#123-network-and-bind)).
- `scripts/messaging.py` delivers alerts only when permission is `allow` (and approval is present).
- MCP HTTP transport defaults to **`127.0.0.1`**. LAN bind requires explicit `--host` and prints a warning ([§12.3](docs/capability-report.md#123-network-and-bind)).

---

## Approval checkpoints

Listed subprocess / outbound / outside-write call sites refuse without `AG_APPROVAL=1`, `AG_APPROVAL_TOKEN` matching `runs/approval.token`, or `runs/approval.ok` ([§12.2](docs/capability-report.md#122-approval-checkpoints)). The operator creates `runs/approval.token`; the framework only reads it. On a successful token match, the framework best-effort `chmod 0600`s the file and prints a stderr warning if that chmod fails ([§12.10](docs/capability-report.md#1210-runsapprovaltoken-write--permissions)). Own-directory framework writes and agent runtimes outside these scripts remain **unchecked**.

---

## Install (framework)

You need [Git](https://git-scm.com/), [uv](https://docs.astral.sh/uv/), Python 3.11 or newer, and an agent host that can talk to an MCP server. On macOS, the built-in `python3` is 3.9 and will not work; use Homebrew's (`brew install python@3.12`).

To run the framework so agents cannot touch its files, see [docs/deployment-hardened.md](docs/deployment-hardened.md). On macOS a single script sets it up. It runs as root, so it must be run from a fresh, root-owned clone of a release tag, and it refuses an ordinary checkout. The guide has the exact commands.

1. **Clone the repository**

```bash
git clone https://github.com/paulthorson/agentic-governance.git
cd agentic-governance
```

2. **Install and start the MCP server** (stdio is the default)

```bash
cd mcp
uv sync
uv run adversarial-mcp
```

3. **Connect the server to your agent** 
   Point your MCP-capable agent host at the `adversarial-mcp` command from the step above — exact wiring depends on the host.

4. **Run the setup wizard** 
   From your agent, call `setup_wizard_start`, then answer with `setup_wizard_answer` until it finishes. The wizard writes config under `config/` (roster, budget, network permission, and related files).

More walkthroughs live under [`docs/onboarding/`](docs/onboarding/).

**Optional localhost metrics app:** The `dashboard/` folder is a local Next.js preview for improve metrics. It is **not required** to use the framework. Admin pages work only on localhost (remote identity login removed; localhost Host gate only). Marketing site: [https://www.agenticgovernance.app](https://www.agenticgovernance.app).

---

## Setup wizard (BYOA)

Conversational via MCP tools. It asks about your runtime, engine, budget model (framework units), roster, adversaries, escalation, quiet hours, autonomy, retries, research bounds, irreversible-action protection, **network permission**, alert channel, and data-source paths. When the roster includes a coordinating role, it can also offer a private-notes folder (private git or local folder) that stays off the public product tree. It writes `config/setup.md`, `config/roster.md`, persona blocks, and (when that role is present) `config/private-notes/`.

**Reconcile, never layer** when adopting existing agents. **Re-runnable.** Agents absent from the roster are outside this framework’s config — the framework cannot introspect arbitrary runtimes.

---

## Adversaries (judges)

Adversaries are instructed to review **blind** (neutral facts, not the worker’s pitch) and to treat customer-harm vetoes as human-cleared only. For tickets in the chain, the blind view is enforced in code: review claims, `ticket_list`, and `query_verdicts` omit the worker's summary and earlier verdict reasons ([§12.17](docs/capability-report.md#1217-deliverables-and-verdict-reasons-121)). Outside the chain, isolation is **process/instruction**, not a cryptographic wall ([§12.7](docs/capability-report.md#127-what-governance-does-not-mean)).

Domains ship under `adversarial-*/` (UX, engineer, QA, researcher, universal, prompt, security, privacy, compliance, product, ops, docs). Counts change as plugins are added; trust the tree and `scripts/validate.py`, not a marketing number.

---

## Documentation

| Doc | What |
|---|---|
| [`docs/capability-report.md`](docs/capability-report.md) | **What code actually does** (source of truth for capability claims) |
| [`docs/claim-alignment-plan.md`](docs/claim-alignment-plan.md) | Claim alignment plan |
| [`docs/Home.md`](docs/Home.md) | Docs overview |
| [`docs/agentic-governance-spec.md`](docs/agentic-governance-spec.md) | Framework spec (includes advisory sections) |
| [`docs/spec-addendum-01.md`](docs/spec-addendum-01.md) | Addendum |
| [`docs/deployment.md`](docs/deployment.md) | Remote MCP |
| [`docs/deployment-hardened.md`](docs/deployment-hardened.md) | Running the framework as its own OS user (macOS script, Linux steps) |
| [`docs/unattended-operation.md`](docs/unattended-operation.md) | Working through quiet hours, the morning brief, the medic, the review fallback |
| [`CHANGELOG.md`](CHANGELOG.md) | Release history |
| [`docs/adr/`](docs/adr/) | Architecture decisions |
| [`SECURITY.md`](SECURITY.md) | Reporting + security model (honest) |
| [`CONTRIBUTING.md`](CONTRIBUTING.md) | DCO + contribution rules |

---

## Tooling & CI

- `scripts/ticket.py` + `scripts/chain.py` — ticket store, chain state machine, stuck-ticket recovery ([ADR-0010](docs/adr/0010-chain-state-machine-and-recovery.md))
- `scripts/identity.py` + `scripts/integrity.py` — agent registry and tamper detection; `ticket.py doctor` reports what is enforced on your install ([ADR-0011](docs/adr/0011-verified-agent-identity.md), [ADR-0012](docs/adr/0012-tamper-detection.md))
- `scripts/events.py` — append-only event log ([schema](scripts/events.schema.md), [ADR-0009](docs/adr/0009-event-log-and-close-gate.md))
- `scripts/macos/` — hardened macOS install: `harden.sh` (installer), `agctl` (operator commands via sudo), `e2e-test.sh` (end-to-end test) ([ADR-0013](docs/adr/0013-macos-hardened-install.md))
- `scripts/medic.py` — diagnose and repair an install; `--symptom` matches an error to a known cause ([unattended operation](docs/unattended-operation.md))
- `scripts/decisions.py` + `scripts/morning_brief.py` — decision queue only a human resolves, and the Chief of Staff's morning brief ([ADR-0014](docs/adr/0014-unattended-operation-medic-and-review-fallback.md))
- `scripts/adversary_fallback.py` — provisional adversary review while the MCP server is unreachable (operator-only, per project, expires)
- `scripts/night_shift.py` + `scripts/autonomy.py` — one scheduled tick for a local or Cursor Cloud runner, and autonomy levels with automatic demotion
- `scripts/commit_policy.py` — whether an agent's commits carry a sign-off, from the operator's answer and the repo's own DCO rules
- `scripts/validate.py` — structure validator; `git apply --check` on patches requires approval when patches exist
- `.github/workflows/validate.yml` — validate, tests on Linux and macOS, the hardened install end to end on a real Mac, and gitleaks
- `scripts/messaging.py` — alerts (network permission + approval)
- `scripts/approval.py` — approval checkpoints
- `mcp/adversarial_mcp/spend.py` — framework-unit meter

---

## License

[Apache License 2.0](LICENSE). See also [NOTICE](NOTICE).
