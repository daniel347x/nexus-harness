#!/usr/bin/env python3
"""Install the daily archive timer, run its one slot, or read retained Manager notices."""
from __future__ import annotations

import argparse
import asyncio
from datetime import date, datetime, time, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

import oc_archive_alerts as alerts
from published_source import stable_entry

HERE = Path(__file__).resolve().parent
LAUNCHER = stable_entry("scripts/oc.sh", origin=__file__)
UNIT = "oc-archive-daily"
UNIT_DIR = Path("/etc/systemd/system")
SLOT_UTC = time(19, tzinfo=timezone.utc)
DAY = timedelta(days=1)
MANAGER_ACTION = ("Fix only the Needs a fix section under Dan's standing ruling [ap:G5MLJR]: edit any record (a ConductorState or any "
                  "Anchor Point, its Conductor alive or dead), or forklift an Opus 5.5 program to do it; halt only "
                  "when a fix is dangerous or ambiguous. The next daily slot (19:00 UTC) archives what is then clean; "
                  "no check-in run is needed. Per program: oc.sh records_check HANDLE lists every parse error with "
                  "its exact repair; oc.sh archive_daily --program HANDLE (a dry run) shows its plan.")
NOTICE_BUDGET = 200_000  # oc_steer.ARCHIVE_CAP: the notice is never cropped below this (Dan's ruling [ap:32YZXP])
NOTICE_SECTIONS = (("needs_a_fix", "Needs a fix"), ("held_on_purpose", "Held on purpose"),
                   ("waiting_on_dan", "Waiting on Dan's word"))


def schedule_dir():
    ledger = Path(os.environ.get("OC_ARCHIVE_LEDGER") or
                  Path.home() / ".local/state/opencode-companion/archive/cuts.jsonl")
    return ledger.parent / "daily" / "schedule"


