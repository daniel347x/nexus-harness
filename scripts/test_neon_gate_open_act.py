"""SMQ1AB rev 3: the real gate writer, Room reader, HTTP adapter and desktop press.

Only external observations are inert: calling-unit attestation, subscription status,
and the native process verdict. SQLite writes and the running-session query are real.
Lifecycle fixtures and readers follow [ap:40QKKD] rev 5, §2.2.
"""
from __future__ import annotations

from contextlib import contextmanager
import http.client
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest

import oc_neon_switch
import oc_subscriptions as subscriptions
from engine import identity
from engine.neon_gate import schema as gate_schema, store as gate
from engine.purge import schema as purge_schema
from engine.room import Room
import engine.room as room_module
from engine.state import StateRefused, schema as state_schema
from engine.store import Store

REPO = Path(__file__).resolve().parents[1]
DOOR = "cloudflare_access:dan@example.test"
ACTIVE = {"id": "neon:work", "provider": "neon", "enabled": True, "active": True}


@pytest.fixture
def store(tmp_path):
    value = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(value)
    # [ap:40QKKD] rev 5, §2.2: session projections include the recorded purge state.
    purge_schema.ensure(value)
    gate_schema.ensure(value)
    with value.write("neon_gate") as tx:
        tx.execute("INSERT INTO neon_gate VALUES (1, 'closed', '2026-12-20T00:00:00Z', 'fixture', 7)")
    yield value
    value.close()


@pytest.fixture
def facts(monkeypatch):
    value = SimpleNamespace(
        login={"status": "known", "identity": "0123456789abcdef", "reason": None},
        rows=[dict(ACTIVE)], contexts=[], attestations=[],
    )

    def attest(**kwargs):
        value.attestations.append(kwargs)
        return "app", "oc-manager-app"

    def status(*, ctx):
        value.contexts.append(ctx)
        return value.rows

    monkeypatch.setattr(identity, "attested_unit", attest)
    monkeypatch.setattr(subscriptions.Context, "neon_login", lambda self: value.login)
    monkeypatch.setattr(subscriptions, "status", status)
    return value


def press(store, **kwargs):
    return gate.set_gate(store, state=kwargs.pop("state", "open"),
                         expected_version=kwargs.pop("expected_version", 7),
                         attested_actor=True, door=kwargs.pop("door", DOOR), env={}, **kwargs)


def recorded(store):
    return Room.over(store).neon_gate()["data"]


def refuses(store, code, **kwargs):
    before = recorded(store)
    with pytest.raises(StateRefused) as error:
        press(store, **kwargs)
    assert error.value.code == code
    assert recorded(store) == before
    return error.value


@pytest.mark.parametrize("door", [None, False, True, "loopback", "paired:"])
def test_app_requires_real_dan_door(store, facts, door):
    refuses(store, "dan_door_required", door=door)
    assert facts.contexts == []


def test_act_must_be_listed(store, facts, monkeypatch):
    actors = identity.load_non_session_actors()
    acts = actors["oc-manager-app.service"]["acts"]
    if "open_neon_gate" in acts:
        acts.remove("open_neon_gate")
    monkeypatch.setattr(identity, "load_non_session_actors", lambda: actors)
    refuses(store, "act_not_listed")
    assert facts.contexts == []


@pytest.mark.parametrize("unit", [("job", "oc-keeper"), ("app", "another-app")])
def test_only_manager_app_unit(store, facts, monkeypatch, unit):
    monkeypatch.setattr(identity, "attested_unit", lambda **kw: unit)
    refuses(store, "no_authority")
    assert facts.contexts == []


def test_boolean_does_not_attest(store, facts, monkeypatch):
    def unattested(**kw):
        raise identity.IdentityRefused("not_attested", "fixture caller is not attested")
    monkeypatch.setattr(identity, "attested_unit", unattested)
    refuses(store, "not_attested")
    assert facts.contexts == []


