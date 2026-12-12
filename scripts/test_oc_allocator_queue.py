"""Allocator overlay contracts, entirely offline: engine.sqlite3 is the authority, the mirror comes after the commit."""
import asyncio
import inspect
import json
from types import SimpleNamespace

import pytest

import oc_allocator_queue as queue
import oc_posture as posture
from test_oc_posture import M1, HOUR, f3_ledger, seed_meter, seed_session, seed_calls

CARD_DONE = queue.card_done
P = "[ap:MDQ6N8]"
SECOND = "[ap:ZN65YR]"
THIRD = "[ap:6MU3WV]"


class Mirror:
    """The one-way queue page: an edit after a committed SQLite write, and nothing else."""

    def __init__(self, *, fail=False):
        self.notes, self.fail = [], fail

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def edit_note(self, handle, *args, **kwargs):
        if self.fail:
            raise OSError("Workflowy mirror is offline")
        self.notes.append((handle, kwargs.get("note", args[-1] if args else "")))
        return {"success": True}


def finish(value):
    return asyncio.run(value) if inspect.isawaitable(value) else value


def rows(table="alloc_queue", where="", args=()):
    from engine.store import Store
    try:
        store = Store.open()
    except Exception:
        return []
    try:
        return [dict(row) for row in store.read(f"SELECT * FROM {table} {where}", args)]
    except Exception:
        return []
    finally:
        store.close()


def seed(*programs, **overrides):
    """One committed queue row per program, exactly as the typed writer stores it."""
    from engine.alloc import Allocator
    from engine.store import Store
    store = Store.open()
    try:
        writer = Allocator(store)
        for program in programs or (P,):
            row = {"queue_key": program, "program": program, "words": "seat allocator", "class": "important",
                   "care": "flexible", "source": "dan", **overrides.get(program, {})}
            writer.create_queue_entry(row=row, updated_by="fixture")
    finally:
        store.close()


def seed_spike(spike_id="spike-1", **values):
    from engine.alloc import Allocator
    from engine.store import Store
    store = Store.open()
    try:
        Allocator(store).create_spike(row={"spike_id": spike_id, "label": "scratch spike",
                                           "starts_at": values.pop("starts_at", M1),
                                           "release_by": values.pop("release_by", M1 + 24 * HOUR),
                                           "pace": values.pop("pace", .3), "updated_by": "fixture",
                                           **values}, programs=values.pop("programs", [P]), updated_by="fixture")
    finally:
        store.close()


def run(*argv):
    return queue.main(["--page", "[ap:SCRTCH]", *argv])


@pytest.fixture
def mirror(monkeypatch):
    client = Mirror()
    monkeypatch.setattr(queue, "WorkflowyHTTP", lambda: client)
    return client


def test_a_queue_edit_commits_sqlite_and_then_publishes_the_mirror(mirror, capsys):
    seed(P)
    assert run("set", P, "--note", 'Dan, 334: "Speed."', "--class", "critical") == 0
    row = rows()[0]
    assert row["note"] == 'Dan, 334: "Speed."' and row["class"] == "critical" and row["version"] == 2
    assert mirror.notes and mirror.notes[0][0] == "[ap:SCRTCH]"
    assert "committed in engine.sqlite3" in capsys.readouterr().out


def test_a_mirror_failure_keeps_the_committed_row_and_warns(monkeypatch, capsys):
    seed(P)
    monkeypatch.setattr(queue, "WorkflowyHTTP", lambda: Mirror(fail=True))
    assert run("set", P, "--care", "open") == 0
    assert rows()[0]["care"] == "open"
    assert "not mirrored" in capsys.readouterr().err


def test_a_stale_version_writes_nothing(tmp_path):
    from engine.alloc import Allocator, ConflictError
    from engine.store import Store
    seed(P)
    store = Store.open()
    try:
        with pytest.raises(ConflictError, match="stale version"):
            Allocator(store).set_queue_entry(queue_key=P, row={"care": "open"}, expected_version=99,
                                             updated_by="fixture")
    finally:
        store.close()
    assert rows()[0]["care"] == "flexible" and rows()[0]["version"] == 1


