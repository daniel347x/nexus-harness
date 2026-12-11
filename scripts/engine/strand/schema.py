"""The Strand's loss table (W2-A §6.3 item 3): one row per lost job, one additive step, no SQL JSON extraction."""
from __future__ import annotations

STRAND_SCHEMA: tuple[tuple[str, ...], ...] = (
    (
        """CREATE TABLE IF NOT EXISTS strand_losses(
    job TEXT PRIMARY KEY,
    session TEXT NOT NULL,
    cause TEXT NOT NULL CHECK(cause IN ('restart','reload')),
    lost_at REAL NOT NULL,
    noted_at REAL NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('found','pending','woken','gone')),
    message INTEGER REFERENCES msg_messages(id)
);""",
        """CREATE INDEX IF NOT EXISTS strand_losses_open ON strand_losses(status, session, job) WHERE status IN ('found','pending');""",
    ),
)
