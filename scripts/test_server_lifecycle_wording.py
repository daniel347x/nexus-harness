"""Targeted wording checks for the documented direct OpenCode restart path."""

from pathlib import Path


TEXT = (Path(__file__).resolve().parents[1] / "docs" / "server-lifecycle.md").read_text(
    encoding="utf-8"
)


def test_direct_modes_do_not_claim_manager_or_all_session_idle_admission():
    opening = TEXT.split("## Activate changes", 1)[0]
    assert "no running-Manager or all-session-idle admission check" in opening
    assert "separate stop-gated request" in opening


def test_activate_candidate_failure_distinguishes_foreign_plugin_side_effects():
    activate = TEXT.split("## Activate changes", 1)[1].split(
        "## Warm restart", 1
    )[0]
    assert "nothing is\ninstalled or reloaded" not in activate
    for current in (
        "before routine installation",
        "foreign-plugin",
        "before its final judgment",
        "later refusal",
        "not proof of zero filesystem effects",
    ):
        assert current in activate


def test_default_restart_sequence_puts_the_lock_before_checks_and_install():
    steps = TEXT.split("The script:\n", 1)[1].split(
        "`--check` runs the isolated", 1
    )[0]
    assert steps.startswith("1. Acquires the non-blocking restart lock")
    assert "2. Checks the configured remote Workflowy MCP" in steps
    assert "3. **Checks the candidate config**" in steps
    assert steps.index("3. **Checks the candidate config**") < steps.index(
        "4. Installs"
    )


def test_no_handoff_default_path_keeps_the_offline_maintenance_stop_branch():
    steps = TEXT.split("The script:\n", 1)[1].split(
        "`--check` runs the isolated", 1
    )[0]
    for current in (
        "offline maintenance can also require the verified stop",
        "starts `oc-opencode.service` through `start_service`",
        "no handoff or verified stop is selected",
        "native `opencode service stop`",
        "before settings and the same unit start",
        "not a certificate that every native turn",
    ):
        assert current in steps


def test_mcp_readiness_note_keeps_degraded_success_separate_from_connected():
    steps = TEXT.split("The script:\n", 1)[1].split(
        "`--check` runs the isolated", 1
    )[0]
    for current in (
        "initial remote-daemon check was unreachable",
        "`degraded`",
        "exit 0",
        "other disconnected cases raise",
    ):
        assert current in steps


def test_installer_step_does_not_teach_legacy_plugin_copying():
    raw_install = TEXT.split("4. Installs", 1)[1].split("5. Reloads", 1)[0]
    assert "`plugins/*.ts`\n   (copy-only)" not in raw_install
    install = " ".join(raw_install.split())
    assert "removes legacy copied companion plugins" in install
    assert "preserves foreign plugins" in install
    assert "agent_catalog.QUICK_WORKER_DIR/AGENTS.md" in install
    assert "retires only the known managed quick-worker file at" in install
    assert "`unlink(missing_ok=True)`" in install
    assert "there is no quick-directory preflight" in install
    assert "quick directory is checked for existence and writability before installed mutations" not in install
    assert "before installed mutations" not in install
    assert "one native `launch-doctrine` InstructionEntry PUT" in install
    assert "`sessions.prompt_source` remains `NULL`" in install
