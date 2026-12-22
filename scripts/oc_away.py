"""Hold Manager Mail product adapters; shared Mail and Room remain the state owners."""
from __future__ import annotations

import argparse
import asyncio
from collections.abc import Callable, Mapping
import hashlib
import html
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any
import uuid

from engine.msg.away import ManagerAway
from engine.msg.store import Mail, _ReadOnlyTxView, _default_launch_unit, _launch_failure_detail
from engine.room import Room
from engine.state import StateRefused, sessions
from engine.store import Store, StaleBuildError

ACTOR = "job:oc-catch-up"
UNIT = "oc-catch-up.service"
_WRITER_KEY = re.compile(
    r"hold-manager-writer:(?P<operation>[0-9a-fA-F-]{36}):(?P<revision>[1-9][0-9]*):"
    r"(?P<chunk>0|[1-9][0-9]*):(?:(?P<m1>m1)|continue:(?P<covered_seq>0|[1-9][0-9]*))"
)


# @beacon[
#   id=oc-away@parse_writer_key,
#   slice_labels=opc-away,opc-mail,
#   kind=ast,
#   comment=The one product writer-key parser: exact UUID operation, control revision, chunk and m1 or stored continuation coverage. No reserved catch-up key, unscoped key or guessed current coverage is accepted.,
# ]
def parse_writer_key(key: str) -> dict[str, Any] | None:
    match = _WRITER_KEY.fullmatch(key) if isinstance(key, str) else None
    if match is None:
        return None
    fields = match.groupdict()
    try:
        uuid.UUID(fields["operation"])
    except ValueError:
        return None
    return {
        "operation": fields["operation"], "revision": int(fields["revision"]),
        "chunk": int(fields["chunk"]), "phase": "m1" if fields["m1"] else "continue",
        "covered_seq": None if fields["m1"] else int(fields["covered_seq"]),
    }


def _data(answer: Mapping[str, Any]) -> Any:
    if not answer["ok"]:
        raise StateRefused(str(answer["code"]), str(answer["message"]))
    return answer["data"]


def _unit_read() -> dict[str, Any]:
    import oc_engine
    return oc_engine.unit_state(UNIT, user=False)


def _writer_inputs(room: Room, operation: str | None, *, diagnostics: bool = True) -> dict[str, Any]:
    if operation is None:
        return {"ok": True, "data": []}
    groups: dict[tuple[int, int], dict[str, Any]] = {}
    cursor = None
    while True:
        page = room.messages(sender=ACTOR, limit=200, cursor=cursor)
        if not page["ok"]:
            return page
        for row in page["items"]:
            key = parse_writer_key(row["key"])
            if key is None or key["operation"] != operation:
                continue
            group = groups.setdefault((key["revision"], key["chunk"]), {
                "operation": operation, "revision": key["revision"], "chunk": key["chunk"],
                "m1": None, "current_input": None,
            })
            if key["phase"] == "m1":
                group["m1"] = row
            if group["current_input"] is None or row["id"] > group["current_input"]["id"]:
                group["current_input"] = row
        cursor = page.get("next_cursor")
        if cursor is None:
            break
    items = []
    for _, group in sorted(groups.items()):
        if not diagnostics:
            items.append(group)
            continue
        row = group["current_input"]
        initial = group["m1"]
        writer = initial["to"] if initial is not None else row["to"]
        group["mail"] = room.message(row["id"])
        group["session"] = room.session(writer, live=True)
        group["input_turn"] = None
        if group["session"]["ok"] and group["mail"]["ok"] and group["mail"]["data"]["state"] == "passed":
            engine = group["session"]["data"]["engine"]
            if engine == "opencode":
                group["input_turn"] = room.opencode_input_turn(row["id"])
            elif engine == "antigravity":
                group["input_turn"] = room.neon_input_turn(row["id"])
        items.append(group)
    return {"ok": True, "data": items}


# @beacon[
#   id=oc-away@status,
#   slice_labels=opc-away,opc-room-api,
#   kind=ast,
#   comment=App and CLI share Room's unchanged away facts plus separately labelled systemd, report and writer-input diagnostics. Page only the declared job sender and parse one revision-scoped grammar; public per-input readers run after snapshots close. Diagnostic failures never invent a mode or an absent writer.,
# ]
def status(room: Room, *, unit_reader: Callable[[], dict[str, Any]] | None = None) -> dict[str, Any]:
    base = room.manager_away()
    if not base["ok"]:
        return base
    current = base["data"]
    unit = (unit_reader or _unit_read)()
    writers = _writer_inputs(room, current["operation"])
    report = room.message(current["report"]["id"]) if current["report"] is not None else None
    return {**base, "data": {**current, "unit": unit, "writers": writers, "report_message": report}}


