"""Pure host-summary display fields shared by History, Manager memory and the live pane.

Relocated verbatim from ``transcription-pane/claude_live.py`` so ``scripts/oc_history.py`` reads a
Claude/Antigravity host summary without importing the pane's live facade. Nothing here calls a
host, reads a file or holds authority: each function projects fields a record already carries.
"""
from __future__ import annotations

import hashlib
import re
import uuid


def canonical_uuid(value):
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    except (ValueError, AttributeError):
        return False


def is_agy_execution(execution):
    """True for an exact canonical Antigravity host execution id (`agy-<UUID>`)."""
    return isinstance(execution, str) and execution.startswith('agy-') and canonical_uuid(execution[4:])


def execution_uuid(execution):
    """Canonical host UUID from `cc-<UUID>` or `agy-<UUID>`, else None."""
    if not isinstance(execution, str):
        return None
    if execution.startswith('cc-') and canonical_uuid(execution[3:]):
        return execution[3:]
    if execution.startswith('agy-') and canonical_uuid(execution[4:]):
        return execution[4:]
    return None


def execution_backend(execution, record=None):
    """Actual backend (`antigravity` or `claude`) for one host execution/record."""
    if is_agy_execution(execution):
        return 'antigravity'
    if isinstance(record, dict) and record.get('backend') == 'antigravity':
        return 'antigravity'
    return 'claude'


def normalize_agy_record(record):
    """Project an Antigravity host card/state into the shared host record shape without losing native fields."""
    if not isinstance(record, dict):
        return record
    execution = record.get('execution_id')
    if record.get('backend') != 'antigravity' and not is_agy_execution(execution):
        return record
    out = dict(record)
    out['backend'] = 'antigravity'
    host_uid = out.get('host_uuid') or out.get('native_uuid') or execution_uuid(execution)
    if host_uid:
        out['host_uuid'] = host_uid
        out['native_uuid'] = host_uid
    if 'first_launched_at' not in out and out.get('created') is not None:
        out['first_launched_at'] = out['created']
    if 'last_activity_at' not in out:
        recency = out.get('recency') or out.get('last_input_at') or out.get('updated_at') or out.get('first_launched_at')
        if recency is not None:
            out['last_activity_at'] = recency
    if 'pending_message_uuids' not in out and isinstance(out.get('pending_inputs'), list):
        out['pending_message_uuids'] = list(out['pending_inputs'])
    work = out.get('work') if isinstance(out.get('work'), dict) else {}
    for key in ('own_turn', 'wake_pending', 'fully_idle', 'active_response'):
        if key not in out and key in work:
            out[key] = work[key]
    choices = out.get('choices') if isinstance(out.get('choices'), dict) else {}
    if choices.get('verified') is True:
        out.setdefault('controls_effective', True)
        if choices.get('model'):
            out.setdefault('actual_model', choices['model'])
        if choices.get('effort'):
            out.setdefault('actual_effort', choices['effort'])
    return out


def _agy_url_epoch(raw_epoch):
    """Deterministic URL/validator-safe fileEpoch derived from Host's `agy-rows/2:...` epoch."""
    if not isinstance(raw_epoch, str) or not raw_epoch:
        return 'agy1_empty'
    return 'agy1_' + hashlib.sha256(raw_epoch.encode('utf-8')).hexdigest()[:32]


def _label(record, execution=None):
    """The optional launch label when the host recorded one; the native UUID otherwise.

    A host record carries no name by default, so the honest title is the session UUID;
    an explicit `label`/`title` field, when present, is preferred."""
    for key in ('label', 'title'):
        value = record.get(key)
        if isinstance(value, str) and value.strip() and len(value.encode()) <= 4096:
            return value.strip()
    uid = record.get('native_uuid') or record.get('host_uuid')
    if not isinstance(uid, str) or not uid:
        uid = execution_uuid(execution) or execution
    return uid if isinstance(uid, str) and uid else 'unknown'


def _seat_role(labels):
    """A fresh seat's role: seat_role when stamped; before it was (efdd0f6), a fresh lead was kind seat and a
    fresh worker kind worker."""
    if labels.get('seat_role') in ('lead', 'worker'):
        return labels['seat_role']
    if labels.get('fresh') is True and labels.get('kind') in ('seat', 'worker'):
        return 'lead' if labels['kind'] == 'seat' else 'worker'
    return None


