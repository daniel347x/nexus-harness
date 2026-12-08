"""P2 §4.10 & N7: typed collection_refusal codes, the envelope sort, and host-wide envelope_unreviewed memory."""
import json
import pytest

from claude_headless import launch
from claude_headless.catalog import rules
from claude_headless.store import Store
from session_card import add_item, item


def _qualified_record(**overrides):
    record = {
        'execution_id': 'cc-00000000-0000-4000-8000-000000000001',
        'generation': 1,
        'launch': {
            'collector_envelope': {
                'eligible': True,
                'reasons': [],
                'facts': {},
            }
        },
        'native_effective_settings': {
            'autoCompactEnabled': False,
            'idleCompaction': False,
            'autoMemoryEnabled': False,
            'fastMode': False,
            'env': {
                'DISABLE_CRON': '1',
                'CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS': '1',
            },
        },
        'native_effective_settings_generation': 1,
        'primary_turn_cursor': None,
        'native_state_push_cursor': None,
        'unknown_system_subtypes': [],
    }
    record.update(overrides)
    return record


def test_parent_stripped_env_name_is_collectable_and_raises_nothing():
    for stripped in ('CLAUDE_CODE_CHILD_NOTES_DIR', 'CLAUDE_CODE_STARTER_READS_FOLDER_SETTINGS'):
        record = _qualified_record(launch={
            'collector_envelope': {
                'eligible': False,
                'reasons': [f'unknown_env_names: {stripped}'],
                'facts': {'unknown_env_names': [stripped]},
            }
        })
        assert rules.collection_refusal(record) is None
        assert rules.unreviewed_envelope_names(record) == []


def test_unreviewed_env_name_is_collectable_and_raised_once_host_wide(tmp_path):
    first = _qualified_record(
        execution_id='cc-00000000-0000-4000-8000-000000000001',
        launch={
            'collector_envelope': {
                'eligible': False,
                'reasons': ['unknown_env_names: CLAUDE_CODE_FUTURE_UNREVIEWED_FLAG'],
                'facts': {'unknown_env_names': ['CLAUDE_CODE_FUTURE_UNREVIEWED_FLAG']},
            }
        },
    )
    second = _qualified_record(
        execution_id='cc-00000000-0000-4000-8000-000000000002',
        launch={
            'collector_envelope': {
                'eligible': False,
                'reasons': ['unknown_env_names: CLAUDE_CODE_FUTURE_UNREVIEWED_FLAG'],
                'facts': {'unknown_env_names': ['CLAUDE_CODE_FUTURE_UNREVIEWED_FLAG']},
            }
        },
    )
    assert rules.collection_refusal(first) is None
    assert rules.collection_refusal(second) is None
    assert rules.unreviewed_envelope_names(first) == ['CLAUDE_CODE_FUTURE_UNREVIEWED_FLAG']

    store = Store(tmp_path / 'state')
    try:
        fresh_first = store.claim_envelope_unreviewed(rules.unreviewed_envelope_names(first))
        assert fresh_first == ['CLAUDE_CODE_FUTURE_UNREVIEWED_FLAG']
        first_items = []
        for name in fresh_first:
            first_items = add_item(first_items, item(
                first['execution_id'], first['generation'], f'envelope_unreviewed:{name}',
                raised_at=1000.0, detail={'name': name}))
        assert [row['reason'] for row in first_items] == ['envelope_unreviewed:CLAUDE_CODE_FUTURE_UNREVIEWED_FLAG']

        fresh_second = store.claim_envelope_unreviewed(rules.unreviewed_envelope_names(second))
        assert fresh_second == []
        stored = store.meta_get('lifecycle.envelope_unreviewed_raised')
        assert stored == ['CLAUDE_CODE_FUTURE_UNREVIEWED_FLAG']
    finally:
        store.db.close()

    # Memory persists in the existing meta table across a host restart.
    reopened = Store(tmp_path / 'state')
    try:
        assert reopened.claim_envelope_unreviewed(rules.unreviewed_envelope_names(second)) == []
        row = reopened.db.execute("SELECT value FROM meta WHERE key='lifecycle.envelope_unreviewed_raised'").fetchone()
        assert json.loads(row[0]) == ['CLAUDE_CODE_FUTURE_UNREVIEWED_FLAG']
    finally:
        reopened.db.close()


