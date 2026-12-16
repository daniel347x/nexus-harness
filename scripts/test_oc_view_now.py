"""The NOW view: window, grouping by live status and 📇 card, compact lines, verbose blocks and the CLI routing."""
from __future__ import annotations

import asyncio
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_view
import oc_view_now as N

NOW = 1_800_000_000_000
HOUR = 3_600_000


def session(sid, title, updated, parent=None, *, program=None, conductor_n=None, manager_session=None, **md):
    if program is not None:
        md["program"] = program
    if conductor_n is not None:
        md["conductor_n"] = conductor_n
    if manager_session is not None:
        md["manager_session"] = manager_session
    return {"id": sid, "title": title, "parentID": parent, "agent": "conductor" if not parent else "worker",
            "metadata": md or None, "time": {"created": updated - HOUR, "updated": updated}}


def card(result_state=None, owed=(), title="T"):
    c = {"title": title, "kind": "full", "purpose": {"at": 1, "by": "M", "text": "Purpose text."}}
    if result_state:
        c["result"] = {"at": 2, "by": "C", "state": result_state, "text": "Result text."}
    c["owed"] = {"at": 2, "by": "C", "items": list(owed)}
    return c


class Cards:
    def __init__(self, cards):
        self.cards = cards

    def load(self, core):
        return self.cards.get(core)


def test_verbose_card_progress_is_printed_after_purpose():
    current = card("running")
    current["progress"] = {"text": "~40% · Leg 3 of 5", "at": 3.125, "by": "Conductor -001"}
    lines = N._card_lines(current)
    text = "\n".join(lines)
    assert text.index("📇 Purpose") < text.index("📇 Progress") < text.index("📇 Result")
    assert "📇 Progress · " in text and "Conductor -001" in text and "   ~40% · Leg 3 of 5" in text


def test_verbose_card_prints_reports_between_result_and_owed():
    current = card("done", owed=["Dan: look"])
    current["reports"] = {"at": 3, "by": "oc.sh html", "items": [
        {"id": "RPT002", "name": "The design", "address": "https://h.example.ts.net:8505/r/RPT002/"},
        {"id": "RPT001", "name": "Who writes", "since": "18:02"},
        {"text": "a line Dan edited"}, {"earlier": 3}]}
    text = "\n".join(N._card_lines(current))
    assert text.index("📇 Result") < text.index("📇 Reports · ") < text.index("📇 Owed")
    assert ("   - The design · [ap:RPT002] · https://h.example.ts.net:8505/r/RPT002/\n"
            "   - Who writes · [ap:RPT001] · being written since 18:02\n"
            "   - a line Dan edited\n"
            "   - +3 earlier, tagged #prog-html under this program\n📇 Owed") in text


@pytest.fixture
def migrated_records():
    """ProgramCards reads and writes its local sections on the engine store and fails closed before W4-B's cutover
    gate: this test's own store (conftest's private one) is schema-applied and marked migrated, as the keeper's is."""
    from engine.prog import ProgRecords, ensure
    from engine.store import Store
    with Store.open(create=True) as store:
        ensure(store)
        ProgRecords(store).mark_migrated(at=NOW / 1000 - 1000)


@pytest.mark.parametrize("legacy", ["~98% · report remains", "100% · done"])
def test_old_finished_card_reaches_both_view_readers_as_done_without_a_write(tmp_path, legacy, migrated_records):
    from test_program_cards import CORE, store
    current = card("done")
    current.update(core=CORE, progress={"text": legacy, "at": 2 if legacy == "100% · done" else 1, "by": "C"})
    cards = store(tmp_path)
    cards._save(current)
    path = cards._path(CORE)
    before = path.read_bytes()
    shown = cards.load(CORE)
    assert "   100% · done — Result text." in N._card_lines(shown)
    assert "~98%" not in "\n".join(N._card_lines(shown))
    assert N.card_wire(shown)["progress"] == {"text": "100% · done — Result text.",
                                              "at": N.wire_time(2, seconds=True), "by": "C"}
    assert path.read_bytes() == before
    resumed = cards.resume(CORE, at=3)
    assert "   " + legacy in N._card_lines(resumed)
    assert N.card_wire(resumed)["progress"]["text"] == legacy


@pytest.fixture
def stores(monkeypatch):
    import oc_pins
    import oc_seal_ledger
    import oc_meta
    from engine.meta import Meta
    from engine.meta.feeds import MemoryHistory
    from fixtures.w1_fixtures import make_meta_store
    monkeypatch.setattr(oc_pins.SessionPins, "all", lambda self: {})
    monkeypatch.setattr(oc_seal_ledger, "read", lambda: {})
    empty = make_meta_store(now=NOW / 1000)
    meta = Meta(empty, feeds={"history": MemoryHistory()}, clock=lambda: NOW / 1000)
    close = empty.close
    monkeypatch.setattr(empty, "close", lambda: None)
    monkeypatch.setattr(oc_meta, "open_meta", lambda **kw: meta)
    yield
    close()


def live(*sids, token="busy", coverage=None, ok=True):
    """Room's running inventory as window_inventory carries it: the live sessions, their display tokens and the
    answer's per-source coverage (the one live verdict every NOW reader trusts)."""
    active = {sid: {"id": sid, "phase": "running"} for sid in sids}
    return {"ok": ok, "active": active, "tokens": {sid: token for sid in sids},
            "coverage": coverage or {"opencode": "ok", "claude": "ok", "antigravity": "ok"},
            "room": None, "notes": []}


def window(sessions, status, liveness=None):
    """A NOW window as window_inventory builds it: Room's live set and each shown row's own token (a hand-built
    window names them here; window_inventory pages them from Room). Without liveness there is no Room answer, so every
    state reads UNKNOWN — never the native status."""
    if liveness:
        tokens = {s["id"]: "idle" for s in sessions if isinstance(s, dict) and s.get("id")}
        tokens.update(liveness.get("tokens") or {})
        liveness = {**liveness, "tokens": tokens}
    return N.Window(sessions, status, True, [], "database", room=liveness or {})


def test_window_spans():
    assert N.window_seconds("48h") == 172800 and N.window_seconds("2d") == 172800
    assert N.window_seconds("90m") == 5400 and N.window_seconds("6") == 21600
    with pytest.raises(ValueError):
        N.window_seconds("soon")


