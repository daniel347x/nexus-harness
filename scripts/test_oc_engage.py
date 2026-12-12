"""oc_engage (`oc.sh engage`), offline: one look per program from a scripted root, NOW window and host records; no
Workflowy, host or OpenCode. Covers [ap:NO3P6I] §2.8's card in its order, round 1's hard cases ([ap:FBXR55] B7: sealed,
archived, a dead Conductor, mid-turn, company-facing), unknown sources said as unknown, one unreadable handle never
sinking the rest, and every printed command parsed by its own script's parser."""
import argparse
import io
import json
import shlex
import sys
from types import SimpleNamespace

import pytest

import oc_claude_view
import oc_engage as e

PROG = "[ap:PROG01]"
COND = "cc-00000000-0000-4000-8000-000000000003"
OLD = "cc-00000000-0000-4000-8000-000000000002"
WORK = "cc-00000000-0000-4000-8000-0000000000a1"
HELP = "ses_helper0001"
IDLE = {"role": "conductor", "owner": "host", "state": "ready", "generation": 1, "native_session_state": "idle",
        "last_input_uuid": "in-1"}
MID_TURN = {**IDLE, "native_session_state": "running", "primary_turn_open": True}
BACKGROUND = {**IDLE, "background_tasks": {"t1": {}}}
ROOMY = {"used": 300_000, "window": 1_000_000, "handoff": 0.6, "land_by": 0.7}
FULL = {"used": 720_000, "window": 1_000_000, "handoff": 0.6, "land_by": 0.7}


@pytest.fixture(autouse=True)
def typed_room_fixture(_private_engine_store):
    """Admit the isolated typed Card and program truth used by the Room-backed engagement caller."""
    from engine.meta import records
    from engine.prog import ProgRecords
    from engine.prog.cards import CardsStore
    from engine.prog.reports import ReportsStore
    from engine.store import Store
    with Store.open() as store:
        records.ensure(store)
        ProgRecords.ensure(store)
        owner = ProgRecords(store)
        owner.mark_migrated()
        owner.mark_engine_typed_migrated()
        CardsStore(store)
        ReportsStore(store)
        with store.write("prog") as tx:
            tx.execute("INSERT OR REPLACE INTO prog_cards_meta VALUES ('migrated_at', '1795600000')")
        with store.write("meta") as tx:
            for handle, root_id, sensitivity in (
                    (PROG, "11111111-2222-4333-8444-555555555555", "standard"),
                    ("[ap:SWSMP1]", "22222222-2222-4333-8444-555555555555", "company_restricted")):
                records.put_program_truth(tx, {"handle": handle, "core": handle[4:-1], "root_id": root_id,
                                                "sensitivity_class": sensitivity, "kind": "full",
                                                "updated_at": 1795600000})


@pytest.mark.parametrize("sid", ["ses_gone123", "agy-00000000-0000-4000-8000-000000000001"])
@pytest.mark.parametrize("reason", ["operator_force_closed", "fresh_socket_gone", "launch_failed", "no_native_id"])
def test_lg20_ended_unarchived_workers_are_gone_not_askable(sid, reason):
    worker = session(sid, socket="[ap:SOCK01]", kind="seat")
    worker.update(state="ended", end_reason=reason)
    win = window(worker, status={sid: "gone"})
    win.source_status["antigravity"] = "ok"
    assert e._worker_status(win, worker) == ("gone", reason)
    rows, _ = e.workers_of(look(), win, [worker], Rooms())
    assert rows and rows[0]["askable"] is False and rows[0]["status"] == "gone"


def test_lg20_window_phase_done_does_not_hide_canonical_ended_lifecycle():
    worker = session("ses_ended123", socket="[ap:SOCK01]", kind="seat")
    win = window(worker, status={worker["id"]: "idle"})
    win.room = {"room": SimpleNamespace(session=lambda *a, **kw: {
        "data": {"state": "ended", "phase": "done", "end_reason": "force_closed"}})}
    assert e._worker_status(win, worker) == ("gone", "force_closed")
    rows, _ = e.workers_of(look(), win, [worker], Rooms())
    assert rows[0]["askable"] is False


def row(n, sid, state="running"):
    return {"number": n, "state": state,
            "execution": {"backend": "claude", "id": sid, "model": "anthropic/claude-opus-5-5", "variant": "xhigh"}}


