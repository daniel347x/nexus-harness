"""Neon notes and Reply use saved snapshots or the existing unstarred ref capture."""
from urllib.parse import urlencode

from test_agy_tool_calls import EXEC, INPUT, OUTPUT, call_at, rig  # noqa: F401


def test_note_context_for_starred_agy_call_reads_saved_snapshot(rig):
    _, page = rig.open_agy_page()
    call = call_at(page)
    code, saved = rig.req("POST", "/api/item-stars", dict(schemaVersion=1,
        key=call["star"]["key"], ref=call["star"]["ref"], starred=True))
    assert code == 200, saved
    # Later evidence is not the first saved copy.
    rig.host.responses = {"input": "Later input", "output": "Later output"}
    code, context = rig.req("GET", "/api/item-stars/note-context?" + urlencode({
        "key": call["star"]["key"], "subject": "whole", "surroundings": "whole"}))
    assert code == 200, context
    assert "mcp_workflowy_node" in context["item"] and "stored" in context["item"]
    assert INPUT in context["item"] and OUTPUT in context["item"]
    assert "Later output" not in context["item"]
    assert "Please inspect this fixture." in context["history"]
    assert "The fixture inspection is complete." in context["after"]
    assert "BEGIN TOOL RESULT DATA" not in context["history"] + context["after"]


def test_note_context_for_unstarred_agy_call_ref_capture(rig):
    _, page = rig.open_agy_page()
    for step in (2, 4, 5):
        call = call_at(page, step)
        key = call["star"]["key"]
        code, context = rig.req("GET", "/api/item-stars/note-context?" + urlencode({
            "key": key, "ref": call["star"]["ref"], "subject": "whole"}))
        assert code == 200, context
        assert call["name"] in context["item"] and call["status"] in context["item"]
        assert (INPUT if step != 5 else "Invalid native schema.") in context["item"]
        assert "Please inspect this fixture." in context["history"]
        assert rig.stars_store.get(key)[0] is None


def test_expired_agy_call_handle_keeps_existing_fallback_answer(rig):
    _, page = rig.open_agy_page()
    call = call_at(page)
    old_ref = call["star"]["ref"]
    # Process-local handles are gone; key-based live relocation still captures the call.
    with rig.facade.maps_lock:
        rig.facade.handles.clear()
        rig.facade.reverse.clear()
        rig.facade.evictable_handles.clear()
    code, context = rig.req("GET", "/api/item-stars/note-context?" + urlencode({
        "key": call["star"]["key"], "ref": old_ref, "subject": "whole"}))
    assert code == 200, context
    assert INPUT in context["item"] and OUTPUT in context["item"]
    # No live row and no History tool stub: assert the real existing answer, not invented recovery.
    rig.host.rows[EXEC] = [row for row in rig.host.rows[EXEC] if not row["calls"]]
    with rig.facade.maps_lock:
        rig.facade.handles.clear()
        rig.facade.reverse.clear()
        rig.facade.evictable_handles.clear()
    code, missing = rig.req("GET", "/api/item-stars/note-context?" + urlencode({
        "key": call["star"]["key"], "ref": old_ref, "subject": "whole"}))
    assert code == 409, missing
    assert missing["status"] == "changed"
    assert rig.stars_store.get(call["star"]["key"])[0] is None