def test_rows_group_running_halted_and_finished_with_owed(stores, monkeypatch):
    monkeypatch.setattr(N, "_program_execution", lambda handles, **kw: {})   # no index here: Room's page decides
    sessions = [session("ses_a1", "[ap:AAAAAA]-003 · PROGRAM · Alpha", NOW - HOUR, program="[ap:AAAAAA]", conductor_n=3),
                session("ses_a2", "[ap:AAAAAA]-003 ▸ worker", NOW - HOUR, parent="ses_a1"),
                session("ses_b1", "[ap:BBBBBB]-007 · PROGRAM · Beta", NOW - 10 * HOUR, program="[ap:BBBBBB]", conductor_n=7),
                session("ses_c1", "[ap:CCCCCC]-001 · PROGRAM · Gamma", NOW - 20 * HOUR, program="[ap:CCCCCC]", conductor_n=1)]
    cards = Cards({"AAAAAA": card(), "BBBBBB": card("halted", ["Dan: rule on X"], "Beta"),
                   "CCCCCC": card("done", ["Dan: reload and try Y"], "Gamma")})
    rows = N.program_rows(window(sessions, {"ses_a2": "busy"}, live("ses_a2")), cards=cards, now_ms=NOW)
    groups = {r.handle: r.group for r in rows}
    assert groups == {"[ap:AAAAAA]": "running", "[ap:BBBBBB]": "needs_you", "[ap:CCCCCC]": "finished"}
    lines = N.render_compact(rows, window(sessions, {"ses_a2": "busy"}, live("ses_a2")), "48h", now_ms=NOW)
    assert lines[0].startswith("NOW · active in the last 48h · 1 running · 1 need you · 1 finished")
    alpha, beta, gamma = (next(l for l in lines if h in l) for h in ("AAAAAA", "BBBBBB", "CCCCCC"))
    assert alpha.startswith("▶") and "C-003 idle" in alpha and "+1 busy" in alpha
    assert beta.startswith("✋") and "halted" in beta and "C-007 idle 10h" in beta and "Dan: rule on X" in beta   # U03
    assert gamma.startswith("✓") and "done" in gamma and "owed: Dan: reload and try Y" in gamma
    assert all("\n" not in line for line in lines)


def test_compact_caps_finished_counts_idle_jobs_and_expands_blocks(stores, monkeypatch):
    monkeypatch.setattr(N, "FINISHED_SHOWN", 2)
    sessions = [session(f"ses_p{i}", f"[ap:P{i}AAAA]-001 · PROGRAM · P{i}", NOW - (i + 1) * HOUR,
                        program=f"[ap:P{i}AAAA]", conductor_n=1) for i in range(4)]
    sessions.append(session("ses_m", "Manager-Session-300 ▸ ⚡ quick fork worker · thing", NOW - HOUR,
                            quick=True, kind="seat", manager_session="300"))
    cards = Cards({f"P{i}AAAA": card("done") for i in range(4)})
    w = window(sessions, {})
    rows = N.program_rows(w, cards=cards, now_ms=NOW)
    lines = N.render_compact(rows, w, "48h", now_ms=NOW)
    assert sum(line.startswith("✓") for line in lines) == 2
    assert any("+2 more finished · --all" in line for line in lines)
    assert not any(line.startswith("More: ") for line in lines)
    expanded = N.render_compact(rows, w, "48h", now_ms=NOW, expanded={"[ap:P0AAAA]": ["BLOCK"]})
    assert "BLOCK" in expanded and not any(line.startswith("✓ [ap:P0AAAA]") for line in expanded)


def assistant(created, text="", tool=None):
    content = ([{"type": "text", "text": text}] if text else [])
    if tool:
        content.append({"type": "tool", "name": tool, "state": {"status": "completed", "input": {"command": "ls"}}})
    return {"type": "assistant", "time": {"created": created}, "content": content}


def test_block_shows_current_texts_tool_and_previous_three(stores, monkeypatch):
    sessions = [session("ses_old", "[ap:AAAAAA]-001 · PROGRAM · Alpha", NOW - 5 * HOUR, program="[ap:AAAAAA]", conductor_n=1),
                session("ses_new", "[ap:AAAAAA]-002 · PROGRAM · Alpha", NOW - HOUR, program="[ap:AAAAAA]", conductor_n=2)]
    created_new = sessions[1]["time"]["created"]
    histories = {
        "ses_new": [assistant(NOW - HOUR + i * 1000, f"current {i}") for i in range(7)]
                   + [assistant(NOW - HOUR + 9000, tool="bash")],
        "ses_old": [assistant(created_new - 50_000 + i * 1000, f"old {i}") for i in range(5)],
    }

    def newest(sid, *, types=("assistant",), limit=N.SCAN):
        return list(reversed(histories[sid]))
    monkeypatch.setattr(N, "newest_messages", newest)
    w = window(sessions, {"ses_new": "busy"}, live("ses_new"))
    row = next(r for r in N.program_rows(w, cards=Cards({"AAAAAA": card()}), now_ms=NOW))
    text = "\n".join(N.program_block(row, w, now_ms=NOW))
    assert "Conductor -002 · ses_new · busy · its newest 5 assistant messages" in text
    assert "current 2" in text and "current 6" in text and "current 1" not in text
    assert "latest tool call" in text and "bash · completed · ls" in text
    assert "Conductor -001 (previous)" in text and "old 2" in text and "old 4" in text and "old 1" not in text
    assert "📇 Purpose" in text


def test_verbose_lines_carry_the_newest_round_and_the_closing_turn_whole(monkeypatch):
    """A round's replies written beside tool calls come with its final reply, past the newest five or last three."""
    def round_of(start, label, steps):
        return ([{"type": "user", "time": {"created": start}, "text": "go"}]
                + [assistant(start + 1000 * (i + 1), f"{label} step {i}", tool="bash") for i in range(steps)]
                + [assistant(start + 1000 * (steps + 1), f"{label} final")])
    successor = NOW - HOUR
    histories = {"ses_new": round_of(successor - 200_000, "older", 2) + round_of(successor + 5000, "current", 7),
                 "ses_old": round_of(successor - 100_000, "earlier", 1) + round_of(successor - 50_000, "closing", 5)}

    def newest(sid, *, types=("assistant",), limit=N.SCAN):
        return [m for m in reversed(histories[sid]) if not types or m["type"] in types][:limit]
    monkeypatch.setattr(N, "newest_messages", newest)
    texts, tool = N.balloon("ses_new")
    assert [N.msg_text(m) for m in texts] == [f"current step {i}" for i in range(7)] + ["current final"]
    assert tool[0]["name"] == "bash"
    texts, final, wakes = N.handoff_texts("ses_old", successor)
    assert [N.msg_text(m) for m in texts] == [f"closing step {i}" for i in range(5)] + ["closing final"]
    assert (final, wakes) == ("closing final", 0)
    histories["ses_old"] = round_of(successor - 100_000, "earlier", 2) + round_of(successor - 50_000, "closing", 0)
    texts, _, _ = N.handoff_texts("ses_old", successor)  # a short closing turn still shows the last three
    assert [N.msg_text(m) for m in texts] == ["earlier step 1", "earlier final", "closing final"]


