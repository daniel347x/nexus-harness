"""Immutable acceptance tests for [ap:J9RX59] rev 2, AT-B01 through AT-B09.

Only the locked requirements are acceptance gates. There is no elapsed-time
assertion on migration: zero body decompressions is the required invariant.
All 36 legacy session columns and legacy DDL are frozen here independently of
the implementation. SQLite files, compressed bodies and Git repos are real.
Future imports occur inside tests, so missing features do not break collection.

Test-only adapters: _invoke supplies context to helper signatures left open;
_turn_rows_in_bundle accepts either embedded or separate session_turns export
records because the brief does not prescribe that JSON-lines envelope. Neither
adapter fabricates metadata or calls a replacement migration/classifier/exporter.
CLI tests call the checkout-local main() reached by oc.sh, not a subprocess of
the production launcher, which deliberately loads published origin/main.
"""
from __future__ import annotations

from argparse import Namespace
import asyncio
from contextlib import closing
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
import gzip
import hashlib
import importlib
import inspect
import json
from pathlib import Path
import re
import sqlite3
import sys
import tomllib
from types import SimpleNamespace
import zlib

import pytest

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(ROOT / "transcription-pane"))
T0 = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc).timestamp()
MS = int(T0 * 1000)
UUID = "11111111-2222-4333-8444-555555555555"
CLAUDE = "cc-" + UUID
NEON = "agy-22222222-3333-4444-8555-666666666666"
OPENCODE = "ses_fixture12345678"
ROLES = ("manager", "conductor", "worker", "helper", "seat", "base",
         "subagent", "standing", "desk", "proxy", "utility")
ALIASES = {
    "manager_fork": "worker", "conductor_fork": "conductor", "seat_fork": "seat",
    "warm": "base", "desk_report": "desk", "claim-writer": "utility",
    "engine-daily": "utility", "boom": "utility", "finder": "utility", "probe": "utility",
}
LEGACY_SESSION_TYPES = (
    ("key", "TEXT PRIMARY KEY NOT NULL"), ("unit_key", "TEXT NOT NULL"),
    ("backend", "TEXT NOT NULL"), ("id", "TEXT NOT NULL"), ("native_uuid", "TEXT"),
    ("program_core", "TEXT"), ("parent_key", "TEXT"), ("kind", "TEXT NOT NULL"),
    ("role", "TEXT"), ("title", "TEXT"), ("chosen_name", "TEXT"), ("socket", "TEXT"),
    ("manager_session", "TEXT"), ("cwd", "TEXT"), ("created_at", "INTEGER NOT NULL"),
    ("first_at", "INTEGER"), ("last_at", "INTEGER NOT NULL"), ("close_reason", "TEXT"),
    ("outcome", "TEXT"), ("cost_usd", "REAL"), ("tokens_json", "TEXT"),
    ("models_json", "TEXT NOT NULL"), ("levels_json", "TEXT NOT NULL"),
    ("turns", "INTEGER NOT NULL"), ("turn_facts_json", "TEXT NOT NULL"),
    ("telemetry_json", "TEXT"), ("source_json", "TEXT NOT NULL"), ("notes_json", "TEXT"),
    ("raw_bytes", "INTEGER NOT NULL"), ("witness", "TEXT NOT NULL"),
    ("body_sha256", "TEXT NOT NULL"), ("body_bytes", "INTEGER NOT NULL"),
    ("archived_at", "INTEGER NOT NULL"), ("pruned_at", "INTEGER"), ("restored_at", "INTEGER"),
    ("archive_version", "INTEGER NOT NULL"),
)
LEGACY_COLUMNS = tuple(n for n, _ in LEGACY_SESSION_TYPES)
NEW_COLUMNS = {"is_subagent", "agent_id", "manager_ordinal", "manager_sub_ordinal"}
TURN_COLUMNS = ("key", "seq", "turn_id", "role", "ts", "origin", "author_kind", "segments_json")
V2_ARCHIVE_DDL = f"""
CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
CREATE TABLE neon_inventory(execution_id TEXT PRIMARY KEY,version INTEGER NOT NULL,body TEXT NOT NULL);
CREATE TABLE sessions({','.join(n + ' ' + t for n, t in LEGACY_SESSION_TYPES)},UNIQUE(backend,id));
CREATE INDEX sessions_unit_last ON sessions(unit_key,last_at);
CREATE INDEX sessions_program ON sessions(program_core);
CREATE INDEX sessions_last ON sessions(last_at);
CREATE TABLE bodies(key TEXT PRIMARY KEY REFERENCES sessions(key),
 codec TEXT NOT NULL CHECK(codec='zlib-json'),body BLOB NOT NULL);
CREATE TABLE units(unit_key TEXT PRIMARY KEY NOT NULL,kind TEXT NOT NULL,program_core TEXT,
 first_at INTEGER NOT NULL,last_at INTEGER NOT NULL,sessions INTEGER NOT NULL,cost_usd REAL,
 backends_json TEXT NOT NULL,sealed_at INTEGER,seal TEXT,telemetry_json TEXT,archived_at INTEGER NOT NULL);
CREATE INDEX units_last ON units(last_at DESC,unit_key DESC);
CREATE TABLE facts(key TEXT PRIMARY KEY,version INTEGER NOT NULL,
 codec TEXT NOT NULL CHECK(codec='zlib-json'),body BLOB NOT NULL,sha256 TEXT NOT NULL);
"""


def _module(name):
    path = SCRIPTS.joinpath(*name.split(".")).with_suffix(".py")
    assert path.is_file(), f"The locked contract requires {path.relative_to(ROOT)}"
    return importlib.import_module(name)


def _invoke(fn, **context):
    args, kwargs = [], {}
    for p in inspect.signature(fn).parameters.values():
        if p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
            continue
        if p.name not in context:
            assert p.default is not p.empty, f"The test adapter needs context for {fn.__qualname__}.{p.name}"
            continue
        if p.kind is p.POSITIONAL_ONLY:
            args.append(context[p.name])
        else:
            kwargs[p.name] = context[p.name]
    return fn(*args, **kwargs)


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _insert(db, table, values):
    return db.execute(f"INSERT INTO {table}({','.join(values)}) VALUES({','.join('?' for _ in values)})",
                      list(values.values()))


def _tables(db):
    return {r[0] for r in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}


def _columns(db, table):
    return {r[1] for r in db.execute(f"PRAGMA table_info({table})")}


def _rejects(db, sql, parameters=()):
    db.execute("SAVEPOINT rejected_value")
    try:
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(sql, parameters)
    finally:
        db.execute("ROLLBACK TO rejected_value")
        db.execute("RELEASE rejected_value")


def _turns():
    return [
        {"seq": 0, "role": "assistant", "ts": MS, "text": "The current source is ready.",
         "id": "answer-one", "model": "fixture-model"},
        {"seq": 1, "role": "user", "ts": MS + 1,
         "text": "Keep the existing paths and use the manifest for identity.", "id": "input-one"},
    ]


def _row(sid=CLAUDE, backend="claude", **changes):
    turns = _turns()
    raw = _json(turns).encode()
    native = sid[3:] if sid.startswith("cc-") else sid[4:] if sid.startswith("agy-") else sid
    value = dict.fromkeys(LEGACY_COLUMNS)
    value.update(
        key=f"{backend}:{sid}", unit_key="program:TE5SN4", backend=backend, id=sid,
        native_uuid=native, program_core="TE5SN4", kind="main", role="manager",
        title="Archive acceptance fixture", chosen_name="Kept chosen name",
        socket="[ap:BIZZD4]", manager_session="Manager-Session-391-b", cwd="/fixture",
        created_at=MS, first_at=MS + 1, last_at=MS + 1000,
        close_reason="Completed normally", outcome="succeeded", cost_usd=1.25,
        tokens_json='{"input":123,"output":45}', models_json='["fixture-model"]',
        levels_json='["high"]', turns=len(turns), turn_facts_json='{"turns":2}',
        telemetry_json='{"total":{"cost":1.25}}', source_json='{"native":true}',
        notes_json='{"kept_note":"Preserve this note"}', raw_bytes=1234,
        witness='{"kind":"acceptance-fixture"}',
        body_sha256=hashlib.sha256(raw).hexdigest(), body_bytes=len(zlib.compress(raw)),
        archived_at=MS + 2000, restored_at=MS - 1, archive_version=3,
    )
    value.update(changes)
    return value


