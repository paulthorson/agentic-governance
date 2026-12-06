#!/usr/bin/env python3
"""
Medic: diagnose a broken install, repair what is safe to repair, and say
plainly what only a person can fix.

Modeled on the "doctor" pattern from agent runtimes: a fixed list of checks,
each with an id, a severity, a message, and a fix hint; an optional repair
per check; a read-only mode; and a JSON report that other tools (the morning
brief, a CI job, another agent) can read.

Modes:
  python3 scripts/medic.py                 # diagnose; write runs/medic/last-report.json
  python3 scripts/medic.py --lint          # diagnose only; write nothing at all
  python3 scripts/medic.py --fix           # apply safe repairs, then diagnose again
  python3 scripts/medic.py --json          # machine-readable report on stdout
  python3 scripts/medic.py --symptom "MCP server blocked by your team admin"
                                           # match an error message to a known cause
  python3 scripts/medic.py --project ~/code/my-product   # also check that repo's MCP wiring
  python3 scripts/medic.py --probe         # also import the MCP server in its own venv

Repairs come in three scopes:

  repo       inside this checkout, reversible, never governance law: create
             runs/, rebuild the generated flat agents/ + skills/ layer.
             Applied by --fix. Anything overwritten is copied to
             runs/medic/backups/<timestamp>/ first.
  outside    a file outside this checkout, e.g. a client's mcp.json. Needs
             operator approval (approval.py), backs the file up first.
  install    runs a package install (uv sync). Needs operator approval; it
             reaches the network.

With --unattended (or during quiet hours), a repair that needs approval is
never attempted and never waited on: it is queued in the decision queue as a
``repair`` item for the morning brief.

The medic never edits the constitution, a harness, config/, or a calibration
ledger. When the fix is "answer the setup wizard again" or "an admin changes
a policy", it says so and stops.

Exit codes: 0 no errors (warnings allowed unless --strict), 1 errors found,
2 the medic itself failed before it could report.
"""
from __future__ import annotations

import argparse
import contextlib
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import traceback
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
import opsconfig  # noqa: E402
from approval import ApprovalRequired, require_approval  # noqa: E402

SCHEMA_VERSION = 1
MIN_PYTHON = (3, 11)
PLACEHOLDER = "/absolute/path/to"
SERVER_MARKERS = ("adversarial-mcp", "adversarial_mcp")

# ---------------------------------------------------------------------------
# Known causes: error text seen in the field -> what it means and who fixes it
# ---------------------------------------------------------------------------

