#!/usr/bin/env python3
"""Refresh a Cartographer map from its successful mark through main (Unit 4 4g, U4-P15/U4-P17).

    oc.sh map_refresh "<FOLDER node uuid | [ap:X]>" --mode folder
        [--repo-path PATH] [--no-probe] [--expect-symbol NAME] [--timeout 600] [--poll 15] [--dry-run] [--no-notify]

Resolves the target FOLDER node through the Workflowy daemon (`node.resolve` / `node.read`),
plans the git range from `refreshed_through` to `main` via `plan_range`, launches at most one
keyed `beacon.map.refresh` job, parses daemon replies strictly as JSON, observes exact `job_id`
progress via `system.job.status` and sentinel readiness via `beacon.resolve`, advances the fixed
mark file ONLY on `status == "completed"` with a resolved sentinel, and sends one keyed
`Mail.send` completion notice (`map-refresh:<root_uuid>:<job_id>`) to the I-3 calling session.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
from fnmatch import fnmatchcase
import json
import math
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time
from typing import Any, Callable, Mapping

sys.path.insert(0, str(Path(__file__).resolve().parent))
from engine import identity  # noqa: E402
from engine.identity import IdentityRefused  # noqa: E402
from engine.msg.store import Mail  # noqa: E402
from engine.store import Store  # noqa: E402
from oc_common import WorkflowyHTTP  # noqa: E402
from workflowy_invocation import (  # noqa: E402
    ObservationBudget,
    ObservationBudgetExpired,
    OutcomeUnknown,
    forbidden_parameters,
    mint_invocation_id,
    observer_recovery_budget,
)

TERMINAL_BAD = frozenset({"failed", "cancelled"})
SENTINEL_POLL_S = 30
EXIT_USAGE = 2
EXIT_REFUSED = 3
EXIT_FAILED = 4
EXIT_TIMEOUT = 5
EXIT_UNKNOWN = 6
EXIT_WARNINGS = 7

ROOT_RE = re.compile(r"^\s*Root:\s*(.+?)\s*$", re.M)
PATH_RE = re.compile(r"^\s*Path:\s*(.+?)\s*$", re.M)
UUID_RE = re.compile(r"`([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})`")
PROBE_NAME = "zz_oc_map_refresh_probe.py"


class MarkError(RuntimeError):
    """Fail-closed mark read or write violation."""


class MalformedReplyError(RuntimeError):
    """Daemon reply failed strict JSON object parsing."""


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _contains(repo: Path, through: str | None, commit: str) -> bool:
    if not through:
        return False
    return (
        subprocess.run(
            ["git", "-C", str(repo), "merge-base", "--is-ancestor", commit, through],
            capture_output=True,
        ).returncode
        == 0
    )


def _mark_path(root: str, *, mark_dir: Path | None = None) -> Path:
    """Return the fixed mark path (explicit mark_dir for tests; never reads env vars)."""
    base = Path(mark_dir) if mark_dir is not None else (
        Path.home() / ".local" / "state" / "opencode-companion" / "map-refresh"
    )
    return base / f"{root}.json"


def _read_mark(path: Path) -> dict[str, Any] | None:
    """Return None ONLY on FileNotFoundError; fail loudly on any other OSError or corrupt JSON."""
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise MarkError(f"mark_unreadable: {path}: {exc}") from exc
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise MarkError(f"mark_corrupt_json: {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise MarkError(f"mark_corrupt_json: {path}: expected JSON object, got {type(data).__name__}")
    return data


def _write_mark(
    path: Path,
    repo: Path,
    through: str | None,
    mode: str,
    *,
    status: str,
    sentinel_resolved: bool,
) -> dict[str, Any]:
    """Atomically advance refreshed_through ONLY on completed+sentinel_resolved (or excluded mode='none')."""
    if mode == "none":
        if status != "already_covered":
            raise MarkError(f"mark_refused: mode='none' requires status='already_covered', got {status!r}")
    else:
        if status != "completed":
            raise MarkError(f"mark_refused: cannot advance mark on status={status!r} (requires 'completed')")
        if not sentinel_resolved:
            raise MarkError("mark_refused: cannot advance mark before sentinel resolves (match_count >= 1)")

    current = _read_mark(path)
    previous = current.get("refreshed_through") if current else None
    effective_through = through
    if effective_through and _contains(repo, previous, effective_through):
        effective_through = previous

    record: dict[str, Any] = {
        "at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "ok": True,
        "status": status,
        "refreshed_through": effective_through,
        "mode": mode,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    try:
        temporary.write_text(json.dumps(record, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return record


def _excluded(path: str, patterns: list[str]) -> bool:
    """Match .nexusignore paths and component globs, including excluded parent folders."""
    parts = path.split("/")
    prefixes = ["/".join(parts[:i]) for i in range(1, len(parts) + 1)]
    for pattern in patterns:
        pattern = pattern.strip("/")
        candidates = prefixes if "/" in pattern else parts
        if any(fnmatchcase(candidate, pattern) for candidate in candidates):
            return True
    return False


# @beacon[
#   id=oc-map-refresh@plan_range,
#   slice_labels=opc-basic,opc-mail,
#   kind=ast,
#   comment=Plan the mark-to-main git range directly via git: every mapped change takes one folder job, while an already-covered or .nexusignore-excluded range needs no job.,
# ]
def plan_range(repo: Path, root: str, refreshed_through: str | None, *, through: str = "main") -> dict[str, Any]:
    """Plan one folder refresh or an excluded-range no-op directly from git, without daemon or mark writes."""
    repo = Path(repo)
    through = _git(repo, "rev-parse", through + "^{commit}")
    result: dict[str, Any] = {
        "from": refreshed_through,
        "through": through,
        "mode": "folder",
        "targets": [{"node_handle": root, "mode": "folder"}],
        "reason": "First call without a mark",
    }
    if not refreshed_through:
        return result
    if _contains(repo, refreshed_through, through):
        return {**result, "mode": "none", "targets": [], "reason": "Already covered"}
    try:
        changes = _git(
            repo,
            "diff",
            "--name-status",
            "-z",
            "--find-renames",
            refreshed_through,
            through,
            "--",
        ).split("\0")
    except subprocess.CalledProcessError:
        return {**result, "reason": "The marked commit is no longer available"}
    try:
        ignored = _git(repo, "show", through + ":.nexusignore").splitlines()
    except subprocess.CalledProcessError:
        ignored = []
    patterns = [line.strip() for line in ignored if line.strip() and not line.lstrip().startswith("#")]
    changed: list[str] = []
    i = 0
    while i < len(changes) and changes[i]:
        kind, path = changes[i], changes[i + 1]
        i += 2
        paths = [path]
        if kind.startswith(("R", "C")):
            paths.append(changes[i])
            i += 1
        if ".nexusignore" in paths:
            return {**result, "reason": "The mapping rules in .nexusignore changed"}
        mapped = [p for p in paths if not _excluded(p, patterns)]
        if not mapped:
            continue
        if kind != "M":
            return {**result, "reason": f"Structural change: {kind} {' -> '.join(mapped)}"}
        changed.append(path)
    if not changed:
        return {**result, "mode": "none", "targets": [], "reason": "No mapped files changed"}
    return {**result, "reason": f"{len(changed)} changed mapped files"}


def _parse_json_object(raw: str, *, context: str) -> dict[str, Any]:
    """Strict JSON object parser for daemon replies; never coerces malformed replies."""
    if not isinstance(raw, str) or not raw.strip():
        raise MalformedReplyError(f"{context}: empty daemon reply")
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise MalformedReplyError(f"{context}: invalid JSON reply ({exc})") from exc
    if not isinstance(parsed, dict):
        raise MalformedReplyError(f"{context}: expected JSON object, got {type(parsed).__name__}")
    return parsed


def _err_text(payload: Mapping[str, Any]) -> str:
    """Format canonical NEXUS make_error (`error.extra`) or terminal job.status string errors."""
    err = payload.get("error")
    if isinstance(err, Mapping):
        code = str(err.get("code") or "").strip()
        msg = str(err.get("message") or "").strip()
        extra = err.get("extra")
        kind = ""
        ra_suffix = ""
        if isinstance(extra, Mapping):
            raw_kind = extra.get("error_kind")
            if isinstance(raw_kind, str) and raw_kind.strip():
                kind = raw_kind.strip()
            ra = extra.get("retry_after")
            if isinstance(ra, (int, float)) and not isinstance(ra, bool) and math.isfinite(ra):
                ra_suffix = f" (retry_after={ra:g}s)"
        if kind and kind != code:
            label = f"{code} [{kind}]" if code else kind
        else:
            label = code
        if label and msg:
            base = f"{label}: {msg}"
        elif label or msg:
            base = label or msg
        else:
            base = json.dumps(dict(err))[:300]
        return base + ra_suffix

    raw_top_kind = payload.get("error_kind")
    top_kind = raw_top_kind.strip() if isinstance(raw_top_kind, str) and raw_top_kind.strip() else ""
    if isinstance(err, str) and err.strip():
        text = err.strip()
        return f"{top_kind}: {text}" if top_kind else text
    if err is None or (isinstance(err, str) and not err.strip()):
        return top_kind or "unknown refusal"
    if err:
        text = json.dumps(err)[:300]
        return f"{top_kind}: {text}" if top_kind else text
    return top_kind or "unknown refusal"


def _extract_canonical_job(payload: Mapping[str, Any]) -> tuple[str, str | None] | None:
    """Read canonical NEXUS make_job_record launch acknowledgement (`job.id`, optional `job.state`)."""
    if payload.get("success") is not True:
        return None
    if payload.get("operation") != "beacon.map.refresh":
        return None
    job = payload.get("job")
    if not isinstance(job, Mapping):
        return None
    raw_id = job.get("id")
    if not isinstance(raw_id, str) or not raw_id.strip():
        return None
    raw_state = job.get("state")
    state = raw_state.strip().lower() if isinstance(raw_state, str) and raw_state.strip() else None
    return raw_id.strip(), state


def _extract_resolved_uuid(payload: Mapping[str, Any]) -> str | None:
    """Read an explicit top-level resolved UUID from a node.resolve JSON object."""
    for key in ("resolved_uuid", "uuid"):
        val = payload.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _extract_match_count(payload: Mapping[str, Any]) -> int:
    """Read an explicit top-level integer match_count from a beacon.resolve JSON object."""
    val = payload.get("match_count")
    if isinstance(val, int) and not isinstance(val, bool):
        return val
    return 0


def _elapsed(t0: float, clock: Callable[[], float]) -> str:
    s = max(0, int(clock() - t0))
    return f"{s // 60}m{s % 60:02d}s" if s >= 60 else f"{s}s"


def _restore_probe(probe_restore: tuple[Path, bytes | None] | None) -> None:
    if probe_restore is None:
        return
    path, before = probe_restore
    try:
        if before is None:
            path.unlink(missing_ok=True)
        else:
            path.write_bytes(before)
        print(f"probe put back as it was: {path.name} (no job was launched)")
    except OSError as exc:
        print(
            f"WARNING: could not put the probe {path} back: {exc} — the next refresh rewrites it anyway",
            file=sys.stderr,
        )


def _host_path(p: str) -> Path:
    """Translate a Windows or WSL path to a usable path on this host."""
    p = p.strip().strip('"').strip("'")
    if os.name != "nt":
        m = re.match(r"^([A-Za-z]):[\\/](.*)$", p)
        if m:
            return Path(f"/mnt/{m.group(1).lower()}/{m.group(2).replace(chr(92), '/')}")
    else:
        m = re.match(r"^/mnt/([a-z])/(.*)$", p)
        if m:
            return Path(f"{m.group(1).upper()}:\\{m.group(2).replace('/', chr(92))}")
    return Path(p)


async def _target_folder(
    wf: Any,
    node: str,
    note_txt: str,
    repo_path: str | None,
) -> tuple[Path | None, Path | None]:
    """Return (repo root, disk folder of target) from the node's Root:/Path: lines."""
    m = ROOT_RE.search(note_txt or "")
    if m:
        root = _host_path(repo_path) if repo_path else _host_path(m.group(1))
        return root, root
    own = PATH_RE.search(note_txt or "")
    if not own:
        return (_host_path(repo_path), _host_path(repo_path)) if repo_path else (None, None)
    parts = [own.group(1)]
    anc_raw = await wf.call("node", "ancestors", {"node_handle": node, "uuids": "every-level"})
    chain = list(dict.fromkeys(UUID_RE.findall(anc_raw or "")))
    for anc_uuid in reversed(chain[:-1]):
        txt = await wf.read_note_text(anc_uuid)
        r_match = ROOT_RE.search(txt or "")
        p_match = PATH_RE.search(txt or "")
        if r_match:
            root = _host_path(repo_path) if repo_path else _host_path(r_match.group(1))
            return root, root.joinpath(*parts)
        if not p_match:
            break
        parts.insert(0, p_match.group(1))
    return (_host_path(repo_path), _host_path(repo_path).joinpath(*parts)) if repo_path else (None, None)


