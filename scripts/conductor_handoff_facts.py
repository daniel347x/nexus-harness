"""The optional typed startup-facts appendix for a hand-over launch (U1 P4, [ap:GPD1Z1] §6.10).

The hand-over command gives this module one small JSON file of the facts only the finishing Conductor knows;
`attach_handoff_facts` appends one canonical, pointer-only `Handoff facts` header to that same first message, after
the fixed ignition sentence and before the engine's digest block. With no file the ignition's bytes come back
unchanged, so a launch that asks for no facts behaves exactly as before. The header is a `<= 512` UTF-8 byte
pointer to the live state (`oc.sh room program "<P>" --baton`), carrying no next step, scope, unresolved, carried
or arrival blocks: it is not a new instruction, not a reading set and not a substitute for INIT or quick
admission. The state it names is read live; these values are a record of the hand-over, never a claim that the
saved version is current.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

SCHEMA_VERSION = 1
HEADING = "Handoff facts"
QUALIFICATION = "Read state live; this is not a reading set."
HANDOFF_FACTS_MAX_BYTES = 512

_AP_HANDLE = re.compile(r"^(?:\[ap:[0-9A-Za-z]+\]|[0-9a-fA-F]{8}(?:[0-9a-fA-F-]{0,28}))$")
_WINDOWS_PATH = re.compile(r"^[A-Za-z]:[\\/]")


class HandoffFactsError(ValueError):
    """The facts file is not the typed JSON this launch accepts; the launch stops before any effect."""


@dataclass(frozen=True)
class StateFacts:
    handle: str
    version: int
    updated: str | None


@dataclass(frozen=True)
class PredecessorFacts:
    number: int
    session_id: str


@dataclass(frozen=True)
class UnresolvedRow:
    socket: str | None
    session_id: str | None
    status: str | None
    other: tuple[tuple[str, object], ...] = ()


@dataclass(frozen=True)
class ReturnObservations:
    path: str
    carried_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class HandoffFacts:
    program: str
    state: StateFacts
    predecessor: PredecessorFacts
    successor_number: int
    next_step: str | None = None
    unresolved: tuple[UnresolvedRow, ...] = ()
    active_scopes: tuple[object, ...] = ()
    return_observations: ReturnObservations | None = None
    unreviewed_arrivals: tuple[str, ...] = ()


# @beacon[
#   id=conductor-handoff-facts@parse,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Parse the optional typed JSON appendix without changing launch admission; both the slim pointer payload and legacy schema_version 1 dicts parse, next_step is optional, and recorded UUID or AP state handles, scope descriptors and nullable unresolved ids are preserved rather than invented.,
# ]
def parse_handoff_facts(text: str) -> HandoffFacts:
    """The typed facts in `text`; anything else raises HandoffFactsError naming the malformed field."""
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise HandoffFactsError(f"the hand-over facts file is not JSON: {exc}") from None
    return _facts(raw)


def _facts(raw: object) -> HandoffFacts:
    data = _mapping(raw, "the hand-over facts")
    _keys(data, {"schema_version", "program", "state", "predecessor", "successor_number"},
          {"next_step", "unresolved", "active_scopes", "return_observations", "unreviewed_arrivals"},
          "the hand-over facts")
    if _integer(data["schema_version"], "schema_version", minimum=1) != SCHEMA_VERSION:
        raise HandoffFactsError(f"schema_version must be {SCHEMA_VERSION} (got {data['schema_version']!r})")
    state = _mapping(data["state"], "state")
    _keys(state, {"handle", "version"}, {"updated"}, "state")
    updated = state.get("updated")
    if updated is not None:
        _text(updated, "state.updated")
    predecessor = _mapping(data["predecessor"], "predecessor")
    _keys(predecessor, {"number", "session_id"}, set(), "predecessor")
    observations = data.get("return_observations")
    return HandoffFacts(
        program=_ap(data["program"], "program"),
        state=StateFacts(handle=_ap(state["handle"], "state.handle"),
                         version=_integer(state["version"], "state.version"),
                         updated=updated),
        predecessor=PredecessorFacts(number=_integer(predecessor["number"], "predecessor.number", minimum=1),
                                     session_id=_text(predecessor["session_id"], "predecessor.session_id")),
        successor_number=_integer(data["successor_number"], "successor_number", minimum=1),
        next_step=None if data.get("next_step") is None else _text(data["next_step"], "next_step"),
        unresolved=tuple(_unresolved_row(row, f"unresolved[{index}]")
                         for index, row in enumerate(_list(data.get("unresolved", []), "unresolved"))),
        active_scopes=tuple(_scope(scope, f"active_scopes[{index}]")
                            for index, scope in enumerate(_list(data.get("active_scopes", []), "active_scopes"))),
        return_observations=None if observations is None else _return_observations(observations),
        unreviewed_arrivals=tuple(_text(item, f"unreviewed_arrivals[{index}]")
                                  for index, item in enumerate(_list(data.get("unreviewed_arrivals", []),
                                                                     "unreviewed_arrivals"))),
    )


def _unresolved_row(row: object, where: str) -> UnresolvedRow:
    data = _mapping(row, where)
    _keys(data, {"socket", "session_id", "status"}, None, where)
    other = tuple((key, value) for key, value in data.items() if key not in {"socket", "session_id", "status"})
    return UnresolvedRow(socket=_nullable_text(data["socket"], f"{where}.socket"),
                         session_id=_nullable_text(data["session_id"], f"{where}.session_id"),
                         status=_nullable_text(data["status"], f"{where}.status"),
                         other=other)


def _return_observations(raw: object) -> ReturnObservations:
    data = _mapping(raw, "return_observations")
    _keys(data, {"path"}, {"carried_ids"}, "return_observations")
    path = _text(data["path"], "return_observations.path")
    if not _absolute(path):
        raise HandoffFactsError(f"return_observations.path must be absolute (got '{path}')")
    return ReturnObservations(path=path,
                              carried_ids=tuple(_text(item, f"return_observations.carried_ids[{index}]")
                                                for index, item in enumerate(
                                                    _list(data.get("carried_ids", []),
                                                          "return_observations.carried_ids"))))


def _mapping(raw: object, where: str) -> dict:
    if not isinstance(raw, dict):
        raise HandoffFactsError(f"{where} must be a JSON object")
    return raw


def _list(raw: object, where: str) -> list:
    if not isinstance(raw, list):
        raise HandoffFactsError(f"{where} must be a JSON list")
    return raw


def _keys(data: dict, required: set[str], optional: set[str] | None, where: str) -> None:
    missing = sorted(required - set(data))
    if missing:
        raise HandoffFactsError(f"{where} is missing {', '.join(missing)}")
    if optional is None:
        return  # factual row facts other than the named ones survive
    unknown = sorted(set(data) - required - optional)
    if unknown:
        raise HandoffFactsError(f"{where}: unknown keys {', '.join(unknown)}")


def _integer(raw: object, where: str, *, minimum: int = 0) -> int:
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < minimum:
        raise HandoffFactsError(f"{where} must be an integer of at least {minimum} (got {raw!r})")
    return raw


def _text(raw: object, where: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise HandoffFactsError(f"{where} must be a non-empty string (got {raw!r})")
    return raw


def _nullable_text(raw: object, where: str) -> str | None:
    return None if raw is None else _text(raw, where)


def _scope(raw: object, where: str) -> object:
    """Keep the state's existing string or writer-form scope descriptor factual."""
    if isinstance(raw, dict):
        return raw
    return _text(raw, where)


