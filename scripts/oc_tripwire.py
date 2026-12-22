#!/usr/bin/env python3
"""oc_tripwire.py — the sentinel tripwire: record sentinel loss; halt mode freezes existing command scopes for reversible recovery.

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
import http.client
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
VALID_UNIT_CLASSES = frozenset({'timer_job', 'on_demand_job', 'watchdog_daemon', 'continuous_service', 'timer'})
VALID_HALT_CLASSES = frozenset({'pause', 'run'})
_ORDINARY_PASS_UNIT_RE = re.compile(r'^oc-pass-[0-9].*\.service$')
_UNIT_NAME_RE = re.compile(r'^[^/\s]+\.(?:service|timer)$')
_MANAGER_HEADER_RE = re.compile(r'(?im)^\s*#\s*manager\s*[:=]\s*(system|user)\b')

SENTINEL_TEXT = (
    'OC SENTINEL: DO NOT DELETE, MOVE OR RENAME THIS FILE.\n\n'
    'It is a tripwire. In halt mode, sentinel loss freezes existing command scopes for recovery (Dan\'s sentinel tripwire:\n'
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
#   slice_labels=opc-tripwire,opc-engine-check,opc-away,
#   kind=ast,
#   comment=Fail-closed parser of the ONE declared Engine Room [[units]] registry (config/field_ownership.toml, X-12): validates non-empty [[units]], unique unit/timer names, manager in {system,user}, valid class, and required halt_class in {pause,run} on every timer-bearing row. | Validate the one unit registry. on_demand_job requires halt_class without requiring or synthesizing a timer; timer_job retains strict timer validation.,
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
        if unit_class == 'on_demand_job' and halt_class not in VALID_HALT_CLASSES:
            raise ValueError(f'{path}: units[{idx}] ({unit}) on_demand_job requires halt_class')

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
    """Minimal user environment (zero ambient interop env read or /run/WSL glob)."""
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


def _is_connection_refused(err: BaseException) -> bool:
    """Return True strictly when err (or a URLError's reason, never HTTPError) is ECONNREFUSED."""
    if isinstance(err, ConnectionRefusedError):
        return True
    if isinstance(err, OSError) and err.errno == errno.ECONNREFUSED:
        return True
    if isinstance(err, urllib.error.URLError) and not isinstance(err, urllib.error.HTTPError):
        reason = getattr(err, 'reason', None)
        if isinstance(reason, BaseException):
            return _is_connection_refused(reason)
    return False


def read_opencode_server_pid(cfg: Config) -> tuple[int | None, str]:
    """Read OpenCode server's own PID strictly from GET /api/info (no timeout, no swallow).

    Returns (pid, 'ok') on valid positive int PID, (None, 'not_running') strictly on
    ConnectionRefusedError / ECONNREFUSED, or (None, 'not known (<reason>)') on any
    password, HTTP, JSON, PID, or other transport/OS error.
    """
    try:
        password = read_opencode_password(cfg)
    except (OSError, ValueError) as err:
        return None, f'not known (opencode password unreadable: {err})'

    auth = 'Basic ' + base64.b64encode(f'opencode:{password}'.encode()).decode()
    rq = urllib.request.Request(
        cfg.opencode_base + '/api/info',
        method='GET',
        headers={'Authorization': auth, 'Accept': 'application/json'},
    )
    try:
        with urllib.request.urlopen(rq) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as err:
        return None, f'not known (HTTP {err.code}: {err.reason})'
    except (OSError, urllib.error.URLError, http.client.HTTPException, ValueError) as err:
        if _is_connection_refused(err):
            return None, 'not_running'
        return None, f'not known ({err})'

    try:
        info = json.loads(raw.decode('utf-8'))
    except ValueError as err:
        return None, f'not known (/api/info invalid JSON: {err})'
    if not isinstance(info, dict):
        return None, f'not known (/api/info returned non-object payload: {info!r})'
    pid = info.get('pid')
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return None, f'not known (/api/info returned invalid pid: {pid!r})'
    return pid, 'ok'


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
            'cgroup_errors': [],
            'witnesses': [],
            'unknown': [],
        }

    oc_pid, oc_detail = (read_opencode_server_pid(cfg) if opencode_pid_fn is None else opencode_pid_fn(cfg))
    if oc_pid is not None:
        oc_pid_status = 'ok'
    elif oc_detail == 'not_running':
        oc_pid_status = 'not_running'
    elif isinstance(oc_detail, str) and oc_detail.startswith('not known'):
        oc_pid_status = oc_detail
    else:
        oc_pid_status = f'not known ({oc_detail or "unknown error"})'

    spared_cgroups, cgroup_errors = _collect_spared_unit_cgroups(
        cfg,
        registry_path=registry_path,
        run_systemctl=run_systemctl,
    )

    exclusion_reasons: list[str] = []
    if oc_pid_status not in ('ok', 'not_running'):
        exclusion_reasons.append(f'OpenCode server PID unreadable: {oc_pid_status}')
    if cgroup_errors:
        exclusion_reasons.append('spared unit cgroups unreadable: ' + '; '.join(cgroup_errors))
    if exclusion_reasons:
        return {
            'status': 'not known',
            'skipped': True,
            'reason': '; '.join(exclusion_reasons),
            'host_pid': host_pid,
            'opencode_server_pid': oc_pid,
            'opencode_server_pid_status': oc_pid_status,
            'cgroup_errors': cgroup_errors,
            'witnesses': [],
            'unknown': [],
        }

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

    has_issue = (
        bool(unknown)
        or bool(cgroup_errors)
        or oc_pid_status not in ('ok', 'not_running')
        or any(w['status'].startswith('not known') for w in witnesses)
    )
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
#   comment=Interrupts active Claude turns (one host.interrupt_all call as cfg.uid inside oc-tripwire.service cgroup; zero retry loop), OpenCode active turns (GET /api/session/active + POST /interrupt), and records Neon as not_available without a fabricated interrupt.,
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
            'note': 'Neon interrupt is not available.',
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
#   comment=Reads ONLY the pinned ONE unit registry (config/field_ownership.toml, X-12; zero hand lists or runtime list-unit-files scans), queries LoadState+ActiveState via systemctl show (recording LoadState=not-found by name, never inactive), stops halt_class=='pause' .timers and freezes running matching .services across both system and user managers plus transient ordinary oc-pass-[0-9]* units (sparing oc-pass-recovery-*).,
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


# ----------------------------------------------------------------------------------------------- messages & notices

# @beacon[
#   id=oc-tripwire@fork_commands,
#   slice_labels=opc-tripwire,
#   kind=ast,
#   comment=Format the existing recovery fork and program-launch fork commands for Opus 5.6 at max effort without changing recovery authority or admission.,
# ]
def fork_commands(cfg: Config, incident_id: str) -> list[str]:
    oc = f'bash {cfg.repo}/scripts/oc.sh'
    title = f'Tripwire recovery {incident_id}'
    return [
        f'{oc} seat quick --fork-self --halt-recovery --model anthropic/claude-opus-5-6 --variant max '
        f'--row RESEARCH.diagnosis --title "{title}"   (past 65% of your window add --override-context)',
        f'{oc} seat quick --fork-self --halt-recovery --model anthropic/claude-opus-5-6 --variant max '
        f'--row FORKLIFT.seed_launch --title "{title} program"   (your own context low: the fork launches a '
        'recovery quick program whose worker is quick-opus56-max)',
    ]


def describe_sentinels(trips: list[dict]) -> list[str]:
    return [f"{t['path']} ({t['how']}, {t['at']})" for t in trips]


def _all_frozen_scopes(incident: dict[str, Any]) -> list[dict[str, Any]]:
    phases = incident.get('phases') or {}
    by_scope: dict[str, dict[str, Any]] = {}
    for key in ('freeze_scopes_1', 'freeze_scopes_2'):
        for item in (phases.get(key) or {}).get('scopes') or []:
            sp = item.get('scope')
            if sp:
                by_scope[sp] = item
    return list(by_scope.values())


def interrupted_sessions_from_incident(incident: dict[str, Any]) -> dict[str, list[str]]:
    """Extract all interrupted session ids per engine strictly from the incident record's interrupt phase."""
    phases = incident.get('phases') or {}
    inter = phases.get('interrupt') or incident.get('interrupts') or {}
    out: dict[str, list[str]] = {'claude': [], 'opencode': [], 'neon': []}
    for eng in ('claude', 'opencode', 'neon'):
        raw = (inter.get(eng) or {}).get('interrupted') or []
        ids: list[str] = []
        for entry in raw:
            if isinstance(entry, str) and entry:
                ids.append(entry)
            elif isinstance(entry, dict):
                sid = entry.get('execution_id') or entry.get('session') or entry.get('id')
                if isinstance(sid, str) and sid:
                    ids.append(sid)
        out[eng] = ids
    return out


# @beacon[
#   id=oc-tripwire@compose_messages,
#   slice_labels=opc-tripwire,
#   kind=ast,
#   comment=Formats popup and Manager trip notice from the durable incident WAL with Claude-only Opus 5.6 max --halt-recovery fork commands and a one-line non-Claude primary note (with --halt-recovery, naming no nonexistent tool); preserves DAN_WORDS verbatim and all recovery authority, recorded notice outcomes, per-scope freeze, X-13 mail gating and explicit skipped-stop evidence.,
# ]
def compose_messages(cfg: Config, incident: dict[str, Any]) -> tuple[str, str, str]:
    """Format recorded trip outcomes and current recovery commands, preserving Dan's quoted words."""
    iid, mode, drill = incident['id'], incident['mode'], cfg.drill
    phases = incident.get('phases') or {}
    scopes = _all_frozen_scopes(incident)
    frozen_scopes = [s for s in scopes if s.get('status') == 'frozen']
    stop_b = phases.get('stop_zone') or {}
    witnesses = stop_b.get('witnesses') or []
    stopped_b = [w for w in witnesses if w.get('status') == 'stopped']
    inter_ids = interrupted_sessions_from_incident(incident)
    inter_phase = phases.get('interrupt') or {}
    paused = phases.get('pause_timers') or {}
    stopped_timers = [f"{t['unit']} ({t['manager']})" for t in paused.get('stopped') or []]
    frozen_svcs = [f"{s['unit']} ({s['manager']})" for s in paused.get('frozen') or []]
    frozen_pass = [p['unit'] for p in paused.get('pass_units_frozen') or []]
    record = incident.get('record_path', '')
    md_record = record[:-5] + '.md' if record.endswith('.json') else record + '.md'
    sentinels = describe_sentinels(incident.get('trips') or [])
    zone = incident.get('zone') or []
    zone_desc = ', '.join(zone) if zone else 'the tripped zone'

    title = ('DRILL · ' if drill else '') + f'SENTINEL TRIPWIRE · {mode.upper()}'
    lines = []
    if drill:
        lines.append('THIS IS A DRILL. Nothing real was touched.')
    lines.append(f'{len(sentinels)} sentinel(s) went: ' + '; '.join(sentinels[:4]))
    if mode == 'halt':
        lines.append(
            f'Frozen: {len(frozen_scopes)} command scope(s), {len(stopped_b)} zone process(es). '
            f'Interrupted: {len(inter_ids["claude"])} Claude, {len(inter_ids["opencode"])} OpenCode '
            f'(Neon: {(inter_phase.get("neon") or {}).get("status", "not_available")}).'
        )
        if stopped_timers or frozen_svcs:
            lines.append('Timers/services paused: ' + ', '.join(stopped_timers + frozen_svcs))
    else:
        lines.append('OBSERVE mode: nothing was frozen or interrupted.')
    lines.append(f'Record: {record}')
    lines.append('Manager notice: check the incident record for its outcome.' if not drill else 'Drill: no Manager message was sent.')
    lines.append('Resume: oc.sh tripwire resume [--kill-pid P ...] [--force] · Off: oc.sh tripwire mode off')
    popup_text = crop('\n'.join(lines), 1400)

    m: list[str] = []
    if drill:
        m.append(
            '🧪 DRILL · SENTINEL TRIPWIRE. THIS IS A DRILL: it authorizes nothing. No restore, no resume, no fork, '
            'no launch fork. It is a sample of the real message; read it and do nothing.'
        )
    m.append(f'🚨 SENTINEL TRIPWIRE · {mode.upper()} · incident {iid}')
    m.append('Sentinels that went: ' + '; '.join(sentinels))
    if mode == 'halt':
        m.append(
            f'Route (a) halt stands: pre-trip running agent commands are frozen in their {len(frozen_scopes)} '
            f'oc-mem-*.scope(s) (parent engine-room-tools.slice stays unfrozen so new recovery commands run memory-capped); '
            f'ordinary non-recovery mail stays gated on halt.lock while tripwire notices and --halt-recovery sessions deliver.'
        )
        if frozen_scopes:
            scope_bits = [f"{s['name']} (pids {s.get('pids') or []})" for s in frozen_scopes]
            m.append('Frozen command scopes: ' + '; '.join(scope_bits))
        if stop_b.get('skipped'):
            if stop_b.get('host_error'):
                reason = stop_b['host_error']
                m.append(
                    f'processes working in {zone_desc} outside the tools slice were not stopped: '
                    f"the Claude host's identity could not be read ({reason})"
                )
            else:
                details: list[str] = []
                oc_status = stop_b.get('opencode_server_pid_status')
                if isinstance(oc_status, str) and oc_status.startswith('not known'):
                    details.append(f'OpenCode server PID {oc_status}')
                cg_errs = stop_b.get('cgroup_errors') or []
                if cg_errs:
                    details.append('unit cgroup reads failed: ' + '; '.join(str(e) for e in cg_errs))
                reason = '; '.join(details) if details else (stop_b.get('reason') or 'unknown error')
                m.append(
                    f'processes working in {zone_desc} outside the tools slice were not stopped: '
                    f'spared-process exclusions could not be read ({reason})'
                )
        else:
            if stopped_b:
                m.append(
                    'Zone processes stopped (SIGSTOP via pidfd): '
                    + '; '.join(f"PID {w['pid']} ({w.get('matched_path')})" for w in stopped_b)
                )
            else:
                m.append(f'Zone processes stopped outside tools slice: none in {zone_desc}.')
            if stop_b.get('unknown'):
                m.append(
                    'Zone processes with unreadable facts (not signalled): '
                    + '; '.join(f"PID {u.get('pid')} ({u.get('status')})" for u in stop_b['unknown'])
                )
            oc_status = stop_b.get('opencode_server_pid_status')
            if isinstance(oc_status, str) and oc_status.startswith('not known'):
                m.append(f'OpenCode server PID read failure: {oc_status}')
            if stop_b.get('cgroup_errors'):
                m.append(
                    'Spared unit cgroup read failures: '
                    + '; '.join(str(e) for e in stop_b['cgroup_errors'])
                )
        m.append(
            f'Interrupted turns: Claude ({len(inter_ids["claude"])}): {", ".join(inter_ids["claude"]) or "none"} · '
            f'OpenCode ({len(inter_ids["opencode"])}): {", ".join(inter_ids["opencode"]) or "none"} · '
            f'Neon: {(inter_phase.get("neon") or {}).get("status", "not_available")}'
        )
        for eng in ('claude', 'opencode'):
            err = (inter_phase.get(eng) or {}).get('error')
            if err:
                m.append(f'Interrupt warning ({eng}): not known ({err})')
        if paused.get('reason'):
            m.append(f'Timers pause status: not known ({paused["reason"]})')
        else:
            m.append(
                'Paused timers: ' + (', '.join(stopped_timers) or 'none active')
                + ' · Frozen pause services: ' + (', '.join(frozen_svcs) or 'none running')
                + ' · Frozen oc-pass units: ' + (', '.join(frozen_pass) or 'none running')
            )
            if paused.get('not_found'):
                nf = [f"{x['unit']} ({x['manager']})" for x in paused['not_found']]
                m.append('Timers reading LoadState=not-found: ' + ', '.join(nf))
    else:
        m.append('OBSERVE mode: NOTHING was frozen or interrupted. The deleter may still be running: check at once.')

    m.append(
        f'Incident record: {record} (and {md_record}). Commands that work while halted (Route (a), capped shell):\n'
        f'- Status: `oc.sh tripwire status`\n'
        f'- Backups & restore (side-folder or `--in-place` with owner stop/start): '
        f'`oc.sh backup status` · `oc.sh backup list` · `oc.sh backup restore`\n'
        f'- Close a stuck recovery worker: `oc.sh seat close <S>`\n'
        f'- Resume (watcher-owned; optional `--kill-pid P` for verified witnesses, `--force` to continue live zone witnesses): '
        f'`oc.sh tripwire resume [--kill-pid P ...] [--force]`\n'
        f'- Off switch: `oc.sh tripwire mode off`'
    )
    if not drill:
        m.append(
            f"Dan's standing ruling for a real trip ({FOLLOW_UP}): review this very carefully. Fork a worker, or "
            'launch a recovery quick program via a fork if your own context is low, using the current Opus 5.6 choice at max thinking. That worker is '
            'empowered, on Dan\'s standing authority, to do a careful reconnaissance; to restore deleted material '
            'from the 15-minute backups; to cross-check everything; to resume the frozen programs itself when, '
            'in its best judgment, that is reasonably safe; or to keep the halt until Dan returns.'
        )
        m.append('Fork: ' + fork_commands(cfg, iid)[0])
        m.append('Program-launch fork: ' + fork_commands(cfg, iid)[1])
        m.append(
            'Note: the fork commands above target a Claude role:primary; a non-Claude primary uses its own way '
            'of forking itself, with --halt-recovery.'
        )
        m.append(f"Dan's words ({FOLLOW_UP}):\n" + DAN_WORDS)
    else:
        m.append(
            f'(The real message adds Dan\'s standing ruling {FOLLOW_UP} verbatim, with the recovery fork '
            'commands for an Opus 5.6 max worker; a drill carries none of that authority.)'
        )
    return title, popup_text, '\n\n'.join(m)


