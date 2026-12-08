"""C1 (P1 [ap:NQ6Z23] §6 R6): `oc_agy.wait_summary` and `info` read the host's `delivery` pages where the host
advertises `delivery`, and otherwise print today's output byte for byte. Synthetic host doubles only; no native owner,
service or host socket is touched."""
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
# What the resident host (f352a022) advertises: no `delivery` operation.
TODAY_OPS = ["launch", "state", "list", "receipt", "context", "changes", "select", "inputs", "events",
             "turn_reply", "close", "fork", "resume", "load"]
H1_OPS = TODAY_OPS + ["card", "resolve", "delivery"]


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


def today_record():
    """Today's `state`: the whole delivery report, every result with its proof."""
    results = [result(n) for n in range(4)] + [result(4, "retained")]
    return base_record({"required_incomplete": True, "complete": False, "hook_coverage_known": True,
                        "observation_pending": False, "observation_reason": None, "reason": None,
                        "total_results": 5, "states": {"delivered": 4, "retained": 1},
                        "incomplete_result_ids": ["result-004"], "results": results,
                        "view": "complete operator inventory",
                        "source": "native boundary receipts, not hook stdout"})


class TodayHost:
    """The resident host: answers `card`/`select` (or `state`) whole and has no `delivery` operation."""
    health = {"protocol_version": 1, "antigravity_interface": 1, "antigravity_operations": TODAY_OPS}

    def __init__(self, record):
        self.record, self.calls = record, []

    def _stored_card(self):
        card = phase_card(self.record.get("phase", "attention"), "neon", EID)
        card.update(generation=self.record.get("generation", 3), native_id=NATIVE, version=1)
        card["episode"]["input"] = MID
        card["episode"]["outcome"] = "succeeded"
        card["faults"] = [{"code": r} for r in self.record.get("reasons") or ()]
        return {**self.record, "card1": card, "version": 1, "card_version": 1}

    def call(self, method, **params):
        self.calls.append((method, dict(params)))
        assert method == "antigravity"
        op = params["operation"]
        if op == "card":
            return {"card": self._stored_card(), "store": "fixture", "version": 1,
                    "card_version": 1, "writer": {"tick_age_ms": 1}}
        if op == "select":
            return {"rows": [self.record], "has_more": False}
        if op == "receipt":
            return None
        assert params == {"operation": "state", "execution_id": EID}, params
        return self.record


