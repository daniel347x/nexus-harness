"""oc_stamp: the shared launch-stamp and send-stamp module of [ap:CLOD2S] §3.

Pure functions: every writer returns its stamp with warnings and never raises; every reader takes each documented
source shape and returns None for an unstamped one; unknown values come back as given, with a warning.
"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_stamp as S


def test_constants_match_the_contract():
    assert S.STAMP_VERSION == 1
    assert S.LAUNCH_KEYS == ("stamp_v", "row", "row_by", "leg", "socket", "launcher", "program")
    assert S.SEND_KEYS == ("v", "kind", "sender", "sender_kind", "leg", "socket", "row", "line")   # M2: the line
    assert S.READER_ONLY_ROWS == {"UNCLEAR", "MANAGER.native_subagent"}
    assert "unknown" not in S.KINDS
    assert set(S.KINDS) == {"launch", "follow-up", "steer", "relay", "question", "recovery", "restart", "quota",
                            "human", "notice"}
    for launcher in ("oc_seat.quick", "oc_seat.dispatch", "oc_seat.fork", "oc_seat.fork_self", "oc_seat.forklift",
                     "oc_seat.warm", "oc_launch", "oc_launch.resume", "oc_launch.self_resume", "oc_quick",
                     "oc_view.research", "oc_view.find", "oc_view.answer"):
        assert launcher in S.LAUNCHERS
    for kind in ("manager", "conductor", "worker", "lead seat", "helper", "session", "unknown", "fork", "host"):
        assert kind in S.SENDER_KINDS


def test_rows_cover_the_lock_and_the_t3_additions():
    for code in ("FORKLIFT.seed_launch", "MGR_TOOL.status", "AUDIT_OTHER.plan_review", "RESEARCH.diagnosis",
                 "RESEARCH.explain", "RESEARCH.scouting", "ANALYST.test_runner", "SURVEY.support",
                 "HOUSEKEEPING.curation", "RECON_FALLBACK", "UNCLEAR", "CONDUCTOR", "MANAGER",
                 "MANAGER.native_subagent", "HELPER.quick", "HELPER.seat", "HELPER.fork", "HELPER.conductor",
                 "MEASURE_HELPER", "NO_NODE.tap", "NO_NODE.probe", "NO_NODE.warm", "PREPASS.base", "PROMPT_AUTHOR"):
        assert code in S.ROWS, code
    assert "READER.program_review" not in S.ROWS  # P7 rejected it
    assert S.ROWS["MGR_TOOL.status"] == "story-so-far and status checks"
    assert S.ROWS["AUDIT_OTHER.plan_review"] == "plan and program reviews"
    for code in S.ROWS:  # every sub-row's family is itself a code (the family alone when the sub-row is unknown)
        assert code.split(".")[0] in S.ROWS
    for row in S.ROLE_ROWS.values():
        assert row in S.ROWS


def test_the_wall_clock_optimizer_has_its_own_analyst_row():
    """oc.sh optimizer start stamps ANALYST.wallclock; the retired test analyst's row stays for history."""
    assert S.ROWS["ANALYST.wallclock"] == "wall-clock optimizer"
    assert S.ROWS["ANALYST.test_analyst"] == "test analyst"
    assert S.ROLE_ROWS["wall-clock optimizer"] == "ANALYST.wallclock"
    assert S.row_refusal("ANALYST.wallclock") == ("ANALYST.wallclock", None)
    assert S.t3_helper_row("ANALYST.wallclock") == "HELPER.Analysts"


def test_the_allocator_agent_has_its_own_row_beside_the_watch():
    """`oc.sh allocator_agent start` launches Allocator-NNN on MGR_TOOL.allocator; --row accepts it."""
    assert S.ROWS["MGR_TOOL.allocator"] == "allocator agent (Allocator-NNN)"
    codes = list(S.ROWS)
    assert codes.index("MGR_TOOL.allocator") == codes.index("MGR_TOOL.watch") + 1
    assert S.row_refusal("MGR_TOOL.allocator") == ("MGR_TOOL.allocator", None)


def test_a_conductor_fork_has_its_own_row_and_launcher_and_its_helpers_are_the_conductors():
    """oc_seat fork --self stamps CONDUCTOR.fork by launcher oc_seat.fork_self_conductor (contract [ap:CCKOJZ] §9.4);
    the row sits beside CONDUCTOR, --row accepts it, and a Conductor fork's helpers map to HELPER.Conductor."""
    assert S.ROWS["CONDUCTOR.fork"] == "Conductor fork"
    codes = list(S.ROWS)
    assert codes.index("CONDUCTOR.fork") == codes.index("CONDUCTOR") + 1
    assert S.row_refusal("CONDUCTOR.fork") == ("CONDUCTOR.fork", None)
    assert "oc_seat.fork_self_conductor" in S.LAUNCHERS
    stamp, warnings = S.launch_stamp(launcher="oc_seat.fork_self_conductor", row="CONDUCTOR.fork", row_by="default",
                                     program="[ap:PROGRM]")
    assert (stamp["row"], stamp["row_by"], stamp["launcher"], stamp["program"], warnings) == (
        "CONDUCTOR.fork", "default", "oc_seat.fork_self_conductor", "[ap:PROGRM]", [])
    assert S.t3_helper_row("CONDUCTOR.fork") == "HELPER.Conductor"


