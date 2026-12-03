"""The reasons/authority flags of the freeze, seal, registry, export and tripwire families.

Each family registers its prose through oc_common.prose_flag over read_text_source, so the file form (and '-'
for stdin) reaches the same record as direct argv. These tests prove the pair's parser semantics, the printed
repair command's quoting, and — through the real oc.sh launcher and a quoted heredoc — that Dan's words keep
their $, backticks and apostrophes in the stored record. No live service or Manager state is reachable.
"""
from __future__ import annotations

import json
import shlex
import sys
import textwrap
from types import SimpleNamespace

import pytest

import oc_archive_cut as A
import oc_export
import oc_freeze
import oc_registry
import oc_seal
import oc_tripwire
from prose_shell_test_support import WORDS, run_prose_command


def setup_text(template: str, root) -> str:
    """Dedent a setup body and fill its two placeholders."""
    return textwrap.dedent(template).replace("«ROOT»", repr(str(root))).replace("«WORDS»", repr(WORDS))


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
    assert parser.parse_args(["release", "PROG01", "--by", "Dan",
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


def test_registry_close_reason_and_register_authority_reach_the_same_field(monkeypatch, tmp_path):
    seen = {}

    async def fake_run(args):
        seen.clear()
        seen.update(vars(args))
        return {}

    monkeypatch.setattr(oc_registry, "run", fake_run)
    source = words_file(tmp_path)
    monkeypatch.setattr(sys, "argv", ["oc_registry.py", "close", "PROG01", "--number", "2",
                                      "--reason-file", str(source)])
    oc_registry.main()
    assert seen["reason"] == WORDS
    monkeypatch.setattr(sys, "argv", ["oc_registry.py", "register", "PROG01", "--authority-file", str(source)])
    oc_registry.main()
    assert seen["authority"] == WORDS
    monkeypatch.setattr(sys, "argv", ["oc_registry.py", "register", "PROG01"])
    with pytest.raises(SystemExit):
        oc_registry.main()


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


def test_the_archive_repair_line_quotes_a_dollar_bearing_dock_name(monkeypatch, capsys):
    monkeypatch.setattr(A.oc_history_settings, "load", lambda: SimpleNamespace(library_dir="/mnt/e/lib"))
    name = "Builder $58 and `now` · earlier record, cut at -007"
    A.print_next_calls({"title": "Builder — stage 3", "ap_id": "[ap:ABC123]", "uuid": "u" * 36}, "dock-9",
                       name, 7, frozen=["f1"])
    line = next(row for row in capsys.readouterr().out.splitlines() if "oc.sh export now" in row)
    command = line.split(" (nexus-data:", 1)[0].strip()
    argv = shlex.split(command)
    assert argv[argv.index("export") + 2] == "dock-9"
    assert argv[argv.index("--reason") + 1] == name


# ---------------------------------------------------------------- through the real launcher and a quoted heredoc

def test_the_launcher_hands_unfreeze_the_literal_reason(tmp_path):
    setup = setup_text(
        """
        import asyncio, json
        calls = []
        class Daemon:
            async def call(self, family, verb, params=None):
                calls.append((family, verb, params))
                return json.dumps({"success": True, "operation": "node.unfreeze",
                                   "detail": {"success": True, "thawed": [
                                       {"handle": "[ap:AAAAAA]", "root": "r1", "mark_removed": True,
                                        "thawed_at": "t", "registered": True}], "refused": []}})
        async def fake_main(args):
            return await cli.run(args, Daemon())
        cli._main = fake_main
        assert cli.main() == 0
        assert calls[0][2]["reason"] == «WORDS», calls
        """, tmp_path)
    run_prose_command(tmp_path, "unfreeze [ap:AAAAAA] --reason-file -", setup)


def test_the_launcher_keeps_dans_words_in_the_seal_note(tmp_path):
    setup = setup_text(
        """
        import os
        import oc_history_settings
        import oc_allocator_queue
        import test_oc_seal as T
        os.environ["OC_ARCHIVE_CUT_SCRY_DIR"] = «ROOT» + "/scry"
        os.environ["OC_ARCHIVE_CUT_KEYSTONE_DIR"] = «ROOT» + "/keystones"
        os.makedirs(«ROOT» + "/keystones", exist_ok=True)
        wf = T.FakeDaemon()
        wf.add(T.DOCK, '🔒 Seals of archived programs')
        wf.add(f'[ap:{T.CORE}]', '⚡ QUICK PROGRAM · Test program', T.root_note())
        cli.client = lambda: wf
        cli.quiescence = lambda rows, program: (True, ['all quiet'], [])
        async def verify(*args, **kwargs):
            return 'ok', '244'
        cli.verify_manager_session = verify
        cli.load_config = lambda: {'manager_session': '244'}
        cli.start_archive_child = lambda core: None
        async def no_event(*args, **kwargs):
            return None
        oc_allocator_queue.event = no_event
        oc_history_settings.DEFAULTS.update(seals_dock=T.DOCK, seal_board=T.BOARD)
        try:
            cli.main()
        except SystemExit as error:
            assert not error.code, error.code
        notes = [node['note'] for node in wf.nodes.values() if 'Program Seal' in node['name']]
        assert notes and «WORDS» in notes[0], notes
        """, tmp_path)
    run_prose_command(tmp_path, "seal 'PRG001' --authority-file - --json", setup)


def test_the_launcher_keeps_dans_words_in_the_registry_authority(tmp_path):
    setup = setup_text(
        """
        import json
        import oc_common
        import test_oc_registry as T
        wf = T.FakeWorkflowy(T.root())
        oc_common.WorkflowyHTTP = lambda: wf
        cli._cache.clear()
        rc = cli.main()
        assert rc in (0, None), rc
        assert json.dumps(«WORDS») in wf.notes[T.PROGRAM], wf.notes[T.PROGRAM]
        """, tmp_path)
    run_prose_command(tmp_path, "registry register '[ap:PROG01]' --authority-file -", setup)


def test_the_launcher_keeps_dans_words_in_the_export_commit(tmp_path):
    setup = setup_text(
        """
        from pathlib import Path
        import test_oc_export as T
        repo = T.Repo(Path(«ROOT») / "nexus-data")
        repo.init()
        src = T.FakeSource()
        T.program(src)
        settings = cli.Settings(repository=repo.path, cap=4000, configured=True)
        cli.load_settings = lambda: settings
        state = Path(«ROOT») / "state"
        state.mkdir(exist_ok=True)
        cli.journal_folder = lambda: state
        async def with_source(repo_arg, settings_arg, body, journal=True):
            return await body(cli.Exporter(repo_arg, src, settings_arg, journal=cli.Journal(state)))
        cli.with_source = with_source
        assert cli.main() == 0
        assert «WORDS» in repo.head_message(), repo.head_message()
        """, tmp_path)
    run_prose_command(tmp_path, "export now 00000001-0000-4000-8000-000000000000 --reason-file -", setup)


def test_the_launcher_keeps_dans_words_in_the_trip_record(tmp_path):
    state = tmp_path / "state"
    (state / "trips").mkdir(parents=True)
    config = tmp_path / "sentinels.toml"
    config.write_text(f'mode = "observe"\nstate_dir = {json.dumps(str(state))}\n', encoding="utf-8")
    setup = setup_text(
        """
        import json, os
        state = «ROOT» + "/state"
        rc = cli.main()
        assert rc == 0, rc
        names = [name for name in os.listdir(os.path.join(state, "trips")) if name.endswith(".json")]
        assert len(names) == 1, names
        record = json.load(open(os.path.join(state, "trips", names[0]), encoding="utf-8"))
        assert record["reason"] == «WORDS», record
        """, tmp_path)
    run_prose_command(tmp_path, f"tripwire --config {shlex.quote(str(config))} trip --reason-file -", setup)


def test_tripwire_root_handoff_passes_loaded_stdin_to_the_isolated_parser(tmp_path):
    state = tmp_path / "state"
    (state / "trips").mkdir(parents=True)
    config = tmp_path / "sentinels.toml"
    config.write_text(f'mode = "observe"\nstate_dir = {json.dumps(str(state))}\n', encoding="utf-8")
    setup = setup_text("""
        import builtins, json
        cli.os.getuid = lambda: 1000
        cli.os.access = lambda *args: False
        forwarded = []
        cli.as_root = lambda argv: forwarded.append(argv) or 0
        assert cli.main(arguments) == 0
        assert len(forwarded) == 1
        assert "--reason=" + «WORDS» in forwarded[0]
        assert "--reason-file" not in forwarded[0]
        # Model the root copy's -I import isolation without executing sudo.
        original_import = builtins.__import__
        def isolated(name, *args, **kwargs):
            if name == "oc_common":
                raise ImportError("isolated root copy")
            return original_import(name, *args, **kwargs)
        builtins.__import__ = isolated
        cli.os.getuid = lambda: 0
        assert cli.main(forwarded[0]) == 0
        records = list((Path(«ROOT») / "state" / "trips").glob("*.json"))
        assert len(records) == 1
        assert json.loads(records[0].read_text(encoding="utf-8"))["reason"] == «WORDS»
        """, tmp_path)
    run_prose_command(tmp_path, f"tripwire --config {shlex.quote(str(config))} trip --reason-file -", setup)
