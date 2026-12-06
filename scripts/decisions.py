#!/usr/bin/env python3
"""
Decision queue: how work keeps moving when it needs a human who is not there.

Unattended operation (spec addendum A25) has one rule underneath it: a bot
that reaches something only a human can decide does not wait. It writes the
decision here, stages any irreversible step, and goes back to other work.
The Chief of Staff's morning brief reads this queue and turns every open item
into an action item for the human.

What goes in the queue (``--kind``):

  veto            a ticket is blocked on a customer-harm or other domain veto
  irreversible    a staged action that sends, publishes, deletes, spends, or
                  changes production or permissions (A1.1 "stage and stop")
  escalation      a mandatory escalation (CEO harness 10.3) or a novel case
  major_event     something a human must know about now or first thing
                  (outage, suspected leak, spend cap hit, tamper report)
  retry_exhausted a retry budget ran out (A3); the failure record travels here,
                  and the named --agent drops one autonomy level (autonomy.py)
  rereview        work that passed only a fallback review and needs the real one
  repair          a medic repair that needs operator approval to apply
  other           anything else a bot may not decide alone

Each item is decision-ready: one-line question, labeled options, the option
the bot recommends and why, what approving it would do, and what it blocks.

Storage is ``runs/decisions.jsonl``: append-only, one JSON line per event
(``opened`` / ``resolved``). The current state is a replay of the lines.
Nothing here is committed to git (``runs/`` is ignored).

Resolving is human-only. ``resolve`` refuses without operator approval
(``approval.py``), so an agent cannot answer its own question. That is the
point of the queue: bots never wait, and they never decide what is not theirs.

P0 items: when quiet-hours P0 behavior is ``interrupt`` (or it is not quiet
hours), ``add --priority P0`` also attempts an alert through
``messaging.py``, which keeps its own network-permission and approval gates.
With ``defer``, a P0 waits at the head of the morning brief.

Usage:
  python3 scripts/decisions.py add --kind veto --ticket T-12 \\
      --question "Ship the export with the veto on its empty state?" \\
      --option "A: keep blocked" --option "B: clear the veto" \\
      --recommend A --why "the empty state strands screen-reader users" \\
      --approve-does "nothing ships; T-12 stays blocked" --blocks "T-12 release" \\
      --agent ux-1
  python3 scripts/decisions.py list [--open] [--json]
  python3 scripts/decisions.py resolve D-3 --answer "A" --by "Operator Name"   # needs approval

Exit codes: 0 ok, 1 usage/not found, 3 approval required.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import events  # noqa: E402
import opsconfig  # noqa: E402
from approval import ApprovalRequired, require_approval  # noqa: E402

KINDS = ("veto", "irreversible", "escalation", "major_event", "retry_exhausted",
         "rereview", "repair", "other")
PRIORITIES = ("P0", "P1", "P2")
# Order of items in the brief: what can hurt soonest first.
KIND_ORDER = {k: i for i, k in enumerate(
    ("major_event", "veto", "irreversible", "escalation", "retry_exhausted", "repair", "rereview", "other"))}


def _append_line(path: Path, record: dict[str, Any]) -> None:
    """Append one JSON line. The caller already holds ``events.file_lock(path)``
    (``events.append_jsonl`` would take the same lock again and wait on itself)."""
    with Path(path).open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")


def queue_path(root: Path | None = None) -> Path:
    env = os.environ.get("AG_DECISION_QUEUE")
    return Path(env) if env else opsconfig.runs_dir(root) / "decisions.jsonl"


def _now_iso(ts: float | None = None) -> str:
    return datetime.fromtimestamp(ts if ts is not None else time.time(), timezone.utc).isoformat()


def _read_lines(root: Path | None = None) -> list[dict[str, Any]]:
    p = queue_path(root)
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            print(f"WARN: skipped a malformed line in {p}", file=sys.stderr)
    return out


def load(root: Path | None = None) -> list[dict[str, Any]]:
    """Replay the queue into its current items, oldest first."""
    items: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for rec in _read_lines(root):
        ident = rec.get("id")
        if not ident:
            continue
        if rec.get("op") == "opened":
            item = {k: v for k, v in rec.items() if k != "op"}
            item["status"] = "open"
            items[ident] = item
            order.append(ident)
        elif rec.get("op") == "resolved" and ident in items:
            items[ident]["status"] = "resolved"
            items[ident]["resolution"] = {k: rec.get(k) for k in ("answer", "by", "note", "ts")}
    return [items[i] for i in order]


def open_items(root: Path | None = None) -> list[dict[str, Any]]:
    items = [i for i in load(root) if i["status"] == "open"]
    return sorted(items, key=lambda i: (PRIORITIES.index(i.get("priority", "P1")),
                                        KIND_ORDER.get(i.get("kind", "other"), 99),
                                        i.get("ts", "")))


def _next_id(root: Path | None = None) -> str:
    n = sum(1 for r in _read_lines(root) if r.get("op") == "opened")
    return f"D-{n + 1}"


def add(*, kind: str, question: str, options: list[str] | None = None, recommend: str = "",
        why: str = "", approve_does: str = "", blocks: str = "", ticket: str = "",
        team: str = "", agent: str = "", priority: str = "P1", source: str = "",
        root: Path | None = None, now: float | None = None) -> dict[str, Any]:
    """Queue one decision. Returns the stored item."""
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    if priority not in PRIORITIES:
        raise ValueError(f"priority must be one of {', '.join(PRIORITIES)}")
    if not question.strip():
        raise ValueError("a decision needs a one-line question")
    p = queue_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    with events.file_lock(p):
        item = {
            "op": "opened",
            "id": _next_id(root),
            "uid": uuid.uuid4().hex,
            "ts": _now_iso(now),
            "kind": kind,
            "priority": priority,
            "question": question.strip(),
            "options": options or [],
            "recommend": recommend,
            "why": why,
            "approve_does": approve_does,
            "blocks": blocks,
            "ticket": ticket,
            "team": team,
            "agent": agent,
            "source": source,
            "queued_during_quiet_hours": opsconfig.is_quiet(root=root),
        }
        _append_line(p, item)
    _emit("decision.queued", item, root)
    out = {**{k: v for k, v in item.items() if k != "op"}, "status": "open"}
    if kind == "retry_exhausted" and agent:
        # A2.3: failing at a level costs the level, with no human decision needed.
        import autonomy
        out["demoted"] = autonomy.demote(agent, reason=f"retry budget exhausted ({ticket or item['id']})",
                                         source=f"decision {item['id']}", root=root)
    return out


def resolve(ident: str, *, answer: str, by: str, note: str = "", root: Path | None = None,
            now: float | None = None) -> dict[str, Any]:
    """Record a human's answer. Refuses without operator approval."""
    current = {i["id"]: i for i in load(root)}
    if ident not in current:
        raise KeyError(f"no decision {ident}")
    if current[ident]["status"] != "open":
        raise ValueError(f"{ident} is already resolved")
    if not by.strip() or not answer.strip():
        raise ValueError("resolve needs --answer and --by (the human who decided)")
    require_approval("decision_resolve", opsconfig.repo_root(root), consume=True)
    p = queue_path(root)
    rec = {"op": "resolved", "id": ident, "ts": _now_iso(now), "answer": answer, "by": by, "note": note}
    with events.file_lock(p):
        _append_line(p, rec)
    _emit("decision.resolved", {**current[ident], **rec}, root)
    return rec


