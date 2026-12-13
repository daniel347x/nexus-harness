"""``card/1``: the one definition of a session's state, shared by the host and every caller (seam 1).

Part 2 of the destination build, the host lifecycle ([ap:DSXMTG] §3), defines it; this module is its only copy. It holds
the card's format and constructor, ``phase`` with ``phase_reasons``, ``settled``, the three predicates (``may_send``,
``socket_occupied``, ``may_close``), the grace table, the lifetime class (rule C), the decider, the item and the hold, and
one adapter per stored form (``from_claude_row``, ``from_neon_body``, ``from_meta_row``). A second copy of any of them
anywhere is a violation of the part (§4.13 N1), not a safety margin.

Pure and standard library only: no I/O, no clock read (every time is a parameter), no caching. The host imports it on
system ``python3`` (``from session_card import …``, as it imports other top-level ``scripts/`` modules); callers import
it through ``seat_turn``. Each card has exactly one writer (the host's ``claude_headless.card_writer`` for Claude and
Neon, Program Core's for OpenCode); an adapter takes the stored card out, overlays only what its store knows, and never
recomputes a fact.

``card/1`` is additive only: a later key may be added with a stated default, and readers ignore keys they do not know.
A change to a key's meaning, a phase rule or a predicate is ``card/2`` (§3.8).
"""
from __future__ import annotations

import copy
import json
import math
import re

FORMAT = 'card/1'
RUNTIMES = ('claude', 'neon', 'opencode')
LIFETIME_CLASSES = ('job', 'conductor', 'manager', 'standing', 'base')
CLASSES = LIFETIME_CLASSES + ('unknown',)
PHASES = ('starting', 'running', 'waiting', 'recovering', 'done', 'attention', 'gone', 'unknown')
LIVE_PHASES = frozenset({'starting', 'running', 'waiting', 'recovering'})

GRACE = {'job': 900, 'conductor': 10800, 'manager': 10800, 'standing': 10800, 'base': 900, 'unknown': 10800}
QUIET = 900            # self_started_turn, work_unknown, never_started and most stalled bounds (seconds)
STALL_BUSY = 10800     # stalled:own_turn while a turn is in progress or background work is active, wake_due, retry
PAST_GRACE_SLACK = 300
FINAL_S = 172800       # the collector's final bound, with no native boundary, no hold and not a Manager
WRITER_STALL_MS = {'host_claude': 10000, 'host_neon': 10000, 'engine': 30000}  # by store.kind: an older tick reads unknown
# Enabled per [ap:OA9HAW] decisions 1-2 (Option a: H4.1 multi-RPC transport + CF-32 own-turn Stop(fullyIdle=False)
# reply bounding over agy acp 1.5.26 rolling outer-RPC hand-off; explicit bg_prompt_supported=False still honored).
NEON_BG_PROMPT_SUPPORTED = True

DECIDER_KINDS = ('collector', 'keeper', 'watch_seat', 'manager', 'dan', 'history', 'session', 'unknown')
HOLD_CLASSES = ('tenure', 'base', 'stays')
CLOSE_MODES = ('automatic', 'handover', 'operator', 'forced', 'final')
STORE_KINDS = ('host_claude', 'host_neon', 'engine')
_STORE_OF_RUNTIME = {'claude': 'host_claude', 'neon': 'host_neon', 'opencode': 'engine'}

PROCESS_STATES = ('starting', 'alive', 'draining', 'absent', 'unknown', 'none')
TRANSPORTS = ('channels', 'pipe', None)
TURN_STATES = ('in_progress', 'idle', 'unknown')
TURN_STARTERS = ('input', 'runtime', None)
EPISODE_STATES = ('none', 'open', 'closed', 'unknown')
OUTCOMES = ('succeeded', 'failed', 'interrupted', 'unknown', None)
COVERAGES = ('complete', 'unknown')
WAKES = ('pending', 'none', 'unknown')
TASK_STATES = ('running', 'ended')
TASK_END_REASONS = (None, 'finished', 'failed', 'cancelled', 'died_with_generation')
SCHEDULE_KINDS = ('cron', 'timer', 'unknown')
SCHEDULE_SOURCES = ('hook', 'transcript')
CLOSE_STATES = ('none', 'closing', 'closed')
CLOSE_STEPS = (None, 'rpc', 'terminate', 'kill', 'exit', 'release')
FINISHED_BY = (None, 'reply', 'rpc_bound', 'sigterm', 'sigkill', 'natural_exit', 'reconstruct',
               'no_process', 'abandoned')
CONTEXT_STATES = ('measured', 'unknown')
CONTEXT_SOURCES = ('claude_host', 'neon_host', 'opencode')
CONTEXT_MAX_BYTES = 512      # a card's context evidence is one small typed record, never a fat report

STATE_GROUPS = ('process', 'turn', 'episode', 'work', 'schedule')
IDENTITY_KEYS = ('program', 'socket', 'parent', 'role', 'agent')
SEND_CODES = ('forgotten', 'operator_force_closed', 'closing', 'unknown', 'account_unknown', 'not_ready', 'own_turn', 'pending_input',
              'wake_due', 'retry', 'bg_rpc_open', 'episode_open')
CLOSE_CODES = ('card_behind', 'gone', 'closing', 'owner_uncertain', 'not_ready', 'own_turn', 'pending_input',
               'wake_due', 'retry', 'work_unknown', 'schedule', 'schedule_unknown', 'advisory', 'class_unknown',
               'never_started', 'held', 'not_settled', 'grace')
CLOSE_ELIGIBILITY_CODES = CLOSE_CODES + ('watched', 'clock_not_supplied')
BLOCK_CODES = ('observation_unknown', 'forgotten', 'closing', 'process_not_alive', 'process_not_ready',
               'turn_in_progress', 'turn_unknown', 'episode_open', 'episode_unknown', 'work_unknown', 'work_running',
               'wake_pending', 'wake_unknown', 'pending_inputs', 'retry', 'recovery', 'not_native_idle',
               'advisory', 'held', 'watched')
DIAG_CODES = ('not_card1', 'writer_stalled', 'writer_behind', 'card_stale', 'card_pending', 'card1_missing',
              'card_unreadable', 'coverage_unavailable', 'forgotten', 'process_starting', 'turn_in_progress',
              'self_started_turn', 'recovery_pending', 'process_unknown', 'turn_unknown', 'closed_turn_unsettled',
              'closed_input_unsettled', 'closed_episode_incomplete', 'closed_pending_inputs', 'closed_work_unfinished',
              'closed_work_unproved', 'background_tasks_running', 'wake_pending', 'not_native_idle', 'pending_inputs',
              'episode_open', 'work_coverage_unknown', 'wake_unknown', 'episode_failed', 'episode_interrupted',
              'watched_open', 'collection_blocked', 'collection_refused', 'stalled', 'close_stuck', 'release_stuck',
              'host_durability_unhealthy', 'incident_unpersisted', 'work_unknown', 'never_started', 'socket_unresolved', 'hold_orphaned',
              'work_cut_by_close', 'orphan_descendant', 'defunct_child', 'class_unknown', 'schedule',
              'schedule_unknown', 'owner_uncertain', 'envelope_unreviewed', 'census', 'infrastructure_error',
              'quota_halt', 'launch_failed', 'launch_blocked', 'settings_mismatch', 'escalations_pending',
              'recovery_failed', 'input_undelivered', 'turn_interrupted_by_exit', 'terminal_error', 'model_mismatch',
              'choices_unverified', 'uncertain_input', 'delivery_incomplete', 'mcp_preload_failed', 'setup_failed',
              'setup_refused')

CAPS = {'tasks': 20, 'calls': 20, 'holds': 20, 'items': 32}
CARD_MAX_BYTES = 16 * 1024   # a card is at most 16 KiB
DETAIL_MAX_BYTES = 2 * 1024  # an item's detail object; a fault's detail is held to the same bound
REF_MAX_CHARS = 200          # a decider's or a hold's reference: one short line

# What the ``unknown`` list names for a state group that reads unknown (§3.2's codes).
_UNKNOWN_OF = (('process', 'state', 'unknown', 'owner'), ('turn', 'state', 'unknown', 'turn'),
               ('episode', 'state', 'unknown', 'episode'), ('work', 'coverage', 'unknown', 'work_coverage'),
               ('work', 'wake', 'unknown', 'wake'), ('schedule', 'coverage', 'unknown', 'schedule_coverage'))
_SUBTYPE = re.compile(r'[a-z][a-z0-9_.-]{0,63}')


def _dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), sort_keys=True)


def _size(value):
    return len(_dumps(value).encode('utf-8'))


def _number(value):
    """A finite real (never a bool), else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if math.isfinite(value) else None


def _count(value):
    """A non-negative int (never a bool), else 0."""
    return value if type(value) is int and value >= 0 else 0


def _text(value):
    return value if isinstance(value, str) else None


def _cap_str(value, limit):
    """A nonempty string cut to ``limit`` characters, else None."""
    return value[:limit] if isinstance(value, str) and value else None


def prompt_input_tokens(usage):
    """``input + cache_read + cache_creation``: the card's one prompt-input occupancy figure, never output.

    All three counters must be non-negative ints; anything else reads None (unknown), never zero.
    """
    keys = ('input_tokens', 'cache_read_input_tokens', 'cache_creation_input_tokens')
    if not isinstance(usage, dict) or any(type(usage.get(key)) is not int or usage[key] < 0 for key in keys):
        return None
    return sum(usage[key] for key in keys)


def epoch_seconds(value):
    """A finite, non-bool number of wall-clock seconds, else None.

    The card stores the moment its producer already read (``time.time()``); it never parses a text timestamp, so a
    non-numeric value reads None (the measurement time is unknown) rather than an invented instant.
    """
    return value if _number(value) is not None else None


def _one_of(name, value, allowed):
    if value not in allowed:
        raise ValueError(f'card/1 {name} is one of {allowed!r}, not {value!r}')
    return value


def _short_ref(value, what):
    """One short scalar reference (a handle, a rule, an id), never prose: None, a number, or one line of text."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ValueError(f"{what} is one short reference (a handle, a rule, an id), never {type(value).__name__}")
    if isinstance(value, str) and (not value.strip() or len(value) > REF_MAX_CHARS or '\n' in value):
        raise ValueError(f'{what} is one short line of at most {REF_MAX_CHARS} characters, never prose')
    return value


def _get(card, group, key, default=None):
    value = card.get(group) if isinstance(card, dict) else None
    return value.get(key, default) if isinstance(value, dict) else default


def _reason_code(entry):
    """An item's code, from a structured reason or a legacy string."""
    reason = entry.get('reason') if isinstance(entry, dict) else None
    return reason.get('code') if isinstance(reason, dict) else reason


