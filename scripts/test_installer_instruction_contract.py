"""Read installer teaching as source data without importing or running it."""

import ast
from pathlib import Path


def test_installer_description_names_shared_location_and_quick_carrier_retirement():
    path = Path(__file__).resolve().parent / "opencode_server.py"
    doc = " ".join(ast.get_docstring(ast.parse(path.read_text(encoding="utf-8"))).split())
    assert "retires /var/lib/opencode-companion/quick-worker/AGENTS.md with missing_ok=True" in doc
    assert "leaving the existing legacy quick-worker file untouched" in doc
    assert "The shared worker Location is created by explicit setup, not by an installer or launch fallback" in doc
    assert "Fresh role doctrine is delivered as a native launch-doctrine entry" in doc
    assert "Phase A also keeps legacy" not in doc
    assert "synced until Phase B" not in doc


def test_installer_description_separates_written_doctrine_from_native_loading():
    path = Path(__file__).resolve().parent / "opencode_server.py"
    doc = " ".join(ast.get_docstring(ast.parse(path.read_text(encoding="utf-8"))).split())
    assert "Installation does not attest effective native instruction loading" in doc
    assert "Location" in doc
    assert "admitted instruction state" in doc
    assert "Manager-Session-149" in doc and "[ap:1UAPGC]" in doc
    assert "and never for a session outside home" not in doc


def test_composer_description_names_declared_native_context_overlays():
    path = Path(__file__).resolve().parent / "prompt_composer.py"
    doc = " ".join(ast.get_docstring(ast.parse(path.read_text(encoding="utf-8"))).split())
    assert "native context prose comes from declared overlay documents" in doc
    assert "config/prompt_slots.toml" in doc
    assert "literal string assignments" in doc
    assert "claude_headless/context.py" not in doc
