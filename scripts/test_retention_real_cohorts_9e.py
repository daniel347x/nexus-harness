"""Locked U9-P13 memory retention cohort tests (Unit 9 9e; integration joins with 9d's file)."""
from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

from memory import retention, store
from memory.claims_store import ClaimsStore

REPO_ROOT = Path(__file__).resolve().parents[1]
DAY_MS = retention.DAY_MS


class _FakeRoom:
    def __init__(self, sessions: dict[str, dict]):
        self._sessions = sessions

    def session(self, sid: str, *, live: bool = True):
        row = self._sessions.get(sid)
        if row is None:
            return {"ok": False, "error": "not_found"}
        return {"ok": True, "data": row}


def _cfg(tmp_path: Path, **extra) -> dict:
    base = {
        "index_path": str(tmp_path / "index.sqlite3"),
        "cache_dir": str(tmp_path / "cache"),
        "state_dir": str(tmp_path / "state"),
        "claims_db_path": str(tmp_path / "state" / "claims.sqlite3"),
        "nexus_data": str(tmp_path / "nexus-data"),
        "engine_store_path": str(tmp_path / "engine.sqlite3"),
        "retention_days": {"2": 730, "3": 180, "4": None, "5": 730, "6": None},
    }
    base.update(extra)
    return base


def _seed_doc(db, *, key: str, level: int, event_ts: int, text: str) -> None:
    meta = {
        "key": key,
        "level": level,
        "author": "dan" if level == 1 else "manager",
        "kind": "turn" if level == 1 else "page",
        "event_ts": event_ts,
        "modified_ts": event_ts,
    }
    if level == 3:
        meta["path"] = f"programs/{key}.md"
    elif level == 4:
        meta["path"] = f"memory/claims/{key}.md"
    elif level == 5:
        meta["path"] = f"desk:{key}"
    db.upsert_doc(meta, [{"seq": 0, "text": text, "class": "said" if level == 1 else "program"}])