def _stamp(value):
    """A ``{mono, boot_id, at}`` stamp (settled_since, boundary_at), or None."""
    if not isinstance(value, dict):
        return None
    return {'mono': _number(value.get('mono')), 'boot_id': _text(value.get('boot_id')), 'at': _number(value.get('at'))}


# ----------------------------------------------------------------------------------------------- the shapes (§3.4)

def decider(kind, ref=None, *, attested=False):
    """``{kind, ref, attested}``: who decided a close, a forget, a hold or its release (seam 4). ``kind`` is one of
    ``DECIDER_KINDS``; ``ref`` one short scalar (a rule and its grace, a seat's card, the asking session, a trim plan,
    ``item:<n>``), at most 200 characters on one line, or None; ``attested`` is true only where the host proves the
    caller (§4.11). Anything else raises ``ValueError``, so a decider is never prose."""
    if kind not in DECIDER_KINDS:
        raise ValueError(f"a decider's kind is one of {', '.join(DECIDER_KINDS)}, not {kind!r}")
    if type(attested) is not bool:
        raise ValueError("a decider's attested is a bool")
    return {'kind': kind, 'ref': _short_ref(ref, "a decider's ref"), 'attested': attested}


def _decider_or_none(value, what):
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError(f'{what} is a decider')
    return decider(value.get('kind'), value.get('ref'), attested=value.get('attested', False))


# @beacon[
#   id=opc@session_card.reason_obj,
#   slice_labels=opc-session-lifecycle,
#   kind=ast,
#   comment=Builds one closed structured reason: a registered code, an optional parameter subtype, and a JSON detail held to the card bound; refuses colons and unregistered codes so machine identity never hides in prose.,
# ]
def reason_obj(code, *, subtype=None, detail=None, allowed=None):
    """One closed machine reason: ``{code, subtype, detail}`` and nothing else (H19 P4).

    ``code`` is a closed code from ``allowed`` when one is supplied and never carries a colon; ``subtype`` is the
    optional closed parameter (``own_turn``, ``background_level_unknown``) and never carries a colon; ``detail`` is a
    small JSON value held to ``DETAIL_MAX_BYTES``. A reason's identity is only its code and subtype; display prose is
    never stored here.
    """
    if not isinstance(code, str) or not code or ':' in code:
        raise ValueError(f"a reason's code is one closed code, never with ':': {code!r}")
    if allowed is not None and code not in allowed:
        raise ValueError(f"a reason's code is one of {allowed!r}, not {code!r}")
    if subtype is not None:
        if not isinstance(subtype, str) or ':' in subtype or not _SUBTYPE.fullmatch(subtype):
            raise ValueError(f"a reason's subtype is a short lowercase parameter, never with ':': {subtype!r}")
    if detail is not None:
        if _size(detail) > DETAIL_MAX_BYTES:
            raise ValueError(f"a reason's detail is at most {DETAIL_MAX_BYTES} bytes")
        json.dumps(detail)
    return {'code': code, 'subtype': subtype, 'detail': copy.deepcopy(detail)}


def item(subject, generation, reason, *, subtype=None, raised_at, detail=None):
    """One item (seam 3, the producer's shape): ``{key, reason, raised_at, detail, disposed}`` with ``key`` the JSON
    array ``[subject, generation, {'code', 'subtype'}]``. ``reason`` is a closed ``DIAG_CODES`` code or a reason object
    already built by :func:`reason_obj`; a colon-packed ``'code:parameter'`` string is refused, and the parameter rides
    in ``subtype`` instead. ``detail`` stays a separate display field; ``disposed`` starts None and is only ever set by
    :func:`end_item`."""
    if not isinstance(subject, str) or not subject:
        raise ValueError("an item's subject is a session id or another nonempty name")
    if generation is not None and type(generation) is not int:
        raise ValueError("an item's generation is an int or None")
    if isinstance(reason, dict):
        value = reason_obj(reason.get('code'), subtype=subtype if subtype is not None else reason.get('subtype'),
                           allowed=DIAG_CODES)
    else:
        value = reason_obj(reason, subtype=subtype, allowed=DIAG_CODES)
    if _number(raised_at) is None:
        raise ValueError("an item's raised_at is a wall time")
    if detail is not None and _size(detail) > DETAIL_MAX_BYTES:
        raise ValueError(f"an item's detail is at most {DETAIL_MAX_BYTES} bytes")
    return {'key': [subject, generation, {'code': value['code'], 'subtype': value['subtype']}], 'reason': value,
            'raised_at': raised_at, 'detail': copy.deepcopy(detail), 'disposed': None}


def end_item(entry, *, at):
    """The item ended because its cause is gone: the only disposition a card ever carries (§3.4). The watch seat's
    dispositions are facts of its queue and are written nowhere else."""
    if _number(at) is None:
        raise ValueError("an item's end is a wall time")
    ended = copy.deepcopy(entry)
    ended['disposed'] = {'by': decider('collector', 'cause_gone', attested=True), 'how': 'cause_gone', 'at': at}
    return ended


def normalize_legacy_reason(raw, *, allowed=DIAG_CODES):
    """HISTORICAL-ARCHIVE ONLY: convert a pre-cutover ``'code:parameter'`` reason string.

    This is the one colon split in the module and it is never called by a live assessment, item, close or watch path
    (the P6 guard enforces that); it exists so closed pre-cutover snapshots can still be read.
    """
    if not isinstance(raw, str) or not raw:
        raise ValueError("a legacy reason is one nonempty 'code' or 'code:parameter' string")
    if ':' in raw:
        code, _, subtype = raw.partition(':')
        subtype = subtype or None
    else:
        code, subtype = raw, None
    return reason_obj(code, subtype=subtype, allowed=allowed)


def normalize_legacy_item(entry):
    """HISTORICAL-ARCHIVE ONLY: rebuild one pre-cutover item with a structured reason and key slot."""
    if not isinstance(entry, dict):
        raise ValueError('a legacy item is an item dict')
    key = entry.get('key')
    if not isinstance(key, list) or len(key) != 3:
        raise ValueError('a legacy item key is a three-slot list')
    raw = entry.get('reason')
    if not isinstance(raw, str):
        raw = key[2]
    value = (normalize_legacy_reason(raw) if isinstance(raw, str) else
             reason_obj(raw.get('code'), subtype=raw.get('subtype'), allowed=DIAG_CODES))
    out = copy.deepcopy(entry)
    out['key'] = [key[0], key[1], {'code': value['code'], 'subtype': value['subtype']}]
    out['reason'] = value
    return out


def add_item(items, entry):
    """``items`` with ``entry`` raised, unless an open item (``disposed`` None) with its key is already there: at most
    one open item per key. Ended items stay as history, so a cause that returns after its item ended raises a new one."""
    items = [copy.deepcopy(existing) for existing in items or ()]
    if any(existing.get('disposed') is None and existing.get('key') == entry.get('key') for existing in items):
        return items
    return items + [copy.deepcopy(entry)]


def hold(hold_class, ref, *, admitted_at, admitted_by, expiry=None, released=None):
    """One hold (seam 5, the host's shape): ``{class, ref, expiry, admitted_at, admitted_by, released}``. ``class`` is
    one of ``HOLD_CLASSES`` (an armed watch is never a hold); ``expiry`` an absolute wall time or None (a tenure and a
    base claim have none); ``admitted_by`` a decider; ``released`` None or ``{at, decider}``."""
    if hold_class not in HOLD_CLASSES:
        raise ValueError(f"a hold's class is one of {', '.join(HOLD_CLASSES)}, not {hold_class!r}")
    if ref is None:
        raise ValueError("a hold's ref names what it holds for")
    if expiry is not None and _number(expiry) is None:
        raise ValueError("a hold's expiry is a wall time or None")
    if _number(admitted_at) is None:
        raise ValueError("a hold's admitted_at is a wall time")
    if released is not None:
        if not isinstance(released, dict) or _number(released.get('at')) is None:
            raise ValueError("a hold's released is None or {at, decider}")
        released = {'at': released['at'], 'decider': _decider_or_none(released.get('decider'), "a release's decider")}
    return {'class': hold_class, 'ref': _short_ref(ref, "a hold's ref"), 'expiry': expiry, 'admitted_at': admitted_at,
            'admitted_by': _decider_or_none(admitted_by, "a hold's admitted_by"), 'released': released}


# ---------------------------------------------------------------------------------------------- rule C (§3.5)

# @beacon[
#   id=opc@session_card.lifetime_class,
#   slice_labels=opc-session-lifecycle,
#   kind=ast,
#   comment=Frozen legacy Rule C reads an explicit birth class first then historical typed launch facts; new kinds are stamped by session_kinds and never added here. Titles never classify a session.,
# ]
def lifetime_class(labels, role=None):
    """Frozen legacy Rule C: explicit class first, then historical typed facts, never titles.

    New kinds resolve at launch through session_kinds; never extend this fallback.
    An unreadable class stays ``unknown`` with the longest grace (P2 rev 2.4).
    """
    labels = labels if isinstance(labels, dict) else {}
    if labels.get('lifetime_class') in LIFETIME_CLASSES:
        return labels['lifetime_class']
    if role == 'Manager':
        return 'manager'
    standing = labels.get('standing_role')
    if labels.get('kind') == 'conductor' or standing == 'conductor':
        return 'conductor'
    if isinstance(standing, str) and standing:
        return 'standing'
    if labels.get('kind') == 'warm':
        return 'base'
    if labels.get('kind') in ('seat', 'helper', 'fork', 'desk') or labels.get('quick') is True:
        return 'job'
    return 'unknown'


# ---------------------------------------------------------------------------------------------- the format (§3.2)

def _account(given):
    """A ``{identity, label}`` Neon account stamp with an optional ``epoch`` (rev 2.5 §3.2, §4.8.2 (b)), or None.

    Only those public facts survive: ``config_dir``, credentials and every other host record key are dropped here,
    so a card can never carry the login it was built from.
    """
    if given is None:
        return None
    if not isinstance(given, dict):
        raise ValueError("a card/1's account is None or {identity, label}")
    identity, label = given.get('identity'), given.get('label')
    if not isinstance(identity, str) or not identity or not isinstance(label, str) or not label:
        raise ValueError("a card/1's account needs nonempty string identity and label")
    built = {'identity': identity, 'label': label}
    if type(given.get('epoch')) is int:
        built['epoch'] = given['epoch']
    return built


def _quota_halt(given):
    """A display's public quota halt: ``{generation, status}`` when that exact shape is given, else None.

    Only those two facts survive (``rate_limit_type``, ``resets_at``, ``authority``, cursors and every other host
    record key are dropped), and any other shape reads None, never a fault.
    """
    if not isinstance(given, dict):
        return None
    generation, status = given.get('generation'), given.get('status')
    if type(generation) is not int or not isinstance(status, str) or not status:
        return None
    return {'generation': generation, 'status': status}


