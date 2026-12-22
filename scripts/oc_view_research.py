"""Boom's recorded scope gate and one-attempt answerer/finder seat owner.

Resolves run scope once at entry from exactly three recorded facts (Room.resolve_boom_program,
a recorded session socket, or explicit --programless + --exclusions), re-reads live
Room.program(P).excluded_families before every stage start, routes every seat choice through
oc_seat_posture.choose_seat(..., program=P), isolates each stage attempt in its own attempt
folder, and observes seat completion strictly via Room.session(S) and I-9/I-8 facts.
"""
from __future__ import annotations

import asyncio
import copy
from dataclasses import dataclass
import inspect
import json
import re
import time
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any, Sequence

import oc_seat as seat
import oc_seat_posture as posture


STAGE_LADDERS = {
    "answerer": ("boom_answerers", "answerAgent"),
    "finder": ("helpers", "agent"),
}


class ResearchError(RuntimeError):
    """A readable stage failure, carrying known identities/artifacts for the run owner."""

    def __init__(self, message: str, *, code: str | None = None, **details):
        super().__init__(message)
        self.code = code
        self.details = details


class ScopeError(ResearchError):
    """Typed refusal from the three-fact Boom scope gate or live exclusion read."""


@dataclass(frozen=True)
class BoomScope:
    """Immutable run scope decided once at entry from three recorded facts."""

    program: str | None
    programless: bool
    exclusions: tuple[str, ...]
    source: str  # "program" | "session_socket" | "programless"


def _normalize_exclusions(value: Sequence[str] | str | None) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        items = [part.strip() for part in value.split(",") if part.strip()]
    else:
        items = [str(part).strip() for part in value if str(part).strip()]
    return tuple(dict.fromkeys(items))


def _room_error_code(answer: Any) -> str | None:
    if not isinstance(answer, dict):
        return None
    err = answer.get("error")
    if isinstance(err, dict):
        code = err.get("code")
        return str(code) if code else None
    return None


def _require_room_ok(answer: Any, verb: str) -> dict[str, Any]:
    if not isinstance(answer, dict) or answer.get("ok") is False or answer.get("error"):
        err = answer.get("error") if isinstance(answer, dict) else answer
        raise ResearchError(f"{verb} unreadable: {err}", code="room_unreadable")
    return answer


# @beacon[
#   id=oc-view-research@read_program_exclusions,
#   slice_labels=opc-boom,opc-program-core,
#   kind=ast,
#   comment=Read live Room.program(P).excluded_families before any stage start; refuses exclusions_not_recorded with the current room program-meta set --exclusions declaration when null, without guessing a family list.,
# ]
def read_program_exclusions(program: str, *, room: Any = None) -> tuple[str, ...]:
    """Read live excluded_families for one program from Room.program(P); fail closed when unrecorded."""
    from engine.room import Room

    owned = room is None
    active_room = Room.open() if owned else room
    try:
        ans = active_room.program(program, live=False)
        code = _room_error_code(ans)
        if code == "not_found":
            raise ScopeError(
                f"unknown_target_program: {program} is not recorded in Room.programs",
                code="unknown_target_program",
            )
        _require_room_ok(ans, f"Room.program({program})")
        data = ans.get("data") if isinstance(ans.get("data"), dict) else {}
        raw = data.get("excluded_families")
        if raw is None:
            raise ScopeError(
                f"exclusions_not_recorded: excluded_families is not recorded for {program}; "
                f"declare it with `oc.sh room program-meta set {program} --exclusions <families>`",
                code="exclusions_not_recorded",
            )
        return _normalize_exclusions(raw)
    finally:
        if owned:
            active_room.store.close()


