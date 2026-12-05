"""The pre-change Claude list, frozen as a test-only oracle (design [ap:K2BBKL] §11.4, review [ap:GJ7LXY] change 8a).

``OracleFacade`` is a ``ClaudeFacade`` subclass that keeps today's ``_host_list`` and ``_sessions`` — and the
supporting methods they need — exactly as they were at ``a2cb7d10`` (the commit B1 was cut from), so the store's
full answers can be compared with the old code row for row while B1 deletes that code from production. Nothing
here is imported by the pane; the module is only imported by its test.

The frozen bodies are the source at that commit, with these mechanical changes only:

* ``_held_read`` returns None, the old code's own walk path for a host that does not follow ``changes`` (or a client
  that may not ask it). Every window and program core is then read whole through v1 on every call, which is today's
  answer for such a host and keeps the oracle independent of B1's held-row store. The held mirror and its rows are
  not copied at all;
* the inventory snapshots are the oracle's own (``_oracle_inventories``), so its cursors never share state with the
  store under test;
* refs are the oracle's own maps (``_ref``/``_get_live`` overridden with ``_oracle_handles``), so its cursors work
  after production's handle maps change;
* the idle-scan state is the oracle's own, for the same reason.

Read a full answer with :func:`oracle_walk`: it drives ``_host_list`` once and then ``_sessions`` page by page,
which is exactly what today's public ``sessions`` does (the public wrapper only adds validation and ``hostLoad``).
"""
from __future__ import annotations

import math
import secrets
import threading
import time
from collections import OrderedDict
from contextlib import nullcontext

from claude_live import (HANDLE_LIMIT, HOST_INVENTORY_PAGE, ClaudeFacade, HostGap, HostNotSent, ReaderError, envelope,
                         host_row_fields, list_all, list_program, list_recency, seat_busy, session_key)


