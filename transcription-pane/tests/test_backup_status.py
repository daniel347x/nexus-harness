"""💾 The backup warning box's reading (backup_status.py): live CLI reads, projected with recorded onsets.

No real oc.sh, backup or History read ever runs: a runner stands in for each child. Nothing here touches a
store or a route; server.py's route is C5's.
"""
import scratch_settings  # noqa: F401  (a scratch Library before any pane import)
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import backup_status  # noqa: E402

CLOCK = 1800000000.0  # 2027-01-15T08:00:00Z
UNIT = 'wsl-backup-15m.service'
RED = {
    'state': 'red',
    'problems': ['the vault is missing'],  # the owner's sentence: display only, never an onset source
    'last_run': {'tier': '15m', 'outcome': 'failed', 'finished_at': '2027-01-15T07:30:00Z'},
    'units': {UNIT: {'result': 'failed', 'started_at': '2027-01-15T07:29:00Z',
                     'exited_at': '2027-01-15T07:31:00Z'}},
    'due': {'15m': {'passed_at': '2027-01-15T07:20:00Z'}},
    'alarms': {'A': {'raised_at': '2027-01-15T06:00:00Z', 'detail': 'B shrank'}},
    'verify': {'last_ok': {'finished_at': '2026-11-22T10:52:00Z'},
               'last_failed': {'scope': 'B', 'finished_at': '2026-11-29T10:45:00Z'}},
    'library': {'last_run': {'set': 'daily', 'outcome': 'failed',
                             'finished_at': '2027-01-15T05:00:00Z'}},
    'groups': {'K': {'finished_at': '2027-01-15T04:00:00Z',
                     'missed_repositories': {'/repos/a': {'consecutive': 2}}}},
    'checked_at': '2027-01-15T08:00:00Z',
    'last_success': {'finished_at': '2027-01-15T07:08:00Z'},
    'alarm': None,
}
OK = {'state': 'ok', 'problems': [], 'checked_at': '2027-01-15T08:00:00Z', 'alarm': None,
      'last_success': {'finished_at': '2027-01-15T07:58:00Z'},
      'verify': {'last_ok': {'finished_at': '2026-11-22T10:52:00Z'}}}
DEGRADED = {'state': 'degraded', 'problems': [], 'checked_at': '2027-01-15T08:00:00Z', 'alarm': None,
            'notices': [{'code': 'degraded_capture', 'group': 'A', 'path': f'/home/x/file{i}'} for i in range(13)],
            'unaccounted': [{'path': f'/home/x/stray{i}'} for i in range(4)], 'unaccounted_count': 4,
            'last_success': {'finished_at': '2027-01-15T07:53:00Z'},
            'verify': {'last_ok': {'finished_at': '2027-01-14T10:52:00Z'}}}
HISTORY_OK = {'status': 'complete', 'capture_state': 'ok', 'capture_age_minutes': 3.1, 'settings': {'x': 1}}
HISTORY_STALE = {'capture_state': 'stale', 'capture_age_minutes': 61.0, 'last_capture_at': '2027-01-15T06:00:00Z'}
HISTORY_FAILED = {'capture_state': 'failed', 'capture_age_minutes': 4.0, 'last_capture_at': '2027-01-15T07:56:00Z'}
HISTORY_NEVER = {'capture_state': 'never', 'capture_age_minutes': None, 'last_capture_at': None}


class Runner:
    """Stands in for the synchronous child runner: answers by verb and records every argv and cwd."""

    def __init__(self, backup=(0, OK), history=(0, HISTORY_OK)):
        self.answers = {'backup': backup, 'history': history}
        self.calls = []

    def __call__(self, argv, cwd):
        self.calls.append((list(argv), str(cwd)))
        answer = self.answers[argv[2]]
        if isinstance(answer, Exception):
            raise answer
        code, body = answer
        return code, body if isinstance(body, str) else json.dumps(body), ''


def owner(runner=None):
    return backup_status.BackupStatus(runner=runner or Runner(), clock=lambda: CLOCK)


def test_fixed_argv_read_synchronously_with_no_timeout_and_no_cache():
    runner = Runner(backup=(1, RED))
    reader = owner(runner)
    first = reader.status()
    second = reader.status()
    assert first[0] == 200 and second[0] == 200
    assert [call[0][2:] for call in runner.calls] == [
        ['backup', 'status', '--json'], ['history', 'status'],
        ['backup', 'status', '--json'], ['history', 'status']]
    assert all(call[1] == str(backup_status.REPO) and len(call) == 2 for call in runner.calls)
    payload = first[1]
    assert payload['ok'] is True and payload['readAt'] == int(CLOCK * 1000)
    assert 'servedAt' not in payload and 'cacheHit' not in payload


def test_each_warning_entry_is_built_from_its_structured_fact_and_recorded_timestamp():
    payload = owner(Runner(backup=(1, RED))).status()[1]
    assert payload['backup']['state'] == 'red'
    entries = payload['backup']['problems']
    assert [(row['text'], row['startedAt']) for row in entries] == [
        ('the last 15m run finished failed', '2027-01-15T07:30:00Z'),            # failed run record
        (f'{UNIT}: last result failed', '2027-01-15T07:31:00Z'),                 # unit exited_at, never started_at
        ('alarm latched on domain A: B shrank', '2027-01-15T06:00:00Z'),         # latched alarm
        ('a verify of B failed', '2026-11-29T10:45:00Z'),                        # failed verify
        ('the last Library run (daily) finished failed', '2027-01-15T05:00:00Z'),  # failed Library run
        ('the 15m backup deadline passed at 2027-01-15T07:20:00Z with no renewal recorded',
         '2027-01-15T07:20:00Z'),                                               # passed due ring
        ('K missed 1 repositories on at least two consecutive runs', '2027-01-15T04:00:00Z'),
    ]
    # The owner's own sentence never decides an onset: it travels beside the entries for display.
    assert payload['backup']['problemTexts'] == ['the vault is missing']