def compose_resume_intent(cfg: Config, incident: dict[str, Any]) -> str:
    """Compose resume-intent notice (sent BEFORE any release): names requester, killed phase, and planned release targets ONLY."""
    _ = cfg
    iid = incident['id']
    rs = incident.get('resume_started') or {}
    rphases = incident.get('resume_phases') or {}
    phases = incident.get('phases') or {}
    requester = rs.get('requester') or 'not known (no_identity)'
    kill_results = (rphases.get('killed') or {}).get('results') or []
    killed_pids = {r['pid'] for r in kill_results if r.get('outcome') == 'killed'}

    witnesses = [
        w for w in ((phases.get('stop_zone') or {}).get('witnesses') or [])
        if w.get('pid') not in killed_pids and w.get('status') in ('planned', 'stopped')
    ]
    scopes = [s for s in _all_frozen_scopes(incident) if s.get('status') != 'already_gone']
    paused = phases.get('pause_timers') or {}
    pass_units = list(paused.get('pass_units_frozen') or []) + list(paused.get('planned_pass_units') or [])
    seen_p: set[str] = set()
    planned_pass = [p['unit'] for p in pass_units if p.get('unit') and not (p['unit'] in seen_p or seen_p.add(p['unit']))]

    seen_s: set[tuple[str, str]] = set()
    planned_svcs: list[str] = []
    for s in list(paused.get('frozen') or []) + list(paused.get('planned_services') or []):
        k = (str(s.get('manager')), str(s.get('unit')))
        if s.get('unit') and k not in seen_s:
            seen_s.add(k)
            planned_svcs.append(f"{s['unit']} ({s.get('manager')})")

    seen_t: set[tuple[str, str]] = set()
    planned_timers: list[str] = []
    for t in list(paused.get('stopped') or []) + list(paused.get('planned_timers') or []):
        k = (str(t.get('manager')), str(t.get('unit')))
        if t.get('unit') and k not in seen_t:
            seen_t.add(k)
            planned_timers.append(f"{t['unit']} ({t.get('manager')})")

    lines = [
        f'🔓 SENTINEL TRIPWIRE · RESUME INTENT · incident {iid}',
        f'Requested by: {requester} (force={bool(rs.get("force"))})',
        'Killed before release: ' + (
            '; '.join(f"PID {r['pid']} ({r['outcome']})" for r in kill_results) if kill_results else 'none'
        ),
        'Planned release attempts (no release has occurred yet; outcomes will follow in the resume-outcome notice):',
        '- Zone witnesses to attempt SIGCONT: ' + (
            '; '.join(f"PID {w['pid']} ({w.get('matched_path')})" for w in witnesses) if witnesses else 'none'
        ),
        '- Frozen oc-mem-*.scopes to attempt thaw: ' + (
            '; '.join(s.get('name') or os.path.basename(s.get('scope', '')) for s in scopes) if scopes else 'none'
        ),
        '- Frozen oc-pass-* units to attempt thaw: ' + (', '.join(planned_pass) if planned_pass else 'none'),
        '- Frozen pause-class .services to attempt thaw: ' + (', '.join(planned_svcs) if planned_svcs else 'none'),
        '- Stopped .timers to attempt start: ' + (', '.join(planned_timers) if planned_timers else 'none'),
    ]
    return '\n'.join(lines)


def compose_resume_outcome(cfg: Config, incident: dict[str, Any]) -> str:
    """Compose resume-outcome notice strictly from the incident record once all release phases finish (before halt.lock unlink)."""
    _ = cfg
    iid = incident['id']
    rs = incident.get('resume_started') or {}
    rphases = incident.get('resume_phases') or {}
    requester = rs.get('requester') or 'not known (no_identity)'

    cont_results = (rphases.get('continued') or {}).get('results') or []
    left_stopped = [r for r in cont_results if r.get('outcome') not in ('continued', 'killed', 'gone')]
    thawed_scopes = (rphases.get('thawed') or {}).get('scopes') or []
    thawed_pass = (rphases.get('units_thawed') or {}).get('units') or []
    tr = rphases.get('timers_restored') or {}
    svcs_thawed = tr.get('services_thawed') or []
    timers_started = tr.get('timers_started') or []
    inter_ids = interrupted_sessions_from_incident(incident)

    lines = [
        f'✅ SENTINEL TRIPWIRE · RESUME OUTCOME · incident {iid}',
        f'Requested by: {requester}',
        'Zone witness outcomes: ' + (
            '; '.join(f"PID {r.get('pid')}: {r.get('outcome')}" for r in cont_results) if cont_results else 'none'
        ),
    ]
    if left_stopped:
        lines.append(
            'Left stopped (manual check required): '
            + '; '.join(
                f"PID {r.get('pid')} ({r.get('matched_path') or 'unknown path'}): {r.get('outcome')}"
                for r in left_stopped
            )
        )
    lines.extend([
        'Frozen oc-mem-*.scope thaw outcomes: ' + (
            '; '.join(f"{s.get('name')}: {s.get('status')}" for s in thawed_scopes) if thawed_scopes else 'none'
        ),
        'Frozen oc-pass-* unit thaw outcomes: ' + (
            '; '.join(f"{u.get('unit')} ({u.get('manager')}): {u.get('status')}" for u in thawed_pass)
            if thawed_pass else 'none'
        ),
        'Frozen pause-class .service thaw outcomes: ' + (
            '; '.join(f"{s.get('unit')} ({s.get('manager')}): {s.get('status')}" for s in svcs_thawed)
            if svcs_thawed else 'none'
        ),
        'Stopped .timer start outcomes: ' + (
            '; '.join(f"{t.get('unit')} ({t.get('manager')}): {t.get('status')}" for t in timers_started)
            if timers_started else 'none'
        ),
        'Interrupted sessions from this incident (tell each to carry on as appropriate):',
        '- Claude: ' + (', '.join(inter_ids['claude']) if inter_ids['claude'] else 'none'),
        '- OpenCode: ' + (', '.join(inter_ids['opencode']) if inter_ids['opencode'] else 'none'),
        '- Neon: ' + (', '.join(inter_ids['neon']) if inter_ids['neon'] else 'none'),
    ])
    return '\n'.join(lines)


def popup(cfg: Config, title: str, text: str, *, interop_path: str = WSL_INIT_INTEROP) -> str:
    """Topmost Windows message box through powershell.exe gated strictly on /run/WSL/1_interop; skipped if absent."""
    if not os.path.exists(interop_path):
        return f'skipped ({interop_path} absent)'
    env = user_env(cfg)
    t = text.replace("'", "''")[:1500]
    tt = title.replace("'", "''")[:120]
    ps = f"[void](New-Object -ComObject WScript.Shell).Popup('{t}', 0, '{tt}', 0x1000 + 0x30)"
    kw: dict[str, Any] = {}
    if os.getuid() == 0 and cfg.uid != 0:
        kw = {'user': cfg.uid, 'group': cfg.gid, 'extra_groups': os.getgrouplist(cfg.user, cfg.gid)}
    try:
        subprocess.Popen(
            [cfg.powershell, '-NoProfile', '-WindowStyle', 'Hidden', '-Command', ps],
            env=env,
            cwd='/',
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            **kw,
        )
        return 'shown'
    except OSError as error:
        return f'failed: {error}'


# ----------------------------------------------------------------------------------------------- user-context store verbs

def _ensure_repo_scripts_on_path(cfg: Config | None = None) -> None:
    """Ensure repo/snapshot scripts/ is importable ONLY inside user-context store CLI verbs (never in root watcher)."""
    candidates = [HERE]
    if cfg is not None and cfg.repo:
        candidates.append(os.path.join(cfg.repo, 'scripts'))
    for c in candidates:
        if os.path.isdir(c) and c not in sys.path:
            sys.path.insert(0, c)


def peers_json(cfg: Config, *, store: Any = None, store_path: str | Path | None = None) -> list[dict[str, Any]]:
    """Read open sessions from Room (live=False) strictly in user context; lazy-imports Store and Room."""
    _ensure_repo_scripts_on_path(cfg)
    from engine.room import Room
    from engine.store import Store

    owned = store is None
    target_store = Store.open(store_path) if owned else store
    try:
        ans = Room(target_store).running_sessions(live=False)
        if not ans.get('ok'):
            raise RuntimeError(f"Room.running_sessions failed: {ans.get('code')}: {ans.get('message')}")
        out: list[dict[str, Any]] = []
        for row in ans.get('items') or []:
            out.append({
                'id': row.get('id'),
                'engine': row.get('engine'),
                'role': row.get('role'),
                'program': row.get('program'),
                'seat': row.get('seat'),
                'socket': row.get('socket'),
                'pid': row.get('pid'),
                'pid_start': row.get('pid_start'),
                'boot_id': row.get('boot_id'),
                'process': row.get('process'),
            })
        return out
    finally:
        if owned:
            target_store.close()


