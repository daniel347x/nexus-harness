"""The pure selection rules every reader shares (contract rev 1 §3): one copy, here, and nowhere else.

Pure functions of one session record: no host import, no I/O, no clock unless passed in, so the host, the Catalog,
the Reader, the scripts and the Manager App all import the same rule and cannot drift. The old names stay where they
were as one-line re-exports (``host.list_live``, ``host.list_kept_regardless_of_age``, ``host.list_recency``,
``host.list_program``, ``oc_backend.seat_busy``, ``collection.collection_refusal(session)``,
``oc_claude.session_row``); a second copy of a rule
anywhere is a bug (``scripts/test_claude_rules_bite.py`` fails on one).

K0 moved the rules that existed as functions; line A moved ``socket_core`` and ``summary_of`` (``host.list_view``
keeps its inline copies only while it is the frozen oracle, contract clarification [ap:BQKQDF] 8) and wrote
``model_key``, ``quota_group`` and ``has_fault`` with the cards; line E moved ``start_settled`` (the record-only
clauses of ``Host.finished_at_start``); line D moved the window rule out of ``list_v1`` (``window_admits``, and
``in_window`` for a record or summary row, which the Manager App's held rows select by) and the tombstone's archive
time out of the card writer (``archived_ms``). ``RULES_VERSION`` names this file's card-derived rules: any change to
one of them bumps it, and the Catalog restages every card once, in bounded batches.
"""
import json
import math
import re

RULES_VERSION = 3
"""The version of the rules a card is derived with (catalog_meta's ``rules_version``); bump it with any rule change
(2: ``start_settled`` gives every card its real ``settled``, line E; 3: ``card_of`` carries ``waiting`` via ``is_waiting``)."""

START_SETTLED_VERSION = 1
"""The version of ``start_settled`` alone, the rule behind the card's ``settled`` (line E, [ap:BQKQDF] 99(4)(b),
114(1)): bump it, with ``RULES_VERSION``, whenever that answer can change (its clauses, ``START_UNSETTLED_FIELDS``, or
the two rules it calls, ``settlement.owner_proved_gone`` and ``supervision.quota_halt_active``). A restage for any
other rule or card change keeps the start by index, since line E's stamp in catalog_meta names this version; a bump
makes the next start walk every record until the restage completes. ``scripts/test_claude_hygiene_basis.py`` pins it
to the rule's code."""

LIST_ENDED_STATES = ('exited', 'exited_draining', 'ownership_unknown', 'launch_failed', 'collected')
"""The states the pane's ClaudeFacade._ended calls ended (beside an owner gone or draining, or an exit code)."""

LIST_WINDOW_DAYS = 14
"""Dan's ruling ([ap:WPWZ14]): `list` answers sessions whose most recent turn is within the last two weeks, plus
anything live or busy regardless of age. `all: true` answers everything, `window_days: N` another window, and
`execution_ids` (asking by id) every named session; `state` always answers any one session."""

LIST_SUMMARY_OMITS = ('launch', 'synthetic_results', 'native_effective_settings', 'tools', 'mcp_servers',
                      'result_identities')
"""The bulky detail fields `list(summary=True)` leaves out: launch argv and paths, the native tool and MCP lists
and effective-settings dumps (result copies no longer live in records: they are rows of their own, Store.results;
the two names stay for a record an older host wrote). State, settlement, routing, labels, quota, rate-limit and
context fields all stay; `state` always answers the full record."""

_PROGRAM_HANDLE = re.compile(r'\[ap:([A-Z0-9]{6})\]')
_PROGRAM_CORE = re.compile(r'[A-Z0-9]{6}')
_AP_CORE = re.compile(r'\[ap:([A-Za-z0-9]+)\]')
_ACCOUNT_KEYS = ('label', 'epoch', 'identity')  # oc_backend.ACCOUNT_KEYS: what names one login and its epoch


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


