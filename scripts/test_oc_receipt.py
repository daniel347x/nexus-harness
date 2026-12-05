"""Table tests for the shared Contract C (§3) command receipt writer and reader."""
from __future__ import annotations

import io
import json
import logging
import subprocess
import sys
from pathlib import Path

import pytest

import oc_receipt


def test_default_receipt_has_exact_15_fields_and_compact_single_line():
    rec = oc_receipt.build_receipt("ok")
    assert tuple(rec.keys()) == oc_receipt.FIELDS
    assert len(rec) == 15
    assert rec == {
        "receipt": 1,
        "outcome": "ok",
        "session": None,
        "socket": None,
        "agent": None,
        "root": None,
        "row": None,
        "allocation": None,
        "ignited": None,
        "bound": None,
        "predecessor": None,
        "report": None,
        "tools": None,
        "checks_failed": None,
        "error": None,
    }
    line = oc_receipt.format_receipt(rec)
    assert "\n" not in line
    assert line == (
        '{"receipt":1,"outcome":"ok","session":null,"socket":null,"agent":null,'
        '"root":null,"row":null,"allocation":null,"ignited":null,"bound":null,'
        '"predecessor":null,"report":null,"tools":null,"checks_failed":null,"error":null}'
    )


@pytest.mark.parametrize("outcome", sorted(oc_receipt.OUTCOMES))
def test_all_six_contract_outcomes_roundtrip(outcome):
    rec = oc_receipt.build_receipt(outcome)
    decoded = oc_receipt.read_receipt("progress line 1\nprogress line 2\n" + oc_receipt.format_receipt(rec) + "\n\n")
    assert decoded == rec


@pytest.mark.parametrize("label, kwargs", [
    ("seat_created", dict(outcome="ok", session="cc-11111111-2222-3333-4444-555555555555",
                          socket="[ap:SOCK01]", agent="quick-opus55-high", root="[ap:PROG01]",
                          allocation="created", ignited=True)),
    ("launch_bound", dict(outcome="ok", session="ses_abc123", agent="conductor", root="[ap:PROG01]",
                          row=3, allocation="adopted", ignited=True, bound=True,
                          predecessor={"row": 2, "session": "ses_prev"})),
    ("dry_run_self_resume", dict(outcome="dry_run", agent="conductor", root="[ap:PROG01]", row=4,
                                 predecessor={"row": 3, "session": "cc-aaa"})),
    ("html_report", dict(outcome="ok", root="[ap:PROG01]", socket="[ap:RPT123]",
                         report={"id": "[ap:RPT123]", "folder": "/abs/report/dir",
                                 "start": ["bash", "/abs/oc_seat.sh", "quick", "--socket", "[ap:RPT123]"]})),
    ("archive_report", dict(outcome="ok", report={"path": "/abs/daily-20261205T190000Z.json"})),
    ("peek_empty_tools", dict(outcome="ok", session="ses_abc123", tools=[])),
    ("peek_active_tools", dict(outcome="ok", session="ses_abc123",
                               tools=[{"name": "shell", "state": "running"}, {"name": "read", "state": "completed"}])),
    ("upgrade_failed", dict(outcome="failed", checks_failed=3,
                            error={"code": "operation_failed", "message": "3 checks failed"})),
    ("restart_not_run", dict(outcome="not_run",
                             error={"code": "operation_failed", "message": "lock held"})),
    ("restart_degraded", dict(outcome="degraded")),
    ("service_error_extra", dict(outcome="failed",
                                 error={"code": "seat_cap", "message": "cap full", "extra": {"sessions": ["cc-1"]}})),
])
def test_valid_receipt_table(label, kwargs):
    rec = oc_receipt.build_receipt(**kwargs)
    prefix = f"human header for {label}\nsecond line\n"
    wire = prefix + oc_receipt.format_receipt(rec) + "\n"
    body, decoded = oc_receipt.split_receipt(wire)
    assert body == prefix
    assert decoded == rec
    assert oc_receipt.read_receipt(wire) == rec


