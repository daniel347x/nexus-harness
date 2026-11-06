"""oc_managers: the one Manager picture behind `oc.sh managers` and `oc_steer --manager`, and Dan's steering rules on
it, offline. Workflowy, the Claude host and OpenCode are replaced by fixed pages, Dock rows and conversations."""
import asyncio
import io
import json
from contextlib import redirect_stdout

import pytest

import oc_common
import oc_managers

PAGES = [  # the container rows, as cached_children returns them
    {"name": "[ap:PG260A] 🟢 Sub-session 260-a · Residue + Board (written only by 260-a) — halt watch", "uuid": "u-260a"},
    {"name": "[ap:PG258C] 🟢 Sub-session 258-c · Residue + Board (written only by 258-c)", "uuid": "u-258c"},
    {"name": "[ap:PG258B] 🔚 Sub-session 258-b · Residue + Board (written only by 258-b) — audit", "uuid": "u-258b"},
    {"name": "[ap:PG259A] 🔚 Sub-session 259-a · Residue + Board (written only by 259-a)", "uuid": "u-259a"},
    {"name": "🟢 Sub-session 257-z · folded", "uuid": "u-257z", "completed": True},
    {"name": "[ap:BOARD1] 📋 something else", "uuid": "u-x"},
]
DOCKS = [{"name": "Manager-Session-259 #wfy-ns--local", "uuid": "dock-259"},
         {"name": "Manager-Session-260 #wfy-ns--local", "uuid": "dock-260-full-uuid"},
         {"name": "[ap:RES001] 📌 RESIDUE", "uuid": "res"}]


def conv(cid, *numbers, backend="claude", active=1.0, status="idle"):
    return {"id": cid, "backend": backend, "numbers": sorted(numbers), "title": "", "status": status,
            "busy": status == "busy", "active_at": active}


CONVS = {c["id"]: c for c in (
    conv("cc-0260", "260", status="busy", active=50), conv("cc-0260a", "260-a", active=40),
    conv("ses_0258c", "258-c", backend="opencode", active=30), conv("cc-0258b", "258-b", active=20),
    conv("cc-0259", "259", active=10), conv("cc-0259a", "259-a", active=9), conv("cc-worker", active=60))}


def state(*, current=True, session=None, caller=None, convs=None, ok=None):
    newest = oc_common.newest_session_row(DOCKS) if current else None
    return oc_managers.assemble(newest, oc_common.sub_session_pages(PAGES), CONVS if convs is None else convs,
                                ok or {"claude": True, "opencode": True},
                                caller or {"conversation": None, "backend": None, "manager": None, "numbers": []},
                                session=session)


# ------------------------------------------------------------------------------------ the pages and the newest Dock

def test_pages_are_read_once_for_the_guard_and_the_status():
    pages = oc_common.sub_session_pages(PAGES)
    assert [(p["id"], p["state"]) for p in pages] == [("258-b", "closed"), ("258-c", "open"), ("259-a", "closed"),
                                                     ("260-a", "open")]
    assert pages[-1] == {"id": "260-a", "state": "open", "parent": "260", "page": "[ap:PG260A]", "uuid": "u-260a",
                         "topic": "halt watch"}
    assert oc_common.live_page_ids(PAGES) == ["258-c", "260-a"]
    assert oc_common.newest_session_row(DOCKS)[0] == 260 and oc_common.newest_session_row([{"name": "x"}]) is None


# ------------------------------------------------------------------------------------ Dan's rules

def allowed(sender, target, **kw):
    return oc_managers.steer_rule(state(**kw), sender, target)


@pytest.mark.parametrize("sender, target", [
    ("260-a", "258-c"),   # an open sub-session → an open sub-session of another number
    ("258-b", "260-a"),   # a CLOSED sub-session → an open one
    ("260-a", "260"),     # a sub-session → the current primary
    ("258-b", "260"),     # a closed sub-session of an older primary → the current primary
    ("260", "260-a"),     # the current primary → an open sub-session
    ("259", "258-c"),     # an older primary → an open sub-session (only primary → primary is locked out)
])
def test_the_allowed_steers(sender, target):
    rule = allowed(sender, target)
    assert rule["allowed"] and not rule["reopen"] and rule["instead"] is None, rule


def test_the_current_primary_steers_a_closed_sub_session_and_tells_it_to_reopen():
    rule = allowed("260", "258-b")
    assert rule["allowed"] and rule["reopen"] and "reopen" in rule["why"]


@pytest.mark.parametrize("sender, target", [("259", "260"), ("260", "259"), ("259", "258")])
def test_one_primary_never_steers_another(sender, target):
    rule = allowed(sender, target)
    assert not rule["allowed"] and rule["short"] == "lockout" and rule["instead"] is None


