"""Immutable W6-Alloc acceptance: TR6HPD rev 5, Part A §§2, 5, 6, 7, 9.

Fixtures use real on-disk SQLite databases. Missing W6 symbols fail at execution,
not collection. The small signature adapter below does not implement allocator
behavior: it accommodates record-oriented and flat spellings of the contract's
unspecified ``...`` arguments, without dropping any supplied CAS witness.
"""
from __future__ import annotations

import ast
from contextlib import closing, contextmanager
from dataclasses import asdict, fields, is_dataclass
import hashlib
import importlib
import importlib.util
import inspect
import json
from pathlib import Path
import sqlite3
import typing

import pytest

BASE = "fa0fcedf717fa08b0027567ab4cc3edc8453a757"
P, Q, R = "[ap:PROG01]", "[ap:PROG02]", "[ap:PROG03]"
NOW = 1797000000.0
TABLES = frozenset("""
alloc_program_policy alloc_look_state alloc_queue alloc_holds alloc_hold_blockers
alloc_spikes alloc_spike_programs alloc_spike_families alloc_ladders alloc_ladder_rungs
alloc_directives alloc_directive_seats alloc_actuations alloc_price_runs alloc_price_cells
alloc_artifacts alloc_notices
""".split())
LOOK_COLUMNS = frozenset("""
loop_mode loop_frozen acting_on_json last_look_id spend_cursor_at spend_started_at
spend_seen_json ladders_revision budget_revision chatgpt_edge_anchor chatgpt_edge_reset_at
openrouter_dollars_a_day claude_reserve_points_a_day login_stands_json imported_w6_at
""".split())
COLUMNS = {
    "alloc_queue": """queue_key program words note class care state unlined lines_min lines_max lines_fixed
    audit_level audit_final cap_pool cap_kind cap_value cap_unit start_cmd_json sort_order pinned_until
    pinned_directive_id stand_since last_steer_at line_change_at start_attempted started_root
    line_credit_initialized window_ledger_json demand_exposure_json version updated_at updated_by source""",
    "alloc_holds": """hold_id queue_key program state owner_kind held_at release_kind release_at reason_text
    released_at released_by version updated_at updated_by""",
    "alloc_hold_blockers": "hold_id blocker_program",
    "alloc_spikes": """spike_id label starts_at release_by pace state first_spend_at cancelled_at cancelled_by
    note version updated_at updated_by""",
    "alloc_spike_programs": "spike_id program",
    "alloc_spike_families": "spike_id family",
    "alloc_ladders": """ladder_id scope_kind scope_key ladder_name roles_json enabled pinned no_chinese version
    updated_at updated_by source""",
    "alloc_ladder_rungs": "ladder_id tier ordinal agent model effort account route_pool cash_route_ok banned",
    "alloc_directives": """directive_id payload_sha256 look_id program verb disposition supersedes_directive_id
    has_lines lines lines_held_by_dan has_audit_level audit_level has_seats has_closed_families
    closed_families_json has_wait wait_until wait_reason wait_account why rendered_text created_at created_by""",
    "alloc_directive_seats": "directive_id role_or_ladder rank_order agent account slot_count",
    "alloc_actuations": """actuation_id look_id slot kind subject mode submission_state application_state
    directive_id message_id policy_version line_changed seat_changed credit_at_change_json
    line_credit_at_change_json started_root pool selected_account target_account decision_kind decision_sequence
    edge_anchor notice_actuation_id batch_sequence owner_pid owner_start_ticks owner_boot_id child_pid child_pgid
    child_start_ticks child_boot_id resolution_basis error_code detail_json at""",
    "alloc_price_runs": "run_id look_id program seed basis_fingerprint schema_version created_at duration_ms",
    "alloc_price_cells": """cell_id run_id program ladder role agent model effort account pool window_id mean_rate
    p90_rate evidence_label speed_value speed_label fallback_code""",
    "alloc_artifacts": "artifact_id look_id artifact_kind path sha256 size_bytes schema_name reclaim_eligible created_at",
    "alloc_notices": """notice_id look_id scope code state severity subject_program subject_pool subject_seat
    subject_role signature_sha256 observed_count batch_sequence first_seen_at last_seen_at cleared_at
    margin_value headline detail_json""",
}
EVENTS = frozenset(("alloc." + name) for name in """
policy_changed look_recorded queue_changed hold_changed spike_changed ladder_changed
directive_committed actuation_recorded actuation_resolved look_checkpoint_committed
price_run_recorded artifact_registered notice_recorded reconciled
""".split())

# Frozen W1-F2 DDL and decoder, not the implementation under test after migration.
OLD_DDL = (
    """CREATE TABLE alloc_program_policy (
    program TEXT PRIMARY KEY CHECK(program LIKE '[ap:%]'),
    state TEXT NOT NULL DEFAULT 'active' CHECK(state IN ('active','paused','stopped','halted')),
    closed_families TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(closed_families)),
    role_seats TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(role_seats)),
    extra_seats TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(extra_seats)),
    line_summary TEXT, lines_cap INTEGER CHECK(lines_cap IS NULL OR lines_cap >= 0),
    source TEXT NOT NULL CHECK(source IN ('allocator_loop','allocator_seat','manager','dan','seed')),
    updated_by TEXT NOT NULL, updated_at REAL NOT NULL, version INTEGER NOT NULL DEFAULT 1)""",
    """CREATE TABLE alloc_look_state (
    scope TEXT PRIMARY KEY CHECK(scope = '*' OR scope LIKE 'program:[ap:%]'),
    hard_accounts TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(hard_accounts)),
    closed_routes TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(closed_routes)),
    watch_accounts TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(watch_accounts)),
    look_at REAL NOT NULL, version INTEGER NOT NULL DEFAULT 1)""",
)


