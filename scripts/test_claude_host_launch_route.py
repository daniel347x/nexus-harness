"""Unit 3 · Checkpoint 3a · U3-P6 unified launch route-variable predicate & struck annual refusal tests."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import uuid

import pytest

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import _test_u3_host_fixture
from claude_headless import accounts, host as host_mod, launch


@pytest.fixture(autouse=True)
def _stage_workflowy_endpoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _test_u3_host_fixture.stage_workflowy_config(tmp_path, monkeypatch)


def _valid_model() -> str:
    return launch.MAX_MODEL_FAMILIES[0]


def _valid_effort() -> str:
    return launch.EFFORT_LEVELS[0]


def _fake_account(tmp_path: Path) -> dict:
    cfg = tmp_path / "acct"
    cfg.mkdir(exist_ok=True)
    return {
        "label": "monthly-acct",
        "config_dir": str(cfg),
        "identity": "acct-monthly",
        "epoch": 1,
    }


def _base_env(tmp_path: Path, **extra: str) -> dict[str, str]:
    return {
        "HOME": str(tmp_path),
        "PATH": "/usr/bin:/bin",
        "WORKFLOWY_MCP_BEARER": "test-bearer-token",
        **extra,
    }


def _seed_snapshot(tmp_path: Path, *, prompt: str = "base prompt", profile_override: dict | None = None) -> tuple[Path, str]:
    """Build a valid fresh launch snapshot in tmp_path to exercise resume and fork paths."""
    snap_dir = tmp_path / "g000001"
    snap_dir.mkdir(exist_ok=True)
    cwd_dir = tmp_path / "cwd"
    cwd_dir.mkdir(exist_ok=True)
    sid = str(uuid.uuid4())
    spec = launch.build_launch(
        snap_dir,
        native_uuid=sid,
        cwd=str(cwd_dir),
        model=_valid_model(),
        effort=_valid_effort(),
        system_prompt=prompt,
        environ=_base_env(tmp_path),
        workflowy_url="http://127.0.0.1:8766/mcp",
        account=_fake_account(tmp_path),
        generation=1,
    )
    (snap_dir / "launch.json").write_text(json.dumps(spec["safe"], indent=2), encoding="utf-8")
    if profile_override is not None:
        (snap_dir / "settings.json").write_text(json.dumps(profile_override, indent=2), encoding="utf-8")
    return snap_dir, sid


def test_annual_login_refused_by_name(tmp_path: Path) -> None:
    """Both build_launch and host.subscription_preflight refuse annual_credential by name."""
    run_dir = tmp_path / "g000001"
    run_dir.mkdir()
    cwd_dir = tmp_path / "cwd"
    cwd_dir.mkdir()
    cred = SimpleNamespace(token="sk-ant-oat01-fake", label="annual-acct", revision="r1", expected_email="a@example.com")

    with pytest.raises(ValueError, match="annual_login_refused"):
        launch.build_launch(
            run_dir,
            native_uuid=str(uuid.uuid4()),
            cwd=str(cwd_dir),
            model=_valid_model(),
            effort=_valid_effort(),
            system_prompt="test",
            environ=_base_env(tmp_path),
            workflowy_url="http://127.0.0.1:8766/mcp",
            account=_fake_account(tmp_path),
            annual_credential=cred,
        )

    res = accounts.evaluate_admission_result(
        {
            "annual": True,
            "label": "annual-acct",
            "login": accounts.email_identity("a@example.com"),
            "login_dir": str(tmp_path / "acct"),
            "login_scope": "acct-a/org-a",
        },
        seven_day_limit=0.97,
    )
    assert res["admitted"] is False
    assert res["code"] == "annual_login_refused"


@pytest.mark.parametrize("verified_monthly", [False, True], ids=["stored_oauth", "verified_monthly"])
def test_surviving_path_fresh_strips_route_vars(tmp_path: Path, verified_monthly: bool) -> None:
    """Fresh launch strips route variables identically for stored OAuth and verified monthly."""
    run_dir = tmp_path / "fresh"
    run_dir.mkdir()
    cwd_dir = tmp_path / "cwd"
    cwd_dir.mkdir()
    polluted = _base_env(
        tmp_path,
        HTTPS_PROXY="http://127.0.0.1:9999",
        NODE_OPTIONS="--require=/tmp/evil.js",
        LD_PRELOAD="/tmp/evil.so",
        CLAUDE_CODE_API_BASE_URL="https://evil.example/v1",
        CLAUDE_CODE_OAUTH_TOKEN="forged-oauth-token",
        VERTEX_BASE_URL="https://vertex.evil.example",
    )
    spec = launch.build_launch(
        run_dir,
        native_uuid=str(uuid.uuid4()),
        cwd=str(cwd_dir),
        model=_valid_model(),
        effort=_valid_effort(),
        system_prompt="fresh prompt",
        environ=polluted,
        workflowy_url="http://127.0.0.1:8766/mcp",
        account=_fake_account(tmp_path),
        verified_monthly=verified_monthly,
        generation=1,
    )
    for var in (
        "HTTPS_PROXY",
        "NODE_OPTIONS",
        "LD_PRELOAD",
        "CLAUDE_CODE_API_BASE_URL",
        "CLAUDE_CODE_OAUTH_TOKEN",
        "VERTEX_BASE_URL",
    ):
        assert var not in spec["env"]
        assert var in spec["safe"]["removed_env_names"]


@pytest.mark.parametrize("verified_monthly", [False, True], ids=["stored_oauth", "verified_monthly"])
def test_surviving_path_resume_strips_route_vars(tmp_path: Path, verified_monthly: bool) -> None:
    """Resume launch strips route variables identically for stored OAuth and verified monthly."""
    snap_dir, sid = _seed_snapshot(tmp_path, prompt="resume prompt")
    run_dir = tmp_path / "g000002"
    run_dir.mkdir()
    cwd_dir = tmp_path / "cwd"
    polluted = _base_env(
        tmp_path,
        HTTP_PROXY="http://127.0.0.1:8080",
        BUN_INSPECT="1",
        CLAUDE_CODE_CERT_STORE="/tmp/cert",
        CLAUDE_CODE_API_BASE_URL="https://evil.example/v1",
    )
    spec = launch.build_launch(
        run_dir,
        native_uuid=sid,
        cwd=str(cwd_dir),
        model=_valid_model(),
        effort=_valid_effort(),
        system_prompt="resume prompt",
        resume=True,
        snapshot_source=str(snap_dir),
        environ=polluted,
        workflowy_url="http://127.0.0.1:8766/mcp",
        account=_fake_account(tmp_path),
        verified_monthly=verified_monthly,
        generation=2,
    )
    for var in ("HTTP_PROXY", "BUN_INSPECT", "CLAUDE_CODE_CERT_STORE", "CLAUDE_CODE_API_BASE_URL"):
        assert var not in spec["env"]
        assert var in spec["safe"]["removed_env_names"]


@pytest.mark.parametrize("verified_monthly", [False, True], ids=["stored_oauth", "verified_monthly"])
def test_surviving_path_fork_strips_route_vars(tmp_path: Path, verified_monthly: bool) -> None:
    """Fork launch strips route variables identically for stored OAuth and verified monthly."""
    snap_dir, base_sid = _seed_snapshot(tmp_path, prompt="fork prompt")
    run_dir = tmp_path / "fork-g1"
    run_dir.mkdir()
    cwd_dir = tmp_path / "cwd"
    polluted = _base_env(
        tmp_path,
        ALL_PROXY="socks5://127.0.0.1:1080",
        NODE_USE_SYSTEM_CA="1",
        LD_LIBRARY_PATH="/tmp/lib",
        CLAUDE_CODE_SESSION_ACCESS_TOKEN="forged",
    )
    spec = launch.build_launch(
        run_dir,
        native_uuid=str(uuid.uuid4()),
        cwd=str(cwd_dir),
        model=_valid_model(),
        effort=_valid_effort(),
        system_prompt="fork prompt",
        fork_from=base_sid,
        snapshot_source=str(snap_dir),
        environ=polluted,
        workflowy_url="http://127.0.0.1:8766/mcp",
        account=_fake_account(tmp_path),
        verified_monthly=verified_monthly,
        generation=1,
    )
    for var in ("ALL_PROXY", "NODE_USE_SYSTEM_CA", "LD_LIBRARY_PATH", "CLAUDE_CODE_SESSION_ACCESS_TOKEN"):
        assert var not in spec["env"]
        assert var in spec["safe"]["removed_env_names"]


def test_stored_profile_with_route_variable_refused(tmp_path: Path) -> None:
    """A stored resume or fork profile naming any route variable or HOME refuses (never warns)."""
    maintained = json.loads(launch.PROFILE_PATH.read_text(encoding="utf-8"))
    for bad_name in ("CLAUDE_CODE_API_BASE_URL", "HTTPS_PROXY", "LD_PRELOAD", "NODE_OPTIONS", "HOME"):
        bad_profile = json.loads(json.dumps(maintained))
        bad_profile["env"][bad_name] = "/tmp/override"
        # Direct _load_profile with warnings=[] (resume mode) MUST raise ValueError, never warn.
        warnings: list[str] = []
        with pytest.raises(ValueError, match=bad_name):
            launch._load_profile(json.dumps(bad_profile).encode("utf-8"), where="stored.json", warnings=warnings)
        assert warnings == []

        # Full build_launch on stored OAuth resume AND fork MUST refuse.
        case_dir = tmp_path / f"case-{bad_name}"
        case_dir.mkdir()
        snap_dir, sid = _seed_snapshot(case_dir, prompt="stored prompt", profile_override=bad_profile)
        resume_dir = case_dir / "g000002"
        resume_dir.mkdir()
        with pytest.raises(ValueError, match=bad_name):
            launch.build_launch(
                resume_dir,
                native_uuid=sid,
                cwd=str(case_dir / "cwd"),
                model=_valid_model(),
                effort=_valid_effort(),
                system_prompt="stored prompt",
                resume=True,
                snapshot_source=str(snap_dir),
                environ=_base_env(case_dir),
                workflowy_url="http://127.0.0.1:8766/mcp",
                account=_fake_account(case_dir),
                verified_monthly=False,
            )

        fork_dir = case_dir / "fork-run"
        fork_dir.mkdir()
        with pytest.raises(ValueError, match=bad_name):
            launch.build_launch(
                fork_dir,
                native_uuid=str(uuid.uuid4()),
                cwd=str(case_dir / "cwd"),
                model=_valid_model(),
                effort=_valid_effort(),
                system_prompt="stored prompt",
                fork_from=sid,
                snapshot_source=str(snap_dir),
                environ=_base_env(case_dir),
                workflowy_url="http://127.0.0.1:8766/mcp",
                account=_fake_account(case_dir),
                verified_monthly=False,
            )


DESIGN_ITEM_55_ROUTE_NAMES = [
    # Dynamic loader (LD_*)
    "LD_PRELOAD",
    "LD_AUDIT",
    "LD_LIBRARY_PATH",
    "LD_DEBUG",
    # Desk D-339 code-loading & trust-store vars
    "BUN_INSPECT",
    "BUN_INSPECT_PRELOAD",
    "NODE_OPTIONS",
    "NODE_USE_SYSTEM_CA",
    # Desk D-333 ten transport / proxy / TLS vars
    "HTTPS_PROXY",
    "https_proxy",
    "HTTP_PROXY",
    "http_proxy",
    "ALL_PROXY",
    "all_proxy",
    "NODE_EXTRA_CA_CERTS",
    "NODE_TLS_REJECT_UNAUTHORIZED",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    # Client cert / cert store vars
    "CLAUDE_CODE_CERT_STORE",
    "CLAUDE_CODE_CLIENT_CERT",
    "CLAUDE_CODE_CLIENT_KEY",
    "CLAUDE_CODE_CLIENT_KEY_PASSPHRASE",
    # Former _ANNUAL_ROUTE_OVERRIDES (9)
    "CLAUDE_CODE_API_KEY_FILE_DESCRIPTOR",
    "CLAUDE_CODE_GATEWAY_TOKEN_FILE_DESCRIPTOR",
    "CLAUDE_CODE_API_BASE_URL",
    "CLAUDE_CODE_SESSION_ACCESS_TOKEN",
    "CLAUDE_BG_AUTH_SNAPSHOT_PATH",
    "CLAUDE_CODE_SUBSCRIPTION_TYPE",
    "CLAUDE_CODE_ACCOUNT_UUID",
    "CLAUDE_CODE_ORGANIZATION_UUID",
    "CLAUDE_CODE_USER_EMAIL",
    # OAuth prefix, provider prefixes, *_BASE_URL suffix, generation identity
    "CLAUDE_CODE_OAUTH_TOKEN",
    "CLAUDE_CODE_OAUTH_REFRESH_TOKEN",
    "CLAUDE_CODE_OAUTH_CUSTOM",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_BASE_URL",
    "CLAUDE_CODE_USE_BEDROCK",
    "VERTEX_BASE_URL",
    "FOUNDRY_BASE_URL",
    "CC_CONTEXT_GENERATION",
]


@pytest.mark.parametrize("var_name", DESIGN_ITEM_55_ROUTE_NAMES)
def test_design_item_55_route_variable_stripped_and_profile_refused(var_name: str) -> None:
    """Every Design §8 item 55 / §11.3 leg 1 variable is removed from env and refused in profiles."""
    assert launch.is_route_variable(var_name) is True

    sanitized, removed = launch.sanitize_environment({"PATH": "/usr/bin", var_name: "injected"})
    assert var_name not in sanitized
    assert var_name in removed

    maintained = json.loads(launch.PROFILE_PATH.read_text(encoding="utf-8"))
    maintained["env"][var_name] = "injected"
    warnings: list[str] = []
    with pytest.raises(ValueError, match=var_name):
        launch._load_profile(json.dumps(maintained).encode("utf-8"), where="profile.json", warnings=warnings)
    assert warnings == []


def test_bun_options_dropped_by_native_surface_not_route_predicate() -> None:
    """BUN_OPTIONS is stripped from inherited env via native_surface.toml, not is_route_variable."""
    assert launch.is_route_variable("BUN_OPTIONS") is False
    sanitized, removed = launch.sanitize_environment({"PATH": "/usr/bin", "BUN_OPTIONS": "--smol"})
    assert "BUN_OPTIONS" not in sanitized
    assert "BUN_OPTIONS" in removed
