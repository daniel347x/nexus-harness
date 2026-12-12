"""oc.sh posture: the family table, W1's role groups, spikes, logins, drift and the --at cut.

Offline: every database is a temporary file built through usage_db_store.connect, every clock fixed.
The fixture mirrors the replays page's F3 (Nov 18 05:00:19 UTC, the old allocator's 00:00 look)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import allocator_providers  # noqa: E402
import oc_posture as posture  # noqa: E402
import usage_db_store  # noqa: E402

M1 = 1_794_978_019.0          # 2026-11-18T05:00:19Z
HOUR = 3600.0

def queue_rows(*, quiet=False):
    """The committed queue's normalized shape, as oc_posture.read_queue_from_room builds it."""
    rows = [
        {"program": "[ap:MDQ6N8]", "queue_key": "[ap:MDQ6N8]", "rank": 1, "words": "seat allocator",
         "class": "critical", "care": "flexible", "note": None, "unlined": False, "held": False,
         "hold": None, "held_at": None, "release_kind": None, "owner_kind": None, "release_at": None,
         "blockers": [], "blocker_programs": [], "release": None},
        {"program": "[ap:ZN65YR]", "queue_key": "[ap:ZN65YR]", "rank": 2, "words": "unified archiving",
         "class": "important", "care": "open", "note": None, "unlined": False, "held": True,
         "hold": "halted for Claude quota by Dan's ruling in 301", "held_at": M1 - 3600,
         "release_kind": "resume", "owner_kind": "dan", "release_at": None, "blockers": [],
         "blocker_programs": [], "release": "resume"},
        {"program": "[ap:6MU3WV]", "queue_key": "[ap:6MU3WV]", "rank": 3, "words": "conversation view",
         "class": "important", "care": "flexible", "note": "The Manager App's owner under its code freeze.",
         "unlined": False, "held": True, "hold": "until the new allocator is live (Dan, 305)",
         "held_at": M1 - 3600, "release_kind": "resume", "owner_kind": "dan", "release": None,
         "release_at": None, "blockers": [], "blocker_programs": [], "release": "resume"},
    ]
    if quiet:
        rows = [row for row in rows if row["program"] != "[ap:6MU3WV]"]
        rows.append({"program": "[ap:QUIET1]", "queue_key": "[ap:QUIET1]", "rank": 3, "words": "quiet one",
                     "class": "important", "care": "flexible", "note": None, "unlined": False, "held": False,
                     "hold": None, "held_at": None, "release_kind": None, "owner_kind": None,
                     "release_at": None, "blockers": [], "blocker_programs": [], "release": None})
        rows.append({"program": "[ap:6MU3WV]", "queue_key": "[ap:6MU3WV]", "rank": 4,
                     "words": "conversation view", "class": "important", "care": "flexible",
                     "note": "The Manager App's owner under its code freeze.", "unlined": False, "held": True,
                     "hold": "until the new allocator is live (Dan, 305)", "held_at": M1 - 3600,
                     "release_kind": "resume", "owner_kind": "dan", "release_at": None, "blockers": [],
                     "blocker_programs": [], "release": "resume"})
    return rows


def overlay(spikes=(), **kwargs):
    """The committed queue the posture reads: its entries and its typed spikes."""
    return {"entries": queue_rows(**kwargs), "spikes": list(spikes), "warnings": []}


def spike(**values):
    """One typed spike row: starts_at and release_by in epoch seconds, its programs and its covered families."""
    row = {"spike_id": values.pop("spike_id", "spike-1"), "starts_at": None, "release_by": None,
           "pace": .5, "programs": [], "families": [], "state": "pending", "note": values.pop("why", None)}
    row.update(values)
    row["for"] = list(row["programs"])
    row["from"] = posture.iso(row["starts_at"])
    row["on"] = list(row["families"])
    return row


@pytest.fixture(autouse=True)
def state_dir(tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setattr(posture, "STATE_DIR", state)
    monkeypatch.setenv("OC_SUBSCRIPTIONS", str(tmp_path / "absent-subscriptions.json"))
    monkeypatch.setattr(posture, "subscription_readings", lambda *args, **kwargs: [{
        "ok": False, "source": "estimated · offline fixture", "notes": ["Estimate; account identity unknown."],
        "error": "No local fixture records; room is unknown", "windows": [], "age_seconds": None,
        "id": "neon:host", "account": {"label": "host"}, "provider_data": {"estimated": True},
    }])
    return state


def isolated_engine(root, monkeypatch):
    """The posture command reads the seal records from the engine store: keep it off the live one, past the gate."""
    monkeypatch.setenv("OC_ENGINE_DIR", str(root / "engine"))
    from engine.store import Store
    import engine.prog as prog
    with Store.open() as store:
        prog.ensure(store)
        prog.ProgRecords(store).mark_migrated()


def seed_meter(conn, provider, account, window, points, *, resets, unit="percent", limit=100.0):
    """points: (observed_at, percent); resets: a number, or a function of observed_at (rolling)."""
    for observed, percent in points:
        anchor = resets(observed) if callable(resets) else resets
        conn.execute(
            "INSERT INTO quota_readings (id, sampled_at, observed_at, provider, account, window, unit, used,"
            " limit_value, remaining, used_percent, resets_at, age_seconds, status, source, raw)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (f"{provider}:{account}:{window}:{observed}", observed, observed, provider, account, window, unit,
             percent / 100.0 * limit, limit, limit - percent / 100.0 * limit, percent, anchor, 0, "ok", "test",
             "{}"))


def seed_session(conn, sid, root, *, role=None, agent=None, title=None, stamp=None, name=None, first=None):
    conn.execute("INSERT INTO sessions (id, program_root, seat_role, agent, title, stamp_row, first_call)"
                 " VALUES (?,?,?,?,?,?,?)", (sid, root, role, agent, title, stamp, first))
    if name and root.startswith("[ap:"):
        conn.execute("INSERT OR IGNORE INTO programs (id, name, kind) VALUES (?,?,?)", (root, name, "program"))


