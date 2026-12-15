#!/usr/bin/env python3
"""Boom run execution, publication convergence, and Room-delegated waiting (Destination 2, U9-P1).

One execution and claim contract across synchronous CLI, queued work (--queue / App press), and
recover_publish:
  - Enqueuing writes a ``state = 'queued'`` row with null owner fields through ``Boom.enqueue_run``
    and spawns zero detached processes.
  - Worker execution (``oc.sh view_run --run <id>`` or synchronous CLI) claims its run inside the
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
import fcntl
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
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
    "gatherer_state": "gatherer_state",
    "gathererState": "gatherer_state",
    "gatherer_session": "gatherer_session",
    "sessionId": "gatherer_session",
    "gatherer_socket": "gatherer_socket",
    "gathererSocket": "gatherer_socket",
    "gatherer_completed_at": "gatherer_completed_at",
    "gathererCompletedAt": "gatherer_completed_at",
    "manifest_path": "manifest_path",
    "manifestPath": "manifest_path",
    "manifest_sha256": "manifest_sha256",
    "manifestSha256": "manifest_sha256",
    "manifest_bytes": "manifest_bytes",
    "manifestBytes": "manifest_bytes",
    "writer_kind": "writer_kind",
    "writerKind": "writer_kind",
    "writer_model": "writer_model",
    "writerModel": "writer_model",
    "writer_effort": "writer_effort",
    "writerEffort": "writer_effort",
    "writer_seconds": "writer_seconds",
    "writerSeconds": "writer_seconds",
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
    """Commit one owner-fenced run update through Boom.record_stage (attempt_key is a typed column)."""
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
    """Commit gatherer/answerer progress under the owner fence, recording manifest SHA-256 and attempt_key."""
    state = changes.pop("phase", None)
    path = changes.pop("manifestPath", None) or changes.pop("manifest_path", None)
    stage: dict[str, Any] = {}
    if path:
        target = Path(str(path))
        if target.is_file():
            data = target.read_bytes()
            stage.update(
                manifest_path=str(target),
                manifest_sha256=hashlib.sha256(data).hexdigest(),
                manifest_bytes=len(data),
                gatherer_state="completed",
                gatherer_completed_at=(clock() if callable(clock) else time.time()),
            )
    if changes.get("sessionId"):
        stage["gatherer_session"] = changes.pop("sessionId")
    if changes.get("gathererSocket"):
        stage["gatherer_socket"] = changes.pop("gathererSocket")
    if state:
        stage["state"] = state
    return _stage(cache, run, witness=witness, clock=clock, boom=boom, **stage, **changes)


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
    if (
        row.get("mode") == "tools"
        and row.get("config_model") == "tools"
        and row.get("config_effort") == "tools"
    ):
        configuration = {"mode": "tools", "policy": row.get("config_policy")}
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
            "regather": bool(detail.get("regather")),
            "reason": detail.get("reason"),
            "configuration": configuration,
            "is_standing": bool(row.get("is_standing")),
            "record_id": row.get("record_id"),
            "noGeneration": bool(row.get("no_generation")),
            "quotaRefused": bool(row.get("quota_refused")),
            "fullOwed": bool(row.get("full_owed") or detail.get("fullOwed")),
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
            "gathererState": row.get("gatherer_state"),
            "writerState": row.get("writer_state"),
            "sessionId": row.get("gatherer_session"),
            "manifestPath": row.get("manifest_path"),
            "gathererSocket": row.get("gatherer_socket"),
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
    """Read one Boom run via Room (or an injected Boom double when room is omitted)."""
    if room is not None or boom is None:
        return _run_get(cache, run_id, room=room)
    getter = getattr(boom, "get_run", None)
    if callable(getter):
        row = getter(run_id)
        return _run_view(row) if isinstance(row, Mapping) else None
    return _run_get(cache, run_id, room=None)


def _latest_run(cache, key: str | None = None, *, room: Any = None, boom: Any = None) -> dict[str, Any] | None:
    """The newest non-fixture run for the account via Room.boom_runs."""
    if room is None and boom is not None and not hasattr(boom, "store"):
        return None
    with _room(room) as active_room:
        answer = active_room.boom_runs(cache.program_uuid, limit=50)
    code, msg = _room_error(answer)
    if code == "not_found":
        return None
    if code is not None:
        raise RuntimeError(f"Room.boom_runs({cache.program_uuid}): {code}: {msg}")
    for row in answer.get("items") or ():
        if not isinstance(row, Mapping):
            continue
        if key is not None and row.get("account_key") != key:
            continue
        view = _run_view(row)
        if not view.get("fixture"):
            return view
    return None


def _account_entry(cache, key: str, *, store: Any = None) -> dict[str, Any] | None:
    """One internal cadence entry from Boom's fail-closed, off-lock body/cut read."""
    from engine.prog.boom import Boom
    from engine.store import Store

    with contextlib.nullcontext(store) if store is not None else Store.reader() as reader:
        row = Boom.read_account_entry(reader, cache.program_uuid, key, verify_blobs=True, root=cache.root)
    if row is None:
        return None
    raw_detail = row.get("detail_json")
    detail = json.loads(raw_detail) if raw_detail else {}
    if not isinstance(detail, dict):
        raise ValueError(f"prog_boom_accounts.detail_json is not a JSON object for {key!r}")
    entry: dict[str, Any] = {
        "program": row.get("program") or cache.program_uuid,
        "hint": row.get("hint"),
        "mode": detail.get("mode") or ("tools" if row.get("is_standing") == 0 and row.get("hint") else "summary"),
        "configuration": {
            "model": row.get("published_model"),
            "effort": row.get("published_effort"),
            "policy": row.get("published_policy"),
        },
        "deltaCount": int(row.get("delta_count") or 0),
        "lastFullAt": row.get("last_full_at"),
        "purposeFingerprint": row.get("purpose_fingerprint"),
        "record": row.get("record_id"),
        "recordId": row.get("record_id"),
        "is_standing": int(row.get("is_standing") or 0),
        "retry_eligible_at": row.get("retry_eligible_at"),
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
        "thread",
        "asker",
        "cardPurpose",
        "investigator",
        "compactText",
        "purposeSources",
        "reportVersions",
        "watermark",
        "manifest",
        "dependencies",
        "estimatedTokens",
        "localPublished",
        "previousAt",
        "standalone",
        "promptAuthor",
        "delta",
        "markers",
        "readRetries",
    ):
        if name in detail:
            entry[name] = detail[name]
    if detail.get("checked_at") is not None:
        entry["checked"] = {"at": detail.get("checked_at"), "runId": detail.get("checked_run_id")}
    if "text" in row:
        meta = detail.get("account_meta") if isinstance(detail.get("account_meta"), dict) else {}
        account = {k: v for k, v in meta.items() if k not in ("text", "status")}
        account.update({"status": "ready", "text": row["text"], "at": meta.get("at", row.get("published_at"))})
        for field, value in (
            ("model", row.get("published_model")),
            ("effort", row.get("published_effort")),
            ("seconds", row.get("published_seconds")),
        ):
            if value is not None:
                account[field] = value
        entry["account"] = account
        if "cut" in row:
            entry["cut"] = row["cut"]
    return entry


def _entries(cache, *, store: Any = None) -> dict[str, dict[str, Any]]:
    """Every account of the program as internal entries, failing visibly on store errors."""
    from engine.prog.boom import Boom
    from engine.store import Store

    with contextlib.nullcontext(store) if store is not None else Store.reader() as reader:
        rows = Boom.read_program_accounts(reader, cache.program_uuid)
        return {
            row["account_key"]: entry
            for row in rows
            if (entry := _account_entry(cache, row["account_key"], store=reader)) is not None
        }


def _entry(cache, key: str, *, store: Any = None) -> dict[str, Any] | None:
    return _account_entry(cache, key, store=store)


def _display(cache, key: str, entries: dict[str, dict[str, Any]] | None = None):
    """The requested usable account, else the newest standing/usable fallback."""
    from oc_view_cache import _fallback, _usable

    entries = _entries(cache) if entries is None else entries
    requested = entries.get(key)
    if _usable(requested):
        return key, requested
    fallback = _fallback(entries)
    return (fallback, entries[fallback]) if fallback is not None else (None, None)


def _program_meta(cache, handle: str | None = None, *, room: Any = None) -> dict[str, Any]:
    """Read canonical program identity strictly from Room.resolve_boom_program (zero swallows)."""
    target = handle or getattr(cache, "program_uuid", None)
    if not target:
        return {}
    with _room(room) as active_room:
        answer = active_room.resolve_boom_program(str(target))
    code, msg = _room_error(answer)
    if code in ("not_found", "unresolved"):
        return {}
    if code is not None:
        raise RuntimeError(f"Room.resolve_boom_program({target}): {code}: {msg}")
    data = answer.get("data")
    return dict(data) if isinstance(data, Mapping) else {}


_BOOM_REGISTERED_SOURCES = frozenset({"aliases", "programs"})


def _ensure_program(cache, program: str, *, room: Any = None, boom: Any = None) -> str:
    """Resolve the program through Room or register its Boom identity once (zero swallows)."""
    from engine.prog.boom import AliasConflictError

    meta = _program_meta(cache, room=room)
    if meta.get("program") and meta.get("source") in _BOOM_REGISTERED_SOURCES:
        return str(meta["program"])
    prog_str = str(meta.get("program") or program)
    aliases = [
        str(cache.program_uuid),
        str(program),
        prog_str,
        *[str(a) for a in (meta.get("aliases") or []) if a],
    ]
    try:
        with _boom(existing=boom) as authority:
            authority.register_program(cache.program_uuid, prog_str, aliases=aliases)
    except AliasConflictError:
        with _boom(existing=boom) as authority:
            authority.register_program(cache.program_uuid, str(cache.program_uuid), aliases=[str(cache.program_uuid)])
        return str(cache.program_uuid)
    return prog_str


def _tenures(cache, handle: str, *, room: Any = None) -> list[dict[str, Any]]:
    """Conductor tenures strictly from Room via oc_view._all_room_tenures (zero swallows)."""
    del cache
    from oc_view import _all_room_tenures

    return _all_room_tenures(handle, room=room)


def _failure_stage(run: Mapping[str, Any]) -> tuple[str, str]:
    """(failed_stage, error_code) for one uncaught owner error, by the stage the run had reached."""
    state = run.get("state")
    if state in ("gathering", "gathered"):
        return "gatherer", "gatherer_error"
    if state in ("rendering", "summarizing", "generating"):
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


def _write_draft(scratch: str | Path, account: dict, bundle: dict, packet: dict, base: Any) -> tuple[str, str]:
    """Atomically write and fsync the scratch generation draft; SQLite stores its path and SHA-256."""
    path = Path(scratch) / "draft.json"
    data = (
        json.dumps({"account": account, "bundle": bundle, "packet": packet, "base": base}, ensure_ascii=False, indent=1)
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


def canonical_program(handle: str, *, root: Path | str | None = None, room: Any = None) -> str:
    """Resolve canonical program_uuid strictly through Room.resolve_boom_program (zero Workflowy fallback)."""
    del root
    from oc_view_research import ScopeError

    with _room(room) as active_room:
        answer = active_room.resolve_boom_program(handle)
    code, msg = _room_error(answer)
    if code in ("not_found", "unresolved", "invalid_argument"):
        raise ScopeError(
            f"unknown_target_program: {handle!r} is not a recorded Boom program in Room",
            code="unknown_target_program",
        )
    if code is not None:
        raise RuntimeError(f"Room.resolve_boom_program({handle}): {code}: {msg}")
    data = answer.get("data") if isinstance(answer.get("data"), Mapping) else {}
    puuid = data.get("program_uuid") or data.get("id") or data.get("program")
    if not isinstance(puuid, str) or not puuid.strip():
        raise ScopeError(
            f"unknown_target_program: Room.resolve_boom_program({handle!r}) returned no canonical identifier",
            code="unknown_target_program",
        )
    return puuid.strip().lower()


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
    latest: dict[str, Any] | None,
    base: dict[str, Any] | None,
    key: str,
    program: str,
    mode: str,
    configuration: Mapping[str, Any],
    hint: str | None,
    answer_agent: str | None,
    research_agent: str | None,
    now: float,
    boom: Any = None,
    room: Any = None,
) -> None:
    """Durably bind operation_id to an existing cached run in prog_boom_operations."""
    if not operation_id:
        return
    from engine.prog.boom import Boom
    from engine.store import Store

    candidates: list[str] = []
    if latest and latest.get("runId") and latest.get("state") == "ready":
        candidates.append(str(latest["runId"]))
    for k in dict.fromkeys(x for x in (key, (base or {}).get("key") if isinstance(base, dict) else None) if x):
        with Store.reader() as store:
            published = Boom.account_published_run(store, cache.program_uuid, k)
        if published:
            candidates.append(str(published))
    if isinstance(base, dict) and base.get("recordId"):
        candidates.append(str(base["recordId"]))
    if latest and latest.get("runId"):
        candidates.append(str(latest["runId"]))
    target_run_id = next((rid for rid in dict.fromkeys(candidates) if _run_row(rid, room=room) is not None), None)
    if not target_run_id:
        return
    with _boom(clock=lambda: now, existing=boom) as authority:
        authority.record_operation(
            operation_id,
            target_run_id,
            program_uuid=cache.program_uuid,
            program=program,
            account_key=key,
            mode=mode,
            config_model=configuration["model"],
            config_effort=configuration["effort"],
            config_policy=configuration["policy"],
            hint=hint,
            answer_agent=answer_agent,
            research_agent=research_agent,
            now=now,
        )


def _has_recoverable_publish(
    cache,
    key: str,
    configuration: Mapping[str, Any],
    *,
    refresh: bool = False,
) -> str | None:
    """Return the kind of an unpublished completed generation eligible for recover_publish, or None."""
    from engine.prog.boom import Boom
    from engine.store import Store

    with Store.reader() as store:
        return Boom.has_recoverable_publish(
            store,
            cache.program_uuid,
            key,
            config_model=configuration["model"],
            config_effort=configuration["effort"],
            config_policy=configuration["policy"],
            refresh=refresh,
        )


