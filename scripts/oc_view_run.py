#!/usr/bin/env python3
"""Boom run execution, publication convergence, and Room-delegated waiting (Destination 2, U9-P1).

One execution and claim contract for queued requests and retained-generation recovery:
  - Enqueuing writes a ``state = 'queued'`` row with null owner fields through ``Boom.enqueue_run``
    and spawns zero detached processes.
  - The service worker (``oc.sh view_run --run <id>``) claims its run inside the
    same process under its own I-9 PID witness (``capture_witness(os.getpid())``) via
    ``Boom.claim_run(run_id, witness)``, admitting ``queued -> launching`` (``execute_claimed_run``)
    and ``recover_publish`` (``publish_claimed_run``), and passes that same witness to every
    owner-fenced Boom write (``record_stage``, ``publish_account``, ``finish_no_generation``,
    ``fail_run``).
  - Waiting delegates directly to Unit 2 ``Room.await_boom_runs(run_ids)`` with zero polling,
    zero sleep, zero wall-clock deadline, and zero direct store-file paths.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Mapping, Sequence

from engine.prog.boom import TERMINAL_STATES as TERMINAL
from engine.state.process import capture_witness, read_process

HERE = Path(__file__).resolve().parent
_SECTION_SEP = "=" * 72


class OwnerLostError(RuntimeError):
    """Raised when an owner-fenced Boom write refuses ``owner_lost`` or ``already_terminal``."""

    def __init__(self, code: str, message: str = "") -> None:
        self.code = code
        super().__init__(f"{code}: {message}" if message else code)


def _is_wake_signal_error(error: BaseException) -> bool:
    """Identify Unit 8's typed BoomWakeSignalError without importing a pending symbol eagerly."""
    return type(error).__name__ == "BoomWakeSignalError" or getattr(error, "code", None) == "boom_wake_signal_failed"


def _require_witness(witness: Any) -> dict[str, Any]:
    """Validate a complete non-null I-9 process witness {pid, pid_start, boot_id}."""
    if not isinstance(witness, Mapping):
        raise ValueError("owner_witness_required: missing I-9 process witness")
    pid = witness.get("pid")
    pid_start = witness.get("pid_start")
    boot_id = witness.get("boot_id")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise ValueError("owner_witness_required: invalid pid")
    if pid_start is None or isinstance(pid_start, bool) or str(pid_start).strip() == "":
        raise ValueError("owner_witness_required: invalid pid_start")
    if not isinstance(boot_id, str) or not boot_id.strip():
        raise ValueError("owner_witness_required: invalid boot_id")
    return {"pid": pid, "pid_start": pid_start, "boot_id": boot_id.strip()}


def owner_witness(pid: int | None = None) -> dict[str, Any]:
    """Capture this process's own I-9 witness via engine.state.process.capture_witness, failing closed."""
    target_pid = os.getpid() if pid is None else int(pid)
    captured = capture_witness(target_pid)
    if captured is None:
        raise RuntimeError(f"owner_witness_unavailable: cannot capture I-9 witness for pid {target_pid}")
    return _require_witness(captured)


def owner_alive(run: Mapping[str, Any] | None) -> bool:
    """True strictly when I-9 read_process reports 'alive' for the run's recorded owner witness."""
    if not isinstance(run, Mapping):
        return False
    return (
        read_process(
            run.get("ownerPid", run.get("owner_pid")),
            run.get("ownerStart", run.get("owner_start")),
            run.get("ownerBootId", run.get("owner_boot_id")),
        )
        == "alive"
    )


def owner_gone(run: Mapping[str, Any] | None, *, root: Path | str | None = None, room: Any = None) -> bool:
    """True strictly when a non-terminal run's owner witness reads I-9 'gone' (holds on 'alive' and 'not known')."""
    if not isinstance(run, Mapping):
        return False
    if run.get("state") in TERMINAL or not (run.get("runId") or run.get("run_id")):
        return False
    state_now = read_process(
        run.get("ownerPid", run.get("owner_pid")),
        run.get("ownerStart", run.get("owner_start")),
        run.get("ownerBootId", run.get("owner_boot_id")),
    )
    if state_now != "gone":
        return False
    run_id = str(run.get("runId") or run.get("run_id"))
    latest = find_run(run_id, root=root, room=room)
    if not latest or latest.get("state") in TERMINAL:
        return False
    return (
        read_process(
            latest.get("ownerPid"),
            latest.get("ownerStart"),
            latest.get("ownerBootId"),
        )
        == "gone"
    )


def load_json(path: str | Path, default: Any = None) -> Any:
    """Read a JSON object file; absent returns default, unreadable or malformed fails visibly."""
    target = Path(path)
    try:
        raw = target.read_text(encoding="utf-8")
    except FileNotFoundError:
        return default
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError(f"expected JSON object in {target}")
    return value


def write_json(path: str | Path, value: Any) -> None:
    """Atomically write one UTF-8 JSON file using a unique temp sibling."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = target.with_name(target.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        temp.write_text(json.dumps(value, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        temp.replace(target)
    finally:
        temp.unlink(missing_ok=True)


# ----------------------------------------------------------------------------- SQLite & Room authority helpers


@contextlib.contextmanager
def _room(existing: Any = None):
    """Yield an injected Room or open a read-only Room and close it on exit."""
    if existing is not None:
        yield existing
        return
    from engine.room import Room

    opened = Room.open()
    try:
        yield opened
    finally:
        opened.store.close()


@contextlib.contextmanager
def _boom(clock=None, existing: Any = None):
    """Yield an injected Boom authority or open Store + Boom."""
    if existing is not None:
        yield existing
        return
    from engine.prog.boom import Boom
    from engine.store import Store

    with Store.open() as store:
        yield Boom(store, clock=clock or time.time)


def _room_error(answer: Any) -> tuple[str | None, str]:
    if not isinstance(answer, Mapping):
        return "invalid_response", str(answer)
    err = answer.get("error")
    if isinstance(err, Mapping):
        code = err.get("code")
        msg = err.get("message") or str(err)
        return (str(code) if code else "room_error"), str(msg)
    if answer.get("ok") is False:
        return "room_error", str(err or "Room call returned ok=False")
    return None, ""


def _check_fence_result(result: Any) -> Any:
    """Raise OwnerLostError when a fenced Boom command returns owner_lost or already_terminal."""
    if isinstance(result, Mapping):
        for key in ("status", "action", "code"):
            val = result.get(key)
            if val in ("owner_lost", "already_terminal"):
                raise OwnerLostError(str(val), str(result.get("message") or result.get("error") or ""))
        err = result.get("error")
        if isinstance(err, Mapping) and err.get("code") in ("owner_lost", "already_terminal"):
            raise OwnerLostError(str(err["code"]), str(err.get("message") or ""))
        if isinstance(err, str) and err in ("owner_lost", "already_terminal"):
            raise OwnerLostError(err, str(result.get("message") or ""))
    return result


def _call_fenced(boom: Any, method_name: str, *args: Any, witness: Mapping[str, Any], **kwargs: Any) -> Any:
    """Invoke one owner-fenced Boom write with caller witness; convert fence refusals to OwnerLostError."""
    checked = _require_witness(witness)
    fn = getattr(boom, method_name, None)
    if fn is None and method_name == "fail_run":
        fn = getattr(boom, "record_failure", None)
    if fn is None:
        raise AttributeError(f"Boom authority has no method {method_name!r}")
    try:
        result = fn(*args, owner_witness=checked, **kwargs)
    except OwnerLostError:
        raise
    except Exception as error:
        if _is_wake_signal_error(error):
            print(f"boom_wake_signal_failed: {error}", file=sys.stderr)
            raise
        code = getattr(error, "code", None)
        text = str(error)
        if code in ("owner_lost", "already_terminal"):
            raise OwnerLostError(str(code), text) from error
        for token in ("owner_lost", "already_terminal"):
            if token in text:
                raise OwnerLostError(token, text) from error
        raise
    return _check_fence_result(result)


RUN_COLUMNS = {
    "state": "state",
    "route": "route",
    "kind": "kind",
    "attempt_key": "attempt_key",
    "attemptKey": "attempt_key",
    "writer_kind": "writer_kind",
    "writerKind": "writer_kind",
    "writer_model": "writer_model",
    "writerModel": "writer_model",
    "writer_effort": "writer_effort",
    "writerEffort": "writer_effort",
    "writer_seconds": "writer_seconds",
    "writerSeconds": "writer_seconds",
    "actual_tokens": "actual_tokens",
    "writer_state": "writer_state",
    "writerState": "writer_state",
    "writer_completed_at": "writer_completed_at",
    "writerCompletedAt": "writer_completed_at",
    "generation_path": "generation_path",
    "generationPath": "generation_path",
    "generation_sha256": "generation_sha256",
    "generationSha256": "generation_sha256",
    "coverage_status": "coverage_status",
    "coverageStatus": "coverage_status",
    "is_partial": "is_partial",
    "isPartial": "is_partial",
}


def _stage(
    cache,
    run: dict[str, Any],
    *,
    witness: Mapping[str, Any],
    clock=None,
    boom: Any = None,
    **changes: Any,
) -> dict[str, Any]:
    """Commit typed run columns and separate detail through owner-fenced Boom.record_stage."""
    columns: dict[str, Any] = {}
    detail: dict[str, Any] = {}
    for name, value in changes.items():
        column = RUN_COLUMNS.get(name)
        if column:
            columns[column] = value
        else:
            detail[name] = value
    if not columns and not detail:
        return run
    with _boom(clock=clock, existing=boom) as authority:
        _call_fenced(
            authority,
            "record_stage",
            run["runId"],
            witness=witness,
            **columns,
            detail_patch=detail or None,
            now=(clock() if callable(clock) else clock),
        )
    run.update(changes)
    return run


def _progress(
    cache,
    run: dict[str, Any],
    *,
    witness: Mapping[str, Any],
    clock=None,
    boom: Any = None,
    **changes: Any,
) -> dict[str, Any]:
    """Commit the answerer's real phase, attempt and returned provenance under the owner fence."""
    state = changes.pop("phase", None)
    if state:
        changes["state"] = state
    return _stage(cache, run, witness=witness, clock=clock, boom=boom, **changes)


