"""Shared four-list program handover notice snapshot (W4-A [ap:97I8G7] §6.4 / WO-6).

Strictly read-only over SQLite (zero writes, no JSON1 extraction in SQL, zero engine.seats imports).
"""
from __future__ import annotations

import sqlite3

_CLOSED_DECISION_STATES = frozenset({"paid", "settled", "closed", "done", "superseded", "withdrawn", "cancelled"})


def _has_table(store, name: str) -> bool:
    return bool(store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)))


def _columns(store, table: str) -> set[str]:
    return {row["name"] for row in store.read(f"PRAGMA table_info({table})")}


# @beacon[
#   id=msg@handover_snapshot,
#   slice_labels=opc-mail,opc-engine,opc-program-core,
#   kind=ast,
#   comment=Build the canonical four-list program handover notice body from engine.sqlite3 (unanswered open asks, open handover obligations union delivered unconsumed/unknown messages excluding answered asks, program-filtered open dk_decisions with revision, and program-filtered unpaid resume debts regardless of decision state); returns None when all four lists are empty.,
# ]
def handover_snapshot(store, scope: str, program: str) -> str | None:
    """Return the rendered four-list handover notice for (scope, program), or None when all four lists are empty."""
    asks: list[int] = []
    inherited_ids: set[int] = set()
    if _has_table(store, "msg_messages"):
        msg_cols = _columns(store, "msg_messages")
        answered_filter = "AND answered_by IS NULL " if "answered_by" in msg_cols else ""
        asks = [
            int(r["id"])
            for r in store.read(
                f"SELECT id FROM msg_messages WHERE program=? AND kind='ask' {answered_filter}"
                "AND state IN ('pending','delivering','delivered','held') ORDER BY id",
                (program,),
            )
        ]
        if {"consumed_state", "recipient"}.issubset(msg_cols):
            about_filter = "AND (about IS NULL OR about NOT LIKE 'handover:M-%') " if "about" in msg_cols else ""
            ask_excl = ("AND NOT (kind='ask' AND answered_by IS NOT NULL) "
                        if {"kind", "answered_by"}.issubset(msg_cols) else "")
            unconsumed_rows = store.read(
                "SELECT id FROM msg_messages "
                "WHERE state='delivered' "
                "AND (consumed_state IS NULL OR consumed_state IN ('not_consumed','unknown')) "
                "AND (recipient=? OR (program=? AND recipient LIKE 'program:%')) "
                f"{about_filter}{ask_excl}"
                "ORDER BY id",
                (scope, program),
            )
            inherited_ids.update(int(r["id"]) for r in unconsumed_rows)
    if _has_table(store, "msg_handover_obligations"):
        ob_rows = store.read(
            "SELECT message FROM msg_handover_obligations WHERE scope=? AND state='open' ORDER BY message",
            (scope,),
        )
        inherited_ids.update(int(r["message"]) for r in ob_rows)
    inherited = sorted(inherited_ids)

    open_decisions: list[str] = []
    resume_debts: list[str] = []
    if _has_table(store, "dk_decisions"):
        try:
            dk_cols = _columns(store, "dk_decisions")
            if "program" in dk_cols and "id" in dk_cols:
                dk_rows = store.read("SELECT * FROM dk_decisions WHERE program=? ORDER BY id", (program,))
                rev_col = next((c for c in ("effective_rev", "revision", "rev") if c in dk_cols), None)
                for r in dk_rows:
                    did = str(r["id"])
                    rev = r[rev_col] if rev_col is not None else None
                    label = f"{did} (rev {rev})" if rev is not None else did
                    if "state" in dk_cols:
                        st = str(r["state"] or "").strip().lower()
                        if st not in _CLOSED_DECISION_STATES:
                            open_decisions.append(label)
                    if "resume_owed" in dk_cols and bool(r["resume_owed"]):
                        paid = r["resume_paid_at"] if "resume_paid_at" in dk_cols else None
                        if paid is None:
                            resume_debts.append(label)
        except sqlite3.Error:
            open_decisions, resume_debts = [], []

    if not (asks or inherited or open_decisions or resume_debts):
        return None
    lines: list[str] = []
    if asks:
        lines.append("Open asks: " + ", ".join(f"M-{mid}" for mid in asks) + ".")
    if inherited:
        lines.append("Unconsumed admissions: " + ", ".join(f"M-{mid}" for mid in inherited) + ".")
    if open_decisions:
        lines.append("Open decisions: " + ", ".join(open_decisions) + ".")
    if resume_debts:
        lines.append("Unpaid resume debts: " + ", ".join(resume_debts) + ".")
    lines.append(f'Inspect current state with oc.sh room program "{program}".')
    return "\n".join(lines)
