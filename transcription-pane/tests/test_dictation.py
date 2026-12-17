"""🎙 dictation.py and POST /api/dictation: a recording in, ElevenLabs' words out, over a fake opener (no network)."""
import scratch_settings  # noqa: F401
import http.client
import io
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from http.server import ThreadingHTTPServer
from urllib.parse import quote

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import server  # noqa: E402
import dictation  # noqa: E402

KEY = 'sk_' + '0123456789abcdef' * 3
TEAM = 'fixture-team.cloudflareaccess.com'
AUD = 'fixture-aud-0123456789abcdef'
EMAIL = 'dan@example.test'  # fixture only, never Dan's configuration
RSA_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KID = 'fixture-kid-1'


def access_token():
    """One locally signed RS256 Access token for the configured Dan identity, with no network."""
    now = int(time.time())
    payload = {'aud': [AUD], 'iss': 'https://' + TEAM, 'email': EMAIL, 'iat': now, 'nbf': now,
               'exp': now + 600, 'type': 'app', 'sub': 'fixture-user'}
    return jwt.encode(payload, RSA_KEY, algorithm='RS256', headers={'kid': KID})


def verifier():
    """The real Cloudflare verifier over the fixture's own published key, no network."""
    from cloudflare_access import AccessVerifier
    jwks = {'keys': [{**json.loads(RSAAlgorithm.to_jwk(RSA_KEY.public_key())), 'kid': KID,
                      'alg': 'RS256', 'use': 'sig'}]}
    return AccessVerifier(TEAM, AUD, EMAIL, fetch=lambda url: jwks)


def dan_door():
    return {'Cf-Access-Jwt-Assertion': access_token()}


