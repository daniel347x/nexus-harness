"""Claude writes the note (note_writer.py, POST /api/note-writer): the sealed call with an inert CLI.

The fixture records the sealed arguments, working folder, environment checks and stdin, then plays a reply or failure.
Fixture native auth status and print mode are separate. Annual custody is recorded only as predicates, never a value.
"""
import scratch_settings  # noqa: F401
import functools
import http.client
import json
import os
from pathlib import Path
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import server  # noqa: E402
import note_writer  # noqa: E402
from claude_headless import accounts, annual_enrollment  # noqa: E402

FAKE = r'''
import json, os, subprocess, sys, time
record = os.environ['FAKE_RECORD']
mode = os.environ.get('FAKE_MODE', 'ok')
annual = os.environ.get('CLAUDE_CODE_OAUTH_TOKEN')
expected = 'fixture-' + 'writer-grant'
if 'auth' in sys.argv and 'status' in sys.argv:
    with open(record + '.auth', 'a') as out:
        out.write(json.dumps({'annual': annual == expected, 'stored': annual is None,
                              'config': os.environ.get('CLAUDE_CONFIG_DIR')}) + '\n')
    auth = {'loggedIn': True, 'authMethod': 'oauth_token' if annual else 'claude.ai', 'apiProvider': 'firstParty'}
    if not annual:
        auth.update(email='fixture@example.invalid', subscriptionType='max')
    if mode == 'status_wrong':
        auth.update(email='other@example.invalid')
    if mode == 'status_absent':
        auth.pop('email', None); auth.pop('authMethod', None)
    if mode == 'status_bad_source':
        auth.update(authMethod='claude.ai')
    print(json.dumps(auth))
    sys.exit(0)
data = sys.stdin.buffer.read().decode('utf-8')
keep = ('CLAUDE_CONFIG_DIR', 'ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'CLAUDECODE',
        'CLAUDE_CODE_SESSION_ID', 'DISABLE_AUTOUPDATER', 'CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC',
        'CLAUDE_CODE_MAX_OUTPUT_TOKENS', 'KEEP_ME')
facts = {'argv': sys.argv, 'cwd': os.getcwd(), 'env': {k: os.environ.get(k) for k in keep}, 'stdin': data,
         'annual': annual == expected, 'stored': annual is None,
         'override': any(k in os.environ for k in ('CLAUDE_CODE_USER_EMAIL', 'CLAUDE_CODE_OAUTH_REFRESH_TOKEN')),
         'pid': os.getpid(), 'pgid': os.getpgid(0)}
def save():
    with open(record, 'w') as out:
        json.dump(facts, out)
def say(frame):
    sys.stdout.write(json.dumps(frame) + '\n'); sys.stdout.flush()
init = {'type': 'system', 'subtype': 'init', 'apiKeySource': 'none', 'tools': [], 'mcp_servers': [], 'model': 'claude-opus-5-5'}
mode, _, timing = mode.partition(':')
if mode == 'silent':
    save(); sys.exit(3)
if mode == 'apikey':
    init['apiKeySource'] = 'ANTHROPIC_API_KEY'
if mode == 'keyoauth':
    init['apiKeySource'] = 'CLAUDE_CODE_OAUTH_TOKEN'
if mode == 'keyunknown':
    init['apiKeySource'] = 'unknown'
if mode == 'keymissing':
    init.pop('apiKeySource', None)
if mode == 'keynull':
    init['apiKeySource'] = None
if mode == 'tools':
    init['tools'] = ['Read']
if mode == 'mcp':
    init['mcp_servers'] = [{'name': 'fixture'}]
if mode == 'wrong_plan':
    init['account'] = {'subscriptionType': 'pro', 'email': 'other@example.invalid'}
if mode == 'wrong_source':
    init['authMethod'] = 'claude.ai'
if timing == 'hold' or mode in ('hang', 'gone', 'apikey', 'tools', 'mcp'):
    child = subprocess.Popen(['sleep', '60'])
    facts['child'] = child.pid
    save(); say(init)
    time.sleep(60); sys.exit(0)
save(); say(init)
if mode == 'noresult':
    sys.exit(0)
if mode == 'error':
    say({'type': 'result', 'subtype': 'success', 'is_error': True,
         'result': 'Raw diagnostic: ' + expected + ' fixture@example.invalid'})
    sys.exit(1)
reply = '<<<NOTE-BLOCK>>>\nFirst topic.\n<<<NOTE-BLOCK>>>\nSecond topic, from ' + str(len(data)) + ' characters.'
if mode == 'echo':
    reply = expected
say({'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': reply}]}})
say({'type': 'result', 'subtype': 'success', 'is_error': False, 'result': reply, 'duration_ms': 1234,
     'usage': {'input_tokens': 10, 'output_tokens': 20, 'cache_read_input_tokens': 0, 'cache_creation_input_tokens': 5}})
'''
ACCOUNT = {'label': 'work', 'config_dir': '/home/someone/.claude-work', 'identity': 'x', 'epoch': 3}
FIXTURE_TOKEN = 'fixture-' + 'writer-grant'
FIXTURE_EMAIL = 'fixture@example.invalid'
SEALED_PRINT_ARGS = [
    '-p', '--model', 'claude-opus-5-5', '--effort', 'medium', '--system-prompt', 'SYSTEM PROMPT',
    '--input-format', 'text', '--output-format', 'stream-json', '--verbose',
    '--no-session-persistence', '--safe-mode', '--setting-sources', '', '--settings', '{"disableAllHooks":true}',
    '--strict-mcp-config', '--mcp-config', '{"mcpServers":{}}', '--tools', '', '--disable-slash-commands',
    '--no-chrome', '--permission-mode', 'dontAsk', '--permission-prompts', 'none',
]


