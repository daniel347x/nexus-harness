"""The one-way, bounded human mirror of ``seats_tenures`` on each program root (W4-A [ap:97I8G7] §8 P2).

``reconcile_mirror`` is the Keeper's step. It reads the raw ``program_interface.sessions`` rows a program root carries
and reconciles them with SQLite:

- a bound row strictly above ``MAX(number)`` is adopted through ``tenures.bind(..., source='workflowy_adopted')``;
- a row at or below ``MAX`` that disagrees with ``seats_tenures`` (an unknown number, another session on the same
  number, or a stale open claim) is a conflict: it is persisted in ``seats_mirror_conflicts`` and NO tenure is changed,
  so a retired holder is never revived. The one tolerated difference is the ordinary one-handoff lag the canonical
  render itself repairs: the immediate predecessor of the open tenure, same session, still shown ``running``;
- when a program has no conflict, the root's ``program_interface`` block is rewritten one way to at most two rows
  (``[predecessor, open]`` or the latest two closed rows) and nothing else in the note changes. A frozen
  ``sessions_archive`` part is never read or edited, and an already canonical mirror costs zero edits.

The conflict table is the single cross-track surface with Meta/Room (P3): this module owns
``seats_mirror_conflicts`` (``SCHEMA_NAME = "seats.mirror"``), and readers only ever SELECT from it.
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

SCHEMA_NAME = "seats.mirror"
SCHEMA = (
    "CREATE TABLE IF NOT EXISTS seats_mirror_conflicts("
    "scope TEXT PRIMARY KEY, program TEXT NOT NULL, detail TEXT NOT NULL, observed_at REAL NOT NULL)",
    "CREATE TABLE IF NOT EXISTS seats_mirror_synced("
    "scope TEXT PRIMARY KEY, number INTEGER NOT NULL, sub_ordinal TEXT NOT NULL DEFAULT '', "
    "session TEXT NOT NULL, tenure_state TEXT NOT NULL, version INTEGER NOT NULL, synced_at REAL NOT NULL)",
)

_FENCE = re.compile(r"```(?:yaml|yml)\s*\n(.*?)```", re.S)
_AP = re.compile(r"\[ap:[A-Za-z0-9]{2,}\]", re.I)


@dataclass
class MirrorResult:
    """What one reconciliation did: how many tenures it adopted, how many roots it repaired, and what it refused."""
    adopted: int = 0
    repaired: int = 0
    conflicts: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    programs: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors and not self.conflicts

    def to_dict(self) -> dict:
        return {"ok": self.ok, "adopted": self.adopted, "repaired": self.repaired,
                "conflicts": list(self.conflicts), "errors": list(self.errors),
                "programs": list(self.programs)}


def ensure(store) -> None:
    """Create ``seats_mirror_conflicts`` when the store has never had it."""
    store.schema(SCHEMA_NAME, SCHEMA)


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

    thread = threading.Thread(target=runner, name="seats-mirror-workflowy", daemon=True)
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


# ---------------------------------------------------------------------------------------------- names

def _ap_handle(value) -> str:
    text = str(value or "").strip()
    if text.lower().startswith("program:"):
        text = text.split(":", 1)[1].strip()
    if _AP.fullmatch(text):
        return f"[ap:{text[4:-1].upper()}]"
    if re.fullmatch(r"[A-Za-z0-9]{2,}", text):
        return f"[ap:{text.upper()}]"
    return text


def _scope_of(value) -> str:
    return tenures._canon_scope(f"program:{_ap_handle(value)}")


# ---------------------------------------------------------------------------------------------- rendering

def _row_dict(value) -> dict:
    if isinstance(value, dict):
        return dict(value)
    if hasattr(value, "to_dict"):
        return dict(value.to_dict())
    return dict(vars(value))


def _is_open(row: dict) -> bool:
    return str(row.get("state") or row.get("tenure_state") or "").strip().lower() == "open"


def _project(row: dict, is_open: bool) -> dict:
    """One canonical mirror row: the typed identity, the runnable execution and the human handover facts."""
    execution = row.get("execution") if isinstance(row.get("execution"), dict) else {}
    backend = row.get("backend") or execution.get("backend")
    session = row.get("session") or execution.get("id")
    model = row.get("model") or execution.get("model")
    variant = row.get("variant") or execution.get("variant")
    briefs = row.get("briefs") or []
    if isinstance(briefs, str):
        briefs = [briefs]
    human = row.get("human_present")
    projected = {
        "number": int(row.get("number") or 0),
        "entry_action": row.get("entry_action") or "resume",
        "human_present": bool(human) if human is not None else False,
        "authority": row.get("authority"),
        "briefs": [str(brief) for brief in briefs],
        "report": row.get("report_ap", row.get("report")),
        "state": "running" if is_open else "stopped",
        "execution": {"backend": backend, "id": session},
    }
    if model:
        projected["execution"]["model"] = model
    if variant:
        projected["execution"]["variant"] = variant
    if row.get("dock_ap"):
        projected["dock_ap"] = row["dock_ap"]
    if row.get("record_dock_uuid"):
        projected["record_dock_uuid"] = row["record_dock_uuid"]
    return projected


def render_mirror_rows(rows) -> list[dict]:
    """The bounded mirror: ``[predecessor, open]`` while someone holds the scope, else the latest two closed rows."""
    ordered = sorted((_row_dict(row) for row in (rows or ())),
                     key=lambda row: (int(row.get("number") or 0), str(row.get("sub_ordinal") or "")))
    open_row = next((row for row in ordered if _is_open(row)), None)
    if open_row is None:
        selected = [(row, False) for row in ordered[-2:]]
    else:
        at = next(index for index, row in enumerate(ordered) if row is open_row)
        selected = [(row, row is open_row) for row in ordered[max(at - 1, 0):at + 1]]
    return [_project(row, is_open) for row, is_open in selected]


def _canonical(current, target) -> bool:
    """Whether the live root already carries exactly the target rows (no edit needed)."""
    if not isinstance(current, list) or len(current) != len(target):
        return False
    for got, want in zip(current, target):
        if not isinstance(got, dict):
            return False
        if int(got.get("number") or 0) != want["number"]:
            return False
        if oc_binding.row_session_id(got) != want["execution"]["id"]:
            return False
        if (str(got.get("state") or "").strip().lower() in ("running", "open")) != (want["state"] == "running"):
            return False
        if got.get("report") != want["report"]:
            return False
    return True


def _interface_block(note: str):
    """``(exact fenced block, program_interface mapping)`` from a root note, or ``(None, None)``."""
    for match in _FENCE.finditer(note or ""):
        try:
            value = yaml.safe_load(match.group(1))
        except yaml.YAMLError:
            continue
        if isinstance(value, dict) and isinstance(value.get("program_interface"), dict):
            return match.group(0), value["program_interface"]
    return None, None


def sync_root_mirror(wf, program: str, tenures_rows, *, store=None, scope=None, now=None) -> dict:
    """Rewrite only the root's ``program_interface`` YAML block to the bounded mirror; → {changed, rows}."""
    return _run(_sync_root_mirror_async(wf, program, tenures_rows, store=store, scope=scope, now=now))


