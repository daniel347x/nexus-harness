#!/usr/bin/env python3
"""One command: freeze saved looks, pin allocator code and replay without acting."""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
import copy
from datetime import datetime, timezone
import io
import json
import multiprocessing
from pathlib import Path
import subprocess
import sys
import tarfile
import time

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from allocator_stability.chain import captured_control, execute, initialize_worker
from allocator_stability.frozen import (canonical, digest, dump, file_hash, load,
                                        number, reconstruct_state)
from allocator_stability.metrics import (boundary_difference, compare_decisions,
                                         input_drift, pause_counts, reversals)

VARIANTS = ("meter_plus", "meter_minus", "clock_plus", "clock_minus", "spend_plus")


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], timeout=120)


def freeze(args):
    out = Path(args.out).resolve()
    looks = Path(args.looks).expanduser().resolve()
    live = (Path.home() / ".local/state/opencode-companion/allocator").resolve()
    if out == live or live in out.parents or out == looks or looks in out.parents:
        raise ValueError("Replay output must be isolated from live allocator state and saved inputs")
    out.mkdir(parents=True, exist_ok=True)
    commit = git(args.repo, "rev-parse", args.commit + "^{commit}").decode().strip()
    tree = git(args.repo, "rev-parse", commit + "^{tree}").decode().strip()
    tracked = set(git(args.repo, "ls-tree", "-d", "--name-only", commit).decode().splitlines())
    source_paths = [p for p in ("scripts", "config", "packages", "agents") if p in tracked]
    archive = git(args.repo, "archive", commit, *source_paths)
    snapshot = out / "snapshot"
    snapshot.mkdir(exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(archive)) as source:
        source.extractall(snapshot, filter="data")
    entries = []
    records = []
    for source in sorted(looks.glob("*.json")):
        data = source.read_bytes()
        record = json.loads(data)
        if isinstance(record, dict) and record.get("schema") == "seat-allocation-problem/2":
            # A problem-input sibling is evidence belonging to its look, never a saved look record itself.
            continue
        tag = source.stem
        if args.only and tag not in args.only.split(","):
            continue
        destination = out / "inputs" / source.name
        destination.parent.mkdir(exist_ok=True)
        destination.write_bytes(data)
        record["_tag"] = tag
        records.append(record)
        problem = record.get("problem") or {}
        entries.append({
            "tag": tag, "source": str(source), "record": str(destination),
            "record_sha256": file_hash(destination), "now": problem.get("now", record.get("look")),
            "has_problem": bool(problem), "has_compiled_envelope": bool(record.get("programs")),
            "has_recorded_selector": bool(record.get("login_comparisons")),
            "has_recorded_stand": bool(problem.get("login_stability")),
            "captured_decider": (record.get("allocation") or {}).get("decider"),
        })
    paired = sorted(zip(entries, records), key=lambda x: (x[0]["now"], x[0]["tag"]))
    entries, records = [x[0] for x in paired], [x[1] for x in paired]
    if not records:
        raise ValueError("No saved look records matched the requested inventory")
    meters, programs = Counter(), Counter()
    critical = Counter()
    for record in records:
        p = record.get("problem") or {}
        for w in p.get("windows", []):
            if number(w.get("used")) and number(w.get("limit")) and w["limit"] > 0:
                meters[w["id"]] += 1
        for row in p.get("programs", []):
            programs[row["key"]] += 1
            if row.get("class") == "critical":
                critical[row["key"]] += 1
    meter = args.meter or ("chatgpt:personal/weekly" if "chatgpt:personal/weekly" in meters
                           else min(meters, key=lambda k: (-meters[k], k)))
    program = args.program or min(critical or programs, key=lambda k: (
        -(critical or programs)[k], -programs[k], k))
    variants = args.variants.split(",") if args.variants else []
    manifest = {
        "schema": "allocator-stability-manifest/1",
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "allocator_commit": commit, "allocator_tree": tree,
        "runner_commit": git(Path(__file__).resolve().parents[2], "rev-parse", "HEAD").decode().strip(),
        "runner_files": {p.name: file_hash(p) for p in Path(__file__).parent.glob("*.py")},
        "source_looks": str(looks), "inventory_cut": entries[-1]["tag"],
        "demand": args.demand, "variants": variants,
        "meter": meter, "program": program, "workers": args.workers,
        "looks": entries, "requested_executions": len(entries) * (1 + len(variants)),
        "requested_captured_controls": len(entries) if args.captured_control else 0,
        "provenance": {
            "reconstruction": "Promoted Leg 25 reconstruction and two-join chain",
            "fleet_probe": "Leg 26 stage.py probe_routes; positive candidates are not certified",
            "oracle": "Promoted demand break attempt hv_check.py, with fleet compatibility reported",
            "state": "Whole dry-run state carried; captured observations refreshed, proposals never applied",
            "missing": [
                "Live session identities and priced call histories were not saved",
                "Initial line-credit and change baselines are controlled at captured total credit",
                "Initial pool counters and Manager notice memory start empty",
                "Session identities are missing; recorded aggregate outside-queue occupancy is preserved where available",
                "Early missing compiled envelopes use captured joined program fields",
                "Language and look budget come from the pinned compiler, not historical 10-second defaults",
            ],
        },
        "demand_bundle_sha256": file_hash(args.demand_bundle) if args.demand_bundle else None,
    }
    dump(out / "manifest.json", manifest)
    return manifest, records


