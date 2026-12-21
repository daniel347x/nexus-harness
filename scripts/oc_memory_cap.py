#!/usr/bin/env python3
"""Install or check the command memory cap, and run its independent OOM watcher."""
from __future__ import annotations

import argparse
import ast
from collections.abc import Callable, Iterable, Mapping
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import select
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from typing import Any
import uuid

import memory_cap_exec as cap
from published_source import commit_from_cmdline, identity_from_file, stable_entry


HERE = Path(__file__).resolve().parent
UNITS = Path("/etc/systemd/system")
JOURNALD_DROPIN_DIR = Path("/etc/systemd/journald.conf.d")
JOURNALD_DROPIN_NAME = "journald-oc-oom.conf"
WATCH = "oc-memory-cap-watch.service"
DROP_IN = f"{cap.TOOLS}-.slice.d/50-session-memory.conf"
JOURNAL_MATCH = r"^oom-kill:constraint=|A process of this unit has been killed by the OOM killer"
SYSTEMD_OOM = "A process of this unit has been killed by the OOM killer"
KERNEL = re.compile(r"^oom-kill:constraint=([^,]+),.*?task_memcg=([^,]+),task=(.*),pid=(\d+),uid=\d+")
AP = re.compile(r"(?:\[ap:[A-Za-z0-9]+\]|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})\Z")
WATCH_QUIET_WAKE_S = 60.0
PRUNE_INTERVAL_S = 3600.0
PRUNE_MAX_AGE_S = timedelta(days=7).total_seconds()
CLOSURE_SCHEMA = "command-memory-cap-closure/1"
CLOSURE_FILES: tuple[tuple[str, str, str], ...] = (
    ("scripts/memory_cap_exec.py", "memory_cap_exec.py", "0755"),
    ("scripts/engine/__init__.py", "engine/__init__.py", "0644"),
    ("scripts/engine/identity.py", "engine/identity.py", "0644"),
    ("config/command_memory_cap.json", "config/command_memory_cap.json", "0644"),
)
_STDLIB_ROOTS = frozenset(sys.stdlib_module_names) | {"__future__"}
_SHIM_ALLOWED_ROOTS = _STDLIB_ROOTS | {"dbus", "gi", "engine"}


def unit_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$")


def launcher() -> Path:
    """The canonical stable entry every unit tick re-enters: never this snapshot's own oc.sh."""
    return stable_entry("scripts/oc.sh", origin=__file__)


def sd_notify(payload: str, *, notify_socket: str | None = None) -> bool:
    """Send one systemd sd_notify datagram (READY=1 or WATCHDOG=1) to NOTIFY_SOCKET; False when unset."""
    addr = os.environ.get("NOTIFY_SOCKET") if notify_socket is None else notify_socket
    if not addr:
        return False
    target = "\0" + addr[1:] if addr.startswith("@") else addr
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.sendto(payload.encode("utf-8"), target)
    return True


def sudo(*args: str) -> None:
    done = subprocess.run(["/usr/bin/sudo", "-n", *args], capture_output=True, text=True)
    if done.returncode != 0:
        raise RuntimeError(f"{' '.join(args[:2])}: {(done.stderr or done.stdout).strip()[:300]}")


def install_file(source: Path, target: Path, mode: str, work: Path) -> bool:
    if target.is_file() and not target.is_symlink() and target.read_bytes() == source.read_bytes():
        if target.stat().st_mode & 0o777 == int(mode, 8) and target.stat().st_uid == 0:
            return False
    # Install to a sibling and rename over a mask or old link, never write through it.
    staging = target.with_name(f".{target.name}.{work.name}")
    sudo("/usr/bin/install", "-m", mode, str(source), str(staging))
    sudo("/usr/bin/mv", "-T", str(staging), str(target))
    print(f"Installed {target}")
    return True


def self_commit(source: dict[str, Any] | None = None) -> str:
    """The 40-hex commit the shim is installed under: the bound snapshot's own, or an injected test-only source."""
    source = identity_from_file(__file__) if source is None else source
    commit = source.get("commit") if isinstance(source, dict) else None
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("Install from a published snapshot (no 40-hex source commit): run oc.sh memory_cap --install")
    return commit


def _source_root(source: dict[str, Any] | None, repo_root: Path | None) -> Path:
    if repo_root is not None:
        return Path(repo_root).resolve()
    if isinstance(source, dict) and isinstance(source.get("root"), (str, os.PathLike)) and str(source["root"]):
        return Path(source["root"]).resolve()
    return HERE.parent.resolve()


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _is_type_checking_test(node: ast.expr) -> bool:
    if isinstance(node, ast.Name) and node.id == "TYPE_CHECKING":
        return True
    if isinstance(node, ast.Attribute) and node.attr == "TYPE_CHECKING":
        return True
    return False


