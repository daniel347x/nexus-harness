#!/usr/bin/env python3
"""oc_tripwire.py — the sentinel tripwire: the instant a sentinel file goes, halt every agent, reversibly.

Run in WSL through the launcher (the installed copy is standard library only; root verbs re-run themselves under
`sudo -n`):

    oc.sh tripwire status                    each sentinel present and watched, the mode, the watcher, any halt
    oc.sh tripwire mode off|observe|halt     switch the mode (the watcher reloads its config at once)
    oc.sh tripwire resume [--kill-culprits]  continue what the halt froze, restart the timers, put the sentinels back
    oc.sh tripwire place                     create every configured sentinel that is missing (its folder must exist)
    oc.sh tripwire trip --reason TEXT        trip by hand: a panic button, and the door for any outside watcher
    oc.sh tripwire drill [--popup]           the drill: test sentinels and a dummy process tree, nothing real touched
    oc.sh tripwire install [--dest DIR]      install the service as root (--dest: write its files under DIR only)
    oc.sh tripwire watch                     the watcher itself (the system service runs this, as root)

`trip` also takes --reason-file FILE ('-' is stdin): use it, or a quoted heredoc, for long prose and for anything
holding $, a backtick or a quote.

Modes: off (events ignored) · observe (record and alert only) · halt (freeze every agent's tool processes,
interrupt every running turn, pause the timers that could delete or rotate copies out, record, alert).
Detection is the kernel's: inotify on each sentinel and its folder, no polling. How it works, the sentinel list
and going live: docs/tripwire.md. The installed copy (/usr/local/lib/oc-tripwire/commits/<commit>/) depends on nothing in $HOME.
"""
from __future__ import annotations

import argparse
import ctypes
import ctypes.util
import errno
import fcntl
import grp
import hashlib
import json
import os
import pwd
import re
import select
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
import tomllib
import urllib.error
import urllib.request
import base64

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG = '/etc/oc-tripwire/sentinels.toml'
INSTALL_DIR = '/usr/local/lib/oc-tripwire'
UNIT_PATH = '/etc/systemd/system/oc-tripwire.service'
DEFAULT_STATE_DIR = '/var/lib/oc-tripwire'
HALT_LOCK = os.path.join(DEFAULT_STATE_DIR, 'halt.lock')  # Layer 2: the mail units' ConditionPathExists=! gate
STATE_ENV = 'OC_TRIPWIRE_STATE'          # History's halt check reads this state file instead (tests, the drill)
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
SENTINEL_TEXT = (
    'OC SENTINEL: DO NOT DELETE, MOVE OR RENAME THIS FILE.\n\n'
    'It is a tripwire. Deleting or moving it halts every agent on this machine at once (Dan\'s sentinel tripwire:\n'
    'opencode-companion scripts/oc_tripwire.py, docs/tripwire.md). If you are cleaning up this folder, stop: you\n'
    'are about to delete something that matters. To retire a sentinel, first run: oc.sh tripwire mode off\n')

# An agent session: the process itself is exempt; every process beneath it is an agent's tool execution.
DEFAULT_SESSIONS = [
    {'name': 'claude session', 'exe': 'claude'},
    {'name': 'opencode server', 'exe': 'opencode', 'args': ['serve']},
]
# Never frozen (outside the agent trees): the hosts and servers that let every agent be told what happened.
DEFAULT_SERVICES = [
    {'name': 'claude host', 'exe': 'python*', 'args': ['/scripts/claude_host.py']},
    {'name': 'payload proxy', 'exe': 'python*', 'args': ['/proxy/oc_payload_proxy.py']},
    {'name': 'manager app', 'exe': 'python*', 'args': ['/transcription-pane/server.py']},
]
# A session's direct child that is a service, not a tool execution (kept running).
DEFAULT_SESSION_EXEMPT = [
    {'name': 'claude context mcp', 'exe': 'python*', 'args': ['/scripts/claude_context_mcp.py']},
]
# A session's direct child that hosts its shells: kept running (the host can still end them), its children frozen.
DEFAULT_SESSION_PASSTHROUGH = [
    {'name': 'opencode pty daemon', 'exe': 'opencode-pty', 'args': ['daemon']},
]
# Work beneath a service that is frozen anyway: History's daily sweep and trim, run by the Manager App.
DEFAULT_SERVICE_WORK = [
    {'name': 'history sweep', 'under': 'manager app', 'args': ['/scripts/oc_history.py', 'sweep']},
    {'name': 'history sweep', 'under': 'manager app', 'args': ['/scripts/oc.sh', 'history']},
]
# Timers that could rotate a good copy out, delete further, or start new agent work while the halt stands.
DEFAULT_TIMERS = {
    'system': ['wsl-backup-15m', 'wsl-backup-1h', 'wsl-backup-6h', 'wsl-backup-daily', 'wsl-backup-weekly',
               'oc-history-capture', 'oc-history-sweep', 'oc-census', 'oc-archive-daily', 'oc-export', 'oc-engine',
               'oc-desk-sweep', 'oc-mail-claude', 'oc-mail-opencode', 'oc-mail-antigravity', 'oc-mem-claims'],
    'user': ['usage-db-backup', 'oc-strands', 'oc-base-warm'],
}
# The three on-demand mail worker services: a real halt runtime-masks them so nothing can start one past Layer 2.
MAIL_UNITS = ('oc-mail-claude.service', 'oc-mail-opencode.service', 'oc-mail-antigravity.service')
SYSTEM_PROCS = ('init', 'systemd', 'sd-pam', 'dbus-daemon', 'dbus-broker', 'agetty', 'login', 'cron', 'rsyslogd',
                'plan9', 'unattended-upgr', 'wsl-pro-service', 'cloudflared', 'sshd', 'udevadm')
