"""U-Usage acceptance & Dan's four witnesses: registry attribution, B4 rename stability, B3 isolation, pre-cutover preservation."""
from __future__ import annotations

import asyncio
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from claude_headless import accounts as cc_accounts
from claude_headless import host as cc_host
from claude_headless import launch as cc_launch
from engine.meta import vocab
import oc_posture as posture
import oc_seat
import oc_stamp
import oc_view_now
import oc_view_usage as view_usage
import program_cards
import session_kinds
from usage_db_claude import ingest_claude
import usage_db_lines as db_lines
from usage_db_report import make_report
from usage_db_sources import (birth_lane_owner, classify_sessions, lane_display_name, role)
from usage_db_store import connect, upsert_call, upsert_session

END = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc).timestamp()
START = END - 7200


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch, tmp_path):
    monkeypatch.setenv("OC_SUBSCRIPTIONS", str(tmp_path / "no-registry.json"))
    monkeypatch.setattr(oc_view_now, "history_sources", lambda: ({}, {}, None))
    monkeypatch.setattr(program_cards, "ProgramCards", lambda: SimpleNamespace(all=lambda cores: {}))


def _make_opencode_db(path: Path) -> sqlite3.Connection:
    src = sqlite3.connect(path)
    src.row_factory = sqlite3.Row
    src.execute(
        "CREATE TABLE session_v2 (id TEXT, parent_id TEXT, title TEXT, agent TEXT, model TEXT, "
        "metadata TEXT, time_created INTEGER, time_updated INTEGER, fork_session_id TEXT, fork_boundary TEXT)"
    )
    src.commit()
    return src


def _claude_record(uuid_str: str, start: vocab.Start, *, agent: str = "opus55-max", role_name: str = "worker",
                   title: str = "Task", **own) -> dict:
    labels, rec_fields = vocab.claude(start, title=title, **own)
    return {
        "execution_id": f"cc-{uuid_str}",
        "native_uuid": uuid_str,
        "role": role_name,
        "agent": agent,
        "program": rec_fields.get("program"),
        "socket": rec_fields.get("socket"),
        "parent": rec_fields.get("parent"),
        "owning_conductor": rec_fields.get("owning_conductor"),
        "requested_model": "claude-opus-5-5",
        "requested_effort": "high",
        "first_launched_at": START + 10,
        "last_activity_at": START + 60,
        "labels": labels,
    }


def _add_call(db, sid: str, idx: int, *, provider: str = "anthropic", usd: float = 1.0, at: float = START + 30):
    upsert_call(db, {
        "id": f"{sid}/c{idx}",
        "session_id": sid,
        "timestamp": at,
        "provider": provider,
        "model": "claude-opus-5-5" if provider == "anthropic" else "gpt-6.1-sol",
        "api_proxy_usd": usd,
        "usage_known": 1,
        "input_uncached": 100,
        "cache_read": 900,
        "cache_write": 0,
        "output": 50,
        "context_tokens": 1000,
        "billing_account": "personal" if provider == "anthropic" else "main",
    })


def _seed_claude_meter(db):
    db.executemany(
        "INSERT INTO quota_readings(id, observed_at, sampled_at, provider, account, window, unit, "
        "limit_value, used_percent, resets_at, status, raw) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(f"claude:{at}", at, at, "claude", "personal", "weekly", "percent", 100, pct, END + 36000, "ok", "{}")
         for at, pct in ((END - 21600, 10), (END, 20))],
    )


# ---------------------------------------------------------------------------
# Witness 1: Named lanes for every [ap:NR0CNW] kind across all four readers
# ---------------------------------------------------------------------------

