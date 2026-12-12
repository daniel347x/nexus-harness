#!/usr/bin/env python3
"""Dry-run check that a subscription provider is fully hooked up: `oc.sh provider_check PROVIDER`.

PROVIDER is an OpenCode provider id (`opencode-go`, `zai-coding-plan` …). The check reads the
repository's config, proxy routes, registered agents and context profiles, OpenCode 2.3's model catalog
(the v2 feed, snapshot-cached, with the legacy v1 file only as a warned fallback), the
subscriptions registry and the usage database, and says for each piece of the recipe
(docs/subscription-providers.md) whether it is in place. `--live` also reads OpenCode's public
integration list (never a credential value) and the proxy's status. It changes nothing.
Exit 0 when nothing required is missing, 1 otherwise.
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))

import agent_catalog  # noqa: E402 — the one config/agents.toml reader for registered agent models

PROXY_ORIGIN = "http://127.0.0.1:4097"
TIMEOUT_MS = 3600000
DIRECT_ON_PURPOSE = {"xai": "direct on purpose: a used-up Grok pool must reach the Sol fallback at once"}
MARK = {"ok": "✅", "warn": "⚠️", "fail": "❌", "info": "·"}


def _catalog(path: Path | None = None) -> dict:
    """OpenCode's model catalog: the v2 feed through a local snapshot, an explicit file when one is named.

    When only a fallback answered, the running service's integration list still names the providers it serves, so a
    built-in provider added after the legacy file stopped being written (CommandCode) is not called unsupported.
    """
    from usage_db_prices import load_catalog
    catalog = load_catalog(path)
    if path is None and getattr(catalog, "degraded", False):
        for provider in _live_providers():
            catalog.setdefault(provider, {"id": provider, "models": {}, "from_integration": True})
    return catalog


def _live_providers() -> list[str]:
    """Provider ids the running OpenCode service lists as integrations; [] when it is not answering."""
    try:
        import oc_client
        rows = oc_client.oc_get("/api/integration", timeout=2)
    except Exception:  # noqa: BLE001 - a fallback of a fallback: its answer alone must never fail the check
        return []
    return [row["id"] for row in rows if isinstance(row, dict) and isinstance(row.get("id"), str)]


def _proxy_routes(path: Path | None = None) -> dict[str, str]:
    """ROUTES from the proxy's source, read without importing (the proxy has start-up side effects)."""
    tree = ast.parse((path or REPO / "proxy/oc_payload_proxy.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "ROUTES" for t in node.targets):
            return ast.literal_eval(node.value)
    return {}


def _agents(provider: str, folder: Path | None = None) -> list[tuple[str, str]]:
    """(agent name, model id) for every registered agent, or a temp fixture folder's Markdown files, whose model
    names this provider."""
    if folder is not None:
        found = []
        for path in sorted(folder.glob("*.md")):
            text = path.read_text(encoding="utf-8")
            front = text.split("\n---", 1)[0] if text.startswith("---") else text
            model = next((line.partition(":")[2].strip().strip("'\"") for line in front.splitlines()
                          if line.startswith("model:")), None)
            if model and model.startswith(provider + "/"):
                found.append((path.stem, model[len(provider) + 1:].split("#", 1)[0]))
        return found
    return [(spec.name, spec.model.split("/", 1)[1] + (f"#{spec.effort}" if spec.effort else ""))
            for spec in agent_catalog.load_catalog().values()
            if spec.model and spec.model.startswith(provider + "/")]


def _profiles(path: Path | None = None) -> list[dict]:
    text = (path or REPO / "plugins/context-status.ts").read_text(encoding="utf-8")
    match = re.search(r"//\s*<context-profiles>\s*const CONTEXT_PROFILE_DATA\s*=\s*(\[.*?\])\s*//\s*</context-profiles>",
                      text, re.S)
    return json.loads(match.group(1)) if match else []


def _readers(provider: str) -> list[str]:
    """Registry accounts whose model families cover this provider; a ledger account counts its own providers."""
    import oc_subscriptions as subs
    readers = []
    for name in subs.PROVIDERS:
        if name == "ledger":
            continue
        if f"{provider}/" in subs._static_capabilities(name, None).get("model_families", []):
            readers.append(f"{name} adapter")
    try:  # the registry file alone: merging would ask the live OpenCode service for its integrations
        file_accounts, _ = subs._validate_file(subs.registry_path())
        for account in file_accounts:
            if account.provider == "ledger" and account.enabled and provider in (account.settings.get("providers") or []):
                readers.append(account.id)
    except subs.RegistryError as error:
        print(f"⚠️ subscriptions.json is invalid, so its ledger accounts are not counted: {error}", file=sys.stderr)
    return readers


def _list_cost(provider: str, model: str, overrides: dict, catalog_models: dict, config_models: dict) -> dict | None:
    """The price the usage database will store, by seed_prices' own rules; None when it stores none."""
    if (provider, model) in overrides:
        return overrides[(provider, model)][0]
    base = model.removesuffix("-fast")
    cost = (catalog_models.get(base) or config_models.get(base) or {}).get("cost") or {}
    if not cost and base.rsplit("-", 1)[-1].isdigit():
        cost = (catalog_models.get(base.rsplit("-", 1)[0]) or {}).get("cost") or {}
    complete = all(key in cost for key in ("input", "output", "cache_read"))
    return cost if complete and any(cost.get(key) for key in ("input", "output", "cache_read")) else None


def _usage_rows(provider: str, db: Path) -> tuple[int, int] | None:
    if not db.exists():
        return None
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=10)
        try:
            calls, unpriced = con.execute(
                "SELECT COUNT(*), SUM(CASE WHEN api_proxy_usd IS NULL AND usage_known = 1 THEN 1 ELSE 0 END) "
                "FROM calls WHERE provider = ? AND timestamp >= ?", (provider, time.time() - 7 * 86400)).fetchone()
        finally:
            con.close()
    except sqlite3.Error:
        return None
    return int(calls or 0), int(unpriced or 0)


# @beacon[
#   id=oc-provider-check@check_provider,
#   slice_labels=opc-basic,opc-agents-prompts,opc-provider-billing,opc-proxy-plugins,
#   kind=ast,
#   comment=One row per OpenCode provider recipe piece including config/opencode.json settings, AST-parsed proxy ROUTES with DIRECT_ON_PURPOSE, agent_catalog registered models grouped without their effort suffix, regex-scraped context-status.ts profiles with distinct Conductor primary and worker targets, subscriptions, and usage rows; reads the OpenCode 2.3 v2 model catalog, says so when only a legacy or live-integration fallback answered, and otherwise stays file-only without --live.,
# ]
def check_provider(provider: str, *, config: dict | None = None, catalog: dict | None = None,
                   routes: dict | None = None, agents: list | None = None, profiles: list | None = None,
                   readers: list | None = None, db: Path | None = None) -> list[dict]:
    """Check provider wiring, including the table's role-specific context targets, without live calls."""
    rows: list[dict] = []

    def add(level: str, piece: str, message: str) -> None:
        rows.append({"level": level, "piece": piece, "message": message})

    config = config if config is not None else json.loads((REPO / "config/opencode.json").read_text(encoding="utf-8"))
    catalog = catalog if catalog is not None else _catalog()
    routes = routes if routes is not None else _proxy_routes()
    entry = (config.get("providers") or {}).get(provider)
    canonical = (entry or {}).get("canonical")
    source = catalog.get(canonical or provider) or {}
    if catalog.get(provider):
        if source.get("from_integration"):
            add("ok", "catalog", "a live OpenCode integration (the model catalog read failed, so its models and "
                                 "prices are unknown)")
        elif source.get("api_derived") and source.get("api"):
            add("ok", "catalog", f"catalog provider · chat-completions {source['api']}")
        else:
            add("ok", "catalog", f"catalog provider · {source.get('npm') or 'package ?'} · {source.get('api') or 'no api URL'}")
    elif canonical and source:
        add("ok", "catalog", f"twin of catalog provider {canonical} (its own credential and integration id {provider})")
    elif entry and entry.get("package") and entry.get("models"):
        add("ok", "catalog", f"custom provider · {entry['package']} · {len(entry['models'])} model(s) in config")
    else:
        add("fail", "catalog", "not in OpenCode's catalog: define it in config/opencode.json with package, "
                               "settings.baseURL and models (or canonical: ‹catalog id› for a second account)")
    if getattr(catalog, "degraded", False):
        add("warn", "catalog-src", catalog.source)

    if entry is None:
        add("fail", "config", f"no providers.{provider} entry in config/opencode.json")
        settings = {}
    else:
        add("ok", "config", f"providers.{provider} in config/opencode.json")
        settings = entry.get("settings") or {}
    if entry is not None:
        bad = [name for name in ("headerTimeout", "chunkTimeout") if settings.get(name) != TIMEOUT_MS]
        add("fail" if bad else "ok", "timeouts",
            f"{', '.join(bad)} must be {TIMEOUT_MS} (above the proxy's ~25-minute backoff)" if bad
            else "headerTimeout and chunkTimeout 3600000")

    base = settings.get("baseURL")
    upstream = None
    if entry is not None and not base:
        add("info" if provider in DIRECT_ON_PURPOSE else "warn", "route",
            DIRECT_ON_PURPOSE.get(provider, "no baseURL: calls go direct, with no proxy backoff, request log or cache control"))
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
            add("fail", "route", f"no proxy ROUTES entry {prefix!r}: an unmatched path goes to Anthropic with this "
                                 f"provider's headers; add it to ROUTES in proxy/oc_payload_proxy.py")
    elif base:
        add("warn", "route", f"baseURL {base} bypasses the proxy (no backoff, request log or cache control)")
    expected = source.get("api")
    if upstream and expected:
        # A v2 catalog names an endpoint per protocol, so only its origin is comparable: opencode-go serves the same
        # models at /zen/go/v1 and /inference/go/openai/v1, both right, and a path comparison would cry wolf.
        same = (urlsplit(upstream).netloc == urlsplit(expected).netloc) if source.get("api_derived") else (
            upstream.rstrip("/") == expected.rstrip("/"))
        if not same:
            add("warn", "upstream", f"the proxy forwards to {upstream}, the catalog's endpoint is {expected}: "
                                    "confirm the plan's own endpoint (z.ai's plan has its own path)")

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
    profiles = profiles if profiles is not None else _profiles()
    from oc_common import match_context_profile, profile_target
    from usage_db_prices import LIST_PRICES
    for model, names in by_model.items():
        who = f"{model} ({', '.join(names)})"
        if catalog_models and model not in catalog_models and model not in config_models:
            add("warn", "model", f"{who}: not in the local catalog copy; `opencode models | grep {model}` on the "
                                 "live service decides, and restart_oc_server.sh --check fails an unusable agent")
        hit = match_context_profile(profiles, model, provider=provider)
        if profiles and (hit is None or hit.get("fallback") or hit is profiles[-1]):
            add("fail", "profile", f"{who}: falls to the fallback context profile; add a CONTEXT_PROFILES row")
        elif hit:
            conductor = profile_target(hit, int(hit.get("window") or 1_000_000), role="conductor")
            add("ok", "profile", f"{who}: {hit['name']} (conductor {conductor} · "
                                f"primary {hit['handoff']} · worker {hit['land_by']})")
        cost = _list_cost(provider, model, LIST_PRICES, catalog_models, config_models)
        if cost:
            add("ok", "prices", f"{model}: input {cost['input']} · cache read {cost['cache_read']} · "
                                f"output {cost['output']} $/M")
        else:
            add("warn", "prices", f"{model}: no list price (missing, or $0 for a subscription route), so its calls "
                                  "carry no api_proxy_usd and a ledger estimate counts them as zero; add a "
                                  "LIST_PRICES row in scripts/usage_db_prices.py")

    readers = readers if readers is not None else _readers(provider)
    add("ok" if readers else "warn", "reader",
        "read by " + ", ".join(readers) if readers else
        "no usage reader: the pool is invisible to oc.sh usage and the seat allocator "
        "(add a reader module, or a ledger account in subscriptions.json)")
    db = db or Path(os.environ.get("OC_USAGE_DB") or Path.home() / ".local/state/opencode-companion/usage.sqlite")
    usage = _usage_rows(provider, db)
    if usage is not None:
        calls, unpriced = usage
        add("warn" if unpriced else "info", "ledger",
            f"usage database: {calls} call(s) in 7 days, {unpriced} without a price" if calls
            else "usage database: no calls yet in 7 days")
    return rows


def check_live(provider: str) -> list[dict]:
    """OpenCode's public integration list (never /api/credential) and the proxy's status."""
    rows = []
    try:
        import oc_client
        integrations = oc_client.oc_get("/api/integration", timeout=10)
        row = next((i for i in integrations if isinstance(i, dict) and i.get("id") == provider), None)
        saved = [c for c in (row or {}).get("connections") or [] if isinstance(c, dict) and c.get("type") == "credential"]
        rows.append({"level": "ok" if saved else "fail", "piece": "credential",
                     "message": f"{len(saved)} saved credential(s) on integration {provider}" if saved else
                                f"no saved credential on integration {provider}: sign in (opencode auth login, or "
                                "POST /api/integration/{id}/connect/key)"})
    except Exception as error:  # noqa: BLE001 - a server error message may carry detail; show the type only
        rows.append({"level": "warn", "piece": "credential", "message": f"OpenCode unreachable ({type(error).__name__})"})
    try:
        import urllib.request
        with urllib.request.urlopen(PROXY_ORIGIN + "/_proxy/status", timeout=5) as response:
            pid = json.loads(response.read()).get("pid")
        rows.append({"level": "info", "piece": "proxy", "message": f"proxy answering (pid {pid}); a new route needs "
                                                                   "the proxy restarted before the config goes live"})
    except Exception as error:  # noqa: BLE001
        rows.append({"level": "warn", "piece": "proxy", "message": f"proxy not answering ({type(error).__name__})"})
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="oc.sh provider_check", description=__doc__.split("\n\n")[0])
    parser.add_argument("provider", nargs="?", help="an OpenCode provider id, e.g. opencode-go")
    parser.add_argument("--all", action="store_true", help="every provider in config/opencode.json or a registered agent")
    parser.add_argument("--live", action="store_true", help="also read OpenCode's integration list and the proxy status")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if bool(args.provider) == args.all:
        parser.error("give one PROVIDER or --all")
    if args.all:
        config = json.loads((REPO / "config/opencode.json").read_text(encoding="utf-8"))
        names = set(config.get("providers") or {})
        for spec in agent_catalog.load_catalog().values():
            if spec.model and "/" in spec.model:
                names.add(spec.model.split("/", 1)[0])
        providers = sorted(names)
    else:
        providers = [args.provider]
    report, failed = {}, False
    for provider in providers:
        rows = check_provider(provider) + (check_live(provider) if args.live else [])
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
