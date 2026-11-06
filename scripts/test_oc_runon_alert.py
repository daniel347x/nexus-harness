"""Targeted alert tests; no live host, provider or Workflowy writes."""
import asyncio
import json

from oc_runon_alert import alert_text, notify_manager, publish_alert


PAYLOAD = {"label": "TEST", "session": "ses_test", "model": {"providerID": "openai", "id": "gpt-6.1-sol-fast"},
           "tool": "workflowy_node", "verb": "append_note", "target": "[ap:TARGET]", "call": "call_test",
           "message": "msg_test", "hits": [{"field": "text", "excerpt": "Known glued text for a labelled test."}]}


def test_notice_has_source_and_label_and_is_bounded():
    text = alert_text(PAYLOAD)
    assert "RUN-ON TAP TEST" in text and "no incident response is needed" in text
    for value in ("ses_test", "openai/gpt-6.1-sol-fast", "workflowy_node", "append_note", "[ap:TARGET]", "call_test", "text"):
        assert value in text
    assert len(alert_text({**PAYLOAD, "hits": [{"field": "text", "excerpt": "🌍" * 10000}] * 100}).encode()) <= 4096


class FakeClient:
    def __init__(self, lost=False):
        self.calls, self.lost = [], lost

    def request(self, method, **params):
        self.calls.append((method, params))
        if method == "list":
            return [{"role": role, "native_uuid": str(i), "execution_id": f"cc-{i}", "generation": 1,
                     "first_launched_at": i, "last_input_at": last}
                    for i, role, last in [(1, "Manager", 10), (2, "Manager", 20), (3, "worker", 100)]]
        if method == "steer" and self.lost:
            raise OSError("Lost reply")
        return {"message_uuid": params.get("mid") or params.get("message_uuid"), "acknowledged": True}


def test_existing_current_manager_selection_and_one_exact_steer():
    client = FakeClient()
    result = notify_manager("Notice", client)
    assert result["recipient"] == "cc-2"
    assert result["status"] == "notice accepted"
    assert [method for method, _ in client.calls] == ["list", "steer"]


def test_lost_send_reply_queries_same_receipt_never_resends():
    client = FakeClient(lost=True)
    result = notify_manager("Notice", client)
    assert result["status"] == "notice accepted"
    assert [method for method, _ in client.calls] == ["list", "steer", "receipt"]
    assert client.calls[1][1]["mid"] == client.calls[2][1]["message_uuid"]


def test_an_uncertain_receipt_is_not_reported_as_a_delivered_notice():
    class UncertainClient(FakeClient):
        def request(self, method, **params):
            return super().request(method, **params) if method == "list" else {"status": "uncertain"}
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