INTERPRETERS = ('python', 'node', 'perl', 'ruby', 'bash', 'sh', 'dash', 'zsh', 'bun', 'deno', 'pwsh')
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


def write_atomic(path: str, data: str, mode: int = 0o644) -> None:
    tmp = f'{path}.tmp.{os.getpid()}'
    with open(tmp, 'w', encoding='utf-8') as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def file_sha256(path: str) -> str | None:
    """SHA-256 of one installed file, read on disk; None when it cannot be read (never a fabricated claim)."""
    try:
        with open(path, 'rb') as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return None


# ----------------------------------------------------------------------------------------------- configuration

class Config:
    """The one configuration: sentinel folders, mode, exemptions, timers, and (drill only) a scoped process universe."""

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
        except KeyError:
            self.uid, self.gid, self.home = os.getuid(), os.getgid(), os.path.expanduser('~')
        self.repo = data.get('repo', REPO_DEFAULT)
        self.folders = [os.path.normpath(f) for f in data.get('folders', [])]
        self.windows_folders = [os.path.normpath(f) for f in data.get('windows_folders', [])]
        self.windows_name = data.get('windows_sentinel_name', WINDOWS_SENTINEL_NAME)
        self.windows_dir = data.get('windows_dir', WINDOWS_DIR)
        self.windows_task = data.get('windows_task', 'oc-tripwire-e')
        self.distro = data.get('distro', os.environ.get('WSL_DISTRO_NAME') or 'Ubuntu')
        self.trip_script = data.get('trip_script', os.path.join(INSTALL_DIR, 'oc_tripwire.py'))
        self.trip_as_root = bool(data.get('trip_as_root', True))
        self.state_dir = data.get('state_dir', DEFAULT_STATE_DIR)
        proc = data.get('processes', {})
        self.sessions = proc.get('sessions', DEFAULT_SESSIONS)
        self.services = proc.get('services', DEFAULT_SERVICES)
        self.session_exempt = proc.get('session_exempt', DEFAULT_SESSION_EXEMPT)
        self.session_passthrough = proc.get('session_passthrough', DEFAULT_SESSION_PASSTHROUGH)
        self.service_work = proc.get('service_work', DEFAULT_SERVICE_WORK)
        timers = data.get('timers', {})
        self.timers_system = timers.get('system', DEFAULT_TIMERS['system'])
        self.timers_user = timers.get('user', DEFAULT_TIMERS['user'])
        self.interrupt_turns = bool(data.get('interrupt_turns', True))
        self.claude_socket = data.get('claude_socket', f'/tmp/opencode/cc-{self.uid}/host.sock')
        self.opencode_base = data.get('opencode_base', 'http://127.0.0.1:4096').rstrip('/')
        self.opencode_service_json = data.get('opencode_service_json',
                                              os.path.join(self.home, '.config/opencode/service.json'))
        self.powershell = data.get('powershell', '/mnt/c/WINDOWS/System32/WindowsPowerShell/v1.0/powershell.exe')
        drill = data.get('drill', {})
        self.drill = bool(drill)
        self.scope_pid = int(drill['scope_pid']) if drill.get('scope_pid') else None
        self.drill_popup = bool(drill.get('popup', False))
        self.drill_password = drill.get('opencode_password')
        if self.drill and not self.scope_pid:
            raise ValueError('a drill config must name scope_pid: the drill never reaches outside its own tree')

    @property
    def state_path(self) -> str:
        return os.path.join(self.state_dir, 'state.json')

    def sentinel(self, folder: str) -> str:
        return os.path.join(folder, self.windows_name if folder in self.windows_folders else self.name)


def load_config(path: str | None = None) -> Config:
    path = path or os.environ.get('OC_TRIPWIRE_CONFIG') or DEFAULT_CONFIG
    with open(path, 'rb') as f:
        return Config(path, tomllib.load(f))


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


# ----------------------------------------------------------------------------------------------- state and log

def read_json(path: str, default=None):
    try:
        with open(path, encoding='utf-8-sig') as f:      # the Windows watcher writes a BOM
            return json.load(f)
    except (OSError, ValueError):
        return default


# @beacon[
#   id=oc-tripwire@halt_in_force,
#   slice_labels=opc-tripwire,opc-history,
#   kind=ast,
#   comment=The one halt check other code reads (History's sweep skips while a halt stands): the tripwire's state file says halted → a reason line; missing or unreadable → None (fail open: no tripwire, no effect).,
# ]
def halt_in_force(path: str | None = None) -> str | None:
    """A one-line reason while a tripwire halt stands, else None. Never raises; unreadable means no halt."""
    path = path or os.environ.get(STATE_ENV) or os.path.join(DEFAULT_STATE_DIR, 'state.json')
    state = read_json(path, {}) or {}
    if isinstance(state, dict) and state.get('state') == 'halted':
        return (f"sentinel tripwire halt {state.get('incident')} in force since {state.get('since')} "
                "(oc.sh tripwire status; resume: oc.sh tripwire resume)")
    return None


