#!/usr/bin/env python3
"""One pass over Conductor sessions: situation, late required reads, trigger counts.

Copy of the time-recon walk, edited to emit the S0 fields. Read-only.
usage: scan_conductors.py SID [SID ...]
"""
import json, re, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, "/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts")
from extract_session import extract  # noqa: E402

CONDUCTOR_VERBS = {
    "edit", "etch", "append_note", "prepend_note", "move", "complete", "uncomplete", "delete",
    "update_emoji", "prepend_emoji", "append_emoji", "point.capture", "point.extract",
    "point.assign_id", "point.remove_id", "point.promote", "point.touch", "dock.create",
    "dock.update", "dock.promote", "dock.demote", "add", "remove", "rename", "batch",
    "purge.apply", "tags.ensure", "tags.remove", "sync_node", "fix", "map.refresh",
    "create", "update", "merge.persist",
}
NOTE_EDITS = {"edit", "append_note", "prepend_note"}
WF = {"node", "anchor", "tag", "beacon", "slice_group"}
LAUNCH_RX = re.compile(r"oc_seat\.sh\s+(?:quick|dispatch|fork|resume)\b|oc_self_resume\.sh|oc_map_refresh\.sh|oc\.sh\s+(?:launch|quick|seal)\b")
MESSAGE_RX = re.compile(r"oc\.sh\s+(?:steer|ask)\b")
GIT_RX = re.compile(r"\bgit\b.*\b(?:commit|push|merge|rebase|cherry-pick)\b")
DRY_RX = re.compile(r"(?:^|\s)--(?:help|dry-run)\b")

REQ = {
    "[ap:QE4RXD]", "[ap:RDT0YE]", "[ap:QJ37XO]", "[ap:AVALD2]", "[ap:93GK36]", "5f9031b7",
    "[ap:Y4DHSH]", "[ap:47K1C8]", "a780c082", "685c9469", "b51a72c2", "[ap:QZHOPS]",
    "[ap:U0PDIS]", "[ap:EZ6JGQ]", "[ap:O2QNOF]", "[ap:ZLKE2H]", "[ap:93TLNH]",
    "[ap:FUQ5BQ]", "[ap:J01J2M]", "[ap:H7FOFB]", "[ap:VL689Q]", "[ap:N4D0A6]",
    "[ap:TRNPMZ]", "[ap:6CKACG]", "[ap:P4AH5X]", "[ap:XY27PH]", "[ap:F2P658]",
    "[ap:9SMN82]", "[ap:CDRDBM]", "[ap:EVN89Y]", "[ap:BCT1EE]", "[ap:KP29P7]",
    "[ap:24DKOF]", "[ap:JTD9I2]", "[ap:TE9FXV]", "[ap:5W33HC]", "[ap:QBMHEQ]",
    "2570856e", "00db5a85", "6e82be1b", "e8750e24", "8e0847bf", "6f1c8821",
}


def situation(ig):
    s = ig or ""
    if re.search(r"Quick program at|Resuming quick program", s):
        return "quick"
    if re.search(r"\bseal\b", s, re.I) and "Program Seal" not in s:
        return "seal"
    if re.search(r"Seeded program at", s):
        return "seed"
    if re.search(r"Resuming from", s):
        if re.search(r"human_present:\s*false", s):
            return "self-resume"
        if re.search(r"human_present:\s*true", s):
            return "human-resume"
        return "resume-unspecified"
    return "other"


def norm(h):
    if not h:
        return ""
    h = str(h)
    m = re.search(r"\[ap:[A-Z0-9]{6}\]", h)
    if m:
        return m.group(0)
    m = re.search(r"\b[0-9a-f]{8}\b", h)
    return m.group(0) if m else h[:40]


def is_act(tool, program_root):
    fam, verb = tool.get("family"), tool.get("verb")
    blob = tool.get("input") or ""
    if not isinstance(blob, str):
        blob = json.dumps(blob, default=str)
    if fam in WF and verb in CONDUCTOR_VERBS:
        if verb in NOTE_EDITS and program_root and program_root in blob:
            return False
        return True
    if DRY_RX.search(blob):
        return False
    return bool(LAUNCH_RX.search(blob) or MESSAGE_RX.search(blob) or GIT_RX.search(blob))


