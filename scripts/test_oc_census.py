"""P4 S0: one limits table, header-only measurements, report judgment and the daily units."""
from __future__ import annotations

import gzip
import importlib
import json
import os
from pathlib import Path
import sqlite3
import struct
import subprocess
from types import SimpleNamespace

import pytest


NOW = 1_800_000_000.0
DAY = 86400
ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def census():
    # Import in the fixture so the base run shows each missing acceptance, not a collection error.
    return importlib.import_module("oc_census")


def row(id="store:fixture", way="windowed", line=100, **extra):
    return dict(id=id, kind="tree", paths=["~/fixture"], way=way, line=line,
                judged_from="now", owner="[ap:2250HK]", basis="P4 fixture", **extra)


def measured(*rows):
    return {"lines": list(rows), "entries": [], "roots": [], "activations": {}}


def readings(census, line, value, **extra):
    return measured({**line, "value": value, "measured_at": census.stamp(NOW), **extra})


def table(*rows, revision=1):
    return {"revision": revision, "roots": [], "lines": list(rows)}


def reasons(report):
    return {item["reason"] for item in report["items"]}


def test_windowed_line_checks_size_not_rule_health_or_slow_growth(census):
    line = row()
    data = readings(census, line, 150, rule={"at": census.stamp(NOW - 37 * 3600), "ok": True,
                                          "daily": True})
    old = {"at": census.stamp(NOW - 7 * DAY), "lines": [{**line, "value": 0}]}
    report = census.judge(table(line), data, history=[old], now=NOW)
    assert reasons(report) == {"over_line"}
    assert all(item["detail"]["owner"] == "[ap:2250HK]" for item in report["items"])


def test_slow_line_checks_weekly_growth_and_ninety_day_projection(census):
    line = row(way="slow", line=90_000_000)
    old = {"at": census.stamp(NOW - 7 * DAY), "lines": [{**line, "value": 10_000_000}]}
    report = census.judge(table(line), readings(census, line, 17_000_001), history=[old], now=NOW)
    assert reasons(report) == {"not_slow", "heading_past"}
    assert report["items"][0]["detail"]["seven_days_earlier"] == 10_000_000
    assert report["items"][0]["detail"]["projection"] > 90_000_000


def test_before_judged_from_nothing_is_raised(census):
    line = row(judged_from_override=None)
    line.pop("judged_from_override")
    line["judged_from"] = census.stamp(NOW + DAY)
    report = census.judge(table(line), readings(census, line, 10**12,
                          rule={"daily": True, "ok": False, "at": census.stamp(NOW - 40 * 3600)}), now=NOW)
    assert not report["items"]
    assert report["lines"][0]["judgment"] == "not yet judged"


def test_once_per_key_then_a_new_table_revision_raises_afresh(census):
    line = row()
    data = readings(census, line, 101)
    first = census.judge(table(line), data, now=NOW)
    second = census.judge(table(line), data, previous=first, now=NOW + 60)
    third = census.judge(table(line, revision=2), data, previous=second, now=NOW + 120)
    assert len(first["raised"]) == 1 and second["raised"] == []
    assert second["items"][0]["raised_at"] == NOW
    assert third["raised"][0]["key"] == [line["id"], 2, "over_line"]
    assert third["cleared"] == [[line["id"], 1, "over_line"]]
    cleared = census.judge(table(line, revision=2), readings(census, line, 0), previous=third, now=NOW + 180)
    assert cleared["items"] == [] and cleared["cleared"] == [[line["id"], 2, "over_line"]]
    assert census.judge(table(line, revision=2), data, previous=cleared, now=NOW + 240)["raised"]


def test_unknown_measurement_does_not_claim_an_open_cause_has_gone(census):
    line = row()
    previous = census.judge(table(line), readings(census, line, 101), now=NOW)
    unknown = census.judge(table(line), readings(census, line, None, missing="source is unavailable"),
                           previous=previous, now=NOW + 60)
    assert len(unknown["items"]) == 1 and not unknown["cleared"]


def test_file_divergence_is_judged_on_live_bytes(census):
    line = row(kind_override=None, line=20_000_000_000)
    line.pop("kind_override")
    line["kind"] = "sqlite"
    report = census.judge(table(line), readings(census, line, 1_000_000_000,
                          file_bytes=4_000_000_001, free_bytes=3_000_000_001), now=NOW)
    assert reasons(report) == {"file_divergent"}
    assert report["items"][0]["detail"]["tables_command"] == "oc.sh census --tables store:fixture"
    assert report["items"][0]["detail"]["file_bytes"] == 4_000_000_001


def test_sqlite_live_bytes_use_only_the_first_hundred_bytes(census, tmp_path, monkeypatch):
    path = tmp_path / "fixture.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE payload(body BLOB)")
        db.executemany("INSERT INTO payload VALUES (?)", [(b"x" * 5000,)] * 300)
        db.commit()
        db.execute("DELETE FROM payload")
        db.commit()
        page_size = db.execute("PRAGMA page_size").fetchone()[0]
        pages = db.execute("PRAGMA page_count").fetchone()[0]
        free = db.execute("PRAGMA freelist_count").fetchone()[0]
    assert free > 0
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: pytest.fail("census opened a live database"))
    reading = census.sqlite_header(path)
    assert reading["live_bytes"] == (pages - free) * page_size
    assert reading["file_bytes"] == path.stat().st_size and reading["wal_bytes"] == 0


def test_header_accepts_sqlites_65536_byte_page_encoding(census, tmp_path):
    path = tmp_path / "large-page.db"
    header = bytearray(100)
    header[:16] = b"SQLite format 3\0"
    struct.pack_into(">H", header, 16, 1)
    struct.pack_into(">I", header, 28, 10)
    struct.pack_into(">I", header, 36, 3)
    path.write_bytes(header)
    assert census.sqlite_header(path)["live_bytes"] == 7 * 65536


def test_daily_records_use_the_locked_paths_and_fields(census, tmp_path):
    state = tmp_path / ".local/state/opencode-companion"
    records = {
        "history/trim-status.json": {"at": census.stamp(NOW - 37 * 3600), "ok": True,
                                   "last_trim_at": census.stamp(NOW - 40 * DAY), "last_sweep_at": census.stamp(NOW)},
        "usage-horizon/status.json": {"at": census.stamp(NOW), "ok": False, "error": "fixture fold failed"},
    }
    for name, data in records.items():
        path = state / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data))
    config = census.load_table()
    selected = {**config, "roots": [], "lines": [r for r in config["lines"]
                if r["id"] in {"history:trim", "usage:horizon"}]}
    result = census.measure(selected, home=tmp_path, now=NOW, sources={})
    report = census.judge(selected, result, now=NOW)
    assert {i["key"][0]: i["reason"] for i in report["items"]} == {
        "history:trim": "rule_stale", "usage:horizon": "rule_failed"}


@pytest.fixture
def history_rule_case(census, tmp_path):
    """Measure the actual rule graph against one private status record and private store paths."""
    wanted = {'history:trim', 'store:claude-live', 'store:opencode', 'store:neon', 'store:first-inputs'}
    config = census.load_table()
    lines = []
    path = tmp_path / 'trim-status.json'
    for raw in config['lines']:
        if raw['id'] not in wanted:
            continue
        line = {**raw, 'judged_from': 'now'}
        if line['id'] == 'history:trim':
            line['source'] = {**line['source'], 'path': str(path)}
        else:
            folder = tmp_path / line['id'].replace(':', '-')
            folder.mkdir()
            (folder / 'payload').write_bytes(b'x' * 4096)
            line.update(kind='tree', paths=[str(folder)])
        lines.append(line)
    config = {**config, 'roots': [], 'lines': lines}
    assert len(lines) == 5

    def read(record):
        path.write_text(json.dumps(record), encoding='utf-8')
        return config, census.measure(config, home=tmp_path, now=NOW, sources={})

    return read


@pytest.mark.parametrize('mode', ['failed', 'stale'])
@pytest.mark.parametrize('over_line', [False, True])
def test_rule_owner_is_judged_once_without_store_fan_out(census, history_rule_case, mode, over_line):
    record = {
        'at': census.stamp(NOW if mode == 'failed' else NOW - 37 * 3600),
        'ok': mode != 'failed',
        'purge': {'failures_count': 50, 'failures': [{'reason': 'Observed purge failure'}], 'held': 422},
    }
    config, data = history_rule_case(record)
    if over_line:
        neon = next(line for line in data['lines'] if line['id'] == 'store:neon')
        neon['value'] = neon['line'] + 1
    report = census.judge(config, data, now=NOW)
    reason = 'rule_failed' if mode == 'failed' else 'rule_stale'
    expected = {('history:trim', reason)}
    if over_line:
        expected.add(('store:neon', 'over_line'))
    assert {(item['key'][0], item['reason']) for item in report['items']} == expected
    rule_item = next(item for item in report['items'] if item['key'][0] == 'history:trim')
    assert rule_item['detail']['record'] == record
    assert 'rule' not in rule_item['detail']
    assert rule_item['detail']['owner'] == next(
        line['owner'] for line in config['lines'] if line['id'] == 'history:trim')


def test_rule_owner_record_is_not_copied_into_store_references(census, history_rule_case):
    record = {'at': census.stamp(NOW), 'ok': False, 'error': 'Observed sweep failure'}
    config, data = history_rule_case(record)
    by_id = {line['id']: line for line in data['lines']}
    assert by_id['history:trim']['record'] == record
    assert 'rule' not in by_id['history:trim']
    for line in config['lines']:
        if line['id'] != 'history:trim':
            assert by_id[line['id']]['rule'] == 'history:trim'
            assert 'record' not in by_id[line['id']]


def test_rule_owner_notice_is_once_per_key_and_clears_normally(census, history_rule_case):
    record = {'at': census.stamp(NOW), 'ok': False, 'error': 'Observed sweep failure'}
    config, data = history_rule_case(record)
    sent = []

    def send_notice(**kwargs):
        sent.append(json.loads(kwargs['body']))

    first = census.judge(config, data, now=NOW)
    census.publish_items(first, send_notice=send_notice)
    assert len(sent) == 1 and sent[0]['item']['key'][0] == 'history:trim'
    second = census.judge(config, data, previous=first, now=NOW + 60)
    census.publish_items(second, previous=first, send_notice=send_notice)
    assert len(sent) == 1 and second['raised'] == []
    config, clear_data = history_rule_case({**record, 'ok': True})
    clear = census.judge(config, clear_data, previous=second, now=NOW + 120)
    census.publish_items(clear, previous=second, send_notice=send_notice)
    assert len(sent) == 2 and sent[-1]['action'] == 'clear'
    assert sent[-1]['key'] == ['history:trim', config['revision'], 'rule_failed']


def test_absent_activation_sources_are_reported_without_a_fabricated_clock(census, tmp_path):
    line = row()
    line["judged_from"] = {"activation": "S4", "after_days": 14}
    report = census.judge(table(line), readings(census, line, 10**12), now=NOW)
    assert report["items"] == [] and report["lines"][0]["judgment"] == "pending activation"


