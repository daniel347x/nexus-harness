"""The pure selection rules every reader shares (contract rev 1 §3): one copy, here, and nowhere else.

Pure functions of one session record: no host import, no I/O, no clock unless passed in, so the host, the Catalog,
the Reader, the scripts and the Manager App all import the same rule and cannot drift. The old names stay where they
were as one-line re-exports (``host.list_live``, ``host.list_kept_regardless_of_age``, ``host.list_recency``,
``host.list_program``, ``oc_backend.seat_busy``, ``collection.collection_refusal(session)``,
``oc_claude.session_row``); a second copy of a rule
anywhere is a bug (``scripts/test_claude_rules_bite.py`` fails on one).

K0 moved the rules that existed as functions. The rest of §3's rules are stubs here until their lines write them by
moving today's inline code: ``socket_core`` and ``summary_of`` (inline in ``host.list_view``), ``start_settled`` (the
record-only clauses of ``Host.finished_at_start``), ``model_key`` and ``quota_group`` (new with the cards).
"""
import math
import re

LIST_ENDED_STATES = ('exited', 'exited_draining', 'ownership_unknown', 'launch_failed', 'collected')
"""The states the pane's ClaudeFacade._ended calls ended (beside an owner gone or draining, or an exit code)."""

_PROGRAM_HANDLE = re.compile(r'\[ap:([A-Z0-9]{6})\]')
_PROGRAM_CORE = re.compile(r'[A-Z0-9]{6}')


def recency(record):
    """The newest moment the record knows of: its last output, input, generation start or first launch (None = no
    timestamp at all, which is never taken for old)."""
    stamps = [record.get(key) for key in ('last_activity_at', 'last_input_at', 'context_generation_started_at',
                                          'first_launched_at')]
    stamps = [value for value in stamps if type(value) in (int, float) and math.isfinite(value)]
    return max(stamps) if stamps else None


def is_kept(record):
    """Live or busy: an owner not proved gone, an input awaiting its result, or a pending recovery."""
    from ..settlement import owner_proved_gone
    return bool(not owner_proved_gone(record) or record.get('pending_message_uuids') or record.get('pending_recovery'))


def is_live(record):
    """``list(live=True)``'s rule: every record the pane does not call ended (ClaudeFacade._ended: an ended state, an
    owner gone or draining, or an exit code), plus every one :func:`is_kept` keeps. A superset of the pane's live
    rows, never a subset: the pane re-filters, and a subset would hide a row."""
    ended = (record.get('state') in LIST_ENDED_STATES or record.get('owner') in ('gone', 'draining')
             or record.get('exit_code') is not None)
    return not ended or is_kept(record)


def program_of(record):
    """The record's program core by the pane's own rule (ClaudeFacade._lineage): ``program`` that is exactly
    ``[ap:CORE]`` (six capitals or digits), else the launch label ``program_core``; None when neither is a core."""
    labels = record.get('labels') if isinstance(record.get('labels'), dict) else {}
    program = record.get('program') if isinstance(record.get('program'), str) else ''
    found = _PROGRAM_HANDLE.fullmatch(program.strip())
    core = found.group(1) if found else labels.get('program_core')
    return core if isinstance(core, str) and _PROGRAM_CORE.fullmatch(core) else None


# @beacon[
#   id=opc@rules.is_busy,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Whether one host record is live work: launching, accepted input, a native turn, background tasks or retry, a scheduled recovery (it will wake the seat) or unknown ownership; the socket guard and the seat cap both use it (oc_backend.seat_busy re-exports it).,
# ]
def is_busy(record):
    """True while a host record may still do work. Unknown ownership counts as busy; so does a pending recovery,
    which will wake the seat later (the fallback trap, recon §5)."""
    if record.get("owner") == "unknown" or record.get("state") == "ownership_unknown":
        return True
    if record.get("state") in ("launching", "initializing"):
        return True
    if record.get("pending_message_uuids") or record.get("pending_recovery"):
        return True
    if record.get("owner") in ("host", "draining"):
        if record.get("native_session_state") in ("running", "requires_action"):
            return True
        if (record.get("background_unsettled") or record.get("background_tasks") or record.get("native_retry_active")
                or record.get("native_queued_turns") or record.get("native_wake_pending")):
            return True
    return False


