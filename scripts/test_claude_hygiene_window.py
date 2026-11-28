"""Line E · item 89's window, option (iii) ([ap:BQKQDF] 114(2), 116), and the start's frozen heap (115).

While the Catalog builds its cards, v1 ``list`` and ``program_activity`` wait for it and answer from the cards; the
card selections the core reads answer from the cards that follow their records plus the start's whole-walk notes; the
old path's whole-store inventory is never filled; the notes go with one ``malloc_trim`` once the Catalog serves. The
start's retained heap is frozen by exactly one serve part, in both rows modes, and unfrozen at stop.
"""
import asyncio
import gc
import json
import re
import sqlite3
from pathlib import Path

import pytest

import claude_headless.host as host_module
from test_claude_cost_passes import build, close, host_on

EXTRAS = {'manager': {'role': 'Manager'}, 'orphan': {'state': 'ownership_unknown', 'owner': 'unknown'},
          'forgetting': {'archived': {'at': 1, 'key': 'k', 'by': 'test'}, 'forget_pending': True},
          'unsettled': {'pending_message_uuids': ['m']}}


def fresh_store(root, n=120):
    """F's fixture (n finished records, no cards: a first build is owed) plus one record per card selection."""
    build(root, n)
    db = sqlite3.connect(root / 'host.sqlite3')
    try:
        sid, text = db.execute('SELECT sid, record FROM sessions ORDER BY rowid LIMIT 1').fetchone()
        base = json.loads(text)
        made = {}
        for index, (name, fields) in enumerate(EXTRAS.items()):
            extra = f'{index + 1:08x}-0000-4000-8000-00000000e000'
            record = {**base, 'native_uuid': extra, 'execution_id': 'cc-' + extra, **fields}
            db.execute('INSERT OR REPLACE INTO sessions VALUES (?,?)', (extra, json.dumps(record)))
            made[name] = extra
        db.commit()
    finally:
        db.close()
    return made


def by_rule(host, condition):
    """The selection by its rule over every record, read straight from the table (the oracle)."""
    rule = host.CARD_SELECTIONS[condition]
    return sorted(sid for sid, text in host.store.db.execute('SELECT sid, record FROM sessions')
                  if rule(json.loads(text)))


def test_a_first_build_answers_list_and_activity_from_the_cards_never_the_inventory(tmp_path):
    root = tmp_path / 'state'
    fresh_store(root)
    host = host_on(root)
    try:
        assert not host.catalog.ready and host.startup['walk'] == 'whole' and host.store.inventory is None
        params = {'all': True, 'summary': True, 'paged': True, 'limit': 50}
        waited = asyncio.run(host.dispatch({'method': 'list', 'params': params}))
        assert host.catalog.serving() and host.store.inventory is None  # built, and the whole store never read
        again = asyncio.run(host.dispatch({'method': 'list', 'params': params}))
        assert waited['records'] and ([row['execution_id'] for row in waited['records']]
                                      == [row['execution_id'] for row in again['records']])
        activity = asyncio.run(host.dispatch({'method': 'program_activity', 'params': {}}))
        assert isinstance(activity, dict) and host.store.inventory is None
    finally:
        close(host)


def test_list_waits_for_the_runner_while_health_and_state_answer(tmp_path):
    root = tmp_path / 'state'
    made = fresh_store(root, n=400)
    host = host_on(root)

    async def body():
        runner = next(part for part in host.serve_parts if type(part).__name__ == '_Runner')
        await runner.start()  # the Catalog's own background build, as Host.serve starts it
        try:
            asked = asyncio.ensure_future(host.dispatch({'method': 'list', 'params': {'role': 'Manager', 'all': True}}))
            await asyncio.sleep(0)
            health = await host.dispatch({'method': 'health', 'params': {}})
            state = await host.dispatch({'method': 'state', 'params': {'execution_id': 'cc-' + made['manager']}})
            assert 'questions' not in health or host.catalog.ready  # answered at once, mid-build
            assert state['execution_id'] == 'cc-' + made['manager']
            answer = await asyncio.wait_for(asked, 60)
            assert host.catalog.ready
            return answer
        finally:
            await runner.stop()
    try:
        answer = asyncio.run(body())
        rows = answer['records'] if isinstance(answer, dict) else answer
        assert 'cc-' + made['manager'] in [row['execution_id'] for row in rows]
        assert host.store.inventory is None
    finally:
        close(host)


def test_card_selections_during_a_first_build_read_the_walks_notes_and_follow_writes(tmp_path):
    root = tmp_path / 'state'
    made = fresh_store(root)
    host = host_on(root)
    try:
        assert not host.catalog.ready and host.start_noted is not None
        for condition in host.CARD_SELECTIONS:
            assert host.cards_where(condition) == by_rule(host, condition), condition
        assert host.store.inventory is None
        record = host.store.get('sessions', made['manager'])
        record['role'] = 'worker'
        host.store.put('sessions', made['manager'], record)  # its card now follows the record, mid-build
        assert made['manager'] not in host.cards_where("role='Manager'")
        assert host.cards_where("role='Manager'") == by_rule(host, "role='Manager'")
        assert host.store.inventory is None
    finally:
        close(host)


def test_the_window_closes_with_its_notes_dropped_and_one_trim(tmp_path, monkeypatch):
    root = tmp_path / 'state'
    fresh_store(root)
    host = host_on(root)
    trims = []
    monkeypatch.setattr(host_module, 'malloc_trim', lambda: trims.append(1))
    try:
        asyncio.run(host.lifecycle_tick())
        assert host.start_noted is not None and trims == []  # still building: the notes answer
        host.catalog.run_pending(budget=60)
        asyncio.run(host.lifecycle_tick())
        asyncio.run(host.lifecycle_tick())
        assert host.start_noted is None and trims == [1]
    finally:
        close(host)


def test_the_start_heap_is_frozen_by_one_serve_part_and_unfrozen_at_stop(tmp_path):
    source = Path(host_module.__file__).read_text()
    assert len(re.findall(r'\bgc\.freeze\(\)', source)) == 1  # one freeze for both rows modes (backfill_rows has none)
    root = tmp_path / 'state'
    fresh_store(root, n=20)
    host = host_on(root)
    try:
        frozen = [part for part in host.serve_parts if isinstance(part, host_module.StartHeapFrozen)]
        assert len(frozen) == 1 and host.serve_parts[-1] is frozen[0]  # last: the start is done
        asyncio.run(frozen[0].start())
        assert gc.get_freeze_count() > 0
        asyncio.run(frozen[0].stop())
        assert gc.get_freeze_count() == 0
    finally:
        gc.unfreeze()
        close(host)
