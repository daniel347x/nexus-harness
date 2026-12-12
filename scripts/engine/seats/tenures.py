"""Tenures and the one numbering (spec [ap:D0GOY0] §11.4, §14.1 step 2, §14.3; W4-A [ap:97I8G7] §6.1).

A tenure is one holder's stretch of a role or of a program Conductorship, from its start to its end, with one number
and one page. Table ``seats_tenures`` (Migration #3): scope · role · number · sub_ordinal · title · session ·
backend · page · dock_ap · record_dock_uuid · state · started_at · ended_at · ending · successor_of · agent ·
legacy_title · source · version · report_ap · briefs_json · authority · entry_action · human_present · model · variant.
A standing role is ``scope = ''``; a program's Conductor is ``scope = 'program:[ap:P]'``, role ``conductor``. Openness
is ``state = 'open'``, never a timestamp; a partial unique index keeps root holders single while primary sub-sessions
coexist. Only unattached Workflowy-adopted primary sub-sessions may have no session or backend.

- ``holder(scope='')``: the role's open tenure, or None.
- ``holds(role, session, scope='')``: whether a session holds it now, and the refusal line a retired holder's verbs print.
- ``bind``: the one transactional writer of a holder. Compare-and-set on tenure ``expect`` and ``expect_session``;
  the number is assigned here and nowhere else (one past the highest the role has had); a held role's title is written
  from it (Inbox-037); an adopted or elected role keeps the title the caller read (Manager-Session-341). A program
  Conductor's handover notice is committed in the same transaction through the injected ``mail_send(tx=…)``.
- ``end``: close the open tenure (``ending`` says how), compare-and-set on ``expect``/``expect_session``.
- ``set_report``: attach or clear a tenure's Report Anchor Point under ``version`` CAS, idempotent on a matching value.

``hand_over`` and ``stand_down`` are the standing-role wrappers over ``bind``/``end``. ``handover.py`` adds the prepare
and tell steps; ``address.py`` resolves addresses; ``migrate.py`` moves today's registries. The migration of live roots
and archives is ``tenures_backfill.py``'s (W4-A P2).
"""
from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass
import json
import re
import sqlite3
import time

from ..store import Store
from .roles import Roles

