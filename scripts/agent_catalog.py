"""The sole agents, body-template, permission-profile and prompt catalog for the whole harness.

`config/agents.toml` is the one source of truth: every backend reader, allocator projection, launcher preflight,
staging writer and Manager App consumer reads this module instead of scraping YAML frontmatter out of
`agents/agent/*.md`, so adding or changing one agent is a data edit with zero code edits. The catalog is stat-keyed
and reloads in-process whenever `config/agents.toml` or `config/models.json` changes, so a resident picks up an edit
without a restart.

Pure stdlib on purpose: this module is imported under bare `python3 -I`, so it must not import a third-party package
or the usage engine. A missing, unreadable, corrupt or schema-invalid catalog raises `InvalidAgentCatalogError`
(a `ValueError`); there is no fallback agent table anywhere. D6 is enforced fail-closed both at load time and in
`render_opencode_agent_md()`: a Claude-only or Antigravity agent can never be staged into OpenCode.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import tomllib
from types import MappingProxyType
from typing import Any

import model_catalog

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PATH = REPO_ROOT / "config" / "agents.toml"
# The default paths are git-tracked regular files, never live-retargeted symlinks: resolving them once at import
# keeps the /mnt/e 9P path walk off every read while the stat keys still reload a live edit.
_DEFAULT_RAW = DEFAULT_PATH
_DEFAULT_RESOLVED = DEFAULT_PATH.resolve()
_DEFAULT_MODELS_RAW = model_catalog.DEFAULT_PATH
_DEFAULT_MODELS_RESOLVED = model_catalog.DEFAULT_PATH.resolve()

MANAGED_AGENT_HEADER = "---\n# managed-by: opencode-companion/agent-catalog\n"
EXTERNAL_QUICK_WORKER_DOCTRINE = "/mnt/e/__daniel347x/__Dan_Root/__repos/quick-worker/AGENTS.md"

_ROOT_KEYS = frozenset({"schema_version", "permission_profiles", "body_templates", "agents"})
_AGENT_KEYS = frozenset({
    "mode", "backend", "install_in_opencode", "model", "effort", "family",
    "permission_profile", "body_template", "status", "status_reason",
    "twin_agent", "launch_modes", "description",
})
_REQUIRED_AGENT_KEYS = frozenset({
    "mode", "backend", "install_in_opencode", "permission_profile", "body_template", "status", "description",
})
_MODES = ("primary", "subagent")
_BACKENDS = ("opencode", "claude-code", "antigravity")
_STATUSES = ("active", "not_for_use", "retired")
_cache: tuple[tuple[Path, int, int, Path, int, int], "_CatalogState"] | None = None


class InvalidAgentCatalogError(ValueError):
    """The catalog is absent, unreadable, corrupt or does not conform to the agents-catalog schema."""


class UnknownAgentError(KeyError):
    """The caller named no registered agent."""


@dataclass(frozen=True)
class AgentSpec:
    """One agent's declarative launch, routing, permission, prompt and lifecycle facts."""

    name: str
    mode: str
    backend: str
    install_in_opencode: bool
    model: str | None
    effort: str | None
    model_ref: str | None
    family: str | None
    permission_profile: str
    body_template: str
    status: str
    status_reason: str | None
    twin_agent: str | None
    launch_modes: tuple[str, ...]
    description: str


@dataclass(frozen=True)
class _CatalogState:
    """The immutable parsed catalog plus the two resolved source paths the cache was keyed on."""

    agents: MappingProxyType[str, AgentSpec]
    templates: MappingProxyType[str, Any]
    profiles: MappingProxyType[str, Any]
    resolved_agents: Path
    resolved_models: Path


def _fail(resolved: Path, message: str) -> None:
    raise InvalidAgentCatalogError(f"{resolved}: {message}")


def _is_nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _require_mapping(value: Any, where: str, resolved: Path) -> dict[str, Any]:
    if not isinstance(value, dict):
        _fail(resolved, f"{where} must be a table")
    return value


