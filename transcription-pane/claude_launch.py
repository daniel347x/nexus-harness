"""Pane-side New Manager: one fresh, named Manager conversation through the host's own launch path.

The pane composes nothing of its own. It runs the operator launcher's exact ``run_launch``
(``scripts/claude_manager_headless.py``: compose and publish the Manager prompt, then one host
``launch`` with role ``Manager``) against the running host, so a pane launch and
``claude_manager_headless.sh launch --model M --effort E`` are the same request. The existing
Manager is never touched: a new conversation gets a new native UUID, and selecting it as the
Send target is the browser's own explicit step afterwards.

The browser allocates the native UUID. The host refuses a second launch of a registered UUID,
so a repeated or lost-reply request can never create two conversations; it answers with the
first launch's record instead.

Names are display-only: the engine store's ``mark_marks(kind='name')`` maps a native UUID
to its chosen name, never identity or authority. Saved first messages still live in the
Library's ``first-messages.json``. Both stores are read and published atomically.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sqlite3
import sys
import threading
import time
import uuid as uuid_module

from claude_reader import ReaderError
import mark_files
import oc_history_settings

_SCRIPTS_PATH = str(Path(__file__).resolve().parent.parent / 'scripts')
if _SCRIPTS_PATH not in sys.path:
    sys.path.insert(0, _SCRIPTS_PATH)
import mark_document  # noqa: E402  (the one lazily opened MarkStore per call)
import model_catalog  # noqa: E402  (the one models, effort and launch catalog)
from engine.mark.addresses import MarkAddressError, validate_subject  # noqa: E402  (canonical session subjects)

REPO = Path(__file__).resolve().parent.parent
SCRIPTS = REPO / 'scripts'
OC_CONFIG = SCRIPTS / '.oc_config.json'
NAME_LIMIT = 80
NAMES_LIMIT = 4096
BACKENDS = ('claude', 'antigravity')
# One launch runs the host's native auth/version preflight before it answers. This bounds only
# this observer's wait; the host's launch is never cancelled by it.
LAUNCH_OBSERVER_SECONDS = 120.0
HOST_START_WAIT_SECONDS = 30.0
# Between tries while a live host refuses a launch because a recorded transition holds its gate.
HOST_TRANSITION_PAUSE_SECONDS = 5.0

_launch_lock = threading.Lock()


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
#   comment=Display-only names and optional typed manager_session numbers in the engine store as mark_marks(kind='name'): storage is prefixed session:cc-/agy-/ses_, while all()/manager_sessions() answer by native bare UUID and get/set/forget accept both. set/set_manager_session/forget preserve any existing typed manager_session stamp. Display names never grant identity or Send authority.,
# ]
class SessionNames:
    """Durable display names and typed manager_session stamps in the engine store; prefixed storage, native readers."""

    def __init__(self, path=None, lock_path=None):
        self.path = path          # accepted from callers that still pass a Library path; never read
        self.lock_path = lock_path
        self.lock = threading.Lock()
        self._cache_key = None
        self._cache_rows = None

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
        """The canonical `session:` subject one ident names: prefixed sid, or a canonical bare UUID as Claude."""
        if not isinstance(ident, str) or not ident:
            raise ValueError('a canonical session UUID or a prefixed session id is required')
        if ident.startswith('session:'):
            subject = ident
        elif ident.startswith(('cc-', 'agy-', 'ses_')):
            subject = 'session:' + ident
        else:
            try:
                canonical = str(uuid_module.UUID(ident))
            except (ValueError, AttributeError, TypeError):
                raise ValueError('a canonical session UUID or a prefixed session id is required') from None
            if canonical != ident:
                raise ValueError('a canonical session UUID or a prefixed session id is required')
            subject = 'session:cc-' + ident
        try:
            return validate_subject(subject)
        except MarkAddressError as error:
            raise ValueError(str(error)) from None

    @classmethod
    def _read_row(cls, marks, ident):
        """One name row: a prefixed sid names its own subject; a bare UUID tries Claude, then Antigravity."""
        if not isinstance(ident, str) or not ident:
            raise ValueError('a canonical session UUID or a prefixed session id is required')
        if ident.startswith(('session:', 'cc-', 'agy-', 'ses_')):
            return marks.get_mark(cls._to_subject(ident), 'name')
        canonical = cls._to_subject(ident)[len('session:cc-'):]
        for subject in ('session:cc-' + canonical, 'session:agy-' + canonical):
            row = marks.get_mark(subject, 'name')
            if row is not None:
                return row
        return None

    def _rows(self):
        import pane_room
        store_id = pane_room.store_identity()
        with mark_document.open_marks(read_only=True) as marks:
            rev = marks.revision('session-names')
            key = (store_id, rev)
            if store_id is not None:
                with self.lock:
                    if self._cache_key == key and self._cache_rows is not None:
                        return self._cache_rows
            rows = tuple(marks.list_marks('name'))
        if store_id is not None:
            with self.lock:
                self._cache_key, self._cache_rows = key, rows
        return rows

    def _invalidate_cache(self):
        with self.lock:
            self._cache_key = None
            self._cache_rows = None

    def _read(self):
        """Every remembered name, keyed by its native bare UUID (or its own ses_… id), for display readers."""
        return {self._to_native_key(row.subject): row.value for row in self._rows() if row.value}

    def _numbers(self):
        return {self._to_native_key(row.subject): str(row.meta['manager_session'])
                for row in self._rows() if row.meta.get('manager_session')}

    def get(self, native_uuid):
        """The chosen display name for a session, or None; a display read never raises on an odd ident."""
        try:
            with mark_document.open_marks(read_only=True) as marks:
                row = self._read_row(marks, native_uuid)
        except ValueError:
            return None
        return row.value if row is not None and row.value else None

    def all(self):
        return self._read()

    def manager_session(self, native_uuid):
        """Typed manager_session number stored for native_uuid, or None (never parsed from display name)."""
        with mark_document.open_marks(read_only=True) as marks:
            row = self._read_row(marks, native_uuid)
        return str(row.meta['manager_session']) if row is not None and row.meta.get('manager_session') else None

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
        self._invalidate_cache()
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
        self._invalidate_cache()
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
        self._invalidate_cache()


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
#   comment=Saved first messages for new Managers/sub-sessions in the Library with their own WSL flock and strict verified mutations; damaged-byte copy failures propagate before publication. Display reads fall back to built-ins and empty/default text removes an override. Desktop and phone share the same templates.,
# ]
class FirstMessages:
    """Shared Library first-message templates; strict mutations require verified damaged-byte preservation."""

    KINDS = tuple(DEFAULT_FIRST_MESSAGES)

    def __init__(self, path=None, lock_path=None):
        settings = oc_history_settings.load() if path is None or lock_path is None else None
        self.path = Path(path if path is not None else settings.mark_path('first_messages'))
        self.lock_path = Path(lock_path if lock_path is not None else settings.mark_lock('first_messages'))
        self.lock = threading.Lock()

    def _saved(self, strict=False):
        state, data, error = mark_files.read_document(self.path)
        if strict and state == 'unreadable':
            raise error
        if strict and state == 'unparseable':
            mark_files.preserve_unreadable(self.path)
        saved = data.get('messages') if isinstance(data, dict) else None
        return {k: v for k, v in saved.items() if k in self.KINDS and isinstance(v, str) and v.strip()} \
            if isinstance(saved, dict) else {}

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
            saved = self._saved(strict=True)
            for kind, text in changes.items():
                if text.strip() and text != DEFAULT_FIRST_MESSAGES[kind]:
                    saved[kind] = text
                else:
                    saved.pop(kind, None)
            body = json.dumps({'schemaVersion': 1, 'messages': saved}, ensure_ascii=False, indent=1).encode('utf-8')
            mark_files.publish(self.path, body)
        return self.get()


def apply_names(rows, names):
    """Show each primary inventory row by its chosen name, when it has one (display only).

    A chosen name (New Manager launch or sidebar rename) wins over the transcript's
    Manager-Session token and the host title; it never changes identity or authority."""
    for row in rows:
        if isinstance(row, dict) and not row.get('parentUuid') and row.get('role') != 'subagent':
            name = names.get(row.get('uuid'))
            if name:
                row['sessionLabel'], row['nameSource'] = name, 'chosen'
    return rows


def next_session_number(config_path=OC_CONFIG, *, stamped=()):
    """Next numeric Manager-Session integer: one above Room's primary holder or the highest typed stamp, or 1.

    The number comes from Room's primary standing holder (`Room.holder("primary")`): the
    ``Manager-Session-NNN`` ordinal in its title first, else its number — never the legacy
    `.oc_config.json` at ``config_path`` (the parameter stays only for caller compatibility)."""
    numbers = []
    try:
        import pane_room
        room = pane_room.open_room()
        try:
            answer = room.holder("primary", index_only=True) if room is not None else None
        finally:
            pane_room.close_room(room)
        held = answer.get("data") if isinstance(answer, dict) else None
        if isinstance(answer, dict) and answer.get("ok") and isinstance(held, dict) and held.get("session"):
            match = re.search(r"Manager-Session-([0-9]+)", str(held.get("title") or ""), re.I)
            if match:
                numbers.append(int(match.group(1)))
            elif held.get("number") is not None:
                numbers.append(int(held["number"]))
    except Exception:
        pass
    for value in stamped:
        text = str(value).strip() if value is not None else ''
        if re.fullmatch(r'[0-9]{1,6}', text):
            numbers.append(int(text))
    return max(numbers) + 1 if numbers else 1


def next_session_name(names=(), labels=(), config_path=OC_CONFIG, *, stamped=()):
    """Default name: one above the highest stamped Manager-Session number.

    Sources: Room's primary standing holder (`Room.holder("primary")`) and any typed numeric
    ``manager_session`` launch labels supplied in ``stamped``. Free-text session names and transcript
    labels are never regex-parsed. Dan can edit the default name.
    """
    return f'Manager-Session-{next_session_number(config_path, stamped=stamped)}'


def _launcher():
    import sys
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    import claude_manager_headless
    return claude_manager_headless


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
    return {'model': claude['launch_default']['model'],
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
    _launcher()
    from claude_headless.launch import _validated_effort, _validated_model
    try:
        return _validated_model(model), _validated_effort(effort)
    except ValueError as error:
        raise ReaderError(400, 'schema', str(error)) from error


def _run_agy_launch(client, args):
    """Reuse native Manager registry birth labels and doctrine for one Neon launch; sends nothing."""
    launcher = _launcher()
    from claude_headless.client import required_call
    from claude_headless.manager import compose_agy_manager_prompt
    prompt = compose_agy_manager_prompt(strict=bool(getattr(args, 'strict', False)))
    labels = dict(launcher.launch_labels(prompt, getattr(args, 'manager_session', None)) or {})
    labels['result_required'] = 'false'
    record = required_call(
        client, 'antigravity', operation='launch', host_uuid=args.uuid,
        model=args.model, effort=args.effort, system_prompt=prompt['text'],
        doctrine_source=prompt['doctrine_source'], agent='manager',
        program=None, socket=None, parent=None, labels=labels, role='Manager',
    )
    return {'status': 'launch_requested', 'sent': False, 'warnings': prompt['warnings'], 'record': record}


def _transport_down(error):
    from claude_headless.client import HostNotSent
    if isinstance(error, HostNotSent):
        error = error.cause
    return isinstance(error, (ConnectionRefusedError, FileNotFoundError, ConnectionResetError, BrokenPipeError))


def _host_owned(client):
    """Someone else is bringing the host up (see PaneLaunchClient.host_owned): join, never start."""
    owned = getattr(client, 'host_owned', None)
    return owned is not None and owned()


def _reach_host(client, start_host, clock, sleep):
    """Make the host answer health: True if this request started it, False if it was up, None to join.

    A host another owner is bringing up is joined, never raced; only a host nobody owns is started."""
    try:
        client.call('health')
        return False
    except ReaderError:
        raise
    except OSError as error:
        if _transport_down(error) and _host_owned(client):
            return None
        if not _transport_down(error) or start_host is None:
            raise ReaderError(502, 'host-unavailable', 'the Claude host is not answering; nothing was launched. '
                              'Check it with: bash scripts/claude_host.sh call health') from error
    try:
        start_host()
    except Exception as start_error:  # noqa: BLE001 - reported verbatim, nothing launched
        if _host_owned(client):
            return None  # the start lost to a restart or start that got there first
        raise ReaderError(502, 'host-unavailable', 'the Claude host was not running and could not be started: '
                          f'{start_error}; nothing was launched') from start_error
    deadline = clock() + HOST_START_WAIT_SECONDS
    while True:
        try:
            client.call('health')
            return True
        except OSError:
            if clock() >= deadline:
                raise ReaderError(502, 'host-unavailable', 'the Claude host was started but is not answering '
                                  'yet; nothing was launched — try New Manager again in a moment') from None
            sleep(0.5)


# @beacon[
#   id=opc-pane@launch_manager,
#   slice_labels=opc-pane,opc-manager,opc-host-callers,opc-agents-prompts,
#   kind=ast,
#   comment=Launch Claude or Neon Managers with the shared Manager registry birth labels and optional typed Manager Session using launch_defaults_payload() — the one config/models.json catalog's Claude and Antigravity defaults, suggestion lists and canonical efforts — and retain browser UUID names host-owner joining no-effect retries and exact registered-UUID replay. Native role and result_required behavior remain unchanged.,
# ]
def launch_manager(*, native_uuid, name, model, effort, names, client, start_host=None, run_launch=None,
                   manager_session=None, backend='claude', clock=time.monotonic, sleep=time.sleep):
    """One fresh Manager through the host's launch path with shared registry birth labels; nothing is sent.

    ``client.call(method, **params)`` reaches the host (``health``/``launch``/``state``/``antigravity``);
    ``client.host_owned()`` and ``client.wait_host()``, when present, say a host is coming and
    wait a lap for it; ``start_host()`` starts a stopped host nobody owns (its own lock refuses
    a second host); ``run_launch`` defaults to ``claude_manager_headless.run_launch`` for Claude
    or ``_run_agy_launch`` for Antigravity; ``manager_session`` is the optional typed number
    (e.g. ``'364'`` or ``'364-a'``) stamped into both ``SessionNames`` and the host's immutable
    ``labels.manager_session``. Returns a small JSON-safe summary.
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
    joined, host_started = False, False
    while True:
        # A join holds no lock, so one launch waiting out a gap never refuses another; a
        # launch that already waited queues behind the current one rather than bouncing.
        if not _launch_lock.acquire(blocking=joined):
            raise ReaderError(409, 'busy', 'a New Manager launch is already in progress; wait for it to appear')
        try:
            if not joined:
                sid = ('agy-' if backend == 'antigravity' else 'cc-') + native_uuid
                if stamped_session is not None:
                    names.set(sid, clean, manager_session=stamped_session)
                else:
                    names.set(sid, clean)  # the row shows its name from its very first appearance
            reached = _reach_host(client, start_host, clock, sleep)
            result = None
            if reached is not None:
                host_started = host_started or reached
                result = _request_launch(client, run_launch, native_uuid, clean, model, effort, host_started, sleep,
                                         manager_session=stamped_session, backend=backend)
            if result is not None:
                return result
        finally:
            _launch_lock.release()
        joined = True
        if reached is None:
            client.wait_host()


