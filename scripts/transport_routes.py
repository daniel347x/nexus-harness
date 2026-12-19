"""Transport routes as data: one versioned file, ``config/transport_routes.json`` (``transport-routes/1``).

The payload proxy, the seat allocator's route readers and the usage readers take every transport fact from this one
file — the proxy's origin, hosts and port, the provider each path prefix forwards to, the upstream each route speaks
to, the retry budget a route spends, and which routes go direct on purpose. None of those values is a constant in a
script: change the file (or a temp copy of it, as the tests do) and every reader follows on its next run.

A route's ``provider_id`` must name a provider the allocator catalog knows: a ``call_provider`` in
``config/allocator-providers.json``, or one of the two proxied maker providers that have no subscription meter row
(``google``, ``moonshotai``). The catalog beside *this* file is read first, so a staged pair of temp files validates
against itself; the live catalog is the fallback when there is no sibling.

This module uses only the Python standard library so both ``proxy/oc_payload_proxy.py`` and ``scripts/`` import it
directly without extra dependencies.
"""
from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path
from urllib.parse import urlsplit

DATA_PATH = Path(__file__).resolve().parent.parent / "config" / "transport_routes.json"
SCHEMA = "transport-routes/1"
# Proxied maker providers that route through the proxy without a subscription meter row in the allocator catalog.
_NATIVE_PROXIED_PROVIDERS = frozenset({"google", "moonshotai"})
_REFUSAL_MODES = (None, "429_only", "all_errors")


class InvalidTransportRoutesConfig(RuntimeError):
    """The transport-route file is missing or malformed; the message names the file and the field."""


def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def known_provider_ids(source: str | Path | None = None) -> set[str]:
    """The provider ids a route may name, read from the allocator catalog beside `source` when it has one."""
    import allocator_providers

    catalog: Path | None = None
    if source is not None:
        sibling = Path(source).parent / "allocator-providers.json"
        if sibling.is_file():
            catalog = sibling
    try:
        data = allocator_providers.load_provider_data(catalog)
    except Exception as exc:  # noqa: BLE001 - one failure type leaves this loader, naming the cause
        raise InvalidTransportRoutesConfig(f"{source}: allocator-providers.json unreadable ({exc})") from None
    known = set(_NATIVE_PROXIED_PROVIDERS)
    for row in (data.get("providers") or {}).values():
        call_provider = row.get("call_provider") if isinstance(row, dict) else None
        if isinstance(call_provider, str) and call_provider:
            known.add(call_provider)
    return known


def _validate_opencode_base(data: dict, source: Path) -> str:
    raw = data.get("opencode_base")
    if not isinstance(raw, str) or not raw.strip():
        raise InvalidTransportRoutesConfig(f"{source}: opencode_base: must be a non-empty origin URL")
    parts = urlsplit(raw)
    if parts.scheme not in ("http", "https") or not parts.netloc or parts.query or parts.fragment:
        raise InvalidTransportRoutesConfig(
            f"{source}: opencode_base: must be an http(s) origin URL without query or fragment, got {raw!r}"
        )
    return raw.rstrip("/")