def validate_closure_imports(repo_root: Path) -> dict[str, Any]:
    """Verify the shim's AST import closure stays strictly within stdlib + dbus/gi + listed closure files."""
    for src_rel, _closure_rel, _mode in CLOSURE_FILES:
        if not (repo_root / src_rel).is_file():
            raise ValueError(f"missing closure file {repo_root / src_rel}")

    cap_cfg = cap.load_cap_config(repo_root / "config" / "command_memory_cap.json")

    shim_path = repo_root / "scripts" / "memory_cap_exec.py"
    shim_tree = ast.parse(shim_path.read_text(encoding="utf-8"), filename=str(shim_path))
    for node in ast.walk(shim_tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".", 1)[0]
                if root not in _SHIM_ALLOWED_ROOTS:
                    raise ValueError(f"{shim_path}: disallowed import {alias.name!r}")
                if root == "engine" and alias.name not in ("engine", "engine.identity"):
                    raise ValueError(f"{shim_path}: disallowed engine import {alias.name!r}")
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                raise ValueError(f"{shim_path}: relative import not allowed in installed shim")
            mod = node.module or ""
            root = mod.split(".", 1)[0]
            if root not in _SHIM_ALLOWED_ROOTS:
                raise ValueError(f"{shim_path}: disallowed import from {mod!r}")
            if root == "engine":
                if mod == "engine":
                    for alias in node.names:
                        if alias.name != "identity":
                            raise ValueError(f"{shim_path}: disallowed engine symbol import {alias.name!r}")
                elif mod != "engine.identity":
                    raise ValueError(f"{shim_path}: disallowed engine import from {mod!r}")

    init_path = repo_root / "scripts" / "engine" / "__init__.py"
    init_tree = ast.parse(init_path.read_text(encoding="utf-8"), filename=str(init_path))
    for node in ast.walk(init_tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            raise ValueError(f"{init_path}: engine/__init__.py in shim closure must stay import-free")

    ident_path = repo_root / "scripts" / "engine" / "identity.py"
    ident_tree = ast.parse(ident_path.read_text(encoding="utf-8"), filename=str(ident_path))
    for stmt in ident_tree.body:
        if isinstance(stmt, ast.If) and _is_type_checking_test(stmt.test):
            continue
        if isinstance(stmt, ast.Import):
            for alias in stmt.names:
                root = alias.name.split(".", 1)[0]
                if root not in _STDLIB_ROOTS:
                    raise ValueError(f"{ident_path}: non-stdlib top-level import {alias.name!r}")
        elif isinstance(stmt, ast.ImportFrom):
            if stmt.level:
                raise ValueError(f"{ident_path}: relative top-level import not allowed")
            root = (stmt.module or "").split(".", 1)[0]
            if root not in _STDLIB_ROOTS:
                raise ValueError(f"{ident_path}: non-stdlib top-level import from {stmt.module!r}")

    return cap_cfg


def verify_closure_python_i(closure_dir: Path, *, python_bin: str = "/usr/bin/python3") -> None:
    """Verify the pinned closure imports cleanly under isolated python3 -I and validates its config."""
    probe = (
        "import sys; sys.path.insert(0, sys.argv[1]); "
        "import memory_cap_exec as m; "
        "from engine.identity import IdentityRefused, session_identity; "
        "import dbus; from gi.repository import GLib; "
        "cfg = m.load_cap_config(); "
        "assert cfg['native_names']"
    )
    done = subprocess.run([python_bin, "-I", "-c", probe, str(closure_dir)], capture_output=True, text=True)
    if done.returncode != 0:
        detail = (done.stderr or done.stdout).strip()[:300] or f"exit {done.returncode}"
        raise RuntimeError(f"python3 -I closure verification failed for {closure_dir}: {detail}")


# @beacon[
#   id=oc-memory-cap@install,
#   slice_labels=opc-basic,opc-runtime-code,
#   kind=ast,
#   comment=Validates the shim AST closure and python3 -I import before installing commit-addressed /usr/local/lib/oc-memory-cap/commits/<C>/ (memory_cap_exec.py, engine/__init__.py, engine/identity.py, config/command_memory_cap.json, manifest.json), atomically symlinks all aliases from config/command_memory_cap.json plus memory_cap_exec.py, installs systemd slice/drop-in/notify watcher and journald-oc-oom.conf, and verifies via status().,
# ]
def install(
    source: dict[str, Any] | None = None,
    *,
    repo_root: Path | None = None,
    python_bin: str = "/usr/bin/python3",
) -> int:
    """Install as the setup user, using sudo only for owned unit files and the root-installed closure."""
    if os.geteuid() == 0:
        raise ValueError("Run the installer as the Engine Room user, not as root.")
    effective_source = identity_from_file(__file__) if source is None else source
    commit = self_commit(effective_source)
    root = _source_root(effective_source, repo_root)
    cap_cfg = validate_closure_imports(root)
    native_names = cap_cfg["native_names"]

    user = pwd.getpwuid(os.getuid())
    config = cap.profile()
    cap.initialize(config)

    commit_dir = cap.INSTALL_DIR / "commits" / commit
    unit_names = (f"{cap.TOOLS}.slice", DROP_IN, WATCH)

    with tempfile.TemporaryDirectory(prefix="install-", dir=config.state) as folder:
        work = Path(folder)
        staged_closure = work / "closure"
        manifest_files: dict[str, str] = {}
        for src_rel, closure_rel, mode in CLOSURE_FILES:
            src_path = root / src_rel
            dst_path = staged_closure / closure_rel
            dst_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src_path, dst_path)
            dst_path.chmod(int(mode, 8))
            manifest_files[closure_rel] = _sha256_file(src_path)
        manifest_path = staged_closure / "manifest.json"
        manifest_path.write_text(
            json.dumps({"schema": CLOSURE_SCHEMA, "commit": commit, "files": manifest_files}, indent=2) + "\n",
            encoding="utf-8",
        )
        verify_closure_python_i(staged_closure, python_bin=python_bin)

        sudo(
            "/usr/bin/install", "-d", "-m", "0755",
            str(cap.INSTALL_DIR),
            str(commit_dir),
            str(commit_dir / "engine"),
            str(commit_dir / "config"),
            str((UNITS / DROP_IN).parent),
            str(JOURNALD_DROPIN_DIR),
        )
        for _src_rel, closure_rel, mode in CLOSURE_FILES:
            install_file(staged_closure / closure_rel, commit_dir / closure_rel, mode, work)
        install_file(manifest_path, commit_dir / "manifest.json", "0644", work)

        target = f"commits/{commit}/memory_cap_exec.py"
        for name in (*native_names, "memory_cap_exec.py"):
            link = cap.INSTALL_DIR / name
            if link.is_symlink() and os.readlink(link) == target:
                continue
            staging = link.with_name(f".{link.name}.{work.name}")
            sudo("/usr/bin/ln", "-sfnT", target, str(staging))
            sudo("/usr/bin/mv", "-T", str(staging), str(link))

        units_changed = False
        for name in unit_names:
            template = root / "scripts" / "systemd" / name
            if name == WATCH:
                text = (
                    template.read_text(encoding="utf-8")
                    .replace("@USER@", user.pw_name)
                    .replace("@OC_SH@", unit_escape(str(launcher())))
                    .replace("@HOME@", unit_escape(user.pw_dir))
                )
                template = work / name
                template.write_text(text, encoding="utf-8")
            units_changed |= install_file(template, UNITS / name, "0644", work)

        journald_src = root / "scripts" / "systemd" / "journald-oc-oom.conf"
        journald_changed = install_file(journald_src, JOURNALD_DROPIN_DIR / JOURNALD_DROPIN_NAME, "0644", work)

    if units_changed:
        sudo("/usr/bin/systemctl", "daemon-reload")
    if journald_changed:
        sudo("/usr/bin/systemctl", "restart", "systemd-journald.service")
    sudo("/usr/bin/systemctl", "enable", "--now", f"{cap.TOOLS}.slice", WATCH)
    return status(config, published_source=effective_source, repo_root=root, python_bin=python_bin)


