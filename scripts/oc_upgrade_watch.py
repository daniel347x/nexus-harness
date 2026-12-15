#!/usr/bin/env python3
"""oc_upgrade_watch.py: weekly OpenCode, Claude Code, and Pocock upgrade watch (Unit 3 U3-P18).

Compares installed vs newest downloadable OpenCode and Claude Code releases at the act, runs
read-only `oc_upgrade.sh --check --json --receipt-file <path>` when OpenCode is behind, writes
advisory display records (`latest.json`, `report-*.txt`, `history.tsv`), decides `needs_attention`
solely from its own check run (no stored verdict reads, no silent swallows, no timeouts),
and sends one keyed act-2 notice to `role:inbox` via `Mail.send` as `job:oc-upgrade-watch`.
`--install` installs `oc-upgrade-watch.{service,timer}` as systemd system units with explicit
`User=`, `Group=`, `Environment=HOME=...`, `Environment=PATH=...`, and zero start timeouts.
"""
from __future__ import annotations

import argparse
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import pwd
import re
import subprocess
import sys
import tempfile
import time
from typing import Any

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from engine.msg.store import Mail  # noqa: E402
from engine.store import Store  # noqa: E402
import native_surface  # noqa: E402
from published_source import stable_entry  # noqa: E402

STATE = Path.home() / ".local/state/opencode-companion/upgrade-watch"
UNIT_DIR = Path("/etc/systemd/system")
UNIT = "oc-upgrade-watch"
UNITS = (f"{UNIT}.service", f"{UNIT}.timer")
SENDER = "job:oc-upgrade-watch"
UPSTREAM = "anomalyco/opencode"
ASSET = "opencode-linux-x64.tar.gz"
CLAUDE_PACKAGE = "@anthropic-ai/claude-code"


def version_key(text: str | None) -> tuple[int, ...] | None:
    """`v2.2.6` / `opencode v2.0.24` / `2.1.300 (Claude Code)` -> (2, 2, 6); None when absent."""
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", text or "")
    return tuple(int(part) for part in match.groups()) if match else None


def newest_downloadable(releases: list[dict], asset: str = ASSET) -> str | None:
    """Highest non-draft, non-prerelease tag whose release still carries the Linux asset."""
    usable = [
        r
        for r in releases
        if isinstance(r, dict)
        and not r.get("draft")
        and not r.get("prerelease")
        and version_key(r.get("tag_name"))
        and any(a.get("name") == asset for a in r.get("assets") or [])
    ]
    return max(usable, key=lambda r: version_key(r["tag_name"]))["tag_name"] if usable else None


def _command_env() -> dict[str, str]:
    env = dict(os.environ)
    env["PATH"] = os.pathsep.join([str(Path.home() / ".local/bin"), env.get("PATH", "")])
    return env


def run(cmd: list[str], *, runner: Callable[..., Any] | None = None) -> tuple[int, str, str]:
    """Run one command to its own exit with zero timeout; OSError propagates visibly to callers."""
    exec_fn = subprocess.run if runner is None else runner
    done = exec_fn(cmd, capture_output=True, text=True, env=_command_env())
    return done.returncode, done.stdout or "", done.stderr or ""


def _run_checked(
    cmd: list[str],
    *,
    label: str,
    errors: dict[str, str],
    runner: Callable[..., Any] | None = None,
) -> tuple[int | None, str, str]:
    try:
        code, stdout, stderr = run(cmd, runner=runner)
    except OSError as exc:
        errors[label] = f"{type(exc).__name__}: {exc}"
        return None, "", errors[label]
    if code != 0:
        detail = ((stderr or stdout).strip() or f"exit {code}")[:300]
        errors[label] = f"exit {code}: {detail}"
    return code, stdout, stderr


