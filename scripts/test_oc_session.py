"""oc_session sub and close, offline. `sub --watch` (the SUB_KINDS row) starts the watch in the same writes: the topic,
the page captured with its kind tag (#mgr-watch), the one line pointing at the job's page, and `watch_tenure` opening the
watch's tenure in the engine's Seats on the calling conversation, so the keeper wakes it. `close` turns the page 🟢 → 🔚
and takes the watch's tag off, ending that tenure, so the watch stops running there. There is no halt watch any more: the
inbox agent takes the programs' messages. Workflowy is a recording fake."""
import asyncio
import io
import json
from contextlib import redirect_stdout
from types import SimpleNamespace

import pytest

import oc_session


@pytest.fixture(autouse=True)
def watch_hooks(monkeypatch):
    calls = []
    async def tenure(action, sid, page):
        calls.append((action, sid, page))
    async def holder():
        return None
    monkeypatch.setattr(oc_session, 'watch_tenure', tenure)
    monkeypatch.setattr(oc_session, 'current_watch_holder', holder)
    return calls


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


def test_closing_an_old_page_still_tagged_mgr_inbox_says_nothing_of_programs_and_leaves_the_retired_tag(monkeypatch):
    code, out, calls = close(monkeypatch, "🟢 Sub-session 261-a · Residue + Board — halt watch #mgr-inbox")
    assert code == 0 and [(f, v) for f, v, _ in calls] == [("node", "update_emoji")]   # no tag call: it routes nothing
    assert "mgr-inbox" not in out and "programs ask" not in out and "closed (🟢 → 🔚)" in out


def test_closing_any_other_page_touches_no_tag(monkeypatch):
    code, out, calls = close(monkeypatch, "🟢 Sub-session 261-a · Residue + Board — audit #mgr-watches")
    assert code == 0 and [(f, v) for f, v, _ in calls] == [("node", "update_emoji")] and "mgr-watch" not in out


def test_closing_the_watch_removes_its_tag_and_only_its_tag(monkeypatch, watch_hooks):
    code, out, calls = close(monkeypatch, "🟢 Sub-session 261-a · Residue + Board — watch #mgr-watch")
    assert code == 0 and calls[1][2] == {"node_handle": "u-261a", "tags": ["mgr-watch"]}
    assert "#mgr-watch removed: the watch no longer runs here." in out and "programs ask" not in out
    assert watch_hooks == [("close", "261-a", "u-261a")]        # the watch's tenure ends with its page
    code, out, calls = close(monkeypatch, "🟢 Sub-session 261-a · x #mgr-watch #mgr-inbox")
    assert [(f, v) for f, v, _ in calls] == [("node", "update_emoji"), ("tag", "remove")]
    assert calls[1][2]["tags"] == ["mgr-watch"]
    assert "#mgr-watch removed: the watch no longer runs here." in out


def test_a_failed_tag_removal_is_a_warning_the_page_is_still_closed(monkeypatch):
    code, out, calls = close(monkeypatch, "🟢 Sub-session 261-a · x #mgr-watch", fail={("tag", "remove")})
    assert code == 0 and "closed (🟢 → 🔚)" in out and "#mgr-watch NOT removed" in out


def test_a_closed_page_is_refused_before_anything_is_written(monkeypatch):
    wf = WF()
    monkeypatch.setattr(oc_session, "Workflowy", lambda: wf)

    async def page(w, sid):
        return {"id": "261-a", "state": oc_session.CLOSED, "name": "🔚 Sub-session 261-a #mgr-watch", "uuid": "u"}
    with pytest.raises(SystemExit):
        asyncio.run(oc_session.cmd_close(SimpleNamespace(page=page), SimpleNamespace(id="261-a", force=False)))
    assert wf.calls == []


# ------------------------------------------------------------------------------------ sub, and the watch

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


def test_the_flag_is_a_row_of_data_and_the_halt_watch_kind_is_gone(monkeypatch):
    assert all(set(k) == {"topic", "tags", "page", "job", "line"} for k in oc_session.SUB_KINDS.values())
    assert list(oc_session.SUB_KINDS) == ["watch"] and oc_session.KIND_TAGS == ("mgr-watch",)
    assert "mgr-inbox" not in oc_session.TAG_ROLES
    seen = []

    async def fake(ctx, a):
        seen.append(a.kind)
        return 0
    monkeypatch.setattr(oc_session, "cmd_sub", fake)
    for argv in (["sub"], ["sub", "--watch", "--dry-run"], ["sub", "--kind", "watch", "--topic", "night"]):
        monkeypatch.setattr(oc_session.sys, "argv", ["oc_session.py", *argv])
        assert oc_session.main() == 0
    assert seen == [None, "watch", "watch"]
    for argv in (["sub", "--halt-watch"], ["sub", "--kind", "halt-watch"]):   # retired: argparse refuses both
        monkeypatch.setattr(oc_session.sys, "argv", ["oc_session.py", *argv])
        with pytest.raises(SystemExit):
            oc_session.main()
    assert len(seen) == 3


