"""Single host-internal pidfd-verified generation stop actuator (U3-P7 / packet-u3i L217).

Serves both admitted callers: ``reason='close'`` (I-8 permanent close) and ``reason='replace'``
(internal admitted U2-P5 live-generation replacement). Retains actual stop evidence through
the Core receipt owner, never lifecycle state, ``host.sqlite3`` or ``drained_generation``.
The seven-key native result and verified population mechanics remain unchanged.
"""
from __future__ import annotations

import asyncio
from collections.abc import Mapping
import errno
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
from typing import Any, Literal

_SCRIPTS = str(Path(__file__).resolve().parents[1])
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

from engine.state import process as process_state
from engine.state.process import BOOT_ID_PATH, PROC, _parse_pid_start, _parse_stat, _read_boot_id
from . import census

STOP_GRACE_S: float = 10.0
KILL_GRACE_S: float = 10.0
_CGROUP_ROOT = Path("/sys/fs/cgroup")


def open_verified_pidfd(
    pid: Any,
    pid_start: Any,
    boot_id: Any,
    *,
    proc: Path = PROC,
    boot_id_path: Path = BOOT_ID_PATH,
) -> tuple[Literal["alive", "gone", "not_known"], int | None]:
    """Open ``os.pidfd_open(pid)`` and re-verify ``boot_id`` + ``/proc/<pid>/stat`` while holding ``fd``.

    Returns ``('alive', fd)`` (caller owns closing ``fd``), ``('gone', None)``, or ``('not_known', None)``.
    """
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return ("not_known", None)
    expected_start = _parse_pid_start(pid_start)
    if expected_start is None:
        return ("not_known", None)
    if not isinstance(boot_id, str) or not boot_id.strip():
        return ("not_known", None)
    expected_boot = boot_id.strip()

    proc_root = Path(proc)
    boot_path = Path(boot_id_path)
    current_boot = _read_boot_id(boot_path)
    if current_boot is None:
        return ("not_known", None)
    if expected_boot != current_boot:
        return ("gone", None)

    try:
        fd = os.pidfd_open(pid)
    except ProcessLookupError:
        return ("gone", None)
    except OSError:
        return ("not_known", None)

    try:
        confirm_boot = _read_boot_id(boot_path)
        if confirm_boot is None:
            os.close(fd)
            return ("not_known", None)
        if confirm_boot != expected_boot:
            os.close(fd)
            return ("gone", None)

        try:
            stat_text = (proc_root / str(pid) / "stat").read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            os.close(fd)
            return ("gone", None)
        except OSError:
            os.close(fd)
            return ("not_known", None)

        parsed = _parse_stat(stat_text)
        if parsed is None:
            os.close(fd)
            return ("not_known", None)
        state, actual_start = parsed
        if actual_start != expected_start or state in ("Z", "X"):
            os.close(fd)
            return ("gone", None)
        return ("alive", fd)
    except BaseException:
        try:
            os.close(fd)
        except OSError:
            pass
        raise


async def _await_pidfds(fds: Mapping[int, int], wait_s: float) -> set[int]:
    """Await kernel exit events off-loop via ``loop.add_reader``; returns pids still alive after ``wait_s``."""
    if not fds:
        return set()
    loop = asyncio.get_running_loop()
    remaining = set(fds.keys())
    registered: dict[int, int] = {}
    done: asyncio.Future[None] = loop.create_future()

    def on_ready(pid: int, fd: int) -> None:
        if pid in registered:
            loop.remove_reader(fd)
            registered.pop(pid, None)
        remaining.discard(pid)
        if not remaining and not done.done():
            done.set_result(None)

    def on_timeout() -> None:
        if not done.done():
            done.set_result(None)

    timer = loop.call_later(max(0.0, float(wait_s)), on_timeout)
    try:
        for pid, fd in fds.items():
            loop.add_reader(fd, on_ready, pid, fd)
            registered[pid] = fd
        await done
    finally:
        timer.cancel()
        for fd in registered.values():
            loop.remove_reader(fd)
    return remaining


