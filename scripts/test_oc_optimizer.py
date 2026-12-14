"""oc.sh optimizer digest: the critical path, transitions, repetition and the rendered page, over synthetic sessions."""
import oc_optimizer as O

MIN = 60_000


def step(start_min, end_min):
    return {"start": start_min * MIN, "end": end_min * MIN, "wall_ms": (end_min - start_min) * MIN}


LEG_SOCKET = "[name: not editable] [ap:SOCKAA] ⚖️ DISPATCHED · RESULT · Build the core · Leg 4 · contract #prog-result"


def session(sid, role, spans, calls=None, side=None, row=None, socket_title=None, backend=None, socket=None,
            purpose=None):
    """One digest session; `purpose` is the typed ``assignment_purpose`` a W6 store carries (absent: H04's row decides)."""
    return {"sid": sid, "role": role, "title": f"{sid} title", "wall_ms": 0, "active_ms": 0, "steps": len(spans),
            "step_details": [step(a, b) for a, b in spans], "step_calls": calls or [[] for _ in spans],
            "test_side": side or {}, "row": row, "socket": socket, "socket_title": socket_title, "backend": backend,
            **({"assignment_purpose": purpose} if purpose else {})}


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
    # A support programme's work stays non-primary whatever a stale #prog-result title says (W6: the typed
    # assignment_purpose decides, never the socket's title words).
    stale_ep = "[name: not editable] [ap:EP3SES] 🔎 SUPPORT · Conversation view sanity pass #prog-result"
    ep = session("agy-ep", "UNKNOWN", [(0, 70)], row="RESEARCH.measure", purpose="support",
                 socket="[ap:EP3SES]", socket_title=stale_ep, backend="antigravity")
    assert O.primary_socket(ep, live) is False
    assert O.primary_reason(ep, None, live) == (False, "assignment_purpose support")
    # Stale telemetry #prog-result overridden when current live socket is retagged #prog-recon (even without SUPPORT).
    stale_recon = "[name: not editable] [ap:RECON1] 🔎 Proof preparation · Historical cut #prog-result"
    recon = session("agy-recon", "UNKNOWN", [(0, 15)], row="RESEARCH.design",
                    socket="[ap:RECON1]", socket_title=stale_recon)
    assert O.primary_socket(recon, live) is False
    assert O.primary_reason(recon, None, live) == (False, "row RESEARCH.design, not on a leg or unit RESULT socket")
    # W6 retires the ^SUPPORT title regex: a typed support purpose is what keeps a session out, even an IMPL row's.
    sup_res = session("s-sup1", "UNKNOWN", [(0, 10)], row="RESEARCH.measure", purpose="support",
                      socket="[ap:SUP001]", socket_title=None)
    sup_q = session("s-sup2", "UNKNOWN", [(0, 10)], row=None, purpose="support", socket="[ap:SUP002]",
                    socket_title=None)
    sup_impl = session("s-sup3", "IMPLEMENTER", [(0, 10)], row="IMPL.repair", purpose="support",
                       socket="[ap:SUP001]", socket_title=None)
    assert O.primary_socket(sup_res, live) is True and O.is_primary(sup_res, None, live) is False
    assert O.primary_socket(sup_q, live) is True and O.is_primary(sup_q, None, live) is False
    assert O.primary_reason(sup_impl, None, live) == (False, "assignment_purpose support")
    building = session("s-build1", "IMPLEMENTER", [(0, 10)], row="IMPL.repair", purpose="implementation",
                       socket="[ap:SUP001]", socket_title=None)
    assert O.primary_reason(building, None, live) == (True, "assignment_purpose implementation")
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
    # Even without live cache, a typed support purpose keeps the session out; the stale title still marks the socket.
    stale_support = "[name: not editable] [ap:EP3SES] 🔎 SUPPORT · Conversation view sanity pass #prog-result"
    sup_fb = session("agy-ep", "UNKNOWN", [(0, 30)], row="RESEARCH.measure", purpose="support",
                     socket="[ap:EP3SES]", socket_title=stale_support)
    assert O.primary_socket(sup_fb) is True          # the socket marker alone decides nothing any more
    assert O.primary_reason(sup_fb, None) == (False, "assignment_purpose support")
    assert O.is_primary(sup_fb, None) is False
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
        session("agy-ep", "UNKNOWN", [(20, 90)], row="RESEARCH.measure", purpose="support", socket="[ap:EP3SES]",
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
    assert by_sid["agy-ep"]["primary"] is False and "assignment_purpose support" in by_sid["agy-ep"]["primary_by"]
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

# ------------------------------------------------------------------------------ state, facts & pass timing

import json
import threading
from pathlib import Path

import pytest

HOUR = 3600
NOW = 1_800_000_000.0
FAMILIES = {"openai": "chatgpt", "anthropic": "claude"}
_MISSING = object()


def pass_row(sid, started, *, ended=None, state="ended", phase="done", socket=None):
    return {"session": sid, "mode": "clock", "started_at": started, "ended_at": ended, "phase": phase,
            "state": state, "socket": socket}


def clock_of(*rows):
    """Room's clock_passes projection with these pass rows (the producer already excluded Towers)."""
    ordered = sorted(rows, key=lambda r: (r["started_at"] if r["started_at"] is not None else float("-inf"),
                                          r["session"]))
    return {"passes": ordered, "latest": ordered[-1] if ordered else None,
            "running": next((p for p in reversed(ordered)
                             if p.get("phase") in ("starting", "running", "recovering")
                             and p.get("state") in ("starting", "open")), None),
            "excluded_towers": [], "coverage": "complete"}


def unit(sid, input_id, at):
    return {"id": f"{sid}:{input_id}", "session": sid, "input": input_id, "kind": "launch", "at": float(at),
            "socket": None}


def facts(*, units=(), coverage="complete", status="running", declared=None, clock=None, work=None,
          allocator=_MISSING, error=None, conductor=_MISSING, last_active=None, active=False,
          name="PROGRAM · x"):
    units = list(units)
    work = work if work is not None else {
        "qualifying_units": units,
        "latest_at": max((u["at"] for u in units), default=None),
        "active_qualifying": active, "coverage": coverage}
    clock = clock if clock is not None else clock_of()
    if conductor is _MISSING:
        conductor = {"session": "cc-cond", "status": "live", "phase": "idle"}
    if allocator is _MISSING:
        allocator = {"state": "active", "lines_cap": None}
    return {"handle": "[ap:ROOTAA]", "kind": "quick", "name": name, "status": status,
            "declared": declared, "paused": status == "paused", "conductor": conductor,
            "last_active": work.get("latest_at") if last_active is None else last_active,
            "active_qualifying": active, "work_facts": work, "clock_passes": clock, "allocator": allocator,
            "allocator_error": None, "coverage": {"store": "ok"}, "passes": O._pass_rows(clock), "error": error}


def start_at(at, sid="ses_p", assessed=None, cov="complete", **over):
    return {"at": at, "session": sid, "socket": "[ap:SOCKET]", "agent": "quick-sol61-xhigh", "digest": None,
            "mode": "clock", "assessed_work_ids": list(assessed) if assessed is not None else None,
            "assessed_coverage": cov, **over}


def done_at(at, sid="ses_p", assessed=None, cov="complete", **over):
    return {"at": at, "session": sid, "next": None, "none": False, "why": None, "hot_list": "[ap:HOTHOT]",
            "assessed_work_ids": list(assessed) if assessed is not None else None, "assessed_coverage": cov, **over}


@pytest.fixture
def agents(tmp_path):
    folder = tmp_path / "agents"
    folder.mkdir()
    for name, model in (("quick-sol61-xhigh", "openai/gpt-6.1-sol#xhigh"),
                        ("quick-opus55-xhigh", "anthropic/claude-opus-5-5#xhigh"),
                        ("quick-sol61-max", "openai/gpt-6.1-sol#max"),
                        ("quick-opus55-max", "anthropic/claude-opus-5-5#max")):
        (folder / f"{name}.md").write_text(f"---\nmodel: {model}\n---\n", encoding="utf-8")
    return folder


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(O, "PROGRAMS", tmp_path / "programs")
    monkeypatch.setattr(O, "FLEET_DIR", tmp_path / "fleet")
    monkeypatch.setattr(O, "_now", lambda: NOW)
    return tmp_path


LADDERS = {"wallclock_optimizers": {"preferred": ["sol61-xhigh", "opus55-xhigh"],
                                    "acceptable": ["sol61-max", "opus55-max"], "last_resort": []}}


def test_state_2_schema_normalizes_legacy_shapes_and_bounds_lists(state):
    old = {"schema": "wallclock-state/1", "updated": "yesterday",
           "last_start": {"at": NOW - 5 * HOUR, "session": "ses_a", "socket": "[ap:SOCKET]"},
           "last_done": {"at": NOW - 4 * HOUR, "session": "ses_a", "next": "none", "hot_list": "[ap:HOTHOT]"},
           "history": [{"at": NOW - 5 * HOUR + i, "session": f"ses_{i}"} for i in range(25)],
           "tower_history": [{"at": NOW - 50 * HOUR, "session": f"ses_t{i}", "socket": "[ap:T]"} for i in range(25)],
           "skip": {"at": NOW - HOUR, "until": NOW + HOUR, "until_done": False, "why": "short"},
           "releases": {"ses_a": {"at": NOW - HOUR, "why": "died", "read": "Room read it ended"}},
           "reminders": {"due": NOW - HOUR, "sent": [], "inbox": None}}
    path = O.state_file("[ap:ROOTAA]")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(old), encoding="utf-8")
    assert O.load_state("[ap:ROOTAA]")["schema"] == "wallclock-state/1"     # read in place, never rewritten on read
    O.save_state("[ap:ROOTAA]", O.load_state("[ap:ROOTAA]"))
    st = O.load_state("[ap:ROOTAA]")
    assert st["schema"] == O.STATE_SCHEMA and isinstance(st["updated"], float)
    assert len(st["history"]) == O.HISTORY_CAP and len(st["tower_history"]) == O.HISTORY_CAP
    assert st["tower_history"][0] == "ses_t0"                                # legacy dicts become session IDs
    assert st["last_done"]["next"] is None and st["last_done"]["none"] is True
    assert st["last_start"]["assessed_work_ids"] is None and st["last_start"]["assessed_coverage"] == "unknown"
    assert st["releases"]["ses_a"]["why"] == "died" and st["skip"]["why"] == "short"


def test_legacy_typed_none_reads_and_corrupt_strings_never_reach_math(state):
    path = O.state_file("[ap:ROOTAA]")
    path.parent.mkdir(parents=True, exist_ok=True)
    legacy = {"schema": "wallclock-state/1",
              "last_start": {"at": NOW - 6 * HOUR, "session": "ses_p"},
              "last_done": {"at": NOW - 5 * HOUR, "session": "ses_p", "next": "none", "hot_list": "[ap:HOTHOT]"}}
    path.write_text(json.dumps(legacy), encoding="utf-8")
    u1 = unit("ses_w", "m1", NOW - 7 * HOUR)
    timing = O.pass_timing(O.load_state("[ap:ROOTAA]"), facts(units=[u1]), NOW)
    assert timing["state"] == "none" and timing["due_at"] is None and timing["last"]["session"] == "ses_p"
    # a corrupt non-numeric next is dropped, not compared; the legacy at > done.at path still re-arms
    legacy["last_done"]["next"] = "3h"
    path.write_text(json.dumps(legacy), encoding="utf-8")
    u2 = unit("ses_w", "m2", NOW - 2 * HOUR)
    timing = O.pass_timing(O.load_state("[ap:ROOTAA]"), facts(units=[u1, u2]), NOW)
    assert timing["state"] == "due" and timing["due_at"] == NOW - 3 * HOUR and timing["last"]["session"] == "ses_p"
    # the next write upgrades to /2 and stores no string in next
    O.cmd_skip("[ap:ROOTAA]", "4h", "short program", False)
    st = O.load_state("[ap:ROOTAA]")
    assert st["schema"] == O.STATE_SCHEMA and st["last_done"]["next"] is None and st["last_done"]["none"] is False


