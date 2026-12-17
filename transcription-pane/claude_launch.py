"""Pane-side New Manager and its display records.

The New Manager press is one call to U2-P5's own Manager start (I-6 case 4): the operator launcher
``claude_manager_headless.run_launch`` composes and publishes the Manager prompt, makes one host
``launch``, then seats ``role:primary`` in the engine store with its typed number and its first
input. The pane composes nothing of its own: no launch client, no host start, no transition wait,
no filesystem evidence and no registered-UUID replay table. The browser's own UUID is the replay
key, so a repeated or lost-reply press cannot create a second conversation.

Display names and typed manager_session stamps are MarkStore ``name`` marks, read and written
through the one marks door per request; saved first messages are the Library's own
``first-messages.json`` templates. Names are display-only: they never grant identity or authority.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import sys
import threading
import uuid as uuid_module

from claude_reader import ReaderError
import mark_document
import mark_files
import oc_history_settings

_SCRIPTS = str(Path(__file__).resolve().parent.parent / 'scripts')
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)
import model_catalog  # noqa: E402  (the one models, effort and launch catalog)
from engine.mark.addresses import MarkAddressError, validate_subject  # noqa: E402  (canonical session subjects)

REPO = Path(__file__).resolve().parent.parent
SCRIPTS = REPO / 'scripts'
NAME_LIMIT = 80
NAMES_LIMIT = 4096
BACKENDS = ('claude', 'antigravity')

_MANAGER_SESSION_RE = re.compile(r'0*(\d{1,6})(-[a-z])?', re.I)
_KEEP = object()


def valid_name(value):
    """A bounded, printable display name, or None."""
    if not isinstance(value, str):
        return None
    name = value.strip()
    if not name or len(name) > NAME_LIMIT or any(ord(c) < 32 or ord(c) == 127 for c in name):
        return None
    return name


def valid_manager_session(value):
    """Normalized typed Manager-Session number ('363' or '363-a'), or None."""
    if value is None or isinstance(value, bool):
        return None
    match = _MANAGER_SESSION_RE.fullmatch(str(value).strip())
    return str(int(match[1])) + (match[2] or '').lower() if match else None


# @beacon[
#   id=opc-pane@SessionNames,
#   slice_labels=opc-pane,opc-data-map,
#   kind=ast,
#   comment=Display-only names and optional typed manager_session numbers as MarkStore name marks, read and written through the one marks door per request: storage is the canonical session:cc-/agy-/ses_ subject, get/set/set_manager_session/forget require the exact recorded session id with zero bare-UUID-to-Claude-or-Neon guessing or candidate lookup, while all()/manager_sessions() answer by the record's own native key. set/set_manager_session/forget preserve any existing typed manager_session stamp. Display names never grant identity or Send authority.,
# ]
class SessionNames:
    """Durable display names and typed manager_session stamps in MarkStore; prefixed storage, native readers."""

    # ---- addresses (binding A2: prefixed storage, native bare-UUID readers)

    @staticmethod
    def _to_native_key(subject):
        """The bare reader key one stored subject answers by: cc-/agy- prefixes drop, ses_ stays."""
        sid = subject[len('session:'):]
        if sid.startswith('cc-'):
            return sid[3:]
        if sid.startswith('agy-'):
            return sid[4:]
        return sid

    @classmethod
    def _to_subject(cls, ident):
        """The canonical `session:` subject for one exact recorded session id.

        Only an exact id is accepted: a `session:` subject, or a recorded `cc-`, `agy-` or `ses_`
        session id. A bare UUID is refused by name: which engine owns it would be a guess, and a
        display name must never be attached by trying two candidates until one resolves."""
        if not isinstance(ident, str) or not ident:
            raise ValueError('an exact recorded session id is required (cc-…, agy-…, ses_… or session:…)')
        if ident.startswith('session:'):
            subject = ident
        elif ident.startswith(('cc-', 'agy-', 'ses_')):
            subject = 'session:' + ident
        else:
            raise ValueError('an exact recorded session id is required (cc-…, agy-…, ses_… or session:…)')
        try:
            return validate_subject(subject)
        except MarkAddressError as error:
            raise ValueError(str(error)) from None

    @staticmethod
    def _rows():
        """Every stored name mark, keyed by its canonical subject."""
        try:
            with mark_document.read_marks() as marks:
                return {row.subject: {'value': row.value or '',
                                      'manager_session': (row.meta or {}).get('manager_session')}
                        for row in marks.list_marks('name')}
        except mark_document.ReadFailure as error:
            raise ReaderError(502, 'read-failure', f'the session names could not be read: {error}') from error

    def _row(self, ident):
        """One name row for this exact recorded session id, or None."""
        return self._rows().get(self._to_subject(ident))

    def _read(self):
        """Every remembered name, keyed by its native bare UUID (or its own ses_… id), for display readers."""
        return {self._to_native_key(subject): info['value']
                for subject, info in self._rows().items() if info['value']}

    def _numbers(self):
        return {self._to_native_key(subject): info['manager_session']
                for subject, info in self._rows().items() if info.get('manager_session')}

    def get(self, native_uuid):
        """The chosen display name for a session, or None; a display read never raises on an odd ident."""
        try:
            row = self._row(native_uuid)
        except ValueError:
            return None
        return (row.get('value') or None) if row is not None else None

    def all(self):
        return self._read()

    def manager_session(self, native_uuid):
        """Typed manager_session number stored for native_uuid, or None (never parsed from display name)."""
        row = self._row(native_uuid)
        return row['manager_session'] if row is not None and row.get('manager_session') else None

    def manager_sessions(self):
        """{native_uuid: manager_session} from the typed manager_session field only (never parsed from names)."""
        return self._numbers()

    def set(self, native_uuid, name, *, manager_session=_KEEP):
        """Name a session (New Manager launch or a sidebar rename); preserves any existing typed manager_session."""
        name = valid_name(name)
        if name is None:
            raise ValueError('a printable name of at most 80 characters is required')
        subject = self._to_subject(native_uuid)
        stamped = _KEEP
        if manager_session is not _KEEP:
            if manager_session is None:
                stamped = None
            else:
                stamped = valid_manager_session(manager_session)
                if stamped is None:
                    raise ValueError('manager_session must be a Manager-Session number (e.g. 363 or 363-a)')
        with mark_document.open_marks() as marks:
            existing = marks.get_mark(subject, 'name')
            kept = stamped
            if kept is _KEEP:
                kept = (str(existing.meta['manager_session'])
                        if existing is not None and existing.meta.get('manager_session') else None)
            marks.set_mark(subject, 'name', value=name,
                           meta={'manager_session': kept} if kept else {}, preserve_set_at=False)
        return name

    def set_manager_session(self, native_uuid, manager_session):
        """Stamp (or clear with None) the typed manager_session number for native_uuid without altering its name."""
        subject = self._to_subject(native_uuid)
        if manager_session is None:
            stamped = None
        else:
            stamped = valid_manager_session(manager_session)
            if stamped is None:
                raise ValueError('manager_session must be a Manager-Session number (e.g. 363 or 363-a)')
        with mark_document.open_marks() as marks:
            existing = marks.get_mark(subject, 'name')
            kept_name = existing.value if existing is not None and existing.value else ''
            if not kept_name and stamped is None:
                marks.clear_mark(subject, 'name', retain=False)
            else:
                marks.set_mark(subject, 'name', value=kept_name,
                               meta={'manager_session': stamped}, preserve_set_at=False)
        return stamped

    def forget(self, native_uuid):
        """Drop a session's chosen display name; preserves any typed manager_session stamp."""
        subject = self._to_subject(native_uuid)
        with mark_document.open_marks() as marks:
            existing = marks.get_mark(subject, 'name')
            kept = (str(existing.meta['manager_session'])
                    if existing is not None and existing.meta.get('manager_session') else None)
            if kept:
                marks.set_mark(subject, 'name', value='', meta={'manager_session': kept}, preserve_set_at=False)
            else:
                marks.clear_mark(subject, 'name', retain=False)