def paused_meta(monkeypatch, handle="[ap:PROG01]", *, opencode=(), busy=()):
    """The real Meta on in-memory adapters ([ap:2UPBBM] §5.4: never a stubbed answer) holding this program's root with
    Dan's pause block; a program not named here has no root and no pause. W6-Engine-Typed makes ProgRecords.pause the
    one authority once the engine-typed gate is set: the typed pause is written on this fixture's own store, and the
    root's program_pause block is present but never read back. ``opencode``/``busy`` put the program's live OpenCode
    members in the same index, exactly as the keeper's step would reach them."""
    import oc_meta
    from engine.prog import ProgRecords
    from test_engine_meta import C1, PAUSED, QUICK_NOTE, card as claude_card, meta_over, pause_block
    meta = meta_over(roots={handle: {"name": f"{handle} Demo #prog", "note": QUICK_NOTE + pause_block()}},
                     claude=[claude_card(C1, program=handle, title=f"{handle}-001 · Demo",
                                         created=PAUSED - 3600)], opencode=list(opencode))
    meta.feeds["opencode"].busy = set(busy)
    ProgRecords.ensure(meta.store)
    owner = ProgRecords(meta.store, clock=lambda: PAUSED)
    owner.mark_migrated(at=PAUSED - 1)
    owner.mark_engine_typed_migrated(at=PAUSED)
    owner.set_pause(handle, by="Dan", via="app:desktop", paused_at=PAUSED,
                    why="coming back to it after the trial")
    for _ in range(2):
        assert meta.step(NOW / 1000)["errors"] == []
    assert [(c.handle, c.status) for c in meta.overview().programs] == [(handle, "paused")]
    _owned_meta_readers(monkeypatch, meta)
    return meta


def _owned_meta_readers(monkeypatch, meta):
    """Return a separately owned real store reader, retaining the shared fixture for subsequent projections."""
    import oc_meta
    from engine.meta import Meta
    from engine.store import Store

    def open_meta(**kwargs):
        store = Store.memory()
        meta.store.db.backup(store.db)
        return Meta(store, meta.seats, feeds=meta.feeds, clock=meta.clock)

    monkeypatch.setattr(oc_meta, "open_meta", open_meta)


def test_u03_a_paused_program_is_nows_paused_group_and_a_halt_is_still_needs_you(stores, monkeypatch):
    """U03 §5.5 through NOW's own rows (program_rows, render_compact) and the real Meta: Program Core's pause puts the
    program in Paused, ⏸ 'paused since ‹day›', busy or not, ahead of its halted card; Needs you keeps ✋ for the halted
    program nobody paused; and the counts carry 'paused' only while a program is."""
    import program_cards
    from test_engine_meta import PAUSED
    paused, halted = "[ap:PROG01]", "[ap:PROG02]"
    sessions = [session("ses_p1", f"{paused}-001 · PROGRAM · Paused one", NOW - 2 * HOUR, program=paused,
                        kind="conductor"),
                session("ses_p2", f"{paused}-001 ▸ worker", NOW - HOUR, parent="ses_p1", program=paused),
                session("ses_h1", f"{halted}-001 · PROGRAM · Halted one", NOW - 3 * HOUR, program=halted,
                        kind="conductor")]
    paused_meta(monkeypatch, paused, opencode=sessions[:2], busy=["ses_p2"])
    pause_card = card("halted", ["Dan: route"], "Paused one")
    pause_card["state_seen"] = {"value": "halted", "question": "May I deploy?", "at": 2}
    cards = Cards({"PROG01": pause_card, "PROG02": card("halted", ["Dan: route"], "Halted one")})
    w = window(sessions, {"ses_p2": "busy"}, live("ses_p2"))
    rows = N.program_rows(w, cards=cards, now_ms=NOW)
    assert {r.handle: r.group for r in rows} == {paused: "paused", halted: "needs_you"}   # busy or not, Paused first
    lines = N.render_compact(rows, w, "48h", now_ms=NOW)
    assert lines[0].startswith("NOW · active in the last 48h · 0 running · 1 need you · 1 paused · 0 finished")
    row = {r.handle: r for r in rows}
    assert row[paused].reason.startswith("paused since " + program_cards.since_day(PAUSED) + " · halted · ")
    paused_line = next(l for l in lines if paused in l)
    assert paused_line.startswith("⏸") and "paused since " + program_cards.since_day(PAUSED) in paused_line
    assert "+1 busy" in paused_line
    halted_line = next(l for l in lines if halted in l)
    assert halted_line.startswith("✋") and "halted" in halted_line and "⏸" not in halted_line

    only_halt = N.program_rows(window([sessions[2]], {}), cards=Cards({"PROG02": cards.cards["PROG02"]}), now_ms=NOW)
    selection = N.select_rows(only_halt)
    assert "paused" not in selection.counts                      # a snapshot with none reads exactly as before
    assert "paused" not in N.render_compact(only_halt, window([sessions[2]], {}), "48h", now_ms=NOW)[0]


def test_u03_a_paused_programs_star_is_not_beyond_and_a_named_row_is_paused(stores, monkeypatch):
    """U03 §5.5 at NOW's edges: starred_beyond leaves a paused program out (its question waits on its card, not on the
    window) and still lists an unpaused halted one; a named program with no session in sight reads its pause too."""
    import oc_pins
    import program_cards
    from test_engine_meta import PAUSED
    paused, halted = "[ap:PROG01]", "[ap:PROG02]"
    paused_meta(monkeypatch, paused)
    pause_card = card("halted", ["Dan: route"], "Paused one")
    pause_card["state_seen"] = {"value": "halted", "question": "May I deploy?", "at": 2}
    cards = Cards({"PROG01": pause_card, "PROG02": card("halted", ["Dan: route"], "Halted one")})
    pins = {"program:PROG01": {"pinned_at": 1}, "program:PROG02": {"pinned_at": 2}}
    monkeypatch.setattr(oc_pins.SessionPins, "all", lambda self: pins)
    assert N.starred_beyond([], cards=cards) == ["[ap:PROG02]"]
    row = N._named_row(paused, cards)
    assert row.group == "paused" and row.reason.startswith("paused since " + program_cards.since_day(PAUSED))
    assert N.row_line(row, {}, NOW).startswith("⏸ " + paused)


