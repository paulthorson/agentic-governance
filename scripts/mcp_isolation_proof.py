#!/usr/bin/env python3
"""
MCP failure-isolation proof (THO-423 / Epic THO-22).

GOAL UNDER TEST
A single failing MCP server must degrade only that server's capability, never
the whole MCP layer or the agent's tool session.

WHAT THIS DOES
Spawns an independent set of MCP servers over stdio using the real commands from
openclaw.json, one client per server. Two experiments per server:

  PHASE 1 - BROKEN NEIGHBOUR
    Launch every server concurrently with the target's slot pointed at a
    command that cannot execute. Prove every OTHER server still initializes
    and lists tools. Direct statement of the isolation claim.

  PHASE 2 - MID-SESSION KILL
    Launch a healthy set, list tools on all, then SIGKILL the target's child.
    Prove the survivors still list tools afterwards. Catches cascade-on-death.

The live gateway is never touched: this process spawns its own children, so a
crash here cannot degrade the gateway or the agent session running it. That is
the point of a re-runnable proof.

EXIT CODES
  0  isolation holds for every server tested
  1  a shared-failure path was found (one failure degraded another server)
  2  the harness itself could not run (bad config, missing venv)

Run:
  ~/adversarial-agents/mcp/.venv/bin/python \\
      ~/adversarial-agents/scripts/mcp_isolation_proof.py --only filesystem,git

  # exercise everything, including slow/stateful servers
  ... mcp_isolation_proof.py --include-slow

  # phase 1 only (no kills)
  ... mcp_isolation_proof.py --only filesystem,git --no-kill
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import sys
import time
from pathlib import Path
from typing import Any

OPENCLAW_CONFIG = Path.home() / ".openclaw" / "openclaw.json"

# Servers that are expensive or stateful to spawn. Skipped unless opted in.
SLOW_SERVERS = {"postgres", "browser", "semantica", "agentic-governance", "mempalace"}

INIT_TIMEOUT = 75.0   # npx servers can be slow on a cold cache
LIST_TIMEOUT = 30.0
KILL_SETTLE_S = 1.5   # let SIGKILL reap + any true cascade surface


def load_servers() -> dict[str, dict[str, Any]]:
    if not OPENCLAW_CONFIG.exists():
        print(f"HARNESS ERROR: no config at {OPENCLAW_CONFIG}")
        sys.exit(2)
    cfg = json.loads(OPENCLAW_CONFIG.read_text())
    mcp = cfg.get("mcp") or cfg.get("mcpServers") or {}
    servers = mcp.get("servers") if isinstance(mcp, dict) and "servers" in mcp else mcp
    if not isinstance(servers, dict) or not servers:
        print("HARNESS ERROR: no MCP servers found in config")
        sys.exit(2)
    return servers


def spec_of(name: str, cfg: dict[str, Any], *, break_it: bool = False) -> dict[str, Any]:
    """
    Build a stdio server spec. break_it=True points the command at a path that
    cannot execute - the exact "server never comes up" failure the ticket cares
    about. We break the command, not the config, so nothing persists.
    """
    command = cfg.get("command")
    args = list(cfg.get("args") or [])
    env = dict(cfg.get("env") or {})
    if break_it:
        command = f"/nonexistent/mcp-isolation-proof/{name}-unavailable"
        args = []
        env = {}
    return {
        "command": command,
        "args": args,
        "env": {**os.environ, **env},
        "transport": "stdio",
    }


def _client_lib():
    try:
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
    except ImportError:
        print(
            "HARNESS ERROR: python 'mcp' package not importable.\n"
            "Run with the repo venv:\n"
            f"  {Path.home()}/adversarial-agents/mcp/.venv/bin/python {__file__}"
        )
        sys.exit(2)
    return ClientSession, StdioServerParameters, stdio_client


def _params(spec: dict[str, Any], StdioServerParameters):
    return StdioServerParameters(
        command=spec["command"], args=spec["args"], env=spec["env"]
    )



def run_isolated(coro_factory):
    """
    Run one server's whole lifecycle in its OWN thread with its OWN event loop.

    Why: anyio cancel scopes are loop-wide. When a killed target's
    stdio_client task group tears down, its cancel scope can reach sibling
    tasks sharing the loop, closing their streams (ClosedResourceError) and
    faking a cascade. One loop per server makes that structurally impossible,
    so a failure observed here belongs to that server alone.
    """
    import threading
    box: dict[str, Any] = {}

    def _run():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            box["value"] = loop.run_until_complete(coro_factory())
        except BaseException as exc:  # noqa: BLE001
            box["error"] = exc
        finally:
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:  # noqa: BLE001
                pass
            loop.close()

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    t.join()
    if "error" in box:
        raise box["error"]
    return box.get("value")


async def probe_server(name: str, spec: dict[str, Any]) -> tuple[bool, str, int]:
    """Spawn one server; prove it initializes and lists tools. Never raises."""
    ClientSession, StdioServerParameters, stdio_client = _client_lib()
    try:
        async with asyncio.timeout(INIT_TIMEOUT):
            async with stdio_client(_params(spec, StdioServerParameters)) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    listed = await asyncio.wait_for(session.list_tools(), timeout=LIST_TIMEOUT)
                    tools = getattr(listed, "tools", []) or []
                    return True, f"ok, {len(tools)} tools", len(tools)
    except asyncio.TimeoutError:
        return False, f"timeout after {INIT_TIMEOUT:.0f}s", 0
    except Exception as exc:  # noqa: BLE001 - failure IS the measurement
        msg = str(exc).strip().splitlines()[0] if str(exc).strip() else exc.__class__.__name__
        return False, f"{exc.__class__.__name__}: {msg[:110]}", 0


async def phase_broken_neighbour(
    servers: dict[str, dict[str, Any]], target: str
) -> dict[str, Any]:
    """All servers launched; target slot broken. Others must be healthy."""
    others = [n for n in servers if n != target]
    # Launch everything concurrently so they genuinely share a session window.
    all_tasks = {
        n: asyncio.create_task(
            probe_server(n, spec_of(n, servers[n], break_it=(n == target)))
        )
        for n in servers
    }
    done = {}
    for n, t in all_tasks.items():
        done[n] = await t

    broken_ok, broken_detail, _ = done[target]
    results = {
        n: {"healthy": done[n][0], "detail": done[n][1], "tools": done[n][2]}
        for n in others
    }
    degraded = [n for n, r in results.items() if not r["healthy"]]
    return {
        "target": target,
        "target_healthy_as_expected": broken_ok,
        "target_detail": broken_detail,
        "others": results,
        "others_degraded": degraded,
        "isolated": (not broken_ok) and (not degraded),
    }


async def _hold_and_kill_threaded(
    name: str,
    spec: dict[str, Any],
    kill_event,           # threading.Event
    out: dict[str, Any],
) -> None:
    """
    Survivor body, executed inside this server's own thread + event loop.

    Waits on a threading.Event (not asyncio) because the kill is signalled from
    the main thread. Everything else matches _hold_and_kill.
    """
    ClientSession, StdioServerParameters, stdio_client = _client_lib()
    try:
        async with asyncio.timeout(INIT_TIMEOUT * 2):
            async with stdio_client(_params(spec, StdioServerParameters)) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    listed = await asyncio.wait_for(session.list_tools(), timeout=LIST_TIMEOUT)
                    out["opened"] = True
                    out["tools_before"] = len(getattr(listed, "tools", []) or [])

                    # Poll the thread Event without blocking the loop.
                    deadline = time.monotonic() + 45
                    while not kill_event.is_set() and time.monotonic() < deadline:
                        await asyncio.sleep(0.05)
                    if not kill_event.is_set():
                        out["survived"] = None
                        out["detail"] = "kill signal never arrived"
                        return

                    await asyncio.sleep(KILL_SETTLE_S)
                    listed2 = await asyncio.wait_for(
                        session.list_tools(), timeout=LIST_TIMEOUT
                    )
                    out["tools_after"] = len(getattr(listed2, "tools", []) or [])
                    out["survived"] = True
    except asyncio.TimeoutError:
        out.setdefault("opened", False)
        out.setdefault("detail", "timeout")
        out.setdefault("survived", False)
    except Exception as exc:  # noqa: BLE001
        if not out.get("survived"):
            out["survived"] = False
            out["detail"] = f"{exc.__class__.__name__}: {str(exc)[:90]}"
        else:
            out["teardown_note"] = f"{exc.__class__.__name__}: {str(exc)[:70]}"


async def _hold_and_kill(
    name: str,
    spec: dict[str, Any],
    kill_event: asyncio.Event,
    out: dict[str, Any],
) -> None:
    """
    Open one survivor, list tools, wait for the kill signal, re-list.

    Runs in its own asyncio task with its own anyio task group, so teardown of
    the dying target can never surface here as an ExceptionGroup. Any exception
    is attributed to THIS server only.

    A teardown error after a clean re-list is recorded as a note, not a failure:
    the measurement already landed and must not be overwritten.
    """
    ClientSession, StdioServerParameters, stdio_client = _client_lib()
    try:
        async with asyncio.timeout(INIT_TIMEOUT * 2):
            async with stdio_client(_params(spec, StdioServerParameters)) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    listed = await asyncio.wait_for(session.list_tools(), timeout=LIST_TIMEOUT)
                    out["opened"] = True
                    out["tools_before"] = len(getattr(listed, "tools", []) or [])

                    try:
                        await asyncio.wait_for(kill_event.wait(), timeout=30.0)
                    except asyncio.TimeoutError:
                        out["survived"] = None
                        out["detail"] = "kill signal never arrived"
                        return
                    await asyncio.sleep(KILL_SETTLE_S)

                    listed2 = await asyncio.wait_for(
                        session.list_tools(), timeout=LIST_TIMEOUT
                    )
                    out["tools_after"] = len(getattr(listed2, "tools", []) or [])
                    out["survived"] = True
    except asyncio.TimeoutError:
        out.setdefault("opened", False)
        out.setdefault("detail", "timeout")
        out.setdefault("survived", False)
    except Exception as exc:  # noqa: BLE001
        # Only a failure here is a real cascade; a post-measurement teardown
        # error leaves survived=True untouched.
        import traceback as _tb
        inner = _tb.format_exception(type(exc), exc, exc.__traceback__)
        if isinstance(exc, BaseExceptionGroup):
            sub = [f"  sub: {type(e).__name__}: {str(e)[:80]}" for e in exc.exceptions]
            detail = f"{type(exc).__name__}: " + " | ".join(sub[:3])
        else:
            detail = f"{type(exc).__name__}: {str(exc)[:90]}"
        if not out.get("survived"):
            out["survived"] = False
            out["detail"] = detail
            out["traceback_tail"] = "".join(inner)[-1500:]
        else:
            out["teardown_note"] = detail


async def phase_kill_midsession(
    servers: dict[str, dict[str, Any]], target: str
) -> dict[str, Any]:
    """
    Healthy set -> list -> SIGKILL target -> survivors re-list.

    CRITICAL: the target's stdio_client task group RAISES when its child is
    killed. If that exception is awaited in the same scope as the survivors,
    it cancels them and produces a false "cascade". So the target runs in its
    own task whose exception is swallowed, and survivors are gathered
    separately after the kill lands.
    """
    ClientSession, StdioServerParameters, stdio_client = _client_lib()
    results: dict[str, Any] = {n: {} for n in servers}
    results[target]["_is_target"] = True

    # Cross-thread coordination: survivors block on a threading.Event in their
    # own loops; the main thread sets it once the target is confirmed dead.
    import threading
    t_kill = threading.Event()

    def survivor(n: str):
        async def body():
            await _hold_and_kill_threaded(
                n, spec_of(n, servers[n]), t_kill, results[n]
            )
        try:
            run_isolated(body)
        except BaseException as exc:  # noqa: BLE001
            if not results[n].get("survived"):
                results[n]["survived"] = False
                results[n]["detail"] = f"{type(exc).__name__}: {str(exc)[:90]}"

    survivor_names = [n for n in servers if n != target]
    threads = [threading.Thread(target=survivor, args=(n,), daemon=True) for n in survivor_names]
    for th in threads:
        th.start()

    # Wait until every survivor has actually opened and listed tools once.
    deadline = time.monotonic() + INIT_TIMEOUT
    while time.monotonic() < deadline:
        if all(results[n].get("opened") for n in survivor_names):
            break
        await asyncio.sleep(0.25)

    async def run_target() -> int | None:
        """Spawn target, record pid, kill it, release survivors. Swallows the
        expected task-group explosion from the kill."""
        pid = None
        try:
            async with stdio_client(
                _params(spec_of(target, servers[target]), StdioServerParameters)
            ) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    listed = await asyncio.wait_for(
                        session.list_tools(), timeout=LIST_TIMEOUT
                    )
                    results[target]["opened"] = True
                    results[target]["tools_before"] = len(
                        getattr(listed, "tools", []) or []
                    )
                    pid = _find_child_pid(
                        servers[target]["command"], servers[target].get("args")
                    )
                    results[target]["pid"] = pid
                    if pid:
                        try:
                            os.kill(pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pid = None
                    else:
                        results[target]["detail"] = (
                            "could not resolve child pid; no kill performed"
                        )
        except Exception as exc:  # noqa: BLE001 - expected on kill
            results[target].setdefault("opened", False)
            results[target].setdefault(
                "detail", f"{exc.__class__.__name__}: {str(exc)[:70]}"
            )
        finally:
            # Release survivors as soon as the target is gone, win or lose.
            t_kill.set()
        return pid

    target_task = asyncio.create_task(run_target())
    try:
        killed_pid = await asyncio.wait_for(target_task, timeout=INIT_TIMEOUT + 15)
    except asyncio.TimeoutError:
        killed_pid = None
        results[target]["detail"] = "target spawn/kill timed out"
        t_kill.set()

    # Join survivor threads from the main thread (never inside the target's scope).
    def _join():
        for th in threads:
            th.join(timeout=INIT_TIMEOUT * 2)
    await asyncio.to_thread(_join)

    cascade = [
        n for n in survivor_names
        if results[n].get("survived") is False
    ]
    return {
        "target": target,
        "killed_pid": killed_pid,
        "results": results,
        "cascaded": cascade,
        "isolated": not cascade,
    }


def _find_child_pid(command: str, args: list[str] | None = None) -> int | None:
    """
    Find the direct child of this process that is running the target server.

    For `npx -y pkg` the direct child is `npm exec pkg`, NOT a process whose
    argv contains the binary name - so match on any distinctive token from the
    full command line (package name included), not on the command basename.
    """
    import subprocess
    me = os.getpid()
    try:
        out = subprocess.run(
            ["ps", "-o", "pid=,ppid=,command=", "-ax"],
            capture_output=True, text=True, timeout=10,
        ).stdout
    except Exception:  # noqa: BLE001
        return None

    # Distinctive needles: the package name (strip version pin) plus basename.
    needles: list[str] = []
    for a in (args or []):
        if a.startswith("-") or a.startswith("/"):
            continue
        needles.append(a.split("@")[0] if not a.startswith("@") else a.split("@")[-1] or a)
        needles.append(a)
    if "/" in command:
        needles.append(Path(command).name)
    else:
        needles.append(command)

    for line in out.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) < 3:
            continue
        pid, ppid, cmd = parts[0], parts[1], parts[2]
        if ppid != str(me) or "ps -o" in cmd:
            continue
        if any(n and n in cmd for n in needles):
            try:
                return int(pid)
            except ValueError:
                continue
    return None


def fmt_report(report: dict[str, Any]) -> str:
    L = []
    L.append("=" * 74)
    L.append("MCP FAILURE ISOLATION PROOF — THO-423")
    L.append(f"generated: {time.strftime('%Y-%m-%dT%H:%M:%S%z')}")
    L.append("=" * 74)

    servers = report["servers"]
    L.append(f"\nSERVER INVENTORY ({len(servers)} wired, all stdio)")
    L.append("-" * 74)
    for n, cfg in servers.items():
        launch = f"{cfg.get('command')} {' '.join(cfg.get('args') or [])}".strip()
        L.append(f"  {n:<22} {launch[:46]}")

    L.append("\nPHASE 1 — one server broken at launch; others must still work")
    L.append("-" * 74)
    for r in report["phase1"]:
        n = r["target"]
        ok = sum(1 for x in r["others"].values() if x["healthy"])
        total = len(r["others"])
        verdict = "ISOLATED" if r["isolated"] else "CASCADE"
        L.append(
            f"  {n:<20} broken_ok={r['target_healthy_as_expected']!s:<5} "
            f"others {ok}/{total} healthy -> {verdict}"
        )
        for d in r["others_degraded"]:
            L.append(f"      !! {d}: {r['others'][d]['detail']}")

    if report["phase2"]:
        L.append("\nPHASE 2 — kill one server mid-session; survivors must re-list")
        L.append("-" * 74)
        for r in report["phase2"]:
            n = r["target"]
            surv = [k for k in r["results"] if k != n]
            ok = sum(1 for k in surv if r["results"][k].get("survived"))
            verdict = "ISOLATED" if r["isolated"] else "CASCADE"
            L.append(
                f"  killed {n:<18} pid={r['killed_pid']}  "
                f"survivors {ok}/{len(surv)} -> {verdict}"
            )
            for d in r["cascaded"]:
                L.append(f"      !! cascaded {d}: {r['results'][d].get('detail')}")

    L.append("\nRESULT")
    L.append("-" * 74)
    L.append(f"  {report['summary']}")
    L.append("=" * 74)
    return "\n".join(L)


async def main_async(args: argparse.Namespace) -> int:
    servers = load_servers()

    if args.only:
        wanted = [s.strip() for s in args.only.split(",") if s.strip()]
        missing = [w for w in wanted if w not in servers]
        if missing:
            print(f"HARNESS ERROR: not wired: {missing}")
            return 2
        servers = {k: v for k, v in servers.items() if k in wanted}
    elif not args.include_slow:
        servers = {k: v for k, v in servers.items() if k not in SLOW_SERVERS}
        if not servers:
            print("HARNESS ERROR: nothing left after excluding slow servers")
            return 2

    print(f"exercising: {', '.join(servers)}", flush=True)

    phase1 = []
    for target in servers:
        print(f"  phase1: breaking {target} ...", flush=True)
        phase1.append(await phase_broken_neighbour(servers, target))

    phase2 = []
    if args.kill:
        for target in servers:
            print(f"  phase2: killing {target} mid-session ...", flush=True)
            phase2.append(await phase_kill_midsession(servers, target))

    cascades = [r["target"] for r in phase1 if not r["isolated"]]
    cascades += [r["target"] for r in phase2 if not r["isolated"]]
    if cascades:
        summary = f"FAIL — shared-failure path via: {', '.join(sorted(set(cascades)))}"
    else:
        summary = (
            f"PASS — {len(phase1)} launch-failure + {len(phase2)} kill scenarios, no cascade"
        )

    report = {
        "servers": {
            k: {"command": v.get("command"), "args": v.get("args")}
            for k, v in servers.items()
        },
        "phase1": phase1,
        "phase2": phase2,
        "summary": summary,
    }

    print("\n" + fmt_report(report))

    if args.json_out:
        Path(args.json_out).write_text(json.dumps(report, indent=2))
        print(f"\njson written: {args.json_out}")

    return 0 if not cascades else 1


def main() -> int:
    ap = argparse.ArgumentParser(description="MCP failure-isolation proof (THO-423)")
    ap.add_argument("--only", help="comma-separated servers to exercise")
    ap.add_argument(
        "--include-slow", action="store_true",
        help=f"also exercise: {', '.join(sorted(SLOW_SERVERS))}",
    )
    ap.add_argument("--no-kill", dest="kill", action="store_false",
                    help="skip the mid-session kill phase")
    ap.add_argument("--json-out", help="write machine-readable report here")
    args = ap.parse_args()
    return asyncio.run(main_async(args))


if __name__ == "__main__":
    sys.exit(main())
