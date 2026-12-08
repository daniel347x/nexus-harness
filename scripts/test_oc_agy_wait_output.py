"""Synthetic ordinary wait presentation checks; no native owner or service is touched."""
import json
import time
from types import SimpleNamespace

import pytest

import oc_agy
import oc_landing
import oc_backend
import oc_seat
import oc_socket_wait
import seat_turn
from test_turn_end_on_card import phase_card


EID = "agy-11111111-1111-4111-8111-111111111111"
MID = "22222222-2222-4222-8222-222222222222"
NATIVE = "33333333-3333-4333-8333-333333333333"
SOCKET = "[ap:WAIT01]"
RUN = "/retained/antigravity/11111111-1111-4111-8111-111111111111"


class Host:
    health = {"antigravity_interface": 1}

    def __init__(self, record, *, held=None):
        self.record, self.calls, self.held, self.version = record, [], held, 1

    def stored_card(self):
        if self.record is None:
            return None
        card = phase_card(self.record["phase"], "neon", EID)
        if self.record["phase"] == "unknown":
            card["process"]["state"] = "unknown"
        card.update(generation=7, native_id=NATIVE, version=self.version)
        card["episode"]["input"] = MID
        return {**self.record, "card1": card, "version": self.version, "card_version": self.version}

    def call(self, method, **params):
        self.calls.append((method, params))
        assert method == "antigravity"
        if params == {"operation": "context", "execution_id": EID, "generation": 7}:
            return {"ok": False, "reason": "No qualified context reading", "delivery": self.record["delivery"]}
        operation = params["operation"]
        if operation == "card":
            return None if self.record is None else {
                "card": self.stored_card(), "store": "fixture", "version": self.version,
                "card_version": self.version, "writer": {"tick_age_ms": 1}}
        if operation == "select":
            return {"rows": [self.record] if self.record is not None else [], "has_more": False}
        if operation == "receipt":
            return {"message_uuid": MID, "completed": True}
        if operation == "delivery":
            return None if self.record is None else {
                "results": list((self.record.get("delivery") or {}).get("results") or []),
                "has_more": False, "next_after": None, "version": self.version}
        if operation == "changes":
            if self.held:
                self.held(params["hold_ms"] / 1000)
                self.version += 1
            return {"store": "fixture", "version": self.version, "rows": [self.stored_card()],
                    "has_more": False, "writer": {"tick_age_ms": 1}}
        assert params == {"operation": "state", "execution_id": EID}
        return self.record


def record(phase="done", count=160):
    boundary = oc_landing.result_boundary(EID, SOCKET, MID)
    # A few megabytes of retained proof data, including content that must not be
    # rendered even for a sampled result. Shared objects keep the fixture cheap.
    proof = {"accepted": True, "delivered": True,
             "next_invocation": {"cursor": "native:500", "step_index": 500, "model": "gemini-4-neon"},
             "range_occurrences": [{"index": n, "count": 1, "cursors": ["PRIVATE RANGE " * 100]}
                                   for n in range(32)],
             "native_order": ["PRIVATE FRAME " * 100]}
    results = [{"result_id": f"result-{n}", "tool_call_id": f"call-{n}",
                "native_session_id": NATIVE, "state": "delivered", "required": True,
                "source_bytes": 323239, "source_sha256": "a" * 64,
                "residency": "full original observed", "reason": "Exact native boundary observed",
                "artifact_path": f"{RUN}/results/result-{n}/original.bin",
                "manifest_path": f"{RUN}/results/result-{n}/manifest.json", "proof": proof,
                "tool_args": {"content": "PRIVATE TOOL DATA"},
                "source_text": "PRIVATE SOURCE CONTENT"} for n in range(count)]
    return {"execution_id": EID, "native_session_id": NATIVE, "generation": 7,
            "socket": SOCKET, "last_input_uuid": MID, "labels": {"result_boundary": json.dumps(boundary)},
            "run_dir": RUN, "phase": phase, "reasons": [], "owner": "owned", "durability": "verified",
            "own_turn": "idle", "tasks": {"coverage": "complete", "items": []},
            "wake_pending": False, "fully_idle": True, "active_response": None, "pending_inputs": [],
            "delivery": {"required_incomplete": False, "complete": True,
                         "hook_coverage_known": True, "observation_pending": False,
                         "total_results": count, "states": {"delivered": count},
                         "incomplete_result_ids": [], "results": results}}


