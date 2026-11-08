"""Targeted tests for oc_upgrade_watch.py: version parsing, release choice, the Manager message."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_upgrade_watch as w  # noqa: E402


def test_version_key_reads_every_form():
    assert w.version_key("opencode v2.0.24") == (2, 0, 24)
    assert w.version_key("2.1.300 (Claude Code)") == (2, 1, 300)
    assert w.version_key("v2.2.6") == (2, 2, 6)
    assert w.version_key("") is None and w.version_key(None) is None


def test_newest_downloadable_skips_deleted_drafts_and_prereleases():
    asset = [{"name": w.ASSET}]
    releases = [
        {"tag_name": "v2.2.6", "assets": asset},
        {"tag_name": "v2.2.10", "assets": asset},           # numeric, not lexical
        {"tag_name": "v2.3.0", "assets": asset, "prerelease": True},
        {"tag_name": "v2.4.0", "assets": asset, "draft": True},
        {"tag_name": "v2.5.0", "assets": []},              # assets deleted upstream
        {"tag_name": "nightly", "assets": asset},
    ]
    assert w.newest_downloadable(releases) == "v2.2.10"
    assert w.newest_downloadable([]) is None


def test_behind_is_numeric_and_tolerates_unknowns():
    assert w.behind("2.0.24", "2.2.6")
    assert w.behind("2.1.300", "2.1.319")
    assert not w.behind("2.2.6", "2.2.6")
    assert not w.behind(None, "2.2.6") and not w.behind("2.2.6", None)


def test_message_names_what_is_behind_and_the_docs_page():
    found = {"opencode_installed": "2.0.24", "opencode_newest": "2.2.6",
             "opencode_check": {"verdict": "9 contract check(s) fail", "output": "/x/check-v2.2.6.txt"},
             "claude_installed": "2.1.300", "claude_newest": "2.1.319", "report": "/x/report.txt"}
    text = w.message(found)
    assert text.startswith("UPGRADE WATCH: automated weekly check, not a new instruction from Dan.")
    assert "installed 2.0.24, newest downloadable 2.2.6" in text and "9 contract check(s) fail" in text
    assert "Claude Code: installed 2.1.300, newest 2.1.319." in text
    assert "[ap:H4D5FQ]" in text and "Could not read" not in text


def test_message_reports_unreadable_versions():
    found = {"opencode_installed": "2.2.6", "opencode_newest": None,
             "claude_installed": "2.1.319", "claude_newest": "2.1.319", "report": "/x/r.txt"}
    text = w.message(found)
    assert "Could not read the newest OpenCode release" in text and "OpenCode: installed" not in text