def _check_edit_reply(reply, program: str) -> None:
    """Raise RuntimeError when Workflowy returns a non-throwing tool-error or success=False envelope."""
    if reply is None or reply == "":
        return
    from workflowy_invocation import tool_error
    err = tool_error(reply)
    if err:
        raise RuntimeError(f"Workflowy node.edit refused for {program}: {err}")
    if isinstance(reply, str):
        try:
            parsed = json.loads(reply)
        except ValueError:
            parsed = None
    elif isinstance(reply, dict):
        parsed = reply
    else:
        parsed = None
    if isinstance(parsed, dict) and parsed.get("success") is False:
        raise RuntimeError(f"Workflowy node.edit failed for {program}: {parsed}")


def _record_synced_after_sync(store, scope, program, rows, now) -> None:
    """Track what this root mirror now shows, after the edit succeeded (never on a refused or failed one)."""
    if store is None:
        return
    rows = list(rows or ())
    if not rows:
        return
    _record_synced(store, scope or _scope_of(program), rows, time.time() if now is None else float(now))


async def _sync_root_mirror_async(wf, program: str, tenures_rows, *, store=None, scope=None, now=None) -> dict:
    target = render_mirror_rows(tenures_rows)
    raw = wf.read_note(program)
    note = _note_text(await raw if inspect.isawaitable(raw) else raw)
    block, interface = _interface_block(note)
    current = interface.get("sessions") if isinstance(interface, dict) else None
    if _canonical(current, target):
        _record_synced_after_sync(store, scope, program, tenures_rows, now)
        return {"changed": False, "rows": len(target)}
    if block is None:
        raise ValueError(f"the program root {program} has no program_interface YAML block to repair")
    replacement = {**interface, "sessions": target}
    new_block = "```yaml\n" + yaml.safe_dump({"program_interface": replacement}, sort_keys=False,
                                             allow_unicode=True) + "```"
    call = wf.call("node", "edit", {"node_handle": program, "note_search": block, "note_replace": new_block})
    reply = await call if inspect.isawaitable(call) else call
    _check_edit_reply(reply, program)
    _record_synced_after_sync(store, scope, program, tenures_rows, now)
    return {"changed": True, "rows": len(target)}