class Log:
    """One bounded log: one line per event, rotated once at LOG_MAX. No per-watch, heartbeat or idle lines."""

    def __init__(self, state_dir: str):
        self.path = os.path.join(state_dir, 'tripwire.log')

    def __call__(self, line: str) -> None:
        try:
            if os.path.exists(self.path) and os.path.getsize(self.path) > LOG_MAX:
                os.replace(self.path, self.path + '.1')
            with open(self.path, 'a', encoding='utf-8') as f:
                f.write(f'{now_iso()} {line}\n')
        except OSError:
            pass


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


# ----------------------------------------------------------------------------------------------- processes

class Proc:
    __slots__ = ('pid', 'ppid', 'uid', 'start', 'state', 'argv')

    def __init__(self, pid, ppid, uid, start, state, argv):
        self.pid, self.ppid, self.uid, self.start, self.state, self.argv = pid, ppid, uid, start, state, argv


def read_proc(pid: int) -> Proc | None:
    try:
        with open(f'/proc/{pid}/stat', 'rb') as f:
            rest = f.read().rsplit(b')', 1)[1].split()
        with open(f'/proc/{pid}/cmdline', 'rb') as f:
            raw = f.read()
        uid = os.stat(f'/proc/{pid}').st_uid
    except (OSError, IndexError):
        return None
    argv = [a.decode('utf-8', 'surrogateescape') for a in raw.split(b'\0')]
    while argv and argv[-1] == '':
        argv.pop()
    if len(argv) == 1 and ' ' in argv[0] and not os.path.exists(argv[0]):
        argv = argv[0].split()          # a rewritten title (setproctitle, perl $0): read it as words
    return Proc(pid, int(rest[1]), uid, rest[19].decode(), rest[0].decode(), argv)


def scan() -> dict[int, Proc]:
    procs = {}
    for entry in os.listdir('/proc'):
        if entry.isdigit():
            p = read_proc(int(entry))
            if p is not None and p.argv:          # kernel threads have no argv
                procs[p.pid] = p
    return procs


def children_index(procs: dict[int, Proc]) -> dict[int, list[int]]:
    kids: dict[int, list[int]] = {}
    for p in procs.values():
        kids.setdefault(p.ppid, []).append(p.pid)
    for v in kids.values():
        v.sort()
    return kids


def descendants(pid: int, kids: dict[int, list[int]]) -> list[int]:
    """Breadth first: every parent before its children (the freeze order)."""
    out, queue = [], list(kids.get(pid, []))
    while queue:
        c = queue.pop(0)
        out.append(c)
        queue.extend(kids.get(c, []))
    return out


def rule_matches(rule: dict, argv: list[str]) -> bool:
    if not argv or not (rule.get('exe') or rule.get('args')):
        return False
    exe = rule.get('exe')
    base = os.path.basename(argv[0])
    if exe and not (base == exe or (exe.endswith('*') and base.startswith(exe[:-1]))):
        return False
    for a in rule.get('args') or ():
        if not any(el == a or (a.startswith('/') and el.endswith(a)) for el in argv):
            return False
    return True


def first_match(rules: list[dict], argv: list[str]) -> dict | None:
    return next((r for r in rules if rule_matches(r, argv)), None)


def is_deleter(argv: list[str]) -> str | None:
    """What delete this command line is running, read structurally from its argv; None when it shows none."""
    if not argv:
        return None
    base, args = os.path.basename(argv[0]), argv[1:]
    flags = [a for a in args if a.startswith('-') and not a.startswith('--')]
    if base == 'rm' and ('--recursive' in args or any(('r' in a[1:] or 'R' in a[1:]) for a in flags)):
        return 'rm -r'
    if base == 'rmdir' and ('-p' in args or '--parents' in args):
        return 'rmdir -p'
    if base == 'find' and ('-delete' in args or (any(a in ('-exec', '-execdir') for a in args)
                                                 and any(os.path.basename(a) == 'rm' for a in args))):
        return 'find -delete'
    if base in ('shred', 'srm', 'wipe'):
        return base
    if base == 'rsync' and any(a.startswith('--delete') for a in args):
        return 'rsync --delete'
    if base == 'git' and 'clean' in args:
        return 'git clean'
    if base.startswith(INTERPRETERS):
        text = ' '.join(args)
        if 'rmtree' in text:
            return 'rmtree'
        if 'rimraf' in text or 'rmSync' in text or 'Remove-Item' in text:
            return 'recursive delete in script'
        if re.search(r'(?:^|[\s;&|(])rm\s+(?:-\S*[rR]|--recursive)', text):
            return 'shell rm -r'
    return None


def in_zone(path: str, zone: list[str]) -> bool:
    return any(path == z or path.startswith(z.rstrip('/') + '/') for z in zone)


def proc_links(pid: int, argv: list[str], zone: list[str]) -> dict:
    """How a process touches the zone: cwd inside it, a path argument at or above it, open handles (dirs) in it."""
    out = {'cwd': None, 'cwd_in_zone': False, 'arg': None, 'fds': 0, 'dirfds': 0}
    try:
        out['cwd'] = os.readlink(f'/proc/{pid}/cwd')
        out['cwd_in_zone'] = in_zone(out['cwd'], zone)
    except OSError:
        pass
    for a in argv[1:]:
        if a.startswith('-') or not a or len(a) > 4096:
            continue
        p = os.path.normpath(a if a.startswith('/') else os.path.join(out['cwd'] or '/', a)) if ('/' in a or out['cwd']) else None
        if p and (in_zone(p, zone) or any(z == p or z.startswith(p.rstrip('/') + '/') for z in zone)):
            out['arg'] = p
            break
    try:
        for fd in os.listdir(f'/proc/{pid}/fd'):
            try:
                target = os.readlink(f'/proc/{pid}/fd/{fd}')
            except OSError:
                continue
            if target.startswith('/') and in_zone(target, zone):
                out['fds'] += 1
                if os.path.isdir(target):
                    out['dirfds'] += 1
    except OSError:
        pass
    return out