def _display_role(record):
    """The session's real role for the sidebar badge and grouping (display only, never authority).

    The host registry's role, refined by the labels the oc_* scripts stamp on a seat: a Conductor's
    fork of itself (fork_source conductor, host role worker) is a Conductor fork, never a Manager,
    a Conductor or a worker; a quick seat is a quick worker, a helper is a helper. A name or first
    message that mentions a Manager Session never makes a session a Manager."""
    labels = record.get('labels') if isinstance(record.get('labels'), dict) else {}
    role = str(record.get('role') or '').lower()
    if labels.get('fork_source') == 'conductor':
        return 'conductor-fork'
    if record.get('_room_is_conductor') is True:
        return 'conductor'
    if role == 'manager':
        return 'manager'
    if role == 'conductor' or labels.get('kind') == 'conductor':
        return 'conductor'
    if role == 'helper' or labels.get('kind') == 'helper':
        return 'helper'
    if role == 'worker':
        if labels.get('quick') is True:
            return 'quick-worker'
        return 'lead-seat' if _seat_role(labels) == 'lead' else 'worker'
    return 'base' if role == 'base' else 'unknown'


def _lineage(record, placed=None):
    """Where a host session sits in the sidebar's trees (display only): its program's tree, the freestanding
    quick-worker forest (a quick worker or helper started with no program: no `program` key), or None for any
    other session.

    ``placed`` ({program, conductor_n, parent}: Meta's answer, ``oc_meta.places``) gives each of the three facts
    where it has a well-formed value; every other field, and each of the three Meta leaves empty, comes from labels
    the oc_* scripts stamp at launch (immutable), the parent by Meta's own rule (``rules.started_by``), so a
    session Meta indexes but cannot place stays where its labels put it. A value of the wrong shape is dropped,
    never guessed. A number is Meta's or the typed launch labels', never parsed from a title; a Conductor fork
    sits beneath its base by its stamped conductor_n and conductor_id."""
    from engine.meta.rules import session_of, started_by  # Meta's Claude adapter and its "who started it" rule
    labels = record.get('labels') if isinstance(record.get('labels'), dict) else {}
    placed = placed if isinstance(placed, dict) else {}
    ident = r'(?:(?:cc|agy)-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|ses_[A-Za-z0-9]{8,64})'
    program = record.get('program') if isinstance(record.get('program'), str) else ''
    meta_core = re.fullmatch(r'\[ap:([A-Z0-9]{6})\]', placed['program'].strip()) \
        if isinstance(placed.get('program'), str) else None
    found = re.fullmatch(r'\[ap:([A-Z0-9]{6})\]', program.strip())
    core = meta_core.group(1) if meta_core else found.group(1) if found else labels.get('program_core')
    role = str(record.get('role') or '').lower()
    if not isinstance(core, str) or not re.fullmatch(r'[A-Z0-9]{6}', core):
        # Freestanding only when no program was given at all: a malformed one still drops out.
        if program.strip() or labels.get('program_core') is not None or labels.get('quick') is not True \
                or role not in ('worker', 'helper'):
            return None
        core = None
    fork = labels.get('fork_source') == 'conductor'   # a Conductor's fork of itself: the Conductor at work
    is_conductor = (not fork) and (placed.get('is_conductor') is True
                                   or record.get('_room_is_conductor') is True or role == 'conductor')
    kind = labels.get('kind') if labels.get('kind') in ('conductor', 'seat', 'worker', 'helper') else None
    kind = 'seat' if fork else 'conductor' if is_conductor else 'helper' if role == 'helper' else kind or 'seat'
    lineage = {'program': core, 'kind': kind} if core else {'kind': kind}
    if fork:
        lineage['conductorFork'] = True

    def number(value):
        return value if type(value) is int and 1 <= value <= 999 else None

    title = labels.get('title') if isinstance(labels.get('title'), str) and len(labels['title']) <= 4096 else None
    # Field by field: Meta's or Room's number where it has one, else the typed launch labels (never parsed from
    # title); a Room Conductor's own number wins over a stale launch label.
    n = number(placed.get('conductor_n'))
    if n is None:
        n = number(record.get('_room_conductor_n'))
    if n is None:
        n = number(labels.get('registry_n') if kind == 'conductor' else labels.get('conductor_n'))
    if n is None and kind == 'conductor':
        n = number(labels.get('conductor_n'))
    if n is not None:
        lineage['conductorN'] = n
    parent = placed.get('parent')            # Meta's parent where it has one, else the labels' by Meta's rule
    if not (isinstance(parent, str) and re.fullmatch(ident, parent)):
        parent = started_by(session_of(record), labels.get('launched_by'))
    if isinstance(parent, str) and re.fullmatch(ident, parent):
        lineage['parent'] = parent       # the tree's edge: who started it (§4), Meta's or by Meta's rule
    for key, values in (('conductorId', (labels.get('conductor_id'), record.get('owning_conductor'))),
                        ('parentSeat', (labels.get('parent_seat'), record.get('parent')))):
        value = next((v for v in values if isinstance(v, str) and re.fullmatch(ident, v)), None)
        if value and kind != 'conductor':
            lineage[key] = value
    launcher = labels.get('launched_by')
    if kind == 'conductor' and isinstance(launcher, str) and re.fullmatch(ident, launcher):
        lineage['launchedBy'] = launcher   # the session that launched it: a fork that does shows as a forklift
    if kind != 'conductor' and _seat_role(labels):
        lineage['seatRole'] = _seat_role(labels)
    for key, label in (('quick', 'quick'), ('fresh', 'fresh'), ('quickProgram', 'quick_program')):
        if isinstance(labels.get(label), bool):
            lineage[key] = labels[label]
    if labels.get('entry_action') in ('seeded', 'resume'):
        lineage['entryAction'] = labels['entry_action']
    if isinstance(labels.get('manager_session'), str) and re.fullmatch(r'[0-9]{1,6}', labels['manager_session']):
        lineage['managerSession'] = labels['manager_session']
    if title:
        lineage['title'] = title.strip()
    return lineage


