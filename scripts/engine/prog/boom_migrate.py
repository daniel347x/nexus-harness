"""The W4-C Boom cutover importer: today's per-program JSON → ``prog_boom_*`` in ONE crash-safe transaction.

The sequence is the contract's (UnitSpec W4-C §6.1 item 9, §6.5 step 4): drain the pre-push CLI ``run-*.lock``
owners, hold ``.sweep.lock`` and every program's ``.locks/program.lock``, read every legacy file in place (never
renaming or deleting a source before the SQLite commit), write and fsync every durable content blob — run-keyed
Markdown bodies, cut JSON and permanent question records — and then commit ALL programs, aliases, accounts, runs
and ``prog_boom_meta['migrated_v2_at']`` in ONE ``Store.write("prog")`` transaction.  Only after that commit are
the legacy ``program.json`` / ``entry.json`` / ``run.json`` files renamed to ``*.pre-w4c-migrated``.  A crash before
the commit rolls SQLite back leaving every source untouched, so a rerun migrates cleanly; a crash after it leaves
a healthy SQLite whose rerun only finishes the archival, with zero duplicate rows.  Scratch ``generation.json``
files are never renamed: publication recovery still needs them.

Reads are strict: any unreadable or non-object JSON aborts the whole cutover with zero writes.  The dry run reads
only (``Store.reader()``) and writes nothing, SQLite or disk.
"""
from __future__ import annotations

from contextlib import ExitStack
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import time
from typing import Any, Mapping, Sequence

from .boom import Boom, BoomError, request_sha256
from ..store import Store

ARCHIVE_SUFFIX = ".pre-w4c-migrated"
PROGRAM_UUID = re.compile(r"[0-9a-f][0-9a-f-]{7,63}")
TERMINAL_STATES = frozenset({"ready", "failed", "cancelled"})
_MODES = ("summary", "tools")
_KINDS = ("probe", "focus", "delta", "full")
_ROUTES = ("direct", "gathered")
_RUN_STATES = frozenset({
    "launching", "probing", "gathering", "gathered", "rendering", "summarizing",
    "generated", "publishing", "ready", "failed", "cancelled",
})
_SQLITE_MISSING = (sqlite3.OperationalError,)

__all__ = [
    "ARCHIVE_SUFFIX", "apply_migration", "drain_legacy_owners", "plan_migration", "plan_summary",
    "verify_parity",
]


# --------------------------------------------------------------------------- small values & files


def _cache():
    import oc_view_cache
    return oc_view_cache


def _now(now: float | None) -> float:
    return float(time.time() if now is None else now)


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and number not in (float("inf"), float("-inf")) else None


def _int(value: Any) -> int | None:
    number = _number(value)
    return int(number) if number is not None else None


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _read_document(path: Path, what: str) -> tuple[dict, bytes]:
    """One legacy JSON object, read whole; anything unreadable, undecodable or non-object is a loud abort."""
    try:
        data = path.read_bytes()
    except OSError as error:
        raise BoomError(f"{what} at {path} could not be read: {error}") from error
    try:
        value = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        raise BoomError(f"{what} at {path} is not valid JSON: {error}") from error
    if not isinstance(value, dict):
        raise BoomError(f"{what} at {path} is not a JSON object")
    return value, data


def _json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _json_bytes(value: Any) -> bytes:
    return (_json_text(value) + "\n").encode("utf-8")


def _body_bytes(text: str) -> bytes:
    return text.encode("utf-8")