# @beacon[
#   id=opc-pane@_request_launch,
#   slice_labels=opc-pane,opc-claude-restart,
#   kind=ast,
#   comment=One staged Manager UUID through the existing Claude operator launcher or Antigravity Manager launch (passing any typed manager_session for host launch labels); joins only confirmed no-effect connect/transition refusals, reads a registered UUID instead of relaunching, and leaves possible-write losses query-only.,
# ]
def _request_launch(client, run_launch, native_uuid, clean, model, effort, host_started, sleep,
                    manager_session=None, backend='claude'):
    """One launch request and its summary, or None when it certainly never launched: rejoin."""
    from claude_headless.client import HostNotSent
    is_agy = backend == 'antigravity'
    prefix = 'agy-' if is_agy else 'cc-'
    execution = prefix + native_uuid
    if is_agy:
        runner = run_launch or _run_agy_launch
    else:
        launcher = None if run_launch is not None else _launcher()
        runner = run_launch or launcher.run_launch
    args = argparse.Namespace(uuid=native_uuid, cwd=None, model=model, effort=effort,
                              agent='manager' if is_agy else None,
                              program=None, socket_handle=None, parent=None, workflowy_url=None,
                              manager_session=manager_session, strict=False,
                              **({'backend': 'antigravity'} if is_agy else {}))
    already = False
    try:
        result = runner(client, args)
        record = result.get('record') if isinstance(result, dict) else None
        warnings = result.get('warnings') if isinstance(result, dict) else []
    except ReaderError as error:
        from claude_headless.errors import EXECUTION_EXISTS, TRANSITION_IN_PROGRESS, UNKNOWN_METHOD, error_code
        code = error_code(error)
        if code == TRANSITION_IN_PROGRESS:
            sleep(HOST_TRANSITION_PAUSE_SECONDS)  # the live host's launch gate, shut for a recorded transition
            return None
        if is_agy and code == UNKNOWN_METHOD:
            raise ReaderError(409, 'refused', 'this host does not support Antigravity Manager launches yet '
                              '(restart the host to enable it); nothing was launched') from error
        if code != EXECUTION_EXISTS:
            raise
        # The same browser request reached the host before (lost reply or double click):
        # answer with that first launch, never a second conversation.
        record = (client.call('antigravity', operation='state', execution_id=execution) if is_agy
                  else client.call('state', execution_id=execution))
        warnings, already = [], True
    except ValueError as error:  # composition drift or host refusal before any launch
        raise ReaderError(409, 'refused', f'the Manager launch was refused: {error}; nothing was launched') from error
    except HostNotSent:
        return None
    except OSError as error:
        # The request may already be with the host: never relaunch, just watch for the row.
        raise ReaderError(502, 'reply-lost', 'the host did not answer in time; the launch may still be '
                          'starting and is selected automatically when it appears') from error
    record_uuid = record.get('host_uuid') if is_agy and isinstance(record, dict) else (
        record.get('native_uuid') if isinstance(record, dict) else None)
    if (not isinstance(record, dict) or record_uuid != native_uuid or record.get('role') != 'Manager'
            or (is_agy and record.get('execution_id') != execution)):
        raise ReaderError(502, 'reply-mismatch', 'the host answered a different session; re-read the session list')
    summary = {'executionId': execution, 'uuid': native_uuid, 'name': clean,
               'generation': record.get('generation'), 'state': record.get('state'),
               'model': model, 'effort': effort, 'hostStarted': host_started, 'alreadyLaunched': already,
               'warnings': [str(w)[:400] for w in (warnings or [])][:20], 'sent': False}
    if is_agy:
        summary['backend'] = 'antigravity'
    if manager_session is not None:
        summary['managerSession'] = manager_session
    return summary


