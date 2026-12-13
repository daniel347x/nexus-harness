"""P3 E2's intake on Meta's committed session versions. No source is observed here except a pending socket read.

The tiny hooks follow tx A and tx B. The watch owner commits its cursor and keys together, so an interruption between
a Meta commit and its intake is replayed from ``index.session_changes`` on the next hook, without admitting twice.
Meta projects the source observations; every queue transaction and intake-memory write belongs to Seats. Rev 2.5
(L4): after tx B, Meta hands the watch owner its facts for each row (``judge``), which judges the default again.
"""
from __future__ import annotations

import copy

from session_card import QUIET, assess, item

from ..seats.watch import (finding, finding_keys, findings, indexed, intake_cursor, intake_page, prepare_intake, reconcile,
                           record_finding, reopen)
from ..seats.watch import judge as judge_rows
from . import index, rules, vocab
from . import closes

CORE = "core:"
SOCKET = "socket:"
CORE_REASONS = ("work_unknown", "never_started")
UNAVAILABLE_CARD = frozenset(("card_stale", "card_pending", "card1_missing", "card_unreadable"))


def _reason_code(entry_or_reason) -> str | None:
    """One structured reason's closed code (H19 P5): an item dict's ``reason``, or a reason object itself.

    Reads the machine field only. A pre-cutover colon string has no structured code and is never split here.
    """
    if not isinstance(entry_or_reason, dict):
        return None
    reason = entry_or_reason.get("reason", entry_or_reason)
    return reason.get("code") if isinstance(reason, dict) else None


# @beacon[
#   id=engine-meta-items@project_closes,
#   slice_labels=opc-session-lifecycle,opc-watch-items,opc-engine,
#   kind=ast,
#   comment=Project durable close stuck release stuck and collection-blocked facts through the existing program_core watch seam. A collection block is one structured item (reason code collection_blocked, its eligibility code as the subtype). Preserve diagnostics for current resident cards whose unknown work leaves lifecycle unread, keep generation keys distinct, and clear only this producer's reason codes; host durability clears only on an answered healthy witness.,
# ]
def project_closes(meta, subjects, *, host_health, now):
    """Reconcile admitted diagnostics even on cold unknown lifecycle rows; never infer settlement or ownership."""
    prepare_intake(meta.store)
    old = [r for r in indexed(meta.store, source="program_core") if
           _reason_code(r["item"]) in ("close_stuck", "release_stuck", "collection_blocked")]
    subjects = set(subjects)
    # A closed session need not appear in the open-candidate scan again.
    after = closes._memo(meta.store, "intake_clear_cursor")
    scanned = sorted({r["item"]["key"][0] for r in old
                      if after is None or r["item"]["key"][0] > after})[:closes.PAGE]
    subjects.update(sid for sid in scanned if (index.session(meta.store, sid) or {}).get("state")
                    not in ("starting", "open"))
    closes._remember(meta.store, "intake_clear_cursor", scanned[-1] if len(scanned) == closes.PAGE else None, now)
    for sid in subjects:
        row = index.session(meta.store, sid)
        detail = detail_of(meta, row) if row else {}
        opened = []
        for close in closes.for_session(meta.store, sid):
            if close["state"] in ("close_stuck", "release_stuck"):
                opened.append(item(sid, close["generation"], close["state"],
                                   raised_at=close["stuck_since"] or now,
                                   detail={**detail, "close_id": close["close_id"],
                                           "outstanding": close["release_outstanding"], "last_error": close["last_error"]}))
        blocked = closes._memo(meta.store, "blocked:" + sid, {})
        if (blocked.get("raised_at") is not None and row and not row.get("archived")
                and row.get("state") in ("starting", "open", None)):
            opened.append(item(sid, blocked["generation"], "collection_blocked", subtype=blocked["code"],
                               raised_at=blocked["raised_at"], detail={**detail, **blocked}))
        reconcile(meta.store, sid, opened, source="program_core", at=now,
                  reasons=("close_stuck", "release_stuck", "collection_blocked"))
    syncer = (host_health or {}).get("syncer") or {}
    if syncer:
        unhealthy = syncer.get("host_durability_unhealthy") is True or syncer.get("state") == "unhealthy"
        opened = [item("host", None, "host_durability_unhealthy", raised_at=now, detail=syncer)] if unhealthy else []
        reconcile(meta.store, "host", opened, source="program_core", at=now, reasons=("host_durability_unhealthy",))


