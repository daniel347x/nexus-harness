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
import tomllib

import pytest

from engine.door import Door, Native
from engine.seats import HandoverConflict, Seats, Unheld, load
from engine.seats import queue as role_queue
from engine.seats.roles import ROLES_PATH, DeclarationError, Duty, UnknownRole, parse
from engine.store import FILE_NAME, OnceCancelled, Store
from fixtures.w1_fixtures import plant_heartbeat

SCRIPTS = Path(__file__).resolve().parent
A, B, C = "cc-aaaaaaaa-0000-0000-0000-000000000001", "ses_bbbbbbbbbbbbbbbb", "cc-cccccccc-0000-0000-0000-000000000003"
AGY = "agy-11111111-2222-4333-8444-555555555555"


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
    assert (inbox.template, allocator.template) == ("[ap:MUYUJ9]", "[ap:S9M5VD]")   # placed on the Manager's word
    assert (roles.role("primary").how, roles.role("primary").adopt) == ("adopted", "manager-sessions")
    watch = roles.role("watch")
    assert (watch.how, watch.elect, [d.name for d in watch.duties]) == ("elected", "mgr-watch", ["check-in", "items"])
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
    (lambda t: t.replace('template = "[ap:MUYUJ9]"\nladder = "inbox_agent"', 'ladder = "inbox_agent"'),
     "missing template"),
    (lambda t: t.replace('template = "[ap:MUYUJ9]"\nladder = "inbox_agent"',
                         'template = "Inbox launch"\nladder = "inbox_agent"'), "template is a page handle"),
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
    bare = Seats(s.store, parse({**tomllib.loads(ROLES_PATH.read_text(encoding="utf-8")),
                                 "role": {k: ({**v, "template": ""} if "title" in v else v) for k, v in
                                          tomllib.loads(ROLES_PATH.read_text(encoding="utf-8"))["role"].items()}}),
                 s.door)
    with pytest.raises(ValueError, match="no launch template page declared"):   # prepared: refused before any start
        bare.hand_over("inbox")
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


def test_backend_of_reads_antigravity_but_new_standing_tenures_refuse_it():
    from engine.seats.tenures import backend_of

    assert backend_of(AGY) == "antigravity"
    s = seats()
    with pytest.raises(ValueError, match="Neon is forbidden"):
        s.hand_over("allocator", to=AGY, page="[ap:AGY001]")
    assert s.holder("allocator") is None
    from engine.seats import tenures
    with pytest.raises(ValueError, match="Neon is forbidden"):
        tenures.hand_over(s.store, s.roles, "allocator", to=AGY)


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
    """§11.2, as far as S-0 and S-A reach: one [role.archivist] entry, and through the interface only its holder,
    handover, numbering, refusals and delivery work (a message to role:archivist lands on its holder now, never on the
    retired one); no engine file names it. (The keeper's wake and the CLI listings join this proof with S-B.)"""
    path = tmp_path / "standing_roles.toml"
    path.write_text(ROLES_PATH.read_text(encoding="utf-8") + ARCHIVIST, encoding="utf-8")
    monkeypatch.setenv("OC_STANDING_ROLES", str(path))
    store = Store.open()
    backend = FakeBackend()
    s = Seats(store, door=Door(store, {"claude": backend, "opencode": backend}))
    live_mail(store, s)

    archivist = s.roles.role("archivist")
    assert (archivist.how, archivist.title, archivist.grace) == ("held", "Archivist", 1800.0)
    assert archivist.duties == (Duty("wake", "wake", every=1800.0, text="Archivist wake due: run one pass."),)
    assert s.holder("archivist") is None
    first = s.hand_over("archivist", to=A, page="[ap:ARCH01]")
    assert (first.title, first.number, first.page) == ("Archivist-001", 1, "[ap:ARCH01]")
    assert s.holder("archivist").session == A and s.holds("archivist", A).ok
    second = s.hand_over("archivist", to=B, page="[ap:ARCH02]", expect=1)
    assert (second.title, second.number, second.successor_of) == ("Archivist-002", 2, 1)
    assert s.holder("archivist") == second.tenure
    assert s.holds("archivist", A).refusal == "You are retired: Archivist-002 holds the archivist; end your turn."
    assert s.holder("inbox") is None   # the other roles are untouched by it
    said, = told(s)                                      # the stand-down line: one committed Mail notice, never native
    assert said[0] == f"session:{A}" and said[1].startswith("You are retired: Archivist-002")

    got = s.deliver("role:archivist", "Run one pass over the archive.", label="Seat allocator", key="arch:1")
    assert (got.state, got.session, got.resolved.redirect) == ("delivered", B, None)
    old_page = s.deliver("[ap:ARCH01]", "And this one.", label="Seat allocator", key="arch:2")
    assert old_page.session == B and old_page.resolved.redirect.startswith(
        "[ap:ARCH01] is Archivist-001's page (handed over ") and old_page.resolved.redirect.endswith(
        "UTC); delivered to the archivist, Archivist-002.")
    assert [m["session"] for m in backend.sent] == [B, B]       # the two role deliveries; the tell is a Mail row

    engine = SCRIPTS / "engine"
    assert [str(p) for p in engine.rglob("*.py") if "archivist" in p.read_text(encoding="utf-8").lower()] == []


