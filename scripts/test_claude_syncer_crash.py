"""Line R2 · the crash proofs on ten stand-ins (contract [ap:GVRRGJ] R2.10 items 4 and 5, R2.6; line R2's own small
harness until line F's rig modes run): a group-mode scratch host process with eight sessions streaming (hook callbacks
and permission requests in flight) and two idle ones taking Sends, Sends and steers acknowledged as they go.

- **Host crash:** the host is killed with SIGKILL mid-stream and started again on the same root, every unacknowledged
  Send retried with its own UUID. Zero acknowledged Sends without a receipt; no message UUID delivered twice; every
  callback answered at least once, and twice only by clarification 119's rule (``callback_rule``): its decision and
  intent committed at the kill with no stdin_written evidence, and its second answer the stored decision byte for byte,
  which the Claude CLI drops silently; frames indexed equal frames written.
- **Machine crash, imitated:** group sync frozen at a completed cycle, then the host and every stand-in killed, and the
  log and raw files cut back to the Syncer's durable lengths (the shared-memory index dropped). The store opens and
  passes quick_check; no acknowledged Send lost, by its reply or by a receipt read (``receipt``, ``session``'s
  ``last_receipt``: clarification 141); no input written whose intent is gone; every answer a stand-in received
  answers a request whose bytes survived the cut; store_epoch rose by one and the next events jump past the lost
  cursors. Clarification 105's relaxation is shown, not avoided: events past a cut channel file are named, with what
  each reader answers for them (raw, raw_frames, replay, rows, adoption's recovery, forget)."""
import errno
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import uuid

import pytest

from claude_headless.client import Client, HostError
from claude_headless.store import decode_incident, decode_permission
from test_claude_syncer_group import HERE as GROUP, lines, reader_answer

STREAMING, IDLE = 8, 2
STREAM = 'stream 320 40'  # 8 s at 40 frames a second: a hook every 5th frame, a permission request every 13th


