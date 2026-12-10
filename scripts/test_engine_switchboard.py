"""The Switchboard's spine (spec [ap:VXED27] §10–§18, §25 S0): the rules file's refusals; each check passing and
failing; P11 (a crash between intent and outcome settles a start by the socket's sessions, adopted and never a second,
and a wake by its message id); P9's refusal with its cancel line, and the commitment's own start passing;
conductor_gone with the landing held and carried into the next ignition; a digest taken only on a delivered or pending
receipt; the prepared wake (contract [ap:YTGG90] §6.7): its message sent as it is, never attached again, exactly its
ids taken; mirror rows and would-have records; the off switch; the mirror node."""
from __future__ import annotations

from types import SimpleNamespace as NS

import pytest

from engine.door import Door, Native
from engine.meta.views import coverage_entry
from engine.seats import ResolveStatus, address as seats_address
from engine.store import Store
from engine.switchboard import Switchboard, SwitchboardError, actions, checks, commitments, digest, mirror
from engine.switchboard import rules as R
from engine.switchboard import watches as W

T0 = 1_900_000_000.0
P, A, S = "[ap:PROG01]", "[ap:AUTH01]", "[ap:WORK01]"
AUTHOR, COND = "cc-a0000000-0000-4000-8000-00000000000a", "cc-c0000000-0000-4000-8000-00000000000c"


class Meta:
    """Meta's answers as a test plays them."""

    def __init__(self):
        self.conductor, self.sockets, self.sessions, self.fresh, self.silent = COND, {}, {}, 0, False

    def program(self, handle, *, shape=False, fresh=False, index_only=False):
        self.fresh += 1 if fresh else 0
        if self.conductor:
            tenures = ({"number": 1, "session": "cc-old", "state": None, "live": False},
                       {"number": 2, "session": self.conductor, "state": None,
                        "live": None if self.silent else True})
        elif self.silent:
            tenures = ({"number": 1, "session": "cc-old", "state": None, "live": False},
                       {"number": 2, "session": COND, "state": None, "live": None})
        else:
            tenures = ({"number": 1, "session": "cc-old", "state": None, "live": False},)
        return NS(handle=handle, conductor={"session": self.conductor, "number": 2} if self.conductor else None,
                  tenures=tenures,
                  lifecycle={"sealed": False},
                  running=(NS(socket=S, line="build", leg=1),),
                  coverage={"claude": coverage_entry("silent", why="host unreachable") if self.silent
                            else coverage_entry("ok"),
                            "opencode": coverage_entry("ok"),
                            "antigravity": coverage_entry("ok"),
                            "workflowy": coverage_entry("ok")},
                  records={"quick": None, "card": None, "why": []})

    def socket(self, handle, *, fresh=False, index_only=False):
        s = self.sockets.get(handle, {})
        return NS(handle=handle, status=s.get("status", "dispatched"), heading=s.get("heading"),
                  program=s.get("program"), problems=(),
                  coverage={"claude": coverage_entry("ok"), "opencode": coverage_entry("ok"),
                            "antigravity": coverage_entry("ok")},
                  sessions=tuple(NS(id=i, state="live", phase="running", created=100.0, facts={})
                                 for i in s.get("sessions", ())))

    def session(self, sid, *, fresh=False, index_only=False):
        if sid not in self.sessions:
            raise LookupError(sid)
        return NS(**self.sessions[sid])


class Seats:
    def __init__(self, door=None):
        from engine.seats import roles as seat_roles
        self.delivered, self.door = [], door
        self.store = getattr(door, "store", None)
        self.roles = seat_roles.load()

    def holder(self, role):
        return NS(role=role, session="cc-manager", number=1, title="Manager", page=None)

    def deliver(self, address, text, **kw):
        self.delivered.append((address, text, kw))
        return NS(state="delivered", session="cc-manager")

    def resolve(self, address, *, meta=None, fresh=False, index_only=False, inbox_health=None, fallback_program=None):
        raw = str(address or "").strip()
        if raw in ("manager", "primary", "inbox", "allocator") or raw.startswith("role:"):
            role = raw.split(":", 1)[1] if raw.startswith("role:") else ("primary" if raw == "manager" else raw)
            return seats_address.Resolved(
                address=raw, kind="role", role=role, holder=self.holder(role),
                status=ResolveStatus.LIVE, session="cc-manager", canonical=f"role:{role}",
            )
        if meta is not None:
            if self.store is not None:
                return seats_address.resolve(
                    self, raw, meta=meta, fresh=fresh, index_only=index_only,
                    inbox_health=inbox_health, fallback_program=fallback_program,
                )
            # Store-less fake Seats (e.g. unit checks without a Door): resolve program/socket/session directly.
            return seats_address.resolve(
                NS(roles=self.roles, store=Store.memory(), holder=self.holder), raw, meta=meta,
                fresh=fresh, index_only=index_only, inbox_health=inbox_health, fallback_program=fallback_program,
            )
        return seats_address.Resolved(
            address=raw, kind="role", role="primary", holder=self.holder("primary"),
            status=ResolveStatus.LIVE, session="cc-manager", canonical="role:primary",
        )


class Adapter:
    backend = "claude"

    def __init__(self, state="delivered"):
        self.state, self.sent, self.seen = state, [], {}

    def mint(self):
        return f"u{len(self.sent) + len(self.seen)}"

    def send(self, session, message, *, message_id, stamp, when):
        self.sent.append((session, message))
        self.seen[message_id] = Native(self.state, "fake", message)
        return self.seen[message_id]

    def look(self, session, message_id):
        return self.seen.get(message_id)


def board(**world):
    store, meta = Store.memory(), Meta()
    # The scripted Meta below represents a readable indexed program. Leave genuinely unindexed attribution to the
    # real cold-owner regressions; the count owner must not cold-load a program just because a double can answer it.
    from engine.meta import index
    index.ensure(store)
    with store.write("meta") as tx:
        index.put_program(tx, {"handle": P, "conductor": COND})
    seats = Seats(Door(store, {"claude": Adapter()}))
    quiet = {"look": lambda target: {"phase": "running"}, "settle": lambda now: {},   # unit 1's looks decide nothing
             "ring": lambda w, ring, now: pytest.fail(f"no Manager-on-duty ring here: {ring}"),
             "alert": lambda text, **kw: pytest.fail(f"no alert to the Manager on duty here: {text}")}
    sb = Switchboard(store, seats, meta, world={"note": lambda h: NOTES.get(h, ""), "restarts": lambda: [], **quiet,
                                                **world})
    sb.step(T0 - 10)                                   # the first pass starts the cursor at the journal's end
    return sb, store, meta, seats


NOTES = {A: "session_role: PROMPT_AUTHOR\n…\n## Result\nThe prompt is written.\nlaunch: clear",
         S: "session_role: IMPLEMENTER\nBuild it."}


def ended(store, session, phase="done", program=P, subject=None, at=T0):
    return store.event("meta", "seat.ended", at=at, program=program, session=session, subject=subject, phase=phase,
                       reasons=[])


def kinds(store):
    return [(e["kind"], e.get("action"), e.get("state"), bool(e.get("would"))) for e in store.events()]


# ------------------------------------------------------------------ the rules file (P5, P7)

def test_the_shipped_rules_file_loads_and_names_only_what_exists():
    rules = R.load()
    # U2's additive rules (contract YTGG90 §6.11) joined the shipped file: the return lanes' watch, its armed start
    # and its clock. Every name still has to exist — the loud refusal is the point of the test.
    assert set(rules.rules) == {"doorbell", "author_to_worker", "conductor_gone", "context_watchdog",
                                "return_start", "return_route", "return_clock"}
    assert rules.rules["context_watchdog"].every == 300.0 and rules.rules["conductor_gone"].hold == "landing"
    assert rules.rules["return_clock"].every == 5.0 and rules.rules["return_route"].do == "route_return"
    assert rules.text("did_not_start", author=A, target=S, check="admission", found="lines 1") == (
        f"{A} ended. I did not start {S}, because admission: lines 1. Nothing else was changed.")


@pytest.mark.parametrize("bad, says", [
    ('[rule.x]\nwhen = ["seat.endd"]\ndo = "wake"\n', "when = 'seat.endd' does not exist"),
    ('[rule.x]\nwhen = ["seat.ended"]\ndo = "wake"\nrequire = ["is_happy"]\n', "require = 'is_happy' does not exist"),
    ('[rule.x]\nwhen = ["seat.ended"]\ndo = "stop_seat"\n', "do = 'stop_seat' does not exist"),
    ('[rule.x]\nwhen = ["seat.ended"]\ndo = "wake"\ntext = "nope"\n', "names no [text.*]"),
    ('[rule.x]\nwhen = ["seat.ended"]\ndo = "wake"\nexpires = "1h"\n', "unknown field(s) expires"),
    ('[rule.x]\nwhen = ["seat.ended"]\ndo = "wake"\nevery = "soon"\n', "is not a duration"),
], ids=["kind", "check", "action", "text", "field", "duration"])
def test_a_rule_naming_what_does_not_exist_refuses_to_load_loudly(tmp_path, bad, says):
    path = tmp_path / "rules.toml"
    path.write_text(bad, encoding="utf-8")
    with pytest.raises(R.RulesError, match=says.replace("[", r"\[").replace("*", r"\*").replace("(", r"\(")
                       .replace(")", r"\)")):
        R.load(path)


