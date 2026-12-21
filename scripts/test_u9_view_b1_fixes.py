"""Focused regression tests for Unit 9 Category B1 view fixes (B1-NEW-1 & B1-NEW-2).

Offline only: uses private tmp_path ledgers and injected session/Room/Workflowy doubles
with zero live store, live cuts.jsonl, or live Workflowy/OpenCode I/O.
"""
from __future__ import annotations

import ast
import asyncio
from copy import deepcopy
import json
from pathlib import Path
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import oc_archive_cut
import oc_client
import oc_view_answer
import oc_view_now
import oc_view_reports
import oc_view_story
import opencode_records


def _uid(n: int) -> str:
    return f"00000000-0000-4000-8000-{n:012d}"


class _ScryWF:
    """Minimal Workflowy double answering node.scry and anchor.dock.peek offline."""

    def __init__(self, docks: dict[str, dict], *, root_scry: dict | None = None) -> None:
        self._docks = docks
        self._root_scry = root_scry
        self.calls: list[tuple[str, str, dict]] = []

    async def call(self, family: str, verb: str, params: dict) -> str:
        self.calls.append((family, verb, dict(params)))
        if (family, verb) == ("node", "scry"):
            handle = params["root_handle"]
            if handle in self._docks:
                return json.dumps(self._docks[handle])
            if self._root_scry is not None and handle == self._root_scry.get("_handle"):
                payload = {k: v for k, v in self._root_scry.items() if k != "_handle"}
                return json.dumps(payload)
            raise RuntimeError(f"scry unavailable for {handle}")
        if (family, verb) == ("anchor", "dock.peek"):
            return json.dumps({"rows": [], "count": 0})
        raise AssertionError(f"unexpected Workflowy call: {family}.{verb} {params}")


class _MinimalRoom:
    """Minimal in-memory Room double for gather_program."""

    def __init__(self, program_id: str) -> None:
        self._program_id = program_id
        self.store = self

    def close(self) -> None:
        return None

    def program(self, handle: str, *, live: bool = True) -> dict:
        del live
        assert handle == self._program_id
        return {
            "ok": True,
            "data": {
                "id": handle,
                "kind": "full",
                "lifecycle": "open",
                "shows": "running",
                "title": "Test Program",
            },
        }

    def program_kind(self, handle: str) -> dict:
        assert handle == self._program_id
        return {"ok": True, "data": {"program": handle, "kind": "full"}}

    def seat(self, seat_name: str) -> dict:
        return {"ok": True, "data": {"seat": seat_name, "status": "no_holder", "holder": None}}

    def seat_latest_number(self, seat_name: str) -> dict:
        return {"ok": True, "data": {"seat": seat_name, "seat_number": None}}

    def reports(self, *, program=None, home_program=None, limit: int = 200, cursor=None) -> dict:
        del program, home_program, limit, cursor
        return {"ok": True, "items": [], "has_more": False}

    # [ap:40QKKD] rev 5 §2.2: Room.open_sessions deleted and replaced by Room.running_sessions.
    def running_sessions(self, *, engine=None, role=None, program=None, socket=None) -> dict:
        del engine, role, program, socket
        return {"ok": True, "items": [], "has_more": False}


def _dock_scry_payload(dock_num: int, ap: str, title: str, *, archived: bool = True, children: list[dict] | None = None) -> dict:
    payload: dict = {
        "root": {
            "id": _uid(dock_num),
            "name": f"[ap:{ap}] {title}",
            "note": "Earlier record container.",
            "parent_id": None,
        },
        "children": children or [],
        "node_count": 1 + len(children or []),
        "export_root_children_status": "complete",
    }
    if archived:
        payload["archive_warning"] = "⚠️ ARCHIVED NODE"
    return payload


# ---------------------------------------------------------------------------
# B1-NEW-1 · oc_view_story._cut_ledger_earlier_records (strict fail-closed)
# ---------------------------------------------------------------------------


