"""Unit 8 O4 locked Meter-check tests (`15-s15:326, 328, 335`; `design/05.01:57`).

Strictly isolated in tmp_path using real Store.open(..., create=True), real state_schema,
real Room.message_by_key, real Mail.send attested as job:usage-db-build against
config/field_ownership.toml, and real usage_db_store.meter_builds. Zero live-store touches.
"""
from __future__ import annotations

import ast
import json
import os
from pathlib import Path

import pytest

from engine import identity
from engine.msg.store import Mail
from engine.room import Room
from engine.state import StateRefused, schema as state_schema
from engine.store import Store
import oc_meter_check as check
import oc_subscriptions as subs
import usage_db_store

_SCRIPTS_DIR = Path(__file__).resolve().parent
_METER_PATH = _SCRIPTS_DIR / "oc_meter_check.py"


def _attest_usage_db_build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Wire kernel cgroup/ns paths in tmp_path so real identity.attested_unit attests job:usage-db-build."""
    ns_link = tmp_path / "cgroup_ns"
    os.symlink(identity.INIT_CGROUP_NS, ns_link)
    cg_file = tmp_path / "cgroup"
    cg_file.write_text("0::/system.slice/usage-db-build.service\n", encoding="utf-8")
    monkeypatch.setattr(identity, "DEFAULT_NS_LINK", ns_link)
    monkeypatch.setattr(identity, "DEFAULT_CGROUP_FILE", cg_file)


def _open_engine_world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Store, Room]:
    engine_dir = tmp_path / "engine"
    engine_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("OC_ENGINE_DIR", str(engine_dir))
    store = Store.open(engine_dir / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    return store, Room.over(store)


def _gap_payload(provider: str, model: str, kind: str = "unregistered_route") -> str:
    key = json.dumps([kind, None, provider, model, ""], separators=(",", ":"))
    return check.canonical_gaps_json(
        [
            {
                "key": key,
                "kind": kind,
                "account": None,
                "provider": provider,
                "model": model,
                "billing_account": "",
                "reason": check.REASONS[kind],
            }
        ]
    )


def test_notice_per_changed_build_gap_set(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Changed build sends one meter-check:<build_id> notice as job:usage-db-build; unchanged sends none; repeat is idempotent; no day key or lone-reader guess."""
    _attest_usage_db_build(tmp_path, monkeypatch)
    store, room = _open_engine_world(tmp_path, monkeypatch)
    usage_path = tmp_path / "usage.sqlite"
    try:
        with usage_db_store.connect(usage_path) as udb:
            # Build 1: nonempty gap set -> changed=1
            r1 = usage_db_store.record_meter_build(
                udb, build_id=1, gaps_json=_gap_payload("prov-a", "model-a"), finished_at=1_800_000_100.0
            )
            # Build 2: identical canonical gap set -> changed=0
            r2 = usage_db_store.record_meter_build(
                udb, build_id=2, gaps_json=_gap_payload("prov-a", "model-a"), finished_at=1_800_000_200.0
            )
            # Build 3: empty gap set -> changed=0
            r3 = usage_db_store.record_meter_build(
                udb, build_id=3, gaps_json="[]", finished_at=1_800_000_300.0
            )
            # Build 4: new nonempty gap set -> changed=1
            r4 = usage_db_store.record_meter_build(
                udb, build_id=4, gaps_json=_gap_payload("prov-b", "model-b"), finished_at=1_800_000_400.0
            )
            udb.commit()
            assert (r1["changed"], r2["changed"], r3["changed"], r4["changed"]) == (1, 0, 0, 1)

        first = check.after_build(usage_path, through=4, store=store, room=room, env={})
        assert first["sent"] == [1, 4]
        assert first["already_sent"] == []

        msgs = store.read("SELECT key, kind, sender, \"to\", delivery, wake, body FROM messages ORDER BY id ASC")
        assert [m["key"] for m in msgs] == ["meter-check:1", "meter-check:4"]
        for m in msgs:
            assert m["kind"] == "notice"
            assert m["sender"] == "job:usage-db-build"
            assert m["to"] == "role:primary"
            assert m["delivery"] == "steer"
            assert m["wake"] == "now"
            assert "2026-" not in m["key"]  # zero UTC-day key

        # Repeat run is strictly idempotent via Room.message_by_key / I-5 key.
        second = check.after_build(usage_path, through=4, store=store, room=room, env={})
        assert second["sent"] == []
        assert second["already_sent"] == [1, 4]
        assert len(store.read("SELECT id FROM messages")) == 2

        # Route coverage ignores call payers; price predicates apply even to covered routes.
        with usage_db_store.connect(usage_path) as udb:
            udb.execute(
                "INSERT INTO calls(id, session_id, timestamp, provider, model, billing_account, api_proxy_usd, usage_known) "
                "VALUES ('c1', 's1', 100.0, 'openai', 'gpt-6.1-sol', NULL, NULL, 1)"
            )
            udb.execute(
                "INSERT INTO calls(id, session_id, timestamp, provider, model, billing_account, api_proxy_usd, usage_known) "
                "VALUES ('c2', 's1', 100.0, 'opencode-go', 'm1', 'go', NULL, 0)"
            )
            udb.commit()
            solo_reader = subs.Account("chatgpt", "personal", "chatgpt:personal", True, None, (), {}, "file")
            ledger_acct = subs.Account(
                "ledger",
                "go",
                "ledger:go",
                True,
                None,
                (),
                {"providers": ["opencode-go"], "limits": {"m1": 60}},
                "file",
            )
            cov = check.check_coverage(udb, [solo_reader, ledger_acct], since=0.0, until=200.0)
            by_kind = {g["kind"]: g for g in cov["gaps"]}
            assert cov["covered_calls"] == 1
            assert set(by_kind) == {"missing_price", "unregistered_route"}
            assert by_kind["missing_price"]["provider"] == "openai"
            assert all(gap["billing_account"] is None for gap in cov["gaps"])
            assert "unknown_usage" not in by_kind
            assert by_kind["unregistered_route"]["calls"] == 1
    finally:
        store.close()


