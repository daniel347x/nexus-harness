"""Pure, stateless decoder for native Claude Code JSONL transcripts.

Opens only the caller-supplied regular transcript path in file order, merges
provider-answer fragments and tool calls/results by their native identities,
recognizes delivered mid-turn queued commands by typed fields alone, and reads
only sibling subagent files beside that transcript.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat
from typing import Any, Iterable

_AGENT_FILE_RE = re.compile(r"agent-([A-Za-z0-9_-]{1,256})\.jsonl\Z")
_USAGE_FIELDS = (
    "input_tokens",
    "output_tokens",
    "cache_read_input_tokens",
    "cache_creation_input_tokens",
)


class ClaudeRecordError(RuntimeError):
    """Named failure raised while opening, decoding, or positioning a Claude transcript."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        path: str | None = None,
        line: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.path = path
        self.line = line


class CopyUnavailableError(ClaudeRecordError):
    """The recorded transcript path is absent, empty, or not a regular file."""

    def __init__(self, message: str, *, path: str | None = None, line: int | None = None) -> None:
        super().__init__("copy_unavailable", message, path=path, line=line)


class PositionUnknownError(ClaudeRecordError):
    """The supplied after_uuid cursor does not exist in the transcript."""

    def __init__(self, message: str, *, path: str | None = None, line: int | None = None) -> None:
        super().__init__("position_unknown", message, path=path, line=line)


class ClaudeReadError(ClaudeRecordError):
    """The transcript could not be read or contained invalid UTF-8 / JSONL."""

    def __init__(self, message: str, *, path: str | None = None, line: int | None = None) -> None:
        super().__init__("read_failed", message, path=path, line=line)


def _result_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            block["text"]
            for block in content
            if isinstance(block, dict)
            and block.get("type") == "text"
            and isinstance(block.get("text"), str)
        )
    return ""


def _extract_usage(raw_usage: Any) -> dict[str, Any] | None:
    if not isinstance(raw_usage, dict):
        return None
    return {field: raw_usage.get(field) for field in _USAGE_FIELDS}


# @beacon[
#   id=claude_records@queued_delivery,
#   slice_labels=opc-v2-reader,opc-memory,
#   kind=ast,
#   comment=The one recognition of Claude's delivered mid-turn input; typed origin only (task-notification, relay, or None) with source_uuid and delivery_id and zero text classification.,
# ]
def queued_delivery(record: Any) -> dict[str, Any] | None:
    """Recognize a delivered queued_command attachment by typed fields only."""
    if not isinstance(record, dict) or record.get("type") != "attachment":
        return None
    queued = record.get("attachment")
    if not isinstance(queued, dict) or queued.get("type") != "queued_command":
        return None
    text = _result_text(queued.get("prompt"))
    if not text:
        return None
    origin_obj = queued.get("origin") if isinstance(queued.get("origin"), dict) else {}
    command_mode = queued.get("commandMode")
    origin_kind = origin_obj.get("kind")
    if command_mode == "task-notification" or origin_kind == "task-notification":
        origin = "task-notification"
    elif isinstance(origin_kind, str) and origin_kind:
        origin = "relay"
    else:
        origin = None
    source = queued.get("source_uuid")
    source_uuid = source if isinstance(source, str) and 0 < len(source) <= 256 else None
    delivery = queued.get("delivery_id")
    delivery_id = delivery if isinstance(delivery, str) and 0 < len(delivery) <= 256 else None
    return {
        "text": text,
        "source_uuid": source_uuid,
        "delivery_id": delivery_id,
        "origin": origin,
    }


