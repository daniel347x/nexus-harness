#!/usr/bin/env python3
"""Dry-run check that a subscription provider is wired up: `oc.sh provider_check PROVIDER`.

PROVIDER is an OpenCode provider id (`opencode-go`, `zai-coding-plan`, …). Local configuration checks
(config/opencode.json, transport_routes.json, agent_catalog, context_profiles.json, declared adapters,
read-only usage.sqlite) stay separate from `--live` checks (OpenCode's public /api/integration and
proxy /_proxy/status, failing loudly with non-zero exit when unreachable). The model catalog is read
once directly via `usage_db_prices._fetch_catalog(CATALOG_URL)` + `normalize_catalog` (or `--catalog FILE`)
with zero snapshot cache, zero memo, and zero legacy fallback. Prices use exact model id lookup only.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))

import agent_catalog  # noqa: E402 - the one config/agents.toml reader for registered agent models
import oc_common  # noqa: E402
import transport_routes as tr  # noqa: E402

PROXY_ORIGIN = tr.load_routes()["proxy_origin"]
_ROUTES = tr.load_routes()
HEADER_TIMEOUT_MS = _ROUTES["default_timeout_ms"]
CHUNK_TIMEOUT_MS = _ROUTES["default_chunk_timeout_ms"]
MARK = {"ok": "✅", "warn": "⚠️", "fail": "❌", "info": "·"}


def _catalog(
    path: Path | None = None,
    *,
    fetcher: Callable[[str], Any] | None = None,
) -> tuple[dict | None, str | None]:
    """Read the OpenCode model catalog once directly (or from `--catalog FILE`); zero snapshot or fallback."""
    import usage_db_prices as prices

    try:
        if path is not None:
            raw = json.loads(Path(path).read_text(encoding="utf-8"))
        else:
            raw = (fetcher or prices._fetch_catalog)(prices.CATALOG_URL)
        normalized = prices.normalize_catalog(raw)
    except Exception as exc:  # noqa: BLE001 - report explicit not_known naming the error type
        return None, f"not known ({type(exc).__name__}: {exc})"
    if not isinstance(normalized, dict):
        return None, "not known (catalog normalized to non-object)"
    return normalized, None


def _agents(provider: str) -> list[tuple[str, str]]:
    """(agent name, model id) for OpenCode agents from config/agents.toml via agent_catalog only (zero .md scraping)."""
    return [
        (spec.name, spec.model.split("/", 1)[1] + (f"#{spec.effort}" if spec.effort else ""))
        for spec in agent_catalog.opencode_agents()
        if spec.model and spec.model.startswith(provider + "/")
    ]


def _readers(provider: str) -> list[str]:
    """Built-in provider adapters whose declared model families cover this provider (zero subscriptions.json read)."""
    import oc_subscriptions as subs

    readers = []
    for name in subs.PROVIDERS:
        if name == "ledger":
            continue
        if f"{provider}/" in subs._static_capabilities(name, None).get("model_families", []):
            readers.append(f"{name} adapter")
    return readers


def _list_cost(provider: str, model: str, overrides: dict, catalog_models: dict, config_models: dict) -> dict | None:
    """Exact-model-id list price now (override -> catalog -> config); zero suffix strip or dated-family proxy."""
    if (provider, model) in overrides:
        return overrides[(provider, model)][0]
    cost = (catalog_models.get(model) or config_models.get(model) or {}).get("cost") or {}
    complete = all(key in cost for key in ("input", "output", "cache_read"))
    return cost if complete and any(cost.get(key) for key in ("input", "output", "cache_read")) else None


def _usage_rows(provider: str, db: Path) -> tuple[str, Any]:
    """Read 7-day call counts read-only from usage.sqlite; report explicit not_known on sqlite3.Error."""
    if not db.exists():
        return "absent", None
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            calls, unpriced = con.execute(
                "SELECT COUNT(*), SUM(CASE WHEN api_proxy_usd IS NULL AND usage_known = 1 THEN 1 ELSE 0 END) "
                "FROM calls WHERE provider = ? AND timestamp >= ?",
                (provider, time.time() - 7 * 86400),
            ).fetchone()
        finally:
            con.close()
    except sqlite3.Error as exc:
        return "error", f"not known: usage database read failed ({type(exc).__name__})"
    return "ok", (int(calls or 0), int(unpriced or 0))


# @beacon[
#   id=oc-provider-check@check_provider,
#   slice_labels=opc-basic,opc-agents-prompts,opc-provider-billing,opc-proxy-plugins,
#   kind=ast,
#   comment=Declared provider wiring check: direct catalog fetch or --catalog FILE, exact model prices, agent_catalog registration and config/context_profiles.json matching through oc_common, built-in adapter declarations and read-only usage counts; a profile finding names that JSON table as its remedy, without changing admission or reading live OpenCode/proxy endpoints.,
# ]
def check_provider(
    provider: str,
    *,
    config: dict | None = None,
    catalog: dict | None = None,
    catalog_path: Path | None = None,
    catalog_error: str | None = None,
    catalog_fetcher: Callable[[str], Any] | None = None,
    routes: dict | None = None,
    agents: list | None = None,
    profiles: list | None = None,
    readers: list | None = None,
    db: Path | None = None,
) -> list[dict]:
    """Check declared wiring, config/context_profiles.json and exact catalog prices without live OpenCode/proxy reads."""
    rows: list[dict] = []

    def add(level: str, piece: str, message: str) -> None:
        rows.append({"level": level, "piece": piece, "message": message})

    if config is None and routes is None:
        findings = tr.check_opencode_config_parity(REPO / "config/opencode.json")
        if findings:
            add("fail", "parity", "; ".join(findings))
    config = config if config is not None else json.loads((REPO / "config/opencode.json").read_text(encoding="utf-8"))
    if catalog is None and catalog_error is None:
        catalog, catalog_error = _catalog(catalog_path, fetcher=catalog_fetcher)
    routes = routes if routes is not None else {r["route_id"]: r["upstream_base"] for r in tr.load_routes()["routes"]}
    direct_on_purpose = tr.direct_on_purpose_map()
    entry = (config.get("providers") or {}).get(provider)
    canonical = (entry or {}).get("canonical")
    source = (catalog.get(canonical or provider) or {}) if isinstance(catalog, dict) else {}

    if catalog is None:
        add("fail", "catalog", f"catalog {catalog_error}")
    elif catalog.get(provider):
        if source.get("api_derived") and source.get("api"):
            add("ok", "catalog", f"catalog provider · chat-completions {source['api']}")
        else:
            add("ok", "catalog", f"catalog provider · {source.get('npm') or 'package ?'} · {source.get('api') or 'no api URL'}")
    elif canonical and source:
        add("ok", "catalog", f"twin of catalog provider {canonical} (its own credential and integration id {provider})")
    elif entry and entry.get("package") and entry.get("models"):
        add("ok", "catalog", f"custom provider · {entry['package']} · {len(entry['models'])} model(s) in config")
    else:
        add(
            "fail",
            "catalog",
            "not in OpenCode's catalog: define it in config/opencode.json with package, "
            "settings.baseURL and models (or canonical: ‹catalog id› for a second account)",
        )

    if entry is None:
        add("fail", "config", f"no providers.{provider} entry in config/opencode.json")
        settings = {}
    else:
        add("ok", "config", f"providers.{provider} in config/opencode.json")
        settings = entry.get("settings") or {}
    if entry is not None:
        bad = []
        if settings.get("headerTimeout") != HEADER_TIMEOUT_MS:
            bad.append(f"headerTimeout must be {HEADER_TIMEOUT_MS}")
        if settings.get("chunkTimeout") != CHUNK_TIMEOUT_MS:
            bad.append(f"chunkTimeout must be {CHUNK_TIMEOUT_MS}")
        add(
            "fail" if bad else "ok",
            "timeouts",
            f"{'; '.join(bad)} (headerTimeout stays above the proxy's ~25-minute backoff)"
            if bad
            else "headerTimeout and chunkTimeout match the route table",
        )

    base = settings.get("baseURL")
    upstream = None
    if entry is not None and not base:
        add(
            "info" if provider in direct_on_purpose else "warn",
            "route",
            direct_on_purpose.get(provider, "no baseURL: calls go direct, with no proxy backoff, request log or cache control"),
        )
    elif base and base.startswith(PROXY_ORIGIN + "/"):
        rest = base[len(PROXY_ORIGIN):]
        prefix = rest.lstrip("/").split("/", 1)[0]
        if prefix in routes and prefix != "v1":
            upstream = routes[prefix] + "/" + rest.lstrip("/").split("/", 1)[1] if "/" in rest.lstrip("/") else routes[prefix]
            add("ok", "route", f"proxy route {prefix} → {upstream}")
        elif rest.startswith("/v1"):
            upstream = "https://api.anthropic.com" + rest
            add("ok", "route", "unprefixed proxy route (Anthropic's default upstream)")
        else:
            add(
                "fail",
                "route",
                f"no transport route entry {prefix!r}: an unmatched path goes to Anthropic with this "
                "provider's headers; add it to config/transport_routes.json",
            )
    elif base:
        add("warn", "route", f"baseURL {base} bypasses the proxy (no backoff, request log or cache control)")
    expected = source.get("api")
    if upstream and expected:
        same = (
            urlsplit(upstream).netloc == urlsplit(expected).netloc
            if source.get("api_derived")
            else upstream.rstrip("/") == expected.rstrip("/")
        )
        if not same:
            add(
                "warn",
                "upstream",
                f"the proxy forwards to {upstream}, the catalog's endpoint is {expected}: "
                "confirm the plan's own endpoint (z.ai's plan has its own path)",
            )

    agents = agents if agents is not None else _agents(provider)
    if not agents:
        add("warn", "agents", f"no registered agent in config/agents.toml uses {provider}/…")
    else:
        add("ok", "agents", ", ".join(name for name, _ in agents))
    by_model: dict[str, list[str]] = {}
    for name, model in agents:
        by_model.setdefault(model.partition("#")[0], []).append(name)
    catalog_models = source.get("models") or {}
    config_models = (entry or {}).get("models") or {}
    profiles = profiles if profiles is not None else oc_common.context_profiles()
    from oc_common import match_context_profile, profile_target
    from usage_db_prices import LIST_PRICES

    for model, names in by_model.items():
        who = f"{model} ({', '.join(names)})"
        if catalog is not None and catalog_models and model not in catalog_models and model not in config_models:
            add(
                "warn",
                "model",
                f"{who}: not in the catalog response; `opencode models | grep {model}` on the "
                "live service decides, and restart_oc_server.sh --check fails an unusable agent",
            )
        hit = match_context_profile(profiles, model, provider=provider)
        if profiles and (hit is None or hit.get("fallback") or hit is profiles[-1]):
            add("fail", "profile", f"{who}: falls to the fallback context profile; add a matching entry in config/context_profiles.json")
        elif hit:
            conductor = profile_target(hit, int(hit.get("window") or 1_000_000), role="conductor")
            add(
                "ok",
                "profile",
                f"{who}: {hit['name']} (conductor {conductor} · primary {hit['handoff']} · worker {hit['land_by']})",
            )
        if catalog is None:
            add("warn", "prices", f"{model}: list price not known ({catalog_error})")
        else:
            cost = _list_cost(provider, model, LIST_PRICES, catalog_models, config_models)
            if cost:
                add(
                    "ok",
                    "prices",
                    f"{model}: catalog list price now — input {cost['input']} · "
                    f"cache read {cost['cache_read']} · output {cost['output']} $/M",
                )
            else:
                add(
                    "warn",
                    "prices",
                    f"{model}: unpriced (no exact-id catalog/config/override list price now)",
                )

    readers = readers if readers is not None else _readers(provider)
    add(
        "ok" if readers else "warn",
        "reader",
        "read by " + ", ".join(readers)
        if readers
        else "no built-in usage adapter covers this provider",
    )
    if db is None:
        from usage_db_store import DEFAULT_DB

        db = DEFAULT_DB
    usage_state, usage_payload = _usage_rows(provider, db)
    if usage_state == "ok":
        calls, unpriced = usage_payload
        add(
            "warn" if unpriced else "info",
            "ledger",
            f"usage database: {calls} call(s) in 7 days, {unpriced} without a price"
            if calls
            else "usage database: no calls yet in 7 days",
        )
    elif usage_state == "error":
        add("fail", "ledger", str(usage_payload))
    return rows


def check_live(
    provider: str,
    *,
    get_integrations: Callable[[], Any] | None = None,
    get_proxy_status: Callable[[], Any] | None = None,
) -> list[dict]:
    """Read live OpenCode public /api/integration and proxy /_proxy/status; fail loudly (never warn) on errors."""
    rows: list[dict] = []
    try:
        if get_integrations is not None:
            integrations = get_integrations()
        else:
            import oc_client

            integrations = oc_client.oc_get("/api/integration")
        if not isinstance(integrations, list):
            raise ValueError("unexpected integration list shape")
        row = next((i for i in integrations if isinstance(i, dict) and i.get("id") == provider), None)
        saved = [c for c in (row or {}).get("connections") or [] if isinstance(c, dict) and c.get("type") == "credential"]
        rows.append({
            "level": "ok" if saved else "fail",
            "piece": "credential",
            "message": (
                f"{len(saved)} saved credential(s) on integration {provider}"
                if saved
                else f"no saved credential on integration {provider}: sign in (opencode auth login, or "
                     "POST /api/integration/{id}/connect/key)"
            ),
        })
    except Exception as error:  # noqa: BLE001 - expose error type only; never print secrets or warn-swallow
        rows.append({
            "level": "fail",
            "piece": "credential",
            "message": f"not_known: OpenCode /api/integration unreachable ({type(error).__name__})",
        })
    try:
        if get_proxy_status is not None:
            payload = get_proxy_status()
        else:
            with urllib.request.urlopen(PROXY_ORIGIN + "/_proxy/status") as response:
                payload = json.loads(response.read())
        pid = payload.get("pid") if isinstance(payload, dict) else None
        rows.append({
            "level": "info",
            "piece": "proxy",
            "message": f"proxy answering (pid {pid}); a new route needs the proxy restarted before the config goes live",
        })
    except Exception as error:  # noqa: BLE001 - fail loudly under --live
        rows.append({
            "level": "fail",
            "piece": "proxy",
            "message": f"not_known: proxy /_proxy/status unreachable ({type(error).__name__})",
        })
    return rows


# @beacon[
#   id=oc-provider-check@main,
#   slice_labels=opc-basic,opc-provider-billing,
#   kind=ast,
#   comment=CLI entry point for oc.sh provider_check PROVIDER|--all [--catalog FILE] [--live] [--json]: fetches the model catalog once directly across all checked providers and exits non-zero on any local or --live failure.,
# ]
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="oc.sh provider_check", description=__doc__.split("\n\n")[0])
    parser.add_argument("provider", nargs="?", help="an OpenCode provider id, e.g. opencode-go")
    parser.add_argument("--all", action="store_true", help="every provider in config/opencode.json or a registered agent")
    parser.add_argument("--catalog", type=Path, default=None, help="explicit catalog JSON file instead of direct fetch")
    parser.add_argument("--live", action="store_true", help="also read OpenCode's /api/integration and proxy status (fails loudly when unreachable)")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if bool(args.provider) == args.all:
        parser.error("give one PROVIDER or --all")
    if args.all:
        config = json.loads((REPO / "config/opencode.json").read_text(encoding="utf-8"))
        names = set(config.get("providers") or {})
        for spec in agent_catalog.opencode_agents():
            if spec.model and "/" in spec.model:
                names.add(spec.model.split("/", 1)[0])
        providers = sorted(names)
    else:
        providers = [args.provider]
    catalog, catalog_error = _catalog(args.catalog)
    report, failed = {}, False
    for provider in providers:
        rows = check_provider(provider, catalog=catalog, catalog_error=catalog_error) + (
            check_live(provider) if args.live else []
        )
        report[provider] = rows
        failed = failed or any(row["level"] == "fail" for row in rows)
    if args.json:
        print(json.dumps(report, indent=1, ensure_ascii=False))
    else:
        for provider, rows in report.items():
            print(f"{provider}")
            for row in rows:
                print(f"  {MARK[row['level']]} {row['piece']:<10} {row['message']}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
