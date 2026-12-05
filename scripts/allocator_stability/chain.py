"""Extend Leg 25's pure decision chain and Leg 26's fleet probe.

No perform_look call, live reader, action sender or allocator-state writer is
used. The notice collector runs with a journal stub so its actual settlement
rules can be measured without delivering anything.
"""
from __future__ import annotations

import copy
import importlib
import inspect
import os
from pathlib import Path
import sys
import time
import traceback

from .frozen import (canonical, compiled_programs, digest, dump, load, number,
                     perturb, reconstruct_prices, reconstruct_running,
                     reconstruct_state, refresh_observations, restore_observed_debits)
from .metrics import boundary_facts, pause_counts

_LOOP = _PLAN = _COMPILER = _COCKPIT = None
_OUTPUT = None


def forbidden(*args, **kwargs):
    raise RuntimeError("An external call is forbidden in the read-only stability replay")


def _inside(path, root):
    try:
        Path(path).resolve().relative_to(root)
        return True
    except (TypeError, ValueError):
        return False


def install_guard(loop, root):
    """Enforce the task's actual no-action and isolated-output boundaries."""
    root = Path(root).resolve()
    loop._launch = forbidden
    loop.atomic_json = forbidden
    loop.state_dir = lambda: root / "state"
    for name in ("read_live", "read_telemetry", "read_priced_history", "perform_look",
                 "main_run", "timer", "read_statements"):
        if hasattr(loop, name):
            setattr(loop, name, forbidden)

    def audit(event, args):
        if event in {"socket.connect", "socket.bind", "subprocess.Popen", "os.system",
                     "os.exec", "os.posix_spawn"}:
            forbidden()
        paths = ()
        if event == "open" and not isinstance(args[0], int):
            mode, flags = args[1], args[2]
            writing = (isinstance(mode, str) and any(c in mode for c in "wax+"))
            writing = writing or isinstance(flags, int) and flags & (
                os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)
            if writing:
                paths = (args[0],)
        elif event in {"os.mkdir", "os.remove", "os.rmdir", "os.rename", "os.link",
                       "os.symlink", "os.chmod", "os.truncate"}:
            paths = args[:2] if event in {"os.rename", "os.link", "os.symlink"} else args[:1]
        for path in paths:
            if not _inside(path, root):
                raise RuntimeError(f"A replay write outside its isolated output is forbidden: {path}")

    sys.addaudithook(audit)


def journal_stub(record, path, action, *, execute):
    if execute and action.get("kind") != "manager_notice":
        forbidden()
    # The real notice state remembers attempted sets, including failed sends.
    # Never manufacture a successful receipt to drive that state.
    action["simulated"] = True
    action["attempted_live"] = False
    if execute:
        action["result"] = {"exit_code": None, "error": "Replay only; no send was attempted"}
        action["receipt"] = {"delivery_state": "not sent", "simulated": True}
    record.setdefault("actions", []).append(copy.deepcopy(action))


def initialize_worker(modules, output):
    global _LOOP, _PLAN, _COMPILER, _COCKPIT, _OUTPUT
    sys.dont_write_bytecode = True
    modules = Path(modules).resolve()
    sys.path.insert(0, str(modules))
    _LOOP = importlib.import_module("oc_allocator_loop")
    _PLAN = importlib.import_module("oc_allocator_plan")
    _COMPILER = importlib.import_module("oc_allocator_compile")
    _COCKPIT = importlib.import_module("oc_allocator_cockpit")
    for module in (_LOOP, _PLAN, _COMPILER, _COCKPIT):
        if Path(module.__file__).resolve().parent != modules:
            raise RuntimeError(f"The replay imported an unpinned module: {module.__file__}")
    _OUTPUT = Path(output).resolve()
    install_guard(_LOOP, _OUTPUT)
    _LOOP.record_action = journal_stub


def adapted_call(fn, **kwargs):
    params = inspect.signature(fn).parameters
    if any(p.kind == p.VAR_KEYWORD for p in params.values()):
        return fn(**kwargs)
    return fn(**{name: value for name, value in kwargs.items() if name in params})


