"""Allocator-owned policy and look rows; bounded JSON is encoded whole, never queried inside SQL."""

SCHEMA_NAME = "alloc"
SCHEMA = ((
    """CREATE TABLE IF NOT EXISTS alloc_program_policy (
        program TEXT PRIMARY KEY CHECK(program LIKE '[ap:%]'),
        state TEXT NOT NULL DEFAULT 'active' CHECK(state IN ('active','paused','stopped','halted')),
        closed_families TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(closed_families)),
        role_seats TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(role_seats)),
        extra_seats TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(extra_seats)),
        line_summary TEXT,
        lines_cap INTEGER CHECK(lines_cap IS NULL OR lines_cap >= 0),
        source TEXT NOT NULL CHECK(source IN ('allocator_loop','allocator_seat','manager','dan','seed')),
        updated_by TEXT NOT NULL,
        updated_at REAL NOT NULL,
        version INTEGER NOT NULL DEFAULT 1
    )""",
    """CREATE TABLE IF NOT EXISTS alloc_look_state (
        scope TEXT PRIMARY KEY CHECK(scope = '*' OR scope LIKE 'program:[ap:%]'),
        hard_accounts TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(hard_accounts)),
        closed_routes TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(closed_routes)),
        watch_accounts TEXT NOT NULL DEFAULT '[]' CHECK(json_valid(watch_accounts)),
        look_at REAL NOT NULL,
        version INTEGER NOT NULL DEFAULT 1
    )""",
),)


def ensure(store):
    """Explicit writer initialization only; readers check sqlite_master instead."""
    store.schema(SCHEMA_NAME, SCHEMA)
