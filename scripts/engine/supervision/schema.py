"""Kept `supervision` module DDL (F5, Unit 4 4c-f5, Design §3.15).

Owns strictly the three tables registered in `engine.store._EXACT_MODULE_TABLES["supervision"]`:
- `session_supervision`: per-session work deadline head, native-loss base-gone pointer,
  launch/resume `auto_resume_on_mail` intent, and `last_checkin_at` (sole writer `oc.sh checkin`).
- `recovered_generations`: automatic-recovery generation ledger written solely in X1(phase='record')
  after X20 admission and `UPDATE sessions` for `job:oc-session-recover`.
- `unit_notices`: single current-head outage notice per `(manager, unit)`.

Zero SQL defaults, zero triggers, zero `boot_id`, and zero baton tables.
"""
from __future__ import annotations

from ..store import Store

SCHEMA_NAME: str = "supervision"

# @beacon[
#   id=engine.supervision.schema@SUPERVISION_SCHEMA,
#   slice_labels=opc-engine,opc-data-map,opc-mail,
#   kind=ast,
#   comment=Kept supervision v1 DDL (F5, Design §3.15): creates session_supervision (6 cols, deadline_n/deadline_id coupled CHECK, nullable auto_resume_on_mail and last_checkin_at), recovered_generations (3 cols, generation = source_generation + 1), and unit_notices (15 cols, meaning/source CHECKs, zero boot_id), with zero SQL defaults and zero triggers.,
# ]
SUPERVISION_SCHEMA: tuple[tuple[str, ...], ...] = (
    (
        """CREATE TABLE IF NOT EXISTS session_supervision (
            session TEXT PRIMARY KEY REFERENCES sessions(id),
            deadline_n INTEGER NOT NULL CHECK(deadline_n >= 0),
            deadline_id INTEGER UNIQUE REFERENCES messages(id),
            base_gone_id INTEGER REFERENCES messages(id),
            auto_resume_on_mail INTEGER CHECK(auto_resume_on_mail IN (0, 1)),
            last_checkin_at REAL,
            CHECK((deadline_n = 0 AND deadline_id IS NULL) OR (deadline_n >= 1 AND deadline_id IS NOT NULL))
        )""",
        """CREATE TABLE IF NOT EXISTS recovered_generations (
            session TEXT NOT NULL REFERENCES sessions(id),
            generation INTEGER NOT NULL,
            source_generation INTEGER NOT NULL,
            PRIMARY KEY(session, generation),
            CHECK(generation = source_generation + 1)
        )""",
        """CREATE TABLE IF NOT EXISTS unit_notices (
            manager TEXT NOT NULL,
            unit TEXT NOT NULL,
            message_id INTEGER NOT NULL REFERENCES messages(id),
            meaning TEXT NOT NULL CHECK(meaning IN ('fault', 'all_clear')),
            reason TEXT NOT NULL,
            source TEXT NOT NULL CHECK(source IN ('stop', 'watch', 'completed_run', 'completed_pass')),
            invocation_id TEXT,
            service_result TEXT,
            exit_code TEXT,
            exit_status INTEGER,
            active_state TEXT,
            sub_state TEXT,
            error_code TEXT,
            native_facts_json TEXT,
            observed_at REAL NOT NULL,
            PRIMARY KEY(manager, unit)
        )""",
    ),
)


# @beacon[
#   id=engine.supervision.schema@ensure,
#   slice_labels=opc-engine,opc-data-map,opc-mail,
#   kind=ast,
#   comment=Applies the kept supervision v1 schema (SCHEMA_NAME='supervision', SUPERVISION_SCHEMA) with min_writer_version=1 and min_reader_version=1 under Store.write('supervision'); idempotent and a no-op when already current.,
# ]
def ensure(store: Store) -> int:
    """Apply `SUPERVISION_SCHEMA` to `store` under module `'supervision'` with floors 1/1."""
    return store.schema(
        SCHEMA_NAME,
        SUPERVISION_SCHEMA,
        min_writer_version=1,
        min_reader_version=1,
    )
