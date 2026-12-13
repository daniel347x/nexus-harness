"""One shared, stdlib-only loader for ``config/actors.toml`` (H18): the closed actor vocabulary and the additive
``[owed_actors]`` tables the Owed stores classify their owners with.

The mailbox (``engine.msg.vocab``) and the program cards (``engine.prog.cards``) read the same file, so its six
sections are validated in one place instead of being re-parsed per consumer. The module imports stdlib only — no
``engine.*`` module and no third-party package — so ``python3 -I`` can import it bare.

What a caller learns:

- ``load_actors_vocab(path=None)``: the parsed, validated vocabulary as one dict, cached against the file's
  ``(resolved path, mtime_ns, size)``. A missing file, a parse error, a wrong type or any violated invariant raises
  ``InvalidActorsConfig`` (a ``ValueError``), never a partial answer.
- The module-level constants (``AUTHORITIES_ORDER``, ``ACTORS``, ``OWED_ACTORS``, ``OWED_ACTOR_DISPLAY``, …) are that
  one reading at import time, immutable.
- ``normalize_owed_owners`` is the Owed stores' one owner grammar: a non-empty iterable of owed actor names, stripped
  and lowercased, deduplicated into an alphabetical tuple so joint ownership (``("conductor", "manager")``) is
  stored and compared deterministically.
- ``format_owed_prefix`` is the pure one-way presenter for those owners: authority order first, then alphabetical,
  joined by ``" + "`` (``("conductor", "manager")`` → ``"Manager + Conductor"``).
"""
from __future__ import annotations

from pathlib import Path
import tomllib
from typing import Any, Iterable, Sequence

ACTORS_FILE = Path(__file__).resolve().parent.parent / "config" / "actors.toml"

_TABLES = ("authorities", "actors", "sender_classes", "author_kinds", "policy_kinds", "owed_actors")
_CACHE: dict[tuple[str, int, int], dict[str, Any]] = {}


class InvalidActorsConfig(ValueError):
    """``config/actors.toml`` is missing, unparseable, or violates its closed vocabulary or one of its invariants."""


def _values(payload: dict[str, Any], table: str, source: Path) -> tuple[str, ...]:
    """One ``[table] values = [...]`` list of non-empty strings."""
    section = payload.get(table)
    if not isinstance(section, dict):
        raise InvalidActorsConfig(f"{source}: missing the [{table}] table")
    values = section.get("values")
    if not isinstance(values, list) or not values:
        raise InvalidActorsConfig(f"{source}: [{table}] values must be a non-empty list of strings")
    if not all(isinstance(value, str) and value.strip() for value in values):
        raise InvalidActorsConfig(f"{source}: [{table}] values must be non-empty strings")
    return tuple(value.strip() for value in values)


def _parse(source: Path) -> dict[str, Any]:
    """Read and validate the whole file; every failure is ``InvalidActorsConfig``."""
    try:
        with source.open("rb") as handle:
            payload = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as error:
        raise InvalidActorsConfig(f"{source}: unreadable actors vocabulary ({error})") from None
    if not isinstance(payload, dict):
        raise InvalidActorsConfig(f"{source}: the actors vocabulary is a TOML table")
    missing = [table for table in _TABLES if not isinstance(payload.get(table), dict)]
    if missing:
        raise InvalidActorsConfig(f"{source}: missing [{'], ['.join(missing)}]")

    authorities = payload["authorities"]
    order = authorities.get("order")
    if not isinstance(order, list) or not order or not all(isinstance(item, str) and item.strip() for item in order):
        raise InvalidActorsConfig(f"{source}: [authorities] order must be a list of strings")
    authorities_order = tuple(item.strip() for item in order)

    actors = frozenset(_values(payload, "actors", source))
    sender_classes = frozenset(_values(payload, "sender_classes", source))
    author_kinds = frozenset(_values(payload, "author_kinds", source))
    policy_kinds = frozenset(_values(payload, "policy_kinds", source))
    owed_actors = frozenset(_values(payload, "owed_actors", source))

    owed_section = payload["owed_actors"]
    human_attention_actor = owed_section.get("human_attention_actor")
    if not isinstance(human_attention_actor, str) or not human_attention_actor.strip():
        raise InvalidActorsConfig(f"{source}: [owed_actors] human_attention_actor must be one actor name")
    human_attention_actor = human_attention_actor.strip()
    outside = sorted(owed_actors - actors)
    if outside:
        raise InvalidActorsConfig(f"{source}: [owed_actors] values {outside} are not in [actors] values")
    if human_attention_actor not in owed_actors:
        raise InvalidActorsConfig(
            f"{source}: [owed_actors] human_attention_actor {human_attention_actor!r} is not one of its values")

    display_raw = owed_section.get("display")
    if not isinstance(display_raw, dict):
        raise InvalidActorsConfig(f"{source}: [owed_actors.display] must be a table of actor = label")
    display: dict[str, str] = {}
    for actor in sorted(owed_actors):
        label = display_raw.get(actor)
        if not isinstance(label, str) or not label.strip():
            raise InvalidActorsConfig(f"{source}: [owed_actors.display] needs a non-empty label for {actor!r}")
        display[actor] = label.strip()
    unlisted = sorted(set(display_raw) - owed_actors)
    if unlisted:
        raise InvalidActorsConfig(f"{source}: [owed_actors.display] labels {unlisted} are not [owed_actors] values")

    return {
        "authorities_order": authorities_order,
        "authorities": frozenset(authorities_order),
        "actors": actors,
        "sender_classes": sender_classes,
        "author_kinds": author_kinds,
        "policy_kinds": policy_kinds,
        "owed_actors": owed_actors,
        "human_attention_actor": human_attention_actor,
        "owed_actor_display": display,
    }