def test_tree_walk_uses_allocated_bytes_excludes_questions_and_does_not_follow_links(census, tmp_path, monkeypatch):
    root = tmp_path / "cache"
    questions = root / "v2/questions"
    questions.mkdir(parents=True)
    (root / "a").write_bytes(b"x" * 8192)
    (questions / "q.json").write_bytes(b"y" * 12288)
    (root / "loop").symlink_to(root, target_is_directory=True)
    folder_line = row(paths_override=None)
    folder_line.pop("paths_override")
    folder_line.update(paths=[str(root)], exclude=[str(questions)])
    question_line = {**row(id="store:questions", way="archive"), "paths": [str(questions)]}
    config = {**table(folder_line, question_line), "roots": [str(root)]}
    real_scan, counts = os.scandir, {}

    def scan(path):
        path = str(path)
        counts[path] = counts.get(path, 0) + 1
        return real_scan(path)

    monkeypatch.setattr(os, "scandir", scan)
    data = census.measure(config, home=tmp_path, now=NOW, sources={})
    sizes = {r["id"]: r["value"] for r in data["lines"]}
    expected = sum(p.lstat().st_blocks * 512 for p in (root, root / "a", root / "v2", root / "loop"))
    assert sizes[folder_line["id"]] == expected
    assert sizes["store:questions"] == sum(p.lstat().st_blocks * 512 for p in (questions, questions / "q.json"))
    assert all(n == 1 for n in counts.values())
    assert {r["name"] for r in data["entries"]} == {"a", "v2", "loop"}


def test_unclassed_entry_uses_the_tables_slow_default(census, tmp_path):
    root = tmp_path / "state"
    root.mkdir()
    (root / "new-store").mkdir()
    (root / "new-store/payload").write_bytes(b"x" * 8192)
    config = {**table(), "roots": [str(root)], "entry_default": {
        "id": "store:unclassed:{path}", "kind": "tree", "way": "slow", "line": None,
        "judged_from": "now", "owner": "watch", "basis": "P4 section 4.2",
        "growth_7d": 6_000_000}}
    data = census.measure(config, home=tmp_path, now=NOW, sources={})
    entry = data["entries"][0]
    assert entry["classes"] == [] and data["lines"][0]["unclassed"]
    old = {"at": census.stamp(NOW - 7 * DAY), "lines": [{**data["lines"][0], "value": -7_000_000}]}
    assert reasons(census.judge(config, data, history=[old], now=NOW)) == {"unclassed_growth"}


def test_process_memory_matches_executable_path_not_a_similar_name(census, tmp_path):
    proc = tmp_path / "proc"
    for pid, exe, pages in ((11, "/opt/opencode-pty", 40), (12, "/opt/not-opencode-pty", 99)):
        folder = proc / str(pid)
        folder.mkdir(parents=True)
        (folder / "exe").symlink_to(exe)
        (folder / "cmdline").write_bytes(exe.encode() + b"\0daemon\0")
        (folder / "statm").write_text(f"100 {pages} 0 0 0 0 0")
    line = row(id="pty")
    line.update(kind="process", source={"executable_paths": ["/opt/opencode-pty"], "args": ["daemon"]})
    result = census.measure(table(line), home=tmp_path, proc=proc, sources={}, now=NOW)["lines"][0]
    assert result["value"] == 40 * os.sysconf("SC_PAGE_SIZE") and result["pids"] == [11]


def _census_process_config():
    full = json.loads((ROOT / "config" / "census.json").read_text(encoding="utf-8"))
    proc_lines = [line for line in full["lines"] if line.get("kind") == "process"]
    assert {line["id"] for line in proc_lines} == {
        "memory:host", "memory:opencode", "memory:app", "memory:keeper", "memory:proxy", "pty",
    }
    return {"revision": full["revision"], "roots": [], "lines": proc_lines}


def _stat_with_other_uid(st: os.stat_result) -> os.stat_result:
    values = list(st)
    values[4] = 0 if os.geteuid() != 0 else os.geteuid() + 1
    return os.stat_result(values)