def write_json(path, value):
    """Publish a local receipt atomically, so an interrupted writer leaves no half-written notice."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def sudo(*command, input_text=None):
    """One non-interactive sudo call (Dan's passwordless rule); a refusal names the command and stops the install."""
    done = subprocess.run(["sudo", "-n", *command], input=input_text, capture_output=True, text=True, timeout=120)
    if done.returncode != 0:
        raise RuntimeError(f"sudo {' '.join(command)}: {(done.stderr or done.stdout or '').strip()[:300]}")
    return done.stdout


def render_units(user, home):
    """The repository's unit text with the launcher (systemd-escaped), the user and the home filled in."""
    launcher = str(LAUNCHER).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$")
    return {name: (HERE / "systemd" / name).read_text(encoding="utf-8")
            .replace("@OC_SH@", launcher).replace("@USER@", user).replace("@HOME@", home)
            for name in (f"{UNIT}.service", f"{UNIT}.timer")}


# @beacon[
#   id=oc-archive-schedule@install,
#   slice_labels=opc-basic,opc-history,opc-runtime-code,opc-archive,
#   kind=ast,
#   comment=oc.sh archive_schedule --install, the daily archive's on switch: writes the oc-archive-daily system service and timer (19:00 UTC) bound to the canonical stable_entry oc.sh path, so each tick runs published origin/main; rewrites only changed unit text, keeps the slot clock (slot.json), disables a legacy user timer, then enables and starts the timer. Run only on Dan's word.,
# ]
def install(folder, unit_dir, now, *, user=None, home=None):
    """Install the system units, run as the installing user; keep the first installation's clock on a repeat."""
    if os.geteuid() == 0 and user is None:
        raise RuntimeError("run --install as the user the archive runs as (it uses sudo -n itself), not as root")
    import pwd
    user = user or pwd.getpwuid(os.getuid()).pw_name
    home = home or str(Path.home())
    for name, content in render_units(user, home).items():
        target = unit_dir / name
        current = target.read_text(encoding="utf-8") if target.exists() else None
        if current != content:
            sudo("tee", str(target), input_text=content)
            sudo("chmod", "0644", str(target))
            print(f"installed {target}")
    state = folder / "slot.json"
    if not state.exists():
        first_due = now.date() + (DAY if now.timetz() >= SLOT_UTC else timedelta(0))
        write_json(state, {"next_due": first_due.isoformat()})
    legacy = Path(os.environ.get("XDG_CONFIG_HOME") or Path(home) / ".config") / "systemd/user" / f"{UNIT}.timer"
    if legacy.exists():
        subprocess.run(["systemctl", "--user", "disable", "--now", f"{UNIT}.timer"], timeout=60)
        print(f"disabled the old user timer; its files stay until removed by hand: {legacy.parent}/{UNIT}.*")
    sudo("systemctl", "daemon-reload")
    sudo("systemctl", "enable", "--now", f"{UNIT}.timer")
    shown = subprocess.run(["systemctl", "list-timers", "--all", f"{UNIT}.timer"], capture_output=True, text=True,
                           timeout=60)
    print((shown.stdout or shown.stderr or "").strip())
    return 0


def run_archive(apply):
    """Invoke the archive CLI with --json and take report.path from this child's Contract C file receipt.

    The scheduled apply (the timer's slot) also applies each program's freeze sweep, explicitly: `archive_daily
    --apply --sweep-apply` (MasterSpec §11.6, the daily installed with the sweep applying). A preview stays a plain
    `archive_daily` dry run, and archive_daily's own --apply still never implies the sweep. The child receipt is
    authoritative even when stdout carries contradictory JSON or trailing human progress, so the caller-owned
    `--receipt-file` channel replaces the old last-line stdout scan."""
    from oc_receipt import read_receipt_file
    command = ["/bin/bash", str(LAUNCHER), "archive_daily"]
    if apply:
        command += ["--apply", "--sweep-apply"]
    command.append("--json")
    chunks: list[str] = []
    with tempfile.TemporaryDirectory() as temporary:
        receipt_path = Path(temporary) / "receipt.json"
        command += ["--receipt-file", str(receipt_path)]
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, encoding="utf-8", errors="replace") as child:
            for raw in child.stdout:
                print(raw, end="", flush=True)
                chunks.append(raw)
            code = child.wait()
        try:
            rec = read_receipt_file(receipt_path)
        except ValueError:
            rec = None
    lines = [line.rstrip() for line in "".join(chunks).splitlines() if line.strip()]
    last = lines[-1] if lines else ""
    report = rec.get("report") if isinstance(rec, dict) else None
    report_path = report.get("path") if isinstance(report, dict) else None
    receipt = Path(report_path).resolve() if isinstance(report_path, str) and report_path else None
    return code, receipt, last


