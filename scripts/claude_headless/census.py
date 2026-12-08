"""Generation-bound process evidence. Call on a worker thread, never on the host loop.

``by_binding`` only detects. ``end_orphans`` has exactly one authority: a generation's
witnessed frontend is absent, so nothing its binding descendants serve remains.
Neither function reads or returns the private binding itself.
On real ``/proc``, full process-table scans run in a serialized ephemeral stdlib child
process so worker threads never contend on the core process's GIL.
"""
import hashlib
import json
import os
from pathlib import Path
import pwd
import signal
import subprocess
import sys
import threading
import time

PROC = Path('/proc')
NEON_LOGIN_PATH = Path.home() / '.gemini' / 'antigravity-cli' / 'antigravity-oauth-token'
TERM_S = 10
KILL_S = 10
CHILD_TIMEOUT_S = 30.0
_STRIPPED_ENV_PREFIXES = ('AGY_CONTEXT_', 'CC_CONTEXT_')
_CHILD_LOCK = threading.Lock()
_IN_SUBPROCESS = False


def neon_login_path(login_path=None):
    """The one Neon shared login path constant (overridable for tests via argument or OC_NEON_LOGIN_PATH)."""
    if login_path is not None:
        return Path(login_path).expanduser()
    override = os.environ.get('OC_NEON_LOGIN_PATH')
    if override:
        return Path(override).expanduser()
    return NEON_LOGIN_PATH


def _stat(pid):
    try:
        text = (PROC / str(pid) / 'stat').read_text()
        end = text.rfind(')')
        fields = text[end + 2:].split()
        return {'pid': int(pid), 'command': text[text.find('(') + 1:end], 'state': fields[0],
                'ppid': int(fields[1]), 'start_ticks': fields[19]}
    except (OSError, ValueError, IndexError):
        return None


def _bound(pid, binding_hash, env_name):
    if not binding_hash:
        return False
    try:
        prefix = env_name.encode() + b'='
        raw = (PROC / str(pid) / 'environ').read_bytes()
        return any(part.startswith(prefix) and hashlib.sha256(part[len(prefix):]).hexdigest() == binding_hash
                   for part in raw.split(b'\0'))
    except OSError:
        return False


def _lock_holders(lock_path, processes):
    if lock_path is None:
        return []
    try:
        st = Path(lock_path).stat()
        identity = (os.major(st.st_dev), os.minor(st.st_dev), st.st_ino)
        locks = (PROC / 'locks').read_text().splitlines()
    except OSError:
        return []
    bound = {row['pid'] for row in processes}
    result = {}
    for line in locks:
        fields = line.replace('-> ', '').split()
        try:
            major, minor, inode = fields[5].split(':')
            if (int(major, 16), int(minor, 16), int(inode)) != identity:
                continue
            pid = int(fields[4])
            row = _stat(pid)
            if row:
                result[pid] = {**row, 'binding': pid in bound}
        except (ValueError, IndexError):
            continue
    return list(result.values())


def _child_env():
    """Minimal child environment with session-binding variables removed so a census child never matches a binding."""
    return {k: v for k, v in os.environ.items() if not k.startswith(_STRIPPED_ENV_PREFIXES)}


def _run_in_child(op, payload):
    """Run one pure /proc scan in a serialized ephemeral stdlib child process, completely off the core GIL."""
    request = json.dumps({'op': op, 'payload': payload}, ensure_ascii=False, separators=(',', ':'))
    argv = [sys.executable, '-B', '-S', str(Path(__file__).resolve())]
    with _CHILD_LOCK:
        completed = subprocess.run(
            argv,
            input=request,
            capture_output=True,
            text=True,
            env=_child_env(),
            close_fds=True,
            timeout=CHILD_TIMEOUT_S,
            check=True,
        )
    return json.loads(completed.stdout)


def _by_binding_local(binding_hash, *, env_name, lock_path=None, host_pid=None):
    """In-process /proc pass; one environ read per process. ``host_pid`` attributes defunct children to the host."""
    target_ppid = os.getpid() if host_pid is None else int(host_pid)
    processes, defunct = [], []
    try:
        uptime = float((PROC / 'uptime').read_text().split()[0])
    except (OSError, ValueError, IndexError):
        uptime = time.monotonic()
    hz = os.sysconf('SC_CLK_TCK')
    for path in PROC.iterdir():
        if not path.name.isdigit():
            continue
        row = _stat(int(path.name))
        if row is None:
            continue
        if row['state'] == 'Z' and row['ppid'] == target_ppid:
            defunct.append({**row, 'age_s': max(0, uptime - int(row['start_ticks']) / hz)})
        if _bound(row['pid'], binding_hash, env_name):
            current = _stat(row['pid'])
            if current and current['start_ticks'] == row['start_ticks']:
                processes.append(current)
    return {'processes': processes, 'defunct_children': defunct,
            'lock_holders': _lock_holders(lock_path, processes)}