def stamp(**k):
    return {"at": 1795600000, "by": "Manager-Session-327", **k}


def look(**k):
    base = {"handle": PROG, "error": None, "ap": PROG, "uuid": "11111111-2222-4333-8444-555555555555",
            "title": "Program engagement", "kind": "full", "archived": False, "rows": [row(2, OLD, "stopped"), row(3, COND)],
            "rows_error": None, "quick_state": {}, "job": None,
            "seal": {"state": "open", "why": "no index line and no root pointer"},
            "card": {"parts": {"purpose": stamp(text="Build the engagement.", rev=1), "result": None, "owed": None},
                     "source": "workflowy", "error": None}}
    return {**base, **k}


def session(sid, title="", socket=None, kind=None, updated=1, program=PROG):
    md = {"program": program, **({"socket": socket} if socket else {}), **({"kind": kind} if kind else {})}
    return {"id": sid, "title": title, "metadata": md, "time": {"updated": updated}}


class _OpenRoom:
    """An already-opened Room stand-in for the offline fixture: no docket questions, and each worker's room row is
    the window's own session record (the real reader's worker-status inputs)."""

    def __init__(self, sessions):
        self._sessions = list(sessions)

    def session(self, sid, *, index_only=False):
        found = next((s for s in self._sessions if s["id"] == sid), None)
        return {"data": {**found, "phase": found.get("phase") or "idle"}} if found else {}


def window(*sessions, status=None, ok=True):
    claude = [s for s in sessions if s["id"].startswith("cc-")]
    canonical = {}
    for row in claude:
        rec = oc_claude_view.host_record(row["id"]) or {}
        canonical[row["id"]] = ("unknown" if rec.get("owner") == "unknown" else
            "gone" if rec.get("archived") else "busy" if rec.get("primary_turn_open") else
            "bg-wait" if rec.get("background_tasks") else "idle")
    return SimpleNamespace(sessions=[s for s in sessions if not s["id"].startswith("cc-")], claude=claude,
                           status={**canonical, **dict(status or {})},
                           room={"ok": ok, "tokens": {**canonical, **dict(status or {})},
                                 "room": _OpenRoom(sessions)}, notes=[],
                           source_status={"opencode": "ok" if ok else "unavailable", "claude": "ok" if ok else "unavailable"})


class Rooms(e.Rooms):
    def __init__(self, readings=None):
        super().__init__()
        self.readings = readings or {}

    def reading(self, s):
        found = self.readings.get(s["id"], ROOMY)
        return (found, "") if found else (None, "no measured model call yet")


@pytest.fixture
def host(monkeypatch):
    records = {COND: dict(IDLE), WORK: {**IDLE, "role": "worker"}, OLD: dict(IDLE)}
    monkeypatch.setattr(oc_claude_view, "host_record", lambda sid: records.get(sid))
    return records


def meta_for(lk, win):
    """The real Meta (in-memory adapters, test_engine_meta.meta_over) over this look's registry and this window's
    sessions: its Claude ones as the host's cards, its OpenCode ones on the server; a source the window could not read
    is silent (no window at all: both)."""
    from test_engine_meta import card, meta_over
    roots = {lk["ap"]: {"name": f"{lk['ap']} {lk.get('title') or ''}", "note": "", "registry": lk.get("rows") or []}}
    seated = {lk["ap"]: lk.get("rows") or []}
    if win is None:
        return meta_over(roots=roots, silent=("claude", "opencode"), tenures=seated)
    claude = []
    for s in win.claude:
        rec = oc_claude_view.host_record(s["id"]) or {}
        claude.append(card(s["id"], program=lk["ap"], title=s.get("title") or "",
                           busy=bool(rec.get("primary_turn_open") or rec.get("native_session_state") == "running"),
                           waiting=bool(rec.get("background_tasks"))))
    silent = tuple(k for k in ("claude", "opencode") if win.source_status.get(k) != "ok")
    return meta_over(roots=roots, claude=claude, opencode=list(win.sessions), silent=silent, tenures=seated)


def card_for(lk, win, *, rooms=None, asked=()):
    return e.build_card(lk, win, rooms=rooms or Rooms(), questions=lambda uuid: list(asked),
                        view=meta_for(lk, win).program(lk["ap"]))


def moves(card):
    return {m["move"]: m for m in card["moves"]}


