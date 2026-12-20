"""Source-data checks for backup lock teaching; no backup operation is imported."""

import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_backup_lock_doc_names_the_actual_catch_up_invocation():
    tree = ast.parse((ROOT / "scripts/backup/vault.py").read_text(encoding="utf-8"))
    function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "run_lock")
    doc = ast.get_docstring(function)
    assert "run --tier 1h --library-catch-up" in doc
    assert "library --catch-up" not in doc
    assert "no internal wait deadline" in doc
    assert "whole service" in doc
    assert "manual CLI" in doc


def test_backup_guide_separates_tier_lock_and_library_catch_up():
    guide = (ROOT / "docs/backup.md").read_text(encoding="utf-8")
    assert "oc.sh backup run --tier 1h --library-catch-up" in guide
    assert "releases the tier lock" in guide
    assert "non-blocking Library lock attempt" in guide
    assert "no internal wait deadline" in guide
    assert "whole service" in guide
    assert "manual CLI" in guide


def test_library_unit_comments_describe_the_existing_whole_service_deadline():
    text = (ROOT / "scripts/systemd/wsl-backup-library.service").read_text(encoding="utf-8")
    assert "no separate lock-wait deadline" in text
    assert "library_lock_wait_seconds" not in text
    assert "whole service" in text
    assert "TimeoutStartSec=10800" in text


def test_verify_unit_comments_describe_the_existing_whole_service_deadline():
    text = (ROOT / "scripts/systemd/wsl-backup-weekly.service").read_text(encoding="utf-8")
    assert "no separate lock-wait deadline" in text
    assert "verify_lock_wait_seconds" not in text
    assert "whole service" in text
    assert "TimeoutStartSec=7200" in text


def test_backup_box_guide_names_recorded_onsets_and_immediate_read_errors():
    text = (ROOT / "transcription-pane/README.md").read_text(encoding="utf-8")
    section = text.split("**💾 The backup box.**", 1)[1].split("**🧬", 1)[0]
    assert "owner-recorded onset" in section
    assert "status-read error immediately" in section
    assert "History's failed/stale capture" in section
    assert "without a break" not in section
    assert "no renewal was recorded" in section
    assert "oc.sh backup ack DOMAIN" in section


def test_backup_box_guide_names_synchronous_uncached_owner_reads():
    text = (ROOT / "transcription-pane/README.md").read_text(encoding="utf-8")
    section = text.split("**💾 The backup box.**", 1)[1].split("**🧬", 1)[0]
    assert "no cache, reuse or child cutoff" in section
    assert "synchronously" in section
    assert "while the page is visible" in section
    assert "visibility change" in section
    assert "reused 45 s" not in section
