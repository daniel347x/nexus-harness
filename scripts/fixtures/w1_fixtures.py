"""Deterministic W1 fixtures, using the existing card constructor and each store owner's write seam."""
from __future__ import annotations

import json
import re

import session_card
from engine.meta import Meta, index, rules
from engine.store import Store

T0 = 1_800_000_000.0
_UNSET = object()


def make_card1(sid, *, runtime=None, phase="done", lifetime_class="job", process_state="alive",
               owner_gone=False, occupied=False, archived=False, forgotten=False, close_state=None,
               decider=None, operator_force_closed=None, program=None, socket=None, parent=None, role=None, labels=None, version=1,
               updated_at=T0, native_id=_UNSET, generation=_UNSET, faults=()) -> dict:
    """A constructor-valid card with resumable runtime defaults and explicit failed-launch overrides; no host I/O."""
    runtime = runtime or {"claude": "claude", "antigravity": "neon", "opencode": "opencode"}[rules.backend_of(sid)]
    labels = dict(labels or {})
    labels.update({k: v for k, v in {"program": program, "socket": socket, "parent_seat": parent,
                                    "seat_role": role, "lifetime_class": lifetime_class}.items() if v is not None})
    process = {"state": "absent" if owner_gone else process_state, "ready": True,
               "absence_proved": owner_gone or process_state == "absent", "unreleased_generations": int(occupied)}
    turn = {"state": "idle"}
    episode = {"state": "closed", "outcome": "succeeded"}
    work = {"coverage": "complete", "running": 0, "wake": "none", "pending_inputs": 0, "native_idle": True}
    if phase == "starting":
        process["state"] = "starting"
    elif phase == "running":
        turn["state"], episode["state"] = "in_progress", "open"
    elif phase == "waiting":
        work["running"], work["native_idle"] = 1, False
    elif phase == "recovering":
        work["recovery"] = True
    elif phase == "attention":
        episode["outcome"] = "failed"
    elif phase == "unknown":
        process["state"], turn["state"] = "unknown", "unknown"
    elif phase not in ("done", "gone"):
        raise ValueError("phase must be a canonical card phase")
    resolved_native_id = (f"native-{sid}" if runtime == "neon" else None) if native_id is _UNSET else native_id
    resolved_generation = (None if runtime == "opencode" else 1) if generation is _UNSET else generation
    built = session_card.card(
        id=sid, runtime=runtime, lifetime_class=lifetime_class, native_id=resolved_native_id,
        generation=resolved_generation, faults=faults,
        identity={"program": program, "socket": socket, "parent": parent, "role": role}, labels=labels,
        process=process, turn=turn, episode=episode, work=work,
        schedule={"coverage": "complete"}, close={"state": close_state or "none",
                                                 "closed_at": updated_at if close_state == "closed" else None,
                                                 "decider": decider},
        forgotten={"at": updated_at, "decider": decider} if forgotten or phase == "gone" else None,
        operator_force_closed=operator_force_closed,
        store={"kind": {"claude": "host_claude", "neon": "host_neon", "opencode": "engine"}[runtime],
               "identity": "w1-fixture"}, version=version, updated_at=updated_at)
    if archived:
        built["archived"] = True
    return built


