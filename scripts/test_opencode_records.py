"""Disjoint decoder and protocol tests for scripts/opencode_records.py.

Uses an in-memory fake OpenCode v2.5.1 HTTP server only (zero live server or database touch).
"""
from __future__ import annotations

import ast
import base64
import copy
import json
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, unquote, urlparse

import opencode_records as ocr


def _encode_cursor(msg_id: str, order: str, direction: str) -> str:
    raw = json.dumps({"id": msg_id, "order": order, "direction": direction}).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(token: str) -> dict[str, str] | None:
    try:
        padded = token + "=" * (-len(token) % 4)
        obj = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
    except (ValueError, UnicodeError):
        return None
    if not isinstance(obj, dict):
        return None
    if (
        not isinstance(obj.get("id"), str)
        or obj.get("order") not in ("asc", "desc")
        or obj.get("direction") not in ("previous", "next")
    ):
        return None
    return obj


class FakeOpenCodeServer:
    """In-memory fake mirroring OpenCode v2.5.1 message/session routes and cursor rules."""

    def __init__(
        self,
        session_id: str,
        messages: list[dict[str, Any]],
        *,
        session_info: dict[str, Any] | None = None,
        on_page_served: Callable[[int, str, list[dict[str, Any]]], None] | None = None,
    ) -> None:
        self.session_id = session_id
        self.messages: list[dict[str, Any]] = [copy.deepcopy(m) for m in messages]
        self.session_info: dict[str, Any] = copy.deepcopy(
            session_info or {"id": session_id, "time": {"created": 1000}}
        )
        self.on_page_served = on_page_served
        self.requests: list[str] = []
        self.page_calls = 0

    def __call__(self, path: str) -> tuple[int, Any]:
        self.requests.append(path)
        parsed = urlparse(path)
        parts = [unquote(p) for p in parsed.path.strip("/").split("/") if p]
        qs = parse_qs(parsed.query, keep_blank_values=True)

        if len(parts) == 3 and parts[:2] == ["api", "session"]:
            sid = parts[2]
            if sid != self.session_id:
                return 404, {"_tag": "SessionNotFoundError", "message": f"Session {sid} not found"}
            return 200, {"data": copy.deepcopy(self.session_info)}

        if len(parts) == 4 and parts[:2] == ["api", "session"] and parts[3] == "message":
            sid = parts[2]
            if sid != self.session_id:
                return 404, {"_tag": "SessionNotFoundError", "message": f"Session {sid} not found"}
            return self._handle_messages(path, qs)

        if len(parts) == 5 and parts[:2] == ["api", "session"] and parts[3] == "message":
            sid, mid = parts[2], parts[4]
            if sid != self.session_id:
                return 404, {"_tag": "SessionNotFoundError", "message": f"Session {sid} not found"}
            for msg in self.messages:
                if msg["id"] == mid:
                    return 200, {"data": copy.deepcopy(msg)}
            return 404, {"_tag": "MessageNotFoundError", "message": f"Message {mid} not found"}

        return 404, {"_tag": "NotFound", "message": f"Unknown route {path}"}

    def _handle_messages(self, path: str, qs: dict[str, list[str]]) -> tuple[int, Any]:
        cursor_vals = qs.get("cursor")
        order_vals = qs.get("order")
        if cursor_vals and order_vals is not None:
            return 400, {
                "_tag": "InvalidCursorError",
                "message": "Cursor cannot be combined with order",
            }
        decoded = None
        if cursor_vals:
            decoded = _decode_cursor(cursor_vals[0])
            if decoded is None:
                return 400, {"_tag": "InvalidCursorError", "message": "Invalid cursor"}

        order = decoded["order"] if decoded else (order_vals[0] if order_vals else "desc")
        limit = int(qs["limit"][0]) if qs.get("limit") else 50
        ordered = list(self.messages) if order == "asc" else list(reversed(self.messages))

        if decoded is not None:
            anchor = decoded["id"]
            idx = next((i for i, m in enumerate(ordered) if m["id"] == anchor), None)
            if idx is None:
                sliced: list[dict[str, Any]] = []
            elif decoded["direction"] == "next":
                sliced = ordered[idx + 1 : idx + 1 + limit]
            else:
                start = max(0, idx - limit)
                sliced = ordered[start:idx]
        else:
            sliced = ordered[:limit]

        page = [copy.deepcopy(m) for m in sliced]
        cursor_obj: dict[str, str] = {}
        if page:
            cursor_obj["previous"] = _encode_cursor(page[0]["id"], order, "previous")
            cursor_obj["next"] = _encode_cursor(page[-1]["id"], order, "next")

        self.page_calls += 1
        if self.on_page_served is not None:
            self.on_page_served(self.page_calls, path, page)

        return 200, {"data": page, "cursor": cursor_obj}


