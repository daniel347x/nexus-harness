"""Source-data checks for memory writers and retained request teaching."""
import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_retained_writer_summary_does_not_teach_a_removed_desk_resend():
    tree = ast.parse((ROOT / "scripts/memory/gitwriter.py").read_text(encoding="utf-8"))
    summary = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "list_requests")
    strings = [node.value for node in ast.walk(summary) if isinstance(node, ast.Constant) and isinstance(node.value, str)]
    assert not any("desk resolve-delivery" in text for text in strings)
    assert "Request is uncertain; no resolution is recorded." in strings
    assert "active and failed writer requests" in ast.get_docstring(summary)


def test_memory_guide_separates_claim_renders_from_current_desk_authority():
    guide = (ROOT / "docs/memory.md").read_text(encoding="utf-8")
    text = " ".join(guide.split())
    assert "does not write current Desk rulings or modes" in text
    assert "Claims topic files and `horizon.md` are one-way renders of `claims.sqlite3`" in text
    assert "Existing Git ruling and `desk-modes.yaml` files remain historical records" in text
    assert "one-way ruling exports" not in guide


def test_nexus_data_guide_names_claim_authority_and_retained_git_history():
    guide = (ROOT / "docs/nexus-data.md").read_text(encoding="utf-8")
    text = " ".join(guide.split())
    assert "`MemoryWriter` does not export current Desk rulings or modes" in text
    assert "`claims.sqlite3` is authoritative" in text
    assert "`memory/rulings/` and `desk-modes.yaml` remain historical records" in text
    assert "exported Desk rulings are one-way copies" not in guide
