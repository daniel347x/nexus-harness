"""The one-time, fail-closed W6-Engine-Typed cutover migrator (L7WER9 rev 6 §6.9, Tower B1 & B2).

Phase 1 reads the live external Workflowy sources of every program (root note, ``ConductorState`` and the selected
``StageConfiguration``) and validates them without a single SQLite write. Phase 1.5 fences the finite activation
horizon: the published head must descend from the running code, every active program's OS seal lock is taken in
canonical ascending core order, no process of the closed five-stage admitted-launch cohort may still be able to run a
pre-cutover writer, and the live external sources are re-read so an edit made between preflight and commit (which never
advances ``meta_programs.version``) is caught. Phase 2 commits everything once, inside one ``("meta", "prog")``
transaction: the durable truth tables, the typed projections, the ``prog_records`` authority rows, and the gates.

``--verify`` proves the horizon has really ended before stamping ``engine_typed_verified_at``, and
``--adopt-late-external`` preserves an accepted late external pause or policy instruction via an exact integer
``version`` compare-and-set — never a float timestamp comparison, and never an overwrite.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time
from typing import Any, Iterable, Mapping

from ..prog.store import (ENGINE_TYPED_MIGRATED_KEY, ProgRecords, pause_source_sha256, policy_source_sha256)
from . import index, records, rules
from .policy import _extract_block_status, resolve_policy_docs
import oc_common
import oc_seal
import published_source
import workflowy_read


SAMPLE_SWARM_HANDLE = "[ap:SWSMP1]"          # the mandatory company_restricted seed: never skipped, never defaulted
INACTIVE_STATUSES = ("sealed", "archived", "done")
OPEN_LEG_STATUSES = ("dispatched", "running", "partial", "continues")
CLOSED_LEG_OUTCOMES = {"done": "done", "partial": "partial", "continues": "continues", "abandoned": None}


class TypedMigrationRefused(RuntimeError):
    """An active external source is corrupt, doubled or unreadable: nothing was written."""


class TypedMigrationStaleSnapshot(RuntimeError):
    """An external source or the SQLite baseline moved between preflight and commit: retry, nothing was written."""


class TypedMigrationOldWriterActive(RuntimeError):
    """The published head is unflipped or an admitted pre-cutover writer can still run: nothing was written."""


class TypedMigrationConflict(RuntimeError):
    """A late external instruction competes with a SQLite act after cutover: nothing was written."""


# ------------------------------------------------------------------ git, publication and the admitted-launch cohort

_RUNTIME_COMMIT = re.compile(r"/runtime/opencode-companion/([0-9a-f]{7,40})(?=/|$)")
_OC_SH_NAMES = ("oc.sh",)
_PYTHON_WRITERS = ("oc_pause.py", "oc_policy.py")
_WRITER_VERBS = frozenset({"pause", "policy"})
_ROOM_WRITER_VERBS = frozenset({"policy", "pause", "unpause"})
_ANCESTRY: dict[tuple[str, str, str], bool] = {}


def _repo(repo: Path | None = None) -> Path:
    """The checkout this code runs from (a worktree, the primary checkout, or a published runtime snapshot)."""
    return Path(repo) if repo is not None else Path(__file__).resolve().parents[3]


def _git(repo: Path, *args: str) -> str | None:
    """One git answer from ``repo``, or None when it cannot be asked (never an exception)."""
    try:
        answer = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return answer.stdout.strip() if answer.returncode == 0 else None


def _snapshot_commit(repo: Path) -> str | None:
    """The commit a published runtime snapshot's path names (``/runtime/opencode-companion/<commit>/``), else None."""
    found = _RUNTIME_COMMIT.search(str(repo).replace("\\", "/"))
    return found.group(1) if found else None


def _manifest(root: Path) -> dict[str, Any] | None:
    """A runtime snapshot's published-source manifest, read from the root or its parent; None when neither parses."""
    for candidate in (root / ".published-source.json", root.parent / ".published-source.json"):
        try:
            parsed = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


def _git_repo(root: Path) -> Path | None:
    """The canonical git checkout behind a checkout or a materialized ``.git``-less runtime snapshot, else None."""
    if (root / ".git").exists():
        return root
    identity = published_source.identity_from_file(root)
    if isinstance(identity, dict):
        checkout = identity.get("checkout")
        if isinstance(checkout, str) and checkout and (Path(checkout) / ".git").exists():
            return Path(checkout)
    manifest = _manifest(root)
    for key in ("source_repo", "checkout"):
        value = (manifest or {}).get(key)
        if isinstance(value, str) and value and (Path(value) / ".git").exists():
            return Path(value)
    env_repo = os.environ.get("OC_COMPANION_REPO", "").strip()
    if env_repo and (Path(env_repo) / ".git").exists():
        return Path(env_repo)
    for parent in root.parents:
        if (parent / ".git").exists():
            return parent
    if _snapshot_commit(root) is not None or manifest is not None:
        canonical = published_source.DEFAULT_REPOSITORIES.get("opencode-companion")
        if canonical is not None and (canonical / ".git").exists():
            return canonical
    return None


# @beacon[
#   id=engine-meta@published_head,
#   slice_labels=opc-program-core,opc-engine,
#   kind=ast,
#   comment=The published head this deployment launches from: refs/remotes/origin/main of the canonical checkout behind a worktree or a materialized .git-less runtime snapshot, else the runtime marker's commit; None when neither can be read (a development copy).,
# ]
def published_head(repo: Path | None = None) -> str | None:
    """``refs/remotes/origin/main^{commit}`` of the canonical checkout, else the runtime marker's commit; else None."""
    root = _repo(repo)
    git_root = _git_repo(root)
    if git_root is not None:
        found = _git(git_root, "rev-parse", "--verify", "--quiet", "refs/remotes/origin/main^{commit}")
        if found:
            return found
    manifest = _manifest(root)
    commit = (manifest or {}).get("commit")
    return str(commit) if isinstance(commit, str) and commit else None


