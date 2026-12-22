"""Adopting live and undrained generations strictly from engine.sqlite3, host.sqlite3 and I-9 OS reads (U3-P11).

Reads open or undrained Claude and Neon rows from ``engine.sqlite3``, judges each process strictly by
``engine.state.process.read_process``, and marks a generation's input stream writable ONLY when this
host's ``--operation-id`` row in ``host.sqlite3`` records ``old_host_drained = 1`` for this first
successor on a warm/account/warm-compact operation AND names ``(session_id, generation)`` in
``restart_drained_streams``. Every other adopted generation has ``input_stream_known = False``,
refuses every write with ``input_stream_not_known``, continues reading stdout from ``read_offset``,
and is never named in ``restart_drained_streams`` on any future clean exit. Zero sleep or backoff loops.
"""
from __future__ import annotations

from collections.abc import Mapping
import logging
from pathlib import Path
import sqlite3
import sys
from typing import Any

_SCRIPTS = str(Path(__file__).resolve().parents[1])
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import oc_backend
from engine.state.process import BOOT_ID_PATH, PROC, read_process
from . import channels

PROTOCOL = 1
logger = logging.getLogger(__name__)


def report(host: Any, session_id: str | None, outcome: str) -> None:
    """Record each adopted or uncertain generation once in host.warm."""
    if not session_id:
        return
    for ids in host.warm.values():
        if session_id in ids:
            ids.remove(session_id)
    host.warm[outcome].append(session_id)



# @beacon[
#   id=opc-adoption@adopt_all,
#   slice_labels=opc-claude-restart,opc-claude-host-sessions,
#   kind=ast,
#   comment=Host-start adoption loop: reads generation-bearing undrained Claude and Neon rows (including stopped undrained rows) from engine.sqlite3 and hands each to takeover; one row that raises is logged with its session id and reported uncertain, so a single bad row never stops a host start.,
# ]
def adopt_all(
    host: Any,
    *,
    proc: Path = PROC,
    boot_id_path: Path = BOOT_ID_PATH,
) -> dict[str, list[str]]:
    """Adopt generation-bearing undrained Claude and Neon rows, including stopped rows, without polling."""
    engine_store = getattr(host, "engine_store", None)
    if engine_store is None:
        return {k: list(v) for k, v in host.warm.items()}
    from .restart_record import adopted_drained_streams

    drain_valid, drained_streams = adopted_drained_streams(
        host.store,
        getattr(host, "start_operation", None),
        host_witness=getattr(host, "own_witness", None),
    )
    allowed_streams = drained_streams if drain_valid else frozenset()
    rows = engine_store.read(
        """SELECT * FROM sessions
           WHERE engine IN ('claude', 'antigravity')
             AND generation IS NOT NULL
             AND (drained_generation IS NULL OR drained_generation < generation)
           ORDER BY id ASC"""
    )
    for row in rows:
        record = dict(row)
        try:
            takeover(
                host,
                record,
                drained_streams=allowed_streams,
                proc=proc,
                boot_id_path=boot_id_path,
            )
        except Exception:
            # One row never stops the host: that row is reported uncertain, loudly, and adoption goes on.
            session_id = record.get("id")
            logger.exception("adoption: session %r could not be adopted; reported uncertain", session_id)
            report(host, session_id if isinstance(session_id, str) else None, "uncertain")
    return {k: list(v) for k, v in host.warm.items()}


# @beacon[
#   id=opc-adoption@takeover,
#   slice_labels=opc-basic,opc-claude-restart,opc-claude-host-sessions,
#   kind=ast,
#   comment=Judge one engine.sqlite3 session row at adoption strictly via I-9 read_process and host.sqlite3 restart_drained_streams: holds on not known, adopts alive or undrained gone generations without signaling or sleep loops, and restricts input writes strictly to named drained streams. A row that cannot be built (a non-canonical model, a missing file) is reported uncertain; adopt_all also isolates any unexpected per-row error, so one bad row never stops a host start.,
# ]
def takeover(
    host: Any,
    row: Mapping[str, Any],
    *,
    drained_streams: frozenset[tuple[str, int]] = frozenset(),
    proc: Path = PROC,
    boot_id_path: Path = BOOT_ID_PATH,
) -> bool:
    """Adopt one Claude or Neon sessions row from engine.sqlite3; return True when handled."""
    engine = row.get("engine")
    if engine not in ("claude", "antigravity"):
        return False
    session_id = row.get("id")
    generation = row.get("generation")
    if not isinstance(session_id, str) or not isinstance(generation, int) or isinstance(generation, bool):
        return False
    drained_gen = row.get("drained_generation")
    if drained_gen is not None and drained_gen >= generation:
        return False

    pid = row.get("pid")
    pid_start = row.get("pid_start")
    boot_id = row.get("boot_id")
    spool = row.get("spool")

    if pid is None or pid_start is None or boot_id is None:
        if spool is None:
            return False
        report(host, session_id, "uncertain")
        return True

    state = read_process(pid, pid_start, boot_id, proc=proc, boot_id_path=boot_id_path)
    if state == "not known":
        # U3-P11: not known holds — never adopted for input and never ended.
        report(host, session_id, "uncertain")
        return True

    alive = state == "alive"
    input_known = bool(alive and (session_id, generation) in drained_streams)
    try:
        build(
            host,
            row,
            alive=alive,
            input_stream_known=input_known,
            proc=proc,
            boot_id_path=boot_id_path,
        )
    except (channels.ProcessNotKnownError, channels.ShortFile, OSError, ValueError, oc_backend.SeatError) as error:
        logger.warning("adoption: session %s reported uncertain: %s", session_id, error)
        report(host, session_id, "uncertain")
        return True
    return True


