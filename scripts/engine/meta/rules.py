"""Meta's rules (spec [ap:VXED27] §4, §5): the one place each fact about a session or a program is decided.

Contract: changing a rule here changes every caller's answer at once. Everything in this file is pure over the data it
is handed (sessions, registry rows, a root note, a title), except ``current_conductor``, the one rule's reader of its
own sources, kept for its callers.

The authority table (§4), and the function that decides each row:

| Fact | Decided by, in order | Here |
|---|---|---|
| a program exists | its root in Workflowy (the registry note) | ``Meta.program`` through its records |
| its kind and promotion | the root note's ``policy.profile`` (``oc_common.quick_policy``, kept) | ``program_kind`` |
| its Conductor now | the registry rows by number: the newest row bound to a session, if its backend reports that session live; never an older row; that backend unreadable → UNKNOWN; a row's closed state does not enter it; a sealed program has none (R9 as amended, [ap:S0QDQS]) | ``conductor_now`` |
| its lifecycle | the Program Seal record: the Library's seal index line (its outcome, completed or stopped; a reopen unseals), the root's ``program_interface.seal`` pointer (with no index line, the note it names, when read: a seal to finish), and the 📇 card's typed seal request (its Seal part), fulfilled once a seal record exists (R8, [ap:R8L9XH]); a pointer the index lacks and no one read is a problem, never a pick | ``lifecycle``, ``seal_pointer`` |
| its status and activity | sealed from the lifecycle; paused from the root's ``program_pause`` record while no unpause, later seal, resume or real work has ended it (U03, [ap:2UPBBM] §5.2; a record that cannot be read: UNKNOWN); running while a leg is open or a member busy; halted or done from the card's current Result (a resume after it supersedes it), else ``quick_state``; activity read over these, its Conductor and their sessions' readings ([ap:JRXE4M]); the seal's outcome when none is named (done and nothing owed: completed) | ``program_status``, ``pause_record``, ``pause_now``, ``worked_at``, ``result_now``, ``card_verdict``, ``auto_outcome``, ``program_activity`` |
| a session's reading and its turn end | its ``card/1``'s ``phase`` (seam 1, ``session_card.phase``) through one table; a card whose writer is stalled (its feed silent) reads UNKNOWN (P3 [ap:Y1I5DT] E2.1) | ``PHASE_READINGS``, ``reading``, ``turn_ended`` |
| its Conductors in order | the registry rows (archive included) | ``tenures`` |
| a session's Conductor number | its own tenure, its stamp's ``conductor_n``/``registry_n``, its stamped Conductor's tenure | ``conductor_number`` |
| a session's program | the ownership ladder: registry binding, launch stamp, parent link | ``RunningOwners`` |
| who started it | the send stamp's sender, then the parent link | ``started_by`` |
| its role | the launch stamp's codebook row (else the taxonomy's read row), one map to each display (posture's groups, the allocator's blocks); unstamped history: one derived reading of the ledger's typed role or agent | ``role_reading``, ``ROLE_GROUPS``, ``ROLE_BLOCKS`` |
| its place | the Manager test (``oc_running.is_manager_session``, kept), standing tenures, fork, forklift and boom stamps | ``place`` |
| its socket, line and leg | the launch stamp's socket; the line its start stamped, then each follow-up's send stamp (M2) | ``session_socket``, ``vocab.line_of``, ``vocab.sent_line`` |
| a leg's status | the socket's newest marker heading through ``oc_landing.read_landing`` | ``leg_status`` |
| a socket's landing marks | its newest marker line and its landed section's ``For the human →`` pointer | ``socket_marks`` |
| a root's records a ring reads | the root note's ``quick_state``; the 📇 card's Result part | ``quick_records``, ``card_records`` |
| what a program waits on, its milestones, its stop | typed records first (the card record's typed waits, milestones and stop, written only by ``ProgramCards``; the keeper's hand-in at view time), then ``quick_state``, then the card's Result, each source with its coverage (unknown is never empty); a wait without a decision id keyed by the one legacy key grammar; ended only by a positive record (U04, [ap:06TT8A] §6) | ``program_records``, ``finish_records``, ``open_waits``, ``wait_key``, ``wait_anchor``, ``reanchor`` |
| a usage-ledger row's program | the stamp first, then a real root | ``program_of_row`` |

Moved in (M0, the deletion test's first half): the ownership ladder (``RunningOwners`` with its helpers, from
``oc_running``; its grouping ``ViewEntries``, from ``oc_view_entries``), the Claude adapter (``session_of``, from
``oc_claude_view``) and the current-Conductor rule (``oc_common.current_conductor``). The first three's old names are
gone (M1a, group 4): their callers import them from here, and ``oc_view_entries`` is deleted. ``current_conductor``
stays re-exported for the Claude host, which imports the name, and ``oc_running`` still re-exports the ladder's helpers
(``brief``, ``metadata``, ``program_handle`` …) to their callers. M1a Leg 2 replaced the moved ``newest_live_row`` by
``conductor_now`` (R9): Meta's answer, ``acting_conductor`` and ``current_conductor`` all decide through it.

Imports: the standard library, ``oc_binding`` and ``session_card`` (both stdlib only, import-free) at the top;
``oc_common`` and ``oc_running`` only inside the two functions that read through them, so the old modules can re-export
from here without an import cycle; PyYAML only inside ``pause_record``; ``program_cards``' stamp parser only inside
``_quick_updated`` (quick_state's ``updated`` read as the card writer reads it, never a copy). Nothing here writes,
sends, starts or stops anything (spec §9).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
import hashlib
import html
import json
import math
import re
from typing import Mapping

from oc_binding import row_binding, row_session_id
import session_card
import session_kinds
from session_kinds import has_trait
from .views import UNKNOWN, format_coverage, is_silent

MANAGER_AGENTS = ("manager", "manager-gpt")  # the primary agents a Manager conversation runs as
_DISPLAY_CONDUCTOR_PREFIX = re.compile(r"^\s*\[ap:[A-Z0-9]+\]-\d{3}\b(?!\s*▸)", re.I)
_MANAGER_NUMBER = re.compile(r"0*(\d+)(-[a-z])?", re.I)
BOOM_ROWS = frozenset(("MGR_TOOL.boom", "MGR_TOOL.finder"))
BOOM_LAUNCHERS = ("oc_view.", "oc_view_find.")


def is_manager_agent(agent, kind=None) -> bool:
    """The shared Manager identity predicate: the primary agents or a registered Manager kind."""
    return agent in MANAGER_AGENTS or has_trait(kind, "is_manager")


def brief(value, width=90):
    text = " ".join(html.unescape(str(value or "")).split())
    # Keep session-controlled text from injecting terminal controls or extra records.
    text = "".join(c for c in text if c.isprintable())
    return text if len(text) <= width else text[:width - 1] + "…"


def metadata(session):
    md = session.get("metadata")
    return md if isinstance(md, dict) else {}


def program_handle(value):
    if not isinstance(value, str):
        return None
    value = value.strip()
    if re.fullmatch(r"\[ap:[A-Z0-9]+\]", value, re.I):
        return value.upper().replace("[AP:", "[ap:")
    if re.fullmatch(r"[A-Z0-9]{6}", value, re.I):
        return f"[ap:{value.upper()}]"
    if re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f-]{27})?", value, re.I):
        return value.lower()
    return None


def socket_core(handle) -> str | None:
    """The core by which a socket names its sessions, or None. A launch stamps its socket as an ``[ap:…]`` handle (§4
    "its socket, line and leg"), so only a handle with an AP core names any session by socket; any other (an 8-hex node
    prefix, a UUID) names none, never every session (``Meta.socket``, ``oc_meta.on_sockets``)."""
    m = re.search(r"\[?ap:([A-Za-z0-9]+)\]?", str(program_handle(handle) or handle or ""))
    return m.group(1).upper() if m else None


# @beacon[
#   id=engine-meta@session_socket,
#   slice_labels=opc-engine,opc-program-core,
#   kind=ast,
#   comment=Read a session's assigned socket solely from typed launch stamp, metadata, or host record fields (an [ap:] handle, UUID, or 8-hex prefix); never parses prompt prose. Returns (handle or None, False).,
# ]
def session_socket(session, first_prompt=None) -> tuple[str | None, bool]:
    """A session's socket (§4 "its socket, line and leg"): its typed launch stamp / metadata / record ``socket``
    as written (an ``[ap:…]`` handle, or a node's UUID or 8-hex prefix); None when unstamped (never guessed from
    prompt words). → (the handle or None, False)."""
    if not isinstance(session, dict):
        return None, False
    md = metadata(session)
    labels = session.get("labels") if isinstance(session.get("labels"), dict) else {}
    for candidate in (md.get("socket"), labels.get("socket"), session.get("socket")):
        stamped = program_handle(candidate)
        if stamped:
            return stamped, False
    return None, False


# @beacon[
#   id=engine-meta@is_conductor_session,
#   slice_labels=opc-engine,opc-basic,
#   kind=ast,
#   comment=The shared typed Conductor check uses registry traits and excludes all fork traits or Conductor fork sources; preserve explicit registry binding and Neon's standing_role or role branch while rejecting registered non-Conductor kinds on Claude and OpenCode. Never parses titles.,
# ]
def is_conductor_session(session: dict, numbers=None) -> bool:
    """Whether ``session`` (OpenCode session, Claude host record or Antigravity card) is a Conductor, from typed facts
    alone. Antigravity Conductors keep ``role: worker`` and carry ``standing_role: conductor`` (never keyed on
    ``kind``)."""
    if not isinstance(session, dict):
        return False
    sid = session.get("id") or session.get("execution_id")
    md = metadata(session)
    labels = session.get("labels") if isinstance(session.get("labels"), dict) else {}
    kind = md.get("kind") or labels.get("kind")
    fork_source = md.get("fork_source") or labels.get("fork_source")
    if fork_source == "conductor" or has_trait(kind, "is_fork"):
        return False
    if numbers and sid in numbers:
        return True
    backend = session.get("backend") or md.get("backend") or (backend_of(sid) if sid else None)
    if backend == "antigravity":
        standing_role = md.get("standing_role") or labels.get("standing_role")
        return standing_role == "conductor" or session.get("role") == "conductor"
    if kind and not has_trait(kind, "is_conductor"):
        return False
    if has_trait(kind, "is_conductor") or session.get("role") == "conductor":
        return True
    return not session.get("parentID") and session.get("agent") == "conductor"


# @beacon[
#   id=engine-meta@is_boom_session,
#   slice_labels=opc-engine,opc-basic,
#   kind=ast,
#   comment=The one typed boom-session check: metadata/label kind boom, or launch stamp row in MGR_TOOL.boom/finder, or launch stamp launcher prefix oc_view. or oc_view_find.; never parses titles.,
# ]
def is_boom_session(session: dict) -> bool:
    """Whether ``session`` is a boom reading/finding session, from typed metadata or launch stamp alone."""
    if not isinstance(session, dict):
        return False
    md = metadata(session)
    labels = session.get("labels") if isinstance(session.get("labels"), dict) else {}
    if md.get("kind") == "boom" or labels.get("kind") == "boom":
        return True
    import oc_stamp
    stamp = oc_stamp.read_launch_stamp(session) or {}
    row = stamp.get("row") or md.get("row") or labels.get("row")
    if isinstance(row, str) and row in BOOM_ROWS:
        return True
    launcher = stamp.get("launcher") or md.get("launcher") or labels.get("launcher") or ""
    return isinstance(launcher, str) and launcher.startswith(BOOM_LAUNCHERS)


# @beacon[
#   id=engine-meta@fork_origin,
#   slice_labels=opc-engine,opc-basic,
#   kind=ast,
#   comment=The one typed fork-origin reader across Claude host records and OpenCode sessions: returns the base session id (forked_from, fork_session_id, seat_base, warm_sid) for a non-warm fork, else None.,
# ]
def fork_origin(source) -> str | None:
    """The typed base session id a Claude record or OpenCode session was forked from, else None (warm bases: None)."""
    if not isinstance(source, dict):
        return None
    md = metadata(source)
    labels = source.get("labels") if isinstance(source.get("labels"), dict) else {}
    if md.get("kind") == "warm" or labels.get("kind") == "warm" or source.get("kind") == "warm":
        return None
    for value in (source.get("forked_from"), source.get("fork_session_id"),
                  labels.get("forked_from"), labels.get("seat_base"),
                  md.get("forked_from"), md.get("seat_base"), md.get("warm_sid")):
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _parse_iso_epoch(value) -> float | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc).timestamp() if dt.tzinfo is not None else None
    except ValueError:
        return None


# @beacon[
#   id=engine-meta@fork_boundary_epoch,
#   slice_labels=opc-engine,opc-basic,
#   kind=ast,
#   comment=Read a fork's own birth boundary from typed lineage registered is_fork traits or historical fork flags; warm bases remain excluded and missing timestamps stay unknown. No title or live source history is consulted.,
# ]
def fork_boundary_epoch(source) -> float | None:
    """Epoch seconds at which a forked session's own history begins, from typed fork metadata alone; else None."""
    if not isinstance(source, dict):
        return None
    md = metadata(source)
    labels = source.get("labels") if isinstance(source.get("labels"), dict) else {}
    if md.get("kind") == "warm" or labels.get("kind") == "warm" or source.get("kind") == "warm":
        return None
    is_fork = (bool(fork_origin(source)) or md.get("kind") == "fork" or labels.get("kind") == "fork"
               or source.get("kind") == "fork" or md.get("fork") is True or labels.get("fork") is True
               or any(has_trait(holder.get("kind"), "is_fork") for holder in (md, labels, source)))
    if not is_fork:
        return None
    launched = source.get("first_launched_at")
    if isinstance(launched, (int, float)) and not isinstance(launched, bool) and launched > 0:
        return float(launched)
    boundary = _parse_iso_epoch(source.get("fork_boundary_at"))
    if boundary is not None:
        return boundary
    times = source.get("time") if isinstance(source.get("time"), dict) else {}
    created = times.get("created")
    if isinstance(created, (int, float)) and not isinstance(created, bool) and created > 0:
        return float(created) / 1000.0
    return None


# @beacon[
#   id=engine-meta@session_manager_number,
#   slice_labels=opc-engine,opc-basic,
#   kind=ast,
#   comment=The one typed Manager-Session number reader: reads manager_session from session metadata, host labels, or the record itself and normalizes leading zeros and optional sub-session letter (e.g. '226' or '226-a'); never parses titles or prose.,
# ]
def session_manager_number(source) -> str | None:
    """Normalized typed Manager-Session number (`'226'` or `'226-a'`) from metadata/labels, or None."""
    if not isinstance(source, dict):
        return None
    md = metadata(source)
    labels = source.get("labels") if isinstance(source.get("labels"), dict) else {}
    for candidate in (md.get("manager_session"), labels.get("manager_session"), source.get("manager_session")):
        if candidate is None or isinstance(candidate, bool):
            continue
        m = _MANAGER_NUMBER.fullmatch(str(candidate).strip())
        if m:
            return str(int(m[1])) + (m[2] or "").lower()
    return None


@dataclass(frozen=True)
class Owner:
    kind: str = "unknown"
    identity: str = ""
    evidence: str = ""
    problem: str = ""


