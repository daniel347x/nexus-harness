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
    ("259", "258-c"),     # an older primary → an open sub-session
    ("259", "260"),       # an older primary → the current primary
    ("260", "259"),       # the current primary → an older primary
    ("259", "258"),       # an older primary → another older primary
    ("258-b", "259"),     # a closed sub-session → an older primary
    ("260-a", "259"),     # an open sub-session → an older primary
    ("258-b", "259-a"),   # a closed sub-session → another closed sub-session
    ("260-a", "259-a"),   # an open sub-session → a closed sub-session
    ("259", "258-b"),     # an older primary → a closed sub-session
])
def test_the_allowed_steers(sender, target):
    rule = allowed(sender, target)
    assert rule["allowed"] and not rule["reopen"] and rule["instead"] is None, rule


def test_the_current_primary_steers_a_closed_sub_session_and_tells_it_to_reopen():
    rule = allowed("260", "258-b")
    assert rule["allowed"] and rule["reopen"] and "reopen" in rule["why"]


def test_an_older_primary_target_is_allowed_with_its_status_and_the_current_manager_named():
    rule = allowed("260", "259")
    assert rule["allowed"] and rule["short"] == "older Manager"
    assert rule["why"] == "Manager-Session-259 is no longer the current Manager (Manager-Session-260 is)"


@pytest.mark.parametrize("sender, target, short", [
    ("260-a", "257-z", "folded"),             # a folded page cannot be reopened
    ("258-b", "257-z", "folded"),
])
def test_a_sub_session_is_pointed_at_the_current_manager_instead(sender, target, short):
    rule = allowed(sender, target)
    assert not rule["allowed"] and rule["short"] == short and rule["instead"] == "260", rule
    cmd = oc_managers.steer_command(rule["instead"], sender, "my steer.md")
    assert cmd.endswith(f"oc.sh steer --manager 260 --session {sender} --file 'my steer.md' --asks")


def test_the_other_refusals():
    assert allowed("260", "257-z")["short"] == "folded" and allowed("260", "257-z")["instead"] is None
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
    sender, line = oc_managers.sender_identity(worker, "260-a", flag)    # a borrowed stamp (probes E and F)
    assert sender is None and "never acts as a Manager" in line and "Drop --session" in line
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
    assert "You may steer: 260 ✅ · 258-c ✅ · 259-a ✅ · 260-a ✅" in text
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
    assert s["may_steer"]["260"]["allowed"] and s["may_steer"]["259-a"]["allowed"]


# ------------------------------------------------------------------------------------ who is calling: identity

def claude_caller(cid="cc-1234abcd-0000-4000-8000-000000000001"):
    return {"conversation": cid, "backend": "claude", "manager": False, "numbers": []}


def opencode_caller(sid="ses_abc123"):
    return {"conversation": sid, "backend": "opencode", "manager": False, "numbers": []}


def test_identity_from_a_claude_host_record():
    ident = oc_managers.identity_of
    c = claude_caller()
    conductor = ident(c, {"role": "conductor", "program": "[ap:PROG01]",
                          "labels": {"kind": "conductor", "registry_n": 20}})
    assert (conductor["kind"], conductor["label"], conductor["reply"], conductor["conductor_n"]) == (
        "conductor", "Conductor -020 of [ap:PROG01]", 'oc.sh steer "[ap:PROG01]"', 20)
    worker = ident(c, {"role": "worker", "program": "[ap:PROG01]", "socket": "[ap:SOCK01]",
                       "labels": {"kind": "seat", "conductor_n": 20}})
    assert (worker["kind"], worker["label"], worker["program"], worker["socket"]) == (
        "worker", "worker on [ap:SOCK01]", "[ap:PROG01]", "[ap:SOCK01]")
    assert worker["reply"] == 'oc.sh steer "[ap:PROG01]" --sid cc-1234abcd'
    lead = ident(c, {"role": "worker", "program": "[ap:PROG01]", "socket": "[ap:SOCK02]",
                     "labels": {"kind": "seat", "seat_role": "lead"}})
    assert (lead["kind"], lead["label"]) == ("lead seat", "lead seat on [ap:SOCK02]")
    helper = ident(c, {"role": "helper", "program": None, "socket": "[ap:HELP01]", "parent": "cc-lead0001-x"})
    assert (helper["kind"], helper["label"], helper["lead"]) == ("helper", "helper on [ap:HELP01]", "cc-lead0001-x")
    fork = ident(c, {"role": "worker", "labels": {"kind": "fork", "fork_source": "manager", "manager_session": "261"}})
    assert (fork["kind"], fork["label"], fork["stamp"], fork["fork"], fork["reply"]) == (
        "session", "session cc-1234abcd", "261", True, None)
    assert ident(c, {"role": "worker", "labels": {"kind": "fork"}})["fork"]      # no manager_session label: still a fork
    assert ident(c, {"role": "Manager"})["kind"] == "manager"
    for caller, record in ((c, None), ({**c, "manager": None}, None), ({**c, "manager": None}, {}),
                           ({**c, "manager": None}, {"labels": {"kind": "conductor", "registry_n": 3}})):
        unread = ident(caller, record)                           # a session id, its own record unread (or no role)
        assert (unread["kind"], unread["label"], unread["unread"], unread["manager"], unread["reply"]) == (
            "session", "session cc-1234abcd", True, False, None), (caller, record)
    assert ident({"conversation": None, "backend": None, "manager": None, "numbers": []}, None)["kind"] == "unknown"