def _require_str(value: Any, where: str, resolved: Path) -> str:
    if not _is_nonempty_str(value):
        _fail(resolved, f"{where} must be a non-empty string")
    return value


def _freeze(value: Any) -> Any:
    """Deep-freeze a parsed section: dicts become read-only proxies and lists become tuples."""
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


def _read_bytes(resolved: Path) -> bytes:
    try:
        return resolved.read_bytes()
    except OSError as error:
        raise InvalidAgentCatalogError(f"{resolved}: cannot read agent catalog: {error}") from error


def _read_text(resolved: Path) -> str:
    try:
        text = resolved.read_text(encoding="utf-8")
    except OSError as error:
        raise InvalidAgentCatalogError(f"{resolved}: cannot read: {error}") from error
    except UnicodeDecodeError as error:
        raise InvalidAgentCatalogError(f"{resolved}: not UTF-8: {error}") from error
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _resolve_agents_source(path: Path | None) -> Path:
    if path is None and Path(DEFAULT_PATH) == _DEFAULT_RAW:
        return _DEFAULT_RESOLVED
    return Path(path if path is not None else DEFAULT_PATH).resolve()


def _resolve_models_source(models_path: Path | None) -> Path:
    if models_path is None and Path(model_catalog.DEFAULT_PATH) == _DEFAULT_MODELS_RAW:
        return _DEFAULT_MODELS_RESOLVED
    return Path(models_path if models_path is not None else model_catalog.DEFAULT_PATH).resolve()


def _validate_template(name: str, value: Any, resolved: Path) -> dict[str, Any]:
    block = _require_mapping(value, f"body_templates[{name!r}]", resolved)
    shapes = 0
    if "path" in block:
        shapes += 1
        _require_str(block["path"], f"body_templates[{name!r}].path", resolved)
    if any(key in block for key in ("base", "overlay_dir", "bridge_anchor")):
        shapes += 1
        for key in ("base", "overlay_dir", "bridge_anchor"):
            _require_str(block.get(key), f"body_templates[{name!r}].{key}", resolved)
    if any(key in block for key in ("preamble", "external_doctrine_path")):
        shapes += 1
        for key in ("preamble", "external_doctrine_path"):
            _require_str(block.get(key), f"body_templates[{name!r}].{key}", resolved)
    if shapes != 1:
        _fail(resolved, f"body_templates[{name!r}] must declare exactly one of path, base/overlay_dir/bridge_anchor, "
                        f"preamble/external_doctrine_path")
    return block


def _validate_profiles(value: Any, resolved: Path) -> dict[str, tuple[dict[str, str], ...]]:
    profiles = _require_mapping(value, "permission_profiles", resolved)
    if not profiles:
        _fail(resolved, "permission_profiles must not be empty")
    clean: dict[str, tuple[dict[str, str], ...]] = {}
    for name, profile_value in profiles.items():
        _require_str(name, "permission_profiles key", resolved)
        block = _require_mapping(profile_value, f"permission_profiles[{name!r}]", resolved)
        rules = block.get("rules")
        if not isinstance(rules, list) or not rules:
            _fail(resolved, f"permission_profiles[{name!r}].rules must be a non-empty list")
        clean_rules: list[dict[str, str]] = []
        for index, rule_value in enumerate(rules):
            where = f"permission_profiles[{name!r}].rules[{index}]"
            rule = _require_mapping(rule_value, where, resolved)
            clean_rule = {}
            for key in ("action", "resource", "effect"):
                clean_rule[key] = _require_str(rule.get(key), f"{where}.{key}", resolved)
            clean_rules.append(clean_rule)
        clean[name] = tuple(clean_rules)
    return clean


