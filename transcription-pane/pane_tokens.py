"""📊 Tokens in the Manager App: where every subscription's tokens go, read from the usage ledger for POST /api/tokens.

    server.Handler._tokens_route  →  PaneTokens.answer(body, gone=…)  →  one read-only snapshot of usage.sqlite

The totals seam combines retained round trips with the ledger's daily historical aggregates. Lifetime and account
totals remain exact; past 30 days the pane explicitly reports daily totals rather than per-call dimensions.
The ledger is opened read-only (`mode=ro`, one `BEGIN` per answer), never through
usage_db_store.connect (that one creates and alters tables), and nothing here labels, prices or writes.

What a window holds is `oc.sh view --usage`'s own rule, so the totals are its totals: a round trip belongs to the window
that holds its `timestamp` (half-open), its program comes from oc_view_usage._program, else a forklift's launched
program (forklift_programs), else its lane (_lane), and points come from point_rates at the window's end through the
CLI's own Spend and _project. Inside the window a round trip is filed whole in the bucket holding its start
(`model_start`, else its recorded time), clamped to the window's edges; how many were filed by their recorded time or
at an edge is counted, never hidden. "Whole pieces" adds the earlier round trips of every line the window touched (a
line from its first round trip; work without a line session by session), never a whole program.

Lines, kinds and components are the ledger's stored labels (usage_db_lines, rules l1). A ledger without them, or with
other rules, still answers by program and by kind (kind_of, computed) and says the lines are unavailable.

One worker thread does every read, one at a time, off the request thread. An answer is kept by (the newest completed
build's `until`, the per-session fold marks' derived revision, the normalized request); identical requests in flight
share one read, and while no other connection has committed since that read (the worker connection's own
`PRAGMA data_version`, read without blocking) a kept answer is served on the request thread, so steady polls cost the
worker nothing. A POST waits at most `DEADLINE_SECONDS` before it says the read is still running; the read itself goes
on and its answer is kept for the next check (P0 #3, 2026-12-10). No poller here, no store, no
write: a page that follows the ledger (static/tokens.js, while it shows) asks its smallest question again, which is a
kept answer until the next build, and every answer carries the frontier (`asOf`, `builtAt`) and the builds' measured
pace (`buildSeconds`), so the page knows when the next one is due.

Asked with `burn`, a view's answer also carries the subscription burn of its grid (`_burn`): the meter readings the
5-minute sampler stored in `quota_readings` say how much each subscription's window moved, the ledger's calls say when.
It reads those two tables and the one provider catalog (`config/allocator-providers.json`: family names, family and
account display order, never a provider API), and nothing else: no write. Each pill also carries `now`, its
subscription's meter at the ledger's edge whatever the view's window (`_burn_now`): the line under the pill.

Asked with `gauges` (a window and a bucket, nothing else), the answer is another, smaller one (`_gauges`): the same fold
by program and seat role, given whole for every program and lane, and session by session for the work outside a program
(the lanes, a forklift's own sessions), so the desktop's Running list can draw one tiny bar chart per entry from one
kept answer, whatever is running.
"""
from __future__ import annotations

import bisect
import collections
from contextlib import closing
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import sqlite3
import statistics
import sys
import threading
import time
import weakref
from usage_db_store import totals_source

SCHEMA = 1
BODY_LIMIT = 16 * 1024
BUCKETS = (30, 60, 300, 900, 3600, 21600, 86400)
AUTO_BUCKETS = 400           # "auto" takes the finest bucket that gives at most this many
MAX_BUCKETS = 3000           # a named bucket is coarsened until the chart has at most this many
TOP = 12                     # series kept on the timeline; the rest fold into "other"
MAX_TOP = 40
ROW_LIMIT = 400              # rows a breakdown lists; the rest fold into "other (N more)"
LONG_TRIP = 900              # a round trip over 15 minutes is flagged, never smeared
MIN_SPAN, MAX_SPAN = 60.0, 3 * 366 * 86400.0
KEPT_ANSWERS = 64
DEADLINE_SECONDS = 12.0      # a POST never waits past this behind a fold: it says the read is still running
NAMES_SECONDS = 3600.0       # a program title read from the boom's index is kept this long
PACE_BUILDS = 9              # the newest completed builds whose gaps give the ledger's measured pace
PIVOT_COLUMNS = 24           # columns a pivot keeps; the rest fold into "other (N more)"
SPLIT_LIMIT = 60_000         # the pivot's per-bucket split: entries, a named column weighing eight (about 2 MB); beyond it the split is left out, and said so
ZONE = 'America/New_York'    # the hour-of-day dimension and the six-hour and day buckets' grid
SEP = '\x1f'
MISSING, OTHER = 'missing', 'other'
DIMENSIONS = ('program', 'shape', 'line', 'kind', 'component', 'row', 'role', 'session', 'model', 'level', 'provider',
              'family', 'account', 'phase', 'leg', 'backend', 'hour')
LINE_DIMENSIONS = ('shape', 'line', 'component')     # need the stored labels
MEASURES = ('tokens', 'tokens_nocache', 'trips', 'usd')
START = 'coalesce(c.model_start, c.timestamp)'
TOKENS = ('coalesce(c.input_uncached,0)+coalesce(c.cache_read,0)+coalesce(c.cache_write,0)+coalesce(c.output,0)'
          '+coalesce(c.reasoning,0)')
EXTRA_SQL = {
    'model': 'c.model', 'level': 'c.thinking_level', 'account': 'c.billing_account', 'phase': 'c.phase',
    'leg': 'c.segment_id', 'hour': f'(CAST({START} + :off AS INTEGER) % 86400) / 3600',
}
MEASURE_SQL = (
    'sum(c.call_count)', 'sum(coalesce(c.tool_count,0))', 'sum(coalesce(c.input_uncached,0))', 'sum(coalesce(c.cache_read,0))',
    'sum(coalesce(c.cache_write,0))', 'sum(coalesce(c.output,0))', 'sum(coalesce(c.reasoning,0))',
    'sum(c.reasoning_null)', 'sum(c.unknown_usage)', 'sum(c.context_tokens)', 'sum(c.context_count)',
    'sum(c.api_proxy_usd)', 'sum(c.glm_credits)', 'sum(c.unpriced_calls)',
    'sum(c.no_start)', 'sum(c.long_calls)',
    f'sum(CASE WHEN {START} < :lo OR {START} >= :t THEN c.call_count ELSE 0 END)',
    'sum(c.model_seconds)',
)
(TRIPS, TOOLS, FRESH, CACHE_READ, CACHE_WRITE, OUTPUT, REASONING, REASONING_NULL, USAGE_UNKNOWN, CONTEXT, CONTEXT_N, USD,
 CREDITS, UNPRICED, NO_START, LONG, EDGE, MODEL_SECONDS) = range(len(MEASURE_SQL))
SUMMED = (TRIPS, TOOLS, FRESH, CACHE_READ, CACHE_WRITE, OUTPUT, REASONING, REASONING_NULL, USAGE_UNKNOWN, CONTEXT,
          CONTEXT_N, UNPRICED, NO_START, LONG, EDGE, MODEL_SECONDS)
TOTAL_NAMES = {TRIPS: 'trips', TOOLS: 'toolCalls', FRESH: 'fresh', CACHE_READ: 'cacheRead', CACHE_WRITE: 'cacheWrite',
               OUTPUT: 'output', REASONING: 'reasoning', REASONING_NULL: 'reasoningInOutput',
               USAGE_UNKNOWN: 'usageUnknown', UNPRICED: 'unpriced', NO_START: 'filedByRecordedTime', LONG: 'longTrips',
               EDGE: 'filedAtEdge', MODEL_SECONDS: 'modelSeconds'}
SERIES = ('trips', 'fresh', 'cacheRead', 'cacheWrite', 'output', 'reasoning', 'usd', 'points')
HIST_EDGES = tuple(m * 10 ** e for e in range(2, 8) for m in (1, 2, 5))          # 100 … 50 M, per round trip
SESSION_EDGES = tuple(m * 10 ** e for e in range(4, 10) for m in (1, 2, 5))      # 10 K … 5 B, per session
HISTORY_NOTE = 'past 30 days: daily totals'


class TokensError(Exception):
    """A refused request (the body), answered with its HTTP code."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


# ------------------------------------------------------------------------------------------------ the request

def _number(value, what):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise TokensError(400, f'{what} is a number of seconds')
    return float(value)


def plan(body):
    """The browser's body → the normalized request (a dict with its own cache `key`); anything else is a 400."""
    if not isinstance(body, dict) or type(body.get('schemaVersion')) is not int or body['schemaVersion'] != SCHEMA:
        raise TokensError(400, 'Tokens takes schemaVersion 1')
    extra = set(body) - {'schemaVersion', 'last', 'from', 'to', 'bucket', 'mode', 'programs', 'groupBy', 'filters',
                         'measure', 'top', 'lines', 'hist', 'refresh', 'burn', 'gauges'}
    if extra:
        raise TokensError(400, 'Tokens does not take ' + ', '.join(sorted(extra)))
    if type(body.get('gauges', False)) is not bool:
        raise TokensError(400, 'gauges is true or false')
    # The Running list's gauges are one fixed fold (every program by seat role): a window and a bucket, nothing to choose.
    if body.get('gauges') and (chosen := set(body) - {'schemaVersion', 'last', 'from', 'to', 'bucket', 'refresh', 'gauges'}):
        raise TokensError(400, 'gauges takes a window and a bucket only, not ' + ', '.join(sorted(chosen)))
    out = {'last': None, 'from': None, 'to': None}
    if 'last' in body:
        if 'from' in body or 'to' in body:
            raise TokensError(400, 'a window is either last, or from and to')
        out['last'] = _number(body['last'], 'last')
        if not MIN_SPAN <= out['last'] <= MAX_SPAN:
            raise TokensError(400, 'last is between one minute and three years')
    else:
        out['from'], out['to'] = _number(body.get('from'), 'from'), _number(body.get('to'), 'to')
        if not (0 <= out['from'] < out['to'] <= 1e11 and MIN_SPAN <= out['to'] - out['from'] <= MAX_SPAN):
            raise TokensError(400, 'from precedes to, by one minute to three years')
    bucket = body.get('bucket', 'auto')
    if bucket != 'auto' and (type(bucket) is not int or bucket not in BUCKETS):
        raise TokensError(400, 'bucket is auto or one of ' + ', '.join(map(str, BUCKETS)) + ' seconds')
    out['bucket'] = 0 if bucket == 'auto' else bucket
    out['mode'] = body.get('mode', 'window')
    if out['mode'] not in ('window', 'pieces'):
        raise TokensError(400, 'mode is window or pieces')
    programs = body.get('programs', 'all')
    if isinstance(programs, list):
        keys = sorted({_program_key(value) for value in programs})
        if not 1 <= len(keys) <= 60 or len(keys) != len(programs):
            raise TokensError(400, 'programs lists 1 to 60 distinct program handles or lanes')
        programs = keys
    elif programs not in ('all', 'quick', 'full'):
        raise TokensError(400, 'programs is all, quick, full or a list of handles')
    out['programs'] = programs
    group = body.get('groupBy', ['program'])
    if (not isinstance(group, list) or not 1 <= len(group) <= 2 or len(set(map(str, group))) != len(group)
            or any(dim not in DIMENSIONS for dim in group)):
        raise TokensError(400, 'groupBy is one or two of ' + ', '.join(DIMENSIONS))
    out['group'] = list(group)
    filters = body.get('filters', {})
    if not isinstance(filters, dict) or len(filters) > 8:
        raise TokensError(400, 'filters maps up to eight dimensions to lists of values')
    out['filters'] = {}
    for dim, values in sorted(filters.items()):
        if (dim not in DIMENSIONS or not isinstance(values, list) or not 1 <= len(values) <= 200
                or any(not isinstance(v, str) or len(v) > 600 for v in values)):
            raise TokensError(400, 'a filter names a dimension and 1 to 200 of its values')
        out['filters'][dim] = sorted(set(values))
    measure = body.get('measure', 'tokens')
    out['family'] = None
    if isinstance(measure, str) and measure.startswith('points:') and 0 < len(measure) - 7 <= 80:
        out['family'], measure = measure[7:], 'points'
    elif measure not in MEASURES:
        raise TokensError(400, 'measure is ' + ', '.join(MEASURES) + ' or points:FAMILY')
    out['measure'] = measure
    top = body.get('top', TOP)
    if type(top) is not int or not 1 <= top <= MAX_TOP:
        raise TokensError(400, f'top is 1 to {MAX_TOP}')
    out['top'] = top
    hist = body.get('hist', False)
    if hist not in (False, 'kind', 'model', 'none'):
        raise TokensError(400, 'hist is false, kind, model or none')
    out['hist'] = hist
    for flag in ('lines', 'refresh', 'burn'):
        if type(body.get(flag, False)) is not bool:
            raise TokensError(400, f'{flag} is true or false')
        out[flag] = body.get(flag, False)
    out['gauges'] = body.get('gauges', False)
    out['key'] = json.dumps({k: v for k, v in out.items() if k != 'refresh'}, sort_keys=True, separators=(',', ':'))
    return out


def _program_key(value):
    """A program handle as the ledger keys it, or a lane:<key> in the producer's own spelling (normalize_lane_key).

    Any lane spelling passes here; the read keeps only the lanes this ledger holds or a registered standing role names,
    so a lane the ledger does not know is refused with 400 once the directory is read."""
    from oc_running import program_handle
    if isinstance(value, str) and value.startswith('lane:'):
        from usage_db_sources import normalize_lane_key
        return 'lane:' + normalize_lane_key(value)
    handle = program_handle(value) if isinstance(value, str) else None
    if not handle or not handle.startswith('[ap:'):
        raise TokensError(400, 'a program is a handle such as [ap:ABC123], or a lane:<key> the ledger knows')
    return handle


def choose_bucket(span, want=0):
    """(seconds, adjusted): auto takes the finest bucket with at most AUTO_BUCKETS; a named one is coarsened to fit."""
    if not want:
        return next((size for size in BUCKETS if span / size <= AUTO_BUCKETS), BUCKETS[-1]), False
    size = next((s for s in BUCKETS if s >= want and span / s <= MAX_BUCKETS), BUCKETS[-1])
    return size, size != want


# ------------------------------------------------------------------------------------------------ the ledger's helpers

class _Lib:
    """The CLI's own modules (scripts/ is on the server's path): reused, never re-derived."""

    def __init__(self):
        import oc_posture
        import oc_stamp
        import oc_view_usage
        import usage_db_lines
        import usage_db_quota
        import usage_db_sources
        self.posture, self.usage, self.lines, self.quota = oc_posture, oc_view_usage, usage_db_lines, usage_db_quota
        self.sources = usage_db_sources
        self.rows = dict(oc_stamp.ROWS)


def _scripts_modules():
    """(allocator_providers, usage_db_store) from scripts/: the provider catalog and the ledger's own reader, reached
    directly so a caller's lib need carry nothing but the posture (the burn layer's minimal contract)."""
    scripts = str(Path(__file__).resolve().parent.parent / 'scripts')
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    import allocator_providers
    import usage_db_store
    return allocator_providers, usage_db_store


def _family_names():
    allocator_providers, _store = _scripts_modules()
    names = {k: v['display_name'] for k, v in allocator_providers.subscription_family_display().items()}
    names['other'] = 'Unknown provider'
    return names