def _run_view(row: Mapping[str, Any]) -> dict[str, Any]:
    """Project one prog_boom_runs row or Room boom_run payload into this module's run view dict."""
    detail = row.get("detail") if isinstance(row.get("detail"), dict) else {}
    if not detail and row.get("detail_json"):
        parsed = json.loads(str(row["detail_json"]))
        if isinstance(parsed, dict):
            detail = parsed
    if not isinstance(detail, dict):
        detail = {}
    configuration = {
        "model": row.get("config_model"),
        "effort": row.get("config_effort"),
        "policy": row.get("config_policy"),
    }
    run_id = row.get("run_id") or row.get("runId")
    view = dict(detail)
    view.update(
        {
            "runId": run_id,
            "run_id": run_id,
            "key": row.get("account_key") or view.get("key"),
            "program": row.get("program_uuid") or view.get("program"),
            "programHandle": row.get("program") or view.get("programHandle"),
            "target": detail.get("target") or row.get("program") or view.get("target"),
            "state": row.get("state") or view.get("state"),
            "kind": row.get("kind") or view.get("kind"),
            "mode": detail.get("mode") or row.get("mode") or view.get("mode"),
            "hint": detail.get("hint", row.get("hint")),
            "route": row.get("route"),
            "attemptKey": row.get("attempt_key") or detail.get("attemptKey"),
            "attempt_key": row.get("attempt_key") or detail.get("attemptKey"),
            "refresh": bool(row.get("refresh")),
            "reason": detail.get("reason"),
            "configuration": configuration,
            "is_standing": bool(row.get("is_standing")),
            "record_id": row.get("record_id"),
            "noGeneration": bool(row.get("no_generation")),
            "quotaRefused": bool(row.get("quota_refused")),
            "ownerPid": row.get("owner_pid"),
            "ownerStart": row.get("owner_start"),
            "ownerBootId": row.get("owner_boot_id"),
            "callerSession": row.get("caller_session"),
            "callerRuntime": row.get("caller_runtime"),
            "startedAt": row.get("started_at"),
            "finishedAt": row.get("finished_at"),
            "detailDroppedAt": row.get("detail_dropped_at"),
            "nextAutomaticAt": (
                row.get("retry_eligible_at")
                if row.get("retry_eligible_at") is not None
                else detail.get("nextAutomaticAt")
            ),
            "error": row.get("error_detail"),
            "errorCode": row.get("error_code"),
            "failedStage": row.get("failed_stage"),
            "publicationState": row.get("publication_state"),
            "writerState": row.get("writer_state"),
            "generation_path": row.get("generation_path"),
            "generation_sha256": row.get("generation_sha256"),
            "keepUnder": detail.get("keepUnder") or detail.get("keep_under") or [],
            "localPublished": bool(detail.get("localPublished")) or row.get("publication_state") == "published",
            "markers": detail.get("markers") or [],
            "usage": detail.get("usage") or {},
            "retry_eligibility": row.get("retry_eligibility"),
            "scratch": detail.get("scratch") or detail.get("scratch_dir"),
            "programless": bool(detail.get("programless")),
            "exclusions": list(detail.get("exclusions") or []),
        }
    )
    return view


def _run_row(run_id: str, *, room: Any = None) -> dict[str, Any] | None:
    """Read one Boom run row strictly via Room.boom_run; fail visibly on store/Room error."""
    with _room(room) as active_room:
        answer = active_room.boom_run(run_id)
    code, msg = _room_error(answer)
    if code == "not_found":
        return None
    if code is not None:
        raise RuntimeError(f"Room.boom_run({run_id}): {code}: {msg}")
    data = answer.get("data")
    return dict(data) if isinstance(data, Mapping) else None


def _run_get(cache, run_id: str, *, room: Any = None) -> dict[str, Any] | None:
    del cache
    row = _run_row(run_id, room=room)
    return _run_view(row) if row is not None else None


def _read_run_view(cache, run_id: str, *, room: Any = None, boom: Any = None) -> dict[str, Any] | None:
    """Read one Boom run through the same Room authority in production and private tests."""
    del boom
    return _run_get(cache, run_id, room=room)


def _latest_run(cache, key: str | None = None, *, room: Any = None, boom: Any = None) -> dict[str, Any] | None:
    """The actual newest account run from its keyed Room projection."""
    del boom
    data = _account_state(cache, key, room=room)
    row = data.get("latest_run")
    return _run_view(row) if row is not None else None


def _account_state(cache, key: str | None = None, *, room: Any = None) -> dict[str, Any]:
    """Read actual account metadata through Room, never infer it from historical runs."""
    with _room(room) as active_room:
        answer = active_room.boom(cache.program_uuid, account_key=key, body=False)
        code, msg = _room_error(answer)
        if code == "unknown_coverage" and active_room.store.reader_stale_error is not None:
            raise active_room.store.reader_stale_error
    if code == "not_found":
        return {}
    if code is not None:
        raise RuntimeError(f"Room.boom({cache.program_uuid}): {code}: {msg}")
    return dict(answer["data"])


def _account_entry(cache, key: str, *, room: Any = None, state=None) -> dict[str, Any] | None:
    """Transform the detached Room account and its one verified content result for display."""
    data = _account_state(cache, key, room=room) if state is None else state
    row = data.get("account")
    if row is None:
        return None
    verified = None
    if row.get("published_run_id"):
        with _room(room) as active_room:
            answer = active_room.boom_answer(
                cache.program_uuid, row["published_run_id"], root=cache.root,
            )
        code, msg = _room_error(answer)
        if code is not None:
            raise RuntimeError(f"Room.boom_answer({row['published_run_id']}): {code}: {msg}")
        verified = answer["data"]
    raw_detail = row.get("detail_json")
    detail = json.loads(raw_detail) if raw_detail else {}
    if not isinstance(detail, dict):
        raise ValueError(f"prog_boom_accounts.detail_json is not a JSON object for {key!r}")
    requested_configuration = detail.get("configuration")
    entry: dict[str, Any] = {
        "program": row.get("program") or cache.program_uuid,
        "hint": row.get("hint"),
        "mode": detail.get("mode") or ("tools" if row.get("is_standing") == 0 and row.get("hint") else "summary"),
        "configuration": dict(requested_configuration) if isinstance(requested_configuration, dict) else {
            "model": row.get("published_model"),
            "effort": row.get("published_effort"),
            "policy": row.get("published_policy"),
        },
        "record": row.get("record_id"),
        "recordId": row.get("record_id"),
        "is_standing": int(row.get("is_standing") or 0),
        "retry_eligible_at": row.get("retry_eligible_at"),
        "published_run_id": row.get("published_run_id"),
        "lastUseAt": row.get("last_used_at"),
        "attempt": {
            "state": row.get("last_attempt_state"),
            "at": row.get("last_attempt_at"),
            "nextAutomaticAt": row.get("retry_eligible_at"),
            "error": row.get("last_attempt_error"),
            "quotaRefused": row.get("last_attempt_state") == "quota_refused",
            "failedStage": row.get("last_attempt_failed_stage"),
            "errorCode": row.get("last_attempt_error_code"),
        },
    }
    if row.get("coverage_detail_json"):
        entry["coverage"] = json.loads(row["coverage_detail_json"])
    for name in (
        "build",
        "asker",
        "cardPurpose",
        "compactText",
        "estimatedTokens",
        "localPublished",
        "previousAt",
        "standalone",
        "promptAuthor",
        "markers",
        "readRetries",
    ):
        if name in detail:
            entry[name] = detail[name]
    if verified is not None:
        text = verified["body"] if row["is_standing"] else verified["record"]["answer"]
        meta = detail.get("account_meta") if isinstance(detail.get("account_meta"), dict) else {}
        account = {k: v for k, v in meta.items() if k not in ("text", "status")}
        account.update({"status": "ready", "text": text, "at": meta.get("at", row.get("published_at"))})
        for field, value in (
            ("model", row.get("published_model")),
            ("effort", row.get("published_effort")),
            ("seconds", row.get("published_seconds")),
        ):
            if value is not None:
                account[field] = value
        entry["account"] = account
    return entry


def _entry(cache, key: str, *, room: Any = None) -> dict[str, Any] | None:
    return _account_entry(cache, key, room=room)


def _program_meta(cache, handle: str | None = None, *, room: Any = None) -> dict[str, Any]:
    """Read the shared recorded program identity, without registration or fallback writes."""
    target = handle or getattr(cache, "program_uuid", None)
    if not target:
        return {}
    return _resolve_program(str(target), room=room) or {}


def _tenures(cache, handle: str, *, room: Any = None) -> list[dict[str, Any]]:
    """Conductor tenures strictly from Room via oc_view._all_room_tenures (zero swallows)."""
    del cache
    from oc_view import _all_room_tenures

    return _all_room_tenures(handle, room=room)


def _failure_stage(run: Mapping[str, Any]) -> tuple[str, str]:
    """(failed_stage, error_code) for one uncaught owner error, by the stage the run had reached."""
    state = run.get("state")
    if state in ("gathering", "rendering"):
        return "render", "render_error"
    if state in ("summarizing", "generating"):
        return "writer", "writer_error"
    if state == "publishing":
        return "publication", "publication_error"
    return "owner", "owner_error"


