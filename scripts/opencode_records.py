"""Stateless OpenCode native conversation and usage-delta reader.

Single owner of OpenCode HTTP message and session reads over:
- GET /api/session/:id/message (page 1: order=asc&limit=..., follow-up pages: cursor=<opaque>&limit=...)
- GET /api/session/:id/message/:messageID
- GET /api/session/:id (fork boundary metadata only: fork flag and time.created)
"""
from __future__ import annotations

from collections.abc import Callable, Iterable
import json
import math
import re
from typing import Any
import urllib.error
from urllib.parse import quote, urlencode
import urllib.request

import oc_client

DEFAULT_PAGE_LIMIT = 200
OC_NOTICE_ID = re.compile(
    r'^<(?:shell|background-result kind="shell") id="([^"]+)"(?:[^>]*\bstate="([^"]*)")?'
)

Transport = Callable[[str], tuple[int, Any]]

_COMPACTION_STATUSES = frozenset({"running", "completed", "failed"})
_TERMINAL_TOOL_STATUSES = frozenset({"completed", "error"})


class OpenCodeReadError(RuntimeError):
    """Named failure raised on any OpenCode HTTP, transport, envelope, cursor, or decode error."""

    code = "opencode_read_failed"

    def __init__(self, detail: str, *, status: int | None = None) -> None:
        self.code = "opencode_read_failed"
        self.status = status
        self.detail = detail
        super().__init__(f"opencode_read_failed: {detail}")


def _reject_non_finite(value: str) -> Any:
    raise ValueError(f"non-finite JSON constant: {value}")


def _format_error_body(payload: Any) -> str:
    if isinstance(payload, dict):
        tag = payload.get("_tag") or payload.get("name") or payload.get("code")
        msg = payload.get("message") or payload.get("error")
        if tag and msg:
            return f"{tag}: {msg}"
        if msg:
            return str(msg)
        return json.dumps(payload, ensure_ascii=False)[:240]
    if isinstance(payload, str):
        return payload.strip()[:240] or "empty error body"
    if payload is None:
        return "empty error body"
    return repr(payload)[:240]


def _default_get(path: str, *, base_url: str | None = None) -> tuple[int, Any]:
    """Authenticated stdlib GET against OpenCode's HTTP API with zero client-side deadlines."""
    try:
        auth = oc_client.auth_header()
        if base_url is None:
            import transport_routes
            origin = transport_routes.opencode_base()
        else:
            origin = base_url.rstrip("/")
    except (OSError, ValueError, RuntimeError) as exc:
        raise OpenCodeReadError(f"auth/route error on {path}: {exc}") from exc
    req = urllib.request.Request(
        origin + path,
        method="GET",
        headers={"Accept": "application/json", "Authorization": auth},
    )
    try:
        with urllib.request.urlopen(req) as resp:
            raw = resp.read()
            status = resp.status
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read()
        except OSError as read_exc:
            raise OpenCodeReadError(
                f"HTTP {exc.code} body read error on {path}: {read_exc}",
                status=exc.code,
            ) from read_exc
        status = exc.code
    except (OSError, urllib.error.URLError) as exc:
        raise OpenCodeReadError(f"transport error on {path}: {exc}") from exc
    if not raw:
        return status, None
    try:
        text = raw.decode("utf-8")
    except UnicodeError as exc:
        raise OpenCodeReadError(f"UTF-8 decode error on {path}: {exc}", status=status) from exc
    try:
        return status, json.loads(text, parse_constant=_reject_non_finite)
    except ValueError as exc:
        if status >= 400:
            return status, text
        raise OpenCodeReadError(f"JSON decode error on {path}: {exc}", status=status) from exc


