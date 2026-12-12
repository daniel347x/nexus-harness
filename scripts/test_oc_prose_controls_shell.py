"""The control-plane modules' prose flags: seat, relay, claude, notices, version, switchboard, delete_guard.

Every changed flag registers its prose through oc_common.prose_flag over read_text_source, so --X TEXT keeps
working while --X-file PATH (and '-' for stdin) writes the same destination. The two self-fork words whose
caller proof reads the shell call itself (quick --fork-self --title, fork --self --note) stay inline, and a test pins that
a file spelling never satisfies that proof. The shell tests run the taught command through the real launcher
and a quoted heredoc, with Dan's $58, $0.19, backtick and apostrophe; each checks the stored text through an
offline domain fixture, never a live service or Manager state.
"""
from __future__ import annotations

import io
import json
import os
import pathlib
import subprocess
import textwrap

import pytest

import claude_version
import oc_claude
import oc_claude_notices
import oc_delete_guard
import oc_relay
import oc_seat
import oc_switchboard
from prose_shell_test_support import WORDS, run_prose_command

SCRIPTS = pathlib.Path(__file__).resolve().parent


def setup_text(template: str, root) -> str:
    """Dedent a setup body and fill its two placeholders."""
    return textwrap.dedent(template).replace("«ROOT»", repr(str(root))).replace("«WORDS»", repr(WORDS))


def words_file(tmp_path):
    path = tmp_path / "words.md"
    path.write_text(WORDS + "\n", encoding="utf-8")
    return path


# ---------------------------------------------------------------- parser pairs, one form at a time

def test_seat_note_title_and_line_files_reach_the_same_destination(tmp_path):
    source = words_file(tmp_path)
    parser = oc_seat.parser()
    assert parser.parse_args(["cancel", "cc-1", "--note-file", str(source)]).note == WORDS
    assert parser.parse_args(["resolve", "cc-1", "--note-file", str(source), "--all-escalations"]).note == WORDS
    assert parser.parse_args(["fork", "--base", "sb-1", "--socket", "s", "--title-file", str(source)]).title == WORDS
    assert parser.parse_args(["dispatch", "--agent", "a", "--socket", "s", "--program", "p",
                              "--title-file", str(source)]).title == WORDS
    assert parser.parse_args(["dispatch", "--agent", "a", "--socket", "s", "--program", "p",
                              "--line-file", str(source)]).line == WORDS
    assert parser.parse_args(["fork", "--base", "sb-1", "--socket", "s", "--line-file", str(source)]).line == WORDS
    report = parser.parse_args(["report", "--receipt", "[ap:R]", "--title-file", str(source),
                                "--human-file", "h", "--report-file", "r"])
    assert report.title == WORDS
    assert parser.parse_args(["quick", "--title", "short", "--socket", "s", "--row", "R"]).title == "short"
    assert parser.parse_args(["quick", "--title-file", str(source), "--socket", "s"]).title == WORDS
    # The self-fork forms stay inline: their caller proofs match these words in the shell call itself.
    args = parser.parse_args(["quick", "--fork-self", "--forklift", "--title-file", str(source)])
    with pytest.raises(SystemExit, match="--fork-self refuses --title-file.*Nothing started"):
        args.fn(args)
    with pytest.raises(SystemExit):
        parser.parse_args(["fork", "--self", "--note-file", str(source)])
    with pytest.raises(SystemExit):
        parser.parse_args(["cancel", "cc-1", "--note", "x", "--note-file", str(source)])
    assert parser.parse_args(["report", "--report-file", "r"]).report_file == "r"


def test_quick_title_parser_keeps_defaults_inline_bytes_and_pair_exclusivity(tmp_path, monkeypatch):
    from test_oc_seat_manager_fork import NoStdin

    source = words_file(tmp_path)
    parser = oc_seat.parser()
    monkeypatch.setattr("sys.stdin", NoStdin())
    assert parser.parse_args(["quick"]).title is None
    inline = parser.parse_args(["quick", "--fork-self", "--title", "  short title  "])
    assert inline.title == "  short title  " and inline.title_from_file is False
    loaded = parser.parse_args(["quick", "--title-file=" + str(source)])
    assert loaded.title == WORDS and loaded.title_from_file is True
    for pair in (["--title", "short", "--title-file", str(source)],
                 ["--title-file", str(source), "--title", "short"]):
        with pytest.raises(SystemExit):
            parser.parse_args(["quick", *pair])


