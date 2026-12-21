"""Unit 8 O4 N-5 producer & retention tests (`design/05.01:57`, Conductor -054 rulings).

Covers usage_db_store.{meter_builds,meter_builds_changed,record_meter_build,meter_builds_after},
oc_usage_db.build() atomic commit + main() after_build(..., through=build_id), and
usage_db_horizon.{read_meter_build_retention_days,prune_meter_builds,fold,run_daily} against
tracked config/usage.json. Strictly isolated in tmp_path, zero live state.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

import oc_meter_check
import oc_usage_db
import usage_db_claude
import usage_db_horizon
import usage_db_lines
import usage_db_phases
import usage_db_prices
import usage_db_store


def test_v7_schema_and_migrate_v8_create_meter_builds_and_partial_index(tmp_path: Path):
    """Fresh connect() creates meter_builds at SCHEMA_VERSION == 9 ([ap:40QKKD] rev 5 §2.3); migrate_v8 + migrate_v9 migrate legacy v6."""
    fresh = tmp_path / "fresh.sqlite"
    with usage_db_store.connect(fresh) as db:
        # [ap:40QKKD] rev 5 §2.3: usage store declared schema is user_version=9 (SCHEMA_VERSION=9).
        assert usage_db_store.SCHEMA_VERSION == 9
        assert usage_db_store.schema_version(db) == 9
        cols = [d[0] for d in db.execute("SELECT * FROM meter_builds LIMIT 0").description]
        assert cols == ["build_id", "gaps_json", "changed", "finished_at"]
        idx = db.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND name='meter_builds_changed'"
        ).fetchone()
        assert idx is not None and "WHERE changed=1" in idx[0]
        # CHECK constraint rejects changed outside {0, 1}.
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO meter_builds VALUES (1, '[]', 2, 100.0)")

        # EXPLAIN QUERY PLAN uses partial index meter_builds_changed.
        plan = "\n".join(
            str(r[3])
            for r in db.execute(
                "EXPLAIN QUERY PLAN SELECT build_id, gaps_json, changed, finished_at "
                "FROM meter_builds WHERE changed=1 AND build_id>? AND build_id<=? ORDER BY build_id ASC LIMIT ?",
                (0, 10, 5),
            ).fetchall()
        )
        assert "meter_builds_changed" in plan

    # migrate_v8 from v6 creates meter_builds & index atomically at version 8;
    # [ap:40QKKD] rev 5 §2.3: migrate_v9 advances to declared version 9 before connect().
    legacy = tmp_path / "v6.sqlite"
    raw = sqlite3.connect(legacy)
    raw.execute("CREATE TABLE programs (id TEXT PRIMARY KEY, name TEXT, kind TEXT, attribution TEXT)")
    raw.execute("PRAGMA user_version = 6")
    raw.commit()
    raw.close()
    res = usage_db_store.migrate_v8(legacy)
    assert res["migrated"] is True and res["version"] == 8

    class _EmptyRoom:
        def session(self, *_args, **_kwargs):
            pytest.fail("empty legacy ingest_sessions must not read Room.session")

    res9 = usage_db_store.migrate_v9(legacy, _EmptyRoom())
    assert res9["migrated"] is True and res9["version"] == 9
    with usage_db_store.connect(legacy, readonly=True) as db:
        assert db.execute("SELECT count(*) FROM meter_builds").fetchone()[0] == 0


def test_record_meter_build_and_meter_builds_after_semantics(tmp_path: Path):
    """changed=1 iff nonempty and different from predecessor; meter_builds_after pages strictly in order."""
    gap_a = json.dumps([{"key": "a", "kind": "unregistered_route"}], separators=(",", ":"))
    gap_b = json.dumps([{"key": "b", "kind": "unregistered_route"}], separators=(",", ":"))

    with usage_db_store.connect(tmp_path / "usage.sqlite") as db:
        r1 = usage_db_store.record_meter_build(db, build_id=1, gaps_json="[]", finished_at=10.0)
        r2 = usage_db_store.record_meter_build(db, build_id=2, gaps_json=gap_a, finished_at=20.0)
        r3 = usage_db_store.record_meter_build(db, build_id=3, gaps_json=gap_a, finished_at=30.0)
        r4 = usage_db_store.record_meter_build(db, build_id=4, gaps_json=gap_b, finished_at=40.0)
        r5 = usage_db_store.record_meter_build(db, build_id=5, gaps_json="[]", finished_at=50.0)
        r6 = usage_db_store.record_meter_build(db, build_id=6, gaps_json=gap_b, finished_at=60.0)
        db.commit()
        assert [r["changed"] for r in (r1, r2, r3, r4, r5, r6)] == [0, 1, 0, 1, 0, 1]

        p1 = usage_db_store.meter_builds_after(db, after=0, limit=2, through=6)
        assert [r["build_id"] for r in p1] == [2, 4]
        p2 = usage_db_store.meter_builds_after(db, after=4, limit=2, through=6)
        assert [r["build_id"] for r in p2] == [6]
        p3 = usage_db_store.meter_builds_after(db, after=6, limit=2, through=6)
        assert p3 == []
        # Upper bound through=4 hides build 6.
        bounded = usage_db_store.meter_builds_after(db, after=0, limit=10, through=4)
        assert [r["build_id"] for r in bounded] == [2, 4]


def test_build_writes_meter_builds_at_commit_and_main_passes_through(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """oc_usage_db.build() writes builds+meter_builds atomically, deduplicates identical gap sets, and main() calls after_build(db, through=build_id)."""
    db_path = tmp_path / "usage.sqlite"
    reg_path = tmp_path / "subscriptions.json"
    reg_path.write_text(json.dumps({"schemaVersion": 1, "accounts": []}), encoding="utf-8")

    monkeypatch.setattr(oc_usage_db, "discover_sessions", lambda *a, **k: {})
    monkeypatch.setattr(oc_usage_db, "classify_sessions", lambda *a, **k: {})
    monkeypatch.setattr(oc_usage_db, "ingest_opencode", lambda *a, **k: {})
    monkeypatch.setattr(oc_usage_db, "ingest_neon", lambda *a, **k: {})
    monkeypatch.setattr(usage_db_claude, "ingest_claude", lambda *a, **k: {})
    monkeypatch.setattr(oc_usage_db, "ingest_tap", lambda *a, **k: {})
    monkeypatch.setattr(oc_usage_db, "ingest_proxy_login_observations", lambda *a, **k: {})
    monkeypatch.setattr(oc_usage_db, "ingest_refusals", lambda *a, **k: {})
    monkeypatch.setattr(usage_db_phases, "stamp_phases", lambda *a, **k: {})
    monkeypatch.setattr(usage_db_lines, "label_lines", lambda *a, **k: {})
    monkeypatch.setattr(oc_usage_db, "load_catalog", lambda *a, **k: usage_db_prices.Catalog({}))
    monkeypatch.setattr(oc_usage_db, "seed_prices", lambda *a, **k: None)
    monkeypatch.setattr(oc_usage_db, "price_calls", lambda *a, **k: None)
    monkeypatch.setattr(oc_usage_db, "settle_sessions", lambda *a, **k: {})
    monkeypatch.setattr(oc_usage_db, "retire_tap_files", lambda *a, **k: [])
    monkeypatch.setattr(usage_db_horizon, "run_daily", lambda *a, **k: None)

    args = type("Args", (), {"program": None, "tap": tmp_path / "tap.jsonl"})()
    with usage_db_store.connect(db_path) as db:
        # Build 1: no calls -> empty gaps -> changed=0.
        r1 = oc_usage_db.build(
            db, args, 1000.0, 2000.0, room=object(), sampler=lambda _: {"ok": True}, registry_path=reg_path
        )
        assert r1["build_id"] == 1 and r1["meter_build"]["changed"] == 0

        # Add one uncovered call -> Build 2 has nonempty gap -> changed=1.
        usage_db_store.upsert_call(
            db, {"id": "c1", "session_id": "s1", "timestamp": 1900.0, "provider": "foo", "model": "bar", "usage_known": 1}
        )
        db.commit()
        r2 = oc_usage_db.build(
            db, args, 1500.0, 2100.0, room=object(), sampler=lambda _: {"ok": True}, registry_path=reg_path
        )
        assert r2["build_id"] == 2 and r2["meter_build"]["changed"] == 1

        # Add a second call on the SAME gap -> Build 3 canonical gap set is identical -> changed=0.
        usage_db_store.upsert_call(
            db, {"id": "c2", "session_id": "s1", "timestamp": 2050.0, "provider": "foo", "model": "bar", "usage_known": 1}
        )
        db.commit()
        r3 = oc_usage_db.build(
            db, args, 2000.0, 2200.0, room=object(), sampler=lambda _: {"ok": True}, registry_path=reg_path
        )
        assert r3["build_id"] == 3 and r3["meter_build"]["changed"] == 0

        # Add a different uncovered route -> Build 4 canonical gap set changed -> changed=1.
        usage_db_store.upsert_call(
            db, {"id": "c3", "session_id": "s1", "timestamp": 2150.0, "provider": "baz", "model": "qux", "usage_known": 1}
        )
        db.commit()
        r4 = oc_usage_db.build(
            db, args, 2100.0, 2300.0, room=object(), sampler=lambda _: {"ok": True}, registry_path=reg_path
        )
        assert r4["build_id"] == 4 and r4["meter_build"]["changed"] == 1

    # CLI main(["build", ...]) passes through=build_id to oc_meter_check.after_build.
    seen_after: list[tuple[Path, int]] = []

    def fake_build(db, cli_args, since, until, **kwargs):
        return {"build_id": 42, "quota": {"ok": True}}

    def fake_after_build(path, *, through, **kwargs):
        seen_after.append((Path(path), through))
        return {"through": through, "sent": [], "already_sent": [], "examined": 0, "pages": 0}

    monkeypatch.setattr(oc_usage_db, "build", fake_build)
    monkeypatch.setattr(oc_meter_check, "after_build", fake_after_build)
    rc = oc_usage_db.main(["--db", str(db_path), "build", "--since", "1h"])
    assert rc == 0
    assert seen_after == [(db_path, 42)]


def test_meter_build_retention_reads_config_usage_json_and_fails_loudly_when_absent(tmp_path: Path):
    """config/usage.json configures meter_build_retention_days=30; prune_meter_builds/run_daily prune by finished_at and fail closed when absent/invalid."""
    assert usage_db_horizon.read_meter_build_retention_days() == 30

    # Fail closed on missing file, invalid JSON, missing key, bool, zero/negative.
    with pytest.raises(usage_db_horizon.UsageConfigError, match="usage_config_missing"):
        usage_db_horizon.read_meter_build_retention_days(tmp_path / "missing.json")
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not-json", encoding="utf-8")
    with pytest.raises(usage_db_horizon.UsageConfigError, match="usage_config_invalid"):
        usage_db_horizon.read_meter_build_retention_days(bad_json)
    missing_key = tmp_path / "empty.json"
    missing_key.write_text("{}", encoding="utf-8")
    with pytest.raises(usage_db_horizon.UsageConfigError, match="meter_build_retention_days_missing"):
        usage_db_horizon.read_meter_build_retention_days(missing_key)
    for bad_val in (0, -5, True, "30", 30.5, None):
        bad_cfg = tmp_path / "bad_val.json"
        bad_cfg.write_text(json.dumps({"meter_build_retention_days": bad_val}), encoding="utf-8")
        with pytest.raises(usage_db_horizon.UsageConfigError, match="meter_build_retention_days_invalid"):
            usage_db_horizon.read_meter_build_retention_days(bad_cfg)

    # Prune strictly by owner's finished_at inside run_daily/fold.
    now = 1_800_000_000.0
    day = usage_db_horizon.DAY
    with usage_db_store.connect(tmp_path / "retention.sqlite") as db:
        usage_db_store.record_meter_build(db, build_id=1, gaps_json='[{"key":"a"}]', finished_at=now - 31 * day)
        usage_db_store.record_meter_build(db, build_id=2, gaps_json='[{"key":"b"}]', finished_at=now - 30 * day)
        usage_db_store.record_meter_build(db, build_id=3, gaps_json='[{"key":"c"}]', finished_at=now - 5 * day)
        db.commit()

        plan = usage_db_horizon.fold(db, now=now, apply=False)
        assert plan["would_prune_meter_builds"] == 1
        assert db.execute("SELECT count(*) FROM meter_builds").fetchone()[0] == 3

        # Missing config fails fold/run_daily loudly without deleting anything.
        with pytest.raises(usage_db_horizon.UsageConfigError):
            usage_db_horizon.run_daily(db, now=now, config_path=tmp_path / "no-config.json")
        assert db.execute("SELECT count(*) FROM meter_builds").fetchone()[0] == 3

        applied = usage_db_horizon.run_daily(db, now=now)
        assert applied is not None and applied["ok"] is True
        assert applied["pruned_meter_builds"] == 1
        remaining = [r[0] for r in db.execute("SELECT build_id FROM meter_builds ORDER BY build_id")]
        assert remaining == [2, 3]


def test_build_prices_final_read_calls_before_inspect_meter_db(tmp_path: Path):
    """Proof 1 ([ap:NNUWQ0] §1): oc_usage_db.build prices settle_sessions _final_read calls before inspect_meter_db."""
    now = 1_800_000_000.0
    db_path = tmp_path / "usage.sqlite"
    reg_path = tmp_path / "subscriptions.json"
    reg_path.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "accounts": [
                    {
                        "provider": "neon",
                        "label": "test",
                        "credentials": [{"kind": "local", "id": "test@example.invalid"}],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    tp = tmp_path / "neon_transcript.jsonl"
    step1 = {
        "type": "PLANNER_RESPONSE",
        "source": "MODEL",
        "status": "DONE",
        "step_index": 1,
        "model": "gemini-4-neon-xhigh",
        "created_at": now - 100.0,
        "input_tokens": 100,
        "cache_read_tokens": 900,
        "output_tokens": 20,
    }
    step2 = {
        "type": "PLANNER_RESPONSE",
        "source": "MODEL",
        "status": "DONE",
        "step_index": 2,
        "model": "gemini-4-neon-xhigh",
        "created_at": now - 15.0,
        "input_tokens": 500,
        "cache_read_tokens": 1000,
        "output_tokens": 100,
    }
    tp.write_text(json.dumps(step1) + "\n", encoding="utf-8")

    session_row = {
        "id": "agy-final-read-1",
        "engine": "antigravity",
        "started_at": now - 200.0,
        "transcript_path": str(tp),
        "engine_session_id": "nat-final-read-1",
        "requested_model": "antigravity/gemini-4-neon",
        "effort": "xhigh",
        # [ap:40QKKD] rev 5 §2.3/§6.4: stopped + gone triggers reversible final-read settlement (parked_marked).
        "live_state": "stopped",
        "process": "gone",
        "generation": 1,
        "role": "worker",
        "program": None,
        "seat": None,
        "agent": None,
        "parent": None,
        "socket": None,
        "login": None,
        "label": "agy-final-read-1",
    }

    class _FixtureRoom:
        def sessions_born(self, since, until, *, limit=200, cursor=None):
            del limit, cursor
            items = [dict(session_row)] if since <= session_row["started_at"] < until else []
            return {
                "ok": True,
                "as_of": now,
                "items": items,
                "has_more": False,
                "next_cursor": None,
                "data": {"count": len(items), "items": items},
                "error": None,
            }

        def session(self, sid, *, live=True):
            del live
            if sid == session_row["id"]:
                return {"ok": True, "as_of": now, "data": dict(session_row), "error": None}
            return {"ok": False, "error": {"code": "not_found", "message": sid}}

        def purge(self, _sid):
            return {"ok": False, "error": {"code": "not_found", "message": "not purged"}}

        def proxy_exchanges(self, _sid, *, wire_account_kind=None, states=None, refusal_statuses=None, tx=None):
            del wire_account_kind, states, refusal_statuses, tx
            return {"ok": True, "as_of": now, "items": [], "has_more": False, "next_cursor": None, "error": None}

        def refusals(self, *, since_id=0, limit=200):
            del since_id, limit
            return {"ok": True, "as_of": now, "items": [], "has_more": False, "next_cursor": None, "error": None}

    def _sampler_appends_step2(conn):
        # Initial ingest_neon already ingested step 1; step 2 arrives before settle_sessions._final_read.
        assert conn.execute("SELECT COUNT(*) FROM calls WHERE id='antigravity:nat-final-read-1:1'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM calls WHERE id='antigravity:nat-final-read-1:2'").fetchone()[0] == 0
        with tp.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(step2) + "\n")
        return {"ok": True}

    args = type("Args", (), {"program": None, "tap": tmp_path / "tap.jsonl"})()
    with usage_db_store.connect(db_path) as db:
        receipt = oc_usage_db.build(
            db,
            args,
            now - 300.0,
            now,
            room=_FixtureRoom(),
            catalog_fetcher=lambda _url: {"antigravity": {"models": {}}},
            sampler=_sampler_appends_step2,
            registry_path=reg_path,
        )
        assert receipt["settlement"]["settled"] == 0
        assert receipt["settlement"]["parked_marked"] == 1
        assert receipt["settlement"]["errors"] == []
        c2 = db.execute("SELECT api_proxy_usd FROM calls WHERE id='antigravity:nat-final-read-1:2'").fetchone()
        assert c2 is not None and c2["api_proxy_usd"] is not None and c2["api_proxy_usd"] > 0
        mb = db.execute("SELECT gaps_json, changed FROM meter_builds WHERE build_id=?", (receipt["build_id"],)).fetchone()
        assert json.loads(mb["gaps_json"]) == []
        assert mb["changed"] == 0
        assert receipt["meter_build"]["gaps"] == 0
        assert receipt["meter_build"]["changed"] == 0
        sess = db.execute("SELECT call_count FROM sessions WHERE id='agy-final-read-1'").fetchone()
        assert sess["call_count"] == 2