def test_the_inbox_agent_has_its_own_row_beside_the_allocator():
    """`oc.sh inbox_agent start` launches Inbox-NNN on MGR_TOOL.inbox; --row accepts it; it sends as kind inbox."""
    assert S.ROWS["MGR_TOOL.inbox"] == "inbox agent (Inbox-NNN)"
    codes = list(S.ROWS)
    assert codes.index("MGR_TOOL.inbox") == codes.index("MGR_TOOL.allocator") + 1
    assert S.row_refusal("MGR_TOOL.inbox") == ("MGR_TOOL.inbox", None)
    assert "inbox" in S.SENDER_KINDS


AMENDMENT_3 = {  # contract [ap:CLOD2S] Amendment 3, item 1, verbatim
    "IMPL": "Implementer", "RESEARCH": "Research and analysis", "PROSE": "Prose", "PREPASS": "Pre-pass base",
    "SPEC_AUTHOR": "Spec author", "PROMPT_AUTHOR": "Prompt author", "CONSOLIDATOR": "Consolidator",
    "CONDUCTOR": "Conductor", "MGR_TOOL": "Manager tools and relays", "READER": "Readers and planners",
    "SURVEY": "Readers and planners", "AUDIT_IMPL": "Auditor of an implementation",
    "AUDIT_SPEC": "Auditor of a specification", "AUDIT_REMED": "Auditor of a remediation (chain round)",
    "AUDIT_WAVE": "Auditor of a wave's whole result", "AUDIT_CONSOL": "Auditor of a consolidation",
    "AUDIT_OTHER": "Auditor, other judgments", "ANALYST": "Analysts", "EXPERIMENT_SUBJECT": "Experiment subjects",
    "HOUSEKEEPING": "Operations housekeeping", "FORKLIFT": "Forklift agent", "MANAGER": "Manager",
    "RECON_FALLBACK": "Reconnaissance",
}


def test_t3_row_names_are_amendment_3():
    assert S.T3_ROW_NAMES == AMENDMENT_3
    for family in S.T3_ROW_NAMES:
        assert family in S.ROWS, family


@pytest.mark.parametrize("name", sorted(set(AMENDMENT_3.values())))
def test_every_helper_t3_code_is_a_known_row(name):
    code = f"HELPER.{name}"
    assert S.ROWS[code] == f"helpers of: {name}"
    assert S.check_row(code) == (code, None)
    stamp, warnings = S.launch_stamp(launcher="oc_seat.quick", row=code, row_by="default")
    assert (stamp["row"], warnings) == (code, [])
    assert S.read_launch_stamp(S.claude_labels(stamp))["warnings"] == []


def test_helper_codes_by_launch_form_and_by_row_keep_apart():
    # Both spellings are codes: the launch form (a Conductor's helper) and the t3 row name; exact wins, and a
    # case variant of either still reads as the launch form, as before Amendment 3.
    assert S.check_row("HELPER.conductor") == ("HELPER.conductor", None)
    assert S.check_row("HELPER.Conductor") == ("HELPER.Conductor", None)
    assert S.check_row("helper.CONDUCTOR") == ("HELPER.conductor", None)
    assert S.check_row("helper.implementer") == ("HELPER.Implementer", None)
    for code in ("HELPER.quick", "HELPER.seat", "HELPER.fork", "HELPER.conductor"):
        assert S.check_row(code) == (code, None)
    assert len(S.ROWS) == len(set(S.ROWS))


@pytest.mark.parametrize("parent,helper", [
    ("IMPL.primary", "HELPER.Implementer"), ("IMPL", "HELPER.Implementer"), ("impl.repair", "HELPER.Implementer"),
    ("RESEARCH.diagnosis", "HELPER.Research and analysis"), ("AUDIT_IMPL.single", "HELPER.Auditor of an implementation"),
    ("AUDIT_REMED.focused", "HELPER.Auditor of a remediation (chain round)"), ("SURVEY.support", "HELPER.Readers and planners"),
    ("READER.navigator", "HELPER.Readers and planners"), ("CONDUCTOR", "HELPER.Conductor"),
    ("RECON_FALLBACK", "HELPER.Reconnaissance"), ("IMPL.nonsense", "HELPER.Implementer"),
    (None, None), ("", None), ("HELPER.quick", None), ("MEASURE_HELPER", None), ("NO_NODE.warm", None),
    ("UNCLEAR", None), ("BOGUS.row", None), (3, None), ({"row": "IMPL"}, None),
])
def test_t3_helper_row(parent, helper):
    assert S.t3_helper_row(parent) == helper


