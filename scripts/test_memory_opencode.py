"""Backend-neutral memory seats use existing launch, identity, wait and offer owners."""
import json
from pathlib import Path

import pytest

import oc_backend
import oc_client
import oc_desk
import oc_seat
from engine.seats import batch
from memory import config, seats
from test_oc_seat_stamp import runtime


def test_memory_agent_keeps_doctrine_run_and_preallocated_native_input(tmp_path, monkeypatch):
    folder = tmp_path / "agents/memory"
    folder.mkdir(parents=True)
    (folder / "desk.md").write_text("The Desk doctrine, unchanged.")
    monkeypatch.setattr(seats, "new_input_ids", lambda agent: ("ses_unused", "msg_unused"))
    calls = []
    def start(**kw):
        calls.append(kw)
        assert kw["first_message"]("ses_pinned") == "You are the desk (session ses_pinned).\n\nWork as ses_pinned."
        return "ses_pinned"
    got = seats.start_seat(
        "desk", tmp_path, lambda sid: f"Work as {sid}.",
        agent="quick-grok47sub-xhigh", model="anthropic/claude-opus-5-5",
        effort="xhigh", context_target=0.9, repo_root=tmp_path,
        extra_labels={"run": "DK-test", "desk": "Desk-001"},
        new_execution_id=lambda: "ses_pinned", message_uuid="msg_pinned", quick_start=start)
    assert got == {"execution_id": "ses_pinned", "message_uuid": "msg_pinned"}
    call, = calls
    assert call["session_id"] == "ses_pinned" and call["message_id"] == "msg_pinned"
    assert "The Desk doctrine, unchanged." in call["system_prompt"]
    assert call["directory"] == str(tmp_path) and call["socket"] is None
    assert call["kind"] == "desk" and call["default_row"] == "MGR_TOOL"
    expected = {"run": "DK-test", "desk": "Desk-001", "kind": "desk", "memory_role": "desk",
                "lifetime_class": "job", "accounting_owner": "desk", "launcher": "memory.desk",
                "row": "MGR_TOOL", "row_by": "default"}
    assert {key: call["extra_metadata"][key] for key in expected} == expected


@pytest.mark.parametrize(("kind", "owner"), [
    ("desk", "desk"), ("proxy", "desk"), ("claim-writer", "memory"), ("engine-daily", "engine"),
])
def test_opencode_memory_kinds_keep_registry_birth_owner(runtime, monkeypatch, tmp_path, kind, owner):
    folder = tmp_path / "agents/memory"
    folder.mkdir(parents=True)
    (folder / f"{kind}.md").write_text(f"The {kind} doctrine.")
    monkeypatch.setattr(seats, "new_input_ids", lambda agent: ("ses_test", "msg_memory"))
    monkeypatch.setattr(oc_seat, "seat_backend", lambda *a: "opencode")
    monkeypatch.setattr(oc_seat, "agent_model", lambda a: "xai/grok-4.7#xhigh")
    monkeypatch.setattr(oc_seat, "wait_quick_mcp", lambda **kw: None)
    monkeypatch.setattr(oc_seat, "oc_request", lambda *a: (204, None))
    got = seats.start_seat(
        kind, tmp_path, "Use the existing memory assignment.",
        agent="quick-grok47sub-xhigh", effort="xhigh", repo_root=tmp_path,
        extra_labels={"run": "DK-registry", "kind": "manager", "lifetime_class": "manager",
                      "accounting_owner": "manager"})
    assert got == {"execution_id": "ses_test", "message_uuid": "msg_memory"}
    backend, written = runtime["stamps"][0]
    assert backend == "opencode"
    assert written["lifetime_class"] == "job" and written["accounting_owner"] == owner
    assert written["accounting_owner"] != "manager"
    assert written["kind"] == kind and written["memory_role"] == kind
    assert written["launcher"] == f"memory.{kind}"
    assert written["row"] == "MGR_TOOL" and written["row_by"] == "default"
    assert written["run"] == "DK-registry"


@pytest.mark.parametrize("kind", ["desk", "proxy"])
def test_memory_desk_named_model_exclusions_precede_effects(tmp_path, kind):
    with pytest.raises(oc_backend.SeatError, match="Neon"):
        seats.start_seat(kind, tmp_path, "Do nothing.", agent="quick-neon-xhigh", repo_root=tmp_path)


