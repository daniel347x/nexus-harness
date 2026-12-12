"""One-time allocator cutover: the pre-import drain gate and the anti-clobber legacy importer.

This module holds the ONLY legacy allocator parsers in the repository (Workflowy queue/ladders YAML, the pre-cutover
``config/claude-crunch.json`` ``seat_ladders``, ``state.json``, ``actions.sqlite3`` and pre-backfill ``looks/*.json``
plus their ``.problem.json`` siblings). Steady-state readers never import it; ``import_w6`` is the one path that turns
those files into the typed SQLite generation, and ``--apply`` is gated behind a proven drain of every pre-cutover
writer.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import inspect
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import time

import yaml

from .store import Allocator, CoverageError, canonical_program

_PROGRAM = re.compile(r"\[?ap:([A-Za-z0-9]{4,})\]?", re.I)
_CRUNCH = ("config", "claude-crunch.json")
_WRITERS = ("oc_allocator_queue", "oc_allocator_statements", "oc_launch", "oc_quick", "oc_seal", "oc_steer",
            "oc_allocator_loop")
_KINDS = {"steer", "start", "login_switch", "login_notice", "manager_notice", "overhead_notice", "policy_sync",
          "hold_sync"}
_SUBMISSION = {"planned", "submitted", "sent", "not_sent", "uncertain", "failed", "skipped"}
_APPLICATION = {"policy_committed", "mail_delivered", "mail_failed", "applied", "pending", "superseded",
                "not_applicable", "failed"}
_DELIVERY = {"sent": "sent", "delivered": "sent", "uncertain": "uncertain", "unknown": "uncertain",
             "not_sent": "not_sent", "failed": "failed", "skipped": "skipped"}
_QUEUE_FIELDS = ("program", "words", "note", "class", "care", "state", "unlined", "sort_order")
_HOLD_FIELDS = ("state", "owner_kind", "held_at", "release_kind", "release_at", "reason_text")
_SPIKE_FIELDS = ("label", "starts_at", "release_by", "pace", "note")
_LADDER_FIELDS = ("scope_kind", "scope_key", "ladder_name", "roles_json", "enabled", "pinned", "no_chinese")
_RUNG_FIELDS = ("agent", "model", "effort", "account", "route_pool", "cash_route_ok", "banned")
_LOOK_FIELDS = ("loop_mode", "loop_frozen", "acting_on_json", "look_at", "login_stands_json", "spend_cursor_at",
                "spend_started_at", "spend_seen_json", "last_look_id", "chatgpt_edge_anchor",
                "chatgpt_edge_reset_at", "openrouter_dollars_a_day", "claude_reserve_points_a_day")
_CORE = re.compile(r"^\[ap:([A-Za-z0-9]{6})\]$", re.I)
_QUEUE_KEY = re.compile(r"^queue:[A-Za-z0-9]+$")
_UNSENT = ("planned", "not_sent", "failed", "skipped")


def repo_root() -> Path:
    """This worktree's or checkout's root, from this file's absolute path."""
    return Path(__file__).resolve().parents[3]


def default_state_dir() -> Path:
    """The legacy allocator state directory the live CLI reads when no ``--state-dir`` is passed.

    ``OC_ALLOCATOR_STATE`` wins; otherwise the XDG state home (``~/.local/state`` when unset) hosts
    ``opencode-companion/allocator``. A direct Python ``import_w6(store, state_dir=None)`` call still means "no state
    directory" — only the explicit live path resolves this value.
    """
    override = os.environ.get("OC_ALLOCATOR_STATE")
    if override and override.strip():
        return Path(override).expanduser()
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base).expanduser() / "opencode-companion" / "allocator"


def read_live_notes(*, queue_handle: str | None = "[ap:153CP4]", ladders_handle: str | None = "[ap:UM3CSW]",
                    wf=None) -> tuple[str | None, str | None]:
    """The two live allocator pages, read once each through WorkflowyHTTP; any doubt raises ``CoverageError``.

    A supplied ``wf`` is a test double whose ``read_note`` may be sync or async. ``html.unescape`` restores the note
    text Workflowy escaped, exactly as every other live reader does.
    """
    import asyncio
    import html

    async def _await(value):
        return await value if inspect.isawaitable(value) else value

    async def _read(client):
        notes = {}
        for handle in (queue_handle, ladders_handle):
            if handle is None:
                continue
            try:
                payload = await _await(client.read_note(handle))
            except Exception as error:  # noqa: BLE001 — every unreadable page is a blocking doubt
                raise CoverageError(f"live Workflowy read failed for {handle}: {type(error).__name__}: {error}"
                                    ) from error
            if not isinstance(payload, (tuple, list)) or len(payload) < 2 or not isinstance(payload[1], str):
                raise CoverageError(f"live Workflowy read failed for {handle}: no readable note text")
            notes[handle] = html.unescape(payload[1])
        return notes

    try:
        if wf is not None:
            notes = asyncio.run(_read(wf))
        else:
            from oc_common import WorkflowyHTTP

            async def _own():
                async with WorkflowyHTTP() as client:
                    return await _read(client)

            notes = asyncio.run(_own())
    except CoverageError:
        raise
    except Exception as error:  # noqa: BLE001 — a closed transport is a fail-closed import, never a silent skip
        raise CoverageError(f"live Workflowy read failed: {type(error).__name__}: {error}") from error
    return notes.get(queue_handle), notes.get(ladders_handle)


def resolve_live_inputs(*, queue_file=None, ladders_file=None, state_dir=None,
                        allow_offline_test: bool = False, wf=None) -> dict:
    """What ``import-w6`` should read: the files it was given, and live Workflowy only for what was omitted.

    Both ``--queue-file`` and ``--ladders-file`` supplied means zero Workflowy calls and no default state directory
    (the flags stay authoritative); either one omitted reads that page live and resolves ``default_state_dir()``.
    """
    if allow_offline_test:
        return {"queue_note": queue_file, "ladders_note": ladders_file,
                "state_dir": Path(state_dir) if state_dir is not None else None,
                "used_live_workflowy": False}
    need_queue = queue_file is None
    need_ladders = ladders_file is None
    used_live = need_queue or need_ladders
    queue_note, ladders_note = queue_file, ladders_file
    if used_live:
        live_queue, live_ladders = read_live_notes(
            queue_handle="[ap:153CP4]" if need_queue else None,
            ladders_handle="[ap:UM3CSW]" if need_ladders else None, wf=wf)
        if need_queue:
            queue_note = live_queue
        if need_ladders:
            ladders_note = live_ladders
    resolved_state = Path(state_dir) if state_dir is not None else (default_state_dir() if used_live else None)
    return {"queue_note": queue_note, "ladders_note": ladders_note, "state_dir": resolved_state,
            "used_live_workflowy": used_live}


def _strict_core(value) -> str | None:
    """One canonical 11-character ``[ap:CORE]``, or None; a loose handle is never silently rewritten here."""
    text = str(value if value is not None else "").strip()
    match = _CORE.match(text)
    return f"[ap:{match.group(1).upper()}]" if match else None


