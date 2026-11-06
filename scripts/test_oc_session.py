"""oc_session sub and close, offline. `sub --halt-watch` (a SUB_KINDS row) starts the halt watch in the same writes: its
topic, its page captured with #mgr-inbox, the one line pointing at its job's page. `close` turns the page 🟢 → 🔚 and,
when it is the program inbox, takes the #mgr-inbox tag off, so programs ask the current primary again. Workflowy is a
recording fake."""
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


# ------------------------------------------------------------------------------------ sub, and the halt watch

class SubWF(WF):
    async def call(self, family, verb, params):
        self.calls.append((family, verb, params))
        if verb == "dock.create":
            return json.dumps({"success": True, "detail": {"uuid": "d0c0d0c0-0000-4000-8000-000000000261"}})
        return json.dumps({"success": True, "detail": {"uuid": "9a9e0000-0000-4000-8000-000000000261",
                                                        "ap_id": "[ap:PG261B]"}})


def sub(monkeypatch, *, kind=None, topic=None, pages=(), parent=None, dry_run=False):
    """cmd_sub against a root holding Manager-Session-260 and -261 and container pages `pages` (name, state)."""
    wf = SubWF()
    monkeypatch.setattr(oc_session, "Workflowy", lambda: wf)

    async def rows_of(w, dock, include_completed=False):
        if dock == "root":
            return [{"name": "Manager-Session-260", "uuid": "dock-260"}, {"name": "Manager-Session-261", "uuid": "dock-261"}]
        return [{"name": "Manager-Session-261-a — audit", "uuid": "sub-261a"}] if dock == "dock-261" else []

    async def find_container(self, w, required=True):
        return "container"

    async def all_pages(self, w, include_completed=False):
        return [{"id": i, "state": st, "name": n, "uuid": "u-" + i, "completed": False} for i, st, n in pages]
    monkeypatch.setattr(oc_session, "rows_of", rows_of)
    monkeypatch.setattr(oc_session.Ctx, "find_container", find_container)
    monkeypatch.setattr(oc_session.Ctx, "pages", all_pages)
    ctx = oc_session.Ctx(SimpleNamespace(root="root", primary_family="curated", sub_family="subcurated", group=None,
                                         container=None))
    a = SimpleNamespace(parent=parent, parent_dock=None, letter=None, topic=topic, kind=kind, dry_run=dry_run)
    out = io.StringIO()
    with redirect_stdout(out):
        code = asyncio.run(oc_session.cmd_sub(ctx, a))
    return code, out.getvalue(), wf.calls


LINE = "🛡️ You are the halt watch: read [ap:5VA448] in full and follow it."


def test_the_halt_watch_is_one_flag_its_page_tagged_its_topic_set_and_one_line_pointing_at_its_job(monkeypatch):
    code, out, calls = sub(monkeypatch, kind="halt-watch")
    assert code == 0 and [(f, v) for f, v, _ in calls] == [("anchor", "dock.create"), ("anchor", "point.capture")]
    dock, page = calls[0][2], calls[1][2]
    assert dock["topic"] == "Manager-Session-261-b — halt watch"
    assert page["name"] == "🟢 Sub-session 261-b · Residue + Board (written only by 261-b) — halt watch"
    assert page["tags"] == ["mgr-inbox"]                                      # the inbox from its first write
    assert "- **Job:** the halt watch, [ap:5VA448]\n- **Inbox:** this page carries `#mgr-inbox`" in page["content"]
    assert out.count(LINE) == 1 and out.rstrip().endswith(LINE)              # the one line, last: the agent's next step
    assert "inbox    : #mgr-inbox on the page" in out and "also open" not in out


def test_the_flag_is_a_row_of_data_a_sibling_kind_fits_beside(monkeypatch):
    assert set(oc_session.SUB_KINDS["halt-watch"]) == {"topic", "tags", "page", "job", "line"}
    seen = []

    async def fake(ctx, a):
        seen.append(a.kind)
        return 0
    monkeypatch.setattr(oc_session, "cmd_sub", fake)
    for argv in (["sub", "--halt-watch", "--dry-run"], ["sub", "--kind", "halt-watch"], ["sub"]):
        monkeypatch.setattr(oc_session.sys, "argv", ["oc_session.py", *argv])
        assert oc_session.main() == 0
    assert seen == ["halt-watch", "halt-watch", None]                       # --halt-watch is --kind halt-watch


def test_a_plain_sub_session_is_unchanged(monkeypatch):
    code, out, calls = sub(monkeypatch, topic="audit")
    page = calls[1][2]
    assert code == 0 and "tags" not in page and page["name"].endswith(" — audit")
    assert "Job:" not in page["content"] and "Inbox:" not in page["content"] and "halt watch" not in out


@pytest.mark.parametrize("topic, want", [("night of 11-06", "halt watch · night of 11-06"),
                                         ("Halt watch for tonight", "Halt watch for tonight"), (None, "halt watch")])
def test_a_given_topic_keeps_the_halt_watch_in_it(monkeypatch, topic, want):
    _, _, calls = sub(monkeypatch, kind="halt-watch", topic=topic)
    assert calls[1][2]["name"].endswith(f" — {want}")


def test_a_dry_run_writes_nothing_and_says_what_it_would_do(monkeypatch):
    code, out, calls = sub(monkeypatch, kind="halt-watch", dry_run=True)
    assert code == 0 and calls == []
    assert "would create sub-Dock Manager-Session-261-b — halt watch" in out
    assert f"the page tagged #mgr-inbox, and print: {LINE}" in out


def test_another_open_inbox_is_named_and_the_most_recent_takes_the_questions(monkeypatch):
    pages = [("260-a", "🟢", "🟢 Sub-session 260-a · Residue + Board — halt watch #mgr-inbox"),
             ("259-a", "🔚", "🔚 Sub-session 259-a · Residue + Board #mgr-inbox"),          # closed: never the inbox
             ("261-a", "🟢", "🟢 Sub-session 261-a · Residue + Board — audit")]
    _, out, _ = sub(monkeypatch, kind="halt-watch", pages=pages)
    assert ("⚠️  also open with #mgr-inbox: 260-a. The most recent takes the programs' questions: 261-b; the others "
            "get none until each closes or takes the tag off its page") in out
    _, out, _ = sub(monkeypatch, kind="halt-watch", parent="260",
                    pages=[("261-a", "🟢", "🟢 Sub-session 261-a · Residue + Board — halt watch #mgr-inbox")])
    assert "The most recent takes the programs' questions: 261-a, not 260-a, until it closes" in out


def test_inbox_note_orders_by_number_then_letter():
    pages = [{"id": i, "state": "🟢", "name": f"🟢 Sub-session {i} #mgr-inbox"} for i in ("999-c", "1000-a")]
    assert "1000-a, not 999-d" in oc_session.inbox_note(pages, "999-d")
    assert oc_session.inbox_note([], "261-b") == ""
