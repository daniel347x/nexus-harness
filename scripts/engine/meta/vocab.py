"""Meta's vocabulary (spec [ap:VXED27] §25 M2, Meta's choice 2): the one owner of every relationship key a start
writes on a session, and of its two backend spellings.

Every start says once where its new session stands, as a ``Start``: what it is, whose it is (its program, that
program's Conductor, the seat that started it), where its work is (its socket and its line), what it was copied from,
which Manager Session launched it, and the launch stamp its launcher decided (``oc_stamp``'s codebook). This module
writes that in the backend's spelling:

    vocab.opencode(start, **own) -> metadata          OpenCode's one flat dict, with EVERY relationship key in it, None
                                                      where unknown, and every other spelling of a fact cleared. A
                                                      fork's metadata is merged over its base's (oc_pack.fork_session:
                                                      ``{**copied, **given}``), so a key left out would be the base's;
                                                      here none can be, so no start keeps a list of keys to clear.
    vocab.claude(start, **own) -> (labels, record)    The Claude host's: its launch labels, the keys that are known (a
                                                      record's labels are its own, immutable, never inherited from a
                                                      fork's base; 32 slots), and the record fields oc_claude.start
                                                      takes (program, socket, parent, owning_conductor).

``own`` is the session's own settings (agent, model, variant, title, composer, maps …): one spelling on both backends,
written as given on OpenCode (a given None clears what a fork's base had), and when known on Claude.

A reader learns no spelling either: ``metadata_of(record)`` is a Claude host record's relationships in the OpenCode
spelling (Meta's Claude adapter, ``rules.session_of``, reads through it), and ``line_of(session)`` is the line a
session's start stamped, on either backend. ``socket_line(title, note=None)`` reads a socket note's typed
``dispatch.line`` field (never title wording) as a start's default when it is given no ``--line``.

Pure: the standard library, ``oc_stamp`` (the handle form) and Meta's rules. No I/O.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import re

import oc_stamp

# Each fact a Start states → (its OpenCode metadata key, its Claude label key, its Claude record field); None: that
# backend has no such spelling. Two facts are spelled apart: a Conductor's own number is the Claude label `registry_n`,
# beside its program's core as `program_core` (OpenCode keeps both as `conductor_n` and `program`).
SPELLINGS: dict[str, tuple[str | None, str | None, str | None]] = {
    "kind": ("kind", "kind", None),
    "quick": ("quick", "quick", None),
    "program": ("program", "program", "program"),
    "socket": ("socket", "socket", "socket"),
    "line": ("line", "line", None),
    "parent": ("parent_seat", "parent_seat", "parent"),
    "conductor": ("conductor_sid", "conductor_id", "owning_conductor"),
    "number": ("conductor_n", "conductor_n", None),
    "seat_role": ("seat_role", "seat_role", None),
    "fresh": ("fresh", "fresh", None),
    "pre_pass": ("pre_pass", "pre_pass", None),
    "fork": ("fork", "fork", None),
    "forked_from": ("forked_from", "forked_from", None),
    "fork_source": ("fork_source", "fork_source", None),
    "fork_point": ("fork_point", "fork_point", None),
    "fork_entry": ("fork_entry", "fork_entry", None),
    "fork_call": ("fork_call", "fork_call", None),
    "fork_mode": ("fork_mode", "fork_mode", None),
    "forklift": ("forklift", "forklift", None),
    "before": ("before", "before", None),
    "seat_base": ("seat_base", "seat_base", None),
    "warm_sid": ("warm_sid", "warm_sid", None),
    "manager_session": ("manager_session", "manager_session", None),
    "launched_by": ("launched_by", "launched_by", None),
    "quick_program": ("quick_program", "quick_program", None),
    "lifetime_class": ("lifetime_class", "lifetime_class", None),
}
# The lifetime class a start stamps ([ap:E7O4O0] §3.1): what holds its process once its episode is closed. job: a quick
# worker, helper, dispatched worker or fork (nothing); conductor: a program's Conductor (its own waits and watches);
# manager: a Manager conversation (Dan); standing: a standing role's holder (its tenure); base: a parked warm base (its
# claims). A session with no stamp reads ``unknown`` (``class_of``): held, never given the shortest grace.
LIFETIME_CLASSES = ("job", "conductor", "manager", "standing", "base")
# a Conductor started as a fork of itself (its own launchers): a conductor, not a job
CONDUCTOR_LAUNCHERS = ("oc_seat.fork_self_conductor", "oc_seat.fork_return_conductor")
# The other names a fact goes by, which OpenCode metadata may still carry from a fork's base and four readers still read
# (`conductor`, the oldest spelling of the Conductor's id): an OpenCode start clears them.
ALSO_CLEARED = {"conductor": ("conductor_id", "conductor", "owning_conductor")}
LINE_MAX = 200     # characters of a line kept (a label or a send stamp's value holds at most 2000)


# @beacon[
#   id=engine-meta@Start,
#   slice_labels=opc-engine,opc-program-core,
#   kind=ast,
#   comment=Carry the launcher's typed kind, launch stamp, program, socket, parent, Conductor identity and number, Manager Session, seat role, freshness and fork relationships into each backend's vocabulary. Line comes from explicit --line or typed dispatch.line, never socket-title text. This records launch attribution, not native liveness or result completion.,
# ]
@dataclass(frozen=True)
class Start:
    """Where a new session stands (every fact but its kind optional). ``stamp`` is its launch stamp, the seven keys of
    ``oc_stamp.launch_stamp`` (row, launcher, leg …); ``conductor`` is ``(session id or None, number)``: its program's
    Conductor, or for a Conductor its own registry number with no id."""
    kind: str                              # warm · seat · helper · fork · conductor
    stamp: dict = field(default_factory=dict)
    program: str | None = None             # [ap:CORE]
    socket: str | None = None              # the socket whose note is its job
    line: str | None = None                # the work line: explicit --line or typed dispatch.line, never socket-title text
    parent: str | None = None              # the seat that started it (a helper's lead), its exact id
    conductor: tuple | None = None         # (id or None, number)
    manager_session: str | None = None     # the Manager Session that launched it
    quick: bool | None = None              # a quick worker, helper or fork
    seat_role: str | None = None           # lead · worker (a dispatched seat)
    fresh: bool | None = None              # a fresh dispatched seat (no base)
    pre_pass: bool | None = None           # a lead pre-pass: author jobs fork it
    fork: bool | None = None               # a quick fork worker
    forked_from: str | None = None         # the conversation a fork copies
    fork_source: str | None = None         # manager
    fork_point: str | None = None          # call
    fork_entry: str | None = None
    fork_call: str | None = None
    fork_mode: str | None = None           # background · foreground
    forklift: bool | None = None
    before: str | None = None              # the message a fork stops before (OpenCode)
    seat_base: str | None = None           # the base a seat fork copies (sb- handle, ses_ pre-pass, cc- seat)
    warm_sid: str | None = None            # that base's parked session (OpenCode)
    launched_by: str | None = None         # the session that launched a Conductor
    quick_program: bool | None = None      # a Conductor whose program was launched quick
    lifetime_class: str | None = None      # job · conductor · manager · standing · base; None: derived (lifetime_class)


def _handle(value):
    """A program or socket in the one form the launch stamp writes (``[ap:CORE]``), any other handle as given."""
    if value is None or value == "":
        return None
    return oc_stamp.ap_handle(value) or value


def clean_line(value) -> str | None:
    """A line as stamped: its words on one line, at most LINE_MAX characters; None for no line."""
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    if not text:
        return None
    return text if len(text) <= LINE_MAX else text[:LINE_MAX - 1].rstrip() + "…"


_DISPATCH_FENCE_RE = re.compile(r"```(?:yaml)?[ \t]*\n(.*?)```", re.S | re.I)
_DISPATCH_LINE_RE = re.compile(r"^[ \t]+line[ \t]*:[ \t]*([^\n#]+)", re.M)


def socket_line(title=None, *, note: str | None = None) -> str | None:
    """The typed `dispatch.line:` declared in a socket note, as a start's default when given no --line.

    Socket titles are never parsed for line names; a socket without a typed `dispatch.line` returns None.
    """
    if not isinstance(note, str) or not note:
        return None
    for block in _DISPATCH_FENCE_RE.findall(note):
        if re.search(r"^\s*dispatch\s*:\s*$", block, re.M):
            match = _DISPATCH_LINE_RE.search(block)
            if match:
                val = match.group(1).strip().strip("\"'")
                if val and val.lower() not in ("null", "none", "~"):
                    return clean_line(val)
    return None


# @beacon[
#   id=engine-meta@lifetime_class,
#   slice_labels=opc-engine,opc-program-core,
#   kind=ast,
#   comment=The lifetime class a start stamps (E7O4O0 §3.1), from typed launch facts only: the Start's own class when given, else conductor (kind conductor, a standing_role of conductor, or a Conductor's self-fork launcher), standing (any other standing_role), base (a parked warm base), job (seat, helper, fork); else None (unstamped: reads unknown). A manager is stamped by its own launcher, never derived here.,
# ]
def lifetime_class(start: Start, own: dict | None = None) -> str | None:
    """A start's lifetime class (§3.1 of [ap:E7O4O0]): ``start.lifetime_class`` when it names one of
    ``LIFETIME_CLASSES``, else derived from typed facts only (its kind, a ``standing_role`` given among ``own``, its
    launcher); None when nothing says (a reader then reads ``unknown``)."""
    if start.lifetime_class in LIFETIME_CLASSES:
        return start.lifetime_class
    standing = (own or {}).get("standing_role")
    launcher = (start.stamp or {}).get("launcher")
    if start.kind == "conductor" or standing == "conductor" or launcher in CONDUCTOR_LAUNCHERS:
        return "conductor"
    if standing:
        return "standing"
    if start.kind == "warm":
        return "base"
    if start.kind in ("seat", "helper", "fork"):
        return "job"
    return None


def class_of(source) -> str:
    """The lifetime class a session's start stamped (OpenCode metadata, Claude or Antigravity labels, or a host record
    through ``metadata_of``), else ``unknown`` (§3.1: an unstamped session is held, never closed automatically)."""
    if isinstance(source, dict):
        for holder in (source.get("metadata"), source.get("labels"), source):
            if isinstance(holder, dict) and holder.get("lifetime_class") in LIFETIME_CLASSES:
                return holder["lifetime_class"]
    return "unknown"


def _facts(start: Start, own: dict | None = None) -> dict:
    """Each fact's value, in the form both spellings write."""
    cid, number = (tuple(start.conductor) + (None, None))[:2] if start.conductor else (None, None)
    return {"kind": start.kind, "quick": start.quick, "program": _handle(start.program), "socket": _handle(start.socket),
            "line": clean_line(start.line), "parent": start.parent or None, "conductor": cid or None,
            "number": int(number) if number is not None else None, "seat_role": start.seat_role,
            "fresh": start.fresh, "pre_pass": start.pre_pass, "fork": start.fork, "forked_from": start.forked_from,
            "fork_source": start.fork_source, "fork_point": start.fork_point, "fork_entry": start.fork_entry,
            "fork_call": start.fork_call, "fork_mode": start.fork_mode, "forklift": start.forklift,
            "before": start.before, "seat_base": start.seat_base, "warm_sid": start.warm_sid,
            "manager_session": start.manager_session, "launched_by": start.launched_by,
            "quick_program": start.quick_program, "lifetime_class": lifetime_class(start, own)}