@pytest.mark.parametrize("kind", ["desk", "proxy"])
def test_gpt_desk_and_proxy_use_the_existing_opencode_launcher(tmp_path, monkeypatch, kind):
    folder = tmp_path / "agents/memory"
    folder.mkdir(parents=True)
    (folder / f"{kind}.md").write_text(f"The {kind} doctrine.")
    monkeypatch.setattr(seats, "new_input_ids", lambda agent: ("ses_test", "msg_memory"))
    monkeypatch.setattr(oc_seat, "record_first_input", lambda *a, **kw: None)
    monkeypatch.setattr(seats, "_verify_persisted_first_input", lambda *a, **kw: None)
    calls = []
    got = seats.start_seat(
        kind, tmp_path, "Launch proof only.", agent="quick-sol61-xhigh",
        effort="xhigh", repo_root=tmp_path,
        quick_start=lambda **kw: calls.append(kw) or kw["session_id"])
    assert got == {"execution_id": "ses_test", "message_uuid": "msg_memory"}
    assert calls[0]["agent"] == "quick-sol61-xhigh" and calls[0]["variant"] == "xhigh"
    assert calls[0]["kind"] == kind and calls[0]["launcher"] == f"memory.{kind}"


def test_opencode_caller_uses_native_metadata_and_keeps_own_run():
    who = {"conversation": "ses_desk", "kind": "worker", "backend": "opencode"}
    reads = []
    def read(backend, sid):
        reads.append((backend, sid))
        return {"metadata": {"kind": "desk", "memory_role": "desk", "run": "DK-own"}}
    identity = lambda: seats.caller_details(identity_reader=lambda: who, record_reader=read)
    assert identity()["category"] == "desk"
    assert oc_desk.caller_allowed("DK-own", caller_details=identity) is None
    assert "own run" in oc_desk.caller_allowed("DK-other", caller_details=identity)
    assert set(reads) == {("opencode", "ses_desk")}


def test_ordinary_opencode_worker_keeps_other_category_for_hand_started_runs():
    got = seats.caller_details(
        identity_reader=lambda: {"conversation": "ses_worker", "kind": "worker", "backend": "opencode"},
        record_reader=lambda *a: {"metadata": {"kind": "seat"}})
    assert got["category"] == "other"


@pytest.mark.parametrize("extra_birth", [
    {}, {"kind": "manager", "lifetime_class": "manager", "accounting_owner": "manager"},
])
def test_inline_quick_installs_doctrine_before_exact_input(runtime, monkeypatch, tmp_path, extra_birth):
    seen = []
    monkeypatch.setattr(oc_seat, "seat_backend", lambda *a: "opencode")
    monkeypatch.setattr(oc_seat, "agent_model", lambda a: "xai/grok-4.7#xhigh")
    monkeypatch.setattr(oc_seat, "wait_quick_mcp", lambda **kw: seen.append(("mcp", kw)))
    def request(method, path, body):
        seen.append(("doctrine", body))
        return 204, None
    monkeypatch.setattr(oc_seat, "oc_request", request)
    monkeypatch.setattr(oc_seat, "send", lambda sid, text, **kw: seen.append(("send", sid, text, kw)))
    sid = oc_seat.start_quick(
        agent="quick-grok47sub-xhigh", socket=None, first_message=lambda sid: f"Batch for {sid}.",
        system_prompt="The memory doctrine.", directory=str(tmp_path), lookup_conductor=False,
        session_id="ses_test", message_id="msg_exact", title="Desk-001",
        launcher="memory.desk", default_row="MGR_TOOL", kind="desk",
        extra_metadata={"kind": "desk", "memory_role": "desk", "lifetime_class": "job", "run": "DK-own",
                        **extra_birth})
    assert sid == "ses_test"
    assert [item[0] for item in seen] == ["mcp", "doctrine", "send"]
    assert seen[-1][2] == "Batch for ses_test." and seen[-1][3]["id"] == "msg_exact"
    written = runtime["stamps"][0][1]
    assert written["kind"] == "desk" and written["run"] == "DK-own"
    assert written["launcher"] == "memory.desk" and written["row"] == "MGR_TOOL"
    assert written["accounting_owner"] == "desk" and written["lifetime_class"] == "job"
    saved = json.loads(oc_seat.first_input_path(sid).read_text())
    assert saved["system_prompt"] == "The memory doctrine."
    assert saved["message_id"] == "msg_exact" and saved["directory"] == str(tmp_path)


