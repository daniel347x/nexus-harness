"""Post-R7 (P1 [ap:NQ6Z23] §5.8, WorkOrder [ap:B3ZNMJ] item 1 point 4): `oc_agy.wait_summary`, `delivery_lines` and
`info --diagnostics` read delivery results exclusively from the host's `delivery` pages (no old-host
`supports_operation(host, "delivery")` or legacy `state['delivery']['results']` fallback). Synthetic host doubles
only; no native owner, service or host socket is touched."""
import json

import pytest

import oc_agy
import oc_backend
from seat_turn import TurnEnd
from test_turn_end_on_card import phase_card


EID = "agy-44444444-4444-4444-8444-444444444444"
NATIVE = "55555555-5555-4555-8555-555555555555"
MID = "66666666-6666-4666-8666-666666666666"
SOCKET = "[ap:DELIV1]"
RUN = "/retained/antigravity/44444444-4444-4444-8444-444444444444"
H1_OPS = ["launch", "state", "list", "receipt", "context", "changes", "select", "inputs", "events",
          "turn_reply", "close", "fork", "resume", "load", "card", "resolve", "delivery"]


def result(n, state="delivered", required=True):
    return {"result_id": f"result-{n:03d}", "tool_call_id": f"call-{n}", "native_session_id": NATIVE,
            "state": state, "required": required, "source_bytes": 100 + n, "source_sha256": "b" * 64,
            "residency": "full original observed", "reason": "Exact native boundary observed",
            "proof": {"accepted": True, "delivered": state == "delivered", "intervening_checkpoint": False,
                      "next_invocation": {"cursor": f"native:{n}", "step_index": n, "model": "gemini-4-neon"}},
            "artifact_path": f"{RUN}/results/result-{n:03d}/original.bin"}


def base_record(delivery):
    return {"execution_id": EID, "native_session_id": NATIVE, "generation": 3, "socket": SOCKET, "cwd": "/w",
            "last_input_uuid": MID, "run_dir": RUN, "phase": "attention",
            "reasons": ["required tool delivery is incomplete"], "owner": "owned", "durability": "verified",
            "own_turn": "idle", "tasks": {"coverage": "complete", "items": []}, "wake_pending": False,
            "fully_idle": True, "active_response": None, "pending_inputs": [],
            "context": {"ok": False, "reason": "no boundary yet"}, "delivery": delivery}


def h1_results(count=450, incomplete_from=200):
    return [result(n, "retained" if n >= incomplete_from else "delivered") for n in range(count)]


def h1_record(count=450, incomplete_from=200):
    """H1's stored `state`: the stored delivery_report, scalars and id lists capped at 200 with `*_count`, no results
    and no nested proofs (P1 §5.5)."""
    incomplete = [f"result-{n:03d}" for n in range(incomplete_from, count)]
    return base_record({"required_incomplete": True, "complete": False, "hook_coverage_known": True,
                        "observation_pending": False, "observation_reason": None, "reason": None,
                        "total_results": count, "incomplete_result_ids": incomplete[:200],
                        "incomplete_result_ids_count": len(incomplete),
                        "view": "complete operator inventory",
                        "source": "native boundary receipts, not hook stdout"})


class H1Host:
    """H1: `state` answers the stored card's report; `delivery` pages the results (≤ 100 a page, result_id order)."""
    health = {"protocol_version": 1, "antigravity_interface": 1, "antigravity_operations": H1_OPS}

    def __init__(self, record, results, page=100, *, fail_delivery=None):
        self.record, self.results, self.page, self.calls = record, results, page, []
        self.fail_delivery = fail_delivery

    def _stored_card(self):
        card = phase_card(self.record.get("phase", "attention"), "neon", EID)
        card.update(generation=self.record.get("generation", 3), native_id=NATIVE, version=77)
        card["episode"]["input"] = MID
        card["episode"]["outcome"] = "succeeded"
        card["faults"] = [{"code": r} for r in self.record.get("reasons") or ()]
        return {**self.record, "card1": card, "version": 77, "card_version": 77}

    def call(self, method, **params):
        self.calls.append((method, dict(params)))
        assert method == "antigravity"
        op = params.pop("operation")
        if op == "card":
            assert params == {"execution_id": EID}
            return {"card": self._stored_card(), "store": "fixture", "version": 77,
                    "card_version": 77, "writer": {"tick_age_ms": 1}}
        if op == "select":
            return {"rows": [self.record], "has_more": False}
        if op == "receipt":
            return None
        if op == "state":
            assert params == {"execution_id": EID}
            return self.record
        assert op == "delivery" and params.get("execution_id") == EID and set(params) <= {"execution_id", "after"}
        if self.fail_delivery is not None:
            raise self.fail_delivery
        ordered = sorted(self.results, key=lambda r: r["result_id"])
        after = params.get("after")
        rest = [r for r in ordered if after is None or r["result_id"] > after]
        page = rest[:self.page]
        more = len(rest) > self.page
        return {"results": [{k: r[k] for k in ("result_id", "required", "state", "proof")} for r in page],
                "has_more": more, "next_after": page[-1]["result_id"] if more else None, "version": 77}


