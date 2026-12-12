"""Tests for scripts/native_check.py: the extractors, the byte-bound run, the merge writer and retention.

Every test pins `HOME`/`XDG_STATE_HOME` under `tmp_path`; no test hashes a host binary except the one acceptance
test over the retained 2.1.337/2.1.332 versions, which reads them in place and asserts they are untouched.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))
import native_check as nc  # noqa: E402
import native_surface  # noqa: E402

STARTERS = ("CLAUDE_CODE_STARTER_READS_FOLDER_SETTINGS", "CLAUDE_CODE_STARTER_SAVES_NOTHING")
# Independent contract oracle, not imported from the check under test.
DELIVERY_LITERALS = (
    "The tool's output was truncated due to being too long. You can find the full output in a file at %s",
    "overwriteResult", "injectSteps", "userMessage", "transcript_full.jsonl", "<USER_REQUEST>",
)


class FixtureInventory:
    """A native_surface-shaped inventory: the real file, minus names a test withholds, plus optional extras."""

    def __init__(self, *, omit=(), extra=(), revision="fixture-1"):
        self.omit = set(omit)
        self.extra = set(extra)
        self.revision_value = revision

    def known(self, runtime, surface, name):
        return (native_surface.known(runtime, surface, name) or name in self.extra) \
            and name not in self.omit

    def names(self, runtime, surface, status=None):
        return native_surface.names(runtime, surface, status)

    def entry(self, runtime, surface, name):
        entry = native_surface.entry(runtime, surface, name)
        return None if entry is None or name in self.omit else entry

    def env_runtime(self, name):
        return native_surface.env_runtime(name)

    def service(self, name):
        return native_surface.service(name)

    def revision(self):
        return self.revision_value


def array(names) -> bytes:
    return ("[" + ",".join(f'"{name}"' for name in names) + "]").encode()


def claude_bytes(*names: str, extra: bytes = b"") -> bytes:
    """A fixture artifact: one anchored session list, the namespace control quoted, and any extra bytes."""
    names = names or ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "FIXTURE_UNOWNED_ENV")
    return b"fixture-start " + array(names) + b" fixture-middle \"" + b"\" \"" .join(
        n.encode() for n in names) + b"\" " + extra + b" fixture-end"


def bin_file(path: Path, data: bytes) -> Path:
    path.write_bytes(data)
    return path


def sha12(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


def verdict_at(state_root: Path, runtime: str, path: Path) -> dict:
    return json.loads((state_root / f"check-{runtime}-{sha12(path)}.json").read_text(encoding="utf-8"))


# ───────────────────────────────────── the extractors ─────────────────────────────────────

def test_session_lists_union_finds_only_names_the_inventory_lacks():
    data = (b"x " + array(["CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_KNOWN"])
            + b" y " + array(["CLAUDE_PID", "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_FUTURE_X"]) + b" z")
    inventory = FixtureInventory(extra=("CLAUDE_KNOWN",))
    result = nc.session_lists(data, inventory)
    assert result["state"] == "found"
    assert [item["name"] for item in result["found"]] == ["CLAUDE_FUTURE_X"]
    assert result["found"][0] == {"surface": "env", "name": "CLAUDE_FUTURE_X", "change": "new",
                                  "evidence": "embedded"}
    assert "2 anchored list(s)" in result["coverage"]


def test_session_lists_without_two_anchors_is_unavailable_never_ok():
    one_anchor = b'["CLAUDECODE","CLAUDE_CODE_CHILD_SESSION"]'
    assert nc.session_lists(one_anchor, FixtureInventory())["state"] == "unavailable"
    assert nc.session_lists(b"", FixtureInventory())["state"] == "unavailable"
    # A list with a spread or a computed element is not a string-literal list.
    spread = b'["CLAUDECODE", value, "CLAUDE_CODE_SESSION_ID"]'
    assert nc.session_lists(spread, FixtureInventory())["state"] == "unavailable"


def test_the_session_list_extractor_is_injectable(tmp_path):
    path = bin_file(tmp_path / "fixture", claude_bytes())
    seen = []

    def extractor(data: bytes):
        seen.append(len(data))
        return []

    verdict = nc.run("claude", path, version="9", state_root=tmp_path / "state",
                     inventory=FixtureInventory(), session_list_extractor=extractor)
    assert seen, "the injected extractor must be used"
    assert verdict["state"] == "inconclusive"
    assert verdict["checks"][0]["state"] == "unavailable"


# ───────────────────────────────────── the bound run ─────────────────────────────────────

def test_run_writes_the_locked_verdict_shape(tmp_path):
    path = bin_file(tmp_path / "claude", claude_bytes())
    state = tmp_path / "state"
    verdict = nc.run("claude", path, version="2.1.337", mode="static", state_root=state,
                     inventory=FixtureInventory(), companion_commit="c0ffee")
    assert set(verdict) == {"schema", "runtime", "version", "binary", "at", "companion_commit", "inventory",
                            "mode", "checks", "items", "state"}
    assert verdict["schema"] == 1 and verdict["runtime"] == "claude" and verdict["version"] == "2.1.337"
    assert verdict["binary"] == {"path": str(path.resolve()), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    assert verdict["mode"] == "static" and verdict["companion_commit"] == "c0ffee"
    assert verdict["inventory"] == "fixture-1"
    for entry in verdict["checks"]:
        assert {"id", "required", "state", "coverage", "found", "at", "mode", "companion_commit"} <= set(entry)
        assert entry["mode"] == "static" and entry["companion_commit"] == "c0ffee" and entry["at"]
    assert (state / f"check-claude-{sha12(path)}.json").is_file()
    assert (state / f"names-claude-{sha12(path)}.txt").is_file()


def test_an_unknown_check_id_raises_before_the_artifact_is_read(tmp_path):
    with pytest.raises(ValueError):
        nc.run("claude", tmp_path / "does-not-exist", checks=("nope",))
    with pytest.raises(ValueError):
        nc.run("nope", tmp_path / "does-not-exist")
    with pytest.raises(FileNotFoundError):
        nc.run("claude", tmp_path / "does-not-exist", inventory=FixtureInventory())


def test_an_artifact_that_changes_during_the_run_writes_nothing(tmp_path):
    path = bin_file(tmp_path / "claude", claude_bytes())
    state = tmp_path / "state"
    old_sha12 = sha12(path)

    def replace():
        path.write_bytes(claude_bytes(extra=b"changed"))

    verdict = nc.run("claude", path, version="x", state_root=state, inventory=FixtureInventory(),
                     before_finish=replace)
    assert verdict == {"aborted": "changed", "sha12": old_sha12}
    assert not list(state.glob("check-*.json"))
    assert not list(state.glob("names-*.txt"))


def test_two_runs_merge_and_keep_each_others_checks_with_their_own_fields(tmp_path):
    path = bin_file(tmp_path / "claude", claude_bytes())
    state = tmp_path / "state"
    first = nc.run("claude", path, version="1", mode="static", checks=("session_lists",), state_root=state,
                   inventory=FixtureInventory(), companion_commit="aaa")
    second = nc.run("claude", path, version="1", mode="post-install", checks=("namespace_literals",),
                    state_root=state, inventory=FixtureInventory(), companion_commit="bbb")
    merged = json.loads((state / f"check-claude-{sha12(path)}.json").read_text())
    by_id = {entry["id"]: entry for entry in merged["checks"]}
    assert set(by_id) == {"session_lists", "namespace_literals"}
    assert by_id["session_lists"]["companion_commit"] == "aaa" and by_id["session_lists"]["mode"] == "static"
    assert by_id["session_lists"]["at"] == first["checks"][0]["at"]
    assert by_id["namespace_literals"]["companion_commit"] == "bbb"
    assert by_id["namespace_literals"]["mode"] == "post-install"
    assert second["mode"] == "post-install"
    assert merged["mode"] == "post-install" and merged["companion_commit"] == "bbb"


def test_first_verdict_for_a_runtime_records_its_names_and_is_ok(tmp_path):
    path = bin_file(tmp_path / "claude", claude_bytes())
    state = tmp_path / "state"
    verdict = nc.run("claude", path, version="1", checks=("namespace_literals",), state_root=state,
                     inventory=FixtureInventory())
    assert verdict["state"] == "clean"
    check = next(entry for entry in verdict["checks"] if entry["id"] == "namespace_literals")
    assert check["state"] == "ok" and check["found"] == []
    assert check["coverage"].startswith("first artifact,")
    names = (state / f"names-claude-{sha12(path)}.txt").read_text().split()
    assert "CLAUDE_CODE_SESSION_ID" in names and "FIXTURE_UNOWNED_ENV" not in names  # no runtime's namespace
    assert names == sorted(names)


def test_claude_new_namespace_names_are_review_only_until_session_lists_finds_them(tmp_path):
    inventory = FixtureInventory()
    state = tmp_path / "state"
    first = bin_file(tmp_path / "old", claude_bytes("CLAUDECODE", "CLAUDE_CODE_SESSION_ID"))
    nc.run("claude", first, version="1", checks=("namespace_literals",), state_root=state, inventory=inventory)
    # A new namespaced name that only the namespace scan sees: a review entry, never a verdict item.
    second = bin_file(tmp_path / "new", claude_bytes("CLAUDECODE", "CLAUDE_CODE_SESSION_ID",
                                                     extra=b'"CLAUDE_CODE_FIXTURE_REVIEW"'))
    verdict = nc.run("claude", second, version="2", checks=("namespace_literals",), state_root=state,
                     inventory=inventory)
    check = next(entry for entry in verdict["checks"] if entry["id"] == "namespace_literals")
    assert check["state"] == "ok" and check["found"] == []
    assert [entry["name"] for entry in check["review"]] == ["CLAUDE_CODE_FIXTURE_REVIEW"]


def test_claude_a_new_name_in_an_anchored_list_is_a_session_lists_item_and_a_namespace_item(tmp_path):
    inventory = FixtureInventory()
    state = tmp_path / "state"
    first = bin_file(tmp_path / "old", claude_bytes("CLAUDECODE", "CLAUDE_CODE_SESSION_ID"))
    nc.run("claude", first, version="1", checks=("namespace_literals",), state_root=state, inventory=inventory)
    second = bin_file(tmp_path / "new", claude_bytes("CLAUDECODE", "CLAUDE_CODE_SESSION_ID",
                                                     "CLAUDE_CODE_FIXTURE_REVIEW"))
    verdict = nc.run("claude", second, version="2", checks=("session_lists", "namespace_literals"),
                     state_root=state, inventory=inventory)
    assert {"surface": "env", "name": "CLAUDE_CODE_FIXTURE_REVIEW", "change": "new",
            "check": "session_lists"} in verdict["items"]
    namespace = next(entry for entry in verdict["checks"] if entry["id"] == "namespace_literals")
    assert [entry["name"] for entry in namespace["found"]] == ["CLAUDE_CODE_FIXTURE_REVIEW"]


def test_antigravity_new_names_are_items_and_the_control_proves_the_scan(tmp_path):
    state = tmp_path / "state"
    inventory = FixtureInventory()
    old = bin_file(tmp_path / "agy-old", b"#!/bin/sh\nANTIGRAVITY_AGENT=1\n")
    nc.run("antigravity", old, version="1", checks=("namespace_literals",), state_root=state, inventory=inventory)
    new = bin_file(tmp_path / "agy-new", b"#!/bin/sh\nANTIGRAVITY_AGENT=1\nAGY_FIXTURE_NEW=1\n")
    verdict = nc.run("antigravity", new, version="2", checks=("namespace_literals",), state_root=state,
                     inventory=inventory)
    assert verdict["state"] == "items"
    assert [item["name"] for item in verdict["items"]] == ["AGY_FIXTURE_NEW"]
    control_less = bin_file(tmp_path / "agy-nocontrol", b"#!/bin/sh\nAGY_FIXTURE_NEW=1\n")
    verdict = nc.run("antigravity", control_less, version="3", checks=("namespace_literals",),
                     state_root=state, inventory=inventory)
    assert verdict["state"] == "inconclusive"
    assert verdict["checks"][0]["state"] == "unavailable"


def claude_help(*, without=()) -> str:
    """A fixture `claude --help` listing every declared visible flag, minus `without`."""
    flags = sorted(native_surface.names("claude", "cli_flag"))
    return "\n".join(flag for flag in flags if flag not in set(without)) + "\n"


def completed(stdout_text: str, returncode: int = 0):
    return subprocess.CompletedProcess([], returncode, stdout=stdout_text, stderr="")


def test_cli_flags_reports_a_visible_flag_missing_from_its_help(tmp_path):
    inventory = FixtureInventory()
    visible = "--tools"
    result = nc.cli_flags("claude", claude_bytes(), inventory, binary_path=tmp_path / "claude",
                          help_runner=lambda argv: completed(claude_help(without=(visible,))))
    assert result["state"] == "found"
    assert result["found"] == [{"surface": "cli_flag", "name": visible, "change": "missing",
                                "evidence": "declared"}]
    # A visible flag never falls back to the binary's bytes.
    assert nc.cli_flags("claude", visible.encode(), inventory, binary_path=tmp_path / "claude",
                        help_runner=lambda argv: completed(claude_help(without=(visible,))))["found"]


def test_cli_flags_accepts_a_hidden_flag_absent_from_help_but_present_in_the_bytes(tmp_path):
    hidden = sorted(flag for flag in native_surface.names("claude", "cli_flag")
                    if native_surface.entry("claude", "cli_flag", flag).get("hidden"))
    assert hidden
    data = "".join(hidden).encode()
    result = nc.cli_flags("claude", data, FixtureInventory(), binary_path=tmp_path / "claude",
                          help_runner=lambda argv: completed(claude_help(without=hidden)))
    assert result["state"] == "ok" and result["found"] == []
    absent = nc.cli_flags("claude", b"nothing here", FixtureInventory(), binary_path=tmp_path / "claude",
                          help_runner=lambda argv: completed(claude_help(without=hidden)))
    assert {item["name"] for item in absent["found"]} == set(hidden)
    assert {item["evidence"] for item in absent["found"]} == {"embedded"}


@pytest.mark.parametrize("runner", [
    lambda argv: completed("", returncode=2),
    lambda argv: completed("   \n"),
    lambda argv: (_ for _ in ()).throw(OSError("cannot execute")),
])
def test_cli_flags_is_unavailable_never_ok_when_the_help_cannot_be_read(tmp_path, runner):
    result = nc.cli_flags("claude", claude_bytes(), FixtureInventory(), binary_path=tmp_path / "claude",
                          help_runner=runner)
    assert result["state"] == "unavailable" and result["found"] == []
    assert nc.cli_flags("claude", claude_bytes(), FixtureInventory())["state"] == "unavailable"


def test_cli_flags_checks_antigravity_against_the_bytes_and_accepts_a_go_bare_name(tmp_path):
    flags = sorted(native_surface.names("antigravity", "cli_flag"))
    data = b"\n".join(flag.encode() for flag in flags if flag != "--process-per-session") + b"\nprocess-per-session\n"
    result = nc.cli_flags("antigravity", data, FixtureInventory())
    assert result["state"] == "ok" and "1 matched by bare name only" in result["coverage"]
    missing = nc.cli_flags("antigravity", b"nothing", FixtureInventory())
    assert {item["name"] for item in missing["found"]} == set(flags)
    assert {item["evidence"] for item in missing["found"]} == {"embedded"}


def test_cli_flags_is_required_from_v4(tmp_path):
    path = bin_file(tmp_path / "claude", claude_bytes())
    verdict = nc.run("claude", path, version="1", checks=("cli_flags",), state_root=tmp_path / "state",
                     inventory=FixtureInventory())
    entry = verdict["checks"][0]
    assert entry["required"] is True


@pytest.mark.parametrize("missing", [None, *DELIVERY_LITERALS],
                         ids=["all present", "banner", "overwriteResult", "injectSteps",
                              "userMessage", "transcript", "wrapper"])
def test_antigravity_delivery_literals_use_default_checks_and_name_each_missing_literal(tmp_path, monkeypatch, missing):
    """The ordinary binary verdict carries each absent literal to existing readers; nothing is spawned."""
    import oc_native
    assert native_surface.names("antigravity", "delivery_literal", "consumed") == frozenset(DELIVERY_LITERALS)
    data = (b"\x7fELF ANTIGRAVITY_AGENT " +
            b" ".join(flag.encode() for flag in native_surface.names("antigravity", "cli_flag")) +
            b"\x00" + b"".join(literal.encode() for literal in DELIVERY_LITERALS if literal != missing))
    path = bin_file(tmp_path / "agy", data)
    state = tmp_path / "state"
    monkeypatch.setattr(nc, "check_login_shape", lambda path: {"state": "ok", "found": [], "coverage": "fixture"})

    def no_spawn(*args, **kwargs):
        pytest.fail("a static Antigravity check tried to spawn a process")

    monkeypatch.setattr(nc.subprocess, "run", no_spawn)
    verdict = nc.run("antigravity", path, mode="post-install", state_root=state,
                     inventory=FixtureInventory(), companion_commit="fixture commit")
    check = next(entry for entry in verdict["checks"] if entry["id"] == "delivery_literals")
    assert check["required"] is True and check["coverage"] == "6 delivery literal(s) checked as byte literals"
    assert check["state"] == ("found" if missing else "ok")
    expected = [] if missing is None else [
        {"surface": "delivery_literal", "name": missing, "change": "missing", "evidence": "embedded"}]
    assert check["found"] == expected
    assert verdict["items"] == [{**{k: v for k, v in item.items() if k != "evidence"},
                                  "check": "delivery_literals"} for item in expected]
    assert verdict["state"] == ("items" if missing else "clean")
    assert verdict == nc.read_verdict("antigravity", sha12(path), state_root=state)
    # A bare verdict is not enough: missing names must survive the existing inventory filter
    # shared by the engine's native-surface reading and the App's native-status route.
    forwarded = oc_native._verdict_items("antigravity", verdict, native_surface, 0)
    assert [item["name"] for item in forwarded] == ([] if missing is None else [missing])
    assert all(item["kind"] == "missing" and item["surface"] == "delivery_literal"
               and item["source"] == "verdict" and item["effect"] == "review" for item in forwarded)


def test_login_shape_found_is_one_item_and_an_exception_is_unavailable(tmp_path, monkeypatch):
    import claude_headless
    import types
    fake = types.ModuleType("claude_headless.antigravity")
    fake.check_login_structure = lambda binary_path=None: {"ok": False, "reason": "id_token_email renamed"}
    monkeypatch.setitem(sys.modules, "claude_headless.antigravity", fake)
    # `from claude_headless import antigravity` reads the package attribute, so a fake bound only in sys.modules is
    # bypassed when another test already imported the real submodule.
    monkeypatch.setattr(claude_headless, "antigravity", fake, raising=False)
    result = nc.check_login_shape(tmp_path / "agy")
    assert result["state"] == "found" and result["coverage"] == "id_token_email renamed"
    assert result["found"] == [{"surface": "login", "name": "login_shape", "change": "new",
                                "check": "login_shape"}]

    def broken(binary_path=None):
        raise OSError("cannot read")

    fake.check_login_structure = broken
    assert nc.check_login_shape(tmp_path / "agy")["state"] == "unavailable"


def test_the_twenty_first_verdict_evicts_the_oldest_and_its_names_file(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    for index in range(20):
        sha = f"{index:012x}" + "0" * 52
        (state / f"check-claude-{sha[:12]}.json").write_text(json.dumps({"at": f"2026-01-01T00:00:{index:02d}Z"}))
        (state / f"names-claude-{sha[:12]}.txt").write_text("NAME\n")
    path = bin_file(tmp_path / "claude", claude_bytes())
    nc.run("claude", path, version="new", checks=("session_lists",), state_root=state,
           inventory=FixtureInventory())
    verdicts = sorted(p.name for p in state.glob("check-claude-*.json"))
    assert len(verdicts) == 20
    assert f"check-claude-{0:012x}.json" not in verdicts
    assert not (state / f"names-claude-{0:012x}.txt").exists()
    assert (state / f"names-claude-{1:012x}.txt").exists()


def test_state_dir_defaults_to_xdg_state_home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    assert nc.state_dir() == tmp_path / "xdg/opencode-companion/native-surface"
    assert nc.state_dir(tmp_path / "exact") == tmp_path / "exact"


def test_no_environment_value_ever_reaches_a_verdict_or_a_names_file(tmp_path):
    sentinel = "NP8-SENTINEL-VALUE-8f3c2a"
    data = claude_bytes("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CLAUDE_FUTURE_X",
                        extra=f"CLAUDE_FUTURE_X={sentinel}".encode())
    path = bin_file(tmp_path / "claude", data)
    state = tmp_path / "state"
    nc.run("claude", path, version="1", state_root=state, inventory=FixtureInventory())
    written = "\n".join(p.read_text() for p in state.iterdir() if p.is_file())
    assert sentinel not in written


# ────────────────────────── the extraction control proof, on this artifact and the previous one (F3) ──────────────────────────

def test_a_claude_control_found_only_in_raw_bytes_does_not_prove_the_scan(tmp_path):
    """`CLAUDE_CODE_SESSION_ID` unquoted: the extractor reads 0 names, so the raw bytes prove nothing."""
    path = bin_file(tmp_path / "claude", b"#!/bin/sh\nCLAUDE_CODE_SESSION_ID=$1\n")
    state = tmp_path / "state"
    verdict = nc.run("claude", path, version="1", checks=("namespace_literals",), state_root=state,
                     inventory=FixtureInventory())
    assert verdict["state"] == "inconclusive"
    (check,) = verdict["checks"]
    assert check["state"] == "unavailable"
    assert "none of the control names" in check["coverage"]
    assert not list(state.glob("names-*.txt"))


def test_a_previous_names_file_without_a_control_is_unavailable_never_a_diff(tmp_path):
    """A prior `names-` file is only a comparison base once it proves its own scan read the artifact."""
    state = tmp_path / "state"
    state.mkdir()
    (state / "names-claude-0123456789ab.txt").write_text("CLAUDE_OTHER_NAME\n")
    path = bin_file(tmp_path / "claude", claude_bytes())
    verdict = nc.run("claude", path, version="2", checks=("namespace_literals",), state_root=state,
                     inventory=FixtureInventory())
    assert verdict["state"] == "inconclusive"
    (check,) = verdict["checks"]
    assert check["state"] == "unavailable"
    assert "names-claude-0123456789ab.txt" in check["coverage"] and "unverified" in check["coverage"]


def test_antigravity_accepts_a_tokenized_control_and_rejects_a_glued_only_one(tmp_path):
    """The glued Go string table hides ANTIGRAVITY_AGENT; a tokenized session name proves the read instead."""
    state = tmp_path / "state"
    inventory = FixtureInventory()
    first = bin_file(tmp_path / "agy-1",
                     b"#!/bin/sh\nfooANTIGRAVITY_AGENTbar ANTIGRAVITY_CONVERSATION_ID \n")
    one = nc.run("antigravity", first, version="1", checks=("namespace_literals",), state_root=state,
                 inventory=inventory)
    assert one["state"] == "clean" and one["checks"][0]["state"] == "ok"
    second = bin_file(tmp_path / "agy-2",
                      b"#!/bin/sh\nfooANTIGRAVITY_AGENTbar ANTIGRAVITY_CONVERSATION_ID \n# fixture\n")
    two = nc.run("antigravity", second, version="2", checks=("namespace_literals",), state_root=state,
                 inventory=inventory)
    assert two["state"] == "clean" and two["checks"][0]["state"] == "ok"
    assert "compared with names-antigravity-" in two["checks"][0]["coverage"]
    glued = bin_file(tmp_path / "agy-3", b"#!/bin/sh\nfooANTIGRAVITY_AGENTAPI_EXEbar\n")
    three = nc.run("antigravity", glued, version="3", checks=("namespace_literals",), state_root=state,
                   inventory=inventory)
    assert three["state"] == "inconclusive" and three["checks"][0]["state"] == "unavailable"
    assert not (state / f"names-antigravity-{sha12(glued)}.txt").exists()


def test_the_names_file_is_written_by_rename_from_a_dot_prefixed_temp_file(tmp_path, monkeypatch):
    path = bin_file(tmp_path / "claude", claude_bytes())
    state = tmp_path / "state"
    state.mkdir()
    replaced = []
    real_replace = os.replace
    original_write_text = Path.write_text

    def record_replace(source, destination):
        replaced.append((Path(source).name, Path(destination).name))
        return real_replace(source, destination)

    def guarded_write_text(self, *args, **kwargs):
        assert not self.name.startswith("names-"), f"a names file was written directly: {self}"
        return original_write_text(self, *args, **kwargs)

    monkeypatch.setattr(nc.os, "replace", record_replace)
    monkeypatch.setattr(Path, "write_text", guarded_write_text)
    verdict = nc.run("claude", path, version="1", checks=("namespace_literals",), state_root=state,
                     inventory=FixtureInventory())
    assert verdict["state"] == "clean"
    names = f"names-claude-{sha12(path)}.txt"
    assert any(destination == names and source.startswith(".") and names in source and ".tmp-" in source
               for source, destination in replaced), replaced
    assert (state / names).read_text().split() == ["CLAUDECODE", "CLAUDE_CODE_SESSION_ID"]
    assert [entry.name for entry in state.iterdir() if ".tmp" in entry.name] == []


def test_nothing_in_the_claude_host_imports_native_check():
    import ast
    offenders = []
    for path in sorted((HERE / "claude_headless").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import) and any(alias.name.split(".")[0] == "native_check" for alias in node.names):
                offenders.append(path)
            elif isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "native_check":
                offenders.append(path)
    assert offenders == []


# ───────────────────────────────────── acceptance over the retained binaries ─────────────────────────────────────

def copied_checkout(tmp_path: Path, *, omit=()) -> Path:
    """A bound copy of scripts/, config/ and docs/ (a real copy: native_surface resolves its own config)."""
    dest = tmp_path / "checkout"
    for name in ("scripts", "config", "docs"):
        shutil.copytree(REPO / name, dest / name, ignore=shutil.ignore_patterns("__pycache__"))
    if omit:
        config = dest / "config/native_surface.toml"
        lines = config.read_text(encoding="utf-8").splitlines(keepends=True)
        kept = [line for line in lines if not any(line.startswith(f"{name} = ") for name in omit)]
        assert len(kept) == len(lines) - len(omit), "a withheld inventory entry was not found"
        config.write_text("".join(kept), encoding="utf-8")
    from test_published_source_fixture import write_bound_snapshot_manifest
    write_bound_snapshot_manifest(dest, checkout=REPO)
    return dest


def test_retained_claude_binaries_name_both_starter_names_and_leave_the_install_untouched(tmp_path):
    versions = Path(os.path.expanduser("~/.local/share/claude/versions"))
    wanted = ("2.1.337", "2.1.332")
    if not all((versions / version).is_file() for version in wanted):
        pytest.skip("the retained 2.1.337 and 2.1.332 binaries are not on this machine")
    repo = copied_checkout(tmp_path, omit=STARTERS)
    state = tmp_path / "state"
    launcher = Path(os.path.expanduser("~/.local/bin/claude"))
    launcher_target = os.readlink(launcher) if launcher.is_symlink() else None
    before = {path.name: (path.stat().st_size, path.stat().st_mtime_ns) for path in versions.iterdir()}
    items = {}
    for version in wanted:
        env = {**os.environ, "HOME": os.path.expanduser("~")}
        done = subprocess.run(["bash", str(repo / "scripts/claude_version.sh"), "check", version,
                               "--state-root", str(state)], env=env, capture_output=True, text=True, timeout=300)
        assert done.returncode == 0, done.stdout + done.stderr
        verdict = json.loads((state / f"check-claude-{sha12(versions / version)}.json").read_text())
        items[version] = {item["name"] for item in verdict["items"]}
    assert set(STARTERS) <= items["2.1.337"]
    assert not set(STARTERS) & items["2.1.332"]
    after = {path.name: (path.stat().st_size, path.stat().st_mtime_ns) for path in versions.iterdir()}
    assert after == before
    assert (os.readlink(launcher) if launcher.is_symlink() else None) == launcher_target


def test_companion_commit_prefers_the_published_snapshot_identity(monkeypatch):
    import published_source
    monkeypatch.setattr(published_source, "identity_from_file", lambda path: {"commit": "a" * 40})
    assert nc._companion_commit() == "a" * 40
    monkeypatch.setattr(published_source, "identity_from_file", lambda path: None)
    commit = nc._companion_commit()
    assert commit is None or (isinstance(commit, str) and len(commit) == 40)
