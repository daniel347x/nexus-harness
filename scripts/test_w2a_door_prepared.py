"""Immutable T4: strictly additive prepared delivery and separate consumption proof.

Fixtures speak the certified public OpenCode message and native-host protocols.
They do not implement a Door method or a consumption classifier.
"""
from __future__ import annotations

import asyncio
import copy
from pathlib import Path
import uuid

import pytest

import oc_client
from engine import door as door_module
from engine.door import AgyAdapter, ClaudeAdapter, Door, Native, OpenCodeAdapter, SEND_BUSY
from engine.store import Store


SID = "ses_w2aacceptance0001"
CLAUDE = "cc-11111111-2222-4333-8444-555555555555"
AGY = "agy-11111111-2222-4333-8444-555555555555"
MID = "msg_w2aacceptance0001"
BODY = "The exact prepared body"
MAIL_META = {"mail_id": 17, "mail_kind": "notice", "author_kind": "system_notice", "sender_addr": "engine"}


def _user(mid=MID, text=BODY):
    return {"id": mid, "type": "user", "text": text, "time": {"created": 1000}}


def _assistant(*, error=None, content=(), output=0, reasoning=0, mid="msg_assistant0001"):
    return {
        "id": mid, "type": "assistant", "content": list(content), "error": error,
        "tokens": {"input": 20, "output": output, "reasoning": reasoning, "cache": {"read": 0, "write": 0}},
        "time": {"created": 1001, "completed": 1002},
    }


def _open_code(monkeypatch, rows, *, evidence="delivered", busy=False, unreadable=False):
    prompts = []

    def messages(*args, **kwargs):
        if unreadable:
            raise OSError("The private history fixture is unreadable")
        return copy.deepcopy(rows)

    def get(path, **kwargs):
        if path.split("?", 1)[0] == "/api/session/active":
            return {SID: {"busy": True}} if busy else {}
        if path.split("?", 1)[0] == f"/api/session/{SID}/message":
            return messages()
        if path == f"/api/session/{SID}":
            return {"id": SID, "state": "ended", "status": "failed"}
        if path == f"/api/session/{SID}/inbox":
            return [_user()] if evidence == "pending" else []
        raise AssertionError(f"Unexpected private OpenCode read: {path}")

    def raw(method, path, *args, **kwargs):
        assert method == "GET", "A consumption lookup must not write native input"
        if "/message" in path:
            return 200, {"data": messages(), "nextCursor": None}
        return 200, get(path, **kwargs)

    def prompt(session, text, delivery=None, resume=None, *, id=None, metadata=None):
        prompts.append(dict(session=session, text=text, delivery=delivery, resume=resume, id=id, metadata=metadata))
        return 200, _user(id, text)

    monkeypatch.setattr(oc_client, "oc_messages", messages)
    monkeypatch.setattr(oc_client, "oc_recent_messages", lambda *args, **kwargs: list(reversed(messages())))
    monkeypatch.setattr(oc_client, "oc_get", get)
    monkeypatch.setattr(oc_client, "oc_raw", raw)
    monkeypatch.setattr(oc_client, "oc_status", lambda: (True, {SID: "busy"} if busy else {}))
    monkeypatch.setattr(oc_client, "oc_prompt", prompt)
    monkeypatch.setattr(
        oc_client, "prompt_evidence",
        lambda session, mid: (evidence, _user(mid)) if evidence != "missing" else ("missing", None),
    )
    return prompts


@pytest.mark.parametrize("error", [
    "provider.invalid-request: HTTP 400",
    {"name": "provider.invalid-request", "message": "provider.invalid-request: The provider rejected the request"},
    {"message": "HTTP 400 Bad Request"},
], ids=["provider code and HTTP status", "structured provider code", "HTTP status"])
def test_opencode_look_zero_output_400_consumed_guard_018_witness(monkeypatch, error):
    _open_code(monkeypatch, [_user(), _assistant(error=error)])
    result = OpenCodeAdapter().look(SID, MID)
    assert result.state == "delivered" and result.text == BODY
    assert result.consumed_state == "not_consumed"
    assert result.evidence and result.evidence["error"]


