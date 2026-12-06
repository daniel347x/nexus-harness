"""Clocks of each primary native model call, kept for the usage ledger's speed columns.

The host already reads every stdout frame. For each primary (non-Agent) call this keeps the host
arrival times of three frames the CLI writes anyway: ``system/status`` ``requesting`` (the request
start), the first ``content_block_start`` (the first output) and ``message_stop`` (the end of the
stream), plus the CLI's own ``ttft_ms`` from ``message_start``, keyed by the provider message id. At
``message_stop`` it appends one JSON line to ``<state root>/call-timings/<UTC date>.jsonl``;
``usage_db build`` reads those files incrementally (``scripts/usage_db_claude.py``).

Harmless by construction: it reads fields of frames the host has already parsed, never changes what
a session sends or receives, and never raises. A call with any frame read from a backlog (bytes the
CLI wrote before this reader started or rewound: adoption, a rewind after a storage failure) has no
live arrival times and is dropped; so is a line that cannot be written. Nothing is fsynced: a host
crash may lose the last lines, never a turn.
"""
import json
import os
from pathlib import Path
import time

TIMING_DIR = 'call-timings'


def _ms(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 else None


# @beacon[
#   id=opc@CallTimings,
#   slice_labels=opc-basic,opc-host-core,
#   kind=ast,
#   comment=Per-session request-start, first-output and stream-end clocks of each primary model call from frames the host already parsed, appended at message_stop to the call-timings sidecar usage_db reads; never raises, drops backlog-read calls and unwritable lines.,
# ]
class CallTimings:
    def __init__(self, root, sid, generation):
        self.root = Path(root) / TIMING_DIR if root is not None else None
        self.sid, self.generation = sid, generation
        self.requested_at = None  # the latest live `requesting` not yet claimed by a message_start
        self.call = None

    def observe(self, event, arrival, offset=None, backlog_end=0):
        """One parsed stdout frame and its read's arrival time; a frame below backlog_end was read late."""
        try:
            live = not isinstance(offset, int) or not isinstance(backlog_end, (int, float)) or offset >= backlog_end
            self._observe(event, arrival, live)
        except Exception:  # a timing is never worth a turn
            self.call = None

    def _observe(self, event, arrival, live):
        if event.get('parent_tool_use_id') is not None or event.get('isSidechain') is True:
            return  # native Agent child frames: their calls are not timed here
        typ = event.get('type')
        if typ == 'system':
            if event.get('subtype') == 'status' and event.get('status') == 'requesting':
                self.requested_at = arrival if live else None
            return
        if typ == 'result':
            self.requested_at = self.call = None
            return
        if typ != 'stream_event':
            return
        stream = event.get('event') or {}
        kind = stream.get('type')
        if kind == 'message_start':
            # A retry after a broken stream emits no new `requesting`: the start then comes from ttft_ms.
            self.call = {'mid': event.get('api_message_id') or (stream.get('message') or {}).get('id'),
                'requested_at': self.requested_at, 'started_at': arrival, 'ttft_ms': _ms(event.get('ttft_ms')),
                'first_output_at': None, 'live': live}
            self.requested_at = None
            return
        call = self.call
        if call is None:
            return
        if not live:
            call['live'] = False
        if kind == 'content_block_start' and call['first_output_at'] is None:
            call['first_output_at'] = arrival
        elif kind == 'message_stop':
            self.call = None
            if call.pop('live') and isinstance(call['mid'], str) and call['mid']:
                self.append({**call, 'sid': self.sid, 'generation': self.generation, 'stopped_at': arrival})

    def append(self, line):
        if self.root is None:
            return
        data = (json.dumps(line, separators=(',', ':'), sort_keys=True) + '\n').encode()
        path = self.root / (time.strftime('%Y-%m-%d', time.gmtime(line['stopped_at'])) + '.jsonl')
        try:
            fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        except FileNotFoundError:
            self.root.mkdir(mode=0o700, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            if os.write(fd, data) != len(data):
                os.write(fd, b'\n')  # end a short write's fragment; the reader skips it as malformed
        finally:
            os.close(fd)
