"""Before-move rechecks use injected clients and reads only; never live --apply."""
import asyncio
import contextlib
import io
import json
from unittest.mock import patch

import pytest
import oc_archive_cut as A


@pytest.mark.parametrize("change", ["keep", "scope", "in_flight", "already_moved", "resolved"])
def test_rechecks_each_move_new_keeps_writers_scopes_and_resume(change):
    root = {"uuid": "root", "name": "[ap:ROOT] Program"}
    parent = {"id": "parent", "name": "Session"}
    rows = [{"uuid": i, "name": f"[ap:{i.upper()}] completed socket", "parent_id": "root", "note": "## Result\ndone", "modified_at": 1} for i in ("one", "two")]
    state = {"active_scopes": [], "keep_writable": {"written": 1, "nodes": []}}
    original = {"number": 0, "closed": "previous wave", "program": [{"row": r} for r in rows], "working": []}
    calls, reads = [], []

    class WF:
        async def call(self, family, verb, params):
            calls.append((family, verb, params))
            assert family in ("anchor", "node") and verb in ("dock.peek", "move")
            return json.dumps({"success": True, "rows": [{"uuid": "dock", "name": "Program · earlier record, cut at -000", "ap_id": "[ap:DOCK]"}]})

    async def read_current(wf, handle):
        assert handle == "root"
        reads.append(handle)
        current_rows, current_state = rows, state
        if len(reads) == 2:
            if change == "keep":
                current_state = {**state, "keep_writable": {"written": 2, "nodes": ["[ap:TWO]"]}}
            elif change == "scope":
                current_state = {**state, "active_scopes": "[ap:TWO]"}
            elif change in ("in_flight", "resolved"):
                current_state = {**state, "in_flight": [{"socket": "[ap:TWO]", "status": "partial" if change == "in_flight" else "resolved (accepted)"}]}
            elif change == "already_moved":
                current_rows = [rows[0]]
        return root, parent, current_rows, {}, current_state

    out = io.StringIO()
    with patch.object(A, "read_program", read_current), contextlib.redirect_stdout(out):
        asyncio.run(A.apply_cut(WF(), root, parent, original))
    assert reads == ["root", "root"]
    moved = [p["node_handle"] for _, v, p in calls if v == "move"]
    assert moved == (["one", "two"] if change == "resolved" else ["one"])
    assert ("KEPT NOW" in out.getvalue()) == (change != "resolved")
    assert not any(v in ("edit", "export", "delete", "cache.refresh") for _, v, _ in calls)
