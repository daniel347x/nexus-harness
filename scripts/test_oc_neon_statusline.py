"""Offline quota-only callback recording; no native runtime or account is used."""
from io import StringIO
import json
import os
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_neon_statusline as hook


def payload():
    return {"email": "synthetic@example.test", "plan_tier": "Ultra",
            "quota": {"gemini-weekly": {"remaining_fraction": .75, "reset_time": "2026-12-12T09:00:00Z",
                                       "reset_in_seconds": 500, "disabled": False,
                                       "unrelated_content": "DO NOT COPY THIS"}},
            "conversation_title": "PRIVATE CONVERSATION TITLE", "transcript_path": "/private/transcript",
            "context_window": {"current_usage": {"input_tokens": 500}}, "cost": {"total_usd": 20}}


def test_callback_keeps_only_quota_and_account_fields_and_separates_its_receipt_clock(tmp_path, capsys):
    path = tmp_path / "quota.json"
    assert hook.main(stdin=StringIO(json.dumps(payload())), path=path, clock=lambda: 100) == 0
    saved = json.loads(path.read_text())
    assert saved["ok"] and saved["received_at"] == 100 and saved["provider_observed_at"] is None
    assert saved["email"] == "synthetic@example.test" and saved["plan_tier"] == "Ultra"
    assert saved["quota"]["gemini-weekly"]["remaining_fraction"] == .75
    assert set(saved["quota"]["gemini-weekly"]) == {"remaining_fraction", "reset_time", "reset_in_seconds", "disabled"}
    assert "PRIVATE" not in path.read_text() and "DO NOT COPY" not in path.read_text()
    assert "context_window" not in saved and "cost" not in saved and "transcript_path" not in saved
    assert os.stat(path).st_mode & 0o777 == 0o600
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("change", [
    {"remaining_fraction": -1}, {"remaining_fraction": 1.01}, {"remaining_fraction": True},
    {"remaining_fraction": None}, {"remaining_amount": -5}, {"reset_in_seconds": "later"},
    {"disabled": "false"}, {"reset_time": {"content": "PRIVATE"}},
])
def test_unknown_quota_fields_record_unknown_instead_of_reusing_a_good_number(tmp_path, change):
    path = tmp_path / "quota.json"
    hook.record(payload(), path=path, received_at=100)
    bad = payload()
    bad["quota"]["gemini-weekly"].update(change)
    saved = hook.record(bad, path=path, received_at=101)
    assert not saved["ok"] and saved["error"]
    assert json.loads(path.read_text())["ok"] is False
    assert "PRIVATE" not in path.read_text()


@pytest.mark.parametrize("body", ["not json", "{}", "[]", '{"quota": {}}'])
def test_missing_or_malformed_quota_is_explicit_and_silent(tmp_path, capsys, body):
    path = tmp_path / "quota.json"
    hook.main(stdin=StringIO(body), path=path, clock=lambda: 100)
    assert not json.loads(path.read_text())["ok"]
    assert capsys.readouterr().out == ""


def test_an_earlier_callback_does_not_overwrite_a_later_callback(tmp_path):
    path = tmp_path / "quota.json"
    hook.record(payload(), path=path, received_at=200)
    earlier = payload()
    earlier["quota"]["gemini-weekly"]["remaining_fraction"] = .9
    hook.record(earlier, path=path, received_at=100)
    assert json.loads(path.read_text())["received_at"] == 200
    assert json.loads(path.read_text())["quota"]["gemini-weekly"]["remaining_fraction"] == .75


def test_disabled_and_amount_buckets_keep_the_native_distinction():
    result = hook.project({"quota": {"disabled-pool": {"disabled": True}, "credits": {"remaining_amount": 5}}}, 100)
    assert result["ok"] and result["quota"]["disabled-pool"] == {"disabled": True}
    assert result["quota"]["credits"] == {"remaining_amount": 5}
