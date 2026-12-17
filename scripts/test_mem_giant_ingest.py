"""D-92 copy, fingerprint and vector regressions, with an opt-in private giant-blob proof.

The real-data test requires D92_GIANT_SOURCE, reads only commit ecb3eef2 from that
Git repository, and copies its manifests and three named blobs into a disposable
fixture. It never opens a live index, engine, host, daemon or ordinary ingest.
"""
import ctypes
import hashlib
import inspect
import json
import os
from pathlib import Path
import resource
import subprocess
import sys
from types import SimpleNamespace

import pytest

import oc_mem
from memory import codec, l2_sessions as pages, l3_nexus as l3, store
from memory.spaces import SPACES
from test_mem_l2 import FakeRoom, FakeWF
from test_mem_l3 import args, commit, config, fixture_repo


GIANT_REVISION = "ecb3eef256646461f68305872dfa021a3b681c1f"
GIANT_FOLDER = "programs/2026/11/03--6MU3WV--conversation-view"
GIANTS = (
    ("QG0AEM", "20261125-1844--QG0AEM--unit-u26-rounds-membership-and-t.md", 23_628_535),
    ("ec63099d", "20261129-1642--ec63099d--unit-u23-selection-descriptor-an.md", 22_828_709),
    ("3868a3ff", "20261201-1246--3868a3ff--unit-u27-round-commands-and-boun.md", 21_132_660),
)
MODIFIED = 1_797_117_770_000


def legacy_finish(doc, chunks, linked):
    """The pre-correction hash recipe, used only as an independent byte oracle."""
    doc = dict(doc)
    doc["content_sha"] = store.digest(json.dumps(
        {"doc": doc, "chunks": chunks, "edges": linked}, ensure_ascii=False, sort_keys=True))
    doc["page_sha"] = store.digest("\n\n".join(chunk["text"] for chunk in chunks))
    return doc, chunks, linked


@pytest.mark.parametrize("texts", [[], [""], ["", ""], ["🧾 café\n漢字", "", "quotes \" \\ \t\n"]])
def test_streamed_fingerprints_match_the_exact_old_json_and_separator_bytes(texts, monkeypatch):
    doc = {"key": "nx:hash", "level": 3, "title": "Unicode 🧾", "meta_json": {
        "nested": [None, True, 1.5, {"z": "café", "a": "漢字"}]}}
    chunks = [{"seq": n, "text": text, "class": "program"} for n, text in enumerate(texts)]
    linked = [{"src": "nx:hash", "rel": "mentions", "dst": "topic:🧾"}]
    expected = legacy_finish(doc, chunks, linked)
    monkeypatch.setattr(pages.json, "dumps", lambda *a, **k: pytest.fail("Whole JSON must not be staged"))
    assert pages.finish_doc(doc, chunks, linked) == expected
    assert "content_sha" not in doc and "page_sha" not in doc


@pytest.mark.parametrize("ending", ["\n\n\n", "\r\n\r\n", "\n\r\r\n", ""])
def test_frontmatter_body_matches_the_old_slice_for_all_blank_line_endings(ending):
    import re
    text = "\ufeff---\nap: FIX001\ntitle: Literal: # title\n---" + ending
    if ending:
        text += "# 🧾 Body\n\nAll retained words.\n"
    old_match = re.match(r"\A\ufeff?---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|$)", text, re.S)
    expected = text[old_match.end():].lstrip("\r\n")
    assert l3.frontmatter(text) == ({"ap": "FIX001", "title": "Literal: # title"}, expected)
    assert l3._strip_frontmatter_body(text) == expected
    assert l3._strip_frontmatter_body("No header\n") == "No header\n"