KNOWN_ISSUES: list[dict[str, str]] = [
    {
        "id": "client-policy-allowlist",
        "match": r"(blocked|disabled|not allowed|not permitted).{0,60}(admin|administrator|organi[sz]ation|team|policy)"
                 r"|(admin|team|organi[sz]ation).{0,40}(allow ?list|allowlist|whitelist)"
                 r"|not (on|in) (the |your )?(team |org(ani[sz]ation)? )?(allow ?list|allowlist)",
        "diagnosis": "The MCP client is refusing the server because of an admin policy (an MCP allow list "
                     "or similar), not because the install is broken. Nothing on this machine can change it.",
        "fix": "An admin of the client's team or organization adds the governance server to the MCP allow "
               "list, using the exact command and arguments from your mcp.json. Until then, have the "
               "operator turn on the review fallback: python3 scripts/adversary_fallback.py on --reason "
               "\"client policy blocks MCP\" --by \"<name>\" --days 7",
        "who": "client admin",
    },
    {
        "id": "extension-not-approved",
        "match": r"(extension|mcp server|plugin).{0,60}(not (been )?(approved|enabled)|pending (approval|review))",
        "diagnosis": "The organization has not approved the extension or MCP server for this client yet.",
        "fix": "Whoever owns the approval request follows it up. Agents keep working: reviews run in "
               "fallback (if the operator turned it on) and everything else continues.",
        "who": "organization approver",
    },
    {
        "id": "uv-not-on-path",
        "match": r"spawn uv ENOENT|uv: command not found|command not found: uv|'uv' is not recognized|"
                 r"No such file or directory.{0,20}\buv\b",
        "diagnosis": "The client can't find `uv`. Desktop apps often don't inherit the PATH your terminal has.",
        "fix": "Put the absolute path to uv in mcp.json (`which uv` shows it), or run medic --fix with approval "
               "to rewrite it.",
        "who": "operator",
    },
    {
        "id": "placeholder-path",
        "match": re.escape(PLACEHOLDER),
        "diagnosis": "mcp.json still has the placeholder path from the onboarding example.",
        "fix": "Replace it with the real path to this repo's mcp/ folder (medic --fix does this with approval).",
        "who": "operator",
    },
    {
        "id": "python-too-old",
        "match": r"requires-python|Python 3\.(9|10)\b|python_version|>=\s*3\.11",
        "diagnosis": "The Python that ran the install is older than 3.11. macOS ships 3.9.",
        "fix": "Install Python 3.11 or newer (e.g. brew install python@3.12) and re-run uv sync in mcp/.",
        "who": "operator",
    },
    {
        "id": "mcp-module-missing",
        "match": r"No module named '?mcp'?|ModuleNotFoundError.{0,40}mcp",
        "diagnosis": "The MCP server's dependencies are not installed in the environment that started it.",
        "fix": "cd mcp && uv sync (or medic --fix with approval).",
        "who": "operator",
    },
    {
        "id": "server-crashed-on-start",
        "match": r"Client closed|MCP error -32000|Connection closed|failed to start|server exited",
        "diagnosis": "The server process started and died. The client only shows that it closed.",
        "fix": "Run the exact command from mcp.json in a terminal (uv --directory <repo>/mcp run adversarial-mcp) "
               "to see the real error, then run medic --symptom with that error.",
        "who": "operator",
    },
    {
        "id": "approval-checkpoint",
        "match": r"Approval required for '",
        "diagnosis": "An approval checkpoint did its job: this step is operator-only by design.",
        "fix": "Agents queue it (decisions.py add) and move on. The operator approves it from the morning brief.",
        "who": "operator",
    },
    {
        "id": "tamper-detected",
        "match": r"TamperDetected|tamper|does not match the last committed state",
        "diagnosis": "The ticket store or event log was changed outside the framework. Writes are stopped on purpose.",
        "fix": "Operator runs python3 scripts/ticket.py verify, investigates, then ticket.py integrity accept "
               "--by <name> --reason <why>. The medic never accepts state on anyone's behalf.",
        "who": "operator",
    },
    {
        "id": "spend-cap",
        "match": r"SpendCapExceeded|spend_cap|spend cap",
        "diagnosis": "The framework-unit ceiling was reached; gated MCP reviews refuse until it changes.",
        "fix": "Operator raises the ceiling by re-running the setup wizard, or waits for the next budget period.",
        "who": "operator",
    },
    {
        "id": "review-fallback-expired",
        "match": r"review fallback is expired",
        "diagnosis": "The temporary review fallback reached its expiry date.",
        "fix": "Fix the MCP connection (medic, then the client admin), or have the operator renew fallback "
               "for a set number of days.",
        "who": "operator",
    },
]


def match_symptom(text: str) -> list[dict[str, str]]:
    return [k for k in KNOWN_ISSUES if re.search(k["match"], text, re.IGNORECASE)]


# ---------------------------------------------------------------------------
# Findings and repairs
# ---------------------------------------------------------------------------

@dataclass
class Finding:
    check_id: str
    severity: str  # error | warning | info
    message: str
    fix_hint: str = ""
    path: str = ""
    repair: str = ""        # repair id, if one exists
    repair_scope: str = ""  # repo | outside | install
    repaired: bool = False
    repair_note: str = ""

    def public(self) -> dict[str, Any]:
        d = asdict(self)
        return {k: v for k, v in d.items() if v not in ("", None, False) or k in ("check_id", "severity", "message")}


@dataclass
class Ctx:
    root: Path
    projects: list[Path] = field(default_factory=list)
    probe: bool = False
    findings: list[Finding] = field(default_factory=list)
    checks_run: list[str] = field(default_factory=list)
    repair_args: dict[str, dict[str, Any]] = field(default_factory=dict)

    def add(self, f: Finding, **repair_args: Any) -> None:
        if f.repair and repair_args:
            self.repair_args[f"{f.check_id}:{f.path}"] = repair_args
        self.findings.append(f)


CHECKS: list[tuple[str, Callable[[Ctx], None]]] = []


def check(check_id: str):
    def deco(fn):
        CHECKS.append((check_id, fn))
        return fn
    return deco


# -- environment ------------------------------------------------------------

@check("env.python")
def _python(ctx: Ctx) -> None:
    v = sys.version_info
    if (v.major, v.minor) < MIN_PYTHON:
        ctx.add(Finding("env.python", "error", f"Python {v.major}.{v.minor} is too old; the framework needs 3.11+.",
                        "Install Python 3.11 or newer (macOS: brew install python@3.12) and run the medic with it."))


