"""🧬 Runtime compatibility: the Claude host's own health and OpenCode's own server answer, read per request.

    GET /api/native/status    {schemaVersion, ok, readAt, reading {schema, at, items, claude, opencode}}

server.Handler._native_status_route → NativeStatus.status(). Each surface answers with its own live
reply (Desk D-585 Note 1), never an inference from leftovers:

* Claude and Neon's host daemon: its own ``health`` IPC reply on Unit 3's one declared host socket
  path (``claude_headless.host.SOCKET_PATH``), answered ``unreachable`` by name when it cannot answer;
* OpenCode: its own ``GET /api/info`` plus the active count read from ``Room.running_sessions(engine='opencode')``
  (never a second active-session reader).

The item shows only what needs review: one entry per surface that could not answer. Nothing is cached,
reused, retried or probed on a timer: every request reads both surfaces again.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
_SCRIPTS = str(REPO / 'scripts')
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

SCHEMA = 1


def open_room():
    """One read-only Room snapshot for this request; the caller closes ``room.store``."""
    from engine.room import Room
    return Room.open()


def _error_name(error):
    return f'{type(error).__name__}: {error}'[:300]


def claude_host_health():
    """The Claude/Neon host's own health reply on its declared socket, or ``unreachable`` by name."""
    from claude_headless.host import SOCKET_PATH
    from oc_backend import HostConnection, SeatError
    started = time.monotonic()
    try:
        health = HostConnection(SOCKET_PATH, wait=False).call('health', wait=False)
    except SeatError as error:
        return {'ok': False, 'error': f'unreachable: {error}'[:400],
                'latencyMs': round((time.monotonic() - started) * 1000)}
    return {'ok': True, 'health': health if isinstance(health, dict) else None,
            'latencyMs': round((time.monotonic() - started) * 1000)}


def opencode_info():
    """OpenCode's own ``GET /api/info``, or ``unreachable`` by name; no timeout, the server's answer or a transport error."""
    import oc_client
    started = time.monotonic()
    try:
        status, parsed = oc_client.oc_raw('GET', '/api/info', None, None)
    except Exception as error:  # noqa: BLE001 - a transport error is answered unreachable by name
        return {'ok': False, 'error': f'unreachable: {_error_name(error)}',
                'latencyMs': round((time.monotonic() - started) * 1000)}
    latency = round((time.monotonic() - started) * 1000)
    if status != 200:
        return {'ok': False, 'status': status, 'error': f'/api/info answered HTTP {status}', 'latencyMs': latency}
    info = parsed.get('data') if isinstance(parsed, dict) and 'data' in parsed else parsed
    if not isinstance(info, dict):
        return {'ok': False, 'status': status, 'error': '/api/info answered without its JSON object',
                'latencyMs': latency}
    return {'ok': True, 'info': info, 'latencyMs': latency}


# @beacon[
#   id=opc-pane@NativeStatus,
#   slice_labels=opc-pane,opc-runtime-compat,
#   kind=ast,
#   comment=The runtime-compatibility item over GET /api/native/status, read fresh per request: the Claude/Neon host's own health IPC on its declared socket (unreachable by name), OpenCode's own GET /api/info with the active count from Room.running_sessions(engine='opencode'), and one review item per surface that could not answer. Zero memo, child CLI, worker thread, retry or swallowed error.,
# ]
class NativeStatus:
    def __init__(self, *, host_health=None, opencode=None, room=None, clock=None):
        self.host_health = host_health or claude_host_health
        self.opencode = opencode or opencode_info
        self.room = room or open_room
        self.clock = clock or time.time

    def status(self):
        """(HTTP code, payload): both surfaces' own answers, plus one review item per failed read."""
        read_at = int(self.clock() * 1000)
        claude = self.host_health()
        opencode = self.opencode()
        active, active_error = None, None
        if opencode.get('ok') is True:
            try:
                room = self.room()
                try:
                    answer = room.running_sessions(engine='opencode')
                finally:
                    room.store.close()
                if isinstance(answer, dict) and answer.get('ok') is True:
                    active = len(answer.get('items') or [])
                else:
                    message = (answer or {}).get('message') if isinstance(answer, dict) else None
                    active_error = f'Room.running_sessions(engine="opencode") answered: {message or "no reading"}'
            except Exception as error:  # noqa: BLE001 - answered as a named read error in the item
                active_error = f'Room.running_sessions(engine="opencode") could not be read: {_error_name(error)}'
        items = []
        if claude.get('ok') is not True:
            items.append({'key': 'claude-host', 'say': claude.get('error') or 'the Claude host is unreachable'})
        if opencode.get('ok') is not True:
            items.append({'key': 'opencode', 'say': opencode.get('error') or 'the OpenCode server is unreachable'})
        if active_error:
            items.append({'key': 'opencode-sessions', 'say': active_error})
        return 200, {'schemaVersion': SCHEMA, 'ok': True, 'readAt': read_at,
                     'reading': {'schema': SCHEMA, 'at': read_at, 'items': items,
                                 'claude': claude,
                                 'opencode': {**opencode, 'activeSessions': active,
                                              'activeError': active_error}}}
