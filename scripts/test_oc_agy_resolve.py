"""H1 R6b: one host resolve for a prefix, no request for an exact id, host-owned list refusal.

The host double implements P1 [ap:NQ6Z23] §5.3 through the existing wire decoder and HostConnection.
It has no live socket, native process or inventory-feed fallback.
"""
import re
import sqlite3
from pathlib import Path

import pytest

import oc_agy
import oc_backend
from claude_headless import agy_reads
from claude_headless.client import unpack
from claude_headless.errors import failure_envelope


EID = "agy-12345678-1234-4234-8234-123456789abc"
OTHER = "agy-12345678-abcd-4234-8234-123456789abc"


class ResolveHost:
    """The stored resolve ABI, including its coded errors, behind the real client adapters."""

    def __init__(self, ids=(EID,), *, refusal=None):
        self.ids, self.refusal, self.calls = ids, refusal, []

    def call(self, method, **params):
        self.calls.append((method, dict(params)))
        assert method == "antigravity"
        if self.refusal is not None:
            return self.fail(self.refusal, "The host refused this operation", {"source": "host"})
        if params == {"operation": "list"}:
            return self.fail("unfiltered_list", "A socket or execution_ids filter is required")
        assert set(params) == {"operation", "prefix"} and params["operation"] == "resolve"
        prefix = params["prefix"]
        assert re.fullmatch(r"[0-9a-f]{8,32}", prefix)
        matches = [eid for eid in self.ids if eid[4:].replace("-", "").startswith(prefix)][:2]
        if not matches:
            return self.fail("prefix_not_found", "No execution matches this prefix")
        if len(matches) == 2:
            return self.fail("prefix_ambiguous", "The prefix is ambiguous")
        return unpack({"ok": True, "result": {"execution_id": matches[0]}})

    @staticmethod
    def fail(code, message, extra=None):
        return unpack({"ok": False, "error": "ValueError", "message": message,
                       "code": code, "extra": extra or {}})


def connection(double):
    return oc_backend.HostConnection(Path("/unused-r6b-host.sock"), client=double)


@pytest.mark.parametrize("handle", [EID, EID.upper(), f"`{EID}`", f"  '{EID}'  "])
def test_exact_id_never_calls_the_host(handle):
    double = ResolveHost()
    assert oc_agy.resolve_id(handle, connection(double)) == EID
    assert double.calls == []


@pytest.mark.parametrize("body", [
    "12345678", "12345678-1234", "12345678123442348234123456789abc",
    "12345678-1234-4234-8234-123456789ab",
])
def test_prefix_makes_one_resolve_call_with_lowercase_hex_and_no_dashes(body):
    double = ResolveHost()
    handle = f"  `AGY-{body.upper()}`  "
    assert oc_agy.resolve_id(handle, connection(double)) == EID
    assert double.calls == [("antigravity", {"operation": "resolve", "prefix": body.replace("-", "")})]


@pytest.mark.parametrize("ids, code", [((EID, OTHER), "prefix_ambiguous"), ((), "prefix_not_found")])
def test_host_prefix_errors_surface_as_seat_errors_without_an_inventory_scan(ids, code):
    double = ResolveHost(ids)
    with pytest.raises(oc_backend.SeatError) as raised:
        oc_agy.resolve_id("agy-12345678", connection(double))
    assert raised.value.code == code
    assert raised.value.exit_code == oc_backend.EXIT_ERROR and not raised.value.lost
    assert double.calls == [("antigravity", {"operation": "resolve", "prefix": "12345678"})]


def test_a_host_without_resolve_is_not_replaced_by_a_client_feed_scan():
    double = ResolveHost(refusal="operation_failed")
    with pytest.raises(oc_backend.SeatError) as raised:
        oc_agy.resolve_id("agy-12345678", connection(double))
    assert raised.value.code == "operation_failed"
    assert raised.value.extra == {"source": "host"}
    assert len(double.calls) == 1 and double.calls[0][1]["operation"] == "resolve"


@pytest.mark.parametrize("handle", ["12345678", EID[4:], "agy-1234567", "agy-1234567z", ""])
def test_existing_explicit_host_identity_grammar_is_unchanged(handle):
    double = ResolveHost()
    with pytest.raises(oc_backend.SeatError) as raised:
        oc_agy.resolve_id(handle, connection(double))
    assert raised.value.code == "invalid_handle"
    assert double.calls == []


def test_unfiltered_records_reaches_the_host_and_preserves_its_coded_refusal():
    double = ResolveHost()
    with pytest.raises(oc_backend.SeatError) as raised:
        oc_agy.records(connection(double))
    assert raised.value.code == "unfiltered_list"
    assert raised.value.error["message"] == "A socket or execution_ids filter is required"
    assert raised.value.exit_code == oc_backend.EXIT_ERROR and not raised.value.lost
    assert double.calls == [("antigravity", {"operation": "list"})]


@pytest.fixture
def stored_host():
    """R4's published SQL and dispatch, with a private in-memory UUID index and the real error decoder."""
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE agy_versions(host_uuid TEXT PRIMARY KEY)")

    class StoredHost:
        def __init__(self):
            self.calls = []

        def call(self, method, **params):
            self.calls.append((method, dict(params)))
            assert method == "antigravity"
            try:
                answer = agy_reads.answer(db, params.pop("operation"), **params)
            except ValueError as error:
                return unpack(failure_envelope(error))
            return unpack({"ok": True, "result": answer})

    double = StoredHost()
    yield db, double, connection(double)
    db.close()


@pytest.mark.parametrize("body", ["12345678", "12345678-1234", EID[4:].replace("-", "")])
def test_prefix_against_r4_stored_answer_and_index(stored_host, body):
    db, double, host = stored_host
    db.execute("INSERT INTO agy_versions VALUES (?)", (EID[4:],))
    assert oc_agy.resolve_id("agy-" + body, host) == EID
    assert double.calls == [("antigravity", {"operation": "resolve", "prefix": body.replace("-", "")})]


@pytest.mark.parametrize("ids, code", [((EID, OTHER), "prefix_ambiguous"), ((), "prefix_not_found")])
def test_prefix_codes_from_r4_stored_answer_reach_the_caller(stored_host, ids, code):
    db, double, host = stored_host
    db.executemany("INSERT INTO agy_versions VALUES (?)", [(eid[4:],) for eid in ids])
    with pytest.raises(oc_backend.SeatError) as raised:
        oc_agy.resolve_id("agy-12345678", host)
    assert raised.value.code == code and len(double.calls) == 1


def test_r4_stored_answer_is_the_only_unfiltered_list_refusal(stored_host):
    _, double, host = stored_host
    with pytest.raises(oc_backend.SeatError) as raised:
        oc_agy.records(host)
    assert raised.value.code == "unfiltered_list"
    assert double.calls == [("antigravity", {"operation": "list"})]
