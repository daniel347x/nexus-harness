"""The one-way migration of live and archived Conductorship history into ``seats_tenures`` (W4-A [ap:97I8G7] §7.2).

``plan_backfill`` reads every program root's ``program_interface.sessions`` AND its whole ``sessions_archive`` chain
(older parts followed through ``earlier``, including legacy ``# … model X variant Y`` YAML comments and legacy
unquoted YAML flow-list or ``{handle: …}`` archive pointers) plus the adopted primary Manager pointer, and returns a
validated ``BackfillPlan`` with zero SQLite writes and zero Workflowy writes.
``apply_backfill`` commits that plan once, never overwriting a tenure key that already exists (a post-cutover launch
is not clobbered by an old migration), and seeds the primary Manager only while nobody holds it. ``verify_parity``
re-reads every planned tenure and proves each row's exact state, an exact open holder for every planned open row, and
that no other planned scope holds a stray open tenure.

Fail-closed by design: a missing or corrupt archive part, an invalid binding/backend, or an invalid Report handle
raises with a diagnostic naming the input, before any write. Historical rows are imported ended with
``ending='unknown_backfill'`` and ``version=1``; only the single newest bound row of an unsealed program whose session
Program Core reads as live becomes the open tenure.

Self-contained on purpose (Guard #2): the engine's Meta must be passed in as ``meta`` (``meta.program`` /
``meta.session`` are called on it), never imported, and this module carries its own YAML/archive reader instead of the
retired ``oc_registry`` readers.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import re
import threading
import time
from dataclasses import dataclass, field

import yaml

import oc_binding

from . import tenures

_FENCE = re.compile(r"```(?:yaml|yml)\s*\n(.*?)```", re.S)
_AP = re.compile(r"\[ap:[A-Za-z0-9]{2,}\]", re.I)
_SESSION = re.compile(
    r"\b(?:cc-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    r"|agy-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
    r"|ses_[A-Za-z0-9_]+)\b")
_COMMENT = re.compile(r"#.*?\bmodel\s+(\S+)(?:\s+variant\s+(\S+))?")
_RUNTIMES = ("claude", "opencode", "antigravity")
_LIVE_STATES = ("starting", "open", "closed")


@dataclass
class BackfillPlan:
    """The validated migration: the typed rows to insert, the primary holder to seed, and what was left out."""
    rows: list[dict] = field(default_factory=list)
    primary: dict | None = None
    skipped_unbound: list[dict] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    programs: list[str] = field(default_factory=list)
    source_rows: dict[str, list[dict]] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"rows": [dict(row) for row in self.rows],
                "primary": dict(self.primary) if self.primary else None,
                "skipped_unbound": len(self.skipped_unbound), "errors": list(self.errors),
                "programs": list(self.programs),
                "source_rows": {program: len(rows) for program, rows in self.source_rows.items()}}


@dataclass
class BackfillResult:
    """What one ``apply_backfill`` committed; ``ok=False`` always means zero SQLite writes."""
    ok: bool
    inserted: int = 0
    skipped_existing: int = 0
    skipped_unbound: int = 0
    primary_seeded: bool = False
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"ok": self.ok, "inserted": self.inserted, "skipped_existing": self.skipped_existing,
                "skipped_unbound": self.skipped_unbound, "primary_seeded": self.primary_seeded,
                "errors": list(self.errors)}


# ---------------------------------------------------------------------------------------------- ports

def _run(value):
    """Await an async Workflowy port without assuming a loop: run it here, else on a private thread loop."""
    if not inspect.isawaitable(value):
        return value
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(value)
    box: dict = {}

    def runner():
        try:
            box["value"] = asyncio.run(value)
        except BaseException as error:  # noqa: BLE001 — re-raised in the caller's thread, with its traceback
            box["error"] = error

    thread = threading.Thread(target=runner, name="tenures-backfill-workflowy", daemon=True)
    thread.start()
    thread.join()
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _note_text(result) -> str:
    """The note body of a ``read_note`` answer: ``(name, note)``, a plain string, or a mapping with a note field."""
    if isinstance(result, str):
        return result
    if isinstance(result, (tuple, list)) and len(result) >= 2:
        return "" if result[1] is None else str(result[1])
    if isinstance(result, dict):
        for key in ("note", "text", "body"):
            if isinstance(result.get(key), str):
                return result[key]
    return "" if result is None else str(result)


def _oc_common():
    """The CLI's module, imported at call time only: the engine package never depends on it at load time."""
    try:
        import oc_common  # noqa: PLC0415 — a scripts-level module, and an isolated engine has none
        return oc_common
    except Exception:  # noqa: BLE001 — no CLI layer beside this engine
        return None