def _probe_text(fn: str) -> str:
    return (
        '"""oc_map_refresh probe — the readiness sentinel of opencode-companion/scripts/oc_map_refresh.py.\n\n'
        "Every folder refresh rewrites this file with a fresh function name below; that name becomes resolvable only once\n"
        "the map AND the nodes-export cache are current after the refresh. The file stays between refreshes, so its mapped\n"
        "FILE node never goes missing; git ignores it through .git/info/exclude. Leave it in place; never import, never commit.\n"
        '"""\n\n\n'
        f"def {fn}() -> str:\n"
        '    """Sentinel: resolvable by name only after the refresh job and the trailing cache refresh have both landed."""\n'
        f'    return "{fn}"\n'
    )


def _git_info_dir(start: Path) -> Path | None:
    """Return the checkout's shared git info/ directory (handling linked worktrees)."""
    for d in (start, *start.parents):
        dot = d / ".git"
        if dot.is_dir():
            return dot / "info"
        if dot.is_file():
            m = re.search(r"^gitdir:\s*(.+?)\s*$", dot.read_text(encoding="utf-8"), re.M)
            if not m:
                return None
            gitdir = _host_path(m.group(1))
            gitdir = gitdir if gitdir.is_absolute() else d / gitdir
            common = gitdir / "commondir"
            if common.is_file():
                c = _host_path(common.read_text(encoding="utf-8"))
                gitdir = c if c.is_absolute() else gitdir / c
            return gitdir.resolve() / "info"
    return None