@pytest.mark.parametrize("value,expected", [
    ("[ap:K7M2QF]", "[ap:K7M2QF]"), ("[ap:k7m2qf]", "[ap:K7M2QF]"), ("ap:WAMFAU", "[ap:WAMFAU]"),
    (" [ap:wamfau] ", "[ap:WAMFAU]"), ("WAMFAU", "[ap:WAMFAU]"), ("socket", None), ("", None), (None, None),
    ("[ap:K7M2]", "[ap:K7M2]"), ("[ap:prog]", "[ap:PROG]"), ("[ap:]", None), (12, None), ("3f3754e2", None),
    ("cc-3f3754e2", None),
    # WO-4/F4: an all-digit core is ASCII upper-case by the one rule (`text == text.upper()`); lowercase still fails.
    ("123456", "[ap:123456]"), ("[ap:123456]", "[ap:123456]"), ("12345a", None),
])
def test_ap_handle(value, expected):
    assert S.ap_handle(value) == expected


def test_row_options_compact_default_and_verbose_all_modes():
    compact = S.row_options()
    lines = compact.splitlines()
    # One line per non-reader-only family plus one cap_line footer for auto HELPER.<parent> + reader-only rows
    expected_families = list(dict.fromkeys(
        code.split(".", 1)[0] for code in S.ROWS
        if code not in S.READER_ONLY_ROWS and code not in S.AUTO_HELPER_ROWS
    ))
    assert len(lines) == len(expected_families) + 1
    assert lines[-1] == f"+{len(S.AUTO_HELPER_ROWS) + len(S.READER_ONLY_ROWS)} more auto/reader-only · --all"
    for family in expected_families:
        assert any(line == family or line.startswith(family + ": ") for line in lines[:-1]), family
    for code in S.ROWS:
        if code in S.READER_ONLY_ROWS or code in S.AUTO_HELPER_ROWS:
            continue
        fam, dot, sub = code.partition(".")
        fam_line = next(line for line in lines[:-1] if line == fam or line.startswith(fam + ": "))
        if dot:
            assert f".{sub}" in fam_line, code
    assert "UNCLEAR" not in compact and "HELPER.Implementer" not in compact

    verbose_all = S.row_options(verbose=True, include_all=True)
    vlines = verbose_all.splitlines()
    assert len(vlines) == len(S.ROWS)
    for line, code in zip(vlines, S.ROWS):
        expected_tail = S.ROWS[code] + ("  (reader-only: never passed)" if code in S.READER_ONLY_ROWS else "")
        assert line.strip().startswith(code + " ") and line.rstrip().endswith(expected_tail)
        assert line.startswith("  ") == ("." in code)
    assert "UNCLEAR" in verbose_all and "reader-only: never passed" in verbose_all


@pytest.mark.parametrize("row,required,code", [
    ("IMPL.primary", True, "IMPL.primary"), ("impl.primary", False, "IMPL.primary"), ("research", True, "RESEARCH"),
    ("HELPER.Conductor", True, "HELPER.Conductor"), (None, False, None), ("  ", False, None),
])
def test_row_refusal_passes_a_known_code_or_an_optional_missing_one(row, required, code):
    assert S.row_refusal(row, required=required) == (code, None)


@pytest.mark.parametrize("row,required,why", [
    ("IMPL.nonsense", False, "--row 'IMPL.nonsense' refused: it is not a codebook row"),
    ("UNCLEAR", False, "--row 'UNCLEAR' refused: a reader-only row"),
    ("MANAGER.native_subagent", True, "a reader-only row"),
    (None, True, "--row is required here (the form): every session the Manager starts carries a valid codebook row"),
    ("", True, "--row is required here (the form)"),
    (3, False, "--row 3 refused: it is not a codebook row"),
])
def test_row_refusal_says_what_was_passed_why_and_every_option(row, required, why):
    code, message = S.row_refusal(row, required=required, where="the form", nothing="Nothing written.")
    assert code is None and message.startswith("❌ ") and why in message
    head, _, options = message.partition("`oc.sh stamp --rows`):\n")
    assert "Nothing written." in head and "Pass --row CODE" in head
    assert options == S.row_options(cap_flag="oc.sh stamp --rows --all")


def test_oc_sh_stamp_rows_compact_default_and_expansion_flags(capsys):
    assert S.main(["--rows"]) == 0
    compact = capsys.readouterr().out
    assert "IMPL: .primary, .repair" in compact
    assert "+24 more auto/reader-only · --all" in compact
    assert len(compact.encode("utf-8")) < 2000

    assert S.main(["--rows", "--all"]) == 0
    all_compact = capsys.readouterr().out
    assert "UNCLEAR (reader-only)" in all_compact
    assert ".native_subagent (reader-only)" in all_compact
    assert ".Implementer" in all_compact
    assert "· --all" not in all_compact

    assert S.main(["--rows", "--verbose"]) == 0
    verbose = capsys.readouterr().out
    assert "builds something new" in verbose
    assert "+24 more auto/reader-only · --all" in verbose

    assert S.main(["--rows", "--all", "--verbose"]) == 0
    full = capsys.readouterr().out
    for code in S.ROWS:
        assert code in full, code
    assert S.main([]) == 2