# @beacon[
#   id=oc-tripwire@notify_incident,
#   slice_labels=opc-tripwire,opc-mail,opc-away,
#   kind=ast,
#   comment=Declare the existing trip, resume-intent and resume-outcome notices as explicit emergencies through the shared Mail mint, retaining incident keys and returning the actual stored key.,
# ]
def notify_incident(
    cfg: Config,
    incident_id: str,
    kind: str,
    *,
    store: Any = None,
    store_path: str | Path | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Send attested job:oc-tripwire Mail notice (trip | resume-intent | resume-outcome) via Mail.send."""
    if kind not in ('trip', 'resume-intent', 'resume-outcome'):
        raise ValueError(f'invalid notify kind {kind!r}; expected trip, resume-intent, or resume-outcome')
    inc_path = os.path.join(cfg.state_dir, 'incidents', f'{incident_id}.json')
    incident = read_json_strict(inc_path)
    if not isinstance(incident, dict) or incident.get('id') != incident_id:
        raise ValueError(f'{inc_path}: incident record id mismatch for {incident_id!r}')
    if kind == 'trip':
        key = f'tripwire:{incident_id}'
        _, _, body = compose_messages(cfg, incident)
    elif kind == 'resume-intent':
        key = f'tripwire-resume:{incident_id}'
        body = compose_resume_intent(cfg, incident)
    else:
        key = f'tripwire-resume-outcome:{incident_id}'
        body = compose_resume_outcome(cfg, incident)

    _ensure_repo_scripts_on_path(cfg)
    from engine.msg.store import Mail
    from engine.store import Store

    owned = store is None
    target_store = Store.open(store_path) if owned else store
    try:
        row, created = Mail(target_store).send(
            kind='notice',
            to='role:primary',
            delivery='steer',
            emergency=True,
            wake='now',
            key=key,
            body=body,
            attested_actor=True,
            act='notice',
            env=env,
        )
        return {'id': row['id'], 'key': row['key'], 'created': bool(created)}
    finally:
        if owned:
            target_store.close()


# @beacon[
#   id=oc-tripwire@completed_pass_notice,
#   slice_labels=opc-tripwire,opc-stores,
#   kind=ast,
#   comment=User-context completed-pass all-clear verb (`oc.sh tripwire _completed-pass`, Design §3.15.4): lazy-imports I-3/Store/Room/UnitNotices (zero top-level imports), attests job:oc-tripwire with act 'notice' via attested_unit + load_non_session_actors, checks Room.over(store).unit_notice('system', 'oc-tripwire.service'), commits UnitNotices.completed_pass inside store.write(('state', 'supervision')) strictly when meaning == 'fault', returns clean noop on not_found or non-fault, and propagates attestation/read/write errors loudly.,
# ]
def completed_pass_notice(
    cfg: Config,
    *,
    store: Any = None,
    store_path: str | Path | None = None,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Commit UnitNotices.completed_pass for oc-tripwire.service in user context when a fault head is open."""
    _ensure_repo_scripts_on_path(cfg)
    from engine.identity import IdentityRefused, attested_unit, load_non_session_actors
    from engine.room import Room
    from engine.store import Store
    from engine.supervision import UnitNotices

    eff_env = os.environ if env is None else env
    kind, bare_unit = attested_unit(environ=eff_env)
    actor_id = f'{kind}:{bare_unit}'
    unit_name = f'{bare_unit}.service'
    if actor_id != 'job:oc-tripwire' or unit_name != 'oc-tripwire.service':
        raise IdentityRefused(
            'not_attested',
            f'completed_pass requires job:oc-tripwire (oc-tripwire.service), got {actor_id!r}',
        )
    actors = load_non_session_actors()
    row = actors.get(unit_name)
    if row is None or 'notice' not in row.get('acts', ()):
        raise IdentityRefused(
            'act_not_listed',
            f"{actor_id} does not list act 'notice' in config/field_ownership.toml",
        )

    owned = store is None
    target_store = Store.open(store_path) if owned else store
    try:
        notice_ans = Room.over(target_store).unit_notice('system', 'oc-tripwire.service')
        if not notice_ans.get('ok'):
            if notice_ans.get('code') == 'not_found':
                return {'ok': True, 'published': False, 'action': 'noop', 'unit': 'oc-tripwire.service'}
            raise RuntimeError(
                f"supervision unit_notice read failed: {notice_ans.get('code')}: {notice_ans.get('message')}"
            )
        if (notice_ans.get('data') or {}).get('meaning') != 'fault':
            return {'ok': True, 'published': False, 'action': 'noop', 'unit': 'oc-tripwire.service'}
        raw_inv = eff_env.get('INVOCATION_ID')
        invocation_id = raw_inv.strip() if isinstance(raw_inv, str) and raw_inv.strip() else None
        with target_store.write(('state', 'supervision')) as tx:
            res = UnitNotices.completed_pass(
                tx,
                {
                    'manager': 'system',
                    'unit': 'oc-tripwire.service',
                    'meaning': 'all_clear',
                    'reason': 'completed_pass',
                    'source': 'completed_pass',
                    'sender': 'job:oc-tripwire',
                    'invocation_id': invocation_id,
                    'observed_at': time.time(),
                },
            )
        return {'ok': True, **res}
    finally:
        if owned:
            target_store.close()


# ----------------------------------------------------------------------------------------------- sd_notify & flock

def sd_notify(state: str, *, notify_socket: str | None = None) -> bool:
    """Send one systemd sd_notify datagram over NOTIFY_SOCKET (stdlib-only, handles @abstract sockets)."""
    addr = notify_socket if notify_socket is not None else os.environ.get('NOTIFY_SOCKET')
    if not addr:
        return False
    target: Any = ('\0' + addr[1:]) if addr.startswith('@') else addr
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.sendto(state.encode('utf-8'), target)
    return True


class _TripwireLock:
    """Process- and crash-safe flock on <state_dir>/tripwire.lock serializing trip, startup, and resume."""

    def __init__(self, path: str):
        self.path = path
        self._fp: Any = None

    def __enter__(self) -> '_TripwireLock':
        os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        self._fp = open(self.path, 'a+', encoding='utf-8')
        fcntl.flock(self._fp.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, *_exc: Any) -> None:
        if self._fp is not None:
            try:
                fcntl.flock(self._fp.fileno(), fcntl.LOCK_UN)
            finally:
                self._fp.close()
                self._fp = None


def _rebind_and_signal(
    witness: dict[str, Any],
    sig: int,
    *,
    proc_root: Path,
    boot_id_path: Path,
    pidfd_open_fn: Callable[[int], int] = os.pidfd_open,
    pidfd_send_signal_fn: Callable[[int, int], None] = pidfd_send_signal,
    close_fd_fn: Callable[[int], None] = os.close,
    read_fdinfo_pid_fn: Callable[..., int | None] = read_fdinfo_pid,
) -> tuple[str, str | None]:
    """Re-bind one recorded I-9 witness via fresh pidfd_open + read_process before signalling.

    Returns (outcome, reason):
      - 'killed' / 'continued' on verified live match and signal sent
      - 'gone' on vanished process, PID reuse, or different boot
      - 'not known (not signalled)' on any unreadable fact (NEVER signalled, even with --force)
    """
    pid = witness.get('pid')
    pid_start = witness.get('pid_start')
    boot_id = witness.get('boot_id')
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0 or pid_start is None or not boot_id:
        return 'not known (not signalled)', 'incomplete recorded witness'

    try:
        fd = pidfd_open_fn(pid)
    except (ProcessLookupError, FileNotFoundError):
        return 'gone', None
    except OSError as err:
        if err.errno == errno.ESRCH:
            return 'gone', None
        return 'not known (not signalled)', f'pidfd_open: {err}'

    try:
        try:
            fd_pid_1 = read_fdinfo_pid_fn(fd, proc_root=proc_root)
        except OSError as err:
            return 'not known (not signalled)', f'fdinfo: {err}'
        if fd_pid_1 != pid:
            return 'gone', None

        state = read_process(pid, pid_start, boot_id, proc=proc_root, boot_id_path=boot_id_path)
        if state == 'gone':
            return 'gone', None
        if state != 'alive':
            return 'not known (not signalled)', 'I-9 witness state is not known'

        try:
            fd_pid_2 = read_fdinfo_pid_fn(fd, proc_root=proc_root)
        except OSError as err:
            return 'not known (not signalled)', f'fdinfo recheck: {err}'
        if fd_pid_2 != pid:
            return 'gone', None

        try:
            pidfd_send_signal_fn(fd, sig)
        except ProcessLookupError:
            return 'gone', None
        except OSError as err:
            if err.errno == errno.ESRCH:
                return 'gone', None
            return 'not known (not signalled)', f'signal failed: {err}'
        return ('killed' if sig == signal.SIGKILL else 'continued'), None
    finally:
        close_fd_fn(fd)


def _check_witness_alive(
    witness: dict[str, Any],
    *,
    proc_root: Path,
    boot_id_path: Path,
    pidfd_open_fn: Callable[[int], int] = os.pidfd_open,
    close_fd_fn: Callable[[int], None] = os.close,
    read_fdinfo_pid_fn: Callable[..., int | None] = read_fdinfo_pid,
) -> str:
    """Re-bind via fresh pidfd_open + I-9 read_process without signalling; returns 'alive' | 'gone' | 'not known'."""
    pid = witness.get('pid')
    pid_start = witness.get('pid_start')
    boot_id = witness.get('boot_id')
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0 or pid_start is None or not boot_id:
        return 'not known'
    try:
        fd = pidfd_open_fn(pid)
    except (ProcessLookupError, FileNotFoundError):
        return 'gone'
    except OSError as err:
        return 'gone' if err.errno == errno.ESRCH else 'not known'
    try:
        try:
            if read_fdinfo_pid_fn(fd, proc_root=proc_root) != pid:
                return 'gone'
        except OSError:
            return 'not known'
        return read_process(pid, pid_start, boot_id, proc=proc_root, boot_id_path=boot_id_path)
    finally:
        close_fd_fn(fd)


# ----------------------------------------------------------------------------------------------- the watcher

class Watcher:
    """Type=notify inotify watcher with flock-serialized durable WAL for halt, startup completion, and resume."""

    def __init__(
        self,
        cfg: Config,
        *,
        cgroup_root: str | Path = '/sys/fs/cgroup',
        proc_root: str | Path = '/proc',
        boot_id_path: str | Path = Path('/proc/sys/kernel/random/boot_id'),
        registry_path: str | Path | None = None,
        run_systemctl: Callable[..., subprocess.CompletedProcess] | None = None,
        run_user_fn: Callable[..., subprocess.CompletedProcess] | None = None,
        host_peer_fn: Callable[[Config], tuple[int | None, str | None]] | None = None,
        opencode_pid_fn: Callable[[Config], tuple[int | None, str | None]] | None = None,
        notify_cmd_fn: Callable[[Config, str, str], dict[str, Any]] | None = None,
        peers_cmd_fn: Callable[[Config], list[dict[str, Any]]] | None = None,
        completed_pass_cmd_fn: Callable[[Config], dict[str, Any]] | None = None,
        sd_notify_fn: Callable[[str], Any] = sd_notify,
        pidfd_open_fn: Callable[[int], int] = os.pidfd_open,
        pidfd_send_signal_fn: Callable[[int, int], None] = pidfd_send_signal,
        close_fd_fn: Callable[[int], None] = os.close,
        read_fdinfo_pid_fn: Callable[..., int | None] = read_fdinfo_pid,
        on_freeze_write: Callable[[Path, str], None] | None = None,
        wait_cgroup_event: Callable[[int], None] | None = None,
        own_pids: set[int] | None = None,
    ):
        self.cfg = cfg
        self.incidents_dir = os.path.join(cfg.state_dir, 'incidents')
        self.trips_dir = os.path.join(cfg.state_dir, 'trips')
        self.resume_dir = os.path.join(cfg.state_dir, 'resume')
        os.makedirs(self.incidents_dir, exist_ok=True)
        os.makedirs(self.trips_dir, exist_ok=True)
        os.makedirs(self.resume_dir, exist_ok=True)
        self.log = Log(cfg.state_dir)
        self.ino = Inotify()
        self.wds: dict[int, str] = {}
        self.paths: dict[str, int] = {}
        self.roles: dict[str, set] = {}
        self.popped = False
        self.config_dir = os.path.dirname(os.path.abspath(cfg.path))

        self.cgroup_root = Path(cgroup_root)
        self.proc_root = Path(proc_root)
        self.boot_id_path = Path(boot_id_path)
        self.registry_path = registry_path
        self.run_systemctl = run_systemctl
        self.run_user_fn = run_user_fn
        self.host_peer_fn = host_peer_fn
        self.opencode_pid_fn = opencode_pid_fn
        self.notify_cmd_fn = notify_cmd_fn
        self.peers_cmd_fn = peers_cmd_fn
        self.completed_pass_cmd_fn = completed_pass_cmd_fn
        self.sd_notify_fn = sd_notify_fn
        self.pidfd_open_fn = pidfd_open_fn
        self.pidfd_send_signal_fn = pidfd_send_signal_fn
        self.close_fd_fn = close_fd_fn
        self.read_fdinfo_pid_fn = read_fdinfo_pid_fn
        self.on_freeze_write = on_freeze_write
        self.wait_cgroup_event = wait_cgroup_event
        self.own_pids = own_pids
        self._resuming_in_process = False
        self._iid_seq = 0

    def close(self) -> None:
        self.ino.close()

    # -- arming
    def desired(self) -> dict[str, tuple[int, set]]:
        want: dict[str, tuple[int, set]] = {}

        def add(path: str, mask: int, role: tuple[str, str]) -> None:
            m, roles = want.get(path, (0, set()))
            want[path] = (m | mask, roles | {role})

        add(self.config_dir, IN_CLOSE_WRITE | IN_MOVED_TO | IN_ONLYDIR, ('config', self.config_dir))
        add(self.trips_dir, INBOX_MASK, ('inbox', self.trips_dir))
        add(self.resume_dir, INBOX_MASK, ('resume', self.resume_dir))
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
        """Arm every configured folder, sentinel, pending ancestor, config dir, trips/, and resume/.

        Raises loudly naming the path on any OSError (never silently skipping an unwatched folder).
        """
        want = self.desired()
        for path in [p for p in self.paths if p not in want]:
            self.ino.rm(self.paths[path])
            self.wds.pop(self.paths.pop(path), None)
            self.roles.pop(path, None)
        for path, (mask, roles) in want.items():
            try:
                wd = self.ino.add(path, mask)
            except OSError as err:
                raise RuntimeError(f'failed to arm inotify watch on {path}: {err}') from err
            old = self.paths.get(path)
            if old is not None and old != wd:
                self.wds.pop(old, None)
            self.paths[path] = wd
            self.wds[wd] = path
            self.roles[path] = roles

    # -- user-context notify & peers subprocesses (inside oc-tripwire.service cgroup)
    def _run_notify(self, iid: str, kind: str) -> dict[str, Any]:
        if self.notify_cmd_fn is not None:
            return self.notify_cmd_fn(self.cfg, iid, kind)
        runner = run_as_user if self.run_user_fn is None else self.run_user_fn
        argv = [
            '/bin/bash',
            os.path.join(self.cfg.repo, 'scripts', 'oc.sh'),
            'tripwire',
            '--config',
            self.cfg.path,
            'notify',
            iid,
            '--kind',
            kind,
        ]
        try:
            r = runner(self.cfg, argv)
        except (OSError, subprocess.SubprocessError) as err:
            return {'ok': False, 'exit': -1, 'error': crop(str(err), 300)}
        if r.returncode != 0:
            err = crop((r.stderr or r.stdout).strip(), 300) or f'exit {r.returncode}'
            return {'ok': False, 'exit': r.returncode, 'error': err}
        try:
            data = json.loads(r.stdout.strip())
            if not isinstance(data, dict) or 'id' not in data:
                return {'ok': False, 'exit': r.returncode, 'error': f'unexpected notify output: {crop(r.stdout, 200)}'}
            return {'ok': True, 'exit': 0, 'message_id': data['id'], 'key': data.get('key'), 'created': data.get('created')}
        except ValueError as err:
            return {'ok': False, 'exit': r.returncode, 'error': f'invalid JSON from notify: {err}'}

    def _run_peers(self) -> dict[str, Any]:
        if self.peers_cmd_fn is not None:
            try:
                return {'status': 'done', 'sessions': self.peers_cmd_fn(self.cfg)}
            except Exception as err:  # noqa: BLE001
                return {'status': 'not known', 'error': crop(str(err), 300), 'sessions': []}
        runner = run_as_user if self.run_user_fn is None else self.run_user_fn
        argv = [
            '/bin/bash',
            os.path.join(self.cfg.repo, 'scripts', 'oc.sh'),
            'tripwire',
            '--config',
            self.cfg.path,
            'peers',
            '--json',
        ]
        try:
            r = runner(self.cfg, argv)
            if r.returncode != 0:
                return {'status': 'not known', 'error': crop((r.stderr or r.stdout).strip(), 300), 'sessions': []}
            return {'status': 'done', 'sessions': json.loads(r.stdout)}
        except (OSError, subprocess.SubprocessError, ValueError) as err:
            return {'status': 'not known', 'error': crop(str(err), 300), 'sessions': []}

    def _run_completed_pass(self) -> dict[str, Any]:
        if self.completed_pass_cmd_fn is not None:
            return self.completed_pass_cmd_fn(self.cfg)
        runner = run_as_user if self.run_user_fn is None else self.run_user_fn
        raw_inv = os.environ.get('INVOCATION_ID')
        forwarded = {'INVOCATION_ID': raw_inv} if isinstance(raw_inv, str) and raw_inv.strip() else None
        argv = [
            '/bin/bash',
            os.path.join(self.cfg.repo, 'scripts', 'oc.sh'),
            'tripwire',
            '--config',
            self.cfg.path,
            '_completed-pass',
        ]
        try:
            r = runner(self.cfg, argv, extra_env=forwarded)
        except (OSError, subprocess.SubprocessError) as err:
            return {'ok': False, 'exit': -1, 'error': crop(str(err), 300)}
        if r.returncode != 0:
            err = crop((r.stderr or r.stdout).strip(), 300) or f'exit {r.returncode}'
            return {'ok': False, 'exit': r.returncode, 'error': err}
        try:
            data = json.loads(r.stdout.strip())
            if not isinstance(data, dict):
                return {'ok': False, 'exit': r.returncode, 'error': f'unexpected _completed-pass output: {crop(r.stdout, 200)}'}
            return {'ok': True, 'exit': 0, **data}
        except ValueError as err:
            return {'ok': False, 'exit': r.returncode, 'error': f'invalid JSON from _completed-pass: {err}'}

    # -- startup completion & main loop
    def complete_startup(self) -> None:
        """Complete unfinished halt phases on startup (stopping NOTHING if resume_started exists) and drain resume/."""
        with _TripwireLock(self.cfg.lock_path):
            halt_state, active_iid, halt_meta = read_halt_lock_file(self.cfg.halt_lock_path)
            if halt_state == 'active' and active_iid and not self.cfg.drill:
                inc_path = (halt_meta or {}).get('record') or os.path.join(self.incidents_dir, f'{active_iid}.json')
                try:
                    inc = read_json_strict(inc_path)
                except (OSError, ValueError) as err:
                    self.log(f'startup halt {active_iid}: incident record unreadable ({err})')
                else:
                    if 'resume_started' in inc:
                        self.log(f'startup halt {active_iid}: resume_started already recorded; stopping nothing')
                    else:
                        self.log(f'startup halt {active_iid}: completing unfinished halt phases')
                        self._complete_halt_phases(inc, startup_recovery=True)
            elif halt_state == 'unreadable':
                self.log(f'startup: {self.cfg.halt_lock_path} is unreadable (fail-closed)')

        self.drain_resume_inbox()

    def drain_resume_inbox(self) -> None:
        """Process every queued request file in resume/ in sorted filename order."""
        try:
            names = sorted(n for n in os.listdir(self.resume_dir) if n.endswith('.json') and not n.startswith('.'))
        except OSError as err:
            self.log(f'cannot list resume inbox {self.resume_dir}: {err}')
            return
        for name in names:
            req_path = os.path.join(self.resume_dir, name)
            if os.path.exists(req_path):
                self.resume_requested(req_path)

    # @beacon[
    #   id=oc-tripwire@Watcher.run,
    #   slice_labels=opc-tripwire,
    #   kind=ast,
    #   comment=Type=notify main loop: arms inotify (fail-loud on OSError), completes crash-left halt phases under tripwire.lock (stopping nothing if resume_started), drains resume/, emits READY=1, invokes user-context _completed-pass once after the first clean pass post-READY=1 (skipping in drill; logging loudly and withholding WATCHDOG=1 on failure without marking checked), and wakes every 60 s quiet pass to emit WATCHDOG=1 from main thread.,
    # ]
    def run(self, *, max_passes: int | None = None) -> None:
        self.rearm()
        self.complete_startup()
        armed = sum(1 for f in self.cfg.folders if os.path.exists(self.cfg.sentinel(f)))
        self.log(
            f'armed · mode {self.cfg.mode} · {armed}/{len(self.cfg.folders)} sentinels present · '
            f'{len(self.wds)} watches · pid {os.getpid()}'
        )
        self.sd_notify_fn('READY=1')
        all_clear_checked = False
        passes = 0
        while max_passes is None or passes < max_passes:
            events = self.ino.read(QUIET_WAKE_S)
            if events:
                self.handle(events, time.time())
            watchdog_ok = True
            if not all_clear_checked and not self.cfg.drill:
                res = self._run_completed_pass()
                if res.get('ok'):
                    all_clear_checked = True
                else:
                    self.log(f'completed-pass all-clear check failed: {res.get("error") or res}')
                    watchdog_ok = False
            if watchdog_ok:
                self.sd_notify_fn('WATCHDOG=1')
            passes += 1

    def handle(self, events: list[tuple[int, int, str]], at: float) -> None:
        trips: list[dict[str, Any]] = []
        resume_files: list[str] = []
        structural, reload = False, False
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
                    trips.append(
                        self.trip_entry(
                            self.cfg.sentinel(folder),
                            'deleted' if mask & IN_DELETE else 'moved away',
                            at,
                        )
                    )
                elif kind == 'folder' and not name and mask & (IN_DELETE_SELF | IN_MOVE_SELF):
                    trips.append(
                        self.trip_entry(
                            folder,
                            'its folder deleted' if mask & IN_DELETE_SELF else 'its folder moved away',
                            at,
                        )
                    )
                    structural = True
                elif kind == 'folder' and name == self.cfg.name and mask & (IN_CREATE | IN_MOVED_TO):
                    structural = True
                elif kind == 'sentinel' and mask & (IN_DELETE_SELF | IN_MOVE_SELF):
                    structural = True
                elif kind == 'pending' and mask & (IN_CREATE | IN_MOVED_TO | IN_DELETE_SELF | IN_MOVE_SELF):
                    structural = True
                elif kind == 'inbox' and name and not name.startswith('.') and mask & (IN_CLOSE_WRITE | IN_MOVED_TO):
                    note_path = os.path.join(path, name)
                    try:
                        note = read_json_strict(note_path)
                        if not isinstance(note, dict):
                            raise ValueError('trip note must be a JSON object')
                    except (OSError, ValueError) as err:
                        self.log(f'trip inbox entry unreadable ({note_path}): {err}')
                        continue
                    reason = crop(str(note.get('reason') or 'no reason'), 200)
                    how = (
                        f"{reason} (seen by the {note['source']} watcher)"
                        if note.get('source')
                        else f'tripped by hand: {reason}'
                    )
                    trips.append(
                        self.trip_entry(
                            note.get('path') or note_path,
                            how,
                            at,
                            zone=note.get('zone'),
                        )
                    )
                elif kind == 'resume' and name and name.endswith('.json') and not name.startswith('.') and mask & (IN_CLOSE_WRITE | IN_MOVED_TO):
                    resume_files.append(os.path.join(path, name))
                elif kind == 'config' and name == os.path.basename(self.cfg.path):
                    reload = True
        if trips:
            self.trip(trips)
        if resume_files:
            for rf in sorted(set(resume_files)):
                if os.path.exists(rf):
                    self.resume_requested(rf)
            self.drain_resume_inbox()
        if reload:
            try:
                cfg = load_config(self.cfg.path)
                if self.cfg.drill and not cfg.drill:
                    raise ValueError('a drill watcher never loads a non-drill config')
                old, self.cfg = self.cfg.mode, cfg
                self.log(f'config reloaded · mode {old} → {cfg.mode}')
                structural = True
            except (OSError, ValueError, tomllib.TOMLDecodeError) as error:
                self.log(f'config reload refused, keeping mode {self.cfg.mode}: {error}')
        if structural:
            self.rearm()

    def trip_entry(self, path: str, how: str, at: float, zone: list | None = None) -> dict[str, Any]:
        folder = os.path.dirname(path) if os.path.basename(path) in (self.cfg.name, self.cfg.windows_name) else path
        return {'path': path, 'folder': folder, 'how': how, 'at': now_iso(at), 'at_epoch': at, 'zone': zone}

    def zone_for(self, trips: list[dict[str, Any]]) -> list[str]:
        zone: set[str] = set()
        for t in trips:
            for z in t.get('zone') or [t['folder']]:
                zone.add(z)
                zone.update(
                    f for f in self.cfg.folders + self.cfg.windows_folders
                    if z.startswith(f.rstrip('/') + '/')
                )
        return sorted(zone)

    def _mint_incident_id(self, at_epoch: float) -> str:
        base = stamp(at_epoch)
        candidate = base
        while os.path.exists(os.path.join(self.incidents_dir, f'{candidate}.json')):
            self._iid_seq += 1
            candidate = f'{base}-{self._iid_seq}'
        return candidate

    def _complete_halt_phases(self, incident: dict[str, Any], *, startup_recovery: bool = False) -> None:
        """Execute every unfinished halt phase synchronously in strict durable WAL order; record Neon as not_available."""
        cfg = self.cfg
        phases = incident.setdefault('phases', {})
        zone = incident.get('zone') or []

        if incident['mode'] == 'halt':
            # Phase 1: freeze_scopes pass 1
            if (phases.get('freeze_scopes_1') or {}).get('status') != 'done':
                if cfg.drill:
                    f1: dict[str, Any] = {'status': 'done', 'drill': True, 'scopes': [], 'errors': []}
                else:
                    f1 = freeze_scopes(
                        cgroup_root=self.cgroup_root,
                        on_freeze_write=self.on_freeze_write,
                        wait_cgroup_event=self.wait_cgroup_event,
                    )
                phases['freeze_scopes_1'] = {**f1, 'at': now_iso()}
                self.save(incident)

            # Phase 2: stop_zone (connect-first SO_PEERCRED + pidfd_open-first + planned persisted before SIGSTOP)
            sz_prev = phases.get('stop_zone') or {}
            if sz_prev.get('status') != 'done':
                if startup_recovery and sz_prev.get('witnesses'):
                    # Crash mid-freeze: re-bind and SIGSTOP any witness left 'planned'
                    for w in sz_prev['witnesses']:
                        if w.get('status') == 'planned':
                            outcome, reason = _rebind_and_signal(
                                w,
                                signal.SIGSTOP,
                                proc_root=self.proc_root,
                                boot_id_path=self.boot_id_path,
                                pidfd_open_fn=self.pidfd_open_fn,
                                pidfd_send_signal_fn=self.pidfd_send_signal_fn,
                                close_fd_fn=self.close_fd_fn,
                                read_fdinfo_pid_fn=self.read_fdinfo_pid_fn,
                            )
                            w['status'] = 'stopped' if outcome == 'continued' else (
                                'gone' if outcome == 'gone' else f'not known ({reason})'
                            )
                            self.save(incident)
                    sz_prev['status'] = 'done'
                    phases['stop_zone'] = sz_prev
                    self.save(incident)
                else:
                    live_witnesses: list[dict[str, Any]] = []
                    phases['stop_zone'] = {'status': 'pending', 'witnesses': live_witnesses}

                    def _on_zone_plan(entry: dict[str, Any]) -> None:
                        live_witnesses.append(entry)
                        phases['stop_zone'] = {'status': 'pending', 'witnesses': list(live_witnesses)}
                        self.save(incident)

                    def _on_zone_update(_entry: dict[str, Any]) -> None:
                        phases['stop_zone'] = {'status': 'pending', 'witnesses': list(live_witnesses)}
                        self.save(incident)

                    sz = stop_zone(
                        cfg,
                        zone,
                        own_pids=self.own_pids,
                        registry_path=self.registry_path,
                        proc_root=self.proc_root,
                        boot_id_path=self.boot_id_path,
                        run_systemctl=self.run_systemctl,
                        host_peer_fn=self.host_peer_fn,
                        opencode_pid_fn=self.opencode_pid_fn,
                        pidfd_open_fn=self.pidfd_open_fn,
                        pidfd_send_signal_fn=self.pidfd_send_signal_fn,
                        close_fd_fn=self.close_fd_fn,
                        read_fdinfo_pid_fn=self.read_fdinfo_pid_fn,
                        on_plan=_on_zone_plan,
                        on_update=_on_zone_update,
                    )
                    phases['stop_zone'] = {**sz, 'at': now_iso()}
                    self.save(incident)

            # Phase 3: pause_timers (ONE unit registry, planned persisted before stop/freeze)
            if (phases.get('pause_timers') or {}).get('status') != 'done':
                def _on_timers_plan(planned: dict[str, Any]) -> None:
                    phases['pause_timers'] = dict(planned)
                    self.save(incident)

                pt = pause_timers(
                    cfg,
                    dry_run=cfg.drill,
                    registry_path=self.registry_path,
                    run_systemctl=self.run_systemctl,
                    on_plan=_on_timers_plan,
                )
                phases['pause_timers'] = {**pt, 'at': now_iso()}
                self.save(incident)

            # Phase 4: interrupt active turns
            if (phases.get('interrupt') or {}).get('status') != 'done':
                if cfg.interrupt_turns:
                    inter = interrupt_turns(cfg, incident['id'], run_user_fn=self.run_user_fn)
                    phases['interrupt'] = {'status': 'done', 'at': now_iso(), **inter}
                else:
                    phases['interrupt'] = {
                        'status': 'skipped',
                        'at': now_iso(),
                        'claude': {'status': 'skipped', 'interrupted': [], 'errors': []},
                        'opencode': {'status': 'skipped', 'interrupted': [], 'errors': []},
                        'neon': {'status': 'not_available', 'interrupted': [], 'note': 'Neon interrupt is not available.'},
                    }
                self.save(incident)

            # Phase 5: freeze_scopes pass 2 (catches any scope spawned during interrupt, BEFORE notice)
            if (phases.get('freeze_scopes_2') or {}).get('status') != 'done':
                if cfg.drill:
                    f2: dict[str, Any] = {'status': 'done', 'drill': True, 'scopes': [], 'errors': []}
                else:
                    already = {
                        s['scope']: s
                        for s in (phases.get('freeze_scopes_1') or {}).get('scopes') or []
                        if s.get('scope')
                    }
                    f2 = freeze_scopes(
                        cgroup_root=self.cgroup_root,
                        already=already,
                        on_freeze_write=self.on_freeze_write,
                        wait_cgroup_event=self.wait_cgroup_event,
                    )
                phases['freeze_scopes_2'] = {**f2, 'at': now_iso()}
                self.save(incident)
        else:
            for pname in ('freeze_scopes_1', 'stop_zone', 'pause_timers', 'interrupt', 'freeze_scopes_2'):
                if (phases.get(pname) or {}).get('status') == 'pending':
                    phases[pname] = {'status': 'skipped', 'reason': 'observe mode', 'at': now_iso()}
            self.save(incident)

        # Optional informational peer snapshot (never blocks notice)
        if not cfg.drill and 'peers' not in incident:
            incident['peers'] = self._run_peers()
            self.save(incident)

        # Phase 6: notice (job:oc-tripwire via Mail.send keyed tripwire:<iid>)
        title, text, message = compose_messages(cfg, incident)
        base = incident['record_path'][:-5]
        write_atomic(base + '.manager.md', message)
        if (phases.get('notice') or {}).get('status') != 'done':
            if cfg.drill:
                phases['notice'] = {
                    'status': 'done',
                    'drill': True,
                    'composed': base + '.manager.md',
                    'key': f"tripwire:{incident['id']}",
                    'at': now_iso(),
                }
            else:
                res = self._run_notify(incident['id'], 'trip')
                if res.get('ok'):
                    phases['notice'] = {
                        'status': 'done',
                        'message_id': res.get('message_id'),
                        'key': res.get('key') or f"tripwire:{incident['id']}",
                        'created': res.get('created'),
                        'at': now_iso(),
                    }
                else:
                    phases['notice'] = {
                        'status': 'not known',
                        'exit': res.get('exit'),
                        'error': res.get('error'),
                        'key': f"tripwire:{incident['id']}",
                        'at': now_iso(),
                    }
            self.save(incident)

        # Phase 7: popup (reads ONLY /run/WSL/1_interop)
        if (phases.get('popup') or {}).get('status') not in ('done', 'skipped'):
            show = not cfg.drill or (cfg.drill_popup and not self.popped)
            self.popped = self.popped or show
            if show:
                pop_res = popup(cfg, title, text)
                phases['popup'] = {
                    'status': 'skipped' if pop_res.startswith('skipped') else 'done',
                    'title': title,
                    'result': pop_res,
                    'at': now_iso(),
                }
            else:
                phases['popup'] = {'status': 'skipped', 'title': title, 'result': 'not shown (drill)', 'at': now_iso()}
            self.save(incident)

    # @beacon[
    #   id=oc-tripwire@Watcher.trip,
    #   slice_labels=opc-tripwire,
    #   kind=ast,
    #   comment=Synchronous flock-serialized halt path on tripwire.lock: writes incidents/<iid>.json (all phases pending) + fsync dir first, writes halt.lock JSON second, then runs freeze_scopes pass 1 (skipped in drill mode) -> stop_zone -> pause_timers -> interrupt -> freeze_scopes pass 2 (skipped in drill mode) -> attested tripwire:<iid> notice -> popup with zero aftermath thread or 120s observe merge.,
    # ]
    def trip(self, trips: list[dict[str, Any]]) -> dict[str, Any] | None:
        cfg = self.cfg
        for t in trips:
            self.log(f"TRIP · mode {cfg.mode} · {t['path']} {t['how']}")
        if cfg.mode == 'off':
            return None
        zone = self.zone_for(trips)
        with _TripwireLock(cfg.lock_path):
            halt_state, active_iid, halt_meta = read_halt_lock_file(cfg.halt_lock_path)
            if cfg.mode == 'halt' and halt_state == 'active' and active_iid and not cfg.drill:
                inc_path = (halt_meta or {}).get('record') or os.path.join(self.incidents_dir, f'{active_iid}.json')
                try:
                    current = read_json_strict(inc_path)
                except (OSError, ValueError):
                    current = None
                if isinstance(current, dict) and 'resume_started' not in current:
                    current.setdefault('trips', []).extend(trips)
                    merged_zone = sorted(set(current.get('zone') or []) | set(zone))
                    current['zone'] = merged_zone
                    already = {s['scope']: s for s in _all_frozen_scopes(current) if s.get('scope')}
                    f_extra = freeze_scopes(
                        cgroup_root=self.cgroup_root,
                        already=already,
                        on_freeze_write=self.on_freeze_write,
                        wait_cgroup_event=self.wait_cgroup_event,
                    )
                    current.setdefault('phases', {})['freeze_scopes_2'] = {**f_extra, 'at': now_iso()}
                    self.save(current)
                    self.log(f"incident {current['id']}: {len(trips)} additional trip(s) during active halt")
                    return current

            t0 = time.time()
            iid = self._mint_incident_id(trips[0]['at_epoch'])
            record = os.path.join(self.incidents_dir, f'{iid}.json')
            incident: dict[str, Any] = {
                'id': iid,
                'mode': cfg.mode,
                'drill': cfg.drill,
                'status': 'halted' if cfg.mode == 'halt' else 'observed',
                'trips': list(trips),
                'zone': zone,
                'opened': now_iso(t0),
                'opened_epoch': t0,
                'record_path': record,
                'phases': {
                    'freeze_scopes_1': {'status': 'pending'},
                    'stop_zone': {'status': 'pending', 'witnesses': []},
                    'pause_timers': {'status': 'pending'},
                    'interrupt': {'status': 'pending'},
                    'freeze_scopes_2': {'status': 'pending'},
                    'notice': {'status': 'pending'},
                    'popup': {'status': 'pending'},
                },
            }
            # WAL step 1: write incident record with all phases pending + dir fsync BEFORE halt.lock
            self.save(incident)
            # WAL step 2: write halt.lock atomically + dir fsync
            if cfg.mode == 'halt' and not cfg.drill:
                write_atomic(
                    cfg.halt_lock_path,
                    json.dumps({'state': 'halted', 'incident': iid, 'since': now_iso(t0), 'record': record}),
                )
            # WAL step 3: execute halt phases synchronously under tripwire.lock
            self._complete_halt_phases(incident)
            self.log(f'incident {iid}: {cfg.mode} completed · record {record}')
            return incident

    def _write_refusal_file(self, req_id: str, payload: dict[str, Any]) -> None:
        write_atomic(os.path.join(self.incidents_dir, f'resume-refusal-{req_id}.json'), json.dumps(payload, indent=1))

    def _stop_resume_at(self, inc: dict[str, Any], req_id: str, phase: str, err: str) -> dict[str, Any]:
        inc['status'] = 'stopped'
        inc['stopped_at_phase'] = phase
        inc['stopped_reason'] = err
        resp = {
            'request_id': req_id,
            'status': 'stopped',
            'phase': phase,
            'reason': f'stopped at {phase}: {err}',
            'at': now_iso(),
        }
        inc.setdefault('resume_responses', {})[req_id] = resp
        self.save(inc)
        return resp

    # @beacon[
    #   id=oc-tripwire@Watcher.resume_requested,
    #   slice_labels=opc-tripwire,
    #   kind=ast,
    #   comment=Watcher-owned flock-serialized resume: refuses no_halt / resume-in-progress / pre-resume_started alive witnesses without --force, writes resume_started, executes killed -> sentinels_placed -> resume-intent notice (blocking releases on failure) -> continued/thawed/units_thawed/timers_restored (stopping immediately without resume-outcome or halt.lock unlink if thawed, units_thawed, or timers_restored returns status!='done'; skipping thaw_scopes in drill mode) -> resume-outcome notice -> unlinks matching halt.lock last.,
    # ]
    def resume_requested(self, req_path: str) -> dict[str, Any]:
        """Consume one queued resume request file under tripwire.lock and drive watcher-owned resume phases."""
        with _TripwireLock(self.cfg.lock_path):
            try:
                req = read_json_strict(req_path)
            except FileNotFoundError:
                return {'status': 'refused', 'code': 'missing_request'}
            except (OSError, ValueError) as err:
                self.log(f'resume request unreadable ({req_path}): {err}')
                try:
                    os.unlink(req_path)
                except FileNotFoundError:
                    pass
                return {'status': 'refused', 'code': 'unreadable_request', 'reason': str(err)}

            req_id = str(req.get('request_id') or os.path.basename(req_path).removesuffix('.json'))
            try:
                os.unlink(req_path)
                fsync_dir(self.resume_dir)
            except FileNotFoundError:
                pass

            if self._resuming_in_process:
                refusal = {
                    'request_id': req_id,
                    'status': 'refused',
                    'code': 'resume_in_progress',
                    'reason': 'resume already in progress',
                }
                self._write_refusal_file(req_id, refusal)
                return refusal

            req_inc = req.get('incident')
            halt_state, active_iid, halt_meta = read_halt_lock_file(self.cfg.halt_lock_path)

            if self.cfg.drill and halt_state == 'absent' and req_inc:
                # Drill writes no halt.lock; allow drill resume by explicit incident id
                active_iid = req_inc
                halt_state = 'active'
                halt_meta = {'record': os.path.join(self.incidents_dir, f'{req_inc}.json')}

            if halt_state != 'active' or not active_iid:
                refusal = {
                    'request_id': req_id,
                    'status': 'refused',
                    'code': 'no_halt',
                    'reason': 'no_halt: no active halt stands' if halt_state == 'absent' else 'halt.lock is unreadable',
                }
                self._write_refusal_file(req_id, refusal)
                return refusal

            if req_inc and req_inc != active_iid:
                refusal = {
                    'request_id': req_id,
                    'status': 'refused',
                    'code': 'no_halt',
                    'reason': f'no_halt: requested incident {req_inc} is not the active halt ({active_iid})',
                }
                self._write_refusal_file(req_id, refusal)
                return refusal

            inc_path = (halt_meta or {}).get('record') or os.path.join(self.incidents_dir, f'{active_iid}.json')
            try:
                inc = read_json_strict(inc_path)
            except (OSError, ValueError) as err:
                refusal = {
                    'request_id': req_id,
                    'status': 'refused',
                    'code': 'unreadable_incident',
                    'reason': f'cannot read incident record {inc_path}: {err}',
                }
                self._write_refusal_file(req_id, refusal)
                return refusal

            self._resuming_in_process = True
            try:
                return self._execute_resume(inc, req_id, req)
            finally:
                self._resuming_in_process = False

    def _execute_resume(self, inc: dict[str, Any], req_id: str, req: dict[str, Any]) -> dict[str, Any]:
        iid = inc['id']
        phases = inc.get('phases') or {}
        stop_witnesses = list((phases.get('stop_zone') or {}).get('witnesses') or [])

        # Pre-resume_started no---force check: refuses BEFORE writing resume_started and fixes NO arguments!
        if 'resume_started' not in inc:
            kill_pids = [int(p) for p in (req.get('kill_pids') or [])]
            force = bool(req.get('force', False))
            kill_set = set(kill_pids)
            unaccounted_alive: list[dict[str, Any]] = []
            for w in stop_witnesses:
                if w.get('status') not in ('planned', 'stopped'):
                    continue
                if w.get('pid') in kill_set:
                    continue
                state = _check_witness_alive(
                    w,
                    proc_root=self.proc_root,
                    boot_id_path=self.boot_id_path,
                    pidfd_open_fn=self.pidfd_open_fn,
                    close_fd_fn=self.close_fd_fn,
                    read_fdinfo_pid_fn=self.read_fdinfo_pid_fn,
                )
                if state == 'alive':
                    unaccounted_alive.append({
                        'pid': w.get('pid'),
                        'matched_path': w.get('matched_path'),
                        'pid_start': w.get('pid_start'),
                        'boot_id': w.get('boot_id'),
                    })
            if unaccounted_alive and not force:
                refusal = {
                    'request_id': req_id,
                    'status': 'refused',
                    'code': 'alive_witnesses',
                    'reason': (
                        f'{len(unaccounted_alive)} stopped zone witness(es) verify alive and have no --kill-pid; '
                        'pass --kill-pid P ... or --force'
                    ),
                    'witnesses': unaccounted_alive,
                    'at': now_iso(),
                }
                inc.setdefault('resume_responses', {})[req_id] = refusal
                self.save(inc)
                return refusal

            inc['resume_started'] = {
                'at': now_iso(),
                'request_id': req_id,
                'kill_pids': kill_pids,
                'force': force,
                'requester': req.get('requester') or 'not known (no_identity)',
                'uid': req.get('uid'),
            }
            inc['resume_phases'] = {
                'killed': {'status': 'pending'},
                'sentinels_placed': {'status': 'pending'},
                'notice_confirmed': {'status': 'pending'},
                'continued': {'status': 'pending'},
                'thawed': {'status': 'pending'},
                'units_thawed': {'status': 'pending'},
                'timers_restored': {'status': 'pending'},
                'outcomes_reported': {'status': 'pending'},
            }
            inc['status'] = 'resuming'
            self.save(inc)

        rphases = inc['resume_phases']
        rs = inc['resume_started']
        by_pid = {w.get('pid'): w for w in stop_witnesses if w.get('pid') is not None}

        # Resume Phase 1: killed (--kill-pid via fresh pidfd_open + I-9; unknown NEVER signalled)
        if (rphases.get('killed') or {}).get('status') != 'done':
            kill_results: list[dict[str, Any]] = []
            for kpid in rs.get('kill_pids') or []:
                w = by_pid.get(kpid)
                if w is None:
                    kill_results.append({
                        'pid': kpid,
                        'outcome': 'not known (not signalled)',
                        'reason': 'no recorded witness for pid',
                    })
                    continue
                outcome, reason = _rebind_and_signal(
                    w,
                    signal.SIGKILL,
                    proc_root=self.proc_root,
                    boot_id_path=self.boot_id_path,
                    pidfd_open_fn=self.pidfd_open_fn,
                    pidfd_send_signal_fn=self.pidfd_send_signal_fn,
                    close_fd_fn=self.close_fd_fn,
                    read_fdinfo_pid_fn=self.read_fdinfo_pid_fn,
                )
                row = {'pid': kpid, 'outcome': outcome}
                if reason:
                    row['reason'] = reason
                kill_results.append(row)
            rphases['killed'] = {'status': 'done', 'at': now_iso(), 'results': kill_results}
            self.save(inc)

        # Resume Phase 2: sentinels_placed
        if (rphases.get('sentinels_placed') or {}).get('status') != 'done':
            placed = place(self.cfg)
            rphases['sentinels_placed'] = {'status': 'done', 'at': now_iso(), 'placed': placed}
            self.save(inc)

        # Resume Phase 3: notice_confirmed (resume-intent BEFORE ANY RELEASE!)
        if (rphases.get('notice_confirmed') or {}).get('status') != 'done':
            if self.cfg.drill:
                rphases['notice_confirmed'] = {
                    'status': 'done',
                    'drill': True,
                    'key': f'tripwire-resume:{iid}',
                    'at': now_iso(),
                }
                self.save(inc)
            else:
                res = self._run_notify(iid, 'resume-intent')
                if not res.get('ok'):
                    err = res.get('error') or f"exit {res.get('exit')}"
                    rphases['notice_confirmed'] = {
                        'status': 'not known',
                        'exit': res.get('exit'),
                        'error': err,
                        'key': f'tripwire-resume:{iid}',
                        'at': now_iso(),
                    }
                    inc['status'] = 'stopped'
                    inc['stopped_at_phase'] = 'notice_confirmed'
                    inc['stopped_reason'] = err
                    resp = {
                        'request_id': req_id,
                        'status': 'stopped',
                        'phase': 'notice_confirmed',
                        'reason': f'stopped at notice_confirmed: {err}',
                        'at': now_iso(),
                    }
                    inc.setdefault('resume_responses', {})[req_id] = resp
                    self.save(inc)
                    return resp
                rphases['notice_confirmed'] = {
                    'status': 'done',
                    'message_id': res.get('message_id'),
                    'key': res.get('key') or f'tripwire-resume:{iid}',
                    'created': res.get('created'),
                    'at': now_iso(),
                }
                self.save(inc)

        # Resume Phase 4a: continued (fresh pidfd_open + I-9; unknown NEVER signalled, even with --force)
        if (rphases.get('continued') or {}).get('status') != 'done':
            killed_pids = {
                r['pid'] for r in (rphases.get('killed') or {}).get('results') or []
                if r.get('outcome') == 'killed'
            }
            cont_results: list[dict[str, Any]] = []
            for w in stop_witnesses:
                wpid = w.get('pid')
                if wpid in killed_pids:
                    cont_results.append({
                        'pid': wpid,
                        'matched_path': w.get('matched_path'),
                        'outcome': 'killed',
                    })
                    continue
                if w.get('status') not in ('planned', 'stopped'):
                    st = str(w.get('status') or '')
                    if st == 'gone':
                        cont_results.append({'pid': wpid, 'matched_path': w.get('matched_path'), 'outcome': 'gone'})
                    else:
                        cont_results.append({
                            'pid': wpid,
                            'matched_path': w.get('matched_path'),
                            'outcome': 'not known (not signalled)',
                            'reason': st or 'unrecorded witness state',
                        })
                    continue
                outcome, reason = _rebind_and_signal(
                    w,
                    signal.SIGCONT,
                    proc_root=self.proc_root,
                    boot_id_path=self.boot_id_path,
                    pidfd_open_fn=self.pidfd_open_fn,
                    pidfd_send_signal_fn=self.pidfd_send_signal_fn,
                    close_fd_fn=self.close_fd_fn,
                    read_fdinfo_pid_fn=self.read_fdinfo_pid_fn,
                )
                row = {'pid': wpid, 'matched_path': w.get('matched_path'), 'outcome': outcome}
                if reason:
                    row['reason'] = reason
                cont_results.append(row)
            rphases['continued'] = {'status': 'done', 'at': now_iso(), 'results': cont_results}
            self.save(inc)

        # Resume Phase 4b: thawed (recorded frozen oc-mem-*.scopes -> cgroup.freeze 0 until frozen 0)
        if (rphases.get('thawed') or {}).get('status') != 'done':
            if self.cfg.drill:
                thaw_res: dict[str, Any] = {'status': 'done', 'drill': True, 'scopes': [], 'errors': []}
            else:
                thaw_res = thaw_scopes(
                    _all_frozen_scopes(inc),
                    cgroup_root=self.cgroup_root,
                    on_freeze_write=self.on_freeze_write,
                    wait_cgroup_event=self.wait_cgroup_event,
                )
            rphases['thawed'] = {**thaw_res, 'at': now_iso()}
            self.save(inc)
        thawed_phase = rphases.get('thawed') or {}
        if thawed_phase.get('status') != 'done':
            failed = [
                f"{s.get('name') or s.get('scope')}: {s.get('status')}"
                for s in (thawed_phase.get('scopes') or [])
                if s.get('status') not in ('frozen 0', 'already_gone')
            ]
            err = '; '.join(failed) if failed else str(thawed_phase.get('status') or 'not known')
            return self._stop_resume_at(inc, req_id, 'thawed', err)

        # Resume Phase 4c: units_thawed (recorded frozen oc-pass-* user units)
        if (rphases.get('units_thawed') or {}).get('status') != 'done':
            if self.cfg.drill:
                rphases['units_thawed'] = {'status': 'done', 'done': True, 'drill': True, 'units': [], 'at': now_iso()}
            else:
                ut = thaw_pass_units(self.cfg, phases.get('pause_timers') or {}, run_systemctl=self.run_systemctl)
                rphases['units_thawed'] = {**ut, 'at': now_iso()}
            self.save(inc)
        units_phase = rphases.get('units_thawed') or {}
        if units_phase.get('status') != 'done':
            failed = [
                f"{u.get('unit')} ({u.get('manager')}): {u.get('status')}"
                for u in (units_phase.get('units') or [])
                if u.get('status') != 'ok'
            ]
            err = '; '.join(failed) if failed else str(units_phase.get('status') or 'not known')
            return self._stop_resume_at(inc, req_id, 'units_thawed', err)

        # Resume Phase 4d: timers_restored (thaw EVERY frozen pause .service + start EVERY stopped .timer across both managers)
        if (rphases.get('timers_restored') or {}).get('status') != 'done':
            if self.cfg.drill:
                rphases['timers_restored'] = {
                    'status': 'done',
                    'done': True,
                    'drill': True,
                    'services_thawed': [],
                    'timers_started': [],
                    'at': now_iso(),
                }
            else:
                tr = restore_timers(self.cfg, phases.get('pause_timers') or {}, run_systemctl=self.run_systemctl)
                rphases['timers_restored'] = {**tr, 'at': now_iso()}
            self.save(inc)
        timers_phase = rphases.get('timers_restored') or {}
        if timers_phase.get('status') != 'done':
            failed = [
                f"{r.get('action', 'restore')} {r.get('manager')}:{r.get('unit')}: {r.get('status')}"
                for r in (list(timers_phase.get('services_thawed') or []) + list(timers_phase.get('timers_started') or []))
                if r.get('status') != 'ok'
            ]
            err = '; '.join(failed) if failed else str(timers_phase.get('status') or 'not known')
            return self._stop_resume_at(inc, req_id, 'timers_restored', err)

        # Resume Phase 5: outcomes_reported (resume-outcome BEFORE halt.lock unlink!)
        if (rphases.get('outcomes_reported') or {}).get('status') != 'done':
            if self.cfg.drill:
                rphases['outcomes_reported'] = {
                    'status': 'done',
                    'drill': True,
                    'key': f'tripwire-resume-outcome:{iid}',
                    'at': now_iso(),
                }
                self.save(inc)
            else:
                res = self._run_notify(iid, 'resume-outcome')
                if not res.get('ok'):
                    err = res.get('error') or f"exit {res.get('exit')}"
                    rphases['outcomes_reported'] = {
                        'status': 'not known',
                        'exit': res.get('exit'),
                        'error': err,
                        'key': f'tripwire-resume-outcome:{iid}',
                        'at': now_iso(),
                    }
                    inc['status'] = 'stopped'
                    inc['stopped_at_phase'] = 'outcomes_reported'
                    inc['stopped_reason'] = err
                    resp = {
                        'request_id': req_id,
                        'status': 'stopped',
                        'phase': 'outcomes_reported',
                        'reason': f'stopped at outcomes_reported: {err}',
                        'at': now_iso(),
                    }
                    inc.setdefault('resume_responses', {})[req_id] = resp
                    self.save(inc)
                    return resp
                rphases['outcomes_reported'] = {
                    'status': 'done',
                    'message_id': res.get('message_id'),
                    'key': res.get('key') or f'tripwire-resume-outcome:{iid}',
                    'created': res.get('created'),
                    'at': now_iso(),
                }
                self.save(inc)

        # Resume Phase 6: unlink halt.lock LAST — and ONLY when halt.lock matches THIS incident!
        if not self.cfg.drill:
            hl_state, hl_iid, _ = read_halt_lock_file(self.cfg.halt_lock_path)
            if hl_state == 'active' and hl_iid == iid:
                os.unlink(self.cfg.halt_lock_path)
                fsync_dir(os.path.dirname(os.path.abspath(self.cfg.halt_lock_path)))
            elif hl_state != 'absent':
                err = f'halt.lock incident mismatch before unlink: expected {iid!r}, found {hl_state}:{hl_iid!r}'
                inc['status'] = 'stopped'
                inc['stopped_at_phase'] = 'unlink_halt_lock'
                inc['stopped_reason'] = err
                resp = {
                    'request_id': req_id,
                    'status': 'stopped',
                    'phase': 'unlink_halt_lock',
                    'reason': err,
                    'at': now_iso(),
                }
                inc.setdefault('resume_responses', {})[req_id] = resp
                self.save(inc)
                return resp

        inc['status'] = 'resumed'
        inc.pop('stopped_at_phase', None)
        inc.pop('stopped_reason', None)
        inc['resumed_at'] = now_iso()
        resp = {'request_id': req_id, 'status': 'resumed', 'incident': iid, 'at': inc['resumed_at']}
        inc.setdefault('resume_responses', {})[req_id] = resp
        self.save(inc)
        self.log(f'resume {iid}: completed cleanly by watcher (requester={rs.get("requester")})')
        return resp

    def save(self, incident: dict[str, Any]) -> None:
        path = incident['record_path']
        write_atomic(path, json.dumps(incident, indent=1, default=str))
        phases = incident.get('phases') or {}
        scopes = _all_frozen_scopes(incident)
        witnesses = (phases.get('stop_zone') or {}).get('witnesses') or []
        lines = [
            f"# Sentinel tripwire incident {incident['id']} ({incident['mode']}{', DRILL' if incident.get('drill') else ''})",
            f"Status: {incident.get('status')}",
            '',
            '## Sentinels',
            *[f"- {t['path']}: {t['how']} at {t['at']}" for t in incident.get('trips') or []],
            '',
            f'## Frozen command scopes ({len(scopes)})',
            *[f"- {s.get('name')}: {s.get('status')} (pids {s.get('pids') or []})" for s in scopes],
            '',
            f'## Zone witnesses ({len(witnesses)})',
            *[
                f"- PID {w.get('pid')} (start {w.get('pid_start')}): {w.get('status')} · {w.get('matched_path')}"
                for w in witnesses
            ],
        ]
        write_atomic(path[:-5] + '.md', '\n'.join(lines) + '\n')


# ----------------------------------------------------------------------------------------------- resume front end

def enqueue_resume_request(
    cfg: Config,
    *,
    kill_pids: list[int] | tuple[int, ...] = (),
    force: bool = False,
    incident_id: str | None = None,
    requester: str = 'not known (no_identity)',
    uid: int | None = None,
) -> str:
    """Write one resume request atomically (+ dir fsync) into <state_dir>/resume/<req_id>.json."""
    resume_dir = os.path.join(cfg.state_dir, 'resume')
    os.makedirs(resume_dir, exist_ok=True)
    req_id = f'{stamp()}-{os.getpid()}-{int(time.time() * 1_000_000) % 1_000_000:06d}'
    payload = {
        'request_id': req_id,
        'incident': incident_id,
        'kill_pids': [int(p) for p in kill_pids],
        'force': bool(force),
        'requester': requester,
        'uid': os.getuid() if uid is None else uid,
        'requested_at': now_iso(),
    }
    write_atomic(os.path.join(resume_dir, f'{req_id}.json'), json.dumps(payload, indent=1), mode=0o600)
    return req_id


def _read_requester_identity(cfg: Config, env: dict[str, str] | None = None) -> str:
    """Read caller session identity display fact without opening engine.sqlite3 and never refusing on absent identity."""
    _ensure_repo_scripts_on_path(cfg)
    try:
        from engine.identity import IdentityRefused, session_identity
    except ImportError:
        return 'not known (identity_module_unavailable)'
    try:
        return session_identity(env)
    except IdentityRefused as err:
        return f'not known ({err.code})'


def _poll_resume_outcome(incidents_dir: str, req_id: str, incident_id: str | None) -> dict[str, Any] | None:
    refusal_path = os.path.join(incidents_dir, f'resume-refusal-{req_id}.json')
    if os.path.exists(refusal_path):
        try:
            return read_json_strict(refusal_path)
        except (OSError, ValueError):
            return None
    candidates: list[str] = []
    if incident_id:
        candidates.append(os.path.join(incidents_dir, f'{incident_id}.json'))
    else:
        try:
            for name in sorted(os.listdir(incidents_dir), reverse=True):
                if name.endswith('.json') and not name.startswith(('resume-refusal-', '.')):
                    candidates.append(os.path.join(incidents_dir, name))
        except OSError:
            return None
    for path in candidates:
        if not os.path.exists(path):
            continue
        try:
            inc = read_json_strict(path)
        except (OSError, ValueError):
            continue
        if not isinstance(inc, dict):
            continue
        responses = inc.get('resume_responses') or {}
        if req_id in responses:
            return responses[req_id]
    return None


# @beacon[
#   id=oc-tripwire@request_resume,
#   slice_labels=opc-tripwire,
#   kind=ast,
#   comment=Watcher-owned resume front end (oc.sh tripwire resume [--kill-pid P ...] [--force]): reads optional session_identity() display fact without opening engine.sqlite3, checks watcher active (refusing watcher_not_running), registers inotify on incidents/ BEFORE enqueuing into resume/, and level-waits with zero timeout until resumed/stopped/refused.,
# ]
def request_resume(
    cfg: Config,
    *,
    kill_pids: list[int] | tuple[int, ...] = (),
    force: bool = False,
    incident_id: str | None = None,
    check_service_fn: Callable[[Config], bool] | None = None,
    enqueue_fn: Callable[[dict[str, Any]], str] | None = None,
    env: dict[str, str] | None = None,
    on_watch_registered: Callable[[], None] | None = None,
) -> int:
    """Request a watcher-owned resume: register inotify before enqueue, level-wait with no timeout."""
    requester = _read_requester_identity(cfg, env=env)

    # Check watcher service is active (unless drill)
    if not cfg.drill:
        if check_service_fn is not None:
            active = bool(check_service_fn(cfg))
        else:
            r = subprocess.run(['systemctl', 'is-active', 'oc-tripwire.service'], capture_output=True, text=True)
            active = r.returncode == 0 and r.stdout.strip() == 'active'
        if not active:
            print('REFUSED: watcher_not_running (oc-tripwire.service is not active; nothing written)')
            return 1

    if incident_id is None:
        hl_state, hl_iid, _ = read_halt_lock_file(cfg.halt_lock_path)
        if hl_state == 'active':
            incident_id = hl_iid

    incidents_dir = os.path.join(cfg.state_dir, 'incidents')
    os.makedirs(incidents_dir, exist_ok=True)

    # Register inotify watch on incidents/ BEFORE enqueueing so a fast resume is never missed!
    ino = Inotify()
    try:
        ino.add(incidents_dir, IN_MOVED_TO | IN_CLOSE_WRITE | IN_ONLYDIR)
        if on_watch_registered is not None:
            on_watch_registered()

        if enqueue_fn is not None:
            req_id = enqueue_fn({
                'incident': incident_id,
                'kill_pids': [int(p) for p in kill_pids],
                'force': bool(force),
                'requester': requester,
                'uid': os.getuid(),
            })
        elif os.getuid() == 0 or os.access(os.path.join(cfg.state_dir, 'resume'), os.W_OK):
            req_id = enqueue_resume_request(
                cfg,
                kill_pids=kill_pids,
                force=force,
                incident_id=incident_id,
                requester=requester,
                uid=os.getuid(),
            )
        else:
            cmd = [
                'sudo', '-n', '/usr/bin/python3', '-I', cfg.trip_script,
                '--config', cfg.path, '_enqueue-resume',
                '--requester', requester,
                '--uid', str(os.getuid()),
            ]
            if incident_id:
                cmd.extend(['--incident', incident_id])
            for kp in kill_pids:
                cmd.extend(['--kill-pid', str(int(kp))])
            if force:
                cmd.append('--force')
            er = subprocess.run(cmd, capture_output=True, text=True)
            if er.returncode != 0:
                print(f'REFUSED: cannot enqueue resume request: {crop((er.stderr or er.stdout).strip(), 300)}')
                return 1
            req_id = er.stdout.strip().splitlines()[-1].strip()

        # Level-wait with ZERO timeout: check record immediately after enqueue, then on every inotify event.
        while True:
            outcome = _poll_resume_outcome(incidents_dir, req_id, incident_id)
            if outcome is not None:
                st = outcome.get('status')
                if st == 'resumed':
                    print(f"Resumed incident {outcome.get('incident') or incident_id} (request {req_id}).")
                    return 0
                if st == 'refused':
                    print(f"REFUSED: {outcome.get('code')}: {outcome.get('reason')}")
                    for w in outcome.get('witnesses') or []:
                        print(f"  PID {w.get('pid')} ({w.get('matched_path')})")
                    return 3 if outcome.get('code') == 'alive_witnesses' else 1
                print(f"STOPPED: {outcome.get('reason') or outcome}")
                return 1
            ino.read(None)
    finally:
        ino.close()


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


def windows_config(cfg: Config) -> dict[str, Any]:
    """What the Windows watcher reads (config.json): mode, folders, exact WSL trip command, and named pipe."""
    if not cfg.distro:
        raise ValueError('windows_config requires an explicit configured distro')
    trip = (
        ['wsl.exe', '-d', cfg.distro]
        + (['-u', 'root'] if cfg.trip_as_root else [])
        + ['-e', '/usr/bin/python3', '-I', cfg.trip_script, '--config', cfg.path, 'trip']
    )
    return {
        'mode': cfg.mode,
        'drill': cfg.drill,
        'sentinel_name': cfg.windows_name,
        'folders': [win(f) for f in cfg.windows_folders],
        'trip_command': trip,
        'log': win(os.path.join(cfg.windows_dir, 'watch.log')),
        'pipe': cfg.pipe_name,
    }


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
#   comment=Copies scripts/windows/oc_tripwire_watch.ps1 to C:\ProgramData\oc-tripwire\, writes config.json carrying pipe=oc-tripwire-e-<user> (zero state.json), and runs -Install as cfg.uid.,
# ]
def deploy_windows(cfg: Config, *, register: bool = True) -> list[str]:
    if not cfg.windows_folders:
        return ['no windows_folders: the E: side is not deployed']
    os.makedirs(cfg.windows_dir, exist_ok=True)
    dst = os.path.join(cfg.windows_dir, WINDOWS_SCRIPT)
    shutil.copyfile(os.path.join(HERE, 'windows', WINDOWS_SCRIPT), dst)
    out = [f'wrote {dst}', f'wrote {write_windows_config(cfg)}']
    if register:
        r = run_as_user(
            cfg,
            [cfg.powershell, '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-File',
             to_windows(dst), '-Install'],
        )
        out.append(f"task {cfg.windows_task}: {(r.stdout + r.stderr).strip() or 'exit ' + str(r.returncode)}")
    return out


def _norm_win_path(path: str) -> str:
    p = path.strip()
    if len(p) > 3 and p.endswith('\\'):
        p = p.rstrip('\\')
    return p


def _build_pipe_query_ps(pipe_name: str) -> str:
    """PowerShell named-pipe status client per Conductor -053 ruling:
    lists \\\\.\\pipe\\ without connecting for 'not armed', else connects once with Connect(0) (zero wait)."""
    safe = pipe_name.replace("'", "''")
    return (
        f"$name = '{safe}'; "
        "$full = '\\\\.\\pipe\\' + $name; "
        "$pipes = [System.IO.Directory]::GetFiles('\\\\.\\pipe\\'); "
        "if (-not ($pipes -contains $full)) { [Console]::Out.WriteLine('{\"status\":\"not_armed\"}'); exit 0 }; "
        "$pipe = New-Object System.IO.Pipes.NamedPipeClientStream('.', $name, [System.IO.Pipes.PipeDirection]::In); "
        "try { "
        "$pipe.Connect(0); "
        "$reader = New-Object System.IO.StreamReader($pipe, [System.Text.Encoding]::UTF8); "
        "$line = $reader.ReadLine(); "
        "if ($null -eq $line -or $line.Trim() -eq '') { throw 'empty pipe reply' }; "
        "[Console]::Out.WriteLine($line) "
        "} finally { $pipe.Dispose() }"
    )


def _parse_schtasks_csv(text: str) -> dict[str, str]:
    reader = csv.DictReader(io.StringIO(text.strip()))
    row = next(reader, None)
    if row is None:
        raise ValueError('schtasks CSV output contained no rows')
    missing = [k for k in ('Status', 'Last Run Time', 'Last Result') if k not in row]
    if missing:
        raise ValueError(f'schtasks CSV missing columns: {", ".join(missing)}')
    return {
        'status': (row['Status'] or '').strip(),
        'last_run_time': (row['Last Run Time'] or '').strip(),
        'last_result': (row['Last Result'] or '').strip(),
    }


# @beacon[
#   id=oc-tripwire@windows_status,
#   slice_labels=opc-tripwire,
#   kind=ast,
#   comment=Queries the E: watcher's own armed state via named pipe \\.\pipe\oc-tripwire-e-<user> (pipe-namespace check -> not armed; single Connect(0) error/parse failure -> not known), schtasks /V /FO CSV (Status, Last Run Time, Last Result), and each E: sentinel's existence; zero state.json or heartbeat age check.,
# ]
def windows_status(
    cfg: Config,
    *,
    run_cmd: Callable[[list[str]], subprocess.CompletedProcess] | None = None,
) -> tuple[bool, list[str]]:
    """Query the E: watcher's named pipe, Task Scheduler record, and E: sentinel existence (zero state.json)."""
    if not cfg.windows_folders:
        return True, []

    runner = (
        run_cmd
        if run_cmd is not None
        else (lambda argv: subprocess.run(argv, capture_output=True, text=True))
    )

    pipe_state = 'not known'
    pipe_pid: int | None = None
    pipe_error: str | None = None
    armed_set: set[str] = set()

    ps_argv = [cfg.powershell, '-NoProfile', '-NonInteractive', '-Command', _build_pipe_query_ps(cfg.pipe_name)]
    try:
        pr = runner(ps_argv)
    except (OSError, subprocess.SubprocessError) as err:
        pipe_error = str(err)
    else:
        if pr.returncode != 0:
            pipe_error = crop((pr.stderr or pr.stdout).strip(), 300) or f'exit {pr.returncode}'
        else:
            raw_line = pr.stdout.strip()
            try:
                payload = json.loads(raw_line)
            except ValueError as err:
                pipe_error = f'malformed pipe JSON ({err}): {crop(raw_line, 120)}'
            else:
                if isinstance(payload, dict) and payload.get('status') == 'not_armed':
                    pipe_state = 'not_armed'
                elif (
                    isinstance(payload, dict)
                    and not isinstance(payload.get('pid'), bool)
                    and isinstance(payload.get('pid'), int)
                    and payload['pid'] > 0
                    and isinstance(payload.get('armed'), list)
                    and all(isinstance(x, str) for x in payload['armed'])
                ):
                    pipe_state = 'armed'
                    pipe_pid = payload['pid']
                    armed_set = {_norm_win_path(x) for x in payload['armed']}
                else:
                    pipe_error = f'unexpected pipe payload shape: {crop(repr(payload), 160)}'

    task_ok = True
    task_summary = ''
    if not cfg.drill:
        st_argv = ['schtasks.exe', '/Query', '/TN', cfg.windows_task, '/V', '/FO', 'CSV']
        try:
            sr = runner(st_argv)
        except (OSError, subprocess.SubprocessError) as err:
            task_ok = False
            task_summary = f' · task not known ({err})'
        else:
            if sr.returncode != 0:
                task_ok = False
                err_txt = crop((sr.stderr or sr.stdout).strip(), 200) or f'exit {sr.returncode}'
                task_summary = f' · task not known ({err_txt})'
            else:
                try:
                    tinfo = _parse_schtasks_csv(sr.stdout)
                except ValueError as err:
                    task_ok = False
                    task_summary = f' · task not known ({err})'
                else:
                    task_summary = (
                        f" · task {tinfo['status']} (last run {tinfo['last_run_time']}, "
                        f"last result {tinfo['last_result']})"
                    )

    if pipe_state == 'armed':
        head_state = f'armed, pid {pipe_pid} (pipe \\\\.\\pipe\\{cfg.pipe_name})'
    elif pipe_state == 'not_armed':
        head_state = f'not armed (no pipe \\\\.\\pipe\\{cfg.pipe_name})'
    else:
        head_state = f'not known ({pipe_error})'

    lines = [f'E: watcher (Windows): {head_state}{task_summary}']
    ok = (pipe_state == 'armed') and task_ok
    for folder in cfg.windows_folders:
        s = cfg.sentinel(folder)
        present = os.path.exists(s)
        if pipe_state == 'armed':
            folder_armed = _norm_win_path(win(folder)) in armed_set
            wlabel = 'armed' if folder_armed else 'not armed'
        elif pipe_state == 'not_armed':
            folder_armed = False
            wlabel = 'not armed'
        else:
            folder_armed = False
            wlabel = 'not known'
        ok = ok and present and folder_armed
        mark = '✅' if present and folder_armed else '⚠️ '
        lines.append(f"  {mark} {'present' if present else 'MISSING'} · {wlabel} · {s}")
    return ok, lines


# ----------------------------------------------------------------------------------------------- place, kernel watches & status

_FDINFO_INOTIFY_RE = re.compile(
    r'^inotify\s+wd:([0-9a-fA-F]+)\s+ino:([0-9a-fA-F]+)\s+sdev:([0-9a-fA-F]+)(?:.*\bmask:([0-9a-fA-F]+))?'
)


def kernel_dev_for_stat(st: os.stat_result) -> int:
    """Encode st_dev as Linux kernel fdinfo inotify sdev: (major << 20) | minor."""
    return (os.major(st.st_dev) << 20) | os.minor(st.st_dev)


def _stat_watch_key(path: str | Path) -> tuple[int, int] | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_ino, kernel_dev_for_stat(st))


