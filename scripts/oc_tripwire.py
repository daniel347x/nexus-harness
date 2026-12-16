#!/usr/bin/env python3
"""oc_tripwire.py — the sentinel tripwire: the instant a sentinel file goes, halt every agent, reversibly.

Run in WSL through the launcher (the installed copy at /usr/local/lib/oc-tripwire/commits/<commit>/
pins only stdlib + engine/state/process.py + config/field_ownership.toml; root verbs re-run via sudo -n):

    oc.sh tripwire status                          live service, pinned closure SHA/import, kernel watches, E: pipe, halt
    oc.sh tripwire mode off|observe|halt           switch the mode (the watcher reloads its config at once)
    oc.sh tripwire resume [--kill-pid P ...] [--force]  request watcher-owned resume with intent & outcome notices
    oc.sh tripwire place                           create every configured sentinel that is missing
    oc.sh tripwire trip --reason TEXT              trip by hand: a panic button, and the door for the E: watcher
    oc.sh tripwire peers --json                    open sessions from Room (run in user context inside unit cgroup)
    oc.sh tripwire notify IID --kind KIND          send attested job:oc-tripwire Mail notice (trip|resume-intent|resume-outcome)
    oc.sh tripwire drill [--popup]                 the drill: test sentinels and a dummy process tree, nothing real touched
    oc.sh tripwire install [--dest DIR]            install commit-addressed closure + Type=notify unit (validating registry)
    oc.sh tripwire watch                           the Type=notify watcher itself (system service, as root)
"""
from __future__ import annotations

import argparse
import ast
import base64
import csv
import ctypes
import ctypes.util
import errno
import fcntl
import fnmatch
import hashlib
import io
import json
import os
from pathlib import Path
import pwd
import re
import select
import shutil
import signal
import socket
import struct
import subprocess
import sys
import time
import tomllib
from typing import Any, Callable
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.realpath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from engine.state.process import _read_boot_id, capture_witness, read_process  # noqa: E402

DEFAULT_CONFIG = '/etc/oc-tripwire/sentinels.toml'
INSTALL_DIR = '/usr/local/lib/oc-tripwire'
UNIT_PATH = '/etc/systemd/system/oc-tripwire.service'
DEFAULT_STATE_DIR = '/var/lib/oc-tripwire'
HALT_LOCK = os.path.join(DEFAULT_STATE_DIR, 'halt.lock')
REPO_DEFAULT = '/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion'
SENTINEL_NAME = 'OC-SENTINEL-DO-NOT-DELETE'
# E: (drvfs) is walked in NTFS order, alphabetical: `+` sorts before `.`, letters and `_`, so an rm -rf of an E: folder
# deletes this name first. The Windows watcher (scripts/windows/oc_tripwire_watch.ps1) watches these.
WINDOWS_SENTINEL_NAME = '+OC-SENTINEL-DO-NOT-DELETE'
WINDOWS_DIR = '/mnt/c/ProgramData/oc-tripwire'
WINDOWS_SCRIPT = 'oc_tripwire_watch.ps1'
FOLLOW_UP = '[ap:9P73OJ]'                # Dan's ruling: what the trip message to the Manager says and authorizes
MODES = ('off', 'observe', 'halt')
LOG_MAX = 256 * 1024
QUIET_WAKE_S = 60.0                      # Fixed U8-P9/U8-P14 inotify quiet wake (<< 3600 s WatchdogSec; [ap:ERSQ0A])
WSL_INIT_INTEROP = '/run/WSL/1_interop'

TOOLS_SLICE_REL = 'engine.slice/engine-room.slice/engine-room-tools.slice'
TOOLS_SLICE_CGROUP = '/' + TOOLS_SLICE_REL
ENGINE_ROOM_SYSTEM_UNITS: tuple[str, ...] = (
    'oc-engine.service',
    'oc-payload-proxy.service',
    'oc-manager-app.service',
    'oc-memory-cap-watch.service',
    'oc-tripwire.service',
)
VALID_MANAGERS = frozenset({'system', 'user'})
VALID_UNIT_CLASSES = frozenset({'timer_job', 'watchdog_daemon', 'continuous_service', 'timer'})
VALID_HALT_CLASSES = frozenset({'pause', 'run'})
_ORDINARY_PASS_UNIT_RE = re.compile(r'^oc-pass-[0-9].*\.service$')
_UNIT_NAME_RE = re.compile(r'^[^/\s]+\.(?:service|timer)$')
_MANAGER_HEADER_RE = re.compile(r'(?im)^\s*#\s*manager\s*[:=]\s*(system|user)\b')

SENTINEL_TEXT = (
    'OC SENTINEL: DO NOT DELETE, MOVE OR RENAME THIS FILE.\n\n'
    'It is a tripwire. Deleting or moving it halts every agent on this machine at once (Dan\'s sentinel tripwire:\n'
    'opencode-companion scripts/oc_tripwire.py, docs/tripwire.md). If you are cleaning up this folder, stop: you\n'
    'are about to delete something that matters. To retire a sentinel, first run: oc.sh tripwire mode off\n')

DAN_WORDS = (
    '"the message that gets sent to the Manager ... say the Manager should very, very carefully review and figure '
    'out the killed process, do the work, and probably, frankly, to avoid the Manager session running out, that the '
    'Manager be requested to fork a worker, or even forklift if its own context is low, a quick program to do all '
    'the evaluation to see if it\'s safe to resume and so on, and to try to carry that forward on my behalf. Because '
    'if this happens in the middle of the night, I don\'t want to lose the whole night if possible."\n\n'
    '"I would ask that that message specifically request that the Manager either fork a worker or forklift a quick '
    'program, depending on its own context level, and max thinking, because something like this is critical to get '
    'right. And that the message say that that worker, that Opus 5.5 and max thinking, is free to do a careful '
    'reconnaissance and even restore things from our every-15-minute backup if needed because some deletions '
    'occurred. And I can\'t give without being provided an explicit set of instructions, because the scenario is '
    'unknown ahead of time."\n\n'
    '"to just use its best judgment whether to keep things halted for me to return or whether it\'s reasonably safe '
    'to do a restore and manage the resumption of everything itself on my behalf, just to keep things moving." ... '
    '"when it is, according to the best effort of a max thinking Opus 5.5 agent, reasonably safe to handle restores '
    'and resuming and cross-checking everything itself, then it should be empowered to do so. And it should also, as '
    'noted, feel free to keep the halt until I return."')


def now_iso(t: float | None = None) -> str:
    t = time.time() if t is None else t
    return time.strftime('%Y-%m-%dT%H:%M:%S', time.gmtime(t)) + f'.{int(t * 1000) % 1000:03d}Z'


def stamp(t: float | None = None) -> str:
    return time.strftime('%Y%m%dT%H%M%SZ', time.gmtime(time.time() if t is None else t))