def test_with_delivery_the_wait_summary_is_complete_from_the_pages():
    row, results = h1_record(), h1_results()
    host = H1Host(row, results)
    lines = oc_agy.wait_summary(row, socket_collection="not checked; native attention", host=host)
    text = "\n".join(lines)
    assert "delivery: total 450 · required_incomplete: true · required incomplete count 250" in text
    assert "delivery states: delivered=200, retained=250" in text
    assert "delivery result sample: showing 3 of 450" in text
    assert [line for line in lines if line.startswith("  result:")] == [
        f"  result: result_id result-{n} · state retained · required true" for n in (200, 201, 202)]
    assert "    proof: accepted true · delivered false · intervening_checkpoint false" in text
    asked = [p for _, p in host.calls]
    assert asked == [{"operation": "delivery", "execution_id": EID},
                     *({"operation": "delivery", "execution_id": EID, "after": f"result-{n:03d}"}
                       for n in (99, 199, 299, 399))]


def test_wait_summary_and_delivery_lines_always_use_delivery_pages_never_legacy_state_results():
    """Post-R7: no `supports_operation(host, 'delivery')` gate and no fallback to legacy `state['delivery']['results']`."""
    row, results = h1_record(count=5, incomplete_from=4), h1_results(count=5, incomplete_from=4)
    stale_legacy = [result(999, "failed")]
    row["delivery"]["results"] = stale_legacy

    class UnadvertisedHost(H1Host):
        health = {"protocol_version": 1, "antigravity_interface": 1, "antigravity_operations": []}

    host = UnadvertisedHost(row, results)
    summary = "\n".join(oc_agy.wait_summary(row, socket_collection="checked", host=host))
    assert "result-999" not in summary
    assert "result_id result-004 · state retained · required true" in summary
    assert "delivery result sample: showing 3 of 5" in summary
    assert [p["operation"] for _, p in host.calls] == ["delivery"]

    host2 = UnadvertisedHost(row, results)
    lines = oc_agy.delivery_lines(row, host=host2)
    shown = json.loads(lines[0][len("delivery: "):])
    assert [r["result_id"] for r in shown["results"]] == [r["result_id"] for r in results]
    assert [p["operation"] for _, p in host2.calls] == ["delivery"]


def test_wait_summary_handles_unavailable_or_failing_host_without_fabricating_results():
    row = h1_record()
    row["delivery"]["results"] = [result(999, "failed")]

    # No host connection: honest unread line, scalars kept, no legacy fallback, no fabricated "showing 0 of 0".
    no_host_lines = oc_agy.wait_summary(row, socket_collection="not checked; native attention")
    no_host_text = "\n".join(no_host_lines)
    assert "delivery: total 450 · required_incomplete: true · required incomplete count 250" in no_host_text
    assert "delivery results: unread from the host's delivery pages (host unavailable)" in no_host_text
    assert "delivery result sample:" not in no_host_text
    assert "result-999" not in no_host_text

    # Failing delivery RPC: honest unread line with error, no crash, no legacy fallback.
    failing = H1Host(row, [], fail_delivery=oc_backend.SeatError("host busy", oc_backend.EXIT_UNKNOWN))
    err_lines = oc_agy.wait_summary(row, socket_collection="not checked; native attention", host=failing)
    err_text = "\n".join(err_lines)
    assert "delivery: total 450 · required_incomplete: true · required incomplete count 250" in err_text
    assert "delivery results: unread from the host's delivery pages (host busy)" in err_text
    assert "delivery result sample:" not in err_text
    assert "result-999" not in err_text

    # Unsettled card with explicit None counts: never fabricates 0 when host is unavailable.
    pending = base_record({"required_incomplete": None, "complete": None, "hook_coverage_known": None,
                           "observation_pending": None, "incomplete_result_ids": [],
                           "incomplete_result_ids_count": None, "total_results": None, "states": {}})
    pending_text = "\n".join(oc_agy.wait_summary(pending, socket_collection="pending"))
    assert "delivery: total unknown · required_incomplete: unknown · required incomplete count unknown" in pending_text
    assert "delivery results: unread from the host's delivery pages (host unavailable)" in pending_text


def test_with_delivery_a_wait_is_concise_and_decides_on_the_scalars():
    row, results = h1_record(), h1_results()
    host, out = H1Host(row, results), []
    assert oc_agy.wait(EID, host=host, out=out.append, max_s=0) == oc_backend.EXIT_ATTENTION
    text = "\n".join(out)
    assert "NEEDS ATTENTION" in text and "delivery: incomplete (250/450)" in text
    assert f"info {EID} --diagnostics" in text and "native settlement:" not in text
    assert [p["operation"] for _, p in host.calls] == ["card", "select", "receipt"]