# ------------------------------------------------------------------ the checks: each passing and failing

def ctx(store, meta, **kw):
    c = {"program": P, "socket": "WORK01", "author_socket": A, "made_at": T0 - 60, "fingerprint": "old",
         "label": "C-0001", "after": AUTHOR}
    return checks.Ctx(store, meta, T0, {"phase": "done", "session": AUTHOR}, {**c, **kw.pop("commitment", {})}, P,
                      {"note": lambda h: NOTES.get(h, ""), "open_work": lambda p: True, **kw})


def test_each_check_passes_and_fails():
    store, meta = Store.memory(), Meta()
    Switchboard(store, Seats(), meta).status()        # the tables exist
    meta.sockets[A] = {"status": "done"}
    c = ctx(store, meta)
    for name in ("ended_normally", "report_landed", "report_says_clear", "target_prompt_present",
                 "socket_never_started", "no_manager_steer_since", "within_cap", "no_handoff_begun"):
        assert checks.CHECKS[name](c).ok, name
    assert checks.CHECKS["admission"](ctx(store, meta, admission=lambda c: (True, "lines 2"))).ok
    meta.conductor = None
    assert checks.CHECKS["no_live_conductor"](c).ok and meta.fresh == 1     # confirmed by a fresh read
    # … and each fails, saying what it found
    assert not checks.CHECKS["ended_normally"](checks.Ctx(store, meta, T0, {"phase": "attention"}, c.commitment, P,
                                                          c.world)).ok
    meta.sockets[A] = {"status": "running"}
    assert checks.CHECKS["report_landed"](c).found == f"{A} reads running"
    NOTES[A] += "\nlaunch: hold · ask the Conductor first"
    assert not checks.CHECKS["report_says_clear"](c).ok
    NOTES[A] = NOTES[A].rsplit("\n", 1)[0]
    assert not checks.CHECKS["target_prompt_present"](ctx(store, meta, note=lambda h: "just notes")).ok
    meta.sockets[S] = {"sessions": ["ses_x"]}
    assert "ses_x" in checks.CHECKS["socket_never_started"](c).found
    store.event("meta", "steer.arrived", at=T0 - 30, program=P, session=COND, cause="relay", input="m2")
    assert "relay input m2" in checks.CHECKS["no_manager_steer_since"](c).found          # §23.1: a relay suspends
    assert not checks.CHECKS["admission"](c).ok                                        # unread before S1: doubt fails
    meta.silent = True
    assert not checks.CHECKS["no_live_conductor"](c).ok                                # UNKNOWN decides nothing
    for i in range(checks.CAP_PER_HOUR):
        row = actions.intend(store, "start_seat", event=i, commitment=i, program=P, now=T0 - 10)
        assert row
    assert not checks.CHECKS["within_cap"](c).ok
    failed, check = checks.run(["ended_normally", "report_landed"], c)
    assert failed == "report_landed" and not check.ok


def test_no_live_conductor_scopes_outage_by_backend_and_keeps_five_shared_cases():
    """Shared coverage contract with KAGHVA [ap:XX1K83]:
    1. Claude-only nobody-home decision is NOT held by an Antigravity-only outage.
    2. Antigravity Conductor stays unknown when antigravity is silent or not_offered.
    4. not_offered stays non-blocking for non-Antigravity decisions.
    5. Whole-host outage (claude + antigravity silent) keeps holding.
    """
    ok = coverage_entry("ok")
    agy_silent = coverage_entry("silent", since=T0, why="antigravity down")
    claude_silent = coverage_entry("silent", since=T0, why="claude host down")
    agy_not_offered = coverage_entry("not_offered", why="host predates antigravity_feed")

    class ScopedMeta:
        def __init__(self, tenures, coverage):
            self.tenures = tenures
            self.coverage = coverage

        def program(self, handle, fresh=False):
            return NS(handle=handle, conductor=None, tenures=self.tenures, running=(), coverage=self.coverage,
                      records={"quick": None, "card": None, "why": []})

    store = Store.memory()
    Switchboard(store, Seats(), Meta()).status()
    cc_tenures = ({"number": 2, "session": COND, "state": "ended", "live": False},)
    agy_sid = "agy-11111111-2222-4333-8444-555555555555"
    agy_tenures_unk = ({"number": 2, "session": agy_sid, "state": "UNKNOWN", "live": None},)
    agy_tenures_dead = ({"number": 2, "session": agy_sid, "state": "ended", "live": False},)

    # 1. Claude-only decision not held by Antigravity-only outage (even when linked reflects silent antigravity).
    m1 = ScopedMeta(cc_tenures, {"claude": ok, "opencode": ok, "antigravity": agy_silent,
                                 "workflowy": ok, "linked": agy_silent})
    assert checks.CHECKS["no_live_conductor"](ctx(store, m1)).ok

    # 2. Antigravity-dependent decision stays unknown when antigravity is silent or not_offered.
    m2a = ScopedMeta(agy_tenures_unk, {"claude": ok, "opencode": ok, "antigravity": agy_silent, "workflowy": ok})
    m2b = ScopedMeta(agy_tenures_unk, {"claude": ok, "opencode": ok, "antigravity": agy_not_offered, "workflowy": ok})
    assert not checks.CHECKS["no_live_conductor"](ctx(store, m2a)).ok
    assert not checks.CHECKS["no_live_conductor"](ctx(store, m2b)).ok
    # When antigravity IS ok and the agy- Conductor is dead, nobody-home passes.
    m2c = ScopedMeta(agy_tenures_dead, {"claude": ok, "opencode": ok, "antigravity": ok, "workflowy": ok})
    assert checks.CHECKS["no_live_conductor"](ctx(store, m2c)).ok

    # 4. not_offered stays non-blocking for Claude-only decisions.
    m4 = ScopedMeta(cc_tenures, {"claude": ok, "opencode": ok, "antigravity": agy_not_offered, "workflowy": ok})
    assert checks.CHECKS["no_live_conductor"](ctx(store, m4)).ok

    # 5. Whole-host outage holds both Claude and Antigravity decisions.
    whole = {"claude": claude_silent, "opencode": ok, "antigravity": agy_silent, "workflowy": ok}
    assert not checks.CHECKS["no_live_conductor"](ctx(store, ScopedMeta(cc_tenures, whole))).ok
    assert not checks.CHECKS["no_live_conductor"](ctx(store, ScopedMeta(agy_tenures_unk, whole))).ok


def test_a_steer_that_is_not_a_managers_word_suspends_nothing():
    store, meta = Store.memory(), Meta()
    Switchboard(store, Seats(), meta).status()
    for cause in ("notice", "ask", "resume", "peer"):
        store.event("meta", "steer.arrived", at=T0 - 30, program=P, session=COND, cause=cause)
    assert checks.CHECKS["no_manager_steer_since"](ctx(store, meta)).ok


# ------------------------------------------------------------------ P11: intent, act, outcome, and a crash between

def test_a_crash_between_intent_and_outcome_settles_a_start_by_the_sockets_sessions_never_a_second():
    store = Store.memory()
    actions.ensure(store)
    runs = []
    for on, outcome in ((["ses_started"], "done"), ([], "failed")):
        row = actions.intend(store, "start_seat", event=len(runs) + 1, commitment=7, program=P, target=S)
        with store.once(row["key"]) as act:                     # the intent, then the crash
            act.intend({"socket": S, "command": ["quick"]})
        said = actions.settle_start(store, row["key"], sessions_on=lambda s: on)
        assert outcome in said
        assert store.read("SELECT state FROM sb_actions WHERE id=?", (row["id"],))[0]["state"] == outcome
        runs.append(said)
    assert actions.intend(store, "start_seat", event=1, commitment=7, program=P) is None   # one action per cause
    adopted = actions.intend(store, "start_seat", event=9, commitment=8, program=P, target=S)
    got = actions.start_seat(store, adopted, {"socket": "WORK01", "label": "C-0008", "command": ["quick"]},
                             sessions_on=lambda s: ["ses_there"], runner=lambda *a: pytest.fail("a second start"))
    assert got["state"] == "done" and got["evidence"]["adopted"] == "ses_there"


def test_a_crash_between_intent_and_outcome_settles_a_wake_by_its_message_id():
    store = Store.memory()
    actions.ensure(store)
    adapter = Adapter()
    door = Door(store, {"claude": adapter})
    row = actions.intend(store, "wake", event=3, rule="doorbell", program=P, target=COND)
    with store.once(row["key"]) as act:                         # the Door's intent with its exact id, then the crash
        act.intend({"session": COND, "backend": "claude", "message_id": "u-exact", "message": "m", "stamp": None,
                    "when": "now"})
    adapter.seen["u-exact"] = Native("delivered", "it arrived before the crash", "m")
    door.settle(row["key"], gone=lambda s: False)               # the keeper's first step
    assert actions.reconcile(store) == [f"{row['key']}: settled done"]
    assert adapter.sent == [] and ("action.done", "wake", "done", False) in kinds(store)


