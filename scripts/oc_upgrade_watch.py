#!/usr/bin/env python3
"""oc_upgrade_watch.py: the weekly check that we have not fallen behind OpenCode, Claude Code or Pocock's skills.

Why: upstream OpenCode deletes old releases, so falling weeks behind can leave no small upgrade
step (2026-11-08: every 2.0.x/2.1.x release was gone and 2.2.x needed a port). Once a week this
script compares what is installed with the newest downloadable release of each, runs
`oc_upgrade.sh --check` against a newer OpenCode (read-only: a sparse source clone and the contract
checks, nothing installed), and tells the Manager on duty when anything is behind. Its third look
is Matt Pocock's skills, the HTML REPORT writer's copied files (oc_pocock.weekly): his newest version
is fetched and checked, never adopted; the Manager hears only when a file we copy changed (adopt with
`oc.sh pocock --adopt`), no longer fits (nothing adopted), or a sentence our texts carry was reworded.
Up to date: it prints nothing and only appends one line to the history file.

    oc.sh upgrade_watch                 # one check now (notifies the Manager only when behind)
    oc.sh upgrade_watch --no-notify     # one check, report only
    oc.sh upgrade_watch --install       # weekly systemd user timer (Sunday 12:00, catches up after downtime)
    oc.sh upgrade_watch --uninstall     # remove the timer
    oc.sh upgrade_watch --status        # the timer and the last report

Reports: ~/.local/state/opencode-companion/upgrade-watch/ (latest.json, report-*.txt, history.tsv).
Upgrading itself stays a Manager's act: docs page "UPGRADING OpenCode AND Claude Code" [ap:H4D5FQ].
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from published_source import stable_entry

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
STATE = Path.home() / ".local/state/opencode-companion/upgrade-watch"
UNIT_DIR = Path.home() / ".config/systemd/user"
UNIT = "oc-upgrade-watch"
UPSTREAM = "anomalyco/opencode"
ASSET = "opencode-linux-x64.tar.gz"
CLAUDE_PACKAGE = "@anthropic-ai/claude-code"
CHECK_TIMEOUT = 2400


def version_key(text: str | None) -> tuple[int, ...] | None:
    """`v2.2.6` / `opencode v2.0.24` / `2.1.300 (Claude Code)` -> (2, 2, 6); None when absent."""
    match = re.search(r"(\d+)\.(\d+)\.(\d+)", text or "")
    return tuple(int(part) for part in match.groups()) if match else None


def newest_downloadable(releases: list[dict], asset: str = ASSET) -> str | None:
    """Highest non-draft, non-prerelease tag whose release still carries the Linux asset."""
    usable = [r for r in releases if not r.get("draft") and not r.get("prerelease")
              and version_key(r.get("tag_name"))
              and any(a.get("name") == asset for a in r.get("assets") or [])]
    return max(usable, key=lambda r: version_key(r["tag_name"]))["tag_name"] if usable else None


def run(cmd: list[str], timeout: int) -> tuple[int | None, str]:
    # The systemd user timer runs with a minimal PATH; `claude`, `npm` and `node` live in ~/.local/bin.
    env = dict(os.environ)
    env["PATH"] = os.pathsep.join([str(Path.home() / ".local/bin"), env.get("PATH", "")])
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
        return done.returncode, (done.stdout or "") + (done.stderr or "")
    except (OSError, subprocess.TimeoutExpired) as error:
        return None, f"{type(error).__name__}: {error}"


def gather() -> dict:
    found: dict = {"at": datetime.now().astimezone().isoformat(timespec="seconds")}
    code, out = run([str(Path.home() / ".opencode/bin/opencode"), "--version"], 60)
    found["opencode_installed"] = ".".join(map(str, version_key(out))) if version_key(out) else None
    code, out = run(["gh", "api", f"repos/{UPSTREAM}/releases?per_page=40"], 120)
    try:
        releases = json.loads(out) if code == 0 else []
    except json.JSONDecodeError:
        releases = []
    newest = newest_downloadable(releases) if isinstance(releases, list) else None
    found["opencode_newest"] = newest.lstrip("v") if newest else None
    found["opencode_downloadable"] = sorted({r["tag_name"] for r in releases if isinstance(r, dict)
                                             and any(a.get("name") == ASSET for a in r.get("assets") or [])},
                                            key=lambda t: version_key(t) or (), reverse=True)[:8]
    code, out = run(["claude", "--version"], 60)
    found["claude_installed"] = ".".join(map(str, version_key(out))) if version_key(out) else None
    code, out = run(["npm", "view", CLAUDE_PACKAGE, "version"], 120)
    found["claude_newest"] = ".".join(map(str, version_key(out))) if code == 0 and version_key(out) else None
    # Antigravity's installed hash and its last verdict (P5 §6.4); lazy so the watch still answers without oc_native.
    try:
        import oc_native
        record = oc_native.artifact_record("antigravity")
        verdict = oc_native.installed_verdict("antigravity")
    except Exception:  # noqa: BLE001 — a broken reader is reported as unknown, never as up to date
        record, verdict = None, None
    found["antigravity_installed"] = record.get("sha12") if isinstance(record, dict) else None
    found["antigravity_verdict"] = verdict.get("state") if isinstance(verdict, dict) else None
    return found


def behind(installed: str | None, newest: str | None) -> bool:
    return bool(installed and newest and version_key(newest) > version_key(installed))


def _run_split(cmd: list[str], timeout: int) -> tuple[int | None, str, str]:
    # The systemd user timer runs with a minimal PATH; `claude`, `npm` and `node` live in ~/.local/bin.
    env = dict(os.environ)
    env["PATH"] = os.pathsep.join([str(Path.home() / ".local/bin"), env.get("PATH", "")])
    try:
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)
        return done.returncode, done.stdout or "", done.stderr or ""
    except (OSError, subprocess.TimeoutExpired) as error:
        return None, "", f"{type(error).__name__}: {error}"


def contract_check(version: str, report_dir: Path) -> dict:
    """`oc_upgrade.sh --check --json vX` (read-only). Returns exit code, a one-line verdict and the output file.

    The Contract C receipt arrives through the caller-owned --receipt-file, so a contradictory or trailing stdout
    line can never change the verdict; a corrupt or absent file is None, never a prose fallback."""
    from oc_receipt import read_receipt_file
    with tempfile.TemporaryDirectory() as temporary:
        receipt_path = Path(temporary) / "receipt.json"
        code, stdout, stderr = _run_split(["bash", str(HERE / "oc_upgrade.sh"), "--check", "--json",
                                           "--receipt-file", str(receipt_path), version], CHECK_TIMEOUT)
        try:
            receipt = read_receipt_file(receipt_path)
        except ValueError:
            receipt = None
    path = report_dir / f"check-{version}.txt"
    path.write_text(stdout + stderr, encoding="utf-8")
    outcome = receipt.get("outcome") if isinstance(receipt, dict) else None
    checks_failed = receipt.get("checks_failed") if isinstance(receipt, dict) else None
    if code is None:
        verdict = "timed out or did not run"
    elif code == 0 and outcome == "ok":
        verdict = "passes"
    elif type(checks_failed) is int and checks_failed > 0:
        verdict = f"{checks_failed} contract check(s) fail"
    else:
        verdict = f"exit {code}"
    return {"exit": code, "verdict": verdict, "output": str(path)}


def message(found: dict) -> str:
    lines = ["UPGRADE WATCH: automated weekly check, not a new instruction from Dan."]
    if behind(found["opencode_installed"], found["opencode_newest"]):
        check = found.get("opencode_check") or {}
        lines.append(f"OpenCode: installed {found['opencode_installed']}, newest downloadable {found['opencode_newest']}; "
                     f"`oc_upgrade.sh --check` {check.get('verdict', 'not run')} ({check.get('output', '')}).")
    if behind(found["claude_installed"], found["claude_newest"]):
        lines.append(f"Claude Code: installed {found['claude_installed']}, newest {found['claude_newest']}.")
    for key, what in (("opencode_newest", "the newest OpenCode release"), ("claude_newest", "the newest Claude Code"),
                      ("opencode_installed", "the installed OpenCode"), ("claude_installed", "the installed Claude Code")):
        if not found.get(key):
            lines.append(f"Could not read {what} (network or tool failure); see the report.")
    lines += pocock_lines(found.get("pocock"))
    lines.append(f"Report: {found['report']}. How to upgrade, and the risks: docs page [ap:H4D5FQ]. "
                 "Upstream deletes old OpenCode releases, so a small step now beats a port later.")
    return "\n".join(lines)


def pocock_look() -> dict:
    """The third look: Pocock's skills fetched and checked, never adopted (oc_pocock.weekly). Never raises."""
    try:
        import oc_pocock
        return oc_pocock.weekly()
    except Exception as error:  # the OpenCode and Claude Code looks never depend on this one
        return {"status": "unreadable", "problems": [f"{type(error).__name__}: {error}"[:300]], "notices": []}