# @beacon[
#   id=oc-archive-schedule@report_issues,
#   slice_labels=opc-basic,opc-history,
#   kind=ast,
#   comment=Read one apply receipt into needs-a-fix held-on-purpose and waiting-on-Dan sections using the shared notice classifier. Preserve every named hold failure size warning and catalog problem without treating Keep, paused programs or keeps caused only by an unreachable session host (retries at the next run) as repairs. Ordinary quick age holds remain silent; the default flattened list keeps older callers compatible.,
# ]
def report_issues(report, *, grouped=False):
    """Classify the existing batch outcomes; grouped=True supplies the notice's three distinct sections."""
    if report.get("apply") is not True or any(not isinstance(report.get(key), list) for key in ("programs", "archives")):
        raise ValueError("not an apply receipt from archive_daily")
    clean = {"archives": {"archived", "gone"}, "sealed_programs": {"archived", "included"},
             "quick_seals": {"sealed"}, "programs": {"cut", "nothing_to_cut", "quick"}}
    states = report.get("archive_states") or {}
    groups = {key: [] for key, _ in NOTICE_SECTIONS}
    issues = groups["needs_a_fix"]
    for row in alerts.surfaced(report):
        groups[alerts.notice_class(row)].append(alerts.program_issue(row))
    if states.get("_error"):
        issues.append(f"Archive catalog: {states['_error']}")
    for section, expected in clean.items():
        for row in report.get(section) or []:
            outcome = row["outcome"]
            name = " ".join(filter(None, (row.get("title"), row.get("program"), row.get("dock")))) or "Archive batch"
            age_hold = section == "quick_seals" and outcome == "held" and row.get("hold_kind") == "age"
            if section == "programs" and (alerts.hold_class(row) or alerts.still_large(row)):
                pass  # already named, first, above
            elif outcome not in expected and not age_hold:
                detail = row.get("why") or row.get("error") or "; ".join(row.get("holds") or [])
                category = alerts.notice_class(row, section)
                if category:
                    line = f"{name}: {outcome.replace('_', ' ')}" + (f" — {detail}" if detail else "")
                    if category == "held_on_purpose":
                        line += "; no repair is requested"
                    groups[category].append(line)
            if outcome == "cut" and row["moved"] < row["planned"]:
                if alerts.host_unreachable(row):
                    groups["held_on_purpose"].append(
                        f"{name}: cut {row['moved']} of {row['planned']} planned subtrees "
                        "(the rest kept while a host did not answer; retries at the next run)")
                else:
                    issues.append(f"{name}: cut {row['moved']} of {row['planned']} planned subtrees; see the recheck log")
            if outcome == "archived" and row.get("file") and not states.get("_error"):
                file = re.split(r"[/\\]", row["file"])[-1]
                if states.get(file) not in ("active", "dormant"):
                    issues.append(f"{name}: {file} is {states.get(file) or 'missing from the archive catalog'}")
            for warning in (row.get("seal_reply") or {}).get("warnings") or []:
                issues.append(f"{name}: seal warning — {warning}")
            for line in row.get("log", "").splitlines():
                if line.startswith(("WARN: scry cleanup failed:", "WARN: keystone cleanup failed:")):
                    issues.append(f"{name}: {line}")
    groups = {key: list(dict.fromkeys(lines)) for key, lines in groups.items()}
    return groups if grouped else [line for key, _ in NOTICE_SECTIONS for line in groups[key]]


def notice_path(folder, day):
    return folder / "notices" / f"{day}.json"


# @beacon[
#   id=oc-archive-schedule@show_repair,
#   slice_labels=opc-basic,opc-history,
#   kind=ast,
#   comment=oc.sh archive_schedule --repair HANDLE: a held program's repair text (what is wrong, where, the concrete repair, the read-only check), from the newest receipt that planned it, for the Manager, who fixes it under Dan's standing ruling G5MLJR. Exit 1 when no receipt holds the program.,
# ]
def show_repair(folder, handle):
    """Print the repair for `handle` from the newest receipt (apply or dry run) that planned it."""
    core = re.sub(r"^(?:\[ap:|ap:|\[)|\]$", "", handle.strip(), flags=re.I).upper()
    for path in sorted(folder.parent.glob("daily-*Z.json"), reverse=True)[:30]:
        try:
            rows = read_json(path).get("programs") or []
        except (OSError, ValueError, AttributeError):
            continue
        row = next((r for r in rows if r.get("program") == f"[ap:{core}]"), None)
        if row is None:
            continue
        if not alerts.hold_class(row):
            print(f"[ap:{core}] is not held in {path.name} ({row.get('outcome')}): nothing to repair", file=sys.stderr)
            return 1
        print(alerts.repair_text(row))
        print(f"(from {path.name}; {alerts.owner_short(row.get('owner')) or 'owner not probed'})", file=sys.stderr)
        return 0
    print(f"no daily receipt planned [ap:{core}]: run oc.sh archive_daily --program \"[ap:{core}]\" first",
          file=sys.stderr)
    return 1


def show_status(folder, now):
    """Print whether archiving works, then each problem and detail; exit 1 when anything needs attention."""
    state = alerts.status(folder, now)
    print(f"Archive: {state['line']}")
    for line in state["fixes"]:
        print(f"  needs a fix: {line}")
    for line in state["problems"]:
        print(f"  ⚠️  {line}")
    for line in state["details"]:
        print(f"  {line}")
    holds = folder / "holds.json"
    if holds.exists():
        try:
            for program, entry in sorted(read_json(holds).items(), key=lambda kv: -(kv[1].get("tree_bytes") or 0)):
                print(f"  held since {entry.get('first_held', '?')[:10]} · {alerts.mib(entry.get('tree_bytes'))} · "
                      f"{program} {(entry.get('title') or '')[:50]} · {entry.get('why') or ''}"[:300])
        except (OSError, ValueError, AttributeError):
            print(f"  (holds file unreadable: {holds})")
    return 0 if state["ok"] else 1