def seed_calls(conn, sid, provider, account, calls):
    for index, (stamp, usd) in enumerate(calls):
        conn.execute("INSERT INTO calls (id, session_id, timestamp, provider, billing_account, api_proxy_usd)"
                     " VALUES (?,?,?,?,?,?)", (f"{sid}:{stamp}:{index}", sid, stamp, provider, account, usd))


def spread(start, end, total, count=10):
    step = (end - start) / (count - 1)
    return [(start + step * i, total / count) for i in range(count)]


def f3_ledger(path):
    """F3: ChatGPT personal 82 → 90% over six hours (work unstarted); Claude third 82 → 86, personal
    57 → 58, work 24. The seat allocator's Astra findings audit (stamped AUDIT_IMPL.findings, seat
    role only 'quick worker') landed 92 minutes before; its Sol Fast repair leg is still calling."""
    conn = usage_db_store.connect(Path(path))
    six = M1 - 6 * HOUR
    seed_meter(conn, "chatgpt", "personal", "weekly",
               [(six + 2700 * k, 82.0 + k) for k in range(9)], resets=M1 + 97.5 * HOUR)
    seed_meter(conn, "chatgpt", "personal", "weekly", [(M1 + 2 * HOUR, 99.0)], resets=M1 + 97.5 * HOUR)
    seed_meter(conn, "chatgpt", "work", "weekly", [(six + 1800 * k, 0.0) for k in range(13)],
               resets=lambda observed: observed + 168 * HOUR)
    seed_meter(conn, "claude", "third", "weekly", [(six + 5400 * k, 82.0 + k) for k in range(5)],
               resets=M1 + 98 * HOUR)
    seed_meter(conn, "claude", "personal", "weekly", [(six, 57.0), (M1 - HOUR * 3, 58.0), (M1, 58.0)],
               resets=M1 + 112 * HOUR)
    seed_meter(conn, "claude", "work", "weekly", [(six, 24.0), (M1, 24.0)], resets=M1 + 131 * HOUR)
    seed_session(conn, "ses_astra", "[ap:MDQ6N8]", role="quick worker", agent="quick-astra-max",
                 stamp="AUDIT_IMPL.findings", name="PROGRAM · Seat allocator", first=six)
    seed_session(conn, "ses_sol", "[ap:MDQ6N8]", role="quick worker", agent="quick-sol61-fast-xhigh",
                 stamp="IMPL.repair_chain", first=six + HOUR)
    seed_session(conn, "cc-cond", "[ap:MDQ6N8]", role="Conductor", agent="conductor", stamp="CONDUCTOR",
                 first=six)
    seed_session(conn, "cc-mgr", "manager:cc-mgr", role="Manager", agent="manager", first=six - HOUR)
    seed_calls(conn, "ses_astra", "openai", "personal", spread(six + 600, M1 - 92 * 60, 101.0))
    seed_calls(conn, "ses_astra", "openai", "personal", [(M1 + 600, 500.0)])          # after the moment
    seed_calls(conn, "ses_sol", "openai", "personal", spread(six + HOUR, M1 - 20, 52.0))
    seed_calls(conn, "cc-cond", "anthropic", "third", spread(six + 300, M1 - 60, 40.0))
    seed_calls(conn, "cc-mgr", "anthropic", "third", spread(six + 300, M1 - 900, 20.0))
    conn.commit()
    return conn


def build(conn, queue=None, *, now=M1, replay=True, cards=None, view=None):
    return posture.build_posture(conn, now=now, replay=replay, queue=queue if queue is not None else overlay(),
                                 queue_source="test", queue_error=None, view=view, view_error=None, cards=cards)


def family(report, name):
    return next(f for f in report["families"] if f["family"] == name)


def program(report, handle):
    return next(p for p in report["programs"] if p["program"] == handle)


def test_native_family_is_visible_without_fabricated_quota(tmp_path):
    conn = f3_ledger(tmp_path / "native.db")
    try:
        report = build(conn, replay=False, cards={})
    finally:
        conn.close()
    neon = family(report, "neon")
    assert neon["band"] is None and neon["decided_by"] is None
    assert neon["meter"] == "estimate" and neon["estimated"]
    assert all(w["stale"] for w in neon["windows"])
    text = posture.render(report)
    assert "neon unknown (estimated)" in text
    assert "No local fixture records; room is unknown" in text


@pytest.mark.parametrize("points, expected", [(0.1, "cold"), (0.5, "on line"), (20, "hot"), (95, "wall")])
def test_neon_estimate_uses_the_existing_band_math(tmp_path, monkeypatch, points, expected):
    from oc_usage_neon import parse_neon, _call
    # One hour of measured calls in a fresh assumed period: weekly burn drives the band.
    tokens = round(points / 100 * 1139 / 3 * 1_000_000)
    parsed = parse_neon([_call({
        "type": "PLANNER_RESPONSE", "source": "MODEL", "status": "DONE",
        "model": "gemini-4-neon-xhigh", "step_index": 1, "created_at": M1 - HOUR,
        "input_tokens": tokens, "cache_read_tokens": 0, "output_tokens": 0,
    }, "native-fixture")], M1)
    reading = {"ok": True, "stale": False, "age_seconds": 0, "source": "estimated · fixture",
               "id": "neon:host", "account": {"label": "host"}, **parsed}
    monkeypatch.setattr(posture, "subscription_readings", lambda *args, **kwargs: [reading])
    conn = f3_ledger(tmp_path / "estimated-native.db")
    try:
        report = build(conn, replay=False, cards={})
    finally:
        conn.close()
    neon = family(report, "neon")
    assert neon["band"] == expected and neon["estimated"]
    assert all(w["estimated"] and all(l["estimated"] for l in w["logins"]) for w in neon["windows"])
    assert f"neon {expected} (estimated)" in posture.render(report)
    # The unchanged allocator reader consumes this same machine band.
    import oc_seat_posture
    from types import SimpleNamespace
    monkeypatch.setattr(oc_seat_posture.subprocess, "run",
                        lambda *a, **kw: SimpleNamespace(returncode=0, stdout=json.dumps(report)))
    bands, _, error = oc_seat_posture.read_bands()
    assert error is None and bands["neon"] == expected


