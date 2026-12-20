"""Memory seats and settings: explicit launch through the injected U2-P5 dispatcher, and explicit config paths.

``start_seat`` is given its backend resolver, policy check and dispatcher, so no seat is started and no live
store, catalog or environment variable is consulted. ``config.load`` reads the committed defaults and one
explicit user overlay: its path is an argument, never an environment variable.
"""
import json
from pathlib import Path

import pytest

import oc_backend
from memory import config, seats


class Dispatcher:
    def __init__(self, receipt=None):
        self.receipt = {"session": "ses_desk", "message_id": "msg_1"} if receipt is None else receipt
        self.calls = []

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        return dict(self.receipt)


def agent_file(root, kind, text):
    folder = root / "agents" / "memory"
    folder.mkdir(parents=True)
    (folder / f"{kind}.md").write_text(text, encoding="utf-8")


def launch(kind="desk", *, root, run_dir=None, model="xai/grok-4.7#xhigh", **kwargs):
    policies, backends = [], []

    def check_policy(**values):
        policies.append(values)

    def resolve_backend(ref):
        backends.append(ref)
        return "opencode"

    dispatch = kwargs.pop("dispatch", None) or Dispatcher()
    receipt = seats.start_seat(kind, run_dir or root / "run", kwargs.pop("first_message", "Use the assignment."),
                               model=model, repo_root=root, dispatch=dispatch, check_policy=check_policy,
                               resolve_backend=resolve_backend, **kwargs)
    return receipt, dispatch, policies, backends


def test_a_memory_seat_launches_through_the_dispatcher_with_its_doctrine_and_declared_row(tmp_path):
    agent_file(tmp_path, "desk", "The Desk doctrine, unchanged.")
    receipt, dispatch, policies, backends = launch(root=tmp_path, run_dir=tmp_path / "run",
                                                    first_message=lambda sid: f"Work as {sid}.")
    assert receipt == {"execution_id": "ses_desk", "session": "ses_desk", "message_id": "msg_1",
                       "key": dispatch.calls[0]["m1_key"], "deduped": False, "engine": "opencode"}
    assert backends == ["xai/grok-4.7#xhigh"]
    call, = dispatch.calls
    assert call["body"]("ses_pinned") == "You are the desk (session ses_pinned).\n\nWork as ses_pinned."
    assert "The Desk doctrine, unchanged." in call["system_prompt"]
    assert "This is a memory seat, not an ordinary quick worker." in call["system_prompt"]
    assert call["engine"] == "opencode" and call["role"] == "worker"
    assert call["program"] is None and call["socket"] is None and call["parent"] is None
    assert call["row"] == "MGR_TOOL.desk" and call["target"] == 0.65 and call["close_on_done"] == 1
    assert call["cwd"] == str(tmp_path / "run") and call["title"] == "Memory desk"
    assert call["model"] == "xai/grok-4.7#xhigh" and call["variant"] is None and call["agent"] is None
    assert call["no_wait"] is True and call["attested_job_start"] is False
    assert call["m1_key"].startswith("memory:desk:")
    assert policies == [{"backend": "opencode", "row": "MGR_TOOL.desk", "launcher": "memory.desk"}]


@pytest.mark.parametrize(("kind", "row"), [
    ("claim-writer", "MGR_TOOL"), ("desk", "MGR_TOOL.desk"), ("proxy", "MGR_TOOL.desk"), ("engine-daily", "MGR_TOOL"),
    ("desk_report", "MGR_TOOL.desk_report"), ("finder", "MGR_TOOL.finder"),
])
def test_every_memory_kind_declares_its_row_and_launcher(tmp_path, kind, row):
    agent_file(tmp_path, kind, f"The {kind} doctrine.")
    _, dispatch, policies, _ = launch(kind, root=tmp_path)
    call, = dispatch.calls
    assert (call["row"], call["title"]) == (row, f"Memory {kind}")
    assert f"The {kind} doctrine." in call["system_prompt"]
    assert policies == [{"backend": "opencode", "row": row, "launcher": f"memory.{kind}"}]


def test_an_unknown_kind_needs_an_explicit_row_and_a_target_is_required(tmp_path):
    with pytest.raises(oc_backend.SeatError, match="requires agent or model"):
        seats.start_seat("desk", tmp_path, "Do nothing.", repo_root=tmp_path, dispatch=Dispatcher(),
                         check_policy=lambda **kw: None, resolve_backend=lambda ref: "opencode")
    with pytest.raises(oc_backend.SeatError, match="unknown memory seat kind"):
        launch("mystery", root=tmp_path)
    agent_file(tmp_path, "mystery", "The mystery doctrine.")
    _, dispatch, policies, _ = launch("mystery", root=tmp_path, row="MGR_TOOL")
    assert dispatch.calls[0]["row"] == "MGR_TOOL"
    assert policies[0]["launcher"] == "memory.mystery"