def archived_ms(archived):
    """A tombstone's archive time in ms as the window reads it (the card's ``archived_at`` column): None for no
    tombstone, a shape the window cannot read, or a time that is not a number."""
    if not archived or not isinstance(archived, dict):
        return None
    at = archived.get('at', 0)
    if isinstance(at, bool) or not isinstance(at, (int, float)) or math.isnan(at):
        return None
    return float(at)


def window_admits(kept, moment, archived_at, cutoff):
    """The v1 window rule (contract rev 1 §8, ``list_view``'s clause for clause) on a record's three window facts as its
    card stores them: kept regardless of age, no moment at all (never taken for old), active at or after ``cutoff``
    (epoch seconds), or a tombstone archived (ms) at or after it. ``list_v1`` asks it of each card's columns."""
    return (bool(kept) or moment is None or moment >= cutoff
            or (archived_at if archived_at is not None else 0) >= cutoff * 1000)


# @beacon[
#   id=opc@rules.in_window,
#   slice_labels=opc-basic,opc-pane,
#   kind=ast,
#   comment=Whether a v1 window of cutoff (epoch seconds) selects one record or summary row: window_admits on the facts its card stores (is_kept, recency, archived_ms). The Manager App selects its held rows with it; list_v1 asks window_admits of the stored columns. One copy of the window rule.,
# ]
def in_window(record, cutoff):
    """Whether a window of ``cutoff`` (epoch seconds) selects this record or ``list summary`` row: :func:`window_admits`
    on the facts its card stores (:func:`is_kept`, :func:`recency`, :func:`archived_ms`). The Manager App selects its
    held rows with it ([ap:BQKQDF] 97(3)); ``list_v1`` asks :func:`window_admits` of the same facts stored on the card."""
    return window_admits(is_kept(record), recency(record), archived_ms(record.get('archived')), cutoff)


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
#   slice_labels=opc-claude-seats,opc-seat-lifecycle,opc-claude-host-sessions,
#   kind=ast,
#   comment=Claude host live-work predicate (re-exported as oc_backend.seat_busy): True on unknown ownership, launching/initializing, pending inputs or recovery, active native turn, background tasks/unsettled, native_retry_active, queued turns, or native_wake_pending. Drives card_of busy and _read_turn receipt checks.,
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
#   id=opc@is_waiting,
#   slice_labels=opc-seat-lifecycle,opc-claude-host-sessions,
#   kind=ast,
#   comment=Classifies a Claude stored card as waiting only when an owned native turn is idle with background work or a due wake and no pending input, recovery, retry or queued turn.,
# ]
def is_waiting(record):
    """True when a live Claude host record is idle on its own turn yet waiting on background work or a due wake."""
    if record.get("owner") not in ("host", "draining"):
        return False
    if record.get("state") in ("launching", "initializing"):
        return False
    if record.get("pending_message_uuids") or record.get("pending_recovery"):
        return False
    if record.get("native_session_state") != "idle":
        return False
    if record.get("native_retry_active") or record.get("native_queued_turns"):
        return False
    return bool(record.get("background_tasks") or record.get("background_unsettled")
                or record.get("native_wake_pending"))


ENVELOPE_PROOF_REASONS = frozenset({
    'state_events_missing', 'cron_gate_open', 'default_tools', 'monitor_offered',
    'hooks_present', 'setting_sources_not_empty', 'prompt_suggestions_requested',
    'progress_summaries_requested', 'auto_compaction_not_off', 'idle_compaction_not_off',
    'auto_memory_not_off', 'fast_mode_not_off',
})
"""Stored launch-envelope reason prefixes that the idle proof requires; these keep refusing collection."""

ENVELOPE_UNREVIEWED_REASONS = frozenset({'unknown_profile_keys', 'unknown_env_names'})
"""Stored launch-envelope reason prefixes that only mark an unfamiliar name; these stop refusing collection."""

import native_surface as _native_surface

FALSE_REQUIRED_READBACK_KEYS = tuple(
    key for key in ('autoCompactEnabled', 'idleCompaction', 'autoMemoryEnabled', 'fastMode')
    if key in _native_surface.names('claude', 'readback_key', status='consumed'))