class OracleFacade(ClaudeFacade):
    """A ``ClaudeFacade`` whose ``_host_list`` and ``_sessions`` are the pre-B1 code (a2cb7d10), test-only."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._oracle_inventories = OrderedDict()
        self._oracle_handles = OrderedDict()
        self._oracle_reverse = {}
        self._oracle_maps_lock = threading.RLock()
        self._oracle_idle_lock = threading.Lock()
        self._oracle_idle_scanning = False
        self._oracle_idle_scanned_at = None
        self._oracle_activity_unsupported = False
        self._oracle_idle_records = ()
        self._oracle_spawn_idle = getattr(self, 'spawn_idle', None) or (lambda work: work())

    # -- the oracle's own refs and inventory snapshots (production's are not shared) ---------------------------

    def _ref(self, kind, identity):
        with self._oracle_maps_lock:
            key = (kind, identity)
            ref = self._oracle_reverse.get(key)
            if ref not in self._oracle_handles:
                ref = secrets.token_urlsafe(24)
                self._oracle_reverse[key] = ref
                self._oracle_handles[ref] = key
            self._oracle_handles.move_to_end(ref)
            while len(self._oracle_handles) > HANDLE_LIMIT:
                old, key = self._oracle_handles.popitem(last=False)
                self._oracle_reverse.pop(key, None)
            return ref

    def _get_live(self, ref, kind):
        with self._oracle_maps_lock:
            value = self._oracle_handles.get(ref)
            if value is None:
                raise ReaderError(409, 'stale', 'host handle expired; reselect')
            if value[0] != kind:
                raise ReaderError(400, 'schema', 'wrong host handle kind')
            self._oracle_handles.move_to_end(ref)
            return value[1]

    def _source_client(self, *, idle=False):
        if self.client is not getattr(self, '_source_owner', None):
            return self.client
        return getattr(self, 'idle_client' if idle else 'inventory_client', self.client)

    # -- the frozen host read (a2cb7d10) ---------------------------------------------------------------------

    def _inventory_read(self, client, method, params, *, names=True):
        """One unshared host read: list pages exhausted, launch names attached, failures as ReaderError."""
        try:
            def call(method, **request):
                started = time.monotonic()
                try:
                    value = self._client_call(client, method, deadline=started + 12, **request)
                    self._operation.last_host_ms = (time.monotonic() - started) * 1000
                    return value
                finally:
                    timing = self._operation.list_timing
                    if timing is not None:
                        timing['host_ms'] += (time.monotonic() - started) * 1000
            value = list_all(call, **params) if method == 'list' else call(method, **params)
            if method == 'list':
                if not isinstance(value, list):
                    raise ReaderError(502, 'read-failure', 'host inventory has an unexpected shape')
                if names and self.names is not None:
                    self._attach_names(value)
            return value
        except ReaderError:
            raise
        except (HostNotSent, ConnectionError) as error:
            raise HostGap(502, 'read-failure', 'Claude host not answering; retained history is independent') from error
        except TimeoutError as error:
            raise ReaderError(502, 'read-failure', 'the App did not answer in 12 s') from error
        except (OSError, RuntimeError, ValueError, AttributeError) as error:
            raise ReaderError(502, 'read-failure', 'the App could not read the Claude host response') from error

    def _inventory_call(self, method, *, all_records=False, held=None, **params):
        """The frozen read: ``held`` is always None here, so every selection is read whole through v1."""
        if all_records:
            params['all'] = True
        return self._inventory_read(self._source_client(), method, params)

    def _held_read(self, health):
        """The old code's walk path: no changes to follow, so the window and every core are read whole each call."""
        return None

    def _universe_rows(self, records):
        rows = []
        for record in records:
            key = session_key(record.get('execution_id'))
            if key is None:
                continue
            labels = record.get('labels') if isinstance(record.get('labels'), dict) else {}
            rows.append({'key': key, 'program': list_program(record),
                         'parent_key': session_key(record.get('parent') or labels.get('parent_seat')),
                         'manager': record.get('role') == 'Manager',
                         'last_at': (list_recency(record) or 0) * 1000,
                         'live': not self._ended(record) or seat_busy(record)})
        return rows

    def _start_idle_scan(self, supported):
        now = self.clock()
        with self._oracle_idle_lock:
            if (self._oracle_idle_scanning or
                    (self._oracle_idle_scanned_at is not None and
                     now - self._oracle_idle_scanned_at < self.universe.settings.universe_idle_scan_minutes * 60)):
                return
            self._oracle_idle_scanning = True
            initial = self._oracle_idle_scanned_at is None
        if initial:
            self._scan_idle(supported)
        else:
            self._oracle_spawn_idle(lambda: self._scan_idle(supported))

    def _scan_idle(self, supported):
        now_ms = self.clock() * 1000
        since = now_ms - self.universe.settings.idle_unsealed_days * 86_400_000
        try:
            client = self._source_client(idle=True)
            deadline = time.monotonic() + 12
            activity = None
            if supported and not self._oracle_activity_unsupported:
                try:
                    reply = self._client_call(client, 'program_activity', deadline=deadline, since=since)
                    activity = {p['core']: p['last_at'] for p in reply['programs']}
                    now_ms = reply['as_of']
                except (ValueError, ReaderError) as error:
                    if 'unknown method' not in str(error).lower():
                        raise
                    self._oracle_activity_unsupported = True
            if activity is None:
                def call(method, **request):
                    return self._client_call(client, method, deadline=time.monotonic() + 12, **request)
                records = list_all(call, summary=True,
                                   window_days=self.universe.settings.idle_unsealed_days)
                activity = {}
                for record in records:
                    core = list_program(record)
                    if core and record.get('role') != 'Manager':
                        activity[core] = max(activity.get(core, 0), (list_recency(record) or 0) * 1000)
                with self._oracle_idle_lock:
                    self._oracle_idle_records = tuple(records)
            self.universe.publish_idle('claude', activity, now_ms)
        except (OSError, RuntimeError, ValueError, ReaderError, KeyError, TypeError, AttributeError):
            pass
        finally:
            with self._oracle_idle_lock:
                self._oracle_idle_scanned_at, self._oracle_idle_scanning = self.clock(), False

    def _host_list(self, live=False, *, view='week', role=None, health=None):
        """Frozen from a2cb7d10: see the production method at that commit for every rule."""
        if live or role == 'Manager':
            return self._inventory_call('list', summary=True, **({'live': True} if live else {}),
                                        **({'role': role} if role else {}))
        settings = self.universe.settings
        window = settings.view_wide_window_days if view == 'month' else settings.view_window_days
        observed, supported = None, False
        try:
            observed = self._inventory_call('health')
            if isinstance(observed, dict) and health is not None:
                health.update(observed)
            supported = 'program_activity' in observed.get('implemented', ()) and not self._oracle_activity_unsupported
        except (ReaderError, AttributeError, TypeError):
            supported = False
        records = self._inventory_call('list', summary=True, all_records=view == 'all',
                                       **({} if view == 'all' else {'window_days': window}))
        if view == 'all':
            self.universe.publish('claude', self._universe_rows(records))
            return records
        self._start_idle_scan(supported)
        supported = supported and not self._oracle_activity_unsupported
        by_id = {r['execution_id']: r for r in records}
        pins = self.universe.membership()
        ids = {key[len('session:claude:'):].split('/agent-', 1)[0] for key in pins
               if key.startswith('session:claude:')}
        selected, _ = self.universe.project(view, self.clock() * 1000, claude=self._universe_rows(records))
        cores = {unit[len('program:'):] for unit in selected if unit.startswith('program:')}
        cores.update(key[len('program:'):] for key in pins if key.startswith('program:'))
        requested = set()
        while ids or (supported and cores - requested):
            params = {}
            if ids:
                params['execution_ids'] = sorted(ids)
            if supported and cores - requested:
                params['programs'] = sorted(cores - requested)
                requested.update(cores)
            extra = self._inventory_call('list', summary=True, **params)
            by_id.update((r['execution_id'], r) for r in extra)
            evidence = self._universe_rows(by_id.values())
            selected, assignment = self.universe.project(view, self.clock() * 1000, claude=evidence)
            cores.update(unit[len('program:'):] for unit in selected if unit.startswith('program:'))
            ids = {r['parent_key'].split(':', 1)[1] for r in evidence
                   if (r.get('parent_key') or '').startswith('claude:') and
                   r['parent_key'].split(':', 1)[1] not in by_id and
                   assignment.get(r['key']) in selected}
            ids.difference_update(params.get('execution_ids', ()))
        if not supported:
            with self._oracle_idle_lock:
                cached = self._oracle_idle_records
            by_id.update((r['execution_id'], r) for r in cached if list_program(r) in cores)
        evidence = self._universe_rows(by_id.values())
        selected, assignment = self.universe.project(view, self.clock() * 1000, claude=evidence)
        self.universe.publish('claude', evidence)
        return [r for r in by_id.values() if assignment.get(session_key(r.get('execution_id'))) in selected]

    # -- the frozen row builders (a2cb7d10) ------------------------------------------------------------------

    def _learn_windows(self, records):
        known = getattr(self.history, 'known_windows', None)
        if not isinstance(known, dict):
            return
        for record in records:
            windows = record.get('context_windows') if isinstance(record, dict) else None
            if isinstance(windows, dict):
                for model, window in windows.items():
                    if isinstance(model, str) and len(model) <= 128 and type(window) is int and window > 0:
                        known[model] = window

    def _record_created(self, record):
        for key in ('first_launched_at', 'context_generation_started_at', 'last_activity_at'):
            stamp = record.get(key)
            if type(stamp) in (int, float) and math.isfinite(stamp) and stamp > 0:
                return float(stamp)
        return 0.0

    def _order_records(self, records):
        for record in records:
            if isinstance(record, dict):
                record['createdAt'] = self._record_created(record)
        by_id = {r.get('execution_id'): r for r in records}
        active, ancestors = set(), set()
        for r in records:
            tasks = r.get('background_tasks')
            if not self._ended(r) and (r.get('primary_turn_open') is True or
                                       r.get('pending_message_uuids') or
                                       isinstance(tasks, dict) and tasks and not tasks.get('status')):
                active.add(r.get('execution_id'))
        for execution in active:
            seen, current = set(), by_id.get(execution)
            while current and current.get('execution_id') not in seen:
                seen.add(current.get('execution_id'))
                lineage = self._lineage(current) or {}
                parent = lineage.get('parentSeat') or lineage.get('conductorId')
                if parent not in by_id:
                    parent = next((r.get('execution_id') for r in records
                                   if str(r.get('role')).lower() == 'conductor' and lineage.get('program') and
                                   (self._lineage(r) or {}).get('program') == lineage['program'] and
                                   (self._lineage(r) or {}).get('conductorN') == lineage.get('conductorN')), None)
                if parent not in by_id or parent in seen:
                    break
                ancestors.add(parent)
                current = by_id[parent]

        def order(r):
            execution = r.get('execution_id')
            priority = 0 if self._capabilities(r)['nativeInput'] else 1 if execution in active else 2 if execution in ancestors else 3
            recent = r.get('last_activity_at') if priority in (1, 2) else None
            if type(recent) not in (int, float) or not math.isfinite(recent):
                recent = r.get('createdAt') or 0.0
            return priority, -recent
        return sorted(records, key=order)

    def _record_recency(self, record):
        cutoff = self._host_generation_cutoff(record)
        if cutoff is not None:
            return cutoff
        stamp = record.get('last_activity_at')
        if type(stamp) in (int, float) and math.isfinite(stamp) and stamp > 0:
            return float(stamp)
        return 0.0

    def _successors(self, records):
        managers = [r for r in records if r.get('role') == 'Manager' and self._capabilities(r)['nativeInput']]
        found = {}
        for record in records:
            if record.get('role') != 'Manager' or not self._ended(record):
                continue
            best = None
            for candidate in managers:
                if (candidate.get('native_uuid') == record.get('native_uuid') or
                        candidate.get('cwd') != record.get('cwd')):
                    continue
                if best is None or self._record_recency(candidate) > self._record_recency(best):
                    best = candidate
            successor = None
            if best is not None:
                execution, generation = best.get('execution_id'), best.get('generation')
                title = self._label(best, execution)
                successor = {'executionId': execution, 'generation': generation, 'uuid': best.get('native_uuid'),
                             'title': title, 'name': title, 'cwd': best.get('cwd'),
                             'sessionRef': self._ref('session', (execution, generation)),
                             'source': 'host', 'role': 'Manager', 'state': 'ready', 'lifecycle': 'live',
                             'capabilities': self._capabilities(best),
                             'targetRef': self._ref('target', (execution, generation)),
                             'scopes': [{'label': 'main',
                                         'scopeRef': self._ref('scope', (execution, generation, 'main'))}]}
            found[record.get('execution_id')] = successor
        return found

    def _row_context(self, record):
        from claude_headless.context import input_tokens as context_input_tokens, timestamp_seconds
        call = record.get('last_completed_model_call')
        if not isinstance(call, dict) or call.get('generation') != record.get('generation'):
            return None
        used = context_input_tokens(call.get('usage'))
        if used is None:
            return None
        model = call.get('model')
        windows = record.get('context_windows') if isinstance(record.get('context_windows'), dict) else {}
        window = windows.get(model)
        if not (type(window) is int and window > 0):
            known = getattr(self.history, 'known_windows', None)
            window = known.get(model) if isinstance(known, dict) else None
        return {'tokens': used, 'window': window if type(window) is int and window > 0 else None,
                'at': timestamp_seconds(call.get('measured_at'))}

    def _inventory_record(self, record, successor=None, fields=None):
        summary = {k: record[k] for k in ('execution_id', 'native_uuid', 'generation', 'role', 'cwd', 'createdAt')
                   if k in record}
        summary.update(host_row_fields(record) if fields is None else fields)
        summary.update(self._live_state(record))
        summary['lifecycle'] = self._lifecycle(record)
        last_context = self._row_context(record)
        if last_context:
            summary['lastContext'] = last_context
        if record.get('archived'):
            summary['trimmed'] = True
        if record.get('role') == 'Manager' and self._ended(record):
            summary['successor'] = successor
            blocked = self._reconnect_blockers(record)
            summary['reconnectBlocked'] = blocked[0] if blocked else None
            summary['reconnectBlockers'] = blocked
        return summary

    def _inventory_cursor(self, position, snapshot, records, filters):
        with self.maps_lock:
            self._oracle_inventories[snapshot] = records
            self._oracle_inventories.move_to_end(snapshot)
            while len(self._oracle_inventories) > 8:
                self._oracle_inventories.popitem(last=False)
            return self._ref('inventory', (*position, snapshot, filters))

    # -- the frozen paging (a2cb7d10) ------------------------------------------------------------------------

    def _sessions(self, cursor, storeRef, workspace, role, live, view, prefetched, inventory_health=None):
        """Frozen from a2cb7d10: today's host inventory pages (never the native stage; the oracle is host-only)."""
        if type(live) is not bool:
            raise ReaderError(400, 'schema', 'live must be Boolean')
        if live:
            if storeRef not in (None, self.store_ref):
                raise ReaderError(400, 'schema', 'live inventory requires the host store')
            storeRef = self.store_ref
        if role not in (None, 'Manager'):
            raise ReaderError(400, 'schema', 'unsupported inventory role')
        filters = (storeRef, workspace) if role is None else (storeRef, workspace, role)
        if live:
            filters += ('live',)
        elif role is None:
            filters += ('view', view)
        list_window_days = (self.universe.settings.view_window_days if view == 'week' else
                            self.universe.settings.view_wide_window_days if view == 'month' else None) \
            if not live and role is None else None
        with self.maps_lock:
            if role is not None and cursor and cursor not in self._oracle_handles:
                raise ReaderError(409, 'stale', 'unknown Manager inventory cursor; reload it')
            if cursor in self._oracle_handles:
                stage, native_cursor, position, snapshot, cursor_filters = self._get_live(cursor, 'inventory')
                if cursor_filters != filters:
                    raise ReaderError(400, 'schema', 'inventory cursor filter mismatch')
                records = self._oracle_inventories.get(snapshot)
                if records is None:
                    raise ReaderError(409, 'stale', 'the session list was read again meanwhile; reload it')
            else:
                stage, native_cursor, position, records = 'host', cursor, 0, []
                snapshot = secrets.token_urlsafe(12)
        if not cursor:
            try:
                if isinstance(prefetched, ReaderError):
                    raise prefetched
                records = prefetched
                if live:
                    records = [r for r in records if not self._ended(r)]
                if role is not None:
                    try:
                        health = self._inventory_call('health')
                        if isinstance(health, dict) and inventory_health is not None:
                            inventory_health.update(health)
                        window = health.get('list_window_days') if isinstance(health, dict) else None
                        if type(window) in (int, float) and math.isfinite(window) and window > 0:
                            list_window_days = window
                    except ReaderError:
                        pass
                    records = [r for r in records if r.get('role') == role]
                placed = self._placed(records)
                waiting = time.monotonic()
                with self.history_lock if role is None else nullcontext():
                    if role is None and self._operation.list_timing is not None:
                        self._operation.list_timing['waited_ms'] += (time.monotonic() - waiting) * 1000
                    self._learn_windows(records)
                    if role is None:
                        records = self._order_records(records)
                    else:
                        for record in records:
                            record['createdAt'] = self._record_created(record)
                        records.sort(key=lambda r: r['createdAt'], reverse=True)
                    successors = self._successors(records)
                    records = [self._inventory_record(r, successors.get(r.get('execution_id')),
                                                      host_row_fields(r, placed.get(r.get('execution_id'))))
                               for r in records]
            except ReaderError as error:
                if role is not None or storeRef == self.store_ref:
                    raise
                native = self.history.sessions(storeRef=storeRef, workspace=workspace)
                for row in native['sessions']:
                    row.update(role=row.get('role', 'history'), executionId=None, generation=None,
                               state='unmanaged-history')
                native['diagnostics'].append({'source': 'host', 'status': error.status,
                                              'message': str(error)})
                native['listWindowDays'] = None
                return native
        if stage == 'host' and position < len(records):
            rows = []
            end = min(position + HOST_INVENTORY_PAGE, len(records))
            for record in records[position:end]:
                execution, generation = record.get('execution_id'), record.get('generation')
                if (not isinstance(execution, str) or not execution.startswith('cc-') or
                        type(generation) is not int):
                    continue
                if storeRef not in (None, self.store_ref) or (workspace is not None and record.get('cwd') != workspace):
                    continue
                idx = self._cached_index(execution)
                row = {'storeRef': self.store_ref,
                       'sessionRef': self._ref('session', (execution, generation)),
                       'targetRef': self._ref('archive' if self._ended(record) else 'target', (execution, generation)),
                       'uuid': record['uuid'], 'title': record['title'],
                       'cwd': record['cwd'], 'status': record.get('state', 'unknown'),
                       'fileEpoch': idx.epoch if idx else None,
                       'scopes': [{'label': 'main', 'scopeRef': self._ref('scope', (execution, generation, 'main'))}],
                       'source': 'host', 'role': record['role'],
                       'executionId': record['executionId'], 'generation': record['generation'],
                       'createdAt': record.get('createdAt') or None,
                       'state': record.get('state', 'unknown'), 'liveState': self._live_state(record),
                       'capabilities': self._capabilities(record),
                       'lifecycle': record.get('lifecycle', self._lifecycle(record)),
                       'historySeam': {'policy': 'independent-provenance',
                                       'message': 'Prior native history is an explicit separate source boundary; '
                                                  'only UUID+scope+exact content witnessed mirrors are hidden.'}}
                for key in ('displayRole', 'roleSource', 'managerSession', 'lineage', 'socket', 'account', 'trimmed'):
                    if key in record:
                        row[key] = record[key]
                if 'successor' in record:
                    row['successor'] = record['successor']
                if record.get('reconnectBlocked'):
                    row['reconnectBlocked'] = record['reconnectBlocked']
                if record.get('lastContext'):
                    row['lastContext'] = record['lastContext']
                rows.append(row)
            more = end < len(records) or (role is None and storeRef != self.store_ref)
            next_stage = 'host' if end < len(records) else 'native'
            return envelope(sessions=rows, diagnostics=[], hasMore=more,
                            nextCursor=self._inventory_cursor((next_stage, None, end), snapshot, records,
                                                              filters) if more else None,
                            status='discovering' if more else 'complete', listWindowDays=list_window_days)
        if role is not None or storeRef == self.store_ref:
            return envelope(sessions=[], diagnostics=[], hasMore=False, nextCursor=None, status='complete',
                            listWindowDays=list_window_days)
        raise AssertionError('the oracle is host-store only')


def oracle_walk(facade, *, view='week', role=None, live=False, workspace=None):
    """Drive the frozen ``_host_list`` + ``_sessions`` exactly as today's public ``sessions`` does.

    Returns ``(rows, last_answer, host_load)``: every page's rows in order, the final answer (its
    ``listWindowDays`` and ``status`` are today's), and the ``hostLoad`` the public wrapper would attach.
    """
    health = {}
    prefetched = facade._host_list(live=live, view=view, role=role, health=health)
    answer = facade._sessions(None, facade.store_ref, workspace, role, live, view, prefetched, health)
    rows, cursor = list(answer['sessions']), answer.get('nextCursor')
    while cursor:
        answer = facade._sessions(cursor, facade.store_ref, workspace, role, live, view, None, None)
        rows.extend(answer['sessions'])
        cursor = answer.get('nextCursor')
    load = health.get('load')
    host_load = {key: load.get(key) for key in ('rows_behind_sets', 'loop_lag_ms_max_60s')} \
        if isinstance(load, dict) else None
    return rows, answer, host_load
