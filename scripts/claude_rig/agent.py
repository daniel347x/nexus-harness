"""A stand-in Claude Code process for the scale rig: the host's native wire, no model, measured rates.

The rig's scratch host launches one of these per session through its ordinary launch path (channels transport: stdin
a FIFO, stdout/stderr files the host tails). It answers the host's control requests like the inert test fixture, and
on ``rig:stream SECONDS`` it streams frames with today's measured mix and rate (``RIG_FRAME_RATE`` frames a second,
default 15: the busiest live sessions on 2026-11-28) while sending a PreToolUse hook callback every
``RIG_HOOK_EVERY`` seconds and a permission request every ``RIG_PERMISSION_EVERY`` seconds, timing each answer.
``rig:ping`` answers at once (the Send round trip). Its measurements are rewritten atomically every few seconds to
``RIG_REPORT_DIR/<session>.json``. Stdlib only, quick to start: 500 of them run at once.
"""
import json
import os
import random
import sys
import threading
import time
import uuid

REPORT_EVERY = 5.0
# Today's mix (read-only census of seven active sessions' stdout, 2026-11-28 05:30 EST, ~40,000 frames): kind, share,
# mean bytes. The kinds a host treats differently are kept apart; sizes are matched, contents are synthetic.
MIX = (('thinking_delta', .32, 360), ('input_json_delta', .28, 370), ('thinking_tokens', .32, 250),
       ('text_delta', .011, 330), ('block_start', .009, 360), ('block_stop', .009, 245), ('message_start', .004, 810),
       ('message_delta', .004, 750), ('message_stop', .004, 230), ('assistant', .009, 4230), ('user', .006, 20240),
       ('session_state', .012, 250), ('status', .004, 250))

lock = threading.Lock()
model, effort = 'claude-haiku-5-5', 'low'
run_dir = sys.argv[sys.argv.index('--run-dir') + 1] if '--run-dir' in sys.argv else os.getcwd()
session = os.path.basename(os.path.dirname(run_dir.rstrip('/'))) or str(os.getpid())
report_dir = os.environ.get('RIG_REPORT_DIR')
rate = float(os.environ.get('RIG_FRAME_RATE', '15'))
hook_every = float(os.environ.get('RIG_HOOK_EVERY', '5'))
permission_every = float(os.environ.get('RIG_PERMISSION_EVERY', '10'))
cwd = os.getcwd()
sent = {}             # request_id -> (kind, monotonic sent)
stats = {'session': session, 'pid': os.getpid(), 'started': time.time(), 'frames': 0, 'lines': 0, 'bytes': 0, 'hook_ms': [],
         'permission_ms': [], 'hook_t': [], 'permission_t': [], 'context_requests': 0, 'pings': 0, 'streams': 0,
         'unanswered': 0, 'late_frames': 0, 'initialized_at': None}
stream_until = 0.0
stream_mid = None
wake = threading.Event()
rng = random.Random(os.getpid())


def emit(value):
    line = (json.dumps(value, ensure_ascii=False) + '\n').encode()
    with lock:
        sys.stdout.buffer.write(line)
        sys.stdout.buffer.flush()
        stats['lines'] += 1  # every frame this process wrote: the host should index exactly these
    return len(line)


def respond(event, body):
    emit({'type': 'control_response', 'response': {'subtype': 'success', 'request_id': event['request_id'],
                                                   'response': body}})


def filler(size):
    return ''.join(rng.choice('abcdefghij klmnopqrst') for _ in range(max(1, size)))


