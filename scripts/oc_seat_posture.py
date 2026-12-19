#!/usr/bin/env python3
"""The one seat-choice seam on declared facts only (`choose_seat`, U6-P4, R10, R14).

Reads only declared inputs from the admitted build and the one engine store through Room:
- durable program exclusions from `Room.program(program)` expanded via `engine.state.sessions` (one family rule);
- temporary pool closures from `Room.allocator(program)` (`not_found` and null `closed_families` both apply zero
  closures while staying distinct in Room; programless starts read no closure row);
- ladders from `Room.allocator_ladders(resolved=False)` with R14 program-scoped precedence over global ladders;
- exact model-to-family entries and provider routes from `config/allocator-providers.json`;
- registered agent models strictly from `agent_catalog` (`config/agents.toml`) and RB-3 `native_quick_worker`
  (zero `.md` frontmatter fallbacks);
- static RB-3 engine routing via `oc_backend.backend_for(..., announce=False)` for `neon_allowed`.

No bands, no posture switch, no environment overrides, no swallowed failures.
Declared OpenRouter routes retain their pool identity for downstream launch admission.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import math
from pathlib import Path
import re
import sys
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from allocator_providers import (  # noqa: E402
    ProviderDataError,
    call_families as _provider_call_families,
    family_aliases,
    load_provider_data,
    meter_families,
)
import oc_backend  # noqa: E402

LADDERS_SOURCE = "engine.sqlite3"
TIERS = ("preferred", "acceptable", "last_resort")
HELPERS = "helpers"


class SeatChoiceError(oc_backend.SeatError, RuntimeError):
    """A loud seat-choice refusal carrying its machine-readable code and passed-over trail."""

    def __init__(
        self,
        message: str,
        *,
        code: str,
        passed_over: Sequence[Mapping[str, Any]] = (),
        exit_code: int = oc_backend.EXIT_ERROR,
    ):
        self.passed_over = tuple(dict(item) for item in passed_over)
        super().__init__(
            message,
            exit_code,
            code=code,
            error={"code": code, "message": message, "extra": {"passed_over": list(self.passed_over)}},
        )


@dataclass(frozen=True)
class SeatChoice:
    """One resolved seat choice with its declared pool, pool meter summary, passed-over trail, ladder, and rung."""

    agent: str | None
    model: str
    variant: str | None
    pool: str | None
    pool_read: dict[str, Any] | None
    passed_over: tuple[dict[str, Any], ...]
    ladder: str | None
    rung: str | None


@dataclass(frozen=True)
class StandingSeat:
    agent: str
    detail: str


@dataclass(frozen=True)
class Closure:
    """One answered Room allocator policy (temporary closures, role defaults, and line policy)."""

    where: dict = field(default_factory=dict)
    warning: str | None = None
    seats: dict = field(default_factory=dict)
    state: str = "active"
    lines_cap: int | None = None
    line_summary: str | None = None

    @property
    def families(self) -> frozenset:
        return frozenset(self.where)


@dataclass(frozen=True)
class Rung:
    agent: str
    seat: str
    family: str
    passed: tuple = ()

    def __getitem__(self, index):
        return (self.agent, self.seat, self.family, self.passed)[index]


def call_families() -> dict[str, str]:
    """Provider id -> subscription family, from the admitted build's provider table and RB-3 native workers."""
    return _provider_call_families()


def family_of(model: str | None, families: Mapping[str, str] | None = None) -> str | None:
    """Exact lookup of subscription pool for `<provider>/<model>[#variant]`."""
    if not model or "/" not in model:
        return None
    mapping = call_families() if families is None else families
    return mapping.get(model.split("/", 1)[0])


# @beacon[
#   id=oc-seat-posture@model_of_agent,
#   slice_labels=opc-agents-prompts,opc-allocator,
#   kind=ast,
#   comment=Resolve an agent's provider/model#effort strictly from RB-3 native_quick_worker or agent_catalog (config/agents.toml) with zero .md frontmatter scraper fallback and zero alternate directory override.,
# ]
def model_of_agent(agent: str | None) -> str | None:
    """Resolve an agent's model_ref strictly from native_quick_worker or agent_catalog (zero .md fallback)."""
    if not agent or not isinstance(agent, str):
        return None
    native = oc_backend.native_quick_worker(agent)
    if native:
        return f"{native['backend']}/{native['model']}#{native['effort']}"
    import agent_catalog

    spec = agent_catalog.get_agent(agent)
    return spec.model_ref if spec is not None else None


def seat_model(seat: str) -> str | None:
    """Resolve a catalog seat or its quick- twin strictly from agent_catalog and RB-3 native_quick_worker."""
    for name in (seat, f"quick-{seat}"):
        model = model_of_agent(name)
        if model:
            return model
    return None


# @beacon[
#   id=oc-seat-posture@role_ladder,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Resolve one role name through a normalized role-to-ladder map (underscore/hyphen folded) returning the ladder name or None when unmapped; moved here from oc_allocator_compile.,
# ]
def role_ladder(role: str | None, roles: Mapping[str, str], ladders: Mapping[str, Any] | None = None) -> str | None:
    """Resolve one role word through the normalized `roles` map (hyphen-folded too); None if unmapped."""
    from oc_allocator_compile import _role

    if not role or not isinstance(roles, Mapping):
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


def _normalize_roles(roles: Any) -> dict[str, str]:
    from oc_allocator_compile import _role

    out: dict[str, str] = {}
    for name, ladder in (roles.items() if isinstance(roles, Mapping) else ()):
        if not isinstance(ladder, str) or not ladder.strip():
            continue
        target = ladder.strip()
        key = _role(name)
        if not key:
            continue
        out[key] = target
        folded = " ".join(key.replace("-", " ").split())
        if folded and folded != key:
            out.setdefault(folded, target)
    return out


def _room_error_detail(answer: Any, default_code: str) -> tuple[str, str]:
    if not isinstance(answer, Mapping):
        return default_code, "malformed Room response"
    err = answer.get("error")
    if isinstance(err, Mapping):
        code = str(err.get("code") or default_code)
        msg = str(err.get("message") or code)
        return code, msg
    if err:
        return default_code, str(err)
    return default_code, str(answer.get("stale") or default_code)


def _read_ladders_answer(*, room: Any = None, resolved: bool = True) -> dict[str, Any]:
    """Read Room.allocator_ladders fail-closed; raises SeatChoiceError on any open/read/envelope error."""
    owned = room is None
    active_room = room
    try:
        if owned:
            from engine.room import Room

            active_room = Room.open()
        answer = active_room.allocator_ladders(overlay_scope=None, resolved=resolved)
    except SeatChoiceError:
        raise
    except Exception as exc:  # noqa: BLE001 - fail loudly with typed code
        raise SeatChoiceError(f"ladder_unreadable: {exc}", code="ladder_unreadable") from exc
    finally:
        if owned and active_room is not None:
            active_room.store.close()

    if not isinstance(answer, Mapping) or answer.get("error") or answer.get("ok") is False:
        code, msg = _room_error_detail(answer, "ladder_unreadable")
        raise SeatChoiceError(f"ladder_unreadable ({code}): {msg}", code="ladder_unreadable")
    return dict(answer)


# @beacon[
#   id=oc-seat-posture@read_ladders,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Read resolved ordinary ladders strictly from engine.sqlite3 via Room.allocator_ladders; refuses loudly on any store or Room error with zero None fallback.,
# ]
def read_ladders(*, room: Any = None) -> tuple[dict, str]:
    """Read the ordinary resolved ladders from engine.sqlite3 via Room; refuses loudly on failure."""
    answer = _read_ladders_answer(room=room, resolved=True)
    data = answer.get("data")
    ladders = data.get("ladders") if isinstance(data, Mapping) else None
    if not isinstance(ladders, dict):
        raise SeatChoiceError("ladder_unreadable: Room returned no ladders mapping", code="ladder_unreadable")
    return ladders, LADDERS_SOURCE


