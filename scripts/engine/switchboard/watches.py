"""The Manager on duty's watches (spec [ap:D0GOY0] §15; ruling [ap:1188XR]), a reader of Meta's events (spec
[ap:VXED27] §19). A watch rings only on a change of state.

What a caller learns:

- ``Watches(store, seats, meta).step(now, events, world=)``: the Switchboard's pass hands it the journal's events since
  its cursor. Meta's ``steer.arrived`` (every input, with its cause) and ``seat.ended`` (a turn end, with its phase)
  on a watched target, and ``conductor.seated`` on a watched program, are taken in journal order; a turn end is then
  decided once, when its time has come, against the facts Meta's views give (``meta.program(p).records``,
  ``meta.socket(s)``: R7), and rings the Manager on duty only when they changed, on a stall after Dan's or a Manager's
  word, or in doubt (§15.3). The watches never look at a session themselves and never write ``steer.arrived``.
- Mail: ``mail`` is injected (``Watches.mail``, default None). A ring is then one durable ``Mail.send`` notice to
  ``manager``, never ``oc_inbox_agent.ring``; the same pass retires a delivered watch whose session no longer holds its
  program, advances the durable ``sb_unsettled_episodes`` (600 s grace → +1800 s Conductor notice → +3600 s Manager
  escalation) and level-triggers scheduled waits (W4-B: one ``("sb","msg")`` transaction over ``prog_records`` and the
  mailbox, no card flock, fail-closed ``ProgNotMigrated``).

- The rows (``sb_watches``, owner ``manager``): ``register`` (every Conductor start, whether or not the inbox covers),
  ``close``, ``find``, ``live``, ``update``; a fork doorbell's claim on a row (``set_claim``, ``drop_claim``,
  ``lapse_claims``); a waiter's row (``open_row``, ``close_row``). ``on_duty(w)``: unit 1's rows (owner ``manager``,
  delivered), the only ones these watches ring, re-register, find or claim: a mirrored row is the doorbell rule's.
- ``cause(stamp)``: a send stamp → relay · ask · dan · manager · resume · notice · peer · unknown (Meta's rule).
- ``facts_changed(base, now)``: what changed between two facts snapshots (the ring table's diff); a finish is compared
  as ``finish`` names it, against the one the watch holds (``held``, kept with its facts), so it rings once; a halt by
  its open waits when each carries a typed identity (U04 [ap:06TT8A] §6.7: Program Core's ``rules.open_waits``; a
  quick program's question, a Docket decision), its question's raw text then never ringing on its own, else by its
  question as before, never by the card's time.
- One telling per logical halt (U04 §6.7): a new open wait is told once, under ``told:<id>:halt:<program>``, never when
  it carries a decision (the Docket's) or the card record's open stop episode already holds it; each Conductor stop is
  recorded through ``ProgramCards.stop`` (the card record's one writer), the watch's only write outside ``sb_*``.
- ``migrate_plan`` / ``migrate_apply``: the inbox's state-file watches into ``sb_watches`` (§19.1).

What it hides: the turn's cause (the most-ringing of the inputs since its last turn end), the handover grace (a
Conductor's turn end waits for a successor the registry binds, followed and never rung), the facts comparison, a stop
the world explains (a named restart rests, §20), which kind a turn end is (and so its event, ``EVENT_OF``) and the
journal's verdicts. Each event's class is the delivery table's (Seats' ``policy``, §17): ``log only`` is journalled and
never rung; anything else is rung with its class, as its own kind (the table never renames a turn end). The ring's delivery is the inbox's (``oc_inbox_agent.ring``: at once, an urgent item the keeper
sends on its next pass; batch, the role's queue), reached through the injectable world. It writes only ``sb_*`` and, through the injected
``Mail`` and the declared ``("sb","msg")`` outbox, the mailbox's wait wakes (and the journal through the store); it
reads Meta only through its questions.
"""
from __future__ import annotations

import json
import sqlite3
import time

from ..meta.rules import (CAUSES, HUMAN_POINTER, MANAGER_SENDERS, NOTICE_SENDERS, PEER_SENDERS,  # noqa: F401
                          RESUME_KINDS, backend_of, cause, open_waits, reanchor)   # Meta's rules (VXED27 §6; U04)
from anchor_ids import parse_handle
from ..seats.address import parse_address
from ..seats.policy import LOG_ONLY as LOG_ONLY_CLASS   # the delivery table's class: journalled, never rung
from ..store import ProgNotMigrated, Store
from . import death

SCHEMA_NAME = "sb.watches"
SCHEMA = (
    ("CREATE TABLE sb_watches(id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT NOT NULL, program TEXT, target TEXT, "
     "socket TEXT, owner TEXT NOT NULL, grp TEXT, opened_by TEXT, opened_at REAL NOT NULL, state TEXT NOT NULL, "
     "closed_at REAL, facts TEXT, mark TEXT, body TEXT NOT NULL)",
     "CREATE UNIQUE INDEX sb_watches_live ON sb_watches(key) WHERE state <> 'closed'",
     "CREATE INDEX sb_watches_state ON sb_watches(state, opened_at)"),
    # 2 · unit 2 (spec [ap:VXED27] §11): the standing rule a watch serves, and its mode (deliver · mirror: stage 1
    # records what the Switchboard would have done and wakes nobody); unit 1's rows stay owner manager, mode deliver
    ("ALTER TABLE sb_watches ADD COLUMN rule TEXT",
     "ALTER TABLE sb_watches ADD COLUMN mode TEXT NOT NULL DEFAULT 'deliver'",
     "CREATE INDEX sb_watches_owner ON sb_watches(owner, state)"),
    # 3 · P4: durable nudge-independent unsettled episodes (600 s quiet grace → one Conductor notice at +1800 s →
    # one Manager escalation at +3600 s, or +1800 s when no holder is live), owned by this same store.
    ("CREATE TABLE IF NOT EXISTS sb_unsettled_episodes("
     "program TEXT PRIMARY KEY, "
     "episode_quiet_since REAL NOT NULL, "
     "opened_at REAL NOT NULL, "
     "conductor_notice_id TEXT, "
     "conductor_notified_at REAL, "
     "manager_escalated_at REAL)",),
    # 4 · W6-Engine-Typed P6: typed owner/target columns + unique live partial index + backfill
    ("ALTER TABLE sb_watches ADD COLUMN owner_kind TEXT NULL "
     "CHECK(owner_kind IS NULL OR owner_kind IN ('manager','program','session'))",
     "ALTER TABLE sb_watches ADD COLUMN owner_ref TEXT NULL",
     "ALTER TABLE sb_watches ADD COLUMN target_kind TEXT NULL "
     "CHECK(target_kind IS NULL OR target_kind IN ('session','socket','series','program'))",
     "ALTER TABLE sb_watches ADD COLUMN target_ref TEXT NULL",
     "UPDATE sb_watches SET "
     "owner_kind = CASE "
     "WHEN lower(trim(owner)) = 'manager' THEN 'manager' "
     "WHEN lower(trim(owner)) LIKE 'program:%' OR lower(trim(owner)) LIKE 'conductor:%' THEN 'program' "
     "WHEN lower(trim(owner)) LIKE 'session:%' THEN 'session' "
     "ELSE NULL END, "
     "owner_ref = CASE "
     "WHEN lower(trim(owner)) = 'manager' THEN 'manager' "
     "WHEN lower(trim(owner)) LIKE 'program:%' THEN substr(trim(owner), 9) "
     "WHEN lower(trim(owner)) LIKE 'conductor:%' THEN substr(trim(owner), 11) "
     "WHEN lower(trim(owner)) LIKE 'session:%' THEN substr(trim(owner), 9) "
     "ELSE NULL END, "
     "target_kind = CASE "
     "WHEN target LIKE 'ses_%' OR target LIKE 'cc-%' OR target LIKE 'agy-%' OR lower(trim(target)) LIKE 'session:%' THEN 'session' "
     "WHEN lower(trim(target)) LIKE 'socket:%' OR target LIKE '[ap:%' THEN 'socket' "
     "WHEN lower(trim(target)) LIKE 'series:%' THEN 'series' "
     "WHEN lower(trim(target)) LIKE 'program:%' THEN 'program' "
     "ELSE NULL END, "
     "target_ref = CASE "
     "WHEN lower(trim(target)) LIKE 'session:%' THEN substr(trim(target), 9) "
     "WHEN lower(trim(target)) LIKE 'socket:%' THEN substr(trim(target), 8) "
     "WHEN lower(trim(target)) LIKE 'series:%' THEN substr(trim(target), 8) "
     "WHEN lower(trim(target)) LIKE 'program:%' THEN substr(trim(target), 9) "
     "WHEN target LIKE 'ses_%' OR target LIKE 'cc-%' OR target LIKE 'agy-%' OR target LIKE '[ap:%' THEN trim(target) "
     "ELSE NULL END "
     "WHERE owner_kind IS NULL AND target_kind IS NULL",
     "CREATE UNIQUE INDEX IF NOT EXISTS sb_watches_typed_live "
     "ON sb_watches(owner_kind, owner_ref, target_kind, target_ref, COALESCE(rule,'')) "
     "WHERE state <> 'closed' AND owner_kind IS NOT NULL AND target_kind IS NOT NULL"),
)
MANAGER = "manager"                  # the owner of unit 1's watches: the Manager on duty, resolved when one rings
LIVE = ("open", "rang")              # waiting for its target's next turn end · its last turn end rang (a stop is out)
_COLUMNS = ("program", "target", "socket", "owner", "grp", "opened_by", "opened_at", "state", "closed_at")
HANDOVER_GRACE = 30.0                # a Conductor's turn end is decided this long after Meta saw it (a successor bound)
KEEP_DAYS = 7                        # a watch quiet this long closes; a closed one leaves the store after as long
QUIET_GRACE = 600.0                  # a quiet program is an unsettled episode this long after its last admitted input
CONDUCTOR_IDLE_S = 1800.0            # with a live holder: one Conductor notice this long after the episode opened
MANAGER_ESCALATE_S = 3600.0          # with a live holder: the Manager escalates this long after the episode opened
TAKEN = ("steer.arrived", "seat.ended", "conductor.seated")   # Meta's events a Manager-on-duty watch reads (§19)