SCHEMA_NAME = "seats.tenures"
SCHEMA = (
    # 1 · the legacy shape: at most one open per role, found by session and by page
    ("CREATE TABLE seats_tenures(role TEXT NOT NULL, number INTEGER NOT NULL, title TEXT NOT NULL, "
     "session TEXT NOT NULL, backend TEXT NOT NULL, page TEXT, started_at REAL NOT NULL, ended_at REAL, ending TEXT, "
     "successor_of INTEGER, agent TEXT, legacy_title TEXT, PRIMARY KEY(role, number))",
     "CREATE UNIQUE INDEX seats_tenures_open ON seats_tenures(role) WHERE ended_at IS NULL",
     "CREATE INDEX seats_tenures_session ON seats_tenures(session)",
     "CREATE INDEX seats_tenures_page ON seats_tenures(page)"),
    # 2 · W4-A: one tenure table for program Conductors and standing roles, rebuilt atomically and preserving every
    # standing row; openness becomes state='open', at most one per (scope, role).
    ("CREATE TABLE seats_tenures_new ("
     "scope TEXT NOT NULL DEFAULT '', "
     "role TEXT NOT NULL, "
     "number INTEGER NOT NULL CHECK(number >= 1), "
     "sub_ordinal TEXT NOT NULL DEFAULT '' "
     "CHECK(sub_ordinal = '' OR (length(sub_ordinal) = 1 AND sub_ordinal GLOB '[a-z]')), "
     "title TEXT NOT NULL, "
     "session TEXT NOT NULL, "
     "backend TEXT NOT NULL CHECK(backend IN ('claude', 'opencode', 'antigravity')), "
     "page TEXT, "
     "dock_ap TEXT NULL CHECK(dock_ap IS NULL OR dock_ap LIKE '[ap:%'), "
     "record_dock_uuid TEXT NULL, "
     "state TEXT NOT NULL CHECK(state IN ('open', 'ended')), "
     "started_at REAL NULL, "
     "ended_at REAL NULL, "
     "ending TEXT NULL CHECK(ending IS NULL OR ending IN ("
     "'handover', 'handed_over', 'recovered', 'stood_down', 'adopted', "
     "'superseded', 'sealed', 'ended', 'unknown_backfill')), "
     "successor_of INTEGER NULL, "
     "agent TEXT NULL, "
     "legacy_title TEXT NULL, "
     "source TEXT NOT NULL DEFAULT 'handover' "
     "CHECK(source IN ('launch', 'handover', 'workflowy_adopted', 'backfill')), "
     "version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1), "
     "report_ap TEXT NULL CHECK("
     "report_ap IS NULL OR ("
     "substr(report_ap, 1, 4) = '[ap:' "
     "AND substr(report_ap, -1, 1) = ']' "
     "AND length(report_ap) >= 6 "
     "AND substr(report_ap, 5, length(report_ap) - 5) NOT GLOB '*[^A-Za-z0-9]*')), "
     "briefs_json TEXT NOT NULL DEFAULT '[]' "
     "CHECK(json_valid(briefs_json) AND json_type(briefs_json) = 'array'), "
     "authority TEXT NULL, "
     "entry_action TEXT NULL CHECK(entry_action IS NULL OR length(trim(entry_action)) > 0), "
     "human_present INTEGER NULL CHECK(human_present IS NULL OR human_present IN (0, 1)), "
     "model TEXT NULL, "
     "variant TEXT NULL, "
     "PRIMARY KEY(scope, role, number, sub_ordinal))",
     "INSERT INTO seats_tenures_new(scope, role, number, sub_ordinal, title, session, backend, page, state, "
     "started_at, ended_at, ending, successor_of, agent, legacy_title, source, version, briefs_json) "
     "SELECT '', role, number, '', title, session, backend, page, "
     "CASE WHEN ended_at IS NULL THEN 'open' ELSE 'ended' END, "
     "started_at, ended_at, ending, successor_of, agent, legacy_title, 'handover', 1, '[]' FROM seats_tenures",
     "DROP TABLE seats_tenures",
     "ALTER TABLE seats_tenures_new RENAME TO seats_tenures",
     "CREATE UNIQUE INDEX seats_tenures_open ON seats_tenures(scope, role) WHERE state = 'open'",
     "CREATE INDEX seats_tenures_session ON seats_tenures(session)",
     "CREATE INDEX seats_tenures_page ON seats_tenures(page) WHERE page IS NOT NULL",
     "CREATE INDEX seats_tenures_scope_role ON seats_tenures(scope, role, number DESC, sub_ordinal DESC)"),
    # 3 · concurrent primary sub-sessions, including open Workflowy pages with no conversation yet.
    ("CREATE TABLE seats_tenures_new ("
     "scope TEXT NOT NULL DEFAULT '', "
     "role TEXT NOT NULL, "
     "number INTEGER NOT NULL CHECK(number >= 1), "
     "sub_ordinal TEXT NOT NULL DEFAULT '' "
     "CHECK(sub_ordinal = '' OR (length(sub_ordinal) = 1 AND sub_ordinal GLOB '[a-z]')), "
     "title TEXT NOT NULL, "
     "session TEXT NULL, "
     "backend TEXT NULL CHECK(backend IS NULL OR backend IN ('claude', 'opencode', 'antigravity')), "
     "page TEXT, "
     "dock_ap TEXT NULL CHECK(dock_ap IS NULL OR dock_ap LIKE '[ap:%'), "
     "record_dock_uuid TEXT NULL, "
     "state TEXT NOT NULL CHECK(state IN ('open', 'ended')), "
     "started_at REAL NULL, "
     "ended_at REAL NULL, "
     "ending TEXT NULL CHECK(ending IS NULL OR ending IN ("
     "'handover', 'handed_over', 'recovered', 'stood_down', 'adopted', "
     "'superseded', 'sealed', 'ended', 'unknown_backfill')), "
     "successor_of INTEGER NULL, "
     "agent TEXT NULL, "
     "legacy_title TEXT NULL, "
     "source TEXT NOT NULL DEFAULT 'handover' "
     "CHECK(source IN ('launch', 'handover', 'workflowy_adopted', 'backfill')), "
     "version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1), "
     "report_ap TEXT NULL CHECK("
     "report_ap IS NULL OR ("
     "substr(report_ap, 1, 4) = '[ap:' "
     "AND substr(report_ap, -1, 1) = ']' "
     "AND length(report_ap) >= 6 "
     "AND substr(report_ap, 5, length(report_ap) - 5) NOT GLOB '*[^A-Za-z0-9]*')), "
     "briefs_json TEXT NOT NULL DEFAULT '[]' "
     "CHECK(json_valid(briefs_json) AND json_type(briefs_json) = 'array'), "
     "authority TEXT NULL, "
     "entry_action TEXT NULL CHECK(entry_action IS NULL OR length(trim(entry_action)) > 0), "
     "human_present INTEGER NULL CHECK(human_present IS NULL OR human_present IN (0, 1)), "
     "model TEXT NULL, "
     "variant TEXT NULL, "
     "PRIMARY KEY(scope, role, number, sub_ordinal), "
     "CHECK((session IS NOT NULL AND backend IS NOT NULL) "
     "OR (scope = '' AND role = 'primary' AND sub_ordinal != '' "
     "AND source = 'workflowy_adopted' AND session IS NULL AND backend IS NULL)))",
     "INSERT INTO seats_tenures_new SELECT * FROM seats_tenures",
     "DROP INDEX IF EXISTS seats_tenures_open",
     "DROP TABLE seats_tenures",
     "ALTER TABLE seats_tenures_new RENAME TO seats_tenures",
     "CREATE UNIQUE INDEX seats_tenures_open_single ON seats_tenures(scope, role) "
     "WHERE state = 'open' AND (scope != '' OR role != 'primary' OR sub_ordinal = '')",
     "CREATE INDEX seats_tenures_session ON seats_tenures(session)",
     "CREATE INDEX seats_tenures_page ON seats_tenures(page) WHERE page IS NOT NULL",
     "CREATE INDEX seats_tenures_scope_role ON seats_tenures(scope, role, number DESC, sub_ordinal DESC)",
     "CREATE TABLE IF NOT EXISTS seats_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at REAL NOT NULL)"),
)
ENDINGS = ("handover", "handed_over", "recovered", "stood_down", "adopted", "superseded", "sealed", "ended",
           "unknown_backfill")
HANDOVER_ENDINGS = ("handover", "handed_over", "recovered", "adopted")   # how a hand_over ends the open tenure
SOURCES = ("launch", "handover", "workflowy_adopted", "backfill")
_PROGRAM_SCOPE = re.compile(r"program:\[ap:[A-Za-z0-9]{2,}\]")
_SUB_ORDINAL = re.compile(r"[a-z]")
_DOCK_AP = re.compile(r"\[ap:([A-Za-z0-9]{2,})\]", re.I)
_DOCK_CORE = re.compile(r"[A-Za-z0-9]{2,}")
_REPORT_AP = re.compile(r"\[ap:([A-Za-z0-9]{2,})\]", re.I)
_PRIMARY_DOCK_RE = re.compile(r"^\s*(?:\[ap:[A-Z0-9]+\]\s*)?Manager-Session-(\d{1,4})(?!\d)", re.I)
_UNSET = object()


