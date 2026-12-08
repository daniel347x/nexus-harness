"""Allocator overlay contracts, entirely offline; live smoke tests use a scratch Anchor Point."""
import asyncio
import json
from types import SimpleNamespace

import pytest

import oc_allocator_queue as queue
import oc_posture as posture
from test_oc_posture import QUEUE, M1, HOUR, f3_ledger, seed_meter, seed_session, seed_calls

CARD_DONE = queue.card_done


class Page:
    def __init__(self, note=QUEUE):
        self.note, self.edits, self.conflicts, self.reads = note, [], 0, 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    async def read_note(self, handle):
        assert handle == "[ap:SCRTCH]"
        self.reads += 1
        return "Scratch queue", self.note

    async def call(self, family, verb, params):
        assert family == "node"
        self.edits.append(params)
        if verb == "append_note":
            self.note += params["text"]
        else:
            assert verb == "edit" and params["node_handle"] == "[ap:SCRTCH]"
            if self.conflicts:
                self.conflicts -= 1
                self.note = self.note.replace("seat allocator", "seat allocator, hand edit")
                return json.dumps({"success": True, "no_op": True, "note_changed": False,
                                   "edits_requested": 1, "edits_applied": 0, "edits_noop": 1,
                                   "edit_results": [{"ordinal": 1, "matched": False}]})
            assert self.note.count(params["note_search"]) == 1
            self.note = self.note.replace(params["note_search"], params["note_replace"], 1)
        return json.dumps({"success": True, "changed": True})


def run(page, *argv):
    args = queue.parser().parse_args(["--page", "[ap:SCRTCH]", *argv])
    return asyncio.run(queue.run(args))


@pytest.fixture
def page(monkeypatch):
    page = Page()
    monkeypatch.setattr(queue, "WorkflowyHTTP", lambda: page)
    return page


def entry(page, handle="[ap:MDQ6N8]"):
    return next(e for e in posture.parse_queue(page.note)["entries"] if e["program"] == handle)


def test_entry_edits_preserve_header_other_entries_comments_and_unknown_fields(page):
    page.note = page.note.replace("    class: critical", "    extra: retained\n    class: critical")
    original = page.note
    assert run(page, "set", "[ap:MDQ6N8]", "--note", 'Dan, 334: "Speed."') == 0
    assert page.note.startswith(original[:original.index("  - program:")])
    assert page.note[page.note.index('  - program: "[ap:ZN65YR]"'):] == original[original.index('  - program: "[ap:ZN65YR]"'):]
    assert "    extra: retained" in page.note and entry(page)["note"] == 'Dan, 334: "Speed."'
    assert "ZN65YR" not in page.edits[0]["note_search"]


def test_one_conflict_is_re_read_once_and_keeps_the_hand_edit(page):
    page.conflicts = 1
    asyncio.run(queue.edit(page, "[ap:MDQ6N8]", {"care": "open"}, page="[ap:SCRTCH]"))
    assert len(page.edits) == 2 and page.reads == 2
    assert entry(page)["words"] == "seat allocator, hand edit"
    assert entry(page)["care"] == "open"


def test_second_conflict_warns_without_retrying_again(page, capsys):
    page.conflicts = 2
    assert not asyncio.run(queue.edit(page, "[ap:MDQ6N8]", {"care": "open"}, page="[ap:SCRTCH]"))
    assert len(page.edits) == 2 and "not changed" in capsys.readouterr().err


def test_add_defaults_move_remove_and_empty_list(page):
    run(page, "add", "[ap:NEWONE]", "--words", "new one")
    assert entry(page, "[ap:NEWONE]")["class"] == "important"
    run(page, "move", "[ap:NEWONE]", "--before", "[ap:MDQ6N8]")
    assert posture.parse_queue(page.note)["entries"][0]["program"] == "[ap:NEWONE]"
    run(page, "remove", "[ap:NEWONE]")
    page.note = "Header\n```yaml\nallocator_queue: []\n```\n"
    run(page, "add", "[ap:NEWONE]")
    assert entry(page, "[ap:NEWONE]")["care"] == "flexible"