@pytest.mark.parametrize("file_first", [False, True])
def test_self_fork_title_file_reads_stdin_during_parsing_then_refuses_without_starting(monkeypatch, file_first):
    """The authorized invalid-input timing is explicit; valid inline self-forks still read no stdin."""
    reads, starts = [], []

    class Input(io.StringIO):
        def read(self, *args):
            reads.append("read during parsing")
            return super().read(*args)

    monkeypatch.setattr("sys.stdin", Input(WORDS + "\n"))
    monkeypatch.setattr(oc_seat, "start_manager_fork", lambda **kwargs: starts.append(kwargs))
    forms = ["--title-file", "-", "--fork-self"] if file_first else ["--fork-self", "--title-file", "-"]
    args = oc_seat.parser().parse_args(["quick", *forms])
    assert args.title == WORDS and reads == ["read during parsing"] and starts == []
    with pytest.raises(SystemExit, match="caller proof matches the inline title.*Nothing started"):
        args.fn(args)
    assert reads == ["read during parsing"] and starts == []


def test_self_fork_proofs_match_only_the_inline_note_words():
    words = oc_seat._shell_words
    door = oc_seat.conductor_fork_door([], "a chat message")
    assert door.matches(words('bash x/oc_seat.sh fork --self --note "a chat message"'))
    assert not door.matches(words('bash x/oc_seat.sh fork --self --note-file /tmp/note.txt'))


@pytest.mark.parametrize("kind", ["title", "note"])
@pytest.mark.parametrize("quotes", ["double", "single"])
def test_real_bash_quotes_preserve_or_refuse_the_same_caller_proof(tmp_path, kind, quotes):
    """Desk-031: expansion refuses at the existing proof; literal single quotes admit."""
    from test_oc_seat_manager_fork import one_call_manager, proof, write

    original = "Dan's $58"
    value = '"' + original + '"' if quotes == "double" else "'" + original.replace("'", "'\\''") + "'"
    tail = f"quick --fork-self --title {value}" if kind == "title" else f"fork --self --note {value}"
    command = "oc.sh seat " + tail
    # Only capture Bash's argv. No fork, host request or agent session is started.
    capture = 'function oc.sh() { printf "%s\\0" "$@"; }\n' + command
    shell = subprocess.run(["bash", "-c", capture], capture_output=True, timeout=10, check=True)
    argv = shell.stdout.decode().split("\0")[:-1]
    args = oc_seat.parser().parse_args(argv[1:])
    received = args.title if kind == "title" else args.note
    assert received == (original if quotes == "single" else "Dan's 8")
    path = write(tmp_path / "caller.jsonl", one_call_manager((command, "toolu_quotes")))
    door = None if kind == "title" else oc_seat.conductor_fork_door([], received)
    if quotes == "single":
        assert proof(path, received if kind == "title" else "", door=door) == (
            "call-entry-1", "toolu_quotes", True)
    else:
        with pytest.raises(SystemExit, match="Nothing started"):
            proof(path, received if kind == "title" else "", door=door)


def test_claude_prompt_files_keep_existing_outer_whitespace(tmp_path, monkeypatch):
    source = tmp_path / "prompt.md"
    original = "  " + WORDS + "\n\n  "
    source.write_text(original, encoding="utf-8")
    seen = []
    monkeypatch.setattr(oc_claude, "follow_up", lambda sid, text, **kwargs:
                        seen.append(text) or {"execution_id": sid})
    assert oc_claude.main(["follow-up", "cc-fixture", "--prompt-file", str(source), "--no-wait"]) == 0
    assert seen == [original]


def test_relay_then_and_ordered_reasons_take_files_in_order(tmp_path):
    source = words_file(tmp_path)
    parser = oc_relay.parser()
    start = parser.parse_args(["start", "--series", "S", "--program", "[ap:P]", "--agent", "a",
                               "--audit", "[ap:A]", "--then-file", str(source)])
    assert start.then == WORDS
    with pytest.raises(SystemExit):
        parser.parse_args(["start", "--series", "S", "--program", "[ap:P]", "--agent", "a",
                           "--audit", "[ap:A]", "--then", "x", "--then-file", str(source)])
    args = parser.parse_args(["resume", "--series", "S", "--reopen", "P1", "--check", "[ap:C]",
                              "--step-up", "P2", "--step-up-reason-file", str(source)])
    assert args.orders == [("--reopen", "P1"), ("--check", "[ap:C]"),
                           ("--step-up", "P2"), ("--step-up-reason-file", WORDS)]
    assert oc_relay.checked_orders(args.orders, {"P1"}, set(), {"P2"}) == [
        {"flag": "--reopen", "piece": "P1", "check": "[ap:C]"},
        {"flag": "--step-up", "piece": "P2", "reason": WORDS},
    ]
    mixed = parser.parse_args(["resume", "--series", "S", "--reopen", "P1", "--check", "[ap:C]",
                               "--step-up-reason", "short", "--step-up", "P2",
                               "--step-up-reason-file", str(source)])
    assert mixed.orders == [("--reopen", "P1"), ("--check", "[ap:C]"), ("--step-up-reason", "short"),
                            ("--step-up", "P2"), ("--step-up-reason-file", WORDS)]