def test_a_worker_lead_seat_or_helper_is_never_labelled_a_conductor():
    c, o = claude_caller(), opencode_caller()
    for record in ({"role": "worker", "program": "[ap:PROG01]", "socket": "[ap:SOCK01]",
                    "labels": {"kind": "conductor", "registry_n": 20}},
                   {"role": "worker", "program": "[ap:PROG01]", "socket": "[ap:SOCK02]",
                    "labels": {"kind": "conductor", "seat_role": "lead", "registry_n": 20}},
                   {"role": "helper", "socket": "[ap:HELP01]", "labels": {"kind": "conductor", "registry_n": 20}},
                   {"role": "base", "program": "[ap:PROG01]", "labels": {"kind": "conductor", "registry_n": 20}}):
        who = oc_managers.identity_of(c, record)                 # Claude: the host's role decides
        assert who["kind"] != "conductor" and not who["label"].startswith("Conductor"), record
    for session in ({"id": "ses_x", "agent": "conductor", "title": "[ap:PROG01]-003 · x",
                     "metadata": {"kind": "seat", "program": "[ap:PROG01]", "socket": "[ap:SOCK01]"}},
                    {"id": "ses_x", "agent": "conductor", "metadata": {"kind": "helper", "socket": "[ap:HELP01]"}},
                    {"id": "ses_x", "agent": "conductor", "metadata": {"seat_role": "lead", "socket": "[ap:SOCK02]"}},
                    {"id": "ses_x", "agent": "conductor", "parentID": "ses_parent", "title": "[ap:PROG01]-003 · x"}):
        who = oc_managers.identity_of(o, session)                # OpenCode: a seat kind or a parent wins over agent
        assert who["kind"] != "conductor" and not who["label"].startswith("Conductor"), session


def test_identity_from_an_opencode_session():
    ident, c = oc_managers.identity_of, opencode_caller()
    conductor = ident(c, {"id": "ses_abc123", "agent": "conductor", "title": "[ap:PROG01]-003 · the program",
                          "metadata": {"kind": "conductor", "program": "[ap:PROG01]", "conductor_n": 3}})
    assert conductor["label"] == "Conductor -003 of [ap:PROG01]"
    legacy = ident(c, {"id": "ses_abc123", "agent": "conductor", "title": "[ap:PROG01]-002 · an old Conductor"})
    assert legacy["label"] == "Conductor -002 of [ap:PROG01]"   # no metadata: the title
    seat = ident(c, {"id": "ses_abc123", "title": "[ap:PROG01] ▸ worker · U3",
                     "metadata": {"kind": "seat", "program": "[ap:PROG01]", "socket": "SOCK01"}})
    assert (seat["kind"], seat["label"]) == ("worker", "worker on [ap:SOCK01]")
    helper = ident(c, {"id": "ses_abc123", "metadata": {"kind": "helper", "socket": "[ap:H1]", "parent_seat": "cc-x"}})
    assert (helper["kind"], helper["lead"]) == ("helper", "cc-x")
    child = ident(c, {"id": "ses_abc123", "parentID": "ses_parent", "title": "Implement U7 (@qwen3-max subagent)"})
    assert (child["kind"], child["label"]) == ("worker", "session ses_abc123")   # no socket: its id
    assert ident(c, {"id": "ses_abc123", "agent": "manager"})["kind"] == "manager"
    adhoc = ident(c, {"id": "ses_abc123", "agent": "build"})
    assert (adhoc["kind"], adhoc["fork"]) == ("session", False)                 # an ad-hoc session: never a relay
    fork = ident(c, {"id": "ses_abc123", "metadata": {"kind": "fork", "fork_source": "manager", "manager_session": "261"}})
    assert (fork["kind"], fork["fork"], fork["stamp"]) == ("session", True, "261")


