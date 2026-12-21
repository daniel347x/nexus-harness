"""Revision 2 structured semantic user-block contract across /api/note-writer, note_writer, oc_seat, Host, and launch.

Every test runs on private tmp_path stores and synthetic child scripts with zero live host or network calls.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
from typing import Any
import uuid

import pytest

REPO = Path(__file__).resolve().parents[2]
PANE = REPO / 'transcription-pane'
for _p in (str(REPO / 'scripts'), str(PANE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from claude_headless import host as host_mod, launch as launch_mod  # noqa: E402
from engine import identity  # noqa: E402
from engine.room import Room  # noqa: E402
import note_writer  # noqa: E402
import oc_backend  # noqa: E402
import oc_seat  # noqa: E402
import workflowy_endpoint  # noqa: E402

import test_note_writer as tnw  # noqa: E402

CLAUDE_46 = tnw.CLAUDE_46


def _write_env_recording_fake_cli(tmp_path: Path, record_file: Path) -> Path:
    script = tmp_path / 'fake_claude_cache_writer.py'
    script.write_text(
        'import json, os, sys\n'
        f'MODEL = {CLAUDE_46!r}\n'
        f'EMAIL = {tnw.WRITER_EMAIL!r}\n'
        f'ORG_UUID = "org-uuid-c3"\n'
        f'RECORD_FILE = {str(record_file)!r}\n'
        'received = []\n'
        'def _flush():\n'
        '    with open(RECORD_FILE, "w", encoding="utf-8") as fh:\n'
        '        json.dump({\n'
        '            "received": received,\n'
        '            "prompt_cache_ttl_env": os.environ.get("CLAUDE_CODE_PROMPT_CACHE_TTL"),\n'
        '            "max_output_tokens_env": os.environ.get("CLAUDE_CODE_MAX_OUTPUT_TOKENS"),\n'
        '        }, fh)\n'
        'print(json.dumps({"type": "system", "subtype": "init", "model": MODEL}), flush=True)\n'
        'for line in sys.stdin:\n'
        '    line = line.strip()\n'
        '    if not line:\n'
        '        continue\n'
        '    msg = json.loads(line)\n'
        '    received.append(msg)\n'
        '    _flush()\n'
        '    if msg.get("type") == "control_request":\n'
        '        rid = msg["request_id"]\n'
        '        sub = msg["request"]["subtype"]\n'
        '        if sub == "initialize":\n'
        '            body = {"account": {"email": EMAIL}, "stored_login_organization_uuid": ORG_UUID}\n'
        '        else:\n'
        '            body = {"applied": {"model": MODEL, "effort": "high", "apiProvider": "firstParty"},\n'
        '                    "errors": [], "withheld": False, "served_settings_state": "ok",\n'
        '                    "sources": [{"source": "flagSettings"}]}\n'
        '        print(json.dumps({"type": "control_response", "response": {"subtype": "success", "request_id": rid, "response": body}}), flush=True)\n'
        '    elif msg.get("type") == "user":\n'
        '        print(json.dumps({"type": "assistant", "message": {"model": MODEL, "content": [{"type": "text", "text": "Refined."}], "usage": {"input_tokens": 10, "output_tokens": 5}}}), flush=True)\n'
        '        print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "duration_ms": 99,\n'
        '                          "result": "Refined.",\n'
        '                          "usage": {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 9000, "cache_creation_input_tokens": 120},\n'
        '                          "modelUsage": {MODEL: {"contextWindow": 1000000}}}), flush=True)\n',
        encoding='utf-8',
    )
    return script


def test_http_note_writer_route_accepts_one_typed_user_blocks_and_refuses_bad_shapes():
    seen: list[Any] = []

    def writer_fn(system, user, model, effort, *, gone=None, output_tokens=None, operation_id=None, door=None):
        seen.append(user)
        return {
            'text': 'Polished',
            'model': CLAUDE_46,
            'effort': effort,
            'account': tnw.WRITER_LOGIN,
            'seconds': 0.1,
            'durationMs': 50,
            'usage': {'input_tokens': 10, 'output_tokens': 5,
                      'cache_read_input_tokens': 5000, 'cache_creation_input_tokens': 100},
            'route': {'backend': 'claude', 'admittedStart': True, 'session': 'cc-r2', 'generation': 1},
        }

    httpd, thread = tnw._start_route_server(writer_fn=writer_fn, access_verifier=tnw._access_verifier())
    try:
        port = httpd.server_address[1]
        base = {
            'schemaVersion': 1,
            'system': 'EXACT_SYS',
            'model': CLAUDE_46,
            'effort': 'high',
        }
        blocks = [
            {'text': '===== CHAT HISTORY =====\n[USER]\nTurn 0'},
            {'text': '\n\n---\n\n[ASSISTANT]\nTurn 1', 'cache': True},
            {'text': '\n</chat-history>\n\nDraft'},
        ]

        code, body = tnw._http_post(port, '/api/note-writer', {**base, 'user': blocks}, tnw._access_headers())
        assert code == 200, body
        assert seen == [blocks]

        # Zero sibling userBlocks key permitted (veto [ap:KPLA34] failed line 2).
        code_dup, body_dup = tnw._http_post(
            port,
            '/api/note-writer',
            {**base, 'user': 'flat copy', 'userBlocks': blocks},
            tnw._access_headers(),
        )
        assert (code_dup, body_dup['status']) == (400, 'schema')

        bad_users: list[Any] = [
            [],
            ['plain string inside list'],
            [{}],
            [{'text': ''}],
            [{'text': 'has\0nul'}],
            [{'text': '   \n\t '}],
            [{'text': 'ok', 'type': 'text'}],
            [{'text': 'ok', 'cache_control': {'type': 'ephemeral'}}],
            [{'text': 'ok', 'cache': False}],
            [{'text': 'ok', 'cache': 1}],
            [{'text': 'a', 'cache': True}, {'text': 'b', 'cache': True}],
            {'text': 'not a list'},
            123,
        ]
        for bad in bad_users:
            code_bad, body_bad = tnw._http_post(port, '/api/note-writer', {**base, 'user': bad}, tnw._access_headers())
            assert (code_bad, body_bad['status']) == (400, 'schema'), (bad, code_bad, body_bad)
        assert len(seen) == 1
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def test_note_writer_write_refuses_structured_blocks_on_opencode_without_silent_flattening():
    blocks = [{'text': 'history', 'cache': True}, {'text': 'tail'}]
    with pytest.raises(note_writer.WriterError) as exc_info:
        note_writer.write('sys', blocks, 'openai/gpt-6.1-sol', 'high', clock=tnw.Clock())
    err = exc_info.value
    assert (err.code, err.status, err.detail_code) == (400, 'schema', 'writer_invalid_request')
    assert str(err) == 'structured cache blocks apply to the Claude route only'


def test_sealed_writer_e2e_materializes_1h_cache_control_and_pins_ttl_with_eligible_envelope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    cfg = tnw._stage_oc_config(tmp_path, monkeypatch)
    monkeypatch.setattr(workflowy_endpoint, 'DEFAULT_OPENCODE_CONFIG', tmp_path / 'missing.json')
    monkeypatch.setattr(identity, 'attested_unit', lambda environ=None: ('app', 'oc-manager-app'))
    monkeypatch.setattr(identity, 'attested_peer_unit', lambda _peer, *, required_act=None, **_kw: ('app', 'oc-manager-app'))

    eng = tnw._open_full_engine(tmp_path)
    room = Room.over(eng)
    record_file = tmp_path / 'child_record.json'
    script = _write_env_recording_fake_cli(tmp_path, record_file)
    h = host_mod.Host(
        root=tmp_path / 'host-root',
        socket_path=tmp_path / 'host.sock',
        engine_store=eng,
        auth_reader=tnw._writer_auth_reader,
        bound_usage_reader=tnw._writer_bound_usage_reader,
        f1_config_path=cfg,
        launch_builder=tnw._real_build_with_fake_cli(script),
    )
    conn = tnw._SocketpairHostConnection(h)
    cwd = tmp_path / 'work'
    cwd.mkdir()

    blocks = [
        {'text': '===== CHAT HISTORY =====\n[USER]\nTurn 0'},
        {'text': '\n\n---\n\n[ASSISTANT]\nTurn 1', 'cache': True},
        {'text': '\n</chat-history>\n\nDraft'},
    ]
    try:
        reply = note_writer.write(
            'EXACT_SYS',
            blocks,
            CLAUDE_46,
            'high',
            output_tokens=4096,
            operation_id='op-cache-r2-001',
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
            clock=tnw.Clock(),
        )
        assert reply['text'] == 'Refined.'
        assert reply['usage']['cache_read_input_tokens'] == 9000
        assert reply['usage']['cache_creation_input_tokens'] == 120

        verb, rpc = conn.calls[0]
        assert verb == 'launch'
        assert rpc['one_shot_user'] == blocks

        exec_id = reply['route']['session']
        row = eng.read('SELECT * FROM sessions WHERE id = ?', (exec_id,))[0]
        run_dir = Path(row['run_dir'])
        settings_doc = json.loads((run_dir / 'settings.json').read_text(encoding='utf-8'))
        launch_doc = json.loads((run_dir / 'launch.json').read_text(encoding='utf-8'))

        assert settings_doc['env']['CLAUDE_CODE_PROMPT_CACHE_TTL'] == '1h'
        assert launch_doc['collector_envelope']['eligible'] is True
        assert launch_doc['collector_envelope']['facts']['unknown_env_names'] == []

        child_rec = json.loads(record_file.read_text(encoding='utf-8'))
        assert child_rec['prompt_cache_ttl_env'] == '1h'
        user_frames = [m for m in child_rec['received'] if m.get('type') == 'user']
        assert user_frames == [{
            'type': 'user',
            'message': {
                'role': 'user',
                'content': [
                    {'type': 'text', 'text': '===== CHAT HISTORY =====\n[USER]\nTurn 0'},
                    {
                        'type': 'text',
                        'text': '\n\n---\n\n[ASSISTANT]\nTurn 1',
                        'cache_control': {'type': 'ephemeral', 'ttl': '1h'},
                    },
                    {'type': 'text', 'text': '\n</chat-history>\n\nDraft'},
                ],
            },
        }]
    finally:
        h.close_stores()
        eng.close()


def test_ordinary_launch_does_not_set_prompt_cache_ttl(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    tok_path = tmp_path / 'wf-token'
    tok_path.write_text('dummy-token\n', encoding='utf-8')
    oc_cfg = tmp_path / 'opencode.json'
    oc_cfg.write_text(
        json.dumps({
            'mcp': {
                'servers': {
                    'workflowy': {
                        'url': 'http://127.0.0.1:8766/mcp',
                        'headers': {'Authorization': f'Bearer {{file:{tok_path}}}'},
                    }
                }
            }
        }),
        encoding='utf-8',
    )
    monkeypatch.setattr(workflowy_endpoint, 'DEFAULT_OPENCODE_CONFIG', oc_cfg)
    run_dir = tmp_path / 'ordinary'
    run_dir.mkdir()
    spec = launch_mod.build_launch(
        run_dir,
        native_uuid=str(uuid.uuid4()),
        cwd=str(tmp_path),
        model=CLAUDE_46,
        effort='high',
        system_prompt='ordinary worker prompt',
        role='worker',
        account=dict(tnw.DEFAULT_ACCOUNT),
        environ={'PATH': '/usr/bin'},
        workflowy_url='http://127.0.0.1:8766/mcp',
    )
    settings_doc = json.loads((run_dir / 'settings.json').read_text(encoding='utf-8'))
    assert 'CLAUDE_CODE_PROMPT_CACHE_TTL' not in settings_doc['env']
    assert 'CLAUDE_CODE_PROMPT_CACHE_TTL' not in spec['env']
    assert spec['safe']['collector_envelope']['eligible'] is True


def test_host_launch_and_oc_seat_refuse_invalid_structured_one_shot_user(tmp_path: Path):
    eng = tnw._open_full_engine(tmp_path)
    room = Room.over(eng)
    h = host_mod.Host(
        root=tmp_path / 'host-root',
        socket_path=tmp_path / 'host.sock',
        engine_store=eng,
        auth_reader=tnw._writer_auth_reader,
        bound_usage_reader=tnw._writer_bound_usage_reader,
    )
    bad_blocks: list[Any] = [
        [],
        [{'text': ''}],
        [{'text': 'a', 'cache': True}, {'text': 'b', 'cache': True}],
        [{'text': 'a', 'cache': False}],
        [{'text': 'a', 'cache_control': {'type': 'ephemeral'}}],
        [{'text': '   '}],
    ]
    try:
        for bad in bad_blocks:
            with pytest.raises(oc_backend.SeatError) as seat_err:
                oc_seat.dispatch_two_tx(
                    store=eng,
                    room=room,
                    engine='claude',
                    role='worker',
                    program=None,
                    socket=None,
                    body=bad,
                    m1_key='app:note-writer:bad-1',
                    sealed_writer=True,
                )
            assert seat_err.value.code == 'invalid_argument', (bad, seat_err.value)

            async def _call_host(val=bad):
                return await h.launch(
                    cwd=str(tmp_path),
                    model=f'anthropic/{CLAUDE_46}',
                    effort='high',
                    system_prompt='sys',
                    role='worker',
                    close_on_done=1,
                    sealed_writer=True,
                    one_shot_user=val,
                )

            with pytest.raises(host_mod.SendBusy) as host_err:
                asyncio.run(_call_host())
            assert host_err.value.code == 'invalid_argument', (bad, host_err.value)
        assert eng.read('SELECT COUNT(*) AS n FROM sessions')[0]['n'] == 0
    finally:
        h.close_stores()
        eng.close()