# Today's output for today_record(), captured at the base 80bcbdc6 (before C1) by running the base's
# oc_agy.wait_summary(row, socket_collection="not checked; native attention") and oc_agy.info(EID, host=TodayHost(row)).
GOLDEN_SUMMARY = [
    "native settlement: agy-44444444-4444-4444-8444-444444444444 · native id 55555555-5555-4555-8555-555555555555 · generation 3 · host phase attention",
    "work: owner owned · durability verified · own turn idle · fully idle true · active response false · tasks 0 (coverage complete) · wake pending false · pending inputs 0",
    "socket [ap:DELIV1] · first input 66666666-6666-4666-8666-666666666666 · socket collection: not checked; native attention",
    "delivery: total 5 · required_incomplete: true · required incomplete count 1 · complete false · hook coverage known true · observation pending false",
    "delivery states: delivered=4, retained=1",
    "delivery result sample: showing 3 of 5; details omitted from ordinary wait; full inventory and proofs via info below",
    "  result: result_id result-004 · native_session_id 55555555-5555-4555-8555-555555555555 · tool_call_id call-4 · state retained · required true · source_bytes 104 · source_sha256 bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb · reason Exact native boundary observed · residency full original observed",
    "    proof: accepted true · delivered false · intervening_checkpoint false",
    "    historical consuming invocation: cursor native:4 · step_index 4 · model gemini-4-neon",
    "    artifact_path: /retained/antigravity/44444444-4444-4444-8444-444444444444/results/result-004/original.bin",
    "  result: result_id result-003 · native_session_id 55555555-5555-4555-8555-555555555555 · tool_call_id call-3 · state delivered · required true · source_bytes 103 · source_sha256 bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb · reason Exact native boundary observed · residency full original observed",
    "    proof: accepted true · delivered true · intervening_checkpoint false",
    "    historical consuming invocation: cursor native:3 · step_index 3 · model gemini-4-neon",
    "    artifact_path: /retained/antigravity/44444444-4444-4444-8444-444444444444/results/result-003/original.bin",
    "  result: result_id result-002 · native_session_id 55555555-5555-4555-8555-555555555555 · tool_call_id call-2 · state delivered · required true · source_bytes 102 · source_sha256 bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb · reason Exact native boundary observed · residency full original observed",
    "    proof: accepted true · delivered true · intervening_checkpoint false",
    "    historical consuming invocation: cursor native:2 · step_index 2 · model gemini-4-neon",
    "    artifact_path: /retained/antigravity/44444444-4444-4444-8444-444444444444/results/result-002/original.bin",
    "retained run artifacts: /retained/antigravity/44444444-4444-4444-8444-444444444444",
    "full retained details (explicit inspection): `bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc_seat.sh info agy-44444444-4444-4444-8444-444444444444`",
]
GOLDEN_INFO = [
    "⚠️ agy-44444444-4444-4444-8444-444444444444 · attention · settled · antigravity (owner=owned)",
    "   - required tool delivery is incomplete",
    "--- diagnostics ---",
    "native id 55555555-5555-4555-8555-555555555555 · socket [ap:DELIV1] · generation 3 · cwd /w",
    "choices: null",
    "hook_coverage: null",
    "last_input_uuid: \"66666666-6666-4666-8666-666666666666\"",
    "pending_message_uuids: null",
    "work: null",
    "usage: null",
    "delivery: {\"complete\": false, \"hook_coverage_known\": true, \"incomplete_result_ids\": [\"result-004\"], \"observation_pending\": false, \"observation_reason\": null, \"reason\": null, \"required_incomplete\": true, \"results\": [{\"artifact_path\": \"/retained/antigravity/44444444-4444-4444-8444-444444444444/results/result-000/original.bin\", \"native_session_id\": \"55555555-5555-4555-8555-555555555555\", \"proof\": {\"accepted\": true, \"delivered\": true, \"intervening_checkpoint\": false, \"next_invocation\": {\"cursor\": \"native:0\", \"model\": \"gemini-4-neon\", \"step_index\": 0}}, \"reason\": \"Exact native boundary observed\", \"required\": true, \"residency\": \"full original observed\", \"result_id\": \"result-000\", \"source_bytes\": 100, \"source_sha256\": \"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb\", \"state\": \"delivered\", \"tool_call_id\": \"call-0\"}, {\"artifact_path\": \"/retained/antigravity/44444444-4444-4444-8444-444444444444/results/result-001/original.bin\", \"native_session_id\": \"55555555-5555-4555-8555-555555555555\", \"proof\": {\"accepted\": true, \"delivered\": true, \"intervening_checkpoint\": false, \"next_invocation\": {\"cursor\": \"native:1\", \"model\": \"gemini-4-neon\", \"step_index\": 1}}, \"reason\": \"Exact native boundary observed\", \"required\": true, \"residency\": \"full original observed\", \"result_id\": \"result-001\", \"source_bytes\": 101, \"source_sha256\": \"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb\", \"state\": \"delivered\", \"tool_call_id\": \"call-1\"}, {\"artifact_path\": \"/retained/antigravity/44444444-4444-4444-8444-444444444444/results/result-002/original.bin\", \"native_session_id\": \"55555555-5555-4555-8555-555555555555\", \"proof\": {\"accepted\": true, \"delivered\": true, \"intervening_checkpoint\": false, \"next_invocation\": {\"cursor\": \"native:2\", \"model\": \"gemini-4-neon\", \"step_index\": 2}}, \"reason\": \"Exact native boundary observed\", \"required\": true, \"residency\": \"full original observed\", \"result_id\": \"result-002\", \"source_bytes\": 102, \"source_sha256\": \"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb\", \"state\": \"delivered\", \"tool_call_id\": \"call-2\"}, {\"artifact_path\": \"/retained/antigravity/44444444-4444-4444-8444-444444444444/results/result-003/original.bin\", \"native_session_id\": \"55555555-5555-4555-8555-555555555555\", \"proof\": {\"accepted\": true, \"delivered\": true, \"intervening_checkpoint\": false, \"next_invocation\": {\"cursor\": \"native:3\", \"model\": \"gemini-4-neon\", \"step_index\": 3}}, \"reason\": \"Exact native boundary observed\", \"required\": true, \"residency\": \"full original observed\", \"result_id\": \"result-003\", \"source_bytes\": 103, \"source_sha256\": \"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb\", \"state\": \"delivered\", \"tool_call_id\": \"call-3\"}, {\"artifact_path\": \"/retained/antigravity/44444444-4444-4444-8444-444444444444/results/result-004/original.bin\", \"native_session_id\": \"55555555-5555-4555-8555-555555555555\", \"proof\": {\"accepted\": true, \"delivered\": false, \"intervening_checkpoint\": false, \"next_invocation\": {\"cursor\": \"native:4\", \"model\": \"gemini-4-neon\", \"step_index\": 4}}, \"reason\": \"Exact native boundary observed\", \"required\": true, \"residency\": \"full original observed\", \"result_id\": \"result-004\", \"source_bytes\": 104, \"source_sha256\": \"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb\", \"state\": \"retained\", \"tool_call_id\": \"call-4\"}], \"source\": \"native boundary receipts, not hook stdout\", \"states\": {\"delivered\": 4, \"retained\": 1}, \"total_results\": 5, \"view\": \"complete operator inventory\"}",
    "context: {\"ok\": false, \"reason\": \"no boundary yet\"}",
]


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

    def __init__(self, record, results, page=100):
        self.record, self.results, self.page, self.calls = record, results, page, []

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
        ordered = sorted(self.results, key=lambda r: r["result_id"])
        after = params.get("after")
        rest = [r for r in ordered if after is None or r["result_id"] > after]
        page = rest[:self.page]
        more = len(rest) > self.page
        return {"results": [{k: r[k] for k in ("result_id", "required", "state", "proof")} for r in page],
                "has_more": more, "next_after": page[-1]["result_id"] if more else None, "version": 77}