def meta_of(monkeypatch, sessions=(), claude=(), *, busy=(), history=None):
    """oc_view_now's Meta (spec VXED27 §5 M3): the real one (test_engine_meta.meta_over) holding these OpenCode
    sessions and Claude cards, its keeper step run over them so the index carries each session's exact program
    membership (Room.sessions(programs=...) reads that, never a title or metadata substring), with History's batched
    port answering (``history=None``: an empty archive, so include_history can still answer; never a missing source)."""
    import oc_meta
    from engine.meta import index
    from test_engine_meta import meta_over
    meta = meta_over(opencode=list(sessions), claude=list(claude),
                     history={} if history is None else history)
    meta.feeds["opencode"].busy = set(busy)
    # The fixture source has read the complete native inventories; first-seen program rows are indexed by this step.
    index.ensure(meta.store)
    with meta.store.write("meta") as tx:
        for backend in ("claude", "opencode", "workflowy", "antigravity", "opencode.history"):
            index.set_cursor(tx, backend, "0", now=NOW / 1000)
    for _ in range(2):
        assert meta.step(NOW / 1000)["errors"] == []
    _owned_meta_readers(monkeypatch, meta)
    return meta


def test_shown_programs_reach_their_conductors_past_the_window(stores, monkeypatch):
    """A running program whose Conductor is idle longer than the window, and a halted -v program whose previous
    Conductor is older than it, are rebuilt over their sessions of any age through ONE batched Room.sessions(programs,
    include_history): Meta's exact program membership, each OpenCode member then read from the database by id. A
    finished row is left alone, and no program is drained on its own."""
    from engine.room import Room
    batches = []
    real_sessions = Room.sessions

    def counted_sessions(room, **kwargs):
        batches.append({key: kwargs.get(key) for key in ("programs", "include_history")})
        return real_sessions(room, **kwargs)
    monkeypatch.setattr(Room, "sessions", counted_sessions)
    older = [session("ses_c2", "[ap:AAAAAA]-002 · PROGRAM · Alpha", NOW - 3 * HOUR, program="[ap:AAAAAA]", conductor_n=2),
             session("ses_c1", "[ap:AAAAAA]-001 · PROGRAM · Alpha", NOW - 30 * HOUR, program="[ap:AAAAAA]", conductor_n=1),
             session("ses_h1", "[ap:BBBBBB]-004 · PROGRAM · Beta", NOW - 40 * HOUR, program="[ap:BBBBBB]", conductor_n=4)]
    asked = []

    def db(where, params):
        asked.append(set(params))
        return [s for s in older if s["id"] in params]
    monkeypatch.setattr(N, "db_sessions", db)
    in_window = [session("ses_w", "[ap:AAAAAA]-002 ▸ worker", NOW - HOUR // 6, parent="ses_c2", program="[ap:AAAAAA]"),
                 session("ses_h2", "[ap:BBBBBB]-005 · PROGRAM · Beta", NOW - 20 * HOUR, program="[ap:BBBBBB]", conductor_n=5),
                 session("ses_f", "[ap:CCCCCC]-001 · PROGRAM · Gamma", NOW - 5 * HOUR, program="[ap:CCCCCC]", conductor_n=1)]
    meta_of(monkeypatch, [*older, *in_window], busy={"ses_w"})
    cards = Cards({"AAAAAA": card(), "BBBBBB": card("halted", ["Dan: rule on X"], "Beta"), "CCCCCC": card("done")})
    w = window(list(in_window), {"ses_w": "busy"}, live("ses_w"))
    first = N.program_rows(w, cards=cards, now_ms=NOW)
    alpha = next(r for r in first if r.handle == "[ap:AAAAAA]")
    assert N.lead_text(alpha, w.status, NOW) == "Conductor busy"      # the window alone: a worker stands in

    lean = N.complete_rows(first, window(list(in_window), {"ses_w": "busy"}, live("ses_w")), cards=cards, now_ms=NOW)
    assert batches == [{"programs": ["[ap:AAAAAA]"], "include_history": True}]   # one batched read, no drain
    assert asked == [{"ses_c1", "ses_c2", "ses_w"}]                    # compact: only the running program's
    assert "C-002 idle 3h +1 busy" in N.row_line(next(r for r in lean if r.handle == "[ap:AAAAAA]"), w.status, NOW)

    asked.clear()
    rows = N.complete_rows(first, w, verbose=True, cards=cards, now_ms=NOW)
    assert batches[-1] == {"programs": ["[ap:AAAAAA]", "[ap:BBBBBB]"], "include_history": True} and len(batches) == 2
    assert asked == [{"ses_c1", "ses_c2", "ses_w", "ses_h1", "ses_h2"}]  # -v: the running and the halted program's
    assert [r.handle for r in rows] == [r.handle for r in first] and rows[-1] is first[-1]
    beta = next(r for r in rows if r.handle == "[ap:BBBBBB]")
    created = in_window[1]["time"]["created"]
    histories = {"ses_h2": [assistant(created + 1000, "paused for Dan")],
                 "ses_h1": [assistant(created - 50_000 + i * 1000, f"older {i}") for i in range(3)]}
    monkeypatch.setattr(N, "newest_messages", lambda sid, *, types=("assistant",), limit=N.SCAN: list(reversed(histories[sid])))
    text = "\n".join(N.program_block(beta, w, now_ms=NOW))
    assert "Conductor -005 · ses_h2" in text and "Conductor -004 (previous) · ses_h1" in text and "older 2" in text


def test_a_programs_sessions_are_metas_members_each_read_by_id(monkeypatch):
    """M3 (spec VXED27 §5): which sessions are a program's is Meta's answer (Room's indexed program membership, the
    real Meta), never a title or metadata substring: each OpenCode member read from the database by id, a hundred a
    read; each Claude member taken from the given list. A session whose title names the program while its stamp names
    another is that other program's; a program Meta cannot answer qualifies the window, never reads as none."""
    from test_engine_meta import card as claude_card
    cc_one, cc_two = ("cc-11111111-0000-0000-0000-000000000001",
                      "cc-22222222-0000-0000-0000-000000000002")
    members = [session(f"ses_{i:03d}", "w", NOW - HOUR, program="[ap:AAAAAA]") for i in range(150)]
    stray = session("ses_stray", "[ap:AAAAAA]-009 · stray", NOW - HOUR, program="[ap:OTHER1]")
    meta = meta_of(monkeypatch, [*members, stray], [claude_card(cc_one, program="[ap:AAAAAA]"),
                                                    claude_card(cc_two, program=None, title="[ap:AAAAAA] in a title")])
    seen = []
    monkeypatch.setattr(N, "db_sessions", lambda where, params: seen.append(len(params)) or
                        [s for s in [*members, stray] if s["id"] in params])
    claude = [{"id": cc_one, "title": "worker"}, {"id": cc_two, "title": "[ap:AAAAAA] in a title"}]
    found = N.program_sessions(["[ap:AAAAAA]", "[ap:AAAAAA]"], claude)
    assert {s["id"] for s in found} == {s["id"] for s in members} | {cc_one} and seen == [100, 50]
    seen.clear()
    assert N.program_sessions([], claude) == [] and seen == []
    import oc_meta
    from test_engine_meta import meta_over
    silent = meta_over(opencode=members, claude=[claude_card(cc_one, program="[ap:AAAAAA]")],
                       silent=("opencode",), history={})
    for _ in range(2):                      # the Claude member is indexed; OpenCode's own reads stay silent
        silent.step(NOW / 1000)
    monkeypatch.setattr(oc_meta, "open_meta", lambda **_: silent)
    failed = []                                     # OpenCode silent for Meta: the Claude member, and a lower bound
    assert [s["id"] for s in N.program_sessions(["[ap:AAAAAA]"], claude, failed=failed)] == [cc_one]
    assert failed == [["[ap:AAAAAA]"]]
    w = window([], {})
    silent.program = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("the store cannot be read"))
    assert N.program_sessions(["[ap:AAAAAA]"], claude, window=w) == []
    assert w.source_status["opencode"] == "unavailable" and any("UNKNOWN" in n for n in w.notes)


