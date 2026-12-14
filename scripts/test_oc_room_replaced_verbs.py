"""P1.1 tests for oc_room.py's relay and boom-run three-value process printers."""
from __future__ import annotations

import oc_room


def test_relay_and_boom_run_lines_print_process():
    for process_value in ("alive", "gone", "not known"):
        relay_answer = {
            "ok": True,
            "as_of": 1700000000.0,
            "coverage": {"relay": "ok"},
            "stale": [],
            "data": {
                "series": "[ap:REL001]",
                "state": "running",
                "owner_process": process_value,
                "stop_generation": "v1",
            },
        }
        relay_lines = oc_room.present(relay_answer, "relay").splitlines()
        assert relay_lines, "relay printer produced no lines"
        assert f"owner {process_value}" in relay_lines[0]
        assert "not live" not in relay_lines[0] and "owner live" not in relay_lines[0]

        boom_run_answer = {
            "ok": True,
            "as_of": 1700000000.0,
            "coverage": {"prog": "ok"},
            "stale": [],
            "data": {
                "run_id": "run-1",
                "program": "[ap:BOOM01]",
                "state": "gathering",
                "publication_state": "pending",
                "owner_process": process_value,
                "waiter_process_counts": {"alive": 2, "gone": 1, "not known": 3},
                "gatherer_state": "running",
                "writer_state": "none",
                "config_model": "m",
                "config_effort": "high",
            },
        }
        boom_lines = oc_room.present(boom_run_answer, "boom-run").splitlines()
        assert boom_lines, "boom-run printer produced no lines"
        assert f"owner {process_value} · waiters alive 2 · gone 1 · not known 3" in boom_lines[0]
        assert "not live" not in boom_lines[0] and "owner live" not in boom_lines[0]

    # Missing waiter_process_counts must format as '?' without coercing absent values to 0.
    boom_missing = {
        "ok": True,
        "as_of": 1700000000.0,
        "coverage": {"prog": "ok"},
        "stale": [],
        "data": {
            "run_id": "run-2",
            "program": "[ap:BOOM01]",
            "state": "gathering",
            "publication_state": "pending",
            "owner_process": "not known",
        },
    }
    missing_lines = oc_room.present(boom_missing, "boom-run").splitlines()
    assert "owner not known · waiters alive ? · gone ? · not known ?" in missing_lines[0]