def test_add_defaults_move_remove_and_an_empty_engine(mirror):
    seed(P, SECOND)
    assert run("add", "[ap:NEWONE]", "--words", "new one") == 0
    added = next(row for row in rows() if row["program"] == "[ap:NEWONE]")
    assert (added["class"], added["care"]) == ("important", "flexible")
    assert run("move", "[ap:NEWONE]", "--before", P) == 0
    ordered = [row["program"] for row in rows("alloc_queue", "ORDER BY sort_order, queue_key")]
    assert ordered[0] == "[ap:NEWONE]"
    assert run("remove", "[ap:NEWONE]") == 0
    assert not [row for row in rows() if row["program"] == "[ap:NEWONE]"]


def test_a_hold_defaults_to_resume_stamps_and_a_lift_leaves_it(mirror, monkeypatch):
    monkeypatch.setattr(queue.time, "time", lambda: M1)
    seed(P)
    assert run("hold", P, "--why", "Dan: wait") == 0
    hold = rows("alloc_holds")[0]
    assert (hold["release_kind"], hold["held_at"], hold["state"]) == ("resume", M1, "active")
    monkeypatch.setattr(queue.time, "time", lambda: M1 + 1)
    assert run("set", P, "--release", "dan") == 0
    holds = rows("alloc_holds", "ORDER BY held_at")
    assert [row["release_kind"] for row in holds] == ["resume", "manual"]
    assert [row["state"] for row in holds] == ["lifted", "active"]
    assert run("normalize") == 0
    assert rows("alloc_holds", "WHERE state='active'")[0]["release_kind"] == "manual"
    assert run("lift", P, "--why", "Dan: go") == 0
    assert rows("alloc_holds", "WHERE state='active'") == []


def test_a_spike_add_keeps_its_typed_values_and_remove_expires_it(mirror, capsys):
    seed(P)
    assert run("spike", "add", "--for", "[ap:NEWONE]", "--from", "2026-11-28 01:00 UTC",
               "--pace", "0.3", "--release-by", "2026-11-29 01:00 UTC", "--why", "Dan: tomorrow") == 0
    spike = rows("alloc_spikes")[0]
    assert spike["pace"] == 0.3 and spike["note"] == "Dan: tomorrow"
    assert rows("alloc_spike_programs")[0]["program"] == "[ap:NEWONE]"
    capsys.readouterr()
    writes = len(mirror.notes)
    assert run("show", "--json") == 0
    assert json.loads(capsys.readouterr().out)["spikes"]
    assert len(mirror.notes) == writes          # a read publishes nothing
    assert run("spike", "remove", "1") == 0
    assert rows("alloc_spikes")[0]["state"] == "expired"


@pytest.mark.parametrize("release,lifted", [("resume", True), ("dan", False), ("at 2026-11-20 00:00 UTC", False)])
def test_resume_lifts_only_resume_releases_and_keep_hold_wins(mirror, monkeypatch, release, lifted):
    seed(P)
    monkeypatch.setattr(queue.time, "time", lambda: M1)
    assert run("hold", P, "--why", "Dan: wait", "--release", release) == 0
    held = rows("alloc_holds", "WHERE state='active'")
    if release.startswith("at "):
        assert held[0]["release_kind"] == "at" and held[0]["release_at"] == posture.parse_moment(
            "2026-11-20 00:00 UTC")
    finish(queue.lifecycle(Mirror(), P, SimpleNamespace(keep_hold=True), resume=True, page="[ap:SCRTCH]"))
    assert rows("alloc_holds", "WHERE state='active'")
    finish(queue.lifecycle(Mirror(), P, resume=True, page="[ap:SCRTCH]"))
    assert bool(rows("alloc_holds", "WHERE state='active'")) != lifted