def prepare(record, state, first, demand_mode, demand_bundle, new_keys=()):
    """Leg 25's two joins and credit update, with fresh rules and whole-state carry."""
    loop = _LOOP
    captured = record["problem"]
    now = captured["now"]
    compiled = compiled_programs(record, _COMPILER.LANGUAGE)
    running = reconstruct_running(captured, record)
    prices = reconstruct_prices(captured, record, running)
    # Standing commitments are a derived join output. Rebuild them with the
    # pinned code, especially when the clock changes the first-period length.
    prices.pop("committed_p90", None)
    prices.pop("committed_p90_label", None)
    for p in prices["programs"].values():
        p.pop("committed_p90", None)
    if demand_mode == "off":
        for p in compiled["programs"]:
            p.pop("demand", None)
    else:
        if not hasattr(importlib.import_module("oc_allocator_demand"), "adapt"):
            raise RuntimeError("The pinned commit has no demand adapter")
        blocks = demand_bundle.get("compiled", {})
        for p in compiled["programs"]:
            if p["key"] in blocks:
                p["demand"] = copy.deepcopy(blocks[p["key"]])
        reports = demand_bundle.get("reports", {})
        prices["demand"] = copy.deepcopy(reports.get(record["_tag"], {}))
        missing = [p["key"] for p in compiled["programs"]
                   if p.get("demand") and p["key"] not in prices["demand"]]
        if missing:
            raise RuntimeError("Missing frozen A1 demand reports for: " + ", ".join(missing))
    initial = loop.build_problem(captured["windows"], compiled, prices, state, now)
    restore_observed_debits(initial, captured, prices["spend"])
    # The first recorded credit is already post-debit. Do not debit it twice.
    seed_keys = {p["key"] for p in initial["programs"]} if first else set(new_keys)
    if seed_keys:
        for p in initial["programs"]:
            if p["key"] not in seed_keys:
                continue
            saved = state["programs"][p["key"]]
            for w in initial["windows"]:
                if loop.scoped_window(w) or w["account"] not in loop.program_accounts(p, initial["windows"]):
                    continue
                rate = loop.line_rate(w, now, initial["language"]["defaults"]["aim"])
                if rate is None:
                    continue
                pace = p["share"] * max(0.0, rate)
                wid = w["id"]
                saved.setdefault("credit_rates", {})[wid] = pace
                saved.setdefault("credit_resets", {})[wid] = w.get("resets_at")
                saved.setdefault("credit_units", {})[wid] = saved.get("credit_hours", {}).get(wid, 0) * pace
                saved.setdefault("line_credit_units", {})[wid] = saved.get("line_credit_hours", {}).get(wid, 0) * pace
    if not first:
        debit_problem = {**initial, "programs": [p for p in initial["programs"] if p["key"] not in seed_keys]}
        adapted_call(loop.update_credits, problem=debit_problem, state=state, spend=prices["spend"],
                     since=state.get("last_look_at", now))
    # Credit is post-debit at a program's first appearance, but the separate
    # declared-cap accumulator still needs that appearance's observed debit.
    for key, amounts in prices["spend"].items():
        saved = state["programs"].setdefault(key, {})
        for wid, value in amounts.items():
            if number(value):
                saved.setdefault("cap_spend", {})[wid] = (
                    saved.setdefault("cap_spend", {}).get(wid, 0) + value)
    problem = loop.build_problem(captured["windows"], compiled, prices, state, now)
    restore_observed_debits(problem, captured, prices["spend"])
    for p in problem["programs"]:
        p["can_act"] = False
    hard = set()
    loop.apply_rules(problem, state, hard_accounts=hard)
    loop.apply_login_stands(problem, state, running)
    return problem, compiled, running, hard