def test_without_delivery_the_summary_is_todays_output_byte_for_byte():
    row = today_record()
    host = TodayHost(row)
    lines = oc_agy.wait_summary(row, socket_collection="not checked; native attention", host=host)
    assert lines == GOLDEN_SUMMARY
    assert oc_agy.wait_summary(row, socket_collection="not checked; native attention") == GOLDEN_SUMMARY
    assert host.calls == []   # the summary asks nothing of today's host


def test_without_delivery_info_is_concise_by_default_and_diagnostics_keeps_golden_block():
    row = today_record()
    host, out = TodayHost(row), []
    assert oc_agy.info(EID, host=host, out=out.append) is row
    assert out[0] == GOLDEN_INFO[0] and out[1] == GOLDEN_INFO[1]
    assert "--- diagnostics ---" not in out and not any(line.startswith("delivery: {") for line in out)
    assert any("delivery: incomplete (1/5: delivered=4, retained=1)" in line for line in out)
    assert [p["operation"] for _, p in host.calls] == ["card", "select", "receipt"]

    host2, diag = TodayHost(row), []
    assert oc_agy.info(EID, host=host2, out=diag.append, diagnostics=True) is row
    assert diag[diag.index("--- diagnostics ---"):] == GOLDEN_INFO[GOLDEN_INFO.index("--- diagnostics ---"):]
    assert [p["operation"] for _, p in host2.calls] == ["card", "select", "receipt"]


def test_info_from_a_held_turn_opens_no_connection_for_todays_whole_report(monkeypatch):
    """`oc.sh info` hands info the turn it already read, with no host: today's report carries its results, so info
    asks nothing more (today's request pattern)."""
    row = today_record()
    def forbidden(*a, **kw):
        raise AssertionError("info connected to the host for a report that already holds its results")
    monkeypatch.setattr(oc_agy, "connect", forbidden)
    out = []
    oc_agy.info(EID, turn=TurnEnd("attention", evidence={"record": row}), out=out.append, diagnostics=True)
    assert out[out.index("--- diagnostics ---"):] == GOLDEN_INFO[GOLDEN_INFO.index("--- diagnostics ---"):]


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


def test_with_delivery_a_wait_is_concise_and_decides_on_the_scalars():
    row, results = h1_record(), h1_results()
    host, out = H1Host(row, results), []
    assert oc_agy.wait(EID, host=host, out=out.append, max_s=0) == oc_backend.EXIT_ATTENTION
    text = "\n".join(out)
    assert "NEEDS ATTENTION" in text and "delivery: incomplete (250/450)" in text
    assert f"info {EID} --diagnostics" in text and "native settlement:" not in text
    assert [p["operation"] for _, p in host.calls] == ["card", "select", "receipt"]


def test_with_delivery_info_shows_every_result_and_the_counts():
    row, results = h1_record(), h1_results()
    host, out = H1Host(row, results), []
    assert oc_agy.info(EID, host=host, out=out.append, diagnostics=True) is row
    line = next(x for x in out if x.startswith("delivery: "))
    shown = json.loads(line[len("delivery: "):])
    assert [r["result_id"] for r in shown["results"]] == [r["result_id"] for r in results]
    assert shown["incomplete_result_ids_count"] == 250 and len(shown["incomplete_result_ids"]) == 200
    assert shown["results"][449]["proof"]["next_invocation"]["step_index"] == 449
    assert row["delivery"].get("results") is None   # display only: the host's record is not rewritten


def test_info_from_a_held_turn_reads_the_pages_of_a_host_that_advertises_delivery(monkeypatch):
    row, results = h1_record(), h1_results()
    host = H1Host(row, results)
    monkeypatch.setattr(oc_agy, "connect", lambda *a, **kw: host)
    out = []
    oc_agy.info(EID, turn=TurnEnd("attention", evidence={"record": row}), out=out.append, diagnostics=True)
    shown = json.loads(next(x for x in out if x.startswith("delivery: "))[len("delivery: "):])
    assert len(shown["results"]) == 450
    assert [p["operation"] for _, p in host.calls] == ["delivery"] * 5


@pytest.mark.parametrize("page", [1, 7, 100])
def test_pages_of_any_size_reassemble_the_same_inventory(page):
    row, results = h1_record(count=23, incomplete_from=20), h1_results(count=23, incomplete_from=20)
    lines = oc_agy.wait_summary(row, socket_collection="x", host=H1Host(row, results, page=page))
    assert "showing 3 of 23" in "\n".join(lines) and "delivered=20, retained=3" in "\n".join(lines)
