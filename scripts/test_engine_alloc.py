"""F2-B: allocator schema, codecs, CAS, immutable read paths and explicit legacy cutover."""
from __future__ import annotations

import json
import sqlite3

import pytest

from engine.alloc import Allocator, ConflictError, import_legacy, read_look, read_policy
from engine.room import Room
from engine.store import Store, WriteRefused

P = "[ap:PROG01]"


@pytest.fixture
def store():
    with Store.memory() as value:
        yield value


def test_alloc_policy_patch_cas_and_event_receipt(store):
    alloc = Allocator(store)
    row = alloc.set_policy("prog01", source="manager", updated_by="operator", now=1,
                           closed_families=["go"], role_seats={"Implementer": "sol61-xhigh"})
    assert row["program"] == P and row["version"] == 1
    changed = alloc.set_policy(P, source="allocator_seat", updated_by="ses_allocator", expect_version=1, now=2,
                               add_closed=["neon"], remove_closed=["go"], set_seats={"helper": "ds41ollama-flash"},
                               add_extra=["glm53-openrouter-prime"], lines_cap=0, state="paused")
    assert changed["version"] == 2 and changed["closed_families"] == ["neon"]
    assert changed["role_seats"] == {"implementer": "sol61-xhigh", "helper": "ds41ollama-flash"}
    with pytest.raises(ConflictError):
        alloc.set_policy(P, source="dan", updated_by="operator", expect_version=1, state="active")
    assert read_policy(store, P) == changed
    events = [dict(r) for r in store.read("SELECT kind,module,program,body FROM engine_events")]
    assert len(events) == 2 and all(r["module"] == "alloc" and r["program"] == P for r in events)
    assert json.loads(events[-1]["body"])["policy"] == changed


def test_alloc_factories_keep_store_opening_inside_the_module(tmp_path):
    with Allocator.open(tmp_path / "allocation.db") as writer:
        writer.set_policy(P, source="seed", updated_by="fixture")
        assert read_policy(writer.store, P)["version"] == 1
    writer = Allocator.memory()
    assert read_policy(writer.store, P) is None
    writer.store.close()


@pytest.mark.parametrize("fields", [
    {"state": "quiet"}, {"closed_families": ["made-up"]}, {"closed_families": "none"},
    {"role_seats": []}, {"role_seats": {"worker": ["sol61-xhigh"]}},
    {"extra_seats": "sol61-xhigh"}, {"lines_cap": -1}, {"lines_cap": True},
    {"line_summary": {}}, {"source": "yaml"},
])
def test_alloc_policy_codec_rejects_invalid_values(store, fields):
    writer = Allocator(store)
    args = {"source": "seed", "updated_by": "fixture", **fields}
    with pytest.raises((ValueError, TypeError)):
        writer.set_policy(P, **args)
    assert read_policy(store, P) is None
    assert not store.read("SELECT * FROM engine_events")


def test_alloc_look_cas_and_whole_json_checks(store):
    writer = Allocator(store)
    a = writer.record_look("*", hard_accounts=["chatgpt:personal"],
                           closed_routes={"neon:personal": {"reason": "wall"}}, watch_accounts=[], look_at=10)
    assert read_look(store, P) == (a, None)
    b = writer.record_look("program:" + P, hard_accounts=["opencode-go:default"],
                           closed_routes={}, watch_accounts=["claude:personal"], look_at=11, expect_version=0)
    assert read_look(store, P) == (a, b)
    with pytest.raises(ConflictError):
        writer.record_look("*", hard_accounts=[], closed_routes={}, watch_accounts=[], look_at=12, expect_version=0)
    for table, col, key in (("alloc_program_policy", "role_seats", "program"),
                            ("alloc_look_state", "closed_routes", "scope")):
        if table == "alloc_program_policy":
            writer.set_policy(P, source="seed", updated_by="fixture")
        with pytest.raises(sqlite3.IntegrityError):
            with store.write("alloc") as tx:
                tx.execute(f"UPDATE {table} SET {col}='not json' WHERE {key}=?", (P if key == "program" else "*",))


def test_alloc_authorizer_refuses_foreign_writes_and_events(store):
    Allocator(store)
    with pytest.raises(WriteRefused):
        with store.write("meta") as tx:
            tx.execute("DELETE FROM alloc_program_policy")
    with pytest.raises(WriteRefused):
        with store.write("alloc") as tx:
            tx.execute("DELETE FROM engine_once")
    with pytest.raises(WriteRefused):
        with store.write("meta") as tx:
            tx.event("alloc.look_recorded")


