"""Fake-only checks of the boom's program search (oc_view_find); no seat, model, Workflowy or live database.

Run through WSL pytest, selecting this file. Receipts and run files go to the test's own tmp_path.
"""
from __future__ import annotations

import io
import json
import re
import sqlite3
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_view  # noqa: E402
import oc_view_find as find  # noqa: E402

DAY = 86_400_000
NOW = time.time()
NOW_MS = NOW * 1000


@pytest.fixture(autouse=True)
def private_find_roots(tmp_path, monkeypatch):
    monkeypatch.setattr(find, "STATE", tmp_path / "state")
    monkeypatch.setattr(find, "SCRATCH", tmp_path / "scratch")
    monkeypatch.delenv(find.FIND_AGENT_ENV, raising=False)
    monkeypatch.delenv("OC_VIEW_NO_CHINESE", raising=False)


def history_db():
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE units (unit_key TEXT, kind TEXT, program_core TEXT, first_at INTEGER, last_at INTEGER, "
                "sessions INTEGER, sealed_at INTEGER, seal TEXT)")
    con.execute("CREATE TABLE sessions (program_core TEXT, title TEXT, manager_session TEXT, role TEXT, "
                "pruned_at INTEGER, created_at INTEGER)")
    con.executemany("INSERT INTO units VALUES (?,?,?,?,?,?,?,?)", [
        ("program:OLDOLD", "program", "OLDOLD", NOW_MS - 40 * DAY, NOW_MS - 39 * DAY, 2, NOW_MS - 30 * DAY, "[ap:SEAL01]"),
        ("program:LIVEXX", "program", "LIVEXX", NOW_MS - 3 * DAY, NOW_MS - 2 * DAY, 1, None, None),
        ("session:claude:cc-1", "session", None, NOW_MS - DAY, NOW_MS - DAY, 1, None, None)])
    con.executemany("INSERT INTO sessions VALUES (?,?,?,?,?,?)", [
        ("OLDOLD", "[ap:OLDOLD]-001 ▸ ⚡ quick worker · [ap:SOCK01] · QUICK · the worker", "057", "worker", 1, 1),
        ("OLDOLD", "[ap:OLDOLD]-001 - Proxy backoff for 429s", "057", "conductor", 2, 2),
        ("LIVEXX", "[ap:LIVEXX]-001 · ⚡ Boom wording for any program", "277", "conductor", None, 3),
        (None, "a Manager-direct quick seat", "277", "seat", None, 4)])
    return con


def test_history_programs_reads_program_units_only_with_trimming_and_titles():
    programs = find.history_programs(history_db())
    assert set(programs) == {"OLDOLD", "LIVEXX"}
    old = programs["OLDOLD"]
    assert (old["title"], old["ms"], old["conversations"], old["trimmed"]) == ("Proxy backoff for 429s", "57", 2, 2)
    assert programs["LIVEXX"]["title"] == "Boom wording for any program"
    assert programs["LIVEXX"]["trimmed"] == 0


ROOTS = """# [adee3c89] 🛰️ MANAGER SESSIONS — the human side #mgr-sessions
## [e48fa9bb] ARCHIVES #fog-dan--suppress ▸5 · desc:25899 · self:98B · tree:339.9MiB
### [8ae92924] 📦 Manager-Session-015 #wfy-ns--local #sift-sessions--expand ▸5 · desc:79 · self:162B · tree:985.1KiB
#### [ada987c2] [ap:J98KD3] 📦 🧰 PROGRAM: Manager-seat tooling — recent-N dock.peek #wfy-ns--local #prog-root #sift-programs--expand ▸4 · desc:1 · self:1B · tree:1B
## [9bc83af8] Manager-Session-274 #wfy-ns--local #sift-sessions--expand ▸58 · desc:3713 · self:57B · tree:60.7MiB
### [d21f8bf2] [ap:OVI6X6] ⚡ QUICK PROGRAM · Boom question fixes: fresh questions #wfy-ns--local #prog-root #sift-programs--expand ▸3 · desc:5 · self:4.7KiB · tree:78.5KiB
### [aaaaaaaa] [ap:NOTPRG] A node with #prog-root-like text ▸0 · desc:0 · self:1B · tree:1B
"""


def test_parse_roots_reads_titles_archive_marker_and_manager_session_never_a_kind():
    """A heading's words never say quick or full ([ap:72T3YU]): "🧰 PROGRAM" and "⚡ QUICK PROGRAM" read no kind."""
    roots = find.parse_roots(ROOTS)
    assert set(roots) == {"J98KD3", "OVI6X6"}
    assert roots["J98KD3"] == {"title": "Manager-seat tooling — recent-N dock.peek", "archived": True, "ms": "15"}
    assert roots["OVI6X6"] == {"title": "Boom question fixes: fresh questions", "archived": False, "ms": "274"}


def card(core, title, *, purpose, result=None, state="done", kind="quick", at=None, owed=()):
    at = (at or NOW_MS) / 1000
    return {"core": core, "title": title, "kind": kind, "purpose": {"text": purpose, "at": at, "by": "M"},
            "result": {"text": result, "at": at + 60, "by": "M", "state": state} if result else None,
            "owed": {"items": list(owed), "at": at, "by": "M"}}


