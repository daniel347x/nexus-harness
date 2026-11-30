"""Seats' spine (spec [ap:D0GOY0] §11, §14.1 step 2, §14.3): the declarations, the one numbering, one open tenure per
role under concurrent handovers from separate processes, the retired holder's refusal, and the third-role proof."""
from __future__ import annotations

import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import textwrap
import time

import pytest

from engine.seats import HandoverConflict, Seats, load
from engine.seats.roles import ROLES_PATH, DeclarationError, Duty, UnknownRole, parse
from engine.store import FILE_NAME, Store

SCRIPTS = Path(__file__).resolve().parent
A, B, C = "cc-aaaaaaaa-0000-0000-0000-000000000001", "ses_bbbbbbbbbbbbbbbb", "cc-cccccccc-0000-0000-0000-000000000003"


def seats(roles=None) -> Seats:
    return Seats(Store.memory(), roles or load())


# ------------------------------------------------------------------ the declarations

def test_the_shipped_declarations_name_the_four_roles_and_the_manager_address():
    roles = load()
    assert roles.path == ROLES_PATH
    inbox, allocator = roles.role("inbox"), roles.role("allocator")
    assert (inbox.how, inbox.title, inbox.dock, inbox.ladder, inbox.row, inbox.target, inbox.grace) == (
        "held", "Inbox", "5d596123", "inbox_agent", "MGR_TOOL.inbox", 0.3, 1800.0)
    assert inbox.duties == (Duty("batch", "batch"), Duty("undisposed", "nudge", after=1200.0))
    assert (allocator.title, allocator.dock, allocator.ladder, allocator.row, allocator.grace) == (
        "Allocator", "[ap:5HJ140]", "allocator_agent", "MGR_TOOL.allocator", 3900.0)
    assert allocator.duties == (Duty("wake", "wake", every=3000.0, text="Allocator wake due: run one wake."),)
    assert inbox.template == allocator.template == ""   # declared, empty until S-A makes the template pages
    assert (roles.role("primary").how, roles.role("primary").adopt) == ("adopted", "manager-sessions")
    watch = roles.role("watch")
    assert (watch.how, watch.elect, [d.name for d in watch.duties]) == ("elected", "mgr-watch", ["check-in"])
    assert roles.address("manager").rule == "inbox-if-covering-else-primary"
    with pytest.raises(UnknownRole, match="an address, resolved at delivery"):
        roles.role("manager")


@pytest.mark.parametrize("change, error", [
    (lambda t: t.replace('kind = "nudge"', 'kind = "poke"'), "unknown duty kind 'poke'"),
    (lambda t: t.replace('{ name = "batch", kind = "batch" }', '{ name = "batch", kind = "batch", every = "5m" }'),
     "unknown key\\(s\\) every"),
    (lambda t: t.replace('kind = "nudge", after = "20m"', 'kind = "nudge"'), "missing after"),
    (lambda t: t.replace('row = "MGR_TOOL.inbox"', 'row = "MGR_TOOL.nowhere"'), "not a row code"),
    (lambda t: t.replace('grace = "30m"', 'grace = "half an hour"'), "a duration"),
    (lambda t: t.replace('target = 0.3\ngrace = "30m"', 'target = 3\ngrace = "30m"'), "fraction of the context"),
    (lambda t: t.replace('template = ""\nladder = "inbox_agent"', 'ladder = "inbox_agent"'), "missing template"),
    (lambda t: t.replace('template = ""\nladder = "inbox_agent"', 'template = "Inbox launch"\nladder = "inbox_agent"'),
     "template is a page handle"),
    (lambda t: t.replace('adopt = "manager-sessions"', 'adopt = "whoever-spoke-last"'), "unknown adopt rule"),
    (lambda t: t.replace('elect = "mgr-watch"', 'elect = "mgr-watch"\ntitle = "Watch"'), "exactly one"),
    (lambda t: t.replace('rule = "inbox-if-covering-else-primary"', 'rule = "loudest"'), "unknown rule 'loudest'"),
    (lambda t: t + '\n[timers]\nevery = "5m"\n', "unknown key\\(s\\) timers"),
    (lambda t: t.replace("[role.primary]\nadopt", "[role.primary]\ncolour = \"blue\"\nadopt"), "unknown key\\(s\\) colour"),
    (lambda t: t.replace('{ name = "undisposed", kind = "nudge", after = "20m" }',
                         '{ name = "batch", kind = "nudge", after = "20m" }'), "unique within its role"),
    (lambda t: t.replace("[role.primary]\nadopt = \"manager-sessions\"", ""), "reads the primary role"),
])
def test_a_declaration_the_loader_does_not_accept_refuses_to_load(tmp_path, change, error):
    path = tmp_path / "standing_roles.toml"
    path.write_text(change(ROLES_PATH.read_text(encoding="utf-8")), encoding="utf-8")
    with pytest.raises(DeclarationError, match=error):
        load(path)