def environ_ids(pid: int) -> dict:
    """The agent session a process belongs to, from its own environment (Claude and OpenCode export them)."""
    try:
        with open(f'/proc/{pid}/environ', 'rb') as f:
            env = dict(kv.split(b'=', 1) for kv in f.read().split(b'\0') if b'=' in kv)
    except OSError:
        return {}
    out = {}
    for key, name in ((b'CC_CONTEXT_EXECUTION_ID', 'claude'), (b'OPENCODE_SESSION_ID', 'opencode')):
        if env.get(key):
            out[name] = env[key].decode('utf-8', 'replace')
    return out


def system_proc(p: Proc) -> bool:
    base = os.path.basename(p.argv[0]) if p.argv else ''
    return (p.pid == 1 or base.startswith(SYSTEM_PROCS) or base.startswith(('Relay(', 'SessionLead'))
            or (p.argv[0] in ('/init', 'init')))


def crop(text: str, n: int = 300) -> str:
    return text if len(text) <= n else text[:n - 1] + '…'


# @beacon[
#   id=oc-tripwire@plan_freeze,
#   slice_labels=opc-tripwire,opc-pty,
#   kind=ast,
#   comment=Which exact PIDs a halt freezes, read from /proc: every descendant of each top-level agent session (claude, opencode serve), parents before children, minus a session's service children (context MCP) and its shell host itself (the opencode-pty daemon runs on, its shells freeze); History's sweep beneath the Manager App; and, outside the trees, a process deleting in the tripped zone (argv rm -r/find -delete/rmtree with a path link) or a user process walking it with open directory handles. Services, the watcher and system processes are never chosen. Never a name-pattern kill.,
# ]
def plan_freeze(procs: dict[int, Proc], cfg: Config, zone: list[str], *, own: set[int],
                already: set[int] = frozenset(), walkers: bool = True) -> tuple[list[dict], dict]:
    """→ (targets in freeze order, layout) — targets [{pid, start, why, root}] not yet in `already`."""
    kids = children_index(procs)
    universe = set(procs)
    if cfg.scope_pid:
        universe = set(descendants(cfg.scope_pid, kids))
    own_tree = set(own)
    for o in own:
        own_tree.update(descendants(o, kids))
    universe -= own_tree
    sessions = {pid for pid in universe if first_match(cfg.sessions, procs[pid].argv)}

    def under(pid, among):
        seen, q = set(), procs[pid].ppid
        while q in procs and q not in seen and q > 1:
            if q in among:
                return True
            seen.add(q)
            q = procs[q].ppid
        return False

    roots = sorted(pid for pid in sessions if not under(pid, sessions))
    services = sorted(pid for pid in universe if pid not in roots and not under(pid, set(roots))
                      and first_match(cfg.services, procs[pid].argv))
    targets: list[dict] = []
    chosen: set[int] = set()

    def take(pid, why, root):
        if pid in universe and pid not in chosen and pid not in already:
            targets.append({'pid': pid, 'start': procs[pid].start, 'why': why, 'root': root})
        chosen.add(pid)

    for r in roots:
        rule = first_match(cfg.sessions, procs[r].argv)
        for c in kids.get(r, []):
            if first_match(cfg.session_exempt, procs[c].argv):
                continue
            heads = kids.get(c, []) if first_match(cfg.session_passthrough, procs[c].argv) else [c]
            for h in heads:
                take(h, f"tool execution under {rule['name']} {r}", r)
                for d in descendants(h, kids):
                    take(d, f"tool execution under {rule['name']} {r}", r)
    for s in services:
        name = first_match(cfg.services, procs[s].argv)['name']
        work = [w for w in cfg.service_work if w.get('under') == name]
        for d in descendants(s, kids):
            if d in chosen:
                continue
            w = first_match(work, procs[d].argv)
            if w:
                take(d, f"{w['name']} under {name} {s}", s)
                for dd in descendants(d, kids):
                    take(dd, f"{w['name']} under {name} {s}", s)
    if walkers:
        skip = set(roots) | set(services) | chosen
        for s in services:
            skip.update(descendants(s, kids))
        for pid in sorted(universe - skip):
            p = procs[pid]
            if system_proc(p):
                continue
            deleter = is_deleter(p.argv)
            if p.uid == 0 and not deleter:
                continue
            links = proc_links(pid, p.argv, zone)
            linked = links['cwd_in_zone'] or links['arg'] or links['fds']
            if (deleter and linked) or (p.uid != 0 and links['dirfds']):
                take(pid, f"outside the agent trees: {deleter or 'walking'} in the tripped zone", None)
                for d in descendants(pid, kids):
                    take(d, 'child of a process deleting in the tripped zone', None)
    layout = {'roots': [{'pid': r, 'argv': crop(' '.join(procs[r].argv), 160)} for r in roots],
              'services': [{'pid': s, 'argv': crop(' '.join(procs[s].argv), 160)} for s in services]}
    return targets, layout