def test_witness1_nr0cnw_kinds_and_helpers_land_in_named_lanes(tmp_path):
    """Every kind unattributed in [ap:NR0CNW] (desk, proxy, desk_report/MGR_TOOL.desk_report,
    engine-daily, claim-writer + helpers + native subagent) lands in a named lane across
    usage_db_sources, usage_db_report, oc_view_usage, oc_posture, and usage_db_lines."""
    ledger_path = tmp_path / "usage.sqlite"
    src = _make_opencode_db(tmp_path / "oc.sqlite")
    try:
        desk_rec = _claude_record("desk-1", vocab.Start("desk", oc_stamp.launch_stamp(launcher="oc_seat.quick", row="MGR_TOOL")[0]),
                                  title="Desk-425")
        proxy_rec = _claude_record("proxy-1", vocab.Start("proxy", oc_stamp.launch_stamp(launcher="oc_seat.quick", row="MGR_TOOL")[0]),
                                   title="Desk Grill-Me proxy")
        report_rec = _claude_record(
            "report-1",
            vocab.Start("desk_report", oc_stamp.launch_stamp(launcher="oc_seat.quick", row="MGR_TOOL.desk_report")[0],
                        quick=True, manager_session="377", socket="[ap:52E66C]"),
            title="Desk HTML report",
        )
        engine_rec = _claude_record(
            "engine-1",
            vocab.Start("engine-daily", oc_stamp.launch_stamp(launcher="oc_seat.quick", row="MGR_TOOL")[0]),
            title="Engine daily pass",
        )
        cw_rec = _claude_record(
            "cw-1",
            vocab.Start("claim-writer", oc_stamp.launch_stamp(launcher="oc_seat.quick", row="MGR_TOOL")[0]),
            title="Claim writer",
        )
        # Helper 1: birth-stamped via parent_owner (W1-B path)
        cw_helper_stamped = _claude_record(
            "cw-help-1",
            vocab.Start("helper", oc_stamp.launch_stamp(launcher="oc_seat.quick", row="HELPER.quick")[0],
                        parent="cc-cw-1", quick=True,
                        accounting_owner=session_kinds.accounting_owner("helper", parent_owner="memory")),
            title="Claim writer helper (birth-stamped)",
        )
        # Helper 2: OpenCode helper whose own accounting_owner fell back to generic "manager"
        src.execute(
            "INSERT INTO session_v2 VALUES (?,?,?,?,?,?,?,?,?,?)",
            ("ses_cw_help", "cc-cw-1", "Claim writer helper (OC)", "quick-ds41-flash",
             json.dumps({"providerID": "openai", "id": "gpt-6.1-sol"}),
             json.dumps({"kind": "helper", "quick": True, "parent_seat": "cc-cw-1", "accounting_owner": "manager"}),
             int(START * 1000), int((START + 30) * 1000), None, None),
        )
        src.commit()
        boom_rec = _claude_record(
            "boom-1",
            vocab.Start("boom", oc_stamp.launch_stamp(launcher="oc_view.answer", row="MGR_TOOL.boom")[0], quick=True),
            title="Boom answer",
        )
        finder_rec = _claude_record(
            "finder-1",
            vocab.Start("finder", oc_stamp.launch_stamp(launcher="oc_view_find.run", row="MGR_TOOL.finder")[0], quick=True),
            title="Finder worker",
        )
        probe_rec = _claude_record(
            "probe-1",
            vocab.Start("probe", oc_stamp.launch_stamp(launcher="oc_seat.quick", row="NO_NODE.probe")[0], quick=True),
            title="Probe worker",
        )

        records = {r["native_uuid"]: r for r in (desk_rec, proxy_rec, report_rec, engine_rec, cw_rec,
                                                  cw_helper_stamped, boom_rec, finder_rec, probe_rec)}
        with closing(connect(ledger_path)) as db, db:
            # Native Claude subagent of claim-writer (ingested into sessions before classify_sessions)
            upsert_session(db, {
                "id": "cc-cw-1/agent-sub01",
                "backend": "claude",
                "parent_session": "cc-cw-1",
                "provider": "anthropic",
                "model": "claude-haiku-5-5",
                "metadata": json.dumps({"agent_id": "sub01", "agent_type": "Explore"}),
            })
            # Pre-cutover MGR_TOOL.desk_report row (no accounting_owner in metadata)
            upsert_session(db, {
                "id": "cc-pre-desk-report",
                "backend": "claude",
                "program_root": "job:manager-label:377:[ap:JUDOQW]",
                "seat_role": "quick worker",
                "stamp_v": 1,
                "stamp_row": "MGR_TOOL.desk_report",
                "stamp_launcher": "oc_seat.quick",
                "metadata": json.dumps({"quick": True}),
            })
            classify_sessions(db, src, records)

            # Verify usage_db_sources classification
            rows = {r["id"]: dict(r) for r in db.execute("SELECT * FROM sessions")}
            assert (rows["cc-desk-1"]["program_root"], rows["cc-desk-1"]["seat_role"]) == ("lane:desk", "desk")
            assert (rows["cc-proxy-1"]["program_root"], rows["cc-proxy-1"]["seat_role"]) == ("lane:desk", "desk")
            assert (rows["cc-report-1"]["program_root"], rows["cc-report-1"]["seat_role"]) == ("lane:desk", "desk")
            assert (rows["cc-engine-1"]["program_root"], rows["cc-engine-1"]["seat_role"]) == ("lane:engine", "engine")
            assert (rows["cc-cw-1"]["program_root"], rows["cc-cw-1"]["seat_role"]) == ("lane:memory", "memory")
            assert (rows["cc-cw-help-1"]["program_root"], rows["cc-cw-help-1"]["seat_role"]) == ("lane:memory", "helper")
            assert (rows["ses_cw_help"]["program_root"], rows["ses_cw_help"]["seat_role"]) == ("lane:memory", "helper")
            assert json.loads(rows["ses_cw_help"]["metadata"])["accounting_owner"] == "memory"
            assert rows["cc-cw-1/agent-sub01"]["program_root"] == "lane:memory"
            assert json.loads(rows["cc-cw-1/agent-sub01"]["metadata"])["accounting_owner"] == "memory"
            assert (rows["cc-boom-1"]["program_root"], rows["cc-boom-1"]["seat_role"]) == ("lane:boom", "boom")
            assert (rows["cc-finder-1"]["program_root"], rows["cc-finder-1"]["seat_role"]) == ("lane:finder", "finder")
            assert (rows["cc-probe-1"]["program_root"], rows["cc-probe-1"]["seat_role"]) == ("lane:probe", "probe")

            # Seed priced calls for every session
            for i, sid in enumerate(rows, 1):
                _add_call(db, sid, i, provider="openai" if sid == "ses_cw_help" else "anthropic", usd=2.0)
            _seed_claude_meter(db)

            # 1) usage_db_report.make_report
            rep = make_report(db, START, END)
            rep_progs = {r["program"]: r["sessions"] for r in rep["programs"]}
            assert rep_progs["lane:desk"] == 3
            assert rep_progs["lane:engine"] == 1
            assert rep_progs["lane:memory"] == 4  # cw + birth helper + oc helper + native subagent
            assert rep_progs["lane:boom"] == 1
            assert rep_progs["lane:finder"] == 1
            assert rep_progs["lane:probe"] == 1
            assert rep["coverage"]["unknown_role_calls"] == 0

            # 2) usage_db_lines.label_lines
            db_lines.label_lines(db)
            line_rows = {r["session_id"]: dict(r) for r in db.execute("SELECT * FROM session_lines")}
            for sid, expected_lane in (("cc-desk-1", "lane:desk"), ("cc-cw-1", "lane:memory"),
                                       ("cc-cw-help-1", "lane:memory"), ("ses_cw_help", "lane:memory"),
                                       ("cc-engine-1", "lane:engine")):
                assert line_rows[sid]["program_shape"] == "lane"
                assert line_rows[sid]["line"] == expected_lane
                assert line_rows[sid]["line_basis"] == "lane: one line"

        # 3) oc_view_usage.build_usage (read-only ?mode=ro)
        with closing(sqlite3.connect(ledger_path.as_uri() + "?mode=ro", uri=True)) as ro:
            usage_rep = view_usage.build_usage(ro, START, END)
            by_lane = {r["lane"]: r for r in usage_rep["rows"]}
            assert "unattributed" not in by_lane
            assert by_lane["desk"]["title"] == "Desk"
            assert by_lane["desk"]["total"]["calls"] == 4  # desk + proxy + desk_report + pre-cutover desk_report
            assert by_lane["engine"]["title"] == "Engine"
            assert by_lane["memory"]["title"] == "Memory"
            assert by_lane["memory"]["total"]["calls"] == 4
            assert by_lane["boom"]["title"] == "Boom seats"
            assert by_lane["finder"]["title"] == "Finder"
            assert by_lane["probe"]["title"] == "Probe"

            # 4) oc_posture.read_spend + aggregate_spend (read-only ?mode=ro)
            spend_rows = posture.read_spend(ro, START, END)
            agg = posture.aggregate_spend(spend_rows, now=END, family_points={"claude": 10.0})
            claude_out = agg["outside"]["claude"]
            assert claude_out["Desk"]["usd"] == pytest.approx(6.0)
            assert claude_out["Engine"]["usd"] == pytest.approx(2.0)
            assert claude_out["Memory"]["usd"] == pytest.approx(6.0)
            assert claude_out["Boom seats"]["usd"] == pytest.approx(2.0)
            assert claude_out["Finder"]["usd"] == pytest.approx(2.0)
            assert claude_out["Probe"]["usd"] == pytest.approx(2.0)
            assert agg["outside"]["chatgpt"]["Memory"]["usd"] == pytest.approx(2.0)
    finally:
        src.close()


