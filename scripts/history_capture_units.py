"""Install the capture, Keep sweep, daily archive and census systemd pairs through one table."""
from pathlib import Path
import grp
import os
import pwd
import subprocess
import tempfile

import oc_tripwire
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


def _resolve_manager(timer, *, registry_path=None, timer_path=None):
    source_timer = HERE / 'systemd' / timer if timer_path is None else Path(timer_path)
    row = oc_tripwire.check_timer_registry_for_enable(
        timer,
        timer_path=source_timer,
        registry_path=registry_path,
    )
    return row['manager']


def _unit_dir_for_manager(manager, *, unit_dir=None):
    if unit_dir is not None:
        return Path(unit_dir)
    if manager == 'system':
        return UNIT_DIR
    if manager == 'user':
        return Path.home() / '.config' / 'systemd' / 'user'
    raise ValueError(f'unsupported systemd manager {manager!r}')


def _systemctl_prefix(manager):
    if manager == 'system':
        return ['systemctl']
    if manager == 'user':
        return ['systemctl', '--user']
    raise ValueError(f'unsupported systemd manager {manager!r}')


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


def _unit_states(*names, manager='system'):
    done = subprocess.run(
        [*_systemctl_prefix(manager), 'show', '--property=Id,LoadState,UnitFileState,ActiveState,NeedDaemonReload', *names],
        capture_output=True,
        text=True,
    )
    if done.returncode != 0:
        detail = (done.stderr or done.stdout).strip() or f'exit {done.returncode}'
        raise RuntimeError(f"{' '.join(_systemctl_prefix(manager))} show {' '.join(names)}: {detail}")
    rows = {}
    for block in done.stdout.strip().split('\n\n'):
        row = dict(line.split('=', 1) for line in block.splitlines() if '=' in line)
        if row.get('Id') in names:
            rows[row['Id']] = row
    return rows


def _enabled_and_active(state):
    return state.get('UnitFileState') == 'enabled' and state.get('ActiveState') == 'active'


def timer_status(*, registry_path=None):
    manager = _resolve_manager(TIMER, registry_path=registry_path)
    states = _unit_states(TIMER, manager=manager)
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


def _run_systemctl(manager, *args):
    if manager == 'system':
        _sudo('systemctl', *args)
        return
    if manager == 'user':
        done = subprocess.run(['systemctl', '--user', *args], capture_output=True, text=True)
        if done.returncode != 0:
            detail = (done.stderr or done.stdout).strip() or f'exit {done.returncode}'
            raise RuntimeError(f"systemctl --user {' '.join(args)}: {detail}")
        return
    raise ValueError(f'unsupported systemd manager {manager!r}')


def _write_user_unit(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f'.{path.name}.')
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(text.encode('utf-8'))
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


# @beacon[
#   id=opc-history@install_capture_units,
#   slice_labels=opc-history,opc-backup,
#   kind=ast,
#   comment=Shared X-12 systemd unit installer for oc-history-capture, oc-history-sweep, oc-archive-daily, and oc-census via published_source.stable_entry: validates all four timers against the ONE unit registry (oc_tripwire.check_timer_registry_for_enable) before writing/reloading/enabling, derives system/user manager and default unit dir solely from each registry row, replaces symlinks/masks safely, reloads once per manager, enables missing/inactive timers, and fails loudly with zero subprocess timeouts.,
# ]
def install_capture_units(*, dry_run=False, unit_dir=None, registry_path=None):
    """Install all four table pairs without following unit symlinks; a dry run only compares."""
    pair_managers = {
        timer: _resolve_manager(timer, registry_path=registry_path)
        for _service, timer in UNIT_PAIRS
    }
    if 'system' in pair_managers.values() and os.geteuid() == 0:
        raise RuntimeError('run as the user that History runs as, not as root; the installer uses sudo -n')

    rendered = _render_units()
    pair_dirs = {
        timer: _unit_dir_for_manager(pair_managers[timer], unit_dir=unit_dir)
        for _service, timer in UNIT_PAIRS
    }
    changes = []
    for service, timer in UNIT_PAIRS:
        manager = pair_managers[timer]
        target_dir = pair_dirs[timer]
        for name in (service, timer):
            path = target_dir / name
            text = rendered[name]
            try:
                current = None if path.is_symlink() else path.read_bytes()
            except FileNotFoundError:
                current = None
            if current != text.encode('utf-8'):
                changes.append((manager, path, text))

    if dry_run:
        for _manager, path, _text in changes:
            print(f'would install {path}')
        if not changes:
            print('History, archive and census unit files unchanged')
        return 0

    for manager, path, text in changes:
        # A masked systemd unit is a symlink to /dev/null. Replace the path, not its referent.
        if manager == 'system':
            with tempfile.NamedTemporaryFile() as staged:
                staged.write(text.encode('utf-8'))
                staged.flush()
                _sudo('install', '-T', '-m', '0644', staged.name, str(path))
        else:
            _write_user_unit(path, text)
        print(f'installed {path}')

    for _service, timer in UNIT_PAIRS:
        target_timer = pair_dirs[timer] / timer
        if target_timer.exists():
            oc_tripwire.check_timer_registry_for_enable(
                timer,
                manager=pair_managers[timer],
                timer_path=target_timer,
                registry_path=registry_path,
            )

    changed_managers = {manager for manager, _path, _text in changes}
    managers_in_order = list(dict.fromkeys(pair_managers[timer] for _service, timer in UNIT_PAIRS))
    states = {}
    reload_by_manager = {}
    for manager in managers_in_order:
        mgr_units = [
            name
            for service, timer in UNIT_PAIRS
            if pair_managers[timer] == manager
            for name in (service, timer)
        ]
        if manager in changed_managers:
            reload_by_manager[manager] = True
        else:
            mgr_states = _unit_states(*mgr_units, manager=manager)
            missing = [name for name in mgr_units if name not in mgr_states]
            if missing:
                raise RuntimeError(f"systemctl show omitted {', '.join(missing)}")
            states.update(mgr_states)
            reload_by_manager[manager] = any(
                mgr_states[name].get('LoadState') != 'loaded'
                or mgr_states[name].get('NeedDaemonReload') == 'yes'
                for name in mgr_units
            )
        if reload_by_manager[manager]:
            _run_systemctl(manager, 'daemon-reload')
    for _service, timer in UNIT_PAIRS:
        manager = pair_managers[timer]
        if reload_by_manager[manager] or not _enabled_and_active(states.get(timer, {})):
            _run_systemctl(manager, 'enable', '--now', timer)
            print(f'enabled and started {timer}')
        else:
            print(f'{timer} unchanged (enabled and active)')
    return 0