def gather(*, runner: Callable[..., Any] | None = None) -> dict[str, Any]:
    """Read installed and newest downloadable OpenCode and Claude Code versions at the act."""
    errors: dict[str, str] = {}
    found: dict[str, Any] = {
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "errors": errors,
    }

    code, out, err = _run_checked(
        [str(Path.home() / ".opencode/bin/opencode"), "--version"],
        label="opencode_installed",
        errors=errors,
        runner=runner,
    )
    vk = version_key(out + err) if code == 0 else None
    found["opencode_installed"] = ".".join(map(str, vk)) if vk else None
    if code == 0 and vk is None:
        errors["opencode_installed"] = "unparsable version output"

    code, out, _ = _run_checked(
        ["gh", "api", f"repos/{UPSTREAM}/releases?per_page=40"],
        label="opencode_newest",
        errors=errors,
        runner=runner,
    )
    releases: list[dict] = []
    if code == 0:
        try:
            parsed = json.loads(out)
        except json.JSONDecodeError as exc:
            errors["opencode_newest"] = f"JSONDecodeError: {exc}"
        else:
            if not isinstance(parsed, list):
                errors["opencode_newest"] = "unexpected non-list GitHub releases response"
            else:
                releases = parsed
    newest = newest_downloadable(releases) if releases else None
    found["opencode_newest"] = newest.lstrip("v") if newest else None
    if code == 0 and "opencode_newest" not in errors and found["opencode_newest"] is None:
        errors["opencode_newest"] = f"no downloadable {ASSET} release found"
    found["opencode_downloadable"] = sorted(
        {
            r["tag_name"]
            for r in releases
            if isinstance(r, dict)
            and any(a.get("name") == ASSET for a in r.get("assets") or [])
        },
        key=lambda t: version_key(t) or (),
        reverse=True,
    )[:8]

    code, out, err = _run_checked(
        ["claude", "--version"],
        label="claude_installed",
        errors=errors,
        runner=runner,
    )
    vk = version_key(out + err) if code == 0 else None
    found["claude_installed"] = ".".join(map(str, vk)) if vk else None
    if code == 0 and vk is None:
        errors["claude_installed"] = "unparsable version output"

    code, out, _ = _run_checked(
        ["npm", "view", CLAUDE_PACKAGE, "version"],
        label="claude_newest",
        errors=errors,
        runner=runner,
    )
    vk = version_key(out) if code == 0 else None
    found["claude_newest"] = ".".join(map(str, vk)) if vk else None
    if code == 0 and vk is None:
        errors["claude_newest"] = "unparsable version output"

    return found


def behind(installed: str | None, newest: str | None) -> bool:
    return bool(installed and newest and version_key(newest) > version_key(installed))


