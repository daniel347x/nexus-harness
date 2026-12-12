"""Immutable H19 P2 acceptance tests, independent of the Stage 2 reason track.

Problem objects supplied to the resolver are literal wire objects here. This
file deliberately does not require P5's future problem_obj producer.
"""
from __future__ import annotations

from dataclasses import FrozenInstanceError
from types import SimpleNamespace as NS

import pytest


UUID = "264034ef-5869-4883-96a3-67129eb9dfbe"
SID = "cc-" + UUID
OTHER = "cc-364034ef-5869-4883-96a3-67129eb9dfbe"
PROGRAM = "[ap:PROG01]"
SOCKET = "[ap:SOCK01]"
RESOLVE_CODES = (
    "unheld", "meta_not_supplied", "program_not_found", "program_read_failed", "program_sealed",
    "no_registry_row", "holder_not_live", "holder_unknown", "socket_not_found", "socket_read_failed",
    "conflicting_programs", "partial_backend_coverage", "session_state_unknown", "open_leg_unknown",
    "socket_landed", "newest_session_ended", "no_sessions_on_socket", "session_not_found",
    "session_read_failed", "backend_unreadable", "registry_unreadable", "session_ended",
)


def address_codec():
    from engine.seats import address
    assert hasattr(address, "parse_address"), "H19 requires the canonical address parser"
    return address


@pytest.mark.parametrize("raw,kind,value", [
    ("program:[ap:ABC]", "program", "[ap:ABC]"),
    ("socket:[ap:ABC]", "socket", "[ap:ABC]"),
    ("role:allocator", "role", "allocator"),
    ("manager", "manager", "manager"),
    ("dan", "dan", "dan"),
    ("session:" + SID, "session", SID),
    ("turn:" + SID + "@message_A/call-9", "turn", SID + "@message_A/call-9"),
    ("view:vw_0123456789abcdef", "view", "vw_0123456789abcdef"),
])
def test_all_eight_canonical_address_kinds_round_trip(raw, kind, value):
    address = address_codec()
    assert {member.value for member in address.AddressKind} == {
        "program", "socket", "role", "manager", "dan", "session", "turn", "view"}
    parsed = address.parse_address(raw, roles=["allocator"])
    assert isinstance(parsed, address.Address)
    assert parsed.kind == address.AddressKind(kind)
    assert (parsed.canonical, parsed.value) == (raw, value)
    if kind in ("session", "turn"):
        assert parsed.session_ref.canonical_id == SID
    else:
        assert parsed.session_ref is None
    if kind == "turn":
        assert (parsed.message_id, parsed.call_id) == ("message_A", "call-9")
    else:
        assert parsed.message_id is parsed.call_id is None
    formatted_value = SID if kind == "turn" else parsed.value
    assert address.format_address(parsed.kind, formatted_value,
                                  message_id=parsed.message_id, call_id=parsed.call_id) == raw
    assert address.parse_address(raw, allowed_kinds=[parsed.kind]) == parsed
    with pytest.raises(FrozenInstanceError):
        parsed.canonical = "changed"


def test_turn_without_call_and_all_runtime_session_addresses():
    address = address_codec()
    for sid in (SID, "agy-" + UUID, "ses_abcdefghijkl"):
        assert address.parse_address("session:" + sid).session_ref.canonical_id == sid
        turn = address.parse_address("turn:" + sid + "@message")
        assert (turn.message_id, turn.call_id) == ("message", None)
        assert address.format_address("turn", sid, message_id="message") == turn.canonical


@pytest.mark.parametrize("raw", [
    UUID, "session:" + UUID, "[ap:ABC]", "ap:ABC", "allocator", "program:[ap:AB]",
    "session:cc-malformed", "view:not_a_view", "turn:" + SID + "@has space",
])
def test_address_parser_refuses_only_noncanonical_shapes_from_the_locked_contract(raw):
    address = address_codec()
    with pytest.raises(ValueError):
        address.parse_address(raw)


def test_address_kind_role_and_opencode_length_constraints_are_explicit():
    address = address_codec()
    with pytest.raises(ValueError):
        address.parse_address("role:undeclared", roles=["allocator"])
    with pytest.raises(ValueError):
        address.parse_address("dan", allowed_kinds=[address.AddressKind.PROGRAM])
    assert address.parse_address("session:ses_abcd").session_ref.canonical_id == "ses_abcd"
    with pytest.raises(ValueError):
        address.parse_address("session:ses_abcd", min_opencode_len=12)
    with pytest.raises(ValueError):
        address.format_address("session", UUID)


