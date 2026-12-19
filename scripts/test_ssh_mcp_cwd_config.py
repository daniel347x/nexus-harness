"""The maintained SSH entry survives real rendering and fixture-only installation.

Run: bash scripts/run_tests.sh scripts/test_ssh_mcp_cwd_config.py
No native runtime, candidate probe, SSH process or installed configuration is used.
"""
import json
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import opencode_server as s  # noqa: E402


def test_ssh_a100_cwd_survives_render_and_install(tmp_path):
    repo = Path(__file__).resolve().parents[1]
    assert s.REPO == repo, "Exercise the checkout under test, not the primary checkout."
    maintained = s.repo_config()
    ssh = maintained["mcp"]["servers"]["ssh-gpu1"]
    assert ssh.get("cwd") == "/home/daniel347x", (
        "The maintained SSH entry must explicitly select its supported spawn directory."
    )
    other_fields = {key: value for key, value in ssh.items() if key != "cwd"}

    config_dir = tmp_path / "config"
    user_dir = tmp_path / "user"
    quick_dir = tmp_path / "quick-worker"
    quick_dir.mkdir()
    with patch.object(s, "CONFIG_HOME", config_dir), \
         patch.object(s, "HOME", user_dir), \
         patch.object(s.agent_catalog, "QUICK_WORKER_DIR", quick_dir), \
         patch.object(s, "rendered_agent_bytes", return_value={}), \
         patch.object(s.subprocess, "run") as run, \
         patch.object(s.subprocess, "Popen") as popen:
        rendered = s.rendered_opencode_config(repo / "plugins")
        rendered_ssh = json.loads(rendered)["mcp"]["servers"]["ssh-gpu1"]
        assert rendered_ssh["cwd"] == "/home/daniel347x"
        assert {key: value for key, value in rendered_ssh.items() if key != "cwd"} == other_fields
        assert rendered_ssh == ssh

        assert s.install_files() is True
        installed = (config_dir / "opencode.json").read_bytes()
        installed_ssh = json.loads(installed)["mcp"]["servers"]["ssh-gpu1"]
        assert installed_ssh["cwd"] == "/home/daniel347x"
        assert {key: value for key, value in installed_ssh.items() if key != "cwd"} == other_fields
        assert installed_ssh == ssh
        assert installed == rendered
        run.assert_not_called()
        popen.assert_not_called()