def _atomic_fsync_write(path: Path, data: bytes) -> str:
    """Write ``data`` to ``path`` through a unique temp file: flush, fsync, close, then rename — never a byte after."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    try:
        with tmp.open("wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    return hashlib.sha256(data).hexdigest()


def _program_directories(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    return [path for path in sorted(root.iterdir()) if path.is_dir() and not path.name.startswith(".")]


def _legacy_paths(root: Path) -> list[Path]:
    """Every pre-cutover operational JSON file: program.json, accounts/*/entry.json, runs/*/run.json."""
    found: list[Path] = []
    for directory in _program_directories(root):
        program_json = directory / "program.json"
        if program_json.is_file():
            found.append(program_json)
        accounts = directory / "accounts"
        if accounts.is_dir():
            found.extend(sorted(accounts.glob("*/entry.json")))
        runs = directory / "runs"
        if runs.is_dir():
            found.extend(sorted(runs.glob("*/run.json")))
    return found


def _archive_legacy(root: Path) -> int:
    """Strictly post-commit: rename every remaining legacy operational file; never touches generation.json."""
    archived = 0
    for source in _legacy_paths(root):
        try:
            os.replace(source, Path(str(source) + ARCHIVE_SUFFIX))
            archived += 1
        except FileNotFoundError:
            continue
    return archived


def _archives_present(root: Path) -> bool:
    return any(True for _ in root.rglob("*" + ARCHIVE_SUFFIX))


# --------------------------------------------------------------------------- locks & draining


def _hold_lock(stack: ExitStack, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    handle = path.open("a+")
    stack.callback(handle.close)
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
    except BaseException:
        handle.close()
        raise


def _lock_held(path: Path) -> bool:
    """Whether another process (or another open description) holds ``run-*.lock``; unreadable counts as held."""
    try:
        handle = path.open("a+")
    except FileNotFoundError:
        return False
    except OSError:
        return True
    try:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        except OSError:
            return True
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        return False
    finally:
        handle.close()


def drain_legacy_owners(root: Path, *, drain_s: float = 180.0, poll_s: float = 0.05,
                        clock=time.monotonic, sleep=time.sleep) -> dict:
    """Wait up to ``drain_s`` for every ``*/.locks/run-*.lock`` owner to exit; a lock still held aborts with no writes."""
    root = Path(root)
    drain_s = max(0.0, float(drain_s))
    poll_s = max(0.001, float(poll_s))
    started = clock()
    deadline = started + drain_s
    while True:
        busy = [str(path) for path in sorted(root.glob("*/.locks/run-*.lock"))
                if path.is_file() and _lock_held(path)]
        if not busy:
            return {"drained": True, "busy": [], "waited": clock() - started}
        if clock() >= deadline:
            raise BoomError(f"legacy boom run lock(s) still held after {drain_s:g}s: " + ", ".join(busy))
        sleep(min(poll_s, max(0.0, deadline - clock())))


# --------------------------------------------------------------------------- parsing one program


def _run_plan(path: Path, raw: Mapping[str, Any], program_uuid: str, scratch: Path) -> dict:
    """One legacy run.json parsed into the journal's fields (identity, stage mapping, pending generation)."""
    run_id = str(raw.get("runId") or path.parent.name).strip()
    if not run_id:
        raise BoomError(f"run.json at {path} names no run id")
    hint = _text(raw.get("hint"))
    mode = raw.get("mode") if raw.get("mode") in _MODES else ("tools" if hint else "summary")
    key = _text(raw.get("key"))
    if not key:
        key = _cache().account_key(program_uuid, hint, tools=mode == "tools")
    started = _number(raw.get("startedAt"))
    if started is None:
        raise BoomError(f"run.json at {path} has no numeric startedAt")
    finished = _number(raw.get("finishedAt"))
    configuration = raw.get("configuration") if isinstance(raw.get("configuration"), dict) else {}
    local = bool(raw.get("localPublished"))
    no_generation = bool(raw.get("noGeneration"))
    state = raw.get("state") if raw.get("state") in _RUN_STATES else ("ready" if local else "launching")
    generation = None
    if not local and state != "ready":
        scratch_value = _text(raw.get("scratch"))
        folder = Path(scratch_value) if scratch_value else scratch / run_id
        generation_path = folder / "generation.json"
        if generation_path.is_file():
            _payload, data = _read_document(generation_path, "generation.json")
            generation = {"path": str(generation_path), "sha256": hashlib.sha256(data).hexdigest()}
    detail: dict[str, Any] = {}
    for name in ("target", "title", "row", "tools", "thread", "base", "markers", "plan", "ceiling",
                 "delta", "priorCycles", "warning", "asker", "promptAuthor", "standalone"):
        if raw.get(name) is not None:
            detail[name] = raw[name]
    if raw.get("keepUnder") is not None:
        detail["keep_under"] = raw["keepUnder"]
    if raw.get("readRetries") is not None:
        detail["read_retries"] = raw["readRetries"]
    if hint is not None:
        detail["hint"] = hint
    detail["scratch_dir"] = _text(raw.get("scratch")) or str(scratch / run_id)
    if local or no_generation:
        publication_state = "published" if local else "not_needed"
        writer_state = "completed" if local else "skipped"
    elif generation is not None:
        publication_state = "pending"
        writer_state = "completed"
        state = "publishing"
    else:
        publication_state = "pending"
        writer_state = "failed" if state == "failed" else "none"
    return {
        "run_id": run_id, "account_key": key, "hint": hint, "mode": mode,
        "kind": raw.get("kind") if raw.get("kind") in _KINDS else "full",
        "route": raw.get("route") if raw.get("route") in _ROUTES else None,
        "state": state, "configuration": {
            "model": str(configuration.get("model") or "unknown"),
            "effort": str(configuration.get("effort") or "unknown"),
            "policy": str(configuration.get("policy") or "unknown"),
        },
        "no_chinese": bool(raw.get("noChinese")), "refresh": bool(raw.get("refresh")),
        "started_at": started, "finished_at": finished,
        "local_published": local, "no_generation": no_generation, "generation": generation,
        "owner_pid": _int(raw.get("ownerPid")), "owner_start": _text(raw.get("ownerStart")),
        "owner_boot_id": _text(raw.get("ownerBootId")), "error": _text(raw.get("error")),
        "next_automatic_at": _number(raw.get("nextAutomaticAt")),
        "quota_refused": bool(raw.get("quotaRefused")), "detail": detail,
        "caller_session": _text(raw.get("callerSession")), "caller_runtime": _text(raw.get("callerRuntime")),
        "answer_agent": _text(raw.get("answerAgent")), "research_agent": _text(raw.get("researchAgent")),
        "investigator": raw.get("investigator") if isinstance(raw.get("investigator"), dict) else None,
        "publication_state": publication_state, "published_at": finished if local else None,
        "writer_state": writer_state, "synthetic": False,
    }


