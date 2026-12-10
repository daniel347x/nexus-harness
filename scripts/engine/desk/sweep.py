"""Local indexed recovery scheduling. This module installs no timer and performs no native transport."""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import re
import subprocess

from .store import Desk, MAX_AUTO_RETRIES, _now
from .delivery import process_alive, delivery_alert


@dataclass
class SweepReport:
    spawned: list[str] = field(default_factory=list)
    accepted: list[str] = field(default_factory=list)
    withdrawn: list[str] = field(default_factory=list)
    abandoned: list[str] = field(default_factory=list)
    stuck: list[str] = field(default_factory=list)
    heartbeat: int = 0


def _spawn(unit, argv):
    """Detach the existing launcher in a transient unit; D-2 owns deliver and the DB-backed explain command."""
    subprocess.Popen(["systemd-run", "--user", "--quiet", "--collect", "--unit=" + unit,
                      "--", *argv], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


def _meta_state(value):
    if isinstance(value, dict):
        return value.get("state")
    state = getattr(value, "state", None)
    return getattr(state, "value", state)


# @beacon[
#   id=engine-desk@sweep,
#   slice_labels=opc-desk-rulings,opc-engine,opc-memory,
#   kind=ast,
#   comment=Exact-protocol-gated local Desk sweep: transfers matching accepted Seats offers read-only, schedules native due work and route-specific recovery in detached deliver units, excludes legacy rows and exhausted retries, alerts once for stuck claims and abandoned unruled runs, schedules pending explain and stamps the heartbeat. Uses indexed reads and tiny Desk transactions with zero serial Door look, steer or network work; installs no timer.,
# ]
def sweep(store, cfg=None, *, spawn_fn=None, standing_fn=None, meta_reader=None,
          proc_alive_fn=None, now_ms=None) -> SweepReport:
    """Return scheduling facts, never receipt guesses; no operation precedes the exact live protocol gate."""
    desk = Desk(store)
    desk.require_live()
    at, report = _now(now_ms), SweepReport()
    alive, spawn = proc_alive_fn or process_alive, spawn_fn or _spawn
    from published_source import stable_entry
    launcher = str(stable_entry("scripts/oc.sh", origin=__file__))
    with store.read_snapshot() as snap:
        has_batches = bool(snap.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name='seats_batches'"))
        offers = [dict(r) for r in snap.read(
            "SELECT * FROM desk_runs INDEXED BY desk_runs_pending_acceptance WHERE offer_token IS NOT NULL"
            " AND offer_accepted_at_ms IS NULL AND state IN ('starting','running')")]
        proofs = {}
        if has_batches:
            for run in offers:
                rows = snap.read("SELECT body FROM seats_batches WHERE role=? AND id=?",
                                 (run["offer_role"], run["offer_batch"]))
                proofs[run["run_id"]] = json.loads(rows[0][0]).get("desk", {}) if rows else {}
    for run in offers:
        proof = proofs.get(run["run_id"], {})
        if proof.get("token") != run["offer_token"] or proof.get("run") != run["run_id"]:
            continue
        if proof.get("state") == "accepted":
            if desk.stamp_offer_accepted(run["run_id"], now_ms=at):
                report.accepted.append(run["run_id"])
        elif proof.get("state") in ("released", "unknown", "withdrawn"):
            with store.write("desk") as tx:
                changed = tx.execute("UPDATE desk_runs SET state='withdrawn', why='Seats offer withdrawn'"
                    " WHERE run_id=? AND offer_token=? AND offer_accepted_at_ms IS NULL"
                    " AND state IN ('starting','running')", (run["run_id"], run["offer_token"])).rowcount
            if changed:
                report.withdrawn.append(run["run_id"])
    with store.read_snapshot() as snap:
        deliveries = [dict(r) for r in snap.read(
            "SELECT * FROM desk_deliveries INDEXED BY desk_deliveries_work"
            " WHERE legacy_imported=0 AND state IN ('pending','claimed','dispatched','uncertain','failed')"
            " AND ((state='pending' AND dispatched_message_id IS NULL)"
            " OR (state='failed' AND dispatched_message_id IS NULL AND retry_count < 3"
            " AND next_retry_at_ms IS NOT NULL AND next_retry_at_ms <= ?)"
            " OR state IN ('claimed','dispatched','uncertain'))", (at,))]
        explains = snap.read("SELECT run_id FROM desk_runs INDEXED BY desk_runs_explain_pending"
            " WHERE explain_enrolled_at_ms IS NOT NULL AND explain_done_at_ms IS NULL")
        runs = [dict(r) for r in snap.read("SELECT * FROM desk_runs INDEXED BY desk_runs_state"
                                         " WHERE state IN ('starting','running')")]
    for row in deliveries:
        if row["state"] == "claimed" and alive(row["claim_pid"], row["claim_start_ticks"]):
            if row["claimed_at_ms"] is not None and at - row["claimed_at_ms"] > 3_300_000:
                key = row["delivery_key"]
                delivery_alert(store, "desk:stuck-delivery:" + key, "stuck_delivery",
                               {"delivery_key": key, "claim_pid": row["claim_pid"]}, at, standing_fn)
                report.stuck.append(key)
            continue
        unit = "oc-desk-deliver-" + re.sub(r"[^A-Za-z0-9_.-]", "-", row["delivery_key"])
        spawn(unit, ["/bin/bash", launcher, "desk", "deliver", row["delivery_key"]])
        report.spawned.append(unit)
    if explains:
        unit = "oc-desk-explain"
        spawn(unit, ["/bin/bash", launcher, "desk", "explain"])
        report.spawned.append(unit)
    if meta_reader is None:
        from ..meta import index
        has_index = bool(store.read("SELECT 1 FROM engine_schema WHERE name='meta.index'"))
        meta_reader = (lambda sid: index.session(store, sid)) if has_index else (lambda sid: None)
    for run in runs:
        with store.read_snapshot() as snap:
            pending = bool(snap.read("SELECT 1 FROM desk_run_items INDEXED BY desk_run_items_pending"
                " WHERE run_id=? AND accepted=1 AND ruling_id IS NULL LIMIT 1", (run["run_id"],)))
        creator_dead = not alive(run["creator_pid"], run["creator_start_ticks"])
        seat = meta_reader(run["desk_session"]) if run["desk_session"] else None
        ended = _meta_state(seat) in ("ended", "gone", "archived")
        if (run["state"] == "starting" and creator_dead) or (run["state"] == "running" and ended):
            # Accepted, unruled work remains in its rows and is explicitly owed; never silently withdrawn.
            target = "abandoned" if pending and (run["offer_accepted_at_ms"] is not None or run["state"] == "running") else "failed"
            with store.write("desk") as tx:
                changed = tx.execute("UPDATE desk_runs SET state=?, why=? WHERE run_id=? AND state=?",
                    (target, "Desk creator or seat ended before completion", run["run_id"], run["state"])).rowcount
            if changed and target == "abandoned":
                report.abandoned.append(run["run_id"])
                delivery_alert(store, "desk:abandoned-run:" + run["run_id"], "abandoned_run",
                               {"run": run["run_id"], "unruled_items": True}, at, standing_fn)
    with store.write("desk") as tx:
        tx.execute("INSERT INTO desk_counters VALUES ('sweep_heartbeat',?,NULL,?) ON CONFLICT(key)"
                   " DO UPDATE SET value=excluded.value, updated_at_ms=excluded.updated_at_ms", (at, at))
    report.heartbeat = at
    return report