def standard_window():
    return window(session(COND, f"{PROG}-003 · Program engagement", updated=9),
                  session(WORK, "⚡ worker", socket="[ap:SOCK01]", updated=8),
                  session(HELP, "helper", socket="[ap:SOCK02]", kind="helper", updated=7),
                  status={HELP: "idle"})  # An explicit Room token, never idle inferred from native absence.


def test_a_running_program_with_an_idle_conductor_prints_the_card_in_its_order(host):
    asked = [{"runId": "r" * 32, "answeredAt": 1795600000, "asker": {"kind": "fork", "session": "cc-abcdef123456"},
              "question": "Where does it stand?", "answer": "Here.", "size": 5, "nodes": [{"ap": "[ap:ANS001]"}]}]
    card = card_for(look(), standard_window(), asked=asked)
    lines = e.card_lines(card)
    heads = [line.split(":", 1)[0] for line in lines if not line.startswith(" ")]
    assert lines[0] == f"{PROG} · Program engagement · full"
    assert heads[1:] == ["state", "conductor", "workers", "card", "asked", "company-facing", "You can, now"]
    assert "state: running" in lines and f"conductor: {COND} · -003 · idle · 30%/70%" in lines
    assert f"  - {WORK} · [ap:SOCK01] · askable · 30%/70%" in lines
    assert f"  - {HELP} · [ap:SOCK02] (helper) · askable · 30%/70%" in lines
    assert "  Purpose: Build the engagement." in lines
    assert not any("Result: none yet" in line or "Owed: none yet" in line for line in lines)
    assert f'  - {"r" * 32} · ' in "\n".join(lines) and "[ap:ANS001]" in "\n".join(lines)
    assert "company-facing: no" in lines
    m = moves(card)
    assert list(m) == list(e.MOVES)
    assert {k for k, v in m.items() if v["open"]} == {"read", "ask", "boom", "tell", "follow-up", "offer", "new"}
    assert m["ask"]["command"] == f'{e.OC_SH} ask "{PROG}" --max 540 --when-idle 300'
    assert m["tell"]["command"] == f'{e.OC_SH} steer "{PROG}" --rules --record --file -'
    assert "Conductor -003 is live (idle)" in m["resume"]["why"] and m["reopen"]["why"] == "not sealed"
    assert "Offer from fork ‹your id› (Manager-Session-‹NNN›): Dan did not name your program" in m["offer"]["note"]
    assert "taken by Conductor -003 (Q&A [ap:…])" in m["offer"]["note"]
    assert f"  oc.sh = {e.OC_SH}" in lines
    assert not any("closed · " in line for line in lines)
    open_lines = [line for line in lines if line.startswith("  ") and " · `oc.sh " in line]
    assert len(open_lines) == 7 and lines[-7:] == open_lines


def test_a_sealed_program_closes_resume_and_follow_up_and_reopens_while_its_root_is_live(host):
    sealed = {"state": "sealed", "why": "sealed completed in the seal index ([ap:SEAL01])"}
    card = card_for(look(seal=sealed), standard_window())
    m = moves(card)
    assert card["state"]["text"] == "sealed"
    assert not m["resume"]["open"] and not m["follow-up"]["open"] and not m["offer"]["open"] and not m["tell"]["open"]
    assert m["reopen"]["open"] and m["reopen"]["command"].startswith(f'{e.OC_SH} seal "{PROG}" --reopen --via manager')
    assert m["ask"]["open"]   # a surviving session still answers: ask never reads the seal
    archived = card_for(look(seal=sealed, archived=True), standard_window())
    assert archived["state"]["text"] == "archived · sealed" and not moves(archived)["reopen"]["open"]


def test_an_archived_program_keeps_read_the_boom_new_and_an_ask_of_a_surviving_session(host):
    win = window(session(WORK, "⚡ worker", socket="[ap:SOCK01]", updated=8))   # the Conductor's session is gone
    card = card_for(look(archived=True), win)
    m = moves(card)
    assert {k for k, v in m.items() if v["open"]} == {"read", "ask", "boom", "new"}
    assert m["ask"]["command"] == f"{e.OC_SH} ask ‹a worker's id from workers:› --max 540 --when-idle 300"
    assert m["tell"]["why"].startswith("its root is archived") and m["resume"]["why"].startswith("its root is archived")
    assert card["state"]["text"] == "archived"