def wav(seconds=1.0, rate=16000, channels=1, bits=16, extra_chunk=False):
    pcm = struct.pack('<h', 1000) * int(seconds * rate * channels)
    fmt = struct.pack('<IHHIIHH', 16, 1, channels, rate, rate * channels * bits // 8, channels * bits // 8, bits)
    if bits != 16:
        fmt = struct.pack('<IHHIIHH', 16, 1, channels, rate, rate * channels, channels, bits)
    chunks = b'fmt ' + fmt + ((b'LIST' + struct.pack('<I', 3) + b'abc\x00') if extra_chunk else b'')
    chunks += b'data' + struct.pack('<I', len(pcm)) + pcm
    return b'RIFF' + struct.pack('<I', 4 + len(chunks)) + b'WAVE' + chunks


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Opener:
    """Records each request; answers with a transcript, an HTTP error or an OSError."""

    def __init__(self, answer=None):
        self.requests, self.answer = [], answer or {'text': ' Hello there. '}

    def __call__(self, request, timeout=None):
        self.requests.append((request, timeout))
        if isinstance(self.answer, BaseException):
            raise self.answer
        return FakeResponse(json.dumps(self.answer).encode())


class Module(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix='dictation-'))
        self.config = self.dir / 'dictation.json'
        self.state = self.dir / 'state'
        self.state.mkdir()

    def tearDown(self):
        import shutil
        shutil.rmtree(self.dir, ignore_errors=True)

    def configure(self, **settings):
        self.config.write_text(json.dumps({'provider': 'elevenlabs', 'elevenlabs': {'api_key': KEY, **settings}}))

    def run_one(self, data, opener):
        return dictation.transcribe(data, config_path=self.config, state_dir=self.state, opener=opener)

    def test_a_16k_mono_recording_goes_as_raw_pcm_with_the_defaults_and_its_words_come_back(self):
        self.configure()
        opener = Opener()
        reply = self.run_one(wav(2.0), opener)
        self.assertEqual((reply['text'], reply['provider'], reply['model'], reply['audioSeconds']),
                         ('Hello there.', 'elevenlabs', 'scribe_v3', 2.0))
        request, timeout = opener.requests[0]
        self.assertEqual(request.full_url, dictation.ELEVENLABS_URL)
        self.assertEqual(request.get_header('Xi-api-key'), KEY)
        body = request.data
        for field, value in (('model_id', 'scribe_v3'), ('language_code', 'en'), ('no_verbatim', 'true'),
                             ('file_format', 'pcm_s16le_16'), ('tag_audio_events', 'false'),
                             ('timestamps_granularity', 'word')):
            self.assertIn(f'name="{field}"\r\n\r\n{value}\r\n'.encode(), body)
        self.assertEqual(reply['doubted'], [], 'an answer without words doubts nothing')
        self.assertNotIn(b'name="keyterms"', body)
        self.assertIn(b'filename="dictation.pcm"', body)
        self.assertNotIn(b'RIFF', body, 'raw PCM, not the WAV, goes for 16 kHz mono')
        self.assertIsNone(timeout, 'the App imposes no wall-clock cutoff on the provider call')

    def test_configured_keyterms_are_separate_form_fields_and_can_be_cleared(self):
        self.configure(keyterms=['live resume', 'Workflowy'])
        opener = Opener()
        self.run_one(wav(), opener)
        body = opener.requests[0][0].data
        self.assertEqual(body.count(b'name="keyterms"'), 2)
        for term in ('live resume', 'Workflowy'):
            self.assertIn(f'name="keyterms"\r\n\r\n{term}\r\n'.encode(), body)

        self.configure(keyterms=[])
        self.run_one(wav(), opener)
        self.assertNotIn(b'name="keyterms"', opener.requests[1][0].data)

    def test_another_rate_goes_as_the_wav_itself_and_settings_override_the_defaults(self):
        self.configure(model_id='scribe_v2', no_verbatim=False, language_code='')
        opener = Opener()
        data = wav(1.0, rate=48000, channels=2, extra_chunk=True)
        self.assertEqual(self.run_one(data, opener)['model'], 'scribe_v2')
        body = opener.requests[0][0].data
        self.assertIn(b'filename="dictation.wav"', body)
        self.assertIn(data, body)
        self.assertNotIn(b'name="no_verbatim"', body)
        self.assertNotIn(b'name="language_code"', body)
        self.assertNotIn(b'name="file_format"', body)

    def test_every_recording_is_kept_with_its_outcome_and_only_the_newest_stay(self):
        self.configure()
        reply = self.run_one(wav(), Opener())
        audio = self.state / (reply['saved'] + '.wav')
        self.assertEqual(audio.read_bytes(), wav())
        self.assertEqual(oct(audio.stat().st_mode & 0o777), '0o600')
        self.assertEqual(json.loads(audio.with_suffix('.json').read_text())['status'], 'ok')
        with self.assertRaises(dictation.DictationError) as caught:
            self.run_one(wav(), Opener(urllib.error.HTTPError('u', 500, 'x', {}, io.BytesIO(b'{"detail":"busy"}'))))
        kept = json.loads((self.state / (caught.exception.saved + '.json')).read_text())
        self.assertEqual((kept['status'], 'busy' in kept['error']), ('provider', True))
        self.assertTrue((self.state / (caught.exception.saved + '.wav')).exists(), 'a failed recording is kept')
        old_keep = dictation.KEEP
        try:
            dictation.KEEP = 3
            for _ in range(5):
                self.run_one(wav(), Opener())
        finally:
            dictation.KEEP = old_keep
        self.assertEqual(len(list(self.state.glob('*.wav'))), 3)
        self.assertEqual(len(list(self.state.glob('*.json'))), 3)

    def test_the_prune_uses_each_recordings_own_write_time_and_lists_an_unrecorded_one(self):
        self.configure()
        # Three recordings whose recorded write times run opposite to their file times: "old" was written first but
        # touched last, "new" written last but touched first. Only the recording's own `at` may decide.
        for name, at, mtime in (('20260101T000000Z-aaaaaaaa', '20260101T000000Z', 900.0),
                                ('20260102T000000Z-bbbbbbbb', '20260102T000000Z', 100.0),
                                ('20260103T000000Z-cccccccc', '20260103T000000Z', 50.0)):
            (self.state / (name + '.wav')).write_bytes(wav())
            (self.state / (name + '.json')).write_text(json.dumps({'at': at, 'status': 'ok'}))
            os.utime(self.state / (name + '.wav'), (mtime, mtime))
        (self.state / 'unrecorded-dddddddd.wav').write_bytes(wav())  # no outcome file: its time is not recorded
        os.utime(self.state / 'unrecorded-dddddddd.wav', (1.0, 1.0))
        result = dictation._prune(self.state, keep=2)
        assert sorted(result['kept']) == ['20260102T000000Z-bbbbbbbb.wav', '20260103T000000Z-cccccccc.wav']
        assert result['removed'] == ['20260101T000000Z-aaaaaaaa.wav', '20260101T000000Z-aaaaaaaa.json']
        assert result['unrecorded'] == ['unrecorded-dddddddd.wav'] and result['failed'] == []
        assert (self.state / 'unrecorded-dddddddd.wav').exists(), 'a recording whose time is unknown is never dropped'
        assert not (self.state / '20260101T000000Z-aaaaaaaa.wav').exists()

    def test_the_page_recorders_own_trace_is_kept_beside_the_recording_never_returned(self):
        # Leg 3 (12-03): the phone's recorder writes its own trace to the server, so nobody asks Dan for diagnostics.
        self.configure()
        trace = {'v': 1, 'chunk': 4, 'chunkDraft': 'b1', 'box': 'b1', 'rows': [['12:40:30.1', 2, 'a1', 'b1', 'recording follows the box', {}]]}
        reply = dictation.transcribe(wav(), config_path=self.config, state_dir=self.state, opener=Opener(), trace=trace)
        self.assertNotIn('pageTrace', reply)
        self.assertEqual(json.loads((self.state / (reply['saved'] + '.json')).read_text())['pageTrace'], trace)
        plain = self.run_one(wav(), Opener())
        self.assertNotIn('pageTrace', json.loads((self.state / (plain['saved'] + '.json')).read_text()))

    def test_provider_failures_in_plain_words_never_with_the_key(self):
        self.configure()
        cases = [(urllib.error.HTTPError('u', 401, 'x', {}, io.BytesIO(b'{"detail":{"message":"invalid key"}}')), 502, 'provider-key'),
                 (urllib.error.HTTPError('u', 429, 'x', {}, io.BytesIO(b'{}')), 502, 'provider-busy'),
                 (TimeoutError('timed out'), 504, 'timeout'),
                 (urllib.error.URLError('down'), 502, 'provider')]
        for answer, code, status in cases:
            with self.assertRaises(dictation.DictationError) as caught:
                self.run_one(wav(), Opener(answer))
            self.assertEqual((caught.exception.code, caught.exception.status), (code, status))
            self.assertNotIn(KEY, str(caught.exception))
        with self.assertRaises(dictation.DictationError) as caught:
            self.run_one(wav(), Opener({'no': 'text'}))
        self.assertEqual(caught.exception.status, 'provider')

    # Scribe's own shape (2026-11-25, real answers): word and spacing entries joining to the text, each with a logprob;
    # a spacing entry often carries the doubt of the word after it.
    BOONE = {'text': ' It needs the "Boone tool," DeepSeek said.', 'words': [
        {'text': ' ', 'type': 'spacing', 'logprob': 0.0}, {'text': 'It', 'type': 'word', 'logprob': -0.001},
        {'text': ' ', 'type': 'spacing', 'logprob': -0.001}, {'text': 'needs', 'type': 'word', 'logprob': -0.001},
        {'text': ' ', 'type': 'spacing', 'logprob': -0.01}, {'text': 'the', 'type': 'word', 'logprob': -0.01},
        {'text': ' ', 'type': 'spacing', 'logprob': -1.02}, {'text': '"Boone', 'type': 'word', 'logprob': -1.02},
        {'text': ' ', 'type': 'spacing', 'logprob': -0.4}, {'text': 'tool,"', 'type': 'word', 'logprob': -0.05},
        {'text': ' ', 'type': 'spacing', 'logprob': -1.006}, {'text': 'DeepSeek', 'type': 'word', 'logprob': -0.508},
        {'text': ' ', 'type': 'spacing', 'logprob': -0.2}, {'text': 'said.', 'type': 'word', 'logprob': -0.2}]}

    def test_the_words_scribe_doubted_come_back_beside_the_text_merged_and_trimmed(self):
        self.configure()
        reply = self.run_one(wav(), Opener(self.BOONE))
        text = reply['text']
        self.assertEqual(text, 'It needs the "Boone tool," DeepSeek said.')
        self.assertEqual(reply['doubted'], [
            {'start': 14, 'end': 24, 'text': 'Boone tool', 'logprob': -1.02},     # its spacing doubted "tool": one span
            {'start': 27, 'end': 35, 'text': 'DeepSeek', 'logprob': -1.006}])     # the spacing's doubt, not the word's
        for span in reply['doubted']:
            self.assertEqual(text[span['start']:span['end']], span['text'], 'offsets into the stripped text')
        kept = json.loads((self.state / (reply['saved'] + '.json')).read_text())
        self.assertEqual(kept['doubted'], reply['doubted'], 'kept beside the recording, for tuning the line')
        # The line is doubt_logprob: a stricter one keeps fewer; null reports none; nonsense keeps the default.
        self.configure(doubt_logprob=-1.01)
        self.assertEqual([s['text'] for s in self.run_one(wav(), Opener(self.BOONE))['doubted']], ['Boone'])
        self.configure(doubt_logprob=None)
        self.assertEqual(self.run_one(wav(), Opener(self.BOONE))['doubted'], [])
        for nonsense in ('high', True, 0, 3):
            self.configure(doubt_logprob=nonsense)
            self.assertEqual(len(self.run_one(wav(), Opener(self.BOONE))['doubted']), 2, nonsense)

    def test_doubted_words_that_cannot_be_placed_are_left_out_and_the_words_still_come_back(self):
        self.configure()
        words = self.BOONE['words']
        for answer in ({**self.BOONE, 'text': 'Something else entirely.'},          # the words do not join to the text
                       {**self.BOONE, 'words': words[:4] + [{'text': ' ', 'type': 'spacing'}] + words[5:]},  # no logprob
                       {**self.BOONE, 'words': 'not a list'}, {'text': 'No words at all.'}):
            reply = self.run_one(wav(), Opener(answer))
            self.assertEqual(reply['doubted'], [])
            self.assertEqual(reply['text'], answer['text'].strip())
        # An emoji is two UTF-16 units, as the page counts: the span still lands on its word there.
        emoji = {'text': '😀 Boone', 'words': [{'text': '😀', 'type': 'word', 'logprob': 0.0},
                                                {'text': ' ', 'type': 'spacing', 'logprob': 0.0},
                                                {'text': 'Boone', 'type': 'word', 'logprob': -2.0}]}
        self.assertEqual(dictation.doubted_spans(emoji, -0.3), [{'start': 3, 'end': 8, 'text': 'Boone', 'logprob': -2.0}])

    def test_at_most_max_doubted_spans_the_most_doubtful_in_text_order(self):
        words, text = [], ''
        for i in range(dictation.MAX_DOUBTED + 10):
            if i:
                words.append({'text': ' ', 'type': 'spacing', 'logprob': 0.0})
                words.append({'text': 'fine', 'type': 'word', 'logprob': 0.0})
                words.append({'text': ' ', 'type': 'spacing', 'logprob': 0.0})
            words.append({'text': f'w{i}', 'type': 'word', 'logprob': -1.0 - (i % 2)})
        text = ''.join(w['text'] for w in words)
        spans = dictation.doubted_spans({'text': text, 'words': words}, -0.3)
        self.assertEqual(len(spans), dictation.MAX_DOUBTED)
        self.assertEqual(spans, sorted(spans, key=lambda s: s['start']))
        self.assertEqual(sum(s['logprob'] == -2.0 for s in spans), 35, 'every -2.0 kept before any -1.0')

    def test_refusals_before_any_call(self):
        opener = Opener()
        with self.assertRaises(dictation.DictationError) as caught:
            self.run_one(wav(), opener)
        self.assertEqual((caught.exception.code, caught.exception.status), (503, 'not-configured'))
        self.config.write_text(json.dumps({'provider': 'elevenlabs', 'elevenlabs': {'api_key': ' '}}))
        self.assertFalse(dictation.status(self.config)['ready'])
        self.configure()
        self.assertEqual(dictation.status(self.config), {'ready': True, 'provider': 'elevenlabs', 'model': 'scribe_v3',
                                                         'maxSeconds': dictation.MAX_SECONDS})
        self.assertNotIn(KEY, json.dumps(dictation.status(self.config)))
        for data in (b'not audio', wav(0.1), wav(1.0, bits=8), b'RIFF' + struct.pack('<I', 40) + b'WAVE' + b'\0' * 36):
            with self.assertRaises(dictation.DictationError) as caught:
                self.run_one(data, opener)
            self.assertEqual(caught.exception.code, 400)
        self.assertEqual(opener.requests, [], 'no refused recording reaches ElevenLabs')