class Harness:
    def __init__(self, tmp_path):
        self.base = tmp_path
        self.root, self.socket = tmp_path / 'state', tmp_path / 'h.sock'
        self.cwd = tmp_path / 'cwd'
        self.cwd.mkdir()
        self.log = open(tmp_path / 'host.log', 'ab')
        self.host, self.streaming, self.idle = None, [], []
        self.acked, self.tried, self.lock, self.stop_sends = [], {}, threading.Lock(), threading.Event()
        self.read_acked = set()  # clarification 141: acknowledged by a receipt read (receipt_reader)
        # R2 leg 11 ([ap:KE8UDC] §1): the Reader's own route (another process's read-only answers) as a source too,
        # read only while reader_route is set; reader_idle says no Reader answer is in flight.
        self.reader_route, self.reader_idle = threading.Event(), threading.Event()
        self.reader_idle.set()
        self.reads, self.reader_acked = None, set()

    def start(self, **env):
        self.host = subprocess.Popen([sys.executable, '-u', str(GROUP), '--host', str(self.root), str(self.socket)],
                                     env={**os.environ, 'CLAUDE_HOST_SYNC': 'group', **env}, stdout=self.log,
                                     stderr=self.log, start_new_session=True)
        deadline = time.monotonic() + 60
        while True:
            assert self.host.poll() is None, (self.base / 'host.log').read_text()[-3000:]
            try:
                return self.call('health')
            except (OSError, HostError):
                assert time.monotonic() < deadline
                time.sleep(.05)

    def call(self, method, **params):
        return Client(self.socket).call(method, **params)

    def launch(self):
        sid = str(uuid.uuid4())
        row = self.call('launch', native_uuid=sid, cwd=str(self.cwd), model='haiku', effort='low',
                        system_prompt='fixture')
        return row['execution_id'], row['generation'], Path(row['run_dir'])

    def ready(self, sessions):
        deadline = time.monotonic() + 60
        for eid, _, _ in sessions:
            while True:
                state = self.call('state', execution_id=eid)
                if state.get('state') == 'ready' and not state.get('setting_control_pending') and not state.get(
                        'pending_control_requests'):
                    break
                assert time.monotonic() < deadline, state.get('state')
                time.sleep(.05)

    def send(self, session, text, steer=False, mid=None):
        eid, generation, _ = session
        mid = mid or str(uuid.uuid4())
        with self.lock:
            self.tried[mid] = (session, text, steer)
        self.call('steer' if steer else 'send', execution_id=eid, generation=generation, mid=mid, submitted=text,
                  original=text)
        with self.lock:
            self.acked.append(mid)
        return mid

    def sender(self):
        """Sends to the idle sessions and steers into the streaming ones until stopped."""
        n = 0
        while not self.stop_sends.is_set():
            target = self.idle[n % len(self.idle)] if n % 3 else self.streaming[n % len(self.streaming)]
            try:
                self.send(target, f'ping-{n}', steer=target in self.streaming)
            except (OSError, HostError, RuntimeError, ValueError):
                pass  # refused or lost: not acknowledged
            n += 1
            time.sleep(.05)

    def receipt(self, session, mid):
        try:
            return self.call('receipt', execution_id=session[0], message_uuid=mid)
        except (OSError, HostError):
            return None

    def receipt_reader(self):
        """Clarification 141 (Audit 3 F2): reads as a lost reply's caller would, until stopped: the receipts of Sends
        still in flight, and each idle session's last receipt (``session``). Every message one of them reports accepted
        and durable is acknowledged too (``read_acked``), whatever its own reply said."""
        while not self.stop_sends.is_set():
            with self.lock:
                pending = [(session, mid) for mid, (session, _, _) in self.tried.items()
                           if mid not in self.acked and mid not in self.read_acked][-8:]
            for session, mid in pending:
                receipt = self.receipt(session, mid)
                if receipt and receipt.get('durable') is True and receipt.get('status') == 'accepted':
                    with self.lock:
                        self.read_acked.add(mid)
                if self.reader_route.is_set():
                    self.reader_idle.clear()
                    try:
                        if self.reads is None:
                            from claude_headless import reader
                            self.reads = reader._Reads(self.root, {})
                        answer = reader_answer(self.reads, {'method': 'receipt', 'params': {
                            'execution_id': session[0], 'message_uuid': mid}})
                        found = answer.get('result') if answer.get('ok') else None
                        if found and found.get('durable') is True and found.get('status') == 'accepted':
                            with self.lock:
                                self.read_acked.add(mid)
                                self.reader_acked.add(mid)
                    except Exception:
                        pass  # not an acknowledgement
                    finally:
                        self.reader_idle.set()
            for session in self.idle:
                try:
                    last = self.call('session', id=session[0], include=['last_receipt']).get('last_receipt')
                except (OSError, HostError):
                    continue
                if last and last.get('durable') is True and last.get('status') == 'accepted':
                    with self.lock:
                        self.read_acked.add(last['message_uuid'])
            time.sleep(.01)

    def pids(self):
        return [self.call('state', execution_id=eid).get('pid') for eid, _, _ in self.streaming + self.idle]

    def wait(self, predicate, seconds=90):
        deadline = time.monotonic() + seconds
        while not predicate():
            assert time.monotonic() < deadline
            time.sleep(.1)

    def store(self):
        db = sqlite3.connect(f'file:{self.root / "host.sqlite3"}?mode=ro', uri=True, timeout=30)
        db.row_factory = sqlite3.Row
        return db

    def stop(self):
        if self.host is not None and self.host.poll() is None:
            self.host.send_signal(signal.SIGTERM)
            self.host.wait(60)

    def survivors(self):
        """Every stand-in still running whose run directory is under this harness's own root (read from /proc; this
        scan kills nothing)."""
        found, mine = [], str(self.root).encode()
        for entry in Path('/proc').iterdir():
            if entry.name.isdigit():
                try:
                    argv = (entry / 'cmdline').read_bytes()
                except OSError:
                    continue
                if b'--cli' in argv and mine in argv and alive(int(entry.name)):
                    found.append(int(entry.name))
        return found

    def reap(self, seconds=15):
        """Kill every stand-in this harness's hosts started, every generation's, by exact pid, then wait for each to
        exit; after the host stopped, on any outcome. The pids are the ones the store recorded at each spawn
        (process_started, committed with no await after it) and the ones each stand-in wrote into its own run
        directory (standin.pid); each is killed only while its command line is a stand-in under this harness's root.
        The store matters: the restarted host resumes sessions in a new generation, the last of them as it stops, so a
        stand-in may still be starting, its pid file not yet written, when the test ends."""
        pids = set()
        try:
            db = self.store()
            try:
                pids.update(json.loads(detail).get('pid') for (detail,) in db.execute(
                    "SELECT detail FROM events WHERE kind='process_started'"))
            finally:
                db.close()
        except sqlite3.Error:
            pass  # no store, or one the test cut: the pid files alone
        for path in self.root.glob('*/g*/standin.pid'):
            try:
                pids.add(int(path.read_text()))
            except (OSError, ValueError):
                pass
        mine, killed = str(self.root).encode(), []
        for pid in pids:
            if not isinstance(pid, int) or not alive(pid):
                continue
            try:
                argv = Path(f'/proc/{pid}/cmdline').read_bytes()
            except OSError:
                continue  # exited already
            if b'--cli' in argv and mine in argv:
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    continue
                killed.append(pid)
        deadline = time.monotonic() + seconds
        while any(alive(pid) for pid in killed) and time.monotonic() < deadline:
            time.sleep(.05)
        return killed

    def close(self):
        """The teardown both proofs share: the host stopped, then every stand-in reaped, even if the stop fails."""
        self.stop_sends.set()
        try:
            self.stop()
        finally:
            self.reap()


