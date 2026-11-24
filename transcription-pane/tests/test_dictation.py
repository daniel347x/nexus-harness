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
import unittest
import urllib.error
from http.server import ThreadingHTTPServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
import server  # noqa: E402
import dictation  # noqa: E402

KEY = 'sk_' + '0123456789abcdef' * 3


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
                             ('file_format', 'pcm_s16le_16'), ('tag_audio_events', 'false')):
            self.assertIn(f'name="{field}"\r\n\r\n{value}\r\n'.encode(), body)
        self.assertNotIn(b'name="keyterms"', body)
        self.assertIn(b'filename="dictation.pcm"', body)
        self.assertNotIn(b'RIFF', body, 'raw PCM, not the WAV, goes for 16 kHz mono')
        self.assertLessEqual(timeout, 300)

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
        self.calls, self.answer = [], None
        test = self

        class Engine:
            BODY_LIMIT = 1024 * 1024

            @staticmethod
            def status():
                return {'ready': True, 'provider': 'elevenlabs', 'model': 'scribe_v3', 'maxSeconds': 1200}

            @staticmethod
            def transcribe(data):
                test.calls.append(data)
                if callable(test.answer):
                    return test.answer()
                if isinstance(test.answer, Exception):
                    raise test.answer
                return {'text': 'Hello there.', 'provider': 'elevenlabs', 'model': 'scribe_v3', 'seconds': 0.9,
                        'audioSeconds': 1.0, 'saved': 'x'}

        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.dictation = Engine
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def request(self, method='POST', body=b'', content_type='audio/wav', origin=None, path='/api/dictation', length=None):
        connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=10)
        connection.putrequest(method, path)
        connection.putheader('Content-Type', content_type)
        connection.putheader('Content-Length', str(len(body) if length is None else length))
        if origin:
            connection.putheader('Origin', origin)
        connection.endheaders()
        if body:
            connection.send(body)
        response = connection.getresponse()
        reply = json.loads(response.read() or b'null')
        connection.close()
        return response.status, reply

    def test_a_recording_reaches_the_engine_and_its_words_come_back(self):
        status, reply = self.request(body=wav())
        self.assertEqual(status, 200)
        self.assertEqual(reply, {'schemaVersion': 1, 'text': 'Hello there.', 'provider': 'elevenlabs', 'model': 'scribe_v3',
                                 'seconds': 0.9, 'audioSeconds': 1.0, 'saved': 'x'})
        self.assertEqual(self.calls, [wav()])
        self.assertEqual(self.request('GET')[1], {'schemaVersion': 1, 'ready': True, 'provider': 'elevenlabs',
                                                  'model': 'scribe_v3', 'maxSeconds': 1200})

    def test_refusals(self):
        self.assertEqual(self.request(body=wav(), content_type='application/json')[0], 403)
        self.assertEqual(self.request(body=wav(), origin='http://evil.example')[0], 403)
        self.assertEqual(self.request('PUT', body=wav())[0], 405)
        self.assertEqual(self.request(body=wav(), path='/api/dictation?before=x')[0], 400)
        self.assertEqual(self.request(length=2 * 1024 * 1024)[0], 413)
        self.assertEqual(self.calls, [], 'no refused request reaches the engine')
        connection = http.client.HTTPConnection('127.0.0.1', self.httpd.server_address[1], timeout=10)
        connection.request('OPTIONS', '/api/dictation')
        self.assertEqual(connection.getresponse().status, 403)
        connection.close()

    def test_engine_failures_keep_their_code_words_and_saved_recording(self):
        self.answer = dictation.DictationError(502, 'provider-key', 'ElevenLabs refused the dictation key (401)', saved='20261123-x')
        self.assertEqual(self.request(body=wav()), (502, {'schemaVersion': 1, 'status': 'provider-key',
                                                          'error': 'ElevenLabs refused the dictation key (401)', 'saved': '20261123-x'}))
        self.answer = dictation.DictationError(503, 'not-configured', 'dictation is not set up on the pane server')
        self.assertEqual(self.request(body=wav())[0], 503)

    def test_a_recording_being_transcribed_holds_the_guarded_restart(self):
        self.assertIn('/api/dictation', server.MUTATION_PATHS)
        release, inside = threading.Event(), threading.Event()

        def slow():
            inside.set()
            release.wait(5)
            return {'text': 'x'}
        self.answer = slow
        worker = threading.Thread(target=self.request, kwargs={'body': wav()}, daemon=True)
        worker.start()
        self.assertTrue(inside.wait(5))
        self.assertFalse(server._activity.snapshot()['quiet'], 'start.sh restart waits while a recording is transcribed')
        release.set()
        worker.join(5)
        self.assertTrue(server._activity.snapshot()['quiet'])


if __name__ == '__main__':
    unittest.main()
