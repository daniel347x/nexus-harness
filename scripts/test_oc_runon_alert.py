"""Targeted alert tests; no live host, provider or Workflowy writes."""
import asyncio
import io
import json

import pytest

import oc_runon_alert
from oc_runon_alert import SKIPPED_NOTICE, alert_text, notify_manager, publish_alert, short_joins_only


PAYLOAD = {"label": "TEST", "session": "ses_test", "model": {"providerID": "openai", "id": "gpt-6.1-sol-fast"},
           "tool": "workflowy_node", "verb": "append_note", "target": "[ap:TARGET]", "call": "call_test",
           "message": "msg_test", "hits": [{"field": "text", "excerpt": "Known glued text for a labelled test."}]}

DETECTION = {**PAYLOAD, "label": "DETECTION"}


def test_notice_has_source_and_label_and_is_bounded():
    text = alert_text(PAYLOAD)
    assert "RUN-ON TAP TEST" in text and "no incident response is needed" in text
    for value in ("ses_test", "openai/gpt-6.1-sol-fast", "workflowy_node", "append_note", "[ap:TARGET]", "call_test", "text"):
        assert value in text
    assert len(alert_text({**PAYLOAD, "hits": [{"field": "text", "excerpt": "🌍" * 10000}] * 100}).encode()) <= 4096


def adopt_primary(execution_id="cc-2", title="Manager-Session-341"):
    """The primary is elected by Seats (spec D0GOY0 §12.4): adopt the Manager the alert must notify."""
    from engine.seats import Seats
    Seats.open().hand_over("primary", to=execution_id, title=title, tell=False)


class FakeClient:
    def __init__(self, lost=False):
        self.calls, self.lost = [], lost

    def request(self, method, **params):
        if method in ("session", "live", "inventory", "changes", "quota", "seat_facts"):   # the question verbs, as an older host answers them (items 55-56)
            from claude_headless.client import HostError
            from claude_headless.errors import UNKNOWN_METHOD
            raise HostError("ValueError: unknown method", code=UNKNOWN_METHOD)
        self.calls.append((method, params))
        if method == "list":
            return [{"role": role, "native_uuid": str(i), "execution_id": f"cc-{i}", "generation": 1,
                     "first_launched_at": i, "last_input_at": last}
                    for i, role, last in [(1, "Manager", 10), (2, "Manager", 20), (3, "worker", 100)]]
        if method == "steer" and self.lost:
            raise OSError("Lost reply")
        return {"message_uuid": params.get("mid") or params.get("message_uuid"), "acknowledged": True}


def test_existing_current_manager_selection_and_one_exact_steer():
    adopt_primary()   # the newest Manager is the primary the alert resolves through Seats
    client = FakeClient()
    result = notify_manager("Notice", client)
    assert result["recipient"] == "cc-2"
    assert result["status"] == "notice accepted"
    assert [method for method, _ in client.calls] == ["list", "steer"]


def test_lost_send_reply_queries_same_receipt_never_resends():
    adopt_primary()
    client = FakeClient(lost=True)
    result = notify_manager("Notice", client)
    assert result["status"] == "notice accepted"
    assert [method for method, _ in client.calls] == ["list", "steer", "receipt"]
    assert client.calls[1][1]["mid"] == client.calls[2][1]["message_uuid"]


def test_an_uncertain_receipt_is_not_reported_as_a_delivered_notice():
    adopt_primary()
    class UncertainClient(FakeClient):
        def request(self, method, **params):
            return super().request(method, **params) if method in ("list", *("session", "live", "inventory", "changes", "quota", "seat_facts")) else {"status": "uncertain"}
    assert notify_manager("Notice", UncertainClient())["status"] == "delivery unknown"


def test_manager_notice_precedes_independent_capture_and_receipt_is_retained(tmp_path):
    order = []
    def notify(text):
        order.append("notice")
        assert "Local alert receipt:" in text
        return {"status": "notice accepted", "recipient": "cc-manager"}
    async def capture(parent, text, label):
        order.append("capture")
        assert parent == "parent" and label == "test"
        return "[ap:RECEIPT]"
    result = asyncio.run(publish_alert(PAYLOAD, "parent", tmp_path, capture, notify))
    assert order == ["notice", "capture"]
    assert json.loads(next(tmp_path.glob("*.json")).read_text())["anchor"] == "[ap:RECEIPT]"
    assert result["status"] == "notice accepted"


