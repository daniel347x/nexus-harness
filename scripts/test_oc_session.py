"""oc_session close (`oc.sh session close NNN-x`), offline: the page turns 🟢 → 🔚 and, when it is the program inbox, its
#mgr-inbox tag comes off, so programs ask the current primary again. Workflowy is a recording fake."""
import asyncio
import io
import json
from contextlib import redirect_stdout
from types import SimpleNamespace

import pytest

import oc_session


class WF:
    def __init__(self, fail=()):
        self.calls, self.fail = [], fail

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def call(self, family, verb, params):
        self.calls.append((family, verb, params))
        if (family, verb) in self.fail:
            return json.dumps({"success": False, "error": "refused"})
        return json.dumps({"success": True})


def close(monkeypatch, name, fail=()):
    wf = WF(fail)
    monkeypatch.setattr(oc_session, "Workflowy", lambda: wf)

    async def page(self, w, sid):
        return {"id": "261-a", "state": oc_session.LIVE, "name": name, "uuid": "u-261a", "sub_dock": "d-261a"}

    async def tail(w, ctx, dock):
        return ""
    monkeypatch.setattr(oc_session.Ctx, "page", page)
    monkeypatch.setattr(oc_session, "_tail_text", tail)
    ctx = SimpleNamespace(page=lambda w, sid: page(None, w, sid))
    out = io.StringIO()
    with redirect_stdout(out):
        code = asyncio.run(oc_session.cmd_close(ctx, SimpleNamespace(id="261-a", force=False)))
    return code, out.getvalue(), wf.calls


def test_closing_the_inbox_removes_its_tag(monkeypatch):
    code, out, calls = close(monkeypatch, "🟢 Sub-session 261-a · Residue + Board — halt watch #mgr-inbox")
    assert code == 0
    assert [(f, v) for f, v, _ in calls] == [("node", "update_emoji"), ("tag", "remove")]
    assert calls[1][2] == {"node_handle": "u-261a", "tags": ["mgr-inbox"]}
    assert "#mgr-inbox removed: programs ask the current primary again" in out


def test_closing_any_other_page_touches_no_tag(monkeypatch):
    code, out, calls = close(monkeypatch, "🟢 Sub-session 261-a · Residue + Board — audit #mgr-inboxes")
    assert code == 0 and [(f, v) for f, v, _ in calls] == [("node", "update_emoji")] and "mgr-inbox" not in out


def test_a_failed_tag_removal_is_a_warning_the_page_is_still_closed(monkeypatch):
    code, out, calls = close(monkeypatch, "🟢 Sub-session 261-a · x #mgr-inbox", fail={("tag", "remove")})
    assert code == 0 and "closed (🟢 → 🔚)" in out and "#mgr-inbox NOT removed" in out


def test_a_closed_page_is_refused_before_anything_is_written(monkeypatch):
    wf = WF()
    monkeypatch.setattr(oc_session, "Workflowy", lambda: wf)

    async def page(w, sid):
        return {"id": "261-a", "state": oc_session.CLOSED, "name": "🔚 Sub-session 261-a #mgr-inbox", "uuid": "u"}
    with pytest.raises(SystemExit):
        asyncio.run(oc_session.cmd_close(SimpleNamespace(page=page), SimpleNamespace(id="261-a", force=False)))
    assert wf.calls == []