# @beacon[
#   id=oc-away@retry,
#   slice_labels=opc-away,opc-mail,
#   kind=ast,
#   comment=App and primary CLI delegate genuine expected-revision Retry and the explicit actual request door to ManagerAway.retry_catch_up, never a private retry or door owner. Preserve its accepted control separately from the later status reading, so a diagnostic failure cannot disguise a committed revision.,
# ]
def retry(
    store: Store, *, operation: str, expected_revision: int | None = None,
    caller: str | None = None, env: Mapping[str, Any] | None = None,
    attested_actor: bool = False,
    door: str | None = None,
) -> dict[str, Any]:
    room = Room.over(store)
    current = _data(room.manager_away())
    revision = current["revision"] if expected_revision is None else expected_revision
    control = ManagerAway(store).retry_catch_up(
        operation, revision, caller=caller, env=env, attested_actor=attested_actor, door=door,
    )
    return {"ok": True, "control": control, "status": status(room)}


# @beacon[
#   id=oc-away@reconcile_catch_up,
#   slice_labels=opc-away,opc-engine,
#   kind=ast,
#   comment=Keeper's bounded reconciliation: current control, exact keyed report, actual loaded unit and only on stable failure the exact revision-scoped chunk-0 M1. Inactive starts; failed starts only on exact not_found. Present keys in every Mail state and active/auto-restart suppress starts. No history scan, clock, counter or native turn read.,
# ]
def reconcile_catch_up(
    store: Store, *, room: Room | None = None,
    unit_reader: Callable[[], dict[str, Any]] | None = None,
    launch_unit: Callable[[list[str]], Any] | None = None,
) -> dict[str, Any]:
    room = Room.over(store) if room is None else room
    with store.read_snapshot() as snap:
        current = ManagerAway.current(_ReadOnlyTxView(snap))
    if current is None or current["mode"] != "catching_up":
        return {"ok": True, "action": "none"}
    operation, revision = current["operation"], current["revision"]
    report = room.message_by_key(f"catch-up:{operation}")
    if report["ok"]:
        return {"ok": True, "action": "mail", "report": report}
    if report.get("code") != "not_found":
        return {"ok": False, "action": "unavailable", "report": report}
    unit = (unit_reader or _unit_read)()
    result = {"ok": bool(unit.get("ok")), "action": "none", "unit": unit,
              "operation": operation, "revision": revision}
    if not unit.get("ok") or unit.get("load_state") != "loaded":
        return {**result, "ok": False, "action": "unavailable"}
    active, sub = unit.get("active_state"), unit.get("sub_state")
    if sub == "auto-restart" or active not in ("inactive", "failed"):
        return result
    if active == "failed":
        attempt = room.message_by_key(f"hold-manager-writer:{operation}:{revision}:0:m1")
        result["attempt"] = attempt
        if attempt["ok"]:
            return result
        if attempt.get("code") != "not_found":
            return {**result, "ok": False, "action": "unavailable"}
    command = ["sudo", "-n", "systemctl", "start", "--no-block", UNIT]
    try:
        launched = (launch_unit or _default_launch_unit)(command)
        error = _launch_failure_detail(launched)
    except (OSError, RuntimeError) as exc:
        error = str(exc)
    return {**result, "ok": error is None, "action": "start" if error is None else "start failed",
            "command": command, "error": error}


def _admit_status(store: Store, env: Mapping[str, Any] | None) -> None:
    with store.read_snapshot() as snap:
        tx = _ReadOnlyTxView(snap)
        row = sessions.check_caller(tx, None, env)
        if any(sessions.holds(tx, row["id"], seat) for seat in ("role:primary", "role:inbox")):
            return
        if sessions.active_desk_run(tx, row) is None:
            raise StateRefused("no_authority", "away status requires the primary, the inbox or an active Desk run")