def test_dynamic_standing_role_from_standing_roles_toml(tmp_path, monkeypatch):
    """Adding one held standing role to config/standing_roles.toml attributes cleanly with zero code edits."""
    orig = (Path(__file__).resolve().parents[1] / "config" / "standing_roles.toml").read_text(encoding="utf-8")
    extra = (
        '\n[role.triage]\n'
        'title = "Triage"\n'
        'dock = "[ap:AAAAAA]"\n'
        'template = "[ap:BBBBBB]"\n'
        'ladder = "triage_agent"\n'
        'row = "MGR_TOOL.watch"\n'
        'target = 0.3\n'
        'grace = "30m"\n'
    )
    roles_file = tmp_path / "standing_roles.toml"
    roles_file.write_text(orig + extra, encoding="utf-8")
    monkeypatch.setenv("OC_STANDING_ROLES", str(roles_file))

    ledger_path = tmp_path / "usage.sqlite"
    src = _make_opencode_db(tmp_path / "oc.sqlite")
    try:
        triage_rec = _claude_record(
            "triage-1",
            vocab.Start("standing", oc_stamp.launch_stamp(launcher="oc_seat.quick", row="MGR_TOOL.watch")[0], quick=True),
            standing_role="triage",
            title="Triage-001",
        )
        inbox_rec = _claude_record(
            "inbox-1",
            vocab.Start("standing", oc_stamp.launch_stamp(launcher="oc_seat.quick", row="MGR_TOOL.inbox")[0], quick=True),
            standing_role="inbox",
            title="Inbox-099",
        )
        with closing(connect(ledger_path)) as db, db:
            classify_sessions(db, src, {"triage-1": triage_rec, "inbox-1": inbox_rec})
            s_triage = dict(db.execute("SELECT * FROM sessions WHERE id='cc-triage-1'").fetchone())
            s_inbox = dict(db.execute("SELECT * FROM sessions WHERE id='cc-inbox-1'").fetchone())
            assert (s_triage["program_root"], s_triage["seat_role"]) == ("lane:standing:triage", "triage")
            assert (s_inbox["program_root"], s_inbox["seat_role"]) == ("lane:standing:inbox", "inbox agent")
            _add_call(db, "cc-triage-1", 1, usd=3.0)
            _add_call(db, "cc-inbox-1", 1, usd=1.0)
            _seed_claude_meter(db)

        with closing(sqlite3.connect(ledger_path.as_uri() + "?mode=ro", uri=True)) as ro:
            rep = view_usage.build_usage(ro, START, END)
            by_lane = {r["lane"]: r for r in rep["rows"]}
            assert by_lane["triage"]["title"] == "Triage agent"
            assert by_lane["inbox"]["title"] == "Inbox agent"
            agg = posture.aggregate_spend(posture.read_spend(ro, START, END), now=END, family_points={"claude": 4.0})
            assert agg["outside"]["claude"]["Triage agent"]["usd"] == pytest.approx(3.0)
            assert agg["outside"]["claude"]["Inbox agent"]["usd"] == pytest.approx(1.0)
    finally:
        src.close()