def _synthetic_run(head: Mapping[str, Any], program_uuid: str, now: float) -> dict:
    """A terminal published run for an account whose run.json no longer exists (never a missing FK)."""
    configuration = head["configuration"] if isinstance(head.get("configuration"), dict) else {}
    started = head["published_started_at"] if head["published_started_at"] is not None else (
        head["published_at"] if head["published_at"] is not None else now)
    return {
        "run_id": head["published_run_id"], "account_key": head["account_key"], "hint": head["hint"],
        "mode": head["mode"], "kind": "full", "route": None, "state": "ready",
        "configuration": {"model": str(configuration.get("model") or "unknown"),
                          "effort": str(configuration.get("effort") or "unknown"),
                          "policy": str(configuration.get("policy") or "unknown")},
        "no_chinese": False, "refresh": False, "started_at": float(started),
        "finished_at": head["published_at"], "local_published": True, "no_generation": False,
        "generation": None, "owner_pid": None, "owner_start": None, "owner_boot_id": None,
        "error": None, "next_automatic_at": None, "quota_refused": False,
        "detail": {"orphan": "the account named a published run with no run.json"},
        "caller_session": None, "caller_runtime": None, "answer_agent": None, "research_agent": None,
        "investigator": None, "publication_state": "published", "published_at": head["published_at"],
        "writer_state": "completed", "synthetic": True,
    }