def test_historical_posture_never_reads_todays_neon_estimate(tmp_path, monkeypatch):
    monkeypatch.setattr(posture, "subscription_readings", lambda *args, **kwargs: pytest.fail("No live source during replay"))
    conn = f3_ledger(tmp_path / "replay-native.db")
    try:
        report = build(conn, replay=True)
    finally:
        conn.close()
    assert not any(row["family"] == "neon" for row in report["families"])


def test_read_view_names_only_live_busy_observations_not_aggregate_counts(monkeypatch):
    from types import SimpleNamespace
    from engine.room import Room
    def programs(**kwargs):
        return {"items": [
            {"program": "[ap:STALE1]", "status": "UNKNOWN", "turn_live": None, "active_sessions": [],
             "kind": "quick"},
            {"program": "[ap:LIVE01]", "status": "running", "turn_live": True,
             "active_sessions": ["ses_busy", "cc-waiting", "cc-starting", "cc-recovering"], "kind": "quick"}],
             "stale": ["The observation coverage is partial."]}
    def sessions(**kwargs):
        assert kwargs["running"] is True
        return {"items": [{"id": sid} for sid in ["ses_busy", "cc-waiting", "cc-starting", "cc-recovering"]]}
    monkeypatch.setattr(Room, "open", classmethod(lambda cls: SimpleNamespace(programs=programs, sessions=sessions)))
    states, error = posture.read_view()
    assert states["[ap:STALE1]"]["busy_sessions"] == []
    assert states["[ap:STALE1]"]["turn_live"] is None
    assert states["[ap:LIVE01]"]["busy_sessions"] == ["ses_busy", "cc-waiting", "cc-starting", "cc-recovering"]
    assert states["[ap:LIVE01]"]["kind"] == "quick"
    assert "partial" in error  # Partial coverage does not erase concrete observations from another source.


# --------------------------------------------------------------------------- W1: role groups

@pytest.mark.parametrize("code,role,agent,expected", [
    ("AUDIT_IMPL.findings", "quick worker", "quick-astra-max", "auditors"),
    ("IMPL.repair_chain", "quick worker", None, "doing"),
    ("IMPL.primary", None, None, "doing"),
    ("PROMPT_AUTHOR", "prompt author", None, "authors"),
    ("PREPASS.base", "pre-pass / base", None, "authors"),
    ("CONDUCTOR", "Conductor", "conductor", "conductor"),
    ("PROSE.prose", "prose worker", None, "other"),
    ("RESEARCH.evaluate", "quick worker", None, "other"),
    # Meta's one table (rules.ROLE_GROUPS, spec [ap:VXED27] §5 role): a spec author writes, as a prompt author does;
    # posture's own prefix list lacked the family and read it as other (Leg 3's triage, its old bug).
    ("SPEC_AUTHOR.write", "spec author", "quick-opus55-max", "authors"),
    (None, "adjudicator", "opus55-max", "auditors"),
    (None, "quick worker", "quick-opus55-max", "doing"),
    (None, "prompt author", None, "authors"),
    (None, None, "conductor", "conductor"),
    (None, None, None, "other"),
    # A session with no row: Meta's one derived reading (rules.role_reading, ruling [ap:72T3YU] item 3), where
    # posture's own words read a Manager, a spec or series author as other, and the ledger's "unknown" as a word held.
    (None, "Manager", "manager", "manager"),
    (None, "spec author", "quick-opus55-max", "authors"),
    (None, "series author", None, "authors"),
    (None, "unknown", "conductor", "conductor"),
    (None, "not a role", "conductor", "other"),
])
def test_role_groups_read_the_session_code_before_its_seat_role(code, role, agent, expected):
    assert posture.role_group(code, role, agent) == expected


def test_w1_a_quick_worker_stamped_as_a_findings_audit_lands_in_auditors(tmp_path):
    """Check 7's W1 half: the Astra findings audit (seat role only 'quick worker') is an auditor, landed."""
    report = build(f3_ledger(tmp_path / "usage.sqlite"))
    chatgpt = program(report, "[ap:MDQ6N8]")["spend"]["families"]["chatgpt"]
    assert chatgpt["groups"]["auditors"]["points"] == pytest.approx(5.3, abs=0.15)
    assert chatgpt["groups"]["auditors"]["landed"] is True
    assert chatgpt["groups"]["doing"]["landed"] is False
    assert chatgpt["points"] == pytest.approx(8.0, abs=0.1)


# --------------------------------------------------------------------------- check 7: F3 replay

def test_f3_replay_claude_on_line_chatgpt_hot_and_chatgpt_to_work_before_95(tmp_path):
    report = build(f3_ledger(tmp_path / "usage.sqlite"))
    claude, chatgpt = family(report, "claude"), family(report, "chatgpt")
    assert claude["band"] == "on line"
    assert chatgpt["band"] == "hot"
    weekly = claude["windows"][0]
    assert weekly["line"] == pytest.approx(0.96, abs=0.01)
    assert weekly["line_after_buffer"] == pytest.approx(0.96 - 10 / 24, abs=0.01)
    assert weekly["programs_burn_h6"] == pytest.approx(weekly["burn_h6"] * 40 / 60, abs=0.01)
    personal = next(l for l in chatgpt["windows"][0]["logins"] if l["account"] == "personal")
    assert personal["used"] == 90.0          # the 99% reading after the moment is never read
    assert personal["burn_h6"] == pytest.approx(8 / 6, abs=0.01)
    proposal = next(p for p in report["logins"] if p["family"] == "chatgpt")
    assert proposal["selected"] == "personal" and proposal["to"] == "work"
    assert posture.parse_moment(proposal["switch_by"]) < M1 + 4 * HOUR
    assert next(p for p in report["logins"] if p["family"] == "claude")["selected"] == "third"


