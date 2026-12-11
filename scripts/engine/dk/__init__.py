"""The docket's decision facts (W3-A): its closed vocabulary, its errors, the instruction header contract and its schema."""
from __future__ import annotations

from engine.store import StoreError

from .schema import DK_SCHEMA, SCHEMA_NAME, ensure, present, validate_refs

AUTHORITY_RANK: dict[str, int] = {"desk": 1, "manager": 2, "dan": 3}
DECIDERS: tuple[str, ...] = ("inbox", "desk", "primary", "dan")
STATES: tuple[str, ...] = ("open", "applied", "closed", "withdrawn")
CLOSINGS: tuple[str, ...] = ("applied", "delivered", "answered", "wiped", "withdrawn", "program_sealed", "moot")


class DocketError(StoreError):
    """A docket operation refused or failed, said plainly."""


class DecisionNotFound(DocketError):
    """No decision carries that id."""


class DecisionConflict(DocketError):
    """Two identifiers name different decisions, or an idempotency key already belongs to another."""


class StaleHolderOrRevError(DocketError):
    """A write named a revision or holder that is no longer effective; the effective state rides along."""

    def __init__(self, message: str, *, effective_rev: int | None = None, effective: dict | None = None):
        super().__init__(message)
        self.effective_rev = effective_rev
        self.effective = effective


class UnknownAuthorityError(DocketError):
    """An authority outside the closed rank."""


def format_instruction_header(decision_id: str, about_rev: int, authority: str, body: str) -> str:
    """The opening every instruction body carries, so a reader acts only on the effective revision (contract §6.3)."""
    return (
        f"Decision {decision_id} · revision {about_rev} · from {authority}. Act on it only if "
        f"`oc.sh room decision {decision_id}` shows revision {about_rev} as effective; a later revision replaces it. "
        f"After acting, run `oc.sh room decide applied {decision_id} --rev {about_rev}`.\n\n{body}"
    )


__all__ = [
    "AUTHORITY_RANK",
    "CLOSINGS",
    "DECIDERS",
    "DK_SCHEMA",
    "Docket",
    "STATES",
    "SCHEMA_NAME",
    "DecisionConflict",
    "DecisionNotFound",
    "DocketError",
    "StaleHolderOrRevError",
    "UnknownAuthorityError",
    "ensure",
    "format_instruction_header",
    "present",
    "validate_refs",
]

from .store import Docket  # noqa: E402 — the one re-export, after the names it reads are defined
