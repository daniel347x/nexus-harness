"""`oc.sh provider_check`: direct one-fetch catalog, exact-id list costs, agent_catalog only, loud --live."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_provider_check as check  # noqa: E402
import transport_routes as tr  # noqa: E402
import usage_db_prices as prices  # noqa: E402

_ROUTES = tr.load_routes()
HEADER_MS = _ROUTES["default_timeout_ms"]
CHUNK_MS = _ROUTES["default_chunk_timeout_ms"]

PROFILES = [
    {"name": "DeepSeek V4.1", "match": "deepseek-v4\\.1", "handoff": 0.6, "land_by": 0.65},
    {"name": "fallback", "match": ".", "handoff": 0.6, "land_by": 0.65},
]
CATALOG = {
    "opencode-go": {
        "npm": "@ai-sdk/openai-compatible",
        "api": "https://opencode.ai/zen/go/v1",
        "models": {
            "deepseek-v4.1-flash": {"cost": {"input": 0.15, "output": 0.6, "cache_read": 0.003}},
            "glm-5.3-flash": {"cost": {"input": 0, "output": 0, "cache_read": 0}},
        },
    }
}
ROUTES = {"go": "https://opencode.ai", "zai": "https://api.z.ai"}
GOOD = {
    "providers": {
        "opencode-go": {
            "settings": {
                "baseURL": "http://127.0.0.1:4097/go/zen/go/v1",
                "headerTimeout": HEADER_MS,
                "chunkTimeout": CHUNK_MS,
            }
        }
    }
}
V2 = {
    "commandcode": {
        "id": "commandcode",
        "name": "CommandCode",
        "models": {
            "deepseek/deepseek-v4.1-flash": {
                "id": "deepseek/deepseek-v4.1-flash",
                "cost": {"text": {"input": {"price": 0.15, "cache": {"read": 0.003}}, "output": {"price": 0.6}}},
                "limit": {"context": 1000000},
                "api": {
                    "chat-completions": {
                        "base_url": "https://api.commandcode.ai/provider/v1",
                        "sdk": {"aisdk": "@ai-sdk/openai-compatible"},
                    }
                },
            }
        },
    }
}
CMDCODE = {
    "providers": {
        "commandcode": {
            "settings": {
                "baseURL": "http://127.0.0.1:4097/cmdcode/provider/v1",
                "headerTimeout": HEADER_MS,
                "chunkTimeout": CHUNK_MS,
            }
        }
    }
}


def _rows(tmp_path, provider="opencode-go", **overrides):
    kwargs = dict(
        config=GOOD,
        catalog=CATALOG,
        routes=ROUTES,
        agents=[("quick-ds41go-flash", "deepseek-v4.1-flash")],
        profiles=PROFILES,
        readers=["opencode-go adapter"],
        db=tmp_path / "absent.sqlite",
    )
    kwargs.update(overrides)
    return {(row["piece"], row["level"]): row["message"] for row in check.check_provider(provider, **kwargs)}


def test_a_complete_hookup_has_no_failure(tmp_path):
    rows = _rows(tmp_path)
    assert not [key for key in rows if key[1] == "fail"]
    assert rows[("route", "ok")] == "proxy route go → https://opencode.ai/zen/go/v1"
    assert ("upstream", "warn") not in rows
    assert ("prices", "ok") in rows and "catalog list price now" in rows[("prices", "ok")]
    assert ("reader", "ok") in rows


def test_missing_route_config_and_timeouts_fail(tmp_path):
    assert ("route", "fail") in _rows(tmp_path, routes={"zai": "https://api.z.ai"})
    assert ("config", "fail") in _rows(tmp_path, config={"providers": {}})
    slow = {"providers": {"opencode-go": {"settings": {**GOOD["providers"]["opencode-go"]["settings"], "chunkTimeout": 300000}}}}
    assert "chunkTimeout" in _rows(tmp_path, config=slow)[("timeouts", "fail")]


def test_direct_and_mismatched_upstreams_warn(tmp_path):
    direct = {"providers": {"opencode-go": {"settings": {"headerTimeout": HEADER_MS, "chunkTimeout": CHUNK_MS}}}}
    assert ("route", "warn") in _rows(tmp_path, config=direct)
    assert ("route", "info") in _rows(
        tmp_path,
        provider="xai",
        config={"providers": {"xai": direct["providers"]["opencode-go"]}},
        catalog={"xai": {"models": {}}},
        agents=[],
    )
    wrong = {
        "providers": {
            "opencode-go": {
                "settings": {**GOOD["providers"]["opencode-go"]["settings"], "baseURL": "http://127.0.0.1:4097/go/zen/v1"}
            }
        }
    }
    assert ("upstream", "warn") in _rows(tmp_path, config=wrong)


def test_fallback_profile_fails_and_zero_price_or_no_reader_warn(tmp_path):
    rows = _rows(tmp_path, agents=[("quick-glm53go-flash", "glm-5.3-flash")], readers=[])
    assert ("profile", "fail") in rows
    assert ("prices", "warn") in rows and "unpriced" in rows[("prices", "warn")]
    assert ("reader", "warn") in rows


def test_unknown_provider_needs_a_definition(tmp_path):
    rows = _rows(tmp_path, provider="commandcode", catalog={}, agents=[], config={"providers": {"commandcode": {"settings": {}}}})
    assert ("catalog", "fail") in rows
    custom = {
        "providers": {
            "commandcode": {
                "package": "@ai-sdk/openai-compatible",
                "models": {"m": {}},
                "settings": {
                    "baseURL": "http://127.0.0.1:4097/commandcode/provider/v1",
                    "headerTimeout": HEADER_MS,
                    "chunkTimeout": CHUNK_MS,
                },
            }
        }
    }
    rows = _rows(
        tmp_path,
        provider="commandcode",
        catalog={},
        agents=[],
        config=custom,
        routes={"commandcode": "https://api.commandcode.ai"},
    )
    assert ("catalog", "ok") in rows and ("route", "ok") in rows


def test_v2_catalog_file_and_direct_fetch_no_snapshot_or_fallback(tmp_path):
    path = tmp_path / "api.json"
    path.write_text(json.dumps(V2), encoding="utf-8")
    catalog, err = check._catalog(path)
    assert err is None
    assert catalog["commandcode"]["npm"] == "@ai-sdk/openai-compatible"
    assert catalog["commandcode"]["api"] == "https://api.commandcode.ai/provider/v1"
    assert catalog["commandcode"]["models"]["deepseek/deepseek-v4.1-flash"]["cost"] == {
        "input": 0.15,
        "cache_read": 0.003,
        "cache_write": 0.15,
        "output": 0.6,
    }
    rows = _rows(
        tmp_path,
        provider="commandcode",
        catalog=catalog,
        config=CMDCODE,
        routes={"cmdcode": "https://api.commandcode.ai"},
        agents=[("quick-ds41cmdcode-flash", "deepseek/deepseek-v4.1-flash")],
    )
    assert rows[("catalog", "ok")] == "catalog provider · chat-completions https://api.commandcode.ai/provider/v1"
    assert ("prices", "ok") in rows

    # Failed direct fetch marks catalog fail and every price not known naming the error
    fetch_calls = []

    def boom(url):
        fetch_calls.append(url)
        raise OSError("network down")

    failed_rows = _rows(tmp_path, catalog=None, catalog_fetcher=boom)
    assert fetch_calls == [prices.CATALOG_URL]
    assert ("catalog", "fail") in failed_rows and "OSError" in failed_rows[("catalog", "fail")]
    assert ("prices", "warn") in failed_rows and "not known" in failed_rows[("prices", "warn")]


def test_list_cost_is_exact_id_only_no_dated_split_and_no_fast_strip():
    cat_models = {
        "deepseek-v4.1-flash": {"cost": {"input": 0.15, "output": 0.6, "cache_read": 0.003}},
    }
    assert check._list_cost("opencode-go", "deepseek-v4.1-flash", {}, cat_models, {}) is not None
    assert check._list_cost("opencode-go", "deepseek-v4.1-flash-20261201", {}, cat_models, {}) is None
    assert check._list_cost("opencode-go", "deepseek-v4.1-flash-fast", {}, cat_models, {}) is None


def test_corrupt_usage_db_fails_loudly_instead_of_swallowing_sqlite_error(tmp_path):
    bad_db = tmp_path / "corrupt.sqlite"
    bad_db.write_bytes(b"not a sqlite file")
    rows = _rows(tmp_path, db=bad_db)
    assert ("ledger", "fail") in rows and "not known" in rows[("ledger", "fail")]


def test_check_live_fails_loudly_when_opencode_or_proxy_unreachable():
    rows = check.check_live(
        "opencode-go",
        get_integrations=lambda: (_ for _ in ()).throw(ConnectionRefusedError("oc down")),
        get_proxy_status=lambda: (_ for _ in ()).throw(OSError("proxy down")),
    )
    assert [r["level"] for r in rows] == ["fail", "fail"]
    assert "ConnectionRefusedError" in rows[0]["message"]
    assert "OSError" in rows[1]["message"]


def test_exact_profile_ids_beat_pattern_fallback(tmp_path):
    profiles = [
        {"name": "Renamed Model Profile", "ids": ["opencode-go/custom-renamed-id"], "match": "never-matches",
         "conductor": 0.70, "handoff": 0.60, "land_by": 0.65},
        {"name": "fallback", "match": ".*", "conductor": 0.70, "handoff": 0.60, "land_by": 0.65, "fallback": True},
    ]
    rows = _rows(tmp_path, agents=[("quick-renamed", "custom-renamed-id")], profiles=profiles)
    assert ("profile", "ok") in rows
    assert "Renamed Model Profile" in rows[("profile", "ok")]
