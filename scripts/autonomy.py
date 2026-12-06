#!/usr/bin/env python3
"""
Autonomy levels at runtime: every bot starts where the operator set it, and
drops a level automatically when it fails at that level (spec A2.3).

The operator sets the starting level for every bot in the setup wizard
(``autonomy_starting_level``). An install that runs unattended through quiet
hours sets it to 3 ("run unprompted", A2.1), because only a Level 3 bot may
start from a schedule. This module is what keeps that safe: a bot that fails
loses the level without anyone deciding anything, and only a human gives it
back.

  effective level = starting level from config, then each recorded demotion
                    (-1, floor 0) and each human restore, in order

What demotes a bot automatically (wired in the scripts that see the failure):
  - ``decisions.py add --kind retry_exhausted --agent X``: X used up its retry
    budget (A3)
  - ``adversary_fallback.py rereviewed`` when the MCP review disagrees with a
    provisional fallback verdict: the agent that recorded that verdict
  - anyone calling ``autonomy.py demote`` (the CEO bot, per its harness, when a
    bot fails at its level). Demotion is always the safe direction, so it
    needs no approval.

What restores a level: ``autonomy.py restore`` with operator approval, a
named human, and the evidence (A2.2). A restore never goes above the
configured starting level; raising that is a wizard answer.

Before a scheduled run starts a bot, the runner asks:

  python3 scripts/autonomy.py may-run <agent>     # exit 0 = Level 3 or above, 1 = not

State: ``runs/autonomy.jsonl`` (append-only). Every change is mirrored to the
event log as ``autonomy.demoted`` / ``autonomy.restored``.

Usage:
  python3 scripts/autonomy.py level <agent>
  python3 scripts/autonomy.py list
  python3 scripts/autonomy.py demote <agent> --reason "kick-back limit on T-4"
  python3 scripts/autonomy.py restore <agent> --to 3 --by "Name" --reason "5 clean runs since"  # approval
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import events  # noqa: E402
import opsconfig  # noqa: E402
from approval import ApprovalRequired, require_approval  # noqa: E402

UNPROMPTED_LEVEL = 3
DEFAULT_START = 1  # A2.4: the default starting level when config says nothing


def log_path(root: Path | None = None) -> Path:
    return opsconfig.runs_dir(root) / "autonomy.jsonl"


def starting_level(root: Path | None = None) -> int:
    lvl = opsconfig.autonomy_starting_level(root)
    return DEFAULT_START if lvl is None else max(0, min(4, lvl))


def _records(root: Path | None = None) -> list[dict[str, Any]]:
    p = log_path(root)
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def history(agent: str, root: Path | None = None) -> list[dict[str, Any]]:
    return [r for r in _records(root) if r.get("agent") == agent]


def level(agent: str, root: Path | None = None) -> int:
    lvl = starting_level(root)
    for r in history(agent, root):
        if r.get("op") == "demoted":
            lvl = max(0, lvl - 1)
        elif r.get("op") == "restored":
            lvl = min(starting_level(root), int(r.get("to", lvl)))
    return lvl


def may_run_unprompted(agent: str, root: Path | None = None) -> bool:
    return level(agent, root) >= UNPROMPTED_LEVEL


def below_start(root: Path | None = None) -> list[dict[str, Any]]:
    """Agents whose level is under the configured start, with their latest demotion."""
    start = starting_level(root)
    out = []
    for agent in sorted({r.get("agent") for r in _records(root) if r.get("agent")}):
        lvl = level(agent, root)
        if lvl < start:
            last = [r for r in history(agent, root) if r.get("op") == "demoted"][-1:]
            out.append({"agent": agent, "level": lvl, "start": start,
                        "reason": last[0].get("reason") if last else "", "since": last[0].get("ts") if last else ""})
    return out


def _append(rec: dict[str, Any], root: Path | None) -> None:
    p = log_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    with events.file_lock(p):
        with p.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec) + "\n")
    try:
        events.emit(f"autonomy.{rec['op']}",
                    path=Path(os.environ.get("EVENT_LOG", opsconfig.runs_dir(root) / "events.jsonl")),
                    agent_id=rec["agent"], outcome=str(rec["to"]),
                    data={"from": rec["from"], "to": rec["to"], "reason": rec.get("reason", ""),
                          "by": rec.get("by", "")})
    except Exception as e:  # noqa: BLE001
        print(f"WARN: autonomy change not mirrored to the event log ({e})", file=sys.stderr)


def demote(agent: str, *, reason: str, source: str = "", root: Path | None = None) -> dict[str, Any]:
    """Drop one level. No approval: demotion is always the safe direction (A2.3)."""
    if not agent.strip():
        raise ValueError("demote needs the agent id")
    before = level(agent, root)
    rec = {"op": "demoted", "agent": agent, "from": before, "to": max(0, before - 1),
           "reason": reason, "source": source, "ts": datetime.now(timezone.utc).isoformat()}
    _append(rec, root)
    return rec


def restore(agent: str, *, to: int, by: str, reason: str, root: Path | None = None) -> dict[str, Any]:
    """Give a level back. Human only (operator approval), never above the configured start."""
    start = starting_level(root)
    if to > start:
        raise ValueError(f"the configured starting level is {start}; raising it is a setup-wizard answer")
    if not by.strip() or not reason.strip():
        raise ValueError("restore needs --by (the human) and --reason (the evidence, A2.2)")
    before = level(agent, root)
    if to <= before:
        raise ValueError(f"{agent} is already at level {before}")
    require_approval("autonomy_restore", opsconfig.repo_root(root), consume=True)
    rec = {"op": "restored", "agent": agent, "from": before, "to": to, "by": by, "reason": reason,
           "ts": datetime.now(timezone.utc).isoformat()}
    _append(rec, root)
    return rec


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Runtime autonomy levels: automatic demotion, human restore")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("level")
    p.add_argument("agent")
    p = sub.add_parser("may-run", help="exit 0 if the agent may start from a schedule (Level 3+)")
    p.add_argument("agent")
    sub.add_parser("list", help="agents below the configured starting level")
    p = sub.add_parser("demote")
    p.add_argument("agent")
    p.add_argument("--reason", required=True)
    p = sub.add_parser("restore", help="operator approval required")
    p.add_argument("agent")
    p.add_argument("--to", type=int, required=True)
    p.add_argument("--by", required=True)
    p.add_argument("--reason", required=True)
    args = ap.parse_args(argv)
    try:
        if args.cmd == "level":
            print(level(args.agent))
        elif args.cmd == "may-run":
            ok = may_run_unprompted(args.agent)
            print(f"{args.agent}: level {level(args.agent)}; " +
                  ("may run unprompted" if ok else "may not start from a schedule (needs level 3)"))
            return 0 if ok else 1
        elif args.cmd == "list":
            rows = below_start()
            if not rows:
                print(f"every agent is at its starting level ({starting_level()})")
            for r in rows:
                print(f"{r['agent']}: level {r['level']} of {r['start']} since {r['since']} ({r['reason']})")
        elif args.cmd == "demote":
            r = demote(args.agent, reason=args.reason, source="cli")
            print(f"{args.agent} demoted {r['from']} -> {r['to']}: {args.reason}")
        elif args.cmd == "restore":
            r = restore(args.agent, to=args.to, by=args.by, reason=args.reason)
            print(f"{args.agent} restored {r['from']} -> {r['to']} by {args.by}")
        return 0
    except ApprovalRequired as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 3
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