def test_the_declarations_file_can_be_named_by_the_environment(tmp_path, monkeypatch):
    path = tmp_path / "roles.toml"
    path.write_text('[role.primary]\nadopt = "manager-sessions"\n', encoding="utf-8")
    monkeypatch.setenv("OC_STANDING_ROLES", str(path))
    assert sorted(load().roles) == ["primary"] and load().path == path
    with pytest.raises(DeclarationError, match="each entry is a table"):
        parse({"role": {"inbox": "Inbox"}})


# ------------------------------------------------------------------ tenures and the one numbering

def test_hand_over_numbers_each_tenure_one_past_the_highest_and_writes_its_title():
    s = seats()
    assert s.holder("inbox") is None
    first = s.hand_over("inbox", to=A, page="[ap:PAGE01]", agent="quick-ds41go-flash", now=100.0)
    assert (first.number, first.title, first.session, first.backend, first.page, first.successor_of) == (
        1, "Inbox-001", A, "claude", "[ap:PAGE01]", None)
    second = s.hand_over("inbox", to=B, page="[ap:PAGE02]", now=200.0)
    assert (second.number, second.title, second.backend, second.successor_of) == (2, "Inbox-002", "opencode", 1)
    assert s.holder("inbox") == second
    ended = s.store.read("SELECT number, ended_at, ending FROM seats_tenures WHERE role='inbox' ORDER BY number")
    assert [tuple(r) for r in ended] == [(1, 200.0, "handover"), (2, None, None)]
    assert s.hand_over("allocator", to=C, page="[ap:ALLOC1]").title == "Allocator-001"   # each role its own count
    assert s.hand_over("inbox", to=A, page="[ap:PAGE03]", ending="recovered").title == "Inbox-003"
    assert s.store.read("SELECT ending FROM seats_tenures WHERE role='inbox' AND number=2")[0][0] == "recovered"


def test_an_adopted_role_keeps_the_number_dan_sees_in_its_title():
    s = seats()
    tenure = s.hand_over("primary", to=A, page="[ap:DOCK41]", title="Manager-Session-341", ending="adopted")
    assert (tenure.number, tenure.title) == (1, "Manager-Session-341")
    nxt = s.hand_over("primary", to=B, page="[ap:DOCK42]", title="Manager-Session-342", ending="adopted")
    assert (nxt.number, nxt.title, nxt.successor_of) == (2, "Manager-Session-342", 1)
    with pytest.raises(ValueError, match="comes from the caller's reading"):
        s.hand_over("primary", to=C)
    with pytest.raises(ValueError, match="never supplied"):
        s.hand_over("inbox", to=C, title="Inbox-999")


def test_only_hand_over_changes_the_holder_and_it_refuses_what_it_cannot_do():
    s = seats()
    s.hand_over("inbox", to=A)
    with pytest.raises(ValueError, match="already holds the inbox"):
        s.hand_over("inbox", to=A)
    with pytest.raises(HandoverConflict, match="expected tenure 7 open, found Inbox-001"):
        s.hand_over("inbox", to=B, expect=7)
    with pytest.raises(HandoverConflict, match="expected tenure none open"):
        s.hand_over("inbox", to=B, expect=0)
    assert s.hand_over("inbox", to=B, expect=1).number == 2
    assert s.hand_over("allocator", to=C, expect=0).number == 1
    with pytest.raises(ValueError, match="not an exact session id"):
        s.hand_over("inbox", to="Inbox-037")
    with pytest.raises(ValueError, match="a handover ends the open tenure as one of"):
        s.hand_over("inbox", to=A, ending="stood_down")
    with pytest.raises(NotImplementedError, match="arrives with S-A"):
        s.hand_over("inbox")
    with pytest.raises(UnknownRole):
        s.hand_over("archivist", to=A)
    with pytest.raises(sqlite3.IntegrityError):   # the partial unique index holds whatever writes
        with s.store.write("seats") as tx:
            tx.execute("INSERT INTO seats_tenures(role, number, title, session, backend, started_at) "
                       "VALUES ('inbox', 99, 'Inbox-099', ?, 'claude', 0)", (C,))
    assert s.holder("inbox").title == "Inbox-002"


def test_a_retired_holder_is_told_so_and_a_stranger_holds_nothing():
    s = seats()
    s.hand_over("inbox", to=A)
    assert s.holds("inbox", A).ok and s.holds("inbox", A).refusal is None
    s.hand_over("inbox", to=B)
    retired = s.holds("inbox", A)
    assert (retired.ok, retired.tenure.title, retired.current.title) == (False, "Inbox-001", "Inbox-002")
    assert retired.refusal == "You are retired: Inbox-002 holds the inbox; end your turn."
    assert s.holds("inbox", C).refusal == "You do not hold the inbox (Inbox-002 holds the inbox); nothing changed."
    assert s.holds("allocator", A).refusal == "You do not hold the allocator (nobody holds the allocator); nothing changed."
    s.hand_over("inbox", to=A)   # a retired session can be handed the role again, explicitly: a new tenure
    assert s.holds("inbox", A).ok and s.holds("inbox", A).tenure.title == "Inbox-003"


