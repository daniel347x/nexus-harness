"""The memory adapter delegates to the existing native Neon owners, without touching a live host."""
import json
from pathlib import Path
import uuid

import pytest

import background_seat_policy
import oc_agy
import oc_backend
import oc_desk
import oc_seat
from memory import seats


EID = "agy-11111111-2222-4333-8444-555555555555"
MID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"


@pytest.fixture
def native_memory(tmp_path, monkeypatch):
    source = tmp_path / "source"
    (source / "agents/memory").mkdir(parents=True)
    (source / "agents/prompts/overlays").mkdir(parents=True)
    (source / "agents/memory/desk.md").write_text("The whole Desk doctrine.\n")
    (source / "agents/prompts/overlays/agy_quick_runtime.md").write_text("The native runtime overlay.\n")
    first_path = tmp_path / "first-inputs" / f"{EID}.json"
    monkeypatch.setattr(oc_seat, "first_input_path", lambda sid: first_path)
    # Admission has its own tests; this fixture isolates the new adapter from that policy.
    monkeypatch.setattr(background_seat_policy, "check_launch", lambda **kw: None)
    calls = []

    class Host:
        def call(self, verb, **kw):
            assert verb == "antigravity"
            operation = kw.pop("operation")
            calls.append((operation, kw))
            if operation == "launch":
                assert json.loads(first_path.read_text())["message_id"] == MID
                return {"execution_id": EID}
            if operation == "send":
                return {"execution_id": EID, "message_uuid": kw["message_uuid"],
                        "original": kw["original"], "submitted": kw["submitted"], "status": "accepted"}
            raise AssertionError(operation)

    host = Host()

    def connect():
        assert first_path.is_file(), "The exact first input must precede host contact."
        return host

    monkeypatch.setattr(oc_agy, "connect", connect)
    monkeypatch.setattr(oc_agy, "wait_ready", lambda h, sid: {"execution_id": sid, "generation": 1})
    return source, tmp_path / "run", first_path, host, calls


def start_memory(native_memory, **overrides):
    source, folder, first_path, host, calls = native_memory
    return seats.start_seat(
        "desk", folder, lambda sid: f"Work on the isolated run as {sid}.",
        agent="quick-neon-xhigh", model="antigravity/gemini-4-neon", effort="xhigh", context_target=0.6,
        repo_root=source, new_execution_id=lambda: EID, message_uuid=MID,
        extra_labels={"run": "DK-proof", "desk": "Desk proof", "kind": "manager",
                      "lifetime_class": "manager", "accounting_owner": "manager"}, **overrides)


def test_memory_neon_preallocates_native_ids_without_host_contact(monkeypatch):
    monkeypatch.setattr(oc_agy, "connect", lambda: pytest.fail("An id allocation contacted the host."))
    eid, mid = seats.new_input_ids("quick-neon-xhigh")
    assert oc_agy.exact_id(eid) == eid
    assert str(uuid.UUID(mid)) == mid


def test_memory_neon_preserves_doctrine_birth_and_exact_first_input(native_memory):
    result = start_memory(native_memory)
    source, folder, first_path, host, calls = native_memory
    assert result == {"execution_id": EID, "message_uuid": MID}
    assert [op for op, _ in calls] == ["launch", "send"]
    launch, send = calls[0][1], calls[1][1]
    assert launch["host_uuid"] == EID[4:] and launch["model"] == "gemini-4-neon"
    assert launch["effort"] == "xhigh" and launch["agent"] == "quick-neon-xhigh"
    assert launch["context_target"] == 0.6
    assert launch["doctrine_source"] == str(source / "agents/memory/desk.md")
    assert launch["system_prompt"].startswith("The whole Desk doctrine.")
    assert "The native runtime overlay." in launch["system_prompt"]
    assert str(folder) in launch["system_prompt"]
    assert launch["program"] is launch["socket"] is launch["parent"] is None
    labels = launch["labels"]
    assert {key: labels[key] for key in
            ("kind", "memory_role", "lifetime_class", "accounting_owner", "launcher", "row", "run", "desk")} == {
        "kind": "desk", "memory_role": "desk", "lifetime_class": "job", "accounting_owner": "desk",
        "launcher": "memory.desk", "row": "MGR_TOOL", "run": "DK-proof", "desk": "Desk proof"}
    assert json.loads(labels["native_context_reference"])
    saved = json.loads(first_path.read_text())
    assert saved["backend"] == "antigravity" and saved["session"] == EID and saved["message_id"] == MID
    assert saved["system_prompt"] == launch["system_prompt"] and saved["directory"] == str(folder)
    assert send["execution_id"] == EID and send["message_uuid"] == MID
    assert send["original"] == send["submitted"] == saved["text"]
    assert send["stamp"] == saved["stamp"]