@pytest.mark.parametrize("content,output,reasoning", [
    ([{"type": "text", "text": "A real model response"}], 0, 0),
    ([{"type": "reasoning", "text": "Actual model reasoning"}], 0, 0),
    ([{"type": "tool", "id": "call_one", "name": "a_tool", "state": {"status": "completed"}}], 0, 0),
    ([], 1, 0),
    ([], 0, 1),
], ids=["text", "reasoning", "tool call", "output tokens", "reasoning tokens"])
def test_opencode_consumption_requires_positive_output_in_the_correct_input_span(monkeypatch, content, output, reasoning):
    rows = [_user(), _assistant(content=content, output=output, reasoning=reasoning)]
    prompts = _open_code(monkeypatch, rows)
    assert OpenCodeAdapter().look(SID, MID).consumed_state == "consumed"
    assert prompts == []


@pytest.mark.parametrize("case,expected", [
    ("no following step", "unknown"),
    ("ambiguous server error", "unknown"),
    ("next input owns output", "unknown"),
    ("zero-output failure then next input", "not_consumed"),
    ("later output in same span", "consumed"),
    ("unreadable history", "unknown"),
], ids=["absent step", "ambiguous failure", "next-user boundary", "400 before next user",
        "later same-input output", "unreadable history"])
def test_ended_sessions_and_later_inputs_never_fabricate_consumption(monkeypatch, case, expected):
    failure = _assistant(error="provider.invalid-request HTTP 400")
    output = _assistant(content=[{"type": "text", "text": "A later response"}], mid="msg_assistant0002")
    rows = [_user()]
    if case == "ambiguous server error":
        rows.append(_assistant(error="HTTP 500 with no model response"))
    elif case == "next input owns output":
        rows.extend([_user("msg_otherinput0001", "A different input"), output])
    elif case == "zero-output failure then next input":
        rows.extend([failure, _user("msg_otherinput0001", "A different input"), output])
    elif case == "later output in same span":
        rows.extend([failure, output])
    _open_code(monkeypatch, rows, unreadable=case == "unreadable history")
    assert OpenCodeAdapter().look(SID, MID).consumed_state == expected


def test_opencode_pending_and_missing_are_admission_facts_not_consumption(monkeypatch):
    _open_code(monkeypatch, [], evidence="pending")
    result = OpenCodeAdapter().look(SID, MID)
    assert result.state == "pending" and result.consumed_state == "not_consumed"
    _open_code(monkeypatch, [], evidence="missing")
    assert OpenCodeAdapter().look(SID, MID) is None


class PreparedBackend:
    def __init__(self, backend):
        self.backend = backend
        self.once_per_id = backend == "opencode"
        self.calls = []
        self.held = {}

    def mint(self):
        return "msg_fixture000001" if self.backend == "opencode" else str(uuid.uuid4())

    def send_prepared(self, session, message, *, message_id, when, stamp=None, mail_meta=None, resume=False):
        self.calls.append(("prepared", dict(
            session=session, message=message, message_id=message_id, when=when,
            stamp=stamp, mail_meta=mail_meta, resume=resume,
        )))
        self.held[message_id] = message
        return Native("delivered", "The private runtime admitted this input", message, consumed_state="unknown")

    def send(self, session, message, *, message_id, stamp, when):
        self.calls.append(("legacy", dict(session=session, message=message, message_id=message_id, when=when)))
        self.held[message_id] = message
        return Native("delivered", "Legacy admission", message)

    def look(self, session, message_id):
        if message_id not in self.held:
            return None
        return Native("delivered", "Exact receipt", self.held[message_id], consumed_state="unknown")