def index_entries(**changes):
    history = find.history_programs(history_db())
    cards = {"LIVEXX": card("LIVEXX", "Boom wording", purpose="Make the boom read well for any program.",
                            result="Shipped.", at=NOW_MS - 3 * DAY),
             "NEWNEW": card("NEWNEW", "Program search", purpose="Find a program from last week.", at=NOW_MS - 3600_000)}
    live = {"NEWNEW": {"group": "running", "reason": "no result yet", "updated": NOW_MS - 60_000,
                       "first": NOW_MS - 3600_000, "busy": 2, "title": "Program search"}}
    roots = {"OLDOLD": {"title": "OpenCode proxy: back off 429s for 25 minutes", "kind": "full", "archived": True, "ms": "57"},
             "ROOTXX": {"title": "An early program", "kind": "full", "archived": True, "ms": "19"}}
    seals = {"OLDOLD": {"core": "OLDOLD", "sealed_at": NOW_MS - 30 * DAY, "seal": "[ap:SEAL01]"}}
    return find.program_index(history, cards, live, roots, seals=seals, **changes)


def test_u03_a_paused_program_is_paused_in_the_index_and_a_halt_still_needs_you(monkeypatch):
    """U03 §5.5 through the find index and the real Meta: a program Program Core's index reads paused is in the paused
    group, its line carrying ⏸ and its state '⏸ paused since ‹day›' (a live NOW row's paused group is kept as given);
    Needs you stays ✋ for a halted program nobody paused; every other program reads exactly as before."""
    import oc_meta
    import program_cards
    from test_engine_meta import C1, PAUSED, QUICK_NOTE, card as meta_card, meta_indexed, pause_block
    core, P = "PAUS01", "[ap:PAUS01]"
    meta = meta_indexed(roots={P: {"name": f"{P} Demo #prog", "note": QUICK_NOTE + pause_block()}},
                        claude=[meta_card(C1, program=P, title=f"{P}-001 · Demo", created=PAUSED - 3600)])
    assert [(c.handle, c.status) for c in meta.overview().programs] == [(P, "paused")]
    monkeypatch.setattr(oc_meta, "open_meta", lambda **_: meta)
    cards = {core: card(core, "Paused one", purpose="Hold the trial", at=NOW_MS - 4 * DAY),
             "HALT02": card("HALT02", "Halted one", purpose="Another", state="halted", at=NOW_MS - 4 * DAY),
             "DONE03": card("DONE03", "Done one", purpose="Ordinary", result="Shipped.", state="done",
                            at=NOW_MS - 4 * DAY)}
    live = {"LIVE04": {"group": "paused", "reason": "paused since Dec 5 · halted · May I?", "updated": NOW_MS - 60_000,
                       "first": NOW_MS - 3600_000, "busy": 0, "title": "From NOW"}}
    entries = {e["core"]: e for e in find.program_index({}, cards, live, {}, roots_known=False)}
    assert entries[core]["group"] == "paused" and entries["HALT02"]["group"] == "needs_you"
    assert entries["DONE03"]["group"] == "finished"                      # no pause: exactly as before
    assert entries["LIVE04"]["group"] == "paused"                        # NOW's own row is kept, not re-decided
    assert entries[core]["state"].endswith("⏸ paused since " + program_cards.since_day(PAUSED))
    assert find.index_line(entries[core]).startswith(f"[ap:{core}] · quick · ")
    assert "⏸ paused since " in find.index_line(entries[core])
    first = find.match_lines(1, {"core": core, "reason": "r", "entry": entries[core]}, now=NOW)[0]
    assert first.startswith(f"1. ⏸ [ap:{core}] Paused one · ")
    assert find.match_lines(2, {"core": "HALT02", "reason": "r", "entry": entries["HALT02"]}, now=NOW)[0].startswith(
        "2. ✋ [ap:HALT02] Halted one · ")
    assert "⏸ paused since Dec 5 · halted" in entries["LIVE04"]["state"]


def test_program_index_merges_sources_newest_first_undated_last():
    entries = index_entries()
    assert [e["core"] for e in entries] == ["NEWNEW", "LIVEXX", "OLDOLD", "ROOTXX"]
    new, live, old, early = entries
    assert new["group"] == "running" and new["state"].startswith("running now")
    assert (live["kind"], live["title"], live["group"]) == ("quick", "Boom wording", "finished")
    assert "done" in live["state"] and live["where"].startswith("conversations live")
    assert old["title"] == "OpenCode proxy: back off 429s for 25 minutes"   # the Workflowy root title wins
    assert old["trimmed"] and old["sealed"] == "completed"
    assert (new["reason"], old["reason"]) == ("no result yet", "sealed completed")   # the live row's, else group's
    assert old["where"] == "conversations trimmed · root 📦 archived"
    assert (early["last"], early["ms"], early["where"]) == (None, "19", "root 📦 archived")
    assert "no root under Manager Sessions" in live["where"]
    # quick or full: the card's recorded kind, else unknown: a cached root's kind (an old parse's title words) is never
    # read, and the index line says UNKNOWN
    assert (new["kind"], old["kind"], early["kind"]) == ("quick", None, None)
    assert find.index_line(early).startswith("[ap:ROOTXX] · UNKNOWN · MS-19 · ")
    assert "· kind UNKNOWN ·" in find.match_lines(1, {"core": "ROOTXX", "entry": early, "reason": "r"}, now=NOW)[0]