def _display(given):
    """A card/1's public ``display`` stamp: cwd, actual model/effort, Workflowy readiness and a quota halt, or None.

    A dict always reads back as the five-key shape (a caller may ask for one field), other keys are dropped, and a
    non-dict is refused. ``None`` stays None so a card omits the key entirely.
    """
    if given is None:
        return None
    if not isinstance(given, dict):
        raise ValueError("a card/1's display is None or a dict")
    ready = given.get('workflowy_ready')
    return {'cwd': _text(given.get('cwd')), 'actual_model': _text(given.get('actual_model')),
            'actual_effort': _text(given.get('actual_effort')),
            'workflowy_ready': ready if type(ready) is bool else None,
            'quota_halt': _quota_halt(given.get('quota_halt'))}


def _fit_context(out):
    """Hold one context record to ``CONTEXT_MAX_BYTES`` by trimming prose fields in a fixed order."""
    for field, nested in (('reason', False), ('source', True), ('message_id', False), ('model', False)):
        if _size(out) <= CONTEXT_MAX_BYTES:
            return out
        holder = out.get('planning_reference') if nested else out
        if not isinstance(holder, dict) or not holder.get(field):
            continue
        while _size(out) > CONTEXT_MAX_BYTES and holder.get(field):
            text = holder[field][:-1]
            if text:
                holder[field] = text
            elif nested:
                holder.pop(field)
                break
            else:
                holder[field] = None
                break
    size = _size(out)
    if size > CONTEXT_MAX_BYTES:
        raise ValueError(f'card/1 context is at most {CONTEXT_MAX_BYTES} bytes; this one is {size}')
    return out


# @beacon[
#   id=opc@session_card._context,
#   slice_labels=opc-session-lifecycle,
#   kind=ast,
#   comment=Normalize the card/1 context evidence into one typed measured-or-unknown record: one bounded occupancy figure, compact planning reference and advisory and a hard 512-byte trim; evidence only, never a lifecycle or Send rule.,
# ]
def _context(value):
    """A card/1's ``context`` evidence (W1-F3 §6.6): one small typed record of prompt-input occupancy.

    ``measured`` carries a non-negative int occupancy and a finite measurement time; ``unknown`` carries neither and
    says why. Occupancy is prompt input only (its producer applies one formula); planning reference and advisory are
    compacted to their public numbers, and the whole record is held to ``CONTEXT_MAX_BYTES``.
    """
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("a card/1's context is None or a dict")
    state = _one_of('context.state', value.get('state'), CONTEXT_STATES)
    source = _one_of('context.source', value.get('source'), CONTEXT_SOURCES)
    generation = value.get('generation')
    if generation is not None and type(generation) is not int:
        raise ValueError('context.generation is an int or None')
    window_tokens = value.get('window_tokens')
    if window_tokens is not None and (type(window_tokens) is not int or window_tokens <= 0):
        raise ValueError('context.window_tokens is a positive int or None')
    measured_at = value.get('measured_at')
    if measured_at is not None and _number(measured_at) is None:
        raise ValueError('context.measured_at is a finite number or None')
    if state == 'measured':
        occupancy_tokens = value.get('occupancy_tokens')
        if type(occupancy_tokens) is not int or occupancy_tokens < 0:
            raise ValueError('measured context.occupancy_tokens is a non-negative int')
        measured_at = _number(measured_at)
        message_id = _cap_str(value.get('message_id'), 64)
    else:
        occupancy_tokens, measured_at, message_id = None, None, None
    out = {'state': state, 'generation': generation, 'occupancy_tokens': occupancy_tokens,
           'window_tokens': window_tokens, 'measured_at': measured_at,
           'model': _cap_str(value.get('model'), 64), 'message_id': message_id,
           'source': source, 'reason': _cap_str(value.get('reason'), 96)}
    reference = value.get('planning_reference')
    if isinstance(reference, dict):
        tokens = reference.get('tokens')
        if type(tokens) is not int or tokens <= 0:
            raise ValueError('context.planning_reference.tokens is a positive int')
        compact = {'tokens': tokens}
        for key in ('clean_recall', 'first_checkpoint'):
            if type(reference.get(key)) is int and reference[key] > 0:
                compact[key] = reference[key]
        reference_source = _cap_str(reference.get('source'), 48)
        if reference_source is not None:
            compact['source'] = reference_source
        out['planning_reference'] = compact
    advisory = value.get('advisory')
    if isinstance(advisory, dict):
        compact = {}
        for key in ('target_fraction', 'preparation_fraction', 'strong_landing_fraction'):
            fraction = _number(advisory.get(key))
            if fraction is not None and 0 < fraction <= 1:
                compact[key] = fraction
        target = advisory.get('target_tokens')
        if type(target) is int and target > 0:
            compact['target_tokens'] = target
        elif 'target_fraction' in compact and 'planning_reference' in out:
            derived = int(out['planning_reference']['tokens'] * compact['target_fraction'])
            if derived > 0:
                compact['target_tokens'] = derived
        compact['fraction_used'] = _number(advisory.get('fraction_used')) if state == 'measured' else None
        out['advisory'] = compact
    return _fit_context(out)


def _process(given):
    given = given if isinstance(given, dict) else {}
    witness = given.get('witness')
    if isinstance(witness, dict):
        witness = {'pid': witness.get('pid'), 'start_ticks': witness.get('start_ticks'),
                   'boot_id': witness.get('boot_id')}
    else:
        witness = None
    released = given.get('released')
    return {'state': _one_of('process.state', given.get('state', 'unknown'), PROCESS_STATES),
            'ready': given.get('ready') is True, 'witness': witness,
            'absence_proved': given.get('absence_proved') is True,
            'released': released if released is None or type(released) is bool else bool(released),
            'unreleased_generations': _count(given.get('unreleased_generations')),
            'transport': _one_of('process.transport', given.get('transport'), TRANSPORTS)}


def _turn(given):
    given = given if isinstance(given, dict) else {}
    return {'state': _one_of('turn.state', given.get('state', 'unknown'), TURN_STATES),
            'started_by': _one_of('turn.started_by', given.get('started_by'), TURN_STARTERS),
            'boundary_at': _stamp(given.get('boundary_at'))}


def _episode(given):
    given = given if isinstance(given, dict) else {}
    consumed = given.get('consumed')
    return {'state': _one_of('episode.state', given.get('state', 'unknown'), EPISODE_STATES),
            'input': _text(given.get('input')),
            'outcome': _one_of('episode.outcome', given.get('outcome'), OUTCOMES),
            'consumed': consumed if type(consumed) is bool else None}


def _capped(group, name, rows, normalize):
    rows = [normalize(row) for row in (rows or ())]
    if len(rows) > CAPS[name]:
        group[f'{name}_count'] = len(rows)
        rows = rows[:CAPS[name]]
    group[name] = rows


def _task(row):
    row = row if isinstance(row, dict) else {}
    return {'id': row.get('id'), 'generation': row.get('generation'),
            'state': _one_of('work.tasks[].state', row.get('state', 'running'), TASK_STATES),
            'end_reason': _one_of('work.tasks[].end_reason', row.get('end_reason'), TASK_END_REASONS)}


def _work(given):
    given = given if isinstance(given, dict) else {}
    native_idle = given.get('native_idle')
    work = {'coverage': _one_of('work.coverage', given.get('coverage', 'unknown'), COVERAGES)}
    _capped(work, 'tasks', given.get('tasks'), _task)
    advisories = given.get('advisories') or []
    if not isinstance(advisories, list) or not all(isinstance(code, str) and code for code in advisories):
        raise ValueError('card/1 work.advisories is a list of codes')
    pending = _count(given.get('pending_inputs'))
    raw_unconsumed = given.get('unconsumed_inputs') if 'unconsumed_inputs' in given else None
    unconsumed = (_count(raw_unconsumed)
                  if type(raw_unconsumed) is int and raw_unconsumed >= 0 else pending)
    work.update({'running': _count(given.get('running')),
                 'wake': _one_of('work.wake', given.get('wake', 'unknown'), WAKES),
                 'pending_inputs': pending,
                 'unconsumed_inputs': unconsumed,
                 'retry': given.get('retry') is True,
                 'recovery': given.get('recovery') is True,
                 'native_idle': native_idle if native_idle in (True, False) else None,
                 'advisories': list(advisories)})
    return work


def _call(row):
    row = row if isinstance(row, dict) else {}
    return {'key': row.get('key'), 'generation': row.get('generation'),
            'kind': _one_of('schedule.calls[].kind', row.get('kind', 'unknown'), SCHEDULE_KINDS),
            'source': _one_of('schedule.calls[].source', row.get('source'), SCHEDULE_SOURCES)}


def _schedule(given):
    given = given if isinstance(given, dict) else {}
    schedule = {'coverage': _one_of('schedule.coverage', given.get('coverage', 'unknown'), COVERAGES)}
    _capped(schedule, 'calls', given.get('calls'), _call)
    schedule['denied'] = _count(given.get('denied'))
    return schedule


def _close(given, generation):
    given = given if isinstance(given, dict) else {}
    value = {'state': _one_of('close.state', given.get('state', 'none'), CLOSE_STATES),
            'step': _one_of('close.step', given.get('step'), CLOSE_STEPS),
            'generation': given.get('generation', generation), 'timed_out': given.get('timed_out') is True,
            'finished_by': _one_of('close.finished_by', given.get('finished_by'), FINISHED_BY),
            'decider': _decider_or_none(given.get('decider'), 'close.decider'),
            'requested_at': _number(given.get('requested_at')), 'closed_at': _number(given.get('closed_at'))}
    # Additive engine actuator evidence: historical card/1 closes retain their exact
    # shape, while new admissions and preemptions survive publication and restart.
    value.update({key: given[key] for key in ('close_id', 'mode', 'preempted') if key in given})
    return value


def _hold_row(row):
    if not isinstance(row, dict):
        raise ValueError('card/1 holds are hold shapes')
    return hold(row.get('class'), row.get('ref'), admitted_at=row.get('admitted_at'),
                admitted_by=row.get('admitted_by'), expiry=row.get('expiry'), released=row.get('released'))


def _item_row(row):
    if not isinstance(row, dict) or not isinstance(row.get('key'), list) or len(row['key']) != 3:
        raise ValueError('card/1 items are item shapes')
    # Live card construction is post-cutover strict: a colon-packed key is refused by item() here, never converted by
    # the historical-archive normalizer (WO-5/C23). Archive readers call normalize_legacy_item explicitly instead.
    entry = item(row['key'][0], row['key'][1], row['key'][2], raised_at=row.get('raised_at'),
                 detail=row.get('detail'))
    disposed = row.get('disposed')
    if disposed is not None:
        if not isinstance(disposed, dict) or disposed.get('how') != 'cause_gone':
            raise ValueError("an item's only disposition on a card is cause_gone")
        entry = end_item(entry, at=disposed.get('at'))
    return entry


