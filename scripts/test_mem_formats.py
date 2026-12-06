"""Pure file-format tests for the memory's shared contract (§2)."""
from copy import deepcopy
from pathlib import Path
import re
import sys

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))

from memory import formats


def test_pyyaml_is_available_in_project_runner():
    assert yaml.safe_load("level: 4\n") == {"level": 4}


@pytest.fixture
def claim():
    return {
        "id": "CLM-20261202-014", "level": 4, "heading": "Fix a small, sure audit finding",
        "kind": "rule", "scope": "standing", "state": "active",
        "said_at": "2026-12-02T03:12:04Z", "holds_until": None, "confirmed_at": None,
        "topic": "audits-and-findings", "programs": ["[ap:FEJ9TL]"],
        "quotes": [{
            "ref": "h:claude:cc-aa2a3827-e4db-4693-a206-912420802eb9#d394e9cc-…¶3",
            "said_at": "2026-12-02T03:12:04Z", "session": "Manager-Session-350", "class": "said",
            "text": "if the fix is only one reordered line, why didn't it just go and make the fix?",
        }],
        "supersedes": [], "superseded_by": None, "revoked": None,
        "written": {"by": "claim-writer cc-example", "at": "2026-12-02T12:41:00Z",
                    "run": "CW-20261202-123000"},
        "optional_extension": {"future": True, "date_like_text": "2026-12-02"},
    }


def test_topic_round_trip_two_claims_and_supersession(claim):
    old = deepcopy(claim)
    old.update(id="CLM-20261201-001", state="superseded", superseded_by=claim["id"])
    claim["supersedes"] = [old["id"]]
    topic = {"title": "Audits and findings",
             "header": "> The claim writer's thread, never Dan's.\n> Programs it touches: [ap:FEJ9TL].",
             "claims": [old, claim]}
    rendered = formats.render_topic_file(topic)
    assert formats.parse_topic_file(rendered) == topic
    assert formats.render_topic_file(formats.parse_topic_file(rendered)) == rendered
    assert "¶3" in rendered and "…" in rendered
    assert "optional_extension:" in rendered
    assert formats.parse_topic_file(formats.render_claim(claim))["claims"] == [claim]


def test_topic_ignores_unrelated_yaml_and_never_writes_stale(claim):
    text = "# Thread\n\n```yaml\nnot_a_claim: true\n```\n\n" + formats.render_claim({**claim, "stale": True})
    text += "\n## Other section\n\n```yaml\nid: not-a-claim\n```\n"
    parsed = formats.parse_topic_file(text)
    assert parsed["claims"] == [claim]
    assert "\nstale:" not in formats.render_claim({**claim, "stale": True})


def test_topic_recognizes_claim_from_yaml_id_even_when_heading_changes_or_is_absent(claim):
    body = formats._dump({k: v for k, v in claim.items() if k != "heading"})
    reheaded = f"# Thread\n\n> Header line.\n\n### Custom heading without CLM prefix\n\n```yaml\n{body}```\n"
    parsed = formats.parse_topic_file(reheaded)
    assert parsed["header"] == "> Header line."
    assert len(parsed["claims"]) == 1
    assert parsed["claims"][0]["id"] == claim["id"]
    assert parsed["claims"][0]["heading"] == "Custom heading without CLM prefix"
    bare = f"```yaml\n{body}```\n"
    assert formats.parse_topic_file(bare)["claims"][0]["id"] == claim["id"]


def test_parse_proxy_answers_accepts_bare_json_and_fenced_yaml():
    bare_json = '{"answers": [{"n": 1, "status": "none", "leads": []}]}'
    assert formats.parse_proxy_answers(bare_json) == {"answers": [{"n": 1, "status": "none", "leads": []}]}
    fenced = 'Prose.\n```yaml\nanswers:\n  - n: 1\n    status: none\n```\n'
    assert formats.parse_proxy_answers(fenced) == {"answers": [{"n": 1, "status": "none"}]}


def test_unquoted_yaml_times_are_strings(claim):
    text = formats.render_claim(claim).replace("'2026-12-02T03:12:04Z'", "2026-12-02T03:12:04Z")
    text += "\n"
    got = formats.parse_topic_file(text)["claims"][0]
    assert got == claim
    assert type(got["said_at"]) is str
    assert type(got["optional_extension"]["date_like_text"]) is str


EXAMPLE_NOTES = [
    '1. [fact · load-bearing] Is the fix really one line? — The audit\'s own wording, not checked; so the ruling is conditional. (pointer: [ap:JFZB4N] F3, read 2026-12-02 11:19 UTC)',
    '2. [quoted · L1 · load-bearing] Would he want it fixed without asking? — Yes. "if the fix is only one reordered line, why didn\'t it just go and make the fix?" (2026-12-01 22:12 EST, Manager-Session-350, turn d394e9cc) ref h:claude:cc-aa2a3827-…#d394e9cc-…¶3',
    '3. [inferred] Does "critical program" change that? — Nothing in his words says so; not load-bearing: the step is conditional and can be undone.',
]


