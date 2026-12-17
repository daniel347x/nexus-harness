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