# @beacon[
#   id=oc-view-run@request,
#   slice_labels=opc-basic,opc-boom,
#   kind=ast,
#   comment=Enforces Boom's three-fact scope gate once at entry and queues one run through Boom.enqueue_run (state='queued', null owner, zero detached spawn); when synchronous=True, claims and executes inside the same process via claim_and_run under capture_witness(os.getpid()). Keeps operation_id deduplication and drops active-run join, detached spawn, and no-Chinese env/column logic.,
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
    probe: Mapping[str, Any] | None = None,
    json_mode: bool = False,
    now: float | None = None,
    check_unknown: bool = False,
    research_agent: str | None = None,
    thread: dict[str, Any] | None = None,
    standalone: bool = False,
    tools: dict[str, Any] | None = None,
    answer_agent: str | None = None,
    helper_agent: str | None = None,
    check_model: str | None = None,
    combiner_model: str | None = None,
    prompt_author: bool = False,
    keep_under: Sequence[str] | None = None,
    base: dict[str, Any] | None = None,
    operation_id: str | None = None,
    programless: bool = False,
    exclusions: Sequence[str] | str | None = None,
    synchronous: bool = False,
    boom: Any = None,
    room: Any = None,
    wf: Any = None,
    gather=None,
    researcher=None,
    writer=None,
    quota=None,
    answerer=None,
    sources=None,
):
    """Resolve immutable Boom scope once at entry and enqueue via Boom.enqueue_run (zero detached spawn).

    When ``synchronous=True``, claims the queued run in this exact process via ``Boom.claim_run`` under
    ``capture_witness(os.getpid())`` and executes it in-process.
    """
    from oc_view_cache import POLICY, SCRATCH, choose_action, effective_hint, question_action, tool_numbers
    from oc_view_research import resolve_boom_scope

    now = time.time() if now is None else now
    target_handle = str(row.get("handle") or "").strip() or None
    scope = resolve_boom_scope(
        target_handle,
        programless=bool(programless),
        exclusions=exclusions,
        room=room,
    )
    configuration = dict(configuration or {})
    if effective_hint(hint) is not None and not (tools or mode == "tools"):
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
    program_label = scope.program if scope.program else (target_handle or "programless")
    program = _ensure_program(cache, program_label, room=room, boom=boom) if not scope.programless else program_label
    entry = _entry(cache, key) or {} if boom is None else {}
    latest = _latest_run(cache, key, room=room, boom=boom)
    decided = question_action(base, refresh=refresh, now=now) if tool and hint is not None else None
    attempt = entry.get("attempt") or {}
    waiting = attempt.get("state") in ("failed", "quota_refused") and (attempt.get("nextAutomaticAt") or 0) > now
    if decided and decided["kind"] is None:
        _record_cached_operation(
            cache,
            operation_id=operation_id,
            latest=latest,
            base=base,
            key=key,
            program=program,
            mode=mode,
            configuration=configuration,
            hint=hint,
            answer_agent=answer_agent,
            research_agent=research_agent,
            now=now,
            boom=boom,
            room=room,
        )
        return latest
    if decided and decided["kind"] == "delta" and not waiting:
        action = {"kind": "delta", "regather": False, "reason": decided["reason"]}
    else:
        action = choose_action(entry, configuration, probe=probe, refresh=refresh, now=now)
        if decided and action.get("kind") and not refresh:
            action["reason"] = decided["reason"]
    retrying = bool(attempt.get("nextAutomaticAt", 0) and attempt["nextAutomaticAt"] > now)
    if not action.get("kind") and check_unknown and not retrying and (probe or {}).get("changed") is None:
        action = {
            "kind": "probe",
            "regather": False,
            "reason": "Known account shown immediately; checking program metadata in the background.",
        }
    if not action.get("kind") and boom is None:
        recover_kind = _has_recoverable_publish(cache, key, configuration, refresh=bool(refresh))
        if recover_kind:
            action = {
                "kind": recover_kind,
                "regather": False,
                "reason": "Recovering retained unpublished generation.",
            }
    if not action.get("kind"):
        _record_cached_operation(
            cache,
            operation_id=operation_id,
            latest=latest,
            base=base,
            key=key,
            program=program,
            mode=mode,
            configuration=configuration,
            hint=hint,
            answer_agent=answer_agent,
            research_agent=research_agent,
            now=now,
            boom=boom,
            room=room,
        )
        return latest
    identifier = uuid.uuid4().hex
    scratch = Path(getattr(cache, "scratch", SCRATCH)) / identifier
    detail: dict[str, Any] = {
        "target": target_handle or program,
        "title": row.get("title"),
        "row": dict(row),
        "json": json_mode,
        "researchAgent": research_agent,
        "hint": hint,
        "mode": mode,
        "kind": action["kind"],
        "regather": action.get("regather", False),
        "reason": action.get("reason"),
        "refresh": bool(refresh),
        "scratch": str(scratch),
        "scratch_dir": str(scratch),
        "previousAt": (entry.get("account") or {}).get("at"),
        "programHandle": scope.program,
        "programless": scope.programless,
        "exclusions": list(scope.exclusions),
        "scopeSource": scope.source,
    }
    if thread:
        detail["thread"] = thread
    if standalone:
        detail["standalone"] = True
    if prompt_author and hint is not None:
        detail["promptAuthor"] = True
    if tool:
        detail.update(
            {
                "tools": tools,
                "answerAgent": answer_agent,
                "helperAgent": helper_agent,
                "checkModel": check_model,
                "combinerModel": combiner_model,
            }
        )
    if tool and isinstance(base, dict) and (base.get("usable") or base.get("recordId")):
        detail["base"] = dict(base)
    if hint is not None:
        _keep_under(detail, keep_under)
    caller_runtime, caller_session = _caller_now(room=room)
    with _boom(clock=lambda: now, existing=boom) as authority:
        enqueued = authority.enqueue_run(
            program_uuid=cache.program_uuid,
            program=program,
            account_key=key,
            is_standing=not tool,
            mode=mode,
            kind=action["kind"],
            config_model=configuration["model"],
            config_effort=configuration["effort"],
            config_policy=configuration["policy"],
            refresh=bool(refresh),
            hint=hint,
            answer_agent=answer_agent,
            research_agent=research_agent,
            operation_id=operation_id,
            caller_session=caller_session,
            caller_runtime=caller_runtime,
            detail=detail,
            run_id=identifier,
            now=now,
        )
    if isinstance(enqueued, Mapping) and enqueued.get("action") == "cooldown":
        return None
    raw_run = enqueued.get("run") if isinstance(enqueued, Mapping) and isinstance(enqueued.get("run"), Mapping) else enqueued
    run = _run_view(raw_run) if isinstance(raw_run, Mapping) else {"runId": identifier, "state": "queued"}
    run_id = str(run.get("runId") or identifier)
    if synchronous:
        outcome = claim_and_run(
            run_id,
            cache=cache,
            root=getattr(cache, "root", None),
            scratch=getattr(cache, "scratch", SCRATCH),
            boom=boom,
            room=room,
            wf=wf,
            gather=gather,
            researcher=researcher,
            writer=writer,
            quota=quota,
            answerer=answerer,
            sources=sources,
            clock=(lambda: now),
        )
        return outcome.get("run") or run
    return _read_run_view(cache, run_id, room=room, boom=boom) or run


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
        "kind": "full" if run.get("kind") == "probe" else run.get("kind"),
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
        "gathererState": run.get("gathererState"),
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


def _packet_metadata(cache) -> dict[str, Any]:
    return load_json(cache.directory / "gathering.json", {})


# @beacon[
#   id=oc-view-run@follow_up,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Select earlier questions for one tool question via combine_questions within THREAD_GUARD_TOKENS (else gatherer bypass), persisting per-words thread decisions cleanly without silent OSError swallows.,
# ]
def follow_up(
    cache,
    hint: str | None,
    *,
    title: str | None = None,
    now: float | None = None,
    combiner=None,
    combiner_model: str | None = None,
    prompt_author: bool = False,
    room: Any = None,
):
    """Select earlier questions needed for this tool question; combiner error returns explicit error field."""
    from oc_view_cache import THREAD_GUARD_TOKENS, account_key, earlier_questions, effective_hint, opus_tokens

    hint = effective_hint(hint)
    if hint is None:
        return None
    candidates = earlier_questions(_entries(cache), hint)
    if not candidates:
        return None
    words = account_key(cache.directory.name, hint) + "|tools"
    seen = [row["key"] for row in candidates]
    saved = cache.load_thread(words)
    if saved and saved.get("candidates") == seen and isinstance(saved.get("related"), list):
        return saved if "base" in saved else {**saved, "base": None}
    if combiner is None:
        from oc_view_summary import combine_questions as combiner
    answers = [row["entry"]["account"]["text"] for row in candidates]
    offer = {
        "tools": True,
        "guardTokens": opus_tokens(sum(len(row["hint"]) + len(text) for row, text in zip(candidates, answers))),
        "offered": [
            {
                "n": number,
                "key": row["key"],
                "question": row["hint"],
                "at": row["at"],
                "characters": len(text),
                "path": None,
                **({"asker": row["asker"]} if row.get("asker") else {}),
                **({"promptAuthor": True} if row.get("promptAuthor") else {}),
            }
            for number, (row, text) in enumerate(zip(candidates, answers), 1)
        ],
        "block": None,
    }
    if offer["guardTokens"] > THREAD_GUARD_TOKENS:
        decision = {
            "candidates": seen,
            "related": [],
            "questions": [],
            **offer,
            "selected": [],
            "base": None,
            "selectedBy": "gatherer",
            "bypass": True,
        }
    else:
        try:
            from oc_view_summary import combiner_choice

            name, effort = combiner_choice(combiner_model)
            asker = None if prompt_author else _asker_now(cache, room=room)
            with writer_slot(cache.directory.parent):
                choice = combiner(
                    hint,
                    candidates,
                    name,
                    title=title,
                    effort=effort,
                    **({"author": True} if prompt_author else {"asker": asker} if asker else {}),
                )
            base_key = choice.get("base")
            chosen = {base_key, *(choice.get("related") or [])}
        except Exception as error:
            return {
                "candidates": seen,
                "related": [],
                "base": None,
                "error": (str(error) or type(error).__name__)[:300],
                "tools": True,
            }
        related = [row for row in candidates if row["key"] in chosen]
        decision = {
            "candidates": seen,
            "related": [row["key"] for row in related],
            "questions": [row["hint"] for row in related],
            "base": base_key if base_key in {row["key"] for row in related} else None,
        }
        decision.update(
            offer,
            selected=decision["related"],
            selectedBy="combiner",
            bypass=False,
            combinerModel=f"{name}:{effort}",
        )
    cache.save_thread(words, decision, now=now)
    return decision


def follow_up_key(program: str, hint: str | None, thread: Mapping[str, Any] | None, *, tools: bool = False) -> str:
    """Compute the answer account key from follow_up's decision."""
    from oc_view_cache import account_key

    thread = thread or {}
    if not (tools or thread.get("tools")):
        return account_key(program, hint, thread=list(thread.get("related") or []))
    if thread.get("bypass"):
        return account_key(
            program,
            hint,
            thread={"all": [row["key"] for row in thread.get("offered") or []]},
            tools=True,
        )
    return account_key(
        program,
        hint,
        thread=None if thread.get("error") else list(thread.get("selected") or []),
        tools=True,
    )


# @beacon[
#   id=oc-view-run@offer_thread,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Write offered earlier questions and older slim records into the run's scratch/earlier directory and commit the resulting thread block under the owner fence.,
# ]
def offer_thread(cache, run: dict[str, Any], *, witness: Mapping[str, Any], clock=None, boom: Any = None):
    """Fill run['thread'] paths and block inside scratch/earlier and persist via fenced record_stage."""
    from oc_view_cache import _usable, agent_asker, effective_hint
    from oc_view_summary import _earlier_section, _row_asker, elided_block, older_lines, safety_net_lines

    thread = run.get("thread")
    if thread is not None and (not isinstance(thread, dict) or not isinstance(thread.get("offered"), list)):
        return thread
    if isinstance(thread, dict) and isinstance(thread.get("block"), str) and all(
        row.get("path") is None or Path(row["path"]).is_file() for row in thread["offered"]
    ):
        return thread
    candidates = [row for row in (thread or {}).get("offered") or [] if not row.get("older")]
    older = older_questions(cache, run.get("hint"), [row["question"] for row in candidates])
    if thread is None and not older:
        return None
    folder = Path(run["scratch"]) / "earlier"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    entries, offered, rows = _entries(cache), [], []
    for row in candidates:
        entry = entries.get(row["key"])
        if not _usable(entry):
            offered.append({**row, "path": None})
            continue
        text, path = entry["account"]["text"], folder / f"{row['n']:02d}.md"
        path.write_text(
            _earlier_section(row["n"], row["question"], row["at"], text, asker=_row_asker(row)) + "\n",
            encoding="utf-8",
            newline="\n",
        )
        offered.append({**row, "characters": len(text), "path": str(path)})
        rows.append({**offered[-1], "text": text})
    selected = set((thread or {}).get("selected") or [])
    block = (
        elided_block(rows)
        if (thread or {}).get("bypass")
        else safety_net_lines([row for row in rows if row["key"] not in selected])
    )
    olds = []
    for number, record in enumerate(older, len(candidates) + 1):
        asker = agent_asker(record.get("asker"))
        path = folder / f"{number:02d}.md"
        path.write_text(
            _earlier_section(
                number,
                effective_hint(record["question"]),
                record.get("answeredAt"),
                record["answer"],
                asker=asker,
            )
            + "\n",
            encoding="utf-8",
            newline="\n",
        )
        olds.append(
            {
                "n": number,
                "key": record.get("key"),
                "question": effective_hint(record["question"]),
                "at": record.get("answeredAt"),
                "characters": len(record["answer"]),
                "path": str(path),
                "older": True,
                "recordId": record["runId"],
                "record": str(cache.question_path(record["runId"])),
                **({"asker": asker} if asker else {}),
                **({"promptAuthor": True} if (asker or {}).get("kind") == "prompt_author" else {}),
            }
        )
    olds = [row for row in olds if row["key"]]
    block = "\n\n".join(part for part in (block, older_lines(olds, bar=not block)) if part)
    base = (
        thread
        if isinstance(thread, dict)
        else {
            "candidates": [],
            "related": [],
            "questions": [],
            "tools": True,
            "selected": [],
            "selectedBy": None,
            "bypass": False,
        }
    )
    _stage(cache, run, witness=witness, clock=clock, boom=boom, thread={**base, "offered": offered + olds, "block": block})
    return run["thread"]


def older_questions(cache, hint: str | None, offered_words: Sequence[str], *, limit: int | None = None) -> list[dict]:
    """Newest slim question records beyond the combiner's candidates, oldest first."""
    from oc_view_cache import OLDER_QUESTIONS, effective_hint

    hint = effective_hint(hint)
    if hint is None:
        return []
    skip = {hint, *(effective_hint(words) for words in offered_words)}
    newest: dict[str, dict] = {}
    for record in cache.questions():
        words = effective_hint(record.get("question"))
        if words is None or words in skip or words in newest or not record.get("answer", "").strip():
            continue
        newest[words] = record
    rows = list(newest.values())[: OLDER_QUESTIONS if limit is None else limit]
    return rows[::-1]


