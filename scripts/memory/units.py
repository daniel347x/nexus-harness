"""The two Manager memory systemd pairs, rendered for this user and checkout."""
from __future__ import annotations

import grp
import os
from pathlib import Path
import pwd
import subprocess
import tempfile

HERE = Path(__file__).resolve().parents[1]
UNIT_DIR = Path("/etc/systemd/system")
TIMERS = ("oc-mem-ingest.timer", "oc-mem-claims.timer")
UNITS = ("oc-mem-ingest.service", TIMERS[0], "oc-mem-claims.service", TIMERS[1])


def _quote(text):
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _render_units():
    account = pwd.getpwuid(os.getuid())
    group = grp.getgrgid(account.pw_gid).gr_name
    home = "HOME=" + account.pw_dir.replace("%", "%%")
    if any(c.isspace() or c in "\"'\\" for c in home):
        home = _quote(home)
    launcher = _quote(str(HERE / "oc.sh").replace("%", "%%").replace("$", "$$"))
    return {
        name: (HERE / "systemd" / name).read_text(encoding="utf-8")
        .replace("Group=@USER@", f"Group={group}").replace("@USER@", account.pw_name)
        .replace("HOME=@HOME@", home).replace('"@OC_SH@"', launcher)
        for name in UNITS
    }


def _installed_bytes(path):
    try:
        return None if path.is_symlink() else path.read_bytes()
    except FileNotFoundError:
        return None


def _unit_states():
    try:
        done = subprocess.run(
            ["systemctl", "show", "--property=Id,LoadState,UnitFileState,ActiveState,NeedDaemonReload", *UNITS],
            capture_output=True, text=True, timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {}
    rows = {}
    for block in done.stdout.strip().split("\n\n"):
        row = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        if row.get("Id") in UNITS:
            rows[row["Id"]] = row
    return rows


def _sudo(*command):
    try:
        done = subprocess.run(["sudo", "-n", *command], capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(f"sudo {' '.join(command)} timed out") from error
    if done.returncode:
        raise RuntimeError(f"sudo {' '.join(command)}: {(done.stderr or done.stdout).strip()}")


# @beacon[
#   id=memory-units@install,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Renders the two memory unit pairs for the installing user and this checkout; installs changed files through sudo -n and reloads systemd without enabling. A dry run prints every rendered unit and what would change.,
# ]
def install(args, cfg):
    """Install changed system units and reload, never enable; dry runs only read."""
    rendered = _render_units()
    changed = [name for name, text in rendered.items()
               if _installed_bytes(UNIT_DIR / name) != text.encode("utf-8")]
    dry_run = getattr(args, "dry_run", False)
    if dry_run:
        for name, text in rendered.items():
            print(f"=== {name} ===")
            print(text, end="" if text.endswith("\n") else "\n")
            print(f"{'would install' if name in changed else 'unchanged'} {UNIT_DIR / name}\n")
    else:
        for name in changed:
            # Replace the path itself, including a masked unit's symlink.
            with tempfile.NamedTemporaryFile() as staged:
                staged.write(rendered[name].encode("utf-8"))
                staged.flush()
                _sudo("install", "-T", "-m", "0644", staged.name, str(UNIT_DIR / name))
            if not getattr(args, "json", False):
                print(f"installed {UNIT_DIR / name}")
        _sudo("systemctl", "daemon-reload")
        if not getattr(args, "json", False):
            print("memory unit files installed; timer enablement unchanged")
    if getattr(args, "json", False):
        return {"action": "install", "dry_run": dry_run, "changed": changed}
    return 0


def status(args, cfg):
    """Return JSON data for A1's minimal Namespace, or print four short rows."""
    states = _unit_states()
    rows = {}
    for name, text in _render_units().items():
        path = UNIT_DIR / name
        state = states.get(name, {})
        rows[name] = {
            "installed": path.exists() or path.is_symlink(),
            "enabled": state.get("UnitFileState") or "unavailable",
            "active": state.get("ActiveState") or "unavailable",
            "load_state": state.get("LoadState") or "unavailable",
            "need_daemon_reload": state.get("NeedDaemonReload") or "unavailable",
            "matches": _installed_bytes(path) == text.encode("utf-8"),
        }
    data = {"units": rows}
    if getattr(args, "json", False):
        return data
    for name, row in rows.items():
        print(f"{name}: installed {'yes' if row['installed'] else 'no'} · "
              f"enabled {row['enabled']} · active {row['active']} · "
              f"matches {'yes' if row['matches'] else 'no'} · load {row['load_state']}")
    return 0


def _switch(args, action):
    dry_run = getattr(args, "dry_run", False)
    command = ("systemctl", action, "--now", *TIMERS)
    if dry_run:
        print("would run sudo -n " + " ".join(command))
    else:
        _sudo(*command)
    if getattr(args, "json", False):
        return {"action": action, "dry_run": dry_run, "timers": list(TIMERS)}
    if not dry_run:
        print(f"{'enabled and started' if action == 'enable' else 'disabled and stopped'} "
              + " and ".join(TIMERS))
    return 0


def on(args, cfg):
    """Enable and start both timers, without a first-fill or command check."""
    return _switch(args, "enable")


def off(args, cfg):
    """Disable and stop both timers."""
    return _switch(args, "disable")