def test_app_cannot_close_before_observing_facts(store, facts):
    refuses(store, "app_open_only", state="closed")
    assert facts.contexts == facts.attestations == []


def test_failed_authority_reads_neither_fact(store, facts, monkeypatch):
    # [ap:40QKKD] rev 5, §2.2: running_sessions replaces the retired reader.
    monkeypatch.setattr(Room, "running_sessions", lambda *a, **kw: pytest.fail("session fact read before authority"))
    monkeypatch.setattr(subscriptions, "status", lambda **kw: pytest.fail("login fact read before authority"))
    refuses(store, "dan_door_required", door="loopback")


@pytest.mark.parametrize("login", [
    {"status": "not known", "identity": None, "reason": "signed out"},
    {"status": "known", "identity": None, "reason": "missing identity"},
])
def test_login_must_be_known(store, facts, login):
    facts.login = login
    error = refuses(store, "login_not_known")
    assert error.details["reason"] == login["reason"]
    assert len(facts.contexts) == 1


def test_zero_active_has_honest_row_details(store, facts):
    facts.rows = [
        {**ACTIVE, "active": None}, {**ACTIVE, "id": "neon:other", "active": False},
        {**ACTIVE, "id": "neon:disabled", "enabled": False},
        {**ACTIVE, "id": "claude:work", "provider": "claude"},
        {**ACTIVE, "id": "neon:integer", "active": 1},
    ]
    error = refuses(store, "login_not_enrolled")
    assert "neon:work" in json.dumps(error.details)
    assert error.details["active_null_ids"] == ["neon:work"]


def test_ambiguous_login_names_both_rows(store, facts):
    facts.rows = [dict(ACTIVE), {**ACTIVE, "id": "neon:duplicate"}]
    error = refuses(store, "login_ambiguous")
    assert error.details["row_ids"] == ["neon:work", "neon:duplicate"]


def test_real_registry_and_native_login_are_fresh_per_press(store, tmp_path, monkeypatch):
    """The real status adapter and native file reader feed the real writer and label."""
    from claude_headless import antigravity, census

    registry = tmp_path / "subscriptions.json"
    registry.write_text(json.dumps({"schemaVersion": 1, "accounts": [
        {"provider": "neon", "label": "work",
         "credentials": [{"kind": "local", "id": "dan@example.test"}]},
    ]}), encoding="utf-8")
    login_path = tmp_path / "native-login.json"
    login_path.write_text(json.dumps({"id_token_email": "dan@example.test"}), encoding="utf-8")
    monkeypatch.setattr(census, "NEON_LOGIN_PATH", login_path)
    monkeypatch.setattr(subscriptions, "registry_path", lambda path=None: registry)
    monkeypatch.setattr(identity, "attested_unit", lambda **kw: ("app", "oc-manager-app"))
    real_status = subscriptions.status
    contexts = []

    def status(*, ctx):
        contexts.append(ctx)
        assert store._tx is None
        return real_status(ctx=ctx)

    monkeypatch.setattr(subscriptions, "status", status)
    assert press(store)["set_by"] == "app:oc-manager-app"
    text = oc_neon_switch._format_check({"ok": True})
    assert f"account: neon:work ({antigravity.login_account()['identity']})" in text
    assert len(contexts) == 2 and contexts[0] is not contexts[1]
    with store.write("neon_gate") as tx:
        tx.execute("UPDATE neon_gate SET state = 'closed', version = 8 WHERE id = 1")
    login_path.write_text(json.dumps({"id_token_email": "other@example.test"}), encoding="utf-8")
    refuses(store, "login_not_enrolled", expected_version=8)
    assert len(contexts) == 3 and contexts[2] is not contexts[0]
    login_path.unlink()
    error = refuses(store, "login_not_known", expected_version=8)
    assert error.details["reason"]