def _is_ancestor(repo: Path, ancestor: str, commit: str | None) -> bool:
    """Whether ``ancestor`` is an ancestor of (or equal to) ``commit``; an unknown commit is never a descendant."""
    if not commit:
        return False
    if commit == ancestor:
        return True
    git_root = _git_repo(repo)
    if git_root is None:
        return False
    key = (str(git_root), ancestor, commit)
    if key not in _ANCESTRY:
        _ANCESTRY[key] = _git(git_root, "merge-base", "--is-ancestor", ancestor, commit) is not None
    return _ANCESTRY[key]


# @beacon[
#   id=engine-meta@assert_published_head_descends_from_current_code,
#   slice_labels=opc-program-core,opc-engine,
#   kind=ast,
#   comment=Step A: the deployment monotonicity fact — the published head must descend from the code that is running (the explicit required_ancestor, the runtime snapshot's path/manifest commit, else the checkout's HEAD), so no future source_entry.sh call can resolve a pre-cutover commit. A runtime snapshot that cannot read its commit or published head fails closed; a development copy with no published head and no required ancestor asserts nothing. Refusal raises TypedMigrationOldWriterActive with zero writes.,
# ]
def assert_published_head_descends_from_current_code(required_ancestor: str | None = None,
                                                     repo: Path | None = None) -> bool:
    """Prove the published head is at or past this code; → True, or raise ``TypedMigrationOldWriterActive``."""
    root = _repo(repo)
    git_root = _git_repo(root)
    manifest = _manifest(root)
    in_snapshot = _snapshot_commit(root) is not None or manifest is not None
    ancestor = required_ancestor or _snapshot_commit(root) or (
        str(manifest.get("commit")).strip() if manifest and manifest.get("commit") else None)
    if ancestor is None and git_root is not None:
        ancestor = _git(git_root, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
    head = published_head(root)
    if in_snapshot:
        if not ancestor or not head:
            raise TypedMigrationOldWriterActive(
                f"{root} is a published runtime snapshot whose commit or published head cannot be read: the cutover "
                "horizon cannot be proved closed. Nothing was written.")
    elif ancestor is None or head is None:
        if required_ancestor is not None:
            raise TypedMigrationOldWriterActive(
                f"the published head of {root} cannot be read, so the required ancestor "
                f"{str(required_ancestor)[:12]} cannot be proved an ancestor. Nothing was written.")
        return True
    if _is_ancestor(root, str(ancestor), head):
        return True
    raise TypedMigrationOldWriterActive(
        f"the published head {head[:12]} does not descend from the running code {str(ancestor)[:12]}: a future launch "
        "could still resolve a pre-cutover commit. Publish first, then retry. Nothing was written.")


def _normalized(token: str) -> str:
    """One oc.sh verb token, normalized exactly as ``oc.sh:92`` does (``oc_pause.py`` → ``pause``)."""
    return os.path.basename(token).removesuffix(".py").removeprefix("oc_")


def _oc_writer(tokens: list[str], at: int) -> tuple[str, str] | None:
    """The writer verb an ``oc.sh`` argv names after ``at`` (its first non-flag token), or None."""
    for token in tokens[at + 1:]:
        if token.startswith("-"):
            continue
        verb = _normalized(token)
        if verb in _WRITER_VERBS:
            return verb, token
        if verb == "room" and any(rest in _ROOM_WRITER_VERBS for rest in tokens[at + 2:]):
            return verb, token
        return None
    return None


def _source_entry_target(tokens: list[str], at: int) -> int | None:
    """The index of ``source_entry.sh``'s target entry, skipping its own flags (``:105``→``:162`` hides the commit)."""
    index_ = at + 1
    while index_ < len(tokens):
        token = tokens[index_]
        if token == "--refresh":
            index_ += 1
        elif token == "--refresh-repo":
            index_ += 2
        elif token in ("--python-isolated", "--"):
            index_ += 1
        elif token.startswith("-"):
            index_ += 1
        else:
            return index_
    return None


def _bound_commit(tokens: list[str], repo: Path, ancestor: str) -> str | None:
    """The runtime commit under which this argv runs, when that commit does NOT descend from ``ancestor``."""
    for token in tokens:
        found = _RUNTIME_COMMIT.search(token.replace("\\", "/"))
        if found and not _is_ancestor(repo, ancestor, found.group(1)):
            return found.group(1)
    return None


def _runtime_descends(tokens: list[str], repo: Path, ancestor: str) -> bool:
    """Whether every runtime snapshot the argv names descends from ``ancestor`` (a plain checkout names none)."""
    found = [_RUNTIME_COMMIT.search(token.replace("\\", "/")) for token in tokens]
    commits = [match.group(1) for match in found if match]
    return bool(commits) and all(_is_ancestor(repo, ancestor, commit) for commit in commits)


# @beacon[
#   id=engine-meta@active_old_writers,
#   slice_labels=opc-program-core,opc-engine,
#   kind=ast,
#   comment=The closed five-stage admitted-launch cohort of pre-cutover pause/policy writers, read from real /proc entries (same real UID as this process, never os.getpid(), failing closed on EACCES or an unreadable /proc root): unbound oc.sh with a writer verb, any source_entry.sh whose target entry is a writer (its cmdline hides the commit), a bound pre-cutover oc.sh, a direct or old-snapshot Python writer, and an unrestarted pre-cutover Manager App. The horizon is required_ancestor, else the published head source_entry.sh itself resolves (HEAD of the canonical checkout behind a runtime snapshot).,
# ]
def active_old_writers(proc_root: str | Path = "/proc", required_ancestor: str | None = None,
                       repo: Path | None = None) -> list[dict[str, Any]]:
    """Every live process that could still run a pre-cutover pause/policy writer; → the matches (empty is clean)."""
    root = _repo(repo)
    git_root = _git_repo(root)
    ancestor = required_ancestor or published_head(root) or (
        _git(git_root, "rev-parse", "HEAD") if git_root is not None else None)
    if not ancestor:
        raise TypedMigrationOldWriterActive("no published head to compare against: refusing to guess the cutover "
                                           "horizon. Nothing was written.")
    base = Path(proc_root)
    try:
        entries = sorted((entry for entry in base.iterdir() if entry.name.isdigit()), key=lambda e: int(e.name))
    except OSError as error:
        raise TypedMigrationOldWriterActive(
            f"{base} is unreadable ({error.strerror or error}): the admitted-launch cohort cannot be proved empty, so "
            "the cutover refuses. Nothing was written.") from None
    uid = os.getuid() if hasattr(os, "getuid") else None
    found: list[dict[str, Any]] = []
    for entry in entries:
        pid = int(entry.name)
        if pid == os.getpid():
            continue
        try:
            status = (entry / "status").read_text(encoding="utf-8", errors="replace")
            if uid is not None:
                match = re.search(r"^Uid:\s+(\d+)", status, flags=re.M)
                if match is None or int(match.group(1)) != uid:
                    continue
            argv = [part.decode("utf-8", "replace")
                    for part in (entry / "cmdline").read_bytes().split(b"\0") if part]
            try:
                cwd = os.readlink(entry / "cwd")
            except PermissionError:
                # A non-dumpable process (systemd --user) hides its cwd. Only the Manager App stage reads cwd:
                # an argv naming no server.py cannot be that stage, so the other four stages decide it from argv.
                if any(os.path.basename(token) == "server.py" for token in argv):
                    raise
                cwd = ""
        except (FileNotFoundError, ProcessLookupError, NotADirectoryError, OSError) as error:
            if isinstance(error, PermissionError):
                raise TypedMigrationOldWriterActive(
                    f"/proc/{pid} is unreadable ({error.strerror or error}): the cohort cannot be proved empty, so "
                    "the cutover refuses. Nothing was written.") from None
            continue
        if not argv:
            continue
        stage = _cohort_stage(argv, cwd, root, str(ancestor))
        if stage:
            found.append({"pid": pid, "stage": stage, "argv": argv, "cwd": cwd})
    return found


def _cohort_stage(argv: list[str], cwd: str, repo: Path, ancestor: str) -> str | None:
    """Which of the five admitted-launch stages this argv belongs to, or None."""
    names = [os.path.basename(token) for token in argv]
    for at, name in enumerate(names):
        if name in _OC_SH_NAMES:
            if not _RUNTIME_COMMIT.search(argv[at].replace("\\", "/")) and _oc_writer(argv, at):
                return "stage1_unbound_oc_sh"           # oc.sh:1-81, before it binds or materializes its target
        if name == "source_entry.sh":
            target = _source_entry_target(argv, at)
            if target is not None:
                entry = os.path.basename(argv[target])
                rest = argv[target + 1:]
                if entry in _OC_SH_NAMES and _oc_writer(argv, target):
                    return "stage2_source_entry"
                if entry in _PYTHON_WRITERS:
                    return "stage2_source_entry"
                if entry == "oc_room.py" and "policy" in rest:
                    return "stage2_source_entry"
                if entry in ("start.sh", "server.py"):
                    return "stage2_source_entry"
        if name in _OC_SH_NAMES and _bound_commit(argv, repo, ancestor) and _oc_writer(argv, at):
            return "stage3_bound_old_oc_sh"             # oc.sh:22-214, its .published-source.json skip
        if name in _PYTHON_WRITERS and not _runtime_descends(argv, repo, ancestor):
            return "stage4_old_snapshot_writer"
        if name == "oc_room.py" and "policy" in argv and not _runtime_descends(argv, repo, ancestor):
            return "stage4_old_snapshot_writer"
    for at, name in enumerate(names):
        app = name == "server.py" and (
            os.path.basename(cwd.rstrip("/")) == "transcription-pane"
            or "transcription-pane" in argv[at].replace("\\", "/"))
        if app and not _runtime_descends(argv, repo, ancestor):
            return "stage5_pre_w6_manager_app"          # seal_queue.py:51-52 binds a runtime oc.sh directly
    return None


# ------------------------------------------------------------------ OS locks and the live external read

@contextlib.contextmanager
def program_locks(cores: Iterable[str]):
    """Hold every named program's seal lock in canonical ascending ``core`` order for the whole block."""
    ordered = sorted({str(core) for core in cores if core})
    if not ordered:
        yield
        return
    loop = asyncio.new_event_loop()
    held: list[Any] = []
    try:
        for core in ordered:
            lock = oc_seal.program_lock(core)
            loop.run_until_complete(lock.__aenter__())
            held.append(lock)
        yield
    finally:
        for lock in reversed(held):
            loop.run_until_complete(lock.__aexit__(None, None, None))
        loop.close()


def _feed(records_feed=None, wf=None, meta=None):
    """The one live external read seam: the caller's records feed, the Meta's records port, else the Workflowy adapter."""
    if records_feed is not None:
        return records_feed
    port = ((getattr(meta, "feeds", None) or {}).get("records")) if meta is not None else None
    if port is not None:
        return port
    if wf is not None and hasattr(wf, "root"):
        return wf
    from .feeds import WorkflowyRecords

    return WorkflowyRecords()


def _core(handle: str) -> str:
    """A program handle's bare core, exactly as the seal lock files name it."""
    return str(handle)[4:-1] if str(handle).startswith("[ap:") and str(handle).endswith("]") else str(handle)


def _note(feed, handle: str) -> tuple[str | None, str | None]:
    """One live authored note and its node UUID; ``(None, None)`` when the node is definitively absent."""
    try:
        root = feed.root(handle)
    except Exception as error:  # noqa: BLE001 — an unreadable source is a typed refusal, never a silent default
        return None, f"{type(error).__name__}: {error}"
    if not root:
        return None, None
    return str(root.get("note") or ""), None


def _external(feed, handle: str, row: Mapping[str, Any]) -> dict[str, Any]:
    """Read and resolve one program's live external sources into the facts the cutover writes.

    A ``malformed`` reason is a corrupted or doubled external block (an active program refuses, a sealed one warns);
    ``absent`` says the root could not be read at all.
    """
    note, error = _note(feed, handle)
    if note is None:
        return {"handle": handle, "absent": True, "malformed": error or "root note is missing"}
    quick = oc_common.quick_policy(note)
    kind = "quick" if quick is not None else (row.get("kind") if row.get("kind") in ("quick", "full") else "full")
    pause = rules.pause_record(note)
    malformed = None
    if isinstance(pause, dict) and pause.get("problem"):
        malformed = f"program_pause {pause['problem']}"
    status, interface = _extract_block_status(note, "program_interface")
    interface = (interface or {}).get("program_interface") if status == "ok" else None
    state_handle = None
    state_note = None
    stage_handle = None
    stage_note = None
    if kind == "full":
        state_handle = str((interface or {}).get("state") or "") or None
        if state_handle:
            state_note, state_error = _note(feed, state_handle)
            if state_note is None:
                malformed = malformed or f"ConductorState {state_handle} is missing ({state_error or 'no note'})"
        pointer = None
        if state_note is not None:
            state_status, state_doc = _extract_block_status(state_note, "conductor_state")
            if state_status == "unparseable":
                malformed = malformed or f"ConductorState {state_handle} does not parse as YAML"
            elif state_status == "ok" and isinstance(state_doc, dict):
                inner = state_doc.get("conductor_state")
                pointer = inner.get("stage_configuration") if isinstance(inner, dict) else None
        stage_handle = str(pointer or "") or None
        if stage_handle and stage_handle != handle:
            stage_note, stage_error = _note(feed, stage_handle)
            if stage_note is None:
                malformed = malformed or f"StageConfiguration {stage_handle} is missing ({stage_error or 'no note'})"
    reading = resolve_policy_docs(program_handle=handle, root_note=note, kind_hint=kind,
                                  conductor_state_doc=({"conductor_state": {"stage_configuration": stage_handle}}
                                                       if stage_handle else None),
                                  stage_config_handle=stage_handle, stage_config_note=stage_note)
    if reading.get("policy_coverage") in ("stage_config_unparseable", "stage_config_missing") and malformed is None:
        malformed = str(reading.get("policy_last_error") or "policy is unreadable")
    return {
        "handle": handle,
        "absent": False,
        "kind": reading.get("kind") or kind,
        "pause": pause if isinstance(pause, dict) and not pause.get("problem") else None,
        "pause_sha256": pause_source_sha256(note),
        "policy_sha256": policy_source_sha256(note, state_note, reading.get("stage_config_handle"), stage_note),
        "policy": dict(reading.get("policy") or {}),
        "policy_source": reading.get("policy_source") or "root_policy",
        "stage_config_handle": reading.get("stage_config_handle"),
        "superseded_root_policy": int(reading.get("superseded_root_policy") or 0),
        "typed": _typed_pointers(interface or {}),
        "malformed": malformed,
    }


def _typed_pointers(interface: Mapping[str, Any]) -> dict[str, Any]:
    """The ``program_interface`` block's typed pointers, each only when it is really a handle of that shape."""
    def ap(key):
        value = interface.get(key)
        return str(value) if isinstance(value, str) and re.fullmatch(r"\[ap:[A-Za-z0-9]{2,}\]", value) else None

    def uuid(key):
        value = interface.get(key)
        return str(value) if isinstance(value, str) and re.fullmatch(r"[0-9a-fA-F-]{8,36}", value) else None

    return {"job_ap": ap("job_ap"), "skyview_ap": ap("skyview_ap"), "brief_ap": ap("brief_ap"),
            "project_map_ap": ap("project_map_ap"), "card_node_uuid": uuid("card_node_uuid"),
            "working_notes_uuid": uuid("working_notes_uuid")}


def _external_sha256(facts: Mapping[str, Any]) -> str:
    """One program's canonical external-source digest: both source digests together, order independent."""
    payload = {"pause_sha256": facts.get("pause_sha256"), "policy_sha256": facts.get("policy_sha256")}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


# ------------------------------------------------------------------ reading the store's own state

def _baseline(source) -> dict[str, list[Any]]:
    """Every indexed program's SQLite freshness tuple: the baseline Phase 2 re-checks inside BEGIN IMMEDIATE."""
    if hasattr(source, "execute"):
        rows = [dict(row) for row in source.execute("SELECT * FROM meta_programs ORDER BY handle").fetchall()]
    else:
        rows = index.programs(source)
    out = {}
    for row in rows:
        out[row["handle"]] = [row.get("version"), row.get("updated_at"), row.get("policy_revision"),
                              row.get("policy_as_of")]
    return out


def _active(store, row: Mapping[str, Any]) -> bool:
    """Whether a program is active: Sample Swarm always; never one archived out of Workflowy; else a non-inactive
    status, or a leg or Conductor tenure still open (an ended tenure does not count)."""
    handle = row["handle"]
    if handle == SAMPLE_SWARM_HANDLE:
        return True
    # Stopgap (Dan, 12-12): the archive banner stored as the program's name is the only archived-out-of-Workflowy
    # signal meta_programs carries today. Prose must not define state: a typed archived fact replaces this test.
    if workflowy_read.is_archive_banner(str(row.get("name") or "")):
        return False
    if str(row.get("status") or "") not in INACTIVE_STATUSES:
        return True
    open_legs = [leg for leg in index.legs(store, handle) if leg.get("status") in OPEN_LEG_STATUSES]
    open_tenures = [t for t in index.tenures_for(store, handle) if t.get("tenure_state") == "open"]
    return bool(open_legs or open_tenures)


def _closed_legs(store, handle: str, *, meta, now: float) -> list[dict[str, Any]]:
    """Closed legs plus running marked legs with complete, non-empty all-closed session cohorts."""
    out = []
    for leg in index.legs(store, handle):
        status = leg.get("status")
        settled = False
        on = []
        if status == "running" and leg.get("marker") is not None:
            on = meta._on_socket(leg["socket"])
            settled = meta._historical_closed(on)
            if settled:
                status, _heading = rules.marker_status(leg["marker"])
        if status not in CLOSED_LEG_OUTCOMES:
            continue
        current = rules.current_episode(on)
        durable = records.leg_landing(store, leg["socket"])
        out.append({"socket": leg["socket"], "program": handle, "status": status,
                    "outcome": CLOSED_LEG_OUTCOMES[status], "landing_source": "legacy_heading",
                    "landing_seq": int(durable["landing_seq"]) + 1 if durable else 1,
                    "landing_heading_line": leg.get("landing_heading_line"),
                    "landing_heading_text": leg.get("landing_heading_text") or leg.get("heading"),
                    "human_ap": leg.get("human_ap"),
                    "result_execution_id": (current[0] if current else leg.get("execution_id")),
                    "result_input_uuid": (current[1] if current else leg.get("message_uuid")),
                    "note_revision": leg.get("note_revision"), "episode_settled": int(settled),
                    "landed_at": now if settled else leg.get("landed_at")})
    return out


def _heads(store) -> list[dict[str, Any]]:
    """The programs the cutover considers: every indexed row, with Sample Swarm always present."""
    rows = {row["handle"]: row for row in index.programs(store)}
    rows.setdefault(SAMPLE_SWARM_HANDLE, {"handle": SAMPLE_SWARM_HANDLE, "core": _core(SAMPLE_SWARM_HANDLE),
                                          "kind": "quick", "status": "running", "version": 0})
    return [rows[handle] for handle in sorted(rows)]


def _now(now: float | None, clock) -> float:
    if now is not None:
        return float(now)
    return float(clock() if clock is not None else time.time())


# ------------------------------------------------------------------ Phase 1: the read-only preflight

# @beacon[
#   id=engine-meta@plan_typed_migration,
#   slice_labels=opc-program-core,opc-engine,
#   kind=ast,
#   comment=Read-only cutover preflight captures live external policy/pause digests freshness baseline and legacy landings; historical running marked legs qualify only with complete non-empty all-closed session cohorts through Meta's shared gate. Corrupt active sources refuse while sealed sources warn; no writes.,
# ]
def plan_typed_migration(store, *, meta=None, records_feed=None, wf=None, now=None, clock=None) -> dict:
    """Capture ONE coherent preflight snapshot; → the plan (pure data, JSON-safe) with zero SQLite writes."""
    stamp = _now(now, clock)
    feed = _feed(records_feed, wf, meta)
    if meta is None:
        from . import Meta
        meta = Meta(store, None, clock=lambda: stamp)
    programs: dict[str, dict[str, Any]] = {}
    skipped: list[dict[str, Any]] = []
    for row in _heads(store):
        handle = row["handle"]
        active = _active(store, row)
        facts = _external(feed, handle, row)
        if facts.get("absent"):
            if active:
                raise TypedMigrationRefused(
                    f"{handle}: the live external root cannot be read ({facts['malformed']}): refusing to migrate an "
                    "active program from a guess. Nothing was written.")
            skipped.append({"handle": handle, "why": str(facts["malformed"]), "reason": "legacy_yaml_malformed"})
            continue
        if facts.get("malformed"):
            if active:
                raise TypedMigrationRefused(
                    f"{handle}: live external source is corrupt ({facts['malformed']}): refusing to migrate an "
                    "active program. Nothing was written.")
            skipped.append({"handle": handle, "why": str(facts["malformed"]), "reason": "legacy_yaml_malformed"})
            continue
        facts.update({"active": active, "status": row.get("status"), "kind": facts.get("kind") or row.get("kind"),
                      "root_id": row.get("root_id"), "core": row.get("core") or _core(handle),
                      "external_sha256": _external_sha256(facts),
                      "legs": _closed_legs(store, handle, meta=meta, now=stamp)})
        programs[handle] = facts
    if SAMPLE_SWARM_HANDLE not in programs:
        raise TypedMigrationRefused(
            f"{SAMPLE_SWARM_HANDLE} (Sample Swarm) is not in the migrated set: the mandatory company_restricted seed "
            "can never be skipped or defaulted. Nothing was written.")
    baseline = _baseline(store)   # every indexed program, so a late writer anywhere aborts the commit
    payload = {"at": stamp, "programs": programs, "baseline": baseline, "skipped_sealed_malformed": skipped}
    snapshot = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
                              .encode("utf-8")).hexdigest()
    return {"generation": snapshot, "snapshot_sha256": snapshot, "at": stamp, "active": sorted(
        handle for handle, facts in programs.items() if facts["active"]), "programs": programs,
        "baseline": payload["baseline"], "skipped_sealed_malformed": skipped,
        "already_migrated": ProgRecords.engine_typed_migrated_at(store) is not None}


