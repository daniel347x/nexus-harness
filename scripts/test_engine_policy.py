"""The delivery table (spec [ap:D0GOY0] §17, §25, S-D; Dan's ruling on call 2, [ap:5SZ1TM]): what reaches Dan at once,
in the batch or only in the log is one table, config/delivery.toml, read by one classifier, engine.seats.policy.

Every row of the ruled table, each class reached from its real structured kind: the Switchboard's events on real
facts (a finish, a HALT, a PARTIAL, a question, a death, a stall, a rest, a background wait), the notice senders'
fixed labels and the allocator's headline kinds on the notices it really sent (2026-11-29/30, from the inbox's log),
a message opening for Dan or an RTM halt, and the inbox's own dispositions. Symptom 3's regression: [ap:EU5RD2]'s and
[ap:0LT1NZ]'s finishes (held 51 and 29 minutes in the diagnosis [ap:X6YKXD]) reach the primary at once when waited
on and within 15 minutes otherwise, whatever Claude reads (no posture is read). The Manager's mark, set, shown and
cleared by the finish's delivery. An unknown kind is batch, never log only. A stall on a program whose facts already
hold its finish, after a steer it only acknowledged, is log only; one on a program that has not finished is batch.
I0OST4's regression: a finish written only to the 📇 card, on a turn after a question, reaches the primary at once
when Dan waits on it, and rings as itself after any input.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest

import oc_inbox_agent as ia
from engine.seats import batch, policy, queue
from engine.switchboard import watches as W
from test_engine_seats import wired
from test_engine_watches import CLAUDE, OPENCODE, World, facts, kinds as journal, run as look

INBOX = "cc-1b0c0000-0000-4000-8000-000000000036"     # a cc- id: no test reads a live OpenCode session
PRIMARY = "cc-11111111-2222-3333-4444-555555555555"
COND = "cc-c0dc0000-0000-4000-8000-000000000001"


def at(clock: str) -> float:
    """2026-11-30 HH:MM UTC, the morning of symptom 3."""
    hours, minutes = map(int, clock.split(":"))
    return datetime(2026, 11, 30, hours, minutes, tzinfo=timezone.utc).timestamp()


@pytest.fixture
def engine(monkeypatch):
    """Seats on a memory store with a fake Door: the inbox seated long before (covering), the primary adopted. The
    inbox's module reads this store (its `seats()`), so a ring, a hold and the batch duty all meet one store."""
    from engine.seats import Seats
    s, backend = wired()
    monkeypatch.setattr(ia, "seats", lambda: s)
    monkeypatch.setattr(Seats, "open", classmethod(lambda cls, roles=None: s))   # the CLI verbs: the same seats
    s.hand_over("inbox", to=INBOX, page="[ap:R4DHI2]", now=at("06:00"))
    s.hand_over("primary", to=PRIMARY, title="Manager-Session-341", ending="adopted", now=at("06:00"))
    return s, backend


def no_posture(monkeypatch):
    """Any posture read fails the test: the window is the table's, whatever Claude reads (S-D deleted claude_band)."""
    import subprocess
    import oc_posture
    real = subprocess.run
    monkeypatch.setattr(subprocess, "run", lambda argv, *a, **k: pytest.fail("a posture read") if "posture" in
                        map(str, argv) else real(argv, *a, **k))
    monkeypatch.setattr(oc_posture, "main", lambda *a, **k: pytest.fail("a posture read"))
    assert not hasattr(ia, "claude_band") and not hasattr(ia, "window_every") and not hasattr(ia, "HOT_EVERY")


def critical(monkeypatch, *programs):
    """The status page's `class: critical` entries, as policy reads them (never the live page under test)."""
    cores = frozenset(policy._core(p) for p in programs)
    monkeypatch.setattr(policy, "critical_programs", lambda **_: cores)


class Real:
    """A test_engine_watches World seen through the inbox's real `ring` (and its Conductor, `target`): what the
    keeper's Switchboard step meets in production, each ring's report kept in `rings`."""

    def __init__(self, world, target=COND):
        self.inner, self.target, self.rings = world, target, []

    def world(self):
        def ring(w, ring_, now):
            self.rings.append(ia.ring(w, ring_, now=now, words=lambda t: (0, f"✅ {t} idle · conductor\n{'-' * 96}\n"
                                                                              "Done.\n")))
            return self.rings[-1]
        return {**self.inner.world(), "conductor_of": lambda program: self.target, "ring": ring}


def keeper_rings(s, program, world, now, *, target=COND):
    """The keeper's Switchboard step on one Conductor's watch, registered an hour before → the rings' reports."""
    W.register(s.store, key=policy._core(program), target=target, program=program, conductor=True,
               by="oc.sh quick", now=now - 3600)
    world.program, world.target = program, target        # Meta's feeds play this program's records and Conductor
    real = Real(world, target)
    look(W.Watches(s.store), real, now)
    return real.rings


def advance(s, now, *, desk=None):
    """One pass of the keeper's batch duty (the primary adopted; nothing read back), plus the reconciling pass when
    ``desk`` runs a detached offer child to completion. No ``desk``: the default offer, which the suite's
    OC_ENGINE_SENDS=off keeps from ever starting a real Desk."""
    from test_engine_batch import spawn_for_desk
    spawn, ran = (spawn_for_desk(s, desk, at=now) if desk is not None else (None, []))
    kwargs = dict(primary=lambda seats: seats.holder("primary"),
                  reader=lambda conversation, message_id: ("not yet", ""), relay=lambda **line: (1, "-"),
                  log=lambda *a, **k: None, publisher=lambda: None,
                  spawn=spawn, alive=lambda *a: False, stop_unit=lambda *a: None)
    first = batch.advance(s, "inbox", now=now, **kwargs)
    if not ran:
        return first
    second = batch.advance(s, "inbox", now=now, **kwargs)
    if first and second:
        return f"{first}; {second}"
    return second if second is not None else first


def sent_to_primary(backend):
    return [m for m in backend.sent if m["session"] == PRIMARY]


# ---------------------------------------------------------------------------------------------- the table itself

def test_the_shipped_table_holds_dans_ruling_and_says_it_in_words():
    table = policy.load()
    assert table.window == 15 * 60 and table.path == policy.TABLE_PATH
    words = policy.render(table)
    assert words.splitlines()[0] == "**At once**, straight to the primary:"
    for line in ("- a finish, HALT, death or turn that ended on an error of a program Dan is waiting on "
                 "(`oc.sh standing wait-on`), or of a critical one; its question goes at once to the Desk first, and "
                 "to the primary if the Desk does not take it",
                 "- a message the inbox holds from a program Dan is waiting on, or a critical one (its question, or a "
                 "HALT it states only in words): at once to the Desk first, and to the primary if the Desk does not "
                 "take it",
                 "- a message addressed to Dan (opening MESSAGE FOR DAN or For Dan), and an RTM question · halt",
                 "- the allocator's money warnings (paid overage possible, a banked click needed, spend near a limit "
                 "Dan set) and its runaway spike",
                 "- the tripwire",
                 "**In the batch**, within 15 minutes (the window, always):",
                 "- every other finish, HALT, question, death, turn that ended on an error, or stall",
                 "- the allocator's other notices, and every other script's notice",
                 "- the hourly check-in's findings",
                 "**Log only**, never sent (`oc.sh inbox_agent log` shows it):"):
        assert line in words.splitlines()
    assert words.splitlines()[-1] == "Anything no row names goes in the batch: when in doubt it reaches the Manager."