def test_room_allocator_exact_union_provenance_and_read_only(store, monkeypatch):
    import oc_seat_posture
    monkeypatch.setattr(oc_seat_posture, "neon_validation_closed", lambda: "Neon quota meter: fixture validation_required")
    alloc = Allocator(store)
    alloc.set_policy(P, closed_families=["go"], role_seats={"worker": "sol61-xhigh"},
                     extra_seats=["grok47"], lines_cap=2, source="manager", updated_by="fixture", now=1)
    alloc.record_look("*", hard_accounts=["chatgpt:personal"], closed_routes={"opencode-go:default": {}},
                      watch_accounts=["claude:personal"], look_at=2)
    alloc.record_look("program:" + P, hard_accounts=["opencode-go:default"],
                      closed_routes={"zai:default": {"reason": "wall"}}, watch_accounts=[], look_at=3)
    statements = []
    store.db.set_trace_callback(statements.append)
    answer = Room.over(store).allocator(P)
    assert set(answer) == {"ok", "as_of", "coverage", "stale", "data", "items", "has_more", "next_cursor", "error"}
    assert answer["ok"] and answer["error"] is None and answer["coverage"]["allocator"] == "ok"
    data = answer["data"]
    assert data["closed_families"] == ["chatgpt", "glm", "go", "neon"]
    assert data["closed_sources"]["go"] == ["policy", "look:*", "look:program:" + P]
    assert data["closed_sources"]["neon"] == ["neon_validation"]
    assert data["role_seats"] == {"worker": "sol61-xhigh"} and data["look_at"] == 3
    assert data["policy_version"] == 1 and data["look_versions"] == {"*": 1, "program:" + P: 1}
    assert not any(s.lstrip().upper().startswith(("CREATE", "ALTER", "INSERT", "UPDATE", "DELETE", "BEGIN"))
                   for s in statements)


def test_allocator_reader_predates_schema_and_validation_failures_are_unknown(store, monkeypatch):
    import oc_seat_posture
    assert read_policy(store, P) is None and read_look(store, P) == (None, None)
    answer = Room.over(store).allocator(P)
    assert answer["ok"] is False and answer["error"]["code"] == "unknown_coverage"
    assert not store.read("SELECT name FROM sqlite_master WHERE name LIKE 'alloc_%'")
    Allocator(store)
    monkeypatch.setattr(oc_seat_posture, "neon_validation_closed",
                        lambda: (_ for _ in ()).throw(OSError("validation unreadable")))
    answer = Room.over(store).allocator(P)
    assert answer["ok"] is False and "validation unreadable" in answer["error"]["message"]
    from oc_room import exit_code
    assert exit_code(answer) == 5


@pytest.mark.parametrize("scope", ["*", "program:" + P])
@pytest.mark.parametrize("field", ["hard_accounts", "closed_routes"])
@pytest.mark.parametrize("account", ["openrouter:main", "openrouter:another-account"])
def test_openrouter_look_closes_only_its_family(store, monkeypatch, scope, field, account):
    import oc_seat_posture
    monkeypatch.setattr(oc_seat_posture, "neon_validation_closed", lambda: None)
    writer = Allocator(store)
    fields = {"hard_accounts": [], "closed_routes": {}, "watch_accounts": [], "look_at": 10}
    fields[field] = [account] if field == "hard_accounts" else {account: {"reason": "hard_cap"}}
    writer.record_look(scope, **fields)
    room = Room.over(store)
    for program in (P, None):
        answer = room.allocator(program)
        assert answer["ok"] is True and answer["error"] is None
        assert answer["coverage"]["allocator"] == "ok"
        applies = scope == "*" or program == P
        assert answer["data"]["closed_families"] == (["openrouter"] if applies else [])
        assert answer["data"]["look_closed"] == (["openrouter"] if applies else [])
        assert answer["data"]["closed_sources"] == ({"openrouter": ["look:" + scope]} if applies else {})
    # Global and program provenance coexist; programless work still sees only the global look.
    other_scope = "program:" + P if scope == "*" else "*"
    writer.record_look(other_scope, **fields)
    assert room.allocator(P)["data"]["closed_sources"]["openrouter"] == ["look:*", "look:program:" + P]
    assert room.allocator(None)["data"]["closed_sources"]["openrouter"] == ["look:*"]


@pytest.mark.parametrize("meter,family", [
    ("claude", "claude"), ("chatgpt", "chatgpt"), ("grok", "grok"), ("kimi", "kimi"),
    ("zai", "glm"), ("ollama", "ollama"), ("opencode-go", "go"), ("commandcode", "cmdcode"),
    ("opendesign", "opendesign"), ("neon", "neon"), ("openrouter", "openrouter"),
])
def test_emitted_allocator_meter_prefixes_use_shared_canonical_mapping(store, monkeypatch, meter, family):
    import allocator_providers
    import oc_posture
    import oc_seat_posture
    from engine.alloc.store import FAMILIES
    monkeypatch.setattr(oc_seat_posture, "neon_validation_closed", lambda: None)
    assert allocator_providers.meter_families()[meter] == family and family in FAMILIES
    Allocator(store).record_look("*", hard_accounts=[meter + ":fixture"],
                                 closed_routes={}, watch_accounts=[], look_at=10)
    for program in (P, None):
        answer = Room.over(store).allocator(program)
        assert answer["ok"] is True and answer["error"] is None
        assert answer["coverage"]["allocator"] == "ok"
        assert answer["data"]["closed_families"] == [family]


