#!/usr/bin/env python3
"""openrouter_capture_report.py — read tee-proxy captures and show what the provider ACTUALLY sent.

For each captured chat/completions request in a tee-proxy log dir (see openrouter_tee_proxy.py):
  * the outgoing tool schema for every workflowy_* tool (what the model was told about `params`)
  * OpenRouter's per-response provider attribution (`provider` field in the chunks), model, usage
  * every tool_calls delta IN ORDER, raw, with the accumulated `function.arguments` string after
    each delta and whether that accumulation is parsable JSON at that moment — i.e. exactly the
    quantity the OpenRouter AI-SDK adapter (2.9.0) keys on when it decides a tool call is "sent".
  * finish_reason, and any `error` chunks

Usage:
  python3 openrouter_capture_report.py LOG_DIR            # all chat requests, newest last
  python3 openrouter_capture_report.py LOG_DIR --id 3     # one request by index id
  python3 openrouter_capture_report.py LOG_DIR --json     # machine-readable

Read-only. Never prints Authorization headers (the proxy never stored them anyway).
"""
from __future__ import annotations

import argparse
import json
import os
import sys


def _parsable(s: str) -> bool:
    try:
        json.loads(s)
        return True
    except Exception:
        return False


def _iter_sse(raw: bytes):
    """Yield (event_index, json_or_None, raw_line) for each `data:` line in an SSE body."""
    text = raw.decode("utf-8", errors="replace")
    i = 0
    for block in text.split("\n\n"):
        for line in block.splitlines():
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                yield i, None, line
            else:
                try:
                    yield i, json.loads(payload), line
                except Exception:
                    yield i, {"_unparsable_line": payload}, line
            i += 1


def analyze(entry: dict) -> dict:
    out = {"id": entry["id"], "utc": entry["utc"], "status": entry.get("status"), "path": entry["path"]}
    with open(entry["request_file"], "rb") as f:
        req_raw = f.read()
    try:
        req = json.loads(req_raw)
    except Exception:
        out["request"] = {"unparsable": True, "bytes": len(req_raw)}
        return out
    tools = req.get("tools") or []
    out["request"] = {
        "model": req.get("model"), "stream": req.get("stream"), "max_tokens": req.get("max_tokens"),
        "provider_routing": req.get("provider"), "reasoning": req.get("reasoning"),
        "message_count": len(req.get("messages") or []), "tool_count": len(tools),
        "workflowy_tool_schemas": {
            (t.get("function") or {}).get("name"): (t.get("function") or {}).get("parameters")
            for t in tools if ((t.get("function") or {}).get("name") or "").startswith("workflowy_")
        },
    }
    if not os.path.exists(entry["response_file"]):
        out["response"] = {"missing": True}
        return out
    with open(entry["response_file"], "rb") as f:
        raw = f.read()
    out["response_bytes"] = len(raw)

    if not req.get("stream"):
        try:
            body = json.loads(raw)
        except Exception:
            out["response"] = {"non_stream_unparsable": True}
            return out
        choice = ((body.get("choices") or [{}])[0])
        msg = choice.get("message") or {}
        out["response"] = {
            "provider": body.get("provider"), "model": body.get("model"), "usage": body.get("usage"),
            "finish_reason": choice.get("finish_reason"),
            "tool_calls": [{"id": tc.get("id"), "name": (tc.get("function") or {}).get("name"),
                            "arguments": (tc.get("function") or {}).get("arguments"),
                            "arguments_parsable": _parsable((tc.get("function") or {}).get("arguments") or "")}
                           for tc in (msg.get("tool_calls") or [])],
            "error": body.get("error"),
        }
        return out

    calls: dict[int, dict] = {}
    order: list[int] = []
    deltas: list[dict] = []
    provider = model = None
    usage = None
    finish = []
    errors = []
    text_chars = 0
    reasoning_chars = 0
    events = 0
    for ev_i, obj, line in _iter_sse(raw):
        events += 1
        if obj is None:
            continue
        if "_unparsable_line" in obj:
            errors.append({"event": ev_i, "unparsable": obj["_unparsable_line"][:200]})
            continue
        if obj.get("error"):
            errors.append({"event": ev_i, "error": obj["error"]})
        provider = obj.get("provider") or provider
        model = obj.get("model") or model
        usage = obj.get("usage") or usage
        for ch in obj.get("choices") or []:
            if ch.get("finish_reason"):
                finish.append({"event": ev_i, "finish_reason": ch["finish_reason"]})
            d = ch.get("delta") or {}
            if isinstance(d.get("content"), str):
                text_chars += len(d["content"])
            if isinstance(d.get("reasoning"), str):
                reasoning_chars += len(d["reasoning"])
            for tc in d.get("tool_calls") or []:
                idx = tc.get("index")
                if idx is None:
                    idx = order[-1] if order else 0
                    idx_missing = True
                else:
                    idx_missing = False
                if idx not in calls:
                    calls[idx] = {"index": idx, "id": tc.get("id"), "name": (tc.get("function") or {}).get("name"),
                                  "arguments": "", "first_parsable_at_delta": None, "delta_count": 0}
                    order.append(idx)
                c = calls[idx]
                frag = (tc.get("function") or {}).get("arguments")
                if tc.get("id") and not c["id"]:
                    c["id"] = tc["id"]
                if (tc.get("function") or {}).get("name") and not c["name"]:
                    c["name"] = tc["function"]["name"]
                if isinstance(frag, str):
                    c["arguments"] += frag
                c["delta_count"] += 1
                parsable = _parsable(c["arguments"])
                if parsable and c["first_parsable_at_delta"] is None:
                    c["first_parsable_at_delta"] = c["delta_count"]
                    c["arguments_when_first_parsable"] = c["arguments"]
                deltas.append({
                    "event": ev_i, "index": idx, "index_missing": idx_missing, "id": tc.get("id"),
                    "name": (tc.get("function") or {}).get("name"), "arguments_fragment": frag,
                    "accumulated": c["arguments"], "accumulated_parsable": parsable,
                })
    for c in calls.values():
        c["final_parsable"] = _parsable(c["arguments"])
        c["adapter_would_emit"] = (c.get("arguments_when_first_parsable")
                                   if c["first_parsable_at_delta"] is not None
                                   else (c["arguments"] if c["final_parsable"] else "{}"))
        c["later_fragments_after_first_parsable"] = (
            c["first_parsable_at_delta"] is not None and c["delta_count"] > c["first_parsable_at_delta"]
            and c["arguments"] != c.get("arguments_when_first_parsable"))
    out["response"] = {
        "sse_events": events, "provider": provider, "model": model, "usage": usage, "finish": finish,
        "errors": errors, "text_chars": text_chars, "reasoning_chars": reasoning_chars,
        "tool_calls": [calls[i] for i in order], "tool_call_deltas": deltas,
    }
    return out


