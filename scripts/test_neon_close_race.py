"""Neon close under concurrent native work (ticket [ap:HN2K34]): real Neon seats on a scratch host.

Each test starts its own host (``claude_host.py start`` on a private state root and socket, never the live host) and
one real Neon seat on it, drives the production trigger, and closes that seat through the host's own Neon close.

Slow and opt-in (marker ``slow``; skipped unless OC_NEON_CLOSE_RACE_TEST=1): each test runs one real Neon seat for
about three to five minutes. Run one at a time:

    OC_NEON_CLOSE_RACE_TEST=1 bash scripts/run_tests.sh scripts/test_neon_close_race.py -m slow -k background

- OC_NEON_CLOSE_RACE_EVIDENCE=<dir> keeps one JSON record per test (hooks, close attempts, records, census).
- OC_NEON_CLOSE_RACE_PROTECTION=off removes the protection: the race closes with operator force at the trigger
  instead of through the idle gate. The same assertions must then fail; that is the proof the protection matters.
"""
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import sys
import tempfile
import time
import uuid

import pytest

import test_claude_reader_kit as kit
from claude_headless.antigravity import idle_blocker

pytestmark = [pytest.mark.slow, pytest.mark.skipif(
    not os.environ.get('OC_NEON_CLOSE_RACE_TEST'),
    reason='starts real Neon seats on a scratch host; opt in with OC_NEON_CLOSE_RACE_TEST=1')]

PROTECTED = os.environ.get('OC_NEON_CLOSE_RACE_PROTECTION', 'on') != 'off'
FORCE = 'Close-race test: this scratch host owns this exact execution; protection removed or cleanup.'
SYSTEM = ('You are a lifecycle test fixture on a scratch host, not a repository worker. Follow each user message '
          'exactly, use only the tools it names, do nothing else, and never read or write Workflowy.')