def read_linux_watches(pid: int, *, proc_root: str | Path = '/proc') -> list[dict[str, int]]:
    """Read live Linux inotify watches from /proc/<pid>/fdinfo/*; raises OSError if fdinfo cannot be read."""
    fdinfo_dir = Path(proc_root) / str(pid) / 'fdinfo'
    watches: list[dict[str, int]] = []
    for entry in sorted(os.listdir(fdinfo_dir)):
        if not entry.isdigit():
            continue
        try:
            text = (fdinfo_dir / entry).read_text(encoding='utf-8', errors='replace')
        except FileNotFoundError:
            continue
        for line in text.splitlines():
            m = _FDINFO_INOTIFY_RE.match(line.strip())
            if m:
                watches.append({
                    'wd': int(m.group(1), 16),
                    'ino': int(m.group(2), 16),
                    'sdev': int(m.group(3), 16),
                    'mask': int(m.group(4), 16) if m.group(4) else 0,
                })
    return watches


def _query_linux_watches(
    cfg: Config,
    watcher_pid: int,
    *,
    proc_root: Path,
    linux_watches_fn: Callable[[int], list[dict[str, int]]] | None = None,
    run_cmd: Callable[[list[str]], subprocess.CompletedProcess] | None = None,
) -> tuple[list[dict[str, int]] | None, str | None]:
    if linux_watches_fn is not None:
        try:
            return linux_watches_fn(watcher_pid), None
        except OSError as err:
            return None, str(err)
    try:
        return read_linux_watches(watcher_pid, proc_root=proc_root), None
    except PermissionError:
        runner = (
            run_cmd
            if run_cmd is not None
            else (lambda argv: subprocess.run(argv, capture_output=True, text=True))
        )
        cmd = [
            'sudo', '-n', '/usr/bin/python3', '-I', cfg.trip_script,
            '--config', cfg.path, '_linux-watches', '--pid', str(watcher_pid),
        ]
        try:
            r = runner(cmd)
        except (OSError, subprocess.SubprocessError) as err:
            return None, str(err)
        if r.returncode != 0:
            return None, crop((r.stderr or r.stdout).strip(), 200) or f'exit {r.returncode}'
        try:
            data = json.loads(r.stdout)
            return list(data.get('watches') or []), None
        except ValueError as err:
            return None, f'invalid JSON from _linux-watches: {err}'
    except OSError as err:
        return None, str(err)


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