def _get_envelope(
    path: str,
    request: Transport,
    *,
    allow_404: bool = False,
) -> tuple[int, Any, Any]:
    try:
        result = request(path)
    except OpenCodeReadError:
        raise
    except (OSError, urllib.error.URLError, ValueError, UnicodeError) as exc:
        raise OpenCodeReadError(f"transport/decode error on {path}: {exc}") from exc
    if not isinstance(result, tuple) or len(result) != 2:
        raise OpenCodeReadError(f"invalid transport reply on {path}: expected (status, payload)")
    status, parsed = result
    if not isinstance(status, int) or isinstance(status, bool):
        raise OpenCodeReadError(f"invalid HTTP status on {path}: {status!r}")
    if allow_404 and status == 404:
        return 404, None, None
    if status != 200:
        raise OpenCodeReadError(
            f"HTTP {status} on {path}: {_format_error_body(parsed)}",
            status=status,
        )
    if isinstance(parsed, (bytes, bytearray)):
        try:
            parsed = parsed.decode("utf-8")
        except UnicodeError as exc:
            raise OpenCodeReadError(f"UTF-8 decode error on {path}: {exc}", status=status) from exc
    if isinstance(parsed, str):
        try:
            parsed = json.loads(parsed, parse_constant=_reject_non_finite)
        except ValueError as exc:
            raise OpenCodeReadError(f"malformed JSON on {path}: {exc}", status=status) from exc
    if not isinstance(parsed, dict) or "data" not in parsed:
        raise OpenCodeReadError(f"missing 'data' envelope on {path}", status=status)
    return 200, parsed["data"], parsed.get("cursor")


def _validate_session_and_limit(session_id: str, limit: int) -> None:
    if not isinstance(session_id, str) or not session_id:
        raise ValueError("session_id must be a non-empty string")
    if not isinstance(limit, int) or isinstance(limit, bool) or not (1 <= limit <= DEFAULT_PAGE_LIMIT):
        raise ValueError(f"limit must be an int in 1..{DEFAULT_PAGE_LIMIT}, got {limit!r}")


def _validate_message(item: Any, path: str) -> dict[str, Any]:
    if not isinstance(item, dict):
        raise OpenCodeReadError(f"message entry is not an object on {path}")
    mid = item.get("id")
    if not isinstance(mid, str) or not mid:
        raise OpenCodeReadError(f"message missing non-empty string 'id' on {path}")
    return item


def _page_messages(
    session_id: str,
    *,
    request: Transport,
    limit: int,
    start_cursor: str | None = None,
) -> tuple[list[dict[str, Any]], str | None, int, dict[str, int]]:
    """Page GET /api/session/:id/message in ascending order.

    Page 1 sends order=asc&limit=... when start_cursor is None, or cursor=<start_cursor>&limit=...
    without order when resuming from a mark. Every subsequent page sends cursor=<opaque>&limit=...
    without order (OpenCode returns InvalidCursorError if cursor and order are combined).
    """
    _validate_session_and_limit(session_id, limit)
    base_path = f"/api/session/{quote(session_id, safe='')}/message"
    if start_cursor is None:
        query: dict[str, Any] = {"order": "asc", "limit": limit}
        seen_cursors: set[str] = set()
        last_cursor: str | None = None
    else:
        if not isinstance(start_cursor, str) or not start_cursor:
            raise ValueError("start_cursor must be a non-empty string")
        query = {"cursor": start_cursor, "limit": limit}
        seen_cursors = {start_cursor}
        last_cursor = start_cursor

    messages: list[dict[str, Any]] = []
    page_indices: dict[str, int] = {}
    seen_ids: set[str] = set()
    http_calls = 0
    page_idx = 0

    while True:
        path = f"{base_path}?{urlencode(query)}"
        _, data, cursors = _get_envelope(path, request)
        http_calls += 1
        if not isinstance(data, list):
            raise OpenCodeReadError(f"expected list 'data' on {path}")
        if len(data) > limit:
            raise OpenCodeReadError(f"page size {len(data)} exceeds requested limit {limit} on {path}")
        if cursors is not None and not isinstance(cursors, dict):
            raise OpenCodeReadError(f"expected object 'cursor' on {path}")

        for item in data:
            msg = _validate_message(item, path)
            mid = msg["id"]
            if mid in seen_ids:
                raise OpenCodeReadError(f"duplicate message id {mid!r} across pages on {path}")
            seen_ids.add(mid)
            messages.append(msg)
            page_indices[mid] = page_idx

        nxt = cursors.get("next") if isinstance(cursors, dict) else None
        if nxt is not None and (not isinstance(nxt, str) or not nxt):
            raise OpenCodeReadError(f"invalid cursor.next {nxt!r} on {path}")
        if len(data) > 0 and nxt is not None:
            if nxt in seen_cursors:
                raise OpenCodeReadError(f"pagination cursor cycle on {path}: {nxt!r}")
            last_cursor = nxt

        if len(data) == 0 or nxt is None or len(data) < limit:
            break

        seen_cursors.add(nxt)
        query = {"cursor": nxt, "limit": limit}
        page_idx += 1

    return messages, last_cursor, http_calls, page_indices