# @beacon[
#   id=opc@census.by_binding,
#   slice_labels=opc-session-lifecycle,
#   kind=ast,
#   comment=Detects processes carrying a generation's binding, its owner-lock holders and the host's defunct children via a serialized ephemeral stdlib child process on real /proc (off the core GIL); no signal. The separate end_orphans act ends only an absent frontend's binding orphans and reap_defunct reaps an old unowned child in the host process.,
# ]
def by_binding(binding_hash, *, env_name, lock_path=None):
    """One /proc pass; one environ read per process. Optional lock_path adds the generation's lock holders.

    On real ``/proc`` with unpatched local helpers, runs the scan in a serialized ephemeral child process
    with ``host_pid=os.getpid()`` so the core process pays no GIL contention during closes or owner re-reads.
    """
    if (not _IN_SUBPROCESS and PROC == Path('/proc')
            and _stat is _DEFAULT_STAT and _bound is _DEFAULT_BOUND and _lock_holders is _DEFAULT_LOCK_HOLDERS):
        return _run_in_child('by_binding', {
            'binding_hash': binding_hash,
            'env_name': env_name,
            'lock_path': str(lock_path) if lock_path is not None else None,
            'host_pid': os.getpid(),
        })
    return _by_binding_local(binding_hash, env_name=env_name, lock_path=lock_path, host_pid=os.getpid())


def binding_of(record):
    neon = 'host_uuid' in record
    return (record.get('context_binding_hash' if neon else 'context_binding_sha256'),
            'AGY_CONTEXT_BINDING' if neon else 'CC_CONTEXT_BINDING')


def lock_path(record):
    if record.get('owner_lock_path'):
        return record['owner_lock_path']
    run = record.get('run_dir')
    return Path(run) / 'owner.lock' if run else None


def snapshot(record):
    binding_hash, env_name = binding_of(record)
    return by_binding(binding_hash, env_name=env_name, lock_path=lock_path(record))


def frontend_alive(record):
    from .host import witness
    proof = record.get('process_witness')
    return bool(proof and witness(proof['pid']) == proof)


def _signal_bound(row, binding_hash, env_name, sig):
    current = _stat(row['pid'])
    if (not current or current['start_ticks'] != row['start_ticks'] or current['state'] == 'Z'
            or not _bound(row['pid'], binding_hash, env_name)):
        return False
    try:
        os.kill(row['pid'], sig)
        return True
    except ProcessLookupError:
        return False


def _remaining(rows):
    return [row for row in rows if (current := _stat(row['pid']))
            and current['start_ticks'] == row['start_ticks'] and current['state'] != 'Z']


# @beacon[
#   id=opc@census.end_orphans,
#   slice_labels=opc-session-lifecycle,
#   kind=ast,
#   comment=End only an absent frontend's binding orphans, confirming pid start ticks and binding at each SIGTERM or SIGKILL, and never signal this process or a caller-named infrastructure pid; return public outcomes for the host's orphans_ended journal and close_stuck item.,
# ]
def end_orphans(record, *, exclude_pids=()):
    """End an absent frontend's binding orphans, confirmed again at each signal; return only public outcomes.

    The loop's caller journals ``orphans_ended`` with collector / census:orphans.
    A live frontend, or one without a checkable absence, grants no act here.
    ``os.getpid()`` and every ``exclude_pids`` entry are never signalled: a host started from
    a polluted shell carries the same binding itself, and its own service children inherit it.
    """
    from .host import witness
    proof, pid = record.get('process_witness'), record.get('pid')
    if frontend_alive(record) or (not proof and pid and witness(pid) is not None):
        return []
    excluded = {os.getpid()}
    for candidate in exclude_pids:
        if isinstance(candidate, int) and not isinstance(candidate, bool):
            excluded.add(candidate)
    binding_hash, env_name = binding_of(record)
    rows = [row for row in snapshot(record)['processes']
            if row['state'] != 'Z' and row['pid'] not in excluded]
    signalled = []
    for sig, bound in ((signal.SIGTERM, TERM_S), (signal.SIGKILL, KILL_S)):
        for row in _remaining(rows):
            if _signal_bound(row, binding_hash, env_name, sig) and row not in signalled:
                signalled.append(row)
        until = time.monotonic() + bound
        while _remaining(signalled) and time.monotonic() < until:
            time.sleep(min(.05, max(0, until - time.monotonic())))
    alive = {row['pid'] for row in _remaining(signalled)}
    return [{'pid': row['pid'], 'start_ticks': row['start_ticks'],
             'outcome': 'close_stuck' if row['pid'] in alive else 'ended'} for row in signalled]


