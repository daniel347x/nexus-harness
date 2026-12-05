"""Helper excerpts use the newest shared landing, never an example or an old Result."""
import pytest

from oc_sessions import helper_result


@pytest.mark.parametrize("note,expected", [
    ("prompt\n## Result\nfirst\n## Result · final\nsecond", "second"),
    ("prompt\n## Result\nold\n## PARTIAL\nhalf", "half"),
    ("prompt\n## PARTIAL\nhalf\n## Result\nwhole", "whole"),
    ("prompt\n```\n## Result\nexample\n```\n## Result\nactual", "actual"),
    ("prompt\n## Result\nold\n## Continuation\nresumed", None),
    ("prompt\n**PARTIAL**\nhalf", None),
    ("prompt\n## Result · done\nwhole", "whole"),
    ("prompt\n## Result", ""),
    ("prompt\r\n## Result\r\none\r\ntwo", "one\r\ntwo"),
    ("prompt only", None),
])
def test_helper_result_uses_current_landing(note, expected):
    assert helper_result(note) == (note.strip() if expected is None else expected)
