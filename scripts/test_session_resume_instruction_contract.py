"""Source-data checks for authored sub-session resume teaching."""

import ast
from pathlib import Path


def test_subsession_resume_reports_a_page_id_without_teaching_a_caller_stamp():
    source = Path(__file__).with_name("oc_session.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    resume = next(
        node for node in tree.body
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "cmd_resume"
    )
    fragments = [
        value.value
        for node in ast.walk(resume)
        if isinstance(node, ast.JoinedStr)
        for value in node.values
        if isinstance(value, ast.Constant) and isinstance(value.value, str)
    ]
    assert not any("--session" in text for text in fragments)
    assert any("page id" in text for text in fragments)


def test_subsession_resume_beacon_names_the_authored_page_identifier():
    source = Path(__file__).with_name("oc_session.py").read_text(encoding="utf-8")
    start = source.index("#   id=oc_session_resume@0,")
    end = source.index("async def cmd_resume(", start)
    beacon = source[start:end]
    assert "stamp" not in beacon
    assert "authored page identifier" in beacon