def test_caller_identity_reads_only_its_own_record_and_never_for_a_known_manager():
    reads = []

    def read(backend, cid):
        reads.append((backend, cid))
        return {"role": "conductor", "program": "[ap:PROG01]", "labels": {"registry_n": 1}}
    who = oc_managers.caller_identity({"CC_CONTEXT_EXECUTION_ID": "cc-0c0d0001-aaaa"}, runtime="claude", read=read)
    assert who["kind"] == "conductor" and reads == [("claude", "cc-0c0d0001-aaaa")]
    who = oc_managers.caller_identity({"CC_CONTEXT_EXECUTION_ID": "cc-0260"}, runtime="claude", convs=CONVS,
                                      ok={"claude": True}, read=read)
    assert who["kind"] == "manager" and who["numbers"] == ["260"] and len(reads) == 1
    assert oc_managers.caller_identity({}, runtime=None, read=read)["kind"] == "unknown" and len(reads) == 1


# ------------------------------------------------------------------------------------ the rule table, non-Managers

CONDUCTOR = oc_managers.identity_of(claude_caller(), {"role": "conductor", "program": "[ap:PROG01]",
                                                      "labels": {"registry_n": 20}})
WORKER = oc_managers.identity_of(claude_caller(), {"role": "worker", "program": "[ap:PROG01]", "socket": "[ap:SOCK01]"})
HELPER = oc_managers.identity_of(claude_caller(), {"role": "helper", "socket": "[ap:H1]", "parent": "cc-lead0001-x"})
DIRECT = oc_managers.identity_of(claude_caller(), {"role": "worker", "program": None, "socket": "[ap:JOB01]"})
FORK = oc_managers.identity_of(claude_caller(), {"role": "worker", "labels": {"kind": "fork", "manager_session": "260"}})
UNREAD = oc_managers.identity_of({**claude_caller(), "manager": None}, None)


@pytest.mark.parametrize("who, target, allowed, short", [
    (CONDUCTOR, "260", True, "current Manager"),        # the current primary
    (CONDUCTOR, "260-a", True, "open"),                 # an open sub-session
    (CONDUCTOR, "258-b", False, "closed"),              # a closed one: pointed at the current Manager
    (CONDUCTOR, "259", False, "no longer current"),     # an older primary: the same
    (CONDUCTOR, "257-z", False, "folded"),
    (FORK, "260", True, "current Manager"),             # a Manager's fork: current primary or open sub-sessions
    (FORK, "258-b", False, "closed"),
    (FORK, "259", False, "no longer current"),
    (DIRECT, "260-a", True, "open"),                    # a Manager-direct quick worker (no program): the same
    (WORKER, "260", True, "current Manager"),           # a program's worker, lead seat or helper: the same
    (WORKER, "260-a", True, "open"),
    (WORKER, "258-b", False, "closed"),
    (HELPER, "260", True, "current Manager"),
    (HELPER, "259", False, "no longer current"),
    (UNREAD, "260", True, "current Manager"),           # a session known only by its id: the same
])
def test_the_rule_table_for_non_manager_senders(who, target, allowed, short):
    rule = oc_managers.steer_rule(state(caller=who), None, target, who=who)
    assert (rule["allowed"], rule["short"]) == (allowed, short), rule
    if short in ("closed", "no longer current", "folded"):
        assert rule["instead"] == "260"
        assert oc_managers.steer_command("", None, "q.md").endswith("oc.sh steer --manager --file q.md --asks")


def test_an_unknown_sender_keeps_todays_rule_and_a_non_manager_status_shows_its_label():
    assert oc_managers.steer_rule(state(), None, "260")["short"] == "sender unknown"
    s = state(caller=CONDUCTOR)
    text = oc_managers.render(s)
    assert "You: Conductor -020 of [ap:PROG01] (cc-1234abcd-0000-4000-8000-000000000001, not a Manager)" in text
    assert s["may_steer"]["260"]["allowed"] and not s["may_steer"]["259-a"]["allowed"]
    w = oc_managers.render(state(caller=WORKER))
    assert "You: worker on [ap:SOCK01]" in w and "current primary or open sub-sessions only, never a ruling" in w
    assert "You may steer: " in w and "260 ✅" in w
    u = oc_managers.render(state(caller=UNREAD))
    assert "You: session cc-1234abcd (" in u and "its own record could not be read" in u


# ------------------------------------------------------------------------------------ the Manager on duty

INBOX = [{"name": "[ap:PG260A] 🟢 Sub-session 260-a · Residue + Board (written only by 260-a) — halt watch #mgr-inbox",
          "uuid": "u-260a"}] + PAGES[1:]