def preserve(row: dict, raw: dict) -> dict:
    """Carry the stored context report the Neon watchdog reads (``facts.context``, part 1 §5.5, unchanged in form)
    when the row builder has not. The card and every group the intake reads (items, holds, generation, class, turn)
    are the row's ``facts.card1``, projected by part 2's adapters in Meta's row builders (P3 [ap:Y1I5DT] E2.1), so the
    raw feed's are never laid over them."""
    if "context" in raw and "context" not in row["facts"]:
        row["facts"]["context"] = copy.deepcopy(raw["context"])
    return row


def card_of(row: dict) -> dict | None:
    facts = row.get("facts") or {}
    card = facts.get("card1")
    return card if isinstance(card, dict) else None


def _levels(row: dict, name: str) -> dict | None:
    """The current item or hold evidence, not an unavailable publication's empty or carried-old levels.

    Lifecycle unknowns (including real unknown work) do not make these lists unknown. Older released rows may carry
    the lists directly in facts; a missing list or the Neon row's ``holds: None`` is not positive absence evidence.
    """
    facts = row.get("facts") or {}
    source = card_of(row)
    source = source if source is not None else facts
    if not isinstance(source.get(name), list):
        return None
    if UNAVAILABLE_CARD.intersection(source.get("unknown") or ()) \
            or UNAVAILABLE_CARD.intersection(facts.get("reasons") or ()) or (source.get("writer") or {}).get("behind"):
        return None
    return source


def generation(row: dict):
    return (card_of(row) or {}).get("generation", (row.get("facts") or {}).get("generation"))


def detail_of(meta, row: dict) -> dict:
    card = card_of(row) or {}
    facts = row.get("facts") or {}
    labels = card.get("labels") or (facts.get("metadata") or {}) or facts.get("labels") or {}
    cls = card.get("class") or facts.get("class") or labels.get("lifetime_class") or vocab.class_of(facts)
    if cls == "unknown" and row.get("backend") == "opencode" and rules.is_manager(facts):
        # Frozen pre-cutover/unmanaged OpenCode fallback: use the one Manager test, never a title.
        # Fresh managed Managers carry a registry-validated birth class; never add new kinds here.
        cls = "manager"
    # its program's state is never the raw meta_programs.status column: the judgment reads program_state (F1)
    return {"class": cls, "program": row.get("program")}


# @beacon[
#   id=engine-meta-items@program_state,
#   slice_labels=opc-program-core,opc-watch-items,
#   kind=ast,
#   comment=Read the program state used by watch default judgment from Program Core's canonical indexed ProgramView.status (lifecycle, seal, pause, card verdict, open work), never the raw meta_programs.status column. Returns None while unindexed or unreadable, never fabricating done or sealed; performs no cold source reads during a keeper pass.,
# ]
def program_state(meta, program: str | None) -> str | None:
    """Program Core's derived state for ``program`` (``Meta.program(...).status``), or None: not indexed, unreadable."""
    if not program or index.program(meta.store, program) is None:
        return None
    try:
        return meta.program(program).status
    except Exception:  # noqa: BLE001 — an unreadable state is no state: never done or sealed
        return None


def _released_at(hold: dict) -> float | None:
    released = hold.get("released")
    if isinstance(released, dict):
        released = released.get("at")
    return float(released) if isinstance(released, (int, float)) and not isinstance(released, bool) else None