def _emit(kind: str, item: dict[str, Any], root: Path | None) -> None:
    """Mirror queue activity into the hash-chained event log. Best effort: a
    queue entry that exists is worth more than a failed log line."""
    try:
        events.emit(
            kind,
            path=Path(os.environ.get("EVENT_LOG", opsconfig.runs_dir(root) / "events.jsonl")),
            ticket=item.get("ticket") or None,
            agent_id=item.get("agent") or item.get("by") or None,
            outcome=item.get("kind") if kind == "decision.queued" else "resolved",
            data={"decision": item.get("id"), "priority": item.get("priority"),
                  "question": item.get("question", "")[:300]},
        )
    except Exception as e:  # noqa: BLE001
        print(f"WARN: decision not mirrored to the event log ({e})", file=sys.stderr)


def maybe_page(item: dict[str, Any], root: Path | None = None) -> str:
    """For a P0: alert now unless quiet hours say defer. Returns what happened."""
    if item.get("priority") != "P0":
        return "not P0"
    if opsconfig.is_quiet(root=root) and opsconfig.p0_behavior(root) == "defer":
        return "deferred to the morning brief (quiet hours, P0 behavior = defer)"
    try:
        from messaging import send_alert
        sent = send_alert(f"P0 decision {item['id']}: {item['question']}")
    except Exception as e:  # noqa: BLE001
        return f"alert failed ({e}); item stays at the head of the brief"
    return "alert sent" if sent else "alert not delivered (see stderr); item stays at the head of the brief"


