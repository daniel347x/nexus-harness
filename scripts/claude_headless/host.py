"""One native owner/writer; durable supervision, never an execution/silence deadline."""
import asyncio
import base64
from bisect import bisect_left
from collections import deque
import contextlib
from contextlib import contextmanager
import copy
from datetime import datetime, timezone
import errno
import fcntl
import gc
import hashlib
import json
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import socket
import sqlite3
import struct
import sys
import time
import threading
import uuid

import native_surface
from proc_witness import proc_witness

from .errors import (ADMISSION_MISSING, DURABILITY_UNAVAILABLE, EXECUTION_EXISTS, EXECUTION_NOT_FOUND,
                     FORK_UNAVAILABLE, INPUT_PENDING, INVALID_LIST_CURSOR, NATIVE_NOT_READY, OPERATION_FAILED,
                     OWN_TURN_BUSY, QUESTIONS_NOT_READY, RECOVERY_ACTIVE, REPLY_CHANNEL_CLOSED, RETRY_ACTIVE,
                     SEND_BUSY, SETTINGS_PENDING, UNKNOWN_METHOD, LIMIT_TOO_LARGE, INVALID_REQUEST, coded,
                     error_object, failure_envelope)
from . import agy_reads
from .store import (AGY_KINDS, FORGET_TABLES, INVENTORY_DUPLICATES_FLOOR, JUNK_TABLES, LEGACY_CHILD_TABLES,
                    NEON_FORGET_TABLES, Store,
                    _CANDIDATE_END_OF_SID, _CANDIDATE_SET_BATCH, _compact_stream_retired,
                    _floor_compactable, _is_end_of_sid_key, _origin_seq, _parse_candidate_after,
                    _parse_parts_cursor, _retired_lookup, _row_pins_floor, _seed_min_pending,
                    _stream_limited, private_dir, private_file)
from .wire import PARSE_LIMIT, array_items_raw, member_raw, read_packet, write_packet
from . import wire
from .supervision import (Supervisor, activity_event, clear_stale_native_markers, quota_halt_active, usage_lockout,
                          user_origin)
from .settlement import RECONNECT_POLICY, native_turn_over, owner_proved_gone
from .rows import (SqliteRows, RowProjector, RowsSource, project_through, backfill_rows_page,
                   ROW_PAGE_EVENTS, retirement_plan, stream_header)
from .root_search import judge as judge_root_search
from .delete_guard import check as check_delete
from .fork_notice import SOURCE_ALIVE_ENV, binary_identity, boundary_now, probe as fork_notice_probe, source_alive_value
from .workflowy import WorkflowyInvocations, workflowy_tool, probe_workflowy_invocation
from .native_register import Register  # P5 §5: the host's register of native items outside the inventory
from . import syncer  # line R2 ([ap:GVRRGJ]): group sync, the store's syncs off this thread
from . import adoption, channels
from . import agenda, catalog, frontdoor, metrics, reader  # contract rev 1 §10's seams
from . import projector  # line R1 ([ap:8QQOSQ]): the rows mode, the four row verbs' read path, the Projector's link
from .call_timing import CallTimings
from .stdio_probe import probe as stdio_probe_check, PROBE_BUDGET_SECONDS as STDIO_PROBE_BUDGET_SECONDS

STATE_ROOT = Path.home() / '.local/state/opencode-companion/claude-headless'
SOCKET_PATH = Path(f'/tmp/opencode/cc-{os.getuid()}/host.sock')
# Stored-record state/dispatch overlays only (not the extra live-process fields).
STATE_OVERLAY_KEYS = frozenset({'reconnect_policy', 'supervision_attention', 'last_synthetic_result'})
ROW_SLICE_MS = 20
ROW_COMMIT_HEADROOM_MS = 10  # FULL-sync commits/checkpoints are part of the measured page, not free work.
ROW_YIELD_TURNS = 8  # Let socket accept/read/dispatch/write finish before another projection slice.
RECLAIM_TARGET_MS = 5.0
RECLAIM_SLOW_MS = 10.0
RECLAIM_IDLE_SECONDS = 5.0
RECLAIM_INITIAL_PAGES = 8
RECLAIM_MAX_PAGES = 64
RECLAIM_MAX_COOLDOWN_SECONDS = 30.0
LOOP_LAG_TICK_SECONDS = 1
LOOP_LAG_WINDOW_SECONDS = 60
HOST_DRAIN_SECONDS = 30
KNOWN_TYPES = native_surface.names('claude', 'frame_type')
"""The Claude Code stdout frame types this host reads: a view of the inventory (config/native_surface.toml)."""
SYSTEM_SUBTYPES = native_surface.names('claude', 'system_subtype')
"""The `system` subtypes this host reads: a view of the inventory."""
TASK_SUBTYPES = ('task_started', 'task_updated', 'task_progress', 'background_tasks_changed', 'task_notification')
"""The `system` subtypes that carry native task lifetime; one tuple, so `subtype` is only ever a membership test."""
ROOT_SEARCH_HOOK = 'root-search-guard'
RETIRED_CONDUCTOR_HOOK = 'retired-conductor-guard'
RETIRED_CONDUCTOR_TOOLS = ('mcp__workflowy__node', 'mcp__workflowy__anchor', 'mcp__workflowy__tag')
"""The mutating Workflowy MCP tools the second PreToolUse entry names: their read-only verbs stay allowed."""
INITIALIZE_HOOKS = {'PreToolUse': [
    {'matcher': '|'.join(
        tool for tool in ('Bash', 'Grep', 'Glob') if tool in native_surface.names('claude', 'tool', status='consumed')),
     'hookCallbackIds': [ROOT_SEARCH_HOOK], 'timeout': 3600},
    {'matcher': '|'.join(
        tool for tool in RETIRED_CONDUCTOR_TOOLS if tool in native_surface.names('claude', 'tool', status='consumed')),
     'hookCallbackIds': [RETIRED_CONDUCTOR_HOOK], 'timeout': 3600}]}
"""The host's own SDK hooks, registered by every launch's initialize: Claude Code then sends every Bash, Grep
and Glob call (auto-approved ones included) as a hook_callback with the folder its shell stands in, before
any permission check (NativeSession.hook_callback: the root-search guard, docs/root-search-guard.md, and on
Bash the delete guard, docs/delete-guard.md). The second entry is a deny-only guard, never an injector: it
sends the mutating Workflowy tools (node, anchor, tag) and NativeSession.retired_conductor_hook answers a
Conductor whose program a successor now holds with the canonical refusal before Workflowy runs; read-only
verbs and every other role pass untouched. A later initialize without
`hooks` (the collector's readback) keeps it; one with `hooks` replaces it. Callback hooks are not settings:
the effective-settings readback carries none. The host answers at once while present; the one-hour callback
budget lets the generation wait through a host gap. A host that stopped answering for `timeout` (3600 s)
would make each such call fail with Claude Code's "PreToolUse hook did
not respond before its timeout" error (the call does not run; the turn goes on). Nothing hangs either way.
NativeSession.root_search_witness checks on every generation that the hook is really called."""
WITNESSED_TOOLS = ('Bash', 'Grep', 'Glob')
GLOB_IGNORE_ENV = 'CLAUDE_CODE_GLOB_NO_IGNORE'  # 'false' in a generation's settings env: its Glob honours .gitignore
ROOT_SEARCH_FLAGS = {
    'missing_callback': 'the root-search hook was not called on Claude Code {version}: a {tool} call ran unseen by '
                        'the guard, so searches Claude Code approves itself are unguarded. Nothing was refused; tell Dan',
    'cwd_missing': 'the root-search hook got no folder (cwd) on Claude Code {version}, so relative searches are not '
                   'judged. Nothing was refused; tell Dan',
    'deny_ignored': "the root-search hook's deny was ignored on Claude Code {version}: a refused {tool} call ran "
                    'anyway. Tell Dan',
}
"""What each witness flag tells its reader (incident detail `reason`, which `oc_seat wait` prints)."""


def fresh_root_search_witness(generation):
    """A generation's root-search hook witness before its first Bash/Grep/Glob call (NativeSession.root_search_witness)."""
    return {'generation': generation, 'seen_answering': False, 'answered': 0, 'denied': 0, 'results_checked': 0,
            **{name: 0 for name in ROOT_SEARCH_FLAGS}, 'flags': {}}


def hook_response(rid, denial):
    """One PreToolUse callback answer: deny with the reason, or an empty answer (no opinion)."""
    answer = ({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                                      'permissionDecisionReason': denial}} if denial else {})
    return ('{"type":"control_response","response":{"subtype":"success","request_id":' +
            json.dumps(rid) + ',"response":' + json.dumps(answer) + '}}')


def native_id(value):
    if value.startswith('cc-'):
        value = value[3:]
    canonical = str(uuid.UUID(value))
    if canonical != value:
        raise ValueError('use an exact canonical UUID or cc-UUID')
    return canonical


def refuse_archived(record):
    """One refusal for every way to resume or fork a forgotten conversation."""
    archived = record.get('archived') if record else None
    if archived:
        date = datetime.fromtimestamp(archived['at'] / 1000, timezone.utc).isoformat(timespec='seconds')
        raise ValueError(f"archived on {date}; its conversation is in 📦 History ({archived['key']})")


LABEL_KEY = re.compile(r'[a-z][a-z0-9_]{0,63}')


# @beacon[
#   id=opc@validate_labels,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The optional immutable provenance a seat script stamps at launch (title, kind, quick, manager_session, conductor id/n, seat_base): lowercase keys, JSON scalars; resume never changes it.,
# ]
def validate_labels(labels):
    """Optional launch provenance for seats started by the oc_* scripts. None means none. At most 32
    lowercase identifier keys; values are strings (at most 2000 characters), numbers, booleans or null.
    Immutable: a resume keeps the stored labels and refuses different ones."""
    if labels is None:
        return None
    if not isinstance(labels, dict) or len(labels) > 32:
        raise ValueError('labels must be an object with at most 32 entries')
    clean = {}
    for key, value in labels.items():
        if not isinstance(key, str) or not LABEL_KEY.fullmatch(key):
            raise ValueError('label keys must be lowercase identifiers (a-z, 0-9, _; at most 64 characters)')
        if isinstance(value, str):
            if len(value) > 2000:
                raise ValueError('label values are at most 2000 characters')
        elif not (value is None or type(value) in (bool, int) or
                  (type(value) is float and math.isfinite(value))):
            raise ValueError('label values must be strings, finite numbers, booleans or null')
        clean[key] = value
    return clean


# @beacon[
#   id=opc@validate_stamp,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The send stamp a Send or steer may carry (scripts/oc_stamp.py: {v, kind, sender, sender_kind, leg?, socket?, row?}) checked like labels, by shape only: at most 8 lowercase keys with JSON scalar values. Never a refusal: a bad stamp is kept as {"invalid": reason} on the receipt and the Send goes ahead.,
# ]
def validate_stamp(stamp):
    """None → None; a well-formed stamp → a clean copy; anything else → {'invalid': reason}. Never raises."""
    if stamp is None:
        return None
    if not isinstance(stamp, dict):
        return {'invalid': 'stamp must be an object'}
    if len(stamp) > 8:
        return {'invalid': 'stamp has more than 8 entries'}
    clean = {}
    for key, value in stamp.items():
        if not isinstance(key, str) or not LABEL_KEY.fullmatch(key):
            return {'invalid': 'stamp keys must be lowercase identifiers'}
        if isinstance(value, str):
            if len(value) > 2000:
                return {'invalid': f'stamp value {key} is longer than 2000 characters'}
        elif not (value is None or type(value) in (bool, int) or
                  (type(value) is float and math.isfinite(value))):
            return {'invalid': f'stamp value {key} is not a string, finite number, boolean or null'}
        clean[key] = value
    return clean


def validate_mail_meta(mail_meta):
    """None → None; a well-formed mail metadata block → a clean copy; anything else → {'invalid': reason}. Never
    raises, and never a refusal: an invalid block is kept as {'invalid': reason} on the receipt and the Send goes ahead.

    The block is structured mail identity ({mail_id, mail_kind, author_kind, sender_addr}) and lives in its own receipt
    field, so ``validate_stamp``'s eight-key scalar cap is untouched."""
    if mail_meta is None:
        return None
    from collections.abc import Mapping
    if not isinstance(mail_meta, Mapping):
        return {'invalid': 'mail_meta must be an object'}
    keys = {'mail_id', 'mail_kind', 'author_kind', 'sender_addr'}
    try:
        if set(mail_meta.keys()) != keys:
            return {'invalid': 'mail_meta takes exactly mail_id, mail_kind, author_kind and sender_addr'}
    except TypeError:
        return {'invalid': 'mail_meta keys must be hashable'}
    if type(mail_meta['mail_id']) is not int:
        return {'invalid': 'mail_meta mail_id must be an integer'}
    clean = {'mail_id': mail_meta['mail_id']}
    for key in ('mail_kind', 'author_kind', 'sender_addr'):
        value = mail_meta[key]
        if not isinstance(value, str):
            return {'invalid': f'mail_meta {key} must be a string'}
        if not 0 < len(value) <= 2000:
            return {'invalid': f'mail_meta {key} must be a nonempty string of at most 2000 characters'}
        clean[key] = value
    return clean


def released_receipt(receipt):
    """An unfinished input that no longer gates Send: a recovery continue superseded it, a
    reconnect proved its process gone (a new process can never answer it), or an operator released
    it with a disposition (release_input), or closed-turn evidence proved it stale. Its effects
    stay uncertain and it is never replayed."""
    return bool(receipt.get('superseded_by_recovery') or receipt.get('released_by_reconnect')
                or receipt.get('released_by_operator') or receipt.get('released_as_stale'))


def witness(pid):
    """One live process's identity witness in the host's recorded shape, or None when it is not live.

    The reading is `scripts/proc_witness.py` (zombies in Z or X, absent PIDs and a foreign boot are none);
    `start_ticks` keeps its historical string spelling so every stored `process_witness` compares unchanged."""
    proof = proc_witness(pid)
    if proof is None:
        return None
    return {'pid': proof['pid'], 'start_ticks': str(proof['start_ticks']), 'boot_id': proof['boot_id']}


def owner_lock(path, inherited_fd=None):
    """The existing singleton/UUID lock, optionally adopting the launcher's same open FD."""
    if inherited_fd is not None:
        actual, expected = os.fstat(inherited_fd), Path(path).stat()
        if (actual.st_dev, actual.st_ino) != (expected.st_dev, expected.st_ino):
            raise ValueError('inherited owner FD is not this namespace lock')
        fcntl.flock(inherited_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return inherited_fd
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BaseException:
        os.close(fd)
        raise RuntimeError('native UUID already owned (owner lock held)') from None
    return fd


def safe_auth(value):
    """The auth facts the preflight judges and reports; no email, account id or credential value."""
    auth = {key: value.get(key) for key in ('loggedIn', 'authMethod', 'apiProvider', 'subscriptionType')}
    auth['apiKey'] = bool(value.get('apiKeySource') or value.get('apiKey'))
    return auth


def subscription_problems(auth):
    """What stands between this native login and a Max-only launch (an empty list = admitted).

    The property is real: no API billing. Checks logged in, first-party provider, no API key in
    play, and an enrolled Max/Ultra plan through the one shared reader in accounts.py."""
    from .accounts import is_api_key_auth, max_plan
    problems = []
    if auth.get('loggedIn') is not True:
        problems.append('not logged in')
    if auth.get('apiProvider') != 'firstParty':
        problems.append('API provider is not firstParty')
    if is_api_key_auth(auth):
        problems.append('an API key is in play (API billing)')
    if not max_plan(auth.get('subscriptionType')):
        problems.append('the subscription is not Max')
    return problems


def initialize_confirms_subscription(account):
    """Does the native initialize's account block confirm a subscription login (no API billing)?"""
    from .accounts import max_plan
    return account.get('apiProvider') in (None, 'firstParty') and max_plan(account.get('subscriptionType'))


def _annual_native_identity(email):
    """An account comparison fingerprint, never a credential fingerprint."""
    return hashlib.sha256(('annual-email:' + email.casefold()).encode()).hexdigest()[:24]


def _annual_account_evidence(facts, expected):
    from .accounts import max_plan
    email, plan = facts.get('email'), facts.get('subscriptionType')
    identity = 'unknown'
    if email not in (None, ''):
        identity = ('matches' if isinstance(email, str) and _annual_native_identity(email) == expected
                    else 'mismatch')
    max_plan_state = 'unconfirmed'
    if plan not in (None, ''):
        max_plan_state = 'confirmed' if max_plan(plan) else 'mismatch'
    return {'native_identity': identity, 'max_plan': max_plan_state}


def _annual_auth(raw, returncode, credential):
    """Project the native route, not the enrollment's intended label as identity."""
    if (returncode != 0 or raw.get('loggedIn') is not True or raw.get('authMethod') != 'oauth_token'
            or raw.get('apiProvider') != 'firstParty' or raw.get('apiKey')
            or raw.get('apiKeySource') not in (None, 'none') or raw.get('auth_conflict')):
        raise RuntimeError('Native preflight did not confirm the first-party annual OAuth route.')
    expected = _annual_native_identity(credential.expected_email)
    evidence = _annual_account_evidence(raw, expected)
    if 'mismatch' in evidence.values():
        raise RuntimeError('Native preflight contradicted the enrolled annual account or Max plan.')
    return {'loggedIn': True, 'authMethod': 'oauth_token', 'apiProvider': 'firstParty', 'apiKey': False,
            # Comparison intent survives a host change during initialize, separately from identity proof.
            'expected_identity': expected, **evidence}


def _annual_initialize(body, auth):
    """Check any initialize corroboration against the same generation's native preflight."""
    from .launch import _ANNUAL_TOKEN_ENV

    account = body.get('account')
    account = account if isinstance(account, dict) else {}
    route = (auth.get('authMethod') == 'oauth_token' and auth.get('apiProvider') == 'firstParty'
             and account.get('apiProvider') in (None, 'firstParty')
             and account.get('authMethod') in (None, 'oauth_token')
             and account.get('tokenSource') in (None, _ANNUAL_TOKEN_ENV)
             and account.get('apiKeySource') in (None, 'none') and not account.get('apiKey')
             and body.get('apiKeySource') in (None, 'none') and not body.get('auth_conflict'))
    evidence = _annual_account_evidence(account, auth.get('expected_identity'))
    return {'accepted': route and 'mismatch' not in evidence.values(), **evidence}


def _annual_fallback_warning(label):
    return (f'Claude {label}: annual credential could not be captured (unavailable or revoked); this launch uses same-account monthly '
            f'verification. Re-mint with oc.sh claude_accounts setup-token {label}.')


# @beacon[
#   id=opc@subscription_preflight,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Check native auth on the captured route. Stored OAuth keeps its Max and sign-in checks; annual OAuth checks the exact environment source and affirmative contradictions without consulting monthly health. No raw native diagnostics leave the annual check.,
# ]
async def subscription_preflight(account=None, *, annual_credential=None, monthly_expected=None):
    """Read only native auth status; retain no email, account IDs, credentials or env values."""
    from .launch import CLI, sanitize_environment, _with_annual_token, _without_annual_overrides
    sanitized = sanitize_environment(dict(os.environ))
    env = sanitized[0] if isinstance(sanitized, tuple) else sanitized
    from .accounts import selected_account, account_environment, login_health
    account = selected_account() if account is None else account
    env = account_environment(env, account)
    annual = annual_credential is not None
    if monthly_expected is not None:
        env = _without_annual_overrides(env)
    args = ('--debug-to-stderr', 'auth', 'status', '--json') if annual else ('auth', 'status', '--json')
    process = await asyncio.create_subprocess_exec(CLI, *args,
        env=_with_annual_token(env, annual_credential) if annual else env,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, _ = await process.communicate()  # no host deadline
    try:
        raw = json.loads(out)
        auth = _annual_auth(raw, process.returncode, annual_credential) if annual else safe_auth(raw)
        if monthly_expected is not None:
            email = raw.get('email')
            auth['apiKey'] = bool(raw.get('apiKey')) or raw.get('apiKeySource') not in (None, 'none')
            if (process.returncode != 0 or auth.get('authMethod') != 'claude.ai'
                    or not isinstance(email, str) or email.casefold() != monthly_expected
                    or subscription_problems(auth)):
                raise RuntimeError('Native status did not verify the same account on the monthly fallback route.')
    except (ValueError, UnicodeError, AttributeError):
        if annual:
            raise RuntimeError('Native annual auth status is unavailable; no auth outcome was proved.') from None
        raise RuntimeError(f'native auth status unavailable (exit {process.returncode})') from None
    if not annual:
        login = login_health(account, raw)
        if login['usable_for_new_work'] is False:
            raise RuntimeError('Max-only launch refused: ' + login['warning'])
        problems = subscription_problems(auth)
        if problems:
            raise RuntimeError('Max-only launch refused: ' + '; '.join(problems) + ' (observed: '
                               + ', '.join(f'{key}={value!r}' for key, value in auth.items())
                               + f', exit {process.returncode})')
        auth['login'] = login
    version = await asyncio.create_subprocess_exec(CLI, '--version', env=env,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    out, _ = await version.communicate()
    version_text = out.decode('utf-8', errors='replace').strip() if not version.returncode else 'unknown'
    auth['cli_version'] = (version_text if not annual or re.fullmatch(r'\d+\.\d+\.\d+(?: \(Claude Code\))?', version_text)
                           else 'unknown')
    return auth


# @beacon[
#   id=opc@own_turn_busy,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Ordinary Send gate on the session's OWN turn only: native running/requires_action blocks unless the primary result already closed the turn (then it is background agents/tasks, which never block Send). Unknown state still withholds. A steer waives this gate (Claude Code queues it for the next tool step).,
# ]
def own_turn_busy(record):
    """Plain-words reason the Manager's own turn blocks a new message, or None.

    Native ``session_state`` stays ``running`` (and flips to ``requires_action`` for a
    child's auto-answered permission prompts) for as long as background agents or tasks
    work, even after the primary turn's ``result``. ``primary_turn_open`` (primary
    ``system/init`` opens a turn, primary ``result`` closes it) is the witness that tells
    them apart; a generation that has not closed a turn yet keeps the conservative gate."""
    native = record.get('native_session_state')
    closed = record.get('primary_turn_open') is False
    if native in ('running', 'requires_action') and not closed:
        return ('the Manager is waiting for a permission answer' if native == 'requires_action'
                else 'the Manager is working on its own turn')
    if record.get('native_state_required') and native not in ('idle', 'running', 'requires_action'):
        return "the Manager's current state is not known yet"
    return None


_CLAUDE_SEND_BUSY_DETAIL = {
    'own_turn': 'the session is working on its own turn',
    'pending_input': 'an earlier input is still being answered',
    'wake_due': 'a background task ended; its wake-up turn is due',
    'retry': 'native retry unsettled',
    'bg_rpc_open': 'the native session is idle in a background wait, but its outer ACP prompt is still open; send cannot enter until fully idle',
    'episode_open': 'the previous turn ended, but its prompt response has not closed yet',
    'not_ready': 'native session is not ready',
    'closing': 'the session is closing',
    'forgotten': 'the session was forgotten',
    'unknown': 'native turn or wake state is unknown',
}


class SendBusy(RuntimeError):
    """An only-if-idle Send refused strictly before anything was written, carrying a typed ``session_card.SEND_CODES``
    reason (``own_turn``, ``pending_input``, ``wake_due``, ``retry``, ``bg_rpc_open``, ``episode_open``, ``not_ready``,
    ``closing``, ``gone``, ``unknown``); a Neon close also refuses ``may_close`` codes such as ``schedule``. Carries
    code ``send_busy`` and ``extra={'reason': reason}``."""

    def __init__(self, reason, detail):
        super().__init__(f'busy: {reason}: {detail}')
        self.reason = reason
        self.code = SEND_BUSY
        self.extra = {'reason': reason}
        self.error = error_object(SEND_BUSY, str(self), self.extra)


def fork_blockers(record, *, self_call=False):
    """Plain-words reasons a base's conversation cannot be forked now (empty = its own turn is closed).

    A fork copies the base's transcript as it stands, so the base must not be starting, working on its own
    turn, holding an input that awaits its result, recovering, or of unknown ownership. A base whose
    process has ended (collected, closed) is forkable; background tasks after its turn closed are not a
    blocker. An idle live base is forkable too (Part A, T10).

    ``self_call``: the base is a Manager or a Conductor forking itself from inside its own turn (Host.fork_base
    has proved it). That open turn, and the input it answers, are the conversation being copied, so they are not
    blockers; starting, a pending recovery and unknown ownership still are."""
    reasons = []
    if record.get('owner') == 'unknown' or record.get('state') == 'ownership_unknown':
        reasons.append("the base's ownership is unknown")
    if record.get('state') in ('launching', 'initializing'):
        reasons.append('the base is still starting')
    if not self_call:
        if record.get('pending_message_uuids'):
            reasons.append('the base has an input awaiting its result')
        if record.get('primary_turn_open'):
            reasons.append('the base is working on its own turn')
        elif (record.get('owner') in ('host', 'draining') and record.get('primary_turn_open') is not False
              and record.get('native_session_state') in ('running', 'requires_action')):
            reasons.append('the base is working')
    if record.get('pending_recovery'):
        reasons.append('the base has a pending recovery')
    return reasons


def fork_call(record):
    """The base's last completed primary model call, kept on a fork's record at launch: what the fork's first
    call should read back from the prompt cache (oc_claude's HIT/MISS line)."""
    call = record.get('last_completed_model_call') or {}
    if not call.get('usage'):
        return None
    return {'usage': dict(call['usage']), 'model': call.get('model'), 'measured_at': call.get('measured_at'),
            'generation': call.get('generation')}


# The list rules and their constants live in catalog/rules.py (contract rev 1 §3: one copy); these names stay as
# re-exports (LIST_SUMMARY_OMITS, LIST_WINDOW_DAYS and _AP_CORE moved with summary_of and socket_core, line A).
from .catalog.rules import (LIST_ENDED_STATES, LIST_SUMMARY_OMITS, LIST_WINDOW_DAYS, _AP_CORE, _PROGRAM_CORE,  # noqa: E402,F401
                            _PROGRAM_HANDLE, is_kept as list_kept_regardless_of_age, is_live as list_live,
                            program_of as list_program, recency as list_recency)
from .catalog.rules import start_settled  # noqa: E402  (line E: the card's settled, finished_at_start's record half)

START_BY_INDEX = True
"""Line E's start by index (``Host.walk_at_start``): a start reads the unsettled cards, what the agenda names and what
another writer touched, never every record; False restores the whole walk (a test's comparison)."""
START_SETTLED_STAMP = 'start_settled_stamp'
"""Line E's key in catalog_meta ([ap:BQKQDF] 99(4)(b), 114(1); ``Host.settled_stamp``): ``[derivation,
rules.START_SETTLED_VERSION]``, the derivation every card was last completed under and the version of the rule that
judged its ``settled``; a restage from that derivation under the same version walks by index."""
CATALOG_WAIT_SECONDS = 0.02
"""How often a v1 ``list`` or ``program_activity`` waiting for the Catalog's build looks again (``Host.catalog_built``)."""


def malloc_trim():
    """Hand the heap pages freed when the start's window closes back to the system (glibc); nothing elsewhere."""
    try:
        import ctypes
        ctypes.CDLL('libc.so.6').malloc_trim(0)
    except (OSError, AttributeError):
        pass


class StartHeapFrozen:
    """The serve part that freezes the start's retained heap ([ap:BQKQDF] 115), in both rows modes: started once the
    start is done (Host.__init__ appends it last, so it starts before the socket binds), it moves every object the start
    kept into GC's permanent generation, so a full collection never walks it; refcounts still free what is replaced.
    It unfreezes at stop, so a host that never serves (a test's) freezes nothing and none outlives its host."""

    async def start(self):
        gc.freeze()

    async def stop(self):
        gc.unfreeze()


# Observer publication is background bookkeeping: one pass every OBSERVER_PUBLISH_CADENCE seconds (its own outage retry
# is 30 s) over only the rows still due, filtered in SQLite, since each operation row can hold megabytes of evidence
# and decoding every finished or disabled one each second once took most of the host's single event loop.
OBSERVER_PUBLISH_CADENCE = 10
OBSERVER_PUBLICATION_DUE = ("coalesce(json_type(body, '$.publication_enabled'), '') != 'false' "
                            "AND coalesce(json_extract(body, '$.publication.status'), '') != 'confirmed'")


# @beacon[
#   id=opc@list_view,
#   slice_labels=opc-basic,opc-claude-restart,opc-claude-seats,
#   kind=ast,
#   comment=The host list's ONE selection and answer path: window plus live or busy and recent tombstones; all widens and selectors replace the window; summary and socket retain their meanings, and role narrows to one launch role before any row is completed (the Manager App's Manager list: one page, not every windowed record). Pages freeze the first window clock and walk stable identities inside an initial upper fence with exact wire-byte fitting; unpaged clients keep the original array. Only page candidates are completed; unknown selection parameters remain ignored.,
# ]
def list_view(records, params, now=None, answer=None, *, cursor_scope='list-view', ipc_limit=None):
    """``list``'s window and optional modes over the records it would return.

    By default only records whose most recent turn (:func:`list_recency`) is within ``LIST_WINDOW_DAYS``, plus every
    live or busy one (:func:`list_kept_regardless_of_age`). A tombstone's archive time also keeps it visible for
    that window, without changing the conversation's activity timestamps. ``all: true`` keeps every record; ``window_days`` (a
    positive number) sets another window. Three selectors answer at any age instead of a window, together every
    record any of them names: ``execution_ids`` (list of cc-ids) exactly those; ``programs`` (list of program cores,
    ``CORE`` or ``[ap:CORE]``) every member of those programs (:func:`list_program`); ``live: true`` every record
    that is not ended (:func:`list_live`). ``summary`` (bool) omits LIST_SUMMARY_OMITS and marks the row ``summary:
    True``; ``socket`` (an AP handle; same AP core, else the same text) narrows the answer, and so does ``role``
    (a launch role, e.g. ``Manager``: exactly the records of that role), before any row is completed, so the Manager
    App's Manager list costs its own rows, not every windowed record. Parameters this host does not know are ignored, and so is a malformed value (the default applies): callers re-filter, and an older host
    answered every full record. ``answer`` (the host's) turns each record kept into the row answered, so a narrow
    answer builds only its own rows. ``paged: true`` opts into ``records/cursor/has_more`` instead of the original
    array. Pages walk immutable native UUIDs, not mutable cache/table order or state. Their initial upper UUID
    fences the walk; additions ahead of the cursor and inside that fence may join it, those behind it or beyond
    the fence wait for the next enumeration. Every continuously present selected record is returned once.
    Cursors bind the host incarnation and query; malformed, foreign or stale ones fail, never restart the walk.
    A window uses its first page's clock throughout, so a record cannot age out between pages.
    ``limit`` is a per-page row preference (default 100), not an enumeration cap. Wire bytes can shorten a page;
    one row that cannot fit on its own fails loudly. ``ipc_limit`` is an internal test seam, never a wire param.
    """
    paged = params.get('paged') is True
    selection_now = time.time() if now is None else now
    if paged:
        # Sorting keys never depend on activity, ownership, state or SQLite's REPLACE order.
        records = sorted(records, key=lambda r: r['native_uuid'])
        keys = {r['native_uuid'] for r in records}
        query = hashlib.sha256(json.dumps({k: v for k, v in params.items() if k not in ('paged', 'cursor', 'limit')},
            sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
        cursor = params.get('cursor')
        after, upper = None, records[-1]['native_uuid'] if records else None
        if cursor is not None:
            try:
                version, scope, selected, selection_now, after, upper = json.loads(base64.urlsafe_b64decode(cursor.encode()))
                if (version != 2 or scope != cursor_scope or selected != query
                        or type(selection_now) not in (int, float) or not math.isfinite(selection_now)
                        or not isinstance(after, str)
                        or not isinstance(upper, str) or after >= upper or after not in keys or upper not in keys):
                    raise ValueError
            except (ValueError, TypeError, AttributeError, UnicodeError) as error:
                raise coded(ValueError('invalid or stale list cursor'), INVALID_LIST_CURSOR) from error
        records = [r for r in records if (after is None or r['native_uuid'] > after)
                   and (upper is None or r['native_uuid'] <= upper)]
    role = params.get('role')
    if isinstance(role, str) and role:
        records = [r for r in records if r.get('role') == role]  # a narrowing like socket's, applied first
    wanted = params.get('execution_ids')
    wanted = {w for w in wanted if isinstance(w, str)} if isinstance(wanted, list) else None
    programs = params.get('programs')
    programs = ({found.group(1) if (found := _PROGRAM_HANDLE.fullmatch(p.strip())) else p.strip()
                 for p in programs if isinstance(p, str)} if isinstance(programs, list) else None)
    live = params.get('live') is True
    if wanted is not None or programs is not None or live:
        records = [r for r in records if (wanted is not None and r.get('execution_id') in wanted)
                   or (programs is not None and list_program(r) in programs) or (live and list_live(r))]
    elif params.get('all') is not True:
        days = params.get('window_days')
        if not (type(days) in (int, float) and math.isfinite(days) and days > 0):
            days = LIST_WINDOW_DAYS
        cutoff = selection_now - days * 86400
        records = [r for r in records if list_kept_regardless_of_age(r)
                   or (stamp := list_recency(r)) is None or stamp >= cutoff
                   or (r.get('archived') or {}).get('at', 0) >= cutoff * 1000]
    socket_handle = params.get('socket')
    if isinstance(socket_handle, str) and socket_handle.strip():
        core = _AP_CORE.search(socket_handle)
        key = core.group(1) if core else socket_handle.strip()
        records = [r for r in records if isinstance(r.get('socket'), str) and
                   ((m.group(1) if (m := _AP_CORE.search(r['socket'])) else r['socket'].strip()) == key)]
    def row(record):
        value = answer(record) if answer is not None else record
        if params.get('summary') is True:
            value = {**{k: v for k, v in value.items() if k not in LIST_SUMMARY_OMITS}, 'summary': True}
        return value

    if not paged:
        return [row(r) for r in records]

    limit = params.get('limit', 100)
    if type(limit) is not int or limit < 1:
        limit = 100
    budget = wire.IPC_LIMIT if ipc_limit is None else ipc_limit
    page, row_bytes = [], 0
    result = {'records': page, 'cursor': None, 'has_more': False}
    for index, record in enumerate(records):
        value = row(record)
        size = len(json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8'))
        more = index + 1 < len(records)
        token = base64.urlsafe_b64encode(json.dumps([2, cursor_scope, query, selection_now, record['native_uuid'], upper],
            separators=(',', ':')).encode()).decode() if more else None
        candidate = {'records': [], 'cursor': token, 'has_more': more}
        # This is write_packet's exact JSON spelling, including its success envelope, UTF-8 and commas.
        overhead = len(json.dumps({'ok': True, 'result': candidate}, ensure_ascii=False,
            separators=(',', ':')).encode('utf-8'))
        if overhead + row_bytes + size + len(page) > budget:
            if not page:
                raise ValueError('one list record exceeds the IPC response limit')
            break  # At most one lookahead row is completed but not returned.
        page.append(value)
        row_bytes += size
        result.update(cursor=token, has_more=more)
        if len(page) >= limit:
            break
    return result


# @beacon[
#   id=opc@program_activity,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Read-only activity by program core over the records the host already holds: its newest moment (ms) and whole-session count, bounded by since; no SQL, no decode, no copy, nothing capped or refused.,
# ]
def program_activity(records, params=None, now=None):
    """``program_activity``'s answer: which program cores were active at or after ``since``.

    ``records`` is :meth:`Store.cached_sessions` (``(sid, record, committed JSON)``): each record is read as the cache
    holds it, never decoded or copied, so the answer costs one pass over what the host already has in memory and no
    SQL. A record's program core is :func:`list_program` (no core: skipped) and its newest moment
    :func:`list_recency` (epoch seconds, converted to whole milliseconds). A program's ``last_at`` is the newest
    moment of any of its sessions and ``sessions`` counts every member, whatever its age; the answer holds one row
    per program whose ``last_at`` is at or after ``since`` (epoch milliseconds), most recent first, ties by core. A
    program with no known moment supplies no activity evidence and is not answered (liveness is a separate read).
    ``since`` absent or malformed is ``0`` (every program with a moment);
    no parameter is ever refused. ``as_of`` is this answer's own moment, in milliseconds."""
    params = params if isinstance(params, dict) else {}
    since = params.get('since')
    if not (type(since) in (int, float) and math.isfinite(since)):
        since = 0
    programs = {}
    for _sid, record, _text in records:
        core = list_program(record)
        if core is None:
            continue
        row = programs.setdefault(core, {'core': core, 'last_at': None, 'sessions': 0})
        row['sessions'] += 1
        stamp = list_recency(record)
        if stamp is not None:
            last_at = int(stamp * 1000)
            if row['last_at'] is None or last_at > row['last_at']:
                row['last_at'] = last_at
    kept = [row for row in programs.values() if row['last_at'] is not None and row['last_at'] >= since]
    kept.sort(key=lambda row: (-row['last_at'], row['core']))
    return {'programs': kept, 'as_of': int((time.time() if now is None else now) * 1000)}


def _undelivered_input_ids(store, record, sid):
    """Record-only B1 fact: pending withheld or uncertain inputs, unless this process is visibly working."""
    if record.get('owner') in ('host', 'draining') and record.get('native_session_state') in ('running', 'requires_action'):
        return []
    return [mid for mid in record.get('pending_message_uuids') or []
            if (receipt := store.get('receipts', sid, mid)) and not receipt.get('completed')
            and receipt.get('status') in ('withheld', 'uncertain')]


# @beacon[
#   id=opc@ClaudeNativeSession,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Owns one journaled CLI writer on the pipe or kernel-channel seam with native projection and lexical Workflowy decisions; channels checkpoint complete frames without appending output and close through end_session, while child records stay separate.,
# ]
class NativeSession:
    def __init__(self, host, record, process, lock_fd):
        self.host, self.store = host, host.store
        self.record, self.process, self.lock_fd = record, process, lock_fd
        self.sid, self.generation = record['native_uuid'], record['generation']
        self.on_channels = isinstance(process, channels.Process)
        if self.on_channels:
            self.process.on_end_input = lambda: self.control('end_session')
        elif getattr(process, 'stdin', None) is not None:
            self.process.end_input = self.process.stdin.close
        self.rows = SqliteRows(self.store, self.sid)
        self.writes = asyncio.Queue()  # intents are also durable; no subscriber queue
        self.writer_busy = False
        # C1 (clarification 145): the intent cursors of the inputs enqueue queued inside a transaction still open (a
        # read's batch) and the commit count they were queued at; restore_committed retires them when that transaction
        # rolled back, and the writer skips a retired input: never written, never resent.
        self.queued_in_transaction, self.queued_at = [], None
        self.retired = set()
        self.command_lock = asyncio.Lock()
        self.control_start_lock = asyncio.Lock()
        self.workflowy_ready_lock = asyncio.Lock()
        self.workflowy_invocations = WorkflowyInvocations()
        self.workflowy_permission_tasks = {}
        self.workflowy_bearer = None  # Private child environment value, never a record/log field.
        self.tasks = []
        self.pending = set(record.get('pending_message_uuids', []))
        self.background_inputs = {}  # bounded tool-use correlation only; background_tasks owns task membership
        # Root-search guard: main-thread Bash calls between their tool_use and tool_result (any of them may
        # still move the shell's folder), the tool uses the PreToolUse hook already answered (deny | no_opinion,
        # bounded), and for the witness the main-thread Bash/Grep/Glob calls awaiting their tool_result.
        self.bash_in_flight = set()
        self.bash_done = set()  # this turn's finished ones, so a late assistant frame never re-opens one
        self.root_search_hooked = {}
        self.root_search_calls = {}
        self.adopted_turn = False  # adopted mid-turn: which Bash calls are running is unknown until its result
        self.infrastructure_error = None
        self.channel_space_loss = False  # statvfs observed zero; lost native output length is unknowable
        # While storage fails: bytes read and not retained, inputs never written, inputs written (or maybe) whose
        # evidence never committed, and whether the stdout parser lost its place (clear_infrastructure_error journals
        # the bytes, marks the inputs withheld and uncertain, and resyncs the parser).
        self.lost_bytes = {'stdout': 0, 'stderr': 0}
        self.withheld = set()
        self.unrecorded = set()  # fix zeta leg 4: the writer's handoff to the release, never stored
        self.stdout_broken = False
        self.stdout_resync = False  # False · 'boundary' (restart at the file end) · 'fragment' (and skip to a newline)
        self.stdout_at_boundary = True  # the last stdout chunk read, retained or not, ended with a newline
        self.control_tasks = set()
        self.context_revision = 0
        self.context_stream = None
        self.call_timings = CallTimings(getattr(host, 'root', None), self.sid, self.generation)
        self.settled_since = None  # monotonic; persisted on the record and restored on same-boot live adoption
        # Fix θ: supervision's own silence clock (the supervisor's clock): the last chunk read from this process or input
        # or control written to it, from start() on. Never stored or restored; the record's last_activity_at dates the
        # session's own activity (supervision.activity_event).
        self.seen_at = None
        self.boundary_mono = None  # P2 §4.1: monotonic stamp on native frames, admitted input and hold writes only
        self.work_revision = 0
        self.frame_number = 0
        self.collection_in_progress = False
        self.settlement_probe = None
        self.close_revision = None
        self.close_settled_since = None
        self.input_ended = asyncio.Event()

    # @beacon[
    #   id=opc-session-lifecycle@NativeSession.update,
    #   slice_labels=opc-session-lifecycle,opc-claude-host-sessions,
    #   kind=ast,
    #   comment=Write the Claude lifecycle containers, record-only stuck-input facts and monotonic settled span; shared work blockers or an unreleased standing hold clear the span, and release starts a new span at its write.,
    # ]
    def update(self, **values):
        """Persist lifecycle and stuck-input facts and maintain the existing settled clock, including holds."""
        self.record.update(values)
        from session_card import _close
        self.record.setdefault('holds', [])
        self.record.setdefault('items', [])
        self.record.setdefault('release', {
            'generation': self.record['generation'], 'outstanding': [], 'released_at': None})
        close = self.record.get('close')
        if not isinstance(close, dict) or close.get('generation') != self.record['generation']:
            self.record['close'] = _close(None, self.record['generation'])
        self.record['input_undelivered'] = _undelivered_input_ids(self.store, self.record, self.sid)
        from .settlement import settlement_blockers
        blockers = settlement_blockers(self.record, require_native=True,
            ignore_control=(self.settlement_probe or {}).get('request_id'))
        if blockers or any(hold.get('released') is None for hold in self.record['holds']):
            self.settled_since = None
        elif self.settled_since is None:
            self.settled_since = self.host.monotonic()
        self.record['settled_since'] = self.settled_since
        self.record.pop('settled_age_seconds', None)
        self.store.put('sessions', self.sid, self.record)
        collector = getattr(self.host, 'collector', None)
        if collector is not None:
            collector.note(self.record['execution_id'])

    def completed_call(self, call):
        """One completed primary model call: the context reading's basis; a fork's FIRST one is also kept
        (`fork_first_call`), the evidence its cache read is judged by against the base's last call."""
        self.update(last_completed_model_call=call)
        if self.record.get('forked_from') and not self.record.get('fork_first_call'):
            self.update(fork_first_call=call)

    def reset_settlement(self):
        self.work_revision += 1
        self.settled_since = None
        if self.record.get('settled_since') is not None:
            self.record['settled_since'] = None
            store = getattr(self, 'store', None) or getattr(self.host, 'store', None)
            if store is not None:
                store.put('sessions', self.sid, self.record)
        if getattr(self.host, 'catalog', None) is not None:
            self.host.catalog.touch(self.sid)  # the card's settled_at when no record write ran (contract rev 1 §2)
        collector = getattr(self.host, 'collector', None)
        if collector is not None:
            collector.note(self.record['execution_id'])

    # @beacon[
    #   id=opc@NativeSession.close_input,
    #   slice_labels=opc-basic,opc-claude-host-sessions,
    #   kind=ast,
    #   comment=Admit EOF with optional force and typed decider, journal its close and decider, and queue the one writer; its stdin_closed hands the end of input to the shared host-owned close task, whose 30 second wait starts there.,
    # ]
    def close_input(self, *, reason='manual', settled_age=None, decider_obj=None, force=False):
        if (self.record.get('close') or {}).get('state') in ('closing', 'closed'):
            return (self.record.get('close') or {}).get('decider')
        if force and reason == 'manual':
            reason = 'forced'
        skip_blockers = bool(force or reason == 'final')
        if skip_blockers:
            if (self.record.get('owner') != 'host' or self.process is None
                    or getattr(self.process, 'returncode', None) is not None):
                raise RuntimeError('no owned live writer to close')
        else:
            blockers = self.close_blockers(self.record, reason)
            if blockers:
                raise RuntimeError('cannot close input with unsettled work: ' + '; '.join(blockers))
        from session_card import decider
        if decider_obj is not None:
            decided = copy.deepcopy(decider_obj)
        elif reason == 'collected':
            decided = decider('collector', 'collected', attested=True)
        elif reason in ('quota_halt', 'login_expiry'):
            decided = decider('collector', reason, attested=True)
        else:
            decided = decider('unknown')
        self.event('input_close_authorized', {'reason': reason, 'settled_age_seconds': settled_age,
                                            'decider': decided})
        self.close_revision = self.work_revision
        self.close_settled_since = self.settled_since
        self.update(state='input_closing', close_reason=reason, collected_settled_age_seconds=settled_age,
                    collection_proof=None, close={'state': 'closing', 'step': 'rpc', 'generation': self.generation,
                        'timed_out': False, 'finished_by': None, 'decider': decided,
                        'requested_at': time.time(), 'closed_at': None})
        self.writes.put_nowait('close_input')
        return decided

    def close_blockers(self, record, reason):
        from .settlement import settlement_blockers
        if reason == 'login_expiry':
            rid = record.get('pending_recovery')
            action = self.store.get('recoveries', self.sid, rid) if rid else None
            if (not action or action.get('reason') != reason or action['status'] != 'scheduled'
                    or not self.host.supervisor.expiry_matches(record, action)):
                return ['the failed login handoff is no longer current']
            if record.get('primary_turn_open') or record.get('native_wake_pending'):
                return ['native turn open or a wake turn is due']
            if not self.host.supervisor.expiry_binding_matches(record, action['expiry']['binding']):
                return ['the observed login no longer matches the failed grant']
            record = {**record, 'pending_recovery': None}  # only this close's own handoff
        # Operator close waives advisory markers; collection retains the other native holds.
        return settlement_blockers(record, ignore_control=(self.settlement_probe or {}).get('request_id'),
                                   automatic=reason == 'collected')

    def event(self, kind, detail=None, **raw):
        result = self.store.event(self.sid, self.generation, kind, detail, **raw)
        self.host.changed.set()
        return result

    # @beacon[
    #   id=opc@NativeSession.restore_committed,
    #   slice_labels=opc-basic,
    #   kind=ast,
    #   comment=The rolled-back read's restore, in either sync mode: first the inputs it queued for the writer are retired (C1, clarification 145: never written, never resent, the request left to its existing recovery), then the live record returns to the last committed one and the row cache reloads.,
    # ]
    def restore_committed(self):
        """After a rolled-back read the live record returns to the last committed one, so memory and the store agree
        again: nothing that read set (a cursor, an escalation key, a recovery id, an input marked answered) outlives
        its rollback, and inputs its lost frames may have answered stay pending, as clear_infrastructure_error says.

        First, what it queued for the writer is retired (C1, clarification 145, either sync mode): the inputs enqueue
        queued inside that transaction, known by the commit count they were queued at, which no commit has passed
        since. The writer skips them, so a hook or permission answer whose decision and intent rolled back never reaches
        the CLI and is never resent; its request is left to its existing recovery (the channel rewind reads it again, a
        pipe gap's readback redelivers it), as an unanswered one is. That needs no store, so it holds when the store
        cannot even be read. Inside a transaction still open nothing is retired: it has not rolled back."""
        if not self.store.depth:
            if self.queued_in_transaction and self.queued_at == self.store.commit_seq:
                self.retired.update(self.queued_in_transaction)
            self.queued_in_transaction, self.queued_at = [], None
        try:
            stored = self.store.get('sessions', self.sid)
            self.rows.reload()
        except Exception:
            return  # the store cannot even be read: the live state stays the only truthful surface
        if stored is not None:
            self.record.clear()
            self.record.update(stored)
            self.pending = set(stored.get('pending_message_uuids') or [])
            syncer.rederive(self.host, self.record, self)  # line R2 (R2.13): volatile keys a held write left behind

    @contextmanager
    def admission(self, group):
        """R2 leg 13 (WorkOrder [ap:NXP6NK] §3), a Send's admission under group sync: its live state shares its one
        transaction's commit/abort boundary (clarification 144). Entered just before that transaction, it keeps what the
        admission may change in memory (the record, the pending set, the settle clock, supervision's seen clock and
        revisions) and yields the list its writer's input goes on. If the transaction rolls back, all of it is put back
        exactly as it was (and the row cache reloaded, as :meth:`restore_committed` does), and nothing reaches the
        writer; once it has committed, the input is queued, even when the commit's own sync hook then fails (a committed
        input is admitted, and the writer's storage guard withholds it). Inline (``group`` False) it does nothing:
        today's commits and queuing."""
        if not group:
            yield None
            return
        kept = (copy.deepcopy(self.record), set(self.pending), self.work_revision, self.settled_since,
                self.context_revision, self.seen_at)
        seq, queued = self.store.commit_seq, []
        try:
            yield queued
        except BaseException:
            if self.store.commit_seq == seq:    # rolled back: no commit counted since it began
                (record, self.pending, self.work_revision, self.settled_since, self.context_revision,
                 self.seen_at) = kept
                self.record.clear()
                self.record.update(record)
                try:
                    self.rows.reload()
                except Exception:
                    pass                        # unreadable now: the row cache's sync() reloads it at its next use
            else:
                for item in queued:
                    self.writes.put_nowait(item)
            raise
        for item in queued:
            self.writes.put_nowait(item)       # committed with its intent: the writer's from here on

    # @beacon[
    #   id=opc@NativeSession.failed_storage,
    #   slice_labels=opc-basic,opc-claude-restart,
    #   kind=ast,
    #   comment=Pause channel parsing without losing unread bytes; a real ENOSPC or SQLITE_FULL becomes the existing SpaceExhausted type even before the root tick, so positive space releases it. Other storage errors and the pipe lane keep their existing explicit release.,
    # ]
    def failed_storage(self, error):
        """Record the storage failure; only proved channel disk-full errors join automatic release."""
        if self.on_channels:
            self.process.pause()  # retain every unread byte; release rewinds to committed stream ends
        if not self.infrastructure_error:
            self.record['state_before_infrastructure_error'] = self.record.get('state')
            self.record['infrastructure_error_at'] = time.time()
        code = getattr(error, 'sqlite_errorcode', None)
        full = (isinstance(error, channels.SpaceExhausted) or getattr(error, 'errno', None) == errno.ENOSPC
                or (isinstance(code, int) and code & 0xff == sqlite3.SQLITE_FULL))
        if self.on_channels and full:
            self.channel_space_loss = True
            self.infrastructure_error = channels.SpaceExhausted.__name__
        else:
            self.infrastructure_error = type(error).__name__
        self.record['infrastructure_error'] = self.infrastructure_error
        self.record['state'] = 'infrastructure_error'
        try:
            self.host.supervisor.incident(self.record, 'infrastructure_error', 'escalate',
                detail={'failure': self.infrastructure_error, 'durable_acceptance': 'withheld'}, attention=True)
        except Exception:
            # When the store itself is down, the live state is the only truthful surface.
            self.record['incident_unpersisted'] = True
        self.host.changed.set()

    # @beacon[
    #   id=opc@NativeSession.clear_infrastructure_error,
    #   slice_labels=opc-basic,
    #   kind=ast,
    #   comment=Journal storage release before opening input: channels rewind readers to committed frame/byte checkpoints without output gaps or resync; pipes retain their counted-loss reconciliation. Disk-full channel loss stays unknown and visible, with one native readback and no continue. Before the writer can write again, an input it never wrote is marked withheld and one it wrote (or may have) whose evidence failed uncertain, never withheld (fix zeta leg 4).,
    # ]
    def clear_infrastructure_error(self, disposition):
        """Resume durable retention after a storage failure, with the gap journaled, never hidden.

        Inputs the gap may have answered stay pending (uncertain): ``release_input`` dispositions them. An input
        the writer never wrote is marked ``withheld`` (the process never saw it; it is never sent later). One it wrote,
        or may have, whose evidence never committed (its ``stdin_written`` transaction failed: the writer's failure
        handling) is marked ``uncertain``: it may have reached the CLI, so it is never called withheld, and it is never
        resent (fix zeta leg 4, Audit 3 check 9 F1). Both happen here, before the writer can write again, so the live
        session's receipts say what is known before any restart; adoption resolves any other input not journaled as
        written the same way, each by its own record and never by its order (:func:`adoption.resolve_unwritten`)."""
        prior = {'infrastructure_error': self.infrastructure_error or self.record.get('infrastructure_error'),
                 'since': self.record.get('infrastructure_error_at'),
                 'incident_unpersisted': bool(self.record.get('incident_unpersisted')),
                  'lost_bytes': dict(self.lost_bytes), 'withheld_message_uuids': sorted(self.withheld)}
        if self.on_channels and self.channel_space_loss:
            prior['lost_bytes'] = {'stdout': None, 'stderr': None}
        if self.on_channels:
            # Validate before committing a release; a short file cannot become a new parse origin.
            ends = [channels.stream_end(self.store, self.sid, self.generation, stream)
                    for stream in ('stdout', 'stderr')]
            if self.process.stdout.size() < ends[0] or self.process.stderr.size() < ends[1]:
                self.record['protocol_attention'] = True
                raise channels.ShortFile('channel shorter than committed stream end')
        # The probe: storage must commit this record before anything is cleared.
        cursor = self.store.event(self.sid, self.generation, 'infrastructure_error_cleared',
                                  {**prior, 'disposition': disposition})
        gaps = self.host.index_raw_gaps(self.record)
        alive = self.process.returncode is None
        resync = (not self.on_channels and (('boundary' if self.stdout_at_boundary else 'fragment')
                   if self.stdout_broken or self.lost_bytes['stdout'] > 0 else False) if alive else False)
        for mid in sorted(self.withheld):
            receipt = self.store.get('receipts', self.sid, mid)
            if receipt and not receipt.get('written') and not receipt.get('completed'):
                receipt.update(status='withheld', withheld=True)
                self.store.put('receipts', self.sid, receipt, mid)
        for mid in sorted(self.unrecorded):
            receipt = self.store.get('receipts', self.sid, mid)
            if receipt and not receipt.get('written') and receipt.get('status') == 'accepted':  # an echo is evidence
                receipt['status'] = 'uncertain'  # it may have reached the CLI: never withheld, never resent
                self.store.put('receipts', self.sid, receipt, mid)
        gap = {**prior, 'cursor': cursor, 'raw_gaps': gaps, 'disposition': disposition}
        values = {'infrastructure_error': None, 'incident_unpersisted': None, 'infrastructure_error_at': None,
                  'state_before_infrastructure_error': None, 'retention_gap': gap}
        if gaps or resync or any(prior['lost_bytes'].values()) or self.channel_space_loss:
            values['protocol_attention'] = True
        exit_finished = len(self.tasks) > 3 and self.tasks[3].done()  # exited() ran, skipping its completion
        if alive:
            values['state'] = self.record.get('state_before_infrastructure_error') or 'ready'
        elif not exit_finished:
            values.update(state='exited_draining', owner='draining')  # exited() completes it once drained
        self.infrastructure_error = None
        self.stdout_broken, self.stdout_resync = False, resync
        self.lost_bytes, self.withheld, self.unrecorded = {'stdout': 0, 'stderr': 0}, set(), set()
        self.update(**values)
        if self.on_channels:
            self.process.resume(*ends)
            self.channel_space_loss = False
        if not alive and exit_finished:
            for mid in self.pending:
                receipt = self.store.get('receipts', self.sid, mid)
                if receipt and not receipt.get('completed'):
                    receipt['status'] = 'uncertain'
                    self.store.put('receipts', self.sid, receipt, mid)
            exit_values = ({'exit_code': None, 'exit_code_unknown': True}
                if self.on_channels and self.process.exit_code_unknown else {'exit_code': self.process.returncode})
            self.update(state='exited', owner='gone', **exit_values,
                        pending_message_uuids=sorted(self.pending))
            self.event('process_drains_settled', exit_values)
            self.host.supervisor.exited(self, cursor)
        self.host.supervisor.incident(self.record, 'infrastructure_error_cleared', 'retain', cursor,
            sorted(self.pending), {**gap, 'message_replayed': False, 'automatic_recovery':
                'none; inputs the gap may have answered stay pending: inspect, then release_input or follow up'})
        if not alive and exit_finished:
            self.host.release_ended(self)  # its exit is journaled now; the stored record answers from here on
        if alive and self.record.get('initialized') and not self.collection_in_progress:
            task = asyncio.create_task(self.gap_readback())
            self.control_tasks.add(task)
            task.add_done_callback(self.control_tasks.discard)
        return gap

    async def gap_readback(self):
        """One native readback after a durability gap: its answer refreshes the session state the gap may have
        hidden and redelivers a permission request the process still waits on (the same broker answers it).
        Observation only, under the Send gate; never a close."""
        from .collection import READBACK_FRESH_SECONDS, start_readback
        async with self.command_lock:
            if self.collection_in_progress or self.process.returncode is not None:
                return
            try:
                probe = start_readback(self.host, self, 'gap_readback_requested')
                while (self.process.returncode is None and not probe.get('snapshot_cursor')
                       and self.host.monotonic() - probe['started'] <= READBACK_FRESH_SECONDS
                       and not (probe.get('response_at') and self.host.monotonic() - probe['response_at'] > 2)):
                    await asyncio.sleep(.05)  # observer cadence; no deadline on the native process
                self.event('gap_readback_observed', {'request_id': probe['request_id'],
                    'answered': bool(probe.get('response_frame')), 'valid': probe.get('valid'),
                    'session_state': probe.get('session_state'), 'snapshot': bool(probe.get('snapshot_cursor'))})
            except Exception as error:
                try:
                    self.event('gap_readback_failed', {'failure': type(error).__name__})
                except Exception:
                    pass
            finally:
                self.collection_in_progress = False
                self.settlement_probe = None
                self.update()

    def start(self):
        self.seen_at = self.host.supervisor.clock()  # fix θ: supervision's clock starts at the attach (launch or adoption)
        if self.on_channels:
            self.process.start()
        self.tasks = [asyncio.create_task(self.writer()), asyncio.create_task(self.stdout()),
                      asyncio.create_task(self.stderr()), asyncio.create_task(self.exited())]

    def enqueue(self, data, kind, detail=None, queue=True):
        """Journal one stdin input (its bytes in stdin.bin, its stdin_intent in the caller's transaction) and queue it for
        the writer; under group sync the Syncer also keeps the channel bytes it was decided from and starts their sync
        with the deciding commit (line R2, clarification 121). Answers the intent's cursor. ``queue=False`` leaves the
        queuing to the caller (a Send's admission under group sync, once its transaction committed: R2 leg 13). An input
        queued inside a transaction still open (a read's batch: its hook and permission answers) is queued as before and
        noted with the commit count, so :meth:`restore_committed` retires it if that transaction rolls back (C1,
        clarification 145)."""
        draining_close = (kind == 'control' and self.record.get('state') == 'input_closing'
            and self.tasks and asyncio.current_task() is self.tasks[0])
        if self.host.stopping and not draining_close:
            raise RuntimeError('host stopping; input not admitted')
        if self.infrastructure_error:
            raise coded(RuntimeError('durability unavailable: input withheld'), DURABILITY_UNAVAILABLE)
        offset = self.store.append_bytes(self.sid, self.generation, 'stdin', data)
        cursor = self.event('stdin_intent', {'intent_kind': kind, **(detail or {})},
                            stream='stdin', offset=offset, length=len(data))
        barrier = getattr(self.host, 'syncer', None)
        if barrier is not None:
            barrier.prepare(self, cursor)  # line R2 (clarification 121): decision-time channel needs; its sync starts now
        if queue:
            self.writes.put_nowait((data, cursor, kind, detail or {}))
            if self.store.depth:  # C1: in an open transaction, retired by restore_committed if it rolls back
                if self.queued_at != self.store.commit_seq:
                    self.queued_in_transaction, self.queued_at = [], self.store.commit_seq
                self.queued_in_transaction.append(cursor)
        return cursor

    # @beacon[
    #   id=opc@NativeSession.writer,
    #   slice_labels=opc-basic,opc-claude-host-sessions,
    #   kind=ast,
    #   comment=One FIFO stdin writer retaining storage and permission fences. Pre-effect non-force closes retire their unwritten end-session control through the shared rollback before returning typed preemption; forced or irreversible failures escalate without fabricating EOF or bypassing durability. Legacy recovery stays unchanged.,
    # ]
    async def writer(self):
        """The session's one stdin writer, one queued input at a time, in order: under group sync its bytes are written
        only once the sync covering its intent and the channel bytes it was decided from holds, by the barrier's own
        release when it has to wait (line R2, clarification 121); then drained, and its evidence journaled. The storage
        guard (no input while ``infrastructure_error`` is set) is checked again at the actual write, the release's and
        a met-at-call one alike, so a failure during the barrier's wait withholds the input exactly as one found before
        it (Audit 3 F3, clarification 141). An input whose transaction rolled back (retired by :meth:`restore_committed`:
        C1, clarification 145) is skipped before anything else: never written, never resent.

        Every failure while it takes an item goes to its one failure handling, the close and an uncertain write's
        evidence included (P1, clarification 146): the record back to the committed one, the session storage-failed and
        the writer on to its next item, so a storage error never ends it and it serves again once storage is released.
        A user input that failed past its storage guard, its write or its ``stdin_written`` evidence, may have reached
        the CLI with nothing journaled: it goes to the release, which marks it ``uncertain`` before this writer writes
        again (fix zeta leg 4, F1); one the guard or the barrier held back is ``withheld`` as before. A close it took is
        never re-attempted. Its evidence (``stdin_closed``, then a collected close's proof) is
        journaled once its input has ended: on pipes just after the stdin close in the close branch, on channels just
        after the write of its ``end_session`` control, which is the EOF there (H1), so a close journaled as ended has
        always ended input, as adoption reads it (closing only if ``stdin_closed`` is journaled). It stands once that
        ``stdin_closed`` commit is counted (the store's commit witness). Before that it is resolved as its revocation
        is, with no close fields, and on channels its end request is dropped, so the next admitted close sends the only
        end_session: a failure in the close branch, an end_session the storage guard withholds (found before its write
        or at the barrier's release), or any failure before its ``stdin_closed`` counted. A close revoked while storage
        has failed leaves the failed state standing and sets the release target instead.

        A close that does not end input (revoked with storage working or while storage has failed, its end_session
        withheld, or failed before its ``stdin_closed`` commit counted) returns the session to the readiness its facts
        warrant by adoption's rule, :func:`adoption.restored_state` with the storage error set aside (clarification
        147): its state at once, or the release target. A launch-blocked session (its route unconfirmed) stays blocked;
        a session whose facts warrant ready gets today's record update, the same call, fields and order.

        Engine close futures always resolve on withheld or failed input. Before any effect, non-force admission
        returns typed durability preemption, retires its unwritten channel control and restores readiness as its
        storage-release target. Forced or already irreversible closes retain their identity and escalate directly;
        no native write bypasses the storage fence,
        and a failed write never fabricates the journaled EOF event."""
        channel = getattr(self, 'on_channels', False)
        if channel:
            try:
                await self.process.connect()
            except OSError as error:
                self.failed_storage(error)
        revoked = {'close_reason': None, 'collected_settled_age_seconds': None, 'collection_proof': None,
                   'close': {'state': 'none', 'generation': self.generation}}

        def readiness():  # 147: what a close that did not end input returns to, by adoption's rule once released
            return adoption.restored_state({**self.record, 'infrastructure_error': None}, False)

        def unended():  # P1, H1: a close not journaled as ended under a storage failure, never re-attempted (147)
            self.record.update(state_before_infrastructure_error=readiness(), **revoked)
            if channel:
                self.process.end_request = None  # its end_session, if queued, is withheld: never written

        def failed_engine_close(closing=None):
            from . import close_task
            future = getattr(self, '_close_effect', None)
            if future is None or future.done():
                return
            closing = copy.deepcopy(closing or self.record.get('close') or {})
            irreversible = closing.get('effect_started') or closing.get('signal_intents') or self.input_ended.is_set()
            # Resolve before any persistence: even a store that cannot write must not strand the waiter.
            try:
                if irreversible or closing.get('mode') in ('force', 'final', 'setup_cleanup'):
                    self.record['close'] = closing
                    future.set_result('fallback_terminate')
                    close_task._save(self)
                else:
                    close_task.preempt(self, 'close_preempted:durability_unavailable',
                                       closing=closing, state=readiness())
            except Exception:
                self.record['incident_unpersisted'] = True

        def closed():  # the close's evidence once its input has ended (H1: on channels after its end_session's write)
            self.event('stdin_closed')
            from . import close_task
            if not hasattr(self, 'input_ended'):
                self.input_ended = asyncio.Event()
            self.input_ended.set()
            close_task.effect_started(self)
            close_task.start(self.host, self)
            if self.record.get('close_reason') == 'collected':
                age = (max(0, self.host.monotonic() - self.close_settled_since)
                    if self.close_settled_since is not None else self.record.get('collected_settled_age_seconds'))
                proof = {**(self.record.get('collection_proof') or {}), 'settled_age_seconds': age}
                self.update(collection_proof=proof, collected_settled_age_seconds=age)
                self.event('process_collected', proof)
        while True:
            self.writer_busy = False
            item = await self.writes.get()
            if item is None:
                return
            self.writer_busy = True
            ending = None  # P1: a close's commit count just before its stdin_closed, the witness that it stands
            end = getattr(self.process, 'end_request', None) if channel else None
            closes = item == 'close_input' or (end is not None and item[2] == 'control'  # H1: on channels, its EOF
                                              and item[3].get('request_id') == end.get('request_id'))
            engine_lock = None
            engine_close = False
            try:
                engine_close = bool(closes and (self.record.get('close') or {}).get('close_id'))
                if engine_close:
                    from . import close_task
                    engine_lock = self.command_lock
                    await engine_lock.acquire()
                    if self.infrastructure_error:
                        failed_engine_close()
                        continue
                if item == 'close_input':
                    close_reason = self.record.get('close_reason')
                    if engine_close:
                        if getattr(self.host, 'syncer', None) is not None:
                            await self.host.syncer.durable(session=self)
                        if not close_task.preflight(self):
                            continue
                    elif close_reason not in ('forced', 'final'):
                        blockers = self.close_blockers({**self.record, 'state': 'ready'}, close_reason)
                        if blockers or self.close_revision != self.work_revision:
                            self.event('input_close_revoked', {'reason': 'work changed before EOF', 'holds': blockers})
                            if self.infrastructure_error:  # P1: it stays storage-failed; its release restores readiness
                                self.update(state_before_infrastructure_error=readiness(), **revoked)
                            else:
                                self.update(state=readiness(), **revoked)  # 147: a ready session's update is today's
                            continue
                    self.process.end_input()
                    if not channel:  # a pipe's input ends here; a channel's at its end_session's write, below (H1)
                        if engine_close:
                            close_task.effect_started(self, acknowledge=False)
                        ending = self.store.commit_seq
                        closed()
                    elif engine_close:
                        self._close_control_id = (self.process.end_request or {}).get('request_id')
                    continue
                data, cursor, kind, detail = item
                retired = getattr(self, 'retired', None)  # as on_channels above: a fixture's bare session may have none
                if retired and cursor in retired:
                    retired.discard(cursor)  # C1: its intent rolled back with its read; the request has its recovery
                    if engine_close:
                        failed_engine_close()
                    continue
                if self.infrastructure_error:
                    if kind == 'user':
                        self.withheld.add(detail['message_uuid'])  # never written: the process never saw it
                    elif closes:
                        unended()  # H1: the close's end_session is never written, so its input has not ended
                    continue  # no input with false durable acceptance
                try:
                    if kind == 'control':
                        control = self.store.get('controls', self.sid, detail['request_id']) or {}
                        if control.get('subtype') == 'stop_task':
                            binding = control.get('qualified_owner') or {}
                            task = (self.record.get('background_tasks') or {}).get(binding.get('task_id')) or {}
                            tool_use_id = task.get('tool_use_id')
                            if task and not tool_use_id:
                                from .observations import full_task_input
                                source, _ = full_task_input(self.host, self, {**task, 'task_id': binding.get('task_id')})
                                tool_use_id = source.get('tool_use_id') if source else None
                            if (binding.get('generation') != self.generation or binding.get('session') != self.record['execution_id']
                                    or task.get('run_id') != binding.get('run_id') or tool_use_id != binding.get('tool_use_id')):
                                control.update(status='withheld', reason='exact task/run/tool-use changed before native stdin write')
                                self.store.put('controls', self.sid, control, detail['request_id'])
                                self.update(pending_control_requests=[rid for rid in self.record.get('pending_control_requests', [])
                                                                     if rid != detail['request_id']])
                                self.event('observer_stop_withheld', {'request_id': detail['request_id'], 'reason': control['reason']})
                                continue
                    barrier, outcome = getattr(self.host, 'syncer', None), None
                    if barrier is not None:
                        # Line R2 (R2.5 rule 1): no byte reaches the CLI before the log sync covering its intent's commit,
                        # nor before this session's channel bytes it was decided from are synced (clarification 105, as
                        # kept at decision time: 121). Waiting, the barrier's release writes the bytes itself the moment
                        # both hold (one crossing of the loop fewer) and answers 'written', 'withheld' or the write's own
                        # error.
                        def write():
                            # Audit 3 F3: the guard above, again at the actual write. A storage failure while this
                            # input waited (failed_storage, from any read) withholds it as one found before the wait.
                            if self.infrastructure_error:
                                return 'withheld'
                            if engine_close and not close_task.preflight(self):
                                return 'withheld'
                            self.process.stdin.write(data)
                            if engine_close:
                                close_task.effect_started(self, acknowledge=False)
                            return 'written'
                        try:
                            outcome = await barrier.durable(session=self, intent=cursor, write=write)
                        except OSError:
                            if kind == 'user':
                                self.withheld.add(detail['message_uuid'])  # never written: the process never saw it
                            raise
                        if outcome is None:
                            outcome = write()  # met at the call (or outside a run): the same guard, at the same point
                    if outcome == 'withheld':
                        if kind == 'user':
                            self.withheld.add(detail['message_uuid'])  # never written: the process never saw it
                        elif closes and not engine_close:
                            unended()  # H1: held back at its write, as one found before the wait
                        if engine_close:
                            failed_engine_close()
                        continue  # no input with false durable acceptance, as above
                    if isinstance(outcome, BaseException):
                        raise outcome  # the release's write failed as this one would have: stdin_uncertain below
                    if outcome != 'written':
                        if engine_close and not close_task.preflight(self):
                            continue
                        self.process.stdin.write(data)
                        if engine_close:
                            close_task.effect_started(self, acknowledge=False)
                    await self.process.stdin.drain()  # no control/send deadline
                    with self.store.batch(defer_sync=True):  # the write's evidence is one transaction (line R2: deferred)
                        self.event('stdin_written', {'intent_cursor': cursor, 'intent_kind': kind, **detail})
                        if kind == 'user':
                            receipt = self.store.get('receipts', self.sid, detail['message_uuid'])
                            receipt['written'] = True
                            self.store.put('receipts', self.sid, receipt, detail['message_uuid'])
                        elif kind == 'permission':
                            pending = dict(self.record.get('pending_native_requests') or {})
                            pending.pop(detail['request_id'], None)
                            self.update(pending_native_requests=pending)
                    if closes:  # H1: the close's end_session is written, so its input has ended: its evidence now
                        ending = self.store.commit_seq
                        closed()
                except (BrokenPipeError, ConnectionResetError):
                    self.event('stdin_uncertain', {'intent_cursor': cursor, 'intent_kind': kind, **detail})
                    if engine_close:
                        failed_engine_close()
                    if kind == 'user':
                        receipt = self.store.get('receipts', self.sid, detail['message_uuid'])
                        receipt['status'] = 'uncertain'
                        self.store.put('receipts', self.sid, receipt, detail['message_uuid'])
            except Exception as error:
                # The writer's one failure handling, for every item (P1: a close's writes and stdin_uncertain's too).
                ended = ending is not None and self.store.commit_seq > ending  # read before this handling's own writes
                engine_closing = copy.deepcopy(self.record.get('close')) if engine_close else None
                self.restore_committed()
                self.failed_storage(error)
                if engine_close:
                    failed_engine_close(engine_closing)
                elif closes and not ended:
                    # Not journaled as ended, and never re-attempted: resolved as its revocation, as adoption would
                    # restore it; the release returns the session to the readiness its facts warrant (147). An
                    # end_session of it still queued meets the storage guard, never written.
                    unended()
                if item != 'close_input' and kind == 'user' and detail['message_uuid'] not in self.withheld:
                    # Fix zeta leg 4 (F1): past its storage guard, so its bytes may have reached the CLI, and its
                    # evidence never committed. The release marks it uncertain before this writer writes again.
                    self.unrecorded.add(detail['message_uuid'])
            finally:
                if engine_lock is not None and engine_lock.locked():
                    engine_lock.release()

    # @beacon[
    #   id=opc@NativeSession.stdout,
    #   slice_labels=opc-basic,
    #   kind=ast,
    #   comment=One normal stdout parser on both lanes: sync native channel bytes (group sync, line R2: no sync on the read path and the read's commit deferred; a barrier syncs the bytes before anything decided from them is acknowledged) or append pipe bytes before one frame/projection transaction; partial frames stay unindexed, channel failures pause and rewind to the committed boundary, and pipe failures retain their explicit gap path.,
    # ]
    async def stdout(self):
        # Bytes are disk-spooled before parsing. No readline/StreamReader limit, no UTF-8
        # decoding until a complete frame. Even >64 MiB frames are retained in full.
        # Everything one read produces (its frames' events, receipts, projections, the session record once) is
        # one transaction, committed after the raw append's fsync and before the next read.
        frame_start = self.process.stdout.offset if self.on_channels else 0
        read_revision = self.process.stdout.revision if self.on_channels else 0
        tail = bytearray()
        frame_size = 0
        oversize = False
        skipping = False  # after a durability gap: the bytes up to the next newline belong to a broken frame
        while True:
            try:
                chunk = await self.process.stdout.read(65536)
            except OSError as error:
                if not self.on_channels:
                    raise
                if isinstance(error, channels.ShortFile):
                    self.record['protocol_attention'] = True
                self.failed_storage(error)
                continue
            arrival = time.time()
            if not chunk:
                break
            if self.on_channels and self.process.stdout.revision != read_revision:
                frame_start = self.process.stdout.last_offset
                frame_size, oversize, skipping = 0, False, False
                tail.clear()
                read_revision = self.process.stdout.revision
            self.stdout_at_boundary = True if self.on_channels else chunk.endswith(b'\n')
            if self.infrastructure_error:
                self.lost_bytes['stdout'] += len(chunk)
                continue  # drain even after logging failure; visible data-loss state
            try:
                # Line R2 (R2.4 path 1): on channels the read's commit is deferred (group sync: the Syncer's next
                # cycle syncs it; whatever answers from it waits at the barrier); the pipe lane's stays inline.
                with self.store.batch(defer_sync=self.on_channels):
                    offset = (self.process.stdout.retained() if self.on_channels else
                              self.store.append_bytes(self.sid, self.generation, 'stdout', chunk))
                    if self.stdout_resync:
                        # Storage works again (clear_infrastructure_error): parse from the file's true end; when the
                        # gap ended mid-frame, the rest of that frame is retained as one unparsed fragment.
                        skipping, self.stdout_resync = self.stdout_resync == 'fragment', False
                        frame_start, frame_size, oversize = offset, 0, False
                        tail.clear()
                    self.host.supervisor.activity(self)
                    parts = chunk.split(b'\n')
                    for index, part in enumerate(parts):
                        complete = index < len(parts) - 1
                        segment = part + (b'\n' if complete else b'')
                        frame_size += len(segment)
                        if skipping:
                            if complete:
                                self.event('raw_resync_fragment', {'reason': 'the rest of a frame a durability gap '
                                    'broke; retained, never parsed', 'semantic_replay': False},
                                    stream='stdout', offset=frame_start, length=frame_size)
                                frame_start += frame_size
                                frame_size, skipping = 0, False
                            continue
                        if not oversize and frame_size <= PARSE_LIMIT:
                            tail.extend(segment)
                        else:
                            oversize = True
                            tail.clear()
                        if complete:
                            self.frame(bytes(tail) if not oversize else None, frame_start, frame_size,
                                       unsupported=oversize, arrival_time=arrival)
                            frame_start += frame_size
                            tail.clear()
                            frame_size = 0
                            oversize = False
                if self.on_channels:
                    self.process.stdout.checkpoint = frame_start
            except Exception as error:
                if not self.on_channels:
                    self.stdout_broken = True
                self.restore_committed()
                self.failed_storage(error)
        if not self.infrastructure_error:
            try:
                with self.store.batch():
                    if frame_size and skipping:
                        self.event('raw_resync_fragment', {'reason': 'the unterminated rest of a frame a durability '
                            'gap broke; retained, never parsed', 'semantic_replay': False},
                            stream='stdout', offset=frame_start, length=frame_size)
                    elif frame_size:
                        self.frame(bytes(tail) if not oversize else None, frame_start, frame_size,
                                   unsupported=oversize, unterminated=True)
                    eof_cursor = self.event('stdout_eof')
                    self.update(stdout_eof=True)
                    if self.pending:
                        self.host.supervisor.incident(self.record, 'stdout_eof_unsettled', source_cursor=eof_cursor,
                            mids=sorted(self.pending), detail={'process_exit_proved': self.process.returncode is not None,
                                'execution_action': 'none; await proved exit/drains, never EOF-only respawn'})
            except Exception as error:
                self.restore_committed()
                self.failed_storage(error)
                if self.on_channels:
                    # Even the EOF batch (including a final unterminated frame) can roll back.
                    # Stay a drain awaited by exited(); release rewinds before this loop reads again.
                    return await self.stdout()

    @staticmethod
    def dated(kind, detail, raw_ref):
        """Fix θ: the record change that dates one journaled frame, ``last_activity_at`` set to its arrival (its event
        row's own time, so the journal's reading, ``supervision.newest_activity``, gives the same value), when the frame
        is the session's own activity (``supervision.activity_event``); nothing for a host-provoked one."""
        return {'last_activity_at': raw_ref['arrival_time']} if activity_event(kind, detail) else {}

    # @beacon[
    #   id=opc@NativeSession.frame,
    #   slice_labels=opc-basic,opc-rows,
    #   kind=ast,
    #   comment=Ingest one stdout frame: parse, journal small native_frame metadata plus detail.source_index (via shared stream_header) and raw byte coordinates into events while raw JSON stays in stdout.bin, update activity timestamps (excluding host-provoked replies), then project native state and call clocks; stream events also feed durable rows.,
    # ]
    def frame(self, data, offset, length, unsupported=False, unterminated=False, arrival_time=None):
        raw_ref = {'stream': 'stdout', 'offset': offset, 'length': length,
                   'arrival_time': time.time() if arrival_time is None else arrival_time}
        if unsupported:
            detail = {'reason': 'over 64 MiB parsing limit; raw retained', 'unterminated': unterminated}
            self.event('unsupported_frame', detail, **raw_ref)
            self.update(protocol_attention=True, annual_turn_unreached=False,
                        **self.dated('unsupported_frame', detail, raw_ref))
            return
        try:
            text = data.decode('utf-8')
            event = json.loads(text)
            if not isinstance(event, dict):
                raise ValueError('frame must be object')
        except (UnicodeError, ValueError, RecursionError):
            detail = {'unterminated': unterminated}
            self.event('malformed_frame', detail, **raw_ref)
            self.update(protocol_attention=True, annual_turn_unreached=False,
                        **self.dated('malformed_frame', detail, raw_ref))
            return
        typ = event.get('type')
        # A JSON object or array is unknown without asking the inventory: `known` is asked only about strings.
        known_type = isinstance(typ, str) and typ in KNOWN_TYPES
        kind = 'native_frame' if known_type else 'unknown_frame'
        detail = {key: event.get(key) for key in ('type', 'subtype', 'uuid', 'session_id', 'parent_tool_use_id')}
        if kind == 'native_frame':
            detail['source_index'] = stream_header(text, event)
        cursor = self.event(kind, detail, _frame=data, _task_frame=event, **raw_ref)
        if kind == 'unknown_frame':
            # Inside the frame's own transaction: the event above and this record commit together or not at all.
            self.host.native_register.observe('claude', 'frame_type', typ, effect='holds_settlement',
                                              session=self.sid, version=self.record.get('native_cli_version'))
        if activity_event(kind, detail):
            self.boundary_mono = self.host.monotonic()
            from .collector import end_items_on_record
            end_items_on_record(self.record,
                                lambda row: isinstance(row.get('reason'), dict)
                                and row['reason'].get('code') == 'stalled',
                                at=self.host.supervisor.clock())
        self.update(last_native_cursor=cursor, **self.dated(kind, detail, raw_ref))
        self.frame_number += 1
        if kind == 'unknown_frame' or unterminated:
            self.update(protocol_attention=True, annual_turn_unreached=False)
        if unterminated:
            self.event('unterminated_frame', {'frame_cursor': cursor})
        try:
            self.project(event, text, cursor)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as error:
            self.event('protocol_attention', {'frame_cursor': cursor, 'error': type(error).__name__})
            self.update(protocol_attention=True, annual_turn_unreached=False)
        # usage_db's speed clocks; never raises. Bytes a channel reader found already written read late.
        self.call_timings.observe(event, raw_ref['arrival_time'], offset,
            getattr(getattr(self.process, 'stdout', None), 'backlog_end', 0))

    def track_tool_use(self, block):
        """One main-thread tool_use (stream start or assistant frame): a Bash may move the shell until its result,
        and every Bash/Grep/Glob call's result is checked against the root-search hook's answers (bounded)."""
        tool_id, name = block.get('id'), block.get('name')
        if not isinstance(tool_id, str) or name not in WITNESSED_TOOLS or tool_id in self.bash_done:
            return
        if name == 'Bash':
            self.bash_in_flight.add(tool_id)
        self.root_search_calls[tool_id] = name
        if len(self.root_search_calls) > 256:
            self.root_search_calls.pop(next(iter(self.root_search_calls)))

    # @beacon[
    #   id=opc@NativeSession.project,
    #   slice_labels=opc-claude-seats,opc-rows,opc-claude-host-sessions,
    #   kind=ast,
    #   comment=Project native-frame operating state (distinct from row projection): isolates Agent scopes, consumes stream_event boundaries for usage/completed_call, early tool tracking, settlement resets and context_revision, enumerates all initialize/readback pending arrays with exact outer-frame source_path into permission, tracks same-key Workflowy outcomes and annual-auth turn activity; ignores system/thinking_tokens and never treats synthetic diagnostics as model/usage witnesses.,
    # ]
    def project(self, event, text, cursor):
        from .accounts import ANNUAL_OAUTH

        typ = event.get('type')
        annual = (self.record.get('credential_binding') or {}).get('mode') == ANNUAL_OAUTH
        primary_route_frame = typ in ('assistant', 'result', 'rate_limit_event') or (
            typ == 'system' and event.get('subtype') == 'init')
        if annual and primary_route_frame and event.get('session_id') not in (None, self.sid):
            return  # No foreign primary frame can open or confirm a turn on this annual owner.
        turn_start = self.record.get('primary_turn_cursor') if self.record.get('primary_turn_open') else None
        if typ == 'user':
            blocks = (event.get('message') or {}).get('content')
            for block in blocks if isinstance(blocks, list) else []:
                if isinstance(block, dict) and block.get('type') == 'tool_result':
                    row = self.workflowy_invocations.observe(block, event.get('tool_use_result'))
                    if row:
                        self.event('workflowy_invocation_outcome', {'tool_use_id': row['tool_use_id'],
                            'invocation_id': row['invocation_id'], 'state': row['state'], 'frame_cursor': cursor,
                            **({'retry_after': row['retry_after']} if row.get('retry_after') else {})})
                        if row['state'] in ('ambiguous', 'not_sent') and self.record.get('workflowy_ready'):
                            self.update(workflowy_ready=False)
                            task = asyncio.create_task(self.wait_workflowy_tools())
                            self.control_tasks.add(task)
                            task.add_done_callback(self.control_tasks.discard)
        # Native Agent emits child frames on the PRIMARY stdout too. Retain them in
        # the lossless feed, but never let child usage/model/results/echoes mutate the
        # Manager's own context, receipt, history leaf or applied-model witness.
        task_lifecycle = typ == 'system' and event.get('subtype') in TASK_SUBTYPES
        if (typ == 'system' and event.get('subtype') == 'background_tasks_changed' and
                (event.get('parent_tool_use_id') is not None or event.get('isSidechain') is True)):
            # A child-scoped empty registry is never initialize's PRIMARY snapshot.
            self.reset_settlement()
            self.update(background_level_known=False, last_subagent_cursor=cursor)
            return
        if (event.get('parent_tool_use_id') is not None or event.get('isSidechain') is True) and not task_lifecycle:
            if typ == 'control_request':
                self.permission(event, text, cursor)
            self.update(last_subagent_cursor=cursor)
            return
        if typ in ('user', 'assistant', 'command_lifecycle', 'stream_event'):
            self.reset_settlement()
        # The Manager's OWN turn: every primary turn opens with a primary system/init frame
        # and closes with its primary result (strictly alternating on 2.1.299 and 2.1.300). Native
        # session_state stays 'running' while background agents/tasks work after that
        # result, so the Send gate needs this witness to tell the two apart.
        if typ == 'system' and event.get('subtype') == 'init':
            self.update(primary_turn_open=True, primary_turn_cursor=cursor, native_wake_pending=False)
            if annual:
                self.update(annual_turn_unreached=not (
                    self.record.get('background_unsettled') or self.record.get('background_tasks')
                    or self.record.get('retention_gap')))
            if self.record.get('annual_auth_candidate'):
                self.update(annual_auth_candidate=None)
        elif typ == 'result':
            self.update(primary_turn_open=False, primary_turn_cursor=cursor, native_wake_pending=False)
            self.bash_in_flight.clear()
            self.bash_done.clear()
            self.root_search_calls.clear()
            self.adopted_turn = False
        if annual and turn_start and (
                typ == 'stream_event' or typ == 'control_request'
                or (typ == 'assistant' and not self.host.supervisor.synthetic_auth_error(event))
                or (typ == 'user' and isinstance((event.get('message') or {}).get('content'), list)
                    and any(isinstance(block, dict) and block.get('type') == 'tool_result'
                            for block in event['message']['content']))
                or (task_lifecycle and (event.get('subtype') != 'background_tasks_changed' or event.get('tasks')))):
            self.update(annual_turn_unreached=False)
        if typ == 'system' and event.get('subtype') == 'session_state_changed':
            state = event.get('state')
            if state not in ('idle', 'running', 'requires_action'):
                self.update(protocol_attention=True, native_session_state='unknown')
            else:
                if state != self.record.get('native_session_state') or state != 'idle':
                    self.reset_settlement()
                # native_state_push_cursor witnesses the push capability itself (the collector
                # requires it once a turn ran); initialize readbacks never set it.
                self.update(native_session_state=state, native_state_cursor=cursor,
                            native_state_push_cursor=cursor)
                if state == 'idle':
                    self.host.reconcile_pending_inputs(self.record)
        if (typ in ('user', 'assistant')
                or (typ == 'system' and event.get('subtype') == 'compact_boundary')
                or (typ == 'stream_event' and (event.get('event') or {}).get('type') in
                    ('message_start', 'content_block_start', 'content_block_delta',
                     'content_block_stop', 'message_delta', 'message_stop'))):
            self.context_revision += 1
        if typ == 'stream_event' and not event.get('parent_tool_use_id'):
            stream = event.get('event') or {}
            block = stream.get('content_block') or {}
            if stream.get('type') == 'content_block_start' and block.get('type') == 'tool_use':
                self.track_tool_use(block)
            if stream.get('type') == 'message_start':
                message = stream.get('message') or {}
                self.context_stream = {'usage': dict(message.get('usage') or {}),
                    'model': message.get('model'), 'message_id': message.get('id')}
                self.update(native_api_usage_complete=False, native_api_usage=None,
                    native_api_message_id=(stream.get('message') or {}).get('id'))
            elif stream.get('type') == 'message_delta':
                if self.context_stream is None:
                    self.context_stream = {'usage': {}, 'model': self.record.get('last_assistant_model')
                        or (self.record.get('controls_effective') or {}).get('model')}
                self.context_stream['usage'].update(stream.get('usage') or {})
                self.update(native_api_usage=stream.get('usage'), native_api_usage_complete=False)
            elif stream.get('type') == 'message_stop':
                from .context import input_tokens
                call = self.context_stream or {}
                if not event.get('parent_tool_use_id') and input_tokens(call.get('usage')) is not None:
                    self.completed_call({**call, 'generation': self.generation,
                        'measured_at': time.time(), 'cursor': cursor,
                        'source': 'host stream message_stop completed model-call usage'})
                self.context_stream = None
                self.update(native_api_usage_complete=True, native_api_usage_generation=self.generation,
                    native_api_usage_revision=self.context_revision, native_api_usage_cursor=cursor)
        if typ == 'control_request':
            self.permission(event, text, cursor)
        elif typ == 'control_response':
            response = event.get('response', {})
            rid = response.get('request_id')
            control = self.store.get('controls', self.sid, rid)
            if control:
                control.update(status=response.get('subtype', 'unknown'), response=response,
                               response_cursor=cursor, response_at=time.time())
                self.store.put('controls', self.sid, control, rid)
                pending = [key for key in self.record.get('pending_control_requests', []) if key != rid]
                self.update(pending_control_requests=pending)
                if control['subtype'] == 'initialize' and control.get('settlement_readback'):
                    probe = self.settlement_probe
                    body = response.get('response') or {}
                    if probe and probe['request_id'] == rid:
                        from .collection import well_formed_version
                        # Any Claude Code version: the readback itself must carry every field
                        # the collector reads; a missing or malformed one refuses this process.
                        valid = (response.get('subtype') == 'success' and
                            type(body.get('pid')) is int and body['pid'] == self.process.pid and
                            probe['generation'] == self.generation and
                            body.get('session_state') in ('idle', 'running', 'requires_action') and
                            well_formed_version(body.get('claude_code_version')) and
                            not any(response.get(key) or body.get(key) for key in
                                ('pending_permission_requests', 'pending_user_dialog_requests')))
                        probe.update(response_frame=self.frame_number, response_cursor=cursor,
                            response_at=self.host.monotonic(), valid=valid,
                            session_state=body.get('session_state'))
                        if valid:
                            self.update(native_session_state=body['session_state'],
                                        native_cli_version=body['claude_code_version'])
                    for key in ('pending_permission_requests', 'pending_user_dialog_requests'):
                        for envelope, path in ((response, ('response', key)),
                                (body, ('response', 'response', key))):
                            if envelope.get(key):
                                for idx, (pending_request, pending_raw) in enumerate(
                                        array_items_raw(member_raw(text, *path))):
                                    self.permission(pending_request, pending_raw, cursor, source_path=(*path, idx))
                elif control['subtype'] == 'initialize':
                    body = response.get('response', {})
                    native_state = body.get('session_state')
                    if native_state in ('idle', 'running', 'requires_action'):
                        self.update(native_session_state=native_state, native_state_cursor=cursor)
                    # The running binary's own version (display/diagnosis; never a collection gate).
                    self.update(native_cli_version=body.get('claude_code_version'))
                    success = response.get('subtype') == 'success'
                    evidence = {}
                    if annual:
                        facts = _annual_initialize(body, self.record.get('auth') or {})
                        confirmed = facts['accepted']
                        evidence['annual_initialize'] = {**facts, 'accepted': confirmed and success}
                        max_confirmed = confirmed and success and facts['max_plan'] == 'confirmed'
                    else:
                        confirmed = max_confirmed = initialize_confirms_subscription(body.get('account', {}))
                    self.update(initialized=success, initialize_max_confirmed=max_confirmed, **evidence,
                                state=('initializing' if self.record.get('workflowy_readiness_required')
                                       and not self.record.get('workflowy_ready') else 'ready')
                                 if confirmed and success else 'launch_blocked')
                    if confirmed and success:
                        task = asyncio.create_task(self.verify_initial_settings())
                        self.control_tasks.add(task)
                        task.add_done_callback(self.control_tasks.discard)
                        if self.record.get('workflowy_readiness_required'):
                            task = asyncio.create_task(self.wait_workflowy_tools())
                            self.control_tasks.add(task)
                            task.add_done_callback(self.control_tasks.discard)
                    else:
                        self.host.supervisor.incident(self.record, 'auth', 'alert_no_retry', cursor,
                            detail={'reason': 'native initialize did not confirm the admitted annual route'
                                    if annual else 'native initialize did not confirm Max'}, attention=True)
                    # Official initialize redelivery envelopes use the same request
                    # shape. Transplant their lexical inputs, not decoded float values,
                    # and enumerate every element before filtering so source_path index is exact.
                    for key in ('pending_permission_requests', 'pending_user_dialog_requests'):
                        for envelope, path in ((response, ('response', key)),
                                (body, ('response', 'response', key))):
                            if isinstance(envelope, dict) and envelope.get(key):
                                for idx, (pending, pending_raw) in enumerate(
                                        array_items_raw(member_raw(text, *path))):
                                    self.permission(pending, pending_raw, cursor, source_path=(*path, idx))
        elif typ == 'user' and event.get('isReplay'):
            mid = event.get('uuid')
            receipt = self.store.get('receipts', self.sid, mid)
            if receipt:
                content = event.get('message', {}).get('content')
                # Do not acknowledge an ID-only echo or a differing submission.
                if content == receipt['submitted']:
                    receipt.update(acknowledged=True, acknowledgement_cursor=cursor)
                    if receipt.get('kind') == 'steer':
                        # A queued message is echoed only when the model receives it: delivery.
                        receipt.update(delivered=True, delivered_cursor=cursor, delivered_at=time.time())
                    if receipt['status'] not in ('completed', 'started'):
                        receipt['status'] = 'delivered' if receipt.get('kind') == 'steer' else 'acknowledged'
                else:
                    receipt['echo_mismatch'] = True
                    self.event('receipt_mismatch', {'message_uuid': mid, 'frame_cursor': cursor})
                if receipt.get('only_if_idle') and receipt.get('opened_turn') is None:
                    # Its echo before any primary init that followed its `started` frame: it joined a running turn.
                    receipt.update(opened_turn=False, opened_turn_cursor=cursor)
                self.store.put('receipts', self.sid, receipt, mid)
        elif typ == 'command_lifecycle':
            mid = event.get('command_uuid') or event.get('user_message_uuid') or event.get('uuid')
            receipt = self.store.get('receipts', self.sid, mid)
            if receipt:
                state = event.get('state')
                receipt.setdefault('lifecycle', []).append({'state': state, 'cursor': cursor})
                if state == 'queued' and not receipt.get('queued'):
                    receipt.update(queued=True, queued_cursor=cursor, queued_at=time.time())
                    if receipt.get('kind') == 'steer' and receipt['status'] == 'accepted':
                        receipt['status'] = 'queued'
                if state == 'started':
                    receipt.update(started=True, status='started')
                if (state == 'cancelled' and receipt.get('kind') == 'steer' and not receipt.get('started')
                        and not receipt.get('delivered') and not receipt.get('completed')):
                    # Dropped from the native queue before the model saw it (an interrupt's
                    # cancel_queued): no result will ever name it, so it stops gating input.
                    receipt.update(status='cancelled', cancelled=True, cancelled_cursor=cursor)
                    self.pending.discard(mid)
                    self.update(pending_message_uuids=sorted(self.pending))
                    self.event('steer_cancelled', {'message_uuid': mid, 'frame_cursor': cursor})
                self.store.put('receipts', self.sid, receipt, mid)
        elif typ == 'result':
            self.reset_settlement()
            queued = event.get('queued_turn_count')
            if queued is not None and (type(queued) is not int or queued < 0):
                self.update(protocol_attention=True)
            self.update(native_queued_turns=queued or 0)
            windows = dict(self.record.get('context_windows') or {})
            for model, usage in (event.get('modelUsage') or {}).items():
                if isinstance(usage, dict) and type(usage.get('contextWindow')) is int and usage['contextWindow'] > 0:
                    windows[model] = usage['contextWindow']
            self.update(context_windows=windows)
            mids = event.get('user_message_uuids') or [event.get('user_message_uuid')]
            origin = event.get('origin')
            background = not user_origin(origin)
            identity_key = hashlib.sha256(json.dumps([self.generation, event.get('uuid') or cursor,
                event.get('result_index'), origin, mids], sort_keys=True).encode()).hexdigest()
            # Result copies live in their own rows (Store.results), written once, never in the session record:
            # the identity for duplicate detection, and a background result's summary (it may also name an input;
            # `state` answers the newest as last_synthetic_result).
            if self.store.result_seen(self.sid, identity_key):
                self.event('result_duplicate', {'frame_cursor': cursor, 'identity_key': identity_key})
                return
            summary = {key: event.get(key) for key in ('subtype', 'is_error', 'terminal_reason',
                'result', 'errors', 'permission_denials', 'origin', 'result_index',
                'user_message_uuid', 'user_message_uuids', 'queued_turn_count')}
            summary['cursor'] = cursor
            self.store.put_result(self.sid, identity_key, cursor, background)
            self.host.supervisor.result(self, event, cursor, [mid for mid in mids if mid], summary, turn_start=turn_start)
            if background:
                self.store.put_result(self.sid, identity_key, cursor, True, summary)  # classified by result()
            for mid in mids:
                receipt = self.store.get('receipts', self.sid, mid)
                if receipt:
                    # Multiple result indexes/origins remain separate receipts, never task success.
                    existing = receipt.setdefault('results', [])
                    identity = (event.get('uuid'), event.get('result_index'), origin, self.generation)
                    if not any(tuple(row['identity']) == identity for row in existing):
                        existing.append({'identity': identity, **summary})
                    self.store.put('receipts', self.sid, receipt, mid)
            self.update(pending_message_uuids=sorted(self.pending), last_result_cursor=cursor,
                        last_terminal_reason=event.get('terminal_reason'))
            # Origin classifies supervision, not which explicitly named user inputs this turn answered.
            self.host.reconcile_pending_inputs(self.record, message_uuids=mids)
            if not background:
                for mid in mids:
                    receipt = self.store.get('receipts', self.sid, mid)
                    if receipt:
                        self.host.supervisor.recovery_result(self, receipt, summary)
        elif typ == 'system' and event.get('subtype') == 'init':
            if event.get('apiKeySource') not in (None, 'none'):
                self.update(state='launch_blocked', financial_route_attention=True)
                if annual:
                    self.update(**{key: None for key in ('last_rate_limit_info', 'last_rate_limit_at',
                        'last_rate_limit_cursor', 'last_rate_limit_account', 'last_rate_limit_generation')})
                self.host.supervisor.incident(self.record, 'financial_entitlement', 'alert_no_retry', cursor,
                    detail={'reason': 'native init apiKeySource was not none'}, attention=True)
            self.update(actual_model=event.get('model'), mcp_servers=event.get('mcp_servers'),
                        tools=event.get('tools'), native_init_cursor=cursor)
            # P5 §5.2 site 8: every tool name the init lists that the inventory lacks, recorded once and driving
            # nothing. A non-list `tools` is malformed init, never a TypeError (the old `or []` iterated a dict's
            # keys and raised on an int).
            tools = event.get('tools')
            if isinstance(tools, list):
                for tool in tools:
                    if not (isinstance(tool, str) and native_surface.known('claude', 'tool', tool)):
                        self.host.native_register.observe('claude', 'tool', tool, effect='recorded',
                                                          session=self.sid,
                                                          version=self.record.get('native_cli_version'))
            self.verify_model_witness(event.get('model'), cursor)
            for mid in sorted(self.pending):
                # A primary init after an only-if-idle input's `started` frame and before its replay echo: that input
                # opened this turn (contract [ap:547BDB] §0 check 4).
                receipt = self.store.get('receipts', self.sid, mid)
                if (receipt and receipt.get('only_if_idle') and receipt.get('opened_turn') is None
                        and receipt.get('started') and not receipt.get('acknowledged')):
                    receipt.update(opened_turn=True, opened_turn_cursor=cursor)
                    self.store.put('receipts', self.sid, receipt, mid)
        elif typ == 'assistant':
            from .context import input_tokens
            # The CLI's result repeats API status/kind, but not the generic assistant
            # error discriminant or its parameters. A later ordinary assistant clears it.
            assistant_error = {
                'generation': self.generation, 'turn_start': turn_start, 'cursor': cursor,
                **{key: event[key] for key in ('error', 'api_error', 'api_error_status',
                    'api_error_type', 'api_error_code', 'api_error_params') if key in event},
            } if event.get('is_api_error_message') is True or event.get('error') else None
            if annual:
                self.host.supervisor.observe_annual_auth(self, event, cursor, turn_start)
            message = event.get('message') or {}
            # Remember only explicit background tool inputs; attach in either native frame order.
            for block in message.get('content') or []:
                if not isinstance(block, dict) or block.get('type') != 'tool_use':
                    continue
                self.track_tool_use(block)
                tool_input = block.get('input')
                if not isinstance(tool_input, dict) or tool_input.get('run_in_background') is not True:
                    continue
                tool_id = block.get('id')
                if not isinstance(tool_id, str):
                    continue
                tool_input = {'name': block.get('name') if isinstance(block.get('name'), str) else '',
                    'command': tool_input['command'][:1024] if isinstance(tool_input.get('command'), str) else '',
                    'description': tool_input['description'][:256] if isinstance(tool_input.get('description'), str) else ''}
                self.background_inputs[tool_id] = tool_input
                if len(self.background_inputs) > 64:
                    self.background_inputs.pop(next(iter(self.background_inputs)))
                tasks = self.record.get('background_tasks') or {}
                if any(t.get('tool_use_id') == tool_id and 'tool_input' not in t for t in tasks.values()):
                    self.update(background_tasks={task_id: {**task, 'tool_input': tool_input}
                        if task.get('tool_use_id') == tool_id and 'tool_input' not in task else task
                        for task_id, task in tasks.items()})
            if (message.get('model') != '<synthetic>' and message.get('stop_reason')
                    and not event.get('parent_tool_use_id') and not event.get('isSidechain')
                    and input_tokens(message.get('usage')) is not None):
                prior = self.record.get('last_completed_model_call') or {}
                same = message.get('id') and prior.get('message_id') == message['id']
                self.completed_call({'usage': dict(message['usage']),
                    'model': message.get('model'), 'message_id': message.get('id'),
                    'generation': self.generation,
                    'measured_at': prior.get('measured_at') if same else time.time(),
                    'cursor': cursor, 'source': 'host completed assistant model-call usage'})
            self.update(last_assistant_model=event.get('message', {}).get('model'),
                        last_assistant_cursor=cursor, last_assistant_error=assistant_error)
            self.verify_model_witness(event.get('message', {}).get('model'), cursor, api_error=bool(assistant_error))
        elif typ == 'rate_limit_event':
            if (annual and (not (self.record.get('annual_initialize') or {}).get('accepted')
                         or self.record.get('financial_route_attention'))):
                return  # Never publish a contradicted route or another conversation's frame as annual evidence.
            info = event.get('rate_limit_info', {})
            self.update(last_rate_limit_info=info, last_rate_limit_cursor=cursor,
                        last_rate_limit_at=time.time(), last_rate_limit_account=self.record.get('account'),
                        last_rate_limit_generation=self.generation)
            # Paid usage credits are part of the subscription route, not API-key billing.
            # The provider's actual exhaustion errors and usage_lockout still stop unavailable work.
            if self.record.get('native_retry_active'):
                # Either order: a rejected usage window during a 429 retry is a lockout, never a sleep to the reset.
                self.host.supervisor.quota_lockout(self, cursor)
        if typ == 'system' and event.get('subtype') == 'api_retry':
            self.update(native_retry_active=True, last_retry={'cursor': cursor,
                **{k: event.get(k) for k in ('attempt', 'max_retries', 'retry_delay_ms', 'error_status', 'error')}})
            self.host.supervisor.incident(self.record, 'native_retry', source_cursor=cursor,
                                          detail=self.record['last_retry'])
            self.host.supervisor.quota_lockout(self, cursor)
        if typ == 'system' and event.get('subtype') in TASK_SUBTYPES:
            if getattr(self.host, 'observations', None) is not None:
                self.host.observations.task_event(self, event, cursor)
            if event['subtype'] == 'task_notification':
                self.fork_notice_witness(event, cursor)
            tasks = dict(self.record.get('background_tasks') or {})
            sub = event['subtype']
            task_id = event.get('task_id')
            if sub != 'background_tasks_changed':
                self.reset_settlement()
            if sub == 'background_tasks_changed':
                level = event.get('tasks')
                valid_level = (event.get('session_id') in (None, self.sid) and isinstance(level, list) and all(isinstance(t, dict) and
                    isinstance(t.get('task_id'), str) and isinstance(t.get('run_id'), str) for t in level))
                if not valid_level:
                    self.update(background_level_known=False, protocol_attention=True)
                    return
                prior_tasks = tasks
                tasks = {t['task_id']: {**(tasks[t['task_id']] if t['task_id'] in tasks and
                    tasks[t['task_id']].get('run_id') == t['run_id'] else {}), **t, 'cursor': cursor} for t in level}
                # Null/omitted level fields never erase a task_started tool-use binding.
                for tid, item in tasks.items():
                    prior = prior_tasks.get(tid) or {}
                    if not item.get('tool_use_id') and prior.get('run_id') == item['run_id'] and prior.get('tool_use_id'):
                        item['tool_use_id'] = prior['tool_use_id']
                self.update(background_level_known=True, background_level_cursor=cursor)
                probe = self.settlement_probe
                if probe and probe.get('response_frame') and self.frame_number > probe['response_frame']:
                    # initialize's fresh task snapshot is the first subsequent level, never a
                    # cached empty map or a terminal edge. It has no native request_id.
                    if not probe.get('snapshot_cursor'):
                        probe.update(snapshot_cursor=cursor, tasks=level,
                            snapshot_revision=self.work_revision, snapshot_at=self.host.monotonic())
            elif sub == 'task_started' and task_id and event.get('is_backgrounded'):
                if task_id in tasks and tasks[task_id].get('run_id') != event.get('run_id'):
                    self.update(background_level_known=False)
                else:
                    tasks[task_id] = {**event, 'cursor': cursor}
                    tasks[task_id]['started_at'] = time.time()
                    if event.get('tool_use_id') in self.background_inputs:
                        tasks[task_id]['tool_input'] = self.background_inputs[event['tool_use_id']]
            elif sub in ('task_progress', 'task_updated') and task_id:
                previous = tasks.get(task_id)
                patch = event.get('patch') or {}
                same_run = (previous is not None and isinstance(event.get('run_id'), str) and
                    previous.get('run_id') == event.get('run_id'))
                if same_run:
                    if patch.get('status') in ('completed', 'failed', 'killed', 'stopped'):
                        tasks.pop(task_id, None)
                    else:
                        tasks[task_id] = {**previous, **event, **patch, 'cursor': cursor}
                        if not tasks[task_id].get('tool_use_id') and previous.get('tool_use_id'):
                            tasks[task_id]['tool_use_id'] = previous['tool_use_id']
                elif sub == 'task_updated' and patch.get('is_backgrounded') is True:
                    if previous is not None:
                        self.update(background_level_known=False)
                    else:
                        tasks[task_id] = {**event, **patch, 'cursor': cursor}
            elif sub == 'task_notification' and task_id:
                if event.get('status') in ('completed', 'failed', 'stopped'):
                    if (task_id in tasks and isinstance(event.get('run_id'), str) and
                            tasks[task_id].get('run_id') == event.get('run_id')):
                        tasks.pop(task_id, None)
                else:
                    if task_id in tasks and tasks[task_id].get('run_id') != event.get('run_id'):
                        self.update(background_level_known=False)
                    else:
                        tasks[task_id] = {**event, 'cursor': cursor}
            if tasks:
                self.reset_settlement()
            self.update(background_tasks=tasks, background_unsettled=bool(tasks))
            # A background task that ends while the session's own turn is closed WAKES the session: Claude Code
            # queues its notification and starts a turn for it (observed order: task_updated completed ->
            # task_notification -> background_tasks_changed -> session_state_changed running -> init). Between
            # those frames the level is empty and the state idle, so without this marker a reader sees "done"
            # for a few milliseconds while a wake-up is due. The wake turn's own init (or result) clears it; a
            # deliberate stop (killed/stopped) queues no notification and never sets it.
            ended = ((event.get('patch') or {}).get('status') if sub in ('task_updated', 'task_progress')
                     else event.get('status') if sub == 'task_notification' else None)
            if (ended in ('completed', 'failed') and event.get('parent_tool_use_id') is None
                    and event.get('isSidechain') is not True
                    and (self.record.get('native_session_state') == 'idle'
                         or self.record.get('primary_turn_open') is False)):
                self.update(native_wake_pending=True, native_wake_cursor=cursor)
        sub = event.get('subtype')
        if typ == 'system' and not (isinstance(sub, str) and sub in SYSTEM_SUBTYPES):
            # A system frame is a status notice: it carries no input, result or effect. An unknown
            # subtype is retained and logged, never a settlement hold (nothing can be lost by it).
            # Only the automatic collector refuses this generation: a new native notice may
            # announce work its readback does not cover (collection.collection_refusal).
            self.event('unknown_system_subtype', {'frame_cursor': cursor, 'subtype': sub})
            seen = list(self.record.get('unknown_system_subtypes') or [])
            if str(sub) not in seen:
                self.update(unknown_system_subtypes=seen + [str(sub)])
            # Recorded inside the frame's own transaction: the event above and this record commit together.
            self.host.native_register.observe('claude', 'system_subtype', str(sub), effect='refuses_collection',
                                              session=self.sid, version=self.record.get('native_cli_version'))
        if typ == 'system' and event.get('subtype') in ('task_started', 'task_notification', 'permission_denied'):
            if event.get('subtype') == 'permission_denied':
                self.host.supervisor.incident(self.record, 'permission_denied', source_cursor=cursor,
                                              mids=sorted(self.pending), detail=event)
            field = 'denial_cursors' if event.get('subtype') == 'permission_denied' else 'task_cursors'
            for mid in self.pending:
                receipt = self.store.get('receipts', self.sid, mid)
                receipt.setdefault(field, []).append(cursor)
                self.store.put('receipts', self.sid, receipt, mid)
        if typ == 'user':
            blocks = event.get('message', {}).get('content', [])
            if isinstance(blocks, list):
                for block in blocks:
                     if (isinstance(block, dict) and block.get('type') == 'tool_result'
                             and block.get('tool_use_id') in self.bash_in_flight):
                        self.bash_in_flight.discard(block['tool_use_id'])
                        self.bash_done.add(block['tool_use_id'])
                     if (isinstance(block, dict) and block.get('type') == 'tool_result'
                             and block.get('tool_use_id') in self.root_search_calls):
                        tool = self.root_search_calls.pop(block['tool_use_id'])
                        answer = self.root_search_hooked.pop(block['tool_use_id'], None)
                        # Only a call that ran says anything: an error result may be a validation failure
                        # (no hook runs then), an interrupt, a refusal or the hook's own timeout.
                        condition = (None if block.get('is_error') else 'missing_callback' if answer is None
                                     else 'deny_ignored' if answer == 'deny' else None)
                        self.root_search_witness(cursor, checked=True, condition=condition, tool=tool,
                                                 tool_use_id=block['tool_use_id'])
                     if isinstance(block, dict) and block.get('type') == 'tool_result' and block.get('is_error'):
                        self.host.supervisor.incident(self.record, 'tool_error_receipt', source_cursor=cursor,
                            mids=sorted(self.pending), detail={'tool_use_id': block.get('tool_use_id'),
                                'task_verdict': 'not_inferred; may be expected negative test'},
                            key=cursor + ':tool:' + str(block.get('tool_use_id')))
                        for mid in self.pending:
                            receipt = self.store.get('receipts', self.sid, mid)
                            receipt.setdefault('tool_errors', []).append({'tool_use_id': block.get('tool_use_id'),
                                                                        'cursor': cursor})
                            self.store.put('receipts', self.sid, receipt, mid)

    def verify_model_witness(self, model, cursor, *, api_error=False):
        from .controls import compare_model
        if api_error or model == '<synthetic>':
            return  # A local CLI diagnostic names no executed model.
        expected = (self.record.get('controls_effective') or {}).get('model')
        # Only a model the native positively names differently blocks (cost and billing); one the
        # comparison cannot place (an alias, an empty value) is not a difference.
        if isinstance(model, str) and expected and compare_model(expected, model) == 'differs':
            self.update(setting_control_pending=True, settings_mismatch=True,
                setting_control_state='mismatch', setting_control_request_id=None,
                setting_control_disclosure=f'native execution model {model} differs from applied readback {expected}')
            self.host.supervisor.incident(self.record, 'execution_model_mismatch', 'escalate', cursor,
                sorted(self.pending), {'expected_applied_model': expected, 'execution_model': model}, True)

    # @beacon[
    #   id=opc@NativeSession.permission,
    #   slice_labels=opc-claude-seats,opc-rows,
    #   kind=ast,
    #   comment=Answer lexical permissions (routing hook_callback with source_path to the same permissions table), emit a permission_request incident carrying typed request_ref (not duplicated request_raw), and persist compact canonical v2 permissions.body with response_raw, original Workflowy association once and request_ref/SHA-256; checks cross-generation duplicates via view='decision' hash comparison without raw reads and applies root-search/delete-guard fallback when PreToolUse never answered.,
    # ]
    def permission(self, event, text, cursor, *, workflowy_capability=None, source_path=()):
        """Replay exact decisions only after associating their original invocation with this observer."""
        request = event.get('request', {})
        if request.get('subtype') == 'hook_callback':
            return self.hook_callback(event, text, cursor, source_path=source_path)
        rid = event.get('request_id')
        self.reset_settlement()
        pending = dict(self.record.get('pending_native_requests') or {})
        pending[rid or 'unknown'] = {'subtype': request.get('subtype'), 'cursor': cursor,
            # A subagent's own tool permission (native agent_id) is not the Manager's turn.
            **({'agent_id': request['agent_id']} if isinstance(request.get('agent_id'), str) else {})}
        self.update(pending_native_requests=pending)
        # A root search (docs/root-search-guard.md) is refused; the check allows on any doubt. A call the
        # PreToolUse hook judged (with the folder Claude Code reported) is not judged again here. A request
        # carries no folder and the shell may have moved since launch, so the folder is unknown: a relative
        # or missing Grep/Glob path is never judged against the launch folder.
        refusal = (judge_root_search(request.get('tool_name'), request.get('input'), None,
                                     glob_honours_gitignore=self.record.get('glob_honours_gitignore') is True)
                   if request.get('subtype') == 'can_use_tool'
                   and request.get('tool_use_id') not in self.root_search_hooked else None)
        # The delete guard (docs/delete-guard.md) judges a Bash call the hook never answered, the folder unknown.
        deleting = (self.delete_guard(request.get('input'), None)
                    if not refusal and request.get('subtype') == 'can_use_tool' and request.get('tool_name') == 'Bash'
                    and request.get('tool_use_id') not in self.root_search_hooked else None)
        denial = refusal.message if refusal else (deleting.message if deleting and deleting.deny else None)
        behavior = 'deny' if denial else 'allow'
        req_raw = member_raw(text, 'request')
        req_hash = hashlib.sha256(req_raw.encode('utf-8')).hexdigest()
        req_ref = {'cursor': cursor, 'path': [*source_path, 'request'], 'sha256': req_hash}
        self.host.supervisor.incident(self.record, 'permission_request', source_cursor=cursor,
            mids=sorted(self.pending), detail={'request_id': rid, 'request_ref': req_ref,
                'tool_name': request.get('tool_name'), 'tool_use_id': request.get('tool_use_id'),
                'behavior': behavior if request.get('subtype') == 'can_use_tool' else 'not_automatically_answered'})
        if request.get('subtype') != 'can_use_tool' or not isinstance(rid, str):
            self.event('unsupported_control_request', {'frame_cursor': cursor,
                       'request_id': rid, 'subtype': request.get('subtype')})
            self.update(protocol_attention=True)
            self.host.supervisor.incident(self.record, 'unsupported_control_request', 'escalate', cursor,
                sorted(self.pending), {'request_id': rid, 'subtype': request.get('subtype')}, True)
            return
        previous = self.store.permission(self.sid, self.generation, rid, view='decision')
        if previous:
            invocation = previous.get('workflowy_invocation')
            if invocation:
                # The deliberate cross-generation rid lookup returns ORIGINAL facts, never incoming input.
                generations = (previous.get('decision_generation', self.generation), self.generation)
                outcomes = [json.loads(row[0]) for row in self.store.db.execute(
                    "SELECT detail FROM events WHERE sid=? AND generation IN (?,?) "
                    "AND kind='workflowy_invocation_outcome' "
                    "AND json_extract(detail, '$.invocation_id')=? ORDER BY seq",
                    (self.sid, *generations, invocation['invocation_id']))]
                self.workflowy_invocations.merge_cached(previous, outcomes)
            self.event('permission_duplicate', {'request_id': rid, 'frame_cursor': cursor,
                       'original_cursor': previous['request_cursor'],
                       'changed_request': previous.get('request_hash') != req_hash})
            self.enqueue(previous['response_raw'].encode('utf-8') + b'\n', 'permission',
                         {'request_id': rid, 'duplicate': True})
            return
        if (workflowy_tool(request.get('tool_name')) and 'input' in request
                and self.record.get('workflowy_readiness_required')
                and workflowy_capability is None):
            if rid not in self.workflowy_permission_tasks:
                task = asyncio.create_task(self.workflowy_permission(event, text, cursor, source_path=source_path))
                self.workflowy_permission_tasks[rid] = task
                self.control_tasks.add(task)
                task.add_done_callback(self.control_tasks.discard)
                task.add_done_callback(lambda _task: self.workflowy_permission_tasks.pop(rid, None))
            return  # Keep draining stdout; no permission or semantic call is sent while probing.
        # No float roundtrip: input's exact lexical JSON is transplanted into updatedInput.
        input_present = 'input' in request
        input_raw = member_raw(text, 'request', 'input') if input_present else None
        invocation = None
        recovery_error = None
        updated_input_raw = input_raw
        if workflowy_tool(request.get('tool_name')) and input_present and not refusal:
            invocation = self.workflowy_invocations.prepare({**request, 'request_id': rid}, input_raw)
            invocation['permission_request_id'] = rid
            updated_input_raw = self.workflowy_invocations.input(invocation, workflowy_capability or {})
            if updated_input_raw is None:
                # An older daemon cannot recover K. Sending the original unkeyed input would repeat an
                # uncertain write. Answer the contract's unknown result, never turn recovery into invoke.
                recovery_error = {'success': False, 'error': {'code': 'upstream_outcome_unknown',
                    'message': 'Workflowy invocation recovery is unavailable on this daemon; read back before retry.',
                    'retryable': False, 'outcome': 'unknown', 'invocation_id': invocation['invocation_id'],
                    'recovery': 'read_back_before_retry'}}
                invocation['state'] = 'resolved'
                behavior = 'deny'
        if denial:
            response_raw = ('{"type":"control_response","response":{"subtype":"success","request_id":' +
                json.dumps(rid) + ',"response":{"behavior":"deny","message":' + json.dumps(denial) + '}}}')
        elif recovery_error:
            response_raw = json.dumps({'type': 'control_response', 'response': {'subtype': 'success',
                'request_id': rid, 'response': {'behavior': 'deny', 'message': json.dumps(recovery_error)}}})
        else:
            response_raw = ('{"type":"control_response","response":{"subtype":"success",'
                '"request_id":' + json.dumps(rid) + ',"response":{"behavior":"allow",'
                '"updatedInput":' + updated_input_raw + '}}}') if input_present else (
                '{"type":"control_response","response":{"subtype":"success","request_id":' +
                json.dumps(rid) + ',"response":{"behavior":"allow"}}}')
        body = {'request_id': rid, 'request_cursor': cursor,
                'decision_generation': self.generation,
                'request_raw': req_raw, 'input_raw': input_raw,
                'input_present': input_present,
                'tool_name': request.get('tool_name'), 'tool_use_id': request.get('tool_use_id'),
                'reason_fields': {key: value for key, value in request.items()
                                  if key not in ('input', 'subtype', 'tool_name', 'tool_use_id')},
                'reason': 'unknown' if not any(key not in ('input', 'subtype', 'tool_name', 'tool_use_id')
                                             for key in request) else 'native fields retained',
                'behavior': behavior, 'response_raw': response_raw,
                **({'workflowy_invocation': invocation, 'updated_input_raw': updated_input_raw} if invocation else {}),
                **({'workflowy_recovery_error': recovery_error} if recovery_error else {}),
                **({'root_search': refusal.record()} if refusal else {}),
                **({'delete_guard': deleting.record} if deleting else {})}
        self.store.permission(self.sid, self.generation, rid, body, view='decision', request_ref=req_ref)
        if not input_present:
            self.event('permission_input_absent', {'request_id': rid, 'frame_cursor': cursor,
                       'behavior': 'allow', 'updated_input': 'omitted; no original input supplied'})
            self.update(protocol_attention=True)
        self.event('permission_decision', {'request_id': rid, 'behavior': behavior,
                    'tool_name': body['tool_name'], 'tool_use_id': body['tool_use_id'],
                    'request_cursor': cursor, 'reason': body['reason'],
                    **({'root_search': refusal.record()} if refusal else {}),
                    **({'delete_guard': deleting.record} if deleting else {})})
        self.enqueue(response_raw.encode('utf-8') + b'\n', 'permission', {'request_id': rid})

    # @beacon[
    #   id=opc@NativeSession.workflowy_permission,
    #   slice_labels=opc-claude-seats,
    #   kind=ast,
    #   comment=Waits for Workflowy capability on the generation's endpoint while stdout keeps draining and preserves outer-frame source_path across async capability probes; an unresolved reissue first restores its native transport/catalog and keeps the same key without repeating semantic work.,
    # ]
    async def workflowy_permission(self, event, text, cursor, *, source_path=()):
        """Capability belongs to this endpoint/instance, not the model or a tool-family guess."""
        request = event['request']
        try:
            input_raw = member_raw(text, 'request', 'input')
            row = self.workflowy_invocations.prepare({**request, 'request_id': event['request_id']}, input_raw)
            if row.get('retry_after'):
                await asyncio.sleep(row['retry_after'])
            if row['intent'] == 'recover' or row.get('retry_after'):
                from .controls import ensure_workflowy_ready
                await ensure_workflowy_ready(self)  # Transport/catalog only, never repeat the semantic write here.
            while self.process.returncode is None:
                try:
                    capability = await asyncio.to_thread(probe_workflowy_invocation,
                        self.record['launch']['workflowy_url'], self.workflowy_bearer)
                except (OSError, ValueError):
                    await asyncio.sleep(1)  # Outage: wait, never turn a missing capability into a fresh write.
                    continue
                self.workflowy_invocations.capability = capability
                self.permission(event, text, cursor, workflowy_capability=capability, source_path=source_path)
                return
        except Exception as error:
            if isinstance(error, (OSError, sqlite3.Error)):
                self.failed_storage(error)
            else:
                self.event('workflowy_permission_attention', {'request_id': event.get('request_id'),
                                                            'failure': type(error).__name__})

    # @beacon[
    #   id=opc@NativeSession.hook_callback,
    #   slice_labels=opc-claude-seats,
    #   kind=ast,
    #   comment=Answers every native hook_callback at once (both PreToolUse hooks registered at initialize): denies root searches and enforces delete guard, hands a retired-conductor-guard callback to NativeSession.retired_conductor_hook, stores compact canonical v2 permission records with typed request_ref (preserving outer-frame source_path) and compares duplicate request IDs via view='decision' SHA-256 without raw reads.,
    # ]
    def hook_callback(self, event, text, cursor, *, source_path=()):
        request = event.get('request', {})
        rid = event.get('request_id')
        hook_input = request.get('input') if isinstance(request.get('input'), dict) else {}
        self.reset_settlement()
        pending = dict(self.record.get('pending_native_requests') or {})
        pending[rid or 'unknown'] = {'subtype': 'hook_callback', 'cursor': cursor,
            **({'agent_id': hook_input['agent_id']} if isinstance(hook_input.get('agent_id'), str) else {})}
        self.update(pending_native_requests=pending)
        if not isinstance(rid, str):
            self.event('unsupported_control_request', {'frame_cursor': cursor, 'request_id': rid,
                       'subtype': 'hook_callback'})
            self.update(protocol_attention=True)
            self.host.supervisor.incident(self.record, 'unsupported_control_request', 'escalate', cursor,
                sorted(self.pending), {'request_id': rid, 'subtype': 'hook_callback'}, True)
            return
        req_raw = member_raw(text, 'request')
        req_hash = hashlib.sha256(req_raw.encode('utf-8')).hexdigest()
        req_ref = {'cursor': cursor, 'path': [*source_path, 'request'], 'sha256': req_hash}
        previous = self.store.permission(self.sid, self.generation, rid, view='decision')
        if previous:
            self.event('permission_duplicate', {'request_id': rid, 'frame_cursor': cursor,
                       'original_cursor': previous['request_cursor'],
                       'changed_request': previous.get('request_hash') != req_hash})
            self.enqueue(previous['response_raw'].encode('utf-8') + b'\n', 'permission',
                         {'request_id': rid, 'duplicate': True})
            return
        tool_use_id = request.get('tool_use_id') or hook_input.get('tool_use_id')
        if request.get('callback_id') == RETIRED_CONDUCTOR_HOOK:
            return self.retired_conductor_hook(request, hook_input, rid, cursor, req_raw, req_ref, tool_use_id)
        refusal = cwd = deleting = None
        judged = (request.get('callback_id') == ROOT_SEARCH_HOOK
                  and hook_input.get('hook_event_name') == 'PreToolUse')
        others_running = bool(self.bash_in_flight - {tool_use_id}) or self.adopted_turn
        if judged:
            # Claude Code reports the folder its shell stands in. Another main-thread Bash still running may
            # move it before this call starts, so the folder is known only while none is (docs/root-search-guard.md).
            cwd = hook_input.get('cwd') if isinstance(hook_input.get('cwd'), str) else None
            if others_running:
                cwd = None
            refusal = judge_root_search(hook_input.get('tool_name'), hook_input.get('tool_input'), cwd, shell_cwd=cwd,
                                        glob_honours_gitignore=self.record.get('glob_honours_gitignore') is True)
            if not refusal and hook_input.get('tool_name') == 'Bash':
                deleting = self.delete_guard(hook_input.get('tool_input'), cwd)  # docs/delete-guard.md
        denial = refusal.message if refusal else (deleting.message if deleting and deleting.deny else None)
        behavior = 'deny' if denial else 'no_opinion'
        if judged and isinstance(tool_use_id, str):
            self.root_search_hooked[tool_use_id] = behavior
            if len(self.root_search_hooked) > 1024:
                self.root_search_hooked.pop(next(iter(self.root_search_hooked)))
        response_raw = hook_response(rid, denial)
        records = {**({'root_search': refusal.record()} if refusal else {}),
                   **({'delete_guard': deleting.record} if deleting else {})}
        body = {'request_id': rid, 'request_cursor': cursor, 'decision_generation': self.generation,
                'request_raw': req_raw, 'kind': 'hook_callback',
                'callback_id': request.get('callback_id'), 'tool_name': hook_input.get('tool_name'),
                'tool_use_id': tool_use_id, 'hook_cwd': hook_input.get('cwd'), 'cwd_known': cwd is not None,
                'behavior': behavior, 'response_raw': response_raw, **records}
        self.store.permission(self.sid, self.generation, rid, body, view='decision', request_ref=req_ref)
        self.event('hook_decision', {'request_id': rid, 'behavior': behavior, 'callback_id': body['callback_id'],
                   'tool_name': body['tool_name'], 'tool_use_id': tool_use_id, 'request_cursor': cursor,
                   'cwd_known': body['cwd_known'], **records})
        if not judged:
            self.event('hook_callback_unknown', {'request_id': rid, 'frame_cursor': cursor,
                       'callback_id': request.get('callback_id')})
        else:
            self.root_search_witness(cursor, answered=behavior, tool=hook_input.get('tool_name'),
                                     tool_use_id=tool_use_id, condition='cwd_missing' if (
                                         not isinstance(hook_input.get('cwd'), str) and not others_running) else None)
        self.enqueue(response_raw.encode('utf-8') + b'\n', 'permission', {'request_id': rid})

    # @beacon[
    #   id=opc@NativeSession.retired_conductor_hook,
    #   slice_labels=opc-claude-seats,opc-addressing,
    #   kind=ast,
    #   comment=Answers one retired-conductor-guard PreToolUse callback: a Conductor or its fork with a bound program is answered by index-only Room.holds through conductor_fence.workflowy_refusal, so a mutating Workflowy call is denied with the canonical refusal before Workflowy runs while read-only verbs, every other role and a guard failure pass untouched.,
    # ]
    def retired_conductor_hook(self, request, hook_input, rid, cursor, req_raw, req_ref, tool_use_id):
        """Deny a retired Conductor's mutating Workflowy call; every other call is no opinion."""
        denial = None
        try:
            from conductor_fence import workflowy_refusal
            denial = workflowy_refusal(self.record, 'cc-' + self.sid, hook_input.get('tool_name'),
                                       hook_input.get('tool_input'))
        except Exception as error:  # a guard failure never becomes a refusal or a broken hook answer
            self.event('retired_conductor_guard_error', {'request_id': rid, 'failure': type(error).__name__})
        response_raw = hook_response(rid, denial)
        body = {'request_id': rid, 'request_cursor': cursor, 'decision_generation': self.generation,
                'request_raw': req_raw, 'kind': 'hook_callback', 'callback_id': request.get('callback_id'),
                'tool_name': hook_input.get('tool_name'), 'tool_use_id': tool_use_id,
                'hook_cwd': hook_input.get('cwd'), 'cwd_known': isinstance(hook_input.get('cwd'), str),
                'behavior': 'deny' if denial else 'no_opinion', 'response_raw': response_raw,
                **({'retired_conductor_guard': {'reason': denial}} if denial else {})}
        self.store.permission(self.sid, self.generation, rid, body, view='decision', request_ref=req_ref)
        self.event('retired_conductor_guard', {'request_id': rid, 'tool_name': hook_input.get('tool_name'),
                   'tool_use_id': tool_use_id, 'request_cursor': cursor, 'denied': bool(denial),
                   **({'reason': denial} if denial else {})})
        self.enqueue(response_raw.encode('utf-8') + b'\n', 'permission', {'request_id': rid})

    # @beacon[
    #   id=opc@NativeSession.delete_guard,
    #   slice_labels=opc-claude-seats,
    #   kind=ast,
    #   comment=The Claude side of the delete guard (docs/delete-guard.md): one Bash call's command, its folder (None when unknown) and the session's identity (cc- id, role, labels for the reviewer) through delete_guard.check; returns its Decision (deny in enforce) or None. A failure here is an event, never a broken hook answer.,
    # ]
    def delete_guard(self, tool_input, cwd):
        command = tool_input.get('command') if isinstance(tool_input, dict) else None
        if not isinstance(command, str):
            return None
        labels = self.record.get('labels') if isinstance(self.record.get('labels'), dict) else {}
        context = {'role': self.record.get('role'), 'model': self.record.get('model'),
                   **{key: labels[key] for key in ('title', 'kind', 'quick', 'manager_session', 'conductor', 'program',
                                                   'socket', 'seat_base') if labels.get(key) is not None}}
        try:
            return check_delete(command, cwd, session='cc-' + self.sid, backend='claude', context=context)
        except Exception as error:  # delete_guard.check already turns its own failures into refusals
            self.event('delete_guard_error', {'failure': type(error).__name__})
            return None

    def fork_notice_witness(self, event, cursor):
        """The outcome check on the fork notice fix: a task notice before a freshly forked process's first input can only
        name something it inherited, since it has no tasks of its own yet, so the boundary did not hold. Recorded for one
        line in `wait` and `info`; never a refusal or a hold. Rare otherwise: a launch landing in the moment the fork loads."""
        notice = self.record.get('fork_notice') or {}
        if notice.get('state') != 'on' or not notice.get('fresh') or self.record.get('last_input_uuid'):
            return
        self.update(fork_notice={**notice, 'came_back': notice.get('came_back', 0) + 1})
        self.event('fork_notice_came_back', {'task_id': event.get('task_id'), 'frame_cursor': cursor})

    # @beacon[
    #   id=opc@NativeSession.root_search_witness,
    #   slice_labels=opc-claude-seats,
    #   kind=ast,
    #   comment=The root-search hook's witness on this generation (record root_search_hook, so state and host health show it): counts hook answers and checked main-thread Bash/Grep/Glob results, and flags a missing callback, a callback with no folder, or an ignored deny once per generation as a root_search_hook escalation naming the Claude Code version. Never refuses or delays anything.,
    # ]
    def root_search_witness(self, cursor, *, answered=None, checked=False, condition=None, tool=None,
                            tool_use_id=None):
        """Record one hook answer (`answered`: deny | no_opinion) or one checked main-thread result, and flag
        `condition` (a ROOT_SEARCH_FLAGS key) the first time it occurs on this generation
        (docs/root-search-guard.md, "Is it still working?")."""
        witness = dict(self.record.get('root_search_hook') or {})
        if witness.get('generation') != self.generation:
            witness = fresh_root_search_witness(self.generation)
        if answered:
            witness.update(seen_answering=True, answered=witness['answered'] + 1,
                           denied=witness['denied'] + (answered == 'deny'))
        if checked:
            witness['results_checked'] += 1
        version = self.record.get('native_cli_version') or 'unknown'
        witness['claude_code_version'] = version
        if condition:
            witness[condition] += 1
            if condition not in witness['flags']:
                # Durable and addressed (Dan for a Manager, else the owning Conductor), never a refusal, a Send
                # hold or a recovery block: no input is named.
                incident = self.host.supervisor.incident(self.record, 'root_search_hook', 'escalate', cursor,
                    detail={'condition': condition, 'claude_code_version': version, 'tool_name': tool,
                            'tool_use_id': tool_use_id,
                            'reason': ROOT_SEARCH_FLAGS[condition].format(version=version, tool=tool or 'tool'),
                            'check': 'docs/root-search-guard.md, "Is it still working?"'},
                    attention=True, key=f'root-search-hook-{self.generation}-{condition}')
                witness['flags'] = {**witness['flags'], condition: incident['incident_id']}
                self.event('root_search_hook_flag', {'condition': condition, 'claude_code_version': version,
                           'tool_name': tool, 'tool_use_id': tool_use_id, 'frame_cursor': cursor})
        self.update(root_search_hook=witness)

    async def stderr(self):
        while True:
            try:
                data = await self.process.stderr.read(65536)
            except OSError as error:
                if not self.on_channels:
                    raise
                if isinstance(error, channels.ShortFile):
                    self.record['protocol_attention'] = True
                self.failed_storage(error)
                continue
            if not data:
                break
            if self.infrastructure_error:
                self.lost_bytes['stderr'] += len(data)
                continue
            try:
                # One transaction per read, after its raw bytes are durable; on channels deferred (line R2, path 2).
                with self.store.batch(defer_sync=self.on_channels):
                    offset = (self.process.stderr.retained() if self.on_channels else
                              self.store.append_bytes(self.sid, self.generation, 'stderr', data))
                    self.host.supervisor.activity(self)
                    stderr_cursor = self.event('stderr_bytes', stream='stderr', offset=offset, length=len(data))
                    self.update(last_stderr_cursor=stderr_cursor)
                if self.on_channels:
                    self.process.stderr.checkpoint = offset + len(data)
            except Exception as error:
                self.restore_committed()
                self.failed_storage(error)
        if not self.infrastructure_error:
            try:
                self.event('stderr_eof')
            except Exception as error:
                self.failed_storage(error)
                if self.on_channels:
                    return await self.stderr()

    # @beacon[
    #   id=opc@NativeSession.exited,
    #   slice_labels=opc-basic,opc-claude-host-sessions,
    #   kind=ast,
    #   comment=Await channel pidfd once (pipes keep their PID-exit observer), then journal exit before drain EOF with adopted unknown codes explicitly null; close only local input/owned UUID fd and release the settled owner, never a timeout-driven kill.,
    # ]
    async def exited(self):
        self._exit_task = asyncio.current_task()
        if self.on_channels:
            await self.process.wait()  # pidfd wakes once; no idle per-session polling on channels
        # asyncio Process.wait can wait for pipe EOF as well as PID exit. A tool
        # descendant may retain a pipe: observe the actual native returncode without
        # a deadline, publish exit now, and keep both drains/UUID lock alive separately.
        while self.process.returncode is None:
            await asyncio.sleep(.05)
        code = self.process.returncode
        from . import close_task
        self.record['exited_at'] = time.time()
        close_task.begin_release(self.host, self)
        exit_values = {'exit_code': code}
        if self.on_channels and self.process.exit_code_unknown:
            exit_values = {'exit_code': None, 'exit_code_unknown': True}
        # Release the already-dead native process's stdin descriptor; NEVER silence-driven.
        self.process.stdin.close()
        try:
            await self.process.stdin.wait_closed()
        except (BrokenPipeError, ConnectionResetError):
            pass
        exit_cursor = None
        try:
            exit_cursor = self.event('process_exit', {**exit_values, 'pending_message_uuids': sorted(self.pending)})
            before = self.record['state']
            self.update(state='exited_draining', **exit_values, owner='draining',
                        pending_message_uuids=sorted(self.pending), state_before_exit=before)
            for mid in self.pending:
                receipt = self.store.get('receipts', self.sid, mid)
                if receipt and not receipt.get('completed'):
                    receipt['status'] = 'uncertain'
                    self.store.put('receipts', self.sid, receipt, mid)
        except Exception as error:
            self.failed_storage(error)
        finally:
            from . import close_task
            await close_task.census_once(self.host, self)
            await asyncio.gather(self.tasks[1], self.tasks[2])
            if not self.infrastructure_error:
                try:
                    self.update(state='exited', owner='gone')
                    self.event('process_drains_settled', exit_values)
                except Exception as error:
                    self.failed_storage(error)
            if self.lock_fd is not None:
                os.close(self.lock_fd)
                self.lock_fd = None
            self.writes.put_nowait(None)
            if not self.infrastructure_error:
                try:
                    self.host.supervisor.exited(self, exit_cursor)
                finally:
                    self.host.release_ended(self)

    # @beacon[
    #   id=opc@NativeSession.send,
    #   slice_labels=opc-basic,opc-claude-seats,opc-claude-host-sessions,opc-session-lifecycle,
    #   kind=ast,
    #   comment=Delegates only_if_idle admission to session_card.may_send over claude_card (N1); steer path unchanged. Journals one user line per caller UUID under command_lock and group sync barrier, keeping strictly pre-input SendBusy and exact duplicate idempotence. An additive validated mail_meta rides its own receipt fields (mail, author_kind) outside validate_stamp's eight-key cap, and never changes admission or refusal.,
    # ]
    async def send(self, mid, submitted, original, recovery_id=None, steer=False, admission_check=None, stamp=None,
                   only_if_idle=False, reply=None, mail_meta=None):
        mid = native_id(mid)
        if not isinstance(submitted, str) or not submitted or not isinstance(original, str):
            raise ValueError('nonempty submitted and exact original text required')
        if type(only_if_idle) is not bool:
            raise ValueError('only_if_idle must be a boolean')
        if only_if_idle and steer:
            raise ValueError('only_if_idle is a Send that waits for no turn, never a steer')
        stamp = validate_stamp(stamp)
        mail_meta = validate_mail_meta(mail_meta)
        async with self.command_lock:
            previous = self.store.get('receipts', self.sid, mid)
            if previous:
                if previous['submitted'] != submitted or previous['original'] != original:
                    raise ValueError('message UUID already bound to different original/submission')
                barrier = getattr(self.host, 'syncer', None)
                if barrier is not None and syncer.unsynced_acceptance('receipt', previous):
                    await barrier.durable()  # line R2 (clarification 141): a duplicate's acceptance, once on disk
                return previous  # no second semantic write, including uncertain receipts
            if self.record.get('observation_transition') or getattr(self.host, 'observer_switch', None):
                raise RuntimeError('account transition is retiring this exact observer-only owner; reconnect after its exit')
            from .controls import ensure_workflowy_ready, initialize_route_ready
            if self.record.get('initialized') and initialize_route_ready(self.record):
                await ensure_workflowy_ready(self)
            if self.record['state'] != 'ready' or self.process.returncode is not None:
                raise coded(RuntimeError('native session not initialized and Max-confirmed/ready'), NATIVE_NOT_READY)
            if self.record.get('stdout_eof'):
                raise coded(RuntimeError('native stdout EOF; no observed reply channel, input withheld'),
                            REPLY_CHANNEL_CLOSED)
            if only_if_idle:
                # Sole only_if_idle admission authority across Claude and Neon (P2 rev 2.7 §3.3, §4.13 N1):
                # strictly pre-input refusal through session_card.may_send over card_writer.claude_card.
                from session_card import may_send
                from .card_writer import claude_card
                gate_record = self.record
                if self.pending and set(gate_record.get('pending_message_uuids') or ()) != self.pending:
                    gate_record = {**gate_record, 'pending_message_uuids': sorted(
                        self.pending | set(gate_record.get('pending_message_uuids') or ()))}
                gate = may_send(
                    claude_card(gate_record, live=(True, None, self.collection_in_progress, None)),
                    only_if_idle=True,
                )
                if not gate['ok']:
                    code = gate['code']
                    raise SendBusy(code, _CLAUDE_SEND_BUSY_DETAIL.get(code, code))
            # A steer is the native queued message (no priority field = "next"): written while the
            # turn runs, Claude Code hands it to the model at its next tool step in the same turn, or
            # it starts the next turn if this one ends first. Only the open turn, and a native retry
            # inside it, are waived for it.
            busy = own_turn_busy(self.record)
            turn_open = bool(self.pending or busy)
            if self.pending and not steer:
                raise coded(RuntimeError('busy: the Manager is still answering the previous message; wait or interrupt'),
                            INPUT_PENDING)
            if busy and not steer:
                raise coded(RuntimeError('busy: ' + busy + '; wait or interrupt'), OWN_TURN_BUSY)
            if self.record.get('setting_control_pending') or self.record.get('settings_mismatch'):
                raise coded(RuntimeError('settings pending/unverified or effective choice mismatch; Send withheld '
                                         '(press Re-check settings, or apply the model/thinking again)'),
                            SETTINGS_PENDING)
            # Background tasks (e.g. a Manager's background `oc.sh seat wait`) run independently of the
            # conversation and are its doorbell: they never block Dan's next message. An active native
            # retry blocks an ordinary Send, but never a steer into the open turn: Claude Code holds the
            # queued line through the retry and hands it to the model at its next tool step.
            steer_joins_turn = steer and turn_open
            if self.record.get('native_retry_active') and not steer_joins_turn:
                raise coded(RuntimeError('busy: native retry unsettled'), RETRY_ACTIVE)
            if admission_check is not None and not await admission_check():
                return None  # stale coordination must not disposition a recovery or admit input
            # Line R2 (R2.4 path 4): every commit from here to the intent is deferred, and no await may come inside
            # this scope; the caller is told accepted only after the barrier, still under the command lock, so a
            # duplicate Send waits and then finds this receipt on disk. Under group sync (R2 leg 11, WorkOrder
            # [ap:KE8UDC] §1) the whole admission is one transaction: the same rows and events in the same order, so
            # no snapshot (a Reader's, in another process) ever sees its receipt without its texts' intent and the
            # stdin.bin bytes that intent names, and a failure leaves no partial admission. Inline (no Syncer) the
            # second scope is another deferred one, neutral there: its commits are today's. R2 leg 13 (WorkOrder
            # [ap:NXP6NK] §3): under group sync its live state shares that commit/abort boundary (``admission``): a
            # rollback puts it back exactly, and its input reaches the writer only once the transaction has committed.
            group = getattr(self.host, 'syncer', None) is not None
            with self.store.deferred(), self.admission(group) as queued, (
                    self.store.batch() if group else self.store.deferred()):
                superseded = None
                if self.record.get('pending_recovery') and recovery_id != self.record['pending_recovery']:
                    # Dan's own message replaces a still-scheduled automatic `continue` (two inputs
                    # would race); a recovery already claimed or sending is in flight and still waits.
                    rid = self.record['pending_recovery']
                    action = self.host.supervisor.actions.get((self.record['execution_id'], rid))
                    recovery = self.store.get('recoveries', self.sid, rid)
                    if (action is not None and not action.done()) or (recovery or {}).get('status') in ('claimed', 'accepted'):
                        raise coded(RuntimeError('busy: an automatic recovery is sending its continue right now; wait a moment'),
                                    RECOVERY_ACTIVE)
                    if recovery and recovery.get('status') == 'scheduled':
                        recovery.update(status='cancelled', operator_disposition="superseded by Dan's explicit Send " + mid)
                        self.store.put('recoveries', self.sid, recovery, rid)
                    superseded = rid
                receipt = {'execution_id': self.record['execution_id'], 'generation': self.generation,
                    'message_uuid': mid, 'original': original, 'submitted': submitted,
                    'original_sha256': hashlib.sha256(original.encode()).hexdigest(),
                    'submitted_sha256': hashlib.sha256(submitted.encode()).hexdigest(),
                    'status': 'accepted', 'durable': True, 'written': False, 'acknowledged': False,
                     'started': False, 'completed': False, 'results': []}
                if steer:
                    # Two moments of its own: `queued` (native command_lifecycle queued: Claude Code
                    # holds it) and `delivered` (its replay echo, which arrives only when the model
                    # receives it). One result of any origin may name it beside the input whose turn it joined.
                    receipt.update(kind='steer', turn_open_at_send=turn_open, queued=False, delivered=False)
                if only_if_idle:
                    # Written with priority "later" (piece 0, contract §0 check 3: Claude Code holds it until a turn that
                    # opens in the same instant ends). opened_turn stays null until its frames show the order: true once a
                    # primary init follows its `started` frame before its replay echo, false if the echo comes first.
                    receipt.update(only_if_idle=True, priority='later', opened_turn=None)
                if recovery_id:
                    receipt['recovery_id'] = recovery_id
                if stamp is not None:
                    # What kind of message this is (a launch, a follow-up, a steer, a recovery …) and who sent it, as its
                    # sender stamped it: never read from the wording. `kind` above stays the native steer method's.
                    receipt['stamp'] = stamp
                if mail_meta is not None:
                    # Structured mail identity ({mail_id, mail_kind, author_kind, sender_addr}) in its own field, so the
                    # stamp's eight-key scalar cap never has to carry it.
                    receipt['mail'] = mail_meta
                    if isinstance(mail_meta.get('author_kind'), str):
                        receipt['author_kind'] = mail_meta['author_kind']
                if self.record.get('pending_escalations'):
                    # An escalation is addressed to whoever writes next: Dan for a Manager, the owning
                    # Conductor (or the Manager) for a seat. Their message is the disposition, so open
                    # escalations are recorded on this receipt and stay listed until resolved, never a
                    # refusal. What really must stop input (launch_blocked, financial attention, a positive
                    # settings mismatch) blocks through state above.
                    receipt['escalations_open_at_send'] = list(self.record['pending_escalations'])
                if superseded:
                    receipt['superseded_recovery'] = superseded
                if self.infrastructure_error:
                    raise coded(RuntimeError('durability unavailable: Send refused'), DURABILITY_UNAVAILABLE)
                self.store.put('receipts', self.sid, receipt, mid)
                # Read back before attempting stdin. This receipt never authorizes blind replay.
                if self.store.get('receipts', self.sid, mid) != receipt:
                    raise OSError('exact original receipt readback failed')
                self.pending.add(mid)
                self.reset_settlement()
                self.context_revision += 1
                # last_input_uuid names the newest accepted input (a recovery continue included), so a
                # seat script's wait can read that input's receipt and result without local state.
                # A steer that joins the open turn keeps that turn's retry/rate-limit evidence: a terminal
                # error of the same turn still schedules its recovery from it. A rejected usage window whose
                # reset is still ahead is kept across any input: this process keeps the login it started with,
                # and Claude Code repeats an unchanged rejection at most every 30 s, so a Send to a halted live
                # process may get only the 429 retry, which must halt again rather than sleep to the reset.
                rate_info = self.record.get('last_rate_limit_info')
                if not usage_lockout(rate_info, self.host.supervisor.clock()):
                    rate_info = None
                # An input is the session's own activity (fix θ: its stdin_intent, journaled next, dates it in the
                # journal) and supervision's clock sees it too.
                self.seen_at = self.host.supervisor.clock()
                self.boundary_mono = self.host.monotonic()
                from .collector import end_items_on_record
                end_items_on_record(self.record,
                                    lambda row: isinstance(row.get('reason'), dict)
                                    and row['reason'].get('code') == 'stalled',
                                    at=self.seen_at)
                self.update(pending_message_uuids=sorted(self.pending), last_activity_at=self.seen_at,
                            **({} if steer_joins_turn else {'last_retry': None, 'last_rate_limit_info': rate_info}),
                            last_input_uuid=mid, last_input_at=time.time(),
                            **({'pending_recovery': None} if superseded else {}))
                if superseded:
                    self.host.supervisor.incident(self.record, 'recovery_superseded', 'retain', mids=[mid],
                        detail={'recovery_id': superseded, 'by': 'explicit Send', 'original_replay': False})
                if not steer_joins_turn and not recovery_id:
                    self.clear_quota_halt(mid)
                payload = {'type': 'user', 'uuid': mid, 'session_id': self.sid,
                           'message': {'role': 'user', 'content': submitted}, 'parent_tool_use_id': None}
                if only_if_idle:
                    payload['priority'] = 'later'
                data, detail = (json.dumps(payload, ensure_ascii=False) + '\n').encode(), {'message_uuid': mid}
                if queued is None:
                    receipt['intent_cursor'] = self.enqueue(data, 'user', detail)
                else:  # R2 leg 13: the admission queues it for the writer once this transaction has committed
                    receipt['intent_cursor'] = self.enqueue(data, 'user', detail, queue=False)
                    queued.append((data, receipt['intent_cursor'], 'user', detail))
                self.store.put('receipts', self.sid, receipt, mid)
            barrier = getattr(self.host, 'syncer', None)
            if barrier is not None:
                # And this session's channel bytes (clarification 105). Given the caller's one-shot reply (clarification
                # 125(b)), the barrier's release writes this receipt to the caller itself, the moment the sync holds.
                if reply is None:
                    await barrier.durable(session=self)
                else:
                    await barrier.durable(session=self, reply=lambda: reply(receipt))
            return receipt

    # @beacon[
    #   id=opc@NativeSession.clear_quota_halt,
    #   slice_labels=opc-basic,opc-claude-seats,
    #   kind=ast,
    #   comment=The operator's next accepted input ends a usage-limit halt: quota_halt moves to last_quota_halt and the quota_halt escalation (carried into a resumed or reconnected generation) is dispositioned by that input. Never a refusal.,
    # ]
    def clear_quota_halt(self, mid):
        halt = self.record.get('quota_halt')
        if halt:
            self.update(quota_halt=None, last_quota_halt={**halt, 'cleared_by_input': mid, 'cleared_at': time.time()})
        for iid in list(self.record.get('pending_escalations') or []):
            if (self.store.get('incidents', self.sid, iid) or {}).get('category') == 'quota_halt':
                self.host.supervisor.resolve_incident(self.sid, iid, f'usage-limit halt answered by the next input {mid}')

    def control(self, subtype, request=None, request_id=None, *, settlement_readback=False):
        # The one authorized EOF point becomes this control on channels. Keep ordinary controls
        # barred during close/collection, but let its writer journal the already admitted close.
        ending = subtype == 'end_session' and self.record.get('state') == 'input_closing'
        if self.collection_in_progress and not settlement_readback and not ending:
            raise RuntimeError('process settlement check in progress; wait or reconnect')
        if self.record.get('state') in ('input_closing', 'exited', 'exited_draining') and not ending:
            raise RuntimeError('native input is closing or closed; reconnect first')
        if not settlement_readback and not ending:
            self.reset_settlement()
        if subtype in ('set_model', 'apply_flag_settings'):
            self.context_revision += 1
        rid = native_id(request_id) if request_id is not None else str(uuid.uuid4())
        if self.store.get('controls', self.sid, rid) is not None:
            raise ValueError('control request UUID already bound')
        payload = {'type': 'control_request', 'request_id': rid,
                   'request': {'subtype': subtype, **(request or {})}}
        body = {'request_id': rid, 'subtype': subtype, 'generation': self.generation, 'status': 'pending'}
        if settlement_readback:
            body['settlement_readback'] = True
        self.record['pending_control_requests'] = [*self.record.get('pending_control_requests', []), rid]
        self.seen_at = self.host.supervisor.clock()  # fix θ: supervision's clock; a control is the host's own traffic
        self.update()
        self.store.put('controls', self.sid, body, rid)
        body['intent_cursor'] = self.enqueue((json.dumps(payload) + '\n').encode(), 'control', {'request_id': rid})
        self.store.put('controls', self.sid, body, rid)
        return body

    async def verify_initial_settings(self):
        from .controls import dispatch_control, open_unverified
        try:
            # It answers no caller (line R2, clarification 134(2)(i)): its commits wait for no barrier here; a later
            # Send's barrier covers them, and a fall back meanwhile is no storage failure of this session.
            await dispatch_control(self, 'get_settings', {}, answers=False)
        except Exception as error:
            if isinstance(error, (OSError, sqlite3.Error)):
                self.failed_storage(error)
            elif self.process.returncode is None:
                # The readback could not run (an unexpected failure, not a different choice): the
                # launch-fixed model/effort are unverified, never "mismatched". Send opens with a loud
                # settings_unverified warning; a readback that names a different choice still blocks.
                open_unverified(self, None, None, ['model', 'effort'], source='initial',
                                 disclosure=f'the initial settings readback failed ({type(error).__name__}: '
                                            f'{str(error)[:300]})')

    async def wait_workflowy_tools(self):
        """Launch-owned readiness, independent of an oc_* observer disconnecting."""
        from .controls import ensure_workflowy_ready
        try:
            await ensure_workflowy_ready(self)
        except Exception as error:
            if isinstance(error, (OSError, sqlite3.Error)):
                self.failed_storage(error)
            else:
                self.update(workflowy_ready=False, workflowy_readiness_error=type(error).__name__)
                self.event('workflowy_readiness_attention', {'failure': type(error).__name__})


def _log_invalid_method(packet, peer_pid=None, *, where='connection'):
    """One stderr warning for a packet whose ``method`` is not a string: who sent it, what type, from which peer."""
    caller = packet.get('caller') if isinstance(packet, dict) else None
    method = packet.get('method') if isinstance(packet, dict) else None
    print(f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} claude host {where}: invalid method caller={caller!r} "
          f"method_type={type(method).__name__} peer_pid={peer_pid!r}", file=sys.stderr, flush=True)


def _invalid_method_error(packet):
    """The typed ``invalid_request`` envelope for a non-string ``method`` (the front door builds the same one)."""
    method = packet.get('method') if isinstance(packet, dict) else None
    return {'ok': False, 'error': 'ValueError',
            'message': f"invalid request: 'method' must be a string, got {type(method).__name__}",
            'code': INVALID_REQUEST}


# @beacon[
#   id=opc@ClaudeHost,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Independent native owner service with per-generation readiness, authentication witnesses and exact restart and expiry receipts. Reconstructs under host.lock without replaying input or replacing healthy processes.,
# ]
class Host:
    # @beacon[
    #   id=opc@Host.__init__,
    #   slice_labels=opc-basic,opc-host-core,
    #   kind=ast,
    #   comment=Open the exclusive Store, enforce that optional test_config_dir is allowed only on isolated non-production hosts outside ~/.claude (B3), capture immutable startup published-source identity for health and start receipts, and preserve committed annual revocations under revision-only keys before normal Catalog and native reconstruction. Attach existing Reader, rows, sync and separate Antigravity ownership; retain indexed settled-card skips and route sign-in notices only from the primary host.,
    # ]
    def __init__(self, root=STATE_ROOT, socket_path=SOCKET_PATH, launch_builder=None, auth_check=None,
                 clock=time.time, silence_threshold=600, monotonic=time.monotonic,
                 grace_override=None, host_lock_fd=None,
                 operation_id=None, start_token=None, ready_probe=None, fork_probe=None, stdio_proof=None, stdio_probe=None,
                 login_observer=None, agy_launch_builder=None, test_config_dir=None):
        from .accounts import observe_login
        from .host_start import _identity_from_file
        self.source = _identity_from_file(__file__)
        self.monotonic = monotonic
        self.grace_override = grace_override
        self.reconnect_locks = {}
        self._hold_locks = {}
        self.next_orphan_check = monotonic() + 60
        self.next_observer_publish = 0  # due on the first lifecycle tick, then every OBSERVER_PUBLISH_CADENCE
        self.root, self.socket_path = Path(root), Path(socket_path)
        self.test_config_dir = None
        if test_config_dir is not None:
            if self.root.expanduser().resolve() == STATE_ROOT.expanduser().resolve():
                raise ValueError('test_config_dir is only permitted on an isolated non-production host')
            resolved_cfg = Path(test_config_dir).expanduser().resolve()
            default_claude = (Path.home() / '.claude').resolve()
            if resolved_cfg == default_claude or default_claude in resolved_cfg.parents:
                raise ValueError('test_config_dir must be outside ~/.claude')
            self.test_config_dir = resolved_cfg
        private_dir(self.root)
        from .host_start import start_admission
        with start_admission(self.root, operation_id, inherited=host_lock_fd is not None):
            self.host_lock = owner_lock(self.root / 'host.lock', inherited_fd=host_lock_fd)
        self.start_operation, self.start_token = operation_id, start_token
        self.ready_probe, self.ready_task = ready_probe, None
        self.start_receipt = None
        self.start_receipt_error = None
        self.startup = {'store_open_ms': None, 'migrate_ms': None, 'reconstruct_ms': None,
                        'bound_at': None, 'stream_ends_seeded': 0, 'reconstructed': 0, 'finished_skipped': 0}
        self.loop_lag_samples = deque()
        self.loop_lag_task = None
        self.publish_start_receipt('initializing')  # BEFORE Store open/reconstruction, never an early endpoint
        self.store = Store(self.root)
        from .accounts import ANNUAL_AUTH_FAILED, ANNUAL_OAUTH, known_login_expiry, login_expiry_key
        # Preserve old exact-binding failures before History can forget their recovery
        # rows. Only already committed auth facts become revision-scoped meta facts.
        with self.store.batch():
            for (raw,) in self.store.db.execute("""SELECT DISTINCT json_extract(body, '$.expiry.binding')
                    FROM recoveries WHERE json_valid(body)
                    AND json_extract(body, '$.expiry.binding.mode')=?""", (ANNUAL_OAUTH,)).fetchall():
                binding = json.loads(raw)
                if (isinstance(binding.get('label'), str) and isinstance(binding.get('revision'), str)
                        and known_login_expiry(binding, db=self.store.db) == ANNUAL_AUTH_FAILED):
                    self.store.db.execute('INSERT OR IGNORE INTO meta VALUES (?, ?)',
                                         (login_expiry_key(binding), ANNUAL_AUTH_FAILED))
        self.startup.update(self.store.startup_timings)
        # P5 §5.1: after the startup migration batch above (outside any transaction, so its load-time prune and
        # clean persist never sit in someone else's), and before any session exists.
        self.native_register = Register(self.store)
        self.sessions = {}
        # Line E (slice 6): no record is held at open. Under group sync the store keeps the last write of each session
        # this core holds (line R2's comparison base), and only those (lifecycle_tick lets go of the rest).
        self.store.keep_record = lambda sid: sid in self.sessions
        self.stdio_proof = stdio_proof
        self.stdio_probe = stdio_probe or (None if auth_check or launch_builder or stdio_proof is not None
                                          else stdio_probe_check)
        self.stdio_warned = set()  # warning dedupe only; launch verdicts are never read from Store
        self.stopping, self.shutdown_task = False, None
        self.channel_tail_task = None
        self.disk_full_sessions = set()  # typed channel disk-full failures, whether their write or the tick noticed first
        self.warm = {'adopted': [], 'ended': [], 'pipe': [], 'uncertain': []}  # health.warm: what this start found
        self.adopted_starts = []  # built by reconstruction, which has no loop; adoption.start runs them
        self.list_cursor_scope = secrets.token_hex(16)  # An old host's cursor cannot resume on its replacement.
        self.rows_backfill_wake = asyncio.Event()
        self.rows_backfill_wake.set()  # Startup's queued sets join the long-lived worker after bind.
        self.changed = asyncio.Event()
        self.launch_builder, self.auth_check = launch_builder, auth_check
        self.login_observer = login_observer or ((lambda account, mode: (None, None, None))
                                                 if auth_check or launch_builder else observe_login)
        # The proof a fork's notice fix rests on (fork_notice.probe). A host handed a test auth check or builder has no
        # real CLI to prove, so it proves nothing, and its forks keep today's behaviour, unless a test hands it a probe.
        self.fork_probe = fork_probe or (None if auth_check or launch_builder else fork_notice_probe)
        self.fork_notice_proof = None
        self.launch_lock = asyncio.Lock()
        self.account_admissions = {}  # short-lived caller admissions, consumed once by their exact UUID launch
        self.server = None
        self.supervisor = Supervisor(self, clock, silence_threshold)
        # An isolated smoke/test host must not pop up warnings or contact the live Manager.
        self.login_warnings = None
        if self.root == Path(STATE_ROOT) and not auth_check and not launch_builder:
            from .login_warnings import LoginWarnings
            self.login_warnings = LoginWarnings(self.root)
        from .observations import ObservationLedger
        self.observations = ObservationLedger(self)
        from .observer_recovery import ObserverRecovery
        self.observer_recovery = ObserverRecovery(self.store)
        self.observer_switch = None
        self.observer_publications = {}
        # Contract rev 1 §10's seams: what attached modules add to health and run with serve; each attach answers None
        # (nothing attached) or its module's object, attached before reconstruction so its record writes are seen.
        self.health_parts, self.serve_parts = [], []
        # Same service and Store, deliberately separate ACP ownership and tables:
        # Claude Catalog, account, collector and supervisor walks cannot see these records.
        from .antigravity import Runtime as AntigravityRuntime
        self.antigravity = AntigravityRuntime(self, builder=agy_launch_builder)
        self.health_parts.append(self.antigravity.health)
        self.serve_parts.append(self.antigravity)
        from .collector import Collector
        self.collector = Collector(self, grace_override=grace_override)
        self.syncer = syncer.attach(self)  # line R2 (R2.2, R2.6): first, so a raised store_epoch precedes every other
        self.catalog = catalog.attach(self)
        self.metrics = metrics.attach(self)
        self.frontdoor = frontdoor.attach(self)
        self.reader = reader.attach(self)
        self.agenda = agenda.attach(self)
        self.projector = projector.attach(self)  # line R1 (R1.2): None inline; file mode: the Projector's link
        # Inline, Store.event projects each frame inside its own read's transaction; file mode, nothing here does.
        self.store.rows_writer = self.append_rows if self.projector is None else None
        self.supervisor_task = None
        self.rows_backfill_task = None
        self.forget_task = None
        self.forget_queue = deque()
        self.forget_job = None
        self.forget_admitting = 0
        self.forget_status, self.forget_current = 'idle', None
        self.forget_rows_deleted = self.forget_done = self.forget_batches = 0
        self.forget_failed = []
        self.forget_max_transaction_ms = 0
        # N1.3 (P4 rev 2.8 §6.1): each Neon restore in progress, host_uuid -> {part, after, records, events}; the
        # durable mark is the tombstone's forgotten.reinstating, and a start meets it with nothing here.
        self.neon_reinstates = {}
        # N2 (P4 rev 2.7 §12): the three once-only and never-forgotten slices' in-memory progress; the duplicate
        # walk's and the observation pass's cursors persist in meta.
        self._n2_duplicates_done = False
        self._n2_observations = None  # {'after', 'done'} once loaded from meta.observations_owner_pass
        self._n2_recovery_after, self._n2_recovery_next = None, 0.0
        self.n2_counts = {'duplicates_removed': 0, 'observations_removed': 0, 'recoveries_removed': 0}
        # N1.1 (P4 rev 2.8 §6.1): the closure point's walk, in memory only (every slice selects by state, so a start
        # begins again from the first execution): the owner cursor, the one execution in hand, each quiet execution's
        # facts, and the store's (head, owed cards) when a whole walk deleted nothing and nothing moved during it.
        self._n1_after, self._n1_walk, self._n1_quiet, self._n1_rest = '', None, {}, None
        self._n1_cycle_deleted, self._n1_cycle_head = False, None
        self.rows_backfill_status = 'idle'
        self._ws_after = None
        self._ws_floor_scan = None
        self._ws_inline_pre_first = None
        self._ws_parts_cursor = None
        self._ws_parts_cursor_loaded = False
        self._ws_parts_persisted = None
        self._ws_running = False
        self._reclaim_pages = RECLAIM_INITIAL_PAGES
        self._reclaim_seen_commit = None
        self._reclaim_quiet_since = None
        self._reclaim_not_before = 0.0
        # Set by the Supervisor only for a tick failure no single session explains; the next clean tick clears it.
        self.supervision_error = self.supervision_error_detail = self.last_supervision_error = None
        # A lost writer is NOT permission to spawn another process. Inherited flock
        # plus PID/start witness survives host death. Uncertain claims NEVER replay.
        # reconstruct owns one batch per record. Its failure has already rolled back before the
        # separate reconstruction_failed marker; the next record never shares that transaction.
        # Tombstones and finished records are skipped (read, never changed): reconstruction would leave them exactly as
        # they are. A settled card the Catalog vouches for is not even read (walk_at_start), so startup does not
        # grow with history, a restage for a line A body or derivation bump included (line E's settled stamp); during a
        # first build, a restage whose start_settled changed (or that nothing vouches for), or after an older writer,
        # every record is judged.
        # Each walked record is read by its key when its turn comes and kept nowhere (line E, slice 6).
        # The rows this walk adds to stream_ends (it only adds: each new row takes the highest rowid plus one), counted by
        # two primary-key reads, never a count of every stream (line E, slice 7).
        stream_ends_before = self.store.db.execute('SELECT COALESCE(MAX(rowid), 0) FROM stream_ends').fetchone()[0]
        reconstruct_at = time.monotonic()
        self.settled_stamped = False  # set by settled_stamp once line E's stamp names today's cards (99(4)(b))
        unsettled = self.unsettled_at_start()
        wanted = self.walk_at_start(unsettled)  # by index: the sids the start owes (line E); None: every record
        if wanted is not None:
            pending_releases = self.store.db.execute(
                "SELECT sid FROM sessions WHERE json_array_length(json_extract(record,'$.release.outstanding')) > 0 "
                "OR EXISTS (SELECT 1 FROM json_each(record,'$.release.previous') "
                "WHERE json_array_length(json_extract(value,'$.outstanding')) > 0)").fetchall()
            wanted = sorted(set(wanted) | {row[0] for row in pending_releases})
        self.startup['walk'] = 'whole' if wanted is None else 'index'
        self.store.unreadable_sessions = {}
        # A whole walk (a first build, a restage, an older writer) notes which records each card selection picks, so
        # that while no card answers for them cards_where reads these notes, never the whole store ([ap:BQKQDF] 116).
        self.start_noted = ({condition: set() for condition in self.CARD_SELECTIONS}
                            if wanted is None and getattr(self, 'catalog', None) is not None else None)
        for sid, record, _ in self.store.records_by_key(wanted):
            if self.start_noted is not None:
                for condition, rule in self.CARD_SELECTIONS.items():
                    if rule(record):
                        self.start_noted[condition].add(sid)
            if record.get('archived'):
                continue
            from . import close_task
            close_task.reconstruct_releases(self, record)
            try:
                finished = unsettled is not None and self.finished_at_start(record, unsettled)
            except Exception:
                finished = False  # a record shape the rule cannot read is reconstruction's to judge and mark
            if finished:
                self.startup['finished_skipped'] += 1
                continue
            self.startup['reconstructed'] += 1  # the record is this walk's own decoded copy: nothing else holds it
            try:
                self.reconstruct(record)
            except Exception as error:
                self.reconstruction_failed(record, error)
        for sid, error in self.store.unreadable_sessions.items():  # the undecodable records this walk read
            self.warm['uncertain'].append('cc-' + sid)
            self.supervisor.incident(None, 'reconstruction_failed', 'escalate', attention=True, sid=sid,
                key='undecodable-session-record', detail={'reason': 'session record cannot be decoded: ' + error,
                    'execution_action': 'none; bytes untouched; repair the row so a compatible host can adopt it'})
        self.antigravity.reconstruct_startup()
        self.startup['reconstruct_ms'] = round((time.monotonic() - reconstruct_at) * 1000, 3)
        self.startup['stream_ends_seeded'] = self.store.db.execute(
            'SELECT COALESCE(MAX(rowid), 0) FROM stream_ends').fetchone()[0] - stream_ends_before
        self.observations.recover_frozen_retirements()
        self.serve_parts.append(StartHeapFrozen())  # last: frozen once the start is done, in both rows modes (115)

    # @beacon[
    #   id=opc@Host.publish_start_receipt,
    #   slice_labels=opc-basic,opc-claude-restart,
    #   kind=ast,
    #   comment=Publish optional exact start identity and phase, then a flushed timestamped startup/timing line. Detached starts send stderr to service.log; diagnostic failures never fail a usable host.,
    # ]
    def publish_start_receipt(self, phase):
        """Optional receipt and flushed startup output; load keeps the receipt's exact bound instant."""
        from .host_start import write_start_receipt
        try:
            self.start_receipt = write_start_receipt(self.root, self.socket_path,
                operation_id=self.start_operation, start_token=self.start_token, phase=phase,
                account=(self.start_receipt or {}).get('account'), source=self.source)
            if phase == 'bound':
                self.startup['bound_at'] = self.start_receipt['observed_at']
            self.start_receipt_error = None
        except Exception as error:
            self.start_receipt_error = type(error).__name__
        try:
            print(f'{datetime.now().astimezone().isoformat(timespec="seconds")} Claude host: {phase}; '
                  f'pid={os.getpid()}; socket={self.socket_path}; startup={json.dumps(self.startup)}',
                  file=sys.stderr, flush=True)
        except Exception:
            pass  # startup diagnostics do not turn a usable service into a failed start

    # @beacon[
    #   id=opc@Host.finalize_start_ready,
    #   slice_labels=opc-claude-restart,opc-host-core,
    #   kind=ast,
    #   comment=After late binding, asynchronously probes ordinary health and one bounded list page and shares the operation's exact factual ready/notice finalizer; no early endpoint, whole-inventory readiness dependency, physical recovery coordinator, native launch or semantic replay.,
    # ]
    async def finalize_start_ready(self):
        """Probe the EXISTING bound endpoint, then share the coordinator's factual finalizer.

        No selection, stop, native launch or physical-driver ownership here. Readiness can
        finish after a coordinator dies; optional publication/notice errors stay independent.
        """
        from .accounts import selector_snapshot
        from .restart_state import finalize_service
        from .client import Client
        if not self.start_operation:
            return
        while True:
            try:
                probe = self.ready_probe or Client(self.socket_path).acall
                health = await probe('health')
                await probe('list', all=True, summary=True, paged=True, limit=1)
                record = self.observer_recovery.read(self.start_operation)
                if (not record or not record.get('transition') or
                        record['transition'].get('start_token') != self.start_token):
                    return
                if self.start_receipt is None:
                    self.publish_start_receipt('bound')
                if self.start_receipt is None:
                    raise RuntimeError('host start/selection binding is unconfirmed')
                self.observer_recovery.transition_update(self.start_operation, fields={
                    'candidate': {k: self.start_receipt.get(k) for k in (
                        'host_pid', 'process_witness', 'operation_id', 'start_token', 'account')}})
                finalize_service(self.store, self.start_operation, health, selector_snapshot(), witness,
                    source='host_local_endpoint_probe')
                self.publish_start_receipt('ready')
                return
            except Exception as error:
                self.start_receipt_error = type(error).__name__
                await asyncio.sleep(.25)  # no expiry/usable-startup-aborting timeout

    # @beacon[
    #   id=opc@Host.append_rows,
    #   slice_labels=opc-rows,
    #   kind=ast,
    #   comment=Atomic bounded append projection: an index range of at most 251 events admits one 250-event page, otherwise queue and wake background catch-up; a SAVEPOINT rolls failed derived work back, reloads its cache and persists unreadable while raw events commit. Inline it runs in each read's batch; file mode (line R1) only in the Projector's pass, unbound on its stand-in store, where the pass's stop cuts a long first page at an event boundary and queues the rest.,
    # ]
    def append_rows(self, sid, frames=None, stop=None):
        """Project at most one page in the append batch; queued history never delays raw evidence. ``stop`` (line R1's
        Projector only; inline never passes one) ends the page at an event boundary once its pass budget is spent,
        after at least one event; the set stays as it was (``complete``, a few events behind) and the answer is False,
        True for a finished page, so the Projector continues it."""
        if not sid:
            # A host-wide event (sid '', e.g. a quota-check deferral) has no conversation rows. A row set
            # for '' would replay EVERY session's events, since replay treats an empty sid as "all".
            return
        session = self.sessions.get(sid)
        backend = getattr(session, 'rows', None) or SqliteRows(self.store, sid)
        backend.sync()
        if backend.data['status'] == 'complete':
            # seq is global: its difference is NOT this conversation's event count.
            pending = self.store.db.execute('SELECT seq FROM events WHERE sid=? AND seq>? ORDER BY seq LIMIT ?',
                (sid, backend.data['built_through'], ROW_PAGE_EVENTS + 1)).fetchall()
            if len(pending) > ROW_PAGE_EVENTS:
                backend.data['status'] = 'queued'
                backend.save()
                self.rows_backfill_wake.set()
                return
            self.store.db.execute('SAVEPOINT rows_append')
            finished = None
            try:
                if stop is None:
                    project_through(RowsSource(self.store), sid, RowProjector(backend), frames, limit=ROW_PAGE_EVENTS)
                else:
                    finished = project_through(RowsSource(self.store), sid, RowProjector(backend), frames,
                                               limit=ROW_PAGE_EVENTS, stop=stop, ensure_progress=True)
            except Exception as error:
                try:
                    self.store.db.execute('ROLLBACK TO rows_append')
                    self.store.db.execute('RELEASE rows_append')
                    # Projection writes row tables only, never Store.dirty. Preserve the caller's pending records.
                    backend.reload()
                    backend.mark_unreadable(error)
                except Exception:
                    backend.cache_tag = object()  # Storage failure rolls the caller's whole batch back.
                    raise
            else:
                self.store.db.execute('RELEASE rows_append')
                return finished
        # An already queued/running set is owned by the worker. Its raw appends must not trigger another inventory.

    # @beacon[
    #   id=opc@Host.forget,
    #   slice_labels=opc-basic,opc-rows,opc-claude-host-sessions,opc-host-store,opc-stores,opc-neon-host,
    #   kind=ast,
    #   comment=Admit exact proved-gone Claude conversations by committing an archived tombstone stamped with the typed decider (absent: unknown), final local working_store revision/conversation_forgotten loss metadata (advancing global forgotten_through) and forget_pending before the single background deleter; admit an agy- execution whose stored card reads closed with proof (History verifies its original before it asks) by forget_neon's one transaction stamped with the same typed decider. History owns archive eligibility; this is admission rather than completion. The separate empty_sid selector queues only six derived row tables.,
    # ]
    async def forget(self, params):
        """Answer with admissions, not deletion completion; no cap on requested IDs.

        The empty-sid job is represented by '' in accepted/current, never a session
        ID, tombstone or file path. Its meta marker is committed before admission.
        An ``agy-`` id is a Neon execution (P4 rev 2.7 §6.1 N1.2): admitted when its stored card reads closed with
        proof; its original is History's to verify before it asks (S2). ``decider`` (seam 4, ``{kind, ref}``) is
        recorded unattested: the host does not prove its caller.
        """
        from .collector import validate_decider
        if set(params) == {'empty_sid'} and params['empty_sid'] is True:
            with self.store.batch():
                self.store.db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)', ('forget_empty_sid',
                    json.dumps({'status': 'started', 'at': int(self.supervisor.clock() * 1000)})))
            return {'job': self.queue_forget(''), 'accepted': [''], 'skipped': []}
        if ('execution_ids' not in params or set(params) - {'execution_ids', 'decider'}
                or not isinstance(params['execution_ids'], list)):
            raise ValueError('forget requires execution_ids (a list of exact IDs, optional decider) or empty_sid: true')
        decider = validate_decider(params.get('decider'), default_kind='unknown')
        ids = params['execution_ids']
        if not all(isinstance(eid, str) for eid in ids):
            raise ValueError('execution_ids must be a list of exact IDs')
        from .antigravity import host_id
        # validate the whole request before writing anything
        sids = ['agy-' + host_id(eid) if eid.startswith('agy-') else native_id(eid) for eid in ids]
        accepted, skipped = [], []
        job = self.forget_job
        self.forget_admitting += 1
        try:
            for sid in sids:
                if sid.startswith('agy-'):
                    reason = await self.forget_neon(sid, decider)
                    if reason:
                        skipped.append({'id': sid, 'reason': reason})
                    else:
                        job = self.queue_forget(sid)
                        accepted.append(sid)
                    await asyncio.sleep(0)
                    continue
                eid = 'cc-' + sid
                record = self.store.get('sessions', sid)
                reason = ('unknown' if record is None else 'already-archived' if record.get('archived')
                          else 'not-ended' if not owner_proved_gone(record) else None)
                if reason:
                    skipped.append({'id': eid, 'reason': reason})
                    await asyncio.sleep(0)
                    continue
                record.update(state='exited', owner='gone', archived={
                    'at': int(self.supervisor.clock() * 1000), 'key': 'claude:' + eid, 'by': 'forget',
                    'decider': decider},
                    forget_pending=True)
                with self.store.batch():
                    self.store.record_forget_tombstone(sid, record)
                    self.store.put('sessions', sid, record)
                self.changed.set()
                job = self.queue_forget(sid)
                accepted.append(eid)
                await asyncio.sleep(0)
        finally:
            self.forget_admitting -= 1
        return {'job': job, 'accepted': accepted, 'skipped': skipped}

    # @beacon[
    #   id=opc@Host.reinstate,
    #   slice_labels=opc-basic,opc-history,
    #   kind=ast,
    #   comment=Lift a completed forget tombstone or insert the original host record without state overlays, clearing any tombstone working_store metadata; preserve ids/labels/cwd and rebase only run/transcript paths, seeding raw stream ends in the same batch so reconstruction never treats restored bytes as gaps. No file writes or derived-row rebuild. An agy- id takes Neon's paged branch (reinstate_neon, P4 N1.3).,
    # ]
    def reinstate(self, params):
        """The host alone reinstates its record, after the caller has restored native files. An ``agy-`` id is Neon's
        paged restore (:meth:`reinstate_neon`, P4 rev 2.8 §6.1 N1.3)."""
        eid = params.get('execution_id')
        if isinstance(eid, str) and eid.startswith('agy-'):
            return self.reinstate_neon(params)
        if set(params) != {'execution_id', 'record', 'transcript_path'}:
            raise ValueError('reinstate requires exactly execution_id, record and transcript_path')
        record, transcript = params['record'], params['transcript_path']
        try:
            sid = native_id(params['execution_id'])
        except (ValueError, AttributeError, TypeError):
            raise ValueError('reinstate requires an exact execution ID') from None
        if not isinstance(record, dict) or record.get('native_uuid') != sid or record.get('execution_id') != 'cc-' + sid:
            raise ValueError('reinstate record identity must match execution_id')
        if transcript is not None and (not isinstance(transcript, str) or not Path(transcript).is_absolute()):
            raise ValueError('transcript_path must be an absolute path or null')
        stored = self.store.get('sessions', sid)
        if stored and stored.get('archived') and stored.get('forget_pending'):
            raise ValueError("forget is still removing this conversation's files; restore again when it is done")
        if stored and not stored.get('archived'):
            return {'reinstated': False, 'from': 'live', 'run_dir': stored.get('run_dir'),
                    'native_transcript_path_expected': stored.get('native_transcript_path_expected')}
        if sid in self.sessions:
            raise ValueError('a live process still holds this execution ID')
        base = dict(stored) if stored is not None else {k: v for k, v in record.items() if k not in STATE_OVERLAY_KEYS}
        base.pop('archived', None)
        base.pop('forget_pending', None)
        base.pop('working_store', None)
        base.update(state='exited', owner='gone')
        if base.get('run_dir'):
            base['run_dir'] = str(self.root / sid / Path(base['run_dir']).name)
        if transcript is not None:
            base['native_transcript_path_expected'] = transcript
        if not (self.root / sid).is_dir(): base['session_directory_missing'] = True  # line E ([ap:BQKQDF] 90(2)): no start stats a settled record's folder  # noqa: E501,E701
        with self.store.batch():
            self.store.put('sessions', sid, base)
            for stream in ('stdout', 'stderr', 'stdin'):
                path = self.store.path(sid, base['generation'], stream)
                size = path.stat().st_size if path.exists() else 0
                self.store.db.execute('INSERT OR REPLACE INTO stream_ends(sid,generation,stream,end) VALUES (?,?,?,?)',
                                      (sid, base['generation'], stream, size))
        return {'reinstated': True, 'from': 'tombstone' if stored is not None else 'record',
                'run_dir': base.get('run_dir'), 'native_transcript_path_expected': base.get('native_transcript_path_expected')}

    @staticmethod
    def _neon_restore_rows(part, rows):
        """A restore page's rows checked and encoded for ``Store.agy_reinstate_page`` (P1 §5.3's shapes, ``body`` a
        decoded JSON value), with each row's place in the original's order: ``(kind, record_key)`` or ``seq``. A page
        is at most 200 rows and 1 MiB (a single larger row is a page by itself). Raises before any write."""
        if not isinstance(rows, list):
            raise ValueError('rows is a list')
        if len(rows) > agy_reads.LIST_LIMIT:
            raise coded(ValueError(f'a restore page holds at most {agy_reads.LIST_LIMIT} rows: page it'), LIMIT_TOO_LARGE)
        shape = {'kind', 'record_key', 'body'} if part == 'records' else {'seq', 'generation', 'time', 'kind', 'body'}
        encoded, places, size = [], [], 0
        for row in rows:
            if not isinstance(row, dict) or set(row) != shape:
                raise ValueError(f'a {part} row is exactly {{{", ".join(sorted(shape))}}} (P1 §5.3)')
            text = json.dumps(row['body'], ensure_ascii=False)
            size += len(json.dumps(row, ensure_ascii=False, separators=(',', ':')).encode('utf-8')) + 1
            if part == 'records':
                kind, key = row['kind'], row['record_key']
                if kind not in AGY_KINDS or not isinstance(key, str):
                    raise ValueError('a records row names an Antigravity record kind and a string record_key')
                if kind == 'execution' and key == '':
                    raise ValueError('the execution row is the commit\'s, never a page\'s')
                encoded.append((kind, key, text))
                places.append((kind, key))
            else:
                seq, generation, at, kind = row['seq'], row['generation'], row['time'], row['kind']
                if (type(seq) is not int or seq < 1 or type(generation) is not int
                        or type(at) not in (int, float) or not isinstance(kind, str)):
                    raise ValueError('an events row is {seq: int, generation: int, time: number, kind: str, body}')
                encoded.append((generation, at, kind, text))
                places.append(seq)
        if len(rows) > 1 and size > 1 << 20:
            raise coded(ValueError('a restore page holds at most 1 MiB of rows: page it'), LIMIT_TOO_LARGE)
        if any(later <= earlier for earlier, later in zip(places, places[1:])):
            raise ValueError(f'a {part} page is in the original\'s order, each row after the one before')
        return encoded, places

    # @beacon[
    #   id=opc-neon-host@Host.reinstate_neon,
    #   slice_labels=opc-neon-host,opc-history,opc-host-store,opc-stores,
    #   kind=ast,
    #   comment=Host side of a paged Neon restore: accepts {execution_id, part: records|events, rows} pages (at most 200 rows and 1 MiB, original order) each in one transaction under the tombstone (the first marking forgotten.reinstating), then {execution_id, commit: {record}} restores the execution row, clears forgotten, and re-marks card and event order owed. Answers live for non-forgotten executions and refuses pending forgets; interrupted or mismatched half-restores hand off to the forget deleter.,
    # ]
    def reinstate_neon(self, params):
        """The host's side of a Neon restore (P4 rev 2.8 §6.1 N1.3; the index's seam 7 ``[binding]``), in pages:

        * ``{"execution_id": "agy-‹uuid›", "part": "records" | "events", "rows": [...]}``, History sending the
          original's rows in ``export_original``'s own pages and order (records, then events), every kind but the
          execution row. Each page is one transaction under the tombstone; the first marks ``forgotten.reinstating``.
          Events take new numbers at the end of the global sequence, in their ``seq`` order (``seq`` orders events
          only). It answers the running totals of this restore, which a caller can compare with what it sent.
        * ``{"execution_id", "commit": {"record": ‹the execution row's body›}}``: one small transaction puts the row back
          without ``forgotten`` and sets ``agy_backfill`` to ``card = 0, ordered = 0, forgotten = 0``, so P1's
          publisher and backfill rebuild what is derived. Answers ``{reinstated: true, from: 'tombstone', run_dir,
          native_session_id}``.

        An execution that is not forgotten answers ``{reinstated: false, from: 'live'}``; a forget still ``pending`` is
        refused. Where the restore stands lives in this process (``neon_reinstates``) beside the durable mark: a page
        that does not continue it (a new restore, or a page sent again), or a page or commit that meets the mark with
        nothing in this process (a host start came between), hands the half restore to the forget's deleter, which
        removes its rows in batches and clears the mark, and is refused: the restore starts again from its first page.
        A commit with no mark is refused the same way. No file is read or written here."""
        from .antigravity import host_id
        sid = host_id(params.get('execution_id'))
        if set(params) == {'execution_id', 'part', 'rows'} and params['part'] in ('records', 'events'):
            part, commit = params['part'], None
            rows, places = self._neon_restore_rows(part, params['rows'])
        elif (set(params) == {'execution_id', 'commit'} and isinstance(params['commit'], dict)
              and set(params['commit']) == {'record'} and isinstance(params['commit']['record'], dict)):
            part, commit = None, params['commit']['record']
            if commit.get('host_uuid') != sid or commit.get('execution_id') != 'agy-' + sid:
                raise ValueError('the commit record\'s identity must match execution_id')
        else:
            raise ValueError('Neon reinstate takes pages {execution_id, part: records|events, rows}, then '
                             '{execution_id, commit: {record}} (P4 N1.3); never one packet')
        store = self.store
        record = store.agy_get('execution', sid)
        if record is None:
            raise coded(ValueError(f'agy-{sid}: this host holds no record or tombstone to reinstate'),
                        EXECUTION_NOT_FOUND)
        forgotten = record.get('forgotten')
        if not forgotten:
            self.neon_reinstates.pop(sid, None)
            return {'reinstated': False, 'from': 'live', 'run_dir': record.get('run_dir'),
                    'native_session_id': record.get('native_session_id')}
        if forgotten.get('pending'):
            raise ValueError("forget is still removing this conversation's rows and run folder; restore again when "
                             'it is done')
        marked = forgotten.get('reinstating') is not None
        state = self.neon_reinstates.get(sid)
        if marked and (state is None or (part is not None and not self._neon_restore_continues(state, part, places))):
            self.neon_reinstates.pop(sid, None)
            self.queue_forget('agy-' + sid)  # the forget's deleter: the half restore's rows in batches, then the mark
            raise ValueError(f'agy-{sid}: a restore stopped before its commit; its restored rows are being removed; '
                             'restore again from the first page')
        if commit is not None:
            if not marked:
                raise ValueError(f'agy-{sid}: no restore is in progress; send the original\'s pages first, then the '
                                 'commit (an original with no other row sends one empty page)')
            restored = {key: value for key, value in commit.items() if key != 'forgotten'}
            store.agy_reinstate_commit(sid, restored)  # its agy_put wakes the card publisher
            self.neon_reinstates.pop(sid, None)
            order = getattr(self.antigravity, 'order', None)
            if order is not None:  # a plan that met the tombstone parked it; the restored execution is owed its order
                order.skip.discard(sid)
                order.retry.pop(sid, None)
            self.antigravity.card_retry.pop(sid, None)
            self.changed.set()
            return {'reinstated': True, 'from': 'tombstone', 'run_dir': restored.get('run_dir'),
                    'native_session_id': restored.get('native_session_id')}
        tombstone = None
        if not marked:
            tombstone = {**record, 'forgotten': {**forgotten, 'reinstating': {'at': self.supervisor.clock()}}}
            state = {'part': 'records', 'after': None, 'records': 0, 'events': 0}
        store.agy_reinstate_page(sid, part, rows, tombstone)
        if tombstone is not None:
            self.antigravity.cards_woken.discard(sid)  # its tombstone card was published in the page's transaction
        if part != state['part']:
            state = {**state, 'part': part, 'after': None}
        state = {**state, part: state[part] + len(rows), 'after': places[-1] if places else state['after']}
        self.neon_reinstates[sid] = state
        return {'reinstated': False, 'reinstating': True, 'from': 'tombstone', 'part': part, 'rows': len(rows),
                'restored': {'records': state['records'], 'events': state['events']}}

    @staticmethod
    def _neon_restore_continues(state, part, places):
        """Whether a page continues the restore in progress, in the original's order: records pages, then events
        pages, each row after the last one restored. An empty page continues its part."""
        if state['part'] == 'events' and part == 'records':
            return False
        if part != state['part'] or not places or state['after'] is None:
            return True
        return places[0] > state['after']

    @staticmethod
    def _forget_label(sid):
        """The queue entry's public id: '' (the junk job), an exact ``agy-`` execution id, or ``cc-`` + a Claude sid."""
        return sid if not sid or sid.startswith('agy-') else 'cc-' + sid

    # @beacon[
    #   id=opc-neon-host@Host.forget_neon,
    #   slice_labels=opc-neon-host,opc-host-store,opc-stores,
    #   kind=ast,
    #   comment=Admit one Neon execution forget: refuses unknown, already-forgotten, and not-ended executions (stored card/1 must read closed with proof); under the host launch lock and session command lock it re-reads the record and commits the tombstone (forgotten {at, decider, pending: true}), a new card version, cleared event order, and agy_backfill.forgotten in one transaction. History verifies the original before calling.,
    # ]
    async def forget_neon(self, eid, decider):
        """Admit one ``agy-`` execution (P4 rev 2.7 §6.1 N1.2), or answer why not: ``unknown``, ``already-forgotten``
        or ``not-ended`` (its card does not read closed with proof). Admission is the one transaction of
        ``Store.agy_forget_admit``; the deleter removes everything else later."""
        from .antigravity import host_id
        sid, store = host_id(eid), self.store

        def refusal():
            record = store.agy_get('execution', sid)
            if record is None:
                return 'unknown', None
            if record.get('forgotten'):
                return 'already-forgotten', None
            if not agy_reads.closed_with_proof(store.db, sid):
                return 'not-ended', None
            return None, record

        reason, _ = refusal()
        if reason:
            return reason
        runtime = self.antigravity
        async with self.launch_lock:  # no launch, resume or load of this execution meanwhile
            session = runtime.sessions.get(sid)
            async with (session.command_lock if session is not None else contextlib.nullcontext()):
                reason, record = refusal()  # read again under the locks
                if reason:
                    return reason
                record['forgotten'] = {'at': self.supervisor.clock(), 'decider': decider, 'pending': True}
                with store.deferred():
                    store.agy_forget_admit(sid, record)
                if session is not None:
                    session.record = record  # a stale copy saved later must not lift the tombstone
                    runtime.sessions.pop(sid, None)
        runtime.cards_woken.discard(sid)
        runtime.card_retry.pop(sid, None)
        self.changed.set()
        return None

    def queue_forget(self, sid):
        """One worker, with further calls joining its queue; tombstones are its durable work list."""
        if self.forget_task is None or self.forget_task.done():
            self.forget_job = 'forget-' + uuid.uuid4().hex
            self.forget_rows_deleted = self.forget_done = self.forget_batches = 0
            self.forget_failed = []
            self.forget_max_transaction_ms = 0
            self.forget_status = 'running'
            self.forget_task = asyncio.create_task(self.run_forgets())
        if sid not in self.forget_queue and self.forget_current != self._forget_label(sid):
            self.forget_queue.append(sid)
        return self.forget_job

    def forget_health(self):
        """Progress is already in memory; health never counts the rows being deleted."""
        return {'status': self.forget_status, 'queued': len(self.forget_queue), 'current': self.forget_current,
                'rows_deleted': self.forget_rows_deleted, 'done': self.forget_done,
                'failed': [dict(item) for item in self.forget_failed]}

    # @beacon[
    #   id=opc-neon-host@Host.remove_neon_files,
    #   slice_labels=opc-neon-host,opc-stores,
    #   kind=ast,
    #   comment=Executor-only file step of a Neon forget: deletes the execution's run folder claude-headless/antigravity/<host_uuid>/ and nothing else. Leaves ~/.gemini untouched (native .db, -wal, -shm, brain/<id>/, and shared summaries); an already-absent folder succeeds so crash retries complete.,
    # ]
    def remove_neon_files(self, host_uuid):
        """Run only in the executor (P4 rev 2.8 §6.1 N1.2): the execution's run folder, nothing else. The native
        conversation under ``~/.gemini`` (its ``.db`` with ``-wal``/``-shm``, ``brain/‹id›/`` and Antigravity's shared
        files) is never touched here: that deletion is N1.4, not cleared ([ap:CV9J3O]), so those files, present or
        missing, are neither removed nor a failure. A missing folder is already gone. Answers the paths it removed;
        raises when the folder is still there."""
        path = self.root / 'antigravity' / host_uuid
        removed = []
        try:
            if path.is_symlink() or not path.is_dir():
                path.unlink()
            else:
                shutil.rmtree(path)
            removed.append(str(path))
        except FileNotFoundError:
            pass  # already gone: a restart after removing it
        if path.exists() or path.is_symlink():
            raise RuntimeError('forget could not remove: ' + str(path))
        return removed

    # @beacon[
    #   id=opc-neon-host@Host.run_neon_forget,
    #   slice_labels=opc-neon-host,opc-host-store,opc-stores,
    #   kind=ast,
    #   comment=Background deleter's Neon branch: deletes non-execution agy_records and agy_events in measured Store.forget_batch slices, removes the execution run folder off-loop via remove_neon_files (leaving ~/.gemini untouched), then clears forgotten.pending via Store.agy_forget_finish and republishes the tombstone card (keeping the native conversation id). Also cleans up interrupted forgotten.reinstating half-restores without touching files.,
    # ]
    async def run_neon_forget(self, host_uuid):
        """One admitted Neon forget, resumable from its tombstone at any point (P4 rev 2.8 §6.1 N1.2). ``pending`` stays
        until the rows and the run folder are gone. The native conversation is not this forget's: its files stay in
        Antigravity's store (N1.4, not cleared), and the tombstone keeps its recorded id (``native.conversation``).
        A tombstone marked ``reinstating`` without its commit (N1.3) loses the half restore's rows and then the mark. A
        restore in progress is never queued here: only a page that dropped it, or a start, queues a marked tombstone,
        and no page or commit is admitted while the mark stands without its restore in this process."""
        store = self.store
        limit = 2000
        for table in NEON_FORGET_TABLES:
            while True:
                deleted, elapsed = store.forget_batch(table, host_uuid, limit)
                self.forget_rows_deleted += deleted
                self.forget_batches += 1
                self.forget_max_transaction_ms = max(self.forget_max_transaction_ms, elapsed)
                limit = min(2000, max(1, int(limit * min(2, 3 / max(elapsed, .01)))))
                for _ in range(8):
                    await asyncio.sleep(0)
                if not deleted:
                    break
        record = store.agy_get('execution', host_uuid)
        forgotten = (record or {}).get('forgotten') or {}
        if not forgotten.get('pending'):
            if 'reinstating' in forgotten:  # N1.3: the half restore's rows are gone; the restore can start again
                record['forgotten'] = {key: value for key, value in forgotten.items() if key != 'reinstating'}
                while not store.agy_forget_finish(host_uuid, record):
                    await asyncio.sleep(0)
                self.changed.set()
            return
        conversation = record.get('native_session_id')
        await asyncio.get_running_loop().run_in_executor(None, self.remove_neon_files, host_uuid)
        record = store.agy_get('execution', host_uuid)
        record['forgotten'] = {**{k: v for k, v in record['forgotten'].items() if k != 'pending'},
                               'native': {'conversation': conversation}}
        while not store.agy_forget_finish(host_uuid, record):
            await asyncio.sleep(0)
        self.changed.set()

    # @beacon[
    #   id=opc@Host.remove_forget_files,
    #   slice_labels=opc-claude-host-sessions,opc-stores,
    #   kind=ast,
    #   comment=Executor-only file removal step of a Claude forget: deletes the forgotten conversation's run folder, native transcript, and native subagent transcripts after History verified the full original.,
    # ]
    def remove_forget_files(self, record):
        """Run only in the executor: the complete run folder, transcript and native subagents."""
        sid = record['native_uuid']
        paths = [self.root / sid]
        if record.get('native_transcript_path_expected'):
            transcript = Path(record['native_transcript_path_expected'])
            paths.extend((transcript, transcript.parent / sid))
        for path in paths:
            try:
                if path.is_symlink() or not path.is_dir():
                    path.unlink()
                else:
                    shutil.rmtree(path)
            except FileNotFoundError:
                pass  # already gone is success, including a restart after removing just some paths

    # @beacon[
    #   id=opc@Host.run_forgets,
    #   slice_labels=opc-basic,opc-rows,opc-claude-host-sessions,opc-host-store,
    #   kind=ast,
    #   comment=The single background forget worker: confirms file-mode Projector deletion first, then deletes FORGET_TABLES (16 per-session tables including working_store) in measured exact-sid Store.batch slices of at most 2000 rows with a 3 ms adaptive transaction target and eight zero-delay loop turns so socket I/O progresses, removes files in an executor and clears forget_pending; empty_sid removes only the six row tables and finishes its meta marker. Failures keep the durable pending marker for restart.,
    # ]
    async def run_forgets(self):
        """No transaction crosses a yield; both session and junk markers survive cancellation.

        Session deletion follows FORGET_TABLES, including task-input pointers and their coverage.
        Several zero-delay turns let a pending socket request traverse accept/read/
        dispatch/write without waiting behind several deletion slices. This is
        cooperative I/O priority, not a timer, rate limit or cooling-off delay.
        """
        try:
            while self.forget_queue or self.forget_admitting:
                if not self.forget_queue:
                    await asyncio.sleep(0)
                    continue
                sid = self.forget_queue.popleft()
                self.forget_current = self._forget_label(sid)
                try:
                    if sid.startswith('agy-'):
                        await self.run_neon_forget(sid[4:])  # P4 N1.2: a Neon execution's own deleter
                        self.forget_done += 1
                        continue
                    if sid and self.projector is not None:
                        await self.projector.forget(sid)  # line R1 (R1.6): the rows file's set first, confirmed
                    limit = 2000
                    # N2 piece 2: the session's observations (sid '', found by owner) go with it.
                    owned = ('observations',) if sid and self.store.observations_indexed else ()
                    for table in ((*FORGET_TABLES, *owned) if sid else JUNK_TABLES):
                        owner = 'cc-' + sid if table == 'observations' else sid
                        while True:
                            deleted, elapsed = self.store.forget_batch(table, owner, limit)
                            self.forget_rows_deleted += deleted
                            self.forget_batches += 1
                            self.forget_max_transaction_ms = max(self.forget_max_transaction_ms, elapsed)
                            limit = min(2000, max(1, int(limit * min(2, 3 / max(elapsed, .01)))))
                            for _ in range(8):
                                await asyncio.sleep(0)
                            if not deleted:
                                break
                    if sid:
                        record = self.store.get('sessions', sid)
                        await asyncio.get_running_loop().run_in_executor(None, self.remove_forget_files, record)
                        record = self.store.get('sessions', sid)
                        with self.store.batch():
                            record.pop('forget_pending', None)
                            self.store.put('sessions', sid, record)
                    else:
                        with self.store.batch():
                            self.store.db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)', ('forget_empty_sid',
                                json.dumps({'status': 'complete', 'at': int(self.supervisor.clock() * 1000)})))
                    self.forget_done += 1
                except Exception as error:
                    self.forget_failed.append({'id': self.forget_current, 'error': type(error).__name__})
                finally:
                    self.forget_current = None
                await asyncio.sleep(0)
            self.forget_status = 'failed' if self.forget_failed else 'complete'
        except asyncio.CancelledError:
            self.forget_status = 'interrupted'
            raise

    def _forget_active_for(self, sid):
        if sid in self.forget_queue or self.forget_current == 'cc-' + sid:
            return True
        return self.store._tombstone_working_store(sid) is not None

    def _delete_legacy_set_slice(self, sid, *, limit=500):
        """Delete obsolete legacy tables for sid in host.sqlite3, marking legacy_deleting first and deleting row_sets last."""
        if self._forget_active_for(sid):
            return False, 0
        row = self.store.db.execute('SELECT body FROM row_sets WHERE sid=?', (sid,)).fetchone()
        if row is None:
            return True, 0
        removed = 0
        done = False
        with self.store.batch(defer_sync=True):
            try:
                state = json.loads(row[0])
            except ValueError:
                state = {}
            if isinstance(state, dict) and not state.get('legacy_deleting'):
                state['legacy_deleting'] = True
                self.store.db.execute('INSERT OR REPLACE INTO row_sets VALUES (?,?)',
                                      (sid, json.dumps(state, ensure_ascii=False, separators=(',', ':'))))
            budget = max(1, int(limit))
            for tbl in LEGACY_CHILD_TABLES:
                if budget <= 0:
                    break
                n = self.store.db.execute(
                    f'DELETE FROM {tbl} WHERE rowid IN (SELECT rowid FROM {tbl} WHERE sid=? LIMIT ?)',
                    (sid, budget)).rowcount
                removed += n
                budget -= n
            left = any(self.store.db.execute(f'SELECT 1 FROM {tbl} WHERE sid=? LIMIT 1', (sid,)).fetchone()
                       is not None for tbl in LEGACY_CHILD_TABLES)
            if not left:
                self.store.db.execute('DELETE FROM row_sets WHERE sid=?', (sid,))
                removed += 1
                done = True
                ws = self.store._working_store_row(sid)
                c = ws.setdefault('counters', {})
                c['legacy_deleted'] = int(c.get('legacy_deleted', 0)) + 1
                ws.setdefault('continuations', {})['legacy'] = None
                self.store.db.execute('INSERT OR REPLACE INTO working_store VALUES (?,?)',
                                      (sid, json.dumps(ws, ensure_ascii=False, separators=(',', ':'))))
                g = self.store._global_working_store()
                gc_ = g.setdefault('counters', {})
                gc_['legacy_deleted'] = int(gc_.get('legacy_deleted', 0)) + 1
                self.store._save_global_working_store(g)
        return done, removed

    def _inline_working_store_candidates(self, after=None, limit=ROW_PAGE_EVENTS, *, deadline=None):
        """Scan host.sqlite3's own row_sets/rows in bounded (sid, changed, ordinal, origin) slices for inline maintenance."""
        limit = min(max(int(limit), 1), ROW_PAGE_EVENTS)
        inspect_budget = limit
        after_key = _parse_candidate_after(after)
        if deadline is None:
            deadline = self.monotonic() + (ROW_SLICE_MS / 1000.0)
        prev_floor_scan = self._ws_floor_scan
        self._ws_floor_scan = None
        self._ws_inline_pre_first = None
        identity = self.store.identity
        store_epoch = self.store._store_epoch()
        candidates, candidate_keys = [], []
        last_key = list(after_key) if after_key is not None else None
        pre_first_key = None
        has_more = False
        stopped = False
        inspected = 0
        stream_floors = {}
        diag_cache = {}

        def has_scope_diagnostic(sid, scope, lo_seq, hi_seq):
            dkey = (sid, scope)
            seqs = diag_cache.get(dkey)
            if seqs is None:
                parsed = []
                unparseable = False
                for (dbody,) in self.store.db.execute(
                        'SELECT body FROM row_diagnostics WHERE sid=? AND scope=?', (sid, scope)):
                    try:
                        cur = json.loads(dbody).get('cursor')
                        if isinstance(cur, str) and ':' in cur:
                            parsed.append(int(cur.rsplit(':', 1)[1]))
                    except (ValueError, TypeError):
                        unparseable = True
                        break
                seqs = True if unparseable else tuple(sorted(parsed))
                diag_cache[dkey] = seqs
            if seqs is True:
                return True
            if not seqs:
                return False
            pos = bisect_left(seqs, lo_seq)
            return pos < len(seqs) and seqs[pos] <= hi_seq

        def fetch_sets(cursor, inclusive, count):
            op_sql = '>=' if inclusive else '>'
            fetched = self.store.db.execute(
                f"SELECT sid, body FROM row_sets WHERE sid!='' AND sid{op_sql}? ORDER BY sid LIMIT ?",
                (cursor, count + 1)).fetchall()
            return fetched[:count], len(fetched) > count

        def note_skipped(key_list):
            nonlocal last_key, pre_first_key
            last_key = key_list
            if not candidates:
                pre_first_key = key_list

        if after_key is None:
            set_cursor, set_inclusive = '', True
        elif _is_end_of_sid_key(after_key):
            set_cursor, set_inclusive = after_key[0], False
        else:
            set_cursor, set_inclusive = after_key[0], True

        while not stopped:
            remaining = inspect_budget - inspected
            if remaining <= 0 or len(candidates) >= limit:
                has_more = True
                stopped = True
                break
            batch_want = min(remaining, _CANDIDATE_SET_BATCH)
            set_rows, more_sets_after_batch = fetch_sets(set_cursor, set_inclusive, batch_want)
            if not set_rows:
                break
            for idx_set, (sid, sbody) in enumerate(set_rows):
                more_sets_after_this = (idx_set + 1 < len(set_rows)) or more_sets_after_batch
                if len(candidates) >= limit or inspected >= inspect_budget:
                    has_more = True
                    stopped = True
                    break
                if inspected > 0 and self.monotonic() >= deadline:
                    has_more = True
                    stopped = True
                    break
                if self._forget_active_for(sid):
                    inspected += 1
                    if more_sets_after_this:
                        note_skipped([sid, _CANDIDATE_END_OF_SID, _CANDIDATE_END_OF_SID, ''])
                    continue
                try:
                    state = json.loads(sbody)
                except ValueError:
                    inspected += 1
                    if more_sets_after_this:
                        note_skipped([sid, _CANDIDATE_END_OF_SID, _CANDIDATE_END_OF_SID, ''])
                    continue
                if not isinstance(state, dict) or state.get('legacy_deleting') or state.get('status') == 'unreadable':
                    inspected += 1
                    if more_sets_after_this:
                        note_skipped([sid, _CANDIDATE_END_OF_SID, _CANDIDATE_END_OF_SID, ''])
                    continue
                state = dict(state)
                state.setdefault('source_complete', SqliteRows.source_complete_for(self.store.db, sid, state))
                if state['source_complete'] is not True:
                    inspected += 1
                    if more_sets_after_this:
                        note_skipped([sid, _CANDIDATE_END_OF_SID, _CANDIDATE_END_OF_SID, ''])
                    continue
                ws = self.store._working_store_row(sid)
                retired_through, retired_origins = _retired_lookup(ws)
                open_origins, min_pending = _seed_min_pending(state, ws)
                row_epoch = str(state.get('epoch') or '')
                if after_key is None or sid > after_key[0] or (sid == after_key[0] and after_key[1] < 0):
                    tracking_floor = True
                elif (prev_floor_scan is not None
                      and prev_floor_scan[0] == sid
                      and prev_floor_scan[1] == row_epoch
                      and prev_floor_scan[2] == after_key):
                    tracking_floor = True
                    if prev_floor_scan[3] is not None:
                        min_pending = prev_floor_scan[3] if min_pending is None else min(min_pending, prev_floor_scan[3])
                else:
                    tracking_floor = False
                row_budget = inspect_budget - inspected
                if row_budget <= 0:
                    has_more = True
                    stopped = True
                    break
                if after_key is not None and sid == after_key[0]:
                    rows_raw = self.store.db.execute(
                        "SELECT changed, ordinal, origin, body FROM rows "
                        "WHERE sid=? AND kind='assistant' AND (changed, ordinal, origin) > (?, ?, ?) "
                        'ORDER BY changed, ordinal, origin LIMIT ?',
                        (sid, after_key[1], after_key[2], after_key[3], row_budget + 1)).fetchall()
                else:
                    rows_raw = self.store.db.execute(
                        "SELECT changed, ordinal, origin, body FROM rows "
                        "WHERE sid=? AND kind='assistant' ORDER BY changed, ordinal, origin LIMIT ?",
                        (sid, row_budget + 1)).fetchall()
                more_rows_in_sid = len(rows_raw) > row_budget
                rows_slice = rows_raw[:row_budget]
                if not rows_slice:
                    inspected += 1
                    if tracking_floor and state.get('status') == 'complete':
                        floor = _floor_compactable(ws, min_pending)
                        if floor is not None:
                            stream_floors[sid] = floor
                    if more_sets_after_this:
                        note_skipped([sid, _CANDIDATE_END_OF_SID, _CANDIDATE_END_OF_SID, ''])
                    continue
                for changed, ordinal, origin, rbody in rows_slice:
                    if len(candidates) >= limit or inspected >= inspect_budget:
                        has_more = True
                        stopped = True
                        break
                    if inspected > 0 and self.monotonic() >= deadline:
                        has_more = True
                        stopped = True
                        break
                    item_key = [sid, int(changed), int(ordinal), str(origin)]
                    inspected += 1
                    origin_seq = _origin_seq(str(origin))
                    if (origin_seq is not None and origin_seq > 0
                            and (origin_seq <= retired_through or origin_seq in retired_origins)):
                        note_skipped(item_key)
                        continue
                    try:
                        raw_row = json.loads(rbody)
                    except ValueError:
                        if tracking_floor:
                            pin = origin_seq if origin_seq is not None else 0
                            min_pending = pin if min_pending is None else min(min_pending, pin)
                        note_skipped(item_key)
                        continue
                    if tracking_floor and _row_pins_floor(raw_row, origin, open_origins):
                        pin = origin_seq if origin_seq is not None else 0
                        min_pending = pin if min_pending is None else min(min_pending, pin)
                    plan = retirement_plan(raw_row, state,
                                           {'store': identity, 'store_epoch': store_epoch, 'sid': sid})
                    if plan is None:
                        note_skipped(item_key)
                        continue
                    if origin_seq is None:
                        origin_seq = _origin_seq(str(origin))
                    if _stream_limited(ws, str(origin), plan['row_epoch'], plan['scan_bound']):
                        note_skipped(item_key)
                        continue
                    if has_scope_diagnostic(sid, plan['scope'], origin_seq, plan['scan_bound']):
                        note_skipped(item_key)
                        continue
                    if not candidates:
                        self._ws_inline_pre_first = pre_first_key
                    candidates.append(plan)
                    candidate_keys.append([int(changed), int(ordinal)])
                    last_key = item_key
                if stopped:
                    if (tracking_floor and last_key is not None
                            and last_key[0] == sid
                            and last_key[1] < _CANDIDATE_END_OF_SID):
                        self._ws_floor_scan = (sid, row_epoch, tuple(last_key), min_pending)
                    break
                if more_rows_in_sid:
                    has_more = True
                    stopped = True
                    if (tracking_floor and last_key is not None
                            and last_key[0] == sid
                            and last_key[1] < _CANDIDATE_END_OF_SID):
                        self._ws_floor_scan = (sid, row_epoch, tuple(last_key), min_pending)
                    break
                if tracking_floor and state.get('status') == 'complete':
                    floor = _floor_compactable(ws, min_pending)
                    if floor is not None:
                        stream_floors[sid] = floor
                if more_sets_after_this:
                    note_skipped([sid, _CANDIDATE_END_OF_SID, _CANDIDATE_END_OF_SID, ''])
            if not stopped:
                if not more_sets_after_batch:
                    break
                set_cursor = set_rows[-1][0]
                set_inclusive = False
        return candidates, candidate_keys, (last_key if has_more else None), has_more, stream_floors

    # @beacon[
    #   id=opc@Host.maintain_working_store,
    #   slice_labels=opc-rows,opc-host-store,opc-stores,
    #   kind=ast,
    #   comment=Bounded core working-store maintenance on the event loop (250-entry / 20 ms cooperative slice budget, deferred durability under group sync, yielding to live I/O): retires closed-stream and legacy Claude row sets, honors forget precedence, runs closure_slice (pruning closed-generation Neon hook, hook_sha, delivered batch, and responded control rows with retired coverage), runs maintain_once_slices (duplicate observation_inventoried cleanup, forgotten sessions' observations, and 30-day finished observer_recoveries), and executes write-quiet idle, adaptive time-budgeted incremental page reclamation (<= 5 ms target, slow-seek cooldown) under Syncer checkpoint ownership.,
    # ]
    async def maintain_working_store(self, *, limit=ROW_PAGE_EVENTS):
        """One bounded cooperative maintenance pass on the core event loop; never blocks startup or live I/O."""
        if self.stopping or self._ws_running:
            return {'status': 'skipped', 'reason': 'stopping_or_running'}
        self._ws_running = True
        deadline = self.monotonic() + (ROW_SLICE_MS / 1000.0)
        summary = {'events_removed': 0, 'legacy_deleted': 0, 'parts_removed': 0, 'parts_rewritten': 0,
                   'duplicates_removed': 0, 'observations_removed': 0, 'recoveries_removed': 0,
                   'closure_removed': 0, 'reclaimed_pages': 0, 'errors': []}

        def apply_stream_floors(floors):
            if not floors:
                return
            with self.store.batch(defer_sync=True):
                for fsid, floor in floors.items():
                    if self._forget_active_for(fsid):
                        continue
                    ws = self.store._working_store_row(fsid)
                    if _compact_stream_retired(ws, floor):
                        self.store.db.execute('INSERT OR REPLACE INTO working_store VALUES (?,?)',
                                              (fsid, json.dumps(ws, ensure_ascii=False, separators=(',', ':'))))

        def run_inline_parts_slice(p_sid, p_origin, after_part):
            with self.store.batch(defer_sync=True):
                pres = SqliteRows(self.store, p_sid).collect_parts(p_origin, after=after_part, limit=limit)
                if pres['deleted'] or pres['rewritten']:
                    ws = self.store._working_store_row(p_sid)
                    c = ws.setdefault('counters', {})
                    c['parts_removed'] = int(c.get('parts_removed', 0)) + pres['deleted']
                    c['parts_rewritten'] = int(c.get('parts_rewritten', 0)) + pres['rewritten']
                    self.store.db.execute('INSERT OR REPLACE INTO working_store VALUES (?,?)',
                                          (p_sid, json.dumps(ws, ensure_ascii=False, separators=(',', ':'))))
                    g = self.store._global_working_store()
                    gc_ = g.setdefault('counters', {})
                    gc_['parts_removed'] = int(gc_.get('parts_removed', 0)) + pres['deleted']
                    gc_['parts_rewritten'] = int(gc_.get('parts_rewritten', 0)) + pres['rewritten']
                    self.store._save_global_working_store(g)
            return pres

        try:
            if self.projector is not None:
                if self.projector.state != 'serving':
                    return {**summary, 'status': 'deferred', 'reason': 'projector_not_serving'}
                page = await self.projector.working_store_candidates(after=self._ws_after, limit=limit)
                deadline = self.monotonic() + (ROW_SLICE_MS / 1000.0)
                if page.get('errors'):
                    summary['errors'].extend(page['errors'])
                    with self.store.batch(defer_sync=True):
                        g = self.store._global_working_store()
                        lims = g.setdefault('limitations', {})
                        for err in page['errors']:
                            lims[err.get('code', 'link_error')] = err
                        self.store._save_global_working_store(g)
                apply_stream_floors(page.get('stream_floors'))
                legacy_items = list(page.get('legacy_ready') or ())
                cand_items = list(page.get('candidates') or ())
                cand_keys = page.get('candidate_keys')
                have_keys = isinstance(cand_keys, list) and len(cand_keys) == len(cand_items)
                work_items = []
                if have_keys:
                    for proof in legacy_items:
                        psid = str(proof.get('sid') or '')
                        work_items.append(('legacy', [psid, -1, -1, ''], proof))
                    for cand, ck in zip(cand_items, cand_keys):
                        work_items.append(('candidate', [str(cand.get('sid') or ''), int(ck[0]), int(ck[1]),
                                                         str(cand.get('origin') or '')], cand))
                    work_items.sort(key=lambda item: (item[1][0], item[1][1], item[1][2], item[1][3]))
                else:
                    for proof in legacy_items:
                        work_items.append(('legacy', None, proof))
                    for cand in cand_items:
                        work_items.append(('candidate', None, cand))
                fenced = False
                advance_to = self._ws_after
                blocked = False
                for kind, item_key, payload in work_items:
                    if self.stopping or self.monotonic() >= deadline:
                        blocked = True
                        break
                    sid = payload.get('sid')
                    if not sid or self._forget_active_for(sid):
                        if not blocked and item_key is not None:
                            advance_to = item_key
                        continue
                    if kind == 'legacy':
                        if not fenced and self.syncer is not None:
                            await self.syncer.durable()
                            fenced = True
                        with self.store.deferred():
                            done, _ = self._delete_legacy_set_slice(sid, limit=500)
                        if done:
                            summary['legacy_deleted'] += 1
                            if not blocked and item_key is not None:
                                advance_to = item_key
                        else:
                            blocked = True
                        await asyncio.sleep(0)
                        continue
                    if self.store.db.execute('SELECT 1 FROM row_sets WHERE sid=?', (sid,)).fetchone() is not None:
                        blocked = True  # Wait until sid's obsolete legacy copy is deleted.
                        continue
                    if not fenced and self.syncer is not None:
                        await self.syncer.durable()
                        fenced = True
                    st_res = 'in_progress'
                    while not self.stopping and self.monotonic() < deadline:
                        with self.store.deferred():
                            res = self.store.retire_stream_batch(
                                payload, limit=limit, stop=lambda _ev: self.monotonic() >= deadline)
                        summary['events_removed'] += res.get('events_removed', 0)
                        if res.get('events_removed', 0) > 0 or res.get('stops_marked', 0) > 0:
                            self.changed.set()
                        st_res = res.get('status')
                        if st_res == 'in_progress':
                            await asyncio.sleep(0)
                            continue
                        break
                    if st_res in ('complete', 'unavailable', 'skipped'):
                        if not blocked and item_key is not None:
                            advance_to = item_key
                    else:
                        blocked = True
                        if st_res == 'in_progress':
                            break
                    await asyncio.sleep(0)
                if not blocked:
                    self._ws_after = page.get('next') if page.get('has_more') else None
                else:
                    self._ws_after = advance_to
            else:
                candidates, cand_keys, next_key, has_more, stream_floors = self._inline_working_store_candidates(
                    after=self._ws_after, limit=limit, deadline=deadline)
                apply_stream_floors(stream_floors)
                advance_to = (self._ws_inline_pre_first
                              if (candidates and self._ws_inline_pre_first is not None)
                              else self._ws_after)
                blocked = False
                for cand, ck in zip(candidates, cand_keys):
                    item_key = [str(cand['sid']), int(ck[0]), int(ck[1]), str(cand['origin'])]
                    if self.stopping or self.monotonic() >= deadline:
                        blocked = True
                        break
                    if self._forget_active_for(cand['sid']):
                        if not blocked:
                            advance_to = item_key
                        continue
                    st_res = 'in_progress'
                    while not self.stopping and self.monotonic() < deadline:
                        with self.store.deferred():
                            res = self.store.retire_stream_batch(
                                cand, limit=limit, stop=lambda _ev: self.monotonic() >= deadline)
                        summary['events_removed'] += res.get('events_removed', 0)
                        if res.get('events_removed', 0) > 0 or res.get('stops_marked', 0) > 0:
                            self.changed.set()
                        st_res = res.get('status')
                        if st_res == 'in_progress':
                            await asyncio.sleep(0)
                            continue
                        break
                    if st_res in ('complete', 'unavailable', 'skipped'):
                        if not blocked:
                            advance_to = item_key
                    else:
                        blocked = True
                        if st_res == 'in_progress':
                            break
                    await asyncio.sleep(0)
                if not blocked:
                    self._ws_after = next_key if has_more else None
                else:
                    self._ws_after = advance_to
                # Bounded inline row_parts collection with persisted within-origin after cursor.
                if not self._ws_parts_cursor_loaded:
                    loaded_pc = _parse_parts_cursor(self.store._global_working_store().get('parts_cursor'))
                    self._ws_parts_cursor = loaded_pc
                    self._ws_parts_persisted = loaded_pc
                    self._ws_parts_cursor_loaded = True
                prev_mid_sid = (self._ws_parts_cursor[0]
                                if self._ws_parts_cursor is not None and self._ws_parts_cursor[2] is not None
                                else None)
                while not self.stopping and self.monotonic() < deadline:
                    if self._ws_parts_cursor is not None and self._ws_parts_cursor[2] is not None:
                        p_sid, p_origin, part_after = self._ws_parts_cursor
                        if not p_sid or self._forget_active_for(p_sid):
                            self._ws_parts_cursor = (p_sid, p_origin, None)
                            continue
                        pres = run_inline_parts_slice(p_sid, p_origin, part_after)
                        summary['parts_removed'] += pres['deleted']
                        summary['parts_rewritten'] += pres['rewritten']
                        if pres['done']:
                            self._ws_parts_cursor = (p_sid, p_origin, None)
                        else:
                            self._ws_parts_cursor = (p_sid, p_origin, int(pres['next']))
                        await asyncio.sleep(0)
                        continue
                    sid_c, orig_c = ((self._ws_parts_cursor[0], self._ws_parts_cursor[1])
                                     if self._ws_parts_cursor is not None else ('', ''))
                    found_parts = self.store.db.execute(
                        "SELECT DISTINCT sid, origin FROM row_parts WHERE sid!='' AND (sid, origin) > (?, ?) "
                        'ORDER BY sid, origin LIMIT 16', (sid_c, orig_c)).fetchall()
                    if not found_parts:
                        self._ws_parts_cursor = None
                        break
                    for p_sid, p_origin in found_parts:
                        if self.stopping or self.monotonic() >= deadline:
                            break
                        if not p_sid or self._forget_active_for(p_sid):
                            self._ws_parts_cursor = (p_sid, p_origin, None)
                            continue
                        pres = run_inline_parts_slice(p_sid, p_origin, -1)
                        summary['parts_removed'] += pres['deleted']
                        summary['parts_rewritten'] += pres['rewritten']
                        if pres['done']:
                            self._ws_parts_cursor = (p_sid, p_origin, None)
                            await asyncio.sleep(0)
                        else:
                            self._ws_parts_cursor = (p_sid, p_origin, int(pres['next']))
                            await asyncio.sleep(0)
                            break
                if self._ws_parts_cursor != self._ws_parts_persisted:
                    with self.store.batch(defer_sync=True):
                        g = self.store._global_working_store()
                        g['parts_cursor'] = list(self._ws_parts_cursor) if self._ws_parts_cursor is not None else None
                        self.store._save_global_working_store(g)
                        cur_mid_sid = (self._ws_parts_cursor[0]
                                       if self._ws_parts_cursor is not None and self._ws_parts_cursor[2] is not None
                                       else None)
                        if prev_mid_sid and prev_mid_sid != cur_mid_sid and not self._forget_active_for(prev_mid_sid):
                            ws_prev = self.store._working_store_row(prev_mid_sid)
                            if (ws_prev.get('continuations') or {}).get('parts') is not None:
                                ws_prev.setdefault('continuations', {})['parts'] = None
                                self.store.db.execute('INSERT OR REPLACE INTO working_store VALUES (?,?)',
                                                      (prev_mid_sid, json.dumps(ws_prev, ensure_ascii=False, separators=(',', ':'))))
                        if cur_mid_sid and not self._forget_active_for(cur_mid_sid):
                            ws_cur = self.store._working_store_row(cur_mid_sid)
                            ws_cur.setdefault('continuations', {})['parts'] = {
                                'origin': self._ws_parts_cursor[1], 'after': self._ws_parts_cursor[2]}
                            self.store.db.execute('INSERT OR REPLACE INTO working_store VALUES (?,?)',
                                                  (cur_mid_sid, json.dumps(ws_cur, ensure_ascii=False, separators=(',', ':'))))
                    self._ws_parts_persisted = self._ws_parts_cursor
            if not self.stopping and self.monotonic() < deadline and not self.store.depth:
                # N1.1's closure point, inside the same budget: at most half of what is left, so N2 and reclaim keep
                # theirs while a backlog of closed generations drains.
                now = self.monotonic()
                await self.closure_slice(min(deadline, now + (deadline - now) / 2), summary)
            if not self.stopping and self.monotonic() < deadline and not self.store.depth:
                await self.maintain_once_slices(deadline, summary)  # N2's three slices, inside the same budget
            if not self.stopping and self.monotonic() < deadline and not self.store.depth:
                summary['reclaimed_pages'] = self._reclaim_working_store_step()
            return {**summary, 'status': 'ok'}
        except Exception as error:
            summary['errors'].append(f'{type(error).__name__}: {str(error)[:200]}')
            return {**summary, 'status': 'error'}
        finally:
            self._ws_running = False

    def _reclaim_working_store_step(self):
        """Reclaim freelist pages only when write-quiet and no forgets are active, adapting pages to RECLAIM_TARGET_MS."""
        now = self.monotonic()
        commit_seq = self.store.commit_seq
        if self._reclaim_seen_commit is None or commit_seq != self._reclaim_seen_commit:
            self._reclaim_seen_commit = commit_seq
            self._reclaim_quiet_since = now
            return 0
        if self.forget_queue or self.forget_current is not None or self.forget_admitting:
            self._reclaim_quiet_since = now
            return 0
        if (now - self._reclaim_quiet_since) < RECLAIM_IDLE_SECONDS or now < self._reclaim_not_before:
            return 0
        if self.store.db.execute('PRAGMA freelist_count').fetchone()[0] <= 0:
            return 0
        pages = max(1, min(RECLAIM_MAX_PAGES, int(self._reclaim_pages)))
        started = self.monotonic()
        with self.store.deferred():
            rec = self.store.reclaim_pages(pages)
        ended = self.monotonic()
        self._reclaim_seen_commit = self.store.commit_seq
        reclaimed = rec.get('reclaimed_pages', 0)
        elapsed_ms = max(0.0, (ended - started) * 1000.0)
        if reclaimed > 0:
            if elapsed_ms > RECLAIM_TARGET_MS:
                self._reclaim_pages = max(1, int(pages * (RECLAIM_TARGET_MS / elapsed_ms)))
            elif elapsed_ms < RECLAIM_TARGET_MS / 2.0:
                self._reclaim_pages = min(RECLAIM_MAX_PAGES, max(pages + 1, pages * 2))
        if elapsed_ms > RECLAIM_SLOW_MS:
            cooldown = min(RECLAIM_MAX_COOLDOWN_SECONDS, max(2.0, elapsed_ms / RECLAIM_TARGET_MS))
            self._reclaim_not_before = ended + cooldown
        return reclaimed

    def n2_health(self):
        """N2's progress for ``health`` (P4 rev 2.7 §12): the duplicate walk's persisted state, the observation pass's
        cursor, and this run's removals; no count of the rows being deleted."""
        walk = self.store.inventory_duplicates_state()
        return {'duplicates': {'floor': INVENTORY_DUPLICATES_FLOOR.get(self.store.identity),
                               **({key: walk.get(key) for key in ('cursor', 'done', 'examined', 'removed', 'kept')}
                                  if walk else {'done': False, 'started': False})},
                'observations': dict(self._n2_observations or {'loaded': False}),
                'observations_indexed': self.store.observations_indexed,
                'removed_this_run': dict(self.n2_counts)}

    # @beacon[
    #   id=opc@Host.maintain_once_slices,
    #   slice_labels=opc-rows,opc-host-store,opc-stores,
    #   kind=ast,
    #   comment=Three bounded cleanup slices inside maintain_working_store's deadline: one 250-row downward step deduplicating legacy observation_inventoried rows below the store's recorded floor, one step deleting forgotten sessions' observations via observations_by_owner (cursor in meta), and one hourly step expiring finished observer_recoveries rows 30 days after their last write.,
    # ]
    async def maintain_once_slices(self, deadline, summary):
        """One bounded step of each N2 piece (P4 rev 2.7 §12), in order, while ``deadline`` allows; the store's own
        transactions, deferred like the rest of maintenance; never across an await."""
        store = self.store
        floor = INVENTORY_DUPLICATES_FLOOR.get(store.identity)
        if floor is not None and not self._n2_duplicates_done:
            if self.projector is not None and self.syncer is not None:
                await self.syncer.durable()  # file mode: as before any maintenance delete
            if self.monotonic() < deadline:
                active = {}

                def skip(sid):
                    if sid not in active:
                        active[sid] = bool(sid) and self._forget_active_for(sid)
                    return active[sid]
                with store.deferred():
                    walked = store.drop_inventory_duplicates(floor, skip=skip)
                summary['duplicates_removed'] = walked['removed']
                self.n2_counts['duplicates_removed'] += walked['removed']
                self._n2_duplicates_done = walked['status'] == 'done'
                if walked['removed']:
                    self.changed.set()
        if self.monotonic() < deadline:
            self._forgotten_observations_slice(deadline, summary)
        if self.monotonic() < deadline:
            now = self.monotonic()
            if self._n2_recovery_after is None and now >= self._n2_recovery_next:
                self._n2_recovery_after = 0  # a pass starts: at most hourly, one row per tick
            if self._n2_recovery_after is not None:
                with store.deferred():
                    after, gone = store.expire_finished_recovery(self._n2_recovery_after, self.supervisor.clock())
                if gone:
                    summary['recoveries_removed'] += 1
                    self.n2_counts['recoveries_removed'] += 1
                if after is None:
                    self._n2_recovery_after, self._n2_recovery_next = None, now + 3600
                else:
                    self._n2_recovery_after = after

    def _forgotten_observations_slice(self, deadline, summary):
        """N2 piece 2's one pass for sessions already forgotten: owners in order through ``observations_by_owner``;
        an owner whose session record is a finished forget tombstone (archived, not pending) loses its observations
        in batches; a pending forget's own worker deletes them. The cursor (``meta.observations_owner_pass``) never
        passes an owner with rows left."""
        store = self.store
        if not store.observations_indexed:
            return
        if self._n2_observations is None:
            row = store.db.execute("SELECT value FROM meta WHERE key='observations_owner_pass'").fetchone()
            try:
                loaded = json.loads(row[0]) if row else None
            except ValueError:
                loaded = None
            self._n2_observations = loaded if isinstance(loaded, dict) else {'after': '', 'done': False, 'removed': 0}
        state = self._n2_observations
        if state.get('done'):
            return
        before = dict(state)
        owners = store.observation_owners_after(state['after'], 16)
        if not owners:
            state['done'] = True
        for owner in owners:
            if self.monotonic() >= deadline:
                break
            sid = owner[3:] if isinstance(owner, str) and owner.startswith('cc-') else None
            try:
                record = store.get('sessions', sid) if sid else None
            except (ValueError, TypeError):
                record = None
            if record and record.get('archived') and not record.get('forget_pending'):
                finished = False
                while self.monotonic() < deadline:
                    with store.deferred():  # maintenance commits are the Syncer's round, as every other slice
                        deleted, _ = store.forget_batch('observations', owner, 200)
                    state['removed'] = int(state.get('removed', 0)) + deleted
                    summary['observations_removed'] += deleted
                    self.n2_counts['observations_removed'] += deleted
                    if deleted < 200:
                        finished = True
                        break
                if not finished:
                    break  # rows left: this owner again next tick
            state['after'] = owner
        if state != before:
            with store.deferred(), store.batch(defer_sync=True):
                store.db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)',
                                 ('observations_owner_pass', json.dumps(state, separators=(',', ':'))))

    # @beacon[
    #   id=opc@Host.closure_slice,
    #   slice_labels=opc-rows,opc-host-store,opc-stores,opc-neon-host,
    #   kind=ast,
    #   comment=Bounded Neon row-retirement slice inside maintain_working_store: walks executions holding hook, hook_sha, batch, or control rows (primary-key skip-scan with wrapping cursor), reads each bound from its current card via agy_reads.closure_bound, and deletes closed-generation hook_sha, hook, delivered batch, and responded control rows in 64-row windows while recording retired {generations, kinds} first. Never deletes pending batches, unanswered or generation-less permission controls, events, hooks.bin, or kept kinds; skips tombstones and active forgets.,
    # ]
    async def closure_slice(self, deadline, summary):
        """Bounded steps of P4 rev 2.8 §6.1 N1.1's closure point while ``deadline`` allows: one execution's rows at a
        time, at most 64 rows examined per window and one transaction per window, never across an await. A walk
        spans passes; every window reselects by state, so a crash between deletes, a late queued hook and a batch that
        settles after the close are each taken by a later window. The bound read at a walk's start stays valid while
        it runs: generations only grow and a closed one stays closed."""
        store, db = self.store, self.store.db
        if self.monotonic() >= deadline:
            return
        if self._n1_walk is None and self._n1_rest is not None and self._n1_rest == agy_reads.closure_head(db):
            return  # the last whole walk deleted nothing, and no record write or card publication happened since
        self._n1_rest = None
        if self.projector is not None and self.syncer is not None:
            await self.syncer.durable()  # file mode: as before any maintenance delete
        while not self.stopping and self.monotonic() < deadline and not store.depth:
            walk = self._n1_walk
            if walk is None:
                uid = agy_reads.closure_owner_after(db, self._n1_after)
                if uid is None:  # a whole walk ended: the next one starts from the first execution
                    head = agy_reads.closure_head(db)
                    if not self._n1_cycle_deleted and self._n1_cycle_head == head:
                        self._n1_rest = head  # quiet throughout, from its first execution to its last
                    self._n1_cycle_head, self._n1_after, self._n1_cycle_deleted = head, '', False
                    return
                self._n1_after = uid
                facts = agy_reads.closure_facts(db, uid)
                if facts is not None and self._n1_quiet.get(uid) == facts:
                    continue
                label = 'agy-' + uid
                if label in self.forget_queue or self.forget_current == label or uid in self.neon_reinstates:
                    continue  # its forget, or its restore, owns its rows
                closed = agy_reads.closure_bound(db, uid)
                if closed is None or closed[0] < 1:  # not closed with proof, card not current, or a tombstone
                    self._n1_quiet[uid] = facts
                    continue
                bound, record = closed
                # Hook rows go with their hook_sha index row; an execution indexed since P2's H3.1 (hook_index) has
                # every hook row indexed, so its hook bodies are walked only once it is wholly closed.
                kinds = ['hook_sha', *(['hook'] if record.get('hook_index') != 1 or bound >= record['generation']
                                       else []), 'batch', 'control']
                walk = self._n1_walk = {'uid': uid, 'bound': bound, 'kinds': kinds, 'after': '', 'facts': facts,
                                        'deleted': 0}
            uid, bound, kind = walk['uid'], walk['bound'], walk['kinds'][0]
            window = agy_reads.closure_window(db, kind, uid, walk['after'], 64)
            if not window:
                walk['kinds'].pop(0)
                walk['after'] = ''
                if not walk['kinds']:
                    self._n1_walk = None
                    if not walk['deleted']:
                        self._n1_quiet[uid] = walk['facts']
                continue
            take = []
            for key, generation, settled, callback_id in window:
                if generation is None or generation > bound or not settled:
                    continue  # an open generation, a pending batch, an unanswered or permission control row
                take.append((kind, key, generation))
                if kind == 'hook_sha' and isinstance(callback_id, str):
                    hook_generation = agy_reads.record_generation(db, 'hook', uid, callback_id)
                    if hook_generation is not None and hook_generation <= bound:
                        take.append(('hook', callback_id, hook_generation))
            if take:
                deleted = self._closure_delete(uid, take)
                if deleted is None:  # a tombstone now: its forget owns the rest
                    self._n1_walk = None
                    continue
                walk['deleted'] += deleted
                summary['closure_removed'] += deleted
                self._n1_cycle_deleted = True
            walk['after'] = window[-1][0]
            if take:
                await asyncio.sleep(0)  # yield to live I/O between transactions

    def _closure_delete(self, uid, take):
        """One closure transaction for execution ``uid``: ``take`` is ``[(kind, key, generation)]``. The record's own
        writer first writes ``retired`` for a generation it does not yet list, in the same batch as the deletes, so a
        delete never commits without its coverage: through the live record and the session's own save when it is
        resident (its later saves carry it), else ``agy_put``. A failed write rolls the deletes back and leaves the live
        record as it was. Answers the rows deleted, or None for a tombstone."""
        store = self.store
        runtime = getattr(self, 'antigravity', None)
        session = runtime.sessions.get(uid) if runtime is not None else None
        record = session.record if session is not None else store.agy_get('execution', uid)
        if record is None or record.get('forgotten'):
            return None
        retired = record.get('retired')
        listed = (retired.get('generations') if isinstance(retired, dict) else None) or []
        coverage = {'generations': sorted({g for g in listed if type(g) is int} | {g for _, _, g in take}),
                    'kinds': list(agy_reads.CLOSURE_KINDS)}
        missing = object()
        before = copy.deepcopy(record.get('retired', missing))
        try:
            with store.deferred(), store.batch(defer_sync=True):
                if record.get('retired') != coverage:
                    record['retired'] = coverage
                    if session is not None:
                        session.save()
                    else:
                        store.agy_put('execution', uid, record)
                return store.agy_retire(uid, [(kind, key) for kind, key, _ in take])
        except BaseException:
            if session is not None:  # the coverage that did not commit is not believed
                if before is missing:
                    session.record.pop('retired', None)
                else:
                    session.record['retired'] = before
            raise

    def resume_forgets(self):
        """After bind only: pending tombstones (the cards' forget_pending index while the Catalog serves), Neon
        tombstones whose restore stopped before its commit (N1.3: the deleter removes its rows and clears the mark) and
        the junk marker resume on the one worker."""
        for sid in self.cards_where('forget_pending=1'):
            try:
                record = self.store.get('sessions', sid)
            except (ValueError, TypeError):
                continue  # undecodable: the inventory omits it, as before
            if record and record.get('archived') and record.get('forget_pending'):
                self.queue_forget(sid)
        for host_uuid in self.store.agy_forgotten_pending():  # N1.2: every Neon tombstone still pending
            self.queue_forget('agy-' + host_uuid)
        for host_uuid in self.store.agy_reinstating():  # N1.3: a restore that stopped before its commit
            self.queue_forget('agy-' + host_uuid)
        junk = self.store.db.execute("SELECT value FROM meta WHERE key='forget_empty_sid'").fetchone()
        if junk and json.loads(junk[0]).get('status') == 'started':
            self.queue_forget('')

    # @beacon[
    #   id=opc@Host.backfill_rows,
    #   slice_labels=opc-rows,
    #   kind=ast,
    #   comment=Inline mode's long-lived wake-driven round-robin catch-up, live first (file mode starts no such task: the Projector's pass continues queued sets with the same backfill_rows_page): one 250-event slice per set per round with commit headroom under the 20 ms target and socket loop turns outside batches; refresh the queue only on new ownership, recheck tombstones, and skip persisted unreadable sets. The start's heap is frozen by StartHeapFrozen in both rows modes, not here.,
    # ]
    async def backfill_rows(self):
        """Share elapsed-work slices fairly for the process's life; never hold a batch across a yield."""
        # This task starts after bind. The start's retained heap is already frozen against full-collection walks, in
        # both rows modes, by the StartHeapFrozen serve part ([ap:BQKQDF] 115): this task no longer freezes it.
        try:
            self.rows_backfill_status = 'running'
            self.rows_backfill_error = None
            self.rows_backfill_wake.set()
            pending = {}
            while True:
                if self.rows_backfill_wake.is_set():
                    self.rows_backfill_wake.clear()
                    # Small metadata inventory on wake only, never an events aggregate or a scan per page/round.
                    queued = [sid for sid, body in self.store.db.execute("SELECT sid, body FROM row_sets WHERE sid!=''")
                              if json.loads(body)['status'] in ('queued', 'running')]
                    pending = {sid: pending.get(sid) for sid in queued}
                if not pending:
                    self.rows_backfill_status = 'complete'  # No queued set; unreadable is a separate persisted fact.
                    await self.rows_backfill_wake.wait()
                    continue
                self.rows_backfill_status = 'running'
                for sid in sorted(pending, key=lambda sid: sid not in self.sessions):
                    if (self.store.get('sessions', sid) or {}).get('archived'):
                        del pending[sid]
                    else:
                        deadline = self.monotonic() + (ROW_SLICE_MS - ROW_COMMIT_HEADROOM_MS) / 1000
                        backend = backfill_rows_page(self.store, sid, pending[sid],
                            stop=lambda event: self.monotonic() >= deadline)
                        if backend.data['status'] in ('queued', 'running') and backend.cache_tag is not None:
                            pending[sid] = backend
                        else:
                            del pending[sid]
                    for _ in range(ROW_YIELD_TURNS):
                        await asyncio.sleep(0)  # Commit first; let the socket pipeline finish before the next slice.
        except Exception as error:
            self.rows_backfill_status = 'failed'
            self.rows_backfill_error = f'{type(error).__name__}: {str(error)[:200]}'

    # @beacon[
    #   id=opc@Host.rows_health,
    #   slice_labels=opc-rows,
    #   kind=ast,
    #   comment=The rows-health answer, four keys (status, error, remaining_sessions, unreadable; the per-conversation built_through map is gone, line E): inline from the committed in-memory counters, never decoding row-set bodies per call; in file mode from the Projector's own report (projector.health, R1.10). Unreadable stays in remaining_sessions and its own list, while complete still means no queued worker debt.,
    # ]
    def rows_health(self):
        """Report committed progress without row-set reads; unreadable still counts as not complete."""
        if self.projector is not None:  # file mode (line R1): the legacy tables are frozen; the Projector's sets are the rows
            facts = self.projector.health()
            return {'status': facts.get('status'), 'error': facts.get('error'),
                    'remaining_sessions': facts.get('remaining_sessions'),
                    'unreadable': list(facts.get('unreadable') or [])}
        counters = self.store.row_counters()
        return {'status': self.rows_backfill_status,
                'error': getattr(self, 'rows_backfill_error', None),
                'remaining_sessions': counters.remaining_sessions,
                'unreadable': list(counters.unreadable)}

    # @beacon[
    #   id=opc@Host.measure_loop_lag,
    #   slice_labels=opc-basic,opc-host-core,
    #   kind=ast,
    #   comment=Serve-owned one-second ticker records wake-up lateness over the last 60 seconds and writes the memory-only CorePage at every wake so Readers publish the core's age; reschedule from each observed wake rather than busy-looping missed ticks, with no control, restart or recovery action.,
    # ]
    async def measure_loop_lag(self):
        """Observe the loop only; a delayed wake never authorizes an action or a work limit."""
        due = self.monotonic() + LOOP_LAG_TICK_SECONDS
        while True:
            await asyncio.sleep(max(0, due - self.monotonic()))
            observed = self.monotonic()
            page = getattr(self, 'core_page', None)
            if page is not None:
                page.write()
            self.loop_lag_samples.append((observed, max(0, observed - due) * 1000))
            while self.loop_lag_samples and self.loop_lag_samples[0][0] < observed - LOOP_LAG_WINDOW_SECONDS:
                self.loop_lag_samples.popleft()
            due = observed + LOOP_LAG_TICK_SECONDS

    # @beacon[
    #   id=opc@Host.load_health,
    #   slice_labels=opc-basic,opc-rows,opc-host-core,
    #   kind=ast,
    #   comment=Additive cheap load facts: committed queued/running set and exact event debt (in file mode the Projector's own, projector.health, R1.10), 60-second ticker lag maximum, this start's timings, walk and counts (startup) and existing bound-receipt instant, plus WAL stat, available filesystem bytes and the sessions this core holds and of those whose native process still runs (in memory, no store read; the minute vitals log reads them); unreadable sets are not perpetual catch-up debt.,
    # ]
    def load_health(self):
        """Small counters and filesystem facts; unknown stat failures stay unknown, never gate health."""
        held = list(self.sessions.values())
        running = sum(1 for session in held
                      if getattr(getattr(session, 'process', None), 'returncode', 0) is None)
        now = self.monotonic()
        while self.loop_lag_samples and self.loop_lag_samples[0][0] < now - LOOP_LAG_WINDOW_SECONDS:
            self.loop_lag_samples.popleft()
        if self.projector is not None:  # file mode (line R1): the Projector's own debt, under the same two keys
            facts = self.projector.health()
            behind_sets, behind_events = facts.get('behind_sets'), facts.get('behind_events')
        else:
            counters = self.store.row_counters()
            behind_sets, behind_events = counters.behind_sets, counters.behind_events
        try:
            wal_bytes = (self.root / 'host.sqlite3-wal').stat().st_size
        except FileNotFoundError:
            wal_bytes = 0
        except OSError:
            wal_bytes = None
        try:
            volume = os.statvfs(self.root)
            free_bytes = volume.f_bavail * volume.f_frsize
        except OSError:
            free_bytes = None
        return {'loop_lag_ms_max_60s': round(max((lag for _, lag in self.loop_lag_samples), default=0), 3),
                'rows_behind_sets': behind_sets, 'rows_behind_events': behind_events,
                'startup': dict(self.startup), 'wal_bytes': wal_bytes, 'free_bytes': free_bytes,
                'sessions_held': len(held), 'sessions_running': running}

    def row_state(self, execution_id):
        return projector.answer(self.store, 'row_state', {'execution_id': execution_id})

    # @beacon[
    #   id=opc@Host.rows,
    #   slice_labels=opc-rows,
    #   kind=ast,
    #   comment=Read-only durable row pages through projector.answer (line R1: one read path for the core and the Reader; file mode reads the rows file's set, as_of its built_through): scope tail/forward position, exact origin or exclusive agent ordinal window; lossless ordinal continuation across scopes, stable epoch/status/watermark and a bounded incidents page.,
    # ]
    def rows(self, execution_id, scope=None, from_seq=None, by_origin=None, agent_window=None,
             incident_offset=0, limit=100):
        return projector.answer(self.store, 'rows', {'execution_id': execution_id, 'scope': scope, 'from_seq': from_seq,
            'by_origin': by_origin, 'agent_window': agent_window, 'incident_offset': incident_offset, 'limit': limit})

    # @beacon[
    #   id=opc@Host.rows_changed,
    #   slice_labels=opc-rows,
    #   kind=ast,
    #   comment=Read-only event-seq change pages through projector.answer, in (changed,seq) order with an exact continuation, so capped tie groups cannot lose rows; every answer includes the set's as_of (file mode: its built_through, nothing past it).,
    # ]
    def rows_changed(self, execution_id, scope='main', since_changed=0, after_seq=-1, limit=100):
        return projector.answer(self.store, 'rows_changed', {'execution_id': execution_id, 'scope': scope,
            'since_changed': since_changed, 'after_seq': after_seq, 'limit': limit})

    # @beacon[
    #   id=opc@Host.row_witnesses,
    #   slice_labels=opc-rows,
    #   kind=ast,
    #   comment=Read-only exact-mirror content witness keys for one conversation through projector.answer, never an event-history replay.,
    # ]
    def row_witnesses(self, execution_id):
        return projector.answer(self.store, 'row_witnesses', {'execution_id': execution_id})

    # @beacon[
    #   id=opc@Host.row_diagnostics,
    #   slice_labels=opc-rows,
    #   kind=ast,
    #   comment=Read-only diagnostic pages through projector.answer, optionally scoped, in projection order; raw bodies and exception payloads are never logged.,
    # ]
    def row_diagnostics(self, execution_id, scope=None, offset=0, limit=100):
        return projector.answer(self.store, 'row_diagnostics', {'execution_id': execution_id, 'scope': scope,
            'offset': offset, 'limit': limit})

    # @beacon[
    #   id=opc@Host.unsettled_at_start,
    #   slice_labels=opc-basic,opc-claude-restart,
    #   kind=ast,
    #   comment=What a start owes beyond the records themselves: each conversation with an open recovery, from the agenda (contract rev 1 §9; the recoveries table itself without one). Every receipt that still gates input is in its record's pending_message_uuids, which the record rule judges ([ap:BQKQDF] 90(1)): no receipt scan. None (walk every record) after an older writer or when anything is unreadable.,
    # ]
    def unsettled_at_start(self):
        """``sids``: the conversations startup walks whatever their records say, or None (walk every one).

        ``sids`` holds each conversation with a recovery not yet completed, blocked or cancelled (the agenda's
        ``recovery`` entries). An input with no result and no release needs no scan: every one that still gates input
        is in its record's ``pending_message_uuids`` (``rules.start_settled``), and a steer the native queue cancelled
        no longer gates input, so it keeps its status ([ap:BQKQDF] 90(1)). Without an agenda the recoveries table is
        read whole, as before. Anything unreadable returns None, and so does a start after an older writer
        (Store.older_writer: its stream-end cache was dropped, so every record is checked)."""
        if getattr(self.store, 'older_writer', False):
            return None
        try:
            agenda = getattr(self, 'agenda', None)
            if agenda is None:
                return {sid for sid, body in self.store.db.execute('SELECT sid, body FROM recoveries')
                        if json.loads(body).get('status') not in ('completed', 'blocked', 'cancelled')}
            return {sid for sid, _, _ in agenda.entries('recovery')}
        except Exception:
            return None

    # @beacon[
    #   id=opc@Host.walk_at_start,
    #   slice_labels=opc-basic,opc-claude-restart,
    #   kind=ast,
    #   comment=The start by index: the sids of every card not settled and not a tombstone, every conversation the agenda names (open recoveries) and every record in the Catalog's pending repair range whose card is missing or behind (Cards.start_basis: what another writer touched); a restage for a line A body or derivation bump too, when line E's stamp (settled_stamp) says start_settled did not change. None (walk every record) while a first build is pending or nothing vouches for the cards, while a restage is pending whose start_settled changed, after an older writer, or with the start's facts unknown. Never reads history; the caller reads each record by its key.,
    # ]
    def walk_at_start(self, unsettled):
        """The sids this start walks (the caller reads each by its key, in table order): every card not settled and
        not a tombstone, every conversation ``unsettled`` names, and every record the Catalog cannot vouch for yet (a
        pending repair's records whose card is missing or behind: what another writer touched, [ap:BQKQDF] 95). A
        restage for a line A body or derivation bump walks by index too: the cards' ``settled`` still stands when line
        E's stamp says ``rules.start_settled`` is the version that judged it (:meth:`settled_stamp`, 99(4)(b)). None,
        and the caller walks every record: while a first build is pending or nothing vouches for the cards
        (``Cards.start_basis``), while a restage is pending whose ``start_settled`` changed, after an older writer, or
        with ``unsettled`` unknown."""
        catalog_ = getattr(self, 'catalog', None)
        if (not START_BY_INDEX or unsettled is None or catalog_ is None
                or getattr(self.store, 'older_writer', False)):
            return None
        basis = catalog_.start_basis()
        if basis is None or not self.settled_stamp(basis[0]):
            return None
        return set(self.card_sids("settled=0 AND phase!='tombstone'")) | set(unsettled) | set(basis[1])

    def settled_stamp(self, restaging_from):
        """Line E's stamp in catalog_meta (``START_SETTLED_STAMP``, [ap:BQKQDF] 99(4)(b), 114(1)): whether the cards'
        ``settled`` was judged by today's ``rules.start_settled``. ``restaging_from`` None (every card complete under
        today's derivation: a start that owes no build or restage, or the Catalog once it has finished one) stamps
        ``[derivation, START_SETTLED_VERSION]`` and vouches. A restage from a derivation vouches when the stamp names
        that derivation and today's version (a line A body or derivation bump); otherwise ``start_settled`` changed (or
        no stamp vouches) and the stamp is dropped, so no start trusts a card's ``settled`` until the restage is done
        and stamped again. One deferred commit when the stamp changes (it acknowledges nothing outside the store);
        none in steady state."""
        from .catalog import cards, rules, schema
        db = self.store.db
        held = schema.meta_get(db, START_SETTLED_STAMP)
        today = json.dumps([cards.DERIVATION, rules.START_SETTLED_VERSION])
        if restaging_from is None:
            stamp = today
        elif held == json.dumps([restaging_from, rules.START_SETTLED_VERSION]):
            stamp = held  # the cards not yet restaged were judged by today's rule: their settled stands
        else:
            stamp = None
        if stamp != held:
            with self.store.deferred():
                if stamp is None:
                    db.execute('DELETE FROM catalog_meta WHERE key=?', (START_SETTLED_STAMP,))
                else:
                    schema.meta_set(db, START_SETTLED_STAMP, stamp)
                self.store.commit()
        self.settled_stamped = stamp == today
        return stamp is not None

    CARD_SELECTIONS = {"state='ownership_unknown'": lambda record: record.get('state') == 'ownership_unknown',
                       'forget_pending=1': lambda record: bool(record.get('forget_pending')),
                       "role='Manager'": lambda record: record.get('role') == 'Manager',
                       "settled=0 AND phase!='tombstone'": lambda record: (not record.get('archived')
                                                                           and not start_settled(record))}
    """The cards' indexes line E reads (contract rev 1 §2, §10), each with the record rule it indexes."""

    def card_sids(self, condition, current=False):
        """The sids one of the cards' indexes (CARD_SELECTIONS) selects, read from the cards: the one place line E's
        code reads the cards table. ``current``: only cards that follow their record's present row."""
        if condition not in self.CARD_SELECTIONS:
            raise ValueError('not a cards selection line E reads: ' + str(condition))
        if current:
            return [sid for (sid,) in self.store.db.execute(
                f'SELECT c.sid FROM cards c JOIN sessions s ON s.sid = c.sid WHERE {condition} '
                'AND c.record_rowid = s.rowid')]
        return [sid for (sid,) in self.store.db.execute(f'SELECT sid FROM cards WHERE {condition}')]

    def cards_behind(self, sids):
        """Of these sids, the records whose card is missing or behind their present row (read by key, 500 a query)."""
        wanted, behind = sorted(sids), set()
        for start in range(0, len(wanted), 500):
            part = wanted[start:start + 500]
            behind.update(sid for (sid,) in self.store.db.execute(
                f"SELECT s.sid FROM sessions s LEFT JOIN cards c ON c.sid = s.sid WHERE s.sid IN "
                f"({','.join('?' * len(part))}) AND (c.sid IS NULL OR c.record_rowid != s.rowid)", part))
        return behind

    def cards_where(self, condition):
        """The sids one of the cards' indexes selects (CARD_SELECTIONS), from the cards whenever they can answer: while
        the Catalog serves, its index alone; while it repairs (another writer's records, a failed card), a derivation
        restage beside it or not, its index for every card it vouches for and the rule over each record it cannot
        (``Cards.start_basis``'s doubts, each read by its key); the open batch's records always by the rule. During a
        first build, or a restage nothing vouches for (item 89's window, [ap:BQKQDF] 95, 116), the cards that follow
        their record's present row, plus what the start's whole walk noted for the rest (a record without a present
        card was not written since that walk, so the walk's reading of it stands): never the whole store. A stand-in
        host with no Catalog reads the old path's inventory."""
        catalog_ = getattr(self, 'catalog', None)
        rule = self.CARD_SELECTIONS[condition]
        if catalog_ is None:
            return [sid for sid, record, _ in self.store.cached_sessions() if rule(record)]
        basis = None if catalog_.ready else catalog_.start_basis()
        doubt = () if catalog_.ready else (None if basis is None else basis[1])
        if doubt is None:
            chosen = set(self.card_sids(condition, current=True))
            noted = (getattr(self, 'start_noted', None) or {}).get(condition)
            if noted:
                chosen |= self.cards_behind(noted)
            doubt = set(catalog_.stale)
        else:
            chosen = set(self.card_sids(condition))
        doubt = set(doubt) | set(self.store.dirty)
        chosen -= doubt
        chosen.update(sid for sid, record, _ in self.store.records_by_key(doubt) if rule(record))
        return sorted(chosen)

    # @beacon[
    #   id=opc@Host.catalog_built,
    #   slice_labels=opc-basic,opc-claude-restart,
    #   kind=ast,
    #   comment=Item 89's window, option (iii): a v1 list or program_activity asked while the Catalog builds or repairs its cards waits for it (health, state and sends answer meanwhile), then answers from the cards: no whole-store inventory, no long step, flat memory. A host with no runner (one that does not serve) drives the owed steps itself; a stand-in host or a batch open on the core gets None (the old path, the mid-batch oracle); a host stopping mid-wait refuses.,
    # ]
    async def catalog_built(self):
        """The Catalog once it serves, for a v1 ``list`` or ``program_activity`` asked during its build ([ap:BQKQDF]
        114(2), 116: "answered when the build completes"): no old-path inventory is filled, no long step runs and memory
        stays flat, while ``health``, ``state`` and every send answer. The Catalog's runner advances the build; a host
        that does not serve (a test's) has none, and this wait then runs one bounded step a loop turn itself. None for
        a stand-in host (no Catalog), a batch open on this core (a test awaits inside one: the old path is the
        mid-batch oracle) or a Catalog held not ready with nothing owed (line A's oracle comparison). A host that
        starts stopping mid-wait refuses rather than read the whole store."""
        attached = getattr(self, 'catalog', None)
        if attached is None or self.store.depth:
            return None

        def owed():  # what keeps the Catalog not ready (Cards.step's own rule): a build, a repair or a stale card
            return bool(attached.stale) or any(work['kind'] in ('build', 'repair') for work in attached.work)
        while not attached.ready and owed():  # a Catalog held not ready with nothing owed: the oracle's old path
            if self.stopping:
                raise RuntimeError('host stopping while the Catalog builds its cards: not answered from the old path')
            stepped = attached.wake is None and attached.step()
            await asyncio.sleep(0 if stepped else CATALOG_WAIT_SECONDS)
        return attached if attached.serving() else None

    def records_where(self, condition):
        """``{sid: its stored record}`` (fresh objects, in table order) for one cards selection (:meth:`cards_where`):
        each record read by its key, so a reader decodes what it selects, never every record."""
        return {sid: record for sid, record, _ in self.stored(self.cards_where(condition))}

    def stored(self, sids):
        """``[(sid, record, text)]``: these sids' stored records read by their keys, fresh, in table order
        (``Store.records_by_key``: the open batch's record as ``Store.get`` gives it, its text None; a missing record
        skipped, an undecodable one skipped and named in ``unreadable_sessions``)."""
        return list(self.store.records_by_key(sids))

    # @beacon[
    #   id=opc@Host.finished_at_start,
    #   slice_labels=opc-basic,opc-claude-restart,
    #   kind=ast,
    #   comment=Startup's skip rule for a finished record: the card's record-only rule (catalog.rules.start_settled) plus what a record cannot say: no open recovery or receipt (sids) and a missing directory already recorded. Reconstruction would leave such a record exactly as it is; anything uncertain is walked. No probe but one directory stat for an unmarked record; never a write.,
    # ]
    def finished_at_start(self, record, sids):
        """True when reconstruction would leave this record (read, never changed) exactly as it is, so startup skips
        it as it skips a tombstone. ``rules.start_settled`` judges the record itself (the card's ``settled``); the
        clauses here are what a record cannot say: an open recovery or input (``sids``), or a directory gone since it
        was last walked."""
        sid = record.get('native_uuid')
        if not start_settled(record) or sid in sids:
            return False
        return bool(record.get('session_directory_missing')) or (self.root / sid).is_dir()

    # @beacon[
    #   id=opc@Host.reconstruct,
    #   slice_labels=opc-basic,opc-claude-host-sessions,
    #   kind=ast,
    #   comment=Reconstruct ownership without replay, restoring the exact engine close step and identity after adoption. Only adoption's stdin_closed journal witness sets input_ended; pre-EOF engine work continues once after serve, independently of exited-generation release restoration.,
    # ]
    def reconstruct(self, record):
        """Restore exact engine close intent separately from adoption's journal-proved EOF; ACP routes explicitly."""
        if record.get('backend') == 'antigravity':
            self.antigravity.reconstruct(record)
            return
        if record.get('archived'):
            return
        syncer.rederive(self, record)  # line R2 (R2.13): after a group run that did not stop cleanly, its volatile keys
        was_live = bool(record.get('process_witness')) and not owner_proved_gone(record)
        engine_close = copy.deepcopy(record.get('close') or {})
        if adoption.takeover(self, record):
            if engine_close.get('close_id') and engine_close.get('state') == 'closing':
                session = self.sessions.get(record['native_uuid'])
                if session is not None:
                    session.record['close'] = engine_close
                    session.record['state'] = 'input_closing'
                    session.record['close_reason'] = engine_close['mode']
                    session.update()
            return  # adopted, or left uncertain: a live process's receipts, markers and raw stay as committed
        with self.store.batch():
            sid = record['native_uuid']
            alive = bool(record.get('process_witness') and witness(record['pid']) == record['process_witness'])
            missing = not (self.root / sid).is_dir()
            held = False
            if not missing:
                try:
                    os.close(owner_lock(self.root / sid / 'owner.lock'))
                except RuntimeError:
                    held = True
            no_process = record.get('state') == 'launch_failed' and not record.get('process_witness')
            record.update(owner='unknown' if alive or held else 'gone',
                          state='ownership_unknown' if alive or held else 'launch_failed' if no_process else 'exited')
            if missing:
                # Pruned by hand (or never created): no lock to hold and no snapshot to resume from.
                record['session_directory_missing'] = True
            stale = {}
            if not alive and not held:
                # The old owner is proved absent and the UUID lock is free: the retry/background
                # clearing events can no longer arrive, so those stale markers are dropped here
                # too (values kept as evidence), never left to withhold Send/recovery/restart.
                stale = clear_stale_native_markers(record)
                if stale:
                    self.supervisor.incident(record, 'native_markers_cleared', 'retain',
                        detail={'reason': 'host reconstruction observed the recorded PID/start witness '
                                         'absent and the UUID lock free; the retry/background clearing '
                                         'events can no longer arrive',
                                'cleared': stale})
            # A host crash between raw fsync and index commit leaves recoverable bytes,
            # not permission to silently drop them or replay an uncertain intent.
            if self.index_raw_gaps(record, reason='host stopped before indexing these retained bytes'):
                record['protocol_attention'] = True
            self.store.put('sessions', sid, record)
            self.reconcile_pending_inputs(record)
            for receipt in self.store.receipts(sid):
                if not receipt.get('completed') and not released_receipt(receipt):
                    receipt['status'] = 'uncertain'
                    self.store.put('receipts', sid, receipt, receipt['message_uuid'])
            for action in self.store.records('recoveries', sid):
                if action['status'] in ('claimed', 'accepted'):
                    self.settle_recovery(record, action)
                elif missing and action['status'] == 'scheduled':
                    action.update(status='cancelled', operator_disposition='session directory missing; nothing can resume it')
                    self.store.put('recoveries', sid, action, action['recovery_id'])
                    if record.get('pending_recovery') == action['recovery_id']:
                        record['pending_recovery'] = None
                        self.store.put('sessions', sid, record)
            if alive or held:
                incomplete = self.incomplete_inputs(record)
                if incomplete:
                    self.supervisor.incident(record, 'ownership_unknown', 'escalate', mids=incomplete,
                        detail={'reason': 'old owner witness or inherited lock still held; no second writer'}, attention=True)
            else:
                self.classify_ended(record, stale, missing, None, 'restart_proved_exit')
            SqliteRows.requeue(self.store, sid)
        if was_live:
            adoption.report(self, record, 'pipe' if record.get('channels') is None else 'ended')

    def incomplete_inputs(self, record):
        """This conversation's accepted inputs with no result and no disposition."""
        if not record.get('execution_id'):
            return []
        return [r['message_uuid'] for r in self.store.receipts(record['native_uuid'])
                if not r.get('completed') and not released_receipt(r)]

    def settle_recovery(self, record, action):
        """A recovery whose durable claim outlived the host that claimed it: its completed receipt ends it, anything
        else is uncertain and never repeated."""
        sid = record['native_uuid']
        receipt = self.store.get('receipts', sid, action['action_uuid'])
        expiry = action.get('reason') == 'login_expiry'
        if receipt and receipt.get('completed'):
            action['status'] = 'completed'
            if expiry and any(result.get('terminal_error') for result in receipt.get('results', [])):
                action.update(status='blocked', failure='the reconciliation turn failed')
        else:
            action['status'] = 'blocked'
            record['recovery_attempt_failed'] = True
            self.supervisor.incident(record, 'recovery_uncertain', 'escalate',
                action['incident_cursor'], action['source_message_uuids'],
                {'action_uuid': action['action_uuid'], 'semantic_replay': False}, True)
        if expiry and action['status'] == 'blocked':
            action.setdefault('failure', 'host changed before recovery could be confirmed; not repeated')
        self.store.put('recoveries', sid, action, action['recovery_id'])
        if expiry:
            self.supervisor.quota_wake.stage_login_expiry(action)

    # @beacon[
    #   id=opc@Host.classify_ended,
    #   slice_labels=opc-basic,opc-claude-restart,
    #   kind=ast,
    #   comment=A proved loss with no live object, from reconstruction or a late orphan: a missing directory and unreadable evidence stop at their escalations, anything else takes the one Supervisor classifier.,
    # ]
    def classify_ended(self, record, stale, missing, cursor, basis):
        """``stale`` holds the markers taken before they were cleared; ``cursor`` is the proof's own event, if any."""
        incomplete = self.incomplete_inputs(record)
        if missing and incomplete:
            self.supervisor.incident(record, 'session_directory_missing', 'escalate', mids=incomplete,
                detail={'reason': 'its session directory is gone, so nothing can resume it; release the inputs '
                                  '(release_input) or start a fresh session', 'semantic_replay': False},
                attention=True)
        elif missing:
            self.supervisor.incident(record, 'session_directory_missing', 'retain',
                detail={'reason': 'its session directory is gone; the record stays as history and is never resumed'})
        elif incomplete and record.get('protocol_attention'):
            self.supervisor.incident(record, 'reconciliation_uncertain', 'escalate', mids=incomplete,
                detail={'reason': 'retained unindexed/protocol evidence; never replay'}, attention=True)
        else:
            self.supervisor.proved_loss(record, cursor, incomplete, stale, basis)

    def reconstruction_failed(self, record, error):
        """A record startup could not reconstruct: marked, never a host that does not start. Its owner stays
        unknown while the recorded PID/start witness could still be alive (the orphan recheck proves it gone
        later); a record that never started a process is history."""
        try:
            alive = bool(record.get('process_witness') and witness(record.get('pid')) == record['process_witness'])
        except Exception:
            alive = True
        unproved = alive or bool(record.get('process_witness'))
        record.update(reconstruction_error=type(error).__name__,
                      owner='unknown' if unproved else 'gone', state='ownership_unknown' if unproved else 'exited')
        try:
            self.store.put('sessions', record['native_uuid'], record)
            self.supervisor.incident(record, 'reconstruction_failed', 'escalate', attention=True,
                detail={'failure': type(error).__name__, 'pid': record.get('pid'),
                        'execution_action': 'none; the orphan recheck looks again'})
        except Exception:
            pass  # a record too malformed to store or journal is skipped; the host still starts
        if unproved:
            adoption.report(self, record, 'uncertain')

    # @beacon[
    #   id=opc@Host.index_raw_gaps,
    #   slice_labels=opc-basic,opc-rows,
    #   kind=ast,
    #   comment=Reconcile pipe extents or channel stdin intent only; channel stdout/stderr suffixes belong to normal parsing and can never receive a gap row. Missing cached ends seed from this sid's events once.,
    # ]
    def index_raw_gaps(self, record, reason='retained bytes the index never recorded'):
        """Index retained bytes the event log never recorded (a stop or a storage failure between the raw fsync
        and the index commit) as raw_reconciliation_gap events: kept and visible, never parsed or replayed.
        Cached stream ends are exact for this writer; migrate_rows invalidates them after an older writer.
        A missing stream is aggregated once, then even a zero end is persisted in this batch.
        """
        gaps = []
        sid, generation = record['native_uuid'], record['generation']
        with self.store.batch():
            for stream in (('stdin',) if record.get('channels') is not None else ('stdout', 'stderr', 'stdin')):
                path = self.store.path(sid, generation, stream)
                cached = self.store.db.execute('SELECT end FROM stream_ends WHERE sid=? AND generation=? AND stream=?',
                                               (sid, generation, stream)).fetchone()
                if cached is None:
                    end = self.store.db.execute('SELECT COALESCE(MAX(offset+length),0) FROM events '
                        'WHERE sid=? AND generation=? AND stream=?', (sid, generation, stream)).fetchone()[0]
                    self.store.db.execute('INSERT INTO stream_ends(sid,generation,stream,end) VALUES (?,?,?,?)',
                                          (sid, generation, stream, end))
                else:
                    end = cached[0]
                size = path.stat().st_size if path.exists() else 0
                if size > end:
                    self.store.event(sid, generation, 'raw_reconciliation_gap',
                        {'reason': reason, 'semantic_replay': False}, stream=stream, offset=end, length=size - end)
                    gaps.append({'stream': stream, 'offset': end, 'length': size - end})
        return gaps

    # @beacon[
    #   id=opc@Host.fork_base,
    #   slice_labels=opc-claude-seats,
    #   kind=ast,
    #   comment=The base a fork starts from: a host-owned non-archived session in the fork's role and cwd with a completed turn, its own turn closed now (fork_blockers), its stored snapshot present. A tombstone names its History key before any path probe. A self-fork (a self_binding) only of a Manager, or of a Conductor (oc_seat fork --self): a worker fork, the binding of the base's live generation, its open turn admitted, its transcript on disk; a worker, helper, base or fork with a binding is refused (a fork never forks), and a Manager base never without one. A return fork (a return_proof, oc_seat fork --return-action) is the explicit third branch: a Conductor base whose proof names its exact source, registry number and current generation, forked into a worker with its completed turn still required — never a fabricated self-binding.,
    # ]
    def fork_base(self, fork_from, *, sid, cwd, role, self_binding=None, return_proof=None):
        """The base record a fork of ``fork_from`` starts from (its live record when its process runs), or a refusal.

        A Manager is forked only by itself: ``self_binding`` is the context binding of the Manager's running
        generation (CC_CONTEXT_BINDING, which only its own process tree holds), so the call provably comes from
        inside that Manager; the fork's role is ``worker``, never a second Manager. Its open turn is the
        conversation being copied, so it is admitted, and its transcript on disk stands for a completed turn.
        A Conductor forks itself on the same proof (``oc_seat fork --self``: its Conductor fork, role ``worker``,
        never a second Conductor); without a binding a Conductor base keeps today's rule (a fork keeps its base's
        role). A self-fork of anything else is refused: a fork never forks. A return proof is the third door
        (``oc_seat fork --return-action``, spec [ap:1AJIEE] §6.3): a Conductor base whose turn is closed, forked
        into a ``worker`` on the engine's proved return action — never a fabricated self-binding — so the proof's
        base, number and generation must name this exact base, and the base's own completed turn (the ordinary
        branch's evidence) is still required. A tombstone
        names its archive instead of probing the removed snapshot."""
        base_sid = native_id(fork_from)
        if base_sid == sid:
            raise ValueError('a session cannot fork itself')
        stored = self.store.get('sessions', base_sid)
        if not stored:
            raise ValueError(f'fork_from cc-{base_sid}: no such host-owned session')
        refuse_archived(stored)
        live = base_sid in self.sessions and self.sessions[base_sid].process.returncode is None
        base = self.sessions[base_sid].record if base_sid in self.sessions else stored
        manager = base.get('role') == 'Manager'
        self_call = manager or self_binding is not None
        if self_call:
            from .context import binding_matches
            if not manager and base.get('role') != 'conductor':
                raise ValueError(f"a self-fork (oc_seat quick --fork-self) is a Manager's only, or a Conductor's "
                                 f"(oc_seat fork --self): cc-{base_sid} is a {base.get('role')} session, and a fork "
                                 'never forks')
            who, door = ('Manager', 'oc_seat quick --fork-self') if manager else ('Conductor', 'oc_seat fork --self')
            if role != 'worker':
                raise ValueError(f'a {who} is forked only into a worker '
                                 f"({'its quick fork worker' if manager else 'its Conductor fork'}), never a {role}")
            if not (live and binding_matches(base, self_binding)):
                raise ValueError(f'a {who} conversation is forked only from inside its own running turn '
                                 f"({door}, proved by the context binding of the {who}'s live generation)")
        elif return_proof is not None:
            if base.get('role') != 'conductor':
                raise ValueError(f"a return fork is of a Conductor (oc_seat fork --return-action): cc-{base_sid} is "
                                 f"a {base.get('role')} session")
            if role != 'worker':
                raise ValueError(f"a Conductor's return fork is a worker (spec [ap:1AJIEE] §6.3), never a {role}")
            expected = return_proof.get('base') if isinstance(return_proof, dict) else None
            if not isinstance(expected, dict) or str(expected.get('id') or '') not in (fork_from, 'cc-' + base_sid):
                raise ValueError(f"the return proof names base {expected.get('id') if isinstance(expected, dict) else None}, "
                                 f'not cc-{base_sid}: wrong source')
            if expected.get('number') != (base.get('labels') or {}).get('registry_n'):
                raise ValueError(f"the return proof's Conductor number {expected.get('number')!r} does not match "
                                 f"cc-{base_sid}'s registry number")
            if expected.get('generation') != base.get('generation'):
                raise ValueError(f"the return proof's base generation {expected.get('generation')!r} is stale: "
                                 f"cc-{base_sid} is at generation {base.get('generation')}")
        elif role != base.get('role'):
            raise ValueError(f"a fork keeps its base's role ({base.get('role')}), not {role}")
        if cwd != base.get('cwd'):
            raise ValueError(f"a fork runs in its base's cwd ({base.get('cwd')}): Claude Code finds the base's "
                             'transcript by cwd')
        if self_call:
            transcript = base.get('native_transcript_path_expected')
            if not transcript or not Path(transcript).is_file():
                raise ValueError(f"the {who}'s transcript is not on disk yet: there is no conversation to fork")
        elif not base.get('last_result_cursor'):
            raise ValueError('the base has no completed turn yet: there is no conversation to fork')
        blockers = fork_blockers(base, self_call=self_call)
        if blockers:
            raise coded(RuntimeError('the base cannot be forked now: ' + '; '.join(blockers) +
                                     ' (a fork copies its conversation as it stands; wait for its turn to end)'),
                        FORK_UNAVAILABLE)
        if not base.get('run_dir') or not (Path(base['run_dir']) / 'prompt.md').is_file():
            raise ValueError("the base's stored run directory is gone (pruned?), so it cannot be forked")
        return base

    def account_status(self):
        """Default for future starts and actual logins still held by native process owners. A stored record's process
        can be alive only while its owner is not proved gone, so only the unsettled cards' records are read, each by
        its key (line E, [ap:BQKQDF] 87(1)), beside the live sessions this core holds."""
        from .accounts import selected_account
        accounts = {}
        stored = {r['native_uuid']: r for r in self.records_where("settled=0 AND phase!='tombstone'").values()}
        stored.update({sid: session.record for sid, session in self.sessions.items()})
        for sid, record in stored.items():
            session = self.sessions.get(sid)
            alive = (session.process.returncode is None if session else
                     bool(record.get('process_witness') and witness(record.get('pid')) == record['process_witness']))
            if not alive:
                continue
            account = record.get('account') or {}
            key = account.get('identity') or ('label:' + str(account.get('label') or 'unknown'))
            row = accounts.setdefault(key, {**{k: account.get(k) for k in ('identity', 'epoch')},
                                           'label': account.get('label') or 'unknown', 'count': 0})
            row['count'] += 1
        default = selected_account(for_launch=True) if not (self.auth_check or self.launch_builder) else selected_account()
        return {'default_for_new_work': default,
                'running_accounts': list(accounts.values()), 'running_accounts_available': True}

    # @beacon[
    #   id=opc@Host.use_account,
    #   slice_labels=opc-basic,opc-claude-seats,
    #   kind=ast,
    #   comment=Choose the default for new native generations without launch-lock or live-turn waits: resolve enrolled login off-loop, commit only the atomic selector/shared links, and report actual accounts still running; no process or restart-history mutation.,
    # ]
    async def use_account(self, *, label):
        """The ordinary account choice; existing native owners and admitted launches are untouched."""
        from .accounts import resolve_account, use_for_new_work
        account = await asyncio.to_thread(resolve_account, label)
        result = await asyncio.to_thread(use_for_new_work, account, root=self.root)
        return {'action': 'default_only', **result, 'restarted': False,
                'running_accounts': self.account_status()['running_accounts']}

    # @beacon[
    #   id=opc@Host.admit_account,
    #   slice_labels=opc-claude-seats,
    #   kind=ast,
    #   comment=Capture one account and route before quota admission: every native fork follows its actual base through capture_fork_account, including plain seats and pre-passes; self-forks retain their binding proof and resumed forks follow their own recorded route. Fresh work still takes the selected default; only the expiry owner pins recovery routes.,
    # ]
    def admit_account(self, *, execution_id, fork_from=None, fork_self_binding=None, model=None,
                      login=None, resume=False):
        """Capture once BEFORE quota admission; all forks reuse the existing parent affinity rule.

        The source is the actual base record, including its current generation's route. Self-forks prove their
        binding here; plain forks retain launch's existing fork_base checks and error order. Fresh work never
        inherits the caller's login."""
        from .accounts import capture_selection, capture_fork_account
        sid = native_id(execution_id)
        source, decision = None, None
        if fork_self_binding is not None:
            stored = self.store.get('sessions', native_id(fork_from))
            source = self.fork_base(fork_from, sid=sid, cwd=(stored or {}).get('cwd'), role='worker',
                                    self_binding=fork_self_binding)
        elif fork_from is not None:
            base_sid = native_id(fork_from)
            stored = self.store.get('sessions', base_sid)
            source = self.sessions[base_sid].record if base_sid in self.sessions else stored
        elif resume:
            old = self.store.get('sessions', sid)
            if (old or {}).get('forked_from'):
                source = old  # A follow-up retains this fork's own route, not a later generation of its base.
        if login is not None and source is None:
            raise ValueError('login belongs only to a Manager self-fork')
        for_launch = not (self.auth_check or self.launch_builder)
        if source is not None:
            account, decision = capture_fork_account(source, model or source.get('requested_model'),
                                                     login=login or 'parent', root=self.root, for_launch=for_launch)
        else:
            account = capture_selection(root=self.root, for_launch=for_launch)
        return self.bind_account(sid, account, decision)

    def verify_return_proof(self, fork_from, proof):
        """A return fork's proof facts, verified against the store's base record before the launch lock
        (spec [ap:1AJIEE] §6.3: Host.launch obtains/verifies the engine proof outside its synchronous launch-lock
        section). Only the identity facts the host can check itself: the proof's shape, the base exists and is not
        archived, is a Conductor, and carries the proof's registry number and current generation — a stale
        generation, a wrong source or an archived base refuses with nothing registered. fork_base re-validates the
        same facts under the lock; the proof itself is never persisted or logged."""
        base_sid = native_id(fork_from)
        if not isinstance(proof, dict) or proof.get('schema_version') != 1:
            raise ValueError('fork_return_proof: a return proof (schema version 1)')
        expected = proof.get('base')
        if not isinstance(expected, dict) or not isinstance(expected.get('id'), str):
            raise ValueError('fork_return_proof: the proof names its base')
        stored = self.store.get('sessions', base_sid)
        if not stored:
            raise ValueError(f'fork_from cc-{base_sid}: no such host-owned session')
        refuse_archived(stored)
        base = self.sessions[base_sid].record if base_sid in self.sessions else stored
        if expected.get('id') not in (fork_from, 'cc-' + base_sid):
            raise ValueError(f"the return proof names base {expected.get('id')}, not cc-{base_sid}: wrong source")
        if base.get('role') != 'conductor':
            raise ValueError(f"a return fork is of a Conductor (oc_seat fork --return-action): cc-{base_sid} is "
                             f"a {base.get('role')} session")
        if expected.get('number') != (base.get('labels') or {}).get('registry_n'):
            raise ValueError(f"the return proof's Conductor number {expected.get('number')!r} does not match "
                             f"cc-{base_sid}'s registry number")
        if expected.get('generation') != base.get('generation'):
            raise ValueError(f"the return proof's base generation {expected.get('generation')!r} is stale: "
                             f"cc-{base_sid} is at generation {base.get('generation')}")

    # @beacon[
    #   id=opc@Host.bind_account,
    #   slice_labels=opc-claude-seats,
    #   kind=ast,
    #   comment=One-use launch ticket: captures the label's annual token, or its monthly fallback with a warning. Any fork keeping its parent's stored_oauth route uses that verified monthly login without a fallback warning, preserving the cached request prefix.,
    # ]
    def bind_account(self, sid, account, decision=None, *, recovery_id=None):
        """One-use admission. The private capture or stored recovery override is never accepted over IPC.

        ``decision['route']`` (a fork that keeps its parent's login) is the parent's own credential
        route. A monthly-sign-in parent's fork stays on that verified monthly login rather than the label's
        annual token: Claude Code renders the two routes as different request bytes, so the token would
        start the fork cold. Only an annual capture that fails is a fallback, and only it warns."""
        from .accounts import ANNUAL_OAUTH, STORED_OAUTH
        from .annual_enrollment import AnnualCredentialUnavailable, capture_launch_credential

        credential, monthly_expected, monthly_binding = None, None, None
        warned = False
        if recovery_id is None and not (self.auth_check or self.launch_builder):
            if (decision or {}).get('route') == STORED_OAUTH:
                monthly_expected = account.get('email')  # The parent's own monthly sign-in, verified before spawn.
            else:
                try:
                    credential = capture_launch_credential(account['label'])
                except AnnualCredentialUnavailable as unavailable:
                    monthly_expected = unavailable.expected_email
                    warned = True
        elif recovery_id is not None:
            recovery = self.store.get('recoveries', sid, recovery_id)
            if ((recovery or {}).get('expiry', {}).get('binding') or {}).get('mode') == ANNUAL_OAUTH:
                monthly_expected = account.get('email')
                monthly_binding, basis, _ = self.login_observer(account, STORED_OAUTH)
                if not monthly_expected or not monthly_binding or basis:
                    raise RuntimeError('The chosen monthly recovery route no longer has its verified grant.')
        public = ({'mode': ANNUAL_OAUTH, 'label': credential.label, 'revision': credential.revision}
                  if credential else {'mode': STORED_OAUTH, 'label': account['label'], 'revision': None}
                  if monthly_expected else None)
        admission_id = secrets.token_urlsafe(24)
        self.account_admissions[admission_id] = (sid, dict(account), decision, recovery_id,
                                                 credential, monthly_expected, monthly_binding, warned)
        return {'admission_id': admission_id, 'account': dict(account),
                **({'credential_binding': public} if public else {}),
                **({'admission_warning': _annual_fallback_warning(account['label'])} if warned else {}),
                **({'fork_login': decision} if decision is not None else {})}

    # @beacon[
    #   id=opc@Host.expiry_peer,
    #   slice_labels=opc-claude-seats,opc-claude-restart,
    #   kind=ast,
    #   comment=The peer a login-expiry recovery resumes on: accounts.recovery_peer off the loop over the Catalog's quota candidates (each login's 4 newest frames) with every live session overlaid. While the Catalog builds its cards or repairs any it cannot vouch for it waits for it to serve (catalog_built, as v1 list does): no whole-history read or hold, the loop runs on, and cards not yet built never read as no healthy peer. Only a stand-in host with no Catalog reads the old inventory.,
    # ]
    async def expiry_peer(self, failed):
        """The peer a login-expiry recovery resumes on (``Supervisor.execute``), chosen off-loop by
        ``accounts.recovery_peer`` from local quota evidence only: the Catalog's quota candidates (contract rev 1 §4,
        item 78: each login's 4 newest frames, all its ``quota_snapshot`` can choose from) with each live session as
        this core holds it. Asked while the Catalog builds its cards, repairs another writer's records or repairs a
        card whose write failed, it waits for the Catalog to serve, as v1 ``list`` does (:meth:`catalog_built`;
        Audit 1 F3 [ap:LMESYF]): the whole history is never read or held, the loop runs on meanwhile, and cards not
        built yet are never read as "no healthy authorized peer". A Catalog not serving with nothing owed (a batch
        open on this core, a Catalog held not ready) keeps it waiting too: with a Catalog attached the old path's
        inventory is never its answer. A host that starts stopping mid-wait refuses, as :meth:`catalog_built` does
        (its launch would refuse the resume). Only a stand-in host with no Catalog (a test's) reads the old path."""
        from .accounts import ANNUAL_OAUTH, known_login_expiry, recovery_peer
        if getattr(self, 'catalog', None) is None:  # a stand-in host: no Catalog, so the old path is all it has
            rows = {sid: record for sid, record, _ in self.store.cached_sessions()}
        else:
            while (built := await self.catalog_built()) is None:
                await asyncio.sleep(CATALOG_WAIT_SECONDS)
            rows = {row.get('native_uuid'): row for row in built.answer('quota', {})['stored']}
        rows.update((sid, session.record) for sid, session in self.sessions.items())
        frames = [{k: row.get(k) for k in ('execution_id', 'last_rate_limit_info', 'last_rate_limit_account',
                                           'last_rate_limit_at', 'last_rate_limit_cursor')}
                  for row in rows.values() if row.get('last_rate_limit_info')
                  and (row.get('credential_binding') or {}).get('mode') != ANNUAL_OAUTH]
        return await asyncio.to_thread(recovery_peer, failed, frames, now=self.supervisor.clock(),
                                       expiry_lookup=lambda binding: known_login_expiry(binding, root=self.root))

    def check_expiry_admission(self, sid, rid, old, resume, peer):
        """The ticket admits only a replacement for this still-exact, proved-gone failure."""
        from .accounts import same_login_folder

        recovery = self.store.get('recoveries', sid, rid)
        if (not resume or not old or not owner_proved_gone(old) or not recovery or recovery['status'] != 'claimed'
                or not self.supervisor.expiry_matches(old, recovery)):
            raise RuntimeError('the failed login generation is no longer current')
        expected = recovery['expiry']['binding']
        if not self.supervisor.expiry_binding_matches(old, expected):
            raise RuntimeError('the failed login grant changed before same UUID admission')
        if not same_login_folder(peer):
            raise RuntimeError('the recovery peer no longer holds the admitted Max login')

    def _prepare_test_config_dir(self, account, *, use_stored_oauth: bool) -> Path:
        """Prepare an isolated test-host Claude config folder with its own private projects/ directory.

        Never symlinks projects/ to ~/.claude/projects/; copies read-only credential/state snapshots
        from the admitted account into the isolated folder so production ~/.claude* files stay untouched.
        """
        cfg = private_dir(self.test_config_dir)
        projects = cfg / 'projects'
        if projects.is_symlink():
            raise ValueError(f'{projects}: isolated test projects directory must not be a symlink')
        private_dir(projects)
        source_dir = (Path(account['config_dir']).expanduser() if account.get('config_dir')
                      else (Path.home() / '.claude'))
        source_state = (Path(account['config_dir']).expanduser() / '.claude.json'
                        if account.get('config_dir') else (Path.home() / '.claude.json'))
        if use_stored_oauth:
            src_cred = source_dir / '.credentials.json'
            dst_cred = cfg / '.credentials.json'
            if src_cred.is_file() and not dst_cred.exists():
                private_file(dst_cred, src_cred.read_bytes())
        dst_state = cfg / '.claude.json'
        if source_state.is_file() and not dst_state.exists():
            private_file(dst_state, source_state.read_bytes())
        return cfg

    # @beacon[
    #   id=opc@Host.launch,
    #   slice_labels=opc-claude-seats,opc-claude-host-sessions,
    #   kind=ast,
    #   comment=Consume the existing UUID ticket once. Under the launch lock catalog.check_launch judges optional preconditions first (contract rev 1 §5; K0 judges none). Preflight and both native spawn lanes use the ticket's captured annual value or exact stored route; on an isolated non-production test host with test_config_dir, passes an isolated config_dir with private projects/ to build_launch without relaxing launch.sanitize_environment or accounts.account_environment and points native_transcript_path_expected there (B3). Snapshot, single-owner, return-fork proof, and R2 deferred-scope barrier semantics are unchanged.,
    # ]
    async def launch(self, *, native_uuid, cwd, model, effort, system_prompt=None, resume=False,
                     role='worker', agent=None, program=None, socket_handle=None, parent=None,
                     workflowy_url=None, owning_conductor=None, context_target=None, labels=None,
                     fork_from=None, fork_self_binding=None, fork_return_proof=None, admission_id=None,
                     login=None, preconditions=None):
        """``fork_from`` (a ``cc-`` id) launches a fork of that base: a new session with the base's whole
        conversation (``--resume BASE --fork-session --session-id NEW``), built from the base's stored
        snapshot so its prompt, settings and MCP bytes are identical (the prompt cache hit). ``system_prompt``
        may then be omitted (the base's is used); given, it must be the base's. ``fork_self_binding`` (the
        caller's CC_CONTEXT_BINDING) is a Manager forking itself into a worker from inside its own turn
        (``oc_seat quick --fork-self``), or a Conductor doing the same (``oc_seat fork --self``; fork_base checks
        both). ``fork_return_proof`` (spec [ap:1AJIEE] §6.3) is the distinct proof of a return-triggered
        Conductor fork (``oc_seat fork --return-action``): the engine's armed return action's identity facts,
        verified against the store's base record outside the launch-lock section
        (:meth:`verify_return_proof`) and under the lock by fork_base's third branch — never combined with a
        self-binding, never persisted or logged. The fork carries
        the base's stored agent definitions and request environment when its snapshot
        recorded them (build_launch). Tombstones are refused before
        path probes and again after asynchronous auth, never resurrected by an in-flight resume.
        Each new process generation starts task-input coverage before its first stdout frame; old
        generations are never swept here. A pre-process failure preserves
        its registered snapshot/UUID; only a free owner lock proves launch_failed. A possible
        child keeps uncertain ownership, never permission to create a second native owner.
        admission_id binds the client's quota check to this UUID/account/revision; otherwise
        admit_account captures before the first await. Every fork and its resumes use the shared parent-login
        and route rule; self-forks still require their existing proof. Fresh work never inherits this decision.
        A fork's process, and only a fork's, gets the source-alive boundary (claude_headless/fork_notice.py): taken once
        just before a fresh fork's process exists, stored on the record, reused unchanged by every resume, and used only
        while the current binary has passed its proof. A fork from before this has no boundary and keeps today's behaviour."""
        from .launch import build_launch
        from .context import validate_target
        from .accounts import launch_gate, known_login_expiry, LOGIN_RUNBOOK, STORED_OAUTH, ANNUAL_OAUTH
        if self.stopping:
            raise RuntimeError('host stopping; launch not admitted')
        validate_target(context_target)
        labels = validate_labels(labels)
        sid = native_id(native_uuid)
        if role not in ('Manager', 'conductor', 'worker', 'helper', 'base'):
            raise ValueError('explicit supported role required')
        if not Path(cwd).is_absolute() or not Path(cwd).is_dir():
            raise ValueError('operator CWD must be an existing absolute directory')
        if fork_from is not None and resume:
            raise ValueError('a fork is a new session: fork_from never resumes')
        if fork_self_binding is not None and fork_from is None:
            raise ValueError('fork_self_binding belongs to a self-fork (with fork_from)')
        if fork_return_proof is not None:
            if fork_from is None:
                raise ValueError('fork_return_proof belongs to a return fork (with fork_from)')
            if fork_self_binding is not None:
                raise ValueError('fork_return_proof and fork_self_binding are distinct proofs '
                                  '(a return fork is no self-call): give one')
        if system_prompt is None and fork_from is None:
            raise ValueError('system_prompt required')
        if admission_id is None:
            admission_id = self.admit_account(execution_id=sid, fork_from=fork_from,
                fork_self_binding=fork_self_binding, model=model, login=login, resume=resume)['admission_id']
        admitted = self.account_admissions.pop(admission_id, None)
        if admitted is None or admitted[0] != sid:
            raise coded(ValueError('account admission must name this exact launch UUID'), ADMISSION_MISSING)
        account, fork_login, recovery_id, credential, monthly_expected, monthly_binding, warned = admitted[1:]
        if fork_return_proof is not None:
            self.verify_return_proof(fork_from, fork_return_proof)   # outside the launch lock (§6.3)
        async with self.launch_lock, launch_gate(self.root):
            catalog.check_launch(self, {'native_uuid': sid, 'role': role, 'socket_handle': socket_handle, 'resume': resume,
                                        'fork_from': fork_from, 'preconditions': preconditions})  # contract rev 1 §5
            old = self.store.get('sessions', sid)
            if recovery_id:
                self.check_expiry_admission(sid, recovery_id, old, resume, account)
            if resume:
                refuse_archived(old)
            if old and not resume:
                raise coded(RuntimeError('UUID already registered; explicit resume required'), EXECUTION_EXISTS)
            if resume and not old:
                raise ValueError('resume requires an existing host-owned session snapshot')
            if sid in self.sessions and self.sessions[sid].process.returncode is None:
                raise RuntimeError('UUID already has a live owner')
            if old and old.get('process_witness') and witness(old['pid']) == old['process_witness']:
                raise RuntimeError('old PID/start witness still alive; ownership unknown')
            base = None
            if fork_from is not None:
                base = self.fork_base(fork_from, sid=sid, cwd=cwd, role=role, self_binding=fork_self_binding,
                                      return_proof=fork_return_proof)
                base_prompt = (Path(base['run_dir']) / 'prompt.md').read_bytes()
                if system_prompt is None:
                    system_prompt = base_prompt.decode('utf-8')
                elif system_prompt.encode() != base_prompt:
                    raise ValueError("a fork keeps its base's system prompt (the prompt cache hit needs it)")
            elif old and old.get('forked_from') and self.empty_conversation_proved(sid, old):
                # A fork has no transcript before its first message (Part A, T9): an unstarted fork whose
                # process ended is forked from its base again, never restarted with an empty history.
                base = self.fork_base(old['forked_from'], sid=sid, cwd=cwd, role=role)
            # Line R2 (clarification 134(2)(ii), [ap:BQKQDF] 139): under group sync the launch's new directories and files
            # (its own and the builder's) are made with no sync on the core's thread, and the round its barrier before
            # the spawn waits for syncs them, then the log; inline, store's and the builder's own, synced at once.
            group = self.syncer
            make_dir, make_file = ((group.private_dir, group.private_file) if group is not None
                                   else (private_dir, private_file))
            directory = make_dir(self.root / sid)
            lock_fd = owner_lock(directory / 'owner.lock')
            process = None
            try:
                if base is not None and not self.launch_builder:
                    for filename, hash_key in (('settings.json', 'settings_sha256'), ('mcp.json', 'mcp_sha256')):
                        expected = base.get('launch', {}).get(hash_key)
                        if not expected or hashlib.sha256((Path(base['run_dir']) / filename).read_bytes()).hexdigest() != expected:
                            raise ValueError("the base's stored configuration hash differs; nothing forked")
                if old:
                    # U03 resumes only the exact launch snapshot; no new prompt/config.
                    for key, value in {'cwd': cwd, 'requested_model': model,
                                       'requested_effort': effort, 'role': role}.items():
                        if old.get(key) != value:
                            raise ValueError('resume requires same launch choices')
                    if hashlib.sha256(system_prompt.encode()).hexdigest() != old['prompt_sha256']:
                        raise ValueError('resume requires original system prompt')
                    if not self.launch_builder:
                        for filename, hash_key in (('settings.json', 'settings_sha256'), ('mcp.json', 'mcp_sha256')):
                            expected = old.get('launch', {}).get(hash_key)
                            if not expected or hashlib.sha256((Path(old['run_dir']) / filename).read_bytes()).hexdigest() != expected:
                                raise ValueError('stored resume configuration hash differs; input withheld')
                    for key, supplied in {'agent': agent, 'program': program, 'socket': socket_handle,
                                            'parent': parent, 'owning_conductor': owning_conductor}.items():
                        if supplied is not None and supplied != old.get(key):
                            raise ValueError('resume cannot change execution provenance')
                    agent, program = old.get('agent'), old.get('program')
                    socket_handle, parent = old.get('socket'), old.get('parent')
                    owning_conductor = old.get('owning_conductor')
                    if context_target is not None and context_target != old.get('context_target'):
                        raise ValueError('resume cannot change context target')
                    context_target = old.get('context_target')
                    if labels is not None and labels != old.get('labels'):
                        raise ValueError('resume cannot change execution labels')
                    labels = old.get('labels')
                before = None
                route_kwargs = {}
                launch_account = account
                if self.test_config_dir is not None:
                    self._prepare_test_config_dir(account, use_stored_oauth=credential is None)
                    launch_account = {**account, 'config_dir': str(self.test_config_dir)}
                if credential is not None:
                    route_kwargs = {'annual_credential': credential}
                    auth = await subscription_preflight(account, **route_kwargs)
                else:
                    before, _, _ = self.login_observer(account, STORED_OAUTH)
                    auth = await self.auth_check() if self.auth_check else await subscription_preflight(account,
                        **({'monthly_expected': monthly_expected} if monthly_expected else {}))
                    if monthly_expected is not None:
                        route_kwargs = {'verified_monthly': True}
                stdio = await self.prove_stdio()
                fork_proof = await self.prove_fork_notice() if base is not None or (old or {}).get('forked_from') else None
                if self.stopping:
                    raise RuntimeError('host stopping; launch not admitted')
                if old:
                    refuse_archived(self.store.get('sessions', sid))
                if recovery_id:
                    self.check_expiry_admission(sid, recovery_id, self.store.get('sessions', sid), resume, account)
                if base:
                    refuse_archived(self.store.get('sessions', base['native_uuid']))
                laps = group.laps() if group is not None else syncer.NO_LAPS  # 134(2)(iii): this step by part
                generation = old['generation'] + 1 if old else 1
                run_dir = make_dir(directory / f'g{generation:06d}')
                # A fork (or a re-fork) is built from the stored snapshot: the base's, or its own unstarted one.
                fork_kwargs = ({'fork_from': base['native_uuid'], 'snapshot_source': (old or base)['run_dir']}
                               if base is not None else {})
                laps.lap('pre_builder')
                spec = (self.launch_builder or build_launch)(run_dir, native_uuid=sid, cwd=cwd,
                    model=model, effort=effort, system_prompt=system_prompt, resume=resume and base is None,
                    workflowy_url=workflowy_url,
                    **({'role': role, 'account': launch_account, **({'snapshot_source': old['run_dir']} if old else {}), **fork_kwargs}
                       if not self.launch_builder else {}), **route_kwargs,
                    **({'write': group.write_private} if group is not None else {}))
                laps.lap('builder')
                if base is not None and old:
                    spec['safe']['resume_strategy'] = 're-fork: an unstarted fork forked from its base again'
                elif (old and not self.launch_builder and '--resume' in spec['argv'] and
                        self.empty_conversation_proved(sid, old)):
                    # Native --resume refuses a UUID that never had a turn (no transcript file).
                    # Restore that provably EMPTY registered conversation with the same UUID,
                    # original snapshots and new host generation, never a history-loss fallback.
                    index = spec['argv'].index('--resume')
                    spec['argv'][index] = '--session-id'
                    spec['safe']['argv'] = list(spec['argv'])
                    spec['safe']['resume_strategy'] = 'same-uuid empty registered conversation'
                # Config carries literal env references so it stays byte-identical on resume;
                # the callback capability rotates each generation and never enters raw launch logs.
                context_binding = secrets.token_urlsafe(32)
                spec['env'].update(CC_CONTEXT_EXECUTION_ID='cc-' + sid,
                    CC_CONTEXT_BINDING=context_binding, CC_CONTEXT_HOST_SOCKET=str(self.socket_path))
                fork_fields = {}
                if fork_proof is not None:
                    boundary = boundary_now() if base is not None else old.get('fork_boundary_at')
                    if boundary and fork_proof['ok']:
                        spec['env'][SOURCE_ALIVE_ENV] = source_alive_value(sid, boundary)
                    fork_fields = {'fork_boundary_at': boundary, 'fork_notice': {
                        'state': 'no_boundary' if not boundary else 'on' if fork_proof['ok'] else 'off',
                        'reason': fork_proof['reason'], 'claude_code_version': auth.get('cli_version'),
                        'fresh': base is not None}}
                snapshot = old or base   # a resume's own previous generation, or a fresh fork's base
                if snapshot:
                    endpoint_change = None
                    for name in ('settings.json', 'mcp.json', 'prompt.md'):
                        prior = Path(snapshot['run_dir']) / name
                        current = run_dir / name
                        if prior.read_bytes() != current.read_bytes():
                            if name == 'mcp.json' and not self.launch_builder:
                                from .launch import context_mcp_script, mcp_url_only_change
                                migration = mcp_url_only_change(prior.read_bytes(), current.read_bytes())
                                script_ok = (not migration.get('context_script_changed') or
                                             migration.get('current_context_script') == context_mcp_script())
                                if (migration.get('url_only') and
                                        migration.get('current_url') == spec['safe'].get('workflowy_url') and
                                        script_ok):
                                    endpoint_change = migration
                                    continue
                            raise ValueError("fork configuration differs from the base's snapshot" if not old else
                                             'resume configuration differs; explicit U04 correction required')
                    if endpoint_change:
                        event_kind = ('workflowy_endpoint_reresolved'
                                      if endpoint_change.get('previous_url') != endpoint_change.get('current_url')
                                      else 'context_tool_rebound')
                        self.store.event(sid, generation, event_kind,
                            {**endpoint_change, 'source': spec['safe'].get('workflowy_url_source'),
                                'all_other_snapshot_bytes': 'identical',
                                'prior_generation': old['generation'] if old else None,
                                **({} if old else {'fork_base': 'cc-' + base['native_uuid']})})
                # The preflight alone cannot identify the spawned credential. A profile or a
                # future transport can override the stored lane; leave that witness unknown.
                profile = spec.get('profile') or {}
                profile_env = profile.get('env') or {}
                child_env = spec['env']
                overrides = {'ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'ANTHROPIC_BASE_URL',
                             'ANTHROPIC_CUSTOM_HEADERS', 'CLAUDE_CODE_OAUTH_TOKEN', 'CLAUDE_CODE_OAUTH_REFRESH_TOKEN',
                             'CLAUDE_SECURESTORAGE_CONFIG_DIR', 'CLAUDE_CODE_API_KEY_HELPER',
                             'CLAUDE_CODE_BARE', 'CLAUDE_CODE_SIMPLE'}
                auth_override = (profile.get('apiKeyHelper') or any(
                    name in overrides or name.startswith('CLAUDE_CODE_USE_') for name in child_env.keys() | profile_env.keys()))
                binding = ({'mode': ANNUAL_OAUTH, 'label': credential.label, 'revision': credential.revision,
                            'config_dir': account['config_dir'],
                            'identity': auth['expected_identity'] if auth['native_identity'] == 'matches' else None}
                           if credential is not None else None)
                if (before and auth.get('authMethod') == 'claude.ai' and not auth_override
                        and 'CLAUDE_CONFIG_DIR' not in profile_env
                        and child_env.get('CLAUDE_CONFIG_DIR') == launch_account['config_dir']):
                    after, basis, _ = self.login_observer(account, STORED_OAUTH)
                    if after == before:
                        binding = after
                        if basis or known_login_expiry(binding, db=self.store.db):
                            raise RuntimeError(f"Max-only launch refused: Claude {binding['label']}: native sign-in "
                                               f"ended; renew now. Steps: {LOGIN_RUNBOOK}")
                if monthly_binding is not None and binding != monthly_binding:
                    raise RuntimeError('The exact monthly recovery grant changed before spawn.')
                make_file(run_dir / 'launch.json', json.dumps(spec['safe'], indent=2).encode())
                if role == 'Manager':
                    from .manager import publish_manager_prompt
                    publish_manager_prompt(system_prompt, self.root / 'manager-prompt-latest.md')
                pending_recovery = (old or {}).get('pending_recovery')
                if pending_recovery and not recovery_id:
                    action = self.store.get('recoveries', sid, pending_recovery)
                    if (action or {}).get('reason') == 'login_expiry':
                        pending_recovery = None  # an explicit replacement does not inherit the old failure's claim
                record = {'execution_id': 'cc-' + sid, 'native_uuid': sid, 'backend': 'claude',
                    'generation': generation, 'role': role, 'agent': agent, 'program': program,
                    'socket': socket_handle, 'parent': parent, 'cwd': cwd,
                    'labels': labels, 'account': {key: account.get(key) for key in
                        ('label', 'config_dir', 'identity', 'epoch')},
                    **({'credential_binding': binding} if binding else {}),
                    **({'admission_warning': _annual_fallback_warning(account['label'])} if warned else {}),
                    **({'fork_login': fork_login} if fork_login is not None else {}),
                    # A fork's provenance: its base, and the base's last completed call when it was forked (what
                    # its first call should read from the cache); its own first call is kept as it completes.
                    'forked_from': 'cc-' + base['native_uuid'] if base is not None else (old or {}).get('forked_from'),
                    'fork_base_call': fork_call(base) if base is not None else (old or {}).get('fork_base_call'),
                    'fork_first_call': None if base is not None else (old or {}).get('fork_first_call'),
                    'first_launched_at': (old or {}).get('first_launched_at') or time.time(),
                    'last_input_uuid': (old or {}).get('last_input_uuid'),
                    'last_input_at': (old or {}).get('last_input_at'),
                    'context_target': context_target,
                    'context_generation_started_at': time.time(),
                    'context_binding_sha256': hashlib.sha256(context_binding.encode()).hexdigest(),
                    'owning_conductor': owning_conductor,
                    'requested_model': model, 'requested_effort': effort, 'actual_model': None,
                    'actual_effort': None, 'auth': auth, 'run_dir': str(run_dir),
                    'state': 'launching', 'owner': 'host', 'initialized': False,
                    'workflowy_readiness_required': bool(spec['safe'].get('workflowy_url')),
                    'workflowy_ready': False,
                    'pending_message_uuids': [r['message_uuid'] for r in self.store.receipts(sid)
                                                if not r.get('completed') and not released_receipt(r)], 'launch': spec['safe'],
                    'last_activity_at': self.supervisor.clock(), 'setting_control_pending': True,
                    # A resume starts a fresh native generation; the old generation's retry and
                    # background markers are dead evidence and are never copied into it.
                    'background_tasks': {}, 'background_unsettled': False, 'native_wake_pending': False,
                    'background_level_known': False, 'settled_since': None, 'native_session_state': 'unknown',
                    'native_state_required': (not bool(self.launch_builder) or
                        bool(spec['safe'].get('collector_envelope'))),
                    'pending_native_requests': {}, 'pending_control_requests': [],
                    'pending_recovery': pending_recovery,
                    'pending_escalations': (old or {}).get('pending_escalations', []),
                    'recovery_attempt_failed': (old or {}).get('recovery_attempt_failed', False),
                    'holds': copy.deepcopy((old or {}).get('holds') or []),
                    'items': copy.deepcopy((old or {}).get('items') or []),
                    'prompt_sha256': hashlib.sha256(system_prompt.encode()).hexdigest(),
                    'native_transcript_path_expected': str(
                        ((self.test_config_dir / 'projects') if self.test_config_dir is not None
                         else (Path.home() / '.claude/projects')) /
                        re.sub(r'[^a-zA-Z0-9]', '-', cwd) / (sid + '.jsonl')),
                    # Whether this generation's Glob honours .gitignore (its settings env says
                    # CLAUDE_CODE_GLOB_NO_IGNORE=false: launch.FORCED_PROFILE_ENV on a fresh launch; a resume
                    # keeps its stored profile, which may predate it). The root-search guard reads it.
                    'glob_honours_gitignore': ((spec.get('profile') or {}).get('env') or {}).get(
                        GLOB_IGNORE_ENV) == 'false', **fork_fields}
                if (stdio or {}).get('ok'):
                    record['channels'] = 1
                elif stdio is not None:
                    record['channels_off_reason'] = stdio.get('reason') or 'stdio proof unavailable'
                # P5 §5.2: an environment name the child rule dropped that no `env` entry accounts for. Outside any
                # transaction (the journal below opens the launch's own), so the write is its own and confirms at once;
                # the version is stamped only after initialize, so it is None at launch.
                for dropped in spec['safe'].get('removed_env_names') or ():
                    owner = native_surface.env_runtime(dropped) if isinstance(dropped, str) else None
                    if owner is not None and not native_surface.known(owner, 'env', dropped):
                        self.native_register.observe(owner, 'env', dropped, effect='dropped', session=sid,
                                                     version=record.get('native_cli_version'))
                # Line R2 (ruling [ap:IYPVIN] 4, R2.5 rule 3): the launch's journal is one deferred scope with no await,
                # and no process (either lane) is started before the barrier says it is on disk.
                with self.store.deferred():
                    self.store.put('sessions', sid, record)
                    with self.store.batch():
                        self.store.mark_task_inputs_complete(sid, generation)
                        self.store.event(sid, generation, 'launch_intent', {'execution_id': 'cc-' + sid})
                laps.lap('post_builder')
                if self.syncer is not None:
                    await self.syncer.durable()  # the journal and the files and directories made above, on disk
                laps.begin()
                if record.get('channels') == 1:
                    try:
                        process = channels.spawn(spec['argv'], run_dir=run_dir, cwd=cwd, env=spec['env'], lock_fd=lock_fd,
                                                 **laps.spawn())
                        laps.lap('spawn')
                    except channels.SetupError as error:
                        record.pop('channels')
                        record['channels_off_reason'] = f'channel setup failed: {type(error.__cause__).__name__}'
                        self.store.put('sessions', sid, record)  # lane correction still BEFORE spawn
                if process is None:
                    process = await asyncio.create_subprocess_exec(*spec['argv'], cwd=cwd, env=spec['env'],
                        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE, pass_fds=(lock_fd,), start_new_session=True)
                    laps.begin()  # the pipe lane's spawn is a step of its own: not timed
                record.update(pid=process.pid, process_witness=witness(process.pid), state='initializing')
                session = NativeSession(self, record, process, lock_fd)
                from .launch import BEARER_ENV
                session.workflowy_bearer = spec['env'].get(BEARER_ENV)
                self.sessions[sid] = session
                # Line R2: the started process's journal, deferred with no await; the caller hears of the launch
                # only after the barrier (the initialize control's bytes wait at the writer's own).
                with self.store.deferred():
                    session.update()
                    session.event('process_started', {'pid': process.pid, 'process_witness': record['process_witness']})
                    if warned:
                        self.supervisor.incident(record, 'annual_capture_unavailable', 'record_only',
                            detail={'label': account['label'], 'warning': record['admission_warning']}, attention=True)
                    session.start()
                    record['root_search_hook'] = fresh_root_search_witness(record['generation'])
                    record['initialize_request_id'] = session.control('initialize', {'hooks': INITIALIZE_HOOKS})['request_id']
                    session.update()
                    self.warn_stdio(record, stdio)
                laps.lap('post_spawn')
                laps.done()
                if self.syncer is not None:
                    await self.syncer.durable()
                return record
            except BaseException as error:
                if process is None:
                    os.close(lock_fd)
                else:
                    # Do not kill/retry a possibly running CLI after durable state failure.
                    # If normal drains weren't started yet, keep both pipes drained.
                    if sid not in self.sessions:
                        record.update(pid=process.pid, process_witness=witness(process.pid), state='ownership_unknown')
                        session = NativeSession(self, record, process, lock_fd)
                        self.sessions[sid] = session
                        session.failed_storage(RuntimeError('launch journaling failed'))
                        session.start()
                    else:
                        self.sessions[sid].failed_storage(error)
                if (not isinstance(error, asyncio.CancelledError) and
                        not (self.store.get('sessions', sid) or {}).get('archived')):
                    prior = self.store.get('sessions', sid) or {'native_uuid': sid, 'generation': 0,
                        'execution_id': 'cc-' + sid, 'state': 'launch_failed', 'owner': 'gone', 'initialized': False,
                        'role': role, 'parent': parent, 'owning_conductor': owning_conductor,
                        'program': program, 'socket': socket_handle, 'labels': labels,
                        'last_activity_at': self.supervisor.clock()}  # so the list window can age it out
                    if process is None and prior.get('state') == 'launching' and not prior.get('process_witness'):
                        try:
                            probe = owner_lock(directory / 'owner.lock')
                        except RuntimeError:
                            prior.update(owner='unknown', state='ownership_unknown')
                        else:
                            os.close(probe)
                            prior.update(owner='gone', state='launch_failed', launch_failure=type(error).__name__)
                        self.store.put('sessions', sid, prior)
                    self.supervisor.incident(prior, 'launch_failure', 'alert_no_retry',
                        detail={'failure': type(error).__name__, 'automatic_respawn': False}, attention=True)
                raise

    async def prove_fork_notice(self):
        """This binary's fork_notice.probe verdict, kept until the launcher's target changes; None with no probe."""
        if self.fork_probe is None:
            return None
        from .launch import CLI
        identity = binary_identity(CLI)
        if identity is None or (self.fork_notice_proof or {}).get('identity') != identity:
            self.fork_notice_proof = {**await self.fork_probe(CLI), 'identity': identity}
        return self.fork_notice_proof

    # @beacon[
    #   id=opc@Host.prove_stdio,
    #   slice_labels=opc-claude-seats,
    #   kind=ast,
    #   comment=Under the existing launch lock, compare binary_identity before every generation and prove only a changed target; keep the bounded verdict in memory, including unavailable identity, and convert every failed/slow/unavailable check to pipe fallback, never a launch refusal or version rule.,
    # ]
    async def prove_stdio(self):
        """One memory-only proof per binary identity per host; synthetic hosts keep their injected proof or pipes."""
        if self.stdio_probe is None:
            return self.stdio_proof
        from .launch import CLI
        try:
            identity = binary_identity(CLI)
        except Exception:
            identity = None
        if identity is None:
            self.stdio_proof = {'ok': False, 'reason': 'installed binary identity is unavailable', 'identity': None}
            return self.stdio_proof
        if self.stdio_proof is None or self.stdio_proof.get('identity') != identity:
            try:
                verdict = await asyncio.wait_for(self.stdio_probe(CLI), STDIO_PROBE_BUDGET_SECONDS)
                if not isinstance(verdict, dict) or type(verdict.get('ok')) is not bool:
                    raise ValueError('stdio check did not return a verdict')
                ok = verdict['ok']
                reason = None if ok else (verdict.get('reason') or 'stdio proof unavailable')
                if not ok and not isinstance(reason, str):
                    reason = 'stdio check returned an unavailable reason'
            except asyncio.TimeoutError:
                ok, reason = False, f'its stdio check did not finish in {STDIO_PROBE_BUDGET_SECONDS:g} s'
            except Exception as error:
                ok, reason = False, f'its stdio check could not run ({type(error).__name__})'
            self.stdio_proof = {'ok': ok, 'reason': reason, 'identity': identity}
        return self.stdio_proof

    # @beacon[
    #   id=opc@Host.warn_stdio,
    #   slice_labels=opc-claude-seats,
    #   kind=ast,
    #   comment=One warning-only Dan incident per failed binary identity, deduped through existing incidents across host starts and memory within a host; never stores a launch verdict or refuses the normal pipe fallback if alert publication fails.,
    # ]
    def warn_stdio(self, record, proof):
        """One existing nonblocking incident per failed binary identity, addressed to Dan, never a launch gate."""
        if proof is None or proof.get('ok'):
            return
        try:
            key = 'stdio-probe-' + hashlib.sha256(json.dumps(proof.get('identity')).encode()).hexdigest()
            if key in self.stdio_warned:
                return
            # Existing incident rows dedupe the alert across hosts too; they never authorize a launch verdict.
            if not self.store.db.execute('SELECT 1 FROM incidents WHERE rid=? LIMIT 1', (key,)).fetchone():
                self.supervisor.incident(record, 'stdio_probe_failed', 'escalate', attention=True, key=key,
                    detail={'reason': proof.get('reason'), 'binary_identity': proof.get('identity'),
                            'transport': 'pipes', 'execution_action': 'none; launch continues on pipes'})
            self.stdio_warned.add(key)
        except Exception:
            pass  # health and channels_off_reason still disclose it; an optional alert never refuses launch

    # @beacon[
    #   id=opc@Host.resume_snapshot,
    #   slice_labels=opc-claude-seats,
    #   kind=ast,
    #   comment=Resume the exact stored snapshot through the sole launch owner. Ordinary resumes capture the selected annual revision while retaining the same default and fork affinity rules; an exact expiry ticket alone pins stored OAuth.,
    # ]
    async def resume_snapshot(self, execution_id, admission_id=None):
        """Resume the exact snapshot: a Manager fork keeps its own login with room, others keep the default."""
        old = self.state(execution_id)
        refuse_archived(old)
        if not old.get('run_dir') or not (Path(old['run_dir']) / 'prompt.md').is_file():
            raise ValueError('its stored run directory is gone (pruned?), so this conversation cannot be resumed; '
                             'start a fresh session')
        return await self.launch(native_uuid=old['native_uuid'], cwd=old['cwd'],
            model=old['requested_model'], effort=old['requested_effort'],
            system_prompt=(Path(old['run_dir']) / 'prompt.md').read_bytes().decode('utf-8'),
            resume=True, role=old['role'], agent=old.get('agent'), program=old.get('program'),
            socket_handle=old.get('socket'), parent=old.get('parent'), owning_conductor=old.get('owning_conductor'),
            labels=old.get('labels'), admission_id=admission_id)

    # @beacon[
    #   id=opc@Host.empty_conversation_proved,
    #   slice_labels=opc-basic,
    #   kind=ast,
    #   comment=Allows same-UUID genesis only when the complete host journal proves no accepted message or native turn ever existed; never infer emptiness from missing native history.,
    # ]
    def empty_conversation_proved(self, sid, record):
        """Only the completely witnessed absence of any turn allows same-UUID genesis.

        Never use missing native files as proof: a deleted/lost worked transcript must fail.
        """
        if (self.store.receipts(sid) or record.get('protocol_attention') or
                record.get('infrastructure_error') or record.get('last_assistant_cursor') or
                record.get('last_result_cursor') or record.get('pending_escalations')):
            return False
        for row in self.store.db.execute('SELECT kind, detail FROM events WHERE sid=?', (sid,)):
            if row['kind'] in ('raw_reconciliation_gap', 'malformed_frame', 'unknown_frame', 'unsupported_frame'):
                return False
            detail = json.loads(row['detail'] or '{}')
            if row['kind'] == 'native_frame' and detail.get('type') in (
                    'user', 'assistant', 'result', 'stream_event', 'command_lifecycle'):
                return False
        return True

    # @beacon[
    #   id=opc@Host.reconnect,
    #   slice_labels=opc-basic,opc-claude-host-sessions,
    #   kind=ast,
    #   comment=Idempotent exact-conversation transport restoration under the shared reconnect_blockers rule; a tombstone refuses with its History key before role or path checks; a proved-gone owner's dead-generation markers and uncertain inputs are released with a logged incident, never replayed; a live owner is reused.,
    # ]
    async def reconnect(self, *, execution_id, generation):
        sid = native_id(execution_id)
        lock = self.reconnect_locks.setdefault(sid, asyncio.Lock())
        async with lock:
            old = self.state(sid)
            refuse_archived(old)
            if old.get('role') != 'Manager':
                raise ValueError('pane reconnect is registered Manager-only')
            if type(generation) is not int or generation < 1 or generation > old['generation']:
                raise ValueError('invalid expected conversation generation')
            session = self.sessions.get(sid)
            if session and session.process.returncode is None:
                # Collection uses the same per-process Send gate. Wait until it either abandons
                # collection or queues EOF; never reuse a transport already closing its input.
                async with session.command_lock:
                    if session.record['state'] not in ('input_closing', 'exited_draining', 'exited'):
                        return self.state(sid)
                while session.record.get('owner') != 'gone':
                    if session.infrastructure_error:
                        raise RuntimeError('old transport drain is uncertain; reconnect withheld')
                    if (session.process.returncode is None and
                            session.record.get('state') not in ('input_closing', 'exited_draining', 'exited')):
                        return self.state(sid)  # writer revoked EOF after observing new native work
                    await asyncio.sleep(.05)
                old = self.state(sid)
            if session and session.record.get('owner') != 'gone':
                raise RuntimeError('its previous Claude process is still draining its output; wait a moment and Send again.')
            from .settlement import DEAD_GENERATION_HOLDS, reconnect_blockers
            recovery = (self.store.get('recoveries', sid, old['pending_recovery'])
                        if old.get('pending_recovery') else None)
            action = self.supervisor.actions.get(('cc-' + sid, (recovery or {}).get('recovery_id')))
            blockers = reconnect_blockers(old, policy=RECONNECT_POLICY,
                witness_alive=bool(old.get('process_witness') and witness(old['pid']) == old['process_witness']),
                recovery_status='claimed' if action is not None and not action.done() else (recovery or {}).get('status'))
            if blockers:
                raise RuntimeError(blockers[0])
            if generation != old['generation']:
                raise RuntimeError('conversation changed and is no longer live; select its current generation')
            # The old owner is proved gone (witness absent, drains settled; launch reacquires the
            # UUID lock). What the dead generation left behind is evidence, never a hold: its
            # uncertain inputs stay uncertain and are never replayed, but a new process can never
            # answer them, so they no longer gate the new generation's Send.
            released = {key: old.get(key) for key in DEAD_GENERATION_HOLDS if old.get(key)}
            uncertain = []
            for receipt in self.store.receipts(sid):
                if not receipt.get('completed') and not released_receipt(receipt):
                    receipt['released_by_reconnect'] = {'from_generation': old['generation'], 'at': time.time(),
                        'effects': 'uncertain; inspect the transcript before relying on or repeating it'}
                    self.store.put('receipts', sid, receipt, receipt['message_uuid'])
                    uncertain.append(receipt['message_uuid'])
            if recovery and recovery.get('status') == 'scheduled':
                # Dan's own next message replaces the automatic generic `continue`; two inputs
                # would race. The recovery stays in the journal with this disposition.
                recovery.update(status='cancelled', operator_disposition=(
                    "superseded: Dan's Send reconnected the conversation and carries his next message"))
                self.store.put('recoveries', sid, recovery, recovery['recovery_id'])
                stored = self.store.get('sessions', sid)
                stored['pending_recovery'] = None
                self.store.put('sessions', sid, stored)
                if session is not None:
                    session.record['pending_recovery'] = None
                released['pending_recovery'] = recovery['recovery_id']
            if released or uncertain:
                self.supervisor.incident(self.state(sid), 'dead_generation_holds_released', 'retain',
                    detail={'reason': 'reconnect: the previous process is proved gone, so these markers '
                                      'describe it and no longer gate the conversation',
                            'released': released, 'uncertain_message_uuids': uncertain,
                            'message_replayed': False})
            row = await self.resume_snapshot(sid)
            session = self.sessions[sid]
            session.event('conversation_reconnected', {'expected_generation': generation,
                'generation': row['generation'], 'message_replayed': False,
                'released_dead_generation_holds': sorted(released), 'uncertain_message_uuids': uncertain})
            return row

    # @beacon[
    #   id=opc@Host.recheck_orphans,
    #   slice_labels=opc-basic,
    #   kind=ast,
    #   comment=Reobserves orphan PID/start witnesses and inherited UUID locks, one record at a time (a bad record is that record's supervision failure, never a host-wide one); the orphans are found by the cards' ownership_unknown index while the Catalog serves (the record cache otherwise) and only they are read; proved absence takes the ended path (a channels generation drains through adoption) and the one proved-loss classifier, never a mark with nothing scheduled; prior evidence is retained.,
    # ]
    def recheck_orphans(self):
        # Each orphan gets its own copy: recheck_orphan updates the record before writing it.
        orphans = []
        for sid in self.cards_where("state='ownership_unknown'"):
            if sid not in self.sessions:
                try:
                    record = self.store.get('sessions', sid)
                except (ValueError, TypeError):
                    continue  # undecodable: never rechecked (the inventory omits it), as before
                if record is not None and record.get('state') == 'ownership_unknown':
                    orphans.append(record)
        for record in orphans:
            sid = record.get('native_uuid')
            try:
                self.recheck_orphan(record)
            except Exception as error:
                self.supervisor.session_failure(sid, 'orphan_recheck', error)
            else:
                self.supervisor.session_passed(sid, 'orphan_recheck')

    def recheck_orphan(self, record):
        if not record.get('process_witness') or not record.get('pid'):
            return  # missing identity is not a proved-gone PID/start witness
        sid = record['native_uuid']
        if witness(record['pid']) == record['process_witness']:
            if record.get('channels') == adoption.PROTOCOL and record.get('observation_transition'):
                # recover_frozen_retirements thawed it: set but no longer frozen, so this host can adopt it.
                adoption.takeover(self, record)
                adoption.start(self)
            return
        before = {'owner': record.get('owner'), 'state': record.get('state'),
                  'process_witness': record.get('process_witness')}
        if adoption.takeover(self, record):
            if sid in self.sessions:  # otherwise its UUID lock is still held: the next recheck looks again
                # The ended path of a channels generation: parse to end of file, then the normal exit and classifier.
                self.store.event(sid, record['generation'], 'orphan_owner_proved_gone',
                    {'prior': before, 'lock_free': True, 'effects': 'unchanged; no message replay'})
                adoption.start(self)
                self.changed.set()
            return
        directory = self.root / sid
        fd = None
        if directory.is_dir():
            try:
                fd = owner_lock(directory / 'owner.lock')
            except RuntimeError:
                return
        try:
            record.update(owner='gone', state='exited', orphan_exit_rechecked=True)
            if fd is None:
                record['session_directory_missing'] = True  # no lock file left to hold; never resumable
            with self.store.batch():
                stale = clear_stale_native_markers(record)
                cursor = self.store.event(sid, record['generation'], 'orphan_owner_proved_gone',
                    {'prior': before, 'lock_free': fd is not None, 'session_directory_missing': fd is None,
                        'stale_native_markers': stale, 'effects': 'unchanged; no message replay'})
                self.store.put('sessions', sid, record)
                # Reconstruction escalated "owner unknown" for these inputs; that is answered now, and left
                # open it would hold the recovery below forever (recovery_escalations).
                for iid in list(record.get('pending_escalations') or []):
                    if (self.store.get('incidents', sid, iid) or {}).get('category') == 'ownership_unknown':
                        self.supervisor.resolve_incident(sid, iid, 'the orphan recheck proved its owner gone')
                record = self.store.get('sessions', sid)
                self.reconcile_pending_inputs(record)
                self.classify_ended(record, stale, fd is None, cursor, 'orphan_proved_exit')
            self.changed.set()
        finally:
            if fd is not None:
                os.close(fd)

    # @beacon[
    #   id=opc@Host.lifecycle_tick,
    #   slice_labels=opc-basic,opc-host-core,opc-claude-host-sessions,
    #   kind=ast,
    #   comment=One-second release and storage maintenance pass for both runtimes, including bounded backfill and observer work; never schedules automatic closes or runs a private collector policy.,
    # ]
    async def lifecycle_tick(self):
        if self.stopping:
            return
        from . import close_task
        close_task.release_tick(self)
        if getattr(self, 'antigravity', None) is not None:
            close_task.release_tick(self.antigravity)
        # P5 §5.1: a record whose site's transaction rolled back is healed here, with no new frame.
        self.native_register.flush()
        # Line E (slice 6, [ap:BQKQDF] 89, 95 and 116): the start's notes (and an old-path inventory a test or stand-in
        # filled) live only while the Catalog cannot answer; once it serves with no build or restage owed they go, and
        # the heap pages they freed go back to the system once. That same moment stamps the cards' settled as judged by
        # today's start_settled (settled_stamp, 99(4)(b)), once. The store keeps the live sessions' last writes only.
        window = self.store.inventory is not None or getattr(self, 'start_noted', None) is not None
        unstamped = not getattr(self, 'settled_stamped', True)
        if ((window or unstamped) and self.catalog is not None and self.catalog.serving()
                and self.catalog.unverified() is not None):
            if unstamped:
                self.settled_stamp(None)
            if window:
                self.store.drop_inventory()
                self.start_noted = None
                malloc_trim()
        self.store.keep_live()
        self.channel_storage_tick()
        await self.maintain_working_store()
        antigravity = getattr(self, 'antigravity', None)
        if antigravity is not None:
            antigravity.backfill_tick()  # at most one Neon card a tick, computed off the loop ([ap:NQ6Z23] §6 R2)
            try:
                await antigravity.observer_tick()  # one request a tick to its worker process ([ap:NQ6Z23] §5.6)
            except Exception as error:  # the observer never stops the lifecycle tick; its health names the failure
                antigravity.observer.tick_error = type(error).__name__ + ': ' + str(error)
        now = self.monotonic()
        if now >= self.next_observer_publish:
            self.next_observer_publish = now + OBSERVER_PUBLISH_CADENCE
            self.publish_observer_reports()
        if now >= self.next_orphan_check:
            self.next_orphan_check = now + 60
            self.recheck_orphans()

    # @beacon[
    #   id=opc@Host.channel_storage_tick,
    #   slice_labels=opc-basic,opc-claude-restart,
    #   kind=ast,
    #   comment=One statvfs per one-second lifecycle tick: zero available bytes pauses live channel readers with unknown loss; positive space releases typed SpaceExhausted failures whether the tick or a native read/write noticed full storage first, retrying a failed release on the next tick.,
    # ]
    def channel_storage_tick(self):
        """Observe zero space once per root; release only the existing typed channel disk-full failures."""
        volume = os.statvfs(self.root)
        empty = volume.f_bavail * volume.f_frsize == 0
        for sid, session in list(self.sessions.items()):
            if not isinstance(session.process, channels.Process):
                continue
            if session.record.get('infrastructure_error') == channels.SpaceExhausted.__name__:
                self.disk_full_sessions.add(sid)  # the existing typed error survives a host change
                session.channel_space_loss = True
            if empty:
                if session.process.returncode is None:
                    session.channel_space_loss = True
                if session.process.returncode is None and not session.infrastructure_error:
                    self.disk_full_sessions.add(sid)
                    session.failed_storage(channels.SpaceExhausted(28, 'state filesystem has zero available bytes'))
            elif sid in self.disk_full_sessions:
                try:
                    session.clear_infrastructure_error('state filesystem has available bytes again')
                except Exception as error:
                    session.failed_storage(error)
                else:
                    self.disk_full_sessions.discard(sid)
        self.disk_full_sessions.intersection_update(self.sessions)

    # @beacon[
    #   id=opc@Host.publish_observer_reports,
    #   slice_labels=opc-basic,opc-claude-restart,
    #   kind=ast,
    #   comment=Background publication of observer recovery reports: only the operations the agenda names as due (enabled, unconfirmed, 30 s past their last attempt), each row read by its key; the per-row checks stay exact and one publish task runs per operation. Without an agenda, a SQL filter over every operation row, as before.,
    # ]
    def publish_observer_reports(self):
        """Publication is background bookkeeping, never native work or a switch dependency. Only rows still due are
        read (the agenda's observer_publish entries; without one, OBSERVER_PUBLICATION_DUE over every row); the checks
        below stay exact for each row returned."""
        agenda = getattr(self, 'agenda', None)
        if agenda is None:
            records = self.store.records('observer_recoveries', where=OBSERVER_PUBLICATION_DUE)
        else:
            records = []
            for kind, sid, rid, _ in agenda.due(self.supervisor.clock()):
                if kind == 'observer_publish':
                    record = self.store.get('observer_recoveries', sid, rid)
                    if record is None:
                        agenda.cancel(kind, sid, rid)
                    else:
                        records.append(record)
        for record in records:
            if record.get('publication_enabled') is False or record.get('publication', {}).get('status') == 'confirmed':
                continue
            operation_id = record['operation_id']
            task = self.observer_publications.get(operation_id)
            if task is not None and not task.done():
                continue
            last = record.get('publication', {}).get('last_attempt_at') or 0
            # Reuse the notice queue's outage retry cadence, not an execution deadline.
            if self.supervisor.clock() < last + 30:
                continue
            task = asyncio.create_task(self.observer_recovery.publish(operation_id))
            self.observer_publications[operation_id] = task
            def finished(work, operation_id=operation_id):
                self.observer_publications.pop(operation_id, None)
                try:
                    work.result()
                except (Exception, asyncio.CancelledError):
                    pass  # publisher retains pending/uncertain identity and exact failure
            task.add_done_callback(finished)

    # @beacon[
    #   id=opc@Host.release_ended,
    #   slice_labels=opc-basic,opc-claude-host-sessions,
    #   kind=ast,
    #   comment=Starts the idempotent generation release checklist after journaled owner absence and drains; the census, tasks, channel readers, Syncer watches, registry and owner descriptor are named until released, without deleting evidence.,
    # ]
    def release_ended(self, session):
        """Host.sessions holds live owners only. A session whose process exited, whose drains settled and whose exit
        is journaled (owner gone, no durability failure) is dropped; one with a durability failure stays until
        clear_infrastructure_error completes its exit. Its live-process supervision phases end with it."""
        if (self.sessions.get(session.sid) is not session or session.process.returncode is None
                or session.infrastructure_error or session.record.get('owner') != 'gone'):
            return
        from . import close_task
        asyncio.create_task(close_task.terminal(self, session,
            finished_by=(session.record.get('close') or {}).get('finished_by') or 'natural_exit'))
        for phase in ('silence', 'collection'):
            self.supervisor.session_passed(session.sid, phase)

    async def hold(self, params):
        """Admit a session hold (class tenure, base or stays) under command_lock; survives resume, refuses forgotten (§4.11)."""
        from .card_writer import claude_card
        from .collector import admit_hold_on_record
        if set(params) - {'execution_id', 'class', 'ref', 'expiry', 'decider'}:
            raise ValueError('unexpected hold parameters')
        if 'execution_id' not in params or 'class' not in params or 'ref' not in params:
            raise ValueError('hold requires execution_id, class and ref')
        sid = native_id(params['execution_id'])
        session = self.sessions.get(sid)
        lock = session.command_lock if session is not None else self._hold_locks.setdefault(sid, asyncio.Lock())
        async with lock:
            session = self.sessions.get(sid)
            record = session.record if session is not None else self.store.get('sessions', sid)
            if record is None:
                raise coded(ValueError('unknown exact execution ID'), EXECUTION_NOT_FOUND)
            if record.get('archived'):
                raise coded(RuntimeError('session is forgotten'), 'forgotten')
            now = self.supervisor.clock()
            changed, entry = admit_hold_on_record(
                record, hold_class=params['class'], ref=params['ref'],
                expiry=params.get('expiry'), decider_obj=params.get('decider'), now=now)
            if session is not None:
                session.boundary_mono = self.monotonic()
                session.settled_since = None
                session.update()
                if changed:
                    session.event('hold_admitted', {'hold': entry})
                live = (True, None, session.collection_in_progress, None)
            else:
                record['settled_since'] = None
                self.store.put('sessions', sid, record)
                if changed:
                    self.store.event(sid, record.get('generation', 1), 'hold_admitted', {'hold': entry})
                if getattr(self, 'catalog', None) is not None:
                    self.catalog.touch(sid)
                self.changed.set()
                live = (False, None, False, None)
            self.collector.note(record['execution_id'])
            return {'hold': entry, 'card': claude_card(record, live=live)}

    # @beacon[
    #   id=opc@Host.close_session,
    #   slice_labels=opc-session-lifecycle,opc-claude-host-sessions,
    #   kind=ast,
    #   comment=Route exact generation engine closes to idempotent actuators. Witnessed absence ends obsolete collector causes; automatic and explicit retries after preemption recheck the live gate instead of latching refusal. Writer failures return bounded typed preemption or retain forced escalation; no private scheduling.,
    # ]
    async def close_session(self, *, execution_id, generation, close_id, mode, decider):
        """Own bounded effects and cause retirement; automatic and explicit retries always recheck fresh eligibility."""
        from . import close_task
        from .card_writer import claude_card
        from types import SimpleNamespace
        decided = close_task.validate_request(execution_id, generation, close_id, mode, decider)
        if execution_id.startswith('agy-'):
            return await self.antigravity.close(execution_id, generation=generation, close_id=close_id,
                                                mode=mode, decider=decided)
        sid = native_id(execution_id)
        session = self.sessions.get(sid)
        lock = session.command_lock if session is not None else self._hold_locks.setdefault(sid, asyncio.Lock())
        async with lock:
            session = self.sessions.get(sid)
            record = session.record if session is not None else self.store.get('sessions', sid)
            if record is None or record.get('execution_id') != execution_id:
                raise ValueError('no such exact Claude execution')
            card = claude_card(record, live=(session is not None, None, False, None))
            prior = close_task.receipt(record, generation, close_id, card=card if generation == record['generation'] else None)
            if (prior is not None and not
                    (prior['status'] == 'preempted' and mode in close_task.READMISSION_MODES)):
                if prior['absence_proved'] and close_task.retire_collection_items(record, generation, at=time.time()):
                    with self.store.deferred():
                        if session is not None:
                            session.update()
                        else:
                            self.store.put('sessions', sid, record)
                            self.changed.set()
                    if self.syncer is not None:
                        await self.syncer.durable()
                return prior
            if generation != record['generation']:
                raise ValueError('Claude generation does not match')
            if session is None:
                # An unattached exact witness has no native writer. The pure oracle still decides eligibility.
                def update(**values):
                    record.update(values)
                    self.store.put('sessions', sid, record)
                    self.changed.set()
                async def durable():
                    if self.syncer is not None:
                        await self.syncer.durable()
                session = SimpleNamespace(sid=sid, host=self, store=self.store, record=record, process=None,
                    tasks=[], lock_fd=None, command_lock=lock, update=update, durable=durable,
                    event=lambda kind, detail=None: self.store.event(sid, generation, kind, detail))
            answer = await close_task.admit(self, session, close_id=close_id, mode=mode, decided=decided)
        if answer['status'] == 'admitted':
            status = await asyncio.shield(session._close_effect)
            if status == 'preempted':
                return close_task.receipt(record, generation, close_id, status='preempted',
                                         code=record['close']['preempted'])
        return answer

    # @beacon[
    #   id=opc@Host.seed_readback,
    #   slice_labels=opc-session-lifecycle,opc-claude-host-sessions,
    #   kind=ast,
    #   comment=Start only an engine-requested never-tasked Claude readback whose sole blocker is unknown background evidence; answer busy immediately for an occupied command lock and observe without consuming termination slots or emitting stalled promotions.,
    # ]
    async def seed_readback(self, *, execution_id, generation):
        from .collection import start_readback, observe_readback, UNKNOWN_LEVEL
        from .settlement import settlement_blockers
        sid = native_id(execution_id)
        session = self.sessions.get(sid)
        if session is None:
            return {'ok': True, 'status': 'absent'}
        if execution_id != session.record['execution_id'] or type(generation) is not int or generation != session.generation:
            raise ValueError('seed_readback requires the exact execution and generation')
        if session.command_lock.locked():
            return {'ok': True, 'status': 'busy'}
        async with session.command_lock:
            record = session.record
            if execution_id != record['execution_id'] or type(generation) is not int or generation != session.generation:
                raise ValueError('seed_readback requires the exact execution and generation')
            if session.process is None or session.process.returncode is not None:
                return {'ok': True, 'status': 'absent'}
            if record.get('background_level_known') is True or record.get('last_input_uuid'):
                return {'ok': True, 'status': 'already_known'}
            if (session.collection_in_progress or session.settlement_probe or session.writer_busy
                    or record.get('primary_turn_open') or record.get('pending_message_uuids')
                    or (record.get('close') or {}).get('state') == 'closing'):
                return {'ok': True, 'status': 'busy'}
            if settlement_blockers(record, require_native=True) != [UNKNOWN_LEVEL]:
                return {'ok': True, 'status': 'busy'}
            with self.store.deferred():
                probe = start_readback(self, session, 'seed_readback_requested', seed_only=True)
            async def finish():
                async with session.command_lock:
                    try:
                        await observe_readback(self, session, probe, tolerate_unknown_level=True)
                    finally:
                        session.collection_in_progress = False
                        session.settlement_probe = None
                        with self.store.deferred():
                            session.update()
            task = asyncio.create_task(finish())
            session.control_tasks.add(task)
            task.add_done_callback(session.control_tasks.discard)
            return {'ok': True, 'status': 'queued'}

    async def release(self, params):
        """Release a standing hold matching ref under command_lock and restart the settled clock (§4.11)."""
        from .card_writer import claude_card
        from .collector import release_hold_on_record
        if set(params) - {'execution_id', 'ref', 'decider'}:
            raise ValueError('unexpected release parameters')
        if 'execution_id' not in params or 'ref' not in params or 'decider' not in params:
            raise ValueError('release requires execution_id, ref and decider')
        sid = native_id(params['execution_id'])
        session = self.sessions.get(sid)
        lock = session.command_lock if session is not None else self._hold_locks.setdefault(sid, asyncio.Lock())
        async with lock:
            session = self.sessions.get(sid)
            record = session.record if session is not None else self.store.get('sessions', sid)
            if record is None:
                raise coded(ValueError('unknown exact execution ID'), EXECUTION_NOT_FOUND)
            if record.get('archived'):
                raise coded(RuntimeError('session is forgotten'), 'forgotten')
            now = self.supervisor.clock()
            released_ok, entry = release_hold_on_record(
                record, ref=params['ref'], decider_obj=params['decider'], now=now)
            if session is not None:
                if released_ok:
                    session.boundary_mono = self.monotonic()
                    session.update()
                    session.event('hold_released', {'hold': entry})
                live = (True, None, session.collection_in_progress, None)
            else:
                if released_ok:
                    self.store.put('sessions', sid, record)
                    self.store.event(sid, record.get('generation', 1), 'hold_released', {'hold': entry})
                    if getattr(self, 'catalog', None) is not None:
                        self.catalog.touch(sid)
                    self.changed.set()
                live = (False, None, False, None)
            self.collector.note(record['execution_id'])
            card = claude_card(record, live=live)
            if not released_ok:
                return {'released': False, 'reason': 'no such hold', 'card': card}
            return {'released': True, 'hold': entry, 'card': card}

    def _start_claude_witness_close(self, sid, record, decided, *, reason):
        """Terminate-by-witness close for an unattached Claude record whose owner is unknown and frontend is alive."""
        from types import SimpleNamespace
        from . import close_task
        record.update(
            state='input_closing',
            close_reason=reason,
            close={
                'state': 'closing', 'step': 'terminate', 'generation': record['generation'],
                'timed_out': False, 'finished_by': None, 'decider': copy.deepcopy(decided),
                'requested_at': time.time(), 'closed_at': None,
            },
        )
        self.store.put('sessions', sid, record)
        self.store.event(sid, record['generation'], 'input_close_authorized',
                         {'reason': reason, 'settled_age_seconds': None, 'decider': decided, 'by_witness': True})
        if getattr(self, 'catalog', None) is not None:
            self.catalog.touch(sid)
        self.changed.set()
        self.collector.note(record['execution_id'])

        def update(**values):
            record.update(values)
            self.store.put('sessions', sid, record)
            if getattr(self, 'catalog', None) is not None:
                self.catalog.touch(sid)
            self.changed.set()
            self.collector.note(record['execution_id'])

        def event(kind, detail=None, **raw):
            result = self.store.event(sid, record['generation'], kind, detail, **raw)
            self.changed.set()
            return result

        witness_session = SimpleNamespace(
            sid=sid, host=self, store=self.store, record=record,
            process=None, tasks=[], lock_fd=None,
            update=update, event=event,
        )
        close_task.start(self, witness_session, first_step='terminate')
        return decided

    def stored_session(self, sid):
        """A read-only stand-in for an ended session (record, store, pending) for readers written against a live
        one, or None for an unknown id."""
        from types import SimpleNamespace
        record = self.store.get('sessions', sid)
        if record is None:
            return None
        return SimpleNamespace(sid=sid, store=self.store, record=record,
                               pending=set(record.get('pending_message_uuids') or []))

    def state(self, execution_id):
        sid = native_id(execution_id)
        if sid in self.sessions:
            session = self.sessions[sid]
            from session_card import lifetime_class
            from .collection import collection_refusal
            refusal = collection_refusal(session)
            refusal_text = refusal['text'] if isinstance(refusal, dict) else refusal
            cls = lifetime_class(session.record.get('labels'), session.record.get('role'))
            return {**session.record, 'settled_age_seconds': (max(0, self.monotonic() - session.settled_since)
                if session.settled_since is not None else None),
                'collection_threshold_seconds': self.collector.grace_for(cls),
                'collection_eligible': refusal is None, 'collection_refusal': refusal_text,
                'collection_check_in_progress': session.collection_in_progress,
                'reconnect_policy': RECONNECT_POLICY, **self.attention_fields(sid, session.record)}
        record = self.store.get('sessions', sid)
        if record is None:
            raise coded(ValueError('unknown exact execution ID'), EXECUTION_NOT_FOUND)
        # Readers (the pane) apply exactly this host's reconnect rule, never a guessed one.
        return {**record, 'reconnect_policy': RECONNECT_POLICY, **self.attention_fields(sid, record)}

    def root_search_health(self):
        """The root-search hook witness across live generations, by Claude Code version: after an update, one
        health read answers "is the guard working on this version?" (docs/root-search-guard.md)."""
        versions, flagged = {}, {}
        for sid, session in self.sessions.items():
            witness = session.record.get('root_search_hook') or {}
            if witness.get('generation') != session.generation:
                continue
            row = versions.setdefault(session.record.get('native_cli_version') or 'unknown',
                                      {'generations': 0, 'seen_answering': 0, 'results_checked': 0, 'flagged': 0})
            row['generations'] += 1
            row['seen_answering'] += bool(witness.get('seen_answering'))
            row['results_checked'] += witness.get('results_checked') or 0
            if witness.get('flags'):
                row['flagged'] += 1
                flagged['cc-' + sid] = sorted(witness['flags'])
        try:
            from .root_search import default_env
            extra_roots = default_env().extra_roots
        except Exception as error:
            extra_roots = f'unreadable: {type(error).__name__}'
        return {'matcher': INITIALIZE_HOOKS['PreToolUse'][0]['matcher'], 'by_claude_code_version': versions,
                'flagged': flagged, 'extra_roots': extra_roots}

    def attention_fields(self, sid, record):
        """Current supervision metadata of the record in hand (a live session's own record, or the stored one its
        caller read; never read again), never session settlement holds."""
        return {'supervision_attention': self.supervisor.attention_for(sid) or None}

    # @beacon[
    #   id=opc@Host.input_hold,
    #   slice_labels=opc-basic,opc-claude-seats,
    #   kind=ast,
    #   comment=The one operator-release rule: hold only while a process could still answer the input (unknown ownership, draining exit or own turn running). Uses the same native idle/closed predicate as evidence-gated stale-input reconciliation; names the way out.,
    # ]
    def input_hold(self, sid, receipt):
        """Why a process of this conversation could still answer this unfinished input, or None (releasable)."""
        session = self.sessions.get(sid)
        record = session.record if session is not None else (self.store.get('sessions', sid) or {})
        owner = record.get('owner')
        if owner == 'gone':
            return None  # proved gone: no process can answer it
        if session is None or owner == 'unknown' or record.get('state') == 'ownership_unknown':
            return ('ownership unknown: its old process may still answer it; wait for the orphan recheck (every '
                    '60 s) to prove that process gone')
        if owner == 'draining' or session.process.returncode is not None:
            return 'its process exited and its output is still draining (a buffered result may arrive); wait a moment'
        if receipt.get('withheld') or (receipt.get('generation') or 0) < session.generation:
            return None  # never written, or accepted by an earlier process this one cannot answer for
        if native_turn_over(record):
            return None  # its process is idle with its turn closed: no result is coming (it was lost)
        return (f"its process is still working on it (native state {record.get('native_session_state')!r}); wait "
                "for the turn to end, or interrupt it")

    # @beacon[
    #   id=opc@Host.reconcile_pending_inputs,
    #   slice_labels=opc-basic,opc-claude-seats,opc-claude-host-sessions,
    #   kind=ast,
    #   comment=Settle named primary receipts of any origin and write the current input's typed last_outcome in the same batch; retain stale-input evidence and recovery-origin rules without replay, and publish stuck-input facts on nonresident records too.,
    # ]
    def reconcile_pending_inputs(self, record, *, message_uuids=()):
        """Reconcile only evidence-backed input holds, live or reconstructed, without reclassifying results.

        A named result is completion, not task acceptance. An unnamed started input or model-delivered
        steer followed by a closed result on a now-idle turn is only stale/uncertain. An ordinary Send's
        echo acknowledges the line, not necessarily a model delivery; mere idle, acknowledgement or
        elapsed time proves neither: a just-sent input may not have started its native turn yet.
        Recovery-action receipts retain their existing user-origin-only result rule, including on
        reconstruct; neither a background result nor the stale rule changes recovery disposition.
        Receipt/result/event/pending changes share the stdout batch, or one local batch at startup.
        A completed current input also writes last_outcome in that batch, from the already classified primary
        result. Its timestamp is a displayed fact, never an age or a retry decision.
        """
        sid = record['native_uuid']
        pending = set(record.get('pending_message_uuids') or [])
        named_now = {mid for mid in message_uuids if mid}
        candidates = pending | named_now
        if not candidates:
            return

        def native_seq(cursor, generation, typ):
            # Validate the evidence's store, session, generation and primary native-frame kind.
            try:
                seq = self.store.parse_cursor(cursor)
            except (ValueError, TypeError, AttributeError):
                return None
            row = self.store.db.execute('SELECT detail FROM events WHERE seq=? AND sid=? AND generation=? '
                                        "AND kind='native_frame'", (seq, sid, generation)).fetchone()
            detail = json.loads(row[0]) if row else {}
            return seq if detail.get('type') == typ and detail.get('parent_tool_use_id') is None else None

        with self.store.batch():
            for mid in sorted(candidates):
                receipt = self.store.get('receipts', sid, mid)
                if not receipt or (released_receipt(receipt) and mid not in named_now):
                    continue
                if receipt.get('completed') and mid not in pending:
                    continue
                generation = receipt.get('generation')
                named = next((r for r in receipt.get('results', [])
                    if isinstance(r, dict) and mid in (r.get('user_message_uuids') or [r.get('user_message_uuid')])
                    and (not receipt.get('recovery_id') or user_origin(r.get('origin')))
                    and isinstance(r.get('identity'), (list, tuple)) and len(r['identity']) == 4
                    and native_seq(r.get('cursor'), r['identity'][3], 'result') is not None), None)
                evidence = None
                if named is not None:
                    evidence = {'reason': 'named_primary_result', 'result_cursor': named['cursor'],
                                'origin': named.get('origin')}
                elif (not receipt.get('completed') and not receipt.get('recovery_id')
                      and generation == record.get('generation')
                      and record.get('primary_turn_open') is False and native_turn_over(record)
                      and not record.get('native_wake_pending')
                      and record.get('primary_turn_cursor') == record.get('last_result_cursor')):
                    result_cursor = record.get('last_result_cursor')
                    end = native_seq(result_cursor, generation, 'result')
                    delivered = ([(receipt.get('delivered_cursor'), 'user')]
                                 if receipt.get('kind') == 'steer' and receipt.get('delivered') else [])
                    delivered += [(step.get('cursor'), 'command_lifecycle')
                                  for step in receipt.get('lifecycle', []) if step.get('state') == 'started']
                    for cursor, typ in delivered:
                        start = native_seq(cursor, generation, typ)
                        if start is not None and end is not None and start < end:
                            evidence = {'reason': 'idle_closed_turn_after_delivery', 'delivery_cursor': cursor,
                                        'result_cursor': result_cursor,
                                        'native_state_cursor': record.get('native_state_cursor')}
                            break
                if evidence is None:
                    continue  # unknown is not stale proof, and a queued/not-yet-started input still matters
                kind = 'input_settled' if named is not None else 'input_stale'
                cursor = self.store.event(sid, record['generation'], kind,
                    {'message_uuid': mid, 'input_generation': generation, **evidence, 'semantic_replay': False})
                receipt.update(settlement_cursor=cursor, settlement_evidence=evidence)
                if named is not None:
                    receipt.update(status='completed', completed=True)
                    if generation == record.get('generation') and record.get('last_input_uuid') in (None, mid):
                        outcome = ('interrupted' if named.get('category') == 'interrupted' else
                                   'failed' if named.get('terminal_error') or named.get('is_error') else 'succeeded')
                        record['last_outcome'] = {'input': mid, 'outcome': outcome, 'at': time.time()}
                else:
                    receipt.update(status='stale', released_as_stale=True, effects='uncertain')
                self.store.put('receipts', sid, receipt, mid)
                pending.discard(mid)
            session = self.sessions.get(sid)
            if session is not None:
                session.pending = pending
                session.update(pending_message_uuids=sorted(pending))
            else:
                record['pending_message_uuids'] = sorted(pending)
                record['input_undelivered'] = _undelivered_input_ids(self.store, record, sid)
                self.store.put('sessions', sid, record)

    def live_work(self, sid):
        """What a still-running owner of this conversation may still be doing; empty once it is proved gone.
        resolve_recovery holds only on this."""
        session = self.sessions.get(sid)
        if session is None or session.record.get('owner') == 'gone':
            return []
        reasons = []
        for mid in sorted(session.pending):
            reason = self.input_hold(sid, self.store.get('receipts', sid, mid) or {})
            if reason:
                reasons.append(f'input {mid}: {reason}')
        if session.process.returncode is None:
            if session.record.get('background_unsettled'):
                reasons.append('background tasks unsettled')
            if session.record.get('native_retry_active'):
                reasons.append('native retry active')
        return reasons

    # @beacon[
    #   id=opc@Host.clear_infrastructure_error,
    #   slice_labels=opc-basic,opc-claude-seats,
    #   kind=ast,
    #   comment=Host verb clear_infrastructure_error: the operator's release of a durability failure once storage works again; a live session resyncs (NativeSession.clear_infrastructure_error), a stored record drops the marker; both journaled.,
    # ]
    def clear_infrastructure_error(self, execution_id, disposition):
        """The operator's release of a durability failure once storage works again (NativeSession.
        clear_infrastructure_error for a live session; a stored record just drops the marker, journaled)."""
        if not isinstance(disposition, str) or not disposition.strip():
            raise ValueError('explicit nonempty operator disposition required')
        sid = native_id(execution_id)
        session = self.sessions.get(sid)
        record = session.record if session is not None else self.store.get('sessions', sid)
        if record is None:
            raise coded(ValueError('unknown exact execution ID'), EXECUTION_NOT_FOUND)
        if not (record.get('infrastructure_error') or record.get('incident_unpersisted')
                or (session is not None and session.infrastructure_error)):
            return {**self.state(sid), 'cleared': False}
        if session is not None:
            session.clear_infrastructure_error(disposition)
        else:
            prior = {key: record.get(key) for key in ('infrastructure_error', 'infrastructure_error_at',
                                                       'incident_unpersisted')}
            cursor = self.store.event(sid, record['generation'], 'infrastructure_error_cleared',
                                      {**prior, 'disposition': disposition, 'owner': record.get('owner')})
            record.update(infrastructure_error=None, incident_unpersisted=None, infrastructure_error_at=None,
                          state_before_infrastructure_error=None,
                          retention_gap={**prior, 'cursor': cursor, 'disposition': disposition})
            self.store.put('sessions', sid, record)
            self.supervisor.incident(record, 'infrastructure_error_cleared', 'retain', cursor,
                                     detail={**prior, 'disposition': disposition, 'message_replayed': False})
        self.changed.set()
        return {**self.state(sid), 'cleared': True}

    def session(self, execution_id, generation):
        sid = native_id(execution_id)
        session = self.sessions.get(sid)
        if not session or type(generation) is not int or session.generation != generation:
            raise ValueError('no owned writer at requested generation')
        return session

    # @beacon[
    #   id=opc@ClaudeHost.begin_control,
    #   slice_labels=opc-basic,
    #   kind=ast,
    #   comment=Starts one caller-ID Manager control durably then returns pending; observer disconnect cannot cancel native reply/readback reconciliation. Under group sync the pending row is answered only after the barrier covering its deferred journal (line R2, item 139).,
    # ]
    async def begin_control(self, *, execution_id, generation, request_id, operation, **params):
        from .controls import dispatch_control
        if not isinstance(operation, str) or operation not in ('set_model', 'apply_effort', 'interrupt'):
            raise ValueError('unsupported pane control operation')
        request_id = native_id(request_id)
        session = self.session(execution_id, generation)
        if session.record.get('role') != 'Manager':
            raise RuntimeError('pane controls are registered Manager-only')
        caller = {'request_id': request_id, 'operation': operation, 'generation': generation,
                  'params': params}
        async with session.control_start_lock:
            previous = self.store.get('controls', session.sid, request_id)
            if previous is not None:
                if previous.get('caller_request') != caller:
                    raise ValueError('control request UUID already bound to different operation')
                if self.syncer is not None:
                    await self.syncer.durable()  # line R2 ([ap:BQKQDF] 139): the row on disk before it is answered
                return previous
            task = asyncio.create_task(dispatch_control(session, operation,
                {**params, 'generation': generation, '_caller_request': caller}))
            session.control_tasks.add(task)
            def finished(work):
                session.control_tasks.discard(work)
                try:
                    work.result()
                except asyncio.CancelledError:
                    pass
                except Exception as error:
                    if isinstance(error, (OSError, sqlite3.Error)):
                        session.failed_storage(error)
            task.add_done_callback(finished)
            # Issuance has no await between durable native intent and enriched receipt.
            # Only observe that boundary; never wait for native reply or cancel its task.
            while True:
                previous = self.store.get('controls', session.sid, request_id)
                if previous is not None:
                    if self.syncer is not None:
                        # Line R2 ([ap:BQKQDF] 139): issuance is deferred under group sync, so the pending row is
                        # answered once the barrier covering its journal holds; inline it was synced as it was written.
                        await self.syncer.durable()
                    return previous
                if task.done():
                    return task.result()  # parameter/busy refusal before any write
                await asyncio.sleep(0)

    # @beacon[
    #   id=opc@Host.tool_snapshot,
    #   slice_labels=opc-rows,
    #   kind=ast,
    #   comment=Read final tool inputs and model-facing results from generation-scoped event pointers and exact raw frames. Deduplicate native identities and require a frame cursor for ambiguous calls; an absent input or output remains explicitly unavailable.,
    # ]
    def tool_snapshot(self, execution_id, tool_use_id, generation, frame_cursor=None):
        # Indexed native frames, exact raw JSON input; no provider-ID-only identity.
        sid = native_id(execution_id)
        frames = self.store.db.execute("SELECT * FROM events WHERE sid=? AND generation=? "
            "AND kind='native_frame' AND stream='stdout' ORDER BY seq", (sid, generation))
        inputs, outputs = [], []
        seen = set()
        for row in frames:
            if row['length'] > PARSE_LIMIT:
                continue
            with self.store.path(sid, generation, 'stdout').open('rb') as f:
                f.seek(row['offset'])
                text = f.read(row['length']).decode('utf-8')
            event = json.loads(text)
            if event.get('parent_tool_use_id') is not None or event.get('isSidechain') is True:
                continue
            blocks = event.get('message', {}).get('content', [])
            if not isinstance(blocks, list) or not blocks:
                continue
            raw_blocks = member_raw(text, 'message', 'content')
            decoder = json.JSONDecoder()
            position = 1
            for index, block in enumerate(blocks):
                while raw_blocks[position].isspace() or raw_blocks[position] == ',':
                    position += 1
                start = position
                _, position = decoder.raw_decode(raw_blocks, position)
                block_text = raw_blocks[start:position]
                cursor = self.store.cursor(row['seq'])
                dedup = (event.get('uuid') or cursor, index, block.get('type'),
                         block.get('id') or block.get('tool_use_id'))
                if dedup in seen:
                    continue
                seen.add(dedup)
                identity = {'execution_id': 'cc-' + sid, 'generation': generation,
                    'event_uuid': event.get('uuid'), 'message_id': event.get('message', {}).get('id'),
                    'block_index': index, 'tool_use_id': tool_use_id, 'cursor': cursor}
                if block.get('type') == 'tool_use' and block.get('id') == tool_use_id:
                    if frame_cursor is None or cursor == frame_cursor:
                        inputs.append({**identity, 'name': block.get('name'),
                                       'input_raw': member_raw(block_text, 'input')})
                if block.get('type') == 'tool_result' and block.get('tool_use_id') == tool_use_id:
                    outputs.append({**identity, 'block_raw': block_text,
                                    'is_error': block.get('is_error', False),
                                    'provenance': 'native model-facing tool_result'})
        if len(inputs) > 1 and frame_cursor is None:
            raise ValueError('ambiguous tool ID; supply input frame_cursor')
        return {'input': inputs[0] if inputs else None, 'outputs': outputs,
                'available': bool(inputs or outputs), 'diagnostic_payload_is_model_facing': False}

    # @beacon[
    #   id=opc@Host.dispatch,
    #   slice_labels=opc-basic,opc-host-core,opc-neon-host,
    #   kind=ast,
    #   comment=Dispatch core and native operations on the existing loop, including exact engine close and zero-slot seed RPCs. Advertise those actuators and durability health while preserving stored-read routing and native admission fences; awaiting native work is not read isolation.,
    # ]
    async def dispatch(self, packet, reply=None):
        """Dispatch each runtime to its owner; native stored reads including events and tool_step remain available during a stop."""
        method, params = packet.get('method'), packet.get('params', {})
        if not isinstance(method, str):
            # A packet read off the wire is only checked for being a JSON object: a dict/list/number method used to
            # reach a membership test and raise TypeError. Log once and answer the same typed refusal as the door.
            _log_invalid_method(packet, None, where='dispatch')
            raise coded(ValueError(_invalid_method_error(packet)['message']), INVALID_REQUEST)
        if not isinstance(params, dict):
            raise ValueError('params must be object')
        if method == 'antigravity':
            operation = params.get('operation')
            if self.stopping and not (
                    operation in (
                        'state', 'list', 'receipt', 'context', 'changes', 'select', 'inputs', 'events', 'tool_step',
                        'turn_reply', 'card', 'resolve', 'export_original')
                    or (operation == 'neon_gate' and params.get('action') == 'status')):
                raise RuntimeError('host stopping; mutating work not admitted')
            answer = await self.antigravity.dispatch(**params)
            barrier = getattr(self, 'syncer', None)
            if barrier is not None and syncer.unsynced_acceptance('antigravity', answer, operation):
                # Part 1 R5 (clarifications 141, 143): every Neon write commits deferred, so a receipt not yet written,
                # or a row carrying a pending input, is answered once the group round covering its admission is on disk.
                await barrier.durable()
            return answer
        if self.stopping and method not in {
                'health', 'account_status', 'quota_checks', 'observer_recoveries', 'observer_retirement',
                'state', 'list', 'program_activity', 'receipt', 'control_receipt', 'permission_receipt',
                'replay', 'subscribe', 'raw', 'raw_frames', 'rows', 'rows_changed', 'row_witnesses',
                'row_diagnostics', 'tool_snapshot', 'incidents', 'incident', 'recoveries',
                'working_store_status', *catalog.QUESTIONS}:
            raise RuntimeError('host stopping; mutating work not admitted')
        if method == 'health':
            from session_card import CLASSES, PAST_GRACE_SLACK
            from .collection import NATIVE_PROOF
            answer = {'protocol_version': 1, 'host_pid': os.getpid(), 'process_witness': witness(os.getpid()),
                    'state_root': str(self.root), 'socket_path': str(self.socket_path), 'source': self.source,
                     'implemented': ['antigravity', 'launch', 'send', 'steer', 'receipt', 'state', 'list', 'program_activity',
                         'replay', 'subscribe',
                         'raw', 'raw_frames', 'tool_snapshot', 'control_receipt', 'permission_receipt', 'close_input',
                         'close_session', 'seed_readback', 'hold', 'release', 'settle_for_restart',
                         'observer_inventory', 'observations', 'stop_task', 'retire_observer_owner', 'observer_retirement',
                         'observer_switch_inventory', 'prepare_observer_switch', 'finish_observer_switch', 'observer_recoveries',
                         'resume', 'reconnect', 'begin_control', 'interrupt', 'set_model', 'apply_effort', 'apply_flag_settings', 'get_settings',
                          'get_context_usage', 'context_status',
                          'mcp_status', 'mcp_reconnect',
                        'incidents', 'incident', 'resolve_incident', 'recoveries', 'resolve_recovery',
                         'release_input', 'clear_infrastructure_error', 'rows', 'rows_changed', 'row_witnesses', 'row_diagnostics',
                             'quota_checks', 'quota_check_control', 'forget', 'forget_neon', 'reinstate', 'working_store_status',
                            'use_account', 'account_status', 'admit_account', 'release_account_admission', 'drain',
                            'context_tool_rebind'],
                    'account_admission': 1, 'default_account_switch': 1, 'fork_login': 1, 'seat_fork_login': 1,
                    'workflowy_readiness': 1, 'workflowy_invocation': 1,
                    'forget': self.forget_health(),
                    'working_store_once': self.n2_health(),
                    # What this start found: cc- ID lists, each generation in one of them, read by the warm restart.
                    'warm': {key: list(ids) for key, ids in self.warm.items()},
                    'row_schema': 1, 'rows_backfill': self.rows_health(),
                    'load': self.load_health(),
                    # `list` answers the last two weeks plus anything live or busy unless `all`/`window_days`.
                    'list_window_days': LIST_WINDOW_DAYS,
                    'list_paging': 1,
                    # Open escalations go on a Send's receipt for every role, never a refusal (oc_* scripts
                    # read this to tell a host started before that change from one after it).
                    'escalations_at_send': 'recorded',
                    # set_model/apply_effort accept a conductor/worker/helper with a `seat-switch:` authority
                    # (oc_seat resume / oc_steer --model/--variant); scripts refuse the flags on a host without it.
                    'seat_settings_switch': 1,
                    # launch accepts fork_from (a native fork of a seat's conversation; records carry forked_from,
                    # fork_base_call, fork_first_call); oc_seat fork --base cc-… refuses on a host without it.
                    'seat_fork': 1,
                    # launch accepts fork_self_binding: a Manager forks itself into a worker from inside its own
                    # turn (oc_seat quick --fork-self refuses on a host without it).
                    'manager_fork': 1,
                    # fork_self_binding also admits a Conductor's own fork (a worker, on the same proof); oc_seat
                    # fork --self refuses on a host without it (exit 8).
                    'conductor_fork': 1,
                    # launch accepts fork_return_proof (the distinct proof of a return-triggered Conductor fork:
                    # oc_seat fork --return-action, spec [ap:1AJIEE] §6.3, verified outside the launch lock and by
                    # fork_base's third branch); the door refuses on a host without it (exit 8).
                    'return_fork': 1,
                    # send/steer accept `stamp` (the sender's kind and identity, kept as receipt["stamp"]); scripts
                    # send one only to a host advertising this, since an older one refuses an unknown parameter.
                    'send_stamp': 1,
                    # send accepts only_if_idle (SendBusy before any write, priority "later", the receipt's opened_turn);
                    # oc_ask passes it only to a host advertising this, as with send_stamp.
                    'send_only_if_idle': 1,
                    'silence_observation_seconds': self.supervisor.silence_threshold,
                    'collection_threshold_seconds': {cls: self.collector.grace_for(cls) for cls in CLASSES},
                    'collection_cadence_seconds': PAST_GRACE_SLACK,
                    'collection_scope': 'card-change and deadline collector over Claude and Neon',
                    # Everything one native read produces is one store transaction, after the raw bytes' fsync.
                    'store_transactions': 'one per native read',
                    'collection_basis': 'fresh native idle and empty registered tasks, qualified execution envelope; never silence',
                    # Any Claude Code version: each process's own native proof, never a version pin.
                    'collection_gate': 'native_capabilities',
                    'collection_native_proof': list(NATIVE_PROOF),
                    # P5 §5.3: the register of native items the loaded inventory does not know, served from memory.
                    'native_surface': self.native_register.health(),
                    # The current binary's verdict on the fork notice fix (None until its first fork).
                    'fork_notice_proof': self.fork_notice_proof,
                    'stdio_proof': self.stdio_proof,
                    # Current only: an unattributable tick failure, cleared by the next clean tick (the last one
                    # stays as history). One session's failing part is its own supervision_attention.
                    'supervision_error': self.supervision_error,
                    'supervision_error_detail': self.supervision_error_detail,
                    'last_supervision_error': self.last_supervision_error,
                    'supervision_attention': {'cc-' + sid: self.supervisor.attention_for(sid)
                                              for sid in sorted({key for key, _ in self.supervisor.attention})},
                    # Is the root-search hook really called on the running Claude Code version(s)?
                    'root_search_hook': self.root_search_health(),
                    'pane_activation': 'operator-only; host health is not whole-result or ergonomic proof',
                    # Dan's ruling D2 ([ap:0OP1FK]): every role measures context as the Manager does
                    # (the previous completed model call, OpenCode's own context_status basis). Exact
                    # tool-time occupancy itself stays unqualified, and says so.
                    'unattended_roles_enabled': True,
                    'unattended_context_basis': 'D2: measured input as of the previous completed model call '
                                                '(the Manager and OpenCode context_status basis)',
                    'native_tool_time_context_qualified': False,
                    'supervised_context_basis': 'measured input as of the previous completed model call',
                    # Seat scripts (scripts/oc_claude.py) require this interface: launch labels,
                    # first_launched_at and last_input_uuid on records.
                    'seat_interface': 1,
                    'lifecycle': self.collector.health(),
                    'pending_unit': {'seats': 'scripts/oc_claude.py core adapter (U1a); oc_seat wiring U1b+'}}
            if 'lifecycle_memory' in params:
                if type(params['lifecycle_memory']) is not bool:
                    raise ValueError('lifecycle_memory must be a boolean')
                if params['lifecycle_memory']:
                    from .collector import measure_lifecycle_memory
                    answer['lifecycle_memory'] = await asyncio.to_thread(
                        measure_lifecycle_memory, self.collector.memory_snapshot_inputs())
            for part in self.health_parts:
                answer.update(part())  # attached modules' health (contract rev 1 §6, §10)
            if getattr(self, 'antigravity', None) is not None:
                answer.setdefault('lifecycle', {})['neon'] = self.antigravity.neon_lifecycle_health()
                if params.get('neon_quiet'):
                    answer['neon_quiet'] = await self.antigravity.neon_quiet()
            return answer
        if method == 'drain':
            return await self.antigravity.drain(**params)
        if method == 'launch':
            return await self.launch(**params)
        if method == 'use_account':
            return await self.use_account(**params)
        if method == 'account_status':
            return self.account_status()
        if method == 'sync_switch':
            # Line R2 (R2.2): store the NEXT start's sync mode; this run's changes only by R2.8's fall back.
            to = params.get('to', 'status')
            if set(params) - {'to'} or to not in ('inline', 'group', 'status'):
                raise ValueError('sync_switch takes to: inline | group | status')
            if to != 'status':
                with self.store.batch():
                    self.store.db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)', ('sync_mode', to))
                if self.syncer is not None:
                    self.syncer.next = to
            stored = self.store.db.execute("SELECT value FROM meta WHERE key='sync_mode'").fetchone()
            return {'mode': 'inline' if self.syncer is None else self.syncer.mode,
                    'next': stored[0] if stored and stored[0] in ('inline', 'group') else 'inline',
                    'takes_effect': 'next warm restart'}
        if method == 'admit_account':
            return self.admit_account(**params)
        if method == 'release_account_admission':
            self.account_admissions.pop(params['admission_id'], None)
            return {'released': True}
        if method == 'forget':
            return await self.forget(params)
        if method == 'reinstate':
            answer = self.reinstate(params)
            if self.syncer is not None and str(params.get('execution_id') or '').startswith('agy-'):
                await self.syncer.durable()  # part 1 R5: a Neon restore page or commit commits deferred; reply on disk
            return answer
        if method == 'rows_switch':
            # Line R1 (R1.2): store the NEXT start's rows mode; this run's never changes. Nothing switches by itself.
            to = params.get('to', 'status')
            if set(params) - {'to'} or to not in ('inline', 'file', 'status'):
                raise ValueError('rows_switch takes to: inline | file | status')
            if (to == 'file' and os.path.realpath(self.root) == os.path.realpath(STATE_ROOT)
                    and not isinstance(self.reader, reader.ReaderLink)):
                # The live root's Projector is forked from the core's code by the fork parent, never from disk.
                raise ValueError('file mode on the live state root needs the fork parent (line B) to start the '
                                 'Projector, and this core has none')
            if to != 'status':
                with self.store.batch():
                    self.store.db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)', ('rows_projection', to))
                if self.projector is not None:
                    self.projector.next = to
            stored = self.store.db.execute("SELECT value FROM meta WHERE key='rows_projection'").fetchone()
            return {'mode': 'inline' if self.projector is None else 'file',
                    'next': stored[0] if stored and stored[0] in ('inline', 'file') else 'inline',
                    'takes_effect': 'next warm restart'}
        if method == 'quota_checks':
            return self.store.records('quota_checks')
        if method == 'quota_check_control':
            return self.supervisor.quota_wake.control_episode(**params)
        if method == 'observer_inventory':
            if params:
                raise ValueError('observer_inventory takes no parameters')
            return self.observations.inventory()
        if method == 'retire_observer_owner':
            return await self.observations.retire(**params)
        if method == 'observer_switch_inventory':
            return self.observations.switch_inventory()
        if method == 'prepare_observer_switch':
            return self.observations.prepare_switch(**params)
        if method == 'finish_observer_switch':
            return self.observations.finish_switch(**params)
        if method == 'observer_recoveries':
            return self.observer_recovery.read(params['operation_id']) if params.get('operation_id') else self.store.records('observer_recoveries')
        if method == 'observer_retirement':
            return self.observations.retirement(**params)
        if method == 'observations':
            if set(params) - {'observation_id'}:
                raise ValueError('unexpected observations parameters')
            if params.get('observation_id'):
                row = self.observations.get(params['observation_id'])
                return self.observations.reconcile(row) if row else None
            return self.observations.records()
        if method == 'resume':
            return await self.resume_snapshot(**params)
        if method == 'reconnect':
            return await self.reconnect(**params)
        if method in ('state', 'list', 'program_activity', *catalog.QUESTIONS):
            # The Catalog answers from its cards once every record has one (contract rev 1 §6 with the Reader off,
            # §8); until then, and while a batch is open on this core, the old path below is the answer and the oracle.
            attached = getattr(self, 'catalog', None)  # a stand-in host (line F's cost stub) has none: the old path
            if attached is not None and attached.serving():
                answer = attached.answer(method, params)
                barrier = getattr(self, 'syncer', None)
                if barrier is not None and syncer.unsynced_acceptance(method, answer):
                    # Line R2 (clarifications 141, 143): a session's last receipt is answered once its admission is
                    # on disk; what was read before the barrier is then covered (it waits, never refuses).
                    await barrier.durable()
                return answer
            if method in catalog.QUESTIONS:
                raise coded(RuntimeError('the Catalog is still building its cards: questions are not announced yet'),
                            QUESTIONS_NOT_READY)
        if method == 'state':
            record = self.state(**params)
            # The newest background result (a wake-up turn's last word, on no receipt), from its own row.
            record['last_synthetic_result'] = self.store.last_background_result(record['native_uuid'])
            return record
        if method == 'list':
            if (built := await self.catalog_built()) is not None:  # line E, [ap:BQKQDF] 116: answered when built
                return built.answer(method, params)
            # Chosen on the cached records (a live session on its state, as before); only the rows answered are copied
            # and completed, so a narrow answer costs what it returns, not the whole store.
            stored = {record.get('native_uuid'): (record, text) for _, record, text in self.store.cached_sessions()}
            chosen = {key: record for key, (record, _) in stored.items()}
            chosen.update({sid: self.state(sid) for sid in self.sessions})

            def answer(record):
                key = record.get('native_uuid')
                if key not in stored or stored[key][0] is not record:
                    return record  # a live session's state is already a fresh row of its own
                row = self.store.fresh(*stored[key])
                return {**row, 'reconnect_policy': RECONNECT_POLICY, **self.attention_fields(key, row)}
            return list_view(list(chosen.values()), params, now=self.supervisor.clock(), answer=answer,
                             cursor_scope=self.list_cursor_scope)
        if method == 'program_activity':
            if (built := await self.catalog_built()) is not None:  # line E, [ap:BQKQDF] 116: answered when built
                return built.answer(method, params)
            # Wave-1 ruling R5, its own branch beside `list`'s: one pass over the records the host already holds
            # (`Store.cached_sessions`: no SQL, no decode, no copy). Nothing is capped, expired or refused.
            return program_activity(self.store.cached_sessions(), params, now=self.supervisor.clock())
        if method in ('send', 'steer'):
            session = self.session(params.pop('execution_id'), params.pop('generation'))
            if 'steer' in params:
                raise ValueError('a steer is its own method, never a send parameter')
            try:
                # Line R2 (clarification 125(b)): the connection's one-shot reply, for the barrier's release to write.
                return await session.send(**params, steer=method == 'steer', reply=reply)
            except (OSError, sqlite3.Error) as error:
                session.failed_storage(error)
                raise
        if method == 'begin_control':
            return await self.begin_control(**params)
        if method in ('get_context_usage', 'context_status'):
            from .context import binding_matches, read_native_context, previous_call_report, unavailable
            values = dict(params)
            execution_id = values.pop('execution_id')
            if method == 'context_status':
                binding = values.pop('binding', None)
                record = self.state(execution_id)
                if not binding_matches(record, binding):
                    raise ValueError('context callback binding invalid for this launch generation')
                generation = record['generation']
            else:
                generation = values.pop('generation')
            if values:
                raise ValueError('unexpected context parameters; no caller model/target lookup')
            record = self.state(execution_id)
            session = self.sessions.get(native_id(execution_id))
            if type(generation) is not int or generation != record['generation']:
                return unavailable(record, 'stale', 'requested generation is not current')
            if session is None:
                call = record.get('last_completed_model_call') or {}
                if call.get('generation') == generation:
                    model = call.get('model')
                    return previous_call_report({**record, 'context_model': model}, call.get('usage'),
                        call.get('measured_at'), (record.get('context_windows') or {}).get(model),
                        call.get('source', 'stored completed model call'))
                return unavailable(record, 'unknown', 'no completed model call yet in this generation')
            return await read_native_context(session)
        if method == 'receipt':
            receipt = self.store.get('receipts', native_id(params['execution_id']), native_id(params['message_uuid']))
            barrier = getattr(self, 'syncer', None)  # a Reader's stand-in host has none: its own fence (_Reads)
            if barrier is not None and syncer.unsynced_acceptance(method, receipt):
                # Line R2 (clarification 141): under group sync a committed receipt is not acceptance; it is answered
                # once the sync covering its admission (receipt, texts, intent) holds, as the Send's own reply is.
                await barrier.durable()
            return receipt
        if method == 'control_receipt':
            sid = native_id(params['execution_id'])
            receipt = self.store.get('controls', sid, params['request_id'])
            if receipt and receipt.get('operation_class') == 'interrupt':
                from .controls import interrupt_settlement
                # An ended session answers from its stored record and receipts, as a live one from memory.
                session = self.sessions.get(sid) or self.stored_session(sid)
                if session is not None:
                    receipt['settlement'] = interrupt_settlement(session, params['request_id'])
            barrier = getattr(self, 'syncer', None)
            if barrier is not None and syncer.unsynced_acceptance(method, receipt):
                await barrier.durable()  # line R2 (clarification 143): a pending control, once its commits are on disk
            return receipt
        if method == 'permission_receipt':
            receipt = self.store.permission(native_id(params['execution_id']), params['generation'], params['request_id'])
            barrier = getattr(self, 'syncer', None)
            if barrier is not None and syncer.unsynced_acceptance(method, receipt):
                await barrier.durable()  # line R2 (clarification 143): a callback's decision, once it is on disk
            return receipt
        if method in ('replay', 'subscribe'):
            raw_sid = params.pop('execution_id', None)
            sid = native_id(raw_sid) if raw_sid is not None else None
            initial_rev = None
            while True:
                self.changed.clear()
                page = self.store.replay(sid=sid, **params)
                cur_rev = (page.get('retention') or {}).get('revision', 0)
                if initial_rev is None:
                    initial_rev = cur_rev
                if page['events'] or method == 'replay' or page.get('gap') or cur_rev != initial_rev:
                    return page
                await self.changed.wait()  # pending forever; disconnect never touches native process
        if method == 'working_store_status':
            if set(params) - {'execution_id'}:
                raise ValueError('unexpected working_store_status parameters')
            raw_sid = params.get('execution_id')
            sid = native_id(raw_sid) if raw_sid is not None else None
            return self.store.working_store_status(sid=sid)
        if method == 'raw':
            return self.store.raw(**params)
        if method == 'raw_frames':
            return self.store.raw_frames(**params)
        if method in ('rows', 'rows_changed', 'row_witnesses', 'row_diagnostics'):
            return getattr(self, method)(**params)  # no intervening await: one committed state
        if method == 'tool_snapshot':
            return self.tool_snapshot(**params)
        if method == 'close_session':
            return await self.close_session(**params)
        if method == 'seed_readback':
            return await self.seed_readback(**params)
        if method == 'close_input':
            from .collector import resolve_close_decider
            if set(params) - {'execution_id', 'generation', 'decider', 'force', 'binding'}:
                raise ValueError('unexpected close_input parameters')
            if 'execution_id' not in params or 'generation' not in params:
                raise ValueError('close_input requires execution_id and generation')
            force = params.get('force', False)
            if type(force) is not bool:
                raise ValueError('force must be a boolean')
            decided = resolve_close_decider(self, params.get('decider'), binding=params.get('binding'), force=force)
            sid = native_id(params['execution_id'])
            generation = params['generation']
            session = self.sessions.get(sid)
            if session is not None and type(generation) is int and session.generation == generation:
                async with session.command_lock:
                    decided = session.close_input(
                        reason='forced' if force else 'manual', decider_obj=decided, force=force)
                return {'status': 'input_close_queued', 'settlement': 'not_claimed', 'decider': decided}
            if force and type(generation) is int:
                lock = self._hold_locks.setdefault(sid, asyncio.Lock())
                async with lock:
                    session = self.sessions.get(sid)
                    if session is not None and session.generation == generation:
                        async with session.command_lock:
                            decided = session.close_input(reason='forced', decider_obj=decided, force=True)
                        return {'status': 'input_close_queued', 'settlement': 'not_claimed', 'decider': decided}
                    record = self.store.get('sessions', sid)
                    if record is not None and record.get('generation') == generation:
                        if (record.get('close') or {}).get('state') in ('closing', 'closed'):
                            return {'status': 'input_close_queued', 'settlement': 'not_claimed',
                                    'decider': (record.get('close') or {}).get('decider') or decided}
                        if record.get('owner') == 'unknown':
                            from . import close_task
                            if not await asyncio.to_thread(close_task._alive, record):
                                raise SendBusy(
                                    'gone',
                                    'the witnessed frontend is absent; its census and owner re-read end it by rule')
                            decided = self._start_claude_witness_close(sid, record, decided, reason='forced')
                            return {'status': 'input_close_queued', 'settlement': 'not_claimed', 'decider': decided}
            self.session(params['execution_id'], params['generation'])
        if method == 'hold':
            return await self.hold(params)
        if method == 'release':
            return await self.release(params)
        if method == 'settle_for_restart':
            # The guarded restart's settle: native readback first; a stop only on the explicit
            # allow_stop AND the process-tree proof (collection.settle_for_restart). Never a blind kill.
            from .collection import settle_for_restart
            session = self.session(params['execution_id'], params['generation'])
            if set(params) - {'execution_id', 'generation', 'allow_stop'}:
                raise ValueError('unexpected settle_for_restart parameters')
            if type(params.get('allow_stop', False)) is not bool:
                raise ValueError('allow_stop must be a boolean')
            return await settle_for_restart(self, session, allow_stop=params.get('allow_stop', False))
        if method in ('interrupt', 'set_model', 'apply_effort', 'apply_flag_settings', 'get_settings', 'stop_task'):
            from .controls import dispatch_control
            session = self.session(params.pop('execution_id'), params.pop('generation'))
            return await dispatch_control(session, method, params)
        if method == 'incidents':
            execution_id = params.pop('execution_id', None)
            return self.store.incidents(sid=native_id(execution_id) if execution_id else None, **params)
        if method == 'incident':
            sid = native_id(params.pop('execution_id'))
            if set(params) - {'incident_id', 'include_request_raw'}:
                raise ValueError('unexpected incident parameters')
            include_raw = params.get('include_request_raw', False)
            if type(include_raw) is not bool:
                raise ValueError('include_request_raw must be a boolean')
            return self.store.incident(sid, params['incident_id'], include_request_raw=include_raw)
        if method == 'resolve_incident':
            sid = native_id(params.pop('execution_id'))
            return self.supervisor.resolve_incident(sid, **params)
        if method == 'recoveries':
            return self.store.records('recoveries', native_id(params['execution_id']) if params.get('execution_id') else None)
        if method == 'resolve_recovery':
            return self.supervisor.resolve_recovery(native_id(params.pop('execution_id')), **params)
        if method == 'release_input':
            return self.supervisor.release_input(native_id(params.pop('execution_id')), **params)
        if method == 'clear_infrastructure_error':
            return self.clear_infrastructure_error(**params)
        raise coded(ValueError('unknown method'), UNKNOWN_METHOD)

    # @beacon[
    #   id=opc@Host.connection,
    #   slice_labels=opc-host-core,
    #   kind=ast,
    #   comment=Authenticates local framed IPC, offers the first packet to Reader routing, answers a packet whose 'method' is not a string with the typed invalid_request (logged with the caller and peer pid, never a TypeError), then times core dispatch through reply drain, counted by verb, operation and caller label with the peer pid (SO_PEERCRED) kept for slow steps (P1 section 5.2); serialization is synchronous and handed-off reads never enter these verb counters.,
    # ]
    async def connection(self, reader, writer, first=None):
        oversize = {'ok': False, 'error': 'oversize_response',
                    'message': 'response exceeds 64 MiB; read raw records in slices',
                    'code': OPERATION_FAILED}

        def frame(value):
            # wire.write_packet's payload, for a reply the barrier's release writes without awaiting (clarification
            # 125(b)); the connection then awaits the drain write_packet would.
            payload = json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
            if len(payload) > wire.IPC_LIMIT:
                raise ValueError('IPC response exceeds 64 MiB; use raw slice reads')
            return payload
        try:
            peer = writer.get_extra_info('socket')
            peer_pid, uid, _ = struct.unpack('3i', peer.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            if uid != os.getuid():
                return
            while True:  # first: the packet the front door's one-pass accept already read ([ap:BQKQDF] 133)
                packet, first = (first, None) if first is not None else (await read_packet(reader), None)
                if self.frontdoor is not None and self.frontdoor.take(packet, reader, writer):
                    return  # the front door took it: handed to the Reader, or answered (contract rev 1 §6)
                if not isinstance(packet.get('method'), str):
                    # Never let an unhashable method reach the metrics key or a verb comparison: answer the typed
                    # invalid_request here, log who and what, and close this connection's one request unanswered.
                    _log_invalid_method(packet, peer_pid)
                    try:
                        await write_packet(writer, _invalid_method_error(packet))
                    except (ValueError, OSError):
                        pass
                    return
                # P1 §5.2: counted by verb, operation and caller label; the peer pid names a slow step's caller only
                timing = self.metrics.begin(packet, peer_pid) if self.metrics is not None else None
                # Line R2 (clarification 125(b)): under group sync a Send's or steer's reply is written by its barrier's
                # release, the moment the sync covering it holds (one crossing of the loop fewer). `sent` then holds that
                # one packet's size and ok, or the error its write met, and this connection writes no second packet.
                sent = reply = None
                if self.syncer is not None and packet.get('method') in ('send', 'steer'):
                    sent = {}

                    def reply(result, sent=sent):
                        if sent:
                            return  # one-shot: one packet per request
                        sent['made'] = True
                        try:
                            try:
                                payload, ok = frame({'ok': True, 'result': result}), True
                            except ValueError:
                                payload, ok = frame(oversize), False
                            writer.write(struct.pack('!Q', len(payload)))
                            writer.write(payload)
                            sent.update(size=len(payload), ok=ok)
                        except Exception as error:
                            sent['error'] = error  # met below, where this connection's own write would have met it
                try:
                    if packet.get('method') == 'subscribe':
                        work = asyncio.create_task(self.dispatch(packet))
                        disconnected = asyncio.create_task(reader.read(1))
                        try:
                            done, _ = await asyncio.wait((work, disconnected), return_when=asyncio.FIRST_COMPLETED)
                            if disconnected in done:
                                return
                            result = work.result()
                        finally:
                            work.cancel()
                            disconnected.cancel()
                            await asyncio.gather(work, disconnected, return_exceptions=True)
                    else:
                        result = await self.dispatch(packet, reply=reply)
                    response = {'ok': True, 'result': result}
                except Exception as error:
                    # Do NOT serialize errors/argv/env/prompt bodies from arbitrary exceptions.
                    response = failure_envelope(error)
                reply_bytes, ok = None, response['ok']
                try:
                    if sent:  # the release wrote this request's one packet: never a second, whatever came after it
                        if 'error' in sent:
                            raise sent['error']
                        await writer.drain()
                        reply_bytes, ok = sent['size'], sent['ok']
                    else:
                        try:
                            reply_bytes = await write_packet(writer, response)  # only this client waits on its own socket
                        except ValueError:
                            ok = False
                            reply_bytes = await write_packet(writer, oversize)
                finally:
                    if timing is not None:
                        self.metrics.end(timing, reply_bytes, ok)
        except (asyncio.IncompleteReadError, ConnectionError, ValueError, OSError):
            pass
        finally:
            if self.metrics is not None:
                self.metrics.release()
            writer.close()
            try:
                await writer.wait_closed()
            except ConnectionError:
                pass

    # @beacon[
    #   id=opc@Host.begin_shutdown,
    #   slice_labels=opc-basic,opc-claude-restart,opc-host-core,
    #   kind=ast,
    #   comment=SIGTERM stops the existing listener and new mutations, pauses channel readers and scheduling, then drains admitted Claude and Antigravity writer frames. It never closes native input, retires, interrupts or signals a useful native session.,
    # ]
    def begin_shutdown(self):
        if self.stopping:
            return
        self.stopping = True
        # No asyncio.run teardown: it would SIGKILL the legacy pipe children.
        self.shutdown_task = asyncio.create_task(self.drain_and_exit())
        getattr(self.frontdoor, 'stop_accepting', lambda: None)()  # the door's copy too (DECISION [ap:QEPPTB])
        if self.server:
            self.server.close()
        if self.supervisor_task:
            self.supervisor_task.cancel()
        for task in list(self.collector.tasks.values()):
            task.cancel()
        for session in (*self.sessions.values(), *self.antigravity.sessions.values()):
            if session.on_channels:
                session.process.pause()

    # @beacon[
    #   id=opc@Host.drain_and_exit,
    #   slice_labels=opc-basic,opc-claude-restart,
    #   kind=ast,
    #   comment=Finish both backends' single-writer admitted queues and pipe buffers under the existing host-departure budget, journal exact stuck owners on a cut, then os._exit without subprocess cleanup or a native action; this is not a worker turn deadline.,
    # ]
    async def drain_and_exit(self):
        def owners():
            return (*self.sessions.values(), *self.antigravity.sessions.values())

        async def drain():
            while any(session.writer_busy or not session.writes.empty() or channels.pending_write_bytes(session.process)
                      for session in owners() if session.process is not None):
                await asyncio.sleep(.01)  # host-exit observation only; never a native deadline
            for session in owners():
                if session.process is None:
                    continue
                try:
                    await session.process.stdin.drain()
                except (BrokenPipeError, ConnectionResetError):
                    pass  # dead peers have no buffered frame to finish
        try:
            await asyncio.wait_for(drain(), HOST_DRAIN_SECONDS)
        except asyncio.TimeoutError:
            for session in owners():
                if session.process is None:
                    continue
                if session.writer_busy or not session.writes.empty() or channels.pending_write_bytes(session.process):
                    try:
                        session.event('host_write_drain_cut', {'seconds': HOST_DRAIN_SECONDS,
                            'queued': session.writes.qsize(), 'writer_busy': session.writer_busy,
                            'buffered_bytes': channels.pending_write_bytes(session.process),
                            'effects': 'stdin intent retained; possible torn frame, never replayed'})
                    except Exception:
                        pass  # full storage cannot keep the host alive or provoke a native action
        finally:
            self.syncer is None or self.syncer.close()  # line R2 (R2.6): the last inline sync; os._exit joins no thread
            os._exit(0)

    # @beacon[
    #   id=opc@Host.serve,
    #   slice_labels=opc-basic,opc-host-core,
    #   kind=ast,
    #   comment=Start durability and adopted catch-up before binding, then resume one engine close task per exact generation. Queue input close only for a pre-EOF rpc step without an existing effect future; journaled EOF and retained signal steps never send another EOF. No collector schedules closes.,
    # ]
    async def serve(self):
        """Bind after adoption and resume engine close work once, preserving its actual EOF boundary."""
        from . import close_task
        self.core_page = reader.CorePage()
        self.core_page.write()
        for part in self.serve_parts:
            await part.start()  # attached modules (contract rev 1 §10): before the public socket binds ([ap:BQKQDF] 20)
        adoption.start(self)
        await asyncio.sleep(0)  # each adopted catch-up holds its Send gate before any client can connect
        private_dir(self.socket_path.parent)
        if len(os.fsencode(self.socket_path)) > 100:
            raise ValueError('Unix socket path too long')
        if self.socket_path.exists():
            # Probe rather than unlink a possibly live different-state host.
            probe = socket.socket(socket.AF_UNIX)
            try:
                probe.connect(str(self.socket_path))
            except ConnectionRefusedError:
                self.socket_path.unlink()
            else:
                raise RuntimeError('IPC endpoint already owned')
            finally:
                probe.close()
        self.server = await asyncio.start_unix_server(self.connection, path=str(self.socket_path))
        close_task.served(self)
        for session in list(self.sessions.values()):
            closing = session.record.get('close') or {}
            if closing.get('close_id') and closing.get('state') == 'closing':
                first_step = closing.get('step') or 'rpc'
                if (first_step == 'rpc' and not session.input_ended.is_set()
                        and getattr(session, '_close_effect', None) is None):
                    session._close_effect = asyncio.get_running_loop().create_future()
                    session.writes.put_nowait('close_input')
                close_task.start(self, session, first_step=first_step)
        self.collector.ensure_epoch()
        getattr(self.frontdoor, 'listen', lambda server: None)(self.server)  # one pass per connection ([ap:BQKQDF] 133)
        self.socket_path.chmod(0o600)
        self.resume_forgets()
        self.publish_start_receipt('bound')
        self.ready_task = asyncio.create_task(self.finalize_start_ready())
        self.supervisor_task = asyncio.create_task(self.supervisor.run())
        # Line R1: in file mode the Projector catches up, never a task on this loop.
        self.rows_backfill_task = asyncio.create_task(self.backfill_rows()) if self.projector is None else None
        self.loop_lag_task = asyncio.create_task(self.measure_loop_lag())
        # Line R2 (R2.4): under group sync the Syncer's raw round is the tail (its fall back starts this task).
        self.channel_tail_task = asyncio.create_task(channels.tail_tick(self)) if self.syncer is None else None
        loop = asyncio.get_running_loop()
        handles_term = threading.current_thread() is threading.main_thread()
        prior_term = signal.getsignal(signal.SIGTERM) if handles_term else None
        if handles_term:
            loop.add_signal_handler(signal.SIGTERM, self.begin_shutdown)
        try:
            async with self.server:
                await self.server.serve_forever()
        except asyncio.CancelledError:
            if self.stopping:
                await asyncio.shield(self.shutdown_task)  # closing the listener must not cancel the drain
            else:
                raise
        finally:
            if handles_term:
                loop.remove_signal_handler(signal.SIGTERM)
                signal.signal(signal.SIGTERM, prior_term)
            await asyncio.gather(*(part.stop() for part in reversed(self.serve_parts)), return_exceptions=True)  # socket closed
            close_task.release_tick(self)
            if getattr(self, 'antigravity', None) is not None:
                close_task.release_tick(self.antigravity)
            if self.channel_tail_task is not None:
                self.channel_tail_task.cancel()
                await asyncio.gather(self.channel_tail_task, return_exceptions=True)
            if self.forget_task:
                self.forget_task.cancel()
                await asyncio.gather(self.forget_task, return_exceptions=True)
            self.ready_task.cancel()
            await asyncio.gather(self.ready_task, return_exceptions=True)
            self.supervisor_task.cancel()
            await asyncio.gather(self.supervisor_task, return_exceptions=True)
            self.loop_lag_task.cancel()
            await asyncio.gather(self.loop_lag_task, return_exceptions=True)
            self.core_page.close()
            # Alarm observers never keep shutdown alive; their durable episode/Send receipts resume observation.
            alarm_tasks = [task for task in [*self.supervisor.quota_wake.tasks.values(),
                                             *self.supervisor.conductor_notices.tasks.values(),
                                             self.login_warnings.task if self.login_warnings else None]
                           if task and not task.done()]
            for task in alarm_tasks:
                task.cancel()
            await asyncio.gather(*alarm_tasks, return_exceptions=True)
            publication_tasks = list(self.observer_publications.values())
            for task in publication_tasks:
                task.cancel()
            await asyncio.gather(*publication_tasks, return_exceptions=True)
            if self.rows_backfill_task is not None:
                self.rows_backfill_task.cancel()
                await asyncio.gather(self.rows_backfill_task, return_exceptions=True)
            running = [task for task in (
                *self.collector.tasks.values(),
                *getattr(self, 'release_tasks', {}).values(),
                *getattr(getattr(self, 'antigravity', None), 'release_tasks', {}).values(),
            ) if not task.done()]
            for task in running:
                task.cancel()
            await asyncio.gather(*running, return_exceptions=True)