def open_ledger(path):
    """One read-only connection (mode=ro), in one transaction: a consistent snapshot that can write nothing."""
    import pane_room
    conn = sqlite3.connect(Path(path).expanduser().resolve().as_uri() + '?mode=ro', uri=True, timeout=20,
                           factory=pane_room.SerializedConnection)
    conn.row_factory = sqlite3.Row
    conn.execute('BEGIN')
    return conn


def _offset(at):
    """America/New_York's UTC offset in seconds at one moment (the grid of the coarse buckets and the hour of day)."""
    from zoneinfo import ZoneInfo
    return int(datetime.fromtimestamp(at, timezone.utc).astimezone(ZoneInfo(ZONE)).utcoffset().total_seconds())


def _iso(at):
    return None if at is None else datetime.fromtimestamp(at, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _short(title, limit=110):
    """A session's launch title without its program prefix, for a label."""
    import re
    text = re.sub(r'^\[ap:[A-Za-z0-9]+\]-\d+\s*', '', title or '').strip()
    text = re.sub(r'^▸\s*(?:⚡\s*)?', '', text)
    return (text[:limit - 1] + '…') if len(text) > limit else text


class Directory:
    """Every session's program, lane, labels and names as of one build: the fold's lookup table."""

    def __init__(self, conn, lib, asof):
        usage, lines = lib.usage, lib.lines
        self.asof = asof
        have = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
        self.tables = have
        self.rules, self.lines_ok, self.lines_note = None, False, None
        if 'session_lines' not in have:
            self.lines_note = 'this ledger has no line labels (no session_lines table)'
        else:
            found = sorted(str(row[0]) for row in conn.execute('SELECT DISTINCT rules FROM session_lines'))
            if found == [lines.LINES_VERSION]:
                self.rules, self.lines_ok = found[0], True
            elif not found:
                self.lines_note = 'this ledger has no line labels yet (session_lines is empty)'
            else:
                self.lines_note = (f"the ledger's line labels carry rules {', '.join(found)}; "
                                   f'this pane reads rules {lines.LINES_VERSION}')
        use_read_table = 'session_rows_read' in have
        row = ('coalesce(s.stamp_row, r.code)' if use_read_table
               else 'r.row_code' if 'session_rows' in have else 's.stamp_row')
        labels = ('l.program_shape, l.launched_quick, l.line, l.line_basis, l.serves, l.kind, l.component'
                  if self.lines_ok else 'NULL, NULL, NULL, NULL, NULL, NULL, NULL')
        sql = (f'SELECT s.id, s.backend, s.program_root, s.stamp_program, p.kind, p.name, s.seat_role, s.title, '
               f's.parent_session, s.stamp_launcher, s.first_call, s.last_call, s.model, {row}, {labels}, '
               "json_extract(s.metadata, '$.accounting_owner') "
               'FROM sessions s LEFT JOIN programs p ON p.id = s.program_root '
               + ('LEFT JOIN session_rows_read r ON r.session_id = s.id ' if use_read_table
                  else 'LEFT JOIN session_rows r ON r.session_id = s.id ' if 'session_rows' in have else '')
               + ('LEFT JOIN session_lines l ON l.session_id = s.id' if self.lines_ok else ''))
        raw = conn.execute(sql).fetchall()
        forks = {usage._fork_id(r[2]) for r in raw} - {None}
        self.links = usage.forklift_programs(conn, forks) if 'programs' in have else {}
        self.sessions, self.shapes, self.root_names, self.attached = {}, {}, {}, 0
        self._by_program = collections.defaultdict(list)
        for (sid, backend, root, stamp_program, pkind, pname, role, title, parent, launcher, first, last, model, code,
             shape, quick, line, basis, serves, kind, component, owner) in raw:
            program = usage._program(root, stamp_program, pkind)
            via = None
            if not program and (fork := usage._fork_id(root)) in self.links:
                program, via = self.links[fork], 'forklift'
                self.attached += 1
            if not program:
                program = 'lane:' + usage._lane({'program_root': root, 'row_code': code, 'stamp_launcher': launcher,
                                                 'title': title, 'accounting_owner': owner})
            if not self.lines_ok:
                kind = lines.kind_of(code, role, title)[0]
            if root is not None and pname:
                self.root_names.setdefault(root, pname)
            if self.lines_ok and program == root and shape:
                self.shapes.setdefault(program, (shape, bool(quick)))
            self.sessions[sid] = {
                'id': sid, 'program': program, 'via': via, 'root': root, 'backend': backend, 'role': role, 'row': code,
                'title': title, 'parent': parent, 'first': first, 'last': last, 'model': model, 'shape': shape,
                'grown': bool(quick) and shape == 'full', 'line': line, 'basis': basis, 'serves': serves,
                'kind': kind or 'unknown', 'component': component}
            self._by_program[program].append(sid)
        self.unknown = {'id': None, 'program': 'lane:unattributed', 'via': None, 'root': None, 'backend': None,
                        'role': None, 'row': None, 'title': None, 'parent': None, 'first': None, 'last': None,
                        'model': None, 'shape': None, 'grown': False, 'line': None, 'serves': None,
                        'basis': 'no session row in the ledger', 'kind': 'unknown', 'component': None}
        self._daily_life = {}
        if 'daily' in have:
            # Sessions stay whole. Resolve a retired ownership root through the
            # same current directory as its live suffix, not a frozen UI lane.
            representatives = {(e['root'], e['role'] or ''): e for e in self.sessions.values()}
            daily_tok = ('coalesce(input_uncached,0)+coalesce(cache_read,0)+coalesce(cache_write,0)'
                         '+coalesce(output,0)+coalesce(reasoning,0)')
            for root, role, first, last, trips, tokens in conn.execute(
                    f'SELECT program_root,seat_role,min(first_call),max(last_call),sum(calls),sum({daily_tok}) '
                    'FROM daily WHERE calls>0 GROUP BY program_root,seat_role'):
                sid = 'daily:' + json.dumps([root, role], ensure_ascii=False, separators=(',', ':'))
                original = representatives.get((root, role)) or representatives.get((root or None, role)) or self.unknown
                e = dict(original)
                e.update(id=sid, root=root, role=role or None, first=first, last=last,
                         line=None, basis=HISTORY_NOTE, kind='unknown', component=None, row=None,
                         title=HISTORY_NOTE, parent=None, model=None)
                self.sessions[sid] = e
                prog = e['program']
                slot = self._daily_life.get(prog)
                if slot is None:
                    self._daily_life[prog] = [trips or 0, tokens or 0, first, last]
                else:
                    slot[0] += trips or 0
                    slot[1] += tokens or 0
                    if first is not None:
                        slot[2] = first if slot[2] is None else min(slot[2], first)
                    if last is not None:
                        slot[3] = last if slot[3] is None else max(slot[3], last)
        self._life = {}
        self._life_done = set()
        self._life_all = False
        self._ghosts = None
        self.marks = self._marks(conn) if 'quota_readings' in have else {}
        self.lanes = {e['program'] for e in self.sessions.values() if e['program'].startswith('lane:')}

    def entry(self, sid):
        return self.sessions.get(sid) or self.unknown

    def _merge_life_rows(self, target, rows):
        for sid, trips, tokens, first, last in rows:
            prog = self.entry(sid)['program']
            slot = target.get(prog)
            if slot is None:
                target[prog] = [trips or 0, tokens or 0, first, last]
            else:
                slot[0] += trips or 0
                slot[1] += tokens or 0
                if first is not None:
                    slot[2] = first if slot[2] is None else min(slot[2], first)
                if last is not None:
                    slot[3] = last if slot[3] is None else max(slot[3], last)

    def _merge_daily_life(self, target, programs=None):
        for prog, dslot in self._daily_life.items():
            if programs is not None and prog not in programs:
                continue
            slot = target.get(prog)
            if slot is None:
                target[prog] = list(dslot)
            else:
                slot[0] += dslot[0]
                slot[1] += dslot[1]
                if dslot[2] is not None:
                    slot[2] = dslot[2] if slot[2] is None else min(slot[2], dslot[2])
                if dslot[3] is not None:
                    slot[3] = dslot[3] if slot[3] is None else max(slot[3], dslot[3])

    def life(self, conn, programs=None):
        """Exact lifetime totals from the daily-plus-detail seam; targeted per requested program when small."""
        if self._life_all:
            return self._life
        has_view = 'usage_totals' in self.tables
        if programs is not None:
            missing = set(programs) - self._life_done
            if not missing:
                return self._life
            if len(missing) <= 150:
                sids = [sid for prog in missing for sid in self._by_program.get(prog, ())]
                if 'lane:unattributed' in missing:
                    if self._ghosts is None:
                        self._ghosts = [r[0] for r in conn.execute(
                            'SELECT DISTINCT c.session_id FROM calls c '
                            'WHERE NOT EXISTS (SELECT 1 FROM sessions s WHERE s.id = c.session_id)')]
                    sids.extend(self._ghosts)
                found = {}
                if sids:
                    if has_view:
                        sql = (f'SELECT c.session_id, count(*), sum({TOKENS}), min(c.timestamp), max(c.timestamp) '
                               'FROM calls c LEFT JOIN sessions s ON s.id=c.session_id '
                               'WHERE c.session_id IN (SELECT value FROM json_each(?)) '
                               'AND (s.folded_through IS NULL OR c.timestamp>=s.folded_through) '
                               'GROUP BY c.session_id')
                    else:
                        sql = (f'SELECT c.session_id, count(*), sum({TOKENS}), min(c.timestamp), max(c.timestamp) '
                               'FROM calls c WHERE c.session_id IN (SELECT value FROM json_each(?)) '
                               'GROUP BY c.session_id')
                    self._merge_life_rows(found, conn.execute(sql, (json.dumps(sids),)))
                self._merge_daily_life(found, missing)
                self._life.update(found)
                self._life_done.update(missing)
                return self._life
        whole = {}
        if has_view:
            sql = (f'SELECT c.session_id, count(*), sum({TOKENS}), min(c.timestamp), max(c.timestamp) '
                   'FROM calls c LEFT JOIN sessions s ON s.id=c.session_id '
                   'WHERE s.folded_through IS NULL OR c.timestamp>=s.folded_through '
                   'GROUP BY c.session_id')
        else:
            sql = (f'SELECT c.session_id, count(*), sum({TOKENS}), min(c.timestamp), max(c.timestamp) '
                   'FROM calls c GROUP BY c.session_id')
        self._merge_life_rows(whole, conn.execute(sql))
        self._merge_daily_life(whole)
        self._life = whole
        self._life_all = True
        return self._life

    @staticmethod
    def _marks(conn):
        """Moments the window presets use: each Claude login's current weekly window (its reset less seven days)."""
        weeks = []
        for account, resets in conn.execute(
                "SELECT account, resets_at FROM quota_readings q WHERE provider='claude' AND window='weekly' "
                "AND resets_at IS NOT NULL AND observed_at=(SELECT max(observed_at) FROM quota_readings "
                "WHERE provider=q.provider AND account=q.account AND window=q.window) ORDER BY account"):
            weeks.append({'account': account, 'from': resets - 7 * 86400, 'resetsAt': resets})
        first = conn.execute('SELECT min(observed_at) FROM quota_readings').fetchone()[0]
        return {'claudeWeeks': weeks, 'firstMeterReading': first}


# ------------------------------------------------------------------------------------------------ the fold

class Acc:
    """One row of a breakdown: its totals, its per-family spend (the CLI's Spend) and its sparse buckets."""
    __slots__ = ('t', 'usd', 'credits', 'spend', 'buckets', 'sessions', 'first', 'last', 'pre')

    def __init__(self, spend_type):
        self.t = [0] * len(MEASURE_SQL)
        self.usd, self.credits = None, None
        self.spend = collections.defaultdict(spend_type)
        self.buckets, self.sessions = {}, set()
        self.first, self.last = None, None
        self.pre = [0, 0]            # whole pieces: round trips and tokens before the window

    def add(self, row, base, family, sid, bucket=None, points=0.0):
        t = self.t
        for i in SUMMED:
            t[i] += row[base + i] or 0
        usd, credits = row[base + USD], row[base + CREDITS]
        if usd is not None:
            self.usd = (self.usd or 0.0) + usd
        if credits is not None:
            self.credits = (self.credits or 0.0) + credits
        self.spend[family].add({'calls': row[base + TRIPS], 'unpriced_calls': row[base + UNPRICED] or 0,
                                'api_proxy_usd': usd, 'glm_credits': credits})
        self.sessions.add(sid)
        first, last = row[base + len(MEASURE_SQL)], row[base + len(MEASURE_SQL) + 1]
        if first is not None and (self.first is None or first < self.first):
            self.first = first
        if last is not None and (self.last is None or last > self.last):
            self.last = last
        if bucket is not None:
            slot = self.buckets.get(bucket)
            if slot is None:
                slot = self.buckets[bucket] = [0, 0, 0, 0, 0, 0, 0.0, 0.0]
            slot[0] += row[base + TRIPS]
            slot[1] += row[base + FRESH] or 0
            slot[2] += row[base + CACHE_READ] or 0
            slot[3] += row[base + CACHE_WRITE] or 0
            slot[4] += row[base + OUTPUT] or 0
            slot[5] += row[base + REASONING] or 0
            slot[6] += usd or 0.0
            slot[7] += points

    def tokens(self, cache=True):
        t = self.t
        return t[FRESH] + t[CACHE_WRITE] + t[OUTPUT] + t[REASONING] + (t[CACHE_READ] if cache else 0)


def _measure_of(acc, plan_, cost):
    if plan_['measure'] == 'trips':
        return acc.t[TRIPS]
    if plan_['measure'] == 'usd':
        return acc.usd or 0.0
    if plan_['measure'] == 'points':
        return (cost['families'].get(plan_['family']) or {}).get('points') or 0.0
    return acc.tokens(plan_['measure'] == 'tokens')


def _totals(acc, cost):
    t = acc.t
    out = {name: (round(t[i], 3) if i == MODEL_SECONDS else int(t[i])) for i, name in TOTAL_NAMES.items()}
    out.update(tokens=acc.tokens(), tokensNoCache=acc.tokens(False), sessions=len(acc.sessions), usd=acc.usd,
               credits=acc.credits, context=(t[CONTEXT] / t[CONTEXT_N]) if t[CONTEXT_N] else None,
               contextTrips=int(t[CONTEXT_N]), first=acc.first, last=acc.last, cost=cost)
    return out


class Fold:
    """Reads one window (or its whole pieces) and folds it by the request's dimensions."""

    def __init__(self, conn, lib, directory, plan_, window, rates):
        self.conn, self.lib, self.dir, self.plan = conn, lib, directory, plan_
        self.f, self.t = window
        self.rates = rates
        self.spend = lib.usage.Spend
        self.rows, self.cells, self.columns = {}, {}, {}
        self.total = Acc(self.spend)
        self.infos = {dim: {} for dim in DIMENSIONS}
        self.session_tokens = {}
        self.peaks = collections.defaultdict(dict)     # bucket → {session: tokens}
        self.flags = collections.Counter()             # bucket → round trips over 15 minutes
        self.span = {}                                 # session → [first bucket, last bucket]
        programs = plan_['programs']
        self.program_set = set(programs) if isinstance(programs, list) else None
        self.shape = programs if programs in ('quick', 'full') else None
        self.filters = {dim: set(values) for dim, values in plan_['filters'].items()}
        self.session_filters = [d for d in self.filters if d not in EXTRA_SQL and d not in ('provider', 'family')]
        self.call_filters = [d for d in self.filters if d not in self.session_filters]
        dims = list(dict.fromkeys(plan_['group'] + list(self.filters)))
        self.extras = [d for d in EXTRA_SQL if d in dims]
        self.family = lib.posture.spend_family

    # ---- which sessions the request selects (the program choice and the filters that a session decides)
    def selects(self, e):
        if self.program_set is not None and e['program'] not in self.program_set:
            return False
        if self.shape is not None and (self.dir.shapes.get(e['program']) or ('',))[0] != self.shape:
            return False
        for dim in self.session_filters:
            if self.value(dim, e, None, None)[0] not in self.filters[dim]:
                return False
        return True

    def value(self, dim, e, extra, family):
        """(key, tag) of one dimension for a session entry and a row's call-level columns."""
        info = self.infos[dim]
        if dim == 'program':
            return e['program'], 'value'
        if dim == 'shape':
            key = (e['shape'] or '~none') + ('+grown' if e['grown'] else '')
            return key, (MISSING if not e['shape'] else 'value')
        if dim == 'line':
            line, basis = e['line'], e['basis']
            if not self.dir.lines_ok:
                return '~unlabelled', MISSING
            if line is None:
                return '~unplaced' + SEP + (basis or 'not labelled'), MISSING
            if line == self.lib.lines.WHOLE:
                return '~whole', 'whole'
            if line == self.lib.lines.SEVERAL:
                info.setdefault('~several', set()).add(e['serves'] or '')
                return '~several', 'several'
            key = (e['root'] or '') + SEP + line
            if key not in info:
                info[key] = {'root': e['root'], 'line': line, 'program': e['program'], 'basis': basis}
            return key, 'value'
        if dim == 'kind':
            return e['kind'], (MISSING if e['kind'] == 'unknown' else 'value')
        if dim == 'component':
            if not self.dir.lines_ok:
                return '~unlabelled', MISSING
            if e['component'] is None:
                return '~unnamed' + SEP + e['kind'], MISSING
            key = SEP.join((e['root'] or '', e['line'] or '', e['kind'], e['component']))
            if key not in info:
                info[key] = {'root': e['root'], 'line': e['line'], 'kind': e['kind'], 'component': e['component'],
                             'program': e['program']}
            return key, 'value'
        if dim == 'row':
            return (e['row'] or '~none'), (MISSING if not e['row'] else 'value')
        if dim == 'role':
            role = e['role'] or 'unknown'
            return role, (MISSING if role == 'unknown' else 'value')
        if dim == 'session':
            return (e['id'] or '~none'), ('value' if e['id'] else MISSING)
        if dim == 'backend':
            return (e['backend'] or '~none'), (MISSING if not e['backend'] else 'value')
        if dim == 'provider':
            return (extra['provider'] or '~none'), (MISSING if not extra['provider'] else 'value')
        if dim == 'family':
            return family, 'value'
        if dim == 'account':
            account = extra['account']
            unknown = not account or account == 'unknown'
            return family + SEP + ('' if unknown else account), (MISSING if unknown else 'value')
        if dim == 'leg':
            segment = extra['leg'] or ''
            number = segment.rsplit('#', 1)[-1] if '#' in segment else ''
            return (number if number.isdigit() else '~none'), ('value' if number.isdigit() else MISSING)
        if dim == 'hour':
            return f"{int(extra['hour'] or 0):02d}", 'value'
        raw = extra[dim]                               # model, level, phase
        return (raw if raw else '~none'), (MISSING if not raw else 'value')

    def sql(self, pieces, ids):
        """Weighted totals through the shared seam; historical bucket and filter detail is daily."""
        cols = ''.join(f', {EXTRA_SQL[name]}' for name in self.extras)
        group = ''.join(f', {4 + i}' for i in range(len(self.extras) + (1 if pieces else 0)))
        where = 'c.timestamp < :t' if pieces else 'c.timestamp >= :f AND c.timestamp < :t'
        if ids is not None:
            where = 'c.session_id IN (SELECT value FROM json_each(:ids)) AND ' + where
        return (f'SELECT CAST((min(max({START}, :lo), :hi) - :t0) / :size AS INTEGER), c.session_id, c.provider{cols}'
                + (', c.timestamp < :f' if pieces else '') + ', ' + ', '.join(MEASURE_SQL)
                + f', min(c.first_at), max(c.last_at) FROM {totals_source(self.conn)} c WHERE {where} '
                f'GROUP BY 1, 2, 3{group}')

    def run(self, grid, *, pieces=False, ids=None, charts=True, collect_base=False):
        """Fold one read. `grid` is (t0, size, count, lo): the bucket origin, width, count and the clamp's floor."""
        t0, size, count, lo = grid
        args = {'f': self.f, 't': self.t, 't0': t0, 'size': size, 'lo': lo, 'hi': self.t - 0.001,
                'off': _offset(self.t)}
        if ids is not None:
            args['ids'] = json.dumps(sorted(ids))
        extras, n = self.extras, len(self.extras)
        base = 3 + n + (1 if pieces else 0)
        group, rates, want = self.plan['group'], self.rates, self.plan['family']
        entry, selects, value, family_of = self.dir.entry, self.selects, self.value, self.family
        chosen = {}
        base_spend = collections.defaultdict(self.spend) if collect_base else None
        base_programs = {} if collect_base else None
        base_tokens = 0
        for row in self.conn.execute(self.sql(pieces, ids), args):
            sid = row[1]
            ok = chosen.get(sid)
            e = entry(sid)
            if ok is None:
                ok = chosen[sid] = selects(e)
            if not ok:
                continue
            family = family_of(row[2], split_other=True)
            extra = {'provider': row[2]}
            for i, name in enumerate(extras):
                extra[name] = row[3 + i]
            if any(value(dim, e, extra, family)[0] not in self.filters[dim] for dim in self.call_filters):
                continue
            bucket = min(max(int(row[0]), 0), count - 1)
            points = 0.0
            if want == family and (rate := rates.get(family)):
                basis = row[base + (USD if rate['basis'] == 'api_proxy_usd' else CREDITS)]
                points = (basis or 0.0) * rate['points_per_unit']
            key, tag = value(group[0], e, extra, family)
            acc = self.rows.get(key)
            if acc is None:
                acc = self.rows[key] = Acc(self.spend)
                self.infos.setdefault('~tags', {})[key] = tag
            acc.add(row, base, family, sid, bucket if charts else None, points)
            self.total.add(row, base, family, sid, bucket if charts else None, points)
            tokens = sum(row[base + i] or 0 for i in (FRESH, CACHE_READ, CACHE_WRITE, OUTPUT, REASONING))
            if collect_base:
                base_spend[family].add({'calls': row[base + TRIPS], 'unpriced_calls': row[base + UNPRICED] or 0,
                                        'api_proxy_usd': row[base + USD], 'glm_credits': row[base + CREDITS]})
                slot = base_programs.setdefault(e['program'], [0, 0, set()])
                slot[0] += row[base + TRIPS]
                slot[1] += tokens
                slot[2].add(sid)
                base_tokens += tokens
            if pieces and row[3 + n]:
                for target in (acc, self.total):
                    target.pre[0] += row[base + TRIPS]
                    target.pre[1] += tokens
            if len(group) == 2:
                pkey, ptag = value(group[1], e, extra, family)
                cell = self.cells.get((key, pkey))
                if cell is None:
                    cell = self.cells[key, pkey] = Acc(self.spend)
                cell.add(row, base, family, sid, bucket if charts else None, points)     # its buckets: the pivot's split
                column = self.columns.get(pkey)
                if column is None:
                    column = self.columns[pkey] = Acc(self.spend)
                    self.infos.setdefault('~ptags', {})[pkey] = ptag
                column.add(row, base, family, sid)
            self.session_tokens[sid] = self.session_tokens.get(sid, 0) + tokens
            if charts:
                peak = self.peaks[bucket]
                peak[sid] = peak.get(sid, 0) + tokens
                if row[base + LONG]:
                    self.flags[bucket] += row[base + LONG]
                span = self.span.get(sid)
                if span is None:
                    self.span[sid] = [bucket, bucket]
                else:
                    span[0], span[1] = min(span[0], bucket), max(span[1], bucket)
        if collect_base:
            self.collected_base = {'spend': base_spend, 'programs': base_programs, 'tokens': base_tokens}
        return self


# ------------------------------------------------------------------------------------------------ labels

class Labels:
    """A key of one dimension → what the pane shows for it; what is missing keeps its own plain name."""

    def __init__(self, lib, directory, names, fold):
        self.lib, self.dir, self.names, self.fold = lib, directory, names, fold

    def program(self, key):
        if key.startswith('lane:'):
            return self.lib.usage.lane_title(key[5:])
        return self.names.get(key) or 'Title unavailable'

    def root(self, root):
        """A line's own program: a handle's title, else the ledger's name for a job or a conversation."""
        if not root:
            return 'no program'
        if root in self.names:
            return self.names[root]
        return _short(self.dir.root_names.get(root) or root, 90)

    def of(self, dim, key, tag):
        families = _family_names()
        info = self.fold.infos[dim].get(key)
        out = {'key': key, 'tag': tag, 'label': key, 'detail': None}
        if dim == 'program':
            shape = self.dir.shapes.get(key)
            out.update(label=self.program(key), detail=None if key.startswith('lane:') else key,
                       shape=shape[0] if shape else None, grown=bool(shape and shape[1] and shape[0] == 'full'))
        elif dim == 'shape':
            name = key.replace('+grown', '')
            out['label'] = {'~none': 'not labelled', 'quick': 'quick programs', 'full': 'full programs',
                            'job': 'Manager jobs', 'manager': 'Manager conversations', 'session': 'one-session programs',
                            'lane': 'lanes', 'unattributed': 'unattributed', 'none': 'no program'}.get(name, name)
            if key.endswith('+grown'):
                out.update(label='full programs · ⇧ grown from quick', detail='launched quick, past both bounds')
        elif dim == 'line':
            if key == '~unlabelled':
                out.update(label='not labelled', detail=self.dir.lines_note)
            elif key.startswith('~unplaced'):
                basis = key.split(SEP, 1)[1]
                out.update(label='unplaced', detail=basis.replace('unplaced: ', '').replace('helper: its parent is unplaced',
                                                                                          'helper of unplaced work'))
            elif key == '~whole':
                out.update(label='program-wide', detail='Conductors and pre-pass bases: they serve the whole program')
            elif key == '~several':
                served = sorted(s for s in (info or ()) if s)
                out.update(label='several units', detail=('serves ' + ' · '.join(served[:6]) + (' …' if len(served) > 6 else ''))
                           if served else 'serves several declared units')
            elif info:
                one = info['line'] == info['root']
                out.update(label=self.root(info['root']) if one else info['line'],
                           detail=(info['basis'] or 'one line') if one else self.root(info['root']),
                           program=info['program'], oneLine=one)
        elif dim == 'kind':
            out['label'] = key
        elif dim == 'component':
            if key == '~unlabelled':
                out.update(label='not labelled', detail=self.dir.lines_note)
            elif key.startswith('~unnamed'):
                out.update(label='(unnamed)', detail=key.split(SEP, 1)[1] + ' work whose title names no component')
            elif info:
                line = info['line']
                where = {None: 'unplaced', self.lib.lines.WHOLE: 'program-wide', self.lib.lines.SEVERAL: 'several units',
                         info['root']: None}.get(line, line)
                out.update(label=info['component'], program=info['program'],
                           detail=' · '.join(x for x in (info['kind'], where, self.root(info['root'])) if x))
        elif dim == 'row':
            out.update(label='no row' if key == '~none' else key, detail=self.lib.rows.get(key))
        elif dim == 'role':
            out['label'] = key
        elif dim == 'session':
            e = self.dir.entry(key)
            out.update(label=_short(e['title']) or key, program=e['program'],
                       detail=' · '.join(x for x in (key, e['role'], e['kind'], e['model']) if x))
        elif dim == 'family':
            out['label'] = families.get(key, key.removeprefix('provider:'))
        elif dim == 'account':
            family, account = key.split(SEP, 1)
            out['label'] = families.get(family, family.removeprefix('provider:')) + ' · ' + (account or 'account unknown')
        elif dim == 'leg':
            out.update(label='no leg' if key == '~none' else 'leg ' + str(int(key) + 1),
                       detail=None if key == '~none' else f'segment #{key} in the ledger')
        elif dim == 'hour':
            out.update(label=key + ':00', detail=ZONE)
        elif key == '~none':
            out['label'] = {'model': 'model unknown', 'level': 'level unknown', 'phase': 'no phase reading',
                            'provider': 'provider unknown', 'backend': 'backend unknown'}.get(dim, 'unknown')
        return out


# ------------------------------------------------------------------------------------------------ one answer

class Cache:
    """What stays true while the ledger's newest build stands: the directory, each window's base and each rate."""

    def __init__(self):
        self.asof = object()
        self.directory = None
        self.bases, self.rates = collections.OrderedDict(), {}
        self.burns = collections.OrderedDict()           # (origin, end, window end, cell, step) → the grid's subscription burn
        self.names, self.names_at = {}, 0.0
        self.cards = None                                # reused ProgramCards instance for title fallbacks

    def turn(self, asof):
        if asof != self.asof:
            self.asof, self.directory = asof, None
            self.bases.clear()
            self.rates.clear()
            self.burns.clear()


def _retention_key(conn):
    """Derive cache identity from the sole fold marks, not a second progress record."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='daily' AND type='table'").fetchone():
        return ()
    return tuple(conn.execute(
        "SELECT count(*),coalesce(sum(folded_call_count),0),coalesce(sum(folded_through),0) "
        "FROM sessions WHERE folded_through IS NOT NULL").fetchone())


def _newest_call(conn):
    """Newest round-trip timestamp across the daily-plus-detail seam via O(log N) index lookup."""
    has_view = conn.execute("SELECT 1 FROM sqlite_master WHERE type='view' AND name='usage_totals'").fetchone()
    if has_view:
        live = conn.execute(
            'SELECT c.timestamp FROM calls c LEFT JOIN sessions s ON s.id=c.session_id '
            'WHERE s.folded_through IS NULL OR c.timestamp>=s.folded_through '
            'ORDER BY c.timestamp DESC LIMIT 1'
        ).fetchone()
        daily = (conn.execute('SELECT max(last_call) FROM daily WHERE calls>0').fetchone()
                 if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='daily'").fetchone() else None)
        candidates = [row[0] for row in (live, daily) if row and row[0] is not None]
        return max(candidates) if candidates else None
    row = conn.execute('SELECT max(timestamp) FROM calls').fetchone()
    return row[0] if row else None


def _frontier(conn):
    """(asOf, how it is known, the build's completion, the newest round trip): the ledger's edge."""
    newest = _newest_call(conn)
    have = conn.execute("SELECT 1 FROM sqlite_master WHERE name='builds' AND type='table'").fetchone()
    row = conn.execute('SELECT until, completed_at FROM builds WHERE completed_at IS NOT NULL AND until IS NOT NULL '
                       'ORDER BY until DESC LIMIT 1').fetchone() if have else None
    if row:
        return row[0], 'build', row[1], newest
    return newest, 'newest round trip (no completed build recorded)', None, newest


def _pace(conn):
    """Seconds from one build's end to the next, measured: the median gap between the newest PACE_BUILDS completions.
    None with fewer than three (nothing to measure). What the ledger did, not what its timer is set to: a page that
    follows the ledger expects the next build this long after the last one."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='builds' AND type='table'").fetchone():
        return None
    ends = sorted(row[0] for row in conn.execute(
        'SELECT completed_at FROM builds WHERE completed_at IS NOT NULL AND until IS NOT NULL ORDER BY until DESC LIMIT ?',
        (PACE_BUILDS,)))
    gaps = [later - earlier for earlier, later in zip(ends, ends[1:]) if later > earlier]
    return round(statistics.median(gaps), 1) if len(gaps) >= 2 else None


def _base(conn, lib, directory, f, t):
    """The whole window whatever is selected: its totals by family (the CLI's window_total) and its programs."""
    spend, programs = collections.defaultdict(lib.usage.Spend), {}
    tokens = 0
    for sid, provider, trips, usd, credits, unpriced, tok in conn.execute(
            f'SELECT c.session_id, c.provider, sum(c.call_count), sum(c.api_proxy_usd), sum(c.glm_credits), '
            f'sum(c.unpriced_calls), sum({TOKENS}) FROM {totals_source(conn)} c '
            'WHERE c.timestamp >= ? AND c.timestamp < ? GROUP BY c.session_id, c.provider', (f, t)):
        row = {'calls': trips, 'unpriced_calls': unpriced or 0, 'api_proxy_usd': usd, 'glm_credits': credits}
        spend[lib.posture.spend_family(provider, split_other=True)].add(row)
        slot = programs.setdefault(directory.entry(sid)['program'], [0, 0, set()])
        slot[0] += trips
        slot[1] += tok or 0
        slot[2].add(sid)
        tokens += tok or 0
    return {'spend': spend, 'programs': programs, 'tokens': tokens}


def _fast_program_names(conn, handles, cache):
    """Same title precedence as oc_view_usage.program_names (roots -> card -> history -> ledger programs),
    without invoking program_index() -> program_cards.pauses() -> meta.overview() or uncached NTFS card scans."""
    import oc_view_find
    from oc_running import program_handle
    from program_cards import core_of, program_title
    from app_room_hub import get_hub

    def words(title, handle):
        name = program_title(str(title or ''))
        if (name.casefold() in {'(untitled)', 'untitled', 'name unavailable', 'title unavailable'}
                or program_handle(name) == handle or name.startswith(('job:', 'session:', 'manager:'))):
            return ''
        return ' '.join(name.split())

    names = {key: words(name, key) for raw, name in conn.execute('SELECT id, name FROM programs')
             if (key := program_handle(raw) or raw) in handles}
    cores = {}
    for handle in handles:
        try:
            cores[core_of(handle)] = handle
        except ValueError:
            continue
    if cores:
        roots = oc_view_find.cached_roots()
        need_card = []
        for core, handle in cores.items():
            title = (roots.get(core) or {}).get('title')
            if title:
                if name := words(title, handle):
                    names[handle] = name
                continue
            need_card.append(core)
        need_history = []
        if need_card:
            program_names = get_hub().snapshot().program_names
            for core in need_card:
                title = program_names.get(core)
                if title:
                    if name := words(title, cores[core]):
                        names[cores[core]] = name
                    continue
                need_history.append(core)
        if need_history:
            history, _ = oc_view_find.read_history()
            for core in need_history:
                title = (history.get(core) or {}).get('title')
                if title:
                    if name := words(title, cores[core]):
                        names[cores[core]] = name
    return {handle: names.get(handle) or 'Title unavailable' for handle in handles}


def _names(conn, lib, cache, handles, clock, refresh):
    """Program titles from the boom's saved index (program_names), kept NAMES_SECONDS; a failed read keeps handles."""
    if refresh or clock() - cache.names_at > NAMES_SECONDS:
        cache.names, cache.names_at = {}, clock()
    missing = {h for h in handles if h not in cache.names}
    if missing:
        try:
            fn = getattr(lib.usage, 'program_names', None)
            if getattr(fn, '__module__', None) == 'oc_view_usage' and getattr(fn, '__qualname__', None) == 'program_names':
                cache.names.update(_fast_program_names(conn, missing, cache))
            else:
                cache.names.update(fn(conn, missing))
        except Exception:  # noqa: BLE001 — a title index that cannot be read never fails the numbers
            for handle in missing:
                cache.names.setdefault(handle, None)
    return cache.names


def _split(cells, keep_series, kept, with_points, label):
    """The pivot bucket by bucket, for the timeline's pop-up: each series of the timeline (the kept ones, and "~other"
    for the rest, as the timeline folds them) in each bucket, by every column it has there. A column is an index: into
    the pivot's kept columns first, then into `more`, the columns the pivot table folds away (a bar names its own
    largest parts, whatever the window's largest are). Sparse: one entry [bucket, column, round trips, tokens, cache
    read, usd(, points)] where there is anything, ordered. Summed over the buckets, a kept series' entries of a kept
    column are that pivot cell. Left out, with a note, past SPLIT_LIMIT (a huge request must still fit the wire)."""
    index = {key: n for n, key in enumerate(kept)}
    more, per = [], {}
    for (row_key, column_key), cell in cells.items():
        if not cell.buckets:
            continue
        mine = per.setdefault(row_key if row_key in keep_series else '~other', {})
        column = index.get(column_key)
        if column is None:
            column = index[column_key] = len(index)
            more.append(column_key)
        for bucket, slot in cell.buckets.items():
            entry = mine.get((bucket, column))
            if entry is None:
                entry = mine[bucket, column] = [0, 0, 0, 0.0, 0.0]
            entry[0] += slot[0]
            entry[1] += slot[1] + slot[2] + slot[3] + slot[4] + slot[5]
            entry[2] += slot[2]
            entry[3] += slot[6]
            entry[4] += slot[7]
    entries = sum(len(mine) for mine in per.values())
    if entries + 8 * len(more) > SPLIT_LIMIT:
        return {'split': None, 'splitNote': f'{entries:,} bucket by column values of {len(index):,} columns are too many to send: '
                                            'a wider bucket or a shorter window brings the split back'}
    fields = ['bucket', 'column', 'trips', 'tokens', 'cacheRead', 'usd'] + (['points'] if with_points else [])
    names = [{name: of[name] for name in ('key', 'label', 'detail', 'tag')} for of in map(label, more)]
    return {'split': {'fields': fields, 'more': names, 'series': {
        key: [[bucket, column, v[0], v[1], v[2], round(v[3], 6)] + ([round(v[4], 6)] if with_points else [])
              for (bucket, column), v in sorted(mine.items())] for key, mine in per.items()}}, 'splitNote': None}


def _dense(acc, count, with_points):
    out = {name: [0] * count for name in SERIES if with_points or name != 'points'}
    for bucket, slot in acc.buckets.items():
        for i, name in enumerate(SERIES):
            if name == 'usd':
                out[name][bucket] = round(slot[i], 6)
            elif name == 'points':
                if with_points:
                    out[name][bucket] = round(slot[i], 6)
            else:
                out[name][bucket] = slot[i]
    return out


def _merge(target, acc):
    for i in SUMMED:
        target.t[i] += acc.t[i]
    for name in ('usd', 'credits'):
        if getattr(acc, name) is not None:
            setattr(target, name, (getattr(target, name) or 0.0) + getattr(acc, name))
    for family, spend in acc.spend.items():
        target.spend[family].add({'calls': spend.calls, 'unpriced_calls': spend.unpriced_calls,
                                  'api_proxy_usd': spend.api_proxy_usd, 'glm_credits': spend.glm_credits})
    target.sessions |= acc.sessions
    target.pre[0] += acc.pre[0]
    target.pre[1] += acc.pre[1]
    for bucket, slot in acc.buckets.items():
        mine = target.buckets.setdefault(bucket, [0, 0, 0, 0, 0, 0, 0.0, 0.0])
        for i, value in enumerate(slot):
            mine[i] += value
    for edge, pick in (('first', min), ('last', max)):
        theirs = getattr(acc, edge)
        if theirs is not None:
            setattr(target, edge, theirs if getattr(target, edge) is None else pick(getattr(target, edge), theirs))


# ------------------------------------------------------------------------------------------------ subscription burn

BURN_LEAD = 86400            # readings and calls this long before the grid: the slow lens's day and the tail's rate
BURN_CELLS = ((8 * 86400, 900), (45 * 86400, 3600), (None, 21600))   # a grid spanning up to → the cell, in seconds
BURN_STEP = 60               # calls and readings meet at one-minute steps (five-minute steps would save a month's read 8% and
                             # call a fast meter's movement "outside" when both of its readings fall in one step)
BURN_OVER = 100.0            # a window that lands over this runs out before its reset
BURN_KEPT = 8                # burns kept while a build stands (one per grid; an earlier view also keeps the edge's, for `now`)
BURN_GONE = 86400            # a window read this much less recently than its account's freshest one is no longer reported
READINGS_OK = ('ok', 'manual')            # a reading that was read; stale, auth_needed, refresh_triggered … were not
NORMALIZED = 'oc.sh usage --json'         # the source whose stored reading carries a window's whole description
ENROLLED = 'enrolled'                     # an account origin: the label is a login (Claude, ChatGPT) and never merges


def _burn_meters(conn, lib, lo, hi):
    """Every window and balance with a reading in [lo, hi]: what it is and its readings that were read, oldest first.
    What a reading is — its meter kind, window kind, parent window, rollup and budget period — comes from the v6 typed
    columns; a row written before them (or by an older fixture) is classified once by usage_db_store. No window name is
    ever sliced. The description is the newest normalized reading's, else the newest reading's."""
    _allocator_providers, usage_db_store = _scripts_modules()
    typed = ('meter_kind', 'window_kind', 'parent_window', 'rollup_kind', 'window_scope_model', 'budget_period_kind')
    columns = {row[1] for row in conn.execute('PRAGMA table_info(quota_readings)')}
    has_typed = all(name in columns for name in typed)
    extra = (', ' + ', '.join(typed)) if has_typed else ''
    meters = []
    marks = ', '.join('?' * len(READINGS_OK))
    for provider, account, window, newest in conn.execute(
            'SELECT provider, account, window, max(observed_at) FROM quota_readings WHERE observed_at >= ? '
            'AND observed_at <= ? GROUP BY 1, 2, 3', (lo, hi)).fetchall():
        if provider is None or account is None or window is None:
            continue
        where, args = 'provider = ? AND account = ? AND window = ? AND observed_at >= ? AND observed_at <= ?', (provider, account, window, lo, hi)
        row = conn.execute(f'SELECT raw, unit, limit_value{extra} FROM quota_readings WHERE {where} AND source = ? '
                           'ORDER BY observed_at DESC LIMIT 1', args + (NORMALIZED,)).fetchone()
        normalized = row is not None
        if row is None:
            row = conn.execute(f'SELECT raw, unit, limit_value{extra} FROM quota_readings WHERE {where} '
                               'ORDER BY observed_at DESC LIMIT 1', args).fetchone()
        try:
            raw = json.loads(row[0] or '{}')
        except ValueError:
            raw = {}
        raw = raw if isinstance(raw, dict) else {}
        if has_typed and row[3] is not None:
            meter_kind, window_kind, parent_window, rollup_kind, window_scope_model, budget_period_kind = row[3:9]
        else:   # a pre-v6 database, or a row a build wrote before the typed columns: the store classifies it once
            stored = usage_db_store.classify_quota_window(provider, window, raw)
            meter_kind, window_kind, parent_window = stored['meter_kind'], stored['window_kind'], stored['parent_window']
            rollup_kind, window_scope_model = stored['rollup_kind'], stored['window_scope_model']
            budget_period_kind = stored['budget_period_kind']
        balance = meter_kind == 'balance'
        what = raw.get('balance' if balance else 'window')
        what, who = what if isinstance(what, dict) else {}, raw.get('account') if isinstance(raw.get('account'), dict) else {}
        data = raw.get('provider_data') if isinstance(raw.get('provider_data'), dict) else {}
        if balance:
            points = [(float(at), -float(left), None) for at, left in conn.execute(
                f'SELECT observed_at, remaining FROM quota_readings WHERE {where} AND remaining IS NOT NULL '
                f'AND status IN ({marks}) ORDER BY observed_at', args + READINGS_OK)]
        else:
            points = [(float(at), float(used), None if resets is None else float(resets)) for at, used, resets in conn.execute(
                f'SELECT observed_at, used_percent, resets_at FROM quota_readings WHERE {where} AND used_percent IS NOT NULL '
                f'AND status IN ({marks}) ORDER BY observed_at', args + READINGS_OK)]
        seconds = what.get('seconds') if type(what.get('seconds')) in (int, float) else None
        model = what.get('model') if isinstance(what.get('model'), str) and what.get('model') else window_scope_model
        meters.append({
            'provider': str(provider), 'account': str(account), 'window': str(window), 'balance': balance, 'points': points,
            'rank': (normalized, newest), 'label': what.get('label') or str(window), 'kind': what.get('kind'),
            'model': model, 'scope': what.get('scope'), 'window_kind': window_kind, 'parent_window': parent_window,
            'rollup_kind': rollup_kind, 'budget_period_kind': budget_period_kind,
            'seconds': seconds or (lib.posture.period_hours(str(window)) or 0) * 3600 or None,
            'unit': row[1] or what.get('unit'), 'limit': row[2], 'resolution': what.get('percent_resolution'),
            'estimated': bool(raw.get('estimated')), 'origin': who.get('origin'), 'plan': who.get('plan'),
            'sources': [p for p in (data.get('opencode_providers') or []) if isinstance(p, str)]})
    return meters


def _burn_accounts(lib, meters):
    """The meters as accounts, one per subscription: (accounts, merged, skipped). A discovered `default` is the provider's
    one file account when exactly one other label has readings and no label of that provider is an enrolled login; a
    ledger estimate joins its family's one metered account. Left out, and said: a product-scope window whose base window is
    there (the same meter), a window no longer reported, a balance beside windows, and a second balance."""
    labels, merged, skipped = {}, [], []
    for m in meters:
        labels.setdefault(m['provider'], {}).setdefault(m['account'], []).append(m['origin'])
    alias = {}
    for provider, found in labels.items():
        others = [label for label in found if label != 'default']
        if 'default' in found and len(others) == 1 and not any(ENROLLED in origins for origins in found.values()):
            alias[provider, 'default'] = others[0]
            merged.append({'provider': provider, 'labels': sorted(['default', others[0]]), 'as': others[0],
                           'why': 'the same meter under two labels'})
    accounts = {}
    for m in meters:
        label = alias.get((m['provider'], m['account']), m['account'])
        acct = accounts.get((m['provider'], label))
        if acct is None:
            acct = accounts[m['provider'], label] = {'provider': m['provider'], 'account': label, 'labels': set(), 'windows': {},
                                                     'balances': {}, 'rank': (False, -1.0), 'origin': None, 'plan': None, 'sources': []}
        acct['labels'].add(m['account'])
        if m['rank'] > acct['rank'] or (m['plan'] and not acct['plan']):
            acct.update(rank=max(m['rank'], acct['rank']), origin=m['origin'] or acct['origin'], plan=m['plan'] or acct['plan'])
        acct['sources'] = acct['sources'] or m['sources']
        slot = acct['balances' if m['balance'] else 'windows']
        mine = slot.get(m['window'])
        if mine is None:
            slot[m['window']] = dict(m)
        else:                                                # two labels of one meter: every reading, the better description
            points = sorted(mine['points'] + m['points'])
            mine.update(m if m['rank'] > mine['rank'] else {}, points=points)
    allocator_providers, _store = _scripts_modules()
    meter_families, call_families = allocator_providers.meter_families(), allocator_providers.call_families()
    for acct in accounts.values():
        if acct['provider'] == 'ledger':
            acct['providers'] = list(acct['sources'])
            acct['family'] = next((call_families[p] for p in acct['providers'] if p in call_families), acct['account'])
        else:
            acct['family'] = meter_families.get(acct['provider']) or acct['provider']
            acct['providers'] = [p for p, family in call_families.items() if family == acct['family']]
    by_family = collections.defaultdict(list)
    for acct in accounts.values():
        by_family[acct['family']].append(acct)
    for family, members in by_family.items():
        real = [a for a in members if a['provider'] != 'ledger']
        if len(real) != 1:
            continue
        for estimate in [a for a in members if a['provider'] == 'ledger']:
            for name, window in estimate['windows'].items():
                if name in real[0]['windows']:
                    skipped.append({'provider': 'ledger', 'account': estimate['account'], 'window': name,
                                    'why': 'the subscription’s own meter is read for this window'})
                else:
                    real[0]['windows'][name] = window
            real[0]['providers'] = sorted(set(real[0]['providers']) | set(estimate['providers']))
            merged.append({'provider': 'ledger', 'labels': [estimate['account']], 'as': real[0]['provider'] + ':' + real[0]['account'],
                           'why': 'the ledger’s estimate of the same subscription'})
            del accounts['ledger', estimate['account']]
    for acct in accounts.values():
        windows = acct['windows']
        for name in [n for n, w in windows.items() if not w['points']]:
            skipped.append({'provider': acct['provider'], 'account': acct['account'], 'window': name, 'why': 'no reading in this span could be read'})
            del windows[name]
        for name in [n for n, w in windows.items()
                     if w.get('rollup_kind') == 'product_alias' and w.get('parent_window') and w['parent_window'] in windows]:
            skipped.append({'provider': acct['provider'], 'account': acct['account'], 'window': name,
                            'why': 'the same meter as ' + windows[name]['parent_window']})
            del windows[name]
        freshest = max((w['points'][-1][0] for w in windows.values()), default=None)
        for name in [n for n, w in windows.items() if freshest - w['points'][-1][0] > BURN_GONE]:
            skipped.append({'provider': acct['provider'], 'account': acct['account'], 'window': name,
                            'why': 'not reported since ' + _iso(windows[name]['points'][-1][0])})
            del windows[name]
        balances = {n: b for n, b in acct['balances'].items() if b['points']}
        keep = None
        if not windows and balances:
            keep = max(balances, key=lambda n: (balances[n]['kind'] == 'prepaid', balances[n]['points'][-1][0]))
        for name, balance in acct['balances'].items():
            if name != keep:
                skipped.append({'provider': acct['provider'], 'account': acct['account'], 'window': name,
                                'why': ('a ' + str(balance['kind'] or 'balance').replace('_', ' ') + ' beside its windows') if windows
                                else 'no reading in this span could be read' if not balance['points'] else 'another balance of the same account'})
        acct['balance'] = balances[keep] if keep else None
    return [a for a in accounts.values() if a['windows'] or a['balance']], merged, skipped


def _burn_since(conn, lib, families, before):
    """For families with calls and no reading in the span: when a meter of theirs was last read (None: never)."""
    allocator_providers, _store = _scripts_modules()
    meter_families, call_families = allocator_providers.meter_families(), allocator_providers.call_families()
    marks, out = ', '.join('?' * len(READINGS_OK)), {}
    for provider, account in conn.execute('SELECT DISTINCT provider, account FROM quota_readings').fetchall():
        if provider is None or account is None:
            continue
        family = meter_families.get(provider) or provider
        if provider == 'ledger':
            row = conn.execute('SELECT raw FROM quota_readings WHERE provider = ? AND account = ? ORDER BY observed_at DESC LIMIT 1',
                               (provider, account)).fetchone()
            try:
                sources = ((json.loads(row[0] or '{}').get('provider_data') or {}).get('opencode_providers') or []) if row else []
            except (ValueError, AttributeError):
                sources = []
            family = next((call_families[p] for p in sources if p in call_families), account)
        if family not in families:
            continue
        last = conn.execute(f'SELECT max(observed_at) FROM quota_readings WHERE provider = ? AND account = ? AND observed_at < ? '
                            f'AND status IN ({marks})', (provider, account, before) + READINGS_OK).fetchone()[0]
        if last is not None and (out.get(family) is None or last > out[family]):
            out[family] = last
    return out


def _burn_spread(points, steps, values, trips, grid, resolution, segments):
    """One window's burn, the meter's own movement placed in time: (periods, facts). Inside one reset period (segments:
    usage_db_quota._segments), between two readings that differ the movement is shared over this window's calls in between
    by their value, each at its start step; with no call in between it is spread evenly and counted outside the ledger.
    Calls since the newest movement are provisional: their value at the rate of the span's last day (points moved by
    value), never more than one meter step in all; without a rate (under three steps moved in that day) they get no
    number and are counted as pending. A period's cells are {cell: [metered, provisional, outside]} and add up to the
    meter's movement in it; nothing is carried across a reset and nothing is negative. `steps` (sorted) with `values` and
    `trips` are the window's own traffic; grid is (step seconds, cell seconds, origin, first step, last step, span end)."""
    step, cell, origin, lo, hi, end = grid
    prefix = [0.0]
    for value in values:
        prefix.append(prefix[-1] + value)
    periods, smallest, moves, k_points, k_value = [], resolution or None, 0, 0.0, 0.0
    rate = pending = None
    parts = segments(points)
    for number, segment in enumerate(parts):
        cells = {}

        def add(at_step, kind, amount):
            slot = cells.get((at_step * step - origin) // cell)
            if slot is None:
                slot = cells[(at_step * step - origin) // cell] = [0.0, 0.0, 0.0]
            slot[kind] += amount
        anchor = segment[0]
        for point in segment[1:]:
            delta = point[1] - anchor[1]
            if delta <= 1e-9:
                continue
            a = max(int(anchor[0] // step) + 1, lo)
            b = min(max(int(point[0] // step), a), hi)
            i0, i1 = bisect.bisect_left(steps, a), bisect.bisect_right(steps, b)
            weight = prefix[i1] - prefix[i0]
            if weight > 0:
                for i in range(i0, i1):
                    if values[i]:
                        add(steps[i], 0, delta * values[i] / weight)
                if point[0] >= end - BURN_LEAD:
                    k_points += delta
                    k_value += weight
            elif b >= a:
                share = delta / (b - a + 1)
                for at in range(a, b + 1):
                    add(at, 2, share)
            moves += 1
            smallest = delta if smallest is None else min(smallest, delta)
            anchor = point
        if number == len(parts) - 1:                         # the tail: calls since the newest movement of the newest period
            i0 = bisect.bisect_left(steps, max(int(anchor[0] // step) + 1, lo))
            tail = prefix[-1] - prefix[i0]
            cap = smallest or 1.0
            rate = k_points / k_value if k_value > 0 and k_points >= 3 * cap else None
            if tail > 0:
                if rate is not None:
                    scale = min(1.0, cap / (tail * rate))
                    for i in range(i0, len(steps)):
                        if values[i]:
                            add(steps[i], 1, values[i] * rate * scale)
                else:
                    pending = {'trips': int(sum(trips[i0:])), 'value': round(tail, 4)}
        periods.append({'from': segment[0][0], 'usedAtStart': segment[0][1], 'resetsAt': segment[-1][2],
                        'cells': [[index] + [round(v, 5) for v in slot] for index, slot in sorted(cells.items())]})
    return periods, {'step': smallest, 'rate': rate, 'pending': pending, 'moves': moves}


def _burn_newest(conn, provider, labels, window, edge, *, is_balance=False):
    """One window's (or balance's) newest reading that was read at or before `edge`, under any of its account's labels,
    however old: (moment, percent used or dollars left, reset time) or None. One step back on the window's own index."""
    marks, column = ', '.join('?' * len(READINGS_OK)), 'remaining' if is_balance else 'used_percent'
    best = None
    for label in sorted(labels):
        row = conn.execute(
            f'SELECT observed_at, {column}, resets_at FROM quota_readings WHERE provider = ? AND account = ? AND window = ? '
            f'AND observed_at <= ? AND {column} IS NOT NULL AND status IN ({marks}) ORDER BY observed_at DESC LIMIT 1',
            (provider, label, window, edge) + READINGS_OK).fetchone()
        if row is not None and (best is None or row[0] > best[0]):
            best = row
    return best


def _now_of(pill, edge, stale_after, found=None):
    """A pill's `now`, its meter at the ledger's edge, from its own windows: each with its newest reading (`found`: window
    id → (moment, value, reset time), an earlier view's look-ups; without them the pill's own, a view that ends at the
    edge), a cash balance likewise. Only what was read in the day before the edge is a reading now, whatever the view's
    length: with none, `since` says when a meter of this subscription was last read (None: never)."""
    def newest(key, mine, value):
        row = (found or {}).get(key) or (mine['at'], mine[value], mine.get('resetsAt'))
        return {'at': row[0], value: row[1], **({} if value == 'remaining' else {'resetsAt': row[2]}), 'stale': edge - row[0] > stale_after}
    windows = [{'id': w['id'], 'label': w['label'], 'seconds': w['seconds'], 'unit': w['unit'], 'limit': w['limit'], 'model': w['model'],
                'estimated': w['estimated'], **newest(w['id'], w['reading'], 'used')} for w in pill['windows']]
    balance = pill.get('balance')
    left = balance and {'id': balance['id'], 'label': balance['label'], 'kind': balance['kind'],
                        **newest('balance:' + balance['id'], balance['reading'], 'remaining')}
    out, read = {}, [w for w in windows if edge - w['at'] <= BURN_LEAD]
    if read:
        out['windows'] = read
    if left and edge - left['at'] <= BURN_LEAD:
        out['balance'] = left
    if not out:
        out['since'] = max([w['at'] for w in windows] + ([left['at']] if left else []), default=(pill.get('noMeter') or {}).get('since'))
    return out


def _burn_now(conn, lib, cache, tables, pills, sources, hi, asof):
    """Gives every pill its `now`: its subscription's meter at the ledger's edge (asof), the same whatever window the view
    shows, for the line under the pill: its windows (or cash balance) as read in the day before the edge, else `since`,
    when a meter of it was last read. A view that ends at the edge has it in its own newest readings. An earlier view
    takes it from the pills of a view ending at the edge (the last quarter-hour's grid, kept in Cache.burns like any other:
    one read per build), matched by key, else by family, account and model; where that view holds no reading of it, from
    its own windows' newest readings that were read, looked up to the edge (`sources`: (pill key, window id) → (provider,
    labels, window)). A family with no meter in the view that is read at the edge under pills this view does not have
    (each login its own) gets `split`, their names. Never a reading after the edge, never a write."""
    stale_after, metered = lib.posture.STALE_AFTER, 'quota_readings' in tables
    if asof is None or hi >= asof:
        for pill in pills:
            pill['now'] = _now_of(pill, hi, stale_after)
        return
    cell = BURN_CELLS[0][1]
    edge = _burn(conn, lib, cache, tables, (asof - cell, cell, 1), asof, asof)['pills']
    by_key, read = {p['key']: p for p in edge}, lambda p: 'windows' in p['now'] or 'balance' in p['now']  # noqa: E731
    for pill in pills:
        who = (pill['family'], pill['account'], (pill['model'] or '').lower())
        twin = by_key.get(pill['key']) or next((p for p in edge if (p['family'], p['account'], (p['model'] or '').lower()) == who), None)
        if twin is not None and read(twin):
            pill['now'] = twin['now']
        elif pill['windows'] or pill.get('balance'):             # not read in the edge's day: when it last was
            found = {name: _burn_newest(conn, provider, labels, window, asof, is_balance=is_balance)
                     for (key, name), (provider, labels, window, is_balance) in sources.items()
                     if key == pill['key']} if metered else {}
            pill['now'] = _now_of(pill, asof, stale_after, found)
        elif twin is not None:                                   # calls and no meter, then and now
            pill['now'] = twin['now']
        else:
            others = [p['name'] for p in edge if p['family'] == pill['family'] and read(p)]
            pill['now'] = {'split': others} if others else {
                'since': _burn_since(conn, lib, {pill['family']}, asof).get(pill['family']) if metered else None}


# @beacon[
#   id=opc-pane@_burn,
#   slice_labels=opc-pane,opc-usage-store,opc-provider-billing,
#   kind=ast,
#   comment=The subscription-burn layer of one Tokens view (the answer's burn, asked with burn true): one pill per thing that can be burned through, each account its own and a model-scoped window (Fable's weekly) a pill of its own, with the meter's own movement placed in time by the ledger's calls. Reads the meter readings stored in quota_readings from a day before the view's grid up to min(the window's end, asOf), each one's meter kind, window kind, parent window, rollup and budget period taken from the v6 typed columns (an untyped pre-v6 row classified once by usage_db_store.classify_quota_window, never a sliced window name), and one pass over the calls (value per start step by provider, billing account and model), then spreads each window's movement between two differing readings over that subscription's calls by value (_burn_spread; periods by usage_db_quota._segments; a gap with no call of ours is outside the ledger; calls since the newest movement are provisional, capped at one meter step, or pending without a rate). Cells are 15 min up to 8 days, 1 h up to 45, 6 h beyond, on New York's grid, listed per reset period with what was used at its start and its recorded reset time, so the page judges any granularity without asking again (tokens-core.js burnJudge). A cash balance is cells of dollars, a family with calls and no reading a pill with noMeter and list-price dollars only; a provider with one subscription gives it all its calls, a login (an enrolled account) only those carrying its label, and calls no login's label holds are listed unmatched, never given to a pill. Each pill's name, family and account order come from the one provider catalog (allocator_providers.subscription_family_display / account_display_order), never a hardcoded table. Every pill also carries now, its subscription's meter at the ledger's edge (burn.edge) whatever window the view shows, for the line under the pill (_burn_now: its windows or cash balance as read in the day before the edge, else since, when a meter of it was last read; a view that ends at the edge has it in its own newest readings, an earlier view takes it from the pills of a view ending at the edge, or looks its own windows' newest readings up to the edge). Never a reading after asOf or the edge, never a write. Kept in Cache.burns while the build stands.,
# ]
def _burn(conn, lib, cache, tables, grid, t, asof):
    """The view's subscription burn for its grid (t0, bucket seconds, count) ending at t; see the beacon above."""
    t0, _size, _count = grid
    off = _offset(t)
    cell, step = next(c for limit, c in BURN_CELLS if limit is None or t - t0 <= limit), BURN_STEP
    first = math.floor((t0 + off) / cell) * cell - off               # the view's first cell, on New York's grid
    lead = BURN_LEAD // cell
    origin, hi = first - lead * cell, (t if asof is None else min(t, asof))
    key = (origin, hi, t, cell, step)
    kept = cache.burns.get(key)
    if kept is not None:
        cache.burns.move_to_end(key)
        return kept
    posture, families = lib.posture, _family_names()
    allocator_providers, _store = _scripts_modules()
    fam_display = allocator_providers.subscription_family_display()
    family_order = tuple(fam_display)
    account_order = allocator_providers.account_display_order()
    count = max(lead + 1, math.ceil((t - origin) / cell))
    meters = _burn_meters(conn, lib, origin, hi) if 'quota_readings' in tables else []
    accounts, merged, skipped = _burn_accounts(lib, meters)
    feeders = collections.defaultdict(list)                          # call provider → the accounts its calls may burn
    for acct in accounts:
        acct['words'] = sorted({w['model'].lower() for w in acct['windows'].values() if w['model']})
        acct['series'] = {word: {} for word in [None] + acct['words']}
        acct['trips'] = acct['unpriced'] = 0
        acct['usd'] = {}
        for provider in acct['providers']:
            feeders[provider].append(acct)
    lo_step, hi_step, view_step = int(origin // step), int(math.ceil(t / step)) - 1, int(first // step)
    loose, unmatched = {}, {}                                        # families without a meter; calls no login's label holds
    for at, provider, label, model, usd, credits, cost, trips, unpriced in conn.execute(
            f"SELECT CAST({START} / :step AS INTEGER), c.provider, coalesce(c.billing_account, ''), coalesce(c.model, ''), "
            'sum(coalesce(c.api_proxy_usd, 0)), sum(coalesce(c.glm_credits, 0)), sum(coalesce(c.source_cost_usd, c.api_proxy_usd, 0)), '
            f'sum(c.call_count), sum(c.unpriced_calls) FROM {totals_source(conn)} c '
            'WHERE c.timestamp >= :lo AND c.timestamp < :t GROUP BY 1, 2, 3, 4', {'step': step, 'lo': origin, 't': t}):
        if at is None or not lo_step <= at <= hi_step:
            continue
        seen, index = at >= view_step, (at * step - origin) // cell
        fed = feeders.get(provider)
        if not fed:
            family = posture.spend_family(provider, split_other=True)
            slot = loose.setdefault(family, {'trips': 0, 'unpriced': 0, 'usd': {}})
        elif len(fed) == 1 and fed[0]['origin'] != ENROLLED:         # one subscription on this provider: its calls, whatever their label
            slot = fed[0]
        else:                                                        # logins: a call burns the one whose label it carries
            slot = next((a for a in fed if label in a['labels']), None)
            if slot is None:
                if seen:
                    miss = unmatched.setdefault((provider, label), [0, 0.0])
                    miss[0] += trips
                    miss[1] += usd
                continue
        if seen:
            slot['trips'] += trips
            slot['unpriced'] += unpriced or 0
        if usd:
            slot['usd'][index] = slot['usd'].get(index, 0.0) + usd
        if 'series' in slot:
            lowered = model.lower()
            for word in [None] + [w for w in slot['words'] if w in lowered]:
                mine = slot['series'][word].get(at)
                if mine is None:
                    slot['series'][word][at] = [usd, credits, cost, trips]
                else:
                    mine[0] += usd
                    mine[1] += credits
                    mine[2] += cost
                    mine[3] += trips
    stale_after = posture.STALE_AFTER
    shape = (step, cell, origin, lo_step, hi_step, hi)
    several = collections.Counter(acct['family'] for acct in accounts)

    def window(acct, w, column):
        series = acct['series'][w['model'].lower() if w['model'] else None]
        steps = sorted(at for at, v in series.items() if v[column] > 0)
        periods, facts = _burn_spread(w['points'], steps, [series[at][column] for at in steps], [series[at][3] for at in steps],
                                      shape, w['resolution'] if type(w['resolution']) in (int, float) else None, lib.quota._segments)
        return w['points'][-1], {
            'step': facts['step'], 'rate': None if facts['rate'] is None else {'pointsPerUnit': facts['rate'], 'unit': 'credits' if column == 1 else 'usd'},
            'pending': facts['pending'], 'periods': periods}

    def cells(usd):
        return [[index, round(value, 4)] for index, value in sorted(usd.items())]

    def source(acct, w):                                             # where a window's readings are stored: _burn_now's look-up
        return (w['provider'], (acct['labels'] if w['provider'] == acct['provider'] else {w['account']}),
                w['window'], bool(w['balance']))
    pills, sources = [], {}
    for acct in accounts:
        family, named = acct['family'], several[acct['family']] > 1 or acct['origin'] == ENROLLED
        title = (fam_display.get(family) or {}).get('short_name') or families.get(family) or family.removeprefix('provider:')
        base = {'key': family + (':' + acct['account'] if named else ''), 'family': family, 'account': acct['account'],
                'labels': sorted(acct['labels']), 'name': title + (' ' + acct['account'] if named else ''), 'model': None,
                'plan': acct['plan'], 'trips': acct['trips'], 'unpriced': acct['unpriced'], 'windows': []}
        own = [w for w in acct['windows'].values() if not w['model']]
        groups = {None: base}
        for name, w in sorted(acct['windows'].items(), key=lambda kv: (kv[1]['seconds'] or 0, kv[0])):
            pill = base
            if w['model'] and own:                                   # only that model's calls burn it: a pill of its own
                word = w['model'].lower()
                pill = groups.get(word)
                if pill is None:
                    pill = groups[word] = {**base, 'key': base['key'] + '/' + word, 'model': w['model'], 'windows': [],
                                           'name': w['model'] + ' ' + acct['account'] if named else title + ' ' + w['model'],
                                           'trips': int(sum(v[3] for at, v in acct['series'][word].items() if at >= view_step)), 'unpriced': None}
            newest, body = window(acct, w, 1 if family == 'glm' else 0)
            sources[pill['key'], name] = source(acct, w)
            pill['windows'].append({
                'id': name, 'label': w['label'], 'seconds': w['seconds'], 'unit': w['unit'] or 'percent', 'limit': w['limit'],
                'scope': w['scope'], 'model': w['model'], 'estimated': w['estimated'],
                'reading': {'at': newest[0], 'used': newest[1], 'resetsAt': newest[2], 'stale': hi - newest[0] > stale_after}, **body})
        if acct['balance'] is not None:
            w = acct['balance']
            newest, body = window(acct, w, 2)
            sources[base['key'], w['window']] = source(acct, w)
            base['balance'] = {'id': w.get('window_kind') or w['window'].partition(':')[2] or w['window'],
                               'label': w['label'], 'kind': w['kind'], 'unit': 'usd',
                               'reading': {'at': newest[0], 'remaining': -newest[1], 'stale': hi - newest[0] > stale_after}, **body}
        for pill in groups.values():
            if pill['windows'] and all(w['reading']['stale'] for w in pill['windows']) and not pill['model']:
                pill['usd'] = cells(acct['usd'])                     # a meter gone quiet: the list-price dollars stay known
            if pill['windows'] or pill.get('balance'):
                pills.append(pill)
    if loose:
        since = _burn_since(conn, lib, set(loose), origin) if 'quota_readings' in tables else {}
        for family, slot in loose.items():
            pills.append({'key': family, 'family': family, 'account': None, 'labels': [], 'model': None, 'plan': None,
                          'name': (fam_display.get(family) or {}).get('short_name') or families.get(family)
                                  or family.removeprefix('provider:'),
                          'trips': slot['trips'], 'unpriced': slot['unpriced'], 'windows': [],
                          'noMeter': {'since': since.get(family)}, 'usd': cells(slot['usd'])})

    def place(pill):
        family, account = pill['family'], pill['account'] or ''
        return (family_order.index(family) if family in family_order else len(family_order), family,
                account_order.index(account) if account in account_order else len(account_order), account,
                pill['model'] or '')
    pills.sort(key=place)
    _burn_now(conn, lib, cache, tables, pills, sources, hi, asof)    # each pill's meter at the ledger's edge, whatever the view
    burn = {'asOf': hi, 'edge': hi if asof is None else asof, 'cell': cell, 'step': step, 't0': origin, 'count': count, 'lead': lead, 'offset': off,
            'over': BURN_OVER, 'cold': lib.quota.STATE_COLD_BELOW, 'staleAfter': stale_after, 'pills': pills,
            'unmatched': [{'provider': provider, 'account': label, 'trips': trips, 'usd': round(usd, 4)}
                          for (provider, label), (trips, usd) in sorted(unmatched.items(), key=lambda kv: (-kv[1][0], kv[0]))],
            'merged': merged, 'skipped': skipped}
    cache.burns[key] = burn
    while len(cache.burns) > BURN_KEPT:
        cache.burns.popitem(last=False)
    return burn


# ------------------------------------------------------------------------------------------------ the Running list's gauges

GAUGE_PLAN = {'programs': 'all', 'filters': {}, 'group': ['program', 'role'], 'family': None, 'measure': 'tokens'}
# Only what may be running now is given: a program or lane with a round trip in the last GAUGE_PROGRAM_DAYS before the
# window's end, a session outside a program with one in the last GAUGE_SESSION_DAYS. A long range stays a small answer.
GAUGE_PROGRAM_DAYS, GAUGE_SESSION_DAYS = 7, 3


def _outside(entry):
    """A session outside a program of its own: filed in a lane, or a forklift's (counted in the program it launched)."""
    return entry['via'] == 'forklift' or entry['program'].startswith('lane:')


# @beacon[
#   id=opc-pane@_gauges,
#   slice_labels=opc-pane,opc-usage-store,
#   kind=ast,
#   comment=The Running list's gauges (the answer asked with gauges true: a window and a bucket, nothing else): one single-pass grouped SQL read over totals_source by bucket, session and model computes both the program-by-role fold and the per-model split together, so every figure matches the Tokens view for the same window while halving query work. Gives roles, recent programs (within GAUGE_PROGRAM_DAYS), outside sessions (within GAUGE_SESSION_DAYS), models, the registered held roles' standing lanes (usage_db_sources.standing_roles), known recent keys without window traffic, total and frontier without reading titles, rates or lifetime totals. Reads only; kept by build like any answer.,
# ]
def _gauges(conn, lib, directory, plan_, window, frontier):
    """One answer for every gauge of the Running list, computed in one SQL pass; see the beacon above."""
    f, t = window
    asof, source, built, newest = frontier
    off = _offset(t)
    size, adjusted = choose_bucket(t - f, plan_['bucket'])
    t0 = math.floor((f + off) / size) * size - off
    count = max(1, math.ceil((t - t0) / size))
    program_cut, session_cut = t - GAUGE_PROGRAM_DAYS * 86400, t - GAUGE_SESSION_DAYS * 86400
    recent_programs, recent_sessions = {}, {}                # what the ledger holds that may be running now
    for sid, e in directory.sessions.items():
        last = e['last']
        if last is None:
            continue
        if last >= program_cut and last > recent_programs.get(e['program'], 0):
            recent_programs[e['program']] = last
        if last >= session_cut and _outside(e):
            recent_sessions[sid] = last

    entry_of = directory.entry
    role_totals = {}            # role -> [tokens, trips]
    prog_totals = {}            # program -> [tokens, trips, unknown, last]
    prog_cells = {}             # program -> {(bucket, role): tokens}
    prog_models = {}            # program -> {(role, model): tokens}
    sess_buckets = {}           # sid -> {bucket: tokens}
    sess_models_by_bucket = {}  # sid -> [(bucket, model, tokens)]
    models = collections.Counter()
    total_tokens = 0
    total_trips = 0
    total_sessions = set()
    query = (f'SELECT CAST((min(max({START}, :lo), :hi) - :t0) / :size AS INTEGER), c.session_id, c.model, '
             f'sum(c.call_count), sum(c.unknown_usage), sum({TOKENS}), max(c.last_at) '
             f'FROM {totals_source(conn)} c WHERE c.timestamp >= :f AND c.timestamp < :t GROUP BY 1, 2, 3')
    for raw_bucket, sid, model, trips, unknown, tokens, last_at in conn.execute(
            query, {'f': f, 't': t, 't0': t0, 'size': size, 'lo': f, 'hi': t - 0.001}):
        trips = int(trips or 0)
        unknown = int(unknown or 0)
        tokens = int(tokens or 0)
        mkey = model or '~none'
        models[mkey] += tokens
        bucket = min(max(int(raw_bucket), 0), count - 1)
        e = entry_of(sid)
        prog = e['program']
        role = e['role'] or 'unknown'

        total_tokens += tokens
        total_trips += trips
        total_sessions.add(sid)

        rt = role_totals.get(role)
        if rt is None:
            role_totals[role] = [tokens, trips]
        else:
            rt[0] += tokens
            rt[1] += trips

        pt = prog_totals.get(prog)
        if pt is None:
            prog_totals[prog] = [tokens, trips, unknown, last_at]
        else:
            pt[0] += tokens
            pt[1] += trips
            pt[2] += unknown
            if last_at is not None and (pt[3] is None or last_at > pt[3]):
                pt[3] = last_at

        if tokens:
            pc = prog_cells.setdefault(prog, {})
            pc[bucket, role] = pc.get((bucket, role), 0) + tokens
            pm = prog_models.setdefault(prog, {})
            pm[role, mkey] = pm.get((role, mkey), 0) + tokens
            if sid is not None and _outside(e):
                sb = sess_buckets.setdefault(sid, {})
                sb[bucket] = sb.get(bucket, 0) + tokens
                sess_models_by_bucket.setdefault(sid, []).append((bucket, mkey, tokens))

    order = sorted(role_totals, key=lambda key: (-role_totals[key][0], key))
    index = {key: n for n, key in enumerate(order)}
    model_order = sorted(models, key=lambda key: (-models[key], key))
    model_index = {key: n for n, key in enumerate(model_order)}

    programs, older = {}, 0
    for key, (ptok, ptrips, punknown, plast) in prog_totals.items():
        if key not in recent_programs and (plast or 0) < program_cut:
            older += 1
            continue
        cells = sorted([bucket, index[role], tok] for (bucket, role), tok in prog_cells.get(key, {}).items() if tok)
        pmods = sorted([index[role], model_index[mkey], tok] for (role, mkey), tok in prog_models.get(key, {}).items() if tok)
        programs[key] = {
            'lane': key.startswith('lane:'),
            'label': lib.usage.lane_title(key[5:]) if key.startswith('lane:') else None,
            'tokens': ptok, 'trips': ptrips, 'usageUnknown': punknown,
            'cells': cells, 'models': pmods,
        }

    sessions = {}
    for sid, buckets in sess_buckets.items():
        e = entry_of(sid)
        is_recent = sid in recent_sessions
        kept_cells = [[bucket, tok] for bucket, tok in sorted(buckets.items())
                      if tok and (is_recent or t0 + (bucket + 1) * size >= session_cut)]
        if not kept_cells:
            continue
        smods = collections.Counter()
        for bucket, mkey, tok in sess_models_by_bucket.get(sid, ()):
            if is_recent or t0 + (bucket + 1) * size >= session_cut:
                smods[mkey] += tok
        sessions[sid] = {
            'program': e['program'], 'via': e['via'], 'role': index[e['role'] or 'unknown'],
            'tokens': sum(c[1] for c in kept_cells), 'cells': kept_cells,
            'models': sorted([model_index[mkey], tok] for mkey, tok in smods.items() if tok),
        }

    known = {'programs': {key: int(last) for key, last in sorted(recent_programs.items()) if key not in prog_totals},
             'sessions': {sid: [int(last), directory.sessions[sid]['program']] for sid, last in sorted(recent_sessions.items())
                          if sid not in sessions},
             'programDays': GAUGE_PROGRAM_DAYS, 'sessionDays': GAUGE_SESSION_DAYS, 'olderPrograms': older}
    return {
        'schemaVersion': SCHEMA, 'status': 'ok',
        'asOf': asof, 'asOfSource': source, 'builtAt': built, 'newestRoundTrip': newest, 'buildMinutes': 15,
        'buildSeconds': _pace(conn), 'zone': ZONE,
        'window': {'from': f, 'to': t, 'fromIso': _iso(f), 'toIso': _iso(t), 'mode': 'window', 'last': plan_['last'], 'pieces': None},
        'bucket': {'seconds': size, 'count': count, 't0': t0, 'auto': not plan_['bucket'], 'adjusted': adjusted,
                   'asked': plan_['bucket'] or None},
        'gauges': {
            'measure': 'tokens',
            'roles': [{'key': key, 'label': key, 'tag': MISSING if key == 'unknown' else 'value',
                       'tokens': role_totals[key][0], 'trips': role_totals[key][1]} for key in order],
            'programs': programs, 'sessions': sessions,
            'models': [{'key': key, 'label': 'model unknown' if key == '~none' else key, 'tag': MISSING if key == '~none' else 'value',
                        'tokens': models[key]} for key in model_order],
            'standing': {'lane:' + name: lib.usage.lane_title(name) for name in sorted(lib.sources.standing_roles())},
            'known': known,
            'total': {'tokens': total_tokens, 'trips': total_trips, 'sessions': len(total_sessions)},
        },
    }


def _rates_for(conn, lib, cache, t, families):
    """Cache point_rates per window end `t` across family subsets so one build reads logins once."""
    if not families:
        return {}
    entry = cache.rates.get(t)
    if entry is not None and families <= entry[0]:
        return {f: entry[1][f] for f in families if f in entry[1]}
    fn = lib.usage.point_rates
    is_default = getattr(fn, '__module__', None) == 'oc_view_usage' and getattr(fn, '__qualname__', None) == 'point_rates'
    prev_asked = entry[0] if entry is not None else frozenset()
    allocator_providers, _store = _scripts_modules()
    ask_families = families | prev_asked | (set(allocator_providers.subscription_family_display()) if is_default else set())
    got = fn(conn, t, ask_families)
    cache.rates[t] = (frozenset(ask_families), got)
    return {f: got[f] for f in families if f in got}


# @beacon[
#   id=opc-pane@tokens_compute,
#   slice_labels=opc-pane,opc-usage-store,
#   kind=ast,
#   comment=One read-only Tokens answer through the shared daily-plus-detail totals seam. Reuses supplied frontier/retention, fuses unfiltered window base+fold into one pass, caches point_rates per window end across family subsets, targets Directory.life to window programs, and resolves titles without meta.overview. Lifetime totals stay exact without adding any store or writer.,
# ]
def compute(conn, plan_, cache=None, lib=None, clock=time.time, *, frontier=None, retention=None):
    """One read-only answer, with exact lifetime totals and visibly coarse retired detail."""
    lib = lib or _Lib()
    cache = cache if cache is not None else Cache()
    asof, source, built, newest = frontier if frontier is not None else _frontier(conn)
    ret = retention if retention is not None else _retention_key(conn)
    cache.turn((asof, ret))
    if cache.directory is None:
        cache.directory = Directory(conn, lib, asof)
    directory = cache.directory
    if plan_['last'] is not None:
        end = asof if asof is not None else clock()
        f, t = end - plan_['last'], end
    else:
        f, t = plan_['from'], plan_['to']
    if plan_.get('gauges'):                              # the Running list's gauges: another, smaller answer
        return _gauges(conn, lib, directory, plan_, (f, t), (asof, source, built, newest))
    if isinstance(plan_['programs'], list):              # a lane must be one this ledger holds or a registered standing role
        known = directory.lanes | {'lane:' + name for name in lib.sources.standing_roles()}
        unknown = [key for key in plan_['programs'] if key.startswith('lane:') and key not in known]
        if unknown:
            raise TokensError(400, 'no lane ' + ', '.join(unknown) + ' in this ledger')
    group = plan_['group']
    unavailable = [dim for dim in group + list(plan_['filters']) if dim in LINE_DIMENSIONS and not directory.lines_ok]
    off = _offset(t)
    base_key = (f, t)
    base = cache.bases.get(base_key)
    fuse_base = (base is None and plan_['programs'] == 'all' and not plan_['filters']
                 and plan_['mode'] == 'window' and plan_['measure'] != 'points')
    pieces, extent, narrow = None, f, None
    if fuse_base:
        size, adjusted = choose_bucket(t - f, plan_['bucket'])
        t0 = math.floor((f + off) / size) * size - off
        count = max(1, math.ceil((t - t0) / size))
        fold = Fold(conn, lib, directory, plan_, (f, t), {}).run((t0, size, count, f), collect_base=True)
        base = cache.bases[base_key] = fold.collected_base
        while len(cache.bases) > 24:
            cache.bases.popitem(last=False)
        rates = _rates_for(conn, lib, cache, t, set(base['spend']))
    else:
        if base is None:
            base = cache.bases[base_key] = _base(conn, lib, directory, f, t)
            while len(cache.bases) > 24:
                cache.bases.popitem(last=False)
        rates = _rates_for(conn, lib, cache, t, set(base['spend']))
        fold = Fold(conn, lib, directory, plan_, (f, t), rates)
        if isinstance(plan_['programs'], list) and t - f > 3 * 86400:
            narrow = {sid for sid, e in directory.sessions.items() if e['program'] in fold.program_set}
        if plan_['mode'] == 'pieces':
            probe = Fold(conn, lib, directory, plan_, (f, t), rates).run((f, max(t - f, 1.0), 1, f), ids=narrow, charts=False)
            seeds, touched, members = set(probe.session_tokens), set(), set()
            whole, several = lib.lines.WHOLE, lib.lines.SEVERAL
            for sid in seeds:
                e = directory.entry(sid)
                if e['root'] is not None and e['line'] not in (None, whole, several):
                    touched.add((e['root'], e['line']))
                else:
                    members.add(sid)
            loose = len(members)
            if touched:
                members |= {sid for sid, e in directory.sessions.items() if (e['root'], e['line']) in touched}
            programs = {directory.entry(sid)['program'] for sid in members}
            members |= {sid for sid, e in directory.sessions.items()
                        if sid.startswith('daily:') and e['program'] in programs}
            starts = [directory.entry(sid)['first'] for sid in members if directory.entry(sid)['first'] is not None]
            extent = min(starts + [f])
            pieces = {'lines': len(touched), 'sessions': loose, 'from': extent,
                      'windowTrips': int(probe.total.t[TRIPS]), 'windowTokens': probe.total.tokens()}
        size, adjusted = choose_bucket(t - extent, plan_['bucket'])
        t0 = math.floor((extent + off) / size) * size - off
        count = max(1, math.ceil((t - t0) / size))
        if pieces is not None:
            fold.run((t0, size, count, extent), pieces=True, ids=members)
        else:
            fold.run((t0, size, count, f), ids=narrow)
    project = lambda spend: lib.usage._project(spend, rates)  # noqa: E731

    tags, ptags = fold.infos.get('~tags', {}), fold.infos.get('~ptags', {})
    handles = {key for key in set(base['programs']) | {e['program'] for e in (directory.entry(s) for s in fold.session_tokens)}
               if not key.startswith('lane:')}
    handles |= {info['root'] for dim in ('line', 'component') for info in fold.infos[dim].values()
                if isinstance(info, dict) and str(info.get('root') or '').startswith('[ap:')}
    names = _names(conn, lib, cache, handles, clock, plan_['refresh'])
    labels = Labels(lib, directory, names, fold)
    with_points = plan_['measure'] == 'points'
    costs = {key: project(acc.spend) for key, acc in fold.rows.items()}
    order = sorted(fold.rows, key=lambda k: (-_measure_of(fold.rows[k], plan_, costs[k]), labels.of(group[0], k, tags[k])['label']))
    special = [k for k in order if tags[k] != 'value']
    plain = [k for k in order if tags[k] == 'value']
    keep_rows = set(plain[:max(0, ROW_LIMIT - len(special))]) | set(special)
    keep_series = set(plain[:plan_['top']]) | set(special)
    rest_rows, rest_series = Acc(fold.spend), Acc(fold.spend)
    rows, series = [], []
    for key in order:
        acc = fold.rows[key]
        if key in keep_rows:
            rows.append({**labels.of(group[0], key, tags[key]), **_totals(acc, costs[key]),
                         'before': {'trips': acc.pre[0], 'tokens': acc.pre[1]} if pieces is not None else None})
        else:
            _merge(rest_rows, acc)
        if key in keep_series:
            series.append({**labels.of(group[0], key, tags[key]), 'values': _dense(acc, count, with_points)})
        else:
            _merge(rest_series, acc)
    folded_rows, folded_series = len(order) - len(keep_rows), len(order) - len(keep_series)
    if folded_rows:
        rows.append({'key': '~other', 'tag': OTHER, 'label': f'other ({folded_rows:,} more)', 'detail': None,
                     **_totals(rest_rows, project(rest_rows.spend)), 'before': None})
    if folded_series:
        series.append({'key': '~other', 'tag': OTHER, 'label': f'other ({folded_series:,} more)', 'detail': None,
                       'values': _dense(rest_series, count, with_points)})
    pivot = None
    if len(group) == 2:
        column_order = sorted(fold.columns, key=lambda k: -_measure_of(fold.columns[k], plan_, project(fold.columns[k].spend)))
        kept = column_order[:PIVOT_COLUMNS]
        pivot = {'dimension': group[1], 'folded': len(column_order) - len(kept),
                 'columns': [{**labels.of(group[1], k, ptags[k]), **_totals(fold.columns[k], project(fold.columns[k].spend))}
                             for k in kept],
                 'cells': [{'row': rk, 'column': ck, 'trips': int(cell.t[TRIPS]), 'tokens': cell.tokens(),
                            'tokensNoCache': cell.tokens(False), 'usd': cell.usd}
                           for (rk, ck), cell in fold.cells.items() if rk in keep_rows and ck in kept],
                 **_split(fold.cells, keep_series, kept, with_points, lambda k: labels.of(group[1], k, ptags[k]))}

    in_flight = [0] * (count + 1)
    for first, last in fold.span.values():
        in_flight[first] += 1
        in_flight[last + 1] -= 1
    for i in range(1, count):
        in_flight[i] += in_flight[i - 1]
    peak_ids, peaks = {}, []
    for bucket in range(count):
        top3 = sorted(fold.peaks.get(bucket, {}).items(), key=lambda kv: -kv[1])[:3]
        peaks.append([[peak_ids.setdefault(sid, len(peak_ids)), tokens] for sid, tokens in top3])
    peak_sessions = [None] * len(peak_ids)
    for sid, index in peak_ids.items():
        e = directory.entry(sid)
        peak_sessions[index] = {'id': sid, 'title': _short(e['title'], 80) or sid, 'kind': e['kind'],
                                'component': e['component'], 'role': e['role'], 'model': e['model'],
                                'program': labels.program(e['program'])}

    life = directory.life(conn, set(base['programs']))
    program_rows = []
    for key, (trips, tokens, sids) in sorted(base['programs'].items(), key=lambda kv: -kv[1][1]):
        shape, whole = directory.shapes.get(key), life.get(key) or [0, 0, None, None]
        program_rows.append({'key': key, 'label': labels.program(key), 'lane': key.startswith('lane:'),
                             'shape': shape[0] if shape else None,
                             'grown': bool(shape and shape[1] and shape[0] == 'full'), 'trips': trips, 'tokens': tokens,
                             'sessions': len(sids), 'life': {'trips': whole[0], 'tokens': whole[1], 'first': whole[2],
                                                             'last': whole[3]}})
    window_cost = project(base['spend'])
    total = _totals(fold.total, project(fold.total.spend))
    answer = {
        'schemaVersion': SCHEMA, 'status': 'ok',
        'asOf': asof, 'asOfSource': source, 'builtAt': built, 'newestRoundTrip': newest, 'buildMinutes': 15,
        'buildSeconds': _pace(conn),
        'rules': directory.rules, 'linesAvailable': directory.lines_ok, 'linesNote': directory.lines_note,
        'unavailable': unavailable, 'zone': ZONE,
        'window': {'from': f, 'to': t, 'fromIso': _iso(f), 'toIso': _iso(t), 'mode': plan_['mode'],
                   'last': plan_['last'], 'pieces': pieces},
        'bucket': {'seconds': size, 'count': count, 't0': t0, 'auto': not plan_['bucket'], 'adjusted': adjusted,
                   'asked': plan_['bucket'] or None},
        'request': {k: plan_[k] for k in ('programs', 'group', 'filters', 'measure', 'family', 'top', 'mode', 'hist', 'lines')},
        'groupBy': group, 'rows': rows, 'rowsFolded': folded_rows, 'series': series, 'seriesFolded': folded_series,
        'pivot': pivot, 'totals': total,
        'before': {'trips': fold.total.pre[0], 'tokens': fold.total.pre[1]} if pieces is not None else None,
        'windowTotals': {'trips': window_cost['total']['calls'], 'tokens': base['tokens'], 'cost': window_cost,
                         'outsideSelection': window_cost['total']['calls'] - (pieces['windowTrips'] if pieces else total['trips'])},
        'rates': rates, 'calibration': {'from': t - lib.posture.SPEND_WINDOW, 'to': t},
        'pointsUnchecked': bool(rates) and (directory.marks.get('firstMeterReading') or 0) > f,
        'inFlight': in_flight[:count], 'flags': [list(kv) for kv in sorted(fold.flags.items())], 'peaks': peaks,
        'peakSessions': peak_sessions,
        'programs': program_rows, 'forkliftSessions': directory.attached, 'marks': directory.marks,
        'lines': None, 'hist': None,
    }
    single = plan_['programs'][0] if isinstance(plan_['programs'], list) and len(plan_['programs']) == 1 else None
    if plan_['lines'] and single and not single.startswith('lane:'):
        answer['lines'] = _lines(conn, lib, directory, labels, single, (f, t), (t0, size, count), rates)
    if plan_['hist']:
        answer['hist'] = _hist(conn, directory, fold, plan_, (f, t), pieces is not None and members, narrow)
    if plan_['burn']:                                    # only when asked: an answer without it is as it always was
        answer['burn'] = _burn(conn, lib, cache, directory.tables, (t0, size, count), t, asof)
    if 'daily' in directory.tables and conn.execute(
            'SELECT 1 FROM daily WHERE calls>0 AND day<? AND (day>=? OR ?) LIMIT 1',
            (t, f, plan_['mode'] == 'pieces')).fetchone():
        # The existing browser renders unavailable/linesNote as a nonblocking
        # account of lost detail. Totals still flow through the shared seam.
        answer['unavailable'].append(HISTORY_NOTE)
        answer['linesNote'] = HISTORY_NOTE
    return answer


# ------------------------------------------------------------------------------------------------ one program's lines

def _lines(conn, lib, directory, labels, program, window, grid, rates):
    """The swimlanes of one program: usage_db_lines.coverage's lines and components (its numbers, unchanged), with each
    session's own first and last round trip, what fell in the window, and tokens per bucket for the component's bar."""
    if not directory.lines_ok:
        return {'program': program, 'available': False, 'note': directory.lines_note, 'lanes': []}
    cov = lib.lines.coverage(conn, program)
    f, t = window
    t0, size, count = grid
    whole, several = lib.lines.WHOLE, lib.lines.SEVERAL
    life = {}
    ids = json.dumps([sid for sid, e in directory.sessions.items() if e['root'] == program])
    for sid, trips, first, last, tokens, usd in conn.execute(
            f'SELECT c.session_id, sum(c.call_count), min(c.first_at), max(c.last_at), sum({TOKENS}), '
            f'sum(c.api_proxy_usd) FROM {totals_source(conn)} c '
            'WHERE c.session_id IN (SELECT value FROM json_each(?)) GROUP BY c.session_id', (ids,)):
        life[sid] = {'trips': trips, 'first': first, 'last': last, 'tokens': tokens or 0, 'usd': usd}
    inside = collections.defaultdict(lambda: {'trips': 0, 'tokens': 0, 'buckets': {},
                                              'spend': collections.defaultdict(lib.usage.Spend)})
    for bucket, sid, provider, trips, tokens, usd, credits, unpriced in conn.execute(
            f'SELECT CAST((min(max({START}, :f), :hi) - :t0) / :size AS INTEGER), c.session_id, c.provider, sum(c.call_count), '
            f'sum({TOKENS}), sum(c.api_proxy_usd), sum(c.glm_credits), '
            f'sum(c.unpriced_calls) FROM {totals_source(conn)} c '
            'WHERE c.session_id IN (SELECT value FROM json_each(:ids)) AND c.timestamp >= :f '
            'AND c.timestamp < :t GROUP BY 1, 2, 3',
            {'f': f, 't': t, 'hi': t - 0.001, 't0': t0, 'size': size, 'ids': ids}):
        slot = inside[sid]
        bucket = min(max(int(bucket), 0), count - 1)
        slot['trips'] += trips
        slot['tokens'] += tokens or 0
        slot['buckets'][bucket] = slot['buckets'].get(bucket, 0) + (tokens or 0)
        slot['spend'][lib.posture.spend_family(provider, split_other=True)].add(
            {'calls': trips, 'unpriced_calls': unpriced or 0, 'api_proxy_usd': usd, 'glm_credits': credits})
    members = collections.defaultdict(list)
    for sid, e in directory.sessions.items():
        if e['root'] == program and sid in life:
            members[e['line'], e['kind'], e['component']].append(sid)
    lanes = []
    rank = lambda line: 0 if line == whole else 2 if line == several else 3 if line is None else 1  # noqa: E731
    for entry in sorted(cov.get('lines', []), key=lambda x: (rank(x['line']), x['first_at'] or 0)):
        line = entry['line']
        parts = []
        for part in entry['components']:
            sids = sorted(members.get((line, part['kind'], part['component']), ()), key=lambda s: life[s]['first'] or 0)
            spend, spark, win = collections.defaultdict(lib.usage.Spend), {}, [0, 0]
            rows = []
            for sid in sids:
                e, mine, now = directory.sessions[sid], life[sid], inside.get(sid)
                if now:
                    win[0] += now['trips']
                    win[1] += now['tokens']
                    for bucket, tokens in now['buckets'].items():
                        spark[bucket] = spark.get(bucket, 0) + tokens
                    for family, cost in now['spend'].items():
                        spend[family].add({'calls': cost.calls, 'unpriced_calls': cost.unpriced_calls,
                                           'api_proxy_usd': cost.api_proxy_usd, 'glm_credits': cost.glm_credits})
                rows.append({'id': sid, 'title': _short(e['title'], 90) or sid, 'role': e['role'], 'row': e['row'],
                             'model': e['model'], 'parent': e['parent'] if e['parent'] in life else None,
                             'first': mine['first'], 'last': mine['last'], 'trips': mine['trips'], 'tokens': mine['tokens'],
                             'usd': mine['usd'], 'windowTokens': now['tokens'] if now else 0})
            starts = min(rows, key=lambda r: r['first'] or 0)['id'] if rows else None
            ends = max(rows, key=lambda r: r['last'] or 0)['id'] if rows else None
            parts.append({'kind': part['kind'], 'component': part['component'], 'sessions': part['sessions'],
                          'tokens': part['tokens'], 'first': part['first_at'], 'last': part['last_at'],
                          'trips': sum(r['trips'] for r in rows), 'usd': math.fsum(r['usd'] or 0.0 for r in rows),
                          'startSession': starts, 'endSession': ends,
                          'window': {'trips': win[0], 'tokens': win[1], 'cost': lib.usage._project(spend, rates)},
                          'spark': [list(kv) for kv in sorted(spark.items())], 'members': rows})
        bases = sorted({directory.sessions[s]['basis'] for key, sids in members.items() if key[0] == line for s in sids
                        if directory.sessions[s]['basis']})
        tag = 'whole' if line == whole else 'several' if line == several else MISSING if line is None else 'value'
        label = {'whole': 'program-wide', 'several': 'several units', MISSING: 'unplaced'}.get(
            tag, labels.root(line) if line == program else line)
        lanes.append({'line': line, 'tag': tag, 'label': label, 'basis': bases, 'sessions': entry['sessions'],
                      'tokens': entry['tokens'], 'first': entry['first_at'], 'last': entry['last_at'], 'components': parts})
    by_tag = collections.Counter()
    for lane in lanes:
        by_tag[lane['tag']] += lane['tokens']
    workers = cov['tokens'] - by_tag['whole'] if lanes else 0
    return {'program': program, 'available': True, 'label': labels.program(program), 'rules': cov['rules'],
            'tokens': cov['tokens'] if lanes else 0, 'lanes': lanes, 'basis': cov['full_line_basis'], 'shapes': cov['shapes'],
            'placed': {'tokens': by_tag['value'] + by_tag['several'], 'workers': workers,
                       'share': ((by_tag['value'] + by_tag['several']) / workers) if workers else None,
                       'whole': by_tag['whole'], 'several': by_tag['several'], 'unplaced': by_tag[MISSING]}}


# ------------------------------------------------------------------------------------------------ histograms

def _case(expr, edges):
    return 'CASE ' + ' '.join(f'WHEN {expr} < {edge} THEN {i}' for i, edge in enumerate(edges)) + f' ELSE {len(edges)} END'


def _hist(conn, directory, fold, plan_, window, members, narrow):
    """Round trips by size (tokens, and the context each one carried) and sessions by tokens, stacked by kind or model."""
    f, t = window
    by = plan_['hist']
    where, args = 'c.timestamp >= :f AND c.timestamp < :t', {'f': f, 't': t}
    ids = members or narrow
    if members:
        where = 'c.timestamp < :t'
    if ids:
        where = 'c.session_id IN (SELECT value FROM json_each(:ids)) AND ' + where
        args['ids'] = json.dumps(sorted(ids))
    chosen = fold.session_tokens      # the sessions the request selected (call-level filters are not applied here)

    def read(expr, null_bin=False):
        column = 'c.model' if by == 'model' else 'c.session_id'
        test = f'CASE WHEN {expr} IS NULL THEN -1 ELSE {_case(expr, HIST_EDGES)} END' if null_bin else _case(expr, HIST_EDGES)
        stacks = collections.defaultdict(lambda: collections.Counter())
        for bin_, group, sid, trips in conn.execute(
                f'SELECT {test}, {column}, c.session_id, count(*) FROM calls c WHERE {where} GROUP BY 1, 2, 3', args):
            if sid not in chosen:
                continue
            name = (group or 'model unknown') if by == 'model' else directory.entry(sid)['kind'] if by == 'kind' else 'all'
            stacks[name][bin_] += trips
        return [{'key': name, 'bins': [list(kv) for kv in sorted(counts.items())]}
                for name, counts in sorted(stacks.items(), key=lambda kv: -sum(kv[1].values()))]

    sessions = collections.defaultdict(lambda: collections.Counter())
    for sid, tokens in chosen.items():
        if sid.startswith('daily:'):
            continue  # Retired per-session distributions cannot be reconstructed from a daily program cell.
        bin_ = next((i for i, edge in enumerate(SESSION_EDGES) if tokens < edge), len(SESSION_EDGES))
        e = directory.entry(sid)
        sessions[(e['model'] or 'model unknown') if by == 'model' else e['kind'] if by == 'kind' else 'all'][bin_] += 1
    return {'by': by, 'edges': list(HIST_EDGES), 'sessionEdges': list(SESSION_EDGES),
            'callFiltersApplied': not fold.call_filters,
            'tokensPerTrip': read(TOKENS), 'contextPerTrip': read('c.context_tokens', null_bin=True),
            'tokensPerSession': [{'key': name, 'bins': [list(kv) for kv in sorted(counts.items())]}
                                 for name, counts in sorted(sessions.items(), key=lambda kv: -sum(kv[1].values()))]}


def read(body, path=None, cache=None, lib=None, clock=time.time):
    """One answer straight from a ledger file (tests, the live check): the request body as the browser sends it."""
    lib = lib or _Lib()
    with closing(open_ledger(path or lib.quota.default_db())) as conn:
        return compute(conn, plan(body), cache, lib, clock)


# ------------------------------------------------------------------------------------------------ the owner

class _Job:
    def __init__(self, plan_):
        self.plan, self.done, self.reply = plan_, threading.Event(), None


# @beacon[
#   id=opc-pane@PaneTokens,
#   slice_labels=opc-pane,opc-usage-store,
#   kind=ast,
#   comment=One worker owns read-only Tokens answers, coalesces identical in-flight requests, and checks SQLite PRAGMA data_version on an unlocked mode=ro connection so cache hits skip full ledger scans. A kept answer is served on the request thread while that connection's data_version says no other writer committed since it was read (the check never blocks behind the worker); a POST never waits past its deadline behind a queued fold. Cache identity includes the completed build and per-session fold marks; frontier and retention are computed once per miss and passed into compute. Burn and gauges stay in the request key; no poller, store, writer or provider read is added.,
# ]
class PaneTokens:
    def __init__(self, *, path=None, clock=time.time, start=None, lib=None):
        self.path, self.clock, self._lib = path, clock, lib
        self.start = start or (lambda work: threading.Thread(target=work, name='pane-tokens', daemon=True).start())
        self.lock = threading.Lock()
        self.ready = threading.Condition(self.lock)
        self.queue = collections.deque()
        self.jobs = {}                                   # request key → the _Job pending or running for it
        self.kept = collections.OrderedDict()            # (build and fold revision, request key) → answer
        self.cache = Cache()                             # worker thread only
        self.worker = False
        self.reads = 0                                   # ledger reads done (tests)
        self.deadline = DEADLINE_SECONDS
        self._conn_lock = threading.RLock()              # the worker's connection: its read and the request-thread check
        self._conn = None                                # mode=ro, isolation_level=None
        self._conn_id = None
        self._data_version = None
        self._last_revision = None

    @property
    def lib(self):
        if self._lib is None:
            self._lib = _Lib()
        return self._lib

    def _kept(self, revision, key):
        """The kept answer for ``key`` at ``revision``, moved to the end under the one lock; None when absent."""
        with self.lock:
            answer = self.kept.get((revision, key))
            if answer is not None:
                self.kept.move_to_end((revision, key))
            return answer

    def _unchanged(self):
        """Whether no other connection has committed since the worker's last read.

        Reads the worker connection's own ``PRAGMA data_version`` (per connection, so the one valid comparison) under
        a non-blocking acquire: while a fold holds the connection this answers False at once instead of waiting."""
        if not self._conn_lock.acquire(blocking=False):
            return False
        try:
            return (self._conn is not None and self._data_version is not None
                    and self._conn.execute('PRAGMA data_version').fetchone()[0] == self._data_version)
        except sqlite3.Error:
            return False
        finally:
            self._conn_lock.release()

    def answer(self, body, gone=None, wait=0.5):
        """One request → (HTTP code, payload), or None when the page went away while it waited (the read goes on)."""
        plan_ = plan(body)
        key = plan_['key'] + ('|refresh' if plan_['refresh'] else '')
        if not plan_['refresh'] and self._unchanged():
            # The ledger has not changed since the worker's last read: the kept answer is exact, and it is served
            # on the request thread, never behind the worker or a fold (P0 #3, 2026-12-10).
            with self.lock:
                revision = self._last_revision
            if revision is not None:
                kept = self._kept(revision, plan_['key'])
                if kept is not None:
                    return 200, {**kept, 'servedAt': int(self.clock() * 1000), 'cacheHit': True}
        with self.lock:
            job = self.jobs.get(key)
            if job is None:
                job = self.jobs[key] = _Job(plan_)
                self.queue.append((key, job))
                self.ready.notify()
            if not self.worker:
                self.worker = True
                self.start(self._run)
        deadline = time.monotonic() + self.deadline
        while not job.done.wait(wait):
            if gone is not None and gone():
                return None
            if time.monotonic() >= deadline:
                # The read goes on and its answer is kept for the next check; this request does not hold a POST
                # behind a fold (the 78 s and 216 s waits of 2026-12-10).
                return 503, {'schemaVersion': SCHEMA, 'status': 'working', 'cacheHit': False,
                             'error': 'the Tokens read is still running; the next check will answer it'}
        code, payload, hit = job.reply
        return code, {**payload, 'servedAt': int(self.clock() * 1000), 'cacheHit': hit}

    def _run(self):
        while True:
            with self.lock:
                while not self.queue:
                    self.ready.wait(timeout=3600)
                key, job = self.queue.popleft()
            try:
                with self._conn_lock:      # the one connection: a fold holds it; a request-thread check never waits
                    reply = self._read(job.plan)
            except TokensError as error:
                reply = (error.code, self._failure(str(error)), False)
            except sqlite3.Error as error:
                self._close_conn()
                reply = (502, self._failure(f'cannot read the usage ledger: {error}'), False)
            except Exception as error:  # noqa: BLE001 — a failed read is answered, never kept
                reply = (502, self._failure(f'the ledger read failed: {type(error).__name__}: {error}'[:400]), False)
            with self.lock:
                if self.jobs.get(key) is job:
                    del self.jobs[key]
            job.reply = reply
            job.done.set()

    def _close_conn(self):
        with self._conn_lock:
            if self._conn is not None:
                try:
                    self._conn.close()
                except Exception:  # noqa: BLE001
                    pass
                self._conn = None
                self._conn_id = None
                self._data_version = None

    def _connection(self, path):
        resolved = path.resolve()
        st = os.stat(resolved)
        cid = (str(resolved), st.st_dev, st.st_ino)
        if self._conn is None or self._conn_id != cid:
            self._close_conn()
            import pane_room
            conn = sqlite3.connect(resolved.as_uri() + '?mode=ro', uri=True, timeout=20,
                                   isolation_level=None, check_same_thread=False,
                                   factory=pane_room.SerializedConnection)
            conn.row_factory = sqlite3.Row
            weakref.finalize(self, conn.close)
            self._conn, self._conn_id = conn, cid
        return self._conn

    def _read(self, plan_):
        path = Path(self.path or self.lib.quota.default_db()).expanduser()
        if not path.is_file():
            self._close_conn()
            return 502, self._failure(f'no usage ledger at {path}'), False
        conn = self._connection(path)
        dv = conn.execute('PRAGMA data_version').fetchone()[0]
        if not plan_['refresh'] and dv == self._data_version and self._last_revision is not None:
            kept = self._kept(self._last_revision, plan_['key'])
            if kept is not None:
                return 200, kept, True
        conn.execute('BEGIN')
        try:
            dv_in_tx = conn.execute('PRAGMA data_version').fetchone()[0]
            frontier = _frontier(conn)
            retention = _retention_key(conn)
            revision = (frontier[0], retention)
            with self.lock:
                self._data_version = dv_in_tx
                self._last_revision = revision
            kept_key = (revision, plan_['key'])
            if not plan_['refresh']:
                kept = self._kept(revision, plan_['key'])
                if kept is not None:
                    return 200, kept, True
            started = time.monotonic()
            answer = compute(conn, plan_, self.cache, self.lib, self.clock, frontier=frontier, retention=retention)
            answer['readSeconds'] = round(time.monotonic() - started, 3)
            self.reads += 1
        finally:
            try:
                if conn.in_transaction:
                    conn.execute('ROLLBACK')
            except sqlite3.Error:
                self._close_conn()
        with self.lock:
            for old in [k for k in self.kept if k[0] != revision]:
                del self.kept[old]
            self.kept[kept_key] = answer
            while len(self.kept) > KEPT_ANSWERS:
                self.kept.popitem(last=False)
        return 200, answer, False

    @staticmethod
    def _failure(message):
        return {'schemaVersion': SCHEMA, 'status': 'error', 'error': message}