def test_program_index_since_keeps_the_window():
    entries = index_entries(since_ms=NOW_MS - 7 * DAY)
    assert [e["core"] for e in entries] == ["NEWNEW", "LIVEXX"]


def test_index_line_and_text_are_one_grep_friendly_line_per_program():
    entries = index_entries()
    line = find.index_line(entries[1])
    assert line.startswith("[ap:LIVEXX] · quick · MS-277 · ")
    assert re.search(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}(?: ET)? → (?:\d{4}-)?\d{2}-\d{2} \d{2}:\d{2} ET · ", line)
    assert "Boom wording ‖ Purpose: Make the boom read well for any program. ‖ Result: Shipped." in line
    text, recent = find.index_text(entries, notes=["Workflowy root titles unavailable"], now=NOW)
    lines = text.splitlines()
    assert recent == 2 and len(lines) == 3 + len(entries)
    assert lines[2].startswith("# Lines 4 to 5 are the 2 programs active in the last 7 days.")
    assert "Note: Workflowy root titles unavailable." in lines[2]
    assert lines[3].startswith("[ap:NEWNEW]") and lines[-1].startswith("[ap:ROOTXX]")
    assert "dates unknown" in lines[-1]


def uid(n):
    return f"{n:08x}-0000-4000-8000-000000000000"


FORK = "cc-c20d41f8-6bae-48b6-8d43-11917d48da24"
PAGE_NOTE = ("Created by quick fork worker \"Relay series: eight legs\" (" + FORK + ").\\n\\nROUTE: PROCEED\\nI compared "
             "it [ap:A1QQ7E].\\n\\nWorker: " + FORK + " · fork of Manager-Session-327 (cc-a188f2e3)\\n\\nPrograms:\\n"
             "- created [ap:QPROG1] · the relay leg-count change · quick program; its worker\\n- none · nothing else"
             "\\n\\nFor the human → [ap:HUMAN1]\\n\\n## Outcome: done [see below]")
RESULT_ROWS = [
    f"[{uid(1)}] [WG-1        ] ⦿ 🛰️ MANAGER SESSIONS — the human side #mgr-sessions [# 🛰️ MANAGER SESSIONS\\n\\nLong note]",
    f"[{uid(2)}] [WG-1.1      ]     ⦿ ARCHIVES #fog-dan--suppress ",
    f"[{uid(3)}] [WG-1.1.1    ]         ⦿ 📦 Manager-Session-241 #wfy-ns--local #sift-sessions--expand [Dock note]",
    f"[{uid(4)}] [WG-1.1.1.1  ]             • [ap:Y9JTNA] 📦 🚜 Forklift · Build oc.sh ask [Created by forklift "
    "\"Build oc.sh ask\" (cc-40712bff-4cf2-4005-8a8d-ec01ad83ee5d).\\n\\nROUTE: STEERED → [ap:7HM0UO] (absorbed)]",
    f"[{uid(5)}] [WG-1.1.1.2  ]             • [ap:DEAD01] 📦 🍴 Result · A fork that died [Created by quick fork worker "
    "\"A fork that died\" (ses_abcdefghijklmnopqrstuv).]",
    f"[{uid(6)}] [WG-1.1.1.3  ]             ⦿ [ap:QUICK1] 📦 ⚡ QUICK · a Manager-direct quick job [its prompt]",
    f"[{uid(7)}] [WG-1.1.1.3.1]                 • 📦 🗣️ For the human · a quick job #prog-human [not a fork's]",
    f"[{uid(8)}] [WG-1.2      ]     ⦿ Manager-Session-327 #wfy-ns--local #sift-sessions--expand",
    f"[{uid(9)}] [WG-1.2.1    ]         ⦿ [ap:FRL5DN] 🍴 Result · Relay series: eight legs for [ap:A1QQ7E] "
    f"#sift-programs--expand [{PAGE_NOTE}]",
    f"[{uid(10)}] [WG-1.2.1.1  ]             • [ap:HUMAN1] 🗣️ For the human · Relay series: eight legs #prog-human "
    "[Relay series can now run eight legs.\\nA second line.\\n\\nFull record → [ap:FRL5DN]]",
]


