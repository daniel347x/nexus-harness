"""Upfront immutable acceptance tests for Tail Packet 2 · AP-P1 (AT-AP01, AT-AP02).

LOCKED contract: [ap:TYHEJP] rev 5 (§0 AP-Q1, §1.1–§1.3, §4 AP-P1, §5 AT-AP01/AT-AP02).
- AT-AP01: Single-edit model propagation witness — adding ONE synthetic model
  (`claude-opus-9-9` + `gpt-9-synth` + synthetic Neon effort `ultra`) in a temp
  `models.json` propagates with ZERO Python/TS edits through `model_catalog`,
  `usage_db_login`, `chatgpt_accounts` (AP-P1 core), `oc_usage_neon` (AP-P3 seam),
  `claude_launch`, `note_writer`, `GET /api/app/metadata`, AND `plugins/readable-prose.ts`
  (AP-P4 seams).
- AT-AP02: Fail-closed `InvalidModelsConfig(ValueError)` schema validation, bare
  `python3 -I` zero-dep stdlib import (no third-party / `tomllib` / `engine`),
  stat-key live reload (`<= 1 os.stat`, `0` `Path.resolve()` on default path), and
  `config/models.toml` absence (`AP-Q1`).
"""
from __future__ import annotations

import copy
from http.server import ThreadingHTTPServer
import http.client
import importlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import threading
import time

import pytest

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent
PANE = REPO / "transcription-pane"
MODELS_JSON = REPO / "config" / "models.json"
MODELS_TOML = REPO / "config" / "models.toml"
PROMPT_RULES_JSON = REPO / "config" / "prompt_rules.json"


def _ensure_paths(*paths: Path) -> None:
    for p in paths:
        s = str(p)
        if s not in sys.path:
            sys.path.insert(0, s)


def _import_model_catalog():
    _ensure_paths(SCRIPTS)
    try:
        return importlib.import_module("model_catalog")
    except ImportError as exc:
        pytest.fail(f"AP-P1 missing scripts/model_catalog.py: {exc}")


def _write_synthetic_models(tmp_path: Path) -> Path:
    assert MODELS_JSON.is_file(), f"missing {MODELS_JSON} (AP-P1)"
    data = json.loads(MODELS_JSON.read_text(encoding="utf-8"))
    synth = copy.deepcopy(data)

    # 1. Synthetic Claude Max model
    synth["claude_max"]["launch_suggestions"].append({"id": "claude-opus-9-9", "label": "Opus 9.9"})
    synth["claude_max"]["note_writer"]["options"].append({"id": "claude-opus-9-9", "label": "Opus 9.9"})
    synth["refine"]["providers"]["anthropic"]["models"].append("claude-opus-9-9")

    # 2. Synthetic ChatGPT / GPT readable-prose model
    synth["chatgpt_login"]["public_models"].append("gpt-9-synth")
    synth["gpt_readable_prose"]["model_ids"].append("gpt-9-synth")

    # 3. Synthetic Neon effort `ultra`
    synth["efforts"]["canonical"].append("ultra")
    synth["efforts"]["labels"]["ultra"] = "ultra"
    synth["antigravity"]["models"]["gemini-4-neon"]["efforts"].append("ultra")

    out = tmp_path / "models.json"
    out.write_text(json.dumps(synth, indent=2) + "\n", encoding="utf-8")
    return out


def _redirect_model_catalog(monkeypatch, mc, target: Path) -> None:
    """Redirect model_catalog's default path to `target` regardless of internal constant names."""
    orig_load = mc.load_catalog

    def _patched_load(*, path=None):
        return orig_load(path=target if path is None else path)

    monkeypatch.setattr(mc, "load_catalog", _patched_load)
    for attr in dir(mc):
        val = getattr(mc, attr, None)
        if isinstance(val, Path) and val.name == "models.json":
            monkeypatch.setattr(mc, attr, target)


# ---------------------------------------------------------------------------
# AT-AP01 · Single-edit model propagation witness
# ---------------------------------------------------------------------------