def _exclude_probe_from_git(probe_dir: Path) -> str:
    """Ensure PROBE_NAME is listed in the local checkout's git info/exclude."""
    info = _git_info_dir(probe_dir)
    if info is None:
        return ""
    exclude = info / "exclude"
    text = exclude.read_text(encoding="utf-8") if exclude.is_file() else ""
    if PROBE_NAME in (ln.strip() for ln in text.splitlines()):
        return ""
    info.mkdir(parents=True, exist_ok=True)
    with exclude.open("a", encoding="utf-8", newline="\n") as f:
        f.write(
            ("" if not text or text.endswith("\n") else "\n")
            + "# oc_map_refresh.py's persistent readiness probe: local to this machine, never committed\n"
            + PROBE_NAME
            + "\n"
        )
    return f"probe kept out of git: {PROBE_NAME} added to {exclude}"


def _send_completion_notice(
    root_uuid: str,
    job_id: str,
    body: str,
    *,
    env: Mapping[str, Any] | None = None,
    store: Store | None = None,
) -> tuple[dict[str, Any], bool] | None:
    """Send ONE keyed Mail.send notice (`map-refresh:<root_uuid>:<job_id>`) to the I-3 calling session."""
    try:
        caller_id = identity.session_identity(env)
    except IdentityRefused as exc:
        if exc.code == "no_identity":
            return None
        raise

    owned_store: Store | None = None
    if store is None:
        owned_store = Store.open()
        cur_store = owned_store
    else:
        cur_store = store
    try:
        key = f"map-refresh:{root_uuid}:{job_id}"
        return Mail(cur_store).send(
            kind="notice",
            body=body,
            key=key,
            to=caller_id,
            delivery="steer",
            wake="now",
            env=env,
        )
    finally:
        if owned_store is not None:
            owned_store.close()