@pytest.mark.parametrize("change, error", [
    ({"window": "an hour"}, "a duration"),
    ({"row": [{"kinds": ["socket.landed"], "class": "soon", "why": "x"}]}, "class 'soon'"),
    ({"row": [{"kinds": ["socket.finished"], "class": "batch", "why": "x"}]}, "unknown 'socket.finished'"),
    ({"row": [{"kinds": ["notice"], "senders": ["Somebody"], "class": "batch", "why": "x"}]}, "unknown 'Somebody'"),
    ({"row": [{"kinds": ["hold"], "programs": ["urgent"], "class": "batch", "why": "x"}]}, "unknown 'urgent'"),
    ({"row": [{"kinds": ["hold"], "class": "batch", "why": "x", "when": "hot"}]}, "unknown key(s) when"),
    ({"row": [{"kinds": ["hold"], "class": "batch"}]}, "missing why"),
])
def test_a_table_that_says_anything_unknown_refuses_to_load_loudly(tmp_path, change, error):
    import tomllib
    data = {**tomllib.loads(policy.TABLE_PATH.read_text(encoding="utf-8")), **change}
    with pytest.raises(policy.TableError, match=error.replace("(", r"\(").replace(")", r"\)")):
        policy.parse(data)


def test_an_unreadable_table_still_lets_everything_reach_the_manager(tmp_path, monkeypatch):
    broken = tmp_path / "delivery.toml"
    broken.write_text("window = [", encoding="utf-8")
    monkeypatch.setenv(policy.TABLE_ENV, str(broken))
    verdict = policy.classify("socket.landed")
    assert verdict.cls == "batch" and verdict.row is None and "could not be read" in verdict.why
    assert policy.window() == 15 * 60          # Dan's window: a broken install never stops the batch


# ---------------------------------------------------------------------------------------------- every row, by kind

@pytest.mark.parametrize("kinds_, sender, program_class, expected", [
    # at once: a finish, HALT, question, death or error stop of a program Dan waits on, or a critical one
    ("socket.landed", None, "waited on", "at once"), ("socket.landed", None, "critical", "at once"),
    ("seat.halted", None, "waited on", "at once"), ("seat.halted", None, "critical", "at once"),
    ("seat.gone", None, "waited on", "at once"), ("seat.gone", None, "critical", "at once"),
    ("seat.failed", None, "waited on", "at once"), ("seat.failed", None, "critical", "at once"),
    # at once: a message addressed to Dan, an RTM halt; the allocator's money warnings and runaway; the tripwire
    ("for-dan", "Conductor -002 of [ap:58NKE4]", None, "at once"), ("rtm-halt", "Conductor -001 of [ap:P]", None,
                                                                    "at once"),
    ("money", "Seat allocator", None, "at once"), ("runaway", "Seat allocator", None, "at once"),
    ("notice", "Sentinel tripwire", None, "at once"), ("notice", "Engine check", None, "at once"),
    # at once: the inbox's own: a held message of a program Dan waits on or a critical one; hold --urgent
    ("hold", None, "waited on", "at once"), ("hold", None, "critical", "at once"), ("urgent", None, None, "at once"),
    # batch: every other finish, HALT, question, death, error stop or stall (a stall even of a program Dan waits on)
    ("socket.landed", None, None, "batch"), ("seat.halted", None, None, "batch"), ("seat.gone", None, None, "batch"),
    ("seat.failed", None, None, "batch"),
    ("seat.stalled", None, None, "batch"), ("seat.stalled", None, "waited on", "batch"), ("hold", None, None, "batch"),
    # batch: the allocator's other notices and every other script's notice; the check-in's findings
    ("wall", "Seat allocator", None, "batch"), ("spike", "Seat allocator", None, "batch"),
    ("login", "Seat allocator", None, "batch"), ("drift", "Seat allocator", None, "batch"),
    ("stuck", "Seat allocator", None, "batch"), ("start?", "Seat allocator", None, "batch"),
    ("notice", "Seat allocator", None, "batch"), ("notice", "Daily archive", None, "batch"),
    ("notice", "Command memory cap", None, "batch"), ("notice", "Subscription meter check", None, "batch"),
    ("notice", "Claude login monitor", None, "batch"), ("finding", None, None, "batch"),
    # log only: acknowledgements and progress notes (done), a Conductor resting after it answered, a background wait
    ("done", None, None, "log only"), ("seat.rested", None, "waited on", "log only"),
    ("seat.waiting", None, "critical", "log only"),
    # several kinds: the most urgent; an allocator kind from another sender is no money warning
    (("drift", "money"), "Seat allocator", None, "at once"), ("money", "Daily archive", None, "batch"),
])
def test_every_row_of_the_ruled_table(kinds_, sender, program_class, expected):
    verdict = policy.load().classify(kinds_, sender=sender, program_class=program_class)
    assert verdict.cls == expected and (verdict.row is not None or expected == "batch")


@pytest.mark.parametrize("kind", ["seat.unheard-of", "surprise", "", None])
def test_an_unknown_kind_is_batch_never_log_only(kind):
    verdict = policy.classify(kind) if kind is not None else policy.classify(())
    assert verdict.cls == "batch" and verdict.row is None and "still reaches the Manager" in verdict.why
    assert policy.kind_of("Seat allocator", "🎛️ Allocator-060 → Manager · surprise · something new") == ("surprise",)
    assert policy.classify(("surprise",), sender="Seat allocator").cls == "batch"


# The allocator's notices as it sent them (2026-11-29/30, `inbox_agent log`); 325 and 338 were held 46 and 44 minutes.
# Its headline's kind is the one field the table reads: the money warnings now carry `money`, a runaway `runaway`
# (the allocator's job page, S-D's passage), every other kind stays in the batch.
ALLOCATOR = {
    "325": "🎛️ Allocator-050 → Manager · money · urgent: existing third sessions at 97%, paid overage possible before "
           "reset",
    "338": "🎛️ Allocator-051 → Manager · money · urgent: Claude work 92%; new work moved to third; banked click needed",
    "257": "🎛️ Allocator-040 → Manager · money | spike · OpenRouter's $60 day is spent: $58.55 at 12:13 UTC",
    "285": "🎛️ Allocator-044 → Manager · runaway · posture lists a measured Claude runaway drawn by Verdict ground "
           "truth [ap:BJNC65]; I read it as its planned runs and did not pause it",
    "302": "🎛️ Allocator-046 → Manager · wall · Kimi's five-hour window is at the wall; Six runs is closed to new Kimi "
           "seats",
    "109": "🎛️ Allocator-031 → Manager · spike · Model A/B round 2's spike fits; one risk: its Conductor runs on Claude "
           "personal at 96%",
    "178": "🎛️ Allocator-036 → Manager · spike | wall | drift · A/B spike released; Claude hot over six hours",
    "40": "🎛️ Allocator-026 → Manager · start? · Every family is cold: about 100 Claude and 100 ChatGPT points lapse",
    "loop": "Seat allocator · normal · recommendations changed\nNew:\n- claude: move new work to third",
}