FIRST_MESSAGE_LIMIT = 16 * 1024
_OPENER = ("Greetings! Please node.read the description of this Anchor Dock:\n\n"
           "🛰️ MANAGER SESSIONS — the human side of the Program Conductor Toolkit: managing conductor programs from "
           "beside them + every conversation where no worker is spun off adee3c89-5cf4-4c77-8887-a7c08b28f5cf\n\n"
           "... That description is basically a skill, and it gives pretty good instructions of what to do. So could you "
           "just follow those instructions once you read them? Thanks.\n\n")
# Dan's own opener. The browser fills {N} (the Manager-Session number), {letter} and {name}
# (static/manager-order.js opening); Dan appends the reason after the sub-session's last line.
DEFAULT_FIRST_MESSAGES = {
    'manager': _OPENER + "And once you're done absorbing all that, then this is going to be Manager-Session-{N}.",
    'subSession': (_OPENER + "And once you're done absorbing all that, then this is going to be sub-session {N}-{letter} "
                   "of Manager-Session-{N}. You are a sub-session: read [ap:M8T0EO] first and follow it. Start it with "
                   "`oc.sh session sub --parent {N} --letter {letter}` (and a `--topic` of a few words from the reason "
                   "below); if that letter is taken, leave `--letter` off and tell me the one it picked.\n\n"
                   "Reason for this sub-session: "),
}