def _entry_plan(path: Path, raw: Mapping[str, Any], runs_by_key: Mapping[str, list],
                runs_by_id: Mapping[str, dict], directory: Path, program_uuid: str, program: str,
                cache, now: float) -> dict:
    """One legacy entry.json parsed into its account row plus the durable body/cut/question payloads."""
    account_key = path.parent.name
    if not account_key.strip():
        raise BoomError(f"entry.json at {path} has no account key directory")
    hint = _text(raw.get("hint"))
    mode = raw.get("mode") if raw.get("mode") in _MODES else ("tools" if hint else "summary")
    is_standing = 1 if (mode != "tools" and hint is None) else 0
    account = raw.get("account") if isinstance(raw.get("account"), dict) else {}
    configuration = raw.get("configuration") if isinstance(raw.get("configuration"), dict) else {}
    build = raw.get("build") if isinstance(raw.get("build"), dict) else {}
    coverage = raw.get("coverage") if isinstance(raw.get("coverage"), dict) else {}
    text = account.get("text") if isinstance(account.get("text"), str) else None
    usable = bool(account.get("status", "ready") == "ready" and text and text.strip())
    published_at = _number(account.get("at"))
    published_run_id = None
    if usable:
        for value in (account.get("runId"), build.get("runId")):
            if isinstance(value, str) and value.strip():
                published_run_id = value.strip()
                break
        if not published_run_id:
            candidates = [run for run in runs_by_key.get(account_key, []) if run["local_published"]]
            if candidates:
                published_run_id = max(candidates, key=lambda item: (item["started_at"], item["run_id"]))["run_id"]
        if not published_run_id:
            raise BoomError(f"entry.json at {path} holds an answer but names no published run id")
    published_started_at = None
    if published_run_id:
        match = runs_by_id.get(published_run_id)
        if match is not None:
            published_started_at = match["started_at"]
        else:
            published_started_at = published_at if published_at is not None else now
    record = None
    record_id = None
    if usable and not is_standing:
        record_id = cache.record_id(account_key, raw)
        record = cache.question_record(
            record=record_id, program=program_uuid, key=account_key, question=hint, answer=text,
            asked_at=published_started_at, answered_at=published_at,
            asker=raw.get("asker") if isinstance(raw.get("asker"), dict) else None,
            partial=bool(raw.get("isPartial")))
    blobs: list[dict] = []
    body_path = body_sha = None
    if usable:
        body_path = directory / "blobs" / f"{published_run_id}.md"
        data = _body_bytes(text)
        body_sha = hashlib.sha256(data).hexdigest()
        blobs.append({"path": str(body_path), "data": data, "sha256": body_sha, "kind": "body"})
    cut_path = cut_sha = None
    cut = raw.get("cut")
    if cut is not None and published_run_id:
        cut_path = directory / "blobs" / f"{published_run_id}.cut.json"
        data = _json_bytes(cut)
        cut_sha = hashlib.sha256(data).hexdigest()
        blobs.append({"path": str(cut_path), "data": data, "sha256": cut_sha, "kind": "cut"})
    coverage_status = coverage.get("status") if coverage.get("status") in ("complete", "partial", "unknown") else "unknown"
    detail: dict[str, Any] = {}
    for source, target in (("watermark", "watermark"), ("purposeSources", "purpose_sources"),
                           ("reportVersions", "report_versions"), ("promptAuthor", "prompt_author"),
                           ("standalone", "standalone"), ("compactText", "compact_text")):
        if raw.get(source) is not None:
            detail[target] = raw[source]
    if hint is not None:
        detail["hint"] = hint
    if isinstance(raw.get("asker"), dict):
        detail["asker"] = raw["asker"]
    if raw.get("build") is not None:
        detail["build_meta"] = raw["build"]
    if record is not None:
        detail["thread_record"] = record
    values = {
        "program_uuid": program_uuid, "program": program, "account_key": account_key,
        "is_standing": is_standing, "hint": hint, "record_id": record_id if usable else None,
        "published_run_id": published_run_id if usable else None,
        "published_started_at": published_started_at if usable else None,
        "published_at": published_at if usable else None,
        "last_full_at": _number(raw.get("lastFullAt")) or (published_at if usable else None),
        "delta_count": int(_number(raw.get("deltaCount")) or 0),
        "published_model": _text(account.get("model")) if usable else None,
        "published_effort": _text(account.get("effort")) if usable else None,
        "published_policy": _text(configuration.get("policy")) if usable else None,
        "published_seconds": _number(account.get("seconds")) if usable else None,
        "purpose_fingerprint": _text(raw.get("purposeFingerprint")),
        "coverage_status": coverage_status, "is_partial": 1 if raw.get("isPartial") else 0,
        "coverage_detail_json": _json_text(coverage) if coverage else None,
        "cut_path": str(cut_path) if cut_path is not None else None,
        "cut_sha256": cut_sha,
        "body_path": str(body_path) if body_path is not None else None,
        "body_sha256": body_sha,
        "last_attempt_run_id": published_run_id if usable else None,
        "last_attempt_started_at": published_started_at if usable else None,
        "last_attempt_state": "ready" if usable else None,
        "last_attempt_at": published_at if usable else None,
        "last_attempt_failed_stage": None, "last_attempt_error_code": None, "last_attempt_error": None,
        "retry_eligible_at": None,
        "last_used_at": _number(raw.get("lastUseAt")) or (published_at if usable else None),
        "detail_json": _json_text(detail),
        "version": 1,
    }
    question = None
    if record is not None:
        question_path = directory / "questions" / f"{record['runId']}.json"
        data = _json_bytes(record)
        question = {"path": str(question_path), "data": data,
                    "sha256": hashlib.sha256(data).hexdigest(), "record_id": record["runId"]}
    return {"account_key": account_key, "hint": hint, "mode": mode, "is_standing": is_standing,
            "usable": usable, "published_run_id": published_run_id,
            "published_started_at": published_started_at, "published_at": published_at,
            "record_id": record_id, "configuration": configuration, "values": values,
            "blobs": blobs, "question": question}


