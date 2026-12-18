"""D4-9 Windows-side scheduled duties (Design §5.1 act 11, 11-s11:21,72):

- `access_heal` (`job:oc-access-heal`): native read of Windows Tailscale service + Serve mappings
  from `config/windows_watch.toml`; repairs positively stopped service or positively missing/mismatched
  Serve mappings ONCE per run; zero repair on `read_unavailable`, zero sleeps/retries.
- `workflowy_tab` (`job:oc-workflowy-tab`): native read of NEXUS broker via maintained read-only
  `oc_workflowy_tab`; opens at most ONE tab on positive zero endpoints, suppressing repeated launches
  while an open failed-attempt fault stands in `Room.unit_notice("windows", "workflowy-tab")`.
- `windows_watch` (`job:oc-windows-watch`): native observation of Tailscale service, Serve mappings,
  NEXUS `system.ping` + broker endpoints, and Windows Task Scheduler `State`/`LastRunTime`/`LastTaskResult`
  for configured tasks (`oc-tripwire-e`, `wsl-backup-watchdog`), preceded by direct WSL integration
  observations and first-fault evidence under [ap:X2LJEU]; no file-age health substitutes.

All three duties read their `Room.unit_notice("windows", target)` predecessor BEFORE performing
native reads and publish solely through `UnitNotices.observe` (zero private state store).
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
import tomllib
from typing import Any

DEFAULT_WINDOWS_WATCH_CONFIG = Path(__file__).resolve().parents[2] / "config" / "windows_watch.toml"
WINDOWS_MANAGER = "windows"
WINDOWS_POWERSHELL = "powershell.exe"
TAILSCALE_EXE = "tailscale.exe"
_CANONICAL_WINDOWS_BINARIES: dict[str, str] = {
    WINDOWS_POWERSHELL: "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe",
    TAILSCALE_EXE: "/mnt/c/Program Files/Tailscale/tailscale.exe",
}
SCHED_S_TASK_RUNNING = 267009  # 0x41301 — Windows Task Scheduler currently running


# @beacon[
#   id=engine.windows_duties@load_windows_watch_config,
#   slice_labels=opc-engine,opc-engine-check,
#   kind=ast,
#   comment=Strict fail-closed loader for config/windows_watch.toml declaring static Windows-side watched targets (Tailscale service, Serve port->proxy mappings, NEXUS ping/broker toggles, and Windows Task Scheduler task names) with zero live state or defaults.,
# ]
def load_windows_watch_config(config_path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """Load and strictly validate `config/windows_watch.toml` (static target declarations only)."""
    path = DEFAULT_WINDOWS_WATCH_CONFIG if config_path is None else Path(os.fspath(config_path))
    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError, ValueError) as err:
        raise ValueError(f"cannot load windows_watch config from {path}: {err}") from None

    if not isinstance(data, dict):
        raise ValueError(f"{path}: top-level TOML document must be a table")
    if data.get("schema_version") != 1:
        raise ValueError(f"{path}: unsupported schema_version: {data.get('schema_version')!r}")

    ts = data.get("tailscale")
    if not isinstance(ts, dict):
        raise ValueError(f"{path}: missing [tailscale] section")
    service = ts.get("service")
    host = ts.get("host")
    serve = ts.get("serve")
    if not isinstance(service, str) or not service.strip() or "'" in service:
        raise ValueError(f"{path}: [tailscale].service must be a clean non-empty string")
    if not isinstance(host, str) or not host.strip():
        raise ValueError(f"{path}: [tailscale].host must be a non-empty string")
    if not isinstance(serve, dict) or not serve:
        raise ValueError(f"{path}: [tailscale.serve] must be a non-empty port -> target mapping")
    norm_serve: dict[str, str] = {}
    for port, target in serve.items():
        if not isinstance(port, str) or not port.isdigit():
            raise ValueError(f"{path}: [tailscale.serve] port must be digits, got {port!r}")
        if not isinstance(target, str) or not target.strip():
            raise ValueError(f"{path}: [tailscale.serve].{port} target must be a non-empty string")
        norm_serve[port] = target.strip()

    nexus = data.get("nexus")
    if not isinstance(nexus, dict):
        raise ValueError(f"{path}: missing [nexus] section")
    check_ping = nexus.get("check_ping")
    check_broker = nexus.get("check_broker")
    if not isinstance(check_ping, bool) or not isinstance(check_broker, bool):
        raise ValueError(f"{path}: [nexus].check_ping and check_broker must be booleans")

    raw_tasks = data.get("scheduled_tasks")
    if not isinstance(raw_tasks, list) or not raw_tasks:
        raise ValueError(f"{path}: [[scheduled_tasks]] must be a non-empty list")
    tasks: list[dict[str, str]] = []
    seen_tasks: set[str] = set()
    for idx, entry in enumerate(raw_tasks):
        if not isinstance(entry, dict):
            raise ValueError(f"{path}: scheduled_tasks[{idx}] must be a table")
        name = entry.get("name")
        if not isinstance(name, str) or not name.strip() or "'" in name:
            raise ValueError(f"{path}: scheduled_tasks[{idx}].name must be a clean non-empty string")
        clean_name = name.strip()
        if clean_name in seen_tasks:
            raise ValueError(f"{path}: duplicate scheduled_tasks name {clean_name!r}")
        seen_tasks.add(clean_name)
        tasks.append({"name": clean_name})

    return {
        "schema_version": 1,
        "tailscale": {
            "service": service.strip(),
            "host": host.strip(),
            "serve": norm_serve,
        },
        "nexus": {
            "check_ping": check_ping,
            "check_broker": check_broker,
        },
        "scheduled_tasks": tasks,
    }


def _resolve_windows_executable(
    exe: str,
    *,
    env: Mapping[str, str] | None = None,
) -> str:
    """Resolve a Windows binary via PATH, else its canonical WSL `/mnt/c` path when present."""
    if os.name == "nt" or "/" in exe or "\\" in exe:
        return exe
    eff = os.environ if env is None else env
    found = shutil.which(exe, path=eff.get("PATH"))
    if found:
        return found
    canonical = _CANONICAL_WINDOWS_BINARIES.get(exe)
    if canonical and Path(canonical).is_file():
        return canonical
    return exe


def _default_run_windows(
    argv: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Run one Windows executable via WSL interop with ZERO internal timeout or retry loop."""
    call_env = dict(os.environ if env is None else env)
    if os.name != "nt":
        call_env.pop("WSL_INTEROP", None)
    cmd = list(argv)
    if cmd:
        cmd[0] = _resolve_windows_executable(cmd[0], env=call_env)
    try:
        done = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, env=call_env)
    except (OSError, subprocess.SubprocessError) as err:
        return {
            "ok": False,
            "returncode": None,
            "stdout": "",
            "stderr": "",
            "error": f"{type(err).__name__}: {err}"[:240],
        }
    if done.returncode != 0:
        detail = (done.stderr or done.stdout or "").strip()[:240] or f"exit {done.returncode}"
        return {
            "ok": False,
            "returncode": done.returncode,
            "stdout": done.stdout or "",
            "stderr": done.stderr or "",
            "error": detail,
        }
    return {
        "ok": True,
        "returncode": 0,
        "stdout": done.stdout or "",
        "stderr": done.stderr or "",
        "error": None,
    }