# @beacon[
#   id=claude_records@read_records,
#   slice_labels=opc-v2-reader,opc-usage-store,
#   kind=ast,
#   comment=One Claude JSONL reader: opens only the exact regular transcript_path in file order, locates after_uuid or raises position_unknown, and fails loudly with path and line on malformed JSONL.,
# ]
def read_records(
    transcript_path: str | Path | None,
    *,
    after_uuid: str | None = None,
) -> list[dict[str, Any]]:
    """Read exact regular transcript_path in file order, optionally strictly after after_uuid."""
    if transcript_path is None or (isinstance(transcript_path, str) and not transcript_path.strip()):
        raise CopyUnavailableError("copy_unavailable: transcript_path is missing")
    path = Path(transcript_path)
    try:
        st = os.stat(path)
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise CopyUnavailableError(f"copy_unavailable: {path}", path=str(path)) from exc
    except OSError as exc:
        raise ClaudeReadError(f"read_failed: {path}: {exc}", path=str(path)) from exc
    if not stat.S_ISREG(st.st_mode):
        raise CopyUnavailableError(f"copy_unavailable: not a regular file: {path}", path=str(path))

    records: list[dict[str, Any]] = []
    try:
        with path.open("rb") as fh:
            for lineno, raw_line in enumerate(fh, start=1):
                if not raw_line.strip():
                    continue
                try:
                    decoded = raw_line.decode("utf-8")
                except UnicodeDecodeError as exc:
                    raise ClaudeReadError(
                        f"read_failed: {path}:{lineno}: invalid UTF-8 ({exc})",
                        path=str(path),
                        line=lineno,
                    ) from exc
                try:
                    obj = json.loads(decoded)
                except json.JSONDecodeError as exc:
                    raise ClaudeReadError(
                        f"read_failed: {path}:{lineno}: malformed JSON ({exc.msg})",
                        path=str(path),
                        line=lineno,
                    ) from exc
                if not isinstance(obj, dict):
                    raise ClaudeReadError(
                        f"read_failed: {path}:{lineno}: JSONL record must be an object, got {type(obj).__name__}",
                        path=str(path),
                        line=lineno,
                    )
                records.append(obj)
    except ClaudeRecordError:
        raise
    except OSError as exc:
        raise ClaudeReadError(f"read_failed: {path}: {exc}", path=str(path)) from exc

    if after_uuid is None:
        return records
    if not isinstance(after_uuid, str) or not after_uuid:
        raise PositionUnknownError(
            f"position_unknown: invalid after_uuid {after_uuid!r} in {path}",
            path=str(path),
        )
    anchor_idx = None
    for idx, rec in enumerate(records):
        if rec.get("uuid") == after_uuid:
            anchor_idx = idx
            break
    if anchor_idx is None:
        raise PositionUnknownError(
            f"position_unknown: uuid {after_uuid!r} not found in {path}",
            path=str(path),
        )
    return records[anchor_idx + 1:]


# @beacon[
#   id=claude_records@read_tail_records,
#   slice_labels=opc-v2-reader,opc-pane,
#   kind=ast,
#   comment=Byte-bounded Claude JSONL tail reader: validates exact regular transcript_path, reads backwards from EOF in chunk_bytes chunks up to max_bytes, drops any split leading line when start_offset > 0, parses complete UTF-8 JSON objects strictly, and returns (records, bytes_read, file_size, reached_start) with zero wall clock or swallow.,
# ]
def read_tail_records(
    transcript_path: str | Path | None,
    *,
    max_bytes: int,
    chunk_bytes: int = 65536,
) -> tuple[list[dict[str, Any]], int, int, bool]:
    """Read complete JSONL object records from the tail of exact regular transcript_path within max_bytes."""
    if type(max_bytes) is not int or max_bytes <= 0:
        raise ValueError("max_bytes must be a positive integer")
    if type(chunk_bytes) is not int or chunk_bytes <= 0:
        raise ValueError("chunk_bytes must be a positive integer")
    if transcript_path is None or (isinstance(transcript_path, str) and not transcript_path.strip()):
        raise CopyUnavailableError("copy_unavailable: transcript_path is missing")
    path = Path(transcript_path)
    try:
        st = os.stat(path)
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise CopyUnavailableError(f"copy_unavailable: {path}", path=str(path)) from exc
    except OSError as exc:
        raise ClaudeReadError(f"read_failed: {path}: {exc}", path=str(path)) from exc
    if not stat.S_ISREG(st.st_mode):
        raise CopyUnavailableError(f"copy_unavailable: not a regular file: {path}", path=str(path))

    try:
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            file_size = fh.tell()
            if file_size == 0:
                return [], 0, 0, True

            chunks: list[bytes] = []
            bytes_read = 0
            pos = file_size
            while pos > 0 and bytes_read < max_bytes:
                want = min(chunk_bytes, pos, max_bytes - bytes_read)
                pos -= want
                fh.seek(pos)
                data = fh.read(want)
                if not data:
                    break
                chunks.append(data)
                bytes_read += len(data)
            start_offset = pos
            reached_start = start_offset == 0
            starts_on_boundary = reached_start
            if not reached_start:
                fh.seek(start_offset - 1)
                starts_on_boundary = fh.read(1) == b"\n"
    except ClaudeRecordError:
        raise
    except OSError as exc:
        raise ClaudeReadError(f"read_failed: {path}: {exc}", path=str(path)) from exc

    chunks.reverse()
    raw = b"".join(chunks)
    if not starts_on_boundary:
        nl = raw.find(b"\n")
        if nl == -1:
            return [], bytes_read, file_size, False
        raw = raw[nl + 1:]

    records: list[dict[str, Any]] = []
    for idx, raw_line in enumerate(raw.splitlines(), start=1):
        if not raw_line.strip():
            continue
        lineno = idx if reached_start else None
        loc = f"{path}:{lineno}" if lineno is not None else str(path)
        try:
            decoded = raw_line.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ClaudeReadError(
                f"read_failed: {loc}: invalid UTF-8 ({exc})",
                path=str(path),
                line=lineno,
            ) from exc
        try:
            obj = json.loads(decoded)
        except json.JSONDecodeError as exc:
            raise ClaudeReadError(
                f"read_failed: {loc}: malformed JSON ({exc.msg})",
                path=str(path),
                line=lineno,
            ) from exc
        if not isinstance(obj, dict):
            raise ClaudeReadError(
                f"read_failed: {loc}: JSONL record must be an object, got {type(obj).__name__}",
                path=str(path),
                line=lineno,
            )
        records.append(obj)
    return records, bytes_read, file_size, reached_start