def _program_plan(directory: Path, root: Path, scratch: Path, now: float, cache) -> dict:
    program_uuid = directory.name.lower()
    if not PROGRAM_UUID.fullmatch(program_uuid):
        raise BoomError(f"{directory} is not a program UUID directory")
    meta_path = directory / "program.json"
    meta, _raw = _read_document(meta_path, "program.json") if meta_path.is_file() else ({}, b"")
    program = str(meta.get("handle") or program_uuid).strip() or program_uuid
    aliases: list[str] = []
    for value in meta.get("aliases") or []:
        if isinstance(value, str) and value.strip():
            aliases.append(value.strip())
    last_used = _number(meta.get("lastUseAt"))
    if last_used is None:
        last_used = _number(meta.get("lastUse"))

    runs: list[dict] = []
    runs_dir = directory / "runs"
    if runs_dir.is_dir():
        for path in sorted(runs_dir.glob("*/run.json")):
            raw, _raw = _read_document(path, "run.json")
            runs.append(_run_plan(path, raw, program_uuid, scratch))
    runs.sort(key=lambda item: (item["started_at"], item["run_id"]))
    runs_by_id = {run["run_id"]: run for run in runs}
    runs_by_key: dict[str, list] = {}
    for run in runs:
        runs_by_key.setdefault(run["account_key"], []).append(run)

    entries: list[dict] = []
    accounts_dir = directory / "accounts"
    if accounts_dir.is_dir():
        for path in sorted(accounts_dir.glob("*/entry.json")):
            raw, _raw = _read_document(path, "entry.json")
            entries.append(_entry_plan(path, raw, runs_by_key, runs_by_id, directory,
                                       program_uuid, program, cache, now))
    entries_by_key = {entry["account_key"]: entry for entry in entries}

    # An account that names a published run whose run.json is gone gets a synthetic terminal run row,
    # so its published_run_id FK always resolves; the account itself is the authoritative published fact.
    for entry in entries:
        rid = entry["published_run_id"]
        if entry["usable"] and rid and rid not in runs_by_id:
            synthetic = _synthetic_run(entry, program_uuid, now)
            runs.append(synthetic)
            runs_by_id[rid] = synthetic
            runs_by_key.setdefault(entry["account_key"], []).append(synthetic)

    for run in runs:
        entry = entries_by_key.get(run["account_key"])
        if entry is not None and entry["usable"] and entry["published_run_id"] == run["run_id"]:
            run["publication_state"] = "published"
            run["state"] = "ready" if run["state"] not in TERMINAL_STATES else run["state"]
            run["published_at"] = run["finished_at"] if run["finished_at"] is not None else entry["published_at"]
            run["writer_state"] = "completed"

    run_values = [_run_values(run, program_uuid, program, entries_by_key) for run in runs]

    account_values = [entry["values"] for entry in entries]
    by_key = {values["account_key"]: values for values in account_values}
    for run in runs:
        if run["state"] in TERMINAL_STATES:
            continue
        current = by_key.get(run["account_key"])
        if current is None:
            current = {
                "program_uuid": program_uuid, "program": program, "account_key": run["account_key"],
                "is_standing": _standing_of(run, entries_by_key), "hint": run["hint"], "record_id": None,
                "published_run_id": None, "published_started_at": None, "published_at": None,
                "last_full_at": None, "delta_count": 0, "published_model": None, "published_effort": None,
                "published_policy": None, "published_seconds": None, "purpose_fingerprint": None,
                "coverage_status": "unknown", "is_partial": 0, "coverage_detail_json": None,
                "cut_path": None, "cut_sha256": None, "body_path": None, "body_sha256": None,
                "last_attempt_run_id": run["run_id"], "last_attempt_started_at": run["started_at"],
                "last_attempt_state": "running", "last_attempt_at": run["started_at"],
                "last_attempt_failed_stage": None, "last_attempt_error_code": None,
                "last_attempt_error": None, "retry_eligible_at": None,
                "last_used_at": run["started_at"],
                "detail_json": _json_text({"hint": run["hint"]} if run["hint"] is not None else {}),
                "version": 1,
            }
            account_values.append(current)
            by_key[run["account_key"]] = current
        elif _accepts_attempt(current, run):
            current.update(last_attempt_run_id=run["run_id"], last_attempt_started_at=run["started_at"],
                           last_attempt_state="running", last_attempt_at=run["started_at"])

    blobs: list[dict] = []
    questions: list[dict] = []
    for entry in entries:
        blobs.extend(entry["blobs"])
        question = entry["question"]
        if question is not None and not Path(question["path"]).is_file():
            questions.append(question)

    return {"program": {"program_uuid": program_uuid, "program": program, "aliases": aliases,
                        "last_used_at": last_used},
            "runs": run_values, "accounts": account_values, "blobs": blobs, "questions": questions}


