"""Inert native wire fixture. All waits/limits here belong ONLY to tests."""
import json
import os
import sys
import subprocess
import uuid


def emit(value):
    sys.stdout.buffer.write((json.dumps(value, ensure_ascii=False) + '\n').encode())
    sys.stdout.buffer.flush()


pending = None
permission_count = 0
for line in sys.stdin.buffer:
    event = json.loads(line)
    if event['type'] == 'control_request':
        if event['request']['subtype'] == 'initialize':
            if os.environ.get('FIXTURE_NO_INITIALIZE'):
                continue
            emit({'type': 'control_response', 'response': {'subtype': 'success',
                  'request_id': event['request_id'], 'response': {'account': {'subscriptionType': 'Claude Max'}}}})
    elif event['type'] == 'control_response':
        if event['response']['response']['behavior'] != 'allow':
            raise RuntimeError('fixture expects allow-default')
        permission_count += 1
        if pending and permission_count == 6:
            emit({'type': 'result', 'uuid': str(uuid.uuid4()), 'subtype': 'success', 'is_error': False,
                  'result': 'allowed', 'terminal_reason': 'completed', 'user_message_uuid': pending,
                  'user_message_uuids': [pending], 'result_index': 0})
            pending = None
    elif event['type'] == 'user':
        mid = event['uuid']
        text = event['message']['content']
        emit({'type': 'command_lifecycle', 'command_uuid': mid, 'state': 'started'})
        emit({'type': 'user', 'uuid': mid, 'isReplay': True, 'message': {'role': 'user', 'content': text}})
        if text == 'hold':
            continue
        if text == 'crash':
            sys.exit(0)
        if text == 'descendant':
            subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(.7)'])
            sys.exit(0)
        if text == 'unterminated':
            os.write(1, b'{"type":"future_tail","value":"retained"}')
            sys.exit(0)
        if text == 'permissions':
            pending = mid
            names = ['Write', 'Bash', 'network', 'mcp__new__call', 'Write', 'mcp__consent__call']
            for i, name in enumerate(names):
                emit({'type': 'control_request', 'request_id': f'permission-{i}', 'request': {
                    'subtype': 'can_use_tool', 'tool_name': name, 'tool_use_id': f'tool-{i}',
                    'input': {'index': i, 'multiline': 'a\nb', 'unicode': '雪'},
                    'workingDir': '/fixture', 'safetyCheck': {'reason': 'safety'},
                    'consent': {'category': 'fixture'}, 'permission_suggestions': ['do-not-persist']}})
            continue
        if text == 'raw':
            # Split a UTF-8 codepoint across writes; stderr larger than pipe capacity.
            sys.stdout.buffer.write(b'{"type":"future_kind","value":"\xe9')
            sys.stdout.buffer.flush()
            os.write(1, b'\x9b\xaa"}\n{not-json}\n\xff\n')
            os.write(2, b'e' * (2 * 1024 * 1024))
            emit({'type': 'assistant', 'uuid': 'event-input', 'message': {'id': 'provider-id', 'content': [
                {'type': 'tool_use', 'id': 'tool-snapshot', 'name': 'fixture', 'input': {'x': 'snow雪\nline'}}]}})
            emit({'type': 'user', 'uuid': 'event-output', 'message': {'content': [
                {'type': 'tool_result', 'tool_use_id': 'tool-snapshot', 'content': 'full\noutput', 'is_error': True}]}})
            emit({'type': 'control_request', 'request_id': 'unknown-control',
                  'request': {'subtype': 'elicitation', 'form': {'value': 'visible'}}})
            emit({'type': 'control_request', 'request_id': 'after-malformed',
                  'request': {'subtype': 'can_use_tool', 'tool_name': 'NewTool', 'input': {}}})
        if text in ('large', 'oversize'):
            os.write(1, b'{"type":"future_large","value":"')
            block = b'x' * (1024 * 1024)
            for _ in range(65 if text == 'oversize' else 33):
                sys.stdout.buffer.write(block)
            sys.stdout.buffer.write(b'"}\n')
            sys.stdout.buffer.flush()
            emit({'type': 'control_request', 'request_id': 'after-large',
                  'request': {'subtype': 'can_use_tool', 'tool_name': 'NewTool', 'input': {}}})
        emit({'type': 'result', 'uuid': str(uuid.uuid4()), 'subtype': 'success', 'is_error': False,
              'terminal_reason': 'completed', 'result': text, 'user_message_uuid': mid,
              'user_message_uuids': [mid], 'result_index': 0})
