"""W5-B.8 private-store, release reconciliation and ready-patch regressions."""
from copy import deepcopy
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

import session_card
from engine import store as stores
from engine.meta import closes
from engine.seats import watch


def test_canonical_live_path_ignores_mutable_homes(tmp_path, monkeypatch):
    home = tmp_path / "account"
    monkeypatch.setattr(stores.pwd, "getpwuid", lambda uid: SimpleNamespace(pw_dir=str(home)))
    monkeypatch.setenv("HOME", str(tmp_path / "wrong-home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "wrong-state"))
    assert stores._canonical_live_path() == home / ".local/state/opencode-companion/engine/engine.sqlite3"


@pytest.mark.parametrize("kind", ["runtime", "worktree", "checkout", "admitted", "bad-root", "corrupt"])
def test_checkout_admission_uses_existing_manifest_authority(tmp_path, monkeypatch, kind):
    root = tmp_path / kind
    (root / "scripts/engine").mkdir(parents=True)
    monkeypatch.setattr(stores, "__file__", str(root / "scripts/engine/store.py"))
    if kind == "worktree":
        (root / ".git").write_text("gitdir: /unused\n")
    elif kind != "runtime":
        (root / ".git").mkdir()
    if kind in ("admitted", "bad-root", "worktree"):
        (root / ".published-source.json").write_text(json.dumps({
            "schema": 1, "repository": "opencode-companion", "remote": "origin", "branch": "main",
            "commit": "a" * 40, "tree": "b" * 40, "mode": "checkout_local",
            "root": str(root if kind != "bad-root" else tmp_path), "checkout": str(root),
        }))
    if kind == "corrupt":
        (root / ".published-source.json").write_text("{")
    assert stores._is_unadmitted_git_checkout() is (kind not in ("runtime", "admitted"))


@pytest.mark.parametrize("detector", ["OC_TEST_ISOLATION", "PYTEST_CURRENT_TEST", "pytest_module"])
def test_live_test_refusal_precedes_any_directory_or_sqlite_write(tmp_path, monkeypatch, detector):
    live = tmp_path / "not-created/engine.sqlite3"
    monkeypatch.setattr(stores, "_canonical_live_path", lambda: live)
    monkeypatch.delenv("OC_TEST_ISOLATION", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delitem(stores.sys.modules, "pytest", raising=False)
    if detector == "pytest_module":
        monkeypatch.setitem(stores.sys.modules, "pytest", object())
    else:
        monkeypatch.setenv(detector, "1")
    monkeypatch.setattr(stores.sqlite3, "connect", lambda *a, **kw: pytest.fail("SQLite must not be opened"))
    with pytest.raises(stores.StoreError, match="live_store_refused_in_test"):
        stores.Store.open(live)
    assert not live.parent.exists()


def test_live_checkout_refusal_and_private_writer_reader_admission(tmp_path, monkeypatch):
    live = tmp_path / "live/engine.sqlite3"
    monkeypatch.setattr(stores, "_canonical_live_path", lambda: live)
    monkeypatch.setattr(stores, "_is_unadmitted_git_checkout", lambda: True)
    monkeypatch.delenv("OC_TEST_ISOLATION", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delitem(stores.sys.modules, "pytest", raising=False)
    with pytest.raises(stores.StoreError, match="live_store_refused_from_checkout"):
        stores.Store.open(live)
    assert not live.parent.exists()
    with stores.Store.open(tmp_path / "private/engine.sqlite3") as private:
        private_path = private.path
    monkeypatch.setattr(stores, "_canonical_live_path", lambda: private_path)
    monkeypatch.setenv("OC_TEST_ISOLATION", "1")
    with stores.Store.reader(private_path) as reader:
        assert reader.read_only
    monkeypatch.delenv("OC_TEST_ISOLATION")
    monkeypatch.setattr(stores, "_is_unadmitted_git_checkout", lambda: False)
    with stores.Store.open(live) as admitted:
        assert admitted.path == live


def test_drop_column_is_owned_schema_only(tmp_path):
    with stores.Store.open(tmp_path / "engine.sqlite3") as store:
        first = ("CREATE TABLE meta_w5b8(id INTEGER PRIMARY KEY, obsolete TEXT)",)
        store.schema("meta.w5b8", (first,))
        store.schema("desk.w5b8", (("CREATE TABLE desk_w5b8(id INTEGER, obsolete TEXT)",),))
        with pytest.raises(stores.WriteRefused):
            with store.write("meta") as tx:
                tx.execute("ALTER TABLE meta_w5b8 DROP COLUMN obsolete")
        with pytest.raises(stores.WriteRefused):
            store.schema("meta.foreign_drop", (("ALTER TABLE desk_w5b8 DROP COLUMN obsolete",),))
        store.schema("meta.w5b8", (first, ("ALTER TABLE meta_w5b8 DROP COLUMN obsolete",)))
        assert [r["name"] for r in store.read("PRAGMA table_info(meta_w5b8)")] == ["id"]
        assert [r["name"] for r in store.read("PRAGMA table_info(desk_w5b8)")] == ["id", "obsolete"]
        # SQLite supplies the source database as arg1 for ALTER TABLE, not db_name.
        store._mode, store._in_schema = ("meta_",), True
        assert store._authorize(stores.sqlite3.SQLITE_ALTER_TABLE, "temp", "meta_w5b8",
                                "obsolete", None) == stores.sqlite3.SQLITE_DENY


def legacy_case():
    from test_engine_closes import close_card, closer, admit, replace_card, T0
    card = close_card("cc-36836725-8ca6-4a7b-81a9-7174a7e71320", generation=3)
    card["process"].update(state="absent", absence_proved=True, unreleased_generations=0)
    card["release"] = None
    store, meta, close, door = closer([card])
    row = admit(close, card["id"], generation=3, now=T0 - 400)
    row = closes._cas(store, row, state="process_absent", absence_proved=1, exited_at=T0 - 400,
                      process_absent_at=T0 - 400, finished_by="already_absent")
    return store, meta, close, door, card, row, replace_card, T0


def test_pre_w1g_absence_settles_and_health_recovers():
    from test_engine_closes import HEALTH
    store, meta, close, door, card, row, replace, now = legacy_case()
    with store:
        result = close._reconcile(row, meta._coverage(), now)
        assert result["state"] == "released" and result["last_error"] is None
        assert result["release_outstanding"] == [] and result["released_at"] == now
        assert closes.health_summary(store, host_health=HEALTH)["host_durability"]["status"] == "ok"
        assert door.calls == []


@pytest.mark.parametrize(("group", "key", "value"), [
    ("process", "state", "unknown"), ("process", "absence_proved", False),
    ("process", "unreleased_generations", 1), ("process", "unreleased_generations", None),
    ("close", "state", "closed"), ("row", "terminate_started_at", 1),
    ("row", "finished_by", "natural_exit"), ("card", "generation", 4),
])
def test_legacy_release_requires_every_positive_condition(group, key, value):
    store, meta, close, door, card, row, replace, now = legacy_case()
    with store:
        if group == "row":
            row = closes._cas(store, row, **{key: value})
        elif group == "card":
            card[key] = value
        else:
            card[group][key] = value
        replace(store, card)
        result = close._reconcile(row, meta._coverage(), now)
        assert result["state"] != "released"


@pytest.mark.parametrize("older", [False, True])
def test_missing_release_has_a_bounded_idempotent_exit(older):
    store, meta, close, door, card, row, replace, now = legacy_case()
    with store:
        card["process"]["unreleased_generations"] = 1
        if older:
            card["generation"] = 4
        replace(store, card)
        row = close._reconcile(row, meta._coverage(), now)
        assert row["state"] == "release_stuck" and row["last_error"] == "release_stuck:witness_missing"
        statements = []
        store.db.set_trace_callback(statements.append)
        repeated = close._reconcile(row, meta._coverage(), now + 5)
        assert repeated == row
        assert not any("UPDATE meta_session_closes" in sql for sql in statements)


def test_close_projection_is_copy_on_write_without_deepcopy(monkeypatch):
    store, meta, close, door, card, row, replace, now = legacy_case()
    with store:
        assessment = session_card.assess(card, now=now)
        original, kept_row = deepcopy(assessment), deepcopy(row)
        monkeypatch.setattr("copy.deepcopy", lambda *a, **kw: pytest.fail("hot path called deepcopy"))
        result = closes.project_assessment(assessment, [row, {**row, "generation": 2}])
        assert result["collection"]["release"]["previous"][0]["generation"] == 2
        assert result is not assessment and result["collection"] is not assessment["collection"]
        assert result["diagnostics"] is not assessment["diagnostics"]
        assert assessment == original and row == kept_row


def test_empty_blocked_cursors_drain_bounded_and_released_retirement_stays_forgotten():
    from test_engine_closes import step
    store, meta, close, door, card, row, replace, now = legacy_case()
    with store:
        # Keep the released session in the candidate page, as the real pre-W1-G incident did.
        with store.write("meta") as tx:
            tx.execute("UPDATE meta_sessions SET state='open' WHERE id=?", (card["id"],))
            for n in range(260):
                closes.index.set_cursor(tx, f"closes.blocked:empty-{n}", "{}", now=now)
        closes._remember(store, "retired:" + card["id"], now - 20, now)
        step(close, now)
        remaining = lambda: store.read(
            "SELECT COUNT(*) FROM meta_cursors WHERE feed GLOB 'closes.blocked:*' AND cursor='{}'")[0][0]
        assert remaining() == 132
        assert closes._memo(store, "retired:" + card["id"]) is None
        step(close, now + 5)
        assert remaining() == 4
        step(close, now + 10)
        assert remaining() == 0
        assert closes._memo(store, "retired:" + card["id"]) is None


def test_watch_findings_batch_is_one_transaction_and_preserves_input():
    from fixtures.w1_fixtures import make_meta_store
    from engine.seats import queue
    with make_meta_store() as store:
        queue.ensure(store)
        updates = {"socket:ses_one": {"misses": 1}, "socket:ses_two": {"misses": 2}}
        before = deepcopy(updates)
        statements = []
        store.db.set_trace_callback(statements.append)
        watch.record_finding(store, updates, at=123)
        assert sum(sql == "BEGIN IMMEDIATE" for sql in statements) == 1
        assert updates == before
        assert watch.findings(store, "socket:")["socket:ses_one"]["at"] == 123
        watch.record_finding(store, {"socket:ses_one": None}, at=124)
        assert set(watch.findings(store, "socket:")) == {"socket:ses_two"}


def test_stored_adapter_overlay_preserves_input_without_deepcopy(monkeypatch):
    from fixtures.w1_fixtures import make_card1
    card = make_card1("cc-12345678-1234-4234-8234-123456789abc")
    row = {"id": card["id"], "card1": card, "version": 9, "session_rowid": 1,
           "record_rowid": 1, "resident": 0, "settled_at": None}
    before = deepcopy(row)
    monkeypatch.setattr("copy.deepcopy", lambda *a, **kw: pytest.fail("stored adapter called deepcopy"))
    projected = session_card.from_claude_row(row, store_identity="private fixture")
    assert projected["process"]["state"] == "unknown"
    assert projected["process"] is not card["process"]
    assert projected["version"] == 9 and row == before


@pytest.mark.parametrize("status", ["dispatched", "running", "continues", "abandoned"])
def test_historical_settlement_rejects_non_landed_status_before_io(status):
    from engine.meta import Meta
    meta = Meta.__new__(Meta)
    # No store or feeds exist: all rejected statuses must fail before touching either.
    with pytest.raises(ValueError, match="done or partial"):
        meta.land_leg("[ap:W5B8]", status=status, outcome="done", settle_historical=True)


@pytest.mark.parametrize("episode,expected", [("none", True), ("closed", True), ("open", False), ("unknown", False)])
def test_historical_frozen_requires_positive_episode_evidence(monkeypatch, episode, expected):
    import asyncio
    from engine.meta import Meta
    meta = Meta.__new__(Meta)
    class Frozen:
        async def call(self, *a):
            return json.dumps({"success": True, "rows": [{"tags": ["frozen"]}]})
    meta._feeds = {"records": SimpleNamespace(_run=lambda fn: asyncio.run(fn(Frozen())))}
    monkeypatch.setattr(meta, "_fresh_session", lambda sid: {
        "facts": {"card1": {"turn": {"state": "idle"}, "episode": {"state": episode}}}})
    assert meta._historical_frozen("[ap:W5B8]", [{"id": "ses_test", "state": "open"}]) is expected


def test_live_looks_up_only_the_requested_ids():
    from engine.meta import Meta
    class NoScan(dict):
        def items(self):
            pytest.fail("Meta._live scanned unrelated rows")
        def __iter__(self):
            pytest.fail("Meta._live scanned unrelated rows")
    meta = Meta.__new__(Meta)
    meta._pending = NoScan({f"ses_{i}": {"id": f"ses_{i}"} for i in range(5000)})
    # rows_complete skips SQL; the call must touch only the requested row keys.
    answer = meta._live(["ses_4"], rows=NoScan({"ses_4": {"id": "ses_4"}}),
                        rows_complete=True, silent=set())
    assert callable(answer)


@pytest.mark.parametrize("target", [
    "queue", "holds", "spikes", "ladders", "directive", "actuation", "report", "price-run",
    "replay", "import-w6", "export-mirrors", "reclaim-artifacts",
])
@pytest.mark.parametrize("listing", [False, True])
def test_allocator_subtype_text_preserves_typed_answers_without_policy_fields(target, listing):
    import oc_room
    row = {"subcommand": target, "key": "fixture", "version": 2}
    answer = {"ok": True, "as_of": 1800000000, "data": {} if listing else row,
              "items": [row] if listing else None, "error": None, "stale": [],
              "has_more": listing, "next_cursor": "next page" if listing else None}
    before = deepcopy(answer)
    text = oc_room.present(answer, "allocator")
    assert target in text and '"version": 2' in text
    assert "session:unbound" not in text and answer == before
    if listing:
        assert "next cursor: next page" in text


@pytest.mark.parametrize("dry_run", [False, True])
def test_allocator_core_set_text_remains_readable(dry_run):
    import oc_room
    answer = {"ok": True, "as_of": 1800000000,
              "data": {"program": "[ap:W5B8]", "state": "active", "closed_families": ["claude"],
                       "policy_version": 2, "dry_run": dry_run}, "items": None, "error": None, "stale": []}
    text = oc_room.present(answer, "allocator")
    assert "[ap:W5B8] · active · closed: claude" in text
    assert ("dry run" in text) is dry_run