def test_claude_prompt_note_and_system_prompt_pairs(monkeypatch, tmp_path):
    source = words_file(tmp_path)
    seen = {}
    monkeypatch.setattr(oc_claude, "claude_launch_choice",
                        lambda **kw: {"model": "claude-haiku-5-5", "effort": "low"})
    monkeypatch.setattr(oc_claude, "start", lambda **kw: seen.update(kw) or {
        "execution_id": "cc-x", "message_uuid": "m", "acknowledged": True})
    assert oc_claude.main(["start", "--role", "worker", "--cwd", str(tmp_path), "--prompt-file", str(source),
                           "--system-prompt-file", str(source), "--no-wait"]) == 0
    assert seen["prompt"] == WORDS + "\n" and seen["system_prompt"] == WORDS + "\n"
    monkeypatch.setattr(oc_claude, "follow_up", lambda eid, prompt, **kw: seen.update(prompt=prompt) or {
        "execution_id": eid, "message_uuid": "m", "acknowledged": True})
    assert oc_claude.main(["follow-up", "cc-x", "--prompt-file", str(source), "--no-wait"]) == 0
    assert seen["prompt"] == WORDS + "\n"
    monkeypatch.setattr(oc_claude, "cancel", lambda eid, note, **kw: seen.update(note=note) or {})
    assert oc_claude.main(["cancel", "cc-x", "--note-file", str(source)]) == 0
    assert seen["note"] == WORDS
    monkeypatch.setattr(oc_claude, "resolve", lambda eid, **kw: seen.update(kw) or [])
    assert oc_claude.main(["resolve", "cc-x", "--note-file", str(source), "--all-escalations"]) == 0
    assert seen["note"] == WORDS
    with pytest.raises(SystemExit):
        oc_claude.main(["cancel", "cc-x", "--note", "x", "--note-file", str(source)])


def test_notices_version_switchboard_and_delete_guard_pairs(monkeypatch, tmp_path):
    source = words_file(tmp_path)
    seen = {}

    class Client:
        def __init__(self, *a, **k):
            pass

    monkeypatch.setattr(oc_claude_notices, "Client", Client)
    monkeypatch.setattr(oc_claude_notices, "required_call", lambda client, method, **params: seen.update(params) or {
        "record": {"episode_id": params.get("episode"), "status": "deferred_by_operator",
                   "message_uuid": "m"}})
    assert oc_claude_notices.main(["defer", "123", "--authority-file", str(source)]) == 0
    assert seen["authority"] == WORDS

    assert claude_version.build_parser().parse_args(["mark-good", "2.1.300", "--note-file",
                                                     str(source)]).note == WORDS

    class Board:
        def __init__(self):
            pass

        @classmethod
        def open(cls):
            return cls()

        def off(self, by=None, why=None, program=None):
            seen.update(why=why)
            return {"off": True, "program": program, "opted_in": False, "waiting": []}

        def cancel(self, ident, by=None, why=None):
            seen.update(why=why)
            return {"label": ident, "state": "cancelled"}

    import engine.switchboard
    monkeypatch.setattr(engine.switchboard, "Switchboard", Board)
    assert oc_switchboard.main(["off", "--why-file", str(source)]) == 0
    assert seen["why"] == WORDS
    assert oc_switchboard.main(["cancel", "7", "--why-file", str(source)]) == 0
    assert seen["why"] == WORDS

    monkeypatch.setenv("DELETE_GUARD_STATE_DIR", str(tmp_path / "guard"))
    assert oc_delete_guard.main(["mode", "enforce", "--by-file", str(source)]) == 0
    record = json.loads((tmp_path / "guard" / "mode.json").read_text(encoding="utf-8"))
    assert record["by"] == WORDS


# ---------------------------------------------------------------- through the real launcher and a quoted heredoc