def pocock_lines(look: dict | None) -> list[str]:
    """oc_pocock's own wording for the look; none when it is current, or was not taken."""
    if not look:
        return []
    try:
        import oc_pocock
        return oc_pocock.message_lines(look)
    except Exception as error:
        return [f"Could not look at Pocock's skills ({type(error).__name__}: {error})"[:300]]


def needs_attention(found: dict) -> bool:
    """Something is behind or could not be read, or Pocock's skills need the Manager (a file we copy changed, no
    longer fits, or a sentence our texts carry was reworded)."""
    pocock = found.get("pocock")
    return (behind(found["opencode_installed"], found["opencode_newest"])
            or behind(found["claude_installed"], found["claude_newest"])
            or not all(found.get(k) for k in ("opencode_installed", "opencode_newest",
                                                "claude_installed", "claude_newest"))
            or bool(pocock) and (pocock.get("status") != "current" or bool(pocock.get("notices"))))


def check(notify: bool) -> int:
    STATE.mkdir(parents=True, exist_ok=True)
    found = gather()
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    if behind(found["opencode_installed"], found["opencode_newest"]):
        found["opencode_check"] = contract_check("v" + found["opencode_newest"], STATE)
    found["pocock"] = pocock_look()
    found["report"] = str(STATE / f"report-{stamp}.txt")
    attention = needs_attention(found)
    text = message(found) if attention else "UPGRADE WATCH: OpenCode, Claude Code and Pocock's skills are current."
    Path(found["report"]).write_text(text + "\n\n" + json.dumps(found, indent=2) + "\n", encoding="utf-8")
    (STATE / "latest.json").write_text(json.dumps(found, indent=2) + "\n", encoding="utf-8")
    with (STATE / "history.tsv").open("a", encoding="utf-8") as history:
        history.write("\t".join([found["at"], str(found["opencode_installed"]), str(found["opencode_newest"]),
                                 (found.get("opencode_check") or {}).get("verdict", "-"),
                                 str(found["claude_installed"]), str(found["claude_newest"]),
                                 str((found.get("pocock") or {}).get("status", "-"))]) + "\n")
    if not attention:
        return 0
    print(text)
    if notify:
        try:
            from oc_runon_alert import notify_manager
            receipt = notify_manager(text)
            print(f"Manager notice: {receipt.get('status')} ({receipt.get('recipient')})")
        except Exception as error:  # the report on disk stays the record
            print(f"Manager notice not sent: {error}", file=sys.stderr)
            return 3
    return 0