def landed(monkeypatch, body="Current assignment report."):
    marker = oc_landing.result_boundary(EID, SOCKET, MID)["marker"]
    note = f"Task\n\n## Result\n{marker}\n{body}\n"
    monkeypatch.setattr(oc_socket_wait, "read_socket", lambda socket: note)
    return note


def test_large_delivery_wait_is_concise_on_done_without_settlement_dump(monkeypatch):
    row = record()
    landed(monkeypatch)
    out = []
    host = Host(row)
    assert oc_agy.wait(EID, host=host, out=out.append, max_s=0) == 0
    text = "\n".join(out)
    assert len(text.encode()) < 2000
    assert out[0] == f"✅ {EID} done"
    assert "Current assignment report." in text
    assert all(value not in text for value in ("native settlement:", "work:", "delivery:", "delivery states:",
                                               "delivery result sample:", "retained run artifacts:",
                                               "PRIVATE RANGE", "PRIVATE FRAME", "PRIVATE TOOL DATA",
                                               "PRIVATE SOURCE CONTENT", "range_occurrences", "native_order"))
    assert [params["operation"] for _, params in host.calls] == ["card", "select", "receipt"]
    # No presentation mutation of the native facts or source/proof records.
    assert row["delivery"]["results"][0]["proof"]["range_occurrences"][0]["count"] == 1


@pytest.mark.parametrize("phase, code", [("attention", 4), ("unknown", 5), ("running", 2),
                                        ("waiting", 2), ("starting", 2)])
def test_non_success_output_is_bounded_and_preserves_host_phase(phase, code):
    row = record(phase)
    reasons = ["Native qualifier " + str(n) + ": " + "Long diagnostic text " * 1000 for n in range(50)]
    row["reasons"] = reasons
    row["owner"], row["own_turn"], row["wake_pending"] = "unknown", "running", True
    row["tasks"] = {"coverage": "unknown", "items": [{"id": "PRIVATE TASK " * 1000}]}
    row["pending_inputs"] = [MID] * 500
    out = []
    assert oc_agy.wait(EID, host=Host(row), out=out.append, max_s=0) == code
    text = "\n".join(out)
    # W1 uses phase_reasons(card), not the fixture's old arbitrary reason strings; WIOHDG C1 omits wait_summary.
    assert len(text.encode()) < 2000
    assert "native settlement:" not in text
    bounded = oc_agy._wait_reasons(reasons)
    assert "47 more reasons omitted" in bounded and "[truncated; inspect details]" in bounded
    assert "PRIVATE TASK" not in text and "PRIVATE RANGE" not in text
    if phase == "attention":
        assert "NEEDS ATTENTION" in text and f"info {EID} --diagnostics" in text
    else:
        assert "Native work was not stopped." in text and f"wait {EID} --max 0" in text
        assert ("UNKNOWN" in text) == (phase == "unknown")
        assert (f"Still {phase}" in text) == (phase != "unknown")


@pytest.mark.parametrize("state", ["retained", "prepared", "emitted", "accepted", "incomplete",
                                  "unknown", "compacted", "failed", "delivered"])
def test_required_incomplete_late_in_inventory_is_prioritized_without_false_collection(monkeypatch, state):
    row = record()
    delivery = row["delivery"]
    result = delivery["results"][80]
    result.update(state=state, reason="Required original is not currently proven delivered",
                  residency="summary only", observation_pending=True)
    delivery.update(required_incomplete=True, complete=False, observation_pending=True,
                    incomplete_result_ids=["result-80"] * 5000,
                    observation_reason="A completed prefix is still pending native observation")
    def forbidden(_):
        raise AssertionError("Required incomplete delivery cannot collect a socket Result")
    monkeypatch.setattr(oc_socket_wait, "read_socket", forbidden)
    out = []
    assert oc_agy.wait(EID, host=Host(row), out=out.append, max_s=0) == 4
    text = "\n".join(out)
    assert len(text.encode()) < 1000 and "NEEDS ATTENTION" in text
    assert "Required tool delivery is incomplete" in text
    assert "delivery: incomplete (5000/160" in text
    assert f"info {EID} --diagnostics" in text
    assert "native settlement:" not in text
    assert "PRIVATE RANGE" not in text and "PRIVATE SOURCE CONTENT" not in text