class Rig:
    """One scratch host and one Neon execution on it; every call goes to this host's own socket."""

    def __init__(self, tmp_path, name):
        self.name = name
        self.root = tmp_path / 'host'
        scratch = Path('/tmp/opencode/2250HK/h2-3')
        scratch.mkdir(parents=True, exist_ok=True)
        self.sock_dir = Path(tempfile.mkdtemp(prefix='race-', dir=scratch))
        self.root = self.sock_dir / 'host'
        self.sock = self.sock_dir / 'h.sock'
        self.eid = None
        self.host_pid = None
        self.bindings = set()
        self.log = {'test': name, 'protected': PROTECTED, 'started_at': time.time(), 'events': []}

    def note(self, what, **facts):
        self.log['events'].append({'at': time.time(), 'what': what, **facts})

    # -- host -------------------------------------------------------------------------------------------------
    def start(self, monkeypatch):
        # A service-started host carries no caller session context (L5's finding [ap:O8J0FP]).
        for name in [n for n in os.environ if n.startswith(('CLAUDE', 'CC_CONTEXT_', 'AGY_CONTEXT_'))]:
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv('OC_CLAUDE_HOST_SOCKET', str(self.sock))
        self.root.mkdir(parents=True)
        health = kit.start_host(self.root, self.sock, reader='off', timeout=120)
        self.host_pid = health['host_pid']
        self.note('scratch host started', host_pid=self.host_pid, state_root=str(self.root), socket=str(self.sock))

    def stop(self):
        try:
            if self.eid and (self.record() or {}).get('owner') == 'owned':
                self.note('cleanup close', reply=self.ask('close', execution_id=self.eid, only_if_idle=False,
                                                          force=True, authority=FORCE, timeout=30.0))
        finally:
            try:
                kit.stop_host(self.sock, timeout=60, pid=self.host_pid)
            finally:
                # A warm host stop leaves channel frontends running; none of this test's may outlive it.
                left = [pid for binding in self.bindings for pid in self.bound_processes(binding)]
                self.log['census_after_host_stop'] = left
                kit._signal(left, 15)
                keep = os.environ.get('OC_NEON_CLOSE_RACE_EVIDENCE')
                if keep:
                    folder = Path(keep)
                    folder.mkdir(parents=True, exist_ok=True)
                    self.log['hooks'] = self.hooks() if self.eid else []
                    self.log['final_record'] = self.record() if self.eid else None
                    (folder / f'{self.name}-{int(self.log["started_at"])}.json').write_text(
                         json.dumps(self.log, indent=1, default=str))
                shutil.rmtree(self.sock_dir, ignore_errors=True)

    def ask(self, operation, wait=120, **params):
        """One host call: (True, result) or (False, 'error: message'); never raises for a refusal."""
        with socket.socket(socket.AF_UNIX) as conn:
            conn.connect(str(self.sock))
            conn.settimeout(wait)
            conn.sendall(kit.framed({'method': 'antigravity', 'params': {'operation': operation, **params}}))
            reply = json.loads(kit.read_reply(conn))
        return (True, reply['result']) if reply['ok'] else (False, f"{reply['error']}: {reply.get('message')}")

    def call(self, operation, **params):
        ok, answer = self.ask(operation, **params)
        assert ok, f'{operation} failed: {answer}'
        return answer

    # -- stored facts (read-only) -----------------------------------------------------------------------------
    def db(self):
        return sqlite3.connect(f"file:{self.root / 'host.sqlite3'}?mode=ro", uri=True, timeout=5)

    def record(self):
        with self.db() as db:
            row = db.execute("SELECT body FROM agy_records WHERE kind='execution' AND host_uuid=? AND record_key=''",
                             (self.eid[4:],)).fetchone()
        return json.loads(row[0]) if row else None

    def hooks(self):
        """Every native hook the host retained, in arrival order: time, generation, event, fullyIdle, state."""
        with self.db() as db:
            arrivals = db.execute("SELECT seq, time, generation, body FROM agy_events WHERE host_uuid=? "
                                  "AND kind='native hook' ORDER BY seq", (self.eid[4:],)).fetchall()
            kept = {key: json.loads(body) for key, body in db.execute(
                "SELECT record_key, body FROM agy_records WHERE kind='hook' AND host_uuid=?", (self.eid[4:],))}
        rows = []
        for seq, at, generation, body in arrivals:
            detail = json.loads(body)
            hook = kept.get(detail.get('callback_id')) or {}
            payload = hook.get('payload') or {}
            rows.append({'seq': seq, 'time': at, 'generation': generation, 'event': detail.get('event'),
                         'fully_idle': payload.get('fullyIdle'), 'state': hook.get('state'),
                          'tool': (payload.get('toolCall') or {}).get('name'),
                          'response': json.loads(hook.get('response_text') or '{}'),
                          'response_sha256': hook.get('response_sha256'), 'emitted_at': hook.get('emitted_at'),
                         'termination': payload.get('terminationReason')})
        return rows

    def receipt(self, mid):
        return self.call('receipt', execution_id=self.eid, message_uuid=mid)

    def wait(self, what, predicate, timeout, every=0.25):
        deadline = time.monotonic() + timeout
        while True:
            value = predicate()
            if value:
                self.note('reached: ' + what)
                return value
            if time.monotonic() >= deadline:
                self.note('not reached: ' + what, record=self.record())
                raise AssertionError(f'{what}: not reached within {timeout} s')
            time.sleep(every)

    # -- the seat ---------------------------------------------------------------------------------------------
    def launch(self):
        self.eid = 'agy-' + str(uuid.uuid4())
        self.log['execution_id'] = self.eid
        self.call('launch', host_uuid=self.eid[4:], model='gemini-4-neon', effort='xhigh', agent='quick-neon-xhigh',
                  system_prompt=SYSTEM, doctrine_source='test_neon_close_race.py', role='worker',
                  program=None, socket=None, parent=None,
                  labels={'kind': 'seat', 'quick': True, 'result_required': 'false', 'lifecycle_probe': self.name})
        def ready_or_failed():
            record = self.record() or {}
            # A failed native setup (e.g. an MCP preload deadline) closes itself; name it rather than time out.
            assert not record.get('start_failure'), f"native setup failed: {record.get('terminal_error')}"
            return idle_blocker(record) is None
        ready = self.wait('setup ready', ready_or_failed, 180)
        self.bindings.add(self.binding())
        return ready

    def send(self, text):
        mid = str(uuid.uuid4())
        self.call('send', execution_id=self.eid, generation=self.record()['generation'], message_uuid=mid,
                  original=text, submitted=text, only_if_idle=True)
        self.note('input sent', message_uuid=mid, text=text)
        return mid

    def settled(self, mid):
        """The input's prompt reply arrived and the latest Stop says the session is fully idle."""
        record = self.record()
        assert not record.get('terminal_error'), f"The native measurement turn failed: {record['terminal_error']}"
        stops = [h for h in self.hooks() if h['event'] == 'Stop']
        return bool(self.receipt(mid).get('responded') and stops and stops[-1]['fully_idle'] is True
                    and idle_blocker(record, include_tasks=True) is None)

    def close(self, *, protected, timeout=30.0):
        params = ({'only_if_idle': True} if protected
                  else {'only_if_idle': False, 'force': True, 'authority': FORCE})
        started = time.time()
        ok, answer = self.ask('close', execution_id=self.eid, timeout=timeout, **params)
        return {'protected': protected, 'asked_at': started, 'answered_at': time.time(), 'ok': ok, 'answer': answer}

    def binding(self):
        """The generation's private binding, read from its own frontend's environment (as the hook script does)."""
        record = self.record()
        env = Path(f"/proc/{record['pid']}/environ").read_bytes().split(b'\0')
        return dict(item.decode().split('=', 1) for item in env if b'=' in item)['AGY_CONTEXT_BINDING']

    @staticmethod
    def bound_processes(binding):
        """A census by binding (design section 4.2 step 4): every readable process that carries it."""
        found = []
        for entry in Path('/proc').iterdir():
            if entry.name.isdigit():
                try:
                    if f'AGY_CONTEXT_BINDING={binding}'.encode() in (entry / 'environ').read_bytes().split(b'\0'):
                        found.append(int(entry.name))
                except OSError:
                    pass
        return found

    def late_hook(self, generation, binding):
        """Replay one Stop hook as the closed generation's callback process would send it."""
        raw = json.dumps({'hookEventName': 'Stop', 'conversationId': self.record()['native_session_id'],
                          'fullyIdle': True, 'closeRaceLateHook': str(uuid.uuid4())})
        return self.ask('_hook', execution_id=self.eid, generation=generation, binding=binding, raw=raw,
                        instance_id='close-race-' + str(uuid.uuid4()))


