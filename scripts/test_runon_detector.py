"""Targeted pure tests; no provider, OpenCode service, daemon or Workflowy writes."""
import json

import pytest

from runon_detector import RunOnDetector, apply_replacements, main, protected_mask, validate_spaces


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


@pytest.mark.parametrize("style", ["", "'", '"', "|", ">-"])
@pytest.mark.parametrize("fenced", [False, True])
def test_yaml_values_are_prose_but_keys_and_syntax_are_exact(detector, style, fenced):
    value = "oldbyteassertionfailure scheduleddesktop " * 20
    if style in ("|", ">-"):
        text = f"oldbyteassertionfailure: {style}\n  {value}\n"
    else:
        text = f"oldbyteassertionfailure: {style}{value}{style}\n"
    if fenced:
        text = "```yaml\n" + text + "```\n"
    result = detector.detect(text)
    assert result.legacy.h1
    assert result.triggered
    mask = protected_mask(text)
    key = text.index("oldbyteassertionfailure")
    assert all(mask[key:key + len("oldbyteassertionfailure:")])
    assert all(item.start > key for item in result.prose.runs)


def test_flow_yaml_keys_quoted_keys_and_opaque_values(detector):
    prose = "oldbyteassertionfailure scheduleddesktop " * 20
    text = f'```yml\nstate: {{"oldbyteassertionfailure": "{prose}", id: oldbyteAssertionFailure, link: https://host.test/sharedfile}}\n```\n'
    result = detector.detect(text)
    assert result.triggered
    assert len(result.prose.runs) == 40
    assert all(item.start > text.index(': "') for item in result.prose.runs)
    assert not detector.detect("```yaml\noldbyteassertionfailure: scheduledDesktop\n" * 20 + "```\n").triggered


def test_yaml_indentation_cannot_dilute_value_density(detector):
    text = "```yaml\nstate:\n" + "".join(f'        entry_{i}: "oldbyteassertionfailure scheduleddesktop"\n' for i in range(20)) + "```\n"
    result = detector.detect(text)
    assert not result.legacy.h1
    assert result.prose.h1 and result.triggered


@pytest.mark.parametrize("original,repaired", [
    ("oldbyteassertionfailure", "old byte assertion failure"),
    ("at20:51:35", "at 20:51:35"),
    ("main2fad9b4", "main 2fad9b4"),
    ("to-do[ap:ABC123]", "to-do [ap:ABC123]"),
    ("DECISION[ap:ABC123]", "DECISION [ap:ABC123]"),
    ('```yaml\nrecord: "scheduleddesktop"\n```', '```yaml\nrecord: "scheduled desktop"\n```'),
    ("Text`code`", "Text `code`"),
    ("😀 unchanged\ttext\r\n", "😀 unchanged\ttext\r\n"),
])
def test_space_validation_accepts_only_eligible_insertions(original, repaired):
    assert validate_spaces(original, repaired)


@pytest.mark.parametrize("original,repaired", [
    ("old byte", "oldbyte"), ("old  byte", "old byte"), ("line\nnext", "line next"),
    ("line\ttext", "line text"), ("oldbyte", "old\tbyte"), ("oldbyte", " oldbyte"),
    ("oldbyte", "oldbyte "), ("oldbyte", "old\u00a0byte"),
    ("`oldbyte`", "`old byte`"), ("**word**", "* *word**"),
    ("oldbyte: value", "old byte: value"), ("'oldbyte': value", "'old byte': value"),
    ("https://host.test/oldbyte", "https://host.test/old byte"),
    ("oldByte", "old Byte"), ("old_byte", "old_ byte"),
    ("[ap:ABC123]", "[ap:ABC 123]"), ("2fad9b4", "2fad 9b4"),
    ("```python\noldbyte\n```", "```python\nold byte\n```"),
])
def test_space_validation_rejects_content_and_protected_changes(original, repaired):
    assert not validate_spaces(original, repaired)