@pytest.mark.parametrize("item, kinds_, expected", [
    ("325", ("money",), "at once"), ("338", ("money",), "at once"), ("257", ("money", "spike"), "at once"),
    ("285", ("runaway",), "at once"), ("302", ("wall",), "batch"), ("109", ("spike",), "batch"),
    ("178", ("spike", "wall", "drift"), "batch"), ("40", ("start?",), "batch"), ("loop", ("notice",), "batch"),
])
def test_the_allocators_money_warnings_and_runaway_are_told_apart_by_its_headline_kind(item, kinds_, expected):
    assert policy.kind_of("Seat allocator", ALLOCATOR[item]) == kinds_
    assert policy.classify(kinds_, sender="Seat allocator").cls == expected


@pytest.mark.parametrize("sender, text, kinds_", [
    ("Conductor -002 of [ap:58NKE4]", "MESSAGE FOR DAN: the A/B's Claude API spend reached $100 of $250.",
     ("for-dan",)),
    ("Conductor -003 of [ap:EYKTCP]", "**For Dan:** please perform the attended restart of NEXUS main.", ("for-dan",)),
    ("Conductor -001 of [ap:PROG01]", "RTM question · halt · register [ap:REG001] Q3 (strong): which archive?",
     ("rtm-halt",)),
    ("Conductor -001 of [ap:PROG01]", "RTM question · ask · register [ap:REG001] Q4 (weak)", None),
    # B0062.1: the words inside a message never make it one for Dan; only its opening does
    ("Conductor -002 of [ap:58NKE4]", "Opus task cost is DECISION [ap:5QTHWD]. This is not a MESSAGE FOR DAN spend "
                                      "alert; about $55 is inside the $250 approval.", None),
    ("Conductor -004 of [ap:PROGA1]", "May I add one test file outside my write list?", None),
    ("Sentinel tripwire", "Sentinel went: E:\\WSL-Backup\\OC-SENTINEL-DO-NOT-DELETE", ("notice",)),
    ("Daily archive", "Daily archive needs attention · 2026-11-29 UTC · 2 items", ("notice",)),
    ("Command memory cap", "Command memory cap: the kernel killed a process · pytest", ("notice",)),
    ("Subscription meter check", "Subscription meter check: 12 new or grown gaps or uncertainties.", ("notice",)),
    ("Claude login monitor", "Claude third login expires in 2 days — message for Dan, not a ruling.", ("notice",)),
    ("Engine check", "ENGINE DOWN: the keeper is hung: its unit reads active (running), but no pass since 05:12 UTC",
     ("notice",)),
])
def test_a_messages_kind_comes_only_from_where_it_is_structured(sender, text, kinds_):
    assert policy.kind_of(sender, text) == kinds_


# ---------------------------------------------------------------------------------------------- the steer path

def steer(monkeypatch, argv, text, caller):
    """oc_steer.run_manager as a notice sender or a program calls it while Inbox-001 covers: → (where it went, the
    header a primary delivery printed)."""
    import oc_steer
    from test_oc_managers import inbox_state
    state = inbox_state()
    state["caller"] = caller
    went = []

    async def to_inbox(args, text_, state_, duty, **kw):
        went.append(("inbox", kw.get("delivery")))
        return 0

    async def to_primary(args, target, short, sid, text_, sender, *, manager, who=None):
        went.append(("primary", manager["header"]))
        return 0

    async def record_home(program):
        return None, "its program"
    monkeypatch.setattr(oc_steer, "run_inbox", to_inbox)
    monkeypatch.setattr(oc_steer, "run_claude", to_primary)
    monkeypatch.setattr(oc_steer, "claude_target", lambda cid: {"id": cid, "title": None})
    monkeypatch.setattr(oc_steer, "program_record_home", record_home)
    args = oc_steer.build_parser().parse_args(["--manager", "--asks", "--file", "x.md", *argv])
    assert asyncio.run(oc_steer.run_manager(args, text, args.manager, state=state)) == 0
    return went[0]


SESSION = lambda label: {"kind": "session", "label": label}  # noqa: E731 — how the notice scripts name themselves
CONDUCTOR = {"kind": "conductor", "label": "Conductor -002 of [ap:58NKE4]", "program": "[ap:58NKE4]",
             "reply": 'oc.sh steer "[ap:58NKE4]"', "conversation": "cc-cond58"}


@pytest.mark.parametrize("argv, caller, text, route", [
    (["--allocator"], SESSION("Allocator-050"), ALLOCATOR["325"], "primary"),
    (["--allocator"], SESSION("Allocator-044"), ALLOCATOR["285"], "primary"),
    (["--allocator"], SESSION("Allocator-046"), ALLOCATOR["302"], "inbox"),
    (["--allocator"], SESSION("oc_allocator_loop"), ALLOCATOR["loop"], "inbox"),
    (["--tripwire"], SESSION("oc_tripwire"), "Sentinel went: the backup's sentinel file is gone.", "primary"),
    ([], SESSION("Engine check"), "ENGINE DOWN: oc-engine is not running: its unit reads failed.", "primary"),
    ([], SESSION("Daily archive"), "Daily archive needs attention · 2026-11-29 UTC · 2 items", "inbox"),
    ([], SESSION("Command memory cap"), "Command memory cap: the kernel killed a process · pytest", "inbox"),
    ([], SESSION("Subscription meter check"), "Subscription meter check: 12 new or grown gaps.", "inbox"),
    ([], SESSION("Claude login monitor"), "Claude third login expires in 2 days — message for Dan.", "inbox"),
    ([], CONDUCTOR, "MESSAGE FOR DAN: the A/B's Claude API spend reached $100 of $250.", "primary"),
    ([], CONDUCTOR, "RTM question · halt · register [ap:REG001] Q3 (strong): which archive?", "primary"),
    ([], CONDUCTOR, "May I add one test file outside my write list?", "inbox"),
])
def test_a_notice_or_a_message_for_dan_takes_its_route_from_the_table_while_the_inbox_covers(
        monkeypatch, argv, caller, text, route):
    """At once goes straight to the current primary from the sender, whoever is on duty (the tripwire's own branch is
    gone: its row is the table's); batch goes to the covering inbox with the class recorded on its item; free text
    goes to the inbox unclassed, for its disposition."""
    where, detail = steer(monkeypatch, argv, text, caller)
    assert where == route
    if route == "primary":
        assert any(", at once (the delivery table: " in line for line in detail)
    elif "May I" in text:
        assert detail is None                                   # free text: the inbox's disposition classes it
    else:
        kinds_, verdict = detail
        assert verdict.cls == "batch" and kinds_ and verdict.row is not None


def test_a_notice_the_table_logs_only_is_journalled_and_never_sent(monkeypatch, tmp_path, capsys):
    """No row of Dan's table logs a notice only; a table that says so is obeyed: journalled, never sent."""
    shipped = policy.TABLE_PATH.read_text(encoding="utf-8")
    cut = shipped.index('[[row]]\nwhy = "every other finish')
    table = tmp_path / "delivery.toml"
    table.write_text(shipped[:cut] + '[[row]]\nwhy = "a test row"\nkinds = ["notice"]\nsenders = ["Daily archive"]\n'
                     'class = "log only"\n\n' + shipped[cut:], encoding="utf-8")
    monkeypatch.setenv(policy.TABLE_ENV, str(table))
    import oc_steer
    from test_oc_managers import inbox_state
    state = inbox_state()
    state["caller"] = SESSION("Daily archive")
    monkeypatch.setattr(oc_steer, "run_inbox", lambda *a, **k: pytest.fail("never sent"))
    monkeypatch.setattr(oc_steer, "run_claude", lambda *a, **k: pytest.fail("never sent"))
    args = oc_steer.build_parser().parse_args(["--manager", "--asks", "--file", "x.md"])
    assert asyncio.run(oc_steer.run_manager(args, "Daily archive: all quiet.", "", state=state)) == 0
    assert "LOGGED ONLY: the delivery table logs notice from Daily archive (a test row)" in capsys.readouterr().out
    shown = ia.render_log(ia.read_log(journal=False))
    assert "Daily archive notice: logged only, never sent (the delivery table) · Daily archive: all quiet." in shown


