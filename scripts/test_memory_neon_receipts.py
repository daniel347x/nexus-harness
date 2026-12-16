"""Neon Desk offers use the existing receipt reader, retaining the exact claimed input."""
import pytest

import oc_agy
import oc_backend
import oc_claude
from engine.seats import batch


EID = "agy-11111111-2222-4333-8444-555555555555"
MID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"


@pytest.mark.parametrize(("receipt", "expected"), [
    ({"status": "accepted"}, "accepted"),
    ({"consumed": True}, "accepted"),
    ({"completed": True}, "accepted"),
    ({"status": "consumption_unknown"}, "accepted"),
    ({"status": "withheld"}, "absent"),
    ({"status": "cancelled"}, "absent"),
    ({"status": "cancelled", "consumed": True}, "accepted"),
    (None, "absent"),
    ("unreadable", "error"),
])
def test_neon_offer_queries_only_its_exact_native_receipt(monkeypatch, receipt, expected):
    host, calls = object(), []
    monkeypatch.setattr(oc_agy, "connect", lambda **kw: host)
    monkeypatch.setattr(oc_claude, "connect", lambda **kw: pytest.fail("A Neon id reached Claude."))

    def call(got_host, operation, **kw):
        assert got_host is host
        calls.append((operation, kw))
        return receipt

    monkeypatch.setattr(oc_agy, "call", call)
    assert batch._host_receipt(EID, MID) == expected
    assert calls == [("receipt", {"execution_id": EID, "message_uuid": MID})]


def test_unreadable_neon_receipt_is_not_positive_absence(monkeypatch):
    def unavailable(**kw):
        raise oc_backend.SeatError("The native receipt reader is unavailable.", lost=True)

    monkeypatch.setattr(oc_agy, "connect", unavailable)
    assert batch._host_receipt(EID, MID) == "error"