def test_a_dead_conductor_shows_gone_closes_ask_and_tell_and_opens_resume_without_force(host):
    win = window(session(OLD, f"{PROG}-002 · Program engagement", updated=2))   # row -003 says running; its session is gone
    card = card_for(look(), win)
    c, m = card["conductor"], moves(card)
    assert c["status"] == "gone" and c["number"] == 3 and "its row still says open" in c["why"]
    line = next(x for x in e.card_lines(card) if x.startswith("conductor:"))
    assert line.startswith(f"conductor: {COND} · -003 · gone · ") and "has no live session" in line
    assert not m["ask"]["open"] and not m["tell"]["open"] and not m["offer"]["open"]
    assert "Conductor -003 is gone" in m["ask"]["why"] and "the boom reads its history" in m["ask"]["why"]
    assert m["resume"]["open"] and "--force" not in m["resume"]["command"]
    assert m["resume"]["command"] == (f'{e.OC_SH} launch "{PROG}" --resume --authority-file A '
                                      '--model anthropic/claude-opus-5-5 --variant xhigh')
    assert card["state"]["text"] == "running · no live Conductor"
    assert m["follow-up"]["command"] == m["resume"]["command"] and m["follow-up"]["first"] == "a Brief carrying his request"


def test_a_finished_programs_closed_rows_name_no_conductor_and_never_revive_one(host):
    """W4-A P3 (the locked contract of test_w4a_address_meta_room): seats_tenures' OPEN row is a program's only holder,
    so a program whose rows closed at its final stop has no Conductor at all — its live session is never revived by a
    closed row, and ask falls to a live worker while tell and offer close and resume opens. The older row is not a
    stand-in either, open or not (-002 open and live is not -003's replacement)."""
    card = card_for(look(rows=[row(2, OLD, "stopped"), row(3, COND, "stopped")]), standard_window())
    c, m = card["conductor"], moves(card)
    assert (c["status"], c["number"]) == ("none", 3) and c["why"] == "no open conductor tenure"
    assert m["ask"]["command"] == f"{e.OC_SH} ask ‹a worker's id from workers:› --max 540 --when-idle 300"
    assert "no Conductor (no open conductor tenure)" in m["tell"]["why"]
    assert not m["tell"]["open"] and not m["offer"]["open"] and m["resume"]["open"]
    both = window(session(OLD, f"{PROG}-002 · Program engagement", updated=2),
                  session(COND, f"{PROG}-003 · Program engagement", updated=9))
    live = card_for(look(rows=[row(2, OLD, "running"), row(3, COND, "stopped")]), both)
    assert (live["conductor"]["status"], live["conductor"]["number"]) == ("none", 3)   # never the older live row


def test_a_mid_turn_conductor_is_asked_with_when_idle(host):
    host[COND] = dict(MID_TURN)
    card = card_for(look(), standard_window())
    m = moves(card)
    assert card["conductor"]["status"] == "mid-turn"
    assert m["ask"]["command"].endswith("--max 540 --when-idle 300") and "mid-turn: --when-idle waits" in m["ask"]["note"]
    assert m["tell"]["open"] and not m["resume"]["open"]
    host[COND] = dict(BACKGROUND)
    assert card_for(look(), standard_window())["conductor"]["status"] == "background"


def test_a_company_facing_program_boom_carries_no_chinese(host):
    signal = "[ap:SWSMP1]"   # Sample Swarm, oc_view_research.NO_CHINESE_PROGRAMS
    card = card_for(look(ap=signal, handle=signal), window())
    assert card["company_facing"] and "company-facing: yes" in e.card_lines(card)
    assert moves(card)["boom"]["command"].endswith(' --keep-under "[ap:‹socket›]" --no-chinese')
    assert not moves(card_for(look(), window()))["boom"]["command"].endswith("--no-chinese")


def test_an_unreadable_source_is_unknown_never_a_guess(host):
    blind_look = look(card={"parts": None, "source": "unknown", "error": "cache read failed"})
    card = e.build_card(blind_look, None, rooms=Rooms(), window_error="the session inventory could not be read (boom)",
                        questions=lambda uuid: (_ for _ in ()).throw(OSError("disk")),
                        view=meta_for(blind_look, None).program(PROG))
    lines, m = e.card_lines(card), moves(card)
    assert card["conductor"]["status"] == "unknown"
    assert "workers: unknown (the session inventory could not be read (boom))" in lines
    assert "card: unknown (cache read failed)" in lines and "asked: unknown (disk)" in lines
    assert not m["resume"]["open"] and "UNKNOWN whether Conductor -003 is live" in m["resume"]["why"]
    assert not m["ask"]["open"] and not m["tell"]["open"] and not m["follow-up"]["open"]
    half = window(ok=False)   # the host did not answer in full: absent is unknown, not gone
    assert card_for(look(), half)["conductor"]["status"] == "unknown"
    blind = card_for(look(), standard_window(), rooms=Rooms({COND: None}))
    assert "room unknown (no measured model call yet)" in "\n".join(e.card_lines(blind))
    assert moves(blind)["ask"]["open"]   # an unknown room never closes a move


