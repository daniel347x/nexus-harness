"""oc.sh optimizer digest: the critical path, transitions, repetition and the rendered page, over synthetic sessions."""
import oc_optimizer as O

MIN = 60_000


def step(start_min, end_min):
    return {"start": start_min * MIN, "end": end_min * MIN, "wall_ms": (end_min - start_min) * MIN}


def session(sid, role, spans, calls=None, side=None):
    return {"sid": sid, "role": role, "title": f"{sid} title", "wall_ms": 0, "active_ms": 0, "steps": len(spans),
            "step_details": [step(a, b) for a, b in spans], "step_calls": calls or [[] for _ in spans],
            "test_side": side or {}}


def test_primary_idle_gaps_name_what_else_ran():
    sessions = [session("w1", "UNKNOWN", [(0, 30), (31, 60)]),
                session("w2", "IMPLEMENTER", [(200, 260)]),
                session("c", "CONDUCTOR", [(70, 80), (150, 155)]),
                session("h", "UNKNOWN", [(100, 120)])]          # a helper: it has a parent, so never a primary
    path = O.critical_path(sessions, {"h": "w1"}, 0, 300 * MIN)
    assert path["primary_sessions"] == ["w1", "w2"]
    assert [(g["start"] // MIN, g["end"] // MIN) for g in path["gaps"]] == [(60, 200), (260, 300)]
    assert path["idle_ms"] == 180 * MIN and path["primary_busy_ms"] == 119 * MIN
    assert path["gaps"][0]["others"] == {"UNKNOWN": 20 * MIN, "CONDUCTOR": 15 * MIN}
    assert path["gaps"][1]["others"] == {}


def test_short_gaps_are_turn_taking_not_idle():
    path = O.critical_path([session("w", "UNKNOWN", [(0, 10), (15, 30)])], {}, None, None)
    assert path["gaps"] == [] and path["elapsed_ms"] == 30 * MIN


def test_transitions_between_primary_workers_only():
    sessions = [session("w1", "UNKNOWN", [(0, 50)]), session("a", "PROMPT AUTHOR", [(55, 70)]),
                session("w2", "UNKNOWN", [(80, 120)])]
    assert [(t["from"], t["to"], t["ms"] // MIN) for t in O.transitions(sessions, {})] == [("w1", "w2", 30)]


def test_repetition_counts_sessions_and_normalizes_commands():
    read = {"tool": "read", "path": "/repo/static/m.js"}
    wf = {"tool": "wf.node", "verb": "read", "h": {"node_handle": "[ap:M3HAJR]"}}
    setup = lambda n: {"tool": "bash", "cmd": f"cd /repo && python3 tests/run_browser_checks.py --suite s{n}",
                       "test_work": "pure"}
    sessions = [session(f"s{i}", "UNKNOWN", [(i, i + 1)], [[read, wf, setup(i), {"tool": "bash", "cmd": "git status"}]])
                for i in range(3)]
    rep = O.repetition(sessions)
    assert {"what": "file /repo/static/m.js", "sessions": 3, "count": 3} in rep["reads"]
    assert {"what": "workflowy [ap:M3HAJR]", "sessions": 3, "count": 3} in rep["reads"]
    assert rep["commands"] == [{"what": "cd /repo && pythonN tests/run_browser_checks.py --suite sN", "sessions": 3,
                                "count": 3, "tests": True}]   # git status is skipped as a probe


def test_digest_renders_its_sections():
    sessions = [session("w1", "UNKNOWN", [(0, 30)], side={"test_ms": 20 * MIN, "test_steps": 4}),
                session("w2", "UNKNOWN", [(100, 130)])]
    res = {"sessions": sessions, "total": {"test_side": {"test_ms": 20 * MIN}, "tool_execution": {"tests": 0}}}
    d = O.build_digest(res, "[ap:ROOTAA]", 0, 130 * MIN, {}, "lines 1")
    assert d["schema"] == "wallclock-digest/1" and d["primary_test_side"]["test_ms"] == 20 * MIN
    text = O.render(d)
    for heading in ("## The critical path", "## Transitions between primary workers", "## Test and fixture work",
                    "## Sessions (primary first)", "## Read by 3 or more sessions", "## Commands run again",
                    "## Program Core now"):
        assert heading in text
    assert "primary idle (gaps ≥ 10 min): 70.0 min" in text and "test-side 20.0 min" in text


def test_digest_cli_writes_its_folder(tmp_path, monkeypatch):
    class Inv:
        pass
    import oc_telemetry as T
    monkeypatch.setattr(T, "Inventory", Inv)
    monkeypatch.setattr(T, "phase_program_targets", lambda inv, prog: [{"sid": "w1", "parent": None}])
    seen = {}

    def fake_run(inv, targets, use_cache, since, until, calls=False):
        seen.update(calls=calls, since=since, until=until)
        return {"sessions": [session("w1", "UNKNOWN", [(0, 30)])], "total": {}}
    monkeypatch.setattr(T, "phase_run", fake_run)
    monkeypatch.setattr(O, "_meta_now", lambda program: "now")
    assert O.main(["digest", "ROOTAA", "--since", "2026-12-03T16:45:00Z", "--out", str(tmp_path)]) == 0
    assert seen["calls"] is True and seen["since"] == T.iso_to_ms("2026-12-03T16:45:00Z")
    assert (tmp_path / "digest.md").read_text().startswith("# Wall-clock digest · [ap:ROOTAA]")
    assert (tmp_path / "digest.json").exists()
