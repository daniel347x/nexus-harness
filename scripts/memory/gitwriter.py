"""Durable request queue, pure appliers, and delivery state machine for nexus-data/memory/ and HTML artifacts.

Contract: P4 rev 2.8 §11c Leg S10.2 ([ap:4DPUFC]) and P3 E3.1 confirm_offer ([ap:N8WKWS]).

Lock ordering is strictly:
    run.lock -> writer.lock -> requests.lock
Never reversed. ``requests.lock`` serializes only local JSON read-check-replace (< 1 ms) and
never spans Git I/O, confirm_offer, or a Send. ``<run_dir>/run.lock`` serializes atomic
read-modify-replace on ``run.json`` / ``cards.json`` and is never nested around ``writer.lock``
or ``requests.lock``.
"""
from __future__ import annotations

import contextlib
from copy import deepcopy
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import subprocess
import tempfile
import time
from typing import Any, Callable
import uuid
import yaml

from oc_export_git import Busy, GitError, Repo, proc_alive, proc_start_time

REPO_ROOT = Path(__file__).resolve().parents[2]
REQUESTS_DIR = "requests"
ACTIVE_SUBDIR = "active"
DONE_SUBDIR = "done"
REQUESTS_LOCK = "requests.lock"
MIGRATION_MARKER = "s10_receipts_migrated.json"
DELIVER_UNIT_PREFIX = "oc-desk-deliver-"

DONE_RETENTION_S = 24 * 3600
FAILED_RETENTION_S = 7 * 24 * 3600

VALID_KINDS = ("rule", "fate", "receipts", "report", "mode", "claim", "horizon", "seed", "artifact")
PURE_GIT_KINDS = frozenset(("fate", "mode", "report", "claim", "horizon", "seed", "artifact"))
STATES = ("pending", "committed", "delivering", "delivered", "uncertain", "done", "failed")
TERMINAL_STATES = frozenset(("done", "failed"))
IN_FLIGHT_STATES = frozenset(("pending", "committed", "delivering", "delivered"))
DELIVERED_NATIVE_STATES = frozenset(("delivered", "queued", "pending", "accepted", "consumed", "completed"))


class Queued(RuntimeError):
    """A caller's own wait expired while its durable request remains active in requests/active/."""

    def __init__(self, request_id: str, identity: str, state: str = "pending"):
        self.request_id = request_id
        self.identity = identity
        self.state = state
        super().__init__(f"queued · {identity}")


class RequestFailed(RuntimeError):
    """A request terminated in failed (invalid target, parse error, or withdrawn E3.1 offer)."""

    def __init__(self, request_id: str, error: str, kind: str, *, withdrawn: bool = False):
        self.request_id = request_id
        self.error = error
        self.kind = kind
        self.withdrawn = withdrawn
        super().__init__(error)


def _iso_now(ts: float | None = None) -> str:
    dt = datetime.now(timezone.utc) if ts is None else datetime.fromtimestamp(float(ts), timezone.utc)
    return dt.isoformat(timespec="seconds").replace("+00:00", "Z")


def _paths(repo: Repo, paths) -> list[str]:
    """Keep memory writes and legacy recovery inside memory/, except the root README."""
    result = sorted(paths)
    root = repo.path.resolve()
    for rel in result:
        path = PurePosixPath(rel)
        if (path.is_absolute() or ".." in path.parts
                or not (rel == "README.md" or (path.parts and path.parts[0] == "memory" and len(path.parts) > 1))
                or not (repo.path / rel).resolve().is_relative_to(root)):
            raise ValueError(f"memory path required: {rel}")
    return result


def _with_request_trailer(message: str, request_id: str) -> str:
    text = (message or "").rstrip("\n")
    needle = f"Request: {request_id}"
    if any(line.strip() == needle for line in text.splitlines()):
        return text + "\n"
    sep = "\n" if "\n\n" in text else "\n\n"
    return f"{text}{sep}{needle}\n"


def _commit(repo: Repo, message: str, *, request_id: str | None = None) -> str | None:
    if not repo.staged():
        return None
    body = _with_request_trailer(message, request_id) if request_id else message
    repo.git("-c", "user.name=nexus-data memory", "-c", "user.email=nexus-data@localhost",
             "commit", "-q", "--no-verify", "--no-status", "-F", "-", input_text=body)
    return repo.head()


# ------------------------------------------------------------------ atomic files & locks


def requests_root(state_dir: Path) -> Path:
    return Path(state_dir) / REQUESTS_DIR


def active_dir(state_dir: Path) -> Path:
    return requests_root(state_dir) / ACTIVE_SUBDIR


def done_dir(state_dir: Path) -> Path:
    return requests_root(state_dir) / DONE_SUBDIR