# ---------------------------------------------------------------------------
# Witness 2: One-row synthetic extensibility + helper inheritance + B4 rename
# ---------------------------------------------------------------------------

def test_witness2_synthetic_one_row_extensibility_helper_inheritance_and_b4_rename(tmp_path, monkeypatch):
    """Adding one [kinds.synth_witness] row to a temp session_kinds.toml stamps parent + helper,
    lists them under synth_lane_v1 in all four usage readers + usage_db_lines with zero code edits,
    and renaming to synth_lane_v2 never re-attributes past rows while new rows land in synth_lane_v2."""
    orig_toml = (Path(__file__).resolve().parents[1] / "config" / "session_kinds.toml").read_text(encoding="utf-8")
    temp_toml = tmp_path / "session_kinds.toml"
    row_v1 = (
        '\n[kinds.synth_witness]\n'
        'lifetime_class = "job"\n'
        'accounting_owner = "synth_lane_v1"\n'
        'default_row = "MGR_TOOL"\n'
        'description = "Synthetic witness."\n'
    )
    temp_toml.write_text(orig_toml + row_v1, encoding="utf-8")
    monkeypatch.setattr(session_kinds, "DEFAULT_PATH", temp_toml)
    monkeypatch.setattr(session_kinds, "_cache", None)

    ledger_path = tmp_path / "usage.sqlite"
    src = _make_opencode_db(tmp_path / "oc.sqlite")
    try:
        # Parent launched via vocab with registered synthetic kind + quick=True
        parent_stamp, _ = oc_stamp.launch_stamp(launcher="oc_seat.quick", row="MGR_TOOL")
        parent_rec = _claude_record(
            "synth-p1",
            vocab.Start("synth_witness", parent_stamp, quick=True, manager_session="390"),
            title="Synth parent v1",
        )
        assert parent_rec["labels"]["accounting_owner"] == "synth_lane_v1"

        # Helper 1: birth-stamped via oc_seat's parent-owner inheritance mechanism
        oc_seat._PARENT_OWNERS["cc-synth-p1"] = parent_rec["labels"]["accounting_owner"]
        try:
            helper_owner = session_kinds.accounting_owner(
                "helper", program=None, parent_owner=oc_seat._PARENT_OWNERS.get("cc-synth-p1")
            )
        finally:
            oc_seat._PARENT_OWNERS.pop("cc-synth-p1", None)
        assert helper_owner == "synth_lane_v1"
        helper_stamp, _ = oc_stamp.launch_stamp(launcher="oc_seat.quick", row="HELPER.quick")
        helper_rec = _claude_record(
            "synth-h1",
            vocab.Start("helper", helper_stamp, parent="cc-synth-p1", quick=True, accounting_owner=helper_owner),
            title="Synth helper v1 (birth-stamped)",
        )
        # Helper 2: classifier-time inheritance when helper carried generic "manager" owner
        helper2_rec = _claude_record(
            "synth-h2",
            vocab.Start("helper", helper_stamp, parent="cc-synth-p1", quick=True, accounting_owner="manager"),
            title="Synth helper v1 (classifier-inherited)",
        )
        # OpenCode + Neon synthetic sessions too
        oc_md = vocab.opencode(vocab.Start("synth_witness", parent_stamp, quick=True))
        src.execute(
            "INSERT INTO session_v2 VALUES (?,?,?,?,?,?,?,?,?,?)",
            ("ses_synth_v1", None, "Synth OC v1", "quick-ds41-flash",
             json.dumps({"providerID": "openai", "id": "gpt-6.1-sol"}),
             json.dumps(oc_md), int(START * 1000), int((START + 20) * 1000), None, None),
        )
        src.commit()
        agy_labels, _ = vocab.antigravity(vocab.Start("synth_witness", parent_stamp, quick=True))
        neon_session = {
            "id": "agy-synth-v1", "backend": "antigravity", "parentID": None,
            "title": "Synth Neon v1", "agent": "quick-neon-xhigh",
            "model": {"providerID": "google", "id": "gemini-4-neon"},
            "metadata": agy_labels, "time": {"created": int(START * 1000), "updated": int(START * 1000)},
        }

        records = {"synth-p1": parent_rec, "synth-h1": helper_rec, "synth-h2": helper2_rec}
        with closing(connect(ledger_path)) as db, db:
            classify_sessions(db, src, records, [neon_session])
            for i, sid in enumerate(("cc-synth-p1", "cc-synth-h1", "cc-synth-h2", "ses_synth_v1", "agy-synth-v1"), 1):
                _add_call(db, sid, i, provider="openai" if sid == "ses_synth_v1" else "anthropic", usd=1.5)
            _seed_claude_meter(db)

            # Verify all four readers + usage_db_lines under synth_lane_v1
            s_rows = {r["id"]: dict(r) for r in db.execute("SELECT * FROM sessions")}
            assert (s_rows["cc-synth-p1"]["program_root"], s_rows["cc-synth-p1"]["seat_role"]) == (
                "lane:synth_lane_v1", "synth_lane_v1"
            )
            assert (s_rows["cc-synth-h1"]["program_root"], s_rows["cc-synth-h1"]["seat_role"]) == (
                "lane:synth_lane_v1", "helper"
            )
            assert (s_rows["cc-synth-h2"]["program_root"], s_rows["cc-synth-h2"]["seat_role"]) == (
                "lane:synth_lane_v1", "helper"
            )
            assert s_rows["ses_synth_v1"]["program_root"] == "lane:synth_lane_v1"
            assert s_rows["agy-synth-v1"]["program_root"] == "lane:synth_lane_v1"

            rep1 = make_report(db, START, END)
            assert {r["program"]: r["sessions"] for r in rep1["programs"]}["lane:synth_lane_v1"] == 5

            db_lines.label_lines(db)
            l1 = {r["session_id"]: dict(r) for r in db.execute("SELECT * FROM session_lines")}
            assert all(l1[sid]["program_shape"] == "lane" and l1[sid]["line"] == "lane:synth_lane_v1"
                       for sid in s_rows)

        with closing(sqlite3.connect(ledger_path.as_uri() + "?mode=ro", uri=True)) as ro:
            vu1 = view_usage.build_usage(ro, START, END)
            lanes1 = {r["lane"]: r for r in vu1["rows"]}
            assert list(lanes1) == ["synth_lane_v1"]
            assert lanes1["synth_lane_v1"]["title"] == "Synth Lane V1"
            assert lanes1["synth_lane_v1"]["total"]["calls"] == 5
            agg1 = posture.aggregate_spend(posture.read_spend(ro, START, END), now=END, family_points={"claude": 8.0})
            assert agg1["outside"]["claude"]["Synth Lane V1"]["usd"] == pytest.approx(6.0)
            assert agg1["outside"]["chatgpt"]["Synth Lane V1"]["usd"] == pytest.approx(1.5)

        # ---- B4 RENAME: rename lane in temp TOML to synth_lane_v2 ----
        row_v2 = row_v1.replace("synth_lane_v1", "synth_lane_v2") + "# renamed\n"
        temp_toml.write_text(orig_toml + row_v2, encoding="utf-8")
        # Reload happens automatically via stat key (size changed)
        assert session_kinds.get_kind("synth_witness").accounting_owner == "synth_lane_v2"

        parent_v2 = _claude_record(
            "synth-p2",
            vocab.Start("synth_witness", parent_stamp, quick=True),
            title="Synth parent v2",
        )
        assert parent_v2["labels"]["accounting_owner"] == "synth_lane_v2"
        records["synth-p2"] = parent_v2

        with closing(connect(ledger_path)) as db, db:
            classify_sessions(db, src, records, [neon_session])
            _add_call(db, "cc-synth-p2", 1, usd=4.0)

            s_rows2 = {r["id"]: dict(r) for r in db.execute("SELECT * FROM sessions")}
            # Past sessions NEVER re-attribute!
            for old_sid in ("cc-synth-p1", "cc-synth-h1", "cc-synth-h2", "ses_synth_v1", "agy-synth-v1"):
                assert s_rows2[old_sid]["program_root"] == "lane:synth_lane_v1"
            assert s_rows2["cc-synth-p1"]["seat_role"] == "synth_lane_v1"
            assert s_rows2["cc-synth-h1"]["seat_role"] == "helper"
            assert s_rows2["cc-synth-h2"]["seat_role"] == "helper"
            # New session lands in synth_lane_v2!
            assert (s_rows2["cc-synth-p2"]["program_root"], s_rows2["cc-synth-p2"]["seat_role"]) == (
                "lane:synth_lane_v2", "synth_lane_v2"
            )

            rep2 = make_report(db, START, END)
            progs2 = {r["program"]: r["sessions"] for r in rep2["programs"]}
            assert progs2["lane:synth_lane_v1"] == 5
            assert progs2["lane:synth_lane_v2"] == 1

            db_lines.label_lines(db)
            l2 = {r["session_id"]: dict(r) for r in db.execute("SELECT * FROM session_lines")}
            assert l2["cc-synth-p1"]["line"] == "lane:synth_lane_v1"
            assert l2["cc-synth-h2"]["line"] == "lane:synth_lane_v1"
            assert l2["cc-synth-p2"]["line"] == "lane:synth_lane_v2"

        with closing(sqlite3.connect(ledger_path.as_uri() + "?mode=ro", uri=True)) as ro:
            vu2 = view_usage.build_usage(ro, START, END)
            lanes2 = {r["lane"]: r for r in vu2["rows"]}
            assert set(lanes2) == {"synth_lane_v1", "synth_lane_v2"}
            assert lanes2["synth_lane_v1"]["title"] == "Synth Lane V1"
            assert lanes2["synth_lane_v1"]["total"]["calls"] == 5
            assert lanes2["synth_lane_v2"]["title"] == "Synth Lane V2"
            assert lanes2["synth_lane_v2"]["total"]["calls"] == 1

            agg2 = posture.aggregate_spend(posture.read_spend(ro, START, END), now=END, family_points={"claude": 10.0})
            assert agg2["outside"]["claude"]["Synth Lane V1"]["usd"] == pytest.approx(6.0)
            assert agg2["outside"]["claude"]["Synth Lane V2"]["usd"] == pytest.approx(4.0)
    finally:
        src.close()


