"""Immutable acceptance tests for Tail Packet 1 PB-P4 (AT-PB09, AT-PB10).

Contract: LOCKED UnitBrief [ap:98DI74] rev 4 §1.4, §3, §5:
- AT-PB09: Exact 12 live routes (incl. moonshotai, NO deepseek), exact live RETRY_DEFAULTS,
  unprefixed /v1/* -> Anthropic fallback (never known prefix to fallback), x-oc-lifetime-class
  TTL dispatch (manager/conductor -> 1h, job/standing/base/absent -> 5m, off preserved,
  legacy x-oc-agent NEVER TTL authority), zero x-oc-lifetime-class/x-oc-agent/x-oc-observe-*
  leak upstream, C19 proxy/features.json startup safety (malformed/legacy/unknown warns stderr
  and falls back cleanly, never aborts :4097), GET /_proxy/status schema_versions, oc_pack.proxy_cache_ttl.
- AT-PB10: Stream observation wire parity from config/proxy_wire_contract.json (schema_version == "2",
  /openai/v1/responses), UP-10/UP-16 metadata-only model.request hook, plus PB-P4 plugin JSON configs
  and zero-dep plugins/companion-schema.ts.
"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import urllib.request
import uuid

import pytest

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent
PROXY_DIR = REPO / "proxy"
for _p in (str(SCRIPTS), str(PROXY_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

EXPECTED_12_ROUTES = {
    "anthropic": "https://api.anthropic.com",
    "openrouter": "https://openrouter.ai",
    "openai": "https://api.openai.com",
    "google": "https://generativelanguage.googleapis.com",
    "xai": "https://api.x.ai",
    "moonshotai": "https://api.moonshot.ai",
    "kimi": "https://api.kimi.ai",
    "zai": "https://api.z.ai",
    "go": "https://opencode.ai",
    "ollama": "https://ollama.com",
    "cmdcode": "https://api.commandcode.ai",
    "opendesign": "https://amr-link.open-design.ai",
}

EXPECTED_LIVE_RETRY_DEFAULTS = {
    "enabled": True,
    "max_retries": 10,
    "initial_s": 5.0,
    "factor": 2.0,
    "max_wait_s": 300.0,
    "max_retry_after_s": 900.0,
    "statuses": [408, 429, 502, 503, 504, 529],
    "route_max_retries": {
        "kimi": 5,
        "zai": 5,
        "go": 6,
        "ollama": 6,
        "cmdcode": 6,
        "opendesign": 6,
    },
    "route_retry_budget_s": {
        "go": 150.0,
        "ollama": 150.0,
        "cmdcode": 150.0,
        "opendesign": 150.0,
    },
}


def _load_proxy_module():
    spec = importlib.util.spec_from_file_location("oc_payload_proxy_pb_test", PROXY_DIR / "oc_payload_proxy.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _sample_messages_body() -> bytes:
    return json.dumps(
        {
            "model": "claude-opus-5-5",
            "max_tokens": 16,
            "system": [
                {"type": "text", "text": "system prompt", "cache_control": {"type": "ephemeral"}},
            ],
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "hello", "cache_control": {"type": "ephemeral"}},
                    ],
                }
            ],
        }
    ).encode("utf-8")


def test_at_pb09_exact_12_routes_live_retries_and_fallback():
    """AT-PB09 (A1): exact 12 live routes (moonshotai present, deepseek absent), exact live
    RETRY_DEFAULTS, and unprefixed /v1/* fallback to Anthropic without misrouting known prefixes."""
    import transport_routes as tr

    tr.load_routes.cache_clear()
    loaded = tr.load_routes()
    route_map = {r["route_id"]: r["upstream_base"] for r in loaded["routes"]}
    assert "moonshotai" in route_map, "moonshotai route must stay present"
    assert "deepseek" not in route_map, "deepseek prefix must NOT exist in transport_routes.json"
    assert route_map == EXPECTED_12_ROUTES

    assert tr.retry_defaults_dict() == EXPECTED_LIVE_RETRY_DEFAULTS

    proxy = _load_proxy_module()
    assert proxy.FEATURES["retry"] == EXPECTED_LIVE_RETRY_DEFAULTS

    # Every one of the 12 prefixes routes to its exact upstream and strips the prefix.
    for rid, upstream in EXPECTED_12_ROUTES.items():
        got_name, got_origin, got_path = proxy.route(f"/{rid}/v1/test")
        assert (got_name, got_origin, got_path) == (rid, upstream, "/v1/test"), (
            f"route /{rid}/v1/test misrouted to {(got_name, got_origin, got_path)!r}"
        )

    # Unprefixed Anthropic fallback preserved verbatim.
    assert proxy.route("/v1/messages") == ("anthropic", "https://api.anthropic.com", "/v1/messages")
    assert proxy.route("/unmapped/v1/foo") == ("anthropic", "https://api.anthropic.com", "/unmapped/v1/foo")


def test_at_pb09_lifetime_class_ttl_header_strip_and_status_schema_versions(tmp_path, monkeypatch):
    """AT-PB09: x-oc-lifetime-class dispatches 1h (manager|conductor), 5m (job|standing|base|absent),
    off preserved, x-oc-agent never grants 1h, upstream mock sees zero x-oc-lifetime-class /
    x-oc-agent / x-oc-observe-* headers, and GET /_proxy/status exposes schema_versions."""
    proxy = _load_proxy_module()

    # 1. Pure transform_messages_body dispatch by x-oc-lifetime-class only.
    for lclass, expected_ttl in (
        ("manager", "1h"),
        ("conductor", "1h"),
        ("job", "5m"),
        ("standing", "5m"),
        ("base", "5m"),
        ("unknown-value", "5m"),
    ):
        new_body, summary = proxy.transform_messages_body(
            _sample_messages_body(),
            {"x-oc-lifetime-class": lclass},
        )
        parsed = json.loads(new_body)
        assert {b["cache_control"]["ttl"] for b in parsed["system"]} == {expected_ttl}, (
            f"lifetime_class={lclass!r} expected ttl {expected_ttl!r}, got {parsed['system']!r}"
        )
        assert {b["ttl"] for b in summary["breakpoints"]} == {expected_ttl}

    # Absent lifetime_class -> default 5m.
    new_body, _ = proxy.transform_messages_body(_sample_messages_body(), {})
    assert json.loads(new_body)["system"][0]["cache_control"]["ttl"] == "5m"

    # Legacy x-oc-agent MUST NOT act as TTL authority post-cutover!
    new_body, _ = proxy.transform_messages_body(_sample_messages_body(), {"x-oc-agent": "manager"})
    assert json.loads(new_body)["system"][0]["cache_control"]["ttl"] == "5m", (
        "legacy x-oc-agent must NEVER grant 1h TTL post-cutover"
    )

    # 2. Live loopback Relay + mock upstream: assert zero private headers leak upstream + /_proxy/status schema_versions.
    captured: list[dict] = []

    class _MockUpstream(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            captured.append(
                {
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": raw,
                }
            )
            reply = b'{"ok":true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(reply)))
            self.end_headers()
            self.wfile.write(reply)

    upstream_srv = ThreadingHTTPServer(("127.0.0.1", 0), _MockUpstream)
    upstream_srv.daemon_threads = True
    threading.Thread(target=upstream_srv.serve_forever, daemon=True).start()
    upstream_origin = f"http://127.0.0.1:{upstream_srv.server_address[1]}"

    obs_store = proxy.ObservationStore(tmp_path / "obs").start()
    monkeypatch.setattr(proxy, "OBSERVATION", obs_store)
    monkeypatch.setitem(proxy.FEATURES, "log_summary", False)
    real_route = proxy.route

    def _route_to_mock(path: str):
        name, _origin, up_path = real_route(path)
        return name, upstream_origin, up_path

    monkeypatch.setattr(proxy, "route", _route_to_mock)

    proxy_srv = ThreadingHTTPServer(("127.0.0.1", 0), proxy.Relay)
    proxy_srv.observation_store = obs_store
    proxy_srv.daemon_threads = True
    threading.Thread(target=proxy_srv.serve_forever, daemon=True).start()
    proxy_base = f"http://127.0.0.1:{proxy_srv.server_address[1]}"

    try:
        req = urllib.request.Request(
            f"{proxy_base}/v1/messages",
            data=_sample_messages_body(),
            headers={
                "Content-Type": "application/json",
                "x-api-key": "keep-upstream-key",
                "x-oc-lifetime-class": "conductor",
                "x-oc-agent": "manager",
                "x-oc-observe-schema": "2",
                "x-oc-observe-call-id": str(uuid.uuid4()),
                "x-oc-observe-extra": "must-strip",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            assert resp.status == 200
            assert json.loads(resp.read()) == {"ok": True}

        assert len(captured) == 1
        seen_headers = captured[0]["headers"]
        assert seen_headers.get("x-api-key") == "keep-upstream-key"
        assert "x-oc-lifetime-class" not in seen_headers, f"x-oc-lifetime-class leaked upstream: {seen_headers}"
        assert "x-oc-agent" not in seen_headers, f"x-oc-agent leaked upstream: {seen_headers}"
        leaked_observe = [k for k in seen_headers if k.startswith("x-oc-observe-")]
        assert not leaked_observe, f"x-oc-observe-* leaked upstream: {leaked_observe}"
        assert json.loads(captured[0]["body"])["system"][0]["cache_control"]["ttl"] == "1h"

        # GET /_proxy/status exposes schema_versions.
        with urllib.request.urlopen(f"{proxy_base}/_proxy/status", timeout=15) as resp:
            assert resp.status == 200
            status = json.loads(resp.read())
        assert status.get("schema_versions") == {
            "allocator_providers": "allocator-providers/2",
            "transport_routes": "transport-routes/1",
            "proxy_wire_contract": "proxy-wire-contract/1",
        }
    finally:
        proxy_srv.shutdown()
        upstream_srv.shutdown()
        obs_store.stop()
        obs_store.worker.join(2)


def test_at_pb09_features_json_c19_startup_safety_and_oc_pack(tmp_path):
    """AT-PB09 (C19): malformed, retired-legacy, invalid-TTL, or unknown-key proxy/features.json
    logs a clear stderr warning and falls back to proxy_wire_contract.json defaults — NEVER
    aborting :4097 startup. Valid cache_ttl='off' and ttl_by_lifetime_class overrides apply cleanly
    and oc_pack.proxy_cache_ttl() stays in sync."""
    assert (REPO / "config" / "proxy_wire_contract.json").is_file()

    def _stage_and_load(features_text: str | None) -> tuple[int, str, str]:
        staged = tmp_path / f"stage_{uuid.uuid4().hex[:8]}"
        staged.mkdir(parents=True)
        os.symlink(REPO / "config", staged / "config")
        os.symlink(REPO / "scripts", staged / "scripts")
        shutil.copytree(REPO / "proxy", staged / "proxy", ignore=shutil.ignore_patterns("__pycache__"))
        feat_file = staged / "proxy" / "features.json"
        if features_text is None:
            feat_file.unlink(missing_ok=True)
        else:
            feat_file.write_text(features_text, encoding="utf-8")

        probe = (
            "import importlib.util, json, sys\n"
            "from pathlib import Path\n"
            "staged = Path(sys.argv[1])\n"
            "sys.path.insert(0, str(staged / 'scripts'))\n"
            "sys.path.insert(0, str(staged / 'proxy'))\n"
            "spec = importlib.util.spec_from_file_location('oc_payload_proxy', staged / 'proxy' / 'oc_payload_proxy.py')\n"
            "proxy = importlib.util.module_from_spec(spec)\n"
            "spec.loader.exec_module(proxy)\n"
            "sample = json.dumps({'model': 'claude-opus-5-5', 'system': [{'type': 'text', 'text': 's', 'cache_control': {'type': 'ephemeral'}}], 'messages': []}).encode()\n"
            "b_mgr, _ = proxy.transform_messages_body(sample, {'x-oc-lifetime-class': 'manager'})\n"
            "b_job, _ = proxy.transform_messages_body(sample, {'x-oc-lifetime-class': 'job'})\n"
            "import oc_pack\n"
            "oc_pack.REPO = staged\n"
            "print(json.dumps({\n"
            "  'cache_ttl': proxy.FEATURES.get('cache_ttl'),\n"
            "  'mgr_cc': json.loads(b_mgr)['system'][0]['cache_control'],\n"
            "  'job_cc': json.loads(b_job)['system'][0]['cache_control'],\n"
            "  'oc_pack_ttl': oc_pack.proxy_cache_ttl(),\n"
            "}))\n"
        )
        proc = subprocess.run(
            [sys.executable, "-c", probe, str(staged)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr

    # Case 1: Malformed JSON -> starts cleanly (rc==0), logs warning, uses defaults.
    rc, out, err = _stage_and_load("{corrupt json")
    assert rc == 0, f"malformed features.json must not abort startup: {err}"
    assert err.strip(), "malformed features.json must log a stderr warning"
    res = json.loads(out.strip())
    assert res["cache_ttl"] == "5m"
    assert res["mgr_cc"].get("ttl") == "1h"
    assert res["job_cc"].get("ttl") == "5m"

    # Case 2: Retired legacy keys -> starts cleanly, logs warning, uses proxy_wire_contract defaults.
    rc, out, err = _stage_and_load(
        json.dumps(
            {
                "manager_cache_ttl": "5m",
                "conductor_cache_ttl": "5m",
                "manager_agents": ["custom"],
                "conductor_agents": ["custom"],
                "cache_ttl_1h": True,
                "unknown_future_key": 123,
            }
        )
    )
    assert rc == 0, f"legacy/unknown features.json must not abort startup: {err}"
    assert err.strip(), "retired/unknown keys in features.json must log a stderr warning"
    res = json.loads(out.strip())
    assert res["cache_ttl"] == "5m"
    assert res["mgr_cc"].get("ttl") == "1h"
    assert res["job_cc"].get("ttl") == "5m"

    # Case 3: Invalid TTL & invalid lifetime class -> starts cleanly, logs warning, falls back.
    rc, out, err = _stage_and_load(
        json.dumps({"cache_ttl": "99h", "ttl_by_lifetime_class": {"manager": "bad", "not_a_class": "1h"}})
    )
    assert rc == 0, f"invalid TTL features.json must not abort startup: {err}"
    assert err.strip(), "invalid TTL in features.json must log a stderr warning"
    res = json.loads(out.strip())
    assert res["cache_ttl"] == "5m"
    assert res["mgr_cc"].get("ttl") == "1h"

    # Case 4: Valid 'off' and ttl_by_lifetime_class override -> respected by proxy AND oc_pack.
    rc, out, err = _stage_and_load(
        json.dumps({"cache_ttl": "off", "ttl_by_lifetime_class": {"manager": "5m", "job": "off"}})
    )
    assert rc == 0, f"valid features.json failed: {err}"
    res = json.loads(out.strip())
    assert res["cache_ttl"] == "off"
    assert res["mgr_cc"].get("ttl") == "5m"
    assert "ttl" not in res["job_cc"], "cache_ttl='off' must leave cache_control untouched"
    assert res["oc_pack_ttl"] == "off"


def test_at_pb10_stream_observation_wire_parity_and_p4_configs():
    """AT-PB10: proxy_wire_contract.json + stream_observation.py wire parity (schema 2,
    /openai/v1/responses, header filters), all PB-P4 plugin JSON configs valid, zero 3rd
    copy of all 5 lifetime_classes in proxy_wire_contract.json, and companion-schema.ts loads."""
    import stream_observation as so

    pwc_path = REPO / "config" / "proxy_wire_contract.json"
    sm_path = REPO / "config" / "session_metadata.schema.json"
    cp_path = REPO / "config" / "context_profiles.json"
    lc_path = REPO / "config" / "lifecycle_commands.json"
    cm_path = REPO / "config" / "command_memory_cap.json"
    pr_path = REPO / "config" / "prompt_rules.json"
    cs_ts = REPO / "plugins" / "companion-schema.ts"

    for path in (pwc_path, sm_path, cp_path, lc_path, cm_path, pr_path, cs_ts):
        assert path.is_file(), f"PB-P4 must create {path.relative_to(REPO)}"

    pwc = json.loads(pwc_path.read_text(encoding="utf-8"))
    sm = json.loads(sm_path.read_text(encoding="utf-8"))
    assert pwc["schema"] == "proxy-wire-contract/1"
    assert pwc["lifetime_class_header"] == "x-oc-lifetime-class"
    assert "x-oc-agent" in pwc["legacy_strip_headers"]
    assert "x-oc-observe-" in pwc["private_header_prefixes"]
    # Zero 3rd copy of all 5 lifetime_classes in proxy_wire_contract.json!
    ttl_cfg = pwc["anthropic_cache_ttl"]
    assert ttl_cfg["default"] == "5m"
    assert set(ttl_cfg["valid_ttls"]) == {"5m", "1h", "off"}
    assert set(ttl_cfg["overrides"]).issubset(set(sm["lifetime_classes"]))
    assert len(ttl_cfg["overrides"]) < len(sm["lifetime_classes"]), (
        "proxy_wire_contract.json must only hold TTL overrides (manager/conductor), not a 3rd copy of all 5 lifetime_classes"
    )
    assert ttl_cfg["overrides"].get("manager") == "1h"
    assert ttl_cfg["overrides"].get("conductor") == "1h"

    obs = pwc["observe"]
    assert obs["schema_version"] == "2"
    assert obs["route_id"] == "openai"
    assert obs["path_prefix"] == "/openai/v1/responses"
    assert obs["kinds"] == ["primary", "title", "generate", "compaction"]
    assert obs["native_states"] == ["observing", "writer_error", "subscriber_error", "retired"]
    assert obs["native_state_fallback"] == "unavailable"
    assert set(obs["headers"]) == {
        "x-oc-observe-schema",
        "x-oc-observe-call-id",
        "x-oc-observe-native-epoch",
        "x-oc-observe-plugin-generation",
        "x-oc-observe-plugin-hash",
        "x-oc-observe-kind",
        "x-oc-observe-agent",
        "x-oc-observe-model",
        "x-oc-observe-native-state",
    }

    # stream_observation.py matches proxy_wire_contract.json.
    assert set(so.OBSERVE_HEADERS) == set(obs["headers"])
    assert set(so.KINDS) == set(obs["kinds"])
    assert so.responses_route("openai", "/openai/v1/responses") is True
    assert so.responses_route("anthropic", "/v1/messages") is False
    cid = str(uuid.uuid4())
    epoch = str(uuid.uuid4())
    gen = str(uuid.uuid4())
    meta = so.request_metadata(
        {
            "x-oc-observe-schema": "2",
            "x-oc-observe-call-id": cid,
            "x-oc-observe-native-epoch": epoch,
            "x-oc-observe-plugin-generation": gen,
            "x-oc-observe-kind": "primary",
            "x-oc-observe-native-state": "observing",
        }
    )
    assert meta["request_metadata"] == "complete"
    assert meta["call_id"] == cid and meta["native_state"] == "observing"

    # prompt_rules.json owns readable_prose.{rule, reminder} ONLY (NO gpt_match key, rev 4 Fold 4).
    pr = json.loads(pr_path.read_text(encoding="utf-8"))
    assert pr.get("schema") == "prompt-rules/1"
    assert "gpt_match" not in pr and "gpt_match" not in (pr.get("readable_prose") or {}), (
        "config/prompt_rules.json must NEVER contain a gpt_match key (rev 4 Fold 4 / Grok A1)"
    )
    assert isinstance(pr["readable_prose"]["rule"], str) and pr["readable_prose"]["rule"]
    assert isinstance(pr["readable_prose"]["reminder"], str) and pr["readable_prose"]["reminder"]

    # companion-schema.ts loads cleanly under Node v24 stdlib with zero npm deps.
    cs_url = cs_ts.as_uri()
    js = (
        f"import * as mod from {json.dumps(cs_url)};\n"
        "if (typeof mod.CompanionSchemaError !== 'function') throw new Error('missing CompanionSchemaError');\n"
        "if (typeof mod.resetSchemaCache !== 'function') throw new Error('missing resetSchemaCache');\n"
        "const pwc = mod.loadProxyWireContract();\n"
        "const tr = mod.loadTransportRoutes();\n"
        "const sm = mod.loadSessionMetadataSchema();\n"
        "const cp = mod.loadContextProfiles();\n"
        "const lc = mod.loadLifecycleCommands();\n"
        "const cm = mod.loadCommandMemoryCap();\n"
        "const pr = mod.loadPromptRules();\n"
        "const ap = mod.loadAllocatorProviders();\n"
        "console.log(JSON.stringify({\n"
        "  pwc: pwc.schema, tr: tr.schema, sm: sm.schema, cp: cp.schema,\n"
        "  lc: lc.schema, cm: cm.schema, pr: pr.schema, ap: ap.schema,\n"
        "}));\n"
    )
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", js],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"companion-schema.ts Node probe failed: {proc.stderr}\n{proc.stdout}"
    loaded_schemas = json.loads(proc.stdout.strip())
    assert loaded_schemas["pwc"] == "proxy-wire-contract/1"
    assert loaded_schemas["tr"] == "transport-routes/1"
    assert loaded_schemas["sm"] == "session-metadata/1"
    assert loaded_schemas["cp"] == "context-profiles/1"
    assert loaded_schemas["lc"] == "lifecycle-commands/1"
    assert loaded_schemas["cm"] == "command-memory-cap/1"
    assert loaded_schemas["pr"] == "prompt-rules/1"
    assert loaded_schemas["ap"] == "allocator-providers/2"


def test_at_pb10_openai_usage_tap_metadata_hook_wire_parity(tmp_path):
    """AT-PB10 (PB-P5 wire seam): plugins/openai-usage-tap.ts uses companion-schema.ts,
    keeps UP-10/UP-16 metadata-only model.request hook (zero HTTP body hooks), and stamps
    schema-2 headers accepted by stream_observation.request_metadata as complete."""
    import stream_observation as so

    tap_ts = REPO / "plugins" / "openai-usage-tap.ts"
    tap_src = tap_ts.read_text(encoding="utf-8")
    assert "companion-schema" in tap_src, "openai-usage-tap.ts must load wire contract via companion-schema.ts"
    for forbidden in ("http.request", "http.response", "TransformStream", "ReadableStream"):
        assert forbidden not in tap_src, f"openai-usage-tap.ts must stay metadata-only (found {forbidden!r})"

    tap_url = tap_ts.as_uri()
    js = (
        f"import Plugin from {json.dumps(tap_url)};\n"
        "const hooks = [];\n"
        "const cleanup = await Plugin.setup({\n"
        "  session: { hook: async (name, fn, filter) => { hooks.push({ name, fn, filter }); } },\n"
        "  events: { subscribe: async () => ({ [Symbol.asyncIterator]: () => ({ next: async () => ({ done: true }) }) }) },\n"
        "  rpc: { register: async () => ({ emit: async () => {}, dispose: async () => {} }) },\n"
        "});\n"
        "const mr = hooks.find(h => h.name === 'model.request');\n"
        "if (!mr) throw new Error('missing model.request hook');\n"
        "const event = { sessionID: 'ses_tap1', agent: 'quick-sol62-high', kind: 'primary',\n"
        "  baseURL: 'http://127.0.0.1:4097/openai/v1', model: { providerID: 'openai', id: 'gpt-6.2-sol' }, headers: {} };\n"
        "await mr.fn(event);\n"
        "if (typeof cleanup === 'function') await cleanup();\n"
        "console.log(JSON.stringify({ hookNames: hooks.map(h => h.name), headers: event.headers }));\n"
    )
    env = {**os.environ, "OC_STREAM_NATIVE_ROOT": str(tmp_path / "stream-native")}
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", js],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"openai-usage-tap.ts Node probe failed: {proc.stderr}\n{proc.stdout}"
    data = json.loads(proc.stdout.strip())
    assert data["hookNames"] == ["model.request"]
    meta = so.request_metadata(data["headers"])
    assert meta["request_metadata"] == "complete", f"stamped headers rejected by stream_observation: {meta!r}"