def seed_neon(store, *, live_state="running"):
    # [ap:40QKKD] rev 5, §2.1: fixtures record live_state, not retired park or close facts.
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done, "
            "generation, live_state) VALUES "
            "('agy-fixture', 'antigravity', 'manager', 0, 0, 0, 1, ?)",
            (live_state,),
        )


@pytest.mark.parametrize("process", ["alive", "not known", "unexpected", None])
# [ap:40QKKD] rev 5, §2.2: only recorded running sessions occupy this inventory.
def test_running_sessions_process_blocks(store, facts, monkeypatch, process):
    seed_neon(store)
    monkeypatch.setattr(room_module, "read_process", lambda *a: process)
    error = refuses(store, "neon_session_live")
    assert error.details == {"sessions": [{"id": "agy-fixture", "process": process}]}


def test_gone_open_session_does_not_block(store, facts, monkeypatch):
    seed_neon(store)
    monkeypatch.setattr(room_module, "read_process", lambda *a: "gone")
    saved = press(store)
    assert saved == recorded(store)
    assert (saved["state"], saved["version"], saved["set_by"]) == ("open", 8, "app:oc-manager-app")
    assert len(facts.attestations) == 2


def test_uses_landed_running_inventory(store, facts, monkeypatch):
    seed_neon(store, live_state="stopped")
    monkeypatch.setattr(room_module, "read_process", lambda *a: "alive")
    assert press(store)["state"] == "open"


def test_session_read_failure_is_not_empty(store, facts, monkeypatch):
    # [ap:40QKKD] rev 5, §2.2: running_sessions owns the session fact.
    monkeypatch.setattr(Room, "running_sessions", lambda *a, **kw: {
        "ok": False, "code": "unknown_coverage", "message": "fixture coverage missing"})
    refuses(store, "unknown_coverage")


def test_missing_process_field_is_not_gone(store, facts, monkeypatch):
    # [ap:40QKKD] rev 5, §2.2: running_sessions keeps independent process facts.
    monkeypatch.setattr(Room, "running_sessions", lambda *a, **kw: {
        "ok": True, "items": [{"id": "agy-missing-process"}]})
    error = refuses(store, "neon_session_live")
    assert error.details == {"sessions": [{"id": "agy-missing-process", "process": None}]}


def test_session_fact_uses_writer_transaction_after_login(store, facts, monkeypatch):
    real_status = subscriptions.status
    # [ap:40QKKD] rev 5, §2.2: use the join's sole running inventory.
    real_read = Room.running_sessions
    seen = []

    def status(*, ctx):
        assert store._tx is None
        # A newly committed session after login observation must still block this press.
        seed_neon(store)
        return real_status(ctx=ctx)

    def read(self, *, engine, tx):
        assert engine == "antigravity"
        assert tx is store._tx and tx is not None
        seen.append(tx)
        return real_read(self, engine=engine, tx=tx)

    monkeypatch.setattr(subscriptions, "status", status)
    # [ap:40QKKD] rev 5, §2.2: observe the real running reader in the writer transaction.
    monkeypatch.setattr(Room, "running_sessions", read)
    monkeypatch.setattr(room_module, "read_process", lambda *a: "alive")
    refuses(store, "neon_session_live")
    assert len(seen) == 1


def test_second_connection_writes_while_status_is_in_progress(store, facts, monkeypatch):
    """This is real BEGIN IMMEDIATE on two connections, not a writer stub."""
    real_status = subscriptions.status
    started = threading.Event()
    finished = threading.Event()
    errors = []

    def other_writer():
        other = None
        try:
            other = Store.open(store.path)
            started.wait()
            with other.write("state") as tx:
                tx.execute("INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done, live_state) "
                           "VALUES ('cc-concurrent', 'claude', 'worker', 0, 0, 0, 'running')")
        except BaseException as error:
            errors.append(error)
        finally:
            if other is not None:
                other.close()
            finished.set()

    def held_status(*, ctx):
        started.set()
        assert finished.wait(5), "another Store.write waited for status to return"
        assert not errors
        return real_status(ctx=ctx)

    worker = threading.Thread(target=other_writer)
    monkeypatch.setattr(subscriptions, "status", held_status)
    worker.start()
    try:
        assert press(store)["version"] == 8
    finally:
        started.set()
        worker.join(10)
    assert not worker.is_alive()
    assert not errors
    assert store.read("SELECT id FROM sessions WHERE id = 'cc-concurrent'")