def duty_state(pages=INBOX, convs=None):
    return oc_managers.assemble(oc_common.newest_session_row(DOCKS), oc_managers.pages_of(pages),
                                CONVS if convs is None else convs, {"claude": True, "opencode": True},
                                {"conversation": None, "backend": None, "manager": None, "numbers": []})


def test_the_inbox_tag_is_read_off_the_page_name():
    pages = oc_managers.pages_of(INBOX)
    assert [p["id"] for p in pages if p["inbox"]] == ["260-a"]
    assert next(p for p in pages if p["id"] == "260-a")["topic"] == "halt watch"   # the tag stays out of the topic
    assert not any(p["inbox"] for p in oc_managers.pages_of(PAGES))
    assert not oc_managers.pages_of([{"name": "🟢 Sub-session 261-a · x #mgr-inboxes", "uuid": "u"}])[0]["inbox"]


def test_the_manager_on_duty_is_the_inbox_then_the_primary_then_nobody():
    duty = oc_managers.current_target(duty_state())
    assert duty["id"] == "260-a" and duty["conversation"]["id"] == "cc-0260a" and "#mgr-inbox" in duty["how"]
    assert oc_managers.current_target(duty_state(), manager=True)["id"] == "260"     # a Manager: the primary
    plain = oc_managers.current_target(duty_state(PAGES))
    assert plain["id"] == "260" and plain["warnings"] == []
    assert plain["how"] == "the current primary, as no inbox is open (no open sub-session carries #mgr-inbox)"
    closed = [{"name": "[ap:PG260A] 🔚 Sub-session 260-a · Residue + Board — halt watch #mgr-inbox", "uuid": "u-260a"}]
    assert oc_managers.current_target(duty_state(closed + PAGES[1:]))["id"] == "260"   # a closed page is no inbox
    gone = {k: v for k, v in CONVS.items() if k != "cc-0260a"}
    skipped = oc_managers.current_target(duty_state(convs=gone))
    assert skipped["id"] == "260"
    assert skipped["how"] == "the current primary, as no inbox can be reached (the inbox 260-a has no conversation)"
    opening = {k: v for k, v in CONVS.items() if k != "cc-0260"}                 # the newest Dock, no conversation yet
    assert oc_managers.current_target(duty_state(convs=opening))["id"] == "260-a"     # the inbox still answers
    nobody = oc_managers.current_target(duty_state(PAGES, convs=opening))
    assert nobody["id"] is None and "no conversation carries Manager-Session-260" in nobody["why"]
    assert nobody["why"].endswith("decide by your HALT table, or HALT as before; nothing was sent")
    assert oc_managers.current_target(state(current=False))["id"] is None


def test_several_inboxes_take_the_most_recent_with_a_warning_naming_the_others():
    pages = INBOX + [{"name": "[ap:PG260B] 🟢 Sub-session 260-b · Residue + Board #mgr-inbox", "uuid": "u-260b"}]
    convs = {**CONVS, "cc-0260b": conv("cc-0260b", "260-b", active=1)}
    duty = oc_managers.current_target(duty_state(pages, convs))
    assert duty["id"] == "260-b"     # by session number, never by activity (260-a was active more recently)
    assert duty["warnings"] == ["several inboxes: 2 open sub-sessions carry #mgr-inbox (260-b, 260-a). The most recent, "
                                "260-b, takes the programs' questions; 260-a gets none until it closes or takes the tag "
                                "off its page"]
    text = oc_managers.render(duty_state(pages, convs))
    assert "Programs ask: Manager-Session-260-b, the program inbox" in text
    assert "\n  ⚠️  several inboxes: 2 open sub-sessions carry #mgr-inbox (260-b, 260-a)." in text
    assert oc_managers.public(duty_state(pages, convs))["programs_ask"]["warnings"] == duty["warnings"]
    assert oc_managers.current_target(duty_state(pages, convs), manager=True)["warnings"] == []   # a Manager: no inbox