def stop_exact(target: dict, sig: int, cfg: Config, scope: set[int] | None = None) -> str:
    """One signal to one exact PID, only if it is still the process that was planned (start time unchanged)."""
    pid = target['pid']
    p = read_proc(pid)
    if p is None or p.start != target['start']:
        return 'gone'
    if cfg.scope_pid is not None and scope is not None and pid not in scope:
        return 'refused: outside the drill scope'
    try:
        os.kill(pid, sig)
        return 'sent'
    except ProcessLookupError:
        return 'gone'
    except PermissionError:
        return 'not permitted'


# @beacon[
#   id=oc-tripwire@freeze,
#   slice_labels=opc-tripwire,
#   kind=ast,
#   comment=The halt's first act: SIGSTOP the planned exact PIDs, shell before its children, re-planning until no new process appears (a shell between scan and stop may fork). A live check showed why the order matters: with only its child stopped, a non-interactive bash reports Stopped and runs its next command. Returns each frozen process with argv, cwd and session ids for the record.,
# ]
def freeze(cfg: Config, zone: list[str], *, own: set[int], already: dict[int, dict] | None = None,
           passes: int = 6) -> tuple[list[dict], dict]:
    """SIGSTOP to a fixpoint. `already` (pid → entry) is what an earlier freeze holds; returns the new entries."""
    held = dict(already or {})
    new: list[dict] = []
    layout: dict = {}
    for n in range(passes):
        procs = scan()
        scope = set(descendants(cfg.scope_pid, children_index(procs))) if cfg.scope_pid else None
        targets, layout = plan_freeze(procs, cfg, zone, own=own, already=set(held), walkers=(n == 0 or bool(new)))
        if not targets:
            break
        for t in targets:
            result = stop_exact(t, signal.SIGSTOP, cfg, scope)
            if result == 'sent':
                p = procs[t['pid']]
                try:
                    cwd = os.readlink(f"/proc/{t['pid']}/cwd")
                except OSError:
                    cwd = None
                entry = {**t, 'uid': p.uid, 'argv': crop(' '.join(p.argv), 600), 'frozen_at': now_iso(),
                         'pass': n + 1, 'ids': environ_ids(t['pid']), 'cwd': cwd}
                held[t['pid']] = entry
                new.append(entry)
            else:
                held[t['pid']] = {**t, 'result': result}
    return new, layout


# @beacon[
#   id=oc-tripwire@name_culprits,
#   slice_labels=opc-tripwire,
#   kind=ast,
#   comment=Names the suspected deleter among the frozen processes: a recursive delete in its argv linked to the tripped zone first, then a process walking it with open directory handles, then one whose cwd is in it; each with its reasons, session (CC_CONTEXT_EXECUTION_ID / OPENCODE_SESSION_ID from its environment) and the tool command above it.,
# ]
def name_culprits(frozen: list[dict], zone: list[str], limit: int = 5) -> list[dict]:
    by_pid = {f['pid']: f for f in frozen if 'argv' in f}
    scored = []
    for f in by_pid.values():
        argv = f['argv'].split()
        deleter = is_deleter(argv)
        links = proc_links(f['pid'], argv, zone)
        score = (4 if deleter and (links['arg'] or links['cwd_in_zone'] or links['fds']) else 3 if deleter else
                 2 if links['dirfds'] else 1 if links['cwd_in_zone'] else 0)
        if not score:
            continue
        evidence = (bool(links['dirfds']), bool(links['cwd_in_zone']), bool(links['arg']))
        reasons = [r for r in (deleter and f'runs {deleter}', links['arg'] and f"targets {links['arg']}",
                               links['dirfds'] and f"{links['dirfds']} open directory handle(s) in the zone",
                               links['cwd_in_zone'] and f"cwd {links['cwd']}") if r]
        command = None
        root = f.get('root')
        top = f['pid']
        while root and top in by_pid and by_pid[top].get('root') == root:
            parent = read_proc(top)
            if parent is None or parent.ppid == root or parent.ppid not in by_pid:
                break
            top = parent.ppid
        if top != f['pid'] and top in by_pid:
            command = crop(by_pid[top]['argv'], 400)
        scored.append({'pid': f['pid'], 'score': score, 'argv': crop(f['argv'], 300), 'reasons': reasons,
                       'ids': f.get('ids') or {}, 'root': root, 'tool_command': command, 'start': f['start'],
                       'cwd': links['cwd'], '_evidence': evidence})
    scored.sort(key=lambda c: (c['score'], c['_evidence'], c['pid']), reverse=True)
    for c in scored:
        c.pop('_evidence')
    return scored[:limit]


# ----------------------------------------------------------------------------------------------- run as the user

def user_env(cfg: Config) -> dict:
    env = {'HOME': cfg.home, 'USER': cfg.user, 'LOGNAME': cfg.user, 'LANG': 'C.UTF-8',
           'PATH': '/usr/local/bin:/usr/bin:/bin', 'XDG_RUNTIME_DIR': f'/run/user/{cfg.uid}',
           'DBUS_SESSION_BUS_ADDRESS': f'unix:path=/run/user/{cfg.uid}/bus', 'PYTHONDONTWRITEBYTECODE': '1'}
    interop = os.environ.get('WSL_INTEROP')
    if not interop or not os.path.exists(interop):
        candidates = ['/run/WSL/1_interop'] + sorted(
            os.path.join('/run/WSL', n) for n in (os.listdir('/run/WSL') if os.path.isdir('/run/WSL') else [])
            if n.endswith('_interop'))
        interop = next((c for c in candidates if os.path.exists(c)), None)
    if interop:
        env['WSL_INTEROP'] = interop
    return env


