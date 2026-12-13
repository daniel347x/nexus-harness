"""Private synthetic regressions for the manifest backfill and indexed L3 ingest."""
from copy import deepcopy
import json
import multiprocessing
from pathlib import Path
import resource
import time

import pytest

from memory import l3_nexus as l3, store
from test_mem_l2 import FakeWF
from test_mem_l3 import (HEADER, args, commit, config, fixture_repo, record,
                         root_manifest, unit_manifest)


def population(repo, count, *, units=1, file_bytes=1024):
    """Commit real Git blobs and manifests; no memory or engine authority outside this fixture."""
    manifests, files = [], {}
    for group in range(units):
        core = f"U{group:05d}"
        folder = f"programs/fixture-{group}"
        records = []
        for number in range(group * count // units, (group + 1) * count // units):
            path = f"{folder}/record-{number:05d}.md"
            records.append(record(path, node=f"{number + 1:08x}-0000-4000-8000-000000000000",
                                  ap=f"[ap:R{number:05d}]"))
            # One source paragraph with a file-specific word avoids quadratic equal-copy matches.
            prefix = f"# Fixture record {number}\n\n"
            word = f"record{number:05d} "
            files[path] = (prefix + word * (file_bytes // len(word) + 1))[:file_bytes]
        unit = unit_manifest(folder, records, core=core)
        unit["index_path"] = None
        manifests.append(unit)
    payload = {"manifest.json": json.dumps(root_manifest(*manifests))}
    payload.update({f"{u['folder']}/manifest.json": json.dumps(u) for u in manifests})
    return manifests, files, payload


class ObservedGit(l3.GitRead):
    def __init__(self, path):
        self.payload_batches = []
        self.commands = []
        self.revision_batches = []
        super().__init__(path)

    def git(self, *arguments, **kwargs):
        self.commands.append((arguments, kwargs.get("input_bytes")))
        return super().git(*arguments, **kwargs)

    def read(self, paths):
        if any(not path.endswith("manifest.json") for path in paths):
            self.payload_batches.append(list(paths))
        return super().read(paths)

    def read_at(self, revision, paths):
        self.revision_batches.append((revision, list(paths)))
        return super().read_at(revision, paths)


def test_manifest_diff_selects_one_of_fifty_and_ignores_timestamp_noise(tmp_path):
    repo = fixture_repo(tmp_path)
    units, files, manifests = population(repo, 50)
    previous = commit(repo, {**manifests, **files})
    with store.open_index(tmp_path / "index.sqlite3") as db:
        l3.ingest(args(db, full=True), config(repo), wf=FakeWF([]))
        updated = deepcopy(units[0])
        updated["updated_at"] = "2026-12-12T12:00:00Z"
        for item in updated["records"]:
            item["updated_at"] = "2026-12-12T12:00:00Z"
        selected = updated["records"][17]["path"]
        updated["records"][17]["export_state"] = "frozen"
        commit(repo, {f"{updated['folder']}/manifest.json": json.dumps(updated)})
        reader = ObservedGit(repo.path)
        result = l3.ingest(args(db), config(repo), wf=FakeWF([]), repo=reader)
        assert result["files"] == result["documents"] == 1
        assert reader.payload_batches == [[selected]]
        assert db.execute("SELECT export_state FROM docs WHERE path=?", (selected,)).fetchone()[0] == "frozen"
        # Exactly one historical cat-file batch obtains the previous manifest, not a per-path git show.
        historical = [paths for revision, paths in reader.revision_batches if revision == previous]
        assert historical == [[f"{updated['folder']}/manifest.json"]]
        updated["updated_at"] = "2026-12-12T13:00:00Z"
        commit(repo, {f"{updated['folder']}/manifest.json": json.dumps(updated)})
        reader = ObservedGit(repo.path)
        result = l3.ingest(args(db), config(repo), wf=FakeWF([]), repo=reader)
        assert result["files"] == result["documents"] == 0
        assert reader.payload_batches == []


@pytest.mark.parametrize("field,value", [
    ("title", "A newly titled unit"), ("program_profile", "quick"),
    ("node_uuid", "ffffffff-0000-4000-8000-000000000000"),
    ("created_at", "2026-12-02T12:00:00Z"), ("created_day_ny", "2026-12-02"),
    ("unit_id", "[ap:NEW111]"), ("unit_core", "NEW111"),
])
def test_unit_metadata_change_still_refreshes_all_records(tmp_path, field, value):
    repo = fixture_repo(tmp_path)
    units, files, manifests = population(repo, 50)
    commit(repo, {**manifests, **files})
    with store.open_index(tmp_path / "index.sqlite3") as db:
        l3.ingest(args(db, full=True), config(repo), wf=FakeWF([]))
        updated = deepcopy(units[0])
        updated[field] = value
        # Both identity projections change together, as the manifest validator requires.
        if field in ("unit_id", "unit_core"):
            updated.update(unit_id="[ap:NEW111]", unit_core="NEW111")
        commit(repo, {"manifest.json": json.dumps(root_manifest(updated)),
                      f"{updated['folder']}/manifest.json": json.dumps(updated)})
        reader = ObservedGit(repo.path)
        result = l3.ingest(args(db), config(repo), wf=FakeWF([]), repo=reader)
        assert result["files"] == 50
        assert {p for batch in reader.payload_batches for p in batch} == set(files)
        if field == "title":
            assert all("A newly titled unit" in row[0] for row in db.execute(
                "SELECT text FROM chunks WHERE class='context'"))


def test_manifest_entry_add_remove_and_special_path_changes_are_selective(tmp_path):
    repo = fixture_repo(tmp_path)
    units, files, manifests = population(repo, 4)
    commit(repo, {**manifests, **files})
    with store.open_index(tmp_path / "index.sqlite3") as db:
        l3.ingest(args(db, full=True), config(repo), wf=FakeWF([]))
        updated = deepcopy(units[0])
        removed = updated["records"].pop(0)["path"]
        added = f"{updated['folder']}/a-new-record.md"
        updated["records"].append(record(added, node="fffffffe-0000-4000-8000-000000000000",
                                          ap="[ap:NEW111]"))
        index_path = f"{updated['folder']}/README.md"
        updated["index_path"] = index_path
        # Remove the old blob in Git too; its prefetched key must be deleted.
        repo.git("rm", "--", removed)
        commit(repo, {f"{updated['folder']}/manifest.json": json.dumps(updated),
                      added: "# A new record\n\nNew record prose.",
                      index_path: HEADER + "# A new index\n\nIndex prose."})
        reader = ObservedGit(repo.path)
        result = l3.ingest(args(db), config(repo), wf=FakeWF([]), repo=reader)
        assert result["files"] == 3 and result["deleted"] == 1
        assert {p for b in reader.payload_batches for p in b} == {removed, added, index_path}
        assert db.execute("SELECT 1 FROM docs WHERE path=?", (removed,)).fetchone() is None


def test_unit_metadata_refresh_includes_its_html_reports(tmp_path):
    repo = fixture_repo(tmp_path)
    units, files, manifests = population(repo, 2)
    unit = units[0]
    report = f"{unit['folder']}/artifacts/RPT001/index.html"
    unit["artifacts"] = [{"ident": "RPT001", "rel_dir": "artifacts/RPT001",
                          "repo_dir": f"{unit['folder']}/artifacts/RPT001",
                          "files": ["index.html"], "has_lead": False}]
    manifests[f"{unit['folder']}/manifest.json"] = json.dumps(unit)
    commit(repo, {**manifests, **files, report: "<h1>A report</h1><p>Real report prose.</p>"})
    with store.open_index(tmp_path / "index.sqlite3") as db:
        l3.ingest(args(db, full=True), config(repo), wf=FakeWF([]))
        unit["title"] = "New unit metadata"
        commit(repo, {f"{unit['folder']}/manifest.json": json.dumps(unit)})
        reader = ObservedGit(repo.path)
        result = l3.ingest(args(db), config(repo), wf=FakeWF([]), repo=reader)
        assert result["files"] == 3
        assert report in {p for batch in reader.payload_batches for p in batch}
        assert "New unit metadata" in db.execute(
            "SELECT text FROM chunks c JOIN docs d USING(doc_id) WHERE d.path=? AND c.class='context'",
            (report,)).fetchone()[0]


def test_backfill_batches_commit_and_survive_a_mid_batch_abort(tmp_path, monkeypatch):
    repo = fixture_repo(tmp_path, manifested=False)
    units, files, manifests = population(repo, 200, units=2, file_bytes=50_000)
    previous = commit(repo, files)  # Simulate the pre-manifest index watermark.
    final = commit(repo, manifests)
    index_path = tmp_path / "index.sqlite3"
    db = store.open_index(index_path)
    store.set_watermark(db, "l3_nexus", cursor_text=previous)
    db.commit()
    reader = ObservedGit(repo.path)
    commits, writes = [], 0
    original_commit = store.Index.commit
    original_write = l3.pages.write_doc

    def observe_commit(connection):
        original_commit(connection)
        if connection is db:
            assert not connection.in_transaction
            commits.append(connection.execute("SELECT count(*) FROM docs").fetchone()[0])

    def abort(connection, built):
        nonlocal writes
        assert connection.in_transaction  # The first savepoint cannot auto-commit one doc.
        writes += 1
        if writes == 70:
            raise RuntimeError("Synthetic mid-batch interruption")
        return original_write(connection, built)

    monkeypatch.setattr(store.Index, "commit", observe_commit)
    monkeypatch.setattr(l3.pages, "write_doc", abort)
    with pytest.raises(RuntimeError, match="mid-batch"):
        l3.ingest(args(db), config(repo), wf=FakeWF([]), repo=reader)
    assert commits == [64]
    assert not db.in_transaction
    assert db.execute("SELECT count(*) FROM docs").fetchone()[0] == 64
    assert store.get_watermark(db, "l3_nexus")["cursor_text"] == previous
    db.close()
    with store.open_reader(path=index_path) as recovered:
        assert recovered.execute("SELECT count(*) FROM docs").fetchone()[0] == 64
        assert store.get_watermark(recovered, "l3_nexus")["cursor_text"] == previous
    monkeypatch.setattr(l3.pages, "write_doc", original_write)
    db = store.open_index(index_path)
    commits.clear()
    reader = ObservedGit(repo.path)
    result = l3.ingest(args(db), config(repo), wf=FakeWF([]), repo=reader)
    assert result["documents"] == 136 and result["unchanged"] == 64
    assert [len(batch) for batch in reader.payload_batches] == [64, 36, 64, 36]
    assert all(sum(len(files[p].encode()) for p in batch) <= l3.BATCH_BYTES
               for batch in reader.payload_batches)
    assert all(len({p.split("/")[1] for p in batch}) == 1 for batch in reader.payload_batches)
    assert commits == [64, 100, 164, 200, 200]
    assert store.get_watermark(db, "l3_nexus")["cursor_text"] == final
    assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    db.close()


def test_byte_budget_uses_blob_sizes_before_reading(tmp_path):
    repo = fixture_repo(tmp_path)
    _, files, manifests = population(repo, 12, file_bytes=2 * 1024 * 1024)
    commit(repo, {**manifests, **files})
    with store.open_index(tmp_path / "index.sqlite3") as db:
        reader = ObservedGit(repo.path)
        l3.ingest(args(db, full=True), config(repo), wf=FakeWF([]), repo=reader)
        assert [len(batch) for batch in reader.payload_batches] == [8, 4]
        assert all(sum(len(files[p].encode()) for p in batch) <= l3.BATCH_BYTES
                   for batch in reader.payload_batches)


def test_indivisible_oversized_blob_is_committed_alone_without_truncation(tmp_path, monkeypatch):
    repo = fixture_repo(tmp_path)
    _, files, manifests = population(repo, 2, file_bytes=1024)
    first, second = sorted(files)
    files[first] = "# An oversized record\n\n" + "Whole source words. " * 900_000
    assert len(files[first].encode()) > l3.BATCH_BYTES
    commit(repo, {**manifests, **files})
    db = store.open_index(tmp_path / "index.sqlite3")
    reader = ObservedGit(repo.path)
    original_read = reader.read

    def read_after_commit(paths):
        if paths == [second]:
            assert not db.in_transaction
            assert db.execute("SELECT count(*) FROM docs").fetchone()[0] == 1
        return original_read(paths)

    monkeypatch.setattr(reader, "read", read_after_commit)
    result = l3.ingest(args(db, full=True), config(repo), wf=FakeWF([]), repo=reader)
    assert result["documents"] == 2
    assert reader.payload_batches == [[first], [second]]
    indexed = db.doc_text("nx:" + first)
    # Normal paragraph chunk boundaries add whitespace, not lost source words.
    assert indexed.count("Whole source words.") == 900_000
    assert indexed.replace("Whole source words.", "").strip() == ""
    db.close()


def test_additive_path_index_is_idempotent_and_keeps_v3_readers_strict(tmp_path):
    path = tmp_path / "index.sqlite3"
    db = store.open_index(path)
    db.execute("DROP INDEX docs_level_path")
    db.commit()
    db.close()
    with store.open_reader(path=path) as reader:
        assert reader.execute("PRAGMA user_version").fetchone()[0] == 3
        assert reader.execute("SELECT 1 FROM sqlite_master WHERE name='docs_level_path'").fetchone() is None
    for _ in range(2):
        with store.open_index(path) as db:
            assert db.execute("PRAGMA user_version").fetchone()[0] == 3
            for sql in (
                "SELECT path, MAX(modified_ts) FROM docs WHERE level=3 AND path IS NOT NULL GROUP BY path",
                "SELECT path, key FROM docs WHERE level=3 AND path IS NOT NULL",
                "SELECT key FROM docs WHERE level=3 AND path='fixture.md'",
            ):
                plan = " ".join(r["detail"] for r in db.execute("EXPLAIN QUERY PLAN " + sql))
                assert "docs_level_path" in plan and "SCAN docs" not in plan


def _measure_backfill(repo_path, index_path, queue):
    """Fresh process peak RSS is measured only around the real ingest, not fixture construction."""
    baseline = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    started = time.monotonic()
    try:
        db = store.open_index(index_path)
        reader = ObservedGit(repo_path)
        result = l3.ingest(args(db, full=True), {"nexus_data": str(repo_path), "stream_roots": {}},
                           wf=FakeWF([]), repo=reader)
        db.close()
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        queue.put({"seconds": time.monotonic() - started,
                   "rss_delta": (peak - baseline) * 1024,
                   "baseline_peak_rss": baseline * 1024, "peak_rss": peak * 1024,
                   "documents": result["documents"],
                   "max_files": max(map(len, reader.payload_batches))})
    except BaseException as error:
        queue.put({"error": repr(error)})


@pytest.mark.exclusive
def test_five_hundred_file_backfill_wall_clock_and_peak_rss(tmp_path, record_property):
    repo = fixture_repo(tmp_path)
    _, files, manifests = population(repo, 500, units=5, file_bytes=40_000)
    assert sum(len(text.encode()) for text in files.values()) == 20_000_000
    commit(repo, {**manifests, **files})
    context = multiprocessing.get_context("spawn")
    queue = context.Queue()
    process = context.Process(target=_measure_backfill,
                              args=(repo.path, tmp_path / "index.sqlite3", queue))
    process.start()
    try:
        measured = queue.get(timeout=60)
        process.join(timeout=10)
        assert process.exitcode == 0 and "error" not in measured, measured
        for name, value in measured.items():
            record_property(name, value)
        assert measured["documents"] == 500 and measured["max_files"] <= 64
        assert measured["seconds"] < 10, measured
        assert measured["rss_delta"] < 150 * 1024 * 1024, measured
    finally:
        if process.is_alive():
            process.terminate()
            process.join(timeout=10)
        queue.close()