# ---------------------------------------------------------------------------------------------- reconciliation

def _number(row: dict):
    value = row.get("number")
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _claims_open(row: dict) -> bool:
    state = row.get("state")
    return state is None or str(state).strip().lower() in ("running", "open")


_END_LAG_ENDINGS = frozenset({"ended", "sealed", "handed_over", "stood_down"})


def _stale_lag(existing, current_open, *, maximum: int, synced: dict | None) -> bool:
    """Tolerated pre-sync lag: (1) immediate handed_over predecessor of an open tenure, OR
    (2) latest ended tenure (current_open is None, number == maximum) whose ended state has
    not yet been synced to the root mirror."""
    if current_open is not None:
        return bool(existing.ending == "handed_over" and existing.number + 1 == current_open.number)
    if existing.number != maximum or existing.ending not in _END_LAG_ENDINGS:
        return False
    if (synced is not None
            and synced.get("tenure_state") == "ended"
            and int(synced.get("number") or 0) == existing.number
            and synced.get("session") == existing.session
            and int(synced.get("version") or 0) == existing.version):
        return False   # already synced as stopped -> flipping back to running is a hostile revival!
    return True


def _execution(row: dict) -> dict:
    return row.get("execution") if isinstance(row.get("execution"), dict) else {}


def _conflict(program: str, number: int, session: str, maximum: int) -> str:
    return (f"mirror_conflict: {program} row -{number:03d} ({session}) disagrees with seats_tenures "
            f"(max -{maximum:03d})")


def _record_synced(store, scope: str, rows, at: float) -> None:
    """Remember the latest row this root mirror now shows (open row if any, else the highest ended row)."""
    ensure(store)
    ordered = sorted((_row_dict(row) for row in (rows or ())),
                     key=lambda row: (int(row.get("number") or 0), str(row.get("sub_ordinal") or "")))
    if not ordered:
        return
    open_row = next((row for row in ordered if _is_open(row)), None)
    latest = open_row if open_row is not None else ordered[-1]
    session = latest.get("session") or _execution(latest).get("id")
    if not session:
        return
    with store.write("seats") as tx:
        tx.execute(
            "INSERT OR REPLACE INTO seats_mirror_synced"
            "(scope, number, sub_ordinal, session, tenure_state, version, synced_at) VALUES (?,?,?,?,?,?,?)",
            (scope, int(latest.get("number") or 0), str(latest.get("sub_ordinal") or ""), str(session),
             "open" if _is_open(latest) else "ended", int(latest.get("version") or 0), float(at)))


def _synced_state(store, scope: str) -> dict | None:
    """The last row this root mirror was synced from, or None when it has never been tracked."""
    if not store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name='seats_mirror_synced'"):
        return None
    rows = store.read("SELECT * FROM seats_mirror_synced WHERE scope=?", (scope,))
    return dict(rows[0]) if rows else None


def _persist(store, scope: str, program: str, detail: str, at: float) -> None:
    with store.write("seats") as tx:
        tx.execute("INSERT OR REPLACE INTO seats_mirror_conflicts(scope, program, detail, observed_at) "
                   "VALUES (?,?,?,?)", (scope, program, detail, at))


def _clear(store, scope: str) -> None:
    with store.write("seats") as tx:
        tx.execute("DELETE FROM seats_mirror_conflicts WHERE scope=?", (scope,))


def _programs(store, observations) -> list[str]:
    """The union of the observed programs and every program scope already in seats_tenures, one each."""
    found: list[str] = []
    seen: set[str] = set()

    def add(value) -> None:
        program = _ap_handle(value)
        scope = _scope_of(program)
        if scope not in seen:
            seen.add(scope)
            found.append(program)

    if isinstance(observations, dict):
        for key in observations:
            add(key)
    for row in store.read("SELECT DISTINCT scope FROM seats_tenures WHERE scope LIKE 'program:%'"):
        add(row["scope"])
    return found