def test_a_policy_refusal_becomes_a_named_seat_error_before_any_dispatch(tmp_path):
    dispatch = Dispatcher()

    def refuse(**values):
        raise ValueError("Dan forbids Neon backgrounds")

    with pytest.raises(oc_backend.SeatError, match="Dan forbids Neon backgrounds"):
        seats.start_seat("desk", tmp_path, "Do nothing.", model="xai/grok-4.7", repo_root=tmp_path,
                         dispatch=dispatch, check_policy=refuse, resolve_backend=lambda ref: "opencode")
    assert dispatch.calls == []


@pytest.mark.parametrize("kind", ["claim-writer", "engine-daily"])
def test_neon_background_exclusion_precedes_dispatch(tmp_path, kind):
    dispatch = Dispatcher()
    with pytest.raises(oc_backend.SeatError, match="Neon"):
        seats.start_seat(kind, tmp_path, "Do nothing.", agent="quick-neon-xhigh", repo_root=tmp_path,
                         dispatch=dispatch, resolve_backend=lambda ref: "antigravity")
    assert dispatch.calls == []


@pytest.mark.parametrize(("kind", "row"), [
    ("desk", "MGR_TOOL.desk"),
    ("desk_report", "MGR_TOOL.desk_report"),
    ("proxy", "MGR_TOOL.desk"),
])
def test_neon_desk_admitted_through_real_background_seat_policy(tmp_path, kind, row):
    agent_file(tmp_path, kind, "The Desk doctrine.")
    dispatch = Dispatcher({"session": "agy-desk-1", "message_id": "msg_1", "engine": "antigravity"})
    receipt = seats.start_seat(
        kind,
        tmp_path / "run",
        "Rule on batch.",
        agent="quick-neon-xhigh",
        model="antigravity/gemini-4-neon",
        effort="xhigh",
        repo_root=tmp_path,
        dispatch=dispatch,
        resolve_backend=lambda ref: "antigravity",
    )
    assert receipt["session"] == "agy-desk-1"
    assert receipt["engine"] == "antigravity"
    call, = dispatch.calls
    assert call["engine"] == "antigravity"
    assert call["row"] == row
    assert call["agent"] == "quick-neon-xhigh"


def test_only_desk_seat_configured_on_neon_in_memory_json():
    committed = Path(__file__).resolve().parent.parent / "config" / "memory.json"
    raw = json.loads(committed.read_text(encoding="utf-8"))
    assert raw["seats"]["desk"] == {
        "agent": "quick-neon-xhigh",
        "model": "antigravity/gemini-4-neon",
        "effort": "xhigh",
        "context_target": 0.6,
    }
    assert raw["seats"]["proxy"] == {
        "agent": "quick-sol61-xhigh",
        "model": "openai/gpt-6.1-sol",
        "effort": "xhigh",
        "context_target": 0.6,
    }
    assert raw["seats"]["claim_writer"] == {
        "agent": "quick-sol61-xhigh",
        "model": "openai/gpt-6.1-sol",
        "effort": "xhigh",
        "context_target": 0.6,
    }
    assert raw["seats"]["company_helper_agent"] == "quick-sol61-medium"
    assert raw["desk_reports"]["writer"] == "quick-sol61-xhigh"
    # Joined Wave 42 seam: keep BOTH S5YJ21 seats.desk (above) AND HFYBEN DR-20261216-143 180/180 retention.
    assert raw["claims_run_retention_days"] == 180
    assert raw["note_record_retention_days"] == 180


@pytest.mark.parametrize("model", ["openai/gpt-6.1-sol", "openai/o4"])
@pytest.mark.parametrize("kind", ["desk", "proxy"])
def test_gpt_desk_and_proxy_launch_through_the_dispatcher(tmp_path, kind, model):
    agent_file(tmp_path, kind, f"The {kind} doctrine.")
    receipt, dispatch, policies, backends = launch(kind, root=tmp_path, model=model, effort="xhigh")
    assert receipt["execution_id"] == "ses_desk"
    assert backends == [model]
    call, = dispatch.calls
    assert call["engine"] == "opencode" and call["model"] == model and call["variant"] == "xhigh"
    assert policies == [{"backend": "opencode", "row": "MGR_TOOL.desk", "launcher": f"memory.{kind}"}]


def test_a_non_gpt_desk_model_is_allowed(tmp_path):
    agent_file(tmp_path, "desk", "The doctrine.")
    _, dispatch, _, _ = launch(root=tmp_path, model="xai/grok-4.7#xhigh")
    assert dispatch.calls[0]["model"] == "xai/grok-4.7#xhigh"


def test_an_explicit_system_prompt_replaces_the_doctrine_file_unchanged(tmp_path):
    _, dispatch, _, _ = launch(root=tmp_path, system_prompt="Given by the caller.")
    assert dispatch.calls[0]["system_prompt"] == "Given by the caller."