def _standing_of(run: Mapping[str, Any], entries_by_key: Mapping[str, dict]) -> int:
    entry = entries_by_key.get(run["account_key"])
    if entry is not None:
        return entry["is_standing"]
    return 1 if (run["mode"] != "tools" and run["hint"] is None) else 0


def _accepts_attempt(account: Mapping[str, Any], run: Mapping[str, Any]) -> bool:
    stamp = (run["started_at"], run["run_id"])
    last_at, last_id = account.get("last_attempt_started_at"), account.get("last_attempt_run_id")
    if last_at is not None and last_id is not None and stamp < (float(last_at), str(last_id)):
        return False
    pub_at, pub_id = account.get("published_started_at"), account.get("published_run_id")
    if pub_at is not None and pub_id is not None and not stamp > (float(pub_at), str(pub_id)):
        return False
    return True


def _run_values(run: Mapping[str, Any], program_uuid: str, program: str,
                entries_by_key: Mapping[str, dict]) -> dict:
    configuration = run["configuration"]
    entry = entries_by_key.get(run["account_key"])
    is_standing = _standing_of(run, entries_by_key)
    record_id = None if is_standing else (entry["record_id"] if entry is not None else None)
    coverage_status = entry["values"]["coverage_status"] if entry is not None else "unknown"
    is_partial = entry["values"]["is_partial"] if entry is not None else 0
    coverage_detail = entry["values"]["coverage_detail_json"] if entry is not None else None
    generation = run["generation"] or {}
    return {
        "run_id": run["run_id"], "program_uuid": program_uuid, "program": program,
        "account_key": run["account_key"], "is_standing": is_standing, "record_id": record_id,
        "request_sha256": request_sha256(
            program_uuid=program_uuid, account_key=run["account_key"], mode=run["mode"],
            hint=run["hint"], config_model=configuration["model"], config_effort=configuration["effort"],
            config_policy=configuration["policy"], no_chinese=run["no_chinese"],
            answer_agent=run["answer_agent"], research_agent=run["research_agent"]),
        "mode": run["mode"], "kind": run["kind"], "route": run["route"], "state": run["state"],
        "no_generation": 1 if run["no_generation"] else 0, "publish_retries": 0,
        "config_model": configuration["model"], "config_effort": configuration["effort"],
        "config_policy": configuration["policy"], "no_chinese": 1 if run["no_chinese"] else 0,
        "refresh": 1 if run["refresh"] else 0, "full_owed": 0,
        "owner_pid": run["owner_pid"], "owner_start": run["owner_start"], "owner_boot_id": run["owner_boot_id"],
        "gatherer_state": "completed" if run["investigator"] is not None else "none",
        "writer_kind": ("tool_answerer" if run["mode"] == "tools" else "sealed_opencode")
        if run["writer_state"] == "completed" else "none",
        "writer_state": run["writer_state"],
        "generation_path": generation.get("path"), "generation_sha256": generation.get("sha256"),
        "publication_state": run["publication_state"], "published_at": run["published_at"],
        "error_detail": run["error"],
        "quota_refused": 1 if run["quota_refused"] else 0,
        "retry_eligible_at": run["next_automatic_at"] if run["state"] == "failed" else None,
        "caller_session": run["caller_session"], "caller_runtime": run["caller_runtime"],
        "coverage_status": coverage_status, "is_partial": is_partial,
        "coverage_detail_json": coverage_detail,
        "detail_json": _json_text(run["detail"]),
        "started_at": run["started_at"],
        "updated_at": run["finished_at"] if run["finished_at"] is not None else run["started_at"],
        "finished_at": run["finished_at"], "version": 1,
    }


