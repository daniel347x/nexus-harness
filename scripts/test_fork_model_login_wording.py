"""Source wording checks for explicit self-fork model and login boundaries."""
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_reference_fork_account_paragraph_teaches_recorded_affinity_not_login_flags():
    source = (ROOT / "docs/REFERENCE.md").read_text(encoding="utf-8")
    text = " ".join(source.split("The shell examples above are native Claude forms.", 1)[1].split(
        "**What a fork may turn into**", 1,
    )[0].split())
    for obsolete in ("--login parent|default|LABEL", "meter below 90%", "at most 2 hours"):
        assert obsolete not in text
    for required in (
        "prepare_claude_preflight", "recorded login identity, directory and scope",
        "matching confirmed model", "subscription_eligibility", "parent_login_not_kept",
        "selected new-work login", "no caller login override", "not a cache-hit guarantee",
    ):
        assert required in text


def test_reference_self_fork_model_paragraph_does_not_invent_default_or_override():
    source = (ROOT / "docs/REFERENCE.md").read_text(encoding="utf-8")
    text = " ".join(source.split("The shell examples above are native Claude forms.", 1)[1].split(
        "**What a fork may turn into**", 1,
    )[0].split())
    assert "resolves to the registered model default" not in text
    assert "OpenCode Manager's refuses it" not in text
    for required in (
        "Claude and Neon", "inherited or explicit", "no substitute default",
        "OpenCode self-fork", "recorded requested model and effort",
        "does not apply", "--model", "--variant", "base-worker fork",
    ):
        assert required in text


def test_manager_guide_separates_opencode_self_fork_inheritance_from_native_choices():
    source = (ROOT / "docs/claude-headless-manager.md").read_text(encoding="utf-8")
    text = " ".join(source.split("The fork is an ordinary top-level session", 1)[1].split(
        "`oc_fork_packet`", 1,
    )[0].split())
    for required in (
        "Claude and Neon", "inherited or explicit", "no substitute default",
        "OpenCode self-fork", "recorded requested model and effort",
        "does not apply", "actual cache usage",
    ):
        assert required in text


def test_shared_and_neon_manager_prompts_qualify_self_fork_model_requests():
    shared = " ".join((ROOT / "agents/prompts/manager.md").read_text(encoding="utf-8").split())
    assert "keeps your model and level unless `--variant` changes" not in shared
    for required in ("OpenCode self-forks retain", "recorded requested model and effort",
                     "rather than applying supplied", "measured cache usage"):
        assert required in shared
    neon = " ".join((ROOT / "agents/prompts/overlays/agy_manager_runtime.md").read_text(
        encoding="utf-8",
    ).split())
    assert "keeps your native model and level" not in neon
    assert "inherited or explicitly supplied native model and level" in neon
    assert "request is not an effective-model or cache receipt" in neon
