"""Prose records: memory claims, Manager Ledger curation and sub-sessions.

Each command registers its prose through oc_common.prose_flag over read_text_source, so the file form (- for
stdin) reaches the same parser destination and the same domain writer as direct argv. No live service or live
Manager state is reachable.
"""
from __future__ import annotations

import sys

import pytest

import oc_mem
import oc_session
from prose_shell_test_support import WORDS


def words_file(tmp_path):
    path = tmp_path / "words.md"
    path.write_text(WORDS + "\n", encoding="utf-8")
    return path


# ---------------------------------------------------------------- parser pairs

def test_claim_revoke_reason_and_the_search_text_flags_take_a_file(tmp_path):
    source = words_file(tmp_path)
    parser = oc_mem.build_parser()
    assert parser.parse_args(["claim", "revoke", "CLM-1", "--reason-file", str(source)]).reason == WORDS
    assert parser.parse_args(["claim", "revoke", "CLM-1", "--reason", "short"]).reason == "short"
    with pytest.raises(SystemExit):
        parser.parse_args(["claim", "revoke", "CLM-1"])
    with pytest.raises(SystemExit):
        parser.parse_args(["claim", "revoke", "CLM-1", "--reason", "x", "--reason-file", str(source)])
    args = parser.parse_args(["search", "the fix", "--exact-file", str(source), "--also-file", str(source)])
    assert args.exact == [WORDS] and args.also == [WORDS]
    assert parser.parse_args(["search", "the fix"]).question == "the fix"
    assert parser.parse_args(["search", "--question-file", str(source)]).question == WORDS
    assert parser.parse_args(["verify", "the words here"]).quotation == "the words here"
    assert parser.parse_args(["verify", "--quotation-file", str(source)]).quotation == WORDS
    with pytest.raises(SystemExit):
        parser.parse_args(["search"])
    with pytest.raises(SystemExit):
        parser.parse_args(["search", "the fix", "--question-file", str(source)])


def test_a_ledger_fate_keeps_its_meaningful_blank_and_its_bundle_name_pair(monkeypatch, tmp_path):
    seen = {}

    async def command(ctx, args):
        seen.clear()
        seen.update(vars(args))
        return 0

    monkeypatch.setattr(oc_session, "cmd_ledgers", command)
    blank = tmp_path / "blank.md"
    blank.write_text("", encoding="utf-8")
    source = words_file(tmp_path)
    monkeypatch.setattr(sys, "argv", ["oc_session.py", "ledgers", "curate", "--program", "[ap:P]",
                                      "--ids", "BR-01", "--fate-file", str(blank)])
    assert oc_session.main() == 0
    assert seen["fate"] == ""
    monkeypatch.setattr(sys, "argv", ["oc_session.py", "ledgers", "bundle", "--program", "[ap:P]",
                                      "--ids", "BR-01", "--parent", "[ap:D]",
                                      "--name-file", str(source)])
    assert oc_session.main() == 0
    assert seen["name"] == WORDS
    monkeypatch.setattr(sys, "argv", ["oc_session.py", "ledgers", "curate", "--program", "[ap:P]",
                                      "--ids", "BR-01", "--fate", "x", "--fate-file", str(source)])
    with pytest.raises(SystemExit):
        oc_session.main()


def test_a_sub_session_topic_takes_a_file(monkeypatch, tmp_path):
    seen = {}

    async def command(ctx, args):
        seen.clear()
        seen.update(vars(args))
        return 0

    monkeypatch.setattr(oc_session, "cmd_sub", command)
    source = words_file(tmp_path)
    monkeypatch.setattr(sys, "argv", ["oc_session.py", "sub", "--topic-file", str(source)])
    assert oc_session.main() == 0
    assert seen["topic"] == WORDS
    monkeypatch.setattr(sys, "argv", ["oc_session.py", "sub", "--topic", "x", "--topic-file", str(source)])
    with pytest.raises(SystemExit):
        oc_session.main()