@pytest.mark.parametrize("denied_field, extra_target, unknown_line, extra_match", [
    pytest.param("exe", None, None, None, id="unrelated-exe"),
    pytest.param("exe", "memory:host", "memory:host", None, id="unresolved-exe"),
    pytest.param("argv", "memory:opencode", "memory:opencode", None, id="unresolved-argv"),
    pytest.param("rss", "memory:host", "memory:host", "memory:host", id="matched-rss"),
    pytest.param("comm", "memory:host", "memory:host", None, id="required-comm"),
    pytest.param("comm", "memory:app", None, "memory:app", id="unused-comm"),
])
def test_census_process_lines_survive_unrelated_root_permission_denied_and_measure_all_six(
    census, tmp_path, monkeypatch, denied_field, extra_target, unknown_line, extra_match
):
    """A denied own-UID field affects only totals whose existing predicates need it.

    Procfs iteration order is not a matching or reporting contract.
    """
    from adapters import os_probes

    config = _census_process_config()
    proc = tmp_path / "proc"
    other = proc / "1"
    other.mkdir(parents=True)
    (other / "exe").symlink_to("/sbin/init")
    fixtures = [
        ("memory:host", 101, "/usr/bin/python3", "python3",
         ["/usr/bin/python3", "/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/claude_host.py"], 100),
        ("memory:opencode", 102, "/usr/local/bin/opencode", "opencode",
         ["/usr/local/bin/opencode", "serve", "--port", "4096"], 200),
        ("memory:app", 103, "/usr/bin/python3", "python3",
         ["/usr/bin/python3", "/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/transcription-pane/server.py"], 300),
        ("memory:keeper", 104, "/usr/bin/python3", "python3",
         ["/usr/bin/python3", "/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc_engine.py", "run"], 400),
        ("memory:proxy", 105, "/usr/bin/python3", "python3",
         ["/usr/bin/python3", "/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/proxy/oc_payload_proxy.py"], 500),
        ("pty", 106, "/usr/local/bin/opencode-pty", "opencode-pty",
         ["/usr/local/bin/opencode-pty", "daemon"], 600),
    ]
    for _line_id, pid, exe, comm, argv, pages in fixtures:
        folder = proc / str(pid)
        folder.mkdir(parents=True)
        (folder / "exe").symlink_to(exe)
        (folder / "cmdline").write_bytes(b"\0".join(arg.encode("utf-8") for arg in argv) + b"\0")
        (folder / "statm").write_text(f"{pages * 2} {pages} 0 0 0 0 0\n", encoding="utf-8")
        (folder / "comm").write_text(f"{comm}\n", encoding="utf-8")

    if extra_target:
        _, _, exe, comm, argv, _ = next(f for f in fixtures if f[0] == extra_target)
    else:
        exe, comm, argv = "/usr/lib/systemd/systemd", "(sd-pam)", ["(sd-pam)"]
    extra = proc / "107"
    extra.mkdir()
    (extra / "exe").symlink_to(exe)
    (extra / "cmdline").write_bytes(b"\0".join(arg.encode("utf-8") for arg in argv) + b"\0")
    (extra / "statm").write_text("46 23 0 0 0 0 0\n", encoding="utf-8")
    (extra / "comm").write_text(f"{comm}\n", encoding="utf-8")
    denied_path = extra / {"exe": "exe", "argv": "cmdline", "rss": "statm", "comm": "comm"}[denied_field]
    denial = PermissionError(13, "fixture census field denied", str(denied_path))
    real_readlink, real_read_bytes, real_read_text = os.readlink, Path.read_bytes, Path.read_text
    field_reads = []

    def readlink(path, *args, **kwargs):
        field_reads.append(Path(path))
        if Path(path) == denied_path:
            raise denial
        return real_readlink(path, *args, **kwargs)

    def read_bytes(path, *args, **kwargs):
        field_reads.append(path)
        if path == denied_path:
            raise denial
        return real_read_bytes(path, *args, **kwargs)

    def read_text(path, *args, **kwargs):
        field_reads.append(path)
        if path == denied_path:
            raise denial
        return real_read_text(path, *args, **kwargs)

    monkeypatch.setattr(os, "readlink", readlink)
    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    monkeypatch.setattr(Path, "read_text", read_text)
    real_lstat = os.lstat

    def fake_lstat(path, *args, **kwargs):
        st = real_lstat(path, *args, **kwargs)
        if Path(path) == other:
            return _stat_with_other_uid(st)
        return st

    monkeypatch.setattr(os, "lstat", fake_lstat)
    page_size = os.sysconf("SC_PAGE_SIZE")
    other.chmod(0o000)
    try:
        if os.geteuid() != 0:
            with pytest.raises(PermissionError):
                os.readlink(other / "exe")
        measured_data = census.measure(config, home=tmp_path, proc=proc, sources={}, now=NOW)
        report = census.judge(config, measured_data, now=NOW)
        assert measured_data["source_errors"] == {}
        by_id = {entry["id"]: entry for entry in report["lines"]}
        for line_id, pid, _exe, _comm, _argv, pages in fixtures:
            entry = by_id[line_id]
            assert sorted(entry["pids"]) == [pid] + ([107] if line_id == extra_match else [])
            if line_id == unknown_line:
                assert entry["value"] is None
                assert entry["judgment"] == "unknown"
                assert "107" in entry["missing"] and denied_field in entry["missing"]
                assert str(denial) in entry["missing"]
            else:
                assert entry["value"] == (pages + (23 if line_id == extra_match else 0)) * page_size
                assert entry["judgment"] == "clear"
                assert "missing" not in entry
        assert report["items"] == []
        assert all(field_reads.count(extra / name) == 1 for name in ("exe", "cmdline", "statm", "comm"))

        # The adapter retains observed fields and the denied field's OS error, without a stand-in value.
        samples = {sample.pid: sample for sample in os_probes.list_processes(proc_root=proc)}
        assert set(samples) == {101, 102, 103, 104, 105, 106, 107}
        extra_sample = samples[107]
        expected = {"exe": exe, "argv": tuple(argv), "rss": 23 * page_size, "comm": comm}
        expected[denied_field] = None
        assert {name: getattr(extra_sample, name) for name in expected} == expected
        assert set(extra_sample.field_errors) == {denied_field}
        assert str(denial) in extra_sample.field_errors[denied_field]

        over_pages = (2_147_483_648 // page_size) + 1
        (proc / "101" / "statm").write_text(f"{over_pages * 2} {over_pages} 0 0 0 0 0\n", encoding="utf-8")
        crossed_data = census.measure(config, home=tmp_path, proc=proc, sources={}, now=NOW)
        crossed_report = census.judge(config, crossed_data, now=NOW)
    finally:
        other.chmod(0o700)
    crossed_by_id = {entry["id"]: entry for entry in crossed_report["lines"]}
    assert crossed_by_id["memory:host"]["judgment"] == (
        "unknown" if unknown_line == "memory:host" else "crossed")
    assert reasons(crossed_report) == (set() if unknown_line == "memory:host" else {"over_line"})
    assert all(crossed_by_id[line_id]["judgment"] == ("unknown" if line_id == unknown_line else "clear")
               for line_id, *_ in fixtures if line_id != "memory:host")


@pytest.mark.parametrize("known_field, known_value", [
    ("exe", "/usr/bin/sleep"),
    ("comm", "sleep"),
    ("argv", ("/usr/bin/python3", "/other/script.py")),
])
def test_process_reading_known_mismatch_outweighs_other_unknown_fields(census, tmp_path, known_field, known_value):
    """Any observed mismatch excludes the row, regardless of predicate evaluation order."""
    source = {"executable_paths": ["/usr/bin/python3"], "comm_patterns": ["python*"],
              "script_paths": ["/target/script.py"], "args": ["run"]}
    observed = {"pid": 10, "exe": "/usr/bin/python3", "comm": "python3",
                "argv": ("/usr/bin/python3", "/target/script.py", "run"), "rss": 123}
    hidden = {"pid": 11, "exe": None, "comm": None, "argv": None, "rss": None,
              "field_errors": {name: "PermissionError: fixture denied" for name in ("exe", "comm", "argv", "rss")}}
    hidden[known_field] = known_value
    assert census._process_reading(source, [observed, hidden], tmp_path) == {"value": 123, "pids": [10]}


def test_process_reading_observed_empty_values_and_zero_are_not_unknown(census, tmp_path):
    from adapters.os_probes import ProcessSample

    sample = ProcessSample(pid=10, exe="/usr/bin/python3", argv=(), rss=0, comm="")
    source = {"executable_paths": ["/usr/bin/python3"], "comm_patterns": ["*"]}
    assert census._process_reading(source, [sample], tmp_path) == {"value": 0, "pids": [10]}
    source["args"] = ["run"]
    assert census._process_reading(source, [sample], tmp_path) == {
        "value": None, "pids": [], "missing": "no process matched the executable path"}


def test_process_reading_ignores_unrequired_unknown_fields_but_not_rss(census, tmp_path):
    source = {"executable_paths": ["/usr/bin/python3"]}
    sample = {"pid": 10, "exe": "/usr/bin/python3", "argv": None, "comm": None, "rss": 123,
              "field_errors": {"argv": "PermissionError: arguments denied", "comm": "PermissionError: name denied"}}
    assert census._process_reading(source, [sample], tmp_path) == {"value": 123, "pids": [10]}
    sample["rss"] = None
    sample["field_errors"]["rss"] = "PermissionError: resident pages denied"
    reading = census._process_reading(source, [sample], tmp_path)
    assert reading["value"] is None and reading["pids"] == [10]
    assert reading["missing"] == "PID 10 rss: PermissionError: resident pages denied"


def test_census_completed_own_user_scan_with_no_match_remains_unknown_not_zero(
    census, tmp_path, monkeypatch
):
    config = _census_process_config()
    proc = tmp_path / "proc"
    other = proc / "1"
    other.mkdir(parents=True)
    (other / "exe").symlink_to("/sbin/init")
    unrelated = proc / "99"
    unrelated.mkdir(parents=True)
    (unrelated / "exe").symlink_to("/usr/bin/sleep")
    (unrelated / "cmdline").write_bytes(b"/usr/bin/sleep\060\0")
    (unrelated / "statm").write_text("10 5 0 0 0 0 0\n", encoding="utf-8")
    (unrelated / "comm").write_text("sleep\n", encoding="utf-8")

    real_lstat = os.lstat

    def fake_lstat(path, *args, **kwargs):
        st = real_lstat(path, *args, **kwargs)
        if Path(path) == other:
            return _stat_with_other_uid(st)
        return st

    monkeypatch.setattr(os, "lstat", fake_lstat)
    other.chmod(0o000)
    try:
        measured_data = census.measure(config, home=tmp_path, proc=proc, sources={}, now=NOW)
        report = census.judge(config, measured_data, now=NOW)
        previous = {
            "items": [{
                "key": ["memory:host", config["revision"], "over_line"],
                "reason": "over_line",
                "raised_at": NOW - 3600,
                "detail": {"owner": "[ap:2250HK]"},
                "disposed": None,
            }]
        }
        retained = census.judge(config, measured_data, previous=previous, now=NOW + 60)
    finally:
        other.chmod(0o700)
    assert measured_data["source_errors"] == {}
    assert len(report["lines"]) == 6
    for entry in report["lines"]:
        assert entry["value"] is None
        assert entry["pids"] == []
        assert entry["missing"] == "no process matched the executable path"
        assert entry["judgment"] == "unknown"
    assert len(retained["items"]) == 1
    assert retained["items"][0]["key"] == ["memory:host", config["revision"], "over_line"]
    assert retained["cleared"] == []


def sample(at, *, available=60 * 1024, lag=0, stall=0, busy=0):
    return {"t": at, "at": "", "interval_s": 60, "mem": {"available_mb": available},
            "claude_host": {"loop_lag_max_ms": lag, "worst_step_ms": stall, "busy_pct": busy}}


def test_memory_requires_consecutive_low_samples_spanning_ten_minutes(census, tmp_path):
    line = row(id="memory:available")
    line.update(kind="status", source={"type": "vitals_memory"}, way="alarm", line=50 * (1 << 30))
    config = table(line)
    nine = [sample(NOW - n * 60, available=49 * 1024) for n in range(10)]
    ten = nine + [sample(NOW - 600, available=49 * 1024)]
    for samples, crossed in ((nine, False), (ten, True),
                             ([*ten[:5], sample(NOW - 300), *ten[6:]], False),
                             ([ten[0], ten[-1]], False)):
        data = census.measure(config, home=tmp_path, now=NOW, sources={"vitals": samples})
        assert bool(census.judge(config, data, now=NOW)["items"]) == crossed


@pytest.mark.parametrize("change", [{"stall": 2000}, {"lag": 501}, {"busy": 20.1}])
def test_loop_uses_stall_p99_lag_and_hourly_mean(census, tmp_path, change):
    line = row(id="loop")
    line.update(kind="status", source={"type": "vitals_loop"}, way="alarm", judged_from="now",
                line={"stall_ms": 2000, "lag_p99_ms": 500, "hourly_busy_pct": 20})
    samples = [sample(NOW - n * 60, **change) for n in range(60)]
    data = census.measure(table(line), home=tmp_path, now=NOW, sources={"vitals": samples})
    assert reasons(census.judge(table(line), data, now=NOW)) == {"over_line"}


def test_map_clock_is_oldest_unrefreshed_first_parent_commit_not_the_mark_age(census, tmp_path, monkeypatch):
    def run(argv, **kwargs):
        if "rev-parse" in argv:
            output = "new\n"
        elif "rev-list" in argv:
            output = "first\nnew\n"
        elif "show" in argv:
            output = str(int(NOW - 60)) + "\n"
        else:
            pytest.fail(str(argv))
        return subprocess.CompletedProcess(argv, 0, output, "")

    monkeypatch.setattr(census.subprocess, "run", run)
    record = {"at": census.stamp(NOW - 100 * DAY), "ok": True, "refreshed_through": "old"}
    reading = census.map_reading(record, tmp_path, NOW)
    assert reading["behind_seconds"] == 60 and reading["oldest_unrefreshed"] == "first"
    line = row(id="map:behind")
    line.update(kind="status", source={"type": "map"}, way="alarm", line=DAY)
    assert not census.judge(table(line), readings(census, line, 60, record=record), now=NOW)["items"]
    bad = census.judge(table(line), readings(census, line, DAY + 1, record=record), now=NOW)
    assert reasons(bad) == {"over_line"}
    assert "rule_stale" not in reasons(bad)


def test_backup_results_duration_and_missing_peak(census, tmp_path):
    line = row(id="backup:{unit}")
    line.update(kind="status", source={"type": "backup_units"}, way="alarm",
                line={"daily_seconds": 2700})
    units = [{"Id": "wsl-backup-daily.service", "Result": "timeout", "started_at": NOW - 4000,
              "duration_seconds": 2800, "MemoryPeak": "[not set]"}]
    config = table(line)
    data = census.measure(config, home=tmp_path, sources={"units": units, "backup_success": {}}, now=NOW)
    assert reasons(census.judge(config, data, now=NOW)) == {"unit_failed", "run_long"}
    assert data["lines"][0]["memory_peak"] is None
    units[0]["duration_seconds"] = 1200
    data = census.measure(config, home=tmp_path,
                          sources={"units": units, "backup_success": {"daily": NOW - 1000}}, now=NOW)
    assert census.judge(config, data, now=NOW)["items"] == []


def backup_unaccounted_line(path):
    return {**row(id="backup:unaccounted"), "kind": "status",
            "source": {"type": "backup_unaccounted", "path": str(path)},
            "way": "alarm", "line": {"max_unaccounted": 0}, "owner": "the Manager on duty",
            "basis": "section 5.11"}


def test_backup_unaccounted_reads_health_json_and_crosses_only_above_the_line(census, tmp_path):
    receipts = tmp_path / "WSL-Backup/receipts"
    receipts.mkdir(parents=True)
    health = receipts / "health.json"
    line = backup_unaccounted_line(health)
    config = table(line)
    # Live health.json rows (backup.engine.scan_unaccounted / UnaccountedEntry, §5.6) key the path "canonical_path".
    health.write_text(json.dumps({"state": "degraded", "unaccounted_count": 2, "unaccounted": [
        {"canonical_path": "/home/x/one"}, {"canonical_path": "/home/x/two"}]}))
    data = census.measure(config, home=tmp_path, now=NOW)
    assert data["lines"][0]["value"] == 2 and data["lines"][0]["state"] == "degraded"
    report = census.judge(config, data, now=NOW)
    assert reasons(report) == {"unaccounted"}
    detail = report["items"][0]["detail"]
    assert detail["unaccounted_paths"] == ["/home/x/one", "/home/x/two"]
    assert detail["command"] == "oc.sh backup unaccounted"
    assert detail["owner"] == "the Manager on duty"
    assert detail["state"] == "degraded"

    health.write_text(json.dumps({"state": "ok", "unaccounted_count": 0, "unaccounted": []}))
    assert census.judge(config, census.measure(config, home=tmp_path, now=NOW), now=NOW)["items"] == []

    # A legacy receipt row keyed "path" still names its path.
    health.write_text(json.dumps({"state": "ok", "unaccounted_count": 1,
                                  "unaccounted": [{"path": "/home/x/legacy"}]}))
    detail = census.judge(config, census.measure(config, home=tmp_path, now=NOW), now=NOW)["items"][0]["detail"]
    assert detail["unaccounted_paths"] == ["/home/x/legacy"]

    # Without unaccounted_count the rows themselves are the count; the raised detail keeps at most twelve paths.
    health.write_text(json.dumps({"state": "ok", "unaccounted": [
        {"canonical_path": f"/p{i}"} for i in range(15)]}))
    data = census.measure(config, home=tmp_path, now=NOW)
    assert data["lines"][0]["value"] == 15
    detail = census.judge(config, data, now=NOW)["items"][0]["detail"]
    assert detail["unaccounted_paths"] == [f"/p{i}" for i in range(12)]

    # Missing is absent/unknown; corrupt JSON records named source_error, never a false clear.
    health.unlink()
    missing = census.judge(config, census.measure(config, home=tmp_path, now=NOW), now=NOW)
    assert missing["lines"][0]["judgment"] == "unknown" and missing["items"] == []
    assert "source_error" not in missing["lines"][0]
    health.write_text("{not json")
    unreadable_measured = census.measure(config, home=tmp_path, now=NOW)
    assert "backup_health" in unreadable_measured["source_errors"]
    unreadable = census.judge(config, unreadable_measured, now=NOW)
    assert unreadable["lines"][0]["judgment"] == "unknown" and unreadable["items"] == []
    assert "json_unreadable" in unreadable["lines"][0]["source_error"]


def test_scan_unaccounted_entries_flow_into_census_detail_without_key_drift(census, tmp_path):
    """The real producer's UnaccountedEntry dict reaches judge's detail through "canonical_path" unchanged."""
    import sys
    from types import SimpleNamespace

    scripts = Path(__file__).resolve().parent
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    from backup import engine as backup_engine
    from backup.health import ItemNotice

    home = tmp_path / "home"
    rogue = home / ".config" / "rogue-entry"
    rogue.mkdir(parents=True)
    (rogue / "payload.bin").write_text("x", encoding="utf-8")
    # scan_unaccounted's watched-root leg needs a real Catalog; the degraded_capture leg (a persistent
    # cataloged notice, §5.6 rule 6) is the same UnaccountedEntry shape and needs only these attributes.
    catalog = SimpleNamespace(home=home, watched_roots=[], groups={},
                              decisions_dir=tmp_path / "decisions", state_dir=tmp_path / "state")
    notice = ItemNotice(code="parse_check_fallback", group="A", path=str(rogue),
                        detail="fixture notice", first_seen="2026-12-09T00:00:00Z", consecutive=2)
    entries = backup_engine.scan_unaccounted(catalog, tmp_path / "decisions", [notice],
                                            persist_seen=False)
    assert len(entries) == 1
    entry = entries[0]
    assert entry["canonical_path"] == str(rogue.resolve())
    assert "path" not in entry

    receipts = tmp_path / "WSL-Backup/receipts"
    receipts.mkdir(parents=True)
    health = receipts / "health.json"
    health.write_text(json.dumps({"state": "degraded", "unaccounted_count": 1,
                                  "unaccounted": entries}))
    line = backup_unaccounted_line(health)
    config = table(line)
    report = census.judge(config, census.measure(config, home=tmp_path, now=NOW), now=NOW)
    assert reasons(report) == {"unaccounted"}
    assert report["items"][0]["detail"]["unaccounted_paths"] == [entry["canonical_path"]]


def test_new_backup_config_lines_are_the_locked_section_5_11_ones(census):
    lines = {line["id"]: line for line in json.loads((ROOT / "config/census.json").read_text())["lines"]}
    unaccounted = lines["backup:unaccounted"]
    assert unaccounted["kind"] == "status" and unaccounted["way"] == "alarm"
    assert unaccounted["source"] == {"type": "backup_unaccounted",
                                     "path": "/mnt/e/WSL-Backup/receipts/health.json"}
    assert unaccounted["line"] == {"max_unaccounted": 0}
    assert unaccounted["judged_from"] == "now" and unaccounted["owner"] == "the Manager on duty"
    decisions = lines["store:backup-decisions"]
    assert decisions["kind"] == "tree" and decisions["way"] == "windowed"
    assert decisions["paths"] == ["~/.local/state/opencode-companion/backup"]
    assert decisions["line"] == 100_000_000 and decisions["judged_from"] == "now"
    assert decisions["owner"] == "the Manager on duty"


def test_census_owners_follow_the_recorded_manager_assignment(census):
    config = census.load_table()
    lines = {line['id']: line for line in config['lines']}
    assigned = set('''
        store:claude-live store:opencode store:opencode-side store:usage store:tap
        store:view-summaries store:view-questions store:memory-cap store:history
        history:trim usage:horizon backup:{unit} backup:store backup:disk
        memory:available memory:host memory:opencode memory:app memory:keeper
        memory:proxy pty loop map:behind store:first-inputs store:nexus-data
        nexus:write nexus:view store:runtime-source runtime:prune store:claude-side
        log:journal store:neon store:neon-index store:engine store:backup-decisions
    '''.split())
    cited = {line['id'] for line in config['lines'] if 'DR-20261221-109' in line['basis']}
    assert cited == assigned
    assert all(lines[line_id]['owner'] == 'the Manager on duty' for line_id in assigned)
    assert config['entry_default']['owner'] == 'the Manager on duty'
    assert 'DR-20261221-109' in config['entry_default']['basis']
    assert {line['id'] for line in config['lines'] if line['owner'] == 'b196a429'} == {
        'store:memory-index', 'store:memory-vectors', 'store:memory-state',
        'store:memory-claims', 'memory:trim',
    }
    assert {line['owner'] for line in config['lines']} == {'the Manager on duty', 'b196a429'}
    rule = {**lines['history:trim'], 'judged_from': 'now', 'value': NOW,
            'record': {'at': census.stamp(NOW), 'ok': False}}
    report = census.judge(table(rule), measured(rule), now=NOW)
    assert report['items'][0]['detail']['owner'] == 'the Manager on duty'


def test_backup_config_uses_the_catalog_loader_directly(census, monkeypatch):
    import sys
    import types
    from backup import catalog
    shim = types.ModuleType("oc_backup")
    monkeypatch.setitem(sys.modules, "oc_backup", shim)
    config = census._backup_config()
    assert config and str(config.local_root) == json.loads((ROOT / "config/backup.json").read_text())["local_root"]
    sentinel = object()
    calls = []
    monkeypatch.setattr(catalog, "load_catalog", lambda *a, **k: calls.append(True) or sentinel)
    assert census._backup_config() is sentinel and calls == [True]


def test_backup_success_reads_strict_health_v2_tiers_without_legacy_fallback(census, tmp_path):
    root = tmp_path / "WSL-Backup"
    receipts = root / "receipts"
    receipts.mkdir(parents=True)
    (receipts / "health.json").write_text(json.dumps({
        "schema": "backup-health/2", "schema_version": 2, "tiers": {
            "15m": {"last_good_at": "2027-01-15T07:45:00Z", "last_outcome": "ok"},
            "1h": {"last_good_at": "2027-01-15T07:05:00Z", "last_outcome": "degraded"},
            "6h": {"last_good_at": "2027-01-14T20:20:00Z", "last_outcome": "red"},
            "library": {"last_good_at": "2027-01-14T09:40:00Z", "last_outcome": "ok"},
        }}))
    assert census._backup_success({"local_root": str(root)}) == {
        "15m": census.epoch("2027-01-15T07:45:00Z"),
        "1h": census.epoch("2027-01-15T07:05:00Z"),
        "library": census.epoch("2027-01-14T09:40:00Z"),
    }
    # An absent health.json has no legacy snapshot-receipt or library-*.json fallback.
    (receipts / "health.json").unlink()
    snap = root / "snapshots" / "20270114T2000Z-6h-usage"
    snap.mkdir(parents=True)
    (snap / "receipt.json").write_text(json.dumps(
        {"started_at": "2027-01-14T20:00:00Z", "groups": {"E": {"status": "ok"}}}))
    (receipts / "library-20270114.json").write_text(json.dumps(
        {"outcome": "ok", "started_at": "2027-01-14T09:30:00Z"}))
    assert census._backup_success({"local_root": str(root)}) == {}


def test_backup_library_unit_is_discovered_and_judged_without_a_duration_line(census, monkeypatch, tmp_path):
    names = ["wsl-backup-daily.service", "wsl-backup-library.service"]

    def run(argv, **kwargs):
        if argv[:2] == ["systemctl", "list-unit-files"]:
            return subprocess.CompletedProcess(argv, 0, "\n".join(name + " static -" for name in names), "")
        assert argv[:2] == ["systemctl", "show"] and all(name in argv for name in names)
        blocks = ["Id=wsl-backup-daily.service\nLoadState=loaded\nActiveState=inactive\nResult=success\n"
                  "MemoryPeak=[not set]\n",
                  "Id=wsl-backup-library.service\nLoadState=loaded\nActiveState=failed\nResult=timeout\n"
                  "MemoryPeak=[not set]\n"]
        return subprocess.CompletedProcess(argv, 0, "\n".join(blocks), "")

    monkeypatch.setattr(census.subprocess, "run", run)
    assert {r["Id"] for r in census._unit_rows(NOW)} == set(names)
    line = {**row(id="backup:{unit}"), "kind": "status", "source": {"type": "backup_units"},
            "way": "alarm", "line": {"daily_seconds": 2700}}
    data = census.measure(table(line), home=tmp_path,
                          sources={"units": census._unit_rows(NOW), "backup_success": {}}, now=NOW)
    rows = {reading["id"]: reading for reading in data["lines"]}
    library = rows["backup:wsl-backup-library"]
    assert library["unit_failed"] is True and library["daily"] is False
    assert library["duration_seconds"] is None, "the Library unit adds no new duration line"
    assert rows["backup:wsl-backup-daily"]["unit_failed"] is False
    assert reasons(census.judge(table(line), data, now=NOW)) == {"unit_failed"}
    line = row()
    report = census.judge(table(line), readings(census, line, 101), now=NOW)
    sent = []

    def fake_send(**kwargs):
        sent.append(kwargs)
        return ({"id": len(sent), "key": kwargs["key"]}, True)

    census.publish_items(report, send_notice=fake_send)
    assert len(sent) == 1 and sent[0]["to"] == "role:inbox" and sent[0]["kind"] == "notice"
    assert sent[0]["attested_actor"] is True and sent[0]["act"] == "notice"
    assert json.loads(sent[0]["body"])["item"]["key"] == [line["id"], 1, "over_line"]
    again = census.judge(table(line), readings(census, line, 101), previous=report, now=NOW + 60)
    census.publish_items(again, previous=report, send_notice=fake_send)
    assert len(sent) == 1
    clear = census.judge(table(line), readings(census, line, 0), previous=again, now=NOW + 120)
    census.publish_items(clear, previous=again, send_notice=fake_send)
    assert len(sent) == 2 and json.loads(sent[-1]["body"])["action"] == "clear"
    assert json.loads(sent[-1]["body"])["key"] == [line["id"], 1, "over_line"]


def test_failed_intake_raises_loudly_and_keeps_unpublished_keys_retryable(census):
    line = row()
    report = census.judge(table(line), readings(census, line, 101), now=NOW)

    def broken_send(**_kwargs):
        raise RuntimeError("fixture store unavailable")

    with pytest.raises(RuntimeError, match="fixture store unavailable"):
        census.publish_items(report, send_notice=broken_send)
    assert report["intake"]["published_keys"] == []


def test_report_prune_keeps_sixty_days_and_status_goes_stale(census, tmp_path):
    for days in (0, 59, 60, 70):
        report = census.judge(table(), measured(), now=NOW - days * DAY)
        census.save_report(report, tmp_path, prune=False)
    census.prune_reports(tmp_path, NOW)
    assert len(list(tmp_path.glob("*.json"))) == 2
    status = census.status(tmp_path, now=NOW + 36 * 3600 + 1)
    assert status["line"].startswith("Stores: stale, last census ")
    fresh = census.status(tmp_path, now=NOW)
    assert fresh["line"] == "Stores: 0 lines crossed · oldest item none"


def test_tables_reads_newest_good_backup_and_removes_the_temporary_copy(census, tmp_path, monkeypatch):
    live = tmp_path / "live.sqlite"
    with sqlite3.connect(live) as db:
        db.execute("CREATE TABLE calls(id INTEGER PRIMARY KEY, body TEXT)")
        db.execute("CREATE INDEX calls_by_body ON calls(body)")
        db.executemany("INSERT INTO calls(body) VALUES (?)", [("x" * 1000,)] * 40)
        db.commit()
        expected = dict(db.execute("SELECT name, sum(pgsize) FROM dbstat GROUP BY name"))
    backup_root = tmp_path / "backup"
    snap = backup_root / "snapshots/20270115T0800Z-6h-usage"
    snap.mkdir(parents=True)
    with gzip.open(snap / "E.sqlite3.gz", "wb") as sink:
        sink.write(live.read_bytes())
    (snap / "receipt.json").write_text(json.dumps({
        "started_at": "2027-01-15T08:00:00Z", "groups": {"E": {"status": "ok",
        "held_in": snap.name, "mode": "packed"}}}))
    config = {"local_root": str(backup_root), "groups": {"E": {"kind": "sqlite"}}}
    line = row(id="store:usage")
    line.update(kind="sqlite", backup_group="E", paths=[str(live)])
    real_connect, opened = sqlite3.connect, []

    def connect(path, *args, **kwargs):
        opened.append(str(path))
        assert str(live) not in str(path)
        assert "mode=ro" in str(path) and "immutable=1" in str(path)
        return real_connect(path, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", connect)
    cache = tmp_path / "cache"
    result = census.tables(line, backup_config=config, cache=cache)
    assert {r["name"]: r["bytes"] for r in result["objects"]} == expected
    assert next(r for r in result["tables"] if r["name"] == "calls")["index_bytes"] == expected["calls_by_body"]
    assert len(opened) == 1 and not list(cache.iterdir())
    assert result["backup"].endswith("E.sqlite3.gz")


def test_table_failure_also_removes_its_copy(census, tmp_path):
    root = tmp_path / "backup/snapshots/20270115T0800Z-6h-usage"
    root.mkdir(parents=True)
    (root / "receipt.json").write_text(json.dumps({"groups": {"E": {"status": "ok", "held_in": root.name}}}))
    (root / "E.sqlite3.gz").write_bytes(b"not gzip")
    cache = tmp_path / "cache"
    with pytest.raises((OSError, ValueError, sqlite3.DatabaseError)):
        census.tables({**row(id="store:usage"), "backup_group": "E"},
                      backup_config={"local_root": str(root.parent.parent), "groups": {"E": {"kind": "sqlite"}}}, cache=cache)
    assert not list(cache.iterdir())


def test_locked_table_has_every_explicit_line_and_the_right_lines():
    config = json.loads((ROOT / "config/census.json").read_text())
    lines = {r["id"]: r for r in config["lines"]}
    assert len(config["roots"]) == 10 and config["revision"] == "P4-2.10-w8"
    assert "~/oc-worktrees" in config["roots"]
    assert "/var/lib/opencode-companion/runtime" in config["roots"]
    expected = {"store:claude-live", "store:opencode", "store:opencode-side", "store:neon", "store:usage",
                "store:tap", "store:memory-index", "store:memory-vectors",
                "store:memory-state", "store:memory-claims", "memory:trim", "store:view-summaries",
                "store:view-questions", "store:memory-cap", "store:engine", "store:history",
                "history:trim", "usage:horizon", "backup:{unit}", "backup:store", "backup:disk",
                "backup:unaccounted", "store:backup-decisions",
                "memory:available", "memory:host", "memory:opencode", "memory:app",
                "memory:keeper", "memory:proxy", "pty", "loop", "workflowy", "workflowy:finished",
                "workflowy:manager-sessions", "workflowy:held", "map:behind", "store:neon-index",
                "store:first-inputs", "store:nexus-data", "nexus:write", "nexus:view",
                "store:runtime-source", "runtime:prune", "scratch:oc-scratch", "scratch:worktrees", "scratch:c-tmp",
                "store:workflowy-daemon", "store:claude-side", "log:journal"}
    assert expected == set(lines)
    assert lines["pty"]["line"] == 4 * (1 << 30)
    assert lines["store:view-questions"]["line"] == 2_000_000_000
    assert lines["store:memory-index"]["line"] == 42_000_000_000
    assert lines["store:memory-vectors"]["line"] == 10_000_000_000
    assert lines["store:memory-state"]["line"] == 1_000_000_000
    assert lines["store:neon-index"]["line"] == 2_000_000_000
    assert lines["store:first-inputs"]["line"] == 300_000_000
    assert lines["store:nexus-data"]["line"] == 40_000_000_000
    assert lines["store:runtime-source"]["line"] == 4_000_000_000
    assert lines["store:runtime-source"]["ceiling"] == 2_000_000
    assert lines["store:runtime-source"]["way"] == "windowed"
    assert lines["store:runtime-source"]["rule"] == "runtime:prune"
    assert lines["runtime:prune"]["source"]["type"] == "runtime_prune"
    assert lines["store:workflowy-daemon"]["line"] == 6_000_000_000
    assert lines["store:workflowy-daemon"]["source"]["type"] == "workflowy_daemon_dir"
    assert lines["store:claude-side"]["line"] == 1_000_000_000
    for line in lines.values():
        assert {"id", "kind", "way", "line", "judged_from", "owner", "basis"} <= line.keys()
        assert "paths" in line or "source" in line


@pytest.fixture
def workflowy_lines(census):
    config = census.load_table()
    selected = [line for line in config["lines"] if line["id"].startswith("workflowy:")]
    assert {line["id"] for line in selected} == {
        "workflowy:finished", "workflowy:manager-sessions", "workflowy:held"}
    return {**config, "roots": [], "lines": selected}


def workflowy_sources(*, total=4_000_001, block=30_000_001, held=3 * DAY + 1):
    programs = [{"handle": f"[ap:{core}]", "id": core, "title": f"Fixture {core}", "bytes": total}
                for core in ("FULL01", "QUICK1", "SEALED", "REL001")]
    return {
        "workflowy_inventory": {"programs": programs, "manager_sessions": [
            {"id": "old-block", "handle": "old-block", "title": "Earlier Manager Sessions", "bytes": block,
             "newest_session": 100},
            {"id": "current", "handle": "current", "title": "Manager-Session-372", "bytes": 100_000_000,
             "newest_session": 372}]},
        "workflowy_statuses": {
            "FULL01": {"kind": "full", "finished": True, "sealed": False},
            "QUICK1": {"kind": "quick", "finished": True, "sealed": False},
            "SEALED": {"kind": "full", "finished": True, "sealed": True},
            "REL001": {"kind": "full", "finished": True, "sealed": False}},
        "workflowy_releases": {"[ap:FULL01]": False, "[ap:REL001]": True},
        "workflowy_holds": {"[ap:FULL01]": {"first_held": NOW - held, "why": "A fixture archive hold"}},
        "primary_manager": "372",
    }


@pytest.mark.parametrize("extra", [0, 1])
def test_workflowy_three_lines_use_strict_thresholds_and_only_the_qualified_programs(
        census, workflowy_lines, tmp_path, extra):
    sources = workflowy_sources(total=4_000_000 + extra, block=30_000_000 + extra, held=3 * DAY + extra)
    data = census.measure(workflowy_lines, home=tmp_path, now=NOW, sources=sources)
    report = census.judge(workflowy_lines, data, now=NOW)
    assert {item["key"][0] for item in report["items"]} == (
        {"workflowy:finished", "workflowy:manager-sessions", "workflowy:held"} if extra else set())
    assert all(item["reason"] == "over_line" and item["detail"]["owner"] == "the Manager on duty"
               for item in report["items"])
    by_id = {line["id"]: line for line in report["lines"]}
    assert [p["handle"] for p in by_id["workflowy:finished"]["matches"]] == ["[ap:FULL01]"]
    assert [p["id"] for p in by_id["workflowy:manager-sessions"]["matches"]] == ["old-block"]
    assert by_id["workflowy:held"]["matches"][0]["bytes"] == 4_000_000 + extra
    if extra:
        assert report["items"][0]["detail"]["matches"], "The Manager receives named programs, not just a total."
    again = census.judge(workflowy_lines, data, previous=report, now=NOW + 1)
    assert not again["raised"]


def test_workflowy_unknown_sources_preserve_an_open_item_instead_of_claiming_it_cleared(
        census, workflowy_lines, tmp_path):
    first = census.judge(workflowy_lines, census.measure(
        workflowy_lines, home=tmp_path, now=NOW, sources=workflowy_sources()), now=NOW)
    unknown = census.judge(workflowy_lines, census.measure(
        workflowy_lines, home=tmp_path, now=NOW + 1, sources={}), previous=first, now=NOW + 1)
    assert len(unknown["items"]) == 3 and not unknown["cleared"]
    assert all(line["judgment"] == "unknown" for line in unknown["lines"])


def test_workflowy_census_reads_the_existing_inventory_and_archive_files(census, workflowy_lines, tmp_path):
    state = tmp_path / ".local/state/opencode-companion"
    folder = state / "workflowy-size"
    folder.mkdir(parents=True)
    inventory = workflowy_sources()["workflowy_inventory"]
    report_path = folder / "reports/2026-12-07.json"
    report_path.parent.mkdir()
    report_path.write_text(json.dumps(inventory))
    (folder / "status.json").write_text(json.dumps({"checked_at": census.stamp(NOW), "report": str(report_path)}))
    daily = state / "archive/daily"
    daily.mkdir(parents=True)
    (daily / "daily-20261207T190000Z.json").write_text(json.dumps({
        "schema": "archive-daily-receipt/2", "apply": True, "finished": census.stamp(NOW),
        "cuts": [
            {
                "program": "[ap:FULL01]",
                "outcome": "held",
                "first_held": NOW - (3 * DAY + 1),
                "register_readable": True, "release": None,
                "held_roots": [{"root": "u-held", "reason": "contested_freeze", "detail": "A fixture archive hold"}],
            },
            {"program": "[ap:REL001]", "register_readable": True, "release": {"at": census.stamp(NOW)},
             "outcome": "no_frozen_roots", "held_roots": []},
        ],
        "sealed": [],
    }))
    sources = {key: value for key, value in workflowy_sources().items()
               if key in {"workflowy_statuses", "primary_manager"}}
    for line in workflowy_lines["lines"]:
        line["source"]["path"] = str(folder / "status.json")
        if "daily_path" in line["source"]:
            line["source"]["daily_path"] = str(daily)
    receipt = census._latest_archive_daily_receipt(daily)
    sources["workflowy_inventory"] = census._workflowy_inventory(folder / "status.json")
    sources["workflowy_releases"] = census._receipt_releases(receipt)
    sources["workflowy_holds"] = census._receipt_holds(receipt)
    data = census.measure(workflowy_lines, home=tmp_path, now=NOW, sources=sources)
    assert {item["key"][0] for item in census.judge(workflowy_lines, data, now=NOW)["items"]} == {
        "workflowy:finished", "workflowy:manager-sessions", "workflowy:held"}


def test_census_units_run_prune_then_census_then_the_separate_sunday_step():
    service = (ROOT / "scripts/systemd/oc-census.service").read_text()
    timer = (ROOT / "scripts/systemd/oc-census.timer").read_text()
    commands = [line for line in service.splitlines() if line.startswith("ExecStart=")]
    assert commands[0] == 'ExecStart=/bin/bash "@OC_SH@" source prune --apply --json'
    assert commands[1] == 'ExecStart=/bin/bash "@OC_SH@" census'
    assert len(commands) == 3
    assert "census --tables || rc=$$?" in commands[2] and "census --weekly || rc=$$?" in commands[2]
    assert "%%u" in commands[2] and "7" in commands[2]
    assert 'ExecStopPost=/bin/bash "@OC_SH@" engine stopped' in service
    assert "TimeoutStartSec=13475" in service and "TimeoutStopSec=13475" in service
    assert "IOSchedulingClass=idle" in service and "Type=oneshot" in service
    assert "OnCalendar=*-*-* 19:30:00 UTC\n" in timer and "Persistent=true" in timer


def test_report_only_never_publishes_notices_or_writes_reports(census, tmp_path, monkeypatch, capsys):
    line = row()
    monkeypatch.setattr(census, "load_table", lambda: table(line))
    monkeypatch.setattr(census, "report_dir", lambda: tmp_path / "absent-reports")
    monkeypatch.setattr(census, "idle_io", lambda: "idle")
    monkeypatch.setattr(census, "measure", lambda *a, **k: readings(census, line, 101))
    monkeypatch.setattr(census, "publish_items", lambda *a, **k: pytest.fail("report only published notices"))
    monkeypatch.setattr(census, "save_report", lambda *a, **k: pytest.fail("report only wrote a report"))
    assert census.main(["--report-only", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["lines"][0]["value"] == 101 and report["items"]
    assert report["intake"]["mode"] == "report only" and not (tmp_path / "absent-reports").exists()


def test_main_and_status_share_the_same_saved_values(census, tmp_path, monkeypatch, capsys):
    line = row()
    monkeypatch.setattr(census, "load_table", lambda: table(line))
    monkeypatch.setattr(census, "report_dir", lambda: tmp_path)
    monkeypatch.setattr(census, "idle_io", lambda: "idle")
    monkeypatch.setattr(census, "publish_items", lambda report, **k: report.setdefault("intake", {"mode": "mail", "published_keys": [], "sent": []}))
    monkeypatch.setattr(census, "measure", lambda *a, **k: readings(census, line, 101))
    assert census.main(["--json"]) == 0
    measured_report = json.loads(capsys.readouterr().out)
    monkeypatch.setattr(census, "measure", lambda *a, **k: pytest.fail("status measured stores"))
    monkeypatch.setattr(census, "idle_io", lambda: pytest.fail("status changed I/O priority"))
    assert census.main(["--status", "--json"]) == 0
    stored_report = json.loads(capsys.readouterr().out)
    assert measured_report["lines"] == stored_report["lines"]
    assert stored_report["line"].startswith("Stores: 1 lines crossed")


def test_activation_and_first_trim_clocks_survive_later_records(census, tmp_path):
    config = census.load_table()
    selected = {**config, "roots": [], "lines": [r for r in config["lines"] if r["id"] == "history:trim"]}
    path = tmp_path / ".local/state/opencode-companion/history/trim-status.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"at": census.stamp(NOW - DAY), "ok": True,
                                "last_trim_at": census.stamp(NOW - 2 * DAY)}))
    first = census.measure(selected, home=tmp_path, sources={}, now=NOW)
    assert first["activations"]["S1"] == census.stamp(NOW)
    path.write_text(json.dumps({"at": census.stamp(NOW), "ok": True, "last_trim_at": census.stamp(NOW)}))
    second = census.measure(selected, home=tmp_path, sources={}, now=NOW + 60, previous=first)
    assert second["activations"] == first["activations"]
    assert second["activations"]["S1:first_trim"] == census.stamp(NOW - 2 * DAY)


def test_weekly_table_value_is_carried_without_reopening_a_database(census, tmp_path):
    line = row(id="store:host:neon")
    line.update(kind="sqlite", source={"type": "weekly_table", "table": "agy_records"}, backup_group="F")
    config = table(line)
    original = census.judge(config, readings(census, line, None), now=NOW)
    result = {"id": line["id"], "at": census.stamp(NOW + 1200), "backup": "/backup/F.sqlite3.gz",
              "file_bytes": 1000, "tables": [{"name": "agy_records", "total_bytes": 101}]}
    updated = census._weekly(original, result, config, NOW + 1200)
    assert updated["at"] == original["at"]
    assert updated["weekly"][line["id"]]["value"] == 101
    next_day = census.measure(config, home=tmp_path, sources={}, previous=updated, now=NOW + DAY)
    assert next_day["lines"][0]["value"] == 101
    assert next_day["lines"][0]["measured_at"] == result["at"]


def test_sqlite_sidecars_share_the_sqlite_lines_class(census, tmp_path):
    path = tmp_path / "state/opencode.db"
    path.parent.mkdir()
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE fixture(x)")
    (path.parent / "opencode.db-wal").write_bytes(b"wal")
    (path.parent / "opencode.db-shm").write_bytes(b"shm")
    line = {**row(id="store:opencode"), "kind": "sqlite", "paths": [str(path)]}
    data = census.measure({**table(line), "roots": [str(path.parent)]}, home=tmp_path, sources={}, now=NOW)
    assert all(entry["classes"] == ["store:opencode"] for entry in data["entries"])


def test_loop_judges_immediately_without_h1_activation_latch(census, tmp_path):
    config = census.load_table()
    config = {**config, "roots": [], "lines": [r for r in config["lines"] if r["id"] == "loop"]}
    data = census.measure(config, home=tmp_path, sources={"vitals": [sample(NOW, lag=2000)]}, now=NOW)
    assert "H1" not in data["activations"]
    assert reasons(census.judge(config, data, now=NOW)) == {"over_line"}


def test_quiet_repository_does_not_make_an_old_map_mark_stale(census, tmp_path, monkeypatch):
    def run(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 0, "same\n" if "rev-parse" in argv else "", "")

    monkeypatch.setattr(census.subprocess, "run", run)
    record = {"at": census.stamp(NOW - 100 * DAY), "ok": True, "refreshed_through": "same"}
    reading = census.map_reading(record, tmp_path, NOW)
    assert reading["value"] == 0 and reading["oldest_unrefreshed"] is None


def test_claude_live_includes_bare_uuid_run_folders_but_not_neon(census, tmp_path):
    projects = tmp_path / ".claude/projects"
    projects.mkdir(parents=True)
    host = tmp_path / ".local/state/opencode-companion/claude-headless"
    run = host / "000c8e6e-c3df-46a7-b938-0bd4bbd903ce"
    run.mkdir(parents=True)
    (run / "stdout.bin").write_bytes(b"x" * 16384)
    neon = host / "antigravity/execution/generation-1"
    neon.mkdir(parents=True)
    (neon / "hooks.bin").write_bytes(b"y" * 32768)
    config = census.load_table()
    config = {**config, "roots": [], "lines": [r for r in config["lines"] if r["id"] == "store:claude-live"]}
    result = census.measure(config, home=tmp_path, sources={}, now=NOW)["lines"][0]
    assert result["value"] == sum(p.stat().st_blocks * 512 for p in (projects, run, run / "stdout.bin"))
    assert str(run) in result["paths"] and not any("antigravity" in p for p in result["paths"])


def test_absent_folder_below_a_measured_root_is_zero_not_an_unread_source(census, tmp_path):
    root = tmp_path / "cache"
    root.mkdir()
    absent = root / "v2/questions"
    line = {**row(), "paths": [str(absent)]}
    for roots in ([], [str(root)]):
        result = census.measure({**table(line), "roots": roots}, home=tmp_path, sources={}, now=NOW)
        assert result["lines"][0]["value"] == 0


def test_backup_unit_discovery_includes_successful_inactive_units(census, monkeypatch):
    names = ["wsl-backup-15m.service", "wsl-backup-1h.service", "wsl-backup-6h.service",
             "wsl-backup-daily.service", "wsl-backup-weekly.service"]
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        if argv[:2] == ["systemctl", "list-unit-files"]:
            return subprocess.CompletedProcess(argv, 0, "\n".join(name + " static -" for name in names), "")
        assert argv[:2] == ["systemctl", "show"] and all(name in argv for name in names)
        blocks = [f"Id={name}\nLoadState=loaded\nActiveState=inactive\nResult=success\nMemoryPeak=[not set]\n"
                  for name in names]
        return subprocess.CompletedProcess(argv, 0, "\n".join(blocks), "")

    monkeypatch.setattr(census.subprocess, "run", run)
    assert {r["Id"] for r in census._unit_rows(NOW)} == set(names)
    assert len(calls) == 2


@pytest.mark.parametrize("arrival, included", [(None, False), (False, False), ("true", False), (1, False), (True, True)])
def test_after_arrival_is_only_an_explicit_true_on_the_limits_line(census, arrival, included):
    line = {**row(), "after_arrival": arrival}
    report = census.judge(table(line), readings(census, line, 101), now=NOW)
    detail = report["items"][0]["detail"]
    assert ("after_arrival" in detail) == included
    if included:
        assert detail["after_arrival"] is True


def test_activation_clocks_from_daily_records_are_kept_in_the_existing_daily_report(census, tmp_path):
    config = census.load_table()
    config = {**config, "roots": [], "lines": [r for r in config["lines"]
                if r["id"] in {"history:trim", "usage:horizon"}]}
    state = tmp_path / ".local/state/opencode-companion"
    (state / "history").mkdir(parents=True)
    (state / "usage-horizon").mkdir(parents=True)
    (state / "history/trim-status.json").write_text(json.dumps({
        "at": census.stamp(NOW), "ok": True, "last_trim_at": census.stamp(NOW - DAY)}))
    (state / "usage-horizon/status.json").write_text(json.dumps({"at": census.stamp(NOW), "ok": True}))
    inputs = census.measure(config, home=tmp_path, sources={}, now=NOW)
    report = census.judge(config, inputs, now=NOW)
    assert report["activations"] == {
        "S1": census.stamp(NOW),
        "S1:first_trim": census.stamp(NOW - DAY),
        "S4": census.stamp(NOW),
    }
    folder = tmp_path / "reports"
    census.save_report(report, folder)
    next_day = census.measure(config, home=tmp_path, sources={},
                              previous=census._latest(folder), now=NOW + DAY)
    assert next_day["activations"] == report["activations"]


def test_walk_ceiling_reads_partial_and_raises_walk_ceiling_once(census, tmp_path):
    root = tmp_path / "root"
    big = root / "big"
    exact = root / "exact"
    big.mkdir(parents=True)
    exact.mkdir(parents=True)
    for i in range(15):
        (big / f"f{i:02d}").write_bytes(b"a" * 4096)
    for i in range(10):
        (exact / f"g{i:02d}").write_bytes(b"b" * 4096)
    big_line = {**row(id="store:big", way="alarm", line=10**9), "paths": [str(big)]}
    exact_line = {**row(id="store:exact", way="alarm", line=10**9), "paths": [str(exact)]}
    config = {**table(big_line, exact_line), "roots": [str(root)]}
    data = census.measure(config, home=tmp_path, sources={}, now=NOW, walk_ceiling=10)
    first = census.judge(config, data, now=NOW)
    by_id = {r["id"]: r for r in first["lines"]}
    assert by_id["store:big"]["partial"] is True
    assert by_id["store:big"]["entry_count"] == 10
    assert by_id["store:big"]["judgment"] == "partial"
    assert by_id["store:exact"].get("partial") is None
    assert by_id["store:exact"]["entry_count"] == 10
    assert by_id["store:exact"]["judgment"] == "clear"
    assert [i["key"] for i in first["raised"]] == [["store:big", 1, "walk_ceiling"]]
    assert first["raised"][0]["detail"]["entry_count"] == 10
    second = census.judge(config, data, previous=first, now=NOW + 60)
    assert second["raised"] == []
    assert [i["key"] for i in second["items"]] == [["store:big", 1, "walk_ceiling"]]


def test_hardlinks_in_runtime_source_are_deduplicated_once(census, tmp_path):
    runtime = tmp_path / "runtime"
    blobs = runtime / "blobs/aa"
    blobs.mkdir(parents=True)
    blob = blobs / "deadbeef.0644"
    blob.write_bytes(b"x" * 65536)
    for sha in ("1111", "2222", "3333", "4444", "5555"):
        tree = runtime / "opencode-companion" / sha
        tree.mkdir(parents=True)
        os.link(blob, tree / "script.py")
    line = {**row(id="store:runtime-source", way="alarm", line=2_000_000_000), "paths": [str(runtime)]}
    config = {**table(line), "roots": [str(runtime)]}
    data = census.measure(config, home=tmp_path, sources={}, now=NOW)
    reading = data["lines"][0]
    blob_alloc = blob.lstat().st_blocks * 512
    # Hardlinked file is counted once, not six times; total stays well below 2x the blob size plus small dir blocks.
    assert blob_alloc <= reading["value"] < blob_alloc * 2
    assert all(entry["classes"] == ["store:runtime-source"] for entry in data["entries"])


def test_store_neon_index_reads_header_and_saved_count_without_opening_sqlite(
        census, tmp_path, monkeypatch):
    agy = tmp_path / ".gemini/antigravity-cli"
    convs = agy / "conversations"
    convs.mkdir(parents=True)
    db_path = agy / "conversation_summaries.db"
    with sqlite3.connect(db_path) as db:
        db.execute("CREATE TABLE summaries(id TEXT, body BLOB)")
        db.executemany("INSERT INTO summaries VALUES (?, ?)", [(str(i), b"z" * 4096) for i in range(60)])
        db.commit()
        db.execute("DELETE FROM summaries WHERE CAST(id AS INT) < 20")
        db.commit()
        page_size = db.execute("PRAGMA page_size").fetchone()[0]
        pages = db.execute("PRAGMA page_count").fetchone()[0]
        free = db.execute("PRAGMA freelist_count").fetchone()[0]
    (agy / "conversation_summaries.db-wal").write_bytes(b"w" * 4096)
    for name in ("a.db", "b.db", "c.db", "c.db-wal", "c.db-shm"):
        (convs / name).write_bytes(b"x")
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: pytest.fail("census opened conversation_summaries.db"))
    config = census.load_table()
    selected = {**config, "roots": [str(agy)], "lines": [r for r in config["lines"] if r["id"] == "store:neon-index"]}
    data = census.measure(selected, home=tmp_path, now=NOW, sources={})
    reading = next(r for r in data["lines"] if r["id"] == "store:neon-index")
    assert reading["live_bytes"] == (pages - free) * page_size
    assert reading["file_bytes"] == db_path.stat().st_size
    assert reading["wal_bytes"] == 4096
    assert reading["page_count"] == pages and reading["live_pages"] == pages - free
    assert reading["freelist_count"] == free and reading["saved_conversations"] == 3
    assert "native" not in reading
    by_name = {e["name"]: e["classes"] for e in data["entries"]}
    assert by_name["conversation_summaries.db"] == ["store:neon-index"]
    assert by_name["conversation_summaries.db-wal"] == ["store:neon-index"]
    assert census.judge(selected, data, now=NOW)["lines"][0]["judgment"] == "clear"
    low_data = {**data, "lines": [{**r, "line": 1} if r["id"] == "store:neon-index" else r for r in data["lines"]]}
    crossed = census.judge(selected, low_data, now=NOW)
    assert reasons(crossed) == {"over_line"}
    detail = crossed["items"][0]["detail"]
    assert detail["saved_conversations"] == 3 and detail["wal_bytes"] == 4096
    assert detail["live_pages"] == pages - free