def _validate(data, source: Path) -> None:
    """Check the file's shape and names, never its policy: a value this module cannot read fails loudly."""
    def fail(where: str, detail: str):
        raise InvalidTransportRoutesConfig(f"{source}: {where}: {detail}")

    if not isinstance(data, dict):
        fail("data", "must be an object")
    if data.get("schema") != SCHEMA:
        fail("schema", f"must be {SCHEMA!r}, not {data.get('schema')!r}")
    _validate_opencode_base(data, source)
    if not isinstance(data.get("proxy_origin"), str) or not data["proxy_origin"]:
        fail("proxy_origin", "must be the proxy's origin URL")
    hosts = data.get("proxy_hosts")
    if not isinstance(hosts, list) or not hosts or not all(isinstance(h, str) and h for h in hosts):
        fail("proxy_hosts", "must be a non-empty list of host names")
    if type(data.get("proxy_port")) is not int or data["proxy_port"] <= 0:
        fail("proxy_port", "must be a positive whole port number")
    if type(data.get("default_timeout_ms")) is not int or data["default_timeout_ms"] <= 0:
        fail("default_timeout_ms", "must be a positive whole number of milliseconds")
    if type(data.get("default_chunk_timeout_ms")) is not int or data["default_chunk_timeout_ms"] <= 0:
        fail("default_chunk_timeout_ms", "must be a positive whole number of milliseconds")

    upstream = data.get("default_upstream")
    if not isinstance(upstream, dict):
        fail("default_upstream", "must be an object")
    for key in ("route_id", "provider_id", "upstream_base"):
        if not isinstance(upstream.get(key), str) or not upstream[key]:
            fail(f"default_upstream.{key}", "must be a non-empty string")

    retry = data.get("retry_defaults")
    if not isinstance(retry, dict):
        fail("retry_defaults", "must be an object")
    if not isinstance(retry.get("enabled"), bool):
        fail("retry_defaults.enabled", "must be true or false")
    if type(retry.get("max_retries")) is not int or retry["max_retries"] < 0:
        fail("retry_defaults.max_retries", "must be a whole number of retries")
    for key in ("initial_s", "factor", "max_wait_s", "max_retry_after_s"):
        if not _number(retry.get(key)):
            fail(f"retry_defaults.{key}", "must be a number")
    statuses = retry.get("statuses")
    if not isinstance(statuses, list) or not statuses or not all(type(s) is int for s in statuses):
        fail("retry_defaults.statuses", "must be a list of integer HTTP statuses")

    routes = data.get("routes")
    if not isinstance(routes, list) or not routes:
        fail("routes", "must be a non-empty list of route rows")
    known = known_provider_ids(source)
    seen: set[str] = set()
    for index, row in enumerate(routes):
        where = f"routes[{index}]"
        if not isinstance(row, dict):
            fail(where, "must be an object")
        route_id = row.get("route_id")
        if not isinstance(route_id, str) or not route_id:
            fail(f"{where}.route_id", "must be a non-empty route name")
        if route_id in seen:
            fail(f"{where}.route_id", f"{route_id!r} appears twice")
        seen.add(route_id)
        provider_id = row.get("provider_id")
        if not isinstance(provider_id, str) or not provider_id:
            fail(f"{where}.provider_id", "must be a non-empty provider id")
        if provider_id not in known:
            fail(f"{where}.provider_id", f"{provider_id!r} is not a known provider id")
        if not isinstance(row.get("upstream_base"), str) or not row["upstream_base"]:
            fail(f"{where}.upstream_base", "must be a non-empty upstream URL")
        if not isinstance(row.get("direct_on_purpose"), bool):
            fail(f"{where}.direct_on_purpose", "must be true or false")
        if row.get("direct_reason") is not None and not isinstance(row["direct_reason"], str):
            fail(f"{where}.direct_reason", "must be a string or null")
        max_retries = row.get("max_retries")
        if max_retries is not None and (type(max_retries) is not int or max_retries < 0):
            fail(f"{where}.max_retries", "must be a whole number of retries or null")
        budget = row.get("retry_budget_s")
        if budget is not None and (not _number(budget) or budget <= 0):
            fail(f"{where}.retry_budget_s", "must be a positive number of seconds or null")
        if row.get("proxy_refusal_mode") not in _REFUSAL_MODES:
            fail(f"{where}.proxy_refusal_mode", "must be null, '429_only' or 'all_errors'")
    if upstream["route_id"] not in seen:
        fail("default_upstream.route_id", f"{upstream['route_id']!r} names no route")