# ------------------------------------------------------------------ S-A: addresses, handover's prepare and tell, health

class FakeBackend:
    """Admits a message id once, as the host and OpenCode do; ``sent`` lists every admitted message in order."""

    def __init__(self, backend: str = "claude"):
        self.backend = backend
        self.ids = iter(range(1, 10_000))
        self.native: list[dict] = []     # what the Door actually sent on its own path
        self.store = None                # a store makes .sent include the mailbox rows (W2-B)
        self.busy: set[str] = set()      # sessions mid-turn: an idle send to one is refused
        self.on_send = None

    @property
    def sent(self) -> list[dict]:
        """What was sent, in the Door's old shape: the committed Mail rows first (when a store is attached), then
        the native sends ``Seats.deliver``/``address.deliver`` still make. ``role:primary`` reads as the primary."""
        rows = []
        if self.store is not None:
            for r in self.store.read("SELECT * FROM msg_messages ORDER BY id"):
                recipient = str(r["recipient"])
                who = recipient.removeprefix("session:")
                rows.append({"id": r["id"], "session": who, "message": r["body"], "message_id": f"M-{r['id']}",
                             "when": r["when"],
                             "recipient": recipient, "kind": r["kind"], "state": r["state"],
                             "author_kind": r["author_kind"], "delegation_ap": r["delegation_ap"]})
        return rows + self.native

    def mint(self) -> str:
        return f"m{next(self.ids)}"

    def send(self, session, message, *, message_id, stamp, when):
        if when == "idle" and session in self.busy:
            return Native("refused", "busy: its own turn is open")
        if self.on_send:
            self.on_send(session, message)
        self.native.append({"session": session, "message": message, "message_id": message_id, "when": when})
        return Native("delivered", "fake delivered", message)

    def look(self, session, message_id):
        hit = next((m for m in self.native if m["message_id"] == message_id), None)
        return Native("delivered", "fake delivered", hit["message"]) if hit else None


class FakeStarter:
    """The world behind handover's prepare: a ladder, a template page, page creation and seat starts, recorded."""

    TEMPLATE = ("You are **{number}**, Dan's {role}: a standing session. Your page is {page}. Your predecessor: "
                "{predecessor}. Read your job page, then `oc.sh standing holder {role}`.")

    def __init__(self, *sessions, fail: bool = False):
        self.sessions = list(sessions)
        self.fail = fail
        self.pages: dict[str, str] = {}
        self.starts: list[tuple] = []

    def pick(self, role):
        return "quick-ladder-pick", "fake ladder: cold"

    def template(self, role):
        return self.TEMPLATE.replace("{role}", role.name)

    def page(self, role, title, text):
        handle = f"[ap:PG{len(self.pages) + 1:04d}]"
        self.pages[handle] = text.replace("{{new session page}}", handle)
        return handle

    def start(self, role, page, title, agent, *, explicit):
        if self.fail:
            raise RuntimeError("the seat start failed (exit 1): quota; nothing was registered")
        self.starts.append((role.name, page, title, agent, explicit))
        return self.sessions.pop(0)