def api(module="engine.alloc"):
    assert importlib.util.find_spec(module) is not None, f"W6 requires module {module}"
    return importlib.import_module(module)


def need(obj, name):
    value = getattr(obj, name, None)
    assert callable(value), f"W6 requires {getattr(obj, '__name__', type(obj).__name__)}.{name}"
    return value


def call(obj, name, **values):
    """Bind contract values, allowing flat fields or annotated entity records.

    Witnesses are never optional in this adapter. A writer accepting neither a
    named expected_* argument nor **kwargs fails here instead of being tested
    without the witness. No production result or exception is synthesized.
    """
    fn = need(obj, name)
    signature = inspect.signature(fn)
    parameters = signature.parameters
    variadic = any(p.kind == p.VAR_KEYWORD for p in parameters.values())
    aliases = {"expect_version": "expected_version"}
    bound = dict(values)
    for old, new in aliases.items():
        if old in parameters and new in bound and old not in bound:
            bound[old] = bound[new]
    for key in values:
        if key.startswith("expected_") or key == "caller_conductor_session":
            assert key in parameters or variadic or (
                key == "expected_version" and "expect_version" in parameters
            ), f"{name} must accept the {key} witness"
    try:
        hints = typing.get_type_hints(fn)
    except (NameError, TypeError):
        hints = {}
    def record_value(value, annotation):
        if isinstance(value, dict) and isinstance(annotation, type) and is_dataclass(annotation):
            expanded = dict(value)
            for field, encoded in value.items():
                if field.endswith("_json") and isinstance(encoded, str):
                    expanded.setdefault(field.removesuffix("_json"), json.loads(encoded))
            return annotation(**{f.name: expanded[f.name] for f in fields(annotation) if f.name in expanded})
        origin = typing.get_origin(annotation)
        if isinstance(value, (list, tuple)) and origin is not None and typing.get_args(annotation):
            subtype = typing.get_args(annotation)[0]
            converted = [record_value(item, subtype) for item in value]
            return tuple(converted) if isinstance(value, tuple) else converted
        return value
    for key, value in list(bound.items()):
        bound[key] = record_value(value, hints.get(key))
    selected = bound if variadic else {k: v for k, v in bound.items() if k in parameters}
    try:
        signature.bind(**selected)
    except TypeError as error:
        pytest.fail(f"{name} cannot bind the specified contract payload: {error}")
    return fn(**selected)


