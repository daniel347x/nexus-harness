"""Targeted pure tests; no provider, OpenCode service, daemon or Workflowy writes."""
import json
from pathlib import Path
import subprocess
import sys

import pytest

from runon_detector import RunOnDetector, apply_replacements, main, merge_full_field, protected_mask, validate_spaces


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


def test_two_letter_scraps_cannot_segment_an_ordinary_word():
    detector = RunOnDetector.from_counts(dict.fromkeys("th ea tr ic al".split(), 20))
    assert not detector._segment("theatrical")
    assert not detector.detect("The theatrical review is readable.").prose.runs


@pytest.mark.parametrize("word", "am an as at be by do go he if in is it me my no of on or so to up us we".split())
def test_real_two_letter_words_still_segment(word):
    detector = RunOnDetector.from_counts({"readable": 20, word: 20, "prose": 20})
    assert detector._segment("readable" + word + "prose") == ("readable", word, "prose")


def test_discarding_scrap_candidates_keeps_real_prose_hash_joins():
    detector = RunOnDetector.from_counts(dict.fromkeys("th ea tr ic al".split(), 20))
    result = detector.detect("The theatrical review uses unchanged bytes from481c27e.")
    assert result.triggered
    assert not result.prose.runs
    assert [item.text for item in result.joins] == ["from"]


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
    result = apply_replacements(texts, replacements)
    assert result == {"valid": True, "texts":
        ["at 20:51:35 on main 2fad9b4; DECISION [ap:ABC123].", "old byte assertion failure"],
        "applied": [0, 1, 2, 3], "dropped": [], "unchanged": []}
    assert apply_replacements(texts, []) == {"valid": True, "texts": texts, "applied": [], "dropped": [], "unchanged": []}
    assert apply_replacements(texts, [{"field": 0, "run": "unchanged", "spaced": "unchanged"}]) == {
        "valid": True, "texts": texts, "applied": [], "dropped": [], "unchanged": [0]}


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
def test_invalid_sparse_proposal_does_not_discard_valid_siblings(replacement):
    text = "oldbyte oldByte [ap:ABC123] https://host.test/oldbyte"
    answer = [{"field": 0, "run": "oldbyte", "spaced": "old byte"}, replacement]
    result = apply_replacements([text], answer)
    assert result["valid"] is True
    assert result["texts"] == [text.replace("oldbyte", "old byte", 1)]
    assert result["applied"] == [0]
    assert result["dropped"][0]["index"] == 1
    assert result["dropped"][0]["reason"]


def test_sparse_replacements_cannot_enter_code_or_yaml_keys():
    for text in ('`oldbyte`', '```python\noldbyte\n```', 'oldbyte: unchanged'):
        result = apply_replacements([text], [{"field": 0, "run": "oldbyte", "spaced": "old byte"}])
        assert result["valid"] and result["texts"] == [text] and result["dropped"]
    assert apply_replacements(["oldbyte"], ["old byte"])["dropped"]
    assert not apply_replacements(["oldbyte"], {"field": 0, "run": "oldbyte", "spaced": "old byte"})["valid"]


@pytest.mark.parametrize("original,repaired", [
    ("afterU49/U50", "after U49/U50"),
    ("contractX70ARU", "contract X70ARU"),
    ("from483936d/tree397dc6f", "from 483936d/tree 397dc6f"),
    ("HEAD483936d/tree397dc6f", "HEAD 483936d/tree 397dc6f"),
    ("thenaeba0e608b97969f373dac6dbc948bb9adf19173/treeba43c7e1b4d6c5fdd1ac50fff239df42da8b0110",
     "then aeba0e608b97969f373dac6dbc948bb9adf19173/tree ba43c7e1b4d6c5fdd1ac50fff239df42da8b0110"),
    ('```yaml\nstatus: "afterU49/U50"\n```', '```yaml\nstatus: "after U49/U50"\n```'),
])
def test_external_word_atom_gaps_in_opaque_shaped_prose(original, repaired):
    assert validate_spaces(original, repaired)
    result = apply_replacements([original], [{"field": 0, "run": original.split('"')[1] if '"' in original else original,
                                              "spaced": repaired.split('"')[1] if '"' in repaired else repaired}])
    assert result["valid"] and result["texts"] == [repaired]