def test_same_session_follow_up_rearms_a_none():
    u1 = unit("ses_a", "m1", NOW - 6 * HOUR)
    st = {"last_start": start_at(NOW - 5 * HOUR, "ses_a", [u1["id"]]),
          "last_done": done_at(NOW - 4 * HOUR, "ses_a", [u1["id"]], none=True, why="quiet")}
    assert O.pass_timing(st, facts(units=[u1]), NOW)["state"] == "none"
    u2 = unit("ses_a", "m2", NOW - HOUR)                       # the same session's follow-up input
    timing = O.pass_timing(st, facts(units=[u1, u2]), NOW)
    assert (timing["state"], timing["due_at"]) == ("later", NOW + HOUR)
    assert "did not assess" in timing["why"]


def test_lost_events_recover_the_due_from_work_facts():
    p = pass_row("ses_p", NOW - 6 * HOUR, ended=NOW - 5 * HOUR)
    u = unit("ses_w", "m1", NOW - 4 * HOUR)
    timing = O.pass_timing({}, facts(units=[u], clock=clock_of(p)), NOW)   # no state file at all
    assert timing["last"] == {"session": "ses_p", "started": NOW - 6 * HOUR, "socket": None, "source": "clock pass",
                              "ended": NOW - 5 * HOUR}
    assert (timing["state"], timing["due_at"]) == ("due", NOW - 3 * HOUR)
    assert "did not assess" not in timing["why"]              # no done: the ended-without-done cadence
    assert timing["why"] == "the last pass ended without done: 2 h after it"


def test_a_late_done_next_none_keeps_work_that_arrived_after_the_start(state, monkeypatch):
    u0, u1 = unit("ses_p", "m0", NOW - 4 * HOUR), unit("ses_p", "m1", NOW - 2 * HOUR)
    O.save_state("[ap:ROOTAA]", {"last_start": start_at(NOW - 3 * HOUR, "ses_p", [u0["id"]]),
                                 "history": [start_at(NOW - 3 * HOUR, "ses_p", [u0["id"]])]})
    # the pass calls done with --next none: the uncovered unit still re-arms (assessed_work_ids, not "none")
    monkeypatch.setattr(O, "_caller", lambda: "ses_p")
    assert O.cmd_done("[ap:ROOTAA]", "[ap:HOTHOT]", "none", "looks quiet") == 0
    timing = O.pass_timing(O.load_state("[ap:ROOTAA]"), facts(units=[u0, u1]), NOW - 60)
    assert timing["due_at"] == u1["at"] + 2 * HOUR and timing["state"] == "later"


def test_the_rearm_anchor_stays_on_the_earliest_uncovered_work():
    base = NOW - 6 * HOUR
    a, b = unit("ses_a", "m1", base), unit("ses_b", "m1", base + HOUR)
    st = {"last_start": start_at(base - HOUR, "ses_p", []),
          "last_done": done_at(base - 600, "ses_p", [], none=True)}
    timing = O.pass_timing(st, facts(units=[a, b]), NOW)
    assert timing["due_at"] == a["at"] + 2 * HOUR
    c = unit("ses_c", "m1", base + 3 * HOUR)                   # later worker starts never shift the anchor
    assert O.pass_timing(st, facts(units=[a, b, c]), c["at"] + 60)["due_at"] == a["at"] + 2 * HOUR


def test_a_short_episode_between_sweeps_is_not_lost():
    st = {"last_start": start_at(NOW - 3 * HOUR, "ses_p", []),
          "last_done": done_at(NOW - 2 * HOUR, "ses_p", [], none=True)}
    episode = unit("ses_w", "m1", NOW - 20 * 60)               # five minutes of work, twenty minutes ago
    timing = O.pass_timing(st, facts(units=[episode]), NOW)
    assert (timing["state"], timing["due_at"]) == ("later", NOW + 100 * 60)


def test_towers_never_anchor_the_clock_and_excluded_work_never_rearms():
    u1 = unit("ses_w", "m1", NOW - 4 * HOUR)
    st = {"last_start": start_at(NOW - 3 * HOUR, "ses_p", [u1["id"]]),
          "last_done": done_at(NOW - 2 * HOUR, "ses_p", [u1["id"]], none=True)}
    clock = clock_of(pass_row("ses_p", NOW - 3 * HOUR, ended=NOW - 2 * HOUR))
    clock["excluded_towers"] = ["ses_tower_old", "ses_tower_new"]
    assert O.pass_timing(st, facts(units=[u1], clock=clock), NOW)["state"] == "none"
    # a Tower still in the passes list would be a producer bug; the optimizer never reclassifies it locally
    assert O.pass_timing(st, facts(units=[u1], clock=clock), NOW)["last"]["session"] == "ses_p"


def test_incomplete_coverage_missing_done_end_and_exact_precedence():
    done = done_at(NOW - HOUR, "ses_p", ["x"], none=True)
    st = {"last_start": start_at(NOW - 2 * HOUR, "ses_p", ["x"]), "last_done": done}
    assert O.pass_timing(st, facts(units=[], coverage="partial"), NOW)["state"] == "unknown"
    assert "re-arm cannot be computed" in O.pass_timing(st, facts(units=[], coverage="partial"), NOW)["why"]
    no_end = {"last_done": {"session": "ses_p", "hot_list": "[ap:HOT]"}}
    assert O.pass_timing(no_end, facts(units=[]), NOW)["state"] == "unknown"
    # paused beats a running pass, running beats finished, and the finished own record beats skip
    running = clock_of(pass_row("ses_run", NOW - 600, state="open", phase="running"))
    paused = facts(units=[], status="paused", clock=running)
    assert O.pass_timing(st, paused, NOW)["state"] == "paused"
    assert O.pass_timing(st, facts(units=[], clock=running), NOW)["state"] == "running"
    sealed = facts(units=[], declared="sealed", status="running")
    assert O.pass_timing(st, sealed, NOW)["state"] == "finished"
    skipped = {**st, "skip": {"at": NOW - 60, "until": NOW + HOUR, "until_done": False, "why": "short"}}
    assert O.pass_timing(skipped, facts(units=[]), NOW)["state"] == "skipped"
    assert O.pass_timing(st, facts(units=[], status="UNKNOWN"), NOW)["state"] == "unknown"
    assert O.pass_timing(st, facts(units=[], error="store: silent"), NOW)["state"] == "unknown"


def test_explicit_next_is_preserved_but_suppressed_none_rearms_first():
    u = unit("ses_work", "msg_new", NOW - 3 * HOUR)
    st = {"last_start": start_at(NOW - 5 * HOUR, "ses_p", []),
          "last_done": done_at(NOW - 4 * HOUR, "ses_p", [], next=NOW + HOUR)}
    assert O.pass_timing(st, facts(units=[]), NOW)["due_at"] == NOW + HOUR
    assert O.pass_timing(st, facts(units=[u]), NOW)["state"] == "later"
    st["last_done"]["none"] = True
    assert O.pass_timing(st, facts(units=[u]), NOW)["due_at"] == u["at"] + 2 * HOUR
    assert O.pass_timing(st, facts(units=[]), NOW)["state"] == "none"
    normalized = O.normalize_state("[ap:ROOTAA]", st)
    assert normalized["last_done"]["none"] is True and normalized["last_done"]["next"] is None


def test_missing_done_clock_with_matching_start_stays_unknown():
    st = {"last_start": start_at(NOW - HOUR, "ses_p"),
          "last_done": {"session": "ses_p", "none": True}}
    assert O.pass_timing(st, facts(), NOW)["state"] == "unknown"
    assert O.pass_timing(st, facts(), NOW)["due_at"] is None
    unclocked = {"last_start": start_at(None, "ses_p")}
    assert O.pass_timing(unclocked, facts(), NOW)["state"] == "unknown"
    assert O.pass_timing(unclocked, facts(), NOW)["due_at"] is None


def test_policy_pause_and_zero_lines_precede_a_running_clock():
    clock = clock_of(pass_row("ses_run", NOW - 600, state="open", phase="running"))
    for policy in ({"state": "paused"}, {"state": "stopped"}, {"state": "halted"},
                   {"state": "active", "lines_cap": 0}):
        assert O.pass_timing({}, facts(clock=clock, allocator=policy), NOW)["state"] == "paused"


def test_done_cas_refuses_subsecond_newer_start_and_skip():
    old = start_at(NOW - 0.5, "ses_old")
    new = start_at(NOW, "ses_new")
    target, why = O._done_target({"last_start": new, "history": [new, old]}, "ses_old")
    assert target is None and "newer pass" in why
    target, why = O._done_target({"last_start": old, "history": [old], "skip": {"at": NOW}}, "ses_old")
    assert target is None and "skip was recorded" in why


def test_hot_header_yaml_datetime_is_a_numeric_utc_next():
    from datetime import datetime, timezone
    header = O.hot_list_header("""```yaml
schema: wallclock-hotlist/1
next_check: 2026-12-09T20:00:00Z
```""")
    typed = O._next_check(header)
    assert typed == {"next": datetime(2026, 12, 9, 20, tzinfo=timezone.utc).timestamp(),
                     "none": False, "why": None}


def test_first_due_only_from_complete_accepted_work():
    u = unit("ses_w", "m1", NOW - 3 * HOUR)
    assert O.pass_timing({}, facts(units=[u]), NOW)["state"] == "due"
    assert O.pass_timing({}, facts(units=[], coverage="complete"), NOW)["state"] == "unknown"
    assert O.pass_timing({}, facts(units=[u], coverage="partial"), NOW)["state"] == "unknown"
    assert O.pass_timing({}, facts(units=[], coverage="partial"), NOW)["state"] == "unknown"