def _parse_and_validate(data: Any, resolved: Path, models_path: Path | None) -> tuple[
        dict[str, AgentSpec], dict[str, dict[str, Any]], dict[str, tuple[dict[str, str], ...]]]:
    if not isinstance(data, dict):
        _fail(resolved, "the agent catalog must be a TOML table")
    if set(data) != _ROOT_KEYS:
        _fail(resolved, f"catalog keys must be exactly {sorted(_ROOT_KEYS)}, found {sorted(data)}")
    if type(data.get("schema_version")) is not int or data["schema_version"] != 1:
        _fail(resolved, "schema_version must be the integer 1")
    profiles = _validate_profiles(data["permission_profiles"], resolved)
    templates_raw = _require_mapping(data["body_templates"], "body_templates", resolved)
    if not templates_raw:
        _fail(resolved, "body_templates must not be empty")
    templates = {name: _validate_template(name, value, resolved) for name, value in templates_raw.items()}
    agents_raw = _require_mapping(data["agents"], "agents", resolved)
    if not agents_raw:
        _fail(resolved, "agents must not be empty")

    canonical_efforts = model_catalog.canonical_efforts(path=models_path)
    antigravity_models = model_catalog.antigravity_models(path=models_path)
    specs: dict[str, AgentSpec] = {}
    for name, agent_value in agents_raw.items():
        _require_str(name, "agents key", resolved)
        where = f"agents[{name!r}]"
        block = _require_mapping(agent_value, where, resolved)
        unknown = set(block) - _AGENT_KEYS
        if unknown:
            _fail(resolved, f"{where} has unknown keys: {', '.join(sorted(unknown))}")
        missing = _REQUIRED_AGENT_KEYS - set(block)
        if missing:
            _fail(resolved, f"{where} is missing required keys: {', '.join(sorted(missing))}")
        mode = block["mode"]
        if mode not in _MODES:
            _fail(resolved, f"{where}.mode must be one of {list(_MODES)}")
        backend = block["backend"]
        if backend not in _BACKENDS:
            _fail(resolved, f"{where}.backend must be one of {list(_BACKENDS)}")
        install = block["install_in_opencode"]
        if type(install) is not bool:
            _fail(resolved, f"{where}.install_in_opencode must be a boolean")
        status = block["status"]
        if status not in _STATUSES:
            _fail(resolved, f"{where}.status must be one of {list(_STATUSES)}")
        model = block.get("model")
        if model is not None:
            _require_str(model, f"{where}.model", resolved)
            if "#" in model:
                _fail(resolved, f"{where}.model must not carry a #variant; put the effort in effort")
        effort = block.get("effort")
        if effort is not None:
            _require_str(effort, f"{where}.effort", resolved)
            if model is None:
                _fail(resolved, f"{where}.effort is set without model")
            if effort not in canonical_efforts:
                _fail(resolved, f"{where}.effort must be a canonical effort")
        family = block.get("family")
        if family is not None:
            _require_str(family, f"{where}.family", resolved)
        # D6: a Claude-only or Antigravity agent is never staged into OpenCode.
        if backend in ("claude-code", "antigravity") and install:
            _fail(resolved, f"{where}: backend {backend!r} must have install_in_opencode = false (D6)")
        if backend == "claude-code":
            if model is None or not model.startswith("anthropic/"):
                _fail(resolved, f"{where}.model must start with 'anthropic/' for a claude-code agent")
            if not model_catalog.is_valid_claude_max_model(model.split("/", 1)[1], allow_family_alias=True,
                                                           path=models_path):
                _fail(resolved, f"{where}.model is not a valid Claude Max model")
        elif backend == "antigravity":
            if model is None or not model.startswith("antigravity/"):
                _fail(resolved, f"{where}.model must start with 'antigravity/' for an antigravity agent")
            bare_model = model.split("/", 1)[1]
            if bare_model not in antigravity_models:
                _fail(resolved, f"{where}.model names an undeclared Antigravity model")
            if effort is None or effort not in antigravity_models[bare_model]["efforts"]:
                _fail(resolved, f"{where}.effort must be one of that Antigravity model's declared efforts")
        profile = block["permission_profile"]
        if profile not in profiles:
            _fail(resolved, f"{where}.permission_profile names no declared permission profile")
        body_template = block["body_template"]
        if body_template not in templates:
            _fail(resolved, f"{where}.body_template names no declared body template")
        launch_modes_value = block.get("launch_modes")
        if launch_modes_value is None:
            launch_modes: tuple[str, ...] = ()
        else:
            if not isinstance(launch_modes_value, list) or not all(
                    _is_nonempty_str(item) for item in launch_modes_value):
                _fail(resolved, f"{where}.launch_modes must be a list of non-empty strings")
            launch_modes = tuple(launch_modes_value)
        description = block["description"]
        if not isinstance(description, str) or not description.strip():
            _fail(resolved, f"{where}.description must be a non-empty string")
        if "\r" in description or "\n" in description:
            _fail(resolved, f"{where}.description must be a single line")
        status_reason = block.get("status_reason")
        if status != "active":
            if not _is_nonempty_str(status_reason):
                _fail(resolved, f"{where}.status_reason is required for status {status!r}")
        elif status_reason is not None:
            _require_str(status_reason, f"{where}.status_reason", resolved)
        twin = block.get("twin_agent")
        if twin is not None:
            _require_str(twin, f"{where}.twin_agent", resolved)
        model_ref = f"{model}#{effort}" if (model is not None and effort is not None) else model
        specs[name] = AgentSpec(
            name=name,
            mode=mode,
            backend=backend,
            install_in_opencode=install,
            model=model,
            effort=effort,
            model_ref=model_ref,
            family=family,
            permission_profile=profile,
            body_template=body_template,
            status=status,
            status_reason=status_reason,
            twin_agent=twin,
            launch_modes=launch_modes,
            description=description,
        )
    for name, agent_value in agents_raw.items():
        twin = agent_value.get("twin_agent")
        if twin is None:
            continue
        target = specs.get(twin)
        if target is None or target.status != "active":
            _fail(resolved, f"agents[{name!r}].twin_agent must name an active agent, got {twin!r}")
    return specs, templates, profiles


