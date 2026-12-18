"""Tests for scripts/workflowy_endpoint.py (U9-P1 / U9-P8 single declared endpoint reader)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import workflowy_endpoint as we


def _write_config(tmp_path: Path, *, url: str | None = "http://10.0.0.5:9001/custom",
                  auth: str | None = None, token_text: str | None = "secret-tok-123") -> tuple[Path, Path]:
    tok_path = tmp_path / "broker_token"
    if token_text is not None:
        tok_path.write_text(token_text, encoding="utf-8")
    server: dict = {}
    if url is not None:
        server["url"] = url
    if auth is not None:
        server["headers"] = {"Authorization": auth}
    elif token_text is not None:
        server["headers"] = {"Authorization": f"Bearer {{file:{tok_path}}}"}
    cfg_path = tmp_path / "opencode.json"
    cfg_path.write_text(json.dumps({"mcp": {"servers": {"workflowy": server}}}), encoding="utf-8")
    return cfg_path, tok_path


def test_conftest_isolates_default_opencode_config():
    """conftest._no_live_workflowy_daemon redirects DEFAULT_OPENCODE_CONFIG away from live ~/.config/opencode."""
    assert we.DEFAULT_OPENCODE_CONFIG != Path.home() / ".config" / "opencode" / "opencode.json"
    with pytest.raises(we.WorkflowyEndpointError) as exc:
        we.endpoint()
    assert exc.value.code == "workflowy_endpoint_not_declared"


def test_endpoint_reads_declared_url_and_token_whole_ignoring_env(tmp_path, monkeypatch):
    cfg_path, tok_path = _write_config(tmp_path, url="http://10.20.30.40:9123/wf/mcp", token_text="  tok-abc \n")
    # Environment variables must never override or leak into workflowy_endpoint.
    monkeypatch.setenv("WORKFLOWY_MCP_URL", "http://198.51.100.1:9999/wrong")
    monkeypatch.setenv("WORKFLOWY_BROKER_TOKEN", "wrong-env-token")
    monkeypatch.setenv("WORKFLOWY_BROKER_TOKEN_FILE", str(tmp_path / "other"))
    assert we.mcp_url(cfg_path) == "http://10.20.30.40:9123/wf/mcp"
    assert we.token(cfg_path) == "tok-abc"
    assert we.endpoint(cfg_path) == ("http://10.20.30.40:9123/wf/mcp", "tok-abc")
    assert tok_path.exists()


@pytest.mark.parametrize("bad_url", [
    None,
    "",
    "10.0.0.5:9001/mcp",
    "ftp://10.0.0.5:9001/mcp",
    "http://10.0.0.5:9001",
    "http://10.0.0.5:badport/mcp",
    "http:///mcp",
])
def test_mcp_url_rejects_incomplete_or_invalid_url_with_named_code(tmp_path, bad_url):
    cfg_path, _ = _write_config(tmp_path, url=bad_url)
    with pytest.raises(we.WorkflowyEndpointError) as exc:
        we.mcp_url(cfg_path)
    assert exc.value.code == "workflowy_endpoint_not_declared"
    assert exc.value.path == str(cfg_path)


def test_missing_or_corrupt_config_fails_with_named_code(tmp_path):
    missing = tmp_path / "missing.json"
    with pytest.raises(we.WorkflowyEndpointError) as exc:
        we.endpoint(missing)
    assert exc.value.code == "workflowy_endpoint_not_declared"
    assert exc.value.path == str(missing)

    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{not-json", encoding="utf-8")
    with pytest.raises(we.WorkflowyEndpointError) as exc:
        we.endpoint(corrupt)
    assert exc.value.code == "workflowy_endpoint_not_declared"


def test_missing_or_empty_token_file_fails_with_token_unreadable(tmp_path):
    absent_tok = tmp_path / "absent_token"
    cfg_path, _ = _write_config(tmp_path, auth=f"Bearer {{file:{absent_tok}}}", token_text=None)
    with pytest.raises(we.WorkflowyEndpointError) as exc:
        we.token(cfg_path)
    assert exc.value.code == "workflowy_token_unreadable"
    assert exc.value.path == str(absent_tok)

    empty_tok = tmp_path / "empty_token"
    empty_tok.write_text("   \n", encoding="utf-8")
    cfg_path2, _ = _write_config(tmp_path, auth=f"Bearer {{file:{empty_tok}}}", token_text=None)
    with pytest.raises(we.WorkflowyEndpointError) as exc:
        we.token(cfg_path2)
    assert exc.value.code == "workflowy_token_unreadable"
    assert exc.value.path == str(empty_tok)


def test_missing_file_reference_in_authorization_fails_as_not_declared(tmp_path):
    cfg_path, _ = _write_config(tmp_path, auth="Bearer literal-inline-secret", token_text=None)
    with pytest.raises(we.WorkflowyEndpointError) as exc:
        we.token(cfg_path)
    assert exc.value.code == "workflowy_endpoint_not_declared"


def test_broker_url_reads_pointers_toml_whole_and_fails_closed(tmp_path):
    # Repo static config declares [nexus] broker_url.
    repo_url = we.broker_url()
    assert repo_url.startswith("http://") and "/_nexus/refresh-activity" in repo_url

    custom = tmp_path / "pointers.toml"
    custom.write_text('[nexus]\nbroker_url = "https://broker.example:9443/_nexus/refresh-activity"\n', encoding="utf-8")
    assert we.broker_url(custom) == "https://broker.example:9443/_nexus/refresh-activity"

    no_broker = tmp_path / "no_broker.toml"
    no_broker.write_text('[nexus]\nstate_dir = "/tmp/x"\n', encoding="utf-8")
    with pytest.raises(we.WorkflowyEndpointError) as exc:
        we.broker_url(no_broker)
    assert exc.value.code == "workflowy_broker_not_declared"
    assert exc.value.path == str(no_broker)

    missing = tmp_path / "missing.toml"
    with pytest.raises(we.WorkflowyEndpointError) as exc:
        we.broker_url(missing)
    assert exc.value.code == "workflowy_broker_not_declared"


def test_state_dir_reads_pointers_toml_whole_and_fails_closed(tmp_path, monkeypatch):
    # Repo static config declares [nexus] state_dir as an absolute non-globbed Path.
    repo_dir = we.state_dir()
    assert isinstance(repo_dir, Path)
    assert repo_dir.is_absolute() and "*" not in str(repo_dir)

    wf_dir = tmp_path / "wf-runtime"
    wf_dir.mkdir()
    custom = tmp_path / "pointers.toml"
    custom.write_text(f'[nexus]\nstate_dir = "{wf_dir}"\n', encoding="utf-8")
    # Environment variables must never override or leak into workflowy_endpoint.state_dir.
    monkeypatch.setenv("WORKFLOWY_MCP_TEST_RUNTIME_DIR", str(tmp_path / "wrong-env"))
    monkeypatch.setenv("WORKFLOWY_BROKER_TOKEN_FILE", str(tmp_path / "wrong-tok" / "broker_token"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "wrong-localappdata"))
    assert we.state_dir(custom) == wf_dir

    # Missing or corrupt pointers TOML fails closed as workflowy_pointers_unreadable.
    missing = tmp_path / "missing.toml"
    with pytest.raises(we.WorkflowyEndpointError) as exc:
        we.state_dir(missing)
    assert exc.value.code == "workflowy_pointers_unreadable"
    assert exc.value.path == str(missing)

    corrupt = tmp_path / "corrupt.toml"
    corrupt.write_text("not = [toml\n", encoding="utf-8")
    with pytest.raises(we.WorkflowyEndpointError) as exc:
        we.state_dir(corrupt)
    assert exc.value.code == "workflowy_pointers_unreadable"
    assert exc.value.path == str(corrupt)

    # Missing [nexus], missing/empty/non-string/globbed/relative state_dir fail as workflowy_state_dir_not_declared.
    for bad_toml in (
        "[standing_agents]\n",
        '[nexus]\nbroker_url = "http://127.0.0.1:8765/_nexus/refresh-activity"\n',
        '[nexus]\nstate_dir = ""\n',
        '[nexus]\nstate_dir = "   "\n',
        "[nexus]\nstate_dir = 42\n",
        '[nexus]\nstate_dir = "relative/workflowy-mcp"\n',
        '[nexus]\nstate_dir = "/mnt/c/Users/*/AppData/Local/workflowy-mcp"\n',
        '[nexus]\nstate_dir = "/mnt/c/Users/userx/AppData/Local/workflowy-[m]cp"\n',
    ):
        bad = tmp_path / "bad_pointers.toml"
        bad.write_text(bad_toml, encoding="utf-8")
        with pytest.raises(we.WorkflowyEndpointError) as exc:
            we.state_dir(bad)
        assert exc.value.code == "workflowy_state_dir_not_declared"
        assert exc.value.path == str(bad)
