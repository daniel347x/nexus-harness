"""Durable request queue and pure appliers for nexus-data/memory/ and HTML artifacts.

Contract: P4 rev 2.8 §11c Leg S10.2 ([ap:4DPUFC]). Unit D-2 retired the Desk's Git writes, so
only the claim, horizon, seed and artifact kinds remain here and retired Desk paths are refused.

Lock ordering is strictly:
    writer.lock -> requests.lock
Never reversed. ``requests.lock`` serializes only local JSON read-check-replace (< 1 ms) and
never spans Git I/O or a Send.
"""
from __future__ import annotations

import contextlib
from copy import deepcopy
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path, PurePosixPath
import re
import tempfile
import time
from typing import Any
import uuid
import yaml

from oc_export_git import Busy, GitError, Repo

REPO_ROOT = Path(__file__).resolve().parents[2]
REQUESTS_DIR = "requests"
ACTIVE_SUBDIR = "active"
DONE_SUBDIR = "done"
REQUESTS_LOCK = "requests.lock"

DONE_RETENTION_S = 24 * 3600
FAILED_RETENTION_S = 7 * 24 * 3600

VALID_KINDS = ("claim", "horizon", "seed", "artifact")
PURE_GIT_KINDS = frozenset(("claim", "horizon", "seed", "artifact"))
STATES = ("pending", "committed", "delivering", "delivered", "uncertain", "done", "failed")
TERMINAL_STATES = frozenset(("done", "failed"))
IN_FLIGHT_STATES = frozenset(("pending", "committed", "delivering", "delivered"))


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
    """Keep memory writes inside memory/ except the root README; refuse retired Desk paths."""
    result = sorted(paths)
    root = repo.path.resolve()
    for rel in result:
        path = PurePosixPath(rel)
        if rel == "memory/desk-modes.yaml" or rel == "memory/rulings" or rel.startswith("memory/rulings/"):
            raise ValueError(f"retired Desk path rejected: {rel}")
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


# ------------------------------------------------------------------ the pure appliers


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
    from memory import units
    from oc_export_layout import REPO_README_WRITERS_LINE

    part = payload.get("part", "readme")
    if part in ("desk_modes", "open_cards"):
        return {}, payload.get("message") or "retired Desk seed no-op", {"retired": True}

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
    "claim": _apply_claim,
    "horizon": _apply_horizon,
    "seed": _apply_seed,
}


# ------------------------------------------------------------------ drain


# @beacon[
#   id=memory-gitwriter@drain,
#   slice_labels=opc-memory,opc-export,
#   kind=ast,
#   comment=Under the caller's writer.lock: prunes expired done requests, then drains pending requests in sequence order (up to max_requests, yielding immediately to live waiting marks when requested). Checks base-to-HEAD ancestry via Request trailer so replays never overwrite newer effects, runs one pure HEAD applier per kind, and persists each state transition under requests.lock before the next request applies.,
# ]
def drain(repo: Repo, state_dir: Path, *, max_requests: int = 20, yield_to_waiters: bool = False,
          stop_after_id: str | None = None, engine_store=None, now: float | None = None) -> list[dict]:
    """Drain pending durable requests in seq order while the caller holds repo's writer.lock."""
    state_dir = Path(state_dir)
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


# ------------------------------------------------------------------ MemoryWriter


# @beacon[
#   id=memory-gitwriter@MemoryWriter,
#   slice_labels=opc-memory,opc-export,opc-data-map,
#   kind=ast,
#   comment=The one writer of nexus-data/memory/ and HTML artifacts: submit persists one durable JSON request atomically into requests/active/ under requests.lock before any wait (deduplicating against active requests); complete and drain_now acquire writer.lock strictly via Repo.foreground() (waiting mark plus blocking flock) and drain pending requests in sequence order with Request trailer ancestry idempotency. Wait expiry raises Queued (exit 4) leaving the request standing; never drops a request.,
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
        if kind == "seed" and payload.get("part") in ("desk_modes", "open_cards"):
            raise ValueError(f"retired seed part: {payload.get('part')!r}")
        # Read HEAD outside requests.lock so requests.lock never spans Git I/O.
        base = Repo(self.nexus_path).head()
        with requests_lock(self.state_dir):
            _sweep_terminal_active_unlocked(self.state_dir)
            if dedupe:
                for _, existing in _list_dir_unlocked(active_dir(self.state_dir)):
                    if existing.get("key") == key and existing.get("state") != "failed":
                        return deepcopy(existing)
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
        """Drain through Repo.foreground() until request_id leaves pending."""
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

        return rec

    def drain_now(self, wait_s: float = 900.0, *, engine_store=None) -> list[dict]:
        """Drain any pending requests through Repo.foreground() (takes writer.lock ONLY when pending exist)."""
        store_handle = engine_store if engine_store is not None else self.engine_store
        deadline = time.monotonic() + float(wait_s)
        total: list[dict] = []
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
        return total
