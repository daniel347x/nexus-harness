"""Rev 7 Part C foundation: passive seals, report history, atomic rows, and offline cutover."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from engine.meta import Meta, index
from engine.prog import ProgRecords
from engine.prog import cards, cards_migrate, reports, rows
from engine.room import Room
from engine.store import ProgConflict, ProgInvalidRecord, Store
from fixtures.w1_fixtures import T0, mark_cutovers

P = "[ap:PRG101]"
OTHER = "[ap:PRG102]"
R = "[ap:REP101]"
H = "[ap:HUM101]"
SEAL = {"why": " Ready to seal ", "at": T0, "by": " conductor "}
WRITE_PREFIXES = ("CREATE", "ALTER", "INSERT", "UPDATE", "DELETE", "DROP", "REPLACE", "BEGIN IMMEDIATE")


def _admit(store):
    cards.ensure(store)
    reports.ensure(store)
    rows.ensure(store)
    with store.write("prog") as tx:
        tx.execute("INSERT INTO prog_cards_meta(key, value) VALUES ('migrated_at', ?)", (str(T0),))


@pytest.fixture
def store():
    with Store.memory() as value:
        _admit(value)
        yield value


def _trace(store, call):
    statements = []
    store.db.set_trace_callback(statements.append)
    try:
        answer = call()
    finally:
        store.db.set_trace_callback(None)
    return answer, statements


def _assert_reader(statements):
    assert not [sql for sql in statements if sql.lstrip().upper().startswith(WRITE_PREFIXES)]
    assert not any("json_extract(" in sql.lower() for sql in statements)


def _events(store):
    return int(store.read("SELECT COUNT(*) FROM engine_events")[0][0])


def _no_prog_transaction(monkeypatch, store):
    original = store.write
    opened = []

    @contextmanager
    def write(module):
        opened.append(module)
        with original(module) as tx:
            yield tx

    monkeypatch.setattr(store, "write", write)
    return opened


def test_seal_group_preserve_clear_cas_projection_and_queue_isolation(store):
    ProgRecords.ensure(store)
    writer = cards.CardsStore(store)
    first = writer.upsert_card(P, kind="full", seal_request=SEAL, updated_at=T0)
    expected = {"why": "Ready to seal", "at": float(T0), "by": "conductor"}
    assert first["seal_request"] == expected
    assert first["seal_request_why"] == expected["why"]
    second = writer.upsert_card(P, kind="full", progress_text="Still ready", expected_version=1)
    assert second["seal_request"] == expected and second["version"] == 2
    before = _events(store)
    with pytest.raises(ProgConflict):
        writer.upsert_card(P, kind="full", seal_request=None, expected_version=1)
    assert _events(store) == before
    assert cards.CardsStore.get_card(store, P)["seal_request"] == expected
    assert cards.CardsStore.list_cards(store)[0]["seal_request"] == expected
    third = writer.upsert_card(P, kind="full", seal_request=None, expected_version=2)
    assert third["seal_request"] is None and third["version"] == 3
    assert all(third[f"seal_request_{field}"] is None for field in ("why", "at", "by"))
    assert writer.upsert_card(OTHER, kind="quick")["seal_request"] is None
    assert store.read("SELECT COUNT(*) FROM prog_records WHERE kind='seal_request'")[0][0] == 0
    assert len(store.events(kinds=("prog.card_changed",))) == 4


def test_seal_validation_is_upfront_and_exact(store, monkeypatch):
    writer = cards.CardsStore(store)
    opened = _no_prog_transaction(monkeypatch, store)
    invalid = [
        {}, [], "seal", {"why": "Ready", "at": T0}, {**SEAL, "extra": True},
        {**SEAL, "why": ""}, {**SEAL, "why": "Ready\n"}, {**SEAL, "why": "Ready\rnow"},
        {**SEAL, "by": " "}, {**SEAL, "by": "\nactor"}, {**SEAL, "by": "actor\r"},
        *({**SEAL, "at": value} for value in (None, True, False, float("nan"), float("inf"), -float("inf"), "1")),
    ]
    for value in invalid:
        with pytest.raises(ProgInvalidRecord):
            writer.upsert_card(P, kind="full", seal_request=value)
    assert opened == []
    assert cards.CardsStore.get_card(store, P) is None


def test_seal_all_or_none_sql_check_and_markdown(store):
    for why, at, by in [(None, T0, None), ("Ready", None, "actor"), ("Ready", T0, None),
                        (" ", T0, "actor"), ("Ready", T0, " ")]:
        with pytest.raises(sqlite3.IntegrityError), store.write("prog") as tx:
            tx.execute(
                "INSERT INTO prog_cards(program, kind, updated_at, seal_request_why, seal_request_at, "
                "seal_request_by) VALUES (?, 'full', ?, ?, ?, ?)", (P, T0, why, at, by))
    bare = {"program": P, "kind": "full", "result_state": "done", "result_text": "Shipped"}
    without = cards.CardsStore.render_card_markdown(bare)
    assert without == f"📇 Card · {P} · full\nResult: done · Shipped\nOwed: none\n"
    card = cards.CardsStore(store).upsert_card(P, kind="full", seal_request=SEAL,
                                              result_state="done", result_text="Shipped")
    text = cards.CardsStore.render_card_markdown(card)
    assert text.index("Result:") < text.index("Seal:") < text.index("Owed:")
    assert "Ready to seal" in text and "conductor" in text


def test_reports_live_vocabulary_provenance_atomic_links_and_reuse(store):
    writer = reports.ReportsStore(store)
    assert reports.TRIGGER_KINDS == ("stop", "wave", "discretion", "request", "desk")
    for index_, trigger in enumerate(reports.TRIGGER_KINDS):
        writer.open_report(f"[ap:TRG{index_:03d}]", title="Trigger test", trigger_kind=trigger, now=T0)
    for trigger in ("program", "manual", "unknown"):
        with pytest.raises(ProgInvalidRecord):
            writer.open_report("[ap:BAD101]", title="Bad trigger", trigger_kind=trigger)
    opened = writer.open_report(R, title="Original title", home_program=P, brief_text="First brief",
                                opened_by="opener", now=T0)
    assert opened["trigger_kind"] == "stop"
    landed = writer.land_report(
        R, artifact_path="reports/2026/12/REP101/index.html", html_sha256="a" * 64,
        title=" Renamed ", landed_by=" first writer ", links=[(H, "human_page"),
        {"target_ap": OTHER, "link_kind": "also_program"}], writer_result_text="First result",
        now=T0 + 10, expected_version=1)
    assert (landed["landed_at"], landed["updated_at"], landed["landed_by"], landed["title"]) == (
        T0 + 10, None, "first writer", "Renamed")
    again = writer.land_report(R, artifact_path="new/index.html", html_sha256="b" * 64,
                              links=[(H, "human_page")], now=T0 + 20, expected_version=2)
    assert (again["landed_at"], again["updated_at"], again["landed_by"]) == (
        T0 + 10, T0 + 20, "first writer")
    reused = writer.open_report(
        R, title="Renamed", home_program=P, state="writing", brief_text="Second brief",
        opened_by="next opener", now=T0 + 30, expected_version=3)
    assert (reused["landed_at"], reused["updated_at"], reused["landed_by"]) == (
        T0 + 10, T0 + 20, "first writer")
    final = writer.land_report(R, artifact_path="new/index.html", html_sha256="c" * 64,
                               landed_by="second writer", writer_result_text="Second result",
                               now=T0 + 40, expected_version=4)
    assert (final["landed_at"], final["updated_at"], final["landed_by"]) == (
        T0 + 10, T0 + 40, "second writer")
    record = reports.ReportsStore.get_report(store, R)
    assert len(record["links"]) == 2
    assert [(brief["seq"], brief["writer_result_text"]) for brief in record["briefs"]] == [
        (1, "First result"), (2, "Second result")]
    assert "briefs" not in reports.ReportsStore.get_report(store, R, include_briefs=False)
    assert [brief["opened_by"] for brief in reports.ReportsStore.get_briefs(store, R)] == ["opener", "next opener"]
    assert reports.ReportsStore.list_reports(store, home_program=OTHER) == []
    assert [item["report_ap"] for item in reports.ReportsStore.list_reports(
        store, home_program=OTHER, include_also=True)] == [R]
    writer.open_report(R, title="Renamed", state="writing", expected_version=5, now=T0 + 50)
    assert [brief["seq"] for brief in reports.ReportsStore.get_briefs(store, R)] == [1, 2, 3]
    assert reports.ReportsStore.get_report(store, R)["landed_at"] == T0 + 10


def test_report_link_validation_before_transaction_and_cas_rollback(store, monkeypatch):
    writer = reports.ReportsStore(store)
    writer.open_report(R, title="Report", brief_text="Brief", now=T0)
    opened = _no_prog_transaction(monkeypatch, store)
    bad = [[(H, "bad")], [(H,)], [{"target_ap": H}], [{"target_ap": H, "link_kind": "human_page", "extra": 1}],
           [("not an AP", "human_page")], [None], "not links", 1, {}]
    for links in bad:
        with pytest.raises(ProgInvalidRecord):
            writer.land_report(R, artifact_path="index.html", html_sha256="a" * 64, links=links)
    with pytest.raises(ProgInvalidRecord):
        writer.land_report(R, artifact_path="index.html", html_sha256="a" * 64, title=" ")
    assert opened == []
    before = _events(store)
    with pytest.raises(ProgConflict):
        writer.land_report(R, artifact_path="index.html", html_sha256="a" * 64,
                           title="Not renamed", links=[(H, "human_page")], expected_version=99)
    record = reports.ReportsStore.get_report(store, R)
    assert record["title"] == "Report" and record["landed_at"] is None and record["links"] == []
    assert _events(store) == before


def test_report_landing_check_constraints_and_optional_lander(store):
    writer = reports.ReportsStore(store)
    writer.open_report(R, title="Report", now=T0)
    for assignment in ("state='landed'", "landed_by='writer'", "updated_at=1"):
        with pytest.raises(sqlite3.IntegrityError), store.write("prog") as tx:
            tx.execute("UPDATE prog_reports SET " + assignment + " WHERE report_ap=?", (R,))
    landed = writer.land_report(R, artifact_path="index.html", html_sha256="a" * 64, now=T0 + 1)
    assert landed["landed_by"] is None and landed["updated_at"] is None
    with pytest.raises(sqlite3.IntegrityError), store.write("prog") as tx:
        tx.execute("UPDATE prog_reports SET landed_by=' ' WHERE report_ap=?", (R,))


def test_rows_insert_only_exact_cas_and_unconditional_compatibility(store, monkeypatch):
    writer = rows.RowsStore(store)
    methods = [
        (lambda **kw: writer.put_row(P, "[ap:ROW101]", row_kind="result", status="landed", **kw),
         lambda: rows.RowsStore.get_row(store, P, "[ap:ROW101]")),
        (lambda **kw: writer.put_ledger_item(P, "LG-101", item_kind="debt", status="open", **kw),
         lambda: rows.RowsStore.get_ledger_item(store, P, "LG-101")),
    ]
    for put, get in methods:
        with pytest.raises(ProgConflict):
            put(expected_version=1)
        assert put(expected_version=0)["version"] == 1
        with pytest.raises(ProgConflict):
            put(expected_version=0)
        assert get()["version"] == 1
        assert put(expected_version=1)["version"] == 2
        with pytest.raises(ProgConflict):
            put(expected_version=1)
        assert put()["version"] == 3
    opened = _no_prog_transaction(monkeypatch, store)
    for put, _ in methods:
        for value in (-1, True, False, "1", 1.0):
            with pytest.raises(ProgInvalidRecord):
                put(expected_version=value)
    assert opened == []


def test_rows_batch_one_transaction_events_and_conflict_rollback(store, monkeypatch):
    writer = rows.RowsStore(store)
    before = _events(store)
    opened = _no_prog_transaction(monkeypatch, store)
    result = writer.commit_batch(
        P, rows=[{"ap": "[ap:ROW101]", "row_kind": "result", "status": "landed", "expected_version": 0,
                  "act_kind": "exit", "scope_kind": "piece", "session_role": "IMPLEMENTER", "human_ap": H,
                  "payload": {"evidence": "Good"}}],
        ledger_items=[{"item_id": "LG-101", "item_kind": "debt", "status": "open", "ref_ap": R,
                       "payload": {"reason": "Tracked"}, "expected_version": 0}], now=T0)
    assert opened == ["prog"]
    assert result["rows"][0]["payload"] == {"evidence": "Good"}
    assert result["ledger_items"][0]["version"] == 1
    assert _events(store) == before + 2
    with pytest.raises(ProgConflict):
        writer.commit_batch(
            P, rows=[{"ap": "[ap:ROW102]", "row_kind": "result", "status": "landed", "expected_version": 0}],
            ledger_items=[{"item_id": "LG-101", "item_kind": "debt", "status": "waived",
                           "expected_version": 0}], now=T0 + 1)
    assert rows.RowsStore.get_row(store, P, "[ap:ROW102]") is None
    assert rows.RowsStore.get_ledger_item(store, P, "LG-101")["status"] == "open"
    assert _events(store) == before + 2
    result = writer.commit_batch(
        P, rows=[{"ap": "[ap:ROW101]", "row_kind": "result", "status": "closed", "expected_version": 1}],
        ledger_items=[{"item_id": "LG-101", "item_kind": "debt", "status": "waived",
                       "expected_version": 1}], now=T0 + 2)
    assert result["rows"][0]["version"] == result["ledger_items"][0]["version"] == 2


def test_rows_batch_duplicate_and_all_field_preflight_before_transaction(store, monkeypatch):
    writer = rows.RowsStore(store)
    opened = _no_prog_transaction(monkeypatch, store)
    row = {"ap": "[ap:ROW101]", "row_kind": "result", "status": "landed"}
    item = {"item_id": "LG-101", "item_kind": "debt", "status": "open"}
    bad_rows = [{"ap": "invalid"}, {"row_kind": "invalid"}, {"status": "invalid"}, {"act_kind": "invalid"},
                {"scope_kind": 1}, {"session_role": 1}, {"human_ap": "invalid"}, {"payload": []},
                {"expected_version": -1}, {"expected_version": True}, {"payload": {"bad": float("nan")}},
                {"payload": {"bad": object()}}]
    bad_items = [{"item_id": ""}, {"item_kind": "invalid"}, {"status": "invalid"}, {"ref_ap": "invalid"},
                 {"payload": []}, {"expected_version": 1.0}]
    for change in bad_rows:
        with pytest.raises(ProgInvalidRecord):
            writer.commit_batch(P, rows=[row, {**row, "ap": "[ap:ROW102]", **change}], ledger_items=[item])
    for change in bad_items:
        with pytest.raises(ProgInvalidRecord):
            writer.commit_batch(P, rows=[row], ledger_items=[item, {**item, "item_id": "LG-102", **change}])
    for values in ({"rows": [row, row]}, {"ledger_items": [item, item]},
                   {"rows": [row, {**row, "ap": "[ap:row101]"}]},
                   {"ledger_items": [item, {**item, "item_id": " LG-101 "}]}):
        with pytest.raises(ProgInvalidRecord):
            writer.commit_batch(P, **values)
    assert opened == []
    assert rows.RowsStore.get_row(store, P, row["ap"]) is None


def _card_dir(tmp_path, **updates):
    folder = tmp_path / "cards"
    folder.mkdir()
    document = {"program": P, "kind": "full", "purpose": {"text": "One store"},
                "owed": {"items": ["Dan: seal it once ready"]}, **updates}
    (folder / "PRG101.json").write_text(json.dumps(document), encoding="utf-8")
    return folder


def _eastern(stamp):
    return datetime.strptime(stamp, "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo("America/New_York")).timestamp()


def _node(core="REP101", *, landed=True, created=True, trigger="stop"):
    head = ("landed 2026-12-01 09:30 · written by writer · trigger: " + trigger +
            " · updated 2026-12-02 10:45" if landed else
            "being written since 2026-12-01 08:00 · opened by opener · trigger: " + trigger)
    note = (
        f"**HTML report** · {head}\nAbout → {P}\nHome → {P}\nFor the human → {H}\nAlso on → {OTHER}\n"
        "File → artifacts/REP101/index.html, in the home's nexus-data folder\n\n"
        "## Brief\n\nFirst brief.\n\n## Brief · 2026-12-02 10:00 · opened by next opener\n\nSecond brief.\n\n"
        "## How this page is written and landed\n\nStanding instructions.\n\n## Result\n\nWriter result.")
    result = {"id": core, "name": f"[ap:{core}] 🖼️ HTML report · A clear report #prog-html", "note": note}
    if created:
        result["createdAt"] = int(_eastern("2026-12-01 08:00"))
    return result


def _artifact(repo, core="REP101", layout="programs"):
    folders = {
        "programs": f"programs/2026/12/01--PRG101--a-program/artifacts/{core}",
        "quick": f"programs/2026/12/quick/01--PRG101--a-program/artifacts/{core}",
        "docks": f"docks/DOCK01--a-dock/artifacts/{core}",
        "reports": f"reports/2026/12/{core}",
    }
    path = repo / folders[layout] / "index.html"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"<html>A real artifact.</html>")
    return path


def test_migration_default_marks_directory_and_missing_default_no_sql_write(tmp_path, monkeypatch):
    import oc_history_settings
    expected = tmp_path / "ManagerLibrary" / "app-marks" / "program-cards"
    calls = []

    def mark_path(mark):
        calls.append(mark)
        return expected

    monkeypatch.setattr(oc_history_settings, "load", lambda: SimpleNamespace(mark_path=mark_path))
    assert cards_migrate.default_cards_dir() == expected and calls == ["cards"]
    with Store.memory() as fresh:
        before = fresh.db.total_changes
        with pytest.raises(ProgInvalidRecord, match="cards_dir_missing"):
            cards_migrate.migrate(fresh, apply=True)
        assert fresh.db.total_changes == before
        assert not cards.CardsStore.is_migrated(fresh)


def test_migration_explicit_directory_isolated_from_host_and_non_directory_refused(tmp_path, monkeypatch):
    from engine.meta import records
    import oc_export

    def forbidden(*args, **kwargs):
        pytest.fail("An explicit cards directory must never read the host snapshot or artifact repository")

    monkeypatch.setattr(records, "read_snapshot", forbidden)
    monkeypatch.setattr(oc_export, "default_repository", forbidden)
    folder = _card_dir(tmp_path)
    with Store.memory() as fresh:
        summary = cards_migrate.migrate(fresh, cards_dir=folder, apply=True, verify=True, now=T0)
        assert summary["reports"] == summary["stored_reports"] == 0
        assert summary["verified"] is True
    for path in (tmp_path / "missing", folder / "PRG101.json"):
        with Store.memory() as fresh, pytest.raises(ProgInvalidRecord):
            cards_migrate.migrate(fresh, cards_dir=path, apply=True)


def test_migration_result_seal_owed_and_report_card_links_are_atomic_and_idempotent(tmp_path, monkeypatch):
    folder = _card_dir(tmp_path, seal_request=SEAL, result={"state": "done", "text": "Done", "report": R,
                                                         "no_report": " Optional reason "},
                       reports={"items": [{"id": "REP101"}, {"id": "OLD101"}]})
    repo = tmp_path / "nexus-data"
    artifact = _artifact(repo)
    with Store.memory() as fresh:
        # Schema admission has its own transactions; all imported data and the cutover share one transaction.
        cards.ensure(fresh)
        reports.ensure(fresh)
        rows.ensure(fresh)
        opened = _no_prog_transaction(monkeypatch, fresh)
        summary = cards_migrate.migrate(
            fresh, cards_dir=folder, reports_source={"nodes": [_node()], "repo_dir": str(repo)},
            apply=True, verify=True, now=T0)
        assert summary["cards"] == summary["owed"] == summary["reports"] == 1
        assert opened == ["prog"]
        card = cards.CardsStore.get_card(fresh, P)
        assert card["result_report_ap"] == R and card["result_no_report_reason"] == "Optional reason"
        assert card["seal_request"] == {"why": "Ready to seal", "at": float(T0), "by": "conductor"}
        report = reports.ReportsStore.get_report(fresh, R)
        assert report["artifact_path"] == artifact.relative_to(repo).as_posix()
        assert report["html_sha256"] == hashlib.sha256(artifact.read_bytes()).hexdigest()
        assert {"target_ap": P, "link_kind": "card_result"} in report["links"]
        assert reports.ReportsStore.get_report(fresh, "[ap:OLD101]") is None
        cards_migrate.migrate(fresh, cards_dir=folder, reports_source={"nodes": [_node()], "repo_dir": repo},
                              apply=True, verify=True, now=T0 + 1)
        assert fresh.read("SELECT COUNT(*) FROM prog_report_briefs")[0][0] == 2
        assert fresh.read("SELECT COUNT(*) FROM prog_owed_owners")[0][0] == 1


def test_migration_rolls_back_cards_reports_children_events_and_cutover_together(tmp_path, monkeypatch):
    folder = _card_dir(tmp_path, seal_request=SEAL)
    repo = tmp_path / "nexus-data"
    _artifact(repo)
    original = cards_migrate._write_report

    def interrupted(tx, record):
        original(tx, record)
        raise RuntimeError("Simulated interruption before the cutover stamp")

    monkeypatch.setattr(cards_migrate, "_write_report", interrupted)
    with Store.memory() as fresh:
        with pytest.raises(RuntimeError, match="Simulated interruption"):
            cards_migrate.migrate(fresh, cards_dir=folder, reports_source={"nodes": [_node()], "repo_dir": repo},
                                  apply=True, now=T0)
        for table in ("prog_cards", "prog_owed", "prog_owed_owners", "prog_reports",
                      "prog_report_links", "prog_report_briefs"):
            assert fresh.read("SELECT COUNT(*) FROM " + table)[0][0] == 0
        assert not cards.CardsStore.is_migrated(fresh)
        assert _events(fresh) == 0


@pytest.mark.parametrize("layout", ["programs", "quick", "docks", "reports"])
def test_migration_authoritative_artifact_locator_and_eastern_non_fabricating_history(tmp_path, layout):
    folder = _card_dir(tmp_path)
    repo = tmp_path / "nexus-data"
    artifact = _artifact(repo, layout=layout)
    with Store.memory() as fresh:
        cards_migrate.migrate(fresh, cards_dir=folder, reports_source={"nodes": [_node()], "repo_dir": repo},
                              apply=True, now=T0)
        record = reports.ReportsStore.get_report(fresh, R)
        assert record["artifact_path"] == artifact.resolve().relative_to(repo.resolve()).as_posix()
        assert record["created_at"] == _eastern("2026-12-01 08:00")
        assert record["landed_at"] == _eastern("2026-12-01 09:30")
        assert record["updated_at"] == _eastern("2026-12-02 10:45")
        assert record["landed_at"] >= record["created_at"]
        assert record["landed_by"] == "writer"
        first, second = record["briefs"]
        assert first["opened_at"] == record["created_at"] and first["opened_by"] is None
        assert second["opened_at"] == _eastern("2026-12-02 10:00")
        assert second["opened_by"] == "next opener"
        assert first["words_since_at"] is second["words_since_at"] is None
        assert first["brief_text"] == "First brief." and second["brief_text"] == "Second brief."
        assert second["writer_result_text"] == "Writer result."


def test_migration_unlanded_and_missing_created_at_use_only_recorded_stamps(tmp_path):
    folder = _card_dir(tmp_path)
    repo = tmp_path / "nexus-data"
    _artifact(repo)
    for landed in (False, True):
        with Store.memory() as fresh:
            cards_migrate.migrate(
                fresh, cards_dir=folder, reports_source={"nodes": [_node(landed=landed, created=False)], "repo_dir": repo},
                apply=True, now=T0)
            record = reports.ReportsStore.get_report(fresh, R)
            expected = _eastern("2026-12-01 09:30" if landed else "2026-12-01 08:00")
            assert record["created_at"] == expected
            assert record["briefs"][0]["opened_at"] == expected
            assert record["briefs"][0]["opened_by"] == (None if landed else "opener")
            assert record["state"] == ("landed" if landed else "writing")


def test_migration_summer_stamps_and_omitted_openers_remain_non_fabricating(tmp_path):
    folder = _card_dir(tmp_path)
    node = _node(landed=False, created=False)
    node["note"] = node["note"].replace("2026-12-01 08:00", "2026-07-01 08:00").replace(
        " · opened by opener", "").replace("2026-12-02 10:00 · opened by next opener", "2026-07-02 10:00")
    with Store.memory() as fresh:
        cards_migrate.migrate(fresh, cards_dir=folder, reports_source=[node], apply=True, now=T0)
        report = reports.ReportsStore.get_report(fresh, R)
        assert report["created_at"] == 1782907200.0  # July 1 at 12:00 UTC, not a fixed winter offset.
        assert report["briefs"][0]["opened_by"] is report["briefs"][1]["opened_by"] is None
        assert report["briefs"][1]["opened_at"] == _eastern("2026-07-02 10:00")


def test_migration_completed_filter_and_explicit_json_snapshot(tmp_path):
    folder = _card_dir(tmp_path)
    repo = tmp_path / "nexus-data"
    _artifact(repo)
    completed = {**_node("REP102"), "completed": True}
    completed_at = {**_node("REP103"), "completedAt": 1}
    other_tag = {**_node("REP104"), "name": "[ap:REP104] Not an HTML report #prog-html-old"}
    fixture = tmp_path / "reports.json"
    fixture.write_text(json.dumps({"snapshot_schema_version": 1,
                                   "nodes_export": {"nodes": [_node(), completed, completed_at, other_tag]},
                                   "repo_dir": str(repo)}), encoding="utf-8")
    with Store.memory() as fresh:
        summary = cards_migrate.migrate(fresh, cards_dir=folder, reports_source=fixture, apply=True, verify=True)
        assert summary["reports"] == summary["stored_reports"] == 1


def test_migration_live_snapshot_adapter_and_missing_snapshot_refusal(tmp_path, monkeypatch):
    from engine.meta import records
    import oc_export
    folder = _card_dir(tmp_path)
    repo = tmp_path / "nexus-data"
    _artifact(repo)
    monkeypatch.setattr(cards_migrate, "default_cards_dir", lambda: folder)
    monkeypatch.setattr(oc_export, "default_repository", lambda: repo)
    calls = []

    def read_snapshot():
        calls.append(True)
        return tmp_path / "nodes.json", [_node()]

    monkeypatch.setattr(records, "read_snapshot", read_snapshot)
    with Store.memory() as fresh:
        summary = cards_migrate.migrate(fresh, apply=True, now=T0)
        assert summary["reports"] == 1 and calls == [True]

    def missing_snapshot():
        raise FileNotFoundError("No snapshot")

    monkeypatch.setattr(records, "read_snapshot", missing_snapshot)
    with Store.memory() as fresh, pytest.raises(ProgInvalidRecord, match="snapshot"):
        cards_migrate.migrate(fresh, apply=True, now=T0)


def test_migration_malformed_seal_and_report_inputs_leave_no_data_or_stamp(store, tmp_path):
    folder = _card_dir(tmp_path, seal_request={"why": "Ready", "at": True, "by": "actor"})
    with pytest.raises(ProgInvalidRecord):
        cards_migrate.migrate(store, cards_dir=folder, apply=True)
    assert cards.CardsStore.get_card(store, P) is None
    (folder / "PRG101.json").write_text(json.dumps({"program": P}), encoding="utf-8")
    repo = tmp_path / "nexus-data"
    artifact = _artifact(repo)
    bad_nodes = [
        {**_node(), "note": "Not a report head"},
        _node(trigger="program"),
        {**_node(), "note": _node()["note"].replace("landed 2026-12-01 09:30", "landed 2026-12-01 09:30 UTC")},
        {**_node(), "note": _node()["note"].replace("2026-12-02 10:00", "2026-99-02 10:00")},
        {**_node(), "note": _node()["note"].replace("Also on → " + OTHER, "Also on → invalid")},
    ]
    with store.write("prog") as tx:
        tx.execute("DELETE FROM prog_cards_meta WHERE key='migrated_at'")
    before = _events(store)
    for node in bad_nodes:
        with pytest.raises(ProgInvalidRecord):
            cards_migrate.migrate(store, cards_dir=folder, reports_source={"nodes": [node], "repo_dir": repo},
                                  apply=True, now=T0)
        assert not cards.CardsStore.is_migrated(store)
        assert store.read("SELECT COUNT(*) FROM prog_cards")[0][0] == 0
        assert store.read("SELECT COUNT(*) FROM prog_reports")[0][0] == 0
    artifact.unlink()
    with pytest.raises(ProgInvalidRecord):
        cards_migrate.migrate(store, cards_dir=folder, reports_source={"nodes": [_node()], "repo_dir": repo},
                              apply=True, now=T0)
    assert _events(store) == before


def test_fixture_marks_cards_cutover_without_weakening_fresh_store():
    with Store.memory() as fresh:
        cards.ensure(fresh)
        assert not cards.CardsStore.is_migrated(fresh)
        with pytest.raises(cards.CardsNotMigrated):
            cards.CardsStore.get_card(fresh, P)
        mark_cutovers(fresh)
        assert cards.CardsStore.require_migrated(fresh) == str(T0)


def _scaled(path, count):
    with Store.open(path) as store:
        index.ensure(store)
        _admit(store)
        card_writer = cards.CardsStore(store)
        report_writer = reports.ReportsStore(store)
        for number in range(count):
            program = f"[ap:PRG{number:03d}]"
            report = f"[ap:REP{number:03d}]"
            card_writer.upsert_card(program, kind="full", seal_request=SEAL, updated_at=T0 + number)
            card_writer.put_owed(program, "owed", action_kind="action", text="Review",
                                 owners=("dan", "manager"), now=T0)
            report_writer.open_report(report, title=f"Report {number}", home_program=program,
                                      brief_text="Brief", opened_by="opener", now=T0 + number)
            report_writer.land_report(report, artifact_path="index.html", html_sha256="a" * 64,
                                      links=[(OTHER, "also_program")], now=T0 + number + 1)


def test_all_part_c_room_and_pk_readers_are_read_only_and_constant_sql_n5_vs_n50(tmp_path):
    counts = []
    for count in (5, 50):
        path = tmp_path / f"{count}.sqlite3"
        _scaled(path, count)
        with Store.reader(path) as reader:
            room = Room.over(reader, meta=Meta(reader, feeds={}, clock=lambda: T0), clock=lambda: T0)
            calls = {
                "card": lambda: room.card("[ap:PRG000]"),
                "program_cards": lambda: room.program_cards(limit=100),
                "cards": lambda: room.cards(limit=100),
                "report": lambda: room.report("[ap:REP000]"),
                "reports": lambda: room.reports(limit=100),
                "reports_full": lambda: room.reports(home_program=OTHER, include_also=True,
                                                     include_briefs=True, limit=100),
                "row": lambda: rows.RowsStore.get_row(reader, P, R),
                "ledger": lambda: rows.RowsStore.get_ledger_item(reader, P, "missing"),
            }
            measured = {}
            for name, call in calls.items():
                answer, statements = _trace(reader, call)
                _assert_reader(statements)
                measured[name] = len(statements)
                if name in ("program_cards", "cards"):
                    assert len(answer["items"]) == count
                    assert answer["items"][0]["seal_request"]["why"] == "Ready to seal"
                if name == "reports_full":
                    assert len(answer["items"]) == count
                    assert all(len(item["briefs"]) == 1 for item in answer["items"])
                    brief_queries = [sql for sql in statements if "FROM prog_report_briefs WHERE report_ap IN" in sql]
                    assert len(brief_queries) == 1
                if name == "report":
                    assert len(answer["data"]["briefs"]) == 1 and len(answer["data"]["links"]) == 1
            assert room.report("[ap:MIS101]")["error"]["code"] == "not_found"
            counts.append(measured)
    assert counts[0] == counts[1]


def test_report_readers_and_room_fail_closed_before_cutover(tmp_path, monkeypatch, capsys):
    path = tmp_path / "engine.sqlite3"
    with Store.open(path) as fresh:
        index.ensure(fresh)
        cards.ensure(fresh)
        reports.ensure(fresh)
        rows.ensure(fresh)
    with Store.reader(path) as reader:
        room = Room.over(reader, meta=Meta(reader, feeds={}, clock=lambda: T0), clock=lambda: T0)
        for call in (
            lambda: reports.ReportsStore.get_briefs(reader, R),
            lambda: reports.ReportsStore.get_report(reader, R),
            lambda: reports.ReportsStore.list_reports(reader),
            lambda: rows.RowsStore.get_row(reader, P, R),
            lambda: rows.RowsStore.get_ledger_item(reader, P, "LG-101"),
        ):
            with pytest.raises(cards.CardsNotMigrated):
                call()
        for call in (lambda: room.report(R), lambda: room.reports(include_also=True, include_briefs=True)):
            answer, statements = _trace(reader, call)
            _assert_reader(statements)
            assert answer["ok"] is False and answer["error"]["code"] == "cards_migration_pending"
    import oc_room
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))
    for argv in (["reports", "get", R, "--json"], ["reports", "list", "--json"]):
        assert oc_room.main(argv) == 75
        answer = json.loads(capsys.readouterr().out)
        assert answer["error"]["code"] == "cards_migration_pending"


def test_cli_reports_get_list_flags_and_report_migration_json(tmp_path, monkeypatch, capsys):
    import oc_room
    path = tmp_path / "engine.sqlite3"
    _scaled(path, 2)
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path))
    assert oc_room.main(["reports", "get", "[ap:REP000]", "--json"]) == 0
    answer = json.loads(capsys.readouterr().out)
    assert answer["data"]["briefs"][0]["seq"] == 1
    assert oc_room.main(["reports", "list", "--program", OTHER, "--include-also", "--include-briefs", "--json"]) == 0
    answer = json.loads(capsys.readouterr().out)
    assert len(answer["items"]) == 2 and all(item["briefs"] for item in answer["items"])
    assert oc_room.main(["reports", "get", "[ap:REP000]"]) == 0
    assert "[ap:REP000]" in capsys.readouterr().out
    folder = _card_dir(tmp_path)
    fixture = tmp_path / "reports.json"
    fixture.write_text(json.dumps({"nodes": [_node(landed=False)]}), encoding="utf-8")
    assert oc_room.main(["cards", "migrate", "--cards-dir", str(folder), "--reports-json", str(fixture),
                         "--dry-run", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["reports"] == 1
