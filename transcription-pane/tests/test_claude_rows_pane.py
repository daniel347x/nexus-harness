"""Rows IPC versus the same replay fixture, through real ephemeral pane HTTP. Never a Host."""
import copy
import json
import tempfile
import threading
import unittest
from collections import Counter
from http.server import ThreadingHTTPServer
from urllib.parse import urlencode
from unittest.mock import patch

from test_claude_live import InertHost, EX
import test_claude_live as fixtures
import server
import claude_live as live
from claude_reader import ClaudeReader, ReaderError


class RowsHost(InertHost):
    def __init__(self):
        super().__init__()
        self.enabled, self.status, self.epoch = False, 'complete', 'rows-fixture'
        self.fail, self.hook, self.registry = None, None, True
        self.record['activity'] = {'state': 'writing', 'lastEventAt': None}

    def build(self):
        reader = live.ClaudeFacade(ClaudeReader([]), CheckedClient(self, rows=False))
        idx = reader._index_live(EX)
        reader._refresh(idx)
        assert idx.status == 'complete'
        self.projection = copy.deepcopy(idx)
        counts = Counter()
        for row in self.projection.rows:
            row['seq'] = counts[row['scope']]
            counts[row['scope']] += 1
        self.counts = dict(counts)
        self.enabled = True

    def call(self, method, **params):
        family = ('rows', 'rows_changed', 'row_witnesses', 'row_diagnostics')
        if method == 'health':
            self.calls.append((method, params))
            return {'implemented': list(family) if self.enabled else [], 'row_schema': 1}
        if method not in family:
            return super().call(method, **params)
        self.calls.append((method, params))
        if self.fail == method:
            raise ReaderError(409, 'refused', 'injected rows read error')
        idx = self.projection
        result = dict(epoch=self.epoch if self.status != 'absent' else None,
            status=self.status if self.status != 'absent' else 'queued', counts=self.counts,
            as_of=len(self.events), built_through=len(self.events))
        limit = min(params.get('limit', 100), 500)
        if method == 'row_witnesses':
            result['witnesses'] = list(idx.content_witnesses)
        elif method == 'row_diagnostics':
            offset = params.get('offset', 0)
            result.update(diagnostics=idx.diagnostics[offset:offset+limit],
                has_more=offset+limit < len(idx.diagnostics),
                next_offset=offset+limit if offset+limit < len(idx.diagnostics) else None)
        else:
            scope = params.get('scope', 'main')
            rows = [r for r in idx.rows if r['scope'] == scope]
            if method == 'rows_changed':
                point = (params['since_changed'], params.get('after_seq', -1))
                rows = sorted((r for r in rows if (r['changed'], r['seq']) > point),
                              key=lambda r: (r['changed'], r['seq']))
                result.update(rows=rows[:limit], has_more=len(rows)>limit)
                if result['has_more']:
                    result['next'] = [rows[limit-1]['changed'], rows[limit-1]['seq']]
            else:
                assert sum(k in params for k in ('from_seq', 'by_origin', 'agent_window')) <= 1
                if 'agent_window' in params:
                    assert 'scope' not in params, 'all-agent window must omit scope'
                    lo, hi = params['agent_window']
                    rows = [r for r in idx.rows if r['scope'].startswith('agent:') and
                            lo < r['ordinal'] and (hi is None or r['ordinal'] < hi)]
                elif 'by_origin' in params:
                    rows = [r for r in idx.rows if r['origin'] == params['by_origin']]
                else:
                    start = params.get('from_seq', max(0, len(rows)-limit))
                    rows = [r for r in rows if r['seq'] >= start]
                offset = params.get('incident_offset', 0)
                result.update(rows=rows[:limit], has_more=len(rows)>limit,
                    next_from_seq=rows[limit-1]['seq']+1 if len(rows)>limit else None,
                    incidents=idx.incidents[offset:offset+100], incident_count=len(idx.incidents))
                if len(rows)>limit and 'agent_window' in params:
                    result['next_after_ordinal'] = rows[limit-1]['ordinal']
                if self.registry:
                    result['agent_info'] = [{'generation': g, 'call': c, **info}
                                           for (g,c), info in idx.agent_info.items()]
        # Exercise the actual JSON wire, including lists and stringified block-map keys.
        result = json.loads(json.dumps(result))
        if self.hook:
            self.hook(method, params)
        return result