"""The readback keys this rule requires to report false: the inventory's view, in this rule's own order."""


def unreviewed_envelope_pairs(record):
    """``(surface, name)`` for every unreviewed envelope name, re-judged against today's lists.

    ``surface`` is ``profile_key`` for a settings key and ``profile_env`` for an environment name the profile itself
    sets, so the host records each under the surface it came from (P5 §5.2). A name listed in
    ``launch.ENVELOPE_REVIEWED_PROFILE_KEYS``, ``launch.ENVELOPE_REVIEWED_PROFILE_ENV`` or in any runtime's ``env``
    session entries is reviewed without a relaunch and omitted here (P2 §4.10, P5 §3.4): the session names come from
    the one inventory, so a name the child rule strips is never reported unreviewed.
    """
    launch = record.get('launch') if isinstance(record, dict) else None
    envelope = launch.get('collector_envelope') if isinstance(launch, dict) else None
    if not isinstance(envelope, dict):
        return []
    import native_surface
    from ..launch import (
        ENVELOPE_REVIEWED_PROFILE_ENV,
        ENVELOPE_REVIEWED_PROFILE_KEYS,
    )
    reviewed_keys = ENVELOPE_REVIEWED_PROFILE_KEYS
    session_names = frozenset().union(
        *(native_surface.names(runtime, "env", status="session") for runtime in native_surface.RUNTIMES))
    reviewed_env = ENVELOPE_REVIEWED_PROFILE_ENV | session_names
    profile_names, env_names = set(), set()
    for reason in envelope.get('reasons') or ():
        if not isinstance(reason, str) or ':' not in reason:
            continue
        prefix, rest = reason.split(':', 1)
        prefix = prefix.strip()
        names = [part.strip() for part in rest.split(',') if part.strip()]
        if prefix == 'unknown_profile_keys':
            profile_names.update(names)
        elif prefix == 'unknown_env_names':
            env_names.update(names)
    facts = envelope.get('facts') if isinstance(envelope.get('facts'), dict) else {}
    for key in facts.get('unknown_profile_keys') or ():
        if isinstance(key, str) and key.strip():
            profile_names.add(key.strip())
    for name in facts.get('unknown_env_names') or ():
        if isinstance(name, str) and name.strip():
            env_names.add(name.strip())
    return sorted([('profile_key', name) for name in profile_names - reviewed_keys] +
                  [('profile_env', name) for name in env_names - reviewed_env])


def unreviewed_envelope_names(record):
    """The names of :func:`unreviewed_envelope_pairs`, sorted and deduplicated: one reader serves both."""
    return sorted({name for _surface, name in unreviewed_envelope_pairs(record)})