@pytest.mark.parametrize("scope", ["*", "program:" + P])
@pytest.mark.parametrize("field", ["hard_accounts", "closed_routes"])
def test_unknown_allocator_meter_prefix_still_fails_closed(store, monkeypatch, scope, field):
    import oc_seat_posture
    monkeypatch.setattr(oc_seat_posture, "neon_validation_closed", lambda: None)
    fields = {"hard_accounts": [], "closed_routes": {}, "watch_accounts": [], "look_at": 10}
    fields[field] = ["unrecognized:main"] if field == "hard_accounts" else {"unrecognized:main": {}}
    Allocator(store).record_look(scope, **fields)
    answer = Room.over(store).allocator(P)
    assert answer["ok"] is False and answer["data"] is None
    assert answer["coverage"]["allocator"] == "unknown"
    assert answer["error"]["code"] == "unknown_coverage"
    assert "unrecognized:main" in answer["error"]["message"]
    if scope == "*":
        assert Room.over(store).allocator(None)["ok"] is False


def test_legacy_import_dry_run_apply_and_idempotence(store, tmp_path):
    path = tmp_path / "state.json"
    path.write_text(json.dumps({"at": 7, "programs": {P: {"rule": {"hard": ["opencode-go:default"]}}}}))
    programs = [{"program": P, "note": """```yaml
quick_state:
  allocator:
    closed: [go, neon]
    seats: {worker: sol61-xhigh}
    lines: 2
```"""}]
    preview = import_legacy(store, programs=programs, state_json_path=path)
    assert preview["errors"] == [] and preview["policies"] == [P]
    assert read_policy(store, P) is None
    applied = import_legacy(store, programs=programs, state_json_path=path, dry_run=False)
    assert applied["errors"] == [] and read_policy(store, P)["closed_families"] == ["go", "neon"]
    assert read_look(store, P)[1]["look_at"] == 7
    version = read_policy(store, P)["version"]
    again = import_legacy(store, programs=programs, state_json_path=path, dry_run=False)
    assert P in again["skipped"] and read_policy(store, P)["version"] == version


def test_legacy_import_null_seats_and_extra_seats_are_empty(store, tmp_path):
    """A legacy `seats: null` / `extra_seats: null` means "no seats", never a parse failure; wrong types stay loud."""
    programs = [{"program": P, "note": """```yaml
quick_state:
  allocator:
    seats: null
    extra_seats: null
    closed: [go]
    lines: 2
```"""}]
    preview = import_legacy(store, programs=programs, state_json_path=tmp_path / "absent")
    assert preview["errors"] == [] and preview["policies"] == [P]
    assert read_policy(store, P) is None
    applied = import_legacy(store, programs=programs, state_json_path=tmp_path / "absent", dry_run=False)
    assert applied["errors"] == [] and applied["policies"] == [P]
    policy = read_policy(store, P)
    assert policy["role_seats"] == {} and policy["extra_seats"] == [] and policy["lines_cap"] == 2
    assert policy["closed_families"] == ["go"]

    for index, block in enumerate(("    seats: []\n", '    seats: "x"\n', '    extra_seats: "x"\n'), start=2):
        bad = {"program": f"[ap:PROG0{index}]",
               "note": "```yaml\nquick_state:\n  allocator:\n" + block + "```"}
        report = import_legacy(store, programs=[bad], state_json_path=tmp_path / "absent", dry_run=False)
        assert report["errors"] and read_policy(store, bad["program"]) is None


def test_legacy_import_malformed_active_yaml_errors_without_closed_none(store, tmp_path):
    programs = [{"program": P, "note": "```yaml\nquick_state:\n  allocator: [broken\n```"}]
    report = import_legacy(store, programs=programs, state_json_path=tmp_path / "absent", dry_run=False)
    assert report["errors"] and read_policy(store, P) is None
    assert not store.read("SELECT name FROM sqlite_master WHERE name LIKE 'alloc_%'")


