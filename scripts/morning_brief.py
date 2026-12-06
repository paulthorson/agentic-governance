#!/usr/bin/env python3
"""
Morning brief: what happened while nobody was watching, and what needs a human.

The Chief of Staff runs this when quiet hours end (harnesses/chief-of-staff.md).
It reads only local state and writes one markdown file. It decides nothing:
every item that needs a human is listed with its options, the recommended
option, and the exact command that records the human's answer.

Sources (all under runs/, all read-only here):
  decisions.jsonl              the decision queue (decisions.py)
  in_review.json               tickets: blocked on a veto, escalated, in flight
  events.jsonl                 what moved since quiet hours began
  adversary-fallback*          provisional reviews waiting for the MCP review
  medic/last-report.json       install health
  framework spend meter        framework units only, never provider dollars

Usage:
  python3 scripts/morning_brief.py                 # print it and write runs/briefs/<date>.md
  python3 scripts/morning_brief.py --if-due        # only once per day, and only after quiet hours end
  python3 scripts/morning_brief.py --json
  python3 scripts/morning_brief.py --deliver       # also send the headline through messaging.py
                                                   # (network permission + approval gates apply)
  python3 scripts/morning_brief.py --since 2026-01-05T23:00

Exit codes: 0 written (or not due), 1 error.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import adversary_fallback  # noqa: E402
import autonomy  # noqa: E402
import decisions  # noqa: E402
import opsconfig  # noqa: E402

DONE_KINDS = {"ticket.closed"}
MOVE_KINDS = {"ticket.advanced", "ticket.kicked_back", "ticket.submitted", "ticket.verdict"}


def window_start(now: datetime, root: Path | None = None, since: str = "") -> datetime:
    if since:
        return datetime.fromisoformat(since)
    win = opsconfig.quiet_hours(root)
    if win is None:
        return now - timedelta(hours=24)
    return opsconfig.last_window_start(now, win)


def _tickets(root: Path | None) -> list[dict[str, Any]]:
    path = Path(os.environ.get("TICKET_FILE", opsconfig.runs_dir(root) / "in_review.json"))
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as e:
        return [{"identifier": "?", "title": f"ticket store unreadable: {e}", "state": "unreadable"}]
    return [t for t in data if isinstance(t, dict)] if isinstance(data, list) else []


def _events_since(start: datetime, root: Path | None) -> list[dict[str, Any]]:
    path = Path(os.environ.get("EVENT_LOG", opsconfig.runs_dir(root) / "events.jsonl"))
    if not path.exists():
        return []
    cutoff_ms = int(start.astimezone(timezone.utc).timestamp() * 1000) if start.tzinfo else \
        int(start.timestamp() * 1000)
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if int(ev.get("ts") or 0) >= cutoff_ms:
            out.append(ev)
    return out


def _medic(root: Path | None) -> dict[str, Any] | None:
    p = opsconfig.runs_dir(root) / "medic" / "last-report.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _spend(root: Path | None) -> dict[str, Any] | None:
    try:
        path = opsconfig.repo_root(root) / "mcp" / "adversarial_mcp" / "spend.py"
        spec = importlib.util.spec_from_file_location("ag_spend", path)
        mod = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(mod)
        return mod.spend_status(opsconfig.repo_root(root))
    except Exception:  # noqa: BLE001
        return None


def build(now: datetime | None = None, root: Path | None = None, since: str = "") -> dict[str, Any]:
    now = now or datetime.now()
    start = window_start(now, root, since)
    queue = decisions.open_items(root)
    queued_tickets = {i.get("ticket") for i in queue if i.get("ticket")}
    tickets = _tickets(root)

    # Blocked or escalated tickets that no bot queued are still the human's to see.
    unqueued = []
    for t in tickets:
        if t.get("state") in ("blocked", "escalated") and t.get("identifier") not in queued_tickets:
            last = t.get("lastVerdict") or {}
            if t["state"] == "blocked":
                unqueued.append({
                    "kind": "veto", "priority": "P1", "ticket": t["identifier"],
                    "question": f"{t['identifier']} ({t.get('title', '')}) is blocked on a veto: "
                                f"{', '.join(last.get('veto_hits') or []) or 'see the ticket'}.",
                    "options": ["A: keep it blocked and send it back for rework",
                                "B: clear the veto (you name yourself and the reason)"],
                    "recommend": "", "why": "a veto is a human judgment; no recommendation is made",
                    "approve_does": f"B runs: python3 scripts/ticket.py clear-veto {t['identifier']} "
                                    "--by \"<you>\" --reason \"<why>\" (needs approval)",
                    "blocks": f"{t['identifier']} at stage {t.get('stage')}", "id": t["identifier"],
                })
            else:
                unqueued.append({
                    "kind": "escalation", "priority": "P1", "ticket": t["identifier"],
                    "question": f"{t['identifier']} ({t.get('title', '')}) escalated: "
                                f"{t.get('escalationReason') or 'no reason recorded'}.",
                    "options": ["A: return it to a stage queue", "B: close or cancel it"],
                    "recommend": "", "why": "",
                    "approve_does": f"A runs: python3 scripts/ticket.py resolve {t['identifier']} "
                                    "--by \"<you>\" --reason \"<why>\" (needs approval)",
                    "blocks": f"{t['identifier']}", "id": t["identifier"],
                })

    evs = _events_since(start, root)
    done = sorted({e.get("ticket") for e in evs if e.get("kind") in DONE_KINDS and e.get("ticket")})
    moved = sorted({e.get("ticket") for e in evs if e.get("kind") in MOVE_KINDS and e.get("ticket")} - set(done))
    stalled = sorted({e.get("ticket") for e in evs if e.get("kind") == "ticket.stalled" and e.get("ticket")})
    kickbacks = sum(1 for e in evs if e.get("kind") == "ticket.kicked_back")
    in_flight: dict[str, int] = {}
    for t in tickets:
        s = t.get("state", "?")
        if s not in ("done",):
            in_flight[s] = in_flight.get(s, 0) + 1

    fb_states = adversary_fallback.all_status(root)
    fb_pending = adversary_fallback.pending(root, "*")
    medic = _medic(root)
    spend = _spend(root)

    actions = queue + unqueued
    return {
        "autonomy": {"starting_level": autonomy.starting_level(root), "below_start": autonomy.below_start(root)},
        "date": now.date().isoformat(),
        "generated": datetime.now(timezone.utc).isoformat(),
        "window_start": start.isoformat(),
        "quiet_hours_configured": opsconfig.quiet_hours(root) is not None,
        "actions": actions,
        "done": done,
        "moved": moved,
        "stalled": stalled,
        "kickbacks": kickbacks,
        "in_flight": in_flight,
        "fallback": {"projects": [{"project": f["project"], "active": bool(f.get("active")),
                                   "expired": bool(f.get("expired")), "expires": f.get("expires"),
                                   "reason": f.get("reason")} for f in fb_states if f.get("active")],
                     "pending": [{"id": r["id"], "project": r.get("project", "default"), "domain": r["domain"],
                                  "artifact": r["artifact"],
                                  "verdict": r.get("fallback_verdict") or r.get("scan_verdict")}
                                 for r in fb_pending]},
        "medic": None if medic is None else {
            "generated": medic.get("generated"), "ok": medic.get("ok"), "counts": medic.get("counts"),
            "errors": [f["message"] for f in medic.get("findings", []) if f.get("severity") == "error"]},
        "spend": spend,
    }


def render(b: dict[str, Any]) -> str:
    n = len(b["actions"])
    p0 = sum(1 for a in b["actions"] if a.get("priority") == "P0")
    head = ("Nothing needs you this morning." if n == 0 else
            f"{n} item{'s' if n != 1 else ''} need{'s' if n == 1 else ''} you" + (f", {p0} urgent." if p0 else "."))
    L = [f"# Morning brief, {b['date']}", "", head, ""]
    if not b["quiet_hours_configured"]:
        L += ["_Quiet hours are not configured, so this covers the last 24 hours._", ""]

    L += ["## Needs you", ""]
    if not n:
        L += ["Nothing. The queue is empty.", ""]
    for i, a in enumerate(b["actions"], 1):
        L.append(f"{i}. **[{a.get('priority', 'P1')}] {a['question']}**")
        meta = [a.get("kind", "")]
        if a.get("ticket"):
            meta.append(f"ticket {a['ticket']}")
        if a.get("blocks"):
            meta.append(f"blocks: {a['blocks']}")
        L.append(f"   - Why it's here: {'; '.join(m for m in meta if m)}")
        for o in a.get("options") or []:
            L.append(f"   - {o}")
        if a.get("recommend"):
            L.append(f"   - Recommended: {a['recommend']}" + (f", because {a['why']}" if a.get("why") else ""))
        if a.get("approve_does"):
            L.append(f"   - What approving does: {a['approve_does']}")
        if str(a.get("id", "")).startswith("D-"):
            L.append(f"   - Answer with: `python3 scripts/decisions.py resolve {a['id']} --answer \"<A/B/...>\" "
                     f"--by \"<you>\"`")
        L.append("")

    L += ["## Overnight", ""]
    L.append(f"- Finished: {', '.join(b['done']) if b['done'] else 'none'}")
    L.append(f"- Moved forward: {', '.join(b['moved']) if b['moved'] else 'none'}")
    if b["kickbacks"]:
        L.append(f"- Kicked back by reviewers: {b['kickbacks']} time(s)")
    if b["stalled"]:
        L.append(f"- Stalled, waiting on an agent that never came: {', '.join(b['stalled'])}")
    if b["in_flight"]:
        L.append("- Still open: " + ", ".join(f"{k} {v}" for k, v in sorted(b["in_flight"].items())))
    L.append("")

    L += ["## Health", ""]
    fb = b["fallback"]
    for f in fb["projects"]:
        if f["expired"]:
            L.append(f"- [{f['project']}] Review fallback EXPIRED at {f['expires']}: reviews are refused until the "
                     "MCP server is back or you renew it.")
        else:
            L.append(f"- [{f['project']}] Reviews run in fallback until {f['expires']} ({f['reason']}). "
                     "They are provisional.")
    if fb["pending"]:
        L.append(f"- {len(fb['pending'])} provisional review(s) still need the MCP review: "
                 + ", ".join(f"{p['id']} ({p['project']}/{p['domain']}: {p['artifact']})" for p in fb["pending"][:10]))
    a = b.get("autonomy") or {}
    for r in a.get("below_start", []):
        L.append(f"- {r['agent']} dropped to level {r['level']} of {r['start']} ({r['reason']})"
                 + ("; it can't start from a schedule until you restore it: "
                    f"`python3 scripts/autonomy.py restore {r['agent']} --to {r['start']} --by \"<you>\" "
                    "--reason \"<evidence>\"`" if r["level"] < autonomy.UNPROMPTED_LEVEL else "."))
    m = b["medic"]
    if m is None:
        L.append("- Medic has not run on this install. Run: `python3 scripts/medic.py`")
    else:
        c = m.get("counts") or {}
        L.append(f"- Medic ({m.get('generated', '?')}): {c.get('error', 0)} error(s), {c.get('warning', 0)} warning(s).")
        for e in m.get("errors", [])[:5]:
            L.append(f"  - {e}")
    s = b["spend"]
    if s and s.get("cap") is not None:
        L.append(f"- Framework units: {s['usage']:.0f} of {s['cap']:.0f} used (framework units only, not provider "
                 "dollars).")
    L.append("")
    return "\n".join(L)


def _already_written(path: Path) -> bool:
    return path.exists()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Write the Chief of Staff's morning brief")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--if-due", action="store_true", help="only after quiet hours end, once per day")
    ap.add_argument("--deliver", action="store_true", help="send the headline through messaging.py")
    ap.add_argument("--since", default="", help="ISO time to start from instead of the quiet-hours start")
    ap.add_argument("--no-write", action="store_true")
    args = ap.parse_args(argv)
    try:
        now = datetime.now()
        out = opsconfig.runs_dir() / "briefs" / f"{now.date().isoformat()}.md"
        if args.if_due:
            if opsconfig.is_quiet(now):
                print("not due: quiet hours are still on")
                return 0
            if _already_written(out):
                print(f"not due: {out} already written today")
                return 0
        b = build(now, since=args.since)
        text = render(b)
        if not args.no_write:
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text, encoding="utf-8")
        print(json.dumps(b, indent=2, default=str) if args.json else text)
        if args.deliver:
            from messaging import send_alert
            n = len(b["actions"])
            send_alert(f"Morning brief {b['date']}: {n} item(s) need you. Full brief: {out}")
        return 0
    except Exception as e:  # noqa: BLE001
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
