"""Stored stream clocks, not token-rate estimates; offline phase-view and peek-duration regressions."""
import json
import sqlite3

import pytest

import oc_peek
import oc_telemetry as T


def step(parts, start=1000, end=2400, idx=1):
    return T.oc_step(idx, f"msg_{idx}", "assistant", start,
                     {"time": {"created": start, "streamed": end - 50 if end else None, "completed": end},
                      "content": parts})


def reasoning(a, b):
    return {"type": "reasoning", "time": {"created": a, "completed": b}}


def tool(a, b, c):
    return {"type": "tool", "name": "shell", "time": {"created": a, "ran": b, "completed": c},
            "state": {"input": {"command": "true"}}}


def test_reasoning_union_and_last_reasoning_to_arguments_complete():
    s = step([reasoning(1100, 1400), reasoning(1300, 1500), tool(1501, 1800, 2300)])
    r = T.phase_step(s)
    assert r["ms"] == dict(wait=100, thinking=400, writing=300, execution=500, other=100)
    assert r["wall_ms"] == 1400 and r["overlap_ms"] == 0 and not r["flags"]
    assert r["shares"]["thinking"] == 400 / 1400
    assert sum(r["shares"].values()) == pytest.approx(1)
    assert s["clock"]["parts"][2] == {"type": "tool", "created": 1501, "ran": 1800, "completed": 2300}
    assert "state" not in s["clock"]["parts"][2]  # clock cache never duplicates the call's body


def test_execution_union_not_sum_and_overlap_with_later_arguments_is_explicit():
    r = T.phase_step(step([reasoning(1100, 1300), tool(1300, 1500, 2100), tool(1501, 1800, 2300)]))
    assert r["ms"] == dict(wait=100, thinking=200, writing=500, execution=800, other=100)
    assert r["overlap_ms"] == 300
    total = T.phase_totals([r])
    assert total["ms"] == r["ms"] and total["overlap_ms"] == 300
    assert sum(total["ms"].values()) == total["wall_ms"] + total["overlap_ms"]


def test_single_call_without_reasoning_has_observed_argument_writing_time():
    r = T.phase_step(step([tool(1300, 1800, 2300)]))
    assert r["ms"] == dict(wait=300, thinking=0, writing=500, execution=500, other=100)
    assert not r["flags"]


def test_multiple_calls_without_reasoning_are_counted_not_split_by_guessing():
    r = T.phase_step(step([tool(1300, 1500, 2100), tool(1501, 1800, 2300)]))
    assert r["ms"]["wait"] == 300 and r["ms"]["writing"] is None
    assert r["shares"]["writing"] is None and r["flags"] == ["unseparable"]
    assert r["ms"]["execution"] == 800
    total = T.phase_totals([r])
    assert total["counts"]["unseparable"] == 1 and total["ms"]["writing"] == 0
    assert total["ms"]["other"] == 300


def test_stream_end_is_not_first_text_byte_and_text_is_not_tool_call_writing():
    r = T.phase_step(step([{"type": "text", "text": "done"}]))
    assert r["ms"] == dict(wait=None, thinking=0, writing=0, execution=0, other=1400)
    assert r["flags"] == ["missing_first_output"]
    timed = T.phase_step(step([{"type": "text", "time": {"created": 1100, "completed": 2000}}]))
    assert timed["ms"] == dict(wait=100, thinking=0, writing=0, execution=0, other=1300)


def test_missing_clocks_are_unknown_and_incomplete_steps_are_never_extrapolated():
    unfinished = T.phase_step(step([tool(1300, 1800, None)], end=None))
    assert unfinished["wall_ms"] is None and unfinished["flags"] == ["incomplete"]
    assert all(v is None for v in unfinished["ms"].values())
    missing = T.phase_step(step([reasoning(1100, None), tool(1300, 1800, None)]))
    assert missing["ms"]["thinking"] is None and missing["ms"]["execution"] is None
    assert missing["ms"]["writing"] is None
    assert set(missing["flags"]) == {"missing_reasoning_time", "missing_tool_time"}
    total = T.phase_totals([missing, unfinished])
    assert total["steps"] == 2 and total["completed"] == 1 and total["counts"]["incomplete"] == 1
    assert total["ms"]["other"] == 1300
    invalid = T.phase_step({"i": 0, "clock": {"created": "bad", "completed": 2000}})
    assert invalid["flags"] == ["missing_step_time"] and invalid["start"] is None