# ------------------------------------------------------------------ P9: one owner per start

@pytest.mark.parametrize("force", [False, True])
@pytest.mark.parametrize("claude", [False, True])
def test_an_unreadable_commitments_table_warns_once_and_keeps_checking_the_socket(
        monkeypatch, capsys, force, claude):
    import oc_seat
    checked = []

    def unreadable(socket):
        raise OSError("The commitments table\ncannot be read.")

    monkeypatch.setattr(oc_seat, "armed_commitment", unreadable)
    monkeypatch.setattr(oc_seat, "busy_seats_on_socket",
                        lambda socket: checked.append(socket) or (True, []))
    oc_seat.guard_socket(S, force, claude=claude)
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1
    assert "Switchboard's commitments table could not be read" in lines[0]
    assert "The commitments table cannot be read." in lines[0]
    assert "--force" not in lines[0]
    assert checked == [S]


def test_unreadable_commitments_do_not_bypass_a_busy_socket(monkeypatch):
    import oc_seat

    def unreadable(socket):
        raise OSError("The commitments table cannot be read.")

    monkeypatch.setattr(oc_seat, "armed_commitment", unreadable)
    monkeypatch.setattr(oc_seat, "busy_seats_on_socket",
                        lambda socket: (True, [{"id": "ses_busy", "title": "A busy worker"}]))
    with pytest.raises(SystemExit, match="still running"):
        oc_seat.guard_socket(S, False)


def test_a_missing_engine_store_still_allows_a_start(monkeypatch, tmp_path, capsys):
    import oc_seat
    import engine.store
    monkeypatch.setattr(engine.store, "default_path", lambda: tmp_path / "absent.sqlite3")
    monkeypatch.setattr(engine.store.Store, "reader", lambda: pytest.fail("No missing store is opened."))
    monkeypatch.setattr(oc_seat, "busy_seats_on_socket", lambda socket: (True, []))
    oc_seat.guard_socket(S, False)
    assert capsys.readouterr().out == ""


def test_p9_refuses_every_other_start_on_an_armed_socket_force_included_and_lets_its_own_through(monkeypatch):
    import oc_seat
    store = Store.open()                                       # conftest's private live store (OC_ENGINE_DIR)
    c = commitments.make(store, program=P, socket=S, watch=None, agent="quick-opus55-max", command=["quick"],
                         made_by=COND, body={"after": AUTHOR, "author_socket": A})
    monkeypatch.setattr(oc_seat, "busy_seats_on_socket", lambda socket: (True, []))
    for force in (False, True):
        with pytest.raises(SystemExit) as refused:
            oc_seat.guard_socket(S, force)
        assert str(refused.value) == (f"❌ refusing to start: {S} is armed by C-0001: the Switchboard starts it when "
                                      f"{A} lands clear. Cancel it first: oc.sh switchboard cancel {c['id']}.")
    monkeypatch.setenv(commitments.ENV, c["label"])
    oc_seat.guard_socket(S, False)                              # the commitment's own start passes
    monkeypatch.delenv(commitments.ENV)
    oc_seat.guard_socket("[ap:OTHER1]", False)                  # another socket is not armed
    commitments.cancel(store, c["id"], by=COND, why="done by hand")
    oc_seat.guard_socket(S, False)


def test_the_fork_path_meets_the_same_guard(monkeypatch):
    import argparse
    import oc_seat
    store = Store.open()
    commitments.make(store, program=P, socket=S, watch=None, agent="a", command=["quick"], made_by=COND)
    monkeypatch.setattr(oc_seat, "busy_seats_on_socket", lambda socket: (True, []))
    monkeypatch.setattr(oc_seat, "base_session", lambda b: pytest.fail("refused before the fork"))
    a = argparse.Namespace(base="sb-h", socket=S, parent_seat=None, title=None, no_wait=True, timeout=1, force=True,
                           row=None)
    with pytest.raises(SystemExit, match="is armed by C-0001"):
        oc_seat.cmd_fork(a)


def test_a_second_commitment_on_one_socket_is_refused():
    sb, store, meta, _ = board()
    meta.sessions[AUTHOR] = {"socket": A, "program": P, "place": "PROGRAM"}
    with pytest.raises(SwitchboardError, match="not opted into stage 2"):   # stage 1 arms nothing (S1)
        sb.commit(P, after=AUTHOR, start=S, agent="quick-opus55-max", by=COND, now=T0)
    sb.on(by="test", why="a fixture program", program=P)
    first = sb.commit(P, after=AUTHOR, start=S, agent="quick-opus55-max", by=COND, now=T0)
    assert first["label"] == "C-0001" and first["author_socket"] == A
    with pytest.raises(SwitchboardError, match="already armed by C-0001"):
        sb.commit(P, after=AUTHOR, start=S, agent="quick-opus55-max", by=COND)
    sb.cancel(1, by=COND, why="no longer wanted")
    with pytest.raises(SwitchboardError, match="cancelled: it cannot become armed"):
        sb.confirm(1, by=COND)


# ------------------------------------------------------------------ conductor_gone: told once, the landing held

def recorded(alerts):
    """The world's alert to the Manager on duty, recorded (its real path: test_conductor_gone_reaches_the_primary_…)."""
    return lambda text, **kw: alerts.append((text, kw)) or {"n": len(alerts), "delivery": "batch", "to": "inbox"}


def test_a_program_whose_conductor_finished_owes_no_successor_so_its_gone_session_alerts_nobody():
    """The Manager on duty's own watch on a Conductor (unit 1's, registered at every start) is not open work: a
    Conductor whose session goes after its program finished is that watch's to ring (its finish), never nobody_home."""
    sb, store, meta, seats = board()                            # the board's alert fails the test if it is called
    W.register(store, key="PROG01", target=COND, program=P, conductor=True, now=T0 - 100)
    meta.conductor = None
    store.event("meta", "conductor.gone", at=T0, program=P, session=COND, subject=None)
    ended(store, COND, phase="gone", at=T0 + 1)
    sb.step(T0 + 2)
    assert store.read("SELECT * FROM sb_actions WHERE target='manager'") == []


def test_conductor_gone_tells_the_manager_once_holds_the_landing_and_the_next_ignition_carries_it():
    alerts = []
    sb, store, meta, seats = board(alert=recorded(alerts))
    sb.watch("ses_worker", owner=f"conductor:{P}", program=P, by=COND, now=T0 - 100)   # open work: its wait
    meta.conductor = None                                       # nobody is home
    meta.sockets[S] = {"status": "done", "heading": "## Result"}
    ended(store, "ses_worker", subject="WORK01")
    sb.step(T0)
    assert len(alerts) == 1 and seats.delivered == []           # never the literal manager address to Seats
    text, kw = alerts[0]
    assert (kw["sender"], kw["kind"], kw["program"]) == ("Switchboard", "seat.gone", P)
    assert f"{S} landed (done: ## Result) in {P} and no Conductor is live" in text
    assert f'To seat one: oc.sh launch "{P}" --resume' in text and "build" in text
    ended(store, "ses_helper", subject=None, at=T0 + 5)         # still nobody home: held, never told twice
    sb.step(T0 + 5)
    assert len(alerts) == 1
    message, taken = digest.Digest(store, meta).attach("cc-new", "You are the CONDUCTOR. Read [ap:QE4RXD].",
                                                       program=P)
    assert "While nobody was here:" in message and f"{S} landed (done: ## Result)" in message
    assert "ses_helper ended its turn (done)" in message
    taken("delivered", "ignition:cc-new")
    assert digest.Digest(store, meta).attach("cc-new", "next", program=P)[0] == "next"


def test_conductor_gone_decides_nothing_while_a_conductor_is_live_or_its_source_is_silent():
    sb, store, meta, seats = board()
    sb.watch("ses_worker", owner=f"conductor:{P}", program=P, by=COND, now=T0 - 100)   # open work: its wait
    ended(store, "ses_worker")
    sb.step(T0)
    meta.conductor, meta.silent = None, True
    ended(store, "ses_worker", at=T0 + 5)
    sb.step(T0 + 5)
    assert seats.delivered == []


# ------------------------------------------------------------------ the digest

