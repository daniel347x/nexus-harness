"""The handoff and step kind lookup uses the caller's first-class program identity."""
import asyncio
import copy
import json
from types import SimpleNamespace

import pytest

import conductor_bookkeeping as B

P = "[ap:X]"
UUID = "92727be9-dc9c-4fba-95ce-523fa67b4806"
STATE = "[ap:STATE1]"
QUICK_NOTE = "policy:\n  profile: quick\nquick_state:\n  state: running\n"
FULL_NOTE = 'program_interface:\n  state: "[ap:STATE1]"\npolicy:\n  profile: minimal\n'


class KindRoom:
    def __init__(self, kind="quick", *, answer=None):
        self.kind, self.answer, self.calls = kind, answer, []

    def program(self, handle):
        self.calls.append(handle)
        if self.answer is not None:
            return copy.deepcopy(self.answer)
        assert handle == P, "Room must receive the caller's bracketed program handle."
        return {"ok": True, "data": {"kind": self.kind}}

    def policy(self, handle, **kwargs):
        assert handle == P
        return {"ok": True, "data": {"policy": {"profile": self.kind}}}

    def tenures(self, *args, **kwargs):
        return {"ok": True, "items": [], "has_more": False}


class KindWorkflowy:
    def __init__(self, kind, *, resolution=None):
        self.note = QUICK_NOTE if kind == "quick" else FULL_NOTE
        self.calls, self.reads = [], []
        self.resolution = resolution if resolution is not None else {"success": True, "ap_id": P, "uuid": UUID}
        self.root = {
            "id": UUID,
            # A title is not identity authority, even if it carries an AP-ID.
            "name": "[ap:WRONG] Program",
            "note": self.note,
            "children": [{
                "id": "state-uuid", "ap_id": STATE, "name": f"{STATE} ⚙️ ConductorState",
                "note": "conductor_state:\n  version: 1\n  next_step: Continue the work.\n",
            }],
        }

    async def read_note(self, handle):
        self.reads.append(handle)
        return self.root["name"], self.note

    async def call(self, family, verb, params):
        self.calls.append((family, verb, copy.deepcopy(params)))
        assert family == "node"
        if verb == "resolve":
            if isinstance(self.resolution, Exception):
                raise self.resolution
            return json.dumps(self.resolution)
        assert verb == "scry", "The kind lookup must not write anything."
        return {"success": True, "root": copy.deepcopy(self.root)}


def kind_runtime(monkeypatch, kind="quick", *, resolution=None):
    monkeypatch.setattr(B, "_room_tenures", lambda program: [])
    return SimpleNamespace(
        wf=KindWorkflowy(kind, resolution=resolution), room=KindRoom(kind),
        store=SimpleNamespace(read=lambda *args: []),
        bookkeeping=SimpleNamespace(get_baton=lambda *args: None),
    )


@pytest.mark.parametrize("kind", ["quick", "full"])
def test_scried_root_without_ap_id_uses_the_caller_handle(monkeypatch, kind):
    runtime = kind_runtime(monkeypatch, kind)
    assert "ap_id" not in runtime.wf.root
    context = asyncio.run(B._light_context(P, runtime))
    assert context["state"]["kind"] == kind
    assert runtime.room.calls == [P]
    assert context["root"]["ap_id"] == UUID  # The global scry projection is deliberately unchanged.
    assert all(verb == "scry" for _family, verb, _params in runtime.wf.calls)


@pytest.mark.parametrize("handle", [UUID, UUID[:8]])
@pytest.mark.parametrize("detail", [False, True])
def test_uuid_program_uses_the_node_resolver_ap_id(monkeypatch, handle, detail):
    identity = {"ap_id": P, "uuid": UUID}
    resolution = {"success": True, **({"detail": identity} if detail else identity)}
    runtime = kind_runtime(monkeypatch, resolution=resolution)
    context = asyncio.run(B._light_context(handle, runtime))
    assert context["program"] == P
    assert runtime.room.calls == [P]
    assert runtime.wf.calls[0] == ("node", "resolve", {"node_handle": handle})


@pytest.mark.parametrize("resolution,reason", [
    ({"success": False, "error": {"code": "not_found", "message": "The node is absent."}}, "The node is absent."),
    ({"success": True, "uuid": UUID, "ap_id": "no anchor point available",
      "name": "[ap:X] This title must not supply an identity."}, "without a bracketed AP-ID"),
    (RuntimeError("The identity resolver is unavailable."), "The identity resolver is unavailable."),
])
def test_unresolved_program_names_the_reason_and_never_asks_room(monkeypatch, resolution, reason):
    runtime = kind_runtime(monkeypatch, resolution=resolution)
    with pytest.raises(B.BookkeepingError) as caught:
        asyncio.run(B._light_context(UUID[:8], runtime))
    assert caught.value.code == "state_invalid"
    assert reason in str(caught.value)
    assert runtime.room.calls == []
    assert runtime.wf.calls == [("node", "resolve", {"node_handle": UUID[:8]})]


@pytest.mark.parametrize("data", [None, {"kind": "quick"}])
def test_room_invalid_argument_is_not_reported_as_no_kind(data):
    message = "A program handle must be bracketed; this is Room's own refusal."
    room = KindRoom(answer={
        "ok": False, "data": data, "error": {"code": "invalid_argument", "message": message},
    })
    with pytest.raises(B.BookkeepingError) as caught:
        B._program_is_quick(P, room=room)
    assert caught.value.code == "state_invalid"
    assert "invalid_argument" in str(caught.value) and message in str(caught.value)
    assert "no authoritative program kind" not in str(caught.value)
    assert room.calls == [P]


def test_ok_room_answer_without_kind_is_the_no_kind_case():
    with pytest.raises(B.BookkeepingError, match="Room has no authoritative program kind"):
        B._program_is_quick(P, room=KindRoom(answer={"ok": True, "data": {}}))


def test_ok_room_answer_with_unrelated_coverage_error_keeps_its_kind():
    room = KindRoom(answer={
        "ok": True, "data": {"kind": "full"},
        "error": {"code": "unknown_coverage", "message": "The acting Conductor is unknown."},
    })
    assert B._program_is_quick(P, room=room) is False


def test_room_exception_names_the_original_failure():
    class BrokenRoom:
        def program(self, handle):
            raise RuntimeError("The Room store is unreadable.")

    with pytest.raises(B.BookkeepingError, match="The Room store is unreadable"):
        B._program_is_quick(P, room=BrokenRoom())