def probe_routes(problem, allocation):
    """Leg 26's witness generator; a negative is explicitly not a proof."""
    results = []
    for row in allocation.get("programs", []):
        if row.get("state") not in {"paused", "waiting"} or row.get("lines", 0) > 0:
            continue
        p = next((p for p in problem["programs"] if p["key"] == row["key"]), None)
        if p is None:
            continue
        probe = {"key": p["key"], "words": p.get("words"), "status": "undecided",
                 "method": "Leg 26 fill candidate; not an exhaustive feasibility proof"}
        if (p.get("hold") or p.get("state") not in {"running", "paused"} or
                (p.get("rule") or {}).get("pause") == "cap" or
                (row.get("wait") or {}).get("reason") == "cap"):
            probe["status"] = "excluded"
            probe["why"] = "A hold, halt, queue state or declared cap is not an open-route pause"
            results.append(probe)
            continue
        working = copy.deepcopy(problem)
        target = next(p for p in working["programs"] if p["key"] == row["key"])
        for field in ("pause", "until", "account"):
            target.setdefault("rule", {}).pop(field, None)
        target["state"], target["wait"] = "running", None
        try:
            filled = _LOOP.fill_program(working, target, _LOOP.FillRoom(working))
            positive = filled.get("state") in {"running", "starting"} and filled.get("lines", 0) > 0
            probe.update(status="candidate" if positive else "undecided", candidate=filled,
                         qualification="Other programs use captured standing work, not final ranked reservations")
        except Exception as exc:
            probe["error"] = f"{type(exc).__name__}: {exc}"
        results.append(probe)
    return results


def _whole_look_fallback(answer, native=()):
    """True when the chosen allocation fell back from the native solver."""
    if answer.get("decider") == "solver":
        return False
    solver = answer.get("solver")
    if isinstance(solver, dict) and isinstance(solver.get("fallback"), bool):
        return solver["fallback"]
    if native:
        return any(not item.get("allocation") for item in native)
    return answer.get("decider") in {"greedy", "last"}