def test_fresh_status_and_context_per_press_before_any_gate_write(store, facts, monkeypatch):
    real_write = store.write
    real_status = subscriptions.status
    in_write = False

    @contextmanager
    def write(module):
        nonlocal in_write
        with real_write(module) as tx:
            in_write = True
            try:
                yield tx
            finally:
                in_write = False

    def status(*, ctx):
        assert not in_write and store._tx is None
        return real_status(ctx=ctx)

    monkeypatch.setattr(store, "write", write)
    monkeypatch.setattr(subscriptions, "status", status)
    press(store)
    with store.write("neon_gate") as tx:
        tx.execute("UPDATE neon_gate SET state = 'closed', version = 8 WHERE id = 1")
    facts.rows = []
    refuses(store, "login_not_enrolled", expected_version=8)
    assert len(facts.contexts) == 2
    assert facts.contexts[0] is not facts.contexts[1]


def test_repeated_attestation_can_refuse_without_writing(store, facts, monkeypatch):
    calls = []

    def attest(**kw):
        calls.append(kw)
        if len(calls) == 2:
            raise identity.IdentityRefused("not_attested", "fixture unit changed")
        return "app", "oc-manager-app"

    monkeypatch.setattr(identity, "attested_unit", attest)
    refuses(store, "not_attested")
    assert len(facts.contexts) == 1


def test_app_cas_is_not_retried_and_first_row_uses_zero(store, facts):
    refuses(store, "gate_version_mismatch", expected_version=6)
    assert len(facts.contexts) == 1
    empty = Store.memory()
    try:
        state_schema.ensure(empty)
        gate_schema.ensure(empty)
        assert press(empty, expected_version=0)["version"] == 1
    finally:
        empty.close()


@pytest.mark.parametrize("role", [True, False])
def test_session_path_stays_independent(store, facts, monkeypatch, role):
    with store.write("state") as tx:
        tx.execute("INSERT INTO sessions (id, engine, role, seat, holds_seat, covered_seq, close_on_done, live_state) "
                   "VALUES ('ses_primary_fixture', 'opencode', 'manager', ?, ?, 0, 0, 'running')",
                   ("role:primary" if role else None, int(role)))
    monkeypatch.setattr(subscriptions, "status", lambda **kw: pytest.fail("session path read subscriptions"))
    # [ap:40QKKD] rev 5, §2.2: session callers must not read the running inventory.
    monkeypatch.setattr(Room, "running_sessions", lambda *a, **kw: pytest.fail("session path read running sessions"))
    before = recorded(store)
    args = dict(state="open", expected_version=7, env={"OPENCODE_SESSION_ID": "ses_primary_fixture"},
                door=False)
    if role:
        assert gate.set_gate(store, **args)["set_by"] == "ses_primary_fixture"
    else:
        with pytest.raises(StateRefused, match="role:primary") as error:
            gate.set_gate(store, **args)
        assert error.value.code == "no_authority"
        assert recorded(store) == before


def test_require_open_refusal_codes_unchanged(store):
    with pytest.raises(StateRefused) as closed:
        gate.require_open(store)
    assert closed.value.code == "neon_gate_closed"
    empty = Store.memory()
    try:
        with pytest.raises(StateRefused) as absent:
            gate.require_open(empty)
        assert absent.value.code == "unknown_coverage"
        gate_schema.ensure(empty)
        with pytest.raises(StateRefused) as missing:
            gate.require_open(empty)
        assert missing.value.code == "no_neon_gate_recorded"
    finally:
        empty.close()