def make_meta_store(*, sessions=(), programs=(), tenures=(), seats_tenures=(), heartbeat_at=T0,
                    silent_feeds=(), now=T0) -> Store:
    """One in-memory store, with deterministic cursors and optional standing tenures."""
    from engine.meta import _lifecycle
    from engine.seats import tenures as standing
    store = Store.memory()
    index.ensure(store)
    standing.ensure(store)
    rows = []
    for given in sessions:
        row = dict(given)
        if row.get("format") == "card/1":
            card = row
            row = {"id": card["id"], "facts": {"card1": card}, **card.get("identity", {})}
        row.setdefault("backend", rules.backend_of(row["id"]))
        row.setdefault("created", now)
        row.setdefault("recency", row["created"])
        row.setdefault("updated_at", now)
        row.setdefault("facts", {})
        row.setdefault("busy", 0)
        row.setdefault("tracked", 1)
        row.setdefault("archived", 0)
        row.setdefault("place", "UNPLACED")
        rows.append(_lifecycle(row, now=now))
    with store.write("meta") as tx:
        index.put_sessions(tx, rows)
        for backend in ("claude", "opencode", "antigravity", "workflowy"):
            if backend in silent_feeds:
                index.set_silent(tx, backend, "fixture source is silent", now=now)
            else:
                index.set_cursor(tx, backend, "0", now=now)
        index.set_cursor(tx, "opencode.history", "0", now=now)
        for row in programs:
            index.put_program(tx, {"updated_at": now, "version": 0, **row})
        grouped = {}
        for row in tenures:
            grouped.setdefault(row["program"], []).append(row)
        for program, rows in grouped.items():
            if hasattr(index, "put_tenures"):
                index.put_tenures(tx, program, rows)
    with store.write("seats") as tx:
        # Program tenure fixtures also land in the one authority: history for the older rows, and only the newest
        # live row open, beside the standing tenures below (W4-A P1 cross-unit fixture compatibility).
        existing = {(r["scope"], r["role"], r["number"], r["sub_ordinal"])
                    for r in tx.execute("SELECT scope, role, number, sub_ordinal FROM seats_tenures").fetchall()}
        for program, rows in grouped.items():
            newest_open = None
            for row in sorted(rows, key=lambda r: r.get("number") or 0, reverse=True):
                if row.get("number") is not None and row.get("state") not in ("stopped", "ended"):
                    newest_open = row["number"]
                    break
            for row in sorted(rows, key=lambda r: r.get("number") or 0):
                number = row.get("number")
                key = (f"program:{program}", "conductor", number, "")
                if number is None or key in existing or not row.get("session"):
                    continue
                tx.execute(
                    "INSERT INTO seats_tenures(scope, role, number, sub_ordinal, title, session, backend, page, "
                    "state, started_at, ended_at, source, version, briefs_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (f"program:{program}", "conductor", number, "", f"Conductor -{number:03d}", row["session"],
                     rules.backend_of(row["session"]), row.get("page"),
                     "open" if number == newest_open else "ended", row.get("started_at", now),
                     row.get("ended_at"), "backfill", 1, "[]"))
                existing.add(key)
        for row in seats_tenures:
            row = {"scope": "", "sub_ordinal": "", "number": 1, "title": "Fixture holder",
                   "backend": rules.backend_of(row["session"]),
                   "state": "ended" if row.get("ended_at") is not None else "open", "source": "handover",
                   "version": 1, "briefs_json": "[]", "started_at": now, **row}
            columns = tuple(row)
            tx.execute(f"INSERT INTO seats_tenures({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})",
                       tuple(row.values()))
    if heartbeat_at is not None:
        plant_heartbeat(store, at=heartbeat_at)
    return store


def put_tenures(tx, program, rows, *, now=T0):
    """Seed program tenures into ``seats_tenures`` (W4-A's one authority): the newest row open, older rows closed.

    The retired ``index.put_tenures`` wrote the duplicate ``meta_tenures`` copy; a caller that seeded history only now
    seeds the authority itself, inside the ``("seats")`` transaction it already owns."""
    ordered = sorted(rows, key=lambda row: row.get("number") or 0)
    newest = max((row.get("number") or 0 for row in ordered), default=0)
    scope = f"program:{program}"
    existing = {(row["number"], row["sub_ordinal"]) for row in tx.execute(
        "SELECT number, sub_ordinal FROM seats_tenures WHERE scope=? AND role='conductor'", (scope,)).fetchall()}
    opens_already = bool(tx.execute(
        "SELECT 1 FROM seats_tenures WHERE scope=? AND role='conductor' AND state='open'", (scope,)).fetchone())
    for row in ordered:
        number = row.get("number")
        execution = row.get("execution") if isinstance(row.get("execution"), dict) else {}
        sid = row.get("session") or execution.get("id") or row.get("opencode_session_id")
        if str(sid).strip() in ("", "null", "~"):   # a note's literal "null" is no binding (oc_binding._UNSET)
            sid = None
        if not number or not sid:
            continue
        sub = row.get("sub_ordinal") or ""
        if (number, sub) in existing:
            continue
        opens = number == newest and not opens_already and row.get("state") not in ("stopped", "ended")
        if opens:
            opens_already = True
        existing.add((number, sub))
        briefs = row.get("briefs") or []
        if isinstance(briefs, str):
            briefs = [briefs]
        tx.execute(
            "INSERT INTO seats_tenures(scope, role, number, sub_ordinal, title, session, backend, page, state, "
            "started_at, ended_at, ending, source, version, report_ap, briefs_json, authority, entry_action, "
            "human_present, model, variant) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,1,?,?,?,?,?,?,?)",
            (scope, "conductor", number, sub,
             row.get("title") or f"Conductor -{number:03d}", sid, rules.backend_of(sid),
             row.get("page"), "open" if opens else "ended", row.get("started_at", now), row.get("ended_at"),
             None if opens else "unknown_backfill", "backfill",
             row.get("report_ap", row.get("report")), json.dumps(list(briefs)), row.get("authority"),
             row.get("entry_action"), row.get("human_present"),
             row.get("model") or execution.get("model"), row.get("variant") or execution.get("variant")))