# ---------------------------------------------------------------------------------------------- names

def _program_name(value) -> str:
    text = str(value or "").strip()
    if text.lower().startswith("program:"):
        text = text.split(":", 1)[1].strip()
    return text


def _ap_handle(value) -> str:
    text = _program_name(value)
    if _AP.fullmatch(text):
        return f"[ap:{text[4:-1].upper()}]"
    if re.fullmatch(r"[A-Za-z0-9]{2,}", text):
        return f"[ap:{text.upper()}]"
    return text


def _scope_of(value) -> str:
    return tenures._canon_scope(f"program:{_ap_handle(value)}")


# ---------------------------------------------------------------------------------------------- YAML

def _mappings(note, *, what: str, handle: str) -> list[dict]:
    """Every YAML mapping a note carries: each fenced block it has, else the note itself; corrupt YAML is loud."""
    docs, fenced = [], False
    for body in _FENCE.findall(note or ""):
        fenced = True
        try:
            docs.append(yaml.safe_load(body))
        except yaml.YAMLError as error:
            raise ValueError(f"corrupt {what} YAML in {handle}: {error}") from None
    if not fenced:
        try:
            docs.append(yaml.safe_load(note or ""))
        except yaml.YAMLError as error:
            raise ValueError(f"corrupt {what} YAML in {handle}: {error}") from None
    return [doc for doc in docs if isinstance(doc, dict)]


def _interface(note: str, handle: str) -> dict:
    for doc in _mappings(note, what="program_interface", handle=handle):
        if isinstance(doc.get("program_interface"), dict):
            return doc["program_interface"]
    raise ValueError(f"corrupt program_interface YAML in {handle}: no program_interface mapping")


def _normalize_pointer_text(raw: str) -> str:
    """One archive pointer in its canonical ``[ap:CORE]`` form; an unbracketed flow-list element gains its brackets."""
    text = raw.strip()
    if re.fullmatch(r"ap:[A-Za-z0-9]{2,}", text, re.I):
        return f"[{text}]"
    return text


def _decode_archive_pointer(value, *, where: str, allow_none: bool = True) -> str | None:
    """One ``sessions_archive`` pointer — a string, a one-element YAML flow list or a ``{handle: …}`` mapping — or a
    loud ``ValueError``; a blank pointer is None only where ``allow_none`` says the field itself is optional."""
    if value is None:
        if allow_none:
            return None
        raise ValueError(f"corrupt {where}: empty archive pointer None")
    if isinstance(value, str):
        text = value.strip()
        if text:
            return _normalize_pointer_text(text)
        if allow_none:
            return None
        raise ValueError(f"corrupt {where}: blank archive pointer {value!r}")
    if isinstance(value, list):
        if len(value) == 1 and isinstance(value[0], str) and value[0].strip():
            return _normalize_pointer_text(value[0])
        raise ValueError(f"corrupt {where}: malformed archive pointer {value!r}")
    if isinstance(value, dict):
        raw = value.get("handle")
        if isinstance(raw, str) and raw.strip():
            return _normalize_pointer_text(raw)
        if isinstance(raw, list) and len(raw) == 1 and isinstance(raw[0], str) and raw[0].strip():
            return _normalize_pointer_text(raw[0])
        raise ValueError(f"corrupt {where}: malformed archive pointer {value!r}")
    raise ValueError(f"corrupt {where}: malformed archive pointer {value!r}")