@pytest.mark.parametrize("original,repaired", [
    ("sha256 utf8 v2 ipv4 H1", "sha 256 utf8 v2 ipv4 H1"),
    ("sha256 utf8 v2 ipv4 H1", "sha256 utf 8 v2 ipv4 H1"),
    ("sha256 utf8 v2 ipv4 H1", "sha256 utf8 v 2 ipv4 H1"),
    ("sha256 utf8 v2 ipv4 H1", "sha256 utf8 v2 ipv 4 H1"),
    ("sha256 utf8 v2 ipv4 H1", "sha256 utf8 v2 ipv4 H 1"),
    ("at20:51:35", "at 2 0:51:35"), ("versionv2.0", "versionv 2.0"),
    ("afterU49/U50", "after U 49/U50"),
    ("src/afterU49/U50", "src/after U49/U50"),
    ("https://host.test/afterU49/U50", "https://host.test/after U49/U50"),
    ("afterU49.txt", "after U49.txt"), ("/afterU49/U50", "/after U49/U50"),
    ("from483936d/tree397dc6f", "from 4839 36d/tree 397dc6f"),
    ("after_u49", "after _u49"), ("camelCase", "camel Case"),
    ("`afterU49/U50`", "`after U49/U50`"),
    ("'afterU49/U50': value", "'after U49/U50': value"),
])
def test_external_boundary_exceptions_never_open_technical_interiors(original, repaired):
    assert not validate_spaces(original, repaired)


def test_replacement_is_atomic_and_final_validator_still_fails_open(monkeypatch):
    import runon_detector
    text = "oldbyte afterU49/U50"
    answer = [{"field": 0, "run": "oldbyte", "spaced": "old byte"},
              {"field": 0, "run": "afterU49/U50", "spaced": "after U 49/U50"}]
    assert apply_replacements([text], answer)["texts"] == ["old byte afterU49/U50"]
    monkeypatch.setattr(runon_detector, "validate_spaces", lambda *_: False)
    result = apply_replacements([text], answer)
    assert not result["valid"] and result["texts"] == [text]


def test_embedded_camel_names_and_emphasis_flanks_stay_exact():
    assert validate_spaces("F1WorkOrder", "F1 WorkOrder")
    assert not validate_spaces("F1WorkOrder", "F1 Work Order")
    for marker in ("*", "**", "***", "~~"):
        original = marker + "oldbyte" + marker
        assert validate_spaces(original, marker + "old byte" + marker)
        assert not validate_spaces(original, marker + " oldbyte" + marker)
        assert not validate_spaces(original, marker + "oldbyte " + marker)
    # The fixed opaque policy already treats underscore-wrapped tokens as
    # identifiers; this leg does not unmask those interiors.
    assert not validate_spaces("_oldbyte_", "_old byte_")
    assert validate_spaces("word**2903**", "word **2903**")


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


def test_a_field_triggered_by_joins_alone_is_small_and_a_glue_field_is_not(detector):
    join_only = "rsync -a --from0 --files-from=- backup at3 on mainabc1234 follow to-do[ap:MC2MWN]"
    result = detector.detect(join_only)
    assert result.triggered and not result.glue
    glue = ("oldbyteassertionfailure scheduleddesktop overnightdelegation stilltoverify " * 5).strip()
    result = detector.detect(glue)
    assert result.triggered and result.glue and not result.joins
    both = detector.detect(glue + " at3")
    assert both.triggered and both.glue and both.joins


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
    output = json.loads(capsys.readouterr().out)
    assert output["triggered"] is True and output["glue"] is False


