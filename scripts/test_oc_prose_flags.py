"""The one prose flag registration and literal file/stdin reader."""
import argparse
import io

import pytest

from oc_common import prose_flag, read_text_source


WORDS = "Dan's $58 and $0.19 stay literal; `printf unexpected` stays text."


def test_prose_pair_preserves_defaults_required_inputs_and_file_aliases(tmp_path):
    source = tmp_path / "words.md"
    source.write_text("\ufeff" + WORDS + "\n", encoding="utf-8")
    parser = argparse.ArgumentParser()
    prose_flag(parser, "--note", default="short default")
    prose_flag(parser, "--text", required=True, file_flags=("--text-file", "--file"))
    assert parser.parse_args(["--file", str(source)]).text == WORDS
    assert parser.parse_args(["--text", "short"]).note == "short default"
    assert parser.parse_args(["--note-file", str(source), "--text", "short"]).note == WORDS
    with pytest.raises(SystemExit):
        parser.parse_args([])
    with pytest.raises(SystemExit):
        parser.parse_args(["--text", "short", "--file", str(source)])


def test_repeatable_file_form_and_existing_cross_field_groups(tmp_path):
    source = tmp_path / "words.md"
    source.write_text(WORDS, encoding="utf-8")
    parser = argparse.ArgumentParser()
    prose_flag(parser, "--owed", action="append")
    part = parser.add_mutually_exclusive_group()
    prose_flag(parser, "--purpose", group=part)
    prose_flag(parser, "--result", group=part)
    args = parser.parse_args(["--owed-file", str(source), "--owed-file", str(source),
                              "--purpose-file", str(source)])
    assert args.owed == [WORDS, WORDS] and args.purpose == WORDS and args.result is None
    with pytest.raises(SystemExit):
        parser.parse_args(["--purpose-file", str(source), "--result", "short"])


@pytest.mark.parametrize("binary", [False, True])
def test_reader_handles_real_and_text_only_stdin(monkeypatch, binary):
    stream = io.TextIOWrapper(io.BytesIO((WORDS + "\n").encode())) if binary else io.StringIO(WORDS + "\n")
    monkeypatch.setattr("sys.stdin", stream)
    assert read_text_source("-") == WORDS


def test_reader_keeps_question_whitespace_when_its_owner_normalizes_it(tmp_path):
    source = tmp_path / "question.md"
    source.write_bytes(("  " + WORDS + "\r\n").encode())
    parser = argparse.ArgumentParser()
    prose_flag(parser, "--hint", strip=False)
    assert parser.parse_args(["--hint-file", str(source)]).hint == "  " + WORDS + "\n"


@pytest.mark.parametrize("contents", ["", " \n"])
def test_empty_file_is_refused_before_the_command_runs(tmp_path, contents, capsys):
    source = tmp_path / "empty.md"
    source.write_text(contents, encoding="utf-8")
    parser = argparse.ArgumentParser()
    prose_flag(parser, "--note")
    with pytest.raises(SystemExit) as stopped:
        parser.parse_args(["--note-file", str(source)])
    assert stopped.value.code == 2 and "empty" in capsys.readouterr().err


def test_missing_file_names_the_input(tmp_path):
    with pytest.raises(SystemExit, match="not found"):
        read_text_source(str(tmp_path / "missing.md"))


def test_a_meaningful_blank_value_keeps_its_existing_grammar(tmp_path):
    source = tmp_path / "blank.md"
    source.write_text("", encoding="utf-8")
    parser = argparse.ArgumentParser()
    prose_flag(parser, "--fate", allow_empty=True)
    assert parser.parse_args(["--fate-file", str(source)]).fate == ""


def test_existing_positional_prose_gets_the_same_file_funnel(tmp_path):
    source = tmp_path / "quotation.md"
    source.write_text(WORDS, encoding="utf-8")
    parser = argparse.ArgumentParser()
    prose_flag(parser, "quotation", required=True)
    assert parser.parse_args(["short"]).quotation == "short"
    assert parser.parse_args(["--quotation-file", str(source)]).quotation == WORDS
    with pytest.raises(SystemExit):
        parser.parse_args([])
    with pytest.raises(SystemExit):
        parser.parse_args(["short", "--quotation-file", str(source)])