@check("env.tools")
def _tools(ctx: Ctx) -> None:
    for tool, sev, why in (("git", "error", "to clone and update the framework"),
                           ("uv", "error", "to install and start the MCP server")):
        if not shutil.which(tool):
            ctx.add(Finding(f"env.{tool}", sev, f"`{tool}` is not on PATH ({why}).",
                            f"Install {tool} and open a new terminal." +
                            (" See https://docs.astral.sh/uv/." if tool == "uv" else "")))


# -- repository ---------------------------------------------------------------

@check("repo.layout")
def _layout(ctx: Ctx) -> None:
    needed = ["constitution/constitution.md", "harnesses", "mcp/pyproject.toml",
              "mcp/adversarial_mcp/server.py", "mcp/adversarial_mcp/veto_terms.py", "scripts/chain.py"]
    missing = [n for n in needed if not (ctx.root / n).exists()]
    if missing:
        ctx.add(Finding("repo.layout", "error", "This checkout is incomplete: missing " + ", ".join(missing) + ".",
                        "Re-clone the framework from a release tag. The medic does not recreate governance files."))
    if not any((ctx.root / d).is_dir() for d in os.listdir(ctx.root) if d.startswith("adversarial-")):
        ctx.add(Finding("repo.plugins", "error", "No adversarial-* plugin folders found.",
                        "Re-clone the framework; plugins are the source of the adversary agents."))


@check("repo.runs")
def _runs(ctx: Ctx) -> None:
    runs = opsconfig.runs_dir(ctx.root)
    if not runs.exists():
        ctx.add(Finding("repo.runs", "warning", "runs/ does not exist yet (verdicts, tickets, and events live there).",
                        "medic --fix creates it.", path="runs", repair="mkdir_runs", repair_scope="repo"))
    elif not os.access(runs, os.W_OK):
        ctx.add(Finding("repo.runs", "error", f"{runs} is not writable by this user.",
                        "On a hardened install this is expected for agents: they reach runs/ over MCP only. "
                        "Otherwise fix the folder's owner. The medic does not change ownership."))


