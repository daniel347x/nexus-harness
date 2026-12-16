"""The two Manager memory systemd pairs, rendered for this user and checkout."""
from __future__ import annotations

import grp
import os
from pathlib import Path
import pwd
import subprocess
import tempfile

import oc_tripwire
from published_source import stable_entry

HERE = Path(__file__).resolve().parents[1]
UNIT_DIR = Path("/etc/systemd/system")
TIMERS = ("oc-mem-ingest.timer", "oc-mem-claims.timer")
UNIT_PAIRS = (("oc-mem-ingest.service", TIMERS[0]), ("oc-mem-claims.service", TIMERS[1]))
UNITS = ("oc-mem-ingest.service", TIMERS[0], "oc-mem-claims.service", TIMERS[1])


def _resolve_managers(*, registry_path=None):
    managers = {}
    for timer in TIMERS:
        row = oc_tripwire.check_timer_registry_for_enable(
            timer,
            timer_path=HERE / "systemd" / timer,
            registry_path=registry_path,
        )
        managers[timer] = row["manager"]
    return managers


def _unit_dir_for_manager(manager, *, unit_dir=None):
    if unit_dir is not None:
        return Path(unit_dir)
    if manager == "system":
        return UNIT_DIR
    if manager == "user":
        return Path.home() / ".config" / "systemd" / "user"
    raise ValueError(f"unsupported systemd manager {manager!r}")


def _quote(text):
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _render_units():
    account = pwd.getpwuid(os.getuid())
    group = grp.getgrgid(account.pw_gid).gr_name
    home = "HOME=" + account.pw_dir.replace("%", "%%")
    if any(c.isspace() or c in "\"'\\" for c in home):
        home = _quote(home)
    launcher = _quote(str(stable_entry("scripts/oc.sh", origin=__file__)).replace("%", "%%").replace("$", "$$"))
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


def _unit_states(units_by_manager=None):
    groups = [("system", UNITS)] if units_by_manager is None else units_by_manager
    rows = {}
    for manager, names in groups:
        if not names:
            continue
        if manager == "system":
            prefix = ["systemctl"]
        elif manager == "user":
            prefix = ["systemctl", "--user"]
        else:
            raise ValueError(f"unsupported systemd manager {manager!r}")
        try:
            done = subprocess.run(
                [*prefix, "show", "--property=Id,LoadState,UnitFileState,ActiveState,NeedDaemonReload", *names],
                capture_output=True, text=True,
            )
        except OSError:
            continue
        for block in done.stdout.strip().split("\n\n"):
            row = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
            if row.get("Id") in names:
                rows[row["Id"]] = row
    return rows


def _sudo(*command):
    done = subprocess.run(["sudo", "-n", *command], capture_output=True, text=True)
    if done.returncode:
        raise RuntimeError(f"sudo {' '.join(command)}: {(done.stderr or done.stdout).strip()}")


def _run_systemctl(manager, *args):
    if manager == "system":
        _sudo("systemctl", *args)
        return
    if manager == "user":
        done = subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True)
        if done.returncode:
            raise RuntimeError(f"systemctl --user {' '.join(args)}: {(done.stderr or done.stdout).strip()}")
        return
    raise ValueError(f"unsupported systemd manager {manager!r}")