# The ordinary-Sol whole-field repair gate: inserted ASCII spaces only, kept in prose,
# dropped inside hard atoms; any other change refuses the repair.
@pytest.mark.parametrize("original,repaired,expected", [
    ("Theconductorreportsays theunitlanded.", "The conductor report says the unit landed.", "The conductor report says the unit landed."),
    ("Briefs/Navigators/ConductorReports/U02", "Briefs / Navigators / Conductor Reports / U02", "Briefs / Navigators / Conductor Reports / U02"),
    ("Purposeunderstood:preservetheexactwords", "Purpose understood: preserve the exact words", "Purpose understood: preserve the exact words"),
    ("ran at20:51:35 on main2fad9b4", "ran at 20:51:35 on main 2fad9b4", "ran at 20:51:35 on main 2fad9b4"),
    ("follow to-do[ap:MC2MWN] now", "follow to-do [ap:MC 2MWN] now", "follow to-do [ap:MC2MWN] now"),
    ("see /mnt/e/repo/file.py and ses_e5304fe9", "see /mnt/e/re po/file.py and ses_e530 4fe9", "see /mnt/e/repo/file.py and ses_e5304fe9"),
    ("id 3f3754e2-1234-5678-9abc-def012345678 ok", "id 3f3754e2-1234-5678-9abc-def 012345678 ok", "id 3f3754e2-1234-5678-9abc-def012345678 ok"),
    ("```python\nnextstep = 1\n```", "```python\nnext step = 1\n```", "```python\nnextstep = 1\n```"),
    ("```yaml\nnext_step: theunitlanded\n```", "```yaml\nnext_step: the unit landed\n```", "```yaml\nnext_step: the unit landed\n```"),
    ("closedFrontier: theunitlanded", "closed Frontier: the unit landed", "closedFrontier: the unit landed"),
    ("a **bold**word", "a ** bold** word", "a **bold**word"),  # Markdown markers stay exact, both flanks
    ("keep  spacing", "keep   spacing", "keep  spacing"),
])
def test_whole_field_gate_keeps_prose_spaces_and_drops_atom_interiors(original, repaired, expected):
    merged = merge_full_field(original, repaired)
    assert merged is not None
    assert merged["text"] == expected


@pytest.mark.parametrize("original,repaired", [
    ("Plain text", "Plain text!"),
    ("Plain text\n", "Plain text"),
    ("glued words", "Glued words"),
    ("a b", "ab"),
    ("text", "```\ntext\n```"),
    ("text", None),
])
def test_whole_field_gate_refuses_any_non_space_change(original, repaired):
    assert merge_full_field(original, repaired) is None


def test_whole_field_bridge_keeps_each_original_when_refused(capsys, monkeypatch, tmp_path):
    vocabulary = tmp_path / "words.json"
    vocabulary.write_text(json.dumps({"the": 20}))
    request = {"full": [["theunit landed", "the unit landed"], ["keep", "kept"]]}
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO(json.dumps(request)))
    assert main(["--bridge", "--vocabulary", str(vocabulary)]) == 0
    results = json.loads(capsys.readouterr().out)["results"]
    assert results[0] == {"valid": True, "text": "the unit landed", "inserted": 1, "dropped": 0}
    assert results[1] == {"valid": False, "text": "keep", "inserted": 0, "dropped": 0}


def test_bridge_emits_the_glue_class_beside_each_result(capsys, monkeypatch, tmp_path):
    vocabulary = tmp_path / "words.json"
    vocabulary.write_text(json.dumps({word: 20 for word in
                                      "old byte assertion failure scheduled desktop overnight delegation still to verify".split()}))
    glue = ("oldbyteassertionfailure scheduleddesktop stilltoverify " * 5).strip()
    request = {"texts": ["rsync -a --from0 --files-from=- backup at3 on mainabc1234 follow to-do[ap:MC2MWN]",
                         glue, "plain readable prose"]}
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO(json.dumps(request)))
    assert main(["--bridge", "--vocabulary", str(vocabulary)]) == 0
    results = json.loads(capsys.readouterr().out)["results"]
    assert [result["triggered"] for result in results] == [True, True, False]
    assert [result["glue"] for result in results] == [False, True, False]


def test_tracked_runon_vocabulary_bridge_detects_glue_and_passes_clean_prose():
    """WO-16: tracked config/runon-vocabulary.json loads and classifies glue vs clean prose via --bridge."""
    repo_root = Path(__file__).resolve().parent.parent
    vocab_path = repo_root / "config/runon-vocabulary.json"
    assert vocab_path.is_file()
    snapshot = json.loads(vocab_path.read_text(encoding="utf-8"))
    assert isinstance(snapshot, dict)
    assert isinstance(snapshot.get("known_tokens"), list) and len(snapshot["known_tokens"]) > 1000

    glued = (
        "theunitlanded beforefinalcommit afterreview passedcleanly " * 5
    ).strip()
    clean = "This is normal readable prose with ordinary spaces between every word."
    proc = subprocess.run(
        [
            sys.executable,
            str(repo_root / "scripts/runon_detector.py"),
            "--bridge",
            "--vocabulary",
            str(vocab_path),
        ],
        input=json.dumps({"texts": [glued, clean]}) + "\n",
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    results = json.loads(proc.stdout)["results"]
    assert len(results) == 2
    assert results[0]["triggered"] is True
    assert results[0]["glue"] is True
    assert results[1]["triggered"] is False
    assert results[1]["glue"] is False
