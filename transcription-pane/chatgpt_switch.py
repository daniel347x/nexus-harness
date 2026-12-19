"""OpenAI login selection for the Manager App: Unit 6's own switch, read at the press.

No private receipt store, no flock, no daemon and no replay live here. The App resolves the saved
credential against the public inventory, calls Unit 6's own ``oc_chatgpt_accounts use`` (its
observational preflight, not engine CAS, then activation and live readback) and relays that answer: a fresh ``conflict``
and a lost reply's ``not known`` reach the page word for word. Status is the current public inventory
plus the R11 login evidence, each read fresh at the request. A lost browser reply is resolved by
reading the selection again, never by repeating the switch.
There is no verification turn, retry or rollback.
"""
from __future__ import annotations

import re
import sys
import time
from pathlib import Path

_SCRIPTS = str(Path(__file__).resolve().parent.parent / 'scripts')
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import chatgpt_accounts  # noqa: E402  (the one owner of the OpenAI account registry)
from claude_reader import ReaderError  # noqa: E402

ID = re.compile(r'[A-Za-z0-9_-]{1,128}\Z')


def _id(value):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise ReaderError(400, 'schema', 'operationId must be a nonempty caller ID (letters, digits, dash, underscore)')
    return value


def _detail(error):
    """A failed evidence read's own name and words, never a silent None."""
    return f'{type(error).__name__}: {error}'[:300]


# @beacon[
#   id=opc-pane@ChatGptSwitch,
#   slice_labels=opc-pane,opc-provider-billing,
#   kind=ast,
#   comment=The App's OpenAI switch relays Unit 6's observational preflight (not engine CAS), activation and live readback, with no verification turn, retry or rollback. Status forwards current inventory and Room proxy-exchange login evidence unchanged, naming a failed evidence read; the browser's different evidence shape remains an integration gap. No receipt store, file lock, background thread or replay.,
# ]
class ChatGptSwitch:
    """Unit 6's switch and evidence, read per request; nothing is journalled here."""

    def __init__(self, *, inventory=None, login_evidence=None, use=None, account_for_label=None, clock=None):
        self.inventory = inventory or chatgpt_accounts.account_inventory
        self.login_evidence = login_evidence or chatgpt_accounts.login_evidence
        self.use = use or self._use_unit_six
        self.account_for_label = account_for_label or chatgpt_accounts.account_for_label
        self.clock = clock or time.time

    def status(self):
        """The current inventory and the login evidence, each read now; a failed evidence read is named."""
        native = self.inventory()
        evidence, evidence_error = None, None
        try:
            evidence = self.login_evidence(now=self.clock())
        except Exception as error:  # noqa: BLE001 - answered as a named read error, never hidden
            evidence_error = _detail(error)
        return {'schemaVersion': 1, 'backend': 'chatgpt-accounts', **native,
                'login_evidence': evidence, 'login_evidence_error': evidence_error}

    def switch(self, credential_id, operation_id, expected_active_id=None):
        """One requested switch through Unit 6's own act; the answer is read back, never replayed."""
        _id(operation_id)
        if not isinstance(credential_id, str) or not credential_id:
            raise ReaderError(400, 'schema', 'credentialId must name a saved OpenAI credential')
        if expected_active_id is not None and not isinstance(expected_active_id, str):
            raise ReaderError(400, 'schema', 'expectedActiveCredentialId must be an ID or null')
        native = self.inventory()
        target = next((row for row in native.get('accounts') or []
                       if isinstance(row, dict) and row.get('id') == credential_id), None)
        if target is None:
            raise ReaderError(409, 'intent',
                              'that credential is no longer a saved OpenAI connection; nothing was selected')
        label = target.get('label') if isinstance(target.get('label'), str) else None
        if not label:
            raise ReaderError(409, 'intent', 'that saved credential has no account label; nothing was selected')
        account = self._account(label)
        result = self.use(account, expected_active_id)
        after = self.inventory()
        return {'schemaVersion': 1, 'backend': 'chatgpt-accounts', **after,
                'operation': {'id': operation_id, 'phase': result.get('phase'),
                              'attempted': result.get('attempted'), 'restored': result.get('restored'),
                              'nativeProblem': result.get('nativeProblem'),
                              'detail': result.get('detail')},
                'result': {'ok': result.get('ok'), 'phase': result.get('phase'),
                           'detail': result.get('detail'), 'restored': result.get('restored')}}, 200

    def _account(self, label):
        """Unit 6's saved account record for one label, or a named refusal when the registry cannot supply it."""
        try:
            return self.account_for_label(label)
        except chatgpt_accounts.RegistryError as error:
            raise ReaderError(409, 'intent', f'{error}; nothing was selected') from None

    @staticmethod
    def _use_unit_six(account, expected_active_id):
        """Unit 6's one switch act: observational preflight, activation and live readback."""
        from oc_chatgpt_accounts import use_account
        try:
            return use_account(account, expected_active_id=expected_active_id)
        except chatgpt_accounts.RegistryError as error:
            raise ReaderError(409, 'intent', f'{error}; nothing was selected') from None
