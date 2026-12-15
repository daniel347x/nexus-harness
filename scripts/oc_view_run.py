#!/usr/bin/env python3
"""One detached boom run owner: measures the program packet, routes and builds one account.

Foreground requests claim or join a small local receipt. Preparation and the
sealed writer run here, with a new process session, DEVNULL stdio and no inherited
descriptors. The sealed writer builds the standing account only: under the budget it reads
the whole packet (direct); over it a gatherer selects (gathered), a delta on its previous
account when its update is due. Every question is a tool run (one boom, look or ask:
[ap:UZA2ED] §4). A follow-up question (follow_up, in the foreground) carries its earlier
questions and their answers, attached verbatim: the combiner reads whole answers, or past the
guard the gatherer chooses (offer_thread).
Tool mode (a run with ``tools``, mode ``tools``; specification [ap:GMOCN3] §3, §7.7) always runs the
gatherer on its route (direct, job outside, at or under the size's budget D; gathered, job select,
over it), after the packet with its earlier records and the other-sources index, then one answering
agent (oc_view_answer.answer) in place of the sealed writer, its first message never over the
ceiling C. A question asked again ([ap:NO3P6I] §1.8): within its hour the stored answer; later an update
run checks the records against its cut without a model call, then shows it unchanged or builds a delta
(one answering seat, no gatherer; a full build on a trigger, the old answer attached); a near-repeat
is a delta on the selector's base; --refresh a full build.
Publication is local; text callers may attach marker-only APs. Old receipts and entries
with mode ``research`` (the removed --research) stay readable until the sweep takes them.
The existing ``seat wait --socket`` surface reads these same receipts.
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
import subprocess
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

TERMINAL = {"ready", "failed"}
HERE = Path(__file__).resolve().parent


def load_json(path, default=None):
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else default
    except (OSError, ValueError):
        return default


def write_json(path, value):
    """Unique temporary names keep simultaneous own publications coherent."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        temp.write_text(json.dumps(value, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def process_start(pid):
    """Linux process incarnation, not PID reuse or an elapsed-time lease: the shared ``proc_witness`` read, returned
    as the string the stored receipts keep (``ownerStart``). A zombie, dead or absent pid has no witness."""
    from proc_witness import proc_witness
    seen = proc_witness(int(pid)) if isinstance(pid, int) else None
    return str(seen["start_ticks"]) if seen else None


def _boot_id():
    """This boot's id, beside the owner start tick: a witness from another boot can never match."""
    from proc_witness import boot_id
    return boot_id()


# ----------------------------------------------------------------------------- SQLite authority helpers
# The Boom state is authoritative: writes go through Boom CAS commands, reads through read-only Store
# snapshots (the Room facade where it answers the question) and the immutable disk blobs it points at.

@contextlib.contextmanager
def _room():
    """One read-only Room (Store.reader) for a Boom query; always closed."""
    from engine.room import Room
    room = Room.open()
    try:
        yield room
    finally:
        room.store.close()


@contextlib.contextmanager
def _boom(clock=None):
    """One writable Store and its Boom CAS writer."""
    from engine.prog.boom import Boom
    from engine.store import Store
    with Store.open() as store:
        yield Boom(store, clock=clock or time.time)


RUN_COLUMNS = {
    "state": "state", "route": "route", "kind": "kind",
    "gatherer_state": "gatherer_state", "gathererState": "gatherer_state",
    "gatherer_session": "gatherer_session", "sessionId": "gatherer_session",
    "gatherer_socket": "gatherer_socket", "gathererSocket": "gatherer_socket",
    "gatherer_completed_at": "gatherer_completed_at", "gathererCompletedAt": "gatherer_completed_at",
    "manifest_path": "manifest_path", "manifestPath": "manifest_path",
    "manifest_sha256": "manifest_sha256", "manifestSha256": "manifest_sha256",
    "manifest_bytes": "manifest_bytes", "manifestBytes": "manifest_bytes",
    "writer_kind": "writer_kind", "writerKind": "writer_kind",
    "writer_model": "writer_model", "writerModel": "writer_model",
    "writer_effort": "writer_effort", "writerEffort": "writer_effort",
    "writer_seconds": "writer_seconds", "writerSeconds": "writer_seconds",
    "writer_state": "writer_state", "writerState": "writer_state",
    "writer_completed_at": "writer_completed_at", "writerCompletedAt": "writer_completed_at",
    "generation_path": "generation_path", "generationPath": "generation_path",
    "generation_sha256": "generation_sha256", "generationSha256": "generation_sha256",
    "coverage_status": "coverage_status", "coverageStatus": "coverage_status",
    "is_partial": "is_partial", "isPartial": "is_partial",
}


def _stage(cache, run, *, clock=None, **changes):
    """Commit one run update through Boom.record_stage; non-column fields go to detail_json."""
    columns, detail = {}, {}
    for name, value in changes.items():
        column = RUN_COLUMNS.get(name)
        if column:
            columns[column] = value
        else:
            detail[name] = value
    if not columns and not detail:
        return run
    with _boom(clock=clock) as boom:
        boom.record_stage(run["runId"], **columns, detail_patch=detail or None,
                          now=(clock() if callable(clock) else clock))
    run.update(changes)
    return run


def _save_run(cache, run, **changes):
    """Compatibility shim for the old receipt merge: every field now commits through Boom.record_stage."""
    return _stage(cache, run, **changes)


def _progress(cache, run, **changes):
    """A gatherer progress report: its phase, session, socket and the finished manifest's own SHA-256."""
    state = changes.pop("phase", None)
    path = changes.pop("manifestPath", None) or changes.pop("manifest_path", None)
    stage = {}
    if path:
        target = Path(str(path))
        try:
            data = target.read_bytes()
        except OSError:
            data = None
        if data is not None:
            stage.update(manifest_path=str(target), manifest_sha256=hashlib.sha256(data).hexdigest(),
                         manifest_bytes=len(data), gatherer_state="completed",
                         gatherer_completed_at=time.time())
    if changes.get("sessionId"):
        stage["gatherer_session"] = changes.pop("sessionId")
    if changes.get("gathererSocket"):
        stage["gatherer_socket"] = changes.pop("gathererSocket")
    if state:
        stage["state"] = state
    _save_run(cache, run, **stage, **changes)


def _run_view(row):
    """One prog_boom_runs row (or Room projection) as the legacy run dictionary this module reads."""
    detail = row.get("detail") if isinstance(row.get("detail"), dict) else {}
    if not detail and row.get("detail_json"):
        try:
            detail = json.loads(row["detail_json"])
        except (TypeError, ValueError):
            detail = {}
    if not isinstance(detail, dict):
        detail = {}
    configuration = {"model": row.get("config_model"), "effort": row.get("config_effort"),
                     "policy": row.get("config_policy")}
    if (row.get("mode") == "tools" and row.get("config_model") == "tools"
            and row.get("config_effort") == "tools"):
        configuration = {"mode": "tools", "policy": row.get("config_policy")}
    view = dict(detail)
    view.update({
        "runId": row.get("run_id") or row.get("runId"),
        "run_id": row.get("run_id") or row.get("runId"),
        "key": row.get("account_key"),
        "program": row.get("program_uuid"),
        "programHandle": row.get("program"),
        "target": detail.get("target") or row.get("program"),
        "state": row.get("state"),
        "kind": row.get("kind"),
        "mode": detail.get("mode") or row.get("mode"),
        "hint": detail.get("hint", row.get("hint")),
        "route": row.get("route"),
        "refresh": bool(row.get("refresh")),
        "regather": bool(detail.get("regather")),
        "reason": detail.get("reason"),
        "configuration": configuration,
        "is_standing": bool(row.get("is_standing")),
        "record_id": row.get("record_id"),
        "noGeneration": bool(row.get("no_generation")),
        "quotaRefused": bool(row.get("quota_refused")),
        "fullOwed": bool(row.get("full_owed") or detail.get("fullOwed")),
        "ownerPid": row.get("owner_pid"), "ownerStart": row.get("owner_start"),
        "ownerBootId": row.get("owner_boot_id"),
        "callerSession": row.get("caller_session"), "callerRuntime": row.get("caller_runtime"),
        "startedAt": row.get("started_at"), "finishedAt": row.get("finished_at"),
        "nextAutomaticAt": row.get("retry_eligible_at") if row.get("retry_eligible_at") is not None
        else detail.get("nextAutomaticAt"),
        "error": row.get("error_detail"), "errorCode": row.get("error_code"),
        "failedStage": row.get("failed_stage"),
        "publicationState": row.get("publication_state"),
        "gathererState": row.get("gatherer_state"), "writerState": row.get("writer_state"),
        "sessionId": row.get("gatherer_session"), "manifestPath": row.get("manifest_path"),
        "gathererSocket": row.get("gatherer_socket"),
        "generation_path": row.get("generation_path"), "generation_sha256": row.get("generation_sha256"),
        "keepUnder": detail.get("keepUnder") or detail.get("keep_under") or [],
        "localPublished": bool(detail.get("localPublished")) or row.get("publication_state") == "published",
        "markers": detail.get("markers") or [], "usage": detail.get("usage") or {},
        "retry_eligibility": row.get("retry_eligibility"),
        "scratch": detail.get("scratch") or detail.get("scratch_dir"),
    })
    return view


def _run_row(run_id):
    from engine.prog.boom import Boom
    from engine.store import Store
    with Store.reader() as store:
        return Boom.read_run(store, run_id)


def _run_get(cache, run_id):
    row = _run_row(run_id)
    return _run_view(row) if row else None


def _latest_run(cache, key=None):
    """The newest real run for the account; seeded fixture receipts (detail fixture) are never a live update."""
    from engine.prog.boom import Boom
    from engine.store import Store
    with Store.reader() as store:
        rows = Boom.list_recent_runs(store, cache.program_uuid, key)
    for row in rows:
        view = _run_view(row)
        if not view.get("fixture"):
            return view
    return None


def _account_entry(cache, key, *, store=None):
    """One internal cadence entry from Boom's fail-closed, off-lock body/cut read."""
    from engine.prog.boom import Boom
    from engine.store import Store
    with contextlib.nullcontext(store) if store is not None else Store.reader() as reader:
        row = Boom.read_account_entry(reader, cache.program_uuid, key, verify_blobs=True, root=cache.root)
    if row is None:
        return None
    try:
        detail = json.loads(row.get("detail_json") or "{}")
    except (TypeError, ValueError):
        detail = {}
    if not isinstance(detail, dict):
        detail = {}
    entry = {
        "program": row.get("program") or cache.program_uuid,
        "hint": row.get("hint"),
        "mode": detail.get("mode") or ("tools" if row.get("is_standing") == 0 and row.get("hint") else "summary"),
        "configuration": {"model": row.get("published_model"), "effort": row.get("published_effort"),
                          "policy": row.get("published_policy")},
        "deltaCount": int(row.get("delta_count") or 0),
        "lastFullAt": row.get("last_full_at"),
        "purposeFingerprint": row.get("purpose_fingerprint"),
        "record": row.get("record_id"),
        "recordId": row.get("record_id"),
        "is_standing": int(row.get("is_standing") or 0),
        "retry_eligible_at": row.get("retry_eligible_at"),
        "lastUseAt": row.get("last_used_at"),
        "attempt": {"state": row.get("last_attempt_state"), "at": row.get("last_attempt_at"),
                    "nextAutomaticAt": row.get("retry_eligible_at"),
                    "error": row.get("last_attempt_error"),
                    "quotaRefused": row.get("last_attempt_state") == "quota_refused",
                    "failedStage": row.get("last_attempt_failed_stage"),
                    "errorCode": row.get("last_attempt_error_code")},
    }
    if row.get("coverage_detail_json"):
        try:
            entry["coverage"] = json.loads(row["coverage_detail_json"])
        except (TypeError, ValueError):
            pass
    for name in ("build", "thread", "asker", "cardPurpose", "investigator", "compactText", "purposeSources",
                 "reportVersions", "watermark", "manifest", "dependencies", "estimatedTokens", "localPublished",
                 "previousAt", "standalone", "promptAuthor", "delta", "markers", "readRetries"):
        if name in detail:
            entry[name] = detail[name]
    if detail.get("checked_at") is not None:
        entry["checked"] = {"at": detail.get("checked_at"), "runId": detail.get("checked_run_id")}
    if "text" in row:
        meta = detail.get("account_meta") if isinstance(detail.get("account_meta"), dict) else {}
        account = {key: value for key, value in meta.items() if key not in ("text", "status")}
        account.update({"status": "ready", "text": row["text"], "at": meta.get("at", row.get("published_at"))})
        account.update({name: value for name, value in (
            ("model", row.get("published_model")), ("effort", row.get("published_effort")),
            ("seconds", row.get("published_seconds"))) if value is not None})
        entry["account"] = account
        if "cut" in row:
            entry["cut"] = row["cut"]
    return entry


def _entries(cache):
    """Every account of the program as internal entries, from read-only SQLite + immutable blobs."""
    from engine.prog.boom import Boom
    from engine.store import Store
    with Store.reader() as store:
        rows = Boom.read_program_accounts(store, cache.program_uuid)
        return {row["account_key"]: entry for row in rows
                if (entry := _account_entry(cache, row["account_key"], store=store)) is not None}


def _entry(cache, key):
    return _account_entry(cache, key)


def _display(cache, key, entries=None):
    """The requested usable account, else the newest standing/usable fallback, mirroring the retired JSON read."""
    from oc_view_cache import _fallback, _usable
    entries = _entries(cache) if entries is None else entries
    requested = entries.get(key)
    if _usable(requested):
        return key, requested
    fallback = _fallback(entries)
    return (fallback, entries[fallback]) if fallback is not None else (None, None)


def _program_meta(cache, handle=None):
    """The canonical program record (program string and aliases) through the read-only Room facade."""
    try:
        with _room() as room:
            answer = room.resolve_boom_program(handle or cache.program_uuid)
    except Exception:  # noqa: BLE001 - identity is optional for display; a missing store is no answer
        return {}
    return (answer.get("data") or {}) if answer.get("ok") else {}


_BOOM_REGISTERED_SOURCES = frozenset({"aliases", "programs"})


def _ensure_program(cache, program):
    """Resolve the program or register it once (Boom.register_program); returns its display program string.

    Only a `prog_boom_programs`/alias resolution counts as registered: a program that exists only in the Meta
    index (its resolved `source` names the Meta program table) is registered here with zero Workflowy I/O, so its
    first request claims normally."""
    from engine.prog.boom import AliasConflictError, BoomNotMigrated
    meta = _program_meta(cache)
    if meta.get("program") and meta.get("source") in _BOOM_REGISTERED_SOURCES:
        return meta["program"]
    prog_str = str(meta.get("program") or program)
    aliases = [str(cache.program_uuid), str(program), prog_str,
               *[str(a) for a in (meta.get("aliases") or []) if a]]
    try:
        with _boom() as boom:
            boom.register_program(cache.program_uuid, prog_str, aliases=aliases)
    except BoomNotMigrated:
        raise
    except AliasConflictError:
        # Another program already owns this display handle: this program keeps the UUID as its own string.
        with _boom() as boom:
            boom.register_program(cache.program_uuid, str(cache.program_uuid), aliases=[str(cache.program_uuid)])
        return str(cache.program_uuid)
    except Exception as error:  # noqa: BLE001 - a concurrent registration of the same identity re-reads the record
        meta = _program_meta(cache)
        if meta.get("program") and meta.get("source") in _BOOM_REGISTERED_SOURCES:
            return meta["program"]
        raise error
    return prog_str


def _tenures(cache, handle):
    """Conductor tenures for recent_messages from Program Core (never a stored JSON registry copy)."""
    try:
        with _room() as room:
            answer = room.tenures(f"program:{handle}")
            items = answer.get("items") or []
            if items or not answer.get("error"):
                return items
            detail = room.program(handle).get("data") or {}
            return detail.get("tenures") or detail.get("registry") or []
    except Exception:  # noqa: BLE001 - an unreadable registry is no messages, never a failed display
        return []


def _failure_stage(run):
    """(failed_stage, error_code) for one uncaught owner error, by the stage the receipt had reached."""
    state = run.get("state")
    if state in ("gathering", "gathered"):
        return "gatherer", "gatherer_error"
    if state in ("rendering", "summarizing", "generating"):
        return "writer", "writer_error"
    if state == "publishing":
        return "publication", "publication_error"
    return "owner", "owner_error"


