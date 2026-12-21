"""Keep the seat help's park and generation-resume teaching distinct."""
from __future__ import annotations

import pytest

import oc_seat


@pytest.mark.parametrize(
    "teaching",
    [
        "resume Claude/Neon or unpark OpenCode (NO input sent)",
        "park a session everyday and stop its engine",
    ],
    ids=["resume-is-engine-specific", "close-is-everyday-park"],
)
def test_top_level_help_distinguishes_park_from_generation_resume(teaching):
    """The public command synopsis names the actual door, not terminal-close semantics."""
    help_text = " ".join(oc_seat.build_parser().format_help().split())
    assert teaching in help_text