def test_a_program_whose_every_source_is_silent_is_a_lower_bound_never_none(monkeypatch):
    """Point 3 of [ap:XIQ2GU], through the real Meta: a program whose every source is silent comes back with that
    coverage (never NoSuchProgram), so NOW reads its members as a lower bound, never as none; a program no source has
    (every source answering) is none, with nothing unread."""
    import oc_meta
    from test_engine_meta import meta_over
    silent = meta_over(silent=("claude", "opencode", "records"))
    monkeypatch.setattr(oc_meta, "open_meta", lambda **_: silent)
    failed = []
    assert N.program_sessions(["[ap:AAAAAA]"], [], failed=failed) == [] and failed == [["[ap:AAAAAA]"]]
    meta_of(monkeypatch)
    failed = []
    assert N.program_sessions(["[ap:AAAAAA]"], [], failed=failed) == [] and failed == []


def test_database_unreadable_falls_back_to_the_api(monkeypatch, tmp_path):
    monkeypatch.setattr(N, "DB", tmp_path / "missing.db")
    import oc_client
    import oc_claude_view
    monkeypatch.setattr(N, "api_window", lambda cut, deadline: [session("ses_x", "[ap:XXXXXX]-001 · P", NOW)])
    monkeypatch.setattr(oc_client, "oc_status", lambda: (True, {}))
    monkeypatch.setattr(oc_client, "oc_running_shells", lambda: {})
    monkeypatch.setattr(oc_claude_view, "inventory", lambda *a, **k: {"ok": True, "sessions": [], "status": {}, "note": ""})
    import oc_meta
    from engine.meta import Meta
    from engine.seats import Seats
    from fixtures.w1_fixtures import T0, make_card1, make_meta_store

    def open_meta(**kwargs):
        native = session("ses_x", "[ap:XXXXXX]-001 · P", NOW)
        store = make_meta_store(sessions=[{"id": "ses_x", "created": T0, "recency": T0,
            "facts": {**native, "card1": make_card1("ses_x")}}])
        return Meta(store, Seats(store), feeds={}, clock=lambda: T0)

    monkeypatch.setattr(oc_meta, "open_meta", open_meta)
    w = N.window_inventory(NOW - HOUR)
    assert w.source == "api" and [s["id"] for s in w.sessions] == ["ses_x"]


@pytest.mark.parametrize("argv,now", [([], True), (["--since", "6h"], True), (["-v"], True), (["[ap:AAAAAA]", "-v"], True),
                                      (["[ap:AAAAAA]", "-v", "--hint", "Question"], True), (["--hint", "Question"], True),
                                      (["[ap:AAAAAA]", "-v", "--hint", "Question", "--no-summary"], True),
                                      (["-v", "--hint", "Question", "--no-summary"], True),
                                      (["--records"], True), (["--running"], False), (["[ap:AAAAAA]"], False),
                                      (["--recent", "5"], False), (["--verify-programs"], False)])
def test_routing(monkeypatch, argv, now):
    calls = []

    async def fake_now(args):
        calls.append("now")
        return 0

    async def fake_run(args):
        calls.append("classic")
        return 0
    async def no_result_pages(handles, **kwargs):
        return []
    import oc_view_now
    monkeypatch.setattr(oc_view_now, "run_now", fake_now)
    monkeypatch.setattr(oc_view, "run", fake_run)
    monkeypatch.setattr(oc_view, "result_view_targets", no_result_pages)
    with pytest.raises(SystemExit):
        oc_view.main(argv)
    assert calls == (["now"] if now else ["classic"])


@pytest.mark.parametrize("argv", [["-v", "--hint", "Question"], ["-v", "--json", "--hint-file", "-"],
                                  ["[ap:AAAAAA]", "[ap:BBBBBB]", "-v", "--hint", "Question"],
                                  ["[ap:AAAAAA]", "[ap:BBBBBB]", "--tools", "--hint", "Question"]])
def test_a_question_goes_to_one_program_and_with_none_or_several_refuses_in_one_line(monkeypatch, capsys, argv):
    """[ap:UZA2ED] §4: a question is a tool question about one program; with no program named, or several, it
    refuses in one line and nothing runs (with no question, -v still shows every program's standing account)."""
    import io
    calls = []

    async def fake_now(args):
        calls.append(args)
        return 0
    monkeypatch.setattr(N, "run_now", fake_now)
    monkeypatch.setattr(sys, "stdin", io.StringIO("Question"))
    with pytest.raises(SystemExit) as raised:
        oc_view.main(argv)
    err = capsys.readouterr().err
    assert raised.value.code == 2 and not calls and err.count("error:") == 1
    assert err.strip().splitlines()[-1].endswith(
        "a question goes to one program: name it; with no question, -v shows every program's standing account")


@pytest.mark.parametrize("argv", [["--recent", "5", "-v"], ["--running", "--since", "6h"], ["--full"], ["-v", "--detail"]])
def test_now_and_classic_flags_do_not_mix(argv, capsys):
    with pytest.raises(SystemExit) as raised:
        oc_view.main(argv)
    assert raised.value.code == 2