def _draft(run):
    """The run's committed generation draft, verified by its stored SHA-256, or None.

    Both the path and its SHA-256 are required: an uncommitted scratch draft is never a generation."""
    path = run.get("generation_path")
    expected_sha = run.get("generation_sha256")
    if not path or not expected_sha:
        return None
    try:
        data = Path(path).read_bytes()
    except OSError:
        return None
    if hashlib.sha256(data).hexdigest() != str(expected_sha):
        return None
    try:
        value = json.loads(data.decode("utf-8"))
    except (UnicodeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _write_draft(scratch, account, bundle, packet, base):
    """Atomically write and fsync the scratch draft (never an operational receipt; SQLite holds path + SHA-256)."""
    path = Path(scratch) / "draft.json"
    data = (json.dumps({"account": account, "bundle": bundle, "packet": packet, "base": base},
                       ensure_ascii=False, indent=1) + "\n").encode("utf-8")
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


def owner_alive(run):
    from proc_witness import witness_matches
    return witness_matches({"pid": run.get("ownerPid"), "start_ticks": run.get("ownerStart"),
                            "boot_id": run.get("ownerBootId")}) is True


def owner_gone(run, *, root=None) -> bool:
    """True only for a receipt that is not terminal and has no running owner: its witness (ownerPid, ownerStart) names
    no live, non-zombie process, read again from SQLite. Nothing finishes such a receipt until a look (request)
    resumes its owner, so a waiter reports it instead of re-arming forever. Unreadable is never proof: False."""
    from proc_witness import witness_matches
    if not run or run.get("state") in TERMINAL or not run.get("program") or not run.get("runId") or \
            witness_matches({"pid": run.get("ownerPid"), "start_ticks": run.get("ownerStart"),
                             "boot_id": run.get("ownerBootId")}) is True:
        return False
    latest = _run_get(None, run["runId"])
    return bool(latest) and latest.get("state") not in TERMINAL and \
        witness_matches({"pid": latest.get("ownerPid"), "start_ticks": latest.get("ownerStart"),
                         "boot_id": latest.get("ownerBootId")}) is not True



def _normal(handle):
    value = str(handle).strip()
    return value.upper() if re.fullmatch(r"\[ap:[a-z0-9]+\]", value, re.I) else value.lower()


async def _resolve(handle):
    from oc_view import Workflowy
    async with Workflowy(lightweight=True) as wf:
        return json.loads(await wf.call("node", "resolve", {"node_handle": handle}))


def canonical_program(handle, *, root=None, resolve=None):
    """Join aliases by canonical identity from SQLite; only a total local miss probes Workflowy once.

    `Room.resolve_boom_program` answers every registered alias, program string, UUID and unique hex prefix with zero
    Workflowy I/O and zero program JSON. A first unknown alias is committed by `Boom.register_program` with the
    resolved UUID and AP-ID as aliases, so the next look is local. The pre-migration gate raises BoomNotMigrated.
    """
    from engine.prog.boom import AliasConflictError, BoomNotMigrated
    try:
        with _room() as room:
            answer = room.resolve_boom_program(handle)
    except BoomNotMigrated:
        raise
    except Exception:  # noqa: BLE001 - a missing store is a local miss, then one Workflowy identity read
        answer = {"ok": False, "error": {"code": "not_found", "message": "no local program identity"}}
    data = answer.get("data") if isinstance(answer.get("data"), dict) else {}
    if answer.get("ok") and data.get("program_uuid"):
        puuid = str(data["program_uuid"]).lower()
        if data.get("source") in _BOOM_REGISTERED_SOURCES:
            return puuid
        prog_str = str(data.get("program") or handle)
        aliases = [str(handle), puuid, prog_str, *[str(a) for a in (data.get("aliases") or []) if a]]
        try:
            with _boom() as boom:
                boom.register_program(puuid, prog_str, aliases=aliases)
        except BoomNotMigrated:
            raise
        except AliasConflictError:
            with _boom() as boom:
                boom.register_program(puuid, puuid, aliases=[puuid])
        except Exception:  # noqa: BLE001 - concurrent registration of same UUID re-reads
            meta = _program_meta_from_handle(puuid)
            if meta.get("program_uuid") and meta.get("source") in _BOOM_REGISTERED_SOURCES:
                return str(meta["program_uuid"]).lower()
            raise
        return puuid
    error = answer.get("error") or {}
    if error.get("code") == "boom_migration_pending":
        raise BoomNotMigrated(error.get("message") or "Boom SQLite migration pending")
    if error.get("code") not in (None, "not_found", "invalid_argument", "unknown_coverage"):
        raise RuntimeError(error.get("message") or "The program's canonical identity could not be read.")
    reply = (resolve or (lambda h: asyncio.run(_resolve(h))))(handle)
    identifier = reply.get("resolved_uuid") or reply.get("uuid")
    if not identifier and len(reply.get("candidates") or []) == 1:
        identifier = reply["candidates"][0].get("uuid")
    if not identifier:
        raise RuntimeError("The program's canonical identity could not be read; its core/card remains available.")
    identifier = str(identifier).lower()
    ap_id = reply.get("ap_id")
    try:
        with _boom() as boom:
            boom.register_program(identifier, str(ap_id or handle),
                                  aliases=[str(handle), identifier, *([str(ap_id)] if ap_id else [])])
    except BoomNotMigrated:
        raise
    except Exception:  # noqa: BLE001 - a concurrent registration of the same identity is already the answer
        meta = _program_meta_from_handle(handle)
        if meta.get("program_uuid"):
            return str(meta["program_uuid"]).lower()
        raise
    return identifier


def _program_meta_from_handle(handle):
    try:
        with _room() as room:
            answer = room.resolve_boom_program(handle)
    except Exception:  # noqa: BLE001
        return {}
    return (answer.get("data") or {}) if answer.get("ok") else {}



def _purpose(card):
    # Card clock/revision changes are not a changed purpose.
    return hashlib.sha256(str(((card or {}).get("purpose") or {}).get("text") or "").encode("utf-8")).hexdigest()


def _row_data(row, window):
    from oc_view_summary import state_text
    entry = getattr(row, "entry", None)
    return {"handle": row.handle, "title": row.title, "card": getattr(row, "card", None),
            "lead": getattr(row, "lead", None), "number": getattr(row, "number", None),
            "conductors": getattr(entry, "conductors", []) or [], "members": getattr(entry, "members", []) or [],
            "leads": getattr(entry, "leads", []) or [], "numbers": getattr(entry, "numbers", {}) or {},
            "state": state_text(row, window)}


def _row(data):
    entry = SimpleNamespace(**{k: data.get(k) or ({} if k == "numbers" else [])
                               for k in ("conductors", "members", "leads", "numbers")})
    return SimpleNamespace(**{k: data.get(k) for k in ("handle", "title", "card", "lead", "number")}, entry=entry)


# @beacon[
#   id=oc-view-run@spawn_owner,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Spawn the detached Python Boom run owner (`oc.sh view_run --program ... --run ...`) in a new session with devnull stdio so callers never hold its pipes open, returning (pid, process_start).,
# ]
def spawn_owner(cache, run, *, popen=None):
    """Do not leave an App communicate() caller holding this owner's pipes open."""
    from oc_view_cache import SCRATCH
    command = ["bash", str(HERE / "oc.sh"), "view_run", "--program", run["program"], "--run", run["runId"],
               "--root", str(cache.directory.parent), "--scratch", str(getattr(cache, "scratch", SCRATCH))]
    process = (popen or subprocess.Popen)(command, cwd=str(HERE.parent), stdin=subprocess.DEVNULL,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                         close_fds=True, start_new_session=True)
    return process.pid, process_start(process.pid)


def _caller_now():
    """(runtime, session id) of the calling conversation: its runtime by nearest ancestor (oc_doorbell.nearest_runtime)
    and that runtime's own id from its environment, the receipt's callerRuntime and callerSession; (None, None) at a
    terminal. Never read from the question or a flag."""
    from oc_doorbell import nearest_runtime
    runtime = nearest_runtime(os.environ)
    return runtime, os.environ.get("CC_CONTEXT_EXECUTION_ID" if runtime == "claude" else "OPENCODE_SESSION_ID") or None


def _keep_under(run, parents) -> bool:
    """Append `--keep-under` targets to the receipt's keepUnder (each once, as given): the starter's and every
    joiner's, which the owner writes the answer node under at publication. True when the receipt changed."""
    kept = [parent for parent in run.get("keepUnder") or [] if isinstance(parent, str)]
    known = {_normal(parent) for parent in kept}
    added = [parent for parent in dict.fromkeys(str(p).strip() for p in parents or [] if str(p).strip())
             if _normal(parent) not in known]
    if added:
        run["keepUnder"] = kept + added
    return bool(added)


ASKER_KINDS = {"lead seat": "lead_seat"}


def asker_of(cache, run, *, identify=None) -> dict:
    """Who asked a question run ([ap:NO3P6I] §1.5) → {kind, session, runtime, program, own}: oc_managers.caller_identity
    on the receipt's callerSession and callerRuntime, as result_parent resolves the caller (a Manager's fork is
    `fork`, a lead seat `lead_seat`); a --prompt-author run is `prompt_author`; no session id is `unknown`, an
    unreadable one `session`. `own`: the asker's program is this program. Never raises."""
    session, runtime = run.get("callerSession") or None, run.get("callerRuntime") or None
    who = {}
    if session:
        try:
            if identify is None:
                from oc_managers import caller_identity as identify
            env = {"CC_CONTEXT_EXECUTION_ID" if runtime == "claude" else "OPENCODE_SESSION_ID": session}
            who = identify(env, runtime=runtime) or {}
        except Exception:  # noqa: BLE001 - an unreadable identity is a bare session, never a guess
            who = {}
    kind = "fork" if who.get("fork") else ASKER_KINDS.get(who.get("kind"), who.get("kind"))
    kind = "prompt_author" if run.get("promptAuthor") else kind or ("session" if session else "unknown")
    program = who.get("program") or None
    meta = _program_meta(cache)
    names = {_normal(name) for name in [run.get("target"), run.get("programHandle"), run.get("program"),
                                         meta.get("program"), *(meta.get("aliases") or [])] if name}
    return {"kind": kind, "session": session, "runtime": runtime, "program": program,
            "own": bool(program) and _normal(program) in names}


def _asker_now(cache):
    """Who asks a question now, as the selector's marks need it: an agent's {"kind", "own"?} (oc_view_cache.agent_asker
    on asker_of, from the caller's own environment, _caller_now), or None for Dan (his Manager, a fork, no session)."""
    runtime, session = _caller_now()
    if not session:
        return None
    from oc_view_cache import agent_asker
    return agent_asker(asker_of(cache, {"callerSession": session, "callerRuntime": runtime}))


def _record_id(run) -> str:
    """The permanent slim record a run's publication writes: its own run id (each cycle is its own run)."""
    return run["runId"]


def _join(run, *, prompt_author=False, standalone=False):
    """Record a caller joining an active run for its key (request): a session other than the starter is kept in
    "joined" ({"session", "runtime", "promptAuthor"}, each once), so the briefs prepared after it name it as waiting
    (oc_view_answer.waiting_seats); an ask by Dan (neither --prompt-author nor --standalone) sets "humanJoined", so the
    answer is never stored as a prompt author's alone (_entry_after). True when the receipt changed."""
    runtime, session = _caller_now()
    author = bool(prompt_author)
    changed = False
    if not author and not standalone and run.get("promptAuthor") and not run.get("humanJoined"):
        run["humanJoined"] = changed = True
    starter = (run.get("callerSession") or None, bool(run.get("promptAuthor")))
    joined = [row for row in run.get("joined") or [] if isinstance(row, dict)]
    if (session or author) and (session, author) != starter and \
            (session, author) not in {(row.get("session"), bool(row.get("promptAuthor"))) for row in joined}:
        run["joined"] = [*joined, {"session": session, "runtime": runtime, "promptAuthor": author}]
        changed = True
    return changed


def _record_cached_operation(cache, *, operation_id, latest, base, key, program, mode,
                             configuration, no_chinese, hint, answer_agent, research_agent, now):
    """Durably bind operation_id to an existing cached run in prog_boom_operations before returning."""
    if not operation_id:
        return
    from engine.prog.boom import Boom
    from engine.store import Store
    candidates = []
    if latest and latest.get("runId") and latest.get("state") == "ready":
        candidates.append(latest["runId"])
    for k in dict.fromkeys(x for x in (key, (base or {}).get("key") if isinstance(base, dict) else None) if x):
        with Store.reader() as store:
            published = Boom.account_published_run(store, cache.program_uuid, k)
        if published:
            candidates.append(published)
    if isinstance(base, dict) and base.get("recordId"):
        candidates.append(base["recordId"])
    if latest and latest.get("runId"):
        candidates.append(latest["runId"])
    target_run_id = next((rid for rid in dict.fromkeys(candidates) if _run_row(rid) is not None), None)
    if not target_run_id:
        return
    with _boom(clock=lambda: now) as boom:
        boom.record_operation(
            operation_id, target_run_id, program_uuid=cache.program_uuid, program=program,
            account_key=key, mode=mode, config_model=configuration["model"],
            config_effort=configuration["effort"], config_policy=configuration["policy"],
            no_chinese=bool(no_chinese), hint=hint, answer_agent=answer_agent,
            research_agent=research_agent, now=now)


def _has_recoverable_publish(cache, key, configuration, *, no_chinese=False, refresh=False):
    """Return the kind of an unpublished completed generation eligible for recover_publish, or None."""
    from engine.prog.boom import Boom
    from engine.store import Store
    with Store.reader() as store:
        return Boom.has_recoverable_publish(
            store, cache.program_uuid, key, config_model=configuration["model"],
            config_effort=configuration["effort"], config_policy=configuration["policy"],
            no_chinese=no_chinese, refresh=refresh)


# @beacon[
#   id=oc-view-run@request,
#   slice_labels=opc-basic,opc-boom,
#   kind=ast,
#   comment=Claims or joins one run in Boom's SQLite authority: durable operation_id dedup (a cached hit binds its operation_id to the existing run through record_operation), the one compatible active run joined (refresh upgrades it to a full rebuild; join merges keepUnder/joined/humanJoined but not noChinese), a cooldown only an explicit refresh bypasses, an unpublished completed generation detected before the no-op return and resumed by claim_run as recover_publish, and a new launching run whose account exists in the same transaction. Caller identity (_caller_now) reads only Claude/OpenCode env vars (omitting AGY_CONTEXT_EXECUTION_ID, so Neon askers record as Dan). The owner witness attaches typed through Boom.attach_owner (replace_dead only on a recover_publish claim). No JSON receipt is written.,
# ]
def request(cache, *, key, configuration, row, hint=None, mode="summary", refresh=False, probe=None,
            json_mode=False, now=None, start=None, check_unknown=False, research_agent=None, thread=None,
            standalone=False, no_chinese=False, tools=None, answer_agent=None, helper_agent=None, check_model=None,
            combiner_model=None, prompt_author=False, keep_under=None, base=None, operation_id=None):
    """Claim, join, recover or cool down one SQLite run; no expensive observation happens here.

    `thread` is a follow-up's selection (follow_up), carried on the run for the owner to attach;
    `standalone` (a legacy --standalone receipt's, on --wait-on) is carried for the stored entry and --wait-on;
    `no_chinese` (the no-Chinese rule) is carried for the owner's gatherer and --wait-on;
    `prompt_author` (--prompt-author) is carried as "promptAuthor" for the stored entry, the briefs and --wait-on;
    `keep_under` (--keep-under) goes on the run's keepUnder, a joiner's appended (_keep_under), for the owner to
    write the answer node under at publication; `operation_id` is Boom's durable dedup identity for one request.
    The caller, from its own environment (_caller_now), is the run's callerRuntime and callerSession; a caller
    joining an active run is recorded on it (_join), so its provenance and its wait are never lost.

    Tool mode (`tools`: the size's tool_numbers; mode "tools"): the run also carries "tools", "answerAgent",
    "helperAgent", "checkModel" and "combinerModel", none of them in `configuration`. `base` (question_base: the
    earlier answer this question builds on) decides by question_action ([ap:NO3P6I] §1.8): the same words within
    their hour start no run; older, or a near-repeat, start an update run (kind "delta") whose owner checks the
    records and then reuses the stored answer, builds the delta or a full build; no base, or `refresh`, a full build.
    A failed key still waits its hour. A question is always a tool run: one without tool mode is a ValueError."""
    from oc_view_cache import POLICY, SCRATCH, choose_action, effective_hint, question_action, tool_numbers
    now = time.time() if now is None else now
    configuration = configuration or {}
    if effective_hint(hint) is not None and not (tools or mode == "tools"):
        raise ValueError("a question is answered in tool mode: request it with tools (observe does)")
    tool = bool(tools) or mode == "tools"
    if tool:
        tools = tools if isinstance(tools, dict) else tool_numbers(None)
        mode = "tools"
        configuration = {"model": str(configuration.get("model") or "tools"),
                         "effort": str(configuration.get("effort") or "tools"),
                         "policy": str(configuration.get("policy") or POLICY)}
    program = _ensure_program(cache, row["handle"])
    entry = _entry(cache, key) or {}
    latest = _latest_run(cache, key)
    decided = question_action(base, refresh=refresh, now=now) if tool and hint is not None else None
    attempt = entry.get("attempt") or {}
    waiting = attempt.get("state") in ("failed", "quota_refused") and (attempt.get("nextAutomaticAt") or 0) > now
    if decided and decided["kind"] is None:
        _record_cached_operation(
            cache, operation_id=operation_id, latest=latest, base=base, key=key, program=program,
            mode=mode, configuration=configuration, no_chinese=no_chinese, hint=hint,
            answer_agent=answer_agent, research_agent=research_agent, now=now)
        return latest
    if decided and decided["kind"] == "delta" and not waiting:
        action = {"kind": "delta", "regather": False, "reason": decided["reason"]}
    else:
        action = choose_action(entry, configuration, probe=probe, refresh=refresh, now=now)
        if decided and action.get("kind") and not refresh:
            action["reason"] = decided["reason"]
    retrying = bool(attempt.get("nextAutomaticAt", 0) and attempt["nextAutomaticAt"] > now)
    if not action.get("kind") and check_unknown and not retrying and (probe or {}).get("changed") is None:
        action = {"kind": "probe", "regather": False,
                  "reason": "Known account shown immediately; checking program metadata in the background."}
    if not action.get("kind"):
        recover_kind = _has_recoverable_publish(
            cache, key, configuration, no_chinese=bool(no_chinese), refresh=bool(refresh))
        if recover_kind:
            action = {"kind": recover_kind, "regather": False,
                      "reason": "Recovering retained unpublished generation."}
    if not action.get("kind"):
        _record_cached_operation(
            cache, operation_id=operation_id, latest=latest, base=base, key=key, program=program,
            mode=mode, configuration=configuration, no_chinese=no_chinese, hint=hint,
            answer_agent=answer_agent, research_agent=research_agent, now=now)
        return latest
    identifier = uuid.uuid4().hex
    scratch = Path(getattr(cache, "scratch", SCRATCH)) / identifier
    detail = {"target": row["handle"], "title": row.get("title"), "row": row, "json": json_mode,
              "researchAgent": research_agent, "hint": hint, "mode": mode, "kind": action["kind"],
              "regather": action.get("regather", False), "reason": action.get("reason"),
              "refresh": bool(refresh), "scratch": str(scratch), "scratch_dir": str(scratch),
              "previousAt": (entry.get("account") or {}).get("at")}
    if thread:
        detail["thread"] = thread
    if standalone:
        detail["standalone"] = True
    if no_chinese:
        detail["noChinese"] = True
    if prompt_author and hint is not None:
        detail["promptAuthor"] = True
    if tool:
        detail.update({"tools": tools, "answerAgent": answer_agent, "helperAgent": helper_agent,
                       "checkModel": check_model, "combinerModel": combiner_model})
    if tool and isinstance(base, dict) and (base.get("usable") or base.get("recordId")):
        detail["base"] = dict(base)
    if hint is not None:
        _keep_under(detail, keep_under)
    caller_runtime, caller_session = _caller_now()
    with _boom(clock=lambda: now) as boom:
        claimed = boom.claim_run(
            program_uuid=cache.program_uuid, program=program, account_key=key, is_standing=not tool,
            mode=mode, kind=action["kind"], config_model=configuration["model"],
            config_effort=configuration["effort"], config_policy=configuration["policy"],
            no_chinese=bool(no_chinese), refresh=bool(refresh), hint=hint,
            answer_agent=answer_agent, research_agent=research_agent, operation_id=operation_id,
            caller_session=caller_session, caller_runtime=caller_runtime, detail=detail,
            run_id=identifier, now=now)
        if claimed.get("action") == "cooldown":
            return None
        run = _run_view(claimed.get("run")) if claimed.get("run") else {}
        if claimed.get("action") == "joined":
            if hint is not None:
                _join(run, prompt_author=prompt_author, standalone=standalone)
                _keep_under(run, keep_under)
                merge = {name: run.get(name) for name in ("joined", "humanJoined", "keepUnder")
                         if run.get(name) not in (None, [], False)}
                if merge:
                    boom.claim_run(program_uuid=cache.program_uuid, program=program, account_key=key,
                                   is_standing=not tool, mode=mode, kind=action["kind"],
                                   config_model=configuration["model"],
                                   config_effort=configuration["effort"],
                                   config_policy=configuration["policy"], no_chinese=bool(no_chinese),
                                   refresh=bool(refresh), hint=hint, answer_agent=answer_agent,
                                   research_agent=research_agent, detail=merge, now=now)
            return _run_get(cache, run.get("runId")) or run
        is_recovery = claimed.get("action") == "recover_publish"
        try:
            pid, witness = (start or spawn_owner)(cache, run)
            if pid is not None and witness is not None:
                boom.attach_owner(run["runId"], int(pid), str(witness), _boot_id(),
                                  replace_dead=is_recovery, now=now)
        except OSError as error:
            boom.record_failure(run["runId"], failed_stage="launch", error_code="owner_spawn_failed",
                                error_detail=str(error), set_cooldown=True, now=now)
    return _run_get(cache, run.get("runId")) or run


def update_wire(run, *, json_mode=False):
    """One receipt projection; JSON never exposes a text caller's marker AP."""
    if not run:
        return None
    from oc_view_now import wire_time
    result = None if json_mode else next(iter(run.get("markers") or []), None)
    doorbell = ({"kind": "socket", "target": result,
                 "argv": ["seat", "wait", "--socket", result, "--max", "3000"], "requiresCallerWait": True}
                if result else None)
    wire = {"runId": run["runId"], "kind": "full" if run.get("kind") == "probe" else run.get("kind"),
            "state": run.get("state"), "result": result, "sessionId": run.get("sessionId"),
            "startedAt": wire_time(run.get("startedAt"), seconds=True),
            "finishedAt": wire_time(run.get("finishedAt"), seconds=True),
            "nextAutomaticAt": wire_time(run.get("nextAutomaticAt"), seconds=True),
            "doorbell": doorbell, "usage": run.get("usage") or {}, "error": run.get("error"),
            "failedStage": run.get("failedStage"), "errorCode": run.get("errorCode"),
            "gathererState": run.get("gathererState"), "writerState": run.get("writerState"),
            "publicationState": run.get("publicationState")}
    if run.get("readRetries"):  # lost Workflowy replies the owner re-sent (_watch_replies); absent otherwise
        wire["readRetries"] = [{**retry, "sentAt": wire_time(retry.get("sentAt"), seconds=True),
                                "lostAt": wire_time(retry.get("lostAt"), seconds=True)}
                               for retry in run["readRetries"] if isinstance(retry, dict)]
    return wire


def _packet_metadata(cache):
    # Instant display reads metadata only, not the large gathering.md body.
    return load_json(cache.directory / "gathering.json", {})


# @beacon[
#   id=oc-view-run@follow_up,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=The question combiner's entry point, run in the foreground before the key (every question is a tool question): the program's last ten stored questions (one per distinct words, never these same words; plus Dan's own newest three when a prompt author's questions pushed them out, and who asked each when an author's is among them or asks now) go to one sealed selector call (combine_questions) only when they changed since these words were last matched; it sees whole answers on its combiner model (default claude-opus-5-5:xhigh) while the ten questions and answers stay within THREAD_GUARD_TOKENS, and past it no call is made and the gatherer chooses from all ten (offer_thread writes them); the selector's base and related are attached together, oldest first (related, selected), and the base's key is kept as base (null on the bypass and on a failed call; B3 gives it its delta meaning); the decision is kept per words (threads.json, words|tools) and follow_up_key turns it into the answer's key; a failed call answers the question on its own.,
# ]
def follow_up(cache, hint, *, title=None, now=None, combiner=None, combiner_model=None, prompt_author=False):
    """Which earlier questions this question needs: the tool decision, or None (no question, or no earlier question
    with a usable answer).

    The candidates are earlier_questions' rows (the newest ten, plus Dan's own newest three when agents' questions
    pushed them out); an offered row an agent asked carries "asker" ({"kind", "own"?}; "promptAuthor" too when
    it is the prompt author). The combiner is told who asks the new question: `prompt_author` (--prompt-author)
    makes it the author's, else the caller's own identity (_asker_now: an agent's, or None for Dan). The decision
    stays per words: the same words share it whoever asks them.

    The decision is kept per question's words with the candidates it saw (Cache.save_thread, key `words|tools`),
    so a re-ask, a --wait's second look or a --wait-on reuses it without a call until another question is
    answered. It is the record the run carries as run["thread"] (contract [ap:547BDB] §6): "candidates",
    "offered" (each candidate's n, key, question, at and answer characters; "path" None until offer_thread
    writes it in the run's scratch), "selected" (the keys attached, also as "related", with their "questions"),
    "base" (the selector's base among them, or None), "selectedBy" and "bypass", and "block" (None until
    offer_thread). Within THREAD_GUARD_TOKENS (the candidates' questions and whole answers) the combiner reads whole
    answers on `combiner_model` (MODEL[:EFFORT], default TOOL_COMBINER_MODEL) and replies {"base", "related"}
    (combine_questions, contract [ap:NO3P6I] §1.7): both are attached, the base whole like a related answer, oldest
    first, so the key covers every attached question; "selectedBy" "combiner". Past it no call is made: "bypass"
    True, "selectedBy" "gatherer", "base" None. A selector failure is {"related": [], "base": None, "error": ...,
    "tools": True}, never kept: the question stands alone. A kept decision from before the base reads as base None.
    """
    from oc_view_cache import THREAD_GUARD_TOKENS, account_key, earlier_questions, effective_hint, opus_tokens
    hint = effective_hint(hint)
    if hint is None:
        return None
    candidates = earlier_questions(_entries(cache), hint)
    if not candidates:
        return None
    words, seen = account_key(cache.directory.name, hint) + "|tools", [row["key"] for row in candidates]
    saved = cache.load_thread(words)
    if saved and saved.get("candidates") == seen and isinstance(saved.get("related"), list):
        return saved if "base" in saved else {**saved, "base": None}
    if combiner is None:
        from oc_view_summary import combine_questions as combiner
    answers = [row["entry"]["account"]["text"] for row in candidates]
    offer = {"tools": True, "guardTokens": opus_tokens(sum(len(row["hint"]) + len(text)
                                                           for row, text in zip(candidates, answers))),
             "offered": [{"n": number, "key": row["key"], "question": row["hint"], "at": row["at"],
                          "characters": len(text), "path": None,
                          **({"asker": row["asker"]} if row.get("asker") else {}),
                          **({"promptAuthor": True} if row.get("promptAuthor") else {})}
                         for number, (row, text) in enumerate(zip(candidates, answers), 1)], "block": None}
    if offer["guardTokens"] > THREAD_GUARD_TOKENS:
        # Too long for one combiner call: the gatherer chooses from all of them, under the same bar.
        decision = {"candidates": seen, "related": [], "questions": [], **offer, "selected": [], "base": None,
                    "selectedBy": "gatherer", "bypass": True}
    else:
        try:
            from oc_view_summary import combiner_choice
            name, effort = combiner_choice(combiner_model)
            asker = None if prompt_author else _asker_now(cache)
            with writer_slot(cache.directory.parent):
                choice = combiner(hint, candidates, name, title=title, effort=effort,
                                  **({"author": True} if prompt_author else {"asker": asker} if asker else {}))
            base, chosen = choice.get("base"), {choice.get("base"), *(choice.get("related") or [])}
        except Exception as error:
            return {"candidates": seen, "related": [], "base": None,
                    "error": (str(error) or type(error).__name__)[:300], "tools": True}
        related = [row for row in candidates if row["key"] in chosen]  # base ∪ related, oldest first, candidates only
        decision = {"candidates": seen, "related": [row["key"] for row in related],
                    "questions": [row["hint"] for row in related],
                    "base": base if base in {row["key"] for row in related} else None}
        decision.update(offer, selected=decision["related"], selectedBy="combiner", bypass=False,
                        combinerModel=f"{name}:{effort}")
    try:
        cache.save_thread(words, decision, now=now)
    except OSError:
        pass  # an unsaved decision only costs the next call its selector
    return decision


def follow_up_key(program, hint, thread, *, tools=False):
    """The answer's key from follow_up's decision (None: no earlier questions, or a --standalone question).

    Ordinary: the combiner's picks join the question's key, as always. Tool mode ([ap:GMOCN3] §11): the picks
    with the "tools" marker; on the bypass every offered key ({"all": keys}), so the key never depends on what
    the gatherer later picks; a failed or absent decision is the question's own tool key."""
    from oc_view_cache import account_key
    thread = thread or {}
    if not (tools or thread.get("tools")):
        return account_key(program, hint, thread=list(thread.get("related") or []))
    if thread.get("bypass"):
        return account_key(program, hint, thread={"all": [row["key"] for row in thread.get("offered") or []]}, tools=True)
    return account_key(program, hint, thread=None if thread.get("error") else list(thread.get("selected") or []),
                       tools=True)


# @beacon[
#   id=oc-view-run@offer_thread,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Tool mode's earlier questions, offered in the run's scratch before the gatherer starts: every candidate follow_up offered is written whole (its question and stored answer) to earlier/01.md … 10.md and given that path, and run["thread"]["block"] becomes what the gatherer is shown: on the bypass all of them, an answer over 4,000 characters elided to its first 2,500 and last 1,000 around its path (elided_block), otherwise one line for each candidate the combiner did not attach (safety_net_lines); then up to 40 older slim records beyond them (older_questions: one per distinct words, never these words or a candidate's), written whole the same way and shown one line each naming the record (older_lines), so nothing asked is out of reach; an agent's question is marked with who asked it (its asker); saved on the receipt; a run with neither keeps its thread as it is.,
# ]
def offer_thread(cache, run):
    """Fill run["thread"]'s "path"s and "block" in the run's scratch (contract [ap:547BDB] §6) and return it.

    Each offered candidate is written whole to ‹scratch›/earlier/NN.md from the stored entries; one no longer
    stored keeps "path" None and is left out of the block. The older questions ([ap:NO3P6I] §1.6, older_questions)
    follow them, numbered on, each with "older", "recordId" and "record" (its path), written from its slim record;
    a run with no candidates gets a thread for them alone. Already offered (a block, and every file still there: an
    owner restarting while the gatherer may be reading them) is returned as it is."""
    from oc_view_cache import _usable, agent_asker, effective_hint
    from oc_view_summary import _earlier_section, _row_asker, elided_block, older_lines, safety_net_lines
    thread = run.get("thread")
    if thread is not None and (not isinstance(thread, dict) or not isinstance(thread.get("offered"), list)):
        return thread
    if isinstance(thread, dict) and isinstance(thread.get("block"), str) and \
            all(row.get("path") is None or Path(row["path"]).is_file() for row in thread["offered"]):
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
        path.write_text(_earlier_section(row["n"], row["question"], row["at"], text, asker=_row_asker(row))
                        + "\n", encoding="utf-8", newline="\n")
        offered.append({**row, "characters": len(text), "path": str(path)})
        rows.append({**offered[-1], "text": text})
    selected = set((thread or {}).get("selected") or [])
    block = elided_block(rows) if (thread or {}).get("bypass") else \
        safety_net_lines([row for row in rows if row["key"] not in selected])
    olds = []
    for number, record in enumerate(older, len(candidates) + 1):
        asker = agent_asker(record.get("asker"))
        path = folder / f"{number:02d}.md"
        path.write_text(_earlier_section(number, effective_hint(record["question"]), record.get("answeredAt"),
                                         record["answer"], asker=asker) + "\n", encoding="utf-8", newline="\n")
        olds.append({"n": number, "key": record.get("key"), "question": effective_hint(record["question"]),
                     "at": record.get("answeredAt"), "characters": len(record["answer"]), "path": str(path),
                     "older": True, "recordId": record["runId"], "record": str(cache.question_path(record["runId"])),
                     **({"asker": asker} if asker else {}),
                     **({"promptAuthor": True} if (asker or {}).get("kind") == "prompt_author" else {})})
    olds = [row for row in olds if row["key"]]
    block = "\n\n".join(part for part in (block, older_lines(olds, bar=not block)) if part)
    base = thread if isinstance(thread, dict) else {"candidates": [], "related": [], "questions": [], "tools": True,
                                                    "selected": [], "selectedBy": None, "bypass": False}
    _save_run(cache, run, thread={**base, "offered": offered + olds, "block": block})
    return run["thread"]


def older_questions(cache, hint, offered_words, *, limit=None) -> list[dict]:
    """The older questions ([ap:NO3P6I] §1.6): the program's slim records beyond the combiner's candidates, the newest
    record for each distinct words, never these words or an offered candidate's, at most OLDER_QUESTIONS (the
    newest), oldest first. A legacy --standalone question is among them like any other."""
    from oc_view_cache import OLDER_QUESTIONS, effective_hint
    hint = effective_hint(hint)
    if hint is None:
        return []
    skip, newest = {hint, *(effective_hint(words) for words in offered_words)}, {}
    for record in cache.questions():  # newest first
        words = effective_hint(record.get("question"))
        if words is None or words in skip or words in newest or not record.get("answer", "").strip():
            continue
        newest[words] = record
    rows = list(newest.values())[:OLDER_QUESTIONS if limit is None else limit]
    return rows[::-1]


def _selection(thread) -> set:
    """The earlier questions a stored answer's key was built with (its entry's thread record): the selector's picks,
    or on the bypass every candidate it offered (follow_up_key's {"all": …}); older lines never join a key."""
    thread = thread if isinstance(thread, dict) else {}
    if thread.get("bypass"):
        return {row.get("key") for row in thread.get("offered") or [] if isinstance(row, dict) and not row.get("older")}
    return set(thread.get("selected") if isinstance(thread.get("selected"), list) else thread.get("related") or [])


# @beacon[
#   id=oc-view-run@question_base,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=The earlier answer a question builds on, read in the foreground without a model call: the same words, the stored answer under its own key, else the newest tool answer to exactly these words whose attached earlier questions are all still attached now (so a bare "tell me more about that" never builds on another thread's answer), else a swept answer's slim record (attached as related to the full build); a near-repeat, the selector's base (thread["base"]) when its entry is usable. question_action decides from it.,
# ]
def question_base(cache, key, hint, thread, *, entries=None) -> dict | None:
    """{"key", "sameWords", "usable", "at", "when", "checkedAt", "recordId", "question", "partial", "swept"} or None.

    The same words: `key`'s own usable entry; else the newest usable tool answer to these words under another key whose
    selection (_selection) is within this decision's (the selector now also attaches answers that came later); else,
    when the heavy entry aged out, the newest slim record under `key` (usable False, swept True). A near-repeat: the
    selector's `base` key with a usable entry. "checkedAt" is the last check that found the records unchanged since the
    answer (the owner's `checked`), when newer than the answer."""
    from oc_view_cache import _usable, effective_hint, is_partial, record_id
    from oc_view_summary import _asked
    hint = effective_hint(hint)
    if hint is None:
        return None
    entries = _entries(cache) if entries is None else entries
    thread = thread if isinstance(thread, dict) and not thread.get("error") else {}

    def row(found_key, entry, same):
        account = entry["account"]
        checked = (entry.get("checked") or {}).get("at") if isinstance(entry.get("checked"), dict) else None
        at = account.get("at")
        return {"key": found_key, "sameWords": same, "usable": True, "at": at, "when": _asked(at),
                "checkedAt": checked if checked and at and checked > at else None,
                "recordId": record_id(found_key, entry), "question": effective_hint(entry.get("hint")),
                "partial": is_partial(account), "swept": False}
    if _usable(entries.get(key)):
        return row(key, entries[key], True)
    now = set(thread.get("selected") or []) | ({r.get("key") for r in thread.get("offered") or []
                                                 if isinstance(r, dict) and not r.get("older")}
                                                if thread.get("bypass") else set())
    same = [(found, entry) for found, entry in entries.items()
            if found != key and entry.get("mode") == "tools" and _usable(entry)
            and effective_hint(entry.get("hint")) == hint and _selection(entry.get("thread")) <= now]
    if same:
        found, entry = max(same, key=lambda pair: (pair[1]["account"].get("at") or 0, pair[0]))
        return row(found, entry, True)
    if _usable(entries.get(thread.get("base"))):
        return row(thread["base"], entries[thread["base"]], False)
    record = next((r for r in cache.questions() if r.get("key") == key and str(r.get("answer") or "").strip()), None)
    if record:
        return {"key": key, "sameWords": True, "usable": False, "at": record.get("answeredAt"),
                "when": _asked(record.get("answeredAt")), "checkedAt": None, "recordId": record["runId"],
                "question": effective_hint(record.get("question")), "partial": bool(record.get("partial")),
                "swept": True}
    return None


def _same_words(entries, hint):
    """(key, entry) of the newest usable ordinary answer (the sealed writer's, in any thread) to exactly these words,
    or None: what a tool question shows while its own answer builds ([ap:GMOCN3] §2.3)."""
    from oc_view_cache import _usable, effective_hint
    found = [(key, entry) for key, entry in (entries or {}).items()
             if hint is not None and _usable(entry) and entry.get("mode") != "tools"
             and effective_hint(entry.get("hint")) == hint]
    return max(found, key=lambda pair: (pair[1]["account"].get("at") or 0, pair[0]), default=None)


# @beacon[
#   id=oc-view-run@observe,
#   slice_labels=opc-basic,opc-boom,
#   kind=ast,
#   comment=Serve the requested account or its labelled stand-in and native messages before quota, reading every account from the SQLite projection and Conductor tenures from Room.tenures/Program Core. Preserve standing cadence and tool-question threads deltas asker and publication provenance, add the exact retryEligibility projection, and carry explicit agent requests and the no-Chinese rule unchanged to the owner; an unconditional read-path touch/sweep is gone (only a debounced non-standing Boom.touch).,
# ]
def observe(row, window, *, model, effort, hint=None, mode="summary", refresh=False, json_mode=False,
            cache=None, now=None, probe=None, start=None, live_reader=None, marker=None, research_agent=None,
            combiner=None, standalone=False, no_chinese=False, tools=None, answer_agent=None, helper_agent=None,
            check_model=None, combiner_model=None, collected=None, prompt_author=False, keep_under=None, keeper=None,
            operation_id=None):
    """Foreground account observation. No gathering, research agent or account writer is called here; a
    question may make one small follow-up selector call (follow_up) when earlier questions changed.
    `mode` is the request, "summary" or "tools" (anything else reads as "summary"); it is recorded, never keyed.
    `standalone` (only a legacy --standalone receipt's, on --wait-on: the flag itself is ignored) makes no selector
    call, so that receipt's second look keeps its key. `keep_under` (--keep-under, a question only) keeps the
    answer as a node under each target (keep_answer): a stored answer at once (`keeper`, default keep_lines), a
    build's on its receipt for the owner to write at publication; the rows are the result's "kept".
    `prompt_author` (--prompt-author) is an ordinary question in
    the same thread and key, marked as the program's prompt author's: the combiner is told so, the run carries it
    (request), and its look never claims an answer for Dan; Dan's own look at the same words does (Cache.touch
    `human`). `no_chinese` (--no-chinese), or a company-facing
    program (oc_view_research.NO_CHINESE_PROGRAMS), puts the build under the no-Chinese rule, which every
    seat is checked against at start. Explicit requests stay explicit; the owner resolves ladder defaults once.

    With no question this is the standing account. `collected` maps the program to a run ID after a wait,
    so this read can show the check or replacement that just ran without launching a second check.
    A question is always a tool question (`tools`: the size's oc_view_cache.tool_numbers, the default size when
    absent; mode "tools" alone means the same): follow_up makes the tool decision (whole answers on
    `combiner_model`; past the guard the gatherer chooses), the key is follow_up_key's tool key, and the run is
    mode "tools" with configuration {mode: tools, policy}, carrying `answer_agent`, `helper_agent`, `check_model`
    and `combiner_model` beside it (request). Its earlier answer (question_base) decides with question_action
    ([ap:NO3P6I] §1.8): the same words' stored answer is shown at once; past its hour (or its last unchanged check's)
    an update run checks the records and the answer is labelled meanwhile; after a check that found nothing changed
    it carries UNCHANGED_LINE. While a new answer builds, a near-repeat's base answer is shown, labelled, else the
    ordinary answer to the same words, else the standing account, else nothing but the building line, never an
    unrelated question's answer. `model` and `effort` (the sealed writer's) play no part in a tool run."""
    from oc_view_cache import Cache, POLICY, account_key, effective_hint, newest_standing, tool_numbers
    from oc_view_research import company_facing
    from oc_view_story import recent_messages
    from oc_view_summary import summary_result
    now = time.time() if now is None else now
    hint = effective_hint(hint)
    standalone = bool(standalone) and hint is not None  # without a question the flag does nothing
    prompt_author = bool(prompt_author) and hint is not None  # nor this one
    authored = {"prompt_author": True} if prompt_author else {}
    cache = cache or Cache(canonical_program(row.handle))
    no_chinese = bool(no_chinese) or company_facing(cache.directory.name, row.handle)
    tool = bool(tools) or mode == "tools" or hint is not None  # a question is a tool question ([ap:UZA2ED] §4)
    mode = "tools" if tool else "summary"
    if tool:
        tools = tools if isinstance(tools, dict) else tool_numbers(None)
    if no_chinese:
        if tool:
            from oc_view_research import helper_agent_choice
            helper_agent = helper_agent_choice(helper_agent, no_chinese=True)
    if tool:
        thread = (follow_up(cache, hint, title=getattr(row, "title", None), now=now, combiner=combiner,
                            combiner_model=combiner_model, **authored)
                  if hint is not None and not standalone else None)
        related = list((thread or {}).get("related") or [])
        key = follow_up_key(cache.directory.name, hint, thread, tools=True)
        configuration = {"mode": "tools", "policy": POLICY}
        # A tool decision rides on the run even with nothing picked: its offer (the safety net, the bypass) is the gatherer's.
        carried = thread if thread and not thread.get("error") and (related or thread.get("tools")) else None
        # The earlier answer this question builds on ([ap:NO3P6I] §1.8): the same words' stored answer, or the
        # selector's base for a near-repeat, or a swept answer to these words (attached as related to a full build).
        base = question_base(cache, key, hint, thread) if hint is not None and not standalone else None
    else:
        # The standing account (no question): the sealed writer's own key and configuration.
        thread, related, carried, base = None, [], None, None
        key = account_key(cache.directory.name, None)
        configuration = {"model": model, "effort": effort, "policy": POLICY}
    stored = base if base and base["sameWords"] and base["usable"] else None  # the stored answer to these words
    entries = _entries(cache)
    requested = entries.get(key)
    displayed_key, displayed = _display(cache, key, entries)
    if stored and stored["key"] != key:
        # The same words' stored answer under another thread's key whose attachments are all still attached.
        displayed_key, displayed = stored["key"], entries.get(stored["key"])
    elif tool and displayed_key != key:
        # While the tool answer builds: a near-repeat's base answer, else the ordinary answer to these same words, else
        # the standing account, else no stand-in at all (only the building line): never an unrelated question's answer.
        stand_in = newest_standing(entries)
        near = (base["key"], entries.get(base["key"])) if base and not base["sameWords"] and base["usable"] else None
        displayed_key, displayed = near if near and near[1] else _same_words(entries, hint) or (
            (stand_in, entries[stand_in]) if stand_in else (None, None))
    live = (live_reader or recent_messages)(row, registry=_tenures(cache, row.handle), now=now,
                                           since_account=((displayed or {}).get("account") or {}).get("at"))
    purpose_changed = bool(requested and requested.get("cardPurpose") is not None and
                           requested["cardPurpose"] != _purpose(getattr(row, "card", None)))
    probe = {**(probe or {}), "changed": (probe or {}).get("changed"),
             "purposeChanged": purpose_changed or (probe or {}).get("purposeChanged", False)}
    receipt = (collected or {}).get(cache.directory.name) if not tool else None
    run = _run_get(cache, receipt) if receipt else None
    if not run or run.get("key") != key:
        run = request(cache, key=key, configuration=configuration, row=_row_data(row, window), hint=hint, mode=mode,
                      refresh=refresh, probe=probe, json_mode=json_mode, now=now, start=start,
                      check_unknown=probe.get("changed") is None, research_agent=research_agent,
                      thread=carried, standalone=standalone, no_chinese=no_chinese, **authored,
                      **({"keep_under": keep_under} if keep_under and hint is not None else {}),
                      operation_id=operation_id,
                      **({"tools": tools, "answer_agent": answer_agent, "helper_agent": helper_agent,
                          "check_model": check_model, "combiner_model": combiner_model, "base": base} if tool else {}))
    # Start ordinary work first. Optional text notification is never its dependency.
    if not json_mode and run and run.get("kind") != "probe" and run.get("state") not in TERMINAL and not run.get("markers"):
        try:
            run = (marker or attach_marker)(cache, run)
        except Exception as error:
            run = {**run, "warning": f"Text wait marker unavailable ({error}); rerun view to poll the local update."}
    own = bool(displayed and (displayed_key == key or (stored and displayed_key == stored["key"])))
    kept = _keep_now(cache, key, displayed if own else None, run, keep_under, keeper, stored_key=displayed_key) \
        if keep_under and hint is not None else []
    account = (displayed or {}).get("account")
    updating = bool(tool and own and run and run.get("key") == key and run.get("state") not in TERMINAL)
    notes = []
    if account:
        result = {**account, "status": "ready", "error": None, "cached": True}
        label = ""
        if own and tool and hint is not None:
            label = _stored_label(stored, run if updating else None, now)
        elif not own and tool and base and not base["sameWords"] and displayed_key == base["key"]:
            label = (f"Showing the stored answer to an earlier question this one nearly repeats (answered {base['when']}: "
                     + json.dumps(brief_words(base.get("question")), ensure_ascii=False) + "); the answer to this "
                     "question, brought up to date from it, is not ready yet.")
            notes.append(label)
        elif not own and tool and hint is not None and effective_hint(displayed.get("hint")) == hint:
            label = ("Showing the ordinary answer to these same words (the sealed writer's); the tool answer to this "
                     "question is not ready yet.")
            notes.append(label)
        elif not own:
            shown = ("the standing account" if displayed.get("hint") is None else "the answer to another question")
            if (displayed.get("configuration") or {}).get("policy") != POLICY:
                shown = "an earlier boom's " + ("standing account" if displayed.get("hint") is None else "answer to another question")
            wanted = "the tool answer to this question" if tool else "the current standing account"
            label = f"Showing {shown}; {wanted} is not ready yet."
            notes.append(label)
        elif not tool and run and run.get("previousAt") == account.get("at"):
            from oc_view_now import clock
            delta = run.get("heldChanges")
            if delta:
                eligible = clock(run["nextAutomaticAt"] * 1000)
                label = (f"Cached standing account. Program records may have changed since its source cut; "
                         f"ordinary changes can trigger a rebuild on a look from {eligible} ET.\n\n"
                         "**New or revised records to check** (metadata only):\n"
                         + "\n".join(f"- {handle} · {title}" for handle, title in delta["records"]))
                if delta["omitted"]:
                    label += f"\n- {delta['omitted']} more candidate records."
            elif run.get("state") == "failed":
                label = "Cached standing account; its replacement failed. Check the latest program records."
            elif run.get("state") not in TERMINAL:
                label = ("Cached standing account; checking for newer program records."
                         if run.get("kind") == "probe" else
                         "Cached standing account; its replacement is still being prepared.")
        result["text"] = (label + "\n\n" if label else "") + account["text"]
        if live.get("text"):
            result["text"] += "\n\n" + live["text"]
        if isinstance((displayed or {}).get("investigator"), dict):
            result["investigator"] = displayed["investigator"]
    else:
        failed = run and run.get("state") == "failed"
        quota = bool(((requested or {}).get("attempt") or {}).get("quotaRefused"))
        waiting = ("The tool answer to this question is being prepared in the background; there is no standing "
                   "account to show meanwhile." if tool else "The first account is being prepared in the background.")
        result = summary_result("skipped" if not failed or quota else "unavailable", model=model, effort=effort,
                                error=(run.get("error") if failed else waiting))
    if (thread or {}).get("error"):
        notes.append(f"The question selector was unavailable ({thread['error']}); this question is answered on its own.")
    elif related and not own:
        notes.append(f"This question draws on {len(related)} earlier question(s), attached with their answers: "
                     + "; ".join(json.dumps(q[:120] + ("…" if len(q) > 120 else ""), ensure_ascii=False)
                                 for q in thread.get("questions") or []) + ".")
    elif tool and (thread or {}).get("bypass") and not own:
        notes.append(f"Its {len(thread.get('offered') or [])} earlier questions are too long together for the question "
                     "selector; the gatherer chooses which of them this question needs.")
    if run and run.get("warning"):
        notes.append(run["warning"])
    if run and run.get("error"):
        notes.append("The requested update failed; the displayed account, if any, retains its original provenance.")
    if prompt_author and not _caller_now()[1]:
        notes.append("--prompt-author: this session's id could not be read from its own environment, so the boom's "
                     "agents are told only that the program's prompt author is waiting, not which session it is.")
    packet = _packet_metadata(cache)
    at = (account or {}).get("at")
    if account and isinstance((displayed or {}).get("thread"), dict):
        result["thread"] = displayed["thread"]  # the earlier questions this displayed account was built with
    if kept:
        result["kept"] = kept
    result.update(mode=mode, live=live, update=run, notes=notes, _json=json_mode,
                  coverage=(displayed or {}).get("coverage"), build=(displayed or {}).get("build"),
                  cache={"action": "fallback" if account and not own else "pending" if run and run.get("state") not in TERMINAL else "hit" if account else "none",
                         "reason": (_stored_reason(stored, run, now)
                                    if tool and account and own and not updating else
                                    (run or {}).get("reason") or "Known account; no eligible replacement requested."),
                         "focusMatched": own if account else None,
                         # A tool answer being brought up to date (or checked) while it is shown: --wait waits on it.
                         **({"updating": True} if updating else {}),
                         **({"checkedAt": stored["checkedAt"]} if tool and stored and stored.get("checkedAt") else {}),
                         "displayed": {"mode": displayed.get("mode"), "hint": displayed.get("hint")} if account else None,
                         "watermark": (displayed or {}).get("watermark"), "ageSeconds": max(0, now - at) if at else None,
                         "lastFullAt": (displayed or {}).get("lastFullAt"), "deltaCount": (displayed or {}).get("deltaCount"),
                         "freshness": "observed" if probe.get("changed") is not None else "unknown",
                         "pendingChanges": None if probe.get("changed") is None else bool(probe["changed"]),
                         "gatheringAt": packet.get("gatheredAt"), "gatheringAction": (run or {}).get("gatheringAction")})
    cache.touch(displayed_key, now=now, claim=own and hint is not None and not standalone,
                human=own and hint is not None and not standalone and not prompt_author)
    retry_at = (displayed or {}).get("retry_eligible_at")
    result["retryEligibility"] = {
        "automatic_eligible": retry_at is None or now >= retry_at,
        "retry_eligible_at": retry_at,
        "failed_cooldown_active": retry_at is not None and now < retry_at,
        "explicit_refresh_allowed": True,
    }
    return result


def brief_words(text, limit=120) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _stored_label(stored, run, now) -> str:
    """The line above a stored tool answer shown for its own words ([ap:NO3P6I] §1.8): while an update run is on, what
    it is doing (checking the records, bringing the answer up to date, or rebuilding it in full and why); after a check
    that found nothing changed, UNCHANGED_LINE (with the check's time when it was not this look's); else nothing."""
    from oc_view_cache import UNCHANGED_LINE
    from oc_view_summary import _asked
    stored = stored or {}
    when = stored.get("when") or "its time"
    if run:
        if run.get("kind") == "delta" and run.get("state") in ("launching", "gathering"):
            return (f"Checking whether the program's records changed since this answer ({when}); if they did, it is "
                    f"brought up to date (run {run['runId']}).")
        if run.get("kind") == "delta":
            return (f"The program's records have changed since this answer ({when}); it is being brought up to date "
                    f"(run {run['runId']}).")
        reason = str(run.get("reason") or "").strip()
        return f"This answer ({when}) is being rebuilt in full (run {run['runId']})" + (f": {reason}" if reason else ".")
    checked = stored.get("checkedAt")
    if checked:
        return UNCHANGED_LINE.format(when=when) + (f" Checked {_asked(checked)}." if now - checked > 60 else "")
    return ""


def _stored_reason(stored, run, now) -> str:
    """The JSON cache reason beside a stored tool answer shown for its own words with no update running."""
    from oc_view_cache import UNCHANGED_LINE
    stored = stored or {}
    if stored.get("checkedAt"):
        return UNCHANGED_LINE.format(when=stored.get("when") or "its time")
    if run and run.get("state") == "failed" and run.get("key") and (run.get("nextAutomaticAt") or 0) > now:
        return ("Its update failed: the stored answer is shown, and asking again after the failed attempt's hour tries "
                "again (--refresh asks now).")
    return "Within the hour of this answer: the stored answer."


def _keep_now(cache, key, stored, run, parents, keeper=None, *, stored_key=None) -> list[dict]:
    """observe's --keep-under: a build for this key still running keeps the targets on its receipt (request did), and
    the owner writes them at publication (or, when its check finds nothing changed, the stored answer's): one pending
    row each. Otherwise the stored answer's node is written (or verified) now, from its slim record (written first if
    the entry predates it); `stored_key` is the stored answer's own key when it is another thread's (question_base)."""
    from oc_view_cache import record_id
    if run and run.get("key") == key and run.get("state") not in TERMINAL:
        return [{"parent": parent, "ap": None, "ok": True, "pending": True,
                 "line": f"🧾 Answer under {parent}: written when run {run['runId']} publishes it."} for parent in parents]
    if not stored:
        return [{"parent": parent, "ap": None, "ok": False,
                 "line": f"⚠️ No answer to keep under {parent} yet: this question has no stored answer."}
                for parent in parents]
    key = stored_key or key
    record = record_id(key, stored)
    if cache.load_question(record) is None:
        cache.ensure_question(key)
    return (keeper or keep_lines)(cache, record, list(parents))


def typed_marker(run, *, state=None):
    payload = {"schema_version": 1, "run_id": run["runId"], "program": run["program"],
               "target": run["target"], "mode": run["mode"], "state": state or run.get("state") or "launching"}
    if state in TERMINAL:
        payload.update(publication="acknowledged" if state == "ready" else "failed", error=run.get("error"))
    return "```yaml\nboom_view_run: " + json.dumps(payload, ensure_ascii=False) + "\n```"


def _reply(text):
    value = json.loads(text) if isinstance(text, str) else text
    if not isinstance(value, dict) or value.get("success") is False or value.get("error"):
        raise RuntimeError(f"Workflowy effect not acknowledged: {value}")
    return value


async def result_parent(wf, run):
    from oc_seat import receipt_dock
    from oc_common import newest_manager_session
    caller = run.get("managerSession")
    if not caller and run.get("callerSession"):
        try:
            from oc_managers import caller_identity
            runtime = run.get("callerRuntime")
            env = {"CC_CONTEXT_EXECUTION_ID" if runtime == "claude" else "OPENCODE_SESSION_ID": run["callerSession"]}
            who = await asyncio.to_thread(caller_identity, env, runtime=runtime)
            caller = who.get("stamp")
        except Exception:
            pass
    try:
        parent = await receipt_dock(wf, str(caller), deliberate=True) if caller else None
    except Exception:
        parent = None
    if not parent:
        try:
            from oc_common import primary_manager_session
            configured = primary_manager_session() or ""
            parent = await receipt_dock(wf, configured, deliberate=False) if configured else None
            current = await newest_manager_session(wf) if not parent else None
            if current:
                parent = await receipt_dock(wf, str(current), deliberate=False)
        except Exception:
            parent = None
    if not parent:
        config = _reply(await wf.call("system", "config.get", {}))
        parent = config.get("default_dock_parent_uuid")
    if not parent:
        raise RuntimeError("No known Manager-session Dock or configured capture default is available.")
    return parent


# @beacon[
#   id=oc-view-run@capture,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Captures a text caller's wait marker in the caller's Manager Session receipt Dock: a typed boom_view_run marker for seat wait --socket, never the account.,
# ]
async def _capture(wf, run):
    """The wait marker AP: a stub with the typed marker (typed_marker), never an account copy."""
    params = {
        "parent_handle": await result_parent(wf, run), "name": "⏳ Boom wait · " + (run.get("title") or run["target"]),
        "content": "Pending local account update. This marker never contains the account; rerun view after waiting."
                   + "\n\n" + typed_marker(run), "ap_id": "auto"}
    reply = _reply(await wf.call("anchor", "point.capture", params))
    handle = (reply.get("detail") or {}).get("ap_id") or reply.get("ap_id")
    if not handle:
        raise RuntimeError("Capture returned no AP-ID.")
    return handle


def attach_marker(cache, run, *, capture=None):
    """Best-effort ordinary text stub, never an account copy or a prerequisite for local success."""
    # One notification claim prevents simultaneous text callers creating duplicates.
    with cache.lock("marker-" + run["runId"]):
        run = _run_get(cache, run["runId"]) or run
        if run.get("markers"):
            return run
        async def attach():
            from oc_view import Workflowy
            async with Workflowy(lightweight=True) as wf:
                handle = await _capture(wf, run)
                return handle
        try:
            handle = (capture or (lambda: asyncio.run(attach())))()
            with cache.lock():
                run = _run_get(cache, run["runId"]) or run
                run["markers"] = [handle]
                _stage(cache, run, markers=[handle])
            if run.get("state") in TERMINAL:
                asyncio.run(complete_markers(cache, run))
        except Exception as error:
            with cache.lock():
                run = _run_get(cache, run["runId"]) or run
                run["warning"] = f"Text wait marker unavailable ({error}); rerun view to poll the local update."
                _stage(cache, run, warning=run["warning"])
        return run


async def complete_markers(cache, run, *, wf=None):
    if not run.get("markers"):
        return
    if wf is None:
        from oc_view import Workflowy
        try:
            async with Workflowy(lightweight=True) as client:
                return await complete_markers(cache, run, wf=client)
        except Exception as error:
            _save_run(cache, run, warning=f"Wait marker completion unavailable ({error}); local account readiness is unchanged.")
            return
    warnings = []
    for marker in run.get("markers") or []:
        try:
            _reply(await wf.call("node", "complete", {"node_handle": marker}))
        except Exception as error:
            warnings.append(f"Wait marker {marker} completion unconfirmed ({error}); local account readiness is unchanged.")
    if warnings:
        with cache.lock():
            latest = _run_get(cache, run["runId"]) or run
            latest["warning"] = " ".join(warnings)
            _stage(cache, latest, warning=latest["warning"])
            run["warning"] = latest["warning"]


def _publish_question(cache, run, entry):
    """Write the question's slim record (questions/‹record›.json) beside its just-stored entry: question, answer, who
    asked (run["asker"], asker_of), when. A recovered publication of the same answer keeps the nodes already written."""
    from oc_view_cache import effective_hint, is_partial, question_record
    account, cycles = entry["account"], run.get("priorCycles") or []
    record = question_record(record=entry["record"], program=run["program"], key=run["key"],
                             question=effective_hint(run["hint"]), answer=account["text"],
                             asked_at=(cycles[-1].get("finishedAt") if cycles else None) or run.get("startedAt"),
                             answered_at=account.get("at"), asker=run.get("asker"), partial=is_partial(account))
    existing = cache.load_question(record["runId"])
    if existing and existing.get("answer") == record["answer"]:
        record["nodes"] = existing.get("nodes") or []
    cache.save_question(record)
    return record


async def _verified(wf, handle, record, folder) -> bool:
    """Whether the answer node's note ends with the separator and the stored answer, byte for byte: one exact note-only
    read (node.read output_file) into `folder`, removed after."""
    from oc_view_cache import ANSWER_SEPARATOR
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = folder / f"answer-node-{uuid.uuid4().hex}.md"
    try:
        _reply(await wf.call("node", "read", {"node_handle": handle, "output_file": str(path)}))
        return path.read_bytes().decode("utf-8").endswith(ANSWER_SEPARATOR + record["answer"])
    finally:
        path.unlink(missing_ok=True)


# @beacon[
#   id=oc-view-run@keep_answer,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=The answer node writer ([ap:NO3P6I] §1.3): under each parent, one `🧾 Answer · ‹run› · ‹first words›` Q&A node per (parent, run): its note the header, the question verbatim and after `---` the stored answer byte for byte; an existing node (the slim record's nodes) is verified, never duplicated; each new node recorded in the record at once; verified by an exact note read; a failure is one ⚠️ line, never a failed answer. Called by the detached owner at publication and by the command for a stored answer (--keep-under, --answer RUN).,
# ]
async def keep_answer(cache, record_id, parents, *, wf, folder=None) -> list[dict]:
    """Write or verify the answer node of slim record `record_id` under each of `parents` → one row per parent
    {"parent", "ap", "ok", "line"}: `🧾 Answer [ap:…] under ‹parent›`, or one ⚠️ line. Serialized per record
    (cache.lock("answer-‹record›")), so the owner and a command never write the same node twice. `folder` holds the
    verification read's file (default: the boom's scratch). Never raises for one parent's failure."""
    from oc_view_cache import SCRATCH, answer_note, answer_title
    folder = Path(folder or Path(getattr(cache, "scratch", SCRATCH)) / "answer-nodes")
    rows = []
    with cache.lock("answer-" + record_id):
        record = cache.load_question(record_id)
        if record is None:
            return [{"parent": parent, "ap": None, "ok": False,
                     "line": f"⚠️ No stored answer for run {record_id}: no answer node under {parent}."}
                    for parent in parents]
        program = (_program_meta(cache) or {}).get("handle") or record.get("program")
        for parent in dict.fromkeys(parents):
            known = next((row for row in record["nodes"] if isinstance(row, dict)
                          and _normal(row.get("parent") or "") == _normal(parent) and row.get("ap")), None)
            handle, written = (known or {}).get("ap"), False
            try:
                if handle is None:
                    reply = _reply(await wf.call("anchor", "point.capture", {
                        "parent_handle": parent, "name": answer_title(record),
                        "content": answer_note(record, program), "ap_id": "auto"}))
                    handle = (reply.get("detail") or {}).get("ap_id") or reply.get("ap_id")
                    if not handle:
                        raise RuntimeError("the capture returned no AP-ID")
                    written = True
                    record = cache.load_question(record_id) or record
                    record["nodes"] = [*record["nodes"], {"parent": parent, "ap": handle}]
                    cache.save_question(record)
                ok = await _verified(wf, handle, record, folder)
                line = (f"🧾 Answer {handle} under {parent}" if ok else
                        f"⚠️ The answer node {handle} under {parent} " + ("was written, but its note does not match "
                        if written else "no longer matches ") + f"the stored answer byte for byte; it was not "
                        f"rewritten (oc.sh view --answer {record_id} reads the stored answer).")
            except Exception as error:  # noqa: BLE001 - a node never fails the answer
                ok = False
                line = (f"⚠️ The answer node " + (f"{handle} " if handle else "") + f"under {parent} was not "
                        + ("verified" if handle else "written") + f" ({_brief_error(error)}); the answer itself is "
                        f"stored: oc.sh view --answer {record_id}")
            rows.append({"parent": parent, "ap": handle, "ok": ok, "line": line})
    return rows


def _brief_error(error) -> str:
    text = " ".join((str(error) or type(error).__name__).split())
    return text[:200] + ("…" if len(text) > 200 else "")


def keep_lines(cache, record_id, parents, *, writer=None) -> list[dict]:
    """keep_answer from synchronous code (observe, --answer RUN), with its own Workflowy client; a client that cannot
    open is one ⚠️ row per parent."""
    async def write():
        from oc_view import Workflowy
        async with Workflowy(lightweight=True) as wf:
            return await keep_answer(cache, record_id, parents, wf=wf)
    try:
        return (writer or (lambda: asyncio.run(write())))()
    except Exception as error:  # noqa: BLE001
        return [{"parent": parent, "ap": None, "ok": False,
                 "line": f"⚠️ The answer node under {parent} was not written ({_brief_error(error)}); the answer "
                         f"itself is stored: oc.sh view --answer {record_id}"} for parent in parents]


async def _answer_nodes(cache, run, wf, *, only_new=False, record=None):
    """The owner's answer nodes for this publication: under every keepUnder target (the asker's and each joiner's,
    read from the receipt now), else under the run's own 🧰 Boom answer socket (answerSocket). `only_new` (after
    ready) writes only targets a late joiner added. `record` is the slim record to keep when it is not this run's own
    (a check that found nothing changed keeps the stored answer's). Rows go on the receipt (answerNodes); a failure is
    a warning."""
    latest = _run_get(cache, run["runId"]) or run
    parents = list(latest.get("keepUnder") or []) or ([latest["answerSocket"]] if latest.get("answerSocket") else [])
    record_id = record or _record_id(latest)
    if only_new:
        known = {_normal(row.get("parent") or "") for row in (cache.load_question(record_id) or {}).get("nodes") or []
                 if isinstance(row, dict)}
        parents = [parent for parent in parents if _normal(parent) not in known]
    if not parents:
        return []
    rows = await keep_answer(cache, record_id, parents, wf=wf, folder=Path(run["scratch"]) / "answer-nodes")
    failed = [row["line"] for row in rows if not row["ok"]]
    _save_run(cache, run, answerNodes=[*(latest.get("answerNodes") or [] if only_new else []),
                                       *({key: row[key] for key in ("parent", "ap", "ok")} for row in rows)],
              **({"warning": " ".join(failed)} if failed else {}))
    return rows


@contextlib.contextmanager
def writer_slot(root, *, sleep=time.sleep):
    """Six existing sealed calls across processes/checkouts; preparation never takes a writer slot."""
    from oc_view_summary import PARALLEL
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    held = None
    try:
        while held is None:
            for number in range(PARALLEL):
                fd = os.open(root / f".writer-{number}.lock", os.O_CREAT | os.O_RDWR, 0o600)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    held = fd
                    break
                except BlockingIOError:
                    os.close(fd)
            if held is None:
                sleep(.1)
        yield
    finally:
        if held is not None:
            os.close(held)


READ_RETRIES_KEPT = 50  # the newest lost replies kept on a run; each normally follows an hour of silence


def _watch_replies(wf, cache, run):
    """Record each lost Workflowy reply of this run's client on its receipt (readRetries: call, handle, attempt, sentAt,
    lostAt, error; the newest READ_RETRIES_KEPT), so a gather waiting on a lost reply shows in `oc.sh view` and the
    receipt instead of an hour of silence. Visibility only: workflowy_invocation's retry and the client's socket
    timeout are unchanged. A client that takes no observer is left as it is."""
    def record(event):
        _save_run(cache, run, readRetries=[*(run.get("readRetries") or []), dict(event)][-READ_RETRIES_KEPT:])
    try:
        wf.on_lost_reply = record
    except AttributeError:
        pass
    return wf


def _actual_tokens(account):
    usage = (account or {}).get("usage") or {}
    values = [usage.get(k) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")]
    return sum(v for v in values if isinstance(v, int)) if any(isinstance(v, int) for v in values) else None


def _entry_after(run, previous, account, bundle, base=None):
    """The stored account. The standing account and a question both carry deltas: a delta's entry counts them on its
    base's ("deltaCount", the three-in-a-row trigger) and keeps its base's last full build ("lastFullAt"); `base` is
    the account it built on (the standing account's previous one, a question's earlier answer). A question's full
    build records the earlier questions attached when it is a follow-up, and the same words' earlier answer it
    attached as related when it replaced a delta (build.base, "attached": "related"). A tool answer's build also
    records "tools" (its size's numbers and the hand-off that reached the answering agent, in tokens), "answerer" and,
    for a delta, "delta" (its changes, files and base); a full build's gatherer (investigator: its job, asks and
    hand-off) is kept on both routes, since it always runs (§2.4); a delta has none.
    A question's entry names its slim record ("record", _record_id), which the publication writes beside it
    (_publish_question): the heavy entry ages out, the record never does. A check's `checked` mark never outlives
    the answer it checked."""
    previous, base = previous or {}, base or {}
    delta = run["kind"] == "delta"
    plan = run.get("plan") or {}
    numbers = run.get("tools") if isinstance(run.get("tools"), dict) else None
    attached = {row.get("key") for row in (run.get("threadRecord") or {}).get("attached") or [] if isinstance(row, dict)}
    related = run.get("base") if isinstance(run.get("base"), dict) and run["base"].get("sameWords") and not delta \
        and numbers and run["base"].get("key") in attached else None
    build = {"route": run.get("route"),
             "kind": run["kind"], "request": run.get("mode"), "reason": run.get("reason"),
             "estimatedTokens": plan.get("estimatedTokens"), "changesEstimatedTokens": plan.get("changesEstimatedTokens"),
             "promptEstimatedTokens": run.get("estimatedTokens"), "actualTokens": _actual_tokens(account),
             "base": ({"key": run.get("baseKey"), "at": (base.get("account") or {}).get("at"),
                       **({"record": run["delta"].get("baseRun")} if isinstance(run.get("delta"), dict) else {})}
                      if delta else {"key": related.get("key"), "at": related.get("at"), "record": related.get("recordId"),
                                     "attached": "related"} if related else None),
             "ceiling": run.get("ceiling"), "runId": run["runId"],
             **({"investigator": run["investigator"]} if isinstance(run.get("investigator"), dict) else {}),
             **({"delta": run["delta"]} if delta and isinstance(run.get("delta"), dict) else {})}
    if numbers:
        build["tools"] = {**{name: numbers.get(name) for name in ("size", "budget", "selection", "ceiling")},
                          "handoff": run.get("handoffTokens")}
        if isinstance(account.get("answerer"), dict):
            build["answerer"] = account["answerer"]
    entry = {**previous, "program": run["program"], "hint": run.get("hint"), "mode": run["mode"],
             "account": account, "configuration": run["configuration"], "cut": bundle.get("cut"),
             "purposeFingerprint": bundle.get("purposeFingerprint"), "watermark": bundle.get("watermark"),
             "purposeSources": bundle.get("purposeSources") or previous.get("purposeSources"),
             "reportVersions": bundle.get("reportVersions"), "coverage": bundle.get("coverage"),
             "manifest": [{k: v for k, v in x.items() if k != "text"} for x in bundle.get("items") or []],
             "dependencies": bundle.get("dependencies") or [], "estimatedTokens": plan.get("estimatedTokens"),
             "lastFullAt": (base or previous).get("lastFullAt") if delta else account["at"],
             "deltaCount": int((base or previous).get("deltaCount") or 0) + 1 if delta else 0, "build": build,
             "cardPurpose": _purpose((run.get("row") or {}).get("card")),
             **({"investigator": run["investigator"]} if isinstance(run.get("investigator"), dict) else {}),
             "attempt": {"state": "ready", "at": account["at"], "runId": run["runId"], "nextAutomaticAt": None, "error": None},
             "lastUse": time.time(), **({"compactText": previous.get("compactText")} if run.get("hint") is None else {})}
    if not isinstance(run.get("investigator"), dict) or (run.get("route") == "direct" and not numbers):
        entry.pop("investigator", None)
    entry.pop("builtOnStanding", None)  # an earlier boom's question delta on the standing account, retired
    entry.pop("checked", None)  # a check of the answer this one replaces
    if run.get("threadRecord"):
        entry["thread"] = run["threadRecord"]
    else:
        entry.pop("thread", None)
    # A question's slim record (questions/‹record›.json), the history's own copy of this answer, never swept.
    if run.get("hint") is not None and str(run["hint"]).strip():
        entry["record"] = _record_id(run)
        if isinstance(run.get("asker"), dict):
            entry["asker"] = run["asker"]  # who asked, on the entry too: a backfilled record keeps it
    else:
        entry.pop("record", None)
    # Standalone only while every ask was standalone: an answer Dan already holds stays in his thread.
    if run.get("standalone") and (previous.get("standalone") or not isinstance(previous.get("account"), dict)):
        entry["standalone"] = True
    else:
        entry.pop("standalone", None)
    # A prompt author's only while every ask was the author's: an answer Dan asked for or already holds is his.
    if run.get("promptAuthor") and not run.get("humanJoined") and (
            previous.get("promptAuthor") or not isinstance(previous.get("account"), dict)):
        entry["promptAuthor"] = True
    else:
        entry.pop("promptAuthor", None)
    return entry


def _entry_detail(entry):
    """The non-column part of one account entry, stored verbatim in prog_boom_accounts.detail_json."""
    account = dict(entry.get("account") or {})
    account.pop("text", None)
    patch = {"account_meta": account}
    for name in ("build", "thread", "asker", "standalone", "promptAuthor", "cardPurpose", "investigator",
                 "compactText", "purposeSources", "reportVersions", "watermark", "manifest", "dependencies",
                 "estimatedTokens", "delta", "previousAt", "mode", "hint"):
        if name in entry:
            patch[name] = entry[name]
    checked = entry.get("checked")
    if isinstance(checked, dict):
        patch["checked_at"] = checked.get("at")
        patch["checked_run_id"] = checked.get("runId")
    return patch


# @beacon[
#   id=oc-view-run@owner,
#   slice_labels=opc-basic,opc-boom,
#   kind=ast,
#   comment=The recoverable detached owner loads its run from SQLite (Room projection), supplies the sealed standing writer and its bound quota check only for actual new work, keeps the host-routed answerer for a question, admits one incarnation through the run lock, attaches its typed owner witness through Boom.attach_owner(replace_dead=True) (never detail_json), and records every uncaught failure through Boom.record_failure with its typed stage; the fresh-socket client, wait markers and lost-reply log remain, and no disk sweep runs here.,
# ]
async def owner(cache, run_id, *, wf=None, gather=None, researcher=None, writer=None, quota=None, clock=time.time,
                answerer=None, sources=None):
    """The same lifecycle in both phases, with uncapped source-response transport.
    The default standing writer takes its route at early admission, only when a new generation is needed.
    A tool run calls its host-routed answering agent (`answerer`), never the standing writer.

    The SDK's SSE event limit rejects large complete program inventories and
    disguises that local parse failure as a lost reply. The existing stdlib
    client preserves invocation recovery without that limit. SealClient also
    opens a fresh socket for each original request, avoiding the daemon's idle
    keep-alive closure during research/writer waits without resending effects.
    A stopped gatherer or model return is not publication readiness.
    """
    from oc_view_cache import SCRATCH
    from oc_view_story import gather_program, current_material
    from oc_view_summary import build_prompt, quota_check
    run = _run_get(cache, run_id)
    if not run or run.get("state") in TERMINAL:
        return run
    try:
        with cache.lock("run-" + run_id, blocking=False):
            pid_now = os.getpid()
            start_now = process_start(pid_now)
            boot_now = _boot_id()
            if start_now is not None and boot_now is not None:
                with _boom(clock=clock) as boom:
                    attached = boom.attach_owner(
                        run_id, pid_now, start_now, boot_now, replace_dead=True, now=clock())
                if attached.get("applied"):
                    run["ownerPid"], run["ownerStart"], run["ownerBootId"] = pid_now, start_now, boot_now
            scratch = Path(run.get("scratch") or Path(getattr(cache, "scratch", SCRATCH)) / run_id)
            scratch.mkdir(parents=True, exist_ok=True, mode=0o700)
            _stage(cache, run, clock=clock, scratch=str(scratch))
            if wf is None:
                from oc_seal import SealClient
                async with SealClient() as client:
                    return await _execute(cache, run, _watch_replies(client, cache, run), gather or gather_program,
                                          researcher, writer, quota or quota_check, current_material, build_prompt,
                                          clock, answerer=answerer, sources=sources, bind_quota=quota is None)
            return await _execute(cache, run, _watch_replies(wf, cache, run), gather or gather_program, researcher, writer,
                                  quota or quota_check, current_material, build_prompt, clock,
                                  answerer=answerer, sources=sources, bind_quota=quota is None)
    except BlockingIOError:
        return _run_get(cache, run_id)  # Another incarnation already owns this same run.
    except Exception as error:
        stage, code = _failure_stage(run)
        try:
            with _boom(clock=clock) as boom:
                boom.record_failure(run_id, failed_stage=stage, error_code=code, error_detail=str(error),
                                    set_cooldown=True, quota_refused=bool(run.get("quotaRefused")), now=clock())
        except Exception as storage:  # noqa: BLE001 - the original failure still returns to the caller
            run["warning"] = f"Account failure receipt could not be saved: {storage}"
        await complete_markers(cache, run, wf=wf)
        return _run_get(cache, run_id) or run



async def _purpose_probe(wf, run, previous, metadata):
    """Verify only orientation/assignment when metadata cannot settle a purpose exception.

    A growing quick socket's appended Result is not a changed assignment. These
    reads are behind the immediate display, never an instant changed-AP dump. The
    registry comes from Room's complete tenure history, so the newest Brief is still
    found when the root mirror's own rows are empty; an unreadable Room stays unknown.
    """
    if previous.get("cardPurpose") is not None and previous["cardPurpose"] != _purpose(run["row"].get("card")):
        return True
    sources = previous.get("purposeSources") or []
    if not sources:
        return metadata.get("purposeChanged")
    from oc_view_story import _hash, _read_reference, RESULT
    from oc_common import cached_note
    from oc_view import _all_room_tenures, _record_handle, _record_briefs, _record_number, extract_yaml_block
    try:
        _name, root_note = await cached_note(wf, run["target"])
        parsed = (extract_yaml_block(root_note, "program_interface") or {}).get("program_interface")
        interface = parsed if isinstance(parsed, dict) else {}
        registry = _all_room_tenures(run["target"])
        newest = max(registry, key=_record_number, default={})
        current = set(_record_briefs(newest))
        seed = (interface or {}).get("seed") or {}
        sky = _record_handle(seed.get("skyview"))
        if sky:
            current.add(sky)
        expected = {s.get("handle") for s in sources if s.get("class") in ("brief", "skyview")}
        if current != expected:
            return True
        candidates = set(metadata.get("purposeChangedSources") or []) | set(metadata.get("purposeUncertainSources") or [])
        for source in sources:
            if source["id"] not in candidates:
                continue
            row = await _read_reference(wf, source.get("handle") or source["id"], 0)
            note = row.get("note") or ""
            if source.get("class") == "assignment":
                # The same contract text select_sources fingerprints (_contract_text).
                match = RESULT.search(note)
                note = (note[:match.start()] if match else note).rstrip()
            if _hash(note) != source.get("contractFingerprint"):
                return True
        return False
    except Exception:
        return metadata.get("purposeChanged")  # Unknown remains qualified, not invented unchanged evidence.


def _research_cut(bundle, selected, previous, *, changes=None):
    """Metadata seen is not research evidence incorporated; carry only actual rendered source witnesses.

    On a delta (`changes` = the deterministic changes bundle offered to the gatherer), an
    unchanged record keeps the base's own incorporation, and an offered change the
    gatherer did not render becomes `pendingChange`: offered again by the next delta."""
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
        handles = [call.get("params", {}).get("node_handle") for call in item.get("calls") or []
                   if call.get("family") in ("node", "anchor") and call.get("verb") in ("read", "point.read")]
        for identifier, version in cut.get("nodes", {}).items():
            if identifier in handles or version.get("handle") in handles:
                version.update(incorporated=True, pending=False)
                version.pop("pendingChange", None)
                version.pop("deliberatelyOmitted", None)
    return cut


def _no_generation(cache, run, scratch, reason, clock, **extra):
    """Terminal clean no-generation outcome through Boom.finish_no_generation (ready + not_needed)."""
    checked_at = extra.pop("checkedAt", None)
    with _boom(clock=clock) as boom:
        boom.finish_no_generation(run["runId"], reason=reason, checked_at=checked_at,
                                  detail_patch=extra or None, now=clock())
    run.update(state="ready", noGeneration=True, publicationState="not_needed", finishedAt=clock(), reason=reason, **extra)
    shutil.rmtree(scratch, ignore_errors=True)
    return run


def _held_changes(metadata, cut, build_started):
    """Index up to five changed or clock-only revised program records without reading their bodies.

    Absence from the cut is not evidence that an old record is new: for example, the
    registry archive fixture is consumed as registry data and left out of the cut.
    For an untracked record, require a clock at or after the prior build began, not
    when the writer finished, so a newly arrived record during the write can still appear.
    """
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
    return ({"records": [(handle, title) for _, handle, title in candidates[:5]],
             "omitted": max(0, len(candidates) - 5)} if candidates else None)


def _drop_oldest(bundle, excess, *, direct, tools=False, created=None, keep=()):
    """Drop selected evidence oldest-first (never orientation) until `excess` characters are gone; recorded.

    `tools` (tool mode's gathered route; `bundle` is the gatherer's tool-mode render, render_handoff's): only the packet
    evidence it selected (rows marked packet) is dropped, its oldest record first (`created`: {uuid: createdAt} from
    the packet), never its outside material (rows not marked packet, outsideText) or orientation; text and outsideText
    are recomposed (handoff_texts). In tool mode a DECISION is never dropped (Dan's open call 2): on the direct route
    by its class, on the gathered route by `keep` (the packet's DECISION uuids)."""
    from oc_view_story import _render
    dropped, freed = [], 0
    if tools and not direct:
        from oc_view_research import handoff_texts
        sections, items = list(bundle.get("sections") or []), [dict(row) for row in bundle.get("items") or []]
        created = created or {}
        candidates = sorted((position for position, row in enumerate(items)
                             if position < len(sections) and row.get("packet") and not row.get("orientation")
                             and row.get("status") in ("rendered", "partial") and row.get("uuid") not in keep),
                            key=lambda position: (created.get(items[position].get("uuid")) or 0, position))
        for position in candidates:
            if freed >= excess:
                break
            size = len(str(sections[position][2] or "")) + 64
            items[position]["status"] = "dropped"
            dropped.append({"locator": items[position].get("locator"), "kind": items[position].get("kind"),
                            "characters": size, "reason": "Dropped (oldest first) to fit the answering agent's ceiling"})
            freed += size
        text, outside = handoff_texts({**bundle, "sections": sections, "items": items})
        if dropped:
            note = (f"{len(dropped)} selected packet record(s), about {freed} characters, were dropped oldest-first to fit "
                    "the answering agent's ceiling: " + ", ".join(str(row["locator"]) for row in dropped))
            text = text + "\n\n" + note if text else note
        bundle.update(items=items, sections=sections, text=text, outsideText=outside)
        return dropped
    if direct:
        items = list(bundle.get("items") or [])
        for item in sorted((i for i in items if i.get("section") == "history" and not (tools and i.get("class") == "decision")),
                           key=lambda i: (i.get("createdAt") if i.get("createdAt") is not None else 0, i.get("order", 0))):
            if freed >= excess:
                break
            size = len(_render(item)) + 2
            dropped.append({"handle": item["handle"], "id": item["id"], "class": item["class"], "characters": size,
                            "reason": "Dropped (oldest first) to fit the writer's ceiling"})
            freed += size
        gone = {row["id"] for row in dropped}
        bundle["items"] = [i for i in items if i["id"] not in gone]
        bundle["history"] = "\n\n".join(_render(i) for i in bundle["items"] if i.get("section") == "history")
        for identifier in gone:
            version = ((bundle.get("cut") or {}).get("nodes") or {}).get(identifier)
            if version is not None:
                version.update(incorporated=False, ranges=[], deliberatelyOmitted=["Dropped to fit the writer's ceiling."])
        return dropped
    import oc_pack as pack
    sections, items = list(bundle.get("sections") or []), [dict(row) for row in bundle.get("items") or []]
    for position, row in enumerate(items):
        if freed >= excess:
            break
        if row.get("orientation") or row.get("status") in ("missing", "dropped") or position >= len(sections):
            continue
        size = len(str(sections[position][2] or "")) + 64
        row["status"] = "dropped"
        dropped.append({"locator": row.get("locator"), "kind": row.get("kind"), "characters": size,
                        "reason": "Dropped (oldest first) to fit the writer's ceiling"})
        freed += size
    kept = [section for section, row in zip(sections, items) if row.get("status") != "dropped"]
    if dropped:
        kept.append(("text", "ceiling", f"{len(dropped)} selected source(s), about {freed} characters, were dropped "
                     "oldest-first to fit the writer's ceiling: " + ", ".join(str(r["locator"]) for r in dropped), ""))
    bundle.update(items=items, sections=kept, text=pack.compose(bundle.get("name") or "Boom research", kept,
                                                                 bundle.get("opening") or "Selected research evidence."))
    return dropped


async def _standing_references(packet, wf, scratch):
    """The standing account's gatherer's references block (oc_view_sources.references), or an empty block with the
    reason when it cannot be built: it never fails a build."""
    try:
        from oc_view_sources import references
        block = await references(packet, wf=wf, packet_path=str(scratch / "deterministic-packet.txt"))
        (scratch / "references.md").write_text(block["text"], encoding="utf-8", newline="\n")
        return {key: block[key] for key in ("text", "decisions", "measure")}
    except Exception as error:  # noqa: BLE001 - the gatherer still has the packet and its table
        return {"text": "", "decisions": [], "error": str(error) or type(error).__name__}


def _fit_frame(cache, run, packet, ceiling):
    """Specification [ap:GMOCN3] §4 on a packet the owner just gathered: a frame over half of `ceiling` (estimated
    tokens: tool mode's C, or the sealed writer's CEILING_TOKENS) is shaped by oc_view_story.fit_frame; what it did is
    on the receipt (`frameFit`) and in the packet's coverage. Within the limit nothing changes; returns the record."""
    from oc_view_cache import CHARS_PER_TOKEN
    from oc_view_story import fit_frame
    if not packet.get("orientation"):
        return None
    packet["orientation"], record = fit_frame(packet, run["row"].get("card"), int(ceiling / 2 * CHARS_PER_TOKEN))
    if record:
        why = "the frame was over half this build's ceiling, so the packet's file alone carries it whole"
        coverage = packet.setdefault("coverage", {})
        coverage["trimmed"] = True
        coverage.setdefault("omissions", []).extend(
            [{"handle": handle, "class": "brief", "reason": f"A current Brief by reference in the frame: {why}"}
             for handle in record["byReference"]]
            + [{"handle": row["handle"], "class": row["class"], "reason": f"Cropped head and tail in the frame "
                f"({row['elidedCharacters']:,} characters elided): {why}"} for row in record["cropped"]])
        _save_run(cache, run, frameFit=record)
    return record


# @beacon[
#   id=oc-view-run@within_ceiling,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=The ceiling guard before every writer or answering-agent call (the sealed writer's 700K, or a tool size's C): one trim-to-N turn for the gatherer, then oldest-first drops of selected evidence (never orientation), then a middle crop of current messages; in tool mode the trim covers the whole hand-off, the drops take only selected packet evidence (gathered) or the packet's oldest history (direct), never a DECISION (Dan's open call 2), the references block, the other-sources index or the outside hand-off, and the last resort drops the oldest attached earlier answer, the newest always kept; every omission recorded in coverage and on the receipt; never calls the writer or the answering agent over the ceiling.,
# ]
async def _within_ceiling(cache, run, bundle, current, build, *, trim=None, wf=None, progress=None, ceiling=None,
                          handoff=None):
    """Never call the writer over the ceiling: one "trim to N" turn for the gatherer, then oldest-first drops,
    then a middle crop of the current messages. Every omission is recorded in coverage and on the receipt.

    `ceiling` is the limit in estimated tokens (None: the sealed writer's CEILING_TOKENS). Tool mode (`handoff`:
    {"packet", "rendered"}, the packet the answering agent starts from and the gatherer's render_handoff result;
    `build(bundle, current, thread=, gathered=)`) composes the answering agent's material afresh at each step
    (tool_material) in §3.4's order: the trim turn over the gatherer's whole hand-off, oldest-first drops of its
    selected packet evidence (gathered) or of the packet's oldest history items (direct), the middle crop of the
    current messages, then the oldest attached earlier answer, the newest always kept; never orientation, the index
    or the outside hand-off. `handoff` then holds the final "rendered", "packet", "chosen" and "material"."""
    if handoff is not None:
        return await _tool_ceiling(cache, run, current, build, handoff, ceiling=ceiling, trim=trim, wf=wf,
                                   progress=progress)
    from oc_view_cache import CEILING_TOKENS, CHARS_PER_TOKEN, opus_tokens
    from oc_view_story import _crop_message
    CEILING_TOKENS = CEILING_TOKENS if ceiling is None else ceiling
    prompt = build(bundle, current)
    if opus_tokens(prompt) <= CEILING_TOKENS:
        return prompt, bundle, current
    limit = int(CEILING_TOKENS * CHARS_PER_TOKEN) - 4096
    record = {"before": opus_tokens(prompt), "trim": None, "dropped": [], "currentCropped": 0}
    direct = run.get("route") == "direct"
    if not direct and trim is not None and run.get("sessionId"):
        target = max(0, len(bundle.get("text") or "") - (len(prompt) - limit))
        try:
            selected = await trim(run, bundle, target_characters=target, wf=wf, progress=progress)
            bundle = {**bundle, **selected}
            record["trim"] = {"targetCharacters": target, "characters": len(selected.get("text") or "")}
        except Exception as error:  # the drops below still guarantee the ceiling
            record["trim"] = {"targetCharacters": target, "error": str(error) or type(error).__name__}
        prompt = build(bundle, current)
    if opus_tokens(prompt) > CEILING_TOKENS:
        bundle = {**bundle, "coverage": dict(bundle.get("coverage") or {})}
        record["dropped"] = _drop_oldest(bundle, len(prompt) - limit, direct=direct)
        bundle["coverage"]["ceiling"] = record["dropped"]
        prompt = build(bundle, current)
    if opus_tokens(prompt) > CEILING_TOKENS and isinstance(current, dict) and current.get("text"):
        room = max(0, len(current["text"].encode("utf-8")) - (len(prompt) - limit) * 4)
        text, removed = _crop_message(current["text"], room)
        current = {**current, "text": text}
        record["currentCropped"] = removed
        prompt = build(bundle, current)
    record["after"] = opus_tokens(prompt)
    _save_run(cache, run, ceiling=record)
    if opus_tokens(prompt) > CEILING_TOKENS:
        raise RuntimeError(f"The writer prompt is still {record['after']} estimated tokens after trimming; "
                           f"no writer call is made over the {CEILING_TOKENS} ceiling.")
    return prompt, bundle, current


async def _tool_ceiling(cache, run, current, build, handoff, *, ceiling, trim, wf, progress):
    """_within_ceiling's tool-mode order ([ap:GMOCN3] §3.4) on the answering agent's first message: see there."""
    from oc_view_cache import CHARS_PER_TOKEN, opus_tokens
    from oc_view_story import _crop_message
    ceiling = int(ceiling or (run.get("tools") or {}).get("ceiling"))
    created = {str(item.get("id") or "").lower(): item.get("createdAt") for item in handoff["packet"].get("items") or []}
    decisions = {str(item.get("id") or "").lower() for item in handoff["packet"].get("items") or []
                 if item.get("class") == "decision"}  # never dropped in tool mode (Dan's open call 2)
    omitted = {"evidence": [], "earlier": []}

    def compose():
        material = tool_material(cache, run, handoff["packet"], handoff["rendered"], chosen=handoff.get("chosen"))
        bundle = material["bundle"]
        if omitted["evidence"] or omitted["earlier"]:
            bundle = {**bundle, "coverage": {**(bundle.get("coverage") or {}),
                                             "ceiling": omitted["evidence"] + omitted["earlier"]}}
        handoff.update(material=material, chosen=material["chosen"])
        return build(bundle, current, thread=material["thread"] or None, gathered=material["gathered"] or None), bundle

    prompt, bundle = compose()
    if opus_tokens(prompt) <= ceiling:
        return prompt, bundle, current
    limit = int(ceiling * CHARS_PER_TOKEN) - 4096
    record = {"before": opus_tokens(prompt), "ceiling": ceiling, "trim": None, "dropped": [], "currentCropped": 0,
              "earlierDropped": []}
    if trim is not None and run.get("sessionId"):
        # 1 · one trim turn over the gatherer's whole hand-off: its packet selection and its outside material together.
        rendered = handoff["rendered"]
        target = max(0, len(rendered.get("text") or "") + len(rendered.get("outsideText") or "") - (len(prompt) - limit))
        try:
            trimmed = await trim(run, rendered, target_characters=target, wf=wf, progress=progress)
            handoff.update(rendered={**rendered, **trimmed}, chosen=None)  # its `earlier N` lines may have changed too
            record["trim"] = {"targetCharacters": target,
                              "characters": len(trimmed.get("text") or "") + len(trimmed.get("outsideText") or "")}
        except Exception as error:  # the drops below still guarantee the ceiling
            record["trim"] = {"targetCharacters": target, "error": str(error) or type(error).__name__}
        prompt, bundle = compose()
    if opus_tokens(prompt) > ceiling:
        # 2 · oldest first: the gatherer's selected packet evidence (gathered), or the packet's oldest history (direct).
        if run.get("route") == "direct":
            packet = {**handoff["packet"]}
            record["dropped"] = _drop_oldest(packet, len(prompt) - limit, direct=True, tools=True)
            handoff["packet"] = packet
        else:
            rendered = {**handoff["rendered"]}
            record["dropped"] = _drop_oldest(rendered, len(prompt) - limit, direct=False, tools=True, created=created,
                                             keep=decisions)
            handoff["rendered"] = rendered
        omitted["evidence"] = record["dropped"]
        prompt, bundle = compose()
    if opus_tokens(prompt) > ceiling and isinstance(current, dict) and current.get("text"):
        # 3 · the middle crop of the current messages.
        room = max(0, len(current["text"].encode("utf-8")) - (len(prompt) - limit) * 4)
        text, removed = _crop_message(current["text"], room)
        current = {**current, "text": text}
        record["currentCropped"] = removed
        prompt, bundle = compose()
    while opus_tokens(prompt) > ceiling and len(handoff.get("chosen") or []) > 1:
        # 4 · the oldest attached earlier answer; the newest is always kept.
        key, handoff["chosen"] = handoff["chosen"][0], handoff["chosen"][1:]
        record["earlierDropped"].append(key)
        omitted["earlier"].append({"kind": "earlier", "locator": key, "reason": "Dropped (oldest first) to fit the "
                                   "answering agent's ceiling; the newest earlier answer is always kept"})
        prompt, bundle = compose()
    record["after"] = opus_tokens(prompt)
    _save_run(cache, run, ceiling=record)
    if record["after"] > ceiling:
        frame = opus_tokens(str(handoff["packet"].get("orientation") or ""))
        if frame > ceiling:
            raise RuntimeError(f"the frame alone is {frame:,} tokens, over this size's ceiling of {ceiling:,}: "
                               "ask with a larger size")
        raise RuntimeError(f"The answering agent's first message is still {record['after']:,} estimated tokens after "
                           f"trimming; no answering agent starts over this size's {ceiling:,}-token ceiling.")
    return prompt, bundle, current


# @beacon[
#   id=oc-view-run@_members_now,
#   slice_labels=opc-room-api,opc-boom,
#   kind=ast,
#   comment=Refresh selected boom members through fresh Room session evidence on a worker thread. Project ended lifecycle, gone phase or not_found to gone, preserve canonical busy and unknown states without independent backend status readers; background waiting is already the canonical phase's own bg-wait token, and an unavailable opener adds no fabricated idle label.,
# ]
def _members_now(members):
    """Give selected boom members fresh canonical state, preserving terminal readings and complete-copy metadata."""
    import oc_meta
    from concurrent.futures import ThreadPoolExecutor
    members = [dict(member) for member in members or [] if isinstance(member, dict)]

    def refresh():
        with oc_meta.open_room() as room:
            for member in members:
                answer = room.session(str(member.get("id") or ""), fresh=True, index_only=False)
                data = answer.get("data") or {}
                token = oc_meta._room_status_token(answer)
                member["status"] = (token if token is not None else
                                    "gone" if data.get("state") == "ended" or data.get("phase") == "gone" or
                                    (answer.get("error") or {}).get("code") == "not_found" else "idle")
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            pool.submit(refresh).result()
    except Exception:  # noqa: BLE001 — unavailable canonical evidence adds no positive state
        pass
    return members


def _gatherer_asks(sid):
    """How many times the gatherer asked one of the program's agents (its transcript's `oc.sh ask` calls, as the
    answering agent's are counted), or None when its transcript cannot be read."""
    try:
        from oc_view_answer import read_conversation, seat_usage
        return seat_usage(read_conversation(sid))["asks"]
    except Exception:  # noqa: BLE001 - provenance only
        return None


def _claude_answerer(run) -> bool:
    """Whether a fresh answering rung needs the initial Claude quota check; claimed seats are only collected."""
    if run.get("answerSessionId") or (run.get("seats") or {}).get("answerer"):
        return False
    try:
        from oc_view_answer import answer_agent_choice, answer_launch
        from oc_view_research import run_no_chinese
        agent = ((run.get("seatChoices") or {}).get("answerer") or
                 [answer_agent_choice(run.get("answerAgent"), no_chinese=run_no_chinese(run))])[0]
        return answer_launch(agent)["backend"] == "claude"
    except Exception:  # noqa: BLE001
        return True


async def _check_answerer_quota(cache, run, quota) -> str | None:
    """Check Max quota for a fresh Claude answering rung; on refusal, step down to the next chosen non-Claude rung
    when one exists, recording the quota-refused Claude rung on run['seats']['answerer']."""
    if not _claude_answerer(run):
        _save_run(cache, run, quota=(run.get("quota") or
                                     "Max quota not checked: no fresh Claude answering seat (not a Claude seat, or already claimed)."))
        return None
    refusal, quota_line = await asyncio.to_thread(quota)
    if not refusal:
        _save_run(cache, run, quota=quota_line)
        return None
    from oc_view_answer import answer_launch
    from oc_view_research import research_launch
    choices = list((run.get("seatChoices") or {}).get("answerer") or [])
    if len(choices) > 1 and answer_launch(choices[1])["backend"] != "claude":
        row = {"rung": 0, **research_launch(choices[0]), "session": None, "socket": None,
               "startedAt": None, "end": {"phase": "attention", "category": "quota"},
               "deliverable": None, "unchecked": None, "nudged": False, "failed": True,
               "deliverableError": refusal, "reasons": [refusal]}
        seats = {**(run.get("seats") or {}), "answerer": [row]}
        _save_run(cache, run, quota=f"{quota_line} · stepped down to {choices[1]} ({refusal})", seats=seats)
        return None
    _save_run(cache, run, quota=quota_line)
    return refusal


async def _generation_marker(cache, run, wf):
    """A text caller's optional wait marker, attached only once actual generation is selected (an ordinary or a tool
    run): a metadata-only check creates no notification garbage."""
    if not run.get("json") and not run.get("markers"):
        try:
            with cache.lock("marker-" + run["runId"]):
                latest = _run_get(cache, run["runId"]) or run
                if not latest.get("markers"):
                    handle = await _capture(wf, run)
                    _save_run(cache, run, markers=[handle])
        except Exception as error:
            _save_run(cache, run, warning=f"Text wait marker unavailable ({error}); rerun view to poll locally.")


# @beacon[
#   id=oc-view-run@delta_generation,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Update an earlier answer through the existing six-trigger change-finder and ceiling path, without a gatherer, so its run records no route (kind delta says what it is). Unchanged records mark the stored answer checked; otherwise prepare the delta material and its answering seat. On a Claude quota refusal with a chosen non-Claude backup rung, record the refused rung and step down cleanly. A frozen input with a claimed answerer row is adopted even before allocation, with no new quota admission or rewritten inputs on restart.,
# ]
async def _delta_generation(cache, run, wf, *, gather, answerer, quota, current, clock, agent):
    """One update run's work → None (it ended here: nothing changed, or the Max quota refused), (account, bundle,
    packet, base) for _execute's publication tail (the delta), or {"packet": packet or None} when a trigger makes it a
    full build (run kind "full" and its reason saved; _tool_generation goes on with that packet, the earlier answer
    attached as related). `run["base"]` is question_base's record of the earlier answer; its heavy entry is read now."""
    from oc_view_cache import (DELTA_INLINE_TOKENS, UNCHANGED_LINE, _usable, effective_hint, opus_tokens,
                               question_full_reason, record_id)
    from oc_view_research import _lf, _write
    from oc_view_story import packet_toc
    from oc_view_summary import _asked, delta_prompt, thread_block
    scratch, numbers = Path(run["scratch"]), run["tools"]
    info = run.get("base") if isinstance(run.get("base"), dict) else {}
    frozen = load_json(scratch / "delta-input.json")
    prompt_path = scratch / "prompt.txt"
    if frozen and ((run.get("seats") or {}).get("answerer") or
                   (run.get("answerSessionId") and run.get("answerSocket"))) and prompt_path.is_file():
        # An owner restarted mid-answer: the same seat is collected (answer), never a second one started.
        packet, base, prompt = frozen["packet"], frozen["base"], prompt_path.read_text(encoding="utf-8")
        _save_run(cache, run, resumeAnswer=True)
    else:
        base = _entry(cache, info.get("key")) if info.get("key") else None
        why = question_full_reason(base, refresh=run.get("refresh"), numbers=numbers)
        if why:
            _save_run(cache, run, kind="full", reason=why, fullBecause=why)
            return {"packet": None}
        packet = await gather(run["target"], wf=wf, card=run["row"].get("card"), sessions=run["row"].get("members"),
                              previous_cut=base.get("cut"), packet=None, regather=False, delta=False, current=current,
                              changes_cut=base.get("cut"), earlier_records=True)
        changes = packet.pop("changes", None) or {}
        _save_run(cache, run, observedCut=packet.get("cut"), deltaChanged=changes.get("changed"))
        if info.get("sameWords") and changes.get("changed") is False:
            # Row 3: nothing in the program's records changed since the stored answer: no model call. The stored
            # answer is marked checked by finish_no_generation's account stamp (question_base reads it) and kept
            # under the asker's --keep-under targets.
            now = clock()
            stored = _entry(cache, info["key"])
            if run.get("keepUnder"):
                record = record_id(info["key"], stored or base)
                if cache.load_question(record) is None:
                    cache.ensure_question(info["key"])
                await _answer_nodes(cache, run, wf, record=record)
            await complete_markers(cache, run, wf=wf)
            _no_generation(cache, run, scratch, UNCHANGED_LINE.format(when=info.get("when") or "its time"), clock,
                           unchanged=True, checkedAt=now)
            return None
        changes_text = _lf(str(changes.get("text") or ""))
        tokens = opus_tokens(changes_text)
        why = question_full_reason(base, numbers=numbers, changes_tokens=tokens)
        if why:
            _save_run(cache, run, kind="full", reason=why, fullBecause=why)
            return {"packet": packet}
        # The delta's inputs (§1.8): the changes and the whole current packet as files, the table of contents inline.
        changes_path = _write(scratch / "changes.md", changes_text)
        packet_text = _lf(str(packet.get("text") or ""))
        packet_path = _write(scratch / "deterministic-packet.txt", packet_text)
        toc_path = str(scratch / "changes-toc.md")
        toc = packet_toc(changes, text=changes_text, path=changes_path, toc_path=toc_path, frame=False)
        _write(Path(toc_path), toc["text"])
        record = cache.load_question(record_id(info["key"], base)) or {}
        thread = run.get("thread") if isinstance(run.get("thread"), dict) else {}
        related = [key for key in thread.get("selected") or [] if key != info["key"]]
        entries = _entries(cache)
        delta = {"baseKey": info["key"], "baseRun": record_id(info["key"], base), "sameWords": bool(info.get("sameWords")),
                 "baseQuestion": effective_hint(base.get("hint")), "baseAt": base["account"].get("at"),
                 "gatheredAt": record.get("askedAt") or base["account"].get("at"), "changed": changes.get("changed"),
                 "changesPath": changes_path, "changesCharacters": len(changes_text), "changesTokens": tokens,
                 "changesBlocks": len(toc["entries"]), "tocPath": toc_path, "packetPath": packet_path,
                 "packetCharacters": len(packet_text), "inline": tokens <= DELTA_INLINE_TOKENS}
        ceiling = int(numbers["ceiling"])

        def compose():
            block = thread_block(entries, related)
            return delta_prompt(handle=run["target"], title=run.get("title") or "", answer=base["account"]["text"],
                                delta=delta, toc=toc["inline"], changes=changes_text if delta["inline"] else None,
                                thread=block["text"], hint=run.get("hint"), asker=agent), block
        prompt, block = compose()
        fit = None
        if opus_tokens(prompt) > ceiling:
            # The ceiling: the changes go as a file only, then the oldest related answers; the earlier answer stays.
            fit = {"before": opus_tokens(prompt), "ceiling": ceiling, "inlineDropped": False, "earlierDropped": []}
            if delta["inline"]:
                delta["inline"], fit["inlineDropped"] = False, True
                prompt, block = compose()
            while opus_tokens(prompt) > ceiling and related:
                fit["earlierDropped"].append(related.pop(0))
                prompt, block = compose()
            fit["after"] = opus_tokens(prompt)
            if fit["after"] > ceiling:
                _save_run(cache, run, ceiling=fit)
                raise RuntimeError(f"The delta's first message is still {fit['after']:,} estimated tokens (the earlier "
                                   f"answer and the changes' table of contents); no answering agent starts over this "
                                   f"size's {ceiling:,}-token ceiling: ask with a larger size, or --refresh.")
        threadRecord = ({**{name: value for name, value in block.items() if name != "text"},
                         "related": [row["key"] for row in block["attached"]],
                         "selectedBy": thread.get("selectedBy"), "selected": list(thread.get("selected") or []),
                         "bypass": bool(thread.get("bypass")), "base": info["key"]}
                        if thread.get("selected") or thread.get("offered") else None)
        plan = {"kind": "delta", "route": None, "job": None, "estimatedTokens": opus_tokens(packet_text),
                "changesEstimatedTokens": tokens, "reason": f"A delta on the answer of {_asked(delta['baseAt'])}: "
                f"{delta['changesBlocks']} record(s) new or revised since it, about {tokens:,} tokens"
                + (", inline" if delta["inline"] else ", as a file with its table of contents inline")
                + "; one answering seat, no gatherer."}
        prompt_path.write_text(prompt, encoding="utf-8", newline="\n")
        write_json(scratch / "delta-input.json", {"packet": packet, "base": base})
        _save_run(cache, run, kind="delta", route=None, job=None, plan=plan, reason=plan["reason"],
                  baseKey=info["key"], delta=delta, threadRecord=threadRecord, ceiling=fit,
                  promptCharacters=len(prompt), promptBytes=len(prompt.encode("utf-8")),
                  estimatedTokens=opus_tokens(prompt), handoffTokens=None)
    await _generation_marker(cache, run, wf)
    refusal = await _check_answerer_quota(cache, run, quota)
    if refusal:
        with _boom(clock=clock) as boom:
            boom.record_failure(run["runId"], failed_stage="writer", error_code="quota_refused",
                                error_detail=refusal, set_cooldown=True, quota_refused=True, now=clock())
        await complete_markers(cache, run, wf=wf)
        shutil.rmtree(scratch, ignore_errors=True)
        return None
    if not run.get("gathererParent"):
        _save_run(cache, run, gathererParent=await result_parent(wf, run))

    async def progress(**changes):
        _progress(cache, run, **changes)
    _save_run(cache, run, state="summarizing")
    if answerer is None:
        from oc_view_answer import answer as answerer
    account = await answerer(run, prompt, wf=wf, progress=progress)
    if account.get("status") != "ready" or not str(account.get("text") or "").strip():
        raise RuntimeError(account.get("error") or "The answering agent returned no useful text.")
    account["runId"] = run["runId"]
    bundle = {key: value for key, value in packet.items() if key != "changes"}
    return account, bundle, packet, base


# @beacon[
#   id=oc-view-run@tool_generation,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=One tool generation resolves and persists both role ladders before the answering rung's quota precheck or any gatherer spend; on a Claude quota refusal with a chosen non-Claude backup rung, record the refused rung and step down cleanly. Freeze and route the packet with earlier records references and the other sources index; collect claimed seats on restart. Preserve the delta path ceiling publication and typed incomplete provenance; invoke the answering seat not the sealed writer.,
# ]
async def _tool_generation(cache, run, wf, *, gather, researcher, answerer, sources, quota, current_reader,
                           prompt_builder, clock, previous):
    """One tool run's generation (specification [ap:GMOCN3] §3.1 steps 4-9; contract [ap:547BDB] §1-§3, §7.2) →
    (account, bundle, packet) for _execute's publication tail, (account, bundle, packet, base) for a delta on an
    earlier answer ([ap:NO3P6I] §1.8, _delta_generation), or None when the run ended here (the Max quota refused,
    recorded as the sealed writer's refusal is; or an update found nothing changed). Usable incomplete research
    reaches the answerer with its label and without another turn for the gatherer. The sealed writer is never
    called."""
    from oc_view_answer import run_asker
    from oc_view_cache import opus_tokens, plan_build
    from oc_view_research import gather_research, trim_research, prepare_seats
    from oc_view_summary import thread_block
    scratch, numbers = Path(run["scratch"]), run["tools"]
    await prepare_seats(run, ["answerer", "gatherer"], progress=lambda **changes: _save_run(cache, run, **changes))
    _save_run(cache, run, state="gathering")
    if not isinstance(run.get("asker"), dict) and str(run.get("hint") or "").strip():
        # Who asked, resolved once before the briefs, which name an agent asker (oc_view_answer.waiting_paragraph).
        _save_run(cache, run, asker=await asyncio.to_thread(asker_of, cache, run))
    agent = run_asker(run)  # an agent's question is headed as that agent's in the material, never Dan's
    current = current_reader(_row(run["row"]))
    if asyncio.iscoroutine(current):
        current = await current
    checked = None
    if run.get("kind") == "delta":
        # An update on an earlier answer ([ap:NO3P6I] §1.8): the records are checked against its cut without a model
        # call; nothing changed ends the run (None), a trigger goes on to a full build on the packet already gathered.
        checked = await _delta_generation(cache, run, wf, gather=gather, answerer=answerer, quota=quota,
                                          current=current, clock=clock, agent=agent)
        if checked is None or isinstance(checked, tuple):
            return checked
    frozen = load_json(scratch / "research-input.json")
    resuming = bool(frozen and ((run.get("seats") or {}).get("gatherer") or
                               (run.get("sessionId") and run.get("manifestPath") and run.get("gathererSocket"))))
    if resuming:
        packet = frozen["packet"]  # the index is in it already: an owner restarted mid-build recollects its gatherer
        _save_run(cache, run, resumeGatherer=True)
    else:
        # The packet, now with its earlier-record Docks (contract §7.2); a full build never takes a base (a delta it
        # replaces attaches the earlier answer as related instead: _with_base).
        packet = (checked or {}).get("packet") or await gather(
            run["target"], wf=wf, card=run["row"].get("card"), sessions=run["row"].get("members"),
            previous_cut=previous.get("cut"), packet=None, regather=run.get("regather", False), delta=False,
            current=current, changes_cut=None, earlier_records=True)
        packet.pop("changes", None)
        # §4: a frame (the card, SkyView, current Briefs) over C / 2 sends the other Briefs by reference and crops the
        # newest, then the SkyView; the packet's file keeps them whole, and the index below is never cropped.
        _fit_frame(cache, run, packet, numbers["ceiling"])
        # The other-sources index joins orientation before P is measured, and stays in the scratch (contract §3).
        if sources is None:
            from oc_view_sources import other_sources as sources
        index = await sources(packet, wf=wf, members=_members_now(run["row"].get("members")),
                              packet_path=str(scratch / "deterministic-packet.txt"))
        block = index.get("references") if isinstance(index.get("references"), dict) else {}
        if block.get("text"):
            packet["references"] = {key: block.get(key) for key in ("text", "decisions", "measure")}
            (scratch / "references.md").write_text(block["text"], encoding="utf-8", newline="\n")
        (scratch / "other-sources.md").write_text(index["text"], encoding="utf-8", newline="\n")
        write_json(scratch / "other-sources.json", {"entries": index.get("entries") or [], "measure": index.get("measure") or {}})
        # The frame, then the references block (Part A and the curated DECISIONs), then the index (Part B): the
        # gatherer and the answering agent read them inline, never cropped (fit_frame ran before).
        packet["orientation"] = "\n\n".join(part for part in (packet.get("orientation"), block.get("text"), index["text"])
                                            if part)
        # The earlier questions, before the gatherer: every offered one in the scratch with its block, the older ones one
        # line each, the combiner's picks whole (both agents read them; the route budget counts them).
        thread = offer_thread(cache, run)
        keys, records = _with_base(cache, run, (thread or {}).get("selected") or [])
        picks = thread_block(_entries(cache), keys, records)["text"] if keys else ""
        path = scratch / "earlier-questions.md"
        if picks:
            path.write_text(picks, encoding="utf-8", newline="\n")
        _save_run(cache, run, threadFile=str(path) if picks else None)
        # P: the whole packet with its frame (the index, the picks, the current messages, the question), routed by D.
        direct = prompt_builder(packet, card=run["row"].get("card"), prior=None, current=current, hint=run.get("hint"),
                                now=clock(), state=run["row"].get("state"), **({"thread": picks} if picks else {}),
                                **({"asker": agent} if agent else {}))
        plan = plan_build({"kind": run["kind"], "regather": run.get("regather"), "reason": run.get("reason")},
                          estimated=opus_tokens(direct), base={}, configuration=run["configuration"], now=clock(),
                          budget=numbers["budget"])
        if run.get("fullBecause"):  # a trigger made this update a full build: its reason leads ([ap:NO3P6I] §1.8)
            plan["reason"] = f"{run['fullBecause']} {plan['reason']}"
        _save_run(cache, run, route=plan["route"], job=plan["job"], kind=plan["kind"], reason=plan["reason"], plan=plan,
                  baseKey=None)
    _save_run(cache, run, observedCut=packet.get("cut"), gatheringAction=run.get("job"))
    await _generation_marker(cache, run, wf)
    refusal = await _check_answerer_quota(cache, run, quota)
    if refusal:
        with _boom(clock=clock) as boom:
            boom.record_failure(run["runId"], failed_stage="writer", error_code="quota_refused",
                                error_detail=refusal, set_cooldown=True, quota_refused=True, now=clock())
        await complete_markers(cache, run, wf=wf)
        shutil.rmtree(scratch, ignore_errors=True)
        return None
    if not run.get("gathererParent"):
        _save_run(cache, run, gathererParent=await result_parent(wf, run))
    if not resuming:
        # view_run --measure reads it on both routes (piece 8): the packet as the answering agent's material starts.
        write_json(scratch / "research-input.json", {"packet": packet, "previous": previous, "base": None})

    async def progress(**changes):
        _progress(cache, run, **changes)
    rendered = await (researcher or gather_research)(run, packet, base=None, wf=wf, progress=progress)
    sid = rendered.get("sessionId") or run.get("sessionId")
    handed = opus_tokens(len(rendered.get("text") or "") + len(rendered.get("outsideText") or ""))
    asks = await asyncio.to_thread(_gatherer_asks, sid) if sid else None
    _save_run(cache, run, usage=rendered.get("usage") or {}, sessionId=sid,
              packetPath=(run.get("gathererInputs") or {}).get("packetPath") or str(scratch / "deterministic-packet.txt"),
              investigator={**(rendered.get("investigator") or run.get("investigator") or {}), "job": run.get("job"),
                            "asks": asks, "handoffTokens": handed})
    # Native messages are current context, not a generation trigger: read again after the gatherer.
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
            m.get("id") or _hash([m.get("sessionId"), m.get("at"), m.get("text")]):
                {"sessionId": m.get("sessionId"), "at": m.get("at"), "fingerprint": _hash(m.get("text") or ""), "incorporated": True}
            for m in current.get("messages") or []}
    _save_run(cache, run, state="rendering")

    def build(source, material, *, thread=None, gathered=None):
        return prompt_builder(source, card=run["row"].get("card"), prior=None, current=material, hint=run.get("hint"),
                              now=clock(), state=run["row"].get("state"), thread=thread, gathered=gathered,
                              **({"asker": agent} if agent else {}))
    handoff = {"packet": packet, "rendered": rendered}
    trim = None if run["investigator"].get("researchIncomplete") else trim_research
    prompt, bundle, current = await _within_ceiling(cache, run, None, current, build, trim=trim, wf=wf,
                                                    progress=progress, ceiling=numbers["ceiling"], handoff=handoff)
    packet, rendered, material = handoff["packet"], handoff["rendered"], handoff["material"]
    thread = run.get("thread") if isinstance(run.get("thread"), dict) else {}
    record = None
    if thread.get("offered") or material["chosen"]:
        entries = _entries(cache)
        dropped = [{"key": key, "hint": (entries.get(key) or {}).get("hint"),
                    "at": ((entries.get(key) or {}).get("account") or {}).get("at"),
                    "reason": "Dropped (oldest first) to fit the answering agent's ceiling"}
                   for key in (run.get("ceiling") or {}).get("earlierDropped") or []]
        # The entry's thread: what was attached (related = the chosen keys, so the combiner's "it was answered with N
        # attached" stays true), what was offered and who selected (§2.4); the offered answers' scratch paths die with
        # the run.
        # A same-words answer this full build replaced its delta with is attached too, but is not one of its thread's
        # picks: it is the build's base (build.base), so the key's selection stays the selector's (question_base).
        same = (run.get("base") or {}).get("key") if (run.get("base") or {}).get("sameWords") else None
        record = {"attached": [], "dropped": [], "missing": [], **material["threadRecord"],
                  "related": [key for key in material["chosen"] if key != same]}
        record["dropped"] = [*(record.get("dropped") or []), *dropped]
        if thread.get("offered"):
            record.update(offered=[{**{name: row.get(name) for name in ("n", "key", "question", "at", "characters")},
                                    **({"asker": row["asker"]} if isinstance(row.get("asker"), dict) else {}),
                                    **({"promptAuthor": True} if row.get("promptAuthor") else {}),
                                    **({"older": True, "recordId": row.get("recordId")} if row.get("older") else {})}
                                   for row in thread["offered"]],
                          selectedBy=thread.get("selectedBy"), selected=list(thread.get("selected") or []),
                          bypass=bool(thread.get("bypass")), earlier=list(rendered.get("earlier") or []))
    _save_run(cache, run, threadRecord=record,
              handoffTokens=opus_tokens(len(rendered.get("text") or "") + len(rendered.get("outsideText") or "")))
    if run.get("route") == "gathered":
        # The renderer's actual selected bodies (after any trim or drop) are the evidence.
        messages = (bundle.get("cut") or {}).get("messages") or {}
        bundle["cut"] = _research_cut(packet, bundle, previous)
        bundle["cut"]["messages"] = messages
    (scratch / "prompt.txt").write_text(prompt, encoding="utf-8", newline="\n")
    _save_run(cache, run, state="summarizing", promptCharacters=len(prompt), promptBytes=len(prompt.encode("utf-8")),
              estimatedTokens=opus_tokens(prompt))
    if answerer is None:
        from oc_view_answer import answer as answerer
    account = await answerer(run, prompt, wf=wf, progress=progress)
    if account.get("status") != "ready" or not str(account.get("text") or "").strip():
        raise RuntimeError(account.get("error") or "The answering agent returned no useful text.")
    account["runId"] = run["runId"]
    return account, bundle, packet


# @beacon[
#   id=oc-view-run@execute,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=The build and publication tail over Boom's stage authority: gatherer success commits its manifest SHA-256, writer failure commits a typed failed_stage/error_code while leaving published_* and gatherer_state intact, only the committed generation (path plus verified SHA-256) is ever published and a claimed committed generation whose draft is missing or altered commits generation_blob_missing, the immutable body/cut/question blobs are fsynced before publish, a stale run becomes superseded with no RuntimeError, an unchanged probe/delta finishes no_generation, and a full-owed refresh becomes its own run. Seat rows are adopted and a lost sealed call is never replayed.,
# ]
async def _execute(cache, run, wf, gather, researcher, writer, quota, current_reader, prompt_builder, clock, *,
                   answerer=None, sources=None, bind_quota=False):
    """Check freshness or build one account, indexing metadata changes when the hour holds them.
    The standing account: the whole packet under the budget, a gatherer's
    selection over it (a delta on its previous account when one is due), never a writer prompt over the ceiling.
    A question is a tool run (run["tools"]), generated by _tool_generation (`answerer`, `sources`) and published
    by the same tail. Only fresh standing work captures a local writer route, shared by its early quota read
    and its actual sealed call after any gatherer; a question never reaches the standing writer. The generated
    draft is fsynced before its path and SHA-256 commit; the body, cut and permanent question record are written
    and fsynced before Boom.publish_account, so a stale run is superseded cleanly and never raises."""
    from oc_view_cache import (CEILING_TOKENS, account_key, choose_action, effective_hint, is_partial, opus_tokens,
                               plan_build, question_record, _usable)
    scratch = Path(run["scratch"])
    tool = isinstance(run.get("tools"), dict)
    draft = _draft(run)
    has_committed_generation = (
        run.get("writerState") == "completed"
        or run.get("writer_state") == "completed"
        or bool(run.get("generation_sha256"))
        or bool(run.get("generation_path"))
    )
    if has_committed_generation and (
        not draft
        or not isinstance(draft.get("account"), dict)
        or not isinstance(draft["account"].get("text"), str)
    ):
        with _boom(clock=clock) as boom:
            boom.record_failure(
                run["runId"],
                failed_stage="publication",
                error_code="generation_blob_missing",
                error_detail="Retained generation draft missing or SHA-256 mismatch.",
                set_cooldown=True,
                now=clock(),
            )
        await complete_markers(cache, run, wf=wf)
        return _run_get(cache, run["runId"]) or run
    if run.get("state") == "summarizing" and not draft and not tool:
        # The one-shot writer owns its process/pipes. After owner loss its
        # unobserved result is not permission to launch a duplicate model call.
        # (A tool run's answering seat is on its receipt: answer collects it, never starting a second one.)
        raise RuntimeError("The owner stopped during the sealed call and no result was retained. The original call was not replayed; its outcome is unobservable.")
    standing_key = account_key(run["program"], None)
    while True:
        previous = _entry(cache, run["key"]) or {}
        # The standing account's base is its own previous account; a question's delta names its own (an earlier
        # answer, _tool_generation's fourth value), and its full build has none.
        base = previous if run["key"] == standing_key else {}
        recovered = draft
        if recovered and recovered.get("account", {}).get("text"):
            account, bundle = recovered["account"], recovered["bundle"]
            packet, base = recovered.get("packet") or bundle, recovered.get("base") or base
        elif tool:
            generated = await _tool_generation(cache, run, wf, gather=gather, researcher=researcher, answerer=answerer,
                                               sources=sources, quota=quota, current_reader=current_reader,
                                               prompt_builder=prompt_builder, clock=clock, previous=previous)
            if generated is None:
                # Refused before anything ran (the Max quota), recorded like the sealed writer's refusal; or an update
                # that found nothing changed since its stored answer (no model call; the run is ready).
                return _run_get(cache, run["runId"]) or run
            account, bundle, packet, *built_on = generated
            base = built_on[0] if built_on else base  # a question's delta names the earlier answer it built on
        elif effective_hint(run.get("hint")) is not None:
            # A sealed question receipt left from before every question became a tool question ([ap:UZA2ED] §4):
            # an answer it already generated was published above; a new one is never generated on the sealed writer.
            raise RuntimeError("A question is answered in tool mode now; this sealed question build was not started. "
                               "Ask it again: the same command makes it a tool question.")
        else:
            _save_run(cache, run, state="gathering")
            row = _row(run["row"])
            current = current_reader(row)
            if asyncio.iscoroutine(current):
                current = await current
            frozen = load_json(scratch / "research-input.json")
            resuming = bool(run.get("route") == "gathered" and frozen and
                            ((run.get("seats") or {}).get("gatherer") or
                             (run.get("sessionId") and run.get("manifestPath") and run.get("gathererSocket"))))
            if resuming:
                packet, previous, base = frozen["packet"], frozen.get("previous") or previous, frozen.get("base") or {}
                _save_run(cache, run, resumeGatherer=True)
            else:
                if run["kind"] == "probe" and gather.__module__ == "oc_view_story":
                    # Cheap metadata first: an unchanged program spends no body read and no model call.
                    from oc_view_story import probe_program
                    metadata = await probe_program(run["target"], wf=wf, previous_cut=previous.get("cut"),
                                                   purpose_sources=previous.get("purposeSources"))
                    purpose = await _purpose_probe(wf, run, previous, metadata) if previous else metadata.get("purposeChanged")
                    action = choose_action(previous, run["configuration"], probe={"changed": metadata.get("changed"),
                                           "purposeChanged": purpose}, refresh=run.get("refresh", False), now=clock())
                    if not action.get("kind"):
                        await complete_markers(cache, run, wf=wf)
                        next_at = action.get("nextAutomaticAt")
                        held = None
                        if next_at:
                            base_id = (previous.get("build") or {}).get("runId")
                            base_run = _run_get(cache, base_id) if base_id else None
                            built_from = (base_run or {}).get("startedAt") or (previous.get("account") or {}).get("at")
                            held = _held_changes(metadata, previous.get("cut"), built_from)
                        return _no_generation(cache, run, scratch, action.get("reason"), clock,
                                              freshness="metadata-only", nextAutomaticAt=next_at,
                                              heldChanges=held)
                    if action["kind"] != "probe":
                        _save_run(cache, run, kind=action["kind"], regather=action.get("regather", False), reason=action.get("reason"))
                # The deterministic packet: one cached scry, the whole program, plus the
                # changes since the delta base's cut from the same rows.
                packet = await gather(run["target"], wf=wf, card=run["row"].get("card"), sessions=run["row"].get("members"),
                                      previous_cut=previous.get("cut"), packet=None, regather=run.get("regather", False),
                                      delta=False, current=current, changes_cut=base.get("cut") if _usable(base) else None,
                                      earlier_records=True)  # Dan's ruling 1 ([ap:FAALZ9]): the earlier-record Docks too
                # §4, as tool mode has it: a frame over half the writer's ceiling sends the other Briefs by reference.
                _fit_frame(cache, run, packet, CEILING_TOKENS)
                purpose_changed = bool(previous.get("purposeFingerprint") and packet.get("purposeFingerprint") != previous["purposeFingerprint"])
                if run["kind"] in ("probe", "delta") or purpose_changed and not run.get("regather"):
                    action = choose_action(previous, run["configuration"], probe={"changed": packet.get("changed"),
                                           "purposeChanged": purpose_changed}, refresh=run.get("refresh", False), now=clock())
                    if not action.get("kind") or action["kind"] == "probe":
                        await complete_markers(cache, run, wf=wf)
                        return _no_generation(cache, run, scratch, action.get("reason") or
                                              "No eligible new program records; the known account was reused.", clock)
                    _save_run(cache, run, kind=action["kind"], regather=action.get("regather", False), reason=action.get("reason"))
                # Measure the direct route (the whole packet) and route by size.
                direct = prompt_builder(packet, card=run["row"].get("card"), prior=None, current=current,
                                        hint=run.get("hint"), now=clock(), state=run["row"].get("state"))
                changes = packet.get("changes")
                plan = plan_build({"kind": run["kind"], "regather": run.get("regather"), "reason": run.get("reason")},
                                  estimated=opus_tokens(direct), base=base, configuration=run["configuration"],
                                  now=clock(),
                                  changes_estimated=opus_tokens(changes.get("text") or "") if changes else None)
                _save_run(cache, run, route=plan["route"], kind=plan["kind"], reason=plan["reason"], plan=plan,
                          baseKey=(standing_key if plan["kind"] == "delta" else None))
            _save_run(cache, run, observedCut=packet.get("cut"), gatheringAction=run.get("route"))
            await _generation_marker(cache, run, wf)
            route = None
            if writer is None:
                from oc_view_summary import _writer, summarize_one
                model = run["configuration"]["model"]
                route = await asyncio.to_thread(_writer().capture_route,
                                                 **({"model": model} if "/" in model else {}))
            refusal, quota_line = await asyncio.to_thread(quota, **({"route": route} if bind_quota and route else {}))
            _save_run(cache, run, quota=quota_line)
            if refusal:
                with _boom(clock=clock) as boom:
                    boom.record_failure(run["runId"], failed_stage="writer", error_code="quota_refused",
                                        error_detail=refusal, set_cooldown=True, quota_refused=True, now=clock())
                await complete_markers(cache, run, wf=wf)
                shutil.rmtree(scratch, ignore_errors=True)
                return _run_get(cache, run["runId"]) or run
            delta = run["kind"] == "delta"
            bundle, trim = packet, None
            if run["route"] == "direct":
                packet.pop("changes", None)
            if run["route"] == "gathered":
                from oc_view_research import gather_research, trim_research
                if not run.get("gathererParent"):
                    _save_run(cache, run, gathererParent=await result_parent(wf, run))
                researcher = researcher or gather_research
                if not resuming:
                    # The references block for the gatherer alone (Part A and the curated DECISIONs, Dan 2026-11-15/16):
                    # on the packet as data, never in its orientation, so the writer's input stays byte for byte.
                    packet["references"] = await _standing_references(packet, wf, scratch)
                    write_json(scratch / "research-input.json", {"packet": packet, "previous": previous,
                                                                 "base": base if delta else None})
                async def progress(**changes):
                    _progress(cache, run, **changes)
                selected = await researcher(run, packet, base=base if delta else None, wf=wf, progress=progress)
                orientation = packet.get("orientation") or ""
                if orientation and orientation in selected.get("text", ""):
                    orientation = ""
                bundle = {key: value for key, value in packet.items() if key != "changes"}
                bundle.update(selected, orientation=orientation, history="", overlays="")
                _save_run(cache, run, usage=selected.get("usage") or {},
                          sessionId=selected.get("sessionId") or run.get("sessionId"),
                          investigator=selected.get("investigator") or run.get("investigator"))
                trim = trim_research
            # Native messages are current context, not a generation trigger.
            # Refresh them after preparation/research using the gathered registry,
            # without rewriting files an active gatherer may still be reading.
            latest_row = _row(run["row"])
            latest_row.registry = packet.get("registry") or []
            latest_row.quick = packet.get("quick")
            current = current_reader(latest_row)
            if asyncio.iscoroutine(current):
                current = await current
            if run["route"] == "direct" and "measurements" in bundle:
                from oc_view_story import _finalize
                bundle.setdefault("cut", {})["messages"] = {}
                bundle = _finalize(bundle, current)
            elif isinstance(current, dict):
                from oc_view_story import _hash
                bundle.setdefault("cut", {})["messages"] = {
                    m.get("id") or _hash([m.get("sessionId"), m.get("at"), m.get("text")]):
                        {"sessionId": m.get("sessionId"), "at": m.get("at"), "fingerprint": _hash(m.get("text") or ""), "incorporated": True}
                    for m in current.get("messages") or []}
            _save_run(cache, run, state="rendering")
            prior = base.get("account") if delta else None

            def build(source, material):
                return prompt_builder(source, card=run["row"].get("card"), prior=prior, current=material,
                                      hint=run.get("hint"), now=clock(), state=run["row"].get("state"))

            prompt, bundle, current = await _within_ceiling(cache, run, bundle, current, build, trim=trim, wf=wf)
            if run["route"] == "gathered":
                # The renderer's actual selected bodies (after any trim or drop) are the evidence.
                messages = (bundle.get("cut") or {}).get("messages") or {}
                bundle["cut"] = _research_cut(packet, bundle, base if delta else previous,
                                              changes=packet.get("changes") if delta else None)
                bundle["cut"]["messages"] = messages
            (scratch / "prompt.txt").write_text(prompt, encoding="utf-8", newline="\n")
            _save_run(cache, run, state="summarizing", promptCharacters=len(prompt), promptBytes=len(prompt.encode("utf-8")),
                      estimatedTokens=opus_tokens(prompt))
            def call():
                with writer_slot(cache.directory.parent):
                    args = (prompt, run["configuration"]["model"], run["configuration"]["effort"])
                    return writer(*args) if writer is not None else summarize_one(*args, route=route)
            account = await asyncio.to_thread(call)
            if account.get("status") != "ready" or not str(account.get("text") or "").strip():
                error_code = account.get("error_code") or "writer_failed"
                error_detail = account.get("error") or "The account writer returned no useful text."
                with _boom(clock=clock) as boom:
                    boom.record_failure(run["runId"], failed_stage="writer", error_code=error_code,
                                        error_detail=error_detail, set_cooldown=True,
                                        quota_refused=bool(account.get("quota_refused")), now=clock())
                await complete_markers(cache, run, wf=wf)
                shutil.rmtree(scratch, ignore_errors=True)
                return _run_get(cache, run["runId"]) or run
            account["runId"] = run["runId"]
        # The generated answer is safe on disk and recorded in SQLite before anything else can fail.
        question = effective_hint(run.get("hint")) is not None
        if question and not isinstance(run.get("asker"), dict):
            # Who asked, resolved once from the run's caller (as result_parent resolves it), for the history.
            _save_run(cache, run, asker=await asyncio.to_thread(asker_of, cache, run))
        draft_path, draft_sha = _write_draft(scratch, account, bundle, packet,
                                             base if (tool or run["kind"] == "delta") else None)
        _stage(cache, run, clock=clock, state="generated", writer_state="completed",
               writer_kind=("tool_answerer" if tool else "sealed_opencode"), writer_model=account.get("model"),
               writer_effort=account.get("effort"), writer_seconds=account.get("seconds"),
               writer_completed_at=clock(), generation_path=draft_path, generation_sha256=draft_sha,
               usage={**(run.get("usage") or {}), ("answerer" if tool else "sealed"): {
                   "usage": account.get("usage") or {}, "model": account.get("model"),
                   "effort": account.get("effort"), "account": account.get("account"),
                   "seconds": account.get("seconds")}})
        _stage(cache, run, clock=clock, state="publishing")
        entry = _entry_after(run, previous, account, bundle, base=base)
        record_id = None
        if question and not run.get("is_standing"):
            record = question_record(record=entry.get("record") or run["runId"], program=run["program"],
                                     key=run["key"], question=effective_hint(run.get("hint")),
                                     answer=account["text"], asked_at=run.get("startedAt"),
                                     answered_at=account.get("at"), asker=run.get("asker"),
                                     partial=is_partial(account))
            cache.save_question(record)
            record_id = record["runId"]
        body_path, body_sha256 = cache.write_body_blob(run["runId"], account["text"])
        cut = entry.get("cut")
        cut_path = cut_sha256 = None
        if isinstance(cut, dict):
            cut_path, cut_sha256 = cache.write_cut_blob(run["runId"], cut)
        # The shared gathering is always the deterministic packet, whichever route wrote the account.
        stored = {key: value for key, value in packet.items() if key not in ("changes", "sections")}
        cache.store_gathering({**stored, "text": stored.get("text") or "", "gatheredAt": clock(),
                               "hint": None, "mode": "deterministic",
                               "policy": stored.get("policy") or run["configuration"]["policy"],
                               "accountPolicy": run["configuration"]["policy"]})
        coverage = bundle.get("coverage") if isinstance(bundle.get("coverage"), dict) else {}
        with _boom(clock=clock) as boom:
            published = boom.publish_account(
                run["runId"], body_path=body_path, body_sha256=body_sha256,
                cut_path=cut_path, cut_sha256=cut_sha256,
                last_full_at=entry.get("lastFullAt"), delta_count=int(entry.get("deltaCount") or 0),
                published_model=account.get("model"), published_effort=account.get("effort"),
                published_policy=run["configuration"].get("policy"),
                published_seconds=account.get("seconds"),
                purpose_fingerprint=entry.get("purposeFingerprint"),
                coverage_status=(coverage.get("status") if coverage.get("status") in ("complete", "partial")
                                 else "unknown"),
                is_partial=is_partial(account), coverage_detail=coverage or None,
                record_id=record_id, account_detail_patch=_entry_detail(entry), now=clock())
        if published.get("publication_state") == "superseded":
            # A newer run already published: this late answer is retained on its own run, never an error.
            shutil.rmtree(scratch, ignore_errors=True)
            return _run_get(cache, run["runId"]) or run
        run.update(state="ready", localPublished=True, finishedAt=clock(), error=None, nextAutomaticAt=None)
        if question:
            # The answer nodes, after local publication: a node never holds up or fails the stored answer.
            try:
                await _answer_nodes(cache, run, wf)
            except Exception as error:  # noqa: BLE001
                run["warning"] = f"The answer node was not written ({error}); the answer itself is stored."
        latest = _run_get(cache, run["runId"]) or run
        if latest.get("fullOwed"):
            # An explicit refresh joined this run mid-build: a fresh run carries the owed full rebuild.
            try:
                request(cache, key=run["key"], configuration=run["configuration"],
                        row=run.get("row") or {"handle": run.get("target")}, hint=run.get("hint"),
                        mode=run.get("mode", "summary"), refresh=True, json_mode=bool(run.get("json")),
                        now=clock(), start=None)
            except Exception as error:  # noqa: BLE001 - the published answer stays; the owed rebuild is reported
                run["warning"] = f"The owed full rebuild did not start ({error})."
            return latest
        if question:
            # A caller that joined after the nodes were written and before `ready` added its target too late for them.
            await _answer_nodes(cache, run, wf, only_new=True)
        await complete_markers(cache, run, wf=wf)
        latest = _run_get(cache, run["runId"]) or run
        if run.get("warning"):  # post-publish marker/node warnings live on this in-memory outcome
            latest["warning"] = run["warning"]
        shutil.rmtree(scratch, ignore_errors=True)
        return latest


def find_run(run_id, *, root=None, program=None):
    """Read a run through Room; migration and stale-build refusals propagate, never become an unknown run to poll."""
    from engine.prog.boom import BoomNotMigrated
    from engine.store import StaleBuildError
    try:
        with _room() as room:
            answer = room.boom_run(run_id)
            if ((answer.get("error") or {}).get("code") == "unknown_coverage"
                    and (answer.get("coverage") or {}).get("store") == "stale_build"):
                raise room.store.reader_stale_error
    except (StaleBuildError, BoomNotMigrated):
        raise
    except Exception:  # noqa: BLE001 - no run, or an unreadable store: not found for this caller
        return None
    if not answer.get("ok"):
        if (answer.get("error") or {}).get("code") == "boom_migration_pending":
            raise BoomNotMigrated("Boom SQLite migration pending (prog_boom_meta['migrated_v2_at'] unset)")
        return None
    data = answer.get("data") or {}
    if program and data.get("program_uuid") != program:
        return None
    return _run_view(data)


ANSWER_GUARD_LINES, ANSWER_HEAD_LINES, ANSWER_TAIL_LINES = 400, 250, 100


# @beacon[
#   id=oc-view-run@show_asked,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=oc.sh view "[ap:PROG]" --asked [--since T] [--limit N | --all] [--json]: stored questions about one program from slim records (Cache.questions), newest first, one cropped row each (asked_row: run id · answered · asker · first 100 chars · size · node), 10 by default with oc_common.cap_line (+N more older · --all); --json returns the records without their answers untouched; a pre-cutover Boom store raises BoomNotMigrated instead of printing an empty history. Free: no build, no model, no Workflowy write.,
# ]
def show_asked(handle, *, since=None, limit=None, json_mode=False, root=None) -> int:
    """`--asked` → exit code: 0, or 1 when the program cannot be identified (one line). `since` is epoch seconds;
    `limit` None is ASKED_LIMIT, 0 every question."""
    import sys
    from oc_common import cap_line
    from oc_view_cache import ASKED_LIMIT, Cache, ROOT, asked_row
    from engine.prog.boom import BoomNotMigrated
    root = Path(root or ROOT)
    try:
        program = canonical_program(handle, root=root)
    except BoomNotMigrated:
        raise
    except Exception as error:  # noqa: BLE001 - a look never fails loudly
        print(f"No question history for {handle}: {error}", file=sys.stderr if json_mode else sys.stdout)
        return 1
    rows = Cache(program, root=root).questions(since=since)
    limit = ASKED_LIMIT if limit is None else limit
    shown = rows[:limit] if limit else rows
    if json_mode:
        print(json.dumps([{key: value for key, value in row.items() if key != "answer"} for row in shown],
                         ensure_ascii=False))
        return 0
    if not rows:
        print(f"No stored questions about {handle}" + (" in that window." if since is not None else "."))
        return 0
    print(f"{len(rows)} stored question{'' if len(rows) == 1 else 's'} about {handle}, newest first"
          + (f" (the newest {len(shown)})" if len(shown) < len(rows) else "") + ":")
    for row in shown:
        print(asked_row(row))
    if len(shown) < len(rows):
        print(cap_line(len(rows) - len(shown), flag="--all", noun="older"))
    return 0


# @beacon[
#   id=oc-view-run@show_answer,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=oc.sh view --answer RUN resolves only through indexed Room.boom_answer with optional program scope and off-snapshot SHA-256 verification. Stale Room envelopes re-raise the Store reader refusal for CLI exit 75 before presentation; other Store.reader open failures, including corrupt SQLite files, become typed store_unavailable errors. No disk search, canonical-program fallback or StoreError swallow remains; migration/content failures propagate, a missing answer exits 1 and may name its in-flight Room run, and verified questions keep their exact text, display guard and keep-under presentation.,
# ]
def show_answer(run_id, *, program=None, keep_under=None, json_mode=False, root=None, keeper=None) -> int:
    """One verified answer; exit 1 on a miss, stale-build exit 75 or typed failure before JSON/text presentation."""
    import sqlite3
    import sys
    from oc_view_cache import Cache, ROOT, answer_header, answer_size
    from engine.prog.boom import BoomAnswerError, BoomNotMigrated
    from engine.store import StaleBuildError, StoreError
    root = Path(root or ROOT)
    try:
        with _room() as room:
            result = room.boom_answer(program, run_id, root=root)
            receipt = (room.boom_run(run_id) if (result.get("error") or {}).get("code") == "boom_answer_not_found"
                       else None)
            for answer in (result, receipt or {}):
                if ((answer.get("error") or {}).get("code") == "unknown_coverage"
                        and (answer.get("coverage") or {}).get("store") == "stale_build"):
                    raise room.store.reader_stale_error
    except (StaleBuildError, BoomNotMigrated):
        raise
    except (StoreError, sqlite3.Error, OSError) as error:
        raise BoomAnswerError("store_unavailable", str(error)) from error
    if not result.get("ok"):
        error = result.get("error") or {}
        code, message = error.get("code"), error.get("message") or "The Boom answer could not be read."
        if code in ("boom_not_migrated", "boom_migration_pending"):
            raise BoomNotMigrated(message)
        if code != "boom_answer_not_found":
            raise BoomAnswerError(code or "store_unavailable", message)
        receipt_error = (receipt or {}).get("error") or {}
        if receipt_error and receipt_error.get("code") != "not_found":
            raise BoomAnswerError("store_unavailable", receipt_error.get("message") or "The Boom run could not be read.")
        run = (receipt or {}).get("data") or {}
        why = (f"its build is {run.get('state')}: oc.sh view --wait-on {run_id} --wait 540"
               if run and run.get("state") not in TERMINAL else "no question history holds that run id")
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
    cache = Cache(verified["program_uuid"], root=root)
    effective_id = verified["effective_record_id"]
    kept = (keeper or keep_lines)(cache, effective_id, list(keep_under)) if keep_under else []
    if keep_under:
        record = cache.load_question(effective_id)
        if record is None:
            raise BoomAnswerError("blob_missing", f"The stored question disappeared while keeping {effective_id}.")
    if json_mode:
        print(json.dumps({**record, **({"kept": kept} if keep_under else {})}, ensure_ascii=False))
        return 0
    handle = verified["program"] or record.get("program")
    nodes = [row["ap"] for row in record.get("nodes") or [] if isinstance(row, dict) and row.get("ap")]
    print(answer_header(record, handle) + f" · {answer_size(record.get('size') or len(record['answer']))} characters"
          + (" · partial" if record.get("partial") else "") + (" · node " + ", ".join(nodes) if nodes else ""))
    print("\nQuestion:\n" + record["question"] + "\n\nAnswer:")
    lines = record["answer"].split("\n")
    if len(lines) > ANSWER_GUARD_LINES:
        where = (f"node {nodes[0]} (node.read with start_line/end_line), or " if nodes else "") + \
            f"the \"answer\" field of {cache.question_path(record['runId'])}"
        lines = [*lines[:ANSWER_HEAD_LINES],
                 f"… [lines {ANSWER_HEAD_LINES + 1}–{len(lines) - ANSWER_TAIL_LINES} of {len(lines)} elided: the whole "
                 f"answer is {where}] …", *lines[-ANSWER_TAIL_LINES:]]
    print("\n".join(lines))
    for row in kept:
        print(row["line"])
    return 0


# @beacon[
#   id=oc-view-run@wait_runs,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=The --wait / --wait-on poll: reads each run through the read-only Room.boom_run projection every two seconds until it is ready or failed or the wait ends; returns the unfinished (program, run) pairs; find_run's BoomNotMigrated propagates instead of a silent ready, no Workflowy marker or socket is involved and no run JSON is read.,
# ]
def wait_runs(pending, seconds, *, root=None, sleep=time.sleep, clock=time.monotonic):
    """Wait on local build receipts; returns the (program, runId) pairs still running at the deadline."""
    deadline = clock() + max(0, seconds)
    pending = list(dict.fromkeys(pending))
    while True:
        # A receipt that no longer exists is not waited on: the next view shows what the cache holds.
        pending = [(program, run_id) for program, run_id in pending
                   if (find_run(run_id, root=root, program=program) or {"state": "ready"}).get("state") not in TERMINAL]
        if not pending or clock() >= deadline:
            return pending
        sleep(min(2.0, max(0.0, deadline - clock())))


def earlier_keys(thread, numbers) -> list:
    """The earlier questions a tool answer attaches: the combiner's picks (thread["selected"]) plus the gatherer's
    `earlier N` lines (render_manifest's "earlier", numbers into thread["offered"]), in offered order, oldest first."""
    thread = thread if isinstance(thread, dict) else {}
    offered = [row for row in thread.get("offered") or [] if isinstance(row, dict) and row.get("key")]
    numbers = set(numbers or [])
    wanted = set(thread.get("selected") or []) | {row["key"] for row in offered if row.get("n") in numbers}
    keys = [row["key"] for row in offered if row["key"] in wanted]
    return keys + [key for key in thread.get("selected") or [] if key not in keys]


def _with_base(cache, run, keys) -> tuple[list, dict]:
    """The earlier answers a full build attaches: `keys` (oldest first) with the run's same-words earlier answer
    (question_base, on the receipt as "base") put in its place by time when a full build replaces its delta or asks
    again with --refresh ([ap:NO3P6I] §1.8: the old answer then attached as related) → (keys, {key: slim record} for one
    whose heavy entry is gone). A delta, a near-repeat (its base is among the picks already) or no base: unchanged."""
    from oc_view_cache import _usable
    base = run.get("base") if isinstance(run.get("base"), dict) else {}
    keys = list(keys or [])
    if run.get("kind") == "delta" or not base.get("sameWords") or not base.get("key") or base["key"] in keys:
        return keys, {}
    entries, records = _entries(cache), {}
    if not _usable(entries.get(base["key"])):
        record = cache.load_question(base.get("recordId")) if base.get("recordId") else None
        if not record or not str(record.get("answer") or "").strip():
            return keys, {}
        records[base["key"]] = record

    def at(key):
        return ((entries.get(key) or {}).get("account") or {}).get("at") or (records.get(key) or {}).get("answeredAt") or 0
    place = next((position for position, key in enumerate(keys) if at(key) > at(base["key"])), len(keys))
    return [*keys[:place], base["key"], *keys[place:]], records


def tool_material(cache, run, packet, rendered, *, chosen=None) -> dict:
    """The answering agent's material for a tool run, from the packet and the gatherer's render (render_handoff),
    as `view_run --measure` composes it for the gatherer and the owner after it: {"bundle", "thread", "gathered",
    "chosen", "threadRecord"} for build_prompt(bundle, …, thread=, gathered=). Direct: the whole packet; gathered:
    the packet's frame with the gatherer's packet selection in place of its history, as the sealed gathered route
    has it. The thread is every chosen earlier question whole (earlier_keys, thread_block; an older one from its slim
    record when its cache entry is gone); `chosen`
    (the owner's ceiling, past its other steps) replaces that choice with the keys still attached. Confirmed
    incomplete research is labelled in the material and counted against the same ceiling."""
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
        # The picks, and a same-words answer whose delta this full build replaces (attached as related, _with_base).
        chosen = _with_base(cache, run, earlier_keys(run.get("thread"), rendered.get("earlier")))[0]
    else:
        chosen = list(chosen)
    # An older question the gatherer attached may have no cache entry left: its slim record holds the answer.
    records = {row["key"]: cache.load_question(row["recordId"]) for row in (run.get("thread") or {}).get("offered") or []
               if isinstance(row, dict) and row.get("older") and row.get("key") in chosen and row.get("recordId")}
    records.update(_with_base(cache, run, [])[1])
    thread = thread_block(_entries(cache), chosen, records) if chosen else {"text": ""}
    if (run.get("investigator") or {}).get("researchIncomplete"):
        note = (f"**{RESEARCH_INCOMPLETE}** — The gatherer stopped before finishing. "
                "Use the evidence it saved, and check any gaps that matter to the answer.")
        bundle["orientation"] = "\n\n".join(part for part in (bundle.get("orientation"), note) if part)
    return {"bundle": bundle, "thread": thread["text"], "gathered": rendered.get("outsideText") or "",
            "chosen": chosen, "threadRecord": {key: value for key, value in thread.items() if key != "text"}}


async def _answer_overhead(run, prompt, wf):
    """The answering seat's fixed overhead around the material (piece 7's brief and the three clauses, read live),
    in tokens, for --measure's informational line; None when it cannot be had. The brief is composed in a throwaway
    folder, so the run's own scratch is never written (Conductor -001's ruling: not counted against C)."""
    import tempfile
    from oc_view_cache import opus_tokens
    try:
        from oc_view_answer import prepare_answer, read_clauses
        clauses = await read_clauses(wf)
        with tempfile.TemporaryDirectory(prefix="boom-measure-") as folder:
            made = prepare_answer({**run, "scratch": folder}, prompt, clauses=clauses)
        return opus_tokens(max(0, len(made["attachment"]) - len(prompt)))
    except Exception:  # noqa: BLE001 - an informational line only
        return None


# @beacon[
#   id=oc-view-run@measure,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=oc.sh view_run --measure RUN, the tool-mode gatherer's check before it finishes: reads the run receipt, the packet the owner froze (research-input.json) and the gatherer's manifest, renders it exactly as the owner will (render_handoff), composes the answering agent's first message (tool_material, build_prompt with thread and gathered) and prints the hand-off's size, the whole first message against C, the room left and every gap, one line each; exit 0 fits, 1 over (the last line says by how much), 2 the run, its packet or its manifest missing or unparseable.,
# ]
async def measure(run_id, *, root=None, wf=None, now=None) -> tuple[int, list[str]]:
    """(exit code, lines) for `oc.sh view_run --measure RUN` (contract [ap:547BDB] §2). It reads what the owner leaves
    for a tool run: the SQLite run (scratch, tools, route, thread, hint, row, manifestPath),
    ‹scratch›/research-input.json {"packet": …} and the manifest (manifestPath, else ‹scratch›/research-manifest.txt)."""
    from oc_view_cache import CHARS_PER_TOKEN, Cache, ROOT, opus_tokens
    from oc_view_answer import run_asker
    from oc_view_research import ResearchError, render_handoff
    from oc_view_summary import build_prompt
    root = Path(root or ROOT)
    run = find_run(run_id, root=root)
    if not run:
        return 2, [f"❌ No boom run {run_id} under {root}: nothing to measure."]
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
    except OSError:
        manifest = ""
    if not manifest.strip():
        return 2, [f"❌ The manifest {path} is missing or empty: write it, then measure again."]
    try:
        rendered = await render_handoff(run, manifest, packet, wf=wf)
    except ResearchError as error:
        return 2, [f"❌ {error}"]
    material = tool_material(Cache(run["program"], root=root), run, packet, rendered)
    row, agent = run.get("row") or {}, run_asker(run)
    prompt = build_prompt(material["bundle"], card=row.get("card"), prior=None, current=None, hint=run.get("hint"),
                          now=time.time() if now is None else now, state=row.get("state"),
                          thread=material["thread"] or None, gathered=material["gathered"] or None,
                          **({"asker": agent} if agent else {}))
    ceiling, tokens = int(numbers["ceiling"]), opus_tokens(prompt)
    rows = rendered.get("items") or []
    handoff = len(rendered.get("text") or "") + len(rendered.get("outsideText") or "")
    counts = [f"{sum(not r.get('packet') and r['status'] != 'missing' for r in rows)} from outside the packet",
              f"{sum(bool(r.get('packet')) and r['status'] not in ('missing', 'omitted') for r in rows)} from the packet",
              f"{sum(r['status'] == 'omitted' for r in rows)} left out as already in the packet"]
    earlier = rendered.get("earlier") or []
    lines = [f"Hand-off: {handoff:,} characters rendered, about {opus_tokens(handoff):,} tokens ({', '.join(counts)}"
             + (f"; earlier {', '.join(map(str, earlier))}" if earlier else "") + ").",
             f"First message: about {tokens:,} of {ceiling:,} tokens (C, this size's ceiling; {len(prompt):,} characters).",
             f"Room left: about {ceiling - tokens:,} tokens ({int((ceiling - tokens) * CHARS_PER_TOKEN):,} characters)."
             if tokens <= ceiling else "Room left: none."]
    overhead = await _answer_overhead(run, prompt, wf) if wf is not None else None
    if overhead is not None:
        lines.append(f"Answering brief and clauses: about {overhead:,} tokens, not counted against the ceiling.")
    gaps = rendered.get("gaps") or []
    lines += [f"Gap: {gap.get('kind')} {gap.get('locator')}: {gap.get('reason')}" for gap in gaps] or ["Gaps: none."]
    if tokens > ceiling:
        over = tokens - ceiling
        lines.append(f"Over by about {over:,} tokens ({int(over * CHARS_PER_TOKEN):,} characters): trim or summarize "
                     "your hand-off, then measure again.")
        return 1, lines
    return 0, lines


# @beacon[
#   id=oc-view-run@publish_only,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Detached publication-recovery entry (`oc.sh view_run --publish-only --run ID`): attaches owner witness via Boom.attach_owner(replace_dead=True), verifies the retained draft.json SHA-256 (failing with generation_blob_missing if absent/corrupt), writes permanent question/body/cut blobs, and commits Boom.publish_account without rerunning gatherer or writer.,
# ]
def publish_only(run_id, *, root=None, scratch=None) -> int:
    """`view_run --publish-only --run ID`: publish one retained generation, never calling a writer or gatherer."""
    import sys
    from oc_view_cache import Cache, ROOT, SCRATCH, effective_hint, is_partial, question_record
    row = _run_row(run_id)
    if not row:
        print(f"No boom run {run_id}: nothing to publish.", file=sys.stderr)
        return 1
    run = _run_view(row)
    pid_now = os.getpid()
    start_now = process_start(pid_now)
    boot_now = _boot_id()
    if start_now is not None and boot_now is not None:
        with _boom() as boom:
            boom.attach_owner(run_id, pid_now, start_now, boot_now, replace_dead=True)
    cache = Cache(run.get("program"), root=Path(root or ROOT), scratch=Path(scratch or SCRATCH))
    draft = _draft(run)
    account = draft.get("account") if isinstance(draft, dict) else None
    if not isinstance(account, dict) or not isinstance(account.get("text"), str):
        with _boom() as boom:
            boom.record_failure(run_id, failed_stage="publication", error_code="generation_blob_missing",
                                error_detail="Retained generation draft missing or SHA-256 mismatch.",
                                set_cooldown=True)
        return 1
    bundle = draft.get("bundle") if isinstance(draft.get("bundle"), dict) else {}
    entry = _entry_after(run, _entry(cache, run["key"]) or {}, account, bundle, base=draft.get("base") or run.get("base"))
    question = effective_hint(run.get("hint")) is not None and not run.get("is_standing")
    record_id = None
    if question:
        record = question_record(record=entry.get("record") or run["runId"], program=run["program"], key=run["key"],
                                 question=effective_hint(run.get("hint")), answer=account["text"],
                                 asked_at=run.get("startedAt"), answered_at=account.get("at"),
                                 asker=run.get("asker"), partial=is_partial(account))
        cache.save_question(record)
        record_id = record["runId"]
    body_path, body_sha256 = cache.write_body_blob(run_id, account["text"])
    cut = entry.get("cut")
    cut_path = cut_sha256 = None
    if isinstance(cut, dict):
        cut_path, cut_sha256 = cache.write_cut_blob(run_id, cut)
    coverage = bundle.get("coverage") if isinstance(bundle.get("coverage"), dict) else {}
    try:
        with _boom() as boom:
            boom.publish_account(
                run_id, body_path=body_path, body_sha256=body_sha256, cut_path=cut_path, cut_sha256=cut_sha256,
                last_full_at=entry.get("lastFullAt"), delta_count=int(entry.get("deltaCount") or 0),
                published_model=account.get("model"), published_effort=account.get("effort"),
                published_policy=run["configuration"].get("policy"), published_seconds=account.get("seconds"),
                purpose_fingerprint=entry.get("purposeFingerprint"),
                coverage_status=(coverage.get("status") if coverage.get("status") in ("complete", "partial")
                                 else "unknown"),
                is_partial=is_partial(account), coverage_detail=coverage or None, record_id=record_id,
                account_detail_patch=_entry_detail(entry))
    except Exception as error:  # noqa: BLE001 - one line, non-zero, no second generation
        print(f"Publication of {run_id} failed: {error}", file=sys.stderr)
        return 1
    shutil.rmtree(Path(run.get("scratch") or (Path(scratch or SCRATCH) / run_id)), ignore_errors=True)
    return 0


def main(argv=None):
    """Internal launcher route, not another public boom/research command; `--measure RUN` is the tool-mode
    gatherer's own check of its hand-off (measure); `--publish-only --run RUN` publishes a retained generation."""
    import sys
    from oc_view_cache import Cache, ROOT, SCRATCH
    parser = argparse.ArgumentParser(description="Internal detached boom owner; --measure RUN measures a tool-mode "
                                                 "gatherer's hand-off against the answering agent's ceiling")
    parser.add_argument("--program")
    parser.add_argument("--run")
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--scratch", type=Path, default=SCRATCH)
    parser.add_argument("--publish-only", action="store_true",
                        help="publish RUN's retained generation without calling a writer or gatherer")
    parser.add_argument("--measure", metavar="RUN", help="render RUN's gatherer manifest as the owner will and print "
                        "its size against the ceiling C (exit 0 fits, 1 over, 2 missing or unparseable)")
    args = parser.parse_args(argv)
    if args.publish_only:
        if not args.run:
            parser.error("--publish-only requires --run")
        return publish_only(args.run, root=args.root, scratch=args.scratch)
    if args.measure:
        async def measured():
            try:
                from oc_seal import SealClient
                client = SealClient()
                wf = await client.__aenter__()
            except Exception:  # noqa: BLE001 - no daemon: the items that need Workflowy become gaps
                return await measure(args.measure, root=args.root)
            try:
                return await measure(args.measure, root=args.root, wf=wf)
            finally:
                await client.__aexit__(None, None, None)
        code, lines = asyncio.run(measured())
        print("\n".join(lines), file=sys.stderr if code == 2 else sys.stdout)
        return code
    if not (args.program and args.run):
        parser.error("the following arguments are required: --program, --run")
    cache = Cache(args.program, root=args.root, scratch=args.scratch)
    result = asyncio.run(owner(cache, args.run))
    return 0 if result and result.get("state") == "ready" else 1


if __name__ == "__main__":
    raise SystemExit(main())