def _put_body(db, row, turns):
    raw = _json(turns).encode()
    db.execute("INSERT INTO bodies VALUES(?,?,?)", (row["key"], "zlib-json", zlib.compress(raw, 6)))


def _put_unit(db, count):
    db.execute("INSERT OR REPLACE INTO units VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", (
        "program:TE5SN4", "program", "TE5SN4", MS, MS + 1000, count, 1.25,
        '["claude","opencode","antigravity"]', None, None, "{}", MS + 2000,
    ))


def _v2_archive(path, *, invalid_identity=False):
    """All legacy columns populated; migration must not even decode the bodies."""
    rows = [
        _row(role="Manager"),
        _row(OPENCODE, "opencode", role="manager_fork", native_uuid=None),
        _row(NEON, "antigravity", role="historical unknown role", manager_session="unparseable Manager title"),
        _row(CLAUDE + "/agent-alpha", kind="subagent", role=None, native_uuid=UUID,
             source_json='{"agentId":"alpha","parentUuid":"' + UUID + '"}'),
        _row("ses_child12345678", "opencode", kind="subagent", role="subagent", native_uuid=None),
        _row("old-display-id", "opencode", key="opencode:ses_keyfallback123456", native_uuid=""),
    ]
    if invalid_identity:
        rows.append(_row("not-a-session", "opencode", key="opencode:invalid-key", native_uuid=None))
    with closing(sqlite3.connect(path)) as db:
        db.executescript(V2_ARCHIVE_DDL)
        db.executemany("INSERT INTO meta VALUES(?,?)",
                       [("schema_version", "2"), ("archive_version", "3"), ("created_at", str(MS))])
        for row in rows:
            _insert(db, "sessions", row)
            _put_body(db, row, _turns())
        _put_unit(db, len(rows))
        db.commit()
    return rows


@pytest.fixture
def env(tmp_path, monkeypatch):
    paths = {key: str(tmp_path / name) for key, name in (
        ("archive_path", "history/archive.sqlite3"), ("export_dir", "exports"),
        ("library_dir", "library"), ("lock_dir", "history-locks"),
        ("originals_dir", "originals"),
    )}
    config = tmp_path / "history-settings.json"
    config.write_text(json.dumps(paths))
    monkeypatch.setenv("OC_SESSION_HISTORY_CONFIG", str(config))
    monkeypatch.setenv("OC_TELEMETRY_DIR", str(tmp_path / "telemetry"))
    settings = _module("oc_history_settings").load()
    Path(paths["archive_path"]).parent.mkdir()
    repo = _module("oc_export_git").Repo(tmp_path / "nexus-data")
    repo.init()
    export_settings = tmp_path / "export-settings.json"
    export_settings.write_text(json.dumps({"repository": str(repo.path)}))
    monkeypatch.setenv("OC_EXPORT_SETTINGS", str(export_settings))
    cfg = {"nexus_data": str(repo.path), "state_dir": str(tmp_path / "memory-state"),
           "index_path": str(tmp_path / "index.sqlite3"), "cache_dir": str(tmp_path / "cache"),
           "stream_roots": {}, "first_fill_days": 7,
           "retention_days": {"1": None, "2": 730, "3": 180, "4": None, "5": 730, "6": None}}
    return Namespace(root=tmp_path, settings=settings, archive=Path(paths["archive_path"]),
                     repo=repo, cfg=cfg)


def _v3_history():
    history = _module("oc_history")
    assert history.SCHEMA_VERSION == 3 and history.ARCHIVE_VERSION == 4
    return history


def _write(history, db, row, env, turns=None):
    reduced = history.Reduced(turns=deepcopy(_turns() if turns is None else turns),
                              witness=_json({"kind": "fixture", "id": row["id"]}),
                              raw_bytes=1234, cost=1.25, tokens={"input": 123})
    assert history.write_session(db, row, reduced, ledger={}, unit_telemetry=None,
                                 settings=env.settings) is True
    return row["key"]


def _turn_rows(db, key):
    return [dict(r) for r in db.execute(
        f"SELECT {','.join(TURN_COLUMNS)} FROM session_turns WHERE key=? ORDER BY seq", (key,))]


def _assert_segments(turn, metadata):
    segments = json.loads(metadata["segments_json"])
    last = 0
    for segment in segments:
        assert set(segment) == {"kind", "start", "end", "item_key"}
        assert segment["kind"] in {"said", "relayed", "pasted", "unsure",
                                   "reply_prefix", "reply_user", "assistant"}
        assert type(segment["start"]) is int and type(segment["end"]) is int
        assert last <= segment["start"] <= segment["end"] <= len(turn["text"])
        assert segment["item_key"] is None or isinstance(segment["item_key"], str)
        last = segment["end"]
    return segments


# AT-B01: exact schema, closed roles, preserved columns and legal OpenCode children.
def test_at_b01_fresh_archive_preserves_all_36_columns_and_adds_four_typed_columns(env):
    history = _v3_history()
    with closing(history.open_archive(env.archive)) as db:
        assert history.meta_get(db, "schema_version") == "3"
        assert len(LEGACY_COLUMNS) == 36
        assert set(LEGACY_COLUMNS) | NEW_COLUMNS <= _columns(db, "sessions")
        assert set(LEGACY_COLUMNS) <= {name for name, _ in history.SESSION_TYPES}
        assert "session_turns" in _tables(db)
        assert set(TURN_COLUMNS) == _columns(db, "session_turns")
        assert set(history.ARCHIVE_ROLES) == set(ROLES)
        actors = tomllib.loads((ROOT / "config/actors.toml").read_text())["author_kinds"]
        assert set(history.TURN_AUTHOR_KINDS) == set(actors["values"]) | {"assistant"}
        indexes = {r[1] for r in db.execute("PRAGMA index_list(sessions)")}
        assert "sessions_manager_ord" in indexes


@pytest.mark.parametrize("column,bad", [
    ("role", "Manager"), ("role", "not-a-role"), ("backend", "other"),
    ("native_uuid", ""), ("native_uuid", None), ("is_subagent", 2),
    ("manager_sub_ordinal", "b"), ("agent_id", "not-a-subagent"),
])
def test_at_b01_session_check_constraints(env, column, bad):
    history = _v3_history()
    with closing(history.open_archive(env.archive)) as db:
        values = _row(manager_session=None)
        values.update(is_subagent=0, agent_id=None, manager_ordinal=None, manager_sub_ordinal=None)
        _insert(db, "sessions", values)
        _rejects(db, f"UPDATE sessions SET {column}=?", (bad,))


def test_at_b01_opencode_subagent_without_agent_id_is_legal(env):
    history = _v3_history()
    with closing(history.open_archive(env.archive)) as db:
        row = _row(OPENCODE, "opencode", kind="subagent", role="subagent",
                   manager_session=None, is_subagent=1, agent_id=None,
                   manager_ordinal=None, manager_sub_ordinal=None)
        _insert(db, "sessions", row)
        assert tuple(db.execute("SELECT is_subagent,agent_id FROM sessions").fetchone()) == (1, None)


@pytest.mark.parametrize("column,bad", [("author_kind", "not-an-author"), ("segments_json", "{invalid"),
                                      ("role", "system"), ("seq", -1)])
def test_at_b01_session_turn_check_constraints(env, column, bad):
    history = _v3_history()
    with closing(history.open_archive(env.archive)) as db:
        row = _row()
        _insert(db, "sessions", row)
        values = {"key": row["key"], "seq": 0, "turn_id": "native-input",
                  "role": "user", "ts": MS, "author_kind": "dan", "segments_json": "[]"}
        values[column] = bad
        _rejects(db, f"INSERT INTO session_turns({','.join(values)}) VALUES({','.join('?' for _ in values)})",
                 list(values.values()))


@pytest.mark.parametrize("raw,expected", [(r, r) for r in ROLES] + [("Manager", "manager")] + list(ALIASES.items()))
def test_at_b01_role_normalizer_has_the_locked_aliases(raw, expected):
    history = _module("oc_history")
    assert callable(getattr(history, "normalize_role", None))
    assert history.normalize_role(raw) == (expected, None)