def live_mail(store, s):
    """The mailbox a Seats under test sends through (W2-B): a live cutover row, and the Desk and Seats mirrors read
    at run time exactly as the keeper reads them (A1). Without it every migrated sender fails closed (exit 75) or
    raises ``Seats.mail is not wired``."""
    from engine import desk as engine_desk
    from engine.msg import Mail
    from engine.seats import batch as seats_batch
    Mail.ensure(store)
    with store.write("msg") as tx:
        tx.execute("UPDATE msg_counters SET value=1, text_value='live' WHERE key='cutover_state'")
    mail = Mail(store, s, door=s.door,
                desk_mirror=getattr(engine_desk, "mirror_mail", None),
                return_mirror=getattr(seats_batch, "on_mail_returned", None))
    s.mail = mail
    return mail


def mails(s):
    """Every message the migrated senders committed, oldest first (W2-B's replacement for ``backend.sent``)."""
    return s.store.read("SELECT * FROM msg_messages ORDER BY id")


def told(s):
    """The committed notice bodies and their recipients, as the Door would have been handed them."""
    return [(str(r["recipient"]), r["body"]) for r in mails(s) if r["kind"] == "notice"]


def wired(roles=None) -> tuple[Seats, FakeBackend]:
    store = Store.memory()
    backend = FakeBackend()
    s = Seats(store, roles or load(), door=Door(store, {"claude": backend, "opencode": backend}))
    live_mail(store, s)
    return s, backend


def test_a_prepared_handover_picks_the_seat_writes_the_page_from_the_template_starts_it_and_tells_the_predecessor():
    s, backend = wired()
    s.hand_over("inbox", to=A, page="[ap:R4DHI2]")
    starter = FakeStarter(B)
    done = s.hand_over("inbox", starter=starter, carry="Two items wait; B0141 is out.")
    assert (done.title, done.session, done.page, done.agent, done.pick) == (
        "Inbox-002", B, "[ap:PG0001]", "quick-ladder-pick", "fake ladder: cold")
    assert starter.starts == [("inbox", "[ap:PG0001]", "Inbox-002", "quick-ladder-pick", False)]
    page = starter.pages["[ap:PG0001]"]
    assert page.startswith("You are **Inbox-002**, Dan's inbox: a standing session. Your page is [ap:PG0001]. "
                           "Your predecessor: Inbox-001 (page [ap:R4DHI2]).")
    assert page.endswith("## From your predecessor\n\nTwo items wait; B0141 is out.")
    assert s.holder("inbox").session == B and done.predecessor.session == A
    said, = told(s)
    assert said[0] == f"session:{A}"
    assert said[1].startswith("You are retired: Inbox-002 holds the inbox. End your turn.")
    assert s.holds("inbox", A).refusal == "You are retired: Inbox-002 holds the inbox; end your turn."
    named = s.hand_over("inbox", starter=FakeStarter(C), agent="quick-named-seat")
    assert (named.title, named.agent, named.pick) == ("Inbox-003", "quick-named-seat", "named")


def test_a_failed_start_changes_nothing_and_tells_no_one():
    s, backend = wired()
    s.hand_over("allocator", to=A, page="[ap:K6O3E8]")
    with pytest.raises(RuntimeError, match="nothing was registered"):
        s.hand_over("allocator", starter=FakeStarter(B, fail=True))
    assert s.holder("allocator").session == A and backend.sent == [] and mails(s) == []


def test_a_handover_that_lost_a_race_names_the_session_it_started():
    s, _ = wired()
    s.hand_over("inbox", to=A)
    starter = FakeStarter(B)
    real_start = starter.start

    def raced(*args, **kw):   # the Manager installs another holder while this prepare runs
        s.hand_over("inbox", to=C, tell=False)
        return real_start(*args, **kw)

    starter.start = raced
    with pytest.raises(HandoverConflict, match=f"the session started for it, {B}, holds nothing"):
        s.hand_over("inbox", starter=starter)
    assert s.holder("inbox").session == C


