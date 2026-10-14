#!/usr/bin/env python3
"""Inert native-wire process for reconnect/collection tests. Makes no network requests."""
import json
import os
import sys


def emit(frame):
    print(json.dumps(frame), flush=True)


state = 'idle'
tasks = []
initialized = False
for line in sys.stdin:
    frame = json.loads(line)
    if frame.get('type') == 'control_request':
        request = frame['request']
        subtype = request['subtype']
        body = {}
        if subtype == 'initialize':
            body = {'pid': os.getpid(), 'claude_code_version': '2.1.299', 'session_state': state,
                    'account': {'subscriptionType': 'max'}}
        elif subtype == 'get_settings':
            body = {'applied': {'model': 'haiku', 'effort': 'low'}, 'effective': {
                'autoCompactEnabled': False, 'idleCompaction': False, 'autoMemoryEnabled': False, 'fastMode': False}}
        emit({'type': 'control_response', 'response': {'subtype': 'success',
            'request_id': frame['request_id'], 'response': body}})
        if subtype == 'initialize':
            emit({'type': 'system', 'subtype': 'background_tasks_changed', 'tasks': tasks})
            if not initialized:
                emit({'type': 'system', 'subtype': 'session_state_changed', 'state': state})
                initialized = True
    elif frame.get('type') == 'user':
        mid = frame['uuid']
        text = frame['message']['content']
        emit({**frame, 'isReplay': True})
        state = 'running'
        emit({'type': 'system', 'subtype': 'session_state_changed', 'state': state})
        emit({'type': 'command_lifecycle', 'command_uuid': mid, 'state': 'started'})
        if text == 'hold':
            continue
        if text == 'background':
            tasks = [{'task_id': 'bash', 'run_id': 'bash-run', 'task_type': 'local_bash'}]
            emit({'type': 'system', 'subtype': 'background_tasks_changed', 'tasks': tasks})
        emit({'type': 'assistant', 'message': {'model': 'haiku', 'content': [
            {'type': 'text', 'text': 'reply:' + text}]}})
        emit({'type': 'result', 'subtype': 'success', 'is_error': False, 'user_message_uuid': mid})
        state = 'idle'
        emit({'type': 'system', 'subtype': 'session_state_changed', 'state': state})