def _reread(store, feed, plan: Mapping[str, Any], *, what: str = "external") -> dict[str, dict[str, Any]]:
    """Re-read every program's live external source and prove it still hashes to the plan's digest."""
    moved = []
    now = {}
    for handle, facts in plan["programs"].items():
        fresh = _external(feed, handle, {"handle": handle, "kind": facts.get("kind")})
        digest = _external_sha256(fresh) if not fresh.get("absent") else None
        now[handle] = fresh
        if digest != facts.get("external_sha256"):
            moved.append(handle)
    if moved:
        raise TypedMigrationStaleSnapshot(
            f"the live {what} source moved after preflight for {', '.join(sorted(moved))} (an old writer's accepted "
            "edit does not advance meta_programs.version): retry and it is captured. Nothing was written.")
    return now


# ------------------------------------------------------------------ Phase 2: the ONE atomic commit

def _gate(store) -> float | None:
    """``prog_meta['engine_typed_migrated_at']`` read straight from the store (never a cached value)."""
    try:
        rows = store.read("SELECT value FROM prog_meta WHERE key=?", (ENGINE_TYPED_MIGRATED_KEY,))
    except Exception:  # noqa: BLE001 — an absent prog_meta is simply "not migrated"
        return None
    try:
        return float(rows[0][0]) if rows else None
    except (TypeError, ValueError):
        return None