@pytest.mark.parametrize("bad_stdout", [
    "",
    "   \n\n  ",
    "plain prose output\n⚡ QUICK WORKER ses_123 · quick-sol61\n",
    '{"not_a_receipt": true}\n',
    '{"receipt": 2, "outcome": "ok"}\n',
    '{"receipt": true, "outcome": "ok", "session": null, "socket": null, "agent": null, "root": null, "row": null, '
    '"allocation": null, "ignited": null, "bound": null, "predecessor": null, "report": null, "tools": null, '
    '"checks_failed": null, "error": null}\n',
    '{"receipt": 1, "outcome": "ok", "session": null}\n',
    '{"receipt": 1, "outcome": "ok", "session": null, "socket": null, "agent": null, "root": null, "row": "001", '
    '"allocation": null, "ignited": null, "bound": null, "predecessor": null, "report": null, "tools": null, '
    '"checks_failed": null, "error": null}\n',
    '{"receipt": 1, "outcome": "ok", "session": null, "socket": null, "agent": null, "root": null, "row": true, '
    '"allocation": null, "ignited": null, "bound": null, "predecessor": null, "report": null, "tools": null, '
    '"checks_failed": null, "error": null}\n',
    '{"receipt": 1, "outcome": "ok", "session": null, "socket": null, "agent": null, "root": null, "row": null, '
    '"allocation": null, "ignited": "yes", "bound": null, "predecessor": null, "report": null, "tools": null, '
    '"checks_failed": null, "error": null}\n',
    '{"receipt": 1, "outcome": "ok", "session": null, "socket": null, "agent": null, "root": null, "row": null, '
    '"allocation": null, "ignited": null, "bound": null, "predecessor": {"row": "1", "session": "s"}, "report": null, '
    '"tools": null, "checks_failed": null, "error": null}\n',
    '{"receipt": 1, "outcome": "ok", "session": null, "socket": null, "agent": null, "root": null, "row": null, '
    '"allocation": null, "ignited": null, "bound": null, "predecessor": null, "report": {"id": "[ap:A]"}, '
    '"tools": null, "checks_failed": null, "error": null}\n',
    '{"receipt": 1, "outcome": "ok", "session": null, "socket": null, "agent": null, "root": null, "row": null, '
    '"allocation": null, "ignited": null, "bound": null, "predecessor": null, "report": null, '
    '"tools": [{"name": "shell"}], "checks_failed": null, "error": null}\n',
    '{"receipt": 1, "outcome": "ok", "session": null, "socket": null, "agent": null, "root": null, "row": null, '
    '"allocation": null, "ignited": null, "bound": null, "predecessor": null, "report": null, "tools": null, '
    '"checks_failed": true, "error": null}\n',
    '{"receipt": 1, "outcome": "ok", "session": null, "socket": null, "agent": null, "root": null, "row": null, '
    '"allocation": null, "ignited": null, "bound": null, "predecessor": null, "report": null, "tools": null, '
    '"checks_failed": -1, "error": null}\n',
    '{"receipt": 1, "outcome": "ok", "session": null, "socket": null, "agent": null, "root": null, "row": null, '
    '"allocation": null, "ignited": null, "bound": null, "predecessor": null, "report": null, "tools": null, '
    '"checks_failed": null, "error": {"code": "", "message": "x"}}\n',
    # Valid receipt buried before a trailing non-receipt line is NOT read as the last nonempty line.
    oc_receipt.format_receipt(oc_receipt.build_receipt("ok")) + "\ntrailing non-json line\n",
])
def test_invalid_or_absent_receipt_returns_none_and_leaves_text_intact(bad_stdout):
    body, rec = oc_receipt.split_receipt(bad_stdout)
    assert rec is None
    assert body == ("" if not bad_stdout else bad_stdout)


def test_unknown_outcome_is_logged_and_not_rejected_as_absent(caplog):
    raw = json.dumps({**oc_receipt.build_receipt("ok"), "outcome": "future_state"}, separators=(",", ":"))
    with caplog.at_level(logging.WARNING, logger="oc_receipt"):
        rec = oc_receipt.read_receipt(raw)
    assert rec is not None
    assert rec["outcome"] == "future_state"
    assert any("unknown command receipt outcome" in r.message for r in caplog.records)


def test_emit_receipt_writes_compact_last_line_and_make_error_preserves_service_code():
    buf = io.StringIO()
    buf.write("human line\n")

    class ServiceErr(Exception):
        def __init__(self):
            super().__init__("cap reached")
            self.code = 7  # int exit code must never overwrite snake_case error code
            self.error = {"code": "seat_cap", "message": "cap reached", "extra": {"sessions": ["cc-a"]}}

    err = oc_receipt.make_error(ServiceErr())
    assert err == {"code": "seat_cap", "message": "cap reached", "extra": {"sessions": ["cc-a"]}}
    generic = oc_receipt.make_error(RuntimeError("boom"))
    assert generic == {"code": "operation_failed", "message": "boom"}

    emitted = oc_receipt.emit_receipt("failed", stream=buf, flush_stderr=False, error=err)
    body, decoded = oc_receipt.split_receipt(buf.getvalue())
    assert body == "human line\n"
    assert decoded == emitted


def test_cli_emit_and_peek_tools():
    script = Path(oc_receipt.__file__)
    emitted = subprocess.run(
        [sys.executable, str(script), "emit", "--outcome", "failed",
         "--checks-failed", "2", "--error-message", "2 checks failed"],
        capture_output=True, text=True, check=True,
    )
    rec = oc_receipt.read_receipt(emitted.stdout)
    assert rec is not None
    assert rec["outcome"] == "failed"
    assert rec["checks_failed"] == 2
    assert rec["error"] == {"code": "operation_failed", "message": "2 checks failed"}

    peek_wire = "▶ title\n" + oc_receipt.format_receipt(
        oc_receipt.build_receipt("ok", session="ses_1", tools=[{"name": "shell", "state": "running"}])
    ) + "\n"
    inspected = subprocess.run(
        [sys.executable, str(script), "peek-tools"],
        input=peek_wire, capture_output=True, text=True, check=True,
    )
    assert json.loads(inspected.stdout) == {"observed": True, "active": True, "display": "shell [running]"}

    empty_wire = "▶ title\n" + oc_receipt.format_receipt(
        oc_receipt.build_receipt("ok", session="ses_1", tools=[])
    ) + "\n"
    inspected_empty = subprocess.run(
        [sys.executable, str(script), "peek-tools"],
        input=empty_wire, capture_output=True, text=True, check=True,
    )
    assert json.loads(inspected_empty.stdout) == {"observed": True, "active": False, "display": ""}

    unobserved = subprocess.run(
        [sys.executable, str(script), "peek-tools"],
        input="▶ title\n", capture_output=True, text=True, check=True,
    )
    assert json.loads(unobserved.stdout) == {"observed": False, "active": False, "display": ""}