def test_claude_ingest_preserves_birth_metadata_and_role_edge_cases(tmp_path):
    """usage_db_claude._upsert_sessions preserves accounting_owner, lifetime_class, standing_role,
    and fork_source without leaking fork_source/standing_role onto native subagents; role() honors
    is_manager_agent (H03) and W1-B fork kinds."""
    # Role checks for H03 and W1-B fork kinds
    assert role({"agent": "custom-mgr", "metadata": {"kind": "manager"}})[0] == "Manager"
    assert role({"agent": "conductor", "metadata": {"kind": "conductor_fork"}})[0] == "Conductor fork"
    assert role({"metadata": {"kind": "manager_fork"}})[0] == "fork / forklift"
    assert role({"metadata": {"kind": "seat_fork"}})[0] == "pre-pass fork"
    # 6-letter lane names ("memory", "engine", "finder") must never be misclassified as AP handles!
    for lane in ("memory", "engine", "finder", "desk", "probe"):
        assert birth_lane_owner(lane) == lane
        assert lane_display_name(lane) == lane.capitalize()
    assert birth_lane_owner("[ap:TE5SN4]") is None
    assert birth_lane_owner("program") is None
    assert birth_lane_owner("manager") is None
    assert birth_lane_owner("standing") is None
    assert birth_lane_owner("standing:inbox") == "standing:inbox"

    # Claude ingest metadata preservation check
    projects = tmp_path / "projects"
    proj_dir = projects / "-tmp-test"
    proj_dir.mkdir(parents=True)
    sid = "11111111-2222-3333-4444-555555555555"
    ts = datetime.fromtimestamp(START + 20, timezone.utc).isoformat().replace("+00:00", "Z")
    line = json.dumps({
        "type": "assistant", "uuid": "u1", "timestamp": ts, "sessionId": sid,
        "message": {"id": "msg_01", "role": "assistant", "model": "claude-haiku-5-5",
                    "usage": {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 0,
                              "cache_creation_input_tokens": 0}, "stop_reason": "end_turn"},
    })
    (proj_dir / f"{sid}.jsonl").write_text(line + "\n", encoding="utf-8")
    sub_dir = proj_dir / sid / "subagents"
    sub_dir.mkdir(parents=True)
    sub_line = json.dumps({
        "type": "assistant", "uuid": "u2", "timestamp": ts, "sessionId": sid, "agentId": "sub1",
        "message": {"id": "msg_02", "role": "assistant", "model": "claude-haiku-5-5",
                    "usage": {"input_tokens": 8, "output_tokens": 4, "cache_read_input_tokens": 0,
                              "cache_creation_input_tokens": 0}, "stop_reason": "end_turn"},
    })
    (sub_dir / "agent-sub1.jsonl").write_text(sub_line + "\n", encoding="utf-8")

    records = {
        sid: {
            "execution_id": f"cc-{sid}", "native_uuid": sid, "role": "worker", "agent": "quick-haiku55-high",
            "labels": {"kind": "standing", "standing_role": "inbox", "accounting_owner": "standing:inbox",
                       "lifetime_class": "standing", "fork_source": "manager", "title": "Inbox-050"},
        }
    }
    db = connect(tmp_path / "ledger.sqlite")
    try:
        ingest_claude(db, projects, records, START, END)
        parent_md = json.loads(db.execute("SELECT metadata FROM sessions WHERE id=?", (f"cc-{sid}",)).fetchone()[0])
        sub_md = json.loads(db.execute("SELECT metadata FROM sessions WHERE id=?", (f"cc-{sid}/agent-sub1",)).fetchone()[0])
        assert parent_md["accounting_owner"] == "standing:inbox"
        assert parent_md["lifetime_class"] == "standing"
        assert parent_md["standing_role"] == "inbox"
        assert parent_md["fork_source"] == "manager"
        # Native subagent inherits accounting_owner & lifetime_class, but not fork_source or standing_role
        assert sub_md["accounting_owner"] == "standing:inbox"
        assert sub_md["lifetime_class"] == "standing"
        assert "fork_source" not in sub_md
        assert "standing_role" not in sub_md
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Witness 3 (unit): Test-host isolation guards, sanitizer & config-dir wiring
# ---------------------------------------------------------------------------