@pytest.mark.parametrize("sender, target, short", [
    ("258-b", "259-a", "closed"),             # closed → closed
    ("258-b", "259", "no longer current"),    # closed → an older primary
    ("260-a", "259-a", "closed"),             # open → closed: the same refusal
    ("260-a", "259", "no longer current"),    # open → an older primary
    ("260-a", "257-z", "folded"),             # a folded page cannot be reopened
])
def test_a_sub_session_is_pointed_at_the_current_manager_instead(sender, target, short):
    rule = allowed(sender, target)
    assert not rule["allowed"] and rule["short"] == short and rule["instead"] == "260", rule
    cmd = oc_managers.steer_command(rule["instead"], sender, "my steer.md")
    assert cmd.endswith(f"oc.sh steer --manager 260 --session {sender} --file 'my steer.md' --asks")


def test_the_other_refusals():
    assert allowed("260", "257-z")["short"] == "folded" and allowed("260", "257-z")["instead"] is None
    assert "only the current Manager (260)" in allowed("259", "258-b")["why"]          # an older primary → closed
    assert allowed("260", "260")["short"] == "yourself" and allowed("260-a", "260-a")["short"] == "yourself"
    assert allowed("260-a", "261")["short"] == "no such session"
    assert allowed(None, "260")["short"] == "sender unknown"
    assert allowed("260-a", "260", current=False)["short"] == "UNKNOWN"
    assert allowed("260-a", "260a")["allowed"] is False                               # 260a = 260-a: yourself


# ------------------------------------------------------------------------------------ who is sending

def caller(cid, numbers, manager=True):
    return {"conversation": cid, "backend": "claude", "manager": manager, "numbers": numbers}


def test_the_sender_is_the_stamp_checked_against_its_own_conversation():
    cfg, flag = oc_common.CONFIG_SOURCE, "--session"
    s = state(caller=caller("cc-0260a", ["260-a"]))
    sender, line = oc_managers.sender_identity(s, "260", cfg)            # a sub-session that forgot --session
    assert sender is None and "Pass --session 260-a" in line
    assert oc_managers.sender_identity(s, "260-a", flag) == ("260-a", None)
    sender, line = oc_managers.sender_identity(s, "259", flag)           # explicit wins, with a warning
    assert sender == "259" and line.startswith("⚠️ acting as Manager-Session-259")
    worker = state(caller=caller("cc-worker", [], manager=False))
    sender, line = oc_managers.sender_identity(worker, "260", cfg)
    assert sender is None and "not a Manager conversation" in line and "--session" in line
    assert oc_managers.sender_identity(worker, "260-a", flag) == ("260-a", None)
    assert oc_managers.sender_identity(state(), "260", cfg) == ("260", None)   # a terminal: no conversation to check
    assert oc_managers.sender_identity(state(caller=caller("cc-0260", ["260"])), "260", cfg) == ("260", None)


# ------------------------------------------------------------------------------------ the target

def test_a_target_by_number_or_by_id():
    s = state()
    assert oc_managers.resolve_target(s, "258-c")[:2] == ("258-c", CONVS["ses_0258c"])
    assert oc_managers.resolve_target(s, "Manager-Session-260")[:2] == ("260", CONVS["cc-0260"])
    assert oc_managers.resolve_target(s, "cc-0259a")[:2] == ("259-a", CONVS["cc-0259a"])
    assert oc_managers.resolve_target(s, "ses_0258")[:2] == ("258-c", CONVS["ses_0258c"])   # a unique prefix
    assert oc_managers.resolve_target(s, "cc-025")[0] is None and "several" in oc_managers.resolve_target(s, "cc-025")[2]
    tid, _, why = oc_managers.resolve_target(s, "cc-nobody")
    assert tid is None and "is not a Manager conversation" in why and "--sid cc-nobody" in why
    tid, _, why = oc_managers.resolve_target(state(ok={"claude": False, "opencode": True}), "cc-nobody")
    assert tid is None and "UNKNOWN" in why
    tid, c, why = oc_managers.resolve_target(s, "cc-worker")            # a Manager carrying no number
    assert tid is None and c is CONVS["cc-worker"] and "by its number" in why
    assert oc_managers.resolve_target(s, "banana")[0] is None


def test_several_conversations_for_one_number_take_the_most_recently_active_and_say_so():
    convs = {**CONVS, "cc-0260old": conv("cc-0260old", "260", active=5)}
    s = state(convs=convs)
    assert s["sessions"][0]["conversation"]["id"] == "cc-0260" and s["sessions"][0]["others"] == ["cc-0260old"]
    assert any("2 conversations carry Manager-Session-260" in n for n in s["notes"])
    assert "2 conversations" in oc_managers.resolve_target(s, "260")[2]