def alive(pid):
    """Running, not exited: a zombie (exited, its parent yet to reap it) counts as gone."""
    try:
        return Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[0] != 'Z'
    except (OSError, IndexError):
        return False


def kill_exact(pids):
    for pid in pids:  # exact PIDs this harness's own host recorded for its own stand-ins
        if pid and Path(f'/proc/{pid}/cmdline').exists() and b'--cli' in Path(f'/proc/{pid}/cmdline').read_bytes():
            os.kill(pid, signal.SIGKILL)


def counts(run_dir):
    seen, asked = lines(run_dir / 'seen.jsonl'), lines(run_dir / 'asked.jsonl')
    users, answers = {}, {}
    for frame in seen:
        if frame.get('type') == 'user':
            users[frame['uuid']] = users.get(frame['uuid'], 0) + 1
        elif frame.get('type') == 'control_response':
            rid = frame['response']['request_id']
            answers[rid] = answers.get(rid, 0) + 1
    return users, answers, [entry['request_id'] for entry in asked]


def raw_answers(run_dir):
    """Every control_response line a stand-in received, as its exact bytes, by request id."""
    answers = {}
    for line in (run_dir / 'seen.jsonl').read_bytes().splitlines(keepends=True):
        if line.endswith(b'\n') and b'"control_response"' in line:
            answers.setdefault(json.loads(line)['response']['request_id'], []).append(line)
    return answers


def in_flight(db, sid, generation):
    """The answers a host kill left without their write's evidence: each permission intent (a hook's or a permission
    request's answer) committed with its decision and no stdin_written naming it, by request id, with the stored
    decision's exact bytes. Adoption answers each of these once more (clarification 119)."""
    written = set()
    for (detail,) in db.execute("SELECT detail FROM events WHERE sid=? AND generation=? AND kind='stdin_written'",
                                (sid, generation)):
        cursor = json.loads(detail).get('intent_cursor')
        if isinstance(cursor, str):
            written.add(int(cursor.rsplit(':', 1)[1]))
    found = {}
    for seq, detail in db.execute("SELECT seq, detail FROM events WHERE sid=? AND generation=? AND kind='stdin_intent'",
                                  (sid, generation)):
        intent = json.loads(detail)
        if intent.get('intent_kind') == 'permission' and not intent.get('duplicate') and seq not in written:
            row = db.execute('SELECT body FROM permissions WHERE sid=? AND generation=? AND rid=?',
                             (sid, generation, intent.get('request_id'))).fetchone()
            if row is not None:  # v1 or compact v2 body ([ap:DFA71G] §6.1): the decision view holds response_raw
                decision = decode_permission(json.loads(row[0]), view='decision')
                found[intent['request_id']] = decision['response_raw'].encode('utf-8') + b'\n'
    return found


