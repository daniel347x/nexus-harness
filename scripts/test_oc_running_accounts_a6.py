"""Unit 6 A6 real-boundary tests for `scripts/oc_running_accounts.py`.

Proves `plan_labels` resolves `labels["neon"]` strictly from Antigravity's native login file
matched against enabled Neon accounts via `oc_subscriptions._neon_identity_hash` (zero `selected_at`
and zero single-account `neon_accounts[0]` fallback), preserves single-account plan resolution and
loud `RegistryError` propagation, and keeps `session_pool`/`build_running_json` logins strictly
from `Room.session.login`. Uses `tmp_path` only; zero live login, registry, store, or network I/O.
"""
from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from claude_headless import antigravity  # noqa: E402
import oc_running_accounts as run_acc  # noqa: E402
import oc_subscriptions as subs  # noqa: E402


def _write_registry(path: Path, accounts: list[dict]) -> Path:
    path.write_text(
        json.dumps({"schemaVersion": 1, "accounts": accounts}),
        encoding="utf-8",
    )
    return path


def _write_neon_login(path: Path, payload: object) -> Path:
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _neon_hash(email: str) -> str:
    return hashlib.sha256(email.strip().lower().encode("utf-8")).hexdigest()[:16]


def test_plan_labels_matches_active_neon_login_by_email_and_hex_hash(tmp_path: Path) -> None:
    """Enabled Neon account matching `antigravity.login_account` sets `labels['neon']` (email and 16-hex forms)."""
    email_disabled = "disabled@example.invalid"
    email_personal = "personal@example.invalid"
    email_work = "Work.User@Example.Invalid"
    work_hash = _neon_hash(email_work)

    reg = _write_registry(
        tmp_path / "subscriptions.json",
        [
            {"provider": "neon", "label": "disabled-acct", "enabled": False, "credentials": [{"kind": "local", "id": email_disabled}]},
            {"provider": "neon", "label": "host", "enabled": True, "credentials": [{"kind": "local", "id": None}]},
            {"provider": "neon", "label": "unattributed", "enabled": True, "credentials": [{"kind": "local", "id": None}]},
            {"provider": "neon", "label": "no-id", "enabled": True, "credentials": [{"kind": "local", "id": None}]},
            {"provider": "neon", "label": "personal", "enabled": True, "credentials": [{"kind": "local", "id": email_personal}]},
            {"provider": "neon", "label": "work", "enabled": True, "credentials": [{"kind": "local", "id": work_hash}]},
        ],
    )

    login_disabled = _write_neon_login(tmp_path / "login-disabled.json", {"id_token_email": email_disabled})
    assert run_acc.plan_labels(str(reg), login_path=login_disabled) == {}

    login_personal = _write_neon_login(tmp_path / "login-personal.json", {"id_token_email": email_personal})
    assert run_acc.plan_labels(str(reg), login_path=login_personal) == {"neon": "personal"}

    login_work = _write_neon_login(tmp_path / "login-work.json", {"id_token_email": email_work})
    assert antigravity.login_account(login_path=login_work)["identity"] == work_hash
    assert run_acc.plan_labels(str(reg), login_path=login_work) == {"neon": "work"}


@pytest.mark.parametrize(
    "case",
    ["missing_file", "invalid_json", "not_object", "missing_email", "unmatched_email", "no_cred_id"],
)
def test_plan_labels_omits_neon_when_login_not_known_or_unmatched_even_with_single_account(
    tmp_path: Path,
    case: str,
) -> None:
    """Zero single-account `neon_accounts[0]` fallback when login is not known or unmatched."""
    cred_id = None if case == "no_cred_id" else "only@example.invalid"
    reg = _write_registry(
        tmp_path / "subscriptions.json",
        [
            {"provider": "neon", "label": "only-neon", "enabled": True, "credentials": [{"kind": "local", "id": cred_id}]},
        ],
    )
    login_file = tmp_path / "neon-login.json"
    if case == "missing_file":
        pass
    elif case == "invalid_json":
        login_file.write_text("{not valid json", encoding="utf-8")
    elif case == "not_object":
        _write_neon_login(login_file, ["not", "an", "object"])
    elif case == "missing_email":
        _write_neon_login(login_file, {"id_token_email": ""})
    elif case == "unmatched_email":
        _write_neon_login(login_file, {"id_token_email": "someone-else@example.invalid"})
    elif case == "no_cred_id":
        _write_neon_login(login_file, {"id_token_email": "only@example.invalid"})

    labels = run_acc.plan_labels(str(reg), login_path=login_file)
    assert "neon" not in labels
    assert labels == {}


def test_oc_running_accounts_has_no_selected_at_or_w5_b8_banned_symbols() -> None:
    """`oc_running_accounts.py` carries zero `selected_at` references and zero W5-B.8 banned symbols."""
    src_path = SCRIPTS / "oc_running_accounts.py"
    src = src_path.read_text(encoding="utf-8")
    assert "selected_at" not in src
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            assert "selected_at" not in node.value
        elif isinstance(node, ast.Name):
            assert node.id != "selected_at"
        elif isinstance(node, ast.Attribute):
            assert node.attr != "selected_at"

    banned = {
        "oc_get",
        "oc_list",
        "oc_sessions",
        "oc_status",
        "claude_inventory",
        "db_sessions",
        "agy_inventory",
        "oc_running_shells",
        "host_record",
        "usage_facts",
        "sqlite3",
        "usage_db_store",
        "room_inventory",
    }
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            names.add(node.module or "")
            names.update(alias.name for alias in node.names)
    assert not (names & banned)


