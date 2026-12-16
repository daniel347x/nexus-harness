"""The relay's artifact files: canonical bytes, atomic durable publication and an exact reader.

Every write is fail-closed. The canonical bytes reach a sibling temporary file, are fsynced, are
renamed onto the target atomically, and the parent directory is fsynced so the rename itself is
durable. A retained identical file is adopted, different bytes raise, and any ``OSError``
propagates explicitly: nothing here swallows an I/O or lock error. The reader returns the selected
value's exact bytes together with a problem string, never suppressing available output.
"""
from __future__ import annotations

import hashlib
import importlib
import json
import os

import pytest

FILES = importlib.import_module("relay_file_records")


def payload():
    return {"a.py": {"after": {"sha256": "c" * 64}}, "facts": {"claims": [{"id": "C1", "stdout": "héllo ✓\n"}]}}


def test_canonical_json_is_sorted_compact_utf8():
    assert FILES.canonical_json({"b": 1, "a": "héllo"}) == '{"a":"héllo","b":1}'.encode("utf-8")
    assert FILES.canonical_json([True, None, 3]) == b"[true,null,3]"
    assert FILES.canonical_json({"z": [1, {"b": 2, "a": 1}]}) == b'{"z":[1,{"a":1,"b":2}]}'


def test_value_bytes_hashes_strings_as_utf8_and_everything_else_as_canonical_json():
    assert FILES.value_bytes("héllo ✓") == "héllo ✓".encode("utf-8")
    value = {"b": [1, 2], "a": None}
    assert FILES.value_bytes(value) == FILES.canonical_json(value)


def test_select_value_follows_keys_and_indices_without_excerpting():
    body = payload()
    assert FILES.select_value(body, ["facts", "claims", 0, "stdout"]) == "héllo ✓\n"
    assert FILES.select_value(body, ["a.py", "after"]) == {"sha256": "c" * 64}


def test_write_artifact_publishes_canonical_bytes_and_reports_the_digest(tmp_path):
    path = tmp_path / "nested" / "artifact.json"
    artifact = FILES.write_artifact(path, payload())
    raw = FILES.canonical_json(payload()) + b"\n"
    assert artifact == {"file": str(path.resolve()), "bytes": len(raw),
                        "sha256": hashlib.sha256(raw).hexdigest()}
    assert path.read_bytes() == raw
    assert list(path.parent.glob(path.name + ".*.partial")) == []


def test_write_artifact_adopts_a_retained_identical_file_without_rewriting_it(tmp_path):
    path = tmp_path / "artifact.json"
    first = FILES.write_artifact(path, payload())
    inode = path.stat().st_ino
    second = FILES.write_artifact(path, payload())
    assert second == first
    assert path.stat().st_ino == inode
    assert path.read_bytes() == FILES.canonical_json(payload()) + b"\n"


def test_write_artifact_refuses_conflicting_bytes_and_never_overwrites(tmp_path):
    path = tmp_path / "artifact.json"
    FILES.write_artifact(path, payload())
    before = path.read_bytes()
    with pytest.raises(RuntimeError, match="conflict"):
        FILES.write_artifact(path, {"different": True})
    assert path.read_bytes() == before


def test_write_artifact_fsyncs_the_parent_directory_once(tmp_path, monkeypatch):
    seen = []
    original = FILES._fsync_dir
    monkeypatch.setattr(FILES, "_fsync_dir", lambda directory: (seen.append(directory), original(directory))[1])
    path = tmp_path / "artifact.json"
    FILES.write_artifact(path, payload())
    assert seen == [path.parent]