# @beacon[
#   id=engine-meta@RunningOwners,
#   slice_labels=opc-engine,opc-basic,opc-program-core,
#   kind=ast,
#   comment=Resolve ownership from registry bindings typed launch and parent facts including registered Manager kinds and historical unstamped Manager agents; preserve fork-source attribution and explicit disagreement problems. Titles supply display labels only and never ownership.,
# ]
class RunningOwners:
    def __init__(self, sessions, roots=None):
        self.by_id = {s["id"]: s for s in sessions if isinstance(s, dict) and s.get("id")}
        self.aliases = {handle: facts.get("canonical", handle) for handle, facts in (roots or {}).items()}
        self.roots = {self.aliases[handle]: facts for handle, facts in (roots or {}).items()}
        self.program_names = {}
        for s in self.by_id.values():
            if not is_conductor_session(s):
                continue
            handle = program_handle(metadata(s).get("program"))
            if handle:
                title = str(s.get("title") or "")
                prefix = _DISPLAY_CONDUCTOR_PREFIX.match(title)
                display = title[prefix.end():].lstrip(" ·") if prefix else title.strip()
                if display:
                    self.program_names.setdefault(self.aliases.get(handle, handle), display)
        self.bindings = {}
        for handle, facts in self.roots.items():
            for sid in facts.get("registry", []):
                self.bindings.setdefault(sid, set()).add(handle)
        self.cache = {}

    def owner(self, sid, path=()):
        if sid in path or len(path) >= 64:
            return Owner(problem="ownership cycle/depth limit")
        if sid in self.cache:
            return self.cache[sid]
        s = self.by_id.get(sid)
        if s is None:
            return Owner(problem="session/parent absent")
        md = metadata(s)
        candidates = self.bindings.get(sid, set())
        explicit = program_handle(md.get("program"))
        explicit = self.aliases.get(explicit, explicit)
        problems = []
        if s.get("metadata") is not None and not isinstance(s.get("metadata"), dict):
            problems.append("malformed metadata")
        if md.get("program") and not explicit:
            problems.append("invalid program metadata")
        if len(candidates) > 1:
            result = Owner(problem="conflicting registry bindings")
        else:
            registered = next(iter(candidates), None)
            if registered:
                result = Owner("program", registered, "registry")
                if explicit and explicit != registered:
                    problems.append("registry/metadata conflict")
            elif explicit:
                result = Owner("program", explicit, "metadata")
            else:
                result = Owner()
            # Native ancestry and helper linkage establish ownership even for top-level
            # helpers whose lead is a Manager-native subagent with no program metadata.
            linked = []
            for parent in dict.fromkeys(p for p in (s.get("parentID"), md.get("parent_seat"), md.get("conductor_sid"),
                                                   md.get("conductor")) if isinstance(p, str) and p):
                inherited = self.owner(parent, (*path, sid))
                if inherited.kind != "unknown":
                    linked.append(inherited)
                    if inherited.problem:
                        problems.append(inherited.problem)
                elif inherited.problem:
                    problems.append(inherited.problem)
            identities = {(o.kind, o.identity) for o in linked}
            if len(identities) > 1:
                problems.append("parent ownership conflict")
            if result.kind != "unknown":
                if any((o.kind, o.identity) != (result.kind, result.identity) for o in linked):
                    problems.append("program/parent conflict")
            elif len(identities) == 1:
                o = linked[0]
                result = Owner(o.kind, o.identity, o.evidence)
            elif not identities:
                # Native Manager sessions are keyed by their SID via agent/role alone (never title words).
                # Not a second Manager test: this keys display ownership; place reads is_manager (the one test).
                if not md.get("quick") and (not md.get("kind") or has_trait(md.get("kind"), "is_manager")) and (
                        is_manager_agent(s.get("agent"), md.get("kind")) or s.get("role") == "Manager"):
                    result = Owner("manager", sid, "parent")
                elif md.get("quick") and isinstance(md.get("forked_from"), str):
                    source = self.owner(md["forked_from"], (*path, sid))
                    if source.kind == "manager":
                        result = Owner("manager", source.identity, "fork source")
                if result.kind == "unknown" and (num := session_manager_number(s)):
                    result = Owner("manager-label", num.zfill(3) if num.isdigit() else num, "metadata stamp")
        result = Owner(result.kind, result.identity, result.evidence,
                       "; ".join(dict.fromkeys([result.problem, *problems])).strip("; "))
        self.cache[sid] = result
        return result

    def is_manager_conversation(self, sid):
        owner = self.owner(sid)
        return owner.kind == "manager" and owner.identity == sid and not owner.problem

    def candidates(self, active):
        involved = set()
        pending = list(active)
        while pending:
            sid = pending.pop()
            if sid in involved:
                continue
            involved.add(sid)
            s = self.by_id.get(sid, {})
            md = metadata(s)
            pending.extend(p for p in (s.get("parentID"), md.get("parent_seat"), md.get("conductor_sid"),
                                      md.get("conductor")) if isinstance(p, str) and p)
        handles = {self.owner(sid).identity for sid in involved if self.owner(sid).kind == "program"}
        # A renamed active conductor may still be named by an idle seat's metadata.
        for s in self.by_id.values():
            md = metadata(s)
            if any(isinstance(md.get(k), str) and md[k] in involved for k in ("conductor_sid", "conductor")):
                handle = program_handle(md.get("program"))
                if handle:
                    handles.add(handle)
        return sorted(handles)

    def label(self, owner):
        """The one shared program header: `Program|Group <handle> · <name> (<evidence>)` at 110 columns.

        Running, recent and named views all render through this, retaining Manager sub-session suffixes;
        the evidence suffix never claims
        more than it has: registry verified · metadata ownership; name unverified · title-derived, unverified.
        """
        if owner.kind == "program":
            facts = self.roots.get(owner.identity, {})
            validated = bool(facts.get("validated"))
            evidenced = owner.evidence in ("registry", "metadata")
            prefix = "Program" if validated or evidenced else "Group"
            name = facts.get("name") or self.program_names.get(owner.identity)
            text = f"{prefix} {owner.identity} · " + (brief(name, 110) if name else "name unavailable")
            if validated:
                return text + " (registry verified)"
            if owner.evidence == "selector":
                return text + " (explicit selector; ownership unverified)"
            return text + (" (metadata ownership; name unverified)" if evidenced else " (title-derived, unverified)")
        if owner.kind == "manager":
            s = self.by_id.get(owner.identity, {})
            num = session_manager_number(s)
            if num:
                return f"Manager-Session-{num.zfill(3) if num.isdigit() else num}"
            return f"Manager {owner.identity}"
        if owner.kind == "manager-label":
            return f"Manager-Session-{owner.identity} (metadata stamp)"
        return "Unknown ownership"


# ------------------------------------------------------------------------------ jobs and groups (moved: oc_view_entries)

def activity(session):
    value = (session.get("time") or {}).get("updated") or 0
    return value if isinstance(value, (int, float)) else 0


def links(session):
    md = metadata(session)
    return list(dict.fromkeys(p for p in (session.get("parentID"), md.get("parent_seat"),
                                         md.get("conductor_sid"), md.get("conductor"))
                              if isinstance(p, str) and p))


@dataclass
class Entry:
    key: tuple
    members: list = field(default_factory=list)
    leads: list = field(default_factory=list)
    conductors: list = field(default_factory=list)
    numbers: dict = field(default_factory=dict)
    label: str = ""
    updated: float = 0


# @beacon[
#   id=engine-meta@ViewEntries,
#   slice_labels=opc-engine,opc-basic,
#   kind=ast,
#   comment=Group observed sessions into programs, Manager jobs, Manager conversations and independent sessions through typed ownership and parent or fork links before recent selection. Keep ambiguous families visible and omit positively identified Manager conversations only from the default job list. Titles are display text, not ownership evidence.,
# ]
class ViewEntries:
    def __init__(self, sessions, roots=None):
        # Deterministic deduplication even if an inventory page repeats a SID.
        self.by_id = {}
        for s in sorted((s for s in sessions if isinstance(s, dict) and s.get("id")),
                        key=lambda s: (activity(s), repr(sorted(s.items())))):
            self.by_id[s["id"]] = s
        roots = {h: dict(f) for h, f in (roots or {}).items()}
        for s in self.by_id.values():
            md = metadata(s)
            handle = program_handle(md.get("program"))
            if handle:
                for p in (md.get("conductor_sid"), md.get("conductor")):
                    if isinstance(p, str) and p in self.by_id:
                        f = roots.setdefault(handle, {})
                        f["registry"] = list(dict.fromkeys([*f.get("registry", []), p]))
        self.owners = RunningOwners(list(self.by_id.values()), roots)
        self.keys = {}
        self.problems = {}
        self.groups = {}
        for sid in sorted(self.by_id):
            key = self.key(sid)
            if metadata(self.by_id[sid]).get("kind") == "warm":
                continue  # Known parked material is not a job; exact --sid remains available.
            e = self.groups.setdefault(key, Entry(key))
            e.members.append(self.by_id[sid])
        for e in self.groups.values():
            self.finish(e)
        self.recent = sorted(self.groups.values(), key=lambda e: (-e.updated, e.key))
        self.job_recent = [e for e in self.recent if not (
            e.key[0] == "manager" and self.owners.is_manager_conversation(e.key[1]))]

    def key(self, sid, path=()):
        if sid in path or len(path) >= 64:
            return ("session", sid)
        if sid in self.keys:
            return self.keys[sid]
        s = self.by_id.get(sid)
        if not s:
            return ("session", sid)
        owner = self.owners.owner(sid)
        md = metadata(s)
        if owner.kind == "program":
            key = ("program", owner.identity)
        else:
            parents = links(s)
            inherited = {self.key(p, (*path, sid)) for p in parents if p in self.by_id}
            if len(inherited) > 1:
                self.problems[sid] = "conflicting job/family links"
            direct_manager = owner.kind == "manager" and owner.identity in parents
            # Native Manager subagents are jobs, regardless of the agent's name.
            # Explicit helpers, recursive descendants and conflicting links aren't.
            direct = direct_manager and all(p == owner.identity for p in parents)
            fresh = not parents and owner.kind in ("manager", "manager-label") and bool(md.get("quick"))
            if (direct or fresh) and md.get("kind") != "helper" and not owner.problem:
                socket = program_handle(md.get("socket"))
                # A metadata stamp is not proof it denotes a particular native Manager SID.
                key = ("job", owner.kind, owner.identity, socket or sid)
            elif len(inherited) == 1 and not owner.problem:
                inherited_key = next(iter(inherited))
                # A helper linked only to the conversation has no identified job lead.
                # Keep it visible rather than hiding it with that conversation.
                key = ("session", sid) if inherited_key[0] == "manager" else inherited_key
            elif owner.kind == "manager" and sid == owner.identity:
                key = ("manager", sid)
            else:
                key = ("session", sid)
        self.keys[sid] = key
        return key

    def finish(self, e):
        e.updated = max(activity(s) for s in e.members)
        e.members.sort(key=lambda s: (-activity(s), s["id"]))
        if e.key[0] == "program":
            handle = e.key[1]
            facts = self.owners.roots.get(handle, {})
            rows = facts.get("registry_rows", [])
            numbered = {row_session_id(r): r.get("number") for r in rows if isinstance(r, dict)}
            bindings = set(facts.get("registry", []))
            # Explicit conductor linkage identifies renamed conductors without a history read.
            for s in e.members:
                for p in (metadata(s).get("conductor_sid"), metadata(s).get("conductor")):
                    if isinstance(p, str) and p in self.by_id and self.keys.get(p) == e.key:
                        bindings.add(p)
                        numbered.setdefault(p, metadata(s).get("conductor_n"))
            for s in e.members:
                md = metadata(s)
                # Typed Conductor identity only: registry binding, kind/role conductor, or top-level conductor agent.
                if is_conductor_session(s, bindings):
                    e.conductors.append(s)
                    n = numbered.get(s["id"])
                    if n is None:
                        n = md.get("conductor_n") if md.get("conductor_n") is not None else md.get("registry_n")
                    try:
                        e.numbers[s["id"]] = int(n)
                    except (TypeError, ValueError):
                        e.numbers[s["id"]] = None
            e.conductors.sort(key=lambda s: (e.numbers[s["id"]] is None, e.numbers[s["id"]] or activity(s), s["id"]))
            # One shared header: RunningOwners.label owns the Program/Group grammar and the honesty
            # suffix, fed with the aggregate evidence (registry/metadata preferred to title).
            evidences = {self.owners.owner(s["id"]).evidence for s in e.members
                         if self.owners.owner(s["id"]).kind == "program" and self.owners.owner(s["id"]).identity == handle}
            evidence = "registry" if facts.get("validated") or "registry" in evidences else ("metadata" if "metadata" in evidences else "title")
            e.label = self.owners.label(Owner("program", handle, evidence))
        elif e.key[0] == "job":
            # Only direct roots are candidates for the job's own message summary.
            e.leads = [s for s in e.members if not any(self.keys.get(p) == e.key for p in links(s))]
            lead = (e.leads or e.members)[0]
            owner = self.owners.owner(lead["id"])
            e.label = "Quick job · " + brief(lead.get("title") or "untitled", 110)
            e.label += " · under " + self.owners.label(owner)
            if program_handle(metadata(lead).get("socket")):
                e.label += " · socket " + program_handle(metadata(lead)["socket"])
        elif e.key[0] == "manager":
            e.leads = [self.by_id[e.key[1]]]
            e.label = self.owners.label(self.owners.owner(e.key[1])) + " · conversation"
        else:
            e.leads = [self.by_id[e.key[1]]]
            owner = self.owners.owner(e.key[1])
            e.label = "Session · " + brief(e.leads[0].get("title") or "untitled", 110) + " (unclassified ownership)"
            if self.problems.get(e.key[1]):
                e.label += " · ! " + self.problems[e.key[1]]
            if metadata(e.leads[0]).get("kind") == "helper":
                e.label += " · helper, not an independent program"

    def workers(self, e, conductor=None):
        excluded = {s["id"] for s in e.conductors + e.leads}
        rows = [s for s in e.members if s["id"] not in excluded and metadata(s).get("kind") != "warm"]
        if conductor is None:
            return rows
        def beneath(s, path=()):
            if s["id"] in path or len(path) >= 64:
                return False
            parents = links(s)
            return conductor in parents or any(beneath(self.by_id[p], (*path, s["id"])) for p in parents if p in self.by_id)
        return [s for s in rows if beneath(s)]


# ------------------------------------------------------------------------------ the Claude adapter (moved: oc_claude_view)

def _ms(epoch) -> int:
    return int(epoch * 1000) if isinstance(epoch, (int, float)) and not isinstance(epoch, bool) and epoch > 0 else 0


# @beacon[
#   id=engine-meta@session_of,
#   slice_labels=opc-engine,opc-basic,
#   kind=ast,
#   comment=The Claude adapter (moved in from oc_claude_view; its callers import it here, the old name gone): one host record as an OpenCode-shaped session, its relationships in OpenCode's spelling through the one vocabulary (vocab.metadata_of: program, socket, kind, quick, parent seat, conductor id and number, manager_session, seat role, fork source, the stamped line), with model and effort, created and updated in ms, so the ownership ladder reads both backends one way; card_session maps a Catalog card onto it.,
# ]
def session_of(record: dict) -> dict:
    """One host record → an OpenCode-shaped session dict, including the Conductor's program kind stamp."""
    from .vocab import metadata_of
    labels = record.get("labels") if isinstance(record.get("labels"), dict) else {}
    role = record.get("role")
    md = {"backend": "claude", **metadata_of(record), "variant": record.get("requested_effort")}
    created = _ms(record.get("first_launched_at") or record.get("context_generation_started_at"))
    model = {"providerID": "anthropic", "id": record.get("requested_model") or "?"}
    if record.get("requested_effort"):
        model["variant"] = record["requested_effort"]
    return {
        "id": record.get("execution_id"), "backend": "claude",
        "title": labels.get("title") or ("Claude Manager conversation" if role == "Manager" else ""),
        "agent": record.get("agent") or ("manager" if role == "Manager" else None), "model": model,
        "time": {"created": created, "updated": _ms(record.get("last_activity_at")) or created},
        "metadata": {k: v for k, v in md.items() if v not in (None, "")},
    }


def card_session(card: dict) -> dict:
    """A Catalog card (``client.ask_changes(fields='card')``) through the one Claude adapter: the card's keys are the
    host record's under the card's names (``id`` · ``model`` · ``effort`` · ``created`` · ``recency``)."""
    return session_of({"execution_id": card.get("id"), "labels": card.get("labels"), "role": card.get("role"),
                       "program": card.get("program"), "socket": card.get("socket"), "parent": card.get("parent"),
                       "agent": card.get("agent"), "requested_model": card.get("model"),
                       "requested_effort": card.get("effort"), "first_launched_at": card.get("created"),
                       "last_activity_at": card.get("recency")})


# ------------------------------------------------------------------------------ the current-Conductor rule (§4, R9)

def backend_of(session: str | None) -> str:
    """The backend a session id names: ``cc-…`` is Claude Code, ``agy-…`` Antigravity (the host's native seats, Neon
    Piece 1), every other id OpenCode."""
    text = str(session or "")
    return "claude" if text.startswith("cc-") else "antigravity" if text.startswith("agy-") else "opencode"


# @beacon[
#   id=engine-meta@agy_session,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=Project one stored Antigravity card into the shared session vocabulary, preserving typed launch labels, relationships, role and standing-role identity, model, effort and source recency. Common ownership and role readers decide its place, including native Managers; this adapter does not infer identity from its title.,
# ]
def agy_session(card: dict) -> dict:
    """One host AgyCard → an OpenCode-shaped session dict (backend ``antigravity``)."""
    from .vocab import metadata_of
    labels = card.get("labels") if isinstance(card.get("labels"), dict) else {}
    md = {"backend": "antigravity", **metadata_of({"labels": labels, "role": card.get("role"),
                                                   "program": card.get("program"), "socket": card.get("socket"),
                                                   "parent": card.get("parent")}), "variant": card.get("effort")}
    if labels.get("launched_by"):
        md["launched_by"] = labels["launched_by"]
    created = _ms(card.get("created"))
    model = {"providerID": "antigravity", "id": card.get("model") or "?"}
    if card.get("effort"):
        model["variant"] = card["effort"]
    return {"id": card.get("id"), "backend": "antigravity", "title": labels.get("title") or "",
            "agent": card.get("agent"), "model": model,
            "time": {"created": created, "updated": _ms(card.get("recency")) or created},
            "metadata": {k: v for k, v in md.items() if v not in (None, "")}}


class ConductorStatus(str, Enum):
    """Typed status for the one current-Conductor rule (``conductor_now`` / ``acting_conductor``)."""
    LIVE = "live"
    SEALED = "sealed"
    NO_ROW = "no_row"
    NOT_LIVE = "not_live"
    UNKNOWN = "unknown"


# The four causes behind an UNKNOWN holder observation, kept distinct for ``holder.unknown_reason`` (W1-F3 §6.4).
UNKNOWN_REASONS = ("backend_unreadable", "session_not_indexed", "card_missing", "lifecycle_unknown")