# @beacon[
#   id=oc-view-research@resolve_boom_scope,
#   slice_labels=opc-boom,opc-program-core,
#   kind=ast,
#   comment=Resolve program or programless scope through the shared read-only identity owner and recorded running session or socket relations, retaining declared exclusions without registration or a private roster.,
# ]
def resolve_boom_scope(
    target: str | None,
    *,
    programless: bool = False,
    exclusions: Sequence[str] | str | None = None,
    room: Any = None,
) -> BoomScope:
    """Resolve Boom scope strictly from three recorded facts; never treat an unknown handle as programless."""
    from engine.room import Room
    from oc_view_run import _resolve_program

    owned = room is None
    active_room = Room.open() if owned else room
    try:
        clean_target = str(target or "").strip() or None
        if clean_target:
            # Fact 1: Room.resolve_boom_program(target) names a program P.
            resolved = _resolve_program(clean_target, room=active_room)
            if resolved is not None:
                prog = resolved["program"]
                if isinstance(prog, str) and prog.strip():
                    if programless:
                        raise ScopeError(
                            f"scope_conflict: {clean_target} resolves to program {prog}; omit --programless",
                            code="scope_conflict",
                        )
                    prog_exclusions = read_program_exclusions(prog.strip(), room=active_room)
                    return BoomScope(
                        program=prog.strip(),
                        programless=False,
                        exclusions=prog_exclusions,
                        source=resolved["source"],
                    )

            # Fact 2: target is the socket of a recorded session (or a recorded session id) whose program names P.
            found_program: str | None = None
            open_sock = active_room.running_sessions(socket=clean_target)
            o_code = _room_error_code(open_sock)
            if o_code is None:
                for item in open_sock.get("items") or ():
                    if isinstance(item, dict) and isinstance(item.get("program"), str) and item["program"].strip():
                        found_program = item["program"].strip()
                        break
            elif o_code not in ("not_found", "invalid_argument"):
                _require_room_ok(open_sock, f"Room.running_sessions(socket={clean_target})")

            if found_program is None:
                sess_ans = active_room.session(clean_target, live=False)
                s_code = _room_error_code(sess_ans)
                if s_code is None and isinstance(sess_ans.get("data"), dict):
                    prog = sess_ans["data"].get("program")
                    if isinstance(prog, str) and prog.strip():
                        found_program = prog.strip()
                elif s_code not in (None, "not_found", "invalid_argument"):
                    _require_room_ok(sess_ans, f"Room.session({clean_target})")

            if found_program is not None:
                if programless:
                    raise ScopeError(
                        f"scope_conflict: {clean_target} belongs to program {found_program}; omit --programless",
                        code="scope_conflict",
                    )
                prog_exclusions = read_program_exclusions(found_program, room=active_room)
                return BoomScope(
                    program=found_program,
                    programless=False,
                    exclusions=prog_exclusions,
                    source="session_socket",
                )

        # Fact 3: explicit --programless declaration when target is neither a program nor a recorded session.
        if programless:
            return BoomScope(
                program=None,
                programless=True,
                exclusions=_normalize_exclusions(exclusions),
                source="programless",
            )

        raise ScopeError(
            f"unknown_target_program: {clean_target!r} is neither a recorded program nor a recorded session socket "
            "(declare --programless to run without a program)",
            code="unknown_target_program",
        )
    finally:
        if owned:
            active_room.store.close()


def read_stage_exclusions(run: dict[str, Any], *, room: Any = None) -> tuple[str, ...]:
    """Re-read live exclusions before starting any Boom stage (tightening governs the next stage)."""
    if run.get("programless"):
        return _normalize_exclusions(run.get("exclusions"))
    program = run.get("programHandle")
    if not isinstance(program, str) or not program.strip():
        raise ScopeError(
            "unknown_target_program: run carries neither a recorded programHandle nor programless scope",
            code="unknown_target_program",
        )
    return read_program_exclusions(program.strip(), room=room)