def test_a_dispatcher_answer_without_a_session_id_is_a_loud_error(tmp_path):
    agent_file(tmp_path, "desk", "The doctrine.")
    with pytest.raises(oc_backend.SeatError, match="returned no session id"):
        launch(root=tmp_path, dispatch=Dispatcher({}))
    receipt, _, _, _ = launch(root=tmp_path, dispatch=Dispatcher({"execution_id": "ses_only"}))
    assert receipt["execution_id"] == receipt["session"] == "ses_only"


def test_the_receipt_reports_the_dispatcher_key_dedup_and_engine(tmp_path):
    agent_file(tmp_path, "desk", "The doctrine.")
    receipt, dispatch, _, _ = launch(root=tmp_path,
                                     dispatch=Dispatcher({"session": "ses_d", "key": "m1-fixed",
                                                          "deduped": True, "engine": "opencode"}))
    assert receipt == {"execution_id": "ses_d", "session": "ses_d", "message_id": None, "key": "m1-fixed",
                       "deduped": True, "engine": "opencode"}


def test_a_supplied_message_key_is_used_and_default_keys_are_unique(tmp_path):
    agent_file(tmp_path, "desk", "The doctrine.")
    first, _, _, _ = launch(root=tmp_path)
    second, dispatch, _, _ = launch(root=tmp_path)
    assert first["key"] != second["key"] and first["key"].startswith("memory:desk:")
    fixed, dispatch, _, _ = launch(root=tmp_path, m1_key="m1-exact")
    assert fixed["key"] == "m1-exact" and dispatch.calls[0]["m1_key"] == "m1-exact"


def defaults_file(tmp_path, data):
    path = tmp_path / "defaults.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


BASE = {"nexus_data": "/tmp/nexus", "seats": {"desk": {"agent": "quick-desk", "model": "anthropic/claude-opus-5-5",
                                                       "effort": "xhigh"},
                                              "proxy": {"agent": "quick-proxy"}}}


def test_config_reads_the_committed_defaults_and_one_explicit_user_overlay(tmp_path):
    defaults = defaults_file(tmp_path, BASE)
    user = tmp_path / "user.json"
    user.write_text(json.dumps({"seats": {"desk": {"effort": "high"}}}), encoding="utf-8")
    got = config.load(defaults, user_path=user)
    assert got["seats"]["desk"] == {"agent": "quick-desk", "model": "anthropic/claude-opus-5-5",
                                    "effort": "high"}
    assert got["seats"]["proxy"] == {"agent": "quick-proxy"}
    assert got.nexus_data == "/tmp/nexus"


def test_a_user_model_choice_removes_the_default_agent_and_an_explicit_null_is_kept(tmp_path):
    defaults = defaults_file(tmp_path, BASE)
    user = tmp_path / "user.json"
    user.write_text(json.dumps({"seats": {"desk": {"model": "anthropic/claude-opus-5-5"}}}), encoding="utf-8")
    assert "agent" not in config.load(defaults, user_path=user)["seats"]["desk"]
    user.write_text(json.dumps({"seats": {"desk": {"agent": None}}}), encoding="utf-8")
    got = config.load(defaults, user_path=user)
    assert got["seats"]["desk"]["agent"] is None and got["seats"]["desk"]["effort"] == "xhigh"


def test_no_user_file_means_the_committed_defaults_only(tmp_path, monkeypatch):
    defaults = defaults_file(tmp_path, BASE)
    monkeypatch.setenv("OC_MEMORY_CONFIG", str(tmp_path / "isolated.json"))
    isolated = tmp_path / "isolated.json"
    isolated.write_text(json.dumps({"nexus_data": "/tmp/isolated"}), encoding="utf-8")
    got = config.load(defaults, user_path=tmp_path / "no-user.json")
    assert got.nexus_data == "/tmp/nexus" and got["seats"] == BASE["seats"]   # no environment override


def test_config_overlays_nested_tables_and_expands_path_settings(tmp_path):
    defaults = defaults_file(tmp_path, {"seats": {"desk": {"a": 1}, "proxy": {"b": 2}},
                                        "index_path": "~/idx.sqlite3", "cache_dir": "relative/cache",
                                        "state_dir": str(tmp_path / "state"), "nexus_data": str(tmp_path / "n")})
    user = tmp_path / "user.json"
    user.write_text(json.dumps({"seats": {"desk": {"c": 3}}}), encoding="utf-8")
    got = config.load(defaults, user_path=user)
    assert got["seats"] == {"desk": {"a": 1, "c": 3}, "proxy": {"b": 2}}
    assert got["index_path"] == str(Path("~/idx.sqlite3").expanduser())
    assert got["cache_dir"] == "relative/cache" and got["state_dir"] == str(tmp_path / "state")
