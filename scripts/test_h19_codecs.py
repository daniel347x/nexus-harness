"""Immutable H19 P1 acceptance tests: locked Brief [ap:WQO4VR] rev 2, sections 3.1–3.5 and 6.

This track needs only the four standalone codecs. It does not import the Stage 2
reason producers or another H19 test file. Missing exports fail during a test,
not during collection, so the unimplemented base has an ordinary red receipt.
"""
from __future__ import annotations

from dataclasses import FrozenInstanceError
from datetime import date, datetime, timedelta, timezone
import importlib
import importlib.util
import json
from pathlib import Path
import subprocess
import textwrap

import pytest


UUID = "264034ef-5869-4883-96a3-67129eb9dfbe"
SCRIPTS = Path(__file__).resolve().parent


def codec(name):
    assert importlib.util.find_spec(name) is not None, f"H19 requires the {name} codec"
    return importlib.import_module(name)


def exported(module, name):
    assert hasattr(module, name), f"H19 requires {module.__name__}.{name}"
    return getattr(module, name)


@pytest.mark.parametrize(
    "raw,kind,canonical,core",
    [
        ("[ap:K7M2QF]", "ap", "[ap:K7M2QF]", "K7M2QF"),
        ("ap:k7m2qf", "ap", "[ap:K7M2QF]", "K7M2QF"),
        ("[ap:abc]", "ap", "[ap:ABC]", "ABC"),
        (UUID.upper(), "uuid", UUID, UUID),
        ("3f3754e2", "uuid8", "3f3754e2", "3f3754e2"),
        ("3F3754E2", "uuid8", "3f3754e2", "3f3754e2"),
        ("[ap:3f3754e2]", "ap", "[ap:3F3754E2]", "3F3754E2"),
    ],
)
def test_handle_precedence_and_frozen_result(raw, kind, canonical, core):
    ids = codec("anchor_ids")
    parsed = exported(ids, "parse_handle")(raw)
    assert exported(ids, "HANDLE_KINDS") == ("ap", "uuid", "uuid8")
    assert isinstance(parsed, exported(ids, "Handle"))
    assert (parsed.kind, parsed.canonical, parsed.core_or_hex) == (kind, canonical, core)
    assert ids.try_parse_handle(raw) == parsed
    with pytest.raises(FrozenInstanceError):
        parsed.canonical = "changed"


@pytest.mark.parametrize("raw", [None, "", "K7M2QF", "[ap:AB]", "[ap:A_B]", "not a handle", "3f3754e"])
def test_strict_handle_refusal_and_nonraising_boundary(raw):
    ids = codec("anchor_ids")
    parse = exported(ids, "parse_handle")
    with pytest.raises(ValueError):
        parse(raw)
    assert ids.try_parse_handle(raw) is None


def test_ap_citations_are_ordered_deduplicated_and_not_a_names_identity():
    ids = codec("anchor_ids")
    find = exported(ids, "find_ap_citations")
    text = "Read [ap:k7m2qf], then [ap:ABC], then [ap:K7M2QF] and [ap:XYZ]."
    assert find(text) == ("[ap:K7M2QF]", "[ap:ABC]", "[ap:XYZ]")
    assert ids.own_ap("A report citing [ap:K7M2QF]") is None
    assert ids.own_ap("⚡ [ap:ABC] A report citing [ap:K7M2QF]") == "[ap:ABC]"
    assert ids.leading_ap("⚡ [ap:ABC] Report")[1] == "ABC"
    assert ids.ap_core("ap:k7m2qf") == "K7M2QF"
    assert ids.ap_core(UUID) is None
    assert ids.canonical_ap("[k7m2qf]") == "[ap:K7M2QF]"
    assert ids.lookup_ap("[ap:ABC]", [
        {"id": UUID, "name": "[ap:ABC] Its own identity"},
        {"id": "other", "name": "Only a citation [ap:ABC]"},
    ])["match_count"] == 1