def test_door_send_prepared_additive_and_legacy_preserved():
    assert OpenCodeAdapter.once_per_id is True
    assert ClaudeAdapter.once_per_id is False and AgyAdapter.once_per_id is False
    with Store.memory() as store:
        backends = {name: PreparedBackend(name) for name in ("claude", "opencode", "antigravity")}
        attached = []

        def forbidden_attach(*args, **kwargs):
            attached.append((args, kwargs))
            raise AssertionError("Prepared bodies must not be recomposed or attach a digest")

        door = Door(store, backends, attach=forbidden_attach)
        for backend, session in (("claude", CLAUDE), ("opencode", SID), ("antigravity", AGY)):
            mid = door.mint_id(session)
            result = door.send_prepared(
                session, BODY, message_id=mid, when="now", stamp={"kind": "steer"},
                mail_meta=MAIL_META, resume=True,
            )
            assert result.state == "delivered"
            sent = backends[backend].calls[-1][1]
            assert sent["message"] == BODY and sent["message_id"] == mid
            assert sent["mail_meta"] == MAIL_META and sent["resume"] is True
            assert door.once_per_id(session) is (backend == "opencode")
            assert door.look(session, mid).consumed_state == "unknown"
            assert door.look(session, "an absent native id") is None
        assert attached == []
        assert store.read("SELECT COUNT(*) FROM engine_once")[0][0] == 0
        legacy = Door(store, backends)
        first = legacy.send(CLAUDE, "Legacy message", key="legacy:one", label="Inbox-037")
        assert first.state == "delivered"
        assert legacy.send(CLAUDE, "Legacy message", key="legacy:one", label="Inbox-037") == first
        assert legacy.receipt("legacy:one") == first
        assert legacy.settle("legacy:one", gone=lambda session: False) == first
        assert len([call for call in backends["claude"].calls if call[0] == "legacy"]) == 1
        assert store.read("SELECT COUNT(*) FROM engine_once")[0][0] == 1
        old_native = Native("delivered", "The original positional shape")
        assert old_native.text is None and old_native.code is None and old_native.consumed_state is None


def test_opencode_prepared_idle_busy_is_pre_input_and_never_uses_the_native_queue(monkeypatch):
    prompts = _open_code(monkeypatch, [_user()], busy=True)
    adapter = OpenCodeAdapter()
    idle = adapter.send_prepared(SID, BODY, message_id=MID, when="idle", stamp=None, mail_meta=MAIL_META)
    assert idle.state == "refused" and idle.code == SEND_BUSY and prompts == []
    now = adapter.send_prepared(SID, BODY, message_id=MID, when="now", stamp={"kind": "steer"}, mail_meta=MAIL_META)
    assert now.state == "delivered" and len(prompts) == 1
    assert prompts[0]["delivery"] == "steer" and prompts[0]["id"] == MID
    # Legacy idle delivery keeps its old queue behavior under A3.
    _open_code(monkeypatch, [], evidence="pending", busy=True)
    legacy_prompts = []
    real_prompt = oc_client.oc_prompt

    def record(*args, **kwargs):
        legacy_prompts.append(kwargs)
        return real_prompt(*args, **kwargs)

    monkeypatch.setattr(oc_client, "oc_prompt", record)
    assert adapter.send(SID, BODY, message_id="msg_legacy000001", when="idle", stamp=None).state == "pending"
    assert legacy_prompts[0]["delivery"] == "queue"


@pytest.mark.exclusive
def test_claude_native_receipt_keeps_mail_metadata_separate_from_the_eight_key_stamp(tmp_path):
    from claude_headless.host import validate_stamp
    from test_claude_headless_supervision import setup, cleanup

    async def run():
        host, session, _ = await setup(tmp_path)
        try:
            stamp = {f"field_{number}": f"Value {number}" for number in range(8)}
            assert validate_stamp(stamp) == stamp
            mid = str(uuid.uuid4())
            receipt = await session.send(mid, BODY, BODY, stamp=stamp, mail_meta=MAIL_META)
            assert receipt["stamp"] == stamp
            assert receipt["mail"] == MAIL_META and receipt["author_kind"] == MAIL_META["author_kind"]
            durable = session.store.get("receipts", session.sid, mid)
            assert durable["mail"] == MAIL_META and durable["stamp"] == stamp
        finally:
            await cleanup(host)
    asyncio.run(run())


