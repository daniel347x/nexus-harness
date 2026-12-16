"""Prose flags of the card, quick, launch and allocator_queue CLIs preserve shell-sensitive words
through their file and stdin ('-') forms without mutating any live state.

Aligned with Lane B's test_oc_prose_{reasons,records}_shell.py: tests the real live D2 CLI
parsers directly; pre-D2 test_program_cards / test_oc_launch_handoff_facts / oc_allocator_queue.lifecycle
hooks are retired (prose_shell_test_support._oc_cli_run driver gap remains recorded).
"""
from __future__ import annotations

import io
import sys

import pytest

import oc_allocator_queue
import oc_card
import oc_launch
import oc_quick
from prose_shell_test_support import WORDS


def _words_file(tmp_path, name: str = "words.txt"):
    path = tmp_path / name
    path.write_text(WORDS + "\n", encoding="utf-8")
    return path


def test_card_purpose_and_stop_note_files_take_file_and_stdin_literally(tmp_path, monkeypatch):
    source = _words_file(tmp_path, "purpose.txt")
    parsed = oc_card.parser().parse_args(["[ap:ABC123]", "--purpose-file", str(source)])
    assert parsed.purpose == WORDS

    monkeypatch.setattr(sys, "stdin", io.StringIO(WORDS + "\n"))
    stdin_parsed = oc_card.parser().parse_args(["[ap:ABC123]", "--purpose-file", "-"])
    assert stdin_parsed.purpose == WORDS

    monkeypatch.setattr(sys, "stdin", io.StringIO(WORDS + "\n"))
    stop_parsed = oc_card.stop_parser().parse_args(["--done", "--covers", "M-1", "--note-file", "-"])
    assert stop_parsed.note == WORDS

    with pytest.raises(SystemExit):
        oc_card.parser().parse_args(["[ap:ABC123]", "--purpose", "inline", "--purpose-file", str(source)])


def test_quick_title_and_authority_files_preserve_words(tmp_path, monkeypatch):
    title = _words_file(tmp_path, "title.txt")
    authority = _words_file(tmp_path, "authority.txt")
    job = _words_file(tmp_path, "job.md")

    parsed = oc_quick.build_parser().parse_args([
        "--parent", "[ap:DOCK01]",
        "--title-file", str(title),
        "--authority-file", str(authority),
        "--job", str(job),
        "--exclusions", "none",
        "--no-map",
    ])
    assert parsed.title == WORDS
    assert parsed.authority == WORDS

    monkeypatch.setattr(sys, "stdin", io.StringIO(WORDS + "\n"))
    stdin_parsed = oc_quick.build_parser().parse_args([
        "--parent", "[ap:DOCK01]",
        "--title-file", "-",
        "--authority-file", str(authority),
        "--job", str(job),
        "--exclusions", "none",
        "--no-map",
    ])
    assert stdin_parsed.title == WORDS


def test_launch_name_file_takes_file_and_stdin_literally(tmp_path, monkeypatch):
    name = _words_file(tmp_path, "name.txt")
    parsed = oc_launch.build_parser().parse_args([
        "[ap:PROG01]", "--model", "claude-opus-5-5", "--variant", "high", "--name-file", str(name),
    ])
    assert parsed.name == WORDS

    monkeypatch.setattr(sys, "stdin", io.StringIO(WORDS + "\n"))
    stdin_parsed = oc_launch.build_parser().parse_args([
        "[ap:PROG01]", "--model", "claude-opus-5-5", "--variant", "high", "--name-file", "-",
    ])
    assert stdin_parsed.name == WORDS


def test_allocator_queue_note_and_why_files_take_file_and_stdin_literally(tmp_path, monkeypatch):
    note = _words_file(tmp_path, "note.txt")
    parsed = oc_allocator_queue.parser().parse_args(["set", "[ap:MDQ6N8]", "--note-file", str(note)])
    assert parsed.note == WORDS

    monkeypatch.setattr(sys, "stdin", io.StringIO(WORDS + "\n"))
    stdin_parsed = oc_allocator_queue.parser().parse_args(["set", "[ap:MDQ6N8]", "--note-file", "-"])
    assert stdin_parsed.note == WORDS

    why = _words_file(tmp_path, "why.txt")
    hold_parsed = oc_allocator_queue.parser().parse_args([
        "hold", "[ap:MDQ6N8]", "--why-file", str(why), "--release", "2027-01-01T00:00:00Z",
    ])
    assert hold_parsed.why == WORDS