def _archive(note: str, handle: str) -> tuple[dict, list[str], list]:
    for doc in _mappings(note, what="sessions_archive", handle=handle):
        body = doc.get("conductor_sessions_archive")
        if isinstance(body, dict) and isinstance(body.get("sessions"), list):
            earlier = body.get("earlier")
            where = f"sessions_archive.earlier in {handle}"
            if earlier is None:
                links = []
            elif isinstance(earlier, (str, dict)):
                links = [_decode_archive_pointer(earlier, where=where, allow_none=False)]
            elif isinstance(earlier, list):
                links = [_decode_archive_pointer(item, where=where, allow_none=False) for item in earlier]
            else:
                raise ValueError(f"corrupt sessions_archive.earlier in {handle}: malformed value {earlier!r}")
            return body, links, body["sessions"]
    raise ValueError(f"corrupt sessions_archive YAML in {handle}: no conductor_sessions_archive mapping with sessions")


def _read_root(wf, handle: str) -> str:
    try:
        return _note_text(_run(wf.read_note(handle)))
    except Exception as error:  # noqa: BLE001 — any unreadable root fails the whole plan
        raise RuntimeError(f"unreadable program root {handle}: {error}") from None


def _read_part(wf, handle: str) -> str:
    try:
        return _note_text(_run(wf.read_note(handle)))
    except Exception as error:  # noqa: BLE001 — an unreadable archive part fails the whole plan
        raise RuntimeError(f"unreadable sessions_archive part {handle}: {error}") from None


def _archive_parts(wf, pointer: str) -> list[tuple[str, str, list]]:
    """Every part of the chain, oldest first; ``earlier`` links are followed once and cycles are refused."""
    parts, visiting, done = [], set(), set()

    def walk(handle: str) -> None:
        if handle in done:
            return
        if handle in visiting:
            raise ValueError(f"corrupt sessions_archive YAML in {handle}: earlier-part cycle")
        visiting.add(handle)
        note = _read_part(wf, handle)
        _body, earlier, sessions = _archive(note, handle)
        for previous in earlier:
            walk(previous)
        visiting.discard(handle)
        done.add(handle)
        parts.append((handle, note, sessions))

    walk(pointer)
    return parts


def _legacy_comments(texts) -> dict[str, tuple[str, str | None]]:
    """``session → (model, variant)`` from legacy ``# … model X variant Y`` comments beside a bound row."""
    found: dict[str, tuple[str, str | None]] = {}
    for text in texts:
        for line in (text or "").splitlines():
            comment = _COMMENT.search(line)
            if not comment:
                continue
            token = _SESSION.search(line)
            if token:
                found[token.group(0)] = (comment.group(1), comment.group(2))
    return found


def _number_of(row: dict, handle: str) -> int:
    value = row.get("number")
    if isinstance(value, bool) or not isinstance(value, int):
        try:
            value = int(value)
        except (TypeError, ValueError):
            raise ValueError(f"corrupt session row in {handle}: number {row.get('number')!r}") from None
    if value < 1:
        raise ValueError(f"corrupt session row in {handle}: number {value!r}")
    return value


def _merge_rows(parts, root_sessions, root_handle: str) -> dict[int, dict]:
    """Merge by number over the chain (newer parts override older) and then the live root (newest of all)."""
    merged: dict[int, dict] = {}
    for handle, _note, sessions in parts:
        for row in sessions:
            if not isinstance(row, dict):
                raise ValueError(f"corrupt sessions_archive YAML in {handle}: each session row is a mapping")
            merged[_number_of(row, handle)] = dict(row)
    for row in root_sessions:
        if not isinstance(row, dict):
            raise ValueError(f"corrupt program_interface YAML in {root_handle}: each session row is a mapping")
        merged[_number_of(row, root_handle)] = dict(row)
    return merged


# ---------------------------------------------------------------------------------------------- rows

def _text(value) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _briefs(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        return [text] if text else []
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value if item]
    return []


def _silent(entry) -> bool:
    """Whether a coverage entry says its feed could not be read (silent / not offered)."""
    state = entry.get("state") if isinstance(entry, dict) else getattr(entry, "state", entry)
    return str(state or "").strip().lower() in ("silent", "not_offered")