def test_running_line_carries_the_first_relay_marker(stores):
    sessions = [session("ses_a1", "[ap:AAAAAA]-003 · PROGRAM · Alpha", NOW - HOUR, program="[ap:AAAAAA]", conductor_n=3)]
    w = window(sessions, {"ses_a1": "busy"})
    row = N.program_rows(w, cards=Cards({"AAAAAA": card()}), now_ms=NOW)[0]
    row.markers = ["⚠ final reply reached proxy 3m ago, turn still open", "⚠ other"]
    line = N.row_line(row, w.status, NOW)
    assert line.endswith("⚠ final reply reached proxy 3m ago, turn still open (+1 more sessions)")


def test_program_reach_counts_every_session_of_any_age_and_takes_historys_larger_count(stores, monkeypatch):
    """Agents = Room.program_reach's exact live-plus-archive non-warm member union (every session the program ever
    had, parked seat bases left out); a stale side count never replaces it. First = the earliest activity Room
    names. An unreadable batched reach is UNKNOWN and named, never a guessed lower bound."""
    older = [session("ses_o1", "[ap:AAAAAA]-001 · PROGRAM · Alpha", NOW - 100 * HOUR, program="[ap:AAAAAA]", conductor_n=1),
             session("ses_o2", "[ap:AAAAAA]-001 ▸ worker", NOW - 99 * HOUR, parent="ses_o1", program="[ap:AAAAAA]"),
             session("ses_warm", "[ap:AAAAAA] seat base", NOW - 98 * HOUR, kind="warm", program="[ap:AAAAAA]")]
    in_window = [session("ses_c2", "[ap:AAAAAA]-002 · PROGRAM · Alpha", NOW - HOUR, program="[ap:AAAAAA]", conductor_n=2),
                 session("ses_b1", "[ap:BBBBBB]-001 · PROGRAM · Beta", NOW - 2 * HOUR, program="[ap:BBBBBB]", conductor_n=1)]
    history = {"[ap:BBBBBB]": [{"id": f"ses_hist{i:03d}", "backend": "opencode", "kind": "worker", "title": "old beta",
                                "created": (NOW - 300 * HOUR) / 1000, "pruned_at": (NOW - 200 * HOUR) / 1000}
                               for i in range(39)]}
    meta_of(monkeypatch, [*older, *in_window], history=history)
    cards = Cards({"AAAAAA": card("done"), "BBBBBB": card("done")})
    w = window(list(in_window), {})
    rows = N.program_rows(w, cards=cards, now_ms=NOW)
    N.program_reach(rows, w)
    alpha, beta = (next(r for r in rows if r.handle == h) for h in ("[ap:AAAAAA]", "[ap:BBBBBB]"))
    assert (alpha.agents, alpha.first, alpha.agents_partial) == (3, NOW - 101 * HOUR, False)
    assert (beta.agents, beta.first) == (40, NOW - 300 * HOUR)    # b1 live + History's 39 archived members
    assert "full · 01-10→01-15 02:00" in N.row_line(alpha, w.status, NOW)
    assert "3 agents" not in N.row_line(alpha, w.status, NOW)
    assert "full · 01-02→01-15 01:00" in N.row_line(beta, w.status, NOW)
    assert w.notes == [] and w.source_status["opencode"] == "ok" and len(w.sessions) == 2   # the window is untouched

    w.history = {"BBBBBB": {"conversations": 41, "first": NOW - 400 * HOUR}}
    N.program_reach(rows, w)
    beta = next(r for r in rows if r.handle == "[ap:BBBBBB]")
    assert (beta.agents, beta.first) == (40, NOW - 300 * HOUR)    # a stale side count cannot replace Room's exact union

    import oc_meta

    def unreadable(**kwargs):
        raise OSError("the session index cannot be read")
    w = window(list(in_window), {})
    rows = N.program_rows(w, cards=cards, now_ms=NOW)
    monkeypatch.setattr(oc_meta, "open_room", unreadable)
    N.program_reach(rows, w)
    alpha = next(r for r in rows if r.handle == "[ap:AAAAAA]")
    assert (alpha.agents, alpha.agents_partial) == (None, False) and N.reach_text(alpha) is None
    assert any("agent counts are lower bounds" in n for n in w.notes) and w.source_status["opencode"] == "ok"


def test_a_programs_kind_is_its_cards_else_metas_never_a_title_or_the_sessions_evidence(stores, monkeypatch):
    """Quick or full ([ap:72T3YU]: oc_common.quick_policy the one authority), on NOW's own path (program_rows, then
    program_reach) through the real Meta on in-memory adapters: a carded program keeps its card's kind, though its
    Conductor's title says ⚡; a cardless one takes Meta's kind where Meta's index holds it (its root note's policy read
    quick); one neither holds is unknown, though its title says ⚡ and its stamp quick_program (the old rule's evidence,
    gone). Meta is asked once, for the cardless only."""
    import oc_meta
    from test_engine_meta import C1, P, build, card as claude_card
    meta, feeds, _ = build()
    feeds["claude"].put(claude_card(C1, title=f"{P}-001 · Demo"))
    meta.step(NOW / 1000)
    assert [(c.handle, c.kind) for c in meta.overview().programs] == [(P, "quick")]
    _owned_meta_readers(monkeypatch, meta)
    asked, kinds = [], oc_meta.kinds
    monkeypatch.setattr(oc_meta, "kinds", lambda handles, **kw: asked.append(sorted(handles)) or kinds(handles, **kw))
    monkeypatch.setattr(N, "db_sessions", lambda where, params: [])
    sessions = [session("ses_a", "[ap:AAAAAA]-001 · ⚡ Carded", NOW - HOUR, program="[ap:AAAAAA]", quick_program=True),
                session("ses_p", f"{P}-001 · PROGRAM · Held by Meta", NOW - HOUR, program=P),
                session("ses_l", "[ap:LEGACY]-001 · ⚡ Old quick program", NOW - HOUR, program="[ap:LEGACY]",
                        quick_program=True)]
    w = window(sessions, {})
    rows = N.program_rows(w, cards=Cards({"AAAAAA": card()}), now_ms=NOW)
    N.program_reach(rows, w)
    assert {r.handle: r.program_kind for r in rows} == {"[ap:AAAAAA]": "full", P: "quick", "[ap:LEGACY]": None}
    assert asked == []  # Room's batched program and reach answers already carry the indexed kind.
    legacy = next(r for r in rows if r.handle == "[ap:LEGACY]")
    assert "kind ?" in N.row_line(legacy, w.status, NOW)


