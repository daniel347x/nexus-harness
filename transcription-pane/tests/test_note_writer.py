"""The note writer (POST /api/note-writer): Refine schema, single-signature route, and real U2-P5 -> H6 end-to-end proofs.

Every test runs strictly on private `tmp_path` SQLite stores, real AF_UNIX socketpairs, real
`oc_seat.dispatch_two_tx`, real `claude_headless.host.Host.launch` / `launch.build_launch`, and
synthetic Python fake child scripts. Never touches the live Claude host socket, live engine store,
or a real `claude` CLI process.
"""
from __future__ import annotations

import asyncio
import http.client
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import sys
import threading
import time
from typing import Any
import unittest
import uuid

from cryptography.hazmat.primitives.asymmetric import rsa
import jwt
from jwt.algorithms import RSAAlgorithm
import pytest

REPO = Path(__file__).resolve().parents[2]
PANE = REPO / 'transcription-pane'
for _p in (str(REPO / 'scripts'), str(PANE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from claude_headless import channels, host as host_mod, launch as launch_mod, wire  # noqa: E402
from cloudflare_access import AccessVerifier  # noqa: E402
from engine import identity  # noqa: E402
from engine.alloc import schema as alloc_schema  # noqa: E402
from engine.app import schema as app_schema  # noqa: E402
from engine.desk import schema as desk_schema  # noqa: E402
from engine.login import fillers as login_fillers, schema as login_schema  # noqa: E402
from engine.mark import schema as mark_schema  # noqa: E402
from engine.operations import ensure as operations_ensure  # noqa: E402
from engine.purge import schema as purge_schema  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import schema as state_schema  # noqa: E402
from engine.store import Store as EngineStore  # noqa: E402
from engine.supervision import schema as supervision_schema  # noqa: E402
import note_writer  # noqa: E402
import oc_backend  # noqa: E402
import oc_seat  # noqa: E402
import server  # noqa: E402
import workflowy_endpoint  # noqa: E402

CLAUDE = 'claude-opus-4-5'
CLAUDE_46 = 'claude-opus-4-6'
WRITER_EMAIL = 'writer@example.invalid'
WRITER_LOGIN = login_fillers.email_identity(WRITER_EMAIL)
WRITER_SCOPE = 'acct-uuid-c3/org-uuid-c3'


@pytest.fixture(autouse=True)
def app_peer_attestation(monkeypatch):
    """Only the kernel identity boundary is substituted; real Host.connection verifies the declared act."""
    def attest(_peer, *, required_act=None, **_kwargs):
        assert required_act == 'note_writer'
        return 'app', 'oc-manager-app'
    monkeypatch.setattr(identity, 'attested_peer_unit', attest)


DEFAULT_ACCOUNT: dict[str, Any] = {
    'label': 'writer-acct',
    'config_dir': None,
    'identity': f'oauth:{WRITER_EMAIL}',
    'epoch': 1,
}

_TEAM = 'fixture-team.cloudflareaccess.com'
_AUD = 'fixture-aud-c3-note-writer'
_EMAIL = 'dan@example.test'
_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_KID = 'fixture-kid-c3'


def _access_headers() -> dict[str, str]:
    now = int(time.time())
    token = jwt.encode(
        {'aud': [_AUD], 'iss': 'https://' + _TEAM, 'email': _EMAIL,
         'iat': now, 'nbf': now, 'exp': now + 600, 'type': 'app', 'sub': 'fixture-user'},
        _KEY, algorithm='RS256', headers={'kid': _KID},
    )
    return {'Cf-Access-Jwt-Assertion': token}


def _access_verifier() -> AccessVerifier:
    jwks = {'keys': [{**json.loads(RSAAlgorithm.to_jwk(_KEY.public_key())), 'kid': _KID, 'alg': 'RS256', 'use': 'sig'}]}
    return AccessVerifier(_TEAM, _AUD, _EMAIL, fetch=lambda url: jwks)


def _stage_oc_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    cfg = tmp_path / 'oc_config.json'
    cfg.write_text(
        json.dumps({
            'claude_max_seats': 50,
            'claude_quota_seven_day': 0.97,
            'max_live_manager_forks': 12,
            'fork_context_limit': 0.9,
        }),
        encoding='utf-8',
    )
    monkeypatch.setattr(login_fillers, 'DEFAULT_OC_CONFIG_PATH', cfg)
    return cfg


def _seed_writer_login(store: EngineStore) -> None:
    with store.write('login') as tx:
        tx.execute(
            'INSERT OR REPLACE INTO login_selection '
            '(engine, label, config_dir, identity, scope, version, selected_at) '
            "VALUES ('claude', ?, 'default', ?, ?, 1, '2026-12-16T00:00:00Z')",
            ('writer-acct', WRITER_LOGIN, WRITER_SCOPE),
        )


def _writer_auth_reader(_config_dir: str | None) -> dict[str, Any]:
    return {
        'loggedIn': True,
        'authMethod': 'claude.ai',
        'apiProvider': 'firstParty',
        'email': WRITER_EMAIL,
        'accountId': 'acct-uuid-c3',
        'subscriptionType': 'max',
        'loginExpiresAt': None,
    }


def _writer_bound_usage_reader(_config_dir: str | None, *, login_expires_at) -> dict[str, Any]:
    return {
        'ok': True,
        'auth_refused': False,
        'profile_ok': True,
        'usage_ok': True,
        'scope': WRITER_SCOPE,
        'profile_email': WRITER_EMAIL,
        'profile_identity': WRITER_LOGIN,
        'usage': {
            'seven_day': {'utilization': 12.0},
            'five_hour': {'utilization': 8.0},
        },
        'profile_error': None,
        'usage_error': None,
    }


def _open_full_engine(tmp_path: Path, name: str = 'engine.sqlite3', *, seed_login: bool = True) -> EngineStore:
    store = EngineStore.open(tmp_path / name, create=True)
    state_schema.ensure(store)
    alloc_schema.ensure(store)
    supervision_schema.ensure(store)
    purge_schema.ensure(store)
    mark_schema.ensure(store)
    desk_schema.ensure(store)
    login_schema.ensure(store)
    app_schema.ensure(store)
    operations_ensure(store)
    if seed_login:
        _seed_writer_login(store)
    return store


def _write_ownership_without_note_writer(tmp_path: Path) -> Path:
    src = identity.DEFAULT_OWNERSHIP_CONFIG.read_text(encoding='utf-8')
    needle = ', "note_writer"'
    assert needle in src
    dst = tmp_path / 'field_ownership_no_note_writer.toml'
    dst.write_text(src.replace(needle, '', 1), encoding='utf-8')
    return dst


def _write_fake_writer_cli(
    tmp_path: Path,
    *,
    filename: str = 'fake_claude_writer.py',
    applied_model: str = CLAUDE_46,
    account_email: str = WRITER_EMAIL,
    org_uuid: str = 'org-uuid-c3',
    assistant_text: str = 'Refined note text.',
    result_field: str | None = 'Refined note text.',
    is_error: bool = False,
    subtype: str = 'success',
    duration_ms: int = 321,
    crash_before_result: bool = False,
    omit_get_settings_model: bool = False,
    record_file: Path | None = None,
) -> Path:
    script = tmp_path / filename
    script.write_text(
        'import json, os, sys\n'
        f'MODEL = {applied_model!r}\n'
        f'EMAIL = {account_email!r}\n'
        f'ORG_UUID = {org_uuid!r}\n'
        f'ASSISTANT_TEXT = {assistant_text!r}\n'
        f'RESULT_FIELD = {result_field!r}\n'
        f'IS_ERROR = {is_error!r}\n'
        f'SUBTYPE = {subtype!r}\n'
        f'DURATION_MS = {duration_ms!r}\n'
        f'CRASH_BEFORE_RESULT = {crash_before_result!r}\n'
        f'OMIT_SETTINGS_MODEL = {omit_get_settings_model!r}\n'
        f'RECORD_FILE = {str(record_file) if record_file else ""!r}\n'
        'received = []\n'
        'def _flush_record():\n'
        '    if RECORD_FILE:\n'
        '        with open(RECORD_FILE, "w", encoding="utf-8") as fh:\n'
        '            json.dump({\n'
        '                "received": received,\n'
        '                "max_output_tokens_env": os.environ.get("CLAUDE_CODE_MAX_OUTPUT_TOKENS"),\n'
        '                "execution_id_env": os.environ.get("CC_CONTEXT_EXECUTION_ID"),\n'
        '            }, fh)\n'
        'print(json.dumps({"type": "system", "subtype": "init", "model": MODEL}), flush=True)\n'
        'for line in sys.stdin:\n'
        '    line = line.strip()\n'
        '    if not line:\n'
        '        continue\n'
        '    msg = json.loads(line)\n'
        '    received.append(msg)\n'
        '    _flush_record()\n'
        '    if msg.get("type") == "control_request":\n'
        '        rid = msg["request_id"]\n'
        '        sub = msg["request"]["subtype"]\n'
        '        if sub == "initialize":\n'
        '            body = {"account": {"email": EMAIL}, "stored_login_organization_uuid": ORG_UUID}\n'
        '            print(json.dumps({"type": "control_response", "response": {"subtype": "success", "request_id": rid, "response": body}}), flush=True)\n'
        '        elif sub == "get_settings":\n'
        '            applied = {"effort": "high", "apiProvider": "firstParty"} if OMIT_SETTINGS_MODEL else {"model": MODEL, "effort": "high", "apiProvider": "firstParty"}\n'
        '            body = {"applied": applied, "errors": [], "withheld": False, "served_settings_state": "ok", "sources": [{"source": "flagSettings"}]}\n'
        '            print(json.dumps({"type": "control_response", "response": {"subtype": "success", "request_id": rid, "response": body}}), flush=True)\n'
        '    elif msg.get("type") == "user":\n'
        '        if CRASH_BEFORE_RESULT:\n'
        '            sys.exit(0)\n'
        '        if ASSISTANT_TEXT:\n'
        '            print(json.dumps({\n'
        '                "type": "assistant",\n'
        '                "message": {\n'
        '                    "model": MODEL,\n'
        '                    "content": [{"type": "text", "text": ASSISTANT_TEXT}],\n'
        '                    "usage": {"input_tokens": 120, "output_tokens": 45},\n'
        '                },\n'
        '            }), flush=True)\n'
        '        res_frame = {\n'
        '            "type": "result",\n'
        '            "subtype": SUBTYPE,\n'
        '            "is_error": IS_ERROR,\n'
        '            "duration_ms": DURATION_MS,\n'
        '            "usage": {"input_tokens": 120, "output_tokens": 45},\n'
        '            "modelUsage": {MODEL: {"contextWindow": 1000000}},\n'
        '        }\n'
        '        if RESULT_FIELD is not None:\n'
        '            res_frame["result"] = RESULT_FIELD\n'
        '        print(json.dumps(res_frame), flush=True)\n',
        encoding='utf-8',
    )
    return script


def _real_build_with_fake_cli(script: Path, *, seen_builder_kwargs: list[dict[str, Any]] | None = None):
    def _builder(
        session_dir: Path,
        *,
        native_uuid: str,
        cwd: str,
        model: str,
        effort: str,
        system_prompt: str,
        resume: bool = False,
        generation: int = 1,
        sealed_writer: bool = False,
        output_tokens: int | None = None,
    ) -> dict[str, Any]:
        if seen_builder_kwargs is not None:
            seen_builder_kwargs.append({
                'native_uuid': native_uuid,
                'cwd': cwd,
                'model': model,
                'effort': effort,
                'system_prompt': system_prompt,
                'resume': resume,
                'generation': generation,
                'sealed_writer': sealed_writer,
                'output_tokens': output_tokens,
            })
        spec = launch_mod.build_launch(
            session_dir,
            native_uuid=native_uuid,
            cwd=cwd,
            model=model,
            effort=effort,
            system_prompt=system_prompt,
            resume=resume,
            role='worker',
            account=dict(DEFAULT_ACCOUNT),
            generation=generation,
            sealed_writer=sealed_writer,
            output_tokens=output_tokens,
            environ={'PATH': os.environ.get('PATH', '/usr/bin')},
            workflowy_url=None if sealed_writer else 'http://127.0.0.1:8766/mcp',
        )
        launch_mod._write_private(
            session_dir / 'launch.json',
            (json.dumps(spec['safe'], indent=2, sort_keys=True) + '\n').encode('utf-8'),
        )
        return {**spec, 'argv': [sys.executable, '-u', str(script)]}

    return _builder


class _SocketpairHostConnection:
    """Synchronous HostConnection adapter driving real Host.connection over an AF_UNIX socketpair."""

    def __init__(self, host: host_mod.Host, *, on_call=None):
        self.host = host
        self.on_call = on_call
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def call(self, method: str, **params: Any) -> dict[str, Any]:
        self.calls.append((method, dict(params)))
        wire_params = dict(params)

        async def _exchange() -> dict[str, Any]:
            tail_task = asyncio.create_task(channels.tail_tick(self.host))
            cli_sock, srv_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
            srv_reader, srv_writer = await asyncio.open_connection(sock=srv_sock)
            cli_reader, cli_writer = await asyncio.open_connection(sock=cli_sock)
            conn_task = asyncio.create_task(self.host.connection(srv_reader, srv_writer))
            try:
                await wire.write_packet(cli_writer, {'method': method, 'params': wire_params})
                return await wire.read_packet(cli_reader)
            finally:
                cli_writer.close()
                try:
                    await cli_writer.wait_closed()
                except ConnectionError:
                    pass
                await conn_task
                tail_task.cancel()
                await asyncio.gather(tail_task, return_exceptions=True)

        resp = asyncio.run(_exchange())
        if self.on_call is not None:
            self.on_call(method, params, resp)
        if not resp.get('ok'):
            code = resp.get('code') if isinstance(resp.get('code'), str) else None
            msg = str(resp.get('message') or resp.get('error') or 'host RPC failed')
            extra = resp.get('extra') if isinstance(resp.get('extra'), dict) else {}
            raise oc_backend.SeatError(
                f'❌ Claude host {method}: {msg}',
                oc_backend.EXIT_ERROR,
                lost=False,
                error={'code': code or 'operation_failed', 'message': msg, 'extra': extra},
            )
        return resp['result']


class Clock:
    """A monotonic test clock: one second per reading, never the wall clock."""

    def __init__(self):
        self.now = 0.0

    def __call__(self):
        self.now += 1.0
        return self.now


class Start:
    """The injected admitted-start double taking the exact declared signature."""

    def __init__(self, reply=None):
        self.calls = []
        self.reply = reply if reply is not None else note_writer.AdmittedReply(
            text='written', session='cc-2', generation=1, model=CLAUDE, account='dan@example',
            duration_ms=12, usage={'input_tokens': 7, 'output_tokens': 9})

    def __call__(self, *, system, user, model, effort, output_tokens=None, gone=None, operation_id=None, door=None):
        self.calls.append({
            'system': system,
            'user': user,
            'model': model,
            'effort': effort,
            'output_tokens': output_tokens,
            'gone': gone,
            'operation_id': operation_id,
            'door': door,
        })
        return self.reply


def write(start, **overrides):
    args = {'output_tokens': None, 'start': start, 'clock': Clock()}
    args.update(overrides)
    return note_writer.write('SYSTEM\r\n  exact  ', 'USER  text\r\n', CLAUDE, 'high', **args)


class WriterContractTests(unittest.TestCase):
    def test_exact_strings_model_effort_output_tokens_operation_id_and_door_reach_the_start(self):
        start = Start()
        reply = write(start, output_tokens=4096, operation_id='op-abc', door='paired:dan-iphone')
        self.assertEqual(start.calls, [{
            'system': 'SYSTEM\r\n  exact  ',
            'user': 'USER  text\r\n',
            'model': CLAUDE,
            'effort': 'high',
            'output_tokens': 4096,
            'gone': None,
            'operation_id': 'op-abc',
            'door': 'paired:dan-iphone',
        }])
        self.assertEqual(reply['text'], 'written')
        self.assertEqual(reply['model'], CLAUDE)
        self.assertEqual(reply['effort'], 'high')
        self.assertEqual(reply['account'], 'dan@example')
        self.assertEqual(reply['usage'], {'input_tokens': 7, 'output_tokens': 9,
                                          'cache_read_input_tokens': None,
                                          'cache_creation_input_tokens': None})
        self.assertEqual(reply['route'], {'backend': 'claude', 'admittedStart': True,
                                          'session': 'cc-2', 'generation': 1})

    def test_confirmed_canonical_model_strips_prefix_and_unconfirmed_stays_none(self):
        canonical = Start(note_writer.AdmittedReply(
            text='ok', session='cc-3', generation=1, model='anthropic/claude-opus-4-6', account='oauth:dan@example'))
        self.assertEqual(write(canonical)['model'], 'claude-opus-4-6')

        unconfirmed = Start(note_writer.AdmittedReply(
            text='ok', session='cc-4', generation=1, model=None, account='oauth:dan@example'))
        self.assertIsNone(write(unconfirmed)['model'])

    def test_output_tokens_is_none_or_a_strict_positive_int(self):
        self.assertEqual(write(Start())['text'], 'written')
        for bad in (0, -1, True, 1.5, '5', 2**64):
            with self.subTest(bad=bad):
                with self.assertRaises(note_writer.WriterError) as caught:
                    write(Start(), output_tokens=bad)
                self.assertEqual(caught.exception.code, 400)
                self.assertEqual(caught.exception.status, 'schema')
                self.assertEqual(str(caught.exception), 'output tokens must be a positive integer')
                self.assertEqual(caught.exception.detail_code, 'writer_invalid_request')

    def test_schema_refusals_are_plain_400s(self):
        cases = [
            ('s', 'u', CLAUDE, 'ultra', 'thinking must be one of '),
            ('s', 'u', 'not-a-model', 'high', 'model must be a Claude model id'),
            ('', 'u', CLAUDE, 'high', 'the system prompt must be text up to 64 KiB'),
            ('s\0', 'u', CLAUDE, 'high', 'the system prompt must be text up to 64 KiB'),
            ('s' * (note_writer.SYSTEM_LIMIT + 1), 'u', CLAUDE, 'high', 'the system prompt'),
            ('s', '  ', CLAUDE, 'high', 'the prompt is empty'),
            ('s', 5, CLAUDE, 'high', 'user must be a non-empty string or a structured block list'),
        ]
        for system, user, model, effort, words in cases:
            with self.subTest(words=words):
                with self.assertRaises(note_writer.WriterError) as caught:
                    note_writer.write(system, user, model, effort, start=Start(), clock=Clock())
                self.assertEqual(caught.exception.code, 400)
                self.assertEqual(caught.exception.status, 'schema')
                self.assertIn(words, str(caught.exception))

    def test_gone_before_the_start_starts_nothing(self):
        start = Start()
        with self.assertRaises(note_writer.WriterError) as caught:
            write(start, gone=lambda: True)
        self.assertEqual((caught.exception.code, caught.exception.status), (499, 'gone'))
        self.assertEqual(start.calls, [])

    def test_gone_after_the_start_reports_the_page_gone(self):
        start = Start()
        with self.assertRaises(note_writer.WriterError) as caught:
            write(start, gone=lambda: True if start.calls else False)
        self.assertEqual((caught.exception.code, caught.exception.status), (499, 'gone'))
        self.assertEqual(len(start.calls), 1)

    def test_empty_text_is_a_plain_failure(self):
        start = Start(note_writer.AdmittedReply(text='   '))
        with self.assertRaises(note_writer.WriterError) as caught:
            write(start)
        self.assertEqual((caught.exception.code, caught.exception.status), (502, 'claude'))
        self.assertEqual(caught.exception.detail_code, 'claude_empty_text')

    def test_a_non_reply_answer_is_a_plain_failure(self):
        with self.assertRaises(note_writer.WriterError) as caught:
            write(lambda **kwargs: {'text': 'x'})
        self.assertEqual((caught.exception.code, caught.exception.status), (502, 'cli'))

    def test_typed_writer_result_is_additive_and_the_text_is_unchanged(self):
        payload = {'schema_version': 1, 'outcome': 'ok',
                   'note_parts': [{'kind': 'dan', 'authorship_source': 'human_typed',
                                   'text': 'mine', 'source_refs': []}]}
        text = 'prose\n' + json.dumps(payload)
        reply = write(Start(note_writer.AdmittedReply(text=text)))
        self.assertEqual(reply['text'], text)
        self.assertEqual(reply['schema_version'], 1)
        self.assertEqual(reply['note_parts'], payload['note_parts'])

    def test_default_start_fails_loudly_without_engine_store_and_never_touches_live_host(self):
        # conftest isolates OC_ENGINE_DIR to an empty tmp_path dir; Store.open() refuses store_missing.
        with self.assertRaises(note_writer.WriterError) as caught:
            note_writer.write('s', 'u', CLAUDE, 'high')
        self.assertEqual(caught.exception.code, 503)
        self.assertEqual(caught.exception.status, 'unavailable')
        self.assertEqual(caught.exception.detail_code, 'engine_store_unavailable')


class GrammarTests(unittest.TestCase):
    def test_parse_choice_keeps_the_catalog_grammar(self):
        self.assertEqual(note_writer.parse_choice('claude-opus-4-5'), (CLAUDE, 'high'))
        self.assertEqual(note_writer.parse_choice('anthropic/claude-opus-4-5:xhigh'),
                         (CLAUDE, 'xhigh'))
        self.assertEqual(note_writer.parse_choice('opencode/some-model:low'),
                         ('opencode/some-model', 'low'))
        with self.assertRaises(ValueError):
            note_writer.parse_choice('claude-opus-4-5:ultra')
        with self.assertRaises(ValueError):
            note_writer.parse_choice('opencode/some-model#high:low')

    def test_no_print_transport_or_clock_constant_survives(self):
        for gone in ('TIME_LIMIT', 'WORKDIR', 'argv', 'environment', 'capture_route', '_native_status',
                     '_unsealed', '_write_claude', 'WriterRoute', 'OpenCodeRoute'):
            self.assertFalse(hasattr(note_writer, gone), f'note_writer.{gone} must not exist')


def test_memory_sealed_call_uses_real_background_policy_signature(monkeypatch):
    from memory import note_parts
    import oc_client
    calls = []
    def generated(method, path, payload):
        calls.append((method, path, payload))
        return 200, {"text": '{"notes": []}'}
    monkeypatch.setattr(oc_client, "oc_request", generated)
    result = note_parts.sealed_call("Classify these notes.", '{"notes": []}')
    assert result["text"] == '{"notes": []}'
    assert len(calls) == 1
    assert calls[0][1] == "/api/experimental/generate/text"
    assert calls[0][2]["model"]["id"] == "gpt-6.1-sol"
    assert calls[0][2]["model"]["variant"] == "high"


def _start_route_server(*, writer_fn, access_verifier=None):
    httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
    httpd.note_writer = writer_fn
    if access_verifier is not None:
        httpd.access_verifier = access_verifier
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, thread


def _http_post(port: int, path: str, body: dict[str, Any], headers: dict[str, str] | None = None):
    conn = http.client.HTTPConnection('127.0.0.1', port)
    try:
        hdrs = {'Content-Type': 'application/json', **(headers or {})}
        conn.request('POST', path, json.dumps(body).encode('utf-8'), hdrs)
        resp = conn.getresponse()
        raw = resp.read().decode('utf-8', errors='replace')
        parsed = json.loads(raw) if raw.strip() else None
        return resp.status, parsed
    finally:
        conn.close()


def test_note_writer_route_mints_operation_id_forwards_dan_door_and_enforces_one_signature():
    seen: list[dict[str, Any]] = []

    def real_sig_writer(system, user, model, effort, *, gone=None, output_tokens=None, operation_id=None, door=None):
        seen.append({
            'system': system,
            'user': user,
            'model': model,
            'effort': effort,
            'gone_callable': callable(gone),
            'output_tokens': output_tokens,
            'operation_id': operation_id,
            'door': door,
        })
        return {
            'text': 'Polished',
            'model': CLAUDE_46,
            'effort': effort,
            'account': WRITER_LOGIN,
            'seconds': 0.1,
            'durationMs': 100,
            'usage': {'input_tokens': 10, 'output_tokens': 5,
                      'cache_read_input_tokens': None, 'cache_creation_input_tokens': None},
            'route': {'backend': 'claude', 'admittedStart': True, 'session': 'cc-r1', 'generation': 1},
        }

    httpd, thread = _start_route_server(writer_fn=real_sig_writer, access_verifier=_access_verifier())
    try:
        port = httpd.server_address[1]
        payload = {
            'schemaVersion': 1,
            'system': 'EXACT_SYS',
            'user': 'EXACT_USR',
            'model': CLAUDE_46,
            'effort': 'high',
            'outputTokens': 2048,
        }

        # Loopback refused 403 dan_door_required with zero writer calls.
        code, body = _http_post(port, '/api/note-writer', payload)
        assert (code, body['status']) == (403, 'dan_door_required')
        assert seen == []

        # Extra browser fields (like operationId) remain refused: browser schema stays Refine's unchanged v1.
        code, body = _http_post(port, '/api/note-writer', {**payload, 'operationId': 'client-injected'}, _access_headers())
        assert (code, body['status']) == (400, 'schema')
        assert seen == []

        # Verified Dan door mints fresh UUIDv4 operation_id and forwards (operation_id, door, output_tokens).
        code, body = _http_post(port, '/api/note-writer', payload, _access_headers())
        assert code == 200
        assert body['schemaVersion'] == 1
        assert body['text'] == 'Polished'
        assert len(seen) == 1
        call1 = seen[0]
        parsed_uuid = uuid.UUID(call1['operation_id'])
        assert parsed_uuid.version == 4
        assert call1['door'] == f'cloudflare_access:{_EMAIL}'
        assert call1['output_tokens'] == 2048
        assert call1['gone_callable'] is True

        # Second call without outputTokens mints a distinct UUIDv4 and forwards output_tokens=None.
        no_tok = {k: v for k, v in payload.items() if k != 'outputTokens'}
        code2, _ = _http_post(port, '/api/note-writer', no_tok, _access_headers())
        assert code2 == 200
        assert len(seen) == 2
        assert seen[1]['operation_id'] != call1['operation_id']
        assert seen[1]['output_tokens'] is None
        assert uuid.UUID(seen[1]['operation_id']).version == 4

        # WriterError surfaces its HTTP status code and status word cleanly.
        def failing_writer(system, user, model, effort, *, gone=None, output_tokens=None, operation_id=None, door=None):
            raise note_writer.WriterError(503, 'unavailable', 'host exiting', detail_code='host_exiting')

        httpd.note_writer = failing_writer
        code_err, body_err = _http_post(port, '/api/note-writer', no_tok, _access_headers())
        assert code_err == 503
        assert body_err == {'schemaVersion': 1, 'status': 'unavailable', 'error': 'host exiting'}

        # Binding overrule: no signature-tolerance probe — a legacy double omitting operation_id/door fails loudly.
        def legacy_double(system, user, model, effort, *, gone=None, output_tokens=None):
            return {'text': 'should never run'}

        httpd.note_writer = legacy_double
        code_bad, body_bad = _http_post(port, '/api/note-writer', no_tok, _access_headers())
        assert code_bad == 503
        assert body_bad['status'] == 'request_failed'
        assert 'TypeError' in body_bad['error'] and 'operation_id' in body_bad['error']
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def test_admitted_start_e2e_reaches_dispatch_two_tx_and_h6_host_launch_with_output_tokens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Real note_writer.write -> admitted_start -> oc_seat.dispatch_two_tx -> H6 Host.launch on private store."""
    cfg = _stage_oc_config(tmp_path, monkeypatch)
    monkeypatch.setattr(workflowy_endpoint, 'DEFAULT_OPENCODE_CONFIG', tmp_path / 'missing.json')
    monkeypatch.setattr(identity, 'attested_unit', lambda environ=None: ('app', 'oc-manager-app'))

    eng = _open_full_engine(tmp_path)
    room = Room.over(eng)
    record_file = tmp_path / 'child_record.json'
    builder_calls: list[dict[str, Any]] = []
    script = _write_fake_writer_cli(
        tmp_path,
        applied_model=CLAUDE_46,
        account_email=WRITER_EMAIL,
        org_uuid='org-uuid-c3',
        assistant_text='Polished note.',
        result_field='Polished note.',
        duration_ms=321,
        record_file=record_file,
    )
    h = host_mod.Host(
        root=tmp_path / 'host-root',
        socket_path=tmp_path / 'host.sock',
        engine_store=eng,
        auth_reader=_writer_auth_reader,
        bound_usage_reader=_writer_bound_usage_reader,
        f1_config_path=cfg,
        launch_builder=_real_build_with_fake_cli(script, seen_builder_kwargs=builder_calls),
    )
    conn = _SocketpairHostConnection(h)
    cwd = tmp_path / 'work'
    cwd.mkdir()

    try:
        reply = note_writer.write(
            'EXACT_SYSTEM_PROMPT',
            'EXACT_USER_BODY',
            CLAUDE_46,
            'high',
            output_tokens=4096,
            operation_id='op-e2e-001',
            door='paired:dan-iphone',
            start=lambda **kw: note_writer.admitted_start(
                **kw,
                store=eng,
                room=room,
                host=conn,
                env={},
                cwd=str(cwd),
                catalog=oc_seat.load_provider_catalog(),
            ),
            clock=Clock(),
        )

        # Exactly one existing 'launch' IPC verb carrying sealed_writer + output_tokens + one_shot_user + start_key.
        assert len(conn.calls) == 1
        verb, rpc = conn.calls[0]
        assert verb == 'launch'
        assert rpc['sealed_writer'] is True
        assert rpc['output_tokens'] == 4096
        assert rpc['one_shot_user'] == 'EXACT_USER_BODY'
        assert rpc['start_key'] == 'app:note-writer:op-e2e-001'
        assert rpc['role'] == 'worker'
        assert rpc['close_on_done'] == 1
        assert rpc['program'] is None
        assert rpc['parent'] is None
        assert rpc['system_prompt'] == 'EXACT_SYSTEM_PROMPT'
        assert 'preflight' not in rpc
        assert 'account' not in rpc

        # Launch builder always received sealed_writer=True and output_tokens=4096.
        assert len(builder_calls) == 1
        assert builder_calls[0]['sealed_writer'] is True
        assert builder_calls[0]['output_tokens'] == 4096

        # Reply carries single-source confirmed model, X4-verified row login, usage, and route.
        exec_id = reply['route']['session']
        assert reply['text'] == 'Polished note.'
        assert reply['model'] == CLAUDE_46
        assert reply['effort'] == 'high'
        assert reply['account'] == WRITER_LOGIN
        assert reply['durationMs'] == 321
        assert reply['usage'] == {
            'input_tokens': 120,
            'output_tokens': 45,
            'cache_read_input_tokens': None,
            'cache_creation_input_tokens': None,
        }
        assert reply['route'] == {
            'backend': 'claude',
            'admittedStart': True,
            'session': exec_id,
            'generation': 1,
        }

        # Child env + birth snapshot proofs (output_tokens -> CLAUDE_CODE_MAX_OUTPUT_TOKENS, empty mcp.json).
        row = eng.read('SELECT * FROM sessions WHERE id = ?', (exec_id,))[0]
        assert row['row'] == 'MGR_TOOL.note_writer'
        assert row['app_act'] == 'note_writer'
        run_dir = Path(row['run_dir'])
        assert (run_dir / 'prompt.md').read_text(encoding='utf-8') == 'EXACT_SYSTEM_PROMPT'
        assert json.loads((run_dir / 'mcp.json').read_text(encoding='utf-8')) == {'mcpServers': {}}
        settings_doc = json.loads((run_dir / 'settings.json').read_text(encoding='utf-8'))
        assert settings_doc['env']['CLAUDE_CODE_MAX_OUTPUT_TOKENS'] == '4096'

        child_rec = json.loads(record_file.read_text(encoding='utf-8'))
        assert child_rec['max_output_tokens_env'] == '4096'
        assert child_rec['execution_id_env'] == exec_id
        user_frames = [m for m in child_rec['received'] if m.get('type') == 'user']
        assert user_frames == [{'type': 'user', 'message': {'role': 'user', 'content': 'EXACT_USER_BODY'}}]

        # Core row drained by H6 and act-stopped via attested app:oc-manager-app in K2e finally ([ap:40QKKD] rev 4 §§2.1, 4.1).
        assert row['engine'] == 'claude'
        assert row['role'] == 'worker'
        assert row['close_on_done'] == 1
        assert row['drained_generation'] == 1
        assert row['live_state'] == 'stopped'
        assert row['stop_act_generation'] == 1
        assert row['close_requested_at'] is None
        assert row['close_requested_by'] is None
        assert reply['account'] == row['login']
        assert eng.read("SELECT id FROM messages WHERE key NOT LIKE 'deadline:%'") == []
        assert eng.read("SELECT id FROM messages WHERE state = 'waiting'") == []
    finally:
        h.close_stores()
        eng.close()


def test_admitted_start_e2e_unconfirmed_model_stays_none_and_account_is_row_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """When get_settings omits applied.model, reply['model'] stays None (not known), never guessed or defaulted."""
    cfg = _stage_oc_config(tmp_path, monkeypatch)
    monkeypatch.setattr(workflowy_endpoint, 'DEFAULT_OPENCODE_CONFIG', tmp_path / 'missing.json')
    monkeypatch.setattr(identity, 'attested_unit', lambda environ=None: ('app', 'oc-manager-app'))

    eng = _open_full_engine(tmp_path)
    room = Room.over(eng)
    script = _write_fake_writer_cli(
        tmp_path,
        filename='fake_unconfirmed.py',
        assistant_text='Assistant only text.',
        result_field=None,
        omit_get_settings_model=True,
    )
    h = host_mod.Host(
        root=tmp_path / 'host-root',
        socket_path=tmp_path / 'host.sock',
        engine_store=eng,
        auth_reader=_writer_auth_reader,
        bound_usage_reader=_writer_bound_usage_reader,
        f1_config_path=cfg,
        launch_builder=_real_build_with_fake_cli(script),
    )
    conn = _SocketpairHostConnection(h)
    cwd = tmp_path / 'work'
    cwd.mkdir()

    try:
        reply = note_writer.write(
            'SYS',
            'USR',
            CLAUDE_46,
            'high',
            operation_id='op-unconfirmed-1',
            door='cloudflare_access:dan@example.test',
            start=lambda **kw: note_writer.admitted_start(
                **kw,
                store=eng,
                room=room,
                host=conn,
                env={},
                cwd=str(cwd),
                catalog=oc_seat.load_provider_catalog(),
            ),
            clock=Clock(),
        )
        assert reply['text'] == 'Assistant only text.'
        assert reply['model'] is None
        row = eng.read('SELECT login, model, live_state, stop_act_generation, drained_generation FROM sessions WHERE id = ?',
                       (reply['route']['session'],))[0]
        assert row['model'] is None
        assert reply['account'] == row['login'] == WRITER_LOGIN
        assert row['drained_generation'] == 1
        # Act-stopped via mark_stopped(cause='act'); close_requested_by is retired ([ap:40QKKD] rev 4 §§2.1, 4.1).
        assert row['live_state'] == 'stopped'
        assert row['stop_act_generation'] == 1
    finally:
        h.close_stores()
        eng.close()


@pytest.mark.parametrize(
    'case,cli_kwargs,expected_http,expected_status,expected_detail',
    [
        ('writer_error', {'is_error': True, 'subtype': 'error_during_execution', 'result_field': 'boom'},
         502, 'claude', 'claude_writer_error'),
        ('empty_text', {'assistant_text': '', 'result_field': '   '},
         502, 'claude', 'claude_empty_text'),
        ('crash_before_result', {'crash_before_result': True},
         502, 'claude', 'writer_exited_before_result'),
        ('x4_org_mismatch', {'org_uuid': 'wrong-org-uuid'},
         502, 'claude', 'initialize_org_mismatch'),
    ],
)
def test_admitted_start_e2e_maps_h6_errors_by_name_and_closes_session_row(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    cli_kwargs: dict[str, Any],
    expected_http: int,
    expected_status: str,
    expected_detail: str,
):
    """Every H6 post-start failure maps by exact code into WriterError and leaves the row drained & closed."""
    cfg = _stage_oc_config(tmp_path, monkeypatch)
    monkeypatch.setattr(workflowy_endpoint, 'DEFAULT_OPENCODE_CONFIG', tmp_path / 'missing.json')
    monkeypatch.setattr(identity, 'attested_unit', lambda environ=None: ('app', 'oc-manager-app'))

    eng = _open_full_engine(tmp_path, name=f'err_{case}.sqlite3')
    room = Room.over(eng)
    script = _write_fake_writer_cli(tmp_path, filename=f'fake_{case}.py', **cli_kwargs)
    h = host_mod.Host(
        root=tmp_path / f'host-{case}',
        socket_path=tmp_path / f'host-{case}.sock',
        engine_store=eng,
        auth_reader=_writer_auth_reader,
        bound_usage_reader=_writer_bound_usage_reader,
        f1_config_path=cfg,
        launch_builder=_real_build_with_fake_cli(script),
    )
    conn = _SocketpairHostConnection(h)
    cwd = tmp_path / f'work-{case}'
    cwd.mkdir()

    try:
        with pytest.raises(note_writer.WriterError) as caught:
            note_writer.admitted_start(
                system='SYS',
                user='USR',
                model=CLAUDE_46,
                effort='high',
                operation_id=f'op-{case}',
                door='paired:dan-iphone',
                store=eng,
                room=room,
                host=conn,
                env={},
                cwd=str(cwd),
                catalog=oc_seat.load_provider_catalog(),
            )
        err = caught.value
        assert (err.code, err.status, err.detail_code) == (expected_http, expected_status, expected_detail)

        rows = eng.read('SELECT id, drained_generation, live_state, stop_act_generation FROM sessions')
        assert len(rows) == 1
        assert rows[0]['drained_generation'] == 1
        # Act-stopped via mark_stopped(cause='act'); retired close_requested_* stay NULL ([ap:40QKKD] rev 4 §§2.1, 4.1).
        assert rows[0]['live_state'] == 'stopped'
        assert rows[0]['stop_act_generation'] == 1
    finally:
        h.close_stores()
        eng.close()


def test_admitted_start_maps_host_exiting_unassisted_gates_and_transport_errors_by_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Proves honest fail-closed refusal mapping across K1, Dan door, K2e<->H6 preflight, host_exiting, and transport."""
    cfg = _stage_oc_config(tmp_path, monkeypatch)
    monkeypatch.setattr(workflowy_endpoint, 'DEFAULT_OPENCODE_CONFIG', tmp_path / 'missing.json')
    monkeypatch.setattr(identity, 'attested_unit', lambda environ=None: ('app', 'oc-manager-app'))

    eng = _open_full_engine(tmp_path, seed_login=False)
    room = Room.over(eng)
    script = _write_fake_writer_cli(tmp_path, filename='fake_gates.py')
    h = host_mod.Host(
        root=tmp_path / 'host-gates',
        socket_path=tmp_path / 'host-gates.sock',
        engine_store=eng,
        auth_reader=_writer_auth_reader,
        bound_usage_reader=_writer_bound_usage_reader,
        f1_config_path=cfg,
        launch_builder=_real_build_with_fake_cli(script),
    )
    cwd = tmp_path / 'work-gates'
    cwd.mkdir()

    try:
        # 1. Ownership TOML lacking 'note_writer' -> 403 act_not_listed with 0 host calls.
        conn_prod = _SocketpairHostConnection(h)
        with monkeypatch.context() as mp:
            mp.setattr(identity, 'DEFAULT_OWNERSHIP_CONFIG', _write_ownership_without_note_writer(tmp_path))
            with pytest.raises(note_writer.WriterError) as exc_act:
                note_writer.admitted_start(
                    system='SYS', user='USR', model=CLAUDE_46, effort='high',
                    operation_id='op-no-act', door='paired:dan-iphone',
                    store=eng, room=room, host=conn_prod, env={}, cwd=str(cwd),
                    catalog=oc_seat.load_provider_catalog(),
                )
        assert (exc_act.value.code, exc_act.value.status, exc_act.value.detail_code) == (403, 'auth', 'act_not_listed')
        assert conn_prod.calls == []

        # Remaining cases run directly against production config/field_ownership.toml (which lists 'note_writer').

        # 2. Loopback door refused -> 403 dan_door_required with 0 host calls.
        with pytest.raises(note_writer.WriterError) as exc_door:
            note_writer.admitted_start(
                system='SYS', user='USR', model=CLAUDE_46, effort='high',
                operation_id='op-loopback', door='loopback',
                store=eng, room=room, host=conn_prod, env={}, cwd=str(cwd),
                catalog=oc_seat.load_provider_catalog(),
            )
        assert (exc_door.value.code, exc_door.value.status, exc_door.value.detail_code) == (
            403, 'auth', 'dan_door_required'
        )
        assert conn_prod.calls == []

        # 3. Missing caller identity when door=None and env={} -> 403 no_identity with 0 host calls.
        with pytest.raises(note_writer.WriterError) as exc_caller:
            note_writer.admitted_start(
                system='SYS', user='USR', model=CLAUDE_46, effort='high',
                operation_id='op-no-caller', door=None,
                store=eng, room=room, host=conn_prod, env={}, cwd=str(cwd),
                catalog=oc_seat.load_provider_catalog(),
            )
        assert (exc_caller.value.code, exc_caller.value.status, exc_caller.value.detail_code) == (
            403, 'auth', 'no_identity'
        )
        assert conn_prod.calls == []

        # 4. Unassisted oc_seat -> real Host.launch with no login_selection row -> fails closed
        #    through merged first-class F1 preflight (no_claude_login_selected; zero IPC preflight).
        conn_raw = _SocketpairHostConnection(h)
        with pytest.raises(note_writer.WriterError) as exc_pre:
            note_writer.admitted_start(
                system='SYS', user='USR', model=CLAUDE_46, effort='high',
                operation_id='op-unassisted-preflight', door='paired:dan-iphone',
                store=eng, room=room, host=conn_raw, env={}, cwd=str(cwd),
                catalog=oc_seat.load_provider_catalog(),
            )
        assert (exc_pre.value.code, exc_pre.value.status, exc_pre.value.detail_code) == (
            502, 'claude', 'no_claude_login_selected'
        )
        assert len(conn_raw.calls) == 1
        assert 'preflight' not in conn_raw.calls[0][1]

        # 5. Host exiting -> 503 host_exiting with zero rows inserted.
        h.stopping = True
        with pytest.raises(note_writer.WriterError) as exc_exit:
            note_writer.admitted_start(
                system='SYS', user='USR', model=CLAUDE_46, effort='high',
                operation_id='op-exiting', door='paired:dan-iphone',
                store=eng, room=room, host=conn_prod, env={}, cwd=str(cwd),
                catalog=oc_seat.load_provider_catalog(),
            )
        assert (exc_exit.value.code, exc_exit.value.status, exc_exit.value.detail_code) == (
            503, 'unavailable', 'host_exiting'
        )
        assert eng.read('SELECT id FROM sessions') == []

        # 6. Host unreachable (EXIT_NO_HOST) and lost reply (lost=True) map cleanly by name.
        class _UnreachableHost:
            def call(self, method, **params):
                raise oc_backend.SeatError('❌ no Claude host', oc_backend.EXIT_NO_HOST)

        with pytest.raises(note_writer.WriterError) as exc_no_host:
            note_writer.admitted_start(
                system='SYS', user='USR', model=CLAUDE_46, effort='high',
                operation_id='op-no-host', door='paired:dan-iphone',
                store=eng, room=room, host=_UnreachableHost(), env={}, cwd=str(cwd),
                catalog=oc_seat.load_provider_catalog(),
            )
        assert (exc_no_host.value.code, exc_no_host.value.status, exc_no_host.value.detail_code) == (
            503, 'unavailable', 'claude_host_unavailable'
        )

        class _LostHost:
            def call(self, method, **params):
                raise oc_backend.SeatError('❌ reply lost', oc_backend.EXIT_UNKNOWN, lost=True)

        with pytest.raises(note_writer.WriterError) as exc_lost:
            note_writer.admitted_start(
                system='SYS', user='USR', model=CLAUDE_46, effort='high',
                operation_id='op-lost', door='paired:dan-iphone',
                store=eng, room=room, host=_LostHost(), env={}, cwd=str(cwd),
                catalog=oc_seat.load_provider_catalog(),
            )
        assert (exc_lost.value.code, exc_lost.value.status, exc_lost.value.detail_code) == (
            502, 'claude', 'claude_host_reply_lost'
        )

        # 7. Invalid blank operation_id refused 400 schema before store/host touch.
        with pytest.raises(note_writer.WriterError) as exc_op:
            note_writer.admitted_start(
                system='SYS', user='USR', model=CLAUDE_46, effort='high',
                operation_id='   ', door='paired:dan-iphone',
                store=eng, room=room, host=conn_prod, env={}, cwd=str(cwd),
            )
        assert (exc_op.value.code, exc_op.value.status, exc_op.value.detail_code) == (
            400, 'schema', 'writer_invalid_request'
        )
    finally:
        h.close_stores()
        eng.close()


def test_admitted_start_e2e_gone_cancellation_before_and_after_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Pre-start gone starts zero sessions; post-start gone returns 499 while leaving the row drained and closed."""
    cfg = _stage_oc_config(tmp_path, monkeypatch)
    monkeypatch.setattr(workflowy_endpoint, 'DEFAULT_OPENCODE_CONFIG', tmp_path / 'missing.json')
    monkeypatch.setattr(identity, 'attested_unit', lambda environ=None: ('app', 'oc-manager-app'))

    eng = _open_full_engine(tmp_path)
    room = Room.over(eng)
    script = _write_fake_writer_cli(tmp_path, filename='fake_gone.py')
    h = host_mod.Host(
        root=tmp_path / 'host-gone',
        socket_path=tmp_path / 'host-gone.sock',
        engine_store=eng,
        auth_reader=_writer_auth_reader,
        bound_usage_reader=_writer_bound_usage_reader,
        f1_config_path=cfg,
        launch_builder=_real_build_with_fake_cli(script),
    )
    page_left = {'gone': True}
    conn = _SocketpairHostConnection(
        h,
        on_call=lambda method, params, resp: page_left.__setitem__('gone', True),
    )
    cwd = tmp_path / 'work-gone'
    cwd.mkdir()

    try:
        # Pre-start gone: zero host calls, zero session rows.
        with pytest.raises(note_writer.WriterError) as exc_pre:
            note_writer.admitted_start(
                system='SYS', user='USR', model=CLAUDE_46, effort='high',
                operation_id='op-gone-pre', door='paired:dan-iphone',
                gone=lambda: page_left['gone'],
                store=eng, room=room, host=conn, env={}, cwd=str(cwd),
                catalog=oc_seat.load_provider_catalog(),
            )
        assert (exc_pre.value.code, exc_pre.value.status, exc_pre.value.detail_code) == (
            499, 'gone', 'writer_cancelled_gone'
        )
        assert conn.calls == []
        assert eng.read('SELECT id FROM sessions') == []

        # Post-start gone: page departs while call runs -> 499 gone, row still drained and closed cleanly.
        page_left['gone'] = False
        with pytest.raises(note_writer.WriterError) as exc_post:
            note_writer.admitted_start(
                system='SYS', user='USR', model=CLAUDE_46, effort='high',
                operation_id='op-gone-post', door='paired:dan-iphone',
                gone=lambda: page_left['gone'],
                store=eng, room=room, host=conn, env={}, cwd=str(cwd),
                catalog=oc_seat.load_provider_catalog(),
            )
        assert (exc_post.value.code, exc_post.value.status, exc_post.value.detail_code) == (
            499, 'gone', 'writer_cancelled_gone'
        )
        assert len(conn.calls) == 1
        rows = eng.read('SELECT id, drained_generation, live_state, stop_act_generation FROM sessions')
        assert len(rows) == 1
        assert rows[0]['drained_generation'] == 1
        # Act-stopped via mark_stopped(cause='act'); close_requested_by is retired ([ap:40QKKD] rev 4 §§2.1, 4.1).
        assert rows[0]['live_state'] == 'stopped'
        assert rows[0]['stop_act_generation'] == 1
    finally:
        h.close_stores()
        eng.close()


def test_job_intent_reaches_existing_native_owners(tmp_path, monkeypatch):
    """T15: real writer, dispatcher, peer-attested Host and Core; only the kernel peer and native CLI are fixtures."""
    cfg = _stage_oc_config(tmp_path, monkeypatch)
    monkeypatch.setattr(workflowy_endpoint, 'DEFAULT_OPENCODE_CONFIG', tmp_path / 'missing.json')
    # G3 proves the forwarding seam with a private listed-job declaration. G4 must join G2's actual declaration.
    source = identity.DEFAULT_OWNERSHIP_CONFIG.read_text(encoding='utf-8')
    head, unit, tail = source.partition('unit = "oc-boom.service"\n')
    assert unit
    acts, newline, rest = tail.partition('\n')
    assert acts.startswith('acts = ') and newline
    ownership = tmp_path / 'job_ownership.toml'
    ownership.write_text(head + unit + 'acts = ["own_failure", "notice", "scheduled_start", "close"]\n' + rest,
                         encoding='utf-8')
    monkeypatch.setattr(identity, 'DEFAULT_OWNERSHIP_CONFIG', ownership)
    monkeypatch.setattr(identity, 'attested_unit', lambda environ=None: ('job', 'oc-boom'))
    peers = []

    def peer(_peer, *, required_act=None, **kwargs):
        peers.append(required_act)
        assert required_act is None
        return 'job', 'oc-boom'

    monkeypatch.setattr(identity, 'attested_peer_unit', peer)
    eng = _open_full_engine(tmp_path)
    room = Room.over(eng)
    record = tmp_path / 'job_child.json'
    script = _write_fake_writer_cli(tmp_path, applied_model=CLAUDE_46, record_file=record)
    calls = []
    h = host_mod.Host(root=tmp_path / 'job-host', socket_path=tmp_path / 'job.sock', engine_store=eng,
                      auth_reader=_writer_auth_reader, bound_usage_reader=_writer_bound_usage_reader,
                      f1_config_path=cfg, launch_builder=_real_build_with_fake_cli(script, seen_builder_kwargs=calls))
    conn = _SocketpairHostConnection(h)
    system, user = 'Standing rules\r\n  exact  ', 'Whole packet\n😀\n'
    try:
        result = note_writer.write(
            system, user, CLAUDE_46, 'high', attested_job_start=True, operation_id='boom-job-proof',
            output_tokens=4096, clock=Clock(),
            start=lambda **kw: note_writer.admitted_start(
                **kw, store=eng, room=room, host=conn, env={}, cwd=str(tmp_path),
                catalog=oc_seat.load_provider_catalog()),
        )
        assert peers == [None]
        assert len(conn.calls) == len(calls) == 1
        verb, rpc = conn.calls[0]
        assert verb == 'launch' and rpc['attested_job_start'] is True
        assert 'caller_check' not in rpc and rpc.get('app_act') is None
        assert rpc['parent'] is None and rpc['program'] is None
        assert rpc['start_key'] == 'app:note-writer:boom-job-proof', 'The existing key is not an authority discriminator.'
        assert rpc['system_prompt'] == system and rpc['one_shot_user'] == user
        assert calls[0]['system_prompt'] == system and calls[0]['output_tokens'] == 4096
        row = eng.read('SELECT * FROM sessions WHERE id = ?', (result['route']['session'],))[0]
        assert row['started_by_job'] == 'job:oc-boom' and row['app_act'] is None
        assert row['row'] == 'MGR_TOOL.note_writer' and row['drained_generation'] == 1
        # Act-stopped via attested job:oc-boom ([ap:40QKKD] rev 4 §§2.1, 4.1).
        assert row['live_state'] == 'stopped' and row['stop_act_generation'] == 1
        assert result['text'] == 'Refined note text.' and result['model'] == CLAUDE_46
        assert result['effort'] == 'high' and result['account'] == row['login'] == WRITER_LOGIN
        assert result['durationMs'] == 321 and result['usage']['output_tokens'] == 45
        child = json.loads(record.read_text(encoding='utf-8'))
        assert [m['message']['content'] for m in child['received'] if m.get('type') == 'user'] == [user]
        assert child['max_output_tokens_env'] == '4096'
        assert eng.read("SELECT id FROM messages WHERE key NOT LIKE 'deadline:%'") == []
    finally:
        h.close_stores()
        eng.close()


def test_default_false_preserves_ordinary_writer_routes(tmp_path, monkeypatch):
    """T16: old-shaped callbacks, explicit OpenCode and a real ordinary I-3 writer retain their operands."""
    ordinary = Start()
    assert write(ordinary, attested_job_start=False)['text'] == 'written'
    assert ordinary.calls[0]['system'] == 'SYSTEM\r\n  exact  '
    assert 'attested_job_start' not in ordinary.calls[0]
    import oc_client
    generated = []

    def generate(method, path, payload):
        generated.append((method, path, payload))
        return 200, {'text': 'Explicit OpenCode answer.'}

    monkeypatch.setattr(oc_client, 'oc_request', generate)
    result = note_writer.write('OpenCode system', 'OpenCode body', 'openai/gpt-6.1-sol', 'high',
                               attested_job_start=True, start=lambda **kw: pytest.fail('No Claude start.'))
    assert result['text'] == 'Explicit OpenCode answer.' and result['route']['backend'] == 'opencode'
    assert len(generated) == 1 and generated[0][1] == '/api/experimental/generate/text'
    assert generated[0][2]['model'] == {'providerID': 'openai', 'id': 'gpt-6.1-sol', 'variant': 'high'}
    cfg = _stage_oc_config(tmp_path, monkeypatch)
    monkeypatch.setattr(workflowy_endpoint, 'DEFAULT_OPENCODE_CONFIG', tmp_path / 'missing.json')
    eng = _open_full_engine(tmp_path)
    caller = 'ses_ordinary_writer'
    with eng.write('state') as tx:
        tx.execute("INSERT INTO sessions (id, engine, role, program_kind, close_on_done, holds_seat, covered_seq, started_at, live_state) "
                   "VALUES (?, 'opencode', 'conductor', 'freestanding', 0, 0, 0, 100, 'running')", (caller,))
    h = host_mod.Host(root=tmp_path / 'ordinary-host', socket_path=tmp_path / 'ordinary.sock', engine_store=eng,
                      auth_reader=_writer_auth_reader, bound_usage_reader=_writer_bound_usage_reader,
                      f1_config_path=cfg, launch_builder=_real_build_with_fake_cli(_write_fake_writer_cli(tmp_path)))
    conn = _SocketpairHostConnection(h)
    try:
        result = note_writer.write(
            'Ordinary rules', 'Ordinary body', CLAUDE_46, 'high', operation_id='ordinary-proof',
            start=lambda **kw: note_writer.admitted_start(
                **kw, store=eng, room=Room.over(eng), host=conn, env={'OPENCODE_SESSION_ID': caller},
                cwd=str(tmp_path), catalog=oc_seat.load_provider_catalog()),
        )
        rpc = conn.calls[0][1]
        assert len(conn.calls) == 1 and not rpc.get('attested_job_start', False)
        assert rpc['caller_check'] == {'caller': caller, 'env': {'OPENCODE_SESSION_ID': caller}}
        assert rpc.get('app_act') is None
        row = eng.read('SELECT * FROM sessions WHERE id = ?', (result['route']['session'],))[0]
        assert row['started_by_job'] is None and row['app_act'] is None
        # Act-stopped via ordinary I-3 caller ([ap:40QKKD] rev 4 §§2.1, 4.1).
        assert row['drained_generation'] == 1 and row['live_state'] == 'stopped' and row['stop_act_generation'] == 1
    finally:
        h.close_stores()
        eng.close()


if __name__ == '__main__':
    unittest.main()