def test_a_stand_down_ends_the_tenure_tells_the_holder_and_the_role_reads_stopped():
    s, backend = wired()
    s.hand_over("allocator", to=A)
    ended = s.stand_down("allocator")
    assert (ended.ending, s.holder("allocator")) == ("stood_down", None)
    said, = told(s)
    assert said[1].startswith("You are stood down: nobody holds the allocator now.")
    plant_heartbeat(s.store, at=time.time())
    assert s.health("allocator").state == "stopped" and "stood down" in s.health("allocator").reason
    with pytest.raises(ValueError, match="nothing to stand down"):
        s.stand_down("allocator")
    assert s.hand_over("allocator", to=B).number == 2   # a hand-over restarts a stood-down role


def test_a_page_or_session_of_an_ended_tenure_redirects_to_the_holder_now_and_names_itself():
    s, backend = wired()
    s.hand_over("allocator", to=A, page="[ap:GZEQFC]", now=1_000)
    s.hand_over("allocator", to=B, page="[ap:K6O3E8]", now=19_080)
    by_page = s.deliver("[ap:gzeqfc]", "Top-up confirmed.", label="Seat allocator", key="k1")
    assert by_page.session == B
    assert by_page.resolved.redirect == ("[ap:gzeqfc] is Allocator-001's page (handed over 05:18 UTC); delivered to "
                                         "the allocator, Allocator-002.")
    by_session = s.resolve(A)
    assert (by_session.role, by_session.holder.session) == ("allocator", B)
    assert by_session.redirect.startswith(f"{A} is Allocator-001's session (handed over 05:18 UTC)")
    assert s.resolve("[ap:K6O3E8]").redirect is None             # the holder's own page: no redirection line
    assert s.resolve("[ap:PROG01]").kind == "program"            # not a role's page: oc_steer relays it
    assert s.resolve("program:[ap:PROG01]").target == "[ap:PROG01]"
    assert [m["session"] for m in backend.sent] == [B]            # A's stand-down line is one Mail notice
    assert [r[0] for r in told(s)] == [f"session:{A}"]


def test_an_exact_antigravity_uuid_names_its_tenure_and_redirects_after_handover():
    from unittest.mock import patch
    s, _ = wired()
    assert s.resolve(AGY).kind == "session"      # an exact agy UUID is a session address, not a program handle
    # Seed a historical tenure only; the reader and real non-Neon handover keep the policy active.
    with patch("background_seat_policy.check_launch"):
        s.hand_over("allocator", to=AGY, page="[ap:AGY001]", now=1_000)
    current = s.resolve(AGY)
    assert (current.role, current.holder.session, current.redirect) == ("allocator", AGY, None)
    s.hand_over("allocator", to=B, page="[ap:AGY002]", now=19_080, tell=False)
    retired = s.resolve(AGY)
    assert (retired.named.title, retired.holder.session) == ("Allocator-001", B)
    assert retired.redirect == (f"{AGY} is Allocator-001's session (handed over 05:18 UTC); delivered to the "
                                "allocator, Allocator-002.")
    assert s.resolve("agy-not-a-uuid").kind == "program"         # exactly an agy UUID, never any agy- prefix


def test_an_antigravity_primary_is_adopted_as_the_manager_with_its_backend():
    s, _ = wired()
    tenure = s.hand_over("primary", to=AGY, page="[ap:MDOCK1]", title="Manager-Session-342", ending="adopted")
    assert (tenure.backend, tenure.session, tenure.title, tenure.number) == (
        "antigravity", AGY, "Manager-Session-342", 1)
    manager = s.resolve("manager")
    assert (manager.role, manager.holder.session, manager.holder.title) == (
        "primary", AGY, "Manager-Session-342")