def test_census_never_calls_antigravity_cli_list():
    source = (ROOT / "scripts/oc_census.py").read_text(encoding="utf-8")
    forbidden = "conversations " + "list"
    assert forbidden not in source


def test_weekly_outside_root_measure_and_daily_report_carry_figure_with_date(census, tmp_path):
    scratch = tmp_path / "e-scratch"
    (scratch / "big-proj").mkdir(parents=True)
    (scratch / "big-proj/a.bin").write_bytes(b"a" * 16384)
    linux_wt = tmp_path / "oc-worktrees"
    (linux_wt / "wt-linux").mkdir(parents=True)
    (linux_wt / "wt-linux/code.py").write_bytes(b"b" * 8192)
    e_wt = tmp_path / "e-worktrees"
    (e_wt / "wt-e").mkdir(parents=True)
    (e_wt / "wt-e/old.py").write_bytes(b"c" * 12288)
    scratch_line = {**row(id="scratch:oc-scratch", way="archive", line=None),
                    "paths": [str(scratch)], "source": {"type": "weekly_tree"}}
    wt_line = {**row(id="scratch:worktrees", way="archive", line=None),
               "paths": [str(linux_wt)], "weekly_paths": [str(e_wt)],
               "source": {"type": "hybrid_tree"}}
    config = {**table(scratch_line, wt_line), "roots": [str(linux_wt)]}
    # Day 1 before any Sunday weekly walk: scratch:oc-scratch is unknown; scratch:worktrees measures Linux daily only.
    day1_measured = census.measure(config, home=tmp_path, sources={}, now=NOW)
    day1 = census.judge(config, day1_measured, now=NOW)
    d1 = {r["id"]: r for r in day1["lines"]}
    assert d1["scratch:oc-scratch"]["value"] is None
    assert d1["scratch:worktrees"]["daily_bytes"] > 0
    assert d1["scratch:worktrees"]["weekly_bytes"] is None
    assert d1["scratch:worktrees"]["value"] == d1["scratch:worktrees"]["daily_bytes"]
    # Sunday weekly step measures the slow paths without shifting the daily report timestamp.
    weekly_at = NOW + 600
    weekly_results = census.weekly_outside(config, home=tmp_path, now=weekly_at)
    assert set(weekly_results) == {"scratch:oc-scratch", "scratch:worktrees"}
    assert weekly_results["scratch:oc-scratch"]["largest_folders"][0]["name"] == "big-proj"
    updated = census._apply_weekly_trees(day1, weekly_results, config, weekly_at)
    assert updated["at"] == day1["at"]
    u = {r["id"]: r for r in updated["lines"]}
    assert u["scratch:oc-scratch"]["value"] == weekly_results["scratch:oc-scratch"]["value"]
    assert u["scratch:oc-scratch"]["weekly_measured_at"] == census.stamp(weekly_at)
    assert u["scratch:worktrees"]["value"] == (
        d1["scratch:worktrees"]["daily_bytes"] + weekly_results["scratch:worktrees"]["value"])
    # Next day daily census carries weekly figures with their Sunday date while refreshing Linux worktrees.
    (linux_wt / "wt-linux/more.py").write_bytes(b"d" * 16384)
    day2_measured = census.measure(config, home=tmp_path, sources={}, previous=updated, now=NOW + DAY)
    d2 = {r["id"]: r for r in day2_measured["lines"]}
    assert d2["scratch:oc-scratch"]["value"] == weekly_results["scratch:oc-scratch"]["value"]
    assert d2["scratch:oc-scratch"]["measured_at"] == census.stamp(weekly_at)
    assert d2["scratch:worktrees"]["daily_bytes"] > d1["scratch:worktrees"]["daily_bytes"]
    assert d2["scratch:worktrees"]["weekly_bytes"] == weekly_results["scratch:worktrees"]["value"]
    assert d2["scratch:worktrees"]["weekly_measured_at"] == census.stamp(weekly_at)
    assert d2["scratch:worktrees"]["value"] == (
        d2["scratch:worktrees"]["daily_bytes"] + weekly_results["scratch:worktrees"]["value"])