# @beacon[
#   id=engine-meta-items@facts_of,
#   slice_labels=opc-program-core,opc-watch-items,opc-seat-lifecycle,
#   kind=ast,
#   comment=Project committed watch facts using Meta's shared lifecycle and coverage for Conductor liveness; missing evidence remains unknown while program_state and the watch owner's disposition remain authoritative.,
# ]
def facts_of(meta, entry: dict, states: dict | None = None) -> dict | None:
    """Meta's facts for one watch row's judgment (P3 §4.5, L4; §4.6): its session's class (B5 for OpenCode), its
    program's Program Core state (``program_state``, the derived status; ``states`` shares one reading per program in
    a pass) with its index version and current Conductor's liveness, whether a hold stands, its last native boundary
    (the card's ``turn.boundary_at``; an OpenCode session's own update time), a ``stays`` release naming the item, and
    the owner evidence the host's current item names. Conductor liveness uses Meta's lifecycle and coverage rule;
    unknown evidence remains None. None: its subject is no indexed session."""
    row = index.session(meta.store, entry["item"]["key"][0])
    if row is None:
        return None
    own = detail_of(meta, row)
    program = own["program"] or (entry["item"].get("detail") or {}).get("program")
    states = {} if states is None else states
    if program not in states:
        states[program] = program_state(meta, program)
    p = index.program(meta.store, program) if program else None
    conductor = (p or {}).get("conductor")
    known = index.session(meta.store, conductor) if conductor else None
    card = card_of(row) or (row.get("facts") or {})
    holds = [h for h in card.get("holds") or () if isinstance(h, dict)]
    boundary = ((card.get("turn") or {}).get("boundary_at") or {}).get("at") \
        if isinstance((card.get("turn") or {}).get("boundary_at"), dict) else None
    if boundary is None and row.get("backend") == "opencode":
        boundary = row.get("recency")
    named = f"item:{entry['n']}"
    current = next((i for i in card.get("items") or () if isinstance(i, dict)
                    and list(i.get("key") or ()) == list(entry["item"]["key"])), None)
    evidence = (current or entry["item"]).get("detail") or {}
    return {"class": own["class"], "program": program, "program_status": states[program],
            "version": (p or {}).get("version"), "conductor": conductor,
            "conductor_live": _live(known, meta=meta) if conductor else False,
            "held": any(h.get("released") is None for h in holds),
            "frontend": evidence.get("frontend"), "lock_holders": evidence.get("lock_holders"),
            "boundary_at": boundary,
            "stays_released_at": max((t for h in holds if h.get("class") == "stays" and h.get("ref") == named
                                      and (t := _released_at(h)) is not None), default=None)}


# @beacon[
#   id=engine-meta-items@judge,
#   slice_labels=opc-program-core,opc-watch-items,
#   kind=ast,
#   comment=After Meta tx B on each keeper pass, pass indexed session and derived program_state facts to watch.judge for every new session watch row and OpenCode's own items so default dispositions and deadlines re-evaluate when program state or session facts change, at reopens, and at the 24-hour step. Uses one indexed program view per program per pass with no host reads.,
# ]
def judge(meta, now: float) -> list[int]:
    """Hand the watch owner Meta's facts for the rows it judges → the rows it judged again."""
    facts, states = {}, {}
    for entry in indexed(meta.store):
        subject, reason = entry["item"]["key"][0], _reason_code(entry["item"])
        if entry["source"] == "census":
            continue
        if entry["state"] != "new" and not (str(subject).startswith("ses_") and reason in CORE_REASONS):
            continue
        found = facts_of(meta, entry, states)
        if found is not None:
            facts[entry["n"]] = found
    return judge_rows(meta.store, facts, at=now)


# @beacon[
#   id=engine-meta-items@_core,
#   slice_labels=opc-program-core,opc-watch-items,
#   kind=ast,
#   comment=Reconcile OpenCode work_unknown and never_started causes from session_card.assess and its typed collection diagnostics through the existing watch-owner seam and quiet bound.,
# ]
def _core(meta, row: dict, now: float) -> None:
    """Reconcile OpenCode causes from the shared assessment, retaining the watch owner's intake and quiet bound."""
    card = card_of(row)
    if row.get("backend") != "opencode" or card is None:
        return
    sid, gen = row["id"], generation(row)
    before = finding(meta.store, CORE + sid)
    from . import _watched
    from .views import coverage_state
    assessment = assess(card, context={"coverage_state": coverage_state(meta._coverage().get(row.get("backend"))),
                                       "watched_count": _watched(row)}, now=now)
    unknown = assessment["work"]["phase"] == "unknown"
    never = assessment["collection"]["close_eligibility"].get("code") == "never_started"
    state = {}
    opened = [{**entry, "detail": {**detail_of(meta, row), **(entry.get("detail") or {})}}
              for entry in card.get("items") or ()
              if entry.get("disposed") is None and _reason_code(entry) in CORE_REASONS]
    for reason, stands in (("work_unknown", unknown), ("never_started", never)):
        if not stands:
            continue
        since = (before.get(reason) or {}).get("since", now)
        state[reason] = {"since": since}
        if now - since >= QUIET:
            opened.append(item(sid, gen, reason, raised_at=since + QUIET,
                                detail={**detail_of(meta, row), "since": since,
                                        "diagnostics": assessment["diagnostics"]["codes"]}))
    reconcile(meta.store, sid, opened, source="program_core", at=now, reasons=CORE_REASONS)
    record_finding(meta.store, CORE + sid, state, at=now)