class TenureError(RuntimeError):
    """A tenure write failed loudly; nothing changed."""


class TenureNotFound(TenureError, LookupError):
    """No tenure answers the read (or a compare-and-set target is gone)."""


class TenureConflict(TenureError):
    """A compare-and-set found another value: someone else wrote first; nothing changed."""


class HandoverConflict(TenureConflict):
    """``hand_over(expect=N)`` found another tenure open: someone else handed the role over first; nothing changed."""


@dataclass(frozen=True)
class Tenure:
    scope: str
    role: str
    number: int
    sub_ordinal: str
    title: str
    session: str | None
    backend: str | None
    page: str | None
    dock_ap: str | None
    record_dock_uuid: str | None
    state: str
    started_at: float | None = None
    ended_at: float | None = None
    ending: str | None = None
    successor_of: int | None = None
    agent: str | None = None
    legacy_title: str | None = None
    source: str = "handover"
    version: int = 1
    report_ap: str | None = None
    briefs: tuple[str, ...] = ()
    authority: str | None = None
    entry_action: str | None = None
    human_present: bool | None = None
    model: str | None = None
    variant: str | None = None

    @property
    def open(self) -> bool:
        """Openness is the explicit state, never a timestamp (§6.1)."""
        return self.state == "open"

    def to_dict(self) -> dict:
        """The complete 26-field tenure payload (``briefs`` as a JSON-ready list)."""
        return {"scope": self.scope, "role": self.role, "number": self.number,
                "sub_ordinal": self.sub_ordinal, "title": self.title, "session": self.session,
                "backend": self.backend, "page": self.page, "dock_ap": self.dock_ap,
                "record_dock_uuid": self.record_dock_uuid, "state": self.state,
                "started_at": self.started_at, "ended_at": self.ended_at, "ending": self.ending,
                "successor_of": self.successor_of, "agent": self.agent, "legacy_title": self.legacy_title,
                "source": self.source, "version": self.version, "report_ap": self.report_ap,
                "briefs": list(self.briefs), "authority": self.authority, "entry_action": self.entry_action,
                "human_present": self.human_present, "model": self.model, "variant": self.variant}


@dataclass(frozen=True)
class Hold:
    """Whether ``session`` holds a tenure now: ``ok``; else ``refusal``, the one line its verbs print (§14.3)."""
    scope: str
    role: str
    session: str
    tenure: Tenure | None    # this session's latest tenure of the role or program, open or ended
    current: Tenure | None   # the scope's open tenure now

    @property
    def ok(self) -> bool:
        return (self.current is not None and self.current.open and self.current.session is not None
                and self.current.session == self.session)

    @property
    def refusal(self) -> str | None:
        if self.ok:
            return None
        if self.scope.startswith("program:"):
            program = self.scope[len("program:"):]
            now = (f"Conductor -{self.current.number:03d} holds {program}" if self.current
                   else f"nobody holds {program}")
        else:
            now = f"{self.current.title} holds the {self.role}" if self.current else f"nobody holds the {self.role}"
        if self.tenure is not None:
            return f"You are retired: {now}; end your turn."
        return f"You do not hold the {self.role} ({now}); nothing changed."


def backend_of(session: str) -> str:
    """The runtime of an explicit holder id; classification alone grants no tenure or Manager authority."""
    if isinstance(session, str) and session.startswith("cc-") and len(session) > 3:
        return "claude"
    if isinstance(session, str) and session.startswith("ses_") and len(session) > 4:
        return "opencode"
    if isinstance(session, str) and session.startswith("agy-") and len(session) > 4:
        return "antigravity"
    raise ValueError(f"{session!r} is not an exact session id (cc-…, ses_… or agy-…)")


def ensure(store: Store) -> None:
    store.schema(SCHEMA_NAME, SCHEMA)
    align_primary_ordinals(store)


def _primary_dock_ordinal(title: str | None) -> int | None:
    """The positive root Dock number in a historical primary title, without importing CLI code."""
    match = _PRIMARY_DOCK_RE.match(title or "")
    number = int(match.group(1)) if match else 0
    return number if number >= 1 else None


