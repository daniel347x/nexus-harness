"""The optional typed startup-facts appendix for a hand-over launch (U1 P4, [ap:GPD1Z1] §6.10).

The hand-over command gives this module one small JSON file of the facts only the finishing Conductor knows;
`attach_handoff_facts` appends one canonically formatted `Handoff facts` block to that same first message, after
the fixed ignition sentence and before the engine's digest block. With no file the ignition's bytes come back
unchanged, so a launch that asks for no facts behaves exactly as before. The block carries factual pointers and
the state's own quoted next-step text: it is not a new instruction, not a reading set and not a substitute for
INIT or quick admission. The state it names is read live; these values are a record of the hand-over, never a
claim that the saved version is current.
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
    next_step: str
    unresolved: tuple[UnresolvedRow, ...] = ()
    active_scopes: tuple[object, ...] = ()
    return_observations: ReturnObservations | None = None
    unreviewed_arrivals: tuple[str, ...] = ()


# @beacon[
#   id=conductor-handoff-facts@parse,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Parse the optional typed JSON appendix without changing launch admission; preserve recorded UUID or AP state handles scope descriptors and nullable unresolved ids rather than inventing live facts.,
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
    _keys(data, {"schema_version", "program", "state", "predecessor", "successor_number", "next_step"},
          {"unresolved", "active_scopes", "return_observations", "unreviewed_arrivals"}, "the hand-over facts")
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
        next_step=_text(data["next_step"], "next_step"),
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
#   comment=The one canonical Handoff facts block carries recorded state and successor pointers quoted next step scope descriptors nullable unresolved facts return-observation path and unreviewed arrivals with the live-state qualification; nothing here is a new instruction or reading set.,
# ]
def render_handoff_facts(facts: HandoffFacts) -> str:
    """The block exactly as one message carries it: heading, the required qualification, then the facts in order."""
    state = facts.state
    lines = [HEADING,
             QUALIFICATION,
             f"program: {facts.program}",
             f"state: {state.handle} · version {state.version} · "
             + (f"updated {state.updated}" if state.updated else "updated not recorded"),
             f"predecessor: -{facts.predecessor.number:03d} · {facts.predecessor.session_id}",
             f"successor: -{facts.successor_number:03d}",
             f"next step: {json.dumps(facts.next_step, ensure_ascii=False)}",
              "active scopes: " + (" · ".join(scope if isinstance(scope, str) else json.dumps(
                  scope, ensure_ascii=False, sort_keys=True) for scope in facts.active_scopes) if facts.active_scopes else "none"),
             _rows("unresolved rows", [_row_line(row) for row in facts.unresolved]),
             "return observations: " + ("none" if facts.return_observations is None else
                                        f"{facts.return_observations.path} · carried: "
                                        + (", ".join(facts.return_observations.carried_ids) or "none")),
             _rows("unreviewed arrivals", [json.dumps(item, ensure_ascii=False)
                                           for item in facts.unreviewed_arrivals])]
    return "\n".join(lines)


def _row_line(row: UnresolvedRow) -> str:
    extras = "".join(f" · {key}={json.dumps(value, ensure_ascii=False, sort_keys=True)}"
                     for key, value in row.other)
    return f"{row.socket or 'not recorded'} · {row.session_id or 'not recorded'} · {row.status or 'not recorded'}{extras}"


def _rows(label: str, rows: list[str]) -> str:
    if not rows:
        return f"{label}: none"
    return f"{label}:\n" + "\n".join(f"  - {row}" for row in rows)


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