# @beacon[
#   id=engine-meta@opencode,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=A Start in OpenCode's spelling: one flat metadata dict with the whole launch stamp, EVERY relationship key (None where unknown; the Conductor's other spellings conductor_id, conductor and owning_conductor cleared) and the session's own settings as given. A fork's metadata is merged over its base's (oc_pack.fork_session), so no key of the base's can survive: no start keeps a list of keys to null.,
# ]
def opencode(start: Start, **own) -> dict:
    """The metadata of a session started on OpenCode: its launch stamp (every key), every relationship key (None where
    unknown, every other spelling of a fact cleared) and ``own``, as given."""
    metadata = dict(start.stamp or {})
    for names in ALSO_CLEARED.values():
        metadata.update(dict.fromkeys(names))
    for fact, value in _facts(start, own).items():
        metadata[SPELLINGS[fact][0]] = value
    metadata.update(own)
    return metadata


# @beacon[
#   id=engine-meta@claude,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=A Start in the Claude host's spelling → (labels, record): the launch labels are the known relationship keys (conductor_id for the Conductor's id; a Conductor's own number as registry_n beside program_core), the launch stamp's known keys and the session's own settings, never a None (a record's labels are its own and immutable; 32 slots); the record is oc_claude.start's program, socket, parent and owning_conductor.,
# ]
def claude(start: Start, **own) -> tuple[dict, dict]:
    """(the launch labels, the record fields) of a session started on the Claude host: labels only for what is known,
    record fields always (None where unknown)."""
    facts = _facts(start, own)
    labels = {}
    for fact, value in facts.items():
        key = SPELLINGS[fact][1]
        if fact == "number" and start.kind == "conductor":
            key = "registry_n"
        if key and value is not None:
            labels[key] = value
    if start.kind == "conductor":   # its program as the host's program selector reads it (list_program)
        canonical = oc_stamp.ap_handle(facts["program"] or "")
        labels["program_core"] = canonical[4:-1] if canonical else ""
    labels.update(oc_stamp.claude_labels(start.stamp))          # the launch stamp in label form: its known keys
    labels.update({key: value for key, value in own.items() if value is not None})
    record = {SPELLINGS[fact][2]: facts[fact] for fact in SPELLINGS if SPELLINGS[fact][2]}
    return labels, record