def _truth_row(handle: str, facts: Mapping[str, Any], stamp: float) -> dict[str, Any]:
    """One durable ``meta_program_truth`` row: Sample Swarm is the mandatory company_restricted seed."""
    typed = dict(facts.get("typed") or {})
    return {"handle": handle, "core": facts.get("core") or _core(handle), "root_id": facts.get("root_id"),
            "kind": facts.get("kind"), "sensitivity_class": ("company_restricted"
                                                             if handle == SAMPLE_SWARM_HANDLE else "standard"),
            **typed, "source_commit": None, "version": 1, "updated_at": stamp}


def _pause_record(facts: Mapping[str, Any]) -> dict[str, Any] | None:
    """The external pause record in ``meta_programs.records['pause']``'s shape (rules.pause_now's own input)."""
    pause = facts.get("pause")
    if not isinstance(pause, dict):
        return None
    return {key: pause.get(key) for key in rules.PAUSE_KEYS}


def _write_pause(tx, prog: ProgRecords, handle: str, facts: Mapping[str, Any], stamp: float) -> int | None:
    """Write the typed pause authority from the external record; → the row's committed version (None if unpaused)."""
    pause = facts.get("pause")
    if not isinstance(pause, dict):
        return None
    pause_sha = facts.get("pause_sha256")
    row = prog.set_pause(handle, by=str(pause.get("by") or "Dan"), via=str(pause.get("via") or "cli"),
                         paused_at=pause.get("paused_at"), why=pause.get("why"), ref=pause.get("ref"),
                         until=pause.get("until"), mirror_sha256=pause_sha, tx=tx)
    if pause.get("unpaused_at") is not None:
        row = prog.clear_pause(handle, by=str(pause.get("unpaused_by") or "Dan"),
                               via=str(pause.get("unpaused_via") or "cli"), unpaused_at=pause.get("unpaused_at"),
                               mirror_sha256=pause_sha, tx=tx)
    return int(row.version)