def test_at_ap01_single_edit_model_catalog_and_login_readers(tmp_path, monkeypatch):
    """AT-AP01 (AP-P1 core): temp models.json propagates through model_catalog,
    usage_db_login, and chatgpt_accounts with zero Python edits."""
    mc = _import_model_catalog()
    synth_path = _write_synthetic_models(tmp_path)

    # Direct path= parameter propagation on model_catalog
    assert "ultra" in mc.canonical_efforts(path=synth_path)
    assert mc.is_valid_claude_max_model("claude-opus-9-9", path=synth_path) is True
    assert "gpt-9-synth" in mc.chatgpt_public_models(path=synth_path)
    assert "gemini-4-neon-ultra" in mc.neon_transcript_models(path=synth_path)
    assert "gpt-9-synth" in mc.gpt_readable_prose_match(path=synth_path)["model_ids"]
    launch_desc = mc.claude_launch_descriptor(path=synth_path)
    assert any(
        (item["id"] if isinstance(item, dict) else item) == "claude-opus-9-9"
        for item in launch_desc.get("launch_suggestions", [])
    )
    nw_desc = mc.note_writer_descriptor(path=synth_path)
    assert any(
        (item["id"] if isinstance(item, dict) else item) == "claude-opus-9-9"
        for item in nw_desc.get("options", [])
    )
    proj = mc.app_metadata_projection(path=synth_path)
    assert "ultra" in proj["efforts"]["canonical"]
    assert "claude-opus-9-9" in proj["refine"]["providers"]["anthropic"]["models"]

    # Consumer propagation: usage_db_login + chatgpt_accounts
    _ensure_paths(SCRIPTS)
    import usage_db_login as udl
    import chatgpt_accounts as cga

    assert not hasattr(udl, "PUBLIC_MODELS"), "usage_db_login.PUBLIC_MODELS hardcoded set must be deleted"
    assert not hasattr(cga, "PUBLIC_MODELS"), "chatgpt_accounts must not retain imported PUBLIC_MODELS"

    _redirect_model_catalog(monkeypatch, mc, synth_path)

    db = sqlite3.connect(":memory:")
    for stmt in udl.SCHEMA:
        db.execute(stmt)
    now = 1_770_000_000.0
    call = {"id": "call-synth-1", "provider": "openai", "model": "gpt-9-synth", "timestamp": now - 10.0, "duration_ms": 1000}
    sample = {
        "schema": 1,
        "observed_at_ms": round((now - 11.0) * 1000),
        "pid": 1234,
        "provider": "openai",
        "model": "openai/gpt-9-synth#high",
        "kind": "primary",
        "connection": "credential",
        "method": "oauth",
        "credential_id": "cred_synth_1",
    }
    udl.record_sampled_login_success(db, call, [sample], overlaps=[])
    row = db.execute("SELECT model, category FROM chatgpt_login_observations WHERE call_id=?", ("call-synth-1",)).fetchone()
    assert row == ("gpt-9-synth", "success"), f"usage_db_login did not propagate synthetic gpt-9-synth: {row!r}"

    obs = cga._latest_login_observation(db, "success", "cred_synth_1", now, now + 5.0)
    assert obs is not None and obs["model"] == "gpt-9-synth", (
        f"chatgpt_accounts._latest_login_observation did not propagate synthetic gpt-9-synth: {obs!r}"
    )


def test_at_ap01_single_edit_neon_usage_propagation(tmp_path, monkeypatch):
    """AT-AP01 (AP-P3 seam): synthetic Neon effort `ultra` in temp models.json propagates
    through oc_usage_neon._call with zero Python edits (green once AP-P3 joins)."""
    mc = _import_model_catalog()
    synth_path = _write_synthetic_models(tmp_path)
    _redirect_model_catalog(monkeypatch, mc, synth_path)

    _ensure_paths(SCRIPTS)
    import oc_usage_neon as oun

    assert not hasattr(oun, "MODELS"), "oc_usage_neon.MODELS hardcoded set must be deleted"
    row = {
        "type": "PLANNER_RESPONSE",
        "source": "MODEL",
        "status": "DONE",
        "model": "gemini-4-neon-ultra",
        "step_index": 3,
        "created_at": "2026-12-11T12:00:00Z",
        "input_tokens": 1000,
        "cache_read_tokens": 200,
        "output_tokens": 50,
    }
    parsed = oun._call(row, "native-synth-1")
    assert parsed is not None and parsed["model"] == "gemini-4-neon-ultra"