def _consolidate(root: Path):
    spec = importlib.util.spec_from_file_location("ag_consolidate", root / "scripts" / "consolidate-adversarial.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


@check("repo.flat_layer")
def _flat(ctx: Ctx) -> None:
    try:
        mod = _consolidate(ctx.root)
        want, have = mod.generate(ctx.root), mod.existing(ctx.root)
    except Exception as e:  # noqa: BLE001
        ctx.add(Finding("repo.flat_layer", "warning", f"Could not compare the flat agents/skills layer ({e})."))
        return
    stale = [p for p in want if have.get(p) != want[p]]
    orphan = [p for p in have if p not in want]
    if stale or orphan:
        ctx.add(Finding("repo.flat_layer", "warning",
                        f"The generated agents/ + skills/ layer is out of date ({len(stale)} stale, "
                        f"{len(orphan)} orphan). Clients that load the flat layer see old or missing agents.",
                        "medic --fix rebuilds it from the plugin folders (backing up anything it replaces).",
                        repair="rebuild_flat_layer", repair_scope="repo"))


# -- MCP server environment ----------------------------------------------------

def _venv_python(root: Path) -> Path | None:
    for rel in (".venv/bin/python", ".venv/Scripts/python.exe"):
        p = root / "mcp" / rel
        if p.exists():
            return p
    return None


@check("mcp.venv")
def _venv(ctx: Ctx) -> None:
    py = _venv_python(ctx.root)
    if py is None:
        ctx.add(Finding("mcp.venv", "warning",
                        "mcp/.venv does not exist: the server's dependencies were never installed here "
                        "(uv run installs them on first start, which needs network).",
                        "cd mcp && uv sync. medic --fix runs it with operator approval.",
                        repair="uv_sync", repair_scope="install"))
        return
    sp = list((ctx.root / "mcp" / ".venv").glob("lib/python*/site-packages/mcp")) + \
        list((ctx.root / "mcp" / ".venv").glob("Lib/site-packages/mcp"))
    if not sp:
        ctx.add(Finding("mcp.deps", "error", "mcp/.venv exists but the `mcp` package is not installed in it.",
                        "cd mcp && uv sync. medic --fix runs it with operator approval.",
                        repair="uv_sync", repair_scope="install"))
        return
    if ctx.probe:
        try:
            r = subprocess.run([str(py), "-c", "import adversarial_mcp.server"], cwd=ctx.root / "mcp",
                               capture_output=True, text=True, timeout=120,
                               env={**os.environ, "ADVERSARIAL_ROOT": str(ctx.root)})
        except Exception as e:  # noqa: BLE001
            ctx.add(Finding("mcp.import", "error", f"Could not run the server's Python ({e})."))
            return
        if r.returncode != 0:
            tail = (r.stderr or r.stdout).strip().splitlines()[-1:] or ["(no output)"]
            known = match_symptom(r.stderr or "")
            ctx.add(Finding("mcp.import", "error", f"The MCP server fails to import: {tail[0]}",
                            known[0]["fix"] if known else "Run medic --symptom with the full error."))


# -- setup / config (read only) -------------------------------------------------

@check("config.setup")
def _setup(ctx: Ctx) -> None:
    if not opsconfig.setup_path(ctx.root).exists():
        ctx.add(Finding("config.setup", "warning",
                        "config/setup.md is missing: the setup wizard has not been run on this install.",
                        "From your agent, call setup_wizard_start and answer until it finishes. "
                        "The medic never writes config."))
        return
    if not (ctx.root / "config" / "roster.md").exists():
        ctx.add(Finding("config.roster", "warning", "config/roster.md is missing: no agents are mapped to roles.",
                        "Re-run the setup wizard."))
    if opsconfig.quiet_hours(ctx.root) is None:
        ctx.add(Finding("config.quiet_hours", "warning",
                        "Quiet hours are unset, so unattended operation can't tell night from day and the "
                        "morning brief has no window.", "Re-run the setup wizard and answer quiet hours."))
    runner = opsconfig.night_runner(ctx.root)
    if runner is None:
        ctx.add(Finding("config.night_runner", "warning",
                        "No night-shift runner is set, so nothing runs the overnight ticks.",
                        "Re-run the setup wizard (local or cursor-cloud), then: python3 scripts/night_shift.py "
                        "--print-schedule"))
    elif runner == "cursor-cloud" and not os.environ.get("AG_RUNS_DIR") \
            and not (ctx.root / "runs").is_symlink():
        ctx.add(Finding("config.runs_persistence", "warning",
                        "The night shift runs in a Cursor Cloud project, but AG_RUNS_DIR is not set. Cloud workspaces "
                        "are usually fresh each run, so the decision queue, fallback state, and autonomy log under "
                        "runs/ may be lost between runs.",
                        "Make runs/ a symlink to storage that persists between cloud runs (or set AG_RUNS_DIR "
                        "when only the scripts, not the MCP server, run there)."))
    try:
        import autonomy
        start = autonomy.starting_level(ctx.root)
        if runner and start < autonomy.UNPROMPTED_LEVEL:
            ctx.add(Finding("config.autonomy", "warning",
                            f"A night-shift runner is set but bots start at level {start}; only level 3 may start "
                            "from a schedule (A2.1), so scheduled runs will do nothing.",
                            "Re-run the setup wizard and set the starting autonomy level to 3."))
        for r in autonomy.below_start(ctx.root):
            ctx.add(Finding("autonomy.demoted", "warning",
                            f"{r['agent']} is at level {r['level']} of {r['start']} ({r['reason']}).",
                            f"A human restores it with evidence: autonomy.py restore {r['agent']} --to {r['start']} "
                            "--by <name> --reason <evidence>", path=r["agent"]))
    except Exception as e:  # noqa: BLE001
        ctx.add(Finding("config.autonomy", "warning", f"Could not read autonomy levels ({e})."))
    if opsconfig.retry_count(ctx.root) is None:
        ctx.add(Finding("config.retry_budget", "warning",
                        "No retry count is set. Unattended agents need a bound (A3) or a failure can loop all night.",
                        "Re-run the setup wizard and answer the retry questions."))


# -- MCP client wiring -----------------------------------------------------------

def _client_files(ctx: Ctx) -> list[Path]:
    files = []
    for proj in ctx.projects:
        files += [proj / ".cursor" / "mcp.json", proj / ".mcp.json"]
    files.append(Path.home() / ".cursor" / "mcp.json")
    seen, out = set(), []
    for f in files:
        if f.exists() and f.resolve() not in seen:
            seen.add(f.resolve())
            out.append(f)
    return out


def _server_entries(data: dict) -> list[tuple[str, dict]]:
    servers = data.get("mcpServers") or data.get("servers") or {}
    out = []
    for name, cfg in servers.items() if isinstance(servers, dict) else []:
        if not isinstance(cfg, dict):
            continue
        blob = json.dumps(cfg)
        if any(m in blob for m in SERVER_MARKERS) or PLACEHOLDER in blob:
            out.append((name, cfg))
    return out


def _directory_arg(cfg: dict) -> str | None:
    args = cfg.get("args") or []
    for i, a in enumerate(args):
        if a == "--directory" and i + 1 < len(args):
            return args[i + 1]
        if isinstance(a, str) and a.startswith("--directory="):
            return a.split("=", 1)[1]
    return None


@check("client.mcp_json")
def _clients(ctx: Ctx) -> None:
    files = _client_files(ctx)
    wired = False
    mcp_dir = str((ctx.root / "mcp").resolve())
    for f in files:
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            ctx.add(Finding("client.json_invalid", "error",
                            f"{f} is not valid JSON (line {e.lineno}, column {e.colno}). The client ignores every "
                            "server in it.", "Fix the JSON by hand; the medic will not rewrite a file it can't parse.",
                            path=str(f)))
            continue
        except OSError as e:
            ctx.add(Finding("client.unreadable", "error", f"{f} can't be read ({e}).", path=str(f)))
            continue
        for name, cfg in _server_entries(data if isinstance(data, dict) else {}):
            wired = True
            d = _directory_arg(cfg)
            if PLACEHOLDER in json.dumps(cfg):
                ctx.add(Finding("client.placeholder_path", "error",
                                f"{f}: server '{name}' still points at the onboarding placeholder {PLACEHOLDER}.",
                                f"Set --directory to {mcp_dir}. medic --fix does it with operator approval.",
                                path=str(f), repair="set_directory", repair_scope="outside"),
                        server=name, directory=mcp_dir)
            elif d and not (Path(os.path.expanduser(d)) / "pyproject.toml").exists():
                ctx.add(Finding("client.wrong_directory", "error",
                                f"{f}: server '{name}' runs from {d}, which is not an mcp/ folder of this framework.",
                                f"Set --directory to {mcp_dir}. medic --fix does it with operator approval.",
                                path=str(f), repair="set_directory", repair_scope="outside"),
                        server=name, directory=mcp_dir)
            cmd = cfg.get("command", "")
            if cmd and not os.path.isabs(cmd):
                found = shutil.which(cmd)
                if not found:
                    ctx.add(Finding("client.command_missing", "error",
                                    f"{f}: server '{name}' runs `{cmd}`, which is not on PATH.",
                                    f"Install {cmd}, or put its absolute path in mcp.json.", path=str(f)))
                elif cmd == "uv" and not any(found.startswith(p) for p in ("/usr/bin", "/bin", "/usr/local/bin",
                                                                            "/opt/homebrew/bin")):
                    ctx.add(Finding("client.command_path", "warning",
                                    f"{f}: server '{name}' runs bare `uv`, found at {found}. Desktop apps launched "
                                    "from the dock often don't see that folder on PATH, which shows up as "
                                    "'spawn uv ENOENT' or a server that never starts.",
                                    f"Use the absolute path {found}. medic --fix does it with operator approval.",
                                    path=str(f), repair="absolute_command", repair_scope="outside"),
                            server=name, command=found)
            elif cmd and not Path(cmd).exists():
                ctx.add(Finding("client.command_missing", "error",
                                f"{f}: server '{name}' runs {cmd}, which does not exist.",
                                "Point it at the real uv binary (`which uv`).", path=str(f)))
    if files and not wired:
        ctx.add(Finding("client.not_wired", "warning",
                        "Found MCP client config, but no entry starts the governance server.",
                        "Add: {\"mcpServers\": {\"governance\": {\"command\": \"uv\", \"args\": [\"--directory\", \""
                        + mcp_dir + "\", \"run\", \"adversarial-mcp\"]}}} (docs/onboarding/)."))
    if wired:
        ctx.add(Finding("client.policy", "info",
                        "The wiring looks right from here, but a client-side admin policy (for example an MCP allow "
                        "list) can still block the server, and nothing on this machine can see that.",
                        "If the client shows the server as blocked or disabled by an admin: "
                        "medic --symptom \"<the exact message>\"."))


# -- runtime state ----------------------------------------------------------------

@check("integrity")
def _integrity(ctx: Ctx) -> None:
    """Reuse ticket.py doctor: what is enforced on this install."""
    try:
        spec = importlib.util.spec_from_file_location("ag_ticket", ctx.root / "scripts" / "ticket.py")
        mod = importlib.util.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(mod)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            try:
                mod.cmd_doctor(argparse.Namespace())
            except SystemExit:
                pass
    except Exception as e:  # noqa: BLE001
        ctx.add(Finding("integrity", "warning", f"Could not run the integrity doctor ({e})."))
        return
    for line in buf.getvalue().splitlines():
        m = re.match(r"\[(\w+)\s*\]\s*(.*)", line)
        if not m:
            continue
        level, msg = m.group(1), m.group(2)
        if level == "FAIL":
            ctx.add(Finding("integrity", "error", msg,
                            "python3 scripts/ticket.py verify, then the operator investigates. The medic never "
                            "accepts tampered state."))
        elif level == "WARN":
            ctx.add(Finding("integrity", "info", msg))


@check("review.fallback")
def _fallback(ctx: Ctx) -> None:
    try:
        import adversary_fallback as fb
        states = fb.all_status(ctx.root)
    except Exception as e:  # noqa: BLE001
        ctx.add(Finding("review.fallback", "warning", f"Could not read review-fallback state ({e})."))
        return
    for st in states:
        name = st["project"]
        if st.get("active") and st.get("expired"):
            ctx.add(Finding("review.fallback_expired", "error",
                            f"[{name}] The review fallback expired at {st.get('expires')}. Reviews for this project "
                            "are refused until the MCP server is reachable again or the operator renews fallback.",
                            f"Fix the MCP connection, or: adversary_fallback.py on --project {name} --reason ... "
                            "--by ... --days N", path=name))
        elif st.get("active"):
            ctx.add(Finding("review.fallback_on", "warning",
                            f"[{name}] Adversary reviews run in fallback until {st.get('expires')} "
                            f"({st.get('reason')}). {st.get('pending', 0)} provisional review(s) wait for the MCP review.",
                            f"When the server is reachable again: adversary_fallback.py off --project {name}, then "
                            "re-run each item in adversary_fallback.py pending.", path=name))
        elif st.get("pending"):
            ctx.add(Finding("review.rereview_pending", "warning",
                            f"[{name}] Fallback is off but {st['pending']} provisional review(s) still need the MCP review.",
                            "Run each through run_review, then adversary_fallback.py rereviewed <id> --mcp-verdict ...",
                            path=name))


@check("decisions.queue")
def _queue(ctx: Ctx) -> None:
    try:
        import decisions
        items = decisions.open_items(ctx.root)
    except Exception as e:  # noqa: BLE001
        ctx.add(Finding("decisions.queue", "warning", f"Could not read the decision queue ({e})."))
        return
    if not items:
        return
    p0 = [i for i in items if i.get("priority") == "P0"]
    ctx.add(Finding("decisions.queue", "warning" if p0 else "info",
                    f"{len(items)} decision(s) wait for a human" + (f", {len(p0)} of them P0." if p0 else "."),
                    "They appear in the morning brief: python3 scripts/morning_brief.py"))


# ---------------------------------------------------------------------------
# Repairs
# ---------------------------------------------------------------------------

def _backup(root: Path, path: Path, stamp: str) -> Path:
    dest_dir = opsconfig.runs_dir(root) / "medic" / "backups" / stamp
    rel = path.resolve().relative_to(path.resolve().anchor)
    dest = dest_dir / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, dest)
    return dest