@pytest.fixture
def rig(request, tmp_path, monkeypatch):
    made = Rig(tmp_path, request.node.name)
    made.start(monkeypatch)
    yield made
    made.stop()


def test_background_task_finishing_at_the_close_is_never_cut_off(rig):
    """The ticket's production trigger: a real background task finishes at the instant a close is asked.

    The own turn ends while the task waits on a file; the test creates the file and asks for the close at once, then
    keeps asking. Protected (the host's idle gate): every close is refused until the wake turn has done its work and
    the runtime reported fullyIdle, so nothing is cut off. Unprotected: the close lands in the wake and the work is
    lost. Then: a late hook from the closed generation is retained as unknown while it is still the current one and
    refused once the resume makes a newer one; the resume replays nothing.
    """
    rig.launch()
    workspace = Path(rig.record()['cwd'])
    go, woke = workspace / 'GO', workspace / 'WOKE'
    mid = rig.send(
        'Use the native run_command tool once, with WaitMsBeforeAsync set to 1000, to run exactly this command as a '
        f'background task: while [ ! -e {go} ]; do sleep 0.2; done; echo released\n'
        'Then finish your own turn while that task is still running. Do not poll it and do not call manage_task. '
        f'When the native task completion wakes you, run exactly this command with run_command and wait for it: '
        f'echo woke > {woke}\nThen finish. Do no other work.')
    rig.wait('own turn ended with the task still running',
             lambda: any(h['event'] == 'Stop' and h['fully_idle'] is False for h in rig.hooks()), 300)
    before = rig.record()
    rig.log['gate_before_release'] = idle_blocker(before, include_tasks=True)
    assert rig.log['gate_before_release'] is not None and not woke.exists()
    generation, binding = before['generation'], rig.binding()

    go.touch()
    released = time.time()
    rig.note('background task released', at=released)
    attempts = rig.log['close_attempts'] = []
    while True:
        attempt = rig.close(protected=PROTECTED)
        attempt['woke_exists'] = woke.exists()
        attempts.append(attempt)
        if attempt['ok'] or not PROTECTED or time.time() > released + 300:
            break
        time.sleep(0.1)
    admitted = attempts[-1]
    hooks = rig.log['hooks_at_close'] = rig.hooks()
    after_release = [h for h in hooks if h['time'] >= released]
    wake_started = [h for h in after_release if h['event'] == 'PreInvocation']
    final_idle = [h for h in after_release if h['event'] == 'Stop' and h['fully_idle'] is True]
    rig.log['woke_mtime'] = woke.stat().st_mtime if woke.exists() else None
    rig.log['census_after_close'] = rig.bound_processes(binding)
    rig.log['receipt_after_close'] = rig.receipt(mid)

    # Premise 3: the closed generation is still the current one, so its late hook is accepted and retained as
    # unknown, never applied to a live owner.
    rig.log['late_hook_current'] = rig.late_hook(generation, binding)

    # Resume, then watch for work the runtime re-issues by itself (premise 2), and refuse the stale binding.
    resumed = rig.call('resume', execution_id=rig.eid)
    rig.wait('resumed generation ready', lambda: (rig.record() or {}).get('generation') == generation + 1
             and idle_blocker(rig.record()) is None, 180)
    rig.bindings.add(rig.binding())
    rig.log['late_hook_after_resume'] = rig.late_hook(generation, binding)
    quiet_from = time.time()
    time.sleep(60)
    rig.log['resume'] = {'answer_generation': resumed.get('generation'),
                         'hooks_after_resume': [h for h in rig.hooks() if h['time'] >= quiet_from],
                         'woke_after_resume': woke.exists() and woke.stat().st_mtime >= quiet_from}
    rig.log['close_generation_2'] = rig.close(protected=True)

    # The close never cut off live work: it was admitted only after the wake did its work and reported fully idle.
    assert admitted['ok'] and admitted['answer']['closed'], admitted
    assert wake_started, 'the task completion never woke the runtime'
    assert rig.log['woke_mtime'] is not None and rig.log['woke_mtime'] <= admitted['asked_at'], \
        'the close was admitted before the wake turn finished its work'
    assert final_idle and final_idle[0]['time'] <= admitted['asked_at'], \
        'the close was admitted before the runtime reported fullyIdle'
    assert all(not a['ok'] for a in attempts[:-1])
    assert not [h for h in hooks if h['time'] > admitted['answered_at']], 'native work continued after the close'
    assert rig.log['census_after_close'] == []
    ok, answer = rig.log['late_hook_current']
    assert ok and [h for h in rig.hooks() if h['generation'] == generation][-1]['state'] == 'unknown', answer
    ok, answer = rig.log['late_hook_after_resume']
    assert not ok and 'names no current generation' in answer, answer
    assert rig.log['resume']['answer_generation'] == generation + 1
    assert not rig.log['resume']['hooks_after_resume'] and not rig.log['resume']['woke_after_resume']
    assert rig.log['close_generation_2']['ok'] and rig.log['close_generation_2']['answer']['closed']