def test_at_b01_role_normalizer_keeps_empty_and_migration_unknown_distinct():
    history = _module("oc_history")
    assert callable(getattr(history, "normalize_role", None))
    assert history.normalize_role(None) == (None, None)
    assert history.normalize_role("") == (None, None)
    assert history.normalize_role(None, kind="subagent") == ("subagent", None)
    with pytest.raises(ValueError):
        history.normalize_role("new unrecognized live role")
    assert history.normalize_role("old unknown role", migration=True) == ("utility", "old unknown role")


# AT-B02: metadata-only migration, full row preservation and atomic failure.
def test_at_b02_v2_migration_never_decompresses_bodies_and_preserves_all_legacy_values(env, monkeypatch):
    history = _module("oc_history")
    rows = _v2_archive(env.archive)
    with closing(sqlite3.connect(env.archive)) as db:
        before_bodies = dict(db.execute("SELECT key,body FROM bodies"))
    decompressions = []

    def forbidden(body, *args, **kwargs):
        decompressions.append(body)
        pytest.fail("open_archive migration decompressed a historical body")

    with monkeypatch.context() as patch:
        patch.setattr(history.zlib, "decompress", forbidden)
        with closing(history.open_archive(env.archive)) as db:
            assert history.meta_get(db, "schema_version") == "3"
            assert set(LEGACY_COLUMNS) | NEW_COLUMNS <= _columns(db, "sessions")
            assert dict(db.execute("SELECT key,body FROM bodies")) == before_bodies
            migrated = {r["key"]: dict(r) for r in db.execute("SELECT * FROM sessions")}
            assert len(migrated) == len(rows)
            for before in rows:
                after = migrated[before["key"]]
                for column in set(LEGACY_COLUMNS) - {"native_uuid", "role", "manager_session", "notes_json"}:
                    assert after[column] == before[column], f"{before['key']}: lost {column}"
                assert json.loads(after["notes_json"])["kept_note"] == "Preserve this note"
            manager = migrated["claude:" + CLAUDE]
            assert manager["role"] == "manager"
            assert (manager["manager_ordinal"], manager["manager_sub_ordinal"]) == (391, "b")
            assert manager["manager_session"] == "Manager-Session-391-b"
            opencode = migrated["opencode:" + OPENCODE]
            assert opencode["role"] == "worker"
            assert opencode["native_uuid"] == _module("session_ids").parse_session_id(OPENCODE).native_id
            unknown = migrated["antigravity:" + NEON]
            assert unknown["role"] == "utility"
            assert json.loads(unknown["notes_json"])["legacy_role"] == "historical unknown role"
            assert unknown["manager_ordinal"] is None and unknown["manager_sub_ordinal"] is None
            assert unknown["manager_session"] is None
            assert json.loads(unknown["notes_json"])["legacy_manager_session"] == "unparseable Manager title"
            child = migrated["claude:" + CLAUDE + "/agent-alpha"]
            assert child["is_subagent"] == 1 and child["agent_id"] == "alpha"
            oc_child = migrated["opencode:ses_child12345678"]
            assert oc_child["is_subagent"] == 1 and oc_child["agent_id"] is None
            assert migrated["opencode:ses_keyfallback123456"]["native_uuid"] == "ses_keyfallback123456"
            assert "session_turns" in _tables(db)
            assert db.execute("SELECT count(*) FROM session_turns").fetchone()[0] == 0
    assert decompressions == []


def test_at_b02_bad_native_identity_rolls_back_every_schema_and_row_change(env):
    history = _module("oc_history")
    _v2_archive(env.archive, invalid_identity=True)
    with closing(sqlite3.connect(env.archive)) as db:
        before = list(db.iterdump())
    with pytest.raises(ValueError, match="opencode:invalid-key"):
        history.open_archive(env.archive)
    with closing(sqlite3.connect(env.archive)) as db:
        assert list(db.iterdump()) == before
        assert db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "2"
        assert "session_turns" not in _tables(db)


def test_at_b02_readonly_refuses_unmigrated_v2_without_a_fallback(env):
    history = _module("oc_history")
    exception = getattr(history, "ArchiveMigrationRequired", None)
    assert exception is not None and issubclass(exception, RuntimeError)
    _v2_archive(env.archive)
    with pytest.raises(exception):
        history.open_archive(env.archive, readonly=True)
    with closing(sqlite3.connect(env.archive)) as db:
        assert db.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "2"


# AT-B03: live native identity, typed offsets, atomic writes, backfill and recovery.
@pytest.mark.parametrize("sid,backend", [(CLAUDE, "claude"), (NEON, "antigravity"), (OPENCODE, "opencode")])
def test_at_b03_every_live_write_uses_native_id_and_persists_v4_turn_metadata(env, sid, backend):
    history, codec = _v3_history(), _module("session_ids")
    with closing(history.open_archive(env.archive)) as db:
        key = _write(history, db, _row(sid, backend, native_uuid=None), env)
        row = db.execute("SELECT * FROM sessions WHERE key=?", (key,)).fetchone()
        assert row["native_uuid"] == codec.parse_session_id(sid).native_id
        assert row["archive_version"] == 4 and row["role"] == "manager"
        assert (row["manager_ordinal"], row["manager_sub_ordinal"]) == (391, "b")
        turns = json.loads(zlib.decompress(db.execute("SELECT body FROM bodies WHERE key=?", (key,)).fetchone()[0]))
        metadata = _turn_rows(db, key)
        assert len(metadata) == len(turns) == 2
        for turn, stored in zip(turns, metadata):
            assert stored["seq"] == turn["seq"] and stored["turn_id"] == turn["id"]
            assert stored["role"] == turn["role"]
            segments = _assert_segments(turn, stored)
            assert turn["author_kind"] == stored["author_kind"]
            assert turn["segments"] == segments
            assert stored["author_kind"] == ("assistant" if turn["role"] == "assistant" else "dan")
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize("invalid", ["session", "manager"])
def test_at_b03_live_invalid_identity_raises_instead_of_nulling_or_coercing(env, invalid):
    history = _v3_history()
    row = _row("unparseable-live-id", "opencode") if invalid == "session" else _row(manager_session="bad Manager id")
    with closing(history.open_archive(env.archive)) as db:
        with pytest.raises(ValueError) as caught:
            _write(history, db, row, env)
        if invalid == "session":
            assert row["key"] in str(caught.value)
        assert db.execute("SELECT count(*) FROM sessions").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM bodies").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM session_turns").fetchone()[0] == 0


