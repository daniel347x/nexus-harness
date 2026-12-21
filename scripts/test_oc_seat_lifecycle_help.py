"""Keep the seat help's stop-door close and engine-specific resume teaching distinct ([ap:40QKKD] rev 5 §4.1/§4.3)."""
from __future__ import annotations

import pytest

import oc_seat


@pytest.mark.parametrize(
    "teaching",
    [
        "resume Claude/Neon or mark stopped OpenCode running (NO input sent)",
        "stop a session through the stop door",
    ],
    ids=["resume-is-engine-specific", "close-uses-stop-door"],
)
def test_top_level_help_distinguishes_stop_door_from_generation_resume(teaching):
    """The public command synopsis names the actual rev 5 doors, not retired park/unpark semantics."""
    help_text = " ".join(oc_seat.build_parser().format_help().split())
    assert teaching in help_text
    assert "unpark" not in help_text
    assert "park a session everyday" not in help_text