def callback_rule(users, answers, asked, allowed):
    """R2.10 item 4 as clarification 119 revised it, for one stand-in, as its violations (none: the rule holds).
    ``users``: message UUID -> times written; ``answers``: request id -> the exact answer lines received; ``asked``:
    the request ids it wrote; ``allowed``: request id -> the stored decision's bytes, for each answer a host kill left
    without its stdin_written evidence (``in_flight``). A Send is written exactly once; every request is answered at
    least once; a second answer only for a request in ``allowed``, and only as its stored bytes; never a third."""
    problems = [('send_twice', mid) for mid, times in users.items() if times > 1]
    problems += [('unanswered', rid) for rid in asked if not answers.get(rid)]
    for rid, received in answers.items():
        if len(received) > 2:
            problems.append(('answered_thrice', rid))
        elif len(received) == 2 and rid not in allowed:
            problems.append(('twice_outside_the_window', rid))
        elif len(received) == 2 and any(line != allowed[rid] for line in received):
            problems.append(('twice_with_another_decision', rid))
    return problems


def test_the_kill_9_rule_admits_only_the_window_s_identical_second_answer():
    """Clarification 119's rule bites: a callback answered twice passes only when a host kill left its answer without
    stdin_written evidence and both answers are its stored decision; a doubled Send, a missing answer, a second answer
    outside that window, a second answer with another decision and a third answer each fail."""
    stored = b'{"type":"control_response","response":{"subtype":"success","request_id":"r1","response":{}}}\n'
    other = stored.replace(b'"response":{}', b'"response":{"hookSpecificOutput":{}}')
    allowed = {'r1': stored}
    assert callback_rule({'m': 1}, {'r1': [stored, stored]}, ['r1'], allowed) == []
    assert callback_rule({'m': 1}, {'r1': [stored]}, ['r1'], allowed) == []
    assert callback_rule({'m': 2}, {'r1': [stored]}, ['r1'], allowed) == [('send_twice', 'm')]
    assert callback_rule({}, {}, ['r1'], allowed) == [('unanswered', 'r1')]
    assert callback_rule({}, {'r2': [stored, stored]}, ['r2'], allowed) == [('twice_outside_the_window', 'r2')]
    assert callback_rule({}, {'r1': [stored, other]}, ['r1'], allowed) == [('twice_with_another_decision', 'r1')]
    assert callback_rule({}, {'r1': [stored] * 3}, ['r1'], allowed) == [('answered_thrice', 'r1')]


def begin(harness):
    harness.start()
    harness.streaming = [harness.launch() for _ in range(STREAMING)]
    harness.idle = [harness.launch() for _ in range(IDLE)]
    harness.ready(harness.streaming + harness.idle)
    for session in harness.streaming:
        harness.send(session, STREAM)
    thread = threading.Thread(target=harness.sender, daemon=True)
    thread.start()
    time.sleep(3)
    return thread


