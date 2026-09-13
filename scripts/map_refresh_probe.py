#!/usr/bin/env python3
"""map_refresh_probe.py — the map-flip test: ONE governed map.refresh from the WSL side
against the root whose `Root:` note now carries the /mnt/e form.

Golden-rule protocol (mirrors the conductor's): cache.refresh once -> map.refresh ONCE
(never re-fired) -> poll job.status with sleeps -> report the final job record.
Success criterion (Dan): files_deleted=0, new_files_created=0 — "it just doesn't do
anything" — the remapped tree reconciles clean against the flipped root.

Usage: python3 scripts/map_refresh_probe.py [PORT]
"""
import json, sys, time, urllib.request

PORT = sys.argv[1] if len(sys.argv) > 1 else "4096"
BASE = f"http://127.0.0.1:{PORT}"
ROOT = "4ed0ab00-1c78-4287-b365-740aed542f17"

INSTRUCTIONS = (
    "Execute EXACTLY this sequence, nothing else:\n"
    "1. Call the workflowy_system tool: verb='cache.refresh' (once).\n"
    "2. Call the workflowy_beacon tool: verb='map.refresh', params={'node_handle': '"
    + ROOT + "', 'mode': 'folder'} — EXACTLY ONCE. NEVER call map.refresh a second time, "
    "whatever happens; it launches a governed background job.\n"
    "3. If it returns a job record with a job id: poll workflowy_system verb='job.status' "
    "with params={'job_id': <that id>} — wait between polls by calling bash with command "
    "'sleep 20' — until the job is no longer active (completed/failed), maximum 10 polls.\n"
    "4. Final message: report the last job.status JSON verbatim, especially these fields: "
    "files_deleted, new_files_created, refreshed_file_nodes, disk_scan_performed, status. "
    "If map.refresh returned an error instead of a job, report it verbatim and stop."
)

def req(method, path, body=None, timeout=900):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method,
                               headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(r, timeout=timeout) as resp:
        raw = resp.read()
        return json.loads(raw) if raw else None

s = req("POST", "/session", {"title": "mapflip-test"})
sid = s.get("id") or s.get("sessionID")
print("SESSION:", sid)
t0 = time.time()
req("POST", f"/session/{sid}/message", {
    "model": {"providerID": "moonshotai", "modelID": "kimi-k3"},
    "parts": [{"type": "text", "text": INSTRUCTIONS}],
})
print(f"turn finished in {time.time()-t0:.0f}s")

hist = req("GET", f"/session/{sid}/message")
for m in hist:
    info = m.get("info") or {}
    for p in (m.get("parts") or []):
        if p.get("type") == "tool":
            st = p.get("state") or {}
            name = p.get("tool", "?")
            status = st.get("status")
            out = str(st.get("output") or st.get("error") or "")
            if any(k in name for k in ("beacon", "system")) or status == "error":
                print(f"--- TOOL {name} | {status}")
                print(out[:1800])
        if p.get("type") == "text" and info.get("role") == "assistant":
            txt = p.get("text") or ""
            if txt.strip():
                print("--- ASSISTANT FINAL TEXT ---")
                print(txt[:1500])
