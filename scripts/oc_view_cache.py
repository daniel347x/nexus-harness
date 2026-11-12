"""Boom accounts, one reusable gathering, and the shared automatic-update policy.

All clocks in this module are epoch seconds. Writer/run state transitions belong
to oc_view_run, not to this store. Cache.touch records a real cache request and
offers the throttled, global seven-day sweep; observation of new messages does
not touch a cache. Ordinary successful operations print nothing.
"""
from __future__ import annotations

from contextlib import contextmanager, ExitStack
from copy import deepcopy
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import time

import mark_files


POLICY = "boom-one-r6"
ROOT = Path.home() / ".local/state/opencode-companion/view-summaries/v2"
SCRATCH = Path("/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/boom-research")
HOUR = 3600
DAY = 24 * HOUR
IDLE_SECONDS = 7 * DAY
SWEEP_SECONDS = 6 * HOUR
TERMINAL = {"ready", "failed", "cancelled"}
# Real Opus tokens run about 1.7x characters/4 on program evidence (the boom's own
# receipts): characters / 2.2 is the estimate. At or under the budget the writer
# reads the whole packet; over it the gatherer selects, aiming at the selection
# target (less only what the writer's frame leaves under the ceiling). No writer
# prompt is ever sent over the ceiling.
CHARS_PER_TOKEN = 2.2
BUDGET_TOKENS = 300_000
SELECTION_TOKENS = 450_000
CEILING_TOKENS = 700_000
MAX_DELTAS = 3
# A follow-up: the selector sees the newest stored questions with the start of each answer; the
# related ones it picks are attached verbatim, oldest dropped first past the cap.
THREAD_WINDOW = 10
THREAD_PREVIEW = 1500
THREAD_CAP_TOKENS = 60_000


def opus_tokens(value):
    """Estimated Opus tokens for a text (or a character count)."""
    count = value if isinstance(value, int) else len(value or "")
    return math.ceil(count / CHARS_PER_TOKEN)


def normalize_hint(text):
    """One normalization for --hint, --hint-file PATH and --hint-file -: line endings become LF and
    trailing newlines go, so the same words make one key whichever way they arrived."""
    if text is None:
        return None
    return str(text).replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")


def effective_hint(text):
    """Whitespace-only is absent (the standing account); otherwise the normalized question is identity."""
    text = normalize_hint(text)
    return text if text is not None and text.strip() else None


def account_key(program_uuid, hint, thread=None):
    """One account per program x question: full SHA-256 of compact UTF-8 JSON, independent of the
    writer and of how the account is built (direct or gathered). The empty question is the standing key.
    A follow-up's key adds the keys of the earlier questions attached to it, in order, so the same words
    in another thread never share an answer; with none attached it is the question's own key."""
    value = [program_uuid, effective_hint(hint)] + ([list(thread)] if thread else [])
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def earlier_questions(entries, hint, limit=THREAD_WINDOW):
    """The program's newest stored questions with a usable answer, oldest first, never this question's own
    words (the same words asked again are the same question, not an earlier one in its thread) and never
    a standalone question (an agent's `--standalone`, kept out of Dan's thread)."""
    hint = effective_hint(hint)
    rows = [{"key": key, "hint": effective_hint(entry.get("hint")), "at": _generation(entry), "entry": entry}
            for key, entry in entries.items()
            if _usable(entry) and not entry.get("standalone") and effective_hint(entry.get("hint")) not in (None, hint)]
    rows.sort(key=lambda row: (row["at"], row["key"]))
    return rows[-limit:] if limit else []


def _number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def _json(path):
    state, value, _error = mark_files.read_document(path)
    return value if state == "ok" and isinstance(value, dict) else None


