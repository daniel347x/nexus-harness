"""R2 release obligations survive checkpoint failure and restart without owning termination slots."""
import asyncio
import copy
from types import SimpleNamespace

from claude_headless import close_task
from test_neon_close_task import native, feed  # noqa: F401
from session_card import item


def test_one_failed_checkpoint_does_not_block_other_watch_retirements():
    async def scenario():
        calls = []
        sync = SimpleNamespace(release_session_watches=lambda sid, gen, **kw:
                               calls.append((sid, gen, kw['timeout_s'])) or
                               {'retired': 1, 'remaining': 0, 'busy': False})
        owner = SimpleNamespace(sessions={}, releasing={}, syncer=sync)
        for sid in ('bad', 'good'):
            record = {'native_uuid': sid, 'execution_id': 'cc-' + sid, 'generation': 1,
                      'owner': 'gone', 'state': 'exited', 'exited_at': 1,
                      'release': {'generation': 1, 'outstanding': ['syncer_watch'], 'released_at': None}}
            def update(record=record, sid=sid, **changes):
                if sid == 'bad':
                    raise OSError('host_durability_unhealthy: injected checkpoint failure')
                record.update(changes)
            owner.releasing[(sid, 1)] = SimpleNamespace(
                sid=sid, host=owner, record=record, process=None, tasks=[], lock_fd=None,
                update=update, _release_drained=True)
        close_task.release_tick(owner)
        assert calls == [('bad', 1, .05), ('good', 1, .05)]
        assert ('good', 1) not in owner.releasing
        bad = owner.releasing[('bad', 1)]
        assert bad.record['release']['released_at'] is None
        assert bad.record['release']['outstanding'] == ['syncer_watch']
        assert bad._release_error.startswith('host_durability_unhealthy:')
    asyncio.run(scenario())


def test_restart_restores_previous_generation_release_without_clobbering_successor(feed, monkeypatch, tmp_path):
    async def scenario():
        old, _ = native(feed, monkeypatch, tmp_path)
        old.process.exit()
        old.record.update(owner='gone', exited_at=1)
        close_task.begin_release(feed, old)
        prior = copy.deepcopy(old.record)
        record = copy.deepcopy(prior)
        record.update(generation=2, owner='owned', state='ready', last_input_uuid='new input',
                      close={'state': 'none', 'generation': 2},
                      release={'generation': 2, 'outstanding': [], 'released_at': None,
                               'previous': [copy.deepcopy(prior['release'])]},
                      generation_history=[{'generation': 1, 'exited_at': 1,
                                           'close': prior['close'], 'release': prior['release']}])
        feed.store.agy_put('execution', old.sid, record)
        restarted = SimpleNamespace(store=feed.store, host=feed.host, sessions={})
        close_task.reconstruct_releases(restarted, record)
        assert (old.sid, 1) in restarted.releasing
        close_task.release_tick(restarted)
        result = feed.store.agy_get('execution', old.sid)
        assert result['generation'] == 2 and result['last_input_uuid'] == 'new input'
        assert result['close'] == {'state': 'none', 'generation': 2}
        [previous] = result['release']['previous']
        assert previous['generation'] == 1 and previous['outstanding'] == [] and previous['released_at']
        assert not restarted.releasing
    asyncio.run(scenario())


def test_restart_does_not_invent_absence_from_silent_release_history():
    owner = SimpleNamespace(sessions={}, store=None)
    record = {'native_uuid': 'fixture', 'generation': 2,
              'release': {'generation': 2, 'outstanding': [], 'released_at': None,
                          'previous': [{'generation': 1, 'outstanding': ['readers'], 'released_at': None}]},
              'generation_history': [{'generation': 1}]}
    before = copy.deepcopy(record)
    close_task.reconstruct_releases(owner, record)
    assert not owner.releasing and record == before


def test_witnessed_retirement_clears_only_the_requested_generations_legacy_collector_cause():
    record = {"execution_id": "cc-legacy", "generation": 2, "items": [
        item("cc-legacy", 1, "stalled:advisory", raised_at=1),
        item("cc-legacy", 2, "stalled:advisory", raised_at=2),
        item("cc-legacy", 1, "release_stuck", raised_at=1),
    ]}
    before = copy.deepcopy(record)
    assert close_task.retire_collection_items(record, 1, at=10)
    assert record["items"][0]["disposed"] == {
        "how": "cause_gone", "at": 10,
        "by": {"kind": "collector", "ref": "cause_gone", "attested": True}}
    assert record["items"][1:] == before["items"][1:]
    assert not close_task.retire_collection_items(record, 1, at=11)
    assert record["generation"] == 2