def test_git_read_at_streams_pinned_utf8_missing_and_nonblob_replies(tmp_path, monkeypatch):
    repo = fixture_repo(tmp_path)
    path = "programs/fixture/a.md"
    previous = commit(repo, {path: "# 🧾 café\n\nThe pinned first words."})
    commit(repo, {path: "# Later words"})
    repo.write("programs/fixture/invalid.md", b"Bad UTF-8: \xff\n")
    repo.add(["programs/fixture/invalid.md"])
    repo.commit("Invalid UTF-8 fixture")
    reader = l3.GitRead(repo.path)
    original = reader.git

    def no_whole_batch(*arguments, **kwargs):
        assert arguments[:2] != ("cat-file", "--batch")
        return original(*arguments, **kwargs)

    monkeypatch.setattr(reader, "git", no_whole_batch)
    before = reader.bytes_read
    assert reader.read_at(previous, [path, "programs/fixture/missing.md", "programs/fixture"]) == {
        path: "# 🧾 café\n\nThe pinned first words.",
        "programs/fixture/missing.md": None, "programs/fixture": None}
    assert reader.read(["programs/fixture/invalid.md"]) == {
        "programs/fixture/invalid.md": "Bad UTF-8: \ufffd\n"}
    assert reader.bytes_read > before and reader.seconds > 0
    assert reader.read_at(previous, []) == {}


def test_verified_page_drops_verification_staging_before_hashing(tmp_path, monkeypatch):
    original = pages.finish_doc

    def check(doc, chunks, linked):
        locals_ = inspect.currentframe().f_back.f_locals
        assert not {"text", "clean", "paragraphs", "ranges", "spans"} & locals_.keys()
        return original(doc, chunks, linked)

    monkeypatch.setattr(pages, "finish_doc", check)
    with store.open_index(tmp_path / "index.sqlite3") as db:
        built = pages.verified_page(db, {
            "key": "nx:staging", "level": 3, "author": "program-agent",
            "kind": "detail", "event_ts": MODIFIED},
            '# A page\n\n> "These quoted words were not said."\n\n🧾 Source words.', "Context")
        assert built[0]["meta_json"]["quotes"]["spans"] > 0


@pytest.mark.parametrize("platform", ["darwin", "win32"])
def test_trim_is_not_required_on_other_platforms(monkeypatch, platform):
    monkeypatch.setattr(store.sys, "platform", platform)
    monkeypatch.setattr(ctypes, "CDLL", lambda *a: pytest.fail("No libc load on this platform"))
    assert store.trim_heap() is None


@pytest.mark.parametrize("failure", ["missing library", "missing symbol", None])
def test_linux_trim_is_best_effort_and_passes_zero(monkeypatch, failure):
    called = []

    class Trim:
        def __call__(self, padding):
            called.append(padding)
            return 1

    trim = Trim()

    def load(name):
        assert name == "libc.so.6"
        if failure == "missing library":
            raise OSError("No glibc on this Linux")
        return SimpleNamespace() if failure else SimpleNamespace(malloc_trim=trim)

    monkeypatch.setattr(store.sys, "platform", "linux")
    monkeypatch.setattr(ctypes, "CDLL", load)
    assert store.trim_heap() is None
    assert called == ([] if failure else [0])


def test_l3_releases_each_source_before_write_and_trims_only_committed_large_batches(tmp_path, monkeypatch):
    repo = fixture_repo(tmp_path)
    first, second = "programs/fixture/a.md", "programs/fixture/b.md"
    commit(repo, {first: "# 🧾 Large source\n\n" + "Retained source words. " * 200_000,
                  second: "# Small source\n\nRetained small words."})
    seen, trims = [], []
    original_document, original_write = l3.document, pages.write_doc

    def observe_document(db, path, item, *a, **kw):
        seen.append(item)
        return original_document(db, path, item, *a, **kw)

    def observe_write(db, built):
        assert "text" not in seen[-1]
        return original_write(db, built)

    monkeypatch.setattr(l3, "document", observe_document)
    monkeypatch.setattr(pages, "write_doc", observe_write)
    with store.open_index(tmp_path / "index.sqlite3") as db:
        monkeypatch.setattr(store, "trim_heap", lambda: trims.append(db.in_transaction))
        assert l3.ingest(args(db, full=True), config(repo), wf=FakeWF([]), room=FakeRoom())["documents"] == 2
        assert trims == [False]
        assert len(seen) == 2 and all("text" not in item for item in seen)