# §15.2: the wake cause, from the send stamp (oc_stamp.SEND_KEYS · KINDS · SENDER_KINDS), read on real stamps of both
# backends. A cause in LOG_ONLY never rings a turn end whose facts did not change; one in STALL rings it once when no
# background wait runs; ``unknown`` (no stamp, an unreadable one, one no row reads) takes the ringing branch.
LOG_ONLY = ("relay", "ask", "resume", "notice", "peer")
STALL = ("dan", "manager", "unknown")   # also the order a turn's cause is chosen in: the most-ringing, most specific
STEERS = ("dan", "manager")          # a steer: after one, a program that had already finished only rests (§17, S-D)
LIVE_WRITER = "native writer may still be active; do not start a replacement"   # an occupied agy- target's attention
SAID = {"relay": "the inbox's relay of the primary's answer", "ask": "a question (oc.sh ask)",
        "dan": "Dan's ruling", "manager": "a Manager's steer", "resume": "a launch or resume",
        "notice": "a notice", "peer": "a message from its program", "unknown": "an input of unknown cause"}

_TYPED = ("owner_kind", "owner_ref", "target_kind", "target_ref")   # P6's typed owner/target columns


# ---------------------------------------------------------------------------------------------- the rows

def _typed_watch_fields(owner, target) -> tuple[str | None, str | None, str | None, str | None]:
    """The typed ``(owner_kind, owner_ref, target_kind, target_ref)`` of one watch, from ``H19``'s one address
    parser: ``conductor:[ap:P]`` reads as the program's address and a bare session id as a session (``min_opencode_len=1``
    keeps a fixture's short ``ses_x`` a session). Anything that names no canonical address stores NULL, so a clock,
    job or short-cc fixture target never breaks registration."""
    def address(text):
        try:
            return parse_address(text, min_opencode_len=1)
        except (TypeError, ValueError):
            return None

    owner_kind = owner_ref = target_kind = target_ref = None
    text = str(owner or "").strip()
    if text.startswith("conductor:"):
        core = _core(text[len("conductor:"):].strip())
        text = f"program:[ap:{core}]" if core else text
    if text:
        parsed = address(text)
        if parsed is not None and parsed.kind.value in ("manager", "program", "session"):
            owner_kind, owner_ref = parsed.kind.value, parsed.value
        else:
            parsed = address(f"session:{text}")
            if parsed is not None:
                owner_kind, owner_ref = "session", parsed.value
    text = str(target or "").strip()
    if text:
        if text.lower().startswith("series:"):
            target_kind, target_ref = "series", text.partition(":")[2].strip()
        else:
            parsed = address(text)
            if parsed is not None and parsed.kind.value in ("session", "socket", "program"):
                target_kind, target_ref = parsed.kind.value, parsed.value
            else:
                parsed = address(f"session:{text}")
                if parsed is not None:
                    target_kind, target_ref = "session", parsed.value
                else:
                    try:
                        handle = parse_handle(text)
                    except (TypeError, ValueError):
                        handle = None
                    if handle is not None and handle.kind == "ap":
                        target_kind, target_ref = "socket", handle.canonical
    return owner_kind, owner_ref, target_kind, target_ref

def ensure(store: Store) -> None:
    store.schema(SCHEMA_NAME, SCHEMA)


def room_over(store: Store, *, meta=None, seats=None, clock=None):
    """One read-only ``Room`` (room.py) for the Switchboard's holder and program questions.

    The engine guard's §9 allowance for this package names no ``engine.room`` import, so the module is reached through
    this one lazy seam; only ``holds()``, ``programs()`` and ``program()`` are read, never a Room command.
    """
    import importlib
    module = importlib.import_module("engine.room")
    kwargs = {}
    if meta is not None:
        kwargs["meta"] = meta
    if seats is not None:
        kwargs["seats"] = seats
    if clock is not None:
        kwargs["clock"] = clock
    return module.Room.over(store, **kwargs)


def _load(text):
    return json.loads(text) if text else None


def view(row) -> dict:
    """One row in the shape the inbox's verbs and the fork doorbell read (its body's fields spread in); P6's typed
    owner/target columns ride beside ``mode`` and ``rule``."""
    body = _load(row["body"]) or {}
    extra = {k: row[k] for k in ("mode", "rule", *_TYPED) if k in row.keys()}
    return {**body, "id": row["id"], "key": row["key"], **{k: row[k] for k in _COLUMNS}, "group": row["grp"],
            "by": row["opened_by"], "added_at": row["opened_at"], "facts": _load(row["facts"]),
            "mark": _load(row["mark"]) or {}, "mode": extra.get("mode") or "deliver", "rule": extra.get("rule"),
            **{k: extra.get(k) for k in _TYPED}}


def on_duty(w: dict) -> bool:
    """Unit 1's Manager-on-duty watch: owner ``manager``, delivered. A mirrored row with the same owner (a Manager's
    own wait, §18; the watch verb's in stage 1) is the doorbell rule's to read, never rung or re-registered here."""
    return w.get("owner") == MANAGER and w.get("mode") != "mirror"


def live(store: Store) -> list[dict]:
    """The live watches (open or rang), oldest first."""
    ensure(store)
    return [view(r) for r in store.read("SELECT * FROM sb_watches WHERE state IN ('open','rang') ORDER BY opened_at, id")]


def find(store: Store, handle, *, live_only: bool = True) -> dict | None:
    """A Manager-on-duty watch by its key, its target session or its program (a root handle or core); the live one
    first. A mirrored row (a wait's own) is never found here: the inbox's verbs and claims are on-duty watches'."""
    ensure(store)
    h = str(handle or "").strip().strip("`'\"")
    if not h:
        return None
    core = _core(h)
    rows = [w for w in (view(r) for r in store.read("SELECT * FROM sb_watches ORDER BY (state = 'closed'), "
                                                    "opened_at DESC, id DESC")) if on_duty(w)]
    if live_only:
        rows = [w for w in rows if w["state"] in LIVE]
    return (next((w for w in rows if w["key"] == h), None) or next((w for w in rows if w["target"] == h), None)
            or next((w for w in rows if core and _core(w.get("program")) == core), None))


def _write(tx, watch: dict, **fields) -> dict:
    """Set columns and body fields of one row (by id) inside an open sb transaction → the updated view. P6's typed
    owner/target columns are recomputed from the row's own owner and target, never trusted from the merged view."""
    merged = {**watch, **fields}
    body = {k: v for k, v in merged.items() if k not in _COLUMNS + _TYPED + ("id", "key", "group", "by", "added_at",
                                                                              "facts", "mark", "grp", "opened_by")}
    owner_kind, owner_ref, target_kind, target_ref = _typed_watch_fields(merged.get("owner"), merged.get("target"))
    tx.execute("UPDATE sb_watches SET program=?, target=?, socket=?, owner=?, grp=?, opened_by=?, opened_at=?, state=?, "
               "closed_at=?, facts=?, mark=?, body=?, owner_kind=?, owner_ref=?, target_kind=?, target_ref=? WHERE id=?",
               (merged.get("program"), merged.get("target"), merged.get("socket"), merged.get("owner") or MANAGER,
                merged.get("group"), merged.get("by"), float(merged.get("opened_at") or merged.get("added_at") or 0),
                merged.get("state") or "open", merged.get("closed_at"), _dump(merged.get("facts")),
                _dump(merged.get("mark") or {}), _dump(body), owner_kind, owner_ref, target_kind, target_ref,
                merged["id"]))
    return view(tx.execute("SELECT * FROM sb_watches WHERE id=?", (merged["id"],)).fetchone())


def update(store: Store, watch_id: int, **fields) -> dict | None:
    """Set some of one watch's fields (columns or body) → the updated watch, or None when it is gone."""
    ensure(store)
    with store.write("sb") as tx:
        row = tx.execute("SELECT * FROM sb_watches WHERE id=?", (watch_id,)).fetchone()
        return _write(tx, view(row), **fields) if row else None


# @beacon[
#   id=engine-sb@register,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=Registers one watch (§15.1), owner the address manager, resolved when it rings: every Conductor start registers its program's watch whether or not the inbox covers. One live row per key (a Conductor's program, else the session): an open one on the same target is reused, a rang one opens again on the new run (its last facts kept, so the same Result never rings twice), a program's watch follows a new Conductor id; a mirrored row (a wait's own) is never reused. → (watch, already, reopened).,
# ]
def register(store: Store, *, key: str, target: str | None, program: str | None, socket: str | None = None,
             conductor: bool = False, by: str | None = None, owner: str = MANAGER,
             now: float | None = None) -> tuple[dict, bool, bool]:
    ensure(store)
    now = time.time() if now is None else now
    with store.write("sb") as tx:
        rows = [view(r) for r in tx.execute("SELECT * FROM sb_watches WHERE state IN ('open','rang') AND owner=? "
                                            "AND mode <> 'mirror'", (MANAGER,)).fetchall()]
        same = next((w for w in rows if w["key"] == key or (target and w["target"] == target)
                     or (conductor and w.get("conductor") and program and _core(w["program"]) == _core(program))), None)
        if same is not None:
            if same["state"] == "open" and (not target or same["target"] == target):
                return (_write(tx, same, socket=socket or same.get("socket")) if socket else same), True, False
            moved = bool(target and target != same["target"])
            mark = {} if moved else same.get("mark") or {}
            entry = _write(tx, same, target=target or same["target"], program=program or same["program"],
                           socket=socket or (None if moved else same.get("socket")),
                           conductor=conductor or bool(same.get("conductor")), by=by or same.get("by"), state="open",
                           mark=mark, reopened_at=now)
            return entry, False, True
        cursor = tx.execute("INSERT INTO sb_watches(key, program, target, socket, owner, opened_by, opened_at, state, "
                            "body, owner_kind, owner_ref, target_kind, target_ref) "
                            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (key, program, target, socket, owner, by, now, "open",
                             _dump({"conductor": bool(conductor), "rings": 0}),
                             *_typed_watch_fields(owner, target)))
        return view(tx.execute("SELECT * FROM sb_watches WHERE id=?", (cursor.lastrowid,)).fetchone()), False, False


