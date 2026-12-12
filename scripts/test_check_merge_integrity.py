#!/usr/bin/env python3
"""Real-git regression tests for ``scripts/check_merge_integrity.py`` (design [ap:CVFVMI] §4).

Every fixture is a self-contained repository built with real ``git init`` / ``commit`` /
``merge`` under ``tmp_path``, reproducing the four recorded merge incidents plus the two AST
residue bugs by their exact signal, so the suite never depends on the state of the live
repository or on a parallel leg's fixes:

* ``3ea874b78`` helpers added on one side and dropped by the merge (1A + 2), and waivers;
* ``b4b364c04`` whole-file one-sided conflict resolution and an uncontested function revert (1B);
* ``e0112aa20`` a merge resurrecting ``limit=100`` over ``limit=_DRAIN_PAGE`` (1C);
* ``08a0fe188`` and ``e83aa7ac7`` non-merge tuning-literal and hunk inversion (3);
* a deleted CLI verb and retirements declared in the real ``scripts/test_engine_guards.py`` (2);
* ``_valid_conductor_n`` duplicate defs and ``closes.py:216`` dead ``return out``, with
  ``@property``/``@x.setter`` and ``@typing.overload`` proven clean (4).

Run: bash scripts/run_tests.sh scripts/test_check_merge_integrity.py
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
SCRIPT = HERE / "check_merge_integrity.py"
REAL_GUARDS = HERE / "test_engine_guards.py"
sys.path.insert(0, str(HERE))
import check_merge_integrity  # noqa: E402

BASE_ROOM = """\
def _legacy_helper():
    return 1


def _stale_helper():
    return "stale"


def room_main():
    return _legacy_helper()
"""


def git(repo, *args, check=True):
    proc = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True,
        encoding="utf-8", errors="replace")
    if check and proc.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} failed:\n{proc.stderr}\n{proc.stdout}")
    return proc


def write(repo, path, text):
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def commit(repo, message):
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD").stdout.strip()


def merge(repo, other, resolution):
    """A real merge commit; the resolution files are written before the merge is committed."""
    git(repo, "merge", "--no-commit", "--no-ff", other, check=False)
    assert (repo / ".git" / "MERGE_HEAD").is_file(), "merge never started"
    for path, text in resolution.items():
        write(repo, path, text)
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", f"merge {other}")
    return git(repo, "rev-parse", "HEAD").stdout.strip()


def run_gate(repo, *args, base="main", head="HEAD"):
    command = [sys.executable, str(SCRIPT), "--repo", str(repo), "--base", base, "--head", head]
    command.extend(args)
    return subprocess.run(command, capture_output=True, text=True, encoding="utf-8",
                          errors="replace")


def payload(result):
    assert result.stdout.strip(), result.stderr
    return json.loads(result.stdout)


def found(result):
    return {(finding["check"], finding["code"], finding["symbol"])
            for finding in payload(result)["findings"]}


def codes(result):
    return {(finding["check"], finding["code"]) for finding in payload(result)["findings"]}


def tokens(result):
    return {finding["allow_token"] for finding in payload(result)["findings"]}


def assert_gate(result, exit_code=1):
    assert result.returncode == exit_code, (result.stdout, result.stderr)


@pytest.fixture
def new_repo(tmp_path):
    def make(name="repo"):
        root = tmp_path / name
        root.mkdir()
        git(root, "init", "-q", "-b", "main")
        git(root, "config", "user.email", "gate@example.test")
        git(root, "config", "user.name", "Gate Test")
        git(root, "config", "commit.gpgsign", "false")
        return root
    return make


def test_check_1a_and_2_catches_3ea874b78_dropped_helpers_and_honors_waivers(new_repo):
    repo = new_repo()
    write(repo, "scripts/oc_room.py", BASE_ROOM)
    commit(repo, "base")
    git(repo, "checkout", "-q", "-b", "p1")
    write(repo, "scripts/oc_room.py", BASE_ROOM + '''

def _mark_cli():
    return "marked"


def _policy_set():
    return "policy"
''')
    commit(repo, "add the room cli helpers")
    git(repo, "checkout", "-q", "main")
    git(repo, "checkout", "-q", "-b", "p2")
    write(repo, "scripts/oc_room.py",
          BASE_ROOM.replace("return _legacy_helper()", "return _legacy_helper() + 1"))
    commit(repo, "tune room_main")
    git(repo, "checkout", "-q", "p1")
    merge(repo, "p2", {"scripts/oc_room.py": """\