def test_driver_trims_between_existing_source_owners(tmp_path, monkeypatch):
    from memory import l1_history, embed
    calls = []

    def source(name):
        def run(*a):
            calls.append(name)
            return {}
        return run

    monkeypatch.setattr(l1_history, "ingest", source("L1"))
    monkeypatch.setattr(oc_mem, "lazy", lambda module, name: source(module))
    monkeypatch.setattr(store, "trim_heap", lambda: calls.append("trim"))
    monkeypatch.setattr(embed, "observe_documents", lambda *a, **kw: None)
    with store.open_index(tmp_path / "index.sqlite3") as db:
        request = SimpleNamespace(store=db, levels=[1, 2, 3], l6_dock=None, no_embed=True)
        assert oc_mem.cmd_ingest(request, {"state_dir": str(tmp_path / "state")}) == 0
    assert calls == ["L1", "trim", "l2_sessions", "trim",
                     "l3_history", "trim", "l3_nexus", "trim", "app_notes"]


@pytest.mark.parametrize("encoding,width", [("f16", 4096), (codec.ENCODING, 1024)])
@pytest.mark.parametrize("level", [1, 2, 3, 4, 5, 6])
def test_digest_vector_keys_keep_duplicate_order_class_retrievability_and_exact_payloads(
        tmp_path, encoding, width, level):
    space = SPACES["pplx-ctx-2048"]
    doc = {"key": "nx:retention", "level": level, "author": "program-agent",
           "kind": "detail", "event_ts": MODIFIED}
    chunks = [{"text": "Identical 🧾 words", "class": cls, "retrievable": retrieve}
              for cls, retrieve in [("program", 1), ("program", 1), ("relayed", 1), ("program", 0)]]
    with store.open_index(tmp_path / "index.sqlite3") as db:
        store.update_manifest(db, vector_encoding=encoding)
        db.upsert_doc(*pages.finish_doc(doc, chunks, []))
        old_sha = db.execute("SELECT page_sha FROM docs").fetchone()[0]
        for row in db.execute("SELECT chunk_id,seq FROM chunks ORDER BY seq"):
            db.execute("INSERT INTO vec(chunk_id,space,model,v,page_sha) VALUES(?,?,?,?,?)",
                       (row["chunk_id"], space.name, space.model, bytes([row["seq"] + 1]) * width,
                        None if row["seq"] == 0 else old_sha))
        changed = [chunks[0], chunks[2], chunks[1],
                   {"text": "Identical 🧾 words", "class": "manager", "retrievable": 1},
                   {"text": "New source words", "class": "program", "retrievable": 1}]
        assert db.upsert_doc(*pages.finish_doc({**doc, "modified_ts": MODIFIED + 1}, changed, []))
        kept = [tuple(row) for row in db.execute(
            "SELECT c.seq,v.space,v.model,v.v,v.page_sha FROM chunks c JOIN vec v USING(chunk_id) ORDER BY c.seq")]
        expected = [(seq, space.name, space.model, bytes([old_seq + 1]) * width, old_sha)
                    for seq, old_seq in [(0, 0), (1, 2), (2, 1)]] if level > 2 else []
        assert kept == expected
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3