def execute(task):
    """One original or independent fork, using only pinned pure allocator owners."""
    loop, plan = _LOOP, _PLAN
    tag, kind = task["tag"], task["kind"]
    destination = _OUTPUT / "runs" / tag / kind
    started = time.perf_counter()
    native = []
    original_solve = plan.solve
    result = {"tag": tag, "variant": kind, "status": "error"}
    try:
        source = load(task["record"])
        source["_tag"] = tag
        record, delta = perturb(source, kind, task["meter"], task["program"])
        state = copy.deepcopy(task["state"])
        state.update(mode="dry_run", frozen=False, acting_on=[])
        new_keys = refresh_observations(state, record["problem"], record)
        state_in = copy.deepcopy(state)
        dump(destination / "state-in.json", state_in)
        prepare_at = time.perf_counter()
        problem, compiled, running, hard = prepare(
            record, state, task["first"], task["demand"], task.get("demand_bundle") or {},
            new_keys=new_keys)
        prepared_at = time.perf_counter()

        def traced_solve(p, **kwargs):
            call = len(native)
            begin = time.perf_counter()
            try:
                answer = original_solve(p, **kwargs)
            except Exception as exc:
                native.append({"call": call, "status": "native error",
                               "error": f"{type(exc).__name__}: {exc}",
                               "seconds": time.perf_counter() - begin})
                raise
            solver = answer.get("solver") or {}
            native.append({
                "call": call, "status": answer.get("status", solver.get("status", "allocation")),
                "allocation": answer.get("schema") == "seat-allocation/2",
                "required_accepted": solver.get("required_criteria_accepted"),
                "whole_line_best_found": solver.get("whole_line_best_found"),
                "stage": answer.get("stage"), "detail": answer.get("detail"),
                "seconds": time.perf_counter() - begin,
                # Diagnostic attributes are outside canonical allocator bytes.
                # Keep phase clocks so WO-1's tie budget can be measured.
                "solver_timings": copy.deepcopy(getattr(answer, "timings", {})),
                "time_limit": kwargs.get("time_limit"),
                "stage_proofs": answer.get("stage_proofs", solver.get("stage_proofs")),
                "forced_activity_yields": copy.deepcopy(solver.get("forced_activity_yields") or {}),
                "plan_room_rounding": copy.deepcopy(solver.get("plan_room_rounding") or {}),
                "candidate_requirements": [
                    {"key": q["key"], "words": q.get("words"), "state": q.get("state"),
                     "rule": copy.deepcopy(q.get("rule") or {}),
                     "hold_lines": q.get("hold_lines")}
                    for q in p["programs"] if (q.get("rule") or {}).get("lines", 0) > 0],
            })
            dump(destination / f"native-{call}.json", answer)
            return answer

        plan.solve = traced_solve
        fresh = {}
        last = copy.deepcopy(task.get("last") or {})
        answer = adapted_call(loop.decide, problem=problem, last=last.get("allocation"),
                              fresh_logins=fresh)
        solved_at = time.perf_counter()
        native_accepted = copy.deepcopy(answer)
        answer["mode"] = "dry_run"
        answer.setdefault("notes", [])
        answer.setdefault("needs_you", [])
        preferred = copy.deepcopy(answer)
        for row in answer["programs"]:
            p = next(p for p in problem["programs"] if p["key"] == row["key"])
            forecast = answer.get("solver", {}).get("forecasts", {}).get(p["key"]) or []
            adapted_call(loop.keep_stable, row=row, p=p, cfg=problem["language"]["defaults"],
                         now=problem["now"], windows=problem["windows"],
                         period0=forecast[0] if forecast else None)
        adapted_call(loop.enforce_seat_caps, problem=problem, allocation=answer,
                     preferred=preferred, fresh_logins=fresh)
        final = {"look": problem["now"], "allocation": answer, "actions": [],
                 "problem": problem, "programs": compiled, "fresh_logins": fresh}
        adapted_call(loop.perform_login_switches, record=final, path=destination / "unused.json",
                     problem=problem, running=running, state=state, history=[],
                     last=last, fresh_logins=fresh, hard=hard)
        # N2 (c667b168) made the live-session inputs keyword-only; adapted_call
        # passes them to newer pins and drops them for older ones, as perform_look does.
        adapted_call(loop.perform_overhead_notices, record=final, path=destination / "unused.json",
                     problem=problem, history=[], last=last, running=running, state=state,
                     compiled_roots={p["key"]: p.get("program") for p in compiled["programs"]})
        adapted_call(loop.flush_manager_notices, record=final, path=destination / "unused.json",
                     state=state, history=[])
        final["settled_recommendations"] = copy.deepcopy(
            (state.get("last_manager_notice") or {}).get("recommendations") or {})
        # Dry-run proposals are never copied into observed serving state.
        for p in problem["programs"]:
            state["programs"][p["key"]]["extras_rates"] = {}
        state.update(last_allocation=str(destination / "record.json"), last_look_at=problem["now"])
        rendered = _COCKPIT.render(answer, state, compiled)
        (destination / "cockpit.txt").write_text(rendered, encoding="utf-8")
        pauses = pause_counts(problem, answer)
        probes = probe_routes(problem, answer)
        eligible_keys = {p["key"] for p in pauses["eligible_fundable_probes"]}
        for probe in probes:
            if probe["key"] not in eligible_keys:
                probe["status"] = "excluded"
        from .oracle import check_answer
        oracle = check_answer(problem, native_accepted, plan)
        material = ("state", "lines", "seats", "role_seats", "audit_level", "logins")
        before = {r["key"]: {k: r.get(k) for k in material}
                  for r in native_accepted.get("programs", [])}
        after = {r["key"]: {k: r.get(k) for k in material} for r in answer["programs"]}
        if canonical(before) == canonical(after):
            final_oracle = {"status": "same placement as native answer", "check": oracle}
        else:
            final_oracle = {
                "status": "undecided",
                "why": "The wrapper changed placement; old native seat-hour forecasts do not certify the final rows",
                "changed_programs": sorted(k for k in before.keys() | after.keys()
                                           if canonical(before.get(k)) != canonical(after.get(k))),
            }
        fallback = _whole_look_fallback(answer, native)
        result.update(
            status="completed", now=problem["now"], delta=delta,
            source_problem_hash=digest(source["problem"]), problem_hash=digest(problem),
            input_problem=source["problem"], problem=problem, record=final,
            native=native, state_in_hash=digest(state_in), state_out_hash=digest(state),
            state_out=state, pauses=pauses, route_probes=probes,
            confirmed_fundable_pauses=0,
            candidate_fundable_pauses=sum(p["status"] == "candidate" for p in probes),
            unresolved_paused_programs=sum(p["status"] in {"candidate", "undecided"} for p in probes),
            pause_measurement="Candidate generation only; no exhaustive ranked feasibility oracle exists",
            whole_look_fallback=fallback, decider=answer.get("decider"),
            forced_activity_yields=copy.deepcopy((native_accepted.get("solver") or {}).get(
                "forced_activity_yields") or {}),
            plan_room_rounding=copy.deepcopy((native_accepted.get("solver") or {}).get(
                "plan_room_rounding") or {}),
            fallback_attribution=("undecided" if fallback else "not applicable"),
            oracle=oracle, final_oracle=final_oracle,
            boundaries=boundary_facts(problem, final),
            timings={"prepare": prepared_at - prepare_at, "decide": solved_at - prepared_at,
                     "total": time.perf_counter() - started},
            solve_budget=problem["language"]["defaults"].get("solve_seconds"),
        )
        dump(destination / "problem.json", problem)
        dump(destination / "record.json", final)
        dump(destination / "state-out.json", state)
    except Exception as exc:
        result.update(error=f"{type(exc).__name__}: {exc}", traceback=traceback.format_exc(),
                      native=native, seconds=time.perf_counter() - started)
    finally:
        plan.solve = original_solve
    dump(destination / "result.json", result)
    return result