# @beacon[
#   id=engine-sb@open_row,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=One watch of an owner other than the Manager on duty (spec VXED27 §10, §18): a waiter's row (oc_seat's waits open one, mode mirror, and close it when they return), the Switchboard's watch verb (rule doorbell: delivered in an opted-in program), or a commitment's own watch on its author (rule author_to_worker, never a doorbell); one live row per owner, target and rule, reused when it is already open. → the row.,
# ]
def open_row(store: Store, *, target: str, program: str | None, owner: str, mode: str = "mirror",
             group: str | None = None, by: str | None = None, rule: str | None = None,
             now: float | None = None) -> dict:
    if mode not in ("deliver", "mirror"):
        raise ValueError(f"a watch's mode is deliver or mirror, not {mode!r}")
    ensure(store)
    now = time.time() if now is None else now
    key = f"{owner}>{target}" + (f">{rule}" if rule and rule != "doorbell" else "")
    with store.write("sb") as tx:
        found = tx.execute("SELECT * FROM sb_watches WHERE key=? AND state <> 'closed'", (key,)).fetchone()
        if found is not None:
            return view(found)
        rid = tx.execute("INSERT INTO sb_watches(key, program, target, owner, grp, opened_by, opened_at, state, body, "
                         "mode, rule, owner_kind, owner_ref, target_kind, target_ref) "
                         "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (key, program, target, owner, group, by, now, "open", _dump({}), mode, rule,
                          *_typed_watch_fields(owner, target))).lastrowid
        return view(tx.execute("SELECT * FROM sb_watches WHERE id=?", (rid,)).fetchone())


def close_row(store: Store, watch_id: int, *, now: float | None = None) -> dict | None:
    """Close one row by id (a waiter returned); nothing looks at it any more."""
    return update(store, watch_id, state="closed", closed_at=time.time() if now is None else now)


def close(store: Store, handle, *, now: float | None = None) -> dict:
    """Closes one live watch (by key, target or program): nothing looks at it any more → the closed watch."""
    w = find(store, handle)
    if w is None:
        raise ValueError(f"no watch {handle} (`oc.sh inbox_agent watches` lists them)")
    return update(store, w["id"], state="closed", closed_at=time.time() if now is None else now)


def set_claim(store: Store, handle, claim: dict, *, program: str | None = None) -> tuple[dict | None, dict | None]:
    """A fork doorbell's claim on a live watch's next stop (a newer claim replaces an older one) → (watch, previous)."""
    ensure(store)
    with store.write("sb") as tx:
        rows = [w for w in (view(r) for r in tx.execute("SELECT * FROM sb_watches WHERE state IN ('open','rang')")
                                                      .fetchall()) if on_duty(w)]
        h, core = str(handle or "").strip(), _core(program)
        w = (next((w for w in rows if w["key"] == h or w["target"] == h), None)
             or next((w for w in rows if core and _core(w["program"]) == core), None))
        if w is None:
            return None, None
        previous = w.get("claim")
        body = {k: v for k, v in w.items() if k != "claim_lapsed"}
        return _write(tx, body, claim=claim), previous


def drop_claim(store: Store, key: str, pid: int) -> bool:
    """Drops this process's claim from the live watch ``key`` → whether it held one."""
    w = find(store, key)
    if w is None or (w.get("claim") or {}).get("pid") != pid:
        return False
    update(store, w["id"], claim=None)
    return True


def lapse_claims(store: Store, alive) -> list[str]:
    """Claims whose doorbell is gone (``alive(claim) is False``) become ``claim_lapsed`` → the watches' keys."""
    out = []
    for w in live(store):
        if w.get("claim") and alive(w["claim"]) is False:
            update(store, w["id"], claim=None, claim_lapsed=w["claim"])
            out.append(w["key"])
    return out


# ---------------------------------------------------------------------------------------------- the facts

def snapshot(facts: dict) -> dict:
    """The facts a ring is decided on (§15.3): the socket's newest heading, the Result handle, a HALT, a PARTIAL, a
    question, the card's state and Owed (each typed row's ``owed_id``, the prog_owed key its one writer stores, sorted)
    (and whether any of them could not be read); and (U04 §6.7) the program's open waits: ``waits`` the ids with a typed
    identity (None: its coverage is not ok, or one has none) and ``open`` every open id (what a stop records), each
    sorted or None."""
    card = facts.get("card") or {}
    return {"kind": facts.get("kind"), "state": facts.get("state"), "result": facts.get("result"),
            "landed": facts.get("landed"), "heading": facts.get("heading"), "question": facts.get("question"),
            "card_state": card.get("state"), "card_at": card.get("at"),
            "owed": sorted(item["owed_id"] for item in card.get("owed") or []),
            "unreadable": bool(facts.get("why")), "waits": _ids(facts.get("waits")), "open": _ids(facts.get("open"))}


def _ids(found) -> list | None:
    return None if found is None else sorted(found)


def _rekeyed(s: dict | None, anchor: int) -> dict | None:
    """A snapshot with its legacy keys moved to one episode anchor (``rules.reanchor``; decision ids as issued), so
    two readings compare one logical wait as one id across a stop's next-to-anchor move (§6.7, B31ZYM 1)."""
    if not s:
        return s
    return {**s, **{k: sorted({reanchor(i, anchor) for i in s[k]}) for k in ("waits", "open") if s.get(k) is not None}}


def _halted(s: dict) -> bool:
    return s.get("state") == "halted" or s.get("card_state") == "halted"


def _question(s: dict | None) -> str | None:
    """A facts snapshot's open question, its identity (the text; None when it names none)."""
    return (s or {}).get("question") or None


def _identity(s: dict | None) -> tuple | None:
    """A snapshot's halt identity (U04 §6.7): its open waits when each carries a typed identity, else its question;
    None when it names neither."""
    if s and s.get("waits") is not None:
        return ("waits", frozenset(s["waits"]))
    return ("question", _question(s)) if _question(s) else None


def _by_waits(base: dict | None, now: dict) -> bool:
    """Identity mode: both readings carry typed open waits (else the fallback: today's question rule)."""
    return (_identity(base) or ("",))[0] == "waits" == (_identity(now) or ("",))[0]


def _same_stop(base: dict | None, now: dict) -> bool:
    """``now`` stopped on the same matter the watch's facts ``base`` hold, one rule over two identity sources (U04
    §6.7; it replaces ``_same_question``). Identity mode: ``now`` waits on open waits, all already in ``base``'s (a
    removal is the same stop). Fallback: halted on the same non-empty question ([ap:0WO8YD]), which rang when it was
    new, whether only the card's time moved or the program ran in between; a stop that names no question has no
    identity to match and is never one."""
    if not base or base.get("migrated"):
        return False
    if _by_waits(base, now):
        return bool(now["waits"]) and set(now["waits"]) <= set(base["waits"])
    return bool(_halted(now) and _question(now) and _question(now) == _question(base))


def _finished(s: dict) -> bool:
    return (s.get("kind") == "quick" and s.get("state") == "done" and s.get("landed") in ("Result", None)) \
        or s.get("card_state") == "done" or (s.get("kind") is None and s.get("landed") == "Result")


def derived(s: dict) -> str | None:
    """What a facts snapshot shows: halt · partial · finished · None."""
    return "halt" if _halted(s) else "partial" if s.get("landed") == "PARTIAL" else "finished" if _finished(s) else None


# @beacon[
#   id=engine-sb@watches.finish,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=A finish rings once ([ap:3TFNU7]): the finish a facts snapshot shows, as its identity (None: it shows none): the Result's handle, the card's Result part (its state and when it was written) and the Result socket's landing marker, None when the reading did not see a landing (Meta indexes a program's older sockets from its root's listing without reading their notes). Two readings are one finish when handle and card part agree and their markers do not both show and differ (a second landing on one socket moves its marker; a reading that saw no landing moves nothing). The watch holds the finish it said (held): a new one replaces it, the same one keeps the marker either reading saw, and a reading that shows none never unsays it.,
# ]
def finish(s: dict | None) -> dict | None:
    """The finish ``s`` shows: {result, card: [state, at], marker}, or None."""
    if not s or not _finished(s):
        return None
    return {"result": s.get("result"), "card": [s.get("card_state"), s.get("card_at")], "marker": s.get("heading")}


def _said(base: dict | None) -> dict | None:
    """The finish a watch holds: the one its facts keep, else (facts kept before they held one) the one they showed."""
    return (base["finish"] if "finish" in base else finish(base)) if base else None


def _same(said: dict, seen: dict) -> bool:
    return ((said.get("result"), said.get("card")) == (seen.get("result"), seen.get("card"))
            and not (said.get("marker") and seen.get("marker") and said["marker"] != seen["marker"]))


def held(base: dict | None, now: dict) -> dict | None:
    """The finish a watch holds once it decided on ``now`` (see ``finish``)."""
    seen, said = finish(now), _said(base)
    if seen is None or said is None:
        return seen or said
    return {**seen, "marker": said.get("marker") or seen.get("marker")} if _same(said, seen) else seen