def test_a_digest_is_taken_only_on_a_delivered_or_pending_receipt_inside_the_label():
    import oc_steer
    store, meta = Store.memory(), Meta()
    digest.add(store, P, f"{A} landed clear and I started {S} on quick-opus55-max, as you arranged (C-0001).", now=T0)
    label = oc_steer.compose("Carry on.", False, "343", sender="Manager-Session-343", reply="oc.sh steer --manager")
    message, taken = digest.Digest(store, meta).attach(COND, label)
    assert digest.HEADER in message and oc_steer.LABEL_TAIL.search(message)   # still the label grammar
    assert message.index(digest.HEADER) < message.index("(from Manager-Session-343")
    taken("refused", "k1")
    assert digest.queued(store, P)                               # a refused send leaves it queued
    taken("pending", "k2")
    assert digest.queued(store, P) == [] and store.read("SELECT taken_key FROM sb_digest")[0]["taken_key"] == "k2"
    assert digest.Digest(store, meta).attach("cc-someone-else", "hi") == ("hi", digest._nothing)


def test_the_door_carries_the_digest_through_its_hook_and_marks_it_taken():
    store, meta = Store.memory(), Meta()
    adapter = Adapter()
    door = Door(store, {"claude": adapter}, attach=digest.Digest(store, meta).attach)
    digest.add(store, P, "a start made for you", now=T0)
    got = door.send(COND, "your worker landed", key="k-door", label="Switchboard")
    assert got.state == "delivered" and "a start made for you" in adapter.sent[0][1] and digest.queued(store) == []
    again = door.send(COND, "your worker landed", key="k-door", label="Switchboard")   # a retry: the same message
    assert again.state == "delivered" and len(adapter.sent) == 1


# ------------------------------------------------------------------ the prepared wake (contract YTGG90 §6.7, QHU7PY)

def test_attach_is_prepare_then_take_one_formatter_and_one_taken_mark():
    """attach's two halves: prepare is the very message attach composes, with exactly the ids of the lines inside it,
    and marks nothing; take marks exactly the ids it is handed, under the key, only on delivered or pending."""
    store, meta = Store.memory(), Meta()
    mine = [digest.add(store, P, "a start made for you", now=T0),
            digest.add(store, P, "a landing kept for you", held=True, now=T0 + 1)]
    theirs = digest.add(store, "[ap:OTHER1]", "another program's line", now=T0)
    d = digest.Digest(store, meta)
    prepared = d.prepare(COND, "your worker landed", program=P)
    assert prepared == {"message": d.attach(COND, "your worker landed", program=P)[0], "digest_ids": mine}
    assert digest.HEADER in prepared["message"] and digest.HELD in prepared["message"]
    assert len(digest.queued(store)) == 3                                 # preparing marks nothing
    assert d.prepare(COND, "hi", program="[ap:NONE01]") == {"message": "hi", "digest_ids": []}
    assert d.take(mine, "refused", "k1") == 0 and d.take(mine, None, "k1") == 0   # refused or unknown: still queued
    assert d.take(mine[:1], "pending", "k2") == 1                         # exactly the ids handed, no more
    assert d.take(mine, "delivered", "k3") == 1                           # a line already taken keeps its key
    assert d.take([], "delivered", "k4") == 0
    assert [(r["id"], r["taken_key"]) for r in store.read("SELECT id, taken_key FROM sb_digest ORDER BY id")] == [
        (mine[0], "k2"), (mine[1], "k3"), (theirs, None)]


def test_a_wake_handed_a_prepared_message_sends_exactly_it_never_attaches_again_and_takes_exactly_its_ids():
    """The owner seam [ap:QHU7PY] on U2's route child's own board (return_lanes._child_board, built without a Keeper:
    its Door has no message hook, so _wake's is the only attach), only its native adapter the test's: the prepared
    message is the message sent, a line queued after the preparation neither rides nor is taken, and exactly the
    prepared ids are taken under this wake's key."""
    import oc_steer
    from engine.switchboard import return_lanes
    store = Store.memory()
    sb = return_lanes._child_board(store)
    assert sb.seats.door.attach is None
    adapter = Adapter()
    sb.seats.door._adapters = {"claude": adapter}                         # the native boundary, behind its own Door
    rode = [digest.add(store, P, "a start made for you", now=T0), digest.add(store, P, "C-0002 fired", now=T0 + 1)]
    prepared = sb.digest.prepare(COND, "your worker landed", program=P)
    late = digest.add(store, P, "queued after the preparation", now=T0 + 2)
    got = sb._wake(f"conductor:{P}", "your worker landed", event=None, rule="prepared", program=P, now=T0 + 3,
                   session=COND, prepared=prepared)
    assert (got["state"], got["receipt"]["state"]) == ("done", "delivered")
    assert adapter.sent == [(COND, oc_steer.compose(prepared["message"], False, None, sender="Switchboard"))]
    assert adapter.sent[0][1].count(digest.HEADER) == 1 and "queued after the preparation" not in adapter.sent[0][1]
    assert [(r["id"], r["taken_key"]) for r in store.read(
        "SELECT id, taken_key FROM sb_digest WHERE taken_key IS NOT NULL ORDER BY id")] == [(i, got["key"]) for i in rode]
    assert [r["id"] for r in digest.queued(store, P)] == [late]          # it rides the next message


def test_a_wake_without_a_prepared_message_still_attaches_the_programs_digest_as_it_sends():
    """The keyword absent, as every caller passes today: _wake attaches the program's lines queued when it sends, the
    newest included, and takes them under its key on the receipt."""
    sb, store, meta, seats = board()
    adapter = seats.door._adapters["claude"]
    ids = [digest.add(store, P, "a start made for you", now=T0), digest.add(store, P, "queued just before", now=T0 + 2)]
    got = sb._wake(f"conductor:{P}", "your worker landed", event=None, rule="today", program=P, now=T0 + 3,
                   session=COND)
    (session, message), = adapter.sent
    assert session == COND and "your worker landed" in message and "queued just before" in message
    assert message.count(digest.HEADER) == 1
    assert [(r["id"], r["taken_key"]) for r in store.read("SELECT id, taken_key FROM sb_digest ORDER BY id")] == [
        (i, got["key"]) for i in ids]


@pytest.mark.parametrize("state", ["delivered", "pending", "refused", "uncertain", "no receipt"])
def test_a_prepared_wake_takes_its_ids_only_on_a_delivered_or_pending_receipt(state):
    """Refused, uncertain, or no receipt at all (the Door raised: nothing known to be sent) leaves them queued."""
    sb, store, meta, seats = board()
    seats.door._adapters["claude"].state = "delivered" if state == "no receipt" else state
    ids = [digest.add(store, P, "a start made for you", now=T0)]
    prepared = sb.digest.prepare(COND, "your worker landed", program=P)
    got = sb._wake(f"conductor:{P}", "your worker landed", event=None, rule="prepared", program=P, now=T0 + 1,
                   session="not-a-session" if state == "no receipt" else COND, prepared=prepared)
    assert (got["receipt"] or {}).get("state") == (None if state == "no receipt" else state)
    taken = state in ("delivered", "pending")
    assert [r["id"] for r in digest.queued(store, P)] == ([] if taken else ids)
    assert [r["taken_key"] for r in store.read("SELECT taken_key FROM sb_digest")] == [got["key"] if taken else None]


def test_a_prepared_wake_refused_before_admission_is_rung_again_with_the_same_message_under_the_same_key():
    """again (a held landing; U2's deliver passes it): the same prepared message and ids under the same key, never
    attached afresh, so a line queued while it was held stays for the next message."""
    import oc_steer
    sb, store, meta, seats = board()
    adapter = seats.door._adapters["claude"]
    first_line = digest.add(store, P, "a start made for you", now=T0)
    prepared = sb.digest.prepare(COND, "your worker landed", program=P)
    wake = {"event": None, "rule": "held", "program": P, "session": COND, "prepared": prepared}
    adapter.state = "refused"
    first = sb._wake(f"conductor:{P}", "your worker landed", now=T0 + 1, **wake)
    assert first["state"] == "refused" and [r["id"] for r in digest.queued(store, P)] == [first_line]
    late = digest.add(store, P, "queued while it was held", now=T0 + 2)
    adapter.state = "delivered"
    assert sb._wake(f"conductor:{P}", "your worker landed", now=T0 + 3, **wake) is None      # once per cause
    again = sb._wake(f"conductor:{P}", "your worker landed", now=T0 + 4, again=True, **wake)
    composed = oc_steer.compose(prepared["message"], False, None, sender="Switchboard")
    assert (again["state"], again["key"]) == ("done", first["key"]) and adapter.sent == [(COND, composed)] * 2
    assert [r["id"] for r in digest.queued(store, P)] == [late]
    assert store.read("SELECT taken_key FROM sb_digest WHERE id=?", (first_line,))[0]["taken_key"] == first["key"]


# ------------------------------------------------------------------ stage 1: mirror rows, would-have, the switch