def test_concurrent_mutate_state_loses_no_update(state):
    def bump():
        def fn(st):
            base = st.get("reminders") if isinstance(st.get("reminders"), dict) else {}
            return {**st, "reminders": {**base, "n": int(base.get("n") or 0) + 1}}
        for _ in range(25):
            O.mutate_state("[ap:ROOTAA]", fn)
    threads = [threading.Thread(target=bump) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert O.load_state("[ap:ROOTAA]")["reminders"]["n"] == 100
    assert (state / "programs" / "ROOTAA.lock").exists()


def test_done_pass_session_cas_refuses_newer_start_or_skip_and_unknown_callers(state, monkeypatch, capsys):
    old, new = start_at(NOW - 4 * HOUR, "ses_old"), start_at(NOW - HOUR, "ses_new")
    O.save_state("[ap:ROOTAA]", {"last_start": new, "history": [new, old]})
    monkeypatch.setattr(O, "_caller", lambda: "ses_old")
    monkeypatch.setattr(O, "program_facts", lambda p: facts())
    assert O.main(["done", "ROOTAA", "--hot-list", "HOTHOT", "--next", "3h"]) == 2
    assert "newer pass" in capsys.readouterr().out
    assert O.load_state("[ap:ROOTAA]")["last_done"] is None
    monkeypatch.setattr(O, "_caller", lambda: "ses_unknown")
    assert O.main(["done", "ROOTAA", "--hot-list", "HOTHOT", "--next", "3h"]) == 2
    assert "not a pass" in capsys.readouterr().out
    skipped = {"last_start": old, "history": [old],
               "skip": {"at": NOW - 3 * HOUR, "until": NOW + HOUR, "until_done": False, "why": "short"}}
    O.save_state("[ap:ROOTAA]", skipped)
    monkeypatch.setattr(O, "_caller", lambda: "ses_old")
    assert O.main(["done", "ROOTAA", "--hot-list", "HOTHOT", "--next", "3h"]) == 2
    assert "skip was recorded" in capsys.readouterr().out
    assert O.load_state("[ap:ROOTAA]")["last_done"] is None
    # the pass's own start completes; an operator (no caller) completes the newest start as today
    O.save_state("[ap:ROOTAA]", {"last_start": old, "history": [old]})
    assert O.main(["done", "ROOTAA", "--hot-list", "HOTHOT", "--next", "3h"]) == 0
    assert O.load_state("[ap:ROOTAA]")["last_done"]["session"] == "ses_old"


# ------------------------------------------------------------------------------ start · done · skip · status

def test_seat_by_room_sol_on_a_tie(agents):
    pick, passed = O.choose_seat(LADDERS, {"chatgpt": "cold", "claude": "cold"}, set(), FAMILIES, agents=agents)
    assert pick["agent"] == "quick-sol61-xhigh" and pick["tier"] == "preferred" and passed == ["opus55-xhigh (claude cold)"]
    pick, _ = O.choose_seat(LADDERS, {"chatgpt": "hot", "claude": "on line"}, set(), FAMILIES, agents=agents)
    assert pick["agent"] == "quick-opus55-xhigh"


def test_neon_last_resort_runs_when_claude_and_sol_walled_and_skips_when_h2_gate_closed(agents, monkeypatch):
    import oc_seat_posture as P
    families = P.call_families()
    ladders = {
        "wallclock_optimizers": {
            "preferred": ["sol61-xhigh", "opus55-xhigh"],
            "acceptable": ["sol61-max", "opus55-max"],
            "last_resort": ["neon-xhigh"],
        }
    }
    monkeypatch.setattr(P, "neon_gate_closed", lambda: None)
    # Claude/Sol stay ahead of Neon whenever either is open (even hot).
    pick, _ = O.choose_seat(ladders, {"chatgpt": "hot", "claude": "wall", "neon": "cold"}, set(),
                            families, agents=agents)
    assert pick["agent"] == "quick-sol61-xhigh" and pick["tier"] == "preferred"
    # When Claude and Sol are walled (or closed), Neon runs from last_resort.
    pick, passed = O.choose_seat(ladders, {"chatgpt": "wall", "claude": "wall", "neon": "cold"}, set(),
                                 families, agents=agents)
    assert pick == {"agent": "quick-neon-xhigh", "seat": "neon-xhigh", "family": "neon",
                    "band": "cold", "tier": "last_resort"}
    assert len(passed) == 4
    # Closed neon or walled neon returns None.
    pick, _ = O.choose_seat(ladders, {"chatgpt": "wall", "claude": "wall", "neon": "cold"}, {"neon"},
                            families, agents=agents)
    assert pick is None
    # While the H2 Neon start gate is closed, Neon is skipped cleanly.
    monkeypatch.setattr(P, "neon_gate_closed", lambda: "Neon start gate closed (drain)")
    pick, passed = O.choose_seat(ladders, {"chatgpt": "wall", "claude": "wall", "neon": "cold"}, set(),
                                 families, agents=agents)
    assert pick is None and any("Neon start gate closed (drain)" in reason for reason in passed)
    # Same-tier non-Neon fallback wins when Neon is gate-closed.
    mixed = {"wallclock_optimizers": {"preferred": ["neon-xhigh", "opus55-xhigh"]}}
    pick, passed = O.choose_seat(mixed, {"claude": "cold", "neon": "cold"}, set(), families, agents=agents)
    assert pick["agent"] == "quick-opus55-xhigh"
    assert any("Neon start gate closed (drain)" in reason for reason in passed)


def test_native_launch_id_and_explicit_neon_agent_for_clock_and_tower(start_env, monkeypatch, capsys):
    from types import SimpleNamespace
    import oc_receipt
    import oc_seat_posture as P
    from allocator_providers import call_families as provider_call_families

    monkeypatch.setattr(P, "neon_gate_closed", lambda: None)
    monkeypatch.setattr(P, "call_families", lambda: provider_call_families())
    monkeypatch.setattr(P, "read_ladders", lambda: ({
        "wallclock_optimizers": {
            "preferred": ["sol61-xhigh", "opus55-xhigh"],
            "acceptable": ["sol61-max", "opus55-max"],
            "last_resort": ["neon-xhigh"],
        }
    }, "[ap:UM3CSW]"))
    monkeypatch.setattr(P, "read_bands", lambda: ({"chatgpt": "wall", "claude": "wall", "neon": "cold"}, "22:00 UTC", None))

    # Auto seat choice picks quick-neon-xhigh for both clock and tower when Claude and Sol are walled.
    for mode, expected_row in (("clock", O.ROW), ("tower", O.TOWER_ROW)):
        start_env.clear()
        assert O.cmd_start("[ap:ROOTAA]", mode=mode, dry_run=True) == 0
        out = capsys.readouterr().out
        assert "seat: quick-neon-xhigh (last_resort, neon cold)" in out
        assert f"--agent quick-neon-xhigh --socket [ap:‹socket›] --program [ap:ROOTAA] --row {expected_row}" in out

    # Explicit --agent quick-neon-xhigh works for both clock and tower when the H2 gate is open.
    for mode, expected_row in (("clock", O.ROW), ("tower", O.TOWER_ROW)):
        start_env.clear()
        assert O.cmd_start("[ap:ROOTAA]", agent="quick-neon-xhigh", mode=mode) == 0
        assert start_env["agent"] == "quick-neon-xhigh" and start_env["row"] == expected_row
        capsys.readouterr()

    # While H2 gate is closed, explicit --agent quick-neon-xhigh skips Neon to the next open rung (or exits 3).
    monkeypatch.setattr(P, "neon_gate_closed", lambda: "Neon start gate closed (drain)")
    start_env.clear()
    assert O.cmd_start("[ap:ROOTAA]", agent="quick-neon-xhigh", mode="tower") == 3
    out = capsys.readouterr().out
    assert "Neon start gate closed (drain)" in out and "content" not in start_env
    monkeypatch.setattr(P, "read_bands", lambda: ({"chatgpt": "wall", "claude": "cold", "neon": "cold"}, "22:00 UTC", None))
    assert O.cmd_start("[ap:ROOTAA]", agent="quick-neon-xhigh", mode="tower") == 0
    assert start_env["agent"] == "quick-opus55-xhigh" and start_env["row"] == O.TOWER_ROW
    assert "Neon start gate closed (drain)" in capsys.readouterr().out

    # Native launch receipt retains agy- session id and wait line for both clock and tower rows.
    monkeypatch.undo()
    sid = "agy-12345678-1234-4234-8234-123456789abc"
    rec = oc_receipt.build_receipt(
        "ok", session=sid, socket="[ap:SOCKET]", agent="quick-neon-xhigh", allocation="created", ignited=True)
    seen_cmds = []

    def fake_run(cmd, *_a, **_k):              # the seat writes its receipt into the caller-owned --receipt-file
        seen_cmds.append(cmd)
        oc_receipt.write_receipt_file(cmd[cmd.index("--receipt-file") + 1], rec)
        return SimpleNamespace(returncode=0, stdout=f"⚡ QUICK WORKER {sid} · quick-neon-xhigh\n", stderr="")

    monkeypatch.setattr(O.subprocess, "run", fake_run)
    rows = (O.ROW, O.TOWER_ROW, O.VETO_ROW)
    for row in rows:
        got, _, code = O.start_seat("quick-neon-xhigh", "[ap:SOCKET]", "[ap:ROOTAA]", row=row)
        assert got == sid and code == 0
        assert f"wait {sid}" in O.wait_line(got)
    for cmd, row in zip(seen_cmds, rows):
        assert cmd[2:-2] == ["quick", "--agent", "quick-neon-xhigh", "--socket", "[ap:SOCKET]",
                             "--program", "[ap:ROOTAA]", "--row", row, "--no-wait", "--json"]
        assert cmd[-2] == "--receipt-file"


def test_start_quick_agy_stamps_optimizer_mode_only_for_tower(monkeypatch):
    import oc_agy
    import oc_seat
    seen = []
    monkeypatch.setattr(oc_seat, "guard_socket", lambda *a, **k: None)
    monkeypatch.setattr(oc_seat, "SocketRunNumber", lambda socket: None)
    monkeypatch.setattr(oc_seat, "socket_title", lambda *a, **k: "Tower")
    monkeypatch.setattr(oc_seat, "conductor_of", lambda program: None)
    monkeypatch.setattr(oc_seat, "manager_session", lambda: "397")
    monkeypatch.setattr(oc_seat, "record_first_input", lambda eid, *a, **k: {
        "text": "go", "message_id": "m1", "stamp": {"v": 1, "kind": "launch"}, "result_boundary": {"socket": "[ap:T]"},
    })
    monkeypatch.setattr(oc_agy, "connect", lambda *a, **k: object())
    monkeypatch.setattr(oc_agy, "call", lambda host, op, **params: (
        seen.append(params["labels"]) or {"execution_id": "agy-" + params["host_uuid"], "generation": 1}
    ))
    monkeypatch.setattr(oc_agy, "wait_ready", lambda host, eid: {"generation": 1})
    monkeypatch.setattr(oc_agy, "deliver", lambda *a, **k: {"status": "accepted"})
    monkeypatch.setattr(oc_agy, "receipt_state", lambda receipt: "accepted")
    oc_seat.start_quick_agy(agent="quick-neon-xhigh", socket="[ap:TWR001]", program="[ap:ROOTAA]", row=O.TOWER_ROW)
    oc_seat.start_quick_agy(agent="quick-neon-xhigh", socket="[ap:CLK001]", program="[ap:ROOTAA]", row=O.ROW)
    assert seen[0]["row"] == O.TOWER_ROW and seen[0]["optimizer_mode"] == "tower"
    assert seen[0]["kind"] == "seat" and seen[0]["lifetime_class"] == "job"
    assert seen[1]["row"] == O.ROW and "optimizer_mode" not in seen[1]
    assert seen[1]["kind"] == "seat" and seen[1]["lifetime_class"] == "job"


def test_neon_optimizer_and_tower_quiesce_drain_and_closed_gate_on_real_scratch_host(
        tmp_path, start_env, monkeypatch, capsys):
    """Real scratch host proof: Neon clock pass (ANALYST.wallclock) and Neon Tower (ANALYST.tower, optimizer_mode=tower)
    are host `job` sessions counted by `neon_switch quiet` and closed once settled by `neon_switch drain`, and once
    that real H2 gate is closed, both choose_seat and explicit --agent quick-neon-xhigh skip Neon."""
    import asyncio
    import os
    import shutil
    import uuid
    import oc_neon_switch
    import oc_seat_posture as P
    import session_card as sc
    from claude_headless import card_writer
    from engine.meta import rules as meta_rules
    from allocator_providers import call_families as provider_call_families
    from test_neon_account import AccountHarness, EMAIL_A, sha_id, until
    from test_neon_quiet import _write_proc_entry

    async def scenario():
        rig = AccountHarness(tmp_path, monkeypatch)
        await rig.start()
        try:
            await rig.open_gate("neon:personal")
            sessions = []
            for row, extra in ((O.ROW, {}), (O.TOWER_ROW, {"optimizer_mode": "tower"})):
                _, sess = await rig.launch(
                    program="[ap:ROOTAA]",
                    socket=f"[ap:{'CLK001' if row == O.ROW else 'TWR001'}]",
                    agent="quick-neon-xhigh",
                    labels={
                        "kind": "seat",
                        "lifetime_class": "job",
                        "accounting_owner": "[ap:ROOTAA]",
                        "quick": True,
                        "stamp_v": 1,
                        "row": row,
                        "row_by": "override",
                        "launcher": "oc_seat.quick",
                        **extra,
                    },
                )
                sessions.append(sess)
            # Tower birth row + optimizer_mode=tower stay excluded from clock_passes while ANALYST.wallclock stays in.
            proj = meta_rules.clock_passes([
                {"id": s.record["execution_id"], "facts": {"metadata": dict(s.record["labels"])},
                 "phase": "done", "state": "open", "created": 1_700_000_000.0, "socket": s.record["socket"]}
                for s in sessions
            ])
            assert [p["session"] for p in proj["passes"]] == [sessions[0].record["execution_id"]]
            assert proj["excluded_towers"] == [sessions[1].record["execution_id"]]

            # Settle both turns and mirror their live processes into fake /proc.
            rig.turn_gate.write_text("go")
            proc_entries = []
            for sess in sessions:
                rec = sess.record
                eid = rec["execution_id"]
                mid = str(uuid.uuid4())
                await rig.client.acall("antigravity", operation="send", execution_id=eid,
                                       generation=1, message_uuid=mid, original="run pass", submitted="run pass")
                await until(lambda s=sess, m=mid: rig.host.store.agy_get("receipt", s.sid, m).get("completed"))
                await until(lambda s=sess: sc.settled(card_writer.neon_card(s.record, source=s.transcript.source())))
                pw = rec["process_witness"]
                proc_entries.append(_write_proc_entry(
                    rig.proc_dir, pw["pid"], comm="agy", ppid=os.getpid(), start_ticks=str(pw["start_ticks"]),
                    environ={
                        "AGY_CONTEXT_EXECUTION_ID": eid,
                        "AGY_CONTEXT_GENERATION": str(rec["generation"]),
                        "AGY_CONTEXT_BINDING": sess.binding,
                    },
                ))

            capsys.readouterr()
            quiet_rc = await asyncio.to_thread(
                oc_neon_switch.main, ["quiet", "--json", "--socket", str(rig.host.socket_path)])
            quiet_before = json.loads(capsys.readouterr().out)
            seen_sids = {row["session"] for row in quiet_before["processes"] if row.get("owner") == "host"}
            expected_sids = {s.record["execution_id"] for s in sessions}
            assert quiet_rc == 1 and quiet_before["verdict"] == "no" and expected_sids <= seen_sids

            # `oc.sh neon_switch drain` closes the H2 gate and closes both settled Neon optimizer/Tower jobs.
            drain_rc = await asyncio.to_thread(
                oc_neon_switch.main,
                ["drain", "--json", "--socket", str(rig.host.socket_path),
                 "--decider-kind", "dan", "--decider-ref", "optimizer-quiesce-test"])
            drain_out = json.loads(capsys.readouterr().out)
            assert drain_rc == 0
            assert drain_out["gate"]["state"] == "closed" and drain_out["gate"]["reason"] == "drain"
            assert {row["execution_id"] for row in drain_out["closed"] if row["closed"]} == expected_sids
            assert rig.saved_quotas == [{"identity": sha_id(EMAIL_A), "label": "neon:personal"}]

            for entry in proc_entries:
                shutil.rmtree(entry)
            quiet_after_rc = await asyncio.to_thread(
                oc_neon_switch.main, ["quiet", "--json", "--socket", str(rig.host.socket_path)])
            quiet_after = json.loads(capsys.readouterr().out)
            assert quiet_after_rc == 0 and quiet_after["verdict"] == "yes" and quiet_after["quiet"] is True

            # Against this real closed H2 gate, choose_seat and explicit --agent skip Neon.
            monkeypatch.setenv("OC_CLAUDE_HOST_SOCKET", str(rig.host.socket_path))
            ladders = {
                "wallclock_optimizers": {
                    "preferred": ["sol61-xhigh", "opus55-xhigh"],
                    "acceptable": ["sol61-max", "opus55-max"],
                    "last_resort": ["neon-xhigh"],
                }
            }
            pick, passed = await asyncio.to_thread(
                O.choose_seat, ladders, {"chatgpt": "wall", "claude": "wall", "neon": "cold"},
                set(), provider_call_families(), agents=P.AGENTS)
            assert pick is None and any("Neon start gate closed (drain)" in reason for reason in passed)
            monkeypatch.setattr(P, "read_ladders", lambda: (ladders, "[ap:UM3CSW]"))
            monkeypatch.setattr(P, "read_bands",
                                lambda: ({"chatgpt": "wall", "claude": "wall", "neon": "cold"}, "22:00 UTC", None))
            monkeypatch.setattr(P, "call_families", lambda: provider_call_families())
            for mode in ("clock", "tower"):
                start_env.clear()
                rc = await asyncio.to_thread(O.cmd_start, "[ap:ROOTAA]", agent="quick-neon-xhigh", mode=mode)
                assert rc == 3 and "content" not in start_env
                assert "Neon start gate closed (drain)" in capsys.readouterr().out
        finally:
            await rig.finish()

    asyncio.run(scenario())


def test_seat_skips_closed_and_wall_and_refuses_below_frontier(agents):
    pick, passed = O.choose_seat(LADDERS, {"chatgpt": "cold", "claude": "cold"}, {"chatgpt"}, FAMILIES, agents=agents)
    assert pick["agent"] == "quick-opus55-xhigh"
    assert "sol61-xhigh (chatgpt closed by the program's allocator line)" in passed
    pick, passed = O.choose_seat(LADDERS, {"chatgpt": "wall", "claude": "cold"}, {"claude"}, FAMILIES, agents=agents)
    assert pick is None and len(passed) == 4 and "sol61-max (chatgpt at its wall)" in passed
    pick, _ = O.choose_seat(LADDERS, None, set(), FAMILIES, agents=agents)
    assert pick["agent"] == "quick-sol61-xhigh" and pick["band"] == "unknown"


def test_seat_uses_the_default_ladder_when_the_page_has_none(agents):
    assert O.ladder_rungs({"helpers": {}})[1] is False
    pick, _ = O.choose_seat({"helpers": {}}, {"chatgpt": "hot", "claude": "cold"}, set(), FAMILIES, agents=agents)
    assert pick["agent"] == "quick-opus55-xhigh"


RECORDS = {"name": "[ap:ROOTAA] ⚡ QUICK PROGRAM · The composer", "quick": True, "policy": {"job": "[ap:JOBJOB]"},
           "plan": "[ap:JOBJOB]", "working": None, "hot_list": None, "maps": ["[ap:K8FSEV]"], "stage": None,
           "tests": {}}


@pytest.fixture
def start_env(state, agents, monkeypatch):
    import oc_seat_posture as P
    seen = {}
    monkeypatch.setattr(O, "program_facts", lambda p: facts(units=[unit("ses_w", "m1", NOW - 3 * HOUR)]))
    monkeypatch.setattr(O, "program_records", lambda p: dict(RECORDS))
    monkeypatch.setattr(P, "closed_families",
                        lambda p: P.Closure({"chatgpt": ["policy"]}, None, {}, frozenset(), "active", None, None))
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

    def fake_seat(agent, socket, program, *, row=O.ROW, role=None):
        seen.update(agent=agent, socket=socket, program=program, row=row, role=role)
        return "cc-12345678-1234-1234-1234-123456789abc", "🚀 …", 0
    monkeypatch.setattr(O, "start_seat", fake_seat)
    return seen


def test_a_clock_start_writes_its_socket_prompt_assessed_snapshot_and_state(start_env, state, capsys):
    note = state / "note.txt"
    note.write_text("U05 lands next; the fixture rewrite looks slow\n")
    assert O.main(["start", "ROOTAA", "--note-file", str(note)]) == 0
    out = capsys.readouterr().out
    assert start_env["agent"] == "quick-opus55-xhigh" and start_env["parent"] == "[ap:ROOTAA]"
    assert start_env["row"] == O.ROW
    assert start_env["name"] == "⚡ QUICK · WALL-CLOCK OPTIMIZER · since 05:00 UTC · quick-opus55-xhigh"
    prompt = start_env["content"]
    assert prompt.startswith("session_role: WALLCLOCK_OPTIMIZER\n") and "[ap:3XGMY1]" in prompt
    for line in ("Program: [ap:ROOTAA] · quick · The composer", f"Digest: {state / 'd' / 'digest.md'} (JSON beside it).",
                 "Hot list: none yet (create `🏎️ Wall-clock hot list` beneath the root [ap:ROOTAA])",
                 "Previous pass: none", "Plan: the job [ap:JOBJOB]", "[ap:K8FSEV]",
                 "Allocator line: state active · closed: chatgpt",
                 "From the Conductor: U05 lands next; the fixture rewrite looks slow",
                 'End with: oc.sh optimizer done "[ap:ROOTAA]" --hot-list "[ap:H]" --next ‹duration|none›'):
        assert line in prompt, line
    assert "allocator line unreadable" not in out
    st = json.loads((state / "programs" / "ROOTAA.json").read_text())
    assert st["schema"] == O.STATE_SCHEMA and isinstance(st["updated"], float)
    assert st["last_start"]["session"].startswith("cc-12345678") and st["last_start"]["socket"] == "[ap:SOCKET]"
    assert st["last_start"]["assessed_work_ids"] == ["ses_w:m1"] and st["last_start"]["assessed_coverage"] == "complete"
    assert len(st["history"]) == 1 and st["tower_history"] == []
    assert "oc_seat.sh wait cc-12345678-1234-1234-1234-123456789abc --max 3000" in out


def test_a_partial_work_snapshot_starts_with_unknown_assessment(start_env, state, monkeypatch):
    monkeypatch.setattr(O, "program_facts", lambda p: facts(units=[unit("ses_w", "m1", NOW - 3 * HOUR)],
                                                             coverage="partial"))
    assert O.main(["start", "ROOTAA", "--dry-run"]) == 0
    assert O.main(["start", "ROOTAA"]) == 0
    st = json.loads((state / "programs" / "ROOTAA.json").read_text())
    assert st["last_start"]["assessed_work_ids"] is None and st["last_start"]["assessed_coverage"] == "unknown"


def test_start_clears_skip_and_reminders_under_the_lock(start_env, state):
    O.save_state("[ap:ROOTAA]", {"skip": {"at": NOW - HOUR, "until": NOW + HOUR, "until_done": False, "why": "x"},
                                 "reminders": {"due": NOW - HOUR, "sent": [NOW - 1800], "inbox": None}})
    assert O.main(["start", "ROOTAA"]) == 0
    st = O.load_state("[ap:ROOTAA]")
    assert st["skip"] is None and st["reminders"] == {} and st["last_start"]["session"].startswith("cc-")


def test_start_refuses_while_a_pass_runs_when_no_rung_is_open_and_when_facts_are_unreadable(
        start_env, monkeypatch, capsys):
    import oc_seat_posture as P
    running = clock_of(pass_row("ses_run", NOW - 600, state="open", phase="running"))
    monkeypatch.setattr(O, "program_facts", lambda p: facts(units=[], clock=running))
    assert O.main(["start", "ROOTAA"]) == 2 and "ses_run" in capsys.readouterr().out
    monkeypatch.setattr(O, "program_facts", lambda p: facts())
    monkeypatch.setattr(P, "read_bands", lambda: ({"chatgpt": "wall", "claude": "wall"}, "22:00 UTC", None))
    assert O.main(["start", "ROOTAA"]) == 3 and "content" not in start_env
    monkeypatch.setattr(O, "program_facts", lambda p: facts(error="store: silent"))
    assert O.main(["start", "ROOTAA"]) == 1 and "facts could not be read" in capsys.readouterr().out
    monkeypatch.setattr(O, "program_facts", lambda p: facts())
    monkeypatch.setattr(P, "read_bands", lambda: ({"chatgpt": "cold", "claude": "cold"}, "22:00 UTC", None))
    monkeypatch.setattr(P, "closed_families", lambda p: (_ for _ in ()).throw(RuntimeError("allocator unreadable")))
    assert O.main(["start", "ROOTAA"]) == 1 and "allocator authority" in capsys.readouterr().out
    assert "content" not in start_env


def test_full_program_socket_beneath_working_notes_with_an_older_hot_list(start_env, monkeypatch):
    monkeypatch.setattr(O, "program_records", lambda p: {**RECORDS, "quick": False, "plan": "[ap:STATES]",
                                                         "working": {"uuid": "abcdef12-0000-0000-0000-000000000000"},
                                                         "hot_list": {"handle": "[ap:OLDHOT]", "older": True},
                                                         "tests": {"protocol": "[ap:4O9R23]", "cadence": "conductor"}})
    assert O.main(["start", "ROOTAA", "--agent", "sol61-max"]) == 0
    assert start_env["parent"].startswith("abcdef12") and start_env["agent"] == "quick-sol61-max"
    prompt = start_env["content"]
    assert "Hot list: [ap:OLDHOT] (an older 🔥 Test hot list: rename it" in prompt
    assert "Plan: ConductorState [ap:STATES]" in prompt
    assert "Tests: protocol [ap:4O9R23] · cadence conductor" in prompt and '--hot-list "[ap:OLDHOT]"' in prompt


def test_start_writes_nothing_on_a_dry_run(start_env, state, capsys):
    assert O.main(["start", "ROOTAA", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "dry run: nothing written" in out and "--row ANALYST.wallclock --no-wait" in out
    assert "content" not in start_env and "agent" not in start_env and not (state / "programs").exists()


def test_start_seat_reads_the_session_from_the_launch_line(monkeypatch):
    import oc_receipt
    sid = "cc-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    rec = oc_receipt.build_receipt(
        "ok", session=sid, socket="[ap:SOCKET]", agent="quick-opus55-xhigh", root="[ap:ROOTAA]",
        allocation="created", ignited=True)

    class Done:
        returncode = 0
        stdout = ("🎛️ posture 22:00 UTC · worker claude cold\n"
                  f"🚀 QUICK WORKER {sid} · quick-opus55-xhigh (…) · socket [ap:SOCKET]\n"
                  f"🛎️ wait {sid}\n")
        stderr = ""
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"] = list(cmd)
        oc_receipt.write_receipt_file(cmd[cmd.index("--receipt-file") + 1], rec)
        return Done()

    monkeypatch.setattr(O.subprocess, "run", fake_run)
    got, _out, code = O.start_seat("quick-opus55-xhigh", "[ap:SOCKET]", "[ap:ROOTAA]")
    assert got == sid and code == 0
    assert seen["cmd"][2:-2] == ["quick", "--agent", "quick-opus55-xhigh", "--socket", "[ap:SOCKET]", "--program",
                                  "[ap:ROOTAA]", "--row", "ANALYST.wallclock", "--no-wait", "--json"]
    assert seen["cmd"][-2] == "--receipt-file" and seen["cmd"][-1].endswith("/receipt.json")
    O.seat_command("quick-opus55-xhigh", "[ap:SOCKET]", "[ap:ROOTAA]", row=O.TOWER_ROW)
    # Prose-only output without a Contract C file receipt never falls back to prose parsing.
    monkeypatch.setattr(O.subprocess, "run", lambda cmd, **kw: type("P", (), {
        "returncode": 0, "stdout": f"🚀 QUICK WORKER {sid} · quick-opus55-xhigh\n", "stderr": ""})())
    assert O.start_seat("quick-opus55-xhigh", "[ap:SOCKET]", "[ap:ROOTAA]")[0] is None


def test_the_optimizers_own_sessions_are_support_in_the_digest():
    assert not O.is_pass_session({"title": "▸ ⚡ quick worker · [ap:SOCKET] · WALLCLOCK OPTIMIZER · since"})
    assert O.is_pass_session({"title": "Renamed session"}, {"record": {"labels": {"stamp_v": 1, "row": "ANALYST.wallclock"}}})
    assert O.is_pass_session({"title": "Renamed session", "row": "ANALYST.wallclock"})
    assert O.is_pass_session({"row": O.TOWER_ROW})
    assert not O.is_pass_session({"title": "▸ ⚡ quick worker · [ap:SOCKET] · IMPLEMENTER"})
    s = session("p", "WALL-CLOCK OPTIMIZER", [(0, 30)])
    assert O.critical_path([s], {}, 0, 60 * MIN)["primary_sessions"] == []


def test_done_records_assessed_work_and_the_state_is_2(state, monkeypatch, capsys):
    monkeypatch.setattr(O, "program_facts", lambda p: facts())
    monkeypatch.setattr(O, "_caller", lambda: "ses_p")
    start = start_at(NOW - 3 * HOUR, "ses_p", ["ses_p:m1"])
    O.save_state("[ap:ROOTAA]", {"last_start": start, "history": [start],
                                 "reminders": {"due": NOW - HOUR, "sent": [NOW - 1800], "inbox": None}})
    assert O.main(["done", "ROOTAA", "--hot-list", "HOTHOT", "--next", "3h"]) == 0
    st = O.load_state("[ap:ROOTAA]")
    assert st["schema"] == O.STATE_SCHEMA and isinstance(st["updated"], float)
    d = st["last_done"]
    assert d["session"] == "ses_p" and d["next"] == NOW + 3 * HOUR and d["none"] is False
    assert d["assessed_work_ids"] == ["ses_p:m1"] and d["assessed_coverage"] == "complete"
    assert st["reminders"] == {}
    assert d["next"] == NOW + 3 * HOUR and O._iso(d["next"]).endswith("Z")


def test_done_skip_status_round_trip(state, monkeypatch, capsys):
    monkeypatch.setattr(O, "program_facts", lambda p: facts(units=[unit("ses_w", "m1", NOW - 3 * HOUR)]))
    monkeypatch.setattr(O, "_caller", lambda: "ses_p")
    O.save_state("[ap:ROOTAA]", {"last_start": start_at(NOW - 3 * HOUR)})
    assert O.main(["done", "ROOTAA", "--hot-list", "HOTHOT", "--next", "3h"]) == 0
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
    assert "skipped" not in out and "hot list [ap:HOTHOT]" in out and "Fleet once-over: none yet" in out


def test_status_all_flag_and_json_keep_finished_programs(state, monkeypatch, capsys):
    for core, status in (("ACTV01", "running"), ("DONE01", "done"), ("SEAL01", "sealed")):
        O.save_state(f"[ap:{core}]", {})
    table = {"[ap:ACTV01]": facts(units=[unit("ses_w", "m1", NOW - 3 * HOUR)]),
             "[ap:DONE01]": facts(status="done", declared="done"),
             "[ap:SEAL01]": facts(status="sealed", declared="sealed")}
    monkeypatch.setattr(O, "running_programs", lambda: (["[ap:ACTV01]"], None))
    monkeypatch.setattr(O, "program_facts", lambda p: table[p])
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


def test_a_finished_record_with_live_looking_sessions_is_never_rung_counted_or_due(state, monkeypatch, capsys):
    program = "[ap:ROOTAA]"
    facts_ = facts(units=[unit("ses_w", "m1", NOW - 3 * HOUR)], declared="done", status="running")
    assert facts_["status"] == "running" and O.finished_reason(facts_)
    action, why, _ = O.doorbell({}, {**facts_, "last_active": NOW}, NOW)
    assert action == "none" and why.startswith("finished: its own record says")
    assert O.pass_timing({}, facts_, NOW)["state"] == "finished"
    monkeypatch.setattr(O, "halted", lambda: None)
    monkeypatch.setattr(O, "running_programs", lambda: (["[ap:ROOTAA]", "[ap:ROOTBB]"], None))
    monkeypatch.setattr(O, "program_facts", lambda p: facts_ if p == program else live(name="PROGRAM · BB"))
    sent = {"ring": [], "inbox": [], "fleet": []}
    result = O.sweep(NOW, **stubs(sent))
    assert [(r["program"], r["action"]) for r in result["programs"]] == [("[ap:ROOTAA]", "none"), ("[ap:ROOTBB]", "ring")]
    assert [p for p, _ in sent["ring"]] == ["[ap:ROOTBB]"] and result["fleet"]["active"] == ["[ap:ROOTBB]"]
    assert "1 active program" in result["fleet"]["why"]
    O.cmd_status(None)
    fleet_out = capsys.readouterr().out
    assert "[ap:ROOTAA]" not in fleet_out and "+1 more finished · --all" in fleet_out
    O.cmd_status(program)
    line = next(x for x in capsys.readouterr().out.splitlines() if x.startswith(program))
    assert "by its record (Program Core reads running)" in line and "finished: no pass due" in line and "DUE" not in line


def test_pause_hides_due_without_changing_the_schedule(state, monkeypatch, capsys):
    program = "[ap:ROOTAA]"
    st = {"reminders": {"due": NOW - HOUR, "sent": [], "inbox": None},
          "last_start": start_at(NOW - 4 * HOUR), "last_done": done_at(NOW - 3 * HOUR, assessed=None, none=True)}
    O.save_state(program, st)
    path = O.state_file(program)
    before = path.read_bytes()
    work = [unit("ses_w", "m1", NOW - 5 * HOUR), unit("ses_w", "m2", NOW - 2 * HOUR)]
    paused = facts(units=work, status="paused")
    monkeypatch.setattr(O, "program_facts", lambda p: paused)
    monkeypatch.setattr(O, "running_programs", lambda: ([program], None))
    monkeypatch.setattr(O, "halted", lambda: None)
    assert O.program_status(program, NOW)["timing"]["state"] == "paused"
    assert O.cmd_status(program) == 0 and "paused" in capsys.readouterr().out
    sent = {"ring": [], "inbox": [], "fleet": []}
    result = O.sweep(NOW, no_fleet=True, **stubs(sent))
    assert result["programs"][0]["action"] == "none" and not sent["ring"]
    assert path.read_bytes() == before          # no optimizer pause record is written
    unpaused = facts(units=work, status="running")
    monkeypatch.setattr(O, "program_facts", lambda p: unpaused)
    timing = O.program_status(program, NOW)["timing"]
    assert timing["due_at"] == NOW and timing["state"] == "due"


# ------------------------------------------------------------------------------ sweep · fleet · install

def live(**over):
    """Room facts for a running program with a live Conductor, accepted work 3 h ago and a work beat now."""
    out = facts(units=[unit("ses_w", "m1", NOW - 3 * HOUR)], last_active=NOW - 60, name="PROGRAM · x")
    out.update(over)
    return out


def test_doorbell_rings_after_the_grace_once_per_period_then_tells_the_inbox(state, capsys):
    u = unit("ses_w", "m1", NOW - 2 * HOUR - 10 * 60)          # due 10 minutes ago: inside the grace
    st = {}
    action, why, rem = O.doorbell(st, facts(units=[u], last_active=NOW - 60), NOW)
    assert action == "none" and "inside the 30-minute grace" in why
    at = NOW + 20 * 60
    action, why, rem = O.doorbell(st, facts(units=[u], last_active=at - 60), at)
    assert action == "ring" and "reminder 1" in why and rem == {"due": u["at"] + 2 * HOUR, "sent": [], "inbox": None}
    st["reminders"] = {**rem, "sent": [at]}
    assert O.doorbell(st, facts(units=[u], last_active=at + HOUR), at + HOUR)[0] == "none"
    action, why, rem = O.doorbell(st, facts(units=[u], last_active=at + O.REMIND_EVERY_S), at + O.REMIND_EVERY_S)
    assert action == "ring" and "reminder 2" in why
    st["reminders"] = {**rem, "sent": [at, at + O.REMIND_EVERY_S]}
    later = at + 2 * O.REMIND_EVERY_S
    action, why, rem = O.doorbell(st, facts(units=[u], last_active=later - 60), later)
    assert action == "inbox" and "2 reminders" in why
    st["reminders"] = {**rem, "inbox": later}
    assert O.doorbell(st, facts(units=[u], last_active=later + 5 * O.REMIND_EVERY_S),
                      later + 5 * O.REMIND_EVERY_S)[0] == "none"


def test_doorbell_exclusions_and_the_allocator_authority():
    base = facts(units=[unit("ses_w", "m1", NOW - 3 * HOUR)], last_active=NOW - 60)
    assert O.doorbell({}, {**base, "status": "done"}, NOW)[0] == "none"
    assert "status done" in O.doorbell({}, {**base, "status": "done"}, NOW)[1]
    assert O.doorbell({}, {**base, "conductor": None}, NOW)[1] == "no live Conductor"
    assert O.doorbell({}, {**base, "conductor": {"status": "not_live", "phase": "idle"}}, NOW)[1] == "no live Conductor"
    assert O.doorbell({}, {**base, "conductor": {"status": "live", "phase": None}}, NOW)[1] == "no live Conductor"
    assert O.doorbell({}, {**base, "last_active": NOW - 31 * 60, "active_qualifying": False}, NOW)[1] == \
        "no work in the last 30 minutes"
    assert O.doorbell({}, {**base, "error": "store: silent"}, NOW)[1].startswith("Room unreadable")
    running = clock_of(pass_row("ses_run", NOW - 600, state="open", phase="running"))
    assert O.doorbell({}, {**base, "clock_passes": running, "passes": O._pass_rows(running)}, NOW)[1].startswith("running")
    assert O.doorbell({"skip": {"at": NOW, "until": NOW + HOUR, "until_done": False, "why": "short"}}, base,
                      NOW)[1].startswith("skipped")
    assert O.doorbell({}, {**base, "allocator": None, "allocator_error": "allocator: tables absent"}, NOW)[1] == \
        "allocator authority unreadable: allocator: tables absent"


def test_an_allocator_pause_halt_stop_or_zero_lines_holds_the_doorbell():
    assert O.paused_by_line({"state": "paused"})
    assert O.paused_by_line({"state": "stopped"})
    assert O.paused_by_line({"state": "halted"})
    assert O.paused_by_line({"state": "active", "lines_cap": 0})
    assert O.paused_by_line({"state": "running", "lines_cap": 2,
                             "line_summary": "🎛️ ALLOCATOR · pause · words · lines 0"}) is None
    assert O.paused_by_line(None) is None


@pytest.fixture
def sweep_env(state, monkeypatch):
    sent = {"ring": [], "inbox": [], "fleet": []}
    monkeypatch.setattr(O, "STATE", state)
    monkeypatch.setattr(O, "halted", lambda: None)
    monkeypatch.setattr(O, "running_programs", lambda: (["[ap:ROOTAA]", "[ap:ROOTBB]"], None))
    monkeypatch.setattr(O, "program_facts", lambda p: live(name=f"PROGRAM · {p}"))
    return sent


def stubs(sent):
    return dict(ring=lambda p, text: sent["ring"].append((p, text)) or (0, "delivered"),
                inbox=lambda text: sent["inbox"].append(text) or (0, "delivered"),
                start_fleet=lambda now: sent["fleet"].append(now) or {"state": "started", "run": "FO-x"})


def test_sweep_rings_records_and_starts_the_once_over(sweep_env, state):
    result = O.sweep(NOW, **stubs(sweep_env))
    assert [r["action"] for r in result["programs"]] == ["ring", "ring"]
    program, text = sweep_env["ring"][0]
    assert program == "[ap:ROOTAA]" and text.startswith("🏎️ Wall-clock optimizer due · [ap:ROOTAA] · last pass never")
    assert "(a script's reminder, not Dan's or the Manager's)" in text and 'optimizer start "[ap:ROOTAA]"' in text
    assert json.loads((state / "programs" / "ROOTAA.json").read_text())["reminders"]["sent"] == [NOW]
    assert result["fleet"]["action"] == "start" and sweep_env["fleet"] == [NOW]
    again = O.sweep(NOW + 600, **stubs(sweep_env))
    assert [r["action"] for r in again["programs"]] == ["none", "none"] and len(sweep_env["ring"]) == 2


def test_sweep_dry_run_sends_nothing_and_writes_nothing(sweep_env, state):
    result = O.sweep(NOW, dry_run=True, **stubs(sweep_env))
    assert [r["action"] for r in result["programs"]] == ["ring", "ring"] and result["fleet"]["action"] == "would start"
    assert sweep_env == {"ring": [], "inbox": [], "fleet": []} and not (state / "programs").exists()


def test_sweep_holds_for_a_paused_allocator_the_tripwire_and_a_second_sweep(sweep_env, state, monkeypatch):
    monkeypatch.setattr(O, "program_facts", lambda p: live(allocator={"state": "paused", "lines_cap": None}))
    result = O.sweep(NOW, **stubs(sweep_env))
    assert all(r["action"] == "none" and "pause" in r["why"] for r in result["programs"]) and not sweep_env["ring"]
    monkeypatch.setattr(O, "program_facts", lambda p: live())
    with O._Lock(state / "sweep.lock"):
        assert O.sweep(NOW, **stubs(sweep_env))["state"] == "busy"
    monkeypatch.setattr(O, "halted", lambda: "sentinel tripwire halt X")
    assert O.sweep(NOW, **stubs(sweep_env))["state"] == "halted" and not sweep_env["ring"]


def test_sweep_tells_the_inbox_after_two_reminders(sweep_env, state, monkeypatch):
    due = NOW - HOUR
    for core in ("ROOTAA", "ROOTBB"):
        O.save_state(f"[ap:{core}]", {"reminders": {"due": due,
                                                    "sent": [due + 1800, due + 1800 + O.REMIND_EVERY_S],
                                                    "inbox": None}})
    later = due + 1800 + 2 * O.REMIND_EVERY_S
    monkeypatch.setattr(O, "program_facts", lambda p: live(last_active=later - 60))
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

    def start(agent, socket, program, *, row=O.ROW):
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
    assert O.seat_command("quick-sol61-xhigh", "[ap:FLEETS]", None)[2:] == [
        "quick", "--agent", "quick-sol61-xhigh", "--socket", "[ap:FLEETS]", "--row", "ANALYST.wallclock",
        "--no-wait", "--json"]


@pytest.mark.parametrize("bands, agent", [
    ({"chatgpt": "hot", "claude": "cold"}, "quick-opus55-xhigh"),
    ({"chatgpt": "wall", "claude": "hot"}, "quick-opus55-xhigh"),
    ({"chatgpt": "on line", "claude": "wall"}, "quick-sol61-xhigh"),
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
    kw = {**fleet_env["kw"], "start": lambda a, s, p, *, row=O.ROW: (None, "❌ refused", 3)}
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


# ------------------------------------------------------------------------------ Tower mode (--mode tower)

def test_a_tower_start_uses_the_analyst_tower_row_and_leaves_clock_state_alone(start_env, state, capsys):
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
    assert start_env["row"] == O.TOWER_ROW
    assert start_env["name"] == "⚡ QUICK · THE TOWER · WALL-CLOCK OPTIMIZER · 08:00 UTC · quick-opus55-xhigh"
    assert O.is_pass_session({"row": O.TOWER_ROW, "title": start_env["name"]})
    assert not O.is_pass_session({"title": start_env["name"]})
    prompt = start_env["content"]
    assert prompt.startswith("session_role: WALLCLOCK_OPTIMIZER\n")
    for line in ("Tower mode", "one combined flight by default", "optional takeoff and landing",
                 "never your choice to split", "committed ground truth first",
                 "pressing the deletion test on the Architecture delta", "[ap:3XGMY1]", "cleared", "not cleared",
                 "Your primary purpose is correct architecture: your absolute first priority, with no exceptions",
                 "Never rule `cleared` on a weak or brittle architecture unless the human has specifically approved it",
                 "Nor clear a delta that cuts a feature to reach that bar",
                 "Don't remove features. Instead, ask whether or not the feature can be supported or not.",
                 "Program: [ap:ROOTAA] · quick · The composer", "Plan: the job [ap:JOBJOB]", "[ap:K8FSEV]",
                 "SkyView: none recorded; this quick program's job [ap:JOBJOB] stands in",
                 "From the Conductor: Takeoff grill for Unit 2 spec [ap:SPEC02]; author session cc-author1",
                 "never call `oc.sh optimizer done`"):
        assert line in prompt, line
    assert "Digest:" not in prompt and "Hot list:" not in prompt
    assert 'End with: oc.sh optimizer done' not in prompt
    st = O.load_state("[ap:ROOTAA]")
    assert st["last_start"]["session"] == "cc-clock1" and st["last_start"]["at"] == NOW - 2 * HOUR
    assert st["last_done"]["at"] == NOW - HOUR and st["last_done"]["hot_list"] == "[ap:HOTHOT]"
    assert st["skip"]["why"] == "short pause" and st["reminders"]["sent"] == [NOW - 90 * 60]
    assert st["tower_history"] == ["cc-12345678-1234-1234-1234-123456789abc"]      # bounded session IDs, /2
    assert "oc_seat.sh wait cc-12345678-1234-1234-1234-123456789abc --max 3000" in out
    assert "Tower started:" in out and "it leaves the clock-mode hot list and `oc.sh optimizer done` untouched." in out


def test_the_tower_prompt_names_the_skyview_from_the_engine_record_and_never_guesses_one():
    full = {**RECORDS, "name": "[ap:ROOTAA] PROGRAM · The composer", "quick": False, "plan": "[ap:STATES]"}

    def tower(records):
        return O.compose_prompt(program="[ap:ROOTAA]", records=records, closed=set(), note=None, mode="tower")
    recorded = tower({**full, "skyview": "[ap:SKYVW1]", "skyview_known": True})
    assert "SkyView: [ap:SKYVW1] (the program's engine record): read it in full before your first round" in recorded
    assert "SkyView: none recorded in the engine: ask the Conductor" in tower({**full, "skyview": None,
                                                                           "skyview_known": True})
    unread = tower({**full, "skyview": None, "skyview_known": False})
    assert "SkyView: unknown: the engine's program record could not be read; ask the Conductor" in unread
    assert "[ap:STATES] stands in" not in unread       # a full program's plan never stands in for its SkyView
    assert "SkyView: unknown" in tower({**RECORDS, "skyview": None, "skyview_known": False})


def test_a_tower_start_never_needs_a_free_clock_slot_and_still_refuses_a_wall(start_env, monkeypatch, capsys):
    import oc_seat_posture as P
    running = clock_of(pass_row("ses_clockrun", NOW - 600, state="open", phase="running"))
    monkeypatch.setattr(O, "program_facts", lambda p: facts(units=[], clock=running))
    assert O.main(["start", "ROOTAA", "--mode", "tower"]) == 0
    assert "already runs" not in capsys.readouterr().out and start_env["socket"] == "[ap:SOCKET]"
    start_env.clear()
    monkeypatch.setattr(P, "read_bands", lambda: ({"chatgpt": "wall", "claude": "wall"}, "22:00 UTC", None))
    assert O.main(["start", "ROOTAA", "--mode", "tower"]) == 3 and "content" not in start_env


def test_suppressed_clock_remains_none_while_a_tower_runs(start_env, state, monkeypatch):
    clock = clock_of(pass_row("ses_clock", NOW - 2 * HOUR, ended=NOW - HOUR))
    clock["excluded_towers"] = ["ses_tower"]
    monkeypatch.setattr(O, "program_facts", lambda p: facts(units=[], clock=clock))
    O.save_state("[ap:ROOTAA]", {"last_start": start_at(NOW - 2 * HOUR, "ses_clock"),
                                 "last_done": done_at(NOW - HOUR, "ses_clock", [], none=True)})
    timing = O.pass_timing(O.load_state("[ap:ROOTAA]"), facts(units=[], clock=clock), NOW)
    assert timing["state"] == "none" and timing["last"]["session"] == "ses_clock"


def test_clock_mode_prompt_wording(start_env, state):
    assert O.main(["start", "ROOTAA", "--mode", "clock"]) == 0
    prompt = start_env["content"]
    assert "accept no rule as fixed" not in prompt
    assert "specific doubts" in prompt and "L1/L2" in prompt
    assert "program-shape cuts viciously" in prompt and "reward-to-risk" in prompt
    assert "oc.sh steer --manager --asks --file F" in prompt and "encouraged, never required" in prompt


# ------------------------------------------------------------------------------ the side-channel veto seat

@pytest.fixture
def veto_env(start_env, monkeypatch):
    """start_env with Neon known to the posture: its start gate open and its family cold."""
    import oc_seat_posture as P
    from allocator_providers import call_families as provider_call_families
    monkeypatch.setattr(P, "neon_gate_closed", lambda: None)
    monkeypatch.setattr(P, "call_families", lambda: provider_call_families())
    monkeypatch.setattr(P, "read_bands", lambda: ({"chatgpt": "hot", "claude": "cold", "neon": "cold"},
                                                  "22:00 UTC", None))
    return start_env


def test_a_veto_start_runs_neon_on_its_own_row_with_a_short_prompt_and_leaves_optimizer_state_alone(
        veto_env, state, capsys):
    existing = {"last_start": {"at": NOW - 2 * HOUR, "session": "cc-clock1", "socket": "[ap:CLK001]"},
                "history": [{"at": NOW - 2 * HOUR, "session": "cc-clock1", "socket": "[ap:CLK001]"}],
                "tower_history": ["ses_tower1"]}
    O.save_state("[ap:ROOTAA]", dict(existing))
    before = O.load_state("[ap:ROOTAA]")
    note = state / "veto-note.txt"
    note.write_text("Database Design [ap:SPEC02] rev 6; author session cc-author1\n")
    assert O.main(["start", "ROOTAA", "--mode", "veto", "--note-file", str(note)]) == 0
    out = capsys.readouterr().out
    assert "digest_since" not in veto_env
    assert veto_env["agent"] == "quick-neon-xhigh" and veto_env["row"] == O.VETO_ROW == "ANALYST.veto"
    assert veto_env["parent"] == "[ap:ROOTAA]"
    assert veto_env["name"] == "⚡ QUICK · SIDE-CHANNEL VETO · 08:00 UTC · quick-neon-xhigh"
    prompt = veto_env["content"]
    assert prompt.startswith("session_role: SIDE_CHANNEL_VETO\n")
    for line in (O.VETO_PAGE, "side channels", "inferred or guessed state", "brittle", "never rule on correctness or fit",
                 "does it cut a feature instead of supporting it on first-class facts?",
                 "A cut fails like a side channel, and so does a side channel kept to save a feature",
                 "`pass` or `fail`", "names the mechanism and where it sits",
                 "the feature it touches, and the first-class route that keeps it or `no clean fit`",
                 "SkyView: none recorded; this quick program's job [ap:JOBJOB] stands in",
                 "Program: [ap:ROOTAA] · quick · The composer",
                 "From the Conductor: Database Design [ap:SPEC02] rev 6; author session cc-author1"):
        assert line in prompt, line
    for absent in ("Digest:", "Hot list:", "cleared", "oc.sh optimizer done", "grill"):
        assert absent not in prompt, absent
    assert len(prompt.splitlines()) <= 12                                   # a few lines; the page carries the rest
    assert O.load_state("[ap:ROOTAA]") == before                            # no clock or Tower state touched
    assert "Veto seat started:" in out
    assert "keeps each feature on the route the `fail` names (never deleting the feature" in out
    assert "oc_seat.sh wait cc-12345678-1234-1234-1234-123456789abc --max 3000" in out


def test_a_veto_start_falls_back_to_opus_xhigh_when_neons_gate_is_closed_and_never_lower(veto_env, monkeypatch, capsys):
    import oc_seat_posture as P
    monkeypatch.setattr(P, "neon_gate_closed", lambda: "Neon start gate closed (drain)")
    assert O.cmd_start("[ap:ROOTAA]", mode="veto", note="[ap:SPEC02] rev 6") == 0
    out = capsys.readouterr().out
    assert veto_env["agent"] == "quick-opus55-xhigh" and veto_env["row"] == O.VETO_ROW
    assert "neon-xhigh (Neon start gate closed (drain))" in out and "side_channel_veto" in out
    veto_env.clear()
    monkeypatch.setattr(P, "read_bands", lambda: ({"chatgpt": "cold", "claude": "wall", "neon": "cold"},
                                                  "22:00 UTC", None))
    assert O.cmd_start("[ap:ROOTAA]", mode="veto", note="[ap:SPEC02] rev 6") == 3      # never Sol, never cheaper
    assert "content" not in veto_env and "agent" not in veto_env


def test_a_veto_start_honours_its_own_seat_ladder_page_and_an_explicit_agent(veto_env, monkeypatch, capsys):
    import oc_seat_posture as P
    monkeypatch.setattr(P, "read_ladders", lambda: ({**LADDERS, "side_channel_veto": {"preferred": ["opus55-xhigh"]}},
                                                    "[ap:UM3CSW]"))
    assert O.cmd_start("[ap:ROOTAA]", mode="veto", note="[ap:SPEC02] rev 6") == 0
    assert veto_env["agent"] == "quick-opus55-xhigh"
    veto_env.clear()
    assert O.cmd_start("[ap:ROOTAA]", mode="veto", note="[ap:SPEC02] rev 6", agent="opus55-max") == 0
    assert veto_env["agent"] == "quick-opus55-max" and veto_env["row"] == O.VETO_ROW
    capsys.readouterr()


def test_a_veto_start_needs_the_draft_named_in_its_note_and_its_dry_run_writes_nothing(veto_env, state, capsys):
    assert O.main(["start", "ROOTAA", "--mode", "veto"]) == 2
    assert "--note-file" in capsys.readouterr().out and "content" not in veto_env
    assert O.cmd_start("[ap:ROOTAA]", mode="veto", note="  \n") == 2 and "content" not in veto_env
    capsys.readouterr()
    assert O.cmd_start("[ap:ROOTAA]", mode="veto", note="[ap:SPEC02] rev 6", dry_run=True) == 0
    out = capsys.readouterr().out
    assert "socket (not written): ⚡ QUICK · SIDE-CHANNEL VETO · 08:00 UTC · quick-neon-xhigh" in out
    assert "│ session_role: SIDE_CHANNEL_VETO" in out
    assert f"--agent quick-neon-xhigh --socket [ap:‹socket›] --program [ap:ROOTAA] --row {O.VETO_ROW}" in out
    assert "content" not in veto_env and "agent" not in veto_env
    assert not (state / "programs" / "ROOTAA.json").exists()


def test_the_veto_prompt_names_the_skyview_from_the_engine_record_and_never_guesses_one():
    full = {**RECORDS, "name": "[ap:ROOTAA] PROGRAM · The composer", "quick": False, "plan": "[ap:STATES]"}

    def veto(records):
        return O.compose_prompt(program="[ap:ROOTAA]", records=records, closed=set(), note="[ap:SPEC02]", mode="veto")
    assert "SkyView: [ap:SKYVW1] (the program's engine record): read it in full before you rule" in veto(
        {**full, "skyview": "[ap:SKYVW1]", "skyview_known": True})
    assert "SkyView: none recorded in the engine: ask the Conductor" in veto({**full, "skyview": None,
                                                                          "skyview_known": True})
    unread = veto({**full, "skyview": None, "skyview_known": False})
    assert "SkyView: unknown: the engine's program record could not be read; ask the Conductor" in unread
    assert "[ap:STATES] stands in" not in unread


def test_the_veto_row_is_its_own_registered_identity_never_a_clock_pass_or_a_tower():
    import oc_stamp
    from engine.meta import rules
    assert oc_stamp.ROWS["ANALYST.veto"] == "side-channel veto"
    assert oc_stamp.role_row("SIDE_CHANNEL_VETO") == "ANALYST.veto"
    assert oc_stamp.telemetry_role("ANALYST.veto") == "SIDE-CHANNEL VETO"
    assert oc_stamp.reply_to_program("ANALYST.veto") is False
    member = {"id": "ses_veto", "created": NOW, "phase": "running", "state": "open",
              "facts": {"metadata": {"row": "ANALYST.veto"}}, "role": "ANALYST.veto"}
    projected = rules.clock_passes([member], coverage="complete")
    assert projected["passes"] == [] and projected["excluded_towers"] == []


# ------------------------------------------------------------------------------ warm resume: Tower and veto seat

TOWER_SID = "ses_d904956b2ffemG8mZQeJ7HmwOh"


@pytest.fixture
def resume_env(start_env, monkeypatch):
    """start_env plus a recorded oc_seat.sh resume call (its exit code set per test)."""
    seen = start_env
    seen["resume_code"] = 0

    def fake_resume(session, socket, *, row):
        seen.update(resumed=session, resume_socket=socket, resume_row=row)
        return seen["resume_code"], "✉️ follow-up sent"
    monkeypatch.setattr(O, "resume_seat", fake_resume)
    return seen


def test_a_warm_tower_resume_carries_the_architecture_paragraph_and_the_skyview_line_from_code(
        resume_env, state, monkeypatch, capsys):
    full = {**RECORDS, "name": "[ap:ROOTAA] PROGRAM · The composer", "quick": False, "plan": "[ap:STATES]",
            "skyview": "[ap:SKYVW1]", "skyview_known": True}
    monkeypatch.setattr(O, "program_records", lambda p: dict(full))
    O.save_state("[ap:ROOTAA]", {"tower_history": ["ses_other", TOWER_SID]})
    note = state / "rev.txt"
    note.write_text("Revalidate rev 6 of [ap:SPEC02]: §3.2 changed; author session cc-author1\n")
    assert O.main(["resume", "ROOTAA", "--session", TOWER_SID, "--mode", "tower", "--note-file", str(note)]) == 0
    out = capsys.readouterr().out
    prompt = resume_env["content"]
    assert prompt == O.compose_prompt(program="[ap:ROOTAA]", records=full, allocator=facts(units=[])["allocator"],
                                      closed={"chatgpt"}, note=note.read_text(), mode="tower")   # the one composer
    for line in ("**🏛️ Your primary purpose is correct architecture: your absolute first priority, with no exceptions**",
                 "SkyView: [ap:SKYVW1] (the program's engine record): read it in full before your first round",
                 "From the Conductor: Revalidate rev 6 of [ap:SPEC02]"):
        assert line in prompt, line
    assert resume_env["name"].startswith("⚡ QUICK · THE TOWER · WALL-CLOCK OPTIMIZER · ")
    assert resume_env["resumed"] == TOWER_SID and resume_env["resume_socket"] == "[ap:SOCKET]"
    assert resume_env["resume_row"] == O.TOWER_ROW and "agent" not in resume_env       # no fresh seat started
    assert O.load_state("[ap:ROOTAA]")["tower_history"][:2] == [TOWER_SID, "ses_other"]
    assert f"oc_seat.sh wait {TOWER_SID} --max 3000" in out and "resumed" in out


def test_a_warm_veto_resume_uses_its_own_prompt_and_row_and_needs_the_draft(resume_env, state, capsys):
    before = O.load_state("[ap:ROOTAA]")
    assert O.cmd_resume("[ap:ROOTAA]", TOWER_SID, mode="veto") == 2
    assert "content" not in resume_env and "resumed" not in resume_env
    assert O.cmd_resume("[ap:ROOTAA]", TOWER_SID, mode="veto", note="[ap:SPEC02] rev 7, answering fail 1") == 0
    assert resume_env["content"].startswith("session_role: SIDE_CHANNEL_VETO\n")
    assert "SkyView: none recorded; this quick program's job [ap:JOBJOB] stands in" in resume_env["content"]
    assert resume_env["name"].startswith("⚡ QUICK · SIDE-CHANNEL VETO · ")
    assert resume_env["resume_row"] == O.VETO_ROW
    assert O.load_state("[ap:ROOTAA]") == before                                    # no optimizer state written
    capsys.readouterr()


def test_resume_refuses_a_clock_pass_and_a_malformed_session_and_reports_a_full_context(resume_env, capsys):
    assert O.cmd_resume("[ap:ROOTAA]", TOWER_SID, mode="clock") == 2
    assert O.cmd_resume("[ap:ROOTAA]", "not-a-session", mode="tower") == 2
    assert "content" not in resume_env and "resumed" not in resume_env
    capsys.readouterr()
    resume_env["resume_code"] = 3
    assert O.cmd_resume("[ap:ROOTAA]", TOWER_SID, mode="tower", note="rev 7") == 3
    out = capsys.readouterr().out
    assert "context is full" in out and "optimizer start" in out
    resume_env["resume_code"] = 1
    assert O.cmd_resume("[ap:ROOTAA]", TOWER_SID, mode="tower", note="rev 7") == 1


def test_a_resume_dry_run_writes_and_sends_nothing(resume_env, state, capsys):
    assert O.cmd_resume("[ap:ROOTAA]", TOWER_SID, mode="tower", note="rev 7", dry_run=True) == 0
    out = capsys.readouterr().out
    assert "│ session_role: WALLCLOCK_OPTIMIZER" in out
    assert f"resume {TOWER_SID} --socket [ap:‹socket›] --row {O.TOWER_ROW} --no-wait" in out
    assert "content" not in resume_env and "resumed" not in resume_env
    assert not (state / "programs" / "ROOTAA.json").exists()


def test_resume_seat_runs_oc_seat_resume_with_the_send_stamp_row(monkeypatch):
    from types import SimpleNamespace
    seen = []
    monkeypatch.setattr(O.subprocess, "run", lambda cmd, **_k: seen.append(cmd) or SimpleNamespace(
        returncode=0, stdout="sent\n", stderr=""))
    assert O.resume_seat(TOWER_SID, "[ap:SOCKET]", row=O.TOWER_ROW) == (0, "sent\n")
    assert seen[0][2:] == ["resume", TOWER_SID, "--socket", "[ap:SOCKET]", "--row", O.TOWER_ROW, "--no-wait"]


# ------------------------------------------------------------------------------ C01JB2 & backfill-state

def test_no_optimizer_scheduling_hook_in_seat_and_no_runtime_dispatch_import():
    source = Path(O.__file__).read_text(encoding="utf-8")
    for forbidden in ("import oc_launch", "import oc_relay", "import oc_agy", "import oc_backend",
                      "import oc_meta", "from oc_meta import"):
        assert forbidden not in source, forbidden
    # the optimizer never writes into or schedules from oc_seat: the seat is started through its CLI only
    seat = (Path(O.__file__).parent / "oc_seat.py").read_text(encoding="utf-8")
    assert "oc_optimizer" not in seat and "optimizer start" not in seat
    assert "oc_seat.sh" in source and "start_seat(" in source


def test_the_hot_list_header_typed_next_check():
    good = {"schema": "wallclock-hotlist/1", "pass": "ses_p", "window": {"until": "2026-12-08T11:07:32Z"},
            "next_check": "2026-12-08T13:14:00Z"}
    assert O._next_check(good) == {"next": O.parse_time("2026-12-08T13:14:00Z", 0.0), "none": False, "why": None}
    none = {**good, "next_check": "NONE", "reason": "nothing left"}
    assert O._next_check(none) == {"next": None, "none": True, "why": "nothing left"}
    for odd in (None, "3h", "soon", 0):
        assert O._next_check({**good, "next_check": odd}) == {"next": None, "none": False, "why": None}
    assert O._next_check({**good, "next_check": 1_800_000_000})["next"] == 1_800_000_000.0
    assert O._hot_done({**good, "pass": "ses_other"}, {"ses_p"}, "[ap:HOT]") is None
    assert O._hot_done(good, {"ses_p"}, "[ap:HOT]") == {
        "at": O.parse_time("2026-12-08T11:07:32Z", 0.0), "session": "ses_p", "hot_list": "[ap:HOT]",
        "assessed_work_ids": None, "assessed_coverage": "unknown", "next": O.parse_time("2026-12-08T13:14:00Z", 0.0),
        "none": False, "why": None}


def test_backfill_state_is_idempotent_and_writes_typed_none(state, monkeypatch):
    prog = "[ap:ROOTAA]"
    p = pass_row("ses_clock", NOW - 6 * HOUR, ended=NOW - 5 * HOUR)
    clock = clock_of(p)
    clock["excluded_towers"] = ["ses_t1", "ses_t2"]
    monkeypatch.setattr(O, "program_facts", lambda program: facts(units=[unit("ses_w", "m1", NOW - 7 * HOUR)],
                                                                  clock=clock))
    monkeypatch.setattr(O, "program_records", lambda program: {"hot_list": {"handle": "[ap:I9MNXC]"}})
    header = f"""```yaml
schema: wallclock-hotlist/1
pass: "ses_clock"
window: {{since: "{O._iso(NOW - 6 * HOUR)}", until: "{O._iso(NOW - 5 * HOUR)}"}}
next_check: "none"
reason: "nothing further"
```"""
    monkeypatch.setattr(O, "hot_list_note", lambda handle: header)
    dry = O.backfill_state(dry_run=True, programs=[prog])
    assert dry["programs"][0]["action"] == "would write" and not O.state_file(prog).exists()
    first = O.backfill_state(dry_run=False, programs=[prog])
    assert first["programs"][0]["action"] == "written" and first["programs"][0]["towers"] == 2
    st = O.load_state(prog)
    assert st["schema"] == O.STATE_SCHEMA and st["tower_history"] == ["ses_t1", "ses_t2"]
    d = st["last_done"]
    assert (d["next"], d["none"], d["why"]) == (None, True, "nothing further")
    assert d["at"] == NOW - 5 * HOUR and d["session"] == "ses_clock" and d["hot_list"] == "[ap:I9MNXC]"
    assert d["assessed_work_ids"] is None and d["assessed_coverage"] == "unknown"
    again = O.backfill_state(dry_run=False, programs=[prog])
    assert again["programs"][0]["action"] == "skipped" and "already present" in again["programs"][0]["why"]


def test_backfill_matches_only_a_real_clock_pass_and_seeds_a_running_start(state, monkeypatch):
    prog = "[ap:ROOTAA]"
    running = pass_row("ses_run", NOW - 600, state="open", phase="running")
    clock = clock_of(running)
    monkeypatch.setattr(O, "program_facts", lambda program: facts(units=[], clock=clock))
    monkeypatch.setattr(O, "program_records", lambda program: {"hot_list": {"handle": "[ap:HOT]"}})
    monkeypatch.setattr(O, "hot_list_note", lambda handle: """```yaml
schema: wallclock-hotlist/1
pass: "ses_not_a_clock_pass"
next_check: "none"
```""")
    O.backfill_state(dry_run=False, programs=[prog])
    st = O.load_state(prog)
    assert st["last_start"]["session"] == "ses_run" and st["last_start"]["assessed_coverage"] == "unknown"
    assert st["last_done"] is None            # the hot list's pass is not a clock pass: nothing invented


def test_c01jb2_real_clock_last_none_and_tower_isolation_then_rearm(state, monkeypatch):
    prog = "[ap:ROOTAA]"
    p = pass_row("ses_clock", NOW - 6 * HOUR, ended=NOW - 5 * HOUR)
    clock = clock_of(p)
    clock["excluded_towers"] = ["ses_tower_old"]
    u1 = unit("ses_w", "m1", NOW - 7 * HOUR)
    monkeypatch.setattr(O, "program_facts", lambda program: facts(units=[u1], clock=clock))
    monkeypatch.setattr(O, "program_records", lambda program: {"hot_list": {"handle": "[ap:I9MNXC]"}})
    monkeypatch.setattr(O, "hot_list_note", lambda handle: f"""```yaml
schema: wallclock-hotlist/1
pass: "ses_clock"
window: {{until: "{O._iso(NOW - 5 * HOUR)}"}}
next_check: "none"
reason: "nothing further"
```""")
    O.backfill_state(dry_run=False, programs=[prog])
    st = O.load_state(prog)
    timing = O.pass_timing(st, O.program_facts(prog), NOW)
    assert timing["last"]["session"] == "ses_clock" and timing["last"]["ended"] == NOW - 5 * HOUR
    assert (timing["state"], timing["due_at"]) == ("none", None)
    assert "nothing uncovered" in timing["why"]
    # a later pre-cutover and a new ANALYST.tower flight never shift last or the schedule
    clock2 = {**clock, "excluded_towers": ["ses_tower_old", "ses_tower_new"]}
    timing = O.pass_timing(st, facts(units=[u1], clock=clock2), NOW)
    assert timing["state"] == "none" and timing["last"]["session"] == "ses_clock"
    # later qualifying work re-arms through the legacy at > done.at path
    u2 = unit("ses_w", "m2", NOW - 2 * HOUR)
    timing = O.pass_timing(st, facts(units=[u1, u2], clock=clock2), NOW)
    assert (timing["state"], timing["due_at"]) == ("due", NOW)


# ------------------------------------------------------------------------------ digest · Neon background tests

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


def test_the_program_mutations_call_the_conductor_fence_first(monkeypatch, state):
    import conductor_fence
    calls = []

    def refuse(program, *, session=None, role="conductor"):
        calls.append(program)
        raise SystemExit(5)
    monkeypatch.setattr(conductor_fence, "require_conductor_hold", refuse)
    for argv in (["start", "ROOTAA", "--dry-run"],
                 ["done", "ROOTAA", "--hot-list", "HOTHOT", "--next", "3h"],
                 ["skip", "ROOTAA", "--clear"],
                 ["release", "ROOTAA", "--session", "ses_x"]):
        with pytest.raises(SystemExit) as exit_info:
            O.main(argv)
        assert exit_info.value.code == 5
    assert calls == ["[ap:ROOTAA]"] * 4
    assert not O.state_file("[ap:ROOTAA]").exists()      # refused before any state effect


def test_backfill_cli_dispatches_dry_run_apply_and_program(monkeypatch):
    seen = {}

    def fake(**kw):
        seen.clear()
        seen.update(kw)
        return 0
    monkeypatch.setattr(O, "cmd_backfill", fake)
    assert O.main(["backfill-state"]) == 0
    assert seen == {"dry_run": True, "programs": None}
    assert O.main(["backfill-state", "--apply", "--program", "ROOTAA"]) == 0
    assert seen == {"dry_run": False, "programs": ["[ap:ROOTAA]"]}
    with pytest.raises(SystemExit):
        O.main(["backfill-state", "--apply", "--dry-run"])