# @beacon[
#   id=engine-sb@facts_changed,
#   slice_labels=opc-engine,opc-desk-delivery,
#   kind=ast,
#   comment=What changed between the facts a watch last held and now (§15.3; renamed from changes, spec VXED27 §19, so the engine has one changes, Meta's question): halt (U04 06TT8A §6.7: in identity mode, both readings carrying typed open waits, a new open wait joining, never a removal or a reorder; else today's rule: a first HALT, a changed question, or a HALT naming no question after a stop that was not one; never the card's time), partial, result (a finish the watch does not hold: a new Result handle, a new card Result part, or a second landing that moved the socket's marker line; the same finish read again, however its socket's landing reads now, is no news: finish), question (a question not held before; in identity mode a halted reading's question is its open wait, Program Core's canonical key, so it is told only as a halt and its raw text, a whitespace rewrite included, never rings: S3ICPQ A2), owed (an Owed row, by its owed_id, not there before; an Owed that only shrank, as a relay's answer leaves it, is no news; on a stop on the same open waits or question, _same_stop, rows only reworded or removed restate it and are no news, while a net-new row, more rows than before, still rings, [ap:SXD4S0]), unreadable (doubt rings). A watch migrated from the bell holds only its old ring's kind: the same state now is no change.,
# ]
def facts_changed(base: dict | None, now: dict) -> list[str]:
    """→ the changes that ring, in order (empty: nothing the facts hold changed)."""
    if now.get("unreadable"):
        return ["unreadable"]
    if base and base.get("migrated"):
        if derived(now) == base.get("kind") or (derived(now) is None and base.get("kind") in ("stuck", "stopped")):
            return []
        base = None
    found = []
    if base is None:
        if _halted(now) or now.get("waits"):
            found.append("halt")
    elif _by_waits(base, now):   # identity mode: a new open wait joined (a removal or a reorder never rings)
        if set(now["waits"]) - set(base["waits"]):
            found.append("halt")
    elif _halted(now) and (_question(now) != _question(base)
                           or not (_halted(base) or _question(now))):   # a silent halt after a stop that was not one
        found.append("halt")
    if now.get("landed") == "PARTIAL" and (base is None or (now["landed"], now["heading"], now["result"])
                                           != (base.get("landed"), base.get("heading"), base.get("result"))):
        found.append("partial")
    seen, said = finish(now), _said(base)
    if seen is not None and (said is None or not _same(said, seen)):
        found.append("result")
    if now.get("question") and "halt" not in found and not (_by_waits(base, now) and _halted(now)) and (
            base is None or now["question"] != base.get("question")):
        found.append("question")   # in identity mode a halted reading's question is its open wait: told as a halt (A2)
    owed, before = now.get("owed") or [], (base or {}).get("owed") or []
    if set(owed) - set(before) and (not _same_stop(base, now) or len(owed) > len(before)):
        found.append("owed")   # on a stop on the same open waits (or question), only a net-new row ([ap:SXD4S0])
    return found


# A turn end's kind (what the ring says) and its event (what the delivery table classes), one row each: a kind is said
# as itself whatever the table does with it, so "stopped without a next step" is the classifier's own `stalled` alone.
EVENT_OF = {"halt": "seat.halted", "partial": "seat.halted", "question": "seat.halted", "result": "socket.landed",
            "owed": "socket.landed", "gone": "seat.gone", "failed": "seat.failed", "unreadable": "seat.stalled",
            "attention": "seat.stalled", "stalled": "seat.stalled", "rested": "seat.rested", "waiting": "seat.waiting"}


# ---------------------------------------------------------------------------------------------- the step

# @beacon[
#   id=engine-sb@Watches,
#   slice_labels=opc-engine,opc-desk-delivery,
#   kind=ast,
#   comment=The Manager on duty's watches, a reader of Meta's events (spec VXED27 §19): step(now, events) takes the journal's steer.arrived (each input's cause, a rang watch opened again) and seat.ended (a turn end held as pending) on a watched target and conductor.seated on a watched program (its Conductor now followed, never rung), then decides each pending turn end once: after the handover grace for a Conductor, never while Meta reads the target UNKNOWN, as one event from the facts Meta's views give (records and socket marks, R7; U04 06TT8A §6.7 adds the program's open waits, its stop and its Seal): changed facts (a finish only when it is one the watch does not hold), an error stop, attention or doubt, a stall after Dan's or a Manager's word unless the program stopped again on the same open waits or question that already rang; one telling per logical halt with its told:id:halt:program once key and the ProgramCards.stop record; the delivery table classes each event (log only is journalled and never rung; anything else rings, said as its own kind), and a ring is enqueued on the injected Mail as one durable Manager notice when the caller injected no native ring owner (never oc_inbox_agent.ring then). Each pass also canonicalizes conductor: owners, retires a delivered session watch whose session no longer holds its program through Room.holds (never a session wake), advances the durable sb_unsettled_episodes (600 s quiet grace opens it; with a live holder one Conductor notice at +1800 s and one Manager escalation at +3600 s, with no holder the Manager escalation at +1800 s; each enqueue and its row update in ONE literal (sb,msg) transaction; a positive non-nudge settlement closes the row, a nudge-only cosmetic update never resets episode_quiet_since or opened_at, and a Conductor's own nudge-only live turn — its notice as the latest admitted input, read from the records or the mailbox — never settles it), and level-triggers scheduled waits every 5 s through _reconcile_waits: ONE ("sb","msg") transaction over prog_records and the mailbox, its cutover gate first, with no card flock, no program_cards import and a cleared wait never resurrected; a pre-cutover mailbox makes none of these writes. An unread listing or hold never guesses and never wakes a retired session.,