def test_nothing_is_delivered_to_a_retired_holder_even_when_the_role_changes_hands_mid_send():
    s, backend = wired()
    s.hand_over("allocator", to=A)

    def handover_now(session, message):
        if session == A and "Spend check" in message:
            s.hand_over("allocator", to=B, tell=False)

    backend.on_send = handover_now
    got = s.deliver("allocator", "Spend check: one click banked.", label="Seat allocator", key="race")
    assert got.session == B and "changed hands during the send: sent again to Allocator-002" in got.detail
    assert [m["session"] for m in backend.sent] == [A, B]
    with pytest.raises(Unheld, match="nobody holds the inbox"):
        s.deliver("role:inbox", "Anyone?", label="Seat allocator")


def test_manager_is_the_inbox_while_it_covers_or_starts_else_the_primary():
    s, _ = wired()
    s.hand_over("primary", to=C, title="Manager-Session-341")
    plant_heartbeat(s.store, at=time.time())
    assert (s.resolve("manager").role, s.resolve("manager").holder.title) == ("primary", "Manager-Session-341")
    s.hand_over("inbox", to=A)
    assert s.resolve("manager").role == "inbox"                    # starting, within its grace
    assert s.resolve("manager", inbox_health="overdue").role == "primary"
    s.stand_down("inbox", tell=False)
    assert s.resolve("manager").role == "primary"


def test_health_reads_starting_then_covering_then_overdue_from_the_role_queue_and_the_backend():
    s, _ = wired()
    t0 = 1_000_000.0
    s.hand_over("inbox", to=A, now=t0)
    plant_heartbeat(s.store, at=t0 + 60)
    assert s.health("inbox", now=t0 + 60).state == "starting"
    plant_heartbeat(s.store, at=t0 + 3600)
    assert s.health("inbox", now=t0 + 3600).state == "covering"
    n = role_queue.admit(s.store, "inbox", {"sender": "Conductor -001 of [ap:PROG01]", "state": "new"}, now=t0 + 3600)
    plant_heartbeat(s.store, at=t0 + 3600 + 21 * 60)
    late = s.health("inbox", now=t0 + 3600 + 21 * 60)
    assert (late.state, late.reason) == ("overdue", f"item {n} from Conductor -001 of [ap:PROG01] waits for its "
                                                    "disposition since 14:46 UTC")
    plant_heartbeat(s.store, at=t0 + 3600)
    gone = s.health("inbox", now=t0 + 3600, check_host=True, alive=lambda sid: (False, "its OpenCode session is gone"))
    assert (gone.state, gone.facts["alive"]) == ("overdue", False)
    from engine.seats import clock
    s.hand_over("allocator", to=B, now=t0)
    clock.record_done(s.store, "allocator", "wake", next_at=t0 + 7200, now=t0 + 4000)
    plant_heartbeat(s.store, at=t0 + 7200 + 60)
    assert s.health("allocator", now=t0 + 7200 + 60).state == "covering"
    plant_heartbeat(s.store, at=t0 + 7200 + 11 * 60)
    assert s.health("allocator", now=t0 + 7200 + 11 * 60).reason == "its wake due 15:46 UTC was missed by 11 minutes"


def test_the_handover_race_a_message_to_the_inbox_stays_the_roles_and_the_retired_holders_verbs_change_nothing(
        monkeypatch, tmp_path):
    """§12.1 and §18 S-A's race (per D30): an item admitted while the inbox changes hands is in the ROLE's queue; the
    retiring holder that got its nudge is refused when it acts on it, and the new holder disposes of it once. (The
    keeper's `undisposed` nudge that tells the new holder is S-B's; past twice that time the batch carries the item
    as not seen by the inbox, test_engine_batch.)"""
    import oc_inbox_agent
    s, _ = wired()
    monkeypatch.setattr(oc_inbox_agent, "seats", lambda: s)
    s.hand_over("inbox", to=A, now=1_000.0)
    n = oc_inbox_agent.admit(session=A, sender="Conductor -001 of [ap:PROG01]", sender_kind="conductor",
                             program="[ap:PROG01]", reply=None, sid=None, verb="writes", under=None, text="Done: R1.",
                             now=1_000.0, state_dir=tmp_path)
    s.hand_over("inbox", to=B, now=1_001.0, tell=False)          # the handover commits while the nudge is in flight
    oc_inbox_agent.arrived(n, now=1_002.0, state_dir=tmp_path)    # it landed on the retiring holder
    monkeypatch.setenv("OPENCODE_SESSION_ID", A)
    with pytest.raises(oc_inbox_agent.Retired, match="You are retired: Inbox-002 holds the inbox; end your turn."):
        oc_inbox_agent.hold(n, "Finished: R1", now=1_010.0, state_dir=tmp_path)
    assert role_queue.read(s.store, "inbox")["items"][str(n)]["state"] == "new"   # nothing changed, still the role's
    monkeypatch.setenv("OPENCODE_SESSION_ID", B)
    held = oc_inbox_agent.hold(n, "Finished: R1", now=1_020.0, state_dir=tmp_path)
    assert held["n"] == n and role_queue.waiting(role_queue.read(s.store, "inbox"))[0]["n"] == n