def test_b1_new_1_no_inspect_ledger_or_second_jsonl_parser() -> None:
    src = (SCRIPTS / "oc_view_story.py").read_text(encoding="utf-8")
    assert "inspect_ledger" not in src

    tree = ast.parse(src)
    fn = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "_cut_ledger_earlier_records"
    )
    imported_names = {
        alias.name
        for node in ast.walk(fn)
        if isinstance(node, ast.ImportFrom) and node.module == "oc_archive_cut"
        for alias in node.names
    }
    assert imported_names == {"LedgerMalformedError", "LedgerTornTailError", "ledger_read"}

    called_attrs = {
        node.func.attr
        for node in ast.walk(fn)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    called_names = {
        node.func.id
        for node in ast.walk(fn)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert "inspect_ledger" not in called_names
    assert "open" not in called_names
    assert "read_bytes" not in called_attrs
    assert "read_text" not in called_attrs
    assert "loads" not in called_attrs


def test_b1_new_1_cut_ledger_normal_cut_repair_delete_and_delete_attested(tmp_path: Path) -> None:
    ledger = tmp_path / "cuts.jsonl"
    root_row = {"id": _uid(1), "ap_id": "[ap:PROG01]"}
    dock1_id = _uid(901)
    dock2_id = _uid(902)

    oc_archive_cut.ledger_append(
        {"event": "cut", "program": "[ap:OTHER1]", "root": _uid(77), "dock": _uid(999)},
        path=ledger,
    )
    oc_archive_cut.ledger_append(
        {"event": "cut", "program": "[ap:PROG01]", "root": root_row["id"], "dock": dock1_id},
        path=ledger,
    )
    oc_archive_cut.ledger_append(
        {"event": "cut", "program": "[ap:PROG01]", "root": "", "dock": "[ap:DOCK02]"},
        path=ledger,
    )
    oc_archive_cut.ledger_append(
        {"event": "repair", "program": "[ap:PROG01]", "reason": "truncated 1 torn tail line"},
        path=ledger,
    )
    oc_archive_cut.ledger_append(
        {"event": "delete", "program": "[ap:PROG01]", "dock": dock1_id, "archive": "cut-001.json"},
        path=ledger,
    )
    oc_archive_cut.ledger_append(
        {
            "event": "delete-attested",
            "program": "[ap:PROG01]",
            "dock": "[ap:DOCK02]",
            "archive_file": "cut-002.json",
        },
        path=ledger,
    )

    child = {
        "id": _uid(921),
        "name": "[ap:DEC921] ⚖️ DECISION · Earlier ruling #prog-decision",
        "note": "Locked decision.",
        "parent_id": dock2_id,
        "children": [],
        "children_status": "complete",
    }
    wf = _ScryWF(
        {
            dock1_id: _dock_scry_payload(901, "DOCK01", "📦 Program · earlier record, cut at -001", archived=True),
            "[ap:DOCK02]": _dock_scry_payload(
                902, "DOCK02", "📦 Program · earlier record, cut at -002", archived=False, children=[child]
            ),
        }
    )

    rows, records, notes, missing = asyncio.run(
        oc_view_story._cut_ledger_earlier_records(wf, root_row, ledger_path=ledger)
    )
    assert missing == []
    assert len(records) == 2
    assert records[0]["dock"] == dock1_id
    assert records[0]["handle"] == "[ap:DOCK01]"
    assert records[0]["archiveFile"] == "cut-001.json"
    assert records[0]["archived"] is True
    assert records[1]["dock"] == dock2_id
    assert records[1]["handle"] == "[ap:DOCK02]"
    assert records[1]["archiveFile"] == "cut-002.json"
    assert records[1]["archived"] is False
    assert records[1]["nodes"] == 2
    assert len(rows) == 3
    assert any(r["id"] == dock1_id and r.get("archived") is True for r in rows)
    assert any(r["id"] == _uid(921) and r["earlier_record"]["archiveFile"] == "cut-002.json" for r in rows)
    assert any("repair" in n and "truncated 1 torn tail line" in n for n in notes)
    assert [params["root_handle"] for _, _, params in wf.calls] == [dock1_id, "[ap:DOCK02]"]


def test_b1_new_1_cut_ledger_fail_closed_on_malformed_and_torn_tail(tmp_path: Path) -> None:
    root_row = {"id": _uid(1), "ap_id": "[ap:PROG01]"}
    valid_cut = json.dumps({"event": "cut", "program": "[ap:PROG01]", "root": root_row["id"], "dock": _uid(901)})

    # 1) Malformed line after a valid cut must fail closed (zero cuts admitted, zero scrys, loud notes & missing).
    malformed = tmp_path / "cuts-malformed.jsonl"
    malformed.write_text(valid_cut + "\nnot-valid-json\n", encoding="utf-8")
    wf_mal = _ScryWF({_uid(901): _dock_scry_payload(901, "DOCK01", "📦 Earlier")})
    rows_m, records_m, notes_m, missing_m = asyncio.run(
        oc_view_story._cut_ledger_earlier_records(wf_mal, root_row, ledger_path=malformed)
    )
    assert rows_m == []
    assert records_m == []
    assert wf_mal.calls == []
    assert any("ledger_malformed" in n for n in notes_m)
    assert len(missing_m) == 1
    assert missing_m[0]["class"] == "earlier record"
    assert missing_m[0]["pending"] is True
    assert "ledger_malformed" in missing_m[0]["reason"]

    # 2) Torn tail without trailing newline after a valid cut must also fail closed loudly.
    torn = tmp_path / "cuts-torn.jsonl"
    torn.write_text(valid_cut + '\n{"event":"cut","program":"[ap:PROG01]"', encoding="utf-8")
    wf_torn = _ScryWF({_uid(901): _dock_scry_payload(901, "DOCK01", "📦 Earlier")})
    rows_t, records_t, notes_t, missing_t = asyncio.run(
        oc_view_story._cut_ledger_earlier_records(wf_torn, root_row, ledger_path=torn)
    )
    assert rows_t == []
    assert records_t == []
    assert wf_torn.calls == []
    assert any("ledger_torn_tail" in n for n in notes_t)
    assert len(missing_t) == 1
    assert missing_t[0]["class"] == "earlier record"
    assert missing_t[0]["pending"] is True
    assert "ledger_torn_tail" in missing_t[0]["reason"]


def test_b1_new_1_gather_program_earlier_records_end_to_end(tmp_path: Path, monkeypatch) -> None:
    ledger = tmp_path / "cuts.jsonl"
    monkeypatch.setattr(oc_archive_cut, "DEFAULT_LEDGER_PATH", ledger)

    root_scry = {
        "_handle": "[ap:PROG01]",
        "root": {
            "id": _uid(1),
            "name": "[ap:PROG01] PROGRAM · Test #prog-root",
            "note": "Program root.",
            "parent_id": None,
        },
        "children": [],
        "node_count": 1,
        "export_root_children_status": "complete",
    }
    dock1_id = _uid(901)
    dec_node = {
        "id": _uid(911),
        "name": "[ap:DEC911] ⚖️ DECISION · Cut decision #prog-decision",
        "note": "Preserved archived decision.",
        "parent_id": dock1_id,
        "children": [],
        "children_status": "complete",
    }
    docks = {
        dock1_id: _dock_scry_payload(
            901, "DOCK01", "📦 Test · earlier record, cut at -004", archived=True, children=[dec_node]
        ),
    }

    oc_archive_cut.ledger_append(
        {"event": "cut", "program": "[ap:PROG01]", "root": _uid(1), "dock": dock1_id},
        path=ledger,
    )
    oc_archive_cut.ledger_append(
        {"event": "repair", "program": "[ap:PROG01]", "detail": "cleaned torn tail"},
        path=ledger,
    )
    oc_archive_cut.ledger_append(
        {"event": "delete-attested", "program": "[ap:PROG01]", "dock": dock1_id, "archive": "cut-004.json"},
        path=ledger,
    )

    result_ok = asyncio.run(
        oc_view_story.gather_program(
            "[ap:PROG01]",
            wf=_ScryWF(docks, root_scry=root_scry),
            room=_MinimalRoom("[ap:PROG01]"),
            earlier_records=True,
            current={"text": "", "messages": [], "errors": []},
        )
    )
    assert len(result_ok["earlierRecords"]) == 1
    assert result_ok["earlierRecords"][0]["archiveFile"] == "cut-004.json"
    assert result_ok["coverage"]["status"] == "complete"
    assert any(item["id"] == _uid(911) for item in result_ok["items"])
    assert any("cleaned torn tail" in q for q in result_ok["qualifications"])

    # Corrupt ledger -> gather_program fails closed on cuts and marks coverage partial loudly.
    ledger.write_text(ledger.read_text(encoding="utf-8") + "{bad json\n", encoding="utf-8")
    result_bad = asyncio.run(
        oc_view_story.gather_program(
            "[ap:PROG01]",
            wf=_ScryWF(docks, root_scry=root_scry),
            room=_MinimalRoom("[ap:PROG01]"),
            earlier_records=True,
            current={"text": "", "messages": [], "errors": []},
        )
    )
    assert result_bad["earlierRecords"] == []
    assert result_bad["coverage"]["status"] == "partial"
    assert any("ledger_malformed" in q for q in result_bad["qualifications"])
    assert any("ledger_malformed" in m["reason"] for m in result_bad["coverage"]["missing"])


# ---------------------------------------------------------------------------
# B1-NEW-2 · oc_view_reports._opencode_messages_for_view (zero data loss)
# ---------------------------------------------------------------------------


def test_b1_new_2_opencode_v2_flat_messages_preserved_verbatim() -> None:
    raw = [
        {
            "id": "m_user",
            "type": "user",
            "time": {"created": 1_796_700_000_000},
            "text": "Assess Unit 9 view fixes.",
            "origin": "steer",
            "metadata": {"source": "oc_steer"},
        },
        {
            "id": "m_step",
            "type": "assistant",
            "time": {"created": 1_796_700_010_000, "completed": 1_796_700_012_000},
            "finish": "tool-calls",
            "content": [
                {"type": "text", "text": "Checking files now."},
                {
                    "type": "tool",
                    "id": "call_read_1",
                    "name": "bash",
                    "state": {
                        "status": "completed",
                        "input": {"command": "pytest -q"},
                        "content": [{"type": "text", "text": "1 passed"}],
                        "metadata": {"exit": 0},
                    },
                },
            ],
            "tokens": {"input": 120, "output": 45, "reasoning": 5, "cache": {"read": 30, "write": 10}},
            "model": {"providerID": "openai", "id": "gpt-6.1-sol", "variant": "medium"},
            "cost": 0.015,
            "agent": "quick-sol61-medium",
            "metadata": {"step": 1},
        },
        {
            "id": "m_syn",
            "type": "synthetic",
            "time": {"created": 1_796_700_015_000},
            "payload": {"text": "background task finished"},
        },
        {
            "id": "m_sh",
            "type": "shell",
            "time": {"created": 1_796_700_016_000},
            "command": "echo ok",
            "output": {"output": "ok"},
        },
        {
            "id": "m_cmp",
            "type": "compaction",
            "time": {"created": 1_796_700_017_000},
            "summary": "Compacted prior context.",
            "tokens": {"input": 10, "output": 4, "cache": {"read": 0, "write": 0}},
            "model": {"providerID": "openai", "id": "gpt-6.1-sol"},
        },
        {
            "id": "m_final",
            "type": "assistant",
            "time": {"created": 1_796_700_020_000, "completed": 1_796_700_021_000},
            "finish": "stop",
            "content": [{"type": "text", "text": "Both bugs fixed and verified."}],
            "tokens": {"input": 200, "output": 60, "reasoning": 0, "cache": {"read": 50, "write": 0}},
            "model": {"providerID": "openai", "id": "gpt-6.1-sol", "variant": "medium"},
        },
        {
            "id": "m_idle",
            "type": "idle",
            "time": {"created": 1_796_700_022_000},
            "outcome": "completed",
        },
    ]
    snapshot = deepcopy(raw)
    projected = oc_view_reports._opencode_messages_for_view(raw)

    # Caller's input dicts must never be mutated.
    assert raw == snapshot
    assert len(projected) == len(raw)

    # Every top-level v2 field is preserved verbatim alongside info/parts compatibility keys.
    u, step, syn, sh, cmp_m, final, idle = projected
    assert u["id"] == "m_user"
    assert u["text"] == "Assess Unit 9 view fixes."
    assert u["origin"] == "steer"
    assert u["metadata"] == {"source": "oc_steer"}
    assert u["info"]["id"] == "m_user" and u["info"]["role"] == "user"
    assert oc_client.msg_text(u) == "Assess Unit 9 view fixes."

    assert step["id"] == "m_step"
    assert step["content"] == raw[1]["content"]
    assert step["parts"] == raw[1]["content"]
    assert step["tokens"] == raw[1]["tokens"]
    assert step["model"] == raw[1]["model"]
    assert step["cost"] == 0.015
    assert step["agent"] == "quick-sol61-medium"
    assert step["metadata"] == {"step": 1}
    assert step["finish"] == "tool-calls"
    assert oc_client.msg_text(step) == "Checking files now."
    tools = oc_client.msg_tools(step)
    assert len(tools) == 1
    assert tools[0]["id"] == "call_read_1"
    assert tools[0]["name"] == "bash"
    assert tools[0]["status"] == "completed"
    assert tools[0]["input"] == {"command": "pytest -q"}
    assert tools[0]["output"] == "1 passed"
    assert oc_client.msg_tokens(step) == {"input": 120, "output": 45, "reasoning": 5, "cache": {"read": 30, "write": 10}}

    assert syn["payload"] == {"text": "background task finished"}
    assert oc_client.msg_text(syn) == "background task finished"

    assert sh["command"] == "echo ok" and sh["output"] == {"output": "ok"}
    assert oc_client.msg_text(sh) == "$ echo ok\nok"

    assert cmp_m["summary"] == "Compacted prior context."
    assert oc_client.msg_text(cmp_m) == "Compacted prior context."

    assert idle["outcome"] == "completed"

    # Downstream story / reports / answer consumers read exact ids, text, rounds, handoff, and usage.
    story_step = oc_view_story._message(step, "ses_oc1", number=2)
    story_final = oc_view_story._message(final, "ses_oc1", number=2)
    assert story_step is not None and story_step["id"] == "m_step" and story_step["text"] == "Checking files now."
    assert story_final is not None and story_final["id"] == "m_final" and story_final["text"] == "Both bugs fixed and verified."

    groups = oc_view_reports.rounds(projected)
    assert len(groups) == 1
    assert groups[0]["opener"] == 0
    assert groups[0]["closed"] is True

    turn = oc_view_reports.handoff_turn(projected, 1_796_700_025_000)
    assert turn.error is None
    assert turn.final == "Both bugs fixed and verified."

    usage = oc_view_answer.seat_usage(projected)
    assert usage["modelCalls"] == 2
    assert usage["toolCalls"] == 1
    assert usage["usage"] == {"input": 320, "cacheRead": 80, "cacheWrite": 10, "output": 110}
    assert usage["peakInputTokens"] == 250

    # Idempotence: re-projecting already-projected messages is a lossless no-op.
    assert oc_view_reports._opencode_messages_for_view(projected) == projected


def test_b1_new_2_wrapped_info_parts_messages_work_seamlessly() -> None:
    wrapped = [
        {
            "info": {
                "id": "w_user",
                "role": "user",
                "time": {"created": 1_796_700_100_000},
            },
            "parts": [{"type": "text", "text": "Wrapped prompt text."}],
        },
        {
            "info": {
                "id": "w_asst",
                "role": "assistant",
                "time": {"created": 1_796_700_110_000, "completed": 1_796_700_115_000},
                "finish": "stop",
                "tokens": {"input": 80, "output": 20, "reasoning": 0, "cache": {"read": 15, "write": 5}},
                "model": {"providerID": "openai", "id": "gpt-6.1-sol"},
            },
            "parts": [
                {"type": "text", "text": "Wrapped assistant reply."},
                {
                    "type": "tool",
                    "id": "call_w1",
                    "name": "read",
                    "state": {
                        "status": "completed",
                        "input": {"path": "scripts/oc_view_reports.py"},
                        "content": [{"type": "text", "text": "source"}],
                    },
                },
            ],
        },
    ]
    snapshot = deepcopy(wrapped)
    projected = oc_view_reports._opencode_messages_for_view(wrapped)

    assert wrapped == snapshot
    u, a = projected
    assert u["info"] == wrapped[0]["info"]
    assert u["parts"] == wrapped[0]["parts"]
    assert u["id"] == "w_user"
    assert oc_client.msg_type(u) == "user"
    assert oc_client.msg_text(u) == "Wrapped prompt text."
    assert oc_client.msg_created(u) == 1_796_700_100_000

    assert a["info"] == wrapped[1]["info"]
    assert a["parts"] == wrapped[1]["parts"]
    assert a["id"] == "w_asst"
    assert oc_client.msg_type(a) == "assistant"
    assert oc_client.msg_text(a) == "Wrapped assistant reply."
    assert len(oc_client.msg_tools(a)) == 1
    assert oc_client.msg_tools(a)[0]["id"] == "call_w1"
    assert oc_client.msg_tokens(a) == {"input": 80, "output": 20, "reasoning": 0, "cache": {"read": 15, "write": 5}}
    assert a["model"] == {"providerID": "openai", "id": "gpt-6.1-sol"}

    story_msg = oc_view_story._message(a, "ses_wrapped", number=1)
    assert story_msg is not None
    assert story_msg["id"] == "w_asst"
    assert story_msg["text"] == "Wrapped assistant reply."

    turn = oc_view_reports.handoff_turn(projected, 1_796_700_120_000)
    assert turn.error is None
    assert turn.final == "Wrapped assistant reply."

    usage = oc_view_answer.seat_usage(projected)
    assert usage["modelCalls"] == 1
    assert usage["toolCalls"] == 1
    assert usage["usage"] == {"input": 80, "cacheRead": 15, "cacheWrite": 5, "output": 20}


def test_b1_new_2_report_messages_story_now_and_answer_end_to_end(monkeypatch) -> None:
    now_s = 1_796_710_000
    history = [
        {
            "id": "older",
            "type": "assistant",
            "finish": "stop",
            "time": {"created": (now_s - 20_000) * 1000},
            "content": [{"type": "text", "text": "An earlier round's reply."}],
        },
        {
            "id": "ask",
            "type": "user",
            "time": {"created": (now_s - 9_000) * 1000},
            "text": "Assess U57.",
        },
        {
            "id": "substance",
            "type": "assistant",
            "finish": "tool-calls",
            "time": {"created": (now_s - 5_000) * 1000},
            "content": [
                {"type": "text", "text": "THE SUBSTANCE, written beside a tool call."},
                {
                    "type": "tool",
                    "id": "call_s1",
                    "name": "bash",
                    "state": {"status": "completed", "input": {"command": "echo hi"}, "content": [{"type": "text", "text": "hi"}]},
                },
            ],
            "tokens": {"input": 50, "output": 10, "reasoning": 0, "cache": {"read": 0, "write": 0}},
        },
        {
            "id": "shell_done",
            "type": "synthetic",
            "time": {"created": (now_s - 4_000) * 1000},
            "text": "<shell state=completed>",
        },
        {
            "id": "final",
            "type": "assistant",
            "finish": "stop",
            "time": {"created": (now_s - 100) * 1000, "completed": (now_s - 90) * 1000},
            "content": [{"type": "text", "text": "Done; see above."}],
            "tokens": {"input": 60, "output": 15, "reasoning": 0, "cache": {"read": 20, "write": 0}},
        },
    ]
    monkeypatch.setattr(
        opencode_records,
        "read_conversation",
        lambda sid, **kw: {"session_id": sid, "messages": deepcopy(history)},
    )
    sess = {"id": "ses_oc_e2e", "engine": "opencode"}

    # 1) report_messages preserves every v2 message field.
    reported = oc_view_reports.report_messages("ses_oc_e2e", session=sess)
    assert [m["id"] for m in reported] == ["older", "ask", "substance", "shell_done", "final"]
    assert oc_client.msg_text(reported[2]) == "THE SUBSTANCE, written beside a tool call."
    assert len(oc_client.msg_tools(reported[2])) == 1

    # 2) oc_view_story._native_messages finds spanning round start and keeps message ids.
    hour_msgs = oc_view_story._native_messages("ses_oc_e2e", since=now_s - 3600, session=sess)
    assert [m["id"] for m in hour_msgs] == ["ask", "substance", "shell_done", "final"]

    # 3) oc_view_story.recent_messages emits substance + final without earlier round.
    recent = oc_view_story.recent_messages(
        {},
        registry=[{"number": 2, "opencode_session_id": "ses_oc_e2e"}],
        now=now_s,
        read_messages=lambda sid, since=None: oc_view_story._native_messages(sid, since=since, session=sess),
    )
    assert [m["id"] for m in recent["messages"]] == ["substance", "final"]
    assert not recent["errors"]
    assert "An earlier round's reply." not in recent["text"]

    # 4) oc_view_now.newest_messages reads assistant text and tool calls cleanly.
    newest = oc_view_now.newest_messages("ses_oc_e2e", types=None, session=sess)
    assert newest[0]["id"] == "final"
    assert oc_client.msg_text(newest[0]) == "Done; see above."
    substance_row = next(m for m in newest if m["id"] == "substance")
    assert oc_client.msg_tools(substance_row)[0]["name"] == "bash"

    # 5) oc_view_answer.read_conversation + seat_usage + _seconds work end-to-end.
    ans_msgs = oc_view_answer.read_conversation("ses_oc_e2e", session=sess)
    usage = oc_view_answer.seat_usage(ans_msgs)
    assert usage["modelCalls"] == 3
    assert usage["toolCalls"] == 1
    assert usage["usage"]["input"] == 110
    assert usage["usage"]["cacheRead"] == 20
    assert usage["usage"]["output"] == 25
    assert oc_view_answer._seconds(ans_msgs, "ask", 0.0) == pytest.approx(8910.0)
