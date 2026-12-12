from datetime import datetime, timezone
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from memory import l3_nexus as l3, labels, store
import oc_export_manifest as manifest
from oc_export_git import Repo
from test_mem_l2 import FakeWF, node, seed_l1


def args(db, **kw):
    return SimpleNamespace(**{"store": db, "levels": [3], "since": None,
                              "full": False, "archives": False, **kw})


def commit(repo, files, message="A fixture change"):
    for path, text in files.items():
        repo.write(path, text.encode())
    repo.add(list(files))
    return repo.commit(message)


def header(ap="ROOTAP", created="2026-12-01T12:00:00Z"):
    return f"---\nnode: fixture\nap: {ap}\nprogram: ROOTAP\ncreated: {created}\nstate: live\n---\n\n"


def fixture_repo(tmp_path, *, manifested=True):
    repo = Repo(tmp_path / "nexus")
    repo.init()
    # Every ingest fixture is post-cutover, even when it contains only standalone records.
    if manifested:
        commit(repo, {"manifest.json": json.dumps(manifest.empty_index_manifest("2026-12-01T12:01:00Z"))})
    return repo


def config(repo, **kw):
    return {"nexus_data": str(repo.path), "first_fill_days": 7, "stream_roots": {}, **kw}


def test_book_split_and_fences_and_parent_keys():
    text = header() + (
        "# [ap:ROOTAP] PROGRAM · Example #prog-root\n\nRoot text.\n\n"
        "## [ap:FIRST1] 📐 First record\n\nFirst text.\n\n"
        "### Task without an AP handle\n\nStill the first record.\n\n"
        "```markdown\n## [ap:FAKE01] Not a record\n```\n\n"
        "~~~markdown\n# [ap:FAKE02] Not a root\n~~~\n\n"
        "[desk:DR-20261202-001]\n## [ap:FAKE03] A stamped copy is not a record\n"
        "Never index it as program prose.\n[/desk:DR-20261202-001]\n\n"
        "### [ap:CHILD1] Child record\n\nChild text.\n\n"
        "## 📇 Card\n\nThe card.\n\n"
        "## [ap:LAST01] Last record\n\nLast text.")
    items = l3.split_records(text, "programs/example/PROGRAM.md")
    assert [row["suffix"] for row in items] == ["ROOT", "FIRST1", "CHILD1", "CARD", "LAST01"]
    assert [row["parent"] for row in items] == [None, "ROOT", "FIRST1", "ROOT", "ROOT"]
    assert "FAKE01" in items[1]["text"] and "FAKE02" in items[1]["text"]
    assert "Still the first" in items[1]["text"]


