"""P3 E2's intake on Meta's committed session versions. No source is observed here except a pending socket read.

The tiny hooks follow tx A and tx B. The watch owner commits its cursor and keys together, so an interruption between
a Meta commit and its intake is replayed from ``index.session_changes`` on the next hook, without admitting twice.
Meta projects the source observations; every queue transaction and intake-memory write belongs to Seats.
"""
from __future__ import annotations

import copy

from session_card import QUIET, item, phase

from ..seats.watch import (finding, finding_keys, findings, indexed, intake_cursor, intake_page, prepare_intake, reconcile,
                           record_finding, reopen)
from . import index, vocab

CORE = "core:"
SOCKET = "socket:"
CORE_REASONS = ("work_unknown", "never_started")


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


def generation(row: dict):
    return (card_of(row) or {}).get("generation", (row.get("facts") or {}).get("generation"))


def detail_of(meta, row: dict) -> dict:
    card = card_of(row) or {}
    facts = row.get("facts") or {}
    labels = card.get("labels") or (facts.get("metadata") or {}) or facts.get("labels") or {}
    cls = card.get("class") or facts.get("class") or labels.get("lifetime_class") or vocab.class_of(facts)
    program = row.get("program")
    p = index.program(meta.store, program) if program else None
    return {"class": cls, "program": program, "program_status": (p or {}).get("status")}


def _core(meta, row: dict, now: float) -> None:
    card = card_of(row)
    if row.get("backend") != "opencode" or card is None:
        return
    sid, gen = row["id"], generation(row)
    before = finding(meta.store, CORE + sid)
    unknown = phase(card) == "unknown"
    never = card.get("class") == "job" and (card.get("episode") or {}).get("state") == "none"
    state = {}
    opened = [{**entry, "detail": {**detail_of(meta, row), **(entry.get("detail") or {})}}
              for entry in card.get("items") or ()
              if entry.get("disposed") is None and entry.get("reason") in CORE_REASONS]
    for reason, stands in (("work_unknown", unknown), ("never_started", never)):
        if not stands:
            continue
        since = (before.get(reason) or {}).get("since", now)
        state[reason] = {"since": since}
        if now - since >= QUIET:
            opened.append(item(sid, gen, reason, raised_at=since + QUIET,
                               detail={**detail_of(meta, row), "since": since}))
    reconcile(meta.store, sid, opened, source="program_core", at=now, reasons=CORE_REASONS)
    record_finding(meta.store, CORE + sid, state, at=now)


# @beacon[
#   id=engine-meta-items@sync,
#   slice_labels=opc-program-core,opc-watch-items,
#   kind=ast,
#   comment=After Meta tx A and tx B, project committed session changes through the watch owner's intake_page transaction and cursor. Only open card items enter; OpenCode's own unknown/never-started causes use program_core and the shared QUIET bound. The owner alone writes its queue and intake memory; dispositions and replay behavior stay unchanged, with no host read.,
# ]
def sync(meta, now: float, report: dict, *, terms: bool = True) -> None:
    """Project after a Meta commit; the watch owner commits the page and its cursor in its own transaction."""
    prepare_intake(meta.store)
    try:
        state = intake_cursor(meta.store)
        changed = set()
        # the sessions with card causes indexed, read once an intake and kept as its cards raise more: a card with no
        # items whose session has none indexed has nothing to raise or clear, so it is not reconciled
        held = {entry["item"]["key"][0] for entry in indexed(meta.store, source="card")}

        def project(row):
            changed.add(row["id"])
            facts, card = row.get("facts") or {}, card_of(row)
            if row.get("backend") != "opencode" and (card is not None or "items" in facts):
                entries = (card if card is not None else facts).get("items") or []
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
                    card = card_of(row)
                    facts = row.get("facts") or {}
                    # A disposition just admitted a hold; the index may still contain the pre-admission card. That
                    # is not evidence its hold was released early. Expiry remains readable without a newer card.
                    observed_at = (card or {}).get("updated_at") or row.get("updated_at") or 0
                    disposed_at = (entry["item"].get("disposed") or {}).get("at") or 0
                    if (card is not None or "holds" in facts) and observed_at >= disposed_at:
                        cards[sid] = card if card is not None else facts
            reopen(meta.store, cards, at=now)
    except Exception as error:  # one intake miss is retried from the seats-side cursor, not lost at the feed cursor
        report["errors"].append(f"watch intake: {type(error).__name__}: {' '.join(str(error).split())[:200]}")