def enroll_fixture(root, label, *, annual):
    """Use the real enrollment record format in a test home with no monthly login."""
    stack = patch.dict(os.environ, {'HOME': str(root)})
    stack.start()
    try:
        accounts._write(accounts.registry_path(), {'emails': {label: FIXTURE_EMAIL}})
        accounts._write(accounts.selector_path(), {'label': label, 'config_dir': None, 'epoch': 1})
        if annual:
            annual_enrollment._store(label, FIXTURE_TOKEN)
    except BaseException:
        stack.stop()
        raise
    return stack.stop


def dead(pid, within=3.0):
    """True once ``pid`` is gone (or only a zombie waiting for its reaper)."""
    deadline = time.monotonic() + within
    while time.monotonic() < deadline:
        try:
            state = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[0]
        except (FileNotFoundError, ProcessLookupError, IndexError):
            return True
        if state == 'Z':
            return True
        time.sleep(0.05)
    return False


class Writer(unittest.TestCase):
    """note_writer.write over the fake CLI."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='note-writer-'))
        self.addCleanup(shutil.rmtree, self.root, True)
        # The writer captures enrollment in the parent, not from the fake CLI's environment.
        home = patch.dict(os.environ, HOME=str(self.root))
        home.start()
        self.addCleanup(home.stop)
        self.cli = self.root / 'claude'
        self.cli.write_text('#!' + sys.executable + '\n' + FAKE, encoding='utf-8')
        self.cli.chmod(0o755)
        self.record = self.root / 'record.json'
        self.gates, self.selects = [], 0

    @contextmanager
    def gate(self, shared=False):
        self.gates.append(shared)
        yield

    def select(self):
        self.selects += 1
        return dict(ACCOUNT)

    def run_writer(self, mode='ok', user='The subject: one message.', **extra):
        base = {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'HOME': str(self.root), 'FAKE_RECORD': str(self.record),
                'FAKE_MODE': mode, 'KEEP_ME': 'yes', 'ANTHROPIC_API_KEY': 'sk-must-vanish', 'ANTHROPIC_AUTH_TOKEN': 't',
                'CLAUDE_CODE_OAUTH_TOKEN': 'o', 'CLAUDE_CONFIG_DIR': '/wrong/folder', 'CLAUDECODE': '1',
                'CLAUDE_CODE_SESSION_ID': 'parent'}
        args = dict(cli=str(self.cli), workdir=self.root / 'scratch', select=self.select, gate=self.gate, base_env=base)
        args.update(extra)
        return note_writer.write('SYSTEM PROMPT', user, 'claude-opus-5-5', 'medium', **args)

    def facts(self):
        return json.loads(self.record.read_text())

    def test_the_sealed_argument_vector_the_selected_login_and_the_reply(self):
        reply = self.run_writer(user='Ünïcode subject ' + 'x' * 200000)
        facts = self.facts()
        self.assertEqual(facts['argv'], [str(self.cli), *SEALED_PRINT_ARGS])
        self.assertFalse(self.record.with_suffix('.json.auth').exists(), 'the unregistered login goes straight to print')
        self.assertEqual(facts['stdin'], 'Ünïcode subject ' + 'x' * 200000, 'the prompt goes whole on stdin, never argv')
        self.assertEqual(facts['cwd'], str(self.root / 'scratch'))
        env = facts['env']
        self.assertEqual(env['CLAUDE_CONFIG_DIR'], ACCOUNT['config_dir'], 'the login selected for new work')
        for gone in ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'CLAUDECODE', 'CLAUDE_CODE_SESSION_ID'):
            self.assertIsNone(env[gone], gone + ' must never reach the CLI')
        self.assertTrue(facts['stored'])
        self.assertEqual((env['KEEP_ME'], env['DISABLE_AUTOUPDATER'], env['CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC']), ('yes', '1', '1'))
        self.assertEqual(facts['pgid'], facts['pid'], 'its own process group, so the whole group can be stopped')
        self.assertEqual((self.selects, self.gates), (1, [True]), 'one account capture, the switch gate held shared for the spawn')
        self.assertTrue(reply['text'].startswith('<<<NOTE-BLOCK>>>\nFirst topic.'))
        self.assertEqual((reply['model'], reply['effort'], reply['account'], reply['durationMs']), ('claude-opus-5-5', 'medium', 'work', 1234))
        self.assertEqual(reply['route'], {'apiKeySource': 'none', 'tools': 0, 'mcpServers': 0})
        self.assertEqual(reply['usage']['output_tokens'], 20)

    def test_the_default_login_unsets_the_config_folder(self):
        self.run_writer(select=lambda: {'label': 'default', 'config_dir': None, 'identity': 'y', 'epoch': 0})
        self.assertIsNone(self.facts()['env']['CLAUDE_CONFIG_DIR'], 'the default login: CLAUDE_CONFIG_DIR unset, never inherited')

    def test_refine_preserves_the_output_allowance_on_the_same_native_call(self):
        self.run_writer(output_tokens=128000, user='Exact conversation 😀 and dictated text.')
        self.assertEqual(self.facts()['env']['CLAUDE_CODE_MAX_OUTPUT_TOKENS'], '128000')
        self.assertEqual(self.facts()['stdin'], 'Exact conversation 😀 and dictated text.')
        self.assertEqual(self.selects, 1)
        for invalid in (True, 0, -1, '8192'):
            with self.assertRaises(note_writer.WriterError):
                self.run_writer(output_tokens=invalid)
        self.assertEqual(self.selects, 1, 'bad allowances never start another call')

    def test_an_api_key_route_is_stopped_and_refused(self):
        started = time.monotonic()
        with self.assertRaises(note_writer.WriterError) as caught:
            self.run_writer('apikey')
        self.assertEqual((caught.exception.code, caught.exception.status), (502, 'route'))
        self.assertIn('API key', str(caught.exception))
        self.assertLess(time.monotonic() - started, 15, 'stopped at the init frame, not after the call')
        facts = self.facts()
        self.assertTrue(dead(facts['pid']) and dead(facts['child']), 'the CLI and its child are gone')

    def test_a_missing_or_null_subscription_witness_is_refused_even_after_a_reply(self):
        for mode in ('keymissing', 'keynull'):
            with self.subTest(mode=mode):
                with self.assertRaises(note_writer.WriterError) as caught:
                    self.run_writer(mode)
                self.assertEqual((caught.exception.code, caught.exception.status), (502, 'route'))
                self.assertNotIn('NOTE-BLOCK', str(caught.exception), 'the note text is never evidence')
                self.assertTrue(dead(self.facts()['pid']), 'the finished CLI is gone')

    def test_unknown_or_other_witnesses_are_refused_after_the_reply(self):
        for mode in ('keyunknown', 'keyoauth'):
            with self.subTest(mode=mode):
                with self.assertRaises(note_writer.WriterError) as caught:
                    self.run_writer(mode)
                self.assertEqual((caught.exception.code, caught.exception.status), (502, 'route'))
                self.assertNotIn('NOTE-BLOCK', str(caught.exception), 'the note text is never evidence')

    def test_a_nonliteral_witness_in_a_held_init_stops_the_call_and_its_child(self):
        for mode in ('keymissing', 'keynull', 'keyunknown', 'keyoauth'):
            with self.subTest(mode=mode):
                started = time.monotonic()
                with self.assertRaises(note_writer.WriterError) as caught:
                    self.run_writer(mode + ':hold', limit=4)
                self.assertEqual((caught.exception.code, caught.exception.status), (502, 'route'))
                self.assertLess(time.monotonic() - started, 10, 'refused at the held init, not when the fake wait ends')
                facts = self.facts()
                self.assertTrue(dead(facts['pid']) and dead(facts['child']), 'the CLI and its child are gone')

    def test_the_literal_none_witness_returns_the_note_text_exactly(self):
        user = 'The subject: one message.'
        reply = self.run_writer('ok', user=user)
        self.assertEqual(reply['route']['apiKeySource'], 'none', 'the witness the init frame gave')
        expected = '<<<NOTE-BLOCK>>>\nFirst topic.\n<<<NOTE-BLOCK>>>\nSecond topic, from %d characters.' % len(user)
        self.assertEqual(reply['text'], expected)

    def test_tools_or_mcp_in_the_init_frame_are_refused(self):
        for mode in ('tools', 'mcp'):
            with self.subTest(mode=mode):
                with self.assertRaises(note_writer.WriterError) as caught:
                    self.run_writer(mode)
                self.assertEqual(caught.exception.status, 'route')
                self.assertTrue(dead(self.facts()['child']))

    def test_only_the_literal_string_none_is_a_subscription_witness(self):
        for value in (None, '', False, 0, [], {}, 'NONE', 'None', 'unknown', 'ANTHROPIC_API_KEY'):
            with self.subTest(value=value):
                self.assertIsNotNone(note_writer._unsealed({'apiKeySource': value, 'tools': [], 'mcp_servers': []}))
        self.assertIsNotNone(note_writer._unsealed({'tools': [], 'mcp_servers': []}))
        self.assertIsNone(note_writer._unsealed({'apiKeySource': 'none', 'tools': [], 'mcp_servers': []}))

    def test_the_time_limit_kills_the_whole_process_group(self):
        started = time.monotonic()
        with self.assertRaises(note_writer.WriterError) as caught:
            self.run_writer('hang', limit=1)
        self.assertEqual((caught.exception.code, caught.exception.status), (504, 'timeout'))
        self.assertLess(time.monotonic() - started, 10)
        facts = self.facts()
        self.assertTrue(dead(facts['pid']), 'the CLI is stopped')
        self.assertTrue(dead(facts['child']), 'and every process in its group')

    def test_the_page_going_away_stops_the_call(self):
        asked = []
        def gone():
            asked.append(1)
            return len(asked) > 2
        with self.assertRaises(note_writer.WriterError) as caught:
            self.run_writer('gone', gone=gone)
        self.assertEqual(caught.exception.status, 'gone')
        self.assertTrue(dead(self.facts()['child']))

    def test_cli_errors_come_back_in_plain_words(self):
        with self.assertRaises(note_writer.WriterError) as caught:
            self.run_writer('error')
        self.assertEqual((caught.exception.code, caught.exception.status), (502, 'claude'))
        self.assertEqual(str(caught.exception), 'Claude Code did not complete the call')
        with self.assertRaises(note_writer.WriterError) as caught:
            self.run_writer('silent')
        self.assertIn('without starting the call', str(caught.exception))
        with self.assertRaises(note_writer.WriterError) as caught:
            self.run_writer('noresult')
        self.assertIn('without a reply', str(caught.exception))
        with self.assertRaises(note_writer.WriterError) as caught:
            self.run_writer(cli=str(self.root / 'missing'))
        self.assertEqual((caught.exception.code, caught.exception.status), (503, 'cli'))

    def test_an_account_switch_in_progress_refuses_before_any_spawn(self):
        def switching():
            raise RuntimeError('Claude account/host transition in progress; retry after it settles')
        with self.assertRaises(note_writer.WriterError) as caught:
            self.run_writer(select=switching)
        self.assertEqual((caught.exception.code, caught.exception.status), (409, 'switching'))
        self.assertFalse(self.record.exists(), 'nothing was started')

        @contextmanager
        def closed_gate(shared=False):
            raise RuntimeError('Claude account/host transition in progress; retry after it settles')
            yield
        with self.assertRaises(note_writer.WriterError) as caught:
            self.run_writer(gate=closed_gate)
        self.assertEqual(caught.exception.status, 'switching')
        self.assertFalse(self.record.exists())

    def test_bad_requests_are_refused_before_the_account_is_read(self):
        for model, effort, system, user in (('opus', 'medium', 's', 'u'), ('gpt-5', 'medium', 's', 'u'),
                                            ('claude-opus-5-5', 'ultracode', 's', 'u'), ('claude-opus-5-5', 'low', '', 'u'),
                                            ('claude-opus-5-5', 'low', 's' * (65 * 1024), 'u'), ('claude-opus-5-5', 'low', 's', '  ')):
            with self.assertRaises(note_writer.WriterError) as caught:
                note_writer.write(system, user, model, effort, cli=str(self.cli), select=self.select, gate=self.gate)
            self.assertEqual(caught.exception.code, 400)
        self.assertEqual(self.selects, 0)

    def test_fallback_needs_positive_same_account_monthly_max_evidence(self):
        self.addCleanup(enroll_fixture(self.root, 'work', annual=False))
        for mode in ('status_wrong', 'status_absent'):
            with self.subTest(mode=mode):
                with self.assertRaises(note_writer.WriterError) as caught:
                    self.run_writer(mode)
                self.assertEqual(caught.exception.status, 'route')
                self.assertNotIn(FIXTURE_EMAIL, str(caught.exception))
                self.assertFalse(self.record.exists(), 'an unverified fallback must not reach print mode')
        with self.assertLogs('note_writer', level='WARNING') as warning:
            reply = self.run_writer()
        self.assertIn('using the verified monthly login', warning.output[0])
        self.assertNotIn(FIXTURE_EMAIL, warning.output[0])
        self.assertEqual(reply['account'], 'work')
        facts = self.facts()
        self.assertTrue(facts['stored'])
        self.assertEqual(facts['env']['CLAUDE_CONFIG_DIR'], ACCOUNT['config_dir'])
        status_facts = [json.loads(line) for line in self.record.with_suffix('.json.auth').read_text().splitlines()]
        self.assertTrue(all(r['stored'] and r['config'] == ACCOUNT['config_dir'] for r in status_facts))

    def test_exclusive_switch_refuses_actual_admission(self):
        self.addCleanup(enroll_fixture(self.root, 'work', annual=True))
        with accounts.transition_lock():
            with self.assertRaises(note_writer.WriterError) as caught:
                note_writer.capture_route()
        self.assertEqual(caught.exception.status, 'switching')
        self.assertFalse(self.record.exists())


class Route(unittest.TestCase):
    """POST /api/note-writer over an injected writer."""

    def setUp(self):
        self.calls, self.answer = [], None
        test = self

        def write(system, user, model, effort, *, gone, **options):
            test.calls.append((system, user, model, effort, options) if options else (system, user, model, effort))
            if callable(test.answer):
                return test.answer(gone)
            if isinstance(test.answer, Exception):
                raise test.answer
            return {'text': '<<<NOTE-BLOCK>>>\nA block.', 'model': model, 'effort': effort, 'account': 'work', 'seconds': 1.5}

        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.note_writer = write
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def post(self, body, content_type='application/json', origin=None, method='POST', path='/api/note-writer'):
        connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=10)
        data = json.dumps(body).encode('utf-8') if not isinstance(body, bytes) else body
        headers = {'Content-Type': content_type, 'Content-Length': str(len(data))}
        if origin:
            headers['Origin'] = origin
        connection.request(method, path, body=data, headers=headers)
        response = connection.getresponse()
        reply = json.loads(response.read() or b'null')
        connection.close()
        return response.status, reply

    def good(self, **extra):
        return {'schemaVersion': 1, 'system': 'S', 'user': 'U', 'model': 'claude-opus-5-5', 'effort': 'medium', **extra}

    def test_a_good_request_reaches_the_writer_and_answers_its_reply(self):
        status, reply = self.post(self.good())
        self.assertEqual(status, 200)
        self.assertEqual(reply, {'schemaVersion': 1, 'text': '<<<NOTE-BLOCK>>>\nA block.', 'model': 'claude-opus-5-5',
                                 'effort': 'medium', 'account': 'work', 'seconds': 1.5})
        self.assertEqual(self.calls, [('S', 'U', 'claude-opus-5-5', 'medium')])

    def test_refine_uses_the_same_route_with_whole_context_and_optional_output_allowance(self):
        user = '[USER]\nConversation 😀\n\n<transcription>\nAll the original words\n</transcription>'
        status, reply = self.post(self.good(user=user, outputTokens=128000))
        self.assertEqual(status, 200)
        self.assertEqual(self.calls, [('S', user, 'claude-opus-5-5', 'medium', {'output_tokens': 128000})])
        for invalid in (True, 0, -1, '8192', None):
            self.assertEqual(self.post(self.good(outputTokens=invalid))[0], 400)
        self.assertEqual(len(self.calls), 1)

    def test_refusals(self):
        self.assertEqual(self.post(self.good(extra='x'))[0], 400)
        self.assertEqual(self.post({**self.good(), 'schemaVersion': 2})[0], 400)
        self.assertEqual(self.post({**self.good(), 'user': 5})[0], 400)
        self.assertEqual(self.post(self.good(), content_type='text/plain')[0], 403)
        self.assertEqual(self.post(self.good(), origin='http://evil.example')[0], 403)
        self.assertEqual(self.post(self.good(), method='PUT')[0], 405)
        self.assertEqual(self.calls, [], 'no refused request reaches the writer')
        connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=10)
        connection.request('OPTIONS', '/api/note-writer')
        self.assertEqual(connection.getresponse().status, 403)
        connection.close()

    def test_a_long_turn_goes_whole_and_past_the_limit_is_a_plain_refusal(self):
        turn = 'x' * (2 * 1024 * 1024)  # far past a note's 32 KiB crop
        self.assertEqual(self.post({**self.good(), 'user': turn})[0], 200)
        self.assertEqual(self.calls[-1][1], turn, 'nothing on this route cuts the text')
        connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=10)
        connection.putrequest('POST', '/api/note-writer')
        connection.putheader('Content-Type', 'application/json')
        connection.putheader('Content-Length', str(note_writer.BODY_LIMIT + 1))
        connection.endheaders()
        response = connection.getresponse()
        self.assertEqual((response.status, json.loads(response.read())['status']), (413, 'body-limit'))
        connection.close()
        self.assertEqual(len(self.calls), 1)

    def test_writer_errors_keep_their_code_and_words(self):
        self.answer = note_writer.WriterError(409, 'switching', 'a Claude account switch is in progress; try again once it settles')
        self.assertEqual(self.post(self.good()), (409, {'schemaVersion': 1, 'status': 'switching',
                                                        'error': 'a Claude account switch is in progress; try again once it settles'}))
        self.answer = note_writer.WriterError(504, 'timeout', 'Claude did not finish within 300 s; stopped')
        self.assertEqual(self.post(self.good())[0], 504)

    def test_a_note_being_written_holds_the_guarded_restart(self):
        self.assertIn('/api/note-writer', server.MUTATION_PATHS)
        release, inside = threading.Event(), threading.Event()

        def slow(gone):
            inside.set()
            release.wait(5)
            return {'text': 'x'}
        self.answer = slow
        worker = threading.Thread(target=self.post, args=(self.good(),), daemon=True)
        worker.start()
        self.assertTrue(inside.wait(5))
        self.assertFalse(server._activity.snapshot()['quiet'], 'start.sh restart waits while a note is being written')
        release.set()
        worker.join(5)
        self.assertTrue(server._activity.snapshot()['quiet'])

    def test_a_page_that_goes_away_is_heard_as_gone(self):
        heard, inside = threading.Event(), threading.Event()

        def until_gone(gone):
            inside.set()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if gone():
                    heard.set()
                    raise note_writer.WriterError(499, 'gone', 'the page went away; stopped')
                time.sleep(0.05)
            return {'text': 'nobody stopped me'}
        self.answer = until_gone
        data = json.dumps(self.good()).encode('utf-8')
        raw = socket.create_connection(self.httpd.server_address, timeout=5)
        raw.sendall(b'POST /api/note-writer HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nContent-Type: application/json\r\n'
                    b'Content-Length: %d\r\n\r\n' % (self.httpd.server_address[1], len(data)) + data)
        self.assertTrue(inside.wait(5))
        self.assertFalse(heard.is_set(), 'a page still waiting is not gone')
        raw.close()
        self.assertTrue(heard.wait(5), 'the closed connection stops the call')


class RouteThroughWriter(unittest.TestCase):
    """POST /api/note-writer into the actual note_writer.write, the fake CLI and the login injected beneath it."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix='note-writer-route-'))
        self.addCleanup(shutil.rmtree, self.root, True)
        home = patch.dict(os.environ, HOME=str(self.root))
        home.start()
        self.addCleanup(home.stop)
        self.cli = self.root / 'claude'
        self.cli.write_text('#!' + sys.executable + '\n' + FAKE, encoding='utf-8')
        self.cli.chmod(0o755)
        self.record = self.root / 'record.json'
        self.gates, self.selects = [], 0

    @contextmanager
    def gate(self, shared=False):
        self.gates.append(shared)
        yield

    def select(self):
        self.selects += 1
        return dict(ACCOUNT)

    def base(self, mode):
        return {'PATH': os.environ.get('PATH', '/usr/bin:/bin'), 'HOME': str(self.root), 'FAKE_RECORD': str(self.record),
                'FAKE_MODE': mode, 'KEEP_ME': 'yes'}

    def serve(self, mode, limit=10, *, production_selection=False):
        """The pane's own ephemeral server; its note_writer injection calls the actual write with the fake CLI."""
        httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        httpd.note_writer = functools.partial(note_writer.write, cli=str(self.cli), workdir=self.root / 'scratch',
                                              gate=self.gate, base_env=self.base(mode), limit=limit,
                                              **({} if production_selection else {'select': self.select}))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        return httpd

    def post(self, httpd, body):
        connection = http.client.HTTPConnection('127.0.0.1', httpd.server_address[1], timeout=20)
        data = json.dumps(body).encode('utf-8')
        connection.request('POST', '/api/note-writer', body=data,
                           headers={'Content-Type': 'application/json', 'Content-Length': str(len(data))})
        response = connection.getresponse()
        reply = json.loads(response.read() or b'null')
        connection.close()
        return response.status, reply

    def good(self, **extra):
        return {'schemaVersion': 1, 'system': 'S', 'user': 'U', 'model': 'claude-opus-5-5', 'effort': 'medium', **extra}

    def test_the_literal_none_witness_answers_the_note_text_exactly(self):
        self.addCleanup(enroll_fixture(self.root, 'work', annual=False))
        httpd = self.serve('ok')
        self.assertIs(httpd.note_writer.func, note_writer.write, 'the route is served by the actual writer')
        user = 'The subject: one message.'
        status, reply = self.post(httpd, self.good(system='SYSTEM PROMPT', user=user))
        self.assertEqual(status, 200)
        expected = '<<<NOTE-BLOCK>>>\nFirst topic.\n<<<NOTE-BLOCK>>>\nSecond topic, from %d characters.' % len(user)
        self.assertEqual(reply['text'], expected)
        self.assertEqual(reply['route'], {'apiKeySource': 'none', 'tools': 0, 'mcpServers': 0})
        self.assertEqual((reply['account'], reply['durationMs'], reply['usage']['output_tokens']), ('work', 1234, 20))
        status_record = json.loads(self.record.with_suffix('.json.auth').read_text())
        print_record = json.loads(self.record.read_text())
        self.assertEqual(status_record, {'annual': False, 'stored': True, 'config': ACCOUNT['config_dir']})
        self.assertEqual(print_record['argv'], [str(self.cli), '--debug-to-stderr', *SEALED_PRINT_ARGS])
        self.assertEqual(print_record['env']['CLAUDE_CONFIG_DIR'], status_record['config'])
        self.assertTrue(print_record['stored'])
        self.assertEqual((self.selects, self.gates), (1, [True, True]),
                         'one account capture, a shared gate for each of the status and print spawns')
        self.assertNotIn('status', reply)

    def test_missing_or_null_witnesses_are_refused_with_no_output_text(self):
        for mode in ('keymissing', 'keynull'):
            with self.subTest(mode=mode):
                status, reply = self.post(self.serve(mode), self.good())
                self.assertEqual(status, 502)
                self.assertEqual((reply.get('schemaVersion'), reply.get('status')), (1, 'route'))
                self.assertNotIn('text', reply)
                self.assertNotIn('NOTE-BLOCK', json.dumps(reply), 'the note text is never passed off as evidence')

    def test_an_api_key_unknown_or_other_witness_is_refused_with_no_output_text(self):
        for mode in ('apikey', 'keyoauth', 'keyunknown'):
            with self.subTest(mode=mode):
                status, reply = self.post(self.serve(mode), self.good())
                self.assertEqual(status, 502)
                self.assertEqual((reply.get('schemaVersion'), reply.get('status')), (1, 'route'))
                self.assertNotIn('text', reply)
                self.assertNotIn('NOTE-BLOCK', json.dumps(reply), 'the note text is never passed off as evidence')

    def test_a_held_init_with_a_nonliteral_witness_is_refused_and_its_child_stopped(self):
        started = time.monotonic()
        status, reply = self.post(self.serve('keymissing:hold', limit=4), self.good())
        self.assertEqual((status, reply.get('status')), (502, 'route'))
        self.assertLess(time.monotonic() - started, 10, 'refused at the held init, not when the fake wait ends')
        facts = json.loads(self.record.read_text())
        self.assertTrue(dead(facts['pid']) and dead(facts['child']), 'the CLI and its child are gone')


    def test_edit_note_uses_the_annual_enrollment_with_no_monthly_login(self):
        self.addCleanup(enroll_fixture(self.root, 'personal', annual=True))
        status, reply = self.post(self.serve('ok', production_selection=True), self.good())
        self.assertEqual(status, 200)
        self.assertEqual(reply['account'], 'personal')
        self.assertEqual(reply['route'], {'apiKeySource': 'none', 'tools': 0, 'mcpServers': 0})
        self.assertIn('First topic.', reply['text'])
        status_record = json.loads(self.record.with_suffix('.json.auth').read_text())
        print_record = json.loads(self.record.read_text())
        self.assertEqual(status_record, {'annual': True, 'stored': False, 'config': None})
        self.assertTrue(print_record['annual'], 'the actual print child receives the captured grant')
        self.assertIsNone(print_record['env']['CLAUDE_CONFIG_DIR'])
        self.assertNotIn('CLAUDE_CODE_OAUTH_TOKEN', os.environ, 'the parent never takes the grant')
        for payload in (reply, print_record, status_record):
            self.assertNotIn(FIXTURE_TOKEN, json.dumps(payload))
            self.assertNotIn(FIXTURE_EMAIL, json.dumps(payload))

    def test_annual_print_and_status_contradictions_never_return_a_note(self):
        self.addCleanup(enroll_fixture(self.root, 'personal', annual=True))
        for mode, expected in (('status_bad_source', 'route'), ('status_wrong', 'route'),
                               ('status_absent', 'route'), ('keymissing', 'route'), ('keyoauth', 'route'),
                               ('wrong_plan', 'route'), ('wrong_source', 'route'), ('error', 'claude'), ('echo', 'claude')):
            with self.subTest(mode=mode):
                self.record.unlink(missing_ok=True)
                status, reply = self.post(self.serve(mode, production_selection=True), self.good())
                self.assertEqual((status, reply.get('status')), (502, expected))
                self.assertNotIn('text', reply)
                self.assertNotIn(FIXTURE_TOKEN, json.dumps(reply))
                self.assertNotIn(FIXTURE_EMAIL, json.dumps(reply))
                self.assertEqual(self.record.exists(), not mode.startswith('status_'))

    def test_disconnect_cancels_the_actual_annual_print_process(self):
        self.addCleanup(enroll_fixture(self.root, 'personal', annual=True))
        httpd = self.serve('gone', production_selection=True)
        data = json.dumps(self.good()).encode('utf-8')
        with socket.create_connection(httpd.server_address, timeout=5) as raw:
            raw.sendall(b'POST /api/note-writer HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nContent-Type: application/json\r\n'
                        b'Content-Length: %d\r\n\r\n' % (httpd.server_address[1], len(data)) + data)
            until = time.monotonic() + 5
            while time.monotonic() < until:
                try:
                    facts = json.loads(self.record.read_text())
                    break
                except (OSError, ValueError):
                    time.sleep(0.02)
            else:
                self.fail('the fixture print process did not start')
            self.assertTrue(facts['annual'])
        self.assertTrue(dead(facts['pid']) and dead(facts['child']))


if __name__ == '__main__':
    unittest.main()