# @beacon[
#   id=claude_records@merge_answer,
#   slice_labels=opc-v2-reader,opc-usage-store,
#   kind=ast,
#   comment=One Claude answer merger: gathers fragments by provider message.id preserving text blocks by record uuid and tool calls/results by tool_use_id in transcript order, and re-emits whole every item extended or completed after after_uuid.,
# ]
def merge_answer(
    records: Iterable[dict[str, Any]],
    *,
    after_uuid: str | None = None,
    include_sidechain: bool = False,
) -> list[dict[str, Any]]:
    """Merge Claude transcript records in file order preserving all three native populations."""
    all_records = list(records)
    after_idx: int | None = None
    if after_uuid is not None:
        if not isinstance(after_uuid, str) or not after_uuid:
            raise PositionUnknownError(f"position_unknown: invalid after_uuid {after_uuid!r}")
        for idx, rec in enumerate(all_records):
            if isinstance(rec, dict) and rec.get("uuid") == after_uuid:
                after_idx = idx
                break
        if after_idx is None:
            raise PositionUnknownError(f"position_unknown: uuid {after_uuid!r} not found")

    items: list[dict[str, Any]] = []
    assistant_indices: dict[str, int] = {}
    calls_by_id: dict[str, tuple[int, dict[str, Any], dict[str, Any]]] = {}
    touched_items: set[int] = set()

    for idx, rec in enumerate(all_records):
        is_new = after_idx is not None and idx > after_idx
        if not isinstance(rec, dict) or rec.get("isMeta"):
            continue
        is_sidechain = bool(rec.get("isSidechain"))
        if is_sidechain and not include_sidechain:
            continue
        raw_agent_id = rec.get("agentId")
        agent_id = raw_agent_id if isinstance(raw_agent_id, str) and raw_agent_id else None
        sidechain_error = "sidechain_agent_id_missing" if (is_sidechain and agent_id is None) else None

        rec_type = rec.get("type")
        rec_uuid = rec.get("uuid") if isinstance(rec.get("uuid"), str) and rec.get("uuid") else None
        timestamp = rec.get("timestamp")
        msg = rec.get("message") if isinstance(rec.get("message"), dict) else {}

        if rec_type == "assistant":
            raw_mid = msg.get("id")
            provider_mid = raw_mid if isinstance(raw_mid, str) and raw_mid else None
            mid = provider_mid or rec_uuid or f"idx-{idx}"
            raw_model = msg.get("model")
            model = raw_model if isinstance(raw_model, str) and raw_model else None
            raw_effort = rec.get("effort")
            effort = raw_effort if isinstance(raw_effort, str) and raw_effort else None
            usage = _extract_usage(msg.get("usage"))
            stop_reason = msg.get("stop_reason")

            item_idx = assistant_indices.get(mid)
            if item_idx is None:
                item: dict[str, Any] = {
                    "id": mid,
                    "message_id": provider_mid,
                    "kind": "assistant",
                    "timestamp": timestamp,
                    "model": model,
                    "effort": effort,
                    "agent_id": agent_id,
                    "is_sidechain": is_sidechain,
                    "stop_reason": stop_reason,
                    "usage": usage,
                    "record_uuids": [],
                    "text_blocks": [],
                    "thinking_blocks": [],
                    "tool_calls": [],
                    "content": [],
                }
                if sidechain_error is not None:
                    item["sidechain_error"] = sidechain_error
                item_idx = len(items)
                items.append(item)
                assistant_indices[mid] = item_idx
            else:
                item = items[item_idx]
                if stop_reason is not None:
                    item["stop_reason"] = stop_reason
                if usage is not None:
                    item["usage"] = usage
                if item["model"] is None and model is not None:
                    item["model"] = model
                if item["effort"] is None and effort is not None:
                    item["effort"] = effort
                if item["agent_id"] is None and agent_id is not None:
                    item["agent_id"] = agent_id
                    item.pop("sidechain_error", None)
                elif sidechain_error is not None and item["agent_id"] is None:
                    item["sidechain_error"] = sidechain_error

            if rec_uuid is not None and rec_uuid not in item["record_uuids"]:
                item["record_uuids"].append(rec_uuid)

            content = msg.get("content")
            for block in content if isinstance(content, list) else ():
                if not isinstance(block, dict):
                    continue
                btype = block.get("type")
                if btype == "text":
                    text_val = block.get("text") if isinstance(block.get("text"), str) else ""
                    tb = {
                        "record_uuid": rec_uuid,
                        "text": text_val,
                        "timestamp": timestamp,
                    }
                    item["text_blocks"].append(tb)
                    item["content"].append({"type": "text", **tb})
                elif btype in ("thinking", "redacted_thinking"):
                    thinking_val = block.get("thinking") if isinstance(block.get("thinking"), str) else None
                    th = {
                        "record_uuid": rec_uuid,
                        "type": btype,
                        "thinking": thinking_val,
                        "timestamp": timestamp,
                    }
                    item["thinking_blocks"].append(th)
                    item["content"].append(dict(th))
                elif btype == "tool_use":
                    raw_tuid = block.get("id")
                    tuid = raw_tuid if isinstance(raw_tuid, str) and raw_tuid else None
                    tc = {
                        "tool_use_id": tuid,
                        "name": block.get("name"),
                        "input": block.get("input"),
                        "record_uuid": rec_uuid,
                        "timestamp": timestamp,
                        "status": "pending",
                        "result": None,
                        "is_error": None,
                        "result_record_uuid": None,
                        "result_timestamp": None,
                        "tool_use_result": None,
                    }
                    content_block = {"type": "tool_use", **tc}
                    item["tool_calls"].append(tc)
                    item["content"].append(content_block)
                    if tuid is not None and tuid not in calls_by_id:
                        calls_by_id[tuid] = (item_idx, tc, content_block)

            if is_new:
                touched_items.add(item_idx)

        elif rec_type == "user":
            content = msg.get("content")
            blocks = content if isinstance(content, list) else []
            results = [b for b in blocks if isinstance(b, dict) and b.get("type") == "tool_result"]
            tool_use_result = rec.get("toolUseResult") if isinstance(rec.get("toolUseResult"), dict) else None

            for block in results:
                tuid = block.get("tool_use_id")
                res_text = _result_text(block.get("content"))
                is_err = bool(block.get("is_error"))
                status = "error" if is_err else "completed"
                if isinstance(tuid, str) and tuid in calls_by_id:
                    parent_idx, tc, content_block = calls_by_id[tuid]
                    update = {
                        "status": status,
                        "result": res_text,
                        "is_error": is_err,
                        "result_record_uuid": rec_uuid,
                        "result_timestamp": timestamp,
                        "tool_use_result": tool_use_result,
                    }
                    tc.update(update)
                    content_block.update(update)
                    parent_item = items[parent_idx]
                    if rec_uuid is not None and rec_uuid not in parent_item["record_uuids"]:
                        parent_item["record_uuids"].append(rec_uuid)
                    if is_new:
                        touched_items.add(parent_idx)
                else:
                    orphan: dict[str, Any] = {
                        "id": rec_uuid or f"orphan-{idx}-{tuid or 'missing'}",
                        "kind": "orphan_tool_result",
                        "tool_use_id": tuid if isinstance(tuid, str) else None,
                        "status": status,
                        "result": res_text,
                        "is_error": is_err,
                        "timestamp": timestamp,
                        "agent_id": agent_id,
                        "is_sidechain": is_sidechain,
                        "tool_use_result": tool_use_result,
                        "record_uuids": [rec_uuid] if rec_uuid is not None else [],
                    }
                    if sidechain_error is not None:
                        orphan["sidechain_error"] = sidechain_error
                    orphan_idx = len(items)
                    items.append(orphan)
                    if is_new:
                        touched_items.add(orphan_idx)

            if results:
                prose_text = _result_text(
                    [b for b in blocks if not (isinstance(b, dict) and b.get("type") == "tool_result")]
                )
                if not prose_text:
                    continue
            else:
                prose_text = content if isinstance(content, str) else _result_text(blocks)

            origin_obj = rec.get("origin") if isinstance(rec.get("origin"), dict) else {}
            is_notice = (
                origin_obj.get("kind") == "task-notification"
                or rec.get("turnOrigin") == "task_notification"
            )
            user_item: dict[str, Any] = {
                "id": rec_uuid or f"idx-{idx}",
                "kind": "task-notification" if is_notice else "user",
                "text": prose_text,
                "timestamp": timestamp,
                "is_meta": False,
                "agent_id": agent_id,
                "is_sidechain": is_sidechain,
                "record_uuids": [rec_uuid] if rec_uuid is not None else [],
            }
            if sidechain_error is not None:
                user_item["sidechain_error"] = sidechain_error
            user_idx = len(items)
            items.append(user_item)
            if is_new:
                touched_items.add(user_idx)

        elif rec_type == "attachment":
            queued = queued_delivery(rec)
            if queued is None:
                continue
            q_item: dict[str, Any] = {
                "id": queued["source_uuid"] or rec_uuid or f"idx-{idx}",
                "alias": queued["delivery_id"],
                "source_uuid": queued["source_uuid"],
                "delivery_id": queued["delivery_id"],
                "kind": "synthetic" if queued["origin"] == "task-notification" else "user",
                "origin": queued["origin"],
                "text": queued["text"],
                "queued": True,
                "is_meta": False,
                "timestamp": timestamp,
                "agent_id": agent_id,
                "is_sidechain": is_sidechain,
                "record_uuids": [rec_uuid] if rec_uuid is not None else [],
            }
            if sidechain_error is not None:
                q_item["sidechain_error"] = sidechain_error
            q_idx = len(items)
            items.append(q_item)
            if is_new:
                touched_items.add(q_idx)

    if after_idx is None:
        return items
    return [items[i] for i in sorted(touched_items)]