async def _await_scope_emptied(
    run_scope: str,
    *,
    recorded_boot_id: str | None,
    wait_s: float,
    boot_id_path: Path = BOOT_ID_PATH,
    cgroup_root: Path = _CGROUP_ROOT,
) -> Literal["emptied", "populated", "not_known"]:
    """Await cgroup v2 ``cgroup.events`` ``EPOLLPRI|EPOLLERR`` off-loop via ``loop.add_reader``.

    ``ENOENT``/``ENODEV`` from ``os.open``/``pread``/``epoll`` defer to ``census.scope_emptied``;
    any other ``OSError`` remains ``not_known``.
    """
    state = census.scope_emptied(
        run_scope,
        recorded_boot_id=recorded_boot_id,
        boot_id_path=boot_id_path,
        cgroup_root=cgroup_root,
    )
    if state != "populated" or wait_s <= 0:
        return state

    scope_dir = census._resolve_scope_dir(run_scope, cgroup_root)
    if scope_dir is None:
        return "not_known"
    events_path = scope_dir / "cgroup.events"
    try:
        fd = os.open(events_path, os.O_RDONLY)
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ENODEV):
            return census.scope_emptied(
                run_scope,
                recorded_boot_id=recorded_boot_id,
                boot_id_path=boot_id_path,
                cgroup_root=cgroup_root,
            )
        return "not_known"

    ep = None
    try:
        try:
            os.pread(fd, 256, 0)
            ep = select.epoll()
            ep.register(fd, select.EPOLLPRI | select.EPOLLERR)
        except OSError as exc:
            if exc.errno in (errno.ENOENT, errno.ENODEV):
                return census.scope_emptied(
                    run_scope,
                    recorded_boot_id=recorded_boot_id,
                    boot_id_path=boot_id_path,
                    cgroup_root=cgroup_root,
                )
            return "not_known"

        loop = asyncio.get_running_loop()
        done: asyncio.Future[str | None] = loop.create_future()
        ep_fd = ep.fileno()

        def on_event() -> None:
            try:
                ep.poll(0)
                os.pread(fd, 256, 0)
            except OSError as exc:
                cur = (
                    census.scope_emptied(
                        run_scope,
                        recorded_boot_id=recorded_boot_id,
                        boot_id_path=boot_id_path,
                        cgroup_root=cgroup_root,
                    )
                    if exc.errno in (errno.ENOENT, errno.ENODEV)
                    else "not_known"
                )
                if not done.done():
                    done.set_result(cur)
                return
            cur = census.scope_emptied(
                run_scope,
                recorded_boot_id=recorded_boot_id,
                boot_id_path=boot_id_path,
                cgroup_root=cgroup_root,
            )
            if cur != "populated" and not done.done():
                done.set_result(None)

        def on_timeout() -> None:
            if not done.done():
                done.set_result(None)

        timer = loop.call_later(max(0.0, float(wait_s)), on_timeout)
        loop.add_reader(ep_fd, on_event)
        try:
            # Re-check once after arming epoll so a transition between open() and register() never stalls.
            if (
                census.scope_emptied(
                    run_scope,
                    recorded_boot_id=recorded_boot_id,
                    boot_id_path=boot_id_path,
                    cgroup_root=cgroup_root,
                )
                != "populated"
                and not done.done()
            ):
                done.set_result(None)
            event_state = await done
            if event_state is not None:
                return event_state
        finally:
            timer.cancel()
            loop.remove_reader(ep_fd)
    finally:
        if ep is not None:
            try:
                ep.close()
            except OSError:
                pass
        try:
            os.close(fd)
        except OSError:
            pass

    return census.scope_emptied(
        run_scope,
        recorded_boot_id=recorded_boot_id,
        boot_id_path=boot_id_path,
        cgroup_root=cgroup_root,
    )


def _dedupe_unknown(entries: list[dict]) -> list[dict]:
    seen: set[tuple[Any, Any, Any]] = set()
    out: list[dict] = []
    for item in entries:
        key = (item.get("pid"), item.get("step"), item.get("error"))
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