# @beacon[
#   id=oc-seat-posture@read_ladder_policy,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Read ordinary three-tier ladders and normalized role-to-ladder map from engine.sqlite3 via Room.allocator_ladders with zero retired policy keys; refuses loudly on any failure.,
# ]
def read_ladder_policy(*, room: Any = None) -> tuple[dict, str]:
    """Read ladders and normalized roles from engine.sqlite3 via Room; refuses loudly on failure."""
    answer = _read_ladders_answer(room=room, resolved=True)
    data = answer.get("data")
    if not isinstance(data, Mapping) or not isinstance(data.get("ladders"), dict):
        raise SeatChoiceError("ladder_unreadable: Room returned no ladder policy data", code="ladder_unreadable")
    return {"ladders": data["ladders"], "roles": _normalize_roles(data.get("roles"))}, LADDERS_SOURCE


def family_words(value: Any) -> set[str]:
    """Normalize explicit family words through the provider registry's families, meters, and aliases."""
    calls, meters, aliases = _provider_call_families(), meter_families(), family_aliases()
    names = {**calls, **meters, **aliases, **{f: f for f in (*calls.values(), *meters.values())}}
    words = value if isinstance(value, (list, tuple, set)) else re.split(r",|;|&|\band\b", str(value or ""))
    found: set[str] = set()
    for word in words:
        word = " ".join(str(word or "").strip().strip("[]'\"").lower().split())
        if word and word != "none":
            found.add(names.get(word, word))
    return found


# @beacon[
#   id=oc-seat-posture@closed_families,
#   slice_labels=opc-allocator,opc-session-lifecycle,
#   kind=ast,
#   comment=Read one program's temporary pool closures strictly from Room.allocator(program): programless returns empty without reading Room, not_found and null closed_families return empty Closure, and any other Room error refuses loudly.,
# ]
def closed_families(program: str | None, *, room: Any = None) -> Closure:
    """Read a program's temporary pool closures from Room.allocator(program); refuses loudly on errors."""
    if program is None:
        return Closure()
    owned = room is None
    active_room = room
    try:
        if owned:
            from engine.room import Room

            active_room = Room.open()
        answer = active_room.allocator(program)
    except SeatChoiceError:
        raise
    except Exception as exc:  # noqa: BLE001 - fail loudly
        raise SeatChoiceError(f"allocator authority unreadable: {exc}", code="allocator_unreadable") from exc
    finally:
        if owned and active_room is not None:
            active_room.store.close()

    if not isinstance(answer, Mapping):
        raise SeatChoiceError("allocator authority unreadable: malformed response", code="allocator_unreadable")
    err = answer.get("error")
    if answer.get("ok") is False or err:
        code, msg = _room_error_detail(answer, "allocator_unreadable")
        if code == "not_found":
            return Closure()
        raise SeatChoiceError(f"allocator authority unreadable ({code}): {msg}", code=code)
    data = answer.get("data")
    if not isinstance(data, Mapping):
        raise SeatChoiceError("allocator authority unreadable: missing policy data", code="allocator_unreadable")
    raw_closed = data.get("closed_families")
    if raw_closed is None:
        where: dict[str, list[str]] = {}
    elif isinstance(raw_closed, list):
        where = {str(fam): ["policy"] for fam in raw_closed}
    else:
        raise SeatChoiceError(
            "allocator authority unreadable: malformed closed_families", code="allocator_unreadable"
        )
    seats = dict(data["role_seats"]) if isinstance(data.get("role_seats"), Mapping) else {}
    return Closure(
        where=where,
        warning=None,
        seats=seats,
        state=str(data.get("state") or "active"),
        lines_cap=data.get("lines_cap"),
        line_summary=data.get("line_summary"),
    )


# @beacon[
#   id=oc-seat-posture@helper_rungs,
#   slice_labels=opc-allocator,
#   kind=ast,
#   comment=Flatten one named ladder's three declared tiers (preferred, acceptable, last_resort) in order.,
# ]
def helper_rungs(ladders: Mapping[str, Any] | None, *, ladder_name: str = HELPERS) -> list[str]:
    """The named ladder's seats in declared tier order (preferred, acceptable, last_resort)."""
    ladder = (ladders or {}).get(ladder_name)
    if not isinstance(ladder, Mapping):
        return []
    seats: list[str] = []
    for tier in TIERS:
        listed = ladder.get(tier) or []
        listed = [listed] if isinstance(listed, str) else listed if isinstance(listed, (list, tuple)) else []
        seats.extend(s.strip() for s in listed if isinstance(s, str) and s.strip())
    return seats


# ------------------------------------------------------------------------------------ declared catalog & route helpers


def _load_catalog(catalog: Mapping[str, Any] | None) -> Mapping[str, Any]:
    if catalog is None:
        try:
            return load_provider_data()
        except ProviderDataError as exc:
            raise SeatChoiceError(f"catalog_unreadable: {exc}", code="catalog_unreadable") from exc
    if not isinstance(catalog, Mapping):
        raise SeatChoiceError("catalog_unreadable: catalog must be a mapping", code="catalog_unreadable")
    return catalog


def _provider_row_for_call_provider(call_provider: str | None, catalog: Mapping[str, Any]) -> Mapping[str, Any] | None:
    if not call_provider:
        return None
    providers = catalog.get("providers")
    if not isinstance(providers, Mapping):
        return None
    for row in providers.values():
        if isinstance(row, Mapping) and row.get("call_provider") == call_provider:
            return row
    return None


def _model_pool(bare_model: str | None, catalog: Mapping[str, Any]) -> str | None:
    """Exact declared subscription_family for `<call_provider>/<model>` from catalog providers."""
    if not bare_model or "/" not in bare_model:
        return None
    provider = bare_model.split("/", 1)[0]
    row = _provider_row_for_call_provider(provider, catalog)
    if row is None:
        return None
    pool = row.get("subscription_family")
    return pool if isinstance(pool, str) and pool else None


def _parse_model_spec(spec: str, variant: str | None = None) -> tuple[str, str | None]:
    try:
        parts = oc_backend.model_parts(spec)
    except oc_backend.SeatError as exc:
        raise SeatChoiceError(str(exc), code="invalid_model") from exc
    bare_model = f"{parts['provider']}/{parts['model']}"
    spec_variant = parts["variant"]
    if variant and spec_variant and variant != spec_variant:
        raise SeatChoiceError(
            f"variant_conflict: model {spec!r} specifies {spec_variant!r} while variant is {variant!r}",
            code="variant_conflict",
        )
    return bare_model, (variant or spec_variant)


def _is_neon_backend(bare_model: str | None, agent: str | None = None) -> bool:
    """Static RB-3 engine check (`oc_backend.backend_for(..., announce=False)`): True iff routed to antigravity."""
    if agent:
        native = oc_backend.native_quick_worker(agent)
        if native:
            return native.get("backend") == "antigravity"
    if not bare_model:
        return False
    return oc_backend.backend_for(bare_model, announce=False) == "antigravity"