def test_the_inbox_answers_an_allocator_item_to_the_allocator_role_never_to_a_page(monkeypatch, tmp_path):
    """§12.2: an allocator's notice is answered to `role:allocator`; the inbox's own `reply` reaches the role's holder
    now (`oc.sh steer --manager allocator`), so an answer cannot go to a retired allocator's page."""
    import oc_inbox_agent
    s, _ = wired()
    monkeypatch.setattr(oc_inbox_agent, "seats", lambda: s)
    s.hand_over("inbox", to=A, now=1_000.0)
    n = oc_inbox_agent.admit(session=A, sender="Seat allocator", sender_kind="allocator", program=None,
                             reply="role:allocator", sid=None, verb="writes", under=None, text="Top-up needed?",
                             now=1_000.0, state_dir=tmp_path)
    oc_inbox_agent.arrived(n, now=1_001.0, state_dir=tmp_path)
    sent = []
    assert oc_inbox_agent.route_of(oc_inbox_agent.load(tmp_path)["items"][str(n)]) == ("role:allocator", None)
    rc = oc_inbox_agent.reply(n, "Relayed to Dan.", session=A, state_dir=tmp_path,
                              send=lambda argv: (sent.append(argv), (0, ""))[1])
    assert rc == 0 and sent[0][:2] == ["role:allocator", "--asks"]
    assert oc_inbox_agent.load(tmp_path)["items"][str(n)]["state"] == "answered"


# ------------------------------------------------------------------ W2 ([ap:RZ9HAO]): a crash after the Door's outcome

class Interrupted(BaseException):
    """The keeper stopping right after the Door recorded its outcome, before the caller's own checkpoint."""


class LostReply(FakeBackend):
    """Takes the next message's id and then loses the reply: nothing is admitted and nothing can be looked up, so the
    Door keeps the intent with no outcome (still pending), as after a host that went away mid-send."""

    def __init__(self):
        super().__init__()
        self.lose = 0

    def send(self, session, message, *, message_id, stamp, when):
        if self.lose:
            self.lose -= 1
            raise TimeoutError("the reply was lost")
        return super().send(session, message, message_id=message_id, stamp=stamp, when=when)


def interrupted_after_the_door(s):
    """Seats whose next Door.send records its outcome and then the process stops (W2's boundary)."""
    from unittest.mock import patch
    original = s.door.send

    def stop(*args, **kwargs):
        original(*args, **kwargs)
        raise Interrupted()
    return patch.object(s.door, "send", side_effect=stop)