@pytest.mark.parametrize("source", ["file", "stdin"])
@pytest.mark.parametrize("fork_self", [False, True])
def test_the_launcher_keeps_ordinary_quick_title_files_but_refuses_self_fork_files(tmp_path, source, fork_self):
    """Desk-034: the common title funnel is for ordinary starts, never a new self-fork proof."""
    words_file(tmp_path)
    setup = setup_text(
        """
        import oc_seat_posture
        starts = []
        def no_live_call(*args, **kwargs):
            raise AssertionError("the offline title test reached a live adapter")
        def start(**kwargs):
            starts.append(kwargs)
            return "ses_offline_title"
        cli.Workflowy = cli.WorkflowyHTTP = no_live_call
        cli.start_manager_fork = cli.start_quick_fork = no_live_call
        cli.start_quick = start
        cli.seal_warning = lambda *args: None
        oc_seat_posture.posture_lines = lambda *args, **kwargs: []
        """, tmp_path)
    if fork_self:
        setup += textwrap.dedent(
            """
            try:
                cli.main()
            except SystemExit as stopped:
                message = str(stopped)
                assert "--fork-self refuses --title-file" in message, message
                assert "caller proof matches the inline title" in message, message
                assert "single-quoted" in message and "Nothing started" in message, message
            else:
                raise AssertionError("the self-fork file form was not refused")
            assert starts == [], starts
            """)
        arguments = "seat quick --fork-self"
    else:
        setup += setup_text(
            """
            assert cli.main() == 0, "the ordinary quick start exited non-zero"
            assert len(starts) == 1 and starts[0]["title"] == «WORDS», starts
            assert starts[0]["agent"] == "quick-offline" and starts[0]["socket"] == "[ap:SOCKET]", starts
            """, tmp_path)
        arguments = ("seat quick --agent quick-offline --socket '[ap:SOCKET]' --program '[ap:PROG]' "
                     "--model openai/gpt-6.1-sol --no-map --no-wait")
    arguments += " --title-file " + ("words.md" if source == "file" else "-")
    run_prose_command(tmp_path, arguments, setup)


def test_the_launcher_keeps_dans_words_in_a_seat_cancel_note(tmp_path):
    setup = setup_text(
        """
        import oc_claude
        seen = {}
        def cancel(sid, note, **kwargs):
            seen["note"] = note
            return {"execution_id": sid, "actions": []}
        oc_claude.cancel = cancel
        assert cli.main() == 0, "cancel exited non-zero"
        assert seen["note"] == «WORDS», seen
        """, tmp_path)
    run_prose_command(tmp_path, "seat cancel cc-11111111 --note-file -", setup)


def test_the_launcher_keeps_dans_words_in_the_report_title_and_files(tmp_path):
    (tmp_path / "human.txt").write_text("  " + WORDS + "  \n", encoding="utf-8")
    (tmp_path / "report.txt").write_text(WORDS + "\n", encoding="utf-8")
    (tmp_path / "report.json").write_text(json.dumps({
        "fork_session": "ses_reportprose1", "manager_session_num": 219,
        "manager_session_id": "ses_managerprose1", "fork_kind": "quick_fork",
        "route_kind": "done", "receipt_ap": "[ap:RCPT]",
        "programs": [{"disposition": "none", "program_ap": None, "note": "the fork did it itself"}],
    }), encoding="utf-8")
    setup = setup_text(
        """
        import json
        calls = []
        class Wf:
            async def __aenter__(self):
                return self
            async def __aexit__(self, *exc):
                pass
            async def call(self, family, verb, params):
                calls.append((verb, params))
                if verb == "point.capture":
                    return json.dumps({"success": True, "detail": {"ap_id": "[ap:HUMAN1]"}})
                return json.dumps({"success": True})
        cli.WorkflowyHTTP = lambda: Wf()
        cli.launched_conductors = lambda fork: ([], None)
        assert cli.main() == 0, "report exited non-zero"
        capture = next(params for verb, params in calls if verb == "point.capture")
        assert capture["name"] == "🗣️ For the human · " + «WORDS», capture
        assert capture["content"].startswith("  " + «WORDS» + "  "), capture
        appended = next(params for verb, params in calls if verb == "append_note")
        assert «WORDS» in appended["text"], appended
        """, tmp_path)
    run_prose_command(tmp_path, "seat report --receipt '[ap:RCPT]' --title-file - "
                                "--human-file human.txt --report-json report.json --report-file report.txt", setup)