def test_anchor_descriptor_is_the_locked_json_grammar():
    ids = codec("anchor_ids")
    descriptor = exported(ids, "grammar_descriptor")()
    assert descriptor == {
        "schema_version": 1,
        "handle_kinds": ["ap", "uuid", "uuid8"],
        "ap_pattern": r"\[ap:([A-Za-z0-9]{3,})\]",
        "ap_min_core_len": 3,
        "uuid_pattern": r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
        "uuid8_pattern": r"[0-9a-f]{8}",
    }
    assert json.loads(json.dumps(descriptor)) == descriptor


@pytest.mark.parametrize(
    "backend,native,agent,canonical",
    [
        ("claude", UUID, None, "cc-" + UUID),
        ("claude", UUID, "worker_A-9", "cc-" + UUID + "/agent-worker_A-9"),
        ("antigravity", UUID, None, "agy-" + UUID),
        ("opencode", "ses_Alpha12345678", None, "ses_Alpha12345678"),
    ],
)
def test_session_references_round_trip_all_backends_and_claude_subagents(backend, native, agent, canonical):
    ids = codec("session_ids")
    assert ids.BACKENDS == ("claude", "antigravity", "opencode")
    assert dict(ids.PREFIXES) == {"claude": "cc-", "antigravity": "agy-", "opencode": "ses_"}
    assert dict(ids.PREFIX_TO_BACKEND) == {value: key for key, value in ids.PREFIXES.items()}
    with pytest.raises(TypeError):
        ids.PREFIXES["claude"] = "other-"
    with pytest.raises(TypeError):
        ids.PREFIX_TO_BACKEND["cc-"] = "other"
    ref = ids.parse_session_id(canonical)
    assert isinstance(ref, ids.SessionRef)
    assert (ref.backend, ref.native_id, ref.agent_id, ref.canonical_id) == (backend, native, agent, canonical)
    assert ids.format_session_id(backend, native, agent_id=agent) == canonical
    assert ids.backend_of(canonical) == backend
    assert ids.backend_of_or_none(canonical) == backend
    with pytest.raises(FrozenInstanceError):
        ref.backend = "changed"


@pytest.mark.parametrize("raw", [UUID, "cc-" + UUID.upper(), "agy-" + UUID.upper(), "other-" + UUID,
                                     "ses_abc", "cc-malformed", None])
def test_runtime_session_parser_never_admits_bare_or_malformed_ids(raw):
    ids = codec("session_ids")
    with pytest.raises(ValueError):
        ids.parse_session_id(raw)
    with pytest.raises(ValueError):
        ids.backend_of(raw)
    assert ids.backend_of_or_none(raw) is None


def test_session_subagent_and_opencode_length_options_are_explicit():
    ids = codec("session_ids")
    subagent = "cc-" + UUID + "/agent-a"
    with pytest.raises(ValueError):
        ids.parse_session_id(subagent, allow_subagent=False)
    assert ids.parse_session_id("ses_abcd").canonical_id == "ses_abcd"
    with pytest.raises(ValueError):
        ids.parse_session_id("ses_abcdefghijk", min_opencode_len=12)
    assert ids.parse_session_id("ses_abcdefghijkl", min_opencode_len=12).backend == "opencode"
    for agent in ("", "has space", "a:b", "x" * 257):
        with pytest.raises(ValueError):
            ids.format_session_id("claude", UUID, agent_id=agent)
    with pytest.raises(ValueError):
        ids.format_session_id("unknown", UUID)


def test_claude_bare_uuid_adapter_is_an_explicit_host_ingress_boundary():
    ids = codec("session_ids")
    assert ids.prefix_claude_host_uuid(UUID) == "cc-" + UUID
    for value in ("cc-" + UUID, UUID.upper(), "not a UUID"):
        with pytest.raises(ValueError):
            ids.prefix_claude_host_uuid(value)
    with pytest.raises(ValueError):
        ids.parse_session_id(UUID)


