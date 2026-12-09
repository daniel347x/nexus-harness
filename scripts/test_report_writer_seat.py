"""Automatic report support uses the existing worker and ladder owners; no live quota or launch."""
from types import SimpleNamespace

import pytest

import oc_backend as backend
import oc_seat as seat
import oc_seat_posture as posture


DEFAULT = "quick-opus55-xhigh"
ROW = "RESEARCH.explain"
PROGRAM = "[ap:PROGAA]"
LADDERS = {"prose_writers": {
    "preferred": ["opus55-max", "opus55-xhigh"],
    "acceptable": ["fable52-xhigh", "neon-xhigh", "glm54sub-max"],
    "last_resort": ["fable52-max", "grok47sub-high"],
}}


@pytest.fixture
def reading(monkeypatch):
    facts = {"bands": {"claude": "cold", "neon": "cold"}, "quota": None, "checks": []}
    monkeypatch.setattr(posture, "disabled", lambda: False)
    monkeypatch.setattr(posture, "read_bands", lambda: (facts["bands"], "04:35 UTC", None))
    monkeypatch.setattr(posture, "read_ladders", lambda: (LADDERS, posture.LADDERS_PAGE))
    monkeypatch.setattr(backend, "connect", lambda **kw: facts["checks"].append(kw) or object())

    def guard(host, **kw):
        facts["checks"].append(kw)
        if facts["quota"]:
            raise facts["quota"]
        return {}

    monkeypatch.setattr(backend, "quota_guard", guard)
    return facts


def choose(closure=None, **kw):
    return seat.worker_seat(DEFAULT, program=PROGRAM, closure=closure or posture.Closure(), row=ROW, **kw)


def test_open_claude_keeps_opus_xhigh_and_checks_subscription_only(reading):
    assert choose() == (DEFAULT, None, None)
    assert reading["checks"][0] == {"wait": False}
    assert reading["checks"][1]["labels"] == {"row": ROW}


@pytest.mark.parametrize("band", ["cold", "wall", None])
def test_program_closure_skips_every_claude_rung_whatever_the_family_band(reading, band):
    reading["bands"]["claude"] = band
    closure = posture.Closure({"claude": ["ConductorState [ap:STATE1]"]})
    assert choose(closure) == ("quick-neon-xhigh", None, None)
    assert not reading["checks"], "a known closure needs no Claude host query"


def test_family_wall_steps_down_without_trying_paid_claude(reading):
    reading["bands"]["claude"] = "wall"
    assert choose() == ("quick-neon-xhigh", None, None)
    assert not reading["checks"]


def test_automatic_desk_report_keeps_fallback_but_never_uses_the_neon_rung(reading):
    reading["bands"]["claude"] = "wall"
    assert seat.worker_seat(DEFAULT, row="MGR_TOOL.desk_report") == ("quick-glm54sub-max", None, None)
    # The same ladder remains unchanged for an ordinary, explicitly requested report job.
    assert choose() == ("quick-neon-xhigh", None, None)


def test_selected_login_at_weekly_wall_steps_down_even_when_other_claude_logins_have_room(reading):
    reading["quota"] = backend.SeatError("The selected third login needs paid extra usage.", backend.EXIT_QUOTA)
    assert choose() == ("quick-neon-xhigh", None, None)


def test_role_seat_default_overrides_the_builtin_writer(reading):
    closure = posture.Closure(seats={"prose worker": "neon-xhigh"})
    assert choose(closure) == ("quick-neon-xhigh", None, None)
    assert not reading["checks"]


@pytest.mark.parametrize("agent,closed,band,expected", [
    ("quick-ds41go-flash", (), "cold", "quick-ds41go-flash"),
    ("quick-ds41go-flash", ("go",), "cold", "quick-opus55-max"),
    ("quick-ds41go-flash", (), "wall", "quick-opus55-max"),
    (DEFAULT, (), "cold", "quick-neon-xhigh"),
], ids=["explicit open", "explicit closed", "explicit walled", "built-in default"])
def test_report_agent_override_precedes_the_overlay_but_not_closures_or_walls(reading, agent, closed, band, expected):
    reading["bands"]["go"] = band
    closure = posture.Closure({family: ["the program line"] for family in closed},
                              seats={"prose worker": "neon-xhigh"})
    assert seat.worker_seat(agent, program=PROGRAM, closure=closure, row=ROW) == (expected, None, None)