class ConductorReading(tuple):
    """``(tenure or None, why)`` carrying typed ``.status`` (``ConductorStatus``) and ``.unknown_reason``.

    Unpacks as ``(tenure, why)`` for display callers while every decision branches on ``.status``, never on a
    prefixed sentence.
    """

    def __new__(cls, tenure: dict | None, why: str, status: ConductorStatus,
                unknown_reason: str | None = None):
        obj = super().__new__(cls, (tenure, why))
        obj.status = status
        obj.unknown_reason = unknown_reason if unknown_reason in UNKNOWN_REASONS else None
        return obj

    @property
    def tenure(self) -> dict | None:
        return self[0]

    @property
    def why(self) -> str:
        return self[1]


class ConductorUnknown(LookupError):
    """``current_conductor``: the newest bound row's backend cannot be read, so the answer is UNKNOWN."""


# @beacon[
#   id=engine-meta@conductor_now,
#   slice_labels=opc-engine,opc-basic,opc-program-core,opc-addressing,opc-data-questions,
#   kind=ast,
#   comment=Read only the open seats_tenures-backed tenure (an ended higher number never wins; no open row is NO_ROW), else the legacy newest bound row: starting open and closed lifecycle states are resumable holders; ended is not live and unread lifecycle or backend is UNKNOWN. The UNKNOWN verdict carries one of four typed unknown_reason causes (backend_unreadable, session_not_indexed, card_missing, lifecycle_unknown) while legacy callers retain explicit live evidence and tuple unpacking; authored registry state never proves liveness.,
# ]
def conductor_now(tenures, live=None, *, sealed=None) -> ConductorReading:
    """→ ``ConductorReading(tenure or None, why, status)`` (unpacks as ``(tenure, why)``; ``.status`` is a
    ``ConductorStatus``: ``LIVE`` · ``SEALED`` · ``NO_ROW`` · ``NOT_LIVE`` · ``UNKNOWN``). ``live(session) →
    True | False | None`` (None: its backend cannot say); without it each tenure's own ``live`` is read (Meta's views
    carry it). ``sealed``: the program's lifecycle (``lifecycle()['sealed']``, completed or stopped)."""
    if sealed:
        return ConductorReading(None, f"the program is sealed ({sealed}): a sealed program takes nothing",
                                ConductorStatus.SEALED)
    rows = [t for t in tenures or () if isinstance(t, dict) and t.get("session")]
    def tenure_state(row):
        return row.get("tenure_state", row.get("state"))
    backed = [t for t in rows if tenure_state(t) in ("open", "ended")]
    if backed:   # W4-A P3: seats_tenures is the authority; only its open row can be the current Conductor
        rows = [t for t in backed if tenure_state(t) == "open"]
        if not rows:
            return ConductorReading(None, "no open conductor tenure", ConductorStatus.NO_ROW)
    rows = sorted(rows, key=lambda t: (int(t.get("number") or 0), str(t.get("sub_ordinal") or "")), reverse=True)
    if not rows:
        return ConductorReading(None, "no registry row is bound to a session", ConductorStatus.NO_ROW)
    newest = rows[0]
    said = live(newest["session"]) if live is not None else newest.get("live")
    if live is None and "lifecycle_state" in newest:
        state = newest["lifecycle_state"]
        said = None if state is None or said is None else bool(said) and state in ("starting", "open", "closed")
    row = f"row -{int(newest.get('number') or 0):03d} ({newest['session']})"
    if said is None:
        reason = newest.get("unknown_reason")
        if reason not in UNKNOWN_REASONS:
            reason = "backend_unreadable" if live is not None else "lifecycle_unknown"
        why_map = {
            "backend_unreadable": f"UNKNOWN: {row}, the newest bound, is on the {backend_of(newest['session'])} "
                                  "backend, which cannot be read now",
            "session_not_indexed": f"UNKNOWN: {row}, the newest bound, is not yet indexed in meta_sessions",
            "card_missing": f"UNKNOWN: {row}, the newest bound, has no stored card/1 in meta_sessions",
            "lifecycle_unknown": f"UNKNOWN: {row}, the newest bound, has unknown lifecycle state",
        }
        return ConductorReading(None, why_map[reason], ConductorStatus.UNKNOWN, unknown_reason=reason)
    if said:
        return ConductorReading(newest, "", ConductorStatus.LIVE)
    return ConductorReading(None, f"the newest bound {row} has no live session", ConductorStatus.NOT_LIVE)


# @beacon[
#   id=engine-meta@current_conductor,
#   slice_labels=opc-engine,opc-addressing,opc-data-questions,
#   kind=ast,
#   comment=3-backend current Conductor lookup delegating to Meta (program(program, fresh=True) + acting_conductor) across Claude, OpenCode, and Antigravity; returns (session, number) or None, raising ConductorUnknown on UNKNOWN.,
# ]
async def current_conductor(program: str, *, workflowy=None, meta=None) -> tuple[str, int] | None:
    """(id, number) of the program's CURRENT conductor session across Claude, OpenCode, and Antigravity (R9),
    delegating directly to Meta (`program(program, fresh=True)` + `acting_conductor`). None when not live, sealed, or
    unbound; raises `ConductorUnknown` when coverage or liveness is UNKNOWN."""
    import asyncio
    from . import NoSuchProgram
    import oc_meta

    def _read():
        m = meta if meta is not None else oc_meta.open_meta()
        if workflowy is not None and meta is None:
            rec = m.feeds.get("records")
            if rec is not None and hasattr(rec, "_run"):
                async def _run_with_client(work):
                    async with workflowy() as wf:
                        return await work(wf)
                rec._run = lambda work: asyncio.run(_run_with_client(work))
        return m.program(program, fresh=True)

    try:
        view = await asyncio.to_thread(_read)
    except NoSuchProgram:
        return None
    reading = acting_conductor(view)
    if reading.tenure:
        return str(reading.tenure["session"]), int(reading.tenure.get("number") or 0)
    if reading.status == ConductorStatus.UNKNOWN:
        raise ConductorUnknown(f"{program}: {reading.why}")
    return None


# @beacon[
#   id=engine-meta@acting_conductor,
#   slice_labels=opc-engine,opc-basic,opc-addressing,opc-data-questions,
#   kind=ast,
#   comment=Read Meta's current holder with additive lifecycle provenance and the unchanged ConductorReading shape: closed remains resumable; ended and unknown never become live. Missing registry coverage remains UNKNOWN with unknown_reason backend_unreadable rather than nobody home; the four typed causes are forwarded for holder attribution.,
# ]
def acting_conductor(view) -> ConductorReading:
    """→ ``ConductorReading({session, number, state}, "", ConductorStatus.LIVE)`` when the view names a Conductor;
    else ``ConductorReading(None, why, status)`` from ``conductor_now`` over the same tenures (``NO_ROW``,
    ``NOT_LIVE``, ``SEALED``, or ``UNKNOWN``). A view with no tenures whose records (Workflowy) coverage reads silent
    never read its registry: ``ConductorStatus.UNKNOWN`` with ``unknown_reason='backend_unreadable'``, never
    ``NO_ROW``."""
    current = getattr(view, "conductor", None)
    if current and "lifecycle_state" in current:
        reading = conductor_now([{**current, "live": current["lifecycle_state"] is not None}])
        return ConductorReading(dict(current) if reading.tenure else None, reading.why, reading.status,
                                unknown_reason=reading.unknown_reason)
    if current:
        return ConductorReading(dict(current), "", ConductorStatus.LIVE)
    tenures = getattr(view, "tenures", None) or ()
    sealed = (getattr(view, "lifecycle", None) or {}).get("sealed")
    records = (getattr(view, "coverage", None) or {}).get("workflowy")
    if not tenures and is_silent(records) and not sealed:
        return ConductorReading(None, f"UNKNOWN: its registry could not be read (Workflowy {format_coverage(records)})",
                                ConductorStatus.UNKNOWN, unknown_reason="backend_unreadable")
    return conductor_now(tenures, sealed=sealed)


def acting_row(view, rows: list[dict]) -> tuple[dict | None, str]:
    """``acting_conductor``'s answer as the caller's own registry row (``rows``: its read of the same registry, the
    row a launcher or a preflight goes on to read and write): (row, "") or (None, why); why also names a Conductor
    Meta found that ``rows`` lacks (a registry written between the two reads)."""
    current, why = acting_conductor(view)
    if current is None:
        return None, why
    row = next((r for r in rows if isinstance(r, dict) and row_session_id(r) == current["session"]), None)
    if row is None:
        return None, (f"Meta names -{int(current.get('number') or 0):03d} ({current['session']}) as the program's "
                      "Conductor, but this read of the registry does not hold it")
    return row, ""


def tenures(rows: list[dict], live=None) -> list[dict]:
    """A program's Conductors in order (the registry rows, archive included), each ``{number, session, state}``;
    ``live(session) → bool | None`` (None: its backend cannot say) adds ``live``."""
    out = []
    for row in sorted((r for r in rows if isinstance(r, dict)), key=lambda r: int(r.get("number") or 0)):
        session = row_session_id(row)
        item = {"number": int(row.get("number") or 0), "session": session, "state": row.get("state")}
        if live is not None and session:
            item["live"] = live(session)
        out.append(item)
    return out


# @beacon[
#   id=engine-meta@started_by,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=Who started a session (spec VXED27 §4 who started it), the one rule behind SessionView.started_by and the App's tree edge (§5 M13): the session that launched it (a Conductor's launched_by), else its parent link: the seat that started it (parent_seat: a helper's lead), its native parent (parentID: an OpenCode child), the Conductor its start named (conductor_sid). Pure over the session's facts; None when none is named.,
# ]
def started_by(session, launched_by=None) -> str | None:
    """Who started a session (§4 *who started it*): ``launched_by`` (the session that launched a Conductor), else its
    parent link in order: ``parent_seat`` (the seat that started it), ``parentID`` (its native parent), ``conductor_sid``
    (the Conductor its start named); None when none is named."""
    md = metadata(session)
    for value in (launched_by, md.get("parent_seat"), session.get("parentID"), md.get("conductor_sid")):
        if isinstance(value, str) and value:
            return value
    return None


# @beacon[
#   id=engine-meta@conductor_number,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The registry number of a session's Conductor (spec VXED27 §4 its Conductors in order, read for one session; §5 M13: the App's tree nests by it): its own tenure when the registry binds it (a program's Conductor), else the number its start stamped (conductor_n or registry_n), else the tenure of the Conductor its start named; never parsed from titles. Pure over the facts and the program's tenures; None when none is known, never a guess from times.,
# ]
def conductor_number(session, tenures=(), conductor=None) -> int | None:
    """The number of this session's Conductor: its own registry tenure (``tenures``, its program's), else its start's
    stamped ``conductor_n`` / ``registry_n``, else the tenure of ``conductor`` (the Conductor its start named);
    None when none is known (never parsed from title words)."""
    bound = {t.get("session"): t.get("number") for t in tenures or () if t.get("session")}
    md = metadata(session)
    labels = session.get("labels") if isinstance(session.get("labels"), dict) else {}
    for value in (bound.get(session.get("id")), md.get("conductor_n"), md.get("registry_n"),
                  labels.get("registry_n"), labels.get("conductor_n"), bound.get(conductor)):
        try:
            number = int(value)
        except (TypeError, ValueError):
            continue
        if 1 <= number <= 999:
            return number
    return None


# ------------------------------------------------------------------------------ an input's cause (moved: the watches)

# §15.2 of D0GOY0: the wake cause, from the send stamp (oc_stamp.SEND_KEYS · KINDS · SENDER_KINDS), read on real stamps
# of both backends. Moved in from engine.switchboard.watches (which re-exports it): Meta records each input with its
# cause (steer.arrived, spec VXED27 §6), and the Switchboard reads the cause from Meta's events.
CAUSES = ("relay", "ask", "dan", "manager", "resume", "notice", "peer", "unknown")
RESUME_KINDS = ("launch", "follow-up", "recovery", "restart")
MANAGER_SENDERS = ("manager", "fork")                    # a Manager's fork acts as its Manager (oc_steer.voice)
NOTICE_SENDERS = ("host", "script", "allocator", "runtime")
PEER_SENDERS = ("conductor", "worker", "lead seat", "helper", "session")


# @beacon[
#   id=engine-meta@cause,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=An input's wake cause from its send stamp (moved in from the Switchboard's watches, which re-export it; D0GOY0 §15.2): sender inbox → relay; launch/follow-up/recovery/restart → resume; any question → ask; a notice, quota, host/script/allocator/runtime sender → notice; a Manager or a Manager's fork → dan (a relay of Dan's ruling) or manager; a program's own conductor/worker/helper/lead seat → peer; no stamp or none of these → unknown (rings in doubt).,
# ]
def cause(stamp) -> str:
    """The wake cause of one input, from its send stamp (a host receipt, an OpenCode message or the stamp itself)."""
    import oc_stamp
    read = oc_stamp.read_send_stamp(stamp) if stamp else None
    if not read or not read.get("kind") or read["kind"] == "unknown":
        return "unknown"
    kind, sender = read["kind"], read.get("sender_kind")
    if sender == "inbox":
        return "relay"
    if kind in RESUME_KINDS:
        return "resume"
    if kind == "question":
        return "ask"
    if kind in ("notice", "quota") or sender in NOTICE_SENDERS:
        return "notice"
    if kind == "human":
        return "dan"
    if sender in MANAGER_SENDERS:
        return "dan" if kind == "relay" else "manager"
    if sender in PEER_SENDERS:
        return "peer"
    return "unknown"


def stamp_who(stamp) -> dict:
    """The send stamp's kind and sender, for an input's event (empty when there is no readable stamp)."""
    import oc_stamp
    read = oc_stamp.read_send_stamp(stamp) if stamp else None
    return {"stamp_kind": read.get("kind"), "sender": read.get("sender"), "sender_kind": read.get("sender_kind")} \
        if read else {}


# ------------------------------------------------------------------------------ the other duplicated questions (§5)

# A codebook row's family (oc_stamp ROWS, the text before the first dot) → its display group: posture's five groups
# (oc_posture.role_group reads it over role_reading's row); the allocator's blocks are ROLE_BLOCKS, below.
ROLE_GROUPS: dict[str, str] = {
    "CONDUCTOR": "conductor", "MANAGER": "manager",
    "PROMPT_AUTHOR": "authors", "PREPASS": "authors", "SPEC_AUTHOR": "authors",
    "AUDIT_IMPL": "auditors", "AUDIT_REMED": "auditors", "AUDIT_SPEC": "auditors", "AUDIT_WAVE": "auditors",
    "AUDIT_CONSOL": "auditors", "AUDIT_OTHER": "auditors",
    "IMPL": "doing",
}


def role_group(row) -> str:
    """The display group of one codebook row (``IMPL.primary`` → ``doing``); a row no family names → ``other``.
    An ``AUDIT…`` family the table does not list yet is still an auditor (posture's prefix rule)."""
    code = str(row or "").strip().upper()
    if not code:
        return "other"
    family = code.split(".", 1)[0]
    if family in ROLE_GROUPS:
        return ROLE_GROUPS[family]
    return "auditors" if family.startswith("AUDIT") else "other"


# The allocator's seven blocks (allocator_telemetry's rates, speed and costs), keyed by row beside ROLE_GROUPS: a full
# code first, then its family; an audit row by its position (an adjudicator or a verdict writer decides, every other
# audit finds). A row no key names has no block (``unknown``): Managers, the Manager's tools, forklifts, experiment
# subjects, housekeeping and parked bases.
BLOCKS = ("implementers", "authors", "findings", "deciding", "conductor", "support", "helpers")
ROLE_BLOCKS: dict[str, str] = {
    "IMPL": "implementers", "PROSE": "implementers", "RESEARCH": "implementers",
    "SPEC_AUTHOR": "authors", "PROMPT_AUTHOR": "authors", "READER.planner": "authors",
    "CONDUCTOR": "conductor",
    "CONSOLIDATOR": "support", "READER.navigator": "support", "RECON_FALLBACK": "support", "SURVEY": "support",
    "ANALYST": "support", "PREPASS": "support",
    "HELPER": "helpers", "MEASURE_HELPER": "helpers",
}
DECIDING_POSITIONS = ("adjudicator", "verdict_writer")


def role_block(row) -> str:
    """The allocator's block of one codebook row (``ROLE_BLOCKS``): ``IMPL.repair`` → ``implementers``,
    ``AUDIT_SPEC.adjudicator`` → ``deciding``; no row, ``unknown`` or a row no key names → ``unknown``."""
    code = str(row or "").strip()
    if not code or code == "unknown":
        return "unknown"
    if code in ROLE_BLOCKS:
        return ROLE_BLOCKS[code]
    family, _, position = code.partition(".")
    if family.upper().startswith("AUDIT"):
        return "deciding" if position.lower() in DECIDING_POSITIONS else "findings"
    return ROLE_BLOCKS.get(family.upper(), "unknown")


# ------------------------------------------------------------------------------ a session's role (§4 "its role")

# Canonical structured role names accepted in typed `session_role:` / `seat_role` labels (never matched in titles).
ROLE_NAMES: frozenset[str] = frozenset((
    "CONDUCTOR", "HELPER", "PROMPT AUTHOR", "CONSOLIDATOR", "CONSOLIDATION AUDITOR", "RECON", "SERIES AUTHOR",
    "TEST AUTHOR", "READINESS READER", "PIECE CHECKER", "STEP DOWN IMPLEMENTER", "STEP UP IMPLEMENTER",
    "IMPLEMENTER", "SPEC AUTHOR", "STRICTNESS PASS", "STRICTNESS", "TEST ANALYST", "NAVIGATOR", "PLANNER",
    "FOCUSED AUDITOR", "WHOLE-UNIT AUDITOR", "WHOLE UNIT AUDITOR", "FINDINGS AUDITOR", "ADJUDICATOR",
))