def test_at_b03_session_body_and_turns_share_one_atomic_transaction(env):
    history = _v3_history()
    with closing(history.open_archive(env.archive)) as db:
        db.execute("""CREATE TEMP TRIGGER reject_turn BEFORE INSERT ON session_turns
                      BEGIN SELECT RAISE(ABORT,'Injected turn failure'); END""")
        with pytest.raises(sqlite3.DatabaseError, match="Injected turn failure"):
            _write(history, db, _row(), env)
        for table in ("sessions", "bodies", "session_turns", "units"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0


@pytest.mark.parametrize("bad_segments", [
    [{"kind": "said", "start": -1, "end": 3, "item_key": None}],
    [{"kind": "said", "start": 0, "end": 9999, "item_key": None}],
    [{"kind": "said", "start": 3, "end": 2, "item_key": None}],
    [{"kind": "said", "start": 0, "end": 5, "item_key": None},
     {"kind": "said", "start": 4, "end": 6, "item_key": None}],
])
def test_at_b03_valid_turns_checks_v4_offset_bounds_and_order(bad_segments):
    history = _module("oc_history")
    turn = {"seq": 0, "role": "user", "ts": MS, "text": "A short sentence.",
            "author_kind": "dan", "segments": [
                {"kind": "said", "start": 0, "end": len("A short sentence."), "item_key": None}]}
    assert history.valid_turns([turn]), "A valid V4 control must pass before testing invalid offsets"
    assert not history.valid_turns([{**turn, "segments": bad_segments}])


def test_at_b03_valid_turns_rejects_unknown_author_but_keeps_v1_through_v4():
    history = _module("oc_history")
    legacy = {"seq": 0, "role": "user", "ts": MS, "text": "A short sentence."}
    assert history.valid_turns([legacy])
    v4 = {**legacy, "author_kind": "dan",
          "segments": [{"kind": "said", "start": 0, "end": len(legacy["text"]), "item_key": None}]}
    assert history.valid_turns([v4])
    assert not history.valid_turns([{**v4, "author_kind": "not-a-known-author"}])


def test_at_b03_backfill_turns_cli_populates_legacy_metadata_without_rewriting_bodies(env, capsys):
    history = _v3_history()
    with closing(history.open_archive(env.archive)) as db:
        for number, version in enumerate((1, 2, 3)):
            row = _row(f"ses_legacy1234567{number}", "opencode")
            key = _write(history, db, row, env)
            db.execute("UPDATE sessions SET archive_version=? WHERE key=?", (version, key))
            db.execute("DELETE FROM session_turns WHERE key=?", (key,))
            raw = _json(_turns()).encode()
            db.execute("UPDATE bodies SET body=? WHERE key=?", (zlib.compress(raw, 6), key))
            db.execute("UPDATE sessions SET body_sha256=?,body_bytes=? WHERE key=?",
                       (hashlib.sha256(raw).hexdigest(), len(zlib.compress(raw, 6)), key))
        db.commit()
        before = dict(db.execute("SELECT key,body FROM bodies"))
    # --batch selects transaction batch size, not an invented total-row limit.
    assert history.main(["backfill-turns", "--batch", "1", "--max-seconds", "30"]) == 0
    capsys.readouterr()
    with closing(history.open_archive(env.archive, readonly=True)) as db:
        assert dict(db.execute("SELECT key,body FROM bodies")) == before
        assert db.execute("SELECT count(*) FROM session_turns").fetchone()[0] == 6
        assert {r[0] for r in db.execute("SELECT archive_version FROM sessions")} == {4}


def _turn_rows_in_bundle(lines, key):
    """The locked format allows embedded metadata or its own JSON-lines rows."""
    found = []
    for line in lines:
        if line.get("key") == key and line.get("type") == "session":
            found.extend(line.get("session_turns") or [])
        elif line.get("key") == key and line.get("type") in {"session_turn", "session_turns"}:
            if "rows" in line:
                found.extend(line["rows"])
            else:
                found.append({k: v for k, v in line.items() if k != "type"})
    return found


def test_at_b03_export_and_rebuild_round_trip_full_v3_sessions_and_turn_table(env):
    history = _v3_history()
    with closing(history.open_archive(env.archive)) as db:
        key = _write(history, db, _row(), env)
        before = dict(db.execute("SELECT * FROM sessions WHERE key=?", (key,)).fetchone())
        turn_rows = _turn_rows(db, key)
        outcome = history.export_archive(db, env.settings)
        assert not outcome.get("failed", outcome.get("failures", []))
    images = list(Path(env.settings.export_dir).glob("session-history-*.jsonl.gz"))
    assert len(images) == 1
    with gzip.open(images[0], "rt", encoding="utf-8") as stream:
        lines = [json.loads(line) for line in stream]
    assert lines[0]["schema_version"] == 3 and lines[0]["archive_version"] == 4
    exported_turns = _turn_rows_in_bundle(lines, key)
    assert len(exported_turns) == len(turn_rows)
    assert [r["author_kind"] for r in exported_turns] == [r["author_kind"] for r in turn_rows]
    target = env.root / "restored/archive.sqlite3"
    history.rebuild(env.settings.export_dir, target)
    with closing(history.open_archive(target, readonly=True)) as db:
        assert dict(db.execute("SELECT * FROM sessions WHERE key=?", (key,)).fetchone()) == before
        assert _turn_rows(db, key) == turn_rows
        assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"


def test_at_b03_rebuild_legacy_v2_backup_applies_the_same_metadata_migration(env):
    history = _v3_history()
    row = _row(OPENCODE, "opencode", native_uuid=None, role="manager_fork",
               manager_session="not a Manager identity")
    folder = env.root / "legacy-exports"
    folder.mkdir()
    image = folder / "session-history-2026-12.jsonl.gz"
    with gzip.open(image, "wt", encoding="utf-8") as stream:
        stream.write(_json({"type": "header", "schema_version": 2, "archive_version": 3,
                            "month": "2026-12", "sessions": 1, "units": 0, "through": MS + 2000}) + "\n")
        stream.write(_json({"type": "session", **row, "turns": _turns()}) + "\n")
    target = env.root / "legacy-restored/archive.sqlite3"
    history.rebuild(folder, target)
    with closing(history.open_archive(target, readonly=True)) as db:
        stored = dict(db.execute("SELECT * FROM sessions").fetchone())
        assert stored["native_uuid"] == OPENCODE and stored["role"] == "worker"
        assert stored["manager_ordinal"] is None and stored["manager_sub_ordinal"] is None
        assert json.loads(stored["notes_json"])["legacy_manager_session"] == "not a Manager identity"
        for column in set(LEGACY_COLUMNS) - {"native_uuid", "role", "notes_json", "manager_session", "body_bytes"}:
            assert stored[column] == row[column]
        assert "session_turns" in _tables(db)


# AT-B04: archive role queries and v4 persisted authorship, with live-host casing preserved.
def test_at_b04_v4_ingest_reads_persisted_segments_without_classify_turn(env, monkeypatch):
    history, l1, store = _v3_history(), _module("memory.l1_history"), _module("memory.store")
    text = "Do not index this prefix.\n\nKeep only this persisted trusted sentence."
    start = text.index("Keep only")
    turns = [{"seq": 0, "role": "user", "id": "input-offset", "ts": MS, "text": text}]
    with closing(history.open_archive(env.archive)) as db:
        key = _write(history, db, _row(), env, turns)
        db.execute("UPDATE session_turns SET author_kind='dan',segments_json=? WHERE key=?",
                   (_json([{"kind": "said", "start": start, "end": len(text), "item_key": None}]), key))
        db.commit()
    calls, sql = [], []
    connect = sqlite3.connect

    def traced(*args, **kwargs):
        db = connect(*args, **kwargs)
        db.set_trace_callback(sql.append)
        return db

    def forbidden(*args, **kwargs):
        calls.append(args)
        pytest.fail("V4 ingest reclassified persisted turn metadata")

    monkeypatch.setattr(l1, "classify_turn", forbidden)
    monkeypatch.setattr(l1, "live_turns", lambda *a, **k: [])
    monkeypatch.setattr(l1.sqlite3, "connect", traced)
    with closing(store.open_index(env.cfg["index_path"], cfg=env.cfg)) as index:
        l1.ingest(Namespace(store=index, full=True, now_ms=MS + 10000), env.cfg, archive_path=env.archive)
        words = [r[0] for r in index.execute("SELECT text FROM chunks WHERE class='said'")]
        assert any(text[start:] in value for value in words)
        assert all("Do not index this prefix" not in value for value in words)
    assert calls == []
    queries = [" ".join(s.lower().split()) for s in sql if "from sessions s" in s.lower()]
    assert queries and all("lower(s.role)" not in q for q in queries)
    assert any(re.search(r"s\.role\s*=\s*'manager'", q) for q in queries)


@pytest.mark.parametrize("version,author_kind", [(3, "dan"), (4, "unknown_legacy")])
def test_at_b04_only_legacy_or_unknown_authorship_uses_the_classifier(env, monkeypatch, version, author_kind):
    history, l1, store = _v3_history(), _module("memory.l1_history"), _module("memory.store")
    with closing(history.open_archive(env.archive)) as db:
        key = _write(history, db, _row(), env)
        db.execute("UPDATE sessions SET archive_version=? WHERE key=?", (version, key))
        db.execute("UPDATE session_turns SET author_kind=? WHERE key=? AND role='user'", (author_kind, key))
        if version <= 3:
            db.execute("DELETE FROM session_turns WHERE key=?", (key,))
        db.commit()
    classify, calls = l1.classify_turn, []

    def observed(*args, **kwargs):
        calls.append(args)
        return classify(*args, **kwargs)

    monkeypatch.setattr(l1, "classify_turn", observed)
    monkeypatch.setattr(l1, "live_turns", lambda *a, **k: [])
    with closing(store.open_index(env.cfg["index_path"], cfg=env.cfg)) as index:
        l1.ingest(Namespace(store=index, full=True, now_ms=MS + 10000), env.cfg, archive_path=env.archive)
        assert index.execute("SELECT count(*) FROM docs WHERE level=1").fetchone()[0] == 1
    assert calls


def test_at_b04_preservation_live_neon_host_select_remains_exactly_manager_with_capital_m():
    """Preservation case: the host catalog is not the lowercase archive schema."""
    turns = _module("memory.manager_turns")
    calls = []

    class HostSource:
        def antigravity_list(self, *, role):
            calls.append(role)
            return [{"key": "antigravity:" + NEON, "id": NEON, "role": "Manager",
                     "title": "Host Manager", "created_at": MS, "source_json": "{}"}]

        def antigravity_session(self, record):
            return record

    conversations = turns.AntigravityLive(HostSource()).conversations()
    assert calls == ["Manager"] and len(conversations) == 1
    assert conversations[0].id == NEON


# AT-B05: the four production readers consume the actual typed archive.
def _objects(value):
    if isinstance(value, dict):
        yield value
        for nested in value.values():
            yield from _objects(nested)
    elif isinstance(value, list):
        for nested in value:
            yield from _objects(nested)


def test_at_b05_history_pane_reads_typed_manager_and_subagent_metadata(env):
    history = _v3_history()
    with closing(history.open_archive(env.archive)) as db:
        manager_key = _write(history, db, _row(source_json=_json({
            "execution_id": CLAUDE, "role": "Helper", "state": "complete",
            "labels": {"manager_session": "Manager-Session-999"},
        })), env)
        child_key = _write(history, db, _row(CLAUDE + "/agent-alpha", kind="subagent", role="subagent",
                                           parent_key=manager_key), env)
    pane = importlib.import_module("history_archive")
    reader = pane.HistoryArchive(settings=lambda: env.settings)
    try:
        answer = json.loads(pane.encode_answer(reader.sessions(keys=[manager_key, child_key])))
        members = {r["archived"]["key"]: r for r in _objects(answer)
                   if isinstance(r.get("archived"), dict) and "key" in r["archived"]}
        assert manager_key in members and child_key in members
        manager, child = members[manager_key], members[child_key]
        assert manager["role"] == "manager", "Stored canonical role wins over stale host source_json"
        assert manager.get("managerSession") in {"391-b", "Manager-Session-391-b"}
        assert child["role"] == "subagent" and child["agentId"] == "alpha"
    finally:
        if reader.connection is not None:
            reader.connection.close()


def test_at_b05_view_find_uses_typed_manager_ordinals_not_the_legacy_projection(env):
    history, find = _v3_history(), _module("oc_view_find")
    with closing(history.open_archive(env.archive)) as db:
        _write(history, db, _row(role="conductor", title="[ap:TE5SN4]-001 · Typed archive"), env)
        # A deliberately stale projection proves the reader consumes the typed
        # columns, rather than merely finding the same digits in the old string.
        db.execute("UPDATE sessions SET manager_session='Manager-Session-999'")
        db.commit()
        entry = find.history_programs(db)["TE5SN4"]
        assert entry["ms"] == "391-b" and entry["title"] == "Typed archive"


def test_at_b05_library_history_reads_v3_and_propagates_migration_required(env):
    history, feeds = _v3_history(), _module("engine.meta.feeds")
    with closing(history.open_archive(env.archive)) as db:
        key = _write(history, db, _row(), env)
        db.execute("UPDATE sessions SET pruned_at=?,restored_at=NULL WHERE key=?", (MS + 3000, key))
        db.commit()
    library = feeds.LibraryHistory()
    assert library.session(CLAUDE)["archive_version"] == 4
    assert library.pruned("[ap:TE5SN4]")[0]["id"] == CLAUDE
    assert library.changes(MS, 10)[0]["backend"] == "claude"
    # A second isolated file is v2; the adapter must not turn it into an empty
    # successful reading or silently migrate a read-only request.
    legacy = env.root / "unmigrated.sqlite3"
    _v2_archive(legacy)
    settings = replace(env.settings, archive_path=legacy)
    original_load = _module("oc_history_settings").load
    try:
        _module("oc_history_settings").load = lambda: settings
        with pytest.raises(history.ArchiveMigrationRequired):
            library.session(CLAUDE)
    finally:
        _module("oc_history_settings").load = original_load


def test_at_b05_history_trim_reads_typed_subagent_columns_in_its_archive_inventory(env, monkeypatch):
    history, trim = _v3_history(), _module("history_trim")

    class OfflineAdapter:
        initial_inventory = True
        can_trim_needs_health = False

        def inventory(self, scope):
            return []

        def labels(self, row):
            return {}

        def activity(self, row):
            return row.get("last_at") or MS

        def socket(self, row):
            return None

    adapters = {b: OfflineAdapter() for b in ("claude", "opencode", "antigravity")}
    for backend, adapter in adapters.items():
        adapter.backend = backend
    monkeypatch.setattr(trim, "_trim_adapters", lambda **kwargs: adapters)
    monkeypatch.setattr(trim, "_relay_named", lambda *args: set())
    with closing(history.open_archive(env.archive)) as db:
        _write(history, db, _row("ses_subagent123456", "opencode", kind="subagent", role="subagent"), env)
        plan = trim.plan(MS + 10000, con=db, settings=env.settings, sources=SimpleNamespace(),
                         ledger={}, pins=SimpleNamespace(standing=lambda: {"state": "ok", "pins": {}}),
                         keeps={"conversations": {}, "targets": [], "error": None},
                         program_states={}, exports=SimpleNamespace())
        rows = [r for r in _objects(plan) if r.get("key") == "opencode:ses_subagent123456"]
        assert rows and rows[0]["is_subagent"] == 1
        assert rows[0]["agent_id"] is None and rows[0]["role"] == "subagent"


# Manifest fixtures intentionally separate machine identity from path spelling.
def _unit_manifest(*, core="TE5SN4", folder=None, profile="full", unit_kind="program"):
    folder = folder or f"programs/2026/12/11--{core}--acceptance"
    return {
        "schema": "nexus-export-unit/1", "unit_id": f"[ap:{core}]", "unit_core": core,
        "node_uuid": UUID, "unit_kind": unit_kind,
        "program_profile": profile if unit_kind == "program" else None,
        "layout_mode": "chapters", "folder": folder, "title": "Acceptance unit",
        "created_at": "2026-12-11T12:00:00Z", "created_day_ny": "2026-12-11",
        "updated_at": "2026-12-11T12:01:00Z",
        "card_path": f"{folder}/CARD.md" if unit_kind == "program" else None,
        "book_path": None, "index_path": f"{folder}/README.md",
        "records": [{"path": f"{folder}/chapter.md", "node_uuid": _uuid(3),
                     "ap_id": "[ap:ABC123]", "record_kind": "spec", "export_state": "frozen",
                     "created_at": "2026-12-11T12:00:01Z", "archived_to": None}],
        "docks": [], "artifacts": [],
    }


def _index_manifest(unit):
    return {
        "schema": "nexus-export-index/1", "updated_at": unit["updated_at"],
        "units": {unit["unit_core"]: {
            **{k: unit[k] for k in ("unit_id", "unit_core", "node_uuid", "unit_kind", "program_profile",
                                    "layout_mode", "folder", "card_path", "title", "created_day_ny")},
            "manifest_path": unit["folder"] + "/manifest.json",
        }},
        "artifacts": {},
    }


def _uuid(number):
    return f"{number:08x}-0000-4000-8000-000000000000"


def _commit_files(repo, files, message="Acceptance fixture"):
    with repo.bulk():
        for path, text in files.items():
            repo.write(path, text.encode() if isinstance(text, str) else text)
        repo.add(sorted(files))
        return repo.commit(message + "\n")


def _manifested_repo(env, unit=None):
    unit = unit or _unit_manifest()
    index = _index_manifest(unit)
    _commit_files(env.repo, {
        "manifest.json": json.dumps(index, indent=2, sort_keys=True) + "\n",
        unit["folder"] + "/manifest.json": json.dumps(unit, indent=2, sort_keys=True) + "\n",
        unit["card_path"]: "# The card selected by the manifest\n",
        unit["index_path"]: "# A human readable index\n",
        unit["records"][0]["path"]: "# A plain chapter\n\nManifest backed prose.\n",
    })
    return unit, index


def _spy_record_kind_validator(monkeypatch, manifest, record_kinds):
    validator, calls = record_kinds.is_known_record_kind, []

    def observed(kind, *args, **kwargs):
        calls.append(kind)
        return validator(kind, *args, **kwargs)

    # Both import styles are allowed; the producer API itself remains the oracle.
    for name, value in list(vars(manifest).items()):
        if value is validator:
            monkeypatch.setattr(manifest, name, observed)
    monkeypatch.setattr(record_kinds, "is_known_record_kind", observed)
    return calls


# AT-B06: deterministic stdlib manifest codec using the locked record-kind API.
def test_at_b06_unit_and_root_manifest_round_trip_and_deterministic_dump(env, monkeypatch):
    manifest, kinds = _module("oc_export_manifest"), _module("record_kinds")
    calls = _spy_record_kind_validator(monkeypatch, manifest, kinds)
    unit = _unit_manifest()
    manifest.validate_unit_manifest(unit)
    assert "spec" in calls
    dumped = manifest.dump_manifest(unit)
    assert isinstance(dumped, bytes) and dumped.endswith(b"\n")
    assert dumped == (json.dumps(json.loads(dumped), ensure_ascii=False, indent=2,
                                 sort_keys=True) + "\n").encode()
    index = {"schema": "nexus-export-index/1", "updated_at": unit["updated_at"], "units": {}, "artifacts": {}}
    updated = manifest.upsert_index_entry(index, unit)
    if updated is not None:
        index = updated
    assert index["units"]["TE5SN4"]["folder"] == unit["folder"]
    _commit_files(env.repo, {"manifest.json": manifest.dump_manifest(index),
                            unit["folder"] + "/manifest.json": dumped})
    assert manifest.load_index_manifest(env.repo.path) == index
    assert manifest.load_unit_manifest(env.repo.path, unit["folder"]) == unit
    artifact = manifest.upsert_artifact_entry(index, "REPORT", "reports/2026/12/REPORT")
    if artifact is not None:
        index = artifact
    assert index["artifacts"]["REPORT"]["unit_core"] is None
    assert manifest.unit_ident_for_path(index, unit["folder"] + "/chapter.md") == "TE5SN4"
    nested = _unit_manifest(core="INNER1", folder=unit["folder"] + "/nested-unit")
    updated = manifest.upsert_index_entry(index, nested)
    if updated is not None:
        index = updated
    assert manifest.unit_ident_for_path(index, nested["folder"] + "/chapter.md") == "INNER1"
    assert manifest.unit_ident_for_path(index, unit["folder"] + "-lookalike/chapter.md") is None
    assert manifest.is_manifest_path("manifest.json")
    assert manifest.is_manifest_path(unit["folder"] + "/manifest.json")
    assert not manifest.is_manifest_path(unit["folder"] + "/chapter.md")
    removed = manifest.remove_unit_entry(index, "INNER1")
    if removed is not None:
        index = removed
    assert "INNER1" not in index["units"]


@pytest.mark.parametrize("kind", ["unknown-kind", "question", "notice", "act", "wait"])
def test_at_b06_entry_kinds_and_unknown_strings_are_not_record_kinds(kind):
    manifest = _module("oc_export_manifest")
    unit = _unit_manifest()
    unit["records"][0]["record_kind"] = kind
    with pytest.raises(ValueError):
        manifest.validate_unit_manifest(unit)


@pytest.mark.parametrize("change", ["bad profile", "dock profile", "noncanonical ap", "unknown export state"])
def test_at_b06_rejects_only_the_named_manifest_identity_and_enum_violations(change):
    manifest = _module("oc_export_manifest")
    unit = _unit_manifest()
    if change == "bad profile":
        unit["program_profile"] = "other"
    elif change == "dock profile":
        unit.update(unit_kind="dock", program_profile="full")
    elif change == "noncanonical ap":
        unit["unit_id"] = "[ap:te5sn4]"
    else:
        unit["records"][0]["export_state"] = "archived"
    with pytest.raises(ValueError):
        manifest.validate_unit_manifest(unit)


def test_at_b06_uuid_only_dock_and_all_permitted_program_profiles_are_accepted():
    manifest = _module("oc_export_manifest")
    for profile in ("full", "quick"):
        manifest.validate_unit_manifest(_unit_manifest(profile=profile))
    dock = _unit_manifest(core="11111111", folder="docks/11111111--uuid-dock", unit_kind="dock")
    dock["unit_id"] = None
    manifest.validate_unit_manifest(dock)


def test_at_b06_dump_sorts_records_docks_and_artifacts_deterministically():
    manifest = _module("oc_export_manifest")
    unit = _unit_manifest()
    unit["records"] += [{**unit["records"][0], "path": unit["folder"] + "/a-first.md"}]
    unit["docks"] = [{"path": unit["folder"] + "/z-dock", "node_uuid": _uuid(10),
                      "ap_id": "[ap:DOCKZZ]", "title": "Last dock"},
                     {"path": unit["folder"] + "/a-dock", "node_uuid": _uuid(11),
                      "ap_id": "[ap:DOCKAA]", "title": "First dock"}]
    unit["artifacts"] = [{"ident": ident, "rel_dir": "artifacts/" + ident,
                          "repo_dir": unit["folder"] + "/artifacts/" + ident,
                          "files": ["index.html"], "has_lead": False} for ident in ("ZZZZZZ", "AAAAAA")]
    first = manifest.dump_manifest(unit)
    other = deepcopy(unit)
    for field in ("records", "docks", "artifacts"):
        other[field].reverse()
    assert manifest.dump_manifest(other) == first
    decoded = json.loads(first)
    for field, key in (("records", "path"), ("docks", "path"), ("artifacts", "ident")):
        assert [row[key] for row in decoded[field]] == sorted(row[key] for row in decoded[field])


# A cache-only fake Workflowy source; the export engine and Git are not mocked.
class Source:
    def __init__(self):
        self.nodes = {}

    def add(self, number, name, parent=None, note="", record_kind="spec"):
        node = {"id": _uuid(number), "name": name, "note": note,
                "parent_id": _uuid(parent) if parent is not None else None,
                "priority": number * 100, "createdAt": T0 + number,
                "modifiedAt": T0 + number, "completed": False, "record_kind": record_kind}
        self.nodes[node["id"]] = node
        return node["id"]

    async def records(self, handle):
        if handle.startswith("[ap:"):
            handle = next(n["id"] for n in self.nodes.values() if handle in n["name"])
        result, stack = [], [handle]
        while stack:
            ident = stack.pop()
            result.append(deepcopy(self.nodes[ident]))
            stack += [n["id"] for n in self.nodes.values() if n["parent_id"] == ident]
        return result

    async def render(self, ident, *, alone=False):
        node = self.nodes[ident]
        text = f"# {node['name']}\n\n{node['note']}"
        if not alone:
            for child in sorted(self.nodes.values(), key=lambda n: n["priority"]):
                if child["parent_id"] == ident and not child["completed"]:
                    text += "\n\n" + await self.render(child["id"])
        return text + "\n"

    async def ancestors(self, handle):
        out = []
        while handle in self.nodes:
            node = self.nodes[handle]
            out.append({"id": node["id"], "name": node["name"]})
            handle = node["parent_id"]
        return list(reversed(out))


def _exporter(env, *, quick=False, chapters=True):
    export = _module("oc_export")
    source = Source()
    policy = "```yaml\npolicy:\n  profile: " + ("quick" if quick else "full") + "\n```"
    source.add(0, "Manager-Session-391 #wfy-ns--local")
    source.add(1, "[ap:TE5SN4] Acceptance unit #prog-root", parent=0, note=policy)
    source.add(2, "Card #prog-card", parent=1, note="A durable acceptance card.", record_kind="note")
    source.add(3, "[ap:ABC123] The chapter #prog-spec", parent=1, note="A durable specification.")
    settings = export.Settings(repository=env.repo.path, cap=1 if chapters else 100000, configured=True)
    exporter = export.Exporter(env.repo, source, settings, clock=lambda: T0 + 100,
                               log=lambda *args: None)
    return export, exporter, source


def _export(export, exporter, **kwargs):
    return asyncio.run(exporter.export_unit(export.Unit("program", _uuid(1)), reason="Acceptance export.",
                                           journal_through=None, **kwargs))


def _assert_manifest_commit(repo, commit, core="TE5SN4"):
    root = repo.git("show", f"{commit}:manifest.json")
    index = json.loads(root)
    assert index["schema"] == "nexus-export-index/1"
    entry = index["units"][core]
    unit = json.loads(repo.git("show", f"{commit}:{entry['manifest_path']}"))
    assert unit["schema"] == "nexus-export-unit/1" and unit["unit_core"] == core
    assert entry["folder"] == unit["folder"]
    assert entry["program_profile"] == unit["program_profile"]
    for record in unit["records"]:
        assert repo.git("cat-file", "-e", f"{commit}:{record['path']}", check=False)[0] == 0
    return unit, index


# AT-B07: atomic publication and commit-level manifest consistency at each writer.
def test_at_b07_apply_unit_writes_both_manifests_by_atomic_replace_under_writer_lock(env, monkeypatch):
    export, exporter, source = _exporter(env)
    replacements = []
    import os
    original_replace = os.replace

    def observed_replace(src, dst, *args, **kwargs):
        destination = Path(dst)
        if destination.name == "manifest.json" and env.repo.path in destination.parents:
            assert env.repo._lock is not None, "Manifest publication must hold writer.lock"
            assert Path(src).parent == destination.parent, "Atomic publication uses a same-folder temporary file"
            assert json.loads(Path(src).read_bytes())["schema"] in {"nexus-export-unit/1", "nexus-export-index/1"}
            replacements.append(destination.relative_to(env.repo.path).as_posix())
        return original_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "replace", observed_replace)
    out = _export(export, exporter)
    assert out.error is None, out.error
    assert (env.repo.path / "manifest.json").is_file()
    unit, index = _assert_manifest_commit(env.repo, out.commit)
    assert {"manifest.json", unit["folder"] + "/manifest.json"} <= set(replacements)
    changed = env.repo.git("diff-tree", "--no-commit-id", "--name-only", "-r", out.commit).splitlines()
    assert "manifest.json" in changed and unit["folder"] + "/manifest.json" in changed
    assert unit["layout_mode"] == "chapters"
    assert any(r["node_uuid"] == _uuid(3) and r["record_kind"] == "spec" for r in unit["records"])