def _write_user_unit(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(text.encode("utf-8"))
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


# @beacon[
#   id=memory-units@install,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=X-12 memory unit installer: validates oc-mem-ingest.timer and oc-mem-claims.timer via oc_tripwire.check_timer_registry_for_enable before writing or reloading, derives system/user manager and default unit dir solely from each registry row, installs changed files mask-safely without enabling, and prints every rendered unit on dry run.,
# ]
def install(args, cfg, *, unit_dir=None, registry_path=None):
    """Install changed units for their registry-declared manager and reload, never enable; dry runs only read."""
    pair_managers = _resolve_managers(registry_path=registry_path)
    rendered = _render_units()
    pair_dirs = {
        timer: _unit_dir_for_manager(pair_managers[timer], unit_dir=unit_dir)
        for _service, timer in UNIT_PAIRS
    }
    unit_info = {
        name: (pair_managers[timer], pair_dirs[timer] / name)
        for service, timer in UNIT_PAIRS
        for name in (service, timer)
    }
    changed = [name for name, text in rendered.items()
               if _installed_bytes(unit_info[name][1]) != text.encode("utf-8")]
    dry_run = getattr(args, "dry_run", False)
    if dry_run:
        for name, text in rendered.items():
            path = unit_info[name][1]
            print(f"=== {name} ===")
            print(text, end="" if text.endswith("\n") else "\n")
            print(f"{'would install' if name in changed else 'unchanged'} {path}\n")
    else:
        for name in changed:
            manager, path = unit_info[name]
            # Replace the path itself, including a masked unit's symlink.
            if manager == "system":
                with tempfile.NamedTemporaryFile() as staged:
                    staged.write(rendered[name].encode("utf-8"))
                    staged.flush()
                    _sudo("install", "-T", "-m", "0644", staged.name, str(path))
            else:
                _write_user_unit(path, rendered[name])
            if not getattr(args, "json", False):
                print(f"installed {path}")
        for _service, timer in UNIT_PAIRS:
            target_timer = pair_dirs[timer] / timer
            if target_timer.exists():
                oc_tripwire.check_timer_registry_for_enable(
                    timer,
                    manager=pair_managers[timer],
                    timer_path=target_timer,
                    registry_path=registry_path,
                )
        for manager in dict.fromkeys(pair_managers[timer] for _service, timer in UNIT_PAIRS):
            _run_systemctl(manager, "daemon-reload")
        if not getattr(args, "json", False):
            print("memory unit files installed; timer enablement unchanged")
    if getattr(args, "json", False):
        return {"action": "install", "dry_run": dry_run, "changed": changed}
    return 0


def status(args, cfg, *, unit_dir=None, registry_path=None):
    """Return JSON data for A1's minimal Namespace, or print four short rows."""
    pair_managers = _resolve_managers(registry_path=registry_path)
    pair_dirs = {
        timer: _unit_dir_for_manager(pair_managers[timer], unit_dir=unit_dir)
        for _service, timer in UNIT_PAIRS
    }
    units_by_manager = []
    for manager in dict.fromkeys(pair_managers[timer] for _service, timer in UNIT_PAIRS):
        names = tuple(
            name
            for service, timer in UNIT_PAIRS
            if pair_managers[timer] == manager
            for name in (service, timer)
        )
        units_by_manager.append((manager, names))
    states = _unit_states(units_by_manager)
    unit_paths = {
        name: pair_dirs[timer] / name
        for service, timer in UNIT_PAIRS
        for name in (service, timer)
    }
    rows = {}
    for name, text in _render_units().items():
        path = unit_paths[name]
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


def _switch(args, action, *, unit_dir=None, registry_path=None):
    pair_managers = _resolve_managers(registry_path=registry_path)
    dry_run = getattr(args, "dry_run", False)
    if action == "enable" and not dry_run:
        for _service, timer in UNIT_PAIRS:
            target_timer = _unit_dir_for_manager(pair_managers[timer], unit_dir=unit_dir) / timer
            if target_timer.exists():
                oc_tripwire.check_timer_registry_for_enable(
                    timer,
                    manager=pair_managers[timer],
                    timer_path=target_timer,
                    registry_path=registry_path,
                )
    for manager in dict.fromkeys(pair_managers[timer] for _service, timer in UNIT_PAIRS):
        mgr_timers = tuple(timer for timer in TIMERS if pair_managers[timer] == manager)
        if dry_run:
            if manager == "system":
                print("would run sudo -n " + " ".join(("systemctl", action, "--now", *mgr_timers)))
            else:
                print("would run " + " ".join(("systemctl", "--user", action, "--now", *mgr_timers)))
        else:
            _run_systemctl(manager, action, "--now", *mgr_timers)
    if getattr(args, "json", False):
        return {"action": action, "dry_run": dry_run, "timers": list(TIMERS)}
    if not dry_run:
        print(f"{'enabled and started' if action == 'enable' else 'disabled and stopped'} "
              + " and ".join(TIMERS))
    return 0


def on(args, cfg, *, unit_dir=None, registry_path=None):
    """Enable and start both timers, without a first-fill or command check."""
    return _switch(args, "enable", unit_dir=unit_dir, registry_path=registry_path)


def off(args, cfg, *, unit_dir=None, registry_path=None):
    """Disable and stop both timers."""
    return _switch(args, "disable", unit_dir=unit_dir, registry_path=registry_path)


OLD_README_LINE = (
    "make. Written only by `oc.sh export` (opencode-companion, `scripts/oc_export.py`); nobody edits it by hand"
)
MEMORY_README = """# Manager memory

This folder holds the memory's level 4 claims and level 5 Desk rulings.
The other levels are indexed where they live, not copied here.

## Layout

- `horizon.md`: orientation compiled from active claims; not evidence.
- `claims/‹topic›.md`: dated claims with checked quotations and their sources.
- `rulings/YYYY/MM/DD/`: historical Desk ruling exports; live rulings and Desk modes live in the Engine Room database.

## The six levels

1. Dan's own words: indexed from History and the live Manager transcripts; author `dan`.
2. The Manager's Anchor Points: indexed from Manager-Session Docks and their archives; author `manager`.
3. Program records and the Manager stream's root pages: indexed from nexus-data's `programs/`, `reports/`, `docks/` and Workflowy; author `program-agent` or `manager`.
4. Claims: stored here in `claims/`; author `claim-writer`.
5. Desk rulings and grill notes: stored here in `rulings/`; author `desk`.
6. Dan's named Anchor Docks: indexed in place in Workflowy; author `human-curated`.

## Who writes what

Only the claim writer writes claims (`oc.sh mem claim …`) and compiles
`horizon.md` (`oc.sh mem claims horizon`). Only the Desk writes rulings
(`oc.sh desk rule`) and updates Desk modes (`oc.sh desk mode`) in the Engine Room database.

Every memory commit is authored `nexus-data memory`; find them with
`git log --author="nexus-data memory"`. The writer shares the export's lock,
stages only its exact paths, and never pushes.

Nothing here is Dan's words except quotations, each checked against his own turn.
The level and author distinguish an agent's claim or decision from those words.

Next: the spec [ap:UPUFQU], the Desk's permission [ap:9CZAZP], and
`docs/memory.md` in opencode-companion.
"""


def _written_by(env=None) -> str:
    """Resolve commit author attribution strictly through I-3 identity."""
    from engine import identity

    try:
        return identity.session_identity(env)
    except identity.IdentityRefused as err:
        if err.code != "no_identity":
            raise
    try:
        kind, unit = identity.attested_unit(environ=env)
        return f"{kind}:{unit}"
    except identity.IdentityRefused as err:
        if err.code == "not_attested":
            return "terminal"
        raise


# @beacon[
#   id=memory-units@write_nexus_files,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Writes memory/README.md and the root README's one agreed line via one durable seed request through MemoryWriter attributed by I-3 identity; makes no commit for unchanged bytes and submits no retired Desk seed.,
# ]
def write_nexus_files(cfg, *, writer=None, env=None):
    """Write the piece E readme seed through an S10.2 durable seed request, idempotently."""
    from oc_export_git import Repo
    from oc_export_layout import REPO_README_WRITERS_LINE
    from memory.gitwriter import MemoryWriter

    repo = Repo(Path(cfg["nexus_data"]))
    mw = writer if writer is not None else MemoryWriter(repo.path, Path(cfg["state_dir"]))
    written_by = _written_by(env)

    def message(subject, reason):
        return f"{subject}\n\nReason: {reason}\nLevel: -\nWritten-By: {written_by}\n"

    modes_commit = None
    req = mw.submit(
        "seed",
        "seed:readme",
        {
            "part": "readme",
            "memory_readme": MEMORY_README,
            "old_readme_line": OLD_README_LINE,
            "new_readme_line": REPO_README_WRITERS_LINE,
            "message": message("memory · README",
                               "piece E of [ap:31RYU5]: nexus-data names its second writer; memory/README.md"),
        },
    )
    done = mw.complete(req["id"])
    commit = done.get("commit")
    readme_commit = None if commit in (None, "noop") else commit
    readme_status = (done.get("result") or {}).get("root_readme", "the agreed line is already current")
    return {"desk_modes_commit": modes_commit, "readme_commit": readme_commit, "root_readme": readme_status}