# @beacon[
#   id=opc@build,
#   slice_labels=opc-claude-host-sessions,opc-claude-restart,
#   kind=ast,
#   comment=Attach channels at engine.sqlite3 read_offset and build a resident Claude NativeSession with a bare native applied-model witness or Neon Native with exact input_stream_known from restart_drained_streams, zero host.sqlite3 session copies, no sleep/backoff loops, and report live writable streams under warm.adopted and live deaf streams under warm.input_not_known.,
# ]
def build(
    host: Any,
    row: Mapping[str, Any],
    *,
    alive: bool,
    input_stream_known: bool,
    proc: Path = PROC,
    boot_id_path: Path = BOOT_ID_PATH,
) -> Any:
    """Build one adopted owner from engine.sqlite3, normalizing Claude's confirmed model for native comparison."""
    session_id = str(row["id"])
    engine = str(row["engine"])
    generation = int(row["generation"])
    spool = row.get("spool")
    run_dir = row.get("run_dir")
    if isinstance(spool, str) and spool:
        gen_dir = Path(spool).parent
        spool_path = spool
    elif isinstance(run_dir, str) and run_dir:
        gen_dir = Path(run_dir)
        spool_path = str(gen_dir / "stdout.bin")
    else:
        raise ValueError(f"session {session_id} has neither spool nor run_dir")

    proof = {
        "pid": int(row["pid"]),
        "pid_start": int(row["pid_start"]),
        "boot_id": str(row["boot_id"]),
    }
    read_offset = int(row.get("read_offset") or 0)
    process = channels.attach(
        int(row["pid"]) if alive else None,
        run_dir=gen_dir,
        proof=proof,
        stdout_offset=read_offset,
        stderr_offset=0,
        proc=proc,
        boot_id_path=boot_id_path,
    )
    is_alive = process.returncode is None
    stream_known = bool(is_alive and input_stream_known)

    if engine == "claude":
        from .host import NativeSession

        sid = session_id[3:] if session_id.startswith("cc-") else session_id
        session = NativeSession(
            host,
            sid=sid,
            execution_id=session_id,
            generation=generation,
            process=process,
            spool_path=spool_path,
            run_dir=str(gen_dir),
            input_stream_known=stream_known,
            adopted=True,
            applied_model=oc_backend.native_model_arg("claude", row["model"]) if row.get("model") is not None else None,
            boot_id=str(row["boot_id"]),
            proc=proc,
            boot_id_path=boot_id_path,
        )
        session.ready = stream_known
        host.sessions[sid] = session
    else:
        from .antigravity import Native

        sid = session_id[4:] if session_id.startswith("agy-") else session_id
        session = Native(
            host.antigravity,
            sid=sid,
            execution_id=session_id,
            generation=generation,
            process=process,
            spool_path=spool_path,
            run_dir=str(gen_dir),
            run_scope=row.get("run_scope"),
            engine_session_id=row.get("engine_session_id"),
            boot_id=str(row["boot_id"]),
            requested_model=row.get("requested_model"),
            input_stream_known=stream_known,
            adopted=True,
            proc=proc,
            boot_id_path=boot_id_path,
        )
        if stream_known:
            session.setup_complete = True
            session.ready.set()
        host.antigravity.sessions[sid] = session

    host.adopted_starts.append(session)
    if is_alive and stream_known:
        report(host, session_id, "adopted")
    elif is_alive:
        report(host, session_id, "input_not_known")
    else:
        report(host, session_id, "ended")
    return session


# @beacon[
#   id=opc-adoption@start,
#   slice_labels=opc-basic,opc-claude-restart,opc-claude-host-sessions,opc-neon-host,
#   kind=ast,
#   comment=Start I/O tasks for all adopted Claude and Neon sessions built from engine.sqlite3 with zero sleep loops, zero receipt replay, and zero fabricated EOF, then read Room.running_sessions(engine='claude'|'antigravity', live=False) to delegate missed superseded stdout retirement (including fully drained running rows omitted by adopt_all) off-loop via host.run_db to Host.truncate_superseded_stdout.,
# ]
async def start(host: Any) -> None:
    """Start ordinary I/O for every session queued by adoption.build, then reconcile missed running stdout retirement."""
    starting, host.adopted_starts = host.adopted_starts, []
    for session in starting:
        if hasattr(session, "start_io"):
            await session.start_io()
        else:
            session.start()
    engine_store = getattr(host, "engine_store", None)
    truncate = getattr(host, "truncate_superseded_stdout", None)
    if engine_store is None or not callable(truncate):
        return
    from engine.room import Room

    room = Room.over(engine_store)
    for engine_name in ("claude", "antigravity"):
        try:
            ans = room.running_sessions(engine=engine_name, live=False)
        except Exception as error:
            logger.warning(
                "adoption.start: Room.running_sessions(engine=%r) failed during stdout retirement catch-up: %s: %s",
                engine_name,
                type(error).__name__,
                error,
            )
            continue
        if not isinstance(ans, Mapping) or ans.get("ok") is not True:
            logger.warning(
                "adoption.start: Room.running_sessions(engine=%r) returned non-ok during stdout retirement catch-up: %r",
                engine_name,
                ans,
            )
            continue
        for item in ans.get("items") or ():
            if not isinstance(item, Mapping):
                continue
            exec_id = item.get("id")
            if isinstance(exec_id, str) and exec_id:
                await host.run_db(lambda eid=exec_id: truncate(eid))