def _live(row):
    facts, card = row.get("facts") or {}, card_of(row)
    if card is not None:
        return not card.get("forgotten") and (card.get("process") or {}).get("state") != "absent"
    return not row.get("archived") and facts.get("owner") != "gone"


# @beacon[
#   id=engine-meta-items@sockets,
#   slice_labels=opc-program-core,opc-watch-items,
#   kind=ast,
#   comment=Program Core projects socket_unresolved after two consecutive definitive no-node reads for a live stamped socket, through the watch owner's reconciliation and intake-memory operations. Reuse _read_socket results and retry only pending misses or newly unindexed sockets; unreadable Workflowy never proves absence. Reading the socket or closing the session clears the cause.,
# ]
def sockets(meta, plan, now: float, report: dict) -> None:
    """Project the two-pass record through its watch owner; never add a whole-vault socket poll."""
    prepare_intake(meta.store)
    pending = {key[len(SOCKET):]: value for key, value in findings(meta.store, SOCKET).items()}
    rows = dict(plan.sessions)
    for sid in pending:
        if sid not in rows and (row := index.session(meta.store, sid)):
            rows[sid] = row
    observed = getattr(meta, "_watch_socket_reads", {})
    for sid, row in rows.items():
        core = row.get("socket")
        previous = pending.get(sid) or {}
        if not core and not previous:
            continue
        socket = f"[ap:{core}]" if core else previous.get("socket")
        if not _live(row) or not core:
            reconcile(meta.store, sid, [], source="program_core", at=now, reasons=("socket_unresolved",))
            record_finding(meta.store, SOCKET + sid, None, at=now)
            continue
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
            record_finding(meta.store, SOCKET + sid, {"socket": socket, "generation": generation(row), "misses": 0}, at=now)
            report["errors"].append(f"watch socket {socket}: {type(error).__name__}: "
                                    f"{' '.join(str(error).split())[:120]}")
            continue
        if found:
            reconcile(meta.store, sid, [], source="program_core", at=now, reasons=("socket_unresolved",))
            record_finding(meta.store, SOCKET + sid, None, at=now)
        else:
            same = previous.get("socket") == socket and previous.get("generation") == generation(row)
            misses = int(previous.get("misses") or 0) + 1 if same else 1
            state = {"socket": socket, "generation": generation(row), "misses": misses,
                     "since": previous.get("since", now) if same else now}
            record_finding(meta.store, SOCKET + sid, state, at=now)
            if misses >= 2:
                cause = item(sid, generation(row), "socket_unresolved", raised_at=state["since"],
                             detail={**detail_of(meta, row), "socket": socket, "since": state["since"]})
                reconcile(meta.store, sid, [cause], source="program_core", at=now, reasons=("socket_unresolved",))


def orphans(meta, held: dict, seen: dict, rows: dict, now: float) -> None:
    """E1's remembered two-pass orphan candidates stay open until their holds or missing-claim causes end."""
    prepare_intake(meta.store)
    subjects = set(held) | {entry["item"]["key"][0] for entry in indexed(meta.store, source="program_core")
                           if entry["item"]["reason"] == "hold_orphaned"}
    for sid in subjects:
        row = rows.get(sid) or index.session(meta.store, sid)
        if row is None or sid not in held:
            continue
        lost = [h for h in held[sid].get("holds") or () if h.get("released") is None
                and (seen.get(f"{sid}|{h.get('class')}|{h.get('ref')}") or {}).get("orphaned")]
        opened = [item(sid, generation(row), "hold_orphaned", raised_at=now,
                       detail={**detail_of(meta, row), "holds": lost})] if lost else []
        reconcile(meta.store, sid, opened, source="program_core", at=now, reasons=("hold_orphaned",))