def spy_parser(monkeypatch, consumer):
    address = address_codec()
    original = address.parse_address
    calls = []

    def parse(raw, **kwargs):
        calls.append((raw, kwargs))
        return original(raw, **kwargs)

    for name, value in list(vars(consumer).items()):
        if value is original:
            monkeypatch.setattr(consumer, name, parse)
    monkeypatch.setattr(address, "parse_address", parse)
    return calls


def test_mail_recipient_delegates_with_twelve_character_opencode_floor_and_preserves_hints(monkeypatch):
    from engine.msg import vocab
    calls = spy_parser(monkeypatch, vocab)
    assert vocab.parse_recipient("program:[ap:abc]") == "program:[ap:ABC]"
    assert vocab.parse_recipient("session:ses_abcdefghijkl") == "session:ses_abcdefghijkl"
    with pytest.raises(vocab.InvalidRecipient):
        vocab.parse_recipient("session:ses_abcdefghijk")
    with pytest.raises(vocab.InvalidRecipient, match="role:allocator"):
        vocab.parse_recipient("allocator", roles=["allocator"])
    with pytest.raises(vocab.InvalidRecipient, match="session:"):
        vocab.parse_recipient(SID)
    with pytest.raises(vocab.InvalidRecipient):
        vocab.parse_recipient("session:" + UUID)
    with pytest.raises(vocab.InvalidRecipient):
        vocab.parse_recipient("role:missing", roles=["allocator"])
    assert any(raw == "session:ses_abcdefghijkl" and options.get("min_opencode_len") == 12
               for raw, options in calls)


def test_mark_subject_delegates_and_keeps_its_domain_error_and_model_form(monkeypatch):
    from engine.mark import addresses
    calls = spy_parser(monkeypatch, addresses)
    for raw in ("program:[ap:ABC]", "session:" + SID, "turn:" + SID + "@message/call",
                "view:vw_0123456789abcdef"):
        assert addresses.validate_subject(raw) == raw
    assert addresses.validate_subject("model:openai/gpt-6.1-sol") == "model:openai/gpt-6.1-sol"
    for raw in (UUID, "session:" + UUID, "program:[ap:AB]"):
        with pytest.raises(addresses.MarkAddressError):
            addresses.validate_subject(raw)
    assert calls, "Mark subjects must use the canonical address parser"


def resolver_environment(monkeypatch):
    from engine.meta import rules
    from engine.meta.views import coverage_entry
    from engine.seats import address

    coverage = {backend: coverage_entry("ok") for backend in ("claude", "opencode", "antigravity", "workflowy")}
    program = NS(tenures=[], coverage=dict(coverage), reading=NS(
        status=rules.ConductorStatus.NO_ROW, tenure=None, why="没有持有人"))
    session = NS(id=SID, backend="claude", coverage=dict(coverage), socket=None, program=None,
                 lifecycle_state="ended", state="ended", role="worker", place="UNPLACED")
    socket = NS(problems=[], coverage=dict(coverage), sessions=[], program=None, open_leg=True)
    failures = {}

    def read(kind, value):
        if kind in failures:
            raise failures[kind]
        return {"program": program, "socket": socket, "session": session}[kind]

    meta = NS(program=lambda value, **kwargs: read("program", value),
              socket=lambda value, **kwargs: read("socket", value),
              session=lambda value, **kwargs: read("session", value))
    seats = NS(store=None, roles=NS(roles={"allocator": object()}, role=lambda name: None),
               holder=lambda role: None, health=lambda role: NS(state="absent"))
    monkeypatch.setattr(address, "tenure_of", lambda store, handle: None)
    monkeypatch.setattr(rules, "acting_conductor", lambda view: view.reading)
    return address, seats, meta, program, socket, session, failures