def test_info_is_concise_by_default_and_diagnostics_shows_every_result_and_the_counts():
    row, results = h1_record(), h1_results()
    host, concise = H1Host(row, results), []
    assert oc_agy.info(EID, host=host, out=concise.append) is row
    assert "--- diagnostics ---" not in concise and not any(line.startswith("delivery: {") for line in concise)
    assert any("delivery: incomplete (250/450)" in line for line in concise)
    assert [p["operation"] for _, p in host.calls] == ["card", "select", "receipt"]

    host2, out = H1Host(row, results), []
    assert oc_agy.info(EID, host=host2, out=out.append, diagnostics=True) is row
    line = next(x for x in out if x.startswith("delivery: "))
    shown = json.loads(line[len("delivery: "):])
    assert [r["result_id"] for r in shown["results"]] == [r["result_id"] for r in results]
    assert shown["incomplete_result_ids_count"] == 250 and len(shown["incomplete_result_ids"]) == 200
    assert shown["results"][449]["proof"]["next_invocation"]["step_index"] == 449
    assert row["delivery"].get("results") is None   # display only: the host's record is not rewritten


def test_info_prints_one_neutral_doctrine_drift_line(monkeypatch):
    for drift in ("quick-worker:one", "worker-only:two"):
        row = base_record({"required_incomplete": False, "complete": True, "hook_coverage_known": True,
                           "observation_pending": False, "total_results": 0, "incomplete_result_ids": [],
                           "incomplete_result_ids_count": 0, "states": {}})
        row["labels"] = {"title": "t", "prompt_drift": drift}
        turn = TurnEnd("attention", evidence={"record": row})
        monkeypatch.setattr(oc_agy, "_room_session_data", lambda eid, drift=drift: {"prompt_drift": [drift]})
        concise = []
        oc_agy.info(EID, turn=turn, out=concise.append)
        lines = [line for line in concise if "DOCTRINE DRIFT" in line]
        assert len(lines) == 1 and drift in lines[0]
        assert "skipped prompt overrides or worker-only marker faults" in lines[0]
        assert "kept the OpenCode wording" not in lines[0]
        detailed = []
        oc_agy.info(EID, host=H1Host(row, []), turn=turn, out=detailed.append, diagnostics=True)
        assert f"prompt_drift: {drift}" in detailed


def test_info_is_silent_when_prompt_drift_is_absent_or_empty():
    for labels in ({}, {"title": "t"}, {"title": "t", "prompt_drift": ""}):
        row = base_record({"required_incomplete": False, "complete": True, "hook_coverage_known": True,
                           "observation_pending": False, "total_results": 0, "incomplete_result_ids": [],
                           "incomplete_result_ids_count": 0, "states": {}})
        row["labels"] = labels
        out = []
        oc_agy.info(EID, turn=TurnEnd("attention", evidence={"record": row}), out=out.append)
        assert not any("DOCTRINE DRIFT" in line for line in out)


def test_info_from_a_held_turn_always_reads_delivery_pages(monkeypatch):
    row, results = h1_record(), h1_results()
    # Even if a legacy dict carries a stale `results` key, post-R7 info connects and reads `delivery` pages.
    row["delivery"]["results"] = [result(999, "failed")]
    host = H1Host(row, results)
    monkeypatch.setattr(oc_agy, "connect", lambda *a, **kw: host)
    out = []
    oc_agy.info(EID, turn=TurnEnd("attention", evidence={"record": row}), out=out.append, diagnostics=True)
    shown = json.loads(next(x for x in out if x.startswith("delivery: "))[len("delivery: "):])
    assert len(shown["results"]) == 450
    assert all(r["result_id"] != "result-999" for r in shown["results"])
    assert [p["operation"] for _, p in host.calls] == ["delivery"] * 5


def test_info_diagnostics_handles_unavailable_or_failing_delivery_pages_honestly(monkeypatch):
    row = h1_record()
    row["delivery"]["results"] = [result(999, "failed")]

    def unavailable(*a, **kw):
        raise oc_backend.SeatError("host down", oc_backend.EXIT_NO_HOST)

    monkeypatch.setattr(oc_agy, "connect", unavailable)
    out = []
    oc_agy.info(EID, turn=TurnEnd("attention", evidence={"record": row}), out=out.append, diagnostics=True)
    shown = json.loads(next(x for x in out if x.startswith("delivery: "))[len("delivery: "):])
    assert "results" not in shown and shown["incomplete_result_ids_count"] == 250
    assert "delivery results: unread from the host's delivery pages (host unavailable)" in out

    failing = H1Host(row, [], fail_delivery=OSError("socket reset"))
    out2 = []
    oc_agy.info(EID, host=failing, out=out2.append, diagnostics=True)
    shown2 = json.loads(next(x for x in out2 if x.startswith("delivery: "))[len("delivery: "):])
    assert "results" not in shown2 and shown2["incomplete_result_ids_count"] == 250
    assert "delivery results: unread from the host's delivery pages (socket reset)" in out2


@pytest.mark.parametrize("page", [1, 7, 100])
def test_pages_of_any_size_reassemble_the_same_inventory(page):
    row, results = h1_record(count=23, incomplete_from=20), h1_results(count=23, incomplete_from=20)
    lines = oc_agy.wait_summary(row, socket_collection="x", host=H1Host(row, results, page=page))
    assert "showing 3 of 23" in "\n".join(lines) and "delivered=20, retained=3" in "\n".join(lines)