def test_the_cut_leaves_out_calls_after_the_moment(tmp_path):
    report = build(f3_ledger(tmp_path / "usage.sqlite"))
    usd = program(report, "[ap:MDQ6N8]")["spend"]["families"]["chatgpt"]["usd"]
    assert usd == pytest.approx(153.0, abs=0.01)


def test_new_deepseek_pools_keep_separate_families_without_inventing_missing_ledger_samples(tmp_path):
    conn = usage_db_store.connect(tmp_path / "usage.sqlite")
    seed_meter(conn, "ollama", "main", "monthly", [(M1 - 6 * HOUR, 10.0), (M1, 12.0)],
               resets=M1 + 600 * HOUR, unit="usd", limit=300.0)
    for provider, usd in (("ollama-cloud", 2.0), ("commandcode", 3.0), ("opendesign", 4.0)):
        sid = "ses_" + provider
        seed_session(conn, sid, "[ap:NEWONE]", role="quick worker", stamp="IMPL.primary",
                     name="PROGRAM · New pools", first=M1 - HOUR)
        seed_calls(conn, sid, provider, "main", [(M1 - 60, usd)])
    conn.commit()
    report = build(conn)
    assert {f["family"] for f in report["families"]} == {"ollama"}
    monthly = family(report, "ollama")["windows"][0]
    assert monthly["window"] == "monthly"
    assert monthly["logins"][0]["used"] == 12.0
    pools = program(report, "[ap:NEWONE]")["spend"]["families"]
    assert {f: row["usd"] for f, row in pools.items()} == {"ollama": 2.0, "cmdcode": 3.0, "opendesign": 4.0}
    assert pools["cmdcode"]["points"] is None and pools["opendesign"]["points"] is None
    assert allocator_providers.peak_families() == {"glm", "go"}  # the existing peak policy is unchanged
    conn.close()


def test_a_configured_command_code_reader_retires_the_retained_ledger_estimate(tmp_path, monkeypatch):
    import oc_subscriptions as subs
    conn = usage_db_store.connect(tmp_path / "usage.sqlite")
    seed_meter(conn, "ledger", "commandcode", "monthly", [(M1 - HOUR, 6.0), (M1, 6.2)], resets=M1 + 600 * HOUR)
    conn.execute("UPDATE quota_readings SET raw=? WHERE provider='ledger'",
                 (json.dumps({"provider_data": {"opencode_providers": ["commandcode"]}}),))
    seed_meter(conn, "commandcode", "main", "monthly", [(M1 - HOUR, 43.0), (M1, 44.5)],
               resets=M1 + 312 * HOUR, unit="credits", limit=70.0)
    conn.commit()
    # With no reader enrolled the retained estimate is still the family's month, beside any real reading.
    logins, _ = posture.read_logins(conn, M1, None, 95.0)
    assert sorted((login["provider"], login["window"]) for login in logins) == [
        ("commandcode", "monthly"), ("ledger", "monthly")]
    registry = tmp_path / "subscriptions.json"
    registry.write_text(json.dumps({"schemaVersion": 1, "accounts": [
        {"provider": "commandcode", "label": "main", "plan": "GOAT",
         "credentials": [{"kind": "opencode", "integration": "commandcode", "id": None}]}]}))
    monkeypatch.setenv(subs.REGISTRY_ENV, str(registry))
    logins, _ = posture.read_logins(conn, M1, None, 95.0)
    assert [(login["family"], login["provider"], login["used"], login["estimated"]) for login in logins] == [
        ("cmdcode", "commandcode", 44.5, False)]
    conn.close()


@pytest.mark.parametrize("provider,window", [
    ("ollama", "monthly"), ("grok", "weekly"), ("kimi", "monthly"), ("zai", "weekly"),
    ("claude", "weekly"), ("chatgpt", "weekly"),
])
@pytest.mark.parametrize("age,status", [
    (posture.STALE_AFTER + 1, "ok"), (60, "stale"), (60, "auth_needed"),
])
def test_stale_meters_are_unknown_for_every_family(tmp_path, provider, window, age, status):
    conn = usage_db_store.connect(tmp_path / "usage.sqlite")
    seed_meter(conn, provider, "old", window, [(M1 - age - HOUR, 10), (M1 - age, 20)],
               resets=M1 + 100 * HOUR)
    conn.execute("UPDATE quota_readings SET status=?", (status,))
    conn.commit()
    result = build(conn)
    [row] = result["families"]
    [kind] = row["windows"]
    [login] = kind["logins"]
    assert row["band"] is None and row["decided_by"] is None
    assert kind["stale"] and kind["line"] is None and kind["ratio"] is None
    assert kind["burn_h1"] is None and kind["burn_h6"] is None
    assert login["stale"] and login["age_minutes"] == pytest.approx(age / 60)
    assert all(login[key] is None for key in ("used", "line", "lowered_line", "burn_h1", "burn_h6", "span_h6", "state"))
    assert not login["refilled"]
    assert f"→ {row['family']} unknown" in posture.render(result)
    conn.close()


def test_a_meter_without_a_source_clock_is_unknown_not_room(tmp_path, monkeypatch):
    conn = usage_db_store.connect(tmp_path / "usage.sqlite")
    monkeypatch.setattr(posture.quota, "pace_report", lambda *a, **kw: [
        {"provider": "ollama", "account": "main", "window": "monthly", "status": "ok",
         "used_percent": 20, "resets_at": M1 + 100 * HOUR,
         "pace": {"state": "cold", "burn_per_hour": {"h6": {"rate": 0, "measured_over_hours": 6}}}},
    ])
    [row] = build(conn)["families"]
    [login] = row["windows"][0]["logins"]
    assert row["band"] is None and login["stale"] and login["age_minutes"] is None
    assert login["used"] is None and login["line"] is None and login["burn_h6"] is None
    conn.close()