def test_at_ap01_single_edit_pane_and_metadata_propagation(tmp_path, monkeypatch):
    """AT-AP01 (AP-P4 seam): synthetic claude-opus-9-9 & effort ultra in temp models.json
    propagate through claude_launch, note_writer, and GET /api/app/metadata (green once AP-P4 joins)."""
    mc = _import_model_catalog()
    synth_path = _write_synthetic_models(tmp_path)
    _redirect_model_catalog(monkeypatch, mc, synth_path)

    _ensure_paths(SCRIPTS, PANE)
    import claude_launch
    import note_writer
    import server as pane_server

    # claude_launch.launch_defaults_payload()
    assert hasattr(claude_launch, "launch_defaults_payload"), "claude_launch.launch_defaults_payload() missing (AP-P4)"
    defaults = claude_launch.launch_defaults_payload()
    claude_models = defaults.get("models") or defaults.get("claude", {}).get("models") or []
    assert any(
        (m["id"] if isinstance(m, dict) else m) == "claude-opus-9-9" for m in claude_models
    ), f"claude-opus-9-9 missing from launch_defaults_payload: {defaults!r}"
    assert "ultra" in (defaults.get("efforts") or []), f"ultra missing from efforts: {defaults!r}"

    # note_writer.parse_choice()
    model, effort = note_writer.parse_choice("claude-opus-9-9:ultra")
    assert (model, effort) == ("claude-opus-9-9", "ultra")

    # Live HTTP GET /api/app/metadata
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), pane_server.Handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            conn.request("GET", "/api/app/metadata", headers={"Host": f"127.0.0.1:{port}"})
            resp = conn.getresponse()
            body = resp.read().decode("utf-8", errors="replace")
            assert resp.status == 200, f"GET /api/app/metadata returned {resp.status}: {body[:300]}"
            payload = json.loads(body)
        finally:
            conn.close()
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)

    assert payload.get("schema_version") == 1
    models = payload["models"]
    assert "ultra" in models["efforts"]["canonical"]
    assert "claude-opus-9-9" in models["refine"]["providers"]["anthropic"]["models"]
    assert "ultra" in models["antigravity"]["models"]["gemini-4-neon"]["efforts"]


def test_at_ap01_single_edit_readable_prose_ts_propagation(tmp_path):
    """AT-AP01 (AP-P4 seam): synthetic gpt-9-synth in temp models.json propagates through
    plugins/readable-prose.ts isGptModel() with zero TS edits (green once AP-P4 joins)."""
    node = shutil.which("node")
    assert node, "WSL node must be available on PATH"
    assert (REPO / "plugins" / "companion-schema.ts").is_file(), "plugins/companion-schema.ts missing (needs PB-P5 + AP-P4)"
    assert PROMPT_RULES_JSON.is_file(), "config/prompt_rules.json missing (needs PB-P5)"
    synth_path = _write_synthetic_models(tmp_path)

    staged = tmp_path / "repo"
    (staged / "config").mkdir(parents=True)
    shutil.copy2(synth_path, staged / "config" / "models.json")
    shutil.copy2(PROMPT_RULES_JSON, staged / "config" / "prompt_rules.json")
    shutil.copytree(REPO / "plugins", staged / "plugins")

    plugin_url = (staged / "plugins" / "readable-prose.ts").as_uri()
    js = (
        f"import {{ isGptModel }} from {json.dumps(plugin_url)};\n"
        "const hit = isGptModel({ providerID: 'openai', id: 'gpt-9-synth' });\n"
        "const miss = isGptModel({ providerID: 'openai', id: 'not-a-gpt-9-synth' });\n"
        "console.log(JSON.stringify({ hit, miss }));\n"
    )
    proc = subprocess.run([node, "--input-type=module", "-e", js], capture_output=True, text=True, timeout=20, check=False)
    assert proc.returncode == 0, f"readable-prose.ts probe failed: {proc.stderr}\n{proc.stdout}"
    res = json.loads(proc.stdout.strip())
    assert res == {"hit": True, "miss": False}, f"synthetic gpt-9-synth did not propagate through readable-prose.ts: {res!r}"


# ---------------------------------------------------------------------------
# AT-AP02 · Fail-closed schema validation, stdlib isolation, stat cache, zero twin
# ---------------------------------------------------------------------------