def summarize(manifest, results, output):
    controls = [r for r in results if r["variant"] == "captured_control"]
    results = [r for r in results if r["variant"] != "captured_control"]
    by_key = {(r["tag"], r["variant"]): r for r in results}
    originals = [by_key[(e["tag"], "original")] for e in manifest["looks"]
                 if (e["tag"], "original") in by_key]
    done = [r for r in results if r["status"] == "completed"]
    original_done = [r for r in originals if r["status"] == "completed"]
    comparisons = []
    for entry in manifest["looks"]:
        base = by_key.get((entry["tag"], "original"))
        if not base or base["status"] != "completed":
            continue
        for kind in manifest["variants"]:
            fork = by_key.get((entry["tag"], kind))
            if not fork or fork["status"] != "completed":
                comparisons.append({"tag": entry["tag"], "variant": kind, "status": "missing or failed"})
                continue
            comparisons.append({
                "tag": entry["tag"], "variant": kind, "status": "completed",
                "effective": fork["delta"]["effective"],
                "decision": compare_decisions(base["record"], fork["record"]),
                "boundary_candidates": boundary_difference(base["boundaries"], fork["boundaries"]),
            })
    temporal = []
    # Never bridge a missing look to manufacture adjacency.
    for a, b in zip(originals, originals[1:]):
        if a["status"] != "completed" or b["status"] != "completed":
            continue
        temporal.append({
            "before": a["tag"], "after": b["tag"],
            "input_drift": input_drift(a["input_problem"], b["input_problem"]),
            "decision": compare_decisions(a["record"], b["record"]),
            "boundary_candidates": boundary_difference(a["boundaries"], b["boundaries"]),
        })

    def totals(rows):
        completed = [r for r in rows if r["status"] == "completed"]
        calls = [c for r in completed for c in r["native"]]
        violations = [(r, v) for r in completed for v in r["oracle"].get("violations", [])]
        return {
            "executions": len(rows), "completed": len(completed),
            "errors": sum(r["status"] == "error" for r in rows),
            "whole_look_fallbacks": sum(r["whole_look_fallback"] for r in completed),
            "native_calls": len(calls),
            "native_calls_by_reported_status": dict(Counter(str(c.get("status") or "unlabelled") for c in calls)),
            "accepted_native_calls": sum(bool(c.get("allocation")) for c in calls),
            "accepted_best_found_native_calls": sum(bool(c.get("allocation")) and
                                                     c.get("status") == "best_found" for c in calls),
            "infeasible_native_calls": sum(c.get("status") == "infeasible" for c in calls),
            "infeasible_without_stage": sum(c.get("status") == "infeasible" and
                                             not c.get("stage") for c in calls),
            "one_look_infeasible_calls": sum(c.get("status") == "infeasible" and c.get("stage") == "one look" for c in calls),
            "plan_infeasible_calls": sum(c.get("status") == "infeasible" and c.get("stage") == "plan" for c in calls),
            "timeout_native_calls": sum(c.get("status") == "timeout" for c in calls),
            "native_errors": sum(c.get("status") == "native error" for c in calls),
            "mass_pause_executions": sum(r["pauses"]["mass_pause"] for r in completed),
            "critical_pause_executions": sum(r["pauses"]["critical_pause"] for r in completed),
            "paused_programs": sum(len(r["pauses"]["paused"]) for r in completed),
            "candidate_fundable_pauses": sum(r["candidate_fundable_pauses"] for r in completed),
            "confirmed_fundable_pauses": sum(r["confirmed_fundable_pauses"] for r in completed),
            "unresolved_paused_programs": sum(r.get("unresolved_paused_programs", 0) for r in completed),
            "forced_yield_executions": sum(bool(r.get("forced_activity_yields")) for r in completed),
            "forced_yield_programs": sum(len(r.get("forced_activity_yields") or {}) for r in completed),
            "room_rounding_executions": sum(bool((r.get("plan_room_rounding") or {}).get("rows")) for r in completed),
            "room_rounding_rows": sum(len((r.get("plan_room_rounding") or {}).get("rows") or [])
                                      for r in completed),
            "oracle_violations": sum(len(r["oracle"].get("violations", [])) for r in completed),
            "independent_check_rows": sum(len(r["oracle"].get("checks", [])) for r in completed),
            "oracle_violations_by_check": dict(Counter(v["check"] for _, v in violations)),
            "future_forecast_limit_violations": sum(
                number(v.get("at")) and v["at"] > r["problem"]["periods"][0]["end"] + 1e-6
                for r, v in violations),
            "period_zero_limit_violations": sum(
                number(v.get("at")) and v["at"] <= r["problem"]["periods"][0]["end"] + 1e-6
                for r, v in violations),
            "non_temporal_limit_violations": sum(not number(v.get("at")) for _, v in violations),
            "oracle_unchecked": sum(r["oracle"].get("status") != "checked" for r in completed),
            "oracle_allocations_with_coverage_gaps": sum(bool(r["oracle"].get("coverage_gaps")) for r in completed),
            "final_placement_unchecked": sum(r["final_oracle"]["status"] == "undecided" for r in completed),
            "seconds": sum(r.get("timings", {}).get("total", r.get("seconds", 0)) for r in rows),
        }

    counts = totals(results)
    counts["missing_executions"] = manifest["requested_executions"] - len(results)
    by_variant = {kind: totals([r for r in results if r["variant"] == kind])
                  for kind in ["original", *manifest["variants"]]}
    flip_rates = {}
    for kind in manifest["variants"]:
        pairs = [c for c in comparisons if c["variant"] == kind and
                 c["status"] == "completed" and c["effective"]]
        flip_rates[kind] = {
            "effective_pairs": len(pairs),
            "pairs_with_any_flip": sum(c["decision"]["any_flip"] for c in pairs),
            "program_pairs_with_line_or_seat_flip": sum(len({
                row["program"] for row in c["decision"]["rows"]
                if row["kind"] in {"lines", "seats"} and row["changed"] and row["comparable"]
            }) for c in pairs),
            "program_pair_denominator": sum(c["decision"]["denominators"].get("lines", 0) for c in pairs),
            "fields": {field: {
                "flips": sum(c["decision"]["counts"].get(field, 0) for c in pairs),
                "comparisons": sum(c["decision"]["denominators"].get(field, 0) for c in pairs),
            } for field in ("lines", "seats", "logins", "state", "wait", "binding_windows",
                             "targets", "raw_notices", "settled_notices")},
        }
    rows = []
    for entry in manifest["looks"]:
        group = [r for r in results if r["tag"] == entry["tag"]]
        base = by_key.get((entry["tag"], "original")) or {}
        rows.append({"tag": entry["tag"], "original": totals([base]) if base else None,
                     "all_variants": totals(group),
                     "decider": base.get("decider"),
                     "forced_activity_yields": {key: val for c in base.get("native", [])
                                                for key, val in c.get("forced_activity_yields", {}).items()},
                     "errors": [r.get("error") for r in group if r["status"] == "error"]})
    summary = {
        "schema": "allocator-stability-report/1", "manifest": str(Path(output) / "manifest.json"),
        "allocator_commit": manifest["allocator_commit"], "allocator_tree": manifest["allocator_tree"],
        "demand": manifest["demand"], "totals": counts, "by_variant": by_variant,
        "per_look": rows, "perturbation_flips": flip_rates, "comparisons": comparisons,
        "temporal": temporal, "reversals": reversals(original_done),
        "captured_controls": {
            "requested": manifest.get("requested_captured_controls", 0),
            "missing": manifest.get("requested_captured_controls", 0) - len(controls),
            "completed": sum(r["status"] == "completed" for r in controls),
            "native_allocations": sum(r.get("allocation", False) for r in controls),
            "infeasible": sum(r.get("native_status") == "infeasible" for r in controls),
            "one_look_infeasible": sum(r.get("native_status") == "infeasible" and
                                       r.get("stage") == "one look" for r in controls),
            "errors": sum(r["status"] == "error" for r in controls),
            "forced_yield_controls": sum(bool(r.get("forced_activity_yields")) for r in controls),
            "room_rounding_controls": sum(bool((r.get("room_rounding") or {}).get("rows")) for r in controls),
            "rows": controls,
        },
        "thresholds": "Proposed in [ap:F1DH6Q]; Dan has not set them",
        "demand_on": "Not run in this leg" if manifest["demand"] == "off" else "Frozen A1 reports supplied",
        "coverage": manifest["provenance"],
        "pause_verdict": "No confirmed counterexample is not a proof that every wait is necessary",
        "status_attribution": "Infeasible counts are the native API's reported statuses, not proofs of mathematical infeasibility; unstaged rejections and accepted best-found answers are separate",
    }
    dump(Path(output) / "summary.json", summary)
    lines = [
        "# Allocator stability replay",
        f"Allocator commit `{manifest['allocator_commit']}`; tree `{manifest['allocator_tree']}`.",
        f"Demand {manifest['demand']}; {len(manifest['looks'])} looks; {manifest['requested_executions']} requested executions.",
        "Thresholds are proposed in [ap:F1DH6Q], not set by this runner.",
        "", "## Totals", "```json", json.dumps(counts, indent=2), "```", "",
        "## Per look", "| Look UTC | Original decider | Completed | Fallbacks | Infeasible calls | Mass pauses | Critical pauses | Oracle violations | Errors |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in rows:
        t = row["all_variants"]
        lines.append(f"| {row['tag']} | {row['decider']} | {t['completed']} | {t['whole_look_fallbacks']} | "
                     f"{t['infeasible_native_calls']} | {t['mass_pause_executions']} | "
                     f"{t['critical_pause_executions']} | {t['oracle_violations']} | {t['errors']} |")
    lines.extend(["", "## Separate captured-input controls", "```json",
                  json.dumps({k: v for k, v in summary["captured_controls"].items() if k != "rows"},
                             indent=2), "```",
                  "| Look UTC | Native allocation | Reported status | Stage | Yielded programs | Rounding rows | Seconds |",
                  "|---|---|---|---|---|---:|---:|"])
    for control in controls:
        yielded = ", ".join(sorted(control.get("forced_activity_yields") or {})) or "none"
        rounding = len((control.get("room_rounding") or {}).get("rows") or [])
        lines.append(f"| {control['tag']} | {control.get('allocation')} | "
                     f"{control.get('native_status', control.get('status'))} | "
                     f"{control.get('stage')} | {yielded} | {rounding} | {control.get('seconds', 0):.3f} |")
    lines.extend(["", "## Sensitivity by kind and sign", "```json",
                  json.dumps(flip_rates, indent=2), "```", "", "## Coverage",
                  *["- " + s for s in manifest["provenance"]["missing"]],
                  "- Fundable-seat probes generate candidates; unresolved negatives are not passes.",
                  "- Native profiles do not certify a final placement changed by a wrapper.",
                  "- " + summary["status_attribution"],
                  "- This is a dry-run replay, not evidence of acting feedback."])
    (Path(output) / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return summary


def collect_saved(output):
    """Rebuild count tables from completed receipts without another solve."""
    output = Path(output).resolve()
    manifest = load(output / "manifest.json")
    execution_receipt = output / "run-receipt.json"
    if not execution_receipt.is_file():
        raise ValueError("Collection needs the completed execution receipt, not an in-flight run")
    for suffix in ("json", "md"):
        source = output / ("summary." + suffix)
        preserved = output / ("summary.execution." + suffix)
        if source.is_file() and not preserved.exists():
            preserved.write_bytes(source.read_bytes())
    results = []
    for entry in manifest["looks"]:
        for kind in ("original", *manifest["variants"]):
            path = output / "runs" / entry["tag"] / kind / "result.json"
            if not path.is_file():
                continue
            result = load(path)
            if result["status"] == "completed":
                result["pauses"] = pause_counts(result["problem"], result["record"]["allocation"])
                eligible = {p["key"] for p in result["pauses"]["eligible_fundable_probes"]}
                for probe in result.get("route_probes", []):
                    if probe["key"] not in eligible:
                        probe["status"] = "excluded"
                result["candidate_fundable_pauses"] = sum(
                    p["status"] == "candidate" for p in result.get("route_probes", []))
                result["unresolved_paused_programs"] = sum(
                    p["status"] in {"candidate", "undecided"} for p in result.get("route_probes", []))
            results.append(result)
        path = output / "controls" / entry["tag"] / "result.json"
        if manifest.get("requested_captured_controls") and path.is_file():
            results.append(load(path))
    summary = summarize(manifest, results, output)
    summary["collector_commit"] = git(Path(__file__).resolve().parents[2],
                                      "rev-parse", "HEAD").decode().strip()
    summary["collector_files"] = {p.name: file_hash(p) for p in Path(__file__).parent.glob("*.py")}
    summary["collection_basis"] = (
        "Completed execution receipts; pause eligibility and comparison tables recomputed, "
        "with no allocator calls or changes to native answers or carried state")
    dump(output / "summary.json", summary)
    with (output / "summary.md").open("a", encoding="utf-8") as stream:
        stream.write("\n## Report generation\n\n"
                     f"Collector commit `{summary['collector_commit']}`. "
                     + summary["collection_basis"] + ".\n")
    dump(output / "collection-receipt.json", {
        "collector_commit": summary["collector_commit"],
        "execution_receipt_sha256": file_hash(execution_receipt),
        "manifest_sha256": file_hash(output / "manifest.json"),
        "summary_sha256": file_hash(output / "summary.json"),
        "totals": summary["totals"], "captured_controls": {
            k: v for k, v in summary["captured_controls"].items() if k != "rows"},
    })
    return summary


# @beacon[
#   id=allocator-stability@main,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Pins saved looks and allocator code then carries an isolated dry-run replay in order; independent perturbations share the original pre-look state and every count retains its evidence and coverage, and artifact intake recognizes a problem sibling by its schema never by its filename.,
# ]
def main(argv=None):
    """Run the existing pure chain locally; never act or write allocator state."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=str(Path(__file__).resolve().parents[2]))
    parser.add_argument("--commit", default="main")
    parser.add_argument("--looks", default=str(Path.home() / ".local/state/opencode-companion/allocator/looks"))
    parser.add_argument("--out", required=True)
    parser.add_argument("--demand", choices=("off", "on"), required=True)
    parser.add_argument("--demand-bundle", help="Frozen compiled demand blocks and per-look A1 reports")
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--variants", default=",".join(VARIANTS))
    parser.add_argument("--meter", help="One fixed native window id for the entire manifest")
    parser.add_argument("--program", help="One fixed program key for the entire manifest")
    parser.add_argument("--only", help="Comma-separated complete record stems for a targeted smoke run")
    parser.add_argument("--captured-control", action="store_true",
                        help="Also solve each original captured JSON through the pinned model builder")
    parser.add_argument("--collect-only", action="store_true",
                        help="Rebuild reports from a completed output without re-running solves")
    args = parser.parse_args(argv)
    if args.collect_only:
        summary = collect_saved(args.out)
        print(json.dumps(summary["totals"], indent=2), flush=True)
        return report_exit(summary)
    variants = args.variants.split(",") if args.variants else []
    if any(k not in VARIANTS for k in variants) or len(variants) != len(set(variants)):
        parser.error("--variants must name distinct supported single-input probes")
    if args.workers < 1:
        parser.error("--workers must be positive")
    if args.demand == "on" and not args.demand_bundle:
        parser.error("Demand on needs frozen compiled declarations and A1 reports in --demand-bundle")
    output = Path(args.out).resolve()
    manifest, records = freeze(args)
    bundle = load(args.demand_bundle) if args.demand_bundle else {}
    results, pending = [], {}
    state = reconstruct_state(records[0]["problem"], records[0])
    last = {}
    context = multiprocessing.get_context("spawn")
    began = time.perf_counter()
    with ProcessPoolExecutor(max_workers=args.workers, mp_context=context,
                             initializer=initialize_worker,
                             initargs=(str(output / "snapshot/scripts"), str(output))) as pool:
        for index, entry in enumerate(manifest["looks"]):
            pre_state = copy.deepcopy(state)
            task = {**entry, "state": pre_state, "last": last, "first": index == 0,
                    "demand": args.demand, "demand_bundle": bundle,
                    "meter": manifest["meter"], "program": manifest["program"]}
            original = pool.submit(execute, {**task, "kind": "original"})
            while not original.done():
                ready, _ = wait([original, *pending], return_when=FIRST_COMPLETED)
                for future in ready:
                    if future is not original:
                        result = future.result()
                        results.append(result)
                        pending.pop(future)
                        print(f"Completed {result['tag']} {result['variant']}: {result['status']}", flush=True)
            result = original.result()
            results.append(result)
            print(f"Original {entry['tag']}: {result['status']} {result.get('decider', '')}", flush=True)
            if result["status"] != "completed":
                print(result.get("error"), flush=True)
                break
            state, last = result["state_out"], result["record"]
            dump(output / "state" / "original.json", state)
            dump(output / "state" / "previous.json", last)
            for kind in variants:
                pending[pool.submit(execute, {**task, "kind": kind})] = (entry["tag"], kind)
            if args.captured_control:
                pending[pool.submit(captured_control, task)] = (entry["tag"], "captured_control")
        for future in pending:
            result = future.result()
            results.append(result)
            print(f"Completed {result['tag']} {result['variant']}: {result['status']}", flush=True)
    summary = summarize(manifest, results, output)
    dump(output / "run-receipt.json", {
        "seconds": time.perf_counter() - began, "totals": summary["totals"],
        "manifest_sha256": file_hash(output / "manifest.json"),
        "summary_sha256": file_hash(output / "summary.json"),
    })
    print(json.dumps(summary["totals"], indent=2), flush=True)
    return report_exit(summary)


def report_exit(summary):
    controls = summary["captured_controls"]
    return int(bool(summary["totals"]["errors"] or summary["totals"]["missing_executions"]
                    or controls["errors"] or controls["missing"]))


if __name__ == "__main__":
    raise SystemExit(main())