def test_holds_default_resume_reset_stamp_and_normalization_does_not_date_old_holds(page, monkeypatch):
    monkeypatch.setattr(queue.time, "time", lambda: M1)
    run(page, "hold", "[ap:MDQ6N8]", "--why", "Dan: wait")
    assert entry(page)["release"] == "resume" and posture.parse_moment(entry(page)["held_at"]) == M1
    monkeypatch.setattr(queue.time, "time", lambda: M1 + 1)
    run(page, "set", "[ap:MDQ6N8]", "--release", "dan")
    assert posture.parse_moment(entry(page)["held_at"]) == M1 + 1
    run(page, "normalize")
    assert entry(page, "[ap:ZN65YR]")["hold"].startswith("halted for Claude quota")
    assert "held_at" not in entry(page, "[ap:ZN65YR]")
    run(page, "lift", "[ap:MDQ6N8]", "--why", "Dan: go")
    assert not entry(page)["held"]


def test_spikes_and_read_only_commands(page, capsys):
    run(page, "spike", "add", "--for", "[ap:NEWONE]", "--from", "2026-11-28 01:00 UTC",
        "--pace", "0.3", "--release-by", "2026-11-29 01:00 UTC", "--why", "Dan: tomorrow")
    assert posture.parse_queue(page.note)["spikes"][0]["pace"] == 0.3
    capsys.readouterr()
    writes = len(page.edits)
    run(page, "show", "--json")
    assert json.loads(capsys.readouterr().out)["spikes"]
    assert len(page.edits) == writes
    run(page, "spike", "remove", "1")
    assert not posture.parse_queue(page.note)["spikes"]


@pytest.mark.parametrize("release,lifted", [("resume", True), ("dan", False), ("at 2026-11-20 00:00 UTC", False)])
def test_resume_lifts_only_resume_releases_and_keep_hold_wins(page, release, lifted):
    run(page, "hold", "[ap:MDQ6N8]", "--why", "Dan: wait", "--release", release)
    asyncio.run(queue.lifecycle(page, "[ap:MDQ6N8]", SimpleNamespace(keep_hold=True),
                                resume=True, page="[ap:SCRTCH]"))
    assert entry(page)["held"]
    asyncio.run(queue.lifecycle(page, "[ap:MDQ6N8]", resume=True, page="[ap:SCRTCH]"))
    assert entry(page)["held"] != lifted


def test_keep_hold_redates_a_resume_hold_after_the_card_stamp(page, monkeypatch, capsys):
    monkeypatch.setattr(queue.time, "time", lambda: M1)
    run(page, "hold", "[ap:MDQ6N8]", "--why", "Dan: wait")
    stamped = M1 + 120.25  # the card's resume stamp, made just before the queue event
    monkeypatch.setattr(queue.time, "time", lambda: stamped + 0.5)
    asyncio.run(queue.lifecycle(page, "[ap:MDQ6N8]", SimpleNamespace(keep_hold=True), resume=True,
                                fact="steer to cc-x", page="[ap:SCRTCH]"))
    kept = entry(page)
    assert kept["held"] and kept["release"] == "resume" and posture.parse_moment(kept["held_at"]) >= stamped
    assert "kept on resume: held_at re-dated" in capsys.readouterr().out
    assert posture.hold_release(kept, {"resumed_at": stamped}, set(), stamped + 60)[0] is False
    assert posture.hold_release(kept, {"resumed_at": stamped + 5}, set(), stamped + 60)[0] is True


def test_hold_release_compares_whole_seconds():
    held = {"held": True, "release": "resume", "held_at": "2026-11-18T05:00:19Z"}  # M1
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