def test_the_most_recent_is_by_number_then_letter_and_an_earlier_primarys_sub_session_is_an_inbox():
    def page(sid, ap):
        return {"name": f"[ap:{ap}] 🟢 Sub-session {sid} · Residue + Board #mgr-inbox", "uuid": "u-" + sid}
    pages = [page("999-c", "PG999C"), page("1000-a", "PG1000A"), page("260-a", "PG260A")]
    convs = {**CONVS, "cc-0999c": conv("cc-0999c", "999-c"), "cc-1000a": conv("cc-1000a", "1000-a")}
    duty = oc_managers.current_target(duty_state(pages, convs))
    assert duty["id"] == "1000-a" and "(1000-a, 999-c, 260-a)" in duty["warnings"][0]
    assert "999-c, 260-a get none until each closes or takes the tag off its page" in duty["warnings"][0]
    # Manager-Session-260 is the newest Dock here, but an inbox of an earlier primary (258-c) is just as valid
    older = [{"name": "[ap:PG258C] 🟢 Sub-session 258-c · Residue + Board (written only by 258-c) #mgr-inbox",
              "uuid": "u-258c"}] + [p for p in PAGES if p["uuid"] != "u-258c"]
    s = duty_state(older)
    assert oc_managers.current_target(s)["id"] == "258-c" and s["current"] == "260"


def test_the_newest_inbox_without_a_conversation_is_skipped_for_the_next():
    pages = INBOX + [{"name": "[ap:PG260B] 🟢 Sub-session 260-b · Residue + Board #mgr-inbox", "uuid": "u-260b"}]
    duty = oc_managers.current_target(duty_state(pages))           # 260-b has no conversation
    assert duty["id"] == "260-a" and "The most recent, 260-a, takes" in duty["warnings"][0]
    gone = {k: v for k, v in CONVS.items() if k != "cc-0260a"}
    none = oc_managers.current_target(duty_state(pages, gone))     # neither has one: the primary, and it says why
    assert none["id"] == "260" and none["warnings"][0].endswith("None has a conversation")
    assert "the inbox 260-b has no conversation; the inbox 260-a has no conversation" in none["how"]


def test_a_closed_page_still_tagged_is_never_the_inbox_and_the_status_says_so():
    closed = [{"name": "[ap:PG258B] 🔚 Sub-session 258-b · Residue + Board — audit #mgr-inbox", "uuid": "u-258b"}]
    s = duty_state(closed + [p for p in PAGES if p["uuid"] != "u-258b"])
    assert oc_managers.current_target(s)["id"] == "260"
    assert ("(note: 🔚 closed 258-b still carries #mgr-inbox: never the inbox while closed, but reopened it would be "
            "(take the tag off its page))") in oc_managers.render(s)


def test_primary_is_the_current_primary_itself_never_the_inbox():
    for manager in (False, True):                     # a Conductor's or a Manager's `--manager primary`
        duty = oc_managers.current_target(duty_state(), manager=manager, primary=True)
        assert duty["id"] == "260" and duty["conversation"]["id"] == "cc-0260" and duty["warnings"] == []
        assert duty["how"] == "the current primary (`--manager primary`)"
    pages = INBOX + [{"name": "[ap:PG260B] 🟢 Sub-session 260-b · Residue + Board #mgr-inbox", "uuid": "u-260b"}]
    assert oc_managers.current_target(duty_state(pages), primary=True)["warnings"] == []   # no inbox, no inbox warning
    opening = {k: v for k, v in CONVS.items() if k != "cc-0260"}                 # no live primary: never the inbox
    none = oc_managers.current_target(duty_state(convs=opening), primary=True)
    assert none["id"] is None and "no conversation carries Manager-Session-260" in none["why"]
    assert none["why"].endswith(oc_managers.UNREACHED)                          # a Conductor: its HALT table
    none = oc_managers.current_target(duty_state(convs=opening), manager=True, primary=True)
    assert none["why"].endswith("nothing was sent: keep the message, say it in your own chat, and send it again at "
                                "your next wake")                               # a Manager: keep it for the next wake


def test_a_watch_or_halt_watch_of_an_earlier_primary_steers_the_current_primary():
    for sender in ("258-c", "258-b", "260-a"):        # open or closed, of an earlier primary or the current one
        assert oc_managers.steer_rule(duty_state(), sender, "260")["allowed"]
    assert oc_managers.steer_rule(duty_state(), "260", "260")["short"] == "yourself"   # the primary itself: refused


WATCHES = [{"name": "[ap:PG260B] 🟢 Sub-session 260-b · Residue + Board — watch #mgr-watch", "uuid": "u-260b"}]


def test_selected_page_is_not_coverage_and_bridge_projection_checks_freshness():
    s = duty_state(PAGES + WATCHES)
    assert not s['watch']['covering'] and s['watch']['health'] == 'unknown'
    coverage = {'selected': '260-b', 'observed_at': 1000, 'health': 'covering', 'covering': True, 'revision': 7}
    assert oc_managers.watch_health(s, coverage, 1001)['covering']
    assert not oc_managers.watch_health(s, coverage, 1121)['covering']
    assert not oc_managers.watch_health(s, {**coverage, 'selected': '258-a'}, 1001)['covering']
    assert 'Coverage: unknown' in oc_managers.render(s)