def test_nexus_data_write_and_view_lines(census, tmp_path):
    cfg_dir = tmp_path / ".config/opencode-companion"
    cfg_dir.mkdir(parents=True)
    export_dir = tmp_path / ".local/state/opencode-companion/export"
    export_dir.mkdir(parents=True)
    linux_repo = tmp_path / "nexus-data"
    linux_repo.mkdir()
    (linux_repo / "README.md").write_bytes(b"r" * 8192)
    (cfg_dir / "export.json").write_text(json.dumps({"repository": str(linux_repo)}))
    config = census.load_table()
    selected = {**config, "roots": [], "lines": [r for r in config["lines"]
                if r["id"] in {"store:nexus-data", "nexus:write", "nexus:view"}]}
    # Before S10 status record: store:nexus-data walks ext4 daily; nexus:write and nexus:view stay pending.
    before = census.judge(selected, census.measure(selected, home=tmp_path, sources={}, now=NOW), now=NOW)
    b = {r["id"]: r for r in before["lines"]}
    assert b["store:nexus-data"]["measured_mode"] == "daily" and b["store:nexus-data"]["value"] > 0
    assert b["nexus:write"]["judgment"] == "pending activation"
    assert b["nexus:view"]["judgment"] == "pending activation"
    # S10 active (before S10.5): apply_s_p50 > 1 does NOT raise yet, but churn > 50 MB and wait > 10 s do.
    (export_dir / "status.json").write_text(json.dumps({
        "at": census.stamp(NOW - 30), "ok": True, "apply_s_p50": 2.5, "foreground_wait_s_max": 12.0,
        "oldest_request_s": 10.0, "pending_requests": 0,
        "churn_7d": {"bytes": 60_000_000, "top_programs": ["[ap:AAA111]"]},
    }))
    s10 = census.judge(selected, census.measure(selected, home=tmp_path, sources={}, now=NOW), now=NOW)
    assert {(i["key"][0], i["reason"]) for i in s10["items"]} == {
        ("store:nexus-data", "temporary_in_git"), ("nexus:write", "over_line")}
    assert next(r for r in s10["lines"] if r["id"] == "nexus:view")["judgment"] == "pending activation"
    # S10.5 active: view fields present; apply_s_p50 > 1 now raises on nexus:write and view_blocked raises on nexus:view.
    (export_dir / "status.json").write_text(json.dumps({
        "at": census.stamp(NOW - 30), "ok": True, "apply_s_p50": 1.5, "foreground_wait_s_max": 0.2,
        "oldest_request_s": 0, "pending_requests": 0, "churn_7d": {"bytes": 1000},
        "view_head": "abc123", "view_behind_s": 1000, "view_blocked": True,
    }))
    s10_5 = census.judge(selected, census.measure(selected, home=tmp_path, sources={}, now=NOW), now=NOW)
    assert {(i["key"][0], i["reason"]) for i in s10_5["items"]} == {
        ("nexus:write", "over_line"), ("nexus:view", "over_line")}
    # Over 1 hour stale raises rule_stale on S10 status lines.
    (export_dir / "status.json").write_text(json.dumps({
        "at": census.stamp(NOW - 3700), "ok": True, "apply_s_p50": 0.1, "foreground_wait_s_max": 0.1,
        "oldest_request_s": 0, "pending_requests": 0, "view_head": "abc123", "view_behind_s": 10, "view_blocked": False,
    }))
    stale = census.judge(selected, census.measure(selected, home=tmp_path, sources={}, now=NOW), now=NOW)
    assert {(i["key"][0], i["reason"]) for i in stale["items"]} == {
        ("nexus:write", "rule_stale"), ("nexus:view", "rule_stale")}
    # 9P repository path reports weekly figure instead of walking daily.
    (cfg_dir / "export.json").write_text(json.dumps({"repository": "/mnt/e/fixture/nexus-data"}))
    prev = {"weekly": {"store:nexus-data": {"value": 900_000_000, "measured_at": census.stamp(NOW - DAY)}}}
    on_9p = census.measure(selected, home=tmp_path, sources={}, previous=prev, now=NOW)
    nd = next(r for r in on_9p["lines"] if r["id"] == "store:nexus-data")
    assert nd["measured_mode"] == "weekly" and nd["value"] == 900_000_000