def test_parse_results_reads_pages_by_title_their_report_and_human_child():
    pages = find.parse_results(RESULT_ROWS)
    assert set(pages) == {"Y9JTNA", "DEAD01", "FRL5DN"}
    page = pages["FRL5DN"]
    assert (page["kind"], page["title"], page["archived"], page["ms"], page["fork"]) == (
        "fork", "Relay series: eight legs for [ap:A1QQ7E]", False, "327", FORK)
    assert page["route"] == "PROCEED" and page["humanHandle"] == "[ap:HUMAN1]" and page["uuid"] == uid(9)
    assert page["programs"] == ["created [ap:QPROG1] · the relay leg-count change · quick program; its worker",
                                "none · nothing else"]
    assert page["human"] == "Relay series can now run eight legs.\nA second line."
    old = pages["Y9JTNA"]   # before F1: untagged, no human child, no Programs block; its session from the heading
    assert (old["kind"], old["archived"], old["ms"], old["fork"], old["programs"], old["human"]) == (
        "forklift", True, "241", "cc-40712bff-4cf2-4005-8a8d-ec01ad83ee5d", [], None)
    assert old["route"] == "STEERED → [ap:7HM0UO] (absorbed)"
    assert pages["DEAD01"]["reported"] is False and pages["FRL5DN"]["reported"] is True


def test_result_rows_join_the_index_dated_by_history_and_print_as_a_programs_do():
    con = sqlite3.connect(":memory:")
    con.execute("CREATE TABLE sessions (id TEXT, created_at INTEGER, last_at INTEGER)")
    con.execute("INSERT INTO sessions VALUES (?,?,?)", (FORK, NOW_MS - 2 * 3600_000, NOW_MS - 3600_000))
    pages = find.parse_results(RESULT_ROWS)
    dates = find.fork_dates(con, [p["fork"] for p in pages.values()])
    assert dates == {FORK: (NOW_MS - 2 * 3600_000, NOW_MS - 3600_000)}
    results = find.result_index(pages, dates)
    assert [e["core"] for e in results] == ["FRL5DN", "DEAD01", "Y9JTNA"]   # undated last
    assert all(e["type"] == "result" for e in results)
    entries = find.merged_index(index_entries(), results)
    assert [e["core"] for e in entries][:2] == ["NEWNEW", "FRL5DN"]
    line = find.index_line(entries[1])
    assert line.startswith("[ap:FRL5DN] · fork result · MS-327 · ") and "ROUTE PROCEED · page live" in line
    assert "‖ For the human: Relay series can now run eight legs. A second line." in line
    assert "‖ Programs: created [ap:QPROG1] · the relay leg-count change" in line
    dead = next(e for e in entries if e["core"] == "DEAD01")
    assert "no report: the fork died before writing one" in find.index_line(dead)
    text, recent = find.index_text(entries, now=NOW)
    lines = text.splitlines()
    assert lines[0].startswith("# Program index · 4 programs and 3 fork results")
    assert find.RESULT_LINE in lines[1]
    assert lines[2].startswith(f"# Lines 4 to {recent + 3} are the {recent} programs and fork results active")
    match = find.match_lines(1, {"core": "FRL5DN", "reason": "the leg cap", "entry": entries[1]}, now=NOW)
    assert match[0].startswith("1. 🍴 [ap:FRL5DN] Relay series: eight legs for [ap:A1QQ7E] · fork result · MS-327 · ")
    assert "(last active 1h ago)" in match[0]
    assert match[2] == "   🗣️ For the human: Relay series can now run eight legs. A second line."
    assert match[3].startswith("   Programs: created [ap:QPROG1]")
    assert match[-1] == ('   look closer: oc.sh view "[ap:FRL5DN]" · oc.sh human "[ap:FRL5DN]" · '
                         f'oc.sh ask {FORK} (the fork still holds its context)')
    forklift = find.match_lines(2, {"core": "Y9JTNA", "reason": "r", "entry": next(e for e in entries if e["core"] == "Y9JTNA")})
    assert forklift[0].startswith("2. 🚜 [ap:Y9JTNA] Build oc.sh ask · forklift result · MS-241 · dates unknown")


def test_program_index_callers_never_receive_a_result_page():
    """NOW's trimmed rows and usage names call program_index and read cached_roots: result pages stay apart."""
    entries = index_entries()
    assert all(e.get("type") != "result" for e in entries)
    find._save(find.STATE / "roots.json", {"at": NOW, "roots": {"OLDOLD": {"title": "t", "kind": "full"}}})
    find._save(find.STATE / "results.json", {"at": NOW, "pages": find.parse_results(RESULT_ROWS)})
    assert set(find.cached_roots()) == {"OLDOLD"} and set(find.cached_results()) == {"Y9JTNA", "DEAD01", "FRL5DN"}


class FakeWorkflowy:
    def __init__(self, reply=None, error=None):
        self.reply, self.error, self.calls = reply, error, []

    async def call(self, family, verb, params):
        self.calls.append((family, verb, params))
        if self.error:
            raise self.error
        return self.reply