def test_interleaved_reasoning_does_not_create_a_negative_writing_span():
    r = T.phase_step(step([reasoning(1100, 2000), tool(1300, 1800, 2300)]))
    assert r["ms"]["writing"] is None and r["flags"] == ["interleaved_reasoning"]
    assert r["ms"]["thinking"] == 900 and r["ms"]["execution"] == 500


def test_totals_include_gaps_but_not_a_sum_of_parallel_tools_or_steps():
    a = T.phase_step(step([reasoning(1100, 1400), tool(1400, 1800, 2300)]))
    b = T.phase_step(step([tool(10000, 10500, 11000)], start=9900, end=11100, idx=2))
    total = T.phase_totals([a, b])
    assert total["wall_ms"] == 10100  # first request to final completion, including 7500 ms between steps
    assert total["ms"]["other"] == 7700
    assert T.phase_totals([a, a])["ms"] == a["ms"]  # overlapping clocks cannot double-count wall time
    summed = T.phase_sum([total, total])
    assert summed["wall_ms"] == 20200 and summed["ms"]["execution"] == 2000
    assert T.phase_totals([])["shares"]["other"] is None


def test_real_cut2b_seq2359_timestamp_geometry():
    # [ap:H8JUSO] one real Sol step, frozen clocks only (no prompt, arguments or outputs).
    pairs = [(1792628322824, 1792628330420), (1792628330457, 1792628337979),
             (1792628338015, 1792628345612), (1792628345643, 1792628353589),
             (1792628353594, 1792628362625), (1792628362630, 1792628370924),
             (1792628370966, 1792628378241), (1792628378278, 1792628386977),
             (1792628387008, 1792628394026), (1792628394057, 1792628402418),
             (1792628402451, 1792628409867), (1792628409899, 1792628418268),
             (1792628418304, 1792628426984), (1792628427020, 1792628429235),
             (1792628429285, 1792628436009), (1792628436013, 1792628441995),
             (1792628442027, 1792628449610), (1792628449613, 1792628457679)]
    r = T.phase_step(step([reasoning(*p) for p in pairs] + [tool(1792628457683, 1792628491580, 1792628535682)],
                          start=1792628316066, end=1792628535715))
    assert r["wall_ms"] == 219649
    assert r["ms"] == dict(wait=6758, thinking=134374, writing=33901, execution=44102, other=514)
    assert not r["flags"]


class FakeInventory:
    sessions = [dict(sid="ses_author", backend="opencode", title="PROMPT AUTHOR", agent="sol", created=0),
                dict(sid="ses_helper", backend="opencode", title="helper", kind="helper", agent="sol", created=0),
                dict(sid="cc-native", backend="claude", title="Claude", agent="opus", created=0)]

    def resolve(self, sid):
        return next(s for s in self.sessions if s["sid"] == sid)

    def program(self, _prog):
        return self.sessions

    def _oc(self, _where, _args):
        return []


def fake_load(_inv, _s, _cache):
    return ([step([tool(1300, 1800, 2300)]),
             step([reasoning(10100, 10400), tool(10400, 10800, 11300)], start=10000, end=11400, idx=9)], "read")


