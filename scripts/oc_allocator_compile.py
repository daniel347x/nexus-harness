"""Shared pure allocator vocabularies, ladder policy, and seat resolution helpers.

Holds the declared ``LANGUAGE`` vocabularies (``classes`` and ``care`` with no defaults
and no ``ordinary`` class), ``care_value``, ``ladder_policy``, ``SeatCatalog``,
``_role``, ``_jsonable``, and launch-mode projection helpers shared
across seat choice and allocator CLI boundaries.
"""
from __future__ import annotations

from datetime import date, datetime
import argparse
import json
import math
from pathlib import Path
import sys

from allocator_providers import call_families as _provider_call_families
import seat_roles   # config/launch_modes.toml's launch-mode authority, read by the one stdlib registry loader


def read_text_source(path: str | None, *, strip: bool = True, allow_empty: bool = False) -> str:
    """Read literal UTF-8 text from a file path or '-' (stdin); refuse missing or empty input."""
    if not path:
        raise SystemExit("give the text with --file PATH (or --file - for stdin)")
    if path == "-":
        source = getattr(sys.stdin, "buffer", sys.stdin).read()
        data = source.decode("utf-8-sig", "replace") if isinstance(source, bytes) else source
    else:
        p = Path(path)
        if not p.exists():
            raise SystemExit(f"--file {path}: not found")
        data = p.read_text(encoding="utf-8-sig")
    if not allow_empty and not data.strip():
        raise SystemExit(f"--file {path}: empty")
    return data.strip() if strip else data


def prose_flag(parser, flag, *, file_flags=(), group=None, required=False, strip=True, allow_empty=False, **kwargs):
    """Add --X TEXT / --X-file PATH (- is stdin), preserving argparse semantics."""
    positional = not flag.startswith("-")
    files = file_flags or (("--" if positional else "") + flag.replace("_", "-") + "-file",)
    if positional:
        kwargs.update(nargs="?", default=argparse.SUPPRESS)

    def from_file(path):
        try:
            return read_text_source(path, strip=strip, allow_empty=allow_empty)
        except (OSError, UnicodeError, SystemExit) as error:
            parser.exit(2, f"{parser.prog}: error: {files[0]} {path!r}: {error}\n")

    target = group if group is not None else parser.add_mutually_exclusive_group(required=required)
    inline = target.add_argument(flag, **kwargs)
    file_options = dict(kwargs)
    file_options.pop("nargs", None)
    file_options.update(dest=inline.dest, default=argparse.SUPPRESS, metavar="PATH", type=from_file)
    if file_options.get("help"):
        file_options["help"] = f"read {flag.lstrip('-')} literally from PATH (- for stdin)"
    target.add_argument(*files, **file_options)
    return inline


# @beacon[
#   id=oc-allocator-compile@LANGUAGE,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=The allocator's declared vocabularies only: classes (critical, important, background; ordinary refused) and care (strict, careful, flexible, open), with zero defaults.,
# ]
LANGUAGE = {
    "classes": {
        "critical": {"share": 1.0, "patience_hours": 12, "acceptable_after_hours": 4, "last_resort_after_hours": 12},
        "important": {"share": 1 / 2, "patience_hours": 36, "acceptable_after_hours": 12, "last_resort_after_hours": 36},
        "background": {"share": 1 / 4, "patience_hours": 168, "acceptable_after_hours": 54, "last_resort_after_hours": 168},
    },
    "care": {
        "strict": {"importance": 10, "band": [10, 10]},
        "careful": {"importance": 8, "band": [8, 9]},
        "flexible": {"importance": 5, "band": [5, 7]},
        "open": {"importance": 2, "band": [1, 4]},
    },
}


def _jsonable(value):
    """Keep extra YAML scalars as deterministic JSON data, not parse refusals."""
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return sorted((_jsonable(item) for item in value), key=lambda item: json.dumps(item, sort_keys=True))
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def care_value(value, where="care") -> tuple[str, int]:
    if isinstance(value, str) and value in LANGUAGE["care"]:
        return value, LANGUAGE["care"][value]["importance"]
    if type(value) is int and 1 <= value <= 10:
        return next((name, value) for name, row in LANGUAGE["care"].items()
                    if row["band"][0] <= value <= row["band"][1])
    raise ValueError(f"{where}: use strict, careful, flexible, open, or an importance from 1 to 10")


def _role(value) -> str:
    # StageConfiguration identifiers use underscores; ledger labels use spaces.
    return " ".join(str(value).replace("_", " ").casefold().split())


# @beacon[
#   id=oc-allocator-compile@_launch_modes,
#   slice_labels=opc-allocator,opc-fork-lane,
#   kind=ast,
#   comment=Normalize native route launch-mode declarations through config/launch_modes.toml (seat_roles.normalize_launch_modes), rejecting an empty declaration.,
# ]
def _launch_modes(value) -> tuple[str, ...]:
    """Normalize a native entry's launch declaration through config/launch_modes.toml (the registry authority):
    None takes its default native mode, a bare string is one mode, only declared modes pass (duplicates dropped in
    first-seen order), and an empty list or tuple names none."""
    if isinstance(value, (list, tuple)) and not value:
        raise ValueError("native launch must name at least one launch mode")
    return seat_roles.normalize_launch_modes(value)