def test_read_results_is_one_cached_archive_inclusive_sift(monkeypatch):
    import asyncio
    wf = FakeWorkflowy(json.dumps({"success": True, "preview_tree": RESULT_ROWS}))
    pages, note = asyncio.run(find.read_results(wf, now=NOW))
    assert note is None and set(pages) == {"Y9JTNA", "DEAD01", "FRL5DN"}
    family, verb, params = wf.calls[0]
    assert (family, verb, params["lens"], params["include_archives"], params["headings_only"]) == (
        "slice_group", "sift", find.SESSIONS_LENS, True, False)
    assert params["query"] == find.RESULTS_QUERY and params["query_mode"] == "regex"
    asyncio.run(find.read_results(wf, now=NOW + 60))
    assert len(wf.calls) == 1   # kept six hours, like the root titles
    broken = FakeWorkflowy(error=RuntimeError("daemon down"))
    pages, note = asyncio.run(find.read_results(broken, now=NOW + find.ROOTS_SECONDS + 1))
    assert set(pages) == {"Y9JTNA", "DEAD01", "FRL5DN"} and note.startswith("fork result pages from ")


def test_find_prompt_allows_a_result_page_answer_only_when_the_index_has_some():
    prompt = find.find_prompt("the relay leg change", index_path="i", answer_path="a", programs=500, recent=10,
                              results=40)
    assert "500 programs and 40 fork results" in prompt and find.SESSIONS_LENS in prompt
    assert "a Manager fork's result page (🍴 Result or 🚜 Forklift)" in prompt
    assert "a fork result's line takes its page's [ap:CORE]" in prompt
    plain = find.find_prompt("q", index_path="i", answer_path="a", programs=500, recent=10)
    assert "Programs only" in plain and find.SESSIONS_LENS not in plain


class FakeView:
    """oc_view.Workflowy for the named view: read_note answers from `notes`, anything else is unreadable."""
    notes = {}
    reads = []

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def read_note(self, handle):
        FakeView.reads.append(handle)
        if handle not in FakeView.notes:
            raise RuntimeError("not found")
        return FakeView.notes[handle]


@pytest.fixture
def result_page(monkeypatch):
    FakeView.reads = []
    FakeView.notes = {
        "[ap:FRL5DN]": ("[name: not editable] [ap:FRL5DN] 🍴 Result · Relay series: eight legs #sift-programs--expand",
                        PAGE_NOTE.replace("\\n", "\n")),
        "[ap:HUMAN1]": ("[name: not editable] [ap:HUMAN1] 🗣️ For the human · Relay series: eight legs #prog-human",
                        "Relay series can now run eight legs.\n\nFull record → [ap:FRL5DN]"),
        "[ap:PROGRM]": ("[name: not editable] [ap:PROGRM] ⚡ QUICK PROGRAM · something #prog-root", "")}
    monkeypatch.setattr(oc_view, "Workflowy", FakeView)
    monkeypatch.setattr(find, "read_fork_dates", lambda forks: {FORK: (NOW_MS - 7200_000, NOW_MS - 3600_000)})
    monkeypatch.setattr(oc_view, "history", lambda sid: [
        {"type": "assistant", "time": {"created": NOW_MS - 3600_000},
         "content": [{"type": "text", "text": "[ap:FRL5DN]\nDone: the cap is eight."}]}])
    return FakeView


def test_result_view_targets_know_a_page_by_title_from_the_cache_or_one_read(result_page, monkeypatch):
    import asyncio
    import program_cards
    monkeypatch.setattr(program_cards.ProgramCards, "load", lambda self, core: None)
    find._save(find.STATE / "roots.json", {"at": NOW, "roots": {"KNOWNP": {"title": "a program"}}})
    assert asyncio.run(oc_view.result_view_targets(["[ap:FRL5DN]", "[ap:KNOWNP]", "[ap:PROGRM]"])) == ["[ap:FRL5DN]"]
    assert result_page.reads == ["[ap:FRL5DN]", "[ap:PROGRM]"]   # the known program root is never read
    result_page.reads = []
    find._save(find.STATE / "results.json", {"at": NOW, "pages": find.parse_results(RESULT_ROWS)})
    assert asyncio.run(oc_view.result_view_targets(["[ap:FRL5DN]"])) == ["[ap:FRL5DN]"] and result_page.reads == []
    assert asyncio.run(oc_view.result_view_targets(["[ap:ZZZZZZ]"], no_workflowy=True)) == []


def test_named_view_of_a_result_page_shows_the_forks_record_read_only(result_page, capsys):
    import asyncio
    args = SimpleNamespace(json=False, hint=None)
    assert asyncio.run(oc_view.run_result_pages(args, ["[ap:FRL5DN]"])) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == "🍴 Fork result [ap:FRL5DN] · Relay series: eight legs"
    assert out[1].startswith(f"   fork {FORK} · Manager-Session-327 · ") and out[1].endswith(" · page live")
    assert "   ROUTE: PROCEED" in out and "   - created [ap:QPROG1] · the relay leg-count change · quick program; its worker" in out
    assert "🗣️ For the human [ap:HUMAN1]:" in out and "   Relay series can now run eight legs." in out
    assert any(line.startswith(f"Its last words ({FORK}") for line in out) and "   Done: the cap is eight." in out
    assert out[-1] == (f'Look closer: oc.sh human "[ap:FRL5DN]" · oc.sh ask {FORK} (the fork still holds its context) · '
                       'node read "[ap:FRL5DN]" for the whole report')
    assert not any("ask" in line and "--when-idle" in line for line in out)