# @beacon[
#   id=engine-seats@align_primary_ordinals,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=Align historical root primary numbers to their Dock titles once under a seats_meta latch: prefer the open duplicate then the highest old number, relocate losing history without collisions, remap in two phases and rewire every primary successor_of in one seats transaction; never write engine_schema.,
# ]
def align_primary_ordinals(store: Store) -> None:
    """Align root primary ordinals and successor links atomically, retaining every historical row."""
    key = "primary_ordinals_aligned_v1"
    if store.read("SELECT 1 FROM seats_meta WHERE key=?", (key,)):
        return
    with store.write("seats") as tx:
        if tx.execute("SELECT 1 FROM seats_meta WHERE key=?", (key,)).fetchone():
            return
        rows = tx.execute("SELECT * FROM seats_tenures WHERE scope='' AND role='primary' "
                          "AND sub_ordinal='' ORDER BY number ASC").fetchall()
        groups: dict[int, list] = {}
        for row in rows:
            canonical = _primary_dock_ordinal(row["title"])
            if canonical is not None:
                groups.setdefault(canonical, []).append(row)
        assigned: dict[int, int] = {}
        duplicates = set()
        for canonical, group in groups.items():
            winner = max(group, key=lambda r: (r["state"] == "open", r["number"]))
            assigned[winner["number"]] = canonical
            duplicates.update(r["number"] for r in group if r["number"] != winner["number"])
        existing = {r["number"] for r in tx.execute(
            "SELECT number FROM seats_tenures WHERE scope='' AND role='primary'").fetchall()}
        claimed = set(assigned.values())
        reserved = existing | claimed
        # Fill unused positive gaps rather than parking history above the current Dock sequence.
        spare = 1
        for row in rows:
            old = row["number"]
            if old in assigned:
                continue
            if old not in duplicates and old not in claimed:
                assigned[old] = old
                claimed.add(old)
                continue
            while spare in reserved:
                spare += 1
            assigned[old] = spare
            reserved.add(spare)
            claimed.add(spare)
            spare += 1
        for old in duplicates:
            tx.execute("UPDATE seats_tenures SET legacy_title=COALESCE(legacy_title, title) "
                       "WHERE scope='' AND role='primary' AND number=? AND sub_ordinal=''", (old,))
        old_to_new = {old: new for old, new in assigned.items() if old != new}
        # Ordinarily +1,000,000; also keep unusual pre-existing high ordinals clear of the temporary keys.
        offset = max(1_000_000, max(existing | claimed, default=0) + 1)
        for old in old_to_new:
            tx.execute("UPDATE seats_tenures SET number=? WHERE scope='' AND role='primary' "
                       "AND number=? AND sub_ordinal=''", (old + offset, old))
        for old, new in old_to_new.items():
            tx.execute("UPDATE seats_tenures SET number=? WHERE scope='' AND role='primary' "
                       "AND number=? AND sub_ordinal=''", (new, old + offset))
        links = tx.execute("SELECT number, sub_ordinal, successor_of FROM seats_tenures "
                           "WHERE scope='' AND role='primary'").fetchall()
        for row in links:
            if row["successor_of"] in old_to_new:
                tx.execute("UPDATE seats_tenures SET successor_of=? WHERE scope='' AND role='primary' "
                           "AND number=? AND sub_ordinal=?",
                           (old_to_new[row["successor_of"]], row["number"], row["sub_ordinal"]))
        tx.execute("INSERT OR REPLACE INTO seats_meta(key, value, updated_at) VALUES (?, '1', ?)",
                   (key, time.time()))


# ---------------------------------------------------------------------------------------------- normalization

def _canon_scope(scope) -> str:
    """A scope is ``''`` or one canonical ``program:[ap:CORE]``; anything else is refused before any SQL."""
    scope = "" if scope is None else str(scope).strip()
    if scope == "":
        return ""
    if not _PROGRAM_SCOPE.fullmatch(scope):
        raise ValueError(f"invalid tenure scope: {scope!r}")
    return f"program:[ap:{scope[len('program:[ap:'):-1].upper()}]"


def _norm_scope_role(roles: Roles, scope, role) -> tuple[str, str, object | None]:
    """The canonical ``(scope, role)`` and, for a standing role, its declaration; a program scope is a Conductor's."""
    canon = _canon_scope(scope)
    if canon == "":
        return "", role, roles.role(role)
    if role != "conductor":
        raise ValueError(f"program scope requires role='conductor', not {role!r}")
    return canon, "conductor", None


def _program_from_scope(scope: str) -> str | None:
    """The program handle of a canonical ``program:[ap:CORE]`` scope, else None (a standing role)."""
    if isinstance(scope, str) and scope.startswith("program:"):
        prog = scope[len("program:"):]
        return prog if prog else None
    return None


def _norm_sub_ordinal(value) -> str:
    if value in (None, ""):
        return ""
    if not isinstance(value, str) or not _SUB_ORDINAL.fullmatch(value):
        raise ValueError(f"sub_ordinal is one lower-case letter or empty, not {value!r}")
    return value


def _norm_dock_ap(value) -> str | None:
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise ValueError(f"dock_ap is an Anchor Point handle or its core, not {value!r}")
    text = value.strip()
    match = _DOCK_AP.fullmatch(text)
    if match:
        return f"[ap:{match.group(1).upper()}]"
    if _DOCK_CORE.fullmatch(text):
        return f"[ap:{text.upper()}]"
    raise ValueError(f"dock_ap is an Anchor Point handle or its core, not {value!r}")


def _norm_report_ap(value) -> str | None:
    if value is None:
        return None
    match = _REPORT_AP.fullmatch(value) if isinstance(value, str) else None
    if not match:
        raise ValueError(f"report_ap is an Anchor Point handle such as [ap:CORE], not {value!r}")
    return f"[ap:{match.group(1).upper()}]"


def _norm_briefs(briefs) -> tuple[str, ...]:
    if briefs is None:
        return ()
    if isinstance(briefs, str):
        text = briefs.strip()
        if not text:
            raise ValueError("a brief is a non-empty string")
        return (text,)
    if not isinstance(briefs, (list, tuple)):
        raise ValueError(f"briefs are a list or tuple of non-empty strings, not {type(briefs).__name__}")
    found = []
    for brief in briefs:
        if not isinstance(brief, str) or not brief.strip():
            raise ValueError("each brief is a non-empty string")
        found.append(brief.strip())
    return tuple(found)


def _norm_entry_action(value) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"entry_action is a non-empty string or None, not {value!r}")
    return value.strip()


def _norm_human_present(value) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return 1 if value else 0
    if value in (0, 1):
        return int(value)
    raise ValueError(f"human_present is a bool, 0, 1 or None, not {value!r}")


def _check_number(value, *, what: str, minimum: int) -> None:
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{what} is an integer of at least {minimum}, or None")


