"""The mailbox (W2-A §6.3, §6.6): ``Mail``, its errors and the worker witness, over one engine store."""
from __future__ import annotations

from .store import Mail, WorkerWitness
from .worker import MailWorker
from .vocab import (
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
    "InvalidRecipient",
    "InvalidEnvelope",
    "UnauthorizedAction",
    "InvalidTransition",
]