def test_memory_state_trim_claude_side_and_journal_lines(census, tmp_path):
    (tmp_path / ".cache/opencode-companion/memory/vectors").mkdir(parents=True)
    (tmp_path / ".cache/opencode-companion/memory/vectors/l1.npy").write_bytes(b"v" * 8192)
    mem_state = tmp_path / ".local/state/opencode-companion/memory"
    mem_state.mkdir(parents=True)
    (mem_state / "ingest.log").write_bytes(b"l" * 4096)
    (mem_state / "trim-status.json").write_text(json.dumps({"at": census.stamp(NOW - 37 * 3600), "ok": True}))
    claude = tmp_path / ".claude"
    (claude / "projects/proj1").mkdir(parents=True)
    (claude / "projects/proj1/t.jsonl").write_bytes(b"p" * 32768)
    (claude / "plugins").mkdir(parents=True)
    (claude / "plugins/a.json").write_bytes(b"s" * 8192)
    config = census.load_table()
    selected = {**config, "roots": [str(claude / "projects")], "lines": [r for r in config["lines"]
                if r["id"] in {"store:memory-vectors", "store:memory-state", "memory:trim",
                               "store:claude-live", "store:claude-side", "log:journal"}]}
    journal = {"value": 3 * (1 << 30), "system_bytes": 2 * (1 << 30), "user_bytes": 1 << 30}
    data = census.measure(selected, home=tmp_path, sources={"journal_usage": journal}, now=NOW)
    report = census.judge(selected, data, now=NOW)
    by_id = {r["id"]: r for r in report["lines"]}
    assert by_id["store:memory-vectors"]["judgment"] == "clear" and by_id["store:memory-vectors"]["value"] > 0
    assert by_id["memory:trim"]["reasons"] == ["rule_stale"]
    assert by_id["store:memory-state"]["judgment"] == "not yet judged"
    assert by_id["log:journal"]["value"] == 3 * (1 << 30) and by_id["log:journal"]["judgment"] == "clear"
    # store:claude-side excludes ~/.claude/projects both in bytes and in entry classification.
    assert by_id["store:claude-side"]["value"] < by_id["store:claude-live"]["value"]
    assert all(entry["classes"] == ["store:claude-live"] for entry in data["entries"])
    assert census._parse_journal_bytes("Archived and active journals take up 2.0G in the file system.") == 2 * (1 << 30)
    assert census._parse_journal_bytes("Archived and active journals take up 512.0M in the file system.") == 512 * (1 << 20)