@pytest.fixture
def ruling():
    notes = [
        {"n": 1, "basis": "fact", "load_bearing": True, "q": "Is the fix really one line?",
         "a": "The audit's own wording, not checked; so the ruling is conditional.",
         "pointer": "[ap:JFZB4N] F3", "checked_at": "2026-12-02T11:19:00Z"},
        {"n": 2, "basis": "quoted", "level": 1, "load_bearing": True,
         "q": "Would he want it fixed without asking?", "a": "Yes.",
         "quote": "if the fix is only one reordered line, why didn't it just go and make the fix?",
         "date_text": "2026-12-01 22:12 EST, Manager-Session-350, turn d394e9cc",
         "ref": "h:claude:cc-aa2a3827-…#d394e9cc-…¶3"},
        {"n": 3, "basis": "inferred", "load_bearing": False, "q": 'Does "critical program" change that?',
         "a": "Nothing in his words says so; not load-bearing: the step is conditional and can be undone."},
    ]
    return {
        "id": "DR-20261202-014", "level": 5, "title": "Fix the one-line audit finding and continue",
        "outcome": "settled", "state": "active",
        "item": {"ref": "B0231.1", "inbox_n": 512, "program": "[ap:FEJ9TL]",
                 "from": "Conductor -012 of [ap:FEJ9TL]", "asked_at": "2026-12-02T11:18:00Z"},
        "question": "Fix audit finding F3 (one reordered line) now, or halt for Dan?",
        "waiting": {"what": "the program's release", "critical": True},
        "gate1": {"hard_to_reverse": False, "surprising_without_context": False,
                  "real_tradeoff": False, "why": "one reordered line with a test; a revert undoes it"},
        "undoable": True, "bar": [1, 2], "bar_met": True,
        "grill": {"mode": "auto", "used": False, "proxy_session": None, "rounds": 0},
        "rests_on": [{"ref": "claim:CLM-20261202-014¶0", "level": 4, "effective_level": 1,
                      "climbs_to": "h:claude:cc-aa2a3827-…#d394e9cc-…¶3",
                      "said_at": "2026-12-02T03:12:04Z", "age_days": 0.4, "current": True, "verified": True}],
        "see_also": [], "ruling": "Make the fix and continue.\nIf it turns out larger, come back.\n",
        "recommend": None,
        "sent": {"state": "delivered", "at": "2026-12-02T11:21:30Z", "to": "[ap:FEJ9TL]",
                 "label": "Desk-014 rules, under [ap:PERMIT]", "via": "desk-voice"},
        "fate": {"answered_by": None, "confirmed_by": None, "overruled_by": None, "wiped": None, "note": None},
        "written": {"by": "desk cc-example", "desk": "Desk-014", "run": "DK-20261202-111800",
                    "at": "2026-12-02T11:21:28Z"},
        "notes": notes, "future_extension": {"optional": [1, "two"]},
    }


def test_ruling_round_trip_every_field_and_three_example_notes(ruling):
    for note, expected in zip(ruling["notes"], EXAMPLE_NOTES):
        assert formats.render_grill_note(note) == expected
        assert formats.parse_grill_note(expected) == note
    rendered = formats.render_ruling(ruling)
    assert formats.parse_ruling_file(rendered) == ruling
    assert formats.render_ruling(formats.parse_ruling_file(rendered)) == rendered
    assert "notes:" not in rendered.split("## Grill notes")[0]
    assert "future_extension:" in rendered


def test_fate_update_changes_only_its_yaml_lines(ruling):
    before = formats.render_ruling(ruling).splitlines()
    after_ruling = deepcopy(ruling)
    after_ruling["fate"]["note"] = "Dan confirmed it."
    after = formats.render_ruling(after_ruling).splitlines()
    assert len(before) == len(after)
    assert [(a, b) for a, b in zip(before, after) if a != b] == [
        ("  note: null", "  note: Dan confirmed it.")]


def test_fact_note_preserves_precise_check_time():
    note = {"n": 1, "basis": "fact", "load_bearing": False, "q": "Checked?", "a": "Yes.",
            "pointer": "[ap:ABCDEF]", "checked_at": "2026-12-02T11:19:37.123000Z"}
    assert formats.parse_grill_note(formats.render_grill_note(note)) == note


def test_note_parentheses_remain_in_the_answer_or_pointer():
    inferred = {"n": 1, "basis": "inferred", "load_bearing": False,
                "q": "Does it follow?", "a": "Probably (not a quotation)"}
    assert formats.parse_grill_note(formats.render_grill_note(inferred)) == inferred
    fact = {"n": 2, "basis": "fact", "load_bearing": True,
            "q": "What did it say?", "a": "It passed (the small check).",
            "pointer": "[ap:JFZB4N] F3 (the test)", "checked_at": "2026-12-02T11:19:00Z"}
    assert formats.parse_grill_note(formats.render_grill_note(fact)) == fact