def test_a_question_about_a_result_page_says_to_ask_the_fork(result_page, capsys):
    import asyncio
    assert asyncio.run(oc_view.run_result_pages(SimpleNamespace(json=False, hint="why eight?"), ["[ap:FRL5DN]"])) == 0
    last = capsys.readouterr().out.splitlines()[-1]
    assert last.startswith("A question about a fork's result goes to the fork itself") and f"ask {FORK} --max 540" in last
    assert asyncio.run(oc_view.run_result_pages(SimpleNamespace(json=True, hint=None), ["[ap:FRL5DN]"])) == 0
    page = json.loads(capsys.readouterr().out)["resultPages"][0]
    assert (page["handle"], page["fork"], page["humanHandle"], page["last"]) == (
        "[ap:FRL5DN]", FORK, "[ap:HUMAN1]", NOW_MS - 3600_000)


def test_main_routes_a_result_page_before_the_program_path(monkeypatch):
    seen = {}

    async def targets(handles, **kwargs):
        return [h for h in handles if h == "[ap:FRL5DN]"]

    async def view(args, handles):
        seen["view"] = (handles, args.hint)
        return 0

    async def never(args):
        raise AssertionError("the program path ran")
    import oc_view_now
    monkeypatch.setattr(oc_view, "result_view_targets", targets)
    monkeypatch.setattr(oc_view, "run_result_pages", view)
    monkeypatch.setattr(oc_view_now, "run_now", never)
    monkeypatch.setattr(oc_view, "run", never)
    for argv, hint in ((["[ap:FRL5DN]"], None), (["[ap:FRL5DN]", "-v", "--no-summary"], None),
                       (["[ap:FRL5DN]", "-v", "--hint", "why eight?"], "why eight?")):
        with pytest.raises(SystemExit) as exit_:
            oc_view.main(argv)
        assert exit_.value.code == 0 and seen.pop("view") == (["[ap:FRL5DN]"], hint)
    with pytest.raises(SystemExit) as exit_:
        oc_view.main(["[ap:FRL5DN]", "[ap:OTHER1]", "-v"])
    assert exit_.value.code == 2


def test_parse_answer_reads_match_and_none_lines():
    text = ("Here is what I found:\n- match [ap:abc123] · the proxy backoff program\nmatch [AP:ABC123] dup\n"
            "match [ap:XYZ789]: the earlier attempt\nnone · ignored once matches exist\n")
    matches, none = find.parse_answer(text)
    assert matches == [("ABC123", "the proxy backoff program"), ("XYZ789", "the earlier attempt")]
    assert find.parse_answer("none · nothing about phones")[0] == []
    assert find.parse_answer("none · nothing about phones")[1] == "nothing about phones"
    many = "\n".join(f"match [ap:AAAAA{i}] · {i}" for i in range(8))
    assert len(find.parse_answer(many)[0]) == find.MATCHES_MAX


def test_match_lines_offer_ask_only_while_conversations_live():
    entries = {e["core"]: e for e in index_entries()}
    old = find.match_lines(1, {"core": "OLDOLD", "reason": "backed off 429s", "entry": entries["OLDOLD"]}, now=NOW)
    # no card records its kind, and its root title's words never do ([ap:72T3YU])
    assert old[0].startswith("1. ✓ [ap:OLDOLD] OpenCode proxy: back off 429s for 25 minutes · kind UNKNOWN · MS-57 · ")
    assert " ET (last active " in old[0]
    assert old[1] == "   why: backed off 429s"
    assert old[-1] == '   look closer: oc.sh view "[ap:OLDOLD]" -v · (no ask: its conversations were trimmed)'
    live = find.match_lines(2, {"core": "LIVEXX", "reason": "wording", "entry": entries["LIVEXX"]}, now=NOW)
    assert any(line.startswith("   📇 Purpose: Make the boom") for line in live)
    assert live[-1] == ('   look closer: oc.sh view "[ap:LIVEXX]" -v · oc.sh card "[ap:LIVEXX]" --show · '
                        'oc.sh ask "[ap:LIVEXX]"')
    unknown = find.match_lines(3, {"core": "ELSEWH", "reason": "found by sift", "entry": None})
    assert "not in the index" in unknown[0]


def test_find_prompt_carries_the_question_verbatim_and_the_paths():
    prompt = find.find_prompt('the "proxy" thing\nfrom October', index_path="/x/program-index.txt",
                              answer_path="/x/answer.txt", programs=500, recent=120, no_chinese=True)
    assert json.dumps('the "proxy" thing\nfrom October', ensure_ascii=False) in prompt
    assert "/x/program-index.txt" in prompt and "/x/answer.txt" in prompt
    assert "Lines 4 to 123 are the 120 programs active in the last 7 days." in prompt
    assert "include_archives: true" in prompt and find.PROGRAMS_LENS in prompt
    assert "No Chinese model may run for this search" in prompt
    assert "No Chinese model" not in find.find_prompt("q", index_path="i", answer_path="a", programs=1, recent=0)