def test_the_watch_tag_is_read_off_the_page_name_and_never_makes_an_inbox():
    pages = oc_managers.pages_of(INBOX + WATCHES)
    assert [p["id"] for p in pages if p["watch"]] == ["260-b"] and [p["id"] for p in pages if p["inbox"]] == ["260-a"]
    assert next(p for p in pages if p["id"] == "260-b")["topic"] == "watch"
    assert not oc_managers.pages_of([{"name": "🟢 Sub-session 261-a · x #mgr-watches", "uuid": "u"}])[0]["watch"]
    convs = {**CONVS, "cc-0260b": conv("cc-0260b", "260-b", active=99)}
    assert oc_managers.current_target(duty_state(PAGES + WATCHES, convs))["id"] == "260"   # a watch takes no questions


def test_the_watch_is_the_most_recent_open_page_carrying_mgr_watch():
    assert oc_managers.current_watch(duty_state())["id"] is None
    one = oc_managers.current_watch(duty_state(INBOX + WATCHES))
    assert one["id"] == "260-b" and one["others"] == [] and one["warnings"] == [] and one["conversation"] is None
    pages = INBOX + WATCHES + [
        {"name": "[ap:PG258A] 🟢 Sub-session 258-a · Residue + Board — watch #mgr-watch", "uuid": "u-258a"},
        {"name": "[ap:PG259B] 🔚 Sub-session 259-b · Residue + Board — watch #mgr-watch", "uuid": "u-259b"}]   # closed
    several = oc_managers.current_watch(duty_state(pages))
    assert several["id"] == "260-b" and several["others"] == ["258-a"]
    assert several["warnings"] == ["several watches: 2 open sub-sessions carry #mgr-watch (260-b, 258-a). The most "
                                   "recent, 260-b, runs; 258-a stands down at its next wake (no re-arm) until Dan "
                                   "closes it"]
    s = duty_state(pages)
    assert ("(note: 🔚 closed 259-b still carries #mgr-watch: never the watch while closed, but reopened it would be "
            "(take the tag off its page))") in oc_managers.render(s)
    assert oc_managers.public(s)["watch"]["id"] == "260-b"


def test_the_status_shows_the_watch_and_tells_an_older_one_to_stand_down():
    pages = INBOX + WATCHES + [{"name": "[ap:PG258A] 🟢 Sub-session 258-a · Residue + Board — watch #mgr-watch",
                                "uuid": "u-258a"}]
    convs = {**CONVS, "cc-0260b": conv("cc-0260b", "260-b"), "cc-0258a": conv("cc-0258a", "258-a")}

    def render(session=None):
        return oc_managers.render(oc_managers.assemble(
            oc_common.newest_session_row(DOCKS), oc_managers.pages_of(pages), convs, {"claude": True, "opencode": True},
            {"conversation": None, "backend": None, "manager": None, "numbers": []}, session=session))
    text = render("258-a")
    assert "260-b  of 260 · page [ap:PG260B] · cc-0260b (Claude Code) · idle — watch · 🔭 watch (#mgr-watch)" in text
    assert "260-a  of 260 · page [ap:PG260A] · cc-0260a (Claude Code) · idle — halt watch · 📥 inbox (#mgr-inbox)\n" in text
    assert "\nWatch: sub-session 260-b (#mgr-watch) · cc-0260b (Claude Code) · idle\n  ⚠️  several watches: 2" in text
    assert ("You: Manager-Session-258-a, a sub-session, 🟢 open (by --session) · ⚠️ not the running watch (260-b is): "
            "stand down, no re-arm") in text
    assert "not the running watch" not in render("260-b") and "not the running watch" not in render("260")
    assert ("Watch: none open (no open sub-session carries #mgr-watch; `oc.sh session sub --watch` starts one)"
            in oc_managers.render(duty_state()))


def test_the_allocator_line_sits_under_the_watch_and_rides_in_the_json():
    s = duty_state()
    assert "Allocator:" not in oc_managers.render(s)          # a directory read without it prints no line
    s["allocator"] = {"status": "covering", "session": "cc-alloc1", "title": "Allocator-001", "page": "[ap:Z2LHDI]",
                      "reason": "last wake 2026-11-18 12:40 UTC; next 2026-11-18 13:30 UTC", "host": "alive (ready)"}
    text = oc_managers.render(s)
    assert ("\nAllocator: covering · Allocator-001 cc-alloc1 · page [ap:Z2LHDI] · last wake 2026-11-18 12:40 UTC; "
            "next 2026-11-18 13:30 UTC · host: alive (ready)\n") in text
    assert text.index("Watch:") < text.index("Allocator:")
    assert oc_managers.public(s)["allocator"]["status"] == "covering"
    s["allocator"] = {"status": "unknown", "session": None, "reason": "unreadable (boom)"}
    assert "\nAllocator: unknown · none · unreadable (boom)\n" in oc_managers.render(s)