# @beacon[
#   id=engine-meta-items@sync,
#   slice_labels=opc-program-core,opc-watch-items,
#   kind=ast,
#   comment=After Meta tx A and tx B, project committed session changes into the watch queue through the watch owner's intake_page transaction and cursor. Only current item evidence raises or clears a card cause; stale, pending, or absent evidence preserves key and disposition; stays release early only on current hold evidence; OpenCode causes use program_core and QUIET; after tx B reopens expired terms and invokes watch rejudgment with no host reads.,
# ]
def sync(meta, now: float, report: dict, *, terms: bool = True) -> None:
    """Project current item/hold evidence after a Meta commit; unavailable evidence ends neither cause nor stay.

    The watch owner commits the page and its cursor in its own transaction. Explicit term expiry needs no card.
    """
    prepare_intake(meta.store)
    try:
        state = intake_cursor(meta.store)
        changed = set()
        # the sessions with card causes indexed, read once an intake and kept as its cards raise more: a card with no
        # items whose session has none indexed has nothing to raise or clear, so it is not reconciled
        held = {entry["item"]["key"][0] for entry in indexed(meta.store, source="card")}

        def project(row):
            changed.add(row["id"])
            evidence = _levels(row, "items")
            if row.get("backend") != "opencode" and evidence is not None:
                entries = evidence["items"]
                if entries or row["id"] in held:
                    enriched = [{**entry, "detail": {**detail_of(meta, row), **(entry.get("detail") or {})}}
                                for entry in entries]
                    reconcile(meta.store, row["id"], enriched, source="card", at=now)
                    if entries:
                        held.add(row["id"])
            _core(meta, row, now)

        while True:
            page = index.session_changes(meta.store, int(state.get("version") or 0), identity=state.get("identity"))
            state = intake_page(meta.store, page, project, at=now)
            if not page["has_more"]:
                break
        if terms:
            # Deadline causes need a clock even when their card has not changed; this is a local indexed read.
            for key in finding_keys(meta.store, CORE):
                sid = key[len(CORE):]
                if sid not in changed and (row := index.session(meta.store, sid)):
                    _core(meta, row, now)
            cards = {}
            for entry in indexed(meta.store):
                if (entry["item"].get("disposed") or {}).get("how") != "stay":
                    continue
                sid = entry["item"]["key"][0]
                row = index.session(meta.store, sid)
                if row:
                    evidence = _levels(row, "holds")
                    # A disposition just admitted a hold; the index may still contain the pre-admission card. That
                    # is not evidence its hold was released early. Expiry remains readable without a newer card.
                    observed_at = (evidence or {}).get("updated_at") or row.get("updated_at") or 0
                    disposed_at = (entry["item"].get("disposed") or {}).get("at") or 0
                    if evidence is not None and observed_at >= disposed_at:
                        cards[sid] = evidence
            reopen(meta.store, cards, at=now)
            judge(meta, now)   # P3 rev 2.5 L4: after a reopen, so a reopened row is judged again in the same pass
    except Exception as error:  # one intake miss is retried from the seats-side cursor, not lost at the feed cursor
        report["errors"].append(f"watch intake: {type(error).__name__}: {' '.join(str(error).split())[:200]}")


def _live(row, *, meta=None):
    """Delegate holder existence to Meta's shared lifecycle/coverage rule, never process residency."""
    if row is None:
        return None
    if meta is not None:
        return meta._live([row["id"]], rows={row["id"]: row})(row["id"])
    from . import _lifecycle_read
    state = _lifecycle_read(row, {})
    return None if state is None else state in ("starting", "open", "closed")