# ---------------------------------------------------------------------------------------------- reads

# @beacon[
#   id=engine-seats@holder,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The scope's open root tenure by state='open' and sub_ordinal='': primary sub-sessions never become role holders; '' names a standing role and program:[ap:P] a Conductor tenure, with undeclared standing roles refused.,
# ]
def holder(store: Store, roles: Roles, role: str, *, scope: str = "") -> Tenure | None:
    """The open root tenure of a declared standing role or program Conductor, never a primary sub-session."""
    canon, role, _decl = _norm_scope_role(roles, scope, role)
    if not getattr(store, "read_only", False):
        ensure(store)
    rows = store.read("SELECT * FROM seats_tenures WHERE scope=? AND role=? AND state='open' AND sub_ordinal=''",
                      (canon, role))
    return _tenure(rows[0]) if rows else None


def get(store: Store, scope: str, role: str, number: int, *, sub_ordinal: str = "") -> Tenure | None:
    """One tenure by its exact key, open or ended, or None."""
    canon = _canon_scope(scope)
    sub = _norm_sub_ordinal(sub_ordinal)
    if not getattr(store, "read_only", False):
        ensure(store)
    rows = store.read("SELECT * FROM seats_tenures WHERE scope=? AND role=? AND number=? AND sub_ordinal=?",
                      (canon, role, number, sub))
    return _tenure(rows[0]) if rows else None


def history(store: Store, scope: str, *, role: str | None = None) -> list[Tenure]:
    """Every tenure of a scope (or of one role in it), newest number first."""
    canon = _canon_scope(scope)
    if not getattr(store, "read_only", False):
        ensure(store)
    if role is None:
        rows = store.read("SELECT * FROM seats_tenures WHERE scope=? ORDER BY number DESC, sub_ordinal DESC",
                          (canon,))
    else:
        rows = store.read("SELECT * FROM seats_tenures WHERE scope=? AND role=? "
                          "ORDER BY number DESC, sub_ordinal DESC", (canon, role))
    return [_tenure(row) for row in rows]


# @beacon[
#   id=engine-seats@holds,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=Read the session's latest root tenure and the scope's current root holder in one statement; primary sub-sessions confer no role authority, and Hold.ok requires a non-null matching session before any holder verb may proceed.,
# ]
def holds(store: Store, roles: Roles, role: str, session: str, *, scope: str = "") -> Hold:
    """The session's root standing and the scope's open root holder, excluding primary sub-sessions."""
    canon, role, _decl = _norm_scope_role(roles, scope, role)
    if not getattr(store, "read_only", False):
        ensure(store)
    rows = store.read(   # one statement, so both answers come from one snapshot
        "SELECT 'mine' AS which, * FROM (SELECT * FROM seats_tenures WHERE scope=? AND role=? AND session=? "
        "AND sub_ordinal='' "
        "ORDER BY (state = 'open') DESC, number DESC, sub_ordinal DESC LIMIT 1) UNION ALL "
        "SELECT 'now' AS which, * FROM seats_tenures WHERE scope=? AND role=? AND state='open' AND sub_ordinal=''",
        (canon, role, session, canon, role))
    found = {row["which"]: _tenure(row) for row in rows}
    return Hold(canon, role, session, found.get("mine"), found.get("now"))


# ---------------------------------------------------------------------------------------------- writes