def fsync_dir(path: str | Path) -> None:
    """Fsync a directory so renames and unlinks inside it are durable across power loss."""
    dfd = os.open(os.fspath(path), os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(dfd)
    finally:
        os.close(dfd)


def write_atomic(path: str | Path, data: str, mode: int = 0o644) -> None:
    path_str = os.fspath(path)
    parent = os.path.dirname(os.path.abspath(path_str))
    os.makedirs(parent, exist_ok=True)
    tmp = f'{path_str}.tmp.{os.getpid()}'
    with open(tmp, 'w', encoding='utf-8') as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(tmp, mode)
    os.replace(tmp, path_str)
    fsync_dir(parent)


def file_sha256(path: str | Path) -> str:
    """SHA-256 of one file on disk; raises OSError loudly if missing or unreadable."""
    with open(os.fspath(path), 'rb') as f:
        return hashlib.sha256(f.read()).hexdigest()


def crop(text: str, n: int = 300) -> str:
    return text if len(text) <= n else text[:n - 1] + '…'


def read_json_strict(path: str | Path) -> Any:
    """Read a JSON file strictly; raises OSError or ValueError on any missing/unreadable/malformed input."""
    with open(os.fspath(path), encoding='utf-8-sig') as f:
        return json.load(f)


def read_halt_lock_file(path: str | Path = HALT_LOCK) -> tuple[str, str | None, dict[str, Any] | None]:
    """Read halt.lock strictly matching engine.msg.worker.read_halt_lock.

    Returns:
      - ('absent', None, None) strictly on FileNotFoundError
      - ('active', incident_id, parsed_dict) when valid JSON dict has non-empty string 'incident'
      - ('unreadable', None, None) on any other OSError, decode error, or malformed payload (fail-closed)
    """
    lock_path = Path(path)
    try:
        raw = lock_path.read_text(encoding='utf-8')
    except FileNotFoundError:
        return ('absent', None, None)
    except (OSError, UnicodeDecodeError):
        return ('unreadable', None, None)
    try:
        parsed = json.loads(raw)
    except ValueError:
        return ('unreadable', None, None)
    if not isinstance(parsed, dict):
        return ('unreadable', None, None)
    has_inc = 'incident' in parsed
    has_inc_id = 'incident_id' in parsed
    if has_inc and has_inc_id and parsed['incident'] != parsed['incident_id']:
        return ('unreadable', None, None)
    value = parsed.get('incident') if has_inc else parsed.get('incident_id')
    if not isinstance(value, str) or not value.strip():
        return ('unreadable', None, None)
    return ('active', value.strip(), parsed)


# @beacon[
#   id=oc-tripwire@halt_in_force,
#   slice_labels=opc-tripwire,opc-history,
#   kind=ast,
#   comment=Single halt-lock reader over /var/lib/oc-tripwire/halt.lock matching engine.msg.worker.read_halt_lock: returns None strictly when halt.lock is absent, a reason line when active, or a fail-closed unreadable halt line when corrupt/unreadable.,
# ]
def halt_in_force(path: str | Path | None = None) -> str | None:
    """One-line halt reason from halt.lock (fail-closed on unreadable), or None strictly when absent."""
    lock_path = HALT_LOCK if path is None else os.fspath(path)
    state, iid, parsed = read_halt_lock_file(lock_path)
    if state == 'absent':
        return None
    if state == 'active':
        since = (parsed or {}).get('since') or 'not recorded'
        return (f'sentinel tripwire halt {iid} in force since {since} '
                '(oc.sh tripwire status; resume: oc.sh tripwire resume)')
    return f'sentinel tripwire halt.lock at {lock_path} is unreadable (fail-closed; check oc.sh tripwire status)'


# ----------------------------------------------------------------------------------------------- ONE unit registry (X-12)

def resolve_registry_path(registry_path: str | Path | None = None) -> Path:
    """Resolve the ONE declared unit registry file.

    Prefers an explicit path, then the pinned closure file beside __file__ (commits/<C>/config/field_ownership.toml).
    Falls back to the repository root config/field_ownership.toml ONLY when executing directly from scripts/.
    An installed closure under commits/<C>/ with a missing pinned registry fails closed (never reads a checkout).
    """
    if registry_path is not None:
        return Path(registry_path)
    pinned = Path(HERE) / 'config' / 'field_ownership.toml'
    if pinned.exists():
        return pinned
    if Path(HERE).name == 'scripts':
        return Path(HERE).parent / 'config' / 'field_ownership.toml'
    return pinned


# @beacon[
#   id=oc-tripwire@load_unit_registry,
#   slice_labels=opc-tripwire,
#   kind=ast,
#   comment=Fail-closed parser of the ONE declared Engine Room [[units]] registry (config/field_ownership.toml, X-12): validates non-empty [[units]], unique unit/timer names, manager in {system,user}, valid class, and required halt_class in {pause,run} on every timer-bearing row.,
# ]
def load_unit_registry(registry_path: str | Path | None = None) -> list[dict[str, Any]]:
    """Read and validate the ONE Engine Room [[units]] registry fail-closed."""
    path = resolve_registry_path(registry_path)
    with open(path, 'rb') as f:
        data = tomllib.load(f)
    if not isinstance(data, dict) or 'units' not in data:
        raise ValueError(f'{path}: missing [[units]] table')
    raw_units = data['units']
    if not isinstance(raw_units, list) or not raw_units:
        raise ValueError(f'{path}: [[units]] must be a non-empty list')

    rows: list[dict[str, Any]] = []
    seen_units: set[str] = set()
    seen_timers: set[str] = set()
    for idx, row in enumerate(raw_units):
        if not isinstance(row, dict):
            raise ValueError(f'{path}: units[{idx}] must be a table')
        unit = row.get('unit')
        if not isinstance(unit, str) or not _UNIT_NAME_RE.fullmatch(unit):
            raise ValueError(f'{path}: units[{idx}].unit invalid: {unit!r}')
        if unit in seen_units:
            raise ValueError(f'{path}: duplicate unit {unit!r} in [[units]]')
        seen_units.add(unit)

        manager = row.get('manager')
        if not isinstance(manager, str) or manager not in VALID_MANAGERS:
            raise ValueError(f'{path}: units[{idx}] ({unit}) invalid manager {manager!r}; expected system or user')

        unit_class = row.get('class')
        if not isinstance(unit_class, str) or unit_class not in VALID_UNIT_CLASSES:
            raise ValueError(
                f'{path}: units[{idx}] ({unit}) invalid class {unit_class!r}; '
                f'expected one of {sorted(VALID_UNIT_CLASSES)}'
            )

        owner_unit = row.get('owner_unit')
        if owner_unit is not None and (not isinstance(owner_unit, str) or not owner_unit.strip()):
            raise ValueError(f'{path}: units[{idx}] ({unit}) invalid owner_unit {owner_unit!r}')

        timer_val = row.get('timer')
        if timer_val is not None:
            if not isinstance(timer_val, str) or not timer_val.endswith('.timer') or not _UNIT_NAME_RE.fullmatch(timer_val):
                raise ValueError(f'{path}: units[{idx}] ({unit}) invalid timer {timer_val!r}')
        elif unit_class == 'timer' or unit.endswith('.timer'):
            if not unit.endswith('.timer'):
                raise ValueError(f'{path}: units[{idx}] ({unit}) class=timer requires .timer unit or timer field')
            timer_val = unit

        if timer_val is not None:
            if timer_val in seen_timers:
                raise ValueError(f'{path}: duplicate timer {timer_val!r} in [[units]]')
            seen_timers.add(timer_val)

        is_timer_bearing = timer_val is not None or unit_class in ('timer_job', 'timer') or unit.endswith('.timer')
        halt_class = row.get('halt_class')
        if is_timer_bearing:
            if timer_val is None:
                raise ValueError(f'{path}: units[{idx}] ({unit}) timer_job row requires timer field')
            if not isinstance(halt_class, str) or halt_class not in VALID_HALT_CLASSES:
                raise ValueError(
                    f'{path}: units[{idx}] ({unit}) timer-bearing row requires halt_class in '
                    f'{sorted(VALID_HALT_CLASSES)}, got {halt_class!r}'
                )
        elif halt_class is not None and (not isinstance(halt_class, str) or halt_class not in VALID_HALT_CLASSES):
            raise ValueError(f'{path}: units[{idx}] ({unit}) invalid halt_class {halt_class!r}')

        rows.append({
            'unit': unit,
            'owner_unit': owner_unit,
            'manager': manager,
            'class': unit_class,
            'timer': timer_val,
            'halt_class': halt_class,
        })
    return rows


def _service_name_for_row(row: dict[str, Any]) -> str:
    unit = row['unit']
    if unit.endswith('.service'):
        return unit
    timer = row.get('timer') or unit
    return timer[:-len('.timer')] + '.service' if timer.endswith('.timer') else unit


def _detect_timer_path_manager(timer_path: Path) -> str | None:
    """Extract an explicit manager declaration from a timer file's path or unit text, if any."""
    parts = timer_path.parts
    path_manager: str | None = None
    for i in range(len(parts) - 1):
        if parts[i] == 'systemd' and parts[i + 1] in ('system', 'user'):
            path_manager = parts[i + 1]
    text = timer_path.read_text(encoding='utf-8')
    header_match = _MANAGER_HEADER_RE.search(text)
    content_manager: str | None = header_match.group(1).lower() if header_match else None
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith('WantedBy='):
            targets = stripped.partition('=')[2].split()
            if 'multi-user.target' in targets:
                if content_manager and content_manager != 'system':
                    raise ValueError(f'{timer_path}: conflicting manager declarations ({content_manager} vs multi-user.target)')
                content_manager = 'system'
            elif 'default.target' in targets:
                if content_manager and content_manager != 'user':
                    raise ValueError(f'{timer_path}: conflicting manager declarations ({content_manager} vs default.target)')
                content_manager = 'user'
    if path_manager and content_manager and path_manager != content_manager:
        raise ValueError(f'{timer_path}: path implies manager={path_manager!r} but content implies {content_manager!r}')
    return content_manager or path_manager


# @beacon[
#   id=oc-tripwire@check_timer_registry_for_enable,
#   slice_labels=opc-tripwire,
#   kind=ast,
#   comment=Reusable X-12 enable-time / update-time gate for timer installers: loads the ONE unit registry fail-closed, refuses any undeclared timer or manager mismatch (against explicit manager or timer_path), and returns the authoritative registry row.,
# ]
def check_timer_registry_for_enable(
    timer_unit: str,
    *,
    manager: str | None = None,
    timer_path: str | Path | None = None,
    registry_path: str | Path | None = None,
) -> dict[str, Any]:
    """Verify timer_unit against the ONE declared unit registry before installing, updating, or enabling it."""
    if not isinstance(timer_unit, str) or not timer_unit.endswith('.timer') or not _UNIT_NAME_RE.fullmatch(timer_unit):
        raise ValueError(f'invalid_timer_unit: {timer_unit!r} must be a valid <name>.timer unit')
    if manager is not None and manager not in VALID_MANAGERS:
        raise ValueError(f'invalid_manager: {manager!r}; expected system or user')
    reg_path = resolve_registry_path(registry_path)
    rows = load_unit_registry(reg_path)
    match = next((r for r in rows if r.get('timer') == timer_unit or r.get('unit') == timer_unit), None)
    if match is None:
        raise ValueError(f'timer_not_in_registry: {timer_unit!r} is not declared in {reg_path}')
    if manager is not None and manager != match['manager']:
        raise ValueError(
            f'manager_mismatch: {timer_unit!r} declares manager={match["manager"]!r} in {reg_path}, '
            f'not {manager!r}'
        )
    if timer_path is not None:
        detected = _detect_timer_path_manager(Path(timer_path))
        if detected is not None and detected != match['manager']:
            raise ValueError(
                f'timer_path_manager_mismatch: {timer_unit!r} declares manager={match["manager"]!r} in '
                f'{reg_path}, but {timer_path} declares manager={detected!r}'
            )
    return dict(match)


# ----------------------------------------------------------------------------------------------- configuration

class Config:
    """The one tripwire configuration: sentinel folders, mode, user, repo, and (drill only) scoped process tree."""

    def __init__(self, path: str, data: dict):
        self.path = path
        self.mode = data.get('mode', 'observe')
        if self.mode not in MODES:
            raise ValueError(f'{path}: mode must be one of {", ".join(MODES)}, not {self.mode!r}')
        self.name = data.get('sentinel_name', SENTINEL_NAME)
        self.user = data.get('user', 'daniel347x')
        try:
            pw = pwd.getpwnam(self.user)
            self.uid, self.gid, self.home = pw.pw_uid, pw.pw_gid, pw.pw_dir
        except KeyError as err:
            raise ValueError(f'{path}: unknown user {self.user!r}') from err
        self.repo = data.get('repo', REPO_DEFAULT)
        self.folders = [os.path.normpath(f) for f in data.get('folders', [])]
        self.windows_folders = [os.path.normpath(f) for f in data.get('windows_folders', [])]
        self.windows_name = data.get('windows_sentinel_name', WINDOWS_SENTINEL_NAME)
        self.windows_dir = data.get('windows_dir', WINDOWS_DIR)
        self.windows_task = data.get('windows_task', 'oc-tripwire-e')
        raw_distro = data.get('distro')
        if self.windows_folders and (not isinstance(raw_distro, str) or not raw_distro.strip()):
            raise ValueError(f'{path}: windows_folders requires an explicit configured distro (no ambient env fallback)')
        self.distro = raw_distro.strip() if isinstance(raw_distro, str) and raw_distro.strip() else None
        self.trip_script = data.get('trip_script', os.path.join(INSTALL_DIR, 'oc_tripwire.py'))
        self.trip_as_root = bool(data.get('trip_as_root', True))
        self.state_dir = data.get('state_dir', DEFAULT_STATE_DIR)
        self.registry_path = data.get('registry_path')
        self.interrupt_turns = bool(data.get('interrupt_turns', True))
        self.claude_socket = data.get('claude_socket', f'/tmp/opencode/cc-{self.uid}/host.sock')
        self.opencode_base = data.get('opencode_base', 'http://127.0.0.1:4096').rstrip('/')
        self.opencode_service_json = data.get(
            'opencode_service_json',
            os.path.join(self.home, '.config/opencode/service.json'),
        )
        self.powershell = data.get('powershell', '/mnt/c/WINDOWS/System32/WindowsPowerShell/v1.0/powershell.exe')
        drill = data.get('drill', {})
        self.drill = bool(drill)
        self.scope_pid = int(drill['scope_pid']) if drill.get('scope_pid') else None
        self.drill_popup = bool(drill.get('popup', False))
        self.drill_password = drill.get('opencode_password')
        if self.drill and not self.scope_pid:
            raise ValueError('a drill config must name scope_pid: the drill never reaches outside its own tree')

    @property
    def halt_lock_path(self) -> str:
        return os.path.join(self.state_dir, 'halt.lock')

    @property
    def lock_path(self) -> str:
        return os.path.join(self.state_dir, 'tripwire.lock')

    @property
    def pipe_name(self) -> str:
        return f'oc-tripwire-e-{self.user}'

    def sentinel(self, folder: str) -> str:
        return os.path.join(folder, self.windows_name if folder in self.windows_folders else self.name)


def load_config(path: str | None = None) -> Config:
    cfg_path = path or DEFAULT_CONFIG
    with open(cfg_path, 'rb') as f:
        return Config(cfg_path, tomllib.load(f))


def set_mode_text(text: str, mode: str) -> str:
    """The config with its one top-level `mode = "…"` line replaced (comments and layout kept)."""
    if mode not in MODES:
        raise ValueError(f'mode must be one of {", ".join(MODES)}')
    new, n = re.subn(r'(?m)^mode\s*=\s*"[^"]*"', f'mode = "{mode}"', text, count=1)
    if not n:
        new = f'mode = "{mode}"\n' + text
    tomllib.loads(new)
    return new


def set_trip_script_text(text: str, trip_script: str) -> str:
    """The config with its top-level `trip_script` (the Windows watcher's WSL command) naming this installed commit."""
    line = f'trip_script = "{trip_script}"'
    new, n = re.subn(r'(?m)^trip_script\s*=\s*"[^"]*"\s*$', line, text, count=1)
    if not n:
        new, n = re.subn(r'(?m)^(mode\s*=\s*"[^"]*"\s*)$', lambda m: f'{m.group(1)}\n{line}', text, count=1)
    if not n:
        new = f'{line}\n{text}'
    tomllib.loads(new)
    return new


class Log:
    """One bounded log: one line per event, rotated once at LOG_MAX. Writes failure to stderr; never silent."""

    def __init__(self, state_dir: str):
        self.path = os.path.join(state_dir, 'tripwire.log')

    def __call__(self, line: str) -> None:
        try:
            if os.path.exists(self.path) and os.path.getsize(self.path) > LOG_MAX:
                os.replace(self.path, self.path + '.1')
            with open(self.path, 'a', encoding='utf-8') as f:
                f.write(f'{now_iso()} {line}\n')
        except OSError as err:
            sys.stderr.write(f'oc_tripwire log write failed ({self.path}): {err} | {line}\n')


# ----------------------------------------------------------------------------------------------- inotify

_libc = None
IN_MODIFY, IN_ATTRIB, IN_CLOSE_WRITE = 0x2, 0x4, 0x8
IN_MOVED_FROM, IN_MOVED_TO, IN_CREATE, IN_DELETE = 0x40, 0x80, 0x100, 0x200
IN_DELETE_SELF, IN_MOVE_SELF = 0x400, 0x800
IN_Q_OVERFLOW, IN_IGNORED, IN_ONLYDIR, IN_ISDIR = 0x4000, 0x8000, 0x01000000, 0x40000000
FOLDER_MASK = IN_DELETE | IN_MOVED_FROM | IN_DELETE_SELF | IN_MOVE_SELF | IN_CREATE | IN_MOVED_TO | IN_ONLYDIR
SENTINEL_MASK = IN_DELETE_SELF | IN_MOVE_SELF
PENDING_MASK = IN_CREATE | IN_MOVED_TO | IN_DELETE_SELF | IN_MOVE_SELF | IN_ONLYDIR
INBOX_MASK = IN_CLOSE_WRITE | IN_MOVED_TO | IN_ONLYDIR


def libc():
    global _libc
    if _libc is None:
        _libc = ctypes.CDLL(ctypes.util.find_library('c') or 'libc.so.6', use_errno=True)
    return _libc


class Inotify:
    """inotify through ctypes against libc: no module to install, nothing from $HOME."""

    def __init__(self):
        self.fd = libc().inotify_init1(os.O_CLOEXEC)
        if self.fd < 0:
            raise OSError(ctypes.get_errno(), 'inotify_init1')

    def add(self, path: str, mask: int) -> int:
        wd = libc().inotify_add_watch(self.fd, os.fsencode(path), ctypes.c_uint32(mask))
        if wd < 0:
            raise OSError(ctypes.get_errno(), f'inotify_add_watch {path}')
        return wd

    def rm(self, wd: int) -> None:
        libc().inotify_rm_watch(self.fd, wd)

    def close(self) -> None:
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1

    def read(self, timeout: float | None = None) -> list[tuple[int, int, str]]:
        ready, _, _ = select.select([self.fd], [], [], timeout)
        if not ready:
            return []
        buf = os.read(self.fd, 64 * 1024)
        events, off = [], 0
        while off + 16 <= len(buf):
            wd, mask, _cookie, length = struct.unpack_from('iIII', buf, off)
            name = buf[off + 16:off + 16 + length].rstrip(b'\0').decode('utf-8', 'surrogateescape')
            events.append((wd, mask, name))
            off += 16 + length
        return events


# ----------------------------------------------------------------------------------------------- Route (a) cgroup v2 per-scope freeze

def _parse_cgroup_frozen(text: str) -> int | None:
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] == 'frozen' and parts[1] in ('0', '1'):
            return int(parts[1])
    return None


def _wait_cgroup_event_poll(fd: int) -> None:
    """Block in kernel until cgroup.events raises POLLPRI/POLLERR (no timeout, no sleep)."""
    poller = select.poll()
    poller.register(fd, select.POLLPRI | select.POLLERR)
    poller.poll()


def _wait_cgroup_frozen(
    events_path: Path,
    want: int,
    *,
    wait_cgroup_event: Callable[[int], None] | None = None,
) -> str:
    """Wait via kernel cgroup.events until `frozen <want>` is reported."""
    wait_fn = _wait_cgroup_event_poll if wait_cgroup_event is None else wait_cgroup_event
    try:
        fd = os.open(os.fspath(events_path), os.O_RDONLY)
    except FileNotFoundError:
        return 'already_gone'
    except OSError as err:
        if err.errno in (errno.ENOENT, errno.ENODEV):
            return 'already_gone'
        return f'not known ({err})'
    try:
        while True:
            os.lseek(fd, 0, os.SEEK_SET)
            raw = os.read(fd, 4096).decode('utf-8', 'replace')
            val = _parse_cgroup_frozen(raw)
            if val == want:
                return 'frozen' if want == 1 else 'frozen 0'
            wait_fn(fd)
    except FileNotFoundError:
        return 'already_gone'
    except OSError as err:
        if err.errno in (errno.ENOENT, errno.ENODEV):
            return 'already_gone'
        return f'not known ({err})'
    finally:
        os.close(fd)


def _read_scope_pids(scope_dir: Path) -> tuple[list[int], str | None]:
    try:
        raw = (scope_dir / 'cgroup.procs').read_text(encoding='utf-8')
    except FileNotFoundError:
        return [], 'already_gone'
    except OSError as err:
        if err.errno in (errno.ENOENT, errno.ENODEV):
            return [], 'already_gone'
        return [], f'not known ({err})'
    pids = [int(tok) for tok in raw.split() if tok.isdigit()]
    return pids, None