# ---------------------------------------------------------------------------------------------- the inbox's hold

def admitted(text, *, sender="Conductor -004 of [ap:PROGA1]", program="[ap:PROGA1]", kind="conductor",
             delivery=None, now=None):
    now = at("07:00") if now is None else now
    n = ia.admit(session=INBOX, sender=sender, sender_kind=kind, program=program, reply=f'oc.sh steer "{program}"'
                 if program else None, sid=None, verb="writes", under=None, text=text, now=now,
                 kinds=delivery[0] if delivery else None, verdict=delivery[1] if delivery else None)
    ia.arrived(n, message_id=f"msg_{n}", conversation=INBOX, now=now)
    return n


def test_the_inbox_hold_reads_the_table_with_the_programs_class(engine, monkeypatch, capsys):
    s, _ = engine
    critical(monkeypatch, "[ap:CRIT01]")
    policy.wait_on(s.store, "[ap:WAIT01]", by="Manager-Session-341")
    plain = admitted("May I add a test file?")
    waited = admitted("HALT: which schema?", sender="Conductor -001 of [ap:WAIT01]", program="[ap:WAIT01]")
    crit = admitted("Question: which archive?", sender="Conductor -001 of [ap:CRIT01]", program="[ap:CRIT01]")
    urgent = admitted("Please restart the daemon: this one is for Dan himself, said mid-message.")
    held = ia.hold(plain, "asks a small grant", now=at("07:01"))
    assert (held["delivery"], held["urgent"], held["due"]) == ("batch", False, at("07:16"))
    for n in (waited, crit):        # its HALT or question: at once, whatever the inbox's flag, to the Desk first
        got = ia.hold(n, "a HALT or question", now=at("07:02"))
        assert got["urgent"] and got["desk_first"]
        ia._print_hold(got)
    asked = ia.hold(urgent, "addressed to Dan", urgent=True, now=at("07:03"))   # free text: the model's call
    assert asked["urgent"] and not asked["desk_first"]
    ia._print_hold(asked)
    out = capsys.readouterr().out
    assert "📥2 at once, to the Desk first: the batch goes out now" in out
    assert "📥4 straight to the primary: the batch goes out now" in out
    items = ia.load()["items"]
    assert [items[str(n)]["state"] for n in (plain, waited, crit, urgent)] == ["held", "urgent", "urgent", "urgent"]
    assert [items[str(n)]["delivery_kind"] for n in (plain, waited, crit, urgent)] == ["hold", "hold", "hold", "urgent"]
    assert [e["delivery"] for e in ia.read_log(journal=False) if e["event"] in ("held", "urgent")] == [
        "batch", "at once", "at once", "at once"]
    log = ia.render_log(ia.read_log(journal=False))
    assert f"⚡ {waited} at once, to the Desk first · a HALT or question" in log
    assert f"⚡ {urgent} straight to the primary · addressed to Dan" in log


def test_a_class_recorded_where_a_message_entered_outranks_the_inbox_flag(engine, capsys):
    s, _ = engine
    kinds_ = policy.kind_of("Daily archive", "Daily archive needs attention · 2 items")
    n = admitted("Daily archive needs attention · 2 items", sender="Daily archive", program=None, kind="session",
                 delivery=(kinds_, policy.classify(kinds_, sender="Daily archive")))
    result = ia.hold(n, "two programs held", urgent=True, now=at("07:05"))
    ia._print_hold(result)
    assert not result["urgent"] and ia.load()["items"][str(n)]["state"] == "held"
    assert "Not at once: the delivery table sends it in the batch (the allocator's other notices, and every other " \
           "script's notice)" in capsys.readouterr().out
    # an item admitted before the table (no class recorded) is read now: the allocator's money headline goes at once
    legacy = admitted(ALLOCATOR["338"], sender="Seat allocator", program=None, kind="allocator")
    assert ia.hold(legacy, "banked click needed", now=at("07:06"))["urgent"]


def test_the_check_ins_finding_is_batch_and_its_urgent_one_at_once(engine):
    first = ia.finding("[ap:PROG01] -003 stuck since 09:50", "Conductor -003 ended with no Result",
                       program="[ap:PROG01]", session=INBOX, now=at("07:10"))
    assert first["held"] and first["delivery"] == "batch" and first["due"] == at("07:25")
    spike = ia.finding("claude runaway", "Claude rose 30 points in an hour", urgent=True, session=INBOX,
                       now=at("07:11"))
    assert spike["urgent"] and spike["delivery"] == "at once"


# ---------------------------------------------------------------------------------------------- the rings, by event

@pytest.mark.parametrize("turn, change, event, ring_kind", [
    ("done", {"state": "done", "result": "[ap:RES001]", "landed": "Result", "heading": "9:## Result"}, "socket.landed",
     "finished"),
    ("done", {"state": "halted", "question": "May I deploy?"}, "seat.halted", "halt"),
    ("done", {"landed": "PARTIAL", "heading": "12:## PARTIAL", "result": "[ap:RES001]"}, "seat.halted", "partial"),
    ("done", {"question": "Which schema?"}, "seat.halted", "question"),
    ("gone", {}, "seat.gone", "gone"),
], ids=["finish", "HALT", "PARTIAL", "question", "death"])
@pytest.mark.parametrize("program_class", ["waited on", "critical", None])
def test_a_rings_class_is_the_tables_for_its_event_and_its_programs_class(engine, monkeypatch, turn, change, event,
                                                                         ring_kind, program_class):
    """The keeper's real Switchboard step decides the event; the table its class: a program Dan waits on, or a
    critical one, goes at once (an urgent item the next pass sends), any other in the batch. The item records the
    ring's own kind beside its event (`ring_kind`): only a question's is offered to the Desk before the primary."""
    s, backend = engine
    program = "[ap:PROG01]"
    if program_class == "waited on":
        policy.wait_on(s.store, program)
    elif program_class == "critical":
        critical(monkeypatch, program)
    world = World().turn("waiting")
    world.turn(turn, "2:launch", CLAUDE["launch"], **change)
    (got,) = keeper_rings(s, program, world, at("07:54"))
    expected = "batch" if program_class is None else "at once"
    assert got["delivery"] == expected and journal(s.store)[-1] == (event, "resume")
    item = ia.load()["items"][str(got["n"])]
    assert item["state"] == ("urgent" if expected == "at once" else "held") and item["kinds"] == [event]
    assert (item["ring_kind"], item["delivery_kind"]) == (ring_kind, event)
    assert batch._desk_first(item) is (ring_kind == "question")
    step = advance(s, at("07:54") + 1)
    if expected == "at once":
        assert step.startswith("B0001 composed (1 item)")                    # the keeper's next pass: urgent
    else:
        assert step is None                                                 # it waits for its window