def read_conversation(
    transcript_path: str | Path | None,
    *,
    after_uuid: str | None = None,
    include_sidechain: bool = False,
) -> dict[str, Any]:
    """Read and merge one Claude conversation, returning items, last uuid position, and total record count."""
    all_records = read_records(transcript_path)
    merged = merge_answer(all_records, after_uuid=after_uuid, include_sidechain=include_sidechain)
    position: str | None = None
    for rec in reversed(all_records):
        rec_uuid = rec.get("uuid")
        if isinstance(rec_uuid, str) and rec_uuid:
            position = rec_uuid
            break
    if position is None:
        position = after_uuid
    return {
        "items": merged,
        "position": position,
        "total_records": len(all_records),
    }


def read_subagent_label(subagent_jsonl_path: str | Path) -> dict[str, Any]:
    """Read the sibling .meta.json sidecar for one subagent transcript, naming unreadable ones explicitly."""
    meta_path = Path(subagent_jsonl_path).with_suffix(".meta.json")
    try:
        raw = meta_path.read_bytes()
        data = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return {
            "status": "label not known",
            "label": "label not known",
            "agent_type": None,
            "description": None,
            "error": f"{meta_path}: {exc}",
        }
    if not isinstance(data, dict):
        return {
            "status": "label not known",
            "label": "label not known",
            "agent_type": None,
            "description": None,
            "error": f"{meta_path}: expected JSON object, got {type(data).__name__}",
        }
    raw_type = data.get("agentType")
    raw_desc = data.get("description")
    agent_type = raw_type if isinstance(raw_type, str) and raw_type else None
    description = raw_desc if isinstance(raw_desc, str) and raw_desc else None
    if agent_type is None and description is None:
        return {
            "status": "label not known",
            "label": "label not known",
            "agent_type": None,
            "description": None,
            "error": f"{meta_path}: missing agentType and description",
        }
    if agent_type and description:
        label = f"{agent_type} · {description}"
    else:
        label = agent_type or description
    return {
        "status": "ok",
        "label": label,
        "agent_type": agent_type,
        "description": description,
        "error": None,
    }


def list_subagents(transcript_path: str | Path) -> list[dict[str, Any]]:
    """List subagent transcripts strictly under <transcript_path without .jsonl>/subagents/."""
    tp = Path(transcript_path)
    stem_name = tp.name[:-6] if tp.name.endswith(".jsonl") else tp.stem
    subagents_dir = tp.parent / stem_name / "subagents"
    if not subagents_dir.is_dir():
        return []
    entries: list[dict[str, Any]] = []
    for entry in sorted(subagents_dir.iterdir(), key=lambda p: p.name):
        match = _AGENT_FILE_RE.fullmatch(entry.name)
        if not match or entry.is_symlink() or not entry.is_file():
            continue
        label_info = read_subagent_label(entry)
        entries.append(
            {
                "path": str(entry),
                "agent_file_id": match.group(1),
                **label_info,
            }
        )
    return entries