def _project_program(tx, handle: str, facts: Mapping[str, Any], stamp: float,
                     existing: Mapping[str, Any] | None) -> None:
    """Project one program's typed row (and its pause record) so pre-P7 readers answer from the index."""
    row = dict(existing or {"handle": handle, "core": facts.get("core"), "kind": facts.get("kind"), "version": 1})
    row["handle"] = handle
    row["kind"] = facts.get("kind") or row.get("kind")
    row["status"] = row.get("status") or facts.get("status")
    row["updated_at"] = row.get("updated_at") or stamp
    held = dict(row.get("records") or {})
    pause = _pause_record(facts)
    if pause is not None:
        held["pause"] = pause
    else:
        held.pop("pause", None)
    row["records"] = held
    index.put_program(tx, row)


def apply_typed_migration(store, *, plan=None, meta=None, records_feed=None, wf=None, proc_root: str | Path = "/proc",
                          required_ancestor: str | None = None, now=None, clock=None) -> dict:
    """Run the one-time cutover: Phase 1 preflight, the Phase 1.5 fence, then ONE atomic ``("meta", "prog")`` commit."""
    stamp = _now(now, clock)
    already = _gate(store)
    if already is not None:
        return {"already_migrated": True, "migrated_at": already}
    feed = _feed(records_feed, wf, meta)
    if meta is None:
        from . import Meta
        meta = Meta(store, None, clock=lambda: stamp)
    plan = plan_typed_migration(store, meta=meta, records_feed=feed, now=stamp, clock=clock) if plan is None else plan
    assert_published_head_descends_from_current_code(required_ancestor)
    active = list(plan["active"])
    with program_locks(_core(handle) for handle in active):
        writers = active_old_writers(proc_root, required_ancestor)
        if writers:
            raise TypedMigrationOldWriterActive(
                "an admitted pre-cutover writer can still run ("
                + "; ".join(f"pid {item['pid']} {item['stage']}" for item in writers)
                + "): retry once it has exited. Nothing was written.")
        _reread(store, feed, plan)
        ProgRecords.ensure(store)
        records.ensure(store)
        index.ensure(store)
        with store.write(("meta", "prog")) as tx:
            committed = tx.execute("SELECT value FROM prog_meta WHERE key=?", (ENGINE_TYPED_MIGRATED_KEY,)).fetchone()
            if committed is not None:
                return {"already_migrated": True, "migrated_at": float(committed[0])}
            if _baseline(tx) != plan["baseline"]:
                raise TypedMigrationStaleSnapshot(
                    "meta_programs moved after preflight (a late old oc_policy reached the index): retry. Nothing was "
                    "written.")
            prog = ProgRecords(store, clock=lambda: stamp)
            existing = {row["handle"]: row for row in index.programs(store)}
            digests: dict[str, dict[str, Any]] = {}
            for handle, facts in plan["programs"].items():
                records.put_program_truth(tx, _truth_row(handle, facts, stamp))
                _project_program(tx, handle, facts, stamp, existing.get(handle))
                config = prog.set_program_config(
                    handle, kind=str(facts.get("kind") or "quick"),
                    stage_config_handle=facts.get("stage_config_handle"),
                    policy_source=str(facts.get("policy_source") or "root_policy"),
                    policy=dict(facts.get("policy") or {}),
                    superseded_root_policy=int(facts.get("superseded_root_policy") or 0),
                    mirror_sha256=facts.get("policy_sha256"), tx=tx)
                # Re-evaluate the session cohort under BEGIN IMMEDIATE, never settling a newly open session
                # from Phase 1's older observation. The four running-cohort predicates remain mandatory here.
                current_legs = {leg["socket"]: leg for leg in _closed_legs(store, handle, meta=meta, now=stamp)}
                for planned_leg in facts.get("legs") or ():
                    leg = current_legs.get(planned_leg["socket"])
                    if leg is None:
                        continue
                    records.put_leg_landing(tx, {**leg, "updated_at": stamp})
                    indexed = index.leg(store, leg["socket"])
                    if indexed is not None:
                        index.put_leg(tx, indexed)
                if facts["active"]:
                    digests[handle] = {
                        "pause_sha256": facts.get("pause_sha256"),
                        "pause_cutover_version": _write_pause(tx, prog, handle, facts, stamp),
                        "policy_sha256": facts.get("policy_sha256"),
                        "policy_cutover_version": int(config.version),
                        "external_sha256": facts.get("external_sha256"),
                    }
            prog.mark_engine_typed_migrated(at=stamp, generation=str(plan["snapshot_sha256"]),
                                            cutover_digests=digests, tx=tx)
            index.advance(tx, index.LISTING_PROGRAMS, now=stamp)
            index.advance(tx, index.LISTING_SESSIONS, now=stamp)
    return {"applied": True, "migrated_at": stamp, "generation": plan["snapshot_sha256"],
            "programs": sorted(plan["programs"]), "active": sorted(active),
            "skipped_sealed_malformed": plan.get("skipped_sealed_malformed") or [],
            "cutover_digests": {handle: {"pause_cutover_version": value["pause_cutover_version"],
                                         "policy_cutover_version": value["policy_cutover_version"]}
                                for handle, value in (digests or {}).items()}}


