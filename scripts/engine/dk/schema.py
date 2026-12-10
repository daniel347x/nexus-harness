"""The docket's decision tables (W3-A §6.2): one additive step, with the partial indexes open and resume-owed reads need."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from engine.store import Store

SCHEMA_NAME = "dk"

_REF_KIND = re.compile(r"^[a-z][a-z0-9_.-]{0,31}$")
_REF_MAX_CHARS = 256
_REFS_JSON_MAX_BYTES = 4096

DK_SCHEMA: tuple[tuple[str, ...], ...] = (
    (
        """CREATE TABLE IF NOT EXISTS dk_counters(
    key TEXT PRIMARY KEY,
    value INTEGER NOT NULL CHECK(value >= 0)
);""",
        """INSERT OR IGNORE INTO dk_counters(key, value) VALUES ('decision_seq', 0);""",
        """CREATE TABLE IF NOT EXISTS dk_decisions(
    id TEXT PRIMARY KEY CHECK(
        substr(id, 1, 2) = 'D-'
        AND length(id) >= 3
        AND substr(id, 3) NOT GLOB '*[^0-9]*'
        AND substr(id, 3, 1) != '0'
    ),
    seq INTEGER NOT NULL UNIQUE CHECK(seq >= 1),
    message INTEGER UNIQUE REFERENCES msg_messages(id),
    key TEXT UNIQUE,
    program TEXT CHECK(program IS NULL OR program LIKE '[ap:%]'),
    asker TEXT NOT NULL CHECK(length(trim(asker)) > 0),
    decider TEXT NOT NULL CHECK(decider IN ('inbox', 'desk', 'primary', 'dan')),
    state TEXT NOT NULL DEFAULT 'open' CHECK(state IN ('open', 'applied', 'closed', 'withdrawn')),
    closing TEXT CHECK(closing IS NULL OR closing IN (
        'applied', 'delivered', 'answered', 'wiped', 'withdrawn', 'program_sealed', 'moot'
    )),
    applied_rev INTEGER CHECK(applied_rev IS NULL OR applied_rev >= 1),
    applied_at REAL,
    applied_by TEXT,
    applied_tenure INTEGER CHECK(applied_tenure IS NULL OR applied_tenure >= 1),
    resume_owed INTEGER NOT NULL DEFAULT 0 CHECK(resume_owed IN (0, 1)),
    resume_owed_at REAL,
    resume_paid_at REAL,
    refs_json TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(refs_json) AND json_type(refs_json) = 'array'),
    opened_at REAL NOT NULL,
    closed_at REAL,
    version INTEGER NOT NULL DEFAULT 1 CHECK(version >= 1),
    CHECK((state IN ('closed', 'withdrawn')) = (closed_at IS NOT NULL)),
    CHECK((state IN ('closed', 'withdrawn')) = (closing IS NOT NULL)),
    CHECK(resume_owed = 0 OR resume_owed_at IS NOT NULL)
);""",
        """CREATE INDEX IF NOT EXISTS dk_decisions_open
    ON dk_decisions(program, decider, seq)
    WHERE state IN ('open', 'applied');""",
        """CREATE INDEX IF NOT EXISTS dk_decisions_resume_owed
    ON dk_decisions(resume_owed_at, seq)
    WHERE resume_owed = 1 AND resume_paid_at IS NULL AND state = 'applied';""",
        """CREATE INDEX IF NOT EXISTS dk_decisions_program_seq
    ON dk_decisions(program, seq DESC);""",
        """CREATE TABLE IF NOT EXISTS dk_handover_watermarks(
    program TEXT PRIMARY KEY CHECK(program LIKE '[ap:%]'),
    last_conductor_n INTEGER NOT NULL CHECK(last_conductor_n >= 0),
    checked_at REAL NOT NULL
);""",
    ),
)


# @beacon[
#   id=dk@schema.ensure,
#   slice_labels=opc-decisions,opc-engine,
#   kind=ast,
#   comment=Applies additive dk schema (dk_counters, dk_decisions, dk_handover_watermarks and partial indexes) under module dk.,
# ]
def ensure(store: Store) -> int:
    """Bring the docket's tables to version 1, additively; → the version."""
    return store.schema(SCHEMA_NAME, DK_SCHEMA)


def present(store: Store) -> bool:
    """Whether the decision table already exists; a read only, never a migration."""
    return bool(store.read("SELECT 1 FROM sqlite_master WHERE type='table' AND name='dk_decisions'"))


def validate_refs(refs: Sequence[Mapping[str, str]]) -> str:
    """One decision's references as compact UTF-8 JSON: a kind token and a non-empty ref, deduplicated in first-seen
    order, refusing any malformed item or an encoding past 4096 bytes."""
    if isinstance(refs, (str, bytes)) or not isinstance(refs, Sequence):
        raise ValueError("decision refs must be a sequence of {kind, ref} mappings")
    normalized: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for item in refs:
        if not isinstance(item, Mapping):
            raise ValueError(f"decision ref must be a mapping, never {type(item).__name__}")
        extra = set(item) - {"kind", "ref"}
        if extra:
            raise ValueError(f"decision ref carries unknown keys {sorted(extra)}")
        kind = item.get("kind")
        ref = item.get("ref")
        if not isinstance(kind, str) or not _REF_KIND.match(kind):
            raise ValueError(f"decision ref kind must match {_REF_KIND.pattern}")
        if not isinstance(ref, str):
            raise ValueError("decision ref must be a string")
        stripped = ref.strip()
        if not stripped or len(stripped) > _REF_MAX_CHARS:
            raise ValueError(f"decision ref must be non-empty and at most {_REF_MAX_CHARS} characters")
        pair = (kind, stripped)
        if pair in seen:
            continue
        seen.add(pair)
        normalized.append({"kind": kind, "ref": stripped})
    encoded = json.dumps(normalized, ensure_ascii=False, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > _REFS_JSON_MAX_BYTES:
        raise ValueError(f"decision refs exceed {_REFS_JSON_MAX_BYTES} bytes of JSON")
    return encoded
