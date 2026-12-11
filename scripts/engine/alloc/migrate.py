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
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import time

import yaml

from .store import Allocator, canonical_program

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
                "spend_started_at", "spend_seen_json")


def repo_root() -> Path:
    """This worktree's or checkout's root, from this file's absolute path."""
    return Path(__file__).resolve().parents[3]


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
        try:
            done = subprocess.run(["git", "-C", str(root), "show", f"{crunch_git_rev}:{'/'.join(_CRUNCH)}"],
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
            queue_key = canonical_program(program)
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
            programs.append({"spike_id": spike_id, "program": canonical_program(program)})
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
    started = action.get("started_root")
    return {"actuation_id": str(action.get("id") or f"look:{int(at)}:{index}"),
            "look_id": str(look_id), "slot": index, "kind": kind, "subject": subject,
            "mode": "live" if attempted else "dry_run",
            "submission_state": submission, "application_state": application,
            "started_root": canonical_program(started) if started and _PROGRAM.search(str(started)) else None,
            "detail_json": json.dumps({"legacy": {key: action.get(key) for key in
                                                  ("arguments", "after", "attempted")}},
                                      ensure_ascii=False, default=str),
            "at": _ts(action.get("at"), "legacy action at", errors) or at}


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
            if isinstance(legacy.get("programs"), dict):
                programs = legacy["programs"]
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
                    action = dict(row)
                    action.setdefault("at", at)
                    actuations.append(_legacy_actuation(action, int(action.get("id") or len(actuations)),
                                                        f"journal:{action.get('id')}", at, errors))
        except sqlite3.Error as error:
            errors.append(f"actions.sqlite3: {error}")
    return look, programs, actuations, artifacts


def _diff(store, table_rows: dict, at: float) -> dict:
    """Every desired row against SQLite: what must be inserted, what really changed, and what a newer row protects."""
    plan = {"inserts": {}, "updates": {}, "skipped": []}

    def compare(table, rows, key_columns, fields, versioned=False):
        existing = _existing(store, table, key_columns)
        inserts, updates = [], []
        for row in rows or ():
            key = tuple(row[column] for column in key_columns)
            old = existing.get(key)
            if old is None:
                inserts.append(row)
            elif any(old.get(field) != row.get(field) for field in fields):
                if versioned and old.get("updated_at") is not None and float(old["updated_at"]) > at:
                    plan["skipped"].append(f"{table}:{':'.join(str(part) for part in key)}")
                else:
                    updates.append(row)
        plan["inserts"][table] = inserts
        plan["updates"][table] = updates

    compare("alloc_queue", table_rows["alloc_queue"], ("queue_key",), _QUEUE_FIELDS, versioned=True)
    compare("alloc_holds", table_rows["alloc_holds"], ("hold_id",), _HOLD_FIELDS, versioned=True)
    compare("alloc_spikes", table_rows["alloc_spikes"], ("spike_id",), _SPIKE_FIELDS, versioned=True)
    compare("alloc_ladders", table_rows["alloc_ladders"], ("ladder_id",), _LADDER_FIELDS, versioned=True)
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


def _apply_look(tx, look: dict, programs: dict, at: float) -> int:
    """Apply legacy loop/checkpoint and per-program ledger fields; stamp write admission exactly once."""
    changes = 0
    current = tx.execute("SELECT * FROM alloc_look_state WHERE scope='*'").fetchone()
    if current is None:
        tx.execute("INSERT INTO alloc_look_state (scope, hard_accounts, closed_routes, watch_accounts, look_at, "
                   "version, imported_w6_at) VALUES ('*', '[]', '{}', '[]', 0, 0, NULL)")
        changes += 1
    if look:
        row = {key: value for key, value in look.items() if key in _LOOK_FIELDS and value is not None}
        if row and (current is None or any(current[key] != value for key, value in row.items())):
            _update(tx, "alloc_look_state", {"scope": "*"}, row)
            changes += 1
    stamped = tx.execute("UPDATE alloc_look_state SET imported_w6_at=? WHERE scope='*' AND imported_w6_at IS NULL",
                         (at,)).rowcount
    changes += stamped
    for program, entry in (programs or {}).items():
        if not isinstance(entry, dict):
            continue
        try:
            key = canonical_program(program)
        except ValueError:
            continue
        row = tx.execute("SELECT queue_key, window_ledger_json, demand_exposure_json, start_attempted, started_root, "
                         "pinned_until FROM alloc_queue WHERE program=? OR queue_key=?", (key, program)).fetchone()
        if row is None:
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
        if entry.get("started_root"):
            clauses.append("started_root=?")
            values.append(canonical_program(entry["started_root"]))
        if entry.get("pinned_until") is not None:
            clauses.append("pinned_until=?")
            values.append(float(entry["pinned_until"]))
        if clauses:
            tx.execute(f"UPDATE alloc_queue SET {','.join(clauses)} WHERE queue_key=?",
                       (*values, row["queue_key"]))
            changes += 1
    return changes


def check_cutover_drain(*, repo_root: Path | None = None) -> list[str]:
    """Prove every pre-cutover writer is drained; → blocking errors (empty means safe to apply)."""
    root = Path(repo_root) if repo_root is not None else Path(__file__).resolve().parents[3]
    errors: list[str] = []
    try:
        done = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"],
                              capture_output=True, text=True, timeout=10)
        current = done.stdout.strip()
        if done.returncode or not current:
            return [f"the current commit cannot be read: {(done.stderr or '').strip()[:200]}"]
    except (OSError, subprocess.SubprocessError) as error:
        return [f"the current commit cannot be read: {error}"]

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
#   comment=One-time fail-closed legacy import: parses the queue and ladder notes, the pre-cutover crunch overlay, state.json, actions.sqlite3 and old look evidence with the exact field map; dry-run writes nothing; apply inserts absent rows, updates only real changes not newer than the source, and stamps imported_w6_at once so an identical re-run is byte-identical.,
# ]
def import_w6(store, *, queue_note=None, ladders_note=None, crunch_path=None, crunch_git_rev=None,
              no_crunch_overlay: bool = False, state_dir=None, dry_run: bool = True, now: float | None = None,
              repo_root: Path | None = None) -> dict:
    """Import the legacy allocator generation once; → a report with counts, warnings, errors and skips."""
    at = float(time.time() if now is None else now)
    errors: list[str] = []
    warnings: list[str] = []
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
    table_rows = {"alloc_queue": queue, "alloc_holds": holds, "alloc_hold_blockers": blockers,
                  "alloc_spikes": spikes, "alloc_spike_programs": spike_programs,
                  "alloc_spike_families": spike_families, "alloc_ladders": ladders,
                  "alloc_ladder_rungs": rungs, "alloc_actuations": actuations, "alloc_artifacts": artifacts}
    plan = _diff(store, table_rows, at)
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
        for table in ("alloc_queue", "alloc_holds", "alloc_spikes", "alloc_ladders", "alloc_actuations",
                      "alloc_artifacts", "alloc_hold_blockers", "alloc_spike_programs",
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
        _apply_look(tx, look, programs, at)
        if counts:
            tx.event("alloc.reconciled", at=at, module="alloc", state="import_w6",
                     tables=json.dumps(sorted(counts), ensure_ascii=False))
    report["imported_w6_at"] = _imported_at(store)
    return report