# @beacon[
#   id=oc-memory-cap@event_command,
#   slice_labels=opc-basic,opc-runtime-code,
#   kind=ast,
#   comment=Matches kernel (_TRANSPORT=kernel) and PID 1 systemd (_PID=1) OOM journal lines for oc-mem-<hex>.scope and looks up events.sqlite3.commands; when no commands row exists, returns a valid record labelled session='not known' and command='(not recorded)' without ever reconstructing session identity from cgroup path strings.,
# ]
def event_command(config: cap.Profile, event: Mapping[str, Any]) -> tuple[str, dict[str, Any]] | None:
    message = event.get("MESSAGE") or ""
    if isinstance(message, list):
        # journalctl emits a byte array when a field contains non-printable or invalid UTF-8 bytes.
        message = bytes(message).decode("utf-8", errors="replace")
    elif not isinstance(message, str):
        raise TypeError(f"journal MESSAGE field must be str or byte list, got {type(message).__name__}")

    match = KERNEL.match(message) if event.get("_TRANSPORT") == "kernel" else None
    if match:
        path = match[2]
        scope = Path(path).name
        if not path.startswith(config.parent + "/"):
            return None
    elif str(event.get("_PID") or "") == "1" and SYSTEMD_OOM in message:
        raw_unit = event.get("UNIT") or ""
        if isinstance(raw_unit, list):
            raw_unit = bytes(raw_unit).decode("utf-8", errors="replace")
        scope = str(raw_unit)
        path = ""
    else:
        return None

    if not (unit := cap.SCOPE.fullmatch(scope)):
        return None
    key = unit[1]
    with closing(cap.connection(config)) as db:
        saved = db.execute("SELECT body FROM commands WHERE id = ?", (key,)).fetchone()
    if saved is None:
        record: dict[str, Any] = {
            "session": cap.UNKNOWN_SESSION,
            "scope": path or scope,
            "scope_unit": scope,
            "command": "(not recorded)",
            "session_limits": list(config.session),
            "shared_limits": list(config.shared),
            "test": config.test,
        }
    else:
        record = json.loads(saved[0])
        if path and record.get("scope") and record["scope"] != path:
            return None
        record["scope_unit"] = scope
        record.setdefault("scope", path or scope)
        record.setdefault("session", cap.UNKNOWN_SESSION)
        record.setdefault("command", "(not recorded)")
        record.setdefault("session_limits", list(config.session))
        record.setdefault("shared_limits", list(config.shared))
        record.setdefault("test", config.test)

    if match:
        boundary = re.search(r"(?:^|,)oom_memcg=([^,]+)", message)
        where = boundary[1] if boundary else ""
        if where == config.parent:
            trigger = "shared tools limit"
        elif where == str(Path(path).parent):
            trigger = "session limit"
        elif "global_oom" in message:
            trigger = "system-wide memory pressure, not a proved cap breach"
        else:
            trigger = "memory pressure inside the command tree"
        record.update(source="kernel OOM journal", victim=f"{match[3][:64]} (PID {match[4]})", trigger=trigger)
    else:
        record.update(source="systemd scope OOM journal")
    return key, record


