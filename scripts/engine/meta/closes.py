"""The durable, per-generation close authority (W1-G). Native actuators are injected.

Reads never admit a schema. The keeper polls transport futures without waiting; only
host admission takes a teardown slot. Release evidence never substitutes for silence.
"""
from __future__ import annotations

import base64
import builtins
import json
import math
import time

import session_card
import session_ids

from . import index, rules
from .holds import decider as make_decider, is_decider
from .views import coverage_state

SCHEMA_NAME = "meta.closes"
MAX_TERMINATING_PER_RUNTIME = 4
CLOSE_STUCK_S = 60.0
RELEASE_STUCK_S = 300.0
HANDOVER_SELF_SHELL_DRAIN_S = 30.0
HOST_HEALTH_STALE_S = 120.0
LIFECYCLE_MEMORY_INTERVAL_S = 900.0
LIFECYCLE_MEMORY_STALE_S = 3600.0
CLOCK_SKEW_TOLERANCE_S = 30.0
MAX_SEED_READBACKS_PER_PASS = 4
PAGE = 64
CLOSE_MODES_DB = frozenset({"automatic", "handover", "operator", "force", "final", "setup_cleanup"})
CLOSE_STATES = frozenset({"admitted", "terminating", "process_absent", "released", "close_stuck",
                          "release_stuck", "cancelled"})
SLOT_STATES = frozenset({"terminating"})
TERMINAL_STATES = frozenset({"released", "cancelled"})
ACTIVE_STATES = ("admitted", "terminating", "process_absent", "close_stuck", "release_stuck")
CLOSES_SCHEMA = ((
    """CREATE TABLE IF NOT EXISTS meta_session_closes (
        session_id TEXT NOT NULL,
        generation INTEGER NOT NULL CHECK(generation >= 0),
        close_id TEXT NOT NULL UNIQUE,
        mode TEXT NOT NULL CHECK(mode IN ('automatic','handover','operator','force','final','setup_cleanup')),
        decider TEXT NOT NULL CHECK(json_valid(decider)),
        admitted_at REAL NOT NULL,
        state TEXT NOT NULL CHECK(state IN ('admitted','terminating','process_absent','released','close_stuck',
                                           'release_stuck','cancelled')),
        terminate_started_at REAL,
        finished_by TEXT CHECK(finished_by IS NULL OR finished_by IN
                              ('eof','sigterm','sigkill','natural_exit','already_absent','preempted')),
        exited_at REAL,
        process_absent_at REAL,
        absence_proved INTEGER NOT NULL DEFAULT 0 CHECK(absence_proved IN (0,1)),
        owner_uncertain INTEGER NOT NULL DEFAULT 0 CHECK(owner_uncertain IN (0,1)),
        release_outstanding TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(release_outstanding)),
        released_at REAL,
        stuck_since REAL,
        last_witness_at REAL,
        last_error TEXT,
        version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1),
        PRIMARY KEY (session_id, generation)
    )""",
    # Store authorizes index names as well as their tables; preserve the meta_ owner prefix.
    "CREATE INDEX IF NOT EXISTS meta_session_closes_state_admitted "
    "ON meta_session_closes(state, admitted_at)",
    "CREATE INDEX IF NOT EXISTS meta_session_closes_sid_gen ON meta_session_closes(session_id, generation)",
),)


def card_close_mode(db_mode: str) -> str:
    """Translate RPC/database spelling at the pure card boundary, never inside may_close."""
    if db_mode not in CLOSE_MODES_DB:
        raise ValueError("invalid close mode")
    return "forced" if db_mode in ("force", "setup_cleanup") else db_mode


def ensure(store):
    store.schema(SCHEMA_NAME, CLOSES_SCHEMA)


def present(store):
    return store.table_exists("meta_session_closes")


def _dump(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False)


def _row(value):
    value = dict(value)
    for key in ("decider", "release_outstanding"):
        value[key] = json.loads(value[key])
    return value


def _runtime(sid):
    """The close engine's runtime name, decided strictly by the shared id codec (no prefix sniff, no OpenCode
    catch-all): a malformed id raises ``ValueError`` before any close row is written."""
    backend = session_ids.parse_session_id(sid, min_opencode_len=1).backend
    return "neon" if backend == "antigravity" else backend


def _generation(card):
    return 0 if card.get("generation") is None and card.get("runtime") == "opencode" else card.get("generation")


def _one(store, sid, generation):
    if not present(store):
        return None
    rows = store.read("SELECT * FROM meta_session_closes WHERE session_id=? AND generation=?", (sid, generation))
    return _row(rows[0]) if rows else None


def _cas(store, row, **changes):
    if not changes:
        return row
    columns, args = [], []
    for key, value in changes.items():
        columns.append(f"{key}=?")
        args.append(_dump(value) if key in ("decider", "release_outstanding") else value)
    with store.write("meta") as tx:
        changed = tx.execute("UPDATE meta_session_closes SET " + ", ".join(columns) + ", version=version+1 "
                             "WHERE session_id=? AND generation=? AND version=?",
                             (*args, row["session_id"], row["generation"], row["version"])).rowcount
    return _one(store, row["session_id"], row["generation"]) if changed else None


def _memo(store, name, default=None):
    if not index.present(store):
        return default
    rows = store.read("SELECT cursor FROM meta_cursors WHERE feed=?", ("closes." + name,))
    return json.loads(rows[0]["cursor"]) if rows and rows[0]["cursor"] is not None else default


def _remember(store, name, value, now):
    with store.write("meta") as tx:
        index.set_cursor(tx, "closes." + name, _dump(value), now=now)


