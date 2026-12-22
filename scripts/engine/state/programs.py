"""Core single-owner writers for the `programs` table (Destination 2, I-11, Design §2.1 & §11)."""
from __future__ import annotations

import json
import re
import time
from typing import Any, Mapping

from .. import identity, store as engine_store
from ..identity import IdentityRefused
from . import CoreExtensions, FillerLoadError, StateRefused, check_tx_modules, require_executable_filler

_UNSET: Any = object()
_AP_ID_RE = re.compile(r"^\[ap:[A-Za-z0-9]{3,}\]$")
_VALID_KINDS = frozenset({"quick", "full"})
_VALID_STANCES = frozenset({"done", "halted", "waiting"})


def _validate_ap_id(value: Any, *, field: str = "id") -> str:
    if not isinstance(value, str) or not _AP_ID_RE.match(value):
        raise StateRefused(
            "invalid_argument",
            f"{field} must be one bracketed [ap:CORE] handle, got {value!r}",
        )
    return value


def _validate_optional_ap_id(value: Any, *, field: str) -> str | None:
    if value is None:
        return None
    return _validate_ap_id(value, field=field)


def _encode_exclusions(excluded_families: Any) -> str:
    if not isinstance(excluded_families, list):
        raise StateRefused("invalid_argument", "excluded_families must be a list of strings")
    cleaned: list[str] = []
    for item in excluded_families:
        if not isinstance(item, str) or not item.strip() or item != item.strip():
            raise StateRefused(
                "invalid_argument",
                f"excluded_families entry must be a non-empty string, got {item!r}",
            )
        cleaned.append(item)
    return json.dumps(cleaned)


def _attested_app(env: Mapping[str, Any] | None, *, required_act: str) -> str:
    try:
        kind, bare_unit = identity.attested_unit(environ=env)
        actors = identity.load_non_session_actors()
    except IdentityRefused as err:
        raise StateRefused(err.code, err.message) from None
    if kind != "app":
        raise StateRefused(
            "no_authority",
            f"only an attested app unit may perform {required_act!r}, got {kind}:{bare_unit}",
        )
    row = actors.get(f"{bare_unit}.service")
    if row is None or required_act not in row["acts"]:
        raise StateRefused(
            "act_not_listed",
            f"app:{bare_unit} does not list act {required_act!r} in config/field_ownership.toml",
        )
    return f"app:{bare_unit}"


def _operations_kept() -> bool:
    entry = engine_store.SCHEMA_CODE_VERSIONS.get("operations")
    return entry is not None and entry[1] == "kept"


def _load_extensions_for_operations(interface: str) -> CoreExtensions:
    if _operations_kept():
        try:
            exts = identity.load_extension_fillers()
        except FillerLoadError as exc:
            if exc.piece == "F8":
                raise StateRefused(
                    "required_piece_missing:F8",
                    f"required filler F8 failed to load for {interface}: {exc.message}",
                    details={"piece": "F8", "interface": interface},
                ) from None
            raise
        require_executable_filler("F8", interface, registry=exts)
        return exts
    return identity.load_extension_fillers()