def test_check_row_and_kind():
    assert S.check_row("impl.primary") == ("IMPL.primary", None)
    assert S.check_row("CONDUCTOR") == ("CONDUCTOR", None)
    assert S.check_row(None) == (None, None)
    assert S.check_row("  ") == (None, None)
    value, why = S.check_row("IMPL.nonsense")
    assert value == "IMPL.nonsense" and "unknown row" in why
    assert S.check_row("UNCLEAR") == ("UNCLEAR", None)  # known; a writer warns on reader-only rows itself
    assert S.check_kind("follow-up") == ("follow-up", None)
    assert S.check_kind("Follow_Up") == ("follow-up", None)
    assert S.check_kind("unknown") == ("unknown", None)
    assert S.check_kind(None) == (None, None)
    value, why = S.check_kind("wake")
    assert value == "wake" and "unknown kind" in why
    value, why = S.check_kind(3)
    assert value == 3 and why


def test_role_row():
    assert S.role_row("IMPLEMENTER") == "IMPL.primary"
    assert S.role_row("IMPLEMENTER", remediation=True) == "IMPL.repair_chain"
    assert S.role_row("SPEC AUTHOR") == "SPEC_AUTHOR.write"
    assert S.role_row("spec_author") == "SPEC_AUTHOR.write"
    assert S.role_row("PRE-PASS") == "PREPASS.base"
    assert S.role_row("FINDINGS AUDITOR") is None                     # an auditor with no known container
    assert S.role_row("RECON") == "RECON_FALLBACK" and S.role_row("SUPPORT") == "SURVEY.support"
    assert S.role_row(None) is None


@pytest.mark.parametrize("containers,family", [
    (["Program X", "Chain 3 · fixes", "Audit 1 · general"], "AUDIT_REMED"),      # a Chain's audits are remediation
    (["Program X", "Waypoint 2"], "AUDIT_WAVE"),
    (["Program X", "Integration audit · wave 3"], "AUDIT_WAVE"),
    (["Program X", "Spec audit · U4"], "AUDIT_SPEC"),
    (["Program X", "Spec-set audit"], "AUDIT_SPEC"),
    (["Program X", "Consolidation · fidelity audit"], "AUDIT_CONSOL"),
    (["Program X", "Implementation U4", "Audit 1 · general · wave"], "AUDIT_IMPL"),
    (["Program X", "Working notes"], None), ([], None), (None, None),
])
def test_audit_family_from_containers(containers, family):
    assert S.audit_family(containers) == family


@pytest.mark.parametrize("role,family,row", [
    ("FINDINGS AUDITOR", "AUDIT_IMPL", "AUDIT_IMPL.findings"),
    ("FINDINGS_AUDITOR", "AUDIT_SPEC", "AUDIT_SPEC.findings"),
    ("ADJUDICATOR", "AUDIT_REMED", "AUDIT_REMED.adjudicator"),
    ("ADJUDICATOR", "AUDIT_WAVE", "AUDIT_WAVE"),                 # no such position there: the family alone
    ("ADJUDICATOR", None, None),
    ("FOCUSED AUDITOR", None, "AUDIT_REMED.focused"),           # the role fixes its family
    ("FOCUSED AUDITOR", "AUDIT_IMPL", "AUDIT_REMED.focused"),
    ("CLOSURE AUDITOR", None, "AUDIT_IMPL.closure"),
    ("WHOLE UNIT AUDITOR", None, "AUDIT_IMPL.single"),
    ("SPEC AUDITOR", None, "AUDIT_SPEC.single"),
    ("STRICTNESS", None, "AUDIT_SPEC.strictness"),
    ("CONSOLIDATION AUDITOR", None, "AUDIT_CONSOL.single"),
    ("READINESS_READER", "AUDIT_IMPL", "AUDIT_SPEC.readiness"),
    ("PIECE_CHECKER", "AUDIT_SPEC", "AUDIT_IMPL.piece_check"),
    ("GENERAL AUDITOR", "AUDIT_IMPL", "AUDIT_IMPL.single"),      # H04 explicitly declares the generic audit position.
    ("GENERAL AUDITOR", "AUDIT_REMED", "AUDIT_REMED"),
    ("GENERAL AUDITOR", None, None),
    ("AUDIT_IMPL.single", None, "AUDIT_IMPL.single"),            # direct codebook row code accepted directly
    ("IMPLEMENTER", "AUDIT_IMPL", "IMPL.primary"),               # a container never changes a non-auditor's row
])
def test_role_row_for_auditors(role, family, row):
    assert S.role_row(role, family=family) == row