def _ap(raw: object, where: str) -> str:
    value = _text(raw, where)
    if not _AP_HANDLE.match(value):
        raise HandoffFactsError(f"{where} must be an AP or UUID handle (got '{value}')")
    return value


def _absolute(path: str) -> bool:
    return path.startswith("/") or bool(_WINDOWS_PATH.match(path))


# @beacon[
#   id=conductor-handoff-facts@render,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The pointer-only Handoff facts header (heading, live-state qualification, program, state version, predecessor, successor and the oc.sh room program --baton line) under a hard 512 UTF-8 byte ceiling; it carries no next step, scope, unresolved, carried or unreviewed block, and nothing here is a new instruction or reading set.,
# ]
def render_handoff_facts(facts: HandoffFacts) -> str:
    """The header exactly as one message carries it: heading, the required qualification, then the pointers only."""
    state = facts.state
    updated = f"updated {state.updated}" if state.updated else "updated not recorded"
    session = facts.predecessor.session_id

    def compose(updated_token: str, session_token: str, program: str = facts.program) -> str:
        return "\n".join((
            HEADING,
            QUALIFICATION,
            f"program: {program}",
            f"state: {state.handle} · version {state.version} · {updated_token}",
            f"predecessor: -{facts.predecessor.number:03d} · {session_token}",
            f"successor: -{facts.successor_number:03d}",
            f'baton: oc.sh room program "{program}" --baton',
        ))

    block = compose(updated, session)
    if len(block.encode("utf-8")) <= HANDOFF_FACTS_MAX_BYTES:
        return block
    # Deterministic crop: the fixed lines are bounded by the handle grammar, so `updated` first and then
    # `session_id` absorb the excess on UTF-8 boundaries.
    spare = max(0, HANDOFF_FACTS_MAX_BYTES - len(compose("", "", program="").encode("utf-8")))
    updated = _clip(updated, spare // 2)
    session = _clip(session, max(0, spare - len(updated.encode("utf-8"))))
    block = compose(updated, session)
    if len(block.encode("utf-8")) <= HANDOFF_FACTS_MAX_BYTES:
        return block
    # Last resort, unreachable under the `_ap` grammar: a pathologically long program handle is cropped in both
    # places it appears, and a final clip guarantees the hard ceiling on any input.
    budget = max(0, (HANDOFF_FACTS_MAX_BYTES - len(compose("", "", program="").encode("utf-8"))) // 2)
    block = compose(_clip(updated, 0), _clip(session, 0), program=_clip(facts.program, budget))
    if len(block.encode("utf-8")) <= HANDOFF_FACTS_MAX_BYTES:
        return block
    return _clip(block, HANDOFF_FACTS_MAX_BYTES)


def _clip(text: str, budget: int) -> str:
    """The longest UTF-8 prefix of ``text`` within ``budget`` bytes, marked with an ellipsis when cut."""
    if len(text.encode("utf-8")) <= budget:
        return text
    marker = "…"
    room = max(0, budget - len(marker.encode("utf-8")))
    return text.encode("utf-8")[:room].decode("utf-8", "ignore") + marker


# @beacon[
#   id=conductor-handoff-facts@attach,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=oc_launch's one seam for the hand-over facts: with no file the ignition bytes return unchanged; with one, the file is read as typed JSON and one factual Handoff facts block follows the fixed ignition in the same first message, never a second message and never a new instruction.,
# ]
def attach_handoff_facts(ignition: str, facts_file: str | os.PathLike[str] | None) -> str:
    """`ignition` with the optional typed appendix after it; without a file, exactly `ignition`."""
    if not facts_file:
        return ignition
    path = Path(facts_file)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise HandoffFactsError(f"the hand-over facts file {path} could not be read: {exc}") from None
    return f"{ignition}\n\n{render_handoff_facts(parse_handoff_facts(text))}"