def test_the_launcher_keeps_dans_words_in_the_relay_then(tmp_path):
    setup = setup_text(
        """
        seen = {}
        def start(args):
            seen["then"] = args.then
            return 0
        cli.start = start
        assert cli.main() == 0, "relay exited non-zero"
        assert seen["then"] == «WORDS», seen
        """, tmp_path)
    run_prose_command(tmp_path, "relay start --series S --program '[ap:P]' --agent quick-x "
                                "--audit '[ap:A]' --then-file -", setup)


def test_the_launcher_keeps_dans_words_in_an_ordered_step_up_reason(tmp_path):
    setup = setup_text(
        """
        seen = {}
        def resume(args):
            seen["orders"] = args.orders
            return 0
        cli.resume = resume
        assert cli.main() == 0, "relay exited non-zero"
        assert seen["orders"][-1] == ("--step-up-reason-file", «WORDS»), seen
        """, tmp_path)
    run_prose_command(tmp_path, "relay resume --series S --step-up P1 --step-up-reason-file -", setup)


def test_the_launcher_keeps_dans_words_in_a_claude_follow_up(tmp_path):
    setup = setup_text(
        """
        import test_oc_claude as T
        host = T.FakeHost(Path(«ROOT»), T.live(last_input_uuid="m"))
        cli.connect = lambda *args, **kwargs: host
        cli.load_settings = lambda *args, **kwargs: T.S()
        assert cli.main() == 0, "follow-up exited non-zero"
        assert host.sent == [«WORDS» + chr(10)], host.sent
        """, tmp_path)
    run_prose_command(tmp_path, "claude follow-up cc-00000000-0000-0000-0000-000000000001 "
                                "--prompt-file - --no-wait", setup)


def test_the_launcher_keeps_dans_words_in_a_notice_authority(tmp_path):
    setup = setup_text(
        """
        seen = {}
        class Client:
            def __init__(self, *args, **kwargs):
                pass
        cli.Client = Client
        def required_call(client, method, **params):
            seen.update(params)
            return {"record": {"episode_id": params.get("episode"), "status": "deferred_by_operator",
                               "message_uuid": "m"}}
        cli.required_call = required_call
        assert cli.main() == 0, "notices exited non-zero"
        assert seen["authority"] == «WORDS», seen
        """, tmp_path)
    run_prose_command(tmp_path, "claude_notices defer 123 --authority-file -", setup)


def test_the_launcher_keeps_dans_words_in_the_switchboard_why(tmp_path):
    setup = setup_text(
        """
        seen = {}
        import engine.switchboard
        class Board:
            def __init__(self):
                pass
            @classmethod
            def open(cls):
                return cls()
            def off(self, by=None, why=None, program=None):
                seen["why"] = why
                return {"off": True, "program": program, "opted_in": False, "waiting": []}
        engine.switchboard.Switchboard = Board
        assert cli.main() == 0, "switchboard exited non-zero"
        assert seen["why"] == «WORDS», seen
        """, tmp_path)
    run_prose_command(tmp_path, "switchboard off --why-file -", setup)


def test_the_launcher_keeps_dans_words_in_the_delete_guard_stamp(tmp_path):
    setup = setup_text(
        """
        import json, os
        os.environ["DELETE_GUARD_STATE_DIR"] = «ROOT» + "/guard"
        assert cli.main() == 0, "delete_guard exited non-zero"
        record = json.load(open(«ROOT» + "/guard/mode.json", encoding="utf-8"))
        assert record["by"] == «WORDS», record
        """, tmp_path)
    run_prose_command(tmp_path, "delete_guard mode enforce --by-file -", setup)


def test_the_real_version_script_keeps_dans_words_in_the_known_good_note(tmp_path):
    home = tmp_path / "home"
    binary = home / ".local/share/claude/versions/2.1.300"
    binary.parent.mkdir(parents=True)
    binary.write_text("fixture", encoding="utf-8")
    env = {**os.environ, "HOME": str(home), "PYTHONDONTWRITEBYTECODE": "1"}
    command = (f"bash {SCRIPTS / 'claude_version.sh'} mark-good 2.1.300 --note-file - "
               f"<<'PROSE_EOF'\n{WORDS}\nPROSE_EOF\n")
    result = subprocess.run(["bash", "-c", command], cwd=tmp_path, env=env, text=True,
                            capture_output=True, timeout=60)
    assert result.returncode == 0, (result.stdout, result.stderr)
    record = json.loads((home / ".local/state/opencode-companion/claude-code-known-good.json").read_text(
        encoding="utf-8"))
    assert record["good"][-1]["note"] == WORDS
