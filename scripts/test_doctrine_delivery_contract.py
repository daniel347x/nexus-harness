"""Failing-first production-owner proofs for [ap:B4PRIO] rev 2.1.

All native transport and installation effects are private test leaves. No live
session, service, installed instruction file or managed store is touched.
"""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import agent_catalog
import oc_seat
import opencode_server
import prompt_composer
from test_launch_doctrine_and_fork_completion import (
    _fixture_agent,
    _stage_install_world,
    launch_world,
)


PROFILES = {
    "opencode": {
        "quick": "opencode_quick_doctrine",
        "cast": "opencode_worker_doctrine",
        "desk-run": "opencode_desk_run",
        "desk-grill": "opencode_desk_grill",
    },
    "claude": {
        "quick": "claude_quick_worker",
        "cast": "claude_cast_worker",
        "desk-run": "claude_desk_run",
        "desk-grill": "claude_desk_grill",
    },
    "antigravity": {
        "quick": "agy_quick_worker",
        "cast": "agy_cast_worker",
        "desk-run": "agy_desk_run",
        "desk-grill": "agy_desk_grill",
    },
}
MODELS = {
    "opencode": "openai/gpt-6.1-sol",
    "claude": "anthropic/claude-opus-5-5",
    "antigravity": "antigravity/gemini-4-neon",
}


@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.parametrize(
    "engine,mode",
    [(engine, mode) for engine, modes in PROFILES.items() for mode in modes],
)
def test_prepared_role_doctrine_and_directory(engine, mode, explicit, tmp_path):
    requested = str(tmp_path / "external-project") if explicit else None
    prepared = oc_seat.prepare_launch_inputs(
        engine, mode=mode, model=MODELS[engine], variant="xhigh", cwd=requested,
    )
    assert set(prepared) == {
        "model", "requested_model", "variant", "agent", "cwd", "system_prompt",
    }
    assert isinstance(prepared["system_prompt"], str) and prepared["system_prompt"].strip()
    expected = prompt_composer.compose(
        PROFILES[engine][mode], agent=prepared["agent"], strict=True,
    )["text"]
    assert prepared["system_prompt"] == expected
    if explicit:
        assert prepared["cwd"] == requested
    elif engine == "opencode":
        expected_cwd = (
            agent_catalog.QUICK_WORKER_DIR if mode in ("quick", "cast") else oc_seat.REPO
        )
        assert prepared["cwd"] == str(expected_cwd)
    elif engine == "claude":
        assert prepared["cwd"] == str(oc_seat.REPO)
    else:
        assert prepared["cwd"] is None


def test_worker_location_alias_and_dead_carrier_metadata():
    assert oc_seat.CAST_CWD == oc_seat.QUICK_DIR == agent_catalog.QUICK_WORKER_DIR
    assert Path.home() not in oc_seat.CAST_CWD.parents
    assert not hasattr(agent_catalog, "MANAGED_QUICK_WORKER_DOCTRINE")
    native = agent_catalog.native_quick_workers_projection()
    assert native
    assert all("doctrine_source" not in row for row in native.values())


@pytest.mark.parametrize("mode", ["quick", "cast"])
@pytest.mark.parametrize("explicit", [False, True])
def test_prepared_doctrine_reaches_real_dispatch_before_birth_and_m1(
    launch_world, mode, explicit, tmp_path,
):
    store, room, env, calls = launch_world
    prepared = oc_seat.prepare_launch_inputs(
        "opencode", mode=mode, model=MODELS["opencode"], variant="xhigh",
        cwd=str(tmp_path) if explicit else None,
    )
    result = oc_seat.dispatch_two_tx(
        store=store, room=room, engine="opencode", role="worker",
        program=None, socket="[ap:DOCTEST]", body="Read the assigned socket.",
        m1_key=f"doctrine-proof:{mode}:{explicit}", no_wait=True, env=env,
        **prepared,
    )
    assert calls[0][0:2] == ("POST", "/api/session")
    assert calls[0][2]["location"] == {"directory": prepared["cwd"]}
    assert "parentID" not in calls[0][2]
    entries = [call for call in calls if "/instructions/entries/" in call[1]]
    assert len(entries) == 1
    assert entries[0][0:2] == (
        "PUT",
        f"/api/experimental/session/{result['session']}/instructions/entries/launch-doctrine",
    )
    assert entries[0][2] == {"value": prepared["system_prompt"]}
    assert prepared["system_prompt"] not in room.message(result["message_id"])["data"]["body"]
    assert room.session(result["session"], live=False)["data"]["prompt_source"] is None


@pytest.mark.parametrize("directory_exists", [False, True])
def test_installer_retires_quick_carrier_without_location_creation(
    tmp_path, monkeypatch, directory_exists,
):
    repo, config, home, _ = _stage_install_world(tmp_path)
    worker_dir = tmp_path / "worker-location"
    if directory_exists:
        worker_dir.mkdir()
        (worker_dir / "AGENTS.md").write_text("Retired quick carrier.", encoding="utf-8")
    monkeypatch.setattr(agent_catalog, "QUICK_WORKER_DIR", worker_dir)
    monkeypatch.setattr(opencode_server, "REPO", repo)
    monkeypatch.setattr(opencode_server, "CONFIG_HOME", config)
    monkeypatch.setattr(opencode_server, "HOME", home)
    monkeypatch.setattr(
        opencode_server, "rendered_agent_bytes",
        lambda: {"proof.md": _fixture_agent("proof")},
    )
    opencode_server.install_files()
    assert not (worker_dir / "AGENTS.md").exists()
    assert worker_dir.exists() is directory_exists
    assert (home / "AGENTS.md").read_text(encoding="utf-8") == prompt_composer.compose(
        "opencode_worker_doctrine", strict=True,
    )["text"]
    legacy = home / ".local/share/opencode-companion/quick-worker/AGENTS.md"
    assert legacy.read_bytes() == b"sentinel-legacy-quick-agents\n"