def install() -> int:
    UNIT_DIR.mkdir(parents=True, exist_ok=True)
    (UNIT_DIR / f"{UNIT}.service").write_text(
        "[Unit]\nDescription=Weekly OpenCode and Claude Code upgrade watch (opencode-companion)\n\n"
        f"[Service]\nType=oneshot\nExecStart=/bin/bash {stable_entry('scripts/oc.sh', origin=__file__)} upgrade_watch\n"
        f"TimeoutStartSec={CHECK_TIMEOUT + 600}\n", encoding="utf-8")
    (UNIT_DIR / f"{UNIT}.timer").write_text(
        "[Unit]\nDescription=Weekly OpenCode and Claude Code upgrade watch\n\n"
        "[Timer]\nOnCalendar=Sun *-*-* 12:00:00\nPersistent=true\nRandomizedDelaySec=15min\n\n"
        "[Install]\nWantedBy=timers.target\n", encoding="utf-8")
    for cmd in (["systemctl", "--user", "daemon-reload"], ["systemctl", "--user", "enable", "--now", f"{UNIT}.timer"]):
        code, out = run(cmd, 60)
        if code != 0:
            print(out, file=sys.stderr)
            return 1
    code, out = run(["loginctl", "show-user", os.environ.get("USER", ""), "--property=Linger"], 30)
    if "Linger=yes" not in out:
        print("note: user lingering is off; the timer runs only while a WSL login session exists. "
              "`sudo loginctl enable-linger $USER` keeps it running.")
    return status()


def uninstall() -> int:
    run(["systemctl", "--user", "disable", "--now", f"{UNIT}.timer"], 60)
    for suffix in ("service", "timer"):
        (UNIT_DIR / f"{UNIT}.{suffix}").unlink(missing_ok=True)
    run(["systemctl", "--user", "daemon-reload"], 60)
    print("removed the weekly upgrade watch")
    return 0


def status() -> int:
    code, out = run(["systemctl", "--user", "list-timers", f"{UNIT}.timer", "--all"], 30)
    print(out.strip())
    latest = STATE / "latest.json"
    print(latest.read_text(encoding="utf-8").strip() if latest.exists() else "no report yet")
    return 0


# @beacon[
#   id=opc@upgrade_watch_main,
#   slice_labels=opc-basic,opc-runtime-compat,
#   kind=ast,
#   comment=Weekly upgrade watch: installed vs newest downloadable OpenCode and Claude Code; a read-only oc_upgrade.sh --check on a newer OpenCode; Pocock's skills fetched and checked, never adopted (oc_pocock.weekly); and Antigravity's installed sha12 and last verdict, recorded but kept out of the message and needs_attention (its alerts belong to the minute check). Tells the Manager on duty only when something is behind, changed or unreadable; --install sets the weekly systemd user timer.,
# ]
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--install", action="store_true", help="install and start the weekly systemd user timer")
    group.add_argument("--uninstall", action="store_true", help="remove the timer")
    group.add_argument("--status", action="store_true", help="show the timer and the last report")
    parser.add_argument("--no-notify", action="store_true", help="report only; never notify the Manager")
    args = parser.parse_args(argv)
    if args.install:
        return install()
    if args.uninstall:
        return uninstall()
    if args.status:
        return status()
    return check(notify=not args.no_notify)


if __name__ == "__main__":
    sys.exit(main())
