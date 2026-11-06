"""Stall-watch compact check (stall telemetry): the proxy stall detector's latest record per session.

Reads the payload proxy's GET /_proxy/status once (read-only) and prints one line for the observer
itself, then one line per session with its newest stream record. A line ending in
"<<< RELAY ENDED, STEP OPEN" is the OpenCode response-completion stall's signature: the reply has
reached the proxy and every tool is settled, yet the native step is still open after 2 minutes.
"coverage gap" notes after a proxy restart are expected and are not stalls.

usage: python3 -I scripts/stallwatch/observer_check.py
"""
import json
import urllib.request

d = json.load(urllib.request.urlopen("http://127.0.0.1:4097/_proxy/status", timeout=15))
now = d["now"] * 1000
latest = {}
for s in d.get("streams", []):
    sid = s.get("session_id")
    t = s.get("observed_at_ms") or s.get("relay_end_at_ms") or s.get("started_at_ms") or 0
    if sid not in latest or t >= latest[sid][0]:
        latest[sid] = (t, s)
obs = d.get("observation", {})
print("proxy pid", obs.get("proxy_pid"), "epoch", (obs.get("proxy_epoch") or "")[:8], "worker", obs.get("worker_state"),
      "native", obs.get("native_state"), "cov", obs.get("coverage"))
for sid, (t, s) in sorted(latest.items(), key=lambda kv: str(kv[0])):
    flag = ""
    tools_phase = (s.get("tools") or {}).get("phase")
    if (s.get("provider_phase") == "open" or s.get("step_phase") == "open") and tools_phase in ("settled", "none") and (now - t) > 120000:
        if s.get("relay_phase") not in ("reading", "connecting", None) or s.get("upstream_eof"):
            flag = "  <<< RELAY ENDED, STEP OPEN"
    if s.get("unresolved"):
        flag += "  <<< UNRESOLVED"
    print(f"{str(sid)[:12]} {(s.get('agent') or '?')[:22]:22} relay={s.get('relay_phase')} prov={s.get('provider_phase')} "
          f"step={s.get('step_phase')} tools={tools_phase} age={round((now - t) / 1000)}s cov={s.get('coverage')}{flag}")