def _open_holder(meta, program: str, row: dict, *, store=None) -> bool:
    """Whether the tenure authority and Program Core read the row's session as the live holder of an unsealed
    program: a populated ``view.conductor`` must name this exact row and be live, and a program whose
    ``seats_tenures`` already has rows never reopens on the index's silence (cold pre-cutover bootstrap still answers)."""
    if meta is None:
        return False
    try:
        view = meta.program(program, index_only=True)
    except Exception:  # noqa: BLE001 — an unreadable program is not a live holder
        return False
    lifecycle = getattr(view, "lifecycle", None) or {}
    if isinstance(lifecycle, dict) and lifecycle.get("sealed"):
        return False
    coverage = getattr(view, "coverage", None) or {}
    entry = coverage.get(row["backend"]) if isinstance(coverage, dict) else None
    if _silent(entry):
        return False
    conductor = getattr(view, "conductor", None)
    if conductor is not None:
        c_num = conductor.get("number") if isinstance(conductor, dict) else getattr(conductor, "number", None)
        c_sid = conductor.get("session") if isinstance(conductor, dict) else getattr(conductor, "session", None)
        if c_num != row["number"] or c_sid != row["session"]:
            return False
        c_state = (conductor.get("lifecycle_state") if isinstance(conductor, dict)
                   else getattr(conductor, "lifecycle_state", None))
        if c_state is not None and c_state not in _LIVE_STATES:
            return False
    elif store is not None and _has_table(store, "seats_tenures"):
        populated = bool(store.read(
            "SELECT 1 FROM seats_tenures WHERE scope=? AND role='conductor' LIMIT 1",
            (row["scope"],),
        ))
        if populated:
            return False
    try:
        session = meta.session(row["session"], index_only=True)
    except Exception:  # noqa: BLE001 — an unreadable session is not live
        return False
    return getattr(session, "lifecycle_state", None) in _LIVE_STATES


def _planned_rows(merged: dict[int, dict], program: str, comments, meta, *, store=None) -> tuple[list[dict], list[dict]]:
    """The typed rows of one program (ended unknown_backfill, newest bound row maybe open) and its reservations."""
    rows, skipped = [], []
    for number in sorted(merged):
        raw = merged[number]
        binding = oc_binding.row_binding(raw)
        backend = binding[0] if binding else None
        sid = oc_binding.row_session_id(raw)
        if backend == "invalid":
            raise ValueError(f"invalid binding/backend in row -{number:03d}: {raw.get('execution')!r}")
        if sid is None:
            skipped.append(dict(raw))
            continue
        if backend not in _RUNTIMES:
            raise ValueError(f"invalid binding/backend in row -{number:03d}: {raw.get('execution')!r}")
        try:
            report_ap = tenures._norm_report_ap(raw.get("report"))
        except ValueError as error:
            raise ValueError(f"invalid report anchor handle in row -{number:03d}: "
                             f"{raw.get('report')!r} ({error})") from None
        execution = raw.get("execution") if isinstance(raw.get("execution"), dict) else {}
        model = _text(execution.get("model"))
        variant = _text(execution.get("variant"))
        legacy = comments.get(sid)
        if legacy:
            model = model or legacy[0]
            variant = variant or legacy[1]
        human = raw.get("human_present")
        rows.append({
            "scope": _scope_of(program), "role": "conductor", "number": number, "sub_ordinal": "",
            "title": f"Conductor -{number:03d}", "session": sid, "backend": tenures.backend_of(sid),
            "dock_ap": tenures._norm_dock_ap(raw.get("dock_ap")),
            "record_dock_uuid": _text(raw.get("record_dock_uuid")),
            "report_ap": report_ap, "briefs": _briefs(raw.get("briefs")),
            "authority": _text(raw.get("authority")), "entry_action": _text(raw.get("entry_action")),
            "human_present": (1 if human else 0) if isinstance(human, bool) else None,
            "model": model, "variant": variant, "started_at": None, "ended_at": None,
            "state": "ended", "ending": "unknown_backfill", "source": "backfill", "version": 1,
        })
    if rows:
        newest = max(rows, key=lambda row: row["number"])
        if _open_holder(meta, program, newest, store=store):
            newest["state"], newest["ending"] = "open", None
    return rows, skipped


# ---------------------------------------------------------------------------------------------- primary

def _has_table(store, name: str) -> bool:
    try:
        return bool(store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)))
    except Exception:  # noqa: BLE001 — an unreadable schema is an absent optional table
        return False