def _ms(value: Any) -> int | None:
    if type(value) in (int, float) and math.isfinite(value) and value >= 0:
        return int(value)
    return None


def _first_ms(*values: Any) -> int | None:
    for value in values:
        ms = _ms(value)
        if ms is not None:
            return ms
    return None


def _num(value: Any) -> int | float | None:
    if type(value) in (int, float) and math.isfinite(value):
        return value
    return None


def _str_or_none(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _int_or_none(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _msg_created_ms(message: dict[str, Any]) -> int | None:
    clock = message.get("time")
    return _ms(clock.get("created")) if isinstance(clock, dict) else None


def _is_inherited_fork_message(message: dict[str, Any], fork_created_at: int | None) -> bool:
    if fork_created_at is None:
        return False
    created = _msg_created_ms(message)
    return created is not None and created < fork_created_at


def _normalize_tokens(raw_tokens: Any) -> dict[str, int | float | None] | None:
    if not isinstance(raw_tokens, dict):
        return None
    cache = raw_tokens.get("cache") if isinstance(raw_tokens.get("cache"), dict) else {}
    return {
        "input": _num(raw_tokens.get("input")),
        "output": _num(raw_tokens.get("output")),
        "reasoning": _num(raw_tokens.get("reasoning")),
        "cache_read": _num(cache.get("read")),
        "cache_write": _num(cache.get("write")),
    }


def _normalize_id_tuple(values: Iterable[str], label: str) -> tuple[str, ...]:
    out: list[str] = []
    seen: set[str] = set()
    for item in values:
        if not isinstance(item, str) or not item:
            raise ValueError(f"{label} must contain non-empty strings, got {item!r}")
        if item not in seen:
            seen.add(item)
            out.append(item)
    return tuple(out)


def _extract_notice(message: dict[str, Any]) -> dict[str, Any]:
    mid = message["id"]
    text = message.get("text") if isinstance(message.get("text"), str) else ""
    meta = message.get("metadata") if isinstance(message.get("metadata"), dict) else {}
    found = OC_NOTICE_ID.match(text)
    run_id = _str_or_none(meta.get("shellID")) or _str_or_none(meta.get("jobID"))
    if run_id is None and found is not None:
        run_id = _str_or_none(found.group(1))
    status = _str_or_none(meta.get("state"))
    if status is None and found is not None:
        status = _str_or_none(found.group(2))
    return {
        "message_id": mid,
        "at": _msg_created_ms(message),
        "tool_use_id": _str_or_none(meta.get("callID")),
        "run_id": run_id,
        "status": status,
        "exit_code": _int_or_none(meta.get("exit")),
    }


def _project_messages(
    ordered_msgs: list[dict[str, Any]],
    *,
    fork_created_at: int | None,
    reverted: bool,
    delta_id_set: set[str],
    open_assistant_set: set[str],
    open_compaction_set: set[str],
    open_detail_set: set[str],
    is_purged: bool,
) -> dict[str, Any]:
    owned_msgs = [m for m in ordered_msgs if not _is_inherited_fork_message(m, fork_created_at)]
    closing_indices = [i for i, m in enumerate(owned_msgs) if m.get("type") in ("assistant", "idle")]

    notices: list[dict[str, Any]] = []
    by_tool: dict[str, dict[str, Any]] = {}
    by_run: dict[str, dict[str, Any]] = {}
    for m in owned_msgs:
        if m.get("type") == "synthetic":
            notice = _extract_notice(m)
            notices.append(notice)
            if notice["tool_use_id"]:
                by_tool.setdefault(notice["tool_use_id"], notice)
            if notice["run_id"]:
                by_run.setdefault(notice["run_id"], notice)

    calls: list[dict[str, Any]] = []
    turns: list[dict[str, Any]] = []
    tool_calls: list[dict[str, Any]] = []
    idle_events: list[dict[str, Any]] = []
    next_open_assistant: set[str] = set()
    next_open_compaction: set[str] = set()
    next_open_detail: set[str] = set()

    for i, m in enumerate(owned_msgs):
        mid = m["id"]
        typ = m.get("type")
        clock = m.get("time") if isinstance(m.get("time"), dict) else {}
        created = _ms(clock.get("created"))
        new_or_rescan = reverted or (mid in delta_id_set)

        if typ == "assistant":
            if new_or_rescan or mid in open_assistant_set:
                has_later_closer = any(
                    j > i and owned_msgs[j]["id"] != mid for j in closing_indices
                )
                closed = bool(has_later_closer or is_purged)
                model_obj = m.get("model") if isinstance(m.get("model"), dict) else {}
                calls.append(
                    {
                        "kind": "assistant",
                        "id": f"opencode:{mid}",
                        "message_id": mid,
                        "provider": _str_or_none(model_obj.get("providerID")),
                        "model": _str_or_none(model_obj.get("id")),
                        "variant": _str_or_none(model_obj.get("variant")),
                        "tokens": _normalize_tokens(m.get("tokens")),
                        "cost": _num(m.get("cost")),
                        "finish": _str_or_none(m.get("finish")),
                        "error": m.get("error") if isinstance(m.get("error"), dict) else None,
                        "created_at": created,
                        "first_token_at": _ms(clock.get("firstToken")),
                        "streamed_at": _ms(clock.get("streamed")),
                        "completed_at": _ms(clock.get("completed")),
                        "is_final": closed,
                        "is_order_closed": closed,
                    }
                )
                if not closed:
                    next_open_assistant.add(mid)

            if new_or_rescan or mid in open_assistant_set or mid in open_detail_set:
                content = m.get("content") if isinstance(m.get("content"), list) else []
                for idx, part in enumerate(content):
                    if not isinstance(part, dict) or part.get("type") != "tool":
                        continue
                    state = part.get("state") if isinstance(part.get("state"), dict) else {}
                    part_time = part.get("time") if isinstance(part.get("time"), dict) else {}
                    state_time = state.get("time") if isinstance(state.get("time"), dict) else {}
                    meta = state.get("metadata") if isinstance(state.get("metadata"), dict) else {}
                    raw_input = state.get("input")
                    status = _str_or_none(state.get("status"))
                    call_id = _str_or_none(part.get("id")) or _str_or_none(part.get("callID")) or f"{mid}:{idx}"
                    tool_name = _str_or_none(part.get("name")) or _str_or_none(part.get("tool")) or "unknown"
                    started_at = _first_ms(
                        part_time.get("ran"),
                        part_time.get("created"),
                        state_time.get("ran"),
                        state_time.get("created"),
                        clock.get("streamed"),
                        created,
                    )
                    ended_at = (
                        _first_ms(
                            part_time.get("completed"),
                            state_time.get("completed"),
                            clock.get("completed"),
                        )
                        if status in _TERMINAL_TOOL_STATUSES
                        else None
                    )
                    exit_status = {"completed": "ok", "error": "error"}.get(status or "", "unknown")
                    exit_code = _int_or_none(meta.get("exit"))
                    shell_id = _str_or_none(meta.get("shellID"))
                    input_bg = isinstance(raw_input, dict) and bool(
                        raw_input.get("run_in_background") or raw_input.get("background")
                    )
                    background = 1 if (input_bg or shell_id is not None) else 0
                    run_id = shell_id
                    notice = by_tool.get(call_id) or (by_run.get(run_id) if run_id else None)
                    notice_at = notice["at"] if notice is not None else None
                    if notice is not None and background:
                        if notice["exit_code"] is not None:
                            exit_code = notice["exit_code"]
                        nstatus = (notice["status"] or "").lower()
                        if nstatus in ("failed", "error", "killed", "timeout") or (
                            notice["exit_code"] not in (None, 0)
                        ):
                            exit_status = "error"
                        elif nstatus in ("completed", "succeeded"):
                            exit_status = "ok"
                    tc_final = bool(
                        (status in _TERMINAL_TOOL_STATUSES and (background == 0 or notice_at is not None))
                        or is_purged
                    )
                    tool_calls.append(
                        {
                            "call_id": call_id,
                            "message_id": mid,
                            "tool": tool_name,
                            "input": raw_input,
                            "started_at": started_at,
                            "ended_at": ended_at,
                            "status": status,
                            "exit_status": exit_status,
                            "exit_code": exit_code,
                            "background": background,
                            "run_id": run_id,
                            "notice_at": notice_at,
                            "is_final": tc_final,
                        }
                    )
                    if not tc_final:
                        next_open_detail.add(mid)

        elif typ == "compaction":
            if new_or_rescan or mid in open_compaction_set:
                status = m.get("status")
                if status not in _COMPACTION_STATUSES:
                    raise OpenCodeReadError(f"invalid compaction status {status!r} on message {mid!r}")
                closed = bool((status != "running") or is_purged)
                model_obj = (
                    m.get("model")
                    if (status == "completed" and isinstance(m.get("model"), dict))
                    else {}
                )
                calls.append(
                    {
                        "kind": "compaction",
                        "id": f"opencode:{mid}",
                        "message_id": mid,
                        "status": status,
                        "reason": _str_or_none(m.get("reason")),
                        "provider": _str_or_none(model_obj.get("providerID")) if status == "completed" else None,
                        "model": _str_or_none(model_obj.get("id")) if status == "completed" else None,
                        "variant": _str_or_none(model_obj.get("variant")) if status == "completed" else None,
                        "tokens": _normalize_tokens(m.get("tokens")),
                        "cost": _num(m.get("cost")),
                        "error": m.get("error") if isinstance(m.get("error"), dict) else None,
                        "created_at": created,
                        "is_final": closed,
                        "is_order_closed": closed,
                    }
                )
                if not closed:
                    next_open_compaction.add(mid)

        elif typ in ("user", "synthetic"):
            if new_or_rescan or mid in open_detail_set:
                turns.append(
                    {
                        "type": typ,
                        "message_id": mid,
                        "text": m.get("text") if isinstance(m.get("text"), str) else "",
                        "created_at": created,
                        "metadata": m.get("metadata") if isinstance(m.get("metadata"), dict) else None,
                        "is_final": True,
                    }
                )

        elif typ == "shell":
            if new_or_rescan or mid in open_detail_set:
                ended_at = _first_ms(clock.get("completed"), m.get("ended_at"))
                exit_status = _str_or_none(m.get("status")) or _str_or_none(m.get("exit_status"))
                raw_exit = m["exit"] if "exit" in m else m.get("exit_code")
                exit_code = _int_or_none(raw_exit)
                shell_final = bool((ended_at is not None) or is_purged)
                turns.append(
                    {
                        "type": "shell",
                        "message_id": mid,
                        "shell_id": _str_or_none(m.get("shellID")),
                        "command": m.get("command") if isinstance(m.get("command"), str) else "",
                        "started_at": created,
                        "ended_at": ended_at,
                        "exit_status": exit_status,
                        "exit_code": exit_code,
                        "created_at": created,
                        "is_final": shell_final,
                    }
                )
                if not shell_final:
                    next_open_detail.add(mid)

        elif typ == "idle":
            if new_or_rescan or mid in open_detail_set:
                idle_events.append(
                    {
                        "id": mid,
                        "outcome": _str_or_none(m.get("outcome")),
                        "error": m.get("error") if isinstance(m.get("error"), dict) else None,
                        "created_at": created,
                    }
                )

    return {
        "calls": calls,
        "turns": turns,
        "tool_calls": tool_calls,
        "notices": notices,
        "idle_events": idle_events,
        "next_open_assistant_ids": sorted(next_open_assistant),
        "next_open_compaction_ids": sorted(next_open_compaction),
        "next_open_detail_ids": sorted(next_open_detail),
    }


# @beacon[
#   id=opencode_records@read_conversation,
#   slice_labels=opc-v2-reader,opc-usage-store,
#   kind=ast,
#   comment=OpenCode's message route (order=asc on page 1, cursor.next without order thereafter): whole stateless reads with live overlays for views, no saved position and no mid-read EOF restart.,
# ]
def read_conversation(
    session_id: str,
    *,
    request: Transport | None = None,
    limit: int = DEFAULT_PAGE_LIMIT,
) -> dict[str, Any]:
    """Read an OpenCode conversation whole in ascending order with live streaming overlays verbatim."""
    get_fn = request if request is not None else _default_get
    messages, last_cursor, http_calls, _ = _page_messages(
        session_id,
        request=get_fn,
        limit=limit,
        start_cursor=None,
    )
    return {
        "session_id": session_id,
        "messages": messages,
        "last_message_id": messages[-1]["id"] if messages else None,
        "next_cursor": last_cursor,
        "http_calls": http_calls,
    }


# @beacon[
#   id=opencode_records@read_usage_delta,
#   slice_labels=opc-v2-reader,opc-usage-store,
#   kind=ast,
#   comment=Single owner of OpenCode fork-filtered incremental assistant/compaction accounting AND retained turns/tool_calls (incl. background shell.ended) with linearizable post-paging refresh and O(1) fold_anchor_id revert handling.,
# ]
def read_usage_delta(
    session_id: str,
    *,
    mark_message_id: str | None = None,
    mark_cursor_next: str | None = None,
    fold_anchor_id: str | None = None,
    fork_created_at: int | None = None,
    fork_checked: bool = False,
    open_assistant_ids: Iterable[str] = (),
    open_compaction_ids: Iterable[str] = (),
    open_detail_ids: Iterable[str] = (),
    is_purged: bool = False,
    request: Transport | None = None,
    limit: int = DEFAULT_PAGE_LIMIT,
) -> dict[str, Any]:
    """Read an OpenCode session's incremental accounting and retained turn/tool-call delta."""
    _validate_session_and_limit(session_id, limit)
    if mark_message_id is not None:
        if not isinstance(mark_message_id, str) or not mark_message_id:
            raise ValueError("mark_message_id must be a non-empty string")
        if not isinstance(mark_cursor_next, str) or not mark_cursor_next:
            raise ValueError("mark_cursor_next is required when mark_message_id is set")
    if fold_anchor_id is not None and (not isinstance(fold_anchor_id, str) or not fold_anchor_id):
        raise ValueError("fold_anchor_id must be a non-empty string when set")

    open_assistant = _normalize_id_tuple(open_assistant_ids, "open_assistant_ids")
    open_compaction = _normalize_id_tuple(open_compaction_ids, "open_compaction_ids")
    open_detail = _normalize_id_tuple(open_detail_ids, "open_detail_ids")

    get_fn = request if request is not None else _default_get
    encoded_sid = quote(session_id, safe="")
    http_calls = 0

    # Step 0: Check fork boundary once on cold first read (Session.Info.fork and time.created only).
    if not fork_checked:
        session_path = f"/api/session/{encoded_sid}"
        _, session_info, _ = _get_envelope(session_path, get_fn)
        http_calls += 1
        if not isinstance(session_info, dict):
            raise OpenCodeReadError(f"session metadata is not an object on {session_path}")
        if session_info.get("fork"):
            time_obj = session_info.get("time")
            created_ms = _ms(time_obj.get("created")) if isinstance(time_obj, dict) else None
            if created_ms is None:
                raise OpenCodeReadError(f"forked session {session_id!r} missing valid time.created")
            fork_created_at = created_ms
        else:
            fork_created_at = None
        fork_checked = True

    reverted = False
    delta_msgs: list[dict[str, Any]] = []
    page_indices: dict[str, int] = {}
    new_mark_message_id = mark_message_id
    new_mark_cursor_next = mark_cursor_next
    new_fold_anchor_id = fold_anchor_id
    absent_open_ids: list[str] = []
    deep_revert_notice: dict[str, Any] | None = None

    # Step (a): Mark verification and forward paging strictly before any open-row refresh.
    if mark_message_id is not None:
        mark_path = f"/api/session/{encoded_sid}/message/{quote(mark_message_id, safe='')}"
        mark_status, mark_data, _ = _get_envelope(mark_path, get_fn, allow_404=True)
        http_calls += 1
        if mark_status == 404:
            reverted = True
        else:
            _validate_message(mark_data, mark_path)
            delta_msgs, next_cursor, page_calls, page_indices = _page_messages(
                session_id,
                request=get_fn,
                limit=limit,
                start_cursor=mark_cursor_next,
            )
            http_calls += page_calls
            if delta_msgs:
                new_mark_message_id = delta_msgs[-1]["id"]
                new_mark_cursor_next = next_cursor
            else:
                new_mark_message_id = mark_message_id
                new_mark_cursor_next = mark_cursor_next
    else:
        delta_msgs, next_cursor, page_calls, page_indices = _page_messages(
            session_id,
            request=get_fn,
            limit=limit,
            start_cursor=None,
        )
        http_calls += page_calls
        if delta_msgs:
            new_mark_message_id = delta_msgs[-1]["id"]
            new_mark_cursor_next = next_cursor
        else:
            new_mark_message_id = None
            new_mark_cursor_next = None

    # Step (b): Post-paging individual refresh of open rows and earlier-page newly-closed assistants.
    refresh_ids: list[str] = []
    refreshed_by_id: dict[str, dict[str, Any]] = {}
    if not reverted:
        max_closing_page = max(
            (
                page_indices[m["id"]]
                for m in delta_msgs
                if m.get("type") in ("assistant", "idle")
                and not _is_inherited_fork_message(m, fork_created_at)
            ),
            default=-1,
        )
        seen_refresh: set[str] = set()
        for mid in (*open_assistant, *open_compaction, *open_detail):
            if mid not in seen_refresh:
                seen_refresh.add(mid)
                refresh_ids.append(mid)
        for m in delta_msgs:
            mid = m["id"]
            if (
                m.get("type") == "assistant"
                and not _is_inherited_fork_message(m, fork_created_at)
                and page_indices[mid] < max_closing_page
                and mid not in seen_refresh
            ):
                seen_refresh.add(mid)
                refresh_ids.append(mid)

        for mid in refresh_ids:
            msg_path = f"/api/session/{encoded_sid}/message/{quote(mid, safe='')}"
            st, msg_data, _ = _get_envelope(msg_path, get_fn, allow_404=True)
            http_calls += 1
            if st == 404:
                reverted = True
                break
            refreshed_by_id[mid] = _validate_message(msg_data, msg_path)

    # Assemble messages either from the revert rescan or from refreshed prior rows + new delta rows.
    delta_id_set = {m["id"] for m in delta_msgs}
    if reverted:
        live_msgs, live_cursor, rescan_calls, _ = _page_messages(
            session_id,
            request=get_fn,
            limit=limit,
            start_cursor=None,
        )
        http_calls += rescan_calls
        surviving_ids = {m["id"] for m in live_msgs}
        all_prior_open = set(open_assistant) | set(open_compaction) | set(open_detail)
        absent_open_ids = sorted(all_prior_open - surviving_ids)

        if fold_anchor_id is not None and fold_anchor_id not in surviving_ids:
            tail_id = live_msgs[-1]["id"] if live_msgs else None
            new_fold_anchor_id = tail_id
            new_mark_message_id = tail_id
            new_mark_cursor_next = live_cursor if live_msgs else None
            projected_msgs: list[dict[str, Any]] = []
            deep_revert_notice = {
                "key": f"usage-reverted-past-fold:{session_id}:{fold_anchor_id}",
                "session_id": session_id,
                "previous_fold_anchor_id": fold_anchor_id,
                "new_fold_anchor_id": new_fold_anchor_id,
            }
        else:
            if fold_anchor_id is not None:
                anchor_idx = next(i for i, m in enumerate(live_msgs) if m["id"] == fold_anchor_id)
                projected_msgs = live_msgs[anchor_idx + 1 :]
            else:
                projected_msgs = live_msgs
            new_fold_anchor_id = fold_anchor_id
            new_mark_message_id = live_msgs[-1]["id"] if live_msgs else None
            new_mark_cursor_next = live_cursor if live_msgs else None
            deep_revert_notice = None
    else:
        updated_delta_msgs = [refreshed_by_id.get(m["id"], m) for m in delta_msgs]
        prior_entries: list[tuple[int, int, dict[str, Any]]] = []
        for idx, mid in enumerate(refresh_ids):
            if mid not in delta_id_set and mid in refreshed_by_id:
                msg = refreshed_by_id[mid]
                created = _msg_created_ms(msg)
                prior_entries.append((created if created is not None else -1, idx, msg))
        prior_entries.sort(key=lambda item: (item[0], item[1]))
        projected_msgs = [item[2] for item in prior_entries] + updated_delta_msgs

    projected = _project_messages(
        projected_msgs,
        fork_created_at=fork_created_at,
        reverted=reverted,
        delta_id_set=delta_id_set,
        open_assistant_set=set(open_assistant),
        open_compaction_set=set(open_compaction),
        open_detail_set=set(open_detail),
        is_purged=is_purged,
    )

    return {
        "session_id": session_id,
        "fork_checked": fork_checked,
        "fork_created_at": fork_created_at,
        "mark_message_id": new_mark_message_id,
        "mark_cursor_next": new_mark_cursor_next,
        "fold_anchor_id": new_fold_anchor_id,
        "calls": projected["calls"],
        "turns": projected["turns"],
        "tool_calls": projected["tool_calls"],
        "notices": projected["notices"],
        "idle_events": projected["idle_events"],
        "next_open_assistant_ids": projected["next_open_assistant_ids"],
        "next_open_compaction_ids": projected["next_open_compaction_ids"],
        "next_open_detail_ids": projected["next_open_detail_ids"],
        "reverted": reverted,
        "absent_open_ids": absent_open_ids,
        "deep_revert_notice": deep_revert_notice,
        "http_calls": http_calls,
    }