class Route(unittest.TestCase):
    """GET and POST /api/dictation over an injected engine."""

    def setUp(self):
        self.calls, self.answer, self.traces = [], None, []
        test = self

        class Engine:
            BODY_LIMIT = 1024 * 1024

            @staticmethod
            def status():
                return {'ready': True, 'provider': 'elevenlabs', 'model': 'scribe_v3', 'maxSeconds': 1200}

            @staticmethod
            def transcribe(data, **kw):
                test.calls.append(data)
                test.traces.append(kw.get('trace', 'none'))
                if callable(test.answer):
                    return test.answer()
                if isinstance(test.answer, Exception):
                    raise test.answer
                return {'text': 'Hello there.', 'provider': 'elevenlabs', 'model': 'scribe_v3', 'seconds': 0.9,
                        'audioSeconds': 1.0, 'saved': 'x', 'doubted': [{'start': 6, 'end': 11, 'text': 'there', 'logprob': -0.5}]}

        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.dictation = Engine
        self.httpd.access_verifier = verifier()
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def request(self, method='POST', body=b'', content_type='audio/wav', origin=None, path='/api/dictation', length=None, headers=(), door=False):
        connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=10)
        connection.putrequest(method, path)
        connection.putheader('Content-Type', content_type)
        connection.putheader('Content-Length', str(len(body) if length is None else length))
        if origin:
            connection.putheader('Origin', origin)
        if door:
            for name, value in dan_door().items():
                connection.putheader(name, value)
        for name, value in headers:
            connection.putheader(name, value)
        connection.endheaders()
        if body:
            connection.send(body)
        response = connection.getresponse()
        reply = json.loads(response.read() or b'null')
        connection.close()
        return response.status, reply

    def test_a_recording_reaches_the_engine_and_its_words_come_back(self):
        status, reply = self.request(body=wav(), door=True)
        self.assertEqual(status, 200)
        self.assertEqual(reply, {'schemaVersion': 1, 'text': 'Hello there.', 'provider': 'elevenlabs', 'model': 'scribe_v3',
                                 'seconds': 0.9, 'audioSeconds': 1.0, 'saved': 'x',
                                 'doubted': [{'start': 6, 'end': 11, 'text': 'there', 'logprob': -0.5}]})
        self.assertEqual(self.calls, [wav()])
        self.assertEqual(self.request('GET')[1], {'schemaVersion': 1, 'ready': True, 'provider': 'elevenlabs',
                                                  'model': 'scribe_v3', 'maxSeconds': 1200})

    def test_the_page_recorders_trace_rides_on_a_chunk_and_never_stops_one(self):
        trace = {'v': 1, 'chunk': 2, 'chunkDraft': 'b1', 'box': 'b1', 'rows': [['12:40:30.1', 2, 'a1', 'b1', 'recording follows the box', {}]]}
        self.assertEqual(self.request(body=wav(), headers=[('X-Dictation-Trace', quote(json.dumps(trace)))], door=True)[0], 200)
        self.assertEqual(self.request(body=wav(), headers=[('X-Dictation-Trace', '%7Bnot json')], door=True)[0], 200)
        self.assertEqual(self.request(body=wav(), headers=[('X-Dictation-Trace', quote('[1,2]'))], door=True)[0], 200)
        self.assertEqual(self.request(body=wav(), headers=[('X-Dictation-Trace', 'x' * 20000)], door=True)[0], 200)
        self.assertEqual(self.request(body=wav(), door=True)[0], 200)
        self.assertEqual(self.traces, [trace, 'none', 'none', 'none', 'none'], 'only a readable object reaches the engine; nothing else is ever refused for it')

    def test_refusals(self):
        status, reply = self.request(body=wav())
        self.assertEqual((status, reply['status']), (403, 'dan_door_required'), 'loopback alone cannot dictate')
        status, reply = self.request(body=wav(), content_type='application/json', door=True)
        self.assertEqual((status, reply['status']), (403, 'origin'))
        status, reply = self.request('PUT', body=wav(), door=True)
        self.assertEqual((status, reply['status']), (405, 'method'))
        status, reply = self.request(body=wav(), path='/api/dictation?before=x', door=True)
        self.assertEqual((status, reply['status']), (400, 'schema'))
        status, reply = self.request(length=2 * 1024 * 1024, door=True)
        self.assertEqual((status, reply['status']), (413, 'body-limit'))
        self.assertEqual(self.calls, [], 'no refused request reaches the engine')
        connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=10)
        connection.request('OPTIONS', '/api/dictation')
        response = connection.getresponse()
        self.assertEqual(response.status, 403)
        self.assertEqual(json.loads(response.read())['status'], 'preflight_not_admitted')
        connection.close()

    def test_engine_failures_keep_their_code_words_and_saved_recording(self):
        self.answer = dictation.DictationError(502, 'provider-key', 'ElevenLabs refused the dictation key (401)', saved='20261123-x')
        self.assertEqual(self.request(body=wav(), door=True), (502, {'schemaVersion': 1, 'status': 'provider-key',
                                                           'error': 'ElevenLabs refused the dictation key (401)', 'saved': '20261123-x'}))
        self.answer = dictation.DictationError(503, 'not-configured', 'dictation is not set up on the pane server')
        self.assertEqual(self.request(body=wav(), door=True)[0], 503)

    def test_a_recording_being_transcribed_holds_the_guarded_restart(self):
        self.assertIn('/api/dictation', server.MUTATION_PATHS)
        release, inside = threading.Event(), threading.Event()

        def slow():
            inside.set()
            release.wait(5)
            return {'text': 'x'}
        self.answer = slow
        before = server._activity.snapshot()
        worker = threading.Thread(target=self.request, kwargs={'body': wav(), 'door': True}, daemon=True)
        worker.start()
        try:
            self.assertTrue(inside.wait(5))
            during = server._activity.snapshot()
            self.assertFalse(during['quiet'], 'start.sh restart waits while a recording is transcribed')
            self.assertIn('/api/dictation request in flight (1)', during['busy'])
        finally:
            release.set()
            worker.join(5)
        deadline = time.monotonic() + 2.0
        while server._activity.snapshot() != before and time.monotonic() < deadline:
            time.sleep(0.005)
        after = server._activity.snapshot()
        self.assertEqual(after, before)
        if before['quiet']:
            self.assertTrue(after['quiet'])


if __name__ == '__main__':
    unittest.main()