def _witness_from_receipt(
    stop_receipt: Mapping[str, Any],
) -> tuple[dict[str, Any] | None, str | None, str | None]:
    """Extract original (witness, run_scope, recorded_boot_id) from a receipt without reading live rows."""
    target = stop_receipt.get("target_witness")
    if target is None:
        return None, None, None
    pid, pid_start, boot_id = target.get("pid"), target.get("pid_start"), target.get("boot_id")
    if pid is not None and pid_start is not None and boot_id is not None:
        witness: dict[str, Any] | None = {
            "pid": int(pid),
            "pid_start": int(pid_start),
            "boot_id": str(boot_id),
        }
    elif pid is None and pid_start is None:
        witness = None
    else:
        witness = {"pid": pid, "pid_start": pid_start, "boot_id": boot_id}
    return witness, target.get("run_scope"), boot_id


# @beacon[
#   id=claude-headless@stop_generation,
#   slice_labels=opc-claude-host-sessions,opc-neon-host,
#   kind=ast,
#   comment=The one recorded generation actuator binds the original receipt or captures an existing native-owner origin, records each actual attempt and outcome through Core, then returns the unchanged seven-key native result. Its single effect body keeps verified pidfds, census scope/binding rules, off-loop KillUnit and existing graces; no lifecycle, drain, subscription, preemption or recovery state is added.,
# ]
async def stop_generation(
    owner: Any,
    session_id: str,
    generation: int,
    *,
    witness: dict | None,
    run_scope: str | None = None,
    recorded_boot_id: str | None = None,
    reason: Literal["close", "replace"] = "close",
    stop_grace_s: float = STOP_GRACE_S,
    kill_grace_s: float = KILL_GRACE_S,
    proc: Path = PROC,
    boot_id_path: Path = BOOT_ID_PATH,
    cgroup_root: Path = _CGROUP_ROOT,
    stop_id: str | None = None,
    stop_receipt: Mapping[str, Any] | None = None,
    entry_point: str = "native.stop_generation",
    requester: Mapping[str, Any] | None = None,
) -> dict:
    """Record the existing native act without changing its authority, mechanics or result."""
    from engine.room import Room
    from engine.state import sessions

    host = getattr(owner, "host", owner)
    store = getattr(host, "engine_store", None)
    engine = "antigravity" if host is not owner else "claude"
    if store is not None:
        if stop_receipt is None and stop_id is not None:
            answer = await host.run_db(lambda: Room.over(store).stop_receipt(stop_id))
            if not answer["ok"]:
                raise ValueError(f"stop receipt not found: {stop_id}")
            stop_receipt = answer["data"]
        if stop_receipt is None:
            target = dict(witness or {})
            target.update(run_scope=run_scope, boot_id=recorded_boot_id or target.get("boot_id"))
            stop_receipt = await host.run_db(lambda: sessions._record_native_stop(
                store, session=session_id, engine=engine, generation=generation,
                entry_point=entry_point, target_witness=target, requester=requester,
            ))
        if (stop_receipt["session_id"], stop_receipt["engine"], stop_receipt["generation"]) != (
            session_id, engine, generation,
        ):
            raise ValueError("stop receipt target does not match the native invocation")
        stop_id = stop_receipt["stop_id"]
        if stop_receipt.get("target_witness") is not None:
            witness, run_scope, recorded_boot_id = _witness_from_receipt(stop_receipt)

    async def record(event=None, result=None):
        if store is None:
            return

        def write():
            with store.write("state") as tx:
                sessions.record_stop_actuation(tx, stop_id, event=event, result=result)

        try:
            await host.run_db(write)
        except Exception as error:
            raise RuntimeError(f"stop receipt evidence write failed: {type(error).__name__}: {error}") from error

    result = await _stop_generation_effect(
        session_id, generation, witness=witness, run_scope=run_scope,
        recorded_boot_id=recorded_boot_id, reason=reason, stop_grace_s=stop_grace_s,
        kill_grace_s=kill_grace_s, proc=proc, boot_id_path=boot_id_path,
        cgroup_root=cgroup_root, record=record,
    )
    await record(result=result)
    return result