def _legacy_helper():
    return 1


def room_main():
    return _legacy_helper() + 1

# resolved during the merge from a stale copy
"""})

    result = run_gate(repo, "--json")
    assert_gate(result, 1)
    assert ("1A", "dropped_added_symbol", "_mark_cli") in found(result)
    assert ("1A", "dropped_added_symbol", "_policy_set") in found(result)
    assert ("2", "deleted_symbol", "_stale_helper") in found(result)
    assert tokens(result) == {
        "scripts/oc_room.py:_mark_cli",
        "scripts/oc_room.py:_policy_set",
        "scripts/oc_room.py:_stale_helper",
    }

    allowed = run_gate(
        repo, "--json",
        "--allow", "scripts/oc_room.py:_mark_cli",
        "--allow", "scripts/oc_room.py:_policy_set",
        "--allow", "scripts/oc_room.py:_stale_helper")
    assert_gate(allowed, 0)
    assert payload(allowed)["ok"] is True

    allow_file = repo.parent / "waivers.toml"
    allow_file.write_text("""\
[[allow]]
path = "scripts/oc_room.py"
symbol_or_commit = "_mark_cli"
why = "removed by the merge by mistake"

[[allow]]
path = "scripts/oc_room.py"
symbol_or_commit = "_policy_set"
why = "removed by the merge by mistake"

[[allow]]
path = "scripts/oc_room.py"
symbol_or_commit = "_stale_helper"
why = "stale helper retired with the room rework"
""", encoding="utf-8")
    waived = run_gate(repo, "--json", "--allow-file", str(allow_file))
    assert_gate(waived, 0)
    data = payload(waived)
    assert data["counts"]["unwaived"] == 0
    assert {finding["waived_by"] for finding in data["waived"]} == {"--allow-file"}


def test_check_1b_catches_b4b364c04_whole_file_side_drop_and_evil_merge(new_repo):
    whole_file = new_repo("whole-file")
    base_agy = """\
CONFIG = {
    "prompt_drift": 1,
    "stable": 0,
}


def summary():
    return "ok"
"""
    write(whole_file, "scripts/oc_agy.py", base_agy)
    commit(whole_file, "base")
    git(whole_file, "checkout", "-q", "-b", "p1")
    write(whole_file, "scripts/oc_agy.py", base_agy.replace('"prompt_drift": 1', '"prompt_drift": 2'))
    commit(whole_file, "prompt drift")
    git(whole_file, "checkout", "-q", "main")
    git(whole_file, "checkout", "-q", "-b", "p2")
    write(whole_file, "scripts/oc_agy.py", base_agy.replace('"stable": 0', '"stable": 5'))
    commit(whole_file, "tune stable")
    git(whole_file, "checkout", "-q", "p1")
    merge(whole_file, "p2", {"scripts/oc_agy.py": base_agy.replace('"stable": 0', '"stable": 5')})

    result = run_gate(whole_file, "--json")
    assert_gate(result, 1)
    assert ("1B", "onesided_conflict_resolution", None) in found(result)

    evil = new_repo("evil-merge")
    base_room = """\
def _helper():
    return 1


def room_main():
    return _helper()