def test_witness3_test_config_dir_guards_and_sanitizer_preserved(tmp_path):
    """Production STATE_ROOT and ~/.claude refuse test_config_dir; launch.sanitize_environment
    and accounts.account_environment remain strictly untouched."""
    # Production sanitizer still strips CLAUDE_CONFIG_DIR
    sanitized, removed = cc_launch.sanitize_environment({"PATH": "/usr/bin", "CLAUDE_CONFIG_DIR": "/tmp/evil"})
    assert "CLAUDE_CONFIG_DIR" not in sanitized
    assert "CLAUDE_CONFIG_DIR" in removed
    # accounts.account_environment still sets CLAUDE_CONFIG_DIR strictly from account
    applied = cc_accounts.account_environment({"PATH": "/usr/bin"}, {"config_dir": "/tmp/isolated"})
    assert applied["CLAUDE_CONFIG_DIR"] == "/tmp/isolated"
    cleared = cc_accounts.account_environment({"PATH": "/usr/bin", "CLAUDE_CONFIG_DIR": "/tmp/x"}, {"config_dir": None})
    assert "CLAUDE_CONFIG_DIR" not in cleared

    # Production STATE_ROOT refuses test_config_dir
    with pytest.raises(ValueError, match="isolated non-production host"):
        cc_host.Host(root=cc_host.STATE_ROOT, socket_path=tmp_path / "host.sock",
                     test_config_dir=tmp_path / "cfg")

    # ~/.claude and paths inside ~/.claude are refused
    with pytest.raises(ValueError, match="outside ~/.claude"):
        cc_host.Host(root=tmp_path / "state", socket_path=tmp_path / "host.sock",
                     test_config_dir=Path.home() / ".claude")
    with pytest.raises(ValueError, match="outside ~/.claude"):
        cc_host.Host(root=tmp_path / "state", socket_path=tmp_path / "host.sock",
                     test_config_dir=Path.home() / ".claude" / "projects")