def test_at_b07_promotion_updates_folder_and_profile_in_the_same_promotion_commit(env, monkeypatch):
    export, exporter, source = _exporter(env, quick=True)
    first = _export(export, exporter)
    assert first.error is None, first.error
    assert (env.repo.path / "manifest.json").is_file()
    before = env.repo.head()
    source.nodes[_uuid(1)]["note"] = "```yaml\npolicy:\n  profile: full\n```"
    checked, commit = [], env.repo.commit

    def observed_commit(*args, **kwargs):
        assert env.repo._lock is not None
        sha = commit(*args, **kwargs)
        if sha:
            unit, index = _assert_manifest_commit(env.repo, sha)
            checked.append(sha)
            if "promoted" in env.repo.git("show", "-s", "--format=%s", sha):
                assert unit["program_profile"] == "full"
                assert "/quick/" not in unit["folder"]
        return sha

    monkeypatch.setattr(env.repo, "commit", observed_commit)
    out = _export(export, exporter)
    assert out.error is None, out.error
    unit, index = _assert_manifest_commit(env.repo, out.commit)
    assert checked and out.commit != before
    assert unit["program_profile"] == "full" and "/quick/" not in unit["folder"]
    assert not (env.repo.path / first.folder).exists()


def test_at_b07_export_earlier_records_archive_destination_in_the_same_commit(env):
    export, exporter, source = _exporter(env)
    first = _export(export, exporter)
    assert first.error is None, first.error
    assert (env.repo.path / "manifest.json").is_file()
    source.add(20, "[ap:EARLY1] Acceptance unit · earlier record, cut at -001 #wfy-ns--local",
               parent=0, note="Earlier material.")
    source.nodes[_uuid(3)]["parent_id"] = _uuid(20)
    earlier = export.Unit("earlier", _uuid(20), "TE5SN4",
                          program_root=_uuid(1), archive="acceptance-archive.json")
    out = asyncio.run(exporter.export_earlier(earlier, reason="Acceptance archive checkpoint.",
                                            journal_through=None))
    assert out.error is None, out.error
    unit, index = _assert_manifest_commit(env.repo, out.commit)
    record = next(r for r in unit["records"] if r["node_uuid"] == _uuid(3))
    assert record["archived_to"] == "acceptance-archive.json"