def _observed(observations, program: str, scope: str) -> list[dict]:
    if observations is None:
        return []
    if isinstance(observations, dict):
        rows = observations.get(program)
        if rows is None:
            rows = observations.get(scope)
        if rows is None:
            for key, value in observations.items():
                if _scope_of(key) == scope:
                    rows = value
                    break
        rows = rows or []
    else:
        rows = observations
    found = [row for row in rows if isinstance(row, dict) and _number(row) is not None]
    return sorted(found, key=lambda row: _number(row))


# @beacon[
#   id=engine-seats@reconcile_mirror,
#   slice_labels=opc-engine,opc-program-core,
#   kind=ast,
#   comment=The Keeper's one-way reconciliation of a program root's human mirror: adopt unmirrored bound rows strictly above MAX(number) through tenures.bind(source='workflowy_adopted') with the injected four-list notice builder (none when absent or empty), persist 'mirror_conflict' in seats_mirror_conflicts and leave every tenure unchanged when a row at or below MAX disagrees (tolerating only the handoff predecessor lag and an unsynced latest ended row, never a revival of a row already synced as stopped), then rewrite only the root's program_interface block, record the seats_mirror_synced fingerprint after a successful or no-op edit, never touch a frozen sessions_archive part, and issue no edit when the mirror is already canonical.,
# ]
def reconcile_mirror(store, roles, meta=None, wf=None, observations=None, *, mail_send=None,
                     notice_builder=None, now=None) -> MirrorResult:
    """Adopt forward, refuse revival, persist conflicts, and repair each program root's two-row mirror."""
    _ = meta
    tenures.ensure(store)
    ensure(store)
    at = time.time() if now is None else float(now)
    result = MirrorResult()
    for program in _programs(store, observations):
        scope = _scope_of(program)
        canonical_program = scope[len("program:"):]
        result.programs.append(canonical_program)
        stored = tenures.history(store, scope, role="conductor")
        by_number = {tenure.number: tenure for tenure in stored}
        maximum = max(by_number, default=0)
        current_open = next((tenure for tenure in stored if tenure.open), None)
        synced = _synced_state(store, scope)
        local: list[str] = []
        for row in _observed(observations, program, scope):
            session = oc_binding.row_session_id(row)
            if session is None:
                continue
            number = _number(row)
            if number > maximum:
                try:
                    notice = (
                        notice_builder(store, scope, canonical_program)
                        if (mail_send is not None and current_open is not None and notice_builder is not None)
                        else None
                    )
                    bound = tenures.bind(
                        store, roles, scope=scope, role="conductor", to=session, number=number,
                        expect=current_open.number if current_open else 0, ending="handed_over",
                        source="workflowy_adopted", authority=row.get("authority"),
                        briefs=tenures._norm_briefs(row.get("briefs")),
                        entry_action=row.get("entry_action"), human_present=row.get("human_present"),
                        report_ap=row.get("report"), dock_ap=row.get("dock_ap"),
                        record_dock_uuid=row.get("record_dock_uuid"),
                        model=_execution(row).get("model"), variant=_execution(row).get("variant"),
                        now=at, mail_send=mail_send, handover_notice=notice)
                except (tenures.TenureError, ValueError) as error:
                    result.errors.append(f"{canonical_program}: adopted row -{number:03d} was refused: {error}")
                    break
                result.adopted += 1
                stored = tenures.history(store, scope, role="conductor")
                by_number = {tenure.number: tenure for tenure in stored}
                maximum = max(by_number, default=0)
                current_open = bound
                continue
            existing = by_number.get(number)
            if existing is None:
                local.append(_conflict(canonical_program, number, session, maximum))
                continue
            if existing.session != session:
                local.append(_conflict(canonical_program, number, session, maximum))
                continue
            if (_claims_open(row) and not existing.open
                    and not _stale_lag(existing, current_open, maximum=maximum, synced=synced)):
                local.append(_conflict(canonical_program, number, session, maximum))
        if local:
            result.conflicts.extend(local)
            _persist(store, scope, canonical_program, "; ".join(local), at)
            continue
        _clear(store, scope)
        if wf is not None and stored:
            try:
                outcome = sync_root_mirror(wf, canonical_program, stored, store=store, scope=scope, now=at)
            except Exception as error:  # noqa: BLE001 — a failed external edit is reported, never fatal to the pass
                result.errors.append(f"{canonical_program}: root mirror repair failed: {error}")
                continue
            if outcome.get("changed"):
                result.repaired += 1
    return result