def test_keep_hold_redates_a_resume_hold_after_the_card_stamp(mirror, monkeypatch, capsys):
    seed(P)
    monkeypatch.setattr(queue.time, "time", lambda: M1)
    assert run("hold", P, "--why", "Dan: wait") == 0
    stamped = M1 + 120.25          # the card's resume stamp, made just before the queue event
    monkeypatch.setattr(queue.time, "time", lambda: stamped + 0.5)
    finish(queue.lifecycle(Mirror(), P, SimpleNamespace(keep_hold=True), resume=True,
                           fact="steer to cc-x", page="[ap:SCRTCH]"))
    held = rows("alloc_holds", "WHERE state='active'")[0]
    assert held["release_kind"] == "resume" and held["held_at"] >= stamped
    assert "kept on resume: held_at re-dated" in capsys.readouterr().out
    entry = {"held": True, "release_kind": "resume", "held_at": held["held_at"]}
    assert posture.hold_release(entry, {"resumed_at": stamped}, set(), stamped + 60)[0] is False
    assert posture.hold_release(entry, {"resumed_at": stamped + 5}, set(), stamped + 60)[0] is True


def test_hold_release_compares_whole_seconds():
    held = {"held": True, "release_kind": "resume", "held_at": M1}
    assert posture.hold_release(held, {"resumed_at": M1 + 0.9}, set(), M1 + 60)[0] is False
    assert posture.hold_release(held, {"resumed_at": M1 + 1.0}, set(), M1 + 60)[0] is True


def test_check_pages_all_recorded_rules_and_does_not_edit():
    class Steers:
        async def call(self, family, verb, params):
            assert verb == "search" and params["name_filter"] == "*📨 Steer*"
            return ("Dan rules: go (relayed by Manager-Session-333)\nnext_offset: 200" if params["offset"] == 0
                    else "Dan rules: keep going (relayed by Manager-Session-334)\nnext_offset: null")
    found = asyncio.run(queue.check(Steers(), [{"program": "[ap:NEWONE]", "note": "Dan, 333: wait"}]))
    assert len(found) == 1 and "session 334" in found[0]


def test_the_conductor_fence_answers_five_before_any_store_or_client(monkeypatch):
    import conductor_fence
    seed(P)
    before = rows()
    monkeypatch.setattr(conductor_fence, "conductor_hold_refusal",
                        lambda *a, **kw: "Retired Conductor: the successor holds this program.")
    monkeypatch.setattr(queue, "WorkflowyHTTP", lambda: pytest.fail("no client after a refusal"))
    assert run("set", P, "--class", "background") == 5
    assert rows() == before


def test_posture_uses_busy_evidence_not_registry_group_and_dormant_done_skips_drift(tmp_path):
    conn = f3_ledger(tmp_path / "usage.sqlite")
    view = {"[ap:ZN65YR]": {"group": "running", "in_flight": 0},
            "[ap:BUSY01]": {"group": "finished", "in_flight": 0, "kind": "quick",
                            "busy_sessions": ["cc-observed-busy"]}}
    cards = {"[ap:MDQ6N8]": {"kind": "full", "result": {"state": "done", "at": M1 - HOUR}},
             "[ap:6MU3WV]": {"kind": "full", "result": {"state": "done", "at": M1 - HOUR}}}
    report = posture.build_posture(conn, now=M1, replay=False, queue=posture_overlay(),
                                   queue_source="scratch", queue_error=None, view=view, view_error=None, cards=cards)
    rows_by = {p["program"]: p for p in report["programs"]}
    assert not rows_by["[ap:ZN65YR]"]["running"]
    assert rows_by["[ap:BUSY01]"]["governed"] and rows_by["[ap:BUSY01]"]["governance"] == "governed at defaults"
    assert rows_by["[ap:BUSY01]"]["rank"] > max(e["rank"] for e in report["programs"] if e["listed"])
    assert rows_by["[ap:6MU3WV]"]["dormant"] and not any("6MU3WV" in line for line in report["drift"])
    assert rows_by["[ap:MDQ6N8]"]["running"]  # calls still in the 15-minute live window
    conn.close()