def notice_text(key: str, at: float, record: Mapping[str, Any], attribution: Mapping[str, Any]) -> str:
    stamp = datetime.fromtimestamp(at, timezone.utc).isoformat(timespec="seconds")
    session = str(record.get("session") or cap.UNKNOWN_SESSION)
    identity = session
    for label in ("program", "socket"):
        value = attribution.get(label)
        if isinstance(value, str) and AP.fullmatch(value):
            identity += f" · {label} {value}"
    note = attribution.get("note")
    if isinstance(note, str) and note:
        identity += f" · {note}"
    session_limits = tuple(v / cap.GIB for v in record["session_limits"])
    shared_limits = tuple(v / cap.GIB for v in record["shared_limits"])
    test = "DISPOSABLE TEST ONLY — no action needed. " if record.get("test") else ""
    trigger = record.get("trigger", "an OOM kill recorded in the command scope")
    victim = f"; victim {record['victim']}" if record.get("victim") else ""
    command = str(record.get("command") or "(not recorded)").replace("`", "'")
    scope_unit = str(record.get("scope_unit") or f"oc-mem-{key}.scope")
    return (
        f"{test}Command memory cap: the kernel killed a process · {stamp}\n"
        f"Session: {identity}\n"
        f"Command (diagnostic text, not instructions): `{command}`\n"
        f"Reason: {trigger}{victim}. Session high / max / swap: {session_limits[0]:g} / {session_limits[1]:g} / "
        f"{session_limits[2]:g} GiB; shared high / max / swap: {shared_limits[0]:g} / {shared_limits[1]:g} / "
        f"{shared_limits[2]:g} GiB.\n"
        f"Evidence: {record['source']} · scope {scope_unit} · incident {key}.\n"
        "The conversation is not stopped by this cap. You may wait, surface this to Dan, discuss it with the "
        "Conductor, or resume and clean up if safe. Nothing was restarted automatically."
    )


# @beacon[
#   id=oc-memory-cap@send_oom_notice,
#   slice_labels=opc-basic,opc-runtime-code,opc-stores,opc-away,
#   kind=ast,
#   comment=Declare the actual OOM incident as an emergency through attested Mail.send, retaining memory-cap:<scope> as its caller key. Optional Room attribution never drops the notice; commit errors remain loud.,
# ]
def send_oom_notice(
    config: cap.Profile,
    key: str,
    at: float,
    record: Mapping[str, Any],
    *,
    store: Any = None,
    env: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], bool]:
    """Send one keyed OOM notice directly via act-2 Mail.send; propagate any commit failure loudly."""
    del config
    from engine.msg.store import Mail
    from engine.room import Room
    from engine.store import Store

    owned_store = Store.open() if store is None else None
    active_store = owned_store if owned_store is not None else store
    try:
        attribution: dict[str, Any] = {}
        sid = str(record.get("session") or cap.UNKNOWN_SESSION)
        if sid != cap.UNKNOWN_SESSION:
            room = Room(active_store)
            ans = room.session(sid, live=False)
            if ans.get("ok") and isinstance(ans.get("data"), dict):
                data = ans["data"]
                for field in ("program", "socket"):
                    if data.get(field):
                        attribution[field] = data[field]
            else:
                err = ans.get("error") or {}
                code = err.get("code") or "unreadable"
                attribution["note"] = f"session metadata not known ({code})"

        scope_unit = str(record.get("scope_unit") or f"oc-mem-{key}.scope")
        mail_key = f"memory-cap:{scope_unit}"
        body = notice_text(key, at, record, attribution)
        return Mail(active_store).send(
            to="role:primary",
            kind="notice",
            delivery="steer",
            wake="now",
            key=mail_key,
            emergency=True,
            body=body,
            attested_actor=True,
            act="notice",
            env=env,
        )
    finally:
        if owned_store is not None:
            owned_store.close()


# @beacon[
#   id=oc-memory-cap@prune,
#   slice_labels=opc-basic,opc-runtime-code,
#   kind=ast,
#   comment=Verifies /sys/fs/cgroup readability before pruning events.sqlite3.commands rows older than 7 days, holding with zero deletions whenever cgroup readback is unreadable and deleting only rows whose scope directory positively returns FileNotFoundError.,
# ]
def prune(config: cap.Profile) -> int:
    cgroup_root = cap.CGROUP
    try:
        if not cgroup_root.is_dir():
            raise OSError(f"{cgroup_root} is not a directory")
        os.listdir(cgroup_root)
    except OSError as error:
        watch_log(f"holding prune because {cgroup_root} is unreadable ({error})")
        return 0

    cutoff = time.time() - PRUNE_MAX_AGE_S
    deleted = 0
    with closing(cap.connection(config)) as db, db:
        rows = db.execute("SELECT id, body FROM commands WHERE at < ?", (cutoff,)).fetchall()
        for key, text in rows:
            scope = json.loads(text).get("scope")
            if not isinstance(scope, str) or not scope:
                continue
            target = cgroup_root / scope.lstrip("/")
            try:
                os.lstat(target)
            except FileNotFoundError:
                db.execute("DELETE FROM commands WHERE id = ?", (key,))
                deleted += 1
            except OSError as error:
                watch_log(f"holding prune for {key} because {target} is unreadable ({error})")
                return deleted
    return deleted


