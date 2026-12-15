"""Shared pure allocator vocabularies, ladder policy, and seat resolution helpers.

Holds the declared ``LANGUAGE`` vocabularies (``classes`` and ``care`` with no defaults
and no ``ordinary`` class), ``care_value``, ``ladder_policy``, ``SeatCatalog``,
``_role``, ``role_ladder``, ``_jsonable``, and launch-mode projection helpers shared
across seat choice and allocator CLI boundaries.
"""
from __future__ import annotations

from datetime import date, datetime
import json
import math
import os
from pathlib import Path

from oc_allocator import Agents, AGENTS_DIR, RULES, model_family, provider_families, _group_of, _ledger_settings
import seat_roles   # config/launch_modes.toml's launch-mode authority, read by the one stdlib registry loader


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


def state_dir() -> Path:
    return Path(os.environ.get("OC_ALLOCATOR_STATE", "~/.local/state/opencode-companion/allocator")).expanduser()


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


def is_chinese_model(model: str | None) -> bool:
    """Whether `model`'s maker family is in the allocator's RULES['no_chinese'] exclusion table."""
    return bool(model) and model_family(model) in RULES["no_chinese"]


# @beacon[
#   id=oc-allocator-compile@ladder_policy,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Export one seat-ladders/1 block's ladders, normalized role-to-ladder map (None when unrecorded, ValueError when non-mapping), RULES['no_chinese'] exclusion, and always-empty cash_routes (absent budget never opens an OpenRouter cash route).,
# ]
def ladder_policy(block: dict | None, *, agents_dir: str | Path = AGENTS_DIR) -> dict:
    """Read ladders, normalized roles, and RULES['no_chinese'] from one ladders block.

    Accepts either a full seat-ladders/1 block (`seat_ladders`, `roles`) or a bare `seat_ladders`
    dict (legacy callers/mocks). Returns ``roles: None`` when ``roles`` is absent or ``None``,
    raises ``ValueError`` if ``roles`` is present and not a mapping, and returns empty
    ``cash_routes`` (an absent budget opens no OpenRouter cash route).
    """
    block = block if isinstance(block, dict) else {}
    ladders = block["seat_ladders"] if isinstance(block.get("seat_ladders"), dict) else block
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
        "no_chinese": RULES["no_chinese"],
        "cash_routes": frozenset(),
    }


# @beacon[
#   id=oc-allocator-compile@SeatCatalog,
#   slice_labels=opc-allocator,opc-agents-prompts,
#   kind=ast,
#   comment=Resolve agent names, quick twins and model@level routes directly from agent_catalog and its native quick projection, including declared launch modes and role-specific launch projection; explicit legacy fixture directories retain their own model frontmatter reader.,
# ]
class SeatCatalog:
    """Resolve names exactly, then quick-NAME, or every route of model@level.

    Agents owns the model reader and the allocator's existing provider-prefix
    mapping owns the pools, including registry-defined ledger providers.
    Host-only native entries read their eligible launch modes from the catalog
    projection instead of hard-coding quick-only.
    """

    def __init__(self, directory: Path | str | None = None):
        import agent_catalog
        self.directory = Path(directory) if directory is not None else None
        self.live = (self.directory is None or self.directory == agent_catalog.DEFAULT_PATH
                     or not self.directory.is_dir() or not any(self.directory.glob("*.md")))
        if self.live:
            self.directory = None
        self.agents = Agents(self.directory)
        families = provider_families()
        for account, settings in _ledger_settings().items():
            families[account.split(":", 1)[-1]] = tuple(f"{p}/" for p in settings.get("providers", []))
        self.table = sorted(((prefix, pool) for pool, prefixes in families.items()
                             for prefix in prefixes), key=lambda item: (-len(item[0]), item))
        self.cache = {}

    def route(self, name, *, launch=None):
        import agent_catalog
        catalog = agent_catalog.load_catalog() if self.live else None
        if not self.live and name in self.cache:
            cached = self.cache[name]
        else:
            from oc_backend import native_quick_worker
            native = native_quick_worker(name)
            if native:
                cached = {"agent": name, "seat": f"{native['model']}@{native['effort']}",
                          "model": f"{native['backend']}/{native['model']}", "pool": native["family"],
                          "launch": _route_launch(native.get("launch"))}
            else:
                model = self.agents.model(name, "seat")
                if self.live:
                    ref = catalog[name].model_ref
                else:
                    text = (self.directory / f"{name}.md").read_text(encoding="utf-8")
                    front = text.split("\n---", 1)[0] if text.startswith("---") else text
                    ref = next(line.partition(":")[2].strip().strip("'\"")
                               for line in front.splitlines() if line.startswith("model:"))
                level = ref.partition("#")[2] or "default"
                cached = {"agent": name, "seat": f"{model.partition('/')[2] or model}@{level}",
                          "model": model, "pool": _group_of(self.table, model)}
            self.cache[name] = cached
        result = dict(cached)
        if "launch" in result:
            result["launch"] = _route_launch(result["launch"], launch)
        return result

    def resolve(self, entry, *, launch=None):
        if not isinstance(entry, str):
            return []
        import agent_catalog
        import model_catalog
        catalog = agent_catalog.load_catalog() if self.live else None
        if "@" in entry:
            routes = []
            from oc_backend import native_quick_workers
            names = sorted((set(catalog) if self.live else
                            {file.stem for file in self.directory.glob("*.md")}) | native_quick_workers().keys())
            for name in names:
                try:
                    route = self.route(name, launch=launch)
                except (agent_catalog.InvalidAgentCatalogError, model_catalog.InvalidModelsConfig):
                    raise
                except (ValueError, OSError):
                    continue
                if route["seat"] == entry:
                    routes.append(route)
            return routes
        for name in (entry, f"quick-{entry}"):
            try:
                return [self.route(name, launch=launch)]
            except (agent_catalog.InvalidAgentCatalogError, model_catalog.InvalidModelsConfig):
                raise
            except (ValueError, OSError):
                continue
        return []