def main():
    roots = {}
    meta = Path("/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/conductor-preload-VSDYWR/s0/conductor_sessions.json")
    if meta.exists():
        for row in json.loads(meta.read_text()):
            roots[row["id"]] = row.get("program_root") or ""
    for sid in sys.argv[1:]:
        try:
            d = extract(sid, full_acts=True, crop_out=160)
        except Exception as e:  # noqa: BLE001
            print(json.dumps({"sid": sid, "error": str(e)[:300]}), flush=True)
            continue
        msgs = d["messages"]
        ig = next((r.get("text", "") for r in msgs if r["type"] == "user"), "") or ""
        root = roots.get(sid) or ""
        fa = None
        for r in msgs:
            if any(is_act(t, root) for t in r.get("tools") or []):
                fa = r["idx"]
                break
        if fa is None:
            for r in msgs:
                if r["type"] == "assistant" and not r.get("tools"):
                    fa = r["idx"]
                    break
        before, after = [], []
        counts = {k: 0 for k in (
            "socket_dispatched_full", "socket_dispatched_quickprompt", "seat_dispatch",
            "seat_quick", "seat_fork", "stageconfig_edit", "consolidation_socket",
            "audit_socket", "halt_write", "code_worker_brief", "self_resume",
            "conductor_report", "human_account", "navigator", "prompt_author_socket",
        )}
        cs_title = None
        for r in msgs:
            late = fa is not None and r["idx"] >= fa
            for t in r.get("tools") or []:
                h = norm(t.get("handle"))
                title = (t.get("out_head") or "").split("\n")[0][:180]
                if t["kind"] == "read" and h:
                    (after if late else before).append(h)
                    if cs_title is None and "ConductorState" in title:
                        cs_title = title
                inp = t.get("input") or ""
                name = ""
                if isinstance(t.get("handle"), str):
                    name = t["handle"]
                blob = inp if isinstance(inp, str) else json.dumps(inp, default=str)
                # name often sits in the input JSON, not the handle
                if "DISPATCHED" in blob and t.get("verb") == "point.capture":
                    if re.search(r"dispatch:|working_directory:", blob):
                        counts["socket_dispatched_full"] += 1
                    else:
                        counts["socket_dispatched_quickprompt"] += 1
                    if "CONSOLIDATION" in blob:
                        counts["consolidation_socket"] += 1
                    if re.search(r"AUDIT", blob):
                        counts["audit_socket"] += 1
                    if "PROMPT_AUTHOR" in blob or "PROMPT AUTHOR" in blob:
                        counts["prompt_author_socket"] += 1
                    if re.search(r"IMPLEMENTER|working_directory", blob) and "dispatch:" in blob:
                        counts["code_worker_brief"] += 1
                if "prog-human" in blob:
                    counts["human_account"] += 1
                if "prog-navigator" in blob or "NAVIGATOR" in blob:
                    counts["navigator"] += 1
                if "Conductor Report" in blob:
                    counts["conductor_report"] += 1
                if re.search(r"pending_halt:\s*(?!null|none|~|\n)", blob, re.I):
                    counts["halt_write"] += 1
                if t.get("family") == "node" and t.get("verb") in ("edit", "append_note", "prepend_note"):
                    if "StageConfiguration" in blob or "stage_configuration" in blob:
                        counts["stageconfig_edit"] += 1
                cmd = blob
                if re.search(r"oc_seat\.sh\s+dispatch", cmd):
                    counts["seat_dispatch"] += 1
                if re.search(r"oc_seat\.sh\s+quick", cmd):
                    counts["seat_quick"] += 1
                if re.search(r"oc_seat\.sh\s+fork\b", cmd):
                    counts["seat_fork"] += 1
                if re.search(r"oc_self_resume", cmd):
                    counts["self_resume"] += 1
        halt_field = None
        if cs_title:
            m = re.search(r"halt:\s*([^·\]]+)", cs_title)
            halt_field = m.group(1).strip() if m else None
        sit = situation(ig)
        if sit in ("self-resume", "human-resume", "resume-unspecified") and halt_field and halt_field.lower() not in ("none", "null", ""):
            sit = "halt-resume"
        req_before = sorted({h for h in before if h in REQ})
        req_after = sorted({h for h in after if h in REQ and h not in req_before})
        print(json.dumps({
            "sid": sid,
            "situation": sit,
            "halt_field": halt_field,
            "ignition": ig[:400].replace("\n", " "),
            "n": d["n_messages"],
            "first_act_idx": fa,
            "startup_s": None,
            "req_before": req_before,
            "req_after": req_after,
            "n_reads_before": len(before),
            "n_reads_after": len(after),
            "counts": counts,
        }, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