def test_posture_uses_busy_evidence_not_registry_group_and_dormant_done_skips_drift(tmp_path):
    conn = f3_ledger(tmp_path / "usage.sqlite")
    view = {"[ap:ZN65YR]": {"group": "running", "in_flight": 0},
            "[ap:BUSY01]": {"group": "finished", "in_flight": 0, "kind": "quick",
                            "busy_sessions": ["cc-observed-busy"]}}
    cards = {"[ap:MDQ6N8]": {"kind": "full", "result": {"state": "done", "at": M1 - HOUR}},
             "[ap:6MU3WV]": {"kind": "full", "result": {"state": "done", "at": M1 - HOUR}}}
    report = posture.build_posture(conn, now=M1, replay=False, queue=posture.parse_queue(QUEUE),
                                   queue_source="scratch", queue_error=None, view=view, view_error=None, cards=cards)
    rows = {p["program"]: p for p in report["programs"]}
    assert not rows["[ap:ZN65YR]"]["running"]
    assert rows["[ap:BUSY01]"]["governed"] and rows["[ap:BUSY01]"]["governance"] == "governed at defaults"
    assert rows["[ap:BUSY01]"]["rank"] > max(e["rank"] for e in report["programs"] if e["listed"])
    assert rows["[ap:6MU3WV]"]["dormant"] and not any("6MU3WV" in line for line in report["drift"])
    assert rows["[ap:MDQ6N8]"]["running"]  # calls still in the 15-minute live window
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
    overlay = posture.parse_queue('```yaml\nallocator_queue:\n  - program: "[ap:QUIET1]"\n'
                                  '    words: Scratch quiet program\n```')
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


def test_odd_entries_and_flow_mapping_are_preserved_while_known_fields_change(page):
    page.note = ('Prose stays.\n```yaml\nallocator_queue:\n  - unexpected\n'
                 '  - {program: "[ap:NEWONE]", words: flow, extra: kept}\n```\n')
    run(page, "set", "[ap:NEWONE]", "--care", "open")
    assert entry(page, "[ap:NEWONE]")["care"] == "open"
    assert "  - unexpected\n" in page.note and entry(page, "[ap:NEWONE]")["extra"] == "kept"


def test_second_spike_appends_instead_of_replacing_the_first(page):
    for why in ("Dan: first", "Dan: second"):
        run(page, "spike", "add", "--for", "[ap:NEWONE]", "--from", "2026-11-28 01:00 UTC",
            "--pace", "0.3", "--release-by", "2026-11-29 01:00 UTC", "--why", why)
    assert [s["why"] for s in posture.parse_queue(page.note)["spikes"]] == ["Dan: first", "Dan: second"]


@pytest.mark.parametrize("body", [
    'allocator_queue: [{program: "[ap:NEWONE]", words: original}]\n',
    'allocator_queue:\n  - program: "[ap:NEWONE]"\n    words: original\n',
])
def test_inline_or_bare_yaml_is_not_a_refusal_or_a_page_rewrite(page, body):
    page.note = body
    run(page, "set", "[ap:NEWONE]", "--care", "open")
    run(page, "add", "[ap:OTHER1]", "--words", "other")
    assert entry(page, "[ap:NEWONE]")["care"] == "open"
    assert len(posture.parse_queue(page.note)["entries"]) == 2
    run(page, "remove", "[ap:NEWONE]")
    assert [e["program"] for e in posture.parse_queue(page.note)["entries"]] == ["[ap:OTHER1]"]


def test_full_launch_defaults_warn_but_existing_note_does_not(page, capsys):
    asyncio.run(queue.lifecycle(page, "[ap:NEWONE]", ensure=True, words="new full", page="[ap:SCRTCH]"))
    assert entry(page, "[ap:NEWONE]")["words"] == "new full"
    assert 'allocator_queue set "[ap:NEWONE]" --note-file -' in capsys.readouterr().err
    args = SimpleNamespace(queue_note="Dan, 334: speed")
    asyncio.run(queue.lifecycle(page, "[ap:NEWONE]", args, ensure=True, page="[ap:SCRTCH]"))
    capsys.readouterr()
    asyncio.run(queue.lifecycle(page, "[ap:NEWONE]", ensure=True, page="[ap:SCRTCH]"))
    assert "no queue note" not in capsys.readouterr().err


def test_absent_quick_entry_stays_absent_until_explicit_words_arrive(page):
    asyncio.run(queue.lifecycle(page, "[ap:NEWONE]", resume=True, page="[ap:SCRTCH]"))
    assert not page.edits
    asyncio.run(queue.lifecycle(page, "[ap:NEWONE]", SimpleNamespace(queue_note="Scratch words"),
                                page="[ap:SCRTCH]"))
    assert entry(page, "[ap:NEWONE]")["note"] == "Scratch words"


