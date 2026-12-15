"""Install the capture, Keep sweep, daily archive and census systemd pairs through one table."""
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
UNIT_PAIRS = (
    (SERVICE, TIMER),
    ('oc-history-sweep.service', 'oc-history-sweep.timer'),
    ('oc-archive-daily.service', 'oc-archive-daily.timer'),
    ('oc-census.service', 'oc-census.timer'),
)
UNITS = tuple(name for pair in UNIT_PAIRS for name in pair)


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
    done = subprocess.run(
        ['systemctl', 'show', '--property=Id,LoadState,UnitFileState,ActiveState,NeedDaemonReload', *names],
        capture_output=True,
        text=True,
    )
    if done.returncode != 0:
        detail = (done.stderr or done.stdout).strip() or f'exit {done.returncode}'
        raise RuntimeError(f"systemctl show {' '.join(names)}: {detail}")
    rows = {}
    for block in done.stdout.strip().split('\n\n'):
        row = dict(line.split('=', 1) for line in block.splitlines() if '=' in line)
        if row.get('Id') in names:
            rows[row['Id']] = row
    return rows


def _enabled_and_active(state):
    return state.get('UnitFileState') == 'enabled' and state.get('ActiveState') == 'active'


def timer_status():
    states = _unit_states(TIMER)
    if TIMER not in states:
        raise RuntimeError(f"systemctl show omitted {TIMER}")
    state = states[TIMER]
    if state.get('LoadState') == 'not-found':
        return 'missing'
    if not state.get('UnitFileState'):
        raise RuntimeError(
            f"systemctl show returned empty UnitFileState for {TIMER} (LoadState={state.get('LoadState')!r})"
        )
    if state['UnitFileState'] != 'enabled':
        return state['UnitFileState']
    return 'enabled' if _enabled_and_active(state) else 'inactive'


def _sudo(*command):
    done = subprocess.run(['sudo', '-n', *command], capture_output=True, text=True)
    if done.returncode != 0:
        detail = (done.stderr or done.stdout).strip() or f'exit {done.returncode}'
        raise RuntimeError(f"sudo {' '.join(command)}: {detail}")


# @beacon[
#   id=opc-history@install_capture_units,
#   slice_labels=opc-history,opc-backup,
#   kind=ast,
#   comment=Shared systemd unit installer for oc-history-capture, oc-history-sweep, oc-archive-daily, and oc-census via published_source.stable_entry: compares exact bytes, installs via sudo -n without following symlinks, reloads once, enables missing/inactive timers, and fails loudly on any systemctl/sudo error with zero subprocess timeouts.,
# ]
def install_capture_units(*, dry_run=False):
    """Install all four table pairs without following unit symlinks; a dry run only compares."""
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
            print('History, archive and census unit files unchanged')
        return 0

    for path, text in changes.items():
        # A masked systemd unit is a symlink to /dev/null. Replace the path, not its referent.
        with tempfile.NamedTemporaryFile() as staged:
            staged.write(text.encode('utf-8'))
            staged.flush()
            _sudo('install', '-T', '-m', '0644', staged.name, str(path))
        print(f'installed {path}')

    if changes:
        states = {}
        reload_needed = True
    else:
        states = _unit_states(*UNITS)
        missing = [name for name in UNITS if name not in states]
        if missing:
            raise RuntimeError(f"systemctl show omitted {', '.join(missing)}")
        reload_needed = any(
            states[name].get('LoadState') != 'loaded' or states[name].get('NeedDaemonReload') == 'yes'
            for name in UNITS
        )
    if reload_needed:
        _sudo('systemctl', 'daemon-reload')
    for service, timer in UNIT_PAIRS:
        if reload_needed or not _enabled_and_active(states.get(timer, {})):
            _sudo('systemctl', 'enable', '--now', timer)
            print(f'enabled and started {timer}')
        else:
            print(f'{timer} unchanged (enabled and active)')
    return 0