# @beacon[
#   id=oc-tripwire@status,
#   slice_labels=opc-tripwire,
#   kind=ast,
#   comment=Honest OS-backed status (no sidecar status files): verifies systemd is-active + MainPID I-9 liveness, pinned closure SHA-256 of every commits/<C>/ file against published snapshot C + python3 -I import + published commit match, live Linux /proc/<pid>/fdinfo inotify watches, both-side sentinel presence, E: named-pipe + schtasks status, and halt.lock; exits 0 only when all checks pass.,
# ]
def status(
    cfg: Config,
    *,
    install_dir: str | Path = INSTALL_DIR,
    proc_root: str | Path = '/proc',
    boot_id_path: str | Path = Path('/proc/sys/kernel/random/boot_id'),
    source_root: str | Path | None = None,
    run_systemctl: Callable[..., subprocess.CompletedProcess] | None = None,
    run_cmd: Callable[[list[str]], subprocess.CompletedProcess] | None = None,
    linux_watches_fn: Callable[[int], list[dict[str, int]]] | None = None,
) -> int:
    proc_path = Path(proc_root)
    boot_path = Path(boot_id_path)
    inst_dir = Path(install_dir)

    ok = True
    service_state = 'drill'
    watcher_pid = 0
    proc_state = 'not known'

    if not cfg.drill:
        try:
            r_act = systemctl(cfg, 'system', 'is-active', 'oc-tripwire.service', run_systemctl=run_systemctl)
            service_state = r_act.stdout.strip() or f'not known (exit {r_act.returncode})'
        except (OSError, subprocess.SubprocessError) as err:
            service_state = f'not known ({err})'
        if service_state != 'active':
            ok = False

        try:
            r_pid = systemctl(
                cfg, 'system', 'show', '-p', 'MainPID', '--value', 'oc-tripwire.service',
                run_systemctl=run_systemctl,
            )
            main_pid_str = r_pid.stdout.strip() if r_pid.returncode == 0 else ''
        except (OSError, subprocess.SubprocessError):
            main_pid_str = ''
        watcher_pid = int(main_pid_str) if main_pid_str.isdigit() else 0

        if watcher_pid > 0:
            wit = capture_witness(watcher_pid, proc=proc_path, boot_id_path=boot_path)
            if wit is not None:
                proc_state = read_process(wit['pid'], wit['pid_start'], wit['boot_id'], proc=proc_path, boot_id_path=boot_path)
            else:
                proc_state = 'gone' if not (proc_path / str(watcher_pid) / 'stat').exists() else 'not known'
        else:
            proc_state = 'gone'
        if proc_state != 'alive':
            ok = False

    print(f'Sentinel tripwire · mode {cfg.mode.upper()} (config {cfg.path}) · service {service_state}')
    print(f'Linux watcher: pid {watcher_pid or "none"} · process {proc_state}')

    # Verify pinned closure SHA-256, isolated python3 -I import, and published snapshot commit match
    if not cfg.drill:
        if watcher_pid > 0:
            cmdline: list[str] = []
            cmdline_err: str | None = None
            try:
                raw_cmd = (proc_path / str(watcher_pid) / 'cmdline').read_bytes()
                cmdline = [part.decode('utf-8', 'surrogateescape') for part in raw_cmd.split(b'\0') if part]
            except OSError as err:
                cmdline_err = str(err)

            if cmdline_err is not None:
                print(f'Linux watcher closure: not known (cannot read cmdline: {cmdline_err})')
                ok = False
            else:
                if HERE not in sys.path:
                    sys.path.insert(0, HERE)
                from published_source import commit_from_cmdline, identity_from_file, latest_published_root

                commit = commit_from_cmdline(cmdline)
                if not commit:
                    print(f'Linux watcher closure: pid {watcher_pid} cmdline names no commit-addressed install')
                    ok = False
                else:
                    commit_dir = inst_dir / 'commits' / commit
                    try:
                        pub_root = Path(source_root) if source_root is not None else latest_published_root(__file__)
                    except Exception as err:  # noqa: BLE001
                        print(f'Published snapshot: not known ({err})')
                        pub_root = None
                        ok = False

                    if pub_root is not None:
                        pub_ident = identity_from_file(pub_root)
                        if pub_ident is not None and pub_ident.get('commit') != commit:
                            print(
                                f"Published snapshot commit mismatch: running {commit}, "
                                f"published snapshot is {pub_ident.get('commit')}"
                            )
                            ok = False
                        elif pub_ident is not None:
                            print(f'Published snapshot: commit {commit} matches')

                    for rel_dst, rel_src in CLOSURE_FILES:
                        installed_file = commit_dir / rel_dst
                        try:
                            inst_sha = file_sha256(installed_file)
                        except OSError as err:
                            print(f'Linux closure file {installed_file}: not known ({err})')
                            ok = False
                            continue
                        if pub_root is not None:
                            src_file = pub_root / rel_src
                            try:
                                pub_sha = file_sha256(src_file)
                            except OSError as err:
                                print(f'Published source file {src_file}: not known ({err})')
                                ok = False
                                continue
                            if inst_sha != pub_sha:
                                print(f'Closure SHA mismatch on {rel_dst}: installed {inst_sha} != published {pub_sha}')
                                ok = False
                            else:
                                print(f'Linux closure file: {installed_file} · sha256 {inst_sha} (matches C)')
                        else:
                            print(f'Linux closure file: {installed_file} · sha256 {inst_sha}')

                    imp_ok, imp_msg = verify_closure_isolated_import(commit_dir)
                    if not imp_ok:
                        print(f'Linux closure python3 -I import: FAILED ({imp_msg})')
                        ok = False
                    else:
                        print(f'Linux closure python3 -I import: ok ({commit_dir})')
        else:
            print('Linux watcher closure: oc-tripwire.service reports no MainPID')
            ok = False

    # Linux kernel inotify watches from /proc/<MainPID>/fdinfo
    watch_keys: set[tuple[int, int]] = set()
    watches_known = False
    if watcher_pid > 0:
        wlist, werr = _query_linux_watches(
            cfg,
            watcher_pid,
            proc_root=proc_path,
            linux_watches_fn=linux_watches_fn,
            run_cmd=run_cmd,
        )
        if werr is not None or wlist is None:
            print(f'Linux kernel watches: not known ({werr})')
            ok = False
        else:
            watch_keys = {(w['ino'], w['sdev']) for w in wlist}
            watches_known = True
            print(f'Linux kernel watches: {len(wlist)} inotify watch(es) read from /proc/{watcher_pid}/fdinfo')
    elif not cfg.drill:
        print('Linux kernel watches: not armed (no watcher MainPID)')
        if cfg.folders:
            ok = False

    for folder in cfg.folders:
        s = cfg.sentinel(folder)
        present = os.path.exists(s)
        if watches_known:
            fk = _stat_watch_key(folder)
            sk = _stat_watch_key(s) if present else None
            folder_watched = fk is not None and fk in watch_keys
            sentinel_watched = sk is not None and sk in watch_keys
            armed = folder_watched and sentinel_watched
            wlabel = 'armed' if armed else 'not armed'
        else:
            armed = False
            wlabel = 'not known' if watcher_pid > 0 else 'not armed'
        ok = ok and present and armed
        mark = '✅' if present and armed else '⚠️ '
        print(f"  {mark} {'present' if present else 'MISSING'} · {wlabel} · {s}")

    # Windows watcher file SHA-256 + E: named-pipe & Task Scheduler status
    ps1 = os.path.join(cfg.windows_dir, WINDOWS_SCRIPT)
    if cfg.windows_folders or os.path.exists(ps1):
        try:
            ps1_sha = file_sha256(ps1)
            print(f'Windows watcher file: {ps1} · sha256 {ps1_sha}')
        except OSError as err:
            print(f'Windows watcher file: {ps1} · not known ({err})')
            if cfg.windows_folders:
                ok = False

    w_ok, w_lines = windows_status(cfg, run_cmd=run_cmd)
    for line in w_lines:
        print(line)
    ok = ok and w_ok

    # Halt status from halt.lock ONLY (zero state.json)
    hl_state, hl_iid, hl_meta = read_halt_lock_file(cfg.halt_lock_path)
    if hl_state == 'active':
        since = (hl_meta or {}).get('since') or 'not recorded'
        rec = (hl_meta or {}).get('record') or 'not recorded'
        print(f'⛔ HALT IN FORCE: incident {hl_iid} since {since} · record {rec}')
        print('   resume: oc.sh tripwire resume [--kill-pid P ...] [--force]  (see the record first)')
        ok = False
    elif hl_state == 'unreadable':
        print(f'⛔ HALT LOCK UNREADABLE (fail-closed): {cfg.halt_lock_path}')
        ok = False

    print('All sentinels present and armed.' if ok else 'Not every check passed (see above).')
    return 0 if ok else 1


