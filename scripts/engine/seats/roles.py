"""Seats' declarations (spec [ap:D0GOY0] §11.1–§11.3): every standing role is one entry in
``config/standing_roles.toml``, data changed by a reviewed commit, and a new standing seat is one more entry.

A role is one of three kinds:
- **held** (``title`` …): appointed by ``hand_over``, numbered by it (``Inbox-037``), started from its ``ladder`` key
  (``oc_seat_posture.standing_seat``) on its ``row`` with its context ``target``, its pages created in its ``dock`` from
  its launch ``template``; ``grace`` is a new holder's first-wake window. The template pages arrive with S-A, so a
  declared but empty ``template`` loads until then.
- **adopted** (``adopt``): the holder is read, not appointed (``primary``: the newest Manager-Session Dock).
- **elected** (``elect``): the holder is chosen each pass (``watch``: the newest open ``#mgr-watch`` page, else the inbox).

Any role may carry ``duties`` of the closed kinds in ``duties.py``. An ``[address.‹name›]`` entry is a derived address
(``manager``: the inbox while it covers, else the primary), resolved by Seats at delivery time.

Everything is checked at load, loudly: an unknown key, kind, rule or row refuses to load (``DeclarationError``).
"""
from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import tomllib
from typing import Mapping

from . import duties

ROLES_PATH = Path(__file__).resolve().parents[3] / "config" / "standing_roles.toml"
ROLES_ENV = "OC_STANDING_ROLES"   # another declarations file (tests and the third-seat proof)

HELD_KEYS = ("title", "dock", "template", "ladder", "row", "target", "grace")
HELD_OPTIONAL = ("agent",)   # the seat a prepared handover starts when the ladder cannot be read
ADOPT_RULES = ("manager-sessions",)                  # read by oc_managers.read_pages and read_conversations (§11.3)
ELECT_RULES = ("mgr-watch",)                         # oc_managers.current_watch's rule, else the inbox (§11.3)
ELECT_FALLBACK = {"mgr-watch": "inbox"}              # while no page holds an elected role, its holder is this role's
ADDRESS_RULES = {"inbox-if-covering-else-primary": ("inbox", "primary")}   # rule → the roles it reads

_ROLE_NAME = re.compile(r"^[a-z][a-z0-9_]*$")
_DUTY_NAME = re.compile(r"^[a-z][a-z0-9-]*$")
_TITLE = re.compile(r"^[A-Z][A-Za-z]*$")
_HANDLE = re.compile(r"^(?:[0-9a-f]{8}|\[ap:[A-Z0-9]+\])$")
_DURATION = re.compile(r"^(\d+(?:\.\d+)?)([smh])$")


class DeclarationError(ValueError):
    """The declarations file says something the loader does not accept; nothing is loaded."""


class UnknownRole(KeyError):
    """A role no declaration names."""

    def __str__(self) -> str:
        return str(self.args[0]) if self.args else "unknown role"


@dataclass(frozen=True)
class Duty:
    name: str
    kind: str
    every: float | None = None   # seconds
    after: float | None = None   # seconds
    text: str | None = None
    gates_coverage: bool = True  # a nudge duty's backlog gates the role's coverage reading unless declared false


@dataclass(frozen=True)
class Role:
    name: str
    how: str                      # "held" · "adopted" · "elected"
    title: str | None = None
    dock: str | None = None
    template: str | None = None
    ladder: str | None = None
    row: str | None = None
    target: float | None = None
    grace: float | None = None    # seconds
    adopt: str | None = None
    elect: str | None = None
    duties: tuple[Duty, ...] = ()
    agent: str | None = None      # the fallback seat when the ladder cannot be read (held roles; optional)


@dataclass(frozen=True)
class Address:
    name: str
    rule: str