def test_no_problem_prose_is_matched_against_a_fact():
    body = {'state': 'red', 'problems': [f'{UNIT}: last result failed, started t0'],
            'units': {UNIT: {'result': 'success', 'exited_at': '2027-01-15T07:31:00Z'}},
            'checked_at': '2027-01-15T08:00:00Z'}
    payload = owner(Runner(backup=(1, body))).status()[1]
    # The sentence names the unit, but the unit is not red: the entry is the verdict fallback, immediate.
    assert payload['backup']['problems'] == [{'text': f'{UNIT}: last result failed, started t0',
                                              'startedAt': None}]
    assert payload['backup']['problemTexts'] == [f'{UNIT}: last result failed, started t0']


def test_a_red_verdict_with_no_structured_fact_is_one_immediate_entry():
    body = {'state': 'red', 'problems': ['the vault is missing'], 'checked_at': '2027-01-15T08:00:00Z'}
    payload = owner(Runner(backup=(1, body))).status()[1]
    assert payload['backup']['problems'] == [{'text': 'the vault is missing', 'startedAt': None}]


def test_a_unit_with_no_exit_time_is_null_and_started_at_is_never_substituted():
    body = {'state': 'red', 'problems': ['a unit failed'],
            'units': {UNIT: {'result': 'failed', 'started_at': '2027-01-15T07:29:00Z'}},
            'checked_at': '2027-01-15T08:00:00Z'}
    payload = owner(Runner(backup=(1, body))).status()[1]
    assert payload['backup']['problems'] == [{'text': f'{UNIT}: last result failed', 'startedAt': None}]


def test_state_verdict_notices_unaccounted_and_the_live_last_success_age_are_projected():
    payload = owner(Runner(backup=(0, DEGRADED))).status()[1]
    backup = payload['backup']
    assert payload['ok'] is True and backup['state'] == 'degraded'
    assert len(backup['notices']) == 12 and backup['notices'][0]['code'] == 'degraded_capture'
    assert backup['unaccountedCount'] == 4
    assert backup['lastSuccessAt'] == '2027-01-15T07:53:00Z'
    assert backup['lastSuccessAgeMinutes'] == pytest.approx(7.0)  # recomputed live, never the stored age
    assert backup['verifyOkAt'] == '2027-01-14T10:52:00Z'
    assert 'settings' not in json.dumps(payload), 'only the projection, never the CLI whole object'


def test_a_missing_unreadable_or_non_integer_count_is_not_recorded():
    for body in ({}, {'unaccounted_count': 'many'}, {'unaccounted_count': None}, {'unaccounted_count': -1},
                 {'unaccounted_count': True}):
        payload = owner(Runner(backup=(0, {**OK, **body}))).status()[1]
        assert payload['backup']['unaccountedCount'] is None, body


@pytest.mark.parametrize('last_success', [{}, {'finished_at': ''}, {'finished_at': 'not a timestamp'},
                                          {'finished_at': None}])
def test_a_missing_or_unparseable_last_success_time_is_no_age(last_success):
    payload = owner(Runner(backup=(0, {**OK, 'last_success': last_success}))).status()[1]
    assert payload['backup']['ok'] is True and payload['backup']['lastSuccessAgeMinutes'] is None


def test_history_stale_measures_from_its_capture_plus_the_45_minute_window():
    payload = owner(Runner(history=(0, HISTORY_STALE))).status()[1]
    assert payload['history'] == {'ok': True, 'captureState': 'stale', 'captureAgeMinutes': 61.0,
                                  'lastCaptureAt': '2027-01-15T06:00:00Z',
                                  'startedAt': '2027-01-15T06:45:00Z'}
    assert payload['backup']['problems'][-1]['text'].startswith("History's 15-minute capture is stale")
    assert payload['backup']['problems'][-1]['startedAt'] == '2027-01-15T06:45:00Z'


def test_history_failed_uses_its_recorded_capture_time_and_never_is_quiet():
    failed = owner(Runner(history=(0, HISTORY_FAILED))).status()[1]
    assert failed['history']['startedAt'] == '2027-01-15T07:56:00Z'
    assert failed['backup']['problems'][-1]['startedAt'] == '2027-01-15T07:56:00Z'
    never = owner(Runner(history=(0, HISTORY_NEVER))).status()[1]
    assert never['history']['captureState'] == 'never' and never['backup']['problems'] == []


def test_a_failed_read_is_answered_visibly_and_nothing_is_kept():
    runner = Runner(backup=(2, 'usage: oc_backup.py'), history=(2, 'usage: oc_history.py'))
    payload = owner(runner).status()[1]
    assert payload['ok'] is False
    assert payload['backup']['error'].startswith('oc.sh backup status --json gave')
    assert payload['history']['error'].startswith('oc.sh history status gave')
    runner.answers['backup'] = RuntimeError('no bash')
    again = owner(runner).status()[1]
    assert again['ok'] is False and 'RuntimeError' in again['backup']['error']


def test_an_ok_backup_read_whose_history_fails_still_answers_the_backup():
    payload = owner(Runner(history=(2, 'usage'))).status()[1]
    assert payload['ok'] is True and payload['history']['ok'] is False


def test_the_owner_uses_the_synchronous_child_runner_by_default():
    reader = backup_status.BackupStatus()
    assert reader.runner is backup_status.standing_agents.run_child
    assert backup_status.OC_SH.is_file()