# ------------------------------------------------------------------ the verified horizon

def _sqlite_invariants(store, plan: Mapping[str, Any]) -> list[str]:
    """Every SQLite fact ``--verify`` insists on before the rollout horizon can be declared closed."""
    problems: list[str] = []
    if _gate(store) is None:
        problems.append(f"prog_meta[{ENGINE_TYPED_MIGRATED_KEY!r}] is unset")
    signal = records.program_truth(store, SAMPLE_SWARM_HANDLE)
    if not signal or signal.get("sensitivity_class") != "company_restricted":
        problems.append(f"{SAMPLE_SWARM_HANDLE} is not seeded company_restricted in meta_program_truth")
    retired = ("sessions.version", "index.identity", "listing.programs", "listing.sessions", "program_summaries",
               "holds", "seatbases")
    held = store.read("SELECT feed FROM meta_cursors WHERE feed IN (" + ",".join("?" for _ in retired) + ")",
                      retired)
    if held:
        problems.append("meta_cursors still holds retired singleton feeds: " + ", ".join(row["feed"] for row in held))
    if store.table_exists("seats_deliveries"):
        problems.append("seats_deliveries was resurrected")
    for handle in plan["active"]:
        if ProgRecords.program_config(store, handle) is None:
            problems.append(f"{handle} has no active program_config row")
    return problems