def test_a_closed_role_default_uses_the_same_ladder(reading):
    closure = posture.Closure({"neon": ["the program line"]}, seats={"prose worker": "neon-xhigh"})
    assert choose(closure) == ("quick-glm54sub-max", None, None)


def test_a_company_facing_report_never_uses_a_chinese_fallback(reading):
    reading["bands"].update(claude="wall", neon="wall")
    assert seat.worker_seat(DEFAULT, program="[ap:SWSMP1]", row=ROW) == ("quick-grok47sub-high", None, None)


def test_no_open_writer_starts_nothing_instead_of_spending_extra_usage(reading):
    closure = posture.Closure({family: ["the program line"] for family in posture.call_families().values()})
    with pytest.raises(SystemExit, match="no report writer seat is open.*Nothing started"):
        choose(closure)


def test_unknown_posture_does_not_erase_a_known_closure(reading):
    reading["bands"] = None
    assert choose(posture.Closure({"claude": ["the program line"]})) == ("quick-neon-xhigh", None, None)


def test_unknown_quota_warns_but_does_not_invent_a_wall(reading, capsys):
    reading["quota"] = backend.SeatError("Host unavailable.", backend.EXIT_NO_HOST)
    assert choose() == (DEFAULT, None, None)
    assert "could not be checked" in capsys.readouterr().out


def test_role_defaults_share_the_one_bounded_allocator_read(reading, monkeypatch, tmp_path):
    from engine.alloc import Allocator
    from engine.room import Room
    from engine.store import Store

    store = Store.memory()
    Allocator(store).set_policy(PROGRAM, closed_families=["claude"],
                                role_seats={"Prose Worker": "neon-xhigh"}, extra_seats=["grok47"],
                                lines_cap=2, line_summary="the line in force",
                                source="seed", updated_by="fixture")
    path = store.backup(tmp_path / "allocator.db")
    reads, original = [], Room.allocator

    def counted(room, program):
        reads.append(program)
        return original(room, program)

    monkeypatch.setattr(Room, "open", classmethod(lambda cls: cls(Store.reader(path))))
    monkeypatch.setattr(Room, "allocator", counted)
    monkeypatch.setattr(posture, "neon_validation_closed", lambda: None)
    closure = posture.closed_families(PROGRAM)
    assert reads == [PROGRAM]                                   # one bounded allocator answer
    assert closure.families == {"claude"} and closure.where == {"claude": ["policy"]}
    assert closure.seats == {"prose worker": "neon-xhigh"}      # the typed role default, normalized by the codec
    assert "grok47" in closure.cash_seats()
    assert (closure.state, closure.lines_cap) == ("active", 2)
    assert seat.worker_seat(DEFAULT, program=PROGRAM, closure=closure, row=ROW) == ("quick-neon-xhigh", None, None)


def test_cmd_quick_passes_report_row_and_reads_the_program_overlay_once(reading, monkeypatch):
    reads, started = [], []
    monkeypatch.setattr(posture, "closed_families", lambda p: reads.append(p) or
                        posture.Closure({"claude": ["the program line"]}))
    monkeypatch.setattr(posture, "posture_lines", lambda *a, **kw: [])
    monkeypatch.setattr(seat, "start_quick", lambda **kw: started.append(kw) or "agy-fixture")
    monkeypatch.setattr(seat, "seal_warning", lambda _p: None)
    monkeypatch.setattr(seat, "then_start", lambda *a: None)
    monkeypatch.setattr(seat, "no_doorbell", lambda _sid: 0)
    args = SimpleNamespace(agent=DEFAULT, socket="[ap:RPT001]", program=PROGRAM, row=ROW,
                           no_map=True, no_wait=True)
    assert seat.cmd_quick(args) == 0
    assert reads == [PROGRAM]
    assert started[0]["agent"] == "quick-neon-xhigh" and started[0]["row"] == ROW