def label_role(value) -> str | None:
    """A socket's ``session_role:`` or typed ``seat_role`` value → canonical role name: the longest leading run
    of words that names a known structured role exactly, else None."""
    words = str(value or "").replace("_", " ").upper().split()
    for n in range(len(words), 0, -1):
        v = " ".join(words[:n])
        if v in ROLE_NAMES:
            if v == "STRICTNESS":
                return "STRICTNESS PASS"
            if v == "WHOLE UNIT AUDITOR":
                return "WHOLE-UNIT AUDITOR"
            return v
    return None


# The ledger's own words for a seat (usage_db_sources.role's readings, and the allocator's ladder words) that the
# codebook's word tables (oc_stamp.ROLE_ROWS, AUDIT_ROLES) do not hold, each → the row it reads as. "quick worker" is
# a quick seat whose launch named no role; every reader before Meta read it as doing the work (posture's W1 groups,
# the allocator's Stage 1 blocks), so it reads as the IMPL family. An auditor whose family no container names reads
# as "AUDIT.‹position›" (oc_stamp.role_row's None: the family is unknown, the position is not).
LEDGER_ROWS: dict[str, str] = {
    "conductor": "CONDUCTOR", "conductor fork": "CONDUCTOR.fork", "manager": "MANAGER",
    "helper": "HELPER", "quick helper": "HELPER", "subagent": "HELPER",
    "allocator": "MGR_TOOL.allocator", "allocator agent": "MGR_TOOL.allocator", "inbox agent": "MGR_TOOL.inbox",
    "fork / forklift": "FORKLIFT", "pre-pass / base": "PREPASS.base", "pre-pass fork": "PREPASS",
    "quick worker": "IMPL", "spike": "IMPL", "repair": "IMPL.repair", "repair leg": "IMPL.repair_chain",
    "spine planner": "READER.planner", "support planner": "READER.planner",
    "sidecar": "SURVEY.support", "parallelization sidecar": "SURVEY.support",
    "strictness pass": "AUDIT_SPEC.strictness", "audit shard": "AUDIT_WAVE.fill_shard",
    "whole-wave finder": "AUDIT_WAVE", "finder": "AUDIT.findings", "reviewer": "AUDIT.findings",
    "adjudicator / verdict": "AUDIT.adjudicator", "verdict": "AUDIT.adjudicator", "verdict author": "AUDIT.adjudicator",
}
AGENT_ROWS: dict[str, str] = {"conductor": "CONDUCTOR", **{agent: "MANAGER" for agent in MANAGER_AGENTS}}


def word_row(word) -> str | None:
    """The row one structured role word reads as, or None: the ledger's own words (``LEDGER_ROWS``), then the
    codebook's (``oc_stamp.role_row``: ``ROLE_ROWS``, and ``AUDIT_ROLES`` where the role fixes its family), then
    an exact ``AUDIT_ROLES`` auditor of no known family by its position (``AUDIT.findings``)."""
    import oc_stamp
    key = " ".join(str(word or "").replace("_", " ").casefold().split())
    if not key or key == "unknown":
        return None
    if key in LEDGER_ROWS:
        return LEDGER_ROWS[key]
    found = oc_stamp.role_row(key)
    if found:
        return found
    spaced = re.sub(r"[\s-]+", " ", key)
    if spaced in oc_stamp.AUDIT_ROLES:
        return "AUDIT." + oc_stamp.AUDIT_ROLES[spaced][1]
    return None


# @beacon[
#   id=engine-meta@role_reading,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=A session's role as a codebook row (§4 its role; ruling 72T3YU item 3): its own row (the launch stamp's, else the taxonomy's read row: session_rows.row_code) as given; with none, the ledger's typed seat_role through word_row, else AGENT_ROWS for conductor/manager agents; never parses titles; what still has none reads unknown. → (row, derived); the display tables (ROLE_GROUPS, ROLE_BLOCKS) read the row.,
# ]
def role_reading(row=None, seat_role=None, *, title=None, agent=None) -> tuple[str, bool]:
    """A session's role as a codebook row (§4 "its role"): its own row (the launch stamp's, else the taxonomy's read
    row) as given; with none, the ledger's typed ``seat_role`` through ``word_row``, else ``AGENT_ROWS`` for the
    session's typed ``agent``; never guesses from ``title``. What still has none reads ``unknown``. → (the row, derived)."""
    code = str(row or "").strip()
    if code:
        return code, False
    held = " ".join(str(seat_role or "").split())
    if held and held.casefold() != "unknown":
        return word_row(held) or "unknown", True
    found = AGENT_ROWS.get(str(agent or "").strip().casefold())
    return found or "unknown", True


def program_of_row(stamp_program, root, kind=None) -> str | None:
    """The program one usage-ledger row belongs to (§5 M10–M12): its launch stamp's program first, then its root
    when that root is a real program (``kind == 'program'`` or an ``[ap:…]`` handle); else None."""
    if stamp_program:
        return str(stamp_program)
    if root and (kind == "program" or str(root).startswith("[ap:")):
        return str(root)
    return None


LEG_STATES = ("dispatched", "running", "done", "continues", "partial", "failed", "superseded")


# @beacon[
#   id=engine-meta@leg_status,
#   slice_labels=opc-engine,opc-program-core,
#   kind=ast,
#   comment=Compute a socket leg's status and newest marker heading via oc_landing.read_landing (no title-word status fallback): Result -> done, PARTIAL -> partial, none (including a later Continuation) -> running once a session started or dispatched before. Returns (status, heading).,
# ]
def leg_status(note: str | None, title: str | None = None, *, started: bool = False) -> tuple[str, str | None]:
    """A leg's status and its newest marker heading (§4) through ``oc_landing.read_landing``: a socket whose newest
    marker heading is ``## Result`` is ``done``, ``## PARTIAL`` is ``partial``, a later ``## Continuation`` cancels
    a landing; else ``running`` once a session started, ``dispatched`` before. Title words are never parsed.
    → (status, heading)."""
    from oc_landing import read_landing
    found = read_landing(note or "")
    if found.state != "none" and found.line is not None:
        lines = (note or "").splitlines()
        heading = lines[found.line].strip() if 0 <= found.line < len(lines) else ""
        if found.state == "partial":
            return "partial", heading
        return "done", heading
    return ("running" if started else "dispatched"), None


# ------------------------------------------------------------------------------ the attributed landing (E7O4O0 §3.2)

# The send-stamp kinds that carry an assignment (a launch, a follow-up that gives the session the next leg): an input of
# one of these opens the episode a socket's Result is owed for. A question, a steer, a relay or a notice opens an
# episode too, but assigns nothing, so it never makes a landed leg owe a new Result.
ASSIGNMENT_KINDS = ("launch", "follow-up")
_ATTR_FIELD = re.compile(r"^[ \t]*([A-Za-z][A-Za-z0-9_ -]{0,31}):[ \t]*(\S.*)$")
_ATTR_LINE = re.compile(r"^[ \t]*Result\s+execution:\s*(?P<sid>\S+?)\s*(?:[·|,;/—–-]+|\s)\s*"
                        r"(?:(?:first[\s_-]+)?input|message[\s_-]+uuid)\s*:?\s*(?P<mid>\S+)\s*$", re.I)
_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_SESSION_FIELDS = ("execution_id", "execution", "session_id", "session")
_INPUT_FIELDS = ("message_uuid", "input_uuid", "first_input", "input_id", "input")


def _session_ref(value) -> str | None:
    """A session id as an attribution names it, in its canonical form: ``cc-``/``agy-`` and a UUID, or ``ses_…``."""
    text = str(value or "").strip().strip("`'\"")
    low = text.lower()
    for prefix in ("cc-", "agy-"):
        if low.startswith(prefix) and _UUID.fullmatch(low[len(prefix):]):
            return low
    return text if re.fullmatch(r"ses_[A-Za-z0-9_]+", text) else None


def _input_ref(value) -> str | None:
    """An input id as an attribution names it: a UUID (lowercase) or an OpenCode message id (``msg_…``)."""
    text = str(value or "").strip().strip("`'\"")
    if _UUID.fullmatch(text.lower()):
        return text.lower()
    return text if re.fullmatch(r"msg_[A-Za-z0-9_]+", text) else None


# @beacon[
#   id=engine-meta@landing_attribution,
#   slice_labels=opc-program-core,
#   kind=ast,
#   comment=Parse the episode named by a socket's newest Result or PARTIAL heading across all three runtimes: reads typed execution_id and message_uuid header lines right after the heading (outside fences), or the single Result execution line from oc_landing.result_boundary, for any session id (cc-, agy-, ses_) and input id (UUID, msg_). Returns {execution_id, message_uuid} or None; never reads prose elsewhere.,
# ]
def landing_attribution(note: str | None) -> dict | None:
    """The episode the newest landing names → ``{execution_id, message_uuid}``; None when it names none (or names one
    malformed). The grammar is ``oc_agy.read_result_attribution``'s, for every runtime's ids."""
    from oc_landing import read_landing, scan_note
    found = read_landing(note or "")
    if found.state == "none" or found.line is None:
        return None
    lines, _blocks, hidden = scan_note(note or "")
    at = found.line + 1
    while at < len(lines) and not lines[at].strip():
        at += 1
    if at >= len(lines) or at in hidden:
        return None
    first, fields = lines[at], {}
    while at < len(lines) and at not in hidden and lines[at].strip():
        match = _ATTR_FIELD.match(lines[at])
        if match is None:
            break
        key = re.sub(r"[\s-]+", "_", match.group(1).strip().lower())
        if key in _SESSION_FIELDS or key in _INPUT_FIELDS:
            name = "execution_id" if key in _SESSION_FIELDS else "message_uuid"
            value = (_session_ref if name == "execution_id" else _input_ref)(match.group(2))
            if value is None or fields.get(name, value) != value:
                return None
            fields[name] = value
        elif key != "socket":
            break
        at += 1
    if fields:
        return fields if len(fields) == 2 else None
    match = _ATTR_LINE.match(first)
    sid, mid = (_session_ref(match["sid"]), _input_ref(match["mid"])) if match else (None, None)
    return {"execution_id": sid, "message_uuid": mid} if sid and mid else None


def note_revision(note: str | None) -> str | None:
    """A socket note's revision as a leg row records it: the first 16 hex of its SHA-256 (None for no note)."""
    if note is None:
        return None
    import hashlib
    return hashlib.sha256(note.encode("utf-8")).hexdigest()[:16]


def assigns(stamp) -> bool:
    """Whether one input carried an assignment: its send stamp's kind is a launch or a follow-up (``ASSIGNMENT_KINDS``)."""
    import oc_stamp
    read = oc_stamp.read_send_stamp(stamp) if stamp else None
    return bool(read) and read.get("kind") in ASSIGNMENT_KINDS


def current_episode(sessions) -> tuple[str, str | None] | None:
    """A socket's current episode, the one its Result is owed for: its newest session (by created) and that session's
    newest assignment input (``assignment``, else its newest input). None with no session on the socket."""
    rows = [s for s in sessions or () if s and s.get("id")]
    if not rows:
        return None
    newest = max(rows, key=lambda s: (s.get("created") or 0, s["id"]))
    facts = newest.get("facts") or {}
    return newest["id"], newest.get("assignment") or newest.get("last_input") or facts.get("last_input_uuid")


# @beacon[
#   id=engine-meta@landing_counts,
#   slice_labels=opc-program-core,
#   kind=ast,
#   comment=Determine whether a socket's attributed landing belongs to its current episode: an unattributed landing or a socket with no current session counts; a landing naming another session or an input other than the current assignment belongs to an earlier episode and does not count; unknown current input counts.,
# ]
def landing_counts(attribution: dict | None, episode: tuple | None) -> bool:
    if not attribution or not attribution.get("execution_id") or episode is None:
        return True
    sid, current = episode
    if attribution["execution_id"] != sid:
        return False
    return current is None or attribution.get("message_uuid") in (None, current)


def marker_status(marker: str | None) -> tuple[str | None, str | None]:
    """A leg row's ``marker`` (``‹line›:‹heading›``) back as (status, heading): ``done`` or ``partial`` and the heading,
    or (None, None) with no landing marker."""
    if not marker or ":" not in str(marker):
        return None, None
    heading = str(marker).split(":", 1)[1].strip()
    return ("partial" if heading.startswith("## PARTIAL") else "done"), heading


def program_kind(root_note: str | None) -> str:
    """quick · full, from the root note's ``policy.profile`` (``oc_common.quick_policy``, the one test kept)."""
    from oc_common import quick_policy
    return "quick" if quick_policy(root_note or "") else "full"


# ------------------------------------------------------------------------------ a socket's marks, a root's records (R7)

# The landed section's pointer for Dan (``For the human → [ap:…]``): one pattern, read here (a socket's ``human``) and
# by the ring's notice (oc_inbox_agent.ring_facts, which strips it from a card's text).
HUMAN_POINTER = re.compile(r"\bFor the human[ \t]+→[ \t]+(\[ap:[A-Za-z0-9]{4,}\])")


def _ap_in(value) -> str | None:
    """The ``[ap:CORE]`` a record's value names (a YAML list of one included), normalized; else None."""
    m = re.search(r"\[?ap:([A-Za-z0-9]{4,})\]?", str(value or ""))
    return f"[ap:{m.group(1).upper()}]" if m else None


# @beacon[
#   id=engine-meta@socket_marks,
#   slice_labels=opc-engine,opc-program-core,
#   kind=ast,
#   comment=A socket note's landing marks (R7 of [ap:2QSGA4], what unit 1's ring compared) via oc_landing.read_landing: landed (Result, PARTIAL or None; a later Continuation cancels), marker (the newest marker line as ‹line›:‹heading›, so a second landing on one socket is told apart) and human (the landed Result section's own For the human → pointer, never a prompt example, an older Result or a fenced record).,
# ]
def socket_marks(note: str | None) -> dict:
    from oc_landing import read_landing
    found = read_landing(note or "")
    if found.state == "none" or found.line is None:
        return {"landed": None, "marker": None, "human": None}
    kind = "Result" if found.state == "result" else "PARTIAL"
    at = found.line
    lines = (note or "").splitlines()
    marker = f"{at}:{lines[at].strip()}" if 0 <= at < len(lines) else f"{at}:"
    return {"landed": kind, "marker": marker, "human": _section_human(lines, at) if kind == "Result" else None}


def _section_human(lines: list[str], at: int) -> str | None:
    """The pointer inside the landed section only: up to the next heading of its level or higher, outside fences."""
    heading = lines[at]
    level = max(1, len(heading) - len(heading.lstrip("#")))
    fenced = False
    for line in lines[at + 1:]:
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        elif not fenced:
            if re.match(rf"^#{{1,{level}}}[ \t]", line):
                break
            pointer = HUMAN_POINTER.fullmatch(line.strip())
            if pointer:
                return _ap_in(pointer[1])
    return None


def quick_records(root_note: str | None) -> dict | None:
    """A quick program's ``quick_state`` as a ring reads it: ``{state, result, question, updated}`` (``result`` the
    Result socket's handle; ``updated`` its time in epoch seconds, U04 [ap:06TT8A] §6.3: null when absent or
    unparseable); None for a full program (``oc_common.quick_policy``, the one test)."""
    from oc_common import quick_policy
    found = quick_policy(root_note or "")
    if not found:
        return None
    st = found[1] or {}
    return {"state": st.get("state"), "result": _ap_in(st.get("result")), "question": st.get("question"),
            "updated": _quick_updated(st.get("updated"))}


def _quick_updated(value) -> float | None:
    """quick_state's ``updated`` in epoch seconds, parsed as the card writer parses it (``program_cards._state``: ISO
    text through its ``_at``, ``Z`` as UTC and no zone as Eastern; a YAML timestamp, no zone as Eastern; a number as
    written); None when absent or unparseable."""
    from datetime import datetime
    from program_cards import EASTERN, _at
    if isinstance(value, str):
        try:
            return _at(value)
        except ValueError:
            return None
    if isinstance(value, datetime):
        return (value if value.tzinfo else value.replace(tzinfo=EASTERN)).timestamp()
    return float(value) if type(value) in (int, float) else None


CARD_SUMMARY_MAX_CHARS = 200


