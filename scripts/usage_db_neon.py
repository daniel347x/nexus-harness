"""Token-only Antigravity ingestion through the usage ledger's existing build and classifier.

One call is one native conversation plus step, independent of host generation.
Read only the host and its recorded transcript references. Missing sources retain
recoverable host rows with explicit partial-coverage diagnostics, never a quota
estimate. Native conversation content, tools, messages and memory are not ingested.
"""
from __future__ import annotations

from pathlib import Path

from oc_usage_neon import HOST_DB, read_history
from usage_db_store import upsert_call, upsert_session


def _session(host, record):
    """A neutral telemetry session for the existing shared ownership and role classifier."""
    labels = dict(record.get("labels") or {})
    sid = record.get("execution_id") or "agy-" + host
    labels.update(quick=True, program=record.get("program"), socket=record.get("socket"),
                  parent_seat=record.get("parent"), native_session_id=record["native"])
    return {
        "id": sid, "backend": "antigravity", "agent": record.get("agent"),
        "title": labels.get("title") or "", "parentID": record.get("parent"), "metadata": labels,
        "model": {"providerID": "antigravity", "id": record.get("model") or "gemini-4-neon",
                  "variant": record.get("effort")},
        "time": {"created": (record.get("first_launched_at") or 0) * 1000},
    }


# @beacon[
#   id=usage-db-neon@ingest_neon,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Backfill recoverable Neon planner calls (DONE and ERROR on known models, with errored rows marked finish='error' and error_code='native_error') and separately marked checkpoint token records before the build cutoff, deduplicated by native conversation and step; checkpoint model effort and price stay unknown, planners alone feed quota calibration, and shared ownership plus partial-source diagnostics import no native content.,
# ]
def ingest_neon(db, host_db=HOST_DB, since=0, until=float("inf"), *, cache_dir=None):
    """The caller owns the ledger transaction; first and later builds reconcile all retained Neon history."""
    if not Path(host_db).exists():
        return {"status": "unavailable", "reason": "The native host database is missing", "calls": 0}, []
    options = {} if cache_dir is None else {"cache_dir": cache_dir}
    try:
        calls, evidence = read_history(path=host_db, partial=True, include_executions=True,
                                       include_checkpoints=True, **options)
    except Exception as error:
        # A broken new source does not prevent the existing Claude/OpenCode call build.
        return {"status": "unavailable", "reason": f"Neon history read failed ({type(error).__name__})", "calls": 0}, []
    owners = {}
    ambiguous = set()
    for host, record in evidence["executions"].items():
        native = record.get("native")
        if native in owners:
            ambiguous.add(native)
        elif native:
            owners[native] = host, record
    selected = [call for call in calls if call["at"] < until and call["native"] not in ambiguous]
    sessions, changed = {}, 0
    for call in selected:
        owner = owners.get(call["native"])
        if owner is None:
            continue
        host, record = owner
        session = sessions.setdefault(host, _session(host, record))
        fresh, cached, output = call["tokens"]
        checkpoint = call.get("kind") == "checkpoint"
        errored = not checkpoint and call.get("status") == "ERROR"
        # An implicit cache has no separately reported cache-creation class.
        # Native output already includes thinking, so reasoning remains unknown.
        changed += upsert_call(db, {
            "id": f"antigravity:{call['native']}:{call['step']}", "session_id": session["id"],
            "timestamp": call["at"], "step_index": call["step"], "provider": "antigravity",
            "model": None if checkpoint else record.get("model") or "gemini-4-neon",
            "thinking_level": None if checkpoint else record.get("effort"),
            "input_uncached": fresh, "cache_read": cached, "cache_write": 0, "output": output,
            "reasoning": None, "context_tokens": fresh + cached, "usage_known": 1,
            "source": "antigravity", "response_id": f"{call['native']}:{call['step']}",
            "finish": "checkpoint" if checkpoint else ("error" if errored else None),
            "error_code": "native_error" if errored else None,
            "billing_account": None, "billing_evidence": "Native account identity was not recorded",
        })
        upsert_session(db, {"id": session["id"], "backend": "antigravity", "provider": "antigravity",
                            "model": record.get("model") or "gemini-4-neon", "thinking_level": record.get("effort")})
    errors = evidence.get("source_errors") or []
    return {
        "status": "partial" if errors or ambiguous else "ok", "calls": len(selected),
        "planner_calls": sum(call.get("kind") != "checkpoint" for call in selected),
        "errored_calls": sum(call.get("kind") != "checkpoint" and call.get("status") == "ERROR" for call in selected),
        "checkpoint_records": sum(call.get("kind") == "checkpoint" for call in selected),
        "changed_calls": changed, "sessions": len(sessions), "backfill": "all retained calls before until",
        "requested_since": since, "until": until, "source_errors": errors,
        "ambiguous_native_conversations": sorted(ambiguous),
        "host_only_invocations": evidence.get("host_only_invocations", 0),
        "conflicting_invocations": evidence.get("conflicting_invocations", 0),
        "cache_hits": evidence.get("cache_hits", 0),
    }, list(sessions.values())
