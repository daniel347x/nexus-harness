"""Targeted pure tests; no provider, OpenCode service, daemon or Workflowy writes."""
import json

import pytest

from runon_detector import RunOnDetector, main, protected_mask


@pytest.fixture
def detector():
    common = "old byte assertion failure scheduled desktop overnight delegation shared file still to verify pass word less before final commit after integration went clean normal readable prose a at".split()
    known = common + ["passwordless", "nevertheless", "filesystem", "integration"]
    return RunOnDetector(known, common)


def test_legacy_thresholds_and_offsets(detector):
    text = ("oldbyteassertionfailure scheduleddesktop overnightdelegation stilltoverify " * 5).strip()
    score = detector.score(text)
    assert score.h1 and score.h2 and score.h3
    assert score.space_per_letter == text.count(" ") / sum(map(str.isalpha, text))
    assert all(text[item.start:item.end] == item.text for item in score.runs)
    assert score.runs[0].segments == ("old", "byte", "assertion", "failure")


def test_minimum_letters_and_six_word_limit(detector):
    assert not detector.score("oldbyteassertionfailure scheduleddesktop").h1
    assert detector._segment("oldbyteassertionfailure")
    assert not detector._segment("oldbyteassertionfailureoldbyteassertionfailure")


def test_vocabulary_is_frozen_and_rare_compounds_are_known():
    counts = {"pass": 20, "word": 20, "less": 20, "passwordless": 1}
    detector = RunOnDetector.from_counts(counts)
    counts["passwordless"] = 100
    assert not detector._segment("passwordless")
    assert "passwordless" not in detector.common
    with pytest.raises(ValueError):
        RunOnDetector(["camelCase"])
    with pytest.raises(ValueError):
        RunOnDetector.from_counts({"word": True})
    with pytest.raises(ValueError):
        RunOnDetector.from_counts({"word": 20}, minimum_count=True)
    with pytest.raises(ValueError):
        RunOnDetector(["one"], ["two"])
    snapshot = {"known_tokens": list(counts), "common_word_counts": {"pass": 20, "word": 20, "less": 20}}
    assert RunOnDetector.from_snapshot(snapshot).known == detector.known
    with pytest.raises(ValueError):
        RunOnDetector.from_snapshot({"known_tokens": ["word"], "common_word_counts": {"word": 19}})


def test_legacy_ascii_case_and_non_ascii_offsets(detector):
    text = "İ " + "Oldbyteassertionfailure Scheduleddesktop " * 20
    result = detector.detect(text)
    assert result.legacy.h1
    assert result.legacy.letters == sum("a" <= ch <= "z" or "A" <= ch <= "Z" for ch in text)
    assert all(text[item.start:item.end] == item.text for item in result.legacy.runs)


@pytest.mark.parametrize("token", [
    "`oldbyteassertionfailure`", "``oldbyteassertionfailure`x``",
    "https://example.test/oldbyteassertionfailure", "www.example.test/sharedfile",
    "/tmp/oldbyteassertionfailure", "./oldbyteassertionfailure", "src/oldbyteassertionfailure",
    "C:\\work\\oldbyteassertionfailure", "oldbyteassertionfailure.py",
    "oldbyteassertionfailure_case", "oldbyteAssertionFailure", "SHA256",
    "2fad9b4", "50ce07e4-c218-47de-8592-feb2d40bee80", "[ap:ABC123]",
    "passwordless", "nevertheless", "filesystem", "sha256", "IPv6", "H264", "U55",
])
def test_opaque_and_compound_tokens_do_not_trigger(detector, token):
    result = detector.detect((token + " ") * 30)
    assert not result.triggered
    assert not result.prose.runs


def test_fenced_yaml_is_deliberately_not_treated_as_prose(detector):
    text = "```yaml\nstate: '" + "oldbyteassertionfailure scheduleddesktop " * 20 + "'\n```\n"
    result = detector.detect(text)
    assert result.legacy.h1
    assert not result.triggered
    assert result.masked_characters == len(text)


def test_fence_markers_and_inline_code_remain_protected():
    for text in ("~~~python\noldbyteassertionfailure\n~~~~\n", "```\nnot closed", "``code ` x``"):
        mask = protected_mask(text)
        assert all(mask)


def test_number_and_handle_boundaries_not_identifiers(detector):
    text = "The restart was at20:51:35 on main2fad9b4; follow to-do[ap:MC2MWN]."
    result = detector.detect(text)
    assert result.triggered
    assert [item.kind for item in result.joins] == ["number-adjacency", "number-adjacency", "handle-adjacency"]
    clean = "The restart was at 20:51:35 on main 2fad9b4; follow to-do [ap:MC2MWN]."
    assert not detector.detect(clean).triggered
    assert not detector.detect("`at20:51:35` https://host.test/at20 [ap:AAA111][ap:BBB222]").triggered


def test_mask_does_not_add_spaces_or_change_offsets(detector):
    text = "😀 " + "oldbyteassertionfailure scheduleddesktop " * 20 + "`code with spaces`"
    result = detector.detect(text)
    assert result.triggered
    assert result.prose.spaces == text.count(" ") - "`code with spaces`".count(" ")
    assert all(text[item.start:item.end] == item.text for item in result.prose.runs)
    assert detector.detect("").prose.space_per_letter is None


def test_whole_field_density_is_retained_but_code_alone_is_not_a_trigger(detector):
    code = "`" + "oldbyteassertionfailure" * 100 + "`"
    assert not detector.detect(code).triggered
    text = "oldbyteassertionfailure scheduleddesktop " + "normal readable prose " * 50 + code
    result = detector.detect(text)
    assert result.legacy.h1 and not result.prose.h1
    assert result.triggered


def test_cli_clean_is_silent_and_hits_are_not_refusals(tmp_path, capsys):
    vocabulary = tmp_path / "words.json"
    vocabulary.write_text(json.dumps({"normal": 20, "readable": 20, "prose": 20}))
    note = tmp_path / "note.md"
    note.write_text("Normal readable prose.")
    assert main([str(note), "--vocabulary", str(vocabulary)]) == 0
    assert capsys.readouterr().out == ""
    note.write_text("Paused at20:51:35.")
    assert main([str(note), "--vocabulary", str(vocabulary)]) == 0
    assert json.loads(capsys.readouterr().out)["triggered"] is True