def pending(path):
    return not (path.with_suffix(".admitted").exists() or path.with_suffix(".seen").exists())


def show_pending(folder):
    for path in sorted((folder / "notices").glob("*.json")):
        if pending(path):
            notice = read_json(path)
            print(notice_text(notice, path))
            if notice.get("kind") == "workflowy_size":
                # Display is this notice's delivery to the next Manager. There
                # is no acknowledgement task, and it is not shown again.
                path.with_suffix(".seen").touch()
                print()
            else:
                print(f"After reading this report: oc.sh archive_schedule --ack {notice['day']}\n")
    return 0


def notice_text(notice, path):
    """Three sections with repair authority limited to faults; legacy notices still render as needs-a-fix.
    Keep every line within the existing NOTICE_BUDGET and preserve the evidence pointer."""
    if notice.get("kind") == "workflowy_size":
        return notice["text"]
    groups = notice.get("groups") or {"needs_a_fix": notice["issues"]}
    issues = [line for key, _ in NOTICE_SECTIONS for line in groups.get(key, [])]
    evidence = f"Batch receipt: {notice['receipt']}" if notice["receipt"] else f"Journal: journalctl -u {UNIT}.service"
    needs = len(groups.get("needs_a_fix", []))
    head = f"Daily archive {'needs attention' if needs else 'report'} · {notice['day']} UTC · {len(issues)} item{'s' if len(issues) != 1 else ''}" \
        + (f"\nIn Workflowy: {notice['summary']}." if notice.get("summary") else "")
    action = MANAGER_ACTION if needs else "No faults need a repair in this notice."
    tail = (f"\n\n{action}\nHeld on purpose is not a fault. Waiting on Dan's word authorizes no release or seal; "
            f"leave it as it is unless Dan chooses otherwise.\n{evidence}\nNotice: {path}")
    shown, count = [], 0
    budget = NOTICE_BUDGET - len(head) - len(tail) - 300
    for key, label in NOTICE_SECTIONS:
        shown.append(f"\n\n{label}:")
        if not groups.get(key):
            shown.append("\n- None.")
        for line in groups.get(key, []):
            bullet = "\n- " + " ".join(str(line).split())
            if len(bullet) > budget:
                break
            shown.append(bullet)
            count += 1
            budget -= len(bullet)
    extra = f"\n- {len(issues) - count} more in the local notice." if len(issues) > count else ""
    return head + "".join(shown) + extra + tail


def _primary_manager_stamp() -> str | None:
    """The primary Manager's Room stamp ('NNN' or 'NNN-x'), or None; delegates to oc_common."""
    from oc_common import primary_manager_session
    return primary_manager_session()


def local_duty(state):
    """When Workflowy is unreadable, use Room's primary stamp only if runtime labels agree."""
    import oc_managers

    if state["current"] is not None or state["programs_ask"]["id"] is not None:
        return state
    if not any(line.startswith("Workflowy UNKNOWN") for line in state["notes"]):
        return state
    number = oc_managers.norm(_primary_manager_stamp())
    primary_labels = {label for conv in state["conversations"].values() for label in conv["numbers"] if label.isdigit()}
    if not primary_labels or number != max(primary_labels, key=int):
        return state
    print(f"Workflowy directory unavailable; using the local primary stamp and matching Manager conversation: {number}.")
    return oc_managers.assemble((int(number), {}), [], state["conversations"], state["reads"], state["caller"],
                                notes=state["notes"], inbox=state["inbox_agent"])