def contract_check(
    version: str,
    report_dir: Path,
    *,
    runner: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Run read-only `oc_upgrade.sh --check --json --receipt-file <path> <version>` to exit (zero timeout)."""
    from oc_receipt import read_receipt_file

    receipt_error: str | None = None
    receipt: dict[str, Any] | None = None
    with tempfile.TemporaryDirectory() as temporary:
        receipt_path = Path(temporary) / "receipt.json"
        try:
            code, stdout, stderr = run(
                [
                    "bash",
                    str(HERE / "oc_upgrade.sh"),
                    "--check",
                    "--json",
                    "--receipt-file",
                    str(receipt_path),
                    version,
                ],
                runner=runner,
            )
        except OSError as exc:
            code, stdout, stderr = None, "", f"{type(exc).__name__}: {exc}"
        else:
            try:
                receipt = read_receipt_file(receipt_path)
            except (OSError, ValueError) as exc:
                receipt_error = f"{type(exc).__name__}: {exc}"
    path = report_dir / f"check-{version}.txt"
    path.write_text(stdout + stderr, encoding="utf-8")
    outcome = receipt.get("outcome") if isinstance(receipt, dict) else None
    checks_failed = receipt.get("checks_failed") if isinstance(receipt, dict) else None
    if code is None:
        verdict = f"did not run ({stderr})"
    elif receipt_error is not None:
        verdict = f"receipt unreadable ({receipt_error})"
    elif code == 0 and outcome == "ok":
        verdict = "passes"
    elif type(checks_failed) is int and checks_failed > 0:
        verdict = f"{checks_failed} contract check(s) fail"
    else:
        verdict = f"exit {code}"
    return {
        "exit": code,
        "verdict": verdict,
        "output": str(path),
        "receipt_error": receipt_error,
    }


def pocock_look() -> dict[str, Any]:
    """Fetch and check Matt Pocock's skills; records unread/import error visibly instead of clean."""
    import oc_pocock

    return oc_pocock.weekly()


def pocock_lines(look: dict[str, Any] | None) -> list[str]:
    if not look:
        return []
    import oc_pocock

    return oc_pocock.message_lines(look)


def needs_attention(found: dict[str, Any]) -> bool:
    """Decide solely from this check run's own observations (never from stored verdicts)."""
    pocock = found.get("pocock")
    oc_check = found.get("opencode_check")
    errors = found.get("errors") or {}
    return (
        behind(found.get("opencode_installed"), found.get("opencode_newest"))
        or behind(found.get("claude_installed"), found.get("claude_newest"))
        or bool(errors)
        or not all(
            found.get(k)
            for k in ("opencode_installed", "opencode_newest", "claude_installed", "claude_newest")
        )
        or (isinstance(oc_check, dict) and oc_check.get("verdict") != "passes")
        or (bool(pocock) and (pocock.get("status") != "current" or bool(pocock.get("notices"))))
    )


def message(found: dict[str, Any]) -> str:
    lines = ["UPGRADE WATCH: automated weekly check, not a new instruction from Dan."]
    if behind(found.get("opencode_installed"), found.get("opencode_newest")):
        chk = found.get("opencode_check") or {}
        lines.append(
            f"OpenCode: installed {found['opencode_installed']}, newest downloadable {found['opencode_newest']}; "
            f"`oc_upgrade.sh --check` {chk.get('verdict', 'not run')} ({chk.get('output', '')})."
        )
    if behind(found.get("claude_installed"), found.get("claude_newest")):
        lines.append(
            f"Claude Code: installed {found['claude_installed']}, newest {found['claude_newest']}."
        )
    errors = found.get("errors") or {}
    for key, what in (
        ("opencode_newest", "the newest OpenCode release"),
        ("claude_newest", "the newest Claude Code"),
        ("opencode_installed", "the installed OpenCode"),
        ("claude_installed", "the installed Claude Code"),
    ):
        if not found.get(key) or key in errors:
            detail = f" ({errors[key]})" if key in errors else ""
            lines.append(f"Could not read {what}{detail}; see the report.")
    if "pocock" in errors:
        lines.append(f"Could not read Pocock's skills ({errors['pocock']}); see the report.")
    else:
        lines += pocock_lines(found.get("pocock"))
    lines.append(
        f"Report: {found['report']}. How to upgrade, and the risks: docs page [ap:H4D5FQ]. "
        "Upstream deletes old OpenCode releases, so a small step now beats a port later."
    )
    return "\n".join(lines)


def _notice_key(found: dict[str, Any]) -> str:
    day = str(found.get("at", ""))[:10] or "unknown"
    oc_part = f"{found.get('opencode_installed') or 'unread'}->{found.get('opencode_newest') or 'unread'}"
    cc_part = f"{found.get('claude_installed') or 'unread'}->{found.get('claude_newest') or 'unread'}"
    return f"upgrade-watch:{day}:{oc_part}:{cc_part}"


def send_inbox_notice(
    body: str,
    *,
    key: str,
    store: Store | None = None,
    mail_sender: Callable[..., Any] | None = None,
    now: float | None = None,
    actor: str = SENDER,
) -> dict[str, Any]:
    """Send one keyed act-2 notice strictly to `role:inbox` as `job:oc-upgrade-watch`."""
    ts = time.time() if now is None else now
    if mail_sender is not None:
        return mail_sender(
            to="role:inbox",
            body=body,
            kind="notice",
            key=key,
            delivery="steer",
            wake="now",
            sender=actor,
            now=ts,
        )
    own_store = store is None
    active_store = Store.open() if own_store else store
    try:
        mail = Mail(active_store)
        return mail.send(
            to="role:inbox",
            body=body,
            kind="notice",
            key=key,
            delivery="steer",
            wake="now",
            attested_actor=actor,
            now=ts,
        )
    finally:
        if own_store:
            active_store.close()


def check(
    notify: bool,
    *,
    state_dir: Path = STATE,
    runner: Callable[..., Any] | None = None,
    pocock_fn: Callable[[], dict[str, Any]] | None = None,
    store: Store | None = None,
    mail_sender: Callable[..., Any] | None = None,
    now: float | None = None,
) -> int:
    state_dir.mkdir(parents=True, exist_ok=True)
    found = gather(runner=runner)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M")
    if behind(found.get("opencode_installed"), found.get("opencode_newest")):
        found["opencode_check"] = contract_check(
            "v" + found["opencode_newest"], state_dir, runner=runner
        )
    try:
        found["pocock"] = (pocock_look if pocock_fn is None else pocock_fn)()
    except Exception as exc:
        found["errors"]["pocock"] = f"{type(exc).__name__}: {exc}"[:300]
        found["pocock"] = {"status": "unreadable", "problems": [found["errors"]["pocock"]], "notices": []}
    found["report"] = str(state_dir / f"report-{stamp}.txt")
    attention = needs_attention(found)
    text = (
        message(found)
        if attention
        else "UPGRADE WATCH: OpenCode, Claude Code and Pocock's skills are current."
    )
    Path(found["report"]).write_text(
        text + "\n\n" + json.dumps(found, indent=2) + "\n", encoding="utf-8"
    )
    (state_dir / "latest.json").write_text(json.dumps(found, indent=2) + "\n", encoding="utf-8")
    with (state_dir / "history.tsv").open("a", encoding="utf-8") as history:
        history.write(
            "\t".join(
                [
                    found["at"],
                    str(found["opencode_installed"]),
                    str(found["opencode_newest"]),
                    (found.get("opencode_check") or {}).get("verdict", "-"),
                    str(found["claude_installed"]),
                    str(found["claude_newest"]),
                    str((found.get("pocock") or {}).get("status", "-")),
                ]
            )
            + "\n"
        )
    if not attention:
        return 0
    print(text)
    if notify:
        receipt = send_inbox_notice(
            text,
            key=_notice_key(found),
            store=store,
            mail_sender=mail_sender,
            now=now,
        )
        print(f"Inbox notice sent: {receipt}")
    return 0


def _resolve_unit_identity(
    *,
    user: str | None = None,
    home: str | None = None,
    base_posix_path: Sequence[str] | None = None,
) -> tuple[str, str, str]:
    pw_entry = pwd.getpwuid(os.getuid()) if (user is None or home is None) else None
    eff_user = pw_entry.pw_name if user is None else user
    eff_home = pw_entry.pw_dir if home is None else home
    raw_posix = tuple(
        native_surface.path_config()["base_posix_path"]
        if base_posix_path is None
        else base_posix_path
    )
    ordered: list[str] = []
    for part in (f"{eff_home}/.local/bin", f"{eff_home}/.opencode/bin", *raw_posix):
        if part not in ordered:
            ordered.append(part)
    return eff_user, eff_home, os.pathsep.join(ordered)


def unit_text(
    name: str,
    *,
    user: str | None = None,
    home: str | None = None,
    base_posix_path: Sequence[str] | None = None,
) -> str:
    """Render `scripts/systemd/oc-upgrade-watch.{service,timer}` with User=, explicit env, zero timeouts."""
    eff_user, eff_home, eff_path = _resolve_unit_identity(
        user=user, home=home, base_posix_path=base_posix_path
    )
    return (
        (HERE / "systemd" / name)
        .read_text(encoding="utf-8")
        .replace("@OC_SH@", str(stable_entry("scripts/oc.sh", origin=__file__)))
        .replace("@USER@", eff_user)
        .replace("@HOME@", eff_home)
        .replace("@PATH@", eff_path)
        .replace("@REPO@", str(stable_entry("", origin=__file__)))
    )


def install_commands(unit_dir: Path = UNIT_DIR) -> list[list[str]]:
    commands: list[list[str]] = []
    for name in UNITS:
        target = unit_dir / name
        commands += [
            ["sudo", "-n", "tee", str(target)],
            ["sudo", "-n", "chmod", "0644", str(target)],
        ]
    return commands + [
        ["sudo", "-n", "systemctl", "daemon-reload"],
        ["sudo", "-n", "systemctl", "enable", "--now", f"{UNIT}.timer"],
    ]


def install(
    *,
    dry_run: bool = False,
    runner: Callable[..., Any] | None = None,
    unit_dir: Path = UNIT_DIR,
    user: str | None = None,
    home: str | None = None,
    base_posix_path: Sequence[str] | None = None,
) -> int:
    """Install `oc-upgrade-watch.{service,timer}` as systemd system units with User= and zero timeouts."""
    texts = {
        name: unit_text(name, user=user, home=home, base_posix_path=base_posix_path)
        for name in UNITS
    }
    commands = install_commands(unit_dir)
    if dry_run:
        for name, text in texts.items():
            print(f"# {unit_dir / name}\n{text}")
        print("would run:\n" + "\n".join("  " + " ".join(c) for c in commands))
        return 0
    exec_fn = subprocess.run if runner is None else runner
    for command in commands:
        name = Path(command[-1]).name if len(command) >= 3 and command[2] == "tee" else None
        done = exec_fn(command, input=texts[name] if name else None, capture_output=True, text=True)
        if done.returncode != 0:
            print(
                f"❌ {' '.join(command)} failed (exit {done.returncode}): "
                f"{' '.join((done.stderr or done.stdout or '').split())[:300]}",
                file=sys.stderr,
            )
            return 1
    return 0


def uninstall(*, runner: Callable[..., Any] | None = None, unit_dir: Path = UNIT_DIR) -> int:
    exec_fn = subprocess.run if runner is None else runner
    commands = [
        ["sudo", "-n", "systemctl", "disable", "--now", f"{UNIT}.timer"],
        ["sudo", "-n", "rm", "-f", str(unit_dir / f"{UNIT}.service"), str(unit_dir / f"{UNIT}.timer")],
        ["sudo", "-n", "systemctl", "daemon-reload"],
    ]
    for command in commands:
        done = exec_fn(command, capture_output=True, text=True)
        if done.returncode != 0:
            print(done.stderr or done.stdout, file=sys.stderr)
            return 1
    print("removed the weekly upgrade watch system units")
    return 0


def status(*, state_dir: Path = STATE, runner: Callable[..., Any] | None = None) -> int:
    code, out, err = run(["systemctl", "status", f"{UNIT}.timer", "--no-pager"], runner=runner)
    print((out or err).strip())
    latest = state_dir / "latest.json"
    print(latest.read_text(encoding="utf-8").strip() if latest.exists() else "no report yet")
    return 0 if code in (0, 3) else 1


# @beacon[
#   id=opc@upgrade_watch_main,
#   slice_labels=opc-basic,opc-runtime-compat,
#   kind=ast,
#   comment=Weekly upgrade watch (job:oc-upgrade-watch): compares installed vs newest OpenCode/Claude Code and runs read-only oc_upgrade.sh --check --receipt-file with zero timeouts, zero stored-verdict reads, and zero swallows; alerts role:inbox via Mail.send act 2 and installs as a systemd system unit with User= and explicit Environment.,
# ]
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--install", action="store_true", help="install and start the weekly systemd system timer")
    group.add_argument("--uninstall", action="store_true", help="remove the weekly system timer")
    group.add_argument("--status", action="store_true", help="show the system timer and the last report")
    parser.add_argument("--dry-run", action="store_true", help="print rendered unit files without installing")
    parser.add_argument("--no-notify", action="store_true", help="report only; never send inbox notice")
    args = parser.parse_args(argv)
    if args.install:
        return install(dry_run=args.dry_run)
    if args.uninstall:
        return uninstall()
    if args.status:
        return status()
    return check(notify=not args.no_notify)


if __name__ == "__main__":
    sys.exit(main())