class CheckedClient(live.PaneHostClient):
    def __init__(self, host, rows=True):
        self.host, self.rows = host, rows

    def call(self, method, **params):
        assert method in live.PaneHostClient.METHODS, 'missing read whitelist: '+method
        if method == 'health' and not self.rows:
            return {'implemented': []}
        return self.host.call(method, **params)


def normalized(value):
    if isinstance(value, list):
        return [normalized(v) for v in value]
    if not isinstance(value, dict):
        return value
    out = {}
    for k, v in value.items():
        if k in ('rowSource', 'sourceProgress', 'indexRevision', 'snapshotRevision', 'revision', 'readAt'):
            continue
        if k.endswith('Ref') or k.endswith('Cursor') or k in ('fileEpoch', 'contextIdentity', 'indexingContinuation'):
            out[k] = bool(v)
        elif k == 'key' or k == 'after':
            # Activity keys include per-process refs; compare their stable presence/type.
            out[k] = bool(v)
        else:
            out[k] = normalized(v)
    return out


class RowsPaneTests(unittest.TestCase):
    request, page, address = fixtures.LiveTests.request, fixtures.LiveTests.page, fixtures.LiveTests.address

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.host = RowsHost()
        self.reader = self.facade()
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.claude_reader = self.reader
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.httpd.server_address[1]

    def tearDown(self):
        self.httpd.shutdown(); self.httpd.server_close(); self.thread.join()
        self.temp.cleanup()

    def facade(self, rows=True):
        return live.ClaudeFacade(ClaudeReader([{'id':'fixture','root':self.temp.name}]), CheckedClient(self.host, rows))

    def seed(self, count=230):
        self.host.user('Dan 🌈')
        for n in range(count-1):
            self.host.frame('assistant', [{'type':'text','text':'answer '+str(n)},
                *([{'type':'tool_use','id':'c'+str(n),'name':'Read','input':{'secret':'TOOL'}}] if n%9==0 else [])], 'a'+str(n))
        self.host.build()

    def test_http_pages_and_tail_equal_replay_and_ordinary_tail_is_last_page(self):
        self.seed()
        address = self.address()
        fallback = self.facade(rows=False)
        other = fallback.sessions()['sessions'][0]
        args = dict(sessionRef=other['sessionRef'], scopeRef=other['scopes'][0]['scopeRef'], fromSeq=0)
        current = {**address, 'fromSeq':0}
        while True:
            a, b = self.page(current), fallback.events(**args)
            self.assertEqual(a['rowSource'], 'host')
            self.assertEqual(normalized(a), normalized(b))
            if not a['hasMore']:
                break
            current = {**address,'cursor':a['nextCursor']}
            args = {k:v for k,v in args.items() if k != 'fromSeq'}
            args['cursor'] = b['nextCursor']
        tail = self.page(address)
        b = fallback.events(sessionRef=other['sessionRef'],scopeRef=other['scopes'][0]['scopeRef'],fromSeq=130)
        self.assertEqual(normalized(tail), normalized(b))
        self.assertEqual([r['seq'] for r in tail['events']], list(range(130,230)))
        self.assertFalse(tail['hasMore'])

    def test_tail_auxiliary_continuations_equal_fallback_until_exhausted(self):
        self.seed(1)
        for n in range(240):
            self.host.add(kind='incident', detail={'incident_id':'i'+str(n),'category':'unknown'})
            self.host.add(kind='malformed_frame', detail={})
        self.host.build()
        address = self.address()
        fallback = self.facade(False)
        other = fallback.sessions()['sessions'][0]
        args = dict(sessionRef=other['sessionRef'],scopeRef=other['scopes'][0]['scopeRef'],fromSeq=0)
        current = address
        incidents, diagnostics = [], []
        while True:
            a, b = self.page(current), fallback.events(**args)
            self.assertEqual(normalized(a), normalized(b))
            incidents.extend(a['incidents']); diagnostics.extend(a['diagnostics'])
            if not a['hasMore']:
                break
            current = {**address,'cursor':a['nextCursor']}
            args.pop('fromSeq',None); args['cursor'] = b['nextCursor']
        self.assertEqual(len(incidents),240)
        self.assertEqual(len(diagnostics),240)

    def test_fallback_matrix_complete_gate_and_errors(self):
        self.seed(3)
        for status, registry, fail, enabled in [('running',True,None,True),('queued',True,None,True),
                ('absent',True,None,True),('complete',True,None,False),
                ('complete',False,None,True),('complete',True,'rows',True),
                ('complete',True,'row_diagnostics',True),('complete',True,'rows_changed',True)]:
            with self.subTest(status=status,registry=registry,fail=fail,enabled=enabled):
                self.host.status,self.host.registry,self.host.fail,self.host.enabled = status,registry,fail,enabled
                self.reader = self.facade(); self.httpd.claude_reader = self.reader
                address = self.address()
                if fail == 'rows_changed':
                    # A valid fallback cursor forces a rows-family failure before checking its mode epoch.
                    self.host.enabled=False
                    first=self.page(address)
                    self.host.enabled=True
                    # Mode changes are intentionally stale-epoch, never revision comparisons.
                    code,_,body=self.request('/api/claude/events?'+urlencode({**address,'cursor':first['deltaCursor']}))
                    self.assertEqual((code,body['status']),(409,'stale-epoch'))
                    continue
                page = self.page(address)
                self.assertEqual(page['rowSource'],'fallback')
                self.assertEqual([e['seq'] for e in page['events']],[0,1,2])

    def test_health_missing_error_or_timeout_falls_back_without_fixture_politeness(self):
        self.seed(3)
        for error in (ValueError('unknown method'), ReaderError(502,'read-failure','health refused'),
                      TimeoutError('health observer timeout')):
            with self.subTest(error=type(error).__name__):
                self.reader=self.facade(); self.httpd.claude_reader=self.reader
                address=self.address()
                original=self.reader.client.call
                def call(method, **params):
                    if method=='health':
                        raise error
                    return original(method, **params)
                with patch.object(self.reader.client,'call',side_effect=call):
                    page=self.page(address)
                self.assertEqual(page['rowSource'],'fallback')
                self.assertEqual([e['seq'] for e in page['events']],[0,1,2])

    def test_restart_reads_by_position_with_durable_epoch_without_history_drain(self):
        self.seed(530)
        address = self.address(); first = self.page(address)
        old = [(r['seq'],r['uuid'],r['kind']) for r in first['events']]
        self.reader = self.facade(); self.httpd.claude_reader = self.reader
        address = self.address(); self.host.calls.clear()
        again = self.page({**address,'fromSeq':430,'fileEpoch':first['fileEpoch']})
        self.assertEqual(again['status'],'complete')
        self.assertEqual(first['fileEpoch'],again['fileEpoch'])
        self.assertEqual(old,[(r['seq'],r['uuid'],r['kind']) for r in again['events']])
        self.assertNotEqual(first['events'][0]['recordRef'],again['events'][0]['recordRef'])
        self.assertFalse(any(m=='replay' for m,p in self.host.calls))

    def test_byte_cut_then_delta_delivers_existing_unsent_rows(self):
        self.seed(20)
        address=self.address()
        prose = self.reader._prose
        with patch.object(live,'PAGE_LIMIT', 68*1024), patch.object(self.reader, '_prose',
                side_effect=lambda r,c: prose(r,c)+'x'*1500):
            first=self.page({**address,'fromSeq':0})
            self.assertTrue(first['hasMore'])
            later=self.page({**address,'cursor':first['deltaCursor']})
        self.assertGreater(len(later['events']),0)
        self.assertEqual(later['events'][0]['seq'],first['events'][-1]['seq']+1)

    def test_interleaved_change_uses_minimum_as_of_and_is_delivered_next_poll(self):
        self.host.user('Dan')
        self.host.stream({'type':'message_start','message':{'id':'open','role':'assistant'}})
        self.host.stream({'type':'content_block_start','index':0,'content_block':{'type':'text','text':'draft'}})
        self.host.build()
        address=self.address(); first=self.page({**address,'fromSeq':0})
        old_revision=len(self.host.events)
        def change(method, params):
            if method == 'rows':
                self.host.hook=None
                self.host.frame('assistant',[{'type':'text','text':'CHANGED'}], 'final', message_id='open')
                self.host.build()
        self.host.hook=change
        middle=self.page({**address,'cursor':first['deltaCursor']})
        self.assertEqual(middle['indexRevision'],old_revision)
        last=self.page({**address,'cursor':middle['deltaCursor']})
        self.assertTrue(any(e['text']=='CHANGED' for e in last['eventUpdates']))


if __name__ == '__main__':
    unittest.main()