@pytest.mark.parametrize("age,expected", [(posture.STALE_AFTER, "cold"), (posture.STALE_AFTER + 1, None)])
def test_meter_freshness_uses_the_existing_fifteen_minute_boundary(tmp_path, age, expected):
    conn = usage_db_store.connect(tmp_path / "usage.sqlite")
    seed_meter(conn, "ollama", "main", "monthly", [(M1 - age, 20)], resets=M1 + 100 * HOUR)
    conn.commit()
    assert family(build(conn), "ollama")["band"] == expected
    conn.close()


def test_a_stale_low_login_cannot_dilute_a_fresh_login_or_supply_burn_or_peak():
    logins = wo1_logins("glm", "weekly", (("default", 10, 50), ("main", 55, 1)))
    logins[0].update(stale=True, peak_now=True)
    [row] = posture.family_table(logins, {}, aim=95, buffer_a_day=10)
    [kind] = row["windows"]
    assert row["band"] == "on line"
    assert kind["line"] == kind["burn_h1"] == kind["burn_h6"] == kind["ratio"] == 1
    assert not kind["stale"] and not kind["peak_now"]
    assert len(kind["logins"]) == 2  # Keep the stale source and its age visible, not its invented room.
    logins[1]["used"] = 94
    assert posture.family_table(logins, {}, aim=95, buffer_a_day=10)[0]["band"] == "wall"
    logins[1]["stale"] = True
    [unknown] = posture.family_table(logins, {}, aim=95, buffer_a_day=10)
    assert unknown["band"] is None and unknown["windows"][0]["ratio"] is None


def test_a_stale_wall_window_does_not_override_another_fresh_window():
    logins = wo1_logins("glm", "5h", (("old", 100, 0),), hours_left=2, period=5)
    logins[0]["stale"] = True
    logins += wo1_logins("glm", "weekly", (("main", 20, 0),))
    [row] = posture.family_table(logins, {}, aim=95, buffer_a_day=10)
    assert row["band"] == "cold" and row["decided_by"] == "weekly"
    assert next(kind for kind in row["windows"] if kind["window"] == "5h")["band"] is None


@pytest.mark.parametrize("family_name", ["claude", "chatgpt"])
def test_login_proposals_do_not_turn_stale_usage_into_room_or_switch_advice(family_name):
    logins = [{"family": family_name, "account": name, "window": "weekly", "used": used,
               "hours_left": hours, "burn_h6": burn, "stale": stale}
              for name, used, hours, burn, stale in (("selected", 94, 40, 2, False), ("old", 5, 10, 0, True))]
    selected = {family_name: {"account": "selected"}}
    [proposal] = posture.propose_logins(logins, selected, now=M1, aim=95, next_wake_h=1)
    assert proposal["proposal"] == "stay" and proposal["to"] is None
    logins[0].update(stale=True, used=None, burn_h6=None)
    logins[1]["stale"] = False
    [proposal] = posture.propose_logins(logins, selected, now=M1, aim=95, next_wake_h=1)
    assert proposal["proposal"] == "stay" and proposal["to"] is None and "quota unknown" in proposal["why"]
    selected[family_name]["account"] = None
    logins[1]["stale"] = True
    [proposal] = posture.propose_logins(logins, selected, now=M1, aim=95, next_wake_h=1)
    assert proposal["proposal"] == "stay" and proposal["to"] is None


def test_claude_hot_when_programs_burn_past_the_line_less_the_buffer():
    """Check 7's F2 half at the table: line 1.7 (1.2 after the buffer), programs burning about 2.7."""
    logins = [{"family": "claude", "window": "weekly", "account": a, "used": u, "line": l, "lowered_line": l,
               "burn_h1": b1, "burn_h6": b6, "stale": False, "peak_now": False}
              for a, u, l, b1, b6 in (("personal", 21.0, 0.53, 0.0, 0.0), ("third", 23.0, 0.58, 4.75, 2.8),
                                      ("work", 8.0, 0.55, 0.0, 0.17))]
    table = posture.family_table(logins, {"claude_program_share_h6": 0.9, "claude_program_share_h1": 0.9},
                                 aim=95.0, buffer_a_day=10.0)
    weekly = table[0]["windows"][0]
    assert table[0]["band"] == "hot"
    assert weekly["ratio"] == pytest.approx(2.97 * 0.9 / (1.66 - 10 / 24), abs=0.05)


def test_a_wall_when_every_login_is_within_three_points_of_95():
    logins = [{"family": "chatgpt", "window": "weekly", "account": a, "used": u, "line": 0.01, "lowered_line": 0.01,
               "burn_h1": 0.0, "burn_h6": 0.0, "stale": False, "peak_now": False}
              for a, u in (("personal", 93.0), ("work", 92.5))]
    assert posture.family_table(logins, {}, aim=95.0, buffer_a_day=10.0)[0]["band"] == "wall"


def wo1_logins(family, window, readings, *, hours_left=40.0, period=168.0):
    """(account, used %, 6 h burn) as read_logins gives them, each line from login_line: 0 at its limit."""
    rows = []
    for account, used, burn in readings:
        line = posture.login_line(used, hours_left, period, 95.0)[0]
        rows.append({"family": family, "window": window, "account": account, "used": used, "line": line,
                     "lowered_line": line, "burn_h1": burn, "burn_h6": burn, "stale": False, "peak_now": False})
    return rows


def by_ratio(ratio):
    return "cold" if ratio < 0.7 else "on line" if ratio <= 1.3 else "hot"


