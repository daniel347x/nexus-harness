"""Labels and L3 records carry structural kinds only: no stored kind, no title or tag inference."""
import json

import pytest

from memory import l3_nexus as l3, labels, store


def test_labels_no_longer_exposes_a_stored_record_kind_reader():
    for name in ("kind_of_title", "_stored_kind", "_KIND_STORE", "_KIND_STORE_TRIED"):
        assert not hasattr(labels, name), f"labels still exposes the retired {name}"


@pytest.mark.parametrize(("title", "tags", "path"), [
    ("⚖️ DECISION · work", [], ""),
    ("⚖️ [ap:ABC] RESULT · work", ["#prog-result"], "CARD.md"),
    ("⚖️ CONSOLIDATION · FINAL", ["prog-verdict--expand"], "PROGRAM.md"),
    ("📇 Card", [], ""),
    ("PROGRAM · example", ["#prog-root"], "README.md"),
])
def test_label_and_hit_json_use_only_the_carried_kind(title, tags, path):
    hit = {"level": 3, "title": title, "tags": tags, "path": path, "ref": "wf:fixture¶0"}
    # A title, a tag and a filename never infer a kind: only the hit's own kind does.
    assert labels.label(hit) == "L3·not known"
    assert labels.hit_json(hit)["kind"] == "not known"
    assert "record_kind" not in labels.hit_json(hit)
    assert "L3·not known" in labels.hit_header(hit, now_ms=1796200000000)
    typed = {**hit, "kind": "spec"}
    assert labels.label(typed) == "L3·spec"
    assert labels.hit_json(typed)["kind"] == "spec"


def test_kind_less_hits_fall_back_to_not_known_at_every_level():
    assert labels.label({"level": 3}) == "L3·not known"
    assert labels.hit_json({"level": 3})["kind"] == "not known"
    assert labels.label({"level": 3, "kind": ""}) == "L3·not known"


@pytest.mark.parametrize(("path", "suffix", "expected"), [
    ("programs/2026/12/01--ROOTAP--fixture/CARD.md", "", "card"),
    ("programs/2026/12/01--ROOTAP--fixture/README.md", "", "root"),
    ("programs/2026/12/01--ROOTAP--fixture/PROGRAM.md", "ROOT", "root"),
    ("reports/2026/12/RPT/index.html", "", "html-report"),
    ("reports/2026/12/RPT/notes.htm", "", "html-report"),
    ("programs/2026/12/01--ROOTAP--fixture/artifacts/RPT/index.html", "", "html-report"),
    ("programs/2026/12/01--ROOTAP--fixture/20261201-0100--CHAP01--note.md", "CHAP01", "page"),
    ("programs/2026/12/01--ROOTAP--fixture/PROGRAM.md", "SPEC11", "page"),
    ("programs/2026/12/01--ROOTAP--fixture/PROGRAM.md", "CARD", "page"),
])
def test_structural_filename_kinds_only(path, suffix, expected):
    assert l3._structural_kind(path, suffix) == expected
    assert expected in labels.KINDS[3]


def item(title, text="Structural record prose.", suffix=None, tags=(), **frontmatter):
    return {"suffix": suffix, "title": title, "raw_title": title, "ap": "ABCD12",
            "tags": list(tags), "text": text, "depth": 1, "parent": None,
            "frontmatter": frontmatter}


@pytest.mark.parametrize(("path", "suffix", "expected"), [
    ("programs/example/CARD.md", "", "card"),
    ("programs/example/README.md", "", "root"),
    ("programs/example/20261201-0100--SPEC11--spec.md", "SPEC11", "page"),
    ("reports/2026/12/RPT/index.html", "", "html-report"),
])
def test_l3_documents_carry_structural_kinds_and_no_record_kind(tmp_path, path, suffix, expected):
    db = store.open_index(tmp_path / "index.sqlite3")
    doc, chunks, edges = l3.document(db, path, item("A record", suffix=suffix), 1796200000000)
    assert doc["kind"] == expected
    assert doc["level"] == 3 and doc["path"] == path
    meta = doc["meta_json"]
    assert "record_kind" not in meta
    assert "record_kind" not in json.dumps(doc, ensure_ascii=False)
    assert chunks and edges is not None
    db.close()


def test_l3_document_kind_never_follows_the_title_tags_or_export_state(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    doc, _, _ = l3.document(
        db, "programs/example/20261201-0100--CHAP01--note.md",
        item("⚖️ DECISION · [ap:ABCD12] FINAL", tags=["#prog-result", "prog-verdict--expand"],
             suffix="CHAP01", state="frozen"),
        1796200000000, program_title="Example")
    assert doc["kind"] == "page"
    assert doc["meta_json"]["tags"] == ["#prog-result", "prog-verdict--expand"]
    db.close()