def antigravity(start: Start, **own) -> tuple[dict, dict]:
    """Reuse the relationship vocabulary with only the native launch ABI's three record fields.

    Native ownership stays in the host. The Conductor relationship is already a
    label; it is not an extra parameter to the locked Antigravity launch method.
    """
    labels, record = claude(start, **own)
    return labels, {key: record[key] for key in ("program", "socket", "parent")}


# @beacon[
#   id=engine-meta@metadata_of,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=A Claude or Antigravity host record's relationships in the OpenCode spelling (the read half of the two spellings; rules.session_of and rules.agy_session read through it): program from the record or its program_core label, socket, kind (else a conductor, helper or base role), standing_role, quick, quick_program, parent seat, the Conductor's id (conductor_id label, else owning_conductor) and number, Manager Session, seat role, fork source (forked_from and fork_source) and the stamped line.,
# ]
def metadata_of(record: dict) -> dict:
    """The relationship keys of one Claude host record (or a Catalog card in the record's names), spelled as OpenCode
    metadata spells them; a key with no value is None."""
    labels = record.get("labels") if isinstance(record.get("labels"), dict) else {}
    role = record.get("role")
    core = labels.get("program_core")
    n = labels.get("conductor_n")
    if n is None:
        n = labels.get("registry_n")
    return {
        "program": record.get("program") or (f"[ap:{core}]" if core else None), "socket": record.get("socket"),
        "kind": labels.get("kind") or (role if role in ("conductor", "helper", "base") else None),
        "standing_role": labels.get("standing_role"),
        "quick": labels.get("quick"),
        "quick_program": labels.get("quick_program"),
        "lifetime_class": labels.get("lifetime_class"),
        "parent_seat": record.get("parent") or labels.get("parent_seat"),
        "conductor_sid": labels.get("conductor_id") or record.get("owning_conductor"),
        "conductor_n": n, "manager_session": labels.get("manager_session"),
        "seat_role": labels.get("seat_role"),
        # A fork's base: a Manager's quick fork worker is grouped under that Manager (the ladder's "fork source").
        "forked_from": record.get("forked_from"),
        "fork_source": labels.get("fork_source"),
        "line": clean_line(labels.get("line")),
    }


# @beacon[
#   id=engine-meta@line_of,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=Read and normalize a typed line from session metadata, host launch labels or the source record itself. Return none when no line was stamped; this helper never derives a line from socket-title text.,
# ]
def line_of(source) -> str | None:
    """The stamped line of a session (OpenCode: ``metadata.line``; Claude: ``labels.line``), given the session, the
    host record, or the metadata or labels dict itself; None when none was stamped."""
    if not isinstance(source, dict):
        return None
    for holder in (source.get("metadata"), source.get("labels"), source):
        if isinstance(holder, dict) and holder.get("line"):
            return clean_line(holder["line"])
    return None


def sent_line(source) -> str | None:
    """The line one message's send stamp names (a launch, or a follow-up that resumed its session onto another socket),
    from a host receipt, an OpenCode message or the stamp itself (``oc_stamp.read_send_stamp``); None when it names
    none."""
    try:
        read = oc_stamp.read_send_stamp(source) if source else None
    except Exception:  # noqa: BLE001 — an unreadable stamp names no line
        return None
    return clean_line((read or {}).get("line"))