def test_mem_prune_keeps_l1_l4_l6_and_claims(tmp_path: Path, capsys):
    """oc.sh mem prune drops aged L2/L3/L5, eligible claim runs, and aged note records while keeping L1/L4/L6 & claims."""
    now_ms = 1_797_360_000_000
    ancient_ms = now_ms - 1000 * DAY_MS  # past L2 (730d), L3 (180d), L5 (730d)
    fresh_ms = now_ms - 10 * DAY_MS
    old_run_ms = now_ms - 60 * DAY_MS

    cfg = _cfg(tmp_path, claims_run_retention_days=30, note_record_retention_days=30)
    db = store.open_index(tmp_path / "index.sqlite3", cfg=cfg)
    try:
        # Index cohorts across all 6 levels: ancient + fresh
        _seed_doc(db, key="h:l1#old", level=1, event_ts=ancient_ms, text="Dan ancient L1 words.")
        _seed_doc(db, key="wf:l2-old", level=2, event_ts=ancient_ms, text="Aged L2 page.")
        _seed_doc(db, key="wf:l2-fresh", level=2, event_ts=fresh_ms, text="Fresh L2 page.")
        _seed_doc(db, key="nx:l3-old", level=3, event_ts=ancient_ms, text="Aged L3 page.")
        _seed_doc(db, key="nx:l3-fresh", level=3, event_ts=fresh_ms, text="Fresh L3 page.")
        _seed_doc(db, key="claim:CLM-20230101-001", level=4, event_ts=ancient_ms, text="Ancient L4 claim.")
        _seed_doc(db, key="ruling:DR-20230101-001", level=5, event_ts=ancient_ms, text="Aged L5 ruling.")
        _seed_doc(db, key="ruling:DR-20261205-001", level=5, event_ts=fresh_ms, text="Fresh L5 ruling.")
        _seed_doc(db, key="wf:l6-old", level=6, event_ts=ancient_ms, text="Ancient L6 curated dock.")
        db.commit()

        # Claims store: mem_claims + mem_claim_topics stay; aged eligible runs leave
        with ClaimsStore(Path(cfg["claims_db_path"])) as cs:
            cs.add_claims(
                [
                    {
                        "item": 1,
                        "topic_title": "Standing Rules",
                        "topic_header": "Permanent authority.",
                        "claim": {
                            "topic": "standing-rules",
                            "heading": "Claims authority stays forever",
                            "body": "Dan ancient L1 words.",
                            "kind": "rule",
                            "scope": "standing",
                            "said_at": "2024-01-01T12:00:00Z",
                            "quotes": [{"ref": "h:l1#old¶0", "text": "Dan ancient L1 words."}],
                        },
                    }
                ],
                day="20240101",
                now_ms=ancient_ms,
            )
            cs.create_run("CW-20260901-123000", state="running", started_at_ms=old_run_ms - 10 * DAY_MS, session_id="cc-old")
            cs.finish_run("CW-20260901-123000", old_run_ms - 10 * DAY_MS + 1000)
            cs.create_run("CW-20261001-123000", state="running", started_at_ms=old_run_ms, session_id="cc-newest")
            cs.finish_run("CW-20261001-123000", old_run_ms + 1000)
            cs.create_run("CW-20261002-123000", state="failed", started_at_ms=old_run_ms, session_id=None, error="err")
            cs.create_run("CW-20261003-123000", state="running", started_at_ms=old_run_ms, session_id="cc-run")
            cs.create_run("CW-20261004-123000", state="timed_out", started_at_ms=old_run_ms, session_id="cc-alive")

        # Note classification & verification JSON records + calls.jsonl (strictly by JSON created_at, zero st_mtime)
        parts_dir = Path(cfg["state_dir"]) / "app-note-parts"
        verif_dir = Path(cfg["state_dir"]) / "app-note-verification"
        parts_dir.mkdir(parents=True)
        verif_dir.mkdir(parents=True)

        old_part = parts_dir / "old-part.json"
        old_part.write_text(json.dumps({"created_at": old_run_ms, "model": "claude-opus-5-5"}), encoding="utf-8")
        # Bump mtime into the future: pruning MUST still drop it using JSON created_at!
        future_s = now_ms / 1000 + 86400
        os.utime(old_part, (future_s, future_s))

        fresh_part = parts_dir / "fresh-part.json"
        fresh_part.write_text(json.dumps({"created_at": fresh_ms, "model": "claude-opus-5-5"}), encoding="utf-8")
        # Push mtime into the past: pruning MUST still keep it using JSON created_at!
        past_s = ancient_ms / 1000
        os.utime(fresh_part, (past_s, past_s))

        unrec_verif = verif_dir / "unrecorded.json"
        unrec_verif.write_text(json.dumps({"model": "claude-opus-5-5"}), encoding="utf-8")
        old_verif = verif_dir / "old-verif.json"
        old_verif.write_text(json.dumps({"created_at": old_run_ms, "model": "claude-opus-5-5"}), encoding="utf-8")

        calls_log = parts_dir / "calls.jsonl"
        calls_log.write_text(
            "\n".join(
                [
                    json.dumps({"created_at": old_run_ms, "model": "claude-opus-5-5", "notes": 1}),
                    json.dumps({"created_at": fresh_ms, "model": "claude-opus-5-5", "notes": 2}),
                    json.dumps({"model": "claude-opus-5-5", "notes": 3}),  # unrecorded created_at -> kept
                ]
            )
            + "\n",
            encoding="utf-8",
        )

        room = _FakeRoom({"cc-alive": {"id": "cc-alive", "engine": "claude", "process": "alive"}})
        result = retention.prune_all(db, cfg, room=room, now_ms=now_ms, dry_run=False)

        # Index: aged L2/L3/L5 gone; fresh L2/L3/L5 and ancient L1/L4/L6 preserved
        assert result["index"]["documents"] == 3
        surviving_keys = {r["key"] for r in db.execute("SELECT key FROM docs").fetchall()}
        assert surviving_keys == {
            "h:l1#old",
            "wf:l2-fresh",
            "nx:l3-fresh",
            "claim:CLM-20230101-001",
            "ruling:DR-20261205-001",
            "wf:l6-old",
        }

        # Claims store: claims & topics intact; eligible aged runs dropped; newest finished/running/alive timed_out kept
        assert set(result["claims_runs"]["run_ids"]) == {"CW-20260901-123000", "CW-20261002-123000"}
        assert result["claims_runs"]["retained_awaiting_drain"] == ["CW-20261004-123000"]
        with ClaimsStore(Path(cfg["claims_db_path"])) as cs:
            assert len(cs.list_claims()) == 1
            assert len(cs.list_topics()) == 1
            assert {r["run_id"] for r in cs.list_runs()} == {
                "CW-20261001-123000",
                "CW-20261003-123000",
                "CW-20261004-123000",
            }

        # Note records: aged dropped, fresh & unrecorded kept
        assert not old_part.exists()
        assert not old_verif.exists()
        assert fresh_part.exists()
        assert unrec_verif.exists()
        assert result["note_records"]["unrecorded_time"] == [str(unrec_verif)]
        assert result["note_records"]["dropped_call_rows"] == 1
        assert result["note_records"]["unrecorded_call_rows"] == 1
        remaining_calls = [json.loads(line) for line in calls_log.read_text(encoding="utf-8").splitlines() if line]
        assert len(remaining_calls) == 2
    finally:
        db.close()