"""
    write(evil, "scripts/oc_room.py", base_room)
    commit(evil, "base")
    git(evil, "checkout", "-q", "-b", "p1")
    write(evil, "scripts/oc_room.py", base_room.replace("return 1", "return 2"))
    commit(evil, "change the helper body")
    git(evil, "checkout", "-q", "main")
    git(evil, "checkout", "-q", "-b", "p2")
    write(evil, "scripts/oc_room.py", base_room.replace("return _helper()", "return _helper() + 1"))
    commit(evil, "tune room_main")
    git(evil, "checkout", "-q", "p1")
    merge(evil, "p2", {"scripts/oc_room.py":
                       base_room.replace("return _helper()", "return _helper() + 1")})

    evil_result = run_gate(evil, "--json")
    assert_gate(evil_result, 1)
    assert ("1B", "evil_merge_side_drop", "_helper") in found(evil_result)


def test_check_1c_catches_e0112aa20_reverted_drain_page_hunk(new_repo):
    repo = new_repo()
    base = """\
def drain(room):
    page = 1
    return room.programs(limit=100, offset=page)
"""
    write(repo, "transcription-pane/pane_program_cards.py", base)
    commit(repo, "base")
    git(repo, "checkout", "-q", "-b", "p1")
    write(repo, "transcription-pane/pane_program_cards.py",
          base.replace("limit=100", "limit=_DRAIN_PAGE"))
    commit(repo, "drain the page constant")
    git(repo, "checkout", "-q", "main")
    git(repo, "checkout", "-q", "-b", "p2")
    write(repo, "transcription-pane/pane_program_cards.py", base.replace("page = 1", "page = 2"))
    commit(repo, "start the page later")
    git(repo, "checkout", "-q", "p1")
    merge(repo, "p2", {"transcription-pane/pane_program_cards.py":
                       base.replace("page = 1", "page = 2") + "\n# merge resolution\n"})

    result = run_gate(repo, "--json")
    assert_gate(result, 1)
    assert ("1C", "reverted_merge_hunk", None) in found(result)


def test_check_3_catches_08a0fe188_tuning_literal_revert_and_e83aa7ac7_hunk_inversion(new_repo):
    tuning = new_repo("tuning")
    write(tuning, "scripts/tuning.py", 'def page():\n    page_size = 20\n    return page_size\n')
    commit(tuning, "start at twenty")
    write(tuning, "scripts/tuning.py",
          'def page():\n    page_size = pane_room.DRAIN_PAGE\n    return page_size\n')
    commit(tuning, "use the drain page constant")
    git(tuning, "checkout", "-q", "-b", "p1")
    write(tuning, "scripts/tuning.py", 'def page():\n    page_size = 20\n    return page_size\n')
    commit(tuning, "flip it back to twenty")

    tuning_result = run_gate(tuning, "--json")
    assert_gate(tuning_result, 1)
    assert ("3", "tuning_literal_revert", "page_size") in found(tuning_result)
    assert ("3", "non_merge_hunk_inversion", None) in found(tuning_result)

    inversion = new_repo("inversion")
    escaped = """\
def _ascii_context(chunk):
    text = chunk.decode("ascii", "backslashreplace")
    text = text.replace("\\\\x00", "")
    text = text.replace("\\\\x01", "")
    return text
"""
    write(inversion, "scripts/oc_native.py",
          'def _ascii_context(chunk):\n    return chunk.decode("ascii", "backslashreplace")\n')
    commit(inversion, "decode ascii")
    write(inversion, "scripts/oc_native.py", escaped)
    commit(inversion, "escape control bytes")
    git(inversion, "checkout", "-q", "-b", "p1")
    write(inversion, "scripts/oc_native.py",
          'def _ascii_context(chunk):\n    return chunk.decode("ascii", "backslashreplace")\n')
    commit(inversion, "restore the plain decode")

    inversion_result = run_gate(inversion, "--json")
    assert_gate(inversion_result, 1)
    assert ("3", "non_merge_hunk_inversion", None) in found(inversion_result)


def test_check_2_catches_deleted_cli_verb_and_retired_from_guards_waives_declared_retirements(new_repo):
    repo = new_repo()
    write(repo, "scripts/oc_tool.py", """\