# @beacon[
#   id=transport-routes@load_routes,
#   slice_labels=opc-basic,opc-proxy-plugins,opc-runtime-code,
#   kind=ast,
#   comment=Reads and shape-checks the one transport-route data file (config/transport_routes.json, cached per process via lru_cache): proxy origin/hosts/port, default timeout and upstream, retry defaults, and every route row's provider id, upstream base, direct-on-purpose flag and retry budget; provider ids are checked against the allocator catalog beside the file.,
# ]
@lru_cache(maxsize=8)
def load_routes(path: str | Path | None = None) -> dict:
    """The transport routes from `path` (default ``config/transport_routes.json``), validated, as plain JSON data."""
    source = Path(path) if path is not None else DATA_PATH
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise InvalidTransportRoutesConfig(f"{source}: no transport routes file") from None
    except ValueError as exc:
        raise InvalidTransportRoutesConfig(f"{source}: not JSON ({exc})") from None
    _validate(data, source)
    return data


# @beacon[
#   id=transport-routes@opencode_base,
#   slice_labels=opc-basic,opc-opencode-sessions,opc-runtime-code,
#   kind=ast,
#   comment=Read and validate the OpenCode service origin URL (`opencode_base`) at the act from config/transport_routes.json with zero ambient env override or fallback.,
# ]
def opencode_base(*, path: str | Path | None = None) -> str:
    """Read and validate the OpenCode service base URL at the act from config/transport_routes.json."""
    source = Path(path) if path is not None else DATA_PATH
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise InvalidTransportRoutesConfig(f"{source}: no transport routes file") from None
    except ValueError as exc:
        raise InvalidTransportRoutesConfig(f"{source}: not JSON ({exc})") from None
    if not isinstance(data, dict):
        raise InvalidTransportRoutesConfig(f"{source}: data: must be an object")
    if data.get("schema") != SCHEMA:
        raise InvalidTransportRoutesConfig(f"{source}: schema: must be {SCHEMA!r}, not {data.get('schema')!r}")
    return _validate_opencode_base(data, source)


def _route_map(routes: dict) -> dict[str, dict]:
    return {row["route_id"]: row for row in routes["routes"]}


# @beacon[
#   id=transport-routes@route_for_path,
#   slice_labels=opc-basic,opc-proxy-plugins,
#   kind=ast,
#   comment=Maps an incoming proxy path to (route id, upstream origin, upstream path) from config/transport_routes.json: the first path segment names the route and is stripped, and any unmatched prefix goes to the declared default upstream.,
# ]
def route_for_path(path_str: str, *, path: str | Path | None = None) -> tuple[str, str, str]:
    """(route name, upstream origin, upstream path) for an incoming proxy request path."""
    routes = load_routes(path)
    by_id = _route_map(routes)
    seg = str(path_str or "").lstrip("/").split("/", 1)
    if seg and seg[0] in by_id:
        rest = "/" + (seg[1] if len(seg) > 1 else "")
        return seg[0], by_id[seg[0]]["upstream_base"], rest
    upstream = routes["default_upstream"]
    return upstream["route_id"], upstream["upstream_base"], path_str


def route_by_provider(provider_id: str, *, path: str | Path | None = None) -> dict | None:
    """The route row that carries `provider_id`, or None."""
    for row in load_routes(path)["routes"]:
        if row["provider_id"] == provider_id:
            return dict(row)
    return None


def route_providers(*, path: str | Path | None = None) -> dict[str, str]:
    """Route name → stored provider id."""
    return {row["route_id"]: row["provider_id"] for row in load_routes(path)["routes"]}


def is_proxy_url(url: str | None, *, path: str | Path | None = None) -> bool:
    """Whether `url` points at this proxy: its scheme, one of its hosts and its port."""
    routes = load_routes(path)
    if not isinstance(url, str) or not url:
        return False
    parts = urlsplit(url)
    if parts.scheme != "http":
        return False
    host = parts.hostname
    if host not in routes["proxy_hosts"] and host != "::1":
        return False
    try:
        port = parts.port
    except ValueError:
        return False
    return port == routes["proxy_port"]


