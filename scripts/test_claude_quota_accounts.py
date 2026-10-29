"""Account episode partitioning with an inert SQLite-only host; no login or native reads."""
from claude_headless.quota_wake import QuotaWake
from test_claude_quota_episode_control import AlarmHost


def test_account_identity_not_epoch_or_label_partitions_normalized_windows(tmp_path):
    host = AlarmHost(tmp_path / 'state')
    try:
        wake = QuotaWake(host, lambda: 100)
        a = {'label': 'A', 'identity': 'id-a', 'epoch': 1, 'credentials': 'never retain'}
        b = {'label': 'B', 'identity': 'id-b', 'epoch': 2}
        reset = 1792829400
        first = wake.arm(rate_limit_type='five_hour', resets_at=reset, account=a)
        other = wake.arm(rate_limit_type='five_hour', resets_at=reset, account=b)
        again = wake.arm(rate_limit_type='five_hour', resets_at=reset * 1000 + 123,
                         account={**a, 'label': 'renamed A', 'epoch': 3})
        assert first['episode_id'] == again['episode_id'] != other['episode_id']
        assert first['message_uuid'] == again['message_uuid'] != other['message_uuid']
        assert again['due_at'] == reset + 300
        assert first['account'] == {'label': 'A', 'identity': 'id-a', 'epoch': 1}
        assert all(set(row['account']) == {'label', 'identity', 'epoch'} for row in again['affected'])
        record = {'execution_id': 'cc-fixture', 'generation': 1, 'account': a,
                  'quota_halt': {'rate_limit_type': 'five_hour', 'resets_at': reset}}
        actual = wake.arm(rate_limit_type='five_hour', resets_at=reset, record=record, account=b)
        assert actual['episode_id'] == first['episode_id']
        assert wake.for_record(record)['episode_id'] == first['episode_id']
        text = wake.message(actual)
        assert 'Affected Claude Max account: A' in text and 'not mean all Claude work halted' in text
        huge = {**actual, 'account': {'label': '猫' * 10000, 'identity': 'x' * 10000}}
        assert len(wake.message(huge).encode('utf-8')) <= 4096
    finally:
        host.store.db.close()


def test_legacy_exact_generation_keeps_controls_receipt_identity_not_foreign_reset(tmp_path):
    host = AlarmHost(tmp_path / 'state')
    try:
        wake = QuotaWake(host, lambda: 100)
        record = {'execution_id': 'cc-old', 'generation': 1}
        legacy = wake.arm(rate_limit_type='five_hour', resets_at=500, record=record)
        legacy.pop('account')
        for row in legacy['affected']:
            row.pop('account')
        host.store.put('quota_checks', '', legacy, legacy['episode_id'])
        controlled = wake.control_episode(legacy['episode_id'], 'cancel', 'fixture operator')['record']
        a = {'label': 'A', 'identity': 'id-a', 'epoch': 1}
        own = {**record, 'account': a, 'quota_halt': {'rate_limit_type': 'five_hour', 'resets_at': 500}}
        assert wake.for_record(own)['episode_id'] == legacy['episode_id']
        same = wake.arm(rate_limit_type='five_hour', resets_at=500, record=own)
        assert same['message_uuid'] == controlled['message_uuid']
        assert same['operator_control'] == controlled['operator_control'] and same['due_at'] is None
        foreign = {**own, 'execution_id': 'cc-other', 'account': {'label': 'B', 'identity': 'id-b', 'epoch': 2}}
        assert wake.for_record(foreign) is None
        other = wake.arm(rate_limit_type='five_hour', resets_at=500, record=foreign)
        assert other['episode_id'] != same['episode_id'] and other['due_at'] == 800
    finally:
        host.store.db.close()