def _draft(run: Mapping[str, Any]) -> dict[str, Any] | None:
    """Load and SHA-256 verify the run's committed generation draft, or return None on absence/mismatch."""
    path = run.get("generation_path")
    expected_sha = run.get("generation_sha256")
    if not path or not expected_sha:
        return None
    try:
        data = Path(str(path)).read_bytes()
    except OSError:
        return None
    if hashlib.sha256(data).hexdigest() != str(expected_sha):
        return None
    try:
        value = json.loads(data.decode("utf-8"))
    except (UnicodeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _write_draft(scratch: str | Path, account: dict, bundle: dict) -> tuple[str, str]:
    """Fsync only the actual account and coverage needed for publication-only recovery."""
    path = Path(scratch) / "draft.json"
    data = (
        json.dumps({"account": account, "bundle": {"coverage": bundle.get("coverage")}}, ensure_ascii=False, indent=1)
        + "\n"
    ).encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temp.open("wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
    return str(path), hashlib.sha256(data).hexdigest()


def _normal(handle: Any) -> str:
    value = str(handle).strip()
    return value.upper() if re.fullmatch(r"\[ap:[a-z0-9]+\]", value, re.I) else value.lower()


def _resolve_program(handle: str, *, room: Any = None) -> dict[str, Any] | None:
    """Resolve migrated Boom aliases first, then an actual core-only program on a clean miss."""
    with _room(room) as active_room:
        answer = active_room.resolve_boom_program(handle)
        code, msg = _room_error(answer)
        if code == "not_found":
            answer = active_room.program(handle, live=False)
            code, msg = _room_error(answer)
            if code in ("not_found", "invalid_argument"):
                return None
            if code is None:
                program = answer["data"]["id"]
                return {"program": program, "id": program, "source": "core"}
    if code is not None:
        raise RuntimeError(f"Room program resolution ({handle}): {code}: {msg}")
    return dict(answer["data"])


# @beacon[
#   id=oc-view-run@canonical_program,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Resolve existing Boom aliases before core-only Room.program identity; return the recorded lowercase key without writes or invented UUIDs.,
# ]
def canonical_program(handle: str, *, root: Path | str | None = None, room: Any = None) -> str:
    """Return the recorded canonical Boom key; a read never registers a program."""
    del root
    from oc_view_research import ScopeError

    data = _resolve_program(handle, room=room)
    if data is None:
        raise ScopeError(
            f"unknown_target_program: {handle!r} is not a recorded program in Room",
            code="unknown_target_program",
        )
    return str(data.get("program_uuid") or data["id"]).strip().lower()


def _purpose(card: Any) -> str:
    return hashlib.sha256(str(((card or {}).get("purpose") or {}).get("text") or "").encode("utf-8")).hexdigest()


def _row_data(row, window) -> dict[str, Any]:
    from oc_view_summary import state_text

    entry = getattr(row, "entry", None)
    return {
        "handle": row.handle,
        "title": row.title,
        "card": getattr(row, "card", None),
        "lead": getattr(row, "lead", None),
        "number": getattr(row, "number", None),
        "conductors": getattr(entry, "conductors", []) or [],
        "members": getattr(entry, "members", []) or [],
        "leads": getattr(entry, "leads", []) or [],
        "numbers": getattr(entry, "numbers", {}) or {},
        "state": state_text(row, window),
    }


def _row(data: Mapping[str, Any]):
    entry = SimpleNamespace(
        **{k: data.get(k) or ({} if k == "numbers" else []) for k in ("conductors", "members", "leads", "numbers")}
    )
    return SimpleNamespace(**{k: data.get(k) for k in ("handle", "title", "card", "lead", "number")}, entry=entry)


# ----------------------------------------------------------------------------- I-3 caller identity


def _caller_now(env: Mapping[str, Any] | None = None, *, room: Any = None) -> tuple[str | None, str | None]:
    """Return (engine, session_id) strictly via I-3 session_identity + Room.session(S), or (None, None) at terminal."""
    from engine.identity import IdentityRefused, session_identity

    try:
        sid = session_identity(os.environ if env is None else env)
    except IdentityRefused as err:
        if err.code == "no_identity":
            return None, None
        raise
    with _room(room) as active_room:
        answer = active_room.session(sid, live=False)
    code, msg = _room_error(answer)
    if code == "not_found":
        return None, sid
    if code is not None:
        raise RuntimeError(f"Room.session({sid}): {code}: {msg}")
    data = answer.get("data") if isinstance(answer.get("data"), Mapping) else {}
    engine = str(data.get("engine") or "").strip().lower() or None
    return engine, sid


def _keep_under(run: dict[str, Any], parents: Sequence[str] | None) -> bool:
    """Append --keep-under handles onto the run once each; True when changed."""
    kept = [parent for parent in run.get("keepUnder") or [] if isinstance(parent, str)]
    known = {_normal(parent) for parent in kept}
    added = [
        parent
        for parent in dict.fromkeys(str(p).strip() for p in parents or [] if str(p).strip())
        if _normal(parent) not in known
    ]
    if added:
        run["keepUnder"] = kept + added
    return bool(added)


ASKER_ROLE_KINDS = {
    "manager": "manager",
    "manager_fork": "fork",
    "conductor": "lead_seat",
    "lead": "lead_seat",
    "lead seat": "lead_seat",
    "worker": "worker",
    "helper": "helper",
}


def asker_of(cache, run: Mapping[str, Any], *, identify=None, room: Any = None) -> dict[str, Any]:
    """Classify who asked a Boom question strictly via Room.session(S) (I-3), failing visibly on Room error."""
    session = run.get("callerSession") or None
    runtime = run.get("callerRuntime") or None
    who: dict[str, Any] = {}
    if session:
        if identify is not None:
            who = identify(session, runtime=runtime) or {}
        else:
            with _room(room) as active_room:
                answer = active_room.session(str(session), live=False)
            code, msg = _room_error(answer)
            if code not in (None, "not_found"):
                raise RuntimeError(f"Room.session({session}): {code}: {msg}")
            if code is None and isinstance(answer.get("data"), Mapping):
                who = dict(answer["data"])
                runtime = runtime or who.get("engine")
    raw_role = str(who.get("role") or who.get("kind") or "").strip().lower()
    kind = "fork" if who.get("fork") or raw_role == "manager_fork" else ASKER_ROLE_KINDS.get(raw_role, raw_role or None)
    kind = "prompt_author" if run.get("promptAuthor") else kind or ("session" if session else "not_recorded")
    program = who.get("program") or None
    meta = _program_meta(cache, room=room) if cache is not None else {}
    names = {
        _normal(name)
        for name in [
            run.get("target"),
            run.get("programHandle"),
            run.get("program"),
            meta.get("program"),
            *(meta.get("aliases") or []),
        ]
        if name
    }
    return {
        "kind": kind,
        "session": session,
        "runtime": runtime,
        "program": program,
        "own": bool(program) and _normal(program) in names,
    }


def _asker_now(cache, *, room: Any = None):
    """Caller's agent_asker classification from I-3 + Room.session(S), or None for Dan (manager/fork)."""
    runtime, session = _caller_now(room=room)
    if not session:
        return None
    from oc_view_cache import agent_asker

    return agent_asker(asker_of(cache, {"callerSession": session, "callerRuntime": runtime}, room=room))


def _record_id(run: Mapping[str, Any]) -> str:
    return str(run["runId"])


def _record_cached_operation(
    cache,
    *,
    operation_id: str | None,
    run_id: str,
    key: str,
    program: str,
    mode: str,
    configuration: Mapping[str, Any],
    hint: str | None,
    answer_agent: str | None,
    now: float,
    boom: Any = None,
    room: Any = None,
) -> dict[str, Any] | None:
    """Bind the exact Room publication or retained-run identity using the existing operation owner."""
    if not operation_id:
        return None
    with _boom(clock=lambda: now, existing=boom) as authority:
        mapping = authority.record_operation(
            operation_id,
            run_id,
            program_uuid=cache.program_uuid,
            program=program,
            account_key=key,
            mode=mode,
            config_model=configuration["model"],
            config_effort=configuration["effort"],
            config_policy=configuration["policy"],
            hint=hint,
            answer_agent=answer_agent,
            now=now,
        )
    return _run_get(cache, mapping["run_id"], room=room)


def _eligible_run(
    cache,
    key: str,
    configuration: Mapping[str, Any],
    *,
    refresh: bool = False,
    room: Any = None,
) -> dict[str, Any] | None:
    """Page actual run facts to find active work or retained publication recovery, never account facts."""
    cursor = None
    recoverable = None
    with _room(room) as active_room:
        while True:
            answer = active_room.boom_runs(cache.program_uuid, limit=50, cursor=cursor)
            code, msg = _room_error(answer)
            if code == "not_found":
                return None
            if code is not None:
                raise RuntimeError(f"Room.boom_runs({cache.program_uuid}): {code}: {msg}")
            for row in answer["items"]:
                if row["account_key"] != key or any(
                    row["config_" + field] != configuration[field] for field in ("model", "effort", "policy")
                ):
                    continue
                if row["state"] not in TERMINAL:
                    return _run_view(row)
                if (
                    not refresh and recoverable is None and row["state"] == "failed"
                    and row["writer_state"] == "completed" and row["publication_state"] == "pending"
                    and row["generation_sha256"]
                ):
                    recoverable = _run_view(row)
            if not answer["has_more"]:
                return recoverable
            cursor = answer["next_cursor"]


# @beacon[
#   id=oc-view-run@request,
#   slice_labels=opc-basic,opc-boom,
#   kind=ast,
#   comment=Request one own-key full build from Room account facts, preserving hourly reuse/cooldown and exact cached-operation mappings; report actual active/recovery runs and enqueue immediately without selector or native work.,
# ]
def request(
    cache,
    *,
    key: str,
    configuration: Mapping[str, Any] | None,
    row: Mapping[str, Any],
    hint: str | None = None,
    mode: str = "summary",
    refresh: bool = False,
    json_mode: bool = False,
    now: float | None = None,
    tools: dict[str, Any] | None = None,
    answer_agent: str | None = None,
    prompt_author: bool = False,
    keep_under: Sequence[str] | None = None,
    operation_id: str | None = None,
    programless: bool = False,
    exclusions: Sequence[str] | str | None = None,
    boom: Any = None,
    room: Any = None,
):
    """Read one account, then return its real run or atomically enqueue one full build."""
    from engine.identity import IdentityRefused
    from engine.prog.boom import BoomConflictError
    from oc_view_cache import POLICY, SCRATCH, choose_action, effective_hint, tool_numbers
    from oc_view_research import resolve_boom_scope

    now = time.time() if now is None else now
    hint = effective_hint(hint)
    caller_runtime, caller_session = _caller_now(room=room)
    if hint is not None and caller_session is None:
        raise IdentityRefused("no_identity", "A Boom question requires an actual managed caller.")
    target_handle = str(row.get("handle") or "").strip() or None
    scope = resolve_boom_scope(
        target_handle,
        programless=bool(programless),
        exclusions=exclusions,
        room=room,
    )
    configuration = dict(configuration or {})
    if hint is not None and not (tools or mode == "tools"):
        raise ValueError("a question is answered in tool mode: request it with tools (observe does)")
    tool = bool(tools) or mode == "tools"
    if tool:
        tools = tools if isinstance(tools, dict) else tool_numbers(None)
        mode = "tools"
        configuration = {
            "model": str(configuration.get("model") or "tools"),
            "effort": str(configuration.get("effort") or "tools"),
            "policy": str(configuration.get("policy") or POLICY),
        }
    program = scope.program or "programless"
    operation_args = dict(
        operation_id=operation_id, key=key, program=program, mode=mode,
        configuration=configuration, hint=hint, answer_agent=answer_agent,
        now=now, boom=boom, room=room,
    )
    if operation_id:
        existing = _run_row(operation_id, room=room)
        if existing is not None:
            return _record_cached_operation(cache, run_id=existing["run_id"], **operation_args)
    state = _account_state(cache, key, room=room)
    entry = _account_entry(cache, key, room=room, state=state)
    latest = state.get("latest_run")
    active = _eligible_run(cache, key, configuration, refresh=refresh, room=room)
    if active is not None:
        if active["state"] in TERMINAL and operation_id:
            return _record_cached_operation(cache, run_id=active["runId"], **operation_args)
        return active
    action = choose_action(entry, configuration, refresh=refresh, now=now)
    if not action.get("kind"):
        published = (state.get("account") or {}).get("published_run_id")
        if published:
            mapped = _record_cached_operation(cache, run_id=published, **operation_args)
            if mapped is not None:
                return mapped
            retry_at = state["account"]["retry_eligible_at"]
            if retry_at is not None and now < retry_at and state["account"]["last_attempt_run_id"]:
                return _run_get(cache, state["account"]["last_attempt_run_id"], room=room)
            return _run_get(cache, published, room=room)
        return _run_view(latest) if latest else None
    identifier = uuid.uuid4().hex
    scratch = Path(getattr(cache, "scratch", SCRATCH)) / identifier
    detail: dict[str, Any] = {
        "target": target_handle or program,
        "title": row.get("title"),
        "row": dict(row),
        "json": json_mode,
        "hint": hint,
        "mode": mode,
        "kind": "full",
        "reason": action.get("reason"),
        "refresh": bool(refresh),
        "scratch": str(scratch),
        "scratch_dir": str(scratch),
        "previousAt": ((entry or {}).get("account") or {}).get("at"),
        "programHandle": scope.program,
        "programless": scope.programless,
        "exclusions": list(scope.exclusions),
        "scopeSource": scope.source,
    }
    if prompt_author and hint is not None:
        detail["promptAuthor"] = True
    if tool:
        detail.update(
            {
                "tools": tools,
                "answerAgent": answer_agent,
            }
        )
    if hint is not None:
        _keep_under(detail, keep_under)
    try:
        with _boom(clock=lambda: now, existing=boom) as authority:
            enqueued = authority.enqueue_run(
                program_uuid=cache.program_uuid,
                program=program,
                account_key=key,
                is_standing=not tool,
                mode=mode,
                kind="full",
                config_model=configuration["model"],
                config_effort=configuration["effort"],
                config_policy=configuration["policy"],
                refresh=bool(refresh),
                hint=hint,
                answer_agent=answer_agent,
                operation_id=operation_id,
                caller_session=caller_session,
                caller_runtime=caller_runtime,
                detail=detail,
                run_id=identifier,
                now=now,
            )
    except BoomConflictError as error:
        if error.code != "active_run_exists":
            raise
        active = _eligible_run(cache, key, configuration, refresh=True, room=room)
        if active is None or active["state"] in TERMINAL:
            raise
        return active
    if isinstance(enqueued, Mapping) and enqueued.get("action") == "cooldown":
        return None
    return _read_run_view(cache, enqueued["run"]["run_id"], room=room)


def update_wire(run: Mapping[str, Any] | None, *, json_mode: bool = False) -> dict[str, Any] | None:
    """One run projection for JSON/text views."""
    if not run:
        return None
    from oc_view_now import wire_time

    result = None if json_mode else next(iter(run.get("markers") or []), None)
    doorbell = (
        {
            "kind": "socket",
            "target": result,
            "argv": ["seat", "wait", "--socket", result, "--max", "3000"],
            "requiresCallerWait": True,
        }
        if result
        else None
    )
    wire: dict[str, Any] = {
        "runId": run["runId"],
        "kind": run.get("kind"),
        "state": run.get("state"),
        "result": result,
        "sessionId": run.get("sessionId"),
        "startedAt": wire_time(run.get("startedAt"), seconds=True),
        "finishedAt": wire_time(run.get("finishedAt"), seconds=True),
        "nextAutomaticAt": wire_time(run.get("nextAutomaticAt"), seconds=True),
        "doorbell": doorbell,
        "usage": run.get("usage") or {},
        "error": run.get("error"),
        "failedStage": run.get("failedStage"),
        "errorCode": run.get("errorCode"),
        "writerState": run.get("writerState"),
        "publicationState": run.get("publicationState"),
    }
    if run.get("detailDroppedAt") is not None:
        wire["detailDroppedAt"] = wire_time(run.get("detailDroppedAt"), seconds=True)
    if run.get("readRetries"):
        wire["readRetries"] = [
            {
                **retry,
                "sentAt": wire_time(retry.get("sentAt"), seconds=True),
                "lostAt": wire_time(retry.get("lostAt"), seconds=True),
            }
            for retry in run["readRetries"]
            if isinstance(retry, dict)
        ]
    return wire


# @beacon[
#   id=oc-view-run@observe,
#   slice_labels=opc-basic,opc-boom,
#   kind=ast,
#   comment=Observe the own-key Room account and verified content, with an explicitly labelled standing display during question work; enqueue due full builds without selector, delta or direct Store reads.,
# ]
def observe(
    row,
    window,
    *,
    model: str,
    effort: str,
    hint: str | None = None,
    mode: str = "summary",
    refresh: bool = False,
    json_mode: bool = False,
    cache=None,
    now: float | None = None,
    live_reader=None,
    marker=None,
    standalone: bool = False,
    tools: dict[str, Any] | None = None,
    answer_agent: str | None = None,
    collected: Mapping[str, str] | None = None,
    prompt_author: bool = False,
    keep_under: Sequence[str] | None = None,
    keeper=None,
    operation_id: str | None = None,
    programless: bool = False,
    exclusions: Sequence[str] | str | None = None,
    boom: Any = None,
    room: Any = None,
):
    """Foreground Boom account observation strictly on Room + Boom.enqueue_run (zero detached spawn)."""
    from oc_view_cache import Cache, POLICY, account_key, effective_hint, tool_numbers
    from oc_view_research import resolve_boom_scope
    from oc_view_story import recent_messages
    from oc_view_summary import summary_result

    now = time.time() if now is None else now
    hint = effective_hint(hint)
    del standalone
    prompt_author = bool(prompt_author) and hint is not None
    authored = {"prompt_author": True} if prompt_author else {}
    scope = resolve_boom_scope(
        getattr(row, "handle", None),
        programless=bool(programless),
        exclusions=exclusions,
        room=room,
    )
    if cache is None:
        prog_uuid = canonical_program(scope.program, room=room) if scope.program else "programless"
        cache = Cache(prog_uuid)
    tool = bool(tools) or mode == "tools" or hint is not None
    mode = "tools" if tool else "summary"
    if tool:
        tools = tools if isinstance(tools, dict) else tool_numbers(None)
        configuration: dict[str, Any] = {"mode": "tools", "policy": POLICY}
    else:
        configuration = {"model": model, "effort": effort, "policy": POLICY}
    key = account_key(cache.program_uuid, hint)
    state = _account_state(cache, key, room=room)
    requested = _account_entry(cache, key, room=room, state=state)
    displayed_key, displayed = (key, requested) if (requested or {}).get("account") else (None, None)
    if displayed is None and tool:
        standing = _account_state(cache, room=room)
        standing_key = (standing.get("account") or {}).get("account_key")
        if standing_key:
            displayed = _account_entry(cache, standing_key, room=room, state=standing)
            displayed_key = standing_key
    live = (live_reader or recent_messages)(
        row,
        registry=_tenures(cache, row.handle, room=room),
        now=now,
        since_account=((displayed or {}).get("account") or {}).get("at"),
    )
    receipt = (collected or {}).get(cache.directory.name) if not tool else None
    run = _run_get(cache, receipt, room=room) if receipt else None
    if not run or run.get("key") != key:
        run = request(
            cache,
            key=key,
            configuration=configuration,
            row=_row_data(row, window),
            hint=hint,
            mode=mode,
            refresh=refresh,
            json_mode=json_mode,
            now=now,
            programless=scope.programless,
            exclusions=scope.exclusions,
            boom=boom,
            room=room,
            **authored,
            **({"keep_under": keep_under} if keep_under and hint is not None else {}),
            operation_id=operation_id,
            **(
                {
                    "tools": tools,
                    "answer_agent": answer_agent,
                }
                if tool
                else {}
            ),
        )
    if (
        marker is not None
        and not json_mode
        and run
        and run.get("state") not in TERMINAL
        and not run.get("markers")
    ):
        run = marker(cache, run)
    own = bool(displayed and displayed_key == key)
    kept = (
        _keep_now(cache, key, displayed if own else None, run, keep_under, keeper, stored_key=displayed_key)
        if keep_under and hint is not None
        else []
    )
    account = (displayed or {}).get("account")
    updating = bool(tool and own and run and run.get("key") == key and run.get("state") not in TERMINAL)
    notes: list[str] = []
    if account:
        result = {**account, "status": "ready", "error": None, "cached": True}
        label = ""
        if not own:
            label = "Showing the standing account; the answer to this question is not ready yet."
            notes.append(label)
        elif run and run.get("runId") != displayed.get("published_run_id"):
            if run.get("state") == "failed":
                label = "Saved account; its replacement failed. Check the latest program records."
            elif run.get("state") == "cancelled":
                label = "Saved account; its replacement was cancelled."
            elif run.get("state") not in TERMINAL:
                label = "Saved account; its full replacement is still being prepared."
        result["text"] = (label + "\n\n" if label else "") + account["text"]
        if live.get("text"):
            result["text"] += "\n\n" + live["text"]
    else:
        failed = run and run.get("state") in ("failed", "cancelled")
        quota = bool(((requested or {}).get("attempt") or {}).get("quotaRefused"))
        waiting = (
            "The tool answer to this question is queued for preparation; there is no standing account to show meanwhile."
            if tool
            else "The first account is queued for preparation."
        )
        result = summary_result(
            "skipped" if not failed or quota else "unavailable",
            model=model,
            effort=effort,
            error=(run.get("error") if failed else waiting),
        )
    if run and run.get("warning"):
        notes.append(run["warning"])
    if run and run.get("error"):
        notes.append("The requested update failed; the displayed account, if any, retains its original provenance.")
    at = (account or {}).get("at")
    if kept:
        result["kept"] = kept
    result.update(
        mode=mode,
        live=live,
        update=run,
        notes=notes,
        _json=json_mode,
        coverage=(displayed or {}).get("coverage"),
        build=(displayed or {}).get("build"),
        cache={
            "action": (
                "fallback"
                if account and not own
                else "pending"
                if run and run.get("state") not in TERMINAL
                else "hit"
                if account
                else "none"
            ),
            "reason": (
                (run or {}).get("reason") or "Known account; no eligible replacement requested."
            ),
            "focusMatched": own if account else None,
            **({"updating": True} if updating else {}),
            "displayed": {"mode": displayed.get("mode"), "hint": displayed.get("hint")} if account else None,
            "ageSeconds": max(0, now - at) if at else None,
        },
    )
    if displayed_key and displayed and not displayed["is_standing"]:
        with _boom(existing=boom) as authority:
            authority.touch(cache.program_uuid, displayed_key, at=now)
    result["retryEligibility"] = state.get("retry_eligibility")
    return result


def brief_words(text: Any, limit: int = 120) -> str:
    value = " ".join(str(text or "").split())
    return value if len(value) <= limit else value[: limit - 1].rstrip() + "…"


def _stored_label(stored: Mapping[str, Any] | None, run: Mapping[str, Any] | None, now: float) -> str:
    stored = stored or {}
    when = stored.get("when") or "its time"
    if run:
        reason = str(run.get("reason") or "").strip()
        return f"This answer ({when}) is being rebuilt in full (run {run['runId']})" + (
            f": {reason}" if reason else "."
        )
    return ""


def _stored_reason(stored: Mapping[str, Any] | None, run: Mapping[str, Any] | None, now: float) -> str:
    if run and run.get("state") == "failed" and run.get("key") and (run.get("nextAutomaticAt") or 0) > now:
        return (
            "Its update failed: the stored answer is shown, and asking again after the failed attempt's hour tries "
            "again (--refresh asks now)."
        )
    return "Within the hour of this answer: the stored answer."


def _keep_now(cache, key: str, stored, run, parents, keeper=None, *, stored_key=None) -> list[dict]:
    from oc_view_cache import record_id

    if run and run.get("key") == key and run.get("state") not in TERMINAL:
        return [
            {
                "parent": parent,
                "ap": None,
                "ok": True,
                "pending": True,
                "line": f"🧾 Answer under {parent}: written when run {run['runId']} publishes it.",
            }
            for parent in parents
        ]
    if not stored:
        return [
            {
                "parent": parent,
                "ap": None,
                "ok": False,
                "line": f"⚠️ No answer to keep under {parent} yet: this question has no stored answer.",
            }
            for parent in parents
        ]
    chosen_key = stored_key or key
    rec = record_id(chosen_key, stored)
    return (keeper or keep_lines)(cache, rec, list(parents))


def typed_marker(run: Mapping[str, Any], *, state: str | None = None) -> str:
    payload: dict[str, Any] = {
        "schema_version": 1,
        "run_id": run["runId"],
        "program": run["program"],
        "target": run["target"],
        "mode": run["mode"],
        "state": state or run.get("state") or "launching",
    }
    if state in TERMINAL:
        payload.update(
            publication="acknowledged" if state == "ready" else state,
            error=run.get("error"),
        )
    return "```yaml\nboom_view_run: " + json.dumps(payload, ensure_ascii=False) + "\n```"


def _reply(text: Any) -> dict[str, Any]:
    value = json.loads(text) if isinstance(text, str) else text
    if not isinstance(value, dict) or value.get("success") is False or value.get("error"):
        raise RuntimeError(f"Workflowy effect not acknowledged: {value}")
    return value


async def result_parent(wf, run: Mapping[str, Any], *, room: Any = None) -> str:
    """Resolve the capture parent strictly from recorded Room facts (caller/primary socket, program notes_ap) or system.config.get."""
    parent: str | None = None
    caller_sid = run.get("callerSession")
    if caller_sid:
        with _room(room) as active_room:
            ans = active_room.session(str(caller_sid), live=False)
        code, msg = _room_error(ans)
        if code not in (None, "not_found"):
            raise RuntimeError(f"Room.session({caller_sid}): {code}: {msg}")
        if code is None and isinstance(ans.get("data"), Mapping):
            sock = str(ans["data"].get("socket") or "").strip()
            if sock:
                parent = sock
    if not parent:
        with _room(room) as active_room:
            seat_ans = active_room.seat("role:primary")
        code, msg = _room_error(seat_ans)
        if code not in (None, "not_found"):
            raise RuntimeError(f"Room.seat(role:primary): {code}: {msg}")
        seat_data = seat_ans.get("data") if code is None and isinstance(seat_ans.get("data"), Mapping) else {}
        holder_sid = seat_data.get("holder")
        if holder_sid:
            with _room(room) as active_room:
                holder_ans = active_room.session(str(holder_sid), live=False)
            h_code, h_msg = _room_error(holder_ans)
            if h_code not in (None, "not_found"):
                raise RuntimeError(f"Room.session({holder_sid}): {h_code}: {h_msg}")
            if h_code is None and isinstance(holder_ans.get("data"), Mapping):
                sock = str(holder_ans["data"].get("socket") or "").strip()
                if sock:
                    parent = sock
    if not parent and not run.get("programless"):
        target = str(run.get("programHandle") or run.get("target") or "").strip()
        if re.fullmatch(r"\[ap:[A-Za-z0-9]+\]", target):
            with _room(room) as active_room:
                prog_ans = active_room.program(target, live=False)
            p_code, p_msg = _room_error(prog_ans)
            if p_code not in (None, "not_found"):
                raise RuntimeError(f"Room.program({target}): {p_code}: {p_msg}")
            if p_code is None and isinstance(prog_ans.get("data"), Mapping):
                notes_ap = str(prog_ans["data"].get("notes_ap") or "").strip()
                if notes_ap:
                    parent = notes_ap
    if not parent:
        config = _reply(await wf.call("system", "config.get", {}))
        raw = str(config.get("default_dock_parent_uuid") or "").strip()
        if raw:
            parent = raw
    if not parent:
        raise RuntimeError(
            "No recorded session socket, program notes_ap, or configured default_dock_parent_uuid is available."
        )
    return str(parent)


# @beacon[
#   id=oc-view-run@capture,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Capture a text caller's wait marker under the Room-resolved Manager-session receipt Dock using anchor.point.capture (ap_id auto, zero legacy metadata).,
# ]
async def _capture(wf, run: Mapping[str, Any], *, room: Any = None) -> str:
    params = {
        "parent_handle": await result_parent(wf, run, room=room),
        "name": "⏳ Boom wait · " + str(run.get("title") or run["target"]),
        "content": (
            "Pending local account update. This marker never contains the account; rerun view after waiting."
            + "\n\n"
            + typed_marker(run)
        ),
        "ap_id": "auto",
    }
    reply = _reply(await wf.call("anchor", "point.capture", params))
    handle = (reply.get("detail") or {}).get("ap_id") or reply.get("ap_id")
    if not handle:
        raise RuntimeError("Capture returned no AP-ID.")
    return str(handle)


async def complete_markers(
    cache,
    run: dict[str, Any],
    *,
    witness: Mapping[str, Any] | None = None,
    wf=None,
    boom: Any = None,
    clock=None,
) -> None:
    if not run.get("markers"):
        return
    if wf is None:
        from oc_view import Workflowy

        async with Workflowy(lightweight=True) as client:
            await complete_markers(cache, run, witness=witness, wf=client, boom=boom, clock=clock)
            return
    warnings: list[str] = []
    for marker in run.get("markers") or []:
        try:
            _reply(await wf.call("node", "complete", {"node_handle": marker}))
        except Exception as error:
            warnings.append(
                f"Wait marker {marker} completion unconfirmed ({error}); local account readiness is unchanged."
            )
    if warnings:
        warning_text = " ".join(warnings)
        run["warning"] = warning_text
        if witness is not None and run.get("state") not in TERMINAL:
            _stage(cache, run, witness=witness, clock=clock, boom=boom, warning=warning_text)


async def _verified(wf, handle: str, record: Mapping[str, Any], folder: str | Path) -> bool:
    from oc_view_cache import ANSWER_SEPARATOR

    target_dir = Path(folder)
    target_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = target_dir / f"answer-node-{uuid.uuid4().hex}.md"
    try:
        _reply(await wf.call("node", "read", {"node_handle": handle, "output_file": str(path)}))
        return path.read_bytes().decode("utf-8").endswith(ANSWER_SEPARATOR + record["answer"])
    finally:
        path.unlink(missing_ok=True)


# @beacon[
#   id=oc-view-run@keep_answer,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Write or verify one Q&A answer node under each requested parent via anchor.point.capture (ap_id auto), recording created handles in the slim question record and returning per-parent outcome lines.,
# ]
async def keep_answer(
    cache,
    record_id: str,
    parents: Sequence[str],
    *,
    wf,
    folder: str | Path | None = None,
    room: Any = None,
) -> list[dict[str, Any]]:
    from oc_view_cache import SCRATCH, answer_note, answer_title

    target_dir = Path(folder or Path(getattr(cache, "scratch", SCRATCH)) / "answer-nodes")
    rows: list[dict[str, Any]] = []
    with cache.lock("answer-" + record_id):
        record = cache.load_question(record_id)
        if record is None:
            return [
                {
                    "parent": parent,
                    "ap": None,
                    "ok": False,
                    "line": f"⚠️ No stored answer for run {record_id}: no answer node under {parent}.",
                }
                for parent in parents
            ]
        program = (_program_meta(cache, room=room) or {}).get("handle") or record.get("program")
        for parent in dict.fromkeys(parents):
            known = next(
                (
                    row
                    for row in record["nodes"]
                    if isinstance(row, dict) and _normal(row.get("parent") or "") == _normal(parent) and row.get("ap")
                ),
                None,
            )
            handle = (known or {}).get("ap")
            written = False
            try:
                if handle is None:
                    reply = _reply(
                        await wf.call(
                            "anchor",
                            "point.capture",
                            {
                                "parent_handle": parent,
                                "name": answer_title(record),
                                "content": answer_note(record, program),
                                "ap_id": "auto",
                            },
                        )
                    )
                    handle = (reply.get("detail") or {}).get("ap_id") or reply.get("ap_id")
                    if not handle:
                        raise RuntimeError("the capture returned no AP-ID")
                    written = True
                    record = cache.load_question(record_id) or record
                    record["nodes"] = [*record["nodes"], {"parent": parent, "ap": handle}]
                    cache.save_question(record)
                ok = await _verified(wf, str(handle), record, target_dir)
                line = (
                    f"🧾 Answer {handle} under {parent}"
                    if ok
                    else f"⚠️ The answer node {handle} under {parent} "
                    + ("was written, but its note does not match " if written else "no longer matches ")
                    + f"the stored answer byte for byte; it was not rewritten (oc.sh view --answer {record_id} "
                    + "reads the stored answer)."
                )
            except Exception as error:
                ok = False
                line = (
                    "⚠️ The answer node "
                    + (f"{handle} " if handle else "")
                    + f"under {parent} was not "
                    + ("verified" if handle else "written")
                    + f" ({_brief_error(error)}); the answer itself is stored: oc.sh view --answer {record_id}"
                )
            rows.append({"parent": parent, "ap": handle, "ok": ok, "line": line})
    return rows


def _brief_error(error: BaseException) -> str:
    text = " ".join((str(error) or type(error).__name__).split())
    return text[:200] + ("…" if len(text) > 200 else "")


def keep_lines(cache, record_id: str, parents: Sequence[str], *, writer=None, room: Any = None) -> list[dict[str, Any]]:
    async def write():
        from oc_view import Workflowy

        async with Workflowy(lightweight=True) as wf:
            return await keep_answer(cache, record_id, parents, wf=wf, room=room)

    try:
        return (writer or (lambda: asyncio.run(write())))()
    except Exception as error:
        return [
            {
                "parent": parent,
                "ap": None,
                "ok": False,
                "line": (
                    f"⚠️ The answer node under {parent} was not written ({_brief_error(error)}); the answer "
                    f"itself is stored: oc.sh view --answer {record_id}"
                ),
            }
            for parent in parents
        ]


async def _answer_nodes(
    cache,
    run: dict[str, Any],
    wf,
    *,
    witness: Mapping[str, Any] | None = None,
    only_new: bool = False,
    record: str | None = None,
    room: Any = None,
    boom: Any = None,
    clock=None,
) -> list[dict[str, Any]]:
    latest = _run_get(cache, run["runId"], room=room) or run
    parents = list(latest.get("keepUnder") or []) or ([latest["answerSocket"]] if latest.get("answerSocket") else [])
    rec_id = record or _record_id(latest)
    if only_new:
        known = {
            _normal(row.get("parent") or "")
            for row in (cache.load_question(rec_id) or {}).get("nodes") or []
            if isinstance(row, dict)
        }
        parents = [parent for parent in parents if _normal(parent) not in known]
    if not parents:
        return []
    rows = await keep_answer(cache, rec_id, parents, wf=wf, folder=Path(run["scratch"]) / "answer-nodes", room=room)
    failed = [row["line"] for row in rows if not row["ok"]]
    answer_nodes = [
        *(latest.get("answerNodes") or [] if only_new else []),
        *({k: row[k] for k in ("parent", "ap", "ok")} for row in rows),
    ]
    run["answerNodes"] = answer_nodes
    if failed:
        run["warning"] = " ".join(failed)
    if witness is not None and latest.get("state") not in TERMINAL:
        _stage(
            cache,
            run,
            witness=witness,
            clock=clock,
            boom=boom,
            answerNodes=answer_nodes,
            **({"warning": " ".join(failed)} if failed else {}),
        )
    return rows


READ_RETRIES_KEPT = 50


def _watch_replies(wf, cache, run: dict[str, Any], *, witness: Mapping[str, Any], clock=None, boom: Any = None):
    def record(event):
        _stage(
            cache,
            run,
            witness=witness,
            clock=clock,
            boom=boom,
            readRetries=[*(run.get("readRetries") or []), dict(event)][-READ_RETRIES_KEPT:],
        )

    if hasattr(wf, "on_lost_reply"):
        wf.on_lost_reply = record
    return wf


def _actual_tokens(account: Mapping[str, Any] | None) -> int | None:
    usage = (account or {}).get("usage") or {}
    values = [usage.get(k) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")]
    return sum(v for v in values if isinstance(v, int)) if any(isinstance(v, int) for v in values) else None


def _entry_after(run: Mapping[str, Any], account: dict, bundle: dict) -> dict[str, Any]:
    """Publication metadata from this generation, never a previous answer or packet lineage."""
    build = {
        "route": run.get("route"),
        "kind": run["kind"],
        "request": run.get("mode"),
        "reason": run.get("reason"),
        "promptEstimatedTokens": run.get("estimatedTokens"),
        "actualTokens": _actual_tokens(account),
        "runId": run["runId"],
    }
    if isinstance(run.get("tools"), dict):
        build["tools"] = dict(run["tools"])
    if isinstance(account.get("answerer"), dict):
        build["answerer"] = account["answerer"]
    return {
        "program": run["program"],
        "hint": run.get("hint"),
        "mode": run["mode"],
        "account": account,
        "configuration": run["configuration"],
        "coverage": bundle.get("coverage"),
        "build": build,
        "record": run["runId"] if run.get("hint") else None,
        "asker": run.get("asker"),
        "promptAuthor": bool(run.get("promptAuthor")) and not run.get("humanJoined"),
        "attempt": {
            "state": "ready",
            "at": account.get("at"),
            "runId": run["runId"],
            "nextAutomaticAt": None,
            "error": None,
        },
    }


def _entry_detail(entry: Mapping[str, Any]) -> dict[str, Any]:
    account = dict(entry.get("account") or {})
    account.pop("text", None)
    patch: dict[str, Any] = {"account_meta": account}
    for name in (
        "build",
        "configuration",
        "asker",
        "promptAuthor",
        "mode",
        "hint",
    ):
        if name in entry:
            patch[name] = entry[name]
    return patch


# @beacon[
#   id=oc-view-run@_members_now,
#   slice_labels=opc-room-api,opc-boom,
#   kind=ast,
#   comment=Refresh selected boom members strictly from Room.session(sid, live=False), propagating Room errors visibly and showing 'not recorded' for absent sessions.,
# ]
def _members_now(members: Sequence[Mapping[str, Any]] | None, *, room: Any = None) -> list[dict[str, Any]]:
    """Refresh Boom member rows strictly via Room.session(sid) with zero swallows."""
    out = [dict(member) for member in members or [] if isinstance(member, Mapping)]
    if not out:
        return out
    with _room(room) as active_room:
        for member in out:
            sid = str(member.get("id") or "").strip()
            if not sid:
                member["status"] = "not recorded"
                continue
            answer = active_room.session(sid, live=False)
            code, msg = _room_error(answer)
            if code == "not_found":
                member["status"] = "not recorded"
                continue
            if code is not None:
                raise RuntimeError(f"Room.session({sid}): {code}: {msg}")
            data = answer.get("data") if isinstance(answer.get("data"), Mapping) else {}
            shows = str(data.get("shows") or "").strip()
            member["status"] = shows or "not recorded"
    return out


async def _generation_marker(
    cache,
    run: dict[str, Any],
    wf,
    *,
    witness: Mapping[str, Any],
    clock=None,
    boom: Any = None,
    room: Any = None,
) -> None:
    if not run.get("json") and not run.get("markers") and wf is not None:
        with cache.lock("marker-" + run["runId"]):
            latest = _run_get(cache, run["runId"], room=room) or run
            if not latest.get("markers"):
                handle = await _capture(wf, run, room=room)
                _stage(cache, run, witness=witness, clock=clock, boom=boom, markers=[handle])


# @beacon[
#   id=oc-view-run@tool_generation,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Collect one fresh whole question packet and exact TOC, reference and saved-Q&A locators, then run one answerer with its own tools; no selector, prior-answer merge, gatherer or model trim intervenes.,
# ]
async def _tool_generation(
    cache,
    run: dict[str, Any],
    wf,
    *,
    witness: Mapping[str, Any],
    gather,
    answerer,
    sources,
    current_reader,
    clock,
    boom: Any = None,
    room: Any = None,
):
    from oc_view_answer import answer, run_asker
    from oc_view_cache import opus_tokens, tool_numbers
    from oc_view_story import packet_toc
    from oc_view_summary import coverage_text, question_head
    from published_source import stable_entry
    import shlex

    scratch = Path(run["scratch"])
    run["tools"] = run.get("tools") or tool_numbers(None)
    _stage(cache, run, witness=witness, clock=clock, boom=boom, state="gathering", kind="full", route="direct")
    if not isinstance(run.get("asker"), dict) and str(run.get("hint") or "").strip():
        _stage(
            cache,
            run,
            witness=witness,
            clock=clock,
            boom=boom,
            asker=await asyncio.to_thread(asker_of, cache, run, room=room),
        )
    agent = run_asker(run)
    current = current_reader(_row(run["row"]))
    if asyncio.iscoroutine(current):
        current = await current
    packet = await gather(
        run["target"], wf=wf, card=run["row"].get("card"), sessions=run["row"].get("members"),
        current=current, earlier_records=True, room=room, soft_target=None,
    )
    packet_path, toc_path = scratch / "deterministic-packet.txt", scratch / "packet-toc.md"
    text = packet["text"].replace("\r\n", "\n").replace("\r", "\n")
    packet_path.write_text(text, encoding="utf-8", newline="\n")
    toc = packet_toc(packet, text=text, path=str(packet_path), toc_path=str(toc_path))
    toc_path.write_text(toc["text"], encoding="utf-8", newline="\n")
    if sources is None:
        from oc_view_sources import other_sources as sources
    index = await sources(
        packet, wf=wf, members=_members_now(run["row"].get("members"), room=room), packet_path=str(packet_path),
        room=room,
    )
    references = index.get("references") if isinstance(index.get("references"), dict) else {}
    (scratch / "references.md").write_text(references.get("text") or "", encoding="utf-8", newline="\n")
    (scratch / "other-sources.md").write_text(index["text"], encoding="utf-8", newline="\n")
    launcher = shlex.quote(str(stable_entry("scripts/oc.sh", origin=__file__)))
    history = [
        f"- {record.get('question')} · answered {record.get('answeredAt')} · "
        f"bash {launcher} view --answer {shlex.quote(record['runId'])}"
        for record in cache.questions(limit=10)
    ]
    prompt = "\n\n".join(part for part in (
        f"# Program {run['target']} · {run.get('title') or ''}",
        "## Orientation frame\n" + str(packet.get("orientation") or ""),
        references.get("text") or "", index["text"],
        f"## Complete packet and exact table of contents\nPacket: {packet_path}\nTOC: {toc_path}\n"
        "Choose the relevant records with your own tools. The packet is not truncated to the answerer size preference.\n"
        + toc["inline"],
        "## Source coverage\n" + coverage_text(packet.get("coverage")) + "\n"
        + "\n".join(packet.get("qualifications") or []),
        f"## Saved question history\nRecent permanent answers:\n" + ("\n".join(history) or "- None recorded") + "\n"
        + f"Older answers: bash {launcher} view {shlex.quote(run['target'])} --asked --all\n"
        + f"Read an exact answer: bash {launcher} view --answer RUN",
        question_head("##", agent) + "\n" + json.dumps(run["hint"], ensure_ascii=True),
    ) if part)
    (scratch / "prompt.txt").write_text(prompt, encoding="utf-8", newline="\n")
    _stage(cache, run, witness=witness, clock=clock, boom=boom, state="rendering",
           packetPath=str(packet_path), packetTocPath=str(toc_path))
    await _generation_marker(cache, run, wf, witness=witness, clock=clock, boom=boom, room=room)
    if not run.get("answerParent") and wf is not None:
        _stage(cache, run, witness=witness, clock=clock, boom=boom,
               answerParent=await result_parent(wf, run, room=room))

    async def progress(**changes):
        _progress(cache, run, witness=witness, clock=clock, boom=boom, **changes)

    _stage(
        cache,
        run,
        witness=witness,
        clock=clock,
        boom=boom,
        state="summarizing",
        promptCharacters=len(prompt),
        promptBytes=len(prompt.encode("utf-8")),
        estimatedTokens=opus_tokens(prompt),
    )
    account = await (answerer or answer)(run, prompt, wf=wf, progress=progress, room=room)
    if account.get("status") != "ready" or not str(account.get("text") or "").strip():
        raise RuntimeError(account.get("error") or "The answering agent returned no useful text.")
    account["runId"] = run["runId"]
    return account, packet, packet


# @beacon[
#   id=oc_view_run@publish_claimed_run,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Publish only the claimed run's retained account and coverage: fsync its immutable body and exact per-run question, then commit through Boom.publish_account under the same own-PID fence; recovery never replays generation.,
# ]
async def publish_claimed_run(
    run_id: str,
    witness: Mapping[str, Any],
    *,
    cache=None,
    root: Path | str | None = None,
    scratch: Path | str | None = None,
    wf=None,
    clock=time.time,
    boom: Any = None,
    room: Any = None,
    run: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Publish one claimed run's committed generation draft strictly under the caller's PID witness."""
    from oc_view_cache import Cache, ROOT, SCRATCH, effective_hint, is_partial, question_record

    checked_witness = _require_witness(witness)
    loaded = run if run is not None else _read_run_view(cache, run_id, room=room, boom=boom)
    if not loaded:
        raise RuntimeError(f"boom_run_not_found: {run_id}")
    if cache is None:
        cache = Cache(
            loaded.get("program") or "programless",
            root=Path(root or ROOT),
            scratch=Path(scratch or SCRATCH),
        )
    draft = _draft(loaded)
    account = draft.get("account") if isinstance(draft, dict) else None
    if not isinstance(account, dict) or not isinstance(account.get("text"), str):
        with _boom(clock=clock, existing=boom) as authority:
            _call_fenced(
                authority,
                "fail_run",
                run_id,
                witness=checked_witness,
                failed_stage="publication",
                error_code="generation_blob_missing",
                error_detail="Retained generation draft missing or SHA-256 mismatch.",
                set_cooldown=True,
                now=clock(),
            )
        if wf is not None:
            await complete_markers(cache, loaded, witness=checked_witness, wf=wf, boom=boom, clock=clock)
        return _read_run_view(cache, run_id, room=room, boom=boom) or {**loaded, "state": "failed", "errorCode": "generation_blob_missing"}

    # Owner-fenced transition into state='publishing' (keeping publication_state='pending').
    # On recover_publish, Boom.claim_run has already committed state='publishing' under checked_witness.
    if loaded.get("state") != "publishing":
        _stage(cache, loaded, witness=checked_witness, clock=clock, boom=boom, state="publishing")

    bundle = draft.get("bundle") if isinstance(draft.get("bundle"), dict) else {}
    entry = _entry_after(loaded, account, bundle)
    question = effective_hint(loaded.get("hint")) is not None and not loaded.get("is_standing")
    record_id: str | None = None
    if question:
        record = question_record(
            record=loaded["runId"],
            program=loaded["program"],
            key=loaded["key"],
            question=effective_hint(loaded.get("hint")),
            answer=account["text"],
            asked_at=loaded.get("startedAt"),
            answered_at=account.get("at"),
            asker=loaded.get("asker"),
            partial=is_partial(account),
        )
        existing_q = cache.load_question(record["runId"])
        if existing_q and existing_q.get("answer") == record["answer"]:
            record["nodes"] = existing_q.get("nodes") or []
        cache.save_question(record)
        record_id = record["runId"]

    body_path, body_sha256 = cache.write_body_blob(run_id, account["text"])
    coverage = bundle.get("coverage") if isinstance(bundle.get("coverage"), dict) else {}
    with _boom(clock=clock, existing=boom) as authority:
        published = _call_fenced(
            authority,
            "publish_account",
            run_id,
            witness=checked_witness,
            body_path=body_path,
            body_sha256=body_sha256,
            published_model=account.get("model"),
            published_effort=account.get("effort"),
            published_policy=(loaded.get("configuration") or {}).get("policy"),
            published_seconds=account.get("seconds"),
            coverage_status=(coverage.get("status") if coverage.get("status") in ("complete", "partial") else "unknown"),
            is_partial=is_partial(account),
            coverage_detail=coverage or None,
            record_id=record_id,
            account_detail_patch=_entry_detail(entry),
            now=clock(),
        )
    run_scratch = Path(loaded.get("scratch") or (Path(scratch or SCRATCH) / run_id))
    if isinstance(published, Mapping) and published.get("publication_state") == "superseded":
        shutil.rmtree(run_scratch, ignore_errors=True)
        return _read_run_view(cache, run_id, room=room, boom=boom) or {**loaded, "publicationState": "superseded"}
    loaded.update(
        state="ready",
        localPublished=True,
        publicationState="published",
        finishedAt=clock(),
        error=None,
        nextAutomaticAt=None,
    )
    if question and wf is not None:
        await _answer_nodes(cache, loaded, wf, witness=None, room=room, boom=boom, clock=clock)
    if wf is not None:
        await complete_markers(cache, loaded, witness=None, wf=wf, boom=boom, clock=clock)
    shutil.rmtree(run_scratch, ignore_errors=True)
    latest = _read_run_view(cache, run_id, room=room, boom=boom) or loaded
    if loaded.get("warning"):
        latest["warning"] = loaded["warning"]
    return latest


# @beacon[
#   id=oc_view_run@execute_claimed_run,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Execute one claimed full build under its own witness: collect fresh deterministic evidence, call the real shared standing writer once with job intent or one question answerer, fsync account/coverage and publish under the existing fence; retained generation is publication only.,
# ]
async def execute_claimed_run(
    run_id: str,
    witness: Mapping[str, Any],
    *,
    cache=None,
    root: Path | str | None = None,
    scratch: Path | str | None = None,
    wf=None,
    gather=None,
    clock=time.time,
    answerer=None,
    sources=None,
    current_reader=None,
    prompt_builder=None,
    boom: Any = None,
    room: Any = None,
    run: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Execute one already-claimed Boom run in-process strictly under the claimer's own PID witness."""
    from oc_view_cache import (
        ROOT,
        SCRATCH,
        Cache,
        effective_hint,
        opus_tokens,
    )
    from oc_view_summary import build_prompt, summarize_one

    checked_witness = _require_witness(witness)
    run = run if run is not None else _read_run_view(cache, run_id, room=room, boom=boom)
    if not run:
        raise RuntimeError(f"boom_run_not_found: {run_id}")
    if run.get("state") in TERMINAL:
        return run
    if cache is None:
        cache = Cache(
            run.get("program") or "programless",
            root=Path(root or ROOT),
            scratch=Path(scratch or SCRATCH),
        )
    run_scratch = Path(run.get("scratch") or (Path(getattr(cache, "scratch", SCRATCH)) / run_id))
    run_scratch.mkdir(parents=True, exist_ok=True, mode=0o700)
    run["scratch"] = str(run_scratch)

    async def _run_with_client(active_wf) -> dict[str, Any]:
        watched_wf = _watch_replies(active_wf, cache, run, witness=checked_witness, clock=clock, boom=boom) if active_wf is not None else None
        _stage(cache, run, witness=checked_witness, clock=clock, boom=boom, scratch=str(run_scratch))
        tool = not run["is_standing"]
        has_committed_generation = (
            run.get("writerState") == "completed"
            or run.get("writer_state") == "completed"
            or bool(run.get("generation_sha256"))
            or bool(run.get("generation_path"))
        )
        if has_committed_generation:
            return await publish_claimed_run(
                run_id,
                checked_witness,
                cache=cache,
                root=root,
                scratch=run_scratch,
                wf=watched_wf,
                clock=clock,
                boom=boom,
                room=room,
                run=run,
            )
        if run.get("state") == "summarizing" and not tool:
            raise RuntimeError(
                "The owner stopped during the sealed call and no result was retained. "
                "The original call was not replayed; its outcome is unobservable."
            )
        if gather is None:
            from oc_view_story import gather_program as gather_fn
        else:
            gather_fn = gather
        if current_reader is None:
            from oc_view_story import current_material as read_current
        else:
            read_current = current_reader
        prompt_fn = prompt_builder or build_prompt

        if tool:
            generated = await _tool_generation(
                cache,
                run,
                watched_wf,
                witness=checked_witness,
                gather=gather_fn,
                answerer=answerer,
                sources=sources,
                current_reader=read_current,
                clock=clock,
                boom=boom,
                room=room,
            )
            if generated is None:
                return _run_get(cache, run_id, room=room) or run
            account, bundle, packet = generated
        elif effective_hint(run.get("hint")) is not None:
            raise RuntimeError(
                "A question is answered in tool mode now; this sealed question build was not started. "
                "Ask it again: the same command makes it a tool question."
            )
        else:
            _stage(cache, run, witness=checked_witness, clock=clock, boom=boom, state="gathering")
            row_obj = _row(run["row"])
            current = read_current(row_obj)
            if asyncio.iscoroutine(current):
                current = await current
            packet = await gather_fn(
                run["target"], wf=watched_wf, card=run["row"].get("card"),
                sessions=run["row"].get("members"), current=current, earlier_records=True, room=room,
            )
            await _generation_marker(cache, run, watched_wf, witness=checked_witness, clock=clock, boom=boom, room=room)
            bundle = packet
            _stage(cache, run, witness=checked_witness, clock=clock, boom=boom,
                   state="rendering", kind="full", route="direct")
            prompt = prompt_fn(
                packet, card=run["row"].get("card"), current=current,
                now=clock(), state=run["row"].get("state"),
            )
            (run_scratch / "prompt.txt").write_text(prompt, encoding="utf-8", newline="\n")
            _stage(
                cache,
                run,
                witness=checked_witness,
                clock=clock,
                boom=boom,
                state="summarizing",
                writer_state="running",
                attempt_key=f"boom:{run_id}:write:1",
                promptCharacters=len(prompt),
                promptBytes=len(prompt.encode("utf-8")),
                estimatedTokens=opus_tokens(prompt),
            )

            account = await asyncio.to_thread(
                summarize_one, prompt, run["configuration"]["model"], run["configuration"]["effort"],
                attested_job_start=True,
            )
            if account.get("status") != "ready" or not str(account.get("text") or "").strip():
                error_code = account.get("error_code") or "writer_failed"
                error_detail = account.get("error") or "The account writer returned no useful text."
                with _boom(clock=clock, existing=boom) as authority:
                    _call_fenced(
                        authority,
                        "fail_run",
                        run_id,
                        witness=checked_witness,
                        failed_stage="writer",
                        error_code=error_code,
                        error_detail=error_detail,
                        set_cooldown=True,
                        quota_refused=bool(account.get("quota_refused")),
                        now=clock(),
                    )
                await complete_markers(cache, run, witness=checked_witness, wf=watched_wf, boom=boom, clock=clock)
                shutil.rmtree(run_scratch, ignore_errors=True)
                return _run_get(cache, run_id, room=room) or run
            account["runId"] = run_id

        question = effective_hint(run.get("hint")) is not None
        if question and not isinstance(run.get("asker"), dict):
            _stage(
                cache,
                run,
                witness=checked_witness,
                clock=clock,
                boom=boom,
                asker=await asyncio.to_thread(asker_of, cache, run, room=room),
            )
        draft_path, draft_sha = _write_draft(
            run_scratch,
            account,
            bundle,
        )
        _stage(
            cache,
            run,
            witness=checked_witness,
            clock=clock,
            boom=boom,
            state="generated",
            writer_state="completed",
            writer_kind=("tool_answerer" if tool else account["writer_kind"]),
            writer_model=account.get("model"),
            writer_effort=account.get("effort"),
            writer_seconds=account.get("seconds"),
            actual_tokens=_actual_tokens(account),
            writer_completed_at=clock(),
            generation_path=draft_path,
            generation_sha256=draft_sha,
            usage={
                **(run.get("usage") or {}),
                ("answerer" if tool else "sealed"): {
                    "usage": account.get("usage") or {},
                    "model": account.get("model"),
                    "effort": account.get("effort"),
                    "account": account.get("account"),
                    "seconds": account.get("seconds"),
                },
            },
        )
        return await publish_claimed_run(
            run_id,
            checked_witness,
            cache=cache,
            root=root,
            scratch=run_scratch,
            wf=watched_wf,
            clock=clock,
            boom=boom,
            room=room,
            run=run,
        )

    try:
        if wf is None:
            from oc_seal import SealClient

            async with SealClient() as client:
                return await _run_with_client(client)
        return await _run_with_client(wf)
    except OwnerLostError:
        raise
    except Exception as error:
        if _is_wake_signal_error(error):
            raise
        stage, code = _failure_stage(run)
        with _boom(clock=clock, existing=boom) as authority:
            _call_fenced(
                authority,
                "fail_run",
                run_id,
                witness=checked_witness,
                failed_stage=stage,
                error_code=code,
                error_detail=str(error),
                set_cooldown=True,
                quota_refused=bool(run.get("quotaRefused")),
                now=clock(),
            )
        if wf is not None:
            await complete_markers(cache, run, witness=None, wf=wf, boom=boom, clock=clock)
        return _read_run_view(cache, run_id, room=room, boom=boom) or {**run, "state": "failed", "error": str(error), "errorCode": code}


# @beacon[
#   id=oc-view-run@claim_and_run,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Claim one recorded run with this process's own witness, then carry retained inputs to the full-build executor or publication-only recovery; preserve claim refusals, owner-loss outcomes and honest exit status without restoring cut hooks.,
# ]
def claim_and_run(
    run_id: str,
    *,
    cache=None,
    root: Path | str | None = None,
    scratch: Path | str | None = None,
    publish_only: bool = False,
    wf=None,
    gather=None,
    answerer=None,
    sources=None,
    current_reader=None,
    prompt_builder=None,
    clock=time.time,
    boom: Any = None,
    room: Any = None,
    witness: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Claim one run under this process's own I-9 PID witness and execute or publish strictly on 'claimed'."""
    my_witness = owner_witness() if witness is None else _require_witness(witness)
    with _boom(clock=clock, existing=boom) as authority:
        claimed = authority.claim_run(run_id, my_witness)
    status = None
    form = None
    if isinstance(claimed, Mapping):
        status = claimed.get("status") or claimed.get("action")
        form = claimed.get("form") or claimed.get("claim_form") or claimed.get("mode")
        claimed_run = claimed.get("run") if isinstance(claimed.get("run"), Mapping) else None
    else:
        claimed_run = None
    if status in ("already_claimed", "not_claimable") or (
        status not in ("claimed", "recover_publish", "launching", "publishing")
        and not (isinstance(claimed, Mapping) and claimed.get("claimed") is True)
    ):
        reason = str(status or "not_claimable")
        return {"status": reason, "exit_code": 0, "run": _run_view(claimed_run) if claimed_run else None}
    is_recover_publish = (
        publish_only
        or status in ("recover_publish", "publishing")
        or form == "recover_publish"
        or (isinstance(claimed_run, Mapping) and claimed_run.get("state") == "publishing")
    )
    claimed_view = _run_view(claimed_run) if claimed_run else None
    try:
        if is_recover_publish:
            outcome = asyncio.run(
                publish_claimed_run(
                    run_id,
                    my_witness,
                    cache=cache,
                    root=root,
                    scratch=scratch,
                    wf=wf,
                    clock=clock,
                    boom=boom,
                    room=room,
                    run=claimed_view,
                )
            )
        else:
            outcome = asyncio.run(
                execute_claimed_run(
                    run_id,
                    my_witness,
                    cache=cache,
                    root=root,
                    scratch=scratch,
                    wf=wf,
                    gather=gather,
                    clock=clock,
                    answerer=answerer,
                    sources=sources,
                    current_reader=current_reader,
                    prompt_builder=prompt_builder,
                    boom=boom,
                    room=room,
                    run=claimed_view,
                )
            )
    except OwnerLostError as lost:
        return {"status": lost.code, "exit_code": 0, "message": str(lost), "run": None}
    exit_code = 0 if isinstance(outcome, Mapping) and outcome.get("state") == "ready" else 1
    return {"status": "claimed", "form": "recover_publish" if is_recover_publish else "execute", "exit_code": exit_code, "run": outcome}


def find_run(run_id: str, *, root: Path | str | None = None, program: str | None = None, room: Any = None):
    """Read one Boom run strictly through Room.boom_run; fail visibly on store/Room error (zero swallows)."""
    del root
    with _room(room) as active_room:
        answer = active_room.boom_run(run_id)
        if (
            isinstance(answer, Mapping)
            and (answer.get("error") or {}).get("code") == "unknown_coverage"
            and active_room.store.reader_stale_error is not None
        ):
            raise active_room.store.reader_stale_error
    code, msg = _room_error(answer)
    if code == "not_found":
        return None
    if code is not None:
        raise RuntimeError(f"Room.boom_run({run_id}): {code}: {msg}")
    data = answer.get("data") if isinstance(answer.get("data"), Mapping) else {}
    if program and data.get("program_uuid") != program:
        return None
    return _run_view(data)


def _cap_line(more: int, *, flag: str = "--all", noun: str = "older") -> str:
    return f"+{more} more {noun} · {flag}"


ANSWER_GUARD_LINES, ANSWER_HEAD_LINES, ANSWER_TAIL_LINES = 400, 250, 100


# @beacon[
#   id=oc-view-run@show_asked,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=List stored Boom questions for one program resolved strictly through Room.resolve_boom_program, failing visibly on Room/store errors with zero Workflowy fallback.,
# ]
def show_asked(
    handle: str,
    *,
    since: float | None = None,
    limit: int | None = None,
    json_mode: bool = False,
    root: Path | str | None = None,
    room: Any = None,
) -> int:
    from oc_view_cache import ASKED_LIMIT, Cache, ROOT, asked_row
    from oc_view_research import ScopeError

    resolved_root = Path(root or ROOT)
    try:
        program = canonical_program(handle, root=resolved_root, room=room)
    except ScopeError as error:
        print(f"No question history for {handle}: {error}", file=sys.stderr if json_mode else sys.stdout)
        return 1
    rows = Cache(program, root=resolved_root).questions(since=since)
    cap = ASKED_LIMIT if limit is None else limit
    shown = rows[:cap] if cap else rows
    if json_mode:
        print(json.dumps([{k: v for k, v in row.items() if k != "answer"} for row in shown], ensure_ascii=False))
        return 0
    if not rows:
        print(f"No stored questions about {handle}" + (" in that window." if since is not None else "."))
        return 0
    print(
        f"{len(rows)} stored question{'' if len(rows) == 1 else 's'} about {handle}, newest first"
        + (f" (the newest {len(shown)})" if len(shown) < len(rows) else "")
        + ":"
    )
    for row in shown:
        print(asked_row(row))
    if len(shown) < len(rows):
        print(_cap_line(len(rows) - len(shown), flag="--all", noun="older"))
    return 0


# @beacon[
#   id=oc-view-run@show_answer,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Read one verified Boom answer strictly through Room.boom_answer with off-snapshot SHA-256 verification and visible store/content error propagation; the retained pending-run hint supplies the required --wait operand.,
# ]
def show_answer(
    run_id: str,
    *,
    program: str | None = None,
    keep_under: Sequence[str] | None = None,
    json_mode: bool = False,
    root: Path | str | None = None,
    keeper=None,
    room: Any = None,
) -> int:
    from engine.prog.boom import BoomAnswerError
    from engine.store import StaleBuildError, StoreError
    from oc_view_cache import Cache, ROOT, answer_header, answer_size

    resolved_root = Path(root or ROOT)
    try:
        with _room(room) as active_room:
            result = active_room.boom_answer(program, run_id, root=resolved_root)
            receipt = (
                active_room.boom_run(run_id)
                if (result.get("error") or {}).get("code") == "boom_answer_not_found"
                else None
            )
            for answer in (result, receipt or {}):
                if (
                    isinstance(answer, Mapping)
                    and (answer.get("error") or {}).get("code") == "unknown_coverage"
            and active_room.store.reader_stale_error is not None
                ):
                    raise active_room.store.reader_stale_error
    except StaleBuildError:
        raise
    except (StoreError, sqlite3.Error, OSError) as error:
        raise BoomAnswerError("store_unavailable", str(error)) from error
    if not result.get("ok"):
        error = result.get("error") or {}
        code, message = error.get("code"), error.get("message") or "The Boom answer could not be read."
        if code != "boom_answer_not_found":
            raise BoomAnswerError(code or "store_unavailable", message)
        receipt_error = (receipt or {}).get("error") or {}
        if receipt_error and receipt_error.get("code") != "not_found":
            raise BoomAnswerError("store_unavailable", receipt_error.get("message") or "The Boom run could not be read.")
        run = (receipt or {}).get("data") or {}
        why = (
            f"its build is {run.get('state')}: oc.sh view --wait-on {run_id} --wait 3000"
            if run and run.get("state") not in TERMINAL
            else f"its build is {run.get('state')}"
            if run and run.get("state") in ("failed", "cancelled")
            else "no question history holds that run id"
        )
        print(f"No stored answer for run {run_id}: {why}.", file=sys.stderr if json_mode else sys.stdout)
        return 1
    verified = result["data"]
    record = verified.get("record")
    if record is None:
        if json_mode:
            print(json.dumps(verified, ensure_ascii=False))
        else:
            print(verified["text"])
        return 0
    cache = Cache(verified["program_uuid"], root=resolved_root)
    effective_id = verified["effective_record_id"]
    kept = (keeper or keep_lines)(cache, effective_id, list(keep_under), room=room) if keep_under else []
    if keep_under:
        record = cache.load_question(effective_id)
        if record is None:
            raise BoomAnswerError("blob_missing", f"The stored question disappeared while keeping {effective_id}.")
    if json_mode:
        print(json.dumps({**record, **({"kept": kept} if keep_under else {})}, ensure_ascii=False))
        return 0
    handle = verified["program"] or record.get("program")
    nodes = [row["ap"] for row in record.get("nodes") or [] if isinstance(row, dict) and row.get("ap")]
    print(
        answer_header(record, handle)
        + f" · {answer_size(record.get('size') or len(record['answer']))} characters"
        + (" · partial" if record.get("partial") else "")
        + (" · node " + ", ".join(nodes) if nodes else "")
    )
    print("\nQuestion:\n" + record["question"] + "\n\nAnswer:")
    lines = record["answer"].split("\n")
    if len(lines) > ANSWER_GUARD_LINES:
        where = (
            f"node {nodes[0]} (node.read with start_line/end_line), or " if nodes else ""
        ) + f'the "answer" field of {cache.question_path(record["runId"])}'
        lines = [
            *lines[:ANSWER_HEAD_LINES],
            f"… [lines {ANSWER_HEAD_LINES + 1}–{len(lines) - ANSWER_TAIL_LINES} of {len(lines)} elided: the whole "
            f"answer is {where}] …",
            *lines[-ANSWER_TAIL_LINES:],
        ]
    print("\n".join(lines))
    for row in kept:
        print(row["line"])
    return 0


# @beacon[
#   id=oc_view_run@await_boom_runs,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Delegates Boom waiting directly to Unit 2 Room.await_boom_runs(run_ids) with zero store-file paths, zero sleep/polling, and zero wall-clock deadline; exits on TERMINAL_STATES (ready, failed, cancelled) and propagates missing-run, watch, and store errors loudly.,
# ]
def await_boom_runs(
    pending: Sequence[Any],
    *,
    root: Path | str | None = None,
    room: Any = None,
) -> dict[str, dict[str, Any]]:
    """Wait for Boom runs strictly via Unit 2 Room.await_boom_runs(run_ids) (zero sleep, zero deadline)."""
    del root
    run_ids: list[str] = []
    for item in pending or ():
        if isinstance(item, (tuple, list)) and len(item) >= 2:
            rid = str(item[1]).strip()
        else:
            rid = str(item).strip()
        if rid:
            run_ids.append(rid)
    ordered = list(dict.fromkeys(run_ids))
    if not ordered:
        return {}
    with _room(room) as active_room:
        finished = active_room.await_boom_runs(ordered)
    if not isinstance(finished, Mapping):
        raise RuntimeError(f"Room.await_boom_runs returned unexpected payload: {type(finished).__name__}")
    return {
        str(rid): (_run_view(row) if isinstance(row, Mapping) else row)
        for rid, row in finished.items()
    }


# @beacon[
#   id=oc-view-run@main,
#   slice_labels=opc-boom,opc-basic,
#   kind=ast,
#   comment=Service worker CLI for one recorded run or publication recovery under its own witness; no direct program build, queue producer or manifest-measure route remains.,
# ]
def main(argv: list[str] | None = None) -> int:
    """Claim a queued worker or publication recovery under this process's own witness."""
    from oc_view_cache import ROOT, SCRATCH

    parser = argparse.ArgumentParser(
        description="Boom service worker: claim and execute or recover publication under its own PID witness"
    )
    parser.add_argument("--run", required=True, help="run id to claim and execute or recover-publish in this process")
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--scratch", type=Path, default=SCRATCH)
    parser.add_argument(
        "--publish-only",
        action="store_true",
        help="claim recover_publish under this process's witness and publish retained generation",
    )
    args = parser.parse_args(argv)
    try:
        outcome = claim_and_run(
            args.run, root=args.root, scratch=args.scratch, publish_only=bool(args.publish_only),
        )
    except Exception as error:
        if _is_wake_signal_error(error):
            print(f"boom_wake_signal_failed: {error}", file=sys.stderr)
            return 1
        raise
    if outcome["status"] in ("already_claimed", "not_claimable", "owner_lost", "already_terminal"):
        print(f"{args.run}: {outcome['status']}")
        return 0
    return int(outcome["exit_code"])


if __name__ == "__main__":
    raise SystemExit(main())