# @beacon[
#   id=oc-tripwire@freeze_scopes,
#   slice_labels=opc-tripwire,
#   kind=ast,
#   comment=Route (a) per-scope cgroup v2 freeze: enumerates ONLY existing engine-room-tools-*.slice/oc-mem-*.scope leaves (never freezing parent engine-room-tools.slice or reading top-level cgroup.procs), writes '1' to each scope's cgroup.freeze, and waits on cgroup.events until frozen 1.,
# ]
def freeze_scopes(
    *,
    cgroup_root: str | Path = '/sys/fs/cgroup',
    already: dict[str, dict[str, Any]] | None = None,
    on_freeze_write: Callable[[Path, str], None] | None = None,
    wait_cgroup_event: Callable[[int], None] | None = None,
) -> dict[str, Any]:
    """Freeze every existing leaf oc-mem-*.scope without touching parent engine-room-tools.slice."""
    held = {k: dict(v) for k, v in (already or {}).items()}
    newly_frozen: list[dict[str, Any]] = []
    errors: list[str] = []
    tools_dir = Path(cgroup_root) / TOOLS_SLICE_REL
    try:
        session_slices = sorted(
            (p for p in tools_dir.iterdir()
             if p.is_dir() and fnmatch.fnmatchcase(p.name, 'engine-room-tools-*.slice')),
            key=lambda p: p.name,
        )
    except FileNotFoundError:
        return {'status': 'done', 'scopes': list(held.values()), 'newly_frozen': [], 'errors': []}
    except OSError as err:
        msg = f'not known ({err})'
        return {'status': 'not known', 'scopes': list(held.values()), 'newly_frozen': [], 'errors': [msg]}

    for sdir in session_slices:
        try:
            scopes = sorted(
                (p for p in sdir.iterdir()
                 if p.is_dir() and fnmatch.fnmatchcase(p.name, 'oc-mem-*.scope')),
                key=lambda p: p.name,
            )
        except FileNotFoundError:
            continue
        except OSError as err:
            errors.append(f'{sdir}: not known ({err})')
            continue

        for scope_dir in scopes:
            key = str(scope_dir)
            if key in held and held[key].get('status') == 'frozen':
                continue
            pids, pid_err = _read_scope_pids(scope_dir)
            if pid_err == 'already_gone':
                entry = {'scope': key, 'name': scope_dir.name, 'pids': [], 'status': 'already_gone'}
                held[key] = entry
                newly_frozen.append(entry)
                continue
            if pid_err is not None:
                entry = {'scope': key, 'name': scope_dir.name, 'pids': [], 'status': pid_err}
                held[key] = entry
                newly_frozen.append(entry)
                errors.append(f'{scope_dir.name}: {pid_err}')
                continue

            freeze_file = scope_dir / 'cgroup.freeze'
            try:
                freeze_file.write_text('1\n', encoding='utf-8')
                if on_freeze_write is not None:
                    on_freeze_write(scope_dir, '1')
            except FileNotFoundError:
                entry = {'scope': key, 'name': scope_dir.name, 'pids': pids, 'status': 'already_gone'}
                held[key] = entry
                newly_frozen.append(entry)
                continue
            except OSError as err:
                status = 'already_gone' if err.errno in (errno.ENOENT, errno.ENODEV) else f'not known ({err})'
                entry = {'scope': key, 'name': scope_dir.name, 'pids': pids, 'status': status}
                held[key] = entry
                newly_frozen.append(entry)
                if status != 'already_gone':
                    errors.append(f'{scope_dir.name}: {status}')
                continue

            ev_status = _wait_cgroup_frozen(scope_dir / 'cgroup.events', 1, wait_cgroup_event=wait_cgroup_event)
            entry = {'scope': key, 'name': scope_dir.name, 'pids': pids, 'status': ev_status}
            held[key] = entry
            newly_frozen.append(entry)
            if ev_status not in ('frozen', 'already_gone'):
                errors.append(f'{scope_dir.name}: {ev_status}')

    return {
        'status': 'done' if not errors else 'not known',
        'scopes': list(held.values()),
        'newly_frozen': newly_frozen,
        'errors': errors,
    }


def thaw_scopes(
    frozen_scopes: list[dict[str, Any]],
    *,
    cgroup_root: str | Path = '/sys/fs/cgroup',
    on_freeze_write: Callable[[Path, str], None] | None = None,
    wait_cgroup_event: Callable[[int], None] | None = None,
) -> dict[str, Any]:
    """Thaw every recorded frozen leaf oc-mem-*.scope by writing '0' to its cgroup.freeze until frozen 0."""
    _ = cgroup_root
    results: list[dict[str, Any]] = []
    all_ok = True
    seen: set[str] = set()
    for item in frozen_scopes:
        scope_str = item.get('scope')
        if not scope_str or scope_str in seen:
            continue
        seen.add(scope_str)
        prior = item.get('status')
        if prior == 'already_gone':
            results.append({'scope': scope_str, 'name': item.get('name') or os.path.basename(scope_str), 'status': 'already_gone'})
            continue
        scope_dir = Path(scope_str)
        freeze_file = scope_dir / 'cgroup.freeze'
        try:
            freeze_file.write_text('0\n', encoding='utf-8')
            if on_freeze_write is not None:
                on_freeze_write(scope_dir, '0')
        except FileNotFoundError:
            results.append({'scope': scope_str, 'name': scope_dir.name, 'status': 'already_gone'})
            continue
        except OSError as err:
            if err.errno in (errno.ENOENT, errno.ENODEV):
                results.append({'scope': scope_str, 'name': scope_dir.name, 'status': 'already_gone'})
            else:
                all_ok = False
                results.append({'scope': scope_str, 'name': scope_dir.name, 'status': f'not known ({err})'})
            continue
        ev_status = _wait_cgroup_frozen(scope_dir / 'cgroup.events', 0, wait_cgroup_event=wait_cgroup_event)
        if ev_status not in ('frozen 0', 'already_gone'):
            all_ok = False
        results.append({'scope': scope_str, 'name': scope_dir.name, 'status': ev_status})
    return {'done': all_ok, 'status': 'done' if all_ok else 'not known', 'scopes': results}


# ----------------------------------------------------------------------------------------------- pidfd + (b) zone stop

def pidfd_send_signal(fd: int, sig: int) -> None:
    """Send signal via Python 3.12's native signal.pidfd_send_signal (zero os.kill or libc.syscall fallback)."""
    signal.pidfd_send_signal(fd, sig)


def read_fdinfo_pid(fd: int, *, proc_root: Path = Path('/proc')) -> int | None:
    """Read Pid: from /proc/self/fdinfo/<fd>; returns int > 0 if live, 0 or None otherwise."""
    text = (proc_root / 'self' / 'fdinfo' / str(fd)).read_text(encoding='utf-8')
    for line in text.splitlines():
        if line.startswith('Pid:'):
            raw = line[len('Pid:'):].strip()
            try:
                val = int(raw)
            except ValueError:
                return None
            return val if val > 0 else None
    return None


def _read_proc_status(pid: int, *, proc_root: Path) -> dict[str, int]:
    text = (proc_root / str(pid) / 'status').read_text(encoding='utf-8', errors='replace')
    uid: int | None = None
    ppid: int | None = None
    for line in text.splitlines():
        if line.startswith('Uid:'):
            parts = line[4:].split()
            if parts:
                uid = int(parts[0])
        elif line.startswith('PPid:'):
            parts = line[5:].split()
            if parts:
                ppid = int(parts[0])
    if uid is None or ppid is None:
        raise ValueError(f'/proc/{pid}/status missing Uid or PPid')
    return {'uid': uid, 'ppid': ppid}


def _read_proc_cgroup(pid: int, *, proc_root: Path) -> str:
    text = (proc_root / str(pid) / 'cgroup').read_text(encoding='utf-8', errors='replace')
    for line in text.splitlines():
        if line.startswith('0::'):
            return line[3:].strip()
    raise ValueError(f'/proc/{pid}/cgroup missing 0:: cgroup v2 line')


def in_zone(path: str, zone: list[str]) -> bool:
    clean = path[:-len(' (deleted)')] if path.endswith(' (deleted)') else path
    norm = os.path.normpath(clean)
    return any(norm == os.path.normpath(z) or norm.startswith(os.path.normpath(z).rstrip('/') + '/') for z in zone)


def _check_zone_match(pid: int, zone: list[str], *, proc_root: Path) -> tuple[str | None, str | None]:
    """Check whether pid's cwd or any open directory descriptor resolves inside zone.

    Returns (matched_path, unknown_reason). Never swallows non-ENOENT OSErrors.
    """
    if not zone:
        return None, None
    cwd_err: str | None = None
    try:
        cwd = os.readlink(proc_root / str(pid) / 'cwd')
        if cwd.startswith('/') and in_zone(cwd, zone):
            return cwd, None
    except FileNotFoundError:
        return None, 'gone'
    except OSError as err:
        cwd_err = f'cwd unreadable: {err}'

    fd_dir = proc_root / str(pid) / 'fd'
    try:
        fd_entries = os.listdir(fd_dir)
    except FileNotFoundError:
        return None, 'gone'
    except OSError as err:
        reason = f'{cwd_err}; fd unreadable: {err}' if cwd_err else f'fd unreadable: {err}'
        return None, reason

    for fd_name in fd_entries:
        try:
            target = os.readlink(fd_dir / fd_name)
        except FileNotFoundError:
            continue
        except OSError:
            continue
        clean = target[:-len(' (deleted)')] if target.endswith(' (deleted)') else target
        if clean.startswith('/') and in_zone(clean, zone) and os.path.isdir(clean):
            return target, None

    if cwd_err is not None:
        return None, cwd_err
    return None, None


def _is_descendant_of_scope(pid: int, ppid: int, scope_pid: int, *, proc_root: Path) -> bool:
    """Drill-only helper: confirm pid lies strictly beneath scope_pid."""
    cur = ppid
    seen: set[int] = {pid}
    while cur > 1 and cur not in seen:
        if cur == scope_pid:
            return True
        seen.add(cur)
        try:
            cur = _read_proc_status(cur, proc_root=proc_root)['ppid']
        except (OSError, ValueError):
            return False
    return False


# ----------------------------------------------------------------------------------------------- run as the user

def user_env(cfg: Config, *, extra_env: dict[str, str] | None = None) -> dict[str, str]:
    """Minimal user environment; reads ONLY /run/WSL/1_interop (zero ambient env fallback or glob)."""
    env = {
        'HOME': cfg.home,
        'USER': cfg.user,
        'LOGNAME': cfg.user,
        'LANG': 'C.UTF-8',
        'PATH': '/usr/local/bin:/usr/bin:/bin',
        'XDG_RUNTIME_DIR': f'/run/user/{cfg.uid}',
        'DBUS_SESSION_BUS_ADDRESS': f'unix:path=/run/user/{cfg.uid}/bus',
        'PYTHONDONTWRITEBYTECODE': '1',
    }
    if os.path.exists(WSL_INIT_INTEROP):
        env['WSL_INTEROP'] = WSL_INIT_INTEROP
    if extra_env:
        env.update(extra_env)
    return env