# @beacon[
#   id=engine-seats@tenures_bind,
#   slice_labels=opc-engine,opc-program-core,opc-addressing,
#   kind=ast,
#   comment=One transactional writer for root handovers and independent primary sub-sessions: adopted root numbers advance even with the same session, same-Dock refresh or replacement is idempotent, older sub-session upserts never retire siblings, nullable identities stay strict, and replacement or program tenure events commit atomically.,
# ]
def bind(store: Store, roles: Roles, *, scope: str, role: str, to: str | None = None, number: int | None = None,
         sub_ordinal: str = "", title: str | None = None, page: str | None = None, dock_ap: str | None = None,
         record_dock_uuid: str | None = None, agent: str | None = None, expect: int | None = None,
         expect_session: str | None = None, ending: str = "handed_over", source: str = "launch",
         report_ap: str | None = None, briefs: tuple[str, ...] | list[str] = (), authority: str | None = None,
         entry_action: str | None = None, human_present: bool | None = None, model: str | None = None,
         variant: str | None = None, now: float | None = None, tx=None, mail_send=None,
         handover_notice: str | None = None) -> Tenure:
    """Reconcile independent sub-sessions or root adoption, including a forward Dock with an unchanged session."""
    canon, role, decl = _norm_scope_role(roles, scope, role)
    norm_sub = _norm_sub_ordinal(sub_ordinal)
    if to is None:
        if not (canon == "" and role == "primary" and norm_sub != ""
                and source in ("workflowy_adopted", "backfill")):
            raise ValueError("to is required")
        backend = None
    else:
        backend = backend_of(to)
    if norm_sub and not (canon == "" and role == "primary"
                         and source in ("workflowy_adopted", "backfill") and number is not None):
        raise ValueError("a primary sub-session requires an explicit number and adopted or backfill source")
    if canon == "" and decl.how != "adopted":
        # Dan's 12-07 exclusion: every standing role except the adopted primary Manager stays non-Neon.
        from background_seat_policy import check_launch
        check_launch(agent=agent, model="antigravity/neon" if backend == "antigravity" else None,
                     standing_role=role)
    if ending not in ENDINGS:
        raise ValueError(f"ending is one of {', '.join(ENDINGS)}, not {ending!r}")
    if source not in SOURCES:
        raise ValueError(f"source is one of {', '.join(SOURCES)}, not {source!r}")
    norm_dock = _norm_dock_ap(dock_ap)
    norm_report = _norm_report_ap(report_ap)
    norm_briefs = _norm_briefs(briefs)
    norm_action = _norm_entry_action(entry_action)
    norm_human = _norm_human_present(human_present)
    _check_number(expect, what="expect", minimum=0)
    _check_number(number, what="number", minimum=1)
    if canon == "":
        if decl.how == "held":
            if title is not None:
                raise ValueError(f"{role}'s title is written from its number ({decl.title}-NNN); it is never supplied")
        elif not (isinstance(title, str) and title.strip()):
            raise ValueError(f"{role} is {decl.how}: its tenure's title comes from the caller's reading "
                             "(e.g. Manager-Session-341)")
    elif title is not None and not isinstance(title, str):
        raise ValueError("title is a string or None")
    if tx is None:
        ensure(store)
        if canon.startswith("program:") and mail_send is not None and handover_notice:
            context = store.write(("seats", "msg"))
        else:
            context = store.write("seats")
    else:
        context = nullcontext(tx)
    with context as cur_tx:
        if norm_sub:
            existing = cur_tx.execute("SELECT * FROM seats_tenures WHERE scope='' AND role='primary' "
                                      "AND number=? AND sub_ordinal=?", (number, norm_sub)).fetchone()
            final_title = title.strip()
            fields = (to, backend, final_title, page, norm_dock, record_dock_uuid)
            if existing is not None:
                if existing["state"] == "open" and fields == tuple(existing[k] for k in (
                        "session", "backend", "title", "page", "dock_ap", "record_dock_uuid")):
                    return _tenure(existing)
                cur_tx.execute(
                    "UPDATE seats_tenures SET state='open', ended_at=NULL, ending=NULL, session=?, backend=?, "
                    "title=?, page=?, dock_ap=?, record_dock_uuid=?, version=version+1 "
                    "WHERE scope='' AND role='primary' AND number=? AND sub_ordinal=?",
                    (*fields, number, norm_sub))
                if existing["session"] is not None and existing["session"] != to:
                    at = time.time() if now is None else now
                    cur_tx.event("tenure.changed", at=at, program=None, session=to,
                                 subject=f"primary:{number}-{norm_sub}", scope="", role="primary", number=number,
                                 sub_ordinal=norm_sub, action="session_replaced", previous_session=existing["session"],
                                 previous_backend=existing["backend"], ending=ending)
                return _tenure(cur_tx.execute("SELECT * FROM seats_tenures WHERE scope='' AND role='primary' "
                                             "AND number=? AND sub_ordinal=?", (number, norm_sub)).fetchone())
            current, max_num = None, 0
        else:
            current = cur_tx.execute(
                "SELECT * FROM seats_tenures WHERE scope=? AND role=? AND state='open' AND sub_ordinal=''",
                (canon, role)).fetchone()
            max_num = cur_tx.execute(
                "SELECT COALESCE(MAX(number), 0) FROM seats_tenures WHERE scope=? AND role=? AND sub_ordinal=''",
                (canon, role)).fetchone()[0]
        found = current["number"] if current else 0
        if expect is not None and found != expect:
            held = f"{current['title']} ({current['session']})" if current else "no holder"
            raise HandoverConflict(f"{role}: expected tenure {expect or 'none'} open, found {held}; nothing changed")
        if expect_session is not None and (current["session"] if current else None) != expect_session:
            now_held = current["session"] if current else "no holder"
            raise TenureConflict(f"{role}: expected session {expect_session!r} open, found {now_held}; "
                                 "nothing changed")
        if not norm_sub and source == "workflowy_adopted":
            primary = canon == "" and role == "primary"
            if number is None or number < max_num or (not primary and number == max_num):
                raise TenureConflict(f"cannot adopt number {number} at max {max_num} for {canon or role}")
            if primary and number == max_num and current is not None and current["number"] == number:
                fields = (title.strip(), page, norm_dock, record_dock_uuid)
                same_session = current["session"] == to
                if same_session and fields == tuple(current[k] for k in (
                        "title", "page", "dock_ap", "record_dock_uuid")):
                    return _tenure(current)
                changed = cur_tx.execute(
                    "UPDATE seats_tenures SET session=?, backend=?, title=?, page=?, dock_ap=?, record_dock_uuid=?, "
                    "version=version+1 WHERE scope=? AND role=? AND number=? AND sub_ordinal='' AND version=?",
                    (to, backend, *fields, canon, role, number, current["version"]))
                if changed.rowcount != 1:
                    raise TenureConflict(f"{role}: tenure {number} changed during adoption")
                if not same_session:
                    at = time.time() if now is None else now
                    cur_tx.event("tenure.changed", at=at, program=None, session=to, subject=f"primary:{number}",
                                 scope="", role="primary", number=number, sub_ordinal="", action="session_replaced",
                                 previous_session=current["session"], previous_backend=current["backend"],
                                 ending=ending)
                return _tenure(cur_tx.execute(
                    "SELECT * FROM seats_tenures WHERE scope='' AND role='primary' AND number=? AND sub_ordinal=''",
                    (number,)).fetchone())
        assigned = (max_num + 1) if number is None else number
        if (current is not None and current["session"] == to and current["sub_ordinal"] == norm_sub
                and not (canon == "" and role == "primary" and source == "workflowy_adopted")):
            raise ValueError(f"{to} already holds the {role} ({current['title']}); nothing changed")
        if title is not None and title.strip():
            final_title = title.strip()
        elif canon == "" and decl.how == "held":
            final_title = f"{decl.title}-{assigned:03d}"
        else:
            final_title = f"Conductor -{assigned:03d}" + (f"-{norm_sub}" if norm_sub else "")
        at = time.time() if now is None else now
        if current is not None:
            closed = cur_tx.execute(
                "UPDATE seats_tenures SET state='ended', ended_at=?, ending=?, version=version+1 "
                "WHERE scope=? AND role=? AND number=? AND sub_ordinal=? AND version=?",
                (at, ending, canon, role, current["number"], current["sub_ordinal"], current["version"]))
            if closed.rowcount != 1:
                raise TenureConflict(f"{role}: concurrent modification while closing {current['number']}; "
                                     "nothing changed")
        try:
            cur_tx.execute(
                "INSERT INTO seats_tenures(scope, role, number, sub_ordinal, title, session, backend, page, dock_ap, "
                "record_dock_uuid, state, started_at, ended_at, ending, successor_of, agent, legacy_title, source, "
                "version, report_ap, briefs_json, authority, entry_action, human_present, model, variant) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,'open',?,NULL,NULL,?,?,NULL,?,1,?,?,?,?,?,?,?)",
                (canon, role, assigned, norm_sub, final_title, to, backend, page, norm_dock, record_dock_uuid, at,
                 current["number"] if current else None, agent, source, norm_report, json.dumps(list(norm_briefs)),
                 authority, norm_action, norm_human, model, variant))
        except sqlite3.IntegrityError as error:
            raise TenureConflict(f"{role}: cannot bind tenure {assigned}: {error}") from None
        prog = _program_from_scope(canon)
        if prog is not None:
            cur_tx.event("tenure.changed", at=at, program=prog, scope=canon, role=role, number=assigned)
        if canon.startswith("program:") and mail_send is not None and handover_notice:
            program = canon[len("program:"):]
            mail_send(tx=cur_tx, key=f"handover:{canon}:{assigned}", kind="notice", when="now",
                      sender=canon, recipient=canon, program=program, body=handover_notice, authority="system",
                      sender_actor="engine", sender_class="system", author_kind="system_notice")
        row = cur_tx.execute("SELECT * FROM seats_tenures WHERE scope=? AND role=? AND number=? AND sub_ordinal=?",
                             (canon, role, assigned, norm_sub)).fetchone()
        if row is None:
            raise TenureConflict(f"{role}: tenure {assigned} disappeared before its read-back")
        return _tenure(row)