@pytest.mark.parametrize("done", [False, True])
def test_stale_group_and_in_flight_count_without_observed_busy_are_not_running(tmp_path, done):
    import usage_db_store
    conn = usage_db_store.connect(tmp_path / "usage.sqlite")
    handle = "[ap:STALE1]"
    view = {handle: {"group": "running", "in_flight": 11, "kind": "full", "busy_sessions": []}}
    cards = {handle: {"result": {"state": "done", "at": M1 - HOUR}}} if done else {}
    report = posture.build_posture(conn, now=M1, replay=False, queue=None, queue_source="none", queue_error=None,
                                   view=view, view_error=None, cards=cards)
    [row] = report["programs"]
    assert row["last_call"] is None and row["spend"] is None
    assert not row["running"] and not row["governed"] and not report["drift"]
    assert row["dormant"] is done
    assert row["governance"] == ("done, dormant" if done else "not governed")
    assert " · running" not in posture.render(report)
    conn.close()


@pytest.mark.parametrize("seconds_ago,running", [(899, True), (900, True), (901, False)])
def test_only_calls_inside_the_activity_window_count_without_busy_evidence(tmp_path, seconds_ago, running):
    import usage_db_store
    conn = usage_db_store.connect(tmp_path / "usage.sqlite")
    handle = "[ap:CALL01]"
    seed_session(conn, "ses_call", handle, name="⚡ Scratch quick program")
    seed_calls(conn, "ses_call", "openai", "work", [(M1 - seconds_ago, 1)])
    conn.commit()
    report = posture.build_posture(conn, now=M1, replay=False, queue=None, queue_source="none", queue_error=None,
                                   view={handle: {"group": "running", "in_flight": 99, "busy_sessions": []}},
                                   view_error=None)
    [row] = report["programs"]
    assert row["running"] is running and row["governed"] is running
    conn.close()


def test_quiet_drift_uses_the_last_real_call_not_a_recent_view_update(tmp_path):
    import usage_db_store
    conn = usage_db_store.connect(tmp_path / "usage.sqlite")
    handle, last = "[ap:QUIET1]", M1 - 25 * HOUR
    seed_session(conn, "ses_quiet", handle, name="PROGRAM · Scratch quiet program")
    seed_calls(conn, "ses_quiet", "openai", "work", [(last, 1)])
    conn.commit()
    overlay = {"entries": [{"program": handle, "queue_key": handle, "rank": 1, "words": "Scratch quiet program",
                            "class": "important", "care": "flexible", "held": False, "unlined": False,
                            "blockers": [], "blocker_programs": []}], "spikes": [], "warnings": []}
    report = posture.build_posture(conn, now=M1, replay=False, queue=overlay, queue_source="scratch",
                                   queue_error=None, view={handle: {"group": "running", "in_flight": 7,
                                                                   "busy_sessions": [], "updated_at": M1}},
                                   view_error=None)
    [row] = report["programs"]
    assert row["last_call"] == last and not row["running"] and not row["governed"]
    assert any("no calls for 24 h and no hold" in line for line in report["drift"])
    conn.close()


@pytest.mark.parametrize("release,held_at,resumed,met", [
    ("resume", M1 - 1, M1, True), ("resume", M1, M1, False), ("resume", None, M1, False),
    ("resume", "bad", M1, False), ("dan", M1 - 1, M1, False),
    ("sealed [ap:OTHER1]", None, 0, True), ("at 2026-11-18 04:00 UTC", None, 0, True),
])
def test_hold_release_evidence(release, held_at, resumed, met):
    got, why = posture.hold_release({"held": True, "release": release, "held_at": held_at},
                                   {"resumed_at": resumed}, {"[ap:OTHER1]"}, M1)
    assert got is met and why


def test_measured_runaway_names_programs_by_their_actual_last_hour_spend(tmp_path):
    import usage_db_store
    conn = usage_db_store.connect(tmp_path / "usage.sqlite")
    seed_meter(conn, "chatgpt", "work", "weekly",
               [(M1 - 6 * HOUR, 10), (M1 - HOUR, 10), (M1, 20)], resets=M1 + 30 * HOUR)
    for handle, usd in (("[ap:SMALL1]", 1), ("[ap:HEAVY1]", 20)):
        seed_session(conn, handle, handle, name="⚡ Quick work")
        seed_calls(conn, handle, "openai", "work", [(M1 - 60, usd)])
    conn.commit()
    report = posture.build_posture(conn, now=M1, replay=True, queue=None, queue_source="none", queue_error=None,
                                   view=None, view_error=None)
    assert report["runaways"][0]["contributors"][0]["program"] == "[ap:HEAVY1]"
    assert "Measured runaway:" in posture.render(report)
    conn.close()