# @beacon[
#   id=opc-pane@PaneLaunchClient,
#   slice_labels=opc-pane,opc-claude-restart,
#   kind=ast,
#   comment=Fixed local Manager-launch transport (Claude and Antigravity) and read-only owner evidence: joins pending lifecycle records or live locks on the same root/socket, with injected scratch paths and no competing start or native cancellation.,
# ]
class PaneLaunchClient:
    """The pane's launch transport: health/launch/state/antigravity only, over the read client's framing.

    The observer budget covers the host's native preflight; disconnecting never cancels it.
    ``socket_path`` and ``state_root`` default to the live host's own."""
    METHODS = frozenset(('health', 'launch', 'state', 'antigravity'))

    def __init__(self, budget=LAUNCH_OBSERVER_SECONDS, *, socket_path=None, state_root=None):
        from claude_live import PaneHostClient
        self.budget = budget
        self.state_root = state_root
        self.transport = PaneHostClient(socket_path)
        self.transport.METHODS = self.METHODS

    def host_owned(self):
        """A recorded unfinished transition, or a live holder of a host lock, owns bringing it up.

        Read-only. Evidence that cannot be read is unknown, never leave to start a host."""
        _launcher()
        from claude_headless.host import STATE_ROOT
        from claude_headless.restart_state import lock_free, physical_pending, read_operations
        root = Path(self.state_root if self.state_root is not None else STATE_ROOT)
        try:
            return (any(physical_pending(row) for row in read_operations(root))
                    or not lock_free(root / 'host.lock', read_only=True)
                    or not lock_free(root / 'account-transition.lock', read_only=True))
        except (OSError, ValueError, KeyError, sqlite3.Error):
            return True

    def wait_host(self):
        """One lap of joining a host that is coming, so its owner can be asked again after it."""
        from claude_headless.client import HostNotSent
        try:
            self.transport.wait_for_host(deadline=time.monotonic() + HOST_START_WAIT_SECONDS)
        except HostNotSent:
            pass

    def call(self, method, **params):
        if method not in self.METHODS:
            raise ValueError('pane launch client: health/launch/state/antigravity only')
        is_launch = method == 'launch' or (method == 'antigravity' and params.get('operation') == 'launch')
        deadline = time.monotonic() + (self.budget if is_launch else 12)
        return self.transport.call(method, reader_deadline=deadline, **params)


def start_host_process():
    """Start a stopped host exactly as ``claude_host.sh start`` does; it refuses a second host."""
    _launcher()
    from claude_headless.restart import start_host_fresh
    return start_host_fresh()
