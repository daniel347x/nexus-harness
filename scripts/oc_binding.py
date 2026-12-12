#!/usr/bin/env python3
"""oc_binding.py — the ONE reader of a program registry row's binding (decision D4, overnight build U2a [ap:0OP1FK]).

A registry row ([ap:V6ZL27] §6) is bound to the session that runs it in one of two ways: the legacy
`opencode_session_id: "ses_…"` (every OpenCode Conductor; old rows untouched), or the additive
`execution: {backend: claude, id: "cc-…"}` / `execution: {backend: antigravity, id: "agy-…"}` that oc_launch writes
IN PLACE of the null sid line when it binds a native Conductor. Every script reads a binding through row_binding /
row_session_id, never through the raw keys, so a Claude or Antigravity row is neither mistaken for a reservation nor
silently skipped by a liveness or busy check. An `agy-` id is never accepted in the legacy `opencode_session_id` field.

Stdlib and the pure `session_ids` codec only (no engine, no Plumbing module), so the viewers can use it without
import cycles; oc_common re-exports it.
"""
from __future__ import annotations

import json

import session_ids  # the one runtime-session codec (stdlib-only, so the viewers stay cycle-free)

_UNSET = (None, "", "null", "~")


def _ref(value):
    """The runtime session id a stored string is, or None; a short legacy `ses_` id is one, a bare UUID is not."""
    if not value:
        return None
    try:
        return session_ids.parse_session_id(value, allow_subagent=False, min_opencode_len=1)
    except ValueError:
        return None


# @beacon[
#   id=oc_binding@row_binding,
#   slice_labels=opc-basic,opc-claude-seats,opc-program-core,
#   kind=ast,
#   comment=Read a Conductor registry binding from execution or legacy opencode_session_id across Claude OpenCode and Neon; preserve unbound versus invalid and conflicting bindings without treating row state as native liveness.,
# ]
def row_binding(row: dict) -> tuple[str, str] | None:
    """(backend, id) of the session a registry row is bound to, or None when it has no binding of either kind.
    `execution: {backend, id}` is read first (backend `claude` with a `cc-<uuid>` id, `antigravity` with an
    `agy-<uuid>` id, or `opencode` with a `ses_…` id); else the legacy `opencode_session_id` (a `cc-…` id written
    there by hand still reads as Claude, whereas an `agy-…` id in the legacy field is always `invalid`). A present
    but unreadable `execution`, or one that contradicts a non-null `opencode_session_id` (or pairs `antigravity`
    with any non-null `opencode_session_id`), is ('invalid', its text): bound to something no script can read, so it
    is never a reservation and never live (oc_launch refuses it as out of sync)."""
    legacy = row.get("opencode_session_id")
    legacy = None if legacy in _UNSET else str(legacy).strip()
    ex = row.get("execution")
    if ex in _UNSET:
        if not legacy:
            return None
        ref = _ref(legacy)
        if ref is None:
            return "invalid", legacy       # a bare UUID or a malformed prefixed id is bound to nothing readable
        if ref.backend in ("claude", "opencode"):
            return ref.backend, ref.canonical_id   # a cc- id hand-written into the legacy key is still Claude
        return "invalid", legacy           # MUST DISPOSITION: never accept an agy- id in opencode_session_id
    if isinstance(ex, dict):
        backend = str(ex.get("backend") or "").strip().lower()
        sid = str(ex.get("id") or "").strip()
        ref = _ref(sid)
        # A `cc-` prefix is the Claude marker; the full UUID tail is the ordinary shape, while a short `cc-` id
        # (an older hand-written row, or a fixture) is still a Claude binding rather than an out-of-sync one.
        ok = ((ref is not None and ref.backend == backend)
              or (backend == "claude" and sid.startswith("cc-") and len(sid) > 3))
        if ok and (legacy is None or (backend != "antigravity" and legacy == sid)):
            return backend, sid
    return "invalid", json.dumps(ex, ensure_ascii=False, default=str)


def row_session_id(row: dict) -> str | None:
    """The id a registry row is bound to (`ses_…`, `cc-…`, or `agy-…`), whatever runs it; None when unbound or unreadable."""
    b = row_binding(row)
    return b[1] if b and b[0] != "invalid" else None


def row_backend(row: dict) -> str | None:
    """'opencode' · 'claude' · 'antigravity' · 'invalid' for a bound row; None for an unbound one."""
    b = row_binding(row)
    return b[0] if b else None


def is_reservation(row: dict) -> bool:
    """A RESERVATION ([ap:V6ZL27] §6): no binding of either kind AND state `registered` (a legacy row whose id is
    simply unknown is `stopped`, never a reservation)."""
    return row_binding(row) is None and str(row.get("state") or "registered").strip().lower() == "registered"