def _forget(store, name):
    """Remove cleared close intake memory rather than preserving an empty cursor."""
    if _memo(store, name) is None:
        return
    with store.write("meta") as tx:
        tx.execute("DELETE FROM meta_cursors WHERE feed=?", ("closes." + name,))


def _outstanding(release):
    value = release.get("outstanding")
    if not isinstance(value, builtins.list) or not all(isinstance(v, str) for v in value):
        return None
    return builtins.list(dict.fromkeys("syncer_watch" if v == "watches" else v for v in value))


def _release(card, facts, generation):
    root = card.get("release") or facts.get("release")
    if not isinstance(root, dict):
        return None
    candidates = [root, *(root.get("previous") or [])]
    return next((r for r in candidates if isinstance(r, dict) and r.get("generation") == generation), None)


def list(store, *, state=None, session_id=None, release_stuck=False, limit=20, cursor=None):
    """Read a stable admitted-time keyset page, including old generations, without ensure."""
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
        raise ValueError("limit must be a positive integer")
    if state is not None and state not in CLOSE_STATES:
        raise ValueError("invalid close state")
    if release_stuck and state not in (None, "release_stuck"):
        return [], False, None
    state = "release_stuck" if release_stuck else state
    where, args = [], []
    for column, value in (("state", state), ("session_id", session_id)):
        if value is not None:
            where.append(f"{column}=?")
            args.append(value)
    if cursor is not None:
        try:
            scope, key = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
            if scope != [state, session_id] or len(key) != 3:
                raise ValueError
            age, sid, gen = key
            if not isinstance(age, (int, float)) or not isinstance(sid, str) or not isinstance(gen, int):
                raise ValueError
        except (ValueError, TypeError, UnicodeError):
            raise ValueError("invalid close cursor") from None
        where.append("(admitted_at,session_id,generation) < (?,?,?)")
        args.extend(key)
    if not present(store):
        return [], False, None
    rows = store.read("SELECT * FROM meta_session_closes" + (" WHERE " + " AND ".join(where) if where else "")
                      + " ORDER BY admitted_at DESC,session_id DESC,generation DESC LIMIT ?", (*args, limit + 1))
    more, rows = len(rows) > limit, [_row(r) for r in rows[:limit]]
    token = (base64.urlsafe_b64encode(_dump([[state, session_id], [
        rows[-1]["admitted_at"], rows[-1]["session_id"], rows[-1]["generation"]]]).encode()).decode().rstrip("=")
             if more else None)
    return rows, more, token


def for_session(store, sid):
    if not present(store):
        return []
    return [_row(r) for r in store.read(
        "SELECT * FROM meta_session_closes WHERE session_id=? ORDER BY generation DESC", (sid,))]


# @beacon[
#   id=engine-meta-closes@by_session,
#   slice_labels=opc-session-lifecycle,opc-engine,
#   kind=ast,
#   comment=Read many sessions' durable close rows in one grouped read per 500 (a batch's answer, never one query per session); each session's rows are for_session()'s own, newest generation first, absent when it has none.,
# ]
def by_session(store, ids):
    """``for_session(sid)`` for each id at once: ``{session_id: [row, ...]}``, each list in ``for_session()``'s own
    order (generation DESC); an id with no close row is absent. One read per 500 ids, never one per session."""
    wanted = [sid for sid in dict.fromkeys(ids or ()) if sid]
    if not wanted or not present(store):
        return {}
    out: dict[str, list] = {}
    for at in range(0, len(wanted), 500):      # SQLite's bound on parameters (as Meta.sessions' BATCH)
        chunk = wanted[at:at + 500]
        for r in store.read("SELECT * FROM meta_session_closes WHERE session_id IN "
                            f"({','.join('?' * len(chunk))}) ORDER BY session_id, generation DESC", chunk):
            out.setdefault(r["session_id"], []).append(_row(r))
    return out


def for_sessions(store, sids):
    """Every close generation of every named session in one read: ``{sid: [rows]}`` for a page."""
    found = by_session(store, sids)
    return {sid: found.get(sid, []) for sid in dict.fromkeys(sids or ()) if sid}


def release_stuck_sessions(store):
    if not present(store):
        return set()
    return {r["session_id"] for r in store.read(
        "SELECT session_id FROM meta_session_closes WHERE state='release_stuck'")}


def _counts(store):
    counts = {"claude": 0, "neon": 0, "opencode": 0}
    if present(store):
        for r in store.read("SELECT session_id FROM meta_session_closes WHERE state='terminating' AND absence_proved=0"):
            rt = _runtime(r["session_id"])
            if rt != "opencode":
                counts[rt] += 1
    return counts