def test_the_workers_are_metas_members_never_a_title_rule_of_engages_own(host):
    """M4 (spec VXED27 §5): the card's sessions are Meta's members of the program (program(p).members, through the
    real Meta), each read from the NOW window. A session whose title leads with the program's handle while its launch
    stamp names another program is that program's (§4: the title only corroborates), so it is no worker here; with Meta
    unread the workers are unknown, never a guess."""
    stray = session("ses_stray0001", f"{PROG} ▸ stray", socket="[ap:SOCK09]", program="[ap:OTHER1]", updated=10)
    win = window(*standard_window().claude, *standard_window().sessions, stray)
    card = card_for(look(), win)
    assert [w["session"] for w in card["workers"]] == [WORK, HELP]
    blind = e.build_card(look(), win, rooms=Rooms(), questions=lambda uuid: [], view=None, view_error="no store")
    assert blind["workers"] == [] and blind["workers_unknown"] == "Meta could not answer (no store)"
    lines = e.card_lines(blind)
    assert "workers: unknown (Meta could not answer (no store))" in lines
    assert "conductor: unknown · Meta could not answer (no store)" in lines


def test_a_conductor_past_its_land_by_line_is_neither_asked_nor_offered(host):
    card = card_for(look(), window(session(COND, f"{PROG}-003 · x", updated=9)), rooms=Rooms({COND: FULL}))
    m = moves(card)
    assert not m["ask"]["open"] and "past its land-by line (70%)" in m["ask"]["why"] and "--force-context" in m["ask"]["why"]
    assert not m["offer"]["open"] and m["tell"]["open"]
    worker = card_for(look(), window(session(WORK, "w", socket="[ap:SOCK01]")), rooms=Rooms({WORK: FULL}))
    assert worker["workers"][0]["askable"] is False and "past its land-by line" in worker["workers"][0]["why"]


def test_a_quick_program_follow_up_writes_the_job_child_then_steers_and_a_halt_leads(host):
    quick = look(kind="quick", job="[ap:JOB001]", quick_state={"state": "halted", "question": "Which reading?"})
    quick["card"]["parts"]["owed"] = stamp(items=[{
        "owed_id": "reading", "text": "Which reading?", "state": "open", "owners": ["dan"],
        "action_kind": "decision"}])
    card = card_for(quick, standard_window())
    m = moves(card)
    assert card["state"]["text"] == "waiting on Dan: Which reading?"
    assert m["follow-up"]["command"] == f'{e.OC_SH} steer "{PROG}" --rules --file -'
    assert "`↪ Follow-up · ‹what›` child of the job [ap:JOB001]" in m["follow-up"]["first"]
    assert "waits behind its question" in m["follow-up"]["note"]
    gone = card_for({**quick, "quick_state": {"state": "done"}}, window())
    assert gone["state"]["text"] == "done" and moves(gone)["follow-up"]["command"].startswith(f'{e.OC_SH} launch "{PROG}" --resume')
    full_halt = look(card={"parts": {"purpose": stamp(text="p"), "result": stamp(text="r", state="halted"),
                                     "owed": stamp(items=[{"owed_id": "choice", "text": "Keep both?",
                                                           "state": "open", "owners": ["dan"],
                                                           "action_kind": "decision"}])}, "source": "room"})
    assert card_for(full_halt, standard_window())["state"]["text"] == "waiting on Dan: Keep both?"


def test_quick_waiting_question_comes_from_typed_owed_not_root_prose(host):
    quick = look(kind="quick", quick_state={"state": "halted", "question": "Stale root question"})
    quick["card"]["parts"]["owed"] = stamp(items=[{
        "owed_id": "timing", "text": "Approve cutover timing", "state": "open", "owners": ["dan"],
        "action_kind": "decision"}])
    assert card_for(quick, standard_window())["state"]["text"] == "waiting on Dan: Approve cutover timing"
    quick["card"]["parts"]["owed"]["items"] = []
    assert "Stale root question" not in card_for(quick, standard_window())["state"]["text"]