def test_find_agent_choice_defaults_warns_and_honours_the_no_chinese_rule(monkeypatch, capsys):
    import oc_view_research as research
    registered = {"quick-ds41go-flash", "quick-haiku55-high", "quick-opus55-high"}
    monkeypatch.setattr(research, "_registered_quick", lambda agent: agent in registered)
    monkeypatch.setattr(research, "non_chinese_agent", lambda agent: agent in {"quick-haiku55-high", "quick-opus55-high"})
    assert find.find_agent_choice() == "quick-ds41go-flash"
    assert find.find_agent_choice("quick-opus55-high") == "quick-opus55-high"
    assert find.find_agent_choice("quick-nope") == "quick-ds41go-flash"
    assert "not a registered quick agent" in capsys.readouterr().err
    assert find.find_agent_choice(no_chinese=True) == "quick-haiku55-high"
    assert find.find_agent_choice("quick-ds41go-flash", no_chinese=True) == "quick-haiku55-high"
    monkeypatch.setenv(find.FIND_AGENT_ENV, "quick-opus55-high")
    assert find.find_agent_choice() == "quick-opus55-high"


def test_launch_finder_falls_back_once_on_a_start_refusal(monkeypatch):
    import oc_view_research as research
    monkeypatch.setattr(research, "_registered_quick", lambda agent: True)
    monkeypatch.setattr(research, "research_launch", lambda agent: {"agent": agent, "model": f"m/{agent}", "variant": None})
    started = []

    def start_one(launch, **kwargs):
        started.append(launch["agent"])
        if launch["agent"] == "quick-ds41go-flash":
            raise SystemExit("❌ creating the quick session → 429: at capacity")
        return "ses_fallback"
    monkeypatch.setattr(research, "_start_one", start_one)
    sid, launch = find.launch_finder("quick-ds41go-flash", socket="[ap:SOCKET]", title="t", log_path="/dev/null")
    assert (sid, started, launch["fallback"], launch["requested"]) == (
        "ses_fallback", ["quick-ds41go-flash", "quick-ds41-flash"], True, "quick-ds41go-flash")


def test_launch_finder_falls_back_once_from_the_no_chinese_agent_to_the_sol61_twin(monkeypatch):
    import oc_view_research as research
    monkeypatch.setattr(research, "_registered_quick", lambda agent: True)
    monkeypatch.setattr(research, "research_launch", lambda agent: {"agent": agent, "model": f"m/{agent}", "variant": None})
    started = []

    def start_one(launch, **kwargs):
        started.append(launch["agent"])
        if launch["agent"] == "quick-haiku55-high":
            raise SystemExit("❌ creating the quick session → 429: at capacity")
        return "ses_fallback"
    monkeypatch.setattr(research, "_start_one", start_one)
    sid, launch = find.launch_finder("quick-haiku55-high", socket="[ap:SOCKET]", title="t", log_path="/dev/null")
    assert (sid, started, launch["fallback"], launch["requested"]) == (
        "ses_fallback", ["quick-haiku55-high", "quick-sol61-medium"], True, "quick-haiku55-high")


def run_main(monkeypatch, argv, stdin=""):
    seen = {}

    def fake(args):
        seen["args"] = args
        return 0
    import oc_view_find
    monkeypatch.setattr(oc_view_find, "run_find", fake)
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    with pytest.raises(SystemExit) as exit_:
        oc_view.main(argv)
    return exit_.value.code, seen.get("args")


def test_main_routes_find_and_its_wait_on(monkeypatch):
    code, args = run_main(monkeypatch, ["--find", "the proxy 429 program\r\n", "--since", "30d", "--find-agent", "quick-opus55-high"])
    assert (code, args.find, args.since, args.find_agent) == (0, "the proxy 429 program", "30d", "quick-opus55-high")
    code, args = run_main(monkeypatch, ["--find", "-", "--wait", "0"], stdin="a question\non stdin\n")
    assert (code, args.find, args.wait) == (0, "a question\non stdin", 0)
    code, args = run_main(monkeypatch, ["--wait-on", "find-0123456789ab"])
    assert code == 0 and args.find is None and args.wait_on == ["find-0123456789ab"]


@pytest.mark.parametrize("argv", [["--find", "q", "-v"], ["--find", "q", "--json"], ["--find", "two", "words"],
                                  ["--find", "q", "--hint", "x"], ["--find", "   "], ["--find-agent", "quick-opus55-high"],
                                  ["--find", "q", "--since", "soon"], ["--wait-on", "find-0123456789ab", "--wait-on", "abc"]])
def test_main_refuses_find_combinations(monkeypatch, argv):
    code, args = run_main(monkeypatch, argv)
    assert code == 2 and args is None


def find_args(**changes):
    return SimpleNamespace(**{"find": "the proxy 429 program", "find_agent": None, "since": None, "wait": 5,
                              "wait_on": None, "refresh": False, "no_chinese": False, **changes})