async def _stop_generation_effect(
    session_id: str, generation: int, *, witness: dict | None,
    run_scope: str | None, recorded_boot_id: str | None,
    reason: Literal["close", "replace"], stop_grace_s: float, kill_grace_s: float,
    proc: Path, boot_id_path: Path, cgroup_root: Path, record: Any,
) -> dict:
    """The single verified signal body; evidence callbacks do not decide stop policy."""
    if reason not in ("close", "replace"):
        raise ValueError(f"invalid stop_generation reason: {reason!r} (expected 'close' or 'replace')")

    scope_label = run_scope if run_scope is not None else "identity_carrying_only"
    not_known_code = "frontend_not_known" if reason == "replace" else "process_not_known"
    stuck_code = "old_generation_stop_stuck" if reason == "replace" else "close_stuck"

    def _result(
        status: str,
        code: str | None,
        pids: list[int],
        detail: str,
        unknown_proc_entries: list[dict] | None = None,
    ) -> dict:
        return {
            "status": status,
            "code": code,
            "reason": reason,
            "pids": list(pids),
            "scope": scope_label,
            "detail": detail,
            "unknown_proc_entries": list(unknown_proc_entries or []),
        }

    # Step 0: boot-id resolution and cross-boot proof.
    effective_boot_id = (
        recorded_boot_id
        if recorded_boot_id is not None
        else (witness.get("boot_id") if isinstance(witness, dict) else None)
    )
    current_boot = process_state._read_boot_id(Path(boot_id_path))
    if current_boot is None:
        return _result("not_known", not_known_code, [], "not known (kernel boot_id unreadable)")
    if isinstance(effective_boot_id, str) and effective_boot_id.strip() and effective_boot_id.strip() != current_boot:
        return _result("already_absent", None, [], "already_absent (boot_id changed)")

    # Step 1: verify frontend witness on the same boot (while holding fd).
    frontend_pid: int | None = None
    frontend_fd: int | None = None
    if witness is not None:
        if not isinstance(witness, dict):
            return _result("not_known", not_known_code, [], "not known (witness must be a dict or None)")
        w_state, w_fd = open_verified_pidfd(
            witness.get("pid"),
            witness.get("pid_start"),
            witness.get("boot_id"),
            proc=proc,
            boot_id_path=boot_id_path,
        )
        if w_state == "not_known":
            return _result("not_known", not_known_code, [], "not known (frontend witness invalid or unreadable)")
        if w_state == "alive" and w_fd is not None:
            frontend_pid = int(witness["pid"])
            frontend_fd = w_fd

    open_fds: dict[int, int] = {}
    verified_witnesses: dict[int, dict] = {}
    if frontend_pid is not None and frontend_fd is not None:
        open_fds[frontend_pid] = frontend_fd
        verified_witnesses[frontend_pid] = dict(witness)

    async def send(fd: int, pid: int, sig: signal.Signals) -> None:
        target = verified_witnesses[pid]
        await record(event={
            "kind": "signal", "state": "attempted", "signal": sig.name, "target": target,
        })
        try:
            signal.pidfd_send_signal(fd, sig)
        except ProcessLookupError:
            await record(event={
                "kind": "signal", "state": "observed", "signal": sig.name,
                "target": target, "outcome": "already_absent",
            })
            raise
        except OSError as error:
            await record(event={
                "kind": "signal", "state": "observed", "signal": sig.name,
                "target": target, "outcome": "not_known", "error": f"{type(error).__name__}: {error}",
            })
            raise
        await record(event={
            "kind": "signal", "state": "observed", "signal": sig.name,
            "target": target, "outcome": "sent",
        })

    try:
        # Step 2a: Scoped population stop (Neon / declared run_scope).
        if run_scope is not None:
            scope_state = census.scope_emptied(
                run_scope,
                recorded_boot_id=effective_boot_id,
                boot_id_path=boot_id_path,
                cgroup_root=cgroup_root,
            )
            if scope_state == "not_known":
                return _result("not_known", not_known_code, [], "not known (run_scope state unreadable)")
            if frontend_fd is None and scope_state == "emptied":
                return _result("already_absent", None, [], "already_absent (scope emptied)")

            signaled_pids: list[int] = []
            frontend_alive = frontend_fd is not None
            if frontend_alive and frontend_pid is not None and frontend_fd is not None:
                try:
                    await send(frontend_fd, frontend_pid, signal.SIGTERM)
                except ProcessLookupError:
                    frontend_alive = False
                except OSError as exc:
                    return _result(
                        "not_known",
                        not_known_code,
                        signaled_pids,
                        f"not known (SIGTERM pidfd_send_signal failed: {type(exc).__name__}: {exc})",
                    )
                else:
                    signaled_pids.append(frontend_pid)
                    remaining = await _await_pidfds({frontend_pid: frontend_fd}, stop_grace_s)
                    frontend_alive = bool(remaining)

            scope_state = census.scope_emptied(
                run_scope,
                recorded_boot_id=effective_boot_id,
                boot_id_path=boot_id_path,
                cgroup_root=cgroup_root,
            )
            if not frontend_alive and scope_state == "emptied":
                return _result("orphans_ended", None, signaled_pids, "orphans_ended (scope emptied)")
            if scope_state == "not_known":
                return _result("not_known", not_known_code, signaled_pids, "not known (run_scope state unreadable)")

            # Escalate: one KillUnit of the recorded scope unit off the listener loop + SIGKILL on any still-alive frontend.
            scope_dir = census._resolve_scope_dir(run_scope, cgroup_root)
            if scope_dir is None or not scope_dir.name.endswith(".scope"):
                return _result("not_known", not_known_code, signaled_pids, "not known (invalid run_scope path)")
            kill_unit_argv = [
                "sudo",
                "-n",
                "/usr/bin/busctl",
                "--system",
                "call",
                "org.freedesktop.systemd1",
                "/org/freedesktop/systemd1",
                "org.freedesktop.systemd1.Manager",
                "KillUnit",
                "ssi",
                scope_dir.name,
                "all",
                "9",
            ]
            await record(event={
                "kind": "scope", "state": "attempted", "action": "KillUnit",
                "signal": "SIGKILL", "target": {"scope": run_scope, "unit": scope_dir.name},
            })
            try:
                completed = await asyncio.to_thread(
                    subprocess.run,
                    kill_unit_argv,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                kill_failed = completed.returncode != 0
                await record(event={
                    "kind": "scope", "state": "observed", "action": "KillUnit",
                    "target": {"scope": run_scope, "unit": scope_dir.name},
                    "outcome": "refused" if kill_failed else "succeeded",
                    "returncode": completed.returncode,
                })
            except OSError as error:
                kill_failed = True
                await record(event={
                    "kind": "scope", "state": "observed", "action": "KillUnit",
                    "target": {"scope": run_scope, "unit": scope_dir.name},
                    "outcome": "not_known", "error": f"{type(error).__name__}: {error}",
                })

            if kill_failed:
                # The sole scope reader chooses after any bus failure; never inspect busctl error text.
                scope_state = census.scope_emptied(
                    run_scope,
                    recorded_boot_id=effective_boot_id,
                    boot_id_path=boot_id_path,
                    cgroup_root=cgroup_root,
                )
                if scope_state != "emptied":
                    return _result(
                        "scope_stop_failed",
                        "scope_kill_refused",
                        signaled_pids,
                        f"scope_stop_failed (KillUnit failed; scope_state={scope_state})",
                    )
                # Emptied follows the existing frontend verification and scope-success path below.

            if frontend_alive and frontend_pid is not None and frontend_fd is not None:
                try:
                    await send(frontend_fd, frontend_pid, signal.SIGKILL)
                except ProcessLookupError:
                    frontend_alive = False
                except OSError as exc:
                    return _result(
                        "not_known",
                        not_known_code,
                        signaled_pids,
                        f"not known (SIGKILL pidfd_send_signal failed: {type(exc).__name__}: {exc})",
                    )

            scope_wait = _await_scope_emptied(
                run_scope,
                recorded_boot_id=effective_boot_id,
                wait_s=kill_grace_s,
                boot_id_path=boot_id_path,
                cgroup_root=cgroup_root,
            )
            if frontend_alive and frontend_pid is not None and frontend_fd is not None:
                remaining_after_kill, scope_state = await asyncio.gather(
                    _await_pidfds({frontend_pid: frontend_fd}, kill_grace_s),
                    scope_wait,
                )
                frontend_alive = bool(remaining_after_kill)
            else:
                scope_state = await scope_wait

            if not frontend_alive and scope_state == "emptied":
                return _result("orphans_ended", None, signaled_pids, "orphans_ended (scope emptied)")
            if scope_state == "not_known":
                return _result("not_known", not_known_code, signaled_pids, "not known (run_scope state unreadable)")
            stuck_pids = [frontend_pid] if (frontend_alive and frontend_pid is not None) else []
            return _result(
                "close_stuck",
                stuck_code,
                stuck_pids,
                "close_stuck (scope still populated or frontend alive)",
            )

        # Step 2b: Claude identity-carrying population stop (run_scope is None).
        census_witness = {
            "pid_start": witness.get("pid_start") if witness is not None else None,
            "boot_id": witness.get("boot_id") if witness is not None else None,
        }
        scan = await asyncio.to_thread(
            census.by_binding, session_id, generation, proc=proc,
            boot_id_path=boot_id_path, **census_witness,
        )
        unknown_entries: list[dict] = list(scan["unknown_proc_entries"])
        for member in scan["processes"]:
            mpid = int(member["pid"])
            if mpid in open_fds:
                continue
            m_state, m_fd = open_verified_pidfd(
                mpid,
                member["pid_start"],
                current_boot,
                proc=proc,
                boot_id_path=boot_id_path,
            )
            if m_state == "alive" and m_fd is not None:
                open_fds[mpid] = m_fd
                verified_witnesses[mpid] = {**member, "pid": mpid, "boot_id": current_boot}
            elif m_state == "not_known":
                unknown_entries.append(
                    {"pid": mpid, "step": "pidfd_verify", "error": "unreadable witness during pidfd verification"}
                )
        unknown_entries = _dedupe_unknown(unknown_entries)

        if not open_fds:
            if unknown_entries:
                return _result(
                    "not_known",
                    "proc_entries_unreadable",
                    [],
                    "not known (unreadable same-user /proc entries)",
                    unknown_entries,
                )
            return _result(
                "already_absent",
                None,
                [],
                "already_absent (identity-carrying processes only)",
                [],
            )

        live_fds: dict[int, int] = {}
        signaled_set: set[int] = set()
        for pid, fd in list(open_fds.items()):
            try:
                await send(fd, pid, signal.SIGTERM)
            except ProcessLookupError:
                continue
            except OSError as exc:
                return _result(
                    "not_known",
                    not_known_code,
                    sorted(signaled_set),
                    f"not known (SIGTERM pidfd_send_signal failed for {pid}: {type(exc).__name__}: {exc})",
                    unknown_entries,
                )
            live_fds[pid] = fd
            signaled_set.add(pid)

        signaled_pids = sorted(signaled_set)
        remaining = await _await_pidfds(live_fds, stop_grace_s)

        still_alive: set[int] = set()
        if remaining:
            kill_fds: dict[int, int] = {}
            for pid in sorted(remaining):
                fd = live_fds[pid]
                try:
                    await send(fd, pid, signal.SIGKILL)
                except ProcessLookupError:
                    continue
                except OSError as exc:
                    return _result(
                        "not_known",
                        not_known_code,
                        signaled_pids,
                        f"not known (SIGKILL pidfd_send_signal failed for {pid}: {type(exc).__name__}: {exc})",
                        unknown_entries,
                    )
                kill_fds[pid] = fd
            still_alive = await _await_pidfds(kill_fds, kill_grace_s)

        rescan = await asyncio.to_thread(
            census.by_binding, session_id, generation, proc=proc,
            boot_id_path=boot_id_path, **census_witness,
        )
        unknown_entries = _dedupe_unknown(unknown_entries + list(rescan["unknown_proc_entries"]))
        for member in rescan["processes"]:
            still_alive.add(int(member["pid"]))

        if still_alive:
            return _result(
                "close_stuck",
                stuck_code,
                sorted(still_alive),
                f"close_stuck ({len(still_alive)} pid(s) remaining)",
                unknown_entries,
            )
        if unknown_entries:
            return _result(
                "not_known",
                "proc_entries_unreadable",
                signaled_pids,
                "not known (unreadable same-user /proc entries)",
                unknown_entries,
            )
        return _result(
            "orphans_ended",
            None,
            signaled_pids,
            "orphans_ended (identity-carrying processes only)",
            [],
        )
    finally:
        for fd in open_fds.values():
            try:
                os.close(fd)
            except OSError:
                pass