@pytest.mark.parametrize("outcome", ["completed", "still pending"])
def test_a_role_delivery_interrupted_after_the_doors_outcome_reaches_the_new_holder_once_never_on_an_old_receipt(
        outcome):
    from engine.seats import address
    store = Store.memory()
    backend = LostReply()
    s = Seats(store, load(), door=Door(store, {"claude": backend, "opencode": backend}))
    s.hand_over("allocator", to=A, tell=False)
    backend.lose = 0 if outcome == "completed" else 1                # still pending: the Door keeps its intent
    with interrupted_after_the_door(s), pytest.raises(Interrupted):
        s.deliver("allocator", "The approved top-up is ready.", label="Seat allocator", key="reply")
    assert [m["session"] for m in backend.sent] == ([A] if outcome == "completed" else [])
    s.hand_over("allocator", to=B, tell=False)
    got = s.deliver("allocator", "The approved top-up is ready.", label="Seat allocator", key="reply")
    reached = [m["session"] for m in backend.sent]
    assert reached == ([A, B] if outcome == "completed" else [B])  # A's one message never resent; B its own, once
    assert (got.session, got.receipt.session, got.state) == (B, B, "delivered")
    assert "an earlier send of it reached" in got.detail and "before the allocator changed hands" in got.detail
    assert address.deliveries(store, "reply")[-1]["session"] == B   # the evidence names the recipient reached
    again = s.deliver("allocator", "The approved top-up is ready.", label="Seat allocator", key="reply")
    assert [m["session"] for m in backend.sent] == reached and again.receipt.session == B   # a repeated retry: no more


def test_a_stable_holder_retried_after_the_doors_outcome_is_never_sent_the_message_twice():
    s, backend = wired()
    s.hand_over("allocator", to=A, tell=False)
    with interrupted_after_the_door(s), pytest.raises(Interrupted):
        s.deliver("allocator", "Spend check.", label="Seat allocator", key="k")
    got = s.deliver("allocator", "Spend check.", label="Seat allocator", key="k")
    assert [m["session"] for m in backend.sent] == [A] and (got.session, got.receipt.session) == (A, A)


# ------------------------------------------------------------------ D-1 §6.2: the caller's read-only guard

def test_a_role_deliverys_guard_cancelled_first_intent_is_recorded_cancelled_and_sends_nothing():
    from engine.seats import address
    s, backend = wired()
    s.hand_over("allocator", to=A, tell=False)
    with pytest.raises(OnceCancelled, match="caller guard refused before intent"):
        s.deliver("allocator", "Spend check.", label="Seat allocator", key="k", guard=lambda snap: False)
    assert backend.sent == []
    row = address.deliveries(s.store, "k")[-1]
    assert (row["state"], row["session"], row["tenure"]) == ("cancelled", A, 1)
    assert "k: caller guard refused before intent" in (row["detail"] or "")


def test_a_mid_flight_handover_whose_successor_send_the_guard_cancels_names_the_successor():
    from engine.seats import address
    s, backend = wired()
    s.hand_over("allocator", to=A)
    asked = []

    def guard(snap):
        asked.append(snap)
        return len(asked) == 1          # tenure #1's intent is allowed; the successor's is cancelled

    def handover_now(session, message):
        if session == A:
            s.hand_over("allocator", to=B, tell=False)

    backend.on_send = handover_now
    with pytest.raises(OnceCancelled, match="caller guard refused before intent"):
        s.deliver("allocator", "Spend check: one click banked.", label="Seat allocator", key="race", guard=guard)
    assert [m["session"] for m in backend.sent] == [A] and len(asked) == 2
    row = address.deliveries(s.store, "race")[-1]
    assert (row["state"], row["session"], row["tenure"]) == ("cancelled", B, 2)
    assert "race@2: caller guard refused before intent" in (row["detail"] or "")
    assert s.door.receipt("race").state == "delivered"   # tenure #1's intent stays for Desk's query-only reconcile
    assert s.door.receipt("race@2") is None              # the cancelled successor intent wrote no row
    again = s.deliver("allocator", "Spend check: one click banked.", label="Seat allocator", key="again")
    assert (again.session, again.state) == (B, "delivered") and [m["session"] for m in backend.sent] == [A, B]


# ------------------------------------------------------------------ W2-B Chain 1 · WO-5 across the resident producers

def pre_cutover(store):
    """The W2-C Step 4 restart window: the Mail is wired and the authority reads (0, 'pre_cutover')."""
    with store.write("msg") as tx:
        tx.execute("UPDATE msg_counters SET value=0, text_value='pre_cutover' WHERE key='cutover_state'")


