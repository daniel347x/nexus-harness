"""The mailbox (W2-A §6.3, §6.6): ``Mail``, its errors and the worker witness, over one engine store.

W2-C adds the one-time cutover surface — the closed census, the five-cohort importer with the atomic flip and the
read-only status — beside the mailbox it flips. The private one-time witness table stays inside ``cutover.py``.
"""
from __future__ import annotations

from .store import Mail, WorkerWitness
from .worker import MailWorker
from .vocab import (
    CutoverBlocked,
    InvalidEnvelope,
    InvalidRecipient,
    InvalidTransition,
    MailError,
    MailNotLive,
    UnauthorizedAction,
)
from .cutover import CensusReport, MailCutoverSummary, cutover_status, import_and_flip, run_cutover_census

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
    "CensusReport",
    "MailCutoverSummary",
    "run_cutover_census",
    "import_and_flip",
    "cutover_status",
]