# ]
class Watches:
    """The Manager on duty's watches on one store, read from ``meta`` (its views and the journal's events). ``world``
    (tests) replaces what the watches reach outside the store: ``classify(event, watch) → the delivery table's
    Verdict`` (default: Seats' policy on this store), ``ring(watch, ring, now=) → {n, to, summary}``, ``settle(now=)
    → {settled, returned, lapsed}`` (the fork doorbells' claims on these rows, oc_inbox_agent.settle_claims) and
    ``restarts()`` (the restarts the world records, ``death.restarts``)."""

    def __init__(self, store: Store, seats=None, meta=None):
        self.store = store
        self.seats = seats
        self.meta = meta
        self.mail = None               # injected by Switchboard.mail (Guard 2: never imported here); None = no ring
        self._failed: list[str] = []   # a stop transition's failed write (U04 §6.7): named in the pass's errors

    def step(self, now: float | None = None, events=(), *, world: dict | None = None) -> dict:
        """This pass's journal events taken in order, then each pending turn end whose time has come decided, the
        retired-Conductor owners reconciled, the durable unsettled episodes advanced and the scheduled waits
        level-triggered → {"did": [...], "errors": [...]}; one watch's failure never stops another's."""

        now = time.time() if now is None else now
        provided = dict(world or {})
        world = {**_WORLD, "classify": self._delivery, **provided}
        if self.mail is not None and "ring" not in provided:
            world["ring"] = self._mail_ring       # one durable notice, never the native inbox's own writer
        report: dict = {"did": [], "errors": []}
        taken = [e for e in events if e.get("kind") in TAKEN]
        self._reconcile_owners(now)               # a retired Conductor's watch never wakes its own session
        for w in live(self.store):
            if not on_duty(w):
                continue
            try:
                said = self._one(w, taken, now, world)
            except Exception as error:  # noqa: BLE001 — what it holds stays pending: decided again next pass
                report["errors"].append(f"{w['key']}: {type(error).__name__}: {' '.join(str(error).split())[:240]}")
                continue
            if said:
                report["did"].append(said)
        try:   # the fork doorbells' claims on these rows: lapsed, delivered or returned to the batch (oc_inbox_agent)
            moved = world["settle"](now=now) or {}
        except Exception as error:  # noqa: BLE001 — nothing settled or returned on an error; the next pass retries
            report["errors"].append(f"claims: {type(error).__name__}: {' '.join(str(error).split())[:240]}")
            moved = {}
        for what in ("settled", "returned", "lapsed"):
            if moved.get(what):
                report["did"].append(f"claimed stops {what}: " + ", ".join(f"📥{n}" for n in moved[what]))
        self._episodes(now, report)               # durable, nudge-independent (P4): close or escalate
        self._reconcile_waits(now, report)        # 5 s level-triggered scheduled-wait reconciliation (flock first)

        report["errors"] += self._failed
        self._failed = []
        return report

    def _reconcile_owners(self, now: float) -> None:
        """Canonicalize a stored ``conductor:`` owner and retire a delivered watch whose session no longer holds its
        program: a retired Conductor is addressed as its program, never woken as its own session. A mirrored waiter's
        row is its waiter's own and is left alone."""
        for w in live(self.store):
            if w.get("mode") == "mirror":
                continue
            owner = str(w.get("owner") or "")
            if owner.startswith("conductor:"):
                core = _core(owner.split(":", 1)[1])
                if core:
                    update(self.store, w["id"], owner=f"program:[ap:{core}]")
                continue
            if not owner.startswith("session:"):
                continue
            sid = owner[len("session:"):]
            prog = w.get("program")
            if not prog:
                try:
                    prog = getattr(self.meta.session(sid), "program", None)
                except Exception:  # noqa: BLE001 — no program known: an ordinary wait is left as it is
                    prog = None
            if not prog:
                continue
            try:
                res = room_over(self.store, meta=self.meta, seats=self.seats).holds(
                    f"program:{prog}", session=sid, index_only=True)
                ok = (res.get("data") or {}).get("ok")
            except Exception:  # noqa: BLE001 — unread authority: never wake a session that may be retired
                ok = None
            if ok is True:
                update(self.store, w["id"], owner=f"program:{prog}")
            elif ok is False:
                close_row(self.store, w["id"], now=now)
            else:
                update(self.store, w["id"], owner=f"program:{prog}")

    def _mail_ring(self, watch: dict, ring: dict, *, now: float) -> dict:
        """The Manager-on-duty ring through the injected Mail: one durable notice, never a native inbox write."""
        mail = self.mail
        if mail is None:
            return _ring(watch, ring, now=now)
        mail.require_live()
        event = ring.get("event") or ring.get("kind") or "ring"
        key = f"sb:watch:{watch['id']}:{event}:{int(now)}"
        said, reasons = ring.get("said") or "", [str(r) for r in (ring.get("reasons") or [])]
        body = (f"{watch.get('program') or watch.get('target')}: {ring.get('kind') or event} ({event})"
                + (f": {said}" if said else "") + (f"; {'; '.join(reasons)}" if reasons else ""))
        row = mail.send(key=key, kind="notice", when="now", sender="engine", recipient="manager",
                        program=_ap(watch.get("program")), body=body, authority="system",
                        sender_actor="engine", sender_class="system", author_kind="system_notice",
                        wake_landed=False)
        return {"n": row["id"], "to": "manager", "summary": body}

    def _episode_source(self) -> list[dict]:
        """The running-program rows the episode pass reads, through the read-only Room seam.

        ``Room.programs()`` is the listing (status, holder, quiet_since); a row without ``records`` is completed from
        ``Room.program()``'s detail, which is where the card, waits, work facts and last admitted input live. An
        unread listing is no episodes, never a guess."""
        if self.meta is None:
            return []
        try:
            res = room_over(self.store, meta=self.meta, seats=self.seats).programs()
            items = list(res.get("items") or [])
        except Exception:  # noqa: BLE001 — an unread listing opens no episode
            return []
        out, room = [], None
        for row in items:
            if not isinstance(row, dict):
                continue
            if not ("records" in row and "work_facts" in row):
                try:
                    room = room or room_over(self.store, meta=self.meta, seats=self.seats)
                    detail = room.program(row.get("program") or "").get("data") or {}
                    if isinstance(detail, dict):
                        row = {**row, **detail}
                except Exception:  # noqa: BLE001 — the listing row stands as it is
                    pass
            out.append(row)
        return out

    def _episodes(self, now: float, report: dict) -> None:
        """The durable unsettled episodes (P4): a program quiet past its grace opens one row; a live holder gets ONE
        Conductor notice at +1800 s and the Manager escalates at +3600 s, an absent holder's Manager escalates at
        +1800 s; each enqueue and its episode UPDATE share ONE literal ("sb","msg") transaction, so a failure rolls
        back both, and a pre-cutover mailbox escalates nothing. A positive non-nudge settlement deletes the row; a
        nudge-only cosmetic update never moves ``episode_quiet_since`` or ``opened_at``, and a Conductor's own
        nudge-only live turn (its notice as the latest admitted input, from the program's records or the mailbox)
        never counts as settlement."""
        for p in self._episode_source():
            prog = p.get("program")
            if not prog or p.get("status") != "running":
                continue
            try:
                rows = self.store.read("SELECT * FROM sb_unsettled_episodes WHERE program=?", (prog,))
                ep = dict(rows[0]) if rows else None
                records = p.get("records") or {}
                card = records.get("card") or {}
                waits = (records.get("waits") or {}).get("items") or []
                last_in = p.get("last_admitted_input_id") or records.get("last_admitted_input_id")
                if last_in is None and ep is not None and ep.get("conductor_notice_id") is not None:
                    try:
                        if self.store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name='msg_messages'"):
                            mrows = self.store.read(
                                "SELECT id FROM msg_messages WHERE program=? AND state='delivered' "
                                "AND delivered_at IS NOT NULL ORDER BY delivered_at DESC, id DESC LIMIT 1",
                                (prog,),
                            )
                            if mrows:
                                last_in = f"M-{mrows[0]['id']}"
                    except Exception:  # noqa: BLE001 — unreadable mail table never falsifies settlement
                        pass
                holder = p.get("holder") or {}
                holder_sid = holder.get("session")
                active_sessions = list(p.get("active_sessions") or [])
                non_conductor_active = any(s and s != holder_sid for s in active_sessions)
                is_nudge_only = (
                    ep is not None
                    and ep.get("conductor_notice_id") is not None
                    and last_in == ep["conductor_notice_id"]
                )
                conductor_turn_active = bool(p.get("turn_live") or active_sessions)
                settled = (
                    bool((p.get("lifecycle") or {}).get("sealed"))
                    or bool(p.get("paused") or (p.get("pause") or {}).get("in_force"))
                    or card.get("state") in ("done", "halted")
                    or bool(card.get("owed"))
                    or bool(p.get("scheduled_wait") and p["scheduled_wait"].get("ended") is None)
                    or any(isinstance(i, dict) and i.get("wait_kind") == "scheduled_event" and i.get("ended") is None
                           for i in waits)
                    or bool(p.get("open_legs"))
                    or non_conductor_active
                    or (conductor_turn_active and not is_nudge_only)
                    or (ep is not None and (p.get("work_facts") or {}).get("latest_at") is not None
                        and float(p["work_facts"]["latest_at"]) > float(ep["opened_at"]))
                )
                if ep is not None and ep.get("conductor_notice_id") is not None and not settled:
                    if last_in is not None and last_in != ep["conductor_notice_id"]:
                        settled = True
                if settled:
                    if ep is not None:
                        with self.store.write("sb") as tx:
                            tx.execute("DELETE FROM sb_unsettled_episodes WHERE program=?", (prog,))
                    continue
                if ep is None:
                    qs = p.get("quiet_since")
                    if qs is not None and (now - float(qs)) >= QUIET_GRACE:
                        with self.store.write("sb") as tx:
                            tx.execute("INSERT OR IGNORE INTO sb_unsettled_episodes(program, episode_quiet_since, "
                                       "opened_at) VALUES (?,?,?)", (prog, float(qs), float(now)))
                        rows = self.store.read("SELECT * FROM sb_unsettled_episodes WHERE program=?", (prog,))
                        ep = dict(rows[0]) if rows else None
                if ep is None or self.mail is None:
                    continue
                self._escalate_episode(p, ep, now)
            except Exception as error:  # noqa: BLE001 — one program's episode never stops another
                report["errors"].append(f"episode {prog}: {type(error).__name__}: {' '.join(str(error).split())[:200]}")

    def _escalate_episode(self, p: dict, ep: dict, now: float) -> None:
        """One episode's next durable step, enqueued with its row update in ONE ("sb","msg") transaction.
        A pre-cutover mailbox writes nothing: the durable step waits for the cutover."""
        try:
            self.mail.require_live()
        except Exception as err:
            if type(err).__name__ == "MailNotLive":
                return
            raise
        prog = p["program"]
        ep_quiet = float(ep["episode_quiet_since"])
        elapsed = now - ep_quiet
        holder = p.get("holder") or {}
        has_holder = bool(holder.get("session") and holder.get("state") == "open"
                          and holder.get("status") != "UNHELD")
        if not has_holder:
            if elapsed >= CONDUCTOR_IDLE_S and ep.get("manager_escalated_at") is None:
                with self.store.write(("sb", "msg")) as tx:
                    self.mail.send(key=f"unsettled-idle-escalate:{prog}:{int(ep_quiet)}", kind="notice", when="now",
                                   sender="engine", recipient="manager", program=prog,
                                   body=f"Program {prog} has been quiet and unsettled with no live holder since "
                                        f"{int(ep_quiet)}.", authority="system", sender_actor="engine",
                                   sender_class="system", author_kind="system_notice", wake_landed=False, tx=tx)
                    tx.execute("UPDATE sb_unsettled_episodes SET manager_escalated_at=? WHERE program=?",
                               (float(now), prog))
            return
        if elapsed >= CONDUCTOR_IDLE_S and ep.get("conductor_notified_at") is None:
            with self.store.write(("sb", "msg")) as tx:
                row = self.mail.send(key=f"unsettled-idle:{prog}:{int(ep_quiet)}", kind="notice", when="now",
                                     sender="engine", recipient=f"program:{prog}", program=prog,
                                     body=f"Program {prog} has been quiet and unsettled since {int(ep_quiet)}; settle "
                                          f"(done/halted/Owed/scheduled wait) or resume active work.",
                                     authority="system", sender_actor="engine", sender_class="system",
                                     author_kind="system_notice", wake_landed=False, tx=tx)
                tx.execute("UPDATE sb_unsettled_episodes SET conductor_notice_id=?, conductor_notified_at=? "
                           "WHERE program=?", (f"M-{row['id']}", float(now), prog))
        elif elapsed >= MANAGER_ESCALATE_S and ep.get("manager_escalated_at") is None:
            with self.store.write(("sb", "msg")) as tx:
                self.mail.send(key=f"unsettled-idle-escalate:{prog}:{int(ep_quiet)}", kind="notice", when="now",
                               sender="engine", recipient="manager", program=prog,
                               body=f"Program {prog} remains quiet and unsettled past +3600s since {int(ep_quiet)} "
                                    f"after Conductor notice {ep['conductor_notice_id']}.",
                               authority="system", sender_actor="engine", sender_class="system",
                               author_kind="system_notice", wake_landed=False, tx=tx)
                tx.execute("UPDATE sb_unsettled_episodes SET manager_escalated_at=? WHERE program=?",
                           (float(now), prog))

    def _wait_candidates(self) -> list[str]:
        """Programs the scheduled-wait reconciliation must read: pending wait wakes plus local cards with an active
        scheduled-event wait."""
        out: list[str] = []
        try:
            if self.store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name='msg_messages'"):
                rows = self.store.read("SELECT DISTINCT program FROM msg_messages WHERE kind='wake' "
                                       "AND state='pending' AND about LIKE 'wait:%' AND program IS NOT NULL")
                out += [r["program"] for r in rows if r["program"]]
        except Exception:  # noqa: BLE001 — no mailbox, no wake candidates
            pass
        try:
            from program_cards import ProgramCards
            for core, card in ProgramCards().all().items():
                active = [w for w in (card.get("waits") or []) if isinstance(w, dict)
                          and w.get("wait_kind") == "scheduled_event" and w.get("ended") is None]
                root = card.get("root") or f"[ap:{core}]"
                if active and root not in out:
                    out.append(root)
        except Exception:  # noqa: BLE001 — unread cards name no local candidate
            pass
        return out

    # @beacon[
    #   id=engine-sb@Watches._reconcile_waits,
    #   slice_labels=opc-engine,opc-desk-delivery,
    #   kind=ast,
    #   comment=Level-trigger the scheduled waits in ONE literal ("sb","msg") transaction, with the cutover gate read FIRST: before prog_meta['records_migrated_at'] it raises ProgNotMigrated (recorded in the pass's errors) with zero withdraws, zero wake sends and zero writes. Then every open scheduled_event wait is read straight from prog_records, each pending wait:% wake whose wait is gone is withdrawn through the injected Mail, and every active wait without a wake gets its prog-wait:{program}:{wait_id} wake — all with tx=tx, no card flock and no program_cards import.,
    # ]
    def _reconcile_waits(self, now: float, report: dict) -> None:
        """One transaction reconciles the scheduled waits against the mailbox: a wait the program record no longer holds
        loses its pending wake, and an active wait with no wake gets one. The cutover gate is read first, so an
        unmigrated store fails closed (``ProgNotMigrated`` in ``report["errors"]``) with zero side effects."""
        if self.mail is None:
            return
        try:
            with self.store.write(("sb", "msg")) as tx:
                try:
                    migrated = tx.execute("SELECT value FROM prog_meta WHERE key = 'records_migrated_at'").fetchone()
                except sqlite3.OperationalError:   # the program records are not admitted yet: never migrated
                    migrated = None
                if migrated is None:
                    raise ProgNotMigrated("prog_records migration pending")
                try:
                    float(migrated["value"])
                except (TypeError, ValueError):
                    raise ProgNotMigrated("prog_records migration pending") from None
                if not tx.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='msg_messages'").fetchone():
                    return
                active = {}
                for row in tx.execute("SELECT program, id, due_at, body FROM prog_records WHERE kind = 'wait' "
                                      "AND subkind = 'scheduled_event' AND ended_at IS NULL").fetchall():
                    active[(row["program"], row["id"])] = row
                for row in tx.execute("SELECT id, program, about FROM msg_messages WHERE kind = 'wake' "
                                      "AND state = 'pending' AND about LIKE 'wait:%'").fetchall():
                    about = str(row["about"] or "")
                    if about.startswith("wait:") and (row["program"], about[len("wait:"):]) not in active:
                        self.mail.withdraw(int(row["id"]), by="engine", why="wait_cleared", auto=True, tx=tx)
                # Any wake already on record for a wait is kept: a withdrawn wake is never resurrected.
                present = {(row["program"], str(row["about"] or "")) for row in tx.execute(
                    "SELECT program, about FROM msg_messages WHERE kind = 'wake' AND about LIKE 'wait:%'")}
                for (program, wait_id), row in active.items():
                    if (program, f"wait:{wait_id}") in present:
                        continue
                    body = json.loads(row["body"]) if row["body"] else {}
                    self.mail.send(key=body.get("wake_key") or f"prog-wait:{program}:{wait_id}", kind="wake",
                                   when="now", not_before=float(row["due_at"]), sender="engine",
                                   recipient=f"program:{program}", program=program, about=f"wait:{wait_id}",
                                   body=body.get("reason") or f"Scheduled wait {wait_id} is due.",
                                   authority="system", sender_actor="engine", sender_class="system",
                                   author_kind="system_notice", wake_landed=False, tx=tx)
        except ProgNotMigrated as error:
            report["errors"].append(f"scheduled wait: ProgNotMigrated: {error}")
        except Exception as error:  # noqa: BLE001 — one pass's wait reconciliation never stops the watches
            report["errors"].append(f"scheduled wait: {type(error).__name__}: {' '.join(str(error).split())[:200]}")


    def housekeeping(self, now: float | None = None) -> str:
        """Watches quiet for KEEP_DAYS close; closed ones older than that leave the store."""
        now = time.time() if now is None else now
        old = now - KEEP_DAYS * 86400
        closed = 0
        for w in live(self.store):
            if w.get("mode") == "mirror":
                last = float(w.get("opened_at") or 0)   # a waiter's row its waiter never closed (a killed wait)
                if last < now - 86400:
                    update(self.store, w["id"], state="closed", closed_at=now)
                    closed += 1
                continue
            last = max(float(w.get("opened_at") or 0), float(w.get("rang_at") or 0),
                       float((w.get("mark") or {}).get("at") or 0))
            if last < old:
                update(self.store, w["id"], state="closed", closed_at=now)
                closed += 1
        with self.store.write("sb") as tx:
            gone = tx.execute("DELETE FROM sb_watches WHERE state='closed' AND closed_at < ?", (old,)).rowcount
        return f"watches: {closed} quiet closed, {gone} closed pruned" if closed or gone else ""

    # ------------------------------------------------------------------ one watch

    def _one(self, w: dict, events: list[dict], now: float, world: dict) -> str | None:
        said = []
        if not w.get("target") and w.get("program"):   # a program watch with no Conductor yet: Meta's answer now
            found = self._conductor(w["program"])
            if found:
                w = update(self.store, w["id"], target=found, mark={})
                said.append(f"{w['program']}: its Conductor is {found}")
        for e in events:
            if w.get("state") not in LIVE:
                break
            w, line = self._take(w, e, now)
            if line:
                said.append(line)
        if w.get("state") in LIVE and (w.get("mark") or {}).get("pending"):
            said.append(self._decide(w, now, world))
        return "; ".join(s for s in said if s) or None

    def _take(self, w: dict, e: dict, now: float) -> tuple[dict, str | None]:
        """One journal event, if it concerns this watch: an input (its cause kept since the last turn end; a rang watch
        opens again), a turn end (pending until decided; a newer one replaces it, and loses nothing, because the
        decision reads the facts as they are then against those this watch last decided on), a Conductor seated
        (followed, never rung)."""
        kind, mark = e["kind"], dict(w.get("mark") or {})
        if kind == "conductor.seated":
            if not (w.get("conductor") and w.get("program") and _core(e.get("program")) == _core(w["program"])):
                return w, None
            successor = self._conductor(w["program"]) or e.get("session")
            if not successor or successor == w.get("target"):
                return w, None
            return self._follow(w, successor, now), f"{w['program']}: followed its Conductor {w.get('target')} → " \
                                                    f"{successor}"
        if not w.get("target") or e.get("session") != w["target"] or e["id"] <= int(mark.get("seen") or 0):
            return w, None
        mark["seen"] = e["id"]
        if kind == "steer.arrived":
            why = e.get("cause") or "unknown"
            mark.update(input=e.get("input"), cause=why, at=e.get("at"), causes=[*(mark.get("causes") or []), why])
            mark.pop("hang_rang", None)
            return update(self.store, w["id"], mark=mark, **({"state": "open"} if w["state"] == "rang" else {})), None
        mark["pending"] = {"event": e["id"], "phase": e.get("phase"), "at": float(e.get("at") or now),
                           "reasons": list(e.get("reasons") or []),
                           **({"native": e["native"]} if isinstance(e.get("native"), dict) else {})}
        mark.pop("hang_rang", None)
        return update(self.store, w["id"], mark=mark), None

    def _decide(self, w: dict, now: float, world: dict) -> str | None:
        """The pending turn end, once its time has come: a Conductor's after the handover grace (a successor Meta
        names is followed); never while Meta reads the target UNKNOWN (nothing is decided from doubt)."""
        mark = dict(w.get("mark") or {})
        pending = mark["pending"]
        turn = _turn(pending.get("phase"))
        if turn is None:
            mark.pop("pending")
            update(self.store, w["id"], mark=mark)
            return None
        if self._unknown(w["target"]):
            return None
        if w.get("conductor") and w.get("program") and turn in ("ended", "gone"):
            if now - float(pending["at"]) < HANDOVER_GRACE:
                return None
            successor = self._conductor(w["program"])
            if successor and successor != w["target"]:
                self._follow(w, successor, now)
                return f"{w['program']}: followed its Conductor {w['target']} → {successor}"
        return self._classify(w, mark, turn, now, world)

    def _follow(self, w: dict, successor: str, now: float) -> dict:
        handovers = list(w.get("handovers") or []) + [[w.get("target"), successor, now]]
        return update(self.store, w["id"], target=successor, mark={}, handovers=handovers, state="open")

    def _conductor(self, program: str) -> str | None:
        """The program's Conductor now, as Meta answers it (its newest live registry row), or None."""
        try:
            return (self.meta.program(program).conductor or {}).get("session")
        except Exception:  # noqa: BLE001 — unread: no successor is followed and no Conductor is named
            return None

    def _unknown(self, target: str) -> bool:
        """Meta reads the target UNKNOWN now (its backend silent, or its turn end's phase unread)."""
        try:
            return self.meta.session(target).state.value == "UNKNOWN"
        except Exception:  # noqa: BLE001 — Meta cannot say more than the event it recorded: decide on that
            return False

    def _cause(self, w: dict, mark: dict, pending: dict) -> str:
        """The turn's cause (§15.2, §19): the most-ringing of the inputs Meta journalled since its last turn end, a wait
        included (dan, then manager, then unknown, else the newest); with none, the cause of its newest input before (a turn that ran on
        after a wait), from the watch or, for a watch that never saw one, from the journal; else unknown."""
        causes = mark.get("causes") or []
        for why in STALL:
            if why in causes:
                return why
        if causes:
            return causes[-1]
        if mark.get("cause"):
            return mark["cause"]
        rows = self.store.read("SELECT body FROM engine_events WHERE kind='steer.arrived' AND session=? AND id < ? "
                               "ORDER BY id DESC LIMIT 1", (w["target"], int(pending.get("event") or 0)))
        return (json.loads(rows[0]["body"]).get("cause") if rows and rows[0]["body"] else None) or "unknown"

    # @beacon[
    #   id=engine-sb@_facts,
    #   slice_labels=opc-engine,opc-seat-lifecycle,
    #   kind=ast,
    #   comment=Switchboard turn-end fact gatherer reading Meta program/socket views; for Antigravity seats, delegates to _native which re-runs oc_agy.collection over stored Meta facts so landings count only on done turns with complete delivery and attributed Result/PARTIAL.,
    # ]
    def _facts(self, w: dict, pending: dict | None = None) -> dict:
        """The facts a turn end is decided on (§15.3), from Meta's views (§19, R7): a Conductor watch's program records
        (quick_state, the 📇 card, stale before this run) and its Result socket's marks; a seat's own socket's marks,
        an Antigravity seat's checked against its turn end's stored host facts (``_native``). What Meta cannot give is
        named in ``why`` (doubt rings)."""
        facts = {"kind": None, "state": None, "result": None, "question": None, "landed": None, "heading": None,
                 "card": None, "why": []}
        if w.get("conductor") and w.get("program"):
            if backend_of(w.get("target")) == "antigravity" and isinstance((pending or {}).get("native"), dict):
                facts["native"] = dict(pending["native"])
            try:
                records = self.meta.program(w["program"]).records
            except Exception as error:  # noqa: BLE001
                facts["why"].append(f"its program could not be read ({type(error).__name__})")
                return facts
            if not records:
                facts["why"].append("its root's records are not read yet")
                return facts
            facts["why"] += list(records.get("why") or [])
            # U04 (§6.7): what it waits on, by Program Core's one rule (None: unknown, never an empty set), the waits
            # carrying a decision (the Docket's: never told here) with the legacy key each converts, its stop, its Seal
            facts.update(waits=open_waits(records, typed_identity=True), open=open_waits(records),
                         stop=records.get("stop"), sealed=bool((self._lifecycle(w["program"]) or {}).get("sealed")),
                         decided={i["id"]: i.get("from") for i in ((records.get("waits") or {}).get("items") or ())
                                  if isinstance(i, dict) and i.get("decision")})
            quick = records.get("quick")
            facts["kind"] = "quick" if quick else "full"
            if quick:
                facts.update(state=quick.get("state"), result=quick.get("result"), question=quick.get("question"))
                if facts["result"]:
                    self._marks(facts["result"], facts, "Result socket")
            card = records.get("card")
            if card:
                at, resumed, since = card.get("at") or 0, card.get("resumed_at"), w.get("reopened_at") or w.get(
                    "opened_at")
                stale = (resumed is not None and at < resumed) or (since is not None and at < since)
                facts["card"] = {"state": None if stale else card.get("state"), "stale": stale, "at": at,
                                 "text": card.get("text") or "", "owed": card.get("owed")}
                pointer = HUMAN_POINTER.search(facts["card"]["text"])
                if not quick and not stale and pointer:
                    facts["human"] = f"[ap:{_core(pointer[1])}]"
            return facts
        socket = w.get("socket")
        if not socket:
            try:
                socket = self.meta.session(w["target"]).socket
            except Exception:  # noqa: BLE001 — no socket known: nothing more to read
                socket = None
        if socket:
            facts["socket"] = socket
            self._marks(socket, facts, "socket")
        if backend_of(w.get("target")) == "antigravity":
            self._native(w, facts, pending or {})
        return facts

    # @beacon[
    #   id=engine-sb@Watches._native,
    #   slice_labels=opc-seat-lifecycle,
    #   kind=ast,
    #   comment=Qualify Antigravity landings only after the stored event phase proves a done turn. Apply the shared exact execution-and-input attributed socket collection rule to stored native facts and the Meta note reader, with no live host state or receipt read. Unread delivery, boundary or note evidence remains doubt; a failed collection never counts the landing.,
    # ]
    def _native(self, w: dict, facts: dict, pending: dict) -> None:
        """An Antigravity seat's turn end, checked as its own collection checks it (``oc_agy.collection``: one rule with
        ``seat wait``, its attribution ``oc_agy.read_result_attribution``) over the stored host facts Meta journalled
        with the turn end and its socket's note read through Meta. Only a done turn's landing can count (``oc_agy.wait``
        collects only a done turn); with required delivery complete and the newest Result or PARTIAL attributed to this
        execution and first input it counts. Otherwise the landing never counts: no current Result, one not attributed
        (a reused socket's older Result) or required delivery incomplete is ``native['attention']``; delivery coverage,
        the boundary or the socket unreadable is doubt."""
        native = pending.get("native")
        facts["native"] = native = dict(native) if isinstance(native, dict) else None
        if native is None:
            facts["why"].append("its native turn end carries no stored host facts")
            return
        if pending.get("phase") != "done":
            facts["landed"], facts["heading"] = "none", None
            return
        import oc_agy
        record = {"execution_id": w["target"], "socket": native.get("socket"), "last_input_uuid": native.get("last_input"),
                  "labels": {"result_boundary": native.get("boundary")}, "delivery": native.get("delivery")}
        code, said = oc_agy.collection(record, read=self.meta.note)
        if code == oc_agy.EXIT_UNKNOWN:
            facts["why"].append(said)
        elif code != 0:
            native["attention"] = said
            facts["landed"], facts["heading"] = "none", None

    def _lifecycle(self, program: str) -> dict | None:
        try:
            return self.meta.program(program).lifecycle
        except Exception:  # noqa: BLE001 — unread: not sealed as far as a stop's record goes (its facts decide the rest)
            return None

    def _marks(self, socket: str, facts: dict, what: str) -> None:
        try:
            s = self.meta.socket(socket)
        except Exception as error:  # noqa: BLE001 — doubt rings
            facts["why"].append(f"its {what} could not be read ({type(error).__name__})")
            return
        facts["landed"] = "PARTIAL" if s.status == "partial" else "Result" if s.marker else "none"
        facts["heading"] = s.marker
        if s.human:
            facts["human"] = s.human

    def _classify(self, w: dict, mark: dict, turn: str, now: float, world: dict) -> str:
        """One turn end, decided once (§15.3), as one kind and its event (``EVENT_OF``); the delivery table (§17)
        decides only whether it is logged or rung, never what it is called. A session gone after its program finished
        says what changed since this watch last decided (a finish not yet rung rings as that finish), else it rests.
        A stop with nothing new after Dan's or a Manager's word, on the same open waits (identity mode) or the same
        open question (the fallback) that already rang, rests ([ap:0WO8YD]); after an unknown word it still stalls
        (doubt rings). U04 ([ap:06TT8A] §6.7): both readings are compared with their legacy keys at the decision's
        episode anchor; a new open wait the durable record already told, or one carrying a decision, rests; an untold
        one rings once, its once key recorded after the ring; then the stop transition records the stop."""
        pending = mark.pop("pending")
        facts = self._facts(w, pending)
        native = facts.get("native")   # an agy- seat's stored host facts at its turn end (Neon Piece 1), else None
        episode = facts.get("stop") or {}
        anchor = episode["anchor"] if episode.get("ended") is None and isinstance(episode.get("anchor"), int) else \
            int(float(pending["at"]))   # the open episode's anchor, else this stop's (U04 §6.7, B31ZYM 1)
        snap, base = _rekeyed(snapshot(facts), anchor), _rekeyed(w.get("facts"), anchor)
        # one telling (§6.7): a new open wait the durable record already told, or one carrying a decision, is the
        # same matter (it joins the held waits); only an untold legacy wait is news, rung once under its once key
        new, untold, known = set(), [], set()
        if snap.get("waits") is not None and (base is None or base.get("waits") is not None):
            new = set(snap["waits"]) - set((base or {}).get("waits") or ())
            for i in sorted(new):
                (untold.append if self._untold(i, w, facts, anchor) else known.add)(i)
        held_ = {**base, "waits": sorted(set(base.get("waits") or ()) | known)} if known and base else base
        found = facts_changed(held_, snap)
        if base is None and new and not untold:   # no facts held (a new watch): its halt, question included, was told
            found = [f for f in found if f != "halt"]
        snap["finish"] = held(w.get("facts"), snap)   # kept with the facts: the finish this watch has said
        why = self._cause(w, mark, pending)
        phase, reasons = pending.get("phase"), list(pending.get("reasons") or [])
        mark["classified"] = pending["event"]
        mark.pop("hang_rang", None)
        mark["causes"] = []   # the next turn's inputs start afresh (with none, its cause is the newest input's)
        said = None
        if turn == "gone" and _finished(snap) and "unreadable" not in found:
            # its session ended after its program finished: what this watch has not said yet rings as itself (a finish
            # first seen at the session's end is that finish), and the end of one whose finish already rang is a rest
            kind = found[0] if found else "rested"
            said = None if found else "its session is gone after its Result"
        elif turn == "gone":
            kind = "gone"
        elif found:
            kind = found[0]
        elif phase in ("failed", "attention"):   # an error stop (seat.failed), or another stop to look at
            kind = phase
        elif (native or {}).get("attention"):    # an agy- seat done without its own Result or complete delivery
            kind, reasons = "attention", [native["attention"], *reasons]
        elif turn == "waiting":
            kind, said = "waiting", "; ".join(reasons) or "idle, waiting on its own background work"
        elif new and not untold:   # a halt the record already told, or the Docket's own decisions (§6.7)
            kind, said = "rested", ("the Docket tells decisions" if all(i in (facts.get("decided") or {}) for i in new)
                                    else "its open wait(s) were already told")
        elif why in LOG_ONLY:
            kind, said = "rested", f"rested after {SAID[why]}"
        elif why in STEERS and _finished(snap):   # a Conductor resting after it answered a steer: nothing is owed
            kind, said = "rested", f"rested after {SAID[why]}; its program had already finished"
        elif why in STEERS and _same_stop(held_, snap):   # stopped again on the same open waits, or question, that rang
            kind, said = "rested", f"rested after {SAID[why]}, " + ("still waiting on the same open wait(s)"
                                                                     if _by_waits(held_, snap) else
                                                                     "halted on the same open question")
        else:   # nothing running, nothing in the background, no change, after Dan's, a Manager's or an unknown word
            kind = "stalled"
        if kind in ("gone", "stalled"):   # a stop the world explains is named and rests, never a death (§20)
            named = death.stop_cause(w["target"], float(pending["at"]), death.restarts(world))
            if named:
                kind, said = "rested", f"its stop was {named}"
        if native is not None and kind in ("stalled", "attention"):   # a host restart closed its pipe: never a rest
            closed = death.native_restart(w["target"], float(pending["at"]), death.restarts(world))
            if closed:
                kind, reasons = "attention", [*reasons, f"{closed} closed its native pipe: the job did not finish"]
        if native is not None and native.get("occupied") is not False and kind in ("attention", "failed", "stalled",
                                                                                    "unreadable"):
            reasons = [*reasons[:1], LIVE_WRITER, *reasons[1:]]   # its writer may still run: never replace it
        event = EVENT_OF[kind]
        verdict = world["classify"](event, w)
        closing = "closed" if turn == "gone" else None
        if verdict.cls == LOG_ONLY_CLASS:
            line = self._log(w, event, snap, mark, now, why, said or f"{kind} after {SAID[why]}", state=closing,
                             delivery=verdict.why)
            self._stop(w, facts, snap, base, pending, turn, phase, world)
            return line
        got = world["ring"](w, {"kind": kind, "event": event, "class": verdict.cls, "why_class": verdict.why,
                                "changes": found, "cause": why, "facts": facts, "reasons": reasons, "said": said,
                                "phase": phase}, now=now) or {}
        kept = snap if not snap.get("unreadable") else w.get("facts")   # doubt never replaces what was known
        w = update(self.store, w["id"], state=closing or "rang", rang_at=now,
                   rings=int(w.get("rings") or 0) + 1, kind=kind, last_item=got.get("n"), facts=kept, mark=mark)
        self._event(event, w, now, cause=why, changes=found, to=got.get("to"), item=got.get("n"),
                    summary=got.get("summary"), delivery=verdict.cls, **({"said": said} if said else {}))
        if "halt" in found:   # told once (§6.7): its once key recorded right after the ring returned
            for i in untold:
                key = f"told:{i}:halt:{w['program']}"
                with self.store.once(key) as act:
                    if act.intent is None:
                        act.intend({"watch": w["id"], "at": now, "item": got.get("n")},
                                   owner_module="sb", intent_kind="watch_told", target_key=key)
                    if act.outcome is None:
                        act.done("told", {"item": got.get("n"), "kind": kind})
        self._stop(w, facts, snap, base, pending, turn, phase, world)
        return f"{w['program'] or w['target']}: rang ({kind}, {SAID[why]}, {verdict.cls}) → {got.get('to') or '?'}"

    def _untold(self, i: str, w: dict, facts: dict, anchor: int) -> bool:
        """Whether the watch may tell the new open wait ``i`` (at this decision's ``anchor``): never one carrying a
        decision; never one the record already told: its told once key at this anchor, the open episode the card record
        holds (its stop identity), or the decision there that converted it ([ap:U0JGAN]'s converted halt). Once Program
        Core reads that episode ended, its own legacy keys ended with it, so the same question asked again is a new
        wait (U04 §6.3; [ap:S3ICPQ] A1): only the converting decision still keeps it told."""
        decided = facts.get("decided") or {}
        if i in decided:
            return False
        episode = facts.get("stop") or {}
        kept = episode.get("anchor") if isinstance(episode.get("anchor"), int) else None
        identity = set(episode.get("identity") or ())
        if kept is not None and any(d in identity and isinstance(f, str) and reanchor(f, kept) == reanchor(i, kept)
                                    for d, f in decided.items()):
            return False
        if episode.get("ended") is None and i in identity:
            return False
        with self.store.once(f"told:{i}:halt:{w['program']}") as act:
            return act.intent is None

    def _stop(self, w: dict, facts: dict, snap: dict, base: dict | None, pending: dict, turn: str, phase, world: dict):
        """The stop transition (U04 §6.7): a Conductor's readable turn end that is no death, background wait, error
        or attention, of a program neither finished nor sealed, with open waits read ok, is recorded through
        ``ProgramCards.stop`` (its one writer; ``world["stop"]`` in tests): the open ids (legacy keys already at the
        episode's anchor, decisions as issued), ``since`` its time when the held facts' open waits (re-keyed alike) held
        none of them, ``close`` the episode's derived ending. A failed write is named in the pass's errors and changes
        nothing already decided."""
        if (not (w.get("conductor") and w.get("program")) or turn != "ended" or phase in ("failed", "attention")
                or snap.get("unreadable") or _finished(snap) or facts.get("sealed") or not snap.get("open")):
            return
        held_open = (base or {}).get("open")
        at = float(pending["at"])
        since = at if held_open is not None and not set(snap["open"]) & set(held_open) else None
        ended = (facts.get("stop") or {}).get("ended")
        try:
            (world.get("stop") or _stop)(w["program"], at=at, identity=list(snap["open"]), since=since,
                                        by="engine watch", close=ended if isinstance(ended, dict) else None)
        except Exception as error:  # noqa: BLE001 — the next stop records it; the decision stands
            self._failed.append(f"{w['key']}: stop: {type(error).__name__}: {' '.join(str(error).split())[:200]}")

    # @beacon[
    #   id=engine-sb@ring_hang,
    #   slice_labels=opc-engine,
    #   kind=ast,
    #   comment=The hang signal's ring (spec VXED27 §20): a watched target busy with no activity past the measured threshold is journalled seat.stalled with cause hang, once per stall (the mark's hang_rang, cleared by its next input or turn end), classed by the delivery table (batch: a heuristic never goes at once) and rung to the Manager on duty as needing attention, naming the reason; it never acts.,
    # ]
    def ring_hang(self, w: dict, found: dict, now: float, world: dict | None = None) -> str:
        world = {**_WORLD, "classify": self._delivery, **(world or {})}
        verdict = world["classify"]("seat.stalled", w)
        mark = {**(w.get("mark") or {}), "hang_rang": now}
        why = found.get("why") or "busy with no activity"
        if verdict.cls == LOG_ONLY_CLASS:
            update(self.store, w["id"], mark=mark)
            self._event("seat.stalled", w, now, cause="hang", said=why, delivery=LOG_ONLY_CLASS)
            return f"{w['program'] or w['target']}: hang ({why}): logged, not rung"
        got = world["ring"](w, {"kind": "attention", "event": "seat.stalled", "class": verdict.cls,
                                "why_class": verdict.why, "changes": [], "cause": "hang", "facts": w.get("facts") or {},
                                "reasons": [f"perhaps hung: {why}"], "phase": "running"}, now=now) or {}
        update(self.store, w["id"], mark=mark, rang_at=now, rings=int(w.get("rings") or 0) + 1, last_item=got.get("n"))
        self._event("seat.stalled", w, now, cause="hang", said=why, minutes=found.get("minutes"), to=got.get("to"),
                    item=got.get("n"), delivery=verdict.cls)
        return f"{w['program'] or w['target']}: hang rung ({why}, {verdict.cls}) → {got.get('to') or '?'}"

    def _log(self, w, kind, snap, mark, now, why, said, *, state=None, delivery=None) -> str:
        fields = {"facts": snap if not snap.get("unreadable") else w.get("facts"), "mark": mark}
        if state:
            fields.update(state=state, closed_at=now)
        w = update(self.store, w["id"], **fields)
        self._event(kind, w, now, cause=why, said=said, **({"delivery": LOG_ONLY_CLASS} if delivery else {}))
        return f"{w['program'] or w['target']}: {kind} ({said}): logged, not rung"

    def _delivery(self, event: str, w: dict):
        """The delivery table's verdict for one event of this watch's program (Seats' policy, on this store)."""
        from ..seats import policy
        return policy.classify(event, program=w.get("program"), store=self.store)

    def _event(self, kind: str, w: dict, now: float, **fields) -> None:
        self.store.event("sb", kind, at=now, program=w.get("program"), session=w.get("target"), subject=w["key"],
                         watch=w["id"], **fields)


