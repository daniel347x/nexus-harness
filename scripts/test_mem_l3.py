from datetime import datetime
import json
from types import SimpleNamespace

import pytest

from memory import l3_nexus as l3, labels, store
import oc_export_manifest as manifest
from oc_export_git import Repo
from test_mem_l2 import FakeRoom, FakeWF, node, seed_l1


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
        "# [ap:ROOTAP] PROGRAM · Example\n\nRoot text.\n\n"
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
        book: header() + "# [ap:ROOTAP] PROGRAM · Example\n\nRoot text.\n\n"
              "## [ap:RELAY1] 📨 Steer\n\n"
              'Dan writes: "Just bring the whole thing live." (relayed by Manager-Session-351)\n\n'
              "[desk:DR-20261202-001] Copied Desk content. [/desk:DR-20261202-001]\n\n"
              "## [ap:OLDREC] Old record\n\nThis record will vanish.",
        chapter: header("CHAP01", "2026-12-02T06:00:00Z") +
                 "# [ap:CHAP01] 📎 A chapter\n\nA dated chapter."})
    result = l3.ingest(args(db), config(repo), wf=FakeWF([]), room=FakeRoom())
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
    assert tuple(dated) == (1796191200000, "page")
    changed_book = header() + "# [ap:ROOTAP] PROGRAM · Example\n\nOnly the root remains."
    commit(repo, {book: changed_book})
    reader = l3.GitRead(repo.path)
    second = l3.ingest(args(db), config(repo), wf=FakeWF([]), room=FakeRoom(), repo=reader)
    assert [p for p in reader.read_paths if not manifest.is_manifest_path(p)] == [book]
    assert second["files"] == 1 and second["deleted"] == 2
    assert db.execute("SELECT count(*) FROM docs WHERE path=?", (book,)).fetchone()[0] == 1
    reader = l3.GitRead(repo.path)
    third = l3.ingest(args(db), config(repo), wf=FakeWF([]), room=FakeRoom(), repo=reader)
    assert third["files"] == 0 and reader.read_paths == ["manifest.json"] and third["documents"] == 0
    db.close()


@pytest.mark.parametrize(("path", "suffix", "expected"), [
    ("programs/example/CARD.md", "", "card"),
    ("programs/example/README.md", "", "root"),
    ("programs/example/PROGRAM.md", "ROOT", "root"),
    ("programs/example/PROGRAM.md", "SPEC11", "page"),
    ("reports/2026/12/REPORT/index.html", "", "html-report"),
    ("programs/example/artifacts/RPT/index.html", "", "html-report"),
    ("programs/example/20261201-0100--CHAP01--note.md", "CHAP01", "page"),
])
def test_locked_kind_table_is_structural_filename_only(path, suffix, expected):
    assert l3._structural_kind(path, suffix) == expected
    assert expected in labels.KINDS[3]