def _route_launch(value, mode: str | None = None):
    """Project a native route's declared launch modes for an optional requested launch mode.

    With mode=None, returns the catalog declaration (a scalar string for one mode, a list of
    strings for multiple modes). With a mode (such as 'conductor' or 'quick'), returns that
    mode when the entry declares it, else the entry's declared launch unchanged.
    """
    modes = _launch_modes(value)
    if mode is not None and mode in modes:
        return mode
    return modes[0] if len(modes) == 1 else list(modes)


def role_ladder(role: str | None, roles: dict[str, str], ladders: dict | None = None) -> str | None:
    """Resolve one role word through the allocator's normalized `roles:` map (hyphen-folded too); None if unmapped."""
    if not role or not isinstance(roles, dict):
        return None
    key = _role(role)
    folded = " ".join(key.replace("-", " ").split())
    target = roles.get(key) or roles.get(folded)
    if target is None:
        for raw_key, candidate in roles.items():
            rk = _role(raw_key)
            if rk in (key, folded) or " ".join(rk.replace("-", " ").split()) == folded:
                target = candidate
                break
    if not isinstance(target, str) or not target.strip():
        return None
    target = target.strip()
    if ladders is not None and target not in ladders:
        return None
    return target


_KEPT_LADDER_KEYS = frozenset({"preferred", "acceptable", "last_resort", "roles", "ladder_name"})


# @beacon[
#   id=oc-allocator-compile@ladder_policy,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Export one seat-ladders/1 block's three-tier ladders (preferred, acceptable, last_resort) and normalized role-to-ladder map (None when unrecorded, ValueError when non-mapping) with zero retired policy keys.,
# ]
def ladder_policy(block: dict | None) -> dict:
    """Read three-tier ladders and normalized roles from one ladders block."""
    block = block if isinstance(block, dict) else {}
    raw_ladders = block["seat_ladders"] if isinstance(block.get("seat_ladders"), dict) else block
    ladders: dict = {}
    for name, body in raw_ladders.items():
        if isinstance(body, dict):
            ladders[name] = {k: v for k, v in body.items() if k in _KEPT_LADDER_KEYS}
        else:
            ladders[name] = body
    raw_roles = block.get("roles")
    if "roles" not in block or raw_roles is None:
        roles: dict[str, str] | None = None
    elif not isinstance(raw_roles, dict):
        raise ValueError("roles must be a mapping")
    else:
        roles = {}
        for role_name, ladder_name in raw_roles.items():
            if not isinstance(ladder_name, str) or not ladder_name.strip():
                continue
            target = ladder_name.strip()
            key = _role(role_name)
            if key:
                roles[key] = target
                folded = " ".join(key.replace("-", " ").split())
                if folded and folded != key:
                    roles.setdefault(folded, target)
    return {
        "ladders": ladders,
        "roles": roles,
    }


# @beacon[
#   id=oc-allocator-compile@SeatCatalog,
#   slice_labels=opc-allocator,opc-agents-prompts,
#   kind=ast,
#   comment=Resolve agent names, quick twins, and model@level routes strictly from agent_catalog, oc_backend.native_quick_workers, and allocator_providers.call_families with zero subscriptions.json reads, zero .md frontmatter fallbacks, and zero swallowed errors.,
# ]
class SeatCatalog:
    """Resolve names exactly, then quick-NAME, or every route of model@level from declared catalogs only."""

    def __init__(self, catalog_path: Path | str | None = None):
        if catalog_path is not None:
            path = Path(catalog_path)
            if path.is_dir():
                raise ValueError("SeatCatalog reads config/agents.toml only; .md agent directories are retired")
            self.catalog_path: Path | None = path
        else:
            self.catalog_path = None

    def _load(self):
        import agent_catalog
        from oc_backend import native_quick_workers

        catalog = agent_catalog.load_catalog(path=self.catalog_path)
        natives = native_quick_workers() if self.catalog_path is None else agent_catalog.native_quick_workers_projection(path=self.catalog_path)
        families = _provider_call_families()
        return catalog, natives, families

    def route(self, name: str, *, launch=None) -> dict:
        catalog, natives, families = self._load()
        native = natives.get(name)
        if native is not None:
            return {
                "agent": name,
                "seat": f"{native['model']}@{native['effort']}",
                "model": f"{native['backend']}/{native['model']}",
                "pool": native["family"],
                "launch": _route_launch(native.get("launch"), launch),
            }
        spec = catalog.get(name)
        if spec is None or spec.model is None:
            raise KeyError(f"unknown or unmodelled agent: {name!r}")
        model = spec.model
        level = spec.effort or "default"
        provider = model.split("/", 1)[0] if "/" in model else ""
        return {
            "agent": name,
            "seat": f"{model.partition('/')[2] or model}@{level}",
            "model": model,
            "pool": families.get(provider),
        }

    def resolve(self, entry, *, launch=None) -> list[dict]:
        if not isinstance(entry, str) or not entry.strip():
            return []
        catalog, natives, _families = self._load()
        if "@" in entry:
            routes = []
            names = sorted(
                {name for name, spec in catalog.items() if spec.model is not None} | set(natives)
            )
            for name in names:
                route = self.route(name, launch=launch)
                if route["seat"] == entry:
                    routes.append(route)
            return routes
        for name in (entry, f"quick-{entry}"):
            if name in natives or (name in catalog and catalog[name].model is not None):
                return [self.route(name, launch=launch)]
        return []