@pytest.mark.parametrize("spent,other", [("personal", "work"), ("work", "personal")])
def test_wo1_one_chatgpt_login_at_its_limit_beside_one_with_room_reads_by_its_ratio(spent, other):
    """WO-1 case 1 and its mirror: one login at 100% beside one at 20% is no wall; the ratio decides."""
    table = posture.family_table(wo1_logins("chatgpt", "weekly", ((spent, 100.0, 0.0), (other, 20.0, 1.5))),
                                 {}, aim=95.0, buffer_a_day=10.0)
    weekly = table[0]["windows"][0]
    assert weekly["line"] == pytest.approx(75.0 / 40)            # the spent login adds a line of 0
    assert table[0]["band"] == weekly["band"] == by_ratio(weekly["ratio"]) == "on line"


def test_wo1_one_claude_login_at_its_limit_beside_two_with_room_reads_by_its_ratio():
    """WO-1 case 2: work 100% with personal 58% and third 87% is no wall; the ratio decides."""
    logins = wo1_logins("claude", "weekly", (("work", 100.0, 0.0), ("personal", 58.0, 0.4), ("third", 87.0, 0.2)))
    table = posture.family_table(logins, {}, aim=95.0, buffer_a_day=10.0)
    weekly = table[0]["windows"][0]
    assert weekly["line"] == pytest.approx((37.0 + 8.0) / 40)
    assert table[0]["band"] == weekly["band"] == by_ratio(weekly["ratio"]) == "on line"


def test_wo1_a_wall_when_every_claude_login_is_at_92_or_more():
    """WO-1 case 3: each login within 3 points of 95% or at its limit."""
    logins = wo1_logins("claude", "weekly", (("work", 100.0, 0.0), ("personal", 92.0, 0.4), ("third", 94.0, 0.2)))
    assert posture.family_table(logins, {}, aim=95.0, buffer_a_day=10.0)[0]["band"] == "wall"


def test_wo1_a_one_login_glm_five_hour_window_at_its_limit_is_a_wall():
    """WO-1 case 4: a one-login window at its limit walls the family, whatever its weekly window reads."""
    logins = (wo1_logins("glm", "5h", (("main", 100.0, 0.0),), hours_left=2.0, period=5.0) +
              wo1_logins("glm", "weekly", (("main", 30.0, 0.1),)))
    table = posture.family_table(logins, {}, aim=95.0, buffer_a_day=10.0)
    assert table[0]["band"] == "wall" and table[0]["decided_by"] == "5h"


# --------------------------------------------------------------------------- check 8: spikes

def spike_queue(**values):
    return overlay(spikes=[spike(**values)])


def spike_ledger(path):
    """Two Claude logins: third resets 24 h after M1 (before the spike), work 131 h after (after it)."""
    conn = usage_db_store.connect(Path(path))
    seed_meter(conn, "claude", "third", "weekly", [(M1 - 6 * HOUR, 80.0), (M1, 83.0)], resets=M1 + 24 * HOUR)
    seed_meter(conn, "claude", "work", "weekly", [(M1 - 6 * HOUR, 24.0), (M1, 25.0)], resets=M1 + 131 * HOUR)
    seed_session(conn, "cc-ua", "[ap:ZN65YR]", role="Conductor", stamp="CONDUCTOR", name="PROGRAM · Unified")
    conn.commit()
    return conn


def test_check8_a_spike_lowers_only_windows_that_reset_after_its_start(tmp_path):
    queue = spike_queue(programs=["unified archiving"], starts_at=posture.parse_moment("2026-11-20 05:00 UTC"),
                        pace=0.3, release_by=posture.parse_moment("2026-11-21 05:00 UTC"),
                        why="Dan: a big restart in two days")
    report = build(spike_ledger(tmp_path / "usage.sqlite"), queue)
    assert report["spikes"][0]["state"] == "pending"
    logins = {l["account"]: l for l in family(report, "claude")["windows"][0]["logins"]}
    assert logins["third"]["lowered_line"] == pytest.approx(logins["third"]["line"])        # resets before from
    assert logins["work"]["lowered_line"] == pytest.approx(0.3 * logins["work"]["line"])    # resets after from
    weekly = family(report, "claude")["windows"][0]
    assert weekly["lowered_line"] == pytest.approx(logins["third"]["line"] + 0.3 * logins["work"]["line"])


def test_check8_a_spike_past_release_by_with_no_spend_reads_expired_and_goes(tmp_path):
    queue = spike_queue(programs=["unified archiving"], starts_at=posture.parse_moment("2026-11-17 05:00 UTC"),
                        pace=0.3, release_by=posture.parse_moment("2026-11-18 04:00 UTC"),
                        why="never came")
    report = build(spike_ledger(tmp_path / "usage.sqlite"), queue)
    assert report["spikes"][0]["state"] == "expired"
    assert any("passed its release_by" in line for line in report["drift"])
    work = next(l for l in family(report, "claude")["windows"][0]["logins"] if l["account"] == "work")
    assert work["lowered_line"] == pytest.approx(work["line"])


def test_check8_a_for_program_spending_after_from_minus_two_hours_starts_the_spike(tmp_path):
    conn = spike_ledger(tmp_path / "usage.sqlite")
    seed_calls(conn, "cc-ua", "anthropic", "work", [(M1 - HOUR, 2.0)])
    conn.commit()
    queue = spike_queue(programs=["unified archiving"], starts_at=posture.parse_moment("2026-11-18 05:30 UTC"),
                        pace=0.3, release_by=posture.parse_moment("2026-11-19 05:00 UTC"),
                        why="starting now")
    report = build(conn, queue)
    assert report["spikes"][0]["state"] == "started"
    work = next(l for l in family(report, "claude")["windows"][0]["logins"] if l["account"] == "work")
    assert work["lowered_line"] == pytest.approx(work["line"])


@pytest.mark.parametrize("now,first,expected", [(M1, None, "pending"), (M1 + 30 * HOUR, None, "late"),
                                                (M1 + 50 * HOUR, None, "expired"), (M1 + 50 * HOUR, M1, "started")])
def test_spike_states(now, first, expected):
    spike = {"from": "2026-11-19 05:00 UTC", "release_by": "2026-11-20 05:00 UTC"}
    assert posture.spike_state(spike, now, first) == expected