def reap_defunct(rows, *, live_pids=()):
    """The host's own old zombies only, never a transport's child; waitpid is not a signal."""
    reaped = []
    for row in rows:
        if row['pid'] in live_pids or row.get('age_s', 0) <= 3600:
            continue
        current = _stat(row['pid'])
        if (not current or current['ppid'] != os.getpid() or current['state'] != 'Z'
                or current['start_ticks'] != row['start_ticks']):
            continue
        try:
            if os.waitpid(row['pid'], os.WNOHANG)[0]:
                reaped.append(row['pid'])
        except ChildProcessError:
            pass
    return reaped


def _check_proc_hidepid(proc_root: Path):
    """Return ``(hidepid_value_or_None, error_or_None)`` from ``mounts`` or ``self/mountinfo``."""
    mounts = proc_root / 'mounts'
    mountinfo = proc_root / 'self' / 'mountinfo'
    real_proc = proc_root == Path('/proc')
    for candidate, kind in ((mounts, 'mounts'), (mountinfo, 'mountinfo')):
        try:
            text = candidate.read_text(encoding='utf-8', errors='replace')
        except FileNotFoundError:
            continue
        except OSError as exc:
            return None, f'{kind}_unreadable:{type(exc).__name__}'
        for line in text.splitlines():
            if not line.strip():
                continue
            if kind == 'mounts':
                fields = line.split()
                if len(fields) < 4 or fields[2] != 'proc':
                    continue
                opts = fields[3].split(',')
            else:
                left, sep, right = line.partition(' - ')
                if not sep:
                    continue
                rfields = right.split()
                if not rfields or rfields[0] != 'proc':
                    continue
                lfields = left.split()
                opts = (lfields[5].split(',') if len(lfields) > 5 else []) + (
                    rfields[2].split(',') if len(rfields) > 2 else [])
            for opt in opts:
                if opt.startswith('hidepid='):
                    val = opt.split('=', 1)[1].strip().lower()
                    if val not in ('0', 'off'):
                        return opt, None
        return None, None
    if real_proc:
        return None, 'mounts_missing'
    return None, None


def _file_identity(path: Path):
    try:
        st = path.stat()
        return {'exists': True, 'dev': st.st_dev, 'ino': st.st_ino,
                'size': st.st_size, 'ctime_ns': st.st_ctime_ns, 'mtime_ns': st.st_mtime_ns}
    except FileNotFoundError:
        return {'exists': False, 'dev': None, 'ino': None, 'size': None, 'ctime_ns': None, 'mtime_ns': None}
    except OSError as exc:
        return {'exists': None, 'error': type(exc).__name__}


def _proc_uid(entry: Path, proc_root: Path):
    if proc_root != Path('/proc'):
        status = entry / 'status'
        try:
            for line in status.read_text(encoding='utf-8', errors='replace').splitlines():
                if line.startswith('Uid:'):
                    parts = line.split()
                    if len(parts) >= 2 and parts[1].isdigit():
                        return int(parts[1])
                    break
        except FileNotFoundError:
            pass
        except OSError:
            pass
    return entry.stat().st_uid


def _stat_at(proc_root: Path, pid: int):
    """Read the process witness and thread count; a zombie leader can still have live threads."""
    text = (proc_root / str(pid) / 'stat').read_text(encoding='utf-8', errors='replace')
    end = text.rfind(')')
    fields = text[end + 2:].split()
    return {'pid': int(pid), 'command': text[text.find('(') + 1:end], 'state': fields[0],
            'ppid': int(fields[1]), 'threads': int(fields[17]), 'start_ticks': fields[19]}