def test_a_rest_and_a_background_wait_are_logged_only_and_ring_nobody(engine):
    s, backend = engine
    policy.wait_on(s.store, "[ap:PROG01]")
    world = World().turn("running")
    world.turn("waiting", "2:steer", OPENCODE["Manager's steer"])            # it waits on its own background work
    assert keeper_rings(s, "[ap:PROG01]", world, at("08:00")) == []
    world.turn("running", "3:ask", CLAUDE["worker question"])
    world.turn("done")                                                       # it answered a question, and rests
    real = Real(world)
    look(W.Watches(s.store), real, at("08:05"))
    assert real.rings == [] and [k for k, _ in journal(s.store)][-2:] == ["steer.arrived", "seat.rested"]
    assert ("seat.waiting", "manager") in journal(s.store) and ia.load()["items"] == {} and backend.sent == []


# ---------------------------------------------------------------------------------------------- a stall after a steer

@pytest.mark.parametrize("stamp, cause", [(CLAUDE["fork's steer"], "manager"), (CLAUDE["Manager's Dan rules"], "dan")])
def test_a_stall_on_a_finished_program_after_a_steer_it_acknowledged_is_log_only(engine, stamp, cause):
    """S-C Leg 2's point 3, ruled in [ap:5P2CQ7]: Dan's row "a Conductor resting after it answered someone"."""
    s, backend = engine
    world = World().turn("done", "1:launch", CLAUDE["launch"], state="done", result="[ap:RES001]", landed="Result",
                         heading="9:## Result")
    (finish,) = keeper_rings(s, "[ap:PROG01]", world, at("08:00"))
    world.turn("running", "2:steer", stamp)
    world.turn("done")                                       # "Thanks, noted": nothing the facts hold changed
    sb, real = W.Watches(s.store), Real(world)
    look(sb, real, at("08:30"))
    look(sb, real, at("09:30"))
    assert real.rings == [] and len(ia.load()["items"]) == 1   # only the finish: the acknowledgement rang nobody
    events = journal(s.store)
    assert events[-1] == ("seat.rested", cause)
    rested = [e for e in s.store.events() if e["kind"] == "seat.rested"][-1]
    assert "its program had already finished" in rested["said"] and rested["delivery"] == "log only"


def test_a_stall_on_a_program_that_has_not_finished_is_batch(engine):
    s, _ = engine
    world = World().turn("waiting")
    world.turn("running", "2:steer", CLAUDE["fork's steer"])
    world.turn("done")                                       # no next step after a Manager's steer: a stall
    (got,) = keeper_rings(s, "[ap:PROG01]", world, at("08:00"))
    assert got["delivery"] == "batch" and journal(s.store)[-1] == ("seat.stalled", "manager")
    assert ia.load()["items"][str(got["n"])]["state"] == "held"


# ---------------------------------------------------------------------------------------------- symptom 3

FINISHES = (("[ap:EU5RD2]", "[ap:UGRFST]", "07:54"), ("[ap:0LT1NZ]", "[ap:XXUD6B]", "08:16"))


def finish_world(result):
    return World().turn("done", "1:launch", CLAUDE["launch"], state="done", result=result, landed="Result",
                        heading="40:## Result")


def test_symptom_3_a_finish_dan_waits_on_reaches_the_primary_at_once_and_ends_his_wait(engine, monkeypatch, capsys):
    """B0139 → 08:54: [ap:EU5RD2]'s finish waited 51 minutes and [ap:0LT1NZ]'s 29 while Claude read hot. Marked
    waited on, each is an urgent batch to the primary within the keeper's next pass, and its mark clears itself."""
    import oc_standing
    no_posture(monkeypatch)
    s, backend = engine
    for program, _, _ in FINISHES:
        assert oc_standing.main(["wait-on", program]) == 0
    out = capsys.readouterr().out
    assert "Dan waits on: [ap:EU5RD2] (since" in out and "[ap:0LT1NZ] (since" in out
    for number, (program, result, clock) in enumerate(FINISHES, 1):
        (got,) = keeper_rings(s, program, finish_world(result), at(clock), target=f"{COND[:-1]}{number}")
        assert got["delivery"] == "at once" and got["to"] == "the primary, at once"
        assert advance(s, at(clock) + 5).startswith(f"B000{number} composed")
        assert advance(s, at(clock) + 10).startswith(f"B000{number} sent to Manager-Session-341")
        message = sent_to_primary(backend)[-1]
        assert message["message"].count(f"⚡ Urgent B000{number} · 1 item") == 1
        assert f"{program} finished, Result ready: {result}" in message["message"]
        assert message["when"] == "now"                                     # never waits for a closed turn
        assert not policy.waited_on(s.store, program)                       # its delivery cleared the mark
        with queue.edit(s.store, "inbox") as doc:                       # the primary's (noted): the batch settles
            doc["batches"][f"B000{number}"]["state"] = "answered"      # (unanswered, it would expire and ride on)
            for n in doc["batches"][f"B000{number}"]["items"]:
                doc["items"][str(n)]["state"] = "noted"
    assert policy.waits(s.store) == []
    log = ia.render_log(ia.read_log(journal=False))
    assert "⏳ [ap:EU5RD2]: Dan's wait on it ends: its finish went at once (📥1)" in log
    assert ("⏳ [ap:EU5RD2]: Dan is waiting on it: its finish, HALT, death or error stop goes at once, its question to "
            "the Desk first") in log


def test_symptom_3_a_finish_nobody_waits_on_reaches_the_primary_within_fifteen_minutes_whatever_claude_reads(
        engine, monkeypatch):
    """The same two finishes, not waited on, while Claude reads hot: each waits for the batch, whose window is 15
    minutes, always: [ap:EU5RD2]'s goes at 08:09 (it went at 08:54 or later), [ap:0LT1NZ]'s at 08:31."""
    no_posture(monkeypatch)
    s, backend = engine
    sent = {}
    for number, (program, result, clock) in enumerate(FINISHES, 1):
        (got,) = keeper_rings(s, program, finish_world(result), at(clock), target=f"{COND[:-1]}{number}")
        rung = at(clock) + W.HANDOVER_GRACE + 1                         # its stop, decided after the handover grace
        assert got["delivery"] == "batch" and got["to"] == "inbox"
        assert queue.read(s.store, "inbox")["window"]["due_at"] == rung + 15 * 60
        assert advance(s, rung + 15 * 60 - 1) is None                       # not before its window
        assert advance(s, rung + 15 * 60).startswith(f"B000{number} composed")
        assert advance(s, rung + 15 * 60 + 5).startswith(f"B000{number} sent")
        message = sent_to_primary(backend)[-1]
        assert f"{program} finished, Result ready: {result}" in message["message"] and message["when"] == "idle"
        sent[program] = rung + 15 * 60 + 5
        batch_id = f"B000{number}"
        with queue.edit(s.store, "inbox") as doc:                       # the primary's (noted): the batch settles
            doc["batches"][batch_id]["state"] = "answered"
            for n in doc["batches"][batch_id]["items"]:
                doc["items"][str(n)]["state"] = "noted"
    for program, _, clock in FINISHES:                                  # 51 and 29 minutes before; 15 and a half now
        assert sent[program] - at(clock) <= 15 * 60 + W.HANDOVER_GRACE + 6