def _collapse_trim(text, limit=CARD_SUMMARY_MAX_CHARS) -> str | None:
    """One bounded display line, or None when there are no words."""
    text = " ".join(str(text).split())
    if not text:
        return None
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def card_records(card: dict | None) -> dict | None:
    """The card's eight-key reading, including Purpose and latest Progress even without a Result.

    Owed remains its item list and Seal its typed request, never inferred from prose. Result freshness belongs
    to ``result_now``; these display candidates do not decide status.
    """
    if not isinstance(card, dict):
        return None
    result = card.get("result") if isinstance(card.get("result"), dict) else None
    owed = card.get("owed")
    items = owed.get("items") if isinstance(owed, dict) else None
    asked = card.get("seal_request") if isinstance(card.get("seal_request"), dict) else None
    resumed_at = card.get("resumed_at")
    purpose = progress = None
    p = card.get("purpose")
    if isinstance(p, dict) and p.get("text"):
        text = _collapse_trim(p["text"])
        if text:
            purpose = {"text": text, "at": p.get("at")}
    pr = card.get("progress")
    if isinstance(pr, dict) and pr.get("text"):
        lines = [line for line in str(pr["text"]).splitlines() if line.strip()]
        text = _collapse_trim(lines[-1]) if lines else None
        if text:
            progress = {"text": text, "at": pr.get("at")}
    if result is None and not any((purpose, progress, items, asked, resumed_at)):
        return None
    return {"state": result.get("state") if result else None,
            "at": (result.get("at") or 0) if result else None,
            "text": " ".join(str(result.get("text") or "").split()) if result else "",
            "owed": items, "resumed_at": resumed_at, "seal_request": asked,
            "purpose": purpose, "progress": progress}


# @beacon[
#   id=engine-meta@card_summary,
#   slice_labels=opc-program-core,opc-engine,
#   kind=ast,
#   comment=Project one bounded display-only card line from the eight-key card reading: terminal statuses prefer a non-superseded Result then Progress and Purpose; other statuses prefer Progress then Purpose and Result. Empty or unread cards yield None; no status or ownership is inferred from prose.,
# ]
def card_summary(card: dict | None, *, status: str) -> dict | None:
    """The sole one-line card summary projector; text is at most CARD_SUMMARY_MAX_CHARS characters."""
    if not isinstance(card, dict):
        return None
    candidates = {}
    for source in ("progress", "purpose"):
        part = card.get(source)
        if isinstance(part, dict) and part.get("text"):
            text = _collapse_trim(part["text"])
            if text:
                candidates[source] = {"text": text, "source": source, "at": part.get("at")}
    if result_now(card) is not None and card.get("text"):
        text = _collapse_trim(card["text"])
        if text:
            candidates["result"] = {"text": text, "source": "result", "at": card.get("at")}
    order = (("result", "progress", "purpose") if status in ("done", "halted", "sealed")
             else ("progress", "purpose", "result"))
    return next((candidates[source] for source in order if source in candidates), None)


# ------------------------------------------------------------------------------ a program's lifecycle (R8), its status

def seal_pointer(root_note: str | None) -> str | None:
    """The root's ``program_interface.seal`` pointer, the root note unescaped first: ``[ap:…]`` when it names an
    AP-ID, else the handle as written (a seal note with no AP-ID is pointed at by its UUID); None when unset."""
    from oc_view import extract_yaml_block
    interface = (extract_yaml_block(html.unescape(root_note or ""), "program_interface") or {}).get("program_interface")
    value = (interface or {}).get("seal") if isinstance(interface, dict) else None
    if isinstance(value, list) and len(value) == 1:
        value = value[0]
    return _ap_in(value) or ((value.strip() or None) if isinstance(value, str) else None)


# @beacon[
#   id=engine-meta@lifecycle,
#   slice_labels=opc-engine,opc-history,
#   kind=ast,
#   comment=A program's lifecycle, the one reading (R8 of R8L9XH) that the seal's acting readers decide through too (oc_seal_status.sealed_now, program_cards.group): sealed (completed or stopped; None while unsealed) from the Program Seal record, the Library's seal index line (oc_seal_ledger.outcome: a reopen unseals; no outcome is completed), with its seal note and time; with no index line, the note the root pointer names when the caller read it (its program_seal state sealed reads sealed, outcome from finalized, the missing line a problem: a seal to finish); a pointer read by no one is a problem, never a pick. The card's typed seal request (its Seal part) reads as seal_requested, fulfilled by derivation (sealed now, or a seal recorded since the request), never written at or after the seal. Never a word of Owed prose.,
# ]
def lifecycle(line: dict | None, pointer: str | None = None, request: dict | None = None, *,
              pointer_seal: dict | None = None) -> dict:
    """→ ``{sealed, seal, sealed_at, seal_requested, problems}``. ``line``: the program's latest seal index line
    (``oc_seal_ledger.latest()``, a reopen line included); ``pointer``: the root's ``program_interface.seal``;
    ``request``: the 📇 card's typed seal request (``{by, at, why}``, its Seal part); ``pointer_seal``: the
    ``program_seal`` block of the note the pointer names, when the caller read it (``{}`` for a note without one).
    The index line decides whenever there is one; only a pointer the index lacks defers to its note."""
    import oc_seal_ledger
    sealed = oc_seal_ledger.outcome(line)
    at = float(line["sealed_at"]) / 1000 if line and line.get("sealed_at") else None
    seal = (line or {}).get("seal")
    problems = []
    if pointer and not line:
        if isinstance(pointer_seal, dict) and pointer_seal.get("state") == "sealed":
            finalized = pointer_seal.get("finalized") if isinstance(pointer_seal.get("finalized"), dict) else {}
            sealed, seal = ("stopped" if finalized.get("outcome") == "stopped" else "completed"), pointer
            problems.append(f"the root points at seal {pointer}, which says sealed, but the seal index has no line "
                            "for it: a seal to finish (oc.sh seal)")
        elif pointer_seal is None:
            problems.append(f"the root points at seal {pointer}, but the seal index has no line for it: a seal to "
                            "finish (oc.sh seal), never read as sealed or open")
    asked = None
    if isinstance(request, dict) and request.get("at"):
        asked = {"by": request.get("by"), "at": request["at"], "why": request.get("why"),
                 "fulfilled": bool(sealed) or bool(at is not None and at >= float(request["at"]))}
    return {"sealed": sealed, "seal": seal if sealed else None,
            "sealed_at": at if sealed else None, "seal_requested": asked, "problems": problems}


# @beacon[
#   id=engine-meta@result_now,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The 📇 card's current Result, the one rule every card reader decides through (card_verdict, program_status, program_cards.group, display_card and the resume stamp, oc_seal_status's scan words, the seal's outcome): its state (done, halted or running) unless a resume after it supersedes it; None with no Result. Over card_records' reading.,
# ]
def result_now(card: dict | None) -> str | None:
    """done · halted · running from the card's Result (``card_records``' reading), unless a resume after it supersedes
    it (``resumed_at`` later than the Result's ``at``); None when there is no Result or it is superseded."""
    if not isinstance(card, dict) or card.get("state") not in ("done", "halted", "running"):
        return None
    resumed = card.get("resumed_at")
    return None if resumed is not None and (card.get("at") or 0) < resumed else card["state"]


def card_verdict(card: dict | None) -> str | None:
    """The card's verdict: done or halted from its current Result (``result_now``); None otherwise (no Result, a
    superseded one, or a running Result, which is progress, not a stop). ``card``: ``card_records``' reading."""
    state = result_now(card)
    return state if state in ("done", "halted") else None


def auto_outcome(card: dict | None) -> str:
    """The seal's outcome when no one names one (an App press, ``--outcome auto``): completed when the card's current
    Result says done and it owes nothing, else stopped. A typed seal request is not owed (R8), so a done card whose only
    open item is that request records completed. ``card``: ``card_records``' reading."""
    return "completed" if card_verdict(card) == "done" and not (card or {}).get("owed") else "stopped"


# ------------------------------------------------------------------------------ a program's pause (U03, [ap:2UPBBM] §5)

# The program_pause block (§5.1): Dan's acts only (when he paused the program, by whom, through which door, why; when he
# unpaused it), written only by oc.sh pause (scripts/oc_pause.py) into the root note. It never asserts a state: whether
# a pause is in force is pause_now's answer. This file is the only reader Program Core has (§2.1, guard: the block's
# words appear nowhere else but the writer and oc_records_check).
PAUSE_KEYS = ("paused_at", "by", "via", "why", "ref", "unpaused_at", "unpaused_by", "unpaused_via")
PAUSE_ENDS = ("unpause", "seal", "resume", "work", "until")   # what ends a pause; the earliest wins, a tie in this order
# The scheduled-wait grace (W4-E §6.2): the second boundary after a wait's due_at, matching program_cards.QUIET_GRACE = 600
# without importing it — due_at + this is when an unmarked due wait reads overdue.
QUIET_GRACE_S: float = 600.0
_PAUSE_LINE = re.compile(r"^program_pause[ \t]*:", re.M)
_FENCE = re.compile(r"^[ \t]*```(.*)$")
# A program's own work (§5.2 (b)): sessions its Conductor or oc.sh launch starts with the program's own launch stamp
# (vocab.Start's kinds; a warm base is parked, never work), and never a session that only reads the program: a boom, a
# Manager's fork or forklift, the Desk, the inbox, the allocator (their places and their codebook rows' families).
READING_PLACES = ("MANAGER", "INBOX", "ALLOCATOR", "BOOM", "WARM", "FORK", "FORKLIFT", "QUICK_JOB", "SUB_SESSION")
READING_ROWS = ("MANAGER", "MGR_TOOL", "FORKLIFT")


def _yaml_fences(text: str) -> list[tuple[str, str]]:
    """(info string, body) of each fenced block, read line by line (an unclosed fence runs to the end)."""
    out, info, body = [], None, []
    for line in text.splitlines():
        mark = _FENCE.match(line)
        if info is None:
            if mark:
                info, body = mark.group(1).strip().lower(), []
        elif mark and not mark.group(1).strip():
            out.append((info, "\n".join(body)))
            info = None
        else:
            body.append(line)
    if info is not None:
        out.append((info, "\n".join(body)))
    return out


def _utc_seconds(value) -> float | None:
    """An ISO 8601 UTC instant (``…Z`` or an explicit offset; a YAML timestamp, read as UTC) in epoch seconds; None
    when it is not one (a time with no zone is not UTC)."""
    from datetime import datetime, timezone
    if isinstance(value, datetime):
        moment = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    elif isinstance(value, str) and value.strip():
        text = value.strip()
        try:
            moment = datetime.fromisoformat(text[:-1] + "+00:00" if text[-1] in "Zz" else text)
        except ValueError:
            return None
        if moment.tzinfo is None:
            return None
    else:
        return None
    return moment.timestamp()


