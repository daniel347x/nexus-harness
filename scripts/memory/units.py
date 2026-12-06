"""The two Manager memory systemd pairs, rendered for this user and checkout."""
from __future__ import annotations

import grp
import os
from pathlib import Path
import pwd
import subprocess
import tempfile

from published_source import stable_entry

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
#   comment=Renders the two memory unit pairs for the installing user and the canonical checkout; installs changed files through sudo -n and reloads systemd without enabling. A dry run prints every rendered unit and what would change.,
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


OLD_README_LINE = (
    "make. Written only by `oc.sh export` (opencode-companion, `scripts/oc_export.py`); nobody edits it by hand"
)
MEMORY_README = """# Manager memory

This folder holds the memory's level 4 claims and level 5 Desk rulings.
The other levels are indexed where they live, not copied here.

## Layout

- `horizon.md`: orientation compiled from active claims; not evidence.
- `claims/‹topic›.md`: dated claims with checked quotations and their sources.
- `rulings/YYYY/MM/DD/`: one file per Desk ruling, including its grill notes.
- `desk-modes.yaml`: the default level bar and Grill Me mode, and program overrides.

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
(`oc.sh desk rule`). Change `desk-modes.yaml` through `oc.sh desk mode`.
The build seeds its default only when the file is absent.

Every memory commit is authored `nexus-data memory`; find them with
`git log --author="nexus-data memory"`. The writer shares the export's lock,
stages only its exact paths, and never pushes.

Nothing here is Dan's words except quotations, each checked against his own turn.
The level and author distinguish an agent's claim or decision from those words.

Next: the spec [ap:UPUFQU], the Desk's permission [ap:9CZAZP], and
`docs/memory.md` in opencode-companion.
"""


# @beacon[
#   id=memory-units@write_nexus_files,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Seeds only absent HEAD desk modes then writes the memory README and the root README's one agreed line through MemoryWriter; imports REPO_README_WRITERS_LINE directly from oc_export_layout and makes no commit for unchanged bytes.,
# ]
def write_nexus_files(cfg, *, writer=None):
    """Write the three piece E paths through S's writer, idempotently and in order."""
    from oc_export_git import Repo
    from oc_export_layout import REPO_README_WRITERS_LINE
    from memory.formats import write_modes
    from memory.gitwriter import MemoryWriter

    repo = Repo(Path(cfg["nexus_data"]))
    writer = writer if writer is not None else MemoryWriter(repo.path, Path(cfg["state_dir"]))
    written_by = "piece E · quick-sol61-fast-xhigh ses_dc97418e0ffeYzQCb8s7gqr7Uj"

    def message(subject, reason):
        return f"{subject}\n\nReason: {reason}\nLevel: -\nWritten-By: {written_by}\n"

    modes_commit = None
    if repo.show("memory/desk-modes.yaml") is None:
        modes = write_modes({"default": {"bar": [1, 2], "grill": "auto"}, "programs": {}})
        modes_commit = writer.commit(
            {"memory/desk-modes.yaml": modes.encode("utf-8")},
            message("memory · desk-modes · default · bar 1,2 · grill auto",
                    "piece E of [ap:31RYU5]: seed the default level bar and Grill Me mode"),
        )

    files = {"memory/README.md": MEMORY_README.encode("utf-8")}
    new_line = REPO_README_WRITERS_LINE
    current = repo.show("README.md")
    lines = current.splitlines(keepends=True) if current is not None else []
    if any(line.rstrip("\r\n") == OLD_README_LINE for line in lines):
        updated = "".join(new_line + line[len(OLD_README_LINE):]
                          if line.rstrip("\r\n") == OLD_README_LINE else line for line in lines)
        files["README.md"] = updated.encode("utf-8")
        readme_status = "updated the agreed line"
    elif any(line.rstrip("\r\n") == new_line for line in lines):
        readme_status = "the agreed line is already current"
    else:
        readme_status = "skipped the root README: HEAD has neither the old nor the new line"
    readme_commit = writer.commit(
        files, message("memory · README",
                       "piece E of [ap:31RYU5]: nexus-data names its second writer; memory/README.md"),
    )
    return {"desk_modes_commit": modes_commit, "readme_commit": readme_commit, "root_readme": readme_status}