def test_html_reports_preserve_words_headings_and_mermaid(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    repo = fixture_repo(tmp_path)
    path = "reports/2026/12/REPORT/index.html"
    diagram = "graph TD\n" + "\n".join(f"node{i}[Diagram label {i}]" for i in range(200))
    commit(repo, {path: "<html><script>Do not index this script</script><style>Hidden CSS</style>"
                  "<svg><text>Hidden vector text</text></svg><h1>A useful report</h1>"
                  "<p>Visible report words.</p><div>More <b>visible</b> words.</div>"
                  f'<pre class="mermaid">{diagram}</pre><h2>Next heading</h2><p>After the diagram.</p></html>'})
    l3.ingest(args(db), config(repo), wf=FakeWF([]), room=FakeRoom())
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
    first = l3.ingest(args(db), cfg, wf=wf, room=FakeRoom())
    assert first["stream_documents"] == 4
    doc = db.execute("SELECT * FROM docs WHERE key='wf:field'").fetchone()
    assert doc["author"] == "manager" and doc["kind"] == "field-notes"
    assert json.loads(doc["meta_json"])["stream_root"] == "field-notes"
    assert doc["event_ts"] == doc["modified_ts"]
    calls = len(wf.calls)
    second = l3.ingest(args(db), cfg, wf=wf, room=FakeRoom())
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
    assert l3.ingest(args(db), config(repo), wf=FakeWF([]), room=FakeRoom())["documents"] == 1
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
    with pytest.raises(manifest.ManifestMissingError, match="is missing"):
        l3.ingest(args(db), config(repo), wf=FakeWF([]), room=FakeRoom())
    assert db.execute("SELECT count(*) FROM docs").fetchone()[0] == 0
    db.close()


def test_manifested_records_index_structural_kinds_with_zero_record_kind_in_meta(tmp_path):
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
    result = l3.ingest(args(db), config(repo), wf=FakeWF([]), room=FakeRoom(), repo=l3.GitRead(repo.path))
    assert result["documents"] == 6  # the five records plus the unit's README index page
    rows = {row["path"]: dict(row) for row in db.execute(
        "SELECT path,kind,export_state,meta_json FROM docs WHERE level=3")}
    # The export manifest's own record kind is never projected: only the filename decides.
    assert {path: row["kind"] for path, row in rows.items() if path != f"{folder}/README.md"} == {
        path: "page" for path in files}
    assert rows[f"{folder}/README.md"]["kind"] == "root"
    assert all(row["kind"] in labels.KINDS[3] for row in rows.values())
    assert all("record_kind" not in json.loads(row["meta_json"]) for row in rows.values())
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
    first = l3.ingest(args(db, full=True), cfg, wf=FakeWF([]), room=FakeRoom(), repo=l3.GitRead(repo.path))
    assert first["documents"] == 2  # the chapter and the unit's README index page
    key = "nx:" + chapter
    before = dict(db.execute("SELECT kind,export_state,modified_ts FROM docs WHERE key=?", (key,)).fetchone())
    assert before["export_state"] == "live" and before["modified_ts"] > 0
    # A manifest-only commit: the Markdown file does not change, only the record's export state does.
    frozen = record(chapter, node="00000003-0000-4000-8000-000000000000", ap="[ap:CHAP01]", state="frozen")
    commit_manifests(repo, unit_manifest(folder, [frozen]), {}, message="Manifest-only export_state flip")
    reader = l3.GitRead(repo.path)
    second = l3.ingest(args(db), cfg, wf=FakeWF([]), room=FakeRoom(), repo=reader)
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
    assert l3.ingest(args(db, full=True), cfg, wf=FakeWF([]), room=FakeRoom(), repo=l3.GitRead(repo.path))["documents"] == 2
    key = "nx:" + old
    store.delete_doc(db, key)   # L3 holds no copy of it: this refresh has no stored modification date to reuse
    db.commit()
    assert db.execute("SELECT count(*) FROM docs WHERE path=?", (old,)).fetchone()[0] == 0
    # A later manifest-only touch of the same unit expands the unchanged Markdown path again.
    touched = {**aged, "export_state": "frozen"}
    commit_manifests(repo, unit_manifest(folder, [touched]), {}, message="Manifest-only metadata update")
    second = l3.ingest(args(db), cfg, wf=FakeWF([]), room=FakeRoom(), repo=l3.GitRead(repo.path))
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
    result = l3.ingest(args(db), config(repo), wf=FakeWF([]), room=FakeRoom(), repo=reader)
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
    result = l3.ingest(args(db), config(repo), wf=FakeWF([]), room=FakeRoom(), repo=reader)
    assert result["documents"] == 3      # the Markdown record, the unit's README index page and the HTML report
    rows = {row["path"]: (row["level"], row["kind"])
            for row in db.execute("SELECT path,level,kind FROM docs WHERE level=3")}
    assert rows[html] == (3, "html-report") and rows[markdown] == (3, "page")
    text = db.doc_text("nx:" + html)
    assert "Visible unit report words." in text
    assert "Do not index this script" not in text
    assert "Hidden CSS" not in text and "Hidden vector text" not in text
    assert store.get_watermark(db, "l3_nexus")["cursor_text"] == reader.sha
    db.close()


# level 4 claims

from memory import l45_files as l45
from memory.claims_store import ClaimsStore


def add_claim(claims, *, heading, supersedes=(), quotes=(), day="20261202"):
    """Write one claim through the ClaimsStore authority; no Git source is read."""
    return claims.add_claims([{
        "claim": {"topic": "memory", "heading": heading, "kind": "rule", "scope": "standing",
                  "state": "active", "said_at": "2026-12-02T06:00:00Z", "holds_until": None,
                  "programs": ["[ap:ROOTAP]"], "quotes": list(quotes),
                  "supersedes": list(supersedes)},
        "topic_title": "Memory", "topic_header": "> The claim writer's thread."}],
        day=day, now_ms=1796200000000)


def test_claims_recheck_quotes_and_replace_declared_edges(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    seed_l1(db)
    claims_path = tmp_path / "claims.sqlite3"
    with ClaimsStore(claims_path) as claims:
        earlier = add_claim(claims, heading="An earlier claim.")["accepted"][0]
        assert earlier["id"] == "CLM-20261202-001"
        main = add_claim(
            claims, heading="Bring the system live.", supersedes=[earlier["id"]],
            quotes=[{"ref": "h:fixture#turn¶0", "text": "Just bring the whole thing live."}],
        )["accepted"][0]
        assert main["id"] == "CLM-20261202-002"
    cfg = {"claims_db_path": str(claims_path)}
    result = l45.ingest_claims(args(db), cfg)
    assert result["documents"] == 2
    doc = db.execute("SELECT * FROM docs WHERE key=?", ("claim:" + main["id"],)).fetchone()
    meta = json.loads(doc["meta_json"])
    assert doc["author"] == "claim-writer" and doc["adjudication_state"] == "active"
    assert meta["quotes"][0]["verified"] is True and not meta.get("unverified")
    assert db.execute("SELECT src,how FROM edges WHERE rel='quotes'").fetchone()[0] == "claim:" + main["id"] + "¶1"
    assert db.execute("SELECT dst FROM edges WHERE rel='supersedes'").fetchone()[0] == "claim:" + earlier["id"]
    with ClaimsStore(claims_path) as claims:
        claims.db.execute("UPDATE mem_claim_quotes SET quote_text=? WHERE claim_id=?",
                          ("Just bring an invented system live.", main["id"]))
        claims.db.execute("DELETE FROM mem_claim_supersedes")
        next_seq = int(claims.meta()["seq"]) + 1
        claims.db.execute("UPDATE mem_claims SET updated_seq=? WHERE claim_id=?",
                          (next_seq, main["id"]))
        claims.db.execute("UPDATE mem_claims_meta SET seq=?", (next_seq,))
    l45.ingest_claims(args(db), cfg)
    meta = json.loads(db.execute("SELECT meta_json FROM docs WHERE key=?",
                                 ("claim:" + main["id"],)).fetchone()[0])
    assert meta["unverified"] and not meta["quotes"][0]["verified"]
    assert db.execute("SELECT count(*) FROM edges WHERE rel='quotes'").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM edges WHERE rel='supersedes'").fetchone()[0] == 0
    db.close()


def test_empty_claim_source_succeeds_without_documents(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    repo = fixture_repo(tmp_path)
    cfg = config(repo, claims_db_path=str(tmp_path / "no-claims.sqlite3"))
    assert l45.ingest_claims(args(db), cfg)["mode"] == "absent"
    assert db.execute("SELECT count(*) FROM docs").fetchone()[0] == 0
    assert store.get_watermark(db, "l4_claims") is None
    db.close()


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


def test_p8_l3_nexus_excludes_artifacts_markdown_while_keeping_html_reports(tmp_path):
    """P8 ([ap:T97NBK] §4): l3_nexus._record_path and ingest exclude /artifacts/*.md while keeping HTML & normal MD."""
    for excluded in (
        "programs/2026/12/18--P--s/artifacts/notes.md",
        "programs/2026/12/18--P--s/artifacts/RPT001/extra.md",
        "docks/D1--d/artifacts/a.md",
    ):
        assert l3._record_path(excluded) is False

    for admitted in (
        "programs/2026/12/18--P--s/PROGRAM.md",
        "programs/2026/12/18--P--s/artifacts/RPT001/index.html",
        "reports/programs/P--s/202612/RPT002/index.html",
        "reports/standalone/202612/RPT003/index.html",
    ):
        assert l3._record_path(admitted) is True

    db = store.open_index(tmp_path / "index.sqlite3")
    repo = fixture_repo(tmp_path)
    commit(repo, {
        "programs/2026/12/18--P--s/PROGRAM.md": header() + "# [ap:ROOTAP] PROGRAM · Demo\n\nReal program body.",
        "programs/2026/12/18--P--s/artifacts/notes.md": "# Attachment note\n\nMust not be indexed.",
        "programs/2026/12/18--P--s/artifacts/RPT001/extra.md": "# Report sidecar md\n\nMust not be indexed.",
        "reports/programs/P--s/202612/RPT002/index.html": "<html><title>Prog Rpt</title><h1>Program report</h1><p>Body.</p></html>",
        "reports/standalone/202612/RPT003/index.html": "<html><title>Std Rpt</title><h1>Standalone report</h1><p>Body.</p></html>",
    })
    l3.ingest(args(db), config(repo), wf=FakeWF([]), room=FakeRoom())
    paths = {row[0] for row in db.execute("SELECT path FROM docs WHERE level=3").fetchall()}
    assert "programs/2026/12/18--P--s/PROGRAM.md" in paths
    assert "reports/programs/P--s/202612/RPT002/index.html" in paths
    assert "reports/standalone/202612/RPT003/index.html" in paths
    assert "programs/2026/12/18--P--s/artifacts/notes.md" not in paths
    assert "programs/2026/12/18--P--s/artifacts/RPT001/extra.md" not in paths
    db.close()

