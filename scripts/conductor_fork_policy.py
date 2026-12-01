"""Pure return-fork forms for [ap:1AJIEE] §6.2. No launch or persistence.

The integration owner supplies established episode fields, a measured context,
and the existing policy reader's scoped selection. This module does not discover
scope, parse Result prose, read bodies, or interpret a model's difficulty.
"""
from __future__ import annotations

from copy import deepcopy
import math


ACTS = (
    "WRITE-PROMPT", "START-SEAT", "RELAY-START", "RELAY-RESUME", "RULE",
    "DECISION", "CONSOLIDATE", "ABSORB", "ANSWER", "ASK", "CARD", "DIAGNOSE",
    "DOC-UPKEEP", "RUN+REPORT", "PREPARE", "HANDOVER",
)
MODES = ("off", "heavy", "all")
HEAVY_CONTEXT = 0.45
HEAVY_BYTES = 30_000
HINT_FIELDS = {"schema_version", "route", "act", "seat", "thread", "stops"}


class ForkPolicyError(ValueError):
    """A typed form/source error, not permission to change a job."""

    def __init__(self, message: str, *, code: str = "invalid_policy", field: str = ""):
        super().__init__(message)
        self.code, self.field = code, field


def _hint(value: dict, field: str, *, nested: bool = False) -> dict:
    if not isinstance(value, dict):
        raise ForkPolicyError("An on-return hint must be a mapping.",
                              code="invalid_on_return", field=field)
    version = value.get("schema_version", 1 if nested else None)
    if type(version) is not int or version != 1:
        raise ForkPolicyError("The on-return version is unavailable or unsupported.",
                              code="invalid_on_return", field=field + ".schema_version")
    unknown = set(value) - HINT_FIELDS
    if unknown:
        raise ForkPolicyError("The on-return hint contains unsupported fields.",
                              code="invalid_on_return", field=field)
    for key in ("seat", "thread"):
        if key in value and (not isinstance(value[key], str) or not value[key].strip()):
            raise ForkPolicyError(f"The on-return {key} must be nonempty text.",
                                  code="invalid_on_return", field=field + "." + key)
    if "route" in value and value["route"] not in ("auto", "fork"):
        raise ForkPolicyError("The on-return route must be auto or fork.",
                              code="invalid_on_return", field=field + ".route")
    if "act" in value and value["act"] not in ACTS:
        raise ForkPolicyError("The on-return act is not a version 1 act.",
                              code="invalid_on_return", field=field + ".act")
    if "stops" in value and (type(value["stops"]) is not int or value["stops"] < 0):
        raise ForkPolicyError("The prior stop count must be an explicit nonnegative integer.",
                              code="invalid_on_return", field=field + ".stops")
    return deepcopy(value)