def test_activity_stamps_match_eastern_dst_midnight_and_cross_years():
    def ms(iso):
        return datetime.fromisoformat(iso).timestamp() * 1000
    summer = ms("2026-07-04T04:12:00+00:00")
    winter = ms("2027-01-04T05:31:00+00:00")
    assert N.activity_text(summer, winter, compact=True) == "2026-07-04 00:12 ET → 2027-01-04 00:31 ET"
    assert N.activity_text(None, winter, compact=True) == "? → 2027-01-04 00:31 ET"
    assert N.activity_text(summer, None) == "2026-07-04 00:12 ET → ?"
    assert N.activity_text(0, float("nan")) == "dates unknown"


def test_a_job_is_a_forklift_only_when_a_conductor_names_it_launched_by(monkeypatch):
    """Contract [ap:NO3P6I] §2.2: launched = a Conductor's launched_by. OpenCode Conductors carry it in metadata; a Claude
    Conductor's comes from the host labels the inventory already read (host_record), with no host call. The title and the
    --forklift hint decide nothing, and every runtime id is canonical (H19: cc-/agy-/ses_ with a full lowercase UUID)."""
    import oc_claude_view
    cc_cond, cc_seat = ("cc-11111111-0000-0000-0000-00000000000a",
                        "cc-22222222-0000-0000-0000-00000000000b")
    cc_plain, cc_seatfork = ("cc-33333333-0000-0000-0000-00000000000c",
                             "cc-44444444-0000-0000-0000-00000000000d")
    records = {cc_cond: {"role": "conductor", "labels": {"kind": "conductor", "launched_by": cc_plain}},
               cc_seat: {"role": "worker", "labels": {"kind": "seat", "launched_by": cc_seatfork}}}
    monkeypatch.setattr(oc_claude_view, "host_record", records.get)
    sessions = [session(cc_cond, "[ap:LAUNCH]-001 · ⚡ quick program", NOW, kind="conductor", program="[ap:LAUNCH]"),
                session(cc_seat, "[ap:LAUNCH]-001 ▸ ⚡ quick worker · W", NOW, kind="seat"),
                session("ses_cond", "[ap:OTHER1]-001 · PROGRAM · Other", NOW, kind="conductor", launched_by="ses_fork"),
                session("ses_old", "[ap:OTHER2]-001 · PROGRAM · Unstamped", NOW), "not a session"]
    launched = N.launchers(sessions)
    assert launched == {cc_plain, "ses_fork"}
    assert N.job_kind({"id": cc_plain, "title": "Manager-Session-300 ▸ ⚡ quick fork worker · Did it"}, launched) == "forklift"
    assert N.job_kind({"id": "ses_fork", "title": "Manager-Session-300 ▸ ⚡ quick fork worker · Sol"}, launched) == "forklift"
    assert N.job_kind({"id": "cc-55555555-0000-0000-0000-00000000000e", "title": "Manager-Session-300 ▸ 🚜 forklift · Nothing"},
                      launched) == "quick worker"
    assert N.job_kind(None, launched) == "quick worker"


def test_handoff_turn_distinguishes_typed_error_from_assistant_text_starting_with_unknown():
    import oc_view_reports as R
    msgs = [{"type": "assistant", "finish": "stop", "time": {"created": NOW - 10, "completed": NOW},
             "content": [{"type": "text", "text": "UNKNOWN: this is literal assistant prose"}]}]
    turn = R.handoff_turn(msgs, NOW)
    assert turn.error is None and turn.final == "UNKNOWN: this is literal assistant prose"
    turn_err = R.handoff_turn([], NOW)
    assert turn_err.error == "UNKNOWN: no turn evidence at successor creation" and turn_err.final is None