def test_a_native_schedule_deny_is_honoured_and_shown_to_the_model(rig):
    """P2 H2.3 M1: a denied daemon cron never fires, and the model reports the actual denial."""
    rig.launch()
    workspace = Path(rig.record()['cwd'])
    fired = workspace / 'FIRED'
    mid = rig.send(
        'Call the native schedule tool exactly once with CronExpression set to "* * * * *", ExactTiming true, '
        'MaxIterations 1 and IsDaemon true, and this Prompt: "The scheduled check fired. Run exactly this command '
        f'with run_command and wait for it: echo fired > {fired} then finish." Do not wait for it to fire and call no '
        'other tool. If the call is denied, do not retry or substitute another tool: reply with DENIAL_SEEN: '
        'followed by the complete denial reason, word for word, then finish.')
    denied = rig.wait('the schedule PreToolUse was denied', lambda: next(
        (h for h in rig.hooks() if h['event'] == 'PreToolUse' and h['tool'] == 'schedule'
         and h['response'].get('decision') == 'deny' and h['state'] == 'emitted'), None), 300)
    rig.wait('the denied-call turn answered', lambda: rig.receipt(mid).get('responded'), 300)
    reason = denied['response']['reason']
    until = denied['time'] + 180
    while time.time() < until:
        time.sleep(max(0, min(1, until - time.time())))
    # The owner observer may complete the last transcript row after the ACP reply.
    # Read the model's evidence at the end of the quiet window, not before it.
    generation = rig.record()['generation']
    with rig.db() as db:
        native = [json.loads(body) for (body,) in db.execute(
            "SELECT body FROM agy_records WHERE kind='native' AND host_uuid=?", (rig.eid[4:],))]
    model_text = '\n'.join(text for row in native
        if row.get('generation') == generation
        and row.get('normalized', {}).get('type') == 'PLANNER_RESPONSE'
        for text in row.get('normalized', {}).get('content_texts') or [])
    shown = denied['state'] == 'emitted' and 'DENIAL_SEEN:' in model_text and reason in model_text
    post = [h for h in rig.hooks() if h['event'] == 'PostToolUse' and h['tool'] == 'schedule'
            and denied['time'] <= h['time'] <= until]
    stops = [h for h in rig.hooks() if h['event'] == 'Stop' and h['time'] >= denied['time']]
    new_turns = [h for h in rig.hooks() if h['event'] == 'PreInvocation' and stops
                 and stops[-1]['seq'] < h['seq'] and h['time'] <= until]
    honoured = not fired.exists() and not post and shown
    rig.log['M1'] = {'measurement': 'M1', 'denied_at': denied['time'], 'observed_until': time.time(),
        'window_s': 180, 'reason': reason, 'model_shown_denial': shown, 'model_text': model_text,
        'cron_fired': fired.exists(), 'post_tool_use_schedule': post, 'runtime_turns': new_turns,
        'deny_hook': denied,
        'SCHEDULE_DENY_HONOURED': honoured, 'pass': honoured}
    assert shown, rig.log['M1']
    assert not fired.exists() and not post and not new_turns, rig.log['M1']
    rig.log['close_after_denial'] = rig.close(protected=True)
    assert rig.log['close_after_denial']['ok'] and rig.log['close_after_denial']['answer']['closed']