def test_a_mirrored_wait_records_what_it_would_have_done_and_wakes_nobody():
    sb, store, meta, seats = board()
    row = sb.watch("ses_worker", owner=f"conductor:{P}", program=P, by=COND, now=T0)
    assert row["mode"] == "mirror"
    ended(store, "ses_worker", subject="WORK01")
    sb.step(T0 + 1)
    assert seats.delivered == [] and ("action.done", "wake", "would", True) in kinds(store)
    W.close_row(store, row["id"], now=T0 + 2)
    m = sb.status(P, since=T0 - 60, mirror=True)["mirror"]
    assert (m["waits"], m["would_have_woken"], m["matched"]) == (1, 1, 1)
    sb.step(T0 + 3)                                               # never twice for one cause
    assert [k for k in kinds(store) if k[1] == "wake"] == [("action.done", "wake", "would", True)]


def test_a_waits_own_row_is_mirrored_in_every_stage_and_never_taken_for_the_manager_on_dutys():
    """§18 beside unit 1's rows: a wait's own row (oc_seat.sh wait, through waiting) is mirrored even in an opted-in
    program (its waiter wakes itself); a Manager's (owner manager, like unit 1's) is never re-registered, found or
    claimed as the Manager on duty's; a socket wait's row ([ap:S]) is matched by the socket its session ends on."""
    sb, store, meta, seats = board()
    with store.write("sb") as tx:
        tx.execute("INSERT INTO sb_switch(scope, off, opted_in, by, at, why) VALUES ('PROG01', 0, 1, 'test', ?, 'in')",
                   (T0,))
    assert sb.watch("ses_x", owner=f"conductor:{P}", program=P, by=COND, now=T0)["mode"] == "deliver"   # the verb
    mine = sb.watch(COND, owner="manager", program=P, by="cc-manager", mirror=True, now=T0)   # a Manager waits on it
    sock = sb.watch(S, owner=f"conductor:{P}", program=P, by=COND, mirror=True, now=T0)       # a socket wait
    assert (mine["mode"], sock["mode"]) == ("mirror", "mirror")
    duty, already, _ = W.register(store, key=P, target=COND, program=P, conductor=True, now=T0 + 1)   # unit 1's
    assert duty["id"] not in (mine["id"], sock["id"]) and not already and duty["mode"] == "deliver"
    assert W.find(store, COND)["id"] == duty["id"]
    assert W.set_claim(store, COND, {"pid": 1, "fork": "f"}, program=P)[0]["id"] == duty["id"]
    assert [w["id"] for w in W.live(store) if W.on_duty(w)] == [duty["id"]]
    ended(store, "ses_worker", subject="WORK01")                  # a session on the waited socket ends
    sb.step(T0 + 2)
    assert seats.delivered == [] and [k for k in kinds(store) if k[1] == "wake"] == [("action.done", "wake", "would",
                                                                                     True)]


def test_the_off_switch_stops_starts_and_conductor_wakes_never_the_managers_alerts():
    runs = []
    sb, store, meta, seats = board(admission=lambda c: (True, "lines 2"), sessions_on=lambda s: [],
                                   runner=lambda argv, env: runs.append((argv, env)) or (0, "started ses_new"))
    meta.sockets[A] = {"status": "done"}
    meta.sessions[AUTHOR] = {"socket": A, "program": P, "place": "PROGRAM"}
    with store.write("sb") as tx:                                 # S1 opts a program in; here by hand
        tx.execute("INSERT INTO sb_switch(scope, opted_in) VALUES ('PROG01', 1)")
    sb.off(by="Dan", why="testing the switch")
    written, NOTES[S] = NOTES[S], ""                              # the author writes the worker's prompt after the
    c = sb.commit(P, after=AUTHOR, start=S, agent="quick-opus55-max", by=COND, now=T0)   # commitment is made
    NOTES[S] = written
    ended(store, AUTHOR, subject="AUTH01")
    sb.step(T0 + 1)
    assert runs == [] and ("action.done", "start_seat", "would", True) in kinds(store)
    assert seats.door is not None and seats.delivered == []          # nobody woken while off ...
    c2 = commitments.get(store, c["id"])
    assert c2["state"] == "suspended"                              # ... and the socket is not silently held armed:
    assert "the Switchboard was off" in digest.queued(store, P)[0]["text"]   # the line waits for its next message
    sb.on(by="Dan", why="back on")
    sb.confirm(c["id"], by=COND, now=T0 + 10)                      # its Conductor confirms: the checks run now
    sb.step(T0 + 11)
    assert len(runs) == 1 and runs[0][1] == {"OC_SB_COMMITMENT": "C-0001"} and runs[0][0][:3] == [
        "quick", "--agent", "quick-opus55-max"]
    assert commitments.get(store, c["id"])["state"] == "fired" and "started" in digest.queued(store, P)[-1]["text"]


def test_the_mirror_node_is_written_at_the_first_commitment_and_only_when_something_changes():
    store = Store.memory()
    commitments.ensure(store)
    actions.ensure(store)
    calls = []
    door = NS(create=lambda parent, name, note: calls.append(("create", parent, name, note)) or "node-1",
              rewrite=lambda node, note: calls.append(("rewrite", node, note)))
    assert mirror.write(store, P, door=door) is None and calls == []   # nothing armed: no node
    commitments.make(store, program=P, socket=S, watch=None, agent="a", command=["quick"], made_by=COND, now=T0)
    assert "1 armed" in mirror.write(store, P, door=door)
    assert calls[0][:3] == ("create", P, "📟 Switchboard · PROG01") and "C-0001 · armed" in calls[0][3]
    assert mirror.write(store, P, door=door) is None                  # unchanged: not written again
    row = actions.intend(store, "start_seat", event=1, commitment=1, program=P, target=S)
    actions.finish(store, row, "done", evidence={"why": "started ses_new"})
    mirror.write(store, P, door=door)
    assert calls[-1][0] == "rewrite" and "start_seat done" in calls[-1][2]


# ================================================================== stage 2 (S1, spec VXED27 §18, §25 S1): a fixture
# program only, opted in here; no live program is opted in (the switch defaults off, §30.6)

from engine.switchboard import owned_watches  # noqa: E402

SUCC = "cc-e0000000-0000-4000-8000-00000000000e"
AUTHOR_NOTE = ("```yaml\ndispatch:\n  role: PROMPT_AUTHOR\n  agent: quick-opus55-xhigh\n  prompt_for:\n"
               "    - socket: '[ap:WORK01]'\n      agent: quick-opus55-max\n      dispatch:\n        role: IMPLEMENTER\n"
               "```\n")
CLEAR = "\n## Result\nThe prompt is written.\nlaunch: clear"


def opted(notes=None, runs=None, **world):
    """A board whose fixture program PROG01 is opted into stage 2: the author's socket holds its prompt_for, the
    worker's socket is still empty (the author writes it), and a start is recorded, never made."""
    notes = notes if notes is not None else {A: AUTHOR_NOTE, S: ""}
    runs = runs if runs is not None else []
    sb, store, meta, seats = board(**{"note": lambda h: notes.get(h, ""), "admission": lambda c: (True, "1 of 3"),
                                      "sessions_on": lambda s: [],
                                      "runner": lambda argv, env: runs.append((argv, env)) or (0, "ses_worker"),
                                      **world})
    sb.on(by="test", why="a fixture program (S1)", program=P)
    meta.sockets[A] = {"status": "done", "heading": "## Result"}
    meta.sessions[AUTHOR] = {"socket": A, "program": P, "place": "PROGRAM"}
    return sb, store, meta, seats, seats.door._adapters["claude"], notes, runs


def test_the_use_case_the_author_lands_clear_the_worker_starts_once_unwoken_and_the_digest_rides_the_next_message():
    sb, store, meta, seats, adapter, notes, runs = opted()
    armed = sb.then_start(P, A, after=AUTHOR, by=COND, now=T0)            # --then-start: the author socket's prompt_for
    assert [(c["label"], c["socket"], c["agent"]) for c in armed] == [("C-0001", "WORK01", "quick-opus55-max")]
    assert owned_watches(COND, store=store, meta=meta) == 1               # the Conductor waits on the commitment's watch
    notes[S] = "session_role: IMPLEMENTER\nBuild it."                     # the author writes the worker's prompt
    notes[A] += CLEAR                                                     # and lands clear
    ended(store, AUTHOR, subject="AUTH01", at=T0 + 60)
    sb.step(T0 + 61)
    assert len(runs) == 1 and runs[0][1] == {"OC_SB_COMMITMENT": "C-0001"} and runs[0][0][:5] == [
        "quick", "--agent", "quick-opus55-max", "--socket", S]
    assert adapter.sent == [] and seats.delivered == []                  # the Conductor is not woken
    assert commitments.get(store, 1)["state"] == "fired"
    assert owned_watches(COND, store=store, meta=meta) == 1               # it now owns the worker's doorbell
    sb.step(T0 + 62)
    ended(store, AUTHOR, subject="AUTH01", at=T0 + 63)                    # the author's later turn starts nothing more
    sb.step(T0 + 64)
    assert len(runs) == 1
    meta.sockets[S] = {"status": "done", "heading": "## Result", "sessions": ["ses_worker"]}
    ended(store, "ses_worker", subject="WORK01", at=T0 + 900)             # the worker lands
    sb.step(T0 + 901)
    assert [s for s, _ in adapter.sent] == [COND]                         # woken once, for the landing ...
    woke = adapter.sent[0][1]
    assert f"{S} landed: done: ## Result" in woke and digest.HEADER in woke   # ... with the digest on that message
    assert f"{A} landed clear and I started {S} on quick-opus55-max, as you arranged (C-0001)" in woke
    assert digest.queued(store, P) == [] and owned_watches(COND, store=store, meta=meta) == 0