@dataclass(frozen=True)
class Roles:
    """The loaded declarations: ``role(name)`` and ``address(name)`` refuse a name nobody declared."""
    roles: Mapping[str, Role]
    addresses: Mapping[str, Address] = field(default_factory=dict)
    path: Path | None = None

    def role(self, name: str) -> Role:
        try:
            return self.roles[name]
        except KeyError:
            hint = " (an address, resolved at delivery)" if name in self.addresses else ""
            raise UnknownRole(f"no standing role {name!r}{hint}; declared: {', '.join(sorted(self.roles))}") from None

    def address(self, name: str) -> Address:
        try:
            return self.addresses[name]
        except KeyError:
            raise UnknownRole(f"no address {name!r}; declared: {', '.join(sorted(self.addresses))}") from None


# @beacon[
#   id=engine-seats@load,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=Loads config/standing_roles.toml (or OC_STANDING_ROLES, or a given path) into Roles: held roles (title dock template ladder row target grace), adopted (primary) and elected (watch) roles, their duties of the closed kinds (wake · nudge · batch) and derived addresses (manager). Any unknown key, kind, rule or row code refuses to load; an empty template is accepted until S-A makes the launch template pages.,
# ]
def load(path: str | os.PathLike | None = None) -> Roles:
    """The declarations at ``path`` (default ``$OC_STANDING_ROLES``, else ``config/standing_roles.toml``)."""
    where = Path(path or os.environ.get(ROLES_ENV) or ROLES_PATH)
    try:
        data = tomllib.loads(where.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise DeclarationError(f"{where}: {error}") from None
    return parse(data, where)


def parse(data: Mapping, where: Path | None = None) -> Roles:
    """Declarations from already-read TOML data (``load``'s checks, for any source)."""
    origin = str(where or "declarations")
    _keys(data, ("role", "address"), origin)
    roles = {name: _role(name, body, f"{origin} [role.{name}]")
             for name, body in _tables(data.get("role", {}), f"{origin} [role]").items()}
    addresses = {}
    for name, body in _tables(data.get("address", {}), f"{origin} [address]").items():
        where_ = f"{origin} [address.{name}]"
        if not _ROLE_NAME.match(name) or name in roles:
            raise DeclarationError(f"{where_}: an address name is lower-case and not also a role's")
        _keys(body, ("rule",), where_, required=("rule",))
        rule = body["rule"]
        if rule not in ADDRESS_RULES:
            raise DeclarationError(f"{where_}: unknown rule {rule!r} (known: {', '.join(ADDRESS_RULES)})")
        missing = [r for r in ADDRESS_RULES[rule] if r not in roles]
        if missing:
            raise DeclarationError(f"{where_}: rule {rule!r} reads the {', '.join(missing)} role(s), not declared")
        addresses[name] = Address(name, rule)
    for name, role in roles.items():
        fallback = ELECT_FALLBACK.get(role.elect or "")
        if fallback is not None and fallback not in roles:
            raise DeclarationError(f"{origin} [role.{name}]: elect {role.elect!r} falls back to the {fallback} role, "
                                   "not declared")
    return Roles(roles, addresses, where)


def _role(name: str, body: Mapping, where: str) -> Role:
    if not _ROLE_NAME.match(name):
        raise DeclarationError(f"{where}: a role name is lower-case letters, digits and underscores")
    kinds = [k for k in ("title", "adopt", "elect") if k in body]
    if len(kinds) != 1:
        raise DeclarationError(f"{where}: a role is held (title …), adopted (adopt) or elected (elect): exactly one")
    found = _duties(body.get("duties", []), where)
    if kinds == ["adopt"] or kinds == ["elect"]:
        key = kinds[0]
        _keys(body, (key, "duties"), where, required=(key,))
        rules = ADOPT_RULES if key == "adopt" else ELECT_RULES
        if body[key] not in rules:
            raise DeclarationError(f"{where}: unknown {key} rule {body[key]!r} (known: {', '.join(rules)})")
        return Role(name, "adopted" if key == "adopt" else "elected", duties=found, **{key: body[key]})
    _keys(body, HELD_KEYS + HELD_OPTIONAL + ("duties",), where, required=HELD_KEYS)
    title, dock, template, ladder, row = (body[k] for k in ("title", "dock", "template", "ladder", "row"))
    agent = body.get("agent")
    if agent is not None and (not isinstance(agent, str) or not re.fullmatch(r"quick-[a-z0-9.-]+", agent)):
        raise DeclarationError(f"{where}: agent is a quick agent's name (quick-…), the ladder's fallback")
    if not isinstance(title, str) or not _TITLE.match(title):
        raise DeclarationError(f"{where}: title is a capitalised word (its tenures are {title!r}-NNN)")
    if not isinstance(dock, str) or not _HANDLE.match(dock):
        raise DeclarationError(f"{where}: dock is a handle (8-hex or [ap:…]), not {dock!r}")
    if not isinstance(template, str) or (template and not _HANDLE.match(template)):
        raise DeclarationError(f"{where}: template is a page handle ([ap:…]), or empty until S-A makes it")
    if not isinstance(ladder, str) or not ladder.strip():
        raise DeclarationError(f"{where}: ladder names the role's rung list (oc_seat_posture.standing_seat's key)")
    import oc_stamp
    if row not in oc_stamp.ROWS:
        raise DeclarationError(f"{where}: row {row!r} is not a row code in oc_stamp.ROWS")
    target = body["target"]
    if isinstance(target, bool) or not isinstance(target, (int, float)) or not 0 < target <= 1:
        raise DeclarationError(f"{where}: target is a fraction of the context window, above 0 and at most 1")
    return Role(name, "held", title=title, dock=dock, template=template, ladder=ladder, row=row, target=float(target),
                grace=_seconds(body["grace"], f"{where} grace"), duties=found, agent=agent)


def _duties(items, where: str) -> tuple[Duty, ...]:
    if not isinstance(items, list):
        raise DeclarationError(f"{where}: duties is a list of tables")
    found: list[Duty] = []
    for item in items:
        if not isinstance(item, dict):
            raise DeclarationError(f"{where}: each duty is a table {{ name = …, kind = … }}")
        name, kind = item.get("name"), item.get("kind")
        at = f"{where} duty {name!r}"
        if not isinstance(name, str) or not _DUTY_NAME.match(name) or any(d.name == name for d in found):
            raise DeclarationError(f"{at}: a duty has a lower-case name, unique within its role")
        if kind not in duties.KINDS:
            raise DeclarationError(f"{at}: unknown duty kind {kind!r} (the closed list: {', '.join(duties.KINDS)})")
        own = duties.KEYS[kind]
        opt = duties.OPTIONAL.get(kind, ())
        _keys(item, ("name", "kind") + own + opt, at, required=("name", "kind") + own)
        values = {k: (_seconds(item[k], f"{at} {k}") if k in duties.DURATIONS else item[k]) for k in own}
        if "gates_coverage" in item:
            gc = item["gates_coverage"]
            if type(gc) is not bool:
                raise DeclarationError(f"{at}: gates_coverage must be a bool, not {gc!r}")
            values["gates_coverage"] = gc
        if "text" in values and (not isinstance(values["text"], str) or not values["text"].strip()):
            raise DeclarationError(f"{at}: text is the message the duty delivers")
        found.append(Duty(name, kind, **values))
    return tuple(found)


def _tables(value, where: str) -> dict:
    if not isinstance(value, dict) or any(not isinstance(v, dict) for v in value.values()):
        raise DeclarationError(f"{where}: each entry is a table")
    return value


def _keys(body: Mapping, allowed: tuple, where: str, *, required: tuple = ()) -> None:
    unknown = sorted(set(body) - set(allowed))
    if unknown:
        raise DeclarationError(f"{where}: unknown key(s) {', '.join(unknown)} (allowed: {', '.join(allowed)})")
    missing = [k for k in required if k not in body]
    if missing:
        raise DeclarationError(f"{where}: missing {', '.join(missing)}")


def _seconds(value, where: str) -> float:
    m = _DURATION.match(value) if isinstance(value, str) else None
    if not m or float(m[1]) <= 0:
        raise DeclarationError(f"{where}: a duration such as \"45s\", \"20m\" or \"2h\", not {value!r}")
    return float(m[1]) * {"s": 1, "m": 60, "h": 3600}[m[2]]