def test_card_done_starts_only_the_writer_without_waiting(monkeypatch):
    calls = []
    monkeypatch.setattr(queue.subprocess, "Popen", lambda argv, **kw: calls.append((argv, kw)))
    CARD_DONE("[ap:NEWONE]")
    assert calls[0][0][-3:] == ["allocator_queue", "remove", "[ap:NEWONE]"]
    assert calls[0][1]["start_new_session"] is True


def test_two_spikes_live_side_by_side(mirror):
    seed(P)
    for why in ("Dan: first", "Dan: second"):
        assert run("spike", "add", "--for", P, "--from", "2026-11-28 01:00 UTC",
                   "--pace", "0.3", "--release-by", "2026-11-29 01:00 UTC", "--why", why) == 0
    assert [row["note"] for row in rows("alloc_spikes", "ORDER BY starts_at, spike_id")] == ["Dan: first",
                                                                                              "Dan: second"]
    shown = json.loads(_show_json())
    assert len(shown["spikes"]) == 2


def _show_json():
    import io
    from contextlib import redirect_stdout
    stream = io.StringIO()
    with redirect_stdout(stream):
        assert run("show", "--json") == 0
    return stream.getvalue()


def test_full_launch_defaults_warn_but_existing_note_does_not(mirror, capsys):
    finish(queue.lifecycle(Mirror(), "[ap:NEWONE]", ensure=True, words="new full", page="[ap:SCRTCH]"))
    assert rows("alloc_queue", "WHERE program='[ap:NEWONE]'")[0]["words"] == "new full"
    assert 'allocator_queue set "[ap:NEWONE]" --note-file -' in capsys.readouterr().err
    args = SimpleNamespace(queue_note="Dan, 334: speed")
    finish(queue.lifecycle(Mirror(), "[ap:NEWONE]", args, ensure=True, page="[ap:SCRTCH]"))
    capsys.readouterr()
    finish(queue.lifecycle(Mirror(), "[ap:NEWONE]", ensure=True, page="[ap:SCRTCH]"))
    assert "no queue note" not in capsys.readouterr().err


def test_absent_quick_entry_stays_absent_until_explicit_words_arrive(mirror):
    finish(queue.lifecycle(Mirror(), "[ap:NEWONE]", resume=True, page="[ap:SCRTCH]"))
    assert not rows("alloc_queue", "WHERE program='[ap:NEWONE]'")
    finish(queue.lifecycle(Mirror(), "[ap:NEWONE]", SimpleNamespace(queue_note="Scratch words"),
                           page="[ap:SCRTCH]"))
    assert rows("alloc_queue", "WHERE program='[ap:NEWONE]'")[0]["note"] == "Scratch words"


def posture_overlay():
    """The committed queue the posture reads: the scratch fixture's three programs and no spike."""
    return {"entries": [
        {"program": P, "queue_key": P, "rank": 1, "words": "seat allocator", "class": "critical",
         "care": "flexible", "held": False, "unlined": False, "blockers": [], "blocker_programs": []},
        {"program": SECOND, "queue_key": SECOND, "rank": 2, "words": "unified archiving", "class": "important",
         "care": "open", "held": True, "hold": "halted for Claude quota by Dan's ruling in 301", "held_at": M1 - 3600,
         "release_kind": "resume", "blockers": [], "blocker_programs": [], "release": "resume"},
        {"program": THIRD, "queue_key": THIRD, "rank": 3, "words": "conversation view", "class": "important",
         "care": "flexible", "held": True, "hold": "until the new allocator is live (Dan, 305)", "held_at": M1 - 3600,
         "release_kind": "resume", "blockers": [], "blocker_programs": [], "release": "resume",
         "note": "The Manager App's owner under its code freeze."},
    ], "spikes": [], "warnings": []}