def test_yaml_escapes_and_markdown_delimiters_cannot_be_split():
    text = '```yaml\nrecord: "oldbyte\\u0020value"\n```'
    assert not validate_spaces(text, text.replace("0020", "00 20"))
    assert not validate_spaces("~~word~~", "~ ~word~~")
    assert validate_spaces("one,two", "one, two")


def test_sparse_replacements_use_original_offsets_and_leave_protected_occurrences_exact():
    text = '😀 scheduleddesktop `scheduleddesktop`\n```yaml\nscheduleddesktop: "scheduleddesktop"\n```'
    result = apply_replacements([text], [{"field": 0, "run": "scheduleddesktop", "spaced": "scheduled desktop"}])
    assert result["valid"]
    assert result["texts"] == ['😀 scheduled desktop `scheduleddesktop`\n```yaml\nscheduleddesktop: "scheduled desktop"\n```']
    assert validate_spaces(text, result["texts"][0])


def test_sparse_replacements_preserve_opaque_context_at_existing_eligible_boundaries():
    texts = ["at20:51:35 on main2fad9b4; DECISION[ap:ABC123].", "oldbyteassertionfailure"]
    replacements = [{"field": 0, "run": before, "spaced": after} for before, after in
                    [("at20:51:35", "at 20:51:35"), ("main2fad9b4", "main 2fad9b4"),
                     ("DECISION[ap:ABC123]", "DECISION [ap:ABC123]")]]
    replacements.append({"field": 1, "run": "oldbyteassertionfailure", "spaced": "old byte assertion failure"})
    assert apply_replacements(texts, replacements) == {"valid": True, "texts":
        ["at 20:51:35 on main 2fad9b4; DECISION [ap:ABC123].", "old byte assertion failure"]}
    assert apply_replacements(texts, []) == {"valid": True, "texts": texts}
    assert apply_replacements(texts, [{"field": 0, "run": "unchanged", "spaced": "unchanged"}]) == {"valid": True, "texts": texts}


@pytest.mark.parametrize("replacement", [
    "whole rewritten field", {}, {"field": True, "run": "oldbyte", "spaced": "old byte"},
    {"field": 1, "run": "oldbyte", "spaced": "old byte"},
    {"field": 0, "run": "oldbyte", "spaced": "new byte"},
    {"field": 0, "run": "oldbyte", "spaced": "old\tbyte"},
    {"field": 0, "run": "old byte", "spaced": "old byte"},
    {"field": 0, "run": "absent", "spaced": "ab sent"},
    {"field": 0, "run": "https://host.test/oldbyte", "spaced": "https://host.test/old byte"},
    {"field": 0, "run": "oldByte", "spaced": "old Byte"},
    {"field": 0, "run": "[ap:ABC123]", "spaced": "[ap:ABC 123]"},
])
def test_invalid_sparse_proposal_fails_open_the_whole_answer(replacement):
    text = "oldbyte oldByte [ap:ABC123] https://host.test/oldbyte"
    answer = [{"field": 0, "run": "oldbyte", "spaced": "old byte"}, replacement]
    result = apply_replacements([text], answer)
    assert result["valid"] is False
    assert result["texts"] == [text]
    assert result["reason"]


def test_sparse_replacements_cannot_enter_code_or_yaml_keys():
    for text in ('`oldbyte`', '```python\noldbyte\n```', 'oldbyte: unchanged'):
        assert not apply_replacements([text], [{"field": 0, "run": "oldbyte", "spaced": "old byte"}])["valid"]
    assert not apply_replacements(["oldbyte"], ["old byte"])["valid"]
    assert not apply_replacements(["oldbyte"], {"field": 0, "run": "oldbyte", "spaced": "old byte"})["valid"]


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
    assert detector.detect("DECISION[ap:ABC123]").triggered
    assert not detector.detect("`DECISION[ap:ABC123]` https://host.test/DECISION[ap:ABC123]").triggered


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