def _selection(thread: Any) -> set:
    thread = thread if isinstance(thread, dict) else {}
    if thread.get("bypass"):
        return {
            row.get("key")
            for row in thread.get("offered") or []
            if isinstance(row, dict) and not row.get("older")
        }
    return set(thread.get("selected") if isinstance(thread.get("selected"), list) else thread.get("related") or [])


# @beacon[
#   id=oc-view-run@question_base,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Select the earlier answer a question builds on (same-words stored entry, thread-compatible tool answer, near-repeat selector base, or swept slim record) without model calls.,
# ]
def question_base(cache, key: str, hint: str | None, thread: Any, *, entries=None) -> dict | None:
    """Resolve the prior answer a question builds on, or None."""
    from oc_view_cache import _usable, effective_hint, is_partial, record_id
    from oc_view_summary import _asked

    hint = effective_hint(hint)
    if hint is None:
        return None
    entries = _entries(cache) if entries is None else entries
    thread = thread if isinstance(thread, dict) and not thread.get("error") else {}

    def row(found_key: str, entry: dict, same: bool) -> dict:
        account = entry["account"]
        checked = (entry.get("checked") or {}).get("at") if isinstance(entry.get("checked"), dict) else None
        at = account.get("at")
        return {
            "key": found_key,
            "sameWords": same,
            "usable": True,
            "at": at,
            "when": _asked(at),
            "checkedAt": checked if checked and at and checked > at else None,
            "recordId": record_id(found_key, entry),
            "question": effective_hint(entry.get("hint")),
            "partial": is_partial(account),
            "swept": False,
        }

    if _usable(entries.get(key)):
        return row(key, entries[key], True)
    now_set = set(thread.get("selected") or []) | (
        {r.get("key") for r in thread.get("offered") or [] if isinstance(r, dict) and not r.get("older")}
        if thread.get("bypass")
        else set()
    )
    same = [
        (found, entry)
        for found, entry in entries.items()
        if found != key
        and entry.get("mode") == "tools"
        and _usable(entry)
        and effective_hint(entry.get("hint")) == hint
        and _selection(entry.get("thread")) <= now_set
    ]
    if same:
        found, entry = max(same, key=lambda pair: (pair[1]["account"].get("at") or 0, pair[0]))
        return row(found, entry, True)
    if _usable(entries.get(thread.get("base"))):
        return row(thread["base"], entries[thread["base"]], False)
    record = next((r for r in cache.questions() if r.get("key") == key and str(r.get("answer") or "").strip()), None)
    if record:
        return {
            "key": key,
            "sameWords": True,
            "usable": False,
            "at": record.get("answeredAt"),
            "when": _asked(record.get("answeredAt")),
            "checkedAt": None,
            "recordId": record["runId"],
            "question": effective_hint(record.get("question")),
            "partial": bool(record.get("partial")),
            "swept": True,
        }
    return None


def _same_words(entries: Mapping[str, dict] | None, hint: str | None):
    from oc_view_cache import _usable, effective_hint

    found = [
        (key, entry)
        for key, entry in (entries or {}).items()
        if hint is not None
        and _usable(entry)
        and entry.get("mode") != "tools"
        and effective_hint(entry.get("hint")) == hint
    ]
    return max(found, key=lambda pair: (pair[1]["account"].get("at") or 0, pair[0]), default=None)


# @beacon[
#   id=oc-view-run@observe,
#   slice_labels=opc-basic,opc-boom,
#   kind=ast,
#   comment=Serve the requested Boom account or stand-in and live Room messages, enforcing the three-fact scope gate and queueing new builds strictly through Boom.enqueue_run (zero detached spawn, zero no-Chinese heuristics, zero Room swallows).,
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
    probe: Mapping[str, Any] | None = None,
    live_reader=None,
    marker=None,
    research_agent: str | None = None,
    combiner=None,
    standalone: bool = False,
    tools: dict[str, Any] | None = None,
    answer_agent: str | None = None,
    helper_agent: str | None = None,
    check_model: str | None = None,
    combiner_model: str | None = None,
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
    from oc_view_cache import Cache, POLICY, account_key, effective_hint, newest_standing, tool_numbers
    from oc_view_research import resolve_boom_scope
    from oc_view_story import recent_messages
    from oc_view_summary import summary_result

    now = time.time() if now is None else now
    hint = effective_hint(hint)
    standalone = bool(standalone) and hint is not None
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
        thread = (
            follow_up(
                cache,
                hint,
                title=getattr(row, "title", None),
                now=now,
                combiner=combiner,
                combiner_model=combiner_model,
                room=room,
                **authored,
            )
            if hint is not None and not standalone
            else None
        )
        related = list((thread or {}).get("related") or [])
        key = follow_up_key(cache.directory.name, hint, thread, tools=True)
        configuration: dict[str, Any] = {"mode": "tools", "policy": POLICY}
        carried = thread if thread and not thread.get("error") and (related or thread.get("tools")) else None
        base = question_base(cache, key, hint, thread) if hint is not None and not standalone else None
    else:
        thread, related, carried, base = None, [], None, None
        key = account_key(cache.directory.name, None)
        configuration = {"model": model, "effort": effort, "policy": POLICY}
    stored = base if base and base["sameWords"] and base["usable"] else None
    entries = _entries(cache) if boom is None else {}
    requested = entries.get(key)
    displayed_key, displayed = _display(cache, key, entries)
    if stored and stored["key"] != key:
        displayed_key, displayed = stored["key"], entries.get(stored["key"])
    elif tool and displayed_key != key:
        stand_in = newest_standing(entries)
        near = (base["key"], entries.get(base["key"])) if base and not base["sameWords"] and base["usable"] else None
        displayed_key, displayed = (
            near
            if near and near[1]
            else _same_words(entries, hint) or ((stand_in, entries[stand_in]) if stand_in else (None, None))
        )
    live = (live_reader or recent_messages)(
        row,
        registry=_tenures(cache, row.handle, room=room),
        now=now,
        since_account=((displayed or {}).get("account") or {}).get("at"),
    )
    purpose_changed = bool(
        requested
        and requested.get("cardPurpose") is not None
        and requested["cardPurpose"] != _purpose(getattr(row, "card", None))
    )
    probe_state = {
        **(probe or {}),
        "changed": (probe or {}).get("changed"),
        "purposeChanged": purpose_changed or (probe or {}).get("purposeChanged", False),
    }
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
            probe=probe_state,
            json_mode=json_mode,
            now=now,
            check_unknown=probe_state.get("changed") is None,
            research_agent=research_agent,
            thread=carried,
            standalone=standalone,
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
                    "helper_agent": helper_agent,
                    "check_model": check_model,
                    "combiner_model": combiner_model,
                    "base": base,
                }
                if tool
                else {}
            ),
        )
    if (
        marker is not None
        and not json_mode
        and run
        and run.get("kind") != "probe"
        and run.get("state") not in TERMINAL
        and not run.get("markers")
    ):
        run = marker(cache, run)
    own = bool(displayed and (displayed_key == key or (stored and displayed_key == stored["key"])))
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
        if own and tool and hint is not None:
            label = _stored_label(stored, run if updating else None, now)
        elif not own and tool and base and not base["sameWords"] and displayed_key == base["key"]:
            label = (
                f"Showing the stored answer to an earlier question this one nearly repeats (answered {base['when']}: "
                + json.dumps(brief_words(base.get("question")), ensure_ascii=False)
                + "); the answer to this question, brought up to date from it, is not ready yet."
            )
            notes.append(label)
        elif not own and tool and hint is not None and effective_hint(displayed.get("hint")) == hint:
            label = (
                "Showing the ordinary answer to these same words (the sealed writer's); the tool answer to this "
                "question is not ready yet."
            )
            notes.append(label)
        elif not own:
            shown = "the standing account" if displayed.get("hint") is None else "the answer to another question"
            if (displayed.get("configuration") or {}).get("policy") != POLICY:
                shown = "an earlier boom's " + (
                    "standing account" if displayed.get("hint") is None else "answer to another question"
                )
            wanted = "the tool answer to this question" if tool else "the current standing account"
            label = f"Showing {shown}; {wanted} is not ready yet."
            notes.append(label)
        elif not tool and run and run.get("previousAt") == account.get("at"):
            from oc_view_now import clock

            delta = run.get("heldChanges")
            if delta:
                eligible = clock(run["nextAutomaticAt"] * 1000)
                label = (
                    f"Cached standing account. Program records may have changed since its source cut; "
                    f"ordinary changes can trigger a rebuild on a look from {eligible} ET.\n\n"
                    "**New or revised records to check** (metadata only):\n"
                    + "\n".join(f"- {h} · {t}" for h, t in delta["records"])
                )
                if delta["omitted"]:
                    label += f"\n- {delta['omitted']} more candidate records."
            elif run.get("state") == "failed":
                label = "Cached standing account; its replacement failed. Check the latest program records."
            elif run.get("state") == "cancelled":
                label = "Cached standing account; its replacement was cancelled."
            elif run.get("state") not in TERMINAL:
                label = (
                    "Cached standing account; checking for newer program records."
                    if run.get("kind") == "probe"
                    else "Cached standing account; its replacement is still being prepared."
                )
        result["text"] = (label + "\n\n" if label else "") + account["text"]
        if live.get("text"):
            result["text"] += "\n\n" + live["text"]
        if isinstance((displayed or {}).get("investigator"), dict):
            result["investigator"] = displayed["investigator"]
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
    if (thread or {}).get("error"):
        notes.append(
            f"The question selector was unavailable ({thread['error']}); this question is answered on its own."
        )
    elif related and not own:
        notes.append(
            f"This question draws on {len(related)} earlier question(s), attached with their answers: "
            + "; ".join(
                json.dumps(q[:120] + ("…" if len(q) > 120 else ""), ensure_ascii=False)
                for q in thread.get("questions") or []
            )
            + "."
        )
    elif tool and (thread or {}).get("bypass") and not own:
        notes.append(
            f"Its {len(thread.get('offered') or [])} earlier questions are too long together for the question "
            "selector; the gatherer chooses which of them this question needs."
        )
    if run and run.get("warning"):
        notes.append(run["warning"])
    if run and run.get("error"):
        notes.append("The requested update failed; the displayed account, if any, retains its original provenance.")
    if prompt_author and not _caller_now(room=room)[1]:
        notes.append(
            "--prompt-author: this session's id is not set in its environment, so the boom's agents are told only "
            "that the program's prompt author is waiting, not which session it is."
        )
    packet = _packet_metadata(cache)
    at = (account or {}).get("at")
    if account and isinstance((displayed or {}).get("thread"), dict):
        result["thread"] = displayed["thread"]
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
                _stored_reason(stored, run, now)
                if tool and account and own and not updating
                else (run or {}).get("reason") or "Known account; no eligible replacement requested."
            ),
            "focusMatched": own if account else None,
            **({"updating": True} if updating else {}),
            **({"checkedAt": stored["checkedAt"]} if tool and stored and stored.get("checkedAt") else {}),
            "displayed": {"mode": displayed.get("mode"), "hint": displayed.get("hint")} if account else None,
            "watermark": (displayed or {}).get("watermark"),
            "ageSeconds": max(0, now - at) if at else None,
            "lastFullAt": (displayed or {}).get("lastFullAt"),
            "deltaCount": (displayed or {}).get("deltaCount"),
            "freshness": "observed" if probe_state.get("changed") is not None else "unknown",
            "pendingChanges": None if probe_state.get("changed") is None else bool(probe_state["changed"]),
            "gatheringAt": packet.get("gatheredAt"),
            "gatheringAction": (run or {}).get("gatheringAction"),
        },
    )
    if boom is None:
        cache.touch(
            displayed_key,
            now=now,
            claim=own and hint is not None and not standalone,
            human=own and hint is not None and not standalone and not prompt_author,
        )
    retry_at = (displayed or {}).get("retry_eligible_at")
    result["retryEligibility"] = {
        "automatic_eligible": retry_at is None or now >= retry_at,
        "retry_eligible_at": retry_at,
        "failed_cooldown_active": retry_at is not None and now < retry_at,
        "explicit_refresh_allowed": True,
    }
    return result


def brief_words(text: Any, limit: int = 120) -> str:
    value = " ".join(str(text or "").split())
    return value if len(value) <= limit else value[: limit - 1].rstrip() + "…"


def _stored_label(stored: Mapping[str, Any] | None, run: Mapping[str, Any] | None, now: float) -> str:
    from oc_view_cache import UNCHANGED_LINE
    from oc_view_summary import _asked

    stored = stored or {}
    when = stored.get("when") or "its time"
    if run:
        if run.get("kind") == "delta" and run.get("state") in ("queued", "launching", "gathering"):
            return (
                f"Checking whether the program's records changed since this answer ({when}); if they did, it is "
                f"brought up to date (run {run['runId']})."
            )
        if run.get("kind") == "delta":
            return (
                f"The program's records have changed since this answer ({when}); it is being brought up to date "
                f"(run {run['runId']})."
            )
        reason = str(run.get("reason") or "").strip()
        return f"This answer ({when}) is being rebuilt in full (run {run['runId']})" + (
            f": {reason}" if reason else "."
        )
    checked = stored.get("checkedAt")
    if checked:
        return UNCHANGED_LINE.format(when=when) + (f" Checked {_asked(checked)}." if now - checked > 60 else "")
    return ""


def _stored_reason(stored: Mapping[str, Any] | None, run: Mapping[str, Any] | None, now: float) -> str:
    from oc_view_cache import UNCHANGED_LINE

    stored = stored or {}
    if stored.get("checkedAt"):
        return UNCHANGED_LINE.format(when=stored.get("when") or "its time")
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
    if cache.load_question(rec) is None:
        cache.ensure_question(chosen_key)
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