def run_as_user(
    cfg: Config,
    argv: list[str],
    *,
    cwd: str = '/',
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess:
    """Run as cfg.uid directly via subprocess user/group (zero PAM/su/runuser so cgroup stays oc-tripwire.service)."""
    kw: dict[str, Any] = {}
    if os.getuid() == 0 and cfg.uid != 0:
        kw = {'user': cfg.uid, 'group': cfg.gid, 'extra_groups': os.getgrouplist(cfg.user, cfg.gid)}
    return subprocess.run(argv, env=user_env(cfg, extra_env=extra_env), cwd=cwd, capture_output=True, text=True, **kw)


def read_opencode_password(cfg: Config) -> str:
    """Read OpenCode Basic auth password strictly; raises OSError/ValueError if missing or invalid (no swallow)."""
    if cfg.drill_password is not None:
        return cfg.drill_password
    data = read_json_strict(cfg.opencode_service_json)
    if not isinstance(data, dict) or not isinstance(data.get('password'), str) or not data['password']:
        raise ValueError(f'{cfg.opencode_service_json}: missing non-empty password')
    return data['password']


def read_host_peer_pid(socket_path: str) -> dict[str, int]:
    """Connect to the Claude host socket and read peer PID/UID/GID via kernel SO_PEERCRED."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.connect(socket_path)
        creds = s.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        peer_pid, peer_uid, peer_gid = struct.unpack('3i', creds)
    if peer_pid <= 0:
        raise RuntimeError(f'SO_PEERCRED returned invalid pid {peer_pid}')
    return {'pid': peer_pid, 'uid': peer_uid, 'gid': peer_gid}


def query_host_peer_pid(
    cfg: Config,
    *,
    run_user_fn: Callable[..., subprocess.CompletedProcess] | None = None,
) -> tuple[int | None, str | None]:
    """Connect-first SO_PEERCRED read of Claude host PID as cfg.uid (inside oc-tripwire.service cgroup)."""
    if run_user_fn is None and (os.getuid() != 0 or cfg.uid == 0):
        try:
            info = read_host_peer_pid(cfg.claude_socket)
            return info['pid'], None
        except (OSError, RuntimeError, ValueError) as err:
            return None, str(err)
    runner = run_as_user if run_user_fn is None else run_user_fn
    try:
        r = runner(cfg, [sys.executable, '-I', os.path.abspath(__file__), '_host-peer-pid', '--socket', cfg.claude_socket])
    except (OSError, subprocess.SubprocessError) as err:
        return None, str(err)
    if r.returncode != 0:
        msg = crop((r.stderr or r.stdout).strip(), 300) or f'exit {r.returncode}'
        return None, msg
    try:
        payload = json.loads(r.stdout)
        pid = payload.get('pid')
        if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
            return None, f'invalid host peer pid payload: {payload!r}'
        return pid, None
    except ValueError as err:
        return None, f'invalid JSON from _host-peer-pid: {err}'


def read_opencode_server_pid(cfg: Config) -> tuple[int | None, str | None]:
    """Read OpenCode server's own PID strictly from GET /api/info (no timeout, no swallow)."""
    try:
        password = read_opencode_password(cfg)
        auth = 'Basic ' + base64.b64encode(f'opencode:{password}'.encode()).decode()
        rq = urllib.request.Request(
            cfg.opencode_base + '/api/info',
            method='GET',
            headers={'Authorization': auth, 'Accept': 'application/json'},
        )
        with urllib.request.urlopen(rq) as resp:
            info = json.loads(resp.read().decode('utf-8'))
        if not isinstance(info, dict):
            return None, f'/api/info returned non-object payload: {info!r}'
        pid = info.get('pid')
        if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
            return None, f'/api/info returned invalid pid: {pid!r}'
        return pid, None
    except (OSError, urllib.error.URLError, ValueError) as err:
        return None, str(err)


# ----------------------------------------------------------------------------------------------- systemd helpers & timers

def systemctl(
    cfg: Config,
    scope: str,
    *args: str,
    run_systemctl: Callable[..., subprocess.CompletedProcess] | None = None,
) -> subprocess.CompletedProcess:
    if run_systemctl is not None:
        return run_systemctl(cfg, scope, *args)
    if scope == 'user':
        if os.getuid() == 0 and cfg.uid != 0:
            return run_as_user(cfg, ['systemctl', '--user', *args])
        return subprocess.run(['systemctl', '--user', *args], capture_output=True, text=True)
    return subprocess.run(['systemctl', *args], capture_output=True, text=True)


def query_unit_state(
    cfg: Config,
    manager: str,
    unit: str,
    *,
    run_systemctl: Callable[..., subprocess.CompletedProcess] | None = None,
) -> dict[str, str]:
    """Query systemd LoadState and ActiveState strictly via `systemctl show`; never coerces not-found to inactive."""
    try:
        r = systemctl(cfg, manager, 'show', '-p', 'LoadState,ActiveState', '--value', unit, run_systemctl=run_systemctl)
    except (OSError, subprocess.SubprocessError) as err:
        return {'status': 'not known', 'reason': str(err)}
    if r.returncode != 0:
        err = crop((r.stderr or r.stdout).strip(), 200) or f'exit {r.returncode}'
        return {'status': 'not known', 'reason': err}
    lines = [ln.strip() for ln in r.stdout.splitlines() if ln.strip() != '']
    if len(lines) < 2:
        return {'status': 'not known', 'reason': f'unexpected systemctl show output: {r.stdout!r}'}
    load_state, active_state = lines[0], lines[1]
    if load_state == 'not-found':
        return {'status': 'not-found', 'load_state': 'not-found', 'active_state': active_state}
    return {'status': 'ok', 'load_state': load_state, 'active_state': active_state}


def _collect_spared_unit_cgroups(
    cfg: Config,
    *,
    registry_path: str | Path | None = None,
    run_systemctl: Callable[..., subprocess.CompletedProcess] | None = None,
) -> tuple[set[str], list[str]]:
    """Read ControlGroup from systemd for listed Engine Room units + every declared registry unit (pause & run, both managers)."""
    targets: list[tuple[str, str]] = [('system', u) for u in ENGINE_ROOM_SYSTEM_UNITS]
    errors: list[str] = []
    try:
        rows = load_unit_registry(registry_path or cfg.registry_path)
        for row in rows:
            mgr = row['manager']
            targets.append((mgr, row['unit']))
            svc = _service_name_for_row(row)
            if svc != row['unit']:
                targets.append((mgr, svc))
    except (OSError, ValueError, tomllib.TOMLDecodeError) as err:
        errors.append(f'registry_unreadable: {err}')

    seen: set[tuple[str, str]] = set()
    cgroups: set[str] = set()
    for mgr, unit in targets:
        if (mgr, unit) in seen:
            continue
        seen.add((mgr, unit))
        try:
            r = systemctl(cfg, mgr, 'show', '-p', 'ControlGroup', '--value', unit, run_systemctl=run_systemctl)
        except (OSError, subprocess.SubprocessError) as err:
            errors.append(f'{mgr}:{unit}: {err}')
            continue
        if r.returncode != 0:
            errors.append(f'{mgr}:{unit}: {crop((r.stderr or r.stdout).strip(), 160) or f"exit {r.returncode}"}')
            continue
        cg = r.stdout.strip()
        if cg and cg != '/':
            cgroups.add(cg.rstrip('/'))
    return cgroups, errors


def stop_zone(
    cfg: Config,
    zone: list[str],
    *,
    own_pids: set[int] | None = None,
    registry_path: str | Path | None = None,
    proc_root: str | Path = '/proc',
    boot_id_path: str | Path = Path('/proc/sys/kernel/random/boot_id'),
    run_systemctl: Callable[..., subprocess.CompletedProcess] | None = None,
    host_peer_fn: Callable[[Config], tuple[int | None, str | None]] | None = None,
    opencode_pid_fn: Callable[[Config], tuple[int | None, str | None]] | None = None,
    pidfd_open_fn: Callable[[int], int] = os.pidfd_open,
    pidfd_send_signal_fn: Callable[[int, int], None] = pidfd_send_signal,
    close_fd_fn: Callable[[int], None] = os.close,
    read_fdinfo_pid_fn: Callable[..., int | None] = read_fdinfo_pid,
    on_plan: Callable[[dict[str, Any]], None] | None = None,
    on_update: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Rule (b): stop user processes working in zone outside tools slice, binding pidfd BEFORE any /proc read."""
    proc_path = Path(proc_root)
    boot_path = Path(boot_id_path)
    own = set(own_pids) if own_pids is not None else {os.getpid()}

    # Connect-first SO_PEERCRED on Claude host socket; failure skips (b) whole!
    host_pid, host_err = (query_host_peer_pid(cfg) if host_peer_fn is None else host_peer_fn(cfg))
    if host_pid is None:
        return {
            'status': 'not known',
            'skipped': True,
            'reason': f'native roots could not be told apart ({host_err or "unknown error"})',
            'host_error': host_err or 'unknown error',
            'host_pid': None,
            'opencode_server_pid': None,
            'opencode_server_pid_status': 'skipped',
            'witnesses': [],
            'unknown': [],
        }

    oc_pid, oc_err = (read_opencode_server_pid(cfg) if opencode_pid_fn is None else opencode_pid_fn(cfg))
    oc_pid_status = 'ok' if oc_pid is not None else f'not known ({oc_err})'

    spared_cgroups, cgroup_errors = _collect_spared_unit_cgroups(
        cfg,
        registry_path=registry_path,
        run_systemctl=run_systemctl,
    )

    witnesses: list[dict[str, Any]] = []
    unknown: list[dict[str, Any]] = []

    try:
        pid_entries = sorted(int(e) for e in os.listdir(proc_path) if e.isdigit())
    except OSError as err:
        return {
            'status': 'not known',
            'skipped': False,
            'reason': f'cannot list {proc_path}: {err}',
            'host_pid': host_pid,
            'opencode_server_pid': oc_pid,
            'opencode_server_pid_status': oc_pid_status,
            'cgroup_errors': cgroup_errors,
            'witnesses': [],
            'unknown': [],
        }

    for pid in pid_entries:
        if pid <= 0:
            continue
        # STRICT ORDER: os.pidfd_open(pid) FIRST before ANY /proc/<pid> read!
        try:
            fd = pidfd_open_fn(pid)
        except ProcessLookupError:
            continue
        except FileNotFoundError:
            continue
        except OSError as err:
            if err.errno == errno.ESRCH:
                continue
            unknown.append({'pid': pid, 'status': f'not known (pidfd_open: {err})'})
            continue

        try:
            try:
                fd_pid_1 = read_fdinfo_pid_fn(fd, proc_root=proc_path)
            except OSError as err:
                unknown.append({'pid': pid, 'status': f'not known (fdinfo: {err})'})
                continue
            if fd_pid_1 != pid:
                continue

            try:
                st = _read_proc_status(pid, proc_root=proc_path)
            except FileNotFoundError:
                continue
            except (OSError, ValueError) as err:
                unknown.append({'pid': pid, 'status': f'not known (status: {err})'})
                continue

            if st['uid'] != cfg.uid:
                continue
            if pid in own:
                continue
            if pid == host_pid or st['ppid'] == host_pid:
                continue
            if oc_pid is not None and pid == oc_pid:
                continue
            if cfg.scope_pid is not None and not _is_descendant_of_scope(pid, st['ppid'], cfg.scope_pid, proc_root=proc_path):
                continue

            try:
                cg = _read_proc_cgroup(pid, proc_root=proc_path)
            except FileNotFoundError:
                continue
            except (OSError, ValueError) as err:
                unknown.append({'pid': pid, 'status': f'not known (cgroup: {err})'})
                continue

            if cg == TOOLS_SLICE_CGROUP or cg.startswith(TOOLS_SLICE_CGROUP + '/'):
                continue
            if any(cg == ucg or cg.startswith(ucg + '/') for ucg in spared_cgroups):
                continue

            matched_path, z_err = _check_zone_match(pid, zone, proc_root=proc_path)
            if z_err == 'gone':
                continue
            if z_err is not None:
                unknown.append({'pid': pid, 'status': f'not known ({z_err})'})
                continue
            if matched_path is None:
                continue

            witness = capture_witness(pid, proc=proc_path, boot_id_path=boot_path)
            if witness is None:
                unknown.append({'pid': pid, 'matched_path': matched_path, 'status': 'not known (witness unreadable)'})
                continue
            liveness = read_process(
                witness['pid'],
                witness['pid_start'],
                witness['boot_id'],
                proc=proc_path,
                boot_id_path=boot_path,
            )
            if liveness == 'gone':
                continue
            if liveness != 'alive':
                unknown.append({'pid': pid, 'matched_path': matched_path, 'status': 'not known (process state not known)'})
                continue

            try:
                fd_pid_2 = read_fdinfo_pid_fn(fd, proc_root=proc_path)
            except OSError as err:
                unknown.append({'pid': pid, 'matched_path': matched_path, 'status': f'not known (fdinfo recheck: {err})'})
                continue
            if fd_pid_2 != pid:
                continue

            entry: dict[str, Any] = {
                'pid': witness['pid'],
                'pid_start': witness['pid_start'],
                'boot_id': witness['boot_id'],
                'matched_path': matched_path,
                'status': 'planned',
                'planned_at': now_iso(),
            }
            witnesses.append(entry)
            if on_plan is not None:
                on_plan(entry)
            try:
                pidfd_send_signal_fn(fd, signal.SIGSTOP)
            except ProcessLookupError:
                entry['status'] = 'gone'
            except OSError as err:
                entry['status'] = 'gone' if err.errno == errno.ESRCH else f'not known (SIGSTOP: {err})'
            else:
                entry['status'] = 'stopped'
                entry['stopped_at'] = now_iso()
            if on_update is not None:
                on_update(entry)
        finally:
            close_fd_fn(fd)

    has_issue = bool(unknown) or any(w['status'].startswith('not known') for w in witnesses)
    return {
        'status': 'not known' if has_issue else 'done',
        'skipped': False,
        'host_pid': host_pid,
        'opencode_server_pid': oc_pid,
        'opencode_server_pid_status': oc_pid_status,
        'cgroup_errors': cgroup_errors,
        'witnesses': witnesses,
        'unknown': unknown,
    }


# ----------------------------------------------------------------------------------------------- interrupts

def host_call(socket_path: str, method: str, **params: Any) -> Any:
    """One framed 8-byte-length + JSON request/reply over AF_UNIX (zero retry loop, zero sleep, zero timeout)."""
    data = json.dumps({'method': method, 'params': params}).encode('utf-8')
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.connect(socket_path)
        s.sendall(struct.pack('!Q', len(data)) + data)

        def exact(n: int) -> bytes:
            buf = bytearray()
            while len(buf) < n:
                chunk = s.recv(min(65536, n - len(buf)))
                if not chunk:
                    raise ConnectionError('host closed the connection')
                buf.extend(chunk)
            return bytes(buf)

        reply = json.loads(exact(struct.unpack('!Q', exact(8))[0]).decode('utf-8'))
    if reply.get('ok'):
        return reply.get('result')
    err = reply.get('error')
    msg = reply.get('message') or (err.get('message') if isinstance(err, dict) else '')
    code = (err.get('code') if isinstance(err, dict) else err) or 'host_error'
    raise RuntimeError(f'{code}: {msg}')


def claude_interrupt_all(socket_path: str, reason: str) -> dict[str, Any]:
    """Call Claude host's interrupt_all(reason) once (attested via SO_PEERPIDFD job:oc-tripwire)."""
    res = host_call(socket_path, 'interrupt_all', reason=reason)
    if not isinstance(res, dict):
        raise RuntimeError(f'unexpected interrupt_all reply: {res!r}')
    return {
        'ok': bool(res.get('ok', False)),
        'interrupted': list(res.get('interrupted') or []),
        'errors': list(res.get('errors') or []),
    }


# @beacon[
#   id=oc-tripwire@interrupt_turns,
#   slice_labels=opc-tripwire,
#   kind=ast,
#   comment=Interrupts active Claude turns (one host.interrupt_all call as cfg.uid inside oc-tripwire.service cgroup; zero retry loop), OpenCode active turns (GET /api/session/active + POST /interrupt), and records Neon honestly as not_available pending Unit 3 X-7.,
# ]
def interrupt_turns(
    cfg: Config,
    incident_id: str,
    *,
    run_user_fn: Callable[..., subprocess.CompletedProcess] | None = None,
) -> dict[str, Any]:
    reason = f'sentinel tripwire halt {incident_id}'
    out: dict[str, Any] = {
        'claude': None,
        'opencode': None,
        'neon': {
            'status': 'not_available',
            'interrupted': [],
            'note': 'pending Unit 3 X-7 Neon interrupt verb',
        },
    }
    try:
        if run_user_fn is None and (os.getuid() != 0 or cfg.uid == 0):
            cl = claude_interrupt_all(cfg.claude_socket, reason)
            out['claude'] = {'status': 'done' if cl['ok'] else 'not known', **cl}
        else:
            runner = run_as_user if run_user_fn is None else run_user_fn
            r = runner(
                cfg,
                [sys.executable, '-I', os.path.abspath(__file__), '_claude-interrupt',
                 '--socket', cfg.claude_socket, '--reason', reason],
            )
            if r.returncode == 0 and r.stdout.strip():
                cl = json.loads(r.stdout)
                out['claude'] = {
                    'status': 'done' if cl.get('ok') else 'not known',
                    'ok': bool(cl.get('ok', False)),
                    'interrupted': list(cl.get('interrupted') or []),
                    'errors': list(cl.get('errors') or []),
                }
            else:
                err_txt = crop((r.stderr or r.stdout).strip(), 300) or f'exit {r.returncode}'
                out['claude'] = {'status': 'not known', 'ok': False, 'interrupted': [], 'errors': [{'error': err_txt}], 'error': err_txt}
    except Exception as error:  # noqa: BLE001 — record failure honestly without retry
        err_txt = crop(f'{type(error).__name__}: {error}', 300)
        out['claude'] = {'status': 'not known', 'ok': False, 'interrupted': [], 'errors': [{'error': err_txt}], 'error': err_txt}

    try:
        password = read_opencode_password(cfg)
    except (OSError, ValueError) as error:
        out['opencode'] = {
            'status': 'not known',
            'interrupted': [],
            'errors': [],
            'error': f'OpenCode service.json unreadable: {error}',
        }
        return out

    auth = 'Basic ' + base64.b64encode(f'opencode:{password}'.encode()).decode()

    def req(method: str, path: str) -> tuple[int, Any]:
        rq = urllib.request.Request(
            cfg.opencode_base + path,
            method=method,
            headers={'Authorization': auth, 'Accept': 'application/json'},
        )
        with urllib.request.urlopen(rq) as resp:
            body = resp.read()
            return resp.status, (json.loads(body) if body else None)

    try:
        _, active = req('GET', '/api/session/active')
        active = active.get('data', active) if isinstance(active, dict) else {}
        interrupted_ids: list[str] = []
        oc_errors: list[dict[str, Any]] = []
        for sid in sorted(active if isinstance(active, dict) else []):
            try:
                req('POST', f'/api/session/{sid}/interrupt')
                interrupted_ids.append(sid)
            except (urllib.error.URLError, OSError, ValueError) as error:
                oc_errors.append({'session': sid, 'error': crop(str(error), 200)})
        out['opencode'] = {
            'status': 'done' if not oc_errors else 'not known',
            'interrupted': interrupted_ids,
            'errors': oc_errors,
        }
    except (urllib.error.URLError, OSError, ValueError) as error:
        out['opencode'] = {
            'status': 'not known',
            'interrupted': [],
            'errors': [],
            'error': crop(f'{type(error).__name__}: {error}', 300),
        }
    return out


# ----------------------------------------------------------------------------------------------- timers (ONE registry, X-12)

# @beacon[
#   id=oc-tripwire@pause_timers,
#   slice_labels=opc-tripwire,
#   kind=ast,
#   comment=Reads ONLY the pinned ONE unit registry (config/field_ownership.toml, X-12; zero DEFAULT_TIMERS, zero MAIL_UNITS, zero runtime list-unit-files scan), queries LoadState+ActiveState via systemctl show (recording LoadState=not-found by name, never inactive), stops halt_class=='pause' .timers and freezes running matching .services across both system and user managers plus transient ordinary oc-pass-[0-9]* units (sparing oc-pass-recovery-*).,
# ]
def pause_timers(
    cfg: Config,
    *,
    dry_run: bool = False,
    registry_path: str | Path | None = None,
    run_systemctl: Callable[..., subprocess.CompletedProcess] | None = None,
    on_plan: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    reg_path = resolve_registry_path(registry_path or cfg.registry_path)
    out: dict[str, Any] = {
        'status': 'pending',
        'registry_path': str(reg_path),
        'planned_timers': [],
        'planned_services': [],
        'planned_pass_units': [],
        'stopped': [],
        'frozen': [],
        'pass_units_frozen': [],
        'unit_states': {},
        'not_found': [],
        'errors': [],
    }
    try:
        rows = load_unit_registry(reg_path)
    except (OSError, ValueError, tomllib.TOMLDecodeError) as err:
        reason = f'registry_unreadable: {err}'
        out['status'] = 'not known'
        out['reason'] = reason
        out['errors'].append(reason)
        return out

    pause_rows = [r for r in rows if r.get('halt_class') == 'pause' and r.get('timer')]
    for row in pause_rows:
        mgr = row['manager']
        timer_u = row['timer']
        svc_u = _service_name_for_row(row)

        t_state = query_unit_state(cfg, mgr, timer_u, run_systemctl=run_systemctl)
        out['unit_states'][f'{mgr}:{timer_u}'] = t_state
        if t_state['status'] == 'not-found':
            out['not_found'].append({'unit': timer_u, 'manager': mgr, 'load_state': 'not-found'})
        elif t_state['status'] == 'not known':
            out['errors'].append(f"{mgr}:{timer_u}: not known ({t_state.get('reason')})")
        elif t_state.get('active_state') in ('active', 'activating', 'reloading'):
            out['planned_timers'].append({'unit': timer_u, 'manager': mgr})

        s_state = query_unit_state(cfg, mgr, svc_u, run_systemctl=run_systemctl)
        out['unit_states'][f'{mgr}:{svc_u}'] = s_state
        if s_state['status'] == 'not-found':
            out['not_found'].append({'unit': svc_u, 'manager': mgr, 'load_state': 'not-found'})
        elif s_state['status'] == 'not known':
            out['errors'].append(f"{mgr}:{svc_u}: not known ({s_state.get('reason')})")
        elif s_state.get('active_state') in ('active', 'activating', 'reloading'):
            out['planned_services'].append({'unit': svc_u, 'manager': mgr})

    # Transient ordinary oc-pass-[0-9]* user units (explicitly sparing oc-pass-recovery-*, X-13)
    try:
        r_pass = systemctl(
            cfg,
            'user',
            'list-units',
            '--type=service',
            '--plain',
            '--no-legend',
            '--no-pager',
            'oc-pass-*',
            run_systemctl=run_systemctl,
        )
        if r_pass.returncode != 0:
            err = crop((r_pass.stderr or r_pass.stdout).strip(), 200) or f'exit {r_pass.returncode}'
            out['errors'].append(f'user list-units oc-pass-*: not known ({err})')
        else:
            for line in r_pass.stdout.splitlines():
                parts = line.split()
                if len(parts) < 3:
                    continue
                unit_name, _load, active_st = parts[0], parts[1], parts[2]
                if _ORDINARY_PASS_UNIT_RE.fullmatch(unit_name) and active_st in ('active', 'activating', 'reloading'):
                    out['planned_pass_units'].append({'unit': unit_name, 'manager': 'user'})
    except (OSError, subprocess.SubprocessError) as err:
        out['errors'].append(f'user list-units oc-pass-*: not known ({err})')

    if on_plan is not None:
        on_plan(out)

    if dry_run:
        out['dry_run'] = True
        out['status'] = 'done' if not out['errors'] else 'not known'
        return out

    for item in out['planned_timers']:
        mgr, unit = item['manager'], item['unit']
        try:
            r = systemctl(cfg, mgr, 'stop', unit, run_systemctl=run_systemctl)
            if r.returncode == 0:
                out['stopped'].append({'unit': unit, 'manager': mgr, 'status': 'stopped'})
            else:
                err = crop((r.stderr or r.stdout).strip(), 200) or f'exit {r.returncode}'
                out['stopped'].append({'unit': unit, 'manager': mgr, 'status': f'not known ({err})'})
                out['errors'].append(f'stop {mgr}:{unit}: {err}')
        except (OSError, subprocess.SubprocessError) as err:
            out['stopped'].append({'unit': unit, 'manager': mgr, 'status': f'not known ({err})'})
            out['errors'].append(f'stop {mgr}:{unit}: {err}')

    for item in out['planned_services']:
        mgr, unit = item['manager'], item['unit']
        try:
            r = systemctl(cfg, mgr, 'freeze', unit, run_systemctl=run_systemctl)
            if r.returncode == 0:
                out['frozen'].append({'unit': unit, 'manager': mgr, 'status': 'frozen'})
            else:
                err = crop((r.stderr or r.stdout).strip(), 200) or f'exit {r.returncode}'
                out['frozen'].append({'unit': unit, 'manager': mgr, 'status': f'not known ({err})'})
                out['errors'].append(f'freeze {mgr}:{unit}: {err}')
        except (OSError, subprocess.SubprocessError) as err:
            out['frozen'].append({'unit': unit, 'manager': mgr, 'status': f'not known ({err})'})
            out['errors'].append(f'freeze {mgr}:{unit}: {err}')

    for item in out['planned_pass_units']:
        unit = item['unit']
        try:
            r = systemctl(cfg, 'user', 'freeze', unit, run_systemctl=run_systemctl)
            if r.returncode == 0:
                out['pass_units_frozen'].append({'unit': unit, 'manager': 'user', 'status': 'frozen'})
            else:
                err = crop((r.stderr or r.stdout).strip(), 200) or f'exit {r.returncode}'
                out['pass_units_frozen'].append({'unit': unit, 'manager': 'user', 'status': f'not known ({err})'})
                out['errors'].append(f'freeze user:{unit}: {err}')
        except (OSError, subprocess.SubprocessError) as err:
            out['pass_units_frozen'].append({'unit': unit, 'manager': 'user', 'status': f'not known ({err})'})
            out['errors'].append(f'freeze user:{unit}: {err}')

    out['status'] = 'done' if not out['errors'] else 'not known'
    return out


# @beacon[
#   id=oc-tripwire@restore_timers,
#   slice_labels=opc-tripwire,
#   kind=ast,
#   comment=Explicitly thaws every recorded frozen pause-class .service under its recorded manager (system|user) and starts every recorded stopped .timer under its recorded manager; refuses to mark done while any unit reads not known.,
# ]
def restore_timers(
    cfg: Config,
    paused: dict[str, Any],
    *,
    run_systemctl: Callable[..., subprocess.CompletedProcess] | None = None,
) -> dict[str, Any]:
    services_thawed: list[dict[str, Any]] = []
    timers_started: list[dict[str, Any]] = []

    seen_services: set[tuple[str, str]] = set()
    for entry in list(paused.get('frozen') or []) + list(paused.get('planned_services') or []):
        unit = entry.get('unit')
        mgr = entry.get('manager')
        if not unit:
            continue
        if mgr not in VALID_MANAGERS:
            services_thawed.append({'unit': unit, 'manager': mgr, 'action': 'thaw', 'status': f'not known (invalid manager {mgr!r})'})
            continue
        if (mgr, unit) in seen_services:
            continue
        seen_services.add((mgr, unit))
        try:
            r = systemctl(cfg, mgr, 'thaw', unit, run_systemctl=run_systemctl)
            if r.returncode == 0:
                services_thawed.append({'unit': unit, 'manager': mgr, 'action': 'thaw', 'status': 'ok'})
            else:
                err = crop((r.stderr or r.stdout).strip(), 200) or f'exit {r.returncode}'
                services_thawed.append({'unit': unit, 'manager': mgr, 'action': 'thaw', 'status': f'not known ({err})'})
        except (OSError, subprocess.SubprocessError) as err:
            services_thawed.append({'unit': unit, 'manager': mgr, 'action': 'thaw', 'status': f'not known ({err})'})

    seen_timers: set[tuple[str, str]] = set()
    for entry in list(paused.get('stopped') or []) + list(paused.get('planned_timers') or []):
        unit = entry.get('unit')
        mgr = entry.get('manager')
        if not unit:
            continue
        if mgr not in VALID_MANAGERS:
            timers_started.append({'unit': unit, 'manager': mgr, 'action': 'start', 'status': f'not known (invalid manager {mgr!r})'})
            continue
        if (mgr, unit) in seen_timers:
            continue
        seen_timers.add((mgr, unit))
        try:
            r = systemctl(cfg, mgr, 'start', unit, run_systemctl=run_systemctl)
            if r.returncode == 0:
                timers_started.append({'unit': unit, 'manager': mgr, 'action': 'start', 'status': 'ok'})
            else:
                err = crop((r.stderr or r.stdout).strip(), 200) or f'exit {r.returncode}'
                timers_started.append({'unit': unit, 'manager': mgr, 'action': 'start', 'status': f'not known ({err})'})
        except (OSError, subprocess.SubprocessError) as err:
            timers_started.append({'unit': unit, 'manager': mgr, 'action': 'start', 'status': f'not known ({err})'})

    all_ok = all(r['status'] == 'ok' for r in services_thawed + timers_started)
    return {
        'done': all_ok,
        'status': 'done' if all_ok else 'not known',
        'services_thawed': services_thawed,
        'timers_started': timers_started,
    }


def thaw_pass_units(
    cfg: Config,
    paused: dict[str, Any],
    *,
    run_systemctl: Callable[..., subprocess.CompletedProcess] | None = None,
) -> dict[str, Any]:
    """Thaw every recorded frozen ordinary oc-pass-* user unit."""
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in list(paused.get('pass_units_frozen') or []) + list(paused.get('planned_pass_units') or []):
        unit = entry.get('unit')
        if not unit or unit in seen:
            continue
        seen.add(unit)
        try:
            r = systemctl(cfg, 'user', 'thaw', unit, run_systemctl=run_systemctl)
            if r.returncode == 0:
                results.append({'unit': unit, 'manager': 'user', 'status': 'ok'})
            else:
                err = crop((r.stderr or r.stdout).strip(), 200) or f'exit {r.returncode}'
                results.append({'unit': unit, 'manager': 'user', 'status': f'not known ({err})'})
        except (OSError, subprocess.SubprocessError) as err:
            results.append({'unit': unit, 'manager': 'user', 'status': f'not known ({err})'})
    all_ok = all(r['status'] == 'ok' for r in results)
    return {'done': all_ok, 'status': 'done' if all_ok else 'not known', 'units': results}


# ----------------------------------------------------------------------------------------------- messages

def fork_commands(cfg: Config, incident_id: str) -> list[str]:
    oc = f'bash {cfg.repo}/scripts/oc.sh'
    title = f'Tripwire recovery {incident_id}'
    return [
        f'{oc} seat quick --fork-self --model anthropic/claude-opus-5-5 --variant max --row RESEARCH.diagnosis '
        f'--title "{title}"   (Bash run_in_background: true, timeout 3600000; past 65% of your window add '
        '--allow-high-context)',
        f'{oc} seat quick --fork-self --forklift --model anthropic/claude-opus-5-5 --variant max '
        f'--row FORKLIFT.seed_launch --title "{title} program"   (your own context low: the forklift launches a quick '
        'program whose worker is quick-opus55-max)',
    ]


def describe_sentinels(trips: list[dict]) -> list[str]:
    return [f"{t['path']} ({t['how']}, {t['at']})" for t in trips]


# @beacon[
#   id=oc-tripwire@compose_messages,
#   slice_labels=opc-tripwire,
#   kind=ast,
#   comment=Formats the Windows popup text and Manager alert Markdown from the incident record (sentinels, frozen PIDs, heuristic culprits, interrupts, paused timers, resume hints, and DAN_WORDS verbatim for real trips; drill notice otherwise).,
# ]
def compose_messages(cfg: Config, incident: dict) -> tuple[str, str, str]:
    """→ (popup title, popup text, Manager message)."""
    iid, mode, drill = incident['id'], incident['mode'], cfg.drill
    frozen = [f for f in incident.get('frozen', []) if 'argv' in f]
    culprits = incident.get('culprits') or []
    inter = incident.get('interrupts') or {}
    claude = inter.get('claude') or {}
    oc = inter.get('opencode') or {}
    n_claude = len(claude.get('interrupted') or [])
    n_oc = len(oc.get('interrupted') or [])
    paused = incident.get('timers') or {}
    paused_units = [s['unit'] for s in paused.get('stopped', [])] + [f['unit'] + ' (frozen mid-run)' for f in paused.get('frozen', [])]
    if 'dry_run' in paused:
        paused_units = [u for c in paused.get('commands', []) for u in c.split()[2:] if u.endswith(('.timer', '.service'))]
        paused_units = [u + ' (dry run)' for u in paused_units]
    record = incident.get('record_path', '')
    sentinels = describe_sentinels(incident.get('trips', []))
    top = culprits[0] if culprits else None
    sessions = claude.get('sessions') or {}

    def who(c):
        ids = c.get('ids') or {}
        sid = ids.get('claude') or ids.get('opencode')
        info = sessions.get(ids.get('claude')) or {}
        extra = ', '.join(x for x in (info.get('role'), info.get('program') and f"program {info['program']}",
                                      info.get('title')) if x)
        return (f"PID {c['pid']} `{crop(c['argv'], 160)}`" + (f" in session {sid}" if sid else '')
                + (f" ({extra})" if extra else '') + f": {'; '.join(c['reasons'])}")

    title = ('DRILL · ' if drill else '') + f"SENTINEL TRIPWIRE · {mode.upper()}"
    lines = []
    if drill:
        lines.append('THIS IS A DRILL. Nothing real was touched.')
    lines.append(f"{len(sentinels)} sentinel(s) went: " + '; '.join(sentinels[:4]))
    if mode == 'halt':
        lines.append(f"Frozen: {len(frozen)} process(es). Interrupted: {n_claude} Claude and {n_oc} OpenCode turn(s).")
        if paused_units:
            lines.append('Timers paused: ' + ', '.join(paused_units))
    else:
        lines.append('OBSERVE mode: nothing was frozen or interrupted.')
    if top:
        lines.append('Suspected: ' + who(top))
    lines.append(f'Record: {record}')
    lines.append('The Manager on duty has been told.' if not drill else 'Drill: no Manager message was sent.')
    lines.append('Resume: oc.sh tripwire resume --kill-culprits · Off: oc.sh tripwire mode off')
    popup_text = crop('\n'.join(lines), 1400)

    m = []
    if drill:
        m.append('🧪 DRILL · SENTINEL TRIPWIRE. THIS IS A DRILL: it authorizes nothing. No restore, no resume, no fork, '
                 'no forklift. It is a sample of the real message; read it and do nothing.')
    m.append(f"🚨 SENTINEL TRIPWIRE · {mode.upper()} · incident {iid}")
    m.append('Sentinels that went: ' + '; '.join(sentinels))
    if mode == 'halt':
        m.append(f"Every agent is frozen: {len(frozen)} process(es) stopped (SIGSTOP, exact PIDs), "
                 f"{n_claude} Claude and {n_oc} OpenCode running turn(s) interrupted. Claude Code ends an interrupted "
                 "turn's frozen command itself. Paused: " + (', '.join(paused_units) or 'no active timer')
                 + "; History's sweep skips while the halt stands.")
    else:
        m.append('OBSERVE mode: NOTHING was frozen or interrupted. The deleter may still be running: check at once.')
    if culprits:
        m.append('Suspected culprit(s): ' + ' · '.join(who(c) for c in culprits[:3]))
        if top and top.get('tool_command'):
            m.append(f"Its tool command: `{crop(top['tool_command'], 300)}`")
    else:
        m.append('No culprit named: no frozen process showed a delete, a handle or a cwd in the tripped folders.')
    m.append(f"Freeze record: {record} (and {record[:-5]}.md beside it). Status: oc.sh tripwire status. "
             "Resume (kills the named culprits' tool trees, continues the rest, restarts the timers, puts the "
             "sentinels back): oc.sh tripwire resume --kill-culprits. Off switch: oc.sh tripwire mode off.")
    if not drill:
        m.append(f"Dan's standing ruling for a real trip ({FOLLOW_UP}): review this very carefully. Fork a worker, or "
                 "forklift a quick program if your own context is low, on Opus 5.5 at max thinking. That worker is "
                 "empowered, on Dan's standing authority, to do a careful reconnaissance; to restore deleted material "
                 "from the 15-minute backups; to cross-check everything; to resume the frozen programs itself when, "
                 "in its best judgment, that is reasonably safe; or to keep the halt until Dan returns.")
        m.append('Fork: ' + fork_commands(cfg, iid)[0])
        m.append('Forklift: ' + fork_commands(cfg, iid)[1])
        m.append(f"Dan's words ({FOLLOW_UP}):\n" + DAN_WORDS)
    else:
        m.append(f"(The real message adds Dan's standing ruling {FOLLOW_UP} verbatim, with the fork and forklift "
                 'commands for an Opus 5.5 max worker; a drill carries none of that authority.)')
    return title, popup_text, '\n\n'.join(m)


def popup(cfg: Config, title: str, text: str) -> str:
    """A topmost Windows message box through powershell.exe (the pattern of oc_restart.popup); never blocks."""
    t = text.replace("'", "''")[:1500]
    tt = title.replace("'", "''")[:120]
    ps = f"[void](New-Object -ComObject WScript.Shell).Popup('{t}', 0, '{tt}', 0x1000 + 0x30)"
    kw = {}
    if os.getuid() == 0 and cfg.uid != 0:
        kw = {'user': cfg.uid, 'group': cfg.gid, 'extra_groups': os.getgrouplist(cfg.user, cfg.gid)}
    try:
        subprocess.Popen([cfg.powershell, '-NoProfile', '-WindowStyle', 'Hidden', '-Command', ps], env=user_env(cfg),
                         cwd='/', stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True, **kw)
        return 'shown'
    except OSError as error:
        return f'failed: {error}'


# @beacon[
#   id=oc-tripwire@steer_manager,
#   slice_labels=opc-tripwire,
#   kind=ast,
#   comment=Runs `bash <cfg.repo>/scripts/oc.sh steer --manager --tripwire --asks --file <path>` as the configured user (3060s timeout; uses cfg.repo directly rather than stable_entry) and returns exit/output or a captured error dict.,
# ]
def steer_manager(cfg: Config, message_path: str) -> dict:
    """Notify the Manager on duty with the existing native queue allowed to finish its default 3000-second wait."""
    argv = ['bash', os.path.join(cfg.repo, 'scripts/oc.sh'), 'steer', '--manager', '--tripwire', '--asks',
            '--file', message_path]
    try:
        r = run_as_user(cfg, argv, timeout=3060)
        return {'command': ' '.join(argv), 'exit': r.returncode, 'output': crop((r.stdout + r.stderr).strip(), 1500)}
    except (OSError, subprocess.SubprocessError) as error:
        return {'command': ' '.join(argv), 'error': crop(str(error), 300)}


# ----------------------------------------------------------------------------------------------- the watcher

class Watcher:
    """inotify on every sentinel and its folder (and, for a missing folder, its nearest existing ancestor)."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        os.makedirs(os.path.join(cfg.state_dir, 'incidents'), exist_ok=True)
        os.makedirs(os.path.join(cfg.state_dir, 'trips'), exist_ok=True)
        self.log = Log(cfg.state_dir)
        self.ino = Inotify()
        self.wds: dict[int, str] = {}
        self.paths: dict[str, int] = {}
        self.roles: dict[str, set] = {}
        self.lock = threading.Lock()
        self.incident: dict | None = None
        self.popped = False
        self.password = self.read_password()
        self.config_dir = os.path.dirname(os.path.abspath(cfg.path))
        self.trips_dir = os.path.join(cfg.state_dir, 'trips')

    def read_password(self) -> str | None:
        if self.cfg.drill_password is not None:
            return self.cfg.drill_password
        try:
            with open(self.cfg.opencode_service_json, encoding='utf-8') as f:
                return json.load(f).get('password')
        except (OSError, ValueError):
            return None

    # -- arming
    def desired(self) -> dict[str, tuple[int, set]]:
        want: dict[str, tuple[int, set]] = {}

        def add(path, mask, role):
            m, roles = want.get(path, (0, set()))
            want[path] = (m | mask, roles | {role})

        add(self.config_dir, IN_CLOSE_WRITE | IN_MOVED_TO | IN_ONLYDIR, ('config', self.config_dir))
        add(self.trips_dir, INBOX_MASK, ('inbox', self.trips_dir))
        for folder in self.cfg.folders:
            if os.path.isdir(folder):
                add(folder, FOLDER_MASK, ('folder', folder))
                if os.path.exists(self.cfg.sentinel(folder)):
                    add(self.cfg.sentinel(folder), SENTINEL_MASK, ('sentinel', folder))
            else:
                anc = os.path.dirname(folder)
                while anc and anc != '/' and not os.path.isdir(anc):
                    anc = os.path.dirname(anc)
                add(anc or '/', PENDING_MASK, ('pending', folder))
        return want

    def rearm(self) -> None:
        want = self.desired()
        for path in [p for p in self.paths if p not in want]:
            self.ino.rm(self.paths[path])
            self.wds.pop(self.paths.pop(path), None)
            self.roles.pop(path, None)
        for path, (mask, roles) in want.items():
            try:
                wd = self.ino.add(path, mask)
            except OSError:
                continue
            old = self.paths.get(path)
            if old is not None and old != wd:
                self.wds.pop(old, None)
            self.paths[path] = wd
            self.wds[wd] = path
            self.roles[path] = roles
        self.write_armed()

    def write_armed(self) -> None:
        rows = []
        for folder in self.cfg.folders:
            s = self.cfg.sentinel(folder)
            pending = next((p for p, rs in self.roles.items() if ('pending', folder) in rs), None)
            rows.append({'folder': folder, 'sentinel': s, 'present': os.path.exists(s),
                         'folder_watched': ('folder', folder) in self.roles.get(folder, set()),
                         'sentinel_watched': ('sentinel', folder) in self.roles.get(s, set()),
                         'pending_on': pending})
        write_atomic(os.path.join(self.cfg.state_dir, 'armed.json'), json.dumps(
            {'at': now_iso(), 'pid': os.getpid(), 'mode': self.cfg.mode, 'config': self.cfg.path,
             'watches': len(self.wds), 'sentinels': rows}, indent=1))

    # -- the loop
    # @beacon[
    #   id=oc-tripwire@Watcher.run,
    #   slice_labels=opc-tripwire,
    #   kind=ast,
    #   comment=Blocks on the Linux inotify fd watching sentinels, folders, pending ancestors, config_dir and trips/; on restart while state.json is 'halted' re-runs pause_timers only when inc['timers']['stopped'] is truthy, and never retries a lost aftermath thread.,
    # ]
    def run(self) -> None:
        self.rearm()
        armed = sum(1 for f in self.cfg.folders if os.path.exists(self.cfg.sentinel(f)))
        self.log(f'armed · mode {self.cfg.mode} · {armed}/{len(self.cfg.folders)} sentinels present · '
                 f'{len(self.wds)} watches · pid {os.getpid()}')
        state = read_json(self.cfg.state_path, {}) or {}
        if state.get('state') == 'halted' and not self.cfg.drill:
            inc = read_json(state.get('record', ''), {}) or {}
            if inc.get('timers', {}).get('stopped'):
                again = pause_timers(self.cfg, dry_run=False)
                self.log(f"halt {state.get('incident')} still stands: timers paused again ({len(again['stopped'])})")
        while True:
            events = self.ino.read(None)
            self.handle(events, time.time())

    def handle(self, events: list[tuple[int, int, str]], at: float) -> None:
        trips, structural, reload = [], False, False
        for wd, mask, name in events:
            if mask & IN_Q_OVERFLOW:
                for folder in self.cfg.folders:
                    if not os.path.exists(self.cfg.sentinel(folder)):
                        trips.append(self.trip_entry(self.cfg.sentinel(folder), 'missing after an event overflow', at))
                structural = True
                continue
            path = self.wds.get(wd)
            if path is None:
                continue
            roles = self.roles.get(path, set())
            if mask & IN_IGNORED:
                structural = True
                continue
            for kind, folder in roles:
                if kind == 'folder' and name == self.cfg.name and mask & (IN_DELETE | IN_MOVED_FROM):
                    trips.append(self.trip_entry(self.cfg.sentinel(folder),
                                                 'deleted' if mask & IN_DELETE else 'moved away', at))
                elif kind == 'folder' and not name and mask & (IN_DELETE_SELF | IN_MOVE_SELF):
                    trips.append(self.trip_entry(folder, 'its folder deleted' if mask & IN_DELETE_SELF
                                                 else 'its folder moved away', at))
                    structural = True
                elif kind == 'folder' and name == self.cfg.name and mask & (IN_CREATE | IN_MOVED_TO):
                    structural = True
                elif kind == 'sentinel' and mask & (IN_DELETE_SELF | IN_MOVE_SELF):
                    structural = True       # the folder's own event names it (and trips); this one re-arms
                elif kind == 'pending' and mask & (IN_CREATE | IN_MOVED_TO | IN_DELETE_SELF | IN_MOVE_SELF):
                    structural = True
                elif kind == 'inbox' and name and mask & (IN_CLOSE_WRITE | IN_MOVED_TO):
                    note = read_json(os.path.join(path, name), {}) or {}
                    reason = crop(str(note.get('reason') or 'no reason'), 200)
                    how = (f"{reason} (seen by the {note['source']} watcher)" if note.get('source')
                           else f'tripped by hand: {reason}')
                    trips.append(self.trip_entry(note.get('path') or os.path.join(path, name), how, at,
                                                 zone=note.get('zone')))
                elif kind == 'config' and name == os.path.basename(self.cfg.path):
                    reload = True
        if trips:
            self.trip(trips)
        if reload:
            try:
                cfg = load_config(self.cfg.path)
                if self.cfg.drill and not cfg.drill:
                    raise ValueError('a drill watcher never loads a non-drill config')
                old, self.cfg = self.cfg.mode, cfg
                self.password = self.read_password()
                self.log(f'config reloaded · mode {old} → {cfg.mode}')
                structural = True
            except (OSError, ValueError, tomllib.TOMLDecodeError) as error:
                self.log(f'config reload refused, keeping mode {self.cfg.mode}: {error}')
        if structural:
            self.rearm()

    def trip_entry(self, path: str, how: str, at: float, zone: list | None = None) -> dict:
        folder = os.path.dirname(path) if os.path.basename(path) in (self.cfg.name, self.cfg.windows_name) else path
        return {'path': path, 'folder': folder, 'how': how, 'at': now_iso(at), 'at_epoch': at, 'zone': zone}

    def zone_for(self, trips: list[dict]) -> list[str]:
        zone = set()
        for t in trips:
            for z in t.get('zone') or [t['folder']]:
                zone.add(z)
                zone.update(f for f in self.cfg.folders + self.cfg.windows_folders if z.startswith(f.rstrip('/') + '/'))
        return sorted(zone)

    # @beacon[
    #   id=oc-tripwire@Watcher.trip,
    #   slice_labels=opc-tripwire,
    #   kind=ast,
    #   comment=Synchronous halt path under self.lock: in halt mode writes /var/lib/oc-tripwire/halt.lock BEFORE freeze(), saves incident, writes state.json='halted' AFTER freeze() (two-file crash window), runs pause_timers, saves again, and spawns fire-and-forget daemon thread self.aftermath; observe records/alerts only; off logs only.,
    # ]
    def trip(self, trips: list[dict]) -> None:
        cfg = self.cfg
        for t in trips:
            self.log(f"TRIP · mode {cfg.mode} · {t['path']} {t['how']}")
        if cfg.mode == 'off':
            return
        zone = self.zone_for(trips)
        with self.lock:
            current = self.incident
            state = read_json(cfg.state_path, {}) or {}
            if current is None and state.get('state') == 'halted':
                current = read_json(state.get('record', ''), None)
            if current is not None and (state.get('state') == 'halted' or current.get('mode') == 'observe'
                                        and time.time() - current.get('opened_epoch', 0) < 120):
                held = {f['pid']: f for f in current.get('frozen', [])}
                new, _ = (freeze(cfg, sorted(set(zone) | set(current.get('zone', []))), own={os.getpid()},
                                 already=held) if cfg.mode == 'halt' else ([], {}))
                current['frozen'].extend(new)
                current['trips'].extend(trips)
                self.save(current)
                self.log(f"incident {current['id']}: {len(trips)} more trip(s), {len(new)} more frozen")
                self.incident = current
                return
            t0 = time.time()
            iid = stamp(trips[0]['at_epoch'])
            if cfg.mode == 'halt' and not cfg.drill:
                os.makedirs(os.path.dirname(HALT_LOCK), exist_ok=True)
                write_atomic(HALT_LOCK, json.dumps({'state': 'halted', 'incident': iid, 'since': now_iso(t0)}))
            new, layout = freeze(cfg, zone, own={os.getpid()}) if cfg.mode == 'halt' else ([], {})
            t1 = time.time()
            record = os.path.join(cfg.state_dir, 'incidents', f'{iid}.json')
            incident = {'id': iid, 'mode': cfg.mode, 'drill': cfg.drill, 'trips': trips, 'zone': zone,
                        'opened': now_iso(), 'opened_epoch': t0, 'record_path': record,
                        'freeze_started': now_iso(t0), 'freeze_done': now_iso(t1), 'freeze_done_epoch': t1,
                        'event_to_frozen_ms': round((t1 - trips[0]['at_epoch']) * 1000, 1), 'frozen': new,
                        'layout': layout}
            self.save(incident)
            if cfg.mode == 'halt':
                write_atomic(cfg.state_path, json.dumps({'state': 'halted', 'incident': iid, 'since': now_iso(t0),
                                                         'record': record, 'mode': cfg.mode}))
                incident['timers'] = pause_timers(cfg, dry_run=cfg.drill)
            self.incident = incident
            self.save(incident)
            self.log(f"incident {iid}: {cfg.mode} · {len(new)} frozen in {incident['event_to_frozen_ms']} ms · "
                     f"record {record}")
        threading.Thread(target=self.aftermath, args=(incident,), daemon=True).start()

    # @beacon[
    #   id=oc-tripwire@Watcher.aftermath,
    #   slice_labels=opc-tripwire,
    #   kind=ast,
    #   comment=Fire-and-forget daemon thread launched by Watcher.trip: runs name_culprits, interrupt_turns, compose_messages, popup and steer_manager under broad except Exception and saves the incident once; never retried across watcher crash or restart.,
    # ]
    def aftermath(self, incident: dict) -> None:
        cfg = self.cfg
        try:
            incident['culprits'] = name_culprits(incident['frozen'], incident['zone'])
            if cfg.mode == 'halt' and cfg.interrupt_turns:
                incident['interrupts'] = interrupt_turns(cfg, incident['id'], self.password)
            title, text, message = compose_messages(cfg, incident)
            base = incident['record_path'][:-5]
            write_atomic(base + '.manager.md', message)
            show = not cfg.drill or (cfg.drill_popup and not self.popped)     # a drill shows its pop-up once
            self.popped = self.popped or show
            incident['popup'] = {'title': title, 'text': text,
                                 'result': popup(cfg, title, text) if show else 'not shown (drill)'}
            incident['manager'] = (steer_manager(cfg, base + '.manager.md') if not cfg.drill
                                   else {'composed': base + '.manager.md', 'sent': False, 'why': 'a drill sends no steer'})
        except Exception as error:  # noqa: BLE001 — the freeze already holds; record what failed after it
            incident.setdefault('errors', []).append(crop(f'{type(error).__name__}: {error}', 400))
        incident['aftermath_done'] = now_iso()
        with self.lock:
            self.save(incident)
        self.log(f"incident {incident['id']}: culprit {(incident.get('culprits') or [{}])[0].get('pid')} · "
                 f"manager {('sent' if (incident.get('manager') or {}).get('exit') == 0 else 'not sent')}")

    def save(self, incident: dict) -> None:
        path = incident['record_path']
        write_atomic(path, json.dumps(incident, indent=1, default=str))
        lines = [f"# Sentinel tripwire incident {incident['id']} ({incident['mode']}{', DRILL' if incident.get('drill') else ''})",
                 '', '## Sentinels', *[f"- {t['path']}: {t['how']} at {t['at']}" for t in incident['trips']],
                 '', f"## Frozen ({len(incident.get('frozen', []))}, event → frozen {incident.get('event_to_frozen_ms')} ms)",
                 *[f"- {f['pid']} {f.get('why')}: `{crop(f.get('argv', ''), 200)}`" for f in incident.get('frozen', [])],
                 '', '## Culprit candidates',
                 *[f"- {c['pid']} score {c['score']}: `{c['argv']}` · {'; '.join(c['reasons'])} · {c.get('ids')}"
                   for c in incident.get('culprits', [])]]
        write_atomic(path[:-5] + '.md', '\n'.join(lines) + '\n')


# ----------------------------------------------------------------------------------------------- the E: side

def to_windows(path: str) -> str:
    """/mnt/e/a/b → E:\\a\\b (the Windows watcher's own form)."""
    m = re.match(r'^/mnt/([a-zA-Z])(/.*)?$', path)
    if not m:
        raise ValueError(f'not a /mnt/<drive> path: {path}')
    return m.group(1).upper() + ':' + (m.group(2) or '/').replace('/', '\\')


def win(path: str) -> str:
    """A /mnt/<drive> path in Windows form; any other path (a test's) unchanged."""
    return to_windows(path) if re.match(r'^/mnt/[a-zA-Z](/|$)', path) else path


def windows_config(cfg: Config) -> dict:
    """What the Windows watcher reads (config.json): the mode, its folders and the exact WSL trip command."""
    trip = (['wsl.exe', '-d', cfg.distro] + (['-u', 'root'] if cfg.trip_as_root else [])
            + ['-e', '/usr/bin/python3', '-I', cfg.trip_script, '--config', cfg.path, 'trip'])
    return {'mode': cfg.mode, 'drill': cfg.drill, 'sentinel_name': cfg.windows_name,
            'folders': [win(f) for f in cfg.windows_folders], 'trip_command': trip,
            'log': win(os.path.join(cfg.windows_dir, 'watch.log')), 'state': win(os.path.join(cfg.windows_dir, 'state.json'))}


def write_windows_config(cfg: Config) -> str | None:
    if not cfg.windows_folders:
        return None
    os.makedirs(cfg.windows_dir, exist_ok=True)
    path = os.path.join(cfg.windows_dir, 'config.json')
    write_atomic(path, json.dumps(windows_config(cfg), indent=1))
    return path


# @beacon[
#   id=oc-tripwire@deploy_windows,
#   slice_labels=opc-tripwire,
#   kind=ast,
#   comment=Copies scripts/windows/oc_tripwire_watch.ps1 to C:\ProgramData\oc-tripwire\, writes config.json from TOML, and runs `-Install` as the user (which stops prior watchers by state.json pid + Win32_Process CommandLine match and registers logon task oc-tripwire-e).,
# ]
def deploy_windows(cfg: Config, *, register: bool = True) -> list[str]:
    if not cfg.windows_folders:
        return ['no windows_folders: the E: side is not deployed']
    os.makedirs(cfg.windows_dir, exist_ok=True)
    dst = os.path.join(cfg.windows_dir, WINDOWS_SCRIPT)
    shutil.copyfile(os.path.join(HERE, 'windows', WINDOWS_SCRIPT), dst)
    out = [f'wrote {dst}', f'wrote {write_windows_config(cfg)}']
    if register:
        r = run_as_user(cfg, [cfg.powershell, '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File',
                              to_windows(dst), '-Install'], timeout=180)
        out.append(f"task {cfg.windows_task}: {(r.stdout + r.stderr).strip() or 'exit ' + str(r.returncode)}")
    return out


def windows_status(cfg: Config) -> tuple[bool, list[str]]:
    """The E: side for status: the Windows watcher's heartbeat and mode, and each E: sentinel present and watched."""
    if not cfg.windows_folders:
        return True, []
    st = read_json(os.path.join(cfg.windows_dir, 'state.json'), {}) or {}
    age = None
    try:
        age = time.time() - time.mktime(time.strptime(st['heartbeat_at'][:19], '%Y-%m-%dT%H:%M:%S')) + time.timezone
    except (KeyError, TypeError, ValueError):
        pass
    alive = age is not None and age < 660        # the heartbeat comes every 5 minutes
    task = ''
    if not cfg.drill:
        try:
            r = subprocess.run(['schtasks.exe', '/Query', '/TN', cfg.windows_task, '/FO', 'CSV', '/NH'],
                               capture_output=True, text=True, timeout=30)
            task = f" · task {r.stdout.strip().split(',')[-1].strip(chr(34)) if r.returncode == 0 else 'NOT REGISTERED'}"
        except (OSError, subprocess.SubprocessError):
            task = ' · task unreadable'
    lines = [f"E: watcher (Windows): {'running, pid ' + str(st.get('pid')) if alive else 'NOT RUNNING'}{task} · armed "
             f"{st.get('armed_at', '?')} in mode {st.get('mode', '?')} · heartbeat {int(age) if age is not None else '?'} s ago"]
    rows = {r.get('folder'): r for r in st.get('sentinels') or []}
    ok = alive and st.get('mode') == cfg.mode
    for folder in cfg.windows_folders:
        s = cfg.sentinel(folder)
        present = os.path.exists(s)
        watched = alive and bool((rows.get(win(folder)) or {}).get('watched'))
        ok = ok and present and watched
        lines.append(f"  {'✅' if present and watched else '⚠️ '} {'present' if present else 'MISSING'} · "
                     f"{'watched' if watched else 'NOT watched'} · {s}")
    return ok, lines


# ----------------------------------------------------------------------------------------------- resume, status, place

def place(cfg: Config) -> list[str]:
    out = []
    for folder in cfg.folders + cfg.windows_folders:
        s = cfg.sentinel(folder)
        if os.path.exists(s):
            continue
        if not os.path.isdir(folder):
            out.append(f'folder missing, not placed: {folder}')
            continue
        with open(s, 'w', encoding='utf-8') as f:
            f.write(SENTINEL_TEXT)
        if os.getuid() == 0:
            st = os.stat(folder)
            os.chown(s, st.st_uid, st.st_gid)
        os.chmod(s, 0o444)
        out.append(f'placed {s}')
    return out


def clear_halt_lock() -> None:
    """Remove the Layer 2 mail gate; a missing lock is fine (already resumed, or a stale crash lock)."""
    try:
        os.unlink(HALT_LOCK)
    except FileNotFoundError:
        pass


# @beacon[
#   id=oc-tripwire@resume,
#   slice_labels=opc-tripwire,
#   kind=ast,
#   comment=Resumes a halt: reads state.json via fail-open read_json (unreadable/non-halted clears halt.lock and exits 0), refuses exit 3 if any heuristic culprit with score >= 3 still matches read_proc(pid) unless --kill-culprits (SIGKILL tree via stop_exact) or --force, SIGCONTs frozen PIDs children-first, unlinks halt.lock BEFORE restore_timers and state.json='armed' (crash window), and restores missing sentinels.,
# ]
def resume(cfg: Config, *, kill_culprits: bool, force: bool) -> int:
    state = read_json(cfg.state_path, {}) or {}
    record = state.get('record')
    if state.get('state') != 'halted' or not record:
        if not cfg.drill:
            clear_halt_lock()                 # no halt stands: any lock left behind is stale
        print('No halt stands.')
        for line in place(cfg):
            print('  ' + line)
        return 0
    incident = read_json(record, {}) or {}
    frozen = [f for f in incident.get('frozen', []) if 'argv' in f]
    alive = {f['pid'] for f in frozen if (read_proc(f['pid']) or Proc(0, 0, 0, None, '', [])).start == f['start']}
    culprits = [c for c in incident.get('culprits') or [] if c['score'] >= 3 and c['pid'] in alive]
    if culprits and not (kill_culprits or force):
        print(f"REFUSED: the named culprit is still alive (frozen). Continuing it would resume the delete.")
        for c in culprits:
            print(f"  PID {c['pid']} `{c['argv']}` · {'; '.join(c['reasons'])}")
        print('Kill it and its tool tree, then continue the rest:  oc.sh tripwire resume --kill-culprits\n'
              'Continue everything anyway (you judge it harmless):  oc.sh tripwire resume --force')
        return 3
    by_pid = {f['pid']: f for f in frozen}
    killed = []
    if kill_culprits:
        procs = scan()
        kids = children_index(procs)
        for c in culprits:
            top = c['pid']
            while top in by_pid and procs.get(top) and procs[top].ppid in by_pid:
                top = procs[top].ppid
            for pid in [top] + descendants(top, kids):
                if pid in by_pid and stop_exact(by_pid[pid], signal.SIGKILL, cfg) == 'sent':
                    killed.append(pid)
    continued, gone = [], []
    for f in reversed(frozen):          # children first, then their shells
        if f['pid'] in killed:
            continue
        result = stop_exact(f, signal.SIGCONT, cfg)
        (continued if result == 'sent' else gone).append(f['pid'])
    if not cfg.drill:
        clear_halt_lock()                     # the halt is lifting: open the mail gate before any thaw/start
    timers = restore_timers(cfg, incident.get('timers') or {}) if not cfg.drill else ['drill: no real timer was paused']
    placed = place(cfg)
    write_atomic(cfg.state_path, json.dumps({'state': 'armed', 'since': now_iso(), 'last_incident': incident.get('id')}))
    incident['resumed'] = {'at': now_iso(), 'killed': killed, 'continued': continued, 'gone': gone,
                           'timers': timers, 'placed': placed}
    write_atomic(record, json.dumps(incident, indent=1, default=str))
    Log(cfg.state_dir)(f"resume {incident.get('id')}: killed {len(killed)} · continued {len(continued)} · "
                       f"gone {len(gone)} · timers {len(timers)} · placed {len(placed)}")
    print(f"Resumed incident {incident.get('id')}: killed {len(killed)} (culprit trees) · continued "
          f"{len(continued)} · already gone {len(gone)} (an interrupted turn's command ends with its turn)")
    for line in timers + placed:
        print('  ' + line)
    sessions = (((incident.get('interrupts') or {}).get('claude') or {}).get('interrupted') or [])
    if sessions:
        print('Interrupted turns to wake (each needs a message to carry on):')
        for s in sessions:
            print(f"  {s['execution_id']}  (oc.sh steer … --sid {s['execution_id']})")
    return 0


def watcher_alive(armed: dict) -> bool:
    pid = armed.get('pid')
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


# @beacon[
#   id=oc-tripwire@status,
#   slice_labels=opc-tripwire,
#   kind=ast,
#   comment=Reports tripwire mode, WSL watcher liveness (armed.json + os.kill(pid, 0) PID-reuse check), live service MainPID commit/SHA-256, ext4 sentinels, Windows watcher status (DST-unaware 660s heartbeat age in state.json, schtasks, .ps1 SHA-256, E: sentinels), and halt_in_force; exits 0 only when all watched sentinels are present.,
# ]
def status(cfg: Config) -> int:
    armed = read_json(os.path.join(cfg.state_dir, 'armed.json'), {}) or {}
    state = read_json(cfg.state_path, {}) or {}
    alive = watcher_alive(armed)
    service = ''
    if not cfg.drill:
        r = subprocess.run(['systemctl', 'is-active', 'oc-tripwire.service'], capture_output=True, text=True)
        service = f" · service {r.stdout.strip() or 'unknown'}"
    print(f"Sentinel tripwire · mode {cfg.mode.upper()} (config {cfg.path}){service}")
    print(f"Watcher: {'running, pid ' + str(armed.get('pid')) if alive else 'NOT RUNNING'} · armed {armed.get('at', '?')}"
          f" in mode {armed.get('mode', '?')} · {armed.get('watches', 0)} watches")
    # Honest source readback: the service's exact MainPID names the commit-addressed copy it runs, hashed on disk;
    # the Windows watcher's installed .ps1 is hashed directly (never a fabricated process-memory claim).
    main_pid = ''
    if not cfg.drill:
        r = subprocess.run(['systemctl', 'show', '-p', 'MainPID', '--value', 'oc-tripwire.service'],
                           capture_output=True, text=True)
        main_pid = r.stdout.strip() if r.returncode == 0 else ''
    watcher_pid = int(main_pid) if main_pid.isdigit() else 0
    cmdline = []
    if watcher_pid > 0:
        try:
            with open(f'/proc/{watcher_pid}/cmdline', 'rb') as f:
                cmdline = [part.decode('utf-8', 'surrogateescape') for part in f.read().split(b'\0') if part]
        except OSError:
            cmdline = []
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        from published_source import commit_from_cmdline      # lazy: watch() never needs the runtime store
        commit = commit_from_cmdline(cmdline)
        if commit:
            installed = os.path.join(INSTALL_DIR, 'commits', commit, 'oc_tripwire.py')
            print(f"Linux watcher source: {installed} · sha256 {file_sha256(installed) or 'UNREADABLE'}")
        else:
            print(f'Linux watcher source: pid {watcher_pid} cmdline names no commit-addressed install')
    else:
        print('Linux watcher source: oc-tripwire.service reports no MainPID')
    ps1 = os.path.join(cfg.windows_dir, WINDOWS_SCRIPT)
    print(f"Windows watcher file: {ps1} · sha256 {file_sha256(ps1) or 'MISSING'}")
    rows = {r['folder']: r for r in armed.get('sentinels', [])}
    ok = alive and armed.get('mode') == cfg.mode
    for folder in cfg.folders:
        s = cfg.sentinel(folder)
        present = os.path.exists(s)
        r = rows.get(folder, {})
        watched = alive and r.get('folder_watched') and (r.get('sentinel_watched') or not present)
        ok = ok and present and bool(watched)
        mark = '✅' if present and watched else '⚠️ '
        print(f"  {mark} {'present' if present else 'MISSING'} · {'watched' if watched else 'NOT watched'} · {s}")
    w_ok, w_lines = windows_status(cfg)
    for line in w_lines:
        print(line)
    ok = ok and w_ok
    if state.get('state') == 'halted':
        print(f"⛔ HALT IN FORCE: incident {state.get('incident')} since {state.get('since')} · record {state.get('record')}")
        print('   resume: oc.sh tripwire resume --kill-culprits  (see the record first)')
        ok = False
    print('All sentinels present and watched.' if ok else 'Not every sentinel is present and watched (see above).')
    return 0 if ok else 1


# ----------------------------------------------------------------------------------------------- install

CONFIG_TEMPLATE = '''# Sentinel tripwire · opencode-companion scripts/oc_tripwire.py · docs/tripwire.md
# mode: off (events ignored) · observe (record and alert only) · halt (freeze every agent's tool processes,
# interrupt every running turn, pause the timers, record, alert). Switch: oc.sh tripwire mode off|observe|halt
mode = "{mode}"
sentinel_name = "{name}"
user = "{user}"
repo = "{repo}"
state_dir = "/var/lib/oc-tripwire"

# One sentinel in each folder. ext4 only: /mnt/e and /mnt/c (9p drvfs) raise no inotify events from WSL.
# Never a folder a legitimate command deletes or recreates (~/.cache, /tmp, worktrees, scratch).
folders = [
{folders}
]

# Exemptions and agent sessions: the defaults in oc_tripwire.py (DEFAULT_SESSIONS, DEFAULT_SERVICES,
# DEFAULT_SESSION_EXEMPT, DEFAULT_SESSION_PASSTHROUGH, DEFAULT_SERVICE_WORK) apply unless a [processes] table here replaces them.
# Timers paused on a halt: DEFAULT_TIMERS unless a [timers] table (system = [...], user = [...]) replaces them.
'''
WINDOWS_BLOCK = '''
# The E: side: the Windows watcher (scripts/windows/oc_tripwire_watch.ps1, the logon task oc-tripwire-e, its files in
# C:\\ProgramData\\oc-tripwire\\) watches these, because WSL sees no file events on /mnt/e. Their sentinel is
# +OC-SENTINEL-DO-NOT-DELETE: it sorts first on NTFS, so an rm -rf reaches it first. A repository's sits in its .git
# (git status and git clean never see it). A delete or move made in Windows trips it too: Explorer, the Recycle Bin.
distro = "{distro}"
windows_folders = [
{windows_folders}
]
'''

# What a fresh install proposes, filled by `proposed`: {home} the user's home, {library} the Manager Library. A parent's
# sentinel never covers a subfolder's deletion (both watchers are per folder), so each folder the engine adds has its
# own: {library}/engine (its diary and shape) and {home}/.local/state/opencode-companion/engine (its store).
PROPOSED_WINDOWS_FOLDERS = [
    '/mnt/e/__daniel347x', '/mnt/e/__daniel347x/__Dan_Root', '/mnt/e/__daniel347x/__Dan_Root/__repos',
    '/mnt/e/__daniel347x/__Files', '{library}', '{library}/engine', '/mnt/e/WSL-Backup',
] + [f'/mnt/e/__daniel347x/__Dan_Root/__repos/{r}/.git' for r in (
    'opencode-companion', 'workflowy-nexus-mcp-tools', 'manager-sessions', 'samplemealplan', 'quick-worker')]

PROPOSED_FOLDERS = [
    '{home}', '{home}/.ssh', '{home}/.config', '{home}/.config/opencode', '{home}/.config/opencode-companion',
    '{home}/.config/systemd', '{home}/.local', '{home}/.local/bin', '{home}/.local/share',
    '{home}/.local/share/opencode', '{home}/.local/state', '{home}/.local/state/opencode-companion',
    '{home}/.local/state/opencode-companion/engine',
    '{home}/.claude', '{home}/.claude/projects', '{home}/.claude-third', '{home}/.claude-work', '{home}/.opencode',
]


def proposed(home: str, library: str) -> tuple[list[str], list[str]]:
    """The proposed sentinel folders with their placeholders filled → (folders, windows_folders)."""
    fill = lambda folder: folder.format(home=home, library=library)  # noqa: E731
    return [fill(f) for f in PROPOSED_FOLDERS], [fill(f) for f in PROPOSED_WINDOWS_FOLDERS]


def library_dir() -> str:
    """The Manager Library as its one setting names it (``oc_history_settings.load().library_dir``). `install` runs
    from the repository, isolated (``python3 -I``: this folder is not on sys.path), so it loads the settings module
    beside this file by its path. The installed copy never calls this."""
    import importlib.util
    path = os.path.join(HERE, 'oc_history_settings.py')
    if not os.path.exists(path):
        raise SystemExit(f'{path} is missing: install proposes the Library sentinels from the Library setting, so run '
                         'it from the repository (oc.sh tripwire install)')
    spec = importlib.util.spec_from_file_location('oc_history_settings', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.load().library_dir

UNIT_TEMPLATE = '''[Unit]
Description=Sentinel tripwire: halt every agent the instant a sentinel file goes (opencode-companion oc_tripwire.py, docs/tripwire.md)
After=local-fs.target

[Service]
Type=simple
ExecStart=/usr/bin/python3 -I {install}/commits/{commit}/oc_tripwire.py --config {config} watch
Restart=always
RestartSec=2
Nice=-5
OOMScoreAdjust=-900

[Install]
WantedBy=multi-user.target
'''


# @beacon[
#   id=oc-tripwire@install,
#   slice_labels=opc-tripwire,opc-runtime-code,
#   kind=ast,
#   comment=Installs a commit-addressed root copy at /usr/local/lib/oc-tripwire/commits/<commit>/oc_tripwire.py (unlinks legacy copy; old commits/ never pruned), writes sentinels.toml and oc-tripwire.service, calls systemctl daemon-reload/enable/restart (prints errors and always returns 0), and deploys the Windows watcher.,
# ]
def install(mode: str, dest: str | None, user: str, repo: str, source: dict | None = None) -> int:
    """Install this commit's script outside $HOME, write the config (if absent) and the unit; enable and start (unless --dest)."""
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    from published_source import identity_from_file          # lazy: the installed watcher never imports it
    source = source or identity_from_file(__file__)
    commit = source.get('commit') if isinstance(source, dict) else None
    if not isinstance(commit, str) or not re.fullmatch(r'[0-9a-f]{40}', commit):
        raise SystemExit('install needs a published origin/main commit: run it through `oc.sh tripwire install` so '
                         'this script executes inside a materialized snapshot, or inject source={"commit": "<40-hex>"} in a test')
    root = dest or '/'
    home = pwd.getpwnam(user).pw_dir
    paths = {'install': os.path.join(root, INSTALL_DIR.lstrip('/')), 'config': os.path.join(root, DEFAULT_CONFIG.lstrip('/')),
             'unit': os.path.join(root, UNIT_PATH.lstrip('/')), 'state': os.path.join(root, DEFAULT_STATE_DIR.lstrip('/'))}
    installed = os.path.join(paths['install'], 'commits', commit, 'oc_tripwire.py')
    trip_script = os.path.join(INSTALL_DIR, 'commits', commit, 'oc_tripwire.py')
    if not dest and os.getuid() != 0:
        raise SystemExit('install writes /usr/local, /etc and systemd: run it through sudo (oc.sh does that for you)')
    for d in (os.path.dirname(installed), os.path.dirname(paths['config']), os.path.dirname(paths['unit']), paths['state']):
        os.makedirs(d, exist_ok=True)
    shutil.copyfile(os.path.abspath(__file__), installed)
    os.chmod(installed, 0o644)
    legacy = os.path.join(paths['install'], 'oc_tripwire.py')
    if os.path.exists(legacy):
        os.unlink(legacy)                                    # deletion test: zero unversioned copy remains
    toml_list = lambda folders: '\n'.join(f'  "{f}",' for f in folders)  # noqa: E731
    windows = lambda folders: WINDOWS_BLOCK.format(distro=os.environ.get('WSL_DISTRO_NAME') or 'Ubuntu',  # noqa: E731
                                                   windows_folders=toml_list(folders))
    if not os.path.exists(paths['config']):
        folders, windows_folders = proposed(home, library_dir())
        text = CONFIG_TEMPLATE.format(mode=mode, name=SENTINEL_NAME, user=user, repo=repo,
                                      folders=toml_list(folders)) + windows(windows_folders)
    else:
        with open(paths['config'], encoding='utf-8') as f:
            text = set_mode_text(f.read(), mode)
        if 'windows_folders' not in tomllib.loads(text):
            text += windows(proposed(home, library_dir())[1])   # an install before the E: side: add its block once
    write_atomic(paths['config'], set_trip_script_text(text, trip_script))
    write_atomic(paths['unit'], UNIT_TEMPLATE.format(install=INSTALL_DIR, commit=commit, config=DEFAULT_CONFIG))
    print('\n'.join(f'wrote {p}' for p in (installed, paths['config'], paths['unit'])))
    commands = [['systemctl', 'daemon-reload'], ['systemctl', 'enable', '--now', 'oc-tripwire.service'],
                ['systemctl', 'restart', 'oc-tripwire.service']]
    for c in commands:
        if dest:
            print('would run: ' + ' '.join(c))
        else:
            r = subprocess.run(c, capture_output=True, text=True)
            print(f"{' '.join(c)}: {'ok' if r.returncode == 0 else r.stderr.strip()}")
    if dest:
        print('would deploy the E: side to C:\\ProgramData\\oc-tripwire\\ and register the task oc-tripwire-e')
    else:
        for line in deploy_windows(load_config(paths['config'])):
            print(line)
    return 0


# ----------------------------------------------------------------------------------------------- CLI

def needs_root(cfg_path: str) -> bool:
    return os.getuid() != 0 and not os.access(cfg_path, os.W_OK)


def as_root(argv: list[str]) -> int:
    """Re-run this same file as root (passwordless sudo), with its arguments; nothing from $HOME is needed."""
    return subprocess.call(['sudo', '-n', sys.executable, '-I', os.path.abspath(__file__), *argv])


# @beacon[
#   id=oc-tripwire@trip_by_hand,
#   slice_labels=opc-tripwire,
#   kind=ast,
#   comment=Writes a JSON trip note into state_dir/trips/ (manual panic button or Windows watcher `--source windows` via wsl.exe) for Watcher.run to consume via inotify.,
# ]
def trip_by_hand(cfg: Config, reason: str, path: str | None, source: str | None = None) -> int:
    inbox = os.path.join(cfg.state_dir, 'trips')
    name = f'{stamp()}-{os.getpid()}.json'
    tmp = os.path.join(cfg.state_dir, '.' + name)
    with open(tmp, 'w', encoding='utf-8') as f:
        folder = (os.path.dirname(path) if path and os.path.basename(path) in (cfg.name, cfg.windows_name) else path)
        json.dump({'reason': reason, 'path': path or f'hand trip by uid {os.getuid()}', 'source': source,
                   'zone': [folder] if folder else []}, f)
    os.replace(tmp, os.path.join(inbox, name))
    print(f'Tripped by hand ({reason}); the watcher acts in mode {cfg.mode}. Status: oc.sh tripwire status')
    return 0


def _prose_reason(parser) -> None:
    """`trip --reason`: the repo copy uses oc_common's shared flag pair; the installed watcher is copied alone
    into /usr/local/lib/oc-tripwire/commits/<commit>/ and run with `python3 -I`, so it keeps the plain flag and changes nothing."""
    try:
        from oc_common import prose_flag
    except ImportError:
        parser.add_argument('--reason', required=True)
        return
    prose_flag(parser, '--reason', required=True, help='why you are tripping it, in your own words')


# @beacon[
#   id=oc-tripwire@main,
#   slice_labels=opc-tripwire,
#   kind=ast,
#   comment=CLI entrypoint for `oc.sh tripwire` (status, mode, resume, place, trip, watch, install, deploy-windows, drill, _claude-interrupt); honors ambient $OC_TRIPWIRE_CONFIG and re-execs privileged verbs via sudo -n python3 -I.,
# ]
def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    ap = argparse.ArgumentParser(prog='oc.sh tripwire', description=__doc__.split('\n\n')[0])
    ap.add_argument('--config', default=None)
    sub = ap.add_subparsers(dest='verb', required=True)
    sub.add_parser('status')
    m = sub.add_parser('mode')
    m.add_argument('mode', choices=MODES)
    r = sub.add_parser('resume')
    r.add_argument('--kill-culprits', action='store_true')
    r.add_argument('--force', action='store_true')
    sub.add_parser('place')
    t = sub.add_parser('trip')
    _prose_reason(t)
    t.add_argument('--path')
    t.add_argument('--source', help='the outside watcher that saw it (windows)')
    d = sub.add_parser('drill')
    d.add_argument('--popup', action='store_true', help='show the real pop-up once, titled DRILL')
    i = sub.add_parser('install')
    i.add_argument('--mode', choices=MODES, default='halt')
    i.add_argument('--dest')
    i.add_argument('--user', default=os.environ.get('SUDO_USER') or pwd.getpwuid(os.getuid()).pw_name)
    i.add_argument('--repo', default=os.path.dirname(HERE))
    sub.add_parser('watch')
    c = sub.add_parser('_claude-interrupt')
    c.add_argument('--socket', required=True)
    c.add_argument('--authority', required=True)
    c.add_argument('--reason', required=True)
    c.add_argument('--timeout', type=float, default=30)
    args = ap.parse_args(argv)
    if args.verb == '_claude-interrupt':
        print(json.dumps(claude_interrupt_child(args.socket, args.authority, args.reason, args.timeout)))
        return 0
    if args.verb == 'drill':
        import oc_tripwire_drill
        return oc_tripwire_drill.main(popup_once=args.popup)
    if args.verb == 'install':
        if not args.dest and os.getuid() != 0:
            return as_root(argv)
        return install(args.mode, args.dest, args.user, args.repo)
    cfg_path = args.config or os.environ.get('OC_TRIPWIRE_CONFIG') or DEFAULT_CONFIG
    if not os.path.exists(cfg_path):
        print(f'No tripwire config at {cfg_path}: not installed (oc.sh tripwire install; docs/tripwire.md).')
        return 2
    cfg = load_config(cfg_path)
    if args.verb == 'status':
        return status(cfg)
    if args.verb == 'mode':
        if needs_root(cfg.path):
            return as_root(argv)
        with open(cfg.path, encoding='utf-8') as f:
            write_atomic(cfg.path, set_mode_text(f.read(), args.mode))
        Log(cfg.state_dir)(f'mode set to {args.mode} by uid {os.environ.get("SUDO_UID", os.getuid())}')
        write_windows_config(load_config(cfg.path))      # the Windows watcher reloads it at once
        print(f'Mode: {args.mode}. The watcher reloads its config at once; check with oc.sh tripwire status.')
        return 0
    if args.verb in ('resume', 'trip', 'watch') and os.getuid() != 0 and not os.access(cfg.state_dir, os.W_OK):
        if args.verb == 'trip':
            # The isolated root copy has no shared reader and stdin was consumed
            # already. Pass the loaded text as one argv value, never through a shell.
            root_args = ['--config', cfg.path, 'trip', '--reason=' + args.reason]
            if args.path is not None:
                root_args.append('--path=' + args.path)
            if args.source is not None:
                root_args.append('--source=' + args.source)
            return as_root(root_args)
        return as_root(argv)
    if args.verb == 'resume':
        return resume(cfg, kill_culprits=args.kill_culprits, force=args.force)
    if args.verb == 'place':
        for line in place(cfg) or ['every sentinel whose folder exists is in place']:
            print(line)
        return 0
    if args.verb == 'trip':
        return trip_by_hand(cfg, args.reason, args.path, args.source)
    if args.verb == 'watch':
        os.makedirs(cfg.state_dir, exist_ok=True)
        lock = open(os.path.join(cfg.state_dir, 'watch.lock'), 'w')
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print('another watcher holds the lock; exiting')
            return 1
        Watcher(cfg).run()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