# --------------------------------------------------------------------------- the status page

def test_drift_names_a_quiet_listed_program_a_held_running_one_and_an_unlisted_full_one(tmp_path):
    conn = f3_ledger(tmp_path / "usage.sqlite")
    seed_session(conn, "cc-ua", "[ap:ZN65YR]", role="Conductor", stamp="CONDUCTOR", name="PROGRAM · Unified")
    seed_calls(conn, "cc-ua", "anthropic", "third", [(M1 - 60, 0.5)])
    seed_session(conn, "cc-new", "[ap:NEWONE]", role="Conductor", stamp="CONDUCTOR", name="PROGRAM · New one")
    seed_calls(conn, "cc-new", "anthropic", "third", [(M1 - 120, 0.5)])
    conn.commit()
    queue = overlay(quiet=True)
    observed = {handle: {"turn_live": True} for handle in ("[ap:ZN65YR]", "[ap:NEWONE]")}
    drift = build(conn, queue, replay=False, cards={"[ap:NEWONE]": {"kind": "full"}}, view=observed)["drift"]
    assert any("unified archiving [ap:ZN65YR] is held but running" in line for line in drift)
    assert any("[ap:NEWONE] is running but not on the status page" in line for line in drift)
    assert any("quiet one [ap:QUIET1]: no calls for 24 h and no hold" in line for line in drift)
    # quick or full is the card's, else the live row's, never the spend name's words ([ap:72T3YU]): a replay reads no
    # card, so "PROGRAM · New one" says nothing and no unlisted-full line is drawn from it
    assert not any("[ap:NEWONE] is running but not" in line for line in build(conn, queue)["drift"])


def test_u03_a_program_dan_paused_is_never_named_as_quiet_drift_and_nothing_else_changes(tmp_path):
    """U03 [ap:2UPBBM], [ap:4LRMMD]: paused means no nag. A listed program Program Core reads paused, or whose NOW group
    is paused, is never 'no calls for 24 h … finished?'; every other drift line, hold and governance stays as it was."""
    conn = f3_ledger(tmp_path / "usage.sqlite")
    queue = overlay(quiet=True)
    pause = {"in_force": True, "since": 1796400000.0, "by": "Dan", "via": "app:desktop", "why": None, "ref": None,
             "ended": None, "underlying": "running"}
    quiet = "quiet one [ap:QUIET1]: no calls for 24 h and no hold: finished?"

    def drift(**kw):
        return posture.build_posture(conn, now=M1, queue=queue, queue_source="test",
                                     queue_error=None, view_error=None, **{"replay": False, "view": None, **kw})

    plain = drift()
    assert any(quiet in line for line in plain["drift"])                       # unpaused: named, exactly as before
    paused = drift(pauses={"[ap:QUIET1]": pause})                              # Program Core reads it paused
    assert not any(quiet in line for line in paused["drift"])
    assert [line for line in plain["drift"] if quiet not in line] == paused["drift"]
    assert paused["holds"] == plain["holds"]
    assert [(p["program"], p["governance"]) for p in paused["programs"]] == \
        [(p["program"], p["governance"]) for p in plain["programs"]]
    viewed = drift(view={"[ap:QUIET1]": {"group": "paused", "reason": "paused since Dec 5", "in_flight": 0,
                                         "busy_sessions": [], "sealed": False, "kind": "full", "words": "quiet one"}})
    assert not any(quiet in line for line in viewed["drift"])                  # NOW's paused group (inside its window)
    other = drift(pauses={"[ap:OTHER1]": pause})                               # another program's pause hides nothing
    assert any(quiet in line for line in other["drift"])
    replayed = drift(replay=True, pauses={"[ap:QUIET1]": pause})               # a replay reads no pause of today's
    assert any(quiet in line for line in replayed["drift"])


# --------------------------------------------------------------------------- the command

@pytest.mark.parametrize("kind", ["current", "stale", "replaced", "missing"])
def test_annual_proposal_is_not_a_monthly_sign_in_veto_or_a_claim_of_room(kind):
    from oc_usage import CLAUDE_ANNUAL_SOURCE

    now = 1_800_000_000
    binding = {"label": "third", "mode": "annual_oauth", "revision": "a" * 32}
    auth = [{"label": "third", "usable_for_new_work": False, "state": "signed_out",
             "warning": "Renew monthly sign-in", "credential_binding": binding},
            {"label": "personal", "usable_for_new_work": True, "state": "ready"}]
    third = {"family": "claude", "account": "third", "window": "weekly", "used": 93,
             "hours_left": 20, "burn_h6": None, "stale": kind == "stale",
             "observed_at": now - (121 if kind == "stale" else 10),
             "reading_source": CLAUDE_ANNUAL_SOURCE,
             "credential_binding": {**binding, "revision": "b" * 32} if kind == "replaced" else binding}
    personal = {"family": "claude", "account": "personal", "window": "weekly", "used": 20,
                "hours_left": 40, "burn_h6": None, "stale": False}
    result = posture.propose_logins([personal] if kind == "missing" else [personal, third],
                                    {"claude": {"account": "third"}}, now=now, aim=95, next_wake_h=1, claude_logins=auth)
    [proposal] = result
    assert proposal["proposal"] == "stay" and proposal["to"] is None
    assert ("current weekly quota unknown" if kind != "current" else "93.0%") in proposal["why"]
    assert auth[0]["warning"] == "Renew monthly sign-in"


