"""Shared list-capping and terse --help / --help-full helpers in oc_common."""
import argparse
import io

import pytest

from oc_common import cap_line, cap_list, prose_flag, short_help


# ----------------------------------------------------------------------------- cap_line / cap_list


@pytest.mark.parametrize("omitted", [0, -1, -99])
def test_cap_line_returns_none_when_nothing_omitted(omitted):
    assert cap_line(omitted) is None
    assert cap_line(omitted, noun="finished", flag="--all") is None


def test_cap_line_exact_wording():
    assert cap_line(70) == "+70 more · --all"
    assert cap_line(70, noun="finished") == "+70 more finished · --all"
    assert cap_line(70, noun="  finished  ", flag="  --all  ") == "+70 more finished · --all"
    assert cap_line(162, noun="engine watches", flag="--engine") == "+162 more engine watches · --engine"
    assert cap_line(14302, noun="return_clock heartbeats", flag="--verbose") == "+14302 more return_clock heartbeats · --verbose"
    assert cap_line(5, flag="") == "+5 more"
    assert cap_line(5, noun="turns", flag="") == "+5 more turns"


@pytest.mark.parametrize("bad", [True, False])
def test_cap_line_rejects_bool_count(bad):
    with pytest.raises(ValueError, match="bool"):
        cap_line(bad)


def test_cap_list_head_boundary_and_uncapped():
    src = ["a", "b", "c", "d", "e"]
    assert cap_list([], 10) == ([], None)
    assert cap_list([], 0, noun="finished") == ([], None)
    assert cap_list(src, 5) == (src, None)
    assert cap_list(src, 10) == (src, None)
    assert cap_list(src, None) == (src, None)

    shown, more = cap_list(src, 2, noun="programs")
    assert shown == ["a", "b"]
    assert more == "+3 more programs · --all"
    # Returned list is independent of caller's source list.
    shown.append("z")
    assert len(src) == 5


def test_cap_list_tail_keeps_newest_and_limit_zero_hides_all():
    turns = [f"turn {i}" for i in range(10)]
    shown, more = cap_list(turns, 3, tail=True, noun="turns")
    assert shown == ["turn 7", "turn 8", "turn 9"]
    assert more == "+7 more turns · --all"

    # limit=0 collapses the whole group (including tail=True — no Python [-0:] bug).
    assert cap_list(turns, 0, noun="finished") == ([], "+10 more finished · --all")
    assert cap_list(turns, 0, tail=True, noun="turns", flag="--turns 0") == ([], "+10 more turns · --turns 0")


def test_cap_list_accepts_iterables_and_rejects_bad_limits():
    shown, more = cap_list((i * 10 for i in range(6)), 2, flag="--all-programs", noun="smaller/landed")
    assert shown == [0, 10]
    assert more == "+4 more smaller/landed · --all-programs"

    for bad in (-1, -5, True, False):
        with pytest.raises(ValueError, match="limit"):
            cap_list([1, 2, 3], bad)


# ----------------------------------------------------------------------------- short_help


def test_short_help_splits_terse_help_and_full_help(capsys):
    ap = argparse.ArgumentParser(
        prog="oc_demo.py",
        description="A very long manual.\n" + ("Detailed paragraph.\n" * 40),
        epilog="Detailed epilog explaining edge cases.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--file", required=True, help="UTF-8 input file; '-' reads stdin")
    ap.add_argument("--helper", action="store_true", help="run as a helper")
    ap.add_argument("--helper-agent", metavar="AGENT", help="override helper agent")
    prose_flag(ap, "--note", help="optional note")
    assert short_help(ap, "usage: oc.sh demo --file F [--note TEXT]\n  --file F  input file") is ap

    # -h and --help print the terse synopsis + standard trailing --help-full pointer.
    for flag in ("-h", "--help"):
        with pytest.raises(SystemExit) as stopped:
            ap.parse_args([flag])
        assert stopped.value.code == 0
        out = capsys.readouterr().out
        assert out == "usage: oc.sh demo --file F [--note TEXT]\n  --file F  input file\n\nFull help: --help-full\n"

    # --help-full prints the complete argparse help (description, options, epilog) even with required args missing.
    with pytest.raises(SystemExit) as stopped:
        ap.parse_args(["--help-full"])
    assert stopped.value.code == 0
    full_out = capsys.readouterr().out
    assert full_out == ap.format_help()
    assert "A very long manual." in full_out
    assert "Detailed epilog explaining edge cases." in full_out
    assert "--help-full" in full_out
    assert "--note-file PATH" in full_out

    # Normal parsing leaves no spurious help_full attribute on Namespace.
    ns = ap.parse_args(["--file", "input.md", "--helper"])
    assert ns.file == "input.md"
    assert ns.helper is True
    assert not hasattr(ns, "help_full")