# @beacon[
#   id=engine-meta-items@sockets,
#   slice_labels=opc-program-core,opc-watch-items,
#   kind=ast,
#   comment=Project socket_unresolved after two definitive no-node reads using one hoisted lifecycle answer and one watch-owner findings batch transaction. Unknown coverage ends neither cause nor disposition; reuse socket reads without new whole-vault polling.,
# ]
def sockets(meta, plan, now: float, report: dict) -> None:
    """Project two-pass socket findings through one watch-owner batch, without whole-vault polling."""
    prepare_intake(meta.store)
    pending = {key[len(SOCKET):]: value for key, value in findings(meta.store, SOCKET).items()}
    rows = dict(plan.sessions)
    for sid in pending:
        if sid not in rows and (row := index.session(meta.store, sid)):
            rows[sid] = row
    observed = getattr(meta, "_watch_socket_reads", {})
    live_of = meta._live(rows, rows=rows, rows_complete=True) if rows else None
    finding_updates: dict[str, dict | None] = {}
    for sid, row in rows.items():
        core = row.get("socket")
        previous = pending.get(sid) or {}
        if not core and not previous:
            continue
        socket = (core if core.startswith("[ap:") else f"[ap:{core}]") if core else previous.get("socket")
        live = live_of(row["id"])
        if live is False or not core:
            reconcile(meta.store, sid, [], source="program_core", at=now, reasons=("socket_unresolved",))
            if sid in pending:
                finding_updates[SOCKET + sid] = None
            continue
        if live is None:
            continue  # Unknown lifecycle ends neither a socket cause nor a disposition.
        # A known socket is read by the journal's own path. New socket identities and pending misses are the only
        # extra reads, and all sessions on the same socket share the result in this pass.
        if socket not in observed and not previous and (plan.legs.get(socket) or
                                                        index.leg(meta.store, socket) or {}).get("node"):
            continue
        try:
            if socket not in observed:
                meta._read_socket(socket, plan, now, announce=False)
            found = observed[socket]
        except Exception as error:
            finding_updates[SOCKET + sid] = {"socket": socket, "generation": generation(row), "misses": 0}
            report["errors"].append(f"watch socket {socket}: {type(error).__name__}: "
                                    f"{' '.join(str(error).split())[:120]}")
            continue
        if found:
            reconcile(meta.store, sid, [], source="program_core", at=now, reasons=("socket_unresolved",))
            if sid in pending:
                finding_updates[SOCKET + sid] = None
        else:
            same = previous.get("socket") == socket and previous.get("generation") == generation(row)
            misses = int(previous.get("misses") or 0) + 1 if same else 1
            state = {"socket": socket, "generation": generation(row), "misses": misses,
                     "since": previous.get("since", now) if same else now}
            finding_updates[SOCKET + sid] = state
            if misses >= 2:
                cause = item(sid, generation(row), "socket_unresolved", raised_at=state["since"],
                             detail={**detail_of(meta, row), "socket": socket, "since": state["since"]})
                reconcile(meta.store, sid, [cause], source="program_core", at=now, reasons=("socket_unresolved",))
    if finding_updates:
        record_finding(meta.store, finding_updates, at=now)


def orphans(meta, held: dict, seen: dict, rows: dict, now: float) -> None:
    """E1's remembered two-pass orphan candidates stay open until their holds or missing-claim causes end."""
    prepare_intake(meta.store)
    subjects = set(held) | {entry["item"]["key"][0] for entry in indexed(meta.store, source="program_core")
                           if _reason_code(entry["item"]) == "hold_orphaned"}
    for sid in subjects:
        row = rows.get(sid) or index.session(meta.store, sid)
        if row is None or sid not in held:
            continue
        lost = [h for h in held[sid].get("holds") or () if h.get("released") is None
                and (seen.get(f"{sid}|{h.get('class')}|{h.get('ref')}") or {}).get("orphaned")]
        opened = [item(sid, generation(row), "hold_orphaned", raised_at=now,
                       detail={**detail_of(meta, row), "holds": lost})] if lost else []
        reconcile(meta.store, sid, opened, source="program_core", at=now, reasons=("hold_orphaned",))