def seed_tenures_from_note(tx, note, program, *, now=T0):
    """A pre-cutover fixture root's raw ``program_interface.sessions`` rows → ``seats_tenures`` (newest open)."""
    import yaml
    interface = {}
    for body in re.findall(r"```(?:yaml|yml)?\s*\n(.*?)```", note or "", re.S):
        try:
            value = yaml.safe_load(body)
        except yaml.YAMLError:
            continue
        if isinstance(value, dict) and isinstance(value.get("program_interface"), dict):
            interface = value["program_interface"]
            break
    rows = []
    for row in (interface.get("sessions") or []):
        if not isinstance(row, dict):
            continue
        execution = row.get("execution") if isinstance(row.get("execution"), dict) else {}
        rows.append({"number": row.get("number"),
                     "session": row.get("opencode_session_id") or row.get("session") or execution.get("id"),
                     "state": row.get("state"), "report_ap": row.get("report"), "briefs": row.get("briefs") or [],
                     "authority": row.get("authority"), "entry_action": row.get("entry_action"),
                     "human_present": row.get("human_present"), "model": execution.get("model"),
                     "variant": execution.get("variant"), "sub_ordinal": row.get("sub_ordinal") or ""})
    put_tenures(tx, program, rows, now=now)


def registry_rows(note: str) -> list[dict]:
    """A root note's raw ``program_interface.sessions`` mirror rows (W4-A retired the compat reader; same shape)."""
    from oc_common import extract_yaml_block
    block = extract_yaml_block(note or "", "program_interface") or {}
    interface = block.get("program_interface") if isinstance(block, dict) else {}
    sessions = interface.get("sessions") if isinstance(interface, dict) else []
    return [row for row in (sessions or []) if isinstance(row, dict)]


def prepare_file_store(path=None):
    """Open the test's own file engine store and ensure every schema a producer path expects; → the store."""
    from engine.store import Store, default_path
    from engine.meta import index
    from engine.meta import closes as meta_closes
    from engine.msg import Mail
    from engine.seats import tenures as seated
    store = Store.open(path or default_path())
    index.ensure(store)
    seated.ensure(store)
    meta_closes.ensure(store)
    Mail.ensure(store)
    mark_cutovers(store)
    return store


def mark_cutovers(store) -> None:
    """A test's fresh store stands for a deployed one: records, marks, and cards read as migrated.

    The production cutover gates are seeded here; a pre-cutover refusal test opens its own store and
    never calls this helper.
    """
    from engine.prog import Boom, ProgRecords
    ProgRecords.ensure(store)
    Boom.ensure(store)
    ProgRecords(store).mark_migrated()
    from engine.mark.schema import ensure as mark_schema
    from engine.mark.store import MarkStore
    mark_schema(store)
    MarkStore(store).mark_migrated_for_test()
    from engine.prog import cards
    cards.ensure(store)
    with store.write("prog") as tx:
        tx.execute("INSERT OR REPLACE INTO prog_cards_meta(key, value) VALUES ('migrated_at', ?)", (str(T0),))


def make_launch_owner(*, kind="seat", lifetime_class=None, program=None, accounting_owner=None, row=None,
                      socket=None, parent=None, extra_labels=None) -> dict:
    """The same flat typed launch facts accepted as host labels and OpenCode metadata."""
    fields = {"kind": kind, "lifetime_class": lifetime_class, "program": program,
              "accounting_owner": accounting_owner, "row": row, "socket": socket, "parent_seat": parent}
    return {**{k: v for k, v in fields.items() if v is not None}, **(extra_labels or {})}


def make_holder_live_callback(store):
    """The public index-only liveness seam, reused by standing-seat tests."""
    return Meta(store).holder_live


def plant_heartbeat(store, *, at=T0) -> None:
    """Plant a keeper beat without creating a second lifecycle authority."""
    with store.write("engine") as tx:
        tx.execute("INSERT OR REPLACE INTO engine_heartbeat(id, pass, started_at, ended_at) VALUES (1, 1, ?, ?)", (at, at))