# @beacon[
#   id=opc@rules.collection_refusal,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Version-independent collector admission: the plain reason one live process may not be collected (a missing or malformed native capability signal in its record), or None; generation is the live session's own (collection.collection_refusal(session) passes it).,
# ]
def collection_refusal(record, generation=None):
    """Why this process may not be collected, or None: its own native capability evidence.

    Never a version check. Every signal is read from this generation's own native output, so a
    Claude Code release that drops or renames one refuses exactly the processes that lack it.
    ``generation`` is the live session's generation (the record's own when not given).
    """
    generation = record.get('generation') if generation is None else generation
    launch = record.get('launch') or {}
    if not isinstance(launch, dict):
        return 'launch record malformed'
    envelope = launch.get('collector_envelope') or {}
    if not isinstance(envelope, dict) or envelope.get('eligible') is not True:
        return 'launch envelope not collectable: ' + '; '.join(
            (envelope.get('reasons') if isinstance(envelope, dict) else None) or ['no qualified envelope'])
    settings = record.get('native_effective_settings')
    if not isinstance(settings, dict) or record.get('native_effective_settings_generation') != generation:
        return 'no native effective-settings readback for this generation'
    for key in ('autoCompactEnabled', 'idleCompaction', 'autoMemoryEnabled', 'fastMode'):
        if settings.get(key) is not False:
            return f'native effective setting {key} is not reported false'
    if settings.get('hooks'):
        return 'native effective settings carry hooks'
    for key, value in settings.items():
        feature = ''.join(character.lower() for character in key if character.isalnum())
        if any(part in feature for part in ('suggestion', 'progresssummar', 'sidequestion', 'observer', 'monitor', 'cron')):
            if value not in (None, False, 0, '', '0', 'false'):
                return f'native effective setting {key} enables an auxiliary feature'
    env = settings.get('env')
    if not isinstance(env, dict):
        return 'native effective settings report no env block'
    if env.get('DISABLE_CRON') != '1':
        return 'native effective env does not report DISABLE_CRON=1'
    if not any(env.get(name) == '1' for name in
               ('CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS', 'CLAUDE_CODE_SDK_READS_SESSION_STATE')):
        return 'native effective env does not report session-state events on'
    turned = any(record.get(key) is not None for key in
                 ('primary_turn_cursor', 'last_result_cursor', 'last_assistant_cursor'))
    if turned and record.get('native_state_push_cursor') is None:
        return 'ran a turn but never pushed session_state_changed (session-state events missing)'
    if record.get('unknown_system_subtypes'):
        return 'unrecognised native system subtype(s): ' + ', '.join(record['unknown_system_subtypes'])
    return None


# @beacon[
#   id=opc@rules.card_of,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=One host record in the shape the oc_* listings use (an OpenCode session dict's useful fields): the card body's base (contract rev 1 §2; oc_claude.session_row re-exports it; line A alone adds §2's extra keys here). Pure.,
# ]
def card_of(record):
    """One host record in the shape the oc_* listings use (an OpenCode session dict's useful fields)."""
    labels = record.get("labels") or {}
    return {"id": record.get("execution_id"), "backend": "claude", "title": labels.get("title") or "",
            "kind": labels.get("kind") or record.get("role"), "quick": bool(labels.get("quick")),
            "role": record.get("role"), "agent": record.get("agent"), "program": record.get("program"),
            "socket": record.get("socket"), "parent": record.get("parent"),
            "model": record.get("requested_model"), "effort": record.get("requested_effort"),
            "created": record.get("first_launched_at") or record.get("context_generation_started_at"),
            "busy": is_busy(record), "state": record.get("state"), "owner": record.get("owner"), "labels": labels,
            "archived": bool(record.get("archived"))}   # a tombstone: trimmed into 📦 History, never resumable


def _owed(name, line):
    raise NotImplementedError(f'catalog.rules.{name} is a K0 stub: {line} moves today\'s code here (contract rev 1 §3)')


def start_settled(record):
    """The record-only clauses of ``Host.finished_at_start`` (the card's ``settled``)."""
    _owed('start_settled', 'line A or E')


def socket_core(value):
    """A socket handle's identity: its AP core, else the stripped text (today inline in ``host.list_view``)."""
    _owed('socket_core', 'line A')


def model_key(model):
    """The canonical key of a model name, for the card's ``model`` column."""
    _owed('model_key', 'line A')


def quota_group(record):
    """Canonical JSON of the record's quota frame's annual label and revision, account identity, epoch and label."""
    _owed('quota_group', 'line A')


def summary_of(record):
    """Today's ``list summary`` row of one record (today inline in ``host.list_view``)."""
    _owed('summary_of', 'line A')