# @beacon[
#   id=engine-meta@verify_typed_migration,
#   slice_labels=opc-program-core,opc-engine,
#   kind=ast,
#   comment=The post-cutover closure gate: Step A' published-head monotonicity, B' sorted seal locks, C' the empty five-stage admitted-launch cohort, the SQLite invariants (gate, Sample Swarm company_restricted, zero retired cursors, zero seats_deliveries, active program_config rows) and D' the live external re-read against the recorded mirror/cutover digests. Anything late returns verified false with the late writes listed and leaves engine_typed_verified_at NULL; only a 100% clean pass stamps it inside one prog write before the locks release.,
# ]
def verify_typed_migration(store, *, meta=None, records_feed=None, wf=None, proc_root: str | Path = "/proc",
                           required_ancestor: str | None = None, now=None, clock=None) -> dict:
    """Prove the rollout horizon ended and the external sources converged; → the verdict (stamps only when clean)."""
    stamp = _now(now, clock)
    feed = _feed(records_feed, wf, meta)
    assert_published_head_descends_from_current_code(required_ancestor)
    active = sorted(row["handle"] for row in _heads(store) if _active(store, row))
    plan = {"active": active}
    cutover = ProgRecords.cutover_digests(store)
    late: list[dict[str, Any]] = []
    with program_locks(_core(handle) for handle in active):
        writers = active_old_writers(proc_root, required_ancestor)
        if writers:
            raise TypedMigrationOldWriterActive(
                "an admitted pre-cutover writer can still run ("
                + "; ".join(f"pid {item['pid']} {item['stage']}" for item in writers)
                + "): the rollout horizon has not ended. Nothing was written.")
        problems = _sqlite_invariants(store, plan)
        for handle in active:
            facts = _external(feed, handle, {"handle": handle})
            if facts.get("absent"):
                late.append({"program": handle, "kind": "external", "why": "the live root cannot be read"})
                continue
            for kind, column, mirror in (("pause", "pause_sha256", "pause"),
                                         ("policy", "policy_sha256", "program_config")):
                expected = ProgRecords.mirror_digest(store, handle, mirror) or (cutover.get(handle) or {}).get(column)
                if expected and facts.get(column) != expected:
                    late.append({"program": handle, "kind": kind, "expected_sha256": expected,
                                 "live_sha256": facts.get(column),
                                 "why": "the live Workflowy source changed after the cutover/its last mirror"})
        if problems or late:
            return {"verified": False, "late_external_writes": late, "problems": problems,
                    "verified_at": None}
        ProgRecords(store, clock=lambda: stamp).mark_engine_typed_verified(at=stamp)
    return {"verified": True, "verified_at": stamp, "late_external_writes": [], "problems": []}