# @beacon[
#   id=opc@host_row_fields,
#   slice_labels=opc-history,opc-memory,
#   kind=ast,
#   comment=Pure host-summary display fields shared by live inventory (Claude and Antigravity) and History including the generation's actual public account label/email/epoch and the manager_session handle in either numeric Manager-Session or [ap:...] form; never selector guesses login paths hashes or credentials.,
# ]
def host_row_fields(record, placed=None) -> dict:
    """Project record-derived sidebar fields and the generation's actual public login from a host summary.

    Live augmentation belongs to ClaudeFacade. The follower's display-head and
    name attachments supply sessionLabel; this pure projection never reads files.
    ``placed``: Meta's answer for the lineage's program, Conductor number and parent (``_lineage``).
    """
    record = normalize_agy_record(record)
    execution = record.get('execution_id')
    uid = record.get('native_uuid') or record.get('host_uuid') or execution_uuid(execution) or (
        execution[3:] if isinstance(execution, str) and execution.startswith('cc-') else None)
    fields = {'uuid': uid,
              'title': _label(record), 'cwd': record.get('cwd'),
              'role': record.get('role', 'unknown'), 'executionId': execution,
              'generation': record.get('generation')}
    if execution_backend(execution, record) == 'antigravity':
        fields['backend'] = 'antigravity'
    labels = record.get('labels') if isinstance(record.get('labels'), dict) else {}
    account = record.get('account')
    if isinstance(account, dict):
        from claude_accounts import _label_of, _public_identity, _epoch_of
        if _label_of(account):
            fields['account'] = {'label': _label_of(account), 'epoch': _epoch_of(account.get('epoch')),
                                 'identity': _public_identity(account.get('identity')) or _public_identity(account)}
    fields['displayRole'], fields['roleSource'] = _display_role(record), 'host'
    lineage = _lineage(record, placed)
    if lineage:
        fields['lineage'] = lineage
    if isinstance(record.get('socket'), str) and len(record['socket']) <= 128:
        fields['socket'] = record['socket']
    if isinstance(labels.get('manager_session'), str) and re.fullmatch(
            r'(?:[0-9]{1,6}(?:-[a-z])?|\[ap:[A-Za-z0-9]{4,16}\])', labels['manager_session']):
        fields['managerSession'] = labels['manager_session']
    from engine.meta.rules import fork_boundary_epoch
    fork_at = fork_boundary_epoch(record)
    if fork_at is not None:
        fields['forkAt'] = fork_at
    if isinstance(record.get('label'), str) and record['label'].strip():
        fields['sessionLabel'] = fields['title']
    elif (fields['title'] == uid and isinstance(labels.get('title'), str)
            and labels['title'].strip() and len(labels['title'].encode()) <= 4096):
        fields['title'] = labels['title'].strip()
    if not isinstance(fields['cwd'], str) or len(fields['cwd'].encode()) > 4096:
        fields['cwd'] = 'unknown/label-limit'
    return fields