def _open_primary(store) -> bool:
    if not _has_table(store, "seats_tenures"):
        return False
    return bool(store.read("SELECT 1 FROM seats_tenures WHERE scope='' AND role='primary' AND state='open' LIMIT 1"))


def _manager_pointer(config_path) -> tuple[int, str, str] | None:
    """``(number, sub_ordinal, title)`` from the CLI config's ``manager_session`` (``381-a``), or None."""
    path = config_path
    if path is None:
        common = _oc_common()
        path = getattr(common, "CONFIG_PATH", None) if common is not None else None
    if path is None:
        return None
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    text = str((data or {}).get("manager_session") or "").strip()
    match = re.fullmatch(r"(\d+)(?:-([a-z]))?", text)
    if not match:
        return None
    number, sub = int(match.group(1)), match.group(2) or ""
    title = f"Manager-Session-{number:03d}" + (f"-{sub}" if sub else "")
    return number, sub, title


def _binding_in_text(note: str) -> str | None:
    for line in (note or "").splitlines():
        key, _sep, value = line.partition(":")
        if key.strip().lower() in ("execution", "session", "session_id", "manager_session"):
            token = _SESSION.search(value)
            if token:
                return token.group(0)
    token = _SESSION.search(note or "")
    return token.group(0) if token else None


def _manager_dock_row(wf, title: str) -> dict | None:
    """The Manager-Session Dock named ``title`` on MANAGER_SESSIONS_DOCK: its session, page and AP handle."""
    common = _oc_common()
    dock = getattr(common, "MANAGER_SESSIONS_DOCK", None) if common is not None else None
    if not dock:
        return None
    try:
        children = _run(wf.children(dock))
    except Exception:  # noqa: BLE001 — an unreadable Dock means the pointer cannot be resolved now
        return None
    for row in children or []:
        if not isinstance(row, dict) or str(row.get("name") or "").strip() != title:
            continue
        note = row.get("note") if isinstance(row.get("note"), str) else None
        if note is None and isinstance(row.get("uuid"), str):
            try:
                note = _note_text(_run(wf.read_note(row["uuid"])))
            except Exception:  # noqa: BLE001 — a Dock whose note cannot be read names no session
                note = None
        session = _binding_in_text(note or "")
        if not session:
            continue
        page = row.get("uuid") if isinstance(row.get("uuid"), str) else None
        dock_ap = None
        for candidate in (row.get("ap_id"), row.get("uuid")):
            if isinstance(candidate, str) and _AP.fullmatch(candidate.strip()):
                dock_ap = candidate.strip()
                break
        return {"session": session, "page": page, "dock_ap": dock_ap}
    return None


def _plan_primary(store, supplied, config_path, wf) -> dict | None:
    if _open_primary(store):
        return None
    if isinstance(supplied, dict) and supplied.get("session"):
        return {"session": str(supplied["session"]), "title": _text(supplied.get("title")),
                "number": int(supplied["number"]) if supplied.get("number") else None,
                "sub_ordinal": str(supplied.get("sub_ordinal") or ""),
                "page": supplied.get("page"), "dock_ap": supplied.get("dock_ap") or supplied.get("page")}
    pointer = _manager_pointer(config_path)
    if pointer is None:
        return None
    number, sub, title = pointer
    found = _manager_dock_row(wf, title)
    if found is None:
        return None
    return {"session": found["session"], "title": title, "number": number, "sub_ordinal": sub,
            "page": found.get("page"), "dock_ap": found.get("dock_ap")}


def _program_handles(store, programs) -> list[str]:
    if programs is not None:
        return [str(program) for program in programs if str(program).strip()]
    if _has_table(store, "meta_programs"):
        return [row["handle"] for row in store.read("SELECT handle FROM meta_programs ORDER BY handle")]
    return []


# ---------------------------------------------------------------------------------------------- plan

