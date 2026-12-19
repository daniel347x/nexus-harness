"""The App's OpenAI switch (chatgpt_switch.py): Unit 6's own act and its own evidence, read per request.

No registry file, OpenAI endpoint or SQLite store is touched: the inventory, the evidence read, the account
resolver and Unit 6's use are injected. server.py's /api/chatgpt routes are C5's.
"""
import scratch_settings  # noqa: F401  (a scratch Library before any pane import)
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import chatgpt_switch  # noqa: E402

CLOCK = 1800000000.0
INVENTORY = {
    'available': True,
    'active': {'known': True, 'credential_id': 'cred_a', 'credential_label': 'personal'},
    'accounts': [
        {'id': 'cred_a', 'label': 'personal', 'method': 'oauth', 'active': True,
         'quota': {'state': 'mapped', 'label': 'personal'}},
        {'id': 'cred_b', 'label': 'work', 'method': 'oauth', 'active': False,
         'quota': {'state': 'unmapped', 'label': None}},
    ],
    'mapping': 'configured',
}
EVIDENCE = {'ok': True, 'accounts': [{'label': 'personal', 'observations': []}]}
CONFLICT = {'ok': False, 'phase': 'conflict', 'attempted': False,
            'detail': 'The active OpenAI login changed since this view; nothing was selected.'}
CONFIRMED = {'ok': True, 'phase': 'confirmed', 'attempted': True, 'fromCredentialId': 'cred_a',
             'label': 'work', 'detail': 'work ready: gpt-5 answered OK; catalogs ready in 2 observed Locations.'}


class Read:
    """One injected read, counted so a test can prove the request read it fresh."""

    def __init__(self, answer):
        self.answer = answer
        self.calls = 0

    def __call__(self, *args, **kwargs):
        self.calls += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def owner(inventory=None, evidence=None, use=None, accounts=None):
    return chatgpt_switch.ChatGptSwitch(
        inventory=inventory or Read(INVENTORY), login_evidence=evidence or Read(EVIDENCE),
        use=use or Read(CONFIRMED), account_for_label=accounts or (lambda label: {'label': label}),
        clock=lambda: CLOCK)


def test_status_reads_the_inventory_and_the_login_evidence_every_time():
    inventory, evidence = Read(INVENTORY), Read(EVIDENCE)
    reader = owner(inventory=inventory, evidence=evidence)
    first = reader.status()
    reader.status()
    assert first['schemaVersion'] == 1 and first['backend'] == 'chatgpt-accounts'
    assert first['available'] is True and first['login_evidence'] == EVIDENCE
    assert first['login_evidence_error'] is None
    assert inventory.calls == 2 and evidence.calls == 2


def test_a_failed_login_evidence_read_is_named_beside_the_inventory():
    payload = owner(evidence=Read(OSError('login observations database is missing'))).status()
    assert payload['available'] is True and payload['login_evidence'] is None
    assert payload['login_evidence_error'].startswith('OSError: login observations database is missing')


def test_switch_relays_unit_sixs_answer_and_reads_the_inventory_again():
    inventory, use = Read(INVENTORY), Read(CONFLICT)
    reader = owner(inventory=inventory, use=use)
    body, code = reader.switch('cred_b', 'op-1', 'cred_a')
    assert code == 200 and body['operation'] == {
        'id': 'op-1', 'phase': 'conflict', 'attempted': False, 'restored': None,
        'nativeProblem': None, 'detail': CONFLICT['detail']}
    assert body['result'] == {'ok': False, 'phase': 'conflict', 'detail': CONFLICT['detail'], 'restored': None}
    assert use.calls == 1 and inventory.calls == 2


def test_a_lost_replys_not_known_words_reach_the_page_verbatim():
    result = {**CONFIRMED, 'ok': False, 'phase': 'uncertain',
              'detail': 'native activation returned not known; verification failed (NotKnown)'}
    body, _ = owner(use=Read(result)).switch('cred_b', 'op-2')
    assert body['operation']['phase'] == 'uncertain'
    assert body['operation']['detail'] == result['detail']


def test_each_switch_is_one_request_never_a_replayed_intent():
    use = Read(CONFIRMED)
    reader = owner(use=use)
    reader.switch('cred_b', 'op-1')
    reader.switch('cred_b', 'op-2')
    assert use.calls == 2


def test_a_credential_that_is_not_saved_is_refused_before_anything_is_selected():
    use = Read(CONFIRMED)
    with pytest.raises(chatgpt_switch.ReaderError) as caught:
        owner(use=use).switch('cred_missing', 'op-1')
    assert caught.value.code == 409 and use.calls == 0


def test_a_saved_row_without_a_label_is_refused_by_name():
    inventory = {'available': True, 'accounts': [{'id': 'cred_x', 'label': None}]}
    use = Read(CONFIRMED)
    with pytest.raises(chatgpt_switch.ReaderError, match='no account label'):
        owner(inventory=Read(inventory), use=use).switch('cred_x', 'op-1')
    assert use.calls == 0


@pytest.mark.parametrize('credential,operation', [('', 'op-1'), (None, 'op-1'), ('cred_b', 'with space'),
                                                  ('cred_b', 'x' * 129), ('cred_b', None)])
def test_switch_validates_its_inputs_before_any_read(credential, operation):
    inventory = Read(INVENTORY)
    with pytest.raises(chatgpt_switch.ReaderError) as caught:
        owner(inventory=inventory).switch(credential, operation)
    assert caught.value.code == 400 and inventory.calls == 0


def test_the_module_keeps_no_private_store_lock_or_daemon():
    source = Path(chatgpt_switch.__file__).read_text(encoding='utf-8')
    for name in ('chatgpt-switch.sqlite3', 'sqlite3', 'fcntl', 'threading', 'PENDING'):
        assert name not in source, name


def test_switch_teaching_matches_observational_preflight_without_verification_or_rollback():
    source = Path(chatgpt_switch.__file__).read_text(encoding='utf-8')
    assert 'ChatGptReadiness' not in source
    assert 'verified switch-back' not in source
    assert 'observational preflight' in source
    assert 'not engine CAS' in source
    assert 'no verification turn, retry or rollback' in source