def _user(mid: str, text: str, created: int) -> dict[str, Any]:
    return {"id": mid, "type": "user", "text": text, "time": {"created": created}}


def _assistant(
    mid: str,
    created: int,
    *,
    tokens: dict[str, Any] | None = None,
    cost: float | None = None,
    finish: str | None = None,
    content: list[dict[str, Any]] | None = None,
    model: dict[str, Any] | None = None,
    error: dict[str, Any] | None = None,
    streamed: int | None = None,
    completed: int | None = None,
    first_token: int | None = None,
) -> dict[str, Any]:
    clock: dict[str, Any] = {"created": created}
    if first_token is not None:
        clock["firstToken"] = first_token
    if streamed is not None:
        clock["streamed"] = streamed
    if completed is not None:
        clock["completed"] = completed
    msg: dict[str, Any] = {
        "id": mid,
        "type": "assistant",
        "agent": "build",
        "model": model or {"providerID": "openai", "id": "gpt-5.4", "variant": "high"},
        "content": content if content is not None else [],
        "time": clock,
    }
    if tokens is not None:
        msg["tokens"] = tokens
    if cost is not None:
        msg["cost"] = cost
    if finish is not None:
        msg["finish"] = finish
    if error is not None:
        msg["error"] = error
    return msg


def _idle(
    mid: str,
    created: int,
    *,
    outcome: str = "succeeded",
    error: dict[str, Any] | None = None,
) -> dict[str, Any]:
    msg: dict[str, Any] = {
        "id": mid,
        "type": "idle",
        "outcome": outcome,
        "time": {"created": created},
    }
    if error is not None:
        msg["error"] = error
    return msg


def _shell_msg(
    mid: str,
    command: str,
    created: int,
    *,
    shell_id: str = "sh_msg_1",
    status: str = "running",
    exit_code: int | None = None,
    completed: int | None = None,
) -> dict[str, Any]:
    clock: dict[str, Any] = {"created": created}
    if completed is not None:
        clock["completed"] = completed
    msg: dict[str, Any] = {
        "id": mid,
        "type": "shell",
        "shellID": shell_id,
        "command": command,
        "status": status,
        "time": clock,
    }
    if exit_code is not None:
        msg["exit"] = exit_code
    return msg


