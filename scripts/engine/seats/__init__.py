"""Seats forks facade (Destination 2, Unit 8 U8-P3).

``engine.seats`` retains only the Manager fork reports facade (``seats_fork_reports``,
``seats_fork_programs`` via ``engine.seats.forks``). Standing seats, tenures, duties,
queues, watches, delivery policy, and address resolution moved to Destination 2's core
or were retired.
"""
from __future__ import annotations

from .forks import (
    FORKS_SCHEMA,
    SCHEMA_NAME,
    ForkReports,
    SeatsConflict,
    SeatsForkError,
    SeatsInvalidForkReport,
    ensure,
    render_report_markdown,
)

__all__ = [
    "FORKS_SCHEMA",
    "SCHEMA_NAME",
    "ForkReports",
    "SeatsConflict",
    "SeatsForkError",
    "SeatsInvalidForkReport",
    "ensure",
    "render_report_markdown",
]