def _read_predecessor(store: Any, manager: str, unit: str) -> dict[str, Any] | None:
    """Read `Room.unit_notice(manager, unit)` predecessor BEFORE a native check; fail loudly on store errors."""
    from engine.room import Room

    ans = Room.over(store).unit_notice(manager, unit)
    if ans.get("ok"):
        data = ans.get("data")
        return dict(data) if isinstance(data, Mapping) else None
    err = ans.get("error") or {}
    if err.get("code") == "not_found":
        return None
    raise RuntimeError(f"Room.unit_notice({manager!r}, {unit!r}) failed: {err}")


def _observe_unit_notice(store: Any, unit_notices: Any, fact: Mapping[str, Any]) -> dict[str, Any]:
    notices = unit_notices
    if notices is None:
        from engine.supervision import UnitNotices

        notices = UnitNotices
    with store.write(("state", "supervision")) as tx:
        return notices.observe(tx, fact)


def _base_watch_fact(
    *,
    unit: str,
    sender: str,
    meaning: str,
    reason: str,
    now: float,
    error_code: str | None = None,
    native_facts: Mapping[str, Any] | None = None,
    native_facts_json: str | None = None,
    detail: str | None = None,
) -> dict[str, Any]:
    facts_str = native_facts_json
    if facts_str is None and native_facts is not None:
        facts_str = json.dumps(dict(native_facts), sort_keys=True, separators=(",", ":"))
    fact: dict[str, Any] = {
        "manager": WINDOWS_MANAGER,
        "unit": unit,
        "meaning": meaning,
        "reason": reason,
        "source": "watch",
        "sender": sender,
        "invocation_id": None,
        "service_result": None,
        "exit_code": None,
        "exit_status": None,
        "active_state": None,
        "sub_state": None,
        "error_code": error_code,
        "native_facts_json": facts_str,
        "observed_at": now,
    }
    if detail is not None:
        fact["detail"] = detail
    return fact


# ---------------------------------------------------------------------------------------------- shared Windows native reads

def _read_tailscale_service(
    service_name: str,
    run_win: Callable[[Sequence[str]], Mapping[str, Any]],
) -> dict[str, Any]:
    cmd = [
        WINDOWS_POWERSHELL,
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        f"(Get-Service -Name '{service_name}' -ErrorAction Stop).Status.ToString()",
    ]
    res = run_win(cmd)
    if not res.get("ok"):
        return {"ok": False, "error": str(res.get("error") or "get_service_failed")}
    status = str(res.get("stdout") or "").strip()
    if not status:
        return {"ok": False, "error": "empty_service_status"}
    return {"ok": True, "status": status}


def _read_tailscale_serve(
    run_win: Callable[[Sequence[str]], Mapping[str, Any]],
) -> dict[str, Any]:
    res = run_win([TAILSCALE_EXE, "serve", "status", "--json"])
    if not res.get("ok"):
        return {"ok": False, "error": str(res.get("error") or "tailscale_serve_status_failed")}
    raw = str(res.get("stdout") or "").strip()
    if not raw:
        return {"ok": False, "error": "empty_serve_status_output"}
    try:
        parsed = json.loads(raw)
    except ValueError as err:
        return {"ok": False, "error": f"invalid_serve_json: {err}"}
    if not isinstance(parsed, dict):
        return {"ok": False, "error": f"serve_status_not_object: {type(parsed).__name__}"}
    return {"ok": True, "data": parsed}


