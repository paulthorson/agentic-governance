#!/usr/bin/env python3
"""
One scheduled tick of unattended operation. Point your scheduler at this.

It works the same wherever it runs. The setup wizard records which runner the
team uses (``night_shift_runner``):

  local         a scheduler on the operator's machine (cron, launchd, or a
                local runner agent) runs it every 15 to 30 minutes
  cursor-cloud  a scheduled agent in the team's Cursor Cloud project runs it
                at the start of each scheduled session

Each tick, in order, and each step independent of the others:

  1. Chain recovery (``ticket.py recover``): expired claims go back to the
     queue, kick-back and lease limits escalate, stalls are flagged.
  2. Medic in unattended mode: repo repairs are applied, approval-gated
     repairs are queued for the morning brief, nothing waits.
  3. Morning brief, if quiet hours just ended and today's is not written yet.

It never starts agents and never grants anything. Whether a given agent may
start from a schedule is ``autonomy.py may-run <agent>``.

Usage:
  python3 scripts/night_shift.py                   # one tick
  python3 scripts/night_shift.py --json            # one tick, machine-readable summary
  python3 scripts/night_shift.py --print-schedule  # how to schedule it for the configured runner

Exit codes: 0 every step ran (findings are reported, not failures), 1 a step crashed.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import os
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import opsconfig  # noqa: E402

SCHEDULE = {
    "local": """Local runner. Add one line to the operator's crontab (crontab -e), using absolute paths:

  */20 * * * * cd {root} && /usr/bin/env python3 scripts/night_shift.py >> {runs}/night-shift.log 2>&1

On macOS a launchd agent with StartInterval 1200 does the same. A local runner agent
that already wakes on a schedule can call the same command instead.""",
    "cursor-cloud": """Cursor Cloud runner. In the team's Cursor Cloud project, schedule an agent with
this as the first instruction of every run:

  Run `python3 scripts/night_shift.py --runner cursor-cloud` from the framework
  checkout and read its output before taking any work. Then, for yourself, run
  `python3 scripts/autonomy.py may-run <your agent id>`; if it exits non-zero,
  stop and do nothing else this run.

Cloud workspaces are usually fresh on each run, so runtime state under runs/
(the decision queue, review-fallback state, autonomy log, briefs) is lost unless
AG_RUNS_DIR points at storage that persists between runs, or runs/ is a symlink
to such storage. The MCP server always writes to runs/ in the checkout, so the
symlink is the simpler choice when the server runs in the same workspace. Set
it up before the first unattended night, and run the medic to confirm.""",
}


def _quiet(fn, *a, **kw) -> tuple[Any, str]:
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        try:
            rv = fn(*a, **kw)
        except SystemExit as e:
            rv = e.code
    return rv, buf.getvalue()


def step_recover() -> dict[str, Any]:
    opsconfig.apply_runs_env()
    import ticket
    events_out = ticket._store().recover()
    return {"events": len(events_out or []),
            "escalated": sum(1 for e in events_out or [] if e.get("kind") == "ticket.escalated"),
            "stalled": sum(1 for e in events_out or [] if e.get("kind") == "ticket.stalled")}


def step_medic() -> dict[str, Any]:
    import medic
    rc, out = _quiet(medic.main, ["--fix", "--unattended", "--json"])
    try:
        rep = json.loads(out[out.index("{"):])
    except (ValueError, json.JSONDecodeError):
        return {"exit": rc, "note": "medic report not parseable; see runs/medic/last-report.json"}
    return {"exit": rc, "ok": rep.get("ok"), "counts": rep.get("counts"), "repairs": rep.get("repairs")}


def step_brief() -> dict[str, Any]:
    import morning_brief
    rc, out = _quiet(morning_brief.main, ["--if-due"])
    first = out.strip().splitlines()[0] if out.strip() else ""
    return {"exit": rc, "result": "not due" if first.startswith("not due") else "written", "detail": first}


def tick(runner: str | None) -> dict[str, Any]:
    summary: dict[str, Any] = {"ts": datetime.now(timezone.utc).isoformat(), "runner": runner,
                               "quiet_hours": opsconfig.is_quiet(), "steps": {}, "warnings": []}
    if runner == "cursor-cloud" and not os.environ.get("AG_RUNS_DIR") \
            and not (opsconfig.repo_root() / "runs").is_symlink():
        summary["warnings"].append("cursor-cloud runner without AG_RUNS_DIR: runs/ state may not survive "
                                   "between cloud runs")
    if runner is None:
        summary["warnings"].append("night_shift_runner is not set in config; re-run the setup wizard")
    for name, fn in (("recover", step_recover), ("medic", step_medic), ("brief", step_brief)):
        try:
            summary["steps"][name] = fn()
        except Exception as e:  # noqa: BLE001 - one failed step must not stop the others
            summary["steps"][name] = {"error": f"{type(e).__name__}: {e}",
                                      "trace": traceback.format_exc(limit=3)}
    summary["ok"] = not any("error" in v for v in summary["steps"].values())
    return summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="One unattended-operation tick")
    ap.add_argument("--runner", choices=["local", "cursor-cloud"], default=None,
                    help="override the configured runner")
    ap.add_argument("--print-schedule", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    runner = args.runner or opsconfig.night_runner()
    if args.print_schedule:
        if runner is None:
            print("night_shift_runner is not set. Re-run the setup wizard, or pass --runner local|cursor-cloud.\n")
            for k, v in SCHEDULE.items():
                print(f"[{k}]\n" + v.format(root=opsconfig.repo_root(), runs=opsconfig.runs_dir()) + "\n")
        else:
            print(SCHEDULE[runner].format(root=opsconfig.repo_root(), runs=opsconfig.runs_dir()))
        return 0
    s = tick(runner)
    if args.json:
        print(json.dumps(s, indent=2, default=str))
    else:
        print(f"night shift tick ({runner or 'runner unset'}, quiet hours: {'yes' if s['quiet_hours'] else 'no'})")
        for w in s["warnings"]:
            print(f"  WARN {w}")
        for k, v in s["steps"].items():
            print(f"  {k}: {v.get('error') or {kk: vv for kk, vv in v.items() if kk != 'trace'}}")
    return 0 if s["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