def _rewrite_client(path: Path, server: str, fn: Callable[[dict], None], root: Path, stamp: str) -> str:
    data = json.loads(path.read_text(encoding="utf-8"))
    servers = data.get("mcpServers") or data.get("servers")
    fn(servers[server])
    bak = _backup(root, path, stamp)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return f"rewrote {path} (backup: {bak})"


def _set_directory(cfg: dict, directory: str) -> None:
    args = list(cfg.get("args") or [])
    for i, a in enumerate(args):
        if a == "--directory" and i + 1 < len(args):
            args[i + 1] = directory
            break
        if isinstance(a, str) and a.startswith("--directory="):
            args[i] = f"--directory={directory}"
            break
    else:
        args = ["--directory", directory] + [a for a in args if PLACEHOLDER not in str(a)]
    cfg["args"] = [a.replace(PLACEHOLDER + "/agentic-governance/mcp", directory) if isinstance(a, str) else a
                   for a in args]


def apply_repairs(ctx: Ctx, *, unattended: bool) -> list[str]:
    notes: list[str] = []
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    done: set[str] = set()
    for f in ctx.findings:
        if not f.repair:
            continue
        key = f"{f.repair}:{f.path}"
        if key in done:
            continue
        done.add(key)
        args = ctx.repair_args.get(f"{f.check_id}:{f.path}", {})
        try:
            if f.repair_scope in ("outside", "install"):
                if unattended:
                    _queue_repair(ctx, f)
                    f.repair_note = "queued for the operator (unattended run)"
                    continue
                require_approval(f"medic_{f.repair}", ctx.root)
            if f.repair == "mkdir_runs":
                opsconfig.runs_dir(ctx.root).mkdir(parents=True, exist_ok=True)
                f.repair_note = "created runs/"
            elif f.repair == "rebuild_flat_layer":
                mod = _consolidate(ctx.root)
                want, have = mod.generate(ctx.root), mod.existing(ctx.root)
                for p in [p for p in want if have.get(p) != want[p]] + [p for p in have if p not in want]:
                    full = ctx.root / p
                    if full.exists():
                        _backup(ctx.root, full, stamp)
                for p, data in want.items():
                    if have.get(p) != data:
                        (ctx.root / p).parent.mkdir(parents=True, exist_ok=True)
                        (ctx.root / p).write_bytes(data)
                for p in have:
                    if p not in want:
                        (ctx.root / p).unlink()
                f.repair_note = "rebuilt the flat layer from the plugin folders"
            elif f.repair == "uv_sync":
                uv = shutil.which("uv")
                if not uv:
                    f.repair_note = "uv is not installed; install it first"
                    continue
                r = subprocess.run([uv, "sync"], cwd=ctx.root / "mcp", capture_output=True, text=True, timeout=900)
                f.repair_note = "uv sync ok" if r.returncode == 0 else f"uv sync failed: {(r.stderr or '').strip()[-300:]}"
                if r.returncode != 0:
                    continue
            elif f.repair == "set_directory":
                f.repair_note = _rewrite_client(Path(f.path), args["server"],
                                                lambda c: _set_directory(c, args["directory"]), ctx.root, stamp)
            elif f.repair == "absolute_command":
                f.repair_note = _rewrite_client(Path(f.path), args["server"],
                                                lambda c: c.__setitem__("command", args["command"]), ctx.root, stamp)
            else:
                continue
            f.repaired = True
        except ApprovalRequired:
            f.repair_note = ("needs operator approval (AG_APPROVAL=1 or runs/approval.ok); "
                             "not applied")
        except Exception as e:  # noqa: BLE001
            f.repair_note = f"repair failed: {e}"
        notes.append(f"{f.check_id}: {f.repair_note}")
    return notes