def test_memory_neon_start_gate_refusal_propagates_without_send(native_memory, monkeypatch):
    source, folder, first_path, host, calls = native_memory

    def closed(verb, **kw):
        calls.append((kw["operation"], kw))
        raise oc_backend.SeatError("Neon start gate is closed.", code="neon_gate_closed")

    monkeypatch.setattr(host, "call", closed)
    monkeypatch.setattr(oc_agy, "wait_ready", lambda *a: pytest.fail("Readiness after a refused launch."))
    with pytest.raises(oc_backend.SeatError, match="start gate is closed"):
        start_memory(native_memory)
    assert [op for op, _ in calls] == ["launch"]
    assert first_path.is_file()


def test_memory_neon_lost_registration_queries_the_same_id_without_relaunch(native_memory, monkeypatch):
    source, folder, first_path, host, calls = native_memory
    original = host.call

    def lost(verb, **kw):
        if kw["operation"] == "launch":
            calls.append(("launch", kw))
            raise oc_backend.SeatError("Registration reply was lost.", lost=True)
        if kw["operation"] == "state":
            calls.append(("state", kw))
            assert kw["execution_id"] == EID
            return {"execution_id": EID}
        return original(verb, **kw)

    monkeypatch.setattr(host, "call", lost)
    assert start_memory(native_memory)["execution_id"] == EID
    assert [op for op, _ in calls] == ["launch", "state", "send"]


def test_memory_neon_registration_unknown_retains_first_input_without_send(native_memory, monkeypatch):
    source, folder, first_path, host, calls = native_memory

    def missing(verb, **kw):
        calls.append((kw["operation"], kw))
        if kw["operation"] == "launch":
            raise oc_backend.SeatError("Registration reply was lost.", lost=True)
        assert kw["operation"] == "state"
        return None

    monkeypatch.setattr(host, "call", missing)
    with pytest.raises(oc_backend.SeatError, match="retain its first-input record"):
        start_memory(native_memory)
    assert [op for op, _ in calls] == ["launch", "state"] and first_path.is_file()


def test_neon_desk_caller_delegates_to_the_existing_record_reader_and_keeps_own_run(monkeypatch):
    import oc_managers
    seen = []
    monkeypatch.setattr(oc_managers, "caller_identity",
                        lambda: {"conversation": EID, "backend": "antigravity", "kind": "worker"})

    def read(backend, sid):
        seen.append((backend, sid))
        return {"labels": {"kind": "desk", "memory_role": "desk", "run": "DK-own"}}

    monkeypatch.setattr(oc_managers, "read_own", read)
    assert seats.caller_details()["category"] == "desk"
    assert oc_desk.caller_allowed("DK-own") is None
    assert oc_desk.caller_allowed("DK-other") == "a Desk may write only its own run"
    assert seen == [("antigravity", EID)] * 3


def test_ordinary_neon_worker_does_not_gain_desk_write_authority():
    details = lambda: seats.caller_details(
        identity_reader=lambda: {"conversation": EID, "backend": "antigravity", "kind": "worker"},
        record_reader=lambda *args: {"labels": {"kind": "seat"}})
    assert details()["category"] == "other"
    assert oc_desk.caller_allowed("DK-own", caller_details=details) == "caller category other may not write Desk records"


def test_only_the_desk_configuration_moves_to_neon():
    cfg = json.loads((Path(__file__).resolve().parents[1] / "config/memory.json").read_text())
    assert cfg["seats"]["desk"] == {
        "agent": "quick-neon-xhigh", "model": "antigravity/gemini-4-neon",
        "effort": "xhigh", "context_target": 0.6}
    for kind in ("proxy", "claim_writer"):
        assert cfg["seats"][kind]["agent"] == "quick-sol61-xhigh"
        assert cfg["seats"][kind]["model"] == "openai/gpt-6.1-sol"
    assert cfg["desk_reports"]["writer"] == "quick-sol61-xhigh"
    assert cfg["seats"]["company_helper_agent"] == "quick-sol61-medium"
