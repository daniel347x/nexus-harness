"""P3 W2.4: item favourites retain their envelope and page the existing store."""
import scratch_settings
import http.client
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sys
import threading
import time
from unittest.mock import patch
from urllib.parse import urlencode

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server
from item_stars import ItemStars


def item(n):
    return f'item:opencode:ses_abcdefgh@msg_{n:05d}'


@pytest.fixture
def pane(tmp_path):
    store = ItemStars(tmp_path / 'favorites', tmp_path / 'favorites.lock')
    store.folder.mkdir()
    stars = {item(n): {'pinned_at': n, 'kind': 'message', 'excerpt': f'An item saved as favourite {n}'}
             for n in range(448)}
    retained = {item(n): {'pinned_at': n, 'kind': 'message', 'note': f'A retained note {n}'}
                for n in range(448, 467)}
    store.index_path.write_text(json.dumps({'schemaVersion': 1, 'stars': stars, 'retained': retained}))
    httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
    httpd.item_stars = store
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd, store, stars, retained
    httpd.shutdown()
    httpd.server_close()
    thread.join(5)


def get(pane, **query):
    connection = http.client.HTTPConnection('127.0.0.1', pane[0].server_port, timeout=5)
    started = time.perf_counter()
    connection.request('GET', '/api/marks/item-favorites' + ('?' + urlencode(query) if query else ''))
    response = connection.getresponse()
    raw = response.read()
    elapsed = (time.perf_counter() - started) * 1000
    connection.close()
    return response.status, json.loads(raw), elapsed, len(raw)


def test_keeps_the_unchanged_envelope(pane):
    status, first, _, _ = get(pane)
    assert status == 200
    status, answer, elapsed, size = get(pane, rev=first['revision'])
    assert status == 200
    assert answer == {'schemaVersion': 1, 'kind': 'item-favorites',
                      'revision': first['revision'], 'unchanged': True}
    print(f'Item favourites unchanged: {elapsed:.3f} ms, {size} bytes, 448 favourites')


def test_unchanged_does_not_parse_or_copy_the_store_again(pane):
    first = get(pane)[1]
    with patch.object(pane[1], '_classify_index', side_effect=AssertionError('unchanged read parsed the index')):
        status, answer, elapsed, _ = get(pane, rev=first['revision'])
    assert status == 200
    assert answer['unchanged'] is True
    assert elapsed <= 50


def test_first_and_changed_full_reads_page_at_most_200_items(pane):
    after, revision, entries, notes, noted = None, None, {}, {}, {}
    while True:
        query = {'limit': 999}
        if after is not None:
            query.update(rev=revision, after=after)
        status, answer, _, _ = get(pane, **query)
        assert status == 200, answer
        assert len(answer['entries']) <= 200
        assert not set(entries) & set(answer['entries'])
        assert set(answer['retainedNotes']) <= set(answer['entries'])
        assert set(answer['retainedNoted']) <= set(answer['entries'])
        entries.update(answer['entries'])
        notes.update(answer['retainedNotes'])
        noted.update(answer['retainedNoted'])
        revision = revision or answer['revision']
        assert answer['revision'] == revision
        after = answer['nextAfter']
        if after is None:
            break
    assert set(entries) == set(pane[2]) | set(pane[3])
    assert all(entries[key]['starred'] is True for key in pane[2])
    assert all(entries[key]['starred'] is False for key in pane[3])
    assert notes == {key: value['note'] for key, value in pane[3].items()}
    assert noted == pane[3]


def test_a_changed_store_restarts_a_page_walk(pane):
    status, first, _, _ = get(pane, limit=2)
    assert status == 200, first
    document = json.loads(pane[1].index_path.read_text())
    document['stars'][item(0)]['excerpt'] = 'Changed between two page reads'
    pane[1].index_path.write_text(json.dumps(document))
    status, next_page, _, _ = get(pane, rev=first['revision'], after=first['nextAfter'], limit=2)
    assert status == 200
    assert next_page['revision'] != first['revision']
    assert list(next_page['entries']) == [item(0), item(1)]


def test_paging_uses_item_stars_own_revision_and_uncached_still_rechecks_damage(pane):
    first = get(pane)[1]
    assert first['revision'] == pane[1].revision()
    pane[1].index_path.write_text('{broken')
    status, answer, _, _ = get(pane, rev=first['revision'], uncached=1)
    assert (status, answer['status']) == (502, 'read-failure')


def test_missing_store_stays_empty_and_invalid_page_fields_are_schema_errors(pane):
    for query in ({'limit': 0}, {'limit': 'bad'}, {'after': ''}):
        assert get(pane, **query)[0] == 400
    pane[1].index_path.unlink()
    status, answer, _, _ = get(pane)
    assert status == 200
    assert answer['entries'] == {}
    assert answer['revision'] == '0'
    assert answer['nextAfter'] is None