@pytest.mark.parametrize("kind", ["one", "unknown", "zero", "many"])
def test_format_check_uses_fresh_status_not_structure_label(facts, kind):
    if kind == "unknown":
        facts.login = {"status": "not known", "identity": None, "reason": "signed out"}
    elif kind == "zero":
        facts.rows = []
    elif kind == "many":
        facts.rows.append({**ACTIVE, "id": "neon:duplicate"})
    text = oc_neon_switch._format_check({"ok": True, "account": {"label": "obsolete"}, "binary": {}})
    assert "neon:unknown" not in text
    assert "obsolete" not in text
    expected = {"one": "account: neon:work (0123456789abcdef)",
                "unknown": "account: not known (signed out)",
                "zero": "account: not known (login_not_enrolled)",
                "many": "account: not known (login_ambiguous)"}[kind]
    assert expected in text
    if kind in ("zero", "many"):
        assert facts.login["identity"] in text
    assert text.startswith("neon_switch check: ok")
    assert len(facts.contexts) == 1


@pytest.mark.parametrize("structure_ok", [True, False])
def test_missing_label_does_not_change_check_exit_code(facts, monkeypatch, capsys, structure_ok):
    from claude_headless import antigravity

    facts.rows = []
    monkeypatch.setattr(antigravity, "check_login_structure", lambda **kw: {"ok": structure_ok})
    assert oc_neon_switch.main(["check"], env={}) == (0 if structure_ok else 1)
    assert "account: not known (login_not_enrolled)" in capsys.readouterr().out


def test_no_private_label_or_second_production_writer():
    assert "neon:unknown" not in (REPO / "scripts/oc_neon_switch.py").read_text()
    import ast
    import re
    found = []
    for folder in (REPO / "scripts", REPO / "transcription-pane"):
        for path in folder.rglob("*.py"):
            if path.name.startswith("test_") or "tests" in path.parts:
                continue
            text = path.read_text(encoding="utf-8")
            if re.search(r"(?:INSERT\s+INTO|UPDATE)\s+neon_gate\b", text, re.I):
                tree = ast.parse(text)
                owners = [node.name for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)
                          and any(isinstance(item, ast.Constant) and isinstance(item.value, str)
                                  and re.search(r"(?:INSERT\s+INTO|UPDATE)\s+neon_gate\b", item.value, re.I)
                                  for item in ast.walk(node))]
                found.append((path.relative_to(REPO).as_posix(), owners))
    assert found == [("scripts/engine/neon_gate/store.py", ["set_gate"])]


@pytest.fixture
def app(store, facts, monkeypatch):
    monkeypatch.syspath_prepend(str(REPO / "transcription-pane"))
    import server
    server_obj = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    server_obj.store = store
    server_obj.attestation_env = {}
    server_obj.test_door = DOOR
    monkeypatch.setattr(server.Handler, "_request_door", lambda self: self.server.test_door)
    worker = threading.Thread(target=server_obj.serve_forever, daemon=True)
    worker.start()

    def request(body, method="POST"):
        conn = http.client.HTTPConnection(*server_obj.server_address, timeout=10)
        try:
            conn.request(method, "/api/neon/gate", json.dumps(body), {"Content-Type": "application/json"})
            answer = conn.getresponse()
            return answer.status, json.loads(answer.read())
        finally:
            conn.close()

    yield server_obj, request
    server_obj.shutdown()
    worker.join()
    server_obj.server_close()


def test_http_press_runs_real_writer(app, store):
    _, request = app
    code, body = request({"action": "open"})
    assert code == 200
    assert body == recorded(store)
    assert body["set_by"] == "app:oc-manager-app"