def _epoch_or_utc(value) -> float | None:
    """An epoch second (a finite int/float, never a bool) or an ISO 8601 UTC instant; None for neither."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value) if math.isfinite(value) else None
    return _utc_seconds(value)


def _utc_text(seconds) -> str:
    """Epoch seconds as the record writes them (``2026-12-05T14:02:11Z``); ``?`` for none."""
    from datetime import datetime, timezone
    if not isinstance(seconds, (int, float)) or isinstance(seconds, bool):
        return "?"
    return datetime.fromtimestamp(float(seconds), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _pause_value(key: str, value):
    """One field of the record as JSON keeps it (the index holds the record as JSON, so a re-read compares equal):
    a time as its UTC text, a handle as ``[ap:…]`` (YAML reads an unquoted one as a list), any other scalar as text."""
    from datetime import datetime
    if value is None:
        return None
    if isinstance(value, datetime):
        return _utc_text(_utc_seconds(value))
    if key == "ref" and isinstance(value, list) and len(value) == 1:
        value = value[0]
    if isinstance(value, (dict, list)):
        raise ValueError(f"has a {key} that is not one value")
    text = " ".join(str(value).split()) if key == "why" else str(value).strip()
    return (_ap_in(text) or text) if key == "ref" else text


# @beacon[
#   id=engine-meta@pause_record,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=U03 (2UPBBM §5.1, §5.2): the root note's program_pause block as written, the only reader Program Core has: None with no block; the record (paused_at, by, via, why, ref, unpaused_at, unpaused_by, unpaused_via) normalized to JSON text, so the index's copy compares equal on a re-read; {problem: why} for a block that cannot be read (doubled, not fenced YAML, unparseable, not a mapping, an unknown key, no readable UTC paused_at, by other than Dan, half an unpause, an unpause before the pause). It decides nothing: whether a pause is in force is pause_now's.,
# ]
def pause_record(root_note: str | None) -> dict | None:
    """The root's ``program_pause`` block as written (§5.1), its eight fields normalized to JSON text (a missing field
    reads null); None with no block; ``{"problem": why}`` for a malformed or doubled block, ``why`` worded to follow
    "its program_pause block" (``pause_problems``). A script holding a root note may look whether a block exists
    (``pause_record(note) is not None``) before it asks Program Core; it never decides from it (§5.4)."""
    text = html.unescape(root_note or "")
    found = len(_PAUSE_LINE.findall(text))
    if not found:
        return None
    if found > 1:
        return {"problem": f"is doubled ({found} blocks): a root holds one (oc.sh records_check names the fix)"}
    bodies = [body for info, body in _yaml_fences(text) if info in ("", "yaml", "yml") and _PAUSE_LINE.search(body)]
    if not bodies:
        return {"problem": "is not in a fenced yaml block"}
    import yaml
    try:
        parsed = yaml.safe_load(bodies[0])
    except yaml.YAMLError as error:
        return {"problem": f"does not parse as YAML ({' '.join(str(error).split())[:120]})"}
    block = parsed.get("program_pause") if isinstance(parsed, dict) else None
    if not isinstance(block, dict):
        return {"problem": "is not a mapping of its fields"}
    extra = sorted(str(k) for k in block if k not in PAUSE_KEYS)
    if extra:
        return {"problem": f"has a key the record does not hold: {', '.join(extra)}"}
    try:
        record = {key: _pause_value(key, block.get(key)) for key in PAUSE_KEYS}
    except ValueError as error:
        return {"problem": str(error)}
    if _utc_seconds(record["paused_at"]) is None:
        return {"problem": "has no paused_at as a UTC time (ISO 8601, …Z)"}
    if record["by"] != "Dan":
        return {"problem": f"says by: {record['by'] or 'nobody'}: a pause is Dan's word only"}
    lifted = [record[k] for k in ("unpaused_at", "unpaused_by", "unpaused_via")]
    if any(v is not None for v in lifted) and not all(v is not None for v in lifted):
        return {"problem": "holds half an unpause: unpaused_at, unpaused_by and unpaused_via are set together"}
    if record["unpaused_at"] is not None:
        at = _utc_seconds(record["unpaused_at"])
        if at is None:
            return {"problem": "has no unpaused_at as a UTC time (ISO 8601, …Z)"}
        if at < _utc_seconds(record["paused_at"]):
            return {"problem": "has its unpaused_at before its paused_at"}
        if record["unpaused_by"] != "Dan":
            return {"problem": f"says unpaused_by: {record['unpaused_by']}: an unpause is Dan's word only"}
    return record


# @beacon[
#   id=engine-meta@pause_now,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=U03 (2UPBBM §5.2, §6.4): THE one rule for whether a program is paused, pure over Dan's record (pause_record's) and three record times Program Core read; it reads no present moment, so no age, idle span or silence ends or starts a pause. None: never paused; {unknown: why}: the record cannot be read; else {in_force, since, by, via, why, ref, ended}: ended by an unpause written in the record, or by a seal (the latest seal index line's sealed_at, a reopen line's included), a resume (the 📇 card's resumed_at) or real work (worked_at) recorded in a later whole second than since; several: the earliest. W4-E: an opt-in record until (epoch or ISO) adds the 'until' key and, at an explicit now, ends the pause as by=until; a record without until answers exactly as before. Program Core's _program_view is its one caller.,
# ]
def pause_now(record: dict | None, *, sealed_at: float | None = None, resumed_at: float | None = None,
              worked_at: float | None = None, now: float | None = None) -> dict | None:
    """Whether a pause is in force (§5.2): None when the program was never paused (no record); ``{"unknown": why}``
    when its record cannot be read; else ``{in_force, since, by, via, why, ref, ended}``: ``since`` the pause's start
    and ``ended`` None or ``{"by": unpause | seal | resume | work | until, "at"}``, both in epoch seconds. Ended by the
    unpause the record holds, or by a seal (``sealed_at``: the latest seal index line's, a reopen line's included), a
    resume (``resumed_at``: the 📇 card's stamp) or real work (``worked_at``: its newest record of work) that falls in
    a later whole second than ``since``; more than one: the earliest. An opt-in record ``until`` (W4-E) is read as an
    epoch or ISO instant and ends the pause at ``now`` once reached; ``until`` is returned beside the seven keys only
    when the record carries it, so a U03 record without it answers exactly as before. Pure over what it is handed, so
    nothing in it depends on the present moment."""
    if record is None:
        return None
    if not isinstance(record, dict) or record.get("problem"):
        return {"unknown": record.get("problem") if isinstance(record, dict) else "is not a record"}
    since = _utc_seconds(record.get("paused_at"))
    if since is None:
        return {"unknown": "has no paused_at as a UTC time (ISO 8601, …Z)"}
    ends = []
    if record.get("unpaused_at") is not None:
        lifted = _utc_seconds(record["unpaused_at"])
        if lifted is None:
            return {"unknown": "has no unpaused_at as a UTC time (ISO 8601, …Z)"}
        ends.append(("unpause", lifted))
    for by, at in (("seal", sealed_at), ("resume", resumed_at), ("work", worked_at)):
        if isinstance(at, (int, float)) and not isinstance(at, bool) and math.floor(at) > math.floor(since):
            ends.append((by, float(at)))
    until = None
    if record.get("until") is not None:
        until = _epoch_or_utc(record["until"])
        if until is None:
            return {"unknown": "has invalid until as a UTC epoch or ISO 8601 time"}
        if (now is not None and isinstance(now, (int, float)) and not isinstance(now, bool)
                and float(now) >= until):
            ends.append(("until", until))
    ended = min(ends, key=lambda end: (end[1], PAUSE_ENDS.index(end[0]))) if ends else None
    result = {"in_force": ended is None, "since": since, "by": record.get("by"), "via": record.get("via"),
              "why": record.get("why"), "ref": record.get("ref"),
              "ended": {"by": ended[0], "at": ended[1]} if ended else None}
    if record.get("until") is not None:
        result["until"] = until
    return result


# @beacon[
#   id=engine-meta@compute_next_transition_at,
#   slice_labels=opc-program-core,opc-engine,
#   kind=ast,
#   comment=Pure dual-boundary rule (W4-E): the earliest strictly future UTC epoch boundary that changes a program's canonical bundle — an in-force pause's until, and an open scheduled_event wait's due_at and due_at + QUIET_GRACE_S (600 s) — or None; it reads no clock and never returns a boundary already crossed, so T -> T+600 -> NULL advances cleanly.,
# ]
def compute_next_transition_at(pause: Mapping[str, Any] | None, scheduled_wait: Mapping[str, Any] | None,
                               now: float) -> float | None:
    """The earliest strictly future transition boundary (> now) over an in-force timed pause and an open wait."""
    moment = float(now)
    candidates = []
    if isinstance(pause, Mapping) and pause.get("in_force") and pause.get("until") is not None:
        until = _epoch_or_utc(pause["until"])
        if until is not None and until > moment:
            candidates.append(until)
    if (isinstance(scheduled_wait, Mapping) and scheduled_wait.get("ended") is None
            and scheduled_wait.get("ended_at") is None
            and scheduled_wait.get("wait_kind") in (None, "scheduled_event")
            and scheduled_wait.get("due_at") is not None):
        due = _epoch_or_utc(scheduled_wait["due_at"])
        if due is not None:
            if due > moment:
                candidates.append(due)
            overdue_at = due + QUIET_GRACE_S
            if overdue_at > moment:
                candidates.append(overdue_at)
    return min(candidates) if candidates else None


def program_work(session: dict, program: str, *,
                 catalog: Mapping[str, session_kinds.SessionKind] | None = None) -> bool:
    """Whether a session's start is its program's own work (§5.2 (b)): launched with this program's own launch stamp
    (its ``program``), with a registered work or Conductor trait or a legacy non-Manager fork, never a
    session that only reads the program (a Manager's fork or forklift, a boom, the Desk, the inbox, the allocator: their
    fork source, codebook row or place). ``session``: an index row (or a cold read's), its ``facts`` the backend's."""
    md = metadata(session.get("facts") or {})
    if not program or program_handle(md.get("program")) != program_handle(program):
        return False
    kind = md.get("kind") or session.get("kind")
    if not (has_trait(kind, "is_work", catalog=catalog) or has_trait(kind, "is_conductor", catalog=catalog)
            or (kind == "fork" and md.get("fork_source") != "manager")):
        return False
    if md.get("fork_source") == "manager" or md.get("forklift"):
        return False
    family = str(session.get("role") or "").split(".", 1)[0].strip().upper()
    return family not in READING_ROWS and session.get("place") not in READING_PLACES


# @beacon[
#   id=engine-meta@worked_at,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=Newest authored leg dispatch or qualifying member birth for pause termination, separate from optimizer accepted-work facts. Reuse the enclosing program view's catalog or hoist one for nonempty standalone calls; no stat for empty members.,
# ]
def worked_at(legs, members, program: str, *, catalog=None) -> float | None:
    """The newest record time of this program's real work (§5.2): its legs' ``dispatched_at`` (each socket node's
    created time) and the ``created`` time of each member ``program_work`` counts; never a leg's ``started_at`` or
    ``landed_at``, which the keeper's pass stamps when it first reads a marker. Hoist one catalog read
    for all members, and none when empty. None when there is no qualifying time."""
    times = [leg.get("dispatched_at") for leg in legs or ()]
    member_rows = tuple(members or ())
    catalog = session_kinds.catalog() if member_rows and catalog is None else catalog
    times += [m.get("created") for m in member_rows if program_work(m, program, catalog=catalog)]
    found = [float(t) for t in times if isinstance(t, (int, float)) and not isinstance(t, bool) and t > 0]
    return max(found) if found else None


_OPTIMIZER_EXCLUDED_KINDS = frozenset((
    "helper", "seat_fork", "conductor", "conductor_fork", "manager", "manager_fork", "standing",
    "warm", "boom", "finder", "desk", "proxy", "claim-writer", "engine-daily", "desk_report", "probe"))
_OPTIMIZER_EXCLUDED_ROWS = frozenset((
    "ANALYST", "PREPASS", "SURVEY", "CONSOLIDATOR", "READER", "RECON_FALLBACK", "PROMPT_AUTHOR",
    "MGR_TOOL", "FORKLIFT", "CONDUCTOR", "HELPER", "MEASURE_HELPER", "MANAGER"))


def _optimizer_time(value):
    return (float(value) if isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) else None)


# @beacon[
#   id=engine-meta@qualifying_optimizer_work,
#   slice_labels=opc-optimizer-clock,opc-program-core,opc-engine,
#   kind=ast,
#   comment=Project only accepted program-stamped implementation assignments as stable sid:input work units. Exclude parent, support, Manager-origin, reading and Tower work; retain qualifying non-Manager implementer forks and bound research or prose. Reuse the caller's single session-kind catalog.,
# ]
def qualifying_optimizer_work(session, legs_by_socket, program, *, catalog=None):
    """Accepted implementation work, separate from pause's broader worked_at predicate."""
    facts = session.get("facts") or {}
    md = metadata(facts)
    p = program_handle(program)
    if not p or program_handle(md.get("program")) != p:
        return []
    kind = md.get("kind") or session.get("kind")
    if (kind in _OPTIMIZER_EXCLUDED_KINDS or session.get("parent") or md.get("parent_seat") or md.get("parent")
            or md.get("fork_source") == "manager" or md.get("forklift")
            or session.get("place") in READING_PLACES):
        return []
    if not (has_trait(kind, "is_work", catalog=catalog)
            or (kind == "fork" and md.get("fork_source") != "manager")):
        return []
    row, _ = role_reading(md.get("row") or facts.get("row"), session.get("role"),
                          agent=md.get("agent") or facts.get("agent"))
    family = row.split(".", 1)[0].upper()
    if family in _OPTIMIZER_EXCLUDED_ROWS or family.startswith("AUDIT"):
        return []
    socket = program_handle(session.get("socket"))
    leg = legs_by_socket.get(socket) or {}
    support = (md.get("support") is True or leg.get("support") is True
               or str(leg.get("line") or "").upper() == "SUPPORT"
               or bool(re.search(r"\bSUPPORT\b", str(leg.get("title") or ""), re.I)))
    if support:
        return []
    bound = bool(leg) or socket == p
    if not (role_group(row) == "doing" or bound and (
            role_block(row) == "implementers" or row == "unknown" and kind == "seat")):
        return []
    card = facts.get("card1") or {}
    if any(isinstance(f, dict) and f.get("code") == "launch_failed"
           and (card.get("generation") == 0 and (f.get("detail") or {}).get("has_run_dir") is not True)
           for f in card.get("faults") or ()):
        return []
    sid = session.get("id")
    units = {}
    for e in facts.get("qualifying_assignments") or ():
        if not isinstance(e, dict) or not e.get("input") or not isinstance(e.get("kind"), str):
            continue
        at = _optimizer_time(e.get("at"))
        if at is not None and sid:
            units.setdefault(e["input"], {"id": f"{sid}:{e['input']}", "session": sid, "input": e["input"],
                                         "kind": e["kind"], "at": at, "socket": e.get("socket")})
    return sorted(units.values(), key=lambda u: (u["at"], u["id"]))


# @beacon[
#   id=engine-meta@clock_passes,
#   slice_labels=opc-optimizer-clock,opc-program-core,opc-engine,
#   kind=ast,
#   comment=The single clock-pass projection. Exclude Tower birth rows, optimizer_mode stamps, retained Tower IDs and pre-cutover Tower titles before selecting real ANALYST.wallclock passes, latest and running; preserve explicit coverage.,
# ]
def clock_passes(members, *, tower_history=(), coverage=None):
    """Return clock identities and timing without letting a Tower become the last clock pass."""
    towers = {v.get("session") if isinstance(v, dict) else v for v in tower_history}
    excluded, passes = [], []
    for m in members:
        facts = m.get("facts") or {}
        md = metadata(facts)
        row, _ = role_reading(md.get("row") or facts.get("row"), m.get("role"),
                              agent=md.get("agent") or facts.get("agent"))
        sid = m.get("id")
        title = str(m.get("title") or "")
        # oc_seat wraps a program socket's title in its native display title and drops the leading QUICK
        # segment from its hint. Decode that exact launcher wrapper, not an arbitrary title substring.
        wrapped_tower = re.search(
            r"▸ ⚡ quick worker · \[ap:[A-Za-z0-9]+\] · QUICK · THE TOWER ·", title) is not None
        if (row == "ANALYST.tower" or md.get("optimizer_mode") == "tower" or sid in towers
                or title.startswith("⚡ QUICK · THE TOWER ·") or wrapped_tower):
            if sid:
                excluded.append(sid)
            continue
        if row != "ANALYST.wallclock":
            continue
        ph = m.get("phase") or "unknown"
        passes.append({"session": sid, "mode": "clock", "started_at": _optimizer_time(m.get("created")),
                       "ended_at": _optimizer_time(m.get("ended_at") or m.get("closed_at") or (
                           m.get("phase_at") or m.get("recency") if ph in ("done", "attention", "gone") else None)),
                       "phase": ph, "state": m.get("state"), "socket": m.get("socket")})
    passes.sort(key=lambda p: (p["started_at"] if p["started_at"] is not None else float("-inf"), p["session"]))
    running = next((p for p in reversed(passes) if p["phase"] in session_card.LIVE_PHASES
                    and p["state"] in ("starting", "open")), None)
    return {"passes": passes, "latest": passes[-1] if passes else None, "running": running,
            "excluded_towers": sorted(set(excluded)), "coverage": coverage or "unknown"}


def pause_dropped(before: dict | None, now: dict | None, held: dict | None = None) -> dict | None:
    """The pause record a root re-read lost without an unpause (§7: a hand edit or a rewritten note dropped the block),
    kept in Program Core's index row so its answer can keep naming it while it would still be in force: ``before`` the
    record the index held, ``now`` the root's (``pause_record``'s), ``held`` what the row kept so far. A block that
    reappears clears it; one that was unpaused, or unreadable, leaves nothing to name."""
    if now is not None:
        return None
    if isinstance(before, dict) and not before.get("problem") and before.get("paused_at") \
            and before.get("unpaused_at") is None:
        return before
    return held


def pause_problems(pause: dict | None, *, busy=(), lost: dict | None = None) -> list[str]:
    """The problem lines a pause gives a program's answer (§5.2): its record unreadable (``pause_now``'s unknown); in
    force while ``busy`` members work (shown until a leg moves or Dan unpauses, never treated either way); a record
    dropped without an unpause (``lost``: ``pause_now`` over ``pause_dropped``'s record) while it would still be in
    force."""
    out = []
    if isinstance(pause, dict) and "unknown" in pause:
        out.append(f"its program_pause block {pause['unknown']}")
    elif isinstance(pause, dict) and pause.get("in_force") and busy:
        out.append(f"paused since {_utc_text(pause.get('since'))}, yet working: {', '.join(busy)}"[:300])
    if isinstance(lost, dict) and lost.get("in_force"):
        out.append(f"its program_pause block disappeared without an unpause (paused since "
                   f"{_utc_text(lost.get('since'))}): the program reads unpaused")
    return out


# @beacon[
#   id=engine-meta@program_status,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The sole eleven-row program status authority: sealed, unread pause, paused, genuinely live turn, terminal card verdict, unfulfilled seal request, active scheduled wait, open legs or running Result, seeded quick state, named quick state, UNKNOWN. Stale open legs never override terminal or waiting records.,
# ]
def program_status(lifecycle_: dict | None, *, turn_live: bool | None, open_legs: bool, card: dict | None = None,
                   scheduled_wait: dict | None = None, quick_state: str | None = None,
                   pause: dict | None = None) -> str:
    """Canonical execution status, including idle seal and scheduled waits, in the locked eleven-row order."""
    if (lifecycle_ or {}).get("sealed"):
        return "sealed"
    if isinstance(pause, dict) and "unknown" in pause:
        return "UNKNOWN"
    if isinstance(pause, dict) and pause.get("in_force"):
        return "paused"
    if turn_live is True:
        return "running"
    verdict = card_verdict(card)
    if verdict in ("halted", "done"):
        return verdict
    seal_req = (lifecycle_ or {}).get("seal_requested")
    if isinstance(seal_req, dict) and not seal_req.get("fulfilled"):
        return "waiting"
    if isinstance(scheduled_wait, Mapping) and not scheduled_wait.get("overdue"):
        return "waiting"
    if bool(open_legs) or result_now(card) == "running":
        return "running"
    if quick_state == "seeded":
        return "running"
    return quick_state if quick_state in ("running", "halted", "done") else "UNKNOWN"


# Meta on card/1 (P3 [ap:Y1I5DT] E2.1): seam 1's eight phase values → (Meta's reading of the session, the phase its turn
# end is told with on seat.ended; None: no turn ended). The one table: no other code maps a card, a host phase or a row
# to a reading, for any runtime. Program Core's own claim beside it: a ``done`` session that owns open Switchboard
# watches reads ``waiting`` (VXED27 §18 stage 2: the Switchboard wakes it, as a background task's end would), a fact
# no host card carries (OpenCode's writer puts it on its card itself: ``work.wake`` pending).
PHASE_READINGS = {
    "starting": ("busy", None),
    "running": ("busy", None),
    "recovering": ("busy", None),
    "waiting": ("waiting", "waiting"),
    "done": ("idle", "done"),
    "attention": ("attention", "attention"),
    "gone": ("ended", "gone"),
    "unknown": (UNKNOWN, None),
}

SESSION_STATES = ("starting", "open", "closed", "ended")


# @beacon[
#   id=engine-meta@session_state,
#   slice_labels=opc-engine,opc-session-lifecycle,opc-addressing,
#   kind=ast,
#   comment=Delegate lifecycle directly to session_card.lifecycle_state: unknown stays unwritten, live executions stay open, unspawned failed launches and unattached absent Neon sessions end, and valid closed generations remain resumable.,
# ]
def session_state(card: dict | None, *, archived: bool = False,
                  fresh_socket_gone: bool = False) -> tuple[str | None, str | None]:
    """The public Meta home of the sole pure card lifecycle truth table."""
    return session_card.lifecycle_state(card, archived=archived, fresh_socket_gone=fresh_socket_gone)


def _phase_of(card, stalled: bool, watched) -> str:
    """``session_card.phase`` of ``card``; no card, or its writer stalled (its feed silent now), reads unknown through
    the phase's own rule 1, never a guess; ``done`` with open Switchboard watches its session owns reads ``waiting``."""
    if not isinstance(card, dict):
        return "unknown"
    if stalled:
        card = {**card, "writer": {**(card.get("writer") or {}), "stalled": True}}
    return session_card.effective_phase(card, watched_count=watched)


# @beacon[
#   id=engine-meta@reading,
#   slice_labels=opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=Map a session's card/1 to Meta's canonical reading (busy, waiting, idle, ended, attention, UNKNOWN) across all runtimes via session_card.phase and PHASE_READINGS. Missing cards or stalled feeds read UNKNOWN; a done session owning open Switchboard watches reads waiting.,
# ]
def reading(card, *, stalled: bool = False, watched: int = 0) -> str:
    """busy · waiting · idle · ended · attention · UNKNOWN: ``phase(card)`` through ``PHASE_READINGS``. ``stalled``:
    the card's feed is silent now, so its writer reads stalled (phase rule 1: unknown); ``watched``: the open
    Switchboard watches the session owns, recorded when its card was written (a ``done`` card then reads waiting)."""
    return PHASE_READINGS[_phase_of(card, stalled, watched)][0]


# @beacon[
#   id=engine-meta@turn_ended,
#   slice_labels=opc-program-core,opc-seat-lifecycle,
#   kind=ast,
#   comment=The phase a turn end is told with on seat.ended, from the card through PHASE_READINGS: done, waiting (a done session that owns open Switchboard watches too), attention, gone; failed (the watches' seat.failed) for an attention card whose episode outcome is failed, the backend's typed outcome, never its words; None while the card shows no turn ended (busy, unknown): the step reads it again next pass.,
# ]
def turn_ended(card, *, watched: int = 0) -> str | None:
    """done · waiting · attention · failed · gone, or None (no turn ended that a card can tell: starting, running,
    recovering, unknown). ``failed`` is an ``attention`` card whose episode ended ``failed`` (the error its backend
    recorded, Q6S2S2); an interrupted one stays ``attention``. ``watched`` as ``reading``'s."""
    ended = PHASE_READINGS[_phase_of(card, False, watched)][1]
    if ended == "attention" and ((card.get("episode") or {}).get("outcome")) == "failed":
        return "failed"
    return ended


# @beacon[
#   id=engine-meta@program_activity,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=What a program is doing now, a reading over its status, its Conductor (with typed ConductorStatus) and its sessions' readings (JRXE4M; never stored): sealed; working (a member busy); waiting (its Conductor's turn ended on its own work, nothing busy); resting (its Conductor idle, or stopped on attention, a leg open or not); no live Conductor (NO_ROW, NOT_LIVE or SEALED); UNKNOWN when ConductorStatus is UNKNOWN or unrecognized.,
# ]
def program_activity(status: str, conductor: dict | None, conductor_status: ConductorStatus | str | None, *,
                     busy: bool) -> str:
    """sealed · working · waiting · resting · no live Conductor · UNKNOWN. ``conductor``: the view's (``{session,
    number, state}``) or None with ``conductor_status`` (``ConductorStatus`` from ``conductor_now``); ``busy``: whether
    any member reads busy. A Conductor reading ``attention`` (its last turn ended on an error or an interruption) is at
    rest: nothing of it runs, and the watch tells the attention itself."""
    if status == "sealed":
        return "sealed"
    if busy or (conductor or {}).get("state") == "busy":
        return "working"
    if conductor is None:
        if conductor_status in (ConductorStatus.NO_ROW, ConductorStatus.NOT_LIVE, ConductorStatus.SEALED):
            return "no live Conductor"
        return "UNKNOWN"
    return {"waiting": "waiting", "idle": "resting", "attention": "resting"}.get(conductor.get("state"), "UNKNOWN")


# ------------------------------------------------------------------------------ a program's waits (U04, [ap:06TT8A] §6.3)

# The legacy key grammar (§6.3, B31ZYM 1): w:‹CORE›:‹source›:‹anchor›:‹h›, a Program Core key for a wait no decision id
# names yet (decision null), scoped to one halt episode: ‹anchor› the episode's own anchor (the card record's
# stop.anchor, the epoch second of the stop that opened it) or next while no episode is open; ‹h› the first eight hex
# digits of the hash of a quick_state question, whitespace-collapsed (- with none), and always - for a card wait (no
# identity is decided from a Result's prose, R8 (f)). Built only by wait_key, read only by wait_anchor, moved only by
# reanchor: nothing else splits or composes one (ProgramCards and the watch included). A decision id is never a key.
_WAIT_KEY = re.compile(r"w:([A-Z0-9]{4,}):(quick_state|card):(next|0|[1-9][0-9]*):(-|[0-9a-f]{8})")
_KEY_CORE = re.compile(r"\[ap:([A-Za-z0-9]{4,})\]|([A-Za-z0-9]{4,})")


def _key_anchor(anchor) -> str:
    """An episode anchor as a key writes it: a non-negative integer epoch second, or next; ValueError otherwise."""
    if anchor == "next":
        return "next"
    if isinstance(anchor, int) and not isinstance(anchor, bool) and anchor >= 0:
        return str(anchor)
    raise ValueError(f"an episode anchor is an integer epoch second or 'next', not {anchor!r}")


def _key_parts(key: str) -> tuple[str, str, int | str, str]:
    """(core, source, anchor, h) of a legacy key, its anchor an int or next; ValueError for an id with the key's prefix
    that wait_key could not have built. The grammar's one parser (wait_anchor and reanchor read through it, and
    program_records reads an episode's legacy keys' sources through it)."""
    m = _WAIT_KEY.fullmatch(key)
    if not m or (m.group(2) == "card" and m.group(4) != "-"):
        raise ValueError(f"{key!r} is shaped like a legacy wait key, but wait_key builds no such key")
    core, source, anchor, h = m.groups()
    return core, source, (anchor if anchor == "next" else int(anchor)), h


# @beacon[
#   id=engine-meta@wait_key,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=U04 (06TT8A §6.3): the one builder of a legacy wait key, w:‹CORE›:‹source›:‹anchor›:‹h› (source quick_state or card; anchor the open episode's stop.anchor or next; h the first eight hex digits of the hash of the whitespace-collapsed quick_state question, - with none, always - for a card wait, so no key is decided from a Result's prose or the card's time). A Program Core key with decision null, never a decision id.,
# ]
def wait_key(core: str, source: str, anchor: int | str, words: str | None) -> str:
    """The legacy key of a wait no decision names (§6.3): ``core`` the program's CORE (``[ap:CORE]`` accepted),
    ``source`` quick_state or card, ``anchor`` the open episode's anchor (an integer epoch second) or ``"next"``,
    ``words`` the quick_state question (ignored for a card wait). ValueError for any other source, anchor or core."""
    m = _KEY_CORE.fullmatch(str(core or "").strip())
    if not m:
        raise ValueError(f"a legacy wait key needs a program CORE, not {core!r}")
    if source not in ("quick_state", "card"):
        raise ValueError(f"a legacy wait comes from quick_state or the card, not {source!r}")
    at = _key_anchor(anchor)
    text = " ".join(str(words).split()) if source == "quick_state" and words is not None else ""
    h = hashlib.sha256(text.encode("utf-8")).hexdigest()[:8] if text else "-"
    return f"w:{(m.group(1) or m.group(2)).upper()}:{source}:{at}:{h}"


# @beacon[
#   id=engine-meta@wait_anchor,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=U04 (06TT8A §6.3, B31ZYM 1): the one reader of a legacy key's episode anchor: its integer epoch second or next; None for any id that is not a legacy key (a decision id, whose anchor is metadata beside it and never part of it); ValueError for an id shaped like a legacy key (w:…) that wait_key could not have built. ProgramCards.stop and typed_wait read anchors through it, never through a copy of the grammar.,
# ]
def wait_anchor(id: str) -> int | str | None:   # noqa: A002 — the binding name (§5)
    """A legacy key's anchor: the integer, or ``"next"``; None for an id that is not a legacy key (a decision id);
    ValueError for an id shaped like one (``w:…``) that ``wait_key`` could not have built."""
    if not isinstance(id, str) or not id.startswith("w:"):
        return None
    return _key_parts(id)[2]


# @beacon[
#   id=engine-meta@reanchor,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=U04 (06TT8A §6.3, §6.7, B31ZYM 1): the one way to move an id to another halt episode: a legacy key re-keyed at the new anchor through wait_key's grammar (its source and question hash kept); any other id (a decision id) returned exactly as issued, so no code ever writes an anchor into a decision id.,
# ]
def reanchor(id: str, anchor: int | str) -> str:   # noqa: A002 — the binding name (§5)
    """The same legacy key moved to ``anchor`` (its source and question hash kept); any other id exactly as issued.
    ValueError for a malformed legacy key or an anchor that is neither an integer epoch second nor ``"next"``."""
    if wait_anchor(id) is None:
        return id
    core, source, _, h = _key_parts(id)
    return f"w:{core}:{source}:{_key_anchor(anchor)}:{h}"


# ------------------------------------------------------------------------------ waits, milestones, stop (U04 §6.1–§6.5)

# The [binding] outcome categories (§5) and shapes (§6.1). A program's records gain three readings: waits and milestones
# (each an envelope {items, coverage, revision, read_at}) and stop (the card record's Stop section), computed in two
# steps with no I/O: program_records at index time, from the records Meta already reads (quick_state, the one card
# read, the row's earlier records), and finish_records at view time (the keeper's hand-in, the seal and done endings,
# the stop's derived ending, coverage and revision). Unknown is never empty: a list whose coverage is not ok is never
# read as no waits, met, unmet, ended or the same set (open_waits answers None).
COVERAGE_STATES = ("ok", "stale", "unknown", "conflict", "not_read")
ENDINGS = ("applied", "withdrawn", "resumed", "superseded", "finished")
WAIT_SOURCES = ("typed", "keeper", "quick_state", "card")
WAIT_FIELDS = ("id", "decision", "source", "ref", "words", "since", "anchor", "ended", "from")
MILESTONE_FIELDS = ("name", "on", "at", "record", "by", "source", "revision")
STOP_FIELDS = ("since", "stops", "last_at", "anchor", "identity", "ended")
WORDS_CHARS = 240        # a legacy wait's words (evidence only): whitespace-collapsed, at most this long
PRE_U04_RESUME = "a resume stamped before U04 does not say whether it was a delivery"
NOT_YET_READ = "not read since U04: this row predates it (its next root or card read fills it)"


def _num(value) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _words(text) -> str | None:
    return " ".join(str(text).split())[:WORDS_CHARS] or None if text is not None else None


def _ending(at, why: str, ref) -> dict:
    return {"at": at, "why": why, "ref": ref}


def _legacy(key: str, source: str, ref: str, words, since, ended) -> dict:
    return {"id": key, "decision": None, "source": source, "ref": ref, "words": words, "since": since,
            "anchor": wait_anchor(key), "ended": ended, "from": None}


def _typed_sections(card: dict | None) -> tuple[list, list, dict | None, str | None]:
    """The card record's typed waits, milestones and stop as ``ProgramCards`` writes them (§6.5), in the §6.1 shapes;
    the last value names a section not in that format (the typed source then reads as unread, never as empty). No card
    record, or absent sections: an empty typed record (only that writer can create one)."""
    card = card if isinstance(card, dict) else {}
    waits, milestones, stop = card.get("waits") or [], card.get("milestones") or [], card.get("stop")
    if not isinstance(waits, list) or not isinstance(milestones, list):
        return [], [], None, "its card record's typed waits or milestones are not lists"
    out_waits = []
    for item in waits:
        wid = item.get("id") if isinstance(item, dict) else None
        try:
            legacy = isinstance(wid, str) and wait_anchor(wid) is not None
        except ValueError:
            legacy = True
        if not isinstance(wid, str) or not wid or legacy:
            return [], [], None, "its card record holds a typed wait without a decision id"
        out_waits.append({**{k: item.get(k) for k in WAIT_FIELDS}, "decision": item.get("decision") or wid,
                          "source": "typed", "words": None})
    if any(not isinstance(m, dict) for m in milestones):
        return [], [], None, "its card record holds a milestone that is not a record"
    out_milestones = [{**{k: m.get(k) for k in MILESTONE_FIELDS}, "source": "typed"} for m in milestones]
    if stop is not None:
        if (not isinstance(stop, dict) or _num(stop.get("anchor")) is None or isinstance(stop.get("anchor"), float)
                or not isinstance(stop.get("identity"), list) or not all(isinstance(i, str) for i in stop["identity"])):
            return [], [], None, "its card record's stop is not a Stop"
        stop = {k: stop.get(k) for k in STOP_FIELDS}
    return out_waits, out_milestones, stop, None


def _kept_since(envelope: dict | None) -> float | None:
    """The time of the last good reading an earlier envelope's items come from: its read time while it read ok, its
    kept time while stale; None when it had none (never read, or unknown)."""
    coverage = (envelope or {}).get("coverage") or {}
    return coverage.get("since") if coverage.get("state") in ("ok", "stale") else None


def _coverage(sources: dict, reasons: list, *, read_at, kept) -> dict:
    """§6.4: the overall state (conflict, else unknown, else stale, else ok) over each source's; since the reading's
    time, or for stale the last good reading's (``kept``); why the non-ok sources' reasons (``[(sources, text)]``),
    each text once."""
    states = set(sources.values())
    state = next((s for s in ("conflict", "unknown", "stale") if s in states), "ok")
    texts: dict[str, list] = {}
    for names, text in reasons:
        for name in names:
            if sources.get(name) not in (None, "ok"):
                texts.setdefault(text, [])
                if name not in texts[text]:
                    texts[text].append(name)
    why = "; ".join(f"{', '.join(names)}: {text}" for text, names in texts.items() if names) or None
    return {"state": state, "since": kept if state == "stale" else read_at, "why": why, "sources": dict(sources)}


def _revision(items: list, state: str) -> int:
    """§6.4's equality token over [items, coverage state]: equal content, equal revision on every reader."""
    token = json.dumps([items, state], sort_keys=True, separators=(",", ":"))
    return int.from_bytes(hashlib.sha256(token.encode()).digest()[:6], "big")


def _envelope(items: list, coverage: dict, read_at) -> dict:
    return {"items": items, "coverage": coverage, "revision": _revision(items, coverage["state"]), "read_at": read_at}


# @beacon[
#   id=engine-meta@program_records,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=U04 (06TT8A §6.3, §6.4): at index time, the typed and legacy part of a program's waits, milestones and stop, pure over what Meta already read: quick_state, the one card read (its typed waits, milestones and stop and its resumed_how) and the row's earlier records (previous). Legacy waits from quick_state (a quick program halted on its question) or the card (a full program's halted Result not ended by an accepted resume), keyed by wait_key at the open episode's stop.anchor (else next), each identity key ended only by a positive record (superseded, resumed, finished); a converted legacy source is not listed. An ending read from an ok source is kept for the open episode until the next stop closes it (S3ICPQ A1: a card wait's resumed or finished; a quick_state wait's resumed or finished once quick_state no longer names its question), so a newer halted record never reopens an ended episode: with every id of its identity ended the episode is over and a halt read now is keyed at next. quick_state still naming the question is the same halt, and superseded is read from the live question; neither is kept. Coverage per source: an unreadable card keeps its last good reading stale (unknown with none); a resume stamped before U04 makes the card source unknown; a quick_state the card contradicts reads conflict. It owns only these three readings: U03's resume and pause keeping stays Meta's.,
# ]
def program_records(quick: dict | None, card: dict | None, card_why: list, previous: dict | None, *, core: str,
                    read_at: float) -> dict:
    """``{waits, milestones, stop}`` at index time (§6.3, §6.4): ``quick`` the root's ``quick_records`` (None: a full
    program), ``card`` the raw card record from the read that fills ``records.card`` (None when there is none, or it
    could not be read), ``card_why`` why it could not be read (empty: read), ``previous`` the row's earlier records
    (stale-keeping), ``core`` the program's CORE, ``read_at`` this reading's time. The waits envelope holds every typed
    item and carries the program's ``[ap:CORE]`` for ``finish_records`` (which drops it), and, while the card record's
    stop is an open episode, the lasting endings read for its legacy keys (``endings``: {anchor, ids}, the next
    reading's memory of them until a stop closes that episode; ``finish_records`` drops it too); no other reader sees
    this index-time form."""
    ref = f"[ap:{core}]"
    previous = previous if isinstance(previous, dict) else {}
    before = previous.get("waits") if isinstance(previous.get("waits"), dict) else {}
    before_items = [w for w in before.get("items") or () if isinstance(w, dict)]
    kept = _kept_since(previous.get("milestones"))      # the card record's last good reading (milestones: typed only)
    unread = card_why[0] if card_why else None
    waits, milestones, stop, bad = _typed_sections(card) if unread is None else ([], [], None, None)
    sources, reasons = {}, []
    typed_why = unread or bad
    if typed_why is None:
        sources["typed"] = "ok"
    elif kept is not None:
        sources["typed"] = "stale"
        reasons.append((("typed",), f"{typed_why} (its reading of {_utc_text(kept)} kept)"))
        waits = [dict(w) for w in before_items if w.get("source") == "typed"]
        milestones = [dict(m) for m in (previous.get("milestones") or {}).get("items") or () if isinstance(m, dict)]
        stop = previous.get("stop") if isinstance(previous.get("stop"), dict) else None
    else:
        sources["typed"] = "unknown"
        reasons.append((("typed",), typed_why))
    episode = stop if stop is not None and stop.get("ended") is None else None
    identity = list(episode["identity"]) if episode else []
    # A1 ([ap:S3ICPQ]): the lasting endings an earlier reading read for this open episode's legacy keys, kept until a
    # stop closes it; once every id of its identity ended (kept, or a typed item's own ending) the episode is over, and
    # a halt read now is a new wait keyed at next, never the old episode's key reopened
    endings = _kept_endings(before.get("endings"), episode)
    typed_ended = {i for w in waits if w.get("ended") is not None for i in (w.get("id"), w.get("from")) if i}
    closed = bool(endings) and all(i in endings or i in typed_ended for i in identity)
    anchor = int(episode["anchor"]) if episode and not closed else "next"
    words_before = {w["id"]: w.get("words") for w in before_items}
    legacy = []

    def since_of(key):
        return episode.get("since") if episode and key in identity else None

    # quick_state: a quick program's halt authority (its card gives no separate legacy wait)
    if quick is not None:
        sources["quick_state"] = "ok"
        state, question, updated = quick.get("state"), quick.get("question"), _num(quick.get("updated"))
        current = wait_key(core, "quick_state", anchor, question) if state == "halted" else None
        ends = {"running": "resumed", "seeded": "resumed", "done": "finished"}
        for key in identity:
            if key == current or _source_of(key) != "quick_state":
                continue
            why = "superseded" if current else ends.get(state)
            ended = endings.get(key) or (_ending(updated, why, current if current else ref) if why else None)
            legacy.append(_legacy(key, "quick_state", ref, words_before.get(key), since_of(key), ended))
        if current:
            legacy.append(_legacy(current, "quick_state", ref, _words(question), since_of(current), None))
        now = result_now(card_records(card)) if unread is None else None
        if (now == "halted" and state != "halted") or (now == "done" and state == "halted"):
            sources["quick_state"] = "conflict"
            reasons.append((("quick_state",), f"quick_state reads {state} while its card's current Result reads {now}"))
    # the card: a full program's halted Result, ended only by a later Result or an accepted resume
    if quick is None:
        if unread is None:
            sources["card"] = "ok"
            result = card.get("result") if isinstance(card, dict) and isinstance(card.get("result"), dict) else {}
            state, at = result.get("state"), _num(result.get("at")) or 0
            resumed, how = _num((card or {}).get("resumed_at")), (card or {}).get("resumed_how")
            ending = None
            if state == "halted" and resumed is not None and resumed >= at:
                if how == "accepted":
                    ending = _ending(resumed, "resumed", ref)
                elif how != "delivery":
                    sources["card"] = "unknown"
                    reasons.append((("card",), PRE_U04_RESUME if how is None else
                                    f"its resumed_how {how!r} is not one ProgramCards writes"))
            elif state in ("running", "done"):
                ending = _ending(at, "resumed" if state == "running" else "finished", ref)
            current = wait_key(core, "card", anchor, None) if state == "halted" else None
            text = _words(result.get("text"))
            for key in identity:
                if _source_of(key) == "card":
                    legacy.append(_legacy(key, "card", ref, text if key == current else words_before.get(key),
                                          since_of(key), ending if key == current else endings.get(key) or ending))
            if current and ending is None and current not in identity:
                legacy.append(_legacy(current, "card", ref, text, None, None))
        else:
            had = ((before.get("coverage") or {}).get("sources") or {}).get("card") if kept is not None else None
            sources["card"] = "stale" if had in ("ok", "stale") else "unknown"
            reasons.append((("card",), f"{unread} (its reading of {_utc_text(kept)} kept)" if had in ("ok", "stale")
                            else unread))
            legacy += [dict(w) for w in before_items if w.get("source") == "card"] if had is not None else []
    # a legacy source an open typed wait converted (its from names a key of that source): the decision represents it
    converted = {_source_of(w["from"]) for w in waits if w.get("ended") is None and isinstance(w.get("from"), str)
                 and _source_of(w["from"], core) is not None}
    items = sorted(waits + [w for w in legacy if w["source"] not in converted], key=lambda w: w["id"])
    wait_coverage = _coverage(sources, reasons, read_at=read_at, kept=kept)
    lasting = {}
    if episode:   # the endings the next reading keeps (A1): those kept already, and lasting ones read now from ok sources
        asked = quick.get("question") if quick is not None else None
        for w in legacy:
            if w["id"] not in identity or w.get("ended") is None:
                continue
            if w["id"] in endings or (sources.get(w["source"]) == "ok" and w["ended"].get("why") in (
                    "resumed", "finished") and (w["source"] == "card" or not asked or wait_key(
                    core, "quick_state", int(episode["anchor"]), asked) != w["id"])):
                lasting[w["id"]] = w["ended"]
    memory = {"endings": {"anchor": int(episode["anchor"]), "ids": lasting}} if lasting else {}
    return {"waits": {**_envelope(items, wait_coverage, read_at), "program": ref, **memory},
            "milestones": _envelope(milestones, _coverage({"typed": sources["typed"]}, reasons, read_at=read_at,
                                                          kept=kept), read_at),
            "stop": stop}


def _source_of(key, core: str | None = None) -> str | None:
    """The source a legacy key names (quick_state or card), through the grammar's parser; None for a decision id, a
    malformed key, or (``core`` given) another program's key."""
    try:
        if wait_anchor(key) is None:
            return None
        found, source, _, _ = _key_parts(key)
    except (TypeError, ValueError):
        return None
    return source if core is None or found == str(core).upper() else None


def _kept_endings(memory, episode: dict | None) -> dict:
    """The lasting endings an earlier reading kept (``program_records``' index-time ``endings``) for the open
    ``episode``'s legacy keys: only while the card record's stop is still that episode (its anchor), only for ids in
    its identity and only positive endings; {} otherwise (no episode open, a stop that moved on, a restored record)."""
    if not episode or not isinstance(memory, dict) or memory.get("anchor") != episode.get("anchor"):
        return {}
    identity = set(episode.get("identity") or ())
    return {i: dict(e) for i, e in (memory.get("ids") if isinstance(memory.get("ids"), dict) else {}).items()
            if i in identity and isinstance(e, dict) and e.get("why") in ENDINGS}


# @beacon[
#   id=engine-meta@finish_records,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=U04 (06TT8A §6.4, §6.5): at view time, a program's records with the keeper's hand-in merged (a typed item wins its id; one ended and the other open is conflict on both, a problem in the view), Dan's own Seal ending every open wait finished whatever its coverage, a done status ending only the waits whose source reads ok (a paused view passes paused, so a pause ends no wait), the stop's ending derived only when every id of its identity ended by a positive record from an ok source, ended waits listed only while their episode lives, and each envelope's coverage and revision final. Pure; Meta._program_view is its one caller.,
# ]
def finish_records(records: dict, *, keeper, lifecycle: dict | None, status: str, read_at: float) -> dict:
    """``records`` with its three readings final (§6.4, §6.5). ``keeper``: None (no hand-in, or no Docket), the
    hand-in's list of waits, or the exception it raised; ``lifecycle`` and ``status`` the view's (the actual status:
    paused while a pause is in force); ``read_at`` the answer's (``records.read_at``, or a fresh read's). A row read
    before U04 (no readings yet) answers unknown, never an empty list one may trust."""
    if not isinstance(records, dict):
        return records
    unread = {"items": [], "coverage": {"state": "unknown", "since": read_at, "why": f"typed: {NOT_YET_READ}",
                                        "sources": {"typed": "unknown"}}}
    env = records["waits"] if isinstance(records.get("waits"), dict) else unread
    found = records["milestones"] if isinstance(records.get("milestones"), dict) else unread
    stop = records["stop"] if isinstance(records.get("stop"), dict) else None
    ref = env.get("program")
    items = [dict(w) for w in env.get("items") or () if isinstance(w, dict)]
    coverage = env.get("coverage") or unread["coverage"]
    sources, reasons = dict(coverage.get("sources") or {}), []
    if keeper is not None:
        handed = keeper if isinstance(keeper, list) else None
        if isinstance(keeper, BaseException) or handed is None or any(
                not isinstance(k, dict) or not isinstance(k.get("id") or k.get("decision"), str) for k in handed):
            sources["keeper"] = "unknown"
            reasons.append((("keeper",), f"its keeper hand-in failed ({type(keeper).__name__}: "
                                         f"{' '.join(str(keeper).split())[:100]})" if isinstance(keeper, BaseException)
                            else "its keeper hand-in did not answer a list of waits"))
        else:
            sources["keeper"] = "ok"
            typed = {w["id"]: w for w in items if w.get("source") == "typed"}
            clashes = []
            for k in handed:
                wid = k.get("id") or k.get("decision")
                item = {**{f: k.get(f) for f in WAIT_FIELDS}, "id": wid, "decision": k.get("decision") or wid,
                        "source": "keeper", "words": None}
                mine = typed.get(wid)
                if mine is None:
                    items.append(item)
                elif (mine.get("ended") is None) != (item.get("ended") is None):
                    said = [("open" if w.get("ended") is None else f"ended ({w['ended'].get('why')})") for w in (mine, item)]
                    clashes.append(f"{wid} is {said[0]} in the card record and {said[1]} in the keeper's hand-in")
            if clashes:
                sources["typed"] = sources["keeper"] = "conflict"
                reasons.append((("typed", "keeper"), "; ".join(clashes)))

    def ok(wait):
        return sources.get(wait.get("source")) == "ok"
    sealed = bool((lifecycle or {}).get("sealed"))
    if sealed:
        for wait in items:
            if wait.get("ended") is None:
                wait["ended"] = _ending(_num(lifecycle.get("sealed_at")), "finished", lifecycle.get("seal"))
    elif status == "done":
        card = records.get("card")
        at = _num((card or {}).get("at")) if card_verdict(card) == "done" else None
        at = at if at is not None else _num((records.get("quick") or {}).get("updated"))
        for wait in items:
            if wait.get("ended") is None and ok(wait):
                wait["ended"] = _ending(at, "finished", ref)
    living = stop is not None and stop.get("ended") is None
    identity = [i for i in (stop or {}).get("identity") or () if isinstance(i, str)] if living else []
    if living and identity:
        by_id = {w["id"]: w for w in items}
        by_from = {w["from"]: w for w in items if w.get("source") == "typed" and isinstance(w.get("from"), str)}
        endings = []
        for wid in identity:
            wait = by_id.get(wid) or by_from.get(wid)
            if wait is None or wait.get("ended") is None or not (sealed or ok(wait)):
                endings = None
                break
            endings.append(wait["ended"])
        if endings:
            latest = max(reversed(endings), key=lambda e: (_num(e.get("at")) is not None, _num(e.get("at")) or 0))
            why = "finished" if any(e.get("why") == "finished" for e in endings) else latest.get("why")
            stop = {**stop, "ended": _ending(latest.get("at"), why, latest.get("ref"))}
    listed = sorted((w for w in items if w.get("ended") is None or w["id"] in identity), key=lambda w: w["id"])
    kept = coverage.get("since") if coverage.get("state") == "stale" else None
    final = _coverage(sources, reasons, read_at=read_at, kept=kept)
    final["why"] = "; ".join(t for t in (coverage.get("why"), final["why"]) if t) or None
    found_coverage = found.get("coverage") or unread["coverage"]
    found_kept = found_coverage.get("since") if found_coverage.get("state") == "stale" else None
    found_final = {**found_coverage, "since": found_kept if found_coverage.get("state") == "stale" else read_at}
    return {**records, "waits": _envelope(listed, final, read_at),
            "milestones": _envelope([dict(m) for m in found.get("items") or () if isinstance(m, dict)], found_final,
                                    read_at),
            "stop": stop}


# @beacon[
#   id=engine-meta@open_waits,
#   slice_labels=opc-engine,opc-desk-delivery,
#   kind=ast,
#   comment=U04 (06TT8A §5, §6.7): THE rule every consumer uses for what a program waits on: the sorted ids of its open waits when records.waits' coverage reads ok, else None (unknown is never an empty set); typed_identity=True also answers None while a full program's card wait is open, or a quick program's halt that names no question (its key's hash -), neither of which has a typed identity (R1 of Z0UC6S; the Conductor's G3.1 ruling S7R6PC).,
# ]
def open_waits(records: dict | None, *, typed_identity: bool = False) -> tuple[str, ...] | None:
    """The sorted ids of the open waits when ``records["waits"]["coverage"]["state"] == "ok"``, else None; with
    ``typed_identity=True``, also None while any open wait is a full program's ``card`` wait (§6.3), or a quick program's
    halt that names no question (its key's hash ``-``: no question, no identity; ruling [ap:S7R6PC])."""
    envelope = records.get("waits") if isinstance(records, dict) else None
    if not isinstance(envelope, dict) or (envelope.get("coverage") or {}).get("state") != "ok":
        return None
    waiting = [w for w in envelope.get("items") or () if isinstance(w, dict) and w.get("ended") is None]
    if typed_identity and any(w.get("source") == "card" or (w.get("source") == "quick_state" and _source_of(w["id"])
                                                              and _key_parts(w["id"])[3] == "-") for w in waiting):
        return None
    return tuple(sorted({w["id"] for w in waiting}))


# @beacon[
#   id=engine-meta@milestone_verdict,
#   slice_labels=opc-engine,opc-desk-delivery,
#   kind=ast,
#   comment=U04 (06TT8A §6.8): THE milestone probe the Docket calls, never reimplements; pure over one ProgramView: unknown unless its milestones read ok (a milestone that cannot be read is never satisfied); candidates only typed items of that name (and on, when given; keeper items and prose never count); met by a complete, fresh match (at, record and source present, a revision when asked; at strictly after after, the same revision), the latest by at, the last appended among equals; else unknown while a candidate is incomplete; else unmet, or unmeetable once sealed or done.,
# ]
def milestone_verdict(view, *, name: str, on: str | None = None, after: float | None = None,
                      revision: int | None = None) -> dict:
    """``{"verdict": met | unmet | unmeetable | unknown, "item": the met item or None, "why": str}`` (§6.8). ``after``
    is the condition's newest revision or ruling time (the caller's): evidence must be strictly later. Never reads a
    clock, never writes, and never reads stale, unknown or conflict as satisfied or unmet."""
    records = getattr(view, "records", None)
    env = records.get("milestones") if isinstance(records, dict) else None
    state = (env.get("coverage") or {}).get("state") if isinstance(env, dict) else None
    if state != "ok":
        return {"verdict": "unknown", "item": None,
                "why": f"its milestones read {state or 'not_read'}: a milestone that cannot be read is never satisfied"}
    found = [m for m in env.get("items") or () if isinstance(m, dict) and m.get("source") == "typed"
             and m.get("name") == name and (on is None or m.get("on") == on)]

    def complete(m):
        return (_num(m.get("at")) is not None and bool(m.get("record")) and bool(m.get("source"))
                and (revision is None or m.get("revision") is not None))

    def fresh(m):
        return (after is None or m["at"] > after) and (revision is None or m.get("revision") == revision)
    met = [(n, m) for n, m in enumerate(found) if complete(m) and fresh(m)]
    if met:
        item = max(met, key=lambda pair: (pair[1]["at"], pair[0]))[1]
        return {"verdict": "met", "item": dict(item),
                "why": f"{name} recorded at {_utc_text(item['at'])} in {item['record']}"}
    if any(not complete(m) for m in found):
        return {"verdict": "unknown", "item": None,
                "why": f"a {name} item lacks its time, record or revision: incomplete evidence is never met"}
    over = bool((getattr(view, "lifecycle", None) or {}).get("sealed")) or getattr(view, "status", None) == "done"
    return {"verdict": "unmeetable" if over else "unmet", "item": None,
            "why": (f"no complete {name} evidence later than the condition" if found else f"no {name} evidence")
            + ("; the program is over, so none can arrive" if over else "")}


# @beacon[
#   id=engine-meta@rebuild_reading,
#   slice_labels=opc-engine,opc-desk-delivery,
#   kind=ast,
#   comment=U04 (06TT8A §6.9): the Docket rebuild's whole input from one ProgramView, pure: the program, its status, lifecycle and acting Conductor (acting_conductor), its stop, its waits as typed items only (never keeper items: the Docket never reads back its own store) beside the open legacy waits as unresolved evidence (never an empty set), its milestones' typed items, each with the envelope's coverage, revision and read_at, and the view's coverage and version. It reads; it never sends, starts, tells or replays.,
# ]
def rebuild_reading(view) -> dict:
    """The rebuild consumption contract (§6.9). Called on ``meta.program(p, fresh=True)``: a typed write made after
    that read's card read is seen on the next read (one pass of lag)."""
    records = getattr(view, "records", None)
    records = records if isinstance(records, dict) else None
    conductor, why = acting_conductor(view)

    def typed(env):
        return [dict(i) for i in env.get("items") or () if isinstance(i, dict) and i.get("source") == "typed"]

    def envelope(env, **more):
        if not isinstance(env, dict):
            return None
        return {"items": typed(env), **more, "coverage": env.get("coverage"), "revision": env.get("revision"),
                "read_at": env.get("read_at")}
    waits = (records or {}).get("waits")
    legacy = [dict(i) for i in (waits or {}).get("items") or () if isinstance(i, dict) and i.get("decision") is None
              and i.get("ended") is None] if isinstance(waits, dict) else []
    return {"program": view.handle, "status": view.status, "lifecycle": view.lifecycle, "conductor": conductor,
            "conductor_why": why, "stop": records.get("stop") if records else None,
            "waits": envelope(waits, legacy=legacy) if records else None,
            "milestones": envelope(records.get("milestones")) if records else None,
            "coverage": view.coverage, "version": view.version}


def is_manager(session: dict) -> bool:
    """The one Manager test (``oc_running.is_manager_session``, kept as the authority behind ``place``); an Antigravity
    session is never a Manager (Neon Piece 1: no Manager runs on a native seat)."""
    from oc_running import is_manager_session
    if isinstance(session, dict) and "antigravity" in (session.get("backend"), metadata(session).get("backend")):
        return False
    return is_manager_session(session)


PLACES = ("PROGRAM", "MANAGER", "SUB_SESSION", "FORK", "FORKLIFT", "QUICK_JOB", "INBOX", "ALLOCATOR", "BOOM", "WARM",
          "UNPLACED")


def place(session: dict, owner: Owner, holds: str | None = None) -> str:
    """Where a session sits (§3 ``place``): a standing tenure first (INBOX · ALLOCATOR, from ``seats.holder()``), a
    genuine Manager, a warm base, a program's member, a Manager's fork, forklift or sub-session, its quick job, else
    UNPLACED. Pure over the session, its owner (the ladder's) and the role it holds."""
    md = metadata(session)
    if holds in ("inbox", "allocator"):
        return holds.upper()
    if is_manager(session):
        return "MANAGER"
    if md.get("kind") == "warm":
        return "WARM"
    if owner.kind == "program":
        return "PROGRAM"
    if owner.kind in ("manager", "manager-label"):
        if md.get("kind") == "fork" or has_trait(md.get("kind"), "is_fork") or md.get("fork") or md.get("forked_from"):
            return "FORKLIFT" if md.get("quick") else "FORK"
        if session.get("parentID"):
            return "SUB_SESSION"
        return "QUICK_JOB"
    if is_boom_session(session):
        return "BOOM"
    return "UNPLACED"