# ----------------------------------------------------------------------------------------------- install & closure

CONFIG_TEMPLATE = '''# Sentinel tripwire · opencode-companion scripts/oc_tripwire.py · docs/tripwire.md
# mode: off (events ignored) · observe (record and alert only) · halt (freeze running oc-mem-*.scopes,
# stop verified zone processes, pause ONE-registry pause timers, interrupt turns, notify role:primary).
# Switch: oc.sh tripwire mode off|observe|halt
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

CLOSURE_ALLOWED_TOP_IMPORTS = frozenset({'engine.state.process'})
CLOSURE_FILES: tuple[tuple[str, str], ...] = (
    ('oc_tripwire.py', 'scripts/oc_tripwire.py'),
    ('engine/state/process.py', 'scripts/engine/state/process.py'),
    ('config/field_ownership.toml', 'config/field_ownership.toml'),
)


def proposed(home: str, library: str) -> tuple[list[str], list[str]]:
    """The proposed sentinel folders with their placeholders filled → (folders, windows_folders)."""
    fill = lambda folder: folder.format(home=home, library=library)  # noqa: E731
    return [fill(f) for f in PROPOSED_FOLDERS], [fill(f) for f in PROPOSED_WINDOWS_FOLDERS]


def library_dir() -> str:
    """The Manager Library as its one setting names it (oc_history_settings.load().library_dir)."""
    import importlib.util
    path = os.path.join(HERE, 'oc_history_settings.py')
    if not os.path.exists(path):
        raise SystemExit(
            f'{path} is missing: install proposes the Library sentinels from the Library setting, so run '
            'it from the repository (oc.sh tripwire install)'
        )
    spec = importlib.util.spec_from_file_location('oc_history_settings', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.load().library_dir


UNIT_TEMPLATE = '''[Unit]
Description=Sentinel tripwire: halt every agent the instant a sentinel file goes (opencode-companion oc_tripwire.py, docs/tripwire.md)
After=local-fs.target