def _load_state(path: Path | None, models_path: Path | None) -> _CatalogState:
    """Read the catalog and its model references, reloading when either file's stat key changes."""
    global _cache
    resolved = _resolve_agents_source(path)
    resolved_models = _resolve_models_source(models_path)
    try:
        stat = os.stat(resolved)
    except OSError as error:
        raise InvalidAgentCatalogError(f"{resolved}: cannot read agent catalog: {error}") from error
    try:
        models_stat = os.stat(resolved_models)
    except OSError as error:
        raise InvalidAgentCatalogError(f"{resolved_models}: cannot read models catalog: {error}") from error
    key = (resolved, stat.st_mtime_ns, stat.st_size, resolved_models, models_stat.st_mtime_ns, models_stat.st_size)
    cached = _cache
    if cached is not None and cached[0] == key:
        return cached[1]
    raw = _read_bytes(resolved)
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except UnicodeDecodeError as error:
        raise InvalidAgentCatalogError(f"{resolved}: agent catalog is not UTF-8: {error}") from error
    except tomllib.TOMLDecodeError as error:
        raise InvalidAgentCatalogError(f"{resolved}: agent catalog is not valid TOML: {error}") from error
    try:
        specs, templates, profiles = _parse_and_validate(data, resolved, models_path)
    except InvalidAgentCatalogError:
        raise
    except (OSError, UnicodeDecodeError, model_catalog.InvalidModelsConfig) as error:
        raise InvalidAgentCatalogError(f"{resolved}: models catalog is unreadable or invalid: {error}") from error
    state = _CatalogState(
        agents=MappingProxyType(specs),
        templates=_freeze(templates),
        profiles=_freeze(profiles),
        resolved_agents=resolved,
        resolved_models=resolved_models,
    )
    _cache = (key, state)
    return state