def test_one_page_marked_as_both_kinds_is_both_with_a_note():
    both = [{"name": "[ap:PG260A] 🟢 Sub-session 260-a · Residue + Board — halt watch #mgr-inbox #mgr-watch",
             "uuid": "u-260a"}] + PAGES[1:]
    s = duty_state(both)
    assert oc_managers.current_target(s)["id"] == "260-a" and oc_managers.current_watch(s)["id"] == "260-a"
    text = oc_managers.render(s)
    assert "· 📥 inbox (#mgr-inbox) · 🔭 watch (#mgr-watch)" in text
    assert ("(note: 260-a carries both #mgr-inbox and #mgr-watch: the inbox and the watch both, as tagged; the two are "
            "meant to be separate sub-sessions") in text
    assert "open the watch with `oc.sh session sub --watch`)" in text


def test_the_status_says_whom_programs_ask():
    text = oc_managers.render(duty_state())
    assert "260-a  of 260 · page [ap:PG260A] · cc-0260a (Claude Code) · idle — halt watch · 📥 inbox (#mgr-inbox)" in text
    assert ("Programs ask: Manager-Session-260-a, the program inbox, sub-session 260-a (#mgr-inbox) · cc-0260a "
            "(Claude Code) · idle (bare `oc.sh steer --manager`)") in text
    assert "⚠️" not in text
    assert ("Programs ask: Manager-Session-260, the current primary, as no inbox is open (no open sub-session carries "
            "#mgr-inbox) · cc-0260 (Claude Code) · busy") in oc_managers.render(state())
    assert oc_managers.public(duty_state())["programs_ask"]["id"] == "260-a"


# ------------------------------------------------------------------------------------ the inbox agent (oc_inbox_agent)

def inbox_state(status="covering", pages=INBOX, caller=None):
    agent = {"status": status, "session": "ses_inbox1", "title": "Inbox-001", "page": "[ap:INBX01]",
             "reason": "last wake 2026-11-19 07:00 UTC", "last_wake_at": 1.0, "host": None}
    return oc_managers.assemble(oc_common.newest_session_row(DOCKS), oc_managers.pages_of(pages), CONVS,
                                {"claude": True, "opencode": True},
                                caller or {"conversation": None, "backend": None, "manager": None, "numbers": []},
                                inbox=agent)


def test_the_inbox_agent_is_the_manager_on_duty_while_it_covers_and_today_s_route_otherwise():
    s = inbox_state()
    duty = oc_managers.current_target(s)
    assert (duty["id"], duty["kind"], duty["conversation"]["id"]) == ("inbox", "inbox", "ses_inbox1")
    assert duty["how"].startswith("the inbox agent Inbox-001 (covering): it settles bookkeeping itself")
    assert duty["warnings"] == ["the inbox agent Inbox-001 takes the programs' messages; the open #mgr-inbox "
                                "sub-session 260-a gets none while it covers"]
    assert duty["inbox"] == {"session": "ses_inbox1", "title": "Inbox-001", "page": "[ap:INBX01]",
                             "status": "covering", "reason": "last wake 2026-11-19 07:00 UTC", "backend": "opencode"}
    assert oc_managers.current_target(s, manager=True)["id"] == "260"              # a Manager: the primary
    assert oc_managers.current_target(s, primary=True)["id"] == "260"              # --manager primary: the primary
    assert oc_managers.current_target(s, primary=True, allocator=True)["id"] == "inbox"   # the allocator's notices
    assert oc_managers.current_target(inbox_state("starting"))["id"] == "inbox"
    for fallen in ("overdue", "stopped", "unknown"):
        assert oc_managers.current_target(inbox_state(fallen))["id"] == "260-a"   # exactly as today
        assert oc_managers.current_target(inbox_state(fallen), primary=True, allocator=True)["id"] == "260"
    assert oc_managers.current_target(inbox_state("overdue", pages=PAGES))["id"] == "260"
    assert oc_managers.current_target(duty_state())["id"] == "260-a"               # a directory read without it