def _agy_environ(proc_root: Path, pid: int):
    """Read only public session/generation env vars and the SHA-256 of AGY_CONTEXT_BINDING (never raw)."""
    session_id = None
    generation = None
    binding_hash = None
    try:
        raw = (proc_root / str(pid) / 'environ').read_bytes()
    except OSError:
        return session_id, generation, binding_hash
    for part in raw.split(b'\0'):
        if part.startswith(b'AGY_CONTEXT_EXECUTION_ID='):
            val = part[len(b'AGY_CONTEXT_EXECUTION_ID='):].decode('utf-8', errors='replace').strip()
            if val:
                session_id = val
        elif part.startswith(b'AGY_CONTEXT_GENERATION='):
            val = part[len(b'AGY_CONTEXT_GENERATION='):].decode('utf-8', errors='replace').strip()
            if val.isdigit():
                generation = int(val)
        elif part.startswith(b'AGY_CONTEXT_BINDING='):
            val = part[len(b'AGY_CONTEXT_BINDING='):]
            if val:
                binding_hash = hashlib.sha256(val).hexdigest()
    return session_id, generation, binding_hash


# @beacon[
#   id=opc@census._agy_processes_scan,
#   slice_labels=opc-session-lifecycle,
#   kind=ast,
#   comment=Scans exact agy names machine-wide (off-process in a serialized stdlib child on real /proc when off_process=True); full quiet names the exact host-user systemd --user and its sd-pam fd exemptions; every other unreadable host-user table remains unknown; gate-open is process-only.,
# ]
def _agy_processes_scan(*, proc_root=None, login_path=None, host_uid=None, include_binding_hash=False,
                        include_login=True, off_process=False):
    """Read exact ``comm == 'agy'`` for every user, optionally checking the login file too.

    ``include_login=False`` is the gate-open process check, not a login-holder proof:
    its holder scope and login observations are null, and it never reads fd tables.
    Full quiet exempts failed fd reads only for the host user's exact
    /usr/lib/systemd/systemd --user (parent 1) and its same-uid (sd-pam)
    child (DR-20261208-041), naming each in login_fd_exemptions. Readable
    holders still answer no; every other unreadable host-user table is unknown.
    A witnessed single-thread zombie has already released its files;
    its name still participates in the machine-wide agy check. A zombie leader
    with other threads is not exempt: those threads can still hold files.
    """
    root = Path(proc_root) if proc_root is not None else PROC
    login = neon_login_path(login_path)
    uid_self = os.geteuid() if host_uid is None else int(host_uid)
    if (off_process and not _IN_SUBPROCESS and root == Path('/proc')
            and _file_identity is _DEFAULT_FILE_IDENTITY
            and Path.iterdir is _DEFAULT_PATH_ITERDIR
            and os.readlink is _DEFAULT_OS_READLINK
            and Path.read_bytes is _DEFAULT_PATH_READ_BYTES
            and Path.read_text is _DEFAULT_PATH_READ_TEXT):
        return _run_in_child('agy_processes_scan', {
            'proc_root': str(root),
            'login_path': str(login),
            'host_uid': uid_self,
            'include_binding_hash': bool(include_binding_hash),
            'include_login': bool(include_login),
        })
    observed_start = time.time()

    login_str = str(login)
    try:
        login_real = os.path.realpath(login_str) if include_login else login_str
    except OSError:
        login_real = login_str
    login_name = login.name

    hidepid, mount_err = _check_proc_hidepid(root)
    complete = (hidepid is None and mount_err is None)
    login_before = _file_identity(login) if include_login else {'exists': None}
    if include_login and login_before.get('exists') is None:
        complete = False
    scope = {
        'agy_processes': 'all_users',
        'token_holders': f'uid:{uid_self}' if include_login else None,
        'observation_only': True,
    }

    processes = []
    holders = []
    login_fd_exemptions = []
    user_managers = set()
    fd_candidates = []
    not_inspected = {}
    comm_errors = []
    fd_unread = 0
    host_fd_unread = 0
    uid_names = {}

    def _username(uid: int) -> str:
        name = uid_names.get(uid)
        if name is None:
            try:
                name = pwd.getpwuid(uid).pw_name
            except KeyError:
                name = str(uid)
            uid_names[uid] = name
        return name

    try:
        entries = list(root.iterdir())
    except OSError as exc:
        observed_end = time.time()
        return {
            'verdict': 'unknown', 'quiet': None, 'complete': False,
            'reason': f'proc_unreadable:{type(exc).__name__}',
            'processes': [], 'token_holders': [], 'login_fd_exemptions': [], 'not_inspected': {},
            'fd_unread': 0, 'host_fd_unread': 0, 'comm_errors': [],
            'login_file': {'path': login_str, 'exists': login_before.get('exists'),
                           'changed_during_scan': False if include_login else None},
            'observed_at': {'start': observed_start, 'end': observed_end},
            'scope': scope,
            'gate': None, 'login_account': None, 'stale': None,
        }

    for entry in entries:
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        try:
            comm = (entry / 'comm').read_text(encoding='utf-8', errors='replace').rstrip('\r\n')
        except (FileNotFoundError, ProcessLookupError):
            continue  # exited during scan; not counted
        except OSError as exc:
            comm_errors.append({'pid': pid, 'error': type(exc).__name__})
            complete = False
            continue

        try:
            uid = _proc_uid(entry, root)
        except (FileNotFoundError, ProcessLookupError):
            continue
        except OSError as exc:
            comm_errors.append({'pid': pid, 'error': type(exc).__name__})
            complete = False
            continue
        user = _username(uid)

        if comm == 'agy':
            try:
                st_row = _stat_at(root, pid)
            except (FileNotFoundError, ProcessLookupError):
                continue
            except (OSError, ValueError, IndexError):
                st_row = {'ppid': None, 'start_ticks': None}
            ppid = st_row.get('ppid')
            parent_comm = None
            if ppid is not None:
                try:
                    parent_comm = (root / str(ppid) / 'comm').read_text(
                        encoding='utf-8', errors='replace').rstrip('\r\n')
                except OSError:
                    parent_comm = None
            session_id, generation, binding_hash = _agy_environ(root, pid)
            row = {
                'pid': pid,
                'start_ticks': st_row.get('start_ticks'),
                'user': user,
                'parent': {'pid': ppid, 'comm': parent_comm},
                'session': session_id,
                'generation': generation,
                'known': None,
                'owner': 'outside' if (session_id is None and binding_hash is None) else None,
                'account': None,
            }
            if include_binding_hash:
                row['_binding_hash'] = binding_hash
            processes.append(row)

        if not include_login:
            continue

        if uid != uid_self:
            not_inspected[user] = not_inspected.get(user, 0) + 1
            fd_unread += 1
            continue

        stat_row = {}
        try:
            stat_row = _stat_at(root, pid)
            if stat_row['state'] == 'Z' and stat_row['threads'] == 1:
                continue  # exit_files ran before TASK_ZOMBIE; no descriptor can remain open
        except (OSError, ValueError, IndexError):
            pass  # no zombie proof: inspect fds normally, retaining unknown on a failed read

        ppid = stat_row.get('ppid')
        if comm == 'systemd' and ppid == 1:
            try:
                if (entry / 'cmdline').read_bytes() == b'/usr/lib/systemd/systemd\0--user\0':
                    user_managers.add(pid)
            except OSError:
                pass  # no exact manager identity: a failed fd read still means unknown
        fd_candidates.append((entry, pid, comm, user, ppid))

    # Identify every eligible manager before checking its children: /proc order is arbitrary.
    for entry, pid, comm, user, ppid in fd_candidates:
        exemption = None
        if pid in user_managers:
            exemption = 'host_user_manager'
        elif comm == '(sd-pam)' and ppid in user_managers:
            exemption = 'host_user_manager_sd_pam'
        exempt_row = {'pid': pid, 'comm': comm, 'user': user, 'parent_pid': ppid, 'reason': exemption}
        fd_dir = entry / 'fd'
        try:
            fd_entries = list(fd_dir.iterdir())
        except (FileNotFoundError, ProcessLookupError):
            continue
        except OSError:
            if exemption:
                login_fd_exemptions.append(exempt_row)
                continue
            fd_unread += 1
            host_fd_unread += 1
            complete = False
            continue

        matched_holder = False
        for fd_entry in fd_entries:
            try:
                target = os.readlink(fd_entry)
            except (FileNotFoundError, ProcessLookupError):
                continue
            except OSError:
                if exemption:
                    login_fd_exemptions.append(exempt_row)
                    break
                fd_unread += 1
                host_fd_unread += 1
                complete = False
                break
            clean = target[:-10] if target.endswith(' (deleted)') else target
            hit = (clean == login_str or clean == login_real)
            if not hit and clean.startswith('/') and os.path.basename(clean) == login_name:
                try:
                    if os.path.realpath(clean) == login_real:
                        hit = True
                except OSError:
                    pass
            if not hit and login_before.get('exists') is True:
                try:
                    fst = os.stat(fd_entry)
                    if (fst.st_dev, fst.st_ino) == (login_before['dev'], login_before['ino']):
                        hit = True
                except OSError:
                    pass
            if hit:
                matched_holder = True
                break
        if matched_holder:
            holders.append({'pid': pid, 'comm': comm, 'user': user})

    login_after = _file_identity(login) if include_login else login_before
    observed_end = time.time()
    if not include_login:
        login_changed = None
    elif login_after.get('exists') is None:
        complete = False
        login_changed = False
    elif login_before.get('exists') is None:
        login_changed = False
    else:
        login_changed = (login_before != login_after)

    if processes or holders or login_changed:
        verdict, quiet = 'no', False
        reasons = []
        if processes:
            reasons.append('agy_processes_running')
        if holders:
            reasons.append('login_file_held')
        if login_changed:
            reasons.append('login_file_changed')
        reason = ','.join(reasons)
    elif not complete:
        verdict, quiet = 'unknown', None
        if hidepid is not None:
            reason = f'proc_hidepid:{hidepid}'
        elif mount_err is not None:
            reason = mount_err
        elif comm_errors:
            reason = 'comm_unreadable'
        elif host_fd_unread:
            reason = 'fd_unreadable'
        else:
            reason = 'login_stat_error'
    else:
        verdict, quiet, reason = 'yes', True, None

    return {
        'verdict': verdict,
        'quiet': quiet,
        'complete': complete,
        'reason': reason,
        'processes': processes,
        'token_holders': holders,
        'login_fd_exemptions': login_fd_exemptions,
        'not_inspected': not_inspected,
        'fd_unread': fd_unread,
        'host_fd_unread': host_fd_unread,
        'comm_errors': comm_errors,
        'login_file': {
            'path': login_str,
            'exists': login_after.get('exists'),
            'changed_during_scan': login_changed,
        },
        'observed_at': {'start': observed_start, 'end': observed_end},
        'scope': scope,
        'gate': None,
        'login_account': None,
        'stale': None,
    }