# @beacon[
#   id=auto-beacon@main-psgb,
#   slice_labels=opc-basic,opc-mail,
#   kind=ast,
#   comment=Refresh a Cartographer map root or subfolder from its mark through main: resolves node via daemon, plans git range, launches one keyed map.refresh parsing only canonical NEXUS make_job_record (job.id/job.state) and make_error (error.extra error_kind/retry_after) with zero dual-shape fallback (EXIT_UNKNOWN=6 on unknown/non-canonical launch, EXIT_REFUSED=3 immediately on refusal), observes exact job_id and sentinel, advances mark ONLY on status=='completed' with resolved sentinel (EXIT_WARNINGS=7 on completed_with_warnings, EXIT_TIMEOUT=5 on budget expiry without claiming still running), and sends one keyed I-3 Mail.send completion notice.,
# ]
async def main(
    a: argparse.Namespace,
    *,
    wf_factory: Callable[[], Any] | None = None,
    mark_dir: Path | None = None,
    store: Store | None = None,
    env: Mapping[str, Any] | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Any] = asyncio.sleep,
) -> int:
    """Own the mark-to-main range, one governed folder job, strict observation, and I-3 completion notice."""
    if a.no_probe and not (a.expect_symbol and a.expect_symbol.strip()):
        print("REFUSED: --no-probe requires --expect-symbol", file=sys.stderr)
        return EXIT_USAGE

    t0 = clock()
    budget = ObservationBudget(t0 + a.timeout, clock=clock)
    job_id: str | None = None
    invocation_id: str | None = None
    last_observed_status: str | None = None
    files: Any = None
    launch_sent = False
    probe_restore: tuple[Path, bytes | None] | None = None
    sentinel_symbol: str | None = a.expect_symbol.strip() if a.expect_symbol else None
    sentinel_resolved = False
    mark_path: Path | None = None
    repo_root: Path | None = None
    plan: dict[str, Any] | None = None
    actual_mode = "folder"
    root_uuid: str | None = None

    factory = wf_factory or WorkflowyHTTP
    scope = observer_recovery_budget(budget)
    scope.__enter__()
    try:
        async with factory() as wf:
            # -- 0 · resolve the target node and read its note directly from the daemon at the act
            budget.check()
            resolve_raw = await wf.call("node", "resolve", {"node_handle": a.node})
            try:
                resolve_obj = _parse_json_object(resolve_raw, context="node.resolve")
            except MalformedReplyError as exc:
                print(f"FAILED — {exc}", file=sys.stderr)
                return EXIT_FAILED
            if resolve_obj.get("success") is False or (resolve_obj.get("error") and not _extract_resolved_uuid(resolve_obj)):
                print(f"REFUSED — target {a.node!r} did not resolve: {_err_text(resolve_obj)}", file=sys.stderr)
                return EXIT_REFUSED
            root_uuid = _extract_resolved_uuid(resolve_obj)
            if not root_uuid:
                print(f"FAILED — node.resolve for {a.node!r} returned no uuid", file=sys.stderr)
                return EXIT_FAILED

            budget.check()
            note_txt = await wf.read_note_text(root_uuid)
            if note_txt and note_txt.lstrip().startswith("{"):
                try:
                    maybe_err = json.loads(note_txt)
                except json.JSONDecodeError:
                    maybe_err = None
                if isinstance(maybe_err, dict) and maybe_err.get("success") is False:
                    print(f"REFUSED — target {a.node!r} note read failed: {_err_text(maybe_err)}", file=sys.stderr)
                    return EXIT_REFUSED

            repo_root, probe_dir = await _target_folder(wf, root_uuid, note_txt or "", a.repo_path)
            print(
                f"target {root_uuid} · mode folder · root {repo_root if repo_root else '(none read)'}"
                + (f" · folder {probe_dir}" if probe_dir and probe_dir != repo_root else "")
            )

            targets = [{"node_handle": root_uuid, "mode": "folder"}]
            is_repo_root = bool(ROOT_RE.search(note_txt or ""))
            if is_repo_root:
                if repo_root is None:
                    print("FAILED — repository root node carries no readable repo path", file=sys.stderr)
                    return EXIT_FAILED
                mark_path = _mark_path(root_uuid, mark_dir=mark_dir)
                mark_data = _read_mark(mark_path)
                marked = mark_data.get("refreshed_through") if mark_data else None
                plan = plan_range(repo_root, root_uuid, marked)
                targets = plan["targets"]
                actual_mode = plan["mode"]
                print(f"range {marked or '(no mark)'}..{plan['through']} · mode {actual_mode} · {plan['reason']}")

            if a.dry_run:
                for target in targets:
                    print(
                        f"DRY RUN — would call beacon.map.refresh(node_handle={target['node_handle']!r}, mode={target['mode']!r})"
                    )
                if not targets:
                    print("DRY RUN — no mapped files need a refresh. Nothing launched, nothing written.")
                else:
                    print(
                        f"DRY RUN — poll system.job.status every {a.poll} s to terminal, then sentinel resolve; "
                        f"total cap {a.timeout} s. Nothing launched, nothing written."
                    )
                return 0

            if not targets:
                assert plan is not None and mark_path is not None and repo_root is not None
                _write_mark(
                    mark_path,
                    repo_root,
                    plan["through"],
                    "none",
                    status="already_covered",
                    sentinel_resolved=False,
                )
                print(
                    f"(no job) · already covered · {_elapsed(t0, clock)} · files_refreshed=0 "
                    f"· sentinel resolved not needed · mode=none · folder_refreshes=0 "
                    f"· refreshed_through={plan['through']}"
                )
                return 0

            # -- 1 · write the folder refresh's readiness probe unless disabled
            node = targets[0]["node_handle"]
            if not a.no_probe:
                if probe_dir is None or not probe_dir.is_dir():
                    print(
                        f"REFUSED: cannot place the probe in {probe_dir!r} — pass --repo-path, or --no-probe with --expect-symbol",
                        file=sys.stderr,
                    )
                    return EXIT_USAGE
                sentinel_symbol = f"oc_map_refresh_probe_{secrets.token_hex(4)}"
                probe_path = probe_dir / PROBE_NAME
                probe_restore = (probe_path, probe_path.read_bytes() if probe_path.is_file() else None)
                probe_path.write_text(_probe_text(sentinel_symbol), encoding="utf-8")
                excluded = _exclude_probe_from_git(probe_dir)
                if excluded:
                    print(excluded)
                print(f"probe written: {probe_path.name} · sentinel {sentinel_symbol}")
            else:
                print(f"sentinel (caller-supplied): {sentinel_symbol}")

            # -- 2 · one keyed launch; strict JSON parse; zero sleep/retry on cooldown_active
            budget.check()
            invocation_id = mint_invocation_id()
            print(f"launch invocation {invocation_id}", flush=True)
            try:
                launch_sent = True
                with observer_recovery_budget(None):
                    launch_txt = await wf.call(
                        "beacon",
                        "map.refresh",
                        {"node_handle": node, "mode": "folder"},
                        invocation_id=invocation_id,
                    )
            except OutcomeUnknown as exc:
                probe_restore = None
                print(
                    f"not known: launch invocation {invocation_id} outcome unknown ({exc}) — "
                    "a refresh job may be running; check system.job.status; do not re-fire.",
                    file=sys.stderr,
                )
                return EXIT_UNKNOWN

            try:
                launch = _parse_json_object(launch_txt, context="beacon.map.refresh")
            except MalformedReplyError as exc:
                probe_restore = None
                print(
                    f"not known: launch invocation {invocation_id} reply not parsed ({exc}) — "
                    "a refresh job may be running; check system.job.status; do not re-fire.",
                    file=sys.stderr,
                )
                return EXIT_UNKNOWN

            err_obj = launch.get("error")
            if isinstance(err_obj, dict) and err_obj.get("outcome") == "unknown":
                probe_restore = None
                print(
                    f"not known: launch invocation {invocation_id} reported unknown outcome — "
                    "a refresh job may be running; check system.job.status; do not re-fire.",
                    file=sys.stderr,
                )
                return EXIT_UNKNOWN

            if launch.get("success") is False or (err_obj is not None and err_obj != {}):
                launch_sent = False
                _restore_probe(probe_restore)
                probe_restore = None
                print(f"REFUSED — {_err_text(launch)}", file=sys.stderr)
                return EXIT_REFUSED

            parsed_job = _extract_canonical_job(launch)
            if parsed_job is None:
                probe_restore = None
                print(
                    f"not known: launch invocation {invocation_id} returned no canonical job record — "
                    "a refresh job may be running; check system.job.status; do not re-fire.",
                    file=sys.stderr,
                )
                return EXIT_UNKNOWN

            job_id, job_state = parsed_job
            probe_restore = None
            if job_state:
                last_observed_status = job_state
            print(f"launched {job_id} · invocation {invocation_id} · status {last_observed_status or 'not known'}", flush=True)

            # -- 3 · observe exact job_id via system.job.status until terminal or budget expiry
            rec: dict[str, Any] = {}
            summary_view = True
            while True:
                await budget.sleep(a.poll, sleep=sleep)
                params: dict[str, Any] = {"job_id": job_id, **({"view": "summary"} if summary_view else {})}
                rec = _parse_json_object(
                    await wf.call("system", "job.status", params),
                    context="system.job.status",
                )
                if summary_view and "view" in forbidden_parameters(rec):
                    print("Older daemon rejects view; polling its default job status for the rest of this run.")
                    summary_view = False
                    budget.check()
                    rec = _parse_json_object(
                        await wf.call("system", "job.status", {"job_id": job_id}),
                        context="system.job.status",
                    )
                raw_status = str(rec.get("status") or "").strip().lower()
                if raw_status:
                    last_observed_status = raw_status
                prog = rec.get("progress") or {}
                done = prog.get("completed_files")
                total = prog.get("total_files")
                phase = prog.get("current_phase") or ""
                print(
                    f"  {_elapsed(t0, clock):>7} · {raw_status or 'not known'}"
                    + (f" · {done}/{total} files" if total else "")
                    + (f" · {phase}" if phase else "")
                )
                if raw_status == "completed" or raw_status == "completed_with_warnings" or raw_status in TERMINAL_BAD:
                    break

            summary = rec.get("result_summary") or {}
            files = summary.get("files_refreshed")
            warnings = rec.get("warnings") or []
            if last_observed_status in TERMINAL_BAD:
                print(f"FAILED — {job_id} ended {last_observed_status}: {_err_text(rec)}", file=sys.stderr)
                for w in warnings[:10]:
                    print(f"  warning: {w}", file=sys.stderr)
                return EXIT_FAILED

            if last_observed_status == "completed_with_warnings":
                print(f"WARNINGS — {job_id} ended completed_with_warnings; mark unchanged", file=sys.stderr)
                for w in warnings[:10]:
                    print(f"  warning: {w}")
                return EXIT_WARNINGS

            # -- 4 · verify sentinel readiness (beacon.resolve match_count >= 1) BEFORE advancing mark
            assert sentinel_symbol is not None
            while True:
                budget.check()
                resolved_obj = _parse_json_object(
                    await wf.call("beacon", "resolve", {"source_handle": sentinel_symbol}),
                    context="beacon.resolve",
                )
                if _extract_match_count(resolved_obj) >= 1:
                    sentinel_resolved = True
                    break
                print(f"  {_elapsed(t0, clock):>7} · waiting for cache — {sentinel_symbol} not yet resolvable")
                await budget.sleep(SENTINEL_POLL_S, sleep=sleep)

            if plan is not None:
                assert mark_path is not None and repo_root is not None
                _write_mark(
                    mark_path,
                    repo_root,
                    plan["through"],
                    actual_mode,
                    status="completed",
                    sentinel_resolved=True,
                )

    except MarkError as exc:
        print(f"FAILED — {exc}", file=sys.stderr)
        return EXIT_FAILED
    except MalformedReplyError as exc:
        print(f"FAILED — {exc}", file=sys.stderr)
        return EXIT_FAILED
    except ObservationBudgetExpired:
        if job_id:
            status_note = last_observed_status or "not known"
            print(
                f"TIMEOUT after {_elapsed(t0, clock)} — observation budget expired for job {job_id} "
                f"(last observed status: {status_note}). Poll system(verb='job.status', params={{'job_id': '{job_id}'}}); "
                "do not re-fire.",
                file=sys.stderr,
            )
        elif launch_sent:
            probe_restore = None
            print(
                f"TIMEOUT after {_elapsed(t0, clock)} — observation budget expired after launch {invocation_id} "
                "(status: not known). Check system.job.status; do not re-fire.",
                file=sys.stderr,
            )
        else:
            print(
                f"TIMEOUT after {_elapsed(t0, clock)} — observation budget expired before launch; no launch occurred.",
                file=sys.stderr,
            )
        return EXIT_TIMEOUT
    finally:
        scope.__exit__(None, None, None)
        _restore_probe(probe_restore)

    # -- 5 · summary line + optional keyed I-3 Mail.send completion notice
    summary_line = (
        f"{job_id} · invocation {invocation_id} · completed · {_elapsed(t0, clock)} "
        f"· files_refreshed={files if files is not None else '?'} · sentinel resolved yes ({sentinel_symbol})"
        + (
            f" · mode={actual_mode} · folder_refreshes=1 · refreshed_through={plan['through']}"
            if plan is not None
            else ""
        )
    )
    if not getattr(a, "no_notify", False) and root_uuid and job_id:
        _send_completion_notice(root_uuid, job_id, summary_line, env=env, store=store)
    print(summary_line)
    return 0