# @beacon[
#   id=agent-catalog@load_catalog,
#   slice_labels=opc-agents-prompts,opc-basic,
#   kind=ast,
#   comment=Return the one immutable, schema-validated agent catalog over the module's sole stat-keyed cache; the default paths resolve once at import and then pay one stat per config file, so a live agents.toml or models.json edit reloads in-process with no restart and a missing, corrupt or invalid catalog raises InvalidAgentCatalogError instead of a fallback.,
# ]
def load_catalog(*, path: Path | None = None,
                 models_path: Path | None = None) -> MappingProxyType[str, AgentSpec]:
    """Return the validated agent catalog, reloading when a source file's stat key changes."""
    return _load_state(path, models_path).agents


def get_agent(name: str, *, path: Path | None = None,
              models_path: Path | None = None) -> AgentSpec | None:
    """Return one registered agent, or None for a name the catalog does not declare."""
    return _load_state(path, models_path).agents.get(name)


def require_agent(name: str, *, path: Path | None = None, models_path: Path | None = None) -> AgentSpec:
    """Return one registered agent, or raise UnknownAgentError."""
    spec = _load_state(path, models_path).agents.get(name)
    if spec is None:
        raise UnknownAgentError(f"unknown agent: {name!r}")
    return spec


def opencode_agents(*, path: Path | None = None,
                    models_path: Path | None = None) -> tuple[AgentSpec, ...]:
    """Return every agent that is staged into OpenCode, in catalog order."""
    return tuple(spec for spec in _load_state(path, models_path).agents.values() if spec.install_in_opencode)


def claude_only_agents(*, path: Path | None = None,
                       models_path: Path | None = None) -> tuple[AgentSpec, ...]:
    """Return every Claude-only (claude-code backend) agent, in catalog order."""
    return tuple(spec for spec in _load_state(path, models_path).agents.values() if spec.backend == "claude-code")


def antigravity_agents(*, path: Path | None = None,
                       models_path: Path | None = None) -> tuple[AgentSpec, ...]:
    """Return every native Antigravity agent, in catalog order."""
    return tuple(spec for spec in _load_state(path, models_path).agents.values() if spec.backend == "antigravity")


# @beacon[
#   id=agent-catalog@native_quick_workers_projection,
#   slice_labels=opc-agents-prompts,opc-basic,opc-allocator,
#   kind=ast,
#   comment=Project every Antigravity agent into the exact eight-key native quick-worker shape the registry and allocator read, emitting the bare gemini-4-neon model id and the one external quick-worker doctrine source so no JSON twin is needed.,
# ]
def native_quick_workers_projection(*, path: Path | None = None,
                                    models_path: Path | None = None) -> dict[str, dict[str, Any]]:
    """Project the Antigravity agents into the native quick-worker registry shape."""
    models = model_catalog.antigravity_models(path=models_path)
    projection: dict[str, dict[str, Any]] = {}
    for spec in _load_state(path, models_path).agents.values():
        if spec.backend != "antigravity":
            continue
        if spec.model is None:
            continue
        bare_model = spec.model.removeprefix("antigravity/")
        model_entry = models[bare_model]
        projection[spec.name] = {
            "backend": "antigravity",
            "model": bare_model,
            "effort": spec.effort,
            "family": spec.family or model_entry["family"],
            "launch": list(spec.launch_modes),
            "quota_note": model_entry["quota_note"],
            "doctrine_source": EXTERNAL_QUICK_WORKER_DOCTRINE,
            "context_reference": dict(model_entry["context_reference"]),
        }
    return projection


def _resolve_template_file(raw: str, resolved_catalog: Path) -> Path:
    """Resolve one relative template path against a temp repo's root, else this checkout's root."""
    candidate = Path(raw)
    if candidate.is_absolute():
        return candidate
    if resolved_catalog.parent.name == "config":
        local = resolved_catalog.parent.parent / candidate
        if local.exists():
            return local
    return REPO_ROOT / candidate


def _overlay_file(template: MappingProxyType[str, Any], name: str, resolved_catalog: Path) -> Path:
    return _resolve_template_file(str(Path(template["overlay_dir"]) / name), resolved_catalog)