def test_one_open_tenure_per_role_under_concurrent_hand_over_from_separate_processes(tmp_path):
    path = tmp_path / "engine" / FILE_NAME
    Seats(Store.open(path)).hand_over("inbox", to=A)
    go = tmp_path / "go"
    racer = """
        import sys, time
        from pathlib import Path
        from engine.seats import Seats
        from engine.store import Store
        path, go, me, rounds = sys.argv[1], Path(sys.argv[2]), sys.argv[3], int(sys.argv[4])
        seats = Seats(Store.open(path))
        numbers = []
        while not go.exists():
            time.sleep(0.002)
        for n in range(rounds):
            numbers.append(seats.hand_over("inbox", to=f"{me}-{n}").number)
        print(",".join(map(str, numbers)))
    """
    env = dict(os.environ, PYTHONPATH=str(SCRIPTS), PYTHONDONTWRITEBYTECODE="1")
    sessions = ("cc-11111111-aaaa", "ses_racer2", "cc-33333333-cccc")
    procs = [subprocess.Popen([sys.executable, "-c", textwrap.dedent(racer), str(path), str(go), me, "12"], env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for me in sessions]
    time.sleep(0.5)
    go.touch()
    outs = [p.communicate(timeout=180) for p in procs]
    assert [p.returncode for p in procs] == [0, 0, 0], outs
    got = sorted(int(n) for out, _ in outs for n in out.strip().split(","))
    assert got == list(range(2, 2 + 36))   # every handover its own number, none skipped, none shared
    store = Store.open(path)
    assert store.read("SELECT COUNT(*) FROM seats_tenures WHERE role='inbox' AND ended_at IS NULL")[0][0] == 1
    chain = store.read("SELECT number, successor_of, ended_at IS NULL AS open FROM seats_tenures WHERE role='inbox' "
                       "ORDER BY number")
    assert all(r["successor_of"] == r["number"] - 1 for r in chain[1:])   # one unbroken line of succession
    assert [r["number"] for r in chain if r["open"]] == [37]
    assert Seats(store).holder("inbox").number == 37


def test_two_processes_with_the_same_expectation_get_one_handover_and_one_conflict(tmp_path):
    path = tmp_path / "engine" / FILE_NAME
    Seats(Store.open(path)).hand_over("allocator", to=A)
    go = tmp_path / "go"
    racer = """
        import sys, time
        from pathlib import Path
        from engine.seats import Seats, HandoverConflict
        from engine.store import Store
        seats, go = Seats(Store.open(sys.argv[1])), Path(sys.argv[2])
        while not go.exists():
            time.sleep(0.002)
        try:
            print(seats.hand_over("allocator", to=sys.argv[3], expect=1).title)
        except HandoverConflict:
            print("conflict")
    """
    env = dict(os.environ, PYTHONPATH=str(SCRIPTS), PYTHONDONTWRITEBYTECODE="1")
    procs = [subprocess.Popen([sys.executable, "-c", textwrap.dedent(racer), str(path), str(go), me], env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for me in (B, C)]
    time.sleep(0.5)
    go.touch()
    outs = sorted(p.communicate(timeout=120)[0].strip() for p in procs)
    assert outs == ["Allocator-002", "conflict"]


# ------------------------------------------------------------------ a third standing seat is one declaration

ARCHIVIST = '''
[role.archivist]
title = "Archivist"
dock = "[ap:ARCHIV]"
template = ""
ladder = "archivist"
row = "MGR_TOOL"
target = 0.3
grace = "30m"
duties = [ { name = "wake", kind = "wake", every = "30m", text = "Archivist wake due: run one pass." } ]
'''


def test_third_role_is_one_declaration(tmp_path, monkeypatch):
    """§11.2, as far as S-0 reaches: one [role.archivist] entry, and through the interface only its holder, handover,
    numbering and refusals work; no engine file names it. (Delivery, the keeper's wake, health and the CLI listings
    join this proof with S-A and S-B.)"""
    path = tmp_path / "standing_roles.toml"
    path.write_text(ROLES_PATH.read_text(encoding="utf-8") + ARCHIVIST, encoding="utf-8")
    monkeypatch.setenv("OC_STANDING_ROLES", str(path))
    s = Seats(Store.open())

    archivist = s.roles.role("archivist")
    assert (archivist.how, archivist.title, archivist.grace) == ("held", "Archivist", 1800.0)
    assert archivist.duties == (Duty("wake", "wake", every=1800.0, text="Archivist wake due: run one pass."),)
    assert s.holder("archivist") is None
    first = s.hand_over("archivist", to=A, page="[ap:ARCH01]")
    assert (first.title, first.number, first.page) == ("Archivist-001", 1, "[ap:ARCH01]")
    assert s.holder("archivist").session == A and s.holds("archivist", A).ok
    second = s.hand_over("archivist", to=B, page="[ap:ARCH02]", expect=1)
    assert (second.title, second.number, second.successor_of) == ("Archivist-002", 2, 1)
    assert s.holder("archivist") == second
    assert s.holds("archivist", A).refusal == "You are retired: Archivist-002 holds the archivist; end your turn."
    assert s.holder("inbox") is None   # the other roles are untouched by it

    engine = SCRIPTS / "engine"
    assert [str(p) for p in engine.rglob("*.py") if "archivist" in p.read_text(encoding="utf-8").lower()] == []