def test_at_b07_commit_artifact_updates_root_and_unit_manifests_inside_the_existing_lock(env):
    export, exporter, source = _exporter(env)
    first = _export(export, exporter)
    assert first.error is None, first.error
    assert (env.repo.path / "manifest.json").is_file()
    folder = env.repo.path / first.folder / "artifacts/REPORT"
    folder.mkdir(parents=True)
    (folder / "index.html").write_text("<h1>A report</h1>")
    (folder / "lead.json").write_text('{"lead":"A report with a lead."}\n')
    with env.repo.foreground():
        commit = exporter.commit_artifact(folder, title="Acceptance report", reason="Acceptance artifact.")
    unit, index = _assert_manifest_commit(env.repo, commit)
    artifact = next(a for a in unit["artifacts"] if a["ident"] == "REPORT")
    assert artifact["repo_dir"] == folder.relative_to(env.repo.path).as_posix()
    assert artifact["has_lead"] is True and "index.html" in artifact["files"]
    assert index["artifacts"]["REPORT"]["unit_core"] == "TE5SN4"
    paths = env.repo.git("diff-tree", "--no-commit-id", "--name-only", "-r", commit).splitlines()
    assert "manifest.json" in paths and first.folder + "/manifest.json" in paths


def test_at_b07_manifest_changes_do_not_break_card_only_commit_subjects(env):
    export, exporter, source = _exporter(env)
    layout = _module("oc_export_layout")
    root, _ = layout.build_tree(asyncio.run(source.records(_uuid(1))), _uuid(1))
    changes = ["M\tprograms/2026/12/11--TE5SN4--acceptance/CARD.md",
               "M\tprograms/2026/12/11--TE5SN4--acceptance/manifest.json", "M\tmanifest.json"]
    subject = exporter.message(export.Unit("program", _uuid(1), "TE5SN4"), root, changes,
                               "Acceptance card.", None, []).splitlines()[0]
    assert subject.endswith(" · card")