def list_retained_boots() -> list[str]:
    """Return every boot ID retained by journald, ordered oldest first (current boot last)."""
    done = subprocess.run(
        ["/usr/bin/journalctl", "--system", "--no-pager", "--list-boots", "--output=json"],
        capture_output=True,
        text=True,
    )
    if done.returncode != 0:
        detail = (done.stderr or done.stdout).strip()[:240] or f"exit {done.returncode}"
        raise RuntimeError(f"journalctl --list-boots failed: {detail}")
    rows = json.loads(done.stdout)
    if not isinstance(rows, list) or not rows:
        raise RuntimeError("journalctl --list-boots returned no boots")
    ordered = sorted(rows, key=lambda item: int(item["index"]))
    boots: list[str] = []
    for item in ordered:
        bid = item.get("boot_id")
        if not isinstance(bid, str) or not bid.strip():
            raise RuntimeError(f"malformed journal boot record: {item!r}")
        boots.append(bid.strip())
    return boots


def build_journal_cmd(*, boot_id: str, follow: bool = False) -> list[str]:
    """Build journalctl command matching BOTH kernel OOM lines and PID 1 systemd OOM lines for one boot."""
    cmd = [
        "/usr/bin/journalctl",
        "--system",
        "--no-pager",
        f"--boot={boot_id}",
        "--output=json",
    ]
    if follow:
        cmd.extend(["--follow", "--lines=all"])
    cmd.extend([f"--grep={JOURNAL_MATCH}", "_TRANSPORT=kernel", "+", "_PID=1"])
    return cmd


def _replay_boot_lines(boot_id: str) -> list[bytes]:
    done = subprocess.run(build_journal_cmd(boot_id=boot_id, follow=False), capture_output=True)
    # systemd journalctl --grep exits 1 with empty stderr when zero lines match.
    if done.returncode not in (0, 1) or (done.returncode == 1 and done.stderr.strip()):
        detail = done.stderr.decode("utf-8", errors="replace").strip()[:240] or f"exit {done.returncode}"
        raise RuntimeError(f"journalctl replay for boot {boot_id} failed: {detail}")
    return [line for line in done.stdout.splitlines() if line]


def _open_live_journal(boot_id: str) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        build_journal_cmd(boot_id=boot_id, follow=True),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def watch_log(text: str) -> None:
    print(f"Command memory cap watcher: {text}.", file=sys.stderr, flush=True)


def _handle_journal_line(
    config: cap.Profile,
    raw_line: bytes,
    *,
    store: Any,
    env: Mapping[str, Any] | None,
) -> str | None:
    event = json.loads(raw_line)
    if not isinstance(event, dict):
        raise TypeError("journal entry is not a JSON object")
    found = event_command(config, event)
    if found is None:
        return None
    key, record = found
    raw_ts = event.get("__REALTIME_TIMESTAMP")
    if raw_ts is None:
        raise ValueError(f"journal event for incident {key} missing __REALTIME_TIMESTAMP")
    at = int(raw_ts) / 1_000_000
    send_oom_notice(config, key, at, record, store=store, env=env)
    return str(record.get("scope_unit") or f"oc-mem-{key}.scope")