def test_launch_stamp_writes_every_key_and_no_warning_on_the_normal_case():
    stamp, warnings = S.launch_stamp(launcher="oc_seat.quick", program="[ap:jzl9ng]", socket="ap:KNFM0Y")
    assert warnings == []
    assert stamp == {"stamp_v": 1, "row": None, "row_by": None, "leg": 1, "socket": "[ap:KNFM0Y]",
                     "launcher": "oc_seat.quick", "program": "[ap:JZL9NG]"}
    assert tuple(stamp) == S.LAUNCH_KEYS
    json.dumps(stamp)  # label- and metadata-safe


def test_launch_stamp_row_by_defaults_and_overrides():
    stamp, warnings = S.launch_stamp(launcher="oc_launch", row="CONDUCTOR")
    assert (stamp["row"], stamp["row_by"], warnings) == ("CONDUCTOR", "default", [])
    stamp, warnings = S.launch_stamp(launcher="oc_seat.dispatch", row="impl.primary", row_by="role")
    assert (stamp["row"], stamp["row_by"], warnings) == ("IMPL.primary", "role", [])
    stamp, warnings = S.launch_stamp(launcher="oc_seat.quick", row="MEASURE_HELPER", row_by="override")
    assert (stamp["row"], stamp["row_by"], warnings) == ("MEASURE_HELPER", "override", [])


def test_launch_stamp_warns_and_keeps_unknown_values():
    stamp, warnings = S.launch_stamp(launcher="oc_seat.nope", row="NOT.a_row", program="Program X",
                                     socket="3f3754e2", leg=0)
    assert stamp["launcher"] == "oc_seat.nope"
    assert stamp["row"] == "NOT.a_row" and stamp["row_by"] == "default"
    assert stamp["program"] == "Program X" and stamp["socket"] == "3f3754e2"
    assert stamp["leg"] == 0
    assert len(warnings) == 5
    line = S.warning_line(warnings, "launch stamp")
    assert line.startswith("⚠️") and "\n" not in line
    assert S.warning_line([]) is None
    stamp, warnings = S.launch_stamp(launcher="oc_seat.quick", row="UNCLEAR")
    assert stamp["row"] == "UNCLEAR" and any("reader-only" in w for w in warnings)


def test_claude_labels_keep_the_known_keys():
    stamp, _ = S.launch_stamp(launcher="oc_seat.fork_self")
    assert S.claude_labels(stamp) == {"stamp_v": 1, "leg": 1, "launcher": "oc_seat.fork_self"}
    assert S.read_launch_stamp(S.claude_labels(stamp))["socket"] is None
    assert S.claude_labels(None) == {}


def test_launch_stamp_never_raises_on_bad_input():
    stamp, warnings = S.launch_stamp(launcher=object(), row=["x"], row_by={}, program=7, socket=float("nan"), leg="x")
    assert set(stamp) == set(S.LAUNCH_KEYS)
    assert warnings
    json.dumps(stamp)


def test_send_stamp_shapes():
    stamp, warnings = S.send_stamp(kind="steer", sender="ses_abc", sender_kind="manager")
    assert warnings == []
    assert stamp == {"v": 1, "kind": "steer", "sender": "ses_abc", "sender_kind": "manager"}
    stamp, warnings = S.send_stamp(kind="follow-up", sender="terminal", sender_kind="unknown", leg=3,
                                   socket="[ap:knfm0y]", row="ANALYST.test_runner")
    assert warnings == []
    assert stamp == {"v": 1, "kind": "follow-up", "sender": "terminal", "sender_kind": "unknown", "leg": 3,
                     "socket": "[ap:KNFM0Y]", "row": "ANALYST.test_runner"}
    assert set(stamp) <= set(S.SEND_KEYS)


def test_send_stamp_null_kind_is_silent_and_unknowns_warn():
    stamp, warnings = S.send_stamp(kind=None, sender="host", sender_kind="host")
    assert stamp["kind"] is None and warnings == []
    stamp, warnings = S.send_stamp(kind="wake", sender="x", sender_kind="martian", leg="two")
    assert stamp["kind"] == "wake" and stamp["sender_kind"] == "martian" and stamp["leg"] == "two"
    assert len(warnings) == 3
    stamp, warnings = S.send_stamp(kind="unknown")
    assert stamp["kind"] == "unknown" and warnings


def test_read_launch_stamp_from_every_source():
    stamp, _ = S.launch_stamp(launcher="oc_seat.dispatch", row="IMPL.primary", row_by="role",
                              program="[ap:JZL9NG]", socket="[ap:KNFM0Y]")
    expected = {"v": 1, "row": "IMPL.primary", "row_by": "role", "leg": 1, "socket": "[ap:KNFM0Y]",
                "launcher": "oc_seat.dispatch", "program": "[ap:JZL9NG]", "warnings": []}
    record = {"id": "cc-1", "labels": {"title": "x", "kind": "worker", **stamp}}
    session = {"id": "ses_1", "metadata": {"program": "[ap:JZL9NG]", **stamp}}
    for source in (record, record["labels"], session, session["metadata"]):
        assert S.read_launch_stamp(source) == expected
    assert S.read_launch_stamp({"labels": {"title": "x"}}) is None
    assert S.read_launch_stamp({"metadata": {"program": "[ap:JZL9NG]"}}) is None
    assert S.read_launch_stamp(None) is None
    assert S.read_launch_stamp("labels") is None