def frame(kind, size):
    """One synthetic frame of the kind's measured size (the envelope counts toward it)."""
    pad = max(1, size - 200)
    if kind in ('thinking_delta', 'input_json_delta', 'text_delta'):
        key = {'thinking_delta': 'thinking', 'input_json_delta': 'partial_json', 'text_delta': 'text'}[kind]
        return {'type': 'stream_event', 'event': {'type': 'content_block_delta', 'index': 1,
                'delta': {'type': kind, key: filler(pad)}}, 'session_id': session, 'uuid': str(uuid.uuid4())}
    if kind == 'thinking_tokens':
        return {'type': 'system', 'subtype': 'thinking_tokens', 'tokens': rng.randint(1, 4000), 'session_id': session,
                'uuid': str(uuid.uuid4())}
    if kind in ('block_start', 'block_stop', 'message_start', 'message_delta', 'message_stop'):
        native = {'block_start': 'content_block_start', 'block_stop': 'content_block_stop'}.get(kind, kind)
        body = {'type': native, 'index': 1}
        if kind == 'message_delta':
            body['usage'] = {'input_tokens': 3, 'output_tokens': rng.randint(1, 900), 'cache_read_input_tokens': 90000}
        if kind == 'message_start':
            body['message'] = {'id': 'msg_' + uuid.uuid4().hex[:20], 'model': model, 'role': 'assistant',
                               'usage': {'input_tokens': 3, 'cache_read_input_tokens': 90000}, 'note': filler(pad // 2)}
        return {'type': 'stream_event', 'event': body, 'session_id': session, 'uuid': str(uuid.uuid4())}
    if kind == 'assistant':
        return {'type': 'assistant', 'uuid': str(uuid.uuid4()), 'session_id': session, 'parent_tool_use_id': None,
                'message': {'id': 'msg_' + uuid.uuid4().hex[:20], 'model': model, 'role': 'assistant',
                            'usage': {'input_tokens': 3, 'output_tokens': 120, 'cache_read_input_tokens': 90000},
                            'content': [{'type': 'text', 'text': filler(pad)}]}}
    if kind == 'user':
        return {'type': 'user', 'uuid': str(uuid.uuid4()), 'session_id': session, 'parent_tool_use_id': None,
                'message': {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'toolu_' +
                            uuid.uuid4().hex[:20], 'content': filler(pad)}]}}
    if kind == 'session_state':
        return {'type': 'system', 'subtype': 'session_state_changed', 'state': 'running', 'session_id': session}
    return {'type': 'system', 'subtype': 'status', 'status': None, 'session_id': session, 'note': filler(pad // 4)}


def choose():
    roll, total = rng.random(), 0.0
    for kind, share, size in MIX:
        total += share
        if roll < total:
            return kind, size
    return MIX[0][0], MIX[0][2]


def request(kind):
    rid = str(uuid.uuid4())
    tool_use_id = 'toolu_' + uuid.uuid4().hex[:20]
    if kind == 'hook':
        body = {'subtype': 'hook_callback', 'callback_id': 'root-search-guard', 'tool_use_id': tool_use_id,
                'input': {'hook_event_name': 'PreToolUse', 'tool_name': 'Bash', 'tool_use_id': tool_use_id,
                          'tool_input': {'command': 'git status --short', 'description': 'rig'}, 'cwd': cwd,
                          'session_id': session}}
    else:
        body = {'subtype': 'can_use_tool', 'tool_name': 'Read', 'tool_use_id': tool_use_id,
                'input': {'file_path': os.path.join(cwd, 'README.md')}, 'permission_suggestions': []}
    with lock:
        sent[rid] = (kind, time.monotonic())
    stats['bytes'] += emit({'type': 'control_request', 'request_id': rid, 'request': body})


def streamer():
    """Frames at the configured rate while a stream is open; control requests on their own clocks."""
    global stream_mid
    while True:
        wake.wait()
        interval = 1.0 / rate if rate > 0 else 1.0
        due = next_hook = next_permission = time.monotonic()
        next_hook += rng.uniform(0, hook_every)
        next_permission += rng.uniform(0, permission_every)
        while time.monotonic() < stream_until:
            now = time.monotonic()
            if now - due > 1.0:
                stats['late_frames'] += 1
                due = now
            kind, size = choose()
            stats['bytes'] += emit(frame(kind, size))
            stats['frames'] += 1
            if hook_every > 0 and now >= next_hook:
                request('hook')
                next_hook = now + hook_every * rng.uniform(.5, 1.5)
            if permission_every > 0 and now >= next_permission:
                request('permission')
                next_permission = now + permission_every * rng.uniform(.5, 1.5)
            due += interval * rng.uniform(.5, 1.5)
            pause = due - time.monotonic()
            if pause > 0:
                time.sleep(pause)
        mid, stream_mid = stream_mid, None
        wake.clear()
        if mid:
            emit({'type': 'result', 'uuid': str(uuid.uuid4()), 'subtype': 'success', 'is_error': False,
                  'terminal_reason': 'completed', 'result': 'rig stream done', 'user_message_uuid': mid,
                  'user_message_uuids': [mid], 'result_index': 0})
            emit({'type': 'system', 'subtype': 'session_state_changed', 'state': 'idle'})


def reporter():
    while True:
        time.sleep(REPORT_EVERY)
        write_report()


def write_report():
    if not report_dir:
        return
    with lock:
        body = dict(stats, unanswered=len(sent), written=time.time())
        for key in ('hook_ms', 'permission_ms', 'hook_t', 'permission_t'):
            body[key] = list(stats[key])
    path = os.path.join(report_dir, session + '.json')
    temporary = path + '.tmp'
    with open(temporary, 'w') as handle:
        json.dump(body, handle)
    os.replace(temporary, path)


def user(event):
    global stream_until, stream_mid
    mid, text = event['uuid'], event['message']['content']
    text = text if isinstance(text, str) else json.dumps(text)
    emit({'type': 'command_lifecycle', 'command_uuid': mid, 'state': 'started'})
    emit({'type': 'user', 'uuid': mid, 'isReplay': True, 'message': {'role': 'user', 'content': text}})
    if text.startswith('rig:stream'):
        seconds = float(text.split()[1]) if len(text.split()) > 1 else 60.0
        emit({'type': 'system', 'subtype': 'init', 'model': model, 'session_id': session})
        emit({'type': 'system', 'subtype': 'session_state_changed', 'state': 'running'})
        stats['streams'] += 1
        stream_until, stream_mid = time.monotonic() + seconds, mid
        wake.set()
        return
    if text == 'rig:ping':
        stats['pings'] += 1
    emit({'type': 'result', 'uuid': str(uuid.uuid4()), 'subtype': 'success', 'is_error': False,
          'terminal_reason': 'completed', 'result': text[:40], 'user_message_uuid': mid, 'user_message_uuids': [mid],
          'result_index': 0})
    emit({'type': 'system', 'subtype': 'session_state_changed', 'state': 'idle'})


def control(event):
    global model, effort
    request_ = event['request']
    subtype = request_.get('subtype')
    if subtype == 'initialize':
        stats['initialized_at'] = time.time()
        respond(event, {'account': {'subscriptionType': 'Claude Max'}})
    elif subtype == 'get_settings':
        respond(event, {'applied': {'model': model, 'effort': effort}, 'effective': {'effortLevel': effort}})
    elif subtype == 'get_context_usage':
        stats['context_requests'] += 1
        respond(event, {})
    elif subtype in ('set_model', 'apply_flag_settings', 'interrupt'):
        if subtype == 'set_model':
            model = {'haiku': 'claude-haiku-5-5'}.get(request_.get('model'), request_.get('model'))
        elif subtype == 'apply_flag_settings':
            effort = (request_.get('settings') or {}).get('effortLevel', effort)
        respond(event, {'still_queued': [], 'cancelled': []})
    elif subtype == 'end_session':
        respond(event, {})
        write_report()
        os._exit(0)


def stdin_log():
    """Every stdin line this stand-in receives, one compact JSON line each, appended and flushed (never fsynced: a
    killed process keeps what it wrote), so the rig can count a message UUID or a callback answer delivered twice,
    or an acknowledged Send never delivered (R2.10 items 4 and 5)."""
    if not report_dir:
        return None
    return open(os.path.join(report_dir, session + '.stdin.jsonl'), 'a', buffering=1)


def log_line(log, event):
    if log is None:
        return
    kind = event.get('type')
    entry = {'t': round(time.time(), 6), 'type': kind}
    if kind == 'user':
        entry['uuid'] = event.get('uuid')
    elif kind == 'control_response':
        entry['request_id'] = (event.get('response') or {}).get('request_id')
    elif kind == 'control_request':
        entry['request_id'], entry['subtype'] = event.get('request_id'), (event.get('request') or {}).get('subtype')
    log.write(json.dumps(entry) + '\n')


def main():
    threading.Thread(target=streamer, daemon=True).start()
    threading.Thread(target=reporter, daemon=True).start()
    log = stdin_log()
    for line in sys.stdin.buffer:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        log_line(log, event)
        kind = event.get('type')
        if kind == 'control_request':
            control(event)
        elif kind == 'control_response':
            rid = (event.get('response') or {}).get('request_id')
            with lock:
                entry = sent.pop(rid, None)
            if entry:
                # Each answer's round trip and the wall time it arrived (``*_t``, same index): B10 splits B1 by phase.
                elapsed, kind = (time.monotonic() - entry[1]) * 1000, 'hook' if entry[0] == 'hook' else 'permission'
                with lock:
                    stats[kind + '_ms'].append(round(elapsed, 3))
                    stats[kind + '_t'].append(round(time.time(), 3))
        elif kind == 'user':
            user(event)
    write_report()


if __name__ == '__main__':
    main()
