"""Test-only SQLite relay fixtures (v2): seeded typed rows and one fixture-owned ``RelayRun``.

Seeds normalized v2 ``relay_*`` rows directly through ``RelayStore`` (zero legacy importer, zero
``relay_meta`` cutover gate, zero legacy owner/stall/first_input columns) inside an isolated private
``Store.open(..., create=True)`` database with core ``state``, ``supervision``, and ``relay`` schemas
applied.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

import oc_relay as R

STAMP = 1_760_000_000.0
SERIES = "[ap:SERIES]"
PROGRAM = "[ap:PROG]"

_CHILD_TABLES = (
    "relay_leg_refs", "relay_leg_handups", "relay_leg_attempts", "relay_evaluations",
    "relay_unstarted_legs", "relay_piece_checks", "relay_piece_check_phases",
    "relay_work_order_items", "relay_audits", "relay_test_runs", "relay_acceptance_recordings",
    "relay_series_orders", "relay_standing_lines", "relay_legs", "relay_pieces",
)


def _ensure_schemas(store) -> None:
    from engine.desk.schema import ensure as ensure_desk
    from engine.dev_roots.schema import ensure as ensure_dev_roots
    from engine.purge.schema import ensure as ensure_purge
    from engine.refusals.schema import ensure as ensure_refusals
    from engine.relay.schema import ensure as ensure_relay
    from engine.state.schema import ensure as ensure_state
    from engine.supervision.schema import ensure as ensure_supervision

    ensure_state(store)
    ensure_supervision(store)
    ensure_purge(store)
    ensure_desk(store)
    ensure_refusals(store)
    ensure_dev_roots(store)
    ensure_relay(store)


def engine_root(tmp_path, monkeypatch) -> Path:
    """Point ``OC_ENGINE_DIR`` at a private folder initialized with v2 schemas and return it."""
    from engine.store import Store

    root = Path(tmp_path) / "engine"
    root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("OC_ENGINE_DIR", str(root))
    with Store.open(root / "engine.sqlite3", create=True) as store:
        _ensure_schemas(store)
    return root


def open_store(root=None):
    """Open a private engine store with core + v2 relay schemas applied (``create=True``)."""
    from engine.store import Store

    path = Path(root) / "engine.sqlite3" if root is not None else None
    store = Store.open(path, create=True)
    _ensure_schemas(store)
    return store


def stamp_migrated(store, *, stamp: float = STAMP) -> None:
    """No-op under v2 schema (``relay_meta`` cutover gate is retired); ensures v2 schemas exist."""
    _ensure_schemas(store)


def stamp_bookkeeping(store, *, at: float = STAMP) -> None:
    """No-op under v2 schema; keeps isolated fixtures compatible without retired bookkeeping tables."""
    _ensure_schemas(store)


def delete_series(store, series: str) -> None:
    """Delete one series and every typed child row."""
    from engine.relay.schema import canon_ap

    canonical = canon_ap(series)
    with store.write("relay") as tx:
        for table in _CHILD_TABLES:
            tx.execute(f"DELETE FROM {table} WHERE series_ap = ?", (canonical,))
        tx.execute("DELETE FROM relay_series WHERE series_ap = ?", (canonical,))


def _record_list(records) -> list[dict]:
    if isinstance(records, dict):
        return [copy.deepcopy(records)]
    return [copy.deepcopy(record) for record in records]


def _epoch(value: Any, default: float = STAMP) -> float:
    if value is None or value == "fixture":
        return default
    if isinstance(value, (int, float)):
        return float(value)
    return float(R.epoch(value))


def _normalize_standing(raw) -> list[dict]:
    if not raw:
        return []
    if isinstance(raw, dict):
        return [
            {
                "line_id": line_id,
                "ordinal": int(line_id[1:]) if line_id[1:].isdigit() else idx,
                "binding": bool(val.get("binding")),
                "text": val.get("text", ""),
            }
            for idx, (line_id, val) in enumerate(sorted(raw.items()), 1)
        ]
    return [dict(item) for item in raw]


def _seed_one(store, record: dict, *, stamp: float = STAMP) -> str:
    """Seed one series dict directly through v2 ``RelayStore`` transitions."""
    from engine.relay.schema import canon_ap, normalize_role
    from engine.relay.store import RelayStore

    writer = RelayStore(store)
    series = canon_ap(record.get("series") or SERIES)
    program = canon_ap(record.get("program") or PROGRAM)
    sp = record.get("standing_prompt") or {}
    plan = record.get("plan") or {}
    plan_pieces = copy.deepcopy(plan.get("pieces") or [])
    done_set = set(record.get("done") or ())
    spills_map = record.get("spills") or {}
    pending_map = record.get("pending") or {}
    reopened_map = record.get("reopened") or {}
    for p in plan_pieces:
        pid = p["id"]
        if pid in reopened_map:
            p["state"] = "reopened"
        elif pid in done_set:
            p["state"] = "done"
        elif pid in pending_map:
            p["state"] = "handed_up"
        else:
            p.setdefault("state", "open")
        if pid in spills_map:
            p["spills"] = spills_map[pid]
        if pid in pending_map:
            p["step_up_pending"] = True
            p["step_up_reason"] = pending_map[pid]
        if pid in reopened_map:
            p["reopened_ruling_ap"] = reopened_map[pid].get("ruling")
            p["reopened_check_ap"] = reopened_map[pid].get("check")

    options = dict(record.get("options") or {})
    worktree = options.get("worktree") or "/tmp/relay-fixture-wt"
    scratch = options.get("scratch")
    fmt = int(record.get("record_format") or 3)
    state_name = record.get("state") or "running"
    if state_name not in ("running", "checking", "auditing", "audit_running", "series_done",
                          "stopped", "held", "step_up_wait", "cancelled"):
        state_name = "running"

    recordings = []
    for item in record.get("acceptance_recordings") or []:
        recordings.append(R.acceptance_columns(item) if "after_landing" in item or (
            item.get("paths") and isinstance(item["paths"][0], dict)) else item)

    writer.create_series(
        series,
        program_ap=program,
        unit_ap=record.get("unit"),
        series_num=int(record.get("n") or 1),
        clause_ap=record.get("clause"),
        first_header=record.get("first_header"),
        standing_prompt_ap=sp.get("ap") or "[ap:PROMPT]",
        standing_prompt_sha256=sp.get("sha256") or ("0" * 64),
        worktree_path=str(worktree),
        scratch_path=str(scratch) if scratch is not None else None,
        base_sha=record.get("base"),
        head_sha=record.get("head"),
        credited_head_sha=record.get("credited_head") if "credited_head" in record else record.get("head"),
        record_format=3,
        state=state_name,
        lump_with_ap=options.get("lump_with"),
        evidence_home_ap=(record.get("records") or {}).get("evidence_home"),
        options=options,
        cast=record.get("cast"),
        plan_series=plan.get("series"),
        pieces=plan_pieces,
        standing_lines=_normalize_standing(record.get("standing_lines")),
        piece_check=record.get("piece_check"),
        audit_sockets=record.get("audit_sockets"),
        initial_git=record.get("initial_git"),
        acceptance_baseline=record.get("acceptance_baselines"),
        acceptance_recordings=recordings,
        started_at=_epoch(record.get("created"), stamp),
    )

    if fmt in (1, 2):
        # Historical format-1/2 fixture rows are written directly so status/refusal tests can seed them.
        with store.write("relay") as tx:
            tx.execute("UPDATE relay_series SET record_format = ? WHERE series_ap = ?", (fmt, series))

    # Update optional series-level fields
    series_updates: dict[str, Any] = {}
    if record.get("ruling"):
        series_updates["ruling_ap"] = record["ruling"]
    if "clean" in record:
        series_updates["clean"] = bool(record["clean"])
    if record.get("series_result") is not None:
        series_updates["series_result"] = record["series_result"]
    if record.get("report"):
        series_updates["report_ap"] = record["report"]
    if record.get("report_error"):
        series_updates["report_error"] = record["report_error"]
    sg = record.get("series_git") or {}
    if sg.get("diff_stat") is not None:
        series_updates["series_git_diff_stat"] = sg["diff_stat"]
    if sg.get("files") is not None:
        series_updates["series_git_files"] = sg["files"]
    if series_updates:
        writer.update_series(series, **series_updates)
    if record.get("cancel_requested"):
        writer.request_cancel(series)
    if record.get("closing"):
        cl = record["closing"]
        writer.begin_close(series, code=int(cl.get("code", 0)), reason=cl["reason"], detail=cl.get("detail") or "")
    if record.get("prescreen_pending_run"):
        pr = record["prescreen_pending_run"]
        writer.set_prescreen_pending(series, run_id=pr["run_id"], at=_epoch(pr.get("at"), stamp))
    if record.get("prescreen") or record.get("prescreen_run"):
        prun = record.get("prescreen_run") or {}
        writer.record_prescreen(
            series,
            prescreen_ap=record.get("prescreen") or prun.get("handle"),
            open_handle=prun.get("open_handle"),
            base_sha=prun.get("base"),
            head_sha=prun.get("head"),
            summary=prun.get("summary") or prun,
            clean=record.get("clean"),
        )
    if record.get("interim_return"):
        ir = record["interim_return"]
        writer.set_interim_return(
            series,
            reason=(ir.get("outcome") or {}).get("reason") or "audit_running",
            report_ap=ir.get("report"),
            consumed=bool(ir.get("consumed")),
        )
    audit = record.get("audit") or {}
    aprog = record.get("audit_progress") or {}
    audit_updates: dict[str, Any] = {}
    if audit.get("verdict") and audit["verdict"] != "none":
        audit_updates["audit_status"] = audit["verdict"]
    if audit.get("confidence"):
        audit_updates["audit_confidence"] = audit["confidence"]
    if audit.get("socket"):
        audit_updates["audit_verdict_socket_ap"] = audit["socket"]
    if audit.get("work_order_items") is not None:
        audit_updates["audit_work_order_count"] = int(audit["work_order_items"])
    if audit.get("covered_by"):
        audit_updates["audit_covered_by_series_ap"] = audit["covered_by"]["series"]
        audit_updates["audit_covered_by_report_ap"] = audit["covered_by"]["report"]
    if record.get("deferred_audit"):
        audit_updates["audit_deferred_report_ap"] = record["deferred_audit"].get("report")
        audit_updates["audit_superseded_by_ap"] = record["deferred_audit"].get("superseded_by")
    if aprog.get("complete"):
        audit_updates["audit_complete"] = True
    if aprog.get("slots_filled"):
        audit_updates["audit_slots_filled"] = True
    if aprog.get("partial"):
        audit_updates["audit_partial_role"] = aprog["partial"]
    for role, slot in (aprog.get("slots") or {}).items():
        audit_updates[f"audit_{role}_slot_after"] = slot.get("after")
        audit_updates[f"audit_{role}_slot_done"] = bool(slot.get("done"))
    if audit_updates:
        writer.update_series_audit(series, **audit_updates)

    if record.get("step_up_unavailable"):
        su = record["step_up_unavailable"]
        with store.write("relay") as tx:
            tx.execute(
                "UPDATE relay_series SET step_up_unavailable_detail = ?, step_up_unavailable_agents_json = ? "
                "WHERE series_ap = ?",
                (su.get("detail"), json.dumps(su.get("agents") or []), series),
            )

    for order in record.get("flags") or []:
        writer.append_series_order(
            series, order_kind="flag", flag_id=order["id"], leg_num=order.get("leg"),
            status=order["status"], reason=order.get("reason"), detail=order.get("detail", ""),
            data=order.get("data"), step_up=order.get("step_up"),
        )
    for stop in record.get("stops") or []:
        writer.append_series_order(
            series, order_kind="stop", code=stop.get("code"), reason=stop.get("reason"),
            detail=stop.get("detail", ""), landing_stop=stop.get("landing_stop"),
        )
    for order in record.get("reopen_orders") or []:
        writer.append_series_order(
            series, order_kind="reopen", piece_id=order["piece"],
            ruling_ap=order.get("ruling"), check_ap=order.get("check"),
        )
    for order in record.get("ordered_hand_ups") or []:
        writer.append_series_order(
            series, order_kind="hand_up", piece_id=order["piece"],
            ruling_ap=order.get("ruling"), reason=order.get("reason"),
        )

    for leg in record.get("legs") or []:
        hdr = leg.get("header") or {}
        role = hdr.get("role") or "step-down implementer"
        status_val = leg.get("phase") or "prepared"
        leg_phase = (
            "step_up" if normalize_role(role) == "step_up_implementer"
            else "remediation" if (hdr.get("pieces") or [""])[0] in reopened_map
            else "build"
        )
        writer.open_leg(
            series,
            leg_num=int(leg["leg"]),
            phase=leg_phase,
            role=role,
            socket_ap=leg["socket"],
            session_id=leg.get("session"),
            own_sessions=leg.get("own_sessions") or (),
            agent=leg.get("agent") or ("" if status_val == "prepared" else "quick-ds41opendesign-flash"),
            assigned_pieces=hdr.get("pieces") or (),
            status=status_val,
            base_sha=record.get("base") or "",
            head_sha=(leg.get("git") or {}).get("head"),
            started_at=_epoch(leg.get("start"), stamp),
            header=hdr or None,
            agent_list=leg.get("agent_list") or (),
            attempt_num=int(leg.get("attempt_num") or 1),
            m1_message_id=leg.get("m1_message_id"),
            back_message_id=leg.get("back_message_id"),
        )
        leg_updates: dict[str, Any] = {
            "agent_index": int(leg.get("agent_index") or 0),
            "start_error": leg.get("start_error"),
            "back_counts": leg.get("back_counts") or {},
            "checks": leg.get("checks") or [],
            "observation_flags": leg.get("observation_flags") or [],
            "switches": leg.get("switches") or [],
            "ended_at": _epoch(leg["end"], stamp) if leg.get("end") else None,
        }
        if leg.get("credited") is not None:
            leg_updates["credited"] = bool(leg["credited"])
        if leg.get("landing") is not None:
            leg_updates["landing_override"] = leg["landing"]
        if leg.get("landing_stop") is not None:
            leg_updates["landing_stop"] = leg["landing_stop"]
        if leg.get("raw_addendum") is not None:
            leg_updates["raw_addendum"] = leg["raw_addendum"]
        if leg.get("resumed_after") is not None:
            leg_updates["resumed_after"] = leg["resumed_after"]
        if leg.get("has_series_result"):
            leg_updates["has_series_result"] = True
        if leg.get("destructive_ruling") is not None:
            leg_updates["destructive_ruling"] = leg["destructive_ruling"]
        if leg.get("back"):
            for k in ("check", "reason", "message", "phase", "scope"):
                if k in leg["back"]:
                    leg_updates[f"back_{k}"] = leg["back"][k]
        git = leg.get("git") or {}
        if git.get("diff_stat") is not None:
            leg_updates["git_diff_stat"] = git["diff_stat"]
        if git.get("files") is not None:
            leg_updates["git_files"] = git["files"]
        if git.get("acceptance") is not None:
            leg_updates["git_acceptance"] = git["acceptance"]
        facts = leg.get("facts") or {}
        if facts.get("refreshed_at") is not None:
            leg_updates["facts_refreshed_at"] = facts["refreshed_at"]
        if facts.get("sessions") is not None:
            leg_updates["facts_sessions"] = facts["sessions"]
        totals = facts.get("totals") or {}
        if totals.get("calls") is not None:
            leg_updates["facts_calls"] = totals["calls"]
        if totals.get("tokens") is not None:
            leg_updates["facts_tokens"] = totals["tokens"]
        if facts.get("tests") is not None:
            leg_updates["facts_tests"] = facts["tests"]
        if facts.get("last_errors") is not None:
            leg_updates["facts_last_errors"] = facts["last_errors"]
        writer.update_leg(series, int(leg["leg"]), **leg_updates)

        for idx, att in enumerate(leg.get("attempts") or [], 1):
            if att.get("status") == "imported":
                continue
            writer.record_leg_attempt(
                series, int(leg["leg"]), attempt_num=idx,
                agent=att.get("agent") or leg.get("agent") or "quick-ds41opendesign-flash",
                session_id=att.get("session"), status=att.get("status") or "running",
                exit_code=att.get("exit_code") if isinstance(att.get("exit_code"), int) else None,
                detail=att.get("detail"), started_at=_epoch(att.get("start"), stamp),
                ended_at=_epoch(att["end"], stamp) if att.get("end") else None,
            )

        handup_val = leg.get("handup") or leg.get("addendum")
        if isinstance(handup_val, dict) and handup_val.get("landing") and handup_val.get("confidence"):
            writer.record_handup(
                series, int(leg["leg"]),
                attempt=handup_val.get("submission_attempt"),
                landing=handup_val["landing"],
                confidence=handup_val["confidence"],
                flag=handup_val.get("flag") or "none",
                head_sha=git.get("head") or record.get("head"),
                base_sha=record.get("base"),
                leg_status="credited" if leg.get("credited") else "held",
                pieces_done=handup_val.get("pieces_done") or (),
                piece_open=handup_val.get("piece_open") or None,
                next_step=handup_val.get("next_step") or None,
                step_up=handup_val.get("step_up"),
                doubts=handup_val.get("doubts") or "",
                flag_detail=handup_val.get("flag_detail") or "",
                refs=handup_refs(handup_val),
            )

        evals = list(leg.get("evaluations") or [])
        if leg.get("evaluation_pending"):
            pending = leg["evaluation_pending"]
            if not any(e.get("number") == pending.get("number") for e in evals):
                evals.append({**pending, "status": "pending"})
        for ev in evals:
            res = ev.get("result") or {}
            egit = ev.get("git") or {}
            egv = egit.get("value") or {}
            efacts = ev.get("facts") or ev.get("gathered") or {}
            etotals = efacts.get("totals") or {}
            ptr = ev.get("evidence") or {}
            writer.upsert_evaluation(
                series, int(leg["leg"]), int(ev["number"]),
                status="abandoned" if ev.get("abandoned") else ev.get("status") or "completed",
                running_command=ev.get("running_command"),
                checks=ev.get("checks") or res.get("checks") or [],
                git_status=egit.get("status"), git_detail=egit.get("detail"),
                git_base_sha=egv.get("base"), git_head_sha=egv.get("head"),
                git_summary={k: v for k, v in egv.items() if k != "integrity"} if egit.get("value") is not None else None,
                git_integrity=egv.get("integrity"),
                facts_refreshed_at=efacts.get("refreshed_at"), facts_sessions=efacts.get("sessions"),
                facts_calls=etotals.get("calls"), facts_tokens=etotals.get("tokens"),
                facts_tests=efacts.get("tests"), facts_last_errors=efacts.get("last_errors"),
                facts_claims=efacts.get("claims"), facts_done_when_items=efacts.get("done_when_items"),
                result_action=res.get("action"), result_reason=res.get("reason"),
                result_detail=res.get("detail"), result_complete=bool(res.get("complete")),
                result_causes=res.get("causes") or [], result_flags=res.get("flags") or [],
                addendum=ev.get("addendum"), raw_addendum=ev.get("raw_addendum"),
                pub_key=ptr.get("key"), evidence_handle=ptr.get("handle"),
                evidence_file=ptr.get("file"), evidence_json_path=ptr.get("json_path"),
                evidence_bytes=ptr.get("bytes"), evidence_sha256=ptr.get("sha256"),
                summary_written=bool(ev.get("written")), credited=bool(ev.get("credited")),
                abandoned=bool(ev.get("abandoned")),
            )

    for disp, field_name in (("unstarted", "unstarted_legs"), ("step_up_deferred", "unstarted_step_ups")):
        for seq, item in enumerate(record.get(field_name) or [], 1):
            hdr = item.get("header") or {}
            with store.write("relay") as tx:
                tx.execute(
                    "INSERT INTO relay_unstarted_legs(series_ap, seq, leg_num, disposition, role, socket_ap, "
                    "header_json, agent_list_json, attempts_json, start_error, recorded_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        series, seq + (1000 if disp == "step_up_deferred" else 0),
                        int(item.get("leg") or 1), disp,
                        normalize_role(hdr.get("role") or "step-down implementer"),
                        item["socket"], json.dumps(hdr),
                        json.dumps(item.get("agent_list") or []),
                        json.dumps(item.get("attempts") or []),
                        item.get("start_error"), stamp,
                    ),
                )

    for pc in record.get("piece_checks") or []:
        writer.open_piece_check(
            series,
            check_id=pc["id"],
            piece_id=pc["piece"],
            leg_num=int(pc["leg"]),
            phase=pc.get("phase") or "prepared",
            socket_ap=pc.get("socket"),
            session_id=pc.get("session"),
            agent=pc.get("agent"),
            check_num=int(pc.get("number") or 1),
            evaluation_num=pc.get("evaluation"),
            kind=pc.get("kind") or "build",
            reason=pc.get("reason"),
            pins=pc.get("pins"),
            attempt_num=int(pc.get("attempt_num") or 1),
            m1_message_id=pc.get("m1_message_id"),
            back_message_id=pc.get("back_message_id"),
        )
        pc_updates: dict[str, Any] = {
            "attempts": pc.get("attempts") or [],
            "application_ap": pc.get("application"),
            "action": pc.get("action"),
            "problem": pc.get("problem"),
            "not_applied_reason": pc.get("not_applied"),
            "verdict_line": pc.get("line"),
            "findings_text": pc.get("findings"),
            "restarted": bool(pc.get("restarted")),
            "followup_sent": bool(pc.get("followup_sent")),
        }
        if pc.get("verdict"):
            v = pc["verdict"]
            pc_updates["verdict"] = v["verdict"] if isinstance(v, dict) else v
            if isinstance(v, dict) and v.get("reason") is not None:
                pc_updates["verdict_reason"] = v["reason"]
        if pc.get("landed"):
            pc_updates["landed_session_id"] = pc["landed"].get("session")
            pc_updates["landed_at"] = _epoch(pc["landed"].get("at"), stamp)
        writer.update_piece_check(series, pc["id"], **pc_updates)

    if record.get("piece_check_phase"):
        ph = record["piece_check_phase"]
        st = ph.get("stop") or {}
        writer.set_piece_check_phase(
            series,
            active=bool(ph.get("active")),
            leg_num=ph.get("leg"),
            evaluation_num=ph.get("evaluation"),
            queue=ph.get("queue") or (),
            reasons=ph.get("reasons") or {},
            current_check_id=ph.get("current"),
            resolved=ph.get("resolved") or (),
            cause_detail=ph.get("cause_detail"),
            stop_reason=st.get("reason"),
            stop_detail=st.get("problem"),
            stop_landing_stop=st.get("landing_stop"),
            stop_note=st.get("note"),
            transitioned=bool(ph.get("transitioned")),
            note=ph.get("note"),
        )

    for role in ("finder", "adjudicator"):
        arun = aprog.get(role)
        if not isinstance(arun, dict):
            continue
        aid = arun.get("id") or role
        sock = (record.get("audit_sockets") or {}).get(role) or "[ap:AUDIT]"
        writer.open_audit(
            series, audit_id=aid, role=role, socket_ap=sock,
            session_id=arun.get("session"), finder_state=arun.get("finder_state"),
            started_at=_epoch(arun.get("start"), stamp),
            attempt_num=int(arun.get("attempt_num") or 1),
            m1_message_id=arun.get("m1_message_id"),
            back_message_id=arun.get("back_message_id"),
        )
        writer.update_audit_slot(
            series, aid, slot_phase=arun.get("phase") or "prepared",
            slot_filled=bool(aprog.get("slots_filled")),
            session_id=arun.get("session"), agent=arun.get("agent"),
            detail=arun.get("detail"),
            finished_at=_epoch(arun["end"], stamp) if arun.get("end") else None,
        )
        if arun.get("verdict"):
            writer.record_audit_verdict(
                series, aid, verdict=arun["verdict"],
                confidence=arun.get("confidence") or "high",
                verdict_ap=arun.get("verdict_ap"),
                work_order_items=arun.get("work_order_items") or (),
            )

    if record.get("outcome"):
        out = record["outcome"]
        writer.finish_series(
            series,
            state=state_name if state_name in ("series_done", "stopped", "held", "step_up_wait", "cancelled") else (
                "series_done" if int(out.get("code", 0)) == 0 else "stopped"),
            outcome_code=int(out.get("code", 0)),
            outcome_reason=out["reason"],
            outcome_detail=out.get("detail") or "",
            outcome_landing_stop=out.get("landing_stop"),
            report_ap=record.get("report"),
            report_error=record.get("report_error"),
            finished_at=_epoch(record.get("ended"), stamp),
        )
    return series


def seed_records(store, *records, stamp: float = STAMP) -> list[str]:
    """Seed one or more series records directly through v2 ``RelayStore``; parents first."""
    from engine.relay.schema import canon_ap

    if len(records) == 1 and isinstance(records[0], (list, tuple)):
        records = tuple(records[0])
    items = _record_list(records)
    # Order lump predecessors before their children.
    by_ap = {canon_ap(item.get("series") or SERIES): item for item in items}
    ordered: list[dict] = []
    seen: set[str] = set()

    def visit(ap: str) -> None:
        if ap in seen or ap not in by_ap:
            return
        seen.add(ap)
        parent = (by_ap[ap].get("options") or {}).get("lump_with")
        if parent:
            visit(canon_ap(parent))
        ordered.append(by_ap[ap])

    for ap in list(by_ap):
        visit(ap)

    for item in reversed(ordered):
        delete_series(store, item.get("series") or SERIES)
    return [_seed_one(store, item, stamp=stamp) for item in ordered]


def read_view(store, series: str = SERIES) -> dict:
    """The one transient working view production projects from typed v2 rows."""
    return R.read_series(series, store=store)


def legacy_record(view: dict) -> dict:
    """Project a live read view back into the seed dict shape for synthetic multi-leg fixtures."""
    record = {key: copy.deepcopy(value) for key, value in view.items()
              if key not in ("_piece_rows", "revision", "lumped_records", "test_runs", "_store_path")}
    record["version"] = view.get("revision")
    standing = view.get("standing_lines")
    if isinstance(standing, dict):
        record["standing_lines"] = _normalize_standing(standing)
    run = record.get("prescreen_run")
    if isinstance(run, dict):
        record["prescreen_run"] = {**copy.deepcopy(run), "summary": copy.deepcopy(run)}
    legs = []
    for leg in record.get("legs") or []:
        item = copy.deepcopy(leg)
        if item.get("handup") and "addendum" not in item:
            item["addendum"] = copy.deepcopy(item["handup"])
        legs.append(item)
    record["legs"] = legs
    return record


class RelayFixture:
    """A real ``RelayRun`` plus test-only v2 seeding helpers."""

    def __init__(self, series: str = SERIES, *, root=None):
        from engine.relay.store import RelayStore

        self.series = f"[ap:{R.series_core(series)}]"
        self._store = open_store(root)
        self.run = R.RelayRun(self.series, store=self._store)
        self.writer = RelayStore(self._store)
        self.store = self._store

    @property
    def program(self) -> str:
        return PROGRAM

    def read(self) -> dict:
        return self.run.read()

    def exists(self) -> bool:
        from engine.relay.store import RelayStore

        return RelayStore.get_series(self.store, self.series) is not None

    def snapshot(self) -> dict:
        from engine.relay.store import RelayStore

        return RelayStore.load_series_snapshot(self.store, self.series)

    def close(self) -> None:
        self.store.close()

    def seed(self, *records, stamp: float = STAMP):
        items = _record_list(records or ())
        for item in items:
            item.setdefault("series", self.series)
        seed_records(self.store, items, stamp=stamp)
        return self

    def seed_view(self, view: dict | None = None, *, stamp: float = STAMP):
        seed_records(self.store, legacy_record(view or self.read()), stamp=stamp)
        return self

    def reset(self):
        delete_series(self.store, self.series)
        return self

    def set_ruling(self, ruling: str) -> None:
        self.writer.update_series(self.series, ruling_ap=ruling)

    def set_cancel(self, value: bool = True) -> None:
        if value:
            self.writer.request_cancel(self.series)
        else:
            with self.store.write("relay") as tx:
                tx.execute("UPDATE relay_series SET cancel_requested = 0 WHERE series_ap = ?", (self.series,))

    def _series_sql(self, **values) -> None:
        assignments = ", ".join(f"{column} = ?" for column in values)
        with self.store.write("relay") as tx:
            tx.execute(f"UPDATE relay_series SET {assignments} WHERE series_ap = ?",
                       (*values.values(), self.series))

    def set_worktree(self, path) -> None:
        self._series_sql(worktree_path=str(path))

    def set_base(self, sha) -> None:
        self._series_sql(base_sha=sha)

    def set_record_format(self, value: int) -> None:
        self._series_sql(record_format=int(value))

    def set_audit(self, *, verdict=None, confidence=None, socket=None, work_order_items=None,
                  covered_by=None) -> None:
        values: dict[str, Any] = {}
        if verdict is not None:
            values["audit_status"] = verdict
        if confidence is not None:
            values["audit_confidence"] = confidence
        if socket is not None:
            values["audit_verdict_socket_ap"] = socket
        if work_order_items is not None:
            values["audit_work_order_count"] = work_order_items
        if covered_by is not None:
            values["audit_covered_by_series_ap"] = covered_by[0]
            values["audit_covered_by_report_ap"] = covered_by[1]
        self.writer.update_series_audit(self.series, **values)

    def set_interim_return(self, reason: str = "audit_running", report=None, consumed: bool = False) -> None:
        self.writer.set_interim_return(self.series, reason=reason, report_ap=report, consumed=consumed)

    def clear_interim_return(self) -> None:
        self._series_sql(interim_outcome_reason=None, interim_report_ap=None, interim_consumed=0)

    def set_deferred_audit(self, report, superseded_by=None) -> None:
        self.writer.update_series_audit(self.series, audit_deferred_flag=True, audit_deferred_report_ap=report,
                                        audit_superseded_by_ap=superseded_by)

    def append_order(self, kind: str, *, piece=None, ruling=None, check=None, reason=None) -> None:
        self.writer.append_series_order(self.series, order_kind=kind, piece_id=piece, ruling_ap=ruling,
                                        check_ap=check, reason=reason)

    def record_acceptance(self, *, kind: str, paths, before=None, after=None, head=None, ruling_ap=None,
                          after_landing=None) -> None:
        leg_num, evaluation_num = after_landing if after_landing else (None, None)
        self.writer.record_acceptance(self.series, kind=kind, paths=paths, before=before, after=after,
                                      head_sha=head, ruling_ap=ruling_ap, after_leg_num=leg_num,
                                      after_evaluation_num=evaluation_num)

    def hand_up(self, piece: str, reason: str = "", *, ruling=None) -> None:
        self.writer.update_piece(self.series, piece, state="handed_up", step_up_pending=True,
                                 step_up_reason=reason)
        if ruling:
            self.append_order("hand_up", piece=piece, ruling=ruling, reason=reason)

    def seed_unstarted_step_up(self, *, leg_num: int, socket: str, header: dict, reason: str = "") -> None:
        from engine.relay.schema import normalize_role

        with self.store.write("relay") as tx:
            tx.execute(
                "INSERT INTO relay_unstarted_legs(series_ap, seq, leg_num, disposition, role, socket_ap, "
                "header_json, agent_list_json, attempts_json, start_error, recorded_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (self.series, 1, int(leg_num), "step_up_deferred",
                 normalize_role(header.get("role") or "step-up implementer"), socket,
                 json.dumps(header), "[]", "[]", reason or None, STAMP),
            )

    def arm_piece_check(self, ruling: str) -> None:
        self._series_sql(piece_check_armed=1, piece_check_ruling_ap=ruling)

    def seed_piece_check(self, record: dict) -> None:
        self.writer.open_piece_check(
            self.series, check_id=record["id"], piece_id=record["piece"], leg_num=record["leg"],
            phase=record.get("phase", "applied"), socket_ap=record.get("socket"), session_id=record.get("session"),
            evaluation_num=record.get("evaluation"), check_num=record.get("number", 1), kind=record.get("kind", "build"))
        self.writer.submit_piece_check(self.series, record["id"], verdict=record["verdict"]["verdict"],
                                       phase=record.get("phase", "applied"),
                                       verdict_reason=record["verdict"].get("reason"))
        self.writer.update_piece_check(
            self.series, record["id"], attempts=record.get("attempts", ()),
            application_ap=record.get("application"), action=record.get("action"))

    def complete_evaluation(self, leg_num: int, number: int) -> None:
        self.writer.upsert_evaluation(self.series, leg_num, number, status="completed")

    def set_evaluation_result(self, leg_num: int, number: int, *, action=None, reason=None, detail=None,
                              complete=None, causes=None, flags=None) -> None:
        values = {"result_action": action, "result_reason": reason, "result_detail": detail,
                  "result_complete": None if complete is None else int(bool(complete))}
        if causes is not None:
            values["result_causes"] = causes
        if flags is not None:
            values["result_flags"] = flags
        self.writer.upsert_evaluation(self.series, leg_num, number, **values)


def handup_refs(value: dict) -> list[dict]:
    """One fixture addendum's declarations as the writer's typed refs."""
    refs: list[dict] = []
    for entry in value.get("stale") or []:
        identifier, separator, detail = str(entry).partition(":")
        refs.append({"ref_kind": "stale_line",
                     "line_id": identifier.strip() if separator and identifier.strip() else None,
                     "detail": detail.strip() if separator and detail.strip() else str(entry)})
    for entry in value.get("departures") or []:
        identifier, separator, detail = str(entry).partition(":")
        refs.append({"ref_kind": "departure",
                     "piece_id": identifier.strip() if separator and identifier.strip() else None,
                     "detail": detail.strip() if separator and detail.strip() else str(entry)})
    for entry in value.get("done_when_unsure") or []:
        refs.append({"ref_kind": "done_when_unsure", "detail": str(entry)})
    for entry in value.get("new_facts") or []:
        refs.append({"ref_kind": "new_fact", "detail": str(entry)})
    for entry in value.get("dead_ends") or []:
        refs.append({"ref_kind": "dead_end", "detail": str(entry)})
    return refs


def submit_handup(series, leg_num: int, value: dict, head, *, attempt: int | None = None,
                  base=None, leg_status: str = "held"):
    """Submit one fixture worker landing through ``RelayStore.record_handup``."""
    runner = series if isinstance(series, RelayFixture) else None
    run = runner.run if runner is not None else (series if isinstance(series, R.RelayRun) else R.RelayRun(series))
    view = run.read()
    leg = next((row for row in view["legs"] if row["leg"] == leg_num), None)
    if leg is None:
        raise AssertionError(f"fixture hand-up for a leg that does not exist: {leg_num}")
    return run.writer.record_handup(
        run.series, leg_num, attempt=attempt, landing=value["landing"], confidence=value["confidence"],
        flag=value.get("flag") or "none", head_sha=head,
        base_sha=base if base is not None else (leg.get("base_sha") or view.get("base")),
        leg_status=leg_status, pieces_done=value.get("pieces_done") or (),
        piece_open=value.get("piece_open") or None, next_step=value.get("next_step") or None,
        step_up=value.get("step_up"), doubts=value.get("doubts", ""), flag_detail=value.get("flag_detail", ""),
        refs=handup_refs(value))


@pytest.fixture
def relay_engine(tmp_path, monkeypatch):
    """A private v2 engine store path plus ``OC_ENGINE_DIR`` for the test."""
    return engine_root(tmp_path, monkeypatch)
