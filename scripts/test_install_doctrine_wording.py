"""Source-only checks for the documented shared worker Location and launch-doctrine installation."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
INSTALL = (ROOT / "docs" / "install.md").read_text(encoding="utf-8")
LIFECYCLE = (ROOT / "docs" / "server-lifecycle.md").read_text(encoding="utf-8")


def test_first_service_start_names_explicit_shared_location_creation():
    step = " ".join(INSTALL.split("8. **WSL · first OpenCode service", 1)[1].split(
        "9. **WSL and browser", 1
    )[0].split())
    assert 'sudo install -d -o "$(id -un)" -g "$(id -gn)" -m 0755' in step
    assert "/var/lib/opencode-companion/quick-worker" in step
    assert "shared managed-worker native Location" in step
    assert (
        "This explicit act creates the default OpenCode native Location used by quick, cast, "
        "standing and daily sessions" in step
    )
    assert "not a doctrine-install prerequisite" in step
    assert "no launch-time directory fallback is added" in step
    assert "before any installed-file mutation" not in step
    assert step.index("sudo install -d") < step.index("bash scripts/restart_oc_server.sh")


def test_first_service_start_distinguishes_retained_home_guidance_and_quick_retirement():
    step = " ".join(INSTALL.split("8. **WSL · first OpenCode service", 1)[1].split(
        "9. **WSL and browser", 1
    )[0].split())
    assert "`~/AGENTS.md`" in step
    assert "Conductor, TUI and explicit-home readers" in step
    assert (
        "The known quick-worker `AGENTS.md` at `/var/lib/opencode-companion/quick-worker` "
        "is retired when present" in step
    )
    assert "absent is already retired; the directory is not removed" in step
    assert "one native `launch-doctrine` entry" in step
    assert "catalog-rendered OpenCode agents" in step
    assert "`~/.local/share/opencode-companion/quick-worker/AGENTS.md`" not in step
    assert "Phase A" not in step


def test_activate_setup_names_explicit_shared_location_creation():
    activate = " ".join(LIFECYCLE.split("## Activate changes", 1)[1].split(
        "## Warm restart", 1
    )[0].split())
    assert 'sudo install -d -o "$(id -un)" -g "$(id -gn)" -m 0755' in activate
    assert "/var/lib/opencode-companion/quick-worker" in activate
    assert "shared managed-worker native Location" in activate
    assert (
        "This explicit act creates the default OpenCode native Location used by quick, cast, "
        "standing and daily sessions" in activate
    )
    assert "not a doctrine-install prerequisite, a launch-time mkdir fallback or session admission" in activate
    assert "before any installed-file mutation" not in activate
    assert "installer's directory preflight, not session admission" not in activate


def test_activate_section_keeps_quick_retirement_and_launch_doctrine_explicit():
    activate = " ".join(LIFECYCLE.split("## Activate changes", 1)[1].split(
        "## Warm restart", 1
    )[0].split())
    assert "`~/AGENTS.md`" in activate
    assert "Conductor, TUI and explicit-home readers" in activate
    assert (
        "retirement of the known managed quick-worker `AGENTS.md` at "
        "`/var/lib/opencode-companion/quick-worker` when present" in activate
    )
    assert "absent is already retired; the shared Location directory is not removed" in activate
    assert "composed at launch and delivered as one native `launch-doctrine` entry" in activate
    assert "strict `prompt_composer`" in activate
    assert "`/var/lib/opencode-companion/quick-worker/AGENTS.md`" not in activate
    assert "before installed mutations" not in activate
    assert "Phase A" not in activate