def health_summary(store, *, host_health=None):
    """Read close faults and host-wide durability; a missing session witness never poisons the host."""
    host_health = _memo(store, "health") if host_health is None else host_health
    summary = {"populated_by": "w1-g", "closes_in_flight": _counts(store),
               "close_stuck": [], "release_stuck": [],
               "host_durability": {"status": "unknown", "unhealthy": [], "syncer_lag": False}}
    durable = summary["host_durability"]
    syncer = (host_health or {}).get("syncer") or {}
    if syncer:
        durable["syncer_lag"] = syncer.get("syncer_lag") is True
        bad = syncer.get("host_durability_unhealthy") is True or syncer.get("state") == "unhealthy"
        durable["status"] = ("unhealthy" if bad else "degraded" if durable["syncer_lag"] or
                             syncer.get("durability_degraded") is True or syncer.get("state") == "degraded" else
                             "ok" if syncer.get("mode") == "group" and syncer.get("state") == "running" else "unknown")
        if bad:
            durable["unhealthy"].append({"runtime": "host", "last_error": syncer.get("last_error"),
                                          "code": "host_durability_unhealthy"})
        elif durable["status"] == "unknown":
            durable["unhealthy"].append({"runtime": "host", "last_error": "witness_missing"})
    if not present(store):
        return summary
    if not syncer:
        native = store.read("SELECT session_id,generation FROM meta_session_closes WHERE "
                            "state IN ('admitted','terminating','process_absent','close_stuck','release_stuck') "
                            "AND (session_id LIKE 'cc-%' OR session_id LIKE 'agy-%') LIMIT 1")
        if native:
            durable["unhealthy"].append({**dict(native[0]), "last_error": "witness_missing"})
    for state in ("close_stuck", "release_stuck"):
        keys = ["session_id", "generation", "close_id", "stuck_since", "last_error"]
        if state == "release_stuck":
            keys.append("release_outstanding")
        summary[state] = [{k: r[k] for k in keys} for r in (
            _row(v) for v in store.read("SELECT * FROM meta_session_closes WHERE state=? ORDER BY admitted_at", (state,)))]
    for r in store.read("SELECT session_id,generation,last_error FROM meta_session_closes WHERE "
                        "state IN ('admitted','terminating','process_absent','close_stuck','release_stuck') "
                        "AND last_error = 'host_unreachable'"):
        durable["unhealthy"].append(dict(r))
        if durable["status"] not in ("unhealthy", "degraded"):
            durable["status"] = "unknown"
    return summary


