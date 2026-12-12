"""The real backfill over isolated cache and archive files, never the live Overlay."""
import json
from types import SimpleNamespace

import pytest

import oc_meta
from engine.meta import records
from engine.store import Store


def node(identifier, name, parent=None, note="", created=100):
    return {"id": identifier, "name": name, "note": note, "parent_id": parent, "createdAt": created}


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


@pytest.fixture
def corpus(tmp_path, monkeypatch):
    import oc_archive_cut
    monkeypatch.setattr(oc_archive_cut, "ledger_read", lambda: [])
    snapshot = write(tmp_path / "snapshot.json", {"snapshot_schema_version": 1, "nodes_export": {"nodes": [
        node("root", "[ap:PROGRAM] A program #prog-root"),
        node("working", "📁 Working notes", "root"),
        node("socket", "[ap:SOCKET] ⚖️ RESULT · Leg 1 · done #prog-result", "root"),
        node("unknown", "[ap:UNKNOWN] Report · a one-off shape", "root"),
        node("note", "[ap:NOTE] Unusual title", "working"),
        node("page", "[ap:PAGE] Outside material"),
        node("drift", "[ap:DRIFT] 📊 Instrument #prog-spec", "root"),
        node("apless", "⚡ HELPER · no AP", "root"),
    ]}})
    archives = tmp_path / "archives"
    archived = [
        node("cut", "[ap:CUTDOCK] Earlier record · cut at -001", note="Moved out of [ap:RECOVERED] at close."),
        node("archived", "[ap:ARCHIVED] ⚖️ GO · conf: high", "cut"),
    ]
    header = {"root_ids": ["cut"], "format": "workflowy-nexus-archive"}
    write(archives / "one.json", {"archive": header, "nodes": archived})
    write(archives / "same-again.json", {"archive": header, "nodes": archived})
    return snapshot, archives


def test_dry_run_reads_archives_but_never_creates_tables_or_writes(corpus, tmp_path, monkeypatch):
    snapshot, archives = corpus
    path = tmp_path / "fixture.sqlite3"
    with Store.open(path):
        pass
    files = [snapshot, *archives.glob("*.json"), path]
    before = {f: f.read_bytes() for f in files}
    with Store.reader(path) as store:
        monkeypatch.setattr(store, "schema", lambda *a, **k: pytest.fail("dry run created a schema"))
        monkeypatch.setattr(store, "write", lambda *a, **k: pytest.fail("dry run opened a write"))
        report = records.backfill_kinds(store, snapshot=snapshot, archives=archives, dry_run=True)
        assert not records.present(store)
    assert {f: f.read_bytes() for f in files} == before
    assert report["errors"] == []
    assert report["planned"] == 8 and report["inserted"] == 0
    assert report["counts"]["unknown"] == 1
    assert report["live"]["ap_bearing"] == 6
    assert report["live"]["program_without_ap"] == 2
    assert report["archives"]["ap_bearing"] == 4
    assert report["archives"]["distinct_carriers"] == 2
    assert report["archives"]["also_live"] == []
    assert report["duplicates"] == []  # two exports of one UUID do not duplicate identity
    assert report["outside_evidence"] == {"total": 1, "recovered": 1, "without_program": 0}
    assert report["tag_findings"][0]["ap"] == "[ap:DRIFT]"


def test_actual_backfill_is_insert_only_and_stored_unknown_is_not_rejudged(corpus, monkeypatch):
    snapshot, archives = corpus
    with Store.memory() as store:
        result = records.backfill_kinds(store, snapshot=snapshot, archives=archives)
        assert result["inserted"] == result["planned"]
        archived = records.record(store, "archived")
        assert archived["program"] == "[ap:RECOVERED]" and archived["kind"] == "verdict"
        assert archived["carriers"] == 0 and archived["node"] is None
        live = records.record(store, "socket")
        assert (live["carriers"], live["node"], live["source"], live["rule"]) == (1, "socket", "backfill", "tag")
        assert records.record(store, "note")["rule"] == "position"
        rows = records.records(store)
        monkeypatch.setattr(records, "classify", lambda *a, **k: pytest.fail("re-judged an already typed AP"))
        again = records.backfill_kinds(store, snapshot=snapshot, archives=archives)
        assert again["planned"] == again["inserted"] == 0
        assert again["skipped"] == len(rows)
        assert records.records(store) == rows


def test_different_carriers_are_never_selected_even_when_their_names_match(corpus):
    snapshot, archives = corpus
    data = json.loads(snapshot.read_text())
    data["nodes_export"]["nodes"].extend([
        node("copy", "[ap:SOCKET] ⚖️ RESULT · Copy #prog-result", "root"),
        node("conflict-a", "[ap:CONFLICT] ⚖️ RESULT · One #prog-result", "root"),
        node("conflict-b", "[ap:CONFLICT] ⚖️ DECISION · Two #prog-decision", "root"),
    ])
    write(snapshot, data)
    with Store.memory() as store:
        report = records.backfill_kinds(store, snapshot=snapshot, archives=archives)
        assert records.record(store, "socket")["kind"] == "socket"
        assert records.record(store, "socket")["carriers"] == 2
        assert records.record(store, "socket")["node"] is None
        assert records.record(store, "conflict")["kind"] == "unknown"
        assert records.record(store, "conflict")["rule"] is None
        assert len(report["duplicates"]) == 2


