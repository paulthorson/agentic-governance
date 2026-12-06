#!/usr/bin/env python3
"""
Read-only helpers for the operator's wizard output (``config/setup.md``).

The medic, the decision queue, the review fallback, and the morning brief
all need the same few answers: quiet hours, what a P0 does during them, and
where runtime state lives. This module parses them in one place so the four
scripts cannot disagree about whether it is night.

It never writes config. Only the setup wizard writes ``config/``, and only a
human changes the answers.

Standard library only.
"""
from __future__ import annotations

import os
import re
from datetime import datetime, time as dtime, timedelta
from pathlib import Path

REPO_ROOT = Path(os.environ.get("ADVERSARIAL_ROOT", Path(__file__).resolve().parent.parent))


def repo_root(root: Path | None = None) -> Path:
    return Path(root) if root else REPO_ROOT


def runs_dir(root: Path | None = None) -> Path:
    """Runtime state. ``AG_RUNS_DIR`` overrides (tests, hardened installs)."""
    env = os.environ.get("AG_RUNS_DIR")
    return Path(env) if env else repo_root(root) / "runs"


def apply_runs_env() -> None:
    """When ``AG_RUNS_DIR`` is set, point the older stores (tickets, verdicts,
    events) at it too, unless they were set on their own. Call before
    importing ``ticket``/``chain``, which read these at import time."""
    env = os.environ.get("AG_RUNS_DIR")
    if not env:
        return
    for key, name in (("TICKET_FILE", "in_review.json"), ("VERDICT_LOG", "verdicts.jsonl"),
                      ("EVENT_LOG", "events.jsonl")):
        os.environ.setdefault(key, str(Path(env) / name))


def setup_path(root: Path | None = None) -> Path:
    return repo_root(root) / "config" / "setup.md"


def read_sections(root: Path | None = None) -> dict[str, list[str]]:
    """Return ``{section title (lowercase): [bullet bodies]}`` from setup.md.

    A missing or unreadable file is an empty dict: callers treat every answer
    as unset, which is the conservative reading.
    """
    p = setup_path(root)
    out: dict[str, list[str]] = {}
    try:
        text = p.read_text(encoding="utf-8")
    except OSError:
        return out
    section = ""
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("## "):
            section = s[3:].strip().lower()
            out.setdefault(section, [])
            continue
        if section and s.startswith("- "):
            out[section].append(s[2:].strip())
    return out


def _unset(value: str | None) -> bool:
    return not value or value.strip().lower() in ("(unset)", "unset", "none", "")


def quiet_hours(root: Path | None = None) -> tuple[dtime, dtime] | None:
    """Parse the quiet-hours window, e.g. ``23:00-08:00``. None when unset."""
    bullets = read_sections(root).get("quiet hours", [])
    for b in bullets:
        if b.lower().startswith("p0 behavior"):
            continue
        if _unset(b):
            return None
        m = re.search(r"(\d{1,2}):?(\d{2})?\s*[-–to]+\s*(\d{1,2}):?(\d{2})?", b)
        if not m:
            return None
        h1, m1, h2, m2 = m.group(1), m.group(2) or "00", m.group(3), m.group(4) or "00"
        try:
            return dtime(int(h1) % 24, int(m1)), dtime(int(h2) % 24, int(m2))
        except ValueError:
            return None
    return None


def p0_behavior(root: Path | None = None) -> str:
    """``interrupt`` or ``defer``. Unset reads as ``defer``: the quieter choice."""
    for b in read_sections(root).get("quiet hours", []):
        if b.lower().startswith("p0 behavior"):
            val = b.split(":", 1)[-1].strip().lower()
            if val in ("interrupt", "defer"):
                return val
    return "defer"


def in_window(now: datetime, window: tuple[dtime, dtime]) -> bool:
    """True when ``now`` (local wall clock) falls inside the window.
    Handles windows that cross midnight."""
    start, end = window
    t = now.time()
    if start == end:
        return False
    if start < end:
        return start <= t < end
    return t >= start or t < end


def is_quiet(now: datetime | None = None, root: Path | None = None) -> bool:
    """True during configured quiet hours. Unset quiet hours = never quiet."""
    window = quiet_hours(root)
    if window is None:
        return False
    return in_window(now or datetime.now(), window)


def last_window_start(now: datetime, window: tuple[dtime, dtime]) -> datetime:
    """The most recent moment quiet hours began, at or before ``now``. The
    morning brief covers everything since then."""
    start, _ = window
    candidate = now.replace(hour=start.hour, minute=start.minute, second=0, microsecond=0)
    if candidate > now:
        candidate -= timedelta(days=1)
    return candidate


def retry_count(root: Path | None = None) -> int | None:
    for b in read_sections(root).get("retry budgets (a3)", []):
        if b.lower().startswith("retry count"):
            m = re.search(r"\d+", b.split(":", 1)[-1])
            return int(m.group(0)) if m else None
    return None


def autonomy_starting_level(root: Path | None = None) -> int | None:
    for b in read_sections(root).get("autonomy ladder (a2)", []):
        if b.lower().startswith("starting level"):
            m = re.search(r"\d", b.split(":", 1)[-1])
            return int(m.group(0)) if m else None
    return None


def _bullet_value(section: str, key: str, root: Path | None = None) -> str | None:
    for b in read_sections(root).get(section, []):
        if b.lower().startswith(key):
            val = b.split(":", 1)[-1].strip().lower()
            return None if _unset(val) else val
    return None


def night_runner(root: Path | None = None) -> str | None:
    """Where scheduled night jobs run: ``local`` or ``cursor-cloud``. None when unset."""
    val = _bullet_value("unattended operation", "runner", root)
    return val if val in ("local", "cursor-cloud") else None


def commit_signoff(root: Path | None = None) -> str:
    """``auto`` (follow each repo's own rules), ``always``, or ``never``. Unset reads as ``auto``."""
    val = _bullet_value("commit sign-off", "policy", root)
    return val if val in ("auto", "always", "never") else "auto"
