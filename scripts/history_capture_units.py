"""Install and inspect the systemd pair for History's compact capture."""
from pathlib import Path
import grp
import os
import pwd
import subprocess
import tempfile

from published_source import stable_entry

HERE = Path(__file__).resolve().parent
UNIT_DIR = Path('/etc/systemd/system')
SERVICE = 'oc-history-capture.service'
TIMER = 'oc-history-capture.timer'
UNITS = (SERVICE, TIMER)


def _quote(text):
    return '"' + text.replace('\\', '\\\\').replace('"', '\\"') + '"'


def _render_units():
    account = pwd.getpwuid(os.getuid())
    group = grp.getgrgid(account.pw_gid).gr_name
    home = 'HOME=' + account.pw_dir.replace('%', '%%')
    if any(c.isspace() or c in "\"'\\" for c in home):
        home = _quote(home)
    launcher = _quote(str(stable_entry('scripts/oc.sh', origin=__file__)).replace('%', '%%').replace('$', '$$'))
    return {name: (HERE / 'systemd' / name).read_text(encoding='utf-8')
            .replace('Group=@USER@', f'Group={group}').replace('@USER@', account.pw_name)
            .replace('HOME=@HOME@', home).replace('"@OC_SH@"', launcher) for name in UNITS}


def _unit_states(*names):
    try:
        done = subprocess.run(['systemctl', 'show', '--property=Id,LoadState,UnitFileState,ActiveState,NeedDaemonReload',
                               *names], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    rows = {}
    for block in done.stdout.strip().split('\n\n'):
        row = dict(line.split('=', 1) for line in block.splitlines() if '=' in line)
        if row.get('Id') in names:
            rows[row['Id']] = row
    return rows


def _enabled_and_active(state):
    return state.get('UnitFileState') == 'enabled' and state.get('ActiveState') == 'active'


def timer_status():
    state = _unit_states(TIMER).get(TIMER, {})
    if state.get('LoadState') == 'not-found':
        return 'missing'
    if not state.get('UnitFileState'):
        return 'unavailable'
    if state['UnitFileState'] != 'enabled':
        return state['UnitFileState']
    return 'enabled' if _enabled_and_active(state) else 'inactive'


def _sudo(*command):
    try:
        done = subprocess.run(['sudo', '-n', *command], capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(f"sudo {' '.join(command)} timed out") from error
    if done.returncode:
        raise RuntimeError(f"sudo {' '.join(command)}: {(done.stderr or done.stdout).strip()}")


# @beacon[
#   id=opc-history@install_capture_units,
#   slice_labels=opc-history,opc-backup,
#   kind=ast,
#   comment=The shared History timer installer for oc.sh history install-capture and oc.sh backup units --install: render for the installing user and the canonical checkout, compare the exact bytes, and install through sudo -n without writing through symlinks. A dry run just compares files; a healthy repeat does not reload or start anything.,
# ]
def install_capture_units(*, dry_run=False):
    """Install the compact capture pair without following unit symlinks, or compare it without running systemctl."""
    if os.geteuid() == 0:
        raise RuntimeError('run as the user that History runs as, not as root; the installer uses sudo -n')

    changes = {}
    for name, text in _render_units().items():
        path = UNIT_DIR / name
        try:
            current = None if path.is_symlink() else path.read_bytes()
        except FileNotFoundError:
            current = None
        if current != text.encode('utf-8'):
            changes[path] = text

    if dry_run:
        for path in changes:
            print(f'would install {path}')
        if not changes:
            print('History capture unit files unchanged')
        return 0

    for path, text in changes.items():
        # A masked systemd unit is a symlink to /dev/null. Replace the path, not its referent.
        with tempfile.NamedTemporaryFile() as staged:
            staged.write(text.encode('utf-8'))
            staged.flush()
            _sudo('install', '-T', '-m', '0644', staged.name, str(path))
        print(f'installed {path}')

    states = {} if changes else _unit_states(*UNITS)
    reload_needed = bool(changes) or any(state.get('LoadState') != 'loaded'
                                         or state.get('NeedDaemonReload') == 'yes'
                                         for state in (states.get(name, {}) for name in UNITS))
    if reload_needed:
        _sudo('systemctl', 'daemon-reload')
    if reload_needed or not _enabled_and_active(states.get(TIMER, {})):
        _sudo('systemctl', 'enable', '--now', TIMER)
        print(f'enabled and started {TIMER}')
    else:
        print(f'{TIMER} unchanged (enabled and active)')
    return 0