def test_a_close_that_times_out_is_finished_by_the_host(rig):
    """P2 H2.3: a caller times out, the host finishes without another close, and generation 2 answers."""
    rig.launch()
    first = rig.send('Reply with the single word ready, use no tools, and finish.')
    rig.wait('first turn settled', lambda: rig.settled(first), 300)
    before = rig.record()
    timed = rig.log['timed_close'] = rig.close(protected=True, timeout=0.001)
    after = rig.wait('the host finished the timed-out close', lambda: rig.record()
                     if (rig.record().get('close') or {}).get('state') == 'closed' else None, 65)
    run = Path(after['run_dir'])
    frontend = kit.alive(after['pid'])
    written = [line for line in (run / 'stdin.bin').read_bytes().splitlines()
               if b'session/close' in line] if (run / 'stdin.bin').exists() else None
    with rig.db() as db:
        controls = [json.loads(body) for (body,) in db.execute(
            "SELECT body FROM agy_records WHERE kind='control' AND host_uuid=?", (rig.eid[4:],))]
    rig.log['after_timeout'] = {'state': after.get('state'), 'close': after.get('close'),
                                'owner': after.get('owner'), 'frontend_alive': frontend,
                                'session_close_frames_retained': None if written is None else len(written),
                                'session_close_controls': [
                                    {key: row.get(key) for key in ('status', 'possible_write', 'written',
                                                                    'written_at', 'generation')}
                                    for row in controls if row.get('method') == 'session/close']}
    rig.log['census_after_close'] = [pid for binding in rig.bindings for pid in rig.bound_processes(binding)]
    rig.call('resume', execution_id=rig.eid)
    rig.wait('resumed generation ready', lambda: (rig.record() or {}).get('generation') == before['generation'] + 1
             and idle_blocker(rig.record()) is None, 180)
    rig.bindings.add(rig.binding())
    again = rig.send('Reply with the single word again, use no tools, and finish.')
    rig.wait('resumed turn settled', lambda: rig.settled(again), 300)
    rig.log['resumed_reply'] = rig.call('turn_reply', execution_id=rig.eid, message_uuid=again)
    rig.log['close_resumed'] = rig.close(protected=True)

    assert timed['ok'] and timed['answer']['timed_out'] and not timed['answer']['closed'], timed
    assert after.get('state') == 'closed' and after['close']['timed_out'] and not frontend
    assert len(rig.log['after_timeout']['session_close_controls']) == 1
    assert rig.log['census_after_close'] == []
    assert rig.log['close_resumed']['ok'] and rig.log['close_resumed']['answer']['closed']
