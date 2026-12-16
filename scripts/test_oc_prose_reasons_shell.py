"""The reasons/authority flags of the freeze, seal, export and tripwire families.

Each family registers its prose through oc_common.prose_flag over read_text_source, so the file form (and '-'
for stdin) reaches the same record as direct argv. These tests prove the pair's parser semantics and the
trimmed installed-copy and standalone reader boundaries. No live service or Manager state is reachable.
"""
from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

import oc_export
import oc_freeze
import oc_seal
import oc_tripwire
from prose_shell_test_support import WORDS


def words_file(tmp_path):
    path = tmp_path / "words.md"
    path.write_text(WORDS + "\n", encoding="utf-8")
    return path


def test_export_artifact_reader_keeps_its_standalone_import_boundary():
    import subprocess
    from pathlib import Path

    script_dir = str(Path(oc_export.__file__).parent)
    probe = (f"import sys; sys.path.insert(0, {script_dir!r}); import oc_export; "
             "assert 'oc_common' not in sys.modules; assert 'oc_view' not in sys.modules")
    result = subprocess.run([sys.executable, "-I", "-c", probe], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr


# ---------------------------------------------------------------- the parser pairs, and one form at a time

def test_freeze_reasons_take_a_file_or_text_but_never_both(tmp_path):
    source = words_file(tmp_path)
    parser = oc_freeze.parser()
    assert parser.parse_args(["pin", "[ap:X]", "--reason-file", str(source)]).reason == WORDS
    assert parser.parse_args(["unpin", "[ap:X]", "--reason", "short"]).reason == "short"
    assert parser.parse_args(["release", "PROG01",
                              "--reason-file", str(source)]).reason == WORDS
    with pytest.raises(SystemExit):
        parser.parse_args(["pin", "[ap:X]"])
    with pytest.raises(SystemExit):
        parser.parse_args(["pin", "[ap:X]", "--reason", "x", "--reason-file", str(source)])


def test_seal_authority_takes_a_file_or_text_but_never_both(tmp_path):
    source = words_file(tmp_path)
    parser = oc_seal.parser()
    assert parser.parse_args(["PROG01", "--authority-file", str(source)]).authority == WORDS
    assert parser.parse_args(["PROG01", "--authority", "Dan: seal it"]).authority == "Dan: seal it"
    with pytest.raises(SystemExit):
        parser.parse_args(["PROG01", "--authority", "x", "--authority-file", str(source)])


def test_export_now_reason_takes_a_file_or_text(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(oc_export, "cmd_now", lambda args: seen.update(vars(args)) or 0)
    source = words_file(tmp_path)
    assert oc_export.main(["now", "HANDLE", "--reason-file", str(source)]) == 0
    assert seen["reason"] == WORDS
    assert oc_export.main(["now", "HANDLE", "--reason", "short"]) == 0
    assert seen["reason"] == "short"
    with pytest.raises(SystemExit):
        oc_export.main(["now", "HANDLE"])


def test_tripwire_trip_reason_takes_a_file_or_text(monkeypatch, tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    config = tmp_path / "sentinels.toml"
    config.write_text('mode = "observe"\n', encoding="utf-8")
    monkeypatch.setattr(oc_tripwire, "load_config",
                        lambda path=None: SimpleNamespace(path=str(config), state_dir=str(state), mode="observe"))
    seen = {}
    monkeypatch.setattr(oc_tripwire, "trip_by_hand",
                        lambda cfg, reason, path, source: seen.update(reason=reason) or 0)
    source = words_file(tmp_path)
    assert oc_tripwire.main(["--config", str(config), "trip", "--reason-file", str(source)]) == 0
    assert seen["reason"] == WORDS
    assert oc_tripwire.main(["--config", str(config), "trip", "--reason", "short"]) == 0
    assert seen["reason"] == "short"
    with pytest.raises(SystemExit):
        oc_tripwire.main(["--config", str(config), "trip"])


def test_tripwire_installed_copy_keeps_the_plain_reason_flag(monkeypatch):
    """The installed watcher is copied alone into /usr/local/lib/oc-tripwire/ and run with `python3 -I`."""
    import argparse
    import builtins

    real_import = builtins.__import__

    def without_oc_common(name, *args, **kwargs):
        if name == "oc_common":
            raise ImportError("the installed watcher has no oc_common")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", without_oc_common)
    parser = argparse.ArgumentParser()
    oc_tripwire._prose_reason(parser)
    assert ["--reason"] in [action.option_strings for action in parser._actions]
    assert ["--reason-file"] not in [action.option_strings for action in parser._actions]
