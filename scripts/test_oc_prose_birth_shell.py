"""Prose flags of the card, quick, launch and allocator CLIs survive a real Bash launcher.

Each test runs the actual oc.sh through bash -c with a quoted heredoc. The fixture imports
the selected CLI as cli in a private OC_PY driver, installs its offline Workflowy (or the
real domain writer over one) and checks the stored text, never just the parsed argument.
"""
import shlex
import asyncio
import subprocess
import textwrap

import pytest

from prose_shell_test_support import WORDS, run_prose_command


def quoted(path):
    return shlex.quote(str(path))


def test_card_purpose_file_takes_stdin_literally(tmp_path):
    setup = textwrap.dedent(f"""
        from pathlib import Path
        import test_program_cards as fixtures

        cards = fixtures.store(Path.cwd())
        wf = fixtures.Workflowy()

        class Context:
            async def __aenter__(self):
                return wf
            async def __aexit__(self, *args):
                pass

        cli.WorkflowyHTTP = Context
        cli.ProgramCards = lambda: cards
        assert cli.main() == 0, 'the card command failed'
        card = cards.load(fixtures.ROOT)
        assert card and card['purpose']['text'] == {WORDS!r}, card
        assert {WORDS!r} in wf.children[0]['note'], wf.children[0]['note']
    """)
    run_prose_command(tmp_path, 'card "[ap:ABC123]" --purpose-file -', setup)


@pytest.mark.parametrize("stdin_field", ["purpose", "job"])
def test_quick_purpose_stdin_and_title_authority_files(tmp_path, stdin_field):
    job = tmp_path / "job.md"
    job.write_text("## Task\nDo it.\n", encoding="utf-8")
    title = tmp_path / "title.md"
    authority = tmp_path / "authority.md"
    purpose = tmp_path / "purpose.md"
    setup = textwrap.dedent(f"""
        import io
        import json
        import os
        from contextlib import redirect_stdout
        from pathlib import Path

        Path({str(title)!r}).write_text({WORDS!r}, encoding='utf-8')
        Path({str(authority)!r}).write_text({WORDS!r}, encoding='utf-8')
        Path({str(purpose)!r}).write_text({WORDS!r}, encoding='utf-8')
        Path('history.json').write_text(json.dumps({{'library_dir': str(Path.cwd() / 'library'),
                                                      'lock_dir': str(Path.cwd() / 'locks')}}), encoding='utf-8')
        os.environ['OC_SESSION_HISTORY_CONFIG'] = str(Path('history.json').resolve())

        async def check(args, job_text):
            assert job_text == ({WORDS!r} if {stdin_field!r} == "job" else "## Task\\nDo it.")
            return {{'parent': {{'uuid': 'parent-uuid'}}, 'maps': [], 'skyview': None}}

        cli.check = check
        cli.check_runtimes = lambda *args, **kwargs: None
        cli.load_config = lambda: {{}}
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli.main()
        out = buf.getvalue()
        assert code == 0, out
        assert 'QUICK PROGRAM · ' + {WORDS!r} in out, out
        assert 'authority: ' + json.dumps({WORDS!r}) in out, out
    """)
    job_source = "-" if stdin_field == "job" else quoted(job)
    purpose_source = "-" if stdin_field == "purpose" else quoted(purpose)
    arguments = (f'quick --parent "[ap:DOCK01]" --title-file {quoted(title)} --job {job_source} '
                  f'--route fresh --row IMPL.primary --authority-file {quoted(authority)} '
                  f'--purpose-file {purpose_source} --no-map --dry-run')
    run_prose_command(tmp_path, arguments, setup)


def test_launch_authority_and_name_files_reach_the_registry_row(tmp_path):
    authority = tmp_path / "authority.md"
    name = tmp_path / "name.md"
    setup = textwrap.dedent(f"""
        import io
        import json
        from contextlib import redirect_stdout
        from pathlib import Path

        Path({str(authority)!r}).write_text({WORDS!r}, encoding='utf-8')
        Path({str(name)!r}).write_text('literal launch', encoding='utf-8')
        import oc_common
        import test_oc_launch_handoff_facts as fixtures

        wf = fixtures.FakeWorkflowy(fixtures.root_note())
        cli.Workflowy = lambda: wf
        oc_common.Workflowy = lambda: wf
        cli.oc_sessions = lambda: []
        cli.oc_status = lambda: (True, {{}})
        cli.claude_records = lambda *args, **kwargs: (None, {{}}, None)
        composed = []
        real_row = cli.compose_row
        def capture(number, entry_action, human_present, authority, briefs, indent):
            row = real_row(number, entry_action, human_present, authority, briefs, indent)
            composed.append((authority, row))
            return row
        cli.compose_row = capture
        buf = io.StringIO()
        try:
            with redirect_stdout(buf):
                cli.main()
        except SystemExit as exit:
            assert exit.code == 0, (exit.code, buf.getvalue())
        out = buf.getvalue()
        assert composed and composed[0][0] == {WORDS!r}, composed
        assert 'authority: ' + json.dumps({WORDS!r}) in composed[0][1], composed
        assert '[ap:PROG01]-002 · literal launch' in out, out
    """)
    arguments = (f'launch "[ap:PROG01]" --resume --model openai/gpt-6.1-sol --variant high '
                 f'--authority-file {quoted(authority)} --name-file {quoted(name)} --dry-run --force')
    run_prose_command(tmp_path, arguments, setup)


def test_allocator_note_file_takes_stdin_literally(tmp_path):
    setup = textwrap.dedent(f"""
        from engine.room import Room
        import test_oc_allocator_queue as fixtures

        page = fixtures.Mirror()
        cli.WorkflowyHTTP = lambda: page
        assert cli.main() == 0, 'the allocator command failed'
        room = Room.open()
        try:
            entry = next(e for e in room.allocator_queue()["data"]["items"]
                         if e["program"] == "[ap:MDQ6N8]")
        finally:
            room.store.close()
        assert entry["note"] == {WORDS!r}, entry
        assert any({WORDS!r} in note for _, note in page.notes), page.notes
    """)
    run_prose_command(
        tmp_path, 'allocator_queue --page "[ap:SCRTCH]" set "[ap:MDQ6N8]" --note-file -', setup)


def test_allocator_printed_heredoc_hint_is_valid_bash(capsys):
    import oc_allocator_queue as queue
    from test_oc_allocator_queue import Mirror

    asyncio.run(queue.lifecycle(Mirror(), "[ap:NEWONE]", ensure=True, words="new program", page="[ap:SCRTCH]"))
    warning = capsys.readouterr().err
    command = warning[warning.index("oc.sh allocator_queue"):]
    checked = subprocess.run(["bash", "-n"], input=command + "\n" + WORDS + "\nEOF\n",
                             text=True, capture_output=True, timeout=10)
    assert checked.returncode == 0, checked.stderr