def test_at_ap02_fail_closed_schema_validation_and_zero_twin(tmp_path):
    """AT-AP02: corrupt JSON, wrong schema, invalid effort, rewrite_providers outside
    refine.providers, invalid launch/note_writer default effort all raise InvalidModelsConfig(ValueError);
    config/models.toml must NOT exist."""
    mc = _import_model_catalog()
    assert not MODELS_TOML.exists(), f"AP-Q1 violation: forbidden twin {MODELS_TOML} exists"
    assert MODELS_JSON.is_file(), f"missing {MODELS_JSON}"
    assert issubclass(mc.InvalidModelsConfig, ValueError)

    base = json.loads(MODELS_JSON.read_text(encoding="utf-8"))
    assert base.get("schema") == "models-catalog/1"

    # Corrupt JSON
    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(mc.InvalidModelsConfig):
        mc.load_catalog(path=corrupt)

    # Missing file
    with pytest.raises(mc.InvalidModelsConfig):
        mc.load_catalog(path=tmp_path / "does_not_exist.json")

    def _check_invalid(label: str, mutate):
        bad = copy.deepcopy(base)
        mutate(bad)
        p = tmp_path / f"bad_{label}.json"
        p.write_text(json.dumps(bad), encoding="utf-8")
        with pytest.raises(mc.InvalidModelsConfig, match=r".+"):
            mc.load_catalog(path=p)

    _check_invalid("wrong_schema", lambda d: d.__setitem__("schema", "models-catalog/999"))
    _check_invalid("empty_efforts", lambda d: d["efforts"].__setitem__("canonical", []))
    _check_invalid("bad_launch_effort", lambda d: d["claude_max"]["launch_default"].__setitem__("effort", "ultracode"))
    _check_invalid("bad_nw_effort", lambda d: d["claude_max"]["note_writer"]["default"].__setitem__("effort", "bogus"))
    _check_invalid("bad_rewrite_provider", lambda d: d["read_aloud"]["rewrite_providers"].append("ghost_provider"))
    _check_invalid("bad_rewrite_thinking", lambda d: d["read_aloud"]["rewrite_thinking"].append("ultracode"))
    _check_invalid("bad_agy_effort", lambda d: d["antigravity"]["launch_default"].__setitem__("effort", "turbo"))
    _check_invalid("missing_gpt_prose", lambda d: d.pop("gpt_readable_prose"))


def test_at_ap02_stdlib_isolation_and_stat_cache_budget(tmp_path, monkeypatch):
    """AT-AP02: bare `python3 -I` imports model_catalog with zero third-party/tomllib/engine deps;
    default-path stat-key cache performs <= 1 os.stat and 0 Path.resolve() per call and reloads on mtime/size change."""
    mc = _import_model_catalog()
    assert MODELS_JSON.is_file(), f"missing {MODELS_JSON}"

    # 1. Bare python3 -I import & zero forbidden modules
    code = (
        f"import sys; sys.path.insert(0, {str(SCRIPTS)!r}); "
        "import model_catalog; "
        "proj = model_catalog.app_metadata_projection(); "
        "assert isinstance(proj, dict) and 'efforts' in proj and 'refine' in proj; "
        "bad = [m for m in sys.modules if m == 'tomllib' or m == 'engine' or m.startswith('engine.')]; "
        "assert not bad, f'unexpected imports: {bad}'; "
        "print('OK')"
    )
    proc = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=15, check=False)
    assert proc.returncode == 0 and proc.stdout.strip() == "OK", f"python3 -I failed: {proc.stderr}\n{proc.stdout}"

    # 2. Warm default-path call budget: <= 1 os.stat and 0 Path.resolve()
    mc.load_catalog()  # prime
    stat_calls = 0
    resolve_calls = 0
    orig_os_stat = os.stat
    orig_path_stat = Path.stat
    orig_path_resolve = Path.resolve

    def _count_os_stat(*args, **kwargs):
        nonlocal stat_calls
        stat_calls += 1
        return orig_os_stat(*args, **kwargs)

    def _count_path_stat(self, *args, **kwargs):
        nonlocal stat_calls
        stat_calls += 1
        return orig_path_stat(self, *args, **kwargs)

    def _count_resolve(self, *args, **kwargs):
        nonlocal resolve_calls
        resolve_calls += 1
        return orig_path_resolve(self, *args, **kwargs)

    monkeypatch.setattr(os, "stat", _count_os_stat)
    monkeypatch.setattr(Path, "stat", _count_path_stat)
    monkeypatch.setattr(Path, "resolve", _count_resolve)
    mc.load_catalog()
    assert stat_calls <= 1, f"warm default-path load_catalog used {stat_calls} stat calls (budget <= 1)"
    assert resolve_calls == 0, f"warm default-path load_catalog called Path.resolve() {resolve_calls} times (budget 0)"

    # 3. Live reload when temp file changes size/mtime
    monkeypatch.undo()
    temp_file = tmp_path / "reload_models.json"
    data = json.loads(MODELS_JSON.read_text(encoding="utf-8"))
    temp_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
    assert "gpt-9-reload" not in mc.chatgpt_public_models(path=temp_file)

    data["chatgpt_login"]["public_models"].append("gpt-9-reload")
    temp_file.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    st = temp_file.stat()
    os.utime(temp_file, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    assert "gpt-9-reload" in mc.chatgpt_public_models(path=temp_file)