def _extract_serve_proxy(serve_data: Mapping[str, Any], host: str, port: str) -> tuple[bool, str | None]:
    tcp = serve_data.get("TCP")
    tcp_https = False
    if isinstance(tcp, Mapping):
        port_entry = tcp.get(port)
        if isinstance(port_entry, Mapping):
            tcp_https = bool(port_entry.get("HTTPS"))

    actual_proxy: str | None = None
    web = serve_data.get("Web")
    if isinstance(web, Mapping):
        host_entry = web.get(f"{host}:{port}")
        if isinstance(host_entry, Mapping):
            handlers = host_entry.get("Handlers")
            if isinstance(handlers, Mapping):
                root_handler = handlers.get("/")
                if isinstance(root_handler, Mapping):
                    proxy = root_handler.get("Proxy")
                    if isinstance(proxy, str) and proxy.strip():
                        actual_proxy = proxy.strip()
    return tcp_https, actual_proxy


def _read_scheduled_task(
    task_name: str,
    run_win: Callable[[Sequence[str]], Mapping[str, Any]],
) -> dict[str, Any]:
    ps_cmd = (
        f"$t = Get-ScheduledTask -TaskName '{task_name}' -ErrorAction Stop; "
        f"$i = Get-ScheduledTaskInfo -TaskName '{task_name}' -ErrorAction Stop; "
        "[pscustomobject]@{ "
        "TaskName = $t.TaskName; "
        "State = $t.State.ToString(); "
        "LastRunTime = if ($i.LastRunTime) { $i.LastRunTime.ToString('o') } else { $null }; "
        "LastTaskResult = [int64]$i.LastTaskResult "
        "} | ConvertTo-Json -Compress"
    )
    res = run_win([WINDOWS_POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", ps_cmd])
    if not res.get("ok"):
        return {"ok": False, "error": str(res.get("error") or "get_scheduled_task_failed")}
    raw = str(res.get("stdout") or "").strip()
    try:
        parsed = json.loads(raw)
    except ValueError as err:
        return {"ok": False, "error": f"invalid_task_json: {err}"}
    if not isinstance(parsed, dict):
        return {"ok": False, "error": f"task_json_not_object: {type(parsed).__name__}"}
    state = parsed.get("State")
    last_result = parsed.get("LastTaskResult")
    if not isinstance(state, str) or not state.strip():
        return {"ok": False, "error": "missing_task_state"}
    if isinstance(last_result, bool) or not isinstance(last_result, int):
        return {"ok": False, "error": f"invalid_last_task_result: {last_result!r}"}
    last_run_raw = parsed.get("LastRunTime")
    last_run = str(last_run_raw).strip() if isinstance(last_run_raw, str) and last_run_raw.strip() else None
    return {
        "ok": True,
        "task": task_name,
        "state": state.strip(),
        "last_task_result": int(last_result),
        "LastRunTime": last_run,
    }


def _default_read_nexus(*, check_ping: bool, check_broker: bool) -> dict[str, Any]:
    """Read NEXUS daemon `system.ping` and `system.broker.status` via `oc_common.WorkflowyHTTP`."""
    import oc_workflowy_tab
    from oc_common import WorkflowyHTTP

    async def _run() -> dict[str, Any]:
        async with WorkflowyHTTP() as wf:
            ping_ok = True
            if check_ping:
                raw_ping = await wf.call("system", "ping", {})
                ping_data = json.loads(raw_ping)
                ping_ok = bool(
                    isinstance(ping_data, dict)
                    and (ping_data.get("ok") is True or ping_data.get("success") is True or ping_data.get("status") == "ok")
                )
            endpoint_count: int | None = None
            if check_broker:
                bstatus = await oc_workflowy_tab.broker_status(wf)
                endpoint_count = len(oc_workflowy_tab.workspace_endpoints(bstatus))
            return {"ok": True, "ping_ok": ping_ok, "endpoint_count": endpoint_count}

    try:
        return asyncio.run(_run())
    except Exception as err:  # noqa: BLE001 — native read failure becomes read_unavailable
        return {"ok": False, "error": f"{type(err).__name__}: {err}"[:240]}


# ---------------------------------------------------------------------------------------------- Duty 1: access-heal

# @beacon[
#   id=engine.windows_duties@access_heal,
#   slice_labels=opc-engine,opc-engine-check,opc-mail,
#   kind=ast,
#   comment=D4-9 Duty 1 (job:oc-access-heal, Design §5.1 act 11): reads Room.unit_notice predecessors, checks Windows Tailscale service and configured Serve mappings via native reads, starts a positively stopped service or restores positively missing/mismatched mappings ONCE per run with zero sleeps/retries and zero repair on read_unavailable, and publishes through UnitNotices.observe.,
# ]
def access_heal(
    store: Any,
    *,
    config_path: str | os.PathLike[str] | None = None,
    run_windows: Callable[[Sequence[str]], Mapping[str, Any]] | None = None,
    unit_notices: Any = None,
    clock: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Check and repair Windows Tailscale service and Serve mappings once per run on positive fault only."""
    cfg = load_windows_watch_config(config_path)
    ts_cfg = cfg["tailscale"]
    service_name: str = ts_cfg["service"]
    host: str = ts_cfg["host"]
    serve_map: dict[str, str] = ts_cfg["serve"]

    runner = _default_run_windows if run_windows is None else run_windows
    now = float(clock())
    sender = "job:oc-access-heal"
    repairs: list[dict[str, Any]] = []
    results: list[dict[str, Any]] = []

    # 1. Read predecessor BEFORE native Tailscale service read.
    _read_predecessor(store, WINDOWS_MANAGER, "tailscale")
    svc_obs = _read_tailscale_service(service_name, runner)

    service_running = False
    if not svc_obs["ok"]:
        fact = _base_watch_fact(
            unit="tailscale",
            sender=sender,
            meaning="fault",
            reason="read_unavailable",
            now=now,
            error_code=svc_obs["error"],
        )
        notice_res = _observe_unit_notice(store, unit_notices, fact)
        results.append({"unit": "tailscale", "action": "read_unavailable", "notice_result": notice_res})
        return {"ok": True, "code": 0, "repairs": repairs, "results": results}

    svc_status = svc_obs["status"]
    if svc_status.casefold() == "running":
        service_running = True
        fact = _base_watch_fact(
            unit="tailscale",
            sender=sender,
            meaning="all_clear",
            reason="recovered",
            now=now,
            detail=f"service={service_name} status=Running",
        )
        notice_res = _observe_unit_notice(store, unit_notices, fact)
        results.append({"unit": "tailscale", "action": "healthy", "notice_result": notice_res})
    elif svc_status.casefold() == "stopped":
        # Positively stopped: start ONCE per run (zero sleep/poll loop), then re-read once.
        start_cmd = [
            WINDOWS_POWERSHELL,
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            f"Start-Service -Name '{service_name}' -ErrorAction Stop",
        ]
        repair_res = runner(start_cmd)
        repairs.append({"target": "tailscale", "command": start_cmd, "ok": bool(repair_res.get("ok")), "error": repair_res.get("error")})
        after_obs = _read_tailscale_service(service_name, runner)
        if not after_obs["ok"]:
            fact = _base_watch_fact(
                unit="tailscale",
                sender=sender,
                meaning="fault",
                reason="read_unavailable",
                now=now,
                error_code=after_obs["error"],
                detail="service readback unavailable after Start-Service",
            )
            notice_res = _observe_unit_notice(store, unit_notices, fact)
            results.append({"unit": "tailscale", "action": "read_unavailable", "notice_result": notice_res})
            return {"ok": True, "code": 0, "repairs": repairs, "results": results}
        after_status = after_obs["status"]
        if after_status.casefold() == "running":
            service_running = True
            fact = _base_watch_fact(
                unit="tailscale",
                sender=sender,
                meaning="all_clear",
                reason="recovered",
                now=now,
                detail=f"service={service_name} restarted once -> Running",
            )
            notice_res = _observe_unit_notice(store, unit_notices, fact)
            results.append({"unit": "tailscale", "action": "repaired", "notice_result": notice_res})
        else:
            fact = _base_watch_fact(
                unit="tailscale",
                sender=sender,
                meaning="fault",
                reason="infrastructure_failed",
                now=now,
                native_facts={"component": "tailscale_service", "service": service_name, "status": after_status},
                detail=f"Start-Service attempted once (ok={bool(repair_res.get('ok'))}); status={after_status}",
            )
            notice_res = _observe_unit_notice(store, unit_notices, fact)
            results.append({"unit": "tailscale", "action": "fault", "notice_result": notice_res})
    else:
        fact = _base_watch_fact(
            unit="tailscale",
            sender=sender,
            meaning="fault",
            reason="infrastructure_failed",
            now=now,
            native_facts={"component": "tailscale_service", "service": service_name, "status": svc_status},
        )
        notice_res = _observe_unit_notice(store, unit_notices, fact)
        results.append({"unit": "tailscale", "action": "fault", "notice_result": notice_res})

    if not service_running:
        return {"ok": True, "code": 0, "repairs": repairs, "results": results}

    # 2. Tailscale service is positively Running: check Serve mappings (predecessors read BEFORE native Serve read).
    ports = sorted(serve_map.keys(), key=int)
    for port in ports:
        _read_predecessor(store, WINDOWS_MANAGER, f"tailscale-{port}")

    serve_obs = _read_tailscale_serve(runner)
    if not serve_obs["ok"]:
        for port in ports:
            unit_name = f"tailscale-{port}"
            fact = _base_watch_fact(
                unit=unit_name,
                sender=sender,
                meaning="fault",
                reason="read_unavailable",
                now=now,
                error_code=serve_obs["error"],
            )
            notice_res = _observe_unit_notice(store, unit_notices, fact)
            results.append({"unit": unit_name, "action": "read_unavailable", "notice_result": notice_res})
        return {"ok": True, "code": 0, "repairs": repairs, "results": results}

    missing_ports: list[str] = []
    for port in ports:
        expected_proxy = serve_map[port]
        tcp_https, actual_proxy = _extract_serve_proxy(serve_obs["data"], host, port)
        unit_name = f"tailscale-{port}"
        if tcp_https and actual_proxy == expected_proxy:
            fact = _base_watch_fact(
                unit=unit_name,
                sender=sender,
                meaning="all_clear",
                reason="recovered",
                now=now,
                detail=f"{host}:{port} -> {actual_proxy}",
            )
            notice_res = _observe_unit_notice(store, unit_notices, fact)
            results.append({"unit": unit_name, "action": "healthy", "notice_result": notice_res})
        else:
            missing_ports.append(port)

    if missing_ports:
        # Restore positively missing/mismatched Serve mappings ONCE per run, then re-read Serve status once.
        for port in missing_ports:
            expected_proxy = serve_map[port]
            serve_cmd = [TAILSCALE_EXE, "serve", "--bg", "--yes", f"--https={port}", expected_proxy]
            repair_res = runner(serve_cmd)
            repairs.append(
                {
                    "target": f"tailscale-{port}",
                    "command": serve_cmd,
                    "ok": bool(repair_res.get("ok")),
                    "error": repair_res.get("error"),
                }
            )
        after_serve = _read_tailscale_serve(runner)
        for port in missing_ports:
            unit_name = f"tailscale-{port}"
            expected_proxy = serve_map[port]
            if not after_serve["ok"]:
                fact = _base_watch_fact(
                    unit=unit_name,
                    sender=sender,
                    meaning="fault",
                    reason="read_unavailable",
                    now=now,
                    error_code=after_serve["error"],
                )
                notice_res = _observe_unit_notice(store, unit_notices, fact)
                results.append({"unit": unit_name, "action": "read_unavailable", "notice_result": notice_res})
                continue
            tcp_https, actual_proxy = _extract_serve_proxy(after_serve["data"], host, port)
            if tcp_https and actual_proxy == expected_proxy:
                fact = _base_watch_fact(
                    unit=unit_name,
                    sender=sender,
                    meaning="all_clear",
                    reason="recovered",
                    now=now,
                    detail=f"restored {host}:{port} -> {actual_proxy}",
                )
                notice_res = _observe_unit_notice(store, unit_notices, fact)
                results.append({"unit": unit_name, "action": "repaired", "notice_result": notice_res})
            else:
                fact = _base_watch_fact(
                    unit=unit_name,
                    sender=sender,
                    meaning="fault",
                    reason="infrastructure_failed",
                    now=now,
                    native_facts={
                        "component": "tailscale_serve",
                        "host": host,
                        "port": port,
                        "expected_proxy": expected_proxy,
                        "actual_proxy": actual_proxy,
                        "https": tcp_https,
                    },
                    detail=f"Serve mapping still degraded after one restore attempt ({actual_proxy!r})",
                )
                notice_res = _observe_unit_notice(store, unit_notices, fact)
                results.append({"unit": unit_name, "action": "fault", "notice_result": notice_res})

    return {"ok": True, "code": 0, "repairs": repairs, "results": results}


# ---------------------------------------------------------------------------------------------- Duty 2: workflowy-tab

def _format_profile_label(profile: Any) -> str:
    if profile is None:
        return "not known"
    directory = getattr(profile, "directory", None)
    email = getattr(profile, "email", None)
    if directory and email:
        return f"{directory} ({email})"
    if directory:
        return str(directory)
    return str(profile)


def _prior_tab_attempt_standing(prior: Mapping[str, Any] | None) -> str | None:
    """Return existing native_facts_json if prior is an open failed/unregistered tab-open fault, else None."""
    if (
        prior is None
        or prior.get("meaning") != "fault"
        or prior.get("reason") != "infrastructure_failed"
        or not prior.get("native_facts_json")
    ):
        return None
    raw = str(prior["native_facts_json"])
    try:
        parsed = json.loads(raw)
    except ValueError:
        return None
    if isinstance(parsed, dict) and parsed.get("attempt_state") in ("opened_unregistered", "launch_failed"):
        return raw
    return None


# @beacon[
#   id=engine.windows_duties@workflowy_tab,
#   slice_labels=opc-engine,opc-engine-check,opc-mail,
#   kind=ast,
#   comment=D4-9 Duty 2 (job:oc-workflowy-tab, Design §5.1 act 11, 11-s11:21): reads Room.unit_notice('windows','workflowy-tab') predecessor first, reads NEXUS broker via maintained oc_workflowy_tab without editing it, opens at most ONE personal-profile tab on positive zero endpoints (never on read_unavailable), suppresses repeat opens while an open failed-attempt fault stands (unchanged_fault), and publishes through UnitNotices.observe.,
# ]
def workflowy_tab(
    store: Any,
    *,
    wf_factory: Callable[[], Any] | None = None,
    unit_notices: Any = None,
    clock: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Ensure at least one NEXUS Workflowy tab via maintained `oc_workflowy_tab` with zero tab-open loops."""
    import oc_workflowy_tab

    now = float(clock())
    sender = "job:oc-workflowy-tab"
    unit_name = "workflowy-tab"

    # 1. Read predecessor BEFORE calling NEXUS broker.
    prior = _read_predecessor(store, WINDOWS_MANAGER, unit_name)
    standing_attempt_json = _prior_tab_attempt_standing(prior)

    async def _run_with_client(wf: Any) -> dict[str, Any]:
        try:
            status = await oc_workflowy_tab.broker_status(wf)
        except Exception as err:  # noqa: BLE001 — unreadable broker -> read_unavailable, zero launches
            return {"phase": "read_unavailable", "error": f"{type(err).__name__}: {err}"[:240]}

        endpoints = oc_workflowy_tab.workspace_endpoints(status)
        if endpoints:
            return {"phase": "healthy", "endpoints": len(endpoints)}

        # Positive zero endpoints: suppress repeat launch while an open failed-attempt fault stands.
        if standing_attempt_json is not None:
            return {"phase": "suppressed", "native_facts_json": standing_attempt_json}

        try:
            attempt = await oc_workflowy_tab.replace_tab(
                wf,
                present=lambda s: bool(oc_workflowy_tab.workspace_endpoints(s)),
                url=oc_workflowy_tab.replacement_url(),
            )
        except oc_workflowy_tab.LaunchFailed as err:
            return {
                "phase": "launch_failed",
                "profile": _format_profile_label(err.profile),
                "error": " ".join(str(err).split())[:240],
            }
        except Exception as err:  # noqa: BLE001 — profile resolution or broker recheck refusal
            return {
                "phase": "launch_failed",
                "profile": "not known",
                "error": " ".join(str(err).split())[:240],
            }

        outcome = attempt.get("outcome")
        if outcome in ("present", "returned"):
            return {"phase": "healthy", "outcome": outcome}

        profile_label = _format_profile_label(attempt.get("profile"))
        # One immediate broker readback (zero sleep).
        try:
            after = await oc_workflowy_tab.broker_status(wf)
        except Exception as err:  # noqa: BLE001 — opened tab, readback failed; record open attempt fault to block loop
            return {
                "phase": "opened_unregistered",
                "profile": profile_label,
                "readback_error": f"{type(err).__name__}: {err}"[:200],
            }
        after_endpoints = oc_workflowy_tab.workspace_endpoints(after)
        if after_endpoints:
            return {"phase": "opened_registered", "profile": profile_label, "endpoints": len(after_endpoints)}
        return {"phase": "opened_unregistered", "profile": profile_label}

    async def _driver() -> dict[str, Any]:
        if wf_factory is not None:
            client = wf_factory()
            if hasattr(client, "__aenter__"):
                async with client as wf:
                    return await _run_with_client(wf)
            return await _run_with_client(client)
        from oc_common import WorkflowyHTTP

        async with WorkflowyHTTP() as wf:
            return await _run_with_client(wf)

    try:
        outcome = asyncio.run(_driver())
    except Exception as err:  # noqa: BLE001 — client context open error -> read_unavailable, zero launches
        outcome = {"phase": "read_unavailable", "error": f"{type(err).__name__}: {err}"[:240]}

    phase = outcome["phase"]
    if phase == "read_unavailable":
        fact = _base_watch_fact(
            unit=unit_name,
            sender=sender,
            meaning="fault",
            reason="read_unavailable",
            now=now,
            error_code=outcome["error"],
        )
        notice_res = _observe_unit_notice(store, unit_notices, fact)
        return {"ok": True, "code": 0, "action": "read_unavailable", "launched": False, "notice_result": notice_res}

    if phase in ("healthy", "opened_registered"):
        fact = _base_watch_fact(
            unit=unit_name,
            sender=sender,
            meaning="all_clear",
            reason="recovered",
            now=now,
            detail=f"endpoints={outcome.get('endpoints', 1)}",
        )
        notice_res = _observe_unit_notice(store, unit_notices, fact)
        return {
            "ok": True,
            "code": 0,
            "action": phase,
            "launched": phase == "opened_registered",
            "notice_result": notice_res,
        }

    if phase == "suppressed":
        fact = _base_watch_fact(
            unit=unit_name,
            sender=sender,
            meaning="fault",
            reason="infrastructure_failed",
            now=now,
            native_facts_json=outcome["native_facts_json"],
            detail="suppressed repeated tab open while prior failed-attempt fault stands",
        )
        notice_res = _observe_unit_notice(store, unit_notices, fact)
        return {"ok": True, "code": 0, "action": "suppressed", "launched": False, "notice_result": notice_res}

    if phase == "opened_unregistered":
        native_facts: dict[str, Any] = {
            "component": "workflowy_tab",
            "attempt_state": "opened_unregistered",
            "profile": outcome.get("profile") or "not known",
            "endpoints": 0,
        }
        fact = _base_watch_fact(
            unit=unit_name,
            sender=sender,
            meaning="fault",
            reason="infrastructure_failed",
            now=now,
            native_facts=native_facts,
            detail=outcome.get("readback_error") or "tab opened once; zero broker endpoints on immediate readback",
        )
        notice_res = _observe_unit_notice(store, unit_notices, fact)
        return {"ok": True, "code": 0, "action": "opened_unregistered", "launched": True, "notice_result": notice_res}

    # phase == "launch_failed"
    fact = _base_watch_fact(
        unit=unit_name,
        sender=sender,
        meaning="fault",
        reason="infrastructure_failed",
        now=now,
        native_facts={
            "component": "workflowy_tab",
            "attempt_state": "launch_failed",
            "profile": outcome.get("profile") or "not known",
            "error": outcome.get("error") or "launch_failed",
        },
        detail=outcome.get("error"),
    )
    notice_res = _observe_unit_notice(store, unit_notices, fact)
    return {"ok": True, "code": 0, "action": "launch_failed", "launched": False, "notice_result": notice_res}


# ---------------------------------------------------------------------------------------------- Duty 3: windows-watch

# @beacon[
#   id=engine.windows_duties@windows_watch,
#   slice_labels=opc-engine,opc-engine-check,opc-mail,
#   kind=ast,
#   comment=Five-minute job:oc-windows-watch: first observes WSL/Windows App HTTP and fresh/keeper mounts with first-fault evidence via the core notice identity, then preserves native Tailscale/Serve, NEXUS and Task Scheduler checks; one Room predecessor and UnitNotices owner, no repair.,
# ]
def windows_watch(
    store: Any,
    *,
    config_path: str | os.PathLike[str] | None = None,
    run_windows: Callable[[Sequence[str]], Mapping[str, Any]] | None = None,
    read_nexus: Callable[..., Mapping[str, Any]] | None = None,
    unit_notices: Any = None,
    clock: Callable[[], float] = time.time,
    read_integration: Callable[[], dict[str, Any]] | None = None,
    integration_folder: Path | None = None,
) -> dict[str, Any]:
    """Observe WSL integration and existing Windows targets; publish only through core notices."""
    from . import wsl_integration
    from .supervision import UnitNotices
    from published_source import identity_from_file

    cfg = load_windows_watch_config(config_path)
    ts_cfg = cfg["tailscale"]
    service_name: str = ts_cfg["service"]
    host: str = ts_cfg["host"]
    serve_map: dict[str, str] = ts_cfg["serve"]
    nexus_cfg = cfg["nexus"]
    tasks = cfg["scheduled_tasks"]

    runner = _default_run_windows if run_windows is None else run_windows
    nexus_reader = _default_read_nexus if read_nexus is None else read_nexus
    now = float(clock())
    sender = "job:oc-windows-watch"
    observations: list[dict[str, Any]] = []

    # Revision 1 [ap:X2LJEU]: independent Linux evidence must precede Windows-dependent duties.
    prior = _read_predecessor(store, WINDOWS_MANAGER, "wsl-integration")
    integration = (read_integration or wsl_integration.sample)()
    integration["companion_source"] = identity_from_file(__file__)
    outcomes = wsl_integration.categories(integration)
    healthy = all(value == "success" for value in outcomes.values())
    labels = {
        "wsl_app": "App GET from WSL", "windows_app": "App GET from Windows",
        "windows_control": "Windows OpenCode GET on port 4096",
        "fresh_c": "C: read in the fresh view", "fresh_e": "E: read in the fresh view",
        "keeper_c": "C: read in the keeper view", "keeper_e": "E: read in the keeper view",
    }
    fact = _base_watch_fact(
        unit="wsl-integration", sender=sender, now=now,
        meaning="all_clear" if healthy else "fault",
        reason="recovered" if healthy else "infrastructure_failed",
        native_facts=outcomes,
        detail="; ".join(f"{labels[key]}: {value}" for key, value in outcomes.items())
        + "\nNative observations: " + json.dumps(integration, sort_keys=True),
    )
    folder = integration_folder if integration_folder is not None else wsl_integration.evidence_folder()
    evidence: dict[str, Any] = {}
    try:
        folder.mkdir(parents=True, exist_ok=True)
        wsl_integration.retain(folder, now)
    except OSError as exc:
        evidence["cleanup_error"] = f"{type(exc).__name__}: {exc}"
    try:
        if healthy:
            wsl_integration.remember_success(folder, integration)
        elif not UnitNotices.same_fault(prior, fact):
            evidence.update(wsl_integration.capture(folder, integration))
    except (OSError, ValueError) as exc:
        evidence["capture_error"] = f"{type(exc).__name__}: {exc}"
    fact["detail"] += (
        "\nEvidence: " + json.dumps(evidence, sort_keys=True)
        + "\n" + wsl_integration.CAPTURE_LIMIT
        + "\nIndependent Cloudflare door: https://mgr.example-app.test/m"
    )
    observations.append({
        "unit": "wsl-integration", "action": "healthy" if healthy else "fault",
        "evidence": evidence, "notice_result": _observe_unit_notice(store, unit_notices, fact),
    })

    # 1. Windows Tailscale service.
    _read_predecessor(store, WINDOWS_MANAGER, "tailscale")
    svc_obs = _read_tailscale_service(service_name, runner)
    if not svc_obs["ok"]:
        fact = _base_watch_fact(
            unit="tailscale",
            sender=sender,
            meaning="fault",
            reason="read_unavailable",
            now=now,
            error_code=svc_obs["error"],
        )
        action = "read_unavailable"
    elif svc_obs["status"].casefold() == "running":
        fact = _base_watch_fact(
            unit="tailscale",
            sender=sender,
            meaning="all_clear",
            reason="recovered",
            now=now,
            detail=f"service={service_name} status=Running",
        )
        action = "healthy"
    else:
        fact = _base_watch_fact(
            unit="tailscale",
            sender=sender,
            meaning="fault",
            reason="infrastructure_failed",
            now=now,
            native_facts={"component": "tailscale_service", "service": service_name, "status": svc_obs["status"]},
        )
        action = "fault"
    observations.append({"unit": "tailscale", "action": action, "notice_result": _observe_unit_notice(store, unit_notices, fact)})

    # 2. Tailscale Serve mappings.
    ports = sorted(serve_map.keys(), key=int)
    for port in ports:
        _read_predecessor(store, WINDOWS_MANAGER, f"tailscale-{port}")
    serve_obs = _read_tailscale_serve(runner)
    for port in ports:
        unit_name = f"tailscale-{port}"
        expected_proxy = serve_map[port]
        if not serve_obs["ok"]:
            fact = _base_watch_fact(
                unit=unit_name,
                sender=sender,
                meaning="fault",
                reason="read_unavailable",
                now=now,
                error_code=serve_obs["error"],
            )
            action = "read_unavailable"
        else:
            tcp_https, actual_proxy = _extract_serve_proxy(serve_obs["data"], host, port)
            if tcp_https and actual_proxy == expected_proxy:
                fact = _base_watch_fact(
                    unit=unit_name,
                    sender=sender,
                    meaning="all_clear",
                    reason="recovered",
                    now=now,
                    detail=f"{host}:{port} -> {actual_proxy}",
                )
                action = "healthy"
            else:
                fact = _base_watch_fact(
                    unit=unit_name,
                    sender=sender,
                    meaning="fault",
                    reason="infrastructure_failed",
                    now=now,
                    native_facts={
                        "component": "tailscale_serve",
                        "host": host,
                        "port": port,
                        "expected_proxy": expected_proxy,
                        "actual_proxy": actual_proxy,
                        "https": tcp_https,
                    },
                )
                action = "fault"
        observations.append({"unit": unit_name, "action": action, "notice_result": _observe_unit_notice(store, unit_notices, fact)})

    # 3. NEXUS daemon (system.ping + system.broker.status).
    if nexus_cfg["check_ping"] or nexus_cfg["check_broker"]:
        _read_predecessor(store, WINDOWS_MANAGER, "nexus-daemon")
        nx_obs = nexus_reader(check_ping=nexus_cfg["check_ping"], check_broker=nexus_cfg["check_broker"])
        if not nx_obs.get("ok"):
            fact = _base_watch_fact(
                unit="nexus-daemon",
                sender=sender,
                meaning="fault",
                reason="read_unavailable",
                now=now,
                error_code=str(nx_obs.get("error") or "nexus_read_failed"),
            )
            action = "read_unavailable"
        else:
            ping_ok = bool(nx_obs.get("ping_ok", True))
            endpoint_count = nx_obs.get("endpoint_count")
            broker_bad = nexus_cfg["check_broker"] and (
                isinstance(endpoint_count, bool) or not isinstance(endpoint_count, int) or endpoint_count <= 0
            )
            if (nexus_cfg["check_ping"] and not ping_ok) or broker_bad:
                fact = _base_watch_fact(
                    unit="nexus-daemon",
                    sender=sender,
                    meaning="fault",
                    reason="infrastructure_failed",
                    now=now,
                    native_facts={
                        "component": "nexus_daemon",
                        "ping_ok": ping_ok,
                        "endpoint_count": endpoint_count,
                    },
                )
                action = "fault"
            else:
                fact = _base_watch_fact(
                    unit="nexus-daemon",
                    sender=sender,
                    meaning="all_clear",
                    reason="recovered",
                    now=now,
                    detail=f"ping_ok={ping_ok} endpoints={endpoint_count}",
                )
                action = "healthy"
        observations.append({"unit": "nexus-daemon", "action": action, "notice_result": _observe_unit_notice(store, unit_notices, fact)})

    # 4. Windows Task Scheduler tasks (native State, LastRunTime, LastTaskResult only).
    for entry in tasks:
        task_name = entry["name"]
        _read_predecessor(store, WINDOWS_MANAGER, task_name)
        t_obs = _read_scheduled_task(task_name, runner)
        if not t_obs["ok"]:
            fact = _base_watch_fact(
                unit=task_name,
                sender=sender,
                meaning="fault",
                reason="read_unavailable",
                now=now,
                error_code=t_obs["error"],
            )
            action = "read_unavailable"
        else:
            state = t_obs["state"]
            last_res = t_obs["last_task_result"]
            is_fault = state.casefold() == "disabled" or last_res not in (0, SCHED_S_TASK_RUNNING)
            if is_fault:
                fact = _base_watch_fact(
                    unit=task_name,
                    sender=sender,
                    meaning="fault",
                    reason="infrastructure_failed",
                    now=now,
                    native_facts={
                        "component": "windows_scheduled_task",
                        "task": task_name,
                        "state": state,
                        "last_task_result": last_res,
                        "LastRunTime": t_obs["LastRunTime"],
                    },
                )
                action = "fault"
            else:
                fact = _base_watch_fact(
                    unit=task_name,
                    sender=sender,
                    meaning="all_clear",
                    reason="recovered",
                    now=now,
                    detail=f"state={state} last_task_result={last_res}",
                )
                action = "healthy"
        observations.append({"unit": task_name, "action": action, "notice_result": _observe_unit_notice(store, unit_notices, fact)})

    return {
        "ok": True, "code": 0, "observed": len(observations), "observations": observations,
        "companion_source": identity_from_file(__file__),
    }