def _queue_repair(ctx: Ctx, f: Finding) -> None:
    try:
        import decisions
        decisions.add(kind="repair", root=ctx.root, agent="medic", priority="P1",
                      question=f"Apply the medic repair '{f.repair}'? {f.message}",
                      options=["A: apply it (python3 scripts/medic.py --fix with approval)", "B: leave it"],
                      recommend="A", why=f.fix_hint[:200],
                      approve_does=f"{f.repair} ({f.repair_scope} scope)" + (f" on {f.path}" if f.path else ""),
                      blocks="the install stays as diagnosed until then", source="medic")
    except Exception as e:  # noqa: BLE001
        f.repair_note = f"could not queue: {e}"


# ---------------------------------------------------------------------------
# Run + report
# ---------------------------------------------------------------------------

def diagnose(root: Path, projects: list[Path] | None = None, probe: bool = False) -> Ctx:
    ctx = Ctx(root=root, projects=projects or [], probe=probe)
    for check_id, fn in CHECKS:
        ctx.checks_run.append(check_id)
        try:
            fn(ctx)
        except Exception as e:  # noqa: BLE001 - one broken check must not hide the rest
            ctx.add(Finding(check_id, "warning", f"check crashed: {e}",
                            "Report this with the traceback from medic --json."))
    return ctx