# @beacon[
#   id=oc-archive-schedule@deliver_notice,
#   slice_labels=opc-archive,opc-mail,
#   kind=ast,
#   comment=Commit one retained archive notice to the Manager through Mail.send behind Mail.require_live (exit 75 pre-cutover), with kind=notice, when=now and wake_landed=False; the .admitted receipt carries the Mail id/state, a size notice also writes .dispatched, and a pending path returns 1. No native send, duty resolver or Workflowy capture runs here.,
# ]
async def deliver_notice(path):
    """Commit one retained archive notice to the Manager through Mail. Size notices use the local directory and never write Workflowy."""
    import hashlib

    from engine.msg import Mail, MailNotLive
    from engine.seats import Seats
    from engine.store import Store

    if not pending(path):
        return 0
    notice = read_json(path)
    size_notice = notice.get("kind") == "workflowy_size"
    if size_notice and path.with_suffix(".dispatched").exists():
        return 1  # A lost reply is not permission to send the same notice twice; --pending still shows it.
    text = notice_text(notice, path)
    store = Store.open()
    try:
        Mail.ensure(store)
        mail = Mail(store, Seats(store))
        mail.require_live()
        sha12 = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
        row = mail.send(key=f"archive-notice:{path.name}:{sha12}", kind="notice", when="now", sender="engine",
                        recipient="manager", body=text, authority="system", sender_actor="engine",
                        sender_class="system", author_kind="system_notice", wake_landed=False)
        receipt = {"mail_id": f"M-{row['id']}", "id": row["id"], "state": row["state"]}
        write_json(path.with_suffix(".admitted"), receipt)
        if size_notice:
            write_json(path.with_suffix(".dispatched"), receipt)
        print(f"✅ pending: {receipt['mail_id']} → manager · notice · now · committed to Mail")
        return 1 if pending(path) else 0
    except MailNotLive:
        print("NOT LIVE: Mail cutover_state is not live; the archive notice is retained (exit 75).", file=sys.stderr)
        return 75
    finally:
        store.close()


# @beacon[
#   id=oc-archive-schedule@start_size_check,
#   slice_labels=opc-workflowy-size,
#   kind=ast,
#   comment=Start the local nightly size child before the archive command without waiting for its parse or delivery. The existing system unit retains child processes; launch failures are logged and reported separately without changing archive work or its exit code.,
# ]
def start_size_check(folder):
    """No wait, pipe or shared lock: a failed or slow size check cannot hold the archive's critical path."""
    return subprocess.Popen(["/bin/bash", str(LAUNCHER), "wfsize", "--scheduled", "--notice-folder", str(folder)],
                            stdin=subprocess.DEVNULL)