class Parsed(Exception):
    pass


FILL = {"‹socket›": "SOCK01", "‹provider/model›": "anthropic/claude-opus-5-5", "‹level›": "xhigh",
        "‹fresh|fork|scouted›": "fresh", "‹CODE›": "QUICK.seed", "‹job file›": "/tmp/job.md",
        "‹a worker's id from workers:›": WORK}


def parse(command, monkeypatch):
    """Run the command's own script's main up to its argparse, which must accept it (Parsed carries the namespace)."""
    for key, value in FILL.items():
        command = command.replace(key, value)
    argv = shlex.split(command)
    assert argv[:2] == ["bash", "/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh"]
    module = __import__("oc_" + argv[2])
    real = argparse.ArgumentParser.parse_args

    def capture(self, args=None, namespace=None):
        raise Parsed(real(self, args, namespace))
    with monkeypatch.context() as m:
        m.setattr(sys, "stdin", io.StringIO("A literal question\n"))
        m.setattr(argparse.ArgumentParser, "parse_args", capture)
        m.setattr(sys, "argv", [argv[2], *argv[3:]])
        with pytest.raises(Parsed) as caught:
            try:
                module.main(argv[3:])
            except TypeError:   # a main() that reads sys.argv itself
                module.main()
    return caught.value.args[0]