@pytest.fixture
def fake_seat(monkeypatch):
    """start_find without an index, socket or seat; wait_seat answers from `state`."""
    state = {"starts": 0, "wait": 0, "answer": "match [ap:OLDOLD] · it backed off 429s\n"}
    entries = index_entries()

    async def start(run, *, refresh=False):
        state["starts"] += 1
        scratch = Path(run["scratch"])
        scratch.mkdir(parents=True)
        find._save(scratch / "program-index.json", {"entries": entries})
        return find.save_run(run, state="searching", sessionId="ses_finder", socket="[ap:FINDER]",
                             indexPath=str(scratch / "program-index.txt"), answerPath=str(scratch / "answer.txt"),
                             logPath=str(scratch / "finder.log"), investigator={"agent": run["agent"], "model": "go/deepseek"},
                             index={"programs": len(entries), "notes": []})

    def wait(run, seconds):
        if state["wait"] == 0 and seconds > 0 and state["answer"]:
            Path(run["answerPath"]).write_text(state["answer"], encoding="utf-8")
        return state["wait"] if seconds > 0 else 2
    monkeypatch.setattr(find, "start_find", start)
    monkeypatch.setattr(find, "wait_seat", wait)
    return state


def test_run_find_answers_then_reuses_within_the_hour(fake_seat, capsys):
    assert find.run_find(find_args()) == 0
    out = capsys.readouterr().out
    assert "FIND · “the proxy 429 program” · 1 match · 4 programs indexed" in out
    assert "1. ✓ [ap:OLDOLD] OpenCode proxy: back off 429s" in out and "why: it backed off 429s" in out
    assert find.run_find(find_args()) == 0
    assert fake_seat["starts"] == 1 and "reused (--refresh searches again)" in capsys.readouterr().out
    assert find.run_find(find_args(refresh=True)) == 0
    assert fake_seat["starts"] == 2


def test_run_find_still_searching_prints_one_wait_on_line_and_resumes(fake_seat, capsys):
    fake_seat["wait"] = 2
    assert find.run_find(find_args()) == 2
    line = capsys.readouterr().out
    run_id = line.split("--wait-on ")[1].split()[0]
    assert run_id.startswith("find-") and "never resending the question" in line
    assert find.run_find(find_args()) == 2   # the same question joins the search still running
    assert fake_seat["starts"] == 1
    fake_seat["wait"] = 0
    capsys.readouterr()
    assert find.run_find(find_args(find=None, wait_on=[run_id])) == 0
    assert "1 match" in capsys.readouterr().out


def test_a_managers_foreground_find_wait_stops_early_and_says_background(fake_seat, capsys, monkeypatch):
    import oc_view_now
    waited = []
    monkeypatch.setattr(oc_view_now, "manager_call", lambda wait, **kw: {"runtime": "claude", "foreground": True})
    monkeypatch.setattr(find, "wait_seat", lambda run, seconds: waited.append(seconds) or 2)
    assert find.run_find(find_args(wait=540)) == 0
    line = capsys.readouterr().out
    assert waited == [30] and "--wait 3000` with Bash run_in_background: true" in line and "stops at 30 s" in line


def test_manager_background_search_and_reattach_end_cleanly_but_a_broken_finder_does_not(fake_seat, capsys, monkeypatch):
    import oc_view_now
    monkeypatch.setattr(oc_view_now, "manager_call", lambda *a, **k: {"runtime": "opencode", "foreground": False})
    fake_seat["wait"] = 2
    assert find.run_find(find_args(wait=0)) == 0
    out = capsys.readouterr().out
    assert out.startswith("⏳ Still searching") and "failed" not in out and "exit 2" not in out
    run_id = out.split("--wait-on ")[1].split()[0]
    assert find.run_find(find_args(find=None, wait_on=[run_id], wait=0)) == 0
    fake_seat["wait"] = 0
    fake_seat["answer"] = ""
    assert find.run_find(find_args(find="a broken finder")) == 1


def test_run_find_reports_none_and_a_missing_answer(fake_seat, capsys):
    fake_seat["answer"] = "none · nothing about phones or Tailscale\n"
    assert find.run_find(find_args(find="the phone thing")) == 0
    out = capsys.readouterr().out
    assert "no program clearly matches" in out and "searched: nothing about phones or Tailscale" in out
    fake_seat["answer"] = ""
    assert find.run_find(find_args(find="another question")) == 1
    assert "failed: The finder ended with no answer file" in capsys.readouterr().out


def test_sweep_removes_week_old_receipts_and_their_run_folders(tmp_path):
    old = find.save_run({"runId": "find-000000000001", "state": "ready", "startedAt": NOW - 9 * 86400,
                         "finishedAt": NOW - 8 * 86400, "scratch": str(find.SCRATCH / "find-000000000001")})
    Path(old["scratch"]).mkdir(parents=True)
    keep = find.save_run({"runId": "find-000000000002", "state": "ready", "startedAt": NOW, "finishedAt": NOW})
    assert find.sweep(force=True) == 1
    assert not Path(old["scratch"]).exists()
    assert find.load_run(keep["runId"]) and not find.load_run(old["runId"])