# @beacon[
#   id=conductor-fork-policy@parse_on_return,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Parses the authored version 1 hint for one exact U1 job key; null or absent job hints stay empty and unsupported target syntax is a visible base-route error rather than an inferred job.,
# ]
def parse_on_return(value: dict | None, *, job: str) -> dict:
    """Return the exact job's hint; null or an unnamed fan-out key means no hint."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ForkPolicyError("The on-return value must be null or a mapping.",
                              code="invalid_on_return", field="on_return")
    if "jobs" not in value:
        return _hint(value, "on_return")
    if set(value) != {"schema_version", "jobs"} or type(value["schema_version"]) is not int or value["schema_version"] != 1:
        raise ForkPolicyError("The fan-out hint must use the version 1 jobs form.",
                              code="invalid_on_return", field="on_return")
    if not isinstance(value["jobs"], dict):
        raise ForkPolicyError("Fan-out jobs must be keyed by their exact U1 job keys.",
                              code="invalid_on_return", field="on_return.jobs")
    for key in value["jobs"]:
        if not isinstance(key, str) or not key:
            raise ForkPolicyError("Each fan-out job key must be nonempty text.",
                                  code="invalid_on_return", field="on_return.jobs")
    hint = value["jobs"].get(job)
    return {} if hint is None else _hint(hint, "on_return.jobs." + job, nested=True)


def normalize_mode(value=None) -> str:
    """Normalize a scalar only; the existing reader, not this function, owns scope."""
    if value is None:
        return "heavy"
    if value is False:
        return "off"
    if value is True or value == "on":
        return "heavy"
    if isinstance(value, str) and value in MODES:
        return value
    raise ForkPolicyError("The conductor fork selection could not be established.",
                          field="conductor_fork")


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _context_observation(value) -> tuple[float | None, dict]:
    if isinstance(value, dict):
        observation = deepcopy(value)
        fraction = value.get("fraction")
        if fraction is None and _number(value.get("used")) and _number(value.get("window")) and value["window"] > 0:
            fraction = value["used"] / value["window"]
    else:
        observation, fraction = {"fraction": value}, value
    if not _number(fraction) or fraction < 0:
        observation["unavailable"] = "The measured base context is unavailable."
        return None, observation
    observation["fraction"] = fraction
    return fraction, observation


def _current_fields(context: dict) -> dict:
    # This is the U2 adapter's episode/current-record extraction, never free text.
    value = context.get("current")
    return value if isinstance(value, dict) else {}


# @beacon[
#   id=conductor-fork-policy@select_fork,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Selects heavy or all from exact episode fields and measured observations; off bypasses hint size and context reads and scoped forms need an established value and scope without a guessed default or difficulty-forced lane.,
# ]
def select_fork(context: dict, policy: dict) -> dict:
    """Return policy facts only; native room/admission remains the native door's."""
    raw = policy.get("conductor_fork")
    scope = deepcopy(policy.get("conductor_fork_scope"))
    # A scoped policy is consumed only as an already established scalar selection.
    if isinstance(raw, dict):
        selection = context.get("policy_selection")
        if not isinstance(selection, dict) or selection.get("established") is not True or (
                "value" not in selection or "scope" not in selection):
            return {"eligible": False, "mode": None, "signals": [], "context": None,
                    "scope": scope, "reason": "The existing reader could not establish the scoped fork selection."}
        scope = deepcopy(selection.get("scope"))
        if selection.get("applies") is not True:
            return {"eligible": False, "mode": None, "signals": [], "context": None,
                    "scope": scope, "reason": "This return is outside the recorded fork scope."}
        raw = selection.get("value")
    try:
        mode = normalize_mode(raw)
    except ForkPolicyError as exc:
        return {"eligible": False, "mode": None, "signals": [], "context": None,
                "scope": scope, "reason": str(exc), "error": {"code": exc.code, "field": exc.field}}
    result = {"eligible": False, "mode": mode, "signals": [], "context": None, "scope": scope}
    if mode == "off":
        return {**result, "reason": "Forks are off; use the ordinary Conductor route."}
    if context.get("adopted") is not True or context.get("provider_installed") is not True:
        return {**result, "reason": "The adopted return path and its provider are not both established."}
    if context.get("otherwise_eligible", True) is not True:
        return {**result, "reason": context.get("ineligible_reason", "This return remains base-owned.")}
    try:
        hint = parse_on_return(context.get("on_return"), job=context.get("job", "main"))
    except ForkPolicyError as exc:
        return {**result, "reason": str(exc), "hint": deepcopy(context.get("on_return")),
                "error": {"code": exc.code, "field": exc.field}}
    if hint.get("act") == "HANDOVER":
        return {**result, "reason": "HANDOVER remains the base Conductor's act."}
    fraction, observation = _context_observation(context.get("context"))
    result["context"] = observation
    signals = result["signals"]
    if hint.get("route") == "fork":
        signals.append({"signal": "authored_hint", "basis": deepcopy(hint)})
    size = context.get("output_size")
    if isinstance(size, dict) and type(size.get("bytes")) is int and size["bytes"] >= HEAVY_BYTES and size.get("metric") == "subtree_utf8_bytes":
        signals.append({"signal": "output_size", "basis": deepcopy(size)})
    current = _current_fields(context)
    if current.get("outcome") in ("blocked", "contract", "PARTIAL") or (
            current.get("verdict") is not None and isinstance(current.get("findings"), (list, dict))
            and bool(current["findings"])):
        signals.append({"signal": "current_outcome", "basis": deepcopy(current)})
    result["unavailable"] = []
    if not isinstance(size, dict) or size.get("metric") != "subtree_utf8_bytes" or type(size.get("bytes")) is not int:
        result["unavailable"].append("The output subtree byte observation is unavailable.")
    if not current:
        result["unavailable"].append("The current outcome fields are unavailable.")
    if mode == "all":
        return {**result, "eligible": True, "reason": "All otherwise eligible returns select the fork lane."}
    if fraction is None:
        return {**result, "reason": "Heavy routing needs an actual measured base context."}
    if fraction >= HEAVY_CONTEXT:
        return {**result, "reason": "The measured base context is at or above 45 percent."}
    if not signals:
        return {**result, "reason": "No established heavy-return signal is present."}
    return {**result, "eligible": True, "reason": "The base is below 45 percent and a heavy-return signal is established."}


# @beacon[
#   id=conductor-fork-policy@select_fork_level,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Keeps the same model and raises only hard returns along its supplied supported variant ladder with the xhigh floor; never changes eligibility or lowers an existing level.,
# ]
def select_fork_level(context: dict, base_model: dict) -> dict:
    """The supplied variants are the model's supported ladder in ascending order."""
    model, variant = base_model.get("model"), base_model.get("variant")
    variants = base_model.get("variants", [])
    if not isinstance(variants, list) or variant not in variants or not all(isinstance(v, str) for v in variants):
        raise ForkPolicyError("The base model's supported variant ladder is unavailable.",
                              code="missing_source", field="base_model.variants")
    try:
        hint = parse_on_return(context.get("on_return"), job=context.get("job", "main"))
    except ForkPolicyError as exc:
        return {"model": model, "variant": variant, "reason": str(exc)}
    current = _current_fields(context)
    hard = current.get("outcome") in ("blocked", "contract") or hint.get("stops", 0) > 0
    if not hard:
        return {"model": model, "variant": variant, "reason": "This return inherits the existing fork level."}
    index = variants.index(variant)
    target = min(index + 1, len(variants) - 1)
    if "xhigh" in variants:
        target = max(target, variants.index("xhigh"), index)
    selected = variants[target]
    return {"model": model, "variant": selected,
            "reason": ("No higher supported level exists." if selected == variant
                       else "A blocked or contract outcome or an explicit prior stop selects a higher supported level.")}