@contextlib.contextmanager
def writer_slot(root: str | Path):
    """Acquire one of PARALLEL file-lock writer slots via direct OS fcntl.flock (zero sleep/poll)."""
    from oc_view_summary import PARALLEL

    slot_root = Path(root)
    slot_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    held: int | None = None
    try:
        for number in range(PARALLEL):
            fd = os.open(slot_root / f".writer-{number}.lock", os.O_CREAT | os.O_RDWR, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                held = fd
                break
            except BlockingIOError:
                os.close(fd)
        if held is None:
            slot = os.getpid() % max(1, int(PARALLEL))
            fd = os.open(slot_root / f".writer-{slot}.lock", os.O_CREAT | os.O_RDWR, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                held = fd
            except BaseException:
                os.close(fd)
                raise
        yield
    finally:
        if held is not None:
            os.close(held)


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


def _entry_after(run: Mapping[str, Any], previous, account: dict, bundle: dict, base=None) -> dict[str, Any]:
    previous, base = previous or {}, base or {}
    delta = run["kind"] == "delta"
    plan = run.get("plan") or {}
    numbers = run.get("tools") if isinstance(run.get("tools"), dict) else None
    attached = {row.get("key") for row in (run.get("threadRecord") or {}).get("attached") or [] if isinstance(row, dict)}
    related = (
        run.get("base")
        if isinstance(run.get("base"), dict)
        and run["base"].get("sameWords")
        and not delta
        and numbers
        and run["base"].get("key") in attached
        else None
    )
    build = {
        "route": run.get("route"),
        "kind": run["kind"],
        "request": run.get("mode"),
        "reason": run.get("reason"),
        "estimatedTokens": plan.get("estimatedTokens"),
        "changesEstimatedTokens": plan.get("changesEstimatedTokens"),
        "promptEstimatedTokens": run.get("estimatedTokens"),
        "actualTokens": _actual_tokens(account),
        "base": (
            {
                "key": run.get("baseKey"),
                "at": (base.get("account") or {}).get("at"),
                **({"record": run["delta"].get("baseRun")} if isinstance(run.get("delta"), dict) else {}),
            }
            if delta
            else {
                "key": related.get("key"),
                "at": related.get("at"),
                "record": related.get("recordId"),
                "attached": "related",
            }
            if related
            else None
        ),
        "ceiling": run.get("ceiling"),
        "runId": run["runId"],
        **({"investigator": run["investigator"]} if isinstance(run.get("investigator"), dict) else {}),
        **({"delta": run["delta"]} if delta and isinstance(run.get("delta"), dict) else {}),
    }
    if numbers:
        build["tools"] = {
            **{name: numbers.get(name) for name in ("size", "budget", "selection", "ceiling")},
            "handoff": run.get("handoffTokens"),
        }
        if isinstance(account.get("answerer"), dict):
            build["answerer"] = account["answerer"]
    entry = {
        **previous,
        "program": run["program"],
        "hint": run.get("hint"),
        "mode": run["mode"],
        "account": account,
        "configuration": run["configuration"],
        "cut": bundle.get("cut"),
        "purposeFingerprint": bundle.get("purposeFingerprint"),
        "watermark": bundle.get("watermark"),
        "purposeSources": bundle.get("purposeSources") or previous.get("purposeSources"),
        "reportVersions": bundle.get("reportVersions"),
        "coverage": bundle.get("coverage"),
        "manifest": [{k: v for k, v in x.items() if k != "text"} for x in bundle.get("items") or []],
        "dependencies": bundle.get("dependencies") or [],
        "estimatedTokens": plan.get("estimatedTokens"),
        "lastFullAt": (base or previous).get("lastFullAt") if delta else account.get("at"),
        "deltaCount": int((base or previous).get("deltaCount") or 0) + 1 if delta else 0,
        "build": build,
        "cardPurpose": _purpose((run.get("row") or {}).get("card")),
        **({"investigator": run["investigator"]} if isinstance(run.get("investigator"), dict) else {}),
        "attempt": {
            "state": "ready",
            "at": account.get("at"),
            "runId": run["runId"],
            "nextAutomaticAt": None,
            "error": None,
        },
        "lastUse": time.time(),
        **({"compactText": previous.get("compactText")} if run.get("hint") is None else {}),
    }
    if not isinstance(run.get("investigator"), dict) or (run.get("route") == "direct" and not numbers):
        entry.pop("investigator", None)
    entry.pop("builtOnStanding", None)
    entry.pop("checked", None)
    if run.get("threadRecord"):
        entry["thread"] = run["threadRecord"]
    else:
        entry.pop("thread", None)
    if run.get("hint") is not None and str(run["hint"]).strip():
        entry["record"] = _record_id(run)
        if isinstance(run.get("asker"), dict):
            entry["asker"] = run["asker"]
    else:
        entry.pop("record", None)
    if run.get("standalone") and (previous.get("standalone") or not isinstance(previous.get("account"), dict)):
        entry["standalone"] = True
    else:
        entry.pop("standalone", None)
    if run.get("promptAuthor") and not run.get("humanJoined") and (
        previous.get("promptAuthor") or not isinstance(previous.get("account"), dict)
    ):
        entry["promptAuthor"] = True
    else:
        entry.pop("promptAuthor", None)
    return entry


def _entry_detail(entry: Mapping[str, Any]) -> dict[str, Any]:
    account = dict(entry.get("account") or {})
    account.pop("text", None)
    patch: dict[str, Any] = {"account_meta": account}
    for name in (
        "build",
        "thread",
        "asker",
        "standalone",
        "promptAuthor",
        "cardPurpose",
        "investigator",
        "compactText",
        "purposeSources",
        "reportVersions",
        "watermark",
        "manifest",
        "dependencies",
        "estimatedTokens",
        "delta",
        "previousAt",
        "mode",
        "hint",
    ):
        if name in entry:
            patch[name] = entry[name]
    checked = entry.get("checked")
    if isinstance(checked, dict):
        patch["checked_at"] = checked.get("at")
        patch["checked_run_id"] = checked.get("runId")
    return patch


def _research_cut(bundle, selected, previous, *, changes=None):
    import copy

    cut = copy.deepcopy(bundle.get("cut") or {"nodes": {}, "messages": {}})
    old = (previous.get("cut") or {}).get("nodes") or {}
    offered = {item.get("id") for item in (changes or {}).get("items") or []}
    for identifier, version in cut.get("nodes", {}).items():
        before = old.get(identifier) or {}
        same = before.get("fingerprint") is not None and before.get("fingerprint") == version.get("fingerprint")
        if changes is not None and same and identifier not in offered:
            for field in ("incorporated", "pending", "ranges", "omissions", "deliberatelyOmitted", "pendingChange"):
                if field in before:
                    version[field] = before[field]
            continue
        if not (before.get("incorporated") and same and not before.get("pendingChange")):
            version.update(incorporated=False, ranges=[], deliberatelyOmitted=["Not selected by the gatherer."])
            if changes is not None and identifier in offered:
                version["pendingChange"] = True
    for item in selected.get("items") or []:
        if item.get("status") in ("missing", "dropped"):
            continue
        provenance = (item.get("file") or {}).get("provenance") or {}
        for identifier, version in (provenance.get("cut") or {}).get("nodes", {}).items():
            if version.get("incorporated"):
                cut.setdefault("nodes", {})[identifier] = version
        handles = [
            call.get("params", {}).get("node_handle")
            for call in item.get("calls") or []
            if call.get("family") in ("node", "anchor") and call.get("verb") in ("read", "point.read")
        ]
        for identifier, version in cut.get("nodes", {}).items():
            if identifier in handles or version.get("handle") in handles:
                version.update(incorporated=True, pending=False)
                version.pop("pendingChange", None)
                version.pop("deliberatelyOmitted", None)
    return cut


def _no_generation(
    cache,
    run: dict[str, Any],
    scratch: Path,
    reason: str | None,
    clock,
    *,
    witness: Mapping[str, Any],
    boom: Any = None,
    **extra: Any,
) -> dict[str, Any]:
    """Commit a terminal clean no-generation outcome under the owner fence."""
    checked_at = extra.pop("checkedAt", None)
    with _boom(clock=clock, existing=boom) as authority:
        _call_fenced(
            authority,
            "finish_no_generation",
            run["runId"],
            witness=witness,
            reason=reason,
            checked_at=checked_at,
            detail_patch=extra or None,
            now=clock(),
        )
    run.update(
        state="ready",
        noGeneration=True,
        publicationState="not_needed",
        finishedAt=clock(),
        reason=reason,
        **extra,
    )
    shutil.rmtree(scratch, ignore_errors=True)
    return run


def _held_changes(metadata: Mapping[str, Any], cut: Mapping[str, Any] | None, build_started: float | None):
    old = (cut or {}).get("nodes") or {}
    candidates = []
    for item in metadata.get("inventory") or []:
        at = item.get("modifiedAt")
        if not (item.get("observed") and item.get("programRecord") and item.get("handle")):
            continue
        before = old.get(item["id"])
        if before is None and (at is None or build_started is None or at < build_started):
            continue
        earlier = (before or {}).get("modifiedAt")
        newer = at is not None and earlier is not None and at > earlier
        if item.get("change") is True or (newer and item.get("change") is None):
            title = " ".join((item.get("title") or "").split())
            candidates.append((at or 0, item["handle"], title[:160] + ("…" if len(title) > 160 else "")))
    candidates.sort(reverse=True)
    return (
        {"records": [(handle, title) for _, handle, title in candidates[:5]], "omitted": max(0, len(candidates) - 5)}
        if candidates
        else None
    )


def _compose_sections(name: str, sections: Sequence[tuple], opening: str) -> str:
    """Pure section composer for ceiling drops (zero external pack module dependency)."""
    norm = [(s[0], s[1], s[2], (s[3] if len(s) > 3 else "")) for s in sections]
    count = len(norm)
    parts = [f"{_SECTION_SEP} BASE PACKAGE · {name} {_SECTION_SEP}", opening]
    parts.append(
        f"CONTENTS: {count} section(s) — "
        + " · ".join(f"{i + 1}:{k}{(' ' + h) if h else ''}" for i, (k, h, _, _) in enumerate(norm))
        + "\n"
    )
    for i, (kind, handle, text, note) in enumerate(norm, 1):
        body = str(text or "").replace("\r\n", "\n").replace("\r", "\n").strip("\n")
        sign = f"NOTE: {str(note).strip()}\n\n" if note and str(note).strip() else ""
        parts.append(
            f"\n{_SECTION_SEP} SECTION {i}/{count} · {kind}{(' · ' + str(handle)) if handle else ''} "
            f"{_SECTION_SEP}\n{sign}{body}\n"
        )
    parts.append(f"\n{_SECTION_SEP} END OF BASE PACKAGE · {name} {_SECTION_SEP}\n")
    return "\n".join(parts)


def _drop_oldest(bundle, excess, *, direct, tools=False, created=None, keep=()):
    """Drop selected evidence oldest-first (never orientation) until excess characters are freed."""
    from oc_view_story import _render

    dropped, freed = [], 0
    if tools and not direct:
        from oc_view_research import handoff_texts

        sections, items = list(bundle.get("sections") or []), [dict(row) for row in bundle.get("items") or []]
        created = created or {}
        candidates = sorted(
            (
                position
                for position, row in enumerate(items)
                if position < len(sections)
                and row.get("packet")
                and not row.get("orientation")
                and row.get("status") in ("rendered", "partial")
                and row.get("uuid") not in keep
            ),
            key=lambda position: (created.get(items[position].get("uuid")) or 0, position),
        )
        for position in candidates:
            if freed >= excess:
                break
            size = len(str(sections[position][2] or "")) + 64
            items[position]["status"] = "dropped"
            dropped.append(
                {
                    "locator": items[position].get("locator"),
                    "kind": items[position].get("kind"),
                    "characters": size,
                    "reason": "Dropped (oldest first) to fit the answering agent's ceiling",
                }
            )
            freed += size
        text, outside = handoff_texts({**bundle, "sections": sections, "items": items})
        if dropped:
            note = (
                f"{len(dropped)} selected packet record(s), about {freed} characters, were dropped oldest-first to fit "
                "the answering agent's ceiling: " + ", ".join(str(row["locator"]) for row in dropped)
            )
            text = text + "\n\n" + note if text else note
        bundle.update(items=items, sections=sections, text=text, outsideText=outside)
        return dropped
    if direct:
        items = list(bundle.get("items") or [])
        for item in sorted(
            (i for i in items if i.get("section") == "history" and not (tools and i.get("class") == "decision")),
            key=lambda i: (i.get("createdAt") if i.get("createdAt") is not None else 0, i.get("order", 0)),
        ):
            if freed >= excess:
                break
            size = len(_render(item)) + 2
            dropped.append(
                {
                    "handle": item["handle"],
                    "id": item["id"],
                    "class": item["class"],
                    "characters": size,
                    "reason": "Dropped (oldest first) to fit the writer's ceiling",
                }
            )
            freed += size
        gone = {row["id"] for row in dropped}
        bundle["items"] = [i for i in items if i["id"] not in gone]
        bundle["history"] = "\n\n".join(_render(i) for i in bundle["items"] if i.get("section") == "history")
        for identifier in gone:
            version = ((bundle.get("cut") or {}).get("nodes") or {}).get(identifier)
            if version is not None:
                version.update(incorporated=False, ranges=[], deliberatelyOmitted=["Dropped to fit the writer's ceiling."])
        return dropped
    sections, items = list(bundle.get("sections") or []), [dict(row) for row in bundle.get("items") or []]
    for position, row in enumerate(items):
        if freed >= excess:
            break
        if row.get("orientation") or row.get("status") in ("missing", "dropped") or position >= len(sections):
            continue
        size = len(str(sections[position][2] or "")) + 64
        row["status"] = "dropped"
        dropped.append(
            {
                "locator": row.get("locator"),
                "kind": row.get("kind"),
                "characters": size,
                "reason": "Dropped (oldest first) to fit the writer's ceiling",
            }
        )
        freed += size
    kept = [section for section, row in zip(sections, items) if row.get("status") != "dropped"]
    if dropped:
        kept.append(
            (
                "text",
                "ceiling",
                f"{len(dropped)} selected source(s), about {freed} characters, were dropped oldest-first to fit the "
                "writer's ceiling: " + ", ".join(str(r["locator"]) for r in dropped),
                "",
            )
        )
    bundle.update(
        items=items,
        sections=kept,
        text=_compose_sections(
            bundle.get("name") or "Boom research",
            kept,
            bundle.get("opening") or "Selected research evidence.",
        ),
    )
    return dropped


async def _standing_references(packet, wf, scratch: Path) -> dict[str, Any]:
    from oc_view_sources import references

    block = await references(packet, wf=wf, packet_path=str(scratch / "deterministic-packet.txt"))
    (scratch / "references.md").write_text(block["text"], encoding="utf-8", newline="\n")
    return {key: block[key] for key in ("text", "decisions", "measure")}


def _fit_frame(cache, run: dict[str, Any], packet: dict, ceiling: int, *, witness: Mapping[str, Any], clock=None, boom: Any = None):
    from oc_view_cache import CHARS_PER_TOKEN

    orientation = packet.get("orientation")
    if not orientation:
        return None
    limit = int(ceiling / 2 * CHARS_PER_TOKEN)
    if len(str(orientation)) <= limit:
        return None
    from oc_view_story import fit_frame

    packet["orientation"], record = fit_frame(packet, run["row"].get("card"), limit)
    if record:
        why = "the frame was over half this build's ceiling, so the packet's file alone carries it whole"
        coverage = packet.setdefault("coverage", {})
        coverage["trimmed"] = True
        coverage.setdefault("omissions", []).extend(
            [{"handle": handle, "class": "brief", "reason": f"A current Brief by reference in the frame: {why}"} for handle in record["byReference"]]
            + [
                {
                    "handle": row["handle"],
                    "class": row["class"],
                    "reason": f"Cropped head and tail in the frame ({row['elidedCharacters']:,} characters elided): {why}",
                }
                for row in record["cropped"]
            ]
        )
        _stage(cache, run, witness=witness, clock=clock, boom=boom, frameFit=record)
    return record


# @beacon[
#   id=oc-view-run@within_ceiling,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Enforce the writer or answering-agent token ceiling with one trim turn, oldest-first evidence drops, message middle-crop, and oldest earlier-answer drops, committing ceiling provenance under the owner fence.,
# ]
async def _within_ceiling(
    cache,
    run: dict[str, Any],
    bundle,
    current,
    build,
    *,
    witness: Mapping[str, Any],
    trim=None,
    wf=None,
    progress=None,
    ceiling=None,
    handoff=None,
    clock=None,
    boom: Any = None,
):
    if handoff is not None:
        return await _tool_ceiling(
            cache,
            run,
            current,
            build,
            handoff,
            witness=witness,
            ceiling=ceiling,
            trim=trim,
            wf=wf,
            progress=progress,
            clock=clock,
            boom=boom,
        )
    from oc_view_cache import CEILING_TOKENS, CHARS_PER_TOKEN, opus_tokens

    cap = CEILING_TOKENS if ceiling is None else ceiling
    prompt = build(bundle, current)
    if opus_tokens(prompt) <= cap:
        return prompt, bundle, current
    from oc_view_story import _crop_message
    limit = int(cap * CHARS_PER_TOKEN) - 4096
    record = {"before": opus_tokens(prompt), "trim": None, "dropped": [], "currentCropped": 0}
    direct = run.get("route") == "direct"
    if not direct and trim is not None and run.get("sessionId"):
        target = max(0, len(bundle.get("text") or "") - (len(prompt) - limit))
        try:
            selected = await trim(run, bundle, target_characters=target, wf=wf, progress=progress)
            bundle = {**bundle, **selected}
            record["trim"] = {"targetCharacters": target, "characters": len(selected.get("text") or "")}
        except OwnerLostError:
            raise
        except Exception as error:
            record["trim"] = {"targetCharacters": target, "error": str(error) or type(error).__name__}
        prompt = build(bundle, current)
    if opus_tokens(prompt) > cap:
        bundle = {**bundle, "coverage": dict(bundle.get("coverage") or {})}
        record["dropped"] = _drop_oldest(bundle, len(prompt) - limit, direct=direct)
        bundle["coverage"]["ceiling"] = record["dropped"]
        prompt = build(bundle, current)
    if opus_tokens(prompt) > cap and isinstance(current, dict) and current.get("text"):
        room = max(0, len(current["text"].encode("utf-8")) - (len(prompt) - limit) * 4)
        text, removed = _crop_message(current["text"], room)
        current = {**current, "text": text}
        record["currentCropped"] = removed
        prompt = build(bundle, current)
    record["after"] = opus_tokens(prompt)
    _stage(cache, run, witness=witness, clock=clock, boom=boom, ceiling=record)
    if opus_tokens(prompt) > cap:
        raise RuntimeError(
            f"The writer prompt is still {record['after']} estimated tokens after trimming; "
            f"no writer call is made over the {cap} ceiling."
        )
    return prompt, bundle, current


async def _tool_ceiling(
    cache,
    run: dict[str, Any],
    current,
    build,
    handoff,
    *,
    witness: Mapping[str, Any],
    ceiling,
    trim,
    wf,
    progress,
    clock=None,
    boom: Any = None,
):
    from oc_view_cache import CHARS_PER_TOKEN, opus_tokens
    from oc_view_story import _crop_message

    cap = int(ceiling or (run.get("tools") or {}).get("ceiling"))
    created = {str(item.get("id") or "").lower(): item.get("createdAt") for item in handoff["packet"].get("items") or []}
    decisions = {
        str(item.get("id") or "").lower()
        for item in handoff["packet"].get("items") or []
        if item.get("class") == "decision"
    }
    omitted: dict[str, list] = {"evidence": [], "earlier": []}

    def compose():
        material = tool_material(cache, run, handoff["packet"], handoff["rendered"], chosen=handoff.get("chosen"))
        bundle = material["bundle"]
        if omitted["evidence"] or omitted["earlier"]:
            bundle = {
                **bundle,
                "coverage": {**(bundle.get("coverage") or {}), "ceiling": omitted["evidence"] + omitted["earlier"]},
            }
        handoff.update(material=material, chosen=material["chosen"])
        return build(bundle, current, thread=material["thread"] or None, gathered=material["gathered"] or None), bundle

    prompt, bundle = compose()
    if opus_tokens(prompt) <= cap:
        return prompt, bundle, current
    limit = int(cap * CHARS_PER_TOKEN) - 4096
    record = {
        "before": opus_tokens(prompt),
        "ceiling": cap,
        "trim": None,
        "dropped": [],
        "currentCropped": 0,
        "earlierDropped": [],
    }
    if trim is not None and run.get("sessionId"):
        rendered = handoff["rendered"]
        target = max(
            0,
            len(rendered.get("text") or "") + len(rendered.get("outsideText") or "") - (len(prompt) - limit),
        )
        try:
            trimmed = await trim(run, rendered, target_characters=target, wf=wf, progress=progress)
            handoff.update(rendered={**rendered, **trimmed}, chosen=None)
            record["trim"] = {
                "targetCharacters": target,
                "characters": len(trimmed.get("text") or "") + len(trimmed.get("outsideText") or ""),
            }
        except OwnerLostError:
            raise
        except Exception as error:
            record["trim"] = {"targetCharacters": target, "error": str(error) or type(error).__name__}
        prompt, bundle = compose()
    if opus_tokens(prompt) > cap:
        if run.get("route") == "direct":
            packet = {**handoff["packet"]}
            record["dropped"] = _drop_oldest(packet, len(prompt) - limit, direct=True, tools=True)
            handoff["packet"] = packet
        else:
            rendered = {**handoff["rendered"]}
            record["dropped"] = _drop_oldest(
                rendered,
                len(prompt) - limit,
                direct=False,
                tools=True,
                created=created,
                keep=decisions,
            )
            handoff["rendered"] = rendered
        omitted["evidence"] = record["dropped"]
        prompt, bundle = compose()
    if opus_tokens(prompt) > cap and isinstance(current, dict) and current.get("text"):
        room = max(0, len(current["text"].encode("utf-8")) - (len(prompt) - limit) * 4)
        text, removed = _crop_message(current["text"], room)
        current = {**current, "text": text}
        record["currentCropped"] = removed
        prompt, bundle = compose()
    while opus_tokens(prompt) > cap and len(handoff.get("chosen") or []) > 1:
        key_out, handoff["chosen"] = handoff["chosen"][0], handoff["chosen"][1:]
        record["earlierDropped"].append(key_out)
        omitted["earlier"].append(
            {
                "kind": "earlier",
                "locator": key_out,
                "reason": "Dropped (oldest first) to fit the answering agent's ceiling; the newest earlier answer is always kept",
            }
        )
        prompt, bundle = compose()
    record["after"] = opus_tokens(prompt)
    _stage(cache, run, witness=witness, clock=clock, boom=boom, ceiling=record)
    if record["after"] > cap:
        frame = opus_tokens(str(handoff["packet"].get("orientation") or ""))
        if frame > cap:
            raise RuntimeError(
                f"the frame alone is {frame:,} tokens, over this size's ceiling of {cap:,}: ask with a larger size"
            )
        raise RuntimeError(
            f"The answering agent's first message is still {record['after']:,} estimated tokens after trimming; "
            f"no answering agent starts over this size's {cap:,}-token ceiling."
        )
    return prompt, bundle, current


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


def _gatherer_asks(sid: str, *, room: Any = None) -> int | None:
    """Count gatherer asks via oc_view_answer.read_conversation; returns None only on CopyUnavailableError."""
    from oc_view_answer import CopyUnavailableError, read_conversation, seat_usage

    try:
        return seat_usage(read_conversation(sid, room=room))["asks"]
    except CopyUnavailableError:
        return None


def _claude_answerer(run: Mapping[str, Any], *, room: Any = None) -> bool:
    """True when a fresh answering rung resolves to the Claude engine via declared seat choices."""
    if run.get("answerSessionId") or (run.get("seats") or {}).get("answerer"):
        return False
    from oc_view_answer import answer_agent_choice, answer_launch

    choices = (run.get("seatChoices") or {}).get("answerer") or []
    program = None if run.get("programless") else (run.get("programHandle") or run.get("program"))
    agent = choices[0] if choices else answer_agent_choice(run.get("answerAgent"), program=program, room=room)
    return answer_launch(agent)["backend"] == "claude"


async def _check_answerer_quota(
    cache,
    run: dict[str, Any],
    quota,
    *,
    witness: Mapping[str, Any],
    clock=None,
    boom: Any = None,
    room: Any = None,
) -> str | None:
    """Check quota for a fresh Claude answering rung; step down to the next chosen non-Claude rung when available."""
    if not _claude_answerer(run, room=room):
        _stage(
            cache,
            run,
            witness=witness,
            clock=clock,
            boom=boom,
            quota=(
                run.get("quota")
                or "Max quota not checked: no fresh Claude answering seat (not a Claude seat, or already claimed)."
            ),
        )
        return None
    refusal, quota_line = await asyncio.to_thread(quota)
    if not refusal:
        _stage(cache, run, witness=witness, clock=clock, boom=boom, quota=quota_line)
        return None
    from oc_view_answer import answer_launch
    from oc_view_research import research_launch

    choices = list((run.get("seatChoices") or {}).get("answerer") or [])
    if len(choices) > 1 and answer_launch(choices[1])["backend"] != "claude":
        row = {
            "rung": 0,
            **research_launch(choices[0]),
            "session": None,
            "socket": None,
            "startedAt": None,
            "end": {"phase": "attention", "category": "quota"},
            "deliverable": None,
            "unchecked": None,
            "nudged": False,
            "failed": True,
            "deliverableError": refusal,
            "reasons": [refusal],
        }
        seats = {**(run.get("seats") or {}), "answerer": [row]}
        _stage(
            cache,
            run,
            witness=witness,
            clock=clock,
            boom=boom,
            quota=f"{quota_line} · stepped down to {choices[1]} ({refusal})",
            seats=seats,
        )
        return None
    _stage(cache, run, witness=witness, clock=clock, boom=boom, quota=quota_line)
    return refusal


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
#   id=oc-view-run@delta_generation,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Run a delta update for an earlier tool answer under the owner fence, committing stage progress and quota/no-generation outcomes through fenced Boom writes.,
# ]
async def _delta_generation(
    cache,
    run: dict[str, Any],
    wf,
    *,
    witness: Mapping[str, Any],
    gather,
    answerer,
    quota,
    current,
    clock,
    agent,
    boom: Any = None,
    room: Any = None,
):
    from oc_view_cache import (
        DELTA_INLINE_TOKENS,
        UNCHANGED_LINE,
        effective_hint,
        opus_tokens,
        question_full_reason,
        record_id,
    )
    from oc_view_research import _lf, _write
    from oc_view_story import packet_toc
    from oc_view_summary import _asked, delta_prompt, thread_block

    scratch, numbers = Path(run["scratch"]), run["tools"]
    info = run.get("base") if isinstance(run.get("base"), dict) else {}
    frozen = load_json(scratch / "delta-input.json")
    prompt_path = scratch / "prompt.txt"
    if (
        frozen
        and ((run.get("seats") or {}).get("answerer") or (run.get("answerSessionId") and run.get("answerSocket")))
        and prompt_path.is_file()
    ):
        packet, base, prompt = frozen["packet"], frozen["base"], prompt_path.read_text(encoding="utf-8")
        _stage(cache, run, witness=witness, clock=clock, boom=boom, resumeAnswer=True)
    else:
        base = _entry(cache, info.get("key")) if info.get("key") else None
        why = question_full_reason(base, refresh=run.get("refresh"), numbers=numbers)
        if why:
            _stage(cache, run, witness=witness, clock=clock, boom=boom, kind="full", reason=why, fullBecause=why)
            return {"packet": None}
        packet = await gather(
            run["target"],
            wf=wf,
            card=run["row"].get("card"),
            sessions=run["row"].get("members"),
            previous_cut=base.get("cut"),
            packet=None,
            regather=False,
            delta=False,
            current=current,
            changes_cut=base.get("cut"),
            earlier_records=True,
        )
        changes = packet.pop("changes", None) or {}
        _stage(
            cache,
            run,
            witness=witness,
            clock=clock,
            boom=boom,
            observedCut=packet.get("cut"),
            deltaChanged=changes.get("changed"),
        )
        if info.get("sameWords") and changes.get("changed") is False:
            now = clock()
            stored = _entry(cache, info["key"])
            if run.get("keepUnder"):
                rec = record_id(info["key"], stored or base)
                if cache.load_question(rec) is None:
                    cache.ensure_question(info["key"])
                await _answer_nodes(cache, run, wf, witness=witness, record=rec, room=room, boom=boom, clock=clock)
            await complete_markers(cache, run, witness=witness, wf=wf, boom=boom, clock=clock)
            _no_generation(
                cache,
                run,
                scratch,
                UNCHANGED_LINE.format(when=info.get("when") or "its time"),
                clock,
                witness=witness,
                boom=boom,
                unchanged=True,
                checkedAt=now,
            )
            return None
        changes_text = _lf(str(changes.get("text") or ""))
        tokens = opus_tokens(changes_text)
        why = question_full_reason(base, numbers=numbers, changes_tokens=tokens)
        if why:
            _stage(cache, run, witness=witness, clock=clock, boom=boom, kind="full", reason=why, fullBecause=why)
            return {"packet": packet}
        changes_path = _write(scratch / "changes.md", changes_text)
        packet_text = _lf(str(packet.get("text") or ""))
        packet_path = _write(scratch / "deterministic-packet.txt", packet_text)
        toc_path = str(scratch / "changes-toc.md")
        toc = packet_toc(changes, text=changes_text, path=changes_path, toc_path=toc_path, frame=False)
        _write(Path(toc_path), toc["text"])
        record = cache.load_question(record_id(info["key"], base)) or {}
        thread = run.get("thread") if isinstance(run.get("thread"), dict) else {}
        related = [k for k in thread.get("selected") or [] if k != info["key"]]
        entries = _entries(cache)
        delta = {
            "baseKey": info["key"],
            "baseRun": record_id(info["key"], base),
            "sameWords": bool(info.get("sameWords")),
            "baseQuestion": effective_hint(base.get("hint")),
            "baseAt": base["account"].get("at"),
            "gatheredAt": record.get("askedAt") or base["account"].get("at"),
            "changed": changes.get("changed"),
            "changesPath": changes_path,
            "changesCharacters": len(changes_text),
            "changesTokens": tokens,
            "changesBlocks": len(toc["entries"]),
            "tocPath": toc_path,
            "packetPath": packet_path,
            "packetCharacters": len(packet_text),
            "inline": tokens <= DELTA_INLINE_TOKENS,
        }
        ceiling = int(numbers["ceiling"])

        def compose():
            block = thread_block(entries, related)
            return (
                delta_prompt(
                    handle=run["target"],
                    title=run.get("title") or "",
                    answer=base["account"]["text"],
                    delta=delta,
                    toc=toc["inline"],
                    changes=changes_text if delta["inline"] else None,
                    thread=block["text"],
                    hint=run.get("hint"),
                    asker=agent,
                ),
                block,
            )

        prompt, block = compose()
        fit = None
        if opus_tokens(prompt) > ceiling:
            fit = {"before": opus_tokens(prompt), "ceiling": ceiling, "inlineDropped": False, "earlierDropped": []}
            if delta["inline"]:
                delta["inline"], fit["inlineDropped"] = False, True
                prompt, block = compose()
            while opus_tokens(prompt) > ceiling and related:
                fit["earlierDropped"].append(related.pop(0))
                prompt, block = compose()
            fit["after"] = opus_tokens(prompt)
            if fit["after"] > ceiling:
                _stage(cache, run, witness=witness, clock=clock, boom=boom, ceiling=fit)
                raise RuntimeError(
                    f"The delta's first message is still {fit['after']:,} estimated tokens (the earlier answer "
                    f"and the changes' table of contents); no answering agent starts over this size's "
                    f"{ceiling:,}-token ceiling: ask with a larger size, or --refresh."
                )
        thread_record = (
            {
                **{name: value for name, value in block.items() if name != "text"},
                "related": [row["key"] for row in block["attached"]],
                "selectedBy": thread.get("selectedBy"),
                "selected": list(thread.get("selected") or []),
                "bypass": bool(thread.get("bypass")),
                "base": info["key"],
            }
            if thread.get("selected") or thread.get("offered")
            else None
        )
        plan = {
            "kind": "delta",
            "route": None,
            "job": None,
            "estimatedTokens": opus_tokens(packet_text),
            "changesEstimatedTokens": tokens,
            "reason": (
                f"A delta on the answer of {_asked(delta['baseAt'])}: "
                f"{delta['changesBlocks']} record(s) new or revised since it, about {tokens:,} tokens"
                + (", inline" if delta["inline"] else ", as a file with its table of contents inline")
                + "; one answering seat, no gatherer."
            ),
        }
        prompt_path.write_text(prompt, encoding="utf-8", newline="\n")
        write_json(scratch / "delta-input.json", {"packet": packet, "base": base})
        _stage(
            cache,
            run,
            witness=witness,
            clock=clock,
            boom=boom,
            kind="delta",
            route=None,
            job=None,
            plan=plan,
            reason=plan["reason"],
            baseKey=info["key"],
            delta=delta,
            threadRecord=thread_record,
            ceiling=fit,
            promptCharacters=len(prompt),
            promptBytes=len(prompt.encode("utf-8")),
            estimatedTokens=opus_tokens(prompt),
            handoffTokens=None,
        )
    await _generation_marker(cache, run, wf, witness=witness, clock=clock, boom=boom, room=room)
    refusal = await _check_answerer_quota(cache, run, quota, witness=witness, clock=clock, boom=boom, room=room)
    if refusal:
        with _boom(clock=clock, existing=boom) as authority:
            _call_fenced(
                authority,
                "fail_run",
                run["runId"],
                witness=witness,
                failed_stage="writer",
                error_code="quota_refused",
                error_detail=refusal,
                set_cooldown=True,
                quota_refused=True,
                now=clock(),
            )
        await complete_markers(cache, run, witness=witness, wf=wf, boom=boom, clock=clock)
        shutil.rmtree(scratch, ignore_errors=True)
        return None
    if not run.get("gathererParent") and wf is not None:
        _stage(
            cache,
            run,
            witness=witness,
            clock=clock,
            boom=boom,
            gathererParent=await result_parent(wf, run, room=room),
        )

    async def progress(**changes):
        _progress(cache, run, witness=witness, clock=clock, boom=boom, **changes)

    _stage(cache, run, witness=witness, clock=clock, boom=boom, state="summarizing")
    if answerer is None:
        from oc_view_answer import answer as answerer
    account = await answerer(run, prompt, wf=wf, progress=progress, room=room)
    if account.get("status") != "ready" or not str(account.get("text") or "").strip():
        raise RuntimeError(account.get("error") or "The answering agent returned no useful text.")
    account["runId"] = run["runId"]
    bundle = {key: value for key, value in packet.items() if key != "changes"}
    return account, bundle, packet, base


# @beacon[
#   id=oc-view-run@tool_generation,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Run a tool-mode Boom generation under the owner fence with live per-stage Room exclusions, attempt-scoped deliverable folders, typed attempt_key column commits, and Room-routed seat provenance.,
# ]
async def _tool_generation(
    cache,
    run: dict[str, Any],
    wf,
    *,
    witness: Mapping[str, Any],
    gather,
    researcher,
    answerer,
    sources,
    quota,
    current_reader,
    prompt_builder,
    clock,
    previous,
    boom: Any = None,
    room: Any = None,
):
    from oc_view_answer import run_asker
    from oc_view_cache import opus_tokens, plan_build
    from oc_view_research import gather_research, prepare_seats, trim_research
    from oc_view_summary import thread_block

    scratch, numbers = Path(run["scratch"]), run["tools"]
    await prepare_seats(
        run,
        ["answerer", "gatherer"],
        progress=lambda **changes: _stage(cache, run, witness=witness, clock=clock, boom=boom, **changes),
        room=room,
    )
    _stage(cache, run, witness=witness, clock=clock, boom=boom, state="gathering")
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
    checked = None
    if run.get("kind") == "delta":
        checked = await _delta_generation(
            cache,
            run,
            wf,
            witness=witness,
            gather=gather,
            answerer=answerer,
            quota=quota,
            current=current,
            clock=clock,
            agent=agent,
            boom=boom,
            room=room,
        )
        if checked is None or isinstance(checked, tuple):
            return checked
    frozen = load_json(scratch / "research-input.json")
    resuming = bool(
        frozen
        and (
            (run.get("seats") or {}).get("gatherer")
            or (run.get("sessionId") and run.get("manifestPath") and run.get("gathererSocket"))
        )
    )
    if resuming:
        packet = frozen["packet"]
        _stage(cache, run, witness=witness, clock=clock, boom=boom, resumeGatherer=True)
    else:
        packet = (checked or {}).get("packet") or await gather(
            run["target"],
            wf=wf,
            card=run["row"].get("card"),
            sessions=run["row"].get("members"),
            previous_cut=previous.get("cut"),
            packet=None,
            regather=run.get("regather", False),
            delta=False,
            current=current,
            changes_cut=None,
            earlier_records=True,
        )
        packet.pop("changes", None)
        _fit_frame(cache, run, packet, numbers["ceiling"], witness=witness, clock=clock, boom=boom)
        if sources is None:
            from oc_view_sources import other_sources as sources
        index = await sources(
            packet,
            wf=wf,
            members=_members_now(run["row"].get("members"), room=room),
            packet_path=str(scratch / "deterministic-packet.txt"),
        )
        block = index.get("references") if isinstance(index.get("references"), dict) else {}
        if block.get("text"):
            packet["references"] = {key: block.get(key) for key in ("text", "decisions", "measure")}
            (scratch / "references.md").write_text(block["text"], encoding="utf-8", newline="\n")
        (scratch / "other-sources.md").write_text(index["text"], encoding="utf-8", newline="\n")
        write_json(
            scratch / "other-sources.json",
            {"entries": index.get("entries") or [], "measure": index.get("measure") or {}},
        )
        packet["orientation"] = "\n\n".join(
            part for part in (packet.get("orientation"), block.get("text"), index["text"]) if part
        )
        thread = offer_thread(cache, run, witness=witness, clock=clock, boom=boom)
        keys, records = _with_base(cache, run, (thread or {}).get("selected") or [])
        picks = thread_block(_entries(cache), keys, records)["text"] if keys else ""
        path = scratch / "earlier-questions.md"
        if picks:
            path.write_text(picks, encoding="utf-8", newline="\n")
        _stage(cache, run, witness=witness, clock=clock, boom=boom, threadFile=str(path) if picks else None)
        direct = prompt_builder(
            packet,
            card=run["row"].get("card"),
            prior=None,
            current=current,
            hint=run.get("hint"),
            now=clock(),
            state=run["row"].get("state"),
            **({"thread": picks} if picks else {}),
            **({"asker": agent} if agent else {}),
        )
        plan = plan_build(
            {"kind": run["kind"], "regather": run.get("regather"), "reason": run.get("reason")},
            estimated=opus_tokens(direct),
            base={},
            configuration=run["configuration"],
            now=clock(),
            budget=numbers["budget"],
        )
        if run.get("fullBecause"):
            plan["reason"] = f"{run['fullBecause']} {plan['reason']}"
        _stage(
            cache,
            run,
            witness=witness,
            clock=clock,
            boom=boom,
            route=plan["route"],
            job=plan["job"],
            kind=plan["kind"],
            reason=plan["reason"],
            plan=plan,
            baseKey=None,
        )
    _stage(
        cache,
        run,
        witness=witness,
        clock=clock,
        boom=boom,
        observedCut=packet.get("cut"),
        gatheringAction=run.get("job"),
    )
    await _generation_marker(cache, run, wf, witness=witness, clock=clock, boom=boom, room=room)
    refusal = await _check_answerer_quota(cache, run, quota, witness=witness, clock=clock, boom=boom, room=room)
    if refusal:
        with _boom(clock=clock, existing=boom) as authority:
            _call_fenced(
                authority,
                "fail_run",
                run["runId"],
                witness=witness,
                failed_stage="writer",
                error_code="quota_refused",
                error_detail=refusal,
                set_cooldown=True,
                quota_refused=True,
                now=clock(),
            )
        await complete_markers(cache, run, witness=witness, wf=wf, boom=boom, clock=clock)
        shutil.rmtree(scratch, ignore_errors=True)
        return None
    if not run.get("gathererParent") and wf is not None:
        _stage(
            cache,
            run,
            witness=witness,
            clock=clock,
            boom=boom,
            gathererParent=await result_parent(wf, run, room=room),
        )
    if not resuming:
        write_json(scratch / "research-input.json", {"packet": packet, "previous": previous, "base": None})

    async def progress(**changes):
        _progress(cache, run, witness=witness, clock=clock, boom=boom, **changes)

    rendered = await (researcher or gather_research)(run, packet, base=None, wf=wf, progress=progress, room=room)
    sid = rendered.get("sessionId") or run.get("sessionId")
    handed = opus_tokens(len(rendered.get("text") or "") + len(rendered.get("outsideText") or ""))
    asks = await asyncio.to_thread(_gatherer_asks, sid, room=room) if sid else None
    _stage(
        cache,
        run,
        witness=witness,
        clock=clock,
        boom=boom,
        usage=rendered.get("usage") or {},
        sessionId=sid,
        packetPath=(run.get("gathererInputs") or {}).get("packetPath") or str(scratch / "deterministic-packet.txt"),
        investigator={
            **(rendered.get("investigator") or run.get("investigator") or {}),
            "job": run.get("job"),
            "asks": asks,
            "handoffTokens": handed,
        },
    )
    latest_row = _row(run["row"])
    latest_row.registry = packet.get("registry") or []
    latest_row.quick = packet.get("quick")
    current = current_reader(latest_row)
    if asyncio.iscoroutine(current):
        current = await current
    if run.get("route") == "direct" and "measurements" in packet:
        from oc_view_story import _finalize

        packet.setdefault("cut", {})["messages"] = {}
        packet = _finalize(packet, current)
    elif isinstance(current, dict):
        from oc_view_story import _hash

        packet.setdefault("cut", {})["messages"] = {
            m.get("id") or _hash([m.get("sessionId"), m.get("at"), m.get("text")]): {
                "sessionId": m.get("sessionId"),
                "at": m.get("at"),
                "fingerprint": _hash(m.get("text") or ""),
                "incorporated": True,
            }
            for m in current.get("messages") or []
        }
    _stage(cache, run, witness=witness, clock=clock, boom=boom, state="rendering")

    def build(source, material, *, thread=None, gathered=None):
        return prompt_builder(
            source,
            card=run["row"].get("card"),
            prior=None,
            current=material,
            hint=run.get("hint"),
            now=clock(),
            state=run["row"].get("state"),
            thread=thread,
            gathered=gathered,
            **({"asker": agent} if agent else {}),
        )

    handoff = {"packet": packet, "rendered": rendered}
    trim = None if run["investigator"].get("researchIncomplete") else trim_research
    prompt, bundle, current = await _within_ceiling(
        cache,
        run,
        None,
        current,
        build,
        witness=witness,
        trim=trim,
        wf=wf,
        progress=progress,
        ceiling=numbers["ceiling"],
        handoff=handoff,
        clock=clock,
        boom=boom,
    )
    packet, rendered, material = handoff["packet"], handoff["rendered"], handoff["material"]
    thread = run.get("thread") if isinstance(run.get("thread"), dict) else {}
    record = None
    if thread.get("offered") or material["chosen"]:
        entries = _entries(cache)
        dropped = [
            {
                "key": key,
                "hint": (entries.get(key) or {}).get("hint"),
                "at": ((entries.get(key) or {}).get("account") or {}).get("at"),
                "reason": "Dropped (oldest first) to fit the answering agent's ceiling",
            }
            for key in (run.get("ceiling") or {}).get("earlierDropped") or []
        ]
        same = (run.get("base") or {}).get("key") if (run.get("base") or {}).get("sameWords") else None
        record = {
            "attached": [],
            "dropped": [],
            "missing": [],
            **material["threadRecord"],
            "related": [key for key in material["chosen"] if key != same],
        }
        record["dropped"] = [*(record.get("dropped") or []), *dropped]
        if thread.get("offered"):
            record.update(
                offered=[
                    {
                        **{name: row.get(name) for name in ("n", "key", "question", "at", "characters")},
                        **({"asker": row["asker"]} if isinstance(row.get("asker"), dict) else {}),
                        **({"promptAuthor": True} if row.get("promptAuthor") else {}),
                        **({"older": True, "recordId": row.get("recordId")} if row.get("older") else {}),
                    }
                    for row in thread["offered"]
                ],
                selectedBy=thread.get("selectedBy"),
                selected=list(thread.get("selected") or []),
                bypass=bool(thread.get("bypass")),
                earlier=list(rendered.get("earlier") or []),
            )
    _stage(
        cache,
        run,
        witness=witness,
        clock=clock,
        boom=boom,
        threadRecord=record,
        handoffTokens=opus_tokens(len(rendered.get("text") or "") + len(rendered.get("outsideText") or "")),
    )
    if run.get("route") == "gathered":
        messages = (bundle.get("cut") or {}).get("messages") or {}
        bundle["cut"] = _research_cut(packet, bundle, previous)
        bundle["cut"]["messages"] = messages
    (scratch / "prompt.txt").write_text(prompt, encoding="utf-8", newline="\n")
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
    if answerer is None:
        from oc_view_answer import answer as answerer
    account = await answerer(run, prompt, wf=wf, progress=progress, room=room)
    if account.get("status") != "ready" or not str(account.get("text") or "").strip():
        raise RuntimeError(account.get("error") or "The answering agent returned no useful text.")
    account["runId"] = run["runId"]
    return account, bundle, packet


# @beacon[
#   id=oc_view_run@publish_claimed_run,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Run strictly inside the claiming oc.sh view_run process — synchronous CLI or oc-boom.service awaited child oc.sh view_run --run <id> — after Boom.claim_run returns 'claimed' under that same process's own PID I-9 witness; commits state='publishing' (keeping publication_state='pending'), writes immutable blobs/questions, and commits Boom.publish_account under the owner fence so dead-owner publishing converges cleanly on recover_publish.,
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
    previous: dict[str, Any] | None = None,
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
    packet = draft.get("packet") if isinstance(draft.get("packet"), dict) else None
    prev_entry = previous if previous is not None else (_entry(cache, loaded["key"]) or {} if boom is None else {})
    entry = _entry_after(loaded, prev_entry, account, bundle, base=draft.get("base") or loaded.get("base"))
    question = effective_hint(loaded.get("hint")) is not None and not loaded.get("is_standing")
    record_id: str | None = None
    if question:
        record = question_record(
            record=entry.get("record") or loaded["runId"],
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
    cut = entry.get("cut")
    cut_path = cut_sha256 = None
    if isinstance(cut, dict):
        cut_path, cut_sha256 = cache.write_cut_blob(run_id, cut)
    if packet is not None:
        stored = {k: v for k, v in packet.items() if k not in ("changes", "sections")}
        policy = (loaded.get("configuration") or {}).get("policy")
        cache.store_gathering(
            {
                **stored,
                "text": stored.get("text") or "",
                "gatheredAt": clock(),
                "hint": None,
                "mode": "deterministic",
                "policy": stored.get("policy") or policy,
                "accountPolicy": policy,
            }
        )
    coverage = bundle.get("coverage") if isinstance(bundle.get("coverage"), dict) else {}
    with _boom(clock=clock, existing=boom) as authority:
        published = _call_fenced(
            authority,
            "publish_account",
            run_id,
            witness=checked_witness,
            body_path=body_path,
            body_sha256=body_sha256,
            cut_path=cut_path,
            cut_sha256=cut_sha256,
            last_full_at=entry.get("lastFullAt"),
            delta_count=int(entry.get("deltaCount") or 0),
            published_model=account.get("model"),
            published_effort=account.get("effort"),
            published_policy=(loaded.get("configuration") or {}).get("policy"),
            published_seconds=account.get("seconds"),
            purpose_fingerprint=entry.get("purposeFingerprint"),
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
#   comment=Run strictly inside the claiming oc.sh view_run process — synchronous CLI or oc-boom.service awaited child oc.sh view_run --run <id> — after Boom.claim_run returns 'claimed' under that same process's own PID I-9 witness; executes gather/write stages under the owner fence with attempt-scoped deliverable folders, commits generation_sha256, and finishes via publish_claimed_run.,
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
    researcher=None,
    writer=None,
    quota=None,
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
        CEILING_TOKENS,
        ROOT,
        SCRATCH,
        Cache,
        _usable,
        account_key,
        choose_action,
        effective_hint,
        opus_tokens,
        plan_build,
    )
    from oc_view_summary import build_prompt, quota_check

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
        tool = isinstance(run.get("tools"), dict)
        draft = _draft(run)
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
        if run.get("state") == "summarizing" and not draft and not tool:
            raise RuntimeError(
                "The owner stopped during the sealed call and no result was retained. "
                "The original call was not replayed; its outcome is unobservable."
            )
        standing_key = account_key(run["program"], None)
        previous = _entry(cache, run["key"]) or {} if boom is None else {}
        base = previous if run["key"] == standing_key else {}
        if gather is None:
            from oc_view_story import gather_program as gather_fn
        else:
            gather_fn = gather
        if current_reader is None:
            from oc_view_story import current_material as read_current
        else:
            read_current = current_reader
        quota_fn = quota or quota_check
        bind_quota = quota is None
        prompt_fn = prompt_builder or build_prompt

        if tool:
            generated = await _tool_generation(
                cache,
                run,
                watched_wf,
                witness=checked_witness,
                gather=gather_fn,
                researcher=researcher,
                answerer=answerer,
                sources=sources,
                quota=quota_fn,
                current_reader=read_current,
                prompt_builder=prompt_fn,
                clock=clock,
                previous=previous,
                boom=boom,
                room=room,
            )
            if generated is None:
                return _run_get(cache, run_id, room=room) or run
            account, bundle, packet, *built_on = generated
            base = built_on[0] if built_on else base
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
            frozen = load_json(run_scratch / "research-input.json")
            resuming = bool(
                run.get("route") == "gathered"
                and frozen
                and (
                    (run.get("seats") or {}).get("gatherer")
                    or (run.get("sessionId") and run.get("manifestPath") and run.get("gathererSocket"))
                )
            )
            if resuming:
                packet = frozen["packet"]
                previous = frozen.get("previous") or previous
                base = frozen.get("base") or {}
                _stage(cache, run, witness=checked_witness, clock=clock, boom=boom, resumeGatherer=True)
            else:
                if run["kind"] == "probe" and gather_fn.__module__ == "oc_view_story":
                    from oc_view_story import probe_program

                    metadata = await probe_program(
                        run["target"],
                        wf=watched_wf,
                        previous_cut=previous.get("cut"),
                        purpose_sources=previous.get("purposeSources"),
                    )
                    card_purpose_changed = (
                        previous.get("cardPurpose") is not None
                        and previous["cardPurpose"] != _purpose(run["row"].get("card"))
                    )
                    purpose = True if card_purpose_changed else metadata.get("purposeChanged")
                    action = choose_action(
                        previous,
                        run["configuration"],
                        probe={"changed": metadata.get("changed"), "purposeChanged": purpose},
                        refresh=run.get("refresh", False),
                        now=clock(),
                    )
                    if not action.get("kind"):
                        await complete_markers(cache, run, witness=checked_witness, wf=watched_wf, boom=boom, clock=clock)
                        next_at = action.get("nextAutomaticAt")
                        held = None
                        if next_at:
                            base_id = (previous.get("build") or {}).get("runId")
                            base_run = _run_get(cache, base_id, room=room) if base_id else None
                            built_from = (base_run or {}).get("startedAt") or (previous.get("account") or {}).get("at")
                            held = _held_changes(metadata, previous.get("cut"), built_from)
                        return _no_generation(
                            cache,
                            run,
                            run_scratch,
                            action.get("reason"),
                            clock,
                            witness=checked_witness,
                            boom=boom,
                            freshness="metadata-only",
                            nextAutomaticAt=next_at,
                            heldChanges=held,
                        )
                    if action["kind"] != "probe":
                        _stage(
                            cache,
                            run,
                            witness=checked_witness,
                            clock=clock,
                            boom=boom,
                            kind=action["kind"],
                            regather=action.get("regather", False),
                            reason=action.get("reason"),
                        )
                packet = await gather_fn(
                    run["target"],
                    wf=watched_wf,
                    card=run["row"].get("card"),
                    sessions=run["row"].get("members"),
                    previous_cut=previous.get("cut"),
                    packet=None,
                    regather=run.get("regather", False),
                    delta=False,
                    current=current,
                    changes_cut=base.get("cut") if _usable(base) else None,
                    earlier_records=True,
                )
                _fit_frame(cache, run, packet, CEILING_TOKENS, witness=checked_witness, clock=clock, boom=boom)
                purpose_changed = bool(
                    previous.get("purposeFingerprint")
                    and packet.get("purposeFingerprint") != previous["purposeFingerprint"]
                )
                if run["kind"] in ("probe", "delta") or (purpose_changed and not run.get("regather")):
                    action = choose_action(
                        previous,
                        run["configuration"],
                        probe={"changed": packet.get("changed"), "purposeChanged": purpose_changed},
                        refresh=run.get("refresh", False),
                        now=clock(),
                    )
                    if not action.get("kind") or action["kind"] == "probe":
                        await complete_markers(cache, run, witness=checked_witness, wf=watched_wf, boom=boom, clock=clock)
                        return _no_generation(
                            cache,
                            run,
                            run_scratch,
                            action.get("reason") or "No eligible new program records; the known account was reused.",
                            clock,
                            witness=checked_witness,
                            boom=boom,
                        )
                    _stage(
                        cache,
                        run,
                        witness=checked_witness,
                        clock=clock,
                        boom=boom,
                        kind=action["kind"],
                        regather=action.get("regather", False),
                        reason=action.get("reason"),
                    )
                direct = prompt_fn(
                    packet,
                    card=run["row"].get("card"),
                    prior=None,
                    current=current,
                    hint=run.get("hint"),
                    now=clock(),
                    state=run["row"].get("state"),
                )
                changes = packet.get("changes")
                plan = plan_build(
                    {"kind": run["kind"], "regather": run.get("regather"), "reason": run.get("reason")},
                    estimated=opus_tokens(direct),
                    base=base,
                    configuration=run["configuration"],
                    now=clock(),
                    changes_estimated=opus_tokens(changes.get("text") or "") if changes else None,
                )
                _stage(
                    cache,
                    run,
                    witness=checked_witness,
                    clock=clock,
                    boom=boom,
                    route=plan["route"],
                    kind=plan["kind"],
                    reason=plan["reason"],
                    plan=plan,
                    baseKey=(standing_key if plan["kind"] == "delta" else None),
                )
            _stage(
                cache,
                run,
                witness=checked_witness,
                clock=clock,
                boom=boom,
                observedCut=packet.get("cut"),
                gatheringAction=run.get("route"),
            )
            await _generation_marker(cache, run, watched_wf, witness=checked_witness, clock=clock, boom=boom, room=room)
            route = None
            if writer is None:
                from oc_view_summary import _writer, summarize_one

                model = run["configuration"]["model"]
                route = await asyncio.to_thread(
                    _writer().capture_route,
                    **({"model": model} if "/" in model else {}),
                )
            refusal, quota_line = await asyncio.to_thread(quota_fn, **({"route": route} if bind_quota and route else {}))
            _stage(cache, run, witness=checked_witness, clock=clock, boom=boom, quota=quota_line)
            if refusal:
                with _boom(clock=clock, existing=boom) as authority:
                    _call_fenced(
                        authority,
                        "fail_run",
                        run_id,
                        witness=checked_witness,
                        failed_stage="writer",
                        error_code="quota_refused",
                        error_detail=refusal,
                        set_cooldown=True,
                        quota_refused=True,
                        now=clock(),
                    )
                await complete_markers(cache, run, witness=checked_witness, wf=watched_wf, boom=boom, clock=clock)
                shutil.rmtree(run_scratch, ignore_errors=True)
                return _run_get(cache, run_id, room=room) or run
            delta = run["kind"] == "delta"
            bundle, trim = packet, None
            if run["route"] == "direct":
                packet.pop("changes", None)
            if run["route"] == "gathered":
                from oc_view_research import gather_research, trim_research

                if not run.get("gathererParent") and watched_wf is not None:
                    _stage(
                        cache,
                        run,
                        witness=checked_witness,
                        clock=clock,
                        boom=boom,
                        gathererParent=await result_parent(watched_wf, run, room=room),
                    )
                active_researcher = researcher or gather_research
                if not resuming:
                    packet["references"] = await _standing_references(packet, watched_wf, run_scratch)
                    write_json(
                        run_scratch / "research-input.json",
                        {"packet": packet, "previous": previous, "base": base if delta else None},
                    )

                async def progress(**changes):
                    _progress(cache, run, witness=checked_witness, clock=clock, boom=boom, **changes)

                selected = await active_researcher(
                    run,
                    packet,
                    base=base if delta else None,
                    wf=watched_wf,
                    progress=progress,
                    room=room,
                )
                orientation = packet.get("orientation") or ""
                if orientation and orientation in selected.get("text", ""):
                    orientation = ""
                bundle = {k: v for k, v in packet.items() if k != "changes"}
                bundle.update(selected, orientation=orientation, history="", overlays="")
                _stage(
                    cache,
                    run,
                    witness=checked_witness,
                    clock=clock,
                    boom=boom,
                    usage=selected.get("usage") or {},
                    sessionId=selected.get("sessionId") or run.get("sessionId"),
                    investigator=selected.get("investigator") or run.get("investigator"),
                )
                trim = trim_research
            latest_row = _row(run["row"])
            latest_row.registry = packet.get("registry") or []
            latest_row.quick = packet.get("quick")
            current = read_current(latest_row)
            if asyncio.iscoroutine(current):
                current = await current
            if run["route"] == "direct" and "measurements" in bundle:
                from oc_view_story import _finalize

                bundle.setdefault("cut", {})["messages"] = {}
                bundle = _finalize(bundle, current)
            elif isinstance(current, dict) and current.get("messages"):
                from oc_view_story import _hash

                bundle.setdefault("cut", {})["messages"] = {
                    m.get("id") or _hash([m.get("sessionId"), m.get("at"), m.get("text")]): {
                        "sessionId": m.get("sessionId"),
                        "at": m.get("at"),
                        "fingerprint": _hash(m.get("text") or ""),
                        "incorporated": True,
                    }
                    for m in current.get("messages") or []
                }
            _stage(cache, run, witness=checked_witness, clock=clock, boom=boom, state="rendering")
            prior = base.get("account") if delta else None

            def build(source, material):
                return prompt_fn(
                    source,
                    card=run["row"].get("card"),
                    prior=prior,
                    current=material,
                    hint=run.get("hint"),
                    now=clock(),
                    state=run["row"].get("state"),
                )

            prompt, bundle, current = await _within_ceiling(
                cache,
                run,
                bundle,
                current,
                build,
                witness=checked_witness,
                trim=trim,
                wf=watched_wf,
                clock=clock,
                boom=boom,
            )
            if run["route"] == "gathered":
                messages = (bundle.get("cut") or {}).get("messages") or {}
                bundle["cut"] = _research_cut(
                    packet,
                    bundle,
                    base if delta else previous,
                    changes=packet.get("changes") if delta else None,
                )
                bundle["cut"]["messages"] = messages
            (run_scratch / "prompt.txt").write_text(prompt, encoding="utf-8", newline="\n")
            _stage(
                cache,
                run,
                witness=checked_witness,
                clock=clock,
                boom=boom,
                state="summarizing",
                promptCharacters=len(prompt),
                promptBytes=len(prompt.encode("utf-8")),
                estimatedTokens=opus_tokens(prompt),
            )

            def call():
                with writer_slot(cache.directory.parent):
                    call_args = (prompt, run["configuration"]["model"], run["configuration"]["effort"])
                    return writer(*call_args) if writer is not None else summarize_one(*call_args, route=route)

            account = await asyncio.to_thread(call)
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
            packet,
            base if (tool or run["kind"] == "delta") else None,
        )
        _stage(
            cache,
            run,
            witness=checked_witness,
            clock=clock,
            boom=boom,
            state="generated",
            writer_state="completed",
            writer_kind=("tool_answerer" if tool else "sealed_opencode"),
            writer_model=account.get("model"),
            writer_effort=account.get("effort"),
            writer_seconds=account.get("seconds"),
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
            previous=previous,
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


def claim_and_run(
    run_id: str,
    *,
    cache=None,
    root: Path | str | None = None,
    scratch: Path | str | None = None,
    publish_only: bool = False,
    wf=None,
    gather=None,
    researcher=None,
    writer=None,
    quota=None,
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
                    researcher=researcher,
                    writer=writer,
                    quota=quota,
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
            and (answer.get("coverage") or {}).get("store") == "stale_build"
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
#   comment=Read one verified Boom answer strictly through Room.boom_answer with off-snapshot SHA-256 verification and visible store/content error propagation.,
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
                    and (answer.get("coverage") or {}).get("store") == "stale_build"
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
            f"its build is {run.get('state')}: oc.sh view --wait-on {run_id} --wait"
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


def earlier_keys(thread, numbers) -> list:
    thread = thread if isinstance(thread, dict) else {}
    offered = [row for row in thread.get("offered") or [] if isinstance(row, dict) and row.get("key")]
    wanted = set(thread.get("selected") or []) | {row["key"] for row in offered if row.get("n") in set(numbers or [])}
    keys = [row["key"] for row in offered if row["key"] in wanted]
    return keys + [key for key in thread.get("selected") or [] if key not in keys]


def _with_base(cache, run: Mapping[str, Any], keys: Sequence[str]) -> tuple[list, dict]:
    from oc_view_cache import _usable

    base = run.get("base") if isinstance(run.get("base"), dict) else {}
    keys_list = list(keys or [])
    if run.get("kind") == "delta" or not base.get("sameWords") or not base.get("key") or base["key"] in keys_list:
        return keys_list, {}
    entries, records = _entries(cache), {}
    if not _usable(entries.get(base["key"])):
        record = cache.load_question(base.get("recordId")) if base.get("recordId") else None
        if not record or not str(record.get("answer") or "").strip():
            return keys_list, {}
        records[base["key"]] = record

    def at(key):
        return ((entries.get(key) or {}).get("account") or {}).get("at") or (records.get(key) or {}).get("answeredAt") or 0

    place = next((position for position, key in enumerate(keys_list) if at(key) > at(base["key"])), len(keys_list))
    return [*keys_list[:place], base["key"], *keys_list[place:]], records


def tool_material(cache, run: Mapping[str, Any], packet, rendered, *, chosen=None) -> dict:
    from oc_view_research import RESEARCH_INCOMPLETE
    from oc_view_summary import thread_block

    whole = {key: value for key, value in (packet or {}).items() if key != "changes"}
    if run.get("route") == "gathered":
        orientation = whole.get("orientation") or ""
        if orientation and orientation in (rendered.get("text") or ""):
            orientation = ""
        bundle = {**whole, **rendered, "orientation": orientation, "history": "", "overlays": ""}
    else:
        bundle = whole
    if chosen is None:
        chosen_list = _with_base(cache, run, earlier_keys(run.get("thread"), rendered.get("earlier")))[0]
    else:
        chosen_list = list(chosen)
    records = {
        row["key"]: cache.load_question(row["recordId"])
        for row in (run.get("thread") or {}).get("offered") or []
        if isinstance(row, dict) and row.get("older") and row.get("key") in chosen_list and row.get("recordId")
    }
    records.update(_with_base(cache, run, [])[1])
    thread = thread_block(_entries(cache), chosen_list, records) if chosen_list else {"text": ""}
    if (run.get("investigator") or {}).get("researchIncomplete"):
        note = (
            f"**{RESEARCH_INCOMPLETE}** — The gatherer stopped before finishing. "
            "Use the evidence it saved, and check any gaps that matter to the answer."
        )
        bundle["orientation"] = "\n\n".join(part for part in (bundle.get("orientation"), note) if part)
    return {
        "bundle": bundle,
        "thread": thread["text"],
        "gathered": rendered.get("outsideText") or "",
        "chosen": chosen_list,
        "threadRecord": {key: value for key, value in thread.items() if key != "text"},
    }


async def _answer_overhead(run: Mapping[str, Any], prompt: str, wf) -> int:
    """Measure the answering seat's fixed brief/clauses overhead live, failing visibly on read error."""
    from oc_view_answer import prepare_answer, read_clauses
    from oc_view_cache import opus_tokens

    clauses = await read_clauses(wf)
    with tempfile.TemporaryDirectory(prefix="boom-measure-") as folder:
        made = prepare_answer({**run, "scratch": folder}, prompt, clauses=clauses)
    return opus_tokens(max(0, len(made["attachment"]) - len(prompt)))


# @beacon[
#   id=oc-view-run@measure,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Measure a tool-mode gatherer's manifest against the answering agent's token ceiling using Room.boom_run and the frozen research-input packet, propagating read errors visibly.,
# ]
async def measure(
    run_id: str,
    *,
    root: Path | str | None = None,
    wf=None,
    now: float | None = None,
    room: Any = None,
) -> tuple[int, list[str]]:
    from oc_view_answer import run_asker
    from oc_view_cache import CHARS_PER_TOKEN, ROOT, Cache, opus_tokens
    from oc_view_research import ResearchError, render_handoff
    from oc_view_summary import build_prompt

    resolved_root = Path(root or ROOT)
    run = find_run(run_id, root=resolved_root, room=room)
    if not run:
        return 2, [f"❌ No boom run {run_id} under {resolved_root}: nothing to measure."]
    numbers = run.get("tools") if isinstance(run.get("tools"), dict) else {}
    if not numbers.get("ceiling") or not run.get("scratch"):
        return 2, [f"❌ Run {run_id} is not a tool-mode run with a scratch folder: nothing to measure."]
    scratch = Path(run["scratch"])
    packet = (load_json(scratch / "research-input.json") or {}).get("packet")
    if not isinstance(packet, dict):
        return 2, [f"❌ Run {run_id}'s packet is not on disk ({scratch / 'research-input.json'}): nothing to measure."]
    path = Path(str(run.get("manifestPath") or scratch / "research-manifest.txt"))
    try:
        manifest = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        manifest = ""
    if not manifest.strip():
        return 2, [f"❌ The manifest {path} is missing or empty: write it, then measure again."]
    try:
        rendered = await render_handoff(run, manifest, packet, wf=wf)
    except ResearchError as error:
        return 2, [f"❌ {error}"]
    material = tool_material(Cache(run["program"], root=resolved_root), run, packet, rendered)
    row, agent = run.get("row") or {}, run_asker(run)
    prompt = build_prompt(
        material["bundle"],
        card=row.get("card"),
        prior=None,
        current=None,
        hint=run.get("hint"),
        now=time.time() if now is None else now,
        state=row.get("state"),
        thread=material["thread"] or None,
        gathered=material["gathered"] or None,
        **({"asker": agent} if agent else {}),
    )
    ceiling, tokens = int(numbers["ceiling"]), opus_tokens(prompt)
    rows = rendered.get("items") or []
    handoff = len(rendered.get("text") or "") + len(rendered.get("outsideText") or "")
    counts = [
        f"{sum(not r.get('packet') and r['status'] != 'missing' for r in rows)} from outside the packet",
        f"{sum(bool(r.get('packet')) and r['status'] not in ('missing', 'omitted') for r in rows)} from the packet",
        f"{sum(r['status'] == 'omitted' for r in rows)} left out as already in the packet",
    ]
    earlier = rendered.get("earlier") or []
    lines = [
        f"Hand-off: {handoff:,} characters rendered, about {opus_tokens(handoff):,} tokens ({', '.join(counts)}"
        + (f"; earlier {', '.join(map(str, earlier))}" if earlier else "")
        + ").",
        f"First message: about {tokens:,} of {ceiling:,} tokens (C, this size's ceiling; {len(prompt):,} characters).",
        f"Room left: about {ceiling - tokens:,} tokens ({int((ceiling - tokens) * CHARS_PER_TOKEN):,} characters)."
        if tokens <= ceiling
        else "Room left: none.",
    ]
    if wf is not None:
        overhead = await _answer_overhead(run, prompt, wf)
        lines.append(f"Answering brief and clauses: about {overhead:,} tokens, not counted against the ceiling.")
    gaps = rendered.get("gaps") or []
    lines += [f"Gap: {gap.get('kind')} {gap.get('locator')}: {gap.get('reason')}" for gap in gaps] or ["Gaps: none."]
    if tokens > ceiling:
        over = tokens - ceiling
        lines.append(
            f"Over by about {over:,} tokens ({int(over * CHARS_PER_TOKEN):,} characters): trim or summarize "
            "your hand-off, then measure again."
        )
        return 1, lines
    return 0, lines


def main(argv: list[str] | None = None) -> int:
    """Boom runner CLI:
    - ``--run ID`` (worker child or direct claim): claims via Boom.claim_run under own PID witness
      and runs execute_claimed_run (queued->launching) or publish_claimed_run (recover_publish).
    - ``--publish-only --run ID``: claims recover_publish under own PID witness and publishes.
    - ``--queue --program TARGET``: enqueues a queued run via Boom.enqueue_run with zero spawn.
    - ``--measure ID``: measures a tool-mode gatherer hand-off against the answering ceiling.
    """
    from oc_view_cache import POLICY, ROOT, SCRATCH, Cache, account_key, effective_hint, tool_numbers
    from oc_view_summary import DEFAULT_MODEL, model_choice

    parser = argparse.ArgumentParser(
        description="Boom worker runner: claim and execute/publish under own PID witness, queue runs, or measure manifests"
    )
    parser.add_argument("--program", help="target program handle or recorded session socket")
    parser.add_argument("--run", help="run id to claim and execute (or recover-publish) in this process")
    parser.add_argument("--queue", action="store_true", help="enqueue a queued Boom run without spawning a worker")
    parser.add_argument("--programless", action="store_true", help="explicitly declare a programless Boom run")
    parser.add_argument("--exclusions", default=None, help="comma-separated excluded model families for --programless")
    parser.add_argument("--hint", default=None, help="question hint (tool mode)")
    parser.add_argument("--refresh", action="store_true", help="force full rebuild")
    parser.add_argument("--operation-id", default=None, help="stable operation id for dedup")
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--scratch", type=Path, default=SCRATCH)
    parser.add_argument(
        "--publish-only",
        action="store_true",
        help="claim recover_publish under this process's witness and publish retained generation",
    )
    parser.add_argument(
        "--measure",
        metavar="RUN",
        help="render RUN's gatherer manifest as the owner will and print its size against ceiling C",
    )
    args = parser.parse_args(argv)

    if args.measure:
        async def measured():
            from oc_seal import SealClient

            async with SealClient() as wf:
                return await measure(args.measure, root=args.root, wf=wf)

        code, lines = asyncio.run(measured())
        print("\n".join(lines), file=sys.stderr if code == 2 else sys.stdout)
        return code

    if args.run:
        try:
            outcome = claim_and_run(
                args.run,
                root=args.root,
                scratch=args.scratch,
                publish_only=bool(args.publish_only),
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

    if args.publish_only:
        parser.error("--publish-only requires --run")

    if not args.program and not args.programless:
        parser.error("provide --run ID, --measure ID, or --program TARGET (or --programless)")

    hint = effective_hint(args.hint)
    tool = hint is not None
    prog_uuid = "programless" if args.programless else canonical_program(args.program, root=args.root)
    cache = Cache(prog_uuid, root=args.root, scratch=args.scratch)
    if tool:
        tools = tool_numbers(None)
        key = account_key(cache.directory.name, hint, tools=True)
        configuration = {"mode": "tools", "policy": POLICY}
        mode = "tools"
    else:
        tools = None
        model, effort = model_choice(DEFAULT_MODEL)
        key = account_key(cache.directory.name, None)
        configuration = {"model": model, "effort": effort, "policy": POLICY}
        mode = "summary"

    try:
        result = request(
            cache,
            key=key,
            configuration=configuration,
            row={"handle": args.program or "programless", "title": args.program or "programless"},
            hint=hint,
            mode=mode,
            refresh=bool(args.refresh),
            tools=tools,
            operation_id=args.operation_id,
            programless=bool(args.programless),
            exclusions=args.exclusions,
            synchronous=not args.queue,
        )
    except Exception as error:
        if _is_wake_signal_error(error):
            print(f"boom_wake_signal_failed: {error}", file=sys.stderr)
            return 1
        raise
    if args.queue:
        if result and result.get("runId"):
            print(result["runId"])
            return 0
        return 1
    return 0 if result and result.get("state") == "ready" else 1


if __name__ == "__main__":
    raise SystemExit(main())