def test_git_ingest_chapters_book_relays_stamps_dates_and_deleted_records(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    seed_l1(db)
    repo = fixture_repo(tmp_path)
    book = "programs/2026/12/01--ROOTAP--fixture/PROGRAM.md"
    chapter = "programs/2026/12/01--ROOTAP--chapters/20261202-0100--CHAP01--note.md"
    commit(repo, {
        book: header() + "# [ap:ROOTAP] PROGRAM · Example #prog-root\n\nRoot text.\n\n"
              "## [ap:RELAY1] 📨 Steer\n\n"
              'Dan writes: "Just bring the whole thing live." (relayed by Manager-Session-351)\n\n'
              "[desk:DR-20261202-001] Copied Desk content. [/desk:DR-20261202-001]\n\n"
              "## [ap:OLDREC] Old record\n\nThis record will vanish.",
        chapter: header("CHAP01", "2026-12-02T06:00:00Z") +
                 "# [ap:CHAP01] 📎 A chapter\n\nA dated chapter."})
    result = l3.ingest(args(db), config(repo), wf=FakeWF([]))
    assert result["documents"] == 4
    root = db.execute("SELECT * FROM docs WHERE key=?", ("nx:" + book + "#ROOT",)).fetchone()
    assert root["level"] == 3 and root["kind"] == "root" and root["author"] == "program-agent"
    assert json.loads(root["meta_json"])["program_created"] == 1796126400000
    relay_key = "nx:" + book + "#RELAY1"
    assert "Copied Desk" not in db.doc_text(relay_key)
    relay = db.execute("SELECT * FROM edges WHERE rel='relays'").fetchone()
    assert relay["src"].startswith(relay_key + "¶") and relay["how"] == "verified"
    assert db.execute("SELECT dst FROM edges WHERE rel='appears_in'").fetchone()[0] == relay_key
    assert db.execute("SELECT dst FROM edges WHERE rel='child_of' AND src=?", (relay_key,)).fetchone()[0].endswith("#ROOT")
    dated = db.execute("SELECT event_ts,kind FROM docs WHERE path=?", (chapter,)).fetchone()
    assert tuple(dated) == (1796191200000, "detail")
    changed_book = header() + "# [ap:ROOTAP] PROGRAM · Example #prog-root\n\nOnly the root remains."
    commit(repo, {book: changed_book})
    reader = l3.GitRead(repo.path)
    second = l3.ingest(args(db), config(repo), wf=FakeWF([]), repo=reader)
    assert [p for p in reader.read_paths if not manifest.is_manifest_path(p)] == [book]
    assert second["files"] == 1 and second["deleted"] == 2
    assert db.execute("SELECT count(*) FROM docs WHERE path=?", (book,)).fetchone()[0] == 1
    reader = l3.GitRead(repo.path)
    third = l3.ingest(args(db), config(repo), wf=FakeWF([]), repo=reader)
    assert third["files"] == 0 and reader.read_paths == ["manifest.json"] and third["documents"] == 0
    db.close()


@pytest.mark.parametrize(("title", "tags", "path", "expected"), [
    ("📇 Card", [], "", "card"), ("A card", [], "CARD.md", "card"),
    ("🗣️ For the human · Example", [], "", "for-human"),
    ("🔭 SKYVIEW", [], "", "skyview"), ("⚖️ DECISION", [], "", "decision"),
    ("📨 Steer · Example", [], "", "steer"), ("A job", ["#prog-result"], "", "result"),
    ("📐 SPEC", [], "", "spec"), ("📎 Detail", [], "", "detail"),
    ("🧾 Answer", [], "", "boom-answer"), ("Pre-pass", [], "", "recon"),
    ("⚡ QUICK · Example", [], "", "job"), ("ConductorState", [], "", "state"),
    ("PROGRAM · Example", [], "", "root"), ("A report", [], "reports/2026/12/REPORT/index.html", "html-report"),
])
def test_locked_kind_table(title, tags, path, expected):
    assert labels.kind_of_title(title, tags, path) == expected


def test_html_reports_preserve_words_headings_and_mermaid(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    repo = fixture_repo(tmp_path)
    path = "reports/2026/12/REPORT/index.html"
    diagram = "graph TD\n" + "\n".join(f"node{i}[Diagram label {i}]" for i in range(200))
    commit(repo, {path: "<html><script>Do not index this script</script><style>Hidden CSS</style>"
                  "<svg><text>Hidden vector text</text></svg><h1>A useful report</h1>"
                  "<p>Visible report words.</p><div>More <b>visible</b> words.</div>"
                  f'<pre class="mermaid">{diagram}</pre><h2>Next heading</h2><p>After the diagram.</p></html>'})
    l3.ingest(args(db), config(repo), wf=FakeWF([]))
    text = db.doc_text("nx:" + path)
    assert "Visible report words." in text and "More visible words." in text
    assert "Hidden" not in text and "Do not index" not in text
    chunks = db.execute("SELECT text,heading FROM chunks WHERE class!='context'").fetchall()
    diagrams = [row for row in chunks if row["text"].startswith("```mermaid")]
    assert len(diagrams) == 1 and diagram in diagrams[0]["text"]
    assert any(row["heading"] == "Next heading" for row in chunks)
    doc = db.execute("SELECT kind,ap FROM docs").fetchone()
    assert tuple(doc) == ("html-report", "REPORT")
    db.close()


def test_stream_page_metadata_and_unchanged_skip(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    repo = fixture_repo(tmp_path)
    wf = FakeWF([node("residue", "[ap:ROOTRS] RESIDUE", note="A root note."),
                 node("fields", "[ap:FIELDS] FIELD NOTES", note="A field root."),
                 node("field", "[ap:FIELD1] A field page", "fields", "A retained field note."),
                 node("subs", "Sub-sessions"),
                 node("sub", "Manager-Session-351-a", "subs"),
                 node("board", "Board", "sub", "The sub-session's board.")])
    cfg = config(repo, stream_roots={"residue": "residue", "field-notes": "fields",
                                   "sub-session-page": "subs"})
    first = l3.ingest(args(db), cfg, wf=wf)
    assert first["stream_documents"] == 4
    doc = db.execute("SELECT * FROM docs WHERE key='wf:field'").fetchone()
    assert doc["author"] == "manager" and doc["kind"] == "field-notes"
    assert json.loads(doc["meta_json"])["stream_root"] == "field-notes"
    assert doc["event_ts"] == doc["modified_ts"]
    calls = len(wf.calls)
    second = l3.ingest(args(db), cfg, wf=wf)
    assert second["stream_documents"] == 0 and second["stream_unchanged"] == 4
    assert len(wf.calls[calls:]) == 3
    assert all(verb == "export" for _, verb, _ in wf.calls[calls:])
    db.close()


def test_git_dates_reuse_first_fill_log_and_incremental_range(tmp_path):
    repo = fixture_repo(tmp_path)
    path = "programs/2026/12/01--ROOTAP--fixture/README.md"
    first = commit(repo, {path: header() + "# [ap:ROOTAP] PROGRAM · Example\n\nThe first version."})

    class TrackedGit(l3.GitRead):
        def __init__(self, path):
            self.commands = []
            super().__init__(path)

        def git(self, *arguments, **kwargs):
            self.commands.append(arguments)
            return super().git(*arguments, **kwargs)

    reader = TrackedGit(repo.path)
    selected = reader.changed(since="2026-01-01")
    times = reader.modified(selected)
    assert path in times
    assert len([call for call in reader.commands if call[0] == "log"]) == 1
    second = commit(repo, {path: header() + "# [ap:ROOTAP] PROGRAM · Example\n\nThe second version."})
    reader = TrackedGit(repo.path)
    assert reader.changed(first) == [path]
    assert path in reader.modified([path])
    log = next(call for call in reader.commands if call[0] == "log")
    assert first + ".." + second in log
    assert log[-3:] == l3.ROOTS and path not in log


def test_export_card_frontmatter_keeps_colons_and_literal_title_text(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    repo = fixture_repo(tmp_path)
    path = "programs/2026/12/01--ROOTAP--fixture/CARD.md"
    title = "A program: two parallel specification paths # with literal punctuation"
    text = ("---\nprogram: ROOTAP\ntitle: " + title +
            "\nkind: full\ncreated: 2026-12-01\nnode: fixture\n---\n\n## Purpose\n\nThe card's purpose.")
    commit(repo, {path: text})
    assert l3.ingest(args(db), config(repo), wf=FakeWF([]))["documents"] == 1
    doc = db.execute("SELECT title,kind,event_ts FROM docs").fetchone()
    assert (doc["title"], doc["kind"]) == (title, "card")
    assert datetime.fromtimestamp(doc["event_ts"] / 1000, labels.NY).strftime("%Y-%m-%d") == "2026-12-01"
    db.close()


# ----------------------------------------------------------------------------- manifests (W6 Archive-Export)

HEADER = '---\nnode: fixture\nap: ROOTAP\nprogram: ROOTAP\ncreated: 2026-12-01T12:00:00Z\nstate: live\n---\n\n'


def record(path, *, node, ap, kind="spec", state="live", created="2026-12-01T12:00:01Z"):
    return {"path": path, "node_uuid": node, "ap_id": ap, "record_kind": kind,
            "export_state": state, "created_at": created, "archived_to": None}


def unit_manifest(folder, records, *, core="ROOTAP", profile="full"):
    return manifest.validate_unit_manifest({
        "schema": "nexus-export-unit/1", "unit_id": f"[ap:{core}]", "unit_core": core,
        "node_uuid": "00000001-0000-4000-8000-000000000000", "unit_kind": "program",
        "program_profile": profile, "layout_mode": "chapters", "folder": folder,
        "title": "Fixture unit", "created_at": "2026-12-01T12:00:00Z", "created_day_ny": "2026-12-01",
        "updated_at": "2026-12-01T12:01:00Z", "card_path": None, "book_path": None,
        "index_path": f"{folder}/README.md", "records": records, "docks": [], "artifacts": [],
    })


def root_manifest(*units):
    index = manifest.empty_index_manifest("2026-12-01T12:01:00Z")
    for unit in units:
        manifest.upsert_index_entry(index, unit)
    return manifest.validate_index_manifest(index)


def commit_manifests(repo, unit, files, message="Manifest fixture"):
    return commit(repo, {"manifest.json": json.dumps(root_manifest(unit), indent=2, sort_keys=True),
                         f"{unit['folder']}/manifest.json": json.dumps(unit, indent=2, sort_keys=True),
                         **files}, message)


def test_ingest_raises_when_an_advertised_unit_manifest_is_missing(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    repo = fixture_repo(tmp_path)
    folder = "programs/2026/12/01--ROOTAP--fixture"
    chapter = f"{folder}/20261201-0100--CHAP01--note.md"
    unit = unit_manifest(folder, [record(chapter, node="00000003-0000-4000-8000-000000000000", ap="[ap:CHAP01]")])
    # The root index advertises the unit, but its own manifest.json was never committed.
    commit(repo, {"manifest.json": json.dumps(root_manifest(unit), indent=2, sort_keys=True),
                  chapter: HEADER + "# [ap:CHAP01] A chapter\n\nA dated chapter.\n"})
    with pytest.raises(manifest.ManifestMissingError, match="manifest-backfill"):
        l3.ingest(args(db), config(repo), wf=FakeWF([]))
    assert db.execute("SELECT count(*) FROM docs").fetchone()[0] == 0
    db.close()


def test_manifested_record_kind_is_projected_into_the_locked_l3_vocabulary(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    repo = fixture_repo(tmp_path)
    folder = "programs/2026/12/01--ROOTAP--fixture"
    entries = [("socket", "[ap:SOCK11]", "A worker prompt"), ("human", "[ap:HUMA11]", "For the human · result"),
               ("verdict", "[ap:VERD11]", "An auditor's verdict"), ("spec", "[ap:SPEC11]", "A contract"),
               ("page", "[ap:PAGE11]", "A plain chapter")]
    records, files = [], {}
    for number, (kind, ap, title) in enumerate(entries, 1):
        path = f"{folder}/20261201-010{number}--{ap[4:-1]}--{kind}.md"
        records.append(record(path, node=f"0000000{number}-0000-4000-8000-000000000000", ap=ap, kind=kind))
        files[path] = HEADER + f"# {title}\n\nManifest-backed prose for {kind}.\n"
    unit = unit_manifest(folder, records)
    commit_manifests(repo, unit, {f"{folder}/README.md": HEADER + "# [ap:ROOTAP] PROGRAM · Fixture\n\nIndex.\n",
                                  **files})
    result = l3.ingest(args(db), config(repo), wf=FakeWF([]), repo=l3.GitRead(repo.path))
    assert result["documents"] == 6  # the five records plus the unit's README index page
    rows = {row["path"]: dict(row) for row in db.execute("SELECT path,kind,export_state,meta_json FROM docs WHERE level=3")}
    kinds = {path.rsplit("--", 1)[-1].removesuffix(".md"): row["kind"] for path, row in rows.items()
             if path != f"{folder}/README.md"}
    assert kinds == {"socket": "result", "human": "for-human", "verdict": "result", "spec": "spec", "page": "other"}
    assert all(row["kind"] in labels.KINDS[3] for row in rows.values())
    raw = {path.rsplit("--", 1)[-1].removesuffix(".md"): json.loads(row["meta_json"])["record_kind"]
           for path, row in rows.items() if path != f"{folder}/README.md"}
    assert raw == {name: name for name, _, _ in entries}
    assert all(not path.endswith("manifest.json") for path in rows)
    db.close()


def test_a_manifest_only_commit_refreshes_its_unit_incrementally(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    repo = fixture_repo(tmp_path)
    folder = "programs/2026/12/01--ROOTAP--fixture"
    chapter = f"{folder}/20261201-0100--CHAP01--note.md"
    unit = unit_manifest(folder, [record(chapter, node="00000003-0000-4000-8000-000000000000", ap="[ap:CHAP01]")])
    commit_manifests(repo, unit, {
        f"{folder}/README.md": HEADER + "# [ap:ROOTAP] PROGRAM · Fixture\n\nIndex.\n",
        chapter: HEADER + "# [ap:CHAP01] A chapter\n\nA dated chapter.\n"})
    cfg = config(repo, retention_days={"1": None, "2": 730, "3": 180, "4": None, "5": 730, "6": None})
    first = l3.ingest(args(db, full=True), cfg, wf=FakeWF([]), repo=l3.GitRead(repo.path))
    assert first["documents"] == 2  # the chapter and the unit's README index page
    key = "nx:" + chapter
    before = dict(db.execute("SELECT kind,export_state,modified_ts FROM docs WHERE key=?", (key,)).fetchone())
    assert before["export_state"] == "live" and before["modified_ts"] > 0
    # A manifest-only commit: the Markdown file does not change, only the record's export state does.
    frozen = record(chapter, node="00000003-0000-4000-8000-000000000000", ap="[ap:CHAP01]", state="frozen")
    commit_manifests(repo, unit_manifest(folder, [frozen]), {}, message="Manifest-only export_state flip")
    reader = l3.GitRead(repo.path)
    second = l3.ingest(args(db), cfg, wf=FakeWF([]), repo=reader)
    assert second["documents"] == 1 and second["files"] == 1
    assert [p for p in reader.read_paths if not manifest.is_manifest_path(p)] == [chapter]
    after = dict(db.execute("SELECT kind,export_state,modified_ts FROM docs WHERE key=?", (key,)).fetchone())
    assert after["export_state"] == "frozen" and after["kind"] == before["kind"]
    assert json.loads(db.execute("SELECT meta_json FROM docs WHERE key=?", (key,)).fetchone()[0])[
        "export_state"] == "frozen"
    assert db.execute("SELECT count(*) FROM docs WHERE path LIKE '%manifest.json'").fetchone()[0] == 0
    db.close()


def test_an_expanded_record_with_an_old_creation_date_keeps_a_nonzero_modified_ts(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    repo = fixture_repo(tmp_path)
    folder = "programs/2026/12/01--ROOTAP--fixture"
    old = f"{folder}/20261201-0200--OLDX11--old-note.md"
    # The record's own creation predates L3's window; only the manifest commit can date it afresh.
    aged = record(old, node="00000004-0000-4000-8000-000000000000", ap="[ap:OLDX11]", kind="spec",
                  created="2025-01-01T00:00:00Z")
    unit = unit_manifest(folder, [aged])
    commit_manifests(repo, unit, {
        f"{folder}/README.md": HEADER + "# [ap:ROOTAP] PROGRAM · Fixture\n\nIndex.\n",
        old: HEADER.replace("2026-12-01T12:00:00Z", "2025-01-01T00:00:00Z") + "# [ap:OLDX11] Old note\n\nOld prose.\n"})
    cfg = config(repo, retention_days={"1": None, "2": 730, "3": 180, "4": None, "5": 730, "6": None})
    assert l3.ingest(args(db, full=True), cfg, wf=FakeWF([]), repo=l3.GitRead(repo.path))["documents"] == 2
    key = "nx:" + old
    store.delete_doc(db, key)   # L3 holds no copy of it: this refresh has no stored modification date to reuse
    db.commit()
    assert db.execute("SELECT count(*) FROM docs WHERE path=?", (old,)).fetchone()[0] == 0
    # A later manifest-only touch of the same unit expands the unchanged Markdown path again.
    touched = {**aged, "export_state": "frozen"}
    commit_manifests(repo, unit_manifest(folder, [touched]), {}, message="Manifest-only metadata update")
    second = l3.ingest(args(db), cfg, wf=FakeWF([]), repo=l3.GitRead(repo.path))
    assert second["documents"] == 1 and second.get("expired_skipped", 0) == 0
    row = dict(db.execute("SELECT path,export_state,modified_ts,event_ts FROM docs WHERE path=?", (old,)).fetchone())
    assert row["export_state"] == "frozen" and row["modified_ts"] > 0
    assert row["event_ts"] < row["modified_ts"]
    db.close()


def test_a_standalone_manifested_html_report_indexes_with_zero_unit_records(tmp_path):
    """WO-1(a): a report outside every unit needs no unit record, and the HTML branch builds its own item."""
    db = store.open_index(tmp_path / "index.sqlite3")
    repo = fixture_repo(tmp_path)
    path = "reports/2026/12/RPT001/index.html"
    index = manifest.empty_index_manifest("2026-12-01T12:01:00Z")
    commit(repo, {"manifest.json": json.dumps(index, indent=2, sort_keys=True),
                  path: "<html><script>Do not index this script</script><style>Hidden CSS</style>"
                        "<svg><text>Hidden vector text</text></svg><h1>A standalone report</h1>"
                        "<p>Visible standalone report prose.</p></html>"})
    reader = l3.GitRead(repo.path)
    result = l3.ingest(args(db), config(repo), wf=FakeWF([]), repo=reader)
    assert result["files"] == 1 and result["documents"] == 1
    assert tuple(db.execute("SELECT level,kind FROM docs WHERE path=?", (path,)).fetchone()) \
        == (3, "html-report")
    text = db.doc_text("nx:" + path)
    assert "Visible standalone report prose." in text
    assert "Do not index this script" not in text
    assert "Hidden CSS" not in text and "Hidden vector text" not in text
    assert store.get_watermark(db, "l3_nexus")["cursor_text"] == reader.sha
    db.close()


def test_a_unit_manifested_html_report_beside_a_unit_record_indexes(tmp_path):
    """WO-1(b): a manifested unit's HTML report indexes beside its Markdown record, prose kept and markup dropped."""
    db = store.open_index(tmp_path / "index.sqlite3")
    repo = fixture_repo(tmp_path)
    folder = "programs/2026/12/01--ROOTAP--fixture"
    markdown = f"{folder}/20261201-0100--CHAP01--note.md"
    html = f"{folder}/artifacts/RPT002/index.html"
    unit = unit_manifest(folder, [record(markdown, node="00000003-0000-4000-8000-000000000000",
                                         ap="[ap:CHAP01]")])
    commit_manifests(repo, unit, {
        f"{folder}/README.md": HEADER + "# [ap:ROOTAP] PROGRAM · Fixture\n\nIndex.\n",
        markdown: HEADER + "# [ap:CHAP01] A chapter\n\nA dated chapter.\n",
        html: "<html><script>Do not index this script</script><style>Hidden CSS</style>"
              "<svg><text>Hidden vector text</text></svg><h1>A unit report</h1>"
              "<div>Visible unit report words.</div></html>"})
    reader = l3.GitRead(repo.path)
    result = l3.ingest(args(db), config(repo), wf=FakeWF([]), repo=reader)
    assert result["documents"] == 3      # the Markdown record, the unit's README index page and the HTML report
    rows = {row["path"]: (row["level"], row["kind"])
            for row in db.execute("SELECT path,level,kind FROM docs WHERE level=3")}
    assert rows[html] == (3, "html-report") and rows[markdown] == (3, "spec")
    text = db.doc_text("nx:" + html)
    assert "Visible unit report words." in text
    assert "Do not index this script" not in text
    assert "Hidden CSS" not in text and "Hidden vector text" not in text
    assert store.get_watermark(db, "l3_nexus")["cursor_text"] == reader.sha
    db.close()


# levels 4 and 5

from engine.desk import Desk
from memory import formats, l45_files as l45
from memory.claims_store import ClaimsStore


def claim_fixture(**kw):
    return {"id": "CLM-20261202-001", "level": 4, "heading": "Bring the system live.",
            "kind": "rule", "scope": "standing", "state": "active", "topic": "memory",
            "said_at": "2026-12-02T06:00:00Z", "holds_until": None,
            "programs": ["[ap:ROOTAP]"], "supersedes": ["CLM-20261201-001"],
            "quotes": [{"ref": "h:fixture#turn¶0", "said_at": "2026-12-02T06:00:00Z",
                        "session": "Manager-Session-351", "class": "said",
                        "text": "Just bring the whole thing live."}], **kw}


def ruling_fixture(**kw):
    return {"id": "DR-20261202-001", "level": 5, "title": "Bring the memory live",
            "outcome": "settled", "state": "active",
            "item": {"ref": "B0231.1", "program": "[ap:ROOTAP]"},
            "question": "Should the memory go live?", "ruling": "Yes, bring it live.",
            "recommend": None, "bar": [1, 2], "bar_met": True,
            "written": {"by": "desk fixture", "at": "2026-12-02T07:00:00Z"},
            "rests_on": [{"ref": "h:fixture#turn¶0", "level": 1, "verified": True}],
            "see_also": ["DR-20261201-001"],
            "notes": [{"n": 1, "basis": "quoted", "level": 1, "load_bearing": True,
                       "q": "Did Dan ask for live operation?", "a": "Yes.",
                       "quote": "Just bring the whole thing live.", "ref": "h:fixture#turn¶0"},
                      {"n": 2, "basis": "inferred", "load_bearing": False,
                       "q": "What does the Desk infer?", "a": "The implementation is ready."}],
            **kw}


def test_claims_recheck_quotes_and_replace_declared_edges(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    seed_l1(db)
    repo = fixture_repo(tmp_path)
    path = "memory/claims/memory.md"
    earlier = claim_fixture(id="CLM-20261201-001", heading="An earlier claim.",
                            state="superseded", supersedes=[], quotes=[])
    topic = {"title": "Memory", "header": "> The claim writer's thread.",
             "claims": [earlier, claim_fixture()]}
    commit(repo, {path: formats.render_topic_file(topic)})
    claims_path = tmp_path / "claims.sqlite3"
    with ClaimsStore(claims_path) as claims:
        claims.import_from_git(repo, tmp_path / "state")
    cfg = config(repo, claims_db_path=str(claims_path))
    result = l45.ingest_claims(args(db), cfg)
    assert result["documents"] == 2
    doc = db.execute("SELECT * FROM docs WHERE key=?", ("claim:CLM-20261202-001",)).fetchone()
    meta = json.loads(doc["meta_json"])
    assert doc["author"] == "claim-writer" and doc["adjudication_state"] == "active"
    assert meta["quotes"][0]["verified"] is True and not meta.get("unverified")
    assert db.execute("SELECT src,how FROM edges WHERE rel='quotes'").fetchone()[0] == "claim:CLM-20261202-001¶1"
    assert db.execute("SELECT count(*) FROM edges WHERE rel='supersedes'").fetchone()[0] == 1
    with ClaimsStore(claims_path) as claims:
        claims.db.execute("UPDATE mem_claim_quotes SET quote_text=? WHERE claim_id=?",
                          ("Just bring an invented system live.", "CLM-20261202-001"))
        claims.db.execute("DELETE FROM mem_claim_supersedes")
        next_seq = int(claims.meta()["seq"]) + 1
        claims.db.execute("UPDATE mem_claims SET updated_seq=? WHERE claim_id=?",
                          (next_seq, "CLM-20261202-001"))
        claims.db.execute("UPDATE mem_claims_meta SET seq=?", (next_seq,))
    l45.ingest_claims(args(db), cfg)
    meta = json.loads(db.execute("SELECT meta_json FROM docs WHERE key=?",
                                 ("claim:CLM-20261202-001",)).fetchone()[0])
    assert meta["unverified"] and not meta["quotes"][0]["verified"]
    assert db.execute("SELECT count(*) FROM edges WHERE rel='quotes'").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM edges WHERE rel='supersedes'").fetchone()[0] == 0
    db.close()


def live_desk(tmp_path):
    """A private live Desk store: the L5 ingest's only source, never a live database."""
    from engine.msg import Mail
    from engine.seats import Seats
    desk = Desk.open(tmp_path / "desk-test.sqlite3")
    Mail.ensure(desk.store)
    desk.mail = Mail(desk.store, Seats(desk.store))
    with desk.store.write(("desk", "msg")) as tx:
        tx.execute("UPDATE desk_counters SET value=1, text_value='live' WHERE key='cutover_state'")
        tx.execute("UPDATE msg_counters SET value=1, text_value='live' WHERE key='cutover_state'")
    return desk


def issue_ruling(desk, *, run_id="DK-20261202-120000", item_ref="B0231.1",
                 now_ms=1796200000000, **changes):
    """Issue one ruling through the real Desk facade and return its legacy projection."""
    desk.create_run(run_id, "Desk-001", "B0231",
                    [{"ref": item_ref, "program": "[ap:ROOTAP]", "sender": "Conductor",
                      "inbox_n": 1, "at": now_ms}],
                    desk_session="Manager-Session-351", now_ms=now_ms)
    ruling, _, _ = desk.commit_ruling(
        run_id, item_ref, ruling_fixture(**changes),
        delivery={"target_address": "program:[ap:ROOTAP]", "voice_label": "Desk-001",
                  "message_text": "The Desk's ruling."}, now_ms=now_ms)
    return ruling


def test_rulings_summary_grill_notes_relationships_and_stamp_cut(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    seed_l1(db)
    desk = live_desk(tmp_path)
    ruling = issue_ruling(
        desk, ruling="Yes. [desk:DR-20261201-002] A copied ruling. [/desk:DR-20261201-002]")
    cfg = {"engine_store_path": str(desk.store.path)}
    first = l45.ingest_rulings(args(db), cfg, desk=desk)
    assert first["mode"] == "rebuild" and first["documents"] == 1
    doc = db.execute("SELECT * FROM docs WHERE level=5").fetchone()
    assert doc["author"] == "desk" and doc["kind"] == "ruling"
    assert doc["path"] == "desk:" + ruling["id"]
    chunks = db.execute("SELECT seq,class,retrievable,text FROM chunks WHERE doc_id=? ORDER BY seq",
                        (doc["doc_id"],)).fetchall()
    assert [(row["class"], row["retrievable"]) for row in chunks] == [
        ("context", 0), ("ruling", 1), ("note", 1), ("note", 0)]
    assert chunks[2]["text"] == formats.render_grill_note(ruling["notes"][0])
    assert "A copied ruling" not in db.doc_text(doc["key"])
    rels = {row["rel"] for row in db.execute("SELECT rel FROM edges")}
    assert {"owns", "rests_on", "for_item", "see_also", "about", "appears_in"} <= rels
    assert db.execute("SELECT how FROM edges WHERE rel='rests_on'").fetchone()[0] == "verified"
    # The ruling is immutable; a later rebuild re-verifies its evidence against the current L1.
    db.upsert_doc({"key": "h:fixture#turn", "level": 1, "author": "dan", "kind": "turn",
                   "session": "Manager-Session-351", "event_ts": 1796199000000},
                  [{"seq": 0, "text": "An invented statement that was never said.", "class": "said"}])
    db.commit()
    second = l45.ingest_rulings(args(db, full=True), cfg, desk=desk)
    assert second["mode"] == "rebuild"
    assert db.execute("SELECT how FROM edges WHERE rel='rests_on'").fetchone()[0] == "declared"
    db.close()
    desk.close()


def test_independent_level_four_and_five_watermarks_do_not_skip_other_files(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    seed_l1(db)
    repo = fixture_repo(tmp_path)
    desk = live_desk(tmp_path)
    issue_ruling(desk)
    claim_path = "memory/claims/memory.md"
    commit(repo, {claim_path: formats.render_topic_file(
        {"title": "Memory", "header": "", "claims": [claim_fixture(supersedes=[])]})})
    claims_path = tmp_path / "claims.sqlite3"
    with ClaimsStore(claims_path) as claims:
        claims.import_from_git(repo, tmp_path / "state")
        identity = claims.meta()["store_id"]
    cfg = config(repo, claims_db_path=str(claims_path))
    assert l45.ingest_claims(args(db), cfg)["documents"] == 1
    l4 = store.get_watermark(db, "l4_claims")
    assert l4["store_id"] == identity and l4["cursor_int"] == 1
    assert store.get_watermark(db, "l5_desk") is None
    cfg = config(repo, claims_db_path=str(claims_path),
                 engine_store_path=str(desk.store.path))
    first = l45.ingest_rulings(args(db), cfg, desk=desk)
    assert first["mode"] == "rebuild" and first["documents"] == 1
    assert store.get_watermark(db, "l4_claims")["store_id"] == identity
    assert store.get_watermark(db, "l3_nexus") is None
    assert store.get_watermark(db, "l3_history") is None
    seq = desk.seq_witness(0)[1]
    l5 = store.get_watermark(db, "l5_desk")
    assert l5["store_id"] == first["store_id"]
    assert l5["cursor_int"] == seq
    assert l5["chain_hash"] == first["chain_hash"]
    changes = db.total_changes
    assert l45.ingest_claims(args(db), cfg)["documents"] == 0
    assert l45.ingest_rulings(args(db), cfg, desk=desk)["documents"] == 0
    assert db.total_changes == changes
    db.close()
    desk.close()


def test_empty_claim_and_ruling_sources_succeed_without_documents(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    repo = fixture_repo(tmp_path)
    desk = live_desk(tmp_path)
    cfg = config(repo, claims_db_path=str(tmp_path / "claims.sqlite3"),
                 engine_store_path=str(desk.store.path))
    assert l45.ingest_claims(args(db), cfg)["documents"] == 0
    # No desk= seam: the ingest opens Desk.reader(cfg['engine_store_path']) itself.
    result = l45.ingest_rulings(args(db), cfg)
    assert result["documents"] == 0
    assert (store.get_watermark(db, "l5_desk") or {}).get("cursor_int") == 0
    assert db.execute("SELECT count(*) FROM docs").fetchone()[0] == 0
    db.close()
    desk.close()


def test_ruling_refresh_preserves_stamps_owned_by_other_pages(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    seed_l1(db)
    desk = live_desk(tmp_path)
    ruling = issue_ruling(desk)
    cfg = {"engine_store_path": str(desk.store.path)}
    key = "ruling:" + ruling["id"]
    assert l45.ingest_rulings(args(db), cfg, desk=desk)["documents"] == 1
    before = db.execute("SELECT page_sha,content_sha FROM docs WHERE key=?", (key,)).fetchone()
    stamp_edge = {"src": key, "rel": "appears_in", "dst": "wf:external-page",
                  "src_level": 5, "dst_level": 3, "how": "mechanical"}
    db.upsert_doc({"key": "wf:external-page", "level": 3, "author": "program-agent",
                   "kind": "steer", "event_ts": 1796200000000},
                  [{"text": "The program's own retained text.", "class": "program"}], [stamp_edge])
    db.commit()
    desk.record_fate(ruling["id"], "confirm", actor_kind="manager", now_ms=1796200100000)
    assert l45.ingest_rulings(args(db), cfg, desk=desk)["documents"] == 1
    after = db.execute("SELECT page_sha,content_sha FROM docs WHERE key=?", (key,)).fetchone()
    assert after["page_sha"] == before["page_sha"]
    assert after["content_sha"] != before["content_sha"]
    assert db.execute("SELECT dst FROM edges WHERE rel='appears_in'").fetchone()[0] == "wf:external-page"
    db.close()
    desk.close()


@pytest.mark.parametrize("legacy_meta", ["{}", "", '{"legacy": true}'])
@pytest.mark.parametrize("verifiable", [True, False])
def test_legacy_ruling_quote_metadata_rebuilds_once_without_vector_churn(
        tmp_path, monkeypatch, legacy_meta, verifiable):
    """Structured Desk rows repair old edges once; unchanged L5 text keeps its exact stored vectors."""
    from memory.codec import index_sizes
    from memory.spaces import SPACES
    monkeypatch.setattr(formats, "parse_grill_note",
                        lambda text: pytest.fail("Structured L5 ingest must not parse note prose"))
    db = store.open_index(tmp_path / "index.sqlite3")
    seed_l1(db)
    desk = live_desk(tmp_path)
    notes = ruling_fixture()["notes"]
    if not verifiable:
        notes[0]["quote"] = "This invented quotation was never said by Dan."
    ruling = issue_ruling(desk, notes=notes)
    cfg = {"engine_store_path": str(desk.store.path)}
    l45.ingest_rulings(args(db), cfg, desk=desk)
    key = "ruling:" + ruling["id"]
    before_doc = db.execute("SELECT * FROM docs WHERE key=?", (key,)).fetchone()
    built = l45.ruling_document(db, ruling, modified=before_doc["modified_ts"])
    old_doc = {k: v for k, v in built[0].items() if k not in ("content_sha", "page_sha")}
    old_doc["meta_json"]["rests_on"][0]["verified"] = True
    old_edges = [{**edge, "how": "verified", "meta_json": legacy_meta}
                 if edge["rel"] == "rests_on" else edge for edge in built[2]]
    l45.replace_document(db, l45.pages.finish_doc(old_doc, built[1], old_edges))
    chunk_id = db.execute("SELECT c.chunk_id FROM chunks c JOIN docs d USING(doc_id) "
                          "WHERE d.key=? AND c.class='ruling'", (key,)).fetchone()[0]
    space = SPACES["pplx-ctx-2048"]
    db.execute("INSERT INTO vec(chunk_id,space,model,v,page_sha) VALUES(?,?,?,?,?)",
               (chunk_id, space.name, space.model, b"\0" * index_sizes(db, space.dimensions)[0],
                before_doc["page_sha"]))
    db.commit()
    vectors = [tuple(row) for row in db.execute("SELECT space,model,v,page_sha FROM vec")]
    authority = desk.seq_witness(0)
    captured = []
    db.set_trace_callback(captured.append)
    try:
        repaired = l45.ingest_rulings(args(db), cfg, desk=desk)
    finally:
        db.set_trace_callback(None)
    assert repaired["mode"] == "rebuild" and repaired["documents"] == 1
    checks = [sql for sql in captured if 'meta_json NOT LIKE' in sql]
    assert len(checks) == 1
    stored = db.execute("SELECT how,meta_json FROM edges WHERE src=? AND rel='rests_on'", (key,)).fetchone()
    assert stored["how"] == ("verified" if verifiable else "declared")
    if verifiable:
        assert json.loads(stored["meta_json"])["quote"] == notes[0]["quote"]
    assert db.execute("SELECT page_sha FROM docs WHERE key=?", (key,)).fetchone()[0] == before_doc["page_sha"]
    assert [tuple(row) for row in db.execute("SELECT space,model,v,page_sha FROM vec")] == vectors
    assert desk.seq_witness(0) == authority
    changes = db.total_changes
    again = l45.ingest_rulings(args(db), cfg, desk=desk)
    assert again["mode"] == "incremental" and again["documents"] == 0
    assert db.total_changes == changes
    db.close()
    desk.close()


def test_claim_quotation_cannot_verify_pasted_words_in_the_named_turn(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    text = "These are copied agent words, not Dan's own words."
    db.upsert_doc({"key": "h:fixture#turn", "level": 1, "author": "dan",
                   "kind": "turn", "event_ts": 1796200000000},
                  [{"seq": 0, "text": "These are my own opening words.", "class": "said"},
                   {"seq": 1, "text": text, "class": "pasted"}])
    assert l45.quote.check(text, db.doc_text("h:fixture#turn¶0"))
    assert not l45.verified_quote(db, text, "h:fixture#turn¶0")
    db.close()