def owner_operation(writer, table, action, payload, **values):
    """Bind an unspecified CRUD helper by capability, never by a locked name.

    The Conductor approved this seam in Q&A 8IVWXS. Candidate method bodies
    and their local callees must reference the target table and a SQL mutation;
    common semantic names rank candidates but are not required exports. Binding
    is preflight-only: exactly one owner method is called, never trial writes.
    """
    module = importlib.import_module(type(writer).__module__)
    tree = ast.parse(inspect.getsource(module))
    definitions = {n.name: n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    def closure(name):
        pending, seen = [name], set()
        while pending:
            current = pending.pop()
            if current in seen or current not in definitions:
                continue
            seen.add(current)
            for node in ast.walk(definitions[current]):
                if isinstance(node, ast.Call):
                    leaf = node.func.attr if isinstance(node.func, ast.Attribute) else (
                        node.func.id if isinstance(node.func, ast.Name) else "")
                    if leaf in definitions:
                        pending.append(leaf)
        return "\n".join(ast.unparse(definitions[n]) for n in seen)
    row = dict(payload)
    for key, value in payload.items():
        if key.endswith("_json") and isinstance(value, str):
            row.setdefault(key.removesuffix("_json"), json.loads(value))
    supplied = {**row, "table": table, "entity": table.removeprefix("alloc_"),
                "row": row, "record": row, "fields": row, "changes": row, "patch": row,
                "updated_by": "fixture", "source": "dan", "now": NOW, **values}
    # A record-style price/artifact/ladder helper can use its domain noun.
    nouns = {"alloc_price_runs": ("run", "price_run"), "alloc_artifacts": ("artifact",),
             "alloc_queue": ("entry", "queue_entry"), "alloc_holds": ("hold", "hold_record"),
             "alloc_ladders": ("ladder",), "alloc_look_state": ("state", "loop_state", "settings", "budget")}
    for noun in nouns.get(table, ()):
        supplied.setdefault(noun, row)
    aliases = {"queue_key": ("key", "program"), "ladder_id": ("ident", "id"),
               "artifact_id": ("ident", "id"), "run_id": ("ident", "id")}
    for key, names in aliases.items():
        if key in row:
            for name in names:
                supplied.setdefault(name, row[key])
    words = {"create": ("create", "insert", "add", "record", "register", "save", "put", "set", "upsert"),
             "set": ("set", "update", "patch", "save", "put", "configure", "upsert"),
             "remove": ("remove", "delete", "drop")}[action]
    candidates = []
    for name, fn in inspect.getmembers(writer, callable):
        if name.startswith("_") or not any(word in name.lower() for word in words):
            continue
        source = closure(name)
        if table not in source or not any(word in source.upper() for word in ("INSERT", "UPDATE", "DELETE")):
            continue
        signature = inspect.signature(fn)
        variadic = any(p.kind == p.VAR_KEYWORD for p in signature.parameters.values())
        selected = supplied if variadic else {k: v for k, v in supplied.items() if k in signature.parameters}
        if "expected_version" in supplied and "expect_version" in signature.parameters:
            selected["expect_version"] = supplied["expected_version"]
        try:
            signature.bind(**selected)
        except TypeError:
            continue
        noun = table.removeprefix("alloc_").removesuffix("s")
        score = (0 if noun in name.lower() else 1, next(i for i, w in enumerate(words) if w in name.lower()), name)
        candidates.append((score, name))
    assert candidates, f"No bindable Allocator-owned {action} operation for {table}; extend only the test binding seam"
    _, name = min(candidates)
    return call(writer, name, **supplied)


def rows(store, table, where="", args=()):
    return [dict(row) for row in store.read(f"SELECT * FROM {table} {where}", args)]


def insert(store, table, **row):
    """Fixture-only writes through the real prefix authorizer."""
    with store.write("alloc") as tx:
        tx.execute(f"INSERT INTO {table} ({','.join(row)}) VALUES ({','.join('?' for _ in row)})",
                   tuple(row.values()))


@contextmanager
def rolled_back_fixture_write(store):
    """Run one isolated fixture attempt and let Store roll back its transaction."""
    class FixtureRollback(Exception):
        pass
    try:
        with store.write("alloc") as tx:
            yield tx
            raise FixtureRollback
    except FixtureRollback:
        pass


def foreign_key_check(store):
    """Inspect the fixture file without widening Store.read's PRAGMA allowlist."""
    with closing(sqlite3.connect(f"{store.path.as_uri()}?mode=ro", uri=True)) as conn:
        return conn.execute("PRAGMA foreign_key_check").fetchall()


def queue(store, program=P, **extra):
    row = dict(queue_key=program, program=program, updated_at=NOW, updated_by="fixture", source="dan")
    row.update(extra)
    insert(store, "alloc_queue", **row)
    return row


def hold(store, ident="hold-1", program=P, **extra):
    row = dict(hold_id=ident, queue_key=program, program=program, owner_kind="dan",
               held_at=NOW - 10, release_kind="manual", updated_at=NOW, updated_by="fixture")
    row.update(extra)
    insert(store, "alloc_holds", **row)
    return row


def directive(ident="directive-1", **extra):
    row = dict(directive_id=ident, payload_sha256="a" * 64, look_id="look-1", program=P,
               verb="run", disposition="effective", has_lines=1, lines=2,
               why="Dan gives this program two lines.", created_at=NOW, created_by="fixture")
    row.update(extra)
    return row


def actuation(ident="actuation-1", **extra):
    row = dict(actuation_id=ident, look_id="look-1", slot=0, kind="steer", subject=P,
               mode="live", submission_state="planned", application_state="pending", at=NOW)
    row.update(extra)
    return row


def live_mail(store):
    from engine.msg import Mail
    Mail.ensure(store)
    with store.write("msg") as tx:
        tx.execute("INSERT INTO msg_counters(key,value,text_value,updated_at) VALUES ('cutover_state',1,'live',?) "
                   "ON CONFLICT(key) DO UPDATE SET value=1,text_value='live',updated_at=excluded.updated_at",
                   (NOW,))
    return Mail(store, clock=lambda: NOW, spawn=lambda *a, **k: None)


@contextmanager
def database(path, *, old=False):
    from engine.store import Store
    if old:
        path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(path) as conn:
            for sql in OLD_DDL:
                conn.execute(sql)
            conn.execute("INSERT INTO alloc_program_policy(program,source,updated_by,updated_at) "
                         "VALUES (?,'seed','old fixture',?)", (P, NOW - 100))
            conn.execute("INSERT INTO alloc_look_state(scope,look_at,hard_accounts,version) "
                         "VALUES ('*',?,'[\"chatgpt:personal\"]',7)", (NOW - 100,))
    with Store.open(path, create=True) as store:
        writer = api().Allocator(store)
        need(writer, "ensure_schema")()
        yield store, writer


def checkpoint(writer, store, *, now=NOW, **extra):
    old = rows(store, "alloc_look_state", "WHERE scope='*'")[0]
    values = dict(expected_look_version=old["version"], look_id="look-checkpoint", now=now,
                  spend_cursor_at=now, spend_started_at=NOW - 200,
                  spend_seen={"call-1": now - 5}, next_spend_seen={"call-1": now - 5},
                  programs={P: {"window_ledger": {"window-1": {"spent": 4}},
                                "demand_exposure": [[now, 2]]}}, notices=[], artifacts=[])
    return call(writer, "commit_look_checkpoint", **{**values, **extra})


def commit(writer, *, ident="1", **extra):
    d = directive("directive-" + ident)
    a = actuation("actuation-" + ident)
    values = dict(program=P, directive=d, seats=[], actuation=a,
                  directive_id=d["directive_id"], actuation_id=a["actuation_id"],
                  look_id=d["look_id"], slot=a["slot"], verb="run", lines=2,
                  has_lines=True, message_body="Run two lines. This is a one-way display.",
                  message_key="w6-message-" + ident, source="allocator_loop", updated_by="fixture", now=NOW)
    values.update(extra)
    # Fields may be supplied as separate parameters or as their normalized record.
    for key in ("verb", "lines", "has_lines", "why"):
        if key in values:
            values["directive"] = {**values["directive"], key: values[key]}
    return call(writer, "commit_directive_and_notify", **values)


def fingerprint(store):
    tables = [r["name"] for r in store.read("SELECT name FROM sqlite_master WHERE type='table' "
                                          "AND (name LIKE 'alloc_%' OR name LIKE 'msg_%' OR name='engine_events')")]
    return {t: sorted((tuple(r) for r in store.read(f"SELECT * FROM {t}")), key=repr) for t in tables}


def old_decode(row):
    """Execute the original W1-F2 _decode, not a W6 replacement decoder.

    Its look-only dependencies are frozen here as well. The unused policy
    branch is retained verbatim so additive columns exercise the actual old
    decoder's branch and JSON-field intersection.
    """
    import re
    class CoverageError(Exception):
        pass
    def _strings(value, name, *, allowed=None):
        if not isinstance(value, (list, tuple, set, frozenset)) or any(
                not isinstance(v, str) or not v.strip() for v in value):
            raise ValueError(f"{name} must be a list of nonempty strings")
        out = sorted(set(value))
        if allowed is not None and set(out) - allowed:
            raise ValueError(f"{name} has unknown values: {', '.join(sorted(set(out) - allowed))}")
        return out
    def canonical_program(program):
        text = str(program or "").strip().removeprefix("program:")
        match = re.fullmatch(r"\[ap:([A-Za-z0-9]+)\]|([A-Za-z0-9]+)", text, re.I)
        if not match:
            raise ValueError("expected a program AP handle")
        return f"[ap:{(match[1] or match[2]).upper()}]"
    def _scope(value):
        return "*" if value == "*" else "program:" + canonical_program(value)
    def _routes(value):
        if not isinstance(value, dict) or any(not isinstance(k, str) or not k.strip() for k in value):
            raise ValueError("closed_routes must be an account mapping")
        json.dumps(value, allow_nan=False)
        return value
    JSON_FIELDS = frozenset(("closed_families", "role_seats", "extra_seats", "hard_accounts",
                             "closed_routes", "watch_accounts"))
    STATES = frozenset(("active", "paused", "stopped", "halted"))
    SOURCES = frozenset(("allocator_loop", "allocator_seat", "manager", "dan", "seed"))
    FAMILIES = frozenset(("claude", "chatgpt", "grok", "kimi", "glm", "go", "ollama", "cmdcode",
                          "opendesign", "neon", "openrouter"))
    def _seats(value):
        if not isinstance(value, dict) or any(
                not isinstance(k, str) or not k.strip() or not isinstance(v, str) or not v.strip()
                for k, v in value.items()):
            raise ValueError("role_seats must map role names to seat names")
        return {" ".join(k.lower().split()): v for k, v in value.items()}
    # Verbatim _decode from the pinned scripts/engine/alloc/store.py.
    def _decode(row):
        if row is None:
            return None
        out = dict(row)
        try:
            for key in JSON_FIELDS & out.keys():
                out[key] = json.loads(out[key])
            if "program" in out:
                canonical_program(out["program"])
                if out["state"] not in STATES or out["source"] not in SOURCES:
                    raise ValueError("unknown policy enum")
                _strings(out["closed_families"], "closed_families", allowed=FAMILIES)
                _seats(out["role_seats"])
                _strings(out["extra_seats"], "extra_seats")
            else:
                _scope(out["scope"])
                _strings(out["hard_accounts"], "hard_accounts")
                _strings(out["watch_accounts"], "watch_accounts")
                _routes(out["closed_routes"])
        except (ValueError, TypeError, KeyError) as error:
            raise CoverageError(f"invalid allocator row: {error}") from error
        return out
    return _decode(row)


@pytest.mark.parametrize("old", [False, True], ids=["fresh", "W1-F2"])
def test_all_seventeen_tables_additive_migration_and_old_decoder(tmp_path, old):
    with database(tmp_path / "engine.sqlite3", old=old) as (store, writer):
        actual = {r["name"] for r in store.read("SELECT name FROM sqlite_master WHERE type='table' "
                                              "AND name LIKE 'alloc_%'")}
        assert actual == TABLES == set(api().ALLOC_TABLES)
        assert set(api().ALLOC_CORE_TABLES) == {"alloc_program_policy", "alloc_look_state"}
        assert LOOK_COLUMNS <= {r["name"] for r in store.read("PRAGMA table_info(alloc_look_state)")}
        for table, required in COLUMNS.items():
            assert set(required.split()) <= {r["name"] for r in store.read(f"PRAGMA table_info({table})")}, table
        row = rows(store, "alloc_look_state", "WHERE scope='*'")[0]
        assert (row["imported_w6_at"] is None) is old
        if old:
            assert old_decode(row)["hard_accounts"] == ["chatgpt:personal"]
            assert row["version"] == 7
            sql = store.read("SELECT sql FROM sqlite_master WHERE name='alloc_look_state'")[0]["sql"]
            assert "scope = '*' OR scope LIKE 'program:[ap:%]'" in sql
            assert rows(store, "alloc_program_policy")[0]["version"] == 1
        before = fingerprint(store)
        writer.ensure_schema()
        assert fingerprint(store) == before
        assert store.read("PRAGMA foreign_keys")[0][0] == 1
        assert not foreign_key_check(store)


def test_every_table_is_owned_by_alloc_and_event_vocabulary_is_complete(tmp_path):
    from engine.store import ALLOC_KINDS, MODULES, WriteRefused
    with database(tmp_path / "engine.sqlite3") as (store, _):
        assert "alloc" in MODULES and set(ALLOC_KINDS) == EVENTS
        for table in sorted(TABLES):
            with pytest.raises(WriteRefused):
                with store.write("meta") as tx:
                    tx.execute(f"DELETE FROM {table}")
        for row in store.read("SELECT sql FROM sqlite_master WHERE name LIKE '%alloc_%'"):
            assert "json_extract" not in (row["sql"] or "").lower()


@pytest.mark.parametrize("field,bad", [
    ("class", "ordinary"), ("class", "urgent"), ("care", "Careful"), ("care", " x "),
    ("care", ""), ("state", "running"), ("unlined", 2), ("lines_min", -1),
    ("lines_max", -1), ("lines_fixed", -1), ("audit_level", "full"), ("audit_final", 2),
    ("cap_kind", "percent"), ("cap_value", -1), ("cap_unit", "credits"),
    ("start_cmd_json", "{}"), ("window_ledger_json", "[]"), ("demand_exposure_json", "{}"),
    ("start_attempted", 2), ("line_credit_initialized", 2), ("version", 0),
    ("program", "[ap:TOOLONG]"), ("started_root", "not a handle"),
])
def test_queue_sql_checks_are_the_locked_checks(tmp_path, field, bad):
    with database(tmp_path / "engine.sqlite3") as (store, _):
        with pytest.raises(sqlite3.IntegrityError):
            queue(store, **{field: bad})


def test_queue_defaults_unknown_care_and_cap_presence(tmp_path):
    with database(tmp_path / "engine.sqlite3") as (store, _):
        queue(store)
        row = rows(store, "alloc_queue")[0]
        assert (row["class"], row["care"], row["state"]) == ("important", "flexible", "active")
        queue(store, Q, care="future carefulness", **{"class": "background"})
        assert rows(store, "alloc_queue", "WHERE program=?", (Q,))[0]["care"] == "future carefulness"
        for payload in ({"cap_kind": "absolute"}, {"cap_value": 2},
                        {"cap_kind": "absolute", "cap_value": 2}):
            with pytest.raises(sqlite3.IntegrityError):
                queue(store, R, **payload)
        queue(store, R, cap_kind="fraction_of_limit", cap_value=.8, cap_pool="chatgpt", cap_unit="fraction")


@pytest.mark.parametrize("table,base,field,allowed,bad", [
    ("alloc_holds", dict(hold_id="h", queue_key=P, owner_kind="dan", held_at=NOW,
                        updated_at=NOW, updated_by="fixture"), "release_kind",
     ("resume", "manual", "sealed", "at"), ("dan", "time")),
    ("alloc_spikes", dict(spike_id="s", label="A spike", starts_at=NOW, release_by=NOW+100,
                         pace=.5, updated_at=NOW, updated_by="fixture"), "state",
     ("pending", "late", "started", "expired"), ("active", "cancelled")),
    ("alloc_directives", directive(), "verb", ("run", "pause", "halt", "stop"), ("hold", "resume")),
    ("alloc_directives", directive(), "disposition",
     ("proposed", "effective", "superseded", "withdrawn"), ("pending", "applied")),
    ("alloc_directives", directive(has_audit_level=1), "audit_level",
     ("thorough", "standard", "light"), ("full", "none")),
    ("alloc_actuations", actuation(), "mode", ("live", "rehearsal", "dry_run"), ("acting", "test")),
    ("alloc_actuations", actuation(), "submission_state",
     ("planned", "submitted", "sent", "not_sent", "uncertain", "failed", "skipped"), ("delivered",)),
    ("alloc_actuations", actuation(), "application_state",
     ("policy_committed", "mail_delivered", "mail_failed", "applied", "pending", "superseded",
      "not_applicable", "failed"), ("confirmed",)),
])
def test_upstream_enums_accept_all_and_only_named_values(tmp_path, table, base, field, allowed, bad):
    with database(tmp_path / "engine.sqlite3") as (store, _):
        queue(store)
        for value in (*allowed, *bad):
            row = {**base, field: value}
            if table == "alloc_holds" and value == "at":
                row["release_at"] = NOW + 50
            # Sent live steers require their real directive and Mail foreign keys.
            if table == "alloc_actuations" and field == "submission_state" and value in (
                    "submitted", "sent", "uncertain"):
                row["kind"] = "start"
            with rolled_back_fixture_write(store) as tx:
                sql = f"INSERT INTO {table} ({','.join(row)}) VALUES ({','.join('?' for _ in row)})"
                if value in bad:
                    with pytest.raises(sqlite3.IntegrityError):
                        tx.execute(sql, tuple(row.values()))
                else:
                    tx.execute(sql, tuple(row.values()))


@pytest.mark.parametrize("pace,valid", [(0, False), (-.1, False), (1.01, False), (.01, True), (1, True)])
def test_spike_pace_and_empty_family_set(tmp_path, pace, valid):
    with database(tmp_path / "engine.sqlite3") as (store, _):
        payload = dict(spike_id="s", label="Spike for every family", starts_at=NOW, release_by=NOW+10,
                       pace=pace, updated_at=NOW, updated_by="fixture")
        if not valid:
            with pytest.raises(sqlite3.IntegrityError):
                insert(store, "alloc_spikes", **payload)
        else:
            insert(store, "alloc_spikes", **payload)
            assert rows(store, "alloc_spike_families") == []
            with pytest.raises(sqlite3.IntegrityError):
                insert(store, "alloc_spikes", **{**payload, "spike_id": "bad", "release_by": NOW})


@pytest.mark.parametrize("patch", [
    {"has_lines": 0, "lines": 2}, {"has_lines": 1, "lines": -1},
    {"has_audit_level": 0, "audit_level": "light"},
    {"has_audit_level": 1, "audit_level": "invented"},
    {"has_seats": 2}, {"has_closed_families": 2}, {"has_wait": 2},
    {"has_wait": 0, "wait_until": NOW}, {"lines_held_by_dan": 2},
    {"closed_families_json": "{}"},
])
def test_directive_presence_flags_reject_contradictory_values(tmp_path, patch):
    with database(tmp_path / "engine.sqlite3") as (store, _):
        with pytest.raises(sqlite3.IntegrityError):
            insert(store, "alloc_directives", **directive(**patch))


def test_partial_unique_indexes_hold_and_effective_directive(tmp_path):
    with database(tmp_path / "engine.sqlite3") as (store, _):
        queue(store)
        hold(store)
        with pytest.raises(sqlite3.IntegrityError):
            hold(store, "hold-2")
        hold(store, "old", state="released", released_at=NOW)
        insert(store, "alloc_directives", **directive())
        with pytest.raises(sqlite3.IntegrityError):
            insert(store, "alloc_directives", **directive("second"))
        insert(store, "alloc_directives", **directive("proposal", disposition="proposed"))
        for table, column in (("alloc_holds", "queue_key"), ("alloc_directives", "program")):
            indexes = store.read(f"PRAGMA index_list({table})")
            assert any(r["unique"] and r["partial"] and
                       [c["name"] for c in store.read(f"PRAGMA index_info({r['name']})")] == [column]
                       for r in indexes)


@pytest.mark.parametrize("kind,release_at", [("at", None), ("manual", NOW), ("resume", NOW), ("sealed", NOW)])
def test_hold_clock_presence_is_exactly_iff_release_at(tmp_path, kind, release_at):
    with database(tmp_path / "engine.sqlite3") as (store, _):
        queue(store)
        with pytest.raises(sqlite3.IntegrityError):
            hold(store, release_kind=kind, release_at=release_at)


def test_company_facing_tier_and_normalized_seat_constraints(tmp_path):
    with database(tmp_path / "engine.sqlite3") as (store, _):
        insert(store, "alloc_ladders", ladder_id="global", scope_kind="global", scope_key="*",
               ladder_name="implementers", updated_at=NOW, updated_by="fixture", source="dan")
        for ordinal, tier in enumerate(("preferred", "acceptable", "last_resort", "company_facing")):
            insert(store, "alloc_ladder_rungs", ladder_id="global", tier=tier, ordinal=ordinal, agent="sol61-xhigh")
        for patch in ({"tier": "fallback"}, {"ordinal": -1}, {"agent": ""}, {"cash_route_ok": 2}, {"banned": 2}):
            payload = {"ladder_id": "global", "tier": "preferred", "ordinal": 10, "agent": "another", **patch}
            with pytest.raises(sqlite3.IntegrityError):
                insert(store, "alloc_ladder_rungs", **payload)
        insert(store, "alloc_directives", **directive())
        insert(store, "alloc_directive_seats", directive_id="directive-1", role_or_ladder="implementers",
               rank_order=0, agent="sol61-xhigh", slot_count=2)
        for patch in ({"slot_count": 0}, {"rank_order": -1}, {"agent": ""}, {"role_or_ladder": ""}):
            payload = {"directive_id": "directive-1", "role_or_ladder": "prompts",
                       "rank_order": 1, "agent": "another", **patch}
            with pytest.raises(sqlite3.IntegrityError):
                insert(store, "alloc_directive_seats", **payload)


def ref_instance(cls, kind):
    """Only kind's contract is fixed; neutral required coordinates are test data."""
    signature = inspect.signature(cls)
    values = {"kind": kind}
    for name, param in signature.parameters.items():
        if name == "kind" or param.default is not inspect.Parameter.empty:
            continue
        annotation = str(param.annotation)
        values[name] = "" if "str" in annotation and "int" not in annotation else 0
    return cls(**values)


def test_cap_lookback_and_closed_ref_models():
    from dataclasses import FrozenInstanceError
    m = api("engine.alloc.models")
    Cap, Lookback = need(m, "Cap"), need(m, "Lookback")
    parse_cap, amount = need(m, "parse_cap"), need(m, "cap_limit_amount")
    for raw, expected in [("80%", 160), ({"kind": "fraction_of_limit", "value": .8, "unit": "fraction"}, 160),
                          (12.5, 12.5), (Cap("absolute", 3, "points"), 3)]:
        assert amount(parse_cap(raw), 200) == pytest.approx(expected)
    for bad in (-1, float("nan"), float("inf"), "not a cap", {"kind": "unknown", "value": 2, "unit": "points"}):
        with pytest.raises(ValueError):
            parse_cap(bad)
    lb = Lookback(3600)
    with pytest.raises((FrozenInstanceError, AttributeError)):
        lb.duration_seconds = 7200
    for bad in (0, -1):
        with pytest.raises((ValueError, TypeError)):
            Lookback(bad)
    assert [x.duration_seconds for x in m.STANDARD_LOOKBACKS] == [3600, 21600, 86400]
    assert m.parse_lookback(m.format_lookback(lb)) == lb
    expected_vars = set("""ACTIVE LINES LINE_CHANGE PRIMARY_PRESENCE SEAT_CHOICE SEAT_CHANGE START_SLOT WORK
    ROUTE_FLOW CHATGPT_SELECTOR OCCUPIED_SUPPORT NEW_CAPPED_SEATS CHATGPT_FUNDING ROOM_ROUNDING_SLACK""".split())
    expected_rows = set("""RULE_LINES_FLOOR ONE_SEAT_PER_BLOCK DECIDING_OFF_MAKERS LINE_INCREASE LINE_DECREASE
    SEAT_INCREASE SEAT_DECREASE WORK_CAPACITY ROUTE_BALANCE FINITE_BACKLOG REMAINING_SEAT_CAP ROLLING_MEAN
    ROLLING_P90 FIRST_USE_MEAN FIRST_USE_P90 PACED_MEAN BUCKET_MEAN CHATGPT_PHYSICAL_MEAN CHATGPT_PHYSICAL_P90
    HARD_P90 DATED_MEAN_LIMIT ONE_LOOK_ROOM PROGRAM_CAP CHATGPT_FLEET_BALANCE CHATGPT_FLEET_ROOM
    CHATGPT_FLEET_BUCKET CANONICAL_WAIT""".split())
    for enum, cls, names in ((m.VariableRefKind, m.VariableRef, expected_vars),
                              (m.ConstraintRefKind, m.ConstraintRef, expected_rows)):
        assert set(enum.__members__) == names
        for kind in enum:
            assert ref_instance(cls, kind).kind is kind
        with pytest.raises(TypeError):
            ref_instance(cls, "unregistered")


def test_entity_models_are_stdlib_only_frozen_dataclasses():
    m = api("engine.alloc.models")
    expected = """Cap Lookback VariableRef ConstraintRef QueueEntry HoldRecord SpikeRecord LadderRecord LadderRung
    DirectiveRecord DirectiveSeat ActuationRecord PriceRun PriceCell ArtifactRecord NoticeRecord AllocatorReport""".split()
    for name in expected:
        cls = getattr(m, name, None)
        assert is_dataclass(cls) and cls.__dataclass_params__.frozen, name
    tree = ast.parse(Path(m.__file__).read_text())
    imports = [n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
    imports += [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
    assert not any(name.startswith(("sqlite3", "oc_common", "workflowy", "engine.store")) for name in imports)


def test_idempotency_precedes_mail_cas_and_policy_update(tmp_path, monkeypatch):
    with database(tmp_path / "engine.sqlite3") as (store, writer):
        queue(store)
        writer.mail = live_mail(store)
        sent = []
        actual = writer.mail.send
        monkeypatch.setattr(writer.mail, "send", lambda **kw: (sent.append(kw), actual(**kw))[1])
        first = commit(writer)
        assert len(first) == 4 and len(sent) == 1
        before = fingerprint(store)
        second = commit(writer, expected_policy_version=0)  # Stale retry is still an identical semantic act.
        assert first == second and fingerprint(store) == before and len(sent) == 1
        assert len(rows(store, "msg_messages")) == len(rows(store, "alloc_actuations")) == 1
        assert rows(store, "alloc_program_policy")[0]["lines_cap"] == 2
        a = rows(store, "alloc_actuations")[0]
        assert a["message_id"] is not None and a["directive_id"] is not None
        assert a["application_state"] == "policy_committed"
        with pytest.raises(api().ConflictError, match="idempotency_key_conflict"):
            commit(writer, lines=3)
        assert fingerprint(store) == before and len(sent) == 1


@pytest.mark.parametrize("witness,value,code", [
    ("expected_policy_version", 99, "stale_policy_version"),
    ("expected_directive_id", "other", "superseded_directive"),
    ("expected_queue_version", 99, "stale_queue_version"),
    ("expected_hold_id", None, "stale_hold_absent_now_active"),
    ("expected_hold_version", 99, "stale_hold_version"),
    ("expected_ladders_revision", 99, "stale_ladders_or_budget_revision"),
    ("expected_budget_revision", 99, "stale_ladders_or_budget_revision"),
])
def test_complete_cas_witnesses_fail_before_mail(tmp_path, monkeypatch, witness, value, code):
    with database(tmp_path / "engine.sqlite3") as (store, writer):
        queue(store)
        hold(store)
        writer.mail = live_mail(store)
        def forbidden(**kw):
            pytest.fail("Mail.send ran before the stale witness was rejected")
        monkeypatch.setattr(writer.mail, "send", forbidden)
        before = fingerprint(store)
        extra = {witness: value}
        if witness == "expected_hold_version":
            extra["expected_hold_id"] = "hold-1"
        with pytest.raises(api().ConflictError, match=code):
            commit(writer, **extra)
        assert fingerprint(store) == before


def test_mail_failure_rolls_back_all_five_tables_and_events(tmp_path, monkeypatch):
    with database(tmp_path / "engine.sqlite3") as (store, writer):
        queue(store)
        writer.mail = live_mail(store)
        send = writer.mail.send
        def fail_after_insert(**kw):
            send(**kw)  # Exercise an actual pending outbox row before the failure.
            raise OSError("Injected Mail failure")
        monkeypatch.setattr(writer.mail, "send", fail_after_insert)
        before = fingerprint(store)
        with pytest.raises(OSError, match="Injected Mail failure"):
            commit(writer)
        assert fingerprint(store) == before


def test_compatibility_set_policy_and_notify_records_directive_and_actuation(tmp_path):
    with database(tmp_path / "engine.sqlite3") as (store, writer):
        writer.mail = live_mail(store)
        writer.set_policy_and_notify(P, message_body="Run two lines.", message_key="compatibility",
                                     source="allocator_loop", updated_by="fixture", lines_cap=2, now=NOW)
        assert len(rows(store, "alloc_directives")) == len(rows(store, "alloc_actuations")) == 1
        assert len(rows(store, "msg_messages")) == 1


def test_checkpoint_cas_and_record_look_do_not_advance_spend(tmp_path):
    with database(tmp_path / "engine.sqlite3") as (store, writer):
        queue(store)
        checkpoint(writer, store)
        old = rows(store, "alloc_look_state", "WHERE scope='*'")[0]
        ledger = rows(store, "alloc_queue")[0]["window_ledger_json"]
        assert old["spend_cursor_at"] == NOW
        assert json.loads(old["spend_seen_json"]) == {"call-1": NOW - 5}
        writer.record_look("*", hard_accounts=[], closed_routes={}, watch_accounts=[], look_at=NOW + 1)
        current = rows(store, "alloc_look_state", "WHERE scope='*'")[0]
        assert current["spend_cursor_at"] == old["spend_cursor_at"]
        assert current["spend_seen_json"] == old["spend_seen_json"]
        before = fingerprint(store)
        with pytest.raises(api().ConflictError):
            checkpoint(writer, store, now=NOW+2, expected_look_version=old["version"])
        assert fingerprint(store) == before and rows(store, "alloc_queue")[0]["window_ledger_json"] == ledger


def test_reconcile_quiet_holds_spikes_and_manual_durability(tmp_path):
    with database(tmp_path / "engine.sqlite3") as (store, writer):
        for p in (P, Q, R):
            queue(store, p)
        hold(store, "manual")
        hold(store, "timed", Q, release_kind="at", release_at=NOW)
        hold(store, "sealed", R, release_kind="sealed")
        for p in (P, Q):
            insert(store, "alloc_hold_blockers", hold_id="sealed", blocker_program=p)
        insert(store, "alloc_spikes", spike_id="spike", label="A pending spike", starts_at=NOW,
               release_by=NOW+20, pace=.5, updated_at=NOW, updated_by="fixture")
        call(writer, "reconcile_step", now=NOW, sealed_programs={P}, card_resumes={}, mail_states={})
        states = {r["hold_id"]: r["state"] for r in rows(store, "alloc_holds")}
        assert states == {"manual": "active", "timed": "released", "sealed": "active"}
        assert rows(store, "alloc_spikes")[0]["state"] == "late"
        call(writer, "reconcile_step", now=NOW+20, sealed_programs={P, Q}, card_resumes={}, mail_states={})
        assert rows(store, "alloc_holds", "WHERE hold_id='sealed'")[0]["state"] == "released"
        assert rows(store, "alloc_spikes")[0]["state"] == "expired"
        assert rows(store, "alloc_holds", "WHERE hold_id='manual'")[0]["state"] == "active"


def test_prune_preserves_heads_pins_and_effective_rows_and_nulls_predecessors(tmp_path, monkeypatch):
    with database(tmp_path / "engine.sqlite3") as (store, writer):
        queue(store)
        old = NOW - 91 * 86400
        for ident, disposition, predecessor in (("old", "superseded", None),
                                                 ("new", "effective", "old"),
                                                 ("pinned", "withdrawn", None)):
            insert(store, "alloc_directives", **directive(ident, created_at=old, disposition=disposition,
                                                         supersedes_directive_id=predecessor))
        with store.write("alloc") as tx:
            tx.execute("UPDATE alloc_queue SET pinned_directive_id='pinned' WHERE queue_key=?", (P,))
        for ident, at in (("old-act", old), ("head", old+1)):
            insert(store, "alloc_actuations", **actuation(ident, kind="manager_notice", slot=int(at),
                                                         at=at, submission_state="sent",
                                                         application_state="applied"))
        for ident, look in (("obsolete", "old-look"), ("latest", "latest-look")):
            insert(store, "alloc_price_runs", run_id=ident, look_id=look, basis_fingerprint="basis",
                   created_at=NOW-31*86400)
            insert(store, "alloc_artifacts", artifact_id=ident, look_id=look, artifact_kind="problem_input",
                   path=str(tmp_path / ident), sha256="a"*64, size_bytes=1, created_at=NOW-31*86400)
        with store.write("alloc") as tx:
            tx.execute("UPDATE alloc_look_state SET last_look_id='latest-look' WHERE scope='*'")
        monkeypatch.setattr(Path, "unlink", lambda *a, **kw: pytest.fail("Keeper retention must not unlink files"))
        after = None
        for _ in range(64):  # Harness ceiling, not a product pass-count requirement.
            result = call(writer, "prune_step", now=NOW, after=after, limit=50)
            after = result.get("cursor") if isinstance(result, dict) else getattr(result, "cursor", None)
            if (not rows(store, "alloc_directives", "WHERE directive_id='old'") and
                    not rows(store, "alloc_actuations", "WHERE actuation_id='old-act'") and
                    not rows(store, "alloc_price_runs", "WHERE run_id='obsolete'") and
                    rows(store, "alloc_artifacts", "WHERE artifact_id='obsolete'")[0]["reclaim_eligible"] == 1):
                break
        assert {r["directive_id"] for r in rows(store, "alloc_directives")} == {"new", "pinned"}
        assert rows(store, "alloc_directives", "WHERE directive_id='new'")[0]["supersedes_directive_id"] is None
        assert {r["actuation_id"] for r in rows(store, "alloc_actuations")} == {"head"}
        assert {r["run_id"] for r in rows(store, "alloc_price_runs")} == {"latest"}
        assert {r["artifact_id"]: r["reclaim_eligible"] for r in rows(store, "alloc_artifacts")} == {
            "obsolete": 1, "latest": 0}
        assert not foreign_key_check(store)


def test_prune_step_is_bounded_and_price_cells_cascade(tmp_path):
    with database(tmp_path / "engine.sqlite3") as (store, writer):
        for index in range(61):
            ident = f"old-run-{index}"
            insert(store, "alloc_price_runs", run_id=ident, look_id=ident, basis_fingerprint="basis",
                   created_at=NOW-31*86400)
            insert(store, "alloc_price_cells", cell_id=f"cell-{index}", run_id=ident, program=P,
                   ladder="implementers", role="implementer", agent="sol61-xhigh", window_id="weekly",
                   evidence_label="measured")
        before = len(rows(store, "alloc_price_runs"))
        result = call(writer, "prune_step", now=NOW, after=None, limit=50)
        remaining = len(rows(store, "alloc_price_runs"))
        assert 0 <= before-remaining <= 50
        assert len(rows(store, "alloc_price_cells")) == remaining
        cursor = result.get("cursor") if isinstance(result, dict) else getattr(result, "cursor", None)
        for _ in range(64):
            result = call(writer, "prune_step", now=NOW, after=cursor, limit=50)
            next_count = len(rows(store, "alloc_price_runs"))
            assert 0 <= remaining-next_count <= 50
            remaining = next_count
            cursor = result.get("cursor") if isinstance(result, dict) else getattr(result, "cursor", None)
            if remaining == 0:
                break
        assert remaining == 0 and rows(store, "alloc_price_cells") == []