# @beacon[
#   id=opc@rules.collection_refusal,
#   slice_labels=opc-basic,opc-claude-host-sessions,opc-runtime-compat,
#   kind=ast,
#   comment=Version-independent collector admission returning typed {code, text} or None; the unreviewed-name envelope reasons (unknown_profile_keys, unknown_env_names) stop refusing and are re-judged against today's reviewed and parent-stripped lists (including stripped starter env names), an unknown system subtype refuses only while the loaded inventory still rejects it (a review cures its generations at the next pass), and every idle-proof check keeps refusing with its typed code.,
# ]
def collection_refusal(record, generation=None):
    """Why this process may not be collected as ``{code, text}``, or None: its own native capability evidence.

    Never a version check. Every signal is read from this generation's own native output, so a
    Claude Code release that drops or renames one refuses exactly the processes that lack it.
    Unreviewed-name envelope reasons (``unknown_profile_keys``, ``unknown_env_names``) do not
    refuse collection (P2 §4.10, N7); :func:`unreviewed_envelope_names` reports names still
    unreviewed against today's reviewed and parent-stripped lists (including stripped starter env
    names) for the host-wide ``envelope_unreviewed`` item.
    ``generation`` is the live session's generation (the record's own when not given).
    """
    generation = record.get('generation') if generation is None else generation
    launch = record.get('launch')
    if not isinstance(launch, dict):
        return {'code': 'launch_malformed', 'text': 'launch record malformed'}
    envelope = launch.get('collector_envelope')
    if not isinstance(envelope, dict):
        return {'code': 'launch_malformed', 'text': 'launch envelope not collectable: no qualified envelope'}
    if envelope.get('eligible') is not True:
        reasons = envelope.get('reasons')
        if not isinstance(reasons, list) or not reasons:
            return {'code': 'launch_malformed', 'text': 'launch envelope not collectable: no qualified envelope'}
        refusing, codes = [], []
        for entry in reasons:
            if not isinstance(entry, str) or not entry.strip():
                refusing.append(str(entry))
                codes.append('launch_malformed')
                continue
            prefix = entry.split(':', 1)[0].strip()
            if prefix in ENVELOPE_UNREVIEWED_REASONS:
                continue
            refusing.append(entry)
            codes.append(prefix if prefix in ENVELOPE_PROOF_REASONS else 'launch_malformed')
        if refusing:
            return {'code': codes[0], 'text': 'launch envelope not collectable: ' + '; '.join(refusing)}
    settings = record.get('native_effective_settings')
    if not isinstance(settings, dict) or record.get('native_effective_settings_generation') != generation:
        return {'code': 'no_settings_readback', 'text': 'no native effective-settings readback for this generation'}
    for key in FALSE_REQUIRED_READBACK_KEYS:
        if settings.get(key) is not False:
            return {'code': f'setting_not_false:{key}',
                    'text': f'native effective setting {key} is not reported false'}
    if settings.get('hooks'):
        return {'code': 'settings_hooks', 'text': 'native effective settings carry hooks'}
    for key, value in settings.items():
        feature = ''.join(character.lower() for character in key if character.isalnum())
        if any(part in feature for part in ('suggestion', 'progresssummar', 'sidequestion', 'observer', 'monitor', 'cron')):
            if value not in (None, False, 0, '', '0', 'false'):
                return {'code': f'auxiliary_feature:{key}',
                        'text': f'native effective setting {key} enables an auxiliary feature'}
    env = settings.get('env')
    if not isinstance(env, dict):
        return {'code': 'no_env_block', 'text': 'native effective settings report no env block'}
    if env.get('DISABLE_CRON') != '1':
        return {'code': 'cron_gate_open', 'text': 'native effective env does not report DISABLE_CRON=1'}
    if not any(env.get(name) == '1' for name in
               ('CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS', 'CLAUDE_CODE_SDK_READS_SESSION_STATE')):
        return {'code': 'state_events_off', 'text': 'native effective env does not report session-state events on'}
    turned = any(record.get(key) is not None for key in
                 ('primary_turn_cursor', 'last_result_cursor', 'last_assistant_cursor'))
    if turned and record.get('native_state_push_cursor') is None:
        return {'code': 'state_push_missing',
                'text': 'ran a turn but never pushed session_state_changed (session-state events missing)'}
    # P5 §5.4: only a subtype the inventory still rejects refuses. A reviewed one (an entry on this commit) is
    # judged again at every pass, so its generation is collected with no relaunch and no close by hand.
    import native_surface
    still_unknown = [name for name in (record.get('unknown_system_subtypes') or ())
                     if not (isinstance(name, str) and native_surface.known('claude', 'system_subtype', name))]
    if still_unknown:
        return {'code': 'unknown_subtype',
                'text': 'unrecognised native system subtype(s): ' + ', '.join(str(name) for name in still_unknown)}
    return None


