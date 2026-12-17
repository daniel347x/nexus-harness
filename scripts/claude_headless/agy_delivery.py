"""Per-generation Neon tool-result retention and wire injection queue (Unit 3 U3-P18; packet-u3u9-seam).

One writer (this host); one record per generation (``run_dir/queue.json`` holding ``next_seq``,
``watermark``, and only unemitted ``{seq, tool_call_id}`` rows); one entry file per retained call
(``run_dir/retained/<tool_call_id>``, written whole via temp file + fsync + atomic replace, never
unlinked at a hook). Entry reads go strictly through ``agy_result_codec.retained_body``.
No ``host.sqlite3`` tables, no banner parsing, and zero disk I/O on the asyncio event loop.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
import concurrent.futures
import hashlib
import json
import logging
import os
from pathlib import Path
import threading
from typing import Any
import uuid

from .agy_result_codec import (
    DEFAULT_BUDGET,
    _validate_tool_call_id,
    partition_utf8,
    render_chunks,
    retained_body,
)

LOGGER = logging.getLogger(__name__)
QUEUE_FILENAME = "queue.json"
RETAINED_DIRNAME = "retained"
DEFAULT_TOOL_NAME = "workflowy_tool_result"


def sha256_hex(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def workflowy_call(call: Mapping[str, Any]) -> bool:
    """Recognize advertised Workflowy MCP calls by typed tool name/arguments."""
    if not isinstance(call, Mapping):
        return False
    name = call.get("name")
    args = call.get("args") or {}
    if not isinstance(args, Mapping):
        return False
    return (
        isinstance(name, str) and name.startswith("mcp_workflowy_")
    ) or (name == "call_mcp_tool" and args.get("ServerName") == "workflowy")


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    """Write ``data`` to a sibling temp file, fsync it, and atomically replace ``target``."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.parent / f".{target.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    try:
        with open(tmp, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
    except BaseException:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass
        raise


def _validate_step_file(
    payload: Mapping[str, Any],
    *,
    expected_conversation_id: str,
) -> tuple[Path | None, str | None]:
    """Build and validate ``<artifactDirectoryPath>/.system_generated/steps/<stepIdx>/output.txt``."""
    conversation_id = payload.get("conversationId")
    if not isinstance(conversation_id, str) or not conversation_id:
        return None, "missing_conversation_id"
    if conversation_id != expected_conversation_id:
        return None, "conversation_id_mismatch"
    artifact_dir = payload.get("artifactDirectoryPath")
    if not isinstance(artifact_dir, str) or not artifact_dir:
        return None, "missing_artifact_directory"
    artifact_path = Path(artifact_dir)
    if artifact_path.name != conversation_id:
        return None, "artifact_directory_name_mismatch"
    if not artifact_path.is_dir() or artifact_path.is_symlink():
        return None, "artifact_directory_unavailable"
    step_idx = payload.get("stepIdx")
    if type(step_idx) is not int or step_idx < 0:
        return None, "invalid_step_idx"

    artifact_root = artifact_path.resolve(strict=True)
    rel_parts = (".system_generated", "steps", str(step_idx), "output.txt")
    cursor = artifact_path
    for part in rel_parts:
        cursor = cursor / part
        if cursor.is_symlink():
            return None, "step_file_symlink_refused"
    if not cursor.exists():
        return None, "step_file_missing"
    if not cursor.is_file():
        return None, "step_file_not_regular"
    resolved = cursor.resolve(strict=True)
    try:
        resolved.relative_to(artifact_root)
    except ValueError:
        return None, "step_file_escapes_artifact_dir"
    return resolved, None


# @beacon[
#   id=opc-neon-host@read_step_output,
#   slice_labels=opc-neon-host,
#   kind=ast,
#   comment=Read full UTF-8 bytes solely from the hook-named step output.txt under artifactDirectoryPath after verifying conversationId, directory leaf, non-negative stepIdx, containment, and non-symlink; never parses banners or falls back to other paths.,
# ]
def read_step_output(
    payload: Mapping[str, Any],
    *,
    expected_conversation_id: str,
) -> tuple[bytes | None, str | None, str | None]:
    """Return ``(raw_bytes, decoded_text, None)`` or ``(None, None, reason)`` for a PostToolUse step file."""
    try:
        step_path, reason = _validate_step_file(
            payload, expected_conversation_id=expected_conversation_id
        )
    except OSError as error:
        return None, None, f"step_path_error:{type(error).__name__}"
    if step_path is None:
        return None, None, reason
    try:
        raw = step_path.read_bytes()
    except OSError as error:
        return None, None, f"step_read_error:{type(error).__name__}"
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None, None, "step_file_not_utf8"
    return raw, text, None


def _parse_queue_record(raw: bytes) -> dict[str, Any]:
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("queue.json must be a JSON object")
    next_seq = data.get("next_seq")
    watermark = data.get("watermark")
    pending = data.get("pending")
    if type(next_seq) is not int or next_seq < 1:
        raise ValueError("queue.json next_seq must be an integer >= 1")
    if type(watermark) is not int or watermark < -1:
        raise ValueError("queue.json watermark must be an integer >= -1")
    if not isinstance(pending, list):
        raise ValueError("queue.json pending must be a list")
    cleaned: list[dict[str, Any]] = []
    for item in pending:
        if not isinstance(item, dict):
            raise ValueError("queue.json pending row must be an object")
        seq = item.get("seq")
        call_id = item.get("tool_call_id")
        if type(seq) is not int or seq < 1:
            raise ValueError("queue.json pending row seq must be an integer >= 1")
        safe_id = _validate_tool_call_id(call_id)
        cleaned.append({"seq": seq, "tool_call_id": safe_id})
    return {"next_seq": next_seq, "watermark": watermark, "pending": cleaned}


# @beacon[
#   id=opc-neon-host@DeliveryQueue,
#   slice_labels=opc-basic,opc-neon-host,
#   kind=ast,
#   comment=One Neon generation's run_dir delivery queue (retained/<tool_call_id> + queue.json with next_seq, watermark, and only unemitted {seq, tool_call_id} rows): each hook's full read-update-write runs off-loop under one per-generation threading.Lock, reads full bytes solely from the hook-named step file (zero banner read) and retained_body, and never unlinks entries at a hook.,
# ]
class DeliveryQueue:
    """Per-generation ``run_dir`` queue for Neon oversized tool results."""

    def __init__(
        self,
        run_dir: str | os.PathLike[str],
        native_session_id: str,
        *,
        lock: threading.Lock | None = None,
        executor: concurrent.futures.ThreadPoolExecutor | None = None,
        budget: int = DEFAULT_BUDGET,
        on_before_replace: Callable[[Path, bytes], None] | None = None,
    ) -> None:
        if not isinstance(run_dir, (str, os.PathLike)) or not os.fspath(run_dir):
            raise ValueError("run_dir must be a non-empty path")
        if not isinstance(native_session_id, str) or not native_session_id:
            raise ValueError("native_session_id must be a non-empty string")
        self.run_dir = Path(run_dir)
        self.retained_dir = self.run_dir / RETAINED_DIRNAME
        self.queue_path = self.run_dir / QUEUE_FILENAME
        self.native_session_id = native_session_id
        self.lock = lock if lock is not None else threading.Lock()
        self._executor = executor
        self._budget = budget
        self._on_before_replace = on_before_replace
        self._active_futures: set[concurrent.futures.Future[Any]] = set()
        self._futures_guard = threading.Lock()

    def _read_queue_unlocked(self) -> dict[str, Any]:
        if not self.queue_path.exists():
            return {"next_seq": 1, "watermark": -1, "pending": []}
        return _parse_queue_record(self.queue_path.read_bytes())

    def _write_queue_unlocked(self, record: Mapping[str, Any]) -> None:
        encoded = json.dumps(
            {
                "next_seq": record["next_seq"],
                "watermark": record["watermark"],
                "pending": [
                    {"seq": row["seq"], "tool_call_id": row["tool_call_id"]}
                    for row in record["pending"]
                ],
            },
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        if self._on_before_replace is not None:
            self._on_before_replace(self.queue_path, encoded)
        _atomic_write_bytes(self.queue_path, encoded)

    def read_queue(self) -> dict[str, Any]:
        """Read ``queue.json`` under this generation's lock (host / adopter only)."""
        with self.lock:
            return self._read_queue_unlocked()

    def post_tool_use_sync(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Synchronous PostToolUse handler: runs the whole step-read, entry-write, and queue replace under lock."""
        if not isinstance(payload, Mapping):
            LOGGER.warning("agy_delivery PostToolUse not_known: non-object payload")
            return {"status": "not_known", "reason": "invalid_payload", "retained": False}
        tool_call = payload.get("toolCall") or {}
        raw_call_id = tool_call.get("id") if isinstance(tool_call, Mapping) else None
        try:
            call_id = _validate_tool_call_id(raw_call_id)
        except ValueError:
            LOGGER.warning(
                "agy_delivery PostToolUse not_known: invalid tool_call_id=%r", raw_call_id
            )
            return {
                "status": "not_known",
                "tool_call_id": raw_call_id,
                "reason": "invalid_tool_call_id",
                "retained": False,
            }
        if payload.get("conversationId") != self.native_session_id:
            return {
                "status": "ignored",
                "tool_call_id": call_id,
                "reason": "conversation_id_mismatch",
                "retained": False,
            }

        with self.lock:
            record = self._read_queue_unlocked()
            if any(row["tool_call_id"] == call_id for row in record["pending"]):
                return {
                    "status": "duplicate",
                    "tool_call_id": call_id,
                    "retained": False,
                }
            if retained_body(self.run_dir, call_id) is not None:
                return {
                    "status": "duplicate",
                    "tool_call_id": call_id,
                    "retained": False,
                }

            raw, text, reason = read_step_output(
                payload, expected_conversation_id=self.native_session_id
            )
            if raw is None or text is None:
                LOGGER.warning(
                    "agy_delivery PostToolUse not_known: tool_call_id=%s reason=%s",
                    call_id,
                    reason,
                )
                return {
                    "status": "not_known",
                    "tool_call_id": call_id,
                    "reason": reason,
                    "retained": False,
                }

            result_text = payload.get("result")
            if isinstance(result_text, str) and text in result_text:
                return {
                    "status": "inline",
                    "tool_call_id": call_id,
                    "retained": False,
                }

            entry_path = self.retained_dir / call_id
            _atomic_write_bytes(entry_path, raw)

            seq = record["next_seq"]
            updated = {
                "next_seq": seq + 1,
                "watermark": record["watermark"],
                "pending": [*record["pending"], {"seq": seq, "tool_call_id": call_id}],
            }
            self._write_queue_unlocked(updated)
            return {
                "status": "retained",
                "seq": seq,
                "tool_call_id": call_id,
                "bytes": len(raw),
                "retained": True,
            }

    def pre_invocation_sync(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Synchronous PreInvocation handler: emits pending rows in seq order before replying, under lock."""
        if not isinstance(payload, Mapping):
            LOGGER.warning("agy_delivery PreInvocation not_known: non-object payload")
            return {"status": "not_known", "reason": "invalid_payload", "response": {}, "emitted": []}
        if payload.get("conversationId") != self.native_session_id:
            return {
                "status": "ignored",
                "reason": "conversation_id_mismatch",
                "response": {},
                "emitted": [],
            }
        initial_steps = payload.get("initialNumSteps")
        if type(initial_steps) is not int or initial_steps < 0:
            LOGGER.warning(
                "agy_delivery PreInvocation not_known: invalid initialNumSteps=%r",
                initial_steps,
            )
            return {
                "status": "not_known",
                "reason": "invalid_initial_num_steps",
                "response": {},
                "emitted": [],
            }

        with self.lock:
            record = self._read_queue_unlocked()
            if initial_steps <= record["watermark"]:
                LOGGER.warning(
                    "agy_delivery PreInvocation not_known: initialNumSteps=%d <= watermark=%d (kept %d pending)",
                    initial_steps,
                    record["watermark"],
                    len(record["pending"]),
                )
                return {
                    "status": "not_known",
                    "reason": "watermark_not_advanced",
                    "watermark": record["watermark"],
                    "initial_num_steps": initial_steps,
                    "kept_pending": len(record["pending"]),
                    "response": {},
                    "emitted": [],
                }

            rows = sorted(record["pending"], key=lambda r: r["seq"])
            updated = {
                "next_seq": record["next_seq"],
                "watermark": initial_steps,
                "pending": [],
            }
            # Record emission and advance watermark atomically BEFORE replying to the hook.
            # Retained entry files are never unlinked here; they leave only with run_dir retention.
            self._write_queue_unlocked(updated)
            if not rows:
                return {
                    "status": "empty",
                    "watermark": initial_steps,
                    "response": {},
                    "emitted": [],
                    "missing": [],
                }

            messages: list[str] = []
            emitted: list[str] = []
            missing: list[str] = []
            for row in rows:
                call_id = row["tool_call_id"]
                raw = retained_body(self.run_dir, call_id)
                if raw is None:
                    LOGGER.warning(
                        "agy_delivery PreInvocation not_known: missing retained entry tool_call_id=%s",
                        call_id,
                    )
                    missing.append(call_id)
                    continue
                origin = {
                    "native_session_id": self.native_session_id,
                    "tool_call_id": call_id,
                    "result_id": f"retained-{call_id}",
                    "tool_name": DEFAULT_TOOL_NAME,
                    "original_error": {"state": "unknown", "native_error": None},
                    "source_bytes": len(raw),
                    "source_sha256": sha256_hex(raw),
                    "context_epoch": 0,
                }
                chunks = partition_utf8(raw, budget=self._budget)
                frames = render_chunks(origin, chunks)
                messages.extend(frames)
                emitted.append(call_id)

            response = (
                {"injectSteps": [{"userMessage": text} for text in messages]}
                if messages
                else {}
            )
            return {
                "status": "injected" if messages else "not_known",
                "watermark": initial_steps,
                "response": response,
                "emitted": emitted,
                "missing": missing,
            }

    async def _run_off_loop(self, fn: Callable[..., Any], *args: Any) -> Any:
        """Run ``fn`` in a worker thread; cancellation stops awaiting while the thread holds the lock until done."""
        loop = asyncio.get_running_loop()
        if self._executor is not None:
            cfut = self._executor.submit(fn, *args)
            with self._futures_guard:
                self._active_futures.add(cfut)

            def _cleanup(fut: concurrent.futures.Future[Any]) -> None:
                with self._futures_guard:
                    self._active_futures.discard(fut)

            cfut.add_done_callback(_cleanup)
            return await asyncio.wrap_future(cfut, loop=loop)

        done_future: concurrent.futures.Future[Any] = concurrent.futures.Future()
        with self._futures_guard:
            self._active_futures.add(done_future)

        def _runner() -> Any:
            try:
                value = fn(*args)
            except BaseException as exc:
                done_future.set_exception(exc)
                raise
            else:
                done_future.set_result(value)
                return value
            finally:
                with self._futures_guard:
                    self._active_futures.discard(done_future)

        return await asyncio.to_thread(_runner)

    async def post_tool_use(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Off-loop PostToolUse hook handler holding the generation's lock inside the worker thread."""
        return await self._run_off_loop(self.post_tool_use_sync, payload)

    async def pre_invocation(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Off-loop PreInvocation hook handler holding the generation's lock inside the worker thread."""
        return await self._run_off_loop(self.pre_invocation_sync, payload)

    async def await_threads(self) -> None:
        """Wait without time bound for every in-flight hook worker thread to finish (for drain_and_exit)."""
        loop = asyncio.get_running_loop()
        while True:
            with self._futures_guard:
                pending = [fut for fut in self._active_futures if not fut.done()]
            if not pending:
                return
            await asyncio.gather(
                *(asyncio.wrap_future(fut, loop=loop) for fut in pending),
                return_exceptions=True,
            )
