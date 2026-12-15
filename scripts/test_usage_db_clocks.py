"""Per-call clocks the v7 ledger keeps for OpenCode calls (usage_db_sources._apply_opencode_delta):
request start, first output (time to first token), stream end and completion; an unknown clock stays NULL."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from usage_db_sources import _apply_opencode_delta  # noqa: E402
from usage_db_store import CALL_COLUMNS, connect  # noqa: E402

T0 = 1_794_000_000_000  # ms


def call(ident, created, *, completed=None, streamed=None, first_token=None, final=True, order_closed=True):
    return {
        "id": "opencode:" + ident,
        "message_id": ident,
        "kind": "assistant",
        "provider": "kimi-code-plan-global",
        "model": "k3.1-pro",
        "created_at": created,
        "completed_at": completed,
        "streamed_at": streamed,
        "first_token_at": first_token,
        "tokens": {"input": 10, "output": 400, "reasoning": 100, "cache_read": 500_000, "cache_write": 0},
        "is_final": final,
        "is_order_closed": order_closed,
        "cost": None,
        "finish": "tool-calls" if final else None,
    }


def clocks(db):
    return {r[0].removeprefix("opencode:"): tuple(r)[1:] for r in db.execute(
        "SELECT id, first_output_ms, streamed_duration_ms, duration_ms FROM calls")}


def ledger(tmp_path):
    return connect(tmp_path / "ledger.sqlite")


def test_first_output_is_the_first_item_start(tmp_path):
    db = ledger(tmp_path)
    try:
        with db:
            _apply_opencode_delta(db, "ses_test", {"calls": [call(
                "msg_reasoning", T0, first_token=T0 + 12_100, streamed=T0 + 31_000, completed=T0 + 32_500)]},
                is_purged=False, r11_rows=[])
        assert clocks(db)["msg_reasoning"] == (12_100, 31_000, 32_500)
    finally:
        db.close()


def test_a_call_without_a_first_token_keeps_a_null_first_output(tmp_path):
    db = ledger(tmp_path)
    try:
        with db:
            _apply_opencode_delta(db, "ses_test", {"calls": [call(
                "msg_text", T0 + 60_000, streamed=T0 + 64_000, completed=T0 + 64_100)]},
                is_purged=False, r11_rows=[])
        assert clocks(db)["msg_text"] == (None, 4_000, 4_100)
    finally:
        db.close()


def test_an_unsettled_call_records_its_first_output(tmp_path):
    db = ledger(tmp_path)
    try:
        with db:
            _apply_opencode_delta(db, "ses_test", {"calls": [call(
                "msg_open", T0 + 120_000, first_token=T0 + 121_500, final=False, order_closed=False)]},
                is_purged=False, r11_rows=[])
        row = db.execute(
            "SELECT first_output_ms, streamed_duration_ms, duration_ms, is_final, order_closed "
            "FROM calls WHERE id='opencode:msg_open'").fetchone()
        assert tuple(row) == (1_500, None, None, 0, 0)
    finally:
        db.close()


def test_a_completion_later_fills_the_same_row(tmp_path):
    db = ledger(tmp_path)
    try:
        with db:
            _apply_opencode_delta(db, "ses_test", {"calls": [call(
                "msg_open", T0 + 120_000, first_token=T0 + 121_500, final=False, order_closed=False)]},
                is_purged=False, r11_rows=[])
        with db:
            _apply_opencode_delta(db, "ses_test", {"calls": [call(
                "msg_open", T0 + 120_000, first_token=T0 + 121_500, streamed=T0 + 130_000,
                completed=T0 + 140_000)]}, is_purged=False, r11_rows=[])
        assert clocks(db)["msg_open"] == (1_500, 10_000, 20_000)
        assert db.execute("SELECT count(*) FROM calls WHERE id='opencode:msg_open'").fetchone()[0] == 1
    finally:
        db.close()


def test_a_clock_running_backwards_stays_null(tmp_path):
    db = ledger(tmp_path)
    try:
        with db:
            _apply_opencode_delta(db, "ses_test", {"calls": [call(
                "msg_backwards", T0 + 10_000, first_token=T0 + 9_000, streamed=T0 + 8_000, completed=T0 + 7_000)]},
                is_purged=False, r11_rows=[])
        assert clocks(db)["msg_backwards"] == (None, None, None)
    finally:
        db.close()


def test_the_v7_schema_declares_every_clock_column_without_a_default():
    for column in ("first_output_ms", "streamed_duration_ms", "duration_ms"):
        assert column in CALL_COLUMNS
        assert "DEFAULT" not in CALL_COLUMNS[column].upper()