def _fmt(item: dict[str, Any]) -> str:
    lines = [f"{item['id']} [{item.get('priority')}] [{item.get('kind')}] {item['question']}"]
    if item.get("ticket"):
        lines.append(f"    ticket: {item['ticket']}")
    for o in item.get("options") or []:
        lines.append(f"    option: {o}")
    if item.get("recommend"):
        lines.append(f"    recommended: {item['recommend']}" + (f" ({item['why']})" if item.get("why") else ""))
    if item.get("approve_does"):
        lines.append(f"    approving does: {item['approve_does']}")
    if item.get("blocks"):
        lines.append(f"    blocks: {item['blocks']}")
    if item["status"] != "open":
        r = item.get("resolution") or {}
        lines.append(f"    RESOLVED by {r.get('by')}: {r.get('answer')}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Queue decisions for a human instead of waiting for one")
    sub = ap.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("add", help="queue a decision (any agent)")
    a.add_argument("--kind", required=True, choices=KINDS)
    a.add_argument("--question", required=True)
    a.add_argument("--option", action="append", default=[], help="repeat for each labeled option")
    a.add_argument("--recommend", default="", help="the option the bot recommends")
    a.add_argument("--why", default="", help="one line: why that option")
    a.add_argument("--approve-does", dest="approve_does", default="",
                   help="the specific action approval would trigger")
    a.add_argument("--blocks", default="", help="what is waiting on this")
    a.add_argument("--ticket", default="")
    a.add_argument("--team", default="")
    a.add_argument("--agent", default="")
    a.add_argument("--priority", default="P1", choices=PRIORITIES)
    a.add_argument("--json", action="store_true")

    ls = sub.add_parser("list", help="show the queue")
    ls.add_argument("--open", action="store_true", help="open items only")
    ls.add_argument("--json", action="store_true")

    r = sub.add_parser("resolve", help="record a human's answer (operator approval required)")
    r.add_argument("id")
    r.add_argument("--answer", required=True)
    r.add_argument("--by", required=True, help="the human who decided")
    r.add_argument("--note", default="")

    args = ap.parse_args(argv)
    try:
        if args.cmd == "add":
            item = add(kind=args.kind, question=args.question, options=args.option,
                       recommend=args.recommend, why=args.why, approve_does=args.approve_does,
                       blocks=args.blocks, ticket=args.ticket, team=args.team, agent=args.agent,
                       priority=args.priority)
            paged = maybe_page(item)
            if args.json:
                print(json.dumps({**item, "page": paged}, indent=2))
            else:
                print(f"queued {item['id']} ({item['kind']}, {item['priority']}). {paged}. "
                      "Do not wait on it: stage any irreversible step and take the next piece of work.")
            return 0
        if args.cmd == "list":
            items = open_items() if args.open else load()
            if args.json:
                print(json.dumps(items, indent=2))
            elif not items:
                print("decision queue is empty")
            else:
                print("\n".join(_fmt(i) for i in items))
            return 0
        if args.cmd == "resolve":
            rec = resolve(args.id, answer=args.answer, by=args.by, note=args.note)
            print(f"{args.id} resolved by {rec['by']}: {rec['answer']}")
            return 0
    except ApprovalRequired as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 3
    except (KeyError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    sys.exit(main())