def test_program_mode_all_roles_window_filter_json_and_totals(monkeypatch, capsys):
    monkeypatch.setattr(T, "Inventory", FakeInventory)
    monkeypatch.setattr(T, "load_steps", fake_load)
    assert T.main(["ABCDEF", "--phases", "--json", "--since", "1970-01-01T00:00:10Z",
                   "--until", "1970-01-01T00:00:11Z"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["schema"] == "oc-telemetry-phases/1" and doc["scope"]["program"] == "[ap:ABCDEF]"
    assert doc["total"]["steps"] == 2 and doc["elapsed_ms"] == 1400
    assert doc["total"]["wall_ms"] == 2800  # summed session time, NOT elapsed
    assert set(doc["by_role"]) == {"PROMPT AUTHOR", "HELPER"}
    assert doc["unsupported"][0]["sid"] == "cc-native"
    assert [s["step_details"][0]["idx"] for s in doc["sessions"]] == [9, 9]
    assert "_spans" not in doc["sessions"][0]["step_details"][0]
    report = "\n".join(T.phase_report(doc, full=True))
    assert "#9" in report and "Overlap:" in report and "By role" in report
    assert T.main(["ABCDEF", "--phases", "--role", "prompt_author", "--json"]) == 0
    filtered = json.loads(capsys.readouterr().out)
    assert len(filtered["sessions"]) == 1 and set(filtered["by_role"]) == {"PROMPT AUTHOR"}


def test_window_inclusive_start_exclusive_end_and_sid_does_not_force_implementer(monkeypatch):
    monkeypatch.setattr(T, "load_steps", fake_load)
    s = FakeInventory.sessions[0]
    res = T.phase_run(FakeInventory(), [s], since=1000, until=10000)
    assert res["total"]["steps"] == 1 and res["sessions"][0]["role"] == "PROMPT AUTHOR"
    assert T.phase_run(FakeInventory(), [s], role="IMPLEMENTER")["sessions"] == []
    empty = T.phase_run(FakeInventory(), [s], since=20000)
    assert empty["sessions"] == [] and "no OpenCode steps" in "\n".join(T.phase_report(empty))


def test_copied_fork_history_is_not_the_forks_time(monkeypatch):
    s = {**FakeInventory.sessions[0], "forked_from": "ses_base", "created": 9000}
    monkeypatch.setattr(T, "load_steps", fake_load)
    res = T.phase_run(FakeInventory(), [s])
    assert res["total"]["steps"] == 1 and res["sessions"][0]["step_details"][0]["idx"] == 9


def test_program_includes_unlabelled_native_children_and_helpers_not_unrelated_sessions():
    class Family(FakeInventory):
        def _oc(self, _where, _args):
            return [dict(sid="child", parent="ses_author", created=1),
                    dict(sid="grandchild", parent="child", created=2),
                    dict(sid="unrelated", parent="someone_else", created=3)]

    assert {s["sid"] for s in T.phase_program_targets(Family(), "ABCDEF")} == {
        "ses_author", "ses_helper", "cc-native", "child", "grandchild"}


def test_clock_cache_roundtrip_and_rewritten_streaming_step():
    con = sqlite3.connect(":memory:")
    con.execute("create table session_message (seq integer, id text, type text, time_created integer, "
                "time_updated integer, data text, session_id text)")
    data = {"time": {"created": 1000}, "content": [reasoning(1100, None)]}
    con.execute("insert into session_message values (0, 'msg_0', 'assistant', 1000, 1000, ?, 'ses_cache')",
                (json.dumps(data),))
    first, _ = T.load_opencode(con, "ses_cache", None)
    assert T.phase_step(first["steps"][0])["flags"] == ["incomplete"]
    data["time"].update(streamed=1800, completed=2400)
    data["content"] = [reasoning(1100, 1500), tool(1501, 1800, 2300)]
    con.execute("update session_message set time_updated=2500, data=?", (json.dumps(data),))
    updated, how = T.load_opencode(con, "ses_cache", json.loads(json.dumps(first)))
    assert how == "+1 rows" and T.phase_step(updated["steps"][0])["ms"]["execution"] == 500
    assert T.load_opencode(con, "ses_cache", updated)[1] == "cached"


@pytest.mark.parametrize("args", [["--since", "2026-01-01"], ["--phases", "--since", "bad"],
                                  ["--phases", "--since", "2026-02-01", "--until", "2026-01-01"]])
def test_bad_windows_fail_without_opening_a_database(args, monkeypatch):
    monkeypatch.setattr(T, "Inventory", lambda: pytest.fail("must validate before opening the DB"))
    with pytest.raises(SystemExit) as exc:
        T.main(["--sid", "ses_author", *args])
    assert exc.value.code == 2


def test_peek_index_duration_and_unknown_live_times(capsys):
    oc_peek.render_index([{"type": "assistant", "time": {"created": 1000, "completed": 220649}, "content": []},
                          {"type": "assistant", "time": {"created": 230000}, "content": []},
                          {"type": "user", "time": {"created": 240000}, "text": "go"}])
    rows = capsys.readouterr().out.splitlines()
    assert "219.6s" in rows[0] and "#0" in rows[0]
    assert "—" in rows[1] and "—" in rows[2]
    assert not any("None" in r for r in rows)


# ---------------------------------------------------------------- the pane's per-run phase lines (GPT sessions only)
T0 = 1_792_616_114_057          # a real-looking epoch ms with a millisecond part (ISO round trip must be exact)


def user(idx, t, text):
    return T.oc_step(idx, f"msg_{idx}", "user", t, {"text": text})


def two_runs():
    """A fresh run (2 steps) then a follow-up run (1 step) of one session, its follow-up 30 minutes later."""
    t1 = T0 + 30 * 60_000
    return [user(0, T0, "You are a QUICK WORKER (session ses_gpt). Your socket is [ap:SOCKAA]."),
            step([reasoning(T0 + 100, T0 + 400), tool(T0 + 400, T0 + 800, T0 + 60_000)], start=T0 + 10, end=T0 + 61_000, idx=1),
            step([tool(T0 + 70_500, T0 + 71_000, T0 + 90_000)], start=T0 + 70_000, end=T0 + 91_000, idx=2),
            user(3, t1, "FOLLOW-UP from your conductor: one more thing"),
            step([reasoning(t1 + 200, t1 + 5_000), tool(t1 + 5_000, t1 + 9_000, t1 + 300_000)], start=t1 + 50, end=t1 + 301_000,
                 idx=4)]


class PaneInventory:
    con = None

    def __init__(self, sessions):
        self.sessions = {s["sid"]: s for s in sessions}

    def get(self, sid):
        return self.sessions.get(sid)

    def resolve(self, sid):
        return self.sessions[sid]

    def by_socket(self, _sockets):
        return []

    def program(self, _prog):
        return list(self.sessions.values())

    def _oc(self, _where, _args):
        return []


GPT = dict(sid="ses_gpt", backend="opencode", title="⚡ quick worker · U01 implementer", agent="quick-sol61-fast-xhigh",
           model="openai/gpt-6.1-sol-fast", created=T0)


def test_a_gpt_session_with_two_runs_shows_two_phase_lines_equal_to_the_cli(monkeypatch, capsys):
    monkeypatch.setattr(T, "load_steps", lambda *_a, **_k: (two_runs(), "read"))
    inv = PaneInventory([GPT])
    entry = T.pane_session(inv, "ses_gpt")
    assert entry["streamPhases"] is True and len(entry["segments"]) == 2
    lines = [seg["stream"]["line"] for seg in entry["segments"]]
    assert all(lines) and all(line.startswith("wait ") and " · tools " in line for line in lines)
    first, second = (seg["stream"] for seg in entry["segments"])
    assert (first["since"], first["until"]) == (None, T0 + 30 * 60_000) and second["until"] is None
    assert first["completed"] == 2 and second["completed"] == 1, "each run counts its own steps only"
    assert first["wall_ms"] == 90_990, "the 30-minute gap between runs is in neither run"
    monkeypatch.setattr(T, "Inventory", lambda: inv)
    for seg in entry["segments"]:
        argv = seg["stream"]["cli"].split()[2:]          # drop "oc.sh telemetry"
        assert T.main([*argv, "--json"]) == 0
        cli = json.loads(capsys.readouterr().out)["total"]
        assert (cli["ms"], cli["wall_ms"], cli["completed"]) == (seg["stream"]["ms"], seg["stream"]["wall_ms"],
                                                                 seg["stream"]["completed"])
    assert T.iso_to_ms(T.ms_to_iso(T0 + 1)) == T0 + 1


def test_other_joins_the_phase_line_only_when_non_trivial(monkeypatch):
    monkeypatch.setattr(T, "load_steps", lambda *_a, **_k: (two_runs(), "read"))
    entry = T.pane_session(PaneInventory([GPT]), "ses_gpt")
    first, second = (seg["stream"] for seg in entry["segments"])
    assert first["shares"]["other"] >= T.PANE_OTHER_SHOWN and " · other " in first["line"]
    assert second["shares"]["other"] < T.PANE_OTHER_SHOWN and "other" not in second["line"]


def test_claude_deepseek_and_other_sessions_get_no_phase_line(monkeypatch):
    monkeypatch.setattr(T, "load_steps", lambda *_a, **_k: (two_runs(), "read"))
    others = [dict(GPT, sid="ses_ds", agent="quick-ds41-flash", model="openrouter/deepseek/deepseek-v4.1-flash"),
              dict(GPT, sid="cc-00000001", backend="claude", agent="quick-opus55-high", model="claude-opus-5-5"),
              dict(GPT, sid="ses_glm", agent="quick-glm", model="openrouter/z-ai/glm-5")]
    inv = PaneInventory(others)
    for s in others:
        entry = T.pane_session(inv, s["sid"])
        assert entry["streamPhases"] is False and all("stream" not in seg for seg in entry["segments"]), s["sid"]
    assert T.is_gpt(dict(backend="opencode", model="", agent="quick-astra-max"))
    assert not T.is_gpt(dict(backend="opencode", model="", agent="conductor"))


def test_a_gpt_session_of_another_role_in_a_program_has_its_phase_lines_too(monkeypatch):
    monkeypatch.setattr(T, "load_steps", lambda *_a, **_k: (two_runs(), "read"))
    recon = dict(GPT, sid="ses_recon", title="[ap:PROGAA] ▸ RECON")
    res = T.pane_program(PaneInventory([recon]), "[ap:PROGAA]")
    entry = res["sessions"]["ses_recon"]
    assert entry["phases"] is False and entry["streamPhases"] is True
    assert [bool(seg["stream"]["line"]) for seg in entry["segments"]] == [True, True]