def test_at_b07_preservation_manifests_are_not_record_churn(env):
    """Preservation case: JSON manifests are not Markdown record files."""
    export = _module("oc_export")
    folder = "programs/2026/12/11--TE5SN4--acceptance"
    assert not export._is_record_path("manifest.json")
    assert not export._is_record_path(folder + "/manifest.json")
    _commit_files(env.repo, {"manifest.json": "{}\n", folder + "/manifest.json": "{}\n"})
    with env.repo.bulk():
        env.repo.remove(["manifest.json", folder + "/manifest.json"])
        env.repo.commit("Remove fixture manifests\n")
    assert export.compute_churn_7d(env.repo)["files"] == 0


def test_at_b07_journal_removals_use_manifest_state_and_never_git_grep(env, monkeypatch):
    export, exporter, source = _exporter(env)
    unit = _unit_manifest()
    live = unit["records"][0]
    live["export_state"] = "live"
    frozen = {**live, "path": unit["folder"] + "/frozen.md", "node_uuid": _uuid(4),
              "ap_id": "[ap:DEF456]", "export_state": "frozen"}
    unit["records"].append(frozen)
    _manifested_repo(env, unit)
    _commit_files(env.repo, {live["path"]: "No machine identity in this human text.\n",
                            frozen["path"]: "No machine identity here either.\n"})
    git = env.repo.git

    def no_grep(*args, **kwargs):
        assert not args or args[0] != "grep", "Record deletion must not rediscover identity with git grep"
        return git(*args, **kwargs)

    monkeypatch.setattr(env.repo, "git", no_grep)
    result = exporter.journaled_removals(unit["folder"], {live["node_uuid"], frozen["node_uuid"]}, {})
    assert result == [live["path"]]