def run_as_user(cfg: Config, argv: list[str], *, timeout: float, cwd: str = '/') -> subprocess.CompletedProcess:
    """Run as the configured user (never as root): the host socket checks its caller's uid; steers speak as the user."""
    kw = {}
    if os.getuid() == 0 and cfg.uid != 0:
        kw = {'user': cfg.uid, 'group': cfg.gid, 'extra_groups': os.getgrouplist(cfg.user, cfg.gid)}
    return subprocess.run(argv, env=user_env(cfg), cwd=cwd, capture_output=True, text=True, timeout=timeout, **kw)


# ----------------------------------------------------------------------------------------------- interrupts

# @beacon[
#   id=oc-tripwire@host_call,
#   slice_labels=opc-tripwire,
#   kind=ast,
#   comment=One request on the Claude host's socket, one reply. Its one retried answer is ReaderUnavailable (contract rev 1 §6: the core sends it at once, without running the verb, when its Reader is gone or full), asked again until the call's timeout has passed since the first attempt, so the trip's list walk and its interrupt pass never break on it; every other refusal raises, and nothing that may have run is ever sent twice.,
# ]
def host_call(socket_path: str, method: str, timeout: float = 20.0, **params):
    """One request on the Claude host's local socket (8-byte length + JSON, its wire format); one reply.

    `{"ok": false, "error": "ReaderUnavailable…"}` means the verb never ran (the core answers it at once when its
    Reader is gone or its queue is full), so it alone is asked again, after a short pause, until `timeout` seconds have
    passed since the first attempt. Any other refusal, a lost reply or a connection error raises as before: a request
    that may have run is never sent twice."""
    data = json.dumps({'method': method, 'params': params, 'caller': 'oc_tripwire'}).encode()  # P1 §5.1's label
    pauses = (0.1, 0.2, 0.5, 1.0)   # seconds between asks after ReaderUnavailable, the last one repeating
    deadline, attempt = time.monotonic() + timeout, 0
    while True:
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(timeout if attempt == 0 else max(0.1, deadline - time.monotonic()))
            s.connect(socket_path)
            s.sendall(struct.pack('!Q', len(data)) + data)

            def exact(n):
                buf = bytearray()
                while len(buf) < n:
                    chunk = s.recv(min(65536, n - len(buf)))
                    if not chunk:
                        raise ConnectionError('host closed the connection')
                    buf.extend(chunk)
                return bytes(buf)

            reply = json.loads(exact(struct.unpack('!Q', exact(8))[0]))
        if reply.get('ok'):
            return reply.get('result')
        from claude_headless.errors import READER_UNAVAILABLE, decode_error
        decoded = decode_error(reply)
        pause = pauses[min(attempt, len(pauses) - 1)]
        if decoded is None or decoded[0]['code'] != READER_UNAVAILABLE or time.monotonic() + pause >= deadline:
            if decoded is not None:
                err_obj, legacy_type = decoded
                label = legacy_type or err_obj['code']
                raise RuntimeError(f"{label}: {err_obj['message']}")
            raise RuntimeError(f"{reply.get('error')}: {reply.get('message')}")
        time.sleep(pause)
        attempt += 1


def host_rows(socket_path: str) -> list[dict]:
    rows, cursor = [], None
    for _ in range(100):
        reply = host_call(socket_path, 'list', paged=True, cursor=cursor)
        if isinstance(reply, list):
            return reply
        rows.extend(reply.get('records') or [])
        if not reply.get('has_more'):
            return rows
        cursor = reply.get('cursor')
    return rows


def running_turn(r: dict) -> bool:
    return (r.get('owner') == 'host' and r.get('state') not in ('exited', 'exited_draining', 'launch_failed')
            and (r.get('native_session_state') == 'running' or r.get('primary_turn_open') is True))


def claude_interrupt_child(socket_path: str, authority: str, reason: str, timeout: float) -> dict:
    """In the user's own process: list the host's sessions, interrupt every running turn (in parallel)."""
    out = {'interrupted': [], 'errors': [], 'sessions': {}}
    rows = host_rows(socket_path)
    for r in rows:
        if r.get('owner') == 'host' and r.get('state') not in ('exited', 'launch_failed'):
            labels = r.get('labels') if isinstance(r.get('labels'), dict) else {}
            out['sessions'][r.get('execution_id')] = {
                'pid': r.get('pid'), 'role': r.get('role'), 'program': r.get('program') or labels.get('program'),
                'socket': r.get('socket') or labels.get('socket'), 'title': crop(str(labels.get('title') or ''), 120),
                'running': running_turn(r)}
    busy = [r for r in rows if running_turn(r)]

    def one(r):
        try:
            receipt = host_call(socket_path, 'interrupt', timeout=timeout, execution_id=r['execution_id'],
                                generation=r.get('generation'), authority=authority, cancel_queued=True,
                                reason=reason) or {}
            out['interrupted'].append({'execution_id': r['execution_id'], 'state': receipt.get('state'),
                                       'request_id': receipt.get('request_id')})
        except Exception as error:  # noqa: BLE001 — every refusal is recorded, none retried
            out['errors'].append({'execution_id': r['execution_id'], 'error': crop(f'{type(error).__name__}: {error}', 200)})

    threads = [threading.Thread(target=one, args=(r,), daemon=True) for r in busy]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout + 5)
    return out


