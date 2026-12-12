"""The one-time W2-C cutover (UnitSpec 8VYPIQ rev 2, §6.2–§6.3): a closed census, the five-cohort importer and the atomic flip.

What a caller learns:

- ``run_cutover_census(store, …)`` — a strictly read-only census of everything that could still send on the old
  authority: the process tree (primary identity fields only; never a descriptor table), both systemd unit scopes,
  Program Core plus the three native runtime inventories, the resident Python senders' loaded source, and the pending
  ``engine_once`` intents. It returns a :class:`CensusReport` whose ``ok`` is true only when every list of doubt is
  empty, with a deterministic ``census_sha256`` binding the flip receipt to the exact snapshot.
- ``import_and_flip(store, …)`` — under ``dry_run=False`` only, after every pre-flip gate passes and the cohort files
  validate, it imports the surviving legacy cohorts idempotently (desk deliveries, open asks, still-armed desk wakes,
  untaken digest lines, the Strand ledger), then in ONE trusted transaction drops the three retired tables and flips
  ``msg_counters.cutover_state = (1, 'live')``; only after that commit does it disable armed ``desk-wake-*.timer``
  units and retire ``strands/ledger.json``. An interruption at any point leaves either the pre-flip state or the
  complete live state, and a retry never duplicates a row or re-sends a message.
- ``cutover_status(store)`` — the read-only answer to "where is the cutover now".
- ``_ONE_TIME_W2_WITNESS_ONLY`` — the private, one-time table of kernel identities this single WSL cutover may set
  aside when a secondary process field is unreadable: the host user's systemd manager and its ``(sd-pam)`` helper,
  root/kernel OS daemons, the four byte-exact Ubuntu ``/system.slice`` OS daemons, the host user's own
  ``/bin/login -f`` session wrapper, and the exact root ``oc-tripwire.service`` watch. It is deliberately NOT
  exported, never shared with ``claude_headless/census.py`` and never a generic exemption: every descendant is
  inspected on its own, a root shell in ``user-0.slice`` never matches, and any generic interpreter, shell or
  runtime is always unknown.

The process reading keeps the literal process-root path at module level and every function takes the directory it
reads, so no function both names the process root and parses a private stat line.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shlex
import sqlite3
import subprocess
import time
from typing import Any, Iterator
import uuid

from ..store import RETIRED_SCHEMA_NAMES, RETIRED_TABLES
from .vocab import CutoverBlocked

DEFAULT_PROC_ROOT = Path("/proc")
REPO_ROOT = Path(__file__).resolve().parents[3]

PRIMARY_FIELDS = ("stat", "comm", "cmdline", "cgroup")
SECONDARY_FIELDS = ("environ", "maps", "exe", "cwd")
DEAD_STATES = frozenset({"Z", "X"})
LIVE_STATES = frozenset({"R", "S", "D", "T", "t", "I"})
INTERPRETERS = frozenset({"python", "python3", "python3.11", "python3.12", "bash", "sh", "dash", "zsh",
                          "node", "bun", "claude", "agy", "opencode"})
SENDER_MARKERS = (
    "oc_steer.py", "oc_ask.py", "oc_desk.py", "oc_strands.py", "oc_inbox_agent.py", "oc_doorbell.py",
    "oc_switchboard.py", "oc_card.py", "oc_archive_schedule.py", "oc_optimizer.py", "oc_allocator_loop.py",
    "allocator_actuation.py", "oc_seat.py", "oc_launch.py", "oc_engine.py", "oc_meter_check.py",
    "oc_memory_cap.py", "oc_history.py", "oc_claude_accounts.py", "oc.sh", "desk-wakes/", "desk-wakes\\",
)
SEND_DRIVER_UNITS = frozenset({
    "oc-desk-sweep.service", "oc-strands.service", "oc-optimizer.service", "oc-archive-daily.service",
    "oc-engine-check.service", "oc-engine-daily.service",
})
SEND_DRIVER_PREFIXES = ("oc-desk-deliver-", "oc-desk-offer-", "desk-wake-")
# The six Engine timers that drive sends: an active one is a live sender even before its service starts.
SEND_DRIVER_TIMERS = frozenset({
    "oc-desk-sweep.timer", "oc-strands.timer", "oc-optimizer.timer", "oc-archive-daily.timer",
    "oc-engine-check.timer", "oc-engine-daily.timer",
})
REQUIRED_RUNTIMES = ("claude", "opencode", "antigravity")
REQUIRED_MAIL_SERVICES = ("oc-mail-claude.service", "oc-mail-opencode.service", "oc-mail-antigravity.service")
SYSTEMD_UNIT_DIR = Path("/etc/systemd/system")
_TZ_OFFSET_HOURS = {"UTC": 0, "GMT": 0, "EST": -5, "EDT": -4, "CST": -6, "CDT": -5,
                    "MST": -7, "MDT": -6, "PST": -8, "PDT": -7}
_TIMER_UNIT_RE = re.compile(
    "(" + "|".join([r"desk-wake-\S+\.timer", *[re.escape(name) for name in sorted(SEND_DRIVER_TIMERS)]]) + ")")
# The ruled message kinds whose wake_landed must stay zero (msg_messages' own CHECK).
WAKE_LANDED_ZERO_KINDS = frozenset({"ruling", "answer", "notice"})

# This one-time WSL cutover's private witness table: identities a first/secondary field cannot prove by reading.
# W1 is the WSL user manager, W2 its (sd-pam) helper, W3 a root/kernel OS daemon, W3b the four byte-exact Ubuntu
# /system.slice OS daemons, W4 the host user's own WSL login wrapper, and W5 the exact root oc-tripwire watch that
# must survive the cutover. Nothing here is a generic exemption: every pair, path and cgroup is byte-exact, no
# descendant ever inherits a parent's witness, user-0.slice root shells never match, and no interpreter is ever set
# aside except the exact oc-tripwire tuple.
_ONE_TIME_W2_WITNESS_ONLY = (
    {"rule": "w1_wsl_user_systemd", "comm": "systemd", "ppid": 1,
     "argv": ("/usr/lib/systemd/systemd", "--user")},
    {"rule": "w2_wsl_sd_pam", "comm": "(sd-pam)", "parent_rule": "w1_wsl_user_systemd"},
    {"rule": "w3_root_or_kernel_daemon", "kernel_ppid": (0, 2)},
    # W3b: the Ubuntu /system.slice OS daemons whose secondary /proc fields return EACCES to the host uid. Only
    # these four (comm, argv[0]) pairs, only system-UID daemons (0 < uid < 1000), only a /system.slice/<svc>.service
    # cgroup, never an interpreter and never any Engine Room runtime tree.
    {"rule": "w3b_ubuntu_system_slice_daemon", "ppid": 1, "uid_below": 1000,
     "cgroup": r"^/system\.slice/[A-Za-z0-9:_.@-]+\.service$",
     "outside_cgroups": ("user.slice", "oc-", "wsl-backup-", "opencode", "claude", "agy"),
     "pairs": (("systemd-resolve", "/usr/lib/systemd/systemd-resolved"),
               ("systemd-timesyn", "/usr/lib/systemd/systemd-timesyncd"),
               ("dbus-daemon", "@dbus-daemon"),
               ("dbus-daemon", "/usr/bin/dbus-daemon"),
               ("rsyslogd", "/usr/sbin/rsyslogd"))},
    # W4: the WSL2 login wrapper of the host user's own session (uid 0, ppid 2, byte-exact argv) in that user's
    # session scope. A root shell in user-0.slice never matches, and no child of the wrapper inherits its witness.
    {"rule": "w4_wsl_user_login_wrapper", "uid": 0, "ppid": 2, "comm": "login",
     "argv": ("/bin/login", "-f"),
     "cgroup": r"^/user\.slice/user-(\d+)\.slice/session-[^/]+\.scope$"},
    # W5: the root oc-tripwire watch that stays running through the cutover (Choice A). One exact interpreter
    # tuple, one script path under a 40-hex commits directory, and its own "watch" argument; never a descendant,
    # never a generic python3 and never any other oc-* unit.
    {"rule": "w5_oc_tripwire_watch", "uid": 0, "ppid": 1,
     "cgroup": "/system.slice/oc-tripwire.service",
     "argv_prefix": ("/usr/bin/python3", "-I"),
     "script": r"^/usr/local/lib/oc-tripwire/commits/[0-9a-f]{40}/oc_tripwire\.py$",
     "contains": "watch"},
)

_MESSAGE_COLUMNS = (
    "key", "kind", "sender", "sender_session", "stamp", "authority", "sender_actor", "sender_class",
    "author_kind", "policy_kinds", "delegation_ap", "resume_grant", "follow_up_ap", "disposition",
    "recipient", "program", "when", "not_before", "body", "body_sha", "reply_to", "repeats", "about",
    "about_rev", "wake_landed", "no_redirect", "intended_session", "intended_leg", "state", "version",
    "created_at", "due_at", "delivered_at", "settled_at", "delivered_to", "native_message_id",
    "consumed_state", "answered_by", "answered_at", "why", "legacy",
)
_MESSAGE_DEFAULTS = {
    "sender_session": None, "stamp": None, "policy_kinds": "[]", "delegation_ap": None,
    "resume_grant": "none", "follow_up_ap": None, "disposition": None, "not_before": None,
    "reply_to": None, "repeats": None, "about": None, "about_rev": None, "wake_landed": 0,
    "no_redirect": 0, "intended_session": None, "intended_leg": None, "version": 1,
    "delivered_at": None, "settled_at": None, "delivered_to": None, "native_message_id": None,
    "consumed_state": None, "answered_by": None, "answered_at": None, "why": None, "legacy": 0,
}


@dataclass(frozen=True)
class CensusReport:
    """One read-only cutover census: every list of doubt and the deterministic hash of them."""

    ok: bool
    captured_at: float
    census_sha256: str
    blockers: list[dict]
    proc_blocking: list[dict]
    proc_unknown: list[dict]
    proc_witnessed_set_aside: list[dict]
    units_blocking: list[str]
    timers_armed: list[dict]
    callers_untransitioned: list[dict]
    residents: dict[str, dict]
    engine_once_blocking: list[dict]
    fd_reads_performed: int = 0


@dataclass(frozen=True)
class MailCutoverSummary:
    """One dry-run, already-live or applied cutover import: cohort counts, what was dropped and retired."""

    cutover_run_id: str
    dry_run: bool
    already_live: bool
    phase: str
    flipped_at: float | None
    census_sha256: str
    cohorts: dict[str, dict]
    tables_dropped: list[str]
    timers_to_disable: list[str]
    timers_disabled: list[str]
    files_retired: list[str]
    warnings: list[str]


# ---------------------------------------------------------------------------- deterministic hashing

def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _deterministic_sha(payload: Mapping[str, Any]) -> str:
    return _sha256_text(json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str))


def _iso_utc(moment: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(moment)))


# ---------------------------------------------------------------------------- process reading

def _read_proc_entry(pid_dir: Path, pid: int) -> dict:
    """Read one process directory's identity; never touches a descriptor table."""
    record: dict[str, Any] = {"pid": pid, "unreadable_fields": [], "primary_unreadable": []}
    try:
        record["uid"] = int(os.lstat(pid_dir).st_uid)
    except FileNotFoundError:
        return {}
    except OSError:
        record["uid"] = None
        record["primary_unreadable"].append("lstat")

    try:
        stat_text = (pid_dir / "stat").read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return {}
    except OSError:
        stat_text = None
        record["primary_unreadable"].append("stat")
    if stat_text is not None:
        try:
            open_at, close_at = stat_text.find("("), stat_text.rfind(")")
            if open_at < 0 or close_at <= open_at:
                raise ValueError("no comm field")
            record["stat_comm"] = stat_text[open_at + 1:close_at]
            tail = stat_text[close_at + 2:].split()
            record["state"] = tail[0]
            record["ppid"] = int(tail[1])
            record["threads"] = int(tail[17])
            record["start_ticks"] = int(tail[19])
        except (IndexError, ValueError):
            record["primary_unreadable"].append("stat")

    try:
        record["comm"] = (pid_dir / "comm").read_text(encoding="utf-8", errors="replace").strip()
    except FileNotFoundError:
        return {}
    except OSError:
        record["primary_unreadable"].append("comm")

    raw_cmdline = b""
    try:
        raw_cmdline = (pid_dir / "cmdline").read_bytes()
        record["raw_cmdline"] = raw_cmdline
        record["argv"] = [part.decode("utf-8", "replace") for part in raw_cmdline.split(b"\x00") if part]
    except FileNotFoundError:
        return {}
    except OSError:
        record["primary_unreadable"].append("cmdline")

    try:
        cgroup_text = (pid_dir / "cgroup").read_text(encoding="utf-8", errors="replace")
        lines = [line for line in cgroup_text.splitlines() if line.strip()]
        record["cgroup"] = lines[0].split(":", 2)[-1] if lines else ""
    except FileNotFoundError:
        return {}
    except OSError:
        record["primary_unreadable"].append("cgroup")

    if record["primary_unreadable"]:
        return record

    for name in ("environ", "maps"):
        try:
            value = (pid_dir / name).read_bytes()
            if name == "maps":
                record["maps"] = value.decode("utf-8", "replace")
            else:
                record["environ"] = value
        except FileNotFoundError:
            continue
        except OSError:
            record["unreadable_fields"].append(name)
    for name in ("exe", "cwd"):
        try:
            record[name] = os.readlink(pid_dir / name)
        except FileNotFoundError:
            continue
        except OSError:
            record["unreadable_fields"].append(name)
    return record