def parse(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        description="Refresh a Cartographer map from its successful mark to main; never force or overlap jobs."
    )
    ap.add_argument("node", help="the FOLDER node: UUID, unique prefix, or [ap:X]")
    ap.add_argument(
        "--mode",
        required=True,
        choices=["folder"],
        help="root folder: plan mark to main; subfolder: refresh that folder only",
    )
    ap.add_argument(
        "--repo-path",
        help="repository root on this host; default: parsed from the FOLDER node's `Root:` line",
    )
    ap.add_argument(
        "--no-probe",
        action="store_true",
        help="do not write the probe file; requires --expect-symbol",
    )
    ap.add_argument(
        "--expect-symbol",
        help="with --no-probe: a symbol the unit added, used as the readiness sentinel",
    )
    ap.add_argument("--timeout", type=int, default=600, help="total observation budget in seconds (default 600)")
    ap.add_argument("--poll", type=int, default=15, help="job.status poll interval in seconds (default 15)")
    ap.add_argument("--dry-run", action="store_true", help="read the target and print the plan; launch nothing, write nothing")
    ap.add_argument("--no-notify", action="store_true", help="skip keyed Mail.send completion notice")
    return ap.parse_args(argv)


if __name__ == "__main__":
    sys.exit(asyncio.run(main(parse())))