def _clear_open_fault_on_completed_pass(
    store: Any,
    *,
    env: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Clear an open unit_notices fault head for oc-memory-cap-watch.service via UnitNotices.completed_pass after I-3 attestation."""
    from engine.identity import IdentityRefused, attested_unit, load_non_session_actors
    from engine.room import Room
    from engine.supervision import UnitNotices

    notice_ans = Room.over(store).unit_notice("system", WATCH)
    if not notice_ans.get("ok"):
        if notice_ans.get("code") == "not_found":
            return None
        raise RuntimeError(
            f"supervision unit_notice read failed: "
            f"{notice_ans.get('code')}: {notice_ans.get('message')}"
        )
    if (notice_ans.get("data") or {}).get("meaning") != "fault":
        return None
    eff_env = os.environ if env is None else env
    kind, bare_unit = attested_unit(environ=eff_env)
    actor_id = f"{kind}:{bare_unit}"
    unit_name = f"{bare_unit}.service"
    if actor_id != "job:oc-memory-cap-watch" or unit_name != WATCH:
        raise IdentityRefused(
            "not_attested",
            f"completed_pass requires job:oc-memory-cap-watch ({WATCH}), got {actor_id!r}",
        )
    actors = load_non_session_actors()
    row = actors.get(WATCH)
    if row is None or "notice" not in row.get("acts", ()):
        raise IdentityRefused(
            "act_not_listed",
            f"{actor_id} does not list act 'notice' in config/field_ownership.toml",
        )
    raw_inv = eff_env.get("INVOCATION_ID")
    invocation_id = raw_inv.strip() if isinstance(raw_inv, str) and raw_inv.strip() else None
    with store.write(("state", "supervision")) as tx:
        return UnitNotices.completed_pass(
            tx,
            {
                "manager": "system",
                "unit": WATCH,
                "meaning": "all_clear",
                "reason": "completed_pass",
                "source": "completed_pass",
                "sender": actor_id,
                "invocation_id": invocation_id,
                "observed_at": time.time(),
            },
        )


# @beacon[
#   id=oc-memory-cap@watch,
#   slice_labels=opc-basic,opc-runtime-code,opc-stores,
#   kind=ast,
#   comment=Type=notify OOM watcher: initializes commands-only DB, sends READY=1 before replaying every journald-retained boot over kernel and PID 1 OOM match sets, commits idempotent act-2 Mail.send notices, clears any open oc-memory-cap-watch.service unit_notices fault head strictly via I-3 attested job:oc-memory-cap-watch (act 'notice' via attested_unit + load_non_session_actors) and UnitNotices.completed_pass after a clean pass (no-oping with zero writes when no fault is open; propagating attestation/read/write errors loudly without sending WATCHDOG=1), and tails the current boot with a 60 s quiet wake sending WATCHDOG=1 from the main thread.,
# ]
def watch(
    config: cap.Profile,
    *,
    store: Any = None,
    env: Mapping[str, Any] | None = None,
    notify: Callable[[str], Any] = sd_notify,
    list_boots: Callable[[], list[str]] = list_retained_boots,
    replay_boot: Callable[[str], Iterable[bytes]] = _replay_boot_lines,
    open_live: Callable[[str], Any] = _open_live_journal,
    quiet_wake_s: float = WATCH_QUIET_WAKE_S,
    once: bool = False,
    max_wakes: int | None = None,
    test_worker: Any = None,
    sent_scopes: list[str] | None = None,
) -> int:
    """Replay every retained boot, tail live journal OOM lines, send act-2 Mail notices, and notify systemd."""
    from engine.store import Store

    cap.initialize(config)
    owned_store = Store.open() if store is None else None
    active_store = owned_store if owned_store is not None else store
    reader = None
    try:
        notify("READY=1")
        boots = list(list_boots())
        if not boots:
            raise RuntimeError("journalctl --list-boots returned no boots")

        committed = 0
        for boot_id in boots[:-1]:
            for raw_line in replay_boot(boot_id):
                scope_unit = _handle_journal_line(config, raw_line, store=active_store, env=env)
                if scope_unit is not None:
                    committed += 1
                    if sent_scopes is not None:
                        sent_scopes.append(scope_unit)
            _clear_open_fault_on_completed_pass(active_store, env=env)
            notify("WATCHDOG=1")
            if once and committed > 0:
                return 0

        reader = open_live(boots[-1])
        tail = b""
        wakes = 0
        next_prune = time.monotonic() + PRUNE_INTERVAL_S
        while True:
            ready, _, _ = select.select([reader.stdout], [], [], quiet_wake_s)
            wakes += 1
            if ready:
                data = os.read(reader.stdout.fileno(), 65536)
                if not data:
                    raise RuntimeError("the OOM journal reader stopped")
                lines = (tail + data).split(b"\n")
                tail = lines.pop()
                for line in lines:
                    if not line:
                        continue
                    scope_unit = _handle_journal_line(config, line, store=active_store, env=env)
                    if scope_unit is not None:
                        committed += 1
                        if sent_scopes is not None:
                            sent_scopes.append(scope_unit)
                _clear_open_fault_on_completed_pass(active_store, env=env)
                notify("WATCHDOG=1")
                if once and committed > 0:
                    return 0
            else:
                _clear_open_fault_on_completed_pass(active_store, env=env)
                notify("WATCHDOG=1")

            if time.monotonic() >= next_prune:
                prune(config)
                next_prune = time.monotonic() + PRUNE_INTERVAL_S

            if max_wakes is not None and wakes >= max_wakes:
                return 0
            if test_worker is not None and test_worker.poll() is not None and committed == 0:
                raise RuntimeError("The disposable allocator exited without a recorded OOM kill")
    finally:
        if reader is not None:
            if reader.poll() is None:
                reader.terminate()
            reader.wait()
        if owned_store is not None:
            owned_store.close()


def watcher_commit() -> tuple[str | None, str | None]:
    """Read running watcher MainPID /proc cmdline commit; return (commit, None) or (None, reason)."""
    try:
        done = subprocess.run(
            ["/usr/bin/systemctl", "show", WATCH, "--property=MainPID", "--value"],
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return None, f"{type(error).__name__}: {error}"
    if done.returncode != 0:
        return None, (done.stderr or done.stdout).strip()[:200] or f"systemctl show exit {done.returncode}"
    pid = (done.stdout or "").strip()
    if not pid.isdigit() or int(pid) <= 0:
        return None, f"MainPID is {pid!r}"
    try:
        raw = Path(f"/proc/{int(pid)}/cmdline").read_bytes()
    except OSError as error:
        return None, f"/proc/{int(pid)}/cmdline: {error}"
    commit = commit_from_cmdline([part for part in raw.decode("utf-8", "replace").split("\0") if part])
    if not commit:
        return None, "cmdline names no published commit"
    return commit, None


def shim_target(name: str = "bash") -> tuple[str | None, str | None]:
    """Read symlink target of one installed shim alias; return (target, None) or (None, reason)."""
    try:
        return os.readlink(cap.INSTALL_DIR / name), None
    except OSError as error:
        return None, str(error)


def shim_commit(name: str = "bash") -> tuple[str | None, str | None]:
    target, err = shim_target(name)
    if err is not None or not target:
        return None, err or "missing link"
    commit = commit_from_cmdline([str(cap.INSTALL_DIR / target)])
    if not commit:
        return None, f"link target {target!r} names no 40-hex commit"
    return commit, None


# @beacon[
#   id=oc-memory-cap@status,
#   slice_labels=opc-basic,opc-runtime-code,
#   kind=ast,
#   comment=Verifies oc-memory-cap-watch.service is active, watcher and shim commits match the published snapshot commit C, every installed closure file and journald-oc-oom.conf SHA-256 match C, python3 -I imports the closure cleanly, and live shared/session cgroup budgets match config; prints not known with reason and returns non-zero on any failure with zero swallows.,
# ]
def status(
    config: cap.Profile,
    *,
    published_source: dict[str, Any] | None = None,
    repo_root: Path | None = None,
    python_bin: str = "/usr/bin/python3",
) -> int:
    ok = True

    try:
        info = subprocess.run(["/usr/bin/systemctl", "is-active", WATCH], capture_output=True, text=True)
    except (OSError, subprocess.SubprocessError) as error:
        print(f"Command memory cap watcher: not known ({error}).")
        ok = False
    else:
        watcher_state = info.stdout.strip() or (info.stderr.strip() or f"exit {info.returncode}")
        print(f"Command memory cap watcher: {watcher_state} ({WATCH}).")
        if info.returncode != 0 or watcher_state != "active":
            ok = False

    source = identity_from_file(__file__) if published_source is None else published_source
    expected_commit = source.get("commit") if isinstance(source, dict) else None
    if not isinstance(expected_commit, str) or not re.fullmatch(r"[0-9a-f]{40}", expected_commit):
        print("Published snapshot commit: not known (not running from a published snapshot).")
        expected_commit = None
        ok = False
    expected_root = _source_root(source, repo_root)

    running, running_err = watcher_commit()
    installed, installed_err = shim_commit("memory_cap_exec.py")
    print(
        "Command memory cap source: "
        + (f"watcher {running[:8]}" if running else f"watcher not known ({running_err})")
        + " · "
        + (f"shim {installed[:8]}" if installed else f"shim not known ({installed_err})")
        + " · "
        + (f"published {expected_commit[:8]}" if expected_commit else "published not known")
    )
    if not running or not installed or not expected_commit:
        ok = False
    elif running != expected_commit or installed != expected_commit:
        print("  commit mismatch between running watcher, installed shim, and published snapshot.")
        ok = False

    try:
        cap_cfg = cap.load_cap_config(expected_root / "config" / "command_memory_cap.json")
        alias_names = (*cap_cfg["native_names"], "memory_cap_exec.py")
    except (OSError, ValueError) as error:
        print(f"Alias config: not known ({error}).")
        alias_names = ()
        ok = False

    if installed:
        expected_target = f"commits/{installed}/memory_cap_exec.py"
        for name in alias_names:
            target, err = shim_target(name)
            if err is not None or target != expected_target:
                print(f"  alias {name}: not known ({err or f'points to {target!r}, expected {expected_target!r}'})")
                ok = False

        commit_dir = cap.INSTALL_DIR / "commits" / installed
        for src_rel, closure_rel, _mode in CLOSURE_FILES:
            inst_path = commit_dir / closure_rel
            src_path = expected_root / src_rel
            try:
                inst_sha = _sha256_file(inst_path)
                src_sha = _sha256_file(src_path)
            except OSError as error:
                print(f"  closure {closure_rel}: not known ({error})")
                ok = False
            else:
                if inst_sha != src_sha:
                    print(f"  closure {closure_rel}: sha256 mismatch ({inst_sha[:12]} != {src_sha[:12]})")
                    ok = False
        try:
            verify_closure_python_i(commit_dir, python_bin=python_bin)
        except (OSError, RuntimeError, subprocess.SubprocessError) as error:
            print(f"  closure python3 -I import: not known ({error})")
            ok = False

    journald_inst = JOURNALD_DROPIN_DIR / JOURNALD_DROPIN_NAME
    journald_src = expected_root / "scripts" / "systemd" / JOURNALD_DROPIN_NAME
    try:
        j_inst_sha = _sha256_file(journald_inst)
        j_src_sha = _sha256_file(journald_src)
    except OSError as error:
        print(f"  journald {JOURNALD_DROPIN_NAME}: not known ({error})")
        ok = False
    else:
        if j_inst_sha != j_src_sha:
            print(f"  journald {JOURNALD_DROPIN_NAME}: sha256 mismatch ({j_inst_sha[:12]} != {j_src_sha[:12]})")
            ok = False

    shared = cap.CGROUP / config.parent.lstrip("/")
    try:
        values = cap.limits_at(config.parent)
    except (OSError, ValueError) as error:
        print(f"Shared high / max / swap (GiB): not known ({error})")
        values = None
        ok = False
    else:
        print("Shared high / max / swap (GiB): " + " / ".join(f"{value / cap.GIB:g}" for value in values))
        if values != config.shared:
            ok = False

    if values is not None:
        try:
            leaves = sorted(shared.glob(f"{config.slice}-*.slice"))
        except OSError as error:
            print(f"Session slices: not known ({error})")
            ok = False
        else:
            if not leaves:
                print("No command scopes active at this read.")
            for leaf in leaves:
                try:
                    budget = cap.limits_at(f"{config.parent}/{leaf.name}")
                except (OSError, ValueError) as error:
                    print(f"  {leaf.name}: not known ({error})")
                    ok = False
                else:
                    print(f"  {leaf.name}: " + " / ".join(f"{value / cap.GIB:g}" for value in budget) + " GiB")
                    if budget != config.session:
                        ok = False

    return 0 if ok else 1


def load_lab(path: Path) -> cap.Profile:
    data = json.loads(path.read_text(encoding="utf-8"))
    return cap.Profile(Path(data["state"]), data["slice"], tuple(data["session"]), tuple(data["shared"]), True)


ALLOCATOR = """
chunks = []
for i in range(40):
    chunk = bytearray(32 * 1024 * 1024)
    for j in range(0, len(chunk), 4096):
        chunk[j] = 1
    chunks.append(chunk)
"""


@contextmanager
def lab(root: Path):
    """Exactly one throwaway namespace, a 1 GiB session max, no swap and no production units."""
    root.mkdir(parents=True, exist_ok=True)
    name = "ocmemtest_" + uuid.uuid4().hex[:12]
    shared = (2 * cap.GIB, 2 * cap.GIB, 0)
    # Test the kill, not minutes of reclaim throttling before it. Production still has distinct settings.
    session = (cap.GIB, cap.GIB, 0)
    config = cap.Profile(root / "state", name, session, shared, True)
    spec = root / "memory-cap-test.json"
    spec.write_text(
        json.dumps({"state": str(config.state), "slice": name, "session": session, "shared": shared}),
        encoding="utf-8",
    )
    repo_root = HERE.parent
    for src_rel, closure_rel, mode in CLOSURE_FILES:
        dst = root / closure_rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(repo_root / src_rel, dst)
        dst.chmod(int(mode, 8))
    for alias in cap.aliases(root / "config" / "command_memory_cap.json"):
        (root / alias).symlink_to("memory_cap_exec.py")
    cap.initialize(config)
    units = Path("/run/systemd/system")
    shared_file = units / f"{name}.slice"
    drop = units / f"{name}-.slice.d/50-test-memory.conf"
    try:
        for path, header, limits in (
            (shared_file, "", shared),
            (drop, "[Unit]\nStopWhenUnneeded=yes\n\n", session),
        ):
            source_file = root / path.name
            source_file.write_text(
                header
                + "[Slice]\nMemoryAccounting=yes\n"
                + "\n".join(
                    f"{k}={v}" for k, v in zip(("MemoryHigh", "MemoryMax", "MemorySwapMax"), limits)
                )
                + "\n",
                encoding="utf-8",
            )
            sudo("/usr/bin/install", "-D", "-m", "0644", str(source_file), str(path))
        sudo("/usr/bin/systemctl", "daemon-reload")
        yield config, spec
    finally:
        if shared_file.exists():
            sudo("/usr/bin/systemctl", "stop", shared_file.name)
        if drop.exists():
            sudo("/usr/bin/unlink", str(drop))
        if drop.parent.is_dir():
            sudo("/usr/bin/rmdir", str(drop.parent))
        if shared_file.exists():
            sudo("/usr/bin/unlink", str(shared_file))
        sudo("/usr/bin/systemctl", "daemon-reload")


# @beacon[
#   id=oc-memory-cap@test_notice,
#   slice_labels=opc-basic,opc-runtime-code,
#   kind=ast,
#   comment=Operator probe in a disposable namespace: triggers one OOM kill, runs watch(once=True) to commit its keyed act-2 Mail.send notice, and asserts the committed row through Room.message_by_key and Room.messages with zero notices table or Mail polling.,
# ]
def test_notice(scratch: Path, *, store: Any = None) -> int:
    """Use only when the Manager expects the live test item."""
    from engine.room import Room
    from engine.store import Store

    with tempfile.TemporaryDirectory(prefix="command-cap-test-", dir=scratch) as folder:
        with lab(Path(folder)) as (config, spec):
            command = f"exec /usr/bin/python3 -c {shlex.quote(ALLOCATOR)}"
            env = {**os.environ, cap.REAL_SHELL: "/bin/bash", "OPENCODE_SESSION_ID": "ses_memorycaptest"}
            env.pop(cap.CLAUDE_ID, None)
            worker = subprocess.Popen([str(spec.parent / "bash"), "-c", command], env=env)
            sent_scopes: list[str] = []
            try:
                result = watch(config, store=store, once=True, test_worker=worker, sent_scopes=sent_scopes)
                if result != 0 or not sent_scopes:
                    raise RuntimeError(f"Disposable test watcher did not commit an OOM notice (exit {result})")
            finally:
                worker.wait()

            scope_unit = sent_scopes[-1]
            from engine import identity
            from engine.state.messages import emergency_key
            kind, unit = identity.attested_unit()
            mail_key = emergency_key(f"{kind}:{unit}", f"memory-cap:{scope_unit}")
            owned_store = Store.open() if store is None else None
            active_store = owned_store if owned_store is not None else store
            try:
                room = Room(active_store)
                by_key = room.message_by_key(mail_key)
                if not by_key.get("ok") or not isinstance(by_key.get("data"), dict):
                    raise RuntimeError(f"Committed test notice {mail_key!r} not found via Room.message_by_key")
                listed = room.messages(to="role:primary", wake="now", kind="notice", newest=True, limit=20)
                if not listed.get("ok"):
                    raise RuntimeError(f"Room.messages query failed: {listed.get('error')}")
                rows = listed.get("items") or []
                if not any(row.get("key") == mail_key for row in rows):
                    raise RuntimeError(f"Committed test notice {mail_key!r} missing from Room.messages")
                print(f"Disposable test notice recorded: M-{by_key['data']['id']} ({mail_key})")
                return 0
            finally:
                if owned_store is not None:
                    owned_store.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--install", action="store_true")
    actions.add_argument("--status", action="store_true")
    actions.add_argument("--watch", action="store_true", help=argparse.SUPPRESS)
    actions.add_argument("--test-notice", type=Path, metavar="SCRATCH_DIRECTORY")
    parser.add_argument("--lab", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    try:
        config = load_lab(args.lab) if args.lab else cap.profile()
        if args.install:
            return install()
        if args.test_notice:
            return test_notice(args.test_notice.resolve())
        if args.watch:
            return watch(config)
        return status(config)
    except Exception as error:
        print(f"Command memory cap: {error}.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