# @beacon[
#   id=opc-pane@FirstMessages,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Saved first-message templates in their existing Library file with one write lock; an absent override uses the declared initial templates, but unreadable or corrupt saved text fails by name instead of becoming a default. Desktop and phone share this one owner.,
# ]
class FirstMessages:
    """Shared Library first-message templates; a corrupt recorded override is never replaced silently."""

    KINDS = tuple(DEFAULT_FIRST_MESSAGES)

    def __init__(self, path=None, lock_path=None):
        settings = oc_history_settings.load() if path is None or lock_path is None else None
        self.path = Path(path) if path is not None else Path(settings.library_dir) / 'app-marks' / 'first-messages.json'
        self.lock_path = Path(lock_path) if lock_path is not None else Path(settings.lock_dir) / 'first-messages.json.lock'
        self.lock = threading.Lock()

    def _saved(self):
        state, data, error = mark_files.read_document(self.path)
        if state == 'absent':
            return {}
        if state != 'ok':
            raise ReaderError(503, 'first_messages_unreadable', f'{self.path}: {error}') from error
        saved = data.get('messages') if isinstance(data, dict) else None
        if not isinstance(saved, dict) or set(saved) - set(self.KINDS) or not all(
                isinstance(value, str) and value.strip() for value in saved.values()):
            raise ReaderError(503, 'first_messages_unreadable', 'the saved first-message document has an invalid shape')
        return saved

    def get(self):
        """{manager, subSession, defaults, custom}: the text each launch sends, the built-ins, which are Dan's own."""
        with self.lock:
            saved = self._saved()
        return {**{k: saved.get(k, DEFAULT_FIRST_MESSAGES[k]) for k in self.KINDS},
                'defaults': dict(DEFAULT_FIRST_MESSAGES), 'custom': {k: k in saved for k in self.KINDS}}

    def set(self, changes):
        """Save the given kinds; an empty (or default) text restores that kind's built-in default."""
        if not isinstance(changes, dict) or not changes or set(changes) - set(self.KINDS):
            raise ValueError('first messages are manager and/or subSession')
        for text in changes.values():
            if not isinstance(text, str) or len(text) > FIRST_MESSAGE_LIMIT:
                raise ValueError(f'a first message is text of at most {FIRST_MESSAGE_LIMIT} characters')
        with self.lock, mark_files.locked(self.lock_path):
            saved = self._saved()
            for kind, text in changes.items():
                if text.strip() and text != DEFAULT_FIRST_MESSAGES[kind]:
                    saved[kind] = text
                else:
                    saved.pop(kind, None)
            body = json.dumps({'schemaVersion': 1, 'messages': saved}, ensure_ascii=False, indent=1).encode('utf-8')
            mark_files.publish(self.path, body)
        return self.get()


def apply_names(rows, table):
    """Show each primary inventory row by its chosen name, when it has one (display only).

    ``table`` is one read of the name marks (``SessionNames.all()``), performed by the caller once
    per request; a chosen name (New Manager launch or sidebar rename) wins over the transcript's
    Manager-Session token and the host title, and never changes identity or authority."""
    for row in rows:
        if isinstance(row, dict) and not row.get('parentUuid') and row.get('role') != 'subagent':
            name = table.get(row.get('uuid'))
            if name:
                row['sessionLabel'], row['nameSource'] = name, 'chosen'
    return rows


