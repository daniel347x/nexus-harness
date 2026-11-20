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


def test_parse_roots_reads_titles_kind_archive_marker_and_manager_session():
    roots = find.parse_roots(ROOTS)
    assert set(roots) == {"J98KD3", "OVI6X6"}
    assert roots["J98KD3"] == {"title": "Manager-seat tooling — recent-N dock.peek", "kind": "full", "archived": True, "ms": "15"}
    assert roots["OVI6X6"] == {"title": "Boom question fixes: fresh questions", "kind": "quick", "archived": False, "ms": "274"}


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
    assert old[0].startswith("1. ✓ [ap:OLDOLD] OpenCode proxy: back off 429s for 25 minutes · full · MS-57 · ")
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


def test_launch_finder_falls_back_once_from_the_no_chinese_agent_to_the_sol62_twin(monkeypatch):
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
        "ses_fallback", ["quick-haiku55-high", "quick-sol62-medium"], True, "quick-haiku55-high")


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
