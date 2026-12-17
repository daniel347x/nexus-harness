"""oc_uncaptured: read-only gap report between usage.sqlite, archive.sqlite3, and Room.sessions_born."""
import json
import sqlite3

import pytest

from engine.room import Room
from engine.state import schema as state_schema
from engine.store import Store
import oc_uncaptured as uc


def make_dbs(tmp_path):
    ledger, history = tmp_path / "usage.sqlite", tmp_path / "archive.sqlite3"
    with sqlite3.connect(ledger) as db:
        db.execute("CREATE TABLE programs (id TEXT PRIMARY KEY, name TEXT, kind TEXT, attribution TEXT)")
        db.execute(
            "CREATE TABLE sessions (id TEXT PRIMARY KEY, backend TEXT, program_root TEXT, conductor_number INTEGER,"
            " seat_role TEXT, agent TEXT, provider TEXT, model TEXT, socket TEXT, first_call REAL, last_call REAL,"
            " parent_session TEXT, title TEXT)"
        )
        db.execute("INSERT INTO programs VALUES ('[ap:AAAAAA]', 'Program A', 'quick', NULL)")
        rows = [  # id, backend, program, n, role, agent, provider, model, socket, first, last, parent, title
            ("ses_never", "opencode", "[ap:AAAAAA]", 1, "seat", "quick-x", "openai", "gpt", "[ap:SOCK01]", 1000.0, 2000.0, None, "never"),
            ("ses_stale", "opencode", "[ap:AAAAAA]", 1, "conductor", "c", "kimi", "k3", None, 1000.0, 5000.0, None, "stale"),
            ("ses_current", "opencode", "[ap:AAAAAA]", 1, "seat", "q", "openai", "gpt", None, 1000.0, 3000.0, None, "current"),
            ("ses_slack", "opencode", None, None, "helper", "h", "go", "ds", None, 1000.0, 3030.0, None, "within a minute"),
            ("cc-claude-never", "claude", "[ap:BBBBBB]", 2, "worker", "quick-opus", "anthropic", "opus", None, 10.0, 20.0, None, "c"),
            ("agy-neon-never", "antigravity", "[ap:AAAAAA]", 1, "worker", "quick-neon", "google", "neon", "[ap:SOCK02]", 1500.0, 2500.0, None, "neon-never"),
            ("agy-neon-current", "antigravity", "[ap:AAAAAA]", 1, "worker", "quick-neon", "google", "neon", None, 1500.0, 2000.0, None, "neon-current"),
        ]
        db.executemany("INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    with sqlite3.connect(history) as db:
        db.execute(
            "CREATE TABLE sessions (key TEXT PRIMARY KEY, backend TEXT, id TEXT, last_at INTEGER, archived_at INTEGER,"
            " pruned_at INTEGER, program_core TEXT, role TEXT, title TEXT)"
        )
        db.executemany(
            "INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?)",
            [
                ("opencode:ses_stale", "opencode", "ses_stale", 4000_000, 4100_000, None, "AAAAAA", "conductor", "stale"),
                ("opencode:ses_current", "opencode", "ses_current", 3000_000, 3100_000, None, "AAAAAA", "seat", "current"),
                ("opencode:ses_slack", "opencode", "ses_slack", 3000_000, 3100_000, None, None, "helper", "slack"),
                ("opencode:ses_hist_only", "opencode", "ses_hist_only", 3000_000, 3100_000, 1, None, "seat", "only in History"),
                ("antigravity:agy-neon-current", "antigravity", "agy-neon-current", 2000_000, 2100_000, None, "AAAAAA", "worker", "neon-current"),
            ],
        )
    return ledger, history


def make_room_store(tmp_path, session_rows):
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    with store.write("state") as tx:
        for row in session_rows:
            tx.execute(
                "INSERT INTO sessions (id, engine, program, socket, parent, role, model, holds_seat, covered_seq,"
                " started_at, close_on_done, label) VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, ?, 0, ?)",
                row,
            )
    return store


def test_cut_symbols_env_override_and_cli_flags_are_gone(monkeypatch):
    assert not hasattr(uc, "opencode_id_time")
    assert not hasattr(uc, "scan_ids")
    assert uc.ALL_BACKENDS == ("opencode", "claude", "antigravity")

    monkeypatch.setenv("OC_USAGE_DB", "/nonexistent/env-override.sqlite")
    args = uc.build_parser().parse_args([])
    assert args.ledger == uc.DEFAULT_LEDGER

    for cut_flag in (["--scan", "."], ["--skip", "foo"], ["--scan-newer", "2026-12-01"]):
        with pytest.raises(SystemExit) as exc:
            uc.build_parser().parse_args(cut_flag)
        assert exc.value.code == 2


def test_never_and_stale_rows_across_all_three_engines(tmp_path):
    ledger, history = make_dbs(tmp_path)
    report = uc.uncaptured(ledger, history, ("opencode",))
    got = {r["id"]: r for r in report["rows"]}
    assert set(got) == {"ses_never", "ses_stale"}
    assert got["ses_never"]["class"] == "never" and got["ses_never"]["history_as_of"] is None
    assert got["ses_never"]["program"] == "AAAAAA" and got["ses_never"]["program_name"] == "Program A"
    assert got["ses_stale"]["class"] == "stale" and got["ses_stale"]["history_as_of"] == 4000.0
    assert report["born_window"] is None
    assert report["horizons"]["opencode"]["ledger_last_call"] == 5000.0
    assert report["horizons"]["opencode"]["history_sessions"] == 4

    all_three = uc.uncaptured(ledger, history, uc.ALL_BACKENDS)
    assert {r["id"] for r in all_three["rows"]} == {"ses_never", "ses_stale", "cc-claude-never", "agy-neon-never"}
    assert all_three["horizons"]["antigravity"]["ledger_sessions"] == 2
    assert all_three["horizons"]["antigravity"]["history_sessions"] == 1


def test_since_and_until_filter_by_activity_without_none_zero_coercion(tmp_path):
    ledger, history = make_dbs(tmp_path)
    with sqlite3.connect(ledger) as db:
        db.execute(
            "INSERT INTO sessions VALUES ('ses_nots','opencode',NULL,NULL,'worker',NULL,NULL,NULL,NULL,NULL,NULL,NULL,'no-ts')"
        )
    assert {r["id"] for r in uc.uncaptured(ledger, history, ("opencode",), since=4500)["rows"]} == {"ses_stale"}
    assert uc.uncaptured(ledger, history, ("opencode",), until=999)["rows"] == []
    # Without bounds, the None-timestamp row is reported as never.
    assert "ses_nots" in {r["id"] for r in uc.uncaptured(ledger, history, ("opencode",))["rows"]}


def test_open_ro_is_read_only_and_passes_no_timeout_kwarg(tmp_path, monkeypatch):
    ledger, _ = make_dbs(tmp_path)
    seen_kwargs = []
    real_connect = sqlite3.connect

    def spy_connect(*args, **kwargs):
        seen_kwargs.append(dict(kwargs))
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(uc.sqlite3, "connect", spy_connect)
    with uc._open_ro(ledger) as db:
        assert seen_kwargs and "timeout" not in seen_kwargs[0]
        with pytest.raises(sqlite3.OperationalError):
            db.execute("CREATE TABLE x (y)")


def test_room_sessions_born_window_pagination_and_fail_closed(tmp_path, capsys):
    ledger, history = make_dbs(tmp_path)
    store = make_room_store(
        tmp_path,
        [
            # Absent from both ledger & history, inside [1000, 3000]
            ("ses_born_oc", "opencode", "[ap:AAAAAA]", "[ap:SKB1]", None, "worker", "gpt-6", 1200.0, "born oc"),
            ("cc-born-claude", "claude", "[ap:AAAAAA]", "[ap:SKB2]", "cc-parent", "worker", "opus", 1800.0, "born claude"),
            ("agy-born-neon", "antigravity", None, "[ap:SKB3]", None, "worker", "neon", 2200.0, "born neon"),
            # Already in ledger -> excluded from born
            ("ses_never", "opencode", "[ap:AAAAAA]", None, None, "seat", "gpt", 1000.0, "in ledger"),
            # Already in history -> excluded from born
            ("ses_hist_only", "opencode", None, None, None, "seat", "gpt", 1500.0, "in history"),
            # Outside [1000, 3000] -> excluded by Room.sessions_born
            ("agy-born-late", "antigravity", None, None, None, "worker", "neon", 5000.0, "outside window"),
        ],
    )
    try:
        real_room = Room.over(store)

        # Force pagination (limit=2) through a thin delegator to prove multi-page cursor iteration.
        calls = []

        class PagedRoom:
            def sessions_born(self, since, until, *, cursor=None):
                calls.append(cursor)
                return real_room.sessions_born(since, until, limit=2, cursor=cursor)

        report = uc.uncaptured(ledger, history, uc.ALL_BACKENDS, since=1000.0, until=3000.0, room=PagedRoom())
        assert len(calls) >= 3  # 5 rows in [1000, 3000] paged 2+2+1
        born = {r["id"]: r for r in report["rows"] if r["class"] == "born"}
        assert set(born) == {"ses_born_oc", "cc-born-claude", "agy-born-neon"}
        assert born["ses_born_oc"]["program"] == "AAAAAA"
        assert born["ses_born_oc"]["program_name"] == "Program A"
        assert born["cc-born-claude"]["backend"] == "claude" and born["cc-born-claude"]["parent"] == "cc-parent"
        assert born["agy-born-neon"]["backend"] == "antigravity" and born["agy-born-neon"]["title"] == "born neon"
        assert report["born_window"] == {"since": 1000.0, "until": 3000.0, "room_sessions": 5}

        # Missing since or until raises ValueError
        with pytest.raises(ValueError, match="explicit --since and --until"):
            uc.uncaptured(ledger, history, uc.ALL_BACKENDS, since=1000.0, room=real_room)
        with pytest.raises(ValueError, match="explicit --since and --until"):
            uc.uncaptured(ledger, history, uc.ALL_BACKENDS, until=3000.0, room=real_room)

        # CLI --include-born refuses missing bounds (exit 2)
        assert uc.main(["--ledger", str(ledger), "--history", str(history), "--include-born", "--since", "2026-12-01"]) == 2
        assert "requires explicit --since and --until" in capsys.readouterr().err

        # CLI --include-born works end-to-end with injected Room and --backend all
        assert (
            uc.main(
                [
                    "--ledger",
                    str(ledger),
                    "--history",
                    str(history),
                    "--backend",
                    "all",
                    "--since",
                    "1970-01-01T00:16:40+00:00",
                    "--until",
                    "1970-01-01T00:50:00+00:00",
                    "--include-born",
                    "--json",
                ],
                room=real_room,
            )
            == 0
        )
        payload = json.loads(capsys.readouterr().out)
        assert {r["id"] for r in payload["rows"] if r["class"] == "born"} == {
            "ses_born_oc",
            "cc-born-claude",
            "agy-born-neon",
        }
    finally:
        store.close()

    # Fail closed when Room returns ok=False
    class FailingRoom:
        def sessions_born(self, since, until, *, cursor=None):
            return {"ok": False, "code": "invalid_argument", "message": "synthetic room refusal"}

    with pytest.raises(RuntimeError, match="synthetic room refusal"):
        uc.uncaptured(ledger, history, uc.ALL_BACKENDS, since=1000.0, until=3000.0, room=FailingRoom())

    assert (
        uc.main(
            [
                "--ledger",
                str(ledger),
                "--history",
                str(history),
                "--since",
                "1970-01-01T00:16:40+00:00",
                "--until",
                "1970-01-01T00:50:00+00:00",
                "--include-born",
            ],
            room=FailingRoom(),
        )
        == 2
    )
    assert "synthetic room refusal" in capsys.readouterr().err


def test_main_prints_json_and_text_and_refuses_a_missing_database(tmp_path, capsys):
    ledger, history = make_dbs(tmp_path)
    assert uc.main(["--ledger", str(ledger), "--history", str(history), "--json"]) == 0
    assert {r["id"] for r in json.loads(capsys.readouterr().out)["rows"]} == {"ses_never", "ses_stale"}
    assert uc.main(["--ledger", str(ledger), "--history", str(history)]) == 0
    text = capsys.readouterr().out
    assert "[ap:AAAAAA] Program A · 2" in text and "never" in text and "socket [ap:SOCK01]" in text
    assert "named" not in text
    assert uc.main(["--ledger", str(tmp_path / "absent.sqlite"), "--history", str(history)]) == 2


def test_render_summarizes_by_backend_and_age_caps_older_and_shows_not_recorded():
    now = 1_800_000_000.0
    rows = []
    # 1 recent (<24h), 1 stale (old), 1 born (recent), 24 old opencode + 3 no-ts claude = 30 total
    rows.append(
        {
            "class": "never",
            "backend": "opencode",
            "id": "ses_recent",
            "program": "PRGREC",
            "program_name": "Recent",
            "role": "seat",
            "agent": "q",
            "model": None,
            "conductor": None,
            "first": now - 300,
            "last": now - 100,
            "history_as_of": None,
            "trimmed": False,
            "socket": None,
            "parent": None,
            "title": "live",
        }
    )
    rows.append(
        {
            "class": "stale",
            "backend": "claude",
            "id": "cc_stale",
            "program": "PRGSTL",
            "program_name": "Stale",
            "role": "worker",
            "agent": "q",
            "model": None,
            "conductor": None,
            "first": now - 20 * 86400,
            "last": now - 10 * 86400,
            "history_as_of": now - 12 * 86400,
            "trimmed": False,
            "socket": None,
            "parent": None,
            "title": "s",
        }
    )
    rows.append(
        {
            "class": "born",
            "backend": "antigravity",
            "id": "agy_born_1",
            "program": "PRGBRN",
            "program_name": "Born",
            "role": None,
            "agent": None,
            "model": None,
            "conductor": None,
            "first": now - 200,
            "last": None,
            "history_as_of": None,
            "trimmed": False,
            "socket": None,
            "parent": None,
            "title": None,
        }
    )
    for i in range(24):
        rows.append(
            {
                "class": "never",
                "backend": "opencode",
                "id": f"ses_old_{i:02d}",
                "program": "PRGOLD",
                "program_name": "Old",
                "role": "seat",
                "agent": "q",
                "model": None,
                "conductor": None,
                "first": now - (10 + i) * 86400,
                "last": now - (10 + i) * 86400,
                "history_as_of": None,
                "trimmed": False,
                "socket": None,
                "parent": None,
                "title": None,
            }
        )
    for i in range(3):
        rows.append(
            {
                "class": "never",
                "backend": "claude",
                "id": f"cc_nots_{i}",
                "program": None,
                "program_name": None,
                "role": "Manager",
                "agent": "m",
                "model": None,
                "conductor": None,
                "first": None,
                "last": None,
                "history_as_of": None,
                "trimmed": False,
                "socket": None,
                "parent": None,
                "title": None,
            }
        )
    report = {
        "ledger": "u",
        "history": "h",
        "horizons": {},
        "born_window": {"since": now - 3600, "until": now, "room_sessions": 1},
        "rows": rows,
    }
    out = uc.render(report, now=now)
    assert "30 uncaptured (antigravity 1 · claude 4 · opencode 25): 28 never · 1 stale · 1 born" in out
    assert "named" not in out
    assert "by age: <24h 2 · 1–7d 0 · >7d 25 · no timestamp 3" in out
    assert "agy_born_1 · born · not recorded · not recorded · born " in out
    assert "ses_recent" in out and "cc_stale" in out
    assert "ses_old_00" in out and "ses_old_16" in out and "ses_old_17" not in out and "cc_nots_0" not in out
    assert "+10 more older sessions · --all" in out

    all_out = uc.render(report, show_all=True, now=now)
    assert "ses_old_23" in all_out and "cc_nots_2" in all_out and "+10 more" not in all_out