@pytest.mark.parametrize("archived,ap", [(False, "ZNYSBM"), (True, "IJ563O")])
def test_agreeing_copies_keep_the_kind_and_earliest_rule_without_selecting_a_uuid(corpus, archived, ap):
    snapshot, archives = corpus
    copies = [node("copy-one", f"[ap:{ap}] 📨 Steer · the same message #prog-steer", "cut" if archived else "root"),
              node("copy-two", f"[ap:{ap}] 📨 Steer · the same message", "cut" if archived else "root")]
    if archived:
        write(archives / "copies.json", {"nodes": copies})
    else:
        data = json.loads(snapshot.read_text())
        data["nodes_export"]["nodes"].extend(copies)
        write(snapshot, data)
    with Store.memory() as store:
        records.backfill_kinds(store, snapshot=snapshot, archives=archives)
        row = records.record(store, ap)
        assert row["kind"] == "steer" and row["rule"] == "tag"
        assert row["program"] == ("[ap:RECOVERED]" if archived else "[ap:PROGRAM]")
        assert row["carriers"] == (0 if archived else 2) and row["node"] is None


def test_same_kind_but_conflicting_programs_still_has_no_chosen_owner(corpus):
    snapshot, archives = corpus
    data = json.loads(snapshot.read_text())
    data["nodes_export"]["nodes"].extend([
        node("other-root", "[ap:OTHER] Another program #prog-root"),
        node("one", "[ap:CONFLICT] 📨 Steer · one", "root"),
        node("two", "[ap:CONFLICT] 📨 Steer · two", "other-root"),
    ])
    write(snapshot, data)
    with Store.memory() as store:
        records.backfill_kinds(store, snapshot=snapshot, archives=archives)
        row = records.record(store, "conflict")
        assert (row["kind"], row["program"], row["rule"], row["node"]) == ("unknown", None, None, None)


def test_archives_can_be_disabled_and_source_is_provenance_only(corpus):
    snapshot, _ = corpus
    with Store.memory() as store:
        report = records.backfill_kinds(store, snapshot=snapshot, archives=False, source="inferred")
        assert report["archives"]["enabled"] is False
        assert report["planned"] == 6
        assert {r["source"] for r in records.records(store)} == {"inferred"}
        assert records.record(store, "archived") is None


def test_preloaded_snapshot_is_shared_without_another_disk_read(corpus, monkeypatch):
    snapshot, _ = corpus
    path, nodes = records.read_snapshot(snapshot)
    assert path == snapshot and len(nodes) == 8
    monkeypatch.setattr(records, "read_snapshot", lambda *a: pytest.fail("reread the shared snapshot"))
    with Store.memory() as store:
        result = records.backfill_kinds(store, snapshot=nodes, archives=False, source="inferred")
        assert result["inserted"] == 6
        assert records.record(store, "socket")["source"] == "inferred"


def test_cut_ledger_recovers_program_without_a_title_guess(corpus, monkeypatch):
    import oc_archive_cut
    snapshot, archives = corpus
    write(archives / "ledger-cut.json", {"archive": {"root_ids": ["ledger-cut"]}, "nodes": [
        node("ledger-cut", "An earlier Dock with no program name"),
        node("ledger-child", "[ap:LEDGERCHILD] ⚖️ RESULT · A landed record", "ledger-cut"),
    ]})
    monkeypatch.setattr(oc_archive_cut, "ledger_read", lambda: [
        {"event": "cut", "program": "[ap:EXPLICIT]", "dock": "ledger-cut",
         "placements": [{"root": "ledger-child", "original_parent": "somewhere"}]},
    ])
    with Store.memory() as store:
        records.backfill_kinds(store, snapshot=snapshot, archives=archives)
        assert records.record(store, "ledgerchild")["program"] == "[ap:EXPLICIT]"


def test_conflicting_program_hints_are_left_null(corpus, monkeypatch):
    import oc_archive_cut
    snapshot, archives = corpus
    monkeypatch.setattr(oc_archive_cut, "ledger_read", lambda: [
        {"event": "cut", "program": "[ap:OTHER]", "dock": "cut"},
    ])
    with Store.memory() as store:
        records.backfill_kinds(store, snapshot=snapshot, archives=archives)
        assert records.record(store, "archived")["program"] is None


def test_backfill_dry_run_cli_opens_only_a_reader_and_includes_archives(corpus, monkeypatch, capsys):
    snapshot, archives = corpus
    with Store.memory() as store:
        def open_meta(*, write=False):
            assert write is False
            return SimpleNamespace(store=store)
        monkeypatch.setattr(oc_meta, "open_meta", open_meta)
        assert oc_meta.main(["backfill-kinds", "--snapshot", str(snapshot), "--archives", str(archives),
                             "--dry-run", "--json"]) == 0
        report = json.loads(capsys.readouterr().out)
        assert report["dry_run"] is True and report["archives"]["files"] == 2
        assert not records.present(store)


def test_unreadable_archive_is_reported_not_silently_counted(corpus):
    snapshot, archives = corpus
    (archives / "broken.json").write_text("{broken")
    report = records.backfill_kinds(None, snapshot=snapshot, archives=archives, dry_run=True)
    assert len(report["errors"]) == 1
    assert report["archives"]["files"] == 2
    assert report["planned"] == 8
