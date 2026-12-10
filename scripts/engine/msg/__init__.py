"""The mailbox (W2-A §6.3, §6.6): ``Mail``, its errors and the worker witness, over one engine store."""
from __future__ import annotations

from .store import Mail, WorkerWitness
from .vocab import (
    InvalidEnvelope,
    InvalidRecipient,
    InvalidTransition,
    MailError,
    UnauthorizedAction,
)

__all__ = [
    "Mail",
    "WorkerWitness",
    "MailError",
    "InvalidRecipient",
    "InvalidEnvelope",
    "UnauthorizedAction",
    "InvalidTransition",
]