def test_after_build_error_nonzero(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """DB, Room, attestation, and Mail.send errors propagate loudly and CLI exits non-zero (zero swallow)."""
    store, room = _open_engine_world(tmp_path, monkeypatch)
    usage_path = tmp_path / "usage.sqlite"
    try:
        # 1. Invalid through refuses loudly.
        with pytest.raises(ValueError, match="through"):
            check.after_build(usage_path, through=0, store=store, room=room, env={})

        # 2. Missing usage.sqlite fails loudly.
        with pytest.raises(Exception):
            check.after_build(tmp_path / "absent.sqlite", through=1, store=store, room=room, env={})

        # Seed one changed build.
        with usage_db_store.connect(usage_path) as udb:
            usage_db_store.record_meter_build(
                udb, build_id=1, gaps_json=_gap_payload("prov-x", "model-x"), finished_at=1_800_000_100.0
            )
            udb.commit()

        # 3. Room.message_by_key error (other than not_found) raises loudly.
        class _BrokenRoom:
            def message_by_key(self, _key: str):
                return {"ok": False, "error": {"code": "unknown_coverage", "message": "stale build"}}

        with pytest.raises(RuntimeError, match="unknown_coverage"):
            check.after_build(usage_path, through=1, store=store, room=_BrokenRoom(), env={})

        # 4. Unattested caller (missing cgroup attestation) raises StateRefused loudly.
        monkeypatch.setattr(identity, "DEFAULT_NS_LINK", tmp_path / "no-such-ns")
        with pytest.raises(StateRefused) as exc_unattested:
            check.after_build(usage_path, through=1, store=store, room=room, env={})
        assert exc_unattested.value.code == "not_attested"

        # 5. Mail.send error propagates loudly.
        _attest_usage_db_build(tmp_path, monkeypatch)

        def broken_send(self, **kwargs):
            raise RuntimeError("mail_write_failed")

        monkeypatch.setattr(Mail, "send", broken_send)
        with pytest.raises(RuntimeError, match="mail_write_failed"):
            check.after_build(usage_path, through=1, store=store, room=room, env={})

        # 6. CLI --notify exits non-zero loudly on failure.
        rc = check.main(["--db", str(usage_path), "--notify", "--through", "1"])
        assert rc != 0
    finally:
        store.close()


def test_every_changed_build_owed_until_key_exists(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Multi-page cohort (page_limit=2 over 5 changed builds) pages strictly to exhaustion; failed mid-cohort run resumes cleanly on next build."""
    _attest_usage_db_build(tmp_path, monkeypatch)
    store, room = _open_engine_world(tmp_path, monkeypatch)
    usage_path = tmp_path / "usage.sqlite"
    try:
        with usage_db_store.connect(usage_path) as udb:
            # 5 changed builds (ids 1, 2, 4, 5, 7) + unchanged (3, 6) + build 8 above through=7.
            usage_db_store.record_meter_build(udb, build_id=1, gaps_json=_gap_payload("p1", "m1"), finished_at=100.0)
            usage_db_store.record_meter_build(udb, build_id=2, gaps_json=_gap_payload("p2", "m2"), finished_at=200.0)
            usage_db_store.record_meter_build(udb, build_id=3, gaps_json=_gap_payload("p2", "m2"), finished_at=300.0)
            usage_db_store.record_meter_build(udb, build_id=4, gaps_json=_gap_payload("p4", "m4"), finished_at=400.0)
            usage_db_store.record_meter_build(udb, build_id=5, gaps_json=_gap_payload("p5", "m5"), finished_at=500.0)
            usage_db_store.record_meter_build(udb, build_id=6, gaps_json="[]", finished_at=600.0)
            usage_db_store.record_meter_build(udb, build_id=7, gaps_json=_gap_payload("p7", "m7"), finished_at=700.0)
            usage_db_store.record_meter_build(udb, build_id=8, gaps_json=_gap_payload("p8", "m8"), finished_at=800.0)
            udb.commit()

        # Fail on build 4 (3rd changed build, page 2) -> builds 1 & 2 committed, error propagates loudly.
        real_send = Mail.send

        def fail_on_build_4(self, **kwargs):
            if kwargs.get("key") == "meter-check:4":
                raise RuntimeError("transient_send_failure")
            return real_send(self, **kwargs)

        monkeypatch.setattr(Mail, "send", fail_on_build_4)
        with pytest.raises(RuntimeError, match="transient_send_failure"):
            check.after_build(usage_path, through=7, store=store, room=room, env={}, page_limit=2)
        assert [r["key"] for r in store.read("SELECT key FROM messages ORDER BY id ASC")] == [
            "meter-check:1",
            "meter-check:2",
        ]

        # Next run (healthy Mail.send) starts at after=0, pages to exhaustion (3 non-empty pages),
        # skips 1 & 2, sends 4, 5, 7 oldest first, and excludes build 8 (> through=7).
        monkeypatch.setattr(Mail, "send", real_send)
        receipt = check.after_build(usage_path, through=7, store=store, room=room, env={}, page_limit=2)
        assert receipt["pages"] == 3
        assert receipt["examined"] == 5
        assert receipt["already_sent"] == [1, 2]
        assert receipt["sent"] == [4, 5, 7]
        assert [r["key"] for r in store.read("SELECT key FROM messages ORDER BY id ASC")] == [
            "meter-check:1",
            "meter-check:2",
            "meter-check:4",
            "meter-check:5",
            "meter-check:7",
        ]

        # Now through=8 delivers build 8 and leaves earlier keys untouched.
        receipt2 = check.after_build(usage_path, through=8, store=store, room=room, env={}, page_limit=2)
        assert receipt2["sent"] == [8]
        assert receipt2["already_sent"] == [1, 2, 4, 5, 7]
    finally:
        store.close()


def test_no_deleted_room_mail_get_uses_message_by_key():
    """AST + text proof: oc_meter_check uses Room.message_by_key and drops every retired seam."""
    source = _METER_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source)
    forbidden_tokens = (
        "mail_get",
        "_reconcile",
        "meter-check.json",
        "oc_managers",
        "oc_steer",
        "oc_archive_schedule",
        "OC_USAGE_DB",
        "OPEN_STEP_S",
        "OPEN_STEP",
        "record_kind",
        "timeout=180",
        "local_duty",
        "manager_state",
        "run_manager",
        "UNKNOWN_USAGE",
        "unknown_usage",
        "<synthetic>",
        "api_proxy_usd IS NULL",
    )
    for tok in forbidden_tokens:
        assert tok not in source, f"forbidden token {tok!r} found in oc_meter_check.py"

    called_attrs: set[str] = set()
    imported_mods: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            called_attrs.add(node.attr)
        elif isinstance(node, ast.Import):
            imported_mods.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_mods.add(node.module)

    assert "message_by_key" in called_attrs
    assert "mail_get" not in called_attrs
    assert "subprocess" not in imported_mods
    assert "fcntl" not in imported_mods
    assert not (_SCRIPTS_DIR / "test_oc_meter_check.py").exists()


def test_shared_unpriced_predicate_counts_glm_credits_and_keeps_genuine_gap(tmp_path: Path):
    """Proof 2 ([ap:NNUWQ0] §2): one unpriced predicate in usage_db_store counts glm_credits as priced; glm-5.4 still reports."""
    assert hasattr(usage_db_store, "call_unpriced_sql")
    assert usage_db_store.call_unpriced_sql("c") in usage_db_store.LIVE_TOTAL_METRICS
    assert usage_db_store.call_unpriced_sql() in check.UNPRICED

    zai_acct = subs.Account("zai", "main", "zai:main", True, None, (), {}, "file")
    caps = {"zai:main": {"read_usage": True, "quota_kind": "windows", "model_families": ["zai-coding-plan/"]}}
    with usage_db_store.connect(tmp_path / "usage.sqlite") as db:
        db.executemany(
            """INSERT INTO calls(id, session_id, timestamp, provider, model, usage_known, api_proxy_usd, glm_credits, is_final)
               VALUES (?, 's1', 100.0, 'zai-coding-plan', ?, 1, ?, ?, 1)""",
            [
                ("glm53", "glm-5.3", None, 12.5),
                ("glm53f", "glm-5.3-flash", None, 4.0),
                ("glm54", "glm-5.4", None, None),
            ],
        )
        db.commit()
        cov = check.check_coverage(db, [zai_acct], since=0.0, until=200.0, capabilities=caps)
        assert cov["calls"] == 3 and cov["covered_calls"] == 3
        assert len(cov["gaps"]) == 1
        gap = cov["gaps"][0]
        assert gap["kind"] == "missing_price"
        assert gap["provider"] == "zai-coding-plan" and gap["model"] == "glm-5.4"
        assert gap["calls"] == 1 and gap["priced_usd"] is None
        totals = {
            r["id"]: r["unpriced_calls"]
            for r in db.execute("SELECT id, unpriced_calls FROM usage_totals").fetchall()
        }
        assert totals == {"glm53": 0, "glm53f": 0, "glm54": 1}


def test_unknown_usage_retired_while_route_coverage_and_genuine_gap_remain(tmp_path: Path):
    """Proof 3a ([ap:NNUWQ0] §3a): failed/open unknown_usage rows emit no gap; route coverage and glm-5.4 remain."""
    assert not hasattr(check, "UNKNOWN_USAGE")
    assert "unknown_usage" not in check.REASONS
    chatgpt = subs.Account("chatgpt", "personal", "chatgpt:personal", True, None, (), {}, "file")
    zai = subs.Account("zai", "main", "zai:main", True, None, (), {}, "file")
    caps = {
        "chatgpt:personal": {"read_usage": True, "quota_kind": "windows", "model_families": ["openai/"]},
        "zai:main": {"read_usage": True, "quota_kind": "windows", "model_families": ["zai-coding-plan/"]},
    }
    with usage_db_store.connect(tmp_path / "usage.sqlite") as db:
        db.executemany(
            """INSERT INTO calls
               (id, session_id, timestamp, provider, model, usage_known, finish, error_code, is_final, api_proxy_usd, glm_credits)
               VALUES (?, 's1', 100.0, ?, ?, ?, ?, ?, ?, NULL, NULL)""",
            [
                ("err-covered", "openai", "gpt-6.1-sol", 0, "error", "provider.transport", 1),
                ("open-covered", "openai", "gpt-6.1-sol", 0, None, None, 0),
                ("err-uncovered", "mystery", "m1", 0, "error", "provider.transport", 1),
                ("glm54", "zai-coding-plan", "glm-5.4", 1, "stop", None, 1),
            ],
        )
        db.commit()
        cov = check.check_coverage(db, [chatgpt, zai], since=0.0, until=200.0, capabilities=caps)
        assert cov["calls"] == 4 and cov["covered_calls"] == 3
        assert {(g["kind"], g["provider"], g["model"]) for g in cov["gaps"]} == {
            ("unregistered_route", "mystery", "m1"),
            ("missing_price", "zai-coding-plan", "glm-5.4"),
        }


def test_claude_synthetic_stored_as_local_notice_and_excluded_from_meter_check(tmp_path: Path):
    """Proof 3b ([ap:NNUWQ0] §3b): Claude <synthetic> records store call_kind='local_notice' and emit no meter gap."""
    import usage_db_claude

    tp = tmp_path / "claude.jsonl"
    rec = {
        "type": "assistant",
        "uuid": "u-syn-1",
        "timestamp": "2026-12-20T22:00:00Z",
        "isApiErrorMessage": False,
        "message": {
            "id": "msg-syn-1",
            "model": "<synthetic>",
            "role": "assistant",
            "stop_reason": "stop_sequence",
            "usage": {
                "input_tokens": 0,
                "output_tokens": 0,
                "cache_read_input_tokens": 0,
                "cache_creation_input_tokens": 0,
            },
            "content": [{"type": "text", "text": "No response requested."}],
        },
    }
    tp.write_text(json.dumps(rec) + "\n", encoding="utf-8")

    class _ClaudeRoom:
        def session(self, sid, *, live=False):
            del live
            return {
                "ok": True,
                "data": {"id": sid, "transcript_path": str(tp), "generation": 1},
            }

    claude_acct = subs.Account("claude", "work", "claude:work", True, None, (), {}, "file")
    caps = {"claude:work": {"read_usage": True, "quota_kind": "windows", "model_families": ["anthropic/"]}}
    with usage_db_store.connect(tmp_path / "usage.sqlite") as db:
        with db:
            db.execute(
                "INSERT INTO ingest_sessions(session_id, engine, discovered_at, transcript_path) VALUES ('cc-syn', 'claude', 100.0, ?)",
                (str(tp),),
            )
        res = usage_db_claude.ingest_claude(db, _ClaudeRoom())
        assert res["errors"] == []
        row = db.execute("SELECT model, call_kind, usage_known FROM calls").fetchone()
        assert (row["model"], row["call_kind"], row["usage_known"]) == ("<synthetic>", "local_notice", 1)

        ts = db.execute("SELECT timestamp FROM calls").fetchone()[0]
        cov = check.check_coverage(db, [claude_acct], since=ts - 10, until=ts + 10, capabilities=caps)
        assert cov["gaps"] == []
        assert cov["calls"] == 0 and cov["covered_calls"] == 0


def test_neon_checkpoint_excluded_from_meter_check_while_real_null_model_stays_visible(tmp_path: Path):
    """Proof 3c ([ap:NNUWQ0] §3b): Neon v7 and pre-v7 checkpoint rows emit no gap; real null-model planner row still reports."""
    import usage_db_neon

    now = 1_800_000_000.0
    tp = tmp_path / "neon.jsonl"
    ckpt = {
        "type": "CHECKPOINT",
        "source": "SYSTEM",
        "status": "DONE",
        "step_index": 2,
        "created_at": now - 50.0,
        "input_tokens": 500,
        "cache_read_tokens": 200,
        "output_tokens": 40,
    }
    tp.write_text(json.dumps(ckpt) + "\n", encoding="utf-8")

    class _NeonRoom:
        def session(self, sid, *, live=False):
            del live
            return {
                "ok": True,
                "data": {
                    "id": sid,
                    "transcript_path": str(tp),
                    "engine_session_id": "nat-ckpt-1",
                    "program": None,
                    "role": "worker",
                    "generation": 1,
                },
            }

    neon_acct = subs.Account("neon", "test", "neon:test", True, None, (), {}, "file")
    caps = {"neon:test": {"read_usage": True, "quota_kind": "windows", "model_families": ["antigravity/"]}}
    with usage_db_store.connect(tmp_path / "usage.sqlite") as db:
        with db:
            db.execute(
                "INSERT INTO ingest_sessions(session_id, engine, discovered_at, transcript_path, engine_session_id) "
                "VALUES ('agy-ckpt', 'antigravity', ?, ?, 'nat-ckpt-1')",
                (now - 100.0, str(tp)),
            )
        res = usage_db_neon.ingest_neon(db, _NeonRoom())
        assert res["errors"] == []
        # Also seed a pre-v7 checkpoint row (call_kind=NULL, finish='checkpoint', model=NULL).
        with db:
            db.execute(
                """INSERT INTO calls(id, session_id, timestamp, provider, model, call_kind, finish, usage_known, api_proxy_usd)
                   VALUES ('antigravity:legacy:1', 'agy-ckpt', ?, 'antigravity', NULL, NULL, 'checkpoint', 1, NULL)""",
                (now - 40.0,),
            )
        cov = check.check_coverage(db, [neon_acct], since=now - 100.0, until=now, capabilities=caps)
        assert cov["gaps"] == []
        assert cov["calls"] == 0 and cov["covered_calls"] == 0

        # A real planner row with an accidental NULL model is NOT hidden.
        with db:
            db.execute(
                """INSERT INTO calls(id, session_id, timestamp, provider, model, call_kind, finish, usage_known, api_proxy_usd)
                   VALUES ('antigravity:bug:3', 'agy-ckpt', ?, 'antigravity', NULL, 'planner', 'stop', 1, NULL)""",
                (now - 20.0,),
            )
        cov2 = check.check_coverage(db, [neon_acct], since=now - 100.0, until=now, capabilities=caps)
        assert cov2["calls"] == 1 and cov2["covered_calls"] == 1
        assert [(g["kind"], g["provider"], g["model"]) for g in cov2["gaps"]] == [
            ("missing_price", "antigravity", None),
        ]