# ------------------------------------------------------------------------------------ the status

def test_the_status_names_the_current_manager_its_sub_sessions_and_whom_the_caller_may_steer():
    s = state(session="258-b")
    text = oc_managers.render(s)
    assert text.splitlines()[0] == "Current Manager: Manager-Session-260 · Dock dock-260 · cc-0260 (Claude Code) · busy"
    assert "  🟢 open   260-a  of 260 · page [ap:PG260A] · cc-0260a (Claude Code) · idle — halt watch" in text
    assert "  🔚 closed 258-b  of 258 · page [ap:PG258B] · cc-0258b (Claude Code) · idle — audit" in text
    assert "ses_0258c (OpenCode)" in text
    assert "You: Manager-Session-258-b, a sub-session, 🔚 closed (by --session)" in text
    assert "You may steer: 260 ✅ · 258-c ✅ · 259-a ⛔ closed · 260-a ✅" in text
    # the status and the steer read the same rule
    assert s["may_steer"]["259-a"] == oc_managers.steer_rule(s, "258-b", "259-a")


def test_the_caller_from_its_own_conversation():
    env = {"CC_CONTEXT_EXECUTION_ID": "cc-0260a"}
    c = oc_managers.caller_of(CONVS, {"claude": True}, env, "claude")
    assert c == {"conversation": "cc-0260a", "backend": "claude", "manager": True, "numbers": ["260-a"]}
    s = state(caller=c)
    assert s["caller"]["id"] == "260-a" and "its own conversation cc-0260a" in oc_managers.render(s)
    w = oc_managers.caller_of(CONVS, {"claude": True}, {"CC_CONTEXT_EXECUTION_ID": "cc-elsewhere"}, "claude")
    assert w["manager"] is False
    assert "(cc-elsewhere is not a Manager conversation); pass --session" in oc_managers.render(state(caller=w))
    assert oc_managers.caller_of(CONVS, {"claude": False}, {"CC_CONTEXT_EXECUTION_ID": "cc-x"}, "claude")["manager"] is None
    assert "no CC_CONTEXT_EXECUTION_ID" in oc_managers.render(state())


def test_main_json_and_an_unknown_current_manager(monkeypatch):
    async def pages():
        return oc_common.newest_session_row(DOCKS), oc_common.sub_session_pages(PAGES)
    monkeypatch.setattr(oc_managers, "read_pages", pages)
    monkeypatch.setattr(oc_managers, "read_conversations", lambda: (CONVS, {"claude": True, "opencode": True}, []))
    import oc_doorbell
    monkeypatch.setattr(oc_doorbell, "nearest_runtime", lambda env: "claude")
    monkeypatch.setenv("CC_CONTEXT_EXECUTION_ID", "cc-0259a")
    out = io.StringIO()
    with redirect_stdout(out):
        assert oc_managers.main(["--json"]) == 0
    j = json.loads(out.getvalue())
    assert j["current"] == "260" and [s["id"] for s in j["sessions"]] == ["260", "258-b", "258-c", "259-a", "260-a"]
    assert j["caller"]["id"] == "259-a" and j["may_steer"]["260"]["allowed"] is True
    assert "conversations" not in j

    async def down():
        raise RuntimeError("daemon unreachable")
    monkeypatch.setattr(oc_managers, "read_pages", down)
    out = io.StringIO()
    with redirect_stdout(out):
        assert oc_managers.main(["--session", "260-a"]) == 1
    text = out.getvalue()
    assert text.startswith("Current Manager: UNKNOWN") and "Workflowy UNKNOWN (daemon unreachable)" in text
    assert "260 ⛔ UNKNOWN" not in text   # no current Manager: no sessions to list


def test_manager_state_reads_the_caller_by_its_runtime(monkeypatch):
    async def pages():
        return oc_common.newest_session_row(DOCKS), oc_common.sub_session_pages(PAGES)
    monkeypatch.setattr(oc_managers, "read_pages", pages)
    monkeypatch.setattr(oc_managers, "read_conversations", lambda: (CONVS, {"claude": True, "opencode": True}, ["n1"]))
    s = asyncio.run(oc_managers.manager_state(env={"CC_CONTEXT_EXECUTION_ID": "cc-0258b"}, runtime="claude"))
    assert s["current"] == "260" and s["caller"]["id"] == "258-b" and s["notes"] == ["n1"]
    assert s["may_steer"]["260"]["allowed"] and not s["may_steer"]["259-a"]["allowed"]
