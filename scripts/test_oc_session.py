"""oc_session sub and close, offline. `sub --halt-watch` and `sub --watch` (SUB_KINDS rows) start the halt watch and the
watch in the same writes: the topic, the page captured with its kind tag (#mgr-inbox, #mgr-watch), the one line pointing
at the job's page. `close` turns the page 🟢 → 🔚 and takes its kind tags off, so programs ask the current primary again
and the watch stops running there. Workflowy is a recording fake."""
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
    async def publish(action, session, page):
        calls.append((action, session, page))
    monkeypatch.setattr(oc_session, 'publish_watch', publish)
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


def test_closing_the_inbox_removes_its_tag(monkeypatch):
    code, out, calls = close(monkeypatch, "🟢 Sub-session 261-a · Residue + Board — halt watch #mgr-inbox")
    assert code == 0
    assert [(f, v) for f, v, _ in calls] == [("node", "update_emoji"), ("tag", "remove")]
    assert calls[1][2] == {"node_handle": "u-261a", "tags": ["mgr-inbox"]}
    assert "#mgr-inbox removed: programs ask the current primary again" in out


def test_closing_any_other_page_touches_no_tag(monkeypatch):
    code, out, calls = close(monkeypatch, "🟢 Sub-session 261-a · Residue + Board — audit #mgr-inboxes")
    assert code == 0 and [(f, v) for f, v, _ in calls] == [("node", "update_emoji")] and "mgr-inbox" not in out


def test_closing_the_watch_removes_its_tag_and_a_page_with_both_loses_both_in_one_call(monkeypatch):
    code, out, calls = close(monkeypatch, "🟢 Sub-session 261-a · Residue + Board — watch #mgr-watch")
    assert code == 0 and calls[1][2] == {"node_handle": "u-261a", "tags": ["mgr-watch"]}
    assert "#mgr-watch removed: the watch no longer runs here." in out and "programs ask" not in out
    code, out, calls = close(monkeypatch, "🟢 Sub-session 261-a · x #mgr-watch #mgr-inbox")
    assert [(f, v) for f, v, _ in calls] == [("node", "update_emoji"), ("tag", "remove")]
    assert calls[1][2]["tags"] == ["mgr-inbox", "mgr-watch"]
    assert "#mgr-inbox #mgr-watch removed: programs ask the current primary again; the watch no longer runs here." in out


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
    assert all(set(k) == {"topic", "tags", "page", "job", "line"} for k in oc_session.SUB_KINDS.values())
    seen = []

    async def fake(ctx, a):
        seen.append(a.kind)
        return 0
    monkeypatch.setattr(oc_session, "cmd_sub", fake)
    for argv in (["sub", "--halt-watch", "--dry-run"], ["sub", "--kind", "halt-watch"], ["sub"], ["sub", "--watch"],
                 ["sub", "--kind", "watch", "--topic", "night"]):
        monkeypatch.setattr(oc_session.sys, "argv", ["oc_session.py", *argv])
        assert oc_session.main() == 0
    assert seen == ["halt-watch", "halt-watch", None, "watch", "watch"]     # --halt-watch is --kind halt-watch …
    for argv in (["sub", "--halt-watch", "--watch"], ["sub", "--kind", "watch", "--halt-watch"]):
        monkeypatch.setattr(oc_session.sys, "argv", ["oc_session.py", *argv])
        with pytest.raises(SystemExit):                                      # one kind per sub-session
            oc_session.main()
    assert len(seen) == 5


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
    assert watch_hooks == [('starting', '261-b', '9a9e0000-0000-4000-8000-000000000261')]
    code, out, calls = sub(monkeypatch, kind="watch", dry_run=True)
    assert calls == [] and f"the page tagged #mgr-watch, and print: {WATCH_LINE}" in out


@pytest.mark.parametrize("topic, want", [("tonight", "watch · tonight"), ("night watch", "night watch"),
                                         ("halt watch overflow", "watch · halt watch overflow"),
                                         ("watch-list", "watch · watch-list")])
def test_the_watchs_topic_is_its_own_phrase_never_part_of_halt_watch(monkeypatch, topic, want):
    _, _, calls = sub(monkeypatch, kind="watch", topic=topic)
    assert calls[1][2]["name"].endswith(f" — {want}")


def test_another_open_watch_is_named_and_the_most_recent_runs(monkeypatch):
    pages = [("260-b", "🟢", "🟢 Sub-session 260-b · Residue + Board — watch #mgr-watch"),
             ("261-a", "🟢", "🟢 Sub-session 261-a · Residue + Board — halt watch #mgr-inbox")]   # the inbox: not a watch
    _, out, _ = sub(monkeypatch, kind="watch", pages=pages)
    assert ("⚠️  also open with #mgr-watch: 260-b. The most recent runs the watch: 261-b; the others stand down at "
            "their next wake until each closes or takes the tag off its page") in out
    assert "#mgr-inbox" not in out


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


def test_also_open_orders_by_number_then_letter():
    pages = [{"id": i, "state": "🟢", "name": f"🟢 Sub-session {i} #mgr-inbox"} for i in ("999-c", "1000-a")]
    assert "1000-a, not 999-d" in oc_session.also_open(pages, "999-d", "mgr-inbox")
    assert oc_session.also_open(pages, "999-d", "mgr-watch") == ""        # each tag on its own
    assert oc_session.also_open([], "261-b", "mgr-inbox") == ""