# ---------------------------------------------------------------------------------------------- I0OST4

@pytest.mark.parametrize("published", ["with its edit", "after the look that read its edit"])
def test_i0ost4_a_finish_after_a_question_reaches_the_primary_at_once_though_only_its_card_was_written(engine,
                                                                                                         published):
    """[ap:I0OST4], 2 December: Manager memory [ap:31RYU5], a full program Dan waits on. A worker's question reached its
    Conductor; it answered, worked on, wrote its 📇 card's done Result (oc.sh card: an edit of the card node, which the
    write journal records with no parent, the root in its ancestors, and the Library file published after that edit)
    and ended its turn. Meta had read the card before and never again, so the watch decided on a program not finished:
    "rested after a question (oc.sh ask)", log only, and the finish never reached the primary. The finish rings as
    itself, at once, whatever input came before it; the next turn after another question rests (a finish held is no
    news)."""
    s, backend = engine
    program = "[ap:PROG01]"
    policy.wait_on(s.store, program)
    world = World(full=True).turn("running")
    assert keeper_rings(s, program, world, at("13:30")) == []           # at work: nothing to say
    sb, real = W.Watches(s.store), Real(world)
    world.turn("running", "2:ask", CLAUDE["worker question"])           # a worker's question (oc.sh ask)
    world.card("done", at("14:37"), "Dan's memory is live.", late=published != "with its edit")
    world.step(sb, at("14:37"), real.world())                            # the look that reads the card's edit
    world.turn("done")                                                   # the finishing turn ends
    look(sb, real, at("14:38"))
    assert journal(s.store)[-1] == ("socket.landed", "ask")             # the miss: ("seat.rested", "ask"), log only
    (got,) = real.rings
    assert got["delivery"] == "at once" and got["to"] == "the primary, at once"
    item = ia.load()["items"][str(got["n"])]
    assert item["state"] == "urgent" and item["kinds"] == ["socket.landed"]
    assert item["summary"].startswith(f"{program} finished, Result ready (card: Dan's memory is live.)")
    assert advance(s, at("14:39") + 5).startswith("B0001 composed (1 item)")
    assert advance(s, at("14:39") + 10).startswith("B0001 sent to Manager-Session-341")
    assert f"{program} finished, Result ready" in sent_to_primary(backend)[-1]["message"]
    assert not policy.waited_on(s.store, program)                        # its delivery ended Dan's wait
    world.turn("running", "3:ask", CLAUDE["worker question"])           # another question, answered: nothing new
    world.turn("done")
    later = Real(world)
    look(sb, later, at("15:00"))
    assert later.rings == [] and journal(s.store)[-1] == ("seat.rested", "ask")
    rested = [e for e in s.store.events() if e["kind"] == "seat.rested"][-1]
    assert rested["said"] == "rested after a question (oc.sh ask)" and rested["delivery"] == "log only"


# ---------------------------------------------------------------------------------------------- B0390: the Desk first

@pytest.mark.parametrize("taken", [True, False], ids=["the Desk takes it", "the Desk cannot start"])
def test_b0390_a_waited_on_programs_question_reaches_the_desk_before_the_primary(engine, taken):
    """B0390.1, 4 December ([ap:C7XHYT]): [ap:CFTJBQ]'s Conductor asked, in plain words, whether it may own a bounded
    design. Dan was waiting on the program, so the inbox's `hold` made it urgent (row 6), and the at-once copy reached
    Dan before the Desk was offered it; Desk-138 answered seven minutes later. Dan's rule: a question reaches the Desk
    before him. Now the inbox's own `hold` records the row's kind, the batch is offered to the Desk with no copy, a
    question the Desk takes never reaches the primary, and one it does not take reaches it at once, as composed."""
    from test_engine_batch import RUN, Desk
    import json
    s, backend = engine
    program = "[ap:CFTJBQ]"
    policy.wait_on(s.store, program, by="cc-2de64229")
    n = admitted("May we own a bounded design at the MCI boundary? Recommendation: yes.",
                 sender=f"Conductor -004 of {program}", program=program, now=at("19:57"))
    got = ia.hold(n, "Own a bounded design at the MCI boundary? It recommends yes.", now=at("19:58"))
    assert (got["delivery"], got["urgent"], got["desk_first"]) == ("at once", True, True)
    item = ia.load()["items"][str(n)]
    assert (item["state"], item["delivery_kind"], item.get("kinds")) == ("urgent", "hold", None)   # free text
    assert advance(s, at("19:58") + 1) == "B0001 composed (1 item)"
    offered, seen = [], []

    def runner(path):
        offered.append(json.loads(open(path, encoding="utf-8").read()))
        seen.append(len(sent_to_primary(backend)))
        return Desk(accept=["B0001.1"])(path) if taken else (3, "", "No quota right now.")
    said = advance(s, at("19:58") + 2, desk=runner)
    assert seen == [0]                                   # the Desk is offered it before anything reaches the primary
    entry, = offered[0]["items"]
    assert (entry["ref"], entry["inbox_n"], entry["urgent"], entry["primary_copy"], entry["sender"]) == (
        "B0001.1", n, True, False, f"Conductor -004 of {program}")
    if taken:
        assert said == f"B0001 with the Desk: all 1 item ({RUN}), none for the primary"
        assert sent_to_primary(backend) == [] and ia.load()["items"][str(n)]["state"] == "desk"
    else:
        assert said == "B0001 sent to Manager-Session-341 (delivered)"
        sent, = sent_to_primary(backend)
        assert sent["when"] == "now" and sent["message"].count("⚡ Urgent B0001 · 1 item") == 1
        assert "with the Desk" not in sent["message"] and ia.load()["items"][str(n)]["state"] == "urgent"
    assert f"⚡ {n} at once, to the Desk first · Own a bounded design" in ia.render_log(ia.read_log(journal=False))


@pytest.mark.parametrize("change, ring_kind", [({"question": "Which schema?"}, "question"),
                                               ({"state": "halted", "question": "May I deploy?"}, "halt")],
                         ids=["question", "HALT"])
def test_a_waited_on_programs_rung_question_goes_to_the_desk_first_and_its_halt_copy_first(engine, change, ring_kind):
    """The watch's own structured question (R2): rung at once for a program Dan waits on, offered to the Desk before
    the primary; its recorded HALT keeps the copy first, whatever the Desk then does."""
    from test_engine_batch import RUN, Desk
    s, backend = engine
    program = "[ap:PROG01]"
    policy.wait_on(s.store, program)
    world = World().turn("waiting")
    world.turn("done", "2:launch", CLAUDE["launch"], **change)
    (got,) = keeper_rings(s, program, world, at("07:54"))
    item = ia.load()["items"][str(got["n"])]
    assert (got["delivery"], item["state"], item["ring_kind"], item["delivery_kind"]) == (
        "at once", "urgent", ring_kind, "seat.halted")
    assert advance(s, at("07:54") + 1).startswith("B0001 composed (1 item)")
    desk = Desk(accept=["B0001.1"])
    said = advance(s, at("07:54") + 2, desk=desk)
    offered, = desk.calls[0]["items"]
    if ring_kind == "question":
        assert said == f"B0001 with the Desk: all 1 item ({RUN}), none for the primary"
        assert sent_to_primary(backend) == [] and offered["primary_copy"] is False
    else:
        assert said == ("B0001 sent to Manager-Session-341 (delivered); its offer runs in a child; "
                        f"B0001 offered after its at-once copy: 1 with the Desk ({RUN})")
        copy, = sent_to_primary(backend)
        assert copy["when"] == "now" and f"{program} halted: May I deploy?" in copy["message"]
        assert offered["primary_copy"] is True