[Service]
Type=notify
NotifyAccess=main
# Hung-run limit: systemd keeps no per-pass record for a daemon; passes wake at least every 60 s (U8-P9/U8-P14): 3600 s floor; measured 2026-12-14.
# Approval: Dan [ap:ERSQ0A]; Desk D-460/D-463/D-481.
WatchdogSec=3600
TimeoutStartSec=3600
TimeoutStopSec=3600
TimeoutAbortSec=3600
ExecStart=/usr/bin/python3 -I {install}/commits/{commit}/oc_tripwire.py --config {config} watch
ExecStopPost=/usr/bin/python3 -I {install}/commits/{commit}/oc_tripwire.py --config {config} _stop-report
Restart=always
RestartSec=2
Nice=-5
OOMScoreAdjust=-900

[Install]
WantedBy=multi-user.target
'''


def verify_closure_top_imports(script_path: str | Path) -> None:
    """Refuse if any module-top import of oc_tripwire.py leaves stdlib + engine.state.process."""
    tree = ast.parse(Path(script_path).read_text(encoding='utf-8'))
    stdlib = set(sys.stdlib_module_names) | {'__future__'}
    bad: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split('.')[0]
                if root not in stdlib and alias.name not in CLOSURE_ALLOWED_TOP_IMPORTS:
                    bad.append(alias.name)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ''
            root = mod.split('.')[0]
            if root not in stdlib and mod not in CLOSURE_ALLOWED_TOP_IMPORTS:
                bad.append(mod)
    if bad:
        raise ValueError(f'{script_path}: top-level imports escape root watcher closure: {sorted(bad)}')


def verify_closure_isolated_import(commit_dir: str | Path) -> tuple[bool, str]:
    """Run clean python3 -I import + registry load on one installed commit directory."""
    cdir = os.path.abspath(os.fspath(commit_dir))
    code = (
        f'import sys; sys.path.insert(0, {cdir!r}); '
        'import oc_tripwire; '
        'rows = oc_tripwire.load_unit_registry(oc_tripwire.resolve_registry_path()); '
        'assert len(rows) > 0'
    )
    r = subprocess.run([sys.executable, '-I', '-c', code], env={'PATH': '/usr/bin:/bin'}, capture_output=True, text=True)
    if r.returncode != 0:
        return False, crop((r.stderr or r.stdout).strip(), 300) or f'exit {r.returncode}'
    return True, 'ok'


def _stop_report(
    cfg: Config,
    *,
    run_user_fn: Callable[..., subprocess.CompletedProcess] | None = None,
    environ: dict[str, str] | None = None,
) -> int:
    """ExecStopPost= hook: runs `oc.sh engine stopped` as cfg.uid INSIDE oc-tripwire.service's cgroup (zero PAM)."""
    src_env = os.environ if environ is None else environ
    forwarded = {
        k: src_env[k]
        for k in ('SERVICE_RESULT', 'EXIT_CODE', 'EXIT_STATUS', 'INVOCATION_ID')
        if k in src_env
    }
    runner = run_as_user if run_user_fn is None else run_user_fn
    argv = ['/bin/bash', os.path.join(cfg.repo, 'scripts', 'oc.sh'), 'engine', 'stopped']
    r = runner(cfg, argv, extra_env=forwarded)
    if r.stdout:
        sys.stdout.write(r.stdout)
    if r.stderr:
        sys.stderr.write(r.stderr)
    return r.returncode


# @beacon[
#   id=oc-tripwire@install,
#   slice_labels=opc-tripwire,opc-runtime-code,
#   kind=ast,
#   comment=Installs commit-addressed closure (oc_tripwire.py, engine/state/process.py, validated config/field_ownership.toml) into /usr/local/lib/oc-tripwire/commits/<commit>/, verifies top-level AST imports and clean python3 -I import, unlinks legacy copy, writes sentinels.toml and U8-P14 Type=notify oc-tripwire.service (3600 s literals + ExecStopPost=), and deploys the E: watcher.,
# ]
def install(
    mode: str,
    dest: str | None,
    user: str,
    repo: str,
    source: dict[str, Any] | None = None,
    registry_path: str | Path | None = None,
    distro: str = 'Ubuntu',
) -> int:
    """Install commit-addressed closure outside $HOME, validating the ONE unit registry fail-closed first."""
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    from published_source import identity_from_file          # lazy: the installed watcher never imports it

    source = source or identity_from_file(__file__)
    commit = source.get('commit') if isinstance(source, dict) else None
    if not isinstance(commit, str) or not re.fullmatch(r'[0-9a-f]{40}', commit):
        raise SystemExit(
            'install needs a published origin/main commit: run it through `oc.sh tripwire install` so '
            'this script executes inside a materialized snapshot, or inject source={"commit": "<40-hex>"} in a test'
        )

    src_root = Path(source['root']) if isinstance(source, dict) and source.get('root') else Path(HERE).parent
    src_script = Path(os.path.abspath(__file__))
    src_process = src_root / 'scripts' / 'engine' / 'state' / 'process.py'
    if not src_process.is_file():
        src_process = Path(HERE) / 'engine' / 'state' / 'process.py'
    src_registry = Path(registry_path) if registry_path is not None else (src_root / 'config' / 'field_ownership.toml')

    # Fail-closed validation BEFORE writing anything to disk!
    try:
        load_unit_registry(src_registry)
    except (OSError, ValueError, tomllib.TOMLDecodeError) as err:
        raise SystemExit(f'install refused: unit registry validation failed ({src_registry}): {err}') from err
    if not src_process.is_file():
        raise SystemExit(f'install refused: I-9 module missing at {src_process}')
    try:
        verify_closure_top_imports(src_script)
    except ValueError as err:
        raise SystemExit(f'install refused: {err}') from err

    root = dest or '/'
    home = pwd.getpwnam(user).pw_dir
    paths = {
        'install': os.path.join(root, INSTALL_DIR.lstrip('/')),
        'config': os.path.join(root, DEFAULT_CONFIG.lstrip('/')),
        'unit': os.path.join(root, UNIT_PATH.lstrip('/')),
        'state': os.path.join(root, DEFAULT_STATE_DIR.lstrip('/')),
    }
    commit_dir = os.path.join(paths['install'], 'commits', commit)
    installed = os.path.join(commit_dir, 'oc_tripwire.py')
    trip_script = os.path.join(INSTALL_DIR, 'commits', commit, 'oc_tripwire.py')
    if not dest and os.getuid() != 0:
        raise SystemExit('install writes /usr/local, /etc and systemd: run it through sudo (oc.sh does that for you)')

    for d in (
        commit_dir,
        os.path.join(commit_dir, 'engine', 'state'),
        os.path.join(commit_dir, 'config'),
        os.path.dirname(paths['config']),
        os.path.dirname(paths['unit']),
        paths['state'],
    ):
        os.makedirs(d, exist_ok=True)

    shutil.copyfile(src_script, installed)
    os.chmod(installed, 0o644)
    write_atomic(os.path.join(commit_dir, 'engine', '__init__.py'), '"""Pinned stdlib-only closure package."""\n', mode=0o644)
    write_atomic(os.path.join(commit_dir, 'engine', 'state', '__init__.py'), '"""Pinned stdlib-only I-9 package."""\n', mode=0o644)
    dst_process = os.path.join(commit_dir, 'engine', 'state', 'process.py')
    shutil.copyfile(src_process, dst_process)
    os.chmod(dst_process, 0o644)
    dst_registry = os.path.join(commit_dir, 'config', 'field_ownership.toml')
    shutil.copyfile(src_registry, dst_registry)
    os.chmod(dst_registry, 0o644)

    ok_imp, imp_msg = verify_closure_isolated_import(commit_dir)
    if not ok_imp:
        raise SystemExit(f'install refused: isolated python3 -I import check failed on {commit_dir}: {imp_msg}')

    legacy = os.path.join(paths['install'], 'oc_tripwire.py')
    if os.path.exists(legacy):
        os.unlink(legacy)

    toml_list = lambda folders: '\n'.join(f'  "{f}",' for f in folders)  # noqa: E731
    windows = lambda folders: WINDOWS_BLOCK.format(distro=distro, windows_folders=toml_list(folders))  # noqa: E731
    if not os.path.exists(paths['config']):
        folders, windows_folders = proposed(home, library_dir())
        text = (
            CONFIG_TEMPLATE.format(mode=mode, name=SENTINEL_NAME, user=user, repo=repo, folders=toml_list(folders))
            + windows(windows_folders)
        )
    else:
        with open(paths['config'], encoding='utf-8') as f:
            text = set_mode_text(f.read(), mode)
        if 'windows_folders' not in tomllib.loads(text):
            text += windows(proposed(home, library_dir())[1])
    write_atomic(paths['config'], set_trip_script_text(text, trip_script))
    write_atomic(paths['unit'], UNIT_TEMPLATE.format(install=INSTALL_DIR, commit=commit, config=DEFAULT_CONFIG))
    print('\n'.join(f'wrote {p}' for p in (installed, dst_process, dst_registry, paths['config'], paths['unit'])))

    commands = [
        ['systemctl', 'daemon-reload'],
        ['systemctl', 'enable', '--now', 'oc-tripwire.service'],
        ['systemctl', 'restart', 'oc-tripwire.service'],
    ]
    for c in commands:
        if dest:
            print('would run: ' + ' '.join(c))
        else:
            r = subprocess.run(c, capture_output=True, text=True)
            print(f"{' '.join(c)}: {'ok' if r.returncode == 0 else r.stderr.strip()}")
            if r.returncode != 0:
                return 1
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
#   comment=Writes a JSON trip note atomically (+ dir fsync) into state_dir/trips/ (manual panic button or Windows watcher `--source windows` via wsl.exe) for Watcher.run to consume via inotify.,
# ]
def trip_by_hand(cfg: Config, reason: str, path: str | None, source: str | None = None) -> int:
    inbox = os.path.join(cfg.state_dir, 'trips')
    os.makedirs(inbox, exist_ok=True)
    name = f'{stamp()}-{os.getpid()}.json'
    folder = (os.path.dirname(path) if path and os.path.basename(path) in (cfg.name, cfg.windows_name) else path)
    payload = {
        'reason': reason,
        'path': path or f'hand trip by uid {os.getuid()}',
        'source': source,
        'zone': [folder] if folder else [],
    }
    write_atomic(os.path.join(inbox, name), json.dumps(payload))
    print(f'Tripped by hand ({reason}); the watcher acts in mode {cfg.mode}. Status: oc.sh tripwire status')
    return 0


def _prose_reason(parser: argparse.ArgumentParser) -> None:
    """`trip --reason`: supports --reason or --reason-file ('-' is stdin) in stdlib without importing oc_common at top level."""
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
#   comment=CLI entrypoint for `oc.sh tripwire` (status, mode, resume [--kill-pid P ...] [--force], place, trip, peers, notify, watch, install, drill, and internal helpers _stop-report, _completed-pass, _claude-interrupt, _host-peer-pid, _enqueue-resume, _linux-watches); zero ambient env overrides.,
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
    r.add_argument('--kill-pid', action='append', type=int, default=[], dest='kill_pids')
    r.add_argument('--force', action='store_true')
    r.add_argument('--incident', default=None)
    sub.add_parser('place')
    t = sub.add_parser('trip')
    _prose_reason(t)
    t.add_argument('--path')
    t.add_argument('--source', help='the outside watcher that saw it (windows)')
    p = sub.add_parser('peers')
    p.add_argument('--json', action='store_true', dest='as_json')
    p.add_argument('--store', default=None)
    n = sub.add_parser('notify')
    n.add_argument('incident_id')
    n.add_argument('--kind', required=True, choices=('trip', 'resume-intent', 'resume-outcome'))
    n.add_argument('--store', default=None)
    d = sub.add_parser('drill')
    d.add_argument('--popup', action='store_true', help='show the real pop-up once, titled DRILL')
    i = sub.add_parser('install')
    i.add_argument('--mode', choices=MODES, default='halt')
    i.add_argument('--dest')
    i.add_argument('--user', default=os.environ.get('SUDO_USER') or pwd.getpwuid(os.getuid()).pw_name)
    i.add_argument('--repo', default=os.path.dirname(HERE))
    i.add_argument('--distro', default='Ubuntu')
    sub.add_parser('watch')
    sub.add_parser('_stop-report')
    cp = sub.add_parser('_completed-pass')
    cp.add_argument('--store', default=None)
    c = sub.add_parser('_claude-interrupt')
    c.add_argument('--socket', required=True)
    c.add_argument('--reason', required=True)
    hp = sub.add_parser('_host-peer-pid')
    hp.add_argument('--socket', required=True)
    eq = sub.add_parser('_enqueue-resume')
    eq.add_argument('--kill-pid', action='append', type=int, default=[], dest='kill_pids')
    eq.add_argument('--force', action='store_true')
    eq.add_argument('--incident', default=None)
    eq.add_argument('--requester', default='not known (no_identity)')
    eq.add_argument('--uid', type=int, default=os.getuid())
    lw = sub.add_parser('_linux-watches')
    lw.add_argument('--pid', type=int, required=True)

    args = ap.parse_args(argv)
    if args.verb == '_claude-interrupt':
        print(json.dumps(claude_interrupt_all(args.socket, args.reason)))
        return 0
    if args.verb == '_host-peer-pid':
        print(json.dumps(read_host_peer_pid(args.socket)))
        return 0
    if args.verb == '_linux-watches':
        print(json.dumps({'watches': read_linux_watches(args.pid)}))
        return 0
    if args.verb == 'drill':
        import oc_tripwire_drill
        return oc_tripwire_drill.main(popup_once=args.popup)
    if args.verb == 'install':
        if not args.dest and os.getuid() != 0:
            return as_root(argv)
        return install(args.mode, args.dest, args.user, args.repo, distro=args.distro)

    cfg_path = args.config or DEFAULT_CONFIG
    if not os.path.exists(cfg_path):
        print(f'No tripwire config at {cfg_path}: not installed (oc.sh tripwire install; docs/tripwire.md).')
        return 2
    cfg = load_config(cfg_path)

    if args.verb == 'status':
        return status(cfg)
    if args.verb == 'peers':
        print(json.dumps(peers_json(cfg, store_path=args.store)))
        return 0
    if args.verb == 'notify':
        print(json.dumps(notify_incident(cfg, args.incident_id, args.kind, store_path=args.store)))
        return 0
    if args.verb == '_stop-report':
        return _stop_report(cfg)
    if args.verb == '_completed-pass':
        print(json.dumps(completed_pass_notice(cfg, store_path=args.store)))
        return 0
    if args.verb == '_enqueue-resume':
        print(
            enqueue_resume_request(
                cfg,
                kill_pids=args.kill_pids,
                force=args.force,
                incident_id=args.incident,
                requester=args.requester,
                uid=args.uid,
            )
        )
        return 0
    if args.verb == 'resume':
        return request_resume(cfg, kill_pids=args.kill_pids, force=args.force, incident_id=args.incident)
    if args.verb == 'mode':
        if needs_root(cfg.path):
            return as_root(argv)
        with open(cfg.path, encoding='utf-8') as f:
            write_atomic(cfg.path, set_mode_text(f.read(), args.mode))
        Log(cfg.state_dir)(f'mode set to {args.mode} by uid {os.environ.get("SUDO_UID", os.getuid())}')
        write_windows_config(load_config(cfg.path))
        print(f'Mode: {args.mode}. The watcher reloads its config at once; check with oc.sh tripwire status.')
        return 0
    if args.verb in ('trip', 'watch') and os.getuid() != 0 and not os.access(cfg.state_dir, os.W_OK):
        if args.verb == 'trip':
            root_args = ['--config', cfg.path, 'trip', '--reason=' + args.reason]
            if args.path is not None:
                root_args.append('--path=' + args.path)
            if args.source is not None:
                root_args.append('--source=' + args.source)
            return as_root(root_args)
        return as_root(argv)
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
