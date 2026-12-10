"""Taught message commands cross Bash and retain their text in real offline stores."""
import pytest

from prose_shell_test_support import WORDS, run_prose_command


@pytest.mark.parametrize("verb, flags, field", [
    ("hold", "--text-file - --recommends-file advice.md", "summary"),
    ("finding", "--text-file - --recommends-file advice.md", "summary"),
    ("done", "--note-file -", "note"),
    ("reply", "--file -", "note"),
    ("rule", "--text-file -", "note"),
])
def test_inbox_taught_forms_store_every_shell_sensitive_character(tmp_path, verb, flags, field):
    identity = "shell-finding" if verb == "finding" else "1"
    run_prose_command(tmp_path, f"inbox_agent {verb} {identity} {flags}", f"""
        import pytest
        from test_oc_inbox_agent import use_seats, seated, message
        words = {WORDS!r}
        monkeypatch = pytest.MonkeyPatch()
        seats, backend = use_seats(monkeypatch)
        seated(seats)
        cli.STATE_DIR = Path.cwd() / "inbox"
        message(cli.STATE_DIR)
        Path("advice.md").write_text(words, encoding="utf-8")
        sent = []
        def send(argv):
            sent.append(Path(argv[argv.index("--file") + 1]).read_text(encoding="utf-8"))
            return 0, "offline delivery"
        cli.steer = send
        assert cli.main(arguments) == 0
        state = cli.load()
        item = state["items"][str(state["findings"]["shell-finding"]["n"])] if {verb!r} == "finding" else state["items"]["1"]
        assert item[{field!r}].strip() == words
        if {verb!r} in ("hold", "finding"):
            assert item["recommends"] == words
        if sent:
            assert sent[0].strip() == words
        """)


def test_html_brief_stores_the_literal_heredoc_in_its_report_page(tmp_path):
    run_prose_command(tmp_path, "html open --about '[ap:SUBJ01]' --name Report --trigger stop --brief-file -", f"""
        import pytest
        import oc_common
        from test_oc_html import world, note
        monkeypatch = pytest.MonkeyPatch()
        fixture = world.__wrapped__(Path.cwd(), monkeypatch)
        class Context:
            async def __aenter__(self):
                return fixture["tree"]
            async def __aexit__(self, *args):
                pass
        oc_common.WorkflowyHTTP = Context
        assert cli.main(arguments) == 0
        assert {WORDS!r} in note(fixture, "[ap:RPT001]")
        """)


def test_desk_fate_note_is_written_intact_to_the_ruling_record(tmp_path):
    run_prose_command(tmp_path, "desk close DR-20261202-001 --note-file -", f"""
        import pytest
        from test_mem_desk import cfg, caller, go_live, seed_run, seed_ruling
        from engine.desk import Desk
        monkeypatch = pytest.MonkeyPatch()
        settings = cfg.__wrapped__(Path.cwd())
        opened = Desk.open(settings["engine_store_path"])
        go_live(opened)
        seed_run(opened, run="DK-20261202-110000", refs=("B0231.1",))
        ruling = seed_ruling(opened, run="DK-20261202-110000", ref="B0231.1", outcome="settled")
        opened.close()
        cli.config.load = lambda: settings
        cli.seats.caller_details = caller()
        cli.seats.caller_category = lambda: "terminal"
        assert cli.main(arguments) == 0
        checked = Desk.open(settings["engine_store_path"])
        saved = checked.ruling_by_id(ruling["id"])
        checked.close()
        assert saved["state"] == "answered" and saved["fate"]["note"] == {WORDS!r}
        """)


def test_desk_hand_authored_item_uses_the_same_stdin_reader(tmp_path):
    run_prose_command(tmp_path, "desk run --item-file - --program '[ap:PROGAA]' --dry-run", f"""
        batch = cli.load_batch(cli.build_parser().parse_args(arguments))
        assert batch["items"][0]["text"].strip() == {WORDS!r}
        """)


@pytest.mark.parametrize("form", ["--find-file -", "--find -"])
def test_program_search_saves_the_literal_question_in_its_run_record(tmp_path, form):
    run_prose_command(tmp_path, f"view {form}", f"""
        import json
        import oc_view_find as find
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
