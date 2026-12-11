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


# ------------------------------------------------------------------ the prepared wake (contract YTGG90 §6.7, QHU7PY)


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


def admitted(adapter):
    return [n for n in adapter.seen.values() if n.state == "delivered"]


# ================================================================== W2-B Chain 1 Track C (WO-7, WO-8): the mailbox's
# pre-cutover gate and the nudge-only Conductor turn


def _live_mail(store):
    """A real mailbox at the mailbox authority's live cutover: P1's one gate, flipped the way the acceptance does."""
    from engine.msg import Mail
    Mail.ensure(store)
    with store.write("msg") as tx:
        tx.execute("UPDATE msg_counters SET value=1, text_value='live' WHERE key='cutover_state'")
    return Mail(store)


def _episode_source():
    """One running program as Room's listing and detail give it, with no admitted input named (WO-8's fallback)."""
    return {"program": P, "status": "running", "quiet_since": 1.0,
            "holder": {"session": A, "state": "open", "status": "live"},
            "records": {"card": {"state": "running"}}, "work_facts": {},
            "turn_live": False, "active_sessions": [], "open_legs": []}


def test_episodes_and_scheduled_waits_write_nothing_before_cutover(monkeypatch):
    """WO-7: with the cutover still (0, 'pre_cutover') the episodes and the wait reconciliation touch no mailbox row,
    mutate no episode and report no error."""
    store = Store.memory()
    W.ensure(store)
    from engine.msg import Mail
    Mail.ensure(store)                       # the mailbox tables exist, still at (0, 'pre_cutover')
    mail = Mail(store)
    assert mail.cutover_status() == (0, "pre_cutover")
    watch = W.Watches(store)
    watch.mail = mail
    monkeypatch.setattr(watch, "_episode_source", lambda: [_episode_source()])
    report = {"did": [], "errors": []}
    watch._episodes(601, report)             # the grace opens the row; the mailbox is not live
    opened = dict(store.read("SELECT * FROM sb_unsettled_episodes WHERE program=?", (P,))[0])
    assert opened["conductor_notice_id"] is None and opened["manager_escalated_at"] is None
    with store.write("sb") as tx:            # an episode already asked for its notice, before the cutover
        tx.execute("UPDATE sb_unsettled_episodes SET conductor_notice_id='M-1', conductor_notified_at=1100 "
                   "WHERE program=?", (P,))
    before = dict(store.read("SELECT * FROM sb_unsettled_episodes WHERE program=?", (P,))[0])
    watch._episodes(4000, report)            # past +3600 s: no escalation, no message, no episode mutation
    assert dict(store.read("SELECT * FROM sb_unsettled_episodes WHERE program=?", (P,))[0]) == before
    assert report["errors"] == [] and store.read("SELECT * FROM msg_messages") == []
    touched = []
    monkeypatch.setattr(watch, "_wait_candidates", lambda: touched.append("candidates") or [P])
    watch._reconcile_waits(4000, report)     # the gate returns before the flock, the card or any message
    assert touched == [] and report["errors"] == [] and store.read("SELECT * FROM msg_messages") == []


def test_nudge_only_live_turn_keeps_the_episode_and_still_escalates_at_3600(monkeypatch):
    """WO-8: the admitted input is resolved ONLY from the mailbox; the Conductor's own nudge turn is no settlement;
    the +3600 s Manager escalation still goes out, and a newer non-nudge delivered line closes the episode."""
    store = Store.memory()
    W.ensure(store)
    mail = _live_mail(store)
    watch = W.Watches(store)
    watch.mail = mail
    source = _episode_source()               # no last_admitted_input_id: the SQLite fallback must resolve it
    monkeypatch.setattr(watch, "_episode_source", lambda: [source])
    report = {"did": [], "errors": []}
    watch._episodes(601, report)
    opened = dict(store.read("SELECT * FROM sb_unsettled_episodes WHERE program=?", (P,))[0])
    nudge = mail.send(key="probe:nudge", kind="notice", when="now", sender="engine", recipient=f"program:{P}",
                      program=P, body="The Conductor's own nudge.", authority="system", sender_actor="engine",
                      sender_class="system", author_kind="system_notice", wake_landed=False)
    mail.settle(nudge["id"], attempt_id=None, state="delivered", delivered_to=COND, native_message_id="msg_nudge")
    with store.write("sb") as tx:
        tx.execute("UPDATE sb_unsettled_episodes SET conductor_notice_id=?, conductor_notified_at=? WHERE program=?",
                   (f"M-{nudge['id']}", 1800.0, P))
    source.update(turn_live=True, active_sessions=[A])   # the holder's own live turn, ended on its notice
    watch._episodes(1901, report)
    kept = dict(store.read("SELECT * FROM sb_unsettled_episodes WHERE program=?", (P,))[0])
    assert (kept["episode_quiet_since"], kept["opened_at"], kept["conductor_notice_id"]) == (
        1.0, opened["opened_at"], f"M-{nudge['id']}")
    assert report["errors"] == []
    watch._episodes(4000, report)            # +3600 s: one Manager escalation, once
    escalation = [dict(r) for r in store.read(
        "SELECT * FROM msg_messages WHERE key LIKE 'unsettled-idle-escalate:%'")]
    assert len(escalation) == 1 and escalation[0]["recipient"] == "manager"
    newer = mail.send(key="probe:activity", kind="note", when="with_next", sender="engine", recipient=f"program:{P}",
                      program=P, body="New admitted work.", authority="system", sender_actor="engine",
                      sender_class="system", author_kind="system_notice", wake_landed=False)
    mail.settle(newer["id"], attempt_id=None, state="delivered", delivered_to=COND, native_message_id="msg_new")
    watch._episodes(4001, report)            # a newer non-nudge delivered line is genuine activity: it closes
    assert store.read("SELECT * FROM sb_unsettled_episodes") == []