def _sender_match(record: Mapping[str, Any]) -> bool:
    pieces: list[str] = [str(value) for value in (record.get("argv") or ())]
    pieces.append(str(record.get("comm") or ""))
    pieces.append(str(record.get("exe") or ""))
    pieces.append(str(record.get("maps") or ""))
    joined = "\n".join(pieces)
    return any(marker in joined for marker in SENDER_MARKERS)


def _outside_cgroup(cgroup: str | None, markers: Sequence[str]) -> bool:
    text = str(cgroup or "")
    return not any(marker in text for marker in markers)


def _witness_row(record: Mapping[str, Any], rule: str) -> dict:
    return {
        "pid": record["pid"],
        "start_ticks": record["start_ticks"],
        "uid": record["uid"],
        "ppid": record["ppid"],
        "comm": record["comm"],
        "cmdline": list(record.get("argv") or ()),
        "cgroup": record.get("cgroup") or "",
        "unreadable_fields": sorted(record.get("unreadable_fields") or ()),
        "witness_rule": rule,
    }


def _match_w1(record: Mapping[str, Any], host_uid: int) -> bool:
    return (record.get("uid") == host_uid and record.get("comm") == "systemd"
            and record.get("ppid") == 1
            and list(record.get("argv") or ()) == ["/usr/lib/systemd/systemd", "--user"]
            and _outside_cgroup(record.get("cgroup"), ("oc-", "wsl-backup-")))


def _match_w2(record: Mapping[str, Any], host_uid: int, verified_w1: set[int]) -> bool:
    return (record.get("uid") == host_uid and record.get("comm") == "(sd-pam)"
            and record.get("ppid") in verified_w1
            and _outside_cgroup(record.get("cgroup"), ("oc-", "wsl-backup-")))


def _match_w3(record: Mapping[str, Any]) -> bool:
    kernel_thread = record.get("raw_cmdline") == b"" and record.get("ppid") in (0, 2)
    if not (record.get("uid") == 0 or kernel_thread):
        return False
    if not _outside_cgroup(record.get("cgroup"),
                           ("user.slice", "oc-", "wsl-backup-", "opencode", "claude", "agy")):
        return False
    return Path(str(record.get("comm") or "")).name not in INTERPRETERS


def _witness_rule(name: str) -> Mapping[str, Any]:
    """One entry of the private one-time table; a name it does not carry is a programming error, never a witness."""
    for entry in _ONE_TIME_W2_WITNESS_ONLY:
        if entry.get("rule") == name:
            return entry
    raise KeyError(f"not a private W2-C witness rule: {name!r}")


def _match_w3b(record: Mapping[str, Any]) -> bool:
    """One byte-exact Ubuntu ``/system.slice`` OS daemon: system UID, ppid 1, an exact (comm, argv[0]) pair."""
    rule = _witness_rule("w3b_ubuntu_system_slice_daemon")
    uid = record.get("uid")
    if not (isinstance(uid, int) and 0 < uid < int(rule["uid_below"])):
        return False
    if record.get("ppid") != rule["ppid"]:
        return False
    cgroup = str(record.get("cgroup") or "")
    if re.match(rule["cgroup"], cgroup) is None or not _outside_cgroup(cgroup, rule["outside_cgroups"]):
        return False
    comm = Path(str(record.get("comm") or "")).name
    if comm in INTERPRETERS:
        return False
    argv = list(record.get("argv") or ())
    return bool(argv) and (comm, str(argv[0])) in rule["pairs"]


def _match_w4(record: Mapping[str, Any], host_uid: int) -> bool:
    """The host user's own WSL login wrapper: uid 0, ppid 2, byte-exact argv, and that user's session scope only."""
    rule = _witness_rule("w4_wsl_user_login_wrapper")
    if record.get("uid") != rule["uid"] or record.get("ppid") != rule["ppid"]:
        return False
    if str(record.get("comm") or "") != rule["comm"]:
        return False
    if list(record.get("argv") or ()) != list(rule["argv"]):
        return False
    match = re.match(rule["cgroup"], str(record.get("cgroup") or ""))
    return match is not None and int(match.group(1)) == int(host_uid)


def _match_w5(record: Mapping[str, Any]) -> bool:
    """The exact root ``oc-tripwire.service`` watch tuple: uid 0, ppid 1, its unit cgroup, its own script, watch."""
    rule = _witness_rule("w5_oc_tripwire_watch")
    if record.get("uid") != rule["uid"] or record.get("ppid") != rule["ppid"]:
        return False
    if str(record.get("cgroup") or "") != rule["cgroup"]:
        return False
    argv = [str(token) for token in record.get("argv") or ()]
    prefix = [str(token) for token in rule["argv_prefix"]]
    if len(argv) < len(prefix) + 1 or argv[:len(prefix)] != prefix:
        return False
    if re.fullmatch(rule["script"], argv[len(prefix)]) is None:
        return False
    return rule["contains"] in argv


def _scan_processes(proc_root: Path, host_uid: int, *, target_commit: str | None = None,
                    residents: Mapping[str, Any] | None = None,
                    resident_blockers: Sequence[Mapping[str, Any]] = ()) -> tuple[list[dict], list[dict], list[dict]]:
    """Walk the numeric entries once; blocking, unreachable and privately witnessed processes.

    One attested replacement keeper (``oc-engine.service`` resident at or beyond ``target_commit``) is not a blocker;
    every other sender, including an older or non-resident ``oc_engine.py``, still is."""
    blocking: list[dict] = []
    unknown: list[dict] = []
    witnessed: list[dict] = []
    try:
        names = os.listdir(proc_root)
    except OSError as error:
        return [], [{"pid": None, "unreadable_fields": [], "reason": "process_root_unreadable",
                     "error": f"{type(error).__name__}: {error}"}], []
    self_pid = os.getpid()
    witness_candidates: list[dict] = []
    for name in sorted(names):
        if not name.isdigit():
            continue
        pid = int(name)
        if pid == self_pid:
            continue
        record = _read_proc_entry(proc_root / name, pid)
        if not record:
            continue
        if record.get("state") in DEAD_STATES and record.get("threads") == 1:
            continue
        if _sender_match(record):
            attested = _is_attested_replacement_keeper(
                record, target_commit=target_commit, residents=residents or {},
                resident_blockers=resident_blockers)
            if not attested:
                blocking.append({
                    "pid": pid,
                    "comm": record.get("comm"),
                    "cmdline": list(record.get("argv") or ()),
                    "exe": record.get("exe"),
                    "reason": "sender_capable",
                })
                continue
        if record["primary_unreadable"]:
            unknown.append({"pid": pid, "unreadable_fields": sorted(record["primary_unreadable"]),
                            "reason": "unreadable_primary"})
            continue
        if record["unreadable_fields"]:
            witness_candidates.append(record)
    verified_w1: set[int] = set()
    remaining: list[dict] = []
    for record in witness_candidates:
        if _match_w1(record, host_uid):
            witnessed.append(_witness_row(record, "w1_wsl_user_systemd"))
            verified_w1.add(int(record["pid"]))
        else:
            remaining.append(record)
    for record in remaining:
        if _match_w2(record, host_uid, verified_w1):
            witnessed.append(_witness_row(record, "w2_wsl_sd_pam"))
        elif _match_w3(record):
            witnessed.append(_witness_row(record, "w3_root_or_kernel_daemon"))
        elif _match_w3b(record):
            witnessed.append(_witness_row(record, "w3b_ubuntu_system_slice_daemon"))
        elif _match_w4(record, host_uid):
            witnessed.append(_witness_row(record, "w4_wsl_user_login_wrapper"))
        elif _match_w5(record):
            witnessed.append(_witness_row(record, "w5_oc_tripwire_watch"))
        else:
            unknown.append({"pid": record["pid"], "unreadable_fields": sorted(record["unreadable_fields"]),
                            "reason": "unreadable_secondary"})
    return blocking, unknown, witnessed


# ---------------------------------------------------------------------------- systemd units and timers

def _parse_unit_lines(text: str) -> list[dict]:
    units: list[dict] = []
    for line in text.splitlines():
        parts = line.split(None, 4)
        if len(parts) < 4 or not parts[0].endswith((".service", ".timer", ".socket", ".path", ".target")):
            continue
        units.append({"unit": parts[0], "load": parts[1], "active": parts[2], "sub": parts[3],
                      "description": parts[4] if len(parts) > 4 else ""})
    return units