def _program_key(value) -> str | None:
    """A state.json program key: a canonical ``[ap:CORE]`` or an unrooted ``queue:<hex>``; never a guess."""
    text = str(value if value is not None else "").strip()
    if _QUEUE_KEY.match(text):
        return text
    return _strict_core(text)


def _as_number(value) -> float | None:
    """One finite number from a JSON number or its exact text; a bool, a NaN or prose is None."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).strip())
    except ValueError:
        return None


def _number_field(value, what: str, errors: list) -> float | None:
    number = _as_number(value)
    if number is None:
        errors.append(f"{what}: not a number: {value!r}")
    return number


def _json_object(value, what: str, errors: list) -> str:
    """One bounded JSON object column; a mapping or its own JSON text, an empty object when absent."""
    if value is None:
        return "{}"
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, default=str)
    if isinstance(value, str):
        try:
            decoded = json.loads(value)
        except ValueError as error:
            errors.append(f"{what}: not JSON: {error}")
            return "{}"
        if isinstance(decoded, dict):
            return json.dumps(decoded, ensure_ascii=False, default=str)
    errors.append(f"{what}: expected one JSON object")
    return "{}"


def _git_repo_from_manifest(manifest: dict) -> Path:
    """The real git repository a materialized runtime snapshot was published from."""
    import published_source

    fallback = Path(published_source.DEFAULT_REPOSITORIES["opencode-companion"])
    checkout = manifest.get("checkout")
    if isinstance(checkout, str) and checkout:
        candidate = Path(checkout)
        if (candidate / ".git").exists():
            return candidate
    return fallback


def _resolve_git_context(repo_root: Path | None = None) -> tuple[str | None, Path | None, str | None]:
    """The current commit and the real git repository behind this checkout or materialized snapshot.

    A materialized runtime snapshot carries ``.published-source.json`` and no ``.git``: its manifest names the commit
    and the checkout the publish came from, and that checkout is where ``git show`` / ``merge-base`` must run.
    """
    try:
        import published_source
    except Exception:  # noqa: BLE001 — without the helper only a plain git checkout can answer
        published_source = None
    manifest = None
    if repo_root is None:
        if published_source is not None:
            manifest = published_source.identity_from_file(__file__)
        if manifest is not None:
            return str(manifest["commit"]), _git_repo_from_manifest(manifest), None
        repo = Path(__file__).resolve().parents[3]
    else:
        candidate = Path(repo_root)
        if (candidate / ".git").exists():
            repo = candidate
        else:
            if published_source is not None:
                manifest = published_source.identity_from_file(candidate)
            if manifest is None:
                return None, None, (f"{candidate} is neither a git checkout nor a published runtime snapshot "
                                    "(no .git and no .published-source.json)")
            return str(manifest["commit"]), _git_repo_from_manifest(manifest), None
    try:
        done = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                              capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as error:
        return None, repo, f"the current commit cannot be read: {error}"
    current = done.stdout.strip()
    if done.returncode or not current:
        return None, repo, f"the current commit cannot be read: {(done.stderr or '').strip()[:200]}"
    return current, repo, None


def _source_at(value, imported_before: float | None, at: float) -> float:
    """When one table's data was written: an existing file's own mtime, else the last import, else this run."""
    if isinstance(value, Path):
        try:
            return Path(value).stat().st_mtime
        except OSError:
            return at
    if value is not None:
        text = str(value)
        if "\n" not in text and "```" not in text:
            try:
                candidate = Path(text)
                if candidate.is_file():
                    return candidate.stat().st_mtime
            except OSError:
                return at
    return imported_before if imported_before is not None else at


def _core(text) -> str:
    return f"[ap:{str(text).strip().upper()}]"


def _programs(text) -> list[str]:
    return [_core(match.group(1)) for match in _PROGRAM.finditer(str(text or ""))]


def _ts(value, what: str, errors: list) -> float | None:
    """One UTC instant from an epoch number or an ISO-8601 string; a doubt is an import error, never a guess."""
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    text = str(value).strip()
    try:
        return float(text)
    except ValueError:
        pass
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        errors.append(f"{what}: not a UTC instant: {value!r}")
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.timestamp()


def _yaml_data(value, what: str, errors: list) -> dict:
    """One YAML document from raw text or an existing file, without the optional Markdown fence."""
    if value is None:
        return {}
    if isinstance(value, Path):
        try:
            text = value.read_text(encoding="utf-8")
        except OSError as error:
            errors.append(f"{what}: {error}")
            return {}
    else:
        text = str(value)
        candidate = Path(text)
        if "\n" not in text and "```" not in text and candidate.is_file():
            try:
                text = candidate.read_text(encoding="utf-8")
            except OSError as error:
                errors.append(f"{what}: {error}")
                return {}
    found = re.search(r"```ya?ml\s*\n(.*?)```", text, re.S | re.I)
    if found:
        text = found.group(1)
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as error:
        errors.append(f"{what}: malformed YAML: {' '.join(str(error).split())[:240]}")
        return {}
    if data is None:
        return {}
    if not isinstance(data, dict):
        errors.append(f"{what}: expected one YAML mapping, found {type(data).__name__}")
        return {}
    return data


def _table_exists(store, table: str) -> bool:
    return bool(store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)))


def _existing(store, table: str, columns: tuple[str, ...]) -> dict:
    """Existing rows by their natural key; an absent table is an empty generation."""
    if not _table_exists(store, table):
        return {}
    return {tuple(row[column] for column in columns): dict(row) for row in store.read(f"SELECT * FROM {table}")}


def _existing_crunch(store) -> int:
    if not _table_exists(store, "alloc_ladders"):
        return 0
    return int(store.read("SELECT COUNT(*) FROM alloc_ladders WHERE scope_kind='crunch_overlay'")[0][0])


def _load_crunch(*, crunch_path=None, crunch_git_rev=None, root: Path, errors: list) -> dict | None:
    """The pre-cutover ``seat_ladders`` block, from a file or a git revision; None when neither supplies one."""
    if crunch_path is not None:
        try:
            payload = json.loads(Path(crunch_path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            errors.append(f"crunch file: {error}")
            return None
    elif crunch_git_rev:
        git_repo = Path(root)
        if not (git_repo / ".git").exists():
            _commit, resolved, _error = _resolve_git_context(Path(root))
            if resolved is not None:
                git_repo = resolved
            else:
                try:
                    import published_source

                    git_repo = Path(published_source.DEFAULT_REPOSITORIES["opencode-companion"])
                except Exception:  # noqa: BLE001 — without the published roots the snapshot root is the last witness
                    git_repo = Path(root)
        try:
            done = subprocess.run(["git", "-C", str(git_repo), "show", f"{crunch_git_rev}:{'/'.join(_CRUNCH)}"],
                                  capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.SubprocessError) as error:
            errors.append(f"crunch git revision: {error}")
            return None
        if done.returncode:
            errors.append(f"crunch git revision {crunch_git_rev}: {(done.stderr or '').strip()[:200]}")
            return None
        try:
            payload = json.loads(done.stdout)
        except ValueError as error:
            errors.append(f"crunch git revision {crunch_git_rev}: {error}")
            return None
    else:
        return None
    if not isinstance(payload, dict):
        errors.append("crunch file: expected one JSON object")
        return None
    ladders = payload.get("seat_ladders")
    return ladders if isinstance(ladders, dict) and ladders else None


def _ladder_rows(name: str, body, scope_kind: str, scope_key: str, errors: list) -> dict:
    """One ladder header plus its ordered tier rungs from the live ladder shape."""
    if not isinstance(body, dict):
        errors.append(f"ladder {name}: expected a mapping")
        return {}
    ladder_id = f"{scope_kind}:{scope_key}:{name}"
    roles = body.get("roles") or []
    if isinstance(roles, str):
        roles = [roles]
    if not isinstance(roles, list) or any(not isinstance(role, str) for role in roles):
        errors.append(f"ladder {name}: roles must be a list of names")
        return {}
    rungs = []
    for tier in ("preferred", "acceptable", "last_resort", "company_facing"):
        seats = body.get(tier) or []
        if isinstance(seats, str):
            seats = [seats]
        if tier == "company_facing" and isinstance(seats, dict):
            # The live page nests company_facing as its own preferred/acceptable/last_resort sub-ladder; the store
            # keeps one ordered company_facing tier, so the sub-tiers flatten in walk order (Dan, 12-12).
            flat: list = []
            for sub in ("preferred", "acceptable", "last_resort"):
                part = seats.get(sub) or []
                flat.extend([part] if isinstance(part, str) else part if isinstance(part, list) else [None])
            seats = list(dict.fromkeys(seat.strip() if isinstance(seat, str) else seat for seat in flat))
        if not isinstance(seats, list):
            errors.append(f"ladder {name}: {tier} must be a list of seats")
            return {}
        for ordinal, seat in enumerate(seats):
            if not isinstance(seat, str) or not seat.strip():
                errors.append(f"ladder {name}: {tier} has a non-seat entry")
                return {}
            rungs.append({"ladder_id": ladder_id, "tier": tier, "ordinal": ordinal, "agent": seat.strip(),
                          "model": "", "effort": "", "account": "", "route_pool": "", "cash_route_ok": 0,
                          "banned": 0})
    return {"ladder": {"ladder_id": ladder_id, "scope_kind": scope_kind, "scope_key": scope_key,
                       "ladder_name": name, "roles_json": json.dumps(sorted(set(roles)), ensure_ascii=False),
                       "enabled": 1, "pinned": 0, "no_chinese": int(bool(body.get("no_chinese"))),
                       "source": "import_w6", "updated_by": "import_w6"},
            "rungs": rungs}


def _queue_rows(data: dict, at: float, errors: list, warnings: list) -> tuple[list, list, list]:
    """The live queue shape → queue rows, hold rows and normalized blocker rows (never a guess, §6.2 #10)."""
    entries = data.get("allocator_queue")
    if entries is None:
        entries = []
    if not isinstance(entries, list):
        errors.append("allocator_queue: expected a list")
        return [], [], []
    queue, holds, blockers = [], [], []
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            errors.append(f"allocator_queue[{index}]: expected a mapping")
            continue
        program = entry.get("program")
        if program:
            text = str(program).strip()
            if text.startswith("queue:"):
                queue_key, program = text, None
            else:
                try:
                    queue_key = canonical_program(text)
                except ValueError:
                    errors.append(f"allocator_queue[{index}]: invalid program handle {program!r}")
                    continue
                if _strict_core(queue_key) is None:
                    errors.append(f"allocator_queue[{index}]: invalid program handle {program!r}")
                    continue
                program = queue_key
        else:
            queue_key = str(entry.get("queue_key") or "")
            if not queue_key:
                errors.append(f"allocator_queue[{index}]: a program or queue_key is required")
                continue
        klass = entry.get("class")
        if klass in (None, ""):
            queue_class = "important"
        elif klass == "ordinary":
            queue_class = "important"
        elif klass in ("critical", "important", "background"):
            queue_class = klass
        else:
            queue_class = "important"
            warnings.append(f"{queue_key}: class {klass!r} coerced to 'important' (parse_queue rule)")
        care = str(entry.get("care") or "").strip().lower() or "flexible"
        if care not in ("flexible", "open", "careful", "strict"):
            warnings.append(f"{queue_key}: unknown care {care!r} kept as written")
        state = str(entry.get("state") or "active")
        if state not in ("active", "queued", "paused", "halted", "removed"):
            warnings.append(f"{queue_key}: unknown state {state!r} imported as 'active'")
            state = "active"
        queue.append({"queue_key": queue_key, "program": program,
                      "words": str(entry.get("words") or ""), "note": str(entry.get("note") or ""),
                      "class": queue_class, "care": care, "state": state,
                      "unlined": 1 if entry.get("unlined") else 0,
                      "sort_order": int(entry.get("sort_order") or index),
                      "source": "import_w6", "updated_by": "import_w6"})
        hold = entry.get("hold")
        if hold:
            release = str(entry.get("release") or "").strip()
            owner, kind, release_at, found = "manager", "resume", None, []
            if release == "dan":
                owner, kind = "dan", "manual"
            elif release in ("resume", ""):
                owner, kind = "manager", "resume"
            elif release.startswith("sealed"):
                owner, kind, found = "manager", "sealed", _programs(release)
            elif release.startswith("at "):
                owner, kind = "manager", "at"
                release_at = _ts(release[3:].strip(), f"{queue_key} hold release", errors)
            else:
                warnings.append(f"{queue_key}: unknown release {release!r} imported as resume")
            held_at = _ts(entry.get("held_at"), f"{queue_key} held_at", errors) or at
            hold_id = f"hold:{queue_key}"
            holds.append({"hold_id": hold_id, "queue_key": queue_key, "program": program, "state": "active",
                          "owner_kind": owner, "held_at": held_at, "release_kind": kind,
                          "release_at": release_at, "reason_text": str(hold), "updated_by": "import_w6"})
            blockers.extend({"hold_id": hold_id, "blocker_program": blocker} for blocker in found)
    return queue, holds, blockers


def _spike_rows(data: dict, errors: list) -> tuple[list, list, list]:
    """The live ``spikes`` shape → typed spike rows with their explicit programs and families."""
    spikes = data.get("spikes") or []
    if not isinstance(spikes, list):
        errors.append("spikes: expected a list")
        return [], [], []
    rows, programs, families = [], [], []
    for index, spike in enumerate(spikes):
        if not isinstance(spike, dict):
            errors.append(f"spikes[{index}]: expected a mapping")
            continue
        label = str(spike.get("label") or spike.get("why") or f"spike-{index}")
        starts = _ts(spike.get("from"), f"spike {label} from", errors)
        release_by = _ts(spike.get("release_by"), f"spike {label} release_by", errors)
        if starts is None or release_by is None:
            continue
        if release_by <= starts:
            errors.append(f"spike {label}: release_by must be after from")
            continue
        try:
            pace = float(spike.get("pace"))
        except (TypeError, ValueError):
            errors.append(f"spike {label}: pace must be a number")
            continue
        if not 0 < pace <= 1.0:
            errors.append(f"spike {label}: pace must be greater than 0 and at most 1.0")
            continue
        spike_id = f"spike:{label}:{int(starts)}"
        why = str(spike.get("why") or "")
        rows.append({"spike_id": spike_id, "label": label, "starts_at": starts, "release_by": release_by,
                     "pace": pace, "state": "pending", "note": why, "updated_by": "import_w6"})
        covered = spike.get("for") or []
        covered = [covered] if isinstance(covered, str) else covered
        for program in covered if isinstance(covered, list) else []:
            try:
                key = canonical_program(program)
            except ValueError:
                errors.append(f"spike {label}: invalid program handle {program!r}")
                continue
            if _strict_core(key) is None:
                errors.append(f"spike {label}: invalid program handle {program!r}")
                continue
            programs.append({"spike_id": spike_id, "program": key})
        on = spike.get("on") or []
        on = [on] if isinstance(on, str) else on
        for family in on if isinstance(on, list) else []:
            families.append({"spike_id": spike_id, "family": str(family)})
    return rows, programs, families


def _legacy_actuation(action: dict, index: int, look_id: str, at: float, errors: list) -> dict | None:
    """One journal/look action as a typed actuation; delivery strings map losslessly onto the enum."""
    kind = str(action.get("kind") or "steer")
    if kind not in _KINDS:
        kind = "steer"
    subject = action.get("program") or action.get("key") or action.get("subject") or "import"
    try:
        subject = canonical_program(subject)
    except ValueError:
        subject = str(subject)
    receipt = action.get("receipt") if isinstance(action.get("receipt"), dict) else {}
    result = action.get("result") if isinstance(action.get("result"), dict) else {}
    attempted = bool(action.get("attempted", True))
    submission = _DELIVERY.get(str(receipt.get("delivery_state") or "").lower(),
                               "uncertain" if attempted else "skipped")
    if submission not in _SUBMISSION:
        submission = "uncertain"
    application = "applied" if result.get("exit_code") == 0 else ("failed" if attempted else "pending")
    if application not in _APPLICATION:
        application = "pending"
    started_root = None
    started = action.get("started_root")
    if started not in (None, ""):
        started_root = _strict_core(started)
        if started_root is None:
            errors.append(f"{look_id} action {index}: started_root is not a canonical [ap:CORE]: {started!r}")
    what = f"{look_id} action {index}"
    return {"actuation_id": str(action.get("id") or f"look:{int(at)}:{index}"),
            "look_id": str(look_id), "slot": index, "kind": kind, "subject": subject,
            "mode": "live" if attempted else "dry_run",
            "submission_state": submission, "application_state": application,
            "started_root": started_root,
            "line_changed": 1 if action.get("line_changed") else 0,
            "seat_changed": 1 if action.get("seat_changed") else 0,
            "credit_at_change_json": _json_object(action.get("credit_at_change"),
                                                  f"{what} credit_at_change", errors),
            "line_credit_at_change_json": _json_object(action.get("line_credit_at_change"),
                                                       f"{what} line_credit_at_change", errors),
            "detail_json": json.dumps({"legacy": {key: action.get(key) for key in action}},
                                      ensure_ascii=False, default=str),
            "at": _ts(action.get("at"), "legacy action at", errors) or at}


def _normalize_actuations(actuations: list[dict]) -> list[dict]:
    """One row per actuation id, and never two rows on one ``UNIQUE(look_id, slot)`` pair."""
    seen: set = set()
    unique: list[dict] = []
    for row in actuations:
        ident = row.get("actuation_id")
        if ident in seen:
            continue
        seen.add(ident)
        unique.append(row)
    taken: dict[str, set] = {}
    for row in unique:
        slots = taken.setdefault(str(row["look_id"]), set())
        slot = int(row["slot"])
        while slot in slots:
            slot += 1
        row["slot"] = slot
        slots.add(slot)
    return unique


def _resolve_legacy_steers(store, actuations: list[dict]) -> tuple[list[dict], list[dict]]:
    """Give every historical live steer a schema-legal home without weakening the steer CHECK.

    A live steer whose Mail row still exists gets its matching ``alloc_directives`` row synthesized and keeps both
    ``directive_id`` and ``message_id``; a pre-Mail steer (no ``msg_messages`` row, or no canonical program) becomes a
    ``policy_sync`` carrying every legacy field under ``detail_json["legacy"]``. No ``msg_messages`` row is ever
    fabricated, and ``schema.py:268`` is never touched.
    """
    rows = [dict(row) for row in actuations]
    if not rows:
        return [], rows
    messages: set = set()
    if _table_exists(store, "msg_messages"):
        messages = {str(row["id"]) for row in store.read("SELECT id FROM msg_messages")}
    effective: set = set()
    if _table_exists(store, "alloc_directives"):
        effective = {str(row["program"]) for row in store.read(
            "SELECT program FROM alloc_directives WHERE disposition='effective'")}
    candidates: list[tuple[dict, dict, dict, str]] = []
    for row in rows:
        if (row.get("kind") != "steer" or row.get("mode") != "live"
                or row.get("submission_state") in _UNSENT):
            continue
        try:
            detail = json.loads(row.get("detail_json") or "{}")
        except (TypeError, ValueError):
            detail = {}
        if not isinstance(detail, dict):
            detail = {}
        legacy = detail.get("legacy") if isinstance(detail.get("legacy"), dict) else {}
        receipt = legacy.get("receipt") if isinstance(legacy.get("receipt"), dict) else {}
        message_id = receipt.get("message_id")
        if message_id is not None and str(message_id) in messages and _strict_core(row.get("subject")):
            candidates.append((row, detail, legacy, str(message_id)))
            continue
        detail["legacy_kind"] = "steer"
        row["kind"] = "policy_sync"
        row["directive_id"] = None
        row["message_id"] = None
        row["detail_json"] = json.dumps(detail, ensure_ascii=False, default=str)
    newest: dict[str, tuple[tuple[float, str], dict]] = {}
    for row, _detail, _legacy, _message in candidates:
        key = (float(row.get("at") or 0), str(row.get("actuation_id") or ""))
        current = newest.get(str(row.get("subject")))
        if current is None or key > current[0]:
            newest[str(row.get("subject"))] = (key, row)
    synthesized: list[dict] = []
    for row, _detail, legacy, message_id in candidates:
        program = _strict_core(row.get("subject"))
        if program is None:
            continue
        directive_id = f"legacy-directive:{row.get('actuation_id')}"
        current = newest.get(str(row.get("subject")))
        claim = program not in effective and current is not None and current[1] is row
        after = legacy.get("after") if isinstance(legacy.get("after"), dict) else {}
        lines = after.get("lines")
        has_lines = 1 if isinstance(lines, int) and not isinstance(lines, bool) and lines >= 0 else 0
        verb = str(legacy.get("verb") or "").strip().lower()
        if verb not in ("run", "pause", "halt", "stop"):
            verb = "run"
        payload = json.dumps({"legacy_directive": directive_id, "program": program, "verb": verb,
                              "at": row.get("at"), "message_id": message_id},
                             ensure_ascii=False, sort_keys=True)
        synthesized.append({"directive_id": directive_id,
                            "payload_sha256": hashlib.sha256(payload.encode("utf-8")).hexdigest(),
                            "look_id": str(row.get("look_id") or ""), "program": program, "verb": verb,
                            "disposition": "effective" if claim else "superseded",
                            "supersedes_directive_id": None,
                            "has_lines": has_lines, "lines": int(lines) if has_lines else None,
                            "lines_held_by_dan": 0, "has_audit_level": 0, "audit_level": None,
                            "has_seats": 0, "has_closed_families": 0, "closed_families_json": "[]",
                            "has_wait": 0, "wait_until": None, "wait_reason": "", "wait_account": "",
                            "why": str(legacy.get("why") or ""),
                            "rendered_text": str(legacy.get("text") or ""),
                            "created_at": float(row.get("at") or 0), "created_by": "import_w6"})
        row["directive_id"] = directive_id
        row["message_id"] = message_id
        if claim:
            effective.add(program)
    return synthesized, rows


def _state_rows(state_dir: Path | None, at: float, errors: list) -> tuple[dict, dict, list, list]:
    """Legacy ``state.json`` + ``looks/*.json`` + ``.problem.json`` evidence → look/program fields and actuations."""
    look: dict = {}
    programs: dict = {}
    actuations: list[dict] = []
    artifacts: list[dict] = []
    if state_dir is None:
        return look, programs, actuations, artifacts
    state_dir = Path(state_dir)
    state_path = state_dir / "state.json"
    if state_path.is_file():
        try:
            legacy = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            errors.append(f"state.json: {error}")
            legacy = {}
        if isinstance(legacy, dict):
            if legacy.get("mode") in ("dry_run", "acting"):
                look["loop_mode"] = legacy["mode"]
            if "frozen" in legacy:
                look["loop_frozen"] = int(bool(legacy["frozen"]))
            if isinstance(legacy.get("acting_on"), list):
                look["acting_on_json"] = json.dumps(legacy["acting_on"], ensure_ascii=False)
            if legacy.get("last_look_at") is not None:
                look["look_at"] = _ts(legacy["last_look_at"], "state.json last_look_at", errors)
            if isinstance(legacy.get("login_stands"), dict):
                look["login_stands_json"] = json.dumps(legacy["login_stands"], ensure_ascii=False)
            cursor = legacy.get("spend_cursor")
            if isinstance(cursor, dict):
                if cursor.get("at") is not None:
                    look["spend_cursor_at"] = _ts(cursor["at"], "state.json spend_cursor.at", errors)
                if cursor.get("started_at") is not None:
                    look["spend_started_at"] = _ts(cursor["started_at"], "state.json spend_cursor.started_at",
                                                   errors)
                if isinstance(cursor.get("seen"), dict):
                    look["spend_seen_json"] = json.dumps(cursor["seen"], ensure_ascii=False, sort_keys=True)
            defaults = legacy.get("defaults") if isinstance(legacy.get("defaults"), dict) else {}
            last_look = legacy.get("last_look_id", defaults.get("last_look_id"))
            if last_look is not None:
                look["last_look_id"] = str(last_look)
            for field in ("chatgpt_edge_anchor", "chatgpt_edge_reset_at", "openrouter_dollars_a_day",
                          "claude_reserve_points_a_day"):
                if field not in look and legacy.get(field, defaults.get(field)) is not None:
                    number = _number_field(legacy.get(field, defaults.get(field)), f"state.json {field}", errors)
                    if number is not None:
                        look[field] = number
            if isinstance(legacy.get("programs"), dict):
                programs = _program_entries(legacy["programs"], errors)
    settings_path = state_dir / "settings.json"
    if settings_path.is_file():
        try:
            settings = json.loads(settings_path.read_text(encoding="utf-8"))
            if isinstance(settings, dict):
                for field in ("openrouter_dollars_a_day", "claude_reserve_points_a_day"):
                    if field not in look and settings.get(field) is not None:
                        number = _number_field(settings[field], f"settings.json {field}", errors)
                        if number is not None:
                            look[field] = number
            else:
                errors.append("settings.json: expected one JSON object")
        except (OSError, ValueError) as error:
            errors.append(f"settings.json: {error}")
    looks = state_dir / "looks"
    if looks.is_dir():
        for path in sorted(looks.glob("*.json")):
            if path.name.endswith(".problem.json"):
                continue
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as error:
                errors.append(f"{path.name}: {error}")
                continue
            if not isinstance(payload, dict):
                errors.append(f"{path.name}: expected one JSON object")
                continue
            look_at = _ts(payload.get("look"), f"{path.name} look", errors) or at
            look_id = f"look:{int(look_at)}:{path.stem}"
            for index, action in enumerate(payload.get("actions") or []):
                if not isinstance(action, dict):
                    errors.append(f"{path.name} action {index}: expected a mapping")
                    continue
                actuations.append(_legacy_actuation(action, index, look_id, look_at, errors))
            problem = path.with_name(path.stem + ".problem.json")
            if problem.is_file():
                try:
                    blob = problem.read_bytes()
                    schema_name = str(json.loads(blob.decode("utf-8")).get("schema") or "")
                except (OSError, ValueError) as error:
                    errors.append(f"{problem.name}: {error}")
                    continue
                artifacts.append({"artifact_id": f"problem:{look_id}", "look_id": look_id,
                                  "artifact_kind": "problem_input", "path": str(problem),
                                  "sha256": hashlib.sha256(blob).hexdigest(), "size_bytes": len(blob),
                                  "schema_name": schema_name, "reclaim_eligible": 0, "created_at": look_at})
    actions_db = state_dir / "actions.sqlite3"
    if actions_db.is_file():
        try:
            with sqlite3.connect(f"{actions_db.resolve().as_uri()}?mode=ro", uri=True) as conn:
                conn.row_factory = sqlite3.Row
                for row in conn.execute("SELECT * FROM journal ORDER BY rowid"):
                    raw = dict(row)
                    payload = raw.get("payload")
                    if isinstance(payload, (bytes, bytearray)):
                        payload = payload.decode("utf-8", "replace")
                    if isinstance(payload, str) and payload.strip():
                        try:
                            action = json.loads(payload)
                        except ValueError as error:
                            errors.append(f"actions.sqlite3 journal {raw.get('event')}: {error}")
                            continue
                        if not isinstance(action, dict):
                            errors.append(f"actions.sqlite3 journal {raw.get('event')}: "
                                          "payload is not one JSON object")
                            continue
                    else:
                        action = dict(raw)
                    look_id = str(raw.get("look") or f"journal:{raw.get('event')}")
                    slot = int(raw["slot"]) if raw.get("slot") is not None else len(actuations)
                    action.setdefault("id", f"journal:{raw.get('event')}:{slot}")
                    action.setdefault("at", at)
                    actuations.append(_legacy_actuation(action, slot, look_id, at, errors))
        except sqlite3.Error as error:
            errors.append(f"actions.sqlite3: {error}")
    return look, programs, _normalize_actuations(actuations), artifacts


def _program_entries(raw: dict, errors: list) -> dict:
    """Every ``state.json`` program entry, with its key and its typed fields checked before any write."""
    programs: dict = {}
    for name, entry in raw.items():
        if _program_key(name) is None:
            errors.append(f"state.json programs: invalid program key {name!r} "
                          "(expected [ap:CORE] or queue:<hex>)")
            continue
        if not isinstance(entry, dict):
            errors.append(f"state.json programs[{name}]: expected a mapping")
            continue
        started_root = entry.get("started_root")
        if started_root not in (None, "") and _strict_core(started_root) is None:
            errors.append(f"state.json programs[{name}]: started_root is not a canonical [ap:CORE]: "
                          f"{started_root!r}")
            continue
        for field in ("stand_since", "since", "last_steer_at", "line_change_at", "pinned_until"):
            if entry.get(field) is not None and _as_number(entry[field]) is None:
                errors.append(f"state.json programs[{name}]: {field} is not a number: {entry[field]!r}")
        programs[name] = entry
    return programs


def _protected(old: dict | None, source_at: float | None, imported_at: float | None) -> bool:
    """A database row that a post-cutover writer owns, matched against the source's own freshness.

    A row written by anything but ``import_w6`` is always preserved. A row ``import_w6`` wrote is refreshed only from a
    source that is newer than both itself and the last import; ``imported_w6_at`` moves with a real import, so a row an
    earlier import wrote is never mistaken for a post-cutover edit.
    """
    if old is None:
        return False
    if old.get("updated_by") not in (None, "", "import_w6"):
        return True
    updated_at = old.get("updated_at")
    if updated_at is None:
        return False
    floor = float(updated_at)
    ceiling = source_at
    if imported_at is not None and (ceiling is None or float(imported_at) > float(ceiling)):
        ceiling = imported_at
    return ceiling is not None and floor > float(ceiling)


def _diff(store, table_rows: dict, at: float, *, imported_at: float | None = None,
          source_times: dict | None = None) -> dict:
    """Every desired row against SQLite: what must be inserted, what really changed, and what a newer row protects.

    A versioned row is protected when the database is newer than the source it came from (a post-cutover edit), or
    when a previous import exists and the row was written by anything other than ``import_w6`` or is newer than that
    import. A protected ladder never has its rungs replaced.
    """
    plan = {"inserts": {}, "updates": {}, "skipped": []}
    times = dict(source_times or {})

    def source_at(table):
        value = times.get(table)
        return at if value is None else float(value)

    def compare(table, rows, key_columns, fields, versioned=False):
        existing = _existing(store, table, key_columns)
        inserts, updates = [], []
        for row in rows or ():
            key = tuple(row[column] for column in key_columns)
            old = existing.get(key)
            if old is None:
                inserts.append(row)
            elif any(old.get(field) != row.get(field) for field in fields):
                if versioned and _protected(old, source_at(table), imported_at):
                    plan["skipped"].append(f"{table}:{':'.join(str(part) for part in key)}")
                else:
                    updates.append(row)
        plan["inserts"][table] = inserts
        plan["updates"][table] = updates

    compare("alloc_queue", table_rows["alloc_queue"], ("queue_key",), _QUEUE_FIELDS, versioned=True)
    compare("alloc_holds", table_rows["alloc_holds"], ("hold_id",), _HOLD_FIELDS, versioned=True)
    compare("alloc_spikes", table_rows["alloc_spikes"], ("spike_id",), _SPIKE_FIELDS, versioned=True)
    compare("alloc_ladders", table_rows["alloc_ladders"], ("ladder_id",), _LADDER_FIELDS, versioned=True)
    compare("alloc_directives", table_rows.get("alloc_directives") or [], ("directive_id",), (),
            versioned=False)
    compare("alloc_actuations", table_rows["alloc_actuations"], ("actuation_id",), (), versioned=False)
    compare("alloc_artifacts", table_rows["alloc_artifacts"], ("artifact_id",), (), versioned=False)
    plan["inserts"]["alloc_hold_blockers"] = [
        row for row in table_rows["alloc_hold_blockers"]
        if (row["hold_id"], row["blocker_program"])
        not in _existing(store, "alloc_hold_blockers", ("hold_id", "blocker_program"))]
    plan["inserts"]["alloc_spike_programs"] = [
        row for row in table_rows["alloc_spike_programs"]
        if (row["spike_id"], row["program"])
        not in _existing(store, "alloc_spike_programs", ("spike_id", "program"))]
    plan["inserts"]["alloc_spike_families"] = [
        row for row in table_rows["alloc_spike_families"]
        if (row["spike_id"], row["family"])
        not in _existing(store, "alloc_spike_families", ("spike_id", "family"))]
    # A ladder's rungs travel with it: an updated or new ladder replaces its whole rung set.
    existing_rungs = _existing(store, "alloc_ladder_rungs", ("ladder_id", "tier", "ordinal"))
    desired = {}
    for row in table_rows["alloc_ladder_rungs"]:
        desired.setdefault(row["ladder_id"], []).append(row)
    changed = set(desired)
    changed |= {row["ladder_id"] for row in plan["inserts"]["alloc_ladders"]}
    replace = set()
    for ladder_id in changed:
        old = {(tier, ordinal): row for (lid, tier, ordinal), row in existing_rungs.items() if lid == ladder_id}
        new = {(row["tier"], row["ordinal"]): row for row in desired.get(ladder_id, [])}
        if set(old) != set(new) or any(
                any(old[key].get(field) != new[key].get(field) for field in _RUNG_FIELDS) for key in new):
            replace.add(ladder_id)
    existing_ladders = _existing(store, "alloc_ladders", ("ladder_id",))
    protected = set(plan["skipped"])
    for ladder_id in sorted(replace):
        marker = f"alloc_ladders:{ladder_id}"
        if marker in protected or _protected(existing_ladders.get((ladder_id,)),
                                             source_at("alloc_ladders"), imported_at):
            replace.discard(ladder_id)
            if marker not in plan["skipped"]:
                plan["skipped"].append(marker)
    plan["replace_rungs"] = sorted(replace)
    plan["desired_rungs"] = table_rows["alloc_ladder_rungs"]
    return plan


def _insert(tx, table: str, row: dict) -> None:
    keys = list(row)
    tx.execute(f"INSERT INTO {table} ({','.join(keys)}) VALUES ({','.join('?' for _ in keys)})",
               tuple(row[key] for key in keys))


def _update(tx, table: str, key: dict, row: dict) -> None:
    sets = [f"{column}=?" for column in row]
    where = [f"{column}=?" for column in key]
    tx.execute(f"UPDATE {table} SET {','.join(sets)} WHERE {' AND '.join(where)}",
               tuple(row.values()) + tuple(key.values()))


def _imported_at(store) -> float | None:
    if not _table_exists(store, "alloc_look_state"):
        return None
    rows = store.read("SELECT imported_w6_at FROM alloc_look_state WHERE scope='*'")
    return rows[0]["imported_w6_at"] if rows else None


def _apply_look(tx, look: dict, programs: dict, at: float, *, imported_before: float | None = None,
                state_source_at: float | None = None, advance_stamp: bool = False) -> int:
    """Apply legacy loop/checkpoint and per-program ledger fields; stamp write admission, advancing it with a real
    import so an earlier import's own rows are never mistaken for newer post-cutover edits."""
    changes = 0
    current = tx.execute("SELECT * FROM alloc_look_state WHERE scope='*'").fetchone()
    if current is None:
        tx.execute("INSERT INTO alloc_look_state (scope, hard_accounts, closed_routes, watch_accounts, look_at, "
                   "version, imported_w6_at) VALUES ('*', '[]', '{}', '[]', 0, 0, NULL)")
        changes += 1
        current = tx.execute("SELECT * FROM alloc_look_state WHERE scope='*'").fetchone()
    if look:
        row = {key: value for key, value in look.items() if key in _LOOK_FIELDS and value is not None}
        stale = imported_before is not None and current is not None and (
            int(current["version"] or 0) > 0
            or float(current["look_at"] or 0) > float(imported_before)
            or (state_source_at is not None and float(current["look_at"] or 0) > float(state_source_at)))
        if row and not stale and (current is None or any(current[key] != value for key, value in row.items())):
            _update(tx, "alloc_look_state", {"scope": "*"}, row)
            changes += 1
    stamped = (tx.execute("UPDATE alloc_look_state SET imported_w6_at=? WHERE scope='*'", (at,)).rowcount
               if advance_stamp else
               tx.execute("UPDATE alloc_look_state SET imported_w6_at=? WHERE scope='*' AND "
                          "imported_w6_at IS NULL", (at,)).rowcount)
    changes += stamped
    for program, entry in (programs or {}).items():
        if not isinstance(entry, dict):
            continue
        key = _program_key(program)
        if key is None:
            continue
        row = tx.execute("SELECT queue_key, window_ledger_json, demand_exposure_json, start_attempted, started_root, "
                         "pinned_until, updated_at, updated_by FROM alloc_queue "
                         "WHERE queue_key=? OR program=?", (key, key)).fetchone()
        if row is None:
            continue
        fresh = (row["updated_by"] == "import_w6" and row["updated_at"] is not None
                 and float(row["updated_at"]) == float(at))
        if imported_before is not None and not fresh and _protected(dict(row), state_source_at, imported_before):
            continue
        clauses, values = [], []
        if isinstance(entry.get("window_ledger"), dict):
            clauses.append("window_ledger_json=?")
            values.append(json.dumps(entry["window_ledger"], ensure_ascii=False, sort_keys=True))
        if isinstance(entry.get("demand_exposure"), list):
            clauses.append("demand_exposure_json=?")
            values.append(json.dumps(entry["demand_exposure"], ensure_ascii=False))
        if "start_attempted" in entry:
            clauses.append("start_attempted=?")
            values.append(1 if entry["start_attempted"] else 0)
        started_root = _strict_core(entry.get("started_root"))
        if started_root is not None:
            clauses.append("started_root=?")
            values.append(started_root)
        if entry.get("pinned_until") is not None:
            clauses.append("pinned_until=?")
            values.append(float(entry["pinned_until"]))
        dwell = entry.get("stand_since", entry.get("since"))
        if dwell is not None:
            clauses.append("stand_since=?")
            values.append(float(dwell))
        if entry.get("last_steer_at") is not None:
            clauses.append("last_steer_at=?")
            values.append(float(entry["last_steer_at"]))
        if entry.get("line_change_at") is not None:
            clauses.append("line_change_at=?")
            values.append(float(entry["line_change_at"]))
        if "line_credit_initialized" in entry:
            clauses.append("line_credit_initialized=?")
            values.append(1 if entry["line_credit_initialized"] else 0)
        if clauses:
            tx.execute(f"UPDATE alloc_queue SET {','.join(clauses)} WHERE queue_key=?",
                       (*values, row["queue_key"]))
            changes += 1
    return changes


def check_cutover_drain(*, repo_root: Path | None = None) -> list[str]:
    """Prove every pre-cutover writer is drained; → blocking errors (empty means safe to apply)."""
    current, root, error = _resolve_git_context(repo_root)
    if error or current is None or root is None:
        return [error or "the current commit cannot be read"]
    errors: list[str] = []

    def contains(candidate):
        if not candidate:
            return False
        if candidate == current:
            return True
        try:
            done = subprocess.run(["git", "-C", str(root), "merge-base", "--is-ancestor", current, candidate],
                                  capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return False
        return done.returncode == 0

    keeper = None
    try:
        import oc_engine
        from engine.store import Store

        beat = None
        try:
            with Store.reader() as store:
                rows = store.read("SELECT * FROM engine_heartbeat WHERE id=1")
                if rows:
                    beat = dict(rows[0])
                    for key in ("steps", "errors"):
                        beat[key] = json.loads(beat.get(key) or "{}")
                    if isinstance(beat.get("steps"), dict):
                        beat["source"] = beat["steps"].pop("source", None)
        except Exception:  # noqa: BLE001 — no readable heartbeat is unknown, never a pass
            beat = None
        keeper = (oc_engine.keeper_source(beat, oc_engine.unit_state()) or {}).get("commit")
    except Exception as error:  # noqa: BLE001 — an unreadable keeper identity is a blocking doubt
        errors.append(f"the engine keeper's source cannot be read ({type(error).__name__}: {error})")
    if keeper is None:
        errors.append("oc-engine.service has no readable source commit")
    elif not contains(keeper):
        errors.append(f"oc-engine.service runs {keeper}, which does not contain {current}")
    pane = None
    try:
        import urllib.request
        with urllib.request.urlopen("http://127.0.0.1:9911/api/pane-quiet", timeout=5) as response:
            payload = json.loads(response.read().decode("utf-8"))
        pane = ((payload or {}).get("companion_source") or {}).get("commit")
    except Exception as error:  # noqa: BLE001 — an unreachable Manager App is a blocking doubt
        errors.append(f"the Manager App's companion source cannot be read ({type(error).__name__}: {error})")
    if pane is None:
        errors.append("transcription-pane has no readable companion_source.commit")
    elif not contains(pane):
        errors.append(f"transcription-pane runs {pane}, which does not contain {current}")
    try:
        done = subprocess.run(["systemctl", "--user", "is-active", "opencode-allocator.timer"],
                              capture_output=True, text=True, timeout=5)
        if done.stdout.strip() == "active":
            errors.append("opencode-allocator.timer is active")
    except (OSError, subprocess.SubprocessError) as error:
        errors.append(f"opencode-allocator.timer cannot be read ({error})")
    try:
        from published_source import commit_from_cmdline
    except Exception:  # noqa: BLE001 — without the witness, the residual scan cannot prove a drain
        return errors + ["published_source.commit_from_cmdline is unavailable: the process drain cannot be proved"]
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit() or int(entry.name) == os.getpid():
            continue
        try:
            argv = (entry / "cmdline").read_bytes().decode("utf-8", "replace").split("\x00")
        except OSError:
            continue
        if not any(any(name in arg for name in _WRITERS) for arg in argv):
            continue
        commit = commit_from_cmdline(argv)
        if commit and not contains(commit):
            errors.append(f"pre-cutover writer pid {entry.name} ({commit})")
    return errors


# @beacon[
#   id=engine-alloc@import_w6,
#   slice_labels=opc-allocator,opc-engine,
#   kind=ast,
#   comment=One-time fail-closed legacy import: parses the queue and ladder notes, the pre-cutover crunch overlay, state.json (dwell, credit and budget fields, unrooted queue keys), real actions.sqlite3 journal payloads and old look evidence with the exact field map; synthesizes the alloc_directives row behind every Mail-bearing live steer and rehomes a pre-Mail steer as policy_sync (never weakening the steer CHECK or fabricating a message); dry-run writes nothing; apply inserts absent rows, updates only real changes not newer than the source or than the last import, never replaces a protected ladder's rungs, advances the imported_w6_at stamp with each real import so an earlier import's rows are never mistaken for newer edits (an identical re-run writes nothing and stays byte-identical), and bumps ladders_revision only when ladders or rungs moved.,
# ]
def import_w6(store, *, queue_note=None, ladders_note=None, crunch_path=None, crunch_git_rev=None,
              no_crunch_overlay: bool = False, state_dir=None, dry_run: bool = True, now: float | None = None,
              repo_root: Path | None = None) -> dict:
    """Import the legacy allocator generation once; → a report with counts, warnings, errors and skips."""
    at = float(time.time() if now is None else now)
    errors: list[str] = []
    warnings: list[str] = []
    imported_before = _imported_at(store)
    root = Path(repo_root) if repo_root is not None else Path(__file__).resolve().parents[3]
    crunch = _load_crunch(crunch_path=crunch_path, crunch_git_rev=crunch_git_rev, root=root, errors=errors)
    if crunch is None and not no_crunch_overlay:
        try:
            if _existing_crunch(store) == 0:
                errors.append("missing_crunch_overlay: pass --crunch-file, --crunch-git-rev or --no-crunch-overlay")
        except Exception as error:  # noqa: BLE001 — unreadable storage is an error, never a silent skip
            errors.append(f"crunch overlay: {error}")
    queue_data = _yaml_data(queue_note, "queue note", errors)
    ladder_data = _yaml_data(ladders_note, "ladders note", errors)
    queue, holds, blockers = _queue_rows(queue_data, at, errors, warnings)
    spikes, spike_programs, spike_families = _spike_rows(queue_data, errors)
    ladders, rungs = [], []
    seat_ladders = ladder_data.get("seat_ladders")
    if isinstance(seat_ladders, dict):
        for name, body in seat_ladders.items():
            built = _ladder_rows(str(name), body, "global", "*", errors)
            if built:
                ladders.append(built["ladder"])
                rungs.extend(built["rungs"])
    elif seat_ladders is not None:
        errors.append("seat_ladders: expected a mapping")
    if crunch:
        for name, body in crunch.items():
            built = _ladder_rows(str(name), body, "crunch_overlay", "boom", errors)
            if built:
                ladders.append(built["ladder"])
                rungs.extend(built["rungs"])
    look, programs, actuations, artifacts = _state_rows(
        Path(state_dir) if state_dir is not None else None, at, errors)
    if errors:
        return {"dry_run": bool(dry_run), "counts": {}, "warnings": warnings, "errors": errors,
                "skipped_newer_in_db": [], "imported_w6_at": None}
    directives, actuations = _resolve_legacy_steers(store, actuations)
    state_source_at = None
    if state_dir is not None:
        try:
            state_path = Path(state_dir) / "state.json"
            if state_path.is_file():
                state_source_at = state_path.stat().st_mtime
        except OSError:
            state_source_at = None
    queue_source_at = _source_at(queue_note, imported_before, at)
    ladders_source_at = _source_at(ladders_note, imported_before, at)
    table_rows = {"alloc_queue": queue, "alloc_holds": holds, "alloc_hold_blockers": blockers,
                  "alloc_spikes": spikes, "alloc_spike_programs": spike_programs,
                  "alloc_spike_families": spike_families, "alloc_ladders": ladders,
                  "alloc_ladder_rungs": rungs, "alloc_directives": directives,
                  "alloc_actuations": actuations, "alloc_artifacts": artifacts}
    plan = _diff(store, table_rows, at, imported_at=imported_before,
                 source_times={"alloc_queue": queue_source_at, "alloc_holds": queue_source_at,
                               "alloc_spikes": queue_source_at, "alloc_ladders": ladders_source_at,
                               "alloc_ladder_rungs": ladders_source_at})
    counts: dict = {}
    for table, rows in plan["inserts"].items():
        if rows:
            counts[table] = {"inserted": len(rows), "updated": 0}
    for table, rows in plan["updates"].items():
        if rows:
            counts.setdefault(table, {"inserted": 0, "updated": 0})["updated"] = len(rows)
    if plan["replace_rungs"]:
        inserts = sum(1 for row in plan["desired_rungs"] if row["ladder_id"] in set(plan["replace_rungs"]))
        counts.setdefault("alloc_ladder_rungs", {"inserted": 0, "updated": 0})["inserted"] += inserts
    report = {"dry_run": bool(dry_run), "counts": counts, "warnings": warnings, "errors": [],
              "skipped_newer_in_db": plan["skipped"], "imported_w6_at": _imported_at(store)}
    if dry_run:
        return report
    Allocator(store)   # writer-only schema initialization; the import itself is the one transaction below
    with store.write("alloc") as tx:
        for table in ("alloc_queue", "alloc_holds", "alloc_spikes", "alloc_ladders", "alloc_directives",
                      "alloc_actuations", "alloc_artifacts", "alloc_hold_blockers", "alloc_spike_programs",
                      "alloc_spike_families"):
            for row in plan["inserts"].get(table) or ():
                if table in ("alloc_queue", "alloc_holds", "alloc_spikes", "alloc_ladders"):
                    row = {**row, "updated_at": at}
                _insert(tx, table, row)
        for ladder_id in plan["replace_rungs"]:
            tx.execute("DELETE FROM alloc_ladder_rungs WHERE ladder_id=?", (ladder_id,))
        for row in plan["desired_rungs"]:
            if row["ladder_id"] in set(plan["replace_rungs"]):
                _insert(tx, "alloc_ladder_rungs", row)
        for table, key_columns in (("alloc_queue", ("queue_key",)), ("alloc_holds", ("hold_id",)),
                                   ("alloc_spikes", ("spike_id",)), ("alloc_ladders", ("ladder_id",))):
            for row in plan["updates"].get(table) or ():
                fields = {"alloc_queue": _QUEUE_FIELDS, "alloc_holds": _HOLD_FIELDS,
                          "alloc_spikes": _SPIKE_FIELDS, "alloc_ladders": _LADDER_FIELDS}[table]
                _update(tx, table, {column: row[column] for column in key_columns},
                        {**{field: row[field] for field in fields}, "updated_at": at,
                         "updated_by": "import_w6"})
        _apply_look(tx, look, programs, at, imported_before=imported_before,
                    state_source_at=state_source_at,
                    advance_stamp=bool(counts) or bool(plan["replace_rungs"]))
        if (plan["inserts"].get("alloc_ladders") or plan["updates"].get("alloc_ladders")
                or plan["replace_rungs"]):
            tx.execute("UPDATE alloc_look_state SET ladders_revision=ladders_revision+1 WHERE scope='*'")
        if counts:
            tx.event("alloc.reconciled", at=at, module="alloc", state="import_w6",
                     tables=json.dumps(sorted(counts), ensure_ascii=False))
    report["imported_w6_at"] = _imported_at(store)
    return report