def test_allocator_cli_owned_set_and_read_cases_use_real_store(store, monkeypatch):
    import conductor_fence
    import oc_seat_posture
    from oc_room import parser, dispatch, exit_code
    monkeypatch.setattr(oc_seat_posture, "neon_validation_closed", lambda: None)
    calls = []
    monkeypatch.setattr(conductor_fence, "require_conductor_hold", lambda p: calls.append(p))
    room = Room.over(store)
    Allocator(store)
    args = parser().parse_args(["allocator", "set", P, "--close", "go", "--seat", "worker=sol61-xhigh",
                                "--lines-cap", "2", "--source", "seed", "--expect-version", "0", "--json"])
    answer = dispatch(room, args)
    assert calls == [P] and exit_code(answer) == 0
    assert answer["data"]["closed_families"] == ["go"]
    assert answer["data"]["role_seats"] == {"worker": "sol61-xhigh"}
    assert dispatch(room, parser().parse_args(["allocator", P]))["data"] == answer["data"]
    with pytest.raises(ConflictError):
        dispatch(room, args)


def test_allocator_cli_steady_read_never_calls_legacy_import(store, monkeypatch):
    import oc_common
    import oc_seat_posture
    from oc_room import parser, dispatch
    Allocator(store)
    monkeypatch.setattr(oc_seat_posture, "neon_validation_closed", lambda: None)
    monkeypatch.setattr(oc_common, "WorkflowyHTTP",
                        lambda: (_ for _ in ()).throw(AssertionError("steady reads must not touch Workflowy")))
    assert dispatch(Room.over(store), parser().parse_args(["allocator", P]))["ok"] is True


def test_allocator_cli_import_reports_malformed_active_yaml(store, monkeypatch, tmp_path):
    import oc_common
    import oc_allocator_compile
    from oc_room import parser, dispatch, exit_code
    room = Room.over(store)
    monkeypatch.setattr(room, "programs", lambda **kw: room._answer(
        items=[{"program": P, "status": "running"}], coverage={}))
    monkeypatch.setattr(oc_allocator_compile, "state_dir", lambda: tmp_path)

    class LegacySource:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def read_note(self, handle):
            return "fixture root", "```yaml\nquick_state:\n  allocator: [broken\n```"

    monkeypatch.setattr(oc_common, "WorkflowyHTTP", LegacySource)
    answer = dispatch(room, parser().parse_args(["allocator", "import-legacy", "--dry-run", "--json"]))
    assert exit_code(answer) == 2 and answer["data"]["errors"]
    assert read_policy(store, P) is None


def test_allocator_cli_set_dry_run_makes_zero_sqlite_writes(store, monkeypatch, tmp_path):
    """A2: ``allocator set --dry-run`` answers the exact policy a write would store from ANY store — the CLI's strict
    ``Store.reader()`` included — opening no transaction, running no DDL and writing no row; a wrong
    ``--expect-version`` still raises ``ConflictError``."""
    import conductor_fence
    import oc_seat_posture
    import oc_room
    from oc_room import dispatch, exit_code, parser
    monkeypatch.setattr(oc_seat_posture, "neon_validation_closed", lambda: None)
    monkeypatch.setattr(conductor_fence, "require_conductor_hold", lambda p: None)
    room = Room.over(store)
    Allocator(store)                               # the schema a real store already carries; the dry run adds none
    writes = ("INSERT", "UPDATE", "DELETE", "CREATE", "ALTER", "BEGIN")
    statements = []
    store.db.set_trace_callback(statements.append)
    argv = ["allocator", "set", P, "--close", "go", "--seat", "worker=sol61-xhigh", "--source", "allocator_seat",
            "--expect-version", "0", "--dry-run", "--json"]
    answer = dispatch(room, parser().parse_args(argv))
    assert answer["ok"] is True and exit_code(answer) == 0
    data = answer["data"]
    assert data["dry_run"] is True and data["action"] == "set" and data["before"] is None
    assert data["closed_families"] == ["go"] and data["policy_version"] == 1
    assert data["role_seats"] == {"worker": "sol61-xhigh"}
    assert not store.read("SELECT * FROM alloc_program_policy") and not store.read("SELECT * FROM engine_events")
    assert not [s for s in statements if s.lstrip().upper().startswith(writes)]
    text = oc_room.present(answer, "allocator")
    assert "dry run" in text and "policy version 1" in text and "· closed: go" in text
    with pytest.raises(ConflictError):
        dispatch(room, parser().parse_args(["allocator", "set", P, "--close", "go", "--source", "allocator_seat",
                                            "--expect-version", "9", "--dry-run"]))
    # The CLI's own store is a strict reader: the whole dry run answers from it, and still writes nothing.
    with Store.open(tmp_path / "engine.sqlite3") as writer:
        Allocator(writer)
    reader = Store.reader(tmp_path / "engine.sqlite3")
    try:
        statements.clear()
        reader.db.set_trace_callback(statements.append)
        preview = dispatch(Room.over(reader), parser().parse_args(argv))
        assert preview["ok"] is True and preview["data"]["policy_version"] == 1
        assert not [s for s in statements if s.lstrip().upper().startswith(writes)]
    finally:
        reader.close()