# --------------------------------------------------------------------------- the plan


def plan_migration(store: Store, *, root: Path | None = None, scratch: Path | None = None,
                   now: float | None = None) -> dict:
    """Read every legacy program in place and return the exact rows/blobs to commit; zero writes of any kind."""
    cache = _cache()
    root = Path(root) if root is not None else Path(cache.ROOT)
    scratch = Path(scratch) if scratch is not None else Path(cache.SCRATCH)
    ts = _now(now)
    programs: list[dict] = []
    runs: list[dict] = []
    accounts: list[dict] = []
    blobs: list[dict] = []
    questions: list[dict] = []
    for directory in _program_directories(root):
        item = _program_plan(directory, root, scratch, ts, cache)
        programs.append(item["program"])
        runs.extend(item["runs"])
        accounts.extend(item["accounts"])
        blobs.extend(item["blobs"])
        questions.extend(item["questions"])
    legacy_files = [str(path) for path in _legacy_paths(root)]
    counts = {
        "programs": len(programs),
        "aliases": _alias_count(programs),
        "runs": len(runs),
        "accounts": len(accounts),
        "bodies": sum(1 for blob in blobs if blob["kind"] == "body"),
        "cuts": sum(1 for blob in blobs if blob["kind"] == "cut"),
        "questions": len(questions),
        "legacy_files": len(legacy_files),
        "pending_generations": sum(1 for run in runs if run.get("generation_path")),
    }
    return {"now": ts, "root": str(root), "scratch": str(scratch),
            "already_migrated": Boom.is_migrated(store),
            "programs": programs, "runs": runs, "accounts": accounts,
            "blobs": blobs, "questions": questions, "legacy_files": legacy_files, "counts": counts}


def _alias_count(programs: Sequence[Mapping[str, Any]]) -> int:
    """How many alias rows ``Boom.register_program`` will leave: uuid, handle, explicit aliases, free 8-hex prefix."""
    claimed: dict[str, str] = {}
    for program in programs:
        uuid = program["program_uuid"]
        for value in (uuid, program["program"], *program["aliases"]):
            norm = str(value).strip().lower()
            if norm:
                claimed.setdefault(norm, uuid)
        prefix = uuid[:8]
        if len(uuid) >= 8 and claimed.get(prefix, uuid) == uuid:
            claimed[prefix] = uuid
    return len(claimed)


def plan_summary(plan: Mapping[str, Any]) -> dict:
    """The dry run's compact, JSON-safe view of a plan (never the answer bodies themselves)."""
    return {"already_migrated": plan["already_migrated"], "counts": plan["counts"],
            "programs": [program["program_uuid"] for program in plan["programs"]],
            "runs": [run["run_id"] for run in plan["runs"]],
            "accounts": [account["account_key"] for account in plan["accounts"]],
            "legacy_files": list(plan["legacy_files"])}


def _insert(tx, table: str, values: Mapping[str, Any]) -> None:
    columns = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    tx.execute(f"INSERT INTO {table}({columns}) VALUES ({marks})", tuple(values.values()))


def _schema_present(store: Store) -> bool:
    try:
        rows = store.read("SELECT name FROM sqlite_master WHERE type='table' AND name='prog_boom_meta'")
    except _SQLITE_MISSING:
        return False
    return bool(rows)


def _db_counts(store: Store) -> dict:
    counts = {}
    for name in ("prog_boom_programs", "prog_boom_aliases", "prog_boom_accounts", "prog_boom_runs",
                 "prog_boom_operations", "prog_boom_reclaim"):
        try:
            counts[name] = len(store.read(f"SELECT * FROM {name}"))
        except _SQLITE_MISSING:
            counts[name] = 0
    return counts