# @beacon[
#   id=opc-pane@next_manager_session,
#   slice_labels=opc-pane,opc-agents-prompts,
#   kind=ast,
#   comment=Next Manager-Session number: one above Room.seat_latest_number('role:primary') (the largest seat number the seating act ever recorded, so a vacant seat still answers) or the highest typed manager_session stamp supplied by the caller. No title parse, no config file and no Hub projection. launch_defaults_payload serves it to both New Manager forms as name and managerSession.,
# ]
def next_manager_session(stamped=(), *, room=None):
    """The next numeric Manager-Session integer, from Room's primary seat number or typed stamps.

    The default opens one read-only store for this request and closes it; Room has no close of its own."""
    from engine.room import Room
    from engine.store import Store
    numbers = []
    if room is not None:
        answer = room()
    else:
        store = Store.reader()
        try:
            answer = Room.over(store).seat_latest_number('role:primary')
        finally:
            store.close()
    if not answer.get('ok'):
        raise ReaderError(503, 'read-failure',
                          f"Room.seat_latest_number('role:primary') answered {answer.get('code') or 'no envelope'}")
    data = answer.get('data') or {}
    if isinstance(data, dict) and type(data.get('seat_number')) is int:
        numbers.append(int(data['seat_number']))
    for value in stamped:
        text = str(value).strip() if value is not None else ''
        if re.fullmatch(r'[0-9]{1,6}', text):
            numbers.append(int(text))
    return max(numbers) + 1 if numbers else 1


def next_session_name(stamped=()):
    """Default name: one above the highest recorded Manager-Session number."""
    return f'Manager-Session-{next_manager_session(stamped=stamped)}'


# @beacon[
#   id=opc-pane@launch_defaults_payload,
#   slice_labels=opc-pane,opc-agents-prompts,
#   kind=ast,
#   comment=Projects live Claude and Antigravity launch defaults suggestions and efforts from the one models catalog, preserving the browser route's string model ids without a duplicate table.,
# ]
def launch_defaults_payload():
    """New Manager's default model/effort and suggestion lists, read live from the one models catalog.

    Suggestions only guide the two forms, never a gate: the browser sends an explicit model and effort,
    and the host's own launch rule decides. A release edited into ``config/models.json`` appears in both
    forms with no code change, and no model or effort list lives here."""
    claude = model_catalog.claude_launch_descriptor()
    antigravity = model_catalog.antigravity_launch_descriptor()
    agy_model = antigravity['launch_default']['model']
    try:
        number = next_manager_session()
        naming = {'name': f'Manager-Session-{number}', 'managerSession': str(number)}
    except ReaderError:
        naming = {}  # the form says "Suggested name unavailable" and still offers the models
    return {**naming,
            'model': claude['launch_default']['model'],
            'effort': claude['launch_default']['effort'],
            'models': [item['id'] for item in claude['launch_suggestions']],
            'efforts': list(claude['efforts']),
            'antigravity': {'model': agy_model,
                            'effort': antigravity['launch_default']['effort'],
                            'models': list(antigravity['models']),
                            'efforts': list(antigravity['models'][agy_model]['efforts'])}}


def _validated_choices(model, effort, backend='claude'):
    if backend not in BACKENDS:
        raise ReaderError(400, 'schema', 'backend must be claude or antigravity')
    if backend == 'antigravity':
        clean_model = model.strip() if isinstance(model, str) else ''
        clean_effort = effort.strip() if isinstance(effort, str) else ''
        if (not clean_model or len(clean_model) > 128 or any(ord(c) < 32 or ord(c) == 127 for c in clean_model)
                or not clean_effort or len(clean_effort) > 64 or any(ord(c) < 32 or ord(c) == 127 for c in clean_effort)):
            raise ReaderError(400, 'schema', 'nonempty printable Antigravity model and thinking level are required')
        return clean_model, clean_effort
    from claude_headless.launch import _validated_effort, _validated_model
    try:
        return _validated_model(model), _validated_effort(effort)
    except ValueError as error:
        raise ReaderError(400, 'schema', str(error)) from error