def _publish_json(path, value):
    # Reuse the existing verified, unique-temp atomic byte publisher. A failed
    # write raises; a cache publication must not be reported as a successful hit.
    data = (json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")
    mark_files.publish(path, data)


@contextmanager
def _flock(path, blocking=True):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
        yield fd
    finally:
        os.close(fd)


def _usable(entry):
    account = (entry or {}).get("account")
    return (isinstance(account, dict) and account.get("status", "ready") == "ready"
            and isinstance(account.get("text"), str) and bool(account["text"].strip()))


def _generation(entry):
    return _number((entry.get("account") or {}).get("at")) or 0


def _fallback(entries):
    """The newest standing (unhinted) account of any build or earlier mode, else the newest of any kind."""
    standing = {key: entry for key, entry in entries.items()
                if _usable(entry) and effective_hint(entry.get("hint")) is None}
    candidates = standing or {key: entry for key, entry in entries.items() if _usable(entry)}
    return max(candidates, key=lambda key: (_generation(candidates[key]), key), default=None)


# @beacon[
#   id=oc-view-cache@Cache,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=One local per-program store for exact-focus accounts self-contained gathering and common run receipts; read errors miss verified atomic write failures propagate and flock coordinates publication with global last-use cleanup.,
# ]
class Cache:
    """Persistent accounts and common-run files shared across checkouts.

    The public program/run locks compose caller-owned claims. Short storage
    locks are separate so saving under Cache.lock() never recursively flocks
    the same file. Hold lock('run-' + run_id) for an owner's lifetime; receipts
    use ownerPid/ownerStart and waiters [{pid, start}] for surviving readers.
    Read errors are misses; publication errors propagate to the run owner.
    """

    def __init__(self, program_uuid, root=None, scratch=None):
        self.program_uuid = program_uuid
        self.root = Path(ROOT if root is None else root)
        self.scratch = Path(SCRATCH if scratch is None else scratch)
        self.directory = self.root / program_uuid

    def account_path(self, key):
        return self.directory / "accounts" / key / "entry.json"

    def lock(self, name="program", blocking=True):
        return _flock(self.directory / ".locks" / (name + ".lock"), blocking)

    def _storage(self, blocking=True):
        return _flock(self.directory / ".cache.lock", blocking)

    def _entry(self, key):
        entry = _json(self.account_path(key))
        if (entry is not None and entry.get("program", self.program_uuid) == self.program_uuid
                and all(entry.get(field) is None or isinstance(entry[field], dict)
                        for field in ("account", "attempt", "configuration"))
                and (entry.get("hint") is None or isinstance(entry["hint"], str))):
            return entry
        return None

    def _entries(self):
        return {path.parent.name: entry for path in sorted((self.directory / "accounts").glob("*/entry.json"))
                if (entry := self._entry(path.parent.name)) is not None}

    def load_entry(self, key):
        try:
            with self._storage():
                return self._entry(key)
        except OSError:
            return None

    def entries(self):
        try:
            with self._storage():
                return self._entries()
        except OSError:
            return {}

    def display(self, key):
        """Return the actual usable account and its key, never a relabelled focus."""
        try:
            with self._storage():
                requested = self._entry(key)
                if _usable(requested):
                    return key, requested
                entries = self._entries()
                fallback = _fallback(entries)
                return (fallback, entries[fallback]) if fallback is not None else (None, None)
        except OSError:
            return None, None

    def load_program(self):
        try:
            with self._storage():
                return _json(self.directory / "program.json") or {}
        except OSError:
            return {}

    def save_program(self, value):
        with self._storage():
            _publish_json(self.directory / "program.json", {**value, "program": self.program_uuid})

    def save_entry(self, key, value):
        with self._storage():
            _publish_json(self.account_path(key), {**value, "program": self.program_uuid})

    def load_gathering(self):
        """Read only a coherent, self-contained packet; missing/damaged bytes miss."""
        try:
            with self._storage():
                packet = _json(self.directory / "gathering.json")
                if packet is None:
                    return None
                data = (self.directory / "gathering.md").read_bytes()
                text = data.decode("utf-8")
                if packet.get("textSha256") != hashlib.sha256(data).hexdigest():
                    return None
                return {**packet, "text": text}
        except (OSError, UnicodeError):
            return None

    def store_gathering(self, packet):
        """Replace the program's one full packet, not a per-focus scratch pointer.

        Both readers and writers hold the storage lock. The content hash makes
        an interrupted two-file replacement an explicit miss, never mixed source
        evidence. Ordinary I/O failures propagate instead of claiming a save.
        """
        data = packet["text"].encode("utf-8")
        metadata = {key: deepcopy(value) for key, value in packet.items() if key != "text"}
        metadata["textSha256"] = hashlib.sha256(data).hexdigest()
        with self._storage():
            mark_files.publish(self.directory / "gathering.md", data)
            _publish_json(self.directory / "gathering.json", metadata)

    def load_thread(self, key):
        """The follow-up selector's last decision for one question's words (its own key), or None."""
        try:
            with self._storage():
                value = (_json(self.directory / "threads.json") or {}).get(key)
                return value if isinstance(value, dict) else None
        except OSError:
            return None

    def save_thread(self, key, decision, now=None):
        """Keep one decision per question's words; decisions idle seven days are dropped on each write."""
        now = time.time() if now is None else now
        with self._storage():
            threads = {name: value for name, value in (_json(self.directory / "threads.json") or {}).items()
                       if isinstance(value, dict) and now - (_number(value.get("at")) or 0) < IDLE_SECONDS}
            threads[key] = {**decision, "at": now}
            _publish_json(self.directory / "threads.json", threads)

    def touch(self, key=None, now=None, claim=False):
        """Record program/packet/display use, then offer one global idle sweep. `claim` (the same words
        asked without --standalone) makes a standalone question's account an ordinary one in Dan's thread."""
        now = time.time() if now is None else now
        with self._storage():
            program = _json(self.directory / "program.json") or {}
            _publish_json(self.directory / "program.json", {**program, "program": self.program_uuid, "lastUseAt": now})
            packet = _json(self.directory / "gathering.json")
            if packet is not None:
                _publish_json(self.directory / "gathering.json", {**packet, "lastUseAt": now})
            entry = self._entry(key) if key is not None else None
            if entry is not None:
                entry = {**entry, "lastUseAt": now}
                if claim:
                    entry.pop("standalone", None)
                _publish_json(self.account_path(key), entry)
        cache_sweep(self.root, self.scratch, now=now)

    def run_path(self, run_id):
        return self.directory / "runs" / run_id

    def load_run(self, run_id):
        try:
            with self._storage():
                return _json(self.run_path(run_id) / "run.json")
        except OSError:
            return None

    def save_run(self, run_id, value):
        with self._storage():
            _publish_json(self.run_path(run_id) / "run.json",
                          {**value, "runId": run_id, "program": self.program_uuid})

    def runs(self):
        try:
            with self._storage():
                return [value for path in sorted((self.directory / "runs").glob("*/run.json"))
                        if (value := _json(path)) is not None]
        except OSError:
            return []


# @beacon[
#   id=oc-view-cache@choose_action,
#   slice_labels=opc-basic,opc-boom,
#   kind=ast,
#   comment=Pure cadence policy: refresh and the failed-attempt hour first, then purpose/policy rebuilds, cold or changed-writer builds, the successful-generation hour, cheap unknown probes, and due updates (a full after three deltas or a day); plan_build then applies the measured budget, and a question (no base) is always a fresh full build. Age or messages alone never spend a call.,
# ]
def choose_action(entry, configuration, probe=None, refresh=False, now=None):
    """Choose work without mutating account, cut, attempt, or successful counters.

    `probe.changed` means changed program records only. Native messages and
    outside dependencies are current context/provenance, not change triggers.
    A `probe` action asks the background owner to establish cheap freshness; it
    is not permission to invent a changed result or start a model full build.
    A `delta` here means "an update is due"; the owner measures the packet and
    plan_build decides whether it really runs as a delta or as a full rebuild
    (a question has no base account, so its due update is always a full build).
    """
    now = time.time() if now is None else now
    entry, probe = entry or {}, probe or {}

    def action(kind, reason, regather=False, next_at=None):
        return {"kind": kind, "reason": reason, "regather": regather, "nextAutomaticAt": next_at}

    if refresh:
        return action("full", "Explicit refresh rebuilds from current sources.", True)

    attempt = entry.get("attempt") or {}
    failed_at = _number(attempt.get("at"))
    failed = attempt.get("state") in {"failed", "refused", "quota-refused", "quota_refused"} or attempt.get("quotaRefused") is True
    if failed and failed_at is not None and now < failed_at + HOUR:
        return action(None, "The latest failed or quota-refused attempt waits one hour before an automatic retry.",
                      next_at=failed_at + HOUR)

    previous = entry.get("configuration") or {}
    policy_changed = (probe.get("policyChanged") is True
                      or (_usable(entry) and previous.get("policy") != configuration.get("policy")))
    if probe.get("purposeChanged") is True:
        return action("full", "The purpose, Brief, or assignment changed; rebuild the source gathering.", True)
    if policy_changed:
        return action("full", "The collection policy changed; rebuild the source gathering.", True)
    if not _usable(entry):
        return action("focus", "The requested account is missing; reuse or supplement the program gathering.")
    if any(previous.get(key) != configuration.get(key) for key in ("model", "effort", "policy")):
        return action("focus", "The requested writer configuration needs its own compatible account.")

    generated_at = _number(entry["account"].get("at"))
    if generated_at is None:
        return action("focus", "The requested account has no usable generation clock; build a compatible account.")
    if now < generated_at + HOUR:
        return action(None, "The account is inside its successful-generation hour; program changes wait.",
                      next_at=generated_at + HOUR)
    if probe.get("changed") is False:
        return action(None, "No new program-record material is eligible; account age alone needs no call.")
    if probe.get("changed") is not True:
        return action("probe", "Program freshness is unknown; establish changes in the background without a speculative model call.")

    # Drift recovery: the next due update after three deltas or a day is a full rebuild.
    if (_number(entry.get("deltaCount")) or 0) >= MAX_DELTAS:
        return action("full", "Three successful deltas have accumulated; the next due update is a full rebuild.", True)
    last_full_at = _number(entry.get("lastFullAt"))
    if last_full_at is not None and now >= last_full_at + DAY:
        return action("full", "The last full account is at least 24 hours old and program records changed.", True)
    return action("delta", "At least one hour has passed and program records changed; an update is due.")


def full_owed(base, configuration, now=None):
    """Why a delta cannot build on this base account (None when it can)."""
    now = time.time() if now is None else now
    if not _usable(base):
        return "There is no base account to build on; this is a full build."
    previous = base.get("configuration") or {}
    if any(previous.get(key) != configuration.get(key) for key in ("model", "effort", "policy")):
        return "The base account was written under another writer or policy; this is a full build."
    if (_number(base.get("deltaCount")) or 0) >= MAX_DELTAS:
        return "The base account already carries three deltas; this is a full rebuild."
    last_full_at = _number(base.get("lastFullAt"))
    if last_full_at is None or now >= last_full_at + DAY:
        return "The base account's last full build is a day old or unknown; this is a full rebuild."
    return None


# @beacon[
#   id=oc-view-cache@plan_build,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Turns a due build into the one actually run from the measured direct prompt: at or under the budget always a full direct build from the whole packet; over it the standing account's due update is a gathered delta on its previous account unless a full is owed, and a question (never given a base) is always a fresh gathered full build.,
# ]
def plan_build(action, *, estimated, base, configuration, forced=False, changes_estimated=None, now=None):
    """Route and kind for one build. `estimated` is the direct prompt in Opus tokens;
    `forced` is --research (dig now: the gatherer even under the budget);
    `base` is the standing account's previous account (a question has none: always a full build);
    `changes_estimated` measures the deterministic changes file since the base's cut."""
    over = forced or (estimated is not None and estimated > BUDGET_TOKENS)

    def plan(kind, route, reason):
        return {"kind": kind, "route": route, "reason": reason, "overBudget": over,
                "estimatedTokens": estimated, "changesEstimatedTokens": changes_estimated}

    if not over:
        return plan("full", "direct", "The whole packet fits the budget; the writer reads all of it with the question.")
    why = "--research digs with the gatherer." if forced and not (estimated or 0) > BUDGET_TOKENS else \
        "The packet is over the budget; the gatherer selects the evidence."
    if (action or {}).get("kind") == "full" or (action or {}).get("regather"):
        return plan("full", "gathered", why + " " + ((action or {}).get("reason") or "A full rebuild is owed."))
    owed = full_owed(base, configuration, now)
    if owed:
        return plan("full", "gathered", why + " " + owed)
    if changes_estimated is None:
        return plan("full", "gathered", why + " The changes since the base could not be measured; this is a full build.")
    if changes_estimated > BUDGET_TOKENS:
        return plan("full", "gathered", why + " The changes since the base are themselves over the budget; this is a full rebuild.")
    return plan("delta", "gathered", why + " A delta: the base account plus what the gatherer selects from the changes since it.")


def _mtime(path):
    try:
        return path.stat().st_mtime
    except OSError:
        return 0


def _last_use(value, path):
    known = _number((value or {}).get("lastUseAt"))
    return known if known is not None else _mtime(path)


def _process_matches(pid, start):
    """Positive Linux process identity, not a possibly recycled PID alone."""
    if pid is None or start is None:
        return False
    try:
        stat = Path(f"/proc/{int(pid)}/stat").read_text(encoding="utf-8")
        fields = stat[stat.rindex(")") + 2:].split()
        return fields[0] != "Z" and fields[19] == str(start)
    except (OSError, ValueError, TypeError, IndexError):
        return False


def _active_receipt(receipt):
    receipt = receipt or {}
    if receipt.get("state") not in TERMINAL and _process_matches(receipt.get("ownerPid"), receipt.get("ownerStart")):
        return True
    return any(isinstance(waiter, dict) and _process_matches(waiter.get("pid"), waiter.get("start"))
               for waiter in receipt.get("waiters", []) or [])


def _remove(path, counts, kind):
    try:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink()
        counts[kind] += 1
    except FileNotFoundError:
        pass
    except OSError:
        counts["errors"] += 1


# @beacon[
#   id=oc-view-cache@cache_sweep,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Silent six-hour flock-and-stamp sweep covers every owned program cache and run scratch after seven idle days (accounts by their own last use, so the follow-up selector sees only questions used within a week); checks stable run locks one at a time and preserves actual fallback active owner or waiter files and their gathering.,
# ]
def cache_sweep(root=None, scratch=None, now=None, force=False):
    """Collect only regenerable files in these two owned roots, never History/APs.

    Program request clocks govern packets, follow-up decisions and terminal/abandoned
    runs. Other account entries use their own request clocks. A held lifetime run lock or
    an exact live owner/waiter witness protects active files and the packet.
    Stable lock inodes are retained and inspected one at a time so cleanup
    neither splits an owner's flock nor holds all historical descriptors.
    """
    root, scratch = Path(ROOT if root is None else root), Path(SCRATCH if scratch is None else scratch)
    now = time.time() if now is None else now
    counts = {"gatherings": 0, "accounts": 0, "threads": 0, "runs": 0, "scratch": 0, "errors": 0}
    try:
        with _flock(root / ".sweep.lock", blocking=False) as fd:
            with os.fdopen(os.dup(fd), "r+b") as stamp:
                fields = stamp.read().decode("ascii", errors="replace").split()
                try:
                    recent = len(fields) == 2 and fields[0] == POLICY and 0 <= now - float(fields[1]) < SWEEP_SECONDS
                except ValueError:
                    recent = False
                if recent and not force:
                    return counts
                stamp.seek(0)
                stamp.write(f"{POLICY} {now}".encode("ascii"))
                stamp.truncate()
                stamp.flush()

            # Include scratch-only receipts when finding active readers. A
            # packet cannot expire just because its active run lost a local
            # receipt but retained the owner/waiter facts in owned scratch.
            scratch_rows = {path.name: _json(path / "run.json") for path in scratch.glob("*")
                            if path.is_dir() and not path.is_symlink()}
            handled_scratch = set()
            program_use = {}
            for directory in sorted(root.iterdir()):
                if not directory.is_dir() or directory.is_symlink() or directory.name.startswith("."):
                    continue
                cache = Cache(directory.name, root, scratch)
                try:
                    with cache.lock(blocking=False), cache._storage(blocking=False):
                        entries = cache._entries()
                        program = _json(directory / "program.json")
                        packet = _json(directory / "gathering.json")
                        uses = [_last_use(program, directory / "program.json")]
                        if packet is not None:
                            uses.append(_last_use(packet, directory / "gathering.json"))
                        uses.extend(_last_use(entry, cache.account_path(key)) for key, entry in entries.items())
                        last_use = max(uses)
                        program_use[directory.name] = last_use
                        idle = now - last_use >= IDLE_SECONDS
                        fallback = _fallback(entries)
                        run_ids = {path.name for path in (directory / "runs").glob("*") if path.is_dir()}
                        run_ids.update(path.stem.removeprefix("run-") for path in (directory / ".locks").glob("run-*.lock"))
                        run_ids.update(run_id for run_id, row in scratch_rows.items()
                                       if row and row.get("program") == directory.name)
                        rows, active = {}, set()
                        for run_id in run_ids:
                            receipt = _json(cache.run_path(run_id) / "run.json")
                            scratch_receipt = scratch_rows.get(run_id)
                            rows[run_id] = receipt or scratch_receipt
                            try:
                                # Inspect one stable lock inode at a time. Old
                                # run locks outlive their files, so retaining
                                # every idle descriptor here would grow with
                                # all previous generations of the program.
                                with cache.lock("run-" + run_id, blocking=False):
                                    pass
                            except BlockingIOError:
                                active.add(run_id)
                            if _active_receipt(receipt) or _active_receipt(scratch_receipt):
                                active.add(run_id)

                        if idle and not active:
                            before = counts["gatherings"]
                            for name in ("gathering.json", "gathering.md"):
                                _remove(directory / name, counts, "gatherings")
                            # Count packets, including a damaged single-file
                            # packet, rather than its component files.
                            counts["gatherings"] = before + int(counts["gatherings"] > before)
                            if (directory / "threads.json").exists():
                                _remove(directory / "threads.json", counts, "threads")
                        if not active:
                            for path in (directory / "accounts").glob("*"):
                                entry = entries.get(path.name)
                                entry_path = path / "entry.json"
                                use_path = entry_path if entry_path.exists() else path
                                if path.name != fallback and now - _last_use(entry, use_path) >= IDLE_SECONDS:
                                    _remove(path, counts, "accounts")
                        for run_id, receipt in rows.items():
                            handled_scratch.add(run_id)
                            run_use = _number((receipt or {}).get("lastUseAt"))
                            if run_id in active or not idle or (run_use is not None and now - run_use < IDLE_SECONDS):
                                continue
                            try:
                                with cache.lock("run-" + run_id, blocking=False):
                                    if _active_receipt(_json(scratch / run_id / "run.json")):
                                        continue
                                    _remove(cache.run_path(run_id), counts, "runs")
                                    _remove(scratch / run_id, counts, "scratch")
                            except BlockingIOError:
                                continue
                except BlockingIOError:
                    # A cache access/claim owns the program now; retain its
                    # scratch as well instead of reconsidering it as orphaned.
                    handled_scratch.update(run_id for run_id, row in scratch_rows.items()
                                           if row and row.get("program") == directory.name)
                    handled_scratch.update(path.name for path in (directory / "runs").glob("*"))
                except OSError:
                    counts["errors"] += 1

            for run_id, receipt in scratch_rows.items():
                if run_id in handled_scratch:
                    continue
                path = scratch / run_id
                use = _last_use(receipt, path)
                if receipt and receipt.get("program") in program_use:
                    use = max(use, program_use[receipt["program"]])
                if now - use < IDLE_SECONDS or _active_receipt(receipt):
                    continue
                try:
                    with ExitStack() as locks:
                        # An orphan may still have a run-local reader lock.
                        if (path / "run.lock").exists():
                            locks.enter_context(_flock(path / "run.lock", blocking=False))
                        _remove(path, counts, "scratch")
                except BlockingIOError:
                    continue
    except BlockingIOError:
        pass  # another checkout already owns this one global sweep
    except OSError:
        counts["errors"] += 1
    return counts