def test_kill_9_mid_stream_loses_nothing_and_delivers_nothing_twice(tmp_path):
    harness = Harness(tmp_path)
    try:
        sender = begin(harness)
        assert harness.call('health')['sync']['state'] == 'running'
        harness.host.kill()  # SIGKILL, mid-stream: callbacks and Sends in flight
        harness.host.wait(30)
        harness.stop_sends.set()
        sender.join(10)
        db, trailing = harness.store(), 0
        for _, generation, run in harness.streaming:  # the records as the kill left them (R2.13)
            sid = run.parent.name
            record = json.loads(db.execute('SELECT record FROM sessions WHERE sid=?', (sid,)).fetchone()[0])
            assert record.get('last_subagent_cursor') is not None  # key 4, judged by its nullness: None to a cursor wrote
            newest = db.execute("SELECT MAX(seq) FROM events WHERE sid=? AND generation=? AND kind IN "
                                "('native_frame','unknown_frame')", (sid, generation)).fetchone()[0]
            trailing += int(record['last_native_cursor'].rsplit(':', 1)[1]) < newest  # a held write left behind
        allowed = {run.parent.name: in_flight(db, run.parent.name, generation)  # the one window (clarification 119)
                   for _, generation, run in harness.streaming + harness.idle}
        db.close()
        harness.start()
        health = harness.call('health')['sync']
        assert health['epoch'] == 0  # a host crash: the machine did not go down
        assert health['records']['rederived'] >= trailing  # every trailing record re-derived at reconstruction
        with harness.lock:
            pending = [(mid, entry) for mid, entry in harness.tried.items() if mid not in harness.acked]
        for mid, (session, text, steer) in pending:  # the caller's retry, with its own UUID
            harness.send(session, text, steer=steer, mid=mid)
        for session in harness.streaming:  # each stream ends with its own result
            harness.wait(lambda: (harness.receipt(session, harness.first(session)) or {}).get('completed'))
        def unanswered():  # at least once: a second answer may still come only by the rule checked below
            return {run.parent.name[:8]: {rid[:8]: counts(run)[1].get(rid) for rid in counts(run)[2]
                                          if not counts(run)[1].get(rid)} for _, _, run in harness.streaming}
        deadline = time.monotonic() + 90
        while any(unanswered().values()):
            if time.monotonic() > deadline:
                sync = harness.call('health')['sync']
                raise AssertionError(json.dumps({'unanswered': unanswered(), 'state': sync['state'],
                                                 'reason': sync['reason'], 'raw': {
                    key: sync.get(key) for key in ('cycles', 'raw_syncs', 'log_syncs', 'records', 'channels')},
                    'waiters': sync['waiters'], 'commit_seq': sync['commit_seq'], 'durable_seq': sync['durable_seq'],
                    'states': {eid[:8]: harness.call('state', execution_id=eid).get('pending_native_requests')
                               for eid, _, _ in harness.streaming}}, default=str)[:3000])
            time.sleep(.1)
        pids = harness.pids()
        for pid in pids:
            if pid:
                os.kill(pid, signal.SIGTERM)  # the exact stand-ins, so every frame written is final
        db = harness.store()
        harness.wait(lambda: db.execute("SELECT COUNT(*) FROM events WHERE kind='process_drains_settled'").fetchone()[0]
                     >= STREAMING + IDLE)
        receipts = {row['mid'] for row in db.execute('SELECT mid FROM receipts')}
        assert set(harness.acked) <= receipts
        twice = 0
        for _, _, run in harness.streaming + harness.idle:
            users, _, asked = counts(run)
            received = raw_answers(run)
            problems = callback_rule(users, received, asked, allowed[run.parent.name])
            assert not problems, problems[:10]
            twice += sum(len(lines) == 2 for lines in received.values())
            sid = run.parent.name
            frames = db.execute("SELECT COUNT(*) FROM events WHERE sid=? AND stream='stdout' AND kind IN "
                                "('native_frame','unknown_frame','malformed_frame','unsupported_frame')",
                                (sid,)).fetchone()[0]
            assert frames == (run / 'stdout.bin').read_bytes().count(b'\n')
        print('R2_KILL9 ' + json.dumps({'acked': len(harness.acked), 'retried': len(pending),
              'callbacks': sum(len(counts(run)[2]) for _, _, run in harness.streaming),
              'in_flight_at_kill': sum(map(len, allowed.values())), 'answered_twice': twice,
              'records_trailing_at_kill': trailing, 'rederived': health['records']['rederived']}))
        db.close()
    finally:
        harness.close()
    assert not harness.survivors(), 'stand-ins left running after the test'


def first(self, session):
    """The stream's own Send: the first acknowledged message to this session."""
    with self.lock:
        return next(mid for mid in self.acked if self.tried[mid][0] == session)


Harness.first = first