def test_short_help_preserves_custom_help_full_last_line_and_supports_early_registration(capsys):
    ap = argparse.ArgumentParser(prog="oc_early.py", description="Early-registered parser.")
    short_help(ap, "usage: oc.sh early --target ID\nSee --help-full for every option.\n")
    ap.add_argument("--target", required=True, help="target handle added after short_help")

    with pytest.raises(SystemExit) as stopped:
        ap.parse_args(["--help"])
    assert stopped.value.code == 0
    out = capsys.readouterr().out
    assert out == "usage: oc.sh early --target ID\nSee --help-full for every option.\n"
    assert out.count("--help-full") == 1

    # Full help still includes options registered AFTER short_help().
    with pytest.raises(SystemExit) as stopped:
        ap.parse_args(["--help-full"])
    assert stopped.value.code == 0
    full_out = capsys.readouterr().out
    assert "--target TARGET" in full_out
    assert "target handle added after short_help" in full_out


def test_short_help_subparsers_and_custom_streams(capsys):
    ap = argparse.ArgumentParser(prog="oc_seat.py", description="Long top-level seat manual.")
    short_help(ap, "usage: oc.sh seat {quick,wait} ...")
    sub = ap.add_subparsers(dest="cmd", required=True)

    q = sub.add_parser("quick", description="Long quick subcommand manual.")
    q.add_argument("--socket", required=True, help="worker socket")
    short_help(q, "usage: oc.sh seat quick --socket [ap:S]")

    w = sub.add_parser("wait", help="wait for a session")
    w.add_argument("sid", help="session id")

    # Top-level --help and --help-full work despite required subparsers.
    with pytest.raises(SystemExit) as stopped:
        ap.parse_args(["--help"])
    assert stopped.value.code == 0
    assert capsys.readouterr().out == "usage: oc.sh seat {quick,wait} ...\n\nFull help: --help-full\n"

    with pytest.raises(SystemExit) as stopped:
        ap.parse_args(["--help-full"])
    assert stopped.value.code == 0
    assert "Long top-level seat manual." in capsys.readouterr().out

    # Subparser with short_help gets its own split.
    with pytest.raises(SystemExit) as stopped:
        ap.parse_args(["quick", "--help"])
    assert stopped.value.code == 0
    assert capsys.readouterr().out == "usage: oc.sh seat quick --socket [ap:S]\n\nFull help: --help-full\n"

    with pytest.raises(SystemExit) as stopped:
        ap.parse_args(["quick", "--help-full"])
    assert stopped.value.code == 0
    q_full = capsys.readouterr().out
    assert "Long quick subcommand manual." in q_full
    assert "--socket SOCKET" in q_full

    # Sibling subparser without short_help keeps standard argparse help.
    with pytest.raises(SystemExit) as stopped:
        ap.parse_args(["wait", "--help"])
    assert stopped.value.code == 0
    assert "session id" in capsys.readouterr().out

    # print_help(file=buf) writes the terse synopsis to the supplied stream.
    buf = io.StringIO()
    ap.print_help(buf)
    assert buf.getvalue() == "usage: oc.sh seat {quick,wait} ...\n\nFull help: --help-full\n"


def test_short_help_works_with_add_help_false(capsys):
    ap = argparse.ArgumentParser(prog="oc_nohelp.py", description="Full text.", add_help=False)
    ap.add_argument("--flag", action="store_true", help="an option")
    short_help(ap, "usage: oc.sh nohelp [--flag]")

    with pytest.raises(SystemExit) as stopped:
        ap.parse_args(["-h"])
    assert stopped.value.code == 0
    assert capsys.readouterr().out == "usage: oc.sh nohelp [--flag]\n\nFull help: --help-full\n"

    with pytest.raises(SystemExit) as stopped:
        ap.parse_args(["--help-full"])
    assert stopped.value.code == 0
    out = capsys.readouterr().out
    assert "Full text." in out and "--flag" in out