import argparse


def _keep():
    return 1


def main():
    parser = argparse.ArgumentParser()
    subs = parser.add_subparsers()
    subs.add_parser("foo")
    subs.add_parser("bar")
""")
    write(repo, "scripts/oc_ask.py", 'def busy_refusal():\n    return "refused"\n')
    write(repo, "scripts/engine/seats/cache.py", "class _EnginePauseCache:\n    pass\n")
    commit(repo, "base")
    git(repo, "checkout", "-q", "-b", "p1")
    write(repo, "scripts/oc_tool.py", """\
import argparse


def _keep():
    return 1


def main():
    parser = argparse.ArgumentParser()
    subs = parser.add_subparsers()
    subs.add_parser("bar")
""")
    write(repo, "scripts/oc_ask.py", "# the busy refusal retired with W2-B\n")
    write(repo, "scripts/engine/seats/cache.py", "class _Other:\n    pass\n")
    commit(repo, "retire the busy refusal and the pause cache, drop the foo verb")

    bare = run_gate(repo, "--json")
    assert_gate(bare, 1)
    assert ("2", "deleted_cli_verb", "cli:foo") in found(bare)
    assert ("2", "deleted_symbol", "busy_refusal") in found(bare)
    assert ("2", "deleted_symbol", "_EnginePauseCache") in found(bare)
    assert all("waived_by" not in finding for finding in payload(bare)["findings"])

    retired = run_gate(repo, "--json", "--retired-from-guards", str(REAL_GUARDS))
    assert_gate(retired, 1)
    data = payload(retired)
    assert [finding["symbol"] for finding in data["findings"]] == ["cli:foo"]
    waived = {(finding["symbol"], finding["waived_by"]) for finding in data["waived"]}
    assert ("busy_refusal", "guards") in waived
    assert ("_EnginePauseCache", "guards") in waived

    "The declared retirements alone are clean (exit 0) once the undeclared verb is waived too."
    clean = run_gate(repo, "--json", "--retired-from-guards", str(REAL_GUARDS),
                     "--allow", "scripts/oc_tool.py:cli:foo")
    assert_gate(clean, 0)
    assert payload(clean)["counts"]["unwaived"] == 0


def test_check_4_catches_duplicate_def_and_dead_return_and_whitelists_property_overload(new_repo):
    repo = new_repo()
    write(repo, "scripts/base.py", "def base_fn():\n    return 1\n")
    commit(repo, "base")
    git(repo, "checkout", "-q", "-b", "p1")
    write(repo, "scripts/oc_dup.py", """\
def _valid_conductor_n(rows):
    return 1


def _valid_conductor_n(rows):
    return 2


class Room:
    def _fill(self):
        return 1

    def _fill(self):
        return 2


class Config:
    @property
    def value(self):
        return self._value

    @value.setter
    def value(self, new):
        self._value = new

    @value.deleter
    def value(self):
        del self._value


@typing.overload
def parse(text: str) -> int: ...


@typing.overload
def parse(text: bytes) -> int: ...


def parse(text):
    return int(text)


def close(rows):
    out = {}
    for row in rows:
        out[row] = True
    return {"rows": out}
    return out
