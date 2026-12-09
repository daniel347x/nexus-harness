"""oc.sh optimizer digest: the critical path, transitions, repetition and the rendered page, over synthetic sessions."""
import oc_optimizer as O

MIN = 60_000


def step(start_min, end_min):
    return {"start": start_min * MIN, "end": end_min * MIN, "wall_ms": (end_min - start_min) * MIN}


LEG_SOCKET = "[name: not editable] [ap:SOCKAA] ⚖️ DISPATCHED · RESULT · Build the core · Leg 4 · contract #prog-result"


def session(sid, role, spans, calls=None, side=None, row=None, socket_title=None, backend=None, socket=None):
    return {"sid": sid, "role": role, "title": f"{sid} title", "wall_ms": 0, "active_ms": 0, "steps": len(spans),
            "step_details": [step(a, b) for a, b in spans], "step_calls": calls or [[] for _ in spans],
            "test_side": side or {}, "row": row, "socket": socket, "socket_title": socket_title, "backend": backend}


def worker(sid, spans, **over):
    """A primary leg's worker as the launchers stamp it today: row IMPL.primary."""
    return session(sid, "UNKNOWN", spans, row="IMPL.primary", **over)


def test_primary_idle_gaps_name_what_else_ran():
    sessions = [worker("w1", [(0, 30), (31, 60)]),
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
    path = O.critical_path([worker("w", [(0, 10), (15, 30)])], {}, None, None)
    assert path["gaps"] == [] and path["elapsed_ms"] == 30 * MIN


def test_transitions_between_primary_workers_only():
    sessions = [worker("w1", [(0, 50)]), session("a", "PROMPT AUTHOR", [(55, 70)]), worker("w2", [(80, 120)])]
    assert [(t["from"], t["to"], t["ms"] // MIN) for t in O.transitions(sessions, {})] == [("w1", "w2", 30)]


def test_transitions_hand_over_from_the_line_that_finished_last_never_across_a_running_line():
    # pass 6 on unsent words: piece B (b) ran on past piece A's Leg 3 (a3) and handed straight to Leg 4 (a4)
    sessions = [worker("a3", [(0, 50)]), worker("b", [(5, 89)]), worker("a4", [(90, 123)]),
                worker("a5", [(328, 342)])]
    assert [(t["from"], t["to"], t["ms"] // MIN) for t in O.transitions(sessions, {})] == [
        ("b", "a4", 1), ("a4", "a5", 205)]


REPORT_WRITER_SOCKET = "[name: not editable] [ap:YYAGS0] 🖼️ HTML report · Browser tests, the composer rewrite #prog-html"


def test_primary_is_decided_from_what_a_session_is_not_by_elimination():
    cases = {
        # the HTML report writer of pass 6 (cc-ef4da334): row RESEARCH.explain, no role word, a report socket
        "report writer": (session("r", "UNKNOWN", [(0, 1)], row="RESEARCH.explain", socket_title=REPORT_WRITER_SOCKET),
                          None, False),
        "helper": (worker("h", [(0, 1)]), "w1", False),
        "unknown row, no role, no socket read": (session("u", "UNKNOWN", [(0, 1)]), None, False),
        "unknown row on a leg RESULT socket": (session("q", "UNKNOWN", [(0, 1)], socket_title=LEG_SOCKET), None, True),
        "primary leg (stamped)": (worker("p", [(0, 1)]), None, True),
        "primary leg (role words only)": (session("i", "IMPLEMENTER", [(0, 1)]), None, True),
        "Neon primary": (worker("agy-6c50ccaa", [(0, 1)], socket_title=LEG_SOCKET, backend="antigravity"), None, True),
        "research leg": (session("x", "UNKNOWN", [(0, 1)], row="RESEARCH.measure", socket_title=LEG_SOCKET), None, True),
        "spec author on a leg socket": (session("s", "UNKNOWN", [(0, 1)], row="SPEC_AUTHOR.write",
                                                socket_title=LEG_SOCKET), None, False),
        "conductor": (session("c", "CONDUCTOR", [(0, 1)]), None, False),
        "an optimizer pass": (session("o", "RECON", [(0, 1)], row="ANALYST.wallclock"), None, False),
    }
    got = {name: O.is_primary(s, parent) for name, (s, parent, _want) in cases.items()}
    assert got == {name: want for name, (_s, _p, want) in cases.items()}
    assert O.primary_reason(cases["report writer"][0], None) == (
        False, "row RESEARCH.explain, not on a leg or unit RESULT socket")
    assert O.primary_reason(cases["primary leg (role words only)"][0], None) == (
        True, "row IMPL.primary (from its role words)")


def test_the_report_writer_is_what_ran_in_a_gap_never_a_primary_line():
    writer = session("cc-ef4da334", "UNKNOWN", [(100, 128)], row="RESEARCH.explain", socket_title=REPORT_WRITER_SOCKET)
    path = O.critical_path([worker("a4", [(0, 33)]), writer, worker("a5", [(240, 254)])], {}, 0, 254 * MIN)
    assert path["primary_sessions"] == ["a4", "a5"]
    assert [(g["start"] // MIN, g["end"] // MIN) for g in path["gaps"]] == [(33, 240)]
    assert path["gaps"][0]["others"] == {"RESEARCH.explain": 28 * MIN}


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
    sessions = [worker("w1", [(0, 30)], side={"test_ms": 20 * MIN, "test_steps": 4}),
                worker("w2", [(100, 130)])]
    res = {"sessions": sessions, "total": {"test_side": {"test_ms": 20 * MIN}, "tool_execution": {"tests": 0}}}
    d = O.build_digest(res, "[ap:ROOTAA]", 0, 130 * MIN, {}, "lines 1")
    assert d["schema"] == "wallclock-digest/1" and d["primary_test_side"]["test_ms"] == 20 * MIN
    text = O.render(d)
    for heading in ("## The critical path", "## Transitions between primary workers", "## Test and fixture work",
                    "## Sessions (primary first)", "## Read by 3 or more sessions", "## Commands run again",
                    "## Program Core now"):
        assert heading in text
    assert "primary idle (gaps ≥ 10 min): 70.0 min" in text and "test-side 20.0 min" in text
    assert O.PRIMARY_RULE in text and "| w1 | UNKNOWN · IMPL.primary | yes · row IMPL.primary |" in text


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


def test_primary_socket_prefers_current_workflowy_cache_and_excludes_support():
    live = {
        "[ap:3RJMV2]": "[ap:3RJMV2] ⚖️ RESULT · Dan's 12-05 weave · Leg 1 · continues · quick-neon-xhigh #prog-result",
        "[ap:EP3SES]": "[ap:EP3SES] 🔎 SUPPORT · Conversation view sanity pass · goal, elapsed time #prog-recon",
        "[ap:RECON1]": "[ap:RECON1] 🔎 Proof preparation · Historical cut #prog-recon",
        "[ap:SUP001]": "[ap:SUP001] 🔎 SUPPORT · Investigation still tagged result #prog-result",
        "[ap:SUP002]": "[ap:SUP002] ⚡ QUICK · SUPPORT · Audit helper #prog-result",
        "[ap:K0K62N]": "[ap:K0K62N] 🖼️ HTML report · Why Conversation view took a month #prog-html",
        "[ap:MSMP9V]": "[ap:MSMP9V] ⚡ QUICK · Optimizer primary socket classification · authorized support fix #prog-result",
        "[ap:ADD001]": "[ap:ADD001] Support native quick aliases #prog-result",
        "518b5e64-a3e3-47b2-a2be-25bfbf36a956": "[ap:UUID01] ⚖️ RESULT · Leg 2 · done #prog-result",
    }
    # Antigravity omitted socket_title on live #prog-result socket (the [ap:3RJMV2] regression).
    leg1 = session("agy-leg1", "DOCUMENTATION MAINTAINER", [(0, 20)], row="PROSE.docs",
                   socket="[ap:3RJMV2]", socket_title=None, backend="antigravity")
    assert O.primary_socket(leg1, live) is True
    assert O.primary_reason(leg1, None, live) == (True, "row PROSE.docs on a leg or unit RESULT socket")
    # Missing telemetry title on a live non-result socket stays non-primary.
    html_s = session("agy-html", "UNKNOWN", [(0, 10)], row="RESEARCH.explain",
                     socket="[ap:K0K62N]", socket_title=None, backend="antigravity")
    assert O.primary_socket(html_s, live) is False
    assert O.is_primary(html_s, None, live) is False
    # Stale telemetry #prog-result overridden by current SUPPORT / #prog-recon socket (the [ap:EP3SES] regression).
    stale_ep = "[name: not editable] [ap:EP3SES] 🔎 SUPPORT · Conversation view sanity pass #prog-result"
    ep = session("agy-ep", "UNKNOWN", [(0, 70)], row="RESEARCH.measure",
                 socket="[ap:EP3SES]", socket_title=stale_ep, backend="antigravity")
    assert O.primary_socket(ep, live) is False
    assert O.primary_reason(ep, None, live) == (False, "row RESEARCH.measure on a SUPPORT socket")
    # Stale telemetry #prog-result overridden when current live socket is retagged #prog-recon (even without SUPPORT).
    stale_recon = "[name: not editable] [ap:RECON1] 🔎 Proof preparation · Historical cut #prog-result"
    recon = session("agy-recon", "UNKNOWN", [(0, 15)], row="RESEARCH.design",
                    socket="[ap:RECON1]", socket_title=stale_recon)
    assert O.primary_socket(recon, live) is False
    assert O.primary_reason(recon, None, live) == (False, "row RESEARCH.design, not on a leg or unit RESULT socket")
    # SUPPORT sockets are excluded even if still carrying #prog-result or an IMPL row.
    sup_res = session("s-sup1", "UNKNOWN", [(0, 10)], row="RESEARCH.measure", socket="[ap:SUP001]", socket_title=None)
    sup_q = session("s-sup2", "UNKNOWN", [(0, 10)], row=None, socket="[ap:SUP002]", socket_title=None)
    sup_impl = session("s-sup3", "IMPLEMENTER", [(0, 10)], row="IMPL.repair", socket="[ap:SUP001]", socket_title=None)
    assert O.primary_socket(sup_res, live) is False and O.is_primary(sup_res, None, live) is False
    assert O.primary_socket(sup_q, live) is False and O.is_primary(sup_q, None, live) is False
    assert O.primary_reason(sup_impl, None, live) == (False, "row IMPL.repair on a SUPPORT socket")
    # Ordinary lowercase "support" in a primary topic title is never mistaken for a SUPPORT socket.
    msmp = session("agy-msmp", "UNKNOWN", [(0, 10)], row="RESEARCH.measure", socket="[ap:MSMP9V]", socket_title=None)
    add_sup = session("s-add", "UNKNOWN", [(0, 10)], row="PROSE.docs", socket="[ap:ADD001]", socket_title=None)
    assert O.primary_socket(msmp, live) is True and O.is_primary(msmp, None, live) is True
    assert O.primary_socket(add_sup, live) is True and O.is_primary(add_sup, None, live) is True
    # 8-hex UUID socket handle resolves against full UUID in cache.
    by_uuid = session("s-uuid", "UNKNOWN", [(0, 10)], row="PROSE.docs", socket="518b5e64", socket_title=None)
    assert O.primary_socket(by_uuid, live) is True


def test_primary_socket_preserves_historical_fallback_and_excludes_support_without_cache():
    # Unresolved live socket falls back to valid historical telemetry socket_title.
    hist = session("ses-old", "UNKNOWN", [(0, 15)], row="RESEARCH.measure",
                   socket="[ap:OLD001]", socket_title=LEG_SOCKET)
    assert O.primary_socket(hist, {}) is True
    assert O.primary_socket(hist) is True
    assert O.is_primary(hist, None, {}) is True
    # Unresolved report socket stays non-primary on fallback.
    rep = session("ses-rep", "UNKNOWN", [(0, 15)], row="RESEARCH.explain",
                  socket="[ap:REP001]", socket_title=REPORT_WRITER_SOCKET)
    assert O.primary_socket(rep, {}) is False and O.is_primary(rep, None, {}) is False
    # Even without live cache, a SUPPORT socket carrying stale #prog-result is excluded on fallback.
    stale_support = "[name: not editable] [ap:EP3SES] 🔎 SUPPORT · Conversation view sanity pass #prog-result"
    sup_fb = session("agy-ep", "UNKNOWN", [(0, 30)], row="RESEARCH.measure",
                     socket="[ap:EP3SES]", socket_title=stale_support)
    assert O.primary_socket(sup_fb) is False
    assert O.primary_reason(sup_fb, None) == (False, "row RESEARCH.measure on a SUPPORT socket")
    # Missing live socket AND missing telemetry title never fabricates a primary classification.
    absent = session("agy-miss", "UNKNOWN", [(0, 20)], row="PROSE.docs",
                     socket="[ap:MISS01]", socket_title=None)
    assert O.primary_socket(absent, {}) is False and O.is_primary(absent, None, {}) is False


def test_digest_uses_single_cache_read_and_falls_back_when_cache_unreadable(tmp_path, monkeypatch):
    import oc_common
    import oc_telemetry as T

    rows = [
        {"uuid": "ad696847-966a-46b4-b5ae-e8361340f993", "depth": 0,
         "name": "[ap:KQKFH1] PROGRAM · Weave #prog-root"},
        {"uuid": "518b5e64-a3e3-47b2-a2be-25bfbf36a956", "depth": 1,
         "name": "[ap:3RJMV2] ⚖️ RESULT · Leg 1 · continues #prog-result"},
        {"uuid": "9f0f5c1a-c6a5-46c8-a27f-0fc6cf7bbb8d", "depth": 1,
         "name": "[ap:FERV9A] ⚖️ DECISION · promote · on [ap:3RJMV2] · conductor #prog-decision--expand"},
        {"uuid": "9cf698b1-a35a-4e8c-bb7b-a4334dfdb385", "depth": 1,
         "name": "[ap:EP3SES] 🔎 SUPPORT · Conversation view sanity pass #prog-recon"},
        {"uuid": "c8eb1056-4012-44b9-954b-48b3cf515499", "depth": 2,
         "name": "[ap:3MNF2M] 🔎 Proof preparation · frozen inputs #prog-recon"},
    ]
    wf_calls = []

    class FakeWF:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def call(self, family, verb, params=None, **_kw):
            wf_calls.append((family, verb, dict(params or {})))
            return json.dumps({"markdown": "", "rows": rows})

    sessions = [
        session("agy-leg1", "DOCUMENTATION MAINTAINER", [(0, 20)], row="PROSE.docs",
                socket="[ap:3RJMV2]", socket_title=None, side={"test_ms": 2 * MIN}, backend="antigravity"),
        session("agy-ep", "UNKNOWN", [(20, 90)], row="RESEARCH.measure", socket="[ap:EP3SES]",
                socket_title="[name: not editable] [ap:EP3SES] 🔎 SUPPORT · Conversation view #prog-result",
                side={"test_ms": 10 * MIN}, backend="antigravity"),
        session("agy-recon", "RECON", [(30, 50)], row="RESEARCH.design", socket="[ap:3MNF2M]",
                socket_title="[name: not editable] [ap:3MNF2M] 🔎 Proof preparation #prog-result",
                backend="antigravity"),
        session("ses-hist", "UNKNOWN", [(90, 110)], row=None, socket="[ap:HIST01]",
                socket_title=LEG_SOCKET),
    ]
    monkeypatch.setattr(T, "Inventory", lambda: object())
    monkeypatch.setattr(T, "phase_program_targets", lambda inv, prog: [{"sid": s["sid"], "parent": None} for s in sessions])
    monkeypatch.setattr(T, "phase_run", lambda inv, targets, use_cache, since, until, calls=False: {
        "sessions": [dict(s) for s in sessions], "total": {"test_side": {"test_ms": 12 * MIN}}})
    monkeypatch.setattr(O, "_meta_now", lambda program: "now")
    monkeypatch.setattr(oc_common, "WorkflowyHTTP", FakeWF)

    _path, d = O.digest("[ap:KQKFH1]", out=tmp_path / "live")
    # Strictly one cache-only subtree read for all 4 sessions (no per-row requests).
    assert len(wf_calls) == 1
    assert wf_calls[0][:2] == ("glimpse", "run")
    assert wf_calls[0][2] == {
        "root_handle": "[ap:KQKFH1]", "recursive": True, "descend_policy": "all",
        "allow_anchor_dock": True, "headings_only": True, "include_rows": True,
    }
    assert d["critical_path"]["primary_sessions"] == ["agy-leg1", "ses-hist"]
    assert d["primary_test_side"]["test_ms"] == 2 * MIN
    by_sid = {r["sid"]: r for r in d["sessions"]}
    assert by_sid["agy-leg1"]["primary"] is True
    assert by_sid["agy-ep"]["primary"] is False and "SUPPORT socket" in by_sid["agy-ep"]["primary_by"]
    assert by_sid["agy-recon"]["primary"] is False
    assert by_sid["ses-hist"]["primary"] is True

    # When Workflowy cache is unreadable, digest falls back cleanly without crashing or fabricating primary work.
    class FailingWF(FakeWF):
        async def call(self, family, verb, params=None, **_kw):
            raise RuntimeError("daemon offline")

    monkeypatch.setattr(oc_common, "WorkflowyHTTP", FailingWF)
    _path2, d2 = O.digest("[ap:KQKFH1]", out=tmp_path / "offline")
    assert d2["critical_path"]["primary_sessions"] == ["agy-recon", "ses-hist"]
    by_sid2 = {r["sid"]: r for r in d2["sessions"]}
    assert by_sid2["agy-leg1"]["primary"] is False   # absent evidence: never fabricated
    assert by_sid2["agy-ep"]["primary"] is False     # SUPPORT excluded even on telemetry fallback
    assert by_sid2["ses-hist"]["primary"] is True    # valid historical fallback preserved


# ------------------------------------------------------------------------------ start · done · skip · status

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

HOUR = 3600
NOW = 1_800_000_000.0
FAMILIES = {"openai": "chatgpt", "anthropic": "claude"}


@pytest.fixture
def agents(tmp_path):
    folder = tmp_path / "agents"
    folder.mkdir()
    for name, model in (("quick-sol61-xhigh", "openai/gpt-6.1-sol#xhigh"), ("quick-opus55-xhigh", "anthropic/claude-opus-5-5#xhigh"),
                        ("quick-sol61-max", "openai/gpt-6.1-sol#max"), ("quick-opus55-max", "anthropic/claude-opus-5-5#max")):
        (folder / f"{name}.md").write_text(f"---\nmodel: {model}\n---\n", encoding="utf-8")
    return folder


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(O, "PROGRAMS", tmp_path / "programs")
    monkeypatch.setattr(O, "FLEET_DIR", tmp_path / "fleet")
    monkeypatch.setattr(O, "_now", lambda: NOW)
    return tmp_path


LADDERS = {"wallclock_optimizers": {"preferred": ["sol61-xhigh", "opus55-xhigh"], "acceptable": ["sol61-max", "opus55-max"],
                                    "last_resort": []}}


def test_seat_by_room_sol_on_a_tie(agents):
    pick, passed = O.choose_seat(LADDERS, {"chatgpt": "cold", "claude": "cold"}, set(), FAMILIES, agents=agents)
    assert pick["agent"] == "quick-sol61-xhigh" and pick["tier"] == "preferred" and passed == ["opus55-xhigh (claude cold)"]
    pick, _ = O.choose_seat(LADDERS, {"chatgpt": "hot", "claude": "on line"}, set(), FAMILIES, agents=agents)
    assert pick["agent"] == "quick-opus55-xhigh"


def test_neon_never_takes_over_short_frontier_families_even_from_a_cached_ladder(agents):
    from oc_seat_posture import call_families
    ladders = {"wallclock_optimizers": {"preferred": ["sol61-xhigh", "opus55-xhigh", "neon-xhigh"]}}
    families = call_families()
    pick, passed = O.choose_seat(ladders, {"chatgpt": "hot", "claude": "wall", "neon": None}, set(),
                            families, agents=agents)
    assert pick["agent"] == "quick-sol61-xhigh"
    assert any("Neon forbidden" in reason for reason in passed)
    pick, _ = O.choose_seat(ladders, {"chatgpt": "cold", "claude": "hot"}, set(), families, agents=agents)
    assert pick["agent"] == "quick-sol61-xhigh"
    pick, _ = O.choose_seat(ladders, {"chatgpt": "wall", "claude": "wall"}, {"neon"}, families, agents=agents)
    assert pick is None


def test_explicit_native_optimizer_refuses_before_any_start(monkeypatch):
    monkeypatch.setattr(O.subprocess, "run", lambda *_a, **_k: pytest.fail("no subprocess may start"))
    with pytest.raises(ValueError, match="Neon is forbidden"):
        O.start_seat("quick-neon-xhigh", "[ap:SOCKET]", None)
    for mode in ("clock", "tower"):
        assert O.cmd_start("[ap:PROG01]", agent="quick-neon-xhigh", mode=mode) == 3


def test_native_pass_liveness_reuses_the_host_occupancy_owner(meta, state, monkeypatch):
    import oc_agy
    sid = "agy-12345678-1234-4234-8234-123456789abc"
    record = {"created_at": NOW - 600, "updated_at": NOW, "phase": "attention",
              "owner": "owned", "durability": "verified", "own_turn": "running",
              "pending_inputs": [], "tasks": {"coverage": "complete", "items": []},
              "wake_pending": False, "fully_idle": False}
    monkeypatch.setattr(oc_agy, "connect", lambda **_kw: object())
    monkeypatch.setattr(oc_agy, "state", lambda *_a: record)
    meta["meta"] = FakeMeta(view(records={"quick": {"state": "running"}, "card": None}), {})
    st = {"last_start": {"at": NOW - 600, "session": sid}}
    facts_ = O.program_facts("[ap:ROOTAA]", known=[sid])
    assert O.pass_timing(st, facts_, NOW)["running"] == sid
    assert facts_["passes"][0]["state"] == "attention"
    assert O._fleet_busy(sid) is True
    record.update(phase="done", own_turn="idle", fully_idle=True)
    assert O._fleet_busy(sid) is False
    assert O.pass_timing(st, O.program_facts("[ap:ROOTAA]", known=[sid]), NOW)["state"] == "later"


def test_missing_native_pass_is_unknown_release_not_a_free_slot(monkeypatch):
    import oc_agy
    sid = "agy-12345678-1234-4234-8234-123456789abc"
    monkeypatch.setattr(oc_agy, "connect", lambda **_kw: object())
    monkeypatch.setattr(oc_agy, "state", lambda *_a: None)
    assert O.native_pass(sid)["state"] == "unknown"
    assert O._fleet_busy(sid) is True


def test_seat_skips_closed_and_wall_and_refuses_below_frontier(agents):
    pick, passed = O.choose_seat(LADDERS, {"chatgpt": "cold", "claude": "cold"}, {"chatgpt"}, FAMILIES, agents=agents)
    assert pick["agent"] == "quick-opus55-xhigh"
    assert "sol61-xhigh (chatgpt closed by the program's allocator line)" in passed
    pick, passed = O.choose_seat(LADDERS, {"chatgpt": "wall", "claude": "cold"}, {"claude"}, FAMILIES, agents=agents)
    assert pick is None and len(passed) == 4 and "sol61-max (chatgpt at its wall)" in passed
    # a posture that cannot be read: every band unknown, the ladder order decides
    pick, _ = O.choose_seat(LADDERS, None, set(), FAMILIES, agents=agents)
    assert pick["agent"] == "quick-sol61-xhigh" and pick["band"] == "unknown"


def test_seat_uses_the_default_ladder_when_the_page_has_none(agents):
    assert O.ladder_rungs({"helpers": {}})[1] is False
    pick, _ = O.choose_seat({"helpers": {}}, {"chatgpt": "hot", "claude": "cold"}, set(), FAMILIES, agents=agents)
    assert pick["agent"] == "quick-opus55-xhigh"


def facts(passes=(), first=NOW - 3 * HOUR, status="running"):
    return {"status": status, "first_started": first, "passes": list(passes)}


def test_first_pass_due_two_hours_in():
    t = O.pass_timing({}, facts(first=NOW - 1 * HOUR), NOW)
    assert t["state"] == "later" and t["due_at"] == NOW + HOUR and t["last"] is None
    assert O.pass_timing({}, facts(first=NOW - 3 * HOUR), NOW)["state"] == "due"


def test_running_pass_wins_and_done_sets_the_next():
    running = {"sid": "cc-a", "started": NOW - 600, "state": "busy", "at": NOW - 60}
    assert O.pass_timing({}, facts([running]), NOW)["state"] == "running"
    st = {"last_start": {"at": NOW - 2 * HOUR, "session": "cc-a"},
          "last_done": {"at": NOW - HOUR, "next": NOW + 2 * HOUR, "hot_list": "[ap:HOTHOT]"}}
    t = O.pass_timing(st, facts([{**running, "state": "idle"}]), NOW)
    assert t["state"] == "later" and t["due_at"] == NOW + 2 * HOUR and t["last"]["hot_list"] == "[ap:HOTHOT]"
    st["last_done"] = {"at": NOW - HOUR, "none": True, "why": "nothing left"}
    assert O.pass_timing(st, facts(), NOW)["state"] == "none"


def test_pass_without_done_falls_back_to_program_core():
    ended = {"sid": "cc-dead", "started": NOW - 5 * HOUR, "state": "ended", "at": NOW - 4 * HOUR}
    t = O.pass_timing({}, facts([ended]), NOW)       # no state file at all
    assert t["last"]["source"] == "program core" and t["due_at"] == NOW - 2 * HOUR and t["state"] == "due"


def test_skip_until_a_time_and_until_done():
    st = {"skip": {"at": NOW, "until": NOW + HOUR, "until_done": False, "why": "short program"}}
    assert O.pass_timing(st, facts(), NOW)["state"] == "skipped"
    assert O.pass_timing(st, facts(), NOW + 2 * HOUR)["state"] == "due"
    st = {"skip": {"at": NOW, "until": None, "until_done": True, "why": "short"}}
    assert O.pass_timing(st, facts(), NOW)["state"] == "skipped"
    assert O.pass_timing(st, facts(status="done"), NOW)["state"] == "finished"     # done: finished, never due


# ------------------------------------------------------------- a program finished by its own record (Leg 6)

def view(**over):
    """A Program Core program view: running by its sessions (leftover LIVE ones), its own records as given."""
    base = {"handle": "[ap:ROOTAA]", "kind": "quick", "name": "PROGRAM · x", "status": "running",
            "activity": "resting", "conductor": {"session": "cc-cond", "number": 1, "state": "idle"},
            "lifecycle": {"sealed": None}, "members": ("ses_live",), "records": None}
    return SimpleNamespace(**{**base, **over})


def card(state, at=NOW - 100 * HOUR, resumed_at=None):
    return {"state": state, "at": at, "text": "t", "owed": [], "resumed_at": resumed_at, "seal_request": None}


@pytest.mark.parametrize("over, declared", [
    ({"records": {"quick": {"state": "done"}, "card": None}}, "done"),                       # quick_state done
    ({"records": {"quick": {"state": "halted"}, "card": None}}, "halted"),                   # quick_state halted
    ({"kind": "full", "records": {"quick": None, "card": card("done")}}, "done"),            # a full program's card
    ({"kind": "full", "records": {"quick": None, "card": card("halted")}}, "halted"),
    ({"lifecycle": {"sealed": "completed"}, "records": None}, "sealed"),                     # the seal
    ({"records": {"quick": {"state": "done"}, "card": card("done", resumed_at=NOW)}}, "done"),   # a resume stamp aside
    ({"records": {"quick": {"state": "running"}, "card": None}}, "running"),
    ({"kind": "full", "records": {"quick": None, "card": card("done", resumed_at=NOW)}}, "UNKNOWN"),  # superseded
    ({"records": {"quick": {}, "card": None}}, "UNKNOWN"),                                   # no quick_state: today's
    ({"records": None}, None),                                                               # the root not read yet
])
def test_declared_status_is_program_cores_rule_without_liveness(over, declared):
    assert O.declared_status(view(**over)) == declared


class RealMetaFixture:
    """Isolated real Store/Meta/Room spec backing program_facts without FakeMeta or fake Room responses."""

    def __init__(self, program_view, sessions, fresh=None):
        self.view, self.index, self.fresh = program_view, dict(sessions or {}), dict(fresh or {})

    def open_meta(self, **_kw):
        import time as _time
        from engine.meta import Meta, rules
        from engine.meta.feeds import MemoryClaude, MemoryOpenCode, MemoryRecords
        from engine.seats import Seats
        from fixtures.w1_fixtures import make_card1, make_meta_store

        v = self.view
        handle = v.handle
        kind = v.kind or "quick"
        name = v.name or "PROGRAM · x"
        records_in = v.records if isinstance(v.records, dict) else {}
        quick = records_in.get("quick") if isinstance(records_in.get("quick"), dict) else None
        card_rec = records_in.get("card") if isinstance(records_in.get("card"), dict) else None
        lifecycle_in = v.lifecycle if isinstance(v.lifecycle, dict) else {}
        sealed = lifecycle_in.get("sealed")

        def _phase_of(state_str):
            return {"busy": "running", "waiting": "waiting", "idle": "done",
                    "ended": "gone", "attention": "attention", "unknown": "unknown"}.get(state_str, "done")

        def _card_for(s):
            ph = _phase_of(s.state.value)
            at = s.state.at if s.state.at is not None else (s.started or NOW)
            return make_card1(
                s.id, phase=ph, program=handle, role=s.role,
                lifetime_class="conductor" if s.role == "conductor" else "job",
                updated_at=at,
            )

        oc_feed = MemoryOpenCode()
        cc_feed = MemoryClaude()
        oc_fresh_cards = {}
        store_rows = []
        registry = []
        tenures = []
        cond = v.conductor if isinstance(v.conductor, dict) and v.conductor.get("session") else None
        if cond is not None:
            raw_csid = str(cond["session"])
            # Real oc_binding.row_binding requires canonical cc-<uuid> / agy-<uuid> / ses_… IDs.
            if raw_csid.startswith("cc-") and len(raw_csid) != 39:
                csid = "cc-00000000-0000-4000-8000-000000000001"
            elif raw_csid.startswith("agy-") and len(raw_csid) != 40:
                csid = "agy-00000000-0000-4000-8000-000000000001"
            else:
                csid = raw_csid
            cnum = int(cond.get("number") or 1)
            cphase = _phase_of(cond.get("state") or "idle")
            ccard = make_card1(csid, phase=cphase, program=handle, role="conductor",
                               lifetime_class="conductor", updated_at=NOW - HOUR)
            registry.append({"number": cnum, "execution": {"backend": rules.backend_of(csid), "id": csid},
                             "state": "running"})
            tenures.append({"program": handle, "number": cnum, "session": csid, "state": "running",
                            "since": NOW - 3 * HOUR})
            if csid not in self.index and csid not in self.fresh:
                store_rows.append({
                    "id": csid, "backend": rules.backend_of(csid), "program": handle,
                    "kind": "conductor", "role": "conductor", "title": f"{handle}-{cnum:03d}",
                    "created": NOW - 3 * HOUR, "recency": NOW - HOUR,
                    "busy": 1 if cond.get("state") == "busy" else 0,
                    "facts": {"id": csid, "execution_id": csid, "program": handle, "role": "conductor",
                              "labels": {"program": handle, "registry_n": cnum}, "card1": ccard},
                })
                if rules.backend_of(csid) == "claude":
                    cc_feed.put({"id": csid, "execution_id": csid, "program": handle, "role": "conductor",
                                 "labels": {"program": handle, "registry_n": cnum},
                                 "created": NOW - 3 * HOUR, "recency": NOW - HOUR, "card1": ccard})
                elif rules.backend_of(csid) == "opencode":
                    oc_feed.write({"id": csid, "title": f"{handle}-{cnum:03d}",
                                   "metadata": {"program": handle, "kind": "conductor", "conductor_n": cnum},
                                   "time": {"created": int((NOW - 3 * HOUR) * 1000),
                                            "updated": int((NOW - HOUR) * 1000)}})
                    oc_fresh_cards[csid] = ccard

        all_ids = list(dict.fromkeys([*self.index, *self.fresh]))
        for sid in all_ids:
            idx_s = self.index.get(sid)
            fr_s = self.fresh.get(sid) or idx_s
            if idx_s is not None:
                c_idx = _card_for(idx_s)
                created = idx_s.started if idx_s.started is not None else NOW - HOUR
                at = idx_s.state.at if idx_s.state.at is not None else created
                store_rows.append({
                    "id": sid, "backend": rules.backend_of(sid), "program": handle,
                    "kind": "seat", "role": idx_s.role, "title": sid,
                    "created": created, "recency": at,
                    "busy": 1 if idx_s.state.value == "busy" else 0,
                    "facts": {"id": sid, "title": sid, "metadata": {"program": handle, "row": idx_s.role},
                              "time": {"created": int(created * 1000), "updated": int(at * 1000)},
                              "card1": c_idx},
                })
            if fr_s is not None:
                c_fr = _card_for(fr_s)
                created = fr_s.started if fr_s.started is not None else NOW - HOUR
                at = fr_s.state.at if fr_s.state.at is not None else created
                if rules.backend_of(sid) == "opencode":
                    oc_feed.write({
                        "id": sid, "title": sid,
                        "metadata": {"program": handle, "kind": "seat", "row": fr_s.role},
                        "time": {"created": int(created * 1000), "updated": int(at * 1000)},
                    })
                    if fr_s.state.value == "busy":
                        oc_feed.busy.add(sid)
                    oc_fresh_cards[sid] = c_fr
                elif rules.backend_of(sid) == "claude":
                    cc_feed.put({
                        "id": sid, "execution_id": sid, "program": handle, "role": fr_s.role or "worker",
                        "created": created, "recency": at, "card1": c_fr,
                    })
        oc_feed.card = lambda sid, **_k: dict(oc_fresh_cards[sid]) if sid in oc_fresh_cards else make_card1(
            sid, phase="unknown", program=handle, updated_at=NOW)

        pause_iso = _time.strftime("%Y-%m-%dT%H:%M:%SZ", _time.gmtime(NOW - 60))
        note_blocks = ["```yaml\nprogram_interface:\n  schema_version: 1\n  sessions: []\n```"]
        if kind == "quick":
            q_lines = ["policy:\n  profile: quick"]
            if quick is not None:
                if quick.get("state"):
                    q_lines.append(f"quick_state:\n  state: {quick['state']}")
                else:
                    q_lines.append("quick_state: {}")
            note_blocks.append("```yaml\n" + "\n".join(q_lines) + "\n```")
        if v.status == "paused":
            note_blocks.append(f"```yaml\npause:\n  paused_at: \"{pause_iso}\"\n  by: Dan\n  why: paused\n```")
        note = "\n\n".join(note_blocks) + "\n"

        prog_records = {}
        if quick is not None:
            prog_records["quick"] = dict(quick)
        if card_rec is not None:
            prog_records["card"] = dict(card_rec)
        if v.status == "paused":
            prog_records["pause"] = {"paused_at": pause_iso, "by": "Dan", "why": "paused"}

        records_feed = MemoryRecords()
        records_feed.roots[handle] = {
            "id": "11111111-aaaa-4111-8111-111111111111",
            "name": f"{handle} {name} #prog-root",
            "note": note,
            "registry": registry,
            "children": [],
        }
        if card_rec is not None:
            records_feed.cards[handle] = dict(card_rec)
        if sealed:
            records_feed.seals[handle] = {
                "state": "sealed", "outcome": str(sealed), "seal": "[ap:SEAL01]", "sealed_at": int(NOW * 1000)
            }

        quick_state = (quick or {}).get("state") if quick is not None else None
        store = make_meta_store(
            sessions=store_rows,
            programs=[{
                "handle": handle, "name": name, "kind": kind, "registry": registry, "note": note,
                "status": quick_state or v.status,
                "records": prog_records if (prog_records or records_in) else None,
            }],
            tenures=tenures,
            now=NOW,
        )
        return Meta(store, Seats(store), feeds={"opencode": oc_feed, "claude": cc_feed, "records": records_feed},
                    clock=lambda: NOW)


FakeMeta = RealMetaFixture


def sess(sid, state, role=None, started=NOW - HOUR, at=NOW - 60):
    return SimpleNamespace(id=sid, role=role, started=started, state=SimpleNamespace(value=state, at=at))


@pytest.fixture
def meta(monkeypatch):
    import oc_meta
    holder = {}

    def _open(**kw):
        spec = holder["meta"]
        return spec.open_meta(**kw) if hasattr(spec, "open_meta") else spec

    monkeypatch.setattr(oc_meta, "open_meta", _open)
    return holder


@pytest.mark.parametrize("over", [
    {"records": {"quick": {"state": "done"}, "card": None}},
    {"records": {"quick": {"state": "halted"}, "card": None}},
    {"lifecycle": {"sealed": "completed"}},
    {"kind": "full", "records": {"quick": None, "card": card("done")}},
])
def test_a_finished_program_with_live_looking_sessions_is_never_rung_counted_or_due(over, meta, state, monkeypatch,
                                                                                    capsys):
    meta["meta"] = FakeMeta(view(**over), {"ses_live": sess("ses_live", "busy")})
    facts_ = {**O.program_facts("[ap:ROOTAA]"), "first_started": NOW - 3 * HOUR, "last_active": NOW}   # working "now"
    sealed_case = bool((over.get("lifecycle") or {}).get("sealed"))
    if sealed_case:
        assert facts_["status"] == "sealed" and O.finished_reason(facts_)
    else:
        assert facts_["status"] == "running" and O.finished_reason(facts_)
    action, why, _ = O.doorbell({}, facts_, NOW)
    if sealed_case:
        assert action == "none" and why == "finished: status sealed"
    else:
        assert action == "none" and why.startswith("finished: its own record says")
    assert O.pass_timing({}, facts_, NOW)["state"] == "finished"
    # the sweep: never rung, never active for the once-over; a running program beside it is unchanged
    monkeypatch.setattr(O, "STATE", state)
    monkeypatch.setattr(O, "halted", lambda: None)
    monkeypatch.setattr(O, "running_programs", lambda: (["[ap:ROOTAA]", "[ap:ROOTBB]"], None))
    monkeypatch.setattr(O, "program_facts", lambda p, fresh=True, known=(): facts_ if p == "[ap:ROOTAA]" else live())
    sent = {"ring": [], "inbox": [], "fleet": []}
    result = O.sweep(NOW, **stubs(sent))
    assert [(r["program"], r["action"]) for r in result["programs"]] == [("[ap:ROOTAA]", "none"), ("[ap:ROOTBB]", "ring")]
    assert [p for p, _ in sent["ring"]] == ["[ap:ROOTBB]"] and result["fleet"]["active"] == ["[ap:ROOTBB]"]
    assert "1 active program" in result["fleet"]["why"]
    # status: finished is collapsed in the fleet default, and shown in full for a named program or --all
    O.cmd_status(None)
    fleet_out = capsys.readouterr().out
    assert "[ap:ROOTAA]" not in fleet_out and "+1 more finished · --all" in fleet_out
    assert "[ap:ROOTBB]" in fleet_out
    O.cmd_status("[ap:ROOTAA]")
    single_out = capsys.readouterr().out
    line = next(x for x in single_out.splitlines() if x.startswith("[ap:ROOTAA]"))
    if sealed_case:
        assert "sealed" in line and "finished: no pass due" in line and "DUE" not in line
    else:
        assert "by its record (Program Core reads running)" in line and "finished: no pass due" in line and "DUE" not in line
    O.cmd_status(None, show_all=True)
    all_out = capsys.readouterr().out
    all_line = next(x for x in all_out.splitlines() if x.startswith("[ap:ROOTAA]"))
    if sealed_case:
        assert "sealed" in all_line and "finished: no pass due" in all_line and "DUE" not in all_line
    else:
        assert "by its record (Program Core reads running)" in all_line and "finished: no pass due" in all_line and "DUE" not in all_line
    assert "more finished · --all" not in all_out
    # the once-over's brief lists only the running program
    rows = [O.program_status(p, NOW) for p in ("[ap:ROOTAA]", "[ap:ROOTBB]")]
    assert [r["program"] for r in rows if not r["finished"]] == ["[ap:ROOTBB]"]


def test_a_running_program_is_unchanged(meta):
    meta["meta"] = FakeMeta(view(records={"quick": {"state": "running"}, "card": None}),
                            {"ses_live": sess("ses_live", "busy")})
    facts_ = O.program_facts("[ap:ROOTAA]")
    assert facts_["declared"] == "running" and O.finished_reason(facts_) is None
    assert O.doorbell({}, {**facts_, "first_started": NOW - 3 * HOUR, "last_active": NOW}, NOW)[0] == "ring"


@pytest.mark.parametrize("next_due", [None, NOW - HOUR, NOW + HOUR])
def test_program_core_pause_hides_due_without_changing_the_schedule(next_due, meta, state, monkeypatch, capsys):
    """Program Core alone owns pause; unpause brings back the same schedule, not a new two-hour clock."""
    program = "[ap:ROOTAA]"
    st = {"reminders": {"due": NOW - HOUR, "sent": [], "inbox": None}}
    if next_due is not None:
        st.update(last_start={"at": NOW - 4 * HOUR, "session": "ses_pass"},
                  last_done={"at": NOW - 3 * HOUR, "next": next_due, "hot_list": "[ap:HOTHOT]"})
    O.save_state(program, st)
    path = O.state_file(program)
    before = path.read_bytes()
    program_view = view(status="paused", records={"quick": {"state": "running"}, "card": None})
    meta["meta"] = FakeMeta(program_view, {"ses_live": sess("ses_live", "busy", started=NOW - 3 * HOUR)})
    monkeypatch.setattr(O, "STATE", state)
    monkeypatch.setattr(O, "halted", lambda: None)
    monkeypatch.setattr(O.time, "time", lambda: NOW)
    # Also exercise a pause observed after the sweep selected its running-program inventory.
    monkeypatch.setattr(O, "running_programs", lambda: ([program], None))
    sent = {"ring": [], "inbox": [], "fleet": []}

    assert O.program_status(program, NOW)["timing"]["state"] == "paused"
    assert O.cmd_status(program) == 0
    out = capsys.readouterr().out
    assert "paused" in out and "DUE" not in out
    assert O.cmd_status(program, as_json=True) == 0
    assert json.loads(capsys.readouterr().out)["programs"][0]["timing"]["state"] == "paused"
    result = O.sweep(NOW, no_fleet=True, **stubs(sent))
    assert result["programs"][0]["action"] == "none"
    assert not sent["ring"] and not sent["inbox"] and result["fleet"]["active"] == []
    assert path.read_bytes() == before

    program_view.status = "running"  # the owner's answer changes; no optimizer pause record is written
    timing = O.program_status(program, NOW)["timing"]
    assert timing["due_at"] == (next_due if next_due is not None else NOW - HOUR)
    assert timing["state"] == ("later" if next_due and next_due > NOW else "due")
    result = O.sweep(NOW, no_fleet=True, **stubs(sent))
    assert result["programs"][0]["action"] == ("none" if timing["state"] == "later" else "ring")
    if timing["state"] == "due":
        assert len(sent["ring"]) == 1 and "🏎️ Wall-clock optimizer due" in sent["ring"][0][1]


@pytest.mark.parametrize("records", [
    {"quick": {"state": "done"}, "card": None},
    {"quick": None, "card": card("halted")},
])
def test_program_core_pause_is_not_overridden_by_an_underlying_finished_record(records, meta, state, capsys):
    program_view = view(status="paused", records=records)
    meta["meta"] = FakeMeta(program_view, {"ses_live": sess("ses_live", "idle", started=NOW - 3 * HOUR)})
    facts_ = O.program_facts("[ap:ROOTAA]")
    assert facts_["declared"] == "paused"  # preserve Core's answer, not a second pause rule
    assert O.finished_reason(facts_) is None
    assert O.pass_timing({}, facts_, NOW)["state"] == "paused"
    assert O.cmd_status("[ap:ROOTAA]") == 0
    out = capsys.readouterr().out
    assert "paused" in out and "finished: no pass due" not in out and "DUE" not in out


def test_a_pass_still_busy_reads_running_though_program_core_has_no_stamp_row(meta, state, capsys):
    """Leg 6's second item: an OpenCode pass reaches Program Core with no ANALYST.wallclock role; the state file's own
    record of the start finds it, read fresh, so start refuses (exit 2), the sweep rings nothing and status says so."""
    st = {"last_start": {"at": NOW - 600, "session": "ses_pass", "socket": "[ap:SOCKET]"}}
    O.save_state("[ap:ROOTAA]", st)
    meta["meta"] = FakeMeta(view(records={"quick": {"state": "running"}, "card": None},
                                 members=("ses_live", "ses_pass")),
                            {"ses_live": sess("ses_live", "busy"), "ses_pass": sess("ses_pass", "idle")},
                            fresh={"ses_pass": sess("ses_pass", "busy", started=NOW - 600)})
    assert O.pass_sessions(st) == ["ses_pass"]
    assert O.program_facts("[ap:ROOTAA]")["passes"] == []                         # by the role alone: not found
    facts_ = O.program_facts("[ap:ROOTAA]", known=O.pass_sessions(st))
    assert [(p["sid"], p["state"]) for p in facts_["passes"]] == [("ses_pass", "busy")]
    timing = O.pass_timing(st, facts_, NOW)
    assert timing["state"] == "running" and timing["running"] == "ses_pass"
    assert O.doorbell(st, {**facts_, "first_started": NOW - 3 * HOUR, "last_active": NOW}, NOW)[0] == "none"
    assert O.program_status("[ap:ROOTAA]", NOW)["timing"]["state"] == "running"
    assert O.cmd_start("[ap:ROOTAA]") == 2 and "already runs" in capsys.readouterr().out
    # once its session ends, it reads ended at Program Core's time, never "ended —"
    meta["meta"].fresh = {"ses_pass": sess("ses_pass", "idle", started=NOW - 600, at=NOW - 60)}
    timing = O.pass_timing(st, O.program_facts("[ap:ROOTAA]", known=["ses_pass"]), NOW)
    assert timing["state"] == "later" and timing["last"]["ended"] == NOW - 60


def test_done_skip_status_round_trip(state, monkeypatch, capsys):
    monkeypatch.setattr(O, "program_facts", lambda p, fresh=True, known=(): facts())
    assert O.main(["done", "ROOTAA", "--hot-list", "HOTHOT", "--next", "3h"]) == 0
    st = json.loads((state / "programs" / "ROOTAA.json").read_text())
    assert st["last_done"]["next"] == NOW + 3 * HOUR and st["last_done"]["hot_list"] == "[ap:HOTHOT]"
    why = state / "why.txt"
    why.write_text("a 40-minute program\n")
    assert O.main(["skip", "ROOTAA", "--until", "4h", "--why-file", str(why)]) == 0
    capsys.readouterr()
    assert O.main(["status", "ROOTAA", "--json"]) == 0
    row = json.loads(capsys.readouterr().out)["programs"][0]
    assert row["timing"]["state"] == "skipped" and row["skip"]["why"] == "a 40-minute program"
    assert O.main(["skip", "ROOTAA", "--clear"]) == 0
    capsys.readouterr()
    assert O.main(["status", "ROOTAA"]) == 0
    out = capsys.readouterr().out
    assert "next due 2027-01-15T11:00Z (in 3h 00m)" in out and "hot list [ap:HOTHOT]" in out and "Fleet once-over: none yet" in out


def test_status_all_flag_and_json_keep_finished_programs(state, monkeypatch, capsys):
    for core, status in (("ACTV01", "running"), ("DONE01", "done"), ("SEAL01", "sealed")):
        O.save_state(f"[ap:{core}]", {})
    table = {
        "[ap:ACTV01]": facts(),
        "[ap:DONE01]": {**facts(), "status": "done", "declared": "done"},
        "[ap:SEAL01]": {**facts(), "status": "sealed", "declared": "sealed"},
    }
    monkeypatch.setattr(O, "running_programs", lambda: (["[ap:ACTV01]"], None))
    monkeypatch.setattr(O, "program_facts", lambda p, fresh=True, known=(): table[p])
    assert O.main(["status"]) == 0
    default_out = capsys.readouterr().out
    assert "[ap:ACTV01]" in default_out
    assert "[ap:DONE01]" not in default_out and "[ap:SEAL01]" not in default_out
    assert "+2 more finished · --all" in default_out
    assert O.main(["status", "--all"]) == 0
    all_out = capsys.readouterr().out
    assert "[ap:DONE01]" in all_out and "[ap:SEAL01]" in all_out and "more finished" not in all_out
    assert O.main(["status", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert {row["program"] for row in data["programs"]} == {"[ap:ACTV01]", "[ap:DONE01]", "[ap:SEAL01]"}


def test_done_and_skip_refuse_bad_input(state, capsys):
    assert O.main(["done", "ROOTAA", "--hot-list", "[ap:HOTHOT]", "--next", "30m"]) == 2
    assert O.main(["done", "ROOTAA", "--hot-list", "[ap:HOTHOT]", "--next", "none"]) == 2
    assert O.main(["done", "ROOTAA", "--hot-list", "hot list", "--next", "3h"]) == 2
    why = state / "why.txt"
    why.write_text("because")
    assert O.main(["skip", "ROOTAA", "--until", "2020-01-01T00:00Z", "--why-file", str(why)]) == 2
    assert O.main(["skip", "ROOTAA", "--until", "4h"]) == 2
    assert not (state / "programs" / "ROOTAA.json").exists()


RECORDS = {"name": "[ap:ROOTAA] ⚡ QUICK PROGRAM · The composer", "quick": True, "policy": {"job": "[ap:JOBJOB]"},
           "plan": "[ap:JOBJOB]", "working": None, "hot_list": None, "maps": ["[ap:K8FSEV]"], "stage": None,
           "tests": {}}


@pytest.fixture
def start_env(state, agents, monkeypatch):
    import oc_seat_posture as P
    seen = {}
    monkeypatch.setattr(O, "program_facts", lambda p, fresh=True, known=(): facts())
    monkeypatch.setattr(O, "program_records", lambda p: dict(RECORDS))
    monkeypatch.setattr(O, "allocator_line", lambda p: ([("[ap:ROOTAA] quick_state", {"last_line": "lines 2 · closed: go"})], None))
    monkeypatch.setattr(P, "look_closed", lambda p: set())
    monkeypatch.setattr(P, "read_ladders", lambda: (LADDERS, "[ap:UM3CSW]"))
    monkeypatch.setattr(P, "read_bands", lambda: ({"chatgpt": "hot", "claude": "cold"}, "22:00 UTC", None))
    monkeypatch.setattr(P, "call_families", lambda: dict(FAMILIES))
    monkeypatch.setattr(P, "AGENTS", agents)

    def fake_digest(program, since=None, until=None, out=None, use_cache=True):
        seen["digest_since"] = since
        return state / "d" / "digest.md", {"window": {"since": int((NOW - 3 * HOUR) * 1000)}}
    monkeypatch.setattr(O, "digest", fake_digest)

    def fake_socket(parent, name, content):
        seen.update(parent=parent, name=name, content=content)
        return "[ap:SOCKET]"
    monkeypatch.setattr(O, "write_socket", fake_socket)

    def fake_seat(agent, socket, program):
        seen.update(agent=agent, socket=socket, program=program)
        return "cc-12345678-1234-1234-1234-123456789abc", "🚀 …", 0
    monkeypatch.setattr(O, "start_seat", fake_seat)
    return seen


def test_start_writes_socket_prompt_and_state(start_env, state, capsys):
    note = state / "note.txt"
    note.write_text("U05 lands next; the fixture rewrite looks slow\n")
    assert O.main(["start", "ROOTAA", "--note-file", str(note)]) == 0
    out = capsys.readouterr().out
    assert start_env["agent"] == "quick-opus55-xhigh" and start_env["parent"] == "[ap:ROOTAA]"
    assert start_env["name"] == "⚡ QUICK · WALL-CLOCK OPTIMIZER · since 05:00 UTC · quick-opus55-xhigh"
    prompt = start_env["content"]
    assert prompt.startswith("session_role: WALLCLOCK_OPTIMIZER\n") and "[ap:3XGMY1]" in prompt
    for line in ("Program: [ap:ROOTAA] · quick · The composer", f"Digest: {state / 'd' / 'digest.md'} (JSON beside it).",
                 "Hot list: none yet (create `🏎️ Wall-clock hot list` beneath the root [ap:ROOTAA])",
                 "Previous pass: none", "Plan: the job [ap:JOBJOB]", "[ap:K8FSEV]",
                 "Allocator line: lines 2 · closed: go (from [ap:ROOTAA] quick_state) · closed: go",
                 "From the Conductor: U05 lands next; the fixture rewrite looks slow",
                 'End with: oc.sh optimizer done "[ap:ROOTAA]" --hot-list "[ap:H]" --next ‹duration|none›'):
        assert line in prompt, line
    assert start_env["digest_since"] is None                       # the first pass: from the first worker
    st = json.loads((state / "programs" / "ROOTAA.json").read_text())
    assert st["last_start"]["session"].startswith("cc-12345678") and st["last_start"]["socket"] == "[ap:SOCKET]"
    assert "oc_seat.sh wait cc-12345678-1234-1234-1234-123456789abc --max 3000" in out


def test_start_dry_run_writes_nothing(start_env, state, capsys):
    assert O.main(["start", "ROOTAA", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "dry run: nothing written" in out and "--row ANALYST.wallclock --no-wait" in out
    assert "content" not in start_env and "agent" not in start_env and not (state / "programs").exists()


def test_start_refuses_while_a_pass_runs_and_when_no_rung_is_open(start_env, monkeypatch, capsys):
    import oc_seat_posture as P
    monkeypatch.setattr(O, "program_facts", lambda p, fresh=True, known=(): facts([{"sid": "cc-run", "started": NOW, "state": "busy"}]))
    assert O.main(["start", "ROOTAA"]) == 2 and "cc-run" in capsys.readouterr().out
    monkeypatch.setattr(O, "program_facts", lambda p, fresh=True, known=(): facts())
    monkeypatch.setattr(P, "read_bands", lambda: ({"chatgpt": "wall", "claude": "wall"}, "22:00 UTC", None))
    assert O.main(["start", "ROOTAA"]) == 3 and "content" not in start_env


def test_full_program_socket_beneath_working_notes_with_an_older_hot_list(start_env, monkeypatch):
    monkeypatch.setattr(O, "program_records", lambda p: {**RECORDS, "quick": False, "plan": "[ap:STATES]",
                                                         "working": {"uuid": "abcdef12-0000-0000-0000-000000000000"},
                                                         "hot_list": {"handle": "[ap:OLDHOT]", "older": True},
                                                         "tests": {"protocol": "[ap:4O9R23]", "cadence": "conductor"}})
    assert O.main(["start", "ROOTAA", "--agent", "sol61-max"]) == 0
    assert start_env["parent"].startswith("abcdef12") and start_env["agent"] == "quick-sol61-max"
    prompt = start_env["content"]
    assert "Hot list: [ap:OLDHOT] (an older 🔥 Test hot list: rename it" in prompt and "Plan: ConductorState [ap:STATES]" in prompt
    assert "Tests: protocol [ap:4O9R23] · cadence conductor" in prompt and '--hot-list "[ap:OLDHOT]"' in prompt


def test_start_seat_reads_the_session_from_the_launch_line(monkeypatch):
    import oc_receipt
    sid = "cc-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    rec = oc_receipt.format_receipt(oc_receipt.build_receipt(
        "ok", session=sid, socket="[ap:SOCKET]", agent="quick-opus55-xhigh", root="[ap:ROOTAA]",
        allocation="created", ignited=True))

    class Done:
        returncode = 0
        stdout = ("🎛️ posture 22:00 UTC · worker claude cold\n"
                  f"🚀 QUICK WORKER {sid} · quick-opus55-xhigh (…) · socket [ap:SOCKET]\n"
                  f"🛎️ wait {sid}\n{rec}\n")
        stderr = ""
    seen = {}
    monkeypatch.setattr(O.subprocess, "run", lambda cmd, **kw: seen.setdefault("cmd", cmd) and Done())
    got, _out, code = O.start_seat("quick-opus55-xhigh", "[ap:SOCKET]", "[ap:ROOTAA]")
    assert got == sid and code == 0
    assert seen["cmd"][2:] == ["quick", "--agent", "quick-opus55-xhigh", "--socket", "[ap:SOCKET]", "--program",
                               "[ap:ROOTAA]", "--row", "ANALYST.wallclock", "--no-wait", "--json"]
    # Prose-only output without a Contract C receipt never falls back to prose parsing.
    monkeypatch.setattr(O.subprocess, "run", lambda cmd, **kw: type("P", (), {
        "returncode": 0, "stdout": f"🚀 QUICK WORKER {sid} · quick-opus55-xhigh\n", "stderr": ""})())
    assert O.start_seat("quick-opus55-xhigh", "[ap:SOCKET]", "[ap:ROOTAA]")[0] is None


def test_the_optimizers_own_passes_are_support_in_the_digest():
    # Title wording alone never classifies a pass session; typed launch stamp row does (even when retitled).
    assert not O.is_pass_session({"title": "▸ ⚡ quick worker · [ap:SOCKET] · WALLCLOCK OPTIMIZER · since"})
    assert O.is_pass_session({"title": "Renamed session"}, {"record": {"labels": {"stamp_v": 1, "row": "ANALYST.wallclock"}}})
    assert O.is_pass_session({"title": "Renamed session", "row": "ANALYST.wallclock"})
    assert not O.is_pass_session({"title": "▸ ⚡ quick worker · [ap:SOCKET] · IMPLEMENTER"})
    s = session("p", "WALL-CLOCK OPTIMIZER", [(0, 30)])
    assert O.critical_path([s], {}, 0, 60 * MIN)["primary_sessions"] == []


# ------------------------------------------------------------------------------ sweep · fleet · install

def live(**over):
    """Program Core's facts for a running program with a live Conductor, working now, first started 3 h ago."""
    return {"status": "running", "conductor": {"session": "cc-cond", "number": 1, "state": "idle"},
            "activity": "resting", "first_started": NOW - 3 * HOUR, "last_active": NOW - 60, "passes": [], **over}


def test_doorbell_rings_after_the_grace_once_per_period_then_tells_the_inbox():
    st = {}
    due = NOW - 3 * HOUR + 2 * HOUR                      # the first pass fell due an hour ago
    assert O.doorbell(st, live(first_started=NOW - 2 * HOUR - 10 * 60), NOW)[1].startswith("due ")   # inside the grace
    action, why, rem = O.doorbell(st, live(last_active=NOW), NOW)
    assert action == "ring" and "reminder 1" in why and rem == {"due": due, "sent": [], "inbox": None}
    st["reminders"] = {**rem, "sent": [NOW]}
    assert O.doorbell(st, live(last_active=NOW + HOUR), NOW + HOUR)[0] == "none"                       # once per due period
    action, why, rem = O.doorbell(st, live(last_active=NOW + O.REMIND_EVERY_S), NOW + O.REMIND_EVERY_S)
    assert action == "ring" and "reminder 2" in why
    st["reminders"] = {**rem, "sent": [NOW, NOW + O.REMIND_EVERY_S]}
    assert O.doorbell(st, live(last_active=NOW + O.REMIND_EVERY_S + HOUR), NOW + O.REMIND_EVERY_S + HOUR)[0] == "none"
    action, why, rem = O.doorbell(st, live(last_active=NOW + 2 * O.REMIND_EVERY_S), NOW + 2 * O.REMIND_EVERY_S)
    assert action == "inbox" and "2 reminders" in why
    st["reminders"] = {**rem, "inbox": NOW + 2 * O.REMIND_EVERY_S}
    assert O.doorbell(st, live(last_active=NOW + 5 * O.REMIND_EVERY_S), NOW + 5 * O.REMIND_EVERY_S)[0] == "none"      # silent after the inbox
    st["last_done"] = {"at": NOW + 5 * O.REMIND_EVERY_S, "next": NOW + 5 * O.REMIND_EVERY_S + HOUR}
    st["last_start"] = {"at": NOW + 5 * O.REMIND_EVERY_S - 600, "session": "cc-p"}
    later = NOW + 5 * O.REMIND_EVERY_S + HOUR + O.GRACE_S + 60                  # a new due: a new period
    action, _why, rem = O.doorbell(st, live(last_active=later - 60), later)
    assert action == "ring" and rem["sent"] == [] and rem["inbox"] is None


@pytest.mark.parametrize("facts_over, state, words", [
    ({"status": "done"}, {}, "status done"),
    ({"status": "halted"}, {}, "status halted"),
    ({"conductor": None}, {}, "no live Conductor"),
    ({"activity": "no live Conductor"}, {}, "no live Conductor"),
    ({"last_active": NOW - 31 * 60}, {}, "no work in the last 30 minutes"),
    ({"passes": [{"sid": "cc-p", "started": NOW - 600, "state": "busy", "at": NOW}]}, {}, "running"),
    ({}, {"skip": {"at": NOW, "until": NOW + HOUR, "until_done": False, "why": "short"}}, "skipped"),
    ({}, {"last_start": {"at": NOW - HOUR, "session": "cc-p"}, "last_done": {"at": NOW - 600, "none": True, "why": "w"}},
     "none"),
    ({}, {"last_start": {"at": NOW - HOUR, "session": "cc-p"}, "last_done": {"at": NOW - 600, "next": NOW + HOUR}},
     "later"),
    ({"error": "store unreadable"}, {}, "Program Core unreadable"),
])
def test_doorbell_exclusions(facts_over, state, words):
    action, why, _rem = O.doorbell(state, live(**facts_over), NOW)
    assert action == "none" and words in why


def test_an_allocator_pause_halt_stop_or_zero_lines_holds_the_doorbell():
    assert O.paused_by_line([("root", {"state": "paused"})])
    assert O.paused_by_line([("root", {"state": "stopped"})])
    assert O.paused_by_line([("root", {"state": "halted"})])
    assert O.paused_by_line([("root", {"state": "running", "lines": 0})])
    assert O.paused_by_line([("root", {"state": "running", "lines": 2,
                                       "last_line": "🎛️ ALLOCATOR · pause · words · lines 0"})]) is None
    assert O.paused_by_line([]) is None


@pytest.fixture
def sweep_env(state, monkeypatch):
    sent = {"ring": [], "inbox": [], "fleet": []}
    monkeypatch.setattr(O, "STATE", state)
    monkeypatch.setattr(O, "halted", lambda: None)
    monkeypatch.setattr(O, "running_programs", lambda: (["[ap:ROOTAA]", "[ap:ROOTBB]"], None))
    monkeypatch.setattr(O, "program_facts", lambda p, fresh=True, known=(): live(name=f"PROGRAM · {p}"))
    return sent


def stubs(sent, block=None):
    return dict(ring=lambda p, text: sent["ring"].append((p, text)) or (0, "delivered"),
                inbox=lambda text: sent["inbox"].append(text) or (0, "delivered"),
                start_fleet=lambda now: sent["fleet"].append(now) or {"state": "started", "run": "FO-x"},
                lines=lambda p: ([("q", block)] if block else [], None))


def test_sweep_rings_records_and_starts_the_once_over(sweep_env, state):
    result = O.sweep(NOW, **stubs(sweep_env))
    assert [r["action"] for r in result["programs"]] == ["ring", "ring"]
    program, text = sweep_env["ring"][0]
    assert program == "[ap:ROOTAA]" and text.startswith("🏎️ Wall-clock optimizer due · [ap:ROOTAA] · last pass never")
    assert "(a script's reminder, not Dan's or the Manager's)" in text and 'optimizer start "[ap:ROOTAA]"' in text
    assert json.loads((state / "programs" / "ROOTAA.json").read_text())["reminders"]["sent"] == [NOW]
    assert result["fleet"]["action"] == "start" and sweep_env["fleet"] == [NOW]
    again = O.sweep(NOW + 600, **stubs(sweep_env))                       # the same period: no second ring
    assert [r["action"] for r in again["programs"]] == ["none", "none"] and len(sweep_env["ring"]) == 2


def test_sweep_dry_run_sends_nothing_and_writes_nothing(sweep_env, state):
    result = O.sweep(NOW, dry_run=True, **stubs(sweep_env))
    assert [r["action"] for r in result["programs"]] == ["ring", "ring"] and result["fleet"]["action"] == "would start"
    assert sweep_env == {"ring": [], "inbox": [], "fleet": []} and not (state / "programs").exists()


def test_sweep_holds_for_a_paused_line_the_tripwire_and_a_second_sweep(sweep_env, state, monkeypatch):
    result = O.sweep(NOW, **stubs(sweep_env, block={"state": "paused", "last_line": "🎛️ ALLOCATOR · pause · w"}))
    assert all(r["action"] == "none" and "pause" in r["why"] for r in result["programs"]) and not sweep_env["ring"]
    with O._Lock(state / "sweep.lock"):
        assert O.sweep(NOW, **stubs(sweep_env))["state"] == "busy"
    monkeypatch.setattr(O, "halted", lambda: "sentinel tripwire halt X")
    assert O.sweep(NOW, **stubs(sweep_env))["state"] == "halted" and not sweep_env["ring"]


def test_sweep_tells_the_inbox_after_two_reminders(sweep_env, state, monkeypatch):
    due = NOW - HOUR
    for core in ("ROOTAA", "ROOTBB"):
        O.save_state(f"[ap:{core}]", {"reminders": {"due": due, "sent": [due + 1800, due + 1800 + O.REMIND_EVERY_S],
                                                    "inbox": None}})
    later = due + 1800 + 2 * O.REMIND_EVERY_S
    monkeypatch.setattr(O, "program_facts", lambda p, fresh=True, known=(): live(last_active=later - 60))
    result = O.sweep(later, **stubs(sweep_env))
    assert [r["action"] for r in result["programs"]] == ["inbox", "inbox"] and len(sweep_env["inbox"]) == 2
    assert "two doorbells to its Conductor" in sweep_env["inbox"][0]
    assert json.loads((state / "programs" / "ROOTAA.json").read_text())["reminders"]["inbox"] == later


def test_once_over_waits_six_hours_and_needs_two_active_programs(sweep_env, state, monkeypatch):
    run = state / "fleet" / "FO-20270115-060000"
    run.mkdir(parents=True)
    (run / "run.json").write_text(json.dumps({"run": run.name, "state": "running", "started_at": NOW - 5 * HOUR}))
    result = O.sweep(NOW, **stubs(sweep_env))
    assert result["fleet"]["action"] == "none" and "under six hours" in result["fleet"]["why"]
    monkeypatch.setattr(O, "running_programs", lambda: (["[ap:ROOTAA]"], None))
    assert "1 active program" in O.sweep(NOW + 60, **stubs(sweep_env))["fleet"]["why"]


ROWS = [{"program": "[ap:ROOTAA]", "name": "PROGRAM · The composer", "kind": "full",
         "timing": {"state": "due", "due_at": NOW - HOUR, "last": None}}]


@pytest.fixture
def fleet_env(state, agents, monkeypatch):
    import oc_seat_posture as P
    monkeypatch.setattr(O, "halted", lambda: None)
    monkeypatch.setattr(P, "AGENTS", agents)
    monkeypatch.setattr(P, "call_families", lambda: dict(FAMILIES))
    seen = {"sockets": [], "starts": []}

    def write(parent, name, content, tags):
        seen["sockets"].append((parent, name, content, tags))
        return "[ap:FLEETS]"

    def start(agent, socket, program):
        seen["starts"].append((agent, socket, program))
        return "ses_fleetfleetfleet01", "🚀 …", 0
    seen["kw"] = dict(rows=ROWS, ladders=LADDERS, home=lambda: "dock-uuid", write=write, start=start)
    return seen


def test_fleet_starts_its_seat_by_room_through_oc_seat_quick(fleet_env, state):
    result = O.fleet(NOW, bands={"chatgpt": "cold", "claude": "cold"}, **fleet_env["kw"])   # a tie: Sol
    assert result["state"] == "started" and result["session"] == "ses_fleetfleetfleet01"
    assert fleet_env["starts"] == [("quick-sol61-xhigh", "[ap:FLEETS]", None)]               # no program
    parent, name, content, tags = fleet_env["sockets"][0]
    assert parent == "dock-uuid" and name.startswith("🌐 WALL-CLOCK ONCE-OVER · FO-") and tags == ()
    assert content.startswith("session_role: WALLCLOCK_OPTIMIZER\n\n# The wall-clock once-over across programs")
    assert "[ap:ROOTAA] · The composer · full · pass due" in content and "This is the first once-over." in content
    record = json.loads((Path(result["folder"]) / "run.json").read_text())
    assert (record["state"], record["session"], record["socket"], record["agent"], record["family"]) == (
        "running", "ses_fleetfleetfleet01", "[ap:FLEETS]", "quick-sol61-xhigh", "chatgpt")
    assert (Path(result["folder"]) / "brief.md").read_text().startswith("Once-over FO-")
    assert O.seat_command("quick-sol61-xhigh", "[ap:FLEETS]", None)[2:] == [
        "quick", "--agent", "quick-sol61-xhigh", "--socket", "[ap:FLEETS]", "--row", "ANALYST.wallclock",
        "--no-wait", "--json"]


@pytest.mark.parametrize("bands, agent", [
    ({"chatgpt": "hot", "claude": "cold"}, "quick-opus55-xhigh"),       # room decides
    ({"chatgpt": "wall", "claude": "hot"}, "quick-opus55-xhigh"),       # ChatGPT at its wall
    ({"chatgpt": "on line", "claude": "wall"}, "quick-sol61-xhigh"),    # Claude at its wall
])
def test_fleet_seat_follows_the_room(fleet_env, bands, agent):
    assert O.fleet(NOW, bands=bands, **fleet_env["kw"])["state"] == "started"
    assert fleet_env["starts"][0][0] == agent


def test_fleet_waits_with_nothing_open_or_no_certain_home(fleet_env, state):
    result = O.fleet(NOW, bands={"chatgpt": "wall", "claude": "wall"}, **fleet_env["kw"])
    assert result["state"] == "waiting" and "nothing below frontier" in result["reason"]
    kw = {**fleet_env["kw"], "home": lambda: None}
    result = O.fleet(NOW, bands={"chatgpt": "cold"}, **kw)
    assert result["state"] == "waiting" and "Manager-Session Dock" in result["reason"]
    assert fleet_env["starts"] == [] and not any((state / "fleet").glob("FO-*"))


def test_fleet_skips_a_busy_previous_and_records_a_failed_start(fleet_env, state):
    assert O.fleet(NOW, bands={"chatgpt": "cold"}, **fleet_env["kw"])["state"] == "started"
    busy = O.fleet(NOW + HOUR, bands={"chatgpt": "cold"}, busy=lambda s: True, **fleet_env["kw"])
    assert busy["state"] == "skipped" and len(fleet_env["starts"]) == 1
    kw = {**fleet_env["kw"], "start": lambda a, s, p: (None, "❌ refused", 3)}
    failed = O.fleet(NOW + 7 * HOUR, bands={"chatgpt": "cold"}, busy=lambda s: False, **kw)
    assert failed["state"] == "failed" and failed["code"] == 3
    assert json.loads((Path(failed["folder"]) / "run.json").read_text())["state"] == "failed"


def test_fleet_dry_run_and_halt_start_nothing(fleet_env, state, monkeypatch):
    dry = O.fleet(NOW, dry_run=True, bands={"chatgpt": "hot", "claude": "cold"}, **fleet_env["kw"])
    assert dry["state"] == "dry run" and dry["seat"].startswith("quick-opus55-xhigh (preferred, claude cold")
    assert "Once-over FO-… (dry run)" in dry["brief"] and fleet_env["starts"] == [] and not (state / "fleet").exists()
    monkeypatch.setattr(O, "halted", lambda: "sentinel tripwire halt X")
    assert O.fleet(NOW, bands={"chatgpt": "cold"}, **fleet_env["kw"])["state"] == "halted"
    assert fleet_env["starts"] == []


def test_the_doctrine_opens_the_once_overs_prompt():
    doctrine = O.FLEET_DOCTRINE.read_text(encoding="utf-8")
    assert doctrine.startswith("# The wall-clock once-over across programs") and "report.md" in doctrine
    assert "casual guesses" in doctrine and "reward-to-risk" in doctrine
    assert "Dan's own quoted words are the one thing you send to the Desk" not in doctrine


def test_install_writes_both_units_then_enables_the_timer(capsys):
    service = O.unit_text("oc-optimizer.service", user="dan", home="/home/dan")
    canonical = O.stable_entry("scripts/oc.sh", origin=O.__file__)
    assert f'ExecStart=/bin/bash "{canonical}" optimizer sweep\n' in service and "User=dan" in service
    assert "Environment=HOME=/home/dan" in service and "@" not in service.replace("@beacon", "")
    assert "/var/lib/opencode-companion/runtime" not in service
    timer = O.unit_text("oc-optimizer.timer")
    assert "OnCalendar=*:07/30" in timer and "WantedBy=timers.target" in timer
    commands = O.install_commands()
    assert commands[0] == ["sudo", "-n", "tee", "/etc/systemd/system/oc-optimizer.service"]
    assert commands[-1] == ["sudo", "-n", "systemctl", "enable", "--now", "oc-optimizer.timer"]
    ran = []

    class Done:
        returncode, stdout, stderr = 0, "", ""
    assert O.install(run=lambda c, **kw: ran.append((c, kw.get("input"))) or Done()) == 0
    assert [c for c, _ in ran] == commands and ran[0][1].startswith("[Unit]") and ran[1][1] is None
    assert O.main(["install", "--dry-run"]) == 0 and "would run:" in capsys.readouterr().out


def test_no_fleet_rings_but_never_starts_the_once_over(sweep_env, state):
    result = O.sweep(NOW, no_fleet=True, **stubs(sweep_env))
    assert [r["action"] for r in result["programs"]] == ["ring", "ring"] and len(sweep_env["ring"]) == 2
    assert result["fleet"] == {"action": "none", "why": "switched off (--no-fleet)",
                               "active": ["[ap:ROOTAA]", "[ap:ROOTBB]"]} and sweep_env["fleet"] == []


# ------------------------- the wedge ([ap:W3QN0S]): a pass that never ran, the operator's release, the last hot list

NEVER_RAN = "agy-b8f1fea8-eec9-42a3-b07e-3785763d0e42"
REAL_PROGRAM_FACTS = O.program_facts
RELEASED_WHY = "owner gone, never reached SessionStart"


def host_record(**over):
    """A native pass as oc_agy.state returns it; by default pass 5 of [ap:KAGHVA] as the host read it on 2026-12-05:
    owner gone, durability verified, SessionStart 0, and none of the positive idle facts the adapter needs."""
    base = {"execution_id": NEVER_RAN, "phase": "unknown", "owner": "gone", "durability": "verified",
            "own_turn": "idle", "active_response": None, "pending_inputs": [], "pending_message_uuids": [],
            "tasks": {"coverage": "unknown", "items": []}, "wake_pending": None, "fully_idle": None,
            "created_at": None, "updated_at": None,
            "hook_coverage": {"state": "unknown", "counts": {"SessionStart": 0, "PreToolUse": 0, "PostToolUse": 0,
                                                             "PreInvocation": 0, "PostInvocation": 0, "Stop": 0}}}
    return {**base, **over}


@pytest.fixture
def host(monkeypatch):
    """The native host, answering oc_agy.state from holder["record"]: a record, None (no record) or an error raised."""
    import oc_agy
    holder = {"record": host_record()}

    def state(_host, _eid):
        if isinstance(holder["record"], Exception):
            raise holder["record"]
        return holder["record"]
    monkeypatch.setattr(oc_agy, "connect", lambda **_kw: object())
    monkeypatch.setattr(oc_agy, "state", state)
    return holder


def wedged(meta) -> dict:
    """[ap:KAGHVA]'s state file on 2026-12-05: pass 5 (native) started after pass 4's done, which recorded the hot
    list, and never finished."""
    meta["meta"] = FakeMeta(view(records={"quick": {"state": "running"}, "card": None}), {})
    st = {"last_start": {"at": NOW - 4 * HOUR, "session": NEVER_RAN, "socket": "[ap:W3KW1F]"},
          "history": [{"at": NOW - 4 * HOUR, "session": NEVER_RAN}, {"at": NOW - 7 * HOUR, "session": "ses_pass4"}],
          "last_done": {"at": NOW - 6 * HOUR, "hot_list": "[ap:I9MNXC]", "next": NOW - 5 * HOUR, "none": False,
                        "session": "ses_pass4"}}
    O.save_state("[ap:ROOTAA]", st)
    return O.load_state("[ap:ROOTAA]")


def timing_now(st: dict) -> dict:
    return O.pass_timing(st, O.program_facts("[ap:ROOTAA]", known=O.pass_sessions(st)), NOW)


def test_a_native_pass_that_never_reached_session_start_is_released(meta, host, state, capsys):
    """Rule 1: the host reads the owner gone on a verified record and SessionStart 0, so the pass never reached its
    first turn. It no longer holds the slot, in pass_timing and in _fleet_busy alike; the cadence computes its due time
    and status says why. Before the fix its socket stayed occupied: running forever, and start refused (exit 2)."""
    st = wedged(meta)
    row = O.native_pass(NEVER_RAN)
    assert row["occupied"] is False, row
    assert (row.get("released"), row.get("owner")) == (RELEASED_WHY, "gone")
    timing = timing_now(st)
    assert timing["state"] == "due" and timing["running"] is None and timing["due_at"] == NOW - 2 * HOUR
    assert timing["why"] == "the last pass ended without done: 2 h after it"
    assert timing["last"]["session"] == NEVER_RAN and "hot_list" not in timing["last"]
    assert timing["released"] == [{"session": NEVER_RAN, "by": "host", "why": RELEASED_WHY}]
    assert O._fleet_busy(NEVER_RAN) is False
    assert O.main(["status", "ROOTAA"]) == 0
    out = capsys.readouterr().out
    assert "RUNNING" not in out and "DUE since 2027-01-15T06:00Z" in out
    assert f"   released: {NEVER_RAN} · {RELEASED_WHY}" in out


def test_start_no_longer_refuses_beside_a_pass_that_never_ran(start_env, meta, host, state, monkeypatch, capsys):
    wedged(meta)
    monkeypatch.setattr(O, "program_facts", REAL_PROGRAM_FACTS)
    assert O.main(["start", "ROOTAA"]) == 0
    assert "already runs" not in capsys.readouterr().out and start_env["socket"] == "[ap:SOCKET]"


@pytest.mark.parametrize("answer", [
    host_record(owner="owned"),
    host_record(owner="unknown"),
    "host error",
    None,
    host_record(own_turn="running", hook_coverage={"state": "observed", "counts": {"SessionStart": 1, "Stop": 0}}),
    host_record(hook_coverage={"state": "unknown", "counts": {"Stop": 0}}),
    host_record(hook_coverage={"state": "unknown", "counts": {"SessionStart": "0"}}),
    host_record(hook_coverage={"state": "unknown", "counts": {"SessionStart": False}}),
    host_record(hook_coverage=None),
    host_record(durability="unknown"),
], ids=["owned", "owner unknown", "host error", "no record", "gone after SessionStart, not idle",
        "no SessionStart count", "a string count", "a bool count", "no hook coverage", "unverified record"])
def test_a_pass_that_is_live_or_might_be_still_holds_the_slot(answer, meta, host, state):
    """What must never happen: an owner owned or unknown, a host that cannot be read, no record, a gone pass that did
    reach SessionStart, or a count that is not a plain integer is never released automatically. Green before the fix
    and after: today's occupancy stands."""
    import oc_backend
    host["record"] = oc_backend.SeatError("❌ the host is down") if answer == "host error" else answer
    timing = timing_now(wedged(meta))
    assert timing["state"] == "running" and timing["running"] == NEVER_RAN and not timing.get("released")
    assert O._fleet_busy(NEVER_RAN) is True


def test_an_operator_release_frees_a_named_pass_and_status_names_it(meta, host, state, capsys):
    """Rule 2: the operator's recorded word releases a named pass, even one the host reads owned, which it says
    plainly. It is written into the program's state file as skip and done are, and status names it with its time
    and reason. Before the fix there was no release verb."""
    host["record"] = host_record(owner="owned", own_turn="running")
    wedged(meta)
    why = state / "why.txt"
    why.write_text("pass 5 died in the guarded host restart; its owner released it at [ap:0817AC]\n")
    assert O.main(["release", "ROOTAA", "--session", NEVER_RAN, "--why-file", str(why)]) == 0
    out = capsys.readouterr().out
    assert f"⚠️ the host reads {NEVER_RAN} owned now" in out and f"pass {NEVER_RAN} released" in out
    st = O.load_state("[ap:ROOTAA]")
    saved = st["releases"][NEVER_RAN]
    assert saved["at"] == NOW and saved["why"].startswith("pass 5 died") and "owner owned" in saved["read"]
    assert st["last_done"]["hot_list"] == "[ap:I9MNXC]" and st["last_start"]["session"] == NEVER_RAN   # untouched
    timing = timing_now(st)
    assert timing["state"] == "due" and timing["running"] is None
    assert [(r["session"], r["by"], r["at"]) for r in timing["released"]] == [(NEVER_RAN, "operator", NOW)]
    assert O._fleet_busy(NEVER_RAN) is True          # the host's own reading is unchanged: only this program's slot
    assert O.main(["status", "ROOTAA"]) == 0
    out = capsys.readouterr().out
    assert "RUNNING" not in out
    assert (f"   released: {NEVER_RAN} · by the operator at 2027-01-15T08:00Z: pass 5 died in the guarded host "
            "restart") in out and "the host read owner owned" in out


def test_release_refuses_without_a_reason_or_for_a_pass_this_program_never_started(meta, host, state, capsys):
    wedged(meta)
    before = (state / "programs" / "ROOTAA.json").read_text()
    why = state / "why.txt"
    why.write_text("because\n")
    assert O.main(["release", "ROOTAA", "--session", NEVER_RAN]) == 2
    assert O.main(["release", "ROOTAA", "--session", "ses_notapassofthisone", "--why-file", str(why)]) == 2
    assert (state / "programs" / "ROOTAA.json").read_text() == before


def test_a_newer_unfinished_start_keeps_the_last_finished_hot_list_visible(state, monkeypatch, capsys):
    """(b): pass 4's done recorded [ap:I9MNXC]; pass 5 started after it and ended without done. Status, its JSON and
    the once-over's brief still show that hot list, labelled as the finished pass's, while `last` keeps pass 5's
    session fields and the due time its cadence. Before the fix: "no hot list on record"."""
    st = {"last_start": {"at": NOW - 4 * HOUR, "session": "ses_pass5"},
          "last_done": {"at": NOW - 6 * HOUR, "hot_list": "[ap:I9MNXC]", "next": NOW - 5 * HOUR, "none": False,
                        "session": "ses_pass4"}}
    O.save_state("[ap:ROOTAA]", st)
    ended = {"sid": "ses_pass5", "started": NOW - 4 * HOUR, "state": "idle", "at": NOW - 3 * HOUR}
    monkeypatch.setattr(O, "program_facts", lambda p, fresh=True, known=(): facts([ended]))
    labelled = "hot list [ap:I9MNXC] from the pass done at 2027-01-15T02:00Z"
    assert O.main(["status", "ROOTAA"]) == 0
    assert labelled in capsys.readouterr().out
    timing = O.pass_timing(st, facts([ended]), NOW)
    assert timing.get("hot_list") == {"handle": "[ap:I9MNXC]", "done_at": NOW - 6 * HOUR, "session": "ses_pass4"}
    assert timing["last"] == {"session": "ses_pass5", "started": NOW - 4 * HOUR, "socket": None, "agent": None,
                              "source": "state", "ended": NOW - 3 * HOUR}
    assert (timing["state"], timing["due_at"]) == ("due", NOW - HOUR)
    assert O.main(["status", "ROOTAA", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["programs"][0]["timing"]["hot_list"]["handle"] == "[ap:I9MNXC]"
    brief = O.fleet_brief("FO-x", state / "fleet" / "FO-x", NOW, [O.program_status("[ap:ROOTAA]", NOW)], None)
    assert labelled in brief and "no hot list on record" not in brief
    # once the newer pass records its own done, its hot list is the last pass's, shown plainly as before
    assert O.main(["done", "ROOTAA", "--hot-list", "HOTNEW", "--next", "3h"]) == 0
    capsys.readouterr()
    assert O.main(["status", "ROOTAA"]) == 0
    out = capsys.readouterr().out
    assert "hot list [ap:HOTNEW]" in out and "from the pass done at" not in out


# ------------------------------------------------------------------------------ Tower mode (--mode tower)

def test_tower_start_skips_digest_preserves_clock_state_and_writes_tower_prompt(start_env, state, capsys):
    existing = {
        "last_start": {"at": NOW - 2 * HOUR, "session": "cc-clock1", "socket": "[ap:CLK001]", "agent": "quick-sol61-xhigh"},
        "history": [{"at": NOW - 2 * HOUR, "session": "cc-clock1", "socket": "[ap:CLK001]"}],
        "last_done": {"at": NOW - HOUR, "hot_list": "[ap:HOTHOT]", "next": NOW + 3 * HOUR, "none": False,
                      "why": None, "session": "cc-clock1"},
        "skip": {"at": NOW - 30 * 60, "until": NOW + 2 * HOUR, "until_done": False, "why": "short pause"},
        "reminders": {"due": NOW - 2 * HOUR, "sent": [NOW - 90 * 60], "inbox": None},
    }
    O.save_state("[ap:ROOTAA]", dict(existing))
    note = state / "tower-note.txt"
    note.write_text("Takeoff grill for Unit 2 spec [ap:SPEC02]; author session cc-author1\n")
    assert O.main(["start", "ROOTAA", "--mode", "tower", "--note-file", str(note)]) == 0
    out = capsys.readouterr().out
    assert "digest_since" not in start_env
    assert start_env["agent"] == "quick-opus55-xhigh" and start_env["parent"] == "[ap:ROOTAA]"
    assert start_env["name"] == "⚡ QUICK · THE TOWER · WALL-CLOCK OPTIMIZER · 08:00 UTC · quick-opus55-xhigh"
    assert O.is_pass_session({"row": O.ROW, "title": start_env["name"]})
    assert not O.is_pass_session({"title": start_env["name"]})
    prompt = start_env["content"]
    assert prompt.startswith("session_role: WALLCLOCK_OPTIMIZER\n")
    for line in (
        "Tower mode",
        "one combined flight by default",
        "optional takeoff and landing",
        "never your choice to split",
        "committed ground truth first",
        "pressing the deletion test on the Architecture delta",
        "[ap:3XGMY1]",
        "cleared",
        "not cleared",
        "Program: [ap:ROOTAA] · quick · The composer",
        "Plan: the job [ap:JOBJOB]",
        "[ap:K8FSEV]",
        "From the Conductor: Takeoff grill for Unit 2 spec [ap:SPEC02]; author session cc-author1",
        "never call `oc.sh optimizer done`",
    ):
        assert line in prompt, line
    assert "Digest:" not in prompt and "Hot list:" not in prompt
    assert 'End with: oc.sh optimizer done' not in prompt
    st = O.load_state("[ap:ROOTAA]")
    assert st["last_start"] == existing["last_start"]
    assert st["history"] == existing["history"]
    assert st["last_done"] == existing["last_done"]
    assert st["skip"] == existing["skip"]
    assert st["reminders"] == existing["reminders"]
    assert len(st["tower_history"]) == 1
    assert st["tower_history"][0]["session"] == "cc-12345678-1234-1234-1234-123456789abc"
    assert st["tower_history"][0]["socket"] == "[ap:SOCKET]"
    assert "oc_seat.sh wait cc-12345678-1234-1234-1234-123456789abc --max 3000" in out
    assert "Tower started:" in out
    assert "Its Result carries its clearance ruling (cleared or not cleared);" in out
    assert "takeoff/landing clearance ruling" not in out


def test_tower_start_dry_run_agent_override_wall_and_running_clock_pass(start_env, state, monkeypatch, capsys):
    import oc_seat_posture as P
    # Dry run writes nothing and does not build a digest
    assert O.main(["start", "ROOTAA", "--mode", "tower", "--agent", "sol61-xhigh", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "quick-sol61-xhigh" in out and "THE TOWER" in out and "dry run: nothing written" in out
    assert "--row ANALYST.wallclock --no-wait" in out
    assert "digest_since" not in start_env and "content" not in start_env and not (state / "programs").exists()
    # A running clock pass never blocks starting Tower mode
    monkeypatch.setattr(O, "program_facts",
                        lambda p, fresh=True, known=(): facts([{"sid": "cc-clockrun", "started": NOW, "state": "busy"}]))
    assert O.main(["start", "ROOTAA", "--mode", "tower"]) == 0
    assert "already runs" not in capsys.readouterr().out and start_env["socket"] == "[ap:SOCKET]"
    # Closed / walled ladder still returns exit 3 in Tower mode
    start_env.clear()
    monkeypatch.setattr(P, "read_bands", lambda: ({"chatgpt": "wall", "claude": "wall"}, "22:00 UTC", None))
    assert O.main(["start", "ROOTAA", "--mode", "tower"]) == 3 and "content" not in start_env


def test_tower_pass_never_corrupts_clock_pass_timing_or_hot_list(start_env, state, monkeypatch, capsys):
    clock_state = {
        "last_start": {"at": NOW - 2 * HOUR, "session": "cc-clock1", "socket": "[ap:CLK001]", "agent": "quick-sol61-xhigh"},
        "history": [{"at": NOW - 2 * HOUR, "session": "cc-clock1", "socket": "[ap:CLK001]"}],
        "last_done": {"at": NOW - HOUR, "hot_list": "[ap:HOTHOT]", "next": NOW + 3 * HOUR, "none": False,
                      "why": None, "session": "cc-clock1"},
    }
    O.save_state("[ap:ROOTAA]", dict(clock_state))
    tower_sid = "cc-99999999-1234-1234-1234-123456789abc"
    monkeypatch.setattr(O, "start_seat", lambda a, s, p: (tower_sid, "🚀 …", 0))
    assert O.main(["start", "ROOTAA", "--mode", "tower"]) == 0
    st = O.load_state("[ap:ROOTAA]")
    assert tower_sid not in O.pass_sessions(st)
    # While Tower runs on ANALYST.wallclock, clock pass_timing stays "later" and hot list stays intact
    clock_row = {"sid": "cc-clock1", "started": NOW - 2 * HOUR, "state": "idle", "at": NOW - HOUR}
    tower_running = {"sid": tower_sid, "started": NOW, "state": "busy", "at": NOW}
    t_busy = O.pass_timing(st, facts([tower_running, clock_row]), NOW)
    assert t_busy["state"] == "later" and t_busy["running"] is None and t_busy["due_at"] == NOW + 3 * HOUR
    assert t_busy["hot_list"]["handle"] == "[ap:HOTHOT]" and t_busy["last"]["session"] == "cc-clock1"
    # After Tower finishes without calling optimizer done, clock cadence is still untouched
    tower_done = {"sid": tower_sid, "started": NOW, "state": "idle", "at": NOW + 600}
    t_idle = O.pass_timing(st, facts([tower_done, clock_row]), NOW + 900)
    assert t_idle["state"] == "later" and t_idle["due_at"] == NOW + 3 * HOUR
    assert t_idle["last"]["session"] == "cc-clock1" and t_idle["hot_list"]["handle"] == "[ap:HOTHOT]"
    assert "ended without done" not in t_idle["why"]
    # And starting a clock pass is not refused while the Tower pass is busy
    monkeypatch.setattr(O, "program_facts", lambda p, fresh=True, known=(): facts([tower_running, clock_row]))
    monkeypatch.setattr(O, "start_seat", lambda a, s, p: ("cc-22222222-1234-1234-1234-123456789abc", "🚀 …", 0))
    assert O.main(["start", "ROOTAA"]) == 0


def test_clock_mode_explicit_and_updated_prompt_wording(start_env, state):
    assert O.main(["start", "ROOTAA", "--mode", "clock"]) == 0
    prompt = start_env["content"]
    assert "accept no rule as fixed" not in prompt
    assert "specific doubts" in prompt and "L1/L2" in prompt
    assert "program-shape cuts viciously" in prompt and "reward-to-risk" in prompt
    assert "oc.sh steer --manager --asks --file F" in prompt and "encouraged, never required" in prompt


def test_digest_reports_neon_background_test_runs():
    import oc_telemetry as T
    t0 = 1_796_500_000_000
    hooks = [
        (t0, 0, {"callback_id": "c0", "generation": 1, "event": "PreInvocation", "payload": {"invocationNum": 0}}),
        (t0 + 5_000, 1, {"callback_id": "c1", "generation": 1, "event": "PreToolUse", "payload": {
            "toolCall": {"id": "call_t1", "name": "run_command",
                         "args": {"CommandLine": "bash scripts/run_tests.sh scripts/test_run_tests.py", "WaitMsBeforeAsync": 500}}}}),
        (t0 + 10_000, 2, {"callback_id": "c2", "generation": 1, "event": "PostInvocation", "payload": {"invocationNum": 0}}),
        (t0 + 15_000, 3, {"callback_id": "c3", "generation": 1, "event": "PreInvocation", "payload": {"invocationNum": 1}}),
        (t0 + 125_000, 4, {"callback_id": "c4", "generation": 1, "event": "PostToolUse", "payload": {
            "toolCall": {"id": "call_t1", "name": "run_command"},
            "result": "Duration: 2m0s\nCommand exited with code 0.\n", "error": ""}}),
        (t0 + 130_000, 5, {"callback_id": "c5", "generation": 1, "event": "PostInvocation", "payload": {"invocationNum": 1}}),
    ]
    steps = T.agy_hook_steps(hooks)
    measured, summary = T.phase_measure(steps)
    sid = "agy-11111111-2222-4333-8444-555555555555"
    sess = {"sid": sid, "title": "Neon leg", "role": "IMPLEMENTER", "row": "IMPL.primary", "backend": "antigravity",
            "socket": "[ap:SOCKBG]", "socket_title": "[ap:SOCKBG] ⚖️ DISPATCHED #prog-result",
            **summary, "step_details": [{k: v for k, v in r.items() if not k.startswith("_")} for r in measured],
            "step_calls": [st.get("calls") or [] for st in steps if st["k"] == "assistant"]}
    res = {"sessions": [sess], "total": T.phase_sum([sess]), "problems": [], "unsupported": []}
    d = O.build_digest(res, "[ap:ROOTAA]", None, None, {sid: None}, "")
    assert d["tests"]["background"] == {"matched": 1, "unmatched": 0, "elapsed_min": 2.0}
    assert d["sessions"][0]["background_tests"] == {"matched": 1, "unmatched": 0, "elapsed_min": 2.0}
    assert '"matched": 1' in O.render(d)