def test_each_failing_check_wakes_the_conductor_naming_it():
    cases = {
        "ended_normally": lambda sb, store, meta, notes: "attention",
        "report_landed": lambda sb, store, meta, notes: meta.sockets.__setitem__(A, {"status": "running"}),
        "report_says_clear": lambda sb, store, meta, notes: notes.__setitem__(A, AUTHOR_NOTE + "\nlaunch: hold · why"),
        "target_prompt_present": lambda sb, store, meta, notes: notes.__setitem__(S, ""),
        "socket_never_started": lambda sb, store, meta, notes: meta.sockets.__setitem__(S, {"sessions": ["ses_x"]}),
        "no_manager_steer_since": lambda sb, store, meta, notes: store.event(
            "meta", "steer.arrived", at=T0 + 30, program=P, session=COND, cause="manager", input="m9"),
        "admission": None, "within_cap": None, "its start": None}
    for check, setup in cases.items():
        world = {"admission": lambda c: (False, "lines 1: 1 running")} if check == "admission" else {}
        runs = []
        if check == "its start":
            world["runner"] = lambda argv, env: runs.append(argv) or (7, "❌ the seat cap is reached")
        sb, store, meta, seats, adapter, notes, _ = opted(runs=runs, **world)
        sb.commit(P, after=AUTHOR, start=S, agent="quick-opus55-max", by=COND, now=T0)
        notes[S], notes[A] = "session_role: IMPLEMENTER\nBuild it.", AUTHOR_NOTE + CLEAR
        if check == "within_cap":
            for i in range(checks.CAP_PER_HOUR):
                actions.intend(store, "start_seat", event=1000 + i, commitment=900 + i, program=P, now=T0)
        phase = setup(sb, store, meta, notes) if setup else None
        ended(store, AUTHOR, subject="AUTH01", phase=phase if isinstance(phase, str) else "done", at=T0 + 60)
        sb.step(T0 + 61)
        assert [s for s, _ in adapter.sent] == [COND], check                 # woken once, naming the check
        said, state = adapter.sent[0][1], commitments.get(store, 1)["state"]
        if check == "no_manager_steer_since":
            assert state == "suspended" and "C-0001 is suspended because a Manager's word" in said, said
        else:
            assert f"I did not start {S}, because {check}:" in said, said
            assert state == ("held" if check == "report_says_clear" else "failed"), (check, state)
        assert runs == ([["quick", "--agent", "quick-opus55-max", "--socket", S, "--program", P, "--no-wait"]]
                        if check == "its start" else []), check
        assert owned_watches(COND, store=store, meta=meta) == 0, check       # nothing left that would wake it


def test_a_managers_steer_and_a_relay_of_the_primarys_line_suspend_with_the_line_on_that_message():
    import oc_stamp
    for kind, sender, suspends in (("steer", "manager", True), ("relay", "inbox", True), ("notice", "script", False),
                                   ("question", "conductor", False)):
        sb, store, meta, seats, adapter, notes, runs = opted()
        sb.commit(P, after=AUTHOR, start=S, agent="quick-opus55-max", by=COND, now=T0)
        stamp, _ = oc_stamp.send_stamp(kind=kind, sender="someone", sender_kind=sender)
        message, taken = digest.Digest(store, meta).attach(COND, "Carry on.", program=P, stamp=stamp)
        state = commitments.get(store, 1)["state"]
        if not suspends:
            assert state == "armed" and message == "Carry on.", kind
            continue
        assert state == "suspended", kind
        assert "C-0001 is suspended because a Manager's message" in message and digest.HEADER in message, kind
        taken("delivered", f"steer-{kind}")
        assert digest.queued(store, P) == []                              # it rode on that very message
        notes[S], notes[A] = "session_role: IMPLEMENTER\nBuild it.", AUTHOR_NOTE + CLEAR
        ended(store, AUTHOR, subject="AUTH01", at=T0 + 60)
        sb.step(T0 + 61)
        assert runs == [] and adapter.sent == []                          # suspended: nothing starts, nothing new said
        sb.confirm(1, by=COND, now=T0 + 70)                               # its Conductor confirms: the checks run now
        sb.step(T0 + 71)
        assert len(runs) == 1 and commitments.get(store, 1)["state"] == "fired", kind


def test_a_watch_outlives_its_conductor_and_a_successor_is_woken_in_its_place():
    sb, store, meta, seats, adapter, notes, runs = opted()
    w = sb.watch("ses_worker", owner=f"conductor:{P}", program=P, by=COND, now=T0)
    assert w["mode"] == "deliver" and owned_watches(COND, store=store, meta=meta) == 1
    meta.conductor = SUCC                                                 # COND died; its successor is seated
    assert owned_watches(COND, store=store, meta=meta) == 0 and owned_watches(SUCC, store=store, meta=meta) == 1
    ended(store, "ses_worker", subject=None, at=T0 + 60)
    sb.step(T0 + 61)
    assert [s for s, _ in adapter.sent] == [SUCC] and "ses_worker" in adapter.sent[0][1]


def test_the_context_watchdog_wakes_its_conductor_then_tells_the_manager_at_the_second_firing():
    alerts = []
    sb, store, meta, seats, adapter, notes, runs = opted(context=lambda s: (0.72, 0.70), alert=recorded(alerts))
    sb.step(T0 + 300)                                                     # due: five minutes since the first pass
    assert [s for s, _ in adapter.sent] == [COND] and "you are at 72% of your window" in adapter.sent[0][1]
    assert "your hand-off target is 70%" in adapter.sent[0][1] and seats.delivered == []
    sb.step(T0 + 450)                                                     # not due yet
    sb.step(T0 + 600)                                                     # the second consecutive firing: the Manager
    assert len(adapter.sent) == 1 and [a[1]["kind"] for a in alerts] == ["seat.stalled"] and seats.delivered == []
    assert "has begun no hand-off" in alerts[0][0] and alerts[0][1]["sender"] == "Switchboard"
    sb.step(T0 + 900)                                                     # once each, per tenure
    assert len(adapter.sent) == 1 and len(alerts) == 1
    # U2's return_clock rule (contract YTGG90 §6.11) journals its own timer.fired ticks; the watchdog's three are its
    # own, counted by rule.
    assert len([e for e in store.events(kinds=["timer.fired"]) if e.get("rule") == "context_watchdog"]) == 3
    quiet = opted(context=lambda s: (0.40, 0.70))                         # below its target: nobody is woken
    quiet[0].step(T0 + 300)
    assert quiet[4].sent == [] and quiet[3].delivered == []
    idle, *_ = board(context=lambda s: pytest.fail("no program is opted in: nothing is read"))
    idle.step(T0 + 300)
    assert idle.store.events(kinds=["timer.fired"]) == []


def test_stage_2_is_off_until_a_program_is_opted_in_and_off_stops_its_wakes_naming_who_waits():
    sb, store, meta, seats = board()
    assert not sb.switch(P)["opted_in"] and not sb.live(P)                # the default: no program is opted in
    assert sb.watch("ses_x", owner=f"conductor:{P}", program=P, now=T0)["mode"] == "mirror"
    with pytest.raises(SwitchboardError, match="not opted into stage 2"):
        sb.then_start(P, A, by=COND)
    sb.on(by="Dan", why="the first program", program=P)
    assert sb.live(P) and sb.watch("ses_y", owner=f"conductor:{P}", program=P, now=T0)["mode"] == "deliver"
    got = sb.off(by="Dan", why="stop it", program=P)
    assert got["off"] and [w["target"] for w in got["waiting"]] == ["ses_y"]
    assert owned_watches(COND, store=store, meta=meta) == 0               # off: no watch counts as working
    ended(store, "ses_y", at=T0 + 1)
    sb.step(T0 + 2)
    adapter = seats.door._adapters["claude"]
    assert adapter.sent == [] and "ses_y ended its turn" not in str(seats.delivered)
    assert "ses_y" in digest.queued(store, P)[0]["text"]                  # the landing waits for its next message
    assert ("action.done", "wake", "would", True) in kinds(store)