def _normalize_refused(refused: Sequence[Any]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for item in refused or ():
        if isinstance(item, Mapping):
            entries.append(dict(item))
        elif isinstance(item, str) and item.strip():
            token = item.strip()
            entries.append({"token": token, "reason": "refused"})
        else:
            raise SeatChoiceError(f"invalid refused entry: {item!r}", code="invalid_argument")
    return entries


def _match_refused(candidate: Mapping[str, Any], refused_entries: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
    """Match a candidate rung against explicit admission/refusal entries by exact identity."""
    rung_id = candidate.get("rung_id")
    agent = candidate.get("agent")
    raw_agent = candidate.get("raw_agent")
    model = candidate.get("model")
    pool = candidate.get("pool")
    for entry in refused_entries:
        token = entry.get("token")
        if token is not None:
            if token in {x for x in (rung_id, agent, raw_agent, model, pool) if x}:
                return dict(entry)
            continue
        matched = False
        if "rung" in entry and entry["rung"] is not None:
            if rung_id != entry["rung"]:
                continue
            matched = True
        if "agent" in entry and entry["agent"] is not None:
            if entry["agent"] not in (agent, raw_agent):
                continue
            matched = True
        if "model" in entry and entry["model"] is not None:
            if model != entry["model"]:
                continue
            matched = True
        if "pool" in entry and entry["pool"] is not None:
            if pool != entry["pool"]:
                continue
            matched = True
        if matched:
            return dict(entry)
    return None


def _select_ladder_row(
    items: Sequence[Mapping[str, Any]],
    *,
    role: str | None,
    program: str | None,
) -> Mapping[str, Any]:
    """Select one enabled ladder row: R14 program-scoped ladder first, else global ladder; refuse unmapped."""
    from oc_allocator_compile import _role

    if not role or not isinstance(role, str) or not role.strip():
        raise SeatChoiceError(f"unmapped_role: role is empty ({role!r})", code="unmapped_role")

    role_norm = _role(role)
    role_folded = " ".join(role_norm.replace("-", " ").split())
    enabled = [row for row in items if isinstance(row, Mapping) and row.get("enabled")]

    def find_in_scope(scope_rows: Sequence[Mapping[str, Any]]) -> Mapping[str, Any] | None:
        by_id: dict[str, Mapping[str, Any]] = {}
        roles_map: dict[str, str] = {}
        for row in scope_rows:
            lid = str(row.get("ladder_id") or "")
            if not lid:
                continue
            by_id[lid] = row
            for rname in row.get("roles") or ():
                if isinstance(rname, str) and rname.strip():
                    roles_map[rname] = lid
        matched_id = role_ladder(role, roles_map, by_id)
        if matched_id is not None:
            return by_id[matched_id]
        for row in scope_rows:
            lname = _role(row.get("ladder_name") or "")
            if lname in (role_norm, role_folded) or " ".join(lname.replace("-", " ").split()) == role_folded:
                return row
        return None

    if program is not None:
        prog_rows = [
            row for row in enabled if row.get("scope_kind") == "program" and row.get("scope_key") == program
        ]
        found = find_in_scope(prog_rows)
        if found is not None:
            return found

    global_rows = [row for row in enabled if row.get("scope_kind") == "global" and row.get("scope_key") == "*"]
    found = find_in_scope(global_rows)
    if found is not None:
        return found
    raise SeatChoiceError(f"unmapped_role: no enabled ladder maps role {role!r}", code="unmapped_role")


def _select_named_ladder_row(
    items: Sequence[Mapping[str, Any]],
    *,
    ladder: str,
    program: str | None,
) -> Mapping[str, Any]:
    """Select one enabled ladder by exact ladder_id or normalized ladder_name (R14 program scope before global)."""
    from oc_allocator_compile import _role

    if not isinstance(ladder, str) or not ladder.strip():
        raise SeatChoiceError(f"unknown_ladder: ladder is empty ({ladder!r})", code="unknown_ladder")

    ladder_raw = ladder.strip()
    ladder_norm = _role(ladder_raw)
    ladder_folded = " ".join(ladder_norm.replace("-", " ").split())
    enabled = [row for row in items if isinstance(row, Mapping) and row.get("enabled")]

    def match_in(scope_rows: Sequence[Mapping[str, Any]]) -> Mapping[str, Any] | None:
        for row in scope_rows:
            if str(row.get("ladder_id") or "") == ladder_raw:
                return row
        for row in scope_rows:
            lname = _role(row.get("ladder_name") or "")
            if lname in (ladder_norm, ladder_folded) or " ".join(lname.replace("-", " ").split()) == ladder_folded:
                return row
        return None

    if program is not None:
        prog_rows = [
            row for row in enabled if row.get("scope_kind") == "program" and row.get("scope_key") == program
        ]
        found = match_in(prog_rows)
        if found is not None:
            return found

    global_rows = [row for row in enabled if row.get("scope_kind") == "global" and row.get("scope_key") == "*"]
    found = match_in(global_rows)
    if found is not None:
        return found

    for row in enabled:
        if str(row.get("ladder_id") or "") == ladder_raw:
            return row

    raise SeatChoiceError(f"unknown_ladder: no enabled ladder matches {ladder!r}", code="unknown_ladder")


def _resolve_rung_candidate(
    rung: Mapping[str, Any],
    *,
    catalog: Mapping[str, Any],
    explicit_variant: str | None,
    prefer_quick: bool = False,
) -> dict[str, Any]:
    tier = str(rung.get("tier") or "")
    ordinal = int(rung.get("ordinal", 0))
    rung_id = f"{tier}:{ordinal}"
    raw_agent = str(rung.get("agent") or "").strip()

    names: tuple[str, ...] = ()
    if raw_agent:
        if raw_agent.startswith("quick-"):
            names = (raw_agent,)
        elif prefer_quick:
            names = (f"quick-{raw_agent}", raw_agent)
        else:
            names = (raw_agent, f"quick-{raw_agent}")
    chosen_agent = raw_agent
    resolved_ref = None
    for name in names:
        ref = model_of_agent(name)
        if ref is not None:
            chosen_agent = name
            resolved_ref = ref
            break

    bare_model: str | None = None
    rung_variant: str | None = None
    rung_effort = str(rung.get("effort") or "").strip() or None
    if resolved_ref is not None:
        bare_model, agent_variant = _parse_model_spec(resolved_ref)
        rung_variant = explicit_variant or rung_effort or agent_variant
    else:
        raw_model = str(rung.get("model") or "").strip()
        if raw_model:
            bare_model, model_variant = _parse_model_spec(raw_model)
            rung_variant = explicit_variant or rung_effort or model_variant

    pool = _model_pool(bare_model, catalog)
    return {
        "rung_id": rung_id,
        "tier": tier,
        "ordinal": ordinal,
        "raw_agent": raw_agent,
        "agent": chosen_agent,
        "model": bare_model,
        "variant": rung_variant,
        "pool": pool,
    }


def _evaluate_candidate_rules(
    cand: Mapping[str, Any],
    *,
    exclusions: Sequence[str],
    closed_pools: frozenset[str],
    neon_allowed: bool,
    concurrent_neon_allowed: bool = True,
    refused_entries: Sequence[Mapping[str, Any]],
    catalog: Mapping[str, Any],
) -> dict[str, Any] | None:
    """Return a passed-over record dict if `cand` is disallowed, else None."""
    from engine.state import sessions as state_sessions

    base = {
        "rung": cand.get("rung_id"),
        "agent": cand.get("agent"),
        "model": cand.get("model"),
        "pool": cand.get("pool"),
    }
    matched_refusal = _match_refused(cand, refused_entries)
    if matched_refusal is not None:
        reason = str(matched_refusal.get("reason") or "refused")
        detail = str(matched_refusal.get("error") or matched_refusal.get("detail") or reason)
        entry = {**base, "reason": reason, "detail": detail}
        if matched_refusal.get("session"):
            entry["session"] = str(matched_refusal["session"])
        return entry

    bare_model = cand.get("model")
    if not bare_model:
        return {**base, "reason": "unknown_model", "detail": f"agent {cand.get('agent')!r} has no declared model"}

    if not neon_allowed and _is_neon_backend(bare_model, cand.get("agent")):
        return {
            **base,
            "reason": "neon_forbidden_for_background",
            "detail": f"model {bare_model!r} routes to antigravity while neon_allowed is false",
        }

    if not concurrent_neon_allowed and _is_neon_backend(bare_model, cand.get("agent")):
        return {
            **base,
            "reason": "concurrent_neon_worker_requires_opt_in",
            "detail": (
                f"model {bare_model!r} routes to antigravity; "
                "pass --allow-concurrent-neon or use --route scouted"
            ),
        }

    admit = state_sessions.x11_admit_request(exclusions, requested_model=bare_model, catalog=catalog)
    if not admit["proved"]:
        models = catalog.get("models")
        in_catalog = isinstance(models, Mapping) and bare_model in models
        reason = "excluded_family" if in_catalog else "unknown_catalog_model"
        return {**base, "reason": reason, "detail": str(admit.get("reason") or reason)}

    pool = cand.get("pool")
    if pool is not None and pool in closed_pools:
        return {**base, "reason": "pool_closed", "detail": f"subscription pool {pool!r} is closed"}

    return None


# ------------------------------------------------------------------------------------ R5 pooled DeepSeek group


def _finite_num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _deepseek_pools(catalog: Mapping[str, Any]) -> frozenset[str]:
    fams = catalog.get("subscription_families")
    if not isinstance(fams, Mapping):
        return frozenset()
    return frozenset(
        str(name)
        for name, row in fams.items()
        if isinstance(row, Mapping) and row.get("deepseek_pool") is True
    )


def _pool_meter_id(pool: str, catalog: Mapping[str, Any]) -> str | None:
    providers = catalog.get("providers")
    if not isinstance(providers, Mapping):
        return None
    for meter_id, row in providers.items():
        if isinstance(row, Mapping) and row.get("subscription_family") == pool:
            return str(meter_id)
    return None


def _pooled_model_key(bare_model: str | None, catalog: Mapping[str, Any]) -> tuple[str, str] | None:
    if not bare_model or "/" not in bare_model:
        return None
    models = catalog.get("models")
    entry = models.get(bare_model) if isinstance(models, Mapping) else None
    if not isinstance(entry, Mapping):
        return None
    family = entry.get("family")
    pool_model = entry.get("pool_model")
    if (
        not isinstance(family, str)
        or not family
        or not isinstance(pool_model, str)
        or not pool_model
        or pool_model != pool_model.strip()
    ):
        return None
    return family, pool_model


def _group_candidates(
    candidates: Sequence[Mapping[str, Any]],
    *,
    catalog: Mapping[str, Any],
) -> list[list[int]]:
    """Partition ordered candidates into single rungs or consecutive R5 pooled groups (same tier, declared (family, pool_model), effort, distinct DeepSeek pools)."""
    ds_pools = _deepseek_pools(catalog)
    groups: list[list[int]] = []
    idx = 0
    total = len(candidates)
    while idx < total:
        first = candidates[idx]
        first_pool = first.get("pool")
        first_key = _pooled_model_key(first.get("model"), catalog)
        if first_pool not in ds_pools or first_key is None:
            groups.append([idx])
            idx += 1
            continue
        group = [idx]
        seen_pools = {first_pool}
        nxt = idx + 1
        while nxt < total:
            cand = candidates[nxt]
            cand_pool = cand.get("pool")
            if (
                cand.get("tier") == first.get("tier")
                and cand_pool in ds_pools
                and cand_pool not in seen_pools
                and _pooled_model_key(cand.get("model"), catalog) == first_key
                and cand.get("variant") == first.get("variant")
            ):
                group.append(nxt)
                seen_pools.add(cand_pool)
                nxt += 1
            else:
                break
        groups.append(group)
        idx = nxt
    return groups


def _read_pool_meter(pool: str, catalog: Mapping[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    """One direct uncached provider read through oc_usage_api.read_provider; failures return (None, reason)."""
    import oc_usage_api

    meter_id = _pool_meter_id(pool, catalog)
    if not meter_id:
        return None, f"no meter declared for pool {pool!r}"
    if meter_id not in oc_usage_api.PROVIDERS:
        adapter = {
            "opencode-go": "oc_usage_go",
            "ollama": "oc_usage_ollama",
            "commandcode": "oc_usage_cmdcode",
            "opendesign": "oc_usage_opendesign",
        }.get(meter_id)
        if adapter is not None:
            __import__(adapter)
    try:
        reading = oc_usage_api.read_provider(meter_id)
    except Exception as exc:  # noqa: BLE001 - refused/unreadable read becomes not known by name
        return None, f"{type(exc).__name__}: {exc}"
    if not isinstance(reading, Mapping):
        return None, "provider meter returned non-mapping"
    return dict(reading), None


def _evaluate_go_reading(reading: Mapping[str, Any]) -> dict[str, Any]:
    windows = reading.get("windows")
    pdata = reading.get("provider_data")
    statuses = pdata.get("window_statuses") if isinstance(pdata, Mapping) else None
    if not isinstance(windows, list) or not isinstance(statuses, Mapping):
        return {"standing": "not known", "reason": "go missing windows or window_statuses"}
    by_id: dict[str, Mapping[str, Any]] = {}
    for row in windows:
        if not isinstance(row, Mapping) or not isinstance(row.get("id"), str) or row["id"] in by_id:
            return {"standing": "not known", "reason": "go malformed or duplicate window"}
        by_id[row["id"]] = row

    required = ("5h", "weekly", "monthly")
    percents: dict[str, float] = {}
    win_statuses: dict[str, str] = {}
    for wid in required:
        row = by_id.get(wid)
        if row is None:
            return {"standing": "not known", "reason": f"go missing required window {wid}"}
        status = statuses.get(wid)
        if status not in ("ok", "rate-limited"):
            return {"standing": "not known", "reason": f"go {wid} status missing or unrecognized ({status!r})"}
        pct = _finite_num(row.get("percent_used"))
        if pct is None or pct < 0.0 or pct > 100.0:
            return {"standing": "not known", "reason": f"go {wid} percent missing or out of range"}
        if "limit" in row and row["limit"] is not None:
            lim = _finite_num(row["limit"])
            if lim is None or lim <= 0.0:
                return {"standing": "not known", "reason": f"go {wid} limit non-positive or invalid"}
        if "remaining" in row and row["remaining"] is not None and _finite_num(row["remaining"]) is None:
            return {"standing": "not known", "reason": f"go {wid} remaining invalid"}
        percents[wid] = pct
        win_statuses[wid] = status

    for wid in required:
        if win_statuses[wid] == "rate-limited":
            return {"standing": "ineligible", "reason": f"go {wid} rate-limited", "flag": "rate-limited"}
        rem = _finite_num(by_id[wid].get("remaining"))
        if percents[wid] >= 100.0 or (rem is not None and rem <= 0.0):
            return {"standing": "ineligible", "reason": f"go {wid} exhausted", "flag": "pool_exhausted"}

    fracs = {wid: (100.0 - percents[wid]) / 100.0 for wid in required}
    return {"standing": "eligible", "min_remaining_fraction": min(fracs.values()), "windows": fracs}


def _evaluate_ollama_reading(reading: Mapping[str, Any]) -> dict[str, Any]:
    pdata = reading.get("provider_data")
    if pdata is not None and not isinstance(pdata, Mapping):
        return {"standing": "not known", "reason": "ollama malformed provider_data"}
    if isinstance(pdata, Mapping):
        for key in ("session", "weekly"):
            if key in pdata and not isinstance(pdata[key], Mapping):
                return {"standing": "not known", "reason": f"ollama {key} is null or not an object"}
        raw_inc = pdata.get("included")
        if "included" in pdata:
            if not isinstance(raw_inc, Mapping):
                return {"standing": "not known", "reason": "ollama included is null or not an object"}
            for key in ("session", "weekly"):
                if key in raw_inc and not isinstance(raw_inc[key], Mapping):
                    return {"standing": "not known", "reason": f"ollama included.{key} is null or not an object"}
            if ("session" in raw_inc) != ("weekly" in raw_inc):
                return {"standing": "not known", "reason": "ollama legacy answer missing paired session/weekly window"}
            for key in ("session", "weekly"):
                if key in raw_inc:
                    rp = _finite_num(raw_inc[key].get("remaining_percent"))
                    if rp is None or rp < 0.0 or rp > 100.0:
                        return {"standing": "not known", "reason": f"ollama included.{key}.remaining_percent invalid"}
            if "allowance_usd" in raw_inc or "balance_usd" in raw_inc:
                al = _finite_num(raw_inc.get("allowance_usd"))
                bal = _finite_num(raw_inc.get("balance_usd"))
                if al is None or al <= 0.0 or bal is None or bal > al:
                    return {"standing": "not known", "reason": "ollama included monthly allowance/balance invalid"}

    windows = reading.get("windows")
    if not isinstance(windows, list) or not windows:
        return {"standing": "not known", "reason": "ollama returned no windows"}
    by_id: dict[str, Mapping[str, Any]] = {}
    for row in windows:
        if not isinstance(row, Mapping) or not isinstance(row.get("id"), str) or row["id"] in by_id:
            return {"standing": "not known", "reason": "ollama malformed, null, or duplicate window"}
        by_id[row["id"]] = row

    if ("5h" in by_id) != ("weekly" in by_id):
        return {"standing": "not known", "reason": "ollama legacy answer missing paired session/weekly window"}

    if isinstance(pdata, Mapping) and "allowance_usd" in pdata and pdata["allowance_usd"] is not None:
        al_pd = _finite_num(pdata["allowance_usd"])
        if al_pd is None or al_pd <= 0.0 or "monthly" not in by_id:
            return {"standing": "not known", "reason": "ollama monthly allowance incomplete or non-positive"}

    validated: list[tuple[str, float, float]] = []
    for wid, row in by_id.items():
        unit = row.get("unit")
        if wid == "monthly" or unit == "usd":
            allowance = _finite_num(row.get("limit"))
            balance = _finite_num(row.get("remaining"))
            if allowance is None or allowance <= 0.0 or balance is None:
                return {"standing": "not known", "reason": "ollama monthly allowance_usd or balance_usd invalid"}
            if balance > allowance:
                return {"standing": "not known", "reason": "ollama balance_usd exceeds allowance_usd"}
            validated.append((wid, balance, allowance))
        elif wid in ("5h", "weekly") or unit == "percent":
            if "limit" in row and row["limit"] is not None:
                lim = _finite_num(row["limit"])
                if lim is None or lim <= 0.0:
                    return {"standing": "not known", "reason": f"ollama {wid} non-positive limit"}
            rem = _finite_num(row.get("remaining"))
            if rem is None or rem < 0.0 or rem > 100.0:
                return {"standing": "not known", "reason": f"ollama {wid} remaining_percent invalid or out of range"}
            validated.append((wid, rem, 100.0))
        else:
            return {"standing": "not known", "reason": f"ollama unrecognized window {wid!r}"}

    for wid, rem, _lim in validated:
        if rem <= 0.0:
            return {"standing": "ineligible", "reason": f"ollama {wid} exhausted", "flag": "pool_exhausted"}

    fracs = {wid: rem / lim for wid, rem, lim in validated}
    return {"standing": "eligible", "min_remaining_fraction": min(fracs.values()), "windows": fracs}


def _evaluate_cmdcode_reading(reading: Mapping[str, Any]) -> dict[str, Any]:
    windows = reading.get("windows")
    pdata = reading.get("provider_data")
    statuses = pdata.get("window_statuses") if isinstance(pdata, Mapping) else None
    if not isinstance(windows, list) or not isinstance(statuses, Mapping):
        return {"standing": "not known", "reason": "cmdcode missing windows or window_statuses"}
    by_id: dict[str, Mapping[str, Any]] = {}
    for row in windows:
        if not isinstance(row, Mapping) or not isinstance(row.get("id"), str) or row["id"] in by_id:
            return {"standing": "not known", "reason": "cmdcode malformed or duplicate window"}
        by_id[row["id"]] = row

    for wid in ("5h", "weekly", "monthly"):
        if wid not in by_id:
            return {"standing": "not known", "reason": f"cmdcode missing required window {wid}"}

    parsed_rolling: dict[str, tuple[float, float, float | None, str]] = {}
    for wid in ("5h", "weekly"):
        row = by_id[wid]
        status = statuses.get(wid)
        if status not in ("ok", "rate-limited"):
            return {"standing": "not known", "reason": f"cmdcode {wid} status unrecognized ({status!r})"}
        used = _finite_num(row.get("used"))
        cap = _finite_num(row.get("limit"))
        rem = _finite_num(row.get("remaining")) if row.get("remaining") is not None else None
        if used is None or used < 0.0 or cap is None or cap <= 0.0:
            return {"standing": "not known", "reason": f"cmdcode {wid} used or cap invalid"}
        if row.get("remaining") is not None and (rem is None or rem > cap):
            return {"standing": "not known", "reason": f"cmdcode {wid} remaining invalid"}
        parsed_rolling[wid] = (used, cap, rem, status)

    m_row = by_id["monthly"]
    m_used = _finite_num(m_row.get("used"))
    m_rem = _finite_num(m_row.get("remaining"))
    m_lim = _finite_num(m_row.get("limit"))
    if m_used is None or m_used < 0.0 or m_rem is None or m_lim is None or m_lim <= 0.0 or m_rem > m_lim:
        return {"standing": "not known", "reason": "cmdcode monthly window invalid or non-positive limit"}

    for wid, (used, cap, rem, status) in parsed_rolling.items():
        if status == "rate-limited":
            return {"standing": "ineligible", "reason": f"cmdcode {wid} exceeded", "flag": "exceeded"}
        if used >= cap or (rem is not None and rem <= 0.0):
            return {"standing": "ineligible", "reason": f"cmdcode {wid} exhausted", "flag": "pool_exhausted"}
    if m_rem <= 0.0:
        return {"standing": "ineligible", "reason": "cmdcode monthly credits exhausted", "flag": "pool_exhausted"}

    fracs = {
        "5h": (parsed_rolling["5h"][1] - parsed_rolling["5h"][0]) / parsed_rolling["5h"][1],
        "weekly": (parsed_rolling["weekly"][1] - parsed_rolling["weekly"][0]) / parsed_rolling["weekly"][1],
        "monthly": m_rem / m_lim,
    }
    return {"standing": "eligible", "min_remaining_fraction": min(fracs.values()), "windows": fracs}


def _evaluate_opendesign_reading(reading: Mapping[str, Any]) -> dict[str, Any]:
    pdata = reading.get("provider_data")
    if not isinstance(pdata, Mapping):
        return {"standing": "not known", "reason": "opendesign missing provider_data"}
    if pdata.get("bound_to_opencode_key") is not True:
        return {"standing": "not known", "reason": "no answer bound to OpenCode's key"}

    funding_check = pdata.get("funding_check")
    if funding_check not in ("available", "insufficient"):
        return {"standing": "not known", "reason": f"opendesign fundingCheck is {funding_check!r}"}
    model_covered = pdata.get("model_covered")
    if type(model_covered) is not bool:
        return {"standing": "not known", "reason": "opendesign modelCovered is null or invalid"}
    eligible_flag = pdata.get("eligible")
    if type(eligible_flag) is not bool:
        return {"standing": "not known", "reason": "opendesign codingPlan.eligible missing or invalid"}
    funding = pdata.get("funding")
    if funding not in ("coding_plan", "wallet", "gateway"):
        return {"standing": "not known", "reason": f"opendesign funding unrecognized ({funding!r})"}

    windows = reading.get("windows")
    if not isinstance(windows, list) or not windows:
        return {"standing": "not known", "reason": "opendesign codingPlan.windows empty"}
    validated: list[tuple[str, float, float]] = []
    for idx, row in enumerate(windows):
        if not isinstance(row, Mapping):
            return {"standing": "not known", "reason": "opendesign malformed window"}
        lim = _finite_num(row.get("limit"))
        rem = _finite_num(row.get("remaining"))
        if lim is None or lim <= 0.0 or rem is None or rem > lim:
            return {"standing": "not known", "reason": "opendesign window limit or remaining invalid"}
        validated.append((str(row.get("id") or f"w{idx}"), rem, lim))

    if eligible_flag is not True:
        return {"standing": "ineligible", "reason": "opendesign codingPlan not eligible", "flag": "eligible=false"}
    if model_covered is False:
        return {"standing": "ineligible", "reason": "opendesign model not covered", "flag": "modelCovered=false"}
    if funding != "coding_plan":
        return {"standing": "ineligible", "reason": f"opendesign funding is {funding}", "flag": f"funding={funding}"}
    if funding_check == "insufficient":
        return {"standing": "ineligible", "reason": "opendesign funding insufficient", "flag": "fundingCheck=insufficient"}
    for wid, rem, _lim in validated:
        if rem <= 0.0:
            return {"standing": "ineligible", "reason": f"opendesign {wid} exhausted", "flag": "pool_exhausted"}

    fracs = {wid: rem / lim for wid, rem, lim in validated}
    return {"standing": "eligible", "min_remaining_fraction": min(fracs.values()), "windows": fracs}


def _evaluate_pool_reading(pool: str, reading: Mapping[str, Any]) -> dict[str, Any]:
    """Fail-closed R5 (iii)/(v) standing evaluation for one DeepSeek pool's usage reading."""
    if not isinstance(reading, Mapping):
        return {"standing": "not known", "reason": "malformed_reading"}
    if reading.get("ok") is not True or reading.get("stale") is True or reading.get("status") != "ok":
        detail = str(reading.get("error") or reading.get("status") or "reading_not_ok")
        return {"standing": "not known", "reason": detail}
    if pool == "go":
        return _evaluate_go_reading(reading)
    if pool == "ollama":
        return _evaluate_ollama_reading(reading)
    if pool == "cmdcode":
        return _evaluate_cmdcode_reading(reading)
    if pool == "opendesign":
        return _evaluate_opendesign_reading(reading)
    return {"standing": "not known", "reason": f"no fail-closed meter evaluator for pool {pool!r}"}


def _evaluate_pooled_group(
    group_indices: Sequence[int],
    candidates: Sequence[Mapping[str, Any]],
    *,
    exclusions: Sequence[str],
    closed_pools: frozenset[str],
    neon_allowed: bool,
    concurrent_neon_allowed: bool = True,
    refused_entries: Sequence[Mapping[str, Any]],
    catalog: Mapping[str, Any],
    passed_over: list[dict[str, Any]],
    pool_read_pools: dict[str, dict[str, Any]],
    after_refusal_records: list[dict[str, Any]],
) -> tuple[Mapping[str, Any] | None, dict[str, Any] | None]:
    """Evaluate one R5 pooled group: one uncached read per candidate pool, fail-closed standing, max min-fraction."""
    eligible: list[tuple[Mapping[str, Any], dict[str, Any]]] = []
    for idx in group_indices:
        cand = candidates[idx]
        pool = str(cand.get("pool") or "")
        fail = _evaluate_candidate_rules(
            cand,
            exclusions=exclusions,
            closed_pools=closed_pools,
            neon_allowed=neon_allowed,
            concurrent_neon_allowed=concurrent_neon_allowed,
            refused_entries=refused_entries,
            catalog=catalog,
        )
        if fail is not None:
            passed_over.append(fail)
            if fail.get("session") or fail.get("reason") in ("refused", "after_refusal", "pool_at_limit"):
                rec: dict[str, Any] = {"standing": "refused", "reason": fail["reason"], "detail": fail["detail"]}
                if fail.get("session"):
                    rec["session"] = fail["session"]
                    after_refusal_records.append(
                        {"session": fail["session"], "pool": pool, "reason": fail["reason"], "detail": fail["detail"]}
                    )
                pool_read_pools[pool] = rec
            elif fail.get("reason") == "pool_closed":
                pool_read_pools[pool] = {"standing": "closed", "reason": "pool_closed"}
            continue

        reading, read_err = _read_pool_meter(pool, catalog)
        if read_err is not None or reading is None:
            standing: dict[str, Any] = {"standing": "not known", "reason": read_err or "unreadable"}
        else:
            standing = _evaluate_pool_reading(pool, reading)
        pool_read_pools[pool] = standing
        if standing["standing"] == "eligible":
            eligible.append((cand, standing))
        else:
            reason_code = "not_known" if standing["standing"] == "not known" else str(standing.get("flag") or "pool_ineligible")
            passed_over.append(
                {
                    "rung": cand.get("rung_id"),
                    "agent": cand.get("agent"),
                    "model": cand.get("model"),
                    "pool": pool,
                    "reason": reason_code,
                    "detail": str(standing.get("reason") or reason_code),
                }
            )

    if not eligible:
        return None, None

    winner_cand, winner_standing = max(eligible, key=lambda item: item[1]["min_remaining_fraction"])
    winner_frac = winner_standing["min_remaining_fraction"]
    for other_cand, other_standing in eligible:
        if other_cand is winner_cand:
            continue
        other_frac = other_standing["min_remaining_fraction"]
        why = "tie_ladder_order" if other_frac == winner_frac else "lower_remaining_fraction"
        passed_over.append(
            {
                "rung": other_cand.get("rung_id"),
                "agent": other_cand.get("agent"),
                "model": other_cand.get("model"),
                "pool": other_cand.get("pool"),
                "reason": why,
                "detail": f"min_remaining_fraction={other_frac:.4f} vs {winner_cand.get('pool')}={winner_frac:.4f}",
            }
        )

    pool_read: dict[str, Any] = {
        "pools": dict(pool_read_pools),
        "chosen_pool": winner_cand.get("pool"),
    }
    if after_refusal_records:
        pool_read["after_refusal"] = list(after_refusal_records)
    return winner_cand, pool_read


# @beacon[
#   id=oc-seat-posture@choose_seat,
#   slice_labels=opc-basic,opc-allocator,opc-pool-choice,
#   kind=ast,
#   comment=The one seat chooser on declared facts only (U6-P4, C5, D-2, R1, R4, R5, R10, R14, AOSNVP R3): reads Room.program exclusions or mutually-exclusive freestanding exclusions (expanded via engine.state.sessions), Room.allocator pool closures (programless reads none), and Room.allocator_ladders (explicit ladder= or R14 program-scoped role before global; evaluates explicit --agent directly with ladder=None/rung=None when no ladder maps role; optional prefer_quick=True resolves bare ladder rungs to registered quick-* twins before bare fallback); evaluates R5 consecutive same declared (family, pool_model) same-effort DeepSeek pooled groups (strict models.<id>.pool_model, zero suffix-splitting heuristic) by one uncached oc_usage_api.read_provider per candidate pool failing closed (Open Design bound to OpenCode's key only) and picking largest min-remaining fraction with ladder-order ties; admits OpenRouter cash routes with pool='openrouter' so they reach F3 X1 preflight; passes over excluded, unknown-while-excluded, closed-pool, background-Neon (static RB-3 backend_for; neon_forbidden_for_background takes precedence), concurrent-Neon opt-in (separate concurrent_neon_allowed -> concurrent_neon_worker_requires_opt_in across all candidate and explicit-model paths), and refused rungs, refuses explicit excluded/closed/Neon models without swapping, and never uses bands or posture switches.,
# ]
def choose_seat(
    role: str | None,
    program: str | None,
    agent: str | None,
    model: str | None,
    variant: str | None,
    neon_allowed: bool,
    refused: Sequence[Any] = (),
    *,
    ladder: str | None = None,
    exclusions: Sequence[str] | None = None,
    room: Any = None,
    catalog: Mapping[str, Any] | None = None,
    concurrent_neon_allowed: bool = True,
    prefer_quick: bool = False,
) -> SeatChoice:
    """Choose one launchable seat from declared facts only; refuse by name when unreadable or exhausted."""
    from engine.state import sessions as state_sessions

    if program is not None and exclusions is not None:
        raise SeatChoiceError(
            "invalid_argument: exclusions cannot be combined with program",
            code="invalid_argument",
        )

    eff_catalog = _load_catalog(catalog)
    refused_entries = _normalize_refused(refused)

    owned_room = False
    active_room = room
    try:
        eff_exclusions: list[str] = []
        closed_pools: frozenset[str] = frozenset()

        if program is not None:
            if active_room is None:
                from engine.room import Room

                active_room = Room.open()
                owned_room = True
            prog_ans = active_room.program(program, live=False)
            if not isinstance(prog_ans, Mapping) or prog_ans.get("error") or prog_ans.get("ok") is False:
                code, msg = _room_error_detail(prog_ans, "program_unreadable")
                err_code = "program_not_found" if code == "not_found" else code
                raise SeatChoiceError(f"{err_code}: {msg}", code=err_code)
            prog_data = prog_ans.get("data")
            if not isinstance(prog_data, Mapping):
                raise SeatChoiceError("program_unreadable: missing program data", code="program_unreadable")
            raw_excl = prog_data.get("excluded_families")
            if raw_excl is None:
                raise SeatChoiceError(
                    f"not_recorded: excluded_families is not recorded for {program}",
                    code="not_recorded",
                )
            _, excl_err = state_sessions._expand_exclusions(raw_excl, eff_catalog)
            if excl_err is not None:
                raise SeatChoiceError(
                    f"{excl_err['code']}: {excl_err['reason']}",
                    code=str(excl_err["code"]),
                )
            eff_exclusions = list(raw_excl)

            alloc_ans = active_room.allocator(program)
            if not isinstance(alloc_ans, Mapping):
                raise SeatChoiceError(
                    "allocator_unreadable: malformed Room.allocator response", code="allocator_unreadable"
                )
            if alloc_ans.get("error") or alloc_ans.get("ok") is False:
                code, msg = _room_error_detail(alloc_ans, "allocator_unreadable")
                if code != "not_found":
                    raise SeatChoiceError(f"allocator_unreadable ({code}): {msg}", code=code)
            else:
                alloc_data = alloc_ans.get("data")
                if not isinstance(alloc_data, Mapping):
                    raise SeatChoiceError(
                        "allocator_unreadable: missing policy data", code="allocator_unreadable"
                    )
                raw_closed = alloc_data.get("closed_families")
                if raw_closed is None:
                    closed_pools = frozenset()
                elif isinstance(raw_closed, list):
                    closed_pools = frozenset(str(fam) for fam in raw_closed)
                else:
                    raise SeatChoiceError(
                        "allocator_unreadable: malformed closed_families", code="allocator_unreadable"
                    )
        elif exclusions is not None:
            _, excl_err = state_sessions._expand_exclusions(exclusions, eff_catalog)
            if excl_err is not None:
                raise SeatChoiceError(
                    f"{excl_err['code']}: {excl_err['reason']}",
                    code=str(excl_err["code"]),
                )
            eff_exclusions = list(exclusions)

        # Explicit --model: never swapped; admitted as asked or refused loudly by name.
        if model is not None:
            bare_model, eff_variant = _parse_model_spec(model, variant)
            if not neon_allowed and _is_neon_backend(bare_model):
                raise SeatChoiceError(
                    f"neon_forbidden_for_background: explicit model {bare_model!r} routes to antigravity",
                    code="neon_forbidden_for_background",
                )
            if not concurrent_neon_allowed and _is_neon_backend(bare_model):
                raise SeatChoiceError(
                    f"concurrent_neon_worker_requires_opt_in: explicit model {bare_model!r} routes to antigravity; "
                    "pass --allow-concurrent-neon or use --route scouted",
                    code="concurrent_neon_worker_requires_opt_in",
                )
            admit = state_sessions.x11_admit_request(eff_exclusions, requested_model=bare_model, catalog=eff_catalog)
            if not admit["proved"]:
                raise SeatChoiceError(
                    f"{admit['code']}: {admit['reason']}",
                    code=str(admit["code"]),
                )
            pool = _model_pool(bare_model, eff_catalog)
            if pool is not None and pool in closed_pools:
                raise SeatChoiceError(
                    f"pool_closed: explicit model {bare_model!r} belongs to closed pool {pool!r}",
                    code="pool_closed",
                )
            return SeatChoice(
                agent=agent,
                model=bare_model,
                variant=eff_variant,
                pool=pool,
                pool_read=None,
                passed_over=(),
                ladder=None,
                rung=None,
            )

        requested_ref: str | None = None
        if agent is not None:
            requested_ref = model_of_agent(agent) or seat_model(agent)

        # Ladder walk: read all ladders once in a snapshot, explicit ladder= or R14 program-scoped before global.
        if active_room is None:
            from engine.room import Room

            active_room = Room.open()
            owned_room = True
        ladders_ans = _read_ladders_answer(room=active_room, resolved=False)
        items = ladders_ans.get("items")
        if not isinstance(items, list):
            raise SeatChoiceError("ladder_unreadable: Room returned no ladders items", code="ladder_unreadable")
        if ladder is not None:
            ladder_row = _select_named_ladder_row(items, ladder=ladder, program=program)
        else:
            try:
                ladder_row = _select_ladder_row(items, role=role, program=program)
            except SeatChoiceError as exc:
                if exc.code != "unmapped_role" or agent is None:
                    raise
                req_bare: str | None = None
                req_var: str | None = variant
                if requested_ref is not None:
                    req_bare, req_var = _parse_model_spec(requested_ref, variant)
                req_cand = {
                    "rung_id": None,
                    "raw_agent": agent,
                    "agent": agent,
                    "model": req_bare,
                    "variant": req_var,
                    "pool": _model_pool(req_bare, eff_catalog),
                }
                fail = _evaluate_candidate_rules(
                    req_cand,
                    exclusions=eff_exclusions,
                    closed_pools=closed_pools,
                    neon_allowed=neon_allowed,
                    concurrent_neon_allowed=concurrent_neon_allowed,
                    refused_entries=refused_entries,
                    catalog=eff_catalog,
                )
                if fail is None:
                    return SeatChoice(
                        agent=req_cand["agent"],
                        model=req_cand["model"],
                        variant=req_cand["variant"],
                        pool=req_cand["pool"],
                        pool_read=None,
                        passed_over=(),
                        ladder=None,
                        rung=None,
                    )
                reason = str(fail.get("reason") or "not_proved")
                err_code = "not_proved" if reason in ("excluded_family", "unknown_catalog_model") else reason
                raise SeatChoiceError(
                    f"{err_code}: {fail.get('detail') or reason}",
                    code=err_code,
                    passed_over=(fail,),
                ) from None
        chosen_ladder_id = str(ladder_row["ladder_id"])

        raw_rungs = [
            r for r in (ladder_row.get("rungs") or ())
            if isinstance(r, Mapping) and r.get("tier") in TIERS and not r.get("banned")
        ]
        raw_rungs.sort(key=lambda r: (TIERS.index(str(r["tier"])), int(r.get("ordinal", 0))))
        candidates = [
            _resolve_rung_candidate(r, catalog=eff_catalog, explicit_variant=variant, prefer_quick=prefer_quick)
            for r in raw_rungs
        ]

        passed_over: list[dict[str, Any]] = []
        pool_read_pools: dict[str, dict[str, Any]] = {}
        after_refusal_records: list[dict[str, Any]] = []
        groups = _group_candidates(candidates, catalog=eff_catalog)
        index_to_group: dict[int, int] = {
            cand_idx: group_idx for group_idx, group in enumerate(groups) for cand_idx in group
        }
        visited_groups: set[int] = set()

        def _build_pool_read(chosen_pool: str | None) -> dict[str, Any] | None:
            if not pool_read_pools and not after_refusal_records:
                return None
            out: dict[str, Any] = {"pools": dict(pool_read_pools), "chosen_pool": chosen_pool}
            if after_refusal_records:
                out["after_refusal"] = list(after_refusal_records)
            return out

        def _run_group(group_idx: int) -> SeatChoice | None:
            visited_groups.add(group_idx)
            group = groups[group_idx]
            if len(group) >= 2:
                winner, pool_read = _evaluate_pooled_group(
                    group,
                    candidates,
                    exclusions=eff_exclusions,
                    closed_pools=closed_pools,
                    neon_allowed=neon_allowed,
                    concurrent_neon_allowed=concurrent_neon_allowed,
                    refused_entries=refused_entries,
                    catalog=eff_catalog,
                    passed_over=passed_over,
                    pool_read_pools=pool_read_pools,
                    after_refusal_records=after_refusal_records,
                )
                if winner is not None:
                    return SeatChoice(
                        agent=winner["agent"],
                        model=winner["model"],
                        variant=winner["variant"],
                        pool=winner["pool"],
                        pool_read=pool_read,
                        passed_over=tuple(passed_over),
                        ladder=chosen_ladder_id,
                        rung=winner["rung_id"],
                    )
                return None

            cand = candidates[group[0]]
            fail = _evaluate_candidate_rules(
                cand,
                exclusions=eff_exclusions,
                closed_pools=closed_pools,
                neon_allowed=neon_allowed,
                concurrent_neon_allowed=concurrent_neon_allowed,
                refused_entries=refused_entries,
                catalog=eff_catalog,
            )
            if fail is None:
                return SeatChoice(
                    agent=cand["agent"],
                    model=cand["model"],
                    variant=cand["variant"],
                    pool=cand["pool"],
                    pool_read=_build_pool_read(None),
                    passed_over=tuple(passed_over),
                    ladder=chosen_ladder_id,
                    rung=cand["rung_id"],
                )
            passed_over.append(fail)
            if fail.get("session") and cand.get("pool"):
                pool_key = str(cand["pool"])
                pool_read_pools[pool_key] = {
                    "standing": "refused",
                    "reason": fail["reason"],
                    "detail": fail["detail"],
                    "session": fail["session"],
                }
                after_refusal_records.append(
                    {
                        "session": fail["session"],
                        "pool": pool_key,
                        "reason": fail["reason"],
                        "detail": fail["detail"],
                    }
                )
            return None

        # Requested --agent: if it matches a ladder rung, evaluate its rung (or its whole R5 pooled group) first;
        # otherwise test the explicit agent directly and fall through to the ladder walk if disallowed.
        if agent is not None:
            matched_idx = next(
                (
                    idx
                    for idx, cand in enumerate(candidates)
                    if agent in (cand["agent"], cand["raw_agent"]) or f"quick-{agent}" == cand["agent"]
                ),
                None,
            )
            if matched_idx is not None:
                picked = _run_group(index_to_group[matched_idx])
                if picked is not None:
                    return picked
            else:
                req_bare: str | None = None
                req_var: str | None = variant
                if requested_ref is not None:
                    req_bare, req_var = _parse_model_spec(requested_ref, variant)
                req_cand = {
                    "rung_id": None,
                    "raw_agent": agent,
                    "agent": agent,
                    "model": req_bare,
                    "variant": req_var,
                    "pool": _model_pool(req_bare, eff_catalog),
                }
                fail = _evaluate_candidate_rules(
                    req_cand,
                    exclusions=eff_exclusions,
                    closed_pools=closed_pools,
                    neon_allowed=neon_allowed,
                    concurrent_neon_allowed=concurrent_neon_allowed,
                    refused_entries=refused_entries,
                    catalog=eff_catalog,
                )
                if fail is None:
                    return SeatChoice(
                        agent=req_cand["agent"],
                        model=req_cand["model"],
                        variant=req_cand["variant"],
                        pool=req_cand["pool"],
                        pool_read=None,
                        passed_over=tuple(passed_over),
                        ladder=None,
                        rung=None,
                    )
                passed_over.append(fail)

        for group_idx in range(len(groups)):
            if group_idx in visited_groups:
                continue
            picked = _run_group(group_idx)
            if picked is not None:
                return picked

        summary = "; ".join(
            f"{entry.get('rung') or entry.get('agent')} ({entry.get('reason')}: {entry.get('detail')})"
            for entry in passed_over
        ) or "no rungs declared"
        raise SeatChoiceError(
            f"ladder_exhausted ({chosen_ladder_id}): {summary}",
            code="ladder_exhausted",
            passed_over=passed_over,
        )
    finally:
        if owned_room and active_room is not None:
            active_room.store.close()


# @beacon[
#   id=oc-seat-posture@standing_seat,
#   slice_labels=opc-allocator,opc-allocator-agent,
#   kind=ast,
#   comment=Choose a standing role's launchable seat directly through choose_seat with zero band ranking, zero default fallback, zero posture switch, and zero swallowed errors.,
# ]
def standing_seat(
    role: str,
    *,
    program: str | None = None,
    neon_allowed: bool = False,
    refused: Sequence[Any] = (),
    room: Any = None,
    catalog: Mapping[str, Any] | None = None,
) -> StandingSeat:
    """Choose a standing role's seat directly through the declared ladder walk (no bands, no default)."""
    choice = choose_seat(
        role,
        program,
        None,
        None,
        None,
        neon_allowed,
        refused=refused,
        room=room,
        catalog=catalog,
    )
    skipped = ", ".join(
        f"{item.get('agent') or item.get('rung')} ({item.get('reason')})" for item in choice.passed_over
    )
    detail = f"{choice.ladder} {choice.rung} · pool {choice.pool or 'none'} · skipped: {skipped or 'none'}"
    return StandingSeat(choice.agent or choice.model, detail)


# @beacon[
#   id=oc-seat-posture@step_down,
#   slice_labels=opc-allocator,opc-provider-billing,
#   kind=ast,
#   comment=Walk a named ladder's declared rungs in order skipping closed pools and Neon when forbid_neon is set (static RB-3 backend_for), with zero band ranking, zero retired tier branch, and zero error swallows.,
# ]
def step_down(
    agent: str,
    closed: Sequence[str] | frozenset[str] | set[str],
    ladders: Mapping[str, Any],
    families: Mapping[str, str] | None = None,
    *,
    model: str | None = None,
    ladder_name: str = HELPERS,
    forbid_neon: bool = False,
) -> Rung | None:
    """Walk one named ladder's declared rungs in order (no bands, no swallow)."""
    eff_families = call_families() if families is None else families

    def quick(seat: str) -> str:
        return seat if seat.startswith("quick-") else f"quick-{seat}"

    seats = helper_rungs(ladders, ladder_name=ladder_name)
    checked: list[tuple[str, str | None, str | None]] = []
    for seat in seats:
        qname = quick(seat)
        found = model_of_agent(qname) if re.fullmatch(r"quick-[A-Za-z0-9-]+", qname) else None
        checked.append((seat, found, family_of(found, eff_families)))

    own = family_of(model or model_of_agent(agent), eff_families)
    program_closed = set(closed)
    at = next((i for i, s in enumerate(seats) if agent in (s, quick(s))), None)
    if at is None and own:
        at = next((i for i, (_, _, fam) in enumerate(checked) if fam == own), None)

    passed: list[str] = []
    ordered = checked[at + 1 :] + checked[:at] if at is not None else checked
    for seat, found, fam in ordered:
        qname = quick(seat)
        if not found:
            passed.append(f"{seat} (no declared agent)")
            continue
        bare, _ = _parse_model_spec(found)
        if forbid_neon and _is_neon_backend(bare, qname):
            passed.append(f"{seat} (neon_forbidden_for_background)")
            continue
        if not fam:
            passed.append(f"{seat} (pool unknown)")
            continue
        if fam in program_closed:
            passed.append(f"{seat} ({fam} closed)")
            continue
        return Rung(qname, seat, fam, tuple(passed))
    return None