# @beacon[
#   id=prog-boom-migrate@apply_migration,
#   slice_labels=opc-boom,opc-engine,
#   kind=ast,
#   comment=The one crash-safe Boom cutover: drain the legacy run owners, hold the sweep and program locks, read every legacy JSON in place, write and fsync every run-keyed body, cut and permanent question blob BEFORE SQLite, commit all programs/aliases/accounts/runs plus migrated_v2_at in ONE prog transaction, and only then rename the legacy JSONs to *.pre-w4c-migrated; a rerun after either crash finishes archival with zero duplicate rows and the dry run writes nothing at all.,
# ]
def apply_migration(store: Store, *, root: Path | None = None, scratch: Path | None = None,
                    drain_s: float = 180.0, dry_run: bool = False,
                    now: float | None = None) -> dict:
    """Execute (or plan) the whole cutover: durable content first, one transaction, archival strictly after it."""
    cache = _cache()
    root = Path(root) if root is not None else Path(cache.ROOT)
    scratch = Path(scratch) if scratch is not None else Path(cache.SCRATCH)
    ts = _now(now)
    if dry_run:
        return {"ok": True, "dry_run": True, **plan_migration(store, root=root, scratch=scratch, now=ts)}
    if Boom.is_migrated(store):
        return {"ok": True, "already_migrated": True, "archived": _archive_legacy(root),
                "counts": _db_counts(store)}
    drain_legacy_owners(root, drain_s=float(drain_s))
    with ExitStack() as stack:
        _hold_lock(stack, root / ".sweep.lock")
        for directory in _program_directories(root):
            _hold_lock(stack, directory / ".locks" / "program.lock")
        plan = plan_migration(store, root=root, scratch=scratch, now=ts)
        if not plan["programs"] and not plan["legacy_files"] and _archives_present(root):
            raise BoomError(
                f"{root} has no live legacy JSON but holds {ARCHIVE_SUFFIX} archives: the store looks unmigrated, "
                "and stamping it empty would erase the archived truth; restore the engine store instead")
        for blob in plan["blobs"]:
            _atomic_fsync_write(Path(blob["path"]), blob["data"])
        for question in plan["questions"]:
            _atomic_fsync_write(Path(question["path"]), question["data"])
        if not _schema_present(store):
            Boom.ensure(store)
        boom = Boom(store)
        with store.write("prog") as tx:
            try:
                for program in plan["programs"]:
                    boom.register_program(program["program_uuid"], program["program"],
                                          aliases=program["aliases"], now=ts, tx=tx, _allow_unmigrated=True)
                    if program["last_used_at"] is not None:
                        tx.execute(
                            "UPDATE prog_boom_programs SET last_used_at=?, updated_at=? WHERE program_uuid=?",
                            (float(program["last_used_at"]), ts, program["program_uuid"]))
                for run in plan["runs"]:
                    _insert(tx, "prog_boom_runs", run)
                for account in plan["accounts"]:
                    _insert(tx, "prog_boom_accounts", account)
                boom.mark_migrated(at=ts, tx=tx)
            except sqlite3.IntegrityError as error:
                raise BoomError(f"legacy Boom state violates the prog_boom_* contract: {error}") from error
        archived = _archive_legacy(root)
    return {"ok": True, "already_migrated": False, "archived": archived,
            "counts": plan["counts"], "migrated_v2_at": ts}


def verify_parity(store: Store, *, plan: Mapping[str, Any] | None = None,
                  root: Path | None = None) -> dict:
    """Post-cutover parity: the gate, the row counts and every stored body/cut path + SHA-256."""
    cache = _cache()
    root = Path(root) if root is not None else Path(cache.ROOT)
    mismatches: list[str] = []
    if not Boom.is_migrated(store):
        mismatches.append("prog_boom_meta['migrated_v2_at'] is not set")
    counts = _db_counts(store)
    if plan is not None:
        expected = plan.get("counts") or {}
        for name, key in (("prog_boom_programs", "programs"), ("prog_boom_runs", "runs"),
                          ("prog_boom_accounts", "accounts")):
            if counts.get(name, 0) < int(expected.get(key) or 0):
                mismatches.append(f"{name}: {counts.get(name, 0)} rows < planned {expected.get(key)}")
    for row in store.read("SELECT program_uuid, account_key, body_path, body_sha256, cut_path, cut_sha256 "
                          "FROM prog_boom_accounts"):
        for path_column, sha_column in (("body_path", "body_sha256"), ("cut_path", "cut_sha256")):
            value = row[path_column]
            if not value:
                continue
            path = Path(value)
            if not path.is_file():
                mismatches.append(f"{row['program_uuid']}/{row['account_key']}: missing {path_column} {value}")
                continue
            expected_sha = row[sha_column]
            if expected_sha and hashlib.sha256(path.read_bytes()).hexdigest() != expected_sha:
                mismatches.append(f"{row['program_uuid']}/{row['account_key']}: {path_column} SHA-256 changed")
    return {"ok": not mismatches, "mismatches": mismatches, "counts": counts}