def test_read_launch_stamp_keeps_unknown_values_with_warnings():
    out = S.read_launch_stamp({"stamp_v": 2, "row": "WHAT.ever", "launcher": "elsewhere", "leg": 1,
                               "socket": None, "program": None, "row_by": "guess"})
    assert out["v"] == 2 and out["row"] == "WHAT.ever" and out["launcher"] == "elsewhere"
    assert out["row_by"] == "guess"
    assert len(out["warnings"]) == 4


def test_read_send_stamp_from_every_source():
    stamp, _ = S.send_stamp(kind="relay", sender="cc-x", sender_kind="manager")
    expected = {"v": 1, "kind": "relay", "sender": "cc-x", "sender_kind": "manager", "leg": None, "socket": None,
                "row": None, "line": None, "warnings": []}
    sources = (
        {"input_id": "u1", "kind": "steer", "stamp": stamp},           # host receipt (its own kind is the method)
        {"id": "msg_1", "metadata": {"stamp": stamp}},                  # OpenCode message
        {"info": {"id": "msg_1", "metadata": {"stamp": stamp}}, "parts": []},
        {"id": "inb_1", "payload": {"metadata": {"stamp": stamp}}},     # pending inbox item
        stamp,
    )
    for source in sources:
        assert S.read_send_stamp(source) == expected
    assert S.read_send_stamp({"input_id": "u1", "kind": "steer"}) is None
    assert S.read_send_stamp({"metadata": {}}) is None
    assert S.read_send_stamp(None) is None


def test_read_send_stamp_invalid_receipt():
    out = S.read_send_stamp({"stamp": {"invalid": "stamp must be an object"}})
    assert out["kind"] is None
    assert out["warnings"] == ["stamp invalid at send: stamp must be an object"]


def test_readers_never_raise():
    class Weird(dict):
        def get(self, *a, **k):
            raise RuntimeError("boom")
    assert S.read_launch_stamp(Weird(stamp_v=1))["warnings"]
    assert S.read_send_stamp(Weird(v=1, kind="steer"))["warnings"]