def test_then_start_is_checked_before_the_author_starts_and_armed_after(monkeypatch, capsys):
    import engine.switchboard as switchboard
    import oc_seat
    notes = {A: AUTHOR_NOTE, S: ""}
    sb, store, meta, seats = board(note=lambda h: notes.get(h, ""))
    monkeypatch.setattr(switchboard.Switchboard, "open", classmethod(lambda cls, **kw: sb))
    a = NS(then_start=True, socket=A)
    with pytest.raises(SystemExit, match="not opted into stage 2.*Nothing started"):
        oc_seat.then_start(a, P)
    sb.on(by="test", why="a fixture program", program=P)
    assert oc_seat.then_start(a, P) is None and commitments.live(store) == []   # checked: nothing armed yet
    assert oc_seat.then_start(a, P, AUTHOR) == 0
    assert "C-0001 armed: the Switchboard starts [ap:WORK01] on quick-opus55-max" in capsys.readouterr().out
    assert commitments.armed_on(store, S)["after"] == AUTHOR
    with pytest.raises(SystemExit, match="already armed by C-0001"):    # P9 before the start, too
        oc_seat.then_start(a, P)
    notes[A] = "A prompt with no dispatch."
    with pytest.raises(SystemExit, match="holds no prompt_for"):
        oc_seat.then_start(NS(then_start=True, socket=A), P)
    assert oc_seat.then_start(NS(then_start=False), P) is None
    for cmd in (["quick", "--agent", "quick-x"], ["dispatch", "--agent", "x", "--program", P], ["fork", "--base", "b"]):
        assert oc_seat.parser().parse_args([*cmd, "--socket", A, "--then-start"]).then_start, cmd


@pytest.mark.parametrize("argv, refusal", [
    (["quick", "--fork-self", "--title", "a fork", "--row", "IMPL.primary"], "--fork-self takes only"),  # a Manager's
    (["fork", "--self", "--return", "[ap:RET001]"], "fork --self takes only"),                           # a Conductor's
    (["fork", "--return-action", "act-0001"], "fork --return-action takes only"),                        # the engine's
])
def test_then_start_is_refused_on_the_socketless_forks_before_anything_starts(monkeypatch, argv, refusal):
    """A fork with no socket has no author socket's prompt_for to arm: its own flag check refuses --then-start in one
    line, never dropping it silently (S1 Leg 1's found-not-fixed 2), and nothing starts."""
    import oc_seat
    for name in ("start_manager_fork", "start_conductor_fork", "start_return_conductor_fork"):
        monkeypatch.setattr(oc_seat, name, lambda *a, _n=name, **k: pytest.fail(f"a refused call reached {_n}"))
    a = oc_seat.parser().parse_args([*argv, "--then-start"])
    with pytest.raises(SystemExit, match=rf"{refusal}.*\(--then-start given\)\. Nothing started"):
        a.fn(a)


def test_a_conductor_owning_watches_reads_running_on_both_runtimes_and_the_managers_doorbell_waits(monkeypatch):
    import oc_claude
    import oc_seat
    live = Store.open()                                       # conftest's private live store: read as production reads it
    owner_sb = Switchboard(live, Seats(), Meta(), world={"note": lambda h: ""})
    owner_sb.on(by="test", why="a fixture program", program=P)
    claude, opencode = "cc-b0000000-0000-4000-8000-00000000000b", "ses_ocowner00000000000000000"
    import session_card
    # The card is the one phase authority (P7): a bare host record no longer infers a phase, so the fixture supplies
    # the card itself -- alive, idle, its work covered -- which reads done until a watch holds it.
    record = session_card.card(id=claude, runtime="claude", process={"state": "alive"}, turn={"state": "idle"},
                               work={"coverage": "complete", "wake": "none"})
    assert record["format"] == "card/1" and session_card.phase(record) == "done"
    monkeypatch.setattr(oc_seat, "oc_get", lambda path, **kw: {})
    monkeypatch.setattr(oc_seat, "oc_inbox", lambda sid: [])
    monkeypatch.setattr(oc_seat, "oc_messages", lambda sid: [{"type": "idle"}])
    monkeypatch.setattr(oc_seat, "own_shells", lambda sid, session=None: [])
    import seat_turn
    monkeypatch.setattr(seat_turn, "_fresh_opencode", lambda sid: session_card.card(
        id=sid, runtime="opencode", process={"state": "alive"}, turn={"state": "idle"},
        work={"coverage": "complete", "wake": "none"}))          # the OpenCode server's observation, doubled
    from engine.switchboard import owned_watch_counts
    # Meta writes this count into the index row's facts (O2's `_claim`); the test has no Meta pass, so the reader
    # under test gets the Switchboard's own number live -- the same source, read when the index row would be built.
    monkeypatch.setattr(seat_turn, "_watched", lambda sid: owned_watch_counts(
        store=live, meta=owner_sb.meta, session=sid).get(sid, 0))
    assert oc_claude._read_turn(claude, record=record).phase == "done"         # nothing owned: a clean stop
    assert seat_turn.turn_end(opencode).phase == "done"
    rows = [owner_sb.watch("ses_helper", owner=f"session:{s}", program=P, now=T0) for s in (claude, opencode)]
    turn = oc_claude._read_turn(claude, record=record)
    assert turn.phase == "waiting" and "1 open Switchboard watch(es)" in " ".join(turn.reasons)
    opencode_turn = seat_turn.turn_end(opencode)
    assert opencode_turn.phase == "waiting" and "1 open Switchboard watch(es)" in " ".join(opencode_turn.reasons)
    for row in rows:
        W.close_row(live, row["id"])
    assert oc_claude._read_turn(claude, record=record).phase == "done" and seat_turn.turn_end(opencode).phase == "done"
    # … and a Conductor's turn that ends waiting on its watches is logged by the Manager on duty's watch, never rung
    sb, store, meta, seats = board()
    W.register(store, key="PROG01", target=COND, program=P, conductor=True, now=T0 - 100)
    ended(store, COND, phase="waiting", at=T0)
    sb.step(T0 + 60)                                          # board's ring fails the test if it rings
    assert "seat.waiting" in [e["kind"] for e in store.events()]


# ================================================================== the WorkOrder [ap:RZ9HAO]: W1, W3, W4

OLD_PRIMARY = "cc-11110000-0000-4000-8000-000000000351"
NEW_PRIMARY = "cc-22220000-0000-4000-8000-000000000352"


def real_manager(monkeypatch, **world):
    """W1's proof: the real Seats, Store (conftest's private file), delivery table and Door, the inbox's own
    ingress on that store (oc_inbox_agent), only the native backend and Meta's answers doubled → (sb, seats, meta,
    backend)."""
    import oc_inbox_agent
    from engine.seats import Seats, load
    from test_engine_seats import FakeBackend
    monkeypatch.setenv("OC_STATUS_PAGE", "off")
    store, backend, meta = Store.open(), FakeBackend(), Meta()
    seats = Seats(store, load(), door=Door(store, {"claude": backend, "opencode": backend}))
    monkeypatch.setattr(oc_inbox_agent, "seats", lambda: seats)
    seats.hand_over("primary", to=OLD_PRIMARY, title="Manager-Session-351", tell=False)
    sb = Switchboard(store, seats, meta, world={"note": lambda h: "", "restarts": lambda: [], "settle": lambda now: {},
                                                "ring": lambda w, ring, now: pytest.fail(f"no ring here: {ring}"),
                                                **world})
    sb.step(T0 - 10)
    return sb, seats, meta, backend


def the_batch_goes_out(seats, at):
    """The keeper's batch duty, composing then sending, the primary adopted as it holds the role then."""
    from engine.seats import batch
    for t in (at, at + 1):
        batch.advance(seats, "inbox", now=t, primary=lambda s: None, log=lambda *a, **k: None, publisher=lambda: None)


@pytest.mark.parametrize("waited", [True, False], ids=["Dan waits on it: at once", "an ordinary program: the batch"])
def test_conductor_gone_reaches_the_primary_through_the_delivery_table_with_the_real_seats_and_door(monkeypatch,
                                                                                                    waited):
    import json
    from engine.seats import policy, queue
    sb, seats, meta, backend = real_manager(monkeypatch)
    store = seats.store
    meta.conductor = None                                             # nobody is home
    meta.sockets[S] = {"status": "done", "heading": "## Result"}
    if waited:
        policy.wait_on(store, P, by="Manager-Session-351")
    sb.watch("ses_worker", owner=f"conductor:{P}", program=P, by=COND, now=T0 - 100)   # open work: the dead
    W.register(store, key="PROG01", target=COND, program=P, conductor=True, now=T0 - 100)   # Conductor's wait
    ended(store, "ses_worker", subject="WORK01")
    sb.step(T0)
    item, = queue.read(store, "inbox")["items"].values()
    assert (item["kinds"], item["sender"], item["program"]) == (["seat.gone"], "Switchboard", P)
    assert (item["state"], item["delivery_class"]) == (("urgent", "at once") if waited else ("held", "batch"))
    assert f"{S} landed (done: ## Result) in {P} and no Conductor is live" in item["text"]
    action = store.read("SELECT state, receipt FROM sb_actions WHERE target='manager'")[0]
    assert action["state"] == "done" and json.loads(action["receipt"])["item"] == item["n"]
    assert backend.sent == []                                          # queued; the primary is resolved at delivery
    seats.hand_over("primary", to=NEW_PRIMARY, title="Manager-Session-352", tell=False)
    the_batch_goes_out(seats, T0 + 5 if waited else T0 + 15 * 60 + 1)
    sent, = backend.sent
    assert (sent["session"], sent["when"]) == (NEW_PRIMARY, "now" if waited else "idle")
    assert "no Conductor is live" in sent["message"]
    ended(store, "ses_helper", at=T0 + 20 * 60)                        # still nobody home: told once per tenure
    sb.step(T0 + 20 * 60)
    assert len(queue.read(store, "inbox")["items"]) == 1


