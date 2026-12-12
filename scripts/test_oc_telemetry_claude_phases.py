"""Offline regressions for retired native Claude phases: both call sites report the exact prose `phases unavailable`.

The native host-stream decoder (claude_phase_steps / claude_phase_step / ClaudePhaseParser) is gone. A Claude session
must never be measured from host events or invented from its transcript: the CLI's phase report marks the session
unsupported with `phases unavailable`, and every pane run segment says the same, carrying its CLI command. Neither
path opens the host database.
"""
import oc_telemetry as T

T0 = 1_792_700_000_000          # epoch ms; the fixture times are T0 + an offset
NATIVE = "9c1f2a3b-4d5e-6f70-8192-a3b4c5d6e7f8"
SID = "cc-" + NATIVE


def claude_session(**over):
    session = {"sid": SID, "backend": "claude", "title": "⚡ quick worker · PROBE", "agent": "quick-opus55-high",
               "model": "claude-opus-5-5", "host_db": "/nonexistent/host.sqlite3", "created": T0 - 10_000,
               "record": {"native_uuid": NATIVE, "labels": {"title": "⚡ quick worker · PROBE"}}}
    session.update(over)
    return session


def transcript(follow_up=False):
    """Transcript steps whose only job is to define the pane's run boundaries."""
    steps = [T.oc_step(0, "msg_u0", "user", T0 - 5000, {"text": (
        f"You are a QUICK WORKER (session {SID}) in program [ap:ABCDEF]. "
        "Your socket is [ap:XYZ123]: its note is your prompt.")})]
    steps.append(T.oc_step(1, "msg_a1", "assistant", T0, {"time": {"created": T0, "completed": T0 + 3000},
                                                          "tokens": {"input": 10}, "content": []}))
    if follow_up:
        later = T0 + 120_000
        steps.append(T.oc_step(2, "msg_u2", "user", later, {"text": "FOLLOW-UP from your conductor: next"}))
        steps.append(T.oc_step(3, "msg_a2", "assistant", later,
                               {"time": {"created": later, "completed": later + 1000},
                                "tokens": {"input": 20}, "content": []}))
    return steps


def test_phase_run_reports_phases_unavailable_without_reading_a_host_recording(monkeypatch):
    def no_host(*_args, **_kwargs):
        raise AssertionError("Claude phase reporting must not open the host database")

    monkeypatch.setattr(T.sqlite3, "connect", no_host)
    res = T.phase_run(object(), [claude_session()])
    assert res["sessions"] == [] and res["total"]["steps"] == 0
    assert res["unsupported"] == [{"sid": SID, "reason": "phases unavailable"}]
    assert res["problems"] == []
    report = "\n".join(T.phase_report(res, full=True))
    assert "Unavailable:" in report
    assert f"unavailable · {SID} · phases unavailable" in report


def test_claude_pane_reports_every_run_with_the_exact_prose_and_never_reads_the_host(monkeypatch):
    def no_host(*_args, **_kwargs):
        raise AssertionError("Claude pane phases must not open the host database")

    monkeypatch.setattr(T.sqlite3, "connect", no_host)
    steps = transcript(follow_up=True)
    out = T.claude_pane_phases(claude_session(), steps)
    assert sorted(out) == [0, 1]
    for n in (0, 1):
        assert out[n] == {"available": False, "backend": "claude", "line": "phases unavailable",
                          "full": "phases unavailable",
                          "cli": f"oc.sh telemetry --sid {SID} --phases"}
    entry = T.pane_entry(claude_session(), "IMPLEMENTER", "title", T.basic_records(claude_session(), steps), True,
                         steps)
    assert entry["streamPhases"] is True
    assert [seg["stream"]["line"] for seg in entry["segments"]] == ["phases unavailable", "phases unavailable"]
    assert all(seg["stream"]["available"] is False for seg in entry["segments"])