def plan_backfill(store, roles, meta, wf, *, programs=None, primary=None, config_path=None,
                  now=None) -> BackfillPlan:
    """Read every registry's root and archive chain into one validated plan; strictly read-only on both sides."""
    handles = _program_handles(store, programs)
    plan = BackfillPlan(programs=[_ap_handle(handle) for handle in handles])
    for handle in handles:
        program = _ap_handle(handle)
        note = _read_root(wf, program)
        interface = _interface(note, program)
        pointer = _decode_archive_pointer(
            interface.get("sessions_archive"),
            where=f"program_interface.sessions_archive in {program}",
            allow_none=True,
        )
        parts = _archive_parts(wf, pointer) if pointer else []
        root_sessions = interface.get("sessions") or []
        if not isinstance(root_sessions, list):
            raise ValueError(f"corrupt program_interface YAML in {program}: sessions is not a list")
        comments = _legacy_comments([part_note for _handle, part_note, _sessions in parts] + [note])
        merged = _merge_rows(parts, root_sessions, program)
        rows, skipped = _planned_rows(merged, program, comments, meta, store=store)
        plan.rows.extend(rows)
        plan.skipped_unbound.extend(skipped)
        plan.source_rows[program] = [dict(merged[number]) for number in sorted(merged)]
    plan.primary = _plan_primary(store, primary, config_path, wf)
    return plan


# @beacon[
#   id=engine-seats@apply_backfill,
#   slice_labels=opc-engine,opc-program-core,
#   kind=ast,
#   comment=Commits one validated BackfillPlan into seats_tenures in a single ('seats') transaction: never overwrites an existing (scope, role, number, sub_ordinal), demotes a planned open row to ended when a post-cutover holder already holds the scope, seeds the adopted primary Manager only while nobody holds it, and returns ok=False with zero writes when the plan carries errors.,
# ]
def apply_backfill(store, roles, plan: BackfillPlan, *, now=None) -> BackfillResult:
    """Insert a plan once: idempotent on every existing tenure key, never clobbering a post-cutover row."""
    _ = roles
    if plan.errors:
        return BackfillResult(ok=False, skipped_unbound=len(plan.skipped_unbound), errors=list(plan.errors))
    tenures.ensure(store)
    inserted = skipped = 0
    seeded = False
    with store.write("seats") as tx:
        existing = {(row["scope"], row["role"], row["number"], row["sub_ordinal"])
                    for row in tx.execute("SELECT scope, role, number, sub_ordinal FROM seats_tenures")}
        open_scopes = {(row["scope"], row["role"])
                       for row in tx.execute("SELECT scope, role FROM seats_tenures WHERE state='open'")}
        for row in plan.rows:
            key = (row["scope"], row["role"], int(row["number"]), row.get("sub_ordinal") or "")
            if key in existing:
                skipped += 1
                continue
            state, ending = row["state"], row["ending"]
            if state == "open" and (row["scope"], row["role"]) in open_scopes:
                state, ending = "ended", "unknown_backfill"
            cursor = tx.execute(
                "INSERT OR IGNORE INTO seats_tenures(scope, role, number, sub_ordinal, title, session, backend, page, "
                "dock_ap, record_dock_uuid, state, started_at, ended_at, ending, successor_of, agent, legacy_title, "
                "source, version, report_ap, briefs_json, authority, entry_action, human_present, model, variant) "
                "VALUES (?,?,?,?,?,?,?,NULL,?,? ,?,NULL,NULL,?,NULL,NULL,NULL,'backfill',1,?,?,?,?,?,?,?)",
                (row["scope"], row["role"], int(row["number"]), key[3], row["title"], row["session"],
                 row["backend"], row.get("dock_ap"), row.get("record_dock_uuid"), state, ending,
                 row.get("report_ap"), json.dumps(list(row.get("briefs") or [])), row.get("authority"),
                 row.get("entry_action"), row.get("human_present"), row.get("model"), row.get("variant")))
            if cursor.rowcount != 1:
                raise RuntimeError(f"backfill could not import {row['scope']} -{int(row['number']):03d}: a constraint "
                                   "refused the row; nothing else was written")
            existing.add(key)
            if state == "open":
                open_scopes.add((row["scope"], row["role"]))
            inserted += 1
        primary = plan.primary
        if isinstance(primary, dict) and primary.get("session") and ("", "primary") not in open_scopes:
            number = int(primary.get("number") or 0) or 1
            subtype = str(primary.get("sub_ordinal") or "")
            cursor = tx.execute(
                "INSERT OR IGNORE INTO seats_tenures(scope, role, number, sub_ordinal, title, session, backend, page, "
                "dock_ap, record_dock_uuid, state, started_at, ended_at, ending, successor_of, agent, legacy_title, "
                "source, version, report_ap, briefs_json, authority, entry_action, human_present, model, variant) "
                "VALUES ('','primary',?,?,?,?,?,?,?,NULL,'open',NULL,NULL,NULL,NULL,NULL,NULL,'backfill',1,"
                "NULL,'[]',NULL,NULL,NULL,NULL,NULL)",
                (number, subtype, primary.get("title") or f"Manager-Session-{number:03d}" + (f"-{subtype}" if subtype else ""),
                 primary["session"], tenures.backend_of(primary["session"]), primary.get("page"),
                 tenures._norm_dock_ap(primary.get("dock_ap"))))
            seeded = cursor.rowcount == 1
            if seeded:
                open_scopes.add(("", "primary"))
    return BackfillResult(ok=True, inserted=inserted, skipped_existing=skipped,
                          skipped_unbound=len(plan.skipped_unbound), primary_seeded=seeded, errors=[])