def report(ctx: Ctx, *, repairs: list[str] | None = None, symptoms: list[dict] | None = None,
           strict: bool = False) -> dict[str, Any]:
    errors = [f for f in ctx.findings if f.severity == "error" and not f.repaired]
    warns = [f for f in ctx.findings if f.severity == "warning" and not f.repaired]
    return {
        "schemaVersion": SCHEMA_VERSION,
        "generated": datetime.now(timezone.utc).isoformat(),
        "root": str(ctx.root),
        "ok": not errors and not (strict and warns),
        "counts": {"error": len(errors), "warning": len(warns),
                   "info": sum(1 for f in ctx.findings if f.severity == "info")},
        "checksRun": ctx.checks_run,
        "findings": [f.public() for f in ctx.findings],
        "repairs": repairs or [],
        "symptoms": symptoms or [],
    }


def render(rep: dict[str, Any]) -> str:
    icon = {"error": "FAIL", "warning": "WARN", "info": "INFO"}
    lines = [f"Medic report for {rep['root']}", ""]
    if rep["symptoms"]:
        lines.append("Known cause(s) for the symptom you gave:")
        for k in rep["symptoms"]:
            lines += [f"  [{k['id']}] {k['diagnosis']}", f"      fix: {k['fix']}", f"      who: {k['who']}"]
        lines.append("")
    order = {"error": 0, "warning": 1, "info": 2}
    for f in sorted(rep["findings"], key=lambda x: order.get(x["severity"], 3)):
        tag = "FIXED" if f.get("repaired") else icon.get(f["severity"], "????")
        lines.append(f"[{tag}] {f['check_id']}: {f['message']}")
        if f.get("fix_hint") and not f.get("repaired"):
            lines.append(f"       fix: {f['fix_hint']}")
        if f.get("repair_note"):
            lines.append(f"       repair: {f['repair_note']}")
    if not rep["findings"]:
        lines.append("[ OK ] every check passed")
    c = rep["counts"]
    lines += ["", f"{c['error']} error(s), {c['warning']} warning(s), {c['info']} note(s). "
              + ("Healthy." if rep["ok"] else "Not healthy yet.")]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Diagnose and repair a framework install")
    ap.add_argument("--root", default=str(opsconfig.REPO_ROOT))
    ap.add_argument("--project", action="append", default=[],
                    help="a product repo whose .cursor/mcp.json or .mcp.json should be checked (repeatable)")
    ap.add_argument("--fix", "--repair", dest="fix", action="store_true", help="apply repairs, then re-check")
    ap.add_argument("--lint", action="store_true", help="read-only: no repairs, no report file")
    ap.add_argument("--unattended", action="store_true",
                    help="never attempt an approval-gated repair; queue it for the morning brief "
                         "(implied during quiet hours)")
    ap.add_argument("--probe", action="store_true", help="also import the MCP server in its own venv")
    ap.add_argument("--symptom", default="", help="an error message to match against known causes")
    ap.add_argument("--symptom-file", default="", help="read the error text from a file")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--strict", action="store_true", help="warnings also fail")
    args = ap.parse_args(argv)

    try:
        root = Path(args.root).resolve()
        projects = [Path(os.path.expanduser(p)).resolve() for p in args.project]
        cwd = Path.cwd().resolve()
        if cwd != root and cwd not in projects and not str(cwd).startswith(str(root) + os.sep):
            projects.append(cwd)
        symptom_text = args.symptom
        if args.symptom_file:
            symptom_text += "\n" + Path(args.symptom_file).read_text(encoding="utf-8", errors="replace")
        symptoms = match_symptom(symptom_text) if symptom_text.strip() else []

        ctx = diagnose(root, projects, args.probe)
        repairs: list[str] = []
        if args.fix and not args.lint:
            unattended = args.unattended or opsconfig.is_quiet(root=root)
            repairs = apply_repairs(ctx, unattended=unattended)
            fixed = {(f.check_id, f.path): f for f in ctx.findings if f.repaired or f.repair_note}
            ctx = diagnose(root, projects, args.probe)
            for f in ctx.findings:
                prior = fixed.get((f.check_id, f.path))
                if prior:
                    f.repair_note = prior.repair_note
            for (cid, path), prior in fixed.items():
                if prior.repaired and not any(f.check_id == cid and f.path == path for f in ctx.findings):
                    ctx.findings.append(prior)
        rep = report(ctx, repairs=repairs, symptoms=symptoms, strict=args.strict)
        if symptom_text.strip() and not symptoms:
            rep["symptoms"] = [{"id": "unknown", "diagnosis": "No known cause matches that message.",
                                "fix": "Run the failing command in a terminal to get the full error, then try "
                                       "--symptom again with it. If it is new, add it to KNOWN_ISSUES.",
                                "who": "operator"}]
        if not args.lint:
            out = opsconfig.runs_dir(root) / "medic"
            try:
                out.mkdir(parents=True, exist_ok=True)
                (out / "last-report.json").write_text(json.dumps(rep, indent=2) + "\n", encoding="utf-8")
            except OSError as e:
                print(f"WARN: could not write runs/medic/last-report.json ({e})", file=sys.stderr)
        print(json.dumps(rep, indent=2) if args.json else render(rep))
        return 0 if rep["ok"] else 1
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        return 2


if __name__ == "__main__":
    sys.exit(main())
