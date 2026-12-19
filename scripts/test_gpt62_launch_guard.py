"""Offline coverage of Dan's GPT-6.2 launch-only ruling and explicit --allow-gpt62 override (no env bypass)."""
from __future__ import annotations

import sys
from unittest.mock import Mock

import pytest

import gpt62_launch_guard as guard
import oc_quick
import oc_seat


@pytest.fixture
def refusing(monkeypatch):
    monkeypatch.setattr(guard, "WARNING_ONLY", False)


@pytest.mark.parametrize("model,twin", [
    ("openai/gpt-6.2-sol#max", "openai/gpt-6.1-sol#max"),
    ("openai/gpt-6.2-sol-fast#low", "openai/gpt-6.1-sol-fast#low"),
    ("openai/gpt-6.2-astra#high", "openai/gpt-6-astra#high"),
    ("openrouter/openai/gpt-6.2-sol#xhigh", "openrouter/openai/gpt-6.1-sol#xhigh"),
    ("openrouter/openai/gpt-6.2-astra#max", "openrouter/openai/gpt-6-astra#max"),
])
def test_exact_older_model_twin_retains_route_tier_and_effort(model, twin):
    assert guard.gpt61_twin(model) == twin


@pytest.mark.parametrize("model", [
    None, "openai/gpt-6.1-sol-fast#max", "openai/gpt-6-astra#max",
    "openrouter/openai/gpt-6.1-sol#high", "anthropic/claude-opus-5-5#max",
    "other/gpt-6.2-sol#high", "openrouter/another/gpt-6.2-sol#high",
])
def test_unaffected_models_do_not_warn_or_refuse(model, refusing, capsys):
    guard.check_launch(model)
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("agent,twin", [
    ("sol62-xhigh-or", "sol61-xhigh-or"),
    ("quick-sol62-fast-max", "quick-sol61-fast-max"),
    ("astra62-max-or", "astra-max-or"),
    ("quick-astra62-low", "quick-astra-low"),
])
def test_refusal_is_one_line_with_dans_ruling_and_the_exact_agent_twin(agent, twin, refusing):
    with pytest.raises(SystemExit) as error:
        guard.check_launch("openai/gpt-6.2-sol#high", agent=agent)
    text = str(error.value)
    assert len(text.splitlines()) == 1
    assert "Dan, Manager-Session-330 [ap:TP7NN2]" in text
    assert "We're not going to be using GPT-6.2 under any circumstances, for any role, period." in text
    assert f"agent {twin}" in text
    assert "openai/gpt-6.1-sol#high" in text
    assert "OC_ALLOW_GPT62" not in text


def test_only_explicit_allow_gpt62_flag_admits_the_model(refusing, monkeypatch, capsys):
    # Environment variable OC_ALLOW_GPT62=1 is ignored (U2-P18:154).
    monkeypatch.setenv("OC_ALLOW_GPT62", "1")
    with pytest.raises(SystemExit):
        guard.check_launch("openai/gpt-6.2-sol")

    # Explicit allow_gpt62=True admits the launch.
    guard.check_launch("openai/gpt-6.2-sol-fast#max", allow_gpt62=True)
    assert capsys.readouterr().out == ""


def test_running_cast_exception_warns_without_changing_the_model(monkeypatch, capsys):
    monkeypatch.setattr(guard, "WARNING_ONLY", True)
    model = {"providerID": "openai", "id": "gpt-6.2-astra", "variant": "max"}
    guard.check_launch(model, agent="quick-astra62-max")
    text = capsys.readouterr().out
    assert len(text.splitlines()) == 1
    assert "Warning only" in text and "[ap:58NKE4]" in text
    assert "openai/gpt-6-astra#max" in text and "agent quick-astra-max" in text
    assert model == {"providerID": "openai", "id": "gpt-6.2-astra", "variant": "max"}


def test_seat_validation_checks_gpt62_before_native_creation(refusing):
    with pytest.raises(SystemExit, match="Use openai/gpt-6.1-sol; explicit experiment replay override: --allow-gpt62") as exc:
        oc_seat._validate_engine_launch_choice(
            "opencode",
            agent="quick-sol62-xhigh",
            model="openai/gpt-6.2-sol",
            variant="max",
            allow_gpt62=False,
        )
    assert "OC_ALLOW_GPT62" not in str(exc.value)
    res = oc_seat._validate_engine_launch_choice(
        "opencode",
        agent="quick-sol62-xhigh",
        model="openai/gpt-6.2-sol",
        variant="max",
        allow_gpt62=True,
    )
    assert res["canonical_model"] == "openai/gpt-6.2-sol"


@pytest.mark.parametrize("worker,model,c_backend,w_backend", [
    ("quick-sol62-high", "anthropic/claude-opus-5-5", "claude", "opencode"),
    ("quick-sol61-high", "openrouter/openai/gpt-6.2-astra", "opencode", "opencode"),
])
def test_quick_program_checks_worker_and_conductor_before_runtime_io(worker, model, c_backend, w_backend, refusing, monkeypatch):
    val = Mock()
    monkeypatch.setattr(oc_seat, "validate_quick_runtime", val)
    monkeypatch.setattr(oc_quick.oc_backend, "connect", Mock())
    with pytest.raises(SystemExit, match="GPT-6.2 launch"):
        oc_quick.check_runtimes(
            worker,
            model,
            "high",
            conductor_backend=c_backend,
            conductor_directory=str(oc_quick.oc_launch.CONDUCTOR_CWD),
            worker_directory=str(oc_seat.QUICK_DIR),
            worker_backend=w_backend,
            dry_run=True,
        )
    val.assert_not_called()


def test_quick_program_override_reaches_both_runtime_choices(refusing, monkeypatch):
    checked = []
    monkeypatch.setattr(oc_seat, "validate_quick_runtime", lambda model, **kw: checked.append(model))
    res = oc_quick.check_runtimes(
        "quick-sol62-high",
        "openai/gpt-6.2-astra",
        "max",
        conductor_backend="opencode",
        conductor_directory=str(oc_quick.oc_launch.CONDUCTOR_CWD),
        worker_directory=str(oc_seat.QUICK_DIR),
        worker_backend="opencode",
        dry_run=True,
        allow_gpt62=True,
    )
    assert res["conductor_backend"] == "opencode"
    assert [model["id"] for model in checked] == ["gpt-6.2-astra", "gpt-6.2-sol"]


@pytest.mark.parametrize("command,arguments,handler", [
    ("create", ["--program", "[ap:PROG01]", "--agent", "sol62-xhigh", "--role", "lead",
                "--manifest-ap", "[ap:READING]"], "cmd_create"),
    ("quick", ["--agent", "quick-sol62-high", "--socket", "[ap:SOCKET]", "--no-wait"], "cmd_quick"),
    ("dispatch", ["--agent", "sol62-high", "--socket", "[ap:SOCKET]",
                  "--program", "[ap:PROG01]", "--no-wait"], "cmd_dispatch"),
])
def test_every_seat_launch_cli_accepts_the_explicit_override(command, arguments, handler, monkeypatch):
    called = []
    monkeypatch.setattr(oc_seat, handler, lambda args, **kw: called.append(args) or 0)
    monkeypatch.setattr(sys, "argv", ["oc_seat.py", command, *arguments, "--allow-gpt62"])
    assert oc_seat.main() == 0
    assert called[0].allow_gpt62 is True