def _write_json_atomic(path: Path, data: Any, *, fsync: bool = False) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix="." + path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
            stream.flush()
            if fsync:
                os.fsync(stream.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


@contextlib.contextmanager
def requests_lock(state_dir: Path):
    """Exclusive ext4 flock serializing local JSON operations on requests/ (< 1 ms, never spanning Git/Send)."""
    root = requests_root(state_dir)
    (root / ACTIVE_SUBDIR).mkdir(parents=True, exist_ok=True)
    (root / DONE_SUBDIR).mkdir(parents=True, exist_ok=True)
    lock_path = root / REQUESTS_LOCK
    with lock_path.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield root


@contextlib.contextmanager
def run_file_lock(rdir: Path):
    """Exclusive flock on <run_dir>/run.lock for atomic run.json/cards.json projection.

    Never nested around writer.lock or requests.lock.
    """
    rdir = Path(rdir)
    rdir.mkdir(parents=True, exist_ok=True)
    with (rdir / "run.lock").open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield rdir


def update_run_json(rdir: Path, mutator: Callable[[dict], Any]) -> tuple[dict, Any]:
    """Read <run_dir>/run.json under <run_dir>/run.lock, mutate in place, atomically replace."""
    with run_file_lock(rdir):
        path = Path(rdir) / "run.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        out = mutator(data)
        _write_json_atomic(path, data)
        return data, out


def _req_filename(seq: int, req_id: str) -> str:
    return f"{int(seq):012d}-{req_id}.json"


def _parse_seq(name: str) -> int:
    head, sep, _ = name.partition("-")
    if sep and head.isdigit():
        return int(head)
    return 0


def _read_json_quiet(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _list_dir_unlocked(folder: Path) -> list[tuple[Path, dict]]:
    if not folder.is_dir():
        return []
    rows: list[tuple[Path, dict]] = []
    for entry in folder.iterdir():
        if entry.name.startswith(".") or entry.suffix != ".json":
            continue
        data = _read_json_quiet(entry)
        if data is not None:
            rows.append((entry, data))
    rows.sort(key=lambda pair: (int(pair[1].get("seq") or 0), str(pair[1].get("id") or pair[0].name)))
    return rows


def _next_seq_unlocked(state_dir: Path) -> int:
    highest = 0
    for folder in (active_dir(state_dir), done_dir(state_dir)):
        if not folder.is_dir():
            continue
        for entry in folder.iterdir():
            if entry.name.startswith(".") or entry.suffix != ".json":
                continue
            highest = max(highest, _parse_seq(entry.name))
    return highest + 1


def _find_by_id_unlocked(folder: Path, req_id: str) -> tuple[Path, dict] | None:
    if not folder.is_dir():
        return None
    suffix = f"-{req_id}.json"
    for entry in folder.iterdir():
        if entry.name.startswith(".") or not entry.name.endswith(suffix):
            continue
        data = _read_json_quiet(entry)
        if data is not None and data.get("id") == req_id:
            return entry, data
    return None


def _move_to_done_unlocked(state_dir: Path, active_path: Path, rec: dict, *, fsync: bool = False) -> Path:
    if rec.get("finished_at") is None:
        rec["finished_at"] = int(time.time() * 1000)
    _write_json_atomic(active_path, rec, fsync=fsync)
    target = done_dir(state_dir) / active_path.name
    os.replace(active_path, target)
    return target


def _sweep_terminal_active_unlocked(state_dir: Path) -> None:
    """Finish any move-to-done interrupted between in-place update and os.replace."""
    for path, rec in _list_dir_unlocked(active_dir(state_dir)):
        if rec.get("state") in TERMINAL_STATES:
            _move_to_done_unlocked(state_dir, path, rec)


def _request_identity(rec: dict) -> str:
    payload = rec.get("payload") or {}
    return str(
        payload.get("ruling_id")
        or payload.get("ident")
        or payload.get("claim_id")
        or rec.get("key")
        or rec.get("id")
    )


def _standing_key(req_id: str) -> list:
    return [f"desk:uncertain-delivery:{req_id}", 1, "uncertain_delivery"]


# ------------------------------------------------------------------ legacy intent recovery (deleted in S10.5)


# @beacon[
#   id=memory-gitwriter@recover,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Landing-only recovery for any pre-S10 git-intent.json left before S10.2: under the caller's writer.lock commits surviving intent paths with the memory author and removes the intent file (deleted in S10.5).,
# ]
def recover(repo: Repo, state_dir: Path) -> str | None:
    """Recover an interrupted pre-S10 write. The caller must already hold repo's writer.lock."""
    intent = Path(state_dir) / "git-intent.json"
    if not intent.exists():
        return None
    record = json.loads(intent.read_text(encoding="utf-8"))
    paths = _paths(repo, record["paths"])
    paths = [rel for rel in paths if (repo.path / rel).exists()]
    try:
        if repo.staged():
            repo.reset_index()
        repo.add(paths)
        sha = _commit(repo, f"memory · recovered · {len(paths)} files\n\n"
                      "Reason: recovered an interrupted memory write\n"
                      "Level: -\nWritten-By: memory recovery\n")
    except BaseException:
        repo.reset_index()
        raise
    intent.unlink()
    return sha


# ------------------------------------------------------------------ read / status / dedupe queries


def _read_request_unlocked(state_dir: Path, request_id: str) -> dict | None:
    _sweep_terminal_active_unlocked(state_dir)
    found = _find_by_id_unlocked(active_dir(state_dir), request_id)
    if found is None:
        found = _find_by_id_unlocked(done_dir(state_dir), request_id)
    return deepcopy(found[1]) if found is not None else None


def read_request(state_dir: Path, request_id: str) -> dict | None:
    with requests_lock(state_dir):
        return _read_request_unlocked(state_dir, request_id)


def has_pending_requests(state_dir: Path) -> bool:
    folder = active_dir(state_dir)
    if not folder.is_dir():
        return False
    for entry in folder.iterdir():
        if entry.name.startswith(".") or entry.suffix != ".json":
            continue
        data = _read_json_quiet(entry)
        if data is not None and data.get("state") == "pending":
            return True
    return False


def active_requests_for_run(state_dir: Path, run_id: str) -> list[dict]:
    with requests_lock(state_dir):
        _sweep_terminal_active_unlocked(state_dir)
        out = []
        for _, rec in _list_dir_unlocked(active_dir(state_dir)):
            if (rec.get("payload") or {}).get("run") == run_id:
                out.append(deepcopy(rec))
        return out


def list_requests(state_dir: Path, *, now: float | None = None) -> dict:
    """Active (pending/committed/delivering/delivered/uncertain) and recent failed requests for desk status."""
    now_s = time.time() if now is None else float(now)

    def summarize(rec: dict) -> dict:
        created_ms = rec.get("created_at")
        age_s = round(max(0.0, now_s - (created_ms / 1000.0)), 1) if isinstance(created_ms, (int, float)) else None
        payload = rec.get("payload") or {}
        delivery = rec.get("delivery") or {}
        row = {
            "id": rec.get("id"),
            "seq": rec.get("seq"),
            "kind": rec.get("kind"),
            "key": rec.get("key"),
            "state": rec.get("state"),
            "age_s": age_s,
            "created_at": created_ms,
            "run": payload.get("run"),
            "ruling": payload.get("ruling_id"),
            "error": rec.get("error"),
        }
        if delivery.get("dispatched"):
            row["dispatched"] = deepcopy(delivery["dispatched"])
        if rec.get("state") == "uncertain":
            row["resolve"] = f"oc.sh desk resolve-delivery {rec.get('id')} --confirmed | --resend-to <sid>"
        return row

    with requests_lock(state_dir):
        _sweep_terminal_active_unlocked(state_dir)
        active = [summarize(rec) for _, rec in _list_dir_unlocked(active_dir(state_dir))]
        failed = [
            summarize(rec) for _, rec in _list_dir_unlocked(done_dir(state_dir))
            if rec.get("state") == "failed"
        ]
    return {"active": active, "failed": failed}


def prune_done_requests(state_dir: Path, *, now: float | None = None) -> dict:
    """Prune terminal requests in requests/done/ (24h done, 7d failed)."""
    now_s = time.time() if now is None else float(now)
    removed_done = 0
    removed_failed = 0
    with requests_lock(state_dir):
        _sweep_terminal_active_unlocked(state_dir)
        for path, rec in _list_dir_unlocked(done_dir(state_dir)):
            state = rec.get("state")
            stamp_ms = rec.get("finished_at") or rec.get("created_at")
            if isinstance(stamp_ms, (int, float)):
                age_s = now_s - (stamp_ms / 1000.0)
            else:
                try:
                    age_s = now_s - path.stat().st_mtime
                except OSError:
                    continue
            limit = FAILED_RETENTION_S if state == "failed" else DONE_RETENTION_S
            if age_s > limit:
                with contextlib.suppress(OSError):
                    path.unlink()
                    if state == "failed":
                        removed_failed += 1
                    else:
                        removed_done += 1
    return {"pruned_done": removed_done, "pruned_failed": removed_failed}


def _read_run_readonly(state_dir: Path, run_id: str) -> dict | None:
    if not run_id:
        return None
    path = Path(state_dir) / "desk/runs" / run_id / "run.json"
    return _read_json_quiet(path)


def _find_projected_rule(state_dir: Path, run_id: str, item_ref: str) -> dict | None:
    run = _read_run_readonly(state_dir, run_id)
    if not run:
        return None
    item = next((i for i in (run.get("items") or []) if i.get("ref") == item_ref), None)
    if not item or not item.get("ruling"):
        return None
    sent = item.get("sent")
    # Unsent failures remain retryable; confirmed/logged/queued/none/uncertain stay deduplicated.
    if sent in (None, "failed"):
        return None
    return {
        "id": item.get("request_id"),
        "seq": None,
        "kind": "rule",
        "key": f"rule:{run_id}:{item_ref}",
        "state": "uncertain" if sent == "uncertain" else "done",
        "commit": item.get("commit"),
        "already_projected": True,
        "item": deepcopy(item),
        "payload": {
            "run": run_id,
            "item_ref": item_ref,
            "ruling_id": item.get("ruling"),
            "path": item.get("path"),
            "outcome": item.get("outcome"),
        },
        "delivery": {"receipt": {"state": sent, "at": item.get("sent_at"), "output": item.get("receipt") or ""},
                     "dispatched": deepcopy(item.get("dispatched"))},
    }


def _find_projected_receipts(state_dir: Path, payload: dict, key: str) -> dict | None:
    run_id = payload.get("run")
    run = _read_run_readonly(state_dir, run_id)
    if not run:
        return None
    rid = payload.get("ruling_id")
    path_val = payload.get("path")
    item_ref = payload.get("item_ref")
    item = next(
        (i for i in (run.get("items") or [])
         if (rid and i.get("ruling") == rid)
         or (path_val and i.get("path") == path_val)
         or (item_ref and i.get("ref") == item_ref)),
        None,
    )
    if not item:
        return None
    if (item.get("receipt_synced") is True
            and item.get("sent") == payload.get("sent")
            and (item.get("receipt") or "") == (payload.get("receipt") or "")):
        return {
            "id": None,
            "seq": None,
            "kind": "receipts",
            "key": key,
            "state": "done",
            "commit": "noop",
            "already_projected": True,
            "payload": deepcopy(payload),
        }
    return None


def find_existing_rule(state_dir: Path, run_id: str, item_ref: str) -> dict | None:
    """Pre-projection discovery before allocating a DR id: checks requests/active/ then run.json."""
    key = f"rule:{run_id}:{item_ref}"
    with requests_lock(state_dir):
        _sweep_terminal_active_unlocked(state_dir)
        for _, rec in _list_dir_unlocked(active_dir(state_dir)):
            if rec.get("key") == key and rec.get("state") != "failed":
                return deepcopy(rec)
        return _find_projected_rule(state_dir, run_id, item_ref)


# ------------------------------------------------------------------ run.json & cards.json projections


def _match_run_item(run: dict, *, item_ref: str | None = None, ruling_id: str | None = None,
                    path: str | None = None) -> dict | None:
    for item in run.get("items") or []:
        if item_ref and item.get("ref") == item_ref:
            return item
        if ruling_id and item.get("ruling") == ruling_id:
            return item
        if path and item.get("path") == path:
            return item
    return None


def _refresh_run_receipts_synced(run: dict) -> None:
    items = run.get("items") or []
    has_unruled = any(i.get("accepted") and not (i.get("ruling") or i.get("path")) for i in items)
    targets = [i for i in items if i.get("path") or (i.get("accepted") and i.get("ruling"))]
    if not has_unruled and targets and all(i.get("receipt_synced") is True for i in targets):
        run["receipts_synced"] = True


def project_rule_requested(state_dir: Path, rec: dict) -> None:
    """Project both request_id and ruling_id (state: requested) into run.json under <run_dir>/run.lock."""
    payload = rec.get("payload") or {}
    run_id = payload.get("run")
    if not run_id:
        return
    rdir = Path(state_dir) / "desk/runs" / run_id
    if not (rdir / "run.json").exists():
        return

    def mutate(run: dict) -> None:
        item = _match_run_item(run, item_ref=payload.get("item_ref"), ruling_id=payload.get("ruling_id"))
        if item is None:
            return
        # Never regress an already completed/uncertain projection.
        if item.get("ruling") == payload.get("ruling_id") and item.get("sent") not in (None, "failed"):
            return
        item["request_id"] = rec.get("id")
        item["ruling"] = payload.get("ruling_id")
        item["outcome"] = payload.get("outcome")
        item["path"] = payload.get("path")
        item["state"] = "requested"

    update_run_json(rdir, mutate)


def project_to_dan_rule(state_dir: Path, rec: dict) -> None:
    """Append card id to cards.json if absent and project to-dan item into run.json under <run_dir>/run.lock."""
    payload = rec.get("payload") or {}
    run_id = payload.get("run")
    if not run_id:
        return
    rdir = Path(state_dir) / "desk/runs" / run_id
    if not (rdir / "run.json").exists():
        return
    with run_file_lock(rdir):
        rid = payload.get("ruling_id")
        if payload.get("outcome") == "to-dan" and rid:
            cards_path = rdir / "cards.json"
            try:
                loaded_cards = json.loads(cards_path.read_text(encoding="utf-8"))
                cards = loaded_cards if isinstance(loaded_cards, list) else []
            except (OSError, ValueError):
                cards = []
            if rid not in cards:
                cards.append(rid)
                _write_json_atomic(cards_path, cards)
        run_path = rdir / "run.json"
        run = json.loads(run_path.read_text(encoding="utf-8"))
        item = _match_run_item(run, item_ref=payload.get("item_ref"), ruling_id=rid, path=payload.get("path"))
        if item is not None:
            item.update(
                request_id=rec.get("id"),
                outcome=payload.get("outcome"),
                ruling=rid,
                path=payload.get("path"),
                commit=rec.get("commit"),
                sent="none",
                sent_at=payload.get("sent_at"),
                receipt="",
                receipt_synced=True,
                state="done",
            )
            _refresh_run_receipts_synced(run)
            _write_json_atomic(run_path, run)


def project_receipts_committed(state_dir: Path, rec: dict) -> None:
    """Mark item receipt_synced=True in run.json under <run_dir>/run.lock."""
    payload = rec.get("payload") or {}
    run_id = payload.get("run")
    if not run_id:
        return
    rdir = Path(state_dir) / "desk/runs" / run_id
    if not (rdir / "run.json").exists():
        return

    def mutate(run: dict) -> None:
        item = _match_run_item(
            run,
            item_ref=payload.get("item_ref"),
            ruling_id=payload.get("ruling_id"),
            path=payload.get("path"),
        )
        if item is not None:
            item["receipt_synced"] = True
            _refresh_run_receipts_synced(run)

    update_run_json(rdir, mutate)


def project_rule_delivery(state_dir: Path, rec: dict, *, sent: str, sent_at: str | None,
                          receipt: str, item_state: str, dispatched: dict | None = None) -> None:
    """Project delivery receipt into run.json under <run_dir>/run.lock."""
    payload = rec.get("payload") or {}
    run_id = payload.get("run")
    if not run_id:
        return
    rdir = Path(state_dir) / "desk/runs" / run_id
    if not (rdir / "run.json").exists():
        return

    def mutate(run: dict) -> None:
        item = _match_run_item(
            run,
            item_ref=payload.get("item_ref"),
            ruling_id=payload.get("ruling_id"),
            path=payload.get("path"),
        )
        if item is None:
            return
        item.update(
            request_id=rec.get("id"),
            outcome=payload.get("outcome"),
            ruling=payload.get("ruling_id"),
            path=payload.get("path"),
            commit=rec.get("commit"),
            sent=sent,
            sent_at=sent_at,
            receipt=receipt,
            state=item_state,
        )
        if dispatched is not None:
            item["dispatched"] = deepcopy(dispatched)

    update_run_json(rdir, mutate)


# ------------------------------------------------------------------ the 9 pure appliers


def _apply_rule(repo: Repo, payload: dict) -> tuple[dict[str, bytes], str, dict | None]:
    from memory import desk_records, l45_files
    rel = payload["path"]
    rid = payload["ruling_id"]
    outcome = payload["outcome"]
    state = payload.get("state", "active")
    files = {rel: payload["content"].encode("utf-8")}
    if outcome in desk_records.CARDS:
        oc = l45_files.update_open_cards_bytes(repo, ruling_id=rid, is_open_card=(state == "active"))
        if oc is not None:
            files[l45_files.OPEN_CARDS_PATH] = oc
    return files, payload["message"], {"ruling": rid, "path": rel, "outcome": outcome}


def _apply_fate(repo: Repo, payload: dict) -> tuple[dict[str, bytes], str, dict | None]:
    from memory import desk_records, formats, l45_files
    rel = payload["path"]
    rid = payload["ruling_id"]
    text = repo.show(rel)
    if text is None:
        raise ValueError("ruling not found: " + str(rid))
    ruling = formats.parse_ruling_file(text)
    ruling["state"] = payload["state"]
    ruling["fate"][payload["fate_key"]] = payload["fate_value"]
    ruling["fate"]["note"] = payload.get("note")
    updated = formats.render_ruling(ruling)
    files: dict[str, bytes] = {rel: updated.encode("utf-8")} if updated != text else {}
    if ruling.get("outcome") in desk_records.CARDS:
        oc = l45_files.update_open_cards_bytes(
            repo, ruling_id=ruling["id"], is_open_card=(ruling.get("state") == "active"),
        )
        if oc is not None:
            files[l45_files.OPEN_CARDS_PATH] = oc
    return files, payload["message"], {"ruling": ruling["id"], "state": ruling["state"], "fate": ruling["fate"]}


def _apply_receipts(repo: Repo, payload: dict) -> tuple[dict[str, bytes], str, dict | None]:
    from memory import formats
    rel = payload["path"]
    text = repo.show(rel)
    if text is None:
        raise ValueError("ruling not found: " + str(rel))
    ruling = formats.parse_ruling_file(text)
    ruling["sent"].update(state=payload["sent"], at=payload.get("sent_at"), receipt=payload.get("receipt"))
    updated = formats.render_ruling(ruling)
    files: dict[str, bytes] = {rel: updated.encode("utf-8")} if updated != text else {}
    return files, payload["message"], {"path": rel, "sent": payload["sent"]}


def _apply_report(repo: Repo, payload: dict) -> tuple[dict[str, bytes], str, dict | None]:
    from memory import formats
    rel = payload["path"]
    rid = payload.get("ruling_id") or rel
    text = repo.show(rel)
    if text is None:
        raise ValueError("ruling not found: " + str(rid))
    current = formats.parse_ruling_file(text)
    current["report"] = deepcopy(payload["report"])
    updated = formats.render_ruling(current)
    files: dict[str, bytes] = {rel: updated.encode("utf-8")} if updated != text else {}
    return files, payload["message"], {"ruling": current.get("id"), "report": current["report"]}


def _apply_mode(repo: Repo, payload: dict) -> tuple[dict[str, bytes], str, dict | None]:
    from memory import desk_records, formats
    raw = repo.show("memory/desk-modes.yaml")
    modes = formats.read_modes(raw) if raw is not None else deepcopy(desk_records.DEFAULT_MODES)
    program = payload["program"]
    selected = desk_records.mode_for(modes, program)
    if payload.get("bar") is not None:
        selected["bar"] = list(payload["bar"])
    if payload.get("grill") is not None:
        selected["grill"] = payload["grill"]
    selected.update(set_by=payload["set_by"], at=payload["at"])
    modes.setdefault("programs", {})[program] = selected
    rendered = formats.write_modes(modes)
    files: dict[str, bytes] = (
        {"memory/desk-modes.yaml": rendered.encode("utf-8")} if raw != rendered else {}
    )
    return files, payload["message"], selected


def _apply_claim(repo: Repo, payload: dict) -> tuple[dict[str, bytes], str, dict | None]:
    from memory import claims as claims_mod, formats
    action = payload["action"]
    if action == "add":
        topics = claims_mod.read_topics(repo)
        existing = {item["id"]: item for item in claims_mod._all_claims(topics)}
        accepted, refused, superseded = [], [], []
        changed: set[str] = set()
        for entry in payload["claims"]:
            item_num = entry["item"]
            claim = deepcopy(entry["claim"])
            slug = claim["topic"]
            try:
                if slug not in topics and not (entry.get("topic_title") and entry.get("topic_header")):
                    raise ValueError("quotation draft for a new topic needs topic_title and topic_header")
                for ident in claim.get("supersedes") or []:
                    if not isinstance(ident, str) or ident not in existing or existing[ident]["state"] != "active":
                        raise ValueError(f"quotation draft supersedes a missing or non-active claim: {ident}")
            except ValueError as error:
                reason = str(error)
                if "quotation" not in reason.lower():
                    reason = "quotation draft refused: " + reason
                refused.append({"item": item_num, "heading": claim.get("heading"), "reason": reason})
                continue
            if slug not in topics:
                header = "\n".join(line if line.startswith(">") else "> " + line
                                   for line in str(entry["topic_header"]).splitlines())
                topics[slug] = {"title": entry["topic_title"], "header": header, "claims": []}
            accepted.append(claim)
            topics[slug]["claims"].append(claim)
            changed.add(slug)
            for ident in claim.get("supersedes") or []:
                old = existing[ident]
                old["state"] = "superseded"
                old["superseded_by"] = claim
                changed.add(old["topic"])
                superseded.append(ident)
        if accepted:
            prefix = f"CLM-{payload['day']}-"
            occupied = []
            for item in claims_mod._all_claims(topics):
                cid = item.get("id")
                if isinstance(cid, str) and cid.startswith(prefix):
                    tail = cid[len(prefix):]
                    if tail.isdigit():
                        occupied.append(int(tail))
            counter = max(occupied, default=0)
            for claim in accepted:
                counter += 1
                claim["id"] = prefix + f"{counter:03d}"
            for item in claims_mod._all_claims(topics):
                if isinstance(item.get("superseded_by"), dict):
                    item["superseded_by"] = item["superseded_by"]["id"]
        files = {
            f"memory/claims/{slug}.md": formats.render_topic_file(topics[slug]).encode("utf-8")
            for slug in sorted(changed)
        } if accepted else {}
        run = payload.get("run")
        subject = f"memory · L4 · {run or 'terminal'} · {len(accepted)} claims ({len(superseded)} supersede)"
        message = claims_mod._message(subject, payload.get("reason", "oc.sh mem claim add"), payload["by"])
        return files, message, {"accepted": accepted, "refused": refused, "superseded": superseded}

    if action in ("revoke", "confirm"):
        ident = payload["claim_id"]
        topic_slug = payload.get("topic")
        rel = f"memory/claims/{topic_slug}.md" if topic_slug else None
        topic_data = None
        if rel:
            raw = repo.show(rel)
            if raw is not None:
                parsed = formats.parse_topic_file(raw)
                if any(c.get("id") == ident for c in parsed["claims"]):
                    topic_data = parsed
        if topic_data is None:
            topics = claims_mod.read_topics(repo)
            for slug, parsed in topics.items():
                if any(c.get("id") == ident for c in parsed["claims"]):
                    topic_slug, rel, topic_data = slug, f"memory/claims/{slug}.md", parsed
                    break
        if topic_data is None or rel is None:
            raise ValueError(f"claim not found: {ident}")
        claim = next(c for c in topic_data["claims"] if c.get("id") == ident)
        if action == "revoke":
            claim["state"] = "revoked"
            claim["revoked"] = {
                "at": payload["at"],
                "reason": payload["reason"],
                "by_turn": payload.get("by_turn"),
            }
        else:
            claim["confirmed_at"] = payload["confirmed_at"]
        rendered = formats.render_topic_file(topic_data).encode("utf-8")
        return {rel: rendered}, payload["message"], {"claim": claim}

    raise ValueError(f"unknown claim action: {action!r}")


def _apply_horizon(repo: Repo, payload: dict) -> tuple[dict[str, bytes], str, dict | None]:
    from memory import claims as claims_mod, formats
    all_claims = claims_mod._all_claims(claims_mod.read_topics(repo))
    now_dt = claims_mod._instant(payload["now_iso"])
    text = formats.render_horizon(all_claims, now_dt)
    active = sum(item["state"] == "active" for item in all_claims)
    raw = text.encode("utf-8")
    message = claims_mod._message(
        f"memory · horizon · {active} active claims",
        payload.get("reason", "oc.sh mem claims horizon"),
        payload["by"],
    )
    return {"memory/horizon.md": raw}, message, {"active": active, "bytes": len(raw)}


def _apply_seed(repo: Repo, payload: dict) -> tuple[dict[str, bytes], str, dict | None]:
    from memory import formats, l45_files, units
    from oc_export_layout import REPO_README_WRITERS_LINE

    part = payload.get("part", "readme")
    if part == "desk_modes":
        if repo.show("memory/desk-modes.yaml") is not None:
            return {}, payload["message"], {"seeded": False}
        modes = formats.write_modes(payload.get("modes") or {"default": {"bar": [1, 2], "grill": "auto"}, "programs": {}})
        return {"memory/desk-modes.yaml": modes.encode("utf-8")}, payload["message"], {"seeded": True}

    if part == "open_cards":
        current = repo.show(l45_files.OPEN_CARDS_PATH)
        if current is not None:
            return {}, payload["message"], {"ids": l45_files.parse_open_cards(current)}
        oc_bytes = l45_files.bootstrap_open_cards_bytes(repo)
        if oc_bytes is None:
            return {}, payload["message"], {"ids": []}
        return {l45_files.OPEN_CARDS_PATH: oc_bytes}, payload["message"], {
            "ids": l45_files.parse_open_cards(oc_bytes.decode("utf-8")),
        }

    if part == "readme":
        files: dict[str, bytes] = {"memory/README.md": (payload.get("memory_readme") or units.MEMORY_README).encode("utf-8")}
        old_line = payload.get("old_readme_line") or units.OLD_README_LINE
        new_line = payload.get("new_readme_line") or REPO_README_WRITERS_LINE
        current = repo.show("README.md")
        lines = current.splitlines(keepends=True) if current is not None else []
        if any(line.rstrip("\r\n") == old_line for line in lines):
            updated = "".join(new_line + line[len(old_line):]
                              if line.rstrip("\r\n") == old_line else line for line in lines)
            files["README.md"] = updated.encode("utf-8")
            readme_status = "updated the agreed line"
        elif any(line.rstrip("\r\n") == new_line for line in lines):
            readme_status = "the agreed line is already current"
        else:
            readme_status = "skipped the root README: HEAD has neither the old nor the new line"
        oc = l45_files.bootstrap_open_cards_bytes(repo)
        if oc is not None:
            files[l45_files.OPEN_CARDS_PATH] = oc
        return files, payload["message"], {"root_readme": readme_status}

    raise ValueError(f"unknown seed part: {part!r}")


def _apply_artifact(repo: Repo, payload: dict, *, request_id: str) -> tuple[str | None, dict | None]:
    import oc_export
    rel_folder = payload["folder"]
    folder = (repo.path / rel_folder).resolve()
    root = repo.path.resolve()
    if not folder.is_relative_to(root) or not folder.is_dir():
        raise ValueError(f"artifact folder not found: {rel_folder}")
    sidecar = folder / "lead.json"
    lead_action = payload.get("lead_action", "keep")
    if lead_action == "remove":
        sidecar.unlink(missing_ok=True)
    elif lead_action == "write":
        want_sha = payload.get("lead_sha256")
        want_md = payload.get("lead_markdown")
        try:
            old_lead = json.loads(sidecar.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            old_lead = None
        if (not isinstance(old_lead, dict)
                or old_lead.get("sha256") != want_sha
                or old_lead.get("markdown") != want_md):
            lead_rel = (PurePosixPath(rel_folder) / "lead.json").as_posix()
            repo.write(lead_rel, payload["lead_bytes"].encode("utf-8"))
    exporter = oc_export.Exporter(repo, None, oc_export.Settings(repository=repo.path))
    sha = exporter.commit_artifact(
        folder,
        title=payload["title"],
        reason=payload["reason"],
        request_id=request_id,
        carry_journal_through=False,
    )
    return sha, {"folder": rel_folder, "ident": payload.get("ident")}


_MEMORY_APPLIERS = {
    "rule": _apply_rule,
    "fate": _apply_fate,
    "receipts": _apply_receipts,
    "report": _apply_report,
    "mode": _apply_mode,
    "claim": _apply_claim,
    "horizon": _apply_horizon,
    "seed": _apply_seed,
}


def _confirm_offer(engine_store, offer: dict) -> str:
    from engine.seats import batch as seats_batch
    if engine_store is not None:
        return seats_batch.confirm_offer(engine_store, offer)
    from engine.store import Store
    with Store.open() as opened:
        return seats_batch.confirm_offer(opened, offer)


# ------------------------------------------------------------------ drain


# @beacon[
#   id=memory-gitwriter@drain,
#   slice_labels=opc-memory,opc-export,
#   kind=ast,
#   comment=Under the caller's writer.lock: recovers any leftover pre-S10 git-intent.json, prunes expired done/ requests, then drains pending requests in seq order (up to max_requests, yielding immediately to live waiting marks when yield_to_waiters is True). Enforces E3.1 batch.confirm_offer before committing offered rule requests (withdrawn -> failed in done/, StoreError/OperationalError stays pending), checks base..HEAD ancestry via Request trailer so replays never overwrite newer effects, runs one pure applier per kind, and writes each state transition under requests.lock before the next request applies.,
# ]
def drain(repo: Repo, state_dir: Path, *, max_requests: int = 20, yield_to_waiters: bool = False,
          stop_after_id: str | None = None, engine_store=None, now: float | None = None) -> list[dict]:
    """Drain pending durable requests in seq order while the caller holds repo's writer.lock."""
    state_dir = Path(state_dir)
    recover(repo, state_dir)
    prune_done_requests(state_dir, now=now)

    with requests_lock(state_dir):
        _sweep_terminal_active_unlocked(state_dir)
        pending_ids = [
            rec["id"] for _, rec in _list_dir_unlocked(active_dir(state_dir))
            if rec.get("state") == "pending"
        ]

    outcomes: list[dict] = []
    blocked_keys: set[str] = set()
    processed = 0

    for req_id in pending_ids:
        if processed >= max_requests:
            break
        if yield_to_waiters and repo.has_live_waiters():
            break

        with requests_lock(state_dir):
            found = _find_by_id_unlocked(active_dir(state_dir), req_id)
            if found is None or found[1].get("state") != "pending":
                continue
            rec = deepcopy(found[1])

        req_key = rec.get("key") or ""
        if req_key in blocked_keys:
            continue

        kind = rec.get("kind")
        payload = rec.get("payload") or {}

        # P3 E3.1 + S10.2 shared contract: confirm_offer before committing an offered rule request.
        if kind == "rule" and rec.get("offer") is not None:
            from engine.store import StoreError
            try:
                verdict = _confirm_offer(engine_store, rec["offer"])
            except (StoreError, sqlite3.OperationalError):
                blocked_keys.add(req_key)
                outcomes.append({"id": req_id, "kind": kind, "state": "pending", "progressed": False, "transient": True})
                continue
            if verdict == "withdrawn":
                with requests_lock(state_dir):
                    cur = _find_by_id_unlocked(active_dir(state_dir), req_id)
                    if cur is not None:
                        cur_path, cur_rec = cur
                        cur_rec["state"] = "failed"
                        cur_rec["error"] = "withdrawn"
                        _move_to_done_unlocked(state_dir, cur_path, cur_rec, fsync=True)
                outcomes.append({"id": req_id, "kind": kind, "state": "failed", "error": "withdrawn", "progressed": True})
                processed += 1
                if stop_after_id and req_id == stop_after_id:
                    break
                continue

        # Ancestry idempotency: Request: <id> in base..HEAD proves this request already committed.
        try:
            existing_sha = repo.find_request_commit(rec.get("base"), req_id)
        except (GitError, OSError, Busy):
            blocked_keys.add(req_key)
            outcomes.append({"id": req_id, "kind": kind, "state": "pending", "progressed": False, "transient": True})
            break

        apply_result = rec.get("result")
        if existing_sha is not None:
            commit_val = existing_sha
        else:
            if kind not in VALID_KINDS:
                with requests_lock(state_dir):
                    cur = _find_by_id_unlocked(active_dir(state_dir), req_id)
                    if cur is not None:
                        cur_path, cur_rec = cur
                        cur_rec["state"] = "failed"
                        cur_rec["error"] = f"unknown request kind: {kind!r}"
                        _move_to_done_unlocked(state_dir, cur_path, cur_rec, fsync=True)
                outcomes.append({"id": req_id, "kind": kind, "state": "failed", "progressed": True})
                processed += 1
                if stop_after_id and req_id == stop_after_id:
                    break
                continue
            try:
                if repo.staged():
                    repo.reset_index()
                if kind == "artifact":
                    sha, apply_result = _apply_artifact(repo, payload, request_id=req_id)
                else:
                    applier = _MEMORY_APPLIERS[kind]
                    files, message, apply_result = applier(repo, payload)
                    paths = _paths(repo, files)
                    for rel in paths:
                        repo.write(rel, files[rel])
                    if paths:
                        repo.add(paths)
                    sha = _commit(repo, message, request_id=req_id)
                commit_val = sha if sha else "noop"
            except (ValueError, KeyError, yaml.YAMLError) as error:
                with contextlib.suppress(Exception):
                    repo.reset_index()
                with requests_lock(state_dir):
                    cur = _find_by_id_unlocked(active_dir(state_dir), req_id)
                    if cur is not None:
                        cur_path, cur_rec = cur
                        cur_rec["state"] = "failed"
                        cur_rec["error"] = str(error)
                        _move_to_done_unlocked(state_dir, cur_path, cur_rec, fsync=True)
                outcomes.append({"id": req_id, "kind": kind, "state": "failed", "error": str(error), "progressed": True})
                processed += 1
                if stop_after_id and req_id == stop_after_id:
                    break
                continue
            except (GitError, OSError, Busy) as err:
                with contextlib.suppress(Exception):
                    repo.reset_index()
                blocked_keys.add(req_key)
                outcomes.append({
                    "id": req_id, "kind": kind, "state": "pending",
                    "progressed": False, "transient": True, "error": str(err), "exc": err,
                })
                break
            except BaseException:
                with contextlib.suppress(Exception):
                    repo.reset_index()
                raise

        # Update this request's state under requests.lock BEFORE applying the next request.
        next_state = "done" if kind in PURE_GIT_KINDS else "committed"
        with requests_lock(state_dir):
            cur = _find_by_id_unlocked(active_dir(state_dir), req_id)
            if cur is not None:
                cur_path, cur_rec = cur
                cur_rec["state"] = next_state
                cur_rec["commit"] = commit_val
                if apply_result is not None:
                    cur_rec["result"] = apply_result
                if next_state == "done":
                    _move_to_done_unlocked(state_dir, cur_path, cur_rec, fsync=True)
                else:
                    _write_json_atomic(cur_path, cur_rec, fsync=True)
        outcomes.append({"id": req_id, "kind": kind, "state": next_state, "commit": commit_val, "progressed": True})
        processed += 1
        if stop_after_id and req_id == stop_after_id:
            break

    return outcomes


# ------------------------------------------------------------------ post-commit & delivery state machine


def complete_non_delivering_committed(state_dir: Path, request_id: str) -> dict | None:
    """Project a non-delivering committed request (receipts or to-dan rule) into run.json/cards.json -> done."""
    rec = read_request(state_dir, request_id)
    if rec is None or rec.get("state") != "committed":
        return rec
    kind = rec.get("kind")
    if kind == "receipts":
        project_receipts_committed(state_dir, rec)
    elif kind == "rule" and rec.get("delivery") is None:
        project_to_dan_rule(state_dir, rec)
    else:
        return rec
    with requests_lock(state_dir):
        found = _find_by_id_unlocked(active_dir(state_dir), request_id)
        if found is None:
            return _read_request_unlocked(state_dir, request_id)
        path, cur = found
        if cur.get("state") == "committed":
            cur["state"] = "done"
            _move_to_done_unlocked(state_dir, path, cur, fsync=True)
        return deepcopy(cur)


# @beacon[
#   id=memory-gitwriter@claim_delivery,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Acquires exclusive delivery ownership for a committed or dead-claim delivering rule request under requests.lock: committed -> delivering (claimed), live claim -> busy (caller never sends), dead claim -> replaces claim preserving dispatched (recover), later states return their state without sending.,
# ]
def claim_delivery(state_dir: Path, request_id: str, *, unit: str | None = None,
                   pid: int | None = None, start_time: str | None = None,
                   now: float | None = None) -> tuple[str, dict | None]:
    """Atomically claim delivery ownership under requests.lock."""
    my_pid = os.getpid() if pid is None else int(pid)
    my_start = (proc_start_time(my_pid) or "0") if start_time is None else str(start_time)
    claim_obj = {
        "pid": my_pid,
        "start_time": my_start,
        "unit": unit,
        "claimed_at": time.time() if now is None else float(now),
    }
    with requests_lock(state_dir):
        _sweep_terminal_active_unlocked(state_dir)
        found = _find_by_id_unlocked(active_dir(state_dir), request_id)
        if found is None:
            done_found = _find_by_id_unlocked(done_dir(state_dir), request_id)
            if done_found is not None:
                return str(done_found[1].get("state")), deepcopy(done_found[1])
            return "missing", None
        path, rec = found
        state = str(rec.get("state"))
        if state in ("delivered", "uncertain", "done", "failed", "pending"):
            return state, deepcopy(rec)
        delivery = rec.get("delivery")
        if delivery is None:
            return state, deepcopy(rec)
        if state == "committed":
            rec["state"] = "delivering"
            delivery["claim"] = claim_obj
            _write_json_atomic(path, rec, fsync=True)
            return "claimed", deepcopy(rec)
        if state == "delivering":
            old = delivery.get("claim")
            if (isinstance(old, dict)
                    and proc_alive(int(old.get("pid") or 0), str(old.get("start_time") or ""))):
                return "busy", deepcopy(rec)
            delivery["claim"] = claim_obj
            _write_json_atomic(path, rec, fsync=True)
            return "recover", deepcopy(rec)
        return state, deepcopy(rec)


def record_dispatched(state_dir: Path, request_id: str, info: dict) -> dict | None:
    """Persist and fsync delivery.dispatched under requests.lock right before the first possible native write."""
    dispatched = {
        "conversation": info["conversation"],
        "backend": info["backend"],
        "message_id": info["message_id"],
        "message_sha256": info.get("message_sha256"),
    }
    with requests_lock(state_dir):
        found = _find_by_id_unlocked(active_dir(state_dir), request_id)
        if found is None:
            return None
        path, rec = found
        delivery = rec.get("delivery")
        if not isinstance(delivery, dict):
            return deepcopy(rec)
        delivery["dispatched"] = dispatched
        _write_json_atomic(path, rec, fsync=True)
        return deepcopy(rec)


def mark_delivered(state_dir: Path, request_id: str, *, state: str, at: str, output: str,
                   clear_dispatched: bool = False) -> dict | None:
    """Transition delivering/uncertain -> delivered with receipt under requests.lock."""
    with requests_lock(state_dir):
        found = _find_by_id_unlocked(active_dir(state_dir), request_id)
        if found is None:
            return None
        path, rec = found
        delivery = rec.get("delivery")
        if not isinstance(delivery, dict):
            return deepcopy(rec)
        if clear_dispatched:
            delivery["dispatched"] = None
        delivery["claim"] = None
        delivery["receipt"] = {"state": state, "at": at, "output": output}
        rec["state"] = "delivered"
        _write_json_atomic(path, rec, fsync=True)
        return deepcopy(rec)


def mark_uncertain(state_dir: Path, request_id: str, *, at: str, output: str) -> dict | None:
    """Transition delivering -> uncertain under requests.lock, keeping the file in requests/active/."""
    with requests_lock(state_dir):
        found = _find_by_id_unlocked(active_dir(state_dir), request_id)
        if found is None:
            return None
        path, rec = found
        delivery = rec.get("delivery")
        if not isinstance(delivery, dict):
            return deepcopy(rec)
        delivery["claim"] = None
        delivery["receipt"] = {"state": "uncertain", "at": at, "output": output}
        rec["state"] = "uncertain"
        _write_json_atomic(path, rec, fsync=True)
        return deepcopy(rec)


def _default_standing_call(verb: str, payload: list) -> bool:
    from published_source import stable_entry
    try:
        done = subprocess.run(
            ["/bin/bash", str(stable_entry("scripts/oc.sh", origin=__file__)), "standing", "item", verb, "--json", "-"],
            input=json.dumps(payload, ensure_ascii=False),
            capture_output=True, text=True, timeout=60,
        )
        return done.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _submit_receipts_for_rule(nexus_path: Path, state_dir: Path, rec: dict, *,
                              sent_state: str, sent_at: str | None, output: str) -> dict:
    payload = rec.get("payload") or {}
    run_id = payload.get("run") or ""
    rid = payload.get("ruling_id") or ""
    session = payload.get("session") or "starting"
    msg = (
        f"memory · L5 · {run_id} · sync receipts\n\n"
        f"Reason: oc.sh desk rule receipt ({rid})\n"
        f"Level: 5\nWritten-By: desk {session}\n"
    )
    mw = MemoryWriter(nexus_path, state_dir)
    return mw.submit(
        "receipts",
        f"receipts:{run_id}:{rid}:{sent_state}",
        {
            "run": run_id,
            "ruling_id": rid,
            "item_ref": payload.get("item_ref"),
            "path": payload["path"],
            "sent": sent_state,
            "sent_at": sent_at,
            "receipt": output,
            "message": msg,
        },
        dedupe=True,
    )


def ensure_uncertain_side_effects(nexus_path: Path, state_dir: Path, rec: dict, *,
                                  standing_fn: Callable[[str, list], bool] | None = None) -> dict:
    """Idempotently project sent=uncertain into run.json, submit receipts request, and raise standing item once."""
    req_id = rec["id"]
    payload = rec.get("payload") or {}
    delivery = rec.get("delivery") or {}
    receipt = delivery.get("receipt") or {}
    sent_at = receipt.get("at") or _iso_now()
    output = receipt.get("output") or "uncertain delivery"
    dispatched = delivery.get("dispatched")

    project_rule_delivery(
        state_dir, rec,
        sent="uncertain", sent_at=sent_at, receipt=output,
        item_state="uncertain", dispatched=dispatched,
    )
    if payload.get("path"):
        _submit_receipts_for_rule(nexus_path, state_dir, rec, sent_state="uncertain", sent_at=sent_at, output=output)

    if not delivery.get("uncertain_raised"):
        item = {
            "key": _standing_key(req_id),
            "reason": "uncertain_delivery",
            "raised_at": time.time(),
            "detail": {
                "request_id": req_id,
                "run": payload.get("run"),
                "ruling": payload.get("ruling_id"),
                "conversation": (dispatched or {}).get("conversation"),
                "backend": (dispatched or {}).get("backend"),
                "message_id": (dispatched or {}).get("message_id"),
                "message_sha256": (dispatched or {}).get("message_sha256"),
                "detail": output,
                "resolve": f"oc.sh desk resolve-delivery {req_id} --confirmed | --resend-to <sid>",
            },
        }
        caller = standing_fn or _default_standing_call
        if caller("raise", [item]):
            with requests_lock(state_dir):
                found = _find_by_id_unlocked(active_dir(state_dir), req_id)
                if found is not None:
                    path, cur = found
                    if isinstance(cur.get("delivery"), dict):
                        cur["delivery"]["uncertain_raised"] = True
                        _write_json_atomic(path, cur, fsync=True)
                        rec = deepcopy(cur)
    return rec


def advance_delivered(nexus_path: Path, state_dir: Path, request_id: str, *,
                      standing_fn: Callable[[str, list], bool] | None = None,
                      clear_standing: bool = False) -> dict | None:
    """Complete a delivered rule request: submit receipts (dedupe), project run.json, move active -> done."""
    rec = read_request(state_dir, request_id)
    if rec is None or rec.get("state") != "delivered":
        return rec
    payload = rec.get("payload") or {}
    delivery = rec.get("delivery") or {}
    receipt = delivery.get("receipt") or {}
    sent_state = receipt.get("state") or "delivered"
    sent_at = receipt.get("at") or _iso_now()
    output = receipt.get("output") or ""

    if payload.get("path"):
        _submit_receipts_for_rule(nexus_path, state_dir, rec, sent_state=sent_state, sent_at=sent_at, output=output)
    project_rule_delivery(
        state_dir, rec,
        sent=sent_state, sent_at=sent_at, receipt=output,
        item_state="done", dispatched=delivery.get("dispatched"),
    )

    should_clear = clear_standing or bool(delivery.get("uncertain_raised"))
    with requests_lock(state_dir):
        found = _find_by_id_unlocked(active_dir(state_dir), request_id)
        if found is None:
            final = _read_request_unlocked(state_dir, request_id)
        else:
            path, cur = found
            if cur.get("state") == "delivered":
                cur["state"] = "done"
                _move_to_done_unlocked(state_dir, path, cur, fsync=True)
            final = deepcopy(cur)

    if should_clear:
        caller = standing_fn or _default_standing_call
        with contextlib.suppress(Exception):
            caller("clear", [_standing_key(request_id)])
    return final


def _default_adapter_for(backend: str):
    from engine.door import AgyAdapter, ClaudeAdapter, OpenCodeAdapter
    adapters = {
        "claude": ClaudeAdapter,
        "antigravity": AgyAdapter,
        "opencode": OpenCodeAdapter,
    }
    cls = adapters.get(backend)
    if cls is None:
        raise ValueError(f"unknown delivery backend: {backend!r}")
    return cls()


# @beacon[
#   id=memory-gitwriter@reconcile_delivery,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Target-bound post-dispatch reconciliation: queries ONLY the exact bound (conversation, backend, message_id) via engine.door adapters and verifies UTF-8 message_sha256 against Native.text (never resending blindly and never completing on mismatched or None text). Completes on match (clearing any standing item), escalates immediately on mismatch/None text or after 2 absent checks to uncertain in requests/active/, projecting run.json, submitting receipts, and raising desk:uncertain-delivery:<id> once.,
# ]
def reconcile_delivery(nexus_path: Path, state_dir: Path, request_id: str, *,
                       adapter_for: Callable[[str], Any] | None = None,
                       standing_fn: Callable[[str, list], bool] | None = None) -> dict | None:
    """Reconcile one post-dispatch delivering or uncertain request against its bound target receipt only."""
    rec = read_request(state_dir, request_id)
    if rec is None or rec.get("state") not in ("delivering", "uncertain"):
        return rec
    was_uncertain = rec["state"] == "uncertain"
    if was_uncertain:
        rec = ensure_uncertain_side_effects(nexus_path, state_dir, rec, standing_fn=standing_fn)

    delivery = rec.get("delivery") or {}
    dispatched = delivery.get("dispatched")
    if not isinstance(dispatched, dict):
        return rec
    conversation = dispatched.get("conversation")
    backend = dispatched.get("backend")
    message_id = dispatched.get("message_id")
    want_sha = dispatched.get("message_sha256")
    if not (conversation and backend and message_id):
        at = _iso_now()
        updated = mark_uncertain(state_dir, request_id, at=at,
                                 output="dispatched target missing conversation/backend/message_id")
        if updated:
            return ensure_uncertain_side_effects(nexus_path, state_dir, updated, standing_fn=standing_fn)
        return rec

    try:
        adapter = (adapter_for or _default_adapter_for)(backend)
        native = adapter.look(conversation, message_id)
    except Exception:  # noqa: BLE001 — transient lookup error: clear claim if delivering, retry on next tick
        if not was_uncertain:
            with requests_lock(state_dir):
                found = _find_by_id_unlocked(active_dir(state_dir), request_id)
                if found is not None and found[1].get("state") == "delivering":
                    found[1]["delivery"]["claim"] = None
                    _write_json_atomic(found[0], found[1], fsync=True)
                    return deepcopy(found[1])
        return rec

    at = _iso_now()
    if native is not None:
        native_state = getattr(native, "state", None)
        native_text = getattr(native, "text", None)
        native_detail = getattr(native, "detail", "") or ""
        if native_state in DELIVERED_NATIVE_STATES:
            if native_text is None:
                detail = (f"receipt found for {conversation}/{message_id} ({native_state}) "
                          "but native text is unreadable (None); body unverified")
                updated = mark_uncertain(state_dir, request_id, at=at, output=detail)
                return ensure_uncertain_side_effects(nexus_path, state_dir, updated or rec, standing_fn=standing_fn)
            actual_sha = hashlib.sha256(native_text.encode("utf-8")).hexdigest()
            if not want_sha or actual_sha != want_sha:
                detail = (f"receipt body mismatch for {conversation}/{message_id}: "
                          f"expected sha256 {want_sha}, got {actual_sha}")
                updated = mark_uncertain(state_dir, request_id, at=at, output=detail)
                return ensure_uncertain_side_effects(nexus_path, state_dir, updated or rec, standing_fn=standing_fn)
            sent_state = "queued" if native_state in ("queued", "pending", "accepted") else "delivered"
            mark_delivered(
                state_dir, request_id,
                state=sent_state, at=at,
                output=f"reconciled ({native_state}): {native_detail}".strip(),
            )
            return advance_delivered(nexus_path, state_dir, request_id,
                                     standing_fn=standing_fn, clear_standing=was_uncertain)

        # Native receipt reports uncertain/refused/other non-admitted state: escalate to uncertain.
        detail = f"bound target receipt state {native_state!r}: {native_detail}".strip()
        updated = mark_uncertain(state_dir, request_id, at=at, output=detail)
        return ensure_uncertain_side_effects(nexus_path, state_dir, updated or rec, standing_fn=standing_fn)

    # native is None: no receipt found.
    if was_uncertain:
        return rec

    escalate = False
    checks = 0
    with requests_lock(state_dir):
        found = _find_by_id_unlocked(active_dir(state_dir), request_id)
        if found is None or found[1].get("state") != "delivering":
            return _read_request_unlocked(state_dir, request_id)
        path, cur = found
        cur_delivery = cur["delivery"]
        checks = int(cur_delivery.get("reconcile_checks") or 0) + 1
        cur_delivery["reconcile_checks"] = checks
        cur_delivery["claim"] = None
        if checks >= 2:
            cur["state"] = "uncertain"
            cur_delivery["receipt"] = {
                "state": "uncertain",
                "at": at,
                "output": f"no receipt found for {conversation}/{message_id} after {checks} checks",
            }
            escalate = True
        _write_json_atomic(path, cur, fsync=True)
        rec = deepcopy(cur)

    if escalate:
        return ensure_uncertain_side_effects(nexus_path, state_dir, rec, standing_fn=standing_fn)
    return rec


def _pin_sid_in_argv(argv: list[str], sid: str) -> list[str]:
    """Pin --sid <sid> --force (and replace --manager primary/current/inbox with sid) for operator --resend-to."""
    out: list[str] = []
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok == "--sid":
            i += 2
            continue
        if tok == "--force":
            i += 1
            continue
        if tok == "--manager" and i + 1 < len(argv):
            out.extend(["--manager", sid])
            i += 2
            continue
        out.append(tok)
        i += 1
    out.extend(["--sid", sid, "--force"])
    return out


def resolve_delivery(nexus_path: Path, state_dir: Path, request_id: str, *,
                     confirmed: bool = False, resend_to: str | None = None,
                     note: str | None = None,
                     standing_fn: Callable[[str, list], bool] | None = None) -> dict:
    """Operator resolution of an uncertain delivery (--confirmed or --resend-to <sid>)."""
    if bool(confirmed) == bool(resend_to):
        raise ValueError("resolve-delivery requires exactly one of --confirmed or --resend-to <sid>")
    rec = read_request(state_dir, request_id)
    if rec is None:
        raise ValueError(f"request not found: {request_id}")
    if rec.get("state") != "uncertain":
        raise ValueError(f"request {request_id} is {rec.get('state')}, not uncertain")

    if confirmed:
        at = _iso_now()
        detail = "confirmed by operator" + (f": {note}" if note else "")
        mark_delivered(state_dir, request_id, state="delivered", at=at, output=detail)
        done_rec = advance_delivered(nexus_path, state_dir, request_id,
                                     standing_fn=standing_fn, clear_standing=True)
        return done_rec or rec

    # --resend-to <sid>: clear dispatched, pin --sid <sid>, move back to committed, clear standing item.
    with requests_lock(state_dir):
        found = _find_by_id_unlocked(active_dir(state_dir), request_id)
        if found is None or found[1].get("state") != "uncertain":
            raise ValueError(f"request {request_id} is no longer uncertain")
        path, cur = found
        delivery = cur["delivery"]
        delivery["dispatched"] = None
        delivery["claim"] = None
        delivery["reconcile_checks"] = 0
        delivery["receipt"] = None
        delivery["uncertain_raised"] = False
        delivery["argv"] = _pin_sid_in_argv(list(delivery.get("argv") or []), str(resend_to))
        cur["state"] = "committed"
        _write_json_atomic(path, cur, fsync=True)
        updated = deepcopy(cur)

    caller = standing_fn or _default_standing_call
    with contextlib.suppress(Exception):
        caller("clear", [_standing_key(request_id)])
    return updated


def _spawn_delivery_unit(req_id: str, *, spawn=None) -> str:
    import oc_usage_wake
    import service_env
    from published_source import stable_entry
    unit = f"{DELIVER_UNIT_PREFIX}{req_id}"
    cmd = ["bash", str(stable_entry("scripts/oc.sh", origin=__file__)), "desk", "deliver-request", req_id]
    (spawn or oc_usage_wake._SPAWN)(
        cmd,
        env=service_env.clean_env()[0],
        cwd=str(REPO_ROOT),
        unit_prefix=DELIVER_UNIT_PREFIX,
        unit_name=unit,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        close_fds=True,
    )
    return unit


def advance_active(nexus_path: Path, state_dir: Path, *, spawn=None,
                   adapter_for: Callable[[str], Any] | None = None,
                   standing_fn: Callable[[str, list], bool] | None = None,
                   spawn_deliverers: bool = True) -> list[dict]:
    """Advance non-pending active requests outside writer.lock (driven by export tick and MemoryWriter)."""
    state_dir = Path(state_dir)
    nexus_path = Path(nexus_path)
    with requests_lock(state_dir):
        _sweep_terminal_active_unlocked(state_dir)
        snapshot = [deepcopy(rec) for _, rec in _list_dir_unlocked(active_dir(state_dir))]

    actions: list[dict] = []
    for rec in snapshot:
        req_id = rec["id"]
        state = rec.get("state")
        kind = rec.get("kind")
        delivery = rec.get("delivery")

        if state == "committed":
            if kind == "receipts" or delivery is None:
                done = complete_non_delivering_committed(state_dir, req_id)
                actions.append({"id": req_id, "action": "projected_done", "state": (done or {}).get("state")})
            elif spawn_deliverers:
                try:
                    unit = _spawn_delivery_unit(req_id, spawn=spawn)
                    actions.append({"id": req_id, "action": "spawned_deliverer", "unit": unit})
                except Exception as error:  # noqa: BLE001 — covered by next tick
                    actions.append({"id": req_id, "action": "spawn_error", "error": str(error)})
        elif state == "delivering" and isinstance(delivery, dict):
            claim = delivery.get("claim")
            alive = (
                isinstance(claim, dict)
                and proc_alive(int(claim.get("pid") or 0), str(claim.get("start_time") or ""))
            )
            if not alive and spawn_deliverers:
                try:
                    unit = _spawn_delivery_unit(req_id, spawn=spawn)
                    actions.append({"id": req_id, "action": "spawned_recover", "unit": unit})
                except Exception as error:  # noqa: BLE001
                    actions.append({"id": req_id, "action": "spawn_error", "error": str(error)})
        elif state == "delivered":
            done = advance_delivered(nexus_path, state_dir, req_id, standing_fn=standing_fn)
            actions.append({"id": req_id, "action": "advanced_delivered", "state": (done or {}).get("state")})
        elif state == "uncertain":
            updated = reconcile_delivery(nexus_path, state_dir, req_id,
                                         adapter_for=adapter_for, standing_fn=standing_fn)
            actions.append({"id": req_id, "action": "reconciled_uncertain", "state": (updated or {}).get("state")})
    return actions


def migrate_unsynced_runs_once(nexus_path: Path, state_dir: Path) -> dict:
    """One-time S10.2 activation pass turning finished, unsynced Desk runs into durable receipts requests."""
    state_dir = Path(state_dir)
    marker = state_dir / MIGRATION_MARKER
    if marker.exists():
        return {"ran": False, "submitted": 0, "runs": []}

    runs_root = state_dir / "desk/runs"
    mw = MemoryWriter(nexus_path, state_dir)
    submitted = 0
    migrated_runs: list[str] = []

    if runs_root.is_dir():
        for run_file in sorted(runs_root.glob("DK-*/run.json")):
            run = _read_json_quiet(run_file)
            if not run or run.get("state") != "finished" or run.get("receipts_synced"):
                continue
            run_id = run.get("run") or run_file.parent.name
            session = run.get("session") or "unknown"
            pathed_items = [i for i in (run.get("items") or []) if i.get("path") and not i.get("receipt_synced")]
            if not pathed_items:
                update_run_json(run_file.parent, lambda r: r.__setitem__("receipts_synced", True))
                migrated_runs.append(run_id)
                continue
            for item in pathed_items:
                rid = item.get("ruling") or item["path"]
                sent_state = item.get("sent") or "none"
                msg = (
                    f"memory · L5 · {run_id} · sync receipts\n\n"
                    f"Reason: oc.sh desk finish\n"
                    f"Level: 5\nWritten-By: desk {session}\n"
                )
                req = mw.submit(
                    "receipts",
                    f"receipts:{run_id}:{rid}:{sent_state}",
                    {
                        "run": run_id,
                        "ruling_id": item.get("ruling"),
                        "item_ref": item.get("ref"),
                        "path": item["path"],
                        "sent": sent_state,
                        "sent_at": item.get("sent_at"),
                        "receipt": item.get("receipt"),
                        "message": msg,
                    },
                    dedupe=True,
                )
                if not req.get("already_projected"):
                    submitted += 1
            migrated_runs.append(run_id)

    record = {"at": _iso_now(), "submitted": submitted, "runs": migrated_runs}
    _write_json_atomic(marker, record, fsync=True)
    return {"ran": True, **record}


# ------------------------------------------------------------------ MemoryWriter


# @beacon[
#   id=memory-gitwriter@MemoryWriter,
#   slice_labels=opc-memory,opc-export,opc-desk-rulings,
#   kind=ast,
#   comment=The one writer of nexus-data/memory/ and HTML artifacts (P4 §11c S10.2): submit persists one durable JSON request atomically into requests/active/<seq>-<id>.json under requests.lock before any wait (single-file atomic dedupe against active/ and run.json); complete acquires writer.lock strictly via Repo.foreground() (waiting mark + blocking flock), drains pending requests in seq order up to its own with Request trailer ancestry idempotency and E3.1 confirm_offer, and advances non-delivering projections outside writer.lock. Timeout raises Queued (exit 4) leaving the request standing; never drops a request.,
# ]
class MemoryWriter:
    """Durable request submitter and foreground drainer for nexus-data/memory/ and HTML artifacts."""

    def __init__(self, nexus_path: Path, state_dir: Path, *, engine_store=None):
        self.nexus_path = Path(nexus_path)
        self.state_dir = Path(state_dir)
        self.engine_store = engine_store

    def submit(self, kind: str, key: str, payload: dict, *, dedupe: bool = False,
               offer: dict | None = None, delivery: dict | None = None) -> dict:
        """Persist one durable request atomically into requests/active/<seq>-<id>.json before any wait."""
        if kind not in VALID_KINDS:
            raise ValueError(f"unknown request kind: {kind!r}")
        # Read HEAD outside requests.lock so requests.lock never spans Git I/O.
        base = Repo(self.nexus_path).head()
        with requests_lock(self.state_dir):
            _sweep_terminal_active_unlocked(self.state_dir)
            if dedupe:
                for _, existing in _list_dir_unlocked(active_dir(self.state_dir)):
                    if existing.get("key") == key and existing.get("state") != "failed":
                        return deepcopy(existing)
                if kind == "rule":
                    projected = _find_projected_rule(
                        self.state_dir, str(payload.get("run") or ""), str(payload.get("item_ref") or ""),
                    )
                    if projected is not None:
                        return projected
                elif kind == "receipts":
                    projected = _find_projected_receipts(self.state_dir, payload, key)
                    if projected is not None:
                        return projected
            seq = _next_seq_unlocked(self.state_dir)
            req_id = str(uuid.uuid4())
            rec = {
                "id": req_id,
                "seq": seq,
                "kind": kind,
                "key": key,
                "base": base,
                "created_at": int(time.time() * 1000),
                "finished_at": None,
                "offer": deepcopy(offer) if offer is not None else None,
                "payload": deepcopy(payload),
                "state": "pending",
                "commit": None,
                "error": None,
                "result": None,
                "delivery": deepcopy(delivery) if delivery is not None else None,
            }
            target = active_dir(self.state_dir) / _req_filename(seq, req_id)
            _write_json_atomic(target, rec, fsync=True)
            return deepcopy(rec)

    def complete(self, request_id: str, wait_s: float = 900.0, *, engine_store=None) -> dict:
        """Drain through Repo.foreground() until request_id leaves pending, then finish non-delivering projection."""
        store_handle = engine_store if engine_store is not None else self.engine_store
        deadline = time.monotonic() + float(wait_s)
        rec = read_request(self.state_dir, request_id)
        if rec is None:
            raise ValueError(f"request not found: {request_id}")

        while rec.get("state") == "pending":
            remaining = max(0.0, deadline - time.monotonic())
            repo = Repo(self.nexus_path)
            try:
                with repo.foreground(wait_s=remaining):
                    repo.ensure_ref_lock_timeouts()
                    batch = drain(
                        repo, self.state_dir,
                        max_requests=20,
                        yield_to_waiters=False,
                        stop_after_id=request_id,
                        engine_store=store_handle,
                    )
            except Busy:
                cur = read_request(self.state_dir, request_id) or rec
                if cur.get("state") == "pending":
                    raise Queued(request_id, _request_identity(cur), "pending") from None
                rec = cur
                break
            rec = read_request(self.state_dir, request_id) or rec
            if rec.get("state") != "pending":
                break
            if not any(row.get("progressed") for row in batch):
                # Propagate a real I/O or Git error on this request (request remains pending in active/ for retry).
                for row in batch:
                    if row.get("id") == request_id and isinstance(row.get("exc"), (OSError, GitError)):
                        raise row["exc"]
                # Transient contention/error left request pending.
                raise Queued(request_id, _request_identity(rec), "pending")
            if time.monotonic() >= deadline:
                raise Queued(request_id, _request_identity(rec), "pending")

        if rec.get("state") == "failed":
            err = str(rec.get("error") or "failed")
            raise RequestFailed(request_id, err, str(rec.get("kind") or ""), withdrawn=(err == "withdrawn"))

        if rec.get("state") == "committed" and (rec.get("kind") == "receipts" or rec.get("delivery") is None):
            rec = complete_non_delivering_committed(self.state_dir, request_id) or rec

        return rec

    def drain_now(self, wait_s: float = 900.0, *, engine_store=None) -> list[dict]:
        """Drain any pending requests through Repo.foreground() (takes writer.lock ONLY when pending exist)."""
        store_handle = engine_store if engine_store is not None else self.engine_store
        deadline = time.monotonic() + float(wait_s)
        total: list[dict] = []
        # Advance any already-delivered requests first so their receipts join this drain.
        advance_active(self.nexus_path, self.state_dir, spawn_deliverers=False)
        while has_pending_requests(self.state_dir):
            remaining = max(0.0, deadline - time.monotonic())
            repo = Repo(self.nexus_path)
            try:
                with repo.foreground(wait_s=remaining):
                    repo.ensure_ref_lock_timeouts()
                    batch = drain(
                        repo, self.state_dir,
                        max_requests=20,
                        yield_to_waiters=False,
                        engine_store=store_handle,
                    )
            except Busy:
                raise Queued("drain", "pending requests", "pending") from None
            total.extend(batch)
            if not any(row.get("progressed") for row in batch):
                break
            if time.monotonic() >= deadline:
                break
        # Finish any non-delivering committed or delivered projections outside writer.lock without spawning deliverers.
        advance_active(self.nexus_path, self.state_dir, spawn_deliverers=False)
        return total