# Relay series additions: existing test bodies above remain unchanged.
def test_relay_stamp_entries_are_additive_and_keep_the_family_order():
    import hashlib
    additions = {
        "IMPL.step_up": "takes a piece a cheaper implementer handed up",
        "IMPL.acceptance_tests": "writes a relay series' acceptance tests before its legs",
        "AUDIT_SPEC.readiness": "reads a plan as its implementer would, before the build (a relay series or an ordinary leg)",
        "AUDIT_IMPL.piece_check": "checks one finished relay piece before its dependants start",
    }
    roles = {"step down implementer": "IMPL.primary", "step up implementer": "IMPL.step_up",
             "series author": "SPEC_AUTHOR.write", "test author": "IMPL.acceptance_tests"}
    assert all(S.ROWS.get(k) == v for k, v in additions.items())
    assert all(S.ROLE_ROWS.get(k) == v for k, v in roles.items())
    assert "oc_relay" in S.LAUNCHERS
    # H04's JSON registry baseline preserves family order and the published labels. Later additive rows (the
    # allocator agent's MGR_TOOL.allocator, after MGR_TOOL.watch; the return door's launcher; the wall-clock
    # optimizer's ANALYST.wallclock and its role word; the side-channel veto seat's ANALYST.veto and its role word)
    # are left out of the frozen hash the same way.
    later = {"MGR_TOOL.allocator", "MGR_TOOL.inbox", "CONDUCTOR.fork", "ANALYST.wallclock", "ANALYST.veto"}
    old = {
        "ROWS": ({k: v for k, v in S.ROWS.items() if k not in additions and k not in later},
                 "1a5256318562432a0edccd401ba1dd98379559ad61eaeec44e562451edd5f49e"),
        "ROLE_ROWS": ({k: v for k, v in S.ROLE_ROWS.items() if k not in roles
                       and k not in ("wall-clock optimizer", "wall clock optimizer", "wallclock optimizer",
                                     "side channel veto")},
                      "ee09b8d8b32d1f3b8a5fa81b19992ed8f906445e4e0e0457d497b0667cc587b4"),
        "LAUNCHERS": (tuple(x for x in S.LAUNCHERS if x not in
                            ("oc_relay", "oc_seat.fork_self_conductor", "oc_seat.fork_return_conductor")),
                      "58ccd1abee9ebc3a069a9edbcc4c287cb08f6a2c9c414f54505929937f7e1460"),
        "T3_ROW_NAMES": (dict(S.T3_ROW_NAMES), "99a486a3c7fa8587a8dd06a55cbd70f8d64e2b573e3a55d029000c4e0b385a0d"),
    }
    for name, (value, expected) in old.items():
        assert hashlib.sha256(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest() == expected, name
    codes = list(S.ROWS)
    assert codes[codes.index("IMPL.revise") + 1:codes.index("RESEARCH")] == ["IMPL.step_up", "IMPL.acceptance_tests"]
    assert S.T3_ROW_NAMES == AMENDMENT_3
    assert S.t3_helper_row("IMPL.step_up") == "HELPER.Implementer"
    assert S.role_row("STEP_DOWN_IMPLEMENTER") == "IMPL.primary"
    assert S.role_row("STEP_UP_IMPLEMENTER") == "IMPL.step_up"
    stamp, warnings = S.launch_stamp(launcher="oc_relay", row="IMPL.step_up", row_by="override")
    assert stamp["row"] == "IMPL.step_up" and stamp["launcher"] == "oc_relay" and warnings == []


# --- H04 closure remediation (WO-1 / WO-2): live views, one snapshot per helper, fail-closed parity -------------


def _copy_live_registry(tmp_path, monkeypatch):
    """Point oc_stamp at an editable copy of the real registry; returns (path, data)."""
    source = Path(S.__file__).resolve().parents[1] / "config" / "stamp_rows.json"
    path = tmp_path / "stamp_rows.json"
    data = json.loads(source.read_text(encoding="utf-8"))
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    monkeypatch.setattr(S, "DEFAULT_ROLE_CODES_PATH", path)
    S.catalog()  # warm the stat-keyed cache on the temp path
    return path, data


def _rewrite_live_registry(path, data):
    """Rewrite the copy and bump st_mtime_ns, so the stat-keyed cache reloads in this already-imported process."""
    import os
    before = path.stat().st_mtime_ns
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    after = path.stat()
    os.utime(path, ns=(after.st_atime_ns, max(after.st_mtime_ns, before + 1_000_000)))


def test_h04_no_import_time_snapshot_and_the_five_views_are_read_only():
    from collections.abc import Mapping, Set
    assert not hasattr(S, "_INITIAL")
    for view in (S.T3_ROW_NAMES, S.ROLE_ROWS, S.AUDIT_ROLES):
        assert isinstance(view, Mapping)
        with pytest.raises(TypeError):
            view["IMPL"] = "forbidden"
        assert dict(view.items()) == dict(view)
        assert view == dict(view)
        assert view.get("IMPL") == dict(view).get("IMPL")
    for view in (S.READER_ONLY_ROWS, S.AUTO_HELPER_ROWS):
        assert isinstance(view, Set)
        with pytest.raises(TypeError):
            view["UNCLEAR"] = True
        assert set(view) == frozenset(view)
        assert view == set(view)
        assert len(view) == len(set(view))
    assert S.T3_ROW_NAMES.get("IMPL") == "Implementer"
    assert set(S.READER_ONLY_ROWS) == {"UNCLEAR", "MANAGER.native_subagent"}
    helpers = frozenset(f"HELPER.{name}" for name in dict.fromkeys(S.T3_ROW_NAMES.values()))
    assert frozenset(S.AUTO_HELPER_ROWS) == helpers


def test_h04_live_views_see_a_new_reader_only_row(tmp_path, monkeypatch):
    path, data = _copy_live_registry(tmp_path, monkeypatch)
    assert "IMPL.h04_reader" not in S.READER_ONLY_ROWS
    data["rows"]["IMPL.h04_reader"] = {"label": "reader-only witness", "reader_only": True}
    _rewrite_live_registry(path, data)
    assert "IMPL.h04_reader" in S.READER_ONLY_ROWS
    code, message = S.row_refusal("IMPL.h04_reader")
    assert code is None and "reader-only" in message
    stamp, warnings = S.launch_stamp(launcher="oc_seat.quick", row="IMPL.h04_reader")
    assert stamp["row"] == "IMPL.h04_reader"
    assert any("reader-only" in warning for warning in warnings)
    assert ".h04_reader" not in S.row_options()
    tagged = S.row_options(reader_only=True, verbose=True)
    assert "IMPL.h04_reader" in tagged and "(reader-only: never passed)" in tagged


def test_h04_live_t3_name_reaches_helper_views_and_rows(tmp_path, monkeypatch):
    path, data = _copy_live_registry(tmp_path, monkeypatch)
    assert "HELPER.Implementer" in S.AUTO_HELPER_ROWS
    data["families"]["IMPL"]["t3_name"] = "H04 Implementer Witness"
    _rewrite_live_registry(path, data)
    assert S.T3_ROW_NAMES["IMPL"] == "H04 Implementer Witness"
    assert "HELPER.H04 Implementer Witness" in S.AUTO_HELPER_ROWS
    assert "HELPER.Implementer" not in S.AUTO_HELPER_ROWS
    assert S.t3_helper_row("IMPL.primary") == "HELPER.H04 Implementer Witness"
    assert S.t3_helper_row("IMPL.primary") != "HELPER.Implementer"
    include_all = S.row_options(include_all=True)
    assert ".H04 Implementer Witness" in include_all
    assert ".Implementer" not in include_all


def test_h04_live_role_words_and_audit_roles_reach_role_row_and_rules(tmp_path, monkeypatch):
    import importlib
    rules = importlib.import_module("engine.meta.rules")
    path, data = _copy_live_registry(tmp_path, monkeypatch)
    data["role_words"]["h04 witness implementer"] = "IMPL.step_up"
    data["audit_roles"]["h04 verdict auditor"] = {"family": "AUDIT_WAVE", "position": "verdict_writer"}
    _rewrite_live_registry(path, data)
    assert S.ROLE_ROWS["h04 witness implementer"] == "IMPL.step_up"
    assert S.AUDIT_ROLES["h04 verdict auditor"] == ("AUDIT_WAVE", "verdict_writer")
    assert S.role_row("H04 WITNESS IMPLEMENTER") == "IMPL.step_up"
    assert S.role_row("H04 VERDICT AUDITOR") == "AUDIT_WAVE.verdict_writer"
    assert rules.word_row("H04 witness implementer") == "IMPL.step_up"
    assert rules.word_row("H04 verdict auditor") == "AUDIT_WAVE.verdict_writer"


def test_h04_allocator_block_loads_before_any_audit_fallback(tmp_path):
    corrupt = tmp_path / "stamp_rows.json"
    corrupt.write_text("{ not json", encoding="utf-8")
    for code in ("AUDIT_IMPL.findings", "AUDIT_FUTURE.adjudicator", "AUDIT", "AUDIT_WAVE.verdict_writer"):
        with pytest.raises(S.InvalidRoleCodesConfig):
            S.allocator_block(code, path=corrupt)
    with pytest.raises(S.InvalidRoleCodesConfig):
        S.allocator_block("AUDIT_IMPL.findings", path=tmp_path / "missing" / "stamp_rows.json")
    assert S.allocator_block(None) == "unknown" and S.allocator_block("  ") == "unknown"


def test_h04_registered_audit_row_honours_an_explicit_allocator_block(tmp_path, monkeypatch):
    import importlib
    rules = importlib.import_module("engine.meta.rules")
    path, data = _copy_live_registry(tmp_path, monkeypatch)
    data["rows"]["AUDIT_IMPL.findings"]["allocator_block"] = "helpers"
    _rewrite_live_registry(path, data)
    assert S.catalog()["AUDIT_IMPL.findings"].allocator_block == "helpers"
    assert S.allocator_block("AUDIT_IMPL.findings") == "helpers"
    assert rules.role_block("AUDIT_IMPL.findings") == "helpers"
    assert S.allocator_block("AUDIT_FUTURE.findings") == "findings"
    assert S.allocator_block("AUDIT_FUTURE.adjudicator") == "deciding"


def test_h04_registered_empty_telemetry_role_never_falls_through(tmp_path, monkeypatch):
    path, data = _copy_live_registry(tmp_path, monkeypatch)
    data["rows"]["IMPL.synthetic_empty"] = {"label": "explicitly silent", "telemetry_role": ""}
    data["rows"]["AUDIT_IMPL.synthetic_empty"] = {"label": "explicitly silent audit", "telemetry_role": ""}
    _rewrite_live_registry(path, data)
    assert S.catalog()["IMPL.synthetic_empty"].telemetry_role is None
    assert S.telemetry_role("IMPL.synthetic_empty") is None
    assert S.catalog()["AUDIT_IMPL.synthetic_empty"].telemetry_role is None
    assert S.telemetry_role("AUDIT_IMPL.synthetic_empty") is None
    # Unregistered sub-rows keep the family and AUDIT-position fallbacks they had.
    assert S.telemetry_role("IMPL.unlisted_h04_position") == "IMPLEMENTER"
    assert S.telemetry_role("AUDIT_FUTURE.findings") == "FINDINGS AUDITOR"
    assert S.telemetry_role("AUDIT_FUTURE.adjudicator") == "ADJUDICATOR"
    assert S.telemetry_role("AUDIT_FUTURE.unlisted_h04_position") == "AUDITOR"


def test_h04_catalog_telemetry_and_allocator_parity_across_all_rows():
    catalog = S.catalog()
    descriptor = S.descriptor_dict()
    assert len(catalog) == 128
    telemetry_mismatch = [(code, role.telemetry_role, S.telemetry_role(code))
                          for code, role in catalog.items() if role.telemetry_role != S.telemetry_role(code)]
    block_mismatch = [(code, role.allocator_block, S.allocator_block(code))
                      for code, role in catalog.items() if role.allocator_block != S.allocator_block(code)]
    descriptor_mismatch = [code for code, role in catalog.items()
                           if descriptor["rows"][code]["telemetry_role"] != role.telemetry_role
                           or descriptor["rows"][code]["allocator_block"] != role.allocator_block]
    assert telemetry_mismatch == []
    assert block_mismatch == []
    assert descriptor_mismatch == []
    assert list(descriptor["rows"]) == list(catalog)
