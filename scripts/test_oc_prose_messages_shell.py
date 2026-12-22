"""Taught message commands cross Bash and retain their text in real offline stores."""
import textwrap

import pytest

from prose_shell_test_support import WORDS, run_prose_command

# D2 oc.sh dispatches via _oc_cli_run.py <script.py> [args...]; unwrap to the target CLI module.
_UNWRAP = """\
if Path(script).stem == "_oc_cli_run":
    script, arguments = arguments[0], arguments[1:]
    cli = importlib.import_module(Path(script).stem)
    sys.argv = [script] + arguments
"""


def _run(tmp_path, arguments, setup, **kwargs):
    return run_prose_command(tmp_path, arguments, _UNWRAP + textwrap.dedent(setup), **kwargs)


@pytest.mark.parametrize("dest", ["desk", "primary"])
def test_inbox_taught_forms_store_every_shell_sensitive_character(tmp_path, dest):
    """D2 rebuilt oc_inbox_agent onto Room with `relay --file -` (pre-D2 hold/finding/done/reply/rule retired)."""
    _run(tmp_path, f"inbox_agent relay --to {dest} --items M-1 --key shell-{dest} --file -", f"""
        from test_oc_inbox_agent_room import _open_store, _seed_session, _insert_message
        words = {WORDS!r}
        store = _open_store(Path.cwd())
        try:
            _seed_session(store, "ses_sender", role="worker")
            _seed_session(store, "ses_inbox", role="inbox", seat="role:inbox", seat_number=1, holds_seat=1)
            _seed_session(store, "ses_desk", role="desk", seat="role:desk", seat_number=1, holds_seat=1)
            _seed_session(store, "ses_primary", role="manager", seat="role:primary", seat_number=1, holds_seat=1)
            mid = _insert_message(store, key="k-in-1", sender="ses_sender", to="role:inbox",
                                  state="passed", passed_to="ses_inbox", passed_seq=1)
            assert mid == 1
            assert cli.main(arguments, store=store, env={{"OPENCODE_SESSION_ID": "ses_inbox"}}, now=2000.0) == 0
            relayed = store.read("SELECT body FROM messages WHERE key = ?", (f"inbox-relay:role:{dest}:shell-{dest}",))
            assert len(relayed) == 1 and relayed[0]["body"].strip() == words
        finally:
            store.close()
        """)


def test_html_brief_stores_the_literal_heredoc_in_its_report_page(tmp_path):
    _run(tmp_path, "html open --kind program --about '[ap:SUBJ01]' --program '[ap:PROGAA]' --name Report --trigger stop --brief-file -", f"""
        import pytest
        from test_oc_html import world, note
        monkeypatch = pytest.MonkeyPatch()
        monkeypatch.setenv("OPENCODE_SESSION_ID", "ses_taker")
        gen = world.__wrapped__(Path.cwd(), monkeypatch)
        fixture = next(gen)
        class Context:
            async def __aenter__(self):
                return fixture["pages"]
            async def __aexit__(self, *args):
                pass
        cli.oc_seal.client = lambda: Context()
        try:
            assert cli.main(arguments) == 0
            assert {WORDS!r} in note(fixture, "[ap:RPT001]")
        finally:
            gen.close()
        """)


def test_desk_fate_note_is_written_intact_to_the_ruling_record(tmp_path):
    _run(tmp_path, "desk close DR-20261202-001 --note-file -", f"""
        import pytest
        from test_mem_desk import cfg, desk, seed_run, seed_ruling
        from engine.desk import Desk
        monkeypatch = pytest.MonkeyPatch()
        monkeypatch.setenv("OPENCODE_SESSION_ID", "ses_primary")
        settings = cfg.__wrapped__(Path.cwd())
        gen = desk.__wrapped__(settings)
        opened = next(gen)
        try:
            seed_run(opened, run="DK-20261202-110000", refs=("B0231.1",))
            ruling = seed_ruling(opened, run="DK-20261202-110000", ref="B0231.1", outcome="settled")
        finally:
            gen.close()
        cli.config.load = lambda: settings
        assert cli.main(arguments) == 0
        checked = Desk.reader(settings["engine_store_path"])
        try:
            saved = checked.ruling_by_id(ruling["id"])
        finally:
            checked.close()
        assert saved["state"] == "answered" and saved["fate"]["note"] == {WORDS!r}
        """)


def test_desk_hand_authored_item_uses_the_same_stdin_reader(tmp_path):
    """D2 replaced `desk run --item-file` with `--from-messages`; verify oc_desk's shared stdin reader via `desk wake --file -`."""
    _run(tmp_path, "desk wake role:desk --at 2027-01-01T00:00:00Z --file -", f"""
        parsed = cli.build_parser().parse_args(arguments)
        assert cli._read_text_file_or_stdin(parsed.file) == {WORDS!r}
        """)


@pytest.mark.parametrize("form", ["--find-file -", "--find -"])
def test_program_search_saves_the_literal_question_in_its_run_record(tmp_path, form):
    _run(tmp_path, f"view {form}", f"""
        import json
        import oc_view_find as find
        os.environ["OPENCODE_SESSION_ID"] = "ses_finder"
        find.STATE = Path.cwd() / "find-state"
        find.SCRATCH = Path.cwd() / "find-scratch"
        async def start(run, **kwargs):
            return find.save_run(run, state="ready", finishedAt=find.time.time(),
                                 matches=[], index={{"programs": 0}}, none="Offline fixture")
        find.start_find = start
        try:
            cli.main(arguments)
        except SystemExit as stopped:
            assert stopped.code == 0
        records = list((find.STATE / "runs").glob("find-*.json"))
        assert len(records) == 1
        assert json.loads(records[0].read_text(encoding="utf-8"))["question"] == {WORDS!r}
        """)