def test_antigravity_exact_identity_and_prefix_boundaries():
    ids = codec("session_ids")
    assert ids.parse_agy_id("agy-" + UUID) == UUID
    for value in (UUID, "cc-" + UUID, "agy-" + UUID.upper()):
        with pytest.raises(ValueError):
            ids.parse_agy_id(value)
    for width in (8, 9, 16, 31, 32):
        raw = "A" * width
        assert ids.parse_agy_prefix(raw) == raw.lower()
        assert ids.parse_agy_prefix("agy-" + raw) == raw.lower()
    assert ids.parse_agy_prefix("agy-" + UUID) == UUID.replace("-", "")
    for value in ("a" * 7, "a" * 33, "agy-xyzxyzxy"):
        with pytest.raises(ValueError):
            ids.parse_agy_prefix(value)


def test_input_uuid_and_opencode_message_identity():
    ids = codec("session_ids")
    assert ids.parse_input_id(UUID) == UUID
    assert ids.parse_input_id("msg_A-b_9") == "msg_A-b_9"
    for value in (UUID.upper(), "msg_", "msg_" + "a" * 257, "msg_has space"):
        with pytest.raises(ValueError):
            ids.parse_input_id(value)
    with pytest.raises(ValueError):
        ids.parse_input_id("msg_A-b_9", allow_opencode_msg=False)


@pytest.mark.parametrize("ordinal,sub,title,stamp", [
    (1, "", "Manager-Session-001", "001"),
    (390, "b", "Manager-Session-390-b", "390-b"),
    (1000, "", "Manager-Session-1000", "1000"),
])
def test_manager_identity_is_frozen_orderable_and_has_one_spelling(ordinal, sub, title, stamp):
    ids = codec("manager_session_ids")
    value = ids.ManagerSessionId(ordinal, sub)
    assert ids.parse_manager_session(title) == value
    assert ids.format_manager_session(value) == title
    assert ids.format_manager_session(ordinal, sub) == title
    assert ids.format_short_stamp(value) == stamp
    assert ids.ManagerSessionId(ordinal, sub) < ids.ManagerSessionId(ordinal + 1)
    with pytest.raises(FrozenInstanceError):
        value.ordinal = 2


def test_manager_identity_validates_only_the_locked_ordinal_and_subordinal_grammar():
    ids = codec("manager_session_ids")
    for ordinal, sub in ((0, ""), (-1, ""), (True, ""), (1, "ab"), (1, "A"), (1, "é")):
        with pytest.raises(ValueError):
            ids.ManagerSessionId(ordinal, sub)
    for raw in ("Manager-Session-000", "Manager-Session-084-ab", "84b"):
        with pytest.raises(ValueError):
            ids.parse_manager_session(raw)
    for raw in ("84", "084-b", "84b", "084.B"):
        parsed = ids.parse_manager_session(raw, allow_bare=True)
        assert parsed == ids.ManagerSessionId(84, "" if raw == "84" else "b")


def test_manager_dock_identity_is_leading_but_historical_import_can_find_a_citation():
    ids = codec("manager_session_ids")
    expected = ids.ManagerSessionId(390, "b")
    assert ids.extract_from_dock_name("[ap:ABC] Manager-Session-390-b · A working title") == expected
    assert ids.extract_from_dock_name("Manager-Session-390-b · A working title") == expected
    assert ids.extract_from_dock_name("Archive citing Manager-Session-390-b") is None
    assert ids.import_historical_title("Old note: Manager-Session-390-b, then Manager-Session-400.") == expected