def test_plan_labels_resolves_single_account_plans_and_raises_loudly_on_malformed_registry(
    tmp_path: Path,
) -> None:
    """`plan_labels` keeps single_account/single_or_cred enabled entries and raises `RegistryError` loudly."""
    reg = _write_registry(
        tmp_path / "subscriptions.json",
        [
            {
                "provider": "zai",
                "label": "main",
                "enabled": True,
                "credentials": [{"kind": "opencode", "integration": "zai-coding-plan", "id": "cred_zai"}],
            },
            {
                "provider": "opencode-go",
                "label": "go-team",
                "enabled": True,
                "credentials": [{"kind": "opencode", "integration": "opencode-go", "id": "cred_go"}],
            },
            {
                "provider": "kimi",
                "label": "disabled-kimi",
                "enabled": False,
                "credentials": [{"kind": "opencode", "integration": "kimi-code-plan-global", "id": "cred_kimi"}],
            },
        ],
    )
    missing_login = tmp_path / "no-neon-login.json"
    assert run_acc.plan_labels(str(reg), login_path=missing_login) == {
        "zai": "main",
        "opencode-go": "go-team",
    }

    bad_reg = tmp_path / "bad-subscriptions.json"
    bad_reg.write_text("{broken json", encoding="utf-8")
    with pytest.raises(subs.RegistryError):
        run_acc.plan_labels(str(bad_reg), login_path=missing_login)


def test_session_pool_context_and_running_json_keep_claude_and_neon_logins_strictly_from_room(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`session_pool`, `resolve_pool_context`, and `build_running_json` never substitute `plan_labels['neon']`."""
    email = "active@example.invalid"
    reg = _write_registry(
        tmp_path / "subscriptions.json",
        [
            {"provider": "neon", "label": "active-ultra", "enabled": True, "credentials": [{"kind": "local", "id": email}]},
            {
                "provider": "zai",
                "label": "main",
                "enabled": True,
                "credentials": [{"kind": "opencode", "integration": "zai-coding-plan", "id": "cred_zai"}],
            },
        ],
    )
    login_file = _write_neon_login(tmp_path / "neon-login.json", {"id_token_email": email})
    monkeypatch.setattr(run_acc, "chatgpt_active_label", lambda get=None: ("personal", None))

    ctx = run_acc.resolve_pool_context(subscriptions_path=str(reg), login_path=login_file)
    assert ctx["labels_error"] is None
    assert ctx["plan_labels"] == {"zai": "main", "neon": "active-ultra"}

    rows = [
        {"id": "agy-unrecorded", "engine": "antigravity", "role": "worker", "shows": "running", "login": None},
        {"id": "agy-recorded", "engine": "antigravity", "role": "worker", "shows": "running", "login": "room-neon"},
        {"id": "cc-unrecorded", "engine": "claude", "role": "manager", "shows": "running", "login": None},
        {"id": "cc-recorded", "engine": "claude", "role": "conductor", "shows": "running", "login": "max-a", "program": "[ap:P1]"},
        {"id": "ses-zai", "engine": "opencode", "role": "helper", "shows": "running", "model": "zai-coding-plan/glm-5.3"},
    ]

    assert run_acc.session_pool(rows[0], plan_labels=ctx["plan_labels"]) == (None, False)
    assert run_acc.session_pool(rows[1], plan_labels=ctx["plan_labels"]) == ("neon:room-neon", False)
    assert run_acc.session_pool(rows[2], plan_labels=ctx["plan_labels"]) == (None, False)
    assert run_acc.session_pool(rows[3], plan_labels=ctx["plan_labels"]) == ("claude:max-a", False)
    assert run_acc.session_pool(rows[4], plan_labels=ctx["plan_labels"]) == ("zai:main", False)

    envelope = run_acc.build_running_json(rows, context=ctx, now_ms=1_797_300_000_000)
    by_sid = {r["sid"]: r for r in envelope["sessions"]}
    assert by_sid["agy-unrecorded"]["login"] == "not recorded"
    assert by_sid["agy-unrecorded"]["pool"] is None
    assert by_sid["agy-recorded"]["login"] == "room-neon"
    assert by_sid["agy-recorded"]["pool"] == "neon:room-neon"
    assert by_sid["cc-unrecorded"]["login"] == "not recorded"
    assert by_sid["cc-unrecorded"]["pool"] is None
    assert by_sid["cc-recorded"]["login"] == "max-a"
    assert by_sid["cc-recorded"]["pool"] == "claude:max-a"
    assert by_sid["ses-zai"]["pool"] == "zai:main"

    # Malformed registry surfaces visibly in resolve_pool_context labels_error (never silent).
    bad_reg = tmp_path / "corrupt.json"
    bad_reg.write_text("{corrupt", encoding="utf-8")
    bad_ctx = run_acc.resolve_pool_context(subscriptions_path=str(bad_reg), login_path=login_file)
    assert bad_ctx["plan_labels"] == {}
    assert bad_ctx["labels_error"] and "RegistryError" in bad_ctx["labels_error"]
