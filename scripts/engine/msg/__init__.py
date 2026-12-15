"""The mailbox (W2-A §6.3, §6.6): ``Mail``, its errors and the worker witness, over one engine store."""
from __future__ import annotations

from typing import Any

from .store import Mail, WorkerWitness
from .vocab import (
    CutoverBlocked,
    InvalidEnvelope,
    InvalidRecipient,
    InvalidTransition,
    MailError,
    MailNotLive,
    UnauthorizedAction,
)

__all__ = [
    "Mail",
    "MailWorker",
    "WorkerWitness",
    "MailError",
    "MailNotLive",
    "CutoverBlocked",
    "InvalidRecipient",
    "InvalidEnvelope",
    "UnauthorizedAction",
    "InvalidTransition",
]


def __getattr__(name: str) -> Any:
    if name == "MailWorker":
        from .worker import MailWorker

        return MailWorker
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