@pytest.mark.parametrize("rows", [[ACTIVE], []], ids=["active_login", "no_login_row"])
def test_http_already_open_answers_before_either_fact(app, store, facts, monkeypatch, rows):
    facts.rows = rows
    with store.write("neon_gate") as tx:
        tx.execute("UPDATE neon_gate SET state = 'open', set_at = '2026-12-20T01:00:00Z', "
                   "set_by = 'ses_cli_fixture', version = 11 WHERE id = 1")
    seed_neon(store)
    monkeypatch.setattr(room_module, "read_process", lambda *a: "alive")
    real_read = Room.running_sessions
    session_reads = []

    def read(self, **kwargs):
        session_reads.append(kwargs)
        return real_read(self, **kwargs)

    monkeypatch.setattr(Room, "running_sessions", read)
    before = recorded(store)
    code, body = app[1]({"action": "open"})
    assert code == 200
    assert body == {**before, "already_open": True}
    assert recorded(store) == before
    assert before["version"] == 11 and before["set_by"] == "ses_cli_fixture"
    assert facts.contexts == []
    assert session_reads == []
    assert len(facts.attestations) == 1


@pytest.mark.parametrize("refusal", ["neon_session_live", "login_not_enrolled", "login_ambiguous"])
def test_http_refusal_keeps_details(app, store, facts, monkeypatch, refusal):
    if refusal == "neon_session_live":
        seed_neon(store)
        monkeypatch.setattr(room_module, "read_process", lambda *a: "alive")
        details = {"sessions": [{"id": "agy-fixture", "process": "alive"}]}
    elif refusal == "login_not_enrolled":
        facts.rows = [{**ACTIVE, "active": None}]
        details = {"row_ids": ["neon:work"], "active_null_ids": ["neon:work"]}
    else:
        facts.rows = [dict(ACTIVE), {**ACTIVE, "id": "neon:duplicate"}]
        details = {"row_ids": ["neon:work", "neon:duplicate"]}
    before = recorded(store)
    code, body = app[1]({"action": "open"})
    assert (code, body["status"]) == (409, refusal)
    assert body["details"] == details
    assert recorded(store) == before


def test_http_first_row_uses_zero(app):
    empty = Store.memory()
    try:
        state_schema.ensure(empty)
        gate_schema.ensure(empty)
        app[0].store = empty
        status, saved = app[1]({"action": "open"})
        assert status == 200
        assert saved == recorded(empty)
        assert saved["version"] == 1
    finally:
        empty.close()


def test_http_real_competing_writer_causes_cas_refusal(app, store, facts, monkeypatch):
    with store.write("state") as tx:
        tx.execute("INSERT INTO sessions (id, engine, role, seat, holds_seat, covered_seq, close_on_done, live_state) "
                   "VALUES ('ses_competing', 'opencode', 'manager', 'role:primary', 1, 0, 0, 'running')")
    real_status = subscriptions.status
    other_saved = []

    def status(*, ctx):
        other = Store.open(store.path)
        try:
            other_saved.append(gate.set_gate(
                other, state="closed", expected_version=7, env={"OPENCODE_SESSION_ID": "ses_competing"}))
        finally:
            other.close()
        return real_status(ctx=ctx)

    monkeypatch.setattr(subscriptions, "status", status)
    code, answer = app[1]({"action": "open"})
    assert (code, answer["status"]) == (409, "gate_version_mismatch")
    assert recorded(store) == other_saved[0]
    assert len(facts.contexts) == 1


@pytest.mark.parametrize("door, rows, expected, code", [
    ("loopback", [ACTIVE], "dan_door_required", 403),
    (DOOR, [], "login_not_enrolled", 409),
])
def test_http_refusal_mapping(app, store, facts, door, rows, expected, code):
    server_obj, request = app
    server_obj.test_door = door
    facts.rows = rows
    before = recorded(store)
    status, body = request({"action": "open"})
    assert (status, body["status"]) == (code, expected)
    assert recorded(store) == before