""")
    commit(repo, "carry the duplicates and the dead return")

    result = run_gate(repo, "--json")
    assert_gate(result, 1)
    assert ("4", "duplicate_definition", "_valid_conductor_n") in found(result)
    assert ("4", "duplicate_definition", "Room._fill") in found(result)
    assert ("4", "dead_post_return_raise", "L48") in found(result)
    symbols = {finding["symbol"] for finding in payload(result)["findings"]}
    assert "Config.value" not in symbols
    assert "parse" not in symbols
    dead = [finding for finding in payload(result)["findings"]
            if finding["code"] == "dead_post_return_raise"]
    assert len(dead) == 1 and dead[0]["line"] == 48


def test_zero_false_positives_on_clean_repo_files_and_fast_self_check():
    clean_files = [
        "scripts/oc_room.py",
        "scripts/engine/room.py",
        "scripts/engine/store.py",
        "scripts/engine/meta/__init__.py",
        "scripts/engine/meta/rules.py",
        "scripts/engine/seats/mirror.py",
        "scripts/oc_seat.py",
        "scripts/oc_claude.py",
        "scripts/oc_agy.py",
        "scripts/check_merge_integrity.py",
    ]
    for relative in clean_files:
        source = (REPO / relative).read_text(encoding="utf-8")
        assert check_merge_integrity.check_python_ast(relative, source) == [], relative

    result = run_gate(REPO, "--retired-from-guards", "--json", base="HEAD", head="HEAD")
    assert result.returncode == 0, (result.stdout, result.stderr)
    data = payload(result)
    assert data["ok"] is True
    assert data["counts"]["unwaived"] == 0
    assert data["checked_commits"] == 0
    assert data["elapsed_s"] < 3.0


def test_cli_exit_codes_json_schema_and_error_handling(new_repo, tmp_path):
    clean = new_repo("clean")
    write(clean, "scripts/clean.py", "def base_fn():\n    return 1\n")
    commit(clean, "base")
    git(clean, "checkout", "-q", "-b", "p1")
    write(clean, "scripts/clean.py", "def base_fn():\n    return 1\n\n\ndef added_fn():\n    return 2\n")
    commit(clean, "add a function")
    passed = run_gate(clean)
    assert passed.returncode == 0, passed.stderr
    assert passed.stdout.startswith("merge-integrity: PASS (0 unwaived findings, 0 waived, ")

    failing = new_repo("failing")
    write(failing, "scripts/gone.py", "def _gone():\n    return 1\n\n\ndef _kept():\n    return 2\n")
    commit(failing, "base")
    git(failing, "checkout", "-q", "-b", "p1")
    write(failing, "scripts/gone.py", "def _kept():\n    return 2\n")
    commit(failing, "drop the helper")
    failed = run_gate(failing)
    assert failed.returncode == 1
    assert "merge-integrity: FAIL (1 unwaived findings, 0 waived)" in failed.stdout
    assert "deleted_symbol" in failed.stdout
    assert "scripts/gone.py:_gone" in failed.stdout

    failed_json = run_gate(failing, "--json")
    assert failed_json.returncode == 1
    data = payload(failed_json)
    assert {"ok", "base", "head", "merge_base", "checked_commits", "checked_merges",
            "findings", "waived", "counts", "elapsed_s"} <= set(data)
    assert data["ok"] is False and data["counts"]["unwaived"] == 1
    assert data["counts"]["by_check"]["2"] == {"unwaived": 1, "waived": 0}
    record = data["findings"][0]
    assert {"check", "code", "path", "line", "commit", "symbol", "detail", "allow_token"} <= set(record)
    assert record["check"] == "2" and record["symbol"] == "_gone" and record["commit"] is None

    bad_ref = run_gate(failing, "--base", "no-such-ref")
    assert bad_ref.returncode == 2
    assert "merge-integrity: error:" in bad_ref.stderr

    bad_toml = tmp_path / "bad.toml"
    bad_toml.write_text("[[allow]\npath =\n", encoding="utf-8")
    assert run_gate(failing, "--allow-file", str(bad_toml)).returncode == 2

    missing_key = tmp_path / "missing-key.toml"
    missing_key.write_text('[[allow]]\npath = "scripts/gone.py"\nwhy = "because"\n', encoding="utf-8")
    assert run_gate(failing, "--allow-file", str(missing_key)).returncode == 2

    assert run_gate(failing, "--retired-from-guards",
                    str(tmp_path / "absent-guards.py")).returncode == 2

    not_a_repo = tmp_path / "plain"
    not_a_repo.mkdir()
    outside = run_gate(not_a_repo)
    assert outside.returncode == 2
    assert "not a git repository" in outside.stderr