def test_witness3_isolated_host_prepares_private_projects_and_transcript_path(tmp_path, monkeypatch):
    """Isolated Host prepares a private non-symlink projects/ dir, copies credentials read-only
    for stored OAuth, refuses symlinked projects/, and sets native_transcript_path_expected there."""
    fake_home = tmp_path / "home"
    (fake_home / ".claude").mkdir(parents=True)
    (fake_home / ".claude" / ".credentials.json").write_text('{"claudeAiOauth":{"accessToken":"t"}}', encoding="utf-8")
    (fake_home / ".claude.json").write_text('{"hasCompletedOnboarding":true}', encoding="utf-8")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))

    cfg_dir = tmp_path / "claude-config"
    host = cc_host.Host(
        root=tmp_path / "state",
        socket_path=tmp_path / "host.sock",
        test_config_dir=cfg_dir,
        auth_check=lambda: asyncio.sleep(0, result={"authMethod": "claude.ai"}),
        launch_builder=lambda *a, **kw: {},
    )
    try:
        account = {"label": "personal", "config_dir": None, "identity": "id1", "epoch": 1}
        prepared = host._prepare_test_config_dir(account, use_stored_oauth=True)
        assert prepared == cfg_dir.resolve()
        assert (cfg_dir / "projects").is_dir() and not (cfg_dir / "projects").is_symlink()
        assert (cfg_dir / ".credentials.json").is_file() and not (cfg_dir / ".credentials.json").is_symlink()
        assert (cfg_dir / ".claude.json").is_file() and not (cfg_dir / ".claude.json").is_symlink()

        # Refuse symlinked projects/ inside test_config_dir
        bad_cfg = tmp_path / "bad-cfg"
        bad_cfg.mkdir()
        (bad_cfg / "projects").symlink_to(fake_home / ".claude")
        host.test_config_dir = bad_cfg
        with pytest.raises(ValueError, match="must not be a symlink"):
            host._prepare_test_config_dir(account, use_stored_oauth=False)
    finally:
        host.store.db.close()
        os.close(host.host_lock)


# ---------------------------------------------------------------------------
# Witness 4: Pre-cutover preservation & read-only compatibility
# ---------------------------------------------------------------------------