# @beacon[
#   id=engine-seats@tenures_end,
#   slice_labels=opc-engine,opc-program-core,opc-addressing,
#   kind=ast,
#   comment=Close only the open root tenure by default, or one explicitly numbered primary sub-session without touching its root or siblings; compare-and-set checks and version increments remain atomic, with program tenure events in the same transaction.,
# ]
def end(store: Store, roles: Roles, *, scope: str, role: str, expect: int | None = None,
         expect_session: str | None = None, ending: str = "ended", now: float | None = None,
         number: int | None = None, sub_ordinal: str = "", tx=None) -> Tenure:
    """End the root holder or one exact primary sub-session, stamping its ending and non-null end time."""
    canon, role, _decl = _norm_scope_role(roles, scope, role)
    norm_sub = _norm_sub_ordinal(sub_ordinal)
    _check_number(number, what="number", minimum=1)
    if norm_sub and not (canon == "" and role == "primary" and number is not None):
        raise ValueError("ending a primary sub-session requires its explicit number")
    if ending not in ENDINGS:
        raise ValueError(f"ending is one of {', '.join(ENDINGS)}, not {ending!r}")
    _check_number(expect, what="expect", minimum=0)
    if tx is not None:
        context = nullcontext(tx)
    else:
        ensure(store)
        context = store.write("seats")
    with context as cur_tx:
        if norm_sub:
            current = cur_tx.execute("SELECT * FROM seats_tenures WHERE scope='' AND role='primary' "
                                     "AND number=? AND sub_ordinal=? AND state='open'", (number, norm_sub)).fetchone()
        else:
            current = cur_tx.execute(
                "SELECT * FROM seats_tenures WHERE scope=? AND role=? AND state='open' AND sub_ordinal=''",
                (canon, role)).fetchone()
        if current is None:
            raise TenureNotFound(f"no open tenure for {canon or role}")
        if number is not None and current["number"] != number:
            raise TenureConflict(f"{role}: expected number {number}, found {current['number']}; nothing changed")
        if expect is not None and current["number"] != expect:
            raise TenureConflict(f"{role}: expected tenure {expect} open, found {current['title']} "
                                 f"({current['number']}); nothing changed")
        if expect_session is not None and current["session"] != expect_session:
            raise TenureConflict(f"{role}: expected session {expect_session!r} open, found {current['session']}; "
                                 "nothing changed")
        at = time.time() if now is None else now
        closed = cur_tx.execute(
            "UPDATE seats_tenures SET state='ended', ended_at=?, ending=?, version=version+1 "
            "WHERE scope=? AND role=? AND number=? AND sub_ordinal=? AND version=?",
            (at, ending, canon, role, current["number"], current["sub_ordinal"], current["version"]))
        if closed.rowcount != 1:
            raise TenureConflict(f"{role}: the open tenure changed while ending it; nothing changed")
        prog = _program_from_scope(canon)
        if prog is not None:
            cur_tx.event("tenure.changed", at=at, program=prog, scope=canon, role=role,
                         number=int(current["number"]))
        row = cur_tx.execute("SELECT * FROM seats_tenures WHERE scope=? AND role=? AND number=? AND sub_ordinal=?",
                             (canon, role, current["number"], current["sub_ordinal"])).fetchone()
        return _tenure(row)