def test_every_printed_command_runs_as_printed(host, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    for name in ("A", "P", "T"):
        (tmp_path / name).write_text("A literal phrase", encoding="utf-8")
    sealed = {"state": "sealed", "why": "x"}
    cards = [card_for(look(), standard_window()), card_for(look(seal=sealed), standard_window()),
             card_for(look(), window(session(WORK, "w", socket="[ap:SOCK01]"))),
             card_for(look(kind="quick", job="[ap:JOB001]"), standard_window()),
             card_for(look(ap="[ap:SWSMP1]", handle="[ap:SWSMP1]"), window())]
    seen = set()
    for card in cards:
        for move in card["moves"]:
            if move["open"]:
                ns = parse(move["command"], monkeypatch)
                seen.add(move["move"])
                if move["move"] == "boom":
                    assert ns.hint == "A literal question\n" and ns.wait == 3000 and ns.keep_under == ["[ap:SOCK01]"]
                if move["move"] in ("ask", "offer"):
                    assert ns.max == 540 and ns.when_idle == 300 and ns.file == "-"
                if move["move"] == "resume":
                    assert ns.resume and ns.model == "anthropic/claude-opus-5-5" and ns.variant == "xhigh"
                if move["move"] == "reopen":
                    assert ns.reopen and ns.via == "manager"
    assert seen == set(e.MOVES)


def test_one_unreadable_handle_prints_one_line_and_the_others_print(host, monkeypatch, capsys):
    seen = []

    async def programs(handles):
        seen.append(handles)
        return [look(), {"handle": "[ap:NOSUCH]", "error": "could not be read (unreadable: did not resolve)"},
                {"handle": "abcd1234", "error": "is not a program root (no program_interface): a page"}][:len(handles)]
    monkeypatch.setattr(e, "read_programs", programs)
    monkeypatch.setattr(e, "inventory", lambda aps: (standard_window(), None))
    monkeypatch.setattr(e, "Rooms", Rooms)
    import oc_meta
    monkeypatch.setattr(oc_meta, "open_meta", lambda **_: meta_for(look(), standard_window()))   # the real Meta
    import oc_view_cache
    monkeypatch.setattr(oc_view_cache.Cache, "questions", lambda self, **k: [])
    assert e.main(["PROG01", "NOSUCH", "abcd1234"]) == 1
    assert seen == [[PROG, "[ap:NOSUCH]", "abcd1234"]]   # a bare core gains its brackets; anything else as given
    out = capsys.readouterr().out
    blocks = out.strip().split("\n\n")
    assert blocks[0].startswith(f"{PROG} · Program engagement · full\nstate: running")
    assert blocks[1] == "[ap:NOSUCH] · unresolved · could not be read (unreadable: did not resolve)"
    assert blocks[2] == "abcd1234 · unresolved · is not a program root (no program_interface): a page"
    assert e.main([PROG, "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert [d["resolved"] for d in data] == [True] and set(data[0]) >= {
        "handle", "uuid", "title", "kind", "root", "sealed", "state", "conductor", "workers", "workers_more", "card",
        "asked", "company_facing", "moves"}
    with pytest.raises(SystemExit) as bad:
        e.main([])
    assert bad.value.code == 2


def test_read_program_reads_typed_card_and_owed_without_card_mirror_reads(monkeypatch):
    import asyncio
    note = ("```yaml\nprogram_interface:\n  schema_version: 1\n  seal: null\n  sessions:\n    - number: 1\n"
            f"      execution: {{backend: claude, id: \"{COND}\"}}\n      state: running\n```\n\n"
            "```yaml\npolicy:\n  profile: quick\n  job: \"[ap:JOB001]\"\nquick_state:\n  state: running\n```\n")
    card_note = "**Purpose** · 2026-11-25 05:00 · Manager-Session-327\n\nEngage.\n\nKept by oc.sh card · a hand edit shows the next time the card is opened."
    calls = []

    class Wf:
        async def call(self, family, verb, params):
            calls.append((family, verb))
            if (family, verb) == ("node", "scry") and params["root_handle"] == PROG:
                return json.dumps({"root": {"id": "root-uuid", "name": f"{PROG} ⚡ QUICK PROGRAM · Engage it", "note": note}})
            if (family, verb) == ("glimpse", "run"):
                return json.dumps({"rows": [{"depth": 0, "uuid": "root-uuid", "name": "root"},
                                            {"depth": 1, "uuid": "card-uuid", "name": "📇 Card · Engage it #prog-card"}]})
            if (family, verb) == ("node", "scry") and params["root_handle"] == "card-uuid":
                return json.dumps({"root": {"id": "card-uuid", "name": "📇 Card", "note": card_note}})
            raise AssertionError((family, verb, params))

        async def read_note(self, handle):
            raise AssertionError("no seal pointer to read")
    monkeypatch.setattr("oc_seal_ledger.read", lambda: {})
    async def room_seal(*args):
        return "open", "Room reads the program unsealed"
    monkeypatch.setattr("oc_seal_status.sealed_now", room_seal)
    from engine.room import Room
    monkeypatch.setattr(Room, "open", classmethod(lambda cls: SimpleNamespace(
        program=lambda handle, **kw: {"ok": True, "data": {"kind": "quick"}},
        policy=lambda handle, **kw: {"ok": True, "data": {"kind": "quick", "policy": {"job": "[ap:JOB001]"}}},
        card=lambda handle: {"ok": True, "data": {"program": PROG, "kind": "quick",
                                                    "purpose_text": "Engage.", "purpose_at": 1795600000,
                                                    "purpose_by": "Manager", "updated_at": 1795600000}},
        owed=lambda **kw: {"ok": True, "items": [], "data": {"items": []}},
        reports=lambda **kw: {"ok": True, "items": [], "data": {"items": []}},
        store=SimpleNamespace(close=lambda: None))))
    monkeypatch.setattr(e, "_room_tenures", lambda program: [{"number": 1, "session": COND}])
    got = asyncio.run(e.read_program(Wf(), PROG))
    assert got["error"] is None and got["ap"] == PROG and got["kind"] == "quick" and got["job"] == "[ap:JOB001]"
    assert got["title"] == "Engage it" and got["seal"]["state"] == "open" and got["rows"][0]["number"] == 1
    assert got["card"]["source"] == "room" and got["card"]["parts"]["purpose"]["text"] == "Engage."
    assert calls == [("node", "scry")]  # root only; no Workflowy Card read


@pytest.mark.parametrize("owners,state,expected", [
    (["manager"], "open", None), (["conductor"], "open", None),
    (["dan"], "done", None), (["dan"], "withdrawn", None),
    (["dan"], "open", "Approve timing"),
    (["dan", "manager"], "open", "Approve timing"),
])
def test_owed_question_is_typed_and_formal_decisions_stay_first(owners, state, expected):
    card = {"owed": {"items": [{"owed_id": "timing", "text": "Approve timing", "owners": owners, "state": state}]}}
    assert e.owed_question(card) == expected
    assert e.owed_question(card, decisions=[{"id": "D-1", "decider": "dan"}]) == "D-1 · decider dan"