def _print_human(rep: dict):
    print(f"=== #{rep['id']} {rep['utc']} {rep['path']} status={rep.get('status')} ===")
    r = rep.get("request", {})
    print(f"request: model={r.get('model')} stream={r.get('stream')} max_tokens={r.get('max_tokens')} "
          f"messages={r.get('message_count')} tools={r.get('tool_count')} routing={json.dumps(r.get('provider_routing'))}")
    for name, schema in (r.get("workflowy_tool_schemas") or {}).items():
        props = (schema or {}).get("properties") or {}
        print(f"  schema {name}: required={ (schema or {}).get('required') } params={json.dumps(props.get('params'))}")
    resp = rep.get("response") or {}
    if "sse_events" in resp:
        print(f"response: provider={resp.get('provider')!r} model={resp.get('model')} events={resp['sse_events']} "
              f"text_chars={resp['text_chars']} reasoning_chars={resp['reasoning_chars']} finish={resp['finish']}")
        print(f"  usage={json.dumps(resp.get('usage'))}")
        if resp["errors"]:
            print(f"  ERRORS: {json.dumps(resp['errors'])[:800]}")
        for c in resp["tool_calls"]:
            print(f"  tool_call index={c['index']} id={c['id']} name={c['name']} deltas={c['delta_count']} "
                  f"first_parsable_at_delta={c['first_parsable_at_delta']} final_parsable={c['final_parsable']}")
            print(f"    FINAL   arguments: {c['arguments']}")
            print(f"    ADAPTER would emit: {c['adapter_would_emit']}")
            if c["later_fragments_after_first_parsable"]:
                print("    !! fragments continued AFTER the accumulation first became parsable — adapter keeps the FIRST object")
        if resp["tool_call_deltas"]:
            print("  deltas (event, idx, fragment, parsable-so-far):")
            for d in resp["tool_call_deltas"]:
                print(f"    ev{d['event']:>4} idx={d['index']}{'?' if d['index_missing'] else ''} "
                      f"frag={json.dumps(d['arguments_fragment'])} parsable={d['accumulated_parsable']}")
    else:
        print(f"response: {json.dumps(resp)[:1500]}")
    print()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("log_dir")
    ap.add_argument("--id", type=int)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--all-paths", action="store_true", help="include non chat/completions requests")
    a = ap.parse_args()
    idx = os.path.join(a.log_dir, "index.jsonl")
    if not os.path.exists(idx):
        print("no index.jsonl in", a.log_dir, file=sys.stderr)
        return 1
    entries = [json.loads(l) for l in open(idx, encoding="utf-8") if l.strip()]
    if a.id is not None:
        entries = [e for e in entries if e["id"] == a.id]
    elif not a.all_paths:
        entries = [e for e in entries if "chat/completions" in e["path"]]
    reports = [analyze(e) for e in entries]
    if a.json:
        print(json.dumps(reports, ensure_ascii=False, indent=2))
    else:
        for r in reports:
            _print_human(r)
        if not reports:
            print("no matching captures")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