def retry_defaults_dict(*, path: str | Path | None = None) -> dict:
    """The live retry policy: the shared defaults plus each route's own retry cap and time budget."""
    routes = load_routes(path)
    result = dict(routes["retry_defaults"])
    result["statuses"] = list(result["statuses"])
    result["route_max_retries"] = {row["route_id"]: row["max_retries"]
                                   for row in routes["routes"] if row.get("max_retries") is not None}
    result["route_retry_budget_s"] = {row["route_id"]: float(row["retry_budget_s"])
                                      for row in routes["routes"] if row.get("retry_budget_s") is not None}
    return result


def direct_on_purpose_map(*, path: str | Path | None = None) -> dict[str, str]:
    """{provider id: its written reason} for every route that deliberately skips the proxy."""
    return {row["provider_id"]: row["direct_reason"]
            for row in load_routes(path)["routes"] if row.get("direct_on_purpose")}


# @beacon[
#   id=transport-routes@check_opencode_config_parity,
#   slice_labels=opc-basic,opc-provider-billing,opc-proxy-plugins,
#   kind=ast,
#   comment=Compares config/opencode.json with config/transport_routes.json and returns the drift as human-readable errors (an empty list is healthy): headerTimeout must equal default_timeout_ms and chunkTimeout must equal default_chunk_timeout_ms, an omitted baseURL is allowed only for a route that is direct on purpose, and a proxy baseURL prefix must be v1 for the default provider or a declared route that names that same provider.,
# ]
def check_opencode_config_parity(opencode_json_path: str | Path, *,
                                 path: str | Path | None = None) -> list[str]:
    """Human-readable drift errors between the OpenCode config's providers and this route table; ``[]`` when healthy."""
    routes = load_routes(path)
    try:
        config = json.loads(Path(opencode_json_path).read_text(encoding="utf-8"))
    except OSError:
        return [f"{opencode_json_path}: cannot read the OpenCode config"]
    except ValueError as exc:
        return [f"{opencode_json_path}: not JSON ({exc})"]
    providers = config.get("providers") if isinstance(config, dict) else None
    if not isinstance(providers, dict) or not providers:
        return [f"{opencode_json_path}: no providers block"]

    by_id = _route_map(routes)
    origin = str(routes["proxy_origin"]).rstrip("/") + "/"
    header_timeout = routes["default_timeout_ms"]
    chunk_timeout = routes["default_chunk_timeout_ms"]
    default_provider = routes["default_upstream"]["provider_id"]
    errors: list[str] = []
    for provider_id, block in providers.items():
        where = f"providers.{provider_id}"
        settings = block.get("settings") if isinstance(block, dict) else None
        settings = settings if isinstance(settings, dict) else {}
        if settings.get("headerTimeout") != header_timeout:
            errors.append(f"{where}.settings.headerTimeout must be {header_timeout}")
        if settings.get("chunkTimeout") != chunk_timeout:
            errors.append(f"{where}.settings.chunkTimeout must be {chunk_timeout}")
        base = settings.get("baseURL")
        if base is None:
            route = next((row for row in routes["routes"] if row["provider_id"] == provider_id), None)
            if route is None or not route.get("direct_on_purpose"):
                errors.append(f"{where}.settings.baseURL is omitted but no route is direct on purpose for this provider")
            continue
        if not isinstance(base, str) or not base:
            errors.append(f"{where}.settings.baseURL must be a non-empty string")
            continue
        if not base.startswith(origin):
            errors.append(f"{where}.settings.baseURL must start with the proxy origin {origin!r}")
            continue
        first = base[len(origin):].split("/", 1)[0]
        if provider_id == default_provider and first == "v1":
            continue
        route = by_id.get(first)
        if route is None or route["provider_id"] != provider_id:
            errors.append(f"{where}.settings.baseURL prefix {first!r} is no proxy route for this provider")
    return errors