# @beacon[
#   id=oc-tripwire@interrupt_turns,
#   slice_labels=opc-tripwire,
#   kind=ast,
#   comment=Interrupts every running agent turn through each host's own control so nothing new starts: Claude through the host socket's correlated interrupt, run as the user (the host checks its caller's uid), the same control oc.sh unbog interrupt sends; OpenCode through POST /api/session/ID/interrupt with the password read at arm time. Live check: Claude Code then SIGTERMs and kills the frozen tool tree within ~7 s; the turn ends aborted_tools, never hangs.,
# ]
def interrupt_turns(cfg: Config, incident_id: str, password: str | None) -> dict:
    authority = (f'Sentinel tripwire halt {incident_id}: a sentinel file went; every running agent turn is '
                 'interrupted so nothing new starts (oc.sh tripwire, docs/tripwire.md)')
    out = {'claude': None, 'opencode': None}
    try:
        r = run_as_user(cfg, [sys.executable, '-I', os.path.abspath(__file__), '_claude-interrupt', '--socket',
                              cfg.claude_socket, '--authority', authority, '--reason', 'sentinel tripwire halt'],
                        timeout=60)
        out['claude'] = json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else {
            'error': crop((r.stdout + r.stderr).strip(), 300) or f'exit {r.returncode}'}
    except Exception as error:  # noqa: BLE001
        out['claude'] = {'error': crop(f'{type(error).__name__}: {error}', 300)}
    if password is None:
        out['opencode'] = {'error': 'no OpenCode password read at arm time (service.json unreadable)'}
        return out
    auth = 'Basic ' + base64.b64encode(f'opencode:{password}'.encode()).decode()

    def req(method, path):
        rq = urllib.request.Request(cfg.opencode_base + path, method=method,
                                    headers={'Authorization': auth, 'Accept': 'application/json'})
        with urllib.request.urlopen(rq, timeout=10) as resp:
            body = resp.read()
            return resp.status, (json.loads(body) if body else None)

    try:
        _, active = req('GET', '/api/session/active')
        active = active.get('data', active) if isinstance(active, dict) else {}
        done = []
        for sid in sorted(active if isinstance(active, dict) else []):
            try:
                status, _ = req('POST', f'/api/session/{sid}/interrupt')
                done.append({'session': sid, 'status': status})
            except (urllib.error.URLError, OSError, ValueError) as error:
                done.append({'session': sid, 'error': crop(str(error), 200)})
        out['opencode'] = {'interrupted': done}
    except (urllib.error.URLError, OSError, ValueError) as error:
        out['opencode'] = {'error': crop(f'{type(error).__name__}: {error}', 300)}
    return out


# ----------------------------------------------------------------------------------------------- timers

def systemctl(cfg: Config, scope: str, *args: str, timeout: float = 30) -> subprocess.CompletedProcess:
    if scope == 'user':
        if os.getuid() == 0:
            return run_as_user(cfg, ['systemctl', '--user', *args], timeout=timeout)
        return subprocess.run(['systemctl', '--user', *args], capture_output=True, text=True, timeout=timeout)
    return subprocess.run(['systemctl', *args], capture_output=True, text=True, timeout=timeout)


def unit_states(cfg: Config, scope: str, units: list[str]) -> dict[str, str]:
    if not units:
        return {}
    r = systemctl(cfg, scope, 'is-active', *units)
    lines = r.stdout.split()
    return {u: (lines[i] if i < len(lines) else 'unknown') for i, u in enumerate(units)}


# @beacon[
#   id=oc-tripwire@pause_timers,
#   slice_labels=opc-tripwire,
#   kind=ast,
#   comment=Stops each configured timer that is active (backups, History capture, archive, the nexus-data export, the Desk's sweep, the three on-demand mail workers oc-mail-claude, oc-mail-opencode and oc-mail-antigravity, usage-db backup rotation, the strands waker, and two that start agent work: the memory's claim writer and the fork-base warmer) and freezes its service if a run is under way (the engine's keeper, oc-engine.service, has no timer: a halt freezes it) (systemctl freeze, cgroup v2); then runtime-masks the three mail worker services (systemctl mask --runtime) so no launch can start one while the halt stands, recording the masked units; records exactly what it changed so resume undoes only that. dry_run (the drill) reads states and prints the commands, changing and masking nothing.,
# ]
def pause_timers(cfg: Config, *, dry_run: bool) -> dict:
    out = {'stopped': [], 'frozen': [], 'masked': [], 'commands': [], 'errors': []}
    for scope, names in (('system', cfg.timers_system), ('user', cfg.timers_user)):
        if not names:
            continue
        try:
            timers = unit_states(cfg, scope, [f'{n}.timer' for n in names])
            services = unit_states(cfg, scope, [f'{n}.service' for n in names])
        except (OSError, subprocess.SubprocessError) as error:
            out['errors'].append(f'{scope}: {error}')
            continue
        stop = [u for u, s in timers.items() if s == 'active']
        running = [u for u, s in services.items() if s in ('active', 'activating', 'reloading')]
        prefix = ['systemctl'] + (['--user'] if scope == 'user' else [])
        if stop:
            out['commands'].append(' '.join(prefix + ['stop', *stop]))
        for u in running:
            out['commands'].append(' '.join(prefix + ['freeze', u]))
        if dry_run:
            out.setdefault('dry_run', {})[scope] = {'timers': timers, 'services': services}
            continue
        if stop:
            r = systemctl(cfg, scope, 'stop', *stop)
            (out['stopped'] if r.returncode == 0 else out['errors']).extend(
                [{'scope': scope, 'unit': u} for u in stop] if r.returncode == 0 else [crop(r.stderr, 200)])
        for u in running:
            r = systemctl(cfg, scope, 'freeze', u)
            if r.returncode == 0:
                out['frozen'].append({'scope': scope, 'unit': u})
            else:
                out['errors'].append(crop(f'freeze {u}: {r.stderr.strip()}', 200))
    out['commands'].append(' '.join(['systemctl', 'mask', '--runtime', *MAIL_UNITS]))
    if not dry_run:
        r = systemctl(cfg, 'system', 'mask', '--runtime', *MAIL_UNITS)
        if r.returncode == 0:
            out['masked'].extend(MAIL_UNITS)
        else:
            out['errors'].append(crop(f"mask: {r.stderr.strip()}", 200))
    return out