def test_the_inbox_handle_reaches_the_registered_inbox_unless_it_stood_down():
    overdue = oc_managers.inbox_target(inbox_state("overdue"))
    assert overdue["id"] == "inbox" and overdue["warnings"] == [
        "the inbox agent is overdue: last wake 2026-11-19 07:00 UTC"]
    stopped = oc_managers.inbox_target(inbox_state("stopped"))
    assert stopped["id"] is None and stopped["why"].startswith("no inbox agent covers (stopped")


def test_the_status_names_the_inbox_agent_on_its_own_line_and_where_programs_ask():
    s = inbox_state()
    text = oc_managers.render(s)
    assert ("Programs ask: the inbox agent Inbox-001 (covering): it settles bookkeeping itself and batches the rest "
            "to the primary about every 15 minutes (hourly while Claude runs hot) · ses_inbox1 (OpenCode) · covering "
            "(bare `oc.sh steer --manager`; the allocator's notices too)") in text
    assert "\nInbox: covering · Inbox-001 ses_inbox1 · page [ap:INBX01] · last wake 2026-11-19 07:00 UTC\n" in text
    assert text.index("Watch:") < text.index("Inbox:")
    j = oc_managers.public(s)
    assert j["inbox_agent"]["status"] == "covering" and j["programs_ask"]["id"] == "inbox"
    assert "Inbox:" not in oc_managers.render(duty_state())


def test_a_registered_inbox_session_calls_as_inbox_n_and_may_reach_the_primary():
    import oc_inbox_agent
    oc_inbox_agent.start("[ap:INBX01]", launcher=lambda page, title, agent, target: "ses_inbox1", check_host=False)
    read = oc_managers.identity_of(opencode_caller("ses_inbox1"), {"id": "ses_inbox1", "agent": "quick-grok47sub-high",
                                                                   "metadata": {"kind": "seat", "socket": "[ap:INBX01]"}})
    assert read["kind"] == "worker"
    who = oc_managers.as_inbox(read)
    assert (who["kind"], who["label"], who["socket"], who["program"], who["reply"]) == (
        "inbox", "Inbox-001", "[ap:INBX01]", None, "oc.sh steer --manager")
    assert oc_managers.kind_of(who) in oc_managers.NON_MANAGER
    assert oc_managers.steer_rule(duty_state(), None, "260", who=who)["allowed"]
    other = oc_managers.identity_of(opencode_caller("ses_other"), {"id": "ses_other", "metadata": {"kind": "seat"}})
    assert oc_managers.as_inbox(other) is other


# ------------------------------------------------------------------------------------ the inbox agent as the watch

def test_the_inbox_agent_runs_the_watch_only_while_no_page_is_open():
    s = inbox_state()
    watch = oc_managers.current_watch(s)
    assert (watch["id"], watch["kind"], watch["conversation"]["id"]) == ("inbox", "inbox", "ses_inbox1")
    assert watch["inbox"]["title"] == "Inbox-001" and watch["others"] == [] and watch["warnings"] == []
    assert oc_managers.current_watch(inbox_state("overdue"))["id"] == "inbox"       # elected; health says overdue
    for fallen in ("stopped", "unknown"):
        assert oc_managers.current_watch(inbox_state(fallen))["id"] is None
    paged = inbox_state(pages=INBOX + WATCHES)                                          # a page always wins
    assert oc_managers.current_watch(paged)["id"] == "260-b" and "kind" not in oc_managers.current_watch(paged)
    assert oc_managers.current_watch(duty_state())["id"] is None                      # no inbox read: as before
    assert oc_managers.current_target(s, primary=True)["id"] == "260"                 # notices: the primary only


def test_the_inbox_watch_shows_on_the_watch_line_and_its_coverage_is_the_hosts():
    s = inbox_state()
    assert s["watch"]["id"] == "inbox" and not s["watch"]["covering"]
    text = oc_managers.render(s)
    assert ("\nWatch: the inbox agent Inbox-001, as no sub-session carries #mgr-watch · ses_inbox1 (OpenCode) · "
            "covering\n") in text
    coverage = {"selected": "inbox", "observed_at": 1000, "health": "covering", "covering": True, "revision": 3,
                "inbox_watch": True}
    assert oc_managers.watch_health(s, coverage, 1001)["covering"]
    assert not oc_managers.watch_health(s, {**coverage, "selected": "260-b"}, 1001)["covering"]
    old = oc_managers.watch_health(s, {"selected": None, "observed_at": 1000, "health": "stopped",
                                       "covering": False}, 1001)                 # a host from before this change
    assert not old["covering"] and "predates the inbox agent's coverage" in old["reason"]
    assert oc_managers.public(s)["watch"]["kind"] == "inbox"
    assert "kind" not in oc_managers.public(duty_state(PAGES + WATCHES))["watch"]     # a page's JSON as before