def test_census_status_text_shows_crossed_partial_unknown_and_items_without_entry_dump(census, tmp_path, monkeypatch, capsys):
    report = {
        "line": "Stores: 1 lines crossed · oldest item 2.0 hours",
        "at": census.stamp(NOW),
        "revision": "P4-2.8-1",
        "lines": [
            {"id": "workflowy", "value": 240_000_000, "line": 50_000_000, "judgment": "crossed"},
            {"id": "store:runtime-source", "value": 648_000_000, "line": 2_000_000_000, "judgment": "partial",
             "partial": True, "entry_count": 200000},
            {"id": "memory:host", "value": None, "line": 2_147_483_648, "judgment": "unknown",
             "missing": "no process matched"},
            {"id": "store:host", "value": 5_000_000_000, "line": 12_000_000_000, "judgment": "clear"},
            {"id": "store:usage", "value": 1_000_000_000, "line": 8_000_000_000, "judgment": "pending activation"},
        ],
        "entries": [{"path": f"/tmp/e{i}", "value": 0, "classes": []} for i in range(50)],
        "items": [{"key": ["workflowy", "P4-2.8-1", "over_line"], "reason": "over_line",
                   "detail": {"owner": "the Manager on duty", "value": 240_000_000, "line": 50_000_000,
                              "record": {"line": "Workflowy: 240.0 MB of text against a 50 MB budget"}}}],
    }
    monkeypatch.setattr(census, "status", lambda: report)
    assert census.main(["--status"]) == 0
    out = capsys.readouterr().out
    assert "Summary: 5 lines (1 crossed, 1 partial, 1 unknown, 1 pending activation, 1 clear)" in out
    assert "50 filesystem entries (in --json)" in out
    assert "workflowy: 240.0 MB · limit 50.0 MB · crossed" in out
    assert "store:runtime-source: 648.0 MB · limit 2.00 GB · partial · 200000 entries" in out
    assert "memory:host: null · limit 2.15 GB · unknown · no process matched" in out
    assert "+2 more clear/pending lines · --all" in out
    assert "store:host:" not in out and "Entry /tmp/e0" not in out
    assert "Item workflowy [over_line] · owner: the Manager on duty · 240.0 MB / 50.0 MB" in out

    assert census.main(["--status", "--all"]) == 0
    all_out = capsys.readouterr().out
    assert "store:host: 5.00 GB" in all_out and "store:usage: 1.00 GB" in all_out
    assert "+2 more clear/pending lines" not in all_out and "Entry /tmp/e0" not in all_out

    assert census.main(["--status", "--json"]) == 0
    parsed = json.loads(capsys.readouterr().out)
    assert len(parsed["entries"]) == 50 and len(parsed["lines"]) == 5