# ---------------------------------------------------------------------------------------------- the mark

def test_the_mark_is_set_shown_and_cleared_by_hand_or_by_its_delivered_finish(engine, capsys):
    import oc_managers
    import oc_standing
    s, _ = engine
    assert oc_standing.main(["wait-on", "[ap:eu5rd2]"]) == 0            # any spelling of the handle: one mark
    assert oc_standing.main(["wait-on", "[ap:EU5RD2]"]) == 0
    assert [m["program"] for m in policy.waits(s.store)] == ["[ap:EU5RD2]"]
    assert oc_standing.main(["wait-on"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[-1].startswith("Dan waits on: [ap:EU5RD2] (since ") and "reaches the primary at once" in out[-1]
    standing = oc_managers.read_standing()
    assert [m["program"] for m in standing["waits"]] == ["[ap:EU5RD2]"]
    assert oc_standing.main(["wait-on", "[ap:EU5RD2]", "--clear"]) == 0
    assert capsys.readouterr().out.splitlines()[-2:] == [
        "[ap:EU5RD2]: no longer waited on", "Dan waits on: no program (oc.sh standing wait-on \"[ap:PROG]\" marks one)"]
    assert oc_standing.main(["wait-on", "not-a-program"]) == 2 and oc_standing.main(["wait-on", "--clear"]) == 2
    # a HALT of a program Dan waits on goes at once but leaves his wait standing: only its finish ends it
    policy.wait_on(s.store, "[ap:EU5RD2]")
    world = World().turn("done", "1:launch", CLAUDE["launch"], state="halted", question="May I deploy?")
    (halt,) = keeper_rings(s, "[ap:EU5RD2]", world, at("07:40"))
    assert halt["delivery"] == "at once" and policy.waited_on(s.store, "[ap:EU5RD2]")


# ---------------------------------------------------------------------------------------------- RT: the ring tells the truth

UNKNOWN_SENDER = '\n[[row]]\nwhy = "a sender this code does not know"\nkinds = ["notice"]\nsenders = ["Somebody new"]\n' \
                 'class = "at once"\n'   # tonight's shape ([ap:S6NTTA]): a row naming a sender the running code lacks


def test_a_process_reads_its_table_once_so_a_table_changed_on_disk_waits_for_its_restart(tmp_path, monkeypatch):
    """[ap:S6NTTA]: the keeper re-read config/delivery.toml whenever the file changed, with the code it started with;
    the heartbeat merge's new sender made that code refuse the table, and the doubt rule sent every turn end. A process
    reads its table once, with the code that parses it: a change on disk (good or bad) waits for the process's restart,
    and a table it could not read stays unreadable for it, loudly, never silently."""
    shipped = policy.TABLE_PATH.read_text(encoding="utf-8")
    path = tmp_path / "delivery.toml"
    path.write_text(shipped, encoding="utf-8")
    monkeypatch.setenv(policy.TABLE_ENV, str(path))
    first = policy.load()
    assert policy.classify("seat.waiting").cls == "log only"
    path.write_text(shipped.replace('window = "15m"', 'window = "20m"') + UNKNOWN_SENDER, encoding="utf-8")
    import os
    os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 10 ** 9))   # its time moved, as a merge's
    assert policy.load() is first and policy.window() == 15 * 60          # not read again while this process runs
    assert policy.classify("seat.waiting").cls == "log only"               # so never the doubt rule mid-run
    broken = tmp_path / "broken.toml"
    broken.write_text(shipped + UNKNOWN_SENDER, encoding="utf-8")
    monkeypatch.setenv(policy.TABLE_ENV, str(broken))
    for _ in range(2):
        with pytest.raises(policy.TableError, match="unknown 'Somebody new'"):
            policy.load()
        broken.write_text(shipped, encoding="utf-8")                       # put right on disk: read at the restart
    verdict = policy.classify("seat.waiting")
    assert verdict.cls == "batch" and "could not be read" in verdict.why and "Somebody new" in verdict.why


FINISH = {"state": "done", "result": "[ap:RES001]", "landed": "Result", "heading": "9:## Result"}
OPENCODE_COND = "ses_dd30f9d92ffek3uCv4qcgVhdMy"

# Dan's question ([ap:S6NTTA], For the human [ap:QZW2CU]): how the engine tells "stopped, and that is expected" from
# "stopped, and it should not be". Each kind of turn end once, scripted through Meta's feeds and decided by the keeper's
# real watches, the real classifier and the shipped table, every ring through the inbox's real ring: (its looks, each a
# list of turns (phase, input, stamp, facts), the last turn end's event and cause, its class, the words it is rung with).
TURN_ENDS = [
    pytest.param(COND, [[("gone",)]], ("seat.gone", "resume"), "batch", "is gone", id="gone"),
    pytest.param(COND, [[("done", None, None, FINISH)], [("gone",)]], ("seat.rested", "resume"), "log only", None,
                 id="gone after its Result: a rest"),
    pytest.param(COND, [[("done", None, None, FINISH), ("gone",)]], ("socket.landed", "resume"), "batch",
                 "finished, Result ready: [ap:RES001]", id="its Result, then gone before its turn end was decided: "
                                                          "the finish"),
    pytest.param(COND, [[("done", None, None, FINISH)]], ("socket.landed", "resume"), "batch",
                 "finished, Result ready: [ap:RES001]", id="its records changed: finished"),
    pytest.param(COND, [[("waiting",)], [("running", "2:ask", CLAUDE["worker question"]), ("done", None, None, FINISH)]],
                 ("socket.landed", "ask"), "batch", "finished, Result ready: [ap:RES001]",
                 id="finished after a question"),
    pytest.param(COND, [[("waiting",)], [("running", "2:relay", CLAUDE["inbox relay"]), ("done", None, None, FINISH)]],
                 ("socket.landed", "relay"), "batch", "finished, Result ready: [ap:RES001]",
                 id="finished after a relay"),
    pytest.param(COND, [[("waiting",)], [("running", "2:notice", CLAUDE["host notice"]),
                                         ("done", None, None, FINISH)]],
                 ("socket.landed", "notice"), "batch", "finished, Result ready: [ap:RES001]",
                 id="finished after a notice"),
    pytest.param(COND, [[("waiting",)], [("running", "2:report", CLAUDE["worker's report"]),
                                         ("done", None, None, FINISH)]],
                 ("socket.landed", "peer"), "batch", "finished, Result ready: [ap:RES001]",
                 id="finished after a message from its program"),
    pytest.param(COND, [[("done", None, None, {"state": "halted", "question": "May I deploy?"})]],
                 ("seat.halted", "resume"), "batch", "halted: May I deploy?", id="its records changed: halted"),
    pytest.param(COND, [[("attention",)]], ("seat.stalled", "resume"), "batch", "needs attention", id="attention"),
    pytest.param(COND, [[("waiting",)]], ("seat.waiting", "resume"), "log only", None,
                 id="waiting on its background tasks (Claude)"),
    pytest.param(OPENCODE_COND, [[("waiting",)]], ("seat.waiting", "resume"), "log only", None,
                 id="waiting on its own background shell (OpenCode)"),
    pytest.param(COND, [[("waiting",)], [("running", "2:ask", CLAUDE["worker question"]), ("done",)]],
                 ("seat.rested", "ask"), "log only", None, id="rested after a question"),
    pytest.param(COND, [[("waiting",)], [("running", "2:relay", CLAUDE["inbox relay"]), ("done",)]],
                 ("seat.rested", "relay"), "log only", None, id="rested after a relay"),
    pytest.param(COND, [[("waiting",)], [("running", "2:follow-up", CLAUDE["follow-up"]), ("done",)]],
                 ("seat.rested", "resume"), "log only", None, id="rested after a resume"),
    pytest.param(COND, [[("waiting",)], [("running", "2:notice", CLAUDE["host notice"]), ("done",)]],
                 ("seat.rested", "notice"), "log only", None, id="rested after a notice"),
    pytest.param(COND, [[("waiting",)], [("running", "2:report", CLAUDE["worker's report"]), ("done",)]],
                 ("seat.rested", "peer"), "log only", None, id="rested after a message from its program"),
    pytest.param(COND, [[("done", None, None, FINISH)], [("running", "2:steer", CLAUDE["fork's steer"]), ("done",)]],
                 ("seat.rested", "manager"), "log only", None, id="rested after a Manager's steer, its program finished"),
    pytest.param(COND, [[("done", None, None, FINISH)],
                        [("running", "2:dan", CLAUDE["Manager's Dan rules"]), ("done",)]],
                 ("seat.rested", "dan"), "log only", None, id="rested after Dan's word, its program finished"),
    pytest.param(COND, [[("waiting",)], [("running", "2:steer", CLAUDE["fork's steer"]), ("done",)]],
                 ("seat.stalled", "manager"), "batch", "stopped without a next step after a Manager's steer",
                 id="the one real stop: nothing running, nothing in the background, nothing landed"),
]