STABLE_FIELDS = (
    "id", "key", "kind", "sender", "to", "body", "created_at", "delivery", "wake", "record",
    "reply_to", "supersedes", "carry_of", "ref", "door", "original_text", "reply_segments_json", "author_kind",
)
CHUNK_BYTES = 96 * 1024
REPO = Path(__file__).resolve().parent.parent


def canonical(value: Any) -> bytes:
    return (json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def _hash(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


# @beacon[
#   id=oc-away@build_packet,
#   slice_labels=opc-away,opc-mail,
#   kind=ast,
#   comment=Read the immutable descriptor and every original member through public Room in one Store snapshot. Canonical bytes retain all stable fields and exact descriptor order; mutable outcomes stay in the separate manifest. No private SQL or inferred population.,
# ]
def build_packet(room: Room, operation: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    with room.store.read_snapshot() as snap:
        batch = _data(room.manager_away_batch(operation, tx=_ReadOnlyTxView(snap)))
        descriptor = batch["descriptor"]
        rows = [_data(room.message(mid, tx=snap)) for mid in descriptor["members"]]
        if [row["id"] for row in rows] != descriptor["members"]:
            raise ValueError("Room member rows do not match the complete descriptor order")
    packet = {"v": 1, "operation": operation, "through": descriptor["through"],
              "members": [{field: row[field] for field in STABLE_FIELDS} for row in rows]}
    manifest = [
        {"id": row["id"], "state": row["state"], "passed_to": row["passed_to"],
         "disposition": member["disposition"]}
        for row, member in zip(rows, batch["members"], strict=True)
    ]
    return packet, manifest


# @beacon[
#   id=oc-away@partition_packet,
#   slice_labels=opc-away,
#   kind=ast,
#   comment=Deterministic descriptor-order whole-message chunks bounded by canonical UTF-8 bytes. A single oversized message remains whole in its own chunk; never truncate or split it.,
# ]
def partition_packet(packet: dict[str, Any], *, max_bytes: int = CHUNK_BYTES) -> list[dict[str, Any]]:
    chunks = []
    members: list[dict[str, Any]] = []
    frame = {key: value for key, value in packet.items() if key != "members"}
    for member in packet["members"]:
        candidate = {**frame, "members": [*members, member]}
        if members and len(canonical(candidate)) > max_bytes:
            chunks.append({**frame, "members": members})
            members = []
        members.append(member)
    if members:
        chunks.append({**frame, "members": members})
    return chunks


def _command_input(args: list[str]) -> dict[str, Any]:
    done = subprocess.run(["bash", str(REPO / "scripts/oc.sh"), *args], capture_output=True, text=True)
    return {"ok": done.returncode == 0, "command": args, "code": done.returncode,
            "text": done.stdout, "error": done.stderr or None}


def _live_packet(room: Room, env: Mapping[str, Any] | None) -> dict[str, Any]:
    import oc_managers
    result: dict[str, Any] = {}
    for name, args in (("programs", ["view", "--no-modal"]), ("desk_cards", ["desk", "cards", "--open", "--json"])):
        try:
            result[name] = _command_input(args)
        except OSError as exc:
            result[name] = {"ok": False, "error": str(exc)}
    try:
        view = oc_managers.collect_view(room=room, env=env)
        result["manager_waits"] = {"source": "oc_managers.collect_view", "dan_waits": view["dan_waits"]}
        result["open_asks"] = {"ok": False, "reason": "collect_view does not project open asks"}
    except Exception as exc:
        result["manager_waits"] = {"ok": False, "error": str(exc)}
    result["reading_pages"] = {
        "program_phrases": "not_recorded",
        "doorbells": "not_recorded",
    }
    return result


def _bypass_manifest(room: Room, current: dict[str, Any]) -> list[dict[str, Any]]:
    addresses = ["role:primary"]
    holder = _data(room.seat("role:primary"))
    if holder["holder"] is not None:
        addresses.append(holder["holder"])
    items: dict[int, dict[str, Any]] = {}
    for address in addresses:
        for state in ("waiting", "passing", "passed", "not known", "returned"):
            cursor = None
            while True:
                page = room.messages(to=address, state=state, limit=200, cursor=cursor)
                if not page["ok"]:
                    raise StateRefused(str(page["code"]), str(page["message"]))
                for row in page["items"]:
                    if not current["away_since"] <= row["created_at"] <= current["control_created_at"]:
                        continue
                    root = row
                    while root["carry_of"] is not None:
                        root = _data(room.message(root["carry_of"]))
                    if root["key"].startswith(("emergency:", "catch-up:")):
                        items[row["id"]] = {"id": row["id"], "root": root["id"],
                                           "key": row["key"], "state": row["state"]}
                cursor = page["next_cursor"]
                if cursor is None:
                    break
    return [items[mid] for mid in sorted(items)]


def _write_transport(path: Path, raw: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp-{uuid.uuid4().hex}")
    try:
        tmp.write_bytes(raw)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


# @beacon[
#   id=oc-away@launch_writer,
#   slice_labels=opc-away,opc-manager,
#   kind=ast,
#   comment=Choose declared quick-neon-xhigh then quick-sol61-xhigh through the existing chooser and live background/start gates. Launch one programless catch-up role through prepare_launch_inputs and dispatch_two_tx, with a revision-scoped M1, actual job attestation and no primary completion ring.,
# ]
def launch_writer(store: Store, room: Room, *, key: str, body: str, env: Mapping[str, Any] | None) -> None:
    import background_seat_policy
    import oc_backend
    import oc_seat
    import oc_seat_posture
    own = background_seat_policy.Classification(row="MGR_TOOL.catch_up", launcher="oc_away.run")
    allowed = background_seat_policy.neon_allowed(own=own)
    failures = []
    for agent in ("quick-neon-xhigh", "quick-sol61-xhigh"):
        try:
            model = oc_seat_posture.model_of_agent(agent)
            choice = oc_seat_posture.choose_seat(
                role="catch-up", program=None, agent=agent, model=model, variant=None,
                neon_allowed=allowed, exclusions=[], room=room,
            )
            engine = oc_seat._route_once(choice.agent, choice.model)
            background_seat_policy.check_launch(backend=engine, own=own)
            inputs = oc_seat.prepare_launch_inputs(engine, mode="quick", agent=choice.agent,
                                                   model=choice.model, variant=choice.variant)
        except (oc_seat_posture.SeatChoiceError, background_seat_policy.BackgroundSeatError,
                oc_backend.SeatError) as exc:
            failures.append(str(exc))
            continue
        oc_seat.dispatch_two_tx(
            store=store, room=room, engine=engine, role="catch-up", program=None, socket=None,
            body=body, m1_key=key, row="MGR_TOOL.catch_up", close_on_done=1,
            check_in_s=3600, attested_job_start=True, env=env, no_wait=True,
            excluded_families=[], requested_ladder=choice.ladder, requested_rung=choice.rung,
            title="Manager Mail catch-up writer", **inputs,
        )
        return
    raise StateRefused("no_authority", "; ".join(failures))


class _ProductionExit(Exception):
    def __init__(self, code: int, reason: str, **facts: Any):
        self.result = {"ok": code == 0, "code": code, "reason": reason, **facts}


def _production_current(room: Room, operation: str) -> dict[str, Any]:
    current = _data(room.manager_away())
    if current["operation"] != operation or current["mode"] != "catching_up":
        raise _ProductionExit(0, "current control no longer requires this operation")
    if current["report"] is not None:
        raise _ProductionExit(0, "report exists; Mail owns delivery", report=current["report"])
    return current


# @beacon[
#   id=oc-away@wait_for_digest,
#   slice_labels=opc-away,opc-mail,
#   kind=ast,
#   comment=Arm Room watch before reading each writer input, close caller snapshots before public per-input reads, and accept only atomic digest plus covering done proof. Reply and drain endings both drive M1's one ordinary continuation or continuation-exhausted PARTIAL; unknown preserves exact reason. Lifecycle/Mail alone owns wake; no private native, resume or drain algorithm.,
# ]
def wait_for_digest(
    store: Store, room: Room, *, operation: str, revision: int, chunk: int,
    m1: dict[str, Any], digest_path: Path, body: str, env: Mapping[str, Any] | None,
) -> bytes:
    with room.open_state_watch() as watch:
        while True:
            watch.drain()
            _production_current(room, operation)
            groups = _data(_writer_inputs(room, operation, diagnostics=False))
            group = next(g for g in groups if g["revision"] == revision and g["chunk"] == chunk)
            current = _data(room.message(group["current_input"]["id"]))
            initial = _data(room.message(m1["id"]))
            session = _data(room.session(m1["to"], live=True))
            if session["purge_state"] == "purged" or current["state"] == "returned":
                raise _ProductionExit(2, "writer input cannot complete", input=current, session=session)
            if current["state"] == "not known":
                raise _ProductionExit(1, "writer input is not known", input=current)
            required = (initial, current)
            covered = (
                session["stop_kind"] == "done"
                and all(row["state"] == "passed" and row["passed_to"] == session["id"]
                        and row["passed_seq"] is not None and session["covered_seq"] >= row["passed_seq"]
                        for row in required)
            )
            if covered and digest_path.is_file():
                digest = digest_path.read_bytes()
                if digest.strip():
                    digest.decode("utf-8")
                    return digest
            if current["state"] in ("waiting", "passing"):
                watch.wait()
                continue
            if session["engine"] == "opencode":
                turn = _data(room.opencode_input_turn(current["id"]))
            elif session["engine"] == "antigravity":
                turn = _data(room.neon_input_turn(current["id"]))
            else:
                raise _ProductionExit(1, "writer engine has no declared per-input reader", session=session)
            if turn["state"] in ("turn_open", "in_inbox"):
                watch.wait()
                continue
            if turn["state"] == "not_known":
                raise _ProductionExit(1, turn["reason"], input=current, input_turn=turn)
            if turn["state"] != "turn_ended":
                raise _ProductionExit(1, "unexpected public input-turn state", input_turn=turn)
            print(json.dumps({"writer_input": current["id"], "input_turn": turn}, ensure_ascii=False),
                  file=sys.stderr, flush=True)
            if parse_writer_key(current["key"])["phase"] == "continue":
                raise _ProductionExit(2, "continuation ended without a verified digest and covering done stop",
                                      input=current, input_turn=turn)
            continuation = f"hold-manager-writer:{operation}:{revision}:{chunk}:continue:{session['covered_seq']}"
            Mail(store).send(
                kind="steer", to=m1["to"], key=continuation, body=body, wake="now",
                attested_actor=True, act="mail", env=env,
            )


def _report_parent(room: Room) -> str:
    seat = room.seat("role:primary")
    if not seat.get("ok"):
        raise _ProductionExit(
            2,
            "report_parent_unavailable",
            detail=f"Room.seat('role:primary') failed: {seat.get('code')}: {seat.get('message')}",
        )
    seat_data = seat.get("data")
    holder = seat_data.get("holder") if isinstance(seat_data, Mapping) else None
    if (
        not isinstance(seat_data, Mapping)
        or seat_data.get("status") != "held"
        or not isinstance(holder, str)
        or not holder.strip()
    ):
        status_name = seat_data.get("status") if isinstance(seat_data, Mapping) else None
        raise _ProductionExit(
            2,
            "report_parent_unavailable",
            detail=f"role:primary has no holder (status={status_name!r})",
        )
    session = room.session(holder, live=False)
    if not session.get("ok"):
        raise _ProductionExit(
            2,
            "report_parent_unavailable",
            detail=f"Room.session({holder!r}, live=False) failed: {session.get('code')}: {session.get('message')}",
        )
    session_data = session.get("data")
    socket = session_data.get("socket") if isinstance(session_data, Mapping) else None
    parent = socket.strip() if isinstance(socket, str) else ""
    if not parent:
        raise _ProductionExit(
            2,
            "report_parent_unavailable",
            detail=f"primary holder {holder} has no usable declared socket ({socket!r})",
        )
    return parent


def _capture_report(text: str, operation: str, parent_handle: str) -> str:
    import oc_common
    async def capture():
        async with oc_common.WorkflowyHTTP() as wf:
            try:
                reply = await wf.call("anchor", "point.capture", {
                    "parent_handle": parent_handle, "ap_id": "auto",
                    "name": f"Manager Mail catch-up · {operation}", "content": text,
                })
                handle = oc_common.captured_ap(reply)
            except oc_common.WorkflowyToolError as exc:
                if exc.code and exc.error:
                    raise _ProductionExit(
                        2, "report_capture_not_acknowledged", refusal=exc.error,
                    ) from exc
                raise
            readback = await wf.call("node", "read", {"node_handle": handle, "as_raw_node": False})
            node = json.loads(readback) if isinstance(readback, str) else readback
            actual = html.unescape(node["note"])
            if actual != text or _hash(actual.encode("utf-8")) != _hash(text.encode("utf-8")):
                raise ValueError("report readback does not match the complete authored text and hash")
            return handle
    return asyncio.run(capture())


# @beacon[
#   id=oc-away@run,
#   slice_labels=opc-away,opc-mail,
#   kind=ast,
#   comment=Attested on-demand producer rebuilds canonical Room packets with reading_pages marked not_recorded (zero Workflowy reading-page calls), launches or recovers revision-scoped light writers, resolves the current role:primary holder's declared Room socket after the pre-capture stable rebuild, verifies complete report readback under that socket, rebuilds the stable packet again, then calls ManagerAway.insert_report only. Exit 1 is systemd-owned transient retry; missing/unusable report parent (report_parent_unavailable), structured capture errors (report_capture_not_acknowledged, incl. frozen_target/upstream_outcome_unknown) and other post-M1 terminal PARTIALs exit 2 for explicit Retry; only report existence or no longer required production exits 0.,
# ]
def run(
    store: Store, *, env: Mapping[str, Any] | None = None,
    scratch_root: Path = Path("/tmp/opencode/oc-catch-up"),
    start_writer: Callable[..., None] | None = None,
    live_input: Callable[[Room, Mapping[str, Any] | None], dict[str, Any]] | None = None,
    capture_report: Callable[[str, str, str], str] | None = None,
) -> dict[str, Any]:
    room = Room.over(store)
    try:
        from engine import identity
        kind, unit = identity.attested_unit(environ=env)
        if f"{kind}:{unit}" != ACTOR:
            raise StateRefused("no_authority", "catch-up production requires job:oc-catch-up")
        current = _data(room.manager_away())
        if current["mode"] != "catching_up" or current["report"] is not None:
            return {"ok": True, "code": 0, "reason": "no report production required", "status": current}
        operation, revision = current["operation"], current["revision"]
        packet, _ = build_packet(room, operation)
        raw_packet = canonical(packet)
        chunks = partition_packet(packet)
        root = scratch_root / operation
        folder = root / str(revision)
        _write_transport(folder / "packet.json", raw_packet)
        live = (live_input or _live_packet)(room, env)
        bypass = _bypass_manifest(room, current)
        _write_transport(folder / "live.json", canonical({"live": live, "bypass": bypass}))
        digests = []
        for number, part in enumerate(chunks):
            _production_current(room, operation)
            chunk_dir = folder / str(number)
            chunk_raw = canonical(part)
            _write_transport(chunk_dir / "packet.json", chunk_raw)
            digest_path = chunk_dir / "digest.md"
            body = (
                (REPO / "agents/prompts/catch_up.md").read_text(encoding="utf-8")
                + f"\n\nOperation: {operation}\nRevision: {revision}\nChunk: {number} of {len(chunks)}\n"
                + "Members: " + ", ".join(f"M-{row['id']}" for row in part["members"])
                + f"\nPacket: {chunk_dir / 'packet.json'}\nLive input: {folder / 'live.json'}\n"
                + f"Packet SHA-256: {_hash(chunk_raw)}\nPublish digest atomically to: {digest_path}\n"
            )
            key = f"hold-manager-writer:{operation}:{revision}:{number}:m1"
            found = room.message_by_key(key)
            if not found["ok"]:
                if found.get("code") != "not_found":
                    _data(found)
                (start_writer or launch_writer)(store, room, key=key, body=body, env=env)
                found = room.message_by_key(key)
            m1 = _data(found)
            digest = wait_for_digest(
                store, room, operation=operation, revision=revision, chunk=number,
                m1=m1, digest_path=digest_path, body=body, env=env,
            )
            digests.append({"chunk": number, "packet_hash": _hash(chunk_raw), "digest_hash": _hash(digest),
                            "digest": digest.decode("utf-8")})
        rebuilt, manifest = build_packet(room, operation)
        if canonical(rebuilt) != raw_packet:
            raise _ProductionExit(1, "stable packet changed before report capture")
        report_text = (
            "# Manager Mail catch-up\n\n"
            + "\n\n".join(item["digest"] for item in digests)
            + "\n\n## Complete manifest and chunk hashes\n\n```json\n"
            + canonical({"manifest": manifest, "chunks": [
                {k: v for k, v in item.items() if k != "digest"} for item in digests
            ]}).decode("utf-8")
            + "```\n\n## Immutable verbatim packet\n\n"
            + f"SHA-256: {_hash(raw_packet)}\n\n```json\n" + raw_packet.decode("utf-8")
            + "```\n\n## Live inputs and bypass outcomes\n\n```json\n"
            + canonical({"live": live, "bypass": bypass}).decode("utf-8") + "```\n"
        )
        parent_handle = _report_parent(room)
        handle = (capture_report or _capture_report)(report_text, operation, parent_handle)
        final_packet, _ = build_packet(room, operation)
        if canonical(final_packet) != raw_packet:
            raise _ProductionExit(1, "stable packet changed before report insertion", report=handle)
        ids = ", ".join(f"M-{row['id']}" for row in packet["members"])
        body = (
            "\n\n".join(item["digest"] for item in digests) + "\n\n"
            +
            f"One organized lossless catch-up for {len(packet['members'])} held messages: {ids}.\n"
            f"Report: {handle}\nPacket SHA-256: {_hash(raw_packet)}\n"
            "Read the report digest and immutable verbatim packet. Answer asks by their original M-id. "
            "Covering this report covers the batch; the primary Manager retains final judgment."
        )
        row, created = ManagerAway(store).insert_report(operation, handle, body, attested_actor=True, env=env)
        # Only this revision's transport belongs to this invocation; a later retry may still use another.
        shutil.rmtree(folder)
        return {"ok": True, "code": 0, "report": row, "created": created, "packet_hash": _hash(raw_packet)}
    except _ProductionExit as exc:
        return exc.result
    except StaleBuildError:
        raise
    except Exception as exc:
        return {"ok": False, "code": 1, "reason": str(exc), "error_type": type(exc).__name__}


def _canonical_operation(value: str) -> str:
    """Canonicalize admitted UUID text to lowercase hyphenated 36-character form."""
    try:
        return str(uuid.UUID(value))
    except (ValueError, TypeError, AttributeError):
        raise StateRefused("invalid_argument", "operation must be UUID text") from None


# @beacon[
#   id=oc-away@main,
#   slice_labels=opc-away,opc-mail,
#   kind=ast,
#   comment=CLI entry point for oc.sh away (status, hold, release, retry, run). Canonicalizes hold --operation to lowercase hyphenated 36-char UUID text before ManagerAway.set_hold (refusing invalid_argument without writing); leaves the sole writer-key grammar and shared ManagerAway owner unchanged.,
# ]
def main(argv: list[str] | None = None) -> int:
    """Run one oc.sh away CLI verb against Store, canonicalizing hold --operation before ManagerAway.set_hold."""
    parser = argparse.ArgumentParser(description=__doc__)
    verbs = parser.add_subparsers(dest="verb", required=True)
    for name in ("status", "hold", "release", "retry", "run"):
        part = verbs.add_parser(name)
        part.add_argument("--json", action="store_true")
        if name in ("hold", "retry"):
            part.add_argument("--operation", required=True)
        if name == "retry":
            part.add_argument("--expected-revision", type=int)
    args = parser.parse_args(argv)
    try:
        with (Store.reader() if args.verb == "status" else Store.open()) as store:
            room = Room.over(store)
            if args.verb == "run":
                result = run(store)
            elif args.verb == "status":
                _admit_status(store, os.environ)
                result = status(room)
            elif args.verb == "retry":
                result = retry(store, operation=args.operation, expected_revision=args.expected_revision)
            elif args.verb == "hold":
                control = ManagerAway(store).set_hold(_canonical_operation(args.operation))
                result = {"ok": True, "control": control, "status": status(room)}
            else:
                current = _data(room.manager_away())
                control = (ManagerAway(store).begin_catch_up(current["operation"])
                           if current["mode"] != "not_holding" else None)
                result = {"ok": True, "control": control, "status": status(room)}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return result.get("code", 0 if result["ok"] else 1)
    except StateRefused as exc:
        print(json.dumps({"ok": False, "code": exc.code, "message": exc.message}, ensure_ascii=False))
        return 1
    except StaleBuildError as exc:
        print(json.dumps({"ok": False, "code": "stale_build", "message": str(exc)}))
        return 75


if __name__ == "__main__":
    raise SystemExit(main())