# @beacon[
#   id=engine-seats@tenures_set_report,
#   slice_labels=opc-engine,opc-program-core,opc-addressing,
#   kind=ast,
#   comment=Attach or clear one tenure's Report Anchor Point under version CAS: validate the handle before any SQL, conflict first on a stale expected_version or expected_report_ap, require an explicit expected_version on an ended tenure, return the row unchanged when the report already matches (no version bump), and otherwise require overwrite plus the current version to replace or clear a set report.,
# ]
def set_report(store: Store, scope: str, role: str, number: int, report_ap: str | None, *,
               sub_ordinal: str = "", expected_version: int | None = None, expected_report_ap=_UNSET,
               overwrite: bool = False) -> Tenure:
    """Set (or, with ``overwrite``, clear) a tenure's ``report_ap`` under version compare-and-set."""
    norm_sub = _norm_sub_ordinal(sub_ordinal)
    norm_report = _norm_report_ap(report_ap)
    canon = _canon_scope(scope)
    _check_number(expected_version, what="expected_version", minimum=1)
    ensure(store)
    with store.write("seats") as tx:
        row = tx.execute("SELECT * FROM seats_tenures WHERE scope=? AND role=? AND number=? AND sub_ordinal=?",
                         (canon, role, number, norm_sub)).fetchone()
        if row is None:
            raise TenureNotFound(f"no tenure {number}{('-' + norm_sub) if norm_sub else ''} for {canon or role}")
        if expected_version is not None and row["version"] != expected_version:
            raise TenureConflict(f"tenure {number}: expected version {expected_version}, found {row['version']}; "
                                 "nothing changed")
        if expected_report_ap is not _UNSET and row["report_ap"] != expected_report_ap:
            raise TenureConflict(f"tenure {number}: expected report {expected_report_ap!r}, found "
                                 f"{row['report_ap']!r}; nothing changed")
        if row["state"] == "ended" and expected_version is None:
            raise TenureConflict("ended tenure requires explicit expected_version")
        if row["report_ap"] == norm_report:
            return _tenure(row)
        if (row["report_ap"] is not None or norm_report is None) and not (
                overwrite is True and expected_version is not None and row["version"] == expected_version):
            raise TenureConflict(f"tenure {number}: replacing or clearing its report needs overwrite=True and the "
                                 "current expected_version; nothing changed")
        changed = tx.execute("UPDATE seats_tenures SET report_ap=?, version=version+1 WHERE scope=? AND role=? "
                             "AND number=? AND sub_ordinal=? AND version=?",
                             (norm_report, canon, role, number, norm_sub, row["version"]))
        if changed.rowcount != 1:
            raise TenureConflict(f"tenure {number}: its report changed concurrently; nothing changed")
        return _tenure(tx.execute("SELECT * FROM seats_tenures WHERE scope=? AND role=? AND number=? AND sub_ordinal=?",
                                  (canon, role, number, norm_sub)).fetchone())


# ---------------------------------------------------------------------------------------------- standing wrappers

# @beacon[
#   id=engine-seats@hand_over,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The root-only standing wrapper over tenures.bind, forwarding explicit Dock number and metadata for primary adoption while retaining held-role numbering, handover endings and supplied-title rules; no sub-session parameter or sibling retirement.,
# ]
def hand_over(store: Store, roles: Roles, role: str, *, to: str, page: str | None = None, title: str | None = None,
              agent: str | None = None, expect: int | None = None, ending: str = "handover",
              now: float | None = None, number: int | None = None, dock_ap: str | None = None,
              record_dock_uuid: str | None = None, source: str = "handover") -> Tenure:
    """Reconcile ``role``'s root tenure, forwarding explicit Dock metadata for adoption.
    ``title`` only for an adopted or elected role (its reading's name); ``expect`` (0: no holder) or HandoverConflict."""
    allowed = ("handover", "recovered", "adopted")
    if ending not in allowed:
        raise ValueError(f"a handover ends the open tenure as one of {', '.join(allowed)}, not {ending!r}")
    return bind(store, roles, scope="", role=role, to=to, page=page, title=title, agent=agent, expect=expect,
                number=number, sub_ordinal="", dock_ap=dock_ap, record_dock_uuid=record_dock_uuid,
                ending=ending, source=source, now=now)


def stand_down(store: Store, roles: Roles, role: str, *, now: float | None = None) -> Tenure:
    """End the role's open tenure with no successor (``stood_down``) → the ended tenure. Only the Manager's
    ``oc.sh standing stop`` stands a role down; a stood-down role is left alone until a ``hand_over`` restarts it."""
    try:
        return end(store, roles, scope="", role=role, ending="stood_down", now=now)
    except TenureNotFound:
        raise ValueError(f"nobody holds the {role}: nothing to stand down") from None


def _tenure(row) -> Tenure:
    human = row["human_present"]
    briefs = json.loads(row["briefs_json"]) if row["briefs_json"] else []
    return Tenure(
        scope=row["scope"], role=row["role"], number=row["number"], sub_ordinal=row["sub_ordinal"],
        title=row["title"], session=row["session"], backend=row["backend"], page=row["page"],
        dock_ap=row["dock_ap"], record_dock_uuid=row["record_dock_uuid"], state=row["state"],
        started_at=row["started_at"], ended_at=row["ended_at"], ending=row["ending"],
        successor_of=row["successor_of"], agent=row["agent"], legacy_title=row["legacy_title"],
        source=row["source"], version=row["version"], report_ap=row["report_ap"], briefs=tuple(briefs),
        authority=row["authority"], entry_action=row["entry_action"],
        human_present=None if human is None else bool(human), model=row["model"], variant=row["variant"])