def _parse_on_calendar(value: Any) -> float | None:
    """One ``OnCalendar``/``NextElapseUSecRealtime`` value as an epoch second, or None when it is not a deadline."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) and number > 0 else None
    text_value = str(value).strip()
    if not text_value or text_value.lower() in ("n/a", "-", "none"):
        return None
    if text_value.startswith("@") or re.fullmatch(r"\d+(?:\.\d+)?", text_value):
        try:
            number = float(text_value.lstrip("@"))
        except ValueError:
            return None
        return number if math.isfinite(number) and number > 0 else None
    parts = text_value.split()
    if len(parts) > 1 and parts[0].rstrip(",").lower() in ("mon", "tue", "wed", "thu", "fri", "sat", "sun"):
        parts = parts[1:]
    text_value = " ".join(parts)
    if re.match(r"^\d{4}-\d{2}-\d{2}T", text_value):
        text_value = text_value.replace("T", " ", 1)
    offset_hours = 0.0
    if text_value.endswith("Z"):
        text_value = text_value[:-1].strip()
    else:
        explicit = re.search(r"([+-])(\d{2}):?(\d{2})$", text_value)
        if explicit is not None:
            sign = 1.0 if explicit.group(1) == "+" else -1.0
            offset_hours = sign * (int(explicit.group(2)) + int(explicit.group(3)) / 60.0)
            text_value = text_value[:explicit.start()].strip()
    named = re.search(r"\b(UTC|GMT|EST|EDT|CST|CDT|MST|MDT|PST|PDT)\b", text_value)
    if named is not None:
        offset_hours = float(_TZ_OFFSET_HOURS[named.group(1)])
        text_value = (text_value[:named.start()] + text_value[named.end():]).strip()
    match = re.match(r"^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})(?::(\d{2}))?$", text_value)
    if match is None:
        return None
    try:
        moment = datetime(*(int(part) for part in match.group(1, 2, 3, 4, 5)),
                          int(match.group(6) or 0), tzinfo=timezone.utc)
    except ValueError:
        return None
    return float(moment.timestamp()) - offset_hours * 3600.0


_TIMER_WEEKDAYS = frozenset({"Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"})
_TIMER_DATE_TOKEN = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TIMER_TIME_TOKEN = re.compile(r"^\d{2}:\d{2}:\d{2}(?:\.\d+)?$")
_TIMER_ZONE_TOKEN = re.compile(r"^(?:[A-Z]{2,6}|[+-]\d{2}:?\d{2})$")
_TIMER_DURATION_TOKEN = re.compile(r"^\d+(?:\.\d+)?[A-Za-zµ]+$")
_TIMER_CALENDAR_NEXT_RE = re.compile(r"next_elapse=([^;}]+)")


def _timer_stamp(tokens: Sequence[str], start: int) -> tuple[str | None, int]:
    """One ``NEXT``/``LAST``-style timestamp at ``start`` (weekday, date, time and zone), or ``(None, start)``."""
    if (start + 2 < len(tokens) and tokens[start] in _TIMER_WEEKDAYS
            and _TIMER_DATE_TOKEN.match(tokens[start + 1]) and _TIMER_TIME_TOKEN.match(tokens[start + 2])):
        end = start + 3
        if end < len(tokens) and _TIMER_ZONE_TOKEN.match(tokens[end]):
            end += 1
        return " ".join(tokens[start:end]), end
    return None, start


def _timer_columns(before: str) -> tuple[str, str, str, str]:
    """The ``NEXT``, ``LEFT``, ``LAST`` and ``PASSED`` columns of one ``list-timers`` row.

    The columns are read as real timestamp and duration tokens, so both the column-padded output and the single-space
    form parse exactly and no ``LEFT``/``LAST``/``PASSED`` text can ever be fused into ``NEXT``."""
    tokens = before.split()
    if not tokens:
        return "", "", "", ""

    def field_at(position: int, *, duration: bool) -> tuple[str, int]:
        stamp, following = _timer_stamp(tokens, position)
        if stamp is not None:
            return stamp, following
        if position >= len(tokens):
            return "", position
        if duration:
            end = position
            while end < len(tokens) and _TIMER_DURATION_TOKEN.match(tokens[end]):
                end += 1
            if end > position:
                return " ".join(tokens[position:end]), end
        return tokens[position], position + 1

    next_text, index = field_at(0, duration=False)
    left_text, index = field_at(index, duration=True)
    last_text, index = field_at(index, duration=False)
    return next_text, left_text, last_text, " ".join(tokens[index:])


def _parse_timer_lines(text: str) -> list[dict]:
    """One row per desk wake or Engine send-driver timer, with the real ``NEXT``/``LAST`` deadlines list-timers prints."""
    timers: list[dict] = []
    for line in text.splitlines():
        match = _TIMER_UNIT_RE.search(line)
        if match is None:
            continue
        next_text, _left_text, last_text, _passed_text = _timer_columns(line[:match.start()])
        scheduled = bool(next_text) and "n/a" not in next_text.lower() and next_text != "-"
        timers.append({"unit": match.group(1), "active": "active" if scheduled else "inactive", "sub": "",
                       "next_elapse": _parse_on_calendar(next_text) if scheduled else None,
                       "on_calendar": next_text if scheduled else None,
                       "last_elapse": _parse_on_calendar(last_text)})
    return timers


def _on_calendar_from_unit(unit_path: Path) -> str | None:
    """The literal ``OnCalendar=`` value of one unit file, or None when the file has none."""
    try:
        text_value = Path(unit_path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for line in text_value.splitlines():
        if line.strip().startswith("OnCalendar="):
            return line.split("=", 1)[1].strip() or None
    return None


def _unix_seconds(value: Any) -> float | None:
    """One ``systemctl show`` timestamp as an epoch second.

    Accepts a numeric epoch or microsecond count, an ``@<epoch>`` value, and the systemd 255 human-date strings
    (``Fri 2026-12-11 04:30:00 EST``) that ``--timestamp=unix`` still emits for real-time properties."""
    raw = str(value or "").strip()
    if not raw:
        return None
    numeric = raw.lstrip("@")
    if numeric and numeric.replace(".", "", 1).isdigit():
        number = float(numeric)
        if not math.isfinite(number) or number <= 0:
            return None
        return number / 1_000_000.0 if number > 1e12 else number
    return _parse_on_calendar(raw)


def _user_scope_env() -> dict:
    """The environment a user unit's reading needs: ``systemctl --user`` finds its manager at XDG_RUNTIME_DIR."""
    return {**os.environ, "XDG_RUNTIME_DIR": os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"}


def _user_unit_paths(user_unit_dir: Path | None) -> Path:
    return Path(user_unit_dir) if user_unit_dir is not None else (Path.home() / ".config/systemd/user")


def _merge_user_wake_units(timers: Sequence[Mapping[str, Any]], user_unit_dir: Path | None, env: dict) -> list[dict]:
    """Add every desk-wake unit file the user manager can see, and merge in its real state, enabled flag and deadline."""
    merged = {str(timer.get("unit") or ""): dict(timer) for timer in timers}
    directory = _user_unit_paths(user_unit_dir)
    try:
        names = sorted(path.name for path in directory.glob("desk-wake-*.timer") if path.is_file())
    except OSError:
        names = []
    for name in names:
        unit_path = directory / name
        record = merged.setdefault(name, {"unit": name, "active": "inactive", "sub": "", "next_elapse": None,
                                          "on_calendar": None, "last_elapse": None})
        record["unit_file"] = str(unit_path)
        if record.get("on_calendar") is None:
            record["on_calendar"] = _on_calendar_from_unit(unit_path)
        try:
            done = subprocess.run(
                ["systemctl", "--user", "show", name, "--timestamp=unix", "--property="
                 "NextElapseUSecRealtime,LastTriggerUSec,UnitFileState,ActiveState,SubState,TimersCalendar"],
                capture_output=True, text=True, timeout=20, env=env)
        except (OSError, subprocess.SubprocessError):
            continue
        if done.returncode != 0:
            continue
        seen = dict(line.split("=", 1) for line in done.stdout.splitlines() if "=" in line)
        record["enabled"] = seen.get("UnitFileState") == "enabled"
        record["active"] = seen.get("ActiveState") or record.get("active")
        record["sub"] = seen.get("SubState") or record.get("sub")
        next_elapse = _unix_seconds(seen.get("NextElapseUSecRealtime"))
        if next_elapse is None:
            # systemd 255 leaves NextElapseUSecRealtime empty on some real-time timers and still reports the next
            # elapse in TimersCalendar; its value is an @epoch or a human date, never a guess.
            calendar = _TIMER_CALENDAR_NEXT_RE.search(str(seen.get("TimersCalendar") or ""))
            if calendar is not None:
                next_elapse = _unix_seconds(calendar.group(1))
        last_elapse = _unix_seconds(seen.get("LastTriggerUSec"))
        if next_elapse is not None:
            record["next_elapse"] = next_elapse
        if last_elapse is not None:
            record["last_elapse"] = last_elapse
    return list(merged.values())


def _default_unit_reader(scope: str = "system", *, user_unit_dir: Path | None = None) -> dict:
    """Read one systemd scope's units and timers; any failure is an honest ``ok: False``."""
    user = scope in ("user", "--user")
    flag = ["--user"] if user else []
    env = _user_scope_env() if user else None
    try:
        units = subprocess.run(["systemctl", *flag, "list-units", "--all", "--no-legend", "--plain"],
                               capture_output=True, text=True, timeout=20, env=env)
        timers = subprocess.run(["systemctl", *flag, "list-timers", "--all", "--no-legend", "--plain"],
                                capture_output=True, text=True, timeout=20, env=env)
    except (OSError, subprocess.SubprocessError) as error:
        return {"ok": False, "units": [], "timers": [], "error": f"{type(error).__name__}: {error}"}
    if units.returncode != 0 or timers.returncode != 0:
        detail = (units.stderr or timers.stderr or "").strip()[:300]
        return {"ok": False, "units": [], "timers": [], "error": detail or "systemctl failed"}
    parsed_timers = _parse_timer_lines(timers.stdout)
    if user:
        parsed_timers = _merge_user_wake_units(parsed_timers, user_unit_dir, env)
    return {"ok": True, "units": _parse_unit_lines(units.stdout), "timers": parsed_timers}


def _is_send_driver(unit: str) -> bool:
    return unit in SEND_DRIVER_UNITS or any(unit.startswith(prefix) for prefix in SEND_DRIVER_PREFIXES)


def _is_armed_wake_timer(timer: Mapping[str, Any]) -> bool:
    """Whether one timer is a still-armed desk wake.

    An elapsed one-shot is never armed, even while ``ActiveState`` says ``active`` and its unit file still carries
    an ``OnCalendar=``; neither is a timer that already fired without a next elapse. A waiting timer with a real
    upcoming deadline is armed, and so is a paused-but-enabled one-shot that has never fired."""
    unit = str(timer.get("unit") or "")
    if not (unit.startswith("desk-wake-") and unit.endswith(".timer")):
        return False
    if str(timer.get("sub") or "").strip().lower() == "elapsed":
        return False
    next_elapse = timer.get("next_elapse")
    last_elapse = timer.get("last_elapse")
    fired = last_elapse is not None and str(last_elapse).strip().lower() not in ("", "0", "0.0", "n/a", "-")
    if fired and next_elapse is None:
        return False
    active = str(timer.get("active") or "")
    if active in ("active", "waiting") and next_elapse is not None:
        return True
    return active == "inactive" and timer.get("enabled") is True and not fired


def _scan_units(unit_reader) -> tuple[list[str], list[dict], list[dict]]:
    blocking: list[str] = []
    timers_armed: list[dict] = []
    blockers: list[dict] = []
    for scope in ("system", "user"):
        try:
            observation = unit_reader(scope)
        except Exception as error:  # noqa: BLE001 — an unread unit list is never an empty one
            blockers.append({"kind": "systemd_unreadable", "scope": scope,
                             "error": f"{type(error).__name__}: {error}"})
            continue
        if not isinstance(observation, Mapping) or observation.get("ok") is not True:
            blockers.append({"kind": "systemd_unreadable", "scope": scope})
            continue
        for unit in observation.get("units") or []:
            if not isinstance(unit, Mapping):
                continue
            name = str(unit.get("unit") or "")
            if not name or (name.startswith("desk-wake-") and name.endswith(".timer")):
                continue
            if (str(unit.get("active") or "") in ("active", "activating", "reloading")
                    and (_is_send_driver(name) or name in SEND_DRIVER_TIMERS)
                    and unit.get("paused") is not True and name not in blocking):
                blocking.append(name)
        for timer in observation.get("timers") or []:
            if not isinstance(timer, Mapping):
                continue
            name = str(timer.get("unit") or "")
            if (name in SEND_DRIVER_TIMERS
                    and str(timer.get("active") or "") in ("active", "activating", "reloading", "waiting")
                    and timer.get("paused") is not True):
                if name not in blocking:
                    blocking.append(name)
            elif _is_armed_wake_timer(timer):
                timers_armed.append(dict(timer))
    return blocking, timers_armed, blockers


def _armed_wake_timers(unit_reader) -> list[dict]:
    try:
        observation = unit_reader("user")
    except Exception:  # noqa: BLE001 — an unread list disables nothing
        return []
    if not isinstance(observation, Mapping) or observation.get("ok") is not True:
        return []
    return [dict(timer) for timer in observation.get("timers") or []
            if isinstance(timer, Mapping) and _is_armed_wake_timer(timer)]


def _default_disable_timer(unit: str) -> None:
    done = subprocess.run(["systemctl", "--user", "disable", "--now", str(unit)],
                          capture_output=True, text=True, timeout=30)
    if done.returncode != 0:
        raise RuntimeError(f"systemctl --user disable --now {unit} failed: "
                           f"{(done.stderr or done.stdout).strip()[:300]}")


# ---------------------------------------------------------------------------- callers and residents

def _canonical_launcher() -> str:
    import published_source
    return str(published_source.stable_entry("scripts/oc.sh",
                                             origin=Path(__file__).resolve().parents[2] / "oc_room.py"))


def _page_room_query(fetch_fn, query_name: str) -> tuple[list[dict], list[dict]]:
    """Every page of one Program Core query, plus a blocker for each doubt the pages themselves report."""
    items: list[dict] = []
    blockers: list[dict] = []
    cursor = None
    seen: set[str] = set()
    while True:
        page = fetch_fn(limit=1000, cursor=cursor)
        if not isinstance(page, Mapping) or page.get("ok") is not True or page.get("error"):
            blockers.append({"kind": "program_core_unreadable", "query": query_name,
                             "error": page.get("error") if isinstance(page, Mapping) else "malformed page"})
            break
        coverage = page.get("coverage")
        if isinstance(coverage, Mapping):
            for source, raw_state in coverage.items():
                state = raw_state.get("state") if isinstance(raw_state, Mapping) else raw_state
                if (source in ("store", "index", "claude", "opencode", "antigravity") and state != "ok") or (
                        str(state) in ("silent", "absent", "error", "restore_pending", "restore_marker_corrupt")):
                    blockers.append({"kind": "program_core_unreadable", "query": query_name,
                                     "source": str(source), "state": str(state)})
        items.extend(item for item in (page.get("items") or []) if isinstance(item, Mapping))
        if not page.get("has_more"):
            break
        nxt = page.get("next_cursor")
        if not nxt or str(nxt) in seen:
            blockers.append({"kind": "program_core_unreadable", "query": query_name,
                             "error": "pagination cursor stalled"})
            break
        seen.add(str(nxt))
        cursor = nxt
    return items, blockers


def _row_archived(card: Mapping[str, Any], row: Mapping[str, Any]) -> bool:
    """Whether one feed row is archived: its own flag, an inner card wrapper's, or the real ``card/1``'s marker."""
    card1 = card.get("card1")
    return bool(row.get("archived") or card.get("archived")
                or (isinstance(card1, Mapping) and card1.get("archived")))


def _inventory_session_state(card: Mapping[str, Any], row: Mapping[str, Any]) -> str | None:
    """One feed row's canonical lifecycle: ``engine.meta.rules.session_state`` over its real ``card/1``.

    Real ``HostClaude``/``HostAntigravity`` ``changes`` rows carry their card/1 under the row's own ``card1`` key and
    that card has no ``lifecycle`` key; the canonical truth table reads it exactly. A synthetic row that carries no
    usable card keeps its own explicit ``state``/``lifecycle.state`` fallback. None means no lifecycle claim."""
    card1 = card.get("card1")
    archived = _row_archived(card, row)
    if isinstance(card1, Mapping):
        from ..meta.rules import session_state

        canonical, _reason = session_state(dict(card1), archived=archived)
        if canonical is not None:
            return str(canonical)
        lifecycle = card1.get("lifecycle")
        if isinstance(lifecycle, Mapping) and lifecycle.get("state") == "ended":
            return "ended"
    if row.get("state") == "ended":
        return "ended"
    return None


def _default_runtime_inventories(store) -> dict[str, dict]:
    """The three native runtime inventories from the established read-only adapters; a failure is ``ok: False``.

    Each row's lifecycle comes from the canonical ``engine.meta.rules.session_state`` truth table over its real
    ``card/1``: ``ended`` (including an unarchived ``launch_failed`` Claude row) and archived rows are excluded from
    both lists, ``closed`` stays resumable and ``open`` stays live."""
    from ..meta.feeds import FeedUnsupported, HostAntigravity, HostClaude, ServerOpenCode

    def failure(error: Exception) -> dict:
        return {"ok": False, "live": [], "resumable": [], "error": f"{type(error).__name__}: {error}"}

    inventories: dict[str, dict] = {}
    try:
        feed = HostClaude()
        live: dict[str, dict] = {}
        resumable: dict[str, dict] = {}
        since, seen_versions = 0, set()
        while True:
            page = feed.changes(since, 200)
            if not isinstance(page, Mapping):
                raise ValueError("malformed Claude changes page")
            for row in page.get("rows") or []:
                if not isinstance(row, Mapping):
                    continue
                card = row.get("card") if isinstance(row.get("card"), Mapping) else row
                sid = row.get("execution_id") or row.get("id") or card.get("id")
                if not (isinstance(sid, str) and sid):
                    continue
                state = _inventory_session_state(card, row)
                if _row_archived(card, row) or state == "ended":
                    continue
                entry = {"session": sid, "id": sid}
                generation = row.get("generation") if row.get("generation") is not None else card.get("generation")
                input_id = row.get("last_input_uuid") or card.get("last_input_uuid")
                if generation is not None:
                    entry["generation"] = generation
                if input_id is not None:
                    entry["input_id"] = input_id
                if state == "closed":
                    resumable.setdefault(sid, entry)
                elif (state in ("open", "starting") or row.get("resident") == 1
                      or row.get("owner") != "gone"):
                    live.setdefault(sid, entry)
                else:
                    resumable.setdefault(sid, entry)
            version = page.get("version", page.get("since"))
            if not page.get("has_more"):
                break
            if version is None or version in seen_versions:
                raise ValueError("a Claude changes page reports more rows but no advancing version")
            seen_versions.add(version)
            since = int(version)
        inventories["claude"] = {"ok": True, "live": list(live.values()), "resumable": list(resumable.values())}
    except Exception as error:  # noqa: BLE001 — an unread runtime inventory is never an empty one
        inventories["claude"] = failure(error)
    try:
        feed_opencode = ServerOpenCode()
        active = set(feed_opencode.active())
        live, resumable = [], []
        token, seen_tokens = None, set()
        while True:
            chunk, nxt = feed_opencode.page(token)
            for item in chunk or []:
                if not isinstance(item, Mapping):
                    continue
                sid = item.get("id")
                if not (isinstance(sid, str) and sid) or item.get("archived") or item.get("deleted"):
                    continue
                entry = {"session": sid, "id": sid, "state": "open" if sid in active else "closed"}
                (live if sid in active else resumable).append(entry)
            if not nxt or nxt in seen_tokens:
                break
            seen_tokens.add(nxt)
            token = nxt
        inventories["opencode"] = {"ok": True, "live": live, "resumable": resumable}
    except Exception as error:  # noqa: BLE001 — an unread runtime inventory is never an empty one
        inventories["opencode"] = failure(error)
    try:
        feed_antigravity = HostAntigravity()
        live, resumable = {}, {}
        since, seen_versions = 0, set()
        while True:
            page = feed_antigravity.changes(since, 200)
            if not isinstance(page, Mapping):
                raise ValueError("malformed Antigravity changes page")
            for row in page.get("rows") or []:
                if not isinstance(row, Mapping):
                    continue
                card = row.get("card") if isinstance(row.get("card"), Mapping) else row
                sid = row.get("execution_id") or row.get("id") or card.get("id")
                if not (isinstance(sid, str) and sid):
                    continue
                state = _inventory_session_state(card, row)
                if _row_archived(card, row) or state == "ended":
                    continue
                entry = {"session": sid, "id": sid}
                generation = row.get("generation") if row.get("generation") is not None else card.get("generation")
                input_id = row.get("last_input_uuid") or row.get("input_id") or card.get("last_input_uuid")
                if generation is not None:
                    entry["generation"] = generation
                if input_id is not None:
                    entry["input_id"] = input_id
                dormant = (state == "closed" or row.get("state") == "closed" or row.get("owner") == "gone")
                (resumable if dormant else live).setdefault(sid, entry)
            version = page.get("version", page.get("since"))
            if not page.get("has_more"):
                break
            if version is None or version in seen_versions:
                raise ValueError("an Antigravity changes page reports more rows but no advancing version")
            seen_versions.add(version)
            since = int(version)
        inventories["antigravity"] = {"ok": True, "live": list(live.values()),
                                      "resumable": list(resumable.values())}
    except FeedUnsupported as error:
        inventories["antigravity"] = failure(error)
    except Exception as error:  # noqa: BLE001 — an unread runtime inventory is never an empty one
        inventories["antigravity"] = failure(error)
    return inventories


def _reconcile_callers(store, *, target_commit: str | None, caller_witnesses: Mapping[str, Any] | None,
                       runtime_inventories: Mapping[str, Any] | None,
                       clock=time.time) -> tuple[list[dict], dict]:
    from ..room import Room

    blockers: list[dict] = []
    room = Room.over(store, clock=clock)
    session_items, session_blockers = _page_room_query(room.sessions, "sessions")
    program_items, program_blockers = _page_room_query(room.programs, "programs")
    blockers.extend(session_blockers)
    blockers.extend(program_blockers)
    core_sessions: set[str] = set()
    for item in session_items:
        sid = item.get("id") or item.get("session")
        if isinstance(sid, str) and sid and str(item.get("state") or "") != "ended":
            core_sessions.add(sid)
    for program in program_items:
        holder = program.get("holder") if isinstance(program.get("holder"), Mapping) else {}
        held_by = holder.get("session")
        if isinstance(held_by, str) and held_by and str(holder.get("state") or "") != "ended":
            core_sessions.add(held_by)
        for sid in program.get("active_sessions") or []:
            if isinstance(sid, str) and sid:
                core_sessions.add(sid)
        for leg in program.get("open_legs") or []:
            leg_session = leg.get("session") if isinstance(leg, Mapping) else None
            if isinstance(leg_session, str) and leg_session and str(leg.get("state") or "") != "ended":
                core_sessions.add(leg_session)
    for row in room._standing():
        sid = row.get("session") if isinstance(row, Mapping) else None
        if isinstance(sid, str) and sid and row.get("ended_at") is None:
            core_sessions.add(sid)
    inventories: Any = _default_runtime_inventories(store) if runtime_inventories is None else runtime_inventories
    if not isinstance(inventories, Mapping):
        blockers.append({"kind": "runtime_inventory_missing", "runtime": "all"})
        inventories = {}
    for runtime in REQUIRED_RUNTIMES:
        if runtime not in inventories:
            blockers.append({"kind": "runtime_inventory_missing", "runtime": runtime})
        elif not isinstance(inventories[runtime], Mapping) or inventories[runtime].get("ok") is not True:
            blockers.append({"kind": "runtime_unreadable", "runtime": runtime})
    entries: dict[str, dict] = {}
    for runtime, inventory in inventories.items():
        if str(runtime) not in REQUIRED_RUNTIMES and (
                not isinstance(inventory, Mapping) or inventory.get("ok") is not True):
            blockers.append({"kind": "runtime_unreadable", "runtime": str(runtime)})
            continue
        if not isinstance(inventory, Mapping) or inventory.get("ok") is not True:
            continue
        for kind in ("live", "resumable"):
            for entry in inventory.get(kind) or []:
                if not isinstance(entry, Mapping):
                    continue
                sid = entry.get("session") or entry.get("id")
                if isinstance(sid, str) and sid:
                    entries.setdefault(sid, {**dict(entry), "runtime": str(runtime), "inventory_kind": kind})
    caller_ids = sorted(set(entries) | core_sessions)
    canonical = _canonical_launcher()
    witnesses = caller_witnesses if isinstance(caller_witnesses, Mapping) else {}
    untransitioned: list[dict] = []
    for sid in caller_ids:
        witness = witnesses.get(sid)
        reason = _witness_problem(witness, canonical, entries.get(sid))
        if reason is not None:
            untransitioned.append({"session": sid, "reason": reason})
    return untransitioned, blockers


def _witness_problem(witness, canonical: str, entry: Mapping[str, Any] | None) -> str | None:
    if not isinstance(witness, Mapping):
        return "no caller witness"
    if witness.get("launcher") != canonical:
        return "launcher is not the canonical scripts/oc.sh"
    if witness.get("old_commands"):
        return "uncompleted old commands"
    if entry is not None:
        for field in ("generation", "input_id"):
            expected, actual = entry.get(field), witness.get(field)
            if expected is not None:
                if actual is None or (isinstance(actual, str) and not actual.strip()):
                    return f"{field} is missing from caller witness"
                if str(expected) != str(actual):
                    return f"{field} does not match the runtime inventory"
        children = entry.get("children") or []
        if children:
            quiescent = witness.get("quiescent_at", -1)
            for child in children:
                started = child.get("started_at") if isinstance(child, Mapping) else None
                if started is None or float(started) > float(quiescent if quiescent is not None else -1):
                    return "a child appeared after the quiescence witness"
            return "a child appeared after the quiescence witness"
    return None


def _is_ancestor(commit: str, loaded: str) -> bool:
    try:
        done = subprocess.run(["git", "-C", str(REPO_ROOT), "merge-base", "--is-ancestor", commit, loaded],
                              capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0


def _is_attested_replacement_keeper(record: Mapping[str, Any], *, target_commit: str | None,
                                    residents: Mapping[str, Any],
                                    resident_blockers: Sequence[Mapping[str, Any]]) -> bool:
    """Whether one sender process is the attested ``oc-engine.service`` keeper at or beyond ``target_commit``.

    It must be the ``oc_engine.py`` keeper and nothing else sender-shaped, either from a runtime-store path at or
    beyond the target commit or, when its argv carries no commit, the very process the resident record names. An older
    commit, an unattested process, or a blocked resident never qualifies."""
    if not (isinstance(target_commit, str) and target_commit.strip()):
        return False
    if "oc-engine.service" in {str(blocker.get("resident") or "") for blocker in resident_blockers}:
        return False
    resident = residents.get("oc-engine.service")
    if not isinstance(resident, Mapping):
        return False
    pieces = [str(value) for value in (record.get("argv") or ())]
    pieces.append(str(record.get("comm") or ""))
    pieces.append(str(record.get("exe") or ""))
    pieces.append(str(record.get("maps") or ""))
    joined = "\n".join(pieces)
    if "oc_engine.py" not in joined:
        return False
    for marker in SENDER_MARKERS:
        if marker in ("oc_engine.py", "oc.sh"):
            continue
        if marker in joined:
            return False
    import published_source

    cmd_commit = published_source.commit_from_cmdline(record.get("argv") or ())
    if cmd_commit:
        return str(cmd_commit) == str(target_commit) or _is_ancestor(str(target_commit), str(cmd_commit))
    res_pid = resident.get("main_pid") if resident.get("main_pid") is not None else resident.get("pid")
    try:
        if res_pid is None or int(res_pid) != int(record.get("pid", -1)):
            return False
        if (resident.get("start_ticks") is not None
                and int(resident["start_ticks"]) != int(record.get("start_ticks", -1))):
            return False
    except (TypeError, ValueError):
        return False
    return True


def _exec_start_launcher(unit_path: Path) -> str | None:
    """The launcher token of one installed unit's ``ExecStart=`` line, or None when it has no canonical launcher."""
    try:
        text_value = Path(unit_path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for line in text_value.splitlines():
        stripped = line.strip()
        if not stripped.startswith("ExecStart="):
            continue
        try:
            tokens = shlex.split(stripped.split("=", 1)[1])
        except ValueError:
            return None
        for token in tokens:
            if token.endswith("/scripts/oc.sh") or token == "scripts/oc.sh":
                return token
        return None
    return None


def _attest_residents(resident_reader, target_commit: str | None) -> tuple[dict, list[dict]]:
    try:
        residents = dict(resident_reader() or {}) if callable(resident_reader) else {}
    except Exception as error:  # noqa: BLE001 — an unread resident roster attests nothing
        return {}, [{"kind": "resident_roster_unreadable", "error": f"{type(error).__name__}: {error}"}]
    blockers: list[dict] = []
    canonical = _canonical_launcher()
    if target_commit:
        for name in ("oc-engine.service", "claude_host", "manager_app"):
            record = residents.get(name)
            if not isinstance(record, Mapping):
                blockers.append({"kind": "resident_missing", "resident": name})
                continue
            loaded = record.get("loaded_commit") or record.get("commit")
            if not loaded:
                blockers.append({"kind": "resident_unattested", "resident": name})
                continue
            if str(loaded) != str(target_commit) and not _is_ancestor(str(target_commit), str(loaded)):
                blockers.append({"kind": "resident_behind_commit", "resident": name,
                                 "loaded": str(loaded), "target": str(target_commit)})
    for name in REQUIRED_MAIL_SERVICES:
        record = residents.get(name)
        if not isinstance(record, Mapping) or record.get("installed") is not True:
            blockers.append({"kind": "mail_service_missing", "resident": name})
            continue
        launcher = record.get("launcher")
        if not (isinstance(launcher, str) and launcher.strip()) or str(launcher) != canonical:
            blockers.append({"kind": "mail_service_launcher", "resident": name, "launcher": launcher})
    return residents, blockers


def _default_resident_reader(store, *, systemd_unit_dir: Path | None = None) -> dict[str, dict]:
    """Best-effort read-only loaded-source records for the resident Python senders; absence blocks when a target is set."""
    residents: dict[str, dict] = {}
    try:
        rows = store.read("SELECT pid, steps FROM engine_heartbeat WHERE id = 1")
    except sqlite3.OperationalError:
        rows = []
    if rows:
        try:
            steps = json.loads(rows[0]["steps"] or "{}")
        except (TypeError, ValueError):
            steps = {}
        source = steps.get("source") if isinstance(steps, Mapping) else None
        commit = source.get("commit") if isinstance(source, Mapping) else None
        record: dict[str, Any] = {"loaded_commit": commit, "commit": commit, "installed": True}
        main_pid = rows[0]["pid"]
        try:
            from oc_engine import unit_state
            main_pid = unit_state("oc-engine.service").get("main_pid") or main_pid
        except Exception:  # noqa: BLE001 — an unreadable unit is absent, never guessed
            pass
        if main_pid is not None:
            record["main_pid"] = int(main_pid)
            record["pid"] = int(main_pid)
        residents["oc-engine.service"] = record
    try:
        from claude_headless.client import Client, SOCKET_PATH
        sock = Path(os.environ.get("OC_CLAUDE_HOST_SOCKET", SOCKET_PATH))
        reply = Client(sock).request("health", deadline=time.monotonic() + 5)
    except Exception:  # noqa: BLE001 — an unreadable host is absent, never guessed
        reply = None
    if isinstance(reply, Mapping):
        source = reply.get("source") if isinstance(reply.get("source"), Mapping) else {}
        commit = source.get("commit") or reply.get("commit") or reply.get("loaded_commit")
        residents["claude_host"] = {"loaded_commit": commit, "commit": commit, "installed": True}
    try:
        from urllib.request import urlopen
        with urlopen("http://127.0.0.1:9911/api/pane-quiet", timeout=5) as response:
            payload = json.load(response)
    except Exception:  # noqa: BLE001 — an unreadable App is absent, never guessed
        payload = None
    if isinstance(payload, Mapping):
        source = payload.get("companion_source") if isinstance(payload.get("companion_source"), Mapping) else {}
        commit = source.get("commit")
        residents["manager_app"] = {"loaded_commit": commit, "commit": commit, "installed": True}
    unit_dir = Path(systemd_unit_dir) if systemd_unit_dir is not None else SYSTEMD_UNIT_DIR
    for name in REQUIRED_MAIL_SERVICES:
        unit_path = unit_dir / name
        file_present = unit_path.is_file()
        installed = file_present
        if systemd_unit_dir is None:
            try:
                from oc_engine import unit_state
                installed = bool(file_present and unit_state(name).get("installed") is True)
            except Exception:  # noqa: BLE001 — an unread unit state is never an installed one
                installed = file_present
        residents[name] = {"installed": bool(installed),
                           "launcher": _exec_start_launcher(unit_path) if file_present else None,
                           "unit_path": str(unit_path)}
    return residents


# ---------------------------------------------------------------------------- the pending-intent gate

def _pending_blockers(store) -> list[dict]:
    """Every pending engine_once intent that is not a retained Switchboard non-message act."""
    from ..switchboard import actions, return_actions

    blocking: list[dict] = []
    for row in store.intents_pending():
        key = str(row.key)
        if key.startswith(actions.START_PREFIX):
            continue
        if key.startswith("sb:"):
            try:
                if return_actions.owned(store, key) is not None:
                    continue
            except Exception:  # noqa: BLE001 — an unreadable owner is not proof of an exemption
                pass
        blocking.append({"key": key, "intent_at": row.intent_at})
    return blocking


# ---------------------------------------------------------------------------- the census

# @beacon[
#   id=msg@run_cutover_census,
#   slice_labels=opc-mail,opc-data-map,
#   kind=ast,
#   comment=Read-only W2-C closed census: zero descriptor-table reads, primary process identity only (an unreadable primary field blocks), a private one-time WSL witness table (the host user's systemd manager and its sd-pam helper, root/kernel OS daemons, the four byte-exact Ubuntu /system.slice daemons, the host user's own /bin/login -f wrapper in its session scope, and the exact root oc-tripwire watch; never a descendant, a user-0.slice root shell, or any generic interpreter), both systemd scopes with an active Engine send-driver timer or service blocking, Program Core paged in full (sessions and programs, dormant closed callers included, degraded coverage or an unreadable page blocking) plus the default read-only three-runtime inventories whose rows read canonical session_state over their real card/1 and caller witnesses that must carry any generation/input_id the inventory supplies, resident loaded-source attestation including the attested replacement keeper at or beyond the target commit and every installed oc-mail unit's ExecStart launcher, and the pending non-sb engine_once gate, all bound into one deterministic sha256 so the flip names the exact snapshot it closed.,
# ]
def run_cutover_census(store, *, state_dir: Path | None = None, proc_root: Path | None = None,
                       target_commit: str | None = None, caller_witnesses: Mapping[str, Any] | None = None,
                       unit_reader=None, resident_reader=None, runtime_inventories=None,
                       clock=time.time) -> CensusReport:
    """Read-only closed census of every pre-cutover sender, unit, caller, resident and pending intent."""
    captured_at = float(clock())
    root = Path(proc_root) if proc_root is not None else DEFAULT_PROC_ROOT
    unit_reader_fn = unit_reader if unit_reader is not None else _default_unit_reader
    units_blocking, timers_armed, unit_blockers = _scan_units(unit_reader_fn)
    residents, resident_blockers = _attest_residents(
        resident_reader if resident_reader is not None else (lambda: _default_resident_reader(store)),
        target_commit)
    proc_blocking, proc_unknown, proc_witnessed = _scan_processes(
        root, os.getuid(), target_commit=target_commit, residents=residents,
        resident_blockers=resident_blockers)
    callers_untransitioned, caller_blockers = _reconcile_callers(
        store, target_commit=target_commit, caller_witnesses=caller_witnesses,
        runtime_inventories=runtime_inventories, clock=clock)
    engine_once_blocking = _pending_blockers(store)
    blockers = [*unit_blockers, *resident_blockers, *caller_blockers]
    ok = not (blockers or proc_blocking or proc_unknown or units_blocking or callers_untransitioned
              or engine_once_blocking)
    body = {
        "ok": ok,
        "captured_at": captured_at,
        "blockers": blockers,
        "proc_blocking": proc_blocking,
        "proc_unknown": proc_unknown,
        "proc_witnessed_set_aside": proc_witnessed,
        "units_blocking": units_blocking,
        "timers_armed": timers_armed,
        "callers_untransitioned": callers_untransitioned,
        "residents": residents,
        "engine_once_blocking": engine_once_blocking,
        "fd_reads_performed": 0,
    }
    return CensusReport(census_sha256=_deterministic_sha(body), **body)


# ---------------------------------------------------------------------------- status

def _counter_pair(store, table: str, key: str) -> tuple[int, str] | None:
    try:
        rows = store.read(f"SELECT value, text_value FROM {table} WHERE key = ?", (key,))
    except sqlite3.OperationalError:
        return None
    if not rows:
        return None
    return int(rows[0]["value"]), str(rows[0]["text_value"])


def _table_exists(store, name: str) -> bool:
    return bool(store.read("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)))


# @beacon[
#   id=msg@cutover_status,
#   slice_labels=opc-mail,opc-data-map,
#   kind=ast,
#   comment=Strictly read-only cutover position: the five msg_counters rows, which retired tables are still present, and the count of pending non-sb engine_once intents.,
# ]
def cutover_status(store) -> dict:
    """Strictly read-only cutover position: counters, retired tables still present and non-sb pending intents."""
    state = _counter_pair(store, "msg_counters", "cutover_state") or (0, "pre_cutover")
    phase = _counter_pair(store, "msg_counters", "cutover_phase") or (0, "pre_cutover")
    run_id = _counter_pair(store, "msg_counters", "cutover_run_id")
    flipped = _counter_pair(store, "msg_counters", "cutover_flipped_at")
    census = _counter_pair(store, "msg_counters", "cutover_census_sha256")
    return {
        "cutover_state": state[1],
        "cutover_phase": phase[1],
        "cutover_run_id": run_id[1] if run_id else None,
        "cutover_flipped_at": flipped[1] if flipped else None,
        "cutover_census_sha256": census[1] if census else None,
        "retired_tables_present": sorted(name for name in RETIRED_TABLES if _table_exists(store, name)),
        "engine_once_non_sb_pending": len(_pending_blockers(store)),
    }


def cutover_flipped_at_epoch(store) -> int | None:
    """Strictly read-only Mail live flip timestamp in epoch seconds, or None when not flipped live."""
    state = _counter_pair(store, "msg_counters", "cutover_state")
    if not state or state[1] != "live":
        return None
    flipped = _counter_pair(store, "msg_counters", "cutover_flipped_at")
    if not flipped:
        return None
    return flipped[0] if isinstance(flipped[0], int) and not isinstance(flipped[0], bool) else None


# ---------------------------------------------------------------------------- cohort file validation

def _state_root(state_dir: Path | None) -> Path:
    if state_dir is not None:
        return Path(state_dir)
    env = os.environ.get("OC_CUTOVER_STATE")
    if env:
        return Path(env)
    return Path(os.environ.get("XDG_STATE_HOME") or (Path.home() / ".local/state")) / "opencode-companion"


def _cutover_paths(state_dir: Path | None, ask_dir: Path | None, strands_dir: Path | None,
                   desk_wakes_dir: Path | None, inbox_dir: Path | None) -> dict[str, Path]:
    root = _state_root(state_dir)
    ask_env = os.environ.get("OC_ASK_DIR")
    strands_env = os.environ.get("OC_STRANDS_STATE")
    return {
        "state_dir": root,
        "ask_dir": Path(ask_dir) if ask_dir is not None else (Path(ask_env) if ask_env else root / "asks"),
        "strands_dir": (Path(strands_dir) if strands_dir is not None
                        else (Path(strands_env) if strands_env else root / "strands")),
        "desk_wakes_dir": Path(desk_wakes_dir) if desk_wakes_dir is not None else root / "desk-wakes",
        "inbox_dir": Path(inbox_dir) if inbox_dir is not None else root / "inbox-agent",
    }


def _read_json_object(path: Path, what: str) -> dict:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise CutoverBlocked(f"malformed {what}: {path}: {error}") from None
    if not isinstance(payload, dict):
        raise CutoverBlocked(f"malformed {what}: {path}: not a JSON object")
    return payload


def _validate_ask_dir(ask_dir: Path) -> list[dict]:
    if not ask_dir.exists():
        return []
    entries: list[dict] = []
    for path in sorted(ask_dir.glob("*.json")):
        entries.append({"path": path, "entry": _read_json_object(path, "ask JSON")})
    return entries


def _read_ledger(strands_dir: Path) -> dict | None:
    path = strands_dir / "ledger.json"
    if not path.exists():
        return None
    payload = _read_json_object(path, "strands ledger")
    entries, wakes = payload.get("entries"), payload.get("wakes")
    if not isinstance(entries, dict) or not isinstance(wakes, dict):
        raise CutoverBlocked(f"malformed strands ledger: {path}: entries and wakes must be objects")
    for job, entry in entries.items():
        if not isinstance(entry, dict):
            raise CutoverBlocked(f"malformed strands ledger: {path}: entry {job} is not an object")
        session = entry.get("session")
        if not (isinstance(session, str) and session):
            raise CutoverBlocked(f"strands ledger entry {job} has no session")
        try:
            _seconds(entry.get("at"))
            _seconds(entry.get("noted"))
        except (TypeError, ValueError):
            raise CutoverBlocked(f"strands ledger entry {job} has no usable at/noted clock") from None
        wake = entry.get("wake")
        wake_object = wakes.get(wake) if isinstance(wake, str) else None
        pending = entry.get("status") in ("found", "pending") or (
            isinstance(wake_object, dict) and wake_object.get("status") != "delivered")
        if not pending:
            continue
        if not (isinstance(wake, str) and wake):
            raise CutoverBlocked(f"strands ledger entry {job} has no wake id")
        if not isinstance(wake_object, dict):
            raise CutoverBlocked(f"strands ledger wake {wake} for entry {job} is missing")
        if not str(wake_object.get("text") or ""):
            raise CutoverBlocked(f"strands ledger wake {wake} for entry {job} has no text")
    return {"path": path, "entries": entries, "wakes": wakes}


def _validate_cohort_inputs(ask_entries: Sequence[dict], desk_wakes_dir: Path, armed: Sequence[dict],
                            *, user_unit_dir: Path | None = None) -> list[dict]:
    """Validate every open ask and still-armed wake read-only before the first write; returns the resolved wakes."""
    for item in ask_entries:
        path, entry = item["path"], item["entry"]
        mid, sid = entry.get("mid"), entry.get("sid")
        if _ask_answered(entry) or not (isinstance(mid, str) and mid and isinstance(sid, str) and sid):
            continue
        if entry.get("sent_at") is not None:
            try:
                number = float(entry["sent_at"])
            except (TypeError, ValueError):
                raise CutoverBlocked(f"ask {path} carries no usable sent_at") from None
            if isinstance(entry["sent_at"], bool) or not math.isfinite(number):
                raise CutoverBlocked(f"ask {path} carries no usable sent_at")
        else:
            try:
                path.stat().st_mtime
            except OSError:
                raise CutoverBlocked(f"ask {path} carries no usable sent_at") from None
    return [_resolve_wake_entry(timer, desk_wakes_dir, user_unit_dir=user_unit_dir) for timer in armed]


# ---------------------------------------------------------------------------- cohort reads and inserts

def _insert_message(tx, values: dict) -> tuple[sqlite3.Row, bool]:
    row = {**{column: None for column in _MESSAGE_COLUMNS}, **_MESSAGE_DEFAULTS, **values}
    row["wake_landed"] = int(bool(row.get("wake_landed")))
    row["no_redirect"] = int(bool(row.get("no_redirect")))
    row["legacy"] = int(bool(row.get("legacy")))
    row["version"] = int(row.get("version") or 1)
    columns = ", ".join(f'"{column}"' if column == "when" else column for column in _MESSAGE_COLUMNS)
    marks = ", ".join("?" for _ in _MESSAGE_COLUMNS)
    cursor = tx.execute(f"INSERT INTO msg_messages({columns}) VALUES ({marks}) ON CONFLICT(key) DO NOTHING",
                        tuple(row[column] for column in _MESSAGE_COLUMNS))
    stored = tx.execute("SELECT * FROM msg_messages WHERE key = ?", (row["key"],)).fetchone()
    return stored, cursor.rowcount == 1


def _insert_attempt(tx, message_id: int, *, native_message_id: str, session: str, adapter: str,
                    write_started_at: float | None, taken_at: float, body_sha: str,
                    next_look_at: float | None = None, unknown_since: float | None = None) -> dict | None:
    look_at = float(next_look_at) if next_look_at is not None else float(taken_at)
    unk_since = float(unknown_since) if unknown_since is not None else float(
        write_started_at if write_started_at is not None else taken_at)
    tx.execute(
        "INSERT INTO msg_attempts(message, n, state, requested_by, worker_boot_id, worker_pid, "
        "worker_start_ticks, worker_unit, taken_at, session, adapter, native_message_id, body_sha, "
        "write_started_at, next_look_at, unknown_since) "
        "VALUES (?,1,'uncertain','cutover','legacy',0,0,'cutover',?,?,?,?,?,?,?,?) "
        "ON CONFLICT(message, n) DO NOTHING",
        (message_id, taken_at, session, adapter, native_message_id, body_sha, write_started_at,
         look_at, unk_since))
    found = tx.execute("SELECT * FROM msg_attempts WHERE message = ? AND n = 1", (message_id,)).fetchone()
    return dict(found) if found is not None else None


def _adapter_of(session: str | None, backend: str | None = None) -> str:
    if backend:
        return str(backend)
    text = str(session or "")
    if text.startswith("cc-"):
        return "claude"
    if text.startswith("agy-"):
        return "antigravity"
    if text.startswith("ses_"):
        return "opencode"
    return "opencode"


def _seconds(value) -> float:
    """A ledger clock in integer milliseconds or plain seconds, as finite seconds."""
    if value is None or isinstance(value, bool):
        raise ValueError("no usable clock")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("no usable clock")
    return number / 1000.0 if number > 1e11 else number


def _delivery_target(row) -> str:
    return str(row["target_address"] or "")


def _cohort_counts(store, paths: dict[str, Path], ledger: dict | None, armed: list[dict],
                   ask_entries: list[dict]) -> dict:
    """Dry-run cohort counts and the would-be classifications; zero writes."""
    counts: dict[str, dict] = {}
    try:
        deliveries = store.read("SELECT state, legacy_imported, dispatched_message_id, dispatched_session "
                                "FROM desk_deliveries")
    except sqlite3.OperationalError:
        deliveries = []
    counts["desk_deliveries"] = {"rows": len(deliveries)}
    skipped = sum(1 for item in ask_entries if _ask_answered(item["entry"]))
    counts["asks"] = {"open": len(ask_entries) - skipped, "skipped_answered": skipped, "records": 0}
    counts["desk_wakes"] = {"armed": len(armed), "already_elapsed": _elapsed_wakes(paths["desk_wakes_dir"], armed)}
    try:
        digest = store.read("SELECT held FROM sb_digest WHERE taken_key IS NULL")
    except sqlite3.OperationalError:
        digest = []
    counts["sb_digest"] = {"untaken": len(digest), "held": sum(1 for row in digest if row["held"])}
    if ledger is None:
        counts["strands"] = {"entries": 0, "notices": 0, "attempts": 0}
    else:
        groups = _strand_groups(ledger)
        counts["strands"] = {"entries": len(ledger["entries"]), "notices": len(groups),
                             "attempts": sum(1 for group in groups.values() if _group_uncertain(group))}
    try:
        once_rows = store.read("SELECT COUNT(*) AS n FROM engine_once")
        counts["engine_once_preserved"] = {"rows": int(once_rows[0]["n"]) if once_rows else 0}
    except sqlite3.OperationalError:
        counts["engine_once_preserved"] = {"rows": 0}
    return counts


def _ask_answered(entry: Mapping[str, Any]) -> bool:
    return bool(entry.get("answer")) or entry.get("answered") is True or entry.get("state") in (
        "answered", "done", "closed")


def _elapsed_wakes(desk_wakes_dir: Path, armed: list[dict]) -> list[str]:
    armed_stems = {str(timer.get("unit") or "").removeprefix("desk-wake-").removesuffix(".timer")
                   for timer in armed}
    elapsed: list[str] = []
    if desk_wakes_dir.exists():
        for path in sorted(desk_wakes_dir.glob("*.sh")):
            if path.stem not in armed_stems:
                elapsed.append(path.name)
    return elapsed


def _strand_groups(ledger: Mapping[str, Any]) -> dict[tuple[str, str], list[tuple[str, dict, dict]]]:
    groups: dict[tuple[str, str], list[tuple[str, dict, dict]]] = {}
    entries, wakes = ledger["entries"], ledger["wakes"]
    for job, entry in entries.items():
        wake = entry.get("wake")
        if not isinstance(wake, str) or not wake:
            continue
        wake_object = wakes.get(wake)
        if not isinstance(wake_object, dict):
            continue
        pending = entry.get("status") in ("found", "pending") or wake_object.get("status") != "delivered"
        if not pending:
            continue
        session = str(entry.get("session") or "")
        groups.setdefault((session, wake), []).append((str(job), dict(entry), dict(wake_object)))
    return groups


def _group_uncertain(group: Sequence[tuple[str, dict, dict]]) -> bool:
    wake_object = group[0][2]
    return any(entry.get("status") == "pending" for _, entry, _ in group) or bool(wake_object.get("sent"))


def _merge_sent_metadata(tx, ruling_id: str, voice_label: Any, receipt_text: Any) -> None:
    """Preserve a delivery's voice label and receipt in ``desk_ruling_bodies.extra_json['sent']`` for ``Desk._hydrate``."""
    if voice_label is None and receipt_text is None:
        return
    found = tx.execute("SELECT extra_json FROM desk_ruling_bodies WHERE ruling_id = ?", (ruling_id,)).fetchone()
    if found is None:
        return
    try:
        extra = json.loads(found["extra_json"] or "{}")
    except (TypeError, ValueError):
        extra = {}
    if not isinstance(extra, dict):
        extra = {}
    sent = extra.get("sent") if isinstance(extra.get("sent"), dict) else {}
    changed = False
    if voice_label is not None and sent.get("label") is None:
        sent["label"] = str(voice_label)
        changed = True
    if receipt_text is not None and sent.get("receipt") is None:
        sent["receipt"] = str(receipt_text)
        changed = True
    if not changed:
        return
    extra["sent"] = sent
    tx.execute("UPDATE desk_ruling_bodies SET extra_json = ? WHERE ruling_id = ?",
               (json.dumps(extra, sort_keys=True, separators=(",", ":")), ruling_id))


def _import_desk_deliveries(store, clock: float) -> dict:
    """Cohort 1: every Desk delivery into msg_messages, its attempt and the desk_rulings mirror."""
    from ..desk import delivery_valid, message_key, mirror_mail, project_delivery_state

    try:
        deliveries = store.read("SELECT * FROM desk_deliveries ORDER BY created_at_ms, delivery_key")
    except sqlite3.OperationalError:
        deliveries = []
    imported = mirrored = attempts = 0
    with store.write(("msg", "desk")) as tx:
        for row in deliveries:
            delivery_key = str(row["delivery_key"])
            key = message_key(delivery_key)
            ruling_id = row["ruling_id"]
            about = str(ruling_id) if ruling_id is not None else f"run:{row['run_id']}"
            kind = "ruling" if ruling_id is not None else "notice"
            state = str(row["state"])
            legacy_imported = int(row["legacy_imported"] or 0)
            created_at = float(row["created_at_ms"]) / 1000.0
            settled_ms = row["settled_at_ms"] if row["settled_at_ms"] is not None else row["updated_at_ms"]
            settled_at = float(settled_ms) / 1000.0 if settled_ms is not None else None
            dispatched_message_id = row["dispatched_message_id"]
            dispatched_session = row["dispatched_session"]
            write_started = (float(row["dispatched_at_ms"] or row["updated_at_ms"]) / 1000.0
                             if dispatched_message_id else None)
            body = str(row["message_text"] or "")
            values: dict[str, Any] = {
                "key": key, "kind": kind, "sender": "desk", "authority": "desk",
                "sender_actor": "desk", "sender_class": "system", "author_kind": "desk_ruling",
                "recipient": _delivery_target(row), "program": row["fallback_program"] or None,
                "when": "now", "body": body, "body_sha": _sha256_text(body), "about": about,
                "wake_landed": 0, "no_redirect": 0, "created_at": created_at, "due_at": created_at,
                "legacy": 0,
            }
            attempt_native = None
            if state == "resolved_legacy":
                try:
                    receipt = json.loads(row["receipt_text"] or "{}")
                except (TypeError, ValueError):
                    receipt = {}
                values["legacy"] = 1
                if isinstance(receipt, Mapping) and receipt.get("confirmed") is True:
                    values.update(state="delivered", consumed_state="unknown",
                                  delivered_to=dispatched_session, native_message_id=dispatched_message_id,
                                  delivered_at=settled_at, settled_at=settled_at)
                else:
                    values.update(state="withdrawn", why="resolved_legacy", settled_at=settled_at)
            elif legacy_imported == 1 and state not in ("delivered", "queued", "logged", "superseded"):
                values["legacy"] = 1
                if dispatched_message_id:
                    values["state"] = "uncertain"
                    attempt_native = str(dispatched_message_id)
                else:
                    values.update(state="held", why="legacy")
            elif state in ("delivered", "queued", "logged"):
                values.update(state="delivered", legacy=int(legacy_imported), consumed_state="unknown",
                              delivered_to=dispatched_session, native_message_id=dispatched_message_id,
                              delivered_at=settled_at, settled_at=settled_at,
                              why=("log_only" if state == "logged" else None))
            elif state == "superseded":
                values.update(state="withdrawn", legacy=int(legacy_imported), why="superseded",
                              settled_at=settled_at)
            elif (state in ("pending", "failed") and dispatched_message_id is None
                  and dispatched_session is None):
                if delivery_valid(tx, about):
                    values["state"] = "pending"
                else:
                    values.update(state="withdrawn", why="invalid", settled_at=clock)
            else:
                values["state"] = "uncertain"
                values["legacy"] = int(legacy_imported)
                if dispatched_message_id:
                    attempt_native = str(dispatched_message_id)
            message_row, inserted = _insert_message(tx, values)
            if message_row is None:
                continue
            if inserted:
                imported += 1
            message = dict(message_row)
            attempt_row = None
            if attempt_native is not None:
                attempt_row = _insert_attempt(
                    tx, int(message["id"]), native_message_id=attempt_native,
                    session=str(dispatched_session or ""), adapter=_adapter_of(dispatched_session,
                                                                               row["dispatched_backend"]),
                    write_started_at=write_started, taken_at=write_started or created_at,
                    body_sha=values["body_sha"], next_look_at=clock,
                    unknown_since=write_started if write_started is not None else created_at)
                if attempt_row is not None:
                    attempts += 1
            if ruling_id is not None:
                projected = project_delivery_state(message, attempt_row)
                current = tx.execute("SELECT delivery_state FROM desk_rulings WHERE ruling_id = ?",
                                     (str(ruling_id),)).fetchone()
                if current is not None and (inserted or current["delivery_state"] != projected):
                    mirror_mail(tx, message, attempt_row)
                    mirrored += 1
                _merge_sent_metadata(tx, str(ruling_id), row["voice_label"], row["receipt_text"])
    return {"imported": imported, "mirrored": mirrored, "attempts": attempts}


def _import_asks(store, ask_entries: Sequence[dict]) -> dict:
    """Cohort 2: open ask files into messages and their Workflowy handle records; zero Workflowy I/O."""
    imported = skipped = records = 0
    with store.write("msg") as tx:
        for item in ask_entries:
            path, entry = item["path"], item["entry"]
            if _ask_answered(entry):
                skipped += 1
                continue
            mid, sid = entry.get("mid"), entry.get("sid")
            if not (isinstance(mid, str) and mid and isinstance(sid, str) and sid):
                continue
            try:
                stamp = float(entry["sent_at"]) if entry.get("sent_at") is not None else path.stat().st_mtime
            except (TypeError, ValueError, OSError):
                raise CutoverBlocked(f"ask {path} carries no usable sent_at") from None
            body = str(entry.get("question") or "")
            values = {
                "key": f"legacy:ask:{mid}", "kind": "ask", "when": "now", "state": "delivered",
                "legacy": 1, "answered_by": None, "answered_at": None, "consumed_state": "unknown",
                "sender": "system", "authority": "conductor", "sender_actor": "unknown_legacy",
                "sender_class": "agent", "author_kind": "unknown_legacy",
                "recipient": (sid if ":" in sid else f"session:{sid}"), "delivered_to": sid,
                "native_message_id": mid, "body": body, "body_sha": _sha256_text(body),
                "created_at": stamp, "due_at": stamp, "delivered_at": stamp,
            }
            message_row, inserted = _insert_message(tx, values)
            if message_row is None:
                continue
            if inserted:
                imported += 1
            for role in ("qa", "qa_pointer", "asker_pointer"):
                value = entry.get(role)
                if not (isinstance(value, str) and value):
                    continue
                tx.execute(
                    "INSERT INTO msg_records(message_id, role, parent_uuid, node_uuid, node_ap, created_at) "
                    "VALUES (?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                    (int(message_row["id"]), role, str(entry.get("parent") or "unknown"), value,
                     value if value.startswith("[ap:") else None, stamp))
                records += 1
    return {"imported": imported, "skipped_answered": skipped, "records": records}


def _wake_stem(timer: Mapping[str, Any]) -> str:
    return str(timer.get("unit") or "").removeprefix("desk-wake-").removesuffix(".timer")


def _program_from_text(text: str) -> str | None:
    match = re.search(r"\[ap:[A-Z0-9]{4,}\]", text or "")
    return match.group(0) if match else None


_WAKE_FLAGS_WITHOUT_VALUE = frozenset({"--queue", "--asks", "--record", "--rules"})
_WAKE_FLAGS_WITH_VALUE = frozenset({"--file", "--under", "--desk", "--max", "--sender", "--program"})
_WAKE_SEPARATORS = frozenset({"&&", "||", ";", "|"})


def _normalize_wake_target(token: str) -> tuple[str, str | None]:
    """One ``steer``/``send`` target token as ``(recipient, program handle)``."""
    text_value = str(token).strip().strip("\"'")
    if re.fullmatch(r"\[ap:[A-Z0-9]{4,}\]", text_value):
        return f"program:{text_value}", text_value
    if text_value.startswith("program:"):
        return text_value, _program_from_text(text_value)
    return text_value, None


def _wake_target_from_script(script_text: str) -> tuple[str, str | None] | None:
    """The target a desk wake's executable ``steer``/``send`` line names, never prose from a ``#`` comment."""
    for line in (script_text or "").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        try:
            tokens = shlex.split(stripped)
        except ValueError:
            tokens = stripped.split()
        for index, token in enumerate(tokens):
            if token == "send":
                for position in range(index + 1, len(tokens)):
                    candidate = tokens[position]
                    if candidate in _WAKE_SEPARATORS:
                        break
                    if candidate == "--to" and position + 1 < len(tokens):
                        return _normalize_wake_target(tokens[position + 1])
                continue
            if token != "steer":
                continue
            position = index + 1
            while position < len(tokens):
                candidate = tokens[position]
                if candidate in _WAKE_SEPARATORS:
                    break
                if candidate in _WAKE_FLAGS_WITHOUT_VALUE:
                    position += 1
                    continue
                if candidate in _WAKE_FLAGS_WITH_VALUE:
                    position += 2
                    continue
                if candidate.startswith("-"):
                    position += 1
                    continue
                return _normalize_wake_target(candidate)
    return None


def _resolve_wake_entry(timer: Mapping[str, Any], desk_wakes_dir: Path, *,
                        user_unit_dir: Path | None = None) -> dict:
    """One armed desk wake resolved to its real target and deadline, or a loud refusal (the clock is never one)."""
    unit = str(timer.get("unit") or "")
    stem = _wake_stem(timer)
    if not stem:
        raise CutoverBlocked(f"armed desk wake {unit or '?'} has no unit stem")
    body_path = desk_wakes_dir / f"{stem}.txt"
    script_path = Path(str(timer.get("script") or (desk_wakes_dir / f"{stem}.sh")))
    script_text = ""
    if script_path.exists():
        try:
            script_text = script_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            script_text = ""
    body = None
    if body_path.exists():
        try:
            body = body_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            body = None
    if not body:
        body = script_text or f"desk-wake {stem}"
    recipient = program = None
    resolved_target = _wake_target_from_script(script_text)
    if resolved_target is not None:
        recipient, program = resolved_target
    if recipient is None:
        named = timer.get("program") or timer.get("recipient")
        if isinstance(named, str) and named.strip():
            recipient, program = _normalize_wake_target(named)
    if recipient is None:
        core = re.match(r"^([A-Z0-9]{6})(?:-|$)", stem)
        if core is not None:
            recipient, program = f"program:[ap:{core.group(1)}]", f"[ap:{core.group(1)}]"
    if recipient is None:
        ap = _program_from_text(body)
        if ap is not None:
            recipient, program = f"program:{ap}", ap
    if recipient is None:
        raise CutoverBlocked(f"armed desk wake {unit} has no resolvable target")
    deadline = _parse_on_calendar(timer.get("next_elapse"))
    if deadline is None:
        deadline = _parse_on_calendar(timer.get("on_calendar"))
    if deadline is None:
        unit_path = Path(str(timer["unit_file"])) if timer.get("unit_file") else (
            _user_unit_paths(user_unit_dir) / unit)
        deadline = _parse_on_calendar(_on_calendar_from_unit(unit_path))
    if deadline is None:
        raise CutoverBlocked(f"armed desk wake {unit} has no parseable schedule")
    return {"unit": unit, "stem": stem, "script": str(script_path), "body": body,
            "body_sha": _sha256_text(body), "recipient": recipient, "program": program,
            "deadline": float(deadline)}


def _import_desk_wakes(store, desk_wakes_dir: Path, armed: Sequence[dict], clock: float,
                       *, wakes: Sequence[Mapping[str, Any]] | None = None) -> tuple[dict, list[str]]:
    """Cohort 3: still-armed desk wakes into pending wake messages; armed units recorded, nothing disabled here."""
    specs = list(wakes) if wakes is not None else [
        _resolve_wake_entry(timer, desk_wakes_dir) for timer in armed]
    elapsed = _elapsed_wakes(desk_wakes_dir, list(armed))
    units = [str(timer.get("unit")) for timer in armed if timer.get("unit")]
    imported = 0
    with store.write("msg") as tx:
        for spec in specs:
            stem = str(spec.get("stem") or "")
            if not stem:
                continue
            not_before = float(spec["deadline"])
            values = {
                "key": f"legacy:desk-wake:{stem}", "kind": "wake", "when": "now", "state": "pending",
                "legacy": 0, "not_before": not_before, "due_at": not_before,
                "recipient": spec["recipient"], "program": spec["program"], "sender": "desk",
                "authority": "desk", "sender_actor": "desk", "sender_class": "system",
                "author_kind": "system_notice", "body": spec["body"], "body_sha": spec["body_sha"],
                "created_at": clock,
            }
            _, inserted = _insert_message(tx, values)
            if inserted:
                imported += 1
    return {"imported": imported, "already_elapsed": elapsed}, units


def _import_sb_digest(store, clock: float) -> dict:
    """Cohort 4: untaken digest lines into with-next notes."""
    try:
        rows = store.read("SELECT * FROM sb_digest WHERE taken_key IS NULL ORDER BY at ASC, id ASC")
    except sqlite3.OperationalError:
        rows = []
    imported = 0
    with store.write("msg") as tx:
        for row in rows:
            source_key = row["source_key"]
            key = (f"legacy:digest:{source_key}" if source_key else f"legacy:digest:id:{row['id']}")
            body = str(row["text"] or "")
            values = {
                "key": key, "kind": "note", "when": "with_next", "state": "pending", "legacy": 0,
                "recipient": f"program:{row['program']}", "program": row["program"], "sender": "engine",
                "authority": "system", "sender_actor": "switchboard", "sender_class": "system",
                "author_kind": "system_notice", "body": body, "body_sha": _sha256_text(body),
                "created_at": float(row["at"]), "due_at": float(row["at"]),
                "why": ("held" if row["held"] else None),
            }
            _, inserted = _insert_message(tx, values)
            if inserted:
                imported += 1
    return {"imported": imported, "skipped_taken": _digest_taken(store)}


def _digest_taken(store) -> int:
    try:
        rows = store.read("SELECT COUNT(*) AS n FROM sb_digest WHERE taken_key IS NOT NULL")
    except sqlite3.OperationalError:
        return 0
    return int(rows[0]["n"]) if rows else 0


def _import_strands(store, ledger: Mapping[str, Any], clock: float, warnings: list[str]) -> dict:
    """Cohort 5: the live {version, entries, wakes} ledger into strand_losses and their notices."""
    entries, wakes = dict(ledger["entries"]), dict(ledger["wakes"])
    normalized: set[str] = set()
    losses = notices = attempts = 0
    groups = _strand_groups(ledger)
    with store.write(("strand", "msg")) as tx:
        for job, entry in entries.items():
            session = str(entry.get("session") or "")
            if not session:
                raise CutoverBlocked(f"strands ledger entry {job} has no session")
            cause = str(entry.get("cause") or "restart")
            if cause not in ("restart", "reload"):
                normalized.add(cause)
                cause = "restart"
            status = str(entry.get("status") or "found")
            if status not in ("found", "pending", "woken", "gone"):
                status = "found"
            try:
                lost_at, noted_at = _seconds(entry.get("at")), _seconds(entry.get("noted"))
            except (TypeError, ValueError):
                raise CutoverBlocked(f"strands ledger entry {job} has no usable at/noted clock") from None
            tx.execute(
                "INSERT INTO strand_losses(job, session, cause, lost_at, noted_at, status, message) "
                "VALUES (?,?,?,?,?,?,NULL) ON CONFLICT(job) DO NOTHING",
                (str(job), session, cause, lost_at, noted_at, status))
            losses += 1
        for (session, wake_id), group in groups.items():
            wake_object = group[0][2]
            body = str(wake_object.get("text") or "")
            uncertain = _group_uncertain(group)
            min_lost = min(_seconds(entry.get("at")) for _, entry, _ in group)
            values = {
                "key": f"legacy:strand:{session}:{wake_id}", "kind": "notice", "when": "now",
                "state": ("uncertain" if uncertain else "pending"),
                "legacy": (1 if uncertain else 0), "recipient": f"session:{session}", "no_redirect": 1,
                "sender": "engine", "authority": "system", "sender_actor": "strands",
                "sender_class": "system", "author_kind": "system_notice",
                "native_message_id": wake_id, "body": body, "body_sha": _sha256_text(body),
                "created_at": min_lost, "due_at": min_lost,
            }
            message_row, inserted = _insert_message(tx, values)
            if message_row is None:
                continue
            if inserted:
                notices += 1
            for job, _, _ in group:
                tx.execute("UPDATE strand_losses SET message = ? WHERE job = ?",
                           (int(message_row["id"]), job))
            if uncertain:
                noted = _seconds(group[0][1].get("noted"))
                if _insert_attempt(tx, int(message_row["id"]), native_message_id=wake_id, session=session,
                                   adapter="opencode", write_started_at=noted, taken_at=noted,
                                   body_sha=values["body_sha"], next_look_at=clock,
                                   unknown_since=noted) is not None:
                    attempts += 1
        for job, entry in entries.items():
            wake_object = wakes.get(entry.get("wake"))
            if (entry.get("status") == "woken" and isinstance(wake_object, dict)
                    and wake_object.get("status") == "delivered"):
                tx.execute("UPDATE strand_losses SET message = NULL WHERE job = ?", (str(job),))
    if normalized:
        warnings.append("strands ledger cause(s) " + ", ".join(sorted(normalized))
                        + " normalized to 'restart' (the original text stays in "
                        "ledger.json.pre-w2c-retired)")
    return {"losses": losses, "notices": notices, "attempts": attempts}


# ---------------------------------------------------------------------------- the flip

def _recheck_engine_once(store) -> None:
    blocking = _pending_blockers(store)
    if blocking:
        keys = ", ".join(row["key"] for row in blocking[:5])
        raise CutoverBlocked(f"{len(blocking)} pending non-sb engine_once intent(s) inside the flip: {keys}")


def _write_live_counters(store, run_id: str, census_sha256: str, now: float) -> None:
    rows = (
        ("cutover_state", 1, "live", now),
        ("cutover_phase", 4, "live", now),
        ("cutover_run_id", 1, run_id, now),
        ("cutover_flipped_at", int(now), _iso_utc(now), now),
        ("cutover_census_sha256", 1, census_sha256, now),
    )
    for key, value, text, updated_at in rows:
        store._run("INSERT INTO msg_counters(key, value, text_value, updated_at) VALUES (?,?,?,?) "
                   "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
                   "text_value = excluded.text_value, updated_at = excluded.updated_at",
                   (key, value, text, updated_at))


@contextmanager
def _cutover_locks(paths: Mapping[str, Path]) -> Iterator[None]:
    """The deadlock-free order: the Strand ledger, then the inbox, then SQLite's own writer lock."""
    import fcntl

    handles = []
    try:
        for path in (paths["strands_dir"] / "ledger.lock", paths["inbox_dir"] / "lock"):
            if not path.parent.exists():
                continue
            handle = open(path, "a+")
            handles.append(handle)
            fcntl.flock(handle, fcntl.LOCK_EX)
        yield
    finally:
        for handle in reversed(handles):
            try:
                fcntl.flock(handle, fcntl.LOCK_UN)
            except OSError:
                pass
            handle.close()


def _desk_cutover_state(store) -> tuple[int, str] | None:
    return _counter_pair(store, "desk_counters", "cutover_state")


_CENSUS_BLOCKER_LISTS = ("blockers", "proc_blocking", "proc_unknown", "units_blocking",
                         "callers_untransitioned", "engine_once_blocking")


def _report_field(report, name):
    if isinstance(report, Mapping):
        return report.get(name)
    return getattr(report, name, None)


def _validate_closed_report(report) -> None:
    """One supplied census report: closed, hashed, and empty in every list of doubt."""
    if _report_field(report, "ok") is not True:
        raise CutoverBlocked("the supplied cutover census is not closed: resolve every blocker and re-run it")
    census_sha = _report_field(report, "census_sha256")
    if not (isinstance(census_sha, str) and census_sha):
        raise CutoverBlocked("the supplied cutover census carries no census_sha256")
    for name in _CENSUS_BLOCKER_LISTS:
        if _report_field(report, name):
            raise CutoverBlocked(f"the supplied cutover census still carries {name}: re-run it under the lock")


def _enforce_gates(store, *, state_dir, proc_root, target_commit, census_report, caller_witnesses,
                   opencode_proof, guard_receipt, unit_reader, resident_reader, runtime_inventories,
                   clock) -> tuple[str, float | None]:
    """Every pre-flip gate, read-only; raises CutoverBlocked before anything is written."""
    if not (isinstance(target_commit, str) and target_commit.strip()):
        raise CutoverBlocked("target_commit is required for mail-import-cutover --apply")
    desk_state = _desk_cutover_state(store)
    if desk_state != (1, "live"):
        raise CutoverBlocked(f"desk_counters.cutover_state is {desk_state or 'missing'}, not (1, 'live')")
    if not (isinstance(opencode_proof, Mapping) and opencode_proof.get("passed") is True):
        raise CutoverBlocked("the deployed OpenCode once-per-id proof receipt is missing or not passed")
    version = opencode_proof.get("deployed_version") or opencode_proof.get("version")
    if not (isinstance(version, str) and version.strip()):
        raise CutoverBlocked("the OpenCode once-per-id proof names no deployed version")
    captured = opencode_proof.get("captured_at") if opencode_proof.get("captured_at") is not None \
        else opencode_proof.get("timestamp")
    if captured is None or (isinstance(captured, str) and not captured.strip()):
        raise CutoverBlocked("the OpenCode once-per-id proof carries no captured_at")
    receipt = opencode_proof.get("receipt")
    if not (isinstance(receipt, str) and receipt.strip()):
        raise CutoverBlocked("the OpenCode once-per-id proof carries no receipt")
    if not (isinstance(guard_receipt, Mapping) and guard_receipt.get("passed") is True):
        raise CutoverBlocked("the static guard receipt is missing or not passed")
    if census_report is not None:
        _validate_closed_report(census_report)
    if census_report is None:
        report = run_cutover_census(store, state_dir=state_dir, proc_root=proc_root,
                                    target_commit=target_commit, caller_witnesses=caller_witnesses,
                                    unit_reader=unit_reader, resident_reader=resident_reader,
                                    runtime_inventories=runtime_inventories, clock=clock)
        report_ok, census_sha = report.ok, report.census_sha256
    elif isinstance(census_report, Mapping):
        report_ok = census_report.get("ok") is True
        census_sha = str(census_report.get("census_sha256") or "")
    else:
        report_ok, census_sha = getattr(census_report, "ok", False) is True, \
            str(getattr(census_report, "census_sha256", "") or "")
    if not report_ok:
        raise CutoverBlocked("the cutover census is not closed: resolve every blocker and re-run it")
    blocking = _pending_blockers(store)
    if blocking:
        keys = ", ".join(row["key"] for row in blocking[:5])
        raise CutoverBlocked(f"{len(blocking)} pending non-sb engine_once intent(s): {keys}")
    return census_sha, None


# ---------------------------------------------------------------------------- the importer

def _finish_already_live(paths: Mapping[str, Path], *, dry_run: bool, timers_to_disable: list[str],
                         timer_disabler, run_id: str, census_sha: str, warnings: list[str]) -> MailCutoverSummary:
    disabled: list[str] = []
    files_retired: list[str] = []
    if not dry_run:
        disabled = _disable_timers(timers_to_disable, timer_disabler, warnings)
        files_retired = _retire_ledger(paths, warnings)
    return MailCutoverSummary(
        cutover_run_id=run_id, dry_run=dry_run, already_live=True, phase="live", flipped_at=None,
        census_sha256=census_sha, cohorts={}, tables_dropped=[], timers_to_disable=list(timers_to_disable),
        timers_disabled=disabled, files_retired=files_retired, warnings=warnings)


def _disable_timers(timers: Sequence[str], timer_disabler, warnings: list[str]) -> list[str]:
    disabled: list[str] = []
    disable = timer_disabler if callable(timer_disabler) else _default_disable_timer
    for unit in timers:
        try:
            disable(unit)
            disabled.append(unit)
        except Exception as error:  # noqa: BLE001 — a failed post-commit disable is reported, never fatal
            warnings.append(f"desk wake timer {unit} was not disabled: {type(error).__name__}: {error}")
    return disabled


def _retire_ledger(paths: Mapping[str, Path], warnings: list[str]) -> list[str]:
    retired: list[str] = []
    ledger = paths["strands_dir"] / "ledger.json"
    if ledger.exists():
        try:
            ledger.rename(ledger.with_name("ledger.json.pre-w2c-retired"))
            retired.append(str(ledger))
        except OSError as error:
            warnings.append(f"strands ledger was not retired: {type(error).__name__}: {error}")
    return retired


# @beacon[
#   id=msg@import_and_flip,
#   slice_labels=opc-mail,opc-data-map,
#   kind=ast,
#   comment=The one-time W2-C importer and flip: every input validated read-only before the first write (ledger session/at/noted, open-ask sent_at, armed wake target and real schedule) and every pre-flip gate enforced (target commit named, Desk live, OpenCode proof with its deployed version/captured_at/receipt, guard receipt, closed census with an empty list of doubt, pending engine_once), then the strand→inbox→SQLite lock order, a fresh live census under those locks whose sha256 the flip binds to, the five idempotent legacy cohorts (desk deliveries with the exact state/legacy/why mapping, the Desk mirror, the updated_at settlement fallback and the preserved voice label and receipt in the ruling's extra_json, open asks with records and no Workflowy I/O, still-armed wakes at their real deadline with the steer target read from their own script and never disabled before the commit, untaken digest lines, the live {version, entries, wakes} Strand ledger in ms→s with every uncertain attempt scheduled for look-only recovery), one atomic trusted drop of the three retired tables with cutover_state=(1,'live'), and only after that commit the desk-wake timer disablement and the ledger retirement.,
# ]
def import_and_flip(store, *, dry_run: bool = True, state_dir: Path | None = None,
                    ask_dir: Path | None = None, strands_dir: Path | None = None,
                    desk_wakes_dir: Path | None = None, inbox_dir: Path | None = None,
                    proc_root: Path | None = None, target_commit: str | None = None,
                    census_report: CensusReport | None = None,
                    caller_witnesses: Mapping[str, Any] | None = None,
                    opencode_proof: Mapping[str, Any] | None = None,
                    guard_receipt: Mapping[str, Any] | None = None, unit_reader=None,
                    timer_disabler=None, resident_reader=None, runtime_inventories=None,
                    clock=time.time) -> MailCutoverSummary:
    """Import every surviving legacy cohort and, under ``dry_run=False``, atomically drop and go live."""
    now = float(clock())
    paths = _cutover_paths(state_dir, ask_dir, strands_dir, desk_wakes_dir, inbox_dir)
    run_id = f"w2c-cutover-{int(now)}-{uuid.uuid4().hex[:8]}"
    unit_reader_fn = unit_reader if unit_reader is not None else _default_unit_reader
    armed = _armed_wake_timers(unit_reader_fn)
    timers_to_disable = [str(timer.get("unit")) for timer in armed if timer.get("unit")]
    warnings: list[str] = []
    current = _msg_cutover_state(store)
    census_sha = (str(getattr(census_report, "census_sha256", "") or "")
                  if not isinstance(census_report, Mapping)
                  else str(census_report.get("census_sha256") or ""))
    if current == (1, "live"):
        stored = _counter_pair(store, "msg_counters", "cutover_census_sha256")
        return _finish_already_live(paths, dry_run=dry_run, timers_to_disable=timers_to_disable,
                                    timer_disabler=timer_disabler, run_id=run_id,
                                    census_sha=census_sha or (stored[1] if stored else ""),
                                    warnings=warnings)
    ask_entries = _validate_ask_dir(paths["ask_dir"])
    ledger = _read_ledger(paths["strands_dir"])
    if dry_run:
        return MailCutoverSummary(
            cutover_run_id=run_id, dry_run=True, already_live=False, phase="pre_cutover", flipped_at=None,
            census_sha256=census_sha,
            cohorts=_cohort_counts(store, paths, ledger, armed, ask_entries),
            tables_dropped=[], timers_to_disable=timers_to_disable, timers_disabled=[],
            files_retired=[], warnings=warnings)
    census_sha, _ = _enforce_gates(
        store, state_dir=state_dir, proc_root=proc_root, target_commit=target_commit,
        census_report=census_report, caller_witnesses=caller_witnesses, opencode_proof=opencode_proof,
        guard_receipt=guard_receipt, unit_reader=unit_reader, resident_reader=resident_reader,
        runtime_inventories=runtime_inventories, clock=clock)
    wake_specs = _validate_cohort_inputs(ask_entries, paths["desk_wakes_dir"], armed)
    with _cutover_locks(paths):
        from ..desk import schema as desk_schema
        live_report = run_cutover_census(
            store, state_dir=state_dir, proc_root=proc_root, target_commit=target_commit,
            caller_witnesses=caller_witnesses, unit_reader=unit_reader, resident_reader=resident_reader,
            runtime_inventories=runtime_inventories, clock=clock)
        if not live_report.ok:
            raise CutoverBlocked("live cutover census under lock is not closed; reopen census")
        census_sha = live_report.census_sha256
        desk_schema.ensure(store)
        with store.write("msg") as tx:
            tx.execute("INSERT INTO msg_counters(key, value, text_value, updated_at) VALUES "
                       "('cutover_phase',1,'importing',?) ON CONFLICT(key) DO UPDATE SET "
                       "value = excluded.value, text_value = excluded.text_value, "
                       "updated_at = excluded.updated_at", (now,))
        cohorts: dict[str, dict] = {}
        cohorts["desk_deliveries"] = _import_desk_deliveries(store, now)
        cohorts["asks"] = _import_asks(store, ask_entries)
        cohorts["desk_wakes"], wake_units = _import_desk_wakes(
            store, paths["desk_wakes_dir"], armed, now, wakes=wake_specs)
        timers_to_disable = wake_units or timers_to_disable
        cohorts["sb_digest"] = _import_sb_digest(store, now)
        if ledger is None:
            cohorts["strands"] = {"losses": 0, "notices": 0, "attempts": 0}
        else:
            cohorts["strands"] = _import_strands(store, ledger, now, warnings)
        try:
            once_rows = store.read("SELECT COUNT(*) AS n FROM engine_once")
            cohorts["engine_once_preserved"] = {"rows": int(once_rows[0]["n"]) if once_rows else 0}
        except sqlite3.OperationalError:
            cohorts["engine_once_preserved"] = {"rows": 0}
        dropped = store.commit_retired_drop(
            sorted(RETIRED_TABLES), schema_names=sorted(RETIRED_SCHEMA_NAMES),
            pre_check=lambda: _recheck_engine_once(store),
            on_dropped=lambda _dropped: _write_live_counters(store, run_id, census_sha, now))
    disabled = _disable_timers(timers_to_disable, timer_disabler, warnings)
    files_retired = _retire_ledger(paths, warnings)
    return MailCutoverSummary(
        cutover_run_id=run_id, dry_run=False, already_live=False, phase="live", flipped_at=now,
        census_sha256=census_sha, cohorts=cohorts, tables_dropped=dropped,
        timers_to_disable=list(timers_to_disable), timers_disabled=disabled,
        files_retired=files_retired, warnings=warnings)


def _msg_cutover_state(store) -> tuple[int, str]:
    return _counter_pair(store, "msg_counters", "cutover_state") or (0, "pre_cutover")