@pytest.mark.parametrize("table", ["shipped", "unreadable"])
@pytest.mark.parametrize("target, looks, verdict, delivery, words", TURN_ENDS)
def test_how_the_engine_tells_an_expected_stop_from_one_that_needs_a_look(engine, tmp_path, monkeypatch, table, target,
                                                                         looks, verdict, delivery, words):
    """With the shipped table each kind takes its row; with one this process cannot read, the doubt rule sends every
    turn end to the batch, each said as its own kind: a wait as waiting, a rest as resting, a stop only as a stop."""
    s, backend = engine
    if table == "unreadable":
        broken = tmp_path / "delivery.toml"
        broken.write_text(policy.TABLE_PATH.read_text(encoding="utf-8") + UNKNOWN_SENDER, encoding="utf-8")
        monkeypatch.setenv(policy.TABLE_ENV, str(broken))
        delivery = "batch"
    program, now = "[ap:PROG01]", at("08:00")
    W.register(s.store, key=policy._core(program), target=target, program=program, conductor=True,
               by="oc.sh quick", now=now - 3600)
    world = World(target, program)
    sb, rings = W.Watches(s.store), []
    for n, turns in enumerate(looks):
        for phase, *rest in turns:
            input_, stamp, facts_ = (list(rest) + [None, None, None])[:3]
            world.turn(phase, input_, stamp, **(facts_ or {}))
        real = Real(world, target)
        look(sb, real, now + 600 * n)
        rings = real.rings                                   # the last look's rings: its own turn end's
    events = [e for e in s.store.events() if e["kind"] in policy.EVENTS]
    assert (events[-1]["kind"], events[-1]["cause"]) == verdict and events[-1]["delivery"] == delivery
    if delivery == "log only":
        assert rings == [] and backend.sent == []            # journalled (oc.sh inbox_agent log), never sent
    else:
        (rung,) = rings
        summary = ia.load()["items"][str(rung["n"])]["summary"]
        short = target[:11] if target.startswith("cc-") else target   # a normal kind sent anyway is said as itself
        assert rung["delivery"] == delivery and (words or {"seat.waiting": f"{short} is waiting on its own background "
                                                                           "work", "seat.rested": f"{short}: "}[verdict[0]]) in summary
    said = " ".join(i.get("summary") or "" for i in ia.load()["items"].values())
    assert ("stopped without a next step" in said) == (verdict == ("seat.stalled", "manager"))   # the real stop alone


def test_an_unreadable_table_sends_a_wait_and_a_rest_said_as_themselves_never_as_a_stop(engine, tmp_path, monkeypatch):
    """Done 1 of RT ([ap:5IBD5M]): the doubt rule still sends everything to the Manager (batch), but a sent seat.waiting
    reads waiting and a sent seat.rested resting; neither is a stop, so neither supersedes the finish still held."""
    s, backend = engine
    broken = tmp_path / "delivery.toml"
    broken.write_text(policy.TABLE_PATH.read_text(encoding="utf-8") + UNKNOWN_SENDER, encoding="utf-8")
    monkeypatch.setenv(policy.TABLE_ENV, str(broken))
    world = World().turn("done", "1:launch", CLAUDE["launch"], **FINISH)
    (finish,) = keeper_rings(s, "[ap:PROG01]", world, at("08:00"))
    world.turn("running", "2:steer", CLAUDE["fork's steer"])
    world.turn("waiting")                                    # it acknowledged, and waits on its own background work
    sb, real = W.Watches(s.store), Real(world)
    look(sb, real, at("08:10"))
    world.turn("running", "3:ask", CLAUDE["worker question"])
    world.turn("done")                                       # it answered a worker's question, and rests
    look(sb, real, at("08:20"))
    items = ia.load()["items"]
    waiting, rested = (items[str(r["n"])] for r in real.rings)
    assert [r["delivery"] for r in (finish, *real.rings)] == ["batch"] * 3 and "could not be read" in \
        rested["delivery_why"]
    assert waiting["summary"].startswith(f"[ap:PROG01]'s Conductor {COND[:11]} is waiting on its own background work")
    assert rested["summary"] == f"[ap:PROG01]'s Conductor {COND[:11]}: rested after a question (oc.sh ask)"
    assert not any("stopped without a next step" in (i.get("summary") or "") for i in items.values())
    assert items[str(finish["n"])]["state"] == "held"        # the finish still rides the batch: never superseded
    assert [e["kind"] for e in s.store.events() if e["kind"] in policy.EVENTS][-2:] == ["seat.waiting", "seat.rested"]


def test_the_managers_listing_shows_the_mark_in_one_line(engine):
    import oc_managers
    from test_oc_managers import inbox_state
    s, _ = engine
    policy.wait_on(s.store, "[ap:EU5RD2]", now=at("07:30"))
    state = inbox_state()
    state["standing"] = {"roles": {}, "keeper": None, "coverage": None, "waits": policy.waits(s.store)}
    lines = [line for line in oc_managers.render(state).splitlines() if line.startswith("Dan waits on:")]
    assert lines == ["Dan waits on: [ap:EU5RD2] (since 2026-11-30 07:30 UTC) — each one's finish, HALT, death or error "
                     "stop reaches the primary at once, and its question goes to the Desk first"]