def test_notice_and_capture_errors_remain_in_local_receipt_without_retry(tmp_path):
    counts = {"notice": 0, "capture": 0}
    def notify(text):
        counts["notice"] += 1
        raise OSError("Host unavailable")
    async def capture(parent, text, label):
        counts["capture"] += 1
        raise OSError("Daemon unavailable")
    result = asyncio.run(publish_alert(PAYLOAD, "parent", tmp_path, capture, notify))
    assert counts == {"notice": 1, "capture": 1}
    assert result["status"] == "notice failed"
    assert "Daemon unavailable" in result["capture_error"]
    assert next(tmp_path.glob("*.json")).is_file()


def test_only_a_false_glue_class_on_every_hit_counts_as_short_joins_only():
    small, glue = {"field": "text", "glue": False}, {"field": "text", "glue": True}
    assert short_joins_only({"hits": [small]})
    assert short_joins_only({"hits": [small, small]})
    for hits in ([glue], [small, glue], [{"field": "text"}], [{"field": "text", "glue": "short-join"}],
                 [{"field": "text", "glue": None}], ["not-a-dict"], []):
        assert not short_joins_only({"hits": hits})
    assert not short_joins_only({})


def test_short_joins_only_payload_skips_the_notice_but_still_captures(tmp_path):
    counts = {"notice": 0, "capture": 0}
    def notify(text):
        counts["notice"] += 1
        return {"status": "notice accepted", "recipient": "cc-manager"}
    async def capture(parent, text, label):
        counts["capture"] += 1
        assert label == "detection"
        return "[ap:SMALL]"
    payload = {**DETECTION, "hits": [
        {"field": "text", "excerpt": "rsync -a --from0 --files-from=-", "glue": False},
        {"field": "note", "excerpt": "Paused at3 on mainabc1234.", "glue": False}]}
    result = asyncio.run(publish_alert(payload, "parent", tmp_path, capture, notify))
    assert counts == {"notice": 0, "capture": 1}
    assert result["status"] == SKIPPED_NOTICE
    receipt = json.loads(next(tmp_path.glob("*.json")).read_text())
    assert receipt["notice"] == {"status": SKIPPED_NOTICE}
    assert receipt["anchor"] == "[ap:SMALL]"


@pytest.mark.parametrize("hits", [
    [{"field": "text", "excerpt": "oldbyteassertionfailure scheduleddesktop", "glue": True}],
    [{"field": "text", "excerpt": "at3", "glue": False},
     {"field": "note", "excerpt": "oldbyteassertionfailure scheduleddesktop", "glue": True}],
    [{"field": "text", "excerpt": "at3"}],
    [{"field": "text", "excerpt": "at3", "glue": "unknown"}],
])
def test_a_glue_or_unclassified_hit_still_notifies(tmp_path, hits):
    notices = []
    def notify(text):
        notices.append(text)
        return {"status": "notice accepted", "recipient": "cc-manager"}
    async def capture(parent, text, label):
        return "[ap:CAPTURED]"
    result = asyncio.run(publish_alert({**DETECTION, "hits": hits}, "parent", tmp_path, capture, notify))
    assert len(notices) == 1
    assert result["status"] == "notice accepted"
    assert result["anchor"] == "[ap:CAPTURED]"


def test_a_test_label_notifies_even_when_every_hit_is_a_short_join(tmp_path):
    notices = []
    def notify(text):
        notices.append(text)
        return {"status": "notice accepted", "recipient": "cc-manager"}
    async def capture(parent, text, label):
        assert label == "test"
        return "[ap:PROOF]"
    payload = {**PAYLOAD, "hits": [{"field": "text", "excerpt": "Paused at3.", "glue": False}]}
    result = asyncio.run(publish_alert(payload, "parent", tmp_path, capture, notify))
    assert len(notices) == 1 and "TEST" in notices[0]
    assert result["status"] == "notice accepted"


def test_main_exits_zero_for_a_skipped_notice_and_one_for_a_failed_one(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    async def skipped(payload, parent, root):
        return {"status": SKIPPED_NOTICE, "receipt_path": str(root / "skipped.json")}
    monkeypatch.setattr(oc_runon_alert, "publish_alert", skipped)
    monkeypatch.setattr("sys.stdin", io.StringIO("{}"))
    assert oc_runon_alert.main(["--parent", "p"]) == 0
    assert "not confirmed" not in capsys.readouterr().err
    async def failed(payload, parent, root):
        return {"status": "notice failed", "receipt_path": str(root / "failed.json")}
    monkeypatch.setattr(oc_runon_alert, "publish_alert", failed)
    monkeypatch.setattr("sys.stdin", io.StringIO("{}"))
    assert oc_runon_alert.main(["--parent", "p"]) == 1
    assert "not confirmed" in capsys.readouterr().err