def test_unknown_profile_keys_do_not_refuse_and_rejudge_against_reviewed_lists(monkeypatch):
    record = _qualified_record(launch={
        'collector_envelope': {
            'eligible': False,
            'reasons': ['unknown_profile_keys: attribution, unreviewedFutureKey'],
            'facts': {'unknown_profile_keys': ['attribution', 'unreviewedFutureKey']},
        }
    })
    assert rules.collection_refusal(record) is None
    assert rules.unreviewed_envelope_names(record) == ['unreviewedFutureKey']

    monkeypatch.setattr(launch, 'ENVELOPE_REVIEWED_PROFILE_KEYS',
                        launch.ENVELOPE_REVIEWED_PROFILE_KEYS | frozenset({'unreviewedFutureKey'}))
    assert rules.unreviewed_envelope_names(record) == []


@pytest.mark.parametrize('prefix', sorted(rules.ENVELOPE_PROOF_REASONS))
def test_every_needed_envelope_reason_still_refuses_with_typed_code(prefix):
    record = _qualified_record(launch={
        'collector_envelope': {
            'eligible': False,
            'reasons': [f'{prefix}: synthetic test refusal'],
        }
    })
    refusal = rules.collection_refusal(record)
    assert isinstance(refusal, dict)
    assert refusal['code'] == prefix
    assert 'launch envelope not collectable' in refusal['text']
    assert prefix in refusal['text']


def test_mixed_envelope_with_unreviewed_name_and_cron_gate_open_still_refuses():
    record = _qualified_record(launch={
        'collector_envelope': {
            'eligible': False,
            'reasons': [
                'unknown_env_names: CLAUDE_CODE_FUTURE_UNREVIEWED_FLAG',
                "cron_gate_open: DISABLE_CRON is not '1' in the effective environment",
            ],
        }
    })
    refusal = rules.collection_refusal(record)
    assert refusal['code'] == 'cron_gate_open'
    assert 'cron_gate_open' in refusal['text']
    assert 'unknown_env_names' not in refusal['text']
    assert rules.unreviewed_envelope_names(record) == ['CLAUDE_CODE_FUTURE_UNREVIEWED_FLAG']


def test_native_readback_and_malformed_refusals_return_typed_codes():
    assert rules.collection_refusal(_qualified_record(launch='bad'))['code'] == 'launch_malformed'
    assert rules.collection_refusal(_qualified_record(launch={}))['code'] == 'launch_malformed'
    assert rules.collection_refusal(_qualified_record(launch={'collector_envelope': {'eligible': False}}))['code'] == 'launch_malformed'

    assert rules.collection_refusal(_qualified_record(native_effective_settings=None))['code'] == 'no_settings_readback'
    assert rules.collection_refusal(_qualified_record(native_effective_settings_generation=2))['code'] == 'no_settings_readback'

    for key in ('autoCompactEnabled', 'idleCompaction', 'autoMemoryEnabled', 'fastMode'):
        bad = _qualified_record()
        bad['native_effective_settings'][key] = True
        assert rules.collection_refusal(bad)['code'] == f'setting_not_false:{key}'

    hooks_rec = _qualified_record()
    hooks_rec['native_effective_settings']['hooks'] = {'PreToolUse': []}
    assert rules.collection_refusal(hooks_rec)['code'] == 'settings_hooks'

    aux_rec = _qualified_record()
    aux_rec['native_effective_settings']['promptSuggestions'] = True
    assert rules.collection_refusal(aux_rec)['code'] == 'auxiliary_feature:promptSuggestions'

    no_env = _qualified_record()
    no_env['native_effective_settings'].pop('env')
    assert rules.collection_refusal(no_env)['code'] == 'no_env_block'

    cron_open = _qualified_record()
    cron_open['native_effective_settings']['env']['DISABLE_CRON'] = '0'
    assert rules.collection_refusal(cron_open)['code'] == 'cron_gate_open'

    state_off = _qualified_record()
    state_off['native_effective_settings']['env']['CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS'] = '0'
    assert rules.collection_refusal(state_off)['code'] == 'state_events_off'

    no_push = _qualified_record(primary_turn_cursor='1:1', native_state_push_cursor=None)
    assert rules.collection_refusal(no_push)['code'] == 'state_push_missing'

    subtype = _qualified_record(unknown_system_subtypes=['future_event'])
    assert rules.collection_refusal(subtype)['code'] == 'unknown_subtype'
    assert 'future_event' in rules.collection_refusal(subtype)['text']