def test_the_watchdogs_second_firing_reaches_the_primary_through_the_delivery_table_with_the_real_seats_and_door(
        monkeypatch):
    from engine.seats import queue
    sb, seats, meta, backend = real_manager(monkeypatch, context=lambda s: (0.72, 0.70))
    sb.on(by="test", why="a fixture program", program=P)
    sb.step(T0 + 300)                                                  # the first firing wakes its Conductor
    sb.step(T0 + 600)                                                  # the second goes to the Manager on duty
    item, = queue.read(seats.store, "inbox")["items"].values()
    assert (item["kinds"], item["state"], item["delivery_class"]) == (["seat.stalled"], "held", "batch")
    assert "has begun no hand-off" in item["text"] and item["reply"] == f"program:{P}"
    assert [m["session"] for m in backend.sent] == [COND]
    seats.hand_over("primary", to=NEW_PRIMARY, title="Manager-Session-352", tell=False)
    the_batch_goes_out(seats, T0 + 600 + 15 * 60)
    assert [m["session"] for m in backend.sent] == [COND, NEW_PRIMARY]


@pytest.mark.parametrize("path", ["the keeper settles its intent", "interrupted after the low-level outcome"])
def test_a_start_whose_reply_was_lost_completes_its_hand_off_once(path):
    on, runs = [], []

    def started_but_reply_lost(argv, env):
        runs.append(argv)
        on.append("ses_started")
        raise TimeoutError("The start reply was lost.")
    sb, store, meta, seats, adapter, notes, _ = opted(runner=started_but_reply_lost, sessions_on=lambda s: list(on))
    c = sb.commit(P, after=AUTHOR, start=S, agent="quick-opus55-max", by=COND, now=T0)
    notes[S], notes[A] = "session_role: IMPLEMENTER\nBuild it.", AUTHOR_NOTE + CLEAR
    ended(store, AUTHOR, subject="AUTH01", at=T0 + 60)
    sb.step(T0 + 61)                                                   # the real pass: checks, then the start
    row = dict(store.read("SELECT * FROM sb_actions WHERE kind='start_seat'")[0])
    assert row["state"] == "intended" and commitments.get(store, c["id"])["state"] == "armed"
    if path == "the keeper settles its intent":
        sb.settle(row["key"])
    else:                                                              # the low-level outcome, then the process stops
        actions.settle_start(store, row["key"], sessions_on=lambda s: list(on))
        assert commitments.get(store, c["id"])["state"] == "armed"
        sb.step(T0 + 120)
    for replay in range(2):                                            # settlement and passes again: nothing doubles
        sb.settle(row["key"])
        sb.step(T0 + 130 + replay)
    ended(store, AUTHOR, subject="AUTH01", at=T0 + 150)                # the author's later turn starts nothing
    sb.step(T0 + 151)
    assert len(runs) == 1 and adapter.sent == []                       # one session; the Conductor is not woken
    assert commitments.get(store, c["id"])["state"] == "fired"
    assert [w["target"] for w in W.live(store) if w["rule"] in (None, "doorbell")] == [S]   # the worker's watch,
    assert [w for w in W.live(store) if w["target"] == AUTHOR] == []   # the author's own watch released
    line, = digest.queued(store, P)
    assert f"I started {S} on quick-opus55-max" in line["text"] and "its start's reply was lost; ses_started" in \
        line["text"]
    assert store.read("SELECT state FROM sb_actions WHERE kind='start_seat'")[0]["state"] == "done"


def test_a_start_proved_not_to_have_happened_fails_its_commitment_and_tells_its_conductor_and_unread_decides_nothing():
    def reply_lost(argv, env):
        raise TimeoutError("The start reply was lost.")
    sb, store, meta, seats, adapter, notes, runs = opted(runner=reply_lost, sessions_on=lambda s: [])
    c = sb.commit(P, after=AUTHOR, start=S, agent="quick-opus55-max", by=COND, now=T0)
    notes[S], notes[A] = "session_role: IMPLEMENTER\nBuild it.", AUTHOR_NOTE + CLEAR
    ended(store, AUTHOR, subject="AUTH01", at=T0 + 60)
    sb.step(T0 + 61)
    key = store.read("SELECT key FROM sb_actions WHERE kind='start_seat'")[0]["key"]

    def unread(socket):
        raise LookupError("its sessions could not be listed whole")
    sb.world["sessions_on"] = unread                                   # an unreadable source proves nothing
    with pytest.raises(LookupError):
        sb.settle(key)
    assert commitments.get(store, c["id"])["state"] == "armed" and adapter.sent == []
    sb.world["sessions_on"] = lambda s: []                             # read whole: nothing ever started
    sb.settle(key)
    sb.step(T0 + 120)
    assert commitments.get(store, c["id"])["state"] == "failed"
    assert [s for s, _ in adapter.sent] == [COND] and f"I did not start {S}, because its start:" in adapter.sent[0][1]


def admitted(adapter):
    return [n for n in adapter.seen.values() if n.state == "delivered"]


def test_a_landing_whose_owner_cannot_be_resolved_is_held_without_a_death_and_reaches_its_successor_once():
    sb, store, meta, seats, adapter, notes, runs = opted()
    sb.watch("ses_worker", owner=f"conductor:{P}", program=P, by=COND, now=T0)
    meta.conductor, meta.silent = None, True                           # the Conductor's own backend is silent
    ended(store, "ses_worker", subject=None, at=T0 + 60)              # the worker's backend reports its end
    for at in (T0 + 61, T0 + 62):                                      # the cursor moves on; the board's alert fails
        sb.step(at)                                                    # the test if anything decides a death
    held, = [w for w in W.live(store) if w["target"] == "ses_worker"]
    assert "ses_worker" in held["landing"]["text"] and adapter.sent == []
    assert store.read("SELECT * FROM sb_actions WHERE kind='wake'") == []   # no failed wake recorded
    meta.conductor, meta.silent = SUCC, False                          # a successor is bound
    sb.step(T0 + 120)
    assert [s for s, _ in adapter.sent] == [SUCC] and "ses_worker" in adapter.sent[0][1]
    assert [w for w in W.live(store) if w["target"] == "ses_worker"] == []
    closed = W.view(store.read("SELECT * FROM sb_watches WHERE target='ses_worker'")[0])
    assert (closed["delivered"]["action"], closed["delivered"]["state"], closed["delivered"]["session"]) == (
        "done", "delivered", SUCC)                                     # its receipt evidence, kept on the row
    sb.step(T0 + 130)
    assert len(adapter.sent) == 1


def test_a_landing_refused_before_admission_stays_held_and_is_rung_again_under_the_same_key():
    sb, store, meta, seats, adapter, notes, runs = opted()
    sb.watch("ses_worker", owner=f"conductor:{P}", program=P, by=COND, now=T0)
    adapter.state = "refused"                                          # its turn is open: nothing admitted
    ended(store, "ses_worker", subject=None, at=T0 + 60)
    sb.step(T0 + 61)
    assert admitted(adapter) == [] and [w["target"] for w in W.live(store) if w.get("landing")] == ["ses_worker"]
    adapter.state = "delivered"
    sb.step(T0 + 70)                                                   # within RETRY_AFTER: not yet tried again
    assert admitted(adapter) == []
    sb.step(T0 + 100)
    sb.step(T0 + 110)
    assert len(admitted(adapter)) == 1 and not [w for w in W.live(store) if w.get("landing")]
    wakes = store.read("SELECT state FROM sb_actions WHERE kind='wake'")
    assert [r["state"] for r in wakes] == ["done"]                     # one cause, one key, one admitted message


def test_a_groups_last_member_holds_the_landing_while_its_owner_is_unknown_and_wakes_it_once_after():
    sb, store, meta, seats, adapter, notes, runs = opted()
    for target in ("ses_a", "ses_b"):
        sb.watch(target, owner=f"conductor:{P}", program=P, group="g1", by=COND, now=T0)
    ended(store, "ses_a", at=T0 + 10)
    sb.step(T0 + 11)
    meta.conductor, meta.silent = None, True
    ended(store, "ses_b", at=T0 + 20)                                  # the last member, its owner unknown
    sb.step(T0 + 21)
    assert adapter.sent == [] and [w["target"] for w in W.live(store) if w.get("landing")] == ["ses_b"]
    meta.conductor, meta.silent = COND, False
    sb.step(T0 + 30)
    sb.step(T0 + 31)
    assert [s for s, _ in adapter.sent] == [COND] and W.live(store) == []