@pytest.mark.parametrize("case", [
    "unheld_role", "unheld_manager", "no_meta_program", "no_meta_socket", "no_meta_session",
    "missing_program", "failed_program", "sealed_program", "empty_registry", "ended_holder", "unknown_holder",
    "missing_socket", "failed_socket", "silent_socket", "unknown_socket_session", "unknown_open_leg",
    "landed_socket", "ended_socket_session", "empty_socket",
    "missing_session", "failed_session", "silent_session", "unknown_session", "ended_session",
    "failed_session_registry", "silent_session_registry",
])
def test_every_nonlive_resolution_branch_has_a_closed_reason_code(monkeypatch, case):
    from engine.meta import NoSuchProgram, NoSuchSession, NoSuchSocket, rules
    from engine.meta.views import coverage_entry

    address, seats, meta, program, socket, session, failures = resolver_environment(monkeypatch)
    raw, supplied_meta = "program:" + PROGRAM, meta
    if case == "unheld_role":
        raw = "role:allocator"
    elif case == "unheld_manager":
        raw = "manager"
    elif case.startswith("no_meta_"):
        raw = {"no_meta_program": "program:" + PROGRAM, "no_meta_socket": "socket:" + SOCKET,
               "no_meta_session": "session:" + SID}[case]
        supplied_meta = None
    elif case == "missing_program":
        failures["program"] = NoSuchProgram("不存在")
    elif case == "failed_program":
        failures["program"] = OSError("读取失败")
    elif case in ("sealed_program", "ended_holder", "unknown_holder"):
        program.reading.status = {
            "sealed_program": rules.ConductorStatus.SEALED,
            "ended_holder": rules.ConductorStatus.NOT_LIVE,
            "unknown_holder": rules.ConductorStatus.UNKNOWN,
        }[case]
    elif case in ("missing_socket", "failed_socket", "silent_socket", "unknown_socket_session",
                  "unknown_open_leg", "landed_socket", "ended_socket_session", "empty_socket"):
        raw = "socket:" + SOCKET
        if case == "missing_socket":
            failures["socket"] = NoSuchSocket("不存在")
        elif case == "failed_socket":
            failures["socket"] = OSError("读取失败")
        elif case == "silent_socket":
            socket.coverage["antigravity"] = coverage_entry("silent")
        elif case != "empty_socket":
            socket.sessions = [session]
            session.lifecycle_state = "UNKNOWN" if case == "unknown_socket_session" else "ended"
            socket.open_leg = None if case == "unknown_open_leg" else case != "landed_socket"
    elif case in ("failed_session_registry", "silent_session_registry"):
        raw = "session:" + SID
        session.program = PROGRAM
        session.lifecycle_state = "open"
        if case == "failed_session_registry":
            failures["program"] = OSError("读取失败")
        else:
            program.coverage["workflowy"] = coverage_entry("silent")
            program.reading.status = rules.ConductorStatus.UNKNOWN
    else:
        raw = "session:" + SID
        if case == "missing_session":
            failures["session"] = NoSuchSession("不存在")
        elif case == "failed_session":
            failures["session"] = OSError("读取失败")
        elif case == "silent_session":
            session.coverage["claude"] = coverage_entry("silent")
        elif case == "unknown_session":
            session.lifecycle_state = "UNKNOWN"
    result = address.resolve(seats, raw, meta=supplied_meta)
    assert result.status != address.ResolveStatus.LIVE and result.session is None
    assert hasattr(result, "reason_code"), "Every non-LIVE resolution needs a machine reason"
    assert result.reason_code in RESOLVE_CODES
    assert isinstance(result.reason, str)


def test_resolver_codes_are_the_exact_closed_export_and_default_is_additive():
    from engine.seats import address
    assert getattr(address, "RESOLVE_REASON_CODES", None) == RESOLVE_CODES
    assert address.Resolved("literal", "session").reason_code is None


def test_socket_conflict_is_detected_from_the_code_not_english_detail(monkeypatch):
    address, seats, meta, _, socket, _, _ = resolver_environment(monkeypatch)
    socket.problems = [{"code": "conflicting_programs", "detail": {"message": "此套接字属于两个程序"}}]
    result = address.resolve(seats, "socket:" + SOCKET, meta=meta)
    assert result.status == address.ResolveStatus.CONFLICT
    assert result.session is None
    assert getattr(result, "reason_code", None) == "conflicting_programs"


def test_unrelated_problem_with_old_english_words_is_not_a_conflict(monkeypatch):
    address, seats, meta, _, socket, _, _ = resolver_environment(monkeypatch)
    socket.problems = [{"code": "stale_source", "detail": "different programs"}]
    result = address.resolve(seats, "socket:" + SOCKET, meta=meta)
    assert result.status != address.ResolveStatus.CONFLICT
    assert getattr(result, "reason_code", None) in RESOLVE_CODES
