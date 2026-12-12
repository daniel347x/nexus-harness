"""Actual script entry points with private state and no route to native quota."""
import json
import os
from pathlib import Path
import shlex
import sqlite3
import subprocess
import sys
import time

import pytest


@pytest.mark.parametrize("json_mode", [False, True], ids=["text", "json"])
@pytest.mark.parametrize("hand_import", [False, True], ids=["pooled", "hand-import"])
def test_neon_script_entry_keeps_one_module_and_hand_import_offline(tmp_path, json_mode, hand_import):
    """Execute the real CLI, including imports from its renderer, without a production reader."""
    scripts = Path(__file__).resolve().parent
    home = tmp_path / "home"
    home.mkdir()
    state_root = home / ".local/state"
    cache = state_root / "opencode-companion/api-key-usage"
    registry = home / "subscriptions.json"
    registry.write_text(json.dumps({"schemaVersion": 1, "accounts": [
        {"provider": "neon", "label": "home", "credentials": [{"kind": "local"}]}]}))
    now = time.time()
    hand = {"bucket": "Gemini Models", "taken_at": now - 10, "taken_by": "Offline CLI fixture",
            "windows": {key: {"remaining_fraction": fraction, "resets_at": now + seconds}
                        for key, fraction, seconds in (("5h", .9, 3600), ("weekly", .98, 6 * 86400))}}
    hand_file = tmp_path / "hand.json"
    hand_file.write_text(json.dumps(hand))

    # The pooled mode reads a genuine private host record, not a patched reader.
    host_db = state_root / "opencode-companion/claude-headless/host.sqlite3"
    host_db.parent.mkdir(parents=True)
    transcript = tmp_path / "transcript.jsonl"
    native = {"type": "PLANNER_RESPONSE", "source": "MODEL", "status": "DONE", "step_index": 1,
              "model": "gemini-4-neon-xhigh", "created_at": now - 60,
              "input_tokens": 1_000_000, "cache_read_tokens": 2_000_000, "output_tokens": 100_000}
    from claude_headless.agy_context import Transcript
    from claude_headless.store import Store
    from test_agy_context import record_at, source_at
    store = Store(host_db.parent)
    try:
        record = record_at(host_db.parent, native="offline-native")
        record.update(host_uuid="offline-host", execution_id="agy-offline-host", generation=1,
                      model="gemini-4-neon", effort="xhigh", agent="quick-neon-xhigh",
                      program="[ap:PROG]", socket="[ap:SOCK]", parent=None, labels={},
                      choices={"verified": True}, own_turn="idle",
                      tasks={"coverage": "complete", "items": []}, first_launched_at=now - 100)
        store.agy_put("execution", "offline-host", record)
        rows = [{"step_index": 0, "type": "USER_INPUT", "source": "USER_EXPLICIT", "status": "DONE",
                 "content": "offline CLI fixture input", "created_at": now - 120}, native]
        payload = source_at(host_db.parent, record, rows)
        assert Transcript(store, record).observe(payload)["ok"]
        store.agy_put("receipt", "offline-host", {
            "message_uuid": "input", "generation": 1, "write_intent": True, "status": "responded",
            "original": "offline CLI fixture input", "submitted": "offline CLI fixture input",
            "accepted_at": now - 50}, "input")
    finally:
        store.db.close()

    invocations = tmp_path / "native-invocations.txt"
    payload = {"status": "success", "command": {"data": {"groups": [{"name": "Gemini Models", "buckets": [
        {"window": key, "remaining_fraction": .7, "reset_time": now + seconds}
        for key, seconds in (("5h", 3600), ("weekly", 6 * 86400))]}]}}}
    payload_file = tmp_path / "quota-payload.json"
    payload_file.write_text(json.dumps(payload))
    bootstrap = tmp_path / "bootstrap"
    bootstrap.mkdir()
    identity = tmp_path / "module-identity.json"
    # This does not import Neon before __main__. It forbids any subprocess.Popen (P2 rev 2.5 N10)
    # and wires the host verb antigravity quota_read and antigravity.login_account to offline doubles.
    (bootstrap / "sitecustomize.py").write_text(
        "import atexit, json, os, pathlib, sys\n"
        "def offline(event, args):\n"
        "    if event == 'socket.connect':\n"
        "        raise RuntimeError('No network connection in the CLI fixture')\n"
        "    if event == 'subprocess.Popen':\n"
        "        raise RuntimeError('oc_usage_neon must never spawn a subprocess (N10)')\n"
        "sys.addaudithook(offline)\n"
        "from claude_headless import antigravity\n"
        "antigravity.login_account = lambda: {'identity': '0123456789abcdef', 'label': 'neon:home'}\n"
        "import oc_agy\n"
        "class FakeHost:\n"
        "    health = {'antigravity_interface': True, 'antigravity_operations': ['quota_read']}\n"
        "    def call(self, method, **params):\n"
        "        assert method == 'antigravity'\n"
        "        with pathlib.Path(os.environ['NEON_TEST_INVOCATIONS']).open('a') as out:\n"
        "            out.write(params['operation'] + '\\n')\n"
        "        return json.loads(pathlib.Path(os.environ['NEON_TEST_PAYLOAD']).read_text())\n"
        "oc_agy.connect = lambda *a, **kw: FakeHost()\n"
        "import oc_subscriptions\n"
        "oc_subscriptions.Context.integrations = lambda self: []\n"
        "if 'oc_usage_neon' in sys.modules:\n"
        "    raise SystemExit('The fixture must not preload the module being tested')\n"
        "def report():\n"
        "    main = sys.modules['__main__']\n"
        "    api = sys.modules['oc_usage_api']\n"
        "    pathlib.Path(os.environ['NEON_TEST_IDENTITY']).write_text(json.dumps({\n"
        "        'same_module': sys.modules.get('oc_usage_neon') is main,\n"
        "        'same_reader': api.PROVIDERS['neon']['read'] is main._read_neon,\n"
        "        'state_dir': str(api.STATE_DIR)}))\n"
        "atexit.register(report)\n"
    )
    env = {**os.environ, "HOME": str(home), "XDG_STATE_HOME": str(state_root),
           "XDG_CONFIG_HOME": str(home / ".config"), "XDG_DATA_HOME": str(home / ".local/share"),
           "OC_SUBSCRIPTIONS": str(registry), "NEON_TEST_INVOCATIONS": str(invocations),
           "NEON_TEST_PAYLOAD": str(payload_file), "NEON_TEST_IDENTITY": str(identity),
           "PYTHONPATH": os.pathsep.join((str(bootstrap), str(scripts)))}
    command = [sys.executable, str(scripts / "oc_usage_neon.py")]
    if hand_import:
        command += ["--account", "neon:home", "--import-reading", str(hand_file)]
    if json_mode:
        command.append("--json")
    completed = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30)
    assert completed.returncode == 0, completed.stderr
    assert "duplicate usage provider" not in completed.stderr
    assert json.loads(identity.read_text()) == {
        "same_module": True, "same_reader": True, "state_dir": str(cache)}
    if json_mode:
        reading = json.loads(completed.stdout)
        assert reading["ok"], reading.get("error")
        assert reading["provider_data"]["measurement"] == ("manual" if hand_import else "pooled_estimate")
        assert len(reading["windows"]) == 2
        if hand_import:
            assert reading["observed_at"] == hand["taken_at"]
            assert reading["windows"][0]["remaining"] == pytest.approx(90)
    else:
        assert f"Neon · {'home · manual' if hand_import else 'host · pooled estimate'}" in completed.stdout
        assert "room unknown" not in completed.stdout and "RuntimeError" not in completed.stdout
    if hand_import:
        assert not invocations.exists()
        assert not (cache / "neon-native-quota.json").exists()
        saved = json.loads((cache / "neon-manual-calibration.json").read_text())
        assert saved["accounts"]["home"] == hand
    else:
        assert invocations.read_text().splitlines() == ["quota_read"]
        state = json.loads((cache / "neon-native-quota.json").read_text())
        assert state["error"] is None
        assert state["last_read_status"] == "ok"
        assert state["next_read_at"] - state["last_attempt_at"] == 3600