def _turn(phase: str | None) -> str | None:
    """A turn end's phase (Meta's seat.ended) as the ring table reads it: ``ended`` (done, attention or failed),
    ``waiting`` (idle on a background wait), ``gone``; None for any other."""
    return {"done": "ended", "attention": "ended", "failed": "ended", "waiting": "waiting",
            "gone": "gone"}.get(phase or "")


# ---------------------------------------------------------------------------------------------- the world

def _ring(watch: dict, ring: dict, *, now: float) -> dict:
    import oc_inbox_agent
    return oc_inbox_agent.ring(watch, ring, now=now)


def _settle(*, now: float) -> dict:
    import oc_inbox_agent
    return oc_inbox_agent.settle_claims(now=now)


def _stop(program: str, **fields) -> dict | None:
    """The stop transition's one write (U04 §6.7): ``ProgramCards.stop``, the card record's one writer."""
    from program_cards import ProgramCards
    return ProgramCards().stop(program, **fields)


_WORLD = {"ring": _ring, "settle": _settle}


# ---------------------------------------------------------------------------------------------- migration (§19.1)

def migrate_plan(inbox: dict) -> list[dict]:
    """The inbox's state-file watches as rows: open ones stay open; ones that rang rest (``rang``) with their facts
    as the bell kept them (the kind it rang), so the same state never rings again; closed ones are not carried."""
    rows = []
    for key, w in sorted((inbox.get("watches") or {}).items(), key=lambda kv: kv[1].get("added_at") or 0):
        if w.get("state") not in LIVE:
            continue
        body = {k: w[k] for k in ("conductor", "rings", "rang_at", "kind", "last_item", "handovers", "claim")
                if w.get(k) is not None}
        body["migrated"] = True
        rows.append({"key": w.get("key") or key, "program": w.get("program"), "target": w.get("target"),
                     "socket": w.get("socket"), "opened_by": w.get("by"),
                     "opened_at": float(w.get("added_at") or w.get("opened_at") or 0), "state": w["state"],
                     "facts": {"migrated": True, "kind": w.get("kind"), "rang_at": w.get("rang_at")}
                     if w["state"] == "rang" else None, "body": body})
    return rows