# @beacon[
#   id=actors-vocab@load,
#   slice_labels=opc-cards-reports,opc-engine,opc-basic,
#   kind=ast,
#   comment=Shared stdlib loader for config/actors.toml including additive [owed_actors] (bare python3 -I safe, zero engine imports).,
# ]
def load_actors_vocab(*, path: Path | str | None = None) -> dict[str, Any]:
    """The validated vocabulary of ``config/actors.toml`` (or ``path``), cached against its stat stamp.

    The answer carries ``authorities_order`` (tuple), ``authorities``/``actors``/``sender_classes``/``author_kinds``/
    ``policy_kinds``/``owed_actors`` (frozensets), ``human_attention_actor`` (str) and ``owed_actor_display``
    (dict[str, str]). A missing file, a parse error or a violated invariant raises ``InvalidActorsConfig``.
    """
    source = Path(path) if path is not None else ACTORS_FILE
    try:
        info = source.stat()
    except OSError as error:
        raise InvalidActorsConfig(f"{source}: no actors vocabulary ({error})") from None
    key = (str(source.resolve()), info.st_mtime_ns, info.st_size)
    cached = _CACHE.get(key)
    if cached is None:
        cached = _parse(source)
        _CACHE.clear()
        _CACHE[key] = cached
    return cached


_VOCABULARY = load_actors_vocab()

AUTHORITIES_ORDER: tuple[str, ...] = tuple(_VOCABULARY["authorities_order"])
AUTHORITIES: frozenset[str] = frozenset(_VOCABULARY["authorities"])
ACTORS: frozenset[str] = frozenset(_VOCABULARY["actors"])
SENDER_CLASSES: frozenset[str] = frozenset(_VOCABULARY["sender_classes"])
AUTHOR_KINDS: frozenset[str] = frozenset(_VOCABULARY["author_kinds"])
POLICY_KINDS: frozenset[str] = frozenset(_VOCABULARY["policy_kinds"])
OWED_ACTORS: frozenset[str] = frozenset(_VOCABULARY["owed_actors"])
HUMAN_ATTENTION_ACTOR: str = str(_VOCABULARY["human_attention_actor"])
OWED_ACTOR_DISPLAY: dict[str, str] = dict(_VOCABULARY["owed_actor_display"])


def normalize_owed_owners(owners: Iterable[str], *, path: Path | str | None = None) -> tuple[str, ...]:
    """One Owed item's owners as the stored, deterministic tuple.

    ``owners`` is a non-empty iterable of owed actor names; a bare string (which would be read as characters) and an
    empty iterable are refused. Every name is stripped and lowercased, checked against ``[owed_actors]`` and
    deduplicated into an alphabetically sorted tuple, so ``["manager", "conductor", "manager"]`` is
    ``("conductor", "manager")``. An unknown actor raises ``InvalidActorsConfig``.
    """
    if isinstance(owners, (str, bytes)):
        raise ValueError("owed owners must be an iterable of actor names, not one string")
    try:
        items = list(owners)
    except TypeError:
        raise ValueError(f"owed owners must be an iterable of actor names, not {owners!r}") from None
    if not items:
        raise ValueError("an Owed item needs at least one owner")
    vocabulary = load_actors_vocab(path=path)
    owed_actors: frozenset[str] = frozenset(vocabulary["owed_actors"])
    normalized: set[str] = set()
    for item in items:
        if not isinstance(item, str):
            raise InvalidActorsConfig(f"an Owed owner is an actor name, not {item!r}")
        actor = item.strip().lower()
        if not actor:
            raise ValueError("an Owed owner is a non-empty actor name")
        if actor not in owed_actors:
            raise InvalidActorsConfig(
                f"{actor!r} is not an Owed actor (one of {', '.join(sorted(owed_actors))})")
        normalized.add(actor)
    return tuple(sorted(normalized))


def format_owed_prefix(owners: Sequence[str], *, path: Path | str | None = None) -> str:
    """The one-way display prefix for Owed owners: authority order first, then alphabetical, joined by ``" + "``.

    ``("dan",)`` is ``"Dan"`` and ``("conductor", "manager")`` is ``"Manager + Conductor"`` (manager precedes
    conductor in ``[authorities] order``). The same validation as ``normalize_owed_owners`` applies.
    """
    vocabulary = load_actors_vocab(path=path)
    normalized = normalize_owed_owners(owners, path=path)
    position = {actor: index for index, actor in enumerate(vocabulary["authorities_order"])}
    ordered = sorted(normalized, key=lambda actor: (position.get(actor, len(position)), actor))
    display: dict[str, str] = vocabulary["owed_actor_display"]
    return " + ".join(display[actor] for actor in ordered)