def test_oc_mem_cmd_prune_cli(tmp_path: Path, capsys):
    """CLI handler oc_mem.cmd_prune --dry-run --json (named 9b/wave-19 expected-red on e905dbc46 until oc_view drops oc_binding)."""
    import oc_mem

    cfg = _cfg(tmp_path)
    db = store.open_index(tmp_path / "index.sqlite3", cfg=cfg)
    try:
        rc = oc_mem.cmd_prune(SimpleNamespace(store=db, dry_run=True, json=True), cfg)
        assert rc == 0
        cli_out = json.loads(capsys.readouterr().out)
        assert cli_out["dry_run"] is True
        assert "index" in cli_out and "claims_runs" in cli_out and "note_records" in cli_out
    finally:
        db.close()


def test_no_default_retention_key_drops_nothing(tmp_path: Path):
    """config/memory.json configures both retention keys at 180 days; null or absent keys drop zero claim runs and note records."""
    committed = json.loads((REPO_ROOT / "config/memory.json").read_text(encoding="utf-8"))
    assert "claims_run_retention_days" in committed and committed["claims_run_retention_days"] == 180
    assert "note_record_retention_days" in committed and committed["note_record_retention_days"] == 180

    now_ms = 1_797_360_000_000
    ancient_ms = now_ms - 500 * DAY_MS

    cfg_null = _cfg(tmp_path, claims_run_retention_days=None, note_record_retention_days=None)
    cfg_absent = _cfg(tmp_path)

    with ClaimsStore(Path(cfg_null["claims_db_path"])) as cs:
        cs.create_run("CW-20250101-123000", state="running", started_at_ms=ancient_ms, session_id="cc-1")
        cs.finish_run("CW-20250101-123000", ancient_ms + 1000)
        cs.create_run("CW-20250102-123000", state="failed", started_at_ms=ancient_ms, session_id=None, error="err")

    parts_dir = Path(cfg_null["state_dir"]) / "app-note-parts"
    parts_dir.mkdir(parents=True)
    ancient_part = parts_dir / "ancient.json"
    ancient_part.write_text(json.dumps({"created_at": ancient_ms, "model": "claude-opus-5-5"}), encoding="utf-8")
    calls_log = parts_dir / "calls.jsonl"
    calls_log.write_text(json.dumps({"created_at": ancient_ms, "model": "claude-opus-5-5"}) + "\n", encoding="utf-8")

    db = store.open_index(tmp_path / "index.sqlite3", cfg=cfg_null)
    try:
        for cfg in (cfg_null, cfg_absent):
            res = retention.prune_all(db, cfg, now_ms=now_ms, dry_run=False)
            assert res["claims_runs"]["dropped"] == 0
            assert res["claims_runs"]["why"] == "claims_run_retention_days not configured"
            assert res["note_records"]["dropped"] == 0
            assert res["note_records"]["why"] == "note_record_retention_days not configured"
            assert ancient_part.exists()
            assert len(calls_log.read_text(encoding="utf-8").splitlines()) == 1
            with ClaimsStore(Path(cfg_null["claims_db_path"])) as cs:
                assert len(cs.list_runs()) == 2
    finally:
        db.close()