def restore_timers(cfg: Config, paused: dict) -> list[str]:
    done = []
    masked = [m['unit'] if isinstance(m, dict) else m for m in paused.get('masked') or []]
    if masked:
        r = systemctl(cfg, 'system', 'unmask', '--runtime', *masked)
        done.append(f"unmask {' '.join(masked)}: {'ok' if r.returncode == 0 else crop(r.stderr.strip(), 120)}")
    for f in paused.get('frozen', []):
        r = systemctl(cfg, f['scope'], 'thaw', f['unit'])
        done.append(f"thaw {f['unit']}: {'ok' if r.returncode == 0 else crop(r.stderr.strip(), 120)}")
    for s in paused.get('stopped', []):
        r = systemctl(cfg, s['scope'], 'start', s['unit'])
        done.append(f"start {s['unit']}: {'ok' if r.returncode == 0 else crop(r.stderr.strip(), 120)}")
    return done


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
#   comment=Composes the pop-up and the message to the Manager on duty from the record: what went and when, what was frozen and interrupted, the suspected culprit and its session, the timers paused, the record's path, resume. A real trip carries Dan's ruling [ap:9P73OJ] verbatim with the fork and forklift commands (Opus 5.5 max, empowered to recon, restore from the 15-minute backups, resume or keep the halt); a drill says it authorizes nothing.,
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
    #   comment=The watcher's event loop: blocks on the inotify fd (no polling), classifies each event (a sentinel deleted or moved away, its folder deleted or moved, a hand trip in the inbox, a config change, a folder or sentinel coming back), trips at once, re-arms watches whose folders come back, reloads the config on a mode switch. A halt that stands across a restart re-pauses its timers.,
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
    #   comment=The halt itself, within a second of the event: a real halt (never a drill) atomically writes the mail gate /var/lib/oc-tripwire/halt.lock at the start, before anything is frozen or paused; halt mode freezes first (freeze), then writes the record and the halted state, pauses the timers; a background step names the culprit, interrupts every running turn, pops up the Windows alert and messages the Manager on duty (oc.sh steer --tripwire). observe records and alerts only; off logs one line. A further trip while halted freezes again and is appended to the same record.,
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
#   comment=Deploys the E: side from the repository: copies scripts/windows/oc_tripwire_watch.ps1 to C:\\ProgramData\\oc-tripwire\\, writes its config.json from the TOML (the mode, the E: folders, the wsl.exe trip command), and registers and starts the logon task oc-tripwire-e through the script's own -Install, run as the user.,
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
#   comment=`oc.sh tripwire resume`: on a successful real halt (never a drill), once the culprit check has passed and before thawing, unlinks the mail gate /var/lib/oc-tripwire/halt.lock; refuses while a named culprit is still alive unless --kill-culprits (SIGKILL each culprit's whole tool tree, exact PIDs, start time checked) or --force (a refusal leaves the gate standing); then SIGCONT every other frozen process children first (so no shell sees a stop and runs on), unmasks the halted mail units and thaws and restarts exactly the timers the halt paused, puts the missing sentinels back, marks the state armed and lists the interrupted sessions to wake.,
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
#   comment=`oc.sh tripwire status`: the mode, the WSL watcher (armed.json, its pid alive) and each ext4 sentinel present and watched, the live Linux watcher's commit-addressed installed file and its SHA-256 from oc-tripwire.service's MainPID cmdline, the Windows watcher .ps1 file's SHA-256 read on disk, then the E: side through windows_status (the Windows watcher's heartbeat under 660 s, its task, each E: sentinel), and any halt in force; exit 0 only when every sentinel on both sides is present and watched,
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
#   comment=Installs a self-contained commit-addressed copy under /usr/local/lib/oc-tripwire/commits/<commit>/oc_tripwire.py (no sidecar manifest), removes the legacy unversioned script, updates the unit and Windows watcher, and restarts without adding runtime-store dependencies to watch().,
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
#   comment=`oc.sh tripwire trip`: the door into the watcher's inbox (state_dir/trips/), used by hand as a panic button and by the Windows watcher (--source windows); the note carries the path, the reason, the source and the tripped folder as its zone,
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