def test_fsync_dir_opens_fsyncs_and_always_closes_the_descriptor(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(FILES.os, "open", lambda *args, **kwargs: 4_242)
    monkeypatch.setattr(FILES.os, "fsync", lambda fd: calls.append(("fsync", fd)))
    monkeypatch.setattr(FILES.os, "close", lambda fd: calls.append(("close", fd)))
    FILES._fsync_dir(tmp_path)
    assert calls == [("fsync", 4_242), ("close", 4_242)]

    calls.clear()
    monkeypatch.setattr(FILES.os, "fsync", lambda fd: (_ for _ in ()).throw(OSError("fsync failed")))
    with pytest.raises(OSError, match="fsync failed"):
        FILES._fsync_dir(tmp_path)
    assert calls == [("close", 4_242)]


def test_a_file_fsync_error_propagates_and_leaves_no_target_or_partial(tmp_path, monkeypatch):
    monkeypatch.setattr(FILES.os, "fsync", lambda fd: (_ for _ in ()).throw(OSError("disk full")))
    path = tmp_path / "artifact.json"
    with pytest.raises(OSError, match="disk full"):
        FILES.write_artifact(path, payload())
    assert not path.exists()
    assert list(tmp_path.glob(path.name + ".*.partial")) == []


def test_a_rename_error_propagates_and_cleans_its_partial_file(tmp_path, monkeypatch):
    monkeypatch.setattr(FILES.os, "replace", lambda *args: (_ for _ in ()).throw(OSError("rename failed")))
    path = tmp_path / "artifact.json"
    with pytest.raises(OSError, match="rename failed"):
        FILES.write_artifact(path, payload())
    assert not path.exists()
    assert list(tmp_path.glob(path.name + ".*.partial")) == []


def test_a_parent_directory_fsync_error_still_propagates(tmp_path, monkeypatch):
    monkeypatch.setattr(FILES, "_fsync_dir", lambda directory: (_ for _ in ()).throw(OSError("no directory")))
    path = tmp_path / "artifact.json"
    with pytest.raises(OSError, match="no directory"):
        FILES.write_artifact(path, payload())
    # The rename already landed; the durability failure is reported, never swallowed.
    assert path.read_bytes() == FILES.canonical_json(payload()) + b"\n"


def test_an_unreadable_retained_file_propagates_instead_of_being_replaced(tmp_path):
    path = tmp_path / "artifact.json"
    FILES.write_artifact(path, payload())
    path.chmod(0o000)
    try:
        with pytest.raises(OSError):
            FILES.write_artifact(path, payload())
    finally:
        path.chmod(0o600)
    assert path.read_bytes() == FILES.canonical_json(payload()) + b"\n"


def test_file_locator_is_the_selected_value_not_the_whole_file(tmp_path):
    artifact = FILES.write_artifact(tmp_path / "artifact.json", payload())
    locator = FILES.file_locator("[ap:EV901]", "C1", artifact, payload(), ["facts", "claims", 0, "stdout"])
    raw = "héllo ✓\n".encode("utf-8")
    assert locator == {"handle": "[ap:EV901]", "key": "C1", "file": artifact["file"],
                       "json_path": ["facts", "claims", 0, "stdout"],
                       "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
    assert locator["sha256"] != artifact["sha256"]


def test_read_locator_returns_the_exact_selected_bytes_and_no_problem(tmp_path):
    artifact = FILES.write_artifact(tmp_path / "artifact.json", payload())
    locator = FILES.file_locator("h", "C1", artifact, payload(), ["facts", "claims", 0, "stdout"])
    raw, problem = FILES.read_locator(locator)
    assert raw == "héllo ✓\n".encode("utf-8")
    assert problem is None


def test_read_locator_returns_available_bytes_and_reports_a_mismatch(tmp_path):
    path = tmp_path / "artifact.json"
    artifact = FILES.write_artifact(path, payload())
    locator = FILES.file_locator("h", "C1", artifact, payload(), ["facts", "claims", 0, "stdout"])
    tampered = payload()
    tampered["facts"]["claims"][0]["stdout"] = "changed"
    path.write_bytes(FILES.canonical_json(tampered) + b"\n")
    raw, problem = FILES.read_locator(locator)
    assert raw == b"changed"
    assert problem.startswith(f"Evidence differs: {path}: ")
    assert "bytes expected" in problem and "sha256 expected" in problem


def test_read_locator_reports_a_missing_file_with_no_bytes(tmp_path):
    raw, problem = FILES.read_locator({"file": str(tmp_path / "absent.json"), "json_path": [], "bytes": 0,
                                       "sha256": hashlib.sha256(b"").hexdigest()})
    assert raw is None
    assert problem.startswith("Evidence file missing: ")


def test_read_locator_reports_an_unreadable_file_with_no_bytes(tmp_path):
    directory = tmp_path / "not-a-file"
    directory.mkdir()
    raw, problem = FILES.read_locator({"file": str(directory), "json_path": [], "bytes": 0,
                                       "sha256": hashlib.sha256(b"").hexdigest()})
    assert raw is None
    assert problem.startswith("Evidence file unreadable: ")

    malformed = tmp_path / "malformed.json"
    malformed.write_text("{not json", encoding="utf-8")
    raw, problem = FILES.read_locator({"file": str(malformed), "json_path": [], "bytes": 0,
                                       "sha256": hashlib.sha256(b"").hexdigest()})
    assert raw is None
    assert problem.startswith("Evidence file unreadable: ")


def test_read_locator_reports_a_missing_selected_path_with_no_bytes(tmp_path):
    path = tmp_path / "artifact.json"
    FILES.write_artifact(path, payload())
    raw, problem = FILES.read_locator({"file": str(path), "json_path": ["facts", "absent"], "bytes": 0,
                                       "sha256": hashlib.sha256(b"").hexdigest()})
    assert raw is None
    assert problem == f"Evidence value missing: {path} at ['facts', 'absent']: 'absent'"


def test_json_module_round_trips_the_published_bytes(tmp_path):
    path = tmp_path / "artifact.json"
    artifact = FILES.write_artifact(path, payload())
    assert json.loads(path.read_bytes()) == payload()
    assert artifact["bytes"] == len(path.read_bytes())
    assert os.path.getsize(path) == artifact["bytes"]