def agent_body_text(name: str, *, runtime: str = "opencode", source_override: Path | None = None,
                    path: Path | None = None,
                    models_path: Path | None = None) -> tuple[str, str, Path]:
    """Render one agent's body text, its sha256 and the source file it was read from."""
    state = _load_state(path, models_path)
    spec = state.agents.get(name)
    if spec is None:
        raise UnknownAgentError(f"unknown agent: {name!r}")
    template = state.templates[spec.body_template]
    if "path" in template:
        source = _resolve_template_file(str(template["path"]), state.resolved_agents)
        body = _read_text(source)
        return body, _sha256(body), source
    if "base" in template:
        base_path = _resolve_template_file(str(template["base"]), state.resolved_agents)
        body = _read_text(base_path)
        opening = _read_text(_overlay_file(template, "opening.md", state.resolved_agents)).strip("\n")
        bridge = _read_text(_overlay_file(template, "bridge.md", state.resolved_agents)).strip("\n")
        closing = _read_text(_overlay_file(template, "closing.md", state.resolved_agents)).strip("\n")
        anchor = str(template["bridge_anchor"])
        at = body.find("\n" + anchor)
        if at < 0:
            raise ValueError(f"{name}: body template base has no bridge anchor {anchor!r}")
        body = body[:at + 1] + bridge + "\n\n" + body[at + 1:]
        rendered = opening + "\n\n---\n\n" + body.strip("\n") + "\n\n---\n\n" + closing + "\n"
        return rendered, _sha256(rendered), base_path
    preamble = _read_text(_resolve_template_file(str(template["preamble"]), state.resolved_agents))
    doc_path = Path(source_override) if source_override is not None else Path(
        str(template["external_doctrine_path"]))
    doctrine = _read_text(doc_path)
    rendered = preamble + doctrine
    return rendered, _sha256(rendered), doc_path


# @beacon[
#   id=agent-catalog@render_opencode_agent_md,
#   slice_labels=opc-agents-prompts,opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Render one OpenCode agent's Markdown in memory under the managed header, refusing any Claude-only or Antigravity agent fail-closed and composing description, mode, model, permission rules and the catalog body so staging needs no file scraper.,
# ]
def render_opencode_agent_md(name: str, *, source_override: Path | None = None, path: Path | None = None,
                             models_path: Path | None = None) -> bytes:
    """Render one OpenCode agent file in memory; D6-excluded agents raise instead of being staged."""
    state = _load_state(path, models_path)
    spec = state.agents.get(name)
    if spec is None:
        raise UnknownAgentError(f"unknown agent: {name!r}")
    if not spec.install_in_opencode:
        raise InvalidAgentCatalogError(
            f"{spec.name}: backend {spec.backend!r} must never be staged into OpenCode (D6)")
    lines = [
        MANAGED_AGENT_HEADER,
        "description: '" + spec.description.replace("'", "''") + "'\n",
        f"mode: {spec.mode}\n",
    ]
    if spec.model_ref is not None:
        lines.append(f"model: {spec.model_ref}\n")
    lines.append("permissions:\n")
    for rule in state.profiles[spec.permission_profile]:
        lines.append(f"  - {{action: {rule['action']}, resource: \"{rule['resource']}\", effect: {rule['effect']}}}\n")
    lines.append("---\n")
    body, _, _ = agent_body_text(name, runtime="opencode", source_override=source_override, path=path,
                                 models_path=models_path)
    return "".join(lines + [body]).encode("utf-8")


def twin_agent(name: str, *, path: Path | None = None, models_path: Path | None = None) -> str | None:
    """Return the active twin a non-active agent points at, or None for an active agent."""
    return require_agent(name, path=path, models_path=models_path).twin_agent


def is_permitted_status(name: str, *, path: Path | None = None,
                        models_path: Path | None = None) -> tuple[bool, str | None]:
    """Say whether an agent may launch, with the reason it may not."""
    spec = get_agent(name, path=path, models_path=models_path)
    if spec is None:
        return False, f"unknown agent {name!r}"
    if spec.status == "active":
        return True, None
    return False, spec.status_reason or spec.status