# @beacon[
#   id=opc@rules.card_of,
#   slice_labels=opc-claude-seats,opc-claude-host-sessions,
#   kind=ast,
#   comment=One host record as the legacy card body (contract rev 1 §2): listing fields plus identity, generation, recency, exit and turn state, pending recovery, account, last input and measured windows; archived is the tombstone or False. Catalog cards.derive adds card1 from card_writer.claude_card; this legacy projection stays pure and additive readers ignore that key.,
# ]
def card_of(record):
    """One host record as the card body: the oc_* listings' shape plus §2's keys. ``archived`` is the tombstone's
    ``{at, key, by}`` (None for what the record lacks) or False, so a caller testing it as a flag reads the same;
    ``account`` is the generation's login (label, epoch, identity) or None."""
    labels = record.get("labels") or {}
    archived = record.get("archived")
    if archived:
        archived = ({key: archived.get(key) for key in ("at", "key", "by")} if isinstance(archived, dict)
                    else {"at": None, "key": None, "by": None})
    account = record.get("account")
    return {"id": record.get("execution_id"), "backend": "claude", "title": labels.get("title") or "",
            "kind": labels.get("kind") or record.get("role"), "quick": bool(labels.get("quick")),
            "role": record.get("role"), "agent": record.get("agent"), "program": record.get("program"),
            "socket": record.get("socket"), "parent": record.get("parent"),
            "model": record.get("requested_model"), "effort": record.get("requested_effort"),
            "created": record.get("first_launched_at") or record.get("context_generation_started_at"),
            "busy": is_busy(record), "waiting": is_waiting(record), "state": record.get("state"),
            "owner": record.get("owner"), "labels": labels,
            "archived": archived or False,   # a tombstone: trimmed into 📦 History, never resumable
            "native_uuid": record.get("native_uuid"), "generation": record.get("generation"), "cwd": record.get("cwd"),
            "recency": recency(record), "exit_code": record.get("exit_code"), "close_reason": record.get("close_reason"),
            "primary_turn_open": record.get("primary_turn_open"),
            "native_session_state": record.get("native_session_state"),
            "pending_recovery": record.get("pending_recovery"),
            "account": {key: account.get(key) for key in _ACCOUNT_KEYS} if isinstance(account, dict) else None,
            "last_input_uuid": record.get("last_input_uuid"), "last_input_at": record.get("last_input_at"),
            "context_windows": record.get("context_windows")}


# @beacon[
#   id=opc@rules.socket_core,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=A socket handle's identity for list socket narrowing and the card's socket column: the first [ap:CORE] anywhere in the text, else the stripped text; None for a non-text socket.,
# ]
def socket_core(value):
    """A socket handle's identity: its AP core (the first ``[ap:…]`` anywhere in it), else the stripped text; None for
    anything that is not text, which no socket selection ever matches."""
    if not isinstance(value, str):
        return None
    found = _AP_CORE.search(value)
    return found.group(1) if found else value.strip()


def model_key(model):
    """The canonical key of a model name, for the card's ``model`` column: the lowercased, stripped name (None for no
    name). Nothing coarser: ``controls.compare_model`` normalizes exactly this much itself, so applying it to the key
    answers what it answers for the name; an alias or a ``[1m]`` route is never folded into another key."""
    return model.strip().lower() if isinstance(model, str) and model.strip() else None


def has_fault(record):
    """A host durability failure on the record (an infrastructure error, or an incident that could not be written):
    the one reason ``oc_claude.seat_phase`` calls a record ``unknown`` before anything else, shown at any age."""
    return bool(record.get("infrastructure_error") or record.get("incident_unpersisted"))