# @beacon[
#   id=opc@census.agy_processes,
#   slice_labels=opc-session-lifecycle,
#   kind=ast,
#   comment=Full machine quiet: exact agy names across all users and no login-file holder; names only the ruled host-user manager and sd-pam fd exemptions; other unreadable host-user tables remain unknown.,
# ]
def agy_processes(*, proc_root=None, login_path=None, host_uid=None):
    """One pass over ``/proc/*/comm``, ``stat``, ``environ`` and host-user ``fd`` links (P2 §4.8.2 (a)).

    Pure detector: signals nothing and never reads the host's records. Answers ``verdict == 'yes'``
    (``quiet is True``) only when the scan is complete, no process of any user has exact program
    name ``agy``, no process of the host user holds the Neon login file open, and the login file's
    identity did not change during the scan, with the explicit DR-20261208-041
    host-user manager and (sd-pam) fd exemptions named in login_fd_exemptions.
    Single-thread zombies hold no open files; every other unreadable host-user
    descriptor table keeps the holder proof unknown.
    """
    return _agy_processes_scan(proc_root=proc_root, login_path=login_path, host_uid=host_uid,
                               include_binding_hash=False)


_DEFAULT_STAT = _stat
_DEFAULT_BOUND = _bound
_DEFAULT_LOCK_HOLDERS = _lock_holders
_DEFAULT_FILE_IDENTITY = _file_identity
_DEFAULT_PATH_ITERDIR = Path.iterdir
_DEFAULT_OS_READLINK = os.readlink
_DEFAULT_PATH_READ_BYTES = Path.read_bytes
_DEFAULT_PATH_READ_TEXT = Path.read_text


def _child_main():
    global _IN_SUBPROCESS
    _IN_SUBPROCESS = True
    request = json.loads(sys.stdin.read())
    op = request['op']
    payload = request['payload']
    if op == 'by_binding':
        result = _by_binding_local(
            payload['binding_hash'],
            env_name=payload['env_name'],
            lock_path=payload.get('lock_path'),
            host_pid=payload.get('host_pid'),
        )
    elif op == 'agy_processes_scan':
        result = _agy_processes_scan(
            proc_root=payload.get('proc_root'),
            login_path=payload.get('login_path'),
            host_uid=payload.get('host_uid'),
            include_binding_hash=payload.get('include_binding_hash', False),
            include_login=payload.get('include_login', True),
            off_process=False,
        )
    else:
        raise ValueError(f'unknown census child operation: {op!r}')
    sys.stdout.write(json.dumps(result, ensure_ascii=False, separators=(',', ':')))


if __name__ == '__main__':
    _child_main()
