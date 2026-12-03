"""P3 report copies reference canonical evaluation values, including flag inventories."""
import copy
import json
from pathlib import Path

import pytest

import oc_relay as R
import relay_file_records as F
from test_relay_file_records import fixture, payload


@pytest.mark.parametrize("check_id", ["C7", "C10"])
@pytest.mark.parametrize("evaluations", [1, 2])
def test_report_flag_data_is_a_reference_not_another_inventory(
        tmp_path, monkeypatch, check_id, evaluations):
    store, runtime, leg = fixture(tmp_path, monkeypatch)
    marker = "ONE CANONICAL INVENTORY ONLY"
    inventory = {"inventory": [marker, "complete original entry"]}
    facts, result = payload("")
    if check_id == "C10":
        facts["git"]["value"]["integrity"] = inventory
    check = {"id": check_id, "status": "flag", "reason": "",
             "detail": "Fixture inventory finding", "data": inventory}
    result["checks"].append(check)
    retained = []
    for number in range(1, evaluations + 1):
        leg["evaluation_pending"] = {"number": number}
        R.append_evaluation_facts(store, runtime, leg, facts, result)
        retained.append(copy.deepcopy(leg["evaluation_pending"]))
    leg["evaluations"] = retained
    leg["checks"] = copy.deepcopy(result["checks"])
    store.update(lambda state: state.update(
        legs=[leg], flags=[{"leg": 1, **copy.deepcopy(check)}]))
    report = R.write_report(store, runtime, {"reason": "series_done", "detail": "Fixture complete", "code": 0})
    summary = R.relay_identity(runtime.notes[report], "series_report")
    report_file = Path(summary["report"]["file"])
    detail = json.loads(F.read_locator(summary["report"])[0])
    assert marker not in report_file.read_text(encoding="utf-8")
    ref = detail["legs"][0]["checks"][-1]["data"]["ref"]
    raw, problem = F.read_locator(ref)
    assert problem is None and json.loads(raw) == inventory
    flag_data = detail["totals"]["flags"][0]["data"]
    refs = flag_data["refs"] if "refs" in flag_data else [flag_data["ref"]]
    assert len(refs) == evaluations
    for ref in refs:
        raw, problem = F.read_locator(ref)
        assert problem is None and json.loads(raw) == inventory
    assert all(marker not in note for note in runtime.notes.values())