def verify_parity(store, roles, meta, wf, *, plan=None, programs=None, config_path=None) -> dict:
    """Re-read every planned tenure and the open holders; → {"ok", "mismatches", "checked"}."""
    if plan is None:
        plan = plan_backfill(store, roles, meta, wf, programs=programs, config_path=config_path)
    if plan.errors:
        return {"ok": False, "mismatches": list(plan.errors), "checked": 0}
    mismatches: list[str] = []
    checked = 0
    planned_open_scopes = {want["scope"] for want in plan.rows if want["state"] == "open"}
    all_plan_scopes = sorted({_scope_of(program) for program in plan.programs}
                             | {want["scope"] for want in plan.rows})
    for want in plan.rows:
        number = int(want["number"])
        got = tenures.get(store, want["scope"], want["role"], number, sub_ordinal=want.get("sub_ordinal") or "")
        checked += 1
        if got is None:
            mismatches.append(f"missing tenure {want['scope']} -{number:03d}")
            continue
        if got.state != want["state"]:
            mismatches.append(f"{want['scope']} -{number:03d} state: {got.state!r} != {want['state']!r}")
        for name in ("session", "report_ap", "authority", "model", "variant", "entry_action", "dock_ap",
                     "record_dock_uuid", "backend"):
            if getattr(got, name) != want.get(name):
                mismatches.append(f"{want['scope']} -{number:03d} {name}: {getattr(got, name)!r} != "
                                  f"{want.get(name)!r}")
        if tuple(got.briefs) != tuple(want.get("briefs") or ()):
            mismatches.append(f"{want['scope']} -{number:03d} briefs: {list(got.briefs)!r} != "
                              f"{list(want.get('briefs') or ())!r}")
        human = want.get("human_present")
        if got.human_present != (None if human is None else bool(human)):
            mismatches.append(f"{want['scope']} -{number:03d} human_present: {got.human_present!r} != {human!r}")
        if want["state"] == "open":
            holder = tenures.holder(store, roles, "conductor", scope=want["scope"])
            if holder is None or holder.number != number or holder.session != want["session"]:
                mismatches.append(
                    f"{want['scope']}: planned open -{number:03d} ({want['session']}) does not match holder "
                    f"({None if holder is None else (holder.number, holder.session)})")
    for scope in all_plan_scopes:
        if scope in planned_open_scopes:
            continue
        stray = tenures.holder(store, roles, "conductor", scope=scope)
        if stray is not None:
            mismatches.append(
                f"{scope}: unexpected open holder -{stray.number:03d} ({stray.session}) when plan has no open holder")
    if isinstance(plan.primary, dict) and plan.primary.get("session"):
        holder = tenures.holder(store, roles, "primary")
        checked += 1
        if holder is None or holder.session != plan.primary["session"]:
            mismatches.append(f"primary: {None if holder is None else holder.session!r} != "
                              f"{plan.primary['session']!r}")
    return {"ok": not mismatches, "mismatches": mismatches, "checked": checked}