# @beacon[
#   id=oc-archive-schedule@scheduled_run,
#   slice_labels=opc-basic,opc-history,opc-archive,
#   kind=ast,
#   comment=The timer's one run (archive_schedule --apply): claim today's 19:00 UTC slot in slot.json (missed slots are reported, never caught up), start the detached Workflowy size child, then run archive_daily --apply --sweep-apply --json and read its receipt. Classify every held, failed or still-large program into the notice sections and deliver the notice to the Manager; a clean run stays silent. The size child never changes the archive's exit code.,
# ]
def scheduled_run(folder, now):
    """Run the current slot only and persist the classified notice; a killed run retains its attempted date."""
    state_path = folder / "slot.json"
    today = now.date()
    state = read_json(state_path) if state_path.exists() else {"next_due": today.isoformat()}
    due = date.fromisoformat(state["next_due"])
    if now.timetz() < SLOT_UTC or today < due:
        return 0
    issues = []
    if state.get("running"):
        issues.append(f"The archive slot on {state['running']} UTC ended without a recorded result.")
    if due < today:
        end = today - DAY
        dates = f"{due} through {end}" if due != end else str(due)
        issues.append(f"Missed archive slot{'s' if due != end else ''}: {dates} UTC; no catch-up apply was run.")
    state = {"next_due": (today + DAY).isoformat(), "running": today.isoformat()}
    write_json(state_path, state)
    receipt, summary = None, ""
    groups = {key: [] for key, _ in NOTICE_SECTIONS}
    groups["needs_a_fix"] = issues
    try:
        start_size_check(folder)
    except Exception as error:  # This optional reporting child never fails or delays the archive command.
        print(f"Workflowy size check could not start: {error}", file=sys.stderr, flush=True)
        try:
            import oc_wfsize
            failed = oc_wfsize.failure(oc_wfsize.state_dir(), folder, now, error)
            if failed:
                print(f"Workflowy size notice is waiting for the next Manager: {failed}", file=sys.stderr)
        except Exception as failed:
            print(f"Workflowy size failure report could not be stored: {failed}", file=sys.stderr)
    try:
        code, receipt, last = run_archive(apply=True)
        if code:
            status = f"exit {code}" if code > 0 else f"signal {-code}"
            issues.append(f"archive_daily stopped with {status}" + (f": {last}" if last else "."))
        if receipt:
            report = read_json(receipt)
            classified = report_issues(report, grouped=True)
            for key, _ in NOTICE_SECTIONS:
                groups[key].extend(classified[key])
            issues.extend(alerts.standing_holds(report, folder, now))
            summary = alerts.held_summary(report)
        elif not code:
            raise ValueError("archive_daily returned no batch receipt")
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
        code = 1
        issues.append(f"Archive command or receipt failed: {error}")
    path = notice_path(folder, today)
    # `groups` owns classification; keep the old flat field for existing local notice readers.
    issues = [line for key, _ in NOTICE_SECTIONS for line in groups[key]]
    if issues:
        write_json(path, {"day": today.isoformat(), "receipt": str(receipt) if receipt else None,
                          "summary": summary, "groups": groups, "issues": issues})
    write_json(state_path, {"next_due": state["next_due"]})
    if issues:
        print(f"Archive notice: {path}", flush=True)
        try:
            subprocess.run(["/bin/bash", str(LAUNCHER), "archive_schedule", "--deliver", str(today)], timeout=240)
        except (OSError, subprocess.TimeoutExpired) as error:
            print(f"Archive notice delivery did not finish: {error}", file=sys.stderr)
        if pending(path):
            print(f"Archive notice is waiting for the next Manager: {path}", file=sys.stderr)
    return code if code >= 0 else 128 - code


# @beacon[
#   id=oc-archive-schedule@main,
#   slice_labels=opc-basic,opc-history,
#   kind=ast,
#   comment=Install the system units, run the archive slot with its independent size child or preview, report archive health and read pending notices. Archive notices keep their acknowledgement command; a retained size notice clears on display without acknowledgement and delivers through a local-only Manager directory.,
# ]
def main(argv=None):
    """Dispatch installation, a dry run, the systemd service's apply or local Manager notice operations."""
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--install", action="store_true",
                      help="install or refresh the system timer in /etc/systemd/system (sudo -n; idempotent)")
    mode.add_argument("--apply", action="store_true", help="run the current scheduled UTC slot (systemd service)")
    mode.add_argument("--status", action="store_true",
                      help="is archiving working? the timer, the newest due slot, waiting notices, what is held")
    mode.add_argument("--repair", metavar="HANDLE",
                      help="print a held program's repair text from the newest receipt; the Manager fixes it ([ap:G5MLJR])")
    mode.add_argument("--pending", action="store_true", help="show undelivered and unacknowledged notices")
    mode.add_argument("--ack", type=date.fromisoformat, metavar="YYYY-MM-DD", help="mark a retained notice read")
    mode.add_argument("--deliver", type=date.fromisoformat, help=argparse.SUPPRESS)
    mode.add_argument("--deliver-size", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    folder, now = schedule_dir(), datetime.now(timezone.utc)
    try:
        if args.install:
            return install(folder, UNIT_DIR, now)
        if args.apply:
            return scheduled_run(folder, now)
        if args.status:
            return show_status(folder, now)
        if args.repair:
            return show_repair(folder, args.repair)
        if args.pending:
            return show_pending(folder)
        if args.ack:
            path = notice_path(folder, args.ack)
            if not path.is_file():
                raise ValueError(f"no archive notice for {args.ack}")
            path.with_suffix(".seen").touch()
            return 0
        if args.deliver:
            return asyncio.run(deliver_notice(notice_path(folder, args.deliver)))
        if args.deliver_size:
            return asyncio.run(deliver_notice(args.deliver_size))
        code, _, _ = run_archive(apply=False)
        return code if code >= 0 else 128 - code
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"archive_schedule: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
