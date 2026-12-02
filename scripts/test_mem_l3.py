from datetime import datetime, timezone
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from memory import l3_nexus as l3, labels, store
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


def fixture_repo(tmp_path):
    repo = Repo(tmp_path / "nexus")
    repo.init()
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
    assert reader.read_paths == [book] and second["files"] == 1 and second["deleted"] == 2
    assert db.execute("SELECT count(*) FROM docs WHERE path=?", (book,)).fetchone()[0] == 1
    reader = l3.GitRead(repo.path)
    third = l3.ingest(args(db), config(repo), wf=FakeWF([]), repo=reader)
    assert third["files"] == 0 and reader.read_paths == [] and third["documents"] == 0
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
    assert all(verb == "scry" for _, verb, _ in wf.calls[calls:])
    db.close()