def captured_control(task):
    """Rebuild native matrices from captured JSON through the pinned solve owner.

    The JSON is a seat-allocation-problem/2 input, NOT a serialized LP/MIP
    matrix. solve -> _stage -> _build_model executes the pin's own forced-floor
    yield logic in both stages. Old apply_rules outputs remain captured inputs.
    """
    tag = task["tag"]
    destination = _OUTPUT / "controls" / tag
    begin = time.perf_counter()
    result = {"tag": tag, "variant": "captured_control", "status": "error"}
    try:
        source = load(task["record"])
        problem = copy.deepcopy(source["problem"])
        problem["language"] = copy.deepcopy(_COMPILER.LANGUAGE)
        seconds = problem["language"]["defaults"]["solve_seconds"]
        answer = _PLAN.solve(problem, time_limit=seconds)
        solver = answer.get("solver") or {}
        result.update(
            status="completed", allocation=answer.get("schema") == "seat-allocation/2",
            native_status=answer.get("status", solver.get("status")),
            stage=answer.get("stage"), detail=answer.get("detail"),
            problem_hash=digest(problem), captured_problem_hash=digest(source["problem"]),
            forced_activity_yields=solver.get("forced_activity_yields") or {},
            room_rounding=solver.get("room_rounding") or solver.get("plan_room_rounding") or {},
            stage_proofs=answer.get("stage_proofs", solver.get("stage_proofs")),
            seconds=time.perf_counter() - begin,
            method="Captured JSON input; native matrices and forced-activity yield rebuilt at the pin",
            demand_basis="Captured inputs only; the demand bundle is not applied to this diagnostic control",
        )
        dump(destination / "problem.json", problem)
        dump(destination / "answer.json", answer)
    except Exception as exc:
        result.update(error=f"{type(exc).__name__}: {exc}", traceback=traceback.format_exc(),
                      seconds=time.perf_counter() - begin)
    dump(destination / "result.json", result)
    return result
