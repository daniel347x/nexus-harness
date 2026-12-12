"""`oc.sh provider_check`: each recipe piece is reported, and a missing required piece fails."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_provider_check as check  # noqa: E402
import usage_db_prices as prices  # noqa: E402

PROFILES = [{"name": "DeepSeek V4.1", "match": "deepseek-v4\\.1", "handoff": 0.6, "land_by": 0.65},
            {"name": "fallback", "match": ".", "handoff": 0.6, "land_by": 0.65}]
CATALOG = {"opencode-go": {"npm": "@ai-sdk/openai-compatible", "api": "https://opencode.ai/zen/go/v1",
                           "models": {"deepseek-v4.1-flash": {"cost": {"input": 0.15, "output": 0.6, "cache_read": 0.003}},
                                      "glm-5.3-flash": {"cost": {"input": 0, "output": 0, "cache_read": 0}}}}}
ROUTES = {"go": "https://opencode.ai", "zai": "https://api.z.ai"}
GOOD = {"providers": {"opencode-go": {"settings": {"baseURL": "http://127.0.0.1:4097/go/zen/go/v1",
                                                   "headerTimeout": 3600000, "chunkTimeout": 3600000}}}}
# OpenCode 2.3's v2 shape: the package and endpoint sit on the model's API, the price under cost.text.
V2 = {"commandcode": {"id": "commandcode", "name": "CommandCode", "models": {
    "deepseek/deepseek-v4.1-flash": {
        "id": "deepseek/deepseek-v4.1-flash",
        "cost": {"text": {"input": {"price": 0.15, "cache": {"read": 0.003}}, "output": {"price": 0.6}}},
        "limit": {"context": 1000000},
        "api": {"chat-completions": {"base_url": "https://api.commandcode.ai/provider/v1",
                                     "sdk": {"aisdk": "@ai-sdk/openai-compatible"}}}}}}}
CMDCODE = {"providers": {"commandcode": {"settings": {"baseURL": "http://127.0.0.1:4097/cmdcode/provider/v1",
                                                       "headerTimeout": 3600000, "chunkTimeout": 3600000}}}}


def _rows(tmp_path, provider="opencode-go", **overrides):
    kwargs = dict(config=GOOD, catalog=CATALOG, routes=ROUTES, agents=[("quick-ds41go-flash", "deepseek-v4.1-flash")],
                  profiles=PROFILES, readers=["ledger:go"], db=tmp_path / "absent.sqlite")
    kwargs.update(overrides)
    return {(row["piece"], row["level"]): row["message"] for row in check.check_provider(provider, **kwargs)}


def test_a_complete_hookup_has_no_failure(tmp_path):
    rows = _rows(tmp_path)
    assert not [key for key in rows if key[1] == "fail"]
    assert rows[("route", "ok")] == "proxy route go → https://opencode.ai/zen/go/v1"
    assert ("upstream", "warn") not in rows
    assert ("prices", "ok") in rows and ("reader", "ok") in rows


def test_missing_route_config_and_timeouts_fail(tmp_path):
    assert ("route", "fail") in _rows(tmp_path, routes={"zai": "https://api.z.ai"})
    assert ("config", "fail") in _rows(tmp_path, config={"providers": {}})
    slow = {"providers": {"opencode-go": {"settings": {**GOOD["providers"]["opencode-go"]["settings"], "chunkTimeout": 300000}}}}
    assert "chunkTimeout" in _rows(tmp_path, config=slow)[("timeouts", "fail")]


def test_direct_and_mismatched_upstreams_warn(tmp_path):
    direct = {"providers": {"opencode-go": {"settings": {"headerTimeout": 3600000, "chunkTimeout": 3600000}}}}
    assert ("route", "warn") in _rows(tmp_path, config=direct)
    assert ("route", "info") in _rows(tmp_path, provider="xai", config={"providers": {"xai": direct["providers"]["opencode-go"]}},
                                      catalog={"xai": {"models": {}}}, agents=[])
    wrong = {"providers": {"opencode-go": {"settings": {**GOOD["providers"]["opencode-go"]["settings"],
                                                         "baseURL": "http://127.0.0.1:4097/go/zen/v1"}}}}
    assert ("upstream", "warn") in _rows(tmp_path, config=wrong)


def test_fallback_profile_fails_and_zero_price_or_no_reader_warn(tmp_path):
    rows = _rows(tmp_path, agents=[("quick-glm53go-flash", "glm-5.3-flash")], readers=[])
    assert ("profile", "fail") in rows          # glm-5.3-flash hits only the fallback row here
    assert ("prices", "warn") in rows           # a $0 catalog price is no list price
    assert "invisible" in rows[("reader", "warn")]


def test_unknown_provider_needs_a_definition(tmp_path):
    rows = _rows(tmp_path, provider="commandcode", catalog={}, agents=[],
                 config={"providers": {"commandcode": {"settings": {}}}})
    assert ("catalog", "fail") in rows
    custom = {"providers": {"commandcode": {"package": "@ai-sdk/openai-compatible", "models": {"m": {}},
                                            "settings": {"baseURL": "http://127.0.0.1:4097/commandcode/provider/v1",
                                                         "headerTimeout": 3600000, "chunkTimeout": 3600000}}}}
    rows = _rows(tmp_path, provider="commandcode", catalog={}, agents=[], config=custom,
                 routes={"commandcode": "https://api.commandcode.ai"})
    assert ("catalog", "ok") in rows and ("route", "ok") in rows


def test_real_proxy_routes_parse_without_importing_the_proxy():
    import transport_routes as tr
    routes = {row["route_id"]: row["upstream_base"] for row in tr.load_routes()["routes"]}
    assert routes["zai"] == "https://api.z.ai" and routes["kimi"] == "https://api.kimi.ai"


def test_the_v2_catalog_is_read_in_place_of_the_stale_v1_file(tmp_path):
    path = tmp_path / "api.json"
    path.write_text(json.dumps(V2), encoding="utf-8")
    catalog = check._catalog(path)
    assert catalog["commandcode"]["npm"] == "@ai-sdk/openai-compatible"
    assert catalog["commandcode"]["api"] == "https://api.commandcode.ai/provider/v1"
    assert catalog["commandcode"]["models"]["deepseek/deepseek-v4.1-flash"]["cost"] == {
        "input": 0.15, "cache_read": 0.003, "cache_write": 0.15, "output": 0.6}
    rows = _rows(tmp_path, provider="commandcode", catalog=catalog, config=CMDCODE,
                 routes={"cmdcode": "https://api.commandcode.ai"},
                 agents=[("quick-ds41cmdcode-flash", "deepseek/deepseek-v4.1-flash")])
    assert rows[("catalog", "ok")] == ("catalog provider · chat-completions "
                                       "https://api.commandcode.ai/provider/v1")
    assert ("upstream", "warn") not in rows           # the route's origin is the catalog's own endpoint
    assert ("prices", "ok") in rows                   # the LIST_PRICES row, not the catalog, prices it
    assert ("catalog-src", "warn") not in rows


def test_a_degraded_catalog_is_named_and_the_live_integrations_still_recognize_a_provider(tmp_path, monkeypatch):
    monkeypatch.setattr(prices, "load_catalog", lambda path=None: prices.Catalog(
        {}, source="legacy v1 catalog ~/.cache/opencode/models.json (written 2026-10-07): the v2 feed failed",
        degraded=True))
    monkeypatch.setattr(check, "_live_providers", lambda: ["commandcode"])
    rows = _rows(tmp_path, provider="commandcode", catalog=None, config=CMDCODE,
                 routes={"cmdcode": "https://api.commandcode.ai"}, agents=[])
    assert rows[("catalog", "ok")].startswith("a live OpenCode integration")
    assert "legacy v1 catalog" in rows[("catalog-src", "warn")]


def test_exact_profile_ids_beat_pattern_fallback(tmp_path):
    profiles = [
        {"name": "Renamed Model Profile", "ids": ["opencode-go/custom-renamed-id"], "match": "never-matches",
         "conductor": 0.70, "handoff": 0.60, "land_by": 0.65},
        {"name": "fallback", "match": ".*", "conductor": 0.70, "handoff": 0.60, "land_by": 0.65, "fallback": True},
    ]
    rows = _rows(tmp_path, agents=[("quick-renamed", "custom-renamed-id")], profiles=profiles)
    assert ("profile", "ok") in rows
    assert "Renamed Model Profile" in rows[("profile", "ok")]