@pytest.mark.parametrize(("state", "wanted"), [("pending", "accepted"), ("delivered", "accepted"),
                                               ("missing", "absent")])
def test_offer_reconciles_exact_opencode_input(monkeypatch, state, wanted):
    calls = []
    monkeypatch.setattr(oc_client, "prompt_evidence",
                        lambda sid, mid: (calls.append((sid, mid)) or state, {"id": mid}))
    assert batch._host_receipt("ses_desk", "msg_exact") == wanted
    assert calls == [("ses_desk", "msg_exact")]


def test_offer_unreadable_opencode_input_is_not_absent(monkeypatch):
    def unread(*args):
        raise OSError("unread")
    monkeypatch.setattr(oc_client, "prompt_evidence", unread)
    assert batch._host_receipt("ses_desk", "msg_exact") == "error"


def test_inline_first_input_recovery_reinstalls_doctrine_before_same_id_send(monkeypatch, tmp_path):
    seen = []
    oc_seat.record_first_input("ses_memory", "opencode", "The first batch.", {}, socket=None,
                              message_id="msg_first", system_prompt="The original doctrine.",
                              directory=str(tmp_path))
    monkeypatch.setattr(oc_seat, "oc_get", lambda *a: {"model": {"providerID": "xai", "id": "grok-4.7"}})
    monkeypatch.setattr(oc_seat, "prompt_evidence", lambda *a: ("missing", None))
    monkeypatch.setattr(oc_seat, "oc_inbox", lambda *a: [])
    monkeypatch.setattr(oc_seat, "oc_recent_messages", lambda *a: [])
    monkeypatch.setattr(oc_seat, "wait_quick_mcp", lambda **kw: seen.append(("mcp", kw)))
    monkeypatch.setattr(oc_seat, "oc_request",
                        lambda method, path, body: (seen.append(("doctrine", body)) or 204, None))
    monkeypatch.setattr(oc_seat, "send", lambda sid, text, **kw: seen.append(("send", sid, text, kw)))
    monkeypatch.setattr(oc_seat, "confirm_prompt", lambda *a: ("delivered", "confirmed"))
    got = oc_seat.finish_first_input("ses_memory", out=lambda *a: None)
    assert got["sent"] and got["message_id"] == "msg_first"
    assert [row[0] for row in seen] == ["mcp", "doctrine", "send"]
    assert seen[1][1] == {"value": "The original doctrine."}
    assert seen[2][3]["id"] == "msg_first"


def test_crunch_memory_choices_are_below_the_user_overlay(tmp_path, monkeypatch):
    import claude_crunch
    monkeypatch.setattr(claude_crunch, "_read", lambda: {
        "memory_seats": {"desk": {"agent": "quick-grok47sub-xhigh"}}})
    defaults = tmp_path / "defaults.json"
    defaults.write_text(json.dumps({"seats": {"desk": {"model": "anthropic/claude-opus-5-5", "effort": "xhigh"}}}))
    user = tmp_path / "user.json"
    got = config.load(defaults, user_path=user)
    assert got["seats"]["desk"]["agent"] == "quick-grok47sub-xhigh"
    user.write_text(json.dumps({"seats": {"desk": {"agent": None, "effort": "high"}}}))
    got = config.load(defaults, user_path=user)
    assert got["seats"]["desk"]["agent"] is None and got["seats"]["desk"]["effort"] == "high"
    user.write_text(json.dumps({"seats": {"desk": {"model": "anthropic/claude-opus-5-5"}}}))
    assert "agent" not in config.load(defaults, user_path=user)["seats"]["desk"]


def test_explicit_overlay_environment_is_local_to_that_caller(tmp_path, monkeypatch):
    defaults = tmp_path / "defaults.json"
    defaults.write_text(json.dumps({"nexus_data": str(tmp_path / "normal")}))
    isolated = tmp_path / "isolated.json"
    isolated.write_text(json.dumps({"nexus_data": str(tmp_path / "isolated")}))
    monkeypatch.setenv("OC_MEMORY_CONFIG", str(isolated))
    assert config.load(defaults)["nexus_data"] == str(tmp_path / "isolated")
    other = tmp_path / "explicit.json"
    other.write_text(json.dumps({"nexus_data": str(tmp_path / "explicit")}))
    assert config.load(defaults, user_path=other)["nexus_data"] == str(tmp_path / "explicit")