def test_neon_resume_frontend_keeps_reopen_false_and_typed_resume_failure(monkeypatch):
    import oc_agy
    import oc_backend
    from test_engine_door import FakeAgyHost
    assert hasattr(oc_agy, "resume_frontend"), "P4 must add the detached, same-execution frontend resume API"
    host = FakeAgyHost()
    host.record.update(owner="collected", state="closed", ready=False, setup_complete=False)
    monkeypatch.setattr(oc_backend, "connect", lambda *args, **kwargs: host)
    result = oc_agy.resume_frontend(AGY, host=host, reopen=False)
    assert result["ok"] is True and result["execution_id"] == AGY
    resumes = [params for operation, params in host.calls if operation == "resume"]
    assert len(resumes) == 1 and resumes[0].get("reopen") is False
    try:
        refused = oc_agy.resume_frontend(AGY, host=host, reopen=True)
    except Exception as error:
        assert getattr(error, "code", None) == "resume_failed"
    else:
        assert refused["ok"] is False and refused["code"] == "resume_failed"
    assert len([1 for operation, _ in host.calls if operation == "resume"]) == 1


def test_real_claude_adapter_transports_mail_metadata_outside_the_stamp(monkeypatch):
    import oc_claude
    from test_engine_door import FakeHost
    host = FakeHost()
    host.record["execution_id"] = CLAUDE
    monkeypatch.setattr(oc_claude, "connect", lambda **kwargs: host)
    stamp = {f"field_{number}": f"Value {number}" for number in range(8)}
    message_id = str(uuid.uuid4())
    result = ClaudeAdapter().send_prepared(
        CLAUDE, BODY, message_id=message_id, when="now", stamp=stamp, mail_meta=MAIL_META,
    )
    assert result.state in ("delivered", "pending")
    sent = [params for method, params in host.calls if method in ("send", "steer")]
    assert len(sent) == 1
    assert sent[0]["mid"] == message_id and sent[0]["stamp"] == stamp
    assert sent[0]["mail_meta"] == MAIL_META


@pytest.mark.parametrize("changes", [
    {"when": "with_next"}, {"body": ""}, {"message_id": ""},
], ids=["unsupported delivery class", "empty body", "empty native id"])
def test_prepared_door_validates_only_its_declared_required_arguments(changes):
    with Store.memory() as store:
        adapter = PreparedBackend("opencode")
        door = Door(store, {"opencode": adapter})
        arguments = dict(body=BODY, message_id=MID, when="now")
        arguments.update(changes)
        with pytest.raises(ValueError):
            door.send_prepared(SID, arguments.pop("body"), **arguments)
        assert adapter.calls == [] and store.read("SELECT COUNT(*) FROM engine_once")[0][0] == 0


def test_resume_frontend_cli_uses_the_same_declared_library_entry(monkeypatch, capsys):
    import oc_agy
    import json
    assert hasattr(oc_agy, "resume_frontend") and hasattr(oc_agy, "main")
    calls = []

    def resume(execution_id, *, host=None, reopen=False):
        calls.append((execution_id, reopen))
        return dict(ok=True, code=None, execution_id=execution_id, generation=4, detail="The fixture resumed")

    monkeypatch.setattr(oc_agy, "resume_frontend", resume)
    assert oc_agy.main(["resume-frontend", AGY, "--json"]) in (None, 0)
    assert calls == [(AGY, False)]
    assert json.loads(capsys.readouterr().out)["ok"] is True
