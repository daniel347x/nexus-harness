#!/usr/bin/env python3
"""Inspect the OpenCode server's OpenAPI spec for session/event endpoints.

Usage:
    curl -s http://127.0.0.1:4096/doc -o /tmp/opencode-openapi.json
    python3 inspect_openapi.py /tmp/opencode-openapi.json [path-filter ...]

Dumps method, summary, parameters, request-body schema and success-response
schema (with $refs resolved one level) for every path matching the filters
(default: session/event/tui paths). Part of the [ap:4W964T] verification pass.
"""
import json
import sys


def resolve(spec, schema, depth=0):
    """Resolve $ref one level; keep it readable."""
    if depth > 3 or not isinstance(schema, dict):
        return schema
    if "$ref" in schema:
        ref = schema["$ref"].lstrip("#/").split("/")
        target = spec
        for part in ref:
            target = target.get(part, {})
        return resolve(spec, target, depth + 1)
    return schema


def brief(spec, schema, maxlen=900):
    s = json.dumps(resolve(spec, schema), default=str)
    return s[:maxlen] + ("..." if len(s) > maxlen else "")


def main():
    specfile = sys.argv[1] if len(sys.argv) > 1 else "/tmp/opencode-openapi.json"
    filters = sys.argv[2:] or ["session", "event", "tui"]
    spec = json.load(open(specfile))
    print(f"# OpenAPI {spec.get('openapi')} — {spec.get('info', {}).get('title')} "
          f"v{spec.get('info', {}).get('version')}")
    for p in sorted(spec["paths"]):
        if not any(f in p for f in filters):
            continue
        for method, op in spec["paths"][p].items():
            if method not in ("get", "post", "put", "delete", "patch"):
                continue
            print("=" * 8, method.upper(), p)
            desc = op.get("summary") or op.get("description") or ""
            if desc:
                print("  desc:", desc.split("\n")[0][:160])
            for q in op.get("parameters", []):
                print(f"  param: {q.get('name')} ({q.get('in')}) "
                      f"required={q.get('required', False)}")
            rb = op.get("requestBody")
            if rb:
                try:
                    sch = rb["content"]["application/json"]["schema"]
                    print("  body:", brief(spec, sch))
                except KeyError:
                    print("  body: (non-JSON)")
            for code, resp in op.get("responses", {}).items():
                if not code.startswith("2"):
                    continue
                try:
                    sch = resp["content"]["application/json"]["schema"]
                    print(f"  {code}:", brief(spec, sch, 600))
                except KeyError:
                    print(f"  {code}: (no JSON body)")


if __name__ == "__main__":
    main()
