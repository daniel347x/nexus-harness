"""oc_uncaptured: the read-only gap report between the usage ledger and 📦 History."""
import json
import sqlite3

import oc_uncaptured as uc

# A real pair from History: this id was created at 1795298802357 ms.
KNOWN_ID, KNOWN_MS = "ses_dffda454dffeB1YhNASTJ4uwSc", 1795298802357


def make_dbs(tmp_path):
    ledger, history = tmp_path / "usage.sqlite", tmp_path / "archive.sqlite3"
    with sqlite3.connect(ledger) as db:
        db.execute("CREATE TABLE programs (id TEXT PRIMARY KEY, name TEXT, kind TEXT, attribution TEXT)")
        db.execute("CREATE TABLE sessions (id TEXT PRIMARY KEY, backend TEXT, program_root TEXT, conductor_number INTEGER,"
                   " seat_role TEXT, agent TEXT, provider TEXT, model TEXT, socket TEXT, first_call REAL, last_call REAL,"
                   " parent_session TEXT, title TEXT)")
        db.execute("INSERT INTO programs VALUES ('[ap:AAAAAA]', 'Program A', 'quick', NULL)")
        rows = [  # id, backend, program, n, role, agent, provider, model, socket, first, last, parent, title
            ("ses_never", "opencode", "[ap:AAAAAA]", 1, "seat", "quick-x", "openai", "gpt", "[ap:SOCK01]", 1000.0, 2000.0, None, "never"),
            ("ses_stale", "opencode", "[ap:AAAAAA]", 1, "conductor", "c", "kimi", "k3", None, 1000.0, 5000.0, None, "stale"),
            ("ses_current", "opencode", "[ap:AAAAAA]", 1, "seat", "q", "openai", "gpt", None, 1000.0, 3000.0, None, "current"),
            ("ses_slack", "opencode", None, None, "helper", "h", "go", "ds", None, 1000.0, 3030.0, None, "within a minute"),
            ("cc-claude-never", "claude", "[ap:BBBBBB]", 2, "worker", "quick-opus", "anthropic", "opus", None, 10.0, 20.0, None, "c"),
        ]
        db.executemany("INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    with sqlite3.connect(history) as db:
        db.execute("CREATE TABLE sessions (key TEXT PRIMARY KEY, backend TEXT, id TEXT, last_at INTEGER, archived_at INTEGER,"
                   " pruned_at INTEGER, program_core TEXT, role TEXT, title TEXT)")
        db.executemany("INSERT INTO sessions VALUES (?,?,?,?,?,?,?,?,?)", [
            ("opencode:ses_stale", "opencode", "ses_stale", 4000_000, 4100_000, None, "AAAAAA", "conductor", "stale"),
            ("opencode:ses_current", "opencode", "ses_current", 3000_000, 3100_000, None, "AAAAAA", "seat", "current"),
            ("opencode:ses_slack", "opencode", "ses_slack", 3000_000, 3100_000, None, None, "helper", "slack"),
            ("opencode:" + KNOWN_ID, "opencode", KNOWN_ID, 3000_000, 3100_000, 1, None, "seat", "only in History"),
        ])
    return ledger, history


def test_opencode_id_time_reads_the_creation_time():
    assert abs(uc.opencode_id_time(KNOWN_ID, near=1795400000) * 1000 - KNOWN_MS) < 1000
    assert uc.opencode_id_time("cc-not-opencode") is None
    assert uc.opencode_id_time("ses_zzzzzzzzzzzzAAAAAAAAAAAAAA") is None


def test_never_and_stale_rows_grouped_by_program(tmp_path):
    ledger, history = make_dbs(tmp_path)
    report = uc.uncaptured(ledger, history, ("opencode",))
    got = {r["id"]: r for r in report["rows"]}
    assert set(got) == {"ses_never", "ses_stale"}  # current and the one-minute slack are held
    assert got["ses_never"]["class"] == "never" and got["ses_never"]["history_as_of"] is None
    assert got["ses_never"]["program"] == "AAAAAA" and got["ses_never"]["program_name"] == "Program A"
    assert got["ses_stale"]["class"] == "stale" and got["ses_stale"]["history_as_of"] == 4000.0
    assert report["horizons"]["opencode"]["ledger_last_call"] == 5000.0
    assert report["horizons"]["opencode"]["history_sessions"] == 4
    both = uc.uncaptured(ledger, history, ("opencode", "claude"))
    assert {r["id"] for r in both["rows"]} == {"ses_never", "ses_stale", "cc-claude-never"}


def test_since_and_until_filter_by_activity(tmp_path):
    ledger, history = make_dbs(tmp_path)
    assert {r["id"] for r in uc.uncaptured(ledger, history, ("opencode",), since=4500)["rows"]} == {"ses_stale"}
    assert uc.uncaptured(ledger, history, ("opencode",), until=999)["rows"] == []


def test_scan_names_ids_neither_database_knows(tmp_path):
    ledger, history = make_dbs(tmp_path)
    folder = tmp_path / "notes"
    folder.mkdir()
    fresh = "ses_df7a99bccffezGUC7Vtieis70C"
    # The fresh id straddles a block edge; the known one is in History; the skipped file is ignored.
    (folder / "a.txt").write_bytes(b"x" * 10 + fresh.encode() + b" and " + KNOWN_ID.encode() + b" again " + fresh.encode())
    (folder / "mine.jsonl").write_text("ses_df7b68adbffe0HrEAlSuB7wPhC")
    found = uc.scan_ids([str(folder)], ["mine.jsonl"], None, chunk=16)
    assert found[fresh]["count"] == 2 and "ses_df7b68adbffe0HrEAlSuB7wPhC" not in found
    report = uc.uncaptured(ledger, history, ("opencode",), scan=[str(folder)], skip=["mine.jsonl"])
    named = [r for r in report["rows"] if r["class"] == "named"]
    assert [r["id"] for r in named] == [fresh]
    assert named[0]["named_in"]["mentions"] == 2 and named[0]["program"] is None
    assert abs(named[0]["first"] - uc.opencode_id_time(fresh)) < 1


def test_main_prints_json_and_text_and_refuses_a_missing_database(tmp_path, capsys):
    ledger, history = make_dbs(tmp_path)
    assert uc.main(["--ledger", str(ledger), "--history", str(history), "--json"]) == 0
    assert {r["id"] for r in json.loads(capsys.readouterr().out)["rows"]} == {"ses_never", "ses_stale"}
    assert uc.main(["--ledger", str(ledger), "--history", str(history)]) == 0
    text = capsys.readouterr().out
    assert "[ap:AAAAAA] Program A · 2" in text and "never" in text and "socket [ap:SOCK01]" in text
    assert uc.main(["--ledger", str(tmp_path / "absent.sqlite"), "--history", str(history)]) == 2


def test_databases_are_opened_read_only(tmp_path):
    ledger, history = make_dbs(tmp_path)
    with uc._open_ro(ledger) as db:
        try:
            db.execute("CREATE TABLE x (y)")
            assert False, "a read-only connection accepted a write"
        except sqlite3.OperationalError:
            pass


def test_render_summarizes_by_backend_and_age_caps_older_and_keeps_recent_and_stale():
    now = 1_800_000_000.0
    rows = []
    # 1 recent (<24h), 1 stale (old), 24 old opencode + 3 no-ts claude = 29 total
    rows.append({"class": "never", "backend": "opencode", "id": "ses_recent", "program": "PRGREC", "program_name": "Recent",
                 "role": "seat", "agent": "q", "model": None, "conductor": None, "first": now - 300, "last": now - 100,
                 "history_as_of": None, "trimmed": False, "socket": None, "parent": None, "title": "live", "named_in": None})
    rows.append({"class": "stale", "backend": "claude", "id": "cc_stale", "program": "PRGSTL", "program_name": "Stale",
                 "role": "worker", "agent": "q", "model": None, "conductor": None, "first": now - 20 * 86400, "last": now - 10 * 86400,
                 "history_as_of": now - 12 * 86400, "trimmed": False, "socket": None, "parent": None, "title": "s", "named_in": None})
    for i in range(24):
        rows.append({"class": "never", "backend": "opencode", "id": f"ses_old_{i:02d}", "program": "PRGOLD", "program_name": "Old",
                     "role": "seat", "agent": "q", "model": None, "conductor": None,
                     "first": now - (10 + i) * 86400, "last": now - (10 + i) * 86400,
                     "history_as_of": None, "trimmed": False, "socket": None, "parent": None, "title": None, "named_in": None})
    for i in range(3):
        rows.append({"class": "never", "backend": "claude", "id": f"cc_nots_{i}", "program": None, "program_name": None,
                     "role": "Manager", "agent": "m", "model": None, "conductor": None, "first": None, "last": None,
                     "history_as_of": None, "trimmed": False, "socket": None, "parent": None, "title": None, "named_in": None})
    report = {"ledger": "u", "history": "h", "horizons": {}, "rows": rows}
    out = uc.render(report, now=now)
    assert "29 uncaptured (claude 4 · opencode 25): 28 never · 1 stale · 0 named" in out
    assert "by age: <24h 1 · 1–7d 0 · >7d 25 · no timestamp 3" in out
    assert "ses_recent" in out and "cc_stale" in out
    assert "ses_old_00" in out and "ses_old_17" in out and "ses_old_18" not in out and "cc_nots_0" not in out
    assert "+9 more older sessions · --all" in out

    all_out = uc.render(report, show_all=True, now=now)
    assert "ses_old_23" in all_out and "cc_nots_2" in all_out and "+9 more" not in all_out