def test_quiet_drift_skips_waiting_cards_fresh_resumes_and_dormant_done(tmp_path):
    conn = f3_ledger(tmp_path / "usage.sqlite")
    cards = {"[ap:MDQ6N8]": {"resumed_at": M1 - 60},
             "[ap:ZN65YR]": {"result": {"state": "halted", "at": M1 - 2 * HOUR}},
             "[ap:6MU3WV]": {"result": {"state": "done", "at": M1 - 2 * HOUR}}}
    overlay = posture.parse_queue(QUEUE)
    for e in overlay["entries"]:
        e["held"] = False
    report = posture.build_posture(conn, now=M1 + 25 * HOUR, replay=False, queue=overlay, queue_source="scratch",
                                   queue_error=None, view=None, view_error=None,
                                   cards={k: {**v, "resumed_at": M1 + 25 * HOUR - 60} if k == "[ap:MDQ6N8]" else v
                                          for k, v in cards.items()})
    assert not report["drift"]
    conn.close()


def test_quiet_drift_skips_an_unlined_entry_but_not_an_ordinary_one(tmp_path):
    conn = f3_ledger(tmp_path / "usage.sqlite")
    body = QUEUE.replace('  - program: "[ap:6MU3WV]"',
                         '  - program: "[ap:UNLIN1]"\n    words: on Dan\'s terms\n    unlined: true\n'
                         '  - program: "[ap:QUIET1]"\n    words: quiet one\n'
                         '  - program: "[ap:6MU3WV]"')
    report = posture.build_posture(conn, now=M1 + 25 * HOUR, replay=False, queue=posture.parse_queue(body),
                                   queue_source="scratch", queue_error=None, view=None, view_error=None, cards={})
    assert not any("[ap:UNLIN1]" in line for line in report["drift"])
    assert any("quiet one [ap:QUIET1]: no calls for 24 h and no hold" in line for line in report["drift"])
    unlined = next(p for p in report["programs"] if p["program"] == "[ap:UNLIN1]")
    assert unlined["governance"] == "not governed"
    conn.close()


def test_show_default_is_one_line_per_program_and_single_program_or_verbose_keeps_full_yaml(page, capsys):
    long_note = "Dan, 338: " + ("long standing instruction about seats " * 8)
    run(page, "set", "[ap:MDQ6N8]", "--note", long_note)
    run(page, "spike", "add", "--for", "[ap:MDQ6N8]", "--from", "2026-11-28 01:00 UTC",
        "--pace", "0.3", "--release-by", "2026-11-29 01:00 UTC", "--why", "Dan: tomorrow")
    capsys.readouterr()

    assert run(page, "show") == 0
    compact = capsys.readouterr().out
    assert "Allocator queue (3 entries" in compact
    assert "[ap:MDQ6N8] critical/flexible · active · note — seat allocator" in compact
    assert "[ap:ZN65YR] important/open · held (resume: halted for Claude quota" in compact
    assert "[ap:6MU3WV] important/flexible · held (resume: until the new allocator" in compact
    assert "Spikes (1):" in compact and "spike 1: for [ap:MDQ6N8]" in compact
    assert long_note not in compact

    assert run(page, "show", "[ap:MDQ6N8]") == 0
    single = capsys.readouterr().out
    assert long_note in single and "[ap:ZN65YR]" not in single

    assert run(page, "show", "[ap:NOSUCH]") == 0
    assert "No allocator_queue entry for [ap:NOSUCH]" in capsys.readouterr().out

    assert run(page, "show", "--verbose") == 0
    verbose = capsys.readouterr().out
    assert long_note in verbose and "spike 1:" in verbose and "[ap:6MU3WV]" in verbose

    assert run(page, "show", "--json") == 0
    data = json.loads(capsys.readouterr().out)
    assert len(data["entries"]) == 3 and data["entries"][0]["note"] == long_note