def test_actual_provider_rejection_is_not_a_usable_annual_proposal_target():
    from oc_usage import CLAUDE_ANNUAL_SOURCE

    now = 1_800_000_000
    binding = {"label": "third", "mode": "annual_oauth", "revision": "a" * 32}
    auth = [{"label": "personal", "usable_for_new_work": False, "warning": "Sign-in ended"},
            {"label": "third", "usable_for_new_work": False, "state": "expired", "warning": "Renew sign-in",
             "credential_binding": binding, "provider_rejected": True}]
    annual = {"family": "claude", "account": "third", "window": "weekly", "used": 20,
              "hours_left": 25, "stale": False, "observed_at": now - 5,
              "reading_source": CLAUDE_ANNUAL_SOURCE, "credential_binding": binding}
    [proposal] = posture.propose_logins([annual], {"claude": {"account": "personal"}}, now=now, aim=95,
                                       next_wake_h=1, claude_logins=auth)
    assert proposal["proposal"] == "stay" and not proposal["to"]
    auth[1]["provider_rejected"] = False
    [proposal] = posture.propose_logins([annual], {"claude": {"account": "personal"}}, now=now, aim=95,
                                       next_wake_h=1, claude_logins=auth)
    assert proposal["proposal"] == "switch" and proposal["to"] == "third"


def test_the_command_replays_a_moment_as_json(tmp_path, capsys, monkeypatch):
    isolated_engine(tmp_path, monkeypatch)
    f3_ledger(tmp_path / "usage.sqlite").close()
    queue = tmp_path / "queue.json"
    queue.write_text(json.dumps(overlay()), encoding="utf-8")
    code = posture.main(["--json", "--db", str(tmp_path / "usage.sqlite"), "--queue-file", str(queue),
                         "--at", "2026-11-18T05:00:19Z"])
    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["at"] == "2026-11-18T05:00:19Z" and report["replay"] is True
    assert {f["family"]: f["band"] for f in report["families"]} == {"claude": "on line", "chatgpt": "hot"}
    assert report["liveness"].startswith("calls before --at")


def test_the_command_refuses_a_future_moment(capsys, tmp_path, monkeypatch):
    isolated_engine(tmp_path, monkeypatch)
    assert posture.main(["--at", "2099-01-01T00:00:00Z", "--no-queue", "--no-view"]) == 2
    assert "past moment" in capsys.readouterr().err


def test_render_caps_quiet_and_low_burn_programs_but_keeps_active_held_and_top_burners():
    def prog(n, *, running=False, held=False, hold=None, hold_released=False, dormant=False,
             listed=False, pts=0.0, words=None):
        spend = ({"families": {"claude": {"points": pts, "usd": pts, "groups": {
            "doing": {"points": pts, "usd": pts, "landed": not running}}}}} if pts > 0 else None)
        return {
            "program": f"[ap:P{n:05d}]", "words": words or f"Program {n}", "listed": listed,
            "rank": n, "class": "important", "care": "flexible", "held": held, "hold": hold,
            "release": "dan" if held else None, "release_status": "Dan lifts this hold with allocator_queue lift",
            "hold_released": hold_released, "unlined": False, "running": running, "governed": running and not held,
            "dormant": dormant, "governance": "governed" if running else ("done, dormant" if dormant else "not governed"),
            "view": None, "last_call": M1 - 60 if running else None, "spend": spend,
        }

    long_hold = "Dan, 361: " + ("very long hold explanation " * 12)
    programs = [
        prog(1, listed=True, held=True, hold=long_hold, hold_released=True),
        prog(2, listed=True, running=True, pts=0.1, words="[ap:P00002]"),
        *(prog(10 + i, pts=20.0 - i) for i in range(18)),   # 18 non-running burners: top 15 kept (indices 0..14)
        *(prog(40 + i, dormant=True) for i in range(10)),   # 10 zero-spend dormant: omitted
    ]
    report = {
        "at": "2026-12-08T00:00:00Z", "replay": True, "aim": 95.0, "buffer_points_a_day": 10.0,
        "families": [], "balances": [], "logins": [], "claude_logins": [], "spikes": [],
        "programs": programs, "outside_programs": {}, "drift": [], "released_holds": [],
        "runaways": [], "warnings": [],
    }
    compact = posture.render(report)
    assert "[ap:P00001]" in compact and "RELEASE MET" in compact
    assert long_hold not in compact  # long hold prose clipped in default output
    assert "[ap:P00002] [ap:P00002]" not in compact and "[ap:P00002]" in compact
    assert "[ap:P00010]" in compact and "[ap:P00024]" in compact   # top 15 burners (#1..#15)
    assert "[ap:P00025]" not in compact                            # #16 low burner omitted
    assert "[ap:P00040]" not in compact                            # zero-spend dormant omitted
    assert "+13 more programs · --all" in compact

    full = posture.render(report, show_all=True)
    assert long_hold in full
    assert "[ap:P00025]" in full and "[ap:P00040]" in full
    assert "more programs · --all" not in full
    assert "done, dormant · done, dormant" not in full


def test_main_all_flag_expands_program_list_and_json_stays_unchanged(tmp_path, capsys, monkeypatch):
    isolated_engine(tmp_path, monkeypatch)
    conn = f3_ledger(tmp_path / "usage.sqlite")
    for i in range(20):
        handle = f"[ap:DORM{i:02d}]"
        seed_session(conn, f"ses_d{i}", handle, role="quick worker", stamp="IMPL.primary",
                     name=f"Dormant {i}", first=M1 - 2 * HOUR)
        seed_calls(conn, f"ses_d{i}", "openai", "personal", [(M1 - HOUR, 0.5 + i * 0.1)])
    conn.commit()
    conn.close()
    queue = tmp_path / "queue.json"
    queue.write_text(json.dumps(overlay()), encoding="utf-8")
    base = ["--db", str(tmp_path / "usage.sqlite"), "--queue-file", str(queue), "--at", "2026-11-18T05:00:19Z"]
    assert posture.main(base) == 0
    default_out = capsys.readouterr().out
    assert "more programs · --all" in default_out
    assert posture.main([*base, "--all"]) == 0
    all_out = capsys.readouterr().out
    assert "more programs · --all" not in all_out and "[ap:DORM00]" in all_out
    assert posture.main([*base, "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["schema"] == "oc-posture/1" and len(data["programs"]) >= 20