def _valid_num(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _cleared_health_memo(error, polled_at: float) -> dict:
    return {
        "error": error or "host_unreachable",
        "polled_at": float(polled_at),
        "lifecycle": None,
        "antigravity": None,
        "implemented": None,
        "lifecycle_memory": None,
        "lifecycle_memory_at": None,
    }


def _carry_lifecycle_memory(prior, now: float) -> tuple[dict | None, float | None]:
    if not isinstance(prior, dict) or prior.get("error"):
        return None, None
    lm = prior.get("lifecycle_memory")
    lm_at = prior.get("lifecycle_memory_at")
    if (isinstance(lm, dict) and _valid_num(lm_at)
            and -CLOCK_SKEW_TOLERANCE_S <= (now - float(lm_at)) <= LIFECYCLE_MEMORY_STALE_S):
        return dict(lm), float(lm_at)
    return None, None


def host_health_view(store, *, now: float, keeper_stale: bool, store_restore_marker: str | None) -> dict:
    """Read-time projection of memoized host health with wall-clock staleness, keeper-age and restore gating."""
    now = float(now)
    memo = _memo(store, "health")
    has_memo = isinstance(memo, dict) and bool(memo)
    raw_polled = memo.get("polled_at") if has_memo else None
    polled_at = float(raw_polled) if _valid_num(raw_polled) else None
    age_s = (now - polled_at) if polled_at is not None else None
    has_error = bool(has_memo and memo.get("error"))
    base_fresh = bool(
        has_memo
        and not has_error
        and not keeper_stale
        and store_restore_marker is None
        and polled_at is not None
        and -CLOCK_SKEW_TOLERANCE_S <= (now - polled_at) <= HOST_HEALTH_STALE_S
    )
    raw_lm = memo.get("lifecycle_memory") if has_memo else None
    raw_lm_at = memo.get("lifecycle_memory_at") if has_memo else None
    lm_at = float(raw_lm_at) if _valid_num(raw_lm_at) else None
    lm_fresh = bool(
        base_fresh
        and isinstance(raw_lm, dict)
        and lm_at is not None
        and -CLOCK_SKEW_TOLERANCE_S <= (now - lm_at) <= LIFECYCLE_MEMORY_STALE_S
    )
    ag = memo.get("antigravity") if (has_memo and isinstance(memo.get("antigravity"), dict)) else {}
    implemented = (memo.get("implemented")
                   if (has_memo and isinstance(memo.get("implemented"), (builtins.list, tuple))) else ())
    status = "ok" if base_fresh else ("error" if has_error else "stale" if has_memo else "missing")
    return {
        "status": status,
        "present": base_fresh,
        "stale": not base_fresh,
        "polled_at": polled_at,
        "age_s": age_s,
        "observer_active": isinstance(ag.get("observer"), dict) if base_fresh else False,
        "lifecycle_active": isinstance(memo.get("lifecycle"), dict) if base_fresh else False,
        "forget_neon": ("forget_neon" in implemented) if base_fresh else False,
        "antigravity_native": dict(ag["native"]) if (base_fresh and isinstance(ag.get("native"), dict)) else None,
        "lifecycle": dict(memo["lifecycle"]) if (base_fresh and isinstance(memo.get("lifecycle"), dict)) else None,
        "lifecycle_memory": dict(raw_lm) if lm_fresh else None,
        "lifecycle_memory_at": lm_at if lm_fresh else None,
        "lifecycle_memory_stale": not lm_fresh,
    }


def project_assessment(assessment, rows):
    """Attach durable close/release facts without changing the pure F1 oracle or hiding old generations."""
    if not rows:
        # No close row: the same projection over a structural copy of the oracle's answer (a batch projects thousands
        # of rows, and a full deepcopy of each assessment costs more than the rest of the projection together).
        result = {**assessment}
        collection = {**(assessment.get("collection") or {})}
        collection["release"] = {**(collection.get("release") or {}), "previous": []}
        result["collection"] = collection
        result["diagnostics"] = {**(assessment.get("diagnostics") or {}), "stuck": False}
        return result
    result = dict(assessment)
    generation = (result.get("identity") or {}).get("generation")
    if generation is None and (result.get("identity") or {}).get("runtime") == "opencode":
        generation = 0
    current = next((r for r in rows if r["generation"] == generation), None)
    collection = {**(assessment.get("collection") or {})}
    result["collection"] = collection
    if current:
        collection["close_admission"] = {k: current.get(k) for k in ("state", "close_id", "generation", "mode", "decider")}
        collection["release"] = {
            "generation": current["generation"],
            "state": ("released" if current["state"] == "released" else "release_stuck" if
                      current["state"] == "release_stuck" else "releasing" if current["absence_proved"] else "none"),
            "outstanding": current["release_outstanding"], "released_at": current["released_at"],
            "stuck_since": current["stuck_since"]}
    collection["release"] = {**(collection.get("release") or {}), "previous": [
        dict(r) for r in rows if r["generation"] != generation and r["state"] not in TERMINAL_STATES]}
    result["diagnostics"] = {**(assessment.get("diagnostics") or {}), "stuck": any(
        r["state"] in ("close_stuck", "release_stuck") for r in rows)}
    return result


# @beacon[
#   id=engine-meta-closes@Close,
#   slice_labels=opc-session-lifecycle,opc-engine,
#   kind=ast,
#   comment=Own per-generation close admission reconciliation and release receipts. Re-admit through the fresh host gate; closing-card promotion and preemption must belong to the current attempt while pending transport receipts retain custody. Keep synchronous RPCs outside write transactions and count only terminating generations toward each runtime cap. Reads never ensure a schema.,
# ]
class Close:
    """One durable authority with attempt-qualified card transitions; pending transport receipts retain custody."""

    ensure = staticmethod(ensure)
    list = staticmethod(list)
    for_session = staticmethod(for_session)
    health_summary = staticmethod(health_summary)

    def __init__(self, store, *, meta=None, door=None, clock=time.time):
        self.store, self.meta, self.door, self.clock = store, meta, door, clock
        self.boot_id = None           # Keeper supplies its startup witness, outside the pass.
        self.monotonic = time.monotonic
        self._pending = {}
        self._seed_pending = {}
        self._health_pending = None
        self._health_req_seq = 0
        self._retirement_pending = {}
        self.read_holds = None        # Keeper injects Room.holds, retaining its real envelope.

    def admit(self, sid, *, generation, mode, decider, now=None, dispatch=True):
        """CAS a zero-slot admission, then dispatch within the runtime cap without holding a write transaction."""
        card_close_mode(mode)
        if not isinstance(generation, int) or isinstance(generation, bool) or generation < 0:
            raise ValueError("generation must be a non-negative integer")
        if not isinstance(sid, str) or not sid.startswith(("cc-", "agy-", "ses_")):
            raise ValueError("close requires an exact session ID")
        if not is_decider(decider):
            raise ValueError("close requires a typed decider")
        now = float(self.clock() if now is None else now)
        ensure(self.store)
        with self.store.write("meta") as tx:
            admitted = tx.execute("INSERT INTO meta_session_closes(session_id,generation,close_id,mode,decider,admitted_at,state) "
                                  "VALUES (?,?,?,?,?,?,'admitted') ON CONFLICT(session_id,generation) DO NOTHING",
                                  (sid, generation, f"close:{sid}:{generation}", mode, _dump(decider), now)).rowcount
        row = _one(self.store, sid, generation)
        if row["state"] == "cancelled" and mode in ("automatic", "operator", "handover", "force"):
            row = _cas(self.store, row, state="admitted", mode=mode, decider=decider, admitted_at=now,
                       terminate_started_at=None, finished_by=None, last_error=None) or _one(self.store, sid, generation)
        if dispatch and row["state"] == "admitted" and self.door is not None:
            if _runtime(sid) == "opencode" and mode == "handover":
                source = index.session(self.store, sid)
                card = ((source or {}).get("facts") or {}).get("card1") or {}
                if not self._opencode_ready(card, now, now):
                    return row
            # Native I/O never holds the Store's global write lock. _response performs
            # its own short versioned CAS after the bounded admission RPC returns.
            if _runtime(sid) == "opencode" or _counts(self.store)[_runtime(sid)] < MAX_TERMINATING_PER_RUNTIME:
                result = self.door.close_session(sid, generation=generation, close_id=row["close_id"],
                                                 mode=row["mode"], decider=row["decider"])
                row = self._response(row, result, now) or _one(self.store, sid, generation)
        return row

    def _response(self, row, response, now):
        """Apply the exact actuator receipt without rolling a newer absence or timeout witness backward."""
        if not isinstance(response, dict):
            return _cas(self.store, row, last_error="host_unreachable")
        if (response.get("close_id", row["close_id"]) != row["close_id"]
                or response.get("generation", row["generation"]) != row["generation"]):
            return _cas(self.store, row, last_error="witness_missing")
        status = response.get("status")
        if status in ("admitted", "already_closing"):
            if row["absence_proved"] or row["state"] == "close_stuck":
                return row
            return _cas(self.store, row, state="terminating", terminate_started_at=row["terminate_started_at"] or now,
                        last_witness_at=now, last_error=None)
        if status == "preempted":
            if row["absence_proved"]:
                return row
            return _cas(self.store, row, state="cancelled", finished_by="preempted",
                        last_error=response.get("code") or "close_preempted")
        if status == "already_absent" and response.get("absence_proved") is True:
            release = response.get("release")
            release = release if isinstance(release, dict) and release.get("generation") == row["generation"] else None
            outstanding = _outstanding(release) if release is not None else None
            released = release is not None and outstanding == [] and release.get("released_at") is not None
            return _cas(self.store, row, state="released" if released else "process_absent", absence_proved=1,
                        finished_by=response.get("finished_by") or "already_absent",
                        exited_at=response.get("exited_at") if response.get("exited_at") is not None else now,
                        process_absent_at=now, release_outstanding=outstanding if outstanding is not None else [],
                        released_at=release.get("released_at") if released else None, last_witness_at=now,
                        last_error=None if release is not None else "witness_missing")
        return _cas(self.store, row, last_error="host_unreachable" if status == "host_unreachable" else
                    response.get("code") or response.get("error") or "witness_missing")

    def _active_page(self):
        after = _memo(self.store, "active_cursor")
        where, args = "state IN ('admitted','terminating','process_absent','close_stuck','release_stuck')", []
        if after:
            where += " AND (admitted_at,session_id,generation) > (?,?,?)"
            args.extend(after)
        rows = self.store.read("SELECT * FROM meta_session_closes WHERE " + where +
                               " ORDER BY admitted_at,session_id,generation LIMIT ?", (*args, PAGE))
        return [_row(r) for r in rows]

    # @beacon[
    #   id=engine-meta-closes@Close._reconcile,
    #   slice_labels=opc-session-lifecycle,opc-engine,
    #   kind=ast,
    #   comment=Reconcile exact-generation absence and release with current-attempt promotion and preemption. Strict pre-W1-G absence settles legacy release; current and older missing witnesses become idempotent release_stuck at 300 seconds without blocking sibling sessions. Stale evidence never proves release.,
    # ]
    def _reconcile(self, row, coverage, now):
        """Reconcile exact-generation evidence, bounded missing releases and strict pre-W1-G legacy absence."""
        sid, generation = row["session_id"], row["generation"]
        source = index.session(self.store, sid)
        card = ((source or {}).get("facts") or {}).get("card1")
        rt = _runtime(sid)
        state = coverage_state(coverage.get("antigravity" if rt == "neon" else rt))
        error = "host_unreachable" if state in ("silent", "not_offered") else "witness_missing"
        current = session_card.assess(card, context={"coverage_state": state}, now=now)["observation"]["status"]
        good = state == "ok" and current == "current"
        changes = {}
        if not good:
            changes["last_error"] = error
        else:
            facts = source.get("facts") or {}
            same = _generation(card) == generation
            closing = card.get("close") or {}
            release = _release(card, facts, generation)
            process = card.get("process") or {}
            absent = (same and (process.get("absence_proved") is True or
                      process.get("state") in ("absent", "none") or bool(card.get("forgotten"))))
            # release.previous is an exit checklist for that exact older generation.
            absent = absent or (not same and release is not None)
            requested_at = closing.get("requested_at")
            # close_id identifies a generation, not a retry. The host's retained
            # attempt timestamp must belong to this admission, and an outstanding
            # dispatch owns its exact response even if a newer card is published first.
            if (same and not row["absence_proved"] and closing.get("close_id") == row["close_id"]
                    and not absent and (sid, generation) not in self._pending
                    and type(requested_at) in (int, float) and requested_at >= row["admitted_at"]
                    and closing.get("preempted") and not closing.get("effect_started")
                    and closing.get("state") != "closing"):
                return _cas(self.store, row, state="cancelled", finished_by="preempted",
                            last_witness_at=now, last_error=closing["preempted"]) or row
            changes.update(last_witness_at=now, owner_uncertain=int((card.get("process") or {}).get("state") == "unknown"),
                           last_error="close_stuck:timeout_60s" if row["state"] == "close_stuck" else None)
            if not same and release is None:
                changes["last_error"] = "witness_missing"
            elif rt == "opencode" and row["mode"] == "handover":
                # A no-process OpenCode card says nothing about retirement of its shells.
                changes["last_error"] = None
            else:
                if absent:
                    # W6-Engine-Typed (§6.3): the typed session row's end time is read before the card's or the
                    # facts' copy (both are the same fact, the typed column is the authority once the index holds it).
                    changes.update(absence_proved=1, state="process_absent", last_error=None,
                                   process_absent_at=row["process_absent_at"] or now,
                                   exited_at=row["exited_at"] or (release or {}).get("exited_at") or
                                   (source or {}).get("ended_at") or card.get("exited_at") or
                                   facts.get("exited_at") or now)
                elif same and row["state"] == "admitted" and (card.get("close") or {}).get("state") == "closing":
                    close = card.get("close") or {}
                    if (close.get("close_id") == row["close_id"] and type(requested_at) in (int, float)
                            and requested_at >= row["admitted_at"]):
                        changes.update(state="terminating", terminate_started_at=row["terminate_started_at"] or now,
                                       last_error=None)
                if row["absence_proved"] or changes.get("absence_proved"):
                    outstanding = _outstanding(release) if release is not None else None
                    legacy_absent = (release is None and same and process.get("state") == "absent"
                                     and process.get("absence_proved") is True
                                     and type(process.get("unreleased_generations")) is int
                                     and process["unreleased_generations"] == 0
                                     and closing.get("state") in (None, "none")
                                     and row["terminate_started_at"] is None
                                     and row["finished_by"] in (None, "already_absent"))
                    if legacy_absent:
                        changes.update(state="released", release_outstanding=[], last_error=None,
                                       finished_by="already_absent", released_at=now, stuck_since=None)
                    elif outstanding is None:
                        changes["last_error"] = "witness_missing"
                        changes.pop("state", None) if row["absence_proved"] else None
                    else:
                        changes.update(release_outstanding=outstanding, last_error=None)
                        if outstanding == [] and release.get("released_at") is not None:
                            changes.update(state="released", released_at=release["released_at"], stuck_since=None)
                        elif outstanding and now - (changes.get("exited_at") or row["exited_at"] or
                                                   row["process_absent_at"] or row["admitted_at"]) >= RELEASE_STUCK_S:
                            changes.update(state="release_stuck", stuck_since=row["stuck_since"] or now,
                                           last_error="release_stuck:" + ",".join(outstanding))
                        elif row["state"] == "release_stuck":
                            changes["state"] = "release_stuck"
            if (changes.get("last_error") == "witness_missing"
                    and (not same or row["absence_proved"] or changes.get("absence_proved"))
                    and now - (changes.get("exited_at") or row["exited_at"] or
                               row["process_absent_at"] or row["admitted_at"]) >= RELEASE_STUCK_S):
                changes.update(state="release_stuck", stuck_since=row["stuck_since"] or now,
                               last_error="release_stuck:witness_missing")
        # The teardown bound frees a slot even while a witness is missing.
        if (row["state"] == "terminating" and not row["absence_proved"] and not changes.get("absence_proved")
                and row["terminate_started_at"] is not None and now - row["terminate_started_at"] >= CLOSE_STUCK_S):
            changes.update(state="close_stuck", stuck_since=row["stuck_since"] or now)
            if good:
                changes["last_error"] = "close_stuck:timeout_60s"
        changed = {k: v for k, v in changes.items() if row.get(k) != v}
        if row["state"] == "release_stuck" and set(changed) == {"last_witness_at"}:
            changed.clear()   # An unchanged stuck reading is not a new durable version on every keeper pass.
        return (_cas(self.store, row, **changed) or row) if changed else row

    def _poll_health(self, now, supplied):
        now = float(now)
        if supplied is not None:
            # An explicit observation invalidates any in-flight poll: its late result must never overwrite this.
            self._health_req_seq += 1
            self._health_pending = None
            if not isinstance(supplied, dict) or supplied.get("error"):
                error = supplied.get("error") if isinstance(supplied, dict) else "invalid_health_reply"
                record = _cleared_health_memo(error, now)
                _remember(self.store, "health", record, now)
                return record
            prior = _memo(self.store, "health")
            record = dict(supplied)
            record.pop("error", None)
            record["polled_at"] = float(supplied["polled_at"]) if _valid_num(supplied.get("polled_at")) else now
            if isinstance(supplied.get("lifecycle_memory"), dict):
                record["lifecycle_memory_at"] = (float(supplied["lifecycle_memory_at"])
                                                 if _valid_num(supplied.get("lifecycle_memory_at")) else now)
                record["lifecycle_memory_error"] = None
            else:
                lm, lm_at = _carry_lifecycle_memory(prior, now)
                record["lifecycle_memory"] = lm
                record["lifecycle_memory_at"] = lm_at
            _remember(self.store, "health", record, now)
            return record
        if self._health_pending is not None:
            seq, started_at, requested_mem, fut = self._health_pending
            if seq != self._health_req_seq:
                self._health_pending = None      # a late result from an invalidated poll is discarded
            elif fut.done():
                self._health_pending = None
                try:
                    value = fut.result()
                except Exception:
                    value = {"error": "host_unreachable"}
                if not isinstance(value, dict) or value.get("error"):
                    error = value.get("error") if isinstance(value, dict) else "invalid_health_reply"
                    record = _cleared_health_memo(error, started_at)   # fail closed: never carry old host facts
                else:
                    prior = _memo(self.store, "health")
                    record = dict(value)
                    record.pop("error", None)
                    # The conservative lower bound of when the observation could have been taken, never late `now`.
                    record["polled_at"] = float(started_at)
                    if isinstance(value.get("lifecycle_memory"), dict):
                        record["lifecycle_memory_at"] = float(started_at)
                        record["lifecycle_memory_error"] = None
                    elif requested_mem:
                        record["lifecycle_memory"] = None
                        record["lifecycle_memory_at"] = None
                        record["lifecycle_memory_error"] = "missing"
                    else:
                        lm, lm_at = _carry_lifecycle_memory(prior, now)
                        record["lifecycle_memory"] = lm
                        record["lifecycle_memory_at"] = lm_at
                _remember(self.store, "health", record, now)
        current = _memo(self.store, "health")
        if self._health_pending is None and hasattr(self.door, "begin_health"):
            lm_at = current.get("lifecycle_memory_at") if isinstance(current, dict) else None
            want_mem = ((not _valid_num(lm_at)) or ((now - float(lm_at)) >= LIFECYCLE_MEMORY_INTERVAL_S)
                        or (now < float(lm_at) - CLOCK_SKEW_TOLERANCE_S))
            seq = self._health_req_seq
            fut = self.door.begin_health(lifecycle_memory=want_mem)
            self._health_pending = (seq, now, want_mem, fut)
        return current

    def _candidate_page(self):
        """Include cold current cards whose unknown work has not yet yielded a lifecycle value."""
        cursor = _memo(self.store, "candidate_cursor")
        where = "(state IN ('starting','open') OR state IS NULL)"
        args = []
        if cursor:
            age, sid = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
            where += " AND (COALESCE(recency,created,0),id) < (?,?)"
            args.extend((age, sid))
        rows = self.store.read("SELECT id FROM meta_sessions WHERE " + where +
                               " ORDER BY COALESCE(recency,created,0) DESC,id DESC LIMIT ?", (*args, PAGE))
        return index.sessions(self.store, ids=[row["id"] for row in rows], limit=PAGE)

    @staticmethod
    def _opencode_ready(card, retired_at, now, *, shell_witness=None):
        """The expressly scoped OpenCode branch: no invented per-session OS process."""
        work, turn, episode = card.get("work") or {}, card.get("turn") or {}, card.get("episode") or {}
        observed_self = bool((shell_witness or {}).get("ok") and (shell_witness or {}).get("only_self_shell")
                             and (shell_witness or {}).get("pending_inputs") == 0)
        if (work.get("pending_inputs") != 0 or (shell_witness or {}).get("pending_inputs", 0) != 0 or work.get("retry")
                or (card.get("schedule") or {}).get("coverage") != "complete"
                or (card.get("schedule") or {}).get("calls") or work.get("advisories")
                or any(h.get("released") is None for h in card.get("holds") or [])):
            return False
        if turn.get("state") == "idle" and episode.get("state") != "open":
            return work.get("coverage") == "complete"
        tasks = work.get("tasks") or []
        self_only = bool(tasks) and all(
            "oc_self_resume.sh" in str(t.get("command") or t.get("name") or "") for t in tasks)
        self_only = self_only or observed_self
        return (turn.get("state") == "in_progress" and episode.get("state") == "open"
                and self_only and (work.get("coverage") == "complete" or observed_self)
                and now - retired_at >= HANDOVER_SELF_SHELL_DRAIN_S)

    def _seed(self, row, card, assessment, now):
        work = card.get("work") or {}
        blockers = assessment["work"]["settlement_blockers"]
        # H19 P5: the one advisory is a structured reason (code 'advisory', subtype 'background_level_unknown');
        # its identity is never a colon-packed string and is never rebuilt from one.
        single_advisory = (
            isinstance(blockers, builtins.list) and len(blockers) == 1
            and isinstance(blockers[0], dict)
            and blockers[0].get("code") == "advisory"
            and blockers[0].get("subtype") == "background_level_unknown"
        )
        if (card.get("runtime") != "claude" or (card.get("episode") or {}).get("state") != "none"
                or work.get("advisories") != ["background_level_unknown"]
                or not single_advisory):
            return False
        generation = _generation(card)
        revision = card.get("work_revision", work.get("revision", card.get("version")))
        name = f"seed:{row['id']}:{generation}"
        if _memo(self.store, name, {}) == {"revision": revision}:
            return False
        # Commit the one-shot identity before transport; restart never manufactures another seed.
        _remember(self.store, name, {"revision": revision}, now)
        if hasattr(self.door, "begin_seed_readback"):
            self._seed_pending[(row["id"], generation)] = self.door.begin_seed_readback(
                row["id"], generation=generation)
        elif self.door is not None:
            self.door.seed_readback(row["id"], generation=generation)
        return True

    # @beacon[
    #   id=engine-meta-closes@Close.step,
    #   slice_labels=opc-session-lifecycle,opc-engine,
    #   kind=ast,
    #   comment=Advance bounded close and candidate pages with host_unreachable-only runtime blocking. Delete cleared blocked and released retirement cursors, drain at most 128 legacy empty blocked cursors per pass, and retain cancelled drain clocks. Current-attempt gates and per-runtime termination caps remain authoritative.,
    # ]
    def step(self, *, now=None, host_health=None, read_watches=None):
        """Advance bounded close work without session-witness host poison or cleared-cursor resurrection."""
        now = float(self.clock() if now is None else now)
        ensure(self.store)
        index.ensure(self.store)
        with self.store.write("meta") as tx:
            tx.execute("DELETE FROM meta_cursors WHERE feed IN "
                       "(SELECT feed FROM meta_cursors WHERE feed GLOB 'closes.blocked:*' "
                       "AND cursor='{}' LIMIT 128)")
        report = dict.fromkeys(("admitted", "handover_admitted", "dispatched", "reconciled", "seed_readbacks",
                                "close_stuck", "release_stuck"), 0)
        report["errors"] = []
        coverage = self.meta._coverage() if self.meta is not None else {}
        host_health = self._poll_health(now, host_health)
        broken, projected, handover_ready = set(), set(), set()
        active = self._active_page()
        for old in active:
            row = self._reconcile(old, coverage, now)
            report["reconciled"] += row["version"] != old["version"]
            projected.add(row["session_id"])
            if row["state"] == "released":
                _forget(self.store, "retired:" + row["session_id"])
                _forget(self.store, "blocked:" + row["session_id"])
                continue
            if row["last_error"] == "host_unreachable":
                broken.add(_runtime(row["session_id"]))
        _remember(self.store, "active_cursor", [active[-1][k] for k in
                  ("admitted_at", "session_id", "generation")] if len(active) == PAGE else None, now)
        # Poll previously dispatched admissions before counting and launching any more.
        for key, future in builtins.list(self._pending.items()):
            existing = _one(self.store, *key)
            if existing is None or existing["state"] in TERMINAL_STATES:
                del self._pending[key]
                continue
            if not future.done():
                continue
            del self._pending[key]
            row = _one(self.store, *key)
            try:
                response = future.result()
            except Exception:
                response = {"status": "host_unreachable"}
            if row is not None and row["state"] not in TERMINAL_STATES:
                row = self._response(row, response, now) or row
                projected.add(row["session_id"])
                if row["last_error"] == "host_unreachable":
                    broken.add(_runtime(row["session_id"]))
        for key, future in builtins.list(self._seed_pending.items()):
            if future.done():
                try:
                    future.result()
                except Exception as error:
                    report["errors"].append(f"seed readback: {error}")
                del self._seed_pending[key]
        candidates = self._candidate_page()
        watches = read_watches() if read_watches is not None else {}
        for row in candidates:
            sid = row["id"]
            projected.add(sid)
            card = (row.get("facts") or {}).get("card1")
            rt = _runtime(sid)
            source_state = coverage_state(coverage.get("antigravity" if rt == "neon" else rt))
            watched = watches.get(sid, 0) if isinstance(watches, dict) else int(sid in (watches or ()))
            context = {"coverage_state": source_state, "watched_count": max(
                watched, int((row.get("facts") or {}).get("watched") or 0))}
            if self.boot_id is not None:
                context.update(boot_id=self.boot_id, now_mono=self.monotonic())
            assessment = session_card.assess(card, context=context, observed_at=row.get("updated_at"), now=now)
            if assessment["observation"]["status"] != "current" or source_state != "ok":
                continue
            gen = _generation(card)
            if not isinstance(gen, int):
                continue
            current = _one(self.store, sid, gen)
            if current is not None and current["state"] == "released":
                _forget(self.store, "retired:" + sid)
                _forget(self.store, "blocked:" + sid)
                continue
            retired = False
            if card.get("class") == "conductor" and row.get("program") and self.read_holds is not None:
                answer = self.read_holds(f"program:{row['program']}", session=sid, index_only=True)
                data = answer.get("data") if isinstance(answer, dict) else None
                retired = (answer.get("ok") is True and not answer.get("error") and isinstance(data, dict)
                           and data.get("ok") is False and data.get("ended_reason") in ("handed_over", "sealed"))
            if retired:
                name = "retired:" + sid
                retired_at = _memo(self.store, name)
                if retired_at is None:
                    retired_at = now
                    _remember(self.store, name, retired_at, now)
                shell_witness = None
                pending = self._retirement_pending.get(sid)
                if pending is not None and pending[1].done():
                    del self._retirement_pending[sid]
                    if pending[0] == row.get("version"):
                        try:
                            shell_witness = pending[1].result()
                        except Exception:
                            pass
                ready = (self._opencode_ready(card, retired_at, now, shell_witness=shell_witness) if rt == "opencode" else
                         session_card.may_close(card, mode="handover")["ok"])
                if ready:
                    handover_ready.add(sid)
                if (rt == "opencode" and not ready and now - retired_at >= HANDOVER_SELF_SHELL_DRAIN_S
                        and sid not in self._retirement_pending and hasattr(self.door, "begin_retirement_witness")):
                    self._retirement_pending[sid] = (row.get("version"), self.door.begin_retirement_witness(sid))
                if ready and (current is None or current["state"] == "cancelled"):
                    self.admit(sid, generation=gen, mode="handover", now=now, dispatch=False,
                               decider=make_decider("keeper", f"handover:{row['program']}", attested=True))
                    report["handover_admitted"] += 1
                continue
            if current is not None and current["state"] != "cancelled":
                _forget(self.store, "blocked:" + sid)
                continue
            gate = assessment["collection"]["close_eligibility"]
            if gate["eligible"] is True and assessment["work"]["settled"] is True:
                self.admit(sid, generation=gen, mode="automatic", now=now, dispatch=False,
                           decider=make_decider("keeper", f"automatic:{card.get('class')}", attested=True))
                report["admitted"] += 1
            elif report["seed_readbacks"] < MAX_SEED_READBACKS_PER_PASS and self.door is not None:
                report["seed_readbacks"] += int(self._seed(row, card, assessment, now))
            name, code = "blocked:" + sid, gate.get("code")
            before = _memo(self.store, name, {})
            bound = session_card.collection_bound(card, code)
            if gate["eligible"] is False and bound is not None:
                since = before.get("since", now) if before.get("code") == code and before.get("generation") == gen else now
                _remember(self.store, name, {"code": code, "generation": gen, "since": since,
                          "raised_at": since + bound if now - since >= bound else None,
                          "advisory_detail": gate.get("advisory_detail") or []}, now)
            elif before:
                _forget(self.store, name)
        _remember(self.store, "candidate_cursor", index.session_cursor(candidates[-1]) if
                  len(candidates) == PAGE else None, now)
        counts = _counts(self.store)
        pending_counts = {rt: sum(_runtime(sid) == rt and
                                 (_one(self.store, sid, gen) or {}).get("state") == "admitted"
                                 for sid, gen in self._pending) for rt in counts}
        dispatch_after = _memo(self.store, "dispatch_cursor")
        where, args = "state='admitted'", []
        if dispatch_after:
            where += " AND (admitted_at,session_id,generation) > (?,?,?)"
            args.extend(dispatch_after)
        queued = self.store.read("SELECT * FROM meta_session_closes WHERE " + where +
                                 " ORDER BY admitted_at,session_id,generation LIMIT ?", (*args, PAGE))
        for value in queued:
            row = _row(value)
            sid, gen = row["session_id"], row["generation"]
            key, rt = (sid, gen), _runtime(sid)
            if (self.door is None or key in self._pending or rt in broken or
                    (rt != "opencode" and counts[rt] + pending_counts[rt] >= MAX_TERMINATING_PER_RUNTIME)):
                continue
            if rt == "opencode" and row["mode"] == "handover":
                source = index.session(self.store, sid)
                card = ((source or {}).get("facts") or {}).get("card1") or {}
                retired_at = _memo(self.store, "retired:" + sid, now)
                # Step B already established qualified drain readiness for a new row.
                if not (self._opencode_ready(card, retired_at, now) or sid in handover_ready):
                    continue
            if hasattr(self.door, "begin_close"):
                self._pending[key] = self.door.begin_close(
                    sid, generation=gen, close_id=row["close_id"], mode=row["mode"], decider=row["decider"])
                pending_counts[rt] += 1
            else:
                response = self.door.close_session(sid, generation=gen, close_id=row["close_id"],
                                                   mode=row["mode"], decider=row["decider"])
                updated = self._response(row, response, now) or row
                if updated["state"] == "terminating" and not updated["absence_proved"] and rt != "opencode":
                    counts[rt] += 1
                if updated["last_error"] == "host_unreachable":
                    broken.add(rt)
            report["dispatched"] += 1
            projected.add(sid)
        _remember(self.store, "dispatch_cursor", [queued[-1][k] for k in
                  ("admitted_at", "session_id", "generation")] if len(queued) == PAGE else None, now)
        summary = health_summary(self.store, host_health=host_health)
        report.update(close_stuck=len(summary["close_stuck"]), release_stuck=len(summary["release_stuck"]))
        if self.meta is not None:
            self.meta.sync_close_items(projected, host_health=host_health, now=now, report=report)
        return report