# @beacon[
#   id=oc-view-research@choose_boom_seat,
#   slice_labels=opc-boom,opc-allocator,
#   kind=ast,
#   comment=Choose one Boom stage seat strictly through oc_seat_posture.choose_seat(..., program=P) after live exclusion verification; names the current room program-meta set --exclusions declaration on an unrecorded-policy refusal and never reads env overrides.,
# ]
def choose_boom_seat(
    role: str,
    *,
    program: str | None = None,
    agent: str | None = None,
    model: str | None = None,
    variant: str | None = None,
    refused: Sequence[Any] = (),
    room: Any = None,
    catalog: dict[str, Any] | None = None,
) -> posture.SeatChoice:
    """Route seat selection strictly through oc_seat_posture.choose_seat(..., program=P)."""
    ladder_role, _ = STAGE_LADDERS[role]
    if program is not None:
        read_program_exclusions(program, room=room)
    neon_allowed = role != "finder"
    explicit_agent = str(agent or "").strip() or None
    try:
        return posture.choose_seat(
            ladder_role,
            program,
            explicit_agent,
            model,
            variant,
            neon_allowed,
            refused=refused,
            room=room,
            catalog=catalog,
        )
    except posture.SeatChoiceError as error:
        if getattr(error, "code", None) == "not_recorded" and program:
            raise ScopeError(
                f"exclusions_not_recorded: {error}; declare it with `oc.sh room program-meta set {program} --exclusions <families>`",
                code="exclusions_not_recorded",
            ) from error
        raise ResearchError(str(error), code=getattr(error, "code", None)) from error


def _model_text(value) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.split("#", 1)[0]
    if isinstance(value, dict) and value.get("providerID") and value.get("id"):
        return f"{value['providerID']}/{value['id']}"
    return None


def investigator_of(launch: dict, session=None) -> dict:
    """Finder provenance separates the selected request from actual Room evidence."""
    session = session if isinstance(session, dict) else {}
    return {
        "agent": launch.get("agent"),
        "model": _model_text(session.get("model")),
        "effort": session.get("effort"),
        "requested": launch.get("requested") or launch.get("agent"),
        "requestedModel": launch.get("model"),
        "requestedEffort": launch.get("variant"),
    }


