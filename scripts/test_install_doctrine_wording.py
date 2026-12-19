"""Source-only checks for the documented quick-worker doctrine installation."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
INSTALL = (ROOT / "docs" / "install.md").read_text(encoding="utf-8")
LIFECYCLE = (ROOT / "docs" / "server-lifecycle.md").read_text(encoding="utf-8")


def test_first_service_start_names_the_existing_directory_preflight():
    step = INSTALL.split("8. **WSL · first OpenCode service", 1)[1].split(
        "9. **WSL and browser", 1
    )[0]
    assert 'sudo install -d -o "$(id -un)" -g "$(id -gn)" -m 0755' in step
    assert "/var/lib/opencode-companion/quick-worker" in step
    assert "before any installed-file mutation" in step
    assert step.index("sudo install -d") < step.index("bash scripts/restart_oc_server.sh")


def test_first_service_start_distinguishes_managed_and_legacy_doctrine_outputs():
    step = INSTALL.split("8. **WSL · first OpenCode service", 1)[1].split(
        "9. **WSL and browser", 1
    )[0]
    assert "`/var/lib/opencode-companion/quick-worker/AGENTS.md`" in step
    assert "`~/AGENTS.md`" in step
    assert "`~/.local/share/opencode-companion/quick-worker/AGENTS.md`" in step
    assert "Phase A" in step
    assert "catalog-rendered OpenCode agents" in step


def test_activate_setup_names_the_installer_directory_prerequisite():
    activate = LIFECYCLE.split("## Activate changes", 1)[1].split("## Warm restart", 1)[0]
    assert 'sudo install -d -o "$(id -un)" -g "$(id -gn)" -m 0755' in activate
    assert "/var/lib/opencode-companion/quick-worker" in activate
    assert "before any installed-file mutation" in activate
    assert "This is the installer's directory preflight, not session admission" in activate


def test_activate_output_list_keeps_phase_a_dual_staging_explicit():
    activate = LIFECYCLE.split("## Activate changes", 1)[1].split("## Warm restart", 1)[0]
    assert "`/var/lib/opencode-companion/quick-worker/AGENTS.md`" in activate
    assert "`~/AGENTS.md`" in activate
    assert "`~/.local/share/opencode-companion/quick-worker/AGENTS.md`" in activate
    assert "Phase A" in activate
    assert "strict `prompt_composer`" in activate