def test_an_imitated_machine_crash_loses_nothing_acknowledged(tmp_path):
    harness = Harness(tmp_path)
    try:
        sender = begin(harness)
        reading = threading.Thread(target=harness.receipt_reader, daemon=True)  # clarification 141: receipt reads
        harness.reader_route.set()  # R2 leg 11: the Reader's route too, until just before the freeze
        reading.start()
        time.sleep(1)
        harness.reader_route.clear()
        harness.reader_idle.wait(30)  # its last answer given (a covered one): none waits across the freeze
        if harness.reads is not None:
            harness.reads.db.close()  # no read connection of the test's stays open across the cut
        pids = harness.pids()
        before = harness.call('health')['sync']
        harness.host.send_signal(signal.SIGUSR1)  # freeze group sync at a completed cycle; its durable lengths
        frozen = tmp_path / 'durable.json'
        harness.wait(frozen.exists, 30)
        with harness.lock:
            acked = list(harness.acked)  # nothing is acknowledged after the freeze: every barrier waits
        time.sleep(.5)  # the host goes on reading and committing; none of it is synced
        harness.host.kill()  # well inside the 5 s stall limit, so it never falls back while frozen
        harness.host.wait(30)
        kill_exact(pids)
        harness.stop_sends.set()
        sender.join(10)
        reading.join(10)
        with harness.lock:
            read_acked = set(harness.read_acked)  # every one a read reported before the host died, frozen or not
        durable = json.loads(frozen.read_text())['durable']
        record = tmp_path / 'post_freeze.json'  # clarification 136: inline syncs the freeze made inert, and released
        post = json.loads(record.read_text()) if record.exists() else {'inline_syncs': 0, 'released': 0}
        requests = {}  # each request frame as its stand-in wrote it: where its bytes end
        for _, _, run in harness.streaming:
            end = 0
            for line in (run / 'stdout.bin').read_bytes().splitlines(keepends=True):
                end += len(line)
                if b'"control_request"' in line:
                    requests[json.loads(line)['request_id']] = (run, end)
        cut = 0
        for path in harness.root.glob('*/g*/*.bin'):
            length = durable.get(str(path.relative_to(harness.root)), 0)
            if path.stat().st_size > length:
                os.truncate(path, length)
                cut += 1
        wal = harness.root / 'host.sqlite3-wal'
        os.truncate(wal, min(wal.stat().st_size, durable['host.sqlite3-wal']))
        (harness.root / 'host.sqlite3-shm').unlink()
        newest = None
        harness.start(R2_FAKE_BOOT='imitated-reboot')
        health = harness.call('health')['sync']
        assert health['epoch'] == before['epoch'] + 1 and health['machine_crash_at_start']
        db = harness.store()
        assert db.execute('PRAGMA quick_check').fetchone()[0] == 'ok'
        assert db.execute("SELECT value FROM meta WHERE key='store_epoch'").fetchone()[0] == '1'
        # The incident event is a v2 reference ({storage_version, incident_id}, [ap:DFA71G] §6.1); its keyed body
        # carries the flat category and the immutable detail.
        incident = db.execute("SELECT e.seq AS seq, i.body AS body FROM events e JOIN incidents i ON i.sid=e.sid "
                              "AND i.rid=json_extract(e.detail, '$.incident_id') WHERE e.kind='incident' "
                              "AND json_extract(i.body, '$.category')='group_sync_machine_crash'").fetchone()
        newest = decode_incident(json.loads(incident['body']), view='original')['detail']['events_resume_after']
        assert incident['seq'] > newest
        receipts = {row['mid'] for row in db.execute('SELECT mid FROM receipts')}
        assert set(acked) <= receipts
        # Clarification 141: every admission any route reported durable survives too, a receipt read's included.
        assert read_acked <= receipts, sorted(read_acked - receipts)
        intents_of = {json.loads(row[0]).get('message_uuid') for row in db.execute(
            "SELECT detail FROM events WHERE kind='stdin_intent'")}
        assert read_acked <= intents_of, sorted(read_acked - intents_of)  # its whole admission, its intent included
        intents = {json.loads(row[0]).get('message_uuid') for row in db.execute(
            "SELECT detail FROM events WHERE kind='stdin_intent'")}
        decided = {row[0] for row in db.execute('SELECT rid FROM permissions')}
        answered = 0
        for _, _, run in harness.streaming + harness.idle:
            users, answers, _ = counts(run)
            assert set(users) <= intents | {None}, (set(users) - intents, post)  # no input written whose intent is gone
            assert set(answers) <= decided | intents, (set(answers) - decided - intents, post)  # nor answer, decision
            for rid in answers:                        # nothing acknowledged depended on a lost channel byte
                if rid in requests:
                    where, end = requests[rid]
                    assert end <= (where / 'stdout.bin').stat().st_size, rid
                    answered += 1
        # R2.6 as amended by clarification 105: events past a cut channel file, and what each reader answers.
        identity = db.execute("SELECT value FROM meta WHERE key='identity'").fetchone()[0]
        past = {}
        for row in db.execute("SELECT seq, sid, generation, kind, stream, offset, length FROM events "
                              "WHERE stream IN ('stdout','stderr') ORDER BY seq"):
            path = harness.root / row['sid'] / f"g{row['generation']:06d}" / f"{row['stream']}.bin"
            if row['offset'] + row['length'] > path.stat().st_size:
                past.setdefault(row['sid'], []).append((row['seq'], row['kind']))
        assert past, 'no channel byte read past what was durable: the relaxation was not exercised'
        sid, events = next(iter(past.items()))
        cursors = [f'{identity}:{seq}' for seq, _ in events[:20]]
        answers = {'events_past_cut': sum(map(len, past.values())), 'sessions_past_cut': len(past),
                   'kinds': sorted({kind for events in past.values() for _, kind in events})}
        with pytest.raises(HostError) as raw:
            harness.call('raw', cursor=cursors[0])
        answers['raw'] = str(raw.value)[:160]
        frames = harness.call('raw_frames', cursors=cursors)
        assert not frames['frames'] and {item['reason'] for item in frames['skipped']} == {'short-read'}
        answers['raw_frames'] = sorted({item['reason'] for item in frames['skipped']})
        replayed = harness.call('replay', execution_id='cc-' + sid, limit=500)
        seqs = {int(item['cursor'].rsplit(':', 1)[1]) for item in replayed['events']}
        answers['replay'] = f"{len(replayed['events'])} events, those past the cut among them: {bool(seqs & {s for s, _ in events})}"
        state = harness.call('state', execution_id='cc-' + sid)
        assert state.get('owner') == 'gone' and state.get('protocol_attention')  # adoption: ended, never parsed on
        answers['adoption'] = {key: state.get(key) for key in ('state', 'owner', 'protocol_attention')}
        rows = harness.call('rows', execution_id='cc-' + sid)
        answers['rows'] = {key: rows.get(key) for key in ('status', 'reason') if key in rows}
        result = harness.call('forget', execution_ids=['cc-' + sid])
        harness.wait(lambda: not (harness.root / sid).exists(), 60)
        answers['forget'] = {'accepted': len(result.get('accepted', [])), 'files_removed': True}
        print('R2_POWERCUT ' + json.dumps({'acked': len(acked), 'read_acked': len(read_acked),
              'reader_acked': len(harness.reader_acked),
              'read_acked_beyond_replies': len(read_acked - set(acked)), 'answers_checked': answered, 'files_cut': cut,
              'post_freeze': post,
              'epoch': health['epoch'], 'wal_cut_to': durable['host.sqlite3-wal'], 'events_resume_after': newest,
              'readers': answers}, default=str))
        db.close()
    finally:
        harness.close()  # the restart resumed its sessions: generation 2's stand-ins are reaped too
    assert not harness.survivors(), 'stand-ins left running after the test'