def test_u06_l5_boom_agy_newest_messages_a3_busy_latest_error_a4_and_view_readers(monkeypatch, capsys):
    """U06-L5 Surface 3 + A3 + A4: newest_messages walks backward past >50 GENERIC calls & SYSTEM_SDK frames for
    balloon; program_detail propagates host errors on conductors and busy rows (latestError -> messages unavailable);
    oc_view.run_selected resolves --sid agy- and returns rc=1/2 on failed explicit --sid; oc_view_reports and
    oc_view_run._members_now route agy- cleanly without touching OpenCode."""
    import asyncio
    import hashlib
    from types import SimpleNamespace
    import oc_agy
    import oc_view
    import oc_view_reports as R
    import oc_view_run as VR
    from oc_backend import SeatError

    EID = "agy-77777777-7777-4777-8777-777777777777"
    nat = "nat-boom-1"
    from claude_headless.agy_delivery_evidence import SOURCE_AUTHORITY
    body = "chunk"
    sha = hashlib.sha256(body.encode()).hexdigest()
    frame = (f"BEGIN TOOL RESULT DATA\nnative_session_id: {nat}\ntool_call_id: c0\nresult_id: r0\n"
             f"tool_name: read_file\noriginal_error: {{\"state\":\"unknown\",\"native_error\":\"\"}}\n"
             f"chunk: 0 of 1\nUTF-8 byte range: [0, {len(body)})\nsource bytes: {len(body)}; source SHA-256: {sha}\n"
             f"chunk SHA-256: {sha}\n{SOURCE_AUTHORITY}\n{body}\n"
             f"END TOOL RESULT DATA · r0 · 0")
    rows = [
        {"seq": 0, "uuid": "u0", "time": "2026-12-08T03:00:00Z", "generation": 1, "native_session_id": nat,
         "step_index": 0, "native_type": "USER_INPUT", "native_source": "USER_EXPLICIT", "native_status": "DONE",
         "text": "Investigate issue", "calls": []},
        {"seq": 1, "uuid": "u1", "time": "2026-12-08T03:00:05Z", "generation": 1, "native_session_id": nat,
         "step_index": 1, "native_type": "PLANNER_RESPONSE", "native_source": "MODEL", "native_status": "DONE",
         "text": "Found the root cause before tool burst.", "model": "gemini-4-neon", "calls": []},
    ]
    for i in range(60):
        rows.append({"seq": 2 + 2 * i, "uuid": f"g{i}", "time": "2026-12-08T03:00:10Z", "generation": 1,
                     "native_session_id": nat, "step_index": 2 + 2 * i, "native_type": "GENERIC",
                     "native_source": "MODEL", "native_status": "DONE", "text": "",
                     "calls": [{"block": 0, "id": f"agy-step-{2 + 2 * i}", "name": "read_file",
                                "status": "stored", "outputBytes": 10, "outputSource": "committed-step"}]})
        rows.append({"seq": 3 + 2 * i, "uuid": f"f{i}", "time": "2026-12-08T03:00:11Z", "generation": 1,
                     "native_session_id": nat, "step_index": 3 + 2 * i, "native_type": "USER_INPUT",
                     "native_source": "SYSTEM_SDK", "native_status": "DONE", "text": frame, "calls": []})

    import session_card
    card1 = session_card.card(
        id=EID, runtime="neon", native_id=nat, generation=1,
        process={"state": "alive"}, turn={"state": "in_progress"},
        store={"kind": "host_neon", "identity": "s"}, version=1)
    card = {"execution_id": EID, "id": EID, "agent": "quick-neon-xhigh", "model": "gemini-4-neon",
            "labels": {"title": "Neon Worker"}, "created": 1796700000, "recency": 1796700100,
            "owner": "owned", "phase": "running", "own_turn": "running", "fully_idle": False,
            "version": 1, "card_version": 1, "card_pending": False, "card1": card1}

    class FakeHost:
        health = {"antigravity_interface": 1, "antigravity_events": 1,
                  "antigravity_operations": ["select", "resolve", "events"]}
        def call(self, method, **p):
            op = p["operation"]
            if op == "resolve":
                return {"execution_id": EID}
            if op == "select":
                return {"rows": [card], "has_more": False}
            if op == "events":
                off, lim = p["offset"], p["limit"]
                part = rows[off:off + min(lim, 40)]
                more = off + len(part) < len(rows)
                return {"execution_id": EID, "epoch": "ep1", "store": "s", "generation": 1,
                        "offset": off, "total": len(rows), "has_more": more,
                        "next_offset": off + len(part) if more else None, "rows": part}
            raise AssertionError(op)

    monkeypatch.setattr(oc_agy, "connect", lambda **kw: FakeHost())
    import oc_meta
    from engine.meta import Meta
    from engine.meta.feeds import HostAntigravity, MemoryAntigravity
    from engine.seats import Seats
    from fixtures.w1_fixtures import T0, make_meta_store

    def open_meta(**kwargs):
        store = make_meta_store(sessions=[{"id": EID, "backend": "antigravity",
            "facts": dict(card), "created": card["created"], "recency": card["recency"]}])
        host = MemoryAntigravity()
        host.put(EID, **{k: v for k, v in card.items() if k not in ("id", "execution_id")})
        return Meta(store, Seats(store), feeds={"antigravity": HostAntigravity(host)}, clock=lambda: T0)

    monkeypatch.setattr(oc_meta, "open_meta", open_meta)
    texts, latest_tool = N.balloon(EID)
    assert any("Found the root cause" in N.msg_text(m) for m in texts)
    assert latest_tool is not None and latest_tool[0]["name"] == "read_file"
    assert len(R.report_messages(EID)) == 62

    # _members_now routes agy- cleanly without hitting OpenCode oc_status
    monkeypatch.setattr("oc_client.oc_status", lambda: pytest.fail("agy- member must not hit oc_status"))
    live_members = VR._members_now([{"id": EID}])
    assert live_members[0]["status"] == "busy"

    # A4: busy worker history error surfaces as latestError and prints '· messages unavailable'
    monkeypatch.setattr(oc_agy, "connect", lambda **kw: (_ for _ in ()).throw(SeatError("host offline")))
    monkeypatch.setattr(oc_meta, "open_meta", lambda **kw: (_ for _ in ()).throw(OSError("Room unavailable")))
    assert "status" not in VR._members_now([{"id": EID}])[0]
    w_sess = {"id": EID, "title": "Busy Neon Worker", "agent": "quick-neon-xhigh",
              "time": {"created": NOW - 1000, "updated": NOW}, "metadata": {"kind": "worker"}}
    row_with_other = N.Row(key=("program", "[ap:AAAAAA]"), kind="program", handle="[ap:AAAAAA]", title="Alpha",
                           group="running", reason="working", updated=NOW, busy=[w_sess],
                           lead={"id": "ses_lead", "title": "Lead", "time": {"created": NOW - 2000, "updated": NOW}},
                           number=1, entry=SimpleNamespace(conductors=[], numbers={}, members=[w_sess]))
    win = N.Window(sessions=[w_sess], status={EID: "busy"}, status_ok=True, claude=[], agy=[w_sess],
                   source_status={"opencode": "ok", "claude": "ok", "antigravity": "ok"})
    monkeypatch.setattr(N, "balloon", lambda sid: ([], None))
    detail = N.program_detail(row_with_other, win)
    assert detail.busy[0]["latestError"] and "host offline" in detail.busy[0]["latestError"]
    block = "\n".join(N.program_block(row_with_other, win, now_ms=NOW, detail=detail, compact=True))
    assert "· messages unavailable" in block

    # A4: oc_view.run_selected explicit --sid agy- fails with rc=2 when host down (not rc=0 No sessions selected)
    view_args = SimpleNamespace(program=[], title=[], sid=[EID], recent=None, full=False, detail=False,
                                no_modal=True, no_workflowy=True, tags=None, tab=None, modal="navigator",
                                workers=None, lines=5, bytes=4000, show_tools=False, all=False,
                                conductors=3, finished=5, records=False)
    rc_down = asyncio.run(oc_view.run_selected(view_args))
    out_down = capsys.readouterr().out
    assert rc_down == 2 and "Antigravity host unavailable" in out_down and "No sessions selected" not in out_down

    # Explicit --sid agy- not found -> rc=1
    class MissingHost(FakeHost):
        def call(self, method, **p):
            if p["operation"] == "select":
                return {"rows": [], "has_more": False}
            return super().call(method, **p)
    monkeypatch.setattr(oc_agy, "connect", lambda **kw: MissingHost())
    rc_missing = asyncio.run(oc_view.run_selected(view_args))
    out_missing = capsys.readouterr().out
    assert rc_missing == 1 and "No sessions selected" not in out_missing


TYPED_OWED = {"owed_id": "o1", "action_kind": "review", "text": "Read the SkyView", "owners": ["dan"],
              "state": "open", "urgency": "batch", "version": 1}


def test_card_lines_print_typed_owed_items_as_owner_and_text():
    current = card("running", owed=[TYPED_OWED, dict(TYPED_OWED, owed_id="o2", text="Merge", owners=["manager", "conductor"])])
    verbose = "\n".join(N._card_lines(current))
    compact = "\n".join(N._card_lines(current, compact=True))
    assert "   - Dan: Read the SkyView\n   - Manager + Conductor: Merge" in verbose
    assert "📇 Owed: Dan: Read the SkyView | Manager + Conductor: Merge" in compact
    assert "owed_id" not in verbose + compact