@pytest.mark.parametrize("body", [{"action": "close"}, {}, {"action": "open", "extra": True}])
def test_http_only_open_action(app, store, body):
    before = recorded(store)
    status, answer = app[1](body)
    assert (status, answer["status"]) == (400, "invalid_argument")
    assert recorded(store) == before


def test_http_failed_gate_read_is_not_first_version(app, store, monkeypatch):
    monkeypatch.setattr(Room, "neon_gate", lambda *a, **kw: {
        "ok": False, "code": "unknown_coverage", "message": "fixture gate unreadable"})
    status, answer = app[1]({"action": "open"})
    assert status != 200
    assert answer["status"] == "unknown_coverage"
    assert store.read("SELECT version FROM neon_gate")[0]["version"] == 7


def test_desktop_button_only_and_one_post_reply():
    html = (REPO / "transcription-pane/static/index.html").read_text()
    assert html.index('id="neon-usage-title"') < html.index("Open Neon Gate") < html.index("data-neon-rows")
    assert "Open Neon Gate" not in (REPO / "transcription-pane/static/m.html").read_text()
    script = r"""
const fs = require('node:fs'), vm = require('node:vm'), assert = require('node:assert/strict');
const handlers = {}, calls = [];
const button = {addEventListener(name, fn) { handlers[name] = fn; }};
const status = {textContent: ''};
const sheet = {querySelector(sel) {
  if (sel === '[data-neon-gate-open]') return button;
  if (sel === '[data-neon-gate-status]') return status;
  return null;
}};
global.window = {addEventListener() {}};
global.document = {readyState: 'complete', addEventListener() {}, querySelectorAll() { return []; },
  querySelector(sel) { return sel === '#neon-usage' ? sheet : null; }};
global.fetch = async (url, options) => {
  calls.push({url, options});
  return {ok: true, status: 200, json: async () => ({state:'open', version:8, set_by:'app:oc-manager-app'})};
};
vm.runInThisContext(fs.readFileSync(process.argv[1], 'utf8'));
(async () => {
  assert.equal(typeof handlers.click, 'function');
  await handlers.click();
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, '/api/neon/gate');
  assert.equal(calls[0].options.method, 'POST');
  assert.deepEqual(JSON.parse(calls[0].options.body), {action:'open'});
  assert.match(status.textContent, /[Oo]pened/);
  for (const value of ['open', '8', 'app:oc-manager-app']) assert.ok(status.textContent.includes(value));
  global.fetch = async (url, options) => {
    calls.push({url, options});
    return {ok:true, status:200, json:async () => ({state:'open', version:11,
      set_by:'ses_cli_fixture', already_open:true})};
  };
  await handlers.click();
  assert.equal(calls.length, 2);
  assert.match(status.textContent, /Already open/);
  assert.doesNotMatch(status.textContent, /Opened/);
  for (const value of ['open', '11', 'ses_cli_fixture']) assert.ok(status.textContent.includes(value));
  global.fetch = async (url, options) => {
    calls.push({url, options});
    return {ok:false, status:409, json:async () => ({status:'neon_session_live', error:'fixture session is alive',
      details:{sessions:[{id:'agy-fixture', process:'alive'}]}})};
  };
  await handlers.click();
  assert.equal(calls.length, 3);
  assert.match(status.textContent, /neon_session_live/);
  assert.match(status.textContent, /fixture session is alive/);
  assert.match(status.textContent, /agy-fixture/);
  global.fetch = async (url, options) => {
    calls.push({url, options});
    throw new Error('fixture connection lost');
  };
  await handlers.click();
  assert.equal(calls.length, 4);
  assert.match(status.textContent, /not known/);
  assert.match(status.textContent, /fixture connection lost/);
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    subprocess.run(["node", "-e", script, str(REPO / "transcription-pane/static/account-switch.js")],
                   check=True, timeout=15, capture_output=True, text=True)
