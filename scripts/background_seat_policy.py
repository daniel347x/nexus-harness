"""Dan's 2026-12-07 Neon ban for standing and background work (R7, Desk D-728).

This module is the ban's sole home. Every classification reads strictly from the declared
``background_work`` table in ``config/allocator-providers.json`` (``standing_roles``, ``rows``,
``launchers``) plus, for a helper or fork naming a parent or fork source, that session's
already-stored ``seat`` and ``row`` (one hop, never an ancestry walk and zero dedicated DB table).

Every supplied identifier is validated without short-circuiting on every birth, whatever its engine.
An all-None call or missing ``own.launcher`` refuses ``missing_background_classification``. A carried
or unrecorded parent/source (``None``) contributes no refusal.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import allocator_providers


class BackgroundSeatError(ValueError):
    """Loud refusal carrying a machine-readable background-policy error code."""

    def __init__(self, message: str, *, code: str):
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class Classification:
    """One birth's own declared identifiers (`launcher` is supplied at the act, never stored)."""

    standing_role: str | None = None
    row: str | None = None
    launcher: str | None = None


def _validate_standing_role(value: object, standing_roles: dict[str, bool], *, where: str = "standing_role") -> bool:
    if not isinstance(value, str) or value not in standing_roles:
        raise BackgroundSeatError(
            f"undeclared_standing_role: {where}={value!r} is not declared in background_work.standing_roles",
            code="undeclared_standing_role",
        )
    return standing_roles[value]


def _validate_session_seat(value: object, standing_roles: dict[str, bool], *, where: str) -> bool:
    """Validate one `sessions.seat` value (Design §3.5: declared `role:*` standing seat or `program:<id>`)."""
    if isinstance(value, str) and value in standing_roles:
        return standing_roles[value]
    if isinstance(value, str) and value == value.strip():
        prefix, sep, target = value.partition(":")
        if sep == ":" and prefix == "program" and target:
            return False
    raise BackgroundSeatError(
        f"undeclared_standing_role: {where}={value!r} is neither a declared standing seat nor a program seat",
        code="undeclared_standing_role",
    )


def _validate_row(value: object, rows: dict[str, bool], *, where: str = "row") -> bool:
    if not isinstance(value, str) or value not in rows:
        raise BackgroundSeatError(
            f"undeclared_background_row: {where}={value!r} is not declared in background_work.rows",
            code="undeclared_background_row",
        )
    return rows[value]


def _validate_launcher(value: object, launchers: dict[str, bool]) -> bool:
    if not isinstance(value, str) or value not in launchers:
        raise BackgroundSeatError(
            f"undeclared_background_launcher: launcher={value!r} is not declared in background_work.launchers",
            code="undeclared_background_launcher",
        )
    return launchers[value]


def background_role(
    *,
    standing_role: str | None = None,
    row: str | None = None,
    launcher: str | None = None,
    path: str | Path | None = None,
) -> str | None:
    """Validate every supplied identifier without short-circuiting; return the first background one or None."""
    if standing_role is None and row is None and launcher is None:
        raise BackgroundSeatError(
            "missing_background_classification: at least one of standing_role, row, or launcher is required",
            code="missing_background_classification",
        )
    bw = allocator_providers.background_work(path=path)

    # Validate every supplied argument before returning (no short-circuiting).
    standing_bg = _validate_standing_role(standing_role, bw["standing_roles"]) if standing_role is not None else False
    row_bg = _validate_row(row, bw["rows"]) if row is not None else False
    launcher_bg = _validate_launcher(launcher, bw["launchers"]) if launcher is not None else False

    if standing_bg:
        return standing_role
    if row_bg:
        return row
    if launcher_bg:
        return launcher
    return None


def classify(c: Classification, *, path: str | Path | None = None) -> str:
    """Classify one birth's own identifiers as `'background'` or `'foreground'` after full validation."""
    if not isinstance(c, Classification):
        raise BackgroundSeatError(
            f"missing_background_classification: expected Classification, got {type(c).__name__}",
            code="missing_background_classification",
        )
    found = background_role(
        standing_role=c.standing_role,
        row=c.row,
        launcher=c.launcher,
        path=path,
    )
    return "background" if found is not None else "foreground"


# @beacon[
#   id=background-seat-policy@neon_allowed,
#   slice_labels=opc-basic,opc-allocator,
#   kind=ast,
#   comment=Single predicate for Dan's 2026-12-07 Neon background ban (R7, Desk D-728): validates own Classification (requiring own.launcher) plus optional one-hop parent/source seat and row strictly against config/allocator-providers.json background_work without short-circuiting; carried/unrecorded None parents admit Neon.,
# ]
def neon_allowed(
    *,
    own: Classification,
    parent_seat: str | None = None,
    parent_row: str | None = None,
    source_seat: str | None = None,
    source_row: str | None = None,
    path: str | Path | None = None,
) -> bool:
    """Return False iff `own` or any supplied one-hop parent/source seat or row declares background work."""
    if not isinstance(own, Classification) or not isinstance(own.launcher, str) or not own.launcher.strip():
        raise BackgroundSeatError(
            "missing_background_classification: own must be a Classification with a non-empty launcher",
            code="missing_background_classification",
        )
    bw = allocator_providers.background_work(path=path)

    # Validate every supplied own, parent, and source identifier without short-circuiting.
    own_bg = background_role(
        standing_role=own.standing_role,
        row=own.row,
        launcher=own.launcher,
        path=path,
    )
    p_seat_bg = (
        _validate_session_seat(parent_seat, bw["standing_roles"], where="parent_seat")
        if parent_seat is not None
        else False
    )
    p_row_bg = _validate_row(parent_row, bw["rows"], where="parent_row") if parent_row is not None else False
    s_seat_bg = (
        _validate_session_seat(source_seat, bw["standing_roles"], where="source_seat")
        if source_seat is not None
        else False
    )
    s_row_bg = _validate_row(source_row, bw["rows"], where="source_row") if source_row is not None else False

    return not (own_bg is not None or p_seat_bg or p_row_bg or s_seat_bg or s_row_bg)


# @beacon[
#   id=background-seat-policy@check_launch,
#   slice_labels=opc-basic,opc-allocator,opc-agents-prompts,
#   kind=ast,
#   comment=Sole enforcement point for Dan's 2026-12-07 Neon background ban (R7, Desk D-728): runs neon_allowed on every birth across all engines so undeclared identifiers refuse everywhere, raises BackgroundSeatError(neon_forbidden_for_background) when backend == 'antigravity' and not allowed, and returns 'foreground' or 'background'.,
# ]
def check_launch(
    *,
    backend: str,
    own: Classification,
    parent_seat: str | None = None,
    parent_row: str | None = None,
    source_seat: str | None = None,
    source_row: str | None = None,
    path: str | Path | None = None,
) -> str:
    """Validate birth classification on every engine and refuse Antigravity/Neon on background work."""
    allowed = neon_allowed(
        own=own,
        parent_seat=parent_seat,
        parent_row=parent_row,
        source_seat=source_seat,
        source_row=source_row,
        path=path,
    )
    if backend == "antigravity" and not allowed:
        raise BackgroundSeatError(
            "neon_forbidden_for_background: Neon is forbidden for standing or background work "
            "(Dan's instruction, December 7, 2026). Choose any non-Neon seat. Nothing started.",
            code="neon_forbidden_for_background",
        )
    return "foreground" if allowed else "background"