def test_horizon_sections_order_stale_and_claim_order(claim):
    def row(n, kind, scope="standing", until=None, date="2026-12-02T03:12:04Z", state="active"):
        return {**claim, "id": f"CLM-20261202-{n:03d}", "heading": f"Claim {n}", "kind": kind,
                "scope": scope, "holds_until": until, "said_at": date, "state": state}

    rows = [row(1, "circumstance"), row(2, "priority", date="2026-12-02T04:12:04Z"),
            row(3, "decision"), row(4, "rule"),
            row(5, "rule", "time-bounded", "2026-12-04T00:00:00Z"), row(6, "plan"),
            row(7, "priority", until="2026-12-01T00:00:00Z"), row(8, "rule", state="revoked")]
    text = formats.render_horizon(rows, now="2026-12-02T12:44:00Z")
    positions = [text.index("## " + section) for section in formats.HORIZON_SECTIONS]
    assert positions == sorted(positions)
    assert "7 active claims (1 stale not shown; 0 left out by cap)" in text
    assert text.index("Claim 2") < text.index("Claim 1")
    assert "Claim 7" not in text and "Claim 8" not in text
    for line in text.splitlines():
        if line.startswith("- "):
            assert re.search(r" · CLM-\d{8}-\d{3}$", line)
    assert "until 2026-12-04" in text


def test_horizon_utf8_cap_drops_oldest_longest_section_and_counts(claim):
    rows = [{**claim, "id": f"CLM-20261202-{n:03d}", "heading": f"Claim {n} " + "界" * 400,
             "said_at": f"2026-12-02T{n:02d}:00:00Z"} for n in range(1, 24)]
    text = formats.render_horizon(rows, now=1796215440000)
    assert len(text.encode("utf-8")) <= 15_360
    omitted = int(re.search(r"; (\d+) left out by cap", text).group(1))
    assert omitted > 0
    assert text.count("\n- ") + omitted == len(rows)
    assert f"CLM-20261202-{omitted:03d}" not in text
    assert "CLM-20261202-023" in text
    assert formats.render_horizon(rows, now=1796215440000) == text


def test_horizon_huge_single_line_is_dropped(claim):
    text = formats.render_horizon([{**claim, "heading": "A" * 20_000}], now="2026-12-02T12:44:00Z")
    assert len(text.encode()) <= 15_360
    assert "1 left out by cap" in text


def test_modes_round_trip_default_and_programs():
    modes = {"default": {"bar": [1, 2], "grill": "auto"},
             "programs": {"[ap:SWSMP1]": {"bar": [1], "grill": "required",
                           "set_by": "Dan, Manager-Session-353", "at": "2026-12-02T15:00:00Z"}},
             "future": {"optional": True}}
    assert formats.read_modes(formats.write_modes(modes)) == modes


def test_desk_batch_example_and_optional_fields_pass_through():
    batch = {"format": "desk-batch/1", "batch": "B0231", "source": "inbox", "made_at": "2026-12-02T11:18:30Z",
             "items": [{"ref": "B0231.1", "inbox_n": 512, "at": "2026-12-02T11:18:00Z",
                        "sender": "Conductor -012 of [ap:FEJ9TL]", "sender_kind": "conductor",
                        "program": "[ap:FEJ9TL]", "reply": 'oc.sh steer "[ap:FEJ9TL]"', "sid": None,
                        "verb": "writes", "text": "The whole question.", "summary": "A question.",
                        "recommends": "Make the fix.", "urgent": False, "future": "kept"}],
             "unknown_top_level": True}
    assert formats.validate_desk_batch(batch) is batch
    assert formats.validate_desk_batch({"format": "desk-batch/1", "items": [
        {"ref": "hand.1", "text": "", "reply": "role:allocator"}]})["items"][0]["reply"] == "role:allocator"


def test_desk_batch_names_every_missing_required_field():
    with pytest.raises(formats.FormatError) as raised:
        formats.validate_desk_batch({"items": [{}]})
    for name in ("format", "items[0].ref", "items[0].text", "items[0].program or reply"):
        assert name in str(raised.value)
    with pytest.raises(formats.FormatError, match="items"):
        formats.validate_desk_batch({"format": "desk-batch/1"})


def test_ruling_path_and_slug():
    assert formats.ruling_path("DR-20261202-014", "[ap:FEJ9TL]",
                               "Fix the one-line audit finding and continue") == (
        "memory/rulings/2026/12/02/DR-20261202-014--FEJ9TL--fix-the-one-line-audit-finding-and.md")
    assert "--none--" in formats.ruling_path("DR-20261202-014", None, "A title")
    assert len(formats.ruling_slug("a" * 60)) == 40
