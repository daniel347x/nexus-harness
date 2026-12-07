"""Generation-bound process evidence. Call on a worker thread, never on the host loop.

``by_binding`` only detects. ``end_orphans`` has exactly one authority: a generation's
witnessed frontend is absent, so nothing its binding descendants serve remains.
Neither function reads or returns the private binding itself.
"""
import hashlib
import os
from pathlib import Path
import signal
import time

PROC = Path('/proc')
TERM_S = 10
KILL_S = 10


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


# @beacon[
#   id=opc@census.by_binding,
#   slice_labels=opc-session-lifecycle,
#   kind=ast,
#   comment=Detects processes carrying a generation's binding, its owner-lock holders and the host's defunct children; no signal. The separate end_orphans act ends only an absent frontend's binding orphans and reap_defunct reaps an old unowned child.,
# ]
def by_binding(binding_hash, *, env_name, lock_path=None):
    """One /proc pass; one environ read per process. Optional lock_path adds the generation's lock holders."""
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
        if row['state'] == 'Z' and row['ppid'] == os.getpid():
            defunct.append({**row, 'age_s': max(0, uptime - int(row['start_ticks']) / hz)})
        if _bound(row['pid'], binding_hash, env_name):
            current = _stat(row['pid'])
            if current and current['start_ticks'] == row['start_ticks']:
                processes.append(current)
    return {'processes': processes, 'defunct_children': defunct,
            'lock_holders': _lock_holders(lock_path, processes)}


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
#   comment=End only an absent frontend's binding orphans, confirming pid start ticks and binding at each SIGTERM or SIGKILL; return public outcomes for the host's orphans_ended journal and close_stuck item.,
# ]
def end_orphans(record):
    """End an absent frontend's binding orphans, confirmed again at each signal; return only public outcomes.

    The loop's caller journals ``orphans_ended`` with collector / census:orphans.
    A live frontend, or one without a checkable absence, grants no act here.
    """
    from .host import witness
    proof, pid = record.get('process_witness'), record.get('pid')
    if frontend_alive(record) or (not proof and pid and witness(pid) is not None):
        return []
    binding_hash, env_name = binding_of(record)
    rows = [row for row in snapshot(record)['processes'] if row['state'] != 'Z']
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