def _lf(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _write(path: Path, text: str) -> str:
    path.write_text(_lf(text), encoding="utf-8", newline="\n")
    return str(path)


async def _notify(progress, **updates):
    if progress is not None:
        value = progress(**updates)
        if inspect.isawaitable(value):
            await value


def _quiet_call(log_path, function, *args, **kwargs):
    with Path(log_path).open("a", encoding="utf-8", newline="\n") as stream:
        with redirect_stdout(stream), redirect_stderr(stream):
            return function(*args, **kwargs)


async def _capture_socket(wf, parent, name, content):
    """Capture one answerer or finder socket with ap_id auto."""
    reply = await wf.call(
        "anchor",
        "point.capture",
        {"parent_handle": parent, "name": name, "content": content, "ap_id": "auto"},
    )
    data = json.loads(reply) if isinstance(reply, str) else reply
    handle = (data.get("detail") or {}).get("ap_id") or data.get("ap_id")
    if data.get("success") is False or not re.fullmatch(r"\[ap:[A-Za-z0-9]+\]", str(handle or "")):
        raise ResearchError("Boom socket capture returned no acknowledged AP-ID.", capture=data)
    return handle


def attempt_key(run_id: str, stage: str, attempt: int) -> str:
    """Stable producer key boom:<run_id>:<stage>:<attempt> for U2-P5 first-input keyed insert."""
    return f"boom:{run_id}:{stage}:{attempt}"


def attempt_folder(scratch: str | Path, stage: str, attempt: int) -> Path:
    """Isolated per-attempt deliverable folder under the run's scratch root."""
    folder = Path(scratch) / "attempts" / f"{stage}-{attempt}"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def seat_process_state(session_row: dict[str, Any]) -> str:
    """I-9 process state for a recorded Room session row ('alive' | 'gone' | 'not known')."""
    from engine.state.process import read_process

    proc = session_row.get("process")
    if proc in ("alive", "gone", "not known"):
        return str(proc)
    return read_process(
        session_row.get("pid"),
        session_row.get("pid_start"),
        session_row.get("boot_id"),
    )


def _seat_terminal_end(session_row: dict[str, Any]) -> dict[str, Any] | None:
    """Project a stage seat's recorded outcome, purge, close and process facts."""
    stop_kind = session_row.get("stop_kind")
    if isinstance(stop_kind, str):
        stop_kind = stop_kind.strip()
        if stop_kind and stop_kind != "waiting":
            phase = "done" if stop_kind == "done" else "attention"
            return {"phase": phase, "category": stop_kind}
    if session_row.get("purge_state") == "purged":
        return {"phase": "gone", "category": "deleted"}
    if session_row.get("ended_by_act"):
        if session_row.get("explicit_closed") == 1:
            return {"phase": "stopped", "category": "closed"}
        if stop_kind == "waiting":
            return None
        return {"phase": "stopped", "category": "stopped"}
    engine = str(session_row.get("engine") or "").strip().lower()
    if engine in ("claude", "antigravity") and seat_process_state(session_row) == "gone":
        return {"phase": "gone", "category": "process_gone"}
    if engine == "opencode" and session_row.get("live_state") == "stopped":
        return {"phase": "stopped", "category": "stopped"}
    return None


def await_stage_seat(sid: str, *, room: Any = None) -> dict[str, Any]:
    """Wait for one recorded stage seat strictly via Room.session(S) + Room.open_state_watch (zero sleep/deadline)."""
    from engine.room import Room

    owned = room is None
    active_room = Room.open() if owned else room
    try:
        watch = active_room.open_state_watch() if hasattr(active_room, "open_state_watch") else None
        try:
            while True:
                ans = active_room.session(sid, live=False)
                if _room_error_code(ans) == "not_found":
                    raise ResearchError(f"stage seat missing from Room: {sid}", code="no_session_row")
                _require_room_ok(ans, f"Room.session({sid})")
                data = ans.get("data") if isinstance(ans.get("data"), dict) else {}
                end = _seat_terminal_end(data)
                if end is not None:
                    return end
                if watch is None:
                    raise ResearchError(
                        f"Room.open_state_watch unavailable while awaiting stage seat {sid}",
                        code="room_watch_unavailable",
                    )
                watch.wait()
        finally:
            if watch is not None:
                watch.close()
    finally:
        if owned:
            active_room.store.close()


# @beacon[
#   id=oc-view-research@run_stage_seat,
#   slice_labels=opc-boom,opc-seat-lifecycle,
#   kind=ast,
#   comment=Record one selected Boom stage attempt with its unmodified model/pool/ladder/rung facts before start, persist the actual returned session and inspect only that attempt's deliverable after real Room completion following Core outcome, purge, explicit-close and non-act disappearance facts while holding across stop_kind='waiting' (including Rule C idle eviction while waiting) and terminating non-waiting act stops as stopped; no second seat, nudge or native replay.,
# ]
async def run_stage_seat(
    run: dict[str, Any],
    role: str,
    *,
    prepare,
    start,
    check,
    wf,
    log: str,
    progress=None,
    room: Any = None,
):
    """Run one recorded selected attempt, preserving failures rather than selecting another seat."""

    run_id = str(run.get("runId") or "run")
    program = None if run.get("programless") else run.get("programHandle")
    rows = run.setdefault("seats", {}).setdefault(role, [])

    async def save(**extra) -> None:
        await _notify(progress, seats=copy.deepcopy({**run["seats"], role: rows}), **extra)

    row = rows[-1] if rows else None
    if row is None:
        run["exclusions"] = list(read_stage_exclusions(run, room=room))
        pick = await asyncio.to_thread(
            choose_boom_seat, role, program=program, agent=run.get(STAGE_LADDERS[role][1]), room=room,
        )
        a_key = attempt_key(run_id, role, 1)
        a_dir = attempt_folder(run["scratch"], role, 1)
        row = {
            **{name: getattr(pick, name, None) for name in (
                "agent", "model", "variant", "pool", "pool_read", "ladder", "rung",
            )},
            "attempt": 1, "attemptKey": a_key, "attemptDir": str(a_dir),
            "session": None, "socket": None, "startedAt": None, "end": None,
            "deliverable": None, "reasons": [],
        }
        await prepare(row, None)
        rows.append(row)
        run["exclusions"] = list(read_stage_exclusions(run, room=room))
        row["startedAt"] = time.time()
        await save(attemptKey=a_key, attemptDir=str(a_dir))
        try:
            row["session"] = await asyncio.to_thread(start, row)
        except (SystemExit, Exception) as error:
            row.update(
                failed=True, end={"phase": "attention", "category": getattr(error, "code", None) or "start_failed"},
                deliverableError=f"{type(error).__name__}: {error}",
            )
            row["reasons"].append(row["deliverableError"])
            await save()
            raise ResearchError(
                row["deliverableError"], code=getattr(error, "code", None) or "start_failed",
                seats=run["seats"],
            ) from error
        await save()
    elif row.get("failed") or not row.get("session"):
        error = row.get("deliverableError") or "launcher_exited_before_writeback"
        row.update(failed=True, deliverableError=error)
        await save()
        raise ResearchError(error, code="stage_failed", seats=run["seats"])

    if not row.get("end"):
        try:
            row["end"] = await asyncio.to_thread(await_stage_seat, row["session"], room=room)
        except (OSError, RuntimeError) as error:
            row.update(failed=True, deliverableError=f"{type(error).__name__}: {error}")
            await save()
            raise ResearchError(
                row["deliverableError"], code="stage_completion_unavailable", seats=run["seats"],
            ) from error
        await save()
    try:
        value = await check(row)
    except (OSError, ValueError, ResearchError) as error:
        row.update(usable=False, failed=True, deliverableError=f"{type(error).__name__}: {error}")
        await save()
        raise ResearchError(row["deliverableError"], code="stage_unusable", seats=run["seats"]) from error
    row.update(usable=True, deliverableError=None)
    await save()
    return row, value


# @beacon[
#   id=oc-view-research@start_one,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Dispatch one carried selected stage through actual prepared launch inputs and the existing native owner, with real provider catalog, explicit exclusions, point-of-use row/launcher and job intent; return the actual session without reselection or replay.,
# ]
def _start_one(
    launch,
    *,
    socket,
    title,
    log_path,
    launcher,
    default_row,
    attachment=None,
    target=None,
    exclusions=(),
    producer_key,
    attested_job_start=False,
    catalog=None,
):
    """Forward one selected choice, the real builder result and provider catalog unchanged."""
    from background_seat_policy import Classification, check_launch

    eff_catalog = seat.load_provider_catalog() if catalog is None else catalog
    engine = seat._route_once(launch["agent"], launch["model"])
    prepared = seat.prepare_launch_inputs(
        engine, mode="quick", agent=launch["agent"], model=launch["model"], variant=launch["variant"],
    )
    check_launch(backend=engine, own=Classification(row=default_row, launcher=launcher))
    body = f"Quick worker for socket {socket}"
    if attachment is not None:
        body += "\n" + attachment
    store, room, owned = seat._open_store_and_room()
    try:
        result = _quiet_call(
            log_path, seat.dispatch_two_tx, store=store, room=room, engine=engine, role="worker",
            program=None, parent=None, socket=socket, title=title, row=default_row, target=target, body=body,
            agent=prepared["agent"], model=prepared["model"], requested_model=prepared["requested_model"],
            variant=prepared["variant"], cwd=prepared["cwd"], system_prompt=prepared["system_prompt"],
            requested_ladder=launch["ladder"], requested_rung=launch["rung"],
            pool=launch["pool"], pool_read=launch["pool_read"],
            excluded_families=list(exclusions), catalog=eff_catalog, m1_key=producer_key,
            close_on_done=1, no_wait=True, attested_job_start=attested_job_start,
        )
    finally:
        seat._close_if_owned(store, owned)
    return result["session"]