# @beacon[
#   id=opc@rules.quota_group,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The quota lane a record's frame belongs to, as canonical JSON: an annual candidate (its whole annual credential binding and its generation's login, frame or not) or a stored-lane frame's account (null for a frame recorded before records named their account); None when the record is neither.,
# ]
def quota_group(record):
    """Canonical JSON naming the login a record's quota evidence belongs to, or None.

    An annual candidate (a non-tombstone generation bound to an annual label and revision, the rows
    ``oc_backend._generation_binding`` admits) gets ``{"annual": <its whole credential binding>, "account": <its
    generation's label, epoch and identity>}`` whether or not it carries a frame, so the annual answer can name every
    binding and every ready candidate. A stored-lane frame (a non-empty ``last_rate_limit_info`` on a record not bound
    to an annual login) gets ``{"annual": null, "account": <the frame's account, or null before records named it>}``.
    Groups count logins and their epochs, never sessions."""
    binding = record.get("credential_binding")
    from ..accounts import ANNUAL_OAUTH, valid_label
    if isinstance(binding, dict) and binding.get("mode") == ANNUAL_OAUTH:
        from ..annual_enrollment import _REVISION
        account, label, generation = record.get("account"), binding.get("label"), record.get("generation")
        revision = binding.get("revision")
        if not (valid_label(label) and isinstance(account, dict) and account.get("label") == label
                and isinstance(revision, str) and _REVISION.fullmatch(revision) and type(generation) is int
                and generation >= 1 and isinstance(record.get("execution_id"), str) and not record.get("archived")):
            return None  # an annual record no annual lane counts, and the stored lane skips every annual record
        group = {"annual": binding, "account": {key: account.get(key) for key in _ACCOUNT_KEYS}}
    else:
        info = record.get("last_rate_limit_info")
        if not isinstance(info, dict) or not info:
            return None
        frame = next((record.get(key) for key in ("last_rate_limit_account", "account")
                      if isinstance(record.get(key), dict) and record.get(key)), None)
        group = {"annual": None, "account": None if frame is None else {key: frame.get(key) for key in _ACCOUNT_KEYS}}
    return json.dumps(group, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


# @beacon[
#   id=opc@rules.summary_of,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Today's list summary row of one answered row: the row without LIST_SUMMARY_OMITS, marked summary True; the record and live fields otherwise unchanged.,
# ]
def summary_of(row):
    """Today's ``list summary`` row of one answered row (a stored record with its reconnect policy and attention, or a
    live session's state row): every key but LIST_SUMMARY_OMITS, then ``summary: True``."""
    return {**{key: value for key, value in row.items() if key not in LIST_SUMMARY_OMITS}, "summary": True}


START_UNSETTLED_FIELDS = ('pending_message_uuids', 'pending_recovery', 'native_retry_active', 'background_unsettled',
                          'background_tasks', 'native_wake_pending', 'protocol_attention', 'reconstruction_error',
                          'infrastructure_error', 'observation_transition', 'annual_auth_candidate')
"""The record fields a start's reconstruction acts on while any is set: pending input or recovery, retry, background,
wake or protocol markers to clear, a failed earlier reconstruction or durability, a switch in flight, an unconfirmed
sign-in hint."""


# @beacon[
#   id=opc@rules.start_settled,
#   slice_labels=opc-basic,opc-claude-restart,
#   kind=ast,
#   comment=The card's settled: true when a start's reconstruction would leave this record exactly as it is, judged on the record alone (owner proved gone, no launch_failed witness, none of START_UNSETTLED_FIELDS, no open turn, no live usage-limit halt); anything it cannot read is unsettled. Host.finished_at_start adds what a record cannot say.,
# ]
def start_settled(record):
    """The record-only clauses of ``Host.finished_at_start`` (the card's ``settled``): True when a start's
    reconstruction would leave this record exactly as it is, as far as the record itself can say. Each failing clause is
    something ``reconstruct`` would act on: a live or unproved owner, a ``launch_failed`` it would restate as exited, a
    field of :data:`START_UNSETTLED_FIELDS`, an open turn, or a usage-limit halt not yet closed. What a record cannot
    say (an open recovery or watch, the session's folder) stays ``finished_at_start``'s. A record shape this cannot read
    is unsettled: a start walks it, and reconstruction judges and marks it."""
    from ..settlement import owner_proved_gone
    from ..supervision import quota_halt_active
    try:
        if (not owner_proved_gone(record)
                or (record.get('state') == 'launch_failed' and record.get('process_witness'))
                or any(record.get(field) for field in START_UNSETTLED_FIELDS)
                or record.get('primary_turn_open') is True):
            return False
        halt = quota_halt_active(record)
        return not (halt and halt.get('status') != 'closed')
    except Exception:
        return False