# @beacon[
#   id=engine.state.programs@birth,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Writes a new open programs row at program birth with caller attestation, optional title, immutable birth folder_name when title is non-empty, display pointers, and unexpanded excluded_families; refuses duplicate PK.,
# ]
def birth(
    tx: Any,
    *,
    id: str,
    kind: str,
    title: str | None = None,
    started_by: str | None = None,
    excluded_families: list[str],
    notes_ap: str | None = None,
    skyview: str | None = None,
    brief: str | None = None,
    project_map: str | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Insert a new open `programs` row at birth; composes with `sessions.seat` case 3."""
    import oc_export_layout as L
    from . import sessions

    caller_row = sessions.check_caller(tx, started_by, env)
    prog_id = _validate_ap_id(id, field="id")
    if not isinstance(kind, str) or kind not in _VALID_KINDS:
        raise StateRefused("invalid_argument", f"program kind must be 'quick' or 'full', got {kind!r}")
    exclusions_json = _encode_exclusions(excluded_families)
    valid_notes = _validate_optional_ap_id(notes_ap, field="notes_ap")
    valid_skyview = _validate_optional_ap_id(skyview, field="skyview")
    valid_brief = _validate_optional_ap_id(brief, field="brief")
    valid_map = _validate_optional_ap_id(project_map, field="project_map")

    if tx.execute("SELECT 1 FROM programs WHERE id = ?", (prog_id,)).fetchone() is not None:
        raise StateRefused("already_exists", f"program {prog_id} already exists")

    folder_name = (
        L.program_report_folder_name(prog_id[4:-1].upper(), title)
        if isinstance(title, str) and title.strip()
        else None
    )
    ts = time.time() if now is None else float(now)
    tx.execute(
        """INSERT INTO programs (
            id, kind, title, started_at, started_by, excluded_families,
            lifecycle, notes_ap, skyview, brief, project_map, folder_name
        ) VALUES (?, ?, ?, ?, ?, ?, 'open', ?, ?, ?, ?, ?)""",
        (
            prog_id,
            kind,
            title,
            ts,
            caller_row["id"],
            exclusions_json,
            valid_notes,
            valid_skyview,
            valid_brief,
            valid_map,
            folder_name,
        ),
    )
    row = tx.execute("SELECT * FROM programs WHERE id = ?", (prog_id,)).fetchone()
    return dict(row)


# @beacon[
#   id=engine.state.programs@ensure_folder_name,
#   slice_labels=opc-data-map,opc-program-core,opc-html-report,
#   kind=ast,
#   comment=Freeze programs.folder_name once via CAS WHERE folder_name IS NULL from programs.title for pre-v20 or null-title programs; idempotent when already set, refuses title_not_recorded when title is NULL, never mutated by promote or declare_title.,
# ]
def ensure_folder_name(
    tx: Any,
    *,
    id: str,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Freeze `programs.folder_name` once via CAS from `programs.title`; strictly immutable once set."""
    import oc_export_layout as L
    from . import sessions

    sessions.check_caller(tx, caller, env)
    prog_id = _validate_ap_id(id, field="id")
    row = tx.execute("SELECT title, folder_name FROM programs WHERE id = ?", (prog_id,)).fetchone()
    if row is None:
        raise StateRefused("not_found", f"{prog_id} has no program row")
    if row["folder_name"] is not None:
        return {"id": prog_id, "folder_name": row["folder_name"], "created": False}
    title = row["title"]
    if not isinstance(title, str) or not title.strip():
        raise StateRefused(
            "title_not_recorded",
            f"cannot freeze folder_name for {prog_id}: programs.title is NULL; "
            f"declare title first with oc.sh room program-meta set {prog_id} --title ...",
        )
    folder_name = L.program_report_folder_name(prog_id[4:-1].upper(), title)
    cur = tx.execute(
        "UPDATE programs SET folder_name = ? WHERE id = ? AND folder_name IS NULL",
        (folder_name, prog_id),
    )
    return {"id": prog_id, "folder_name": folder_name, "created": cur.rowcount == 1}


# @beacon[
#   id=engine.state.programs@declare_kind,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Manager-only declaring act for programs.kind: checks role:primary hold in tx, CAS WHERE kind IS NULL, idempotent on same kind, refuses conflict on different kind.,
# ]
def declare_kind(
    tx: Any,
    *,
    id: str,
    kind: str,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Declare `programs.kind` from NULL by the `role:primary` holder."""
    from . import sessions

    caller_row = sessions.check_caller(tx, caller, env)
    if not sessions.holds(tx, caller_row["id"], "role:primary"):
        held = caller_row["seat"] if caller_row["holds_seat"] == 1 else "none"
        raise StateRefused(
            "no_authority",
            f"only the Manager declares a program's kind; {caller_row['id']} holds {held}",
        )
    prog_id = _validate_ap_id(id, field="id")
    if not isinstance(kind, str) or kind not in _VALID_KINDS:
        raise StateRefused("invalid_argument", f"kind must be 'quick' or 'full', got {kind!r}")

    row = tx.execute("SELECT kind FROM programs WHERE id = ?", (prog_id,)).fetchone()
    if row is None:
        raise StateRefused(
            "not_found",
            f"{prog_id} has no program row: a row is written at its birth, and the declaring act writes none",
        )
    if row["kind"] == kind:
        return {"id": prog_id, "kind": kind, "declared": False}
    if row["kind"] is not None:
        raise StateRefused(
            "conflict",
            f"the kind of {prog_id} is recorded as {row['kind']}: the declaring act never changes a recorded kind",
        )
    cur = tx.execute("UPDATE programs SET kind = ? WHERE id = ? AND kind IS NULL", (kind, prog_id))
    return {"id": prog_id, "kind": kind, "declared": cur.rowcount == 1}


# @beacon[
#   id=engine.state.programs@declare_title,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Manager-only declaring act for programs.title: checks role:primary hold in tx, validates non-empty trimmed single-line title, CAS WHERE title IS NULL, idempotent on equal title, refuses conflict on different recorded title.,
# ]
def declare_title(
    tx: Any,
    *,
    id: str,
    title: str,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Declare `programs.title` from NULL by the `role:primary` holder."""
    from . import sessions

    caller_row = sessions.check_caller(tx, caller, env)
    if not sessions.holds(tx, caller_row["id"], "role:primary"):
        held = caller_row["seat"] if caller_row["holds_seat"] == 1 else "none"
        raise StateRefused(
            "no_authority",
            f"only the Manager declares a program's title; {caller_row['id']} holds {held}",
        )
    prog_id = _validate_ap_id(id, field="id")
    if (
        not isinstance(title, str)
        or not title.strip()
        or title != title.strip()
        or "\n" in title
        or "\r" in title
    ):
        raise StateRefused("invalid_argument", "title must be a non-empty trimmed single-line string")

    row = tx.execute("SELECT title FROM programs WHERE id = ?", (prog_id,)).fetchone()
    if row is None:
        raise StateRefused(
            "not_found",
            f"{prog_id} has no program row: a row is written at its birth, and the declaring act writes none",
        )
    if row["title"] == title:
        return {"id": prog_id, "title": title, "declared": False}
    if row["title"] is not None:
        raise StateRefused(
            "conflict",
            f"the title of {prog_id} is already recorded: the declaring act never changes a recorded title",
            details={"id": prog_id, "title": row["title"], "requested_title": title},
        )
    cur = tx.execute("UPDATE programs SET title = ? WHERE id = ? AND title IS NULL", (title, prog_id))
    return {"id": prog_id, "title": title, "declared": cur.rowcount == 1}


# @beacon[
#   id=engine.state.programs@promote,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Program-lead-only promotion from quick to full: checks program:id hold in tx, CAS WHERE kind = 'quick', optionally updates programs.title when title is supplied, idempotent on full, refuses not_recorded on NULL.,
# ]
def promote(
    tx: Any,
    *,
    id: str,
    title: str | None = None,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Promote `programs.kind` from `'quick'` to `'full'` by the `program:<id>` holder."""
    from . import sessions

    caller_row = sessions.check_caller(tx, caller, env)
    prog_id = _validate_ap_id(id, field="id")
    if not sessions.holds(tx, caller_row["id"], f"program:{prog_id}"):
        raise StateRefused(
            "no_authority",
            f"caller {caller_row['id']} does not hold program:{prog_id}",
        )
    row = tx.execute("SELECT kind FROM programs WHERE id = ?", (prog_id,)).fetchone()
    if row is None:
        raise StateRefused("not_found", f"{prog_id} has no program row")
    if row["kind"] is None:
        raise StateRefused(
            "not_recorded",
            f"the kind of {prog_id} is not recorded; declare it first with oc.sh room program-meta set {prog_id} --kind ...",
        )
    if row["kind"] == "full":
        return {"id": prog_id, "kind": "full", "promoted": False}

    if title is not None:
        cur = tx.execute(
            "UPDATE programs SET kind = 'full', title = ? WHERE id = ? AND kind = 'quick'",
            (title, prog_id),
        )
    else:
        cur = tx.execute(
            "UPDATE programs SET kind = 'full' WHERE id = ? AND kind = 'quick'",
            (prog_id,),
        )
    return {"id": prog_id, "kind": "full", "promoted": cur.rowcount == 1}


# @beacon[
#   id=engine.state.programs@set_exclusions,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Manager-only setter writing the whole unexpanded programs.excluded_families JSON list inside tx.,
# ]
def set_exclusions(
    tx: Any,
    *,
    id: str,
    excluded_families: list[str],
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Write the whole unexpanded `programs.excluded_families` list as `role:primary`."""
    from . import sessions

    caller_row = sessions.check_caller(tx, caller, env)
    prog_id = _validate_ap_id(id, field="id")
    if not sessions.holds(tx, caller_row["id"], "role:primary"):
        raise StateRefused("no_authority", f"caller {caller_row['id']} does not hold role:primary")
    exclusions_json = _encode_exclusions(excluded_families)
    if tx.execute("SELECT 1 FROM programs WHERE id = ?", (prog_id,)).fetchone() is None:
        raise StateRefused("not_found", f"{prog_id} has no program row")
    tx.execute(
        "UPDATE programs SET excluded_families = ? WHERE id = ?",
        (exclusions_json, prog_id),
    )
    return {"id": prog_id, "excluded_families": list(excluded_families)}


# @beacon[
#   id=engine.state.programs@set_pause,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Display-only pause setter on programs(paused_until, pause_why, pause_ref) with row existence as sole precondition; accepts attested session or attested app listing pause.,
# ]
def set_pause(
    tx: Any,
    *,
    id: str,
    paused_until: str | None,
    pause_why: str | None = None,
    pause_ref: str | None = None,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
    attested_actor: bool = False,
) -> dict[str, Any]:
    """Set or clear display-only pause columns; sole precondition is program row existence."""
    from . import sessions

    prog_id = _validate_ap_id(id, field="id")
    if paused_until is not None:
        if not isinstance(paused_until, str) or not paused_until.strip() or paused_until != paused_until.strip():
            raise StateRefused(
                "invalid_argument",
                f"paused_until must be None, 'forever', or a non-empty string, got {paused_until!r}",
            )
    valid_ref = _validate_optional_ap_id(pause_ref, field="pause_ref")

    if attested_actor:
        _attested_app(env, required_act="pause")
    else:
        sessions.check_caller(tx, caller, env)

    if tx.execute("SELECT 1 FROM programs WHERE id = ?", (prog_id,)).fetchone() is None:
        raise StateRefused("not_found", f"{prog_id} has no program row")

    tx.execute(
        "UPDATE programs SET paused_until = ?, pause_why = ?, pause_ref = ? WHERE id = ?",
        (paused_until, pause_why, valid_ref, prog_id),
    )
    return {"id": prog_id, "paused_until": paused_until}


# @beacon[
#   id=engine.state.programs@declare_notes_ap,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Writes programs.notes_ap once via CAS WHERE notes_ap IS NULL after attesting caller holds program:<id> or role:primary inside tx; returns True if written else False.,
# ]
def declare_notes_ap(
    tx: Any,
    *,
    id: str,
    notes_ap: str,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
) -> bool:
    """Write `programs.notes_ap` once via CAS `WHERE notes_ap IS NULL`."""
    from . import sessions

    caller_row = sessions.check_caller(tx, caller, env)
    prog_id = _validate_ap_id(id, field="id")
    valid_notes = _validate_ap_id(notes_ap, field="notes_ap")
    if not (
        sessions.holds(tx, caller_row["id"], f"program:{prog_id}")
        or sessions.holds(tx, caller_row["id"], "role:primary")
    ):
        raise StateRefused(
            "no_authority",
            f"caller {caller_row['id']} holds neither program:{prog_id} nor role:primary",
        )
    if tx.execute("SELECT 1 FROM programs WHERE id = ?", (prog_id,)).fetchone() is None:
        raise StateRefused("not_found", f"{prog_id} has no program row")
    cur = tx.execute(
        "UPDATE programs SET notes_ap = ? WHERE id = ? AND notes_ap IS NULL",
        (valid_notes, prog_id),
    )
    return cur.rowcount == 1


def set_pointers(
    tx: Any,
    *,
    id: str,
    skyview: Any = _UNSET,
    brief: Any = _UNSET,
    project_map: Any = _UNSET,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
) -> dict[str, str | None]:
    """Update display-only `skyview`, `brief`, and `project_map` pointers; omitted args stay unchanged."""
    from . import sessions

    caller_row = sessions.check_caller(tx, caller, env)
    prog_id = _validate_ap_id(id, field="id")
    if not (
        sessions.holds(tx, caller_row["id"], f"program:{prog_id}")
        or sessions.holds(tx, caller_row["id"], "role:primary")
    ):
        raise StateRefused(
            "no_authority",
            f"caller {caller_row['id']} holds neither program:{prog_id} nor role:primary",
        )
    row = tx.execute(
        "SELECT skyview, brief, project_map FROM programs WHERE id = ?",
        (prog_id,),
    ).fetchone()
    if row is None:
        raise StateRefused("not_found", f"{prog_id} has no program row")

    new_skyview = row["skyview"] if skyview is _UNSET else _validate_optional_ap_id(skyview, field="skyview")
    new_brief = row["brief"] if brief is _UNSET else _validate_optional_ap_id(brief, field="brief")
    new_map = row["project_map"] if project_map is _UNSET else _validate_optional_ap_id(project_map, field="project_map")

    tx.execute(
        "UPDATE programs SET skyview = ?, brief = ?, project_map = ? WHERE id = ?",
        (new_skyview, new_brief, new_map, prog_id),
    )
    return {"skyview": new_skyview, "brief": new_brief, "project_map": new_map}


def set_stance(
    tx: Any,
    *,
    id: str,
    stance: str | None,
    stance_note: str | None = None,
    stance_until: float | None = None,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Write `programs.stance` and companions while caller holds `program:<id>`."""
    from . import sessions

    caller_row = sessions.check_caller(tx, caller, env)
    prog_id = _validate_ap_id(id, field="id")
    if not sessions.holds(tx, caller_row["id"], f"program:{prog_id}"):
        raise StateRefused("no_authority", f"caller {caller_row['id']} does not hold program:{prog_id}")
    if tx.execute("SELECT 1 FROM programs WHERE id = ?", (prog_id,)).fetchone() is None:
        raise StateRefused("not_found", f"{prog_id} has no program row")

    ts = time.time() if now is None else float(now)
    if stance is None:
        tx.execute(
            """UPDATE programs
               SET stance = NULL, stance_note = NULL, stance_until = NULL, stance_at = ?, stance_by = ?
               WHERE id = ?""",
            (ts, caller_row["id"], prog_id),
        )
    else:
        if not isinstance(stance, str) or stance not in _VALID_STANCES:
            raise StateRefused(
                "invalid_argument",
                f"stance must be None or one of {sorted(_VALID_STANCES)}, got {stance!r}",
            )
        tx.execute(
            """UPDATE programs
               SET stance = ?, stance_note = ?, stance_until = ?, stance_at = ?, stance_by = ?
               WHERE id = ?""",
            (stance, stance_note, stance_until, ts, caller_row["id"], prog_id),
        )
    return {"id": prog_id, "stance": stance}


# @beacon[
#   id=engine.state.programs@_seal_attested,
#   slice_labels=opc-program-core,opc-session-lifecycle,opc-data-map,
#   kind=ast,
#   comment=Commit the admitted seal, tenure and Mail effects with X7/X22, retaining a Core stop receipt and original target for each closed member. Exact own member can finish its native turn; post-commit consumers carry those IDs without authoring administrative closure or coverage.,
# ]
def _seal_attested(
    tx: Any,
    *,
    id: str,
    actor: str,
    door: str | None = None,
    now: float | None = None,
    exts: CoreExtensions | None = None,
    entry_point: str = "programs.seal",
) -> dict[str, Any]:
    """Internal already-attested seal implementation shared by `programs.seal` and `sessions.stop`."""
    from . import messages, sessions

    prog_id = _validate_ap_id(id, field="id")
    if exts is None:
        loaded_exts = _load_extensions_for_operations("X7")
    else:
        loaded_exts = exts
        if _operations_kept():
            require_executable_filler("F8", "X7", registry=loaded_exts)

    check_tx_modules(tx, loaded_exts, ("X7", "X22"))

    row = tx.execute("SELECT lifecycle FROM programs WHERE id = ?", (prog_id,)).fetchone()
    if row is None:
        raise StateRefused("not_found", f"{prog_id} has no program row")
    if row["lifecycle"] == "sealed":
        return {
            "id": prog_id,
            "sealed": False,
            "already_sealed": True,
            "returned": [],
            "closed": [],
            "tenures_ended": [],
        }

    ts = time.time() if now is None else float(now)
    cur = tx.execute(
        """UPDATE programs
           SET lifecycle = 'sealed', sealed_at = ?, sealed_by = ?
           WHERE id = ? AND (lifecycle = 'open' OR lifecycle IS NULL)""",
        (ts, actor, prog_id),
    )
    if cur.rowcount == 0:
        return {
            "id": prog_id,
            "sealed": False,
            "already_sealed": True,
            "returned": [],
            "closed": [],
            "tenures_ended": [],
        }

    seat = f"program:{prog_id}"
    tenures_ended: list[str] = []
    returned_ids: set[int] = set()
    holder = tx.execute(
        "SELECT id, covered_seq FROM sessions WHERE seat = ? AND holds_seat = 1",
        (seat,),
    ).fetchone()
    if holder is not None:
        holder_id = holder["id"]
        tenure_cur = tx.execute(
            "UPDATE sessions SET holds_seat = 0 WHERE id = ? AND seat = ? AND holds_seat = 1",
            (holder_id, seat),
        )
        if tenure_cur.rowcount == 1:
            tenures_ended.append(seat)
        uncovered_rows = tx.execute(
            """SELECT id FROM messages
               WHERE passed_to = ? AND state = 'passed' AND "to" = ? AND passed_seq > ?
               ORDER BY id""",
            (holder_id, seat, holder["covered_seq"]),
        ).fetchall()
        for msg_row in uncovered_rows:
            messages._carry_impl(tx, msg_row["id"], now=ts, exts=loaded_exts)
        gone_key = f"gone:{seat}:{holder_id}"
        gone_rows = tx.execute(
            "SELECT id FROM messages WHERE key = ? AND state = 'waiting' ORDER BY id",
            (gone_key,),
        ).fetchall()
        if gone_rows:
            returned_ids.update(int(r["id"]) for r in gone_rows)
            tx.execute(
                "UPDATE messages SET state = 'returned', returned_why = 'sealed' WHERE key = ? AND state = 'waiting'",
                (gone_key,),
            )

    seat_waiting = tx.execute(
        """SELECT id FROM messages
           WHERE "to" = ? AND state = 'waiting'
           ORDER BY id""",
        (seat,),
    ).fetchall()
    if seat_waiting:
        returned_ids.update(int(r["id"]) for r in seat_waiting)
        tx.execute(
            """UPDATE messages SET state = 'returned', returned_why = 'sealed'
               WHERE "to" = ? AND state = 'waiting'""",
            (seat,),
        )

    sess_rows = tx.execute(
        "SELECT id, generation, live_state FROM sessions WHERE program = ? ORDER BY id",
        (prog_id,),
    ).fetchall()
    for sr in sess_rows:
        sess_waiting = tx.execute(
            """SELECT id FROM messages
               WHERE "to" = ? AND state = 'waiting'
               ORDER BY id""",
            (sr["id"],),
        ).fetchall()
        if sess_waiting:
            returned_ids.update(int(r["id"]) for r in sess_waiting)
            tx.execute(
                """UPDATE messages SET state = 'returned', returned_why = 'sealed'
                   WHERE "to" = ? AND state = 'waiting'""",
                (sr["id"],),
            )

    app_door = door if actor.startswith("app:") else None
    # F5 records seal as the cause before X22 can retire a running base's ring.
    for piece, hook in loaded_exts.hooks_for("X7"):
        if piece == "F5":
            hook(tx, program=prog_id, caller=actor, door=app_door, now=ts)
    closed_pairs: list[tuple[str, int | None]] = []
    stop_receipts: list[dict[str, Any]] = []
    for sr in sess_rows:
        if sr["live_state"] == "running":
            close_res = sessions._mark_stopped_attested(
                tx,
                session=sr["id"],
                actor=actor,
                door=app_door,
                now=ts,
                exts=loaded_exts,
                entry_point=entry_point,
            )
            if close_res["changed"]:
                closed_pairs.append((sr["id"], sr["generation"]))
                stop_receipts.append(close_res["stop_receipt"])

    for piece, hook in loaded_exts.hooks_for("X7"):
        if piece != "F5":
            hook(tx, program=prog_id, caller=actor, door=app_door, now=ts)

    return {
        "id": prog_id,
        "sealed": True,
        "already_sealed": False,
        "returned": [f"M-{mid}" for mid in sorted(returned_ids)],
        "closed": closed_pairs,
        "stop_receipts": stop_receipts,
        "tenures_ended": tenures_ended,
    }


# @beacon[
#   id=engine.state.programs@seal,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Seal in one admitted transaction, preserving tenure, waiting-mail returns and F5 X7/X22 ordering. Return each closed member's Core stop receipt beside the existing pair so the one post-commit consumer can defer an own final turn and retain native provenance; no administrative marker or retention bypass is added.,
# ]
def seal(
    tx: Any,
    *,
    id: str,
    caller: str | None = None,
    door: str | None = None,
    env: Mapping[str, Any] | None = None,
    attested_actor: bool = False,
    now: float | None = None,
) -> dict[str, Any]:
    """Seal program `id` inside caller's `Store.write(seal_write_modules())` transaction."""
    from . import sessions

    prog_id = _validate_ap_id(id, field="id")
    if attested_actor:
        actor = _attested_app(env, required_act="seal")
        app_door = door
    else:
        caller_row = sessions.check_caller(tx, caller, env)
        if not (
            sessions.holds(tx, caller_row["id"], f"program:{prog_id}")
            or sessions.holds(tx, caller_row["id"], "role:primary")
        ):
            raise StateRefused(
                "no_authority",
                f"caller {caller_row['id']} holds neither program:{prog_id} nor role:primary",
            )
        actor = caller_row["id"]
        app_door = None
    return _seal_attested(tx, id=prog_id, actor=actor, door=app_door, now=now)


# @beacon[
#   id=engine.state.programs@reopen,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Reopens a sealed or null-lifecycle program by role:primary or attested app listing reopen: short-circuits lifecycle=='open' as reopened=False before checking X12 tx.modules and invoking bound X12 program_fence, then commits CAS lifecycle='open' clearing sealed_at and sealed_by.,
# ]
def reopen(
    tx: Any,
    *,
    id: str,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
    attested_actor: bool = False,
) -> dict[str, Any]:
    """Reopen a sealed or null-lifecycle program; checks X12 tx.modules and calls bound X12 program_fence before write."""
    from . import sessions

    prog_id = _validate_ap_id(id, field="id")
    if attested_actor:
        _attested_app(env, required_act="reopen")
    else:
        caller_row = sessions.check_caller(tx, caller, env)
        if not sessions.holds(tx, caller_row["id"], "role:primary"):
            raise StateRefused("no_authority", f"caller {caller_row['id']} does not hold role:primary")

    row = tx.execute("SELECT lifecycle FROM programs WHERE id = ?", (prog_id,)).fetchone()
    if row is None:
        raise StateRefused("not_found", f"{prog_id} has no program row")
    if row["lifecycle"] == "open":
        return {"id": prog_id, "reopened": False}

    exts = identity.load_extension_fillers()
    check_tx_modules(tx, exts, ("X12",))

    for _piece, hook in exts.hooks_for("X12"):
        hook(
            tx,
            phase="program_fence",
            session=None,
            program=prog_id,
            source=None,
            start_key=None,
            engine=None,
            outcome=None,
            now=None,
        )

    cur = tx.execute(
        """UPDATE programs
           SET lifecycle = 'open', sealed_at = NULL, sealed_by = NULL
           WHERE id = ? AND (lifecycle = 'sealed' OR lifecycle IS NULL)""",
        (prog_id,),
    )
    return {"id": prog_id, "reopened": cur.rowcount == 1}


# @beacon[
#   id=engine.state.programs@set_export_opt_out,
#   slice_labels=opc-data-map,opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Sets programs.export_opt_out (0 or 1) inside Store.write('state') after attesting caller holds role:primary or program:<id> and verifying program row existence (F4 LOCK §3.14.6).,
# ]
def set_export_opt_out(
    tx: Any,
    *,
    id: str,
    opt_out: bool,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Set `programs.export_opt_out` (0 or 1) as `role:primary` or `program:<id>` holder (F4 §3.14.6)."""
    from . import sessions

    prog_id = _validate_ap_id(id, field="id")
    if type(opt_out) is not bool:
        raise StateRefused("invalid_argument", f"opt_out must be bool, got {opt_out!r}")
    caller_row = sessions.check_caller(tx, caller, env)
    if not (
        sessions.holds(tx, caller_row["id"], "role:primary")
        or sessions.holds(tx, caller_row["id"], f"program:{prog_id}")
    ):
        raise StateRefused(
            "no_authority",
            f"caller {caller_row['id']} holds neither role:primary nor program:{prog_id}",
        )
    if tx.execute("SELECT 1 FROM programs WHERE id = ?", (prog_id,)).fetchone() is None:
        raise StateRefused("not_found", f"{prog_id} has no program row")
    val = 1 if opt_out else 0
    tx.execute("UPDATE programs SET export_opt_out = ? WHERE id = ?", (val, prog_id))
    return {"id": prog_id, "export_opt_out": val}