def _synthetic(
    mid: str,
    text: str,
    created: int,
    *,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    msg: dict[str, Any] = {
        "id": mid,
        "type": "synthetic",
        "text": text,
        "time": {"created": created},
    }
    if metadata is not None:
        msg["metadata"] = metadata
    return msg


def _compaction(
    mid: str,
    created: int,
    *,
    status: str,
    reason: str = "auto",
    model: dict[str, Any] | None = None,
    tokens: dict[str, Any] | None = None,
    cost: float | None = None,
    error: dict[str, Any] | None = None,
) -> dict[str, Any]:
    msg: dict[str, Any] = {
        "id": mid,
        "type": "compaction",
        "status": status,
        "reason": reason,
        "time": {"created": created},
    }
    if status in ("running", "completed"):
        msg["summary"] = "compacted summary"
    if model is not None:
        msg["model"] = model
    if tokens is not None:
        msg["tokens"] = tokens
    if cost is not None:
        msg["cost"] = cost
    if error is not None:
        msg["error"] = error
    return msg


def test_whole_read_message_route_asc_includes_live_overlays() -> None:
    live_overlay_assistant = _assistant(
        "msg_003",
        3000,
        content=[
            {"type": "text", "text": "Streaming partial LiveText output..."},
            {
                "type": "tool",
                "id": "call_live_1",
                "name": "shell",
                "state": {
                    "status": "running",
                    "input": {"command": "pytest -q"},
                    "metadata": {"liveProgress": "3/10 passed"},
                },
                "time": {"created": 3010, "ran": 3020},
            },
        ],
    )
    server = FakeOpenCodeServer(
        "ses_live",
        [
            _user("msg_001", "hello", 1000),
            _assistant("msg_002", 2000, content=[{"type": "text", "text": "hi"}], finish="stop"),
            live_overlay_assistant,
        ],
    )

    out = ocr.read_conversation("ses_live", request=server, limit=2)

    assert out["session_id"] == "ses_live"
    assert [m["id"] for m in out["messages"]] == ["msg_001", "msg_002", "msg_003"]
    assert out["last_message_id"] == "msg_003"
    assert out["next_cursor"] == _encode_cursor("msg_003", "asc", "next")
    assert out["http_calls"] == 2
    assert out["messages"][2]["content"][0]["text"] == "Streaming partial LiveText output..."
    assert out["messages"][2]["content"][1]["state"]["status"] == "running"
    assert out["messages"][2]["content"][1]["state"]["metadata"] == {"liveProgress": "3/10 passed"}
    # Zero per-EOF GET /message/:last_id probe.
    assert all(not r.endswith("/message/msg_003") for r in server.requests)
    assert len(server.requests) == 2


def test_cursor_omits_order_param() -> None:
    msgs = [_user(f"msg_{i:03d}", f"turn {i}", 1000 + i * 100) for i in range(1, 6)]
    server = FakeOpenCodeServer("ses_cur", msgs)

    conv = ocr.read_conversation("ses_cur", request=server, limit=2)
    assert [m["id"] for m in conv["messages"]] == [m["id"] for m in msgs]
    assert len(server.requests) == 3

    # Page 1 has order=asc and no cursor; follow-up pages have cursor and NO order.
    q0 = parse_qs(urlparse(server.requests[0]).query)
    assert q0 == {"order": ["asc"], "limit": ["2"]}
    for req in server.requests[1:]:
        q = parse_qs(urlparse(req).query)
        assert "cursor" in q
        assert "order" not in q
        assert q["limit"] == ["2"]

    # Incremental read_usage_delta also omits order when using mark_cursor_next.
    server.messages.append(_user("msg_006", "turn 6", 2000))
    server.requests.clear()
    delta = ocr.read_usage_delta(
        "ses_cur",
        mark_message_id="msg_005",
        mark_cursor_next=conv["next_cursor"],
        fork_checked=True,
        request=server,
        limit=2,
    )
    assert [t["message_id"] for t in delta["turns"]] == ["msg_006"]
    page_reqs = [r for r in server.requests if "/message?" in r]
    assert len(page_reqs) == 1
    q_inc = parse_qs(urlparse(page_reqs[0]).query)
    assert "cursor" in q_inc
    assert "order" not in q_inc


def test_open_assistant_reread_after_closing_message_linearizable() -> None:
    m1_streaming = _assistant(
        "msg_002",
        2000,
        tokens={"input": 100, "output": 5, "reasoning": 0, "cache": {"read": 0, "write": 0}},
        cost=0.001,
    )
    m2_closer = _idle("msg_003", 3000, outcome="succeeded")

    def mutate_after_page_1(page_num: int, _path: str, _page: list[dict[str, Any]]) -> None:
        if page_num == 1:
            # Between page 1 and page 2, msg_002 finalizes its tokens/cost and msg_003 arrives.
            server.messages[1]["tokens"] = {
                "input": 1200,
                "output": 450,
                "reasoning": 80,
                "cache": {"read": 900, "write": 50},
            }
            server.messages[1]["cost"] = 0.042
            server.messages[1]["finish"] = "stop"
            server.messages[1]["time"]["completed"] = 2900
            server.messages.append(copy.deepcopy(m2_closer))

    server = FakeOpenCodeServer(
        "ses_lin",
        [_user("msg_001", "go", 1000), m1_streaming],
        on_page_served=mutate_after_page_1,
    )

    out = ocr.read_usage_delta("ses_lin", request=server, limit=2)

    assert len(out["calls"]) == 1
    call = out["calls"][0]
    assert call["message_id"] == "msg_002"
    assert call["tokens"] == {
        "input": 1200,
        "output": 450,
        "reasoning": 80,
        "cache_read": 900,
        "cache_write": 50,
    }
    assert call["cost"] == 0.042
    assert call["finish"] == "stop"
    assert call["is_final"] is True
    assert call["is_order_closed"] is True
    assert out["next_open_assistant_ids"] == []

    # Verify strict step-(a)-before-step-(b) order: all paging requests happen before GET /message/msg_002.
    last_page_idx = max(i for i, r in enumerate(server.requests) if "/message?" in r)
    reread_idx = server.requests.index("/api/session/ses_lin/message/msg_002")
    assert reread_idx > last_page_idx


def test_opencode_tool_calls_and_shell_ended_behind_idle_refreshed_and_folded_when_final() -> None:
    tool_assistant = _assistant(
        "msg_002",
        2000,
        tokens={"input": 50, "output": 20, "reasoning": 0, "cache": {"read": 0, "write": 0}},
        cost=0.01,
        finish="tool-calls",
        content=[
            {
                "type": "tool",
                "id": "call_run_1",
                "name": "read",
                "state": {"status": "running", "input": {"path": "a.py"}, "metadata": {}},
                "time": {"created": 2010, "ran": 2015},
            },
            {
                "type": "tool",
                "id": "call_bg_1",
                "name": "shell",
                "state": {
                    "status": "completed",
                    "input": {"command": "make test", "run_in_background": True},
                    "content": [{"type": "text", "text": "started"}],
                    "metadata": {"shellID": "sh_bg_99"},
                },
                "time": {"created": 2020, "ran": 2025, "completed": 2030},
            },
        ],
    )
    open_shell = _shell_msg("msg_003", "sleep 5", 2500, shell_id="sh_direct_1", status="running")
    idle_msg = _idle("msg_004", 3000, outcome="succeeded")

    server = FakeOpenCodeServer(
        "ses_det",
        [_user("msg_001", "run", 1000), tool_assistant, open_shell, idle_msg],
    )

    first = ocr.read_usage_delta("ses_det", request=server)
    assert first["next_open_assistant_ids"] == []
    assert first["next_open_detail_ids"] == ["msg_002", "msg_003"]
    assert all(tc["is_final"] is False for tc in first["tool_calls"])
    shell_turn = next(t for t in first["turns"] if t["type"] == "shell")
    assert shell_turn["is_final"] is False
    assert shell_turn["ended_at"] is None

    # Now behind idle: call_run_1 settles to completed, msg_003 gets session.shell.ended,
    # and synthetic completion notice arrives for background sh_bg_99.
    server.messages[1]["content"][0]["state"] = {
        "status": "completed",
        "input": {"path": "a.py"},
        "content": [{"type": "text", "text": "ok"}],
        "metadata": {},
    }
    server.messages[1]["content"][0]["time"]["completed"] = 3500
    server.messages[2]["status"] = "completed"
    server.messages[2]["exit"] = 0
    server.messages[2]["time"]["completed"] = 3600
    server.messages.append(
        _synthetic(
            "msg_005",
            '<background-result kind="shell" id="sh_bg_99" state="completed">done</background-result>',
            3700,
            metadata={"shellID": "sh_bg_99", "callID": "call_bg_1", "state": "completed", "exit": 0},
        )
    )

    server.requests.clear()
    second = ocr.read_usage_delta(
        "ses_det",
        mark_message_id=first["mark_message_id"],
        mark_cursor_next=first["mark_cursor_next"],
        fork_checked=first["fork_checked"],
        fork_created_at=first["fork_created_at"],
        open_assistant_ids=first["next_open_assistant_ids"],
        open_compaction_ids=first["next_open_compaction_ids"],
        open_detail_ids=first["next_open_detail_ids"],
        request=server,
    )

    assert second["calls"] == []
    assert second["next_open_assistant_ids"] == []
    assert second["next_open_detail_ids"] == []
    by_call = {tc["call_id"]: tc for tc in second["tool_calls"]}
    assert by_call["call_run_1"]["is_final"] is True
    assert by_call["call_run_1"]["ended_at"] == 3500
    assert by_call["call_bg_1"]["background"] == 1
    assert by_call["call_bg_1"]["run_id"] == "sh_bg_99"
    assert by_call["call_bg_1"]["notice_at"] == 3700
    assert by_call["call_bg_1"]["exit_status"] == "ok"
    assert by_call["call_bg_1"]["exit_code"] == 0
    assert by_call["call_bg_1"]["is_final"] is True

    settled_shell = next(t for t in second["turns"] if t["type"] == "shell")
    assert settled_shell["message_id"] == "msg_003"
    assert settled_shell["ended_at"] == 3600
    assert settled_shell["exit_status"] == "completed"
    assert settled_shell["exit_code"] == 0
    assert settled_shell["is_final"] is True

    # Step (a) paging preceded step (b) individual refreshes of msg_002 and msg_003.
    page_idx = next(i for i, r in enumerate(server.requests) if "/message?" in r)
    assert server.requests.index("/api/session/ses_det/message/msg_002") > page_idx
    assert server.requests.index("/api/session/ses_det/message/msg_003") > page_idx


def test_shell_ended_and_stale_settlement_reach_client() -> None:
    server = FakeOpenCodeServer(
        "ses_view",
        [
            _shell_msg("msg_001", "long-cmd", 1000, status="running"),
            _assistant(
                "msg_002",
                2000,
                content=[
                    {
                        "type": "tool",
                        "id": "call_stale",
                        "name": "shell",
                        "state": {"status": "running", "input": {"command": "x"}, "metadata": {}},
                        "time": {"created": 2010},
                    }
                ],
            ),
            _compaction("msg_003", 3000, status="running"),
        ],
    )

    before = ocr.read_conversation("ses_view", request=server)
    assert before["messages"][0]["status"] == "running"
    assert "completed" not in before["messages"][0]["time"]
    assert before["messages"][1]["content"][0]["state"]["status"] == "running"
    assert before["messages"][2]["status"] == "running"

    # Server amends shell ended_at and settles stale tool + compaction in place.
    server.messages[0]["status"] = "completed"
    server.messages[0]["exit"] = 0
    server.messages[0]["time"]["completed"] = 4000
    server.messages[1]["content"][0]["state"] = {
        "status": "error",
        "input": {"command": "x"},
        "error": {"type": "tool.interrupted", "message": "settled on drain"},
    }
    server.messages[2]["status"] = "failed"
    server.messages[2]["error"] = {"type": "compaction.interrupted", "message": "settled on drain"}

    after = ocr.read_conversation("ses_view", request=server)
    assert after["messages"][0]["time"]["completed"] == 4000
    assert after["messages"][0]["exit"] == 0
    assert after["messages"][1]["content"][0]["state"]["status"] == "error"
    assert after["messages"][2]["status"] == "failed"


def test_revert_committed_removes_deleted_messages() -> None:
    server = FakeOpenCodeServer(
        "ses_rev",
        [
            _user("msg_001", "keep", 1000),
            _assistant("msg_002", 2000, finish="stop"),
            _user("msg_003", "drop me", 3000),
            _assistant("msg_004", 4000, finish="stop"),
        ],
    )
    before = ocr.read_conversation("ses_rev", request=server)
    assert [m["id"] for m in before["messages"]] == ["msg_001", "msg_002", "msg_003", "msg_004"]

    # Committed revert drops suffix [msg_003, msg_004].
    server.messages = server.messages[:2]
    after = ocr.read_conversation("ses_rev", request=server)
    assert [m["id"] for m in after["messages"]] == ["msg_001", "msg_002"]
    assert after["last_message_id"] == "msg_002"


def test_fork_skips_inherited_parent_messages() -> None:
    server = FakeOpenCodeServer(
        "ses_fork",
        [
            _user("msg_001", "parent prompt", 1000),
            _assistant("msg_002", 2000, tokens={"input": 500, "output": 100, "cache": {"read": 0, "write": 0}}, cost=0.05),
            _idle("msg_003", 2500),
            _user("msg_004", "child prompt", 5000),
            _assistant("msg_005", 5100, tokens={"input": 80, "output": 30, "cache": {"read": 0, "write": 0}}, cost=0.008),
            _idle("msg_006", 5200),
        ],
        session_info={
            "id": "ses_fork",
            "fork": {"parentID": "ses_parent"},
            "time": {"created": 5000},
        },
    )

    out = ocr.read_usage_delta("ses_fork", request=server)
    assert out["fork_checked"] is True
    assert out["fork_created_at"] == 5000
    assert [c["message_id"] for c in out["calls"]] == ["msg_005"]
    assert [t["message_id"] for t in out["turns"]] == ["msg_004"]
    assert [e["id"] for e in out["idle_events"]] == ["msg_006"]
    assert out["mark_message_id"] == "msg_006"


def test_revert_after_fold_anchor_skips_folded_prefix_and_settles_absent_open_rows() -> None:
    server = FakeOpenCodeServer(
        "ses_fold",
        [
            _user("msg_001", "old folded", 1000),
            _assistant("msg_002", 2000, tokens={"input": 10, "output": 5, "cache": {"read": 0, "write": 0}}, cost=0.001),
            _idle("msg_003", 2500),
            _user("msg_004", "post-fold surviving", 4000),
            _assistant("msg_005", 4100, tokens={"input": 20, "output": 8, "cache": {"read": 0, "write": 0}}, cost=0.002),
            _idle("msg_006", 4200),
            _assistant("msg_007", 5000, tokens={"input": 30, "output": 9, "cache": {"read": 0, "write": 0}}, cost=0.003),
        ],
    )
    first = ocr.read_usage_delta("ses_fold", request=server)
    assert first["next_open_assistant_ids"] == ["msg_007"]

    # Revert drops msg_006 and msg_007 while fold_anchor_id=msg_003 survives.
    server.messages = server.messages[:5]
    out = ocr.read_usage_delta(
        "ses_fold",
        mark_message_id=first["mark_message_id"],
        mark_cursor_next=first["mark_cursor_next"],
        fold_anchor_id="msg_003",
        fork_checked=True,
        open_assistant_ids=["msg_007"],
        open_detail_ids=["msg_007"],
        request=server,
    )

    assert out["reverted"] is True
    assert out["deep_revert_notice"] is None
    assert out["fold_anchor_id"] == "msg_003"
    assert out["mark_message_id"] == "msg_005"
    assert out["absent_open_ids"] == ["msg_007"]
    # Prefix <= msg_003 is skipped completely; only surviving post-fold messages project.
    assert [t["message_id"] for t in out["turns"]] == ["msg_004"]
    assert [c["message_id"] for c in out["calls"]] == ["msg_005"]
    assert out["calls"][0]["is_final"] is False
    assert out["next_open_assistant_ids"] == ["msg_005"]


def test_deep_revert_reanchors_at_live_tail_with_notice_no_halt() -> None:
    server = FakeOpenCodeServer(
        "ses_deep",
        [
            _user("msg_001", "still alive", 1000),
            _assistant("msg_002", 2000, tokens={"input": 10, "output": 5, "cache": {"read": 0, "write": 0}}),
        ],
    )

    # Mark msg_009 and fold_anchor_id msg_005 are both gone (>30-day deep revert).
    out = ocr.read_usage_delta(
        "ses_deep",
        mark_message_id="msg_009",
        mark_cursor_next=_encode_cursor("msg_009", "asc", "next"),
        fold_anchor_id="msg_005",
        fork_checked=True,
        open_assistant_ids=["msg_009"],
        open_compaction_ids=["msg_008"],
        request=server,
    )

    assert out["reverted"] is True
    assert out["calls"] == []
    assert out["turns"] == []
    assert out["tool_calls"] == []
    assert out["notices"] == []
    assert out["idle_events"] == []
    assert out["next_open_assistant_ids"] == []
    assert out["next_open_compaction_ids"] == []
    assert out["next_open_detail_ids"] == []
    assert out["absent_open_ids"] == ["msg_008", "msg_009"]
    assert out["fold_anchor_id"] == "msg_002"
    assert out["mark_message_id"] == "msg_002"
    assert out["mark_cursor_next"] == _encode_cursor("msg_002", "asc", "next")
    assert out["deep_revert_notice"] == {
        "key": "usage-reverted-past-fold:ses_deep:msg_005",
        "session_id": "ses_deep",
        "previous_fold_anchor_id": "msg_005",
        "new_fold_anchor_id": "msg_002",
    }


def test_title_and_generate_usage_not_inferred_from_session_info() -> None:
    # Session.Info reports inflated aggregate tokens/cost (e.g. including out-of-band title/generate).
    server = FakeOpenCodeServer(
        "ses_oob",
        [
            _user("msg_001", "hello", 1000),
            _assistant(
                "msg_002",
                2000,
                tokens={"input": 100, "output": 40, "reasoning": 0, "cache": {"read": 0, "write": 0}},
                cost=0.01,
            ),
            _idle("msg_003", 2500),
        ],
        session_info={
            "id": "ses_oob",
            "time": {"created": 1000},
            "tokens": {"input": 99999, "output": 88888},
            "cost": 99.99,
        },
    )

    out = ocr.read_usage_delta("ses_oob", request=server)
    assert len(out["calls"]) == 1
    assert out["calls"][0]["kind"] == "assistant"
    assert out["calls"][0]["message_id"] == "msg_002"
    assert out["calls"][0]["tokens"]["input"] == 100
    assert out["calls"][0]["tokens"]["output"] == 40
    assert out["calls"][0]["cost"] == 0.01


def test_opencode_quiet_session_costs_two_calls() -> None:
    server = FakeOpenCodeServer(
        "ses_quiet",
        [
            _user("msg_001", "hi", 1000),
            _assistant("msg_002", 2000, tokens={"input": 10, "output": 5, "cache": {"read": 0, "write": 0}}),
            _idle("msg_003", 2500),
        ],
    )
    first = ocr.read_usage_delta("ses_quiet", request=server)
    assert first["next_open_assistant_ids"] == []
    assert first["next_open_compaction_ids"] == []
    assert first["next_open_detail_ids"] == []

    server.requests.clear()
    quiet = ocr.read_usage_delta(
        "ses_quiet",
        mark_message_id=first["mark_message_id"],
        mark_cursor_next=first["mark_cursor_next"],
        fork_checked=first["fork_checked"],
        fork_created_at=first["fork_created_at"],
        request=server,
    )

    assert quiet["http_calls"] == 2
    assert len(server.requests) == 2
    assert server.requests[0] == "/api/session/ses_quiet/message/msg_003"
    assert "/message?cursor=" in server.requests[1]
    assert "order=" not in server.requests[1]
    assert quiet["mark_message_id"] == first["mark_message_id"]
    assert quiet["mark_cursor_next"] == first["mark_cursor_next"]
    assert quiet["calls"] == []
    assert quiet["turns"] == []
    assert quiet["tool_calls"] == []
    assert quiet["reverted"] is False


def test_opencode_compaction_final_when_not_running() -> None:
    auth_error = {"type": "provider.auth", "message": "refresh token invalid"}
    server = FakeOpenCodeServer(
        "ses_comp",
        [
            _compaction("msg_001", 1000, status="running"),
            _compaction(
                "msg_002",
                2000,
                status="completed",
                model={"providerID": "anthropic", "id": "claude-sonnet-4-5", "variant": "default"},
                tokens={"input": 4000, "output": 600, "reasoning": 0, "cache": {"read": 100, "write": 0}},
                cost=0.025,
            ),
            _compaction(
                "msg_003",
                3000,
                status="failed",
                model={"providerID": "anthropic", "id": "should-not-appear"},
                tokens={"input": 500, "output": 0, "reasoning": 0, "cache": {"read": 0, "write": 0}},
                cost=0.002,
                error={"type": "provider.rate_limit", "message": "429"},
            ),
            _assistant("msg_004", 4000, error=auth_error),
            _idle("msg_005", 5000, outcome="failed", error=auth_error),
        ],
    )

    out = ocr.read_usage_delta("ses_comp", request=server)
    by_mid = {c["message_id"]: c for c in out["calls"]}

    assert by_mid["msg_001"]["kind"] == "compaction"
    assert by_mid["msg_001"]["status"] == "running"
    assert by_mid["msg_001"]["model"] is None
    assert by_mid["msg_001"]["is_final"] is False
    assert by_mid["msg_001"]["is_order_closed"] is False
    assert out["next_open_compaction_ids"] == ["msg_001"]

    assert by_mid["msg_002"]["status"] == "completed"
    assert by_mid["msg_002"]["provider"] == "anthropic"
    assert by_mid["msg_002"]["model"] == "claude-sonnet-4-5"
    assert by_mid["msg_002"]["is_final"] is True
    assert by_mid["msg_002"]["is_order_closed"] is True

    assert by_mid["msg_003"]["status"] == "failed"
    assert by_mid["msg_003"]["provider"] is None
    assert by_mid["msg_003"]["model"] is None
    assert by_mid["msg_003"]["is_final"] is True
    assert by_mid["msg_003"]["is_order_closed"] is True

    assert by_mid["msg_004"]["error"] == auth_error
    assert by_mid["msg_004"]["is_final"] is True
    assert out["idle_events"] == [
        {"id": "msg_005", "outcome": "failed", "error": auth_error, "created_at": 5000}
    ]


def test_opencode_read_errors_fail_loudly_by_name() -> None:
    def _expect_fail(fn: Callable[[], Any], needle: str) -> None:
        try:
            fn()
        except ocr.OpenCodeReadError as exc:
            assert exc.code == "opencode_read_failed"
            assert str(exc).startswith("opencode_read_failed: ")
            assert needle in str(exc)
            return
        raise AssertionError(f"Expected OpenCodeReadError containing {needle!r}")

    # HTTP 500
    _expect_fail(
        lambda: ocr.read_conversation("ses_err", request=lambda _p: (500, {"message": "boom"})),
        "HTTP 500",
    )

    # Transport OSError
    def raise_oserror(_path: str) -> tuple[int, Any]:
        raise OSError("connection refused")

    _expect_fail(
        lambda: ocr.read_conversation("ses_err", request=raise_oserror),
        "connection refused",
    )

    # Malformed JSON string on HTTP 200
    _expect_fail(
        lambda: ocr.read_conversation("ses_err", request=lambda _p: (200, "{not valid json")),
        "malformed JSON",
    )

    # Missing "data" envelope
    _expect_fail(
        lambda: ocr.read_conversation("ses_err", request=lambda _p: (200, {"items": []})),
        "missing 'data' envelope",
    )

    # Cursor cycle across pages
    cycle_calls = {"n": 0}

    def cursor_cycle(_path: str) -> tuple[int, Any]:
        cycle_calls["n"] += 1
        mid = f"msg_{cycle_calls['n']:03d}"
        return 200, {"data": [_user(mid, "x", 1000)], "cursor": {"next": "cur_same"}}

    _expect_fail(
        lambda: ocr.read_conversation("ses_err", request=cursor_cycle, limit=1),
        "cursor cycle",
    )

    # Duplicate message ID across pages
    dup_calls = {"n": 0}

    def dup_ids(_path: str) -> tuple[int, Any]:
        dup_calls["n"] += 1
        return 200, {
            "data": [_user("msg_dup", "x", 1000)],
            "cursor": {"next": f"cur_{dup_calls['n']}"},
        }

    _expect_fail(
        lambda: ocr.read_conversation("ses_err", request=dup_ids, limit=1),
        "duplicate message id",
    )


def test_opencode_records_purity_ast() -> None:
    src_path = Path(ocr.__file__).resolve()
    source = src_path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(src_path))

    # Zero forbidden imports (sqlite3, engine.room, time).
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    assert "sqlite3" not in imported
    assert "time" not in imported
    assert not any(name == "engine.room" or name.startswith("engine.") for name in imported)

    # Zero timeout= keyword arguments, zero sleep calls, zero bare excepts, zero ImportError catches.
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            for kw in node.keywords:
                assert kw.arg != "timeout", f"forbidden timeout= kwarg at line {node.lineno}"
            if isinstance(node.func, ast.Attribute) and node.func.attr == "sleep":
                raise AssertionError(f"forbidden .sleep() call at line {node.lineno}")
        elif isinstance(node, ast.FunctionDef):
            arg_names = [a.arg for a in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs)]
            assert "timeout" not in arg_names, f"forbidden timeout param in {node.name}"
        elif isinstance(node, ast.ExceptHandler):
            assert node.type is not None, f"forbidden bare except at line {node.lineno}"
            handler_names = {
                n.id for n in ast.walk(node.type) if isinstance(n, ast.Name)
            }
            assert "ImportError" not in handler_names, f"forbidden except ImportError at line {node.lineno}"

    # Zero forbidden strings/identifiers in module source.
    forbidden_tokens = (
        "Room",
        "opencode.db",
        "host.sqlite3",
        "/experimental/session",
        "/api/session/active",
        "record" + "_kind",
        "reverted_past_fold_anchor",
        "conversation_reverted_mid_read",
        "reset-mark",
        "folded_rows",
    )
    for token in forbidden_tokens:
        assert token not in source, f"forbidden token {token!r} found in {src_path.name}"