# @beacon[
#   id=opc-pane@launch_new_manager,
#   slice_labels=opc-pane,opc-manager,opc-host-callers,opc-agents-prompts,
#   kind=ast,
#   comment=One New Manager as a thin attested wrapper over F4's oc_seat.launch_manager_session (U2-P5 / I-6 case 4): validates the browser UUID, name, model, effort and optional typed number, stamps the display name, and delegates directly to oc_seat.launch_manager_session (or an injected start callable in unit tests), mapping SeatError cleanly.,
# ]
def launch_new_manager(*, native_uuid, name, model, effort, names, manager_session=None,
                       backend='claude', start=None, first_input=None, door=None,
                       store=None, room=None, host=None, env=None, catalog=None):
    """One fresh Manager through F4's published `oc_seat.launch_manager_session` (I-6 case 4).

    When ``start`` is injected (unit tests), calls it directly with ``native_uuid``, ``name``,
    ``model``, ``effort``, ``manager_session`` and ``first_input``. Otherwise delegates to
    ``oc_seat.launch_manager_session`` with ``m1_key=f'app:new-manager:{native_uuid}'``,
    ``no_wait=True``, ``attested_app_start=True`` and the caller's verified Dan ``door``.
    """
    if not isinstance(native_uuid, str) or not native_uuid:
        raise ReaderError(400, 'schema', 'a canonical native UUID is required')
    try:
        canonical = str(uuid_module.UUID(native_uuid))
    except (ValueError, AttributeError) as error:
        raise ReaderError(400, 'schema', 'a canonical native UUID is required') from error
    if canonical != native_uuid:
        raise ReaderError(400, 'schema', 'a canonical native UUID is required')
    clean = valid_name(name)
    if clean is None:
        raise ReaderError(400, 'schema', 'the name must be printable text of at most 80 characters')
    stamped_session = None
    if manager_session is not None and str(manager_session).strip():
        stamped_session = valid_manager_session(manager_session)
        if stamped_session is None:
            raise ReaderError(400, 'schema', 'managerSession must be a Manager-Session number (e.g. 364 or 364-a)')
    model, effort = _validated_choices(model, effort, backend=backend)
    sid = ('agy-' if backend == 'antigravity' else 'cc-') + native_uuid

    def _default_start(**_kwargs):
        import oc_backend
        import oc_seat
        from engine.room import Room
        from engine.store import Store

        owned = store is None
        target_store = Store.open() if owned else store
        try:
            target_room = room if room is not None else Room.over(target_store)
            number = int(stamped_session) if stamped_session and stamped_session.isdigit() else None
            body = first_input if isinstance(first_input, str) and first_input else FirstMessages().get()['manager']
            try:
                return oc_seat.launch_manager_session(
                    store=target_store,
                    room=target_room,
                    engine=backend,
                    body=body,
                    m1_key=f'app:new-manager:{native_uuid}',
                    model=model,
                    variant=effort,
                    title=clean,
                    number=number,
                    no_wait=True,
                    attested_app_start=True,
                    door=door,
                    env=env,
                    catalog=catalog,
                    host=host,
                )
            except oc_backend.SeatError as err:
                code = getattr(err, 'code', None) or 'refused'
                http_code = (
                    403 if code in ('dan_door_required', 'door_required', 'not_attested', 'no_authority', 'act_not_listed')
                    else 400 if code in ('invalid_argument', 'invalid_door')
                    else 409
                )
                raise ReaderError(http_code, code, str(err)) from err
        finally:
            if owned:
                target_store.close()

    runner = start if start is not None else _default_start
    if stamped_session is not None:
        names.set(sid, clean, manager_session=stamped_session)
    else:
        names.set(sid, clean)  # the row shows its name from its very first appearance
    try:
        result = runner(native_uuid=native_uuid, name=clean, model=model, effort=effort,
                        manager_session=stamped_session, first_input=first_input)
    except ReaderError:
        raise
    except (RuntimeError, ValueError) as error:
        raise ReaderError(409, 'refused', f'the Manager launch was refused: {error}; nothing was launched') from error
    except OSError as error:
        raise ReaderError(502, 'reply-lost', 'the manager start did not answer; the App reads Room when '
                          'the launch appears') from error
    record = result.get('record') if isinstance(result, dict) else None
    record_uuid = record.get('native_uuid') if isinstance(record, dict) else None
    if not isinstance(result, dict) or record_uuid not in (None, native_uuid):
        raise ReaderError(502, 'reply-mismatch', 'the start answered a different session; re-read the session list')
    session_id = result.get('session') or sid
    return {'executionId': session_id, 'sid': session_id, 'session_id': session_id,
            'session': session_id, 'uuid': native_uuid, 'name': clean,
            'generation': record.get('generation') if isinstance(record, dict) else None,
            'state': record.get('state') if isinstance(record, dict) else None,
            'seat': result.get('seat'), 'seatNumber': result.get('seat_number'),
            'model': model, 'effort': effort, 'sent': False,
            'warnings': [str(w)[:400] for w in (result.get('warnings') or [])][:20],
            'backend': backend,
            **({'managerSession': stamped_session} if stamped_session is not None else {})}