@pytest.mark.parametrize("delivery", [None, {}, {"results": [], "required_incomplete": None}])
def test_unavailable_required_coverage_is_unknown_not_a_healthy_empty_inventory(delivery):
    row = record()
    row["delivery"] = delivery
    out = []
    assert oc_agy.wait(EID, host=Host(row), out=out.append, max_s=0) == 5
    text = "\n".join(out)
    assert "UNKNOWN" in text and f"info {EID} --diagnostics" in text
    assert "coverage is unavailable" in text or "status is unavailable" in text
    assert "required_incomplete: false" not in text


def test_changed_delivery_on_many_polling_laps_does_not_accumulate_reports(monkeypatch):
    row = record("running")
    out, now = [], [0]
    def progress(seconds):
        assert out == []  # Output is emitted once at the end, not per lap.
        now[0] += seconds
        if now[0] >= 50:
            row["phase"] = "waiting"
    monkeypatch.setattr(seat_turn, "time", SimpleNamespace(monotonic=lambda: now[0], time=time.time))
    assert oc_agy.wait(EID, host=Host(row, held=progress), out=out.append, max_s=50, poll=1,
                       clock=lambda: now[0], sleep=progress) == 2
    text = "\n".join(out)
    assert len(text.encode()) < 1000 and len(out) == 1
    assert now[0] == 50 and "Still waiting" in text


def test_result_text_and_explicit_tail_keep_the_full_collection_contract(monkeypatch):
    row = record(count=0)
    body = "Result body " * 5000 + "Final words."
    landed(monkeypatch, body)
    collected, out = [], []
    assert oc_agy.wait(EID, host=Host(row), out=out.append, max_s=0, tail=12,
                       result_text=collected) == 0
    assert len(collected) == 1 and body in collected[0]
    assert out == [f"✅ {EID} done", collected[0][-12:]] and "Result body" not in "\n".join(out)


def test_explicit_info_remains_a_detailed_inspection_not_another_compact_store():
    row = record(count=1)
    concise = []
    assert oc_agy.info(EID, host=Host(row), out=concise.append) is row
    assert "range_occurrences" not in "\n".join(concise) and "PRIVATE RANGE" not in "\n".join(concise)
    out = []
    assert oc_agy.info(EID, host=Host(row), out=out.append, diagnostics=True) is row
    text = "\n".join(out)
    assert "range_occurrences" in text and "PRIVATE RANGE" in text
    assert f"{RUN}/results/result-0/original.bin" in text


def test_host_gap_missing_and_handover_keep_existing_numeric_outcomes(monkeypatch):
    def unavailable(**kw):
        raise oc_backend.SeatError("Native host is unavailable", 5)
    monkeypatch.setattr(oc_agy, "connect", unavailable)
    out = []
    assert oc_agy.wait(EID, max_s=0, out=out.append) == 5
    assert "UNKNOWN" in "\n".join(out) and "done" not in "\n".join(out)
    assert oc_agy.wait(EID, host=Host(None), max_s=0, out=out.append) == 1
    host = Host(record())
    assert oc_agy.wait(EID, host=host, superseded=lambda: "HANDED OVER", out=out.append) == 9
    assert not host.calls and out[-1] == "HANDED OVER"


@pytest.mark.parametrize("backend, sid, code", [
    ("agy", EID, 4), ("claude", "cc-11111111-1111-4111-8111-111111111111", 5),
    ("opencode", "ses_other", 2)])
def test_wait_any_backend_isolation_and_optional_collection_arguments(monkeypatch, backend, sid, code):
    result_text = []
    superseded = lambda: None
    calls = []
    def chosen(actual_sid, max_s, **kw):
        calls.append((actual_sid, max_s, kw))
        return code
    def forbidden(*a, **kw):
        raise AssertionError("Wait entered a different backend")
    monkeypatch.setattr(oc_agy, "wait", chosen if backend == "agy" else forbidden)
    monkeypatch.setattr(oc_seat.oc_claude, "wait", chosen if backend == "claude" else forbidden)
    monkeypatch.setattr(oc_seat, "do_wait", chosen if backend == "opencode" else forbidden)
    assert oc_seat.wait_any(sid, 17, superseded=superseded, tail=19,
                            result_text=result_text) == code
    assert calls == [(sid, 17, {"superseded": superseded, "tail": 19,
                               "result_text": result_text})]
