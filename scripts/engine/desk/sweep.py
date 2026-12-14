"""Local indexed recovery scheduling. This module installs no timer and performs no native transport."""
from __future__ import annotations

from dataclasses import dataclass, field
import subprocess

from .store import Desk, MAX_AUTO_RETRIES, _now, process_alive, delivery_alert


@dataclass
class SweepReport:
    spawned: list[str] = field(default_factory=list)
    accepted: list[str] = field(default_factory=list)
    withdrawn: list[str] = field(default_factory=list)
    abandoned: list[str] = field(default_factory=list)
    stuck: list[str] = field(default_factory=list)
    heartbeat: int = 0


def _spawn(unit, argv):
    """Detach the existing launcher in a transient unit; the sweep schedules the DB-backed explain command."""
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
#   comment=Exact-protocol-gated local Desk sweep: transfers matching accepted Seats offers read from the typed seats_batches columns (desk_state, desk_run_id, offer_token, offer_accepted_at_ms) with zero body parsing, marks a released/unknown/withdrawn offer's run withdrawn, alerts once for abandoned unruled runs, schedules the pending explain in one detached unit and stamps the heartbeat. When a run is retired abandoned or failed, its open desk_proxy_rounds are moved to 'abandoned' in the same desk transaction (guarded by the table's existence, since P4 installs it). Mail owns every delivery now, so no desk_deliveries row is claimed, retried or spawned here; the sweep uses indexed reads and tiny Desk transactions with zero serial Door look, steer or network work, and installs no timer.,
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
                rows = snap.read(
                    "SELECT desk_state, desk_run_id, offer_token, offer_accepted_at_ms "
                    "FROM seats_batches WHERE role=? AND id=?",
                    (run["offer_role"], run["offer_batch"]),
                )
                proofs[run["run_id"]] = dict(rows[0]) if rows else {}
    for run in offers:
        proof = proofs.get(run["run_id"], {})
        if proof.get("offer_token") != run["offer_token"] or proof.get("desk_run_id") != run["run_id"]:
            continue
        if proof.get("desk_state") == "accepted":
            if desk.stamp_offer_accepted(run["run_id"], now_ms=at):
                report.accepted.append(run["run_id"])
        elif proof.get("desk_state") in ("released", "unknown", "withdrawn"):
            with store.write("desk") as tx:
                changed = tx.execute("UPDATE desk_runs SET state='withdrawn', why='Seats offer withdrawn'"
                    " WHERE run_id=? AND offer_token=? AND offer_accepted_at_ms IS NULL"
                    " AND state IN ('starting','running')", (run["run_id"], run["offer_token"])).rowcount
            if changed:
                report.withdrawn.append(run["run_id"])
    with store.read_snapshot() as snap:
        explains = snap.read("SELECT run_id FROM desk_runs INDEXED BY desk_runs_explain_pending"
            " WHERE explain_enrolled_at_ms IS NOT NULL AND explain_done_at_ms IS NULL")
        runs = [dict(r) for r in snap.read("SELECT * FROM desk_runs INDEXED BY desk_runs_state"
                                         " WHERE state IN ('starting','running')")]
    if explains:
        unit = "oc-desk-explain"
        spawn(unit, ["/bin/bash", launcher, "desk", "explain", "--write-report"])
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
                if changed and tx.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='desk_proxy_rounds'").fetchone():
                    # A dead run's open proxy rounds are abandoned in the same transaction that retires the run, so a
                    # round can never outlive the Desk whose claim would answer it (P4's table; absent standalone).
                    tx.execute("UPDATE desk_proxy_rounds SET state='abandoned' "
                               "WHERE run_id=? AND state IN ('claiming','dispatched')", (run["run_id"],))
            if changed and target == "abandoned":
                report.abandoned.append(run["run_id"])
                delivery_alert(store, "desk:abandoned-run:" + run["run_id"], "abandoned_run",
                               {"run": run["run_id"], "unruled_items": True}, at, standing_fn)
    with store.write("desk") as tx:
        tx.execute("INSERT INTO desk_counters VALUES ('sweep_heartbeat',?,NULL,?) ON CONFLICT(key)"
                   " DO UPDATE SET value=excluded.value, updated_at_ms=excluded.updated_at_ms", (at, at))
    report.heartbeat = at
    return report


# `engine.desk` exports this function under the module's own name, so the module publishes its path on the function:
# the W2-B P2 acceptance case reads the sweep source through `sweep.__file__`. Every caller keeps calling `sweep(...)`.
sweep.__file__ = __file__