# @beacon[
#   id=engine-meta@adopt_late_external_writes,
#   slice_labels=opc-program-core,opc-engine,
#   kind=ast,
#   comment=Preserve an accepted late old-writer pause or policy instruction: under the sorted seal locks and one live external re-read, compares the exact INTEGER version of the current prog_records row with the cutover digest and adopts an unconflicted edit through set_pause/clear_pause/set_program_config(expected_version, mirror_sha256) plus the updated cutover digests in the SAME transaction. A moved row is TypedMigrationConflict (exit 6) and malformed YAML TypedMigrationRefused (exit 3), both with zero writes.,
# ]
def adopt_late_external_writes(store, *, meta=None, records_feed=None, wf=None, now=None, clock=None) -> dict:
    """Adopt a late external pause/policy under an exact integer version CAS; → the adopted programs."""
    stamp = _now(now, clock)
    feed = _feed(records_feed, wf, meta)
    active = sorted(handle for handle, row in ((row["handle"], row) for row in _heads(store)) if _active(store, row))
    cutover = dict(ProgRecords.cutover_digests(store))
    adopted: list[dict[str, Any]] = []
    with program_locks(_core(handle) for handle in active):
        live = {}
        for handle in active:
            facts = _external(feed, handle, {"handle": handle, "kind": None})
            if facts.get("malformed"):
                raise TypedMigrationRefused(
                    f"{handle}: live external source is corrupt ({facts['malformed']}): refusing to adopt it. "
                    "Nothing was written.")
            live[handle] = facts
        prog = ProgRecords(store, clock=lambda: stamp)
        with store.write(("meta", "prog")) as tx:
            for handle in active:
                facts, digests = live[handle], dict(cutover.get(handle) or {})
                if not digests:
                    continue
                pause_row = ProgRecords.pause(store, handle)
                pause_version = digests.get("pause_cutover_version")
                pause_mirror = ProgRecords.mirror_digest(store, handle, "pause")
                if facts.get("pause_sha256") != (pause_mirror or digests.get("pause_sha256")):
                    if not (pause_row is None and pause_version is None) and (
                            pause_row is None or pause_version is None or int(pause_row.version) != int(pause_version)):
                        raise TypedMigrationConflict(
                            f"{handle} pause: SQLite holds "
                            f"{'no row' if pause_row is None else 'version ' + str(pause_row.version)} but the cutover "
                            f"recorded {'no row' if pause_version is None else 'version ' + str(pause_version)}: a "
                            "competing act, not a late external edit. Nothing was written.")
                    if facts.get("pause") is None:
                        if pause_row is not None:
                            cleared = prog.clear_pause(handle, by="Dan", via="cli", mirror_sha256=facts["pause_sha256"],
                                                       expected_version=pause_version, tx=tx)
                            pause_version = int(cleared.version)
                    else:
                        pause_version = _write_pause(tx, prog, handle, facts, stamp)
                    digests.update(pause_sha256=facts.get("pause_sha256"), pause_cutover_version=pause_version)
                    adopted.append({"program": handle, "kind": "pause"})
                config = ProgRecords.program_config(store, handle)
                policy_version = digests.get("policy_cutover_version")
                policy_mirror = ProgRecords.mirror_digest(store, handle, "program_config")
                if facts.get("policy_sha256") != (policy_mirror or digests.get("policy_sha256")):
                    if config is None or policy_version is None or int(config.version) != int(policy_version):
                        raise TypedMigrationConflict(
                            f"{handle} policy: SQLite holds "
                            f"{'no row' if config is None else 'version ' + str(config.version)} but the cutover "
                            f"recorded {'no row' if policy_version is None else 'version ' + str(policy_version)}: a "
                            "competing act, not a late external edit. Nothing was written.")
                    updated = prog.set_program_config(
                        handle, kind=str(facts.get("kind") or "full"),
                        stage_config_handle=facts.get("stage_config_handle"),
                        policy_source=str(facts.get("policy_source") or "root_policy"),
                        policy=dict(facts.get("policy") or {}),
                        superseded_root_policy=int(facts.get("superseded_root_policy") or 0),
                        mirror_sha256=facts.get("policy_sha256"), expected_version=policy_version, tx=tx)
                    digests.update(policy_sha256=facts.get("policy_sha256"),
                                   policy_cutover_version=int(updated.version))
                    adopted.append({"program": handle, "kind": "policy"})
                if any(item["program"] == handle for item in adopted):
                    row = index.program(store, handle) or {"handle": handle}
                    _project_program(tx, handle, facts, stamp, row)
                cutover[handle] = digests
            if adopted:
                prog.set_cutover_digests(cutover, tx=tx)
    return {"adopted": adopted, "adopted_at": stamp, "programs": sorted({item["program"] for item in adopted})}