def quiet_overlay(extra=None):
    """The same queue with a quiet program that has spent nothing, in place of the third entry."""
    rows_ = [row for row in posture_overlay()["entries"] if row["program"] != THIRD]
    rows_.append({"program": "[ap:QUIET1]", "queue_key": "[ap:QUIET1]", "rank": 3, "words": "quiet one",
                  "class": "important", "care": "flexible", "held": False, "unlined": False,
                  "blockers": [], "blocker_programs": []})
    rows_.extend(extra or [])
    return {"entries": rows_, "spikes": [], "warnings": []}


def test_quiet_drift_skips_waiting_cards_fresh_resumes_and_dormant_done(tmp_path):
    conn = f3_ledger(tmp_path / "usage.sqlite")
    cards = {"[ap:MDQ6N8]": {"resumed_at": M1 - 60},
             "[ap:ZN65YR]": {"result": {"state": "halted", "at": M1 - 2 * HOUR}},
             "[ap:6MU3WV]": {"result": {"state": "done", "at": M1 - 2 * HOUR}}}
    overlay = posture_overlay()
    for entry in overlay["entries"]:
        entry["held"] = False
    report = posture.build_posture(conn, now=M1 + 25 * HOUR, replay=False, queue=overlay, queue_source="scratch",
                                   queue_error=None, view=None, view_error=None,
                                   cards={k: {**v, "resumed_at": M1 + 25 * HOUR - 60} if k == "[ap:MDQ6N8]" else v
                                          for k, v in cards.items()})
    assert not report["drift"]
    conn.close()


def test_quiet_drift_skips_an_unlined_entry_but_not_an_ordinary_one(tmp_path):
    conn = f3_ledger(tmp_path / "usage.sqlite")
    overlay = quiet_overlay([{"program": "[ap:UNLIN1]", "queue_key": "[ap:UNLIN1]", "rank": 4,
                              "words": "on Dan's terms", "class": "important", "care": "flexible",
                              "held": False, "unlined": True, "blockers": [], "blocker_programs": []},
                             {"program": THIRD, "queue_key": THIRD, "rank": 5, "words": "conversation view",
                              "class": "important", "care": "flexible", "held": False, "unlined": False,
                              "blockers": [], "blocker_programs": []}])
    report = posture.build_posture(conn, now=M1 + 25 * HOUR, replay=False, queue=overlay,
                                   queue_source="scratch", queue_error=None, view=None, view_error=None, cards={})
    assert not any("[ap:UNLIN1]" in line for line in report["drift"])
    assert any("quiet one [ap:QUIET1]: no calls for 24 h and no hold" in line for line in report["drift"])
    unlined = next(p for p in report["programs"] if p["program"] == "[ap:UNLIN1]")
    assert unlined["governance"] == "not governed"
    conn.close()


def test_show_default_is_one_line_per_program_and_one_program_or_verbose_keeps_the_full_row(mirror, capsys):
    long_note = "Dan, 338: " + ("long standing instruction about seats " * 8)
    seed(P)
    assert run("set", P, "--note", long_note, "--class", "critical") == 0
    seed_spike()
    capsys.readouterr()

    assert run("show") == 0
    compact = capsys.readouterr().out
    assert "Allocator queue (1 entries" in compact
    assert f"{P} critical/flexible · active · note — seat allocator" in compact
    assert "Spikes (1):" in compact and "spike 1:" in compact
    assert long_note not in compact

    assert run("show", P) == 0
    single = capsys.readouterr().out
    assert long_note in single and "words:" in single

    assert run("show", "[ap:NOSUCH]") == 0
    assert "No allocator_queue entry for [ap:NOSUCH]" in capsys.readouterr().out

    assert run("show", "--verbose") == 0
    verbose = capsys.readouterr().out
    assert long_note in verbose and "spike 1:" in verbose

    assert run("show", "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert len(data["entries"]) == 1 and data["entries"][0]["note"] == long_note