def _rss():
    fields = {}
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith(("VmRSS:", "VmHWM:")):
            key, value, _ = line.split()
            fields[key.rstrip(":")] = int(value) * 1024
    fields["ru_maxrss"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024
    return fields


def _build_giant(reader, db, path, unit, state):
    entry = next(record for record in unit["records"] if record["path"] == path)
    entry = {**entry, "export_state": state}
    text = reader.read([path]).pop(path)
    item, = l3.split_records(text, path, manifest_meta=l3._manifest_meta(unit, entry, path))
    del text
    built = l3.document(db, path, item, MODIFIED, unit["title"],
                        unit_manifest=unit, record_manifest=entry)
    del item["text"], item
    return built


def _vector_bytes(seq):
    return hashlib.sha256(str(seq).encode("ascii")).digest() * 32


def _giant_worker(request):
    """Fresh-process oracle or Probe 5A shape; all SQLite writes are private derived fixtures."""
    root = Path(request["root"])
    assert Path(os.environ["OC_ENGINE_DIR"]).is_relative_to(root)
    reader = l3.GitRead(root / "nexus")
    db = store.open_index(root / (request["mode"] + ".sqlite3"))
    store.update_manifest(db, vector_encoding=codec.ENCODING)
    index = json.loads(reader.read(["manifest.json"])["manifest.json"])
    unit_path = f"{GIANT_FOLDER}/manifest.json"
    if request["mode"] == "oracle":
        pages.finish_doc = legacy_finish
        unit = json.loads(reader.read([unit_path])[unit_path])
        path = request["path"]
        result = {}
        for state in ("live", "frozen"):
            built = _build_giant(reader, db, path, unit, state)
            result[state] = {key: built[0][key] for key in ("content_sha", "page_sha")}
            result[state]["chunks"] = len(built[1])
            del built
            store.trim_heap()
        result["memory"] = _rss()
    else:
        manifest_paths = [f"{entry['folder']}/manifest.json" for entry in index["units"].values()]
        units = {path: json.loads(text) for path, text in reader.read(manifest_paths).items()}
        records_by_path = {entry["path"]: entry for unit in units.values() for entry in unit["records"]}
        indexed_modified = {f"programs/private/{n:05d}.md": MODIFIED for n in range(30_000)}
        indexed_keys = {path: ["nx:" + path] for path in indexed_modified}
        unit = units[unit_path]
        result = {"setup": {"manifests": len(units), "records": len(records_by_path),
                            "indexed_paths": len(indexed_keys), **_rss()}, "files": []}
        for name, filename, size in GIANTS:
            path = f"{GIANT_FOLDER}/{filename}"
            expected = request["oracles"][path]
            row = {"name": name, "source_bytes": size, "phases": {}}
            for state, phase in (("live", "insert"), ("frozen", "replace")):
                built = _build_giant(reader, db, path, unit, state)
                hashes = {key: built[0][key] for key in ("content_sha", "page_sha")}
                assert hashes == {key: expected[state][key] for key in hashes}
                assert len(built[1]) == expected[state]["chunks"]
                assert pages.write_doc(db, built)
                del built
                db.commit()
                store.trim_heap()
                row["phases"][phase] = {**hashes, **_rss()}
                if phase == "insert":
                    original_sha = hashes["page_sha"]
                    for chunk in db.execute(
                            "SELECT c.chunk_id,c.seq FROM chunks c JOIN docs d USING(doc_id) "
                            "WHERE d.path=? AND c.retrievable=1 ORDER BY c.seq", (path,)):
                        db.execute("INSERT INTO vec(chunk_id,space,model,v,page_sha) VALUES(?,?,?,?,?)",
                                   (chunk["chunk_id"], "pplx-ctx-2048", SPACES["pplx-ctx-2048"].model,
                                    _vector_bytes(chunk["seq"]), original_sha))
                    db.commit()
                    store.trim_heap()
                else:
                    checked, vector_sha = 0, hashlib.sha256()
                    for chunk in db.execute(
                            "SELECT c.seq,v.space,v.model,v.v,v.page_sha FROM chunks c "
                            "JOIN docs d USING(doc_id) JOIN vec v USING(chunk_id) WHERE d.path=? ORDER BY c.seq",
                            (path,)):
                        assert chunk["space"] == "pplx-ctx-2048"
                        assert chunk["model"] == SPACES["pplx-ctx-2048"].model
                        assert chunk["v"] == _vector_bytes(chunk["seq"])
                        assert chunk["page_sha"] == original_sha
                        vector_sha.update(chunk["v"])
                        checked += 1
                    targets = db.execute(
                        "SELECT count(*) FROM chunks c JOIN docs d USING(doc_id) "
                        "WHERE d.path=? AND c.retrievable=1", (path,)).fetchone()[0]
                    assert checked == targets > 0
                    row["vectors"] = {"checked": checked, "payload_sha256": vector_sha.hexdigest(),
                                      "exact_retention": True}
            assert row["phases"]["insert"]["page_sha"] == row["phases"]["replace"]["page_sha"]
            assert row["phases"]["insert"]["content_sha"] != row["phases"]["replace"]["content_sha"]
            result["files"].append(row)
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3
        assert db.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        result["final"] = _rss()
        result["user_version"] = 3
        result["private_engine_dir"] = os.environ["OC_ENGINE_DIR"]
        result["engine_database_created"] = (Path(os.environ["OC_ENGINE_DIR"]) / "engine.sqlite3").exists()
        assert not result["engine_database_created"]
    db.close()
    Path(request["output"]).write_text(json.dumps(result, indent=2), encoding="utf-8")


@pytest.mark.exclusive
@pytest.mark.skipif(not os.environ.get("D92_GIANT_SOURCE"), reason="Opt-in pinned giant Git fixtures")
def test_three_named_giants_insert_and_vector_replace_below_500_mb(tmp_path, record_property):
    """Reproduce Probe 5A with all manifests, 30k maps, both writes and independent old hash oracles."""
    from oc_export_git import Repo
    source = Path(os.environ["D92_GIANT_SOURCE"])
    reader = l3.GitRead(source)
    index = json.loads(reader.read_at(GIANT_REVISION, ["manifest.json"])["manifest.json"])
    fixture = Repo(tmp_path / "nexus")
    fixture.init()
    paths = ["manifest.json"] + [
        f"{entry['folder']}/manifest.json" for entry in index["units"].values()]
    paths += [f"{GIANT_FOLDER}/{filename}" for _, filename, _ in GIANTS]
    for path in paths:
        destination = fixture.path / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        with destination.open("wb") as output:
            subprocess.run(["git", "-C", str(source), "show", f"{GIANT_REVISION}:{path}"],
                           stdout=output, stderr=subprocess.PIPE, check=True, timeout=60)
    fixture.add(paths)
    fixture.commit("Private pinned giant fixtures")
    evidence = Path(os.environ.get("D92_GIANT_EVIDENCE", tmp_path / "evidence"))
    evidence.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "OC_ENGINE_DIR": str(tmp_path / "engine")}

    def run(mode, name, **kwargs):
        output = evidence / f"{name}.json"
        request = tmp_path / f"{name}-request.json"
        request.write_text(json.dumps({"root": str(tmp_path), "mode": mode,
                                       "output": str(output), **kwargs}), encoding="utf-8")
        subprocess.run([sys.executable, str(Path(__file__).resolve()), str(request)],
                       check=True, timeout=180, env=env, capture_output=True, text=True)
        return json.loads(output.read_text())

    oracles = {}
    inputs = []
    for name, filename, size in GIANTS:
        path = f"{GIANT_FOLDER}/{filename}"
        file = fixture.path / path
        assert file.stat().st_size == size
        with file.open("rb") as stream:
            sha = hashlib.file_digest(stream, "sha256").hexdigest()
        inputs.append({"name": name, "path": path, "bytes": size, "sha256": sha})
        oracles[path] = run("oracle", f"oracle-{name}", path=path)
    measured = run("probe", "probe-5a", oracles=oracles)
    measured["inputs"] = inputs
    measured["source_revision"] = GIANT_REVISION
    (evidence / "proof.json").write_text(json.dumps(measured, indent=2), encoding="utf-8")
    for name, value in measured.items():
        record_property(name, json.dumps(value))
    assert measured["setup"]["manifests"] == 282
    assert measured["setup"]["indexed_paths"] == 30_000
    # This is the existing release card's ceiling, not a new production limit.
    assert measured["final"]["VmHWM"] < 500_000_000, measured
    assert measured["final"]["ru_maxrss"] < 500_000_000, measured


if __name__ == "__main__":
    _giant_worker(json.loads(Path(sys.argv[1]).read_text()))