def _fault(row):
    if not isinstance(row, dict) or not isinstance(row.get('code'), str) or not row['code']:
        raise ValueError('card/1 faults are {code, detail}')
    detail = copy.deepcopy(row.get('detail'))
    if detail is not None and _size(detail) > DETAIL_MAX_BYTES:
        text = detail if isinstance(detail, str) else _dumps(detail)
        while len(text.encode('utf-8')) > DETAIL_MAX_BYTES - 8:
            text = text[:len(text) * 3 // 4]
        detail = text + ' …'
    return {'code': row['code'], 'detail': detail}


def _shed(card):
    """Keep a card within 16 KiB: drop ended items oldest first, then released holds oldest first; a card still over
    the bound is refused (``ValueError``). ``items_count`` and ``holds_count`` keep the full lengths."""
    for name, ended in (('items', lambda row: row.get('disposed') is not None),
                        ('holds', lambda row: row.get('released') is not None)):
        if _size(card) <= CARD_MAX_BYTES:
            return card
        total = card.get(f'{name}_count', len(card[name]))
        droppable = sorted((row for row in card[name] if ended(row)),
                           key=lambda row: _number(row.get('raised_at' if name == 'items' else 'admitted_at')) or 0)
        for row in droppable:
            if _size(card) <= CARD_MAX_BYTES:
                break
            card[name] = [kept for kept in card[name] if kept is not row]
            card[f'{name}_count'] = total
    size = _size(card)
    if size > CARD_MAX_BYTES:
        raise ValueError(f'a card/1 is at most {CARD_MAX_BYTES} bytes; this one is {size}')
    return card


def card(*, id, runtime, native_id=None, generation=None, lifetime_class='unknown', identity=None, labels=None,
         account=None, process=None, turn=None, episode=None, work=None, schedule=None, settled_since=None,
         close=None, holds=(), items=(), faults=(), forgotten=None, unknown=(), store=None, version=0,
         updated_at=None, operator_force_closed=None, release=None, display=None, context=None):
    """Build one ``card/1`` with every base key present. Unstated facts read
    ``unknown`` (the state groups, the coverages and the wake) or empty (lists), never settled; ``unknown`` lists each
    state group that reads unknown beside the writer's own codes. Lists are capped (``CAPS``) with their full length
    under ``<name>_count``, items keeping the open ones first; vocabularies are checked (``ValueError``); the card is
    held to 16 KiB. ``writer`` is answer-time only; optional force and generation
    release evidence is omitted when absent, never replaced by a fabricated empty checklist. ``display`` and
    ``context`` are additive session facts, normalized by their own pure helpers and never folded into ``faults``
    or ``unknown``; a missing ``store.kind`` defaults to the runtime's own store."""
    if not isinstance(id, str) or not id:
        raise ValueError("a card/1's id is the session's id")
    _one_of('runtime', runtime, RUNTIMES)
    _one_of('class', lifetime_class, CLASSES)
    if generation is not None and type(generation) is not int:
        raise ValueError("a card/1's generation is an int, or None for OpenCode")
    identity = identity if isinstance(identity, dict) else {}
    store = store if isinstance(store, dict) else {}
    if store.get('kind') is None:
        store = {'kind': _STORE_OF_RUNTIME[runtime], 'identity': store.get('identity')}
    built = {
        'format': FORMAT, 'id': id, 'runtime': runtime, 'native_id': _text(native_id), 'generation': generation,
        'class': lifetime_class, 'identity': {key: _text(identity.get(key)) for key in IDENTITY_KEYS},
        'labels': copy.deepcopy(labels) if isinstance(labels, dict) else {}, 'account': _account(account),
        'process': _process(process), 'turn': _turn(turn), 'episode': _episode(episode), 'work': _work(work),
        'schedule': _schedule(schedule), 'settled_since': _stamp(settled_since), 'close': _close(close, generation)}
    shown = _display(display)
    if shown is not None:
        built['display'] = shown
    evidence = _context(context)
    if evidence is not None:
        built['context'] = evidence
    if release is not None:
        built['release'] = copy.deepcopy(release)
    if operator_force_closed is not None:
        if not isinstance(operator_force_closed, dict):
            raise ValueError("a card/1's operator_force_closed is None or a latch dict")
        gen = operator_force_closed.get('generation')
        if gen is not None and type(gen) is not int:
            raise ValueError("operator_force_closed's generation is an int or None")
        built['operator_force_closed'] = {
            'decider': _decider_or_none(operator_force_closed.get('decider'), "operator_force_closed's decider"),
            'generation': gen, 'mode': _one_of('operator_force_closed.mode', operator_force_closed.get('mode', 'forced'), CLOSE_MODES),
            'at': _number(operator_force_closed.get('at'))}
    holds = [_hold_row(row) for row in holds or ()]
    built['holds'] = holds[:CAPS['holds']]
    if len(holds) > CAPS['holds']:
        built['holds_count'] = len(holds)
    items = [_item_row(row) for row in items or ()]
    if len(items) > CAPS['items']:
        open_items = [row for row in items if row['disposed'] is None]
        ended = sorted((row for row in items if row['disposed'] is not None), key=lambda row: row['raised_at'])
        keep = (open_items + ended[::-1])[:CAPS['items']]
        built['items'], built['items_count'] = [row for row in items if any(row is k for k in keep)], len(items)
    else:
        built['items'] = items
    built['faults'] = [_fault(row) for row in faults or ()]
    if forgotten is not None:
        if not isinstance(forgotten, dict):
            raise ValueError("a card/1's forgotten is None or {at, decider}")
        forgotten = {'at': _number(forgotten.get('at')),
                     'decider': _decider_or_none(forgotten.get('decider'), "a tombstone's decider")}
    built['forgotten'] = forgotten
    codes = [code for group, key, value, code in _UNKNOWN_OF if built[group][key] == value]
    built['unknown'] = list(dict.fromkeys(codes + [code for code in unknown or () if isinstance(code, str) and code]))
    built['store'] = {'kind': _one_of('store.kind', store.get('kind'), STORE_KINDS), 'identity': store.get('identity')}
    built['version'] = version if type(version) is int else 0
    built['updated_at'] = _number(updated_at)
    return _shed(built)


def unknown_card(*, id, runtime, native_id=None, generation=None, identity=None, labels=None, store=None, version=0,
                 updated_at=None, holds=(), items=(), behind=False, codes=()):
    """The card an adapter answers when it cannot answer the stored state: identity and labels from the stored form,
    the class by rule C from them, every state group (process, turn, episode, work, schedule) ``unknown`` and listed in
    ``unknown`` beside ``codes``. ``behind`` sets ``writer.behind``; ``holds`` and ``items`` are a behind card's stored
    levels as of its card (FA-5.2), ``[]`` otherwise."""
    identity = identity if isinstance(identity, dict) else {}
    built = card(id=id, runtime=runtime, native_id=native_id, generation=generation,
                 lifetime_class=lifetime_class(labels, identity.get('role')), identity=identity, labels=labels,
                 holds=holds, items=items, unknown=codes, store=store, version=version, updated_at=updated_at)
    built['writer'] = {'tick_age_ms': None, 'stalled': False, 'behind': bool(behind)}
    return built


# ------------------------------------------------------------------------------------------ the pure functions (§3.3)

# @beacon[
#   id=opc@session_card.prompt_drift_of,
#   slice_labels=opc-session-lifecycle,
#   kind=ast,
#   comment=Read a card's launch prompt-drift labels as ordered de-duplicated tokens from one comma string or a list of them; evidence only, never a lifecycle Send or close rule.,
# ]
def prompt_drift_of(card) -> list[str] | None:
    """The launch prompt's drift labels (``labels.prompt_drift``) as tokens, or None.

    The stored label is one comma-separated string or a list/tuple of them; pieces are stripped, empty pieces are
    dropped and the first occurrence wins. It is evidence on the card, never an admission rule.
    """
    if not isinstance(card, dict):
        return None
    labels = card.get('labels')
    if not isinstance(labels, dict):
        return None
    raw = labels.get('prompt_drift')
    if isinstance(raw, str):
        pieces = raw.split(',')
    elif isinstance(raw, (list, tuple)):
        pieces = [piece for entry in raw if isinstance(entry, str) for piece in entry.split(',')]
    else:
        return None
    tokens = list(dict.fromkeys(piece.strip() for piece in pieces if piece.strip()))
    return tokens or None


def _not_current(card):
    """The card is not a decision basis: not ``card/1``, or the read path found its writer stalled or behind."""
    writer = card.get('writer') if isinstance(card, dict) else None
    writer = writer if isinstance(writer, dict) else {}
    return (not isinstance(card, dict) or card.get('format') != FORMAT or writer.get('stalled') is True
            or writer.get('behind') is True)


def _open_hold(card):
    return any(isinstance(row, dict) and row.get('released') is None for row in card.get('holds') or ())


# @beacon[
#   id=opc@session_card.settled,
#   slice_labels=opc-session-lifecycle,
#   kind=ast,
#   comment=The settled card, and the settled clock's predicate: an alive ready process, an idle turn, a closed or never-started episode, complete work with nothing running pending due or retrying, natively idle, no advisory, no standing hold, no close, not forgotten.,
# ]
def settled(card):
    """True exactly when the card is settled (§3.3): the settled clock's predicate (§4.4) and the collector's
    "settled card". A card that is not ``card/1`` is never settled."""
    if not isinstance(card, dict) or card.get('format') != FORMAT:
        return False
    return (_get(card, 'process', 'state') == 'alive' and _get(card, 'process', 'ready') is True
            and _get(card, 'turn', 'state') == 'idle' and _get(card, 'episode', 'state') in ('none', 'closed')
            and _get(card, 'work', 'coverage') == 'complete' and _get(card, 'work', 'running') == 0
            and _get(card, 'work', 'wake') == 'none' and _get(card, 'work', 'pending_inputs') == 0
            and not _get(card, 'work', 'retry') and not _get(card, 'work', 'recovery')
            and _get(card, 'work', 'native_idle') is True and _get(card, 'work', 'advisories') == []
            and not _open_hold(card) and _get(card, 'close', 'state') == 'none' and card.get('forgotten') is None)


def _phase(card):
    """``(phase, rule)``: the first of §3.3's eleven rules that matches."""
    if _not_current(card):
        return 'unknown', 1
    if card.get('forgotten'):
        return 'gone', 2
    process, turn = _get(card, 'process', 'state'), _get(card, 'turn', 'state')
    if process == 'starting':
        return 'starting', 3
    if turn == 'in_progress' and process not in ('absent', 'unknown'):
        return 'running', 4
    if _get(card, 'work', 'recovery'):
        return 'recovering', 5
    if process == 'unknown' or (turn == 'unknown' and process != 'absent'):
        return 'unknown', 6
    episode, pending = _get(card, 'episode', 'state'), _count(_get(card, 'work', 'pending_inputs'))
    running = _count(_get(card, 'work', 'running'))
    wake, native_idle = _get(card, 'work', 'wake'), _get(card, 'work', 'native_idle')
    coverage = _get(card, 'work', 'coverage')
    unknown = card.get('unknown') if isinstance(card.get('unknown'), (list, tuple, set)) else ()
    if process == 'absent' and (
            episode != 'closed' or pending > 0 or turn != 'idle'
            or running > 0 or wake == 'pending' or native_idle is False
            or ((coverage == 'unknown' or wake == 'unknown') and 'observation_pending' not in unknown)):
        return 'attention', 7
    if running > 0 or wake == 'pending' or native_idle is False or pending > 0 or episode == 'open':
        return 'waiting', 8
    if coverage == 'unknown' or wake == 'unknown':
        return 'unknown', 9
    if _get(card, 'episode', 'outcome') in ('failed', 'interrupted') or card.get('faults'):
        return 'attention', 10
    return 'done', 11


# @beacon[
#   id=opc@session_card.phase,
#   slice_labels=opc-session-lifecycle,opc-seat-lifecycle,
#   kind=ast,
#   comment=The one phase function of card/1 for all three runtimes; first match wins; unknown owners never read running, and absent processes with incomplete episodes, unfinished work, or permanent unknown coverage read attention while pending observation reads unknown.,
# ]
def phase(card):
    """One of ``PHASES``: the first rule of §3.3's table that matches. ``done`` says nothing about the process (a
    ``done`` card is resident or closed, and a closed one is resumable); ``attention`` reads a closed episode's outcome
    or a fault and never holds a process."""
    return _phase(card)[0]


# @beacon[
#   id=opc@effective_phase,
#   slice_labels=opc-session-lifecycle,opc-seat-lifecycle,
#   kind=ast,
#   comment=Canonical work phase over card/1 plus the explicit owned-watch count; only done becomes waiting while watches remain.,
# ]
def effective_phase(card: dict | None, *, watched_count: int = 0) -> str:
    """Read the native phase, promoting done to waiting while this session owns watches."""
    ph = phase(card)
    return 'waiting' if ph == 'done' and _count(watched_count) > 0 else ph


# @beacon[
#   id=opc@lifecycle_state,
#   slice_labels=opc-session-lifecycle,opc-seat-lifecycle,
#   kind=ast,
#   comment=The sole lifecycle truth table: an alive or draining process reads open strictly before any unknown work phase, unknown ownership (when not forgotten) and stale observation stay fail-closed before force-close and archived endings, and unspawned failed Claude launches, unreleased absent Neon generations, closed OpenCode sessions and resumable closed generations stay distinct.,
# ]
def lifecycle_state(card: dict | None, *, archived: bool = False,
                    fresh_socket_gone: bool = False) -> tuple[str | None, str | None]:
    """Project lifecycle separately from work phase and Send admission, without any I/O."""
    if fresh_socket_gone:                                                                        # 1
        return 'ended', 'fresh_socket_gone'
    if not isinstance(card, dict) or card.get('format') != FORMAT or _not_current(card):           # 2
        return None, None
    process = _get(card, 'process', 'state')
    forgotten = card.get('forgotten') or {}
    if process == 'unknown' and not forgotten:                                                     # 3
        return None, None
    if card.get('operator_force_closed'):                                                         # 4
        return 'ended', 'force_closed'
    reason = 'trimmed' if (forgotten.get('decider') or {}).get('kind') == 'history' else 'forgotten'
    if forgotten:                                                                                 # 5
        return 'ended', reason
    if archived:                                                                                  # 6
        return 'ended', 'archived'
    ph = phase(card)
    if ph == 'gone':                                                                              # 7
        return 'ended', reason
    if process == 'starting' or ph == 'starting':                                                  # 8
        return 'starting', None
    if process in ('alive', 'draining') and not (                                                  # 9
            card.get('runtime') == 'opencode' and _get(card, 'close', 'state') == 'closed'):
        return 'open', None
    if ph in LIVE_PHASES:                                                                          # 10
        return 'open', None
    runtime = card.get('runtime')
    if runtime == 'claude' and process == 'absent':                                                # 11
        if card.get('generation') == 0 and any(
                isinstance(f, dict) and f.get('code') == 'launch_failed'
                and (not isinstance(f.get('detail'), dict) or f['detail'].get('has_run_dir') is not True)
                for f in card.get('faults') or ()):
            return 'ended', 'launch_failed'
        return 'closed', None
    if runtime == 'neon' and process == 'absent':                                                  # 12
        if ph == 'unknown':
            return None, None
        if (not socket_occupied(card) and _count(_get(card, 'process', 'unreleased_generations')) == 0
                and ph in ('done', 'attention')):
            return ('closed', None) if card.get('native_id') else ('ended', 'no_native_id')
        return 'open', None
    if runtime == 'opencode':                                                                      # 13
        if ph == 'unknown':
            return None, None
        return ('closed', None) if _get(card, 'close', 'state') == 'closed' else ('open', None)
    return (None, None) if ph == 'unknown' else ('open', None)


def _plural(count, word):
    return f"{count} {word}{'' if count == 1 else 's'}"


# @beacon[
#   id=opc@session_card.phase_reason_codes,
#   slice_labels=opc-session-lifecycle,
#   kind=ast,
#   comment=The structured producer behind the phase display: one closed DIAG reason per fact of the rule _phase matched, carrying tick counts, counts and fault text in detail so the English renderer needs no second phase read.,
# ]
def phase_reason_codes(card):
    """The structured reasons for the rule :func:`_phase` matched (``done`` has none)."""
    rule = _phase(card)[1]
    reasons = []
    if rule == 1:
        writer = card.get('writer') if isinstance(card, dict) and isinstance(card.get('writer'), dict) else {}
        if not isinstance(card, dict) or card.get('format') != FORMAT:
            reasons.append(reason_obj('not_card1', allowed=DIAG_CODES))
        if writer.get('stalled') is True:
            reasons.append(reason_obj('writer_stalled', detail={'tick_age_ms': writer.get('tick_age_ms')},
                                      allowed=DIAG_CODES))
        if writer.get('behind') is True:
            reasons.append(reason_obj('writer_behind', allowed=DIAG_CODES))
    elif rule == 2:
        reasons.append(reason_obj('forgotten', allowed=DIAG_CODES))
    elif rule == 3:
        reasons.append(reason_obj('process_starting', allowed=DIAG_CODES))
    elif rule == 4:
        reasons.append(reason_obj('self_started_turn' if _get(card, 'turn', 'started_by') == 'runtime'
                                  else 'turn_in_progress', allowed=DIAG_CODES))
    elif rule == 5:
        reasons.append(reason_obj('recovery_pending', allowed=DIAG_CODES))
    elif rule == 6:
        if _get(card, 'process', 'state') == 'unknown':
            reasons.append(reason_obj('process_unknown', allowed=DIAG_CODES))
        if _get(card, 'turn', 'state') == 'unknown':
            reasons.append(reason_obj('turn_unknown', allowed=DIAG_CODES))
    elif rule == 7:
        if _get(card, 'turn', 'state') != 'idle':
            reasons.append(reason_obj('closed_turn_unsettled', allowed=DIAG_CODES))
        episode = _get(card, 'episode', 'state')
        if episode == 'open':
            reasons.append(reason_obj('closed_input_unsettled', allowed=DIAG_CODES))
        elif episode != 'closed':
            reasons.append(reason_obj('closed_episode_incomplete', allowed=DIAG_CODES))
        pending = _count(_get(card, 'work', 'pending_inputs'))
        if pending:
            reasons.append(reason_obj('closed_pending_inputs', detail={'count': pending}, allowed=DIAG_CODES))
        wake = _get(card, 'work', 'wake')
        if (_count(_get(card, 'work', 'running')) > 0 or wake == 'pending'
                or _get(card, 'work', 'native_idle') is False):
            reasons.append(reason_obj('closed_work_unfinished', allowed=DIAG_CODES))
        unknown = card.get('unknown') if isinstance(card.get('unknown'), (list, tuple, set)) else ()
        if (_get(card, 'work', 'coverage') == 'unknown' or wake == 'unknown') and 'observation_pending' not in unknown:
            reasons.append(reason_obj('closed_work_unproved', allowed=DIAG_CODES))
    elif rule == 8:
        running = _count(_get(card, 'work', 'running'))
        if running:
            reasons.append(reason_obj('background_tasks_running', detail={'count': running}, allowed=DIAG_CODES))
        if _get(card, 'work', 'wake') == 'pending':
            reasons.append(reason_obj('wake_pending', allowed=DIAG_CODES))
        if _get(card, 'work', 'native_idle') is False:
            reasons.append(reason_obj('not_native_idle', allowed=DIAG_CODES))
        pending = _count(_get(card, 'work', 'pending_inputs'))
        if pending:
            reasons.append(reason_obj('pending_inputs', detail={'count': pending}, allowed=DIAG_CODES))
        if _get(card, 'episode', 'state') == 'open':
            reasons.append(reason_obj('episode_open', allowed=DIAG_CODES))
    elif rule == 9:
        if _get(card, 'work', 'coverage') == 'unknown':
            reasons.append(reason_obj('work_coverage_unknown', allowed=DIAG_CODES))
        if _get(card, 'work', 'wake') == 'unknown':
            reasons.append(reason_obj('wake_unknown', allowed=DIAG_CODES))
    elif rule == 10:
        outcome = _get(card, 'episode', 'outcome')
        if outcome in ('failed', 'interrupted'):
            reasons.append(reason_obj('episode_failed' if outcome == 'failed' else 'episode_interrupted',
                                      allowed=DIAG_CODES))
        for fault in card.get('faults') or ():
            detail = fault.get('detail') if isinstance(fault, dict) else None
            code = fault.get('code') if isinstance(fault, dict) else None
            if isinstance(code, str) and code in DIAG_CODES:
                reasons.append(reason_obj(code, detail={'fault': detail} if isinstance(detail, str) and detail else None,
                                          allowed=DIAG_CODES))
    return reasons


_PHASE_PROSE = {
    'not_card1': 'the card is not card/1',
    'forgotten': 'the session was forgotten (its records were deleted)',
    'process_starting': 'the native process is starting',
    'turn_in_progress': 'its own turn is in progress',
    'self_started_turn': 'a turn the runtime started by itself is in progress',
    'recovery_pending': 'a scheduled recovery is pending',
    'process_unknown': 'process ownership is unknown',
    'turn_unknown': 'the turn state is unknown',
    'closed_turn_unsettled': 'the process closed with its turn never settled',
    'closed_input_unsettled': 'the process closed with its input never settled',
    'closed_episode_incomplete': 'the process closed without completing an episode',
    'closed_work_unfinished': 'the process closed with background work or a wake unfinished',
    'closed_work_unproved': 'the process closed with unproved work coverage',
    'writer_behind': 'the stored card is behind its record',
    'background_tasks_running': 'background tasks are running',
    'wake_pending': 'a background wake-up turn is due',
    'not_native_idle': 'the native runtime is not idle',
    'episode_open': 'the episode is still open',
    'work_coverage_unknown': 'which work is running is unknown',
    'wake_unknown': 'whether a wake-up turn is due is unknown',
    'episode_failed': 'the last episode failed',
    'episode_interrupted': 'the last episode interrupted',
}


def _phase_prose(reason):
    """One English line for one structured phase reason; display never re-reads the card."""
    code, detail = reason['code'], reason.get('detail')
    if code == 'writer_stalled':
        tick = detail.get('tick_age_ms') if isinstance(detail, dict) else None
        return f"the card's writer has not ticked for {tick} ms"
    if code == 'closed_pending_inputs':
        return f"the process closed with {_plural(_count(detail.get('count') if isinstance(detail, dict) else 0), 'input')} never settled"
    if code == 'background_tasks_running':
        return f"{_plural(_count(detail.get('count') if isinstance(detail, dict) else 0), 'background task')} running"
    if code == 'pending_inputs':
        return f"{_plural(_count(detail.get('count') if isinstance(detail, dict) else 0), 'input')} pending"
    prose = _PHASE_PROSE.get(code)
    if prose is not None:
        return prose
    fault = detail.get('fault') if isinstance(detail, dict) else None
    return f'{code}: {fault}' if isinstance(fault, str) and fault else code


def phase_reasons(card):
    """The plain-words reasons for the rule :func:`phase` matched (``TurnEnd.reasons``); ``done`` has none.

    Rendering reads only :func:`phase_reason_codes`; each reason's ``detail`` carries the numbers the prose shows.
    """
    return [_phase_prose(reason) for reason in phase_reason_codes(card)]


# @beacon[
#   id=opc@session_card.may_send,
#   slice_labels=opc-session-lifecycle,opc-seat-lifecycle,
#   kind=ast,
#   comment=Sole strictly pre-input Send gate for Claude and Neon; only_if_idle=False waives only own_turn on alive processes while every other admission boundary remains active; the True default preserves idle-only and qualified consumed-input parked background waits; bg_rpc_open requires explicit bg_prompt_supported=False.,
# ]
def may_send(card, *, only_if_idle=True, bg_prompt_supported=None):
    """``{ok, code, resume}``: sole ``only_if_idle`` Send admission predicate over ``card/1`` for Claude and Neon
    (P2 rev 2.7 §3.3). ``code`` is in ``SEND_CODES`` (``not_ready``, ``own_turn``, ``pending_input``, ``wake_due``,
    ``retry``, ``unknown``, ``bg_rpc_open``, ``episode_open``, ``closing``, ``forgotten``, ``operator_force_closed``, ``account_unknown``);
    ``resume`` is true when the next input resumes a new generation of a closed session. Every refusal is strictly
    pre-input (zero bytes written to the runtime before refusal). Background tasks admit a Send when ``turn.state``
    is ``idle`` and no earlier input is unconsumed (directly on Claude/OpenCode and on Neon under M9-A; under M9-B
    Neon refuses open background-wait RPCs truthfully as ``bg_rpc_open``). ``only_if_idle=False`` waives only
    the active-turn rule on an alive process; all other admission boundaries still apply."""
    if bg_prompt_supported is None:
        bg_prompt_supported = NEON_BG_PROMPT_SUPPORTED

    def no(code):
        return {'ok': False, 'code': code, 'resume': False}

    if isinstance(card, dict) and card.get('forgotten'):
        return no('forgotten')
    if isinstance(card, dict) and card.get('operator_force_closed'):
        return no('operator_force_closed')
    if _get(card, 'close', 'state') == 'closing':
        return no('closing')
    if _not_current(card):
        return no('unknown')
    if any(fault.get('code') in ('launch_blocked', 'launch_failed') for fault in card.get('faults') or ()):
        return no('not_ready')
    process = _get(card, 'process', 'state')
    if process == 'absent':
        if card.get('runtime') == 'neon':
            acct = card.get('account')
            if not (isinstance(acct, dict) and isinstance(acct.get('identity'), str) and acct['identity']
                    and isinstance(acct.get('label'), str) and acct['label']):
                return no('account_unknown')
        return {'ok': True, 'code': None, 'resume': True}
    if process in ('starting', 'draining', 'unknown') or _get(card, 'process', 'ready') is not True:
        return no('not_ready')
    turn_state = _get(card, 'turn', 'state')
    episode = card.get('episode') if isinstance(card.get('episode'), dict) else {}
    episode_state = episode.get('state')
    work = card.get('work') if isinstance(card.get('work'), dict) else {}
    pending = _count(work.get('pending_inputs'))
    raw_unconsumed = work.get('unconsumed_inputs') if 'unconsumed_inputs' in work else None
    unconsumed = (_count(raw_unconsumed)
                  if type(raw_unconsumed) is int and raw_unconsumed >= 0 else pending)
    # Rule 5: active model turn only (waived by only_if_idle=False when process is alive).
    if turn_state == 'in_progress' and (only_if_idle or process != 'alive'):
        return no('own_turn')
    # Rule 5a: unknown turn state.
    if turn_state == 'unknown':
        return no('unknown')
    # Rule 5b: idle turn with an open episode.
    if turn_state == 'idle' and episode_state == 'open':
        if unconsumed > 0 or episode.get('consumed') is False:
            return no('pending_input')
        if _count(work.get('running')) > 0 or work.get('native_idle') is False:
            if card.get('runtime') == 'neon' and not bg_prompt_supported:
                return no('bg_rpc_open')
            # Admitted past rules 5b and 6; rules 7 (wake_due), 8 (retry), and 9 (wake unknown) still apply.
        else:
            return no('episode_open')
    # Rule 6: unconsumed inputs, or non-open episode with pending inputs.
    if unconsumed > 0 or (episode_state != 'open' and pending > 0):
        return no('pending_input')
    # Rule 7: due wake-up turn.
    if work.get('wake') == 'pending':
        return no('wake_due')
    # Rule 8: unsettled native retry.
    if work.get('retry'):
        return no('retry')
    # Rule 9: unknown wake state.
    if work.get('wake') == 'unknown':
        return no('unknown')
    return {'ok': True, 'code': None, 'resume': False}


# @beacon[
#   id=opc@session_card.socket_occupied,
#   slice_labels=opc-session-lifecycle,opc-seat-lifecycle,
#   kind=ast,
#   comment=Socket writer exclusion over card/1 for all three runtimes; an absent process releases only with proof and no unreleased generation, and unknown is occupied.,
# ]
def socket_occupied(card):
    """Whether a writer may still hold the session's socket (§3.3; ``oc_agy.socket_occupied``'s rule, now one function
    for three runtimes). Unknown is occupied: a card that is not current, an absent process without proof or with a
    generation release still outstanding (``process.unreleased_generations > 0``: a proved-absent owner does not free
    a socket no generation released), a process whose owner is unknown (today's rule: an owner neither owned nor gone
    occupies), and any other state whose turn, inputs, tasks, wake and coverage are not positively empty."""
    if _not_current(card):
        return True
    if card.get('forgotten'):
        return False
    process = _get(card, 'process', 'state')
    if process == 'absent':
        if _count(_get(card, 'process', 'unreleased_generations')) > 0:
            return True
        return _get(card, 'process', 'absence_proved') is not True
    if process == 'unknown':
        return True
    return not (_get(card, 'turn', 'state') == 'idle' and _get(card, 'episode', 'state') != 'open'
                and _get(card, 'work', 'pending_inputs') == 0 and _get(card, 'work', 'running') == 0
                and _get(card, 'work', 'wake') == 'none' and _get(card, 'work', 'coverage') == 'complete')


# @beacon[
#   id=opc@session_card.may_close,
#   slice_labels=opc-session-lifecycle,
#   kind=ast,
#   comment=The sole close gate for engine admission and atomic host recheck. Handover bypasses one idle parked background-wait open episode plus recovery background waits and grace but preserves active turns pending inputs retry unknown coverage schedules advisories and holds; force is normalized to forced at the caller boundary.,
# ]
def may_close(card, *, mode, now_mono=None, boot_id=None, not_before=None):
    """Return the sole mode-specific close verdict, with every clock supplied by the caller.

    Handover preserves rules 0–4, 6, pending inputs in 7, 9–12, 14, 15a and 16. Only an idle parked
    background-wait open episode in rule 6, recovery in rule 7, background waits in rule 8 and
    settlement/grace in rules 18–19 are bypassed. ``force`` is not a card mode: database/RPC callers
    normalize it to historical ``forced``. Automatic mode needs host ``now_mono`` and ``boot_id``;
    ``not_before`` is its epoch floor.
    """
    if mode not in CLOSE_MODES:
        raise ValueError(f"may_close's mode is one of {', '.join(CLOSE_MODES)}, not {mode!r}")
    if mode == 'automatic' and (_number(now_mono) is None or not isinstance(boot_id, str)):
        raise ValueError('the automatic mode judges at a host monotonic now_mono on a boot_id')

    def no(code, eligible_at=None):
        return {'ok': False, 'code': code, 'eligible_at': eligible_at}
    ok = {'ok': True, 'code': None, 'eligible_at': None}
    if _not_current(card):                                                                       # 0
        return no('card_behind')
    process = _get(card, 'process', 'state')
    if card.get('forgotten') or process in ('absent', 'none'):                                   # 1
        return no('gone')
    if _get(card, 'close', 'state') != 'none':                                                   # 2
        return no('closing')
    terminal = mode in ('forced', 'final')
    if process == 'unknown':                                                                     # 3
        return ok if terminal else no('owner_uncertain')
    if process in ('starting', 'draining') or _get(card, 'process', 'ready') is not True:        # 4
        return ok if terminal and _get(card, 'process', 'witness') else no('not_ready')
    if terminal:                                                                                # 5
        return ok
    parked_wait = (mode == 'handover' and _get(card, 'turn', 'state') == 'idle'
                   and _get(card, 'episode', 'state') == 'open'
                   and _count(_get(card, 'work', 'pending_inputs')) == 0
                   and _count(_get(card, 'work', 'unconsumed_inputs')) == 0
                   and (_count(_get(card, 'work', 'running')) > 0
                        or _get(card, 'work', 'wake') != 'none'
                        or _get(card, 'work', 'native_idle') is not True))
    if (_get(card, 'turn', 'state') != 'idle'
            or (_get(card, 'episode', 'state') == 'open' and not parked_wait)):                  # 6
        return no('own_turn')
    if (_count(_get(card, 'work', 'pending_inputs')) > 0                                      # 7
            or (mode != 'handover' and _get(card, 'work', 'recovery'))):
        return no('pending_input')
    if mode != 'handover' and (                                                              # 8
            _get(card, 'work', 'wake') != 'none' or _count(_get(card, 'work', 'running')) > 0
            or _get(card, 'work', 'native_idle') is not True):
        return no('wake_due')
    if _get(card, 'work', 'retry'):                                                              # 9
        return no('retry')
    if _get(card, 'work', 'coverage') == 'unknown':                                              # 10
        return no('work_unknown')
    if _get(card, 'schedule', 'calls'):                                                          # 11
        return no('schedule')
    if _get(card, 'schedule', 'coverage') == 'unknown':                                          # 12
        return no('schedule_unknown')
    if mode == 'operator':                                                                       # 13
        return ok
    if _get(card, 'work', 'advisories'):                                                         # 14
        return no('advisory')
    lifetime = card.get('class')
    # 15: unknown has the longest grace; its class_unknown item is a launcher to-do (rev 2.4).
    if lifetime == 'job' and _get(card, 'episode', 'state') == 'none':                           # 15a
        return no('never_started')
    if _open_hold(card):                                                                         # 16
        return no('held')
    if mode == 'handover':
        return ok
    # 17: removed at rev 2 (every class joins the collector at H2's activation; a hold only extends a stay).
    since = card.get('settled_since') if isinstance(card.get('settled_since'), dict) else None
    if since is None or _number(since.get('mono')) is None or since.get('boot_id') != boot_id:  # 18
        return no('not_settled')
    floor = _number(not_before)
    eligible_at = max(since['mono'], floor if floor is not None else since['mono']) + GRACE[lifetime]
    if now_mono < eligible_at:                                                                   # 19
        return no('grace', eligible_at)
    return ok                                                                                    # 20


# @beacon[
#   id=opc@collection_bound,
#   slice_labels=opc-session-lifecycle,
#   kind=ast,
#   comment=Canonical collection-blocked span without an age read; own_turn uses STALL_BUSY during active work and QUIET otherwise. Unknown work schedule ownership and other collection-only refusals use the existing class grace and become collection_blocked rather than work stalls.,
# ]
def collection_bound(card: dict | None, code: str | None) -> int | None:
    """The collection deadline's span, never an age read; unknown collection evidence uses the class grace."""
    card = card if isinstance(card, dict) else {}
    if code == 'own_turn':
        if any(_reason_code(row) == 'self_started_turn' and row.get('disposed') is None
               for row in card.get('items') or ()):
            return None
        busy = (_get(card, 'turn', 'state') == 'in_progress'
                or _count(_get(card, 'work', 'running')) > 0
                or _get(card, 'work', 'wake') == 'pending'
                or _get(card, 'work', 'native_idle') is False)
        return STALL_BUSY if busy else QUIET
    if code in ('wake_due', 'retry'):
        return STALL_BUSY
    if code in ('pending_input', 'not_ready'):
        return QUIET
    if code in ('advisory', 'work_unknown', 'schedule_unknown', 'owner_uncertain',
                'never_started', 'class_unknown', 'collection_refused'):
        return GRACE[card.get('class', 'unknown')]
    return None


def _settlement_blockers(card, watched_count):
    """List each failed strict-settlement clause, in contract order."""
    tests = [
        ('forgotten', card.get('forgotten') is not None),
        ('closing', _get(card, 'close', 'state') != 'none'),
        ('process_not_alive', _get(card, 'process', 'state') != 'alive'),
        ('process_not_ready', _get(card, 'process', 'ready') is not True),
        ('turn_in_progress', _get(card, 'turn', 'state') == 'in_progress'),
        ('turn_unknown', _get(card, 'turn', 'state') not in ('idle', 'in_progress')),
        ('episode_open', _get(card, 'episode', 'state') == 'open'),
        ('episode_unknown', _get(card, 'episode', 'state') not in ('none', 'closed', 'open')),
        ('work_unknown', _get(card, 'work', 'coverage') != 'complete'),
        ('work_running', _get(card, 'work', 'running') != 0),
        ('wake_pending', _get(card, 'work', 'wake') == 'pending'),
        ('wake_unknown', _get(card, 'work', 'wake') not in ('none', 'pending')),
        ('pending_inputs', _get(card, 'work', 'pending_inputs') != 0),
        ('retry', bool(_get(card, 'work', 'retry'))),
        ('recovery', bool(_get(card, 'work', 'recovery'))),
        ('not_native_idle', _get(card, 'work', 'native_idle') is not True),
    ]
    blockers = [reason_obj(code, allowed=BLOCK_CODES) for code, fails in tests if fails]
    blockers.extend(reason_obj('advisory', subtype=code, allowed=BLOCK_CODES)
                    for code in _get(card, 'work', 'advisories', []) or ())
    if _open_hold(card):
        blockers.append(reason_obj('held', allowed=BLOCK_CODES))
    if watched_count:
        blockers.append(reason_obj('watched', allowed=BLOCK_CODES))
    return blockers


def _close_eligibility(card, context, watched_count):
    """Project automatic admission without inventing a monotonic clock."""
    mono, boot = _number(context.get('now_mono')), context.get('boot_id')
    if mono is not None and isinstance(boot, str):
        answer = may_close(card, mode='automatic', now_mono=mono, boot_id=boot,
                           not_before=context.get('not_before'))
    else:
        answer = may_close(card, mode='operator')
        if answer['ok']:
            code = ('advisory' if _get(card, 'work', 'advisories') else
                    'never_started' if card.get('class') == 'job' and _get(card, 'episode', 'state') == 'none' else
                    'held' if _open_hold(card) else 'watched' if watched_count else 'clock_not_supplied')
            answer = {'ok': None if code == 'clock_not_supplied' else False, 'code': code, 'eligible_at': None}
    if answer['ok'] is True and watched_count:
        answer = {'ok': False, 'code': 'watched', 'eligible_at': None}
    return {'eligible': answer['ok'], 'code': answer['code'],
            'advisory_detail': list(_get(card, 'work', 'advisories', []) or ()) if answer['code'] == 'advisory' else [],
            'eligible_at': answer['eligible_at']}


# @beacon[
#   id=opc@assess,
#   slice_labels=opc-session-lifecycle,opc-seat-lifecycle,
#   kind=ast,
#   comment=Pure six-group assessment of thirteen orthogonal facts from card/1 and explicit context, including the card's launch prompt-drift labels as evidence; unknown coverage masks stored phase reasons while preserving writer currency reasons, never becomes idle or authorized, and reads no process or clock; send admission, settlement blockers and diagnostics are closed reason objects.,
# ]
def assess(card: dict | None, *, context: dict | None = None,
           observed_at: float | None = None, now: float | None = None) -> dict:
    """Assess identity, observation, lifecycle, work, collection and diagnostics without mutating inputs.

    Context supplies Program Core's watched count, coverage, birth attribution and optional landing,
    holder or close row. Machine quiet remains external; all clocks are supplied by the caller.
    Unknown coverage explains the missing observation rather than reporting a stored phase as live.
    """
    ctx = context if isinstance(context, dict) else {}
    c = card if isinstance(card, dict) else {}
    coverage = ctx.get('coverage_state')
    writer = c.get('writer') if isinstance(c.get('writer'), dict) else {}
    faults = c.get('faults') if isinstance(c.get('faults'), (list, tuple)) else ()
    raw_advisories = _get(c, 'work', 'advisories', [])
    malformed = (not all(isinstance(c.get(k), dict) for k in (*STATE_GROUPS, 'close'))
                 or not isinstance(c.get('faults', []), (list, tuple))
                 or any(not isinstance(f, dict) for f in faults)
                 or not isinstance(c.get('holds', []), (list, tuple))
                 or not isinstance(raw_advisories, (list, tuple)))
    unknown = _not_current(card) or malformed or coverage in ('silent', 'not_offered', 'not_indexed', 'unknown')
    status = 'unknown' if unknown else 'stale' if coverage == 'stale' else 'current'
    basis = None if unknown else card
    watched = _count(ctx.get('watched_count'))
    ph = 'unknown' if unknown else effective_phase(card, watched_count=watched)
    state, reason = (None, None) if unknown else lifecycle_state(
        card, archived=bool(ctx.get('archived')), fresh_socket_gone=bool(ctx.get('fresh_socket_gone')))
    blockers = ([reason_obj('observation_unknown', allowed=BLOCK_CODES)] if unknown
                else _settlement_blockers(card, watched))
    advisories = list(raw_advisories) if isinstance(raw_advisories, (list, tuple)) else []
    eligibility = ({'eligible': None, 'code': 'card_behind', 'advisory_detail': [], 'eligible_at': None}
                   if unknown else _close_eligibility(card, ctx, watched))
    bound = None if unknown else collection_bound(card, eligibility['code'])
    send = may_send(basis, only_if_idle=ctx.get('only_if_idle', True),
                    bg_prompt_supported=ctx.get('bg_prompt_supported'))
    send_status = ('admitted' if send['ok'] else 'busy' if send['code'] in (
        'own_turn', 'pending_input', 'wake_due', 'retry', 'bg_rpc_open', 'episode_open') else 'refused')
    send_reason = None if send['code'] is None else reason_obj(send['code'], allowed=SEND_CODES)
    process = _get(c, 'process', 'state', 'unknown')
    process_kept = (None if unknown or process == 'unknown' else
                    True if process in ('starting', 'alive', 'draining') else
                    False if process in ('absent', 'none') else None)
    close_row = ctx.get('close_row') if isinstance(ctx.get('close_row'), dict) else None
    admission = ({k: close_row.get(k) for k in ('state', 'close_id', 'generation', 'mode', 'decider')}
                 if close_row is not None else None)
    released = _get(c, 'process', 'released')
    release = {'generation': c.get('generation'),
               'state': 'released' if released is True else 'releasing' if released is False else 'none',
               'outstanding': [], 'released_at': None, 'stuck_since': None}
    if close_row is not None:
        release.update(generation=close_row.get('generation', c.get('generation')),
                       outstanding=copy.deepcopy(close_row.get('release_outstanding') or []),
                       released_at=close_row.get('released_at'), stuck_since=close_row.get('stuck_since'))
        if close_row.get('state') in ('releasing', 'released', 'release_stuck'):
            release['state'] = close_row['state']
    codes = []
    if eligibility['eligible'] is False and (bound is not None or eligibility['code'] == 'advisory'):
        codes.append(reason_obj('collection_blocked', subtype=eligibility['code'], allowed=DIAG_CODES))
    codes += [reason_obj('writer_' + key, detail={'tick_age_ms': writer.get('tick_age_ms')} if key == 'stalled' else None,
                         allowed=DIAG_CODES)
              for key in ('stalled', 'behind') if writer.get(key) is True]
    codes += [reason_obj(f['code'], allowed=DIAG_CODES) for f in faults
              if isinstance(f, dict) and isinstance(f.get('code'), str) and f['code'] in DIAG_CODES]
    unique, seen = [], set()
    for diag in codes:
        identity = (diag['code'], diag['subtype'])
        if identity not in seen:
            seen.add(identity)
            unique.append(diag)
    codes = unique
    reasons = phase_reasons(None if malformed else card) if malformed or _not_current(card) or not unknown else []
    if coverage in ('silent', 'not_offered', 'not_indexed', 'unknown'):
        reasons.append(f'backend coverage is {coverage}')
    if not unknown and phase(card) == 'done' and watched:
        reasons.append(f"{_plural(watched, 'owned watch')} still open")
    identity = c.get('identity') if isinstance(c.get('identity'), dict) else {}
    labels = c.get('labels') if isinstance(c.get('labels'), dict) else {}
    return {
        'identity': {'id': c.get('id'), 'runtime': c.get('runtime'), 'native_id': c.get('native_id'),
                     'generation': c.get('generation'), 'lifetime_class': c.get('class', 'unknown'),
                     **{k: identity.get(k) for k in IDENTITY_KEYS},
                     'accounting_owner': ctx.get('accounting_owner') or labels.get('accounting_owner'),
                     'prompt_drift': prompt_drift_of(c)},
        'observation': {'status': status, 'as_of': _number(now),
                        'observed_at': _number(observed_at) if observed_at is not None else _number(c.get('updated_at')),
                        'source_revision': ctx.get('source_revision') or c.get('version'), 'coverage': coverage,
                        'writer_stalled': writer.get('stalled') is True, 'writer_behind': writer.get('behind') is True,
                        'unknown_codes': list(c['unknown']) if isinstance(c.get('unknown'), (list, tuple, set)) else []},
        'lifecycle': {'state': state, 'end_reason': reason, 'resumable': None if state is None else state == 'closed',
                      'process_state': process, 'absence_proved': _get(c, 'process', 'absence_proved') is True,
                      'process_kept': process_kept, 'socket_occupied': socket_occupied(basis)},
        'work': {'phase': ph, 'turn_live': None if ph == 'unknown' else ph in LIVE_PHASES,
                 'turn_completed': None if ph == 'unknown' else ph in ('done', 'attention', 'gone'),
                 'ended_class': 'ended' if ph in ('done', 'attention', 'gone') else None,
                 'settled': None if unknown else not blockers, 'settlement_blockers': blockers,
                 'advisories': advisories, 'watched_count': watched,
                 'recoverable': None if unknown else bool(_get(c, 'work', 'recovery')),
                 'can_receive_now': {'status': send_status, **send, 'reason': send_reason},
                 'authored_landing': copy.deepcopy(ctx.get('landing')) if isinstance(ctx.get('landing'), dict) else None},
        'collection': {'close_state': _get(c, 'close', 'state', 'unknown'), 'close_eligibility': eligibility,
                       'collection_bound': bound, 'close_admission': copy.deepcopy(admission), 'release': release},
        'diagnostics': {'codes': codes, 'reasons': reasons,
                        'stuck': bool((admission or {}).get('state') in ('close_stuck', 'release_stuck')
                                      or release['state'] == 'release_stuck'),
                        'health': copy.deepcopy(ctx.get('holder')) if isinstance(ctx.get('holder'), dict) else None},
    }


# ------------------------------------------------------------------------------------ the stored forms' adapters (§3.5)

def _loads(value):
    if isinstance(value, (str, bytes)):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def _stored_levels(body):
    """A stored ``card1``'s holds and items, as of that card (FA-5.2's guard), or ``[]``."""
    stored = body.get('card1') if isinstance(body.get('card1'), dict) else {}
    return stored.get('holds') or [], stored.get('items') or []


def _answer_writer(built, writer):
    """Keep the read path's age without letting it replace the adapter's own currency judgment."""
    if isinstance(writer, dict):
        for key in ('tick_age_ms', 'stalled'):
            if key in writer:
                built['writer'][key] = writer[key]
    return built


def _from_stored(stored, *, version, store, overlay=None, writer=None):
    # The adapters replace nested groups copy-on-write; batch projection needs no recursive copy.
    built = dict(stored)
    built.setdefault('account', None)
    built['version'] = version
    built['store'] = store
    if overlay:
        overlay(built)
    built['writer'] = {'tick_age_ms': None, 'stalled': False, 'behind': False}
    return _answer_writer(_answer_writer(built, stored.get('writer')), writer)


# @beacon[
#   id=opc@session_card.from_claude_row,
#   slice_labels=opc-session-lifecycle,
#   kind=ast,
#   comment=Adapt stored cards or the Catalog flat body with copy-on-write currency overlays; preserve the input, answer-time writer age and unknown missing or behind cards without recursive hot-path copying.,
# ]
def from_claude_row(row, *, store_identity):
    """A Claude Catalog stored ``cards`` row, or its flat answered body with currency keys, as ``card/1``.
    When ``card`` is absent the row itself is the body. It takes ``body['card1']`` and
    overlays the ``version`` column, ``settled_since.at`` from the live ``settled_at`` column (no live start: no span),
    ``process.state`` ``unknown`` when the row is not ``resident`` and the card says ``alive``, and ``store``. A card
    whose ``record_rowid`` is not the session record's current rowid (``session_rowid``, joined in by the read path;
    absent counts as not proved current) answers the identity with unknown state groups, ``writer.behind``, and the
    stored holds and items as of that card. A body without ``card1`` answers unknown with no holds or items.
    The read path's writer age survives either form; nested overlays are copy-on-write and currency comes
    only from this adapter's rowid check."""
    row = row if isinstance(row, dict) else {}
    body = _loads(row['card']) if 'card' in row else row
    writer = row.get('writer') or body.get('writer') or _loads(body.get('card1')).get('writer')
    store = {'kind': 'host_claude', 'identity': store_identity}
    version = row.get('version') if type(row.get('version')) is int else 0
    identity = {'program': body.get('program'), 'socket': body.get('socket'), 'parent': body.get('parent'),
                'role': body.get('role'), 'agent': body.get('agent')}
    common = {'id': body.get('id') or row.get('sid'), 'runtime': 'claude', 'native_id': body.get('native_uuid'),
              'generation': body.get('generation') if type(body.get('generation')) is int else None,
              'identity': identity, 'labels': body.get('labels'), 'store': store, 'version': version}
    current = (type(row.get('session_rowid')) is int and row.get('record_rowid') == row.get('session_rowid'))
    if not current:
        holds, items = _stored_levels(body)
        return _answer_writer(unknown_card(**common, holds=holds, items=items, behind=True, codes=['card_stale']),
                              writer)
    if not isinstance(body.get('card1'), dict):
        return _answer_writer(unknown_card(**common, codes=['card1_missing']), writer)

    def overlay(built):
        since = built.get('settled_since')
        if isinstance(since, dict):
            at = _number(row.get('settled_at'))
            built['settled_since'] = None if at is None else {**since, 'at': at}
        if not row.get('resident') and _get(built, 'process', 'state') == 'alive':
            built['process'] = {**built['process'], 'state': 'unknown'}
            built['unknown'] = list(dict.fromkeys([*built.get('unknown', []), 'owner']))
    return _from_stored(body['card1'], version=version, store=store, overlay=overlay, writer=writer)


# @beacon[
#   id=opc@session_card.from_neon_body,
#   slice_labels=opc-session-lifecycle,
#   kind=ast,
#   comment=Adapt the stored Neon body into card/1 and keep answer-time writer age; a pending or behind card reads unknown while a stale card keeps its stored holds and items.,
# ]
def from_neon_body(body, *, version, card_version, card_pending, store_identity):
    """A Neon ``agy_cards.body`` as ``card/1``. When the card is pending or behind its record (``card_pending``, or
    ``card_version`` not at ``version``: part 1 §5.7, FA-5.2) it answers the identity with unknown state groups and
    ``writer.behind``; a stale card keeps its stored holds and items as of ``card_version``, a pending one answers them
    ``[]``, and the newer version is never laid over an old ``card1``. Otherwise it takes ``body['card1']`` and
    overlays ``version`` and ``store``. ``body`` needs at least the execution's id. Answer-time writer age survives
    current, stale and pending forms without replacing this adapter's own behind judgment."""
    body = body if isinstance(body, dict) else {}
    writer = body.get('writer') or _loads(body.get('card1')).get('writer')
    store = {'kind': 'host_neon', 'identity': store_identity}
    identity = {key: body.get(key) for key in IDENTITY_KEYS}
    common = {'id': body.get('id') or body.get('execution_id'), 'runtime': 'neon',
              'native_id': body.get('native_session_id'),
              'generation': body.get('generation') if type(body.get('generation')) is int else None,
              'identity': identity, 'labels': body.get('labels'), 'store': store,
              'version': version if type(version) is int else 0}
    current = (not card_pending and type(version) is int and type(card_version) is int and card_version >= version)
    if not current:
        if card_pending or type(card_version) is not int:
            return _answer_writer(unknown_card(**common, behind=True, codes=['card_pending']), writer)
        holds, items = _stored_levels(body)
        return _answer_writer(unknown_card(**common, holds=holds, items=items, behind=True, codes=['card_stale']),
                              writer)
    if not isinstance(body.get('card1'), dict):
        return _answer_writer(unknown_card(**common, codes=['card1_missing']), writer)
    return _from_stored(body['card1'], version=version, store=store, writer=writer)


# @beacon[
#   id=opc@session_card.from_meta_row,
#   slice_labels=opc-session-lifecycle,
#   kind=ast,
#   comment=The three stored forms' adapters; a form without card1 reads unknown.,
# ]
def from_meta_row(row, *, index_identity):
    """An OpenCode session's Meta row as ``card/1``: ``facts.card1`` (Program Core's writer writes it) with the
    ``version`` column and ``store`` overlaid; a row without ``card1`` answers unknown."""
    row = row if isinstance(row, dict) else {}
    facts = _loads(row.get('facts'))
    store = {'kind': 'engine', 'identity': index_identity}
    version = row.get('version') if type(row.get('version')) is int else 0
    if isinstance(facts.get('card1'), dict):
        return _from_stored(facts['card1'], version=version, store=store)
    labels = facts.get('labels') if isinstance(facts.get('labels'), dict) else {}
    identity = {'program': row.get('program'), 'socket': row.get('socket'), 'parent': row.get('parent'),
                'role': row.get('role'), 'agent': facts.get('agent')}
    return unknown_card(id=row.get('id'), runtime='opencode', native_id=row.get('id'), identity=identity,
                        labels=labels, store=store, version=version, codes=['card1_missing'])