def test_per_line_walk_ceiling_walks_past_default_and_reads_whole(census, tmp_path):
    """P4 §4.1 & §4.3 rev 2.9: a line with its own ceiling walks past the default ceiling and reads whole,
    while a default line stops partial at walk_ceiling; exceeding the custom ceiling still reads partial."""
    root = tmp_path / "root"
    custom = root / "runtime"
    default = root / "other"
    overflow = root / "overflow"
    for folder, n in ((custom, 20), (default, 20), (overflow, 35)):
        folder.mkdir(parents=True)
        for i in range(n):
            (folder / f"f{i:03d}").write_bytes(b"a" * 4096)

    custom_line = {**row(id="store:runtime-source", way="windowed", line=10**9), "paths": [str(custom)], "ceiling": 30}
    default_line = {**row(id="store:other", way="alarm", line=10**9), "paths": [str(default)]}
    overflow_line = {**row(id="store:overflow", way="alarm", line=10**9), "paths": [str(overflow)], "ceiling": 30}
    config = {**table(custom_line, default_line, overflow_line), "roots": [str(root), str(custom)]}

    data = census.measure(config, home=tmp_path, sources={}, now=NOW, walk_ceiling=10)
    report = census.judge(config, data, now=NOW)
    by_id = {r["id"]: r for r in report["lines"]}
    assert by_id["store:runtime-source"].get("partial") is None
    assert by_id["store:runtime-source"]["entry_count"] == 20
    assert by_id["store:runtime-source"]["judgment"] == "clear"
    assert by_id["store:other"]["partial"] is True
    assert by_id["store:other"]["entry_count"] == 10
    assert by_id["store:other"]["judgment"] == "partial"
    assert by_id["store:overflow"]["partial"] is True
    assert by_id["store:overflow"]["entry_count"] == 30
    assert by_id["store:overflow"]["walk_ceiling"] == 30
    assert {i["key"][0] for i in report["items"]} == {"store:other", "store:overflow"}


def test_runtime_prune_status_line_uses_explicit_record_with_no_s11_or_backward_inference(census, tmp_path):
    """runtime:prune judges from now with no S11 latch, no runtime-prune/status.json read, and no backward inference."""
    config = census.load_table()
    selected = {**config, "roots": [], "lines": [r for r in config["lines"]
                if r["id"] in {"runtime:prune", "store:runtime-source"}]}

    # 1. Without a supplied prune record: runtime:prune reads 'not recorded', store:runtime-source judges from now.
    absent = census.judge(selected, census.measure(selected, home=tmp_path, sources={}, now=NOW), now=NOW)
    by_absent = {r["id"]: r for r in absent["lines"]}
    assert by_absent["runtime:prune"]["judgment"] == "unknown"
    assert by_absent["runtime:prune"]["worktrees_unknown_since"] == "not recorded"
    assert by_absent["store:runtime-source"]["judgment"] == "clear"

    # 2. Supplied record with explicit worktrees_unknown_since >= 7 days raises over_line naming largest folders.
    largest = [{"name": "plain-big", "path": "/home/u/oc-worktrees/plain-big", "bytes": 50_000_000, "reason": "not a git worktree"}]
    rec = {
        "at": census.stamp(NOW), "ok": True, "worktrees_unknown": 1,
        "worktrees_unknown_since": census.stamp(NOW - 7 * DAY),
        "worktrees_unknown_largest": largest, "error": "",
    }
    day7 = census.judge(selected, census.measure(selected, home=tmp_path, sources={"runtime_prune": rec}, now=NOW), now=NOW)
    assert {(i["key"][0], i["reason"]) for i in day7["items"]} == {("runtime:prune", "over_line")}
    assert day7["items"][0]["detail"]["largest_folders"] == largest
    assert day7["items"][0]["detail"]["worktrees_unknown"] == 1

    # 3. Stale (>36 h) raises rule_stale, and ok=False raises rule_failed.
    bad_rec = {"at": census.stamp(NOW - 37 * 3600), "ok": False, "worktrees_unknown": 0, "error": "fixture prune failure"}
    bad = census.judge(selected, census.measure(selected, home=tmp_path, sources={"runtime_prune": bad_rec}, now=NOW), now=NOW)
    prune_reasons = {i["reason"] for i in bad["items"] if i["key"][0] == "runtime:prune"}
    assert prune_reasons == {"rule_stale", "rule_failed"}


def _seed_core_programs(store, rows):
    with store.write("state") as tx:
        for r in rows:
            tx.execute(
                "INSERT INTO programs (id, kind, title, started_at, started_by, excluded_families, lifecycle, stance) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (r["id"], r.get("kind"), r.get("title", "Fixture"), NOW, "cc-lead", "[]", r.get("lifecycle"), r.get("stance")),
            )


def test_workflowy_finished_core_room_retains_open_alarm_when_program_state_unknown(census, tmp_path):
    """measure() + judge() over core Room.over(store) keep the open over_line alarm when a program's lifecycle/kind is null."""
    from engine.state import schema as state_schema
    from engine.store import Store

    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    try:
        _seed_core_programs(store, [
            {"id": "[ap:W7DN01]", "kind": "full", "lifecycle": "open", "stance": "done"},
            {"id": "[ap:W7UK01]", "kind": "full", "lifecycle": None, "stance": None},
        ])
        states = census._room_program_states(store=store)
        assert states["W7DN01"]["finished"] is True and states["W7DN01"]["unknown"] is False
        assert states["W7UK01"]["unknown"] is True and states["W7UK01"]["finished"] is False

        config = census.load_table()
        [line] = [dict(r) for r in config["lines"] if r["id"] == "workflowy:finished"]
        state = tmp_path / "state"
        folder = state / "workflowy-size"
        (folder / "reports").mkdir(parents=True)
        report_path = folder / "reports/2026-12-11.json"
        report_path.write_text(json.dumps({
            "programs": [{"handle": "[ap:W7DN01]", "id": "W7DN01", "title": "Fixture done", "bytes": 100_000},
                         {"handle": "[ap:W7UK01]", "id": "W7UK01", "title": "Fixture unknown", "bytes": 4_000_001}],
            "manager_sessions": []}), encoding="utf-8")
        (folder / "status.json").write_text(json.dumps({"checked_at": census.stamp(NOW), "report": str(report_path)}))
        daily = state / "archive/daily"
        daily.mkdir(parents=True)
        (daily / "daily-20261211T190000Z.json").write_text(json.dumps({
            "schema": "archive-daily-receipt/2", "apply": True, "finished": census.stamp(NOW),
            "cuts": [{"program": "[ap:W7UK01]", "register_readable": True, "release": None,
                      "outcome": "no_frozen_roots", "held_roots": []}], "sealed": []}), encoding="utf-8")
        line["source"] = {**line["source"], "path": str(folder / "status.json"), "daily_path": str(daily)}
        finished_cfg = {**config, "roots": [], "lines": [line]}
        previous = census.judge(finished_cfg, {
            "lines": [{**line, "value": 4_000_001, "matches": [{"handle": "[ap:W7UK01]", "bytes": 4_000_001}],
                       "measured_at": census.stamp(NOW)}], "activations": {}}, now=NOW)
        assert previous["items"][0]["reason"] == "over_line"
        measured_now = census.measure(finished_cfg, home=tmp_path, now=NOW + 1, sources=None, previous=previous, store=store)
        report = census.judge(finished_cfg, measured_now, previous=previous, now=NOW + 1)
        [reading] = report["lines"]
        assert reading["value"] is None
        assert reading["judgment"] == "unknown"
        assert reading["unknown"] == ["[ap:W7UK01]"]
        assert reading["missing"] == "some program states are unknown"
        assert report["items"] == previous["items"] and report["cleared"] == []
    finally:
        store.close()