WATCH_LINE = "🔭 You are the watch: read [ap:DRIVZS] in full and follow it."


def test_the_watch_is_one_flag_its_page_tagged_mgr_watch_and_one_line_pointing_at_its_job(monkeypatch, watch_hooks):
    code, out, calls = sub(monkeypatch, kind="watch")
    assert code == 0 and [(f, v) for f, v, _ in calls] == [("anchor", "dock.create"), ("anchor", "point.capture")]
    dock, page = calls[0][2], calls[1][2]
    assert dock["topic"] == "Manager-Session-261-b — watch"
    assert page["name"] == "🟢 Sub-session 261-b · Residue + Board (written only by 261-b) — watch"
    assert page["tags"] == ["mgr-watch"]                                     # never #mgr-inbox: no program questions
    assert "- **Job:** the watch, [ap:DRIVZS]\n- **Watch:** this page carries `#mgr-watch`" in page["content"]
    assert "Inbox:" not in page["content"] and "inbox    :" not in out
    assert "watch    : #mgr-watch on the page" in out
    assert out.count(WATCH_LINE) == 1 and out.rstrip().endswith(WATCH_LINE)
    assert watch_hooks == [('open', '261-b', '9a9e0000-0000-4000-8000-000000000261')]
    code, out, calls = sub(monkeypatch, kind="watch", dry_run=True)
    assert calls == [] and f"the page tagged #mgr-watch, and print: {WATCH_LINE}" in out


@pytest.mark.parametrize("topic, want", [("tonight", "watch · tonight"), ("night watch", "night watch"),
                                         ("watch-list", "watch · watch-list")])
def test_the_watchs_topic_is_its_own_phrase(monkeypatch, topic, want):
    _, _, calls = sub(monkeypatch, kind="watch", topic=topic)
    assert calls[1][2]["name"].endswith(f" — {want}")


def test_another_open_watch_is_named_from_seats_tenure_not_page_tags(monkeypatch):
    async def existing_holder():
        return SimpleNamespace(title="Manager-Session-260-b", session="cc-260b", page="u-260b")
    monkeypatch.setattr(oc_session, "current_watch_holder", existing_holder)
    pages = [("261-a", "🟢", "🟢 Sub-session 261-a · Residue + Board — audit #mgr-inbox")]
    _, out, _ = sub(monkeypatch, kind="watch", pages=pages)
    assert "watch tenure currently held by Manager-Session-260-b (Seats)" in out
    assert "Manager-Session-261-b" in out
    assert "#mgr-inbox" not in out


def test_a_plain_sub_session_is_unchanged(monkeypatch):
    code, out, calls = sub(monkeypatch, topic="audit")
    page = calls[1][2]
    assert code == 0 and "tags" not in page and page["name"].endswith(" — audit")
    assert "Job:" not in page["content"] and "Inbox:" not in page["content"] and "#mgr-" not in out


def test_a_dry_run_writes_nothing_and_says_what_it_would_do(monkeypatch):
    code, out, calls = sub(monkeypatch, kind="watch", dry_run=True)
    assert code == 0 and calls == []
    assert "would create sub-Dock Manager-Session-261-b — watch" in out
    assert f"the page tagged #mgr-watch, and print: {WATCH_LINE}" in out


def test_also_open_reads_typed_seats_watch_tenure():
    holder = SimpleNamespace(title="Manager-Session-1000-a", session="cc-1000a", page="u-1000a")
    msg = oc_session.also_open(holder, "999-d", "mgr-watch")
    assert "Manager-Session-1000-a" in msg and "Manager-Session-999-d" in msg
    assert oc_session.also_open(None, "261-b", "mgr-watch") == ""
    same = SimpleNamespace(title="Manager-Session-261-b", session="cc-261b", page="u-261b")
    assert oc_session.also_open(same, "261-b", "mgr-watch") == ""