@pytest.mark.parametrize("kind", ["DR", "CLM", "DK", "CW"])
@pytest.mark.parametrize("suffix", ["007", "1042", "052321"])
def test_memory_identity_preserves_kind_calendar_and_unbounded_suffix(kind, suffix):
    ids = codec("memory.ids")
    assert ids.MEMORY_ID_KINDS == ("DR", "CLM", "DK", "CW")
    assert ids.COUNTER_KINDS == frozenset({"DR", "CLM"})
    assert ids.RUN_KINDS == frozenset({"DK", "CW"})
    raw = f"{kind}-20261211-{suffix}"
    parsed = ids.parse_id(raw, expected_kind=kind)
    assert isinstance(parsed, ids.MemoryId)
    assert (parsed.kind, parsed.day, parsed.seq_str, parsed.seq_int, parsed.canonical) == (
        kind, "20261211", suffix, int(suffix), raw)
    assert ids.is_valid(raw, expected_kind=kind) is True
    with pytest.raises(FrozenInstanceError):
        parsed.seq_str = "changed"


@pytest.mark.parametrize("raw", ["DR-20260230-001", "DR-20261301-001", "DR-20261211-01",
                                     "OTHER-20261211-001", None])
def test_memory_identity_rejects_invalid_dates_widths_and_kinds(raw):
    ids = codec("memory.ids")
    with pytest.raises(ValueError):
        ids.parse_id(raw)
    assert ids.is_valid(raw) is False


def test_memory_counter_and_utc_run_minting_and_finding_do_not_truncate():
    ids = codec("memory.ids")
    assert ids.format_id("DR", "20261211", 7) == "DR-20261211-007"
    assert ids.format_id("CLM", date(2026, 12, 11), 1042) == "CLM-20261211-1042"
    with pytest.raises(ValueError):
        ids.format_id("DR", "20261211", 0)
    with pytest.raises(ValueError):
        ids.parse_id("DR-20261211-007", expected_kind="CLM")
    local = datetime(2026, 12, 10, 22, 23, 21, tzinfo=timezone(-timedelta(hours=7)))
    for kind in ("DK", "CW"):
        raw = ids.format_run_id(kind, local)
        assert raw == f"{kind}-20261211-052321"
        assert ids.parse_id(raw).seq_str == "052321"
    text = "Read DR-20261211-1000 and CLM-20261211-1234, then DK-20261211-052321 and CW-20261211-052321."
    assert tuple(value.canonical for value in ids.find_ids(text)) == (
        "DR-20261211-1000", "CLM-20261211-1234", "DK-20261211-052321", "CW-20261211-052321")
    assert tuple(value.canonical for value in ids.find_ids(text, kind="CLM")) == ("CLM-20261211-1234",)


@pytest.mark.parametrize("name", ["session_ids", "manager_session_ids", "memory.ids"])
def test_other_codec_grammar_descriptors_are_json_serializable(name):
    descriptor = codec(name).grammar_descriptor()
    assert isinstance(descriptor, dict)
    assert json.loads(json.dumps(descriptor)) == descriptor


def test_four_standalone_codecs_import_and_execute_under_isolated_system_python():
    program = textwrap.dedent(
        """
        import builtins
        import importlib
        import json
        import sys
        sys.path.insert(0, sys.argv[1])
        allowed = set(sys.stdlib_module_names) | {
            "anchor_ids", "session_ids", "manager_session_ids", "memory"
        }
        original = builtins.__import__
        def stdlib_only(name, *args, **kwargs):
            assert not name or name.split(".")[0] in allowed, "Non-stdlib import: " + name
            return original(name, *args, **kwargs)
        builtins.__import__ = stdlib_only
        modules = [importlib.import_module(name) for name in (
            "anchor_ids", "session_ids", "manager_session_ids", "memory.ids"
        )]
        for module in modules:
            json.dumps(module.grammar_descriptor())
        assert modules[0].parse_handle("3f3754e2").kind == "uuid8"
        assert modules[1].parse_session_id("ses_abcd").backend == "opencode"
        assert modules[2].parse_manager_session("Manager-Session-001").ordinal == 1
        assert modules[3].parse_id("DR-20261211-1000").seq_int == 1000
        assert not any(name == "engine" or name.startswith("engine.") for name in sys.modules)
        """
    )
    result = subprocess.run(
        ["/usr/bin/python3", "-I", "-B", "-c", program, str(SCRIPTS)],
        capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