def test_a_frame_cut_from_its_channel_file_is_a_short_read_diagnostic_in_the_rows_rebuild(tmp_path):
    """Clarification 105's reader rule for R1's rows: a frame a machine crash cut from its channel file is short-read,
    a diagnostic of its own event, and the rest of the conversation's rows are built (never the whole set unreadable).
    raw answers today's OSError (ENODATA tells it apart) and raw_frames 'short-read'."""
    from test_claude_rows_backfill import append, assistant, close, drain, host_at, queue, view
    host = host_at(tmp_path)
    sid = str(uuid.uuid4())
    try:
        kept = append(host, sid, assistant('kept'))
        lost = append(host, sid, assistant('lost'))
        offset = host.store.db.execute('SELECT offset FROM events WHERE seq=?',
                                       (int(lost.rsplit(':', 1)[1]),)).fetchone()[0]
        os.truncate(host.store.path(sid, 1, 'stdout'), offset + 5)  # the second frame cut short, as a crash leaves it
        queue(host.store, sid, empty=True)
        assert drain(host.store, sid).data['status'] == 'complete'
        built = view(host.store, sid)
        assert len(built['rows']) == 1 and [item['status'] for item in built['diagnostics']] == ['short-read']
        with pytest.raises(OSError, match='short-read') as error:
            host.store.raw(lost)
        assert error.value.errno == errno.ENODATA
        assert host.store.raw_frames([kept, lost])['skipped'] == [{'cursor': lost, 'reason': 'short-read'}]
    finally:
        close(host)