# AT-B08: one-time migration is the only path-decoder owner; live lookup is indexed.
def _pre_manifest_repository(env):
    layout = _module("oc_export_layout")
    full = "programs/2026/12/11--FULL11--full-unit"
    quick = "programs/2026/12/quick/11--QUICK1--quick-unit"
    dock = "docks/DOCK11--exported-dock"
    files = {
        full + "/CARD.md": layout.card_text("FULL11", "Full unit", "full", T0, _uuid(1), "A card."),
        full + "/README.md": layout.with_header(layout.header(_uuid(1), "FULL11", "FULL11", T0, "live"),
                                                "# [ap:FULL11] Full unit\n"),
        full + "/20261211-0700--SPEC11--spec.md": layout.with_header(
            layout.header(_uuid(3), "SPEC11", "FULL11", T0, "frozen"),
            "# [ap:SPEC11] Specification #prog-spec\n\nA durable spec.\n"),
        quick + "/CARD.md": layout.card_text("QUICK1", "Quick unit", "quick", T0, _uuid(10), "A quick card."),
        quick + "/PROGRAM.md": layout.with_header(
            layout.header(_uuid(10), "QUICK1", "QUICK1", T0, "live"),
            "# [ap:QUICK1] Quick unit #prog-root\n\nA quick program.\n"),
        dock + "/PROGRAM.md": layout.with_header(
            layout.header(_uuid(20), "DOCK11", "DOCK11", T0, "live"),
            "# [ap:DOCK11] Exported dock #wfy-ns #git--nexus\n\nA tagged dock.\n"),
        full + "/artifacts/REPORT/index.html": "<h1>Program report</h1>\n",
        "reports/2026/12/SOLO11/index.html": "<h1>Standalone report</h1>\n",
    }
    _commit_files(env.repo, files)
    return full, quick, dock, files


def test_at_b08_manifest_backfill_cli_is_complete_dry_runnable_and_idempotent(env, capsys):
    manifest, export = _module("oc_export_manifest"), _module("oc_export")
    full, quick, dock, files = _pre_manifest_repository(env)
    head = env.repo.head()
    manifest.backfill_from_git(env.repo, dry_run=True)
    assert env.repo.head() == head and not (env.repo.path / "manifest.json").exists()
    assert export.main(["manifest-backfill"]) == 0
    capsys.readouterr()
    index = manifest.load_index_manifest(env.repo.path)
    assert {"FULL11", "QUICK1", "DOCK11"} <= set(index["units"])
    for core, folder, profile in (("FULL11", full, "full"), ("QUICK1", quick, "quick"), ("DOCK11", dock, None)):
        assert index["units"][core]["folder"] == folder
        unit = manifest.load_unit_manifest(env.repo.path, folder)
        assert unit["program_profile"] == profile
        assert unit["unit_kind"] == ("dock" if profile is None else "program")
    assert index["artifacts"]["REPORT"]["unit_core"] == "FULL11"
    assert index["artifacts"]["SOLO11"]["unit_core"] is None
    for path, expected in files.items():
        raw = expected if isinstance(expected, bytes) else expected.encode()
        assert (env.repo.path / path).read_bytes() == raw, "Backfill must not rename or rewrite human-readable files"
    landed = env.repo.head()
    assert landed != head
    manifest.backfill_from_git(env.repo)
    assert env.repo.head() == landed


def test_at_b08_committed_artifact_lookup_is_indexed_and_unlanded_folders_still_work(env, monkeypatch):
    export = _module("oc_export")
    unit, index = _manifested_repo(env)
    committed = unit["folder"] + "/artifacts/REPORT"
    index["artifacts"]["REPORT"] = {"ident": "REPORT", "unit_core": "TE5SN4", "repo_dir": committed}
    _commit_files(env.repo, {"manifest.json": json.dumps(index) + "\n", committed + "/index.html": "<h1>Report</h1>"})
    glob = Path.glob

    def no_glob(self, pattern, *args, **kwargs):
        pytest.fail("A committed artifact must be found by manifest, not a directory glob")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "glob", no_glob)
        assert export.artifact_dir(env.repo.path, "REPORT") == env.repo.path / committed
    unlanded = env.repo.path / unit["folder"] / "artifacts/OPEN11"
    unlanded.mkdir()
    (unlanded / "index.html").write_text("<h1>Not committed yet</h1>")
    assert "OPEN11" not in index["artifacts"]
    assert export.artifact_dir(env.repo.path, "OPEN11") == unlanded
    standalone = env.repo.path / "reports/2026/12/OPEN22"
    standalone.mkdir(parents=True)
    assert export.artifact_dir(env.repo.path, "OPEN22") == standalone


# AT-B09: consumers read manifests, never paths or scalar frontmatter as schema.
def test_at_b09_proxy_context_selects_the_card_from_the_root_manifest_without_ls_files(env, monkeypatch):
    desk, store = _module("oc_desk"), _module("memory.store")
    unit, index = _manifested_repo(env, _unit_manifest(folder="programs/2026/12/11--OTHER1--misleading"))
    original_git = desk.git

    def no_ls_files(repository, *args, **kwargs):
        assert "ls-files" not in args, "proxy_context must use the manifest card_path"
        return original_git(repository, *args, **kwargs)

    monkeypatch.setattr(desk, "git", no_ls_files)
    with closing(store.open_index(env.cfg["index_path"], cfg=env.cfg)) as db:
        text = desk.proxy_context(env.cfg, db, {"program": "[ap:TE5SN4]", "bar": [1, 2], "questions": []},
                                  now_ms=MS, live_turns=lambda *a, **k: [])
    assert "The card selected by the manifest" in text


def test_at_b09_l3_ingest_uses_manifest_metadata_and_never_indexes_manifest_json(env, monkeypatch):
    l3, store = _module("memory.l3_nexus"), _module("memory.store")
    unit = _unit_manifest(folder="programs/2026/12/11--OTHER1--misleading", profile="quick")
    unit, index = _manifested_repo(env, unit)
    record = unit["records"][0]
    _commit_files(env.repo, {
        record["path"]: "---\nprogram: WRONG1\nstate: live\ncreated: 1999-01-01T00:00:00Z\n---\n\n"
                        "# A plain chapter\n\nUse the manifested metadata for this chapter.\n",
    })

    def forbidden(*args, **kwargs):
        pytest.fail("A manifested record used a live path/frontmatter schema decoder")

    async def no_streams(*args, **kwargs):
        return {}

    monkeypatch.setattr(l3, "program_of", forbidden, raising=False)
    monkeypatch.setattr(l3, "frontmatter", forbidden, raising=False)
    monkeypatch.setattr(l3, "stream_roots", no_streams)
    with closing(store.open_index(env.cfg["index_path"], cfg=env.cfg)) as db:
        l3.ingest(Namespace(store=db, full=True, since=None, now_ms=MS + 10000), env.cfg)
        rows = [dict(r) for r in db.execute("SELECT * FROM docs WHERE level=3")]
        assert rows and all(not r["path"].endswith("manifest.json") for r in rows)
        row = next(r for r in rows if r["path"] == record["path"])
        metadata = json.loads(row["meta_json"])
        assert row["program"] == "[ap:TE5SN4]" and row["kind"] == "spec"
        assert row.get("export_state", row.get("state")) == "frozen"
        assert row["event_ts"] == MS + 1000
        assert metadata["unit_core"] == "TE5SN4"
        assert metadata["unit_id"] == "[ap:TE5SN4]" and metadata["program_profile"] == "quick"
        assert metadata["node_uuid"] == record["node_uuid"] and metadata["record_kind"] == "spec"


def test_at_b09_missing_root_manifest_is_a_named_migration_error_without_path_fallback(env, monkeypatch):
    manifest, l3, store = _module("oc_export_manifest"), _module("memory.l3_nexus"), _module("memory.store")
    exception = getattr(manifest, "ManifestMissingError", None) or getattr(l3, "ManifestMissingError", None)
    assert exception is not None, "The manifest consumer must expose ManifestMissingError"
    _commit_files(env.repo, {"programs/2026/12/11--TE5SN4--legacy/record.md": "# Legacy record\n\nNo manifest.\n"})

    async def no_streams(*args, **kwargs):
        return {}

    monkeypatch.setattr(l3, "stream_roots", no_streams)
    with closing(store.open_index(env.cfg["index_path"], cfg=env.cfg)) as db:
        with pytest.raises(exception, match="manifest-backfill"):
            l3.ingest(Namespace(store=db, full=True, since=None, now_ms=MS), env.cfg)
        assert db.execute("SELECT count(*) FROM docs").fetchone()[0] == 0
