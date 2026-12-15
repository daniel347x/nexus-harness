"""Unit 9 9d locked retention test (file-disjoint from 9e's test_retention_real_cohorts.py)."""
from __future__ import annotations

import usage_db_horizon
import usage_db_store


def test_run_daily_deletes_only_past_window(tmp_path):
    db_path = tmp_path / "cohort.sqlite"
    now = 1765000000.0
    past = now - 35 * usage_db_horizon.DAY
    inside = now - 10 * usage_db_horizon.DAY

    with usage_db_store.connect(db_path) as db:
        usage_db_store.upsert_session(db, {"id": "c1", "backend": "claude", "program_root": "[ap:TST111]", "seat_role": "worker"})
        usage_db_store.upsert_call(
            db,
            {
                "id": "call-past-closed",
                "session_id": "c1",
                "timestamp": past,
                "provider": "anthropic",
                "model": "claude-sonnet-5-5",
                "input_uncached": 400,
                "output": 90,
                "usage_known": 1,
                "is_final": 1,
                "order_closed": 1,
            },
        )
        usage_db_store.upsert_call(
            db,
            {
                "id": "call-past-unclosed",
                "session_id": "c1",
                "timestamp": past + 10,
                "provider": "anthropic",
                "model": "claude-sonnet-5-5",
                "input_uncached": 250,
                "output": 50,
                "usage_known": 1,
                "is_final": 1,
                "order_closed": 0,
            },
        )
        usage_db_store.upsert_call(
            db,
            {
                "id": "call-inside",
                "session_id": "c1",
                "timestamp": inside,
                "provider": "anthropic",
                "model": "claude-sonnet-5-5",
                "input_uncached": 150,
                "output": 30,
                "usage_known": 1,
                "is_final": 1,
                "order_closed": 1,
            },
        )
        usage_db_store.upsert_turn(
            db,
            {
                "id": "turn-past",
                "session_id": "c1",
                "at": past,
                "kind": "user",
                "kind_source": "claude_record",
                "absorbed": "after-turn",
                "is_final": 1,
                "order_closed": 1,
            },
        )
        usage_db_store.upsert_turn(
            db,
            {
                "id": "turn-inside",
                "session_id": "c1",
                "at": inside,
                "kind": "user",
                "kind_source": "claude_record",
                "absorbed": "after-turn",
                "is_final": 1,
                "order_closed": 1,
            },
        )
        db.commit()

        res = usage_db_horizon.run_daily(db, now=now)
        assert res is not None and res["ok"] is True and res["applied"] is True
        assert {r[0] for r in db.execute("SELECT id FROM calls").fetchall()} == {"call-past-unclosed", "call-inside"}
        assert {r[0] for r in db.execute("SELECT id FROM turns").fetchall()} == {"turn-inside"}
        # Totals across usage_totals remain exact (folded + live finalized).
        total_inp = db.execute("SELECT sum(input_uncached) FROM usage_totals").fetchone()[0]
        assert total_inp == 400 + 250 + 150