def state_before(seats):
    """Everything the pre-cutover producers must leave exactly as they found it."""
    from engine.seats import health
    health.coverage(seats.store)   # the coverage table is created on first use, so open it before the snapshot
    doc = role_queue.read(seats.store, "inbox")
    return {
        "messages": [dict(r) for r in seats.store.read("SELECT * FROM msg_messages ORDER BY id")],
        "duties": [dict(r) for r in seats.store.read("SELECT * FROM seats_duties ORDER BY role, duty")],
        "coverage": [dict(r) for r in seats.store.read("SELECT * FROM seats_coverage ORDER BY role")],
        "items": [dict(r) for r in seats.store.read("SELECT * FROM seats_items ORDER BY role, n")],
        "queue": doc,
        "replies": [dict(r) for r in seats.store.read("SELECT * FROM seats_batch_replies ORDER BY batch_id, item_id")],
    }


def test_wo5_clock_health_handover_recover_fail_closed_pre_cutover():
    """W2-B WO-5 (F1's Seats half): before the cutover every resident producer — the clock's arrival retry and wake,
    the coverage notice, a handover's tell, a recovery's now and later — calls require_live() first, so it writes no
    Mail row and moves no duty, coverage, queue or item state, and Seats.step raises nothing into its report."""
    from engine.seats import clock, handover, health, recover

    T0 = 1_000_000.0
    s, backend = wired()
    s.hand_over("inbox", to=A, page="[ap:INBOXA]", tell=False, now=T0)
    s.hand_over("primary", to=C, title="Manager-Session-341", ending="adopted", tell=False, now=T0)
    s.hand_over("allocator", to=B, tell=False, now=T0)
    pre_cutover(s.store)
    retry = {"retry_at": T0, "body": "The item that hit a busy holder."}
    n = role_queue.admit(s.store, "inbox", {"state": "new", "sender": "[ap:PROG01]", "text": "Finished.",
                                            "summary": "Finished.", "unanswered_asked": 0,
                                            "arrival_retry": retry}, now=T0)
    held = role_queue.admit(s.store, "inbox", {"state": "held", "sender": "[ap:PROG02]", "text": "Two pages wait.",
                                               "summary": "Two pages wait.", "unanswered_asked": 0}, now=T0)
    with role_queue.edit(s.store, "inbox") as doc:
        doc["window"] = {"opened_at": T0, "every": 900, "why": "test", "due_at": T0}
    before = state_before(s)

    assert clock.retry_arrivals(s, "inbox", now=T0 + 1) is None        # the arrival retry is untouched
    assert clock._send(s, "inbox", "batch", s.holder("inbox"), "inbox:batch@x", "The batch is due.",
                       now=T0 + 2, woken=True) == "inbox:batch: waits: Mail cutover_state is not live"
    tenure = s.holder("inbox")
    assert handover._tell(s, tenure, "You are retired. End your turn.", key="inbox:retired:1").startswith("not told:")
    assert recover._now(s, "inbox", "It died.", tenure, "no heartbeat").startswith("not told:")
    assert recover._later(s, "One line for the primary.", T0 + 3).startswith("not told:")
    assert state_before(s) == before           # not one Mail row, duty, item or queue field moved
    assert not [m for m in mails(s) if str(m["key"]).startswith("inbox:arrive:")]

    did = health.coverage_step(s, now=T0 + 4)  # the revision is recorded and stays owed, the notice waits
    assert did and "coverage revision" in did and "coverage notice" not in did
    row, = s.store.read("SELECT * FROM seats_coverage WHERE role='watch'")
    assert (row["owed"], row["told"], row["acknowledged_by"]) == (1, "{}", None)
    assert mails(s) == []

    plant_heartbeat(s.store, at=T0 + 60)       # the keeper's own pass: the wake and the batch are both due
    clock.record_done(s.store, "allocator", "wake", next_at=T0 + 60, now=T0)
    report = s.step(T0 + 61)
    assert report["errors"] == []
    assert mails(s) == []
    assert any("waits: Mail cutover_state is not live" in line for line in report["did"])
    assert role_queue.read(s.store, "inbox")["items"][str(n)]["arrival_retry"] == retry
