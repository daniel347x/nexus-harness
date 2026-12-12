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


CURRENT = {"opencode_installed": "2.2.6", "opencode_newest": "2.2.6", "claude_installed": "2.1.319",
           "claude_newest": "2.1.319", "report": "/x/r.txt"}


def test_pocock_look_is_silent_when_nothing_we_use_changed():
    assert not w.needs_attention(dict(CURRENT))
    assert not w.needs_attention(dict(CURRENT, pocock={"status": "current", "notices": []}))
    assert w.pocock_lines({"status": "current", "notices": []}) == []


def test_pocock_look_tells_the_manager_what_to_do_on_each_outcome():
    look = {"status": "adoptable", "pinned": "a" * 40, "newest": "b" * 40, "changed": ["PR.md"], "problems": [],
            "notices": []}
    found = dict(CURRENT, pocock=look)
    assert w.needs_attention(found)
    text = w.message(found)
    assert "he changed PR.md since aaaaaaa (now bbbbbbb)" in text and "oc.sh pocock --adopt" in text
    miss = dict(look, status="miss", problems=["PR.md: passage 'glossary' must match exactly once, found 0"])
    text = w.message(dict(CURRENT, pocock=miss))
    assert "no longer fits" in text and "Not adopted" in text and "passage 'glossary'" in text
    reworded = {"status": "current", "pinned": "a" * 40, "newest": "a" * 40, "changed": [], "problems": [],
                "notices": [{"kind": "reworded", "source": "skills/productivity/teach/SKILL.md",
                             "sentence": "Think Tufte.", "closest": "Think Tufte, always."}]}
    found = dict(CURRENT, pocock=reworded)
    assert w.needs_attention(found)
    assert "ours «Think Tufte.»; his closest line now: «Think Tufte, always.»" in w.message(found)
    assert "nothing waits on it" in w.message(found)


def test_contract_check_reads_receipt_and_never_falls_back_to_prose(tmp_path, monkeypatch):
    import oc_receipt
    seen = []

    def stub_run(code, stdout, stderr="", *, receipt=None):
        def _fake(cmd, timeout):
            seen.append(list(cmd))
            if receipt is not None:
                oc_receipt.write_receipt_file(cmd[cmd.index("--receipt-file") + 1], receipt)
            return code, stdout, stderr
        monkeypatch.setattr(w, "_run_split", _fake)

    stub_run(0, "all green\n", receipt=oc_receipt.build_receipt("ok", checks_failed=0))
    r = w.contract_check("v2.3.0", tmp_path)
    assert r["verdict"] == "passes" and "--json" in seen[-1] and "--receipt-file" in seen[-1]
    assert (tmp_path / "check-v2.3.0.txt").read_text(encoding="utf-8") == "all green\n"
    assert "receipt" not in (tmp_path / "check-v2.3.0.txt").read_text(encoding="utf-8")

    stub_run(1, "4 check(s) failed\n", receipt=oc_receipt.build_receipt("failed", checks_failed=4))
    assert w.contract_check("v2.3.1", tmp_path)["verdict"] == "4 contract check(s) fail"

    # Prose without a Contract C file receipt never falls back to regexing "9 check(s) failed".
    stub_run(1, "9 check(s) failed\n")
    assert w.contract_check("v2.3.2", tmp_path)["verdict"] == "exit 1"
    stub_run(0, "all checks pass\n")
    assert w.contract_check("v2.3.3", tmp_path)["verdict"] == "exit 0"


# ---------------------------------------------------------------- Antigravity in gather() (V3)

def test_gather_records_antigravity_hash_and_verdict_without_changing_the_message(tmp_path, monkeypatch):
    home = tmp_path / "home"
    binary = home / ".local/bin/agy"
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"#!/bin/sh\nANTIGRAVITY_AGENT=1\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    import oc_native
    monkeypatch.setitem(oc_native.BINARY_PATHS, "antigravity", binary)
    sha = __import__("hashlib").sha256(binary.read_bytes()).hexdigest()
    state = oc_native._state_root()
    state.mkdir(parents=True, exist_ok=True)
    (state / f"check-antigravity-{sha[:12]}.json").write_text(
        __import__("json").dumps({"schema": 1, "runtime": "antigravity", "state": "items",
                                  "binary": {"path": str(binary), "sha256": sha}}))

    answers = {
        ("opencode", "--version"): (0, "2.4.5\n"),
        ("gh", "api"): (0, "[]"),
        ("claude", "--version"): (0, "2.1.337 (Claude Code)\n"),
        ("npm", "view"): (0, "2.1.337\n"),
    }

    def fake_run(cmd, timeout):
        for key, answer in answers.items():
            if tuple(cmd[:len(key)]) == key:
                return answer
        return (1, "")

    monkeypatch.setattr(w, "run", fake_run)
    found = dict(w.gather(), report="/x/report.txt")
    assert found["antigravity_installed"] == sha[:12]
    assert found["antigravity_verdict"] == "items"
    plain = {k: v for k, v in found.items() if not k.startswith("antigravity_")}
    assert w.message(found) == w.message(plain)
    assert w.needs_attention(found) == w.needs_attention(plain)


def test_gather_records_no_antigravity_when_its_binary_is_absent(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    import oc_native
    monkeypatch.setattr(oc_native, "BINARY_PATHS", {})

    def fake_run(cmd, timeout):
        return (1, "")

    monkeypatch.setattr(w, "run", fake_run)
    found = w.gather()
    assert found["antigravity_installed"] is None and found["antigravity_verdict"] is None