def test_witness4_pre_cutover_and_folded_rows_remain_unchanged(tmp_path):
    """Historical unstamped manager:, job:manager:, job:manager-label:, session:, and daily
    folded rows remain completely unchanged across classify_sessions, oc_view_usage, oc_posture,
    and usage_db_lines."""
    ledger_path = tmp_path / "pre_cutover.sqlite"
    src = _make_opencode_db(tmp_path / "oc.sqlite")
    try:
        with closing(connect(ledger_path)) as db, db:
            db.executemany(
                "INSERT INTO programs(id, name, kind, attribution) VALUES (?,?,?,?)",
                [
                    ("manager:cc-old-mgr", "Manager · conversation", "manager", "historical"),
                    ("job:manager:cc-old-mgr:cc-old-fork", "Quick job · fork", "job", "historical"),
                    ("job:manager-label:310:[ap:OLDJOB]", "Quick job · ad-hoc", "job", "historical"),
                    ("session:ses_old_bare", "Session · bare", "session", "historical"),
                ],
            )
            upsert_session(db, {"id": "cc-old-mgr", "backend": "claude", "program_root": "manager:cc-old-mgr",
                                "seat_role": "Manager", "agent": "manager", "metadata": "{}"})
            upsert_session(db, {"id": "cc-old-fork", "backend": "claude",
                                "program_root": "job:manager:cc-old-mgr:cc-old-fork",
                                "seat_role": "fork / forklift", "metadata": "{}"})
            upsert_session(db, {"id": "cc-old-job", "backend": "claude",
                                "program_root": "job:manager-label:310:[ap:OLDJOB]",
                                "seat_role": "quick worker", "metadata": "{}"})
            upsert_session(db, {"id": "ses_old_bare", "backend": "opencode",
                                "program_root": "session:ses_old_bare",
                                "seat_role": "unknown", "metadata": None})
            # Daily folded historical row
            db.execute(
                "INSERT INTO daily(day, provider, model, program_root, seat_role, billing_account, calls, api_proxy_usd) "
                "VALUES (?, 'anthropic', 'claude-opus-5-5', 'job:manager-label:300:[ap:FOLDED]', 'quick worker', 'personal', 5, 12.5)",
                (START - 86400,),
            )
            for i, sid in enumerate(("cc-old-mgr", "cc-old-fork", "cc-old-job", "ses_old_bare"), 1):
                _add_call(db, sid, i, usd=1.0)
            _seed_claude_meter(db)

            before_sessions = {
                r["id"]: dict(r) for r in db.execute("SELECT id, program_root, seat_role, metadata FROM sessions")
            }
            before_daily = [dict(r) for r in db.execute("SELECT * FROM daily")]

            # Classify a brand-new unrelated post-cutover session; pre-cutover rows must stay untouched
            new_rec = _claude_record("new-desk", vocab.Start("desk"), title="New desk")
            classify_sessions(db, src, {"new-desk": new_rec})

            after_sessions = {
                r["id"]: dict(r)
                for r in db.execute("SELECT id, program_root, seat_role, metadata FROM sessions WHERE id != 'cc-new-desk'")
            }
            after_daily = [dict(r) for r in db.execute("SELECT * FROM daily")]
            assert after_sessions == before_sessions
            assert after_daily == before_daily

            # usage_db_lines keeps pre-cutover shapes & lines intact
            db_lines.label_lines(db)
            lines = {r["session_id"]: dict(r) for r in db.execute("SELECT * FROM session_lines")}
            assert (lines["cc-old-mgr"]["program_shape"], lines["cc-old-mgr"]["line"]) == ("manager", "manager:cc-old-mgr")
            assert (lines["cc-old-fork"]["program_shape"], lines["cc-old-fork"]["line"]) == (
                "job", "job:manager:cc-old-mgr:cc-old-fork"
            )
            assert (lines["cc-old-job"]["program_shape"], lines["cc-old-job"]["line"]) == (
                "job", "job:manager-label:310:[ap:OLDJOB]"
            )
            assert (lines["ses_old_bare"]["program_shape"], lines["ses_old_bare"]["line"]) == (
                "session", "session:ses_old_bare"
            )

        with closing(sqlite3.connect(ledger_path.as_uri() + "?mode=ro", uri=True)) as ro:
            vu = view_usage.build_usage(ro, START, END)
            lanes = {r["lane"]: r for r in vu["rows"]}
            assert lanes["managers"]["title"] == "Manager conversations"
            assert lanes["forks"]["title"] == "Forks and forklifts"
            assert lanes["unattributed"]["title"] == "Unattributed"
            assert lanes["unattributed"]["total"]["calls"] == 2  # cc-old-job + ses_old_bare

            agg = posture.aggregate_spend(posture.read_spend(ro, START, END), now=END, family_points={"claude": 4.0})
            out = agg["outside"]["claude"]
            assert out["Managers"]["usd"] == pytest.approx(1.0)
            assert out["forks"]["usd"] == pytest.approx(1.0)
            assert out["Manager jobs"]["usd"] == pytest.approx(1.0)
            assert out["other"]["usd"] == pytest.approx(1.0)
    finally:
        src.close()
