"""Targeted tests for server-side session-summary typed projection (row.wait, row.wake, row.display.shortTitle)."""
from __future__ import annotations

from pathlib import Path
import sys

PANE = Path(__file__).resolve().parent.parent
SCRIPTS = PANE.parent / "scripts"
for _p in (str(PANE), str(SCRIPTS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import claude_live  # noqa: E402
import claude_reader  # noqa: E402
import opencode_programs  # noqa: E402


def test_project_short_title_strips_script_prefixes_and_preserves_chosen():
    assert claude_reader.project_short_title("[ap:UF5GX3]-001 · Build engine") == "Build engine"
    assert claude_reader.project_short_title("[ap:UHZREM]-001 ▸ seat · [ap:VRF26N]") == "[ap:VRF26N]"
    assert claude_reader.project_short_title("▸ ⚡ quick worker · Throwaway") == "Throwaway"
    assert claude_reader.project_short_title("Manager-Session-193 ▸ ⚡ quick fork worker · fork job") == "🍴 fork job"
    assert claude_reader.project_short_title("Manager-Session-193 ▸ ⚡ quick fork worker · fork job", launched=True) == "🚜 fork job"
    assert claude_reader.project_short_title("[ap:CFORKA]-004 ▸ 🍴 Conductor fork · note") == "note"
    assert claude_reader.project_short_title("Custom chosen name", name_source="chosen") is None

    row = {"title": "Custom chosen name", "nameSource": "chosen", "display": {"shortTitle": "stale"}}
    claude_reader.attach_display_projection(row)
    assert "display" not in row


def test_project_command_waits_covers_cc_ses_agy_and_map_refresh():
    cc_id = "cc-11111111-1111-4111-8111-111111111111"
    agy_id = "agy-22222222-2222-4222-8222-222222222222"
    ses_id = "ses_abc123456789"

    waits_cc = claude_reader.project_command_waits(
        f"env FOO=1 timeout 300 bash /path/oc_seat.sh wait {cc_id} --max 3000",
        blocking=False, started_at=1000.0,
    )
    assert waits_cc == [{
        "kind": "doorbell",
        "target_session_id": cc_id,
        "blocking": False,
        "folder": None,
        "started_at": 1000.0,
    }]

    waits_agy = claude_reader.project_command_waits(
        f"bash -c 'bash /path/oc.sh seat wait {agy_id} --max 3000'",
        blocking=True, started_at=2000.0,
    )
    assert waits_agy == [{
        "kind": "doorbell",
        "target_session_id": agy_id,
        "blocking": True,
        "folder": None,
        "started_at": 2000.0,
    }]

    waits_ses = claude_reader.project_command_waits(
        f"python3 /path/oc_seat.py wait {ses_id}",
        blocking=False, started_at=3000.0,
    )
    assert waits_ses == [{
        "kind": "doorbell",
        "target_session_id": ses_id,
        "blocking": False,
        "folder": None,
        "started_at": 3000.0,
    }]

    waits_map = claude_reader.project_command_waits(
        "bash /path/oc_map_refresh.sh 25a49a99-1dbc-4f66-9cd3-d8a9f60ec976 --mode folder",
        blocking=True, started_at=4000.0,
    )
    assert waits_map == [{
        "kind": "map-refresh",
        "target_session_id": None,
        "blocking": True,
        "folder": "25a49a99-1dbc-4f66-9cd3-d8a9f60ec976",
        "started_at": 4000.0,
    }]

    # Echoed examples must NOT produce fake waits.
    assert claude_reader.project_command_waits(f"echo 'oc_seat.sh wait {agy_id}'") == []


def test_host_and_opencode_waits_and_short_title_projection():
    agy_id = "agy-33333333-3333-4333-8333-333333333333"
    live_state = {
        "background_tasks": {
            "t1": {
                "task_id": "t1",
                "status": "running",
                "started_at": 1700000000.0,
                "tool_input": {"command": f"bash scripts/oc_seat.sh wait {agy_id} --max 3000"},
            },
            "t2": {
                "task_id": "t2",
                "status": "completed",
                "started_at": 1699999000.0,
                "tool_input": {"command": "bash scripts/oc_seat.sh wait ses_done12345"},
            },
        },
        "wake": {"description": "helper woke lead"},
    }
    wake = claude_reader.project_row_wake(live_state)
    assert wake == {"description": "helper woke lead"}
    waits = claude_reader.project_host_waits(live_state, wake=wake)
    assert len(waits) == 1
    assert waits[0]["kind"] == "doorbell"
    assert waits[0]["target_session_id"] == agy_id
    assert waits[0]["blocking"] is False
    assert waits[0]["wake"] == {"description": "helper woke lead"}

    oc_waits = claude_reader.project_opencode_waits(
        shells=[{"id": "sh_1", "command": f"bash scripts/oc_seat.sh wait {agy_id}", "time": 100.0}],
        calls=[{"command": "bash scripts/oc_map_refresh.sh 25a49a99", "time": 200.0}],
    )
    assert len(oc_waits) == 2
    assert oc_waits[0]["kind"] == "doorbell" and oc_waits[0]["target_session_id"] == agy_id and oc_waits[0]["blocking"] is False
    assert oc_waits[1]["kind"] == "map-refresh" and oc_waits[1]["folder"] == "25a49a99" and oc_waits[1]["blocking"] is True

    oc_row = opencode_programs.opencode_row({
        "id": "ses_test123456",
        "title": "[ap:TE5SN4]-001 ▸ ⚡ quick worker · Session projection",
        "time": {"created": 1700000000000, "updated": 1700000001000},
        "metadata": {"program": "[ap:TE5SN4]", "kind": "worker", "quick": True},
    }, {})
    assert oc_row["display"]["shortTitle"] == "Session projection"