def migrate_apply(store: Store, rows: list[dict]) -> str:
    """Writes the planned rows once: a store that already holds watches is left as it is → what was written."""
    ensure(store)
    with store.write("sb") as tx:
        held = tx.execute("SELECT COUNT(*) FROM sb_watches").fetchone()[0]
        if held:
            return f"watches: the store already holds {held}: left as it is"
        tx.executemany("INSERT INTO sb_watches(key, program, target, socket, owner, opened_by, opened_at, state, facts, "
                       "mark, body, owner_kind, owner_ref, target_kind, target_ref) "
                       "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       [(r["key"], r["program"], r["target"], r["socket"], MANAGER, r["opened_by"], r["opened_at"],
                         r["state"], _dump(r["facts"]), _dump({}), _dump(r["body"]),
                         *_typed_watch_fields(MANAGER, r["target"])) for r in rows])
    opened = sum(1 for r in rows if r["state"] == "open")
    return f"watches: {opened} open, {len(rows) - opened} resting (rang), owner {MANAGER}"


def _dump(value) -> str | None:
    return None if value is None else json.dumps(value, ensure_ascii=False, sort_keys=True)


def _ap(value) -> str | None:
    """One ``[ap:CORE]`` handle for a mailbox program field (None when the value names no core)."""
    core = _core(value)
    return f"[ap:{core}]" if core else None


def _core(handle) -> str | None:
    import re
    m = re.search(r"\[?ap:([A-Za-z0-9]+)\]?", str(handle or ""))
    return m.group(1).upper() if m else None
