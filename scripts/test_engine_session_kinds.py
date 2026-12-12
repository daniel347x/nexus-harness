"""W1-B Phase A1 registry, birth stamps and launcher compatibility, entirely offline."""
from __future__ import annotations

import argparse
import ast
import importlib
import inspect
import os
from pathlib import Path
import subprocess
import sys
from types import MappingProxyType, SimpleNamespace

import pytest

from test_oc_seat_stamp import runtime, start_path
from test_oc_seat_agy import host as native_host


ROOT = Path(__file__).resolve().parents[1]


def registry():
    return importlib.import_module("session_kinds")


def catalog(tmp_path, text=None):
    path = tmp_path / "session_kinds.toml"
    path.write_text(text if text is not None else registry().DEFAULT_PATH.read_text(encoding="utf-8"),
                    encoding="utf-8")
    return path


def test_catalog_contains_exact_initial_kinds_and_referenced_rows():
    sk = registry()
    import oc_stamp
    from session_card import LIFETIME_CLASSES
    rows = sk.list_kinds()
    assert [row.name for row in rows] == [
        "conductor", "conductor_fork", "manager", "manager_fork", "standing", "seat", "helper", "seat_fork",
        "warm", "desk", "proxy", "claim-writer", "engine-daily", "boom", "finder", "desk_report", "probe"]
    assert all(row.lifetime_class in LIFETIME_CLASSES and row.accounting_owner.strip() for row in rows)
    assert all(row.default_row is None or row.default_row in oc_stamp.ROWS for row in rows)
    assert sk.get_kind("standing").default_row is None
    assert sk.get_kind("seat").default_row is None
    assert sk.get_kind("conductor_fork").is_conductor and sk.get_kind("conductor_fork").is_fork
    assert sk.get_kind("manager_fork").lifetime_class == "job"


@pytest.mark.parametrize("extra", [
    'unknown = "value"', 'lifetime_class = "bogus"', 'default_row = "NOT.a_row"',
    'accounting_owner = ""', 'accounting_owner = "   "', 'description = ""', 'is_work = "yes"',
])
def test_catalog_rejects_invalid_schema(tmp_path, extra):
    sk = registry()
    values = {'lifetime_class': '"job"', 'accounting_owner': '"test"', 'description': '"A test kind."'}
    key, value = extra.split(" = ", 1)
    values[key] = value
    path = catalog(tmp_path, "list_version = 1\n[kinds.test]\n" +
                   "\n".join(f"{key} = {value}" for key, value in values.items()) + "\n")
    with pytest.raises(sk.InvalidSessionKindsConfig):
        sk.list_kinds(path=path)


@pytest.mark.parametrize("text", ['list_version = 2\n[kinds.test]\n', 'list_version = 1\nkinds = []\n',
                                  'list_version = 1\n[kinds.test\n', 'list_version = 1\n[kinds]\n'])
def test_catalog_rejects_malformed_document(tmp_path, text):
    sk = registry()
    with pytest.raises(sk.InvalidSessionKindsConfig):
        sk.list_kinds(path=catalog(tmp_path, text))


@pytest.mark.parametrize("order", [("oc_stamp", "session_kinds"), ("session_kinds", "oc_stamp"),
                                  ("engine.meta.vocab", "session_kinds")])
def test_import_orders_do_not_cycle(order):
    registry()
    code = ("import importlib, sys; sys.path.insert(0, sys.argv[1]); "
            f"[importlib.import_module(name) for name in {order!r}]; "
            "import session_kinds; assert session_kinds.get_kind('manager').lifetime_class == 'manager'")
    answer = subprocess.run([sys.executable, "-c", code, str(ROOT / "scripts")],
                            capture_output=True, text=True, timeout=30)
    assert answer.returncode == 0, answer.stderr


def test_oc_stamp_import_is_deferred_until_catalog_validation():
    sk = registry()
    tree = ast.parse(inspect.getsource(sk))
    imports = [node for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom))]
    assert not any((isinstance(node, ast.ImportFrom) and node.module == "oc_stamp") or
                   (isinstance(node, ast.Import) and any(alias.name == "oc_stamp" for alias in node.names))
                   for node in imports)
    assert any(isinstance(node, ast.ImportFrom) and node.module == "oc_stamp"
               for node in ast.walk(next(node for node in tree.body
                                        if isinstance(node, ast.FunctionDef) and node.name == "_parse_and_validate")))


def test_live_reload_sees_one_new_row_without_restart(tmp_path):
    sk = registry()
    path = catalog(tmp_path)
    before = sk.list_kinds(path=path)
    with path.open("a", encoding="utf-8") as stream:
        stream.write('\n[kinds.witness_trial]\nlifetime_class = "job"\naccounting_owner = "witness"\n'
                     'default_row = "MGR_TOOL"\ndescription = "A temporary witness kind."\n')
    assert sk.get_kind("witness_trial", path=path).accounting_owner == "witness"
    assert len(sk.list_kinds(path=path)) == len(before) + 1
    assert all(row.lifetime_class == "job" for row in sk.list_kinds(lifetime_class="job", path=path))
    with pytest.raises(ValueError):
        sk.list_kinds(lifetime_class="bogus", path=path)
    with pytest.raises(sk.UnknownSessionKind, match="unknown session kind"):
        sk.get_kind("missing", path=path)


def test_reload_cache_keys_resolved_path_nanosecond_mtime_and_size(tmp_path):
    sk = registry()
    text = ('list_version = 1\n[kinds.test]\nlifetime_class = "job"\naccounting_owner = "one"\n'
            'description = "A test kind."\n')
    first = catalog(tmp_path, text)
    second = tmp_path / "second.toml"
    second.write_text(text.replace('"one"', '"two"'), encoding="utf-8")
    stamp = first.stat()
    os.utime(second, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert first.stat().st_size == second.stat().st_size
    assert sk.get_kind("test", path=first).accounting_owner == "one"
    assert sk.get_kind("test", path=second).accounting_owner == "two"
    second.write_text(text.replace('"one"', '"six"'), encoding="utf-8")
    os.utime(second, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 1_000_000))
    assert sk.get_kind("test", path=second).accounting_owner == "six"
    assert sk.get_kind("test", path=first.parent / "." / first.name).accounting_owner == "one"


@pytest.mark.parametrize("kind,kw,owner", [
    ("helper", {"program": "ap:abc123", "parent_owner": "desk"}, "[ap:ABC123]"),
    ("standing", {"program": "ABC123", "standing_role": "inbox"}, "[ap:ABC123]"),
    ("standing", {"standing_role": " inbox "}, "standing:inbox"),
    ("helper", {"parent_owner": " memory "}, "memory"),
    ("seat_fork", {"parent_owner": " desk "}, "desk"),
    ("seat", {"parent_owner": "desk"}, "manager"),
    ("manager_fork", {"parent_owner": "desk"}, "manager"),
    ("helper", {"program": " ", "parent_owner": " "}, "manager"),
    ("probe", {}, "probe"),
])
def test_accounting_owner_precedence(kind, kw, owner):
    assert registry().accounting_owner(kind, **kw) == owner


def test_unknown_legacy_traits_are_false():
    sk = registry()
    for kind in (None, "fork", "external"):
        assert not any(sk.has_trait(kind, trait) for trait in sk.TRAITS)
    assert sk.has_trait("seat_fork", "is_seat")
    with pytest.raises(ValueError):
        sk.has_trait("seat", "not_a_trait")


def test_vocab_uses_one_class_enum_and_reexports_catalog():
    sk = registry()
    from engine.meta import vocab
    import session_card
    assert vocab.LIFETIME_CLASSES is session_card.LIFETIME_CLASSES
    assert vocab.get_kind is sk.get_kind and vocab.list_kinds is sk.list_kinds
    assert vocab.accounting_owner is sk.accounting_owner and vocab.SessionKind is sk.SessionKind
    tree = ast.parse(inspect.getsource(vocab))
    assigned = {target.id for node in tree.body if isinstance(node, ast.Assign)
                for target in node.targets if isinstance(target, ast.Name)}
    assert not {"LIFETIME_CLASSES", "CONDUCTOR_LAUNCHERS"} & assigned
    assert not hasattr(vocab, "CONDUCTOR_LAUNCHERS")
    assert vocab.SPELLINGS["accounting_owner"] == ("accounting_owner", "accounting_owner", None)


@pytest.mark.parametrize("backend", ["opencode", "claude", "antigravity"])
def test_vocab_stamps_class_owner_and_rejects_class_drift(backend):
    from engine.meta import vocab
    start = vocab.Start("helper")
    output = getattr(vocab, backend)(start)
    labels = output if backend == "opencode" else output[0]
    assert labels["lifetime_class"] == "job" and labels["accounting_owner"]
    assert labels["kind"] == "helper"
    from fixtures.w1_fixtures import make_launch_owner
    own = make_launch_owner(kind="helper", lifetime_class="job", accounting_owner="desk")
    explicit = getattr(vocab, backend)(vocab.Start(own["kind"], accounting_owner=own["accounting_owner"]))
    explicit = explicit if backend == "opencode" else explicit[0]
    assert explicit["accounting_owner"] == "desk"
    with pytest.raises(ValueError, match="requires lifetime_class"):
        getattr(vocab, backend)(vocab.Start("helper", lifetime_class="conductor"))
    inherited = getattr(vocab, backend)(vocab.Start("seat_fork"), parent_owner="desk")
    inherited = inherited if backend == "opencode" else inherited[0]
    assert inherited["accounting_owner"] == "desk" and "parent_owner" not in inherited


def test_legacy_readers_stay_frozen_and_accept_explicit_new_birth_class():
    import session_card
    from engine.meta import items, vocab
    for kind, cls in (("fork", "job"), ("warm", "base"), ("conductor", "conductor"), ("desk", "job")):
        assert session_card.lifetime_class({"kind": kind}) == cls
    assert session_card.lifetime_class({"kind": "conductor_fork"}) == "unknown"
    labels, _ = vocab.claude(vocab.Start("conductor_fork", program="[ap:PROG01]"))
    assert session_card.lifetime_class(labels) == "conductor"
    assert registry().get_kind("conductor_fork").lifetime_class == "conductor"
    assert "Frozen legacy" in inspect.getsource(session_card.lifetime_class)
    assert "Frozen pre-cutover" in inspect.getsource(items.detail_of)
    assert items.detail_of(None, {"facts": {"labels": labels}})["class"] == "conductor"
    from fixtures.w1_fixtures import make_card1, make_meta_store
    card = make_card1("cc-00000000-0000-0000-0000-000000000001", lifetime_class="conductor", labels=labels)
    store = make_meta_store(sessions=[card])
    try:
        from engine.meta import Meta
        assert Meta(store).session(card["id"], index_only=True).lifetime_class == "conductor"
    finally:
        store.close()


def test_manager_fork_kinds_cover_all_three_launchers():
    import oc_seat
    import oc_manager_fork
    from engine.meta import vocab
    for function in (oc_seat.start_manager_fork, oc_seat._start_manager_fork_agy, oc_manager_fork.start):
        source = inspect.getsource(function)
        assert 'vocab.Start("manager_fork"' in source
        assert 'vocab.Start("fork"' not in source
    for backend in ("opencode", "claude", "antigravity"):
        output = getattr(vocab, backend)(vocab.Start("manager_fork", fork_source="manager", forklift=True))
        output = output if backend == "opencode" else output[0]
        assert output["lifetime_class"] == "job"
        assert output["accounting_owner"] == "manager" and output["fork_source"] == "manager"
        assert output["forklift"] is True


def test_manager_launch_labels_share_registered_birth_attribution():
    import claude_manager_headless
    labels = claude_manager_headless.launch_labels({"drifted": []}, "364")
    assert labels["kind"] == "manager" and labels["lifetime_class"] == "manager"
    assert labels["accounting_owner"] == "manager" and labels["manager_session"] == "364"


def test_memory_seat_keeps_extra_labels_without_overwriting_registry_birth(tmp_path):
    from memory.seats import start_seat
    doctrine = tmp_path / "agents" / "memory"
    doctrine.mkdir(parents=True)
    (doctrine / "desk.md").write_text("Offline Desk doctrine.", encoding="utf-8")
    seen = {}

    def start(**kwargs):
        seen.update(kwargs)
        return {"execution_id": kwargs["execution_id"]}

    receipt = start_seat(
        "desk", tmp_path, "Do the offline fixture.", model="anthropic/claude-haiku-5-5", effort="high",
        context_target=0.5, repo_root=tmp_path, start=start, new_execution_id=lambda: "cc-offline",
        launch_choice=lambda **kw: {"model": "claude-haiku-5-5", "effort": "high"},
        extra_labels={"run": "offline", "lifetime_class": "manager", "accounting_owner": "wrong"})
    labels = seen["labels"]
    assert receipt["execution_id"] == "cc-offline"
    assert (labels["kind"], labels["lifetime_class"], labels["accounting_owner"]) == ("desk", "job", "desk")
    assert labels["memory_role"] == "desk" and labels["run"] == "offline" and labels["row"] == "MGR_TOOL"


def test_direct_utility_and_probe_launches_use_registered_vocab():
    expected = {
        "scripts/oc_cache_check.py": 'vocab.opencode(vocab.Start("probe"))',
        "scripts/oc_usage_grok.py": 'vocab.opencode(vocab.Start("probe"))',
        "scripts/oc_warm_handoff_check.py": 'vocab.opencode(vocab.Start("probe"))',
        "scripts/lifecycle_probes/neon_probe.py": 'vocab.antigravity(vocab.Start("probe"',
        "scripts/lifecycle_probes/neon_read_load.py": 'vocab.antigravity(vocab.Start("probe"),',
    }
    for relative, spelling in expected.items():
        assert spelling in (ROOT / relative).read_text(encoding="utf-8"), relative
    cache_check = (ROOT / "scripts/oc_cache_check.py").read_text(encoding="utf-8")
    assert "c.oc_fork(" not in cache_check and "fid = fork_session(" in cache_check
    assert 'vocab.claude(vocab.Start("probe"),' in (
        ROOT / "scripts/lifecycle_probes/neon_read_load.py").read_text(encoding="utf-8")


def test_return_fork_labels_have_conductor_class_without_becoming_holder():
    import conductor_fork_return
    from engine.meta import rules
    labels = conductor_fork_return.return_labels(
        program="[ap:PROG01]", core="PROG01", n=4, base_id="cc-base",
        record={"action": "action", "attempt": 1, "candidate": "candidate", "returns": ["episode"]},
        choice={"effort": "high", "model_ref": "anthropic/claude-opus-5-5"})
    assert labels["kind"] == "conductor_fork" and labels["lifetime_class"] == "conductor"
    assert labels["accounting_owner"] == "[ap:PROG01]" and labels["fork_point"] == "return"
    assert "fork_call" not in labels and "fork_entry" not in labels
    assert not rules.is_conductor_session({"role": "conductor", "labels": labels})


@pytest.mark.parametrize("backend,path", [("opencode", "quick"), ("claude", "quick-claude")])
def test_standing_stamps_match_on_quick_launchers(runtime, backend, path):
    _, labels = start_path(runtime, path, standing_role="inbox", row="INBOX")
    assert (labels["kind"], labels["lifetime_class"], labels["standing_role"]) == ("standing", "standing", "inbox")
    assert labels["accounting_owner"] == "[ap:PROG]"


def test_native_standing_stamp_uses_same_registry_when_policy_is_stubbed(native_host, monkeypatch):
    import background_seat_policy
    import oc_seat
    monkeypatch.setattr(background_seat_policy, "check_launch", lambda **kw: None)
    seen = {}

    class LaunchObserved(Exception):
        pass

    def observe(host, operation, **kwargs):
        assert operation == "launch"
        seen.update(kwargs)
        raise LaunchObserved

    monkeypatch.setattr(oc_seat.oc_agy, "call", observe)
    monkeypatch.setattr(oc_seat, "guard_socket", lambda *args, **kwargs: None)
    with pytest.raises(LaunchObserved):
        oc_seat.start_quick(agent="quick-neon-xhigh", socket="[ap:SOCKET]", program=None,
                            standing_role="inbox", row="MGR_TOOL.inbox")
    labels = seen["labels"]
    assert (labels["kind"], labels["lifetime_class"], labels["accounting_owner"]) == (
        "standing", "standing", "standing:inbox")


@pytest.mark.parametrize("path", ["quick", "quick-claude"])
def test_explicit_synthetic_kind_wins_over_parent_helper_and_stamps_row(runtime, tmp_path, monkeypatch, path):
    sk = registry()
    import oc_seat
    path_config = catalog(tmp_path)
    with path_config.open("a", encoding="utf-8") as stream:
        stream.write('\n[kinds.witness_trial]\nlifetime_class = "job"\naccounting_owner = "witness"\n'
                     'default_row = "MGR_TOOL"\ndescription = "A temporary witness kind."\n')
    monkeypatch.setattr(sk, "DEFAULT_PATH", path_config)
    runtime["parent"] = {"kind": "seat", "accounting_owner": "desk"}
    _, labels = start_path(runtime, path, program=None, parent_seat="ses_lead", kind="witness_trial")
    assert labels["kind"] == "witness_trial" and labels["accounting_owner"] == "witness"
    assert labels["lifetime_class"] == "job" and labels["row"] == "MGR_TOOL"
    assert labels["parent_seat"] == "ses_lead"


def test_native_synthetic_kind_uses_one_new_row(native_host, tmp_path, monkeypatch):
    sk = registry()
    import oc_seat
    path = catalog(tmp_path)
    with path.open("a", encoding="utf-8") as stream:
        stream.write('\n[kinds.witness_trial]\nlifetime_class = "job"\naccounting_owner = "witness"\n'
                     'default_row = "IMPL.primary"\ndescription = "A temporary witness kind."\n')
    monkeypatch.setattr(sk, "DEFAULT_PATH", path)
    # Preserve production background policy; the new catalog row references an existing non-background row.
    sid = oc_seat.start_quick(agent="quick-neon-xhigh", socket="[ap:SOCKET]", program=None,
                              kind="witness_trial")
    labels = native_host.rows[sid]["labels"]
    assert (labels["kind"], labels["lifetime_class"], labels["accounting_owner"]) == (
        "witness_trial", "job", "witness")
    assert labels["row"] == "IMPL.primary"


@pytest.mark.parametrize("path", ["quick", "quick-claude"])
def test_helper_inherits_parent_birth_owner_without_program(runtime, path):
    registry()
    runtime["parent"] = {"kind": "seat", "accounting_owner": "desk"}
    _, labels = start_path(runtime, path, program=None, parent_seat="ses_lead")
    assert labels["kind"] == "helper" and labels["accounting_owner"] == "desk"


def test_quick_and_base_forks_stamp_seat_fork(runtime):
    _, labels = start_path(runtime, "quick-fork", program=None)
    assert labels["kind"] == "seat_fork" and labels["lifetime_class"] == "job"
    runtime["stamps"].clear()
    _, labels = start_path(runtime, "fork")
    assert labels["kind"] == "seat_fork" and labels["accounting_owner"] == "[ap:PROG]"


@pytest.mark.parametrize("argv,message", [
    (["--kind", "missing"], "registered:"),
    (["--kind", "seat", "--fork-self"], "--kind cannot be combined with --fork-self"),
    (["--kind", "seat", "--standing-role", "inbox"], "--standing-role requires --kind standing"),
])
def test_cli_kind_refusals_precede_allocation(argv, message):
    import oc_seat
    args = oc_seat.parser().parse_args(["quick", *argv])
    with pytest.raises(SystemExit, match=message):
        oc_seat.cmd_quick(args)


def test_h01_h03_share_registry_traits_and_preserve_legacy_exclusions():
    import oc_doorbell
    import oc_socket_wait
    import oc_launch
    import oc_steer
    import oc_common
    from engine.meta import rules
    assert oc_doorbell.is_manager_agent is rules.is_manager_agent
    assert oc_socket_wait.is_manager_agent is rules.is_manager_agent
    assert rules.is_manager_agent("manager") and rules.is_manager_agent(None, "manager")
    for kind in ("seat", "helper", "seat_fork"):
        session = {"agent": "conductor", "metadata": {"kind": kind}}
        assert oc_steer.is_worker_session(session)
        assert oc_common.context_role(session) == "worker"
        assert not oc_launch.conductor_like(kind)
        assert rules.program_work({"facts": {"metadata": {"kind": kind, "program": "[ap:PROG01]"}}},
                                  "[ap:PROG01]")
    assert not rules.is_conductor_session({"backend": "antigravity", "labels": {"kind": "conductor_fork"},
                                           "role": "conductor"})
    assert not rules.is_conductor_session({"id": "ses_fork", "metadata": {"kind": "conductor_fork"}},
                                          numbers={"ses_fork": 1})
    assert rules.is_conductor_session({"backend": "antigravity", "role": "worker",
                                      "labels": {"standing_role": "conductor", "kind": "seat"}})
    assert rules.program_work({"facts": {"metadata": {"kind": "conductor_fork", "program": "[ap:PROG01]"}}},
                              "[ap:PROG01]")
    assert not rules.program_work({"facts": {"metadata": {"kind": "manager_fork", "program": "[ap:PROG01]",
                                                        "fork_source": "manager"}}}, "[ap:PROG01]")
    assert oc_steer.is_worker_session({"metadata": {"kind": "fork"}})
    assert not oc_steer.is_worker_session({"metadata": {"kind": "fork", "fork_source": "conductor"}})


def test_manager_fork_call_receipt_remains_discoverable():
    import oc_doorbells
    session = {"id": "ses_fork", "metadata": {"kind": "manager_fork", "forked_from": "ses_manager",
                                             "fork_call": "call_fixture"}}
    assert oc_doorbells.fork_for_call(
        {}, "ses_manager", [session], {"id": "call_fixture", "time": {"started": 1}}) == session


def test_running_role_does_not_promote_a_conductor_fork_to_holder():
    import oc_running
    inventory = SimpleNamespace(owners=SimpleNamespace(bindings={}))
    session = {"id": "ses_fork", "agent": "conductor", "metadata": {"kind": "conductor_fork"}}
    assert oc_running.session_role(inventory, "ses_fork", session) == "conductor_fork"


def test_kimi_concurrency_does_not_promote_a_conductor_fork_to_holder():
    import oc_kimi_seats
    session = {"id": "ses_fork", "agent": "conductor", "metadata": {"kind": "conductor_fork"}}
    assert not oc_kimi_seats.conductor(session)


@pytest.mark.parametrize("kind", ["manager_fork", "conductor_fork", "seat_fork"])
def test_doorbell_window_keeps_registered_and_legacy_busy_forks(monkeypatch, kind):
    import oc_doorbells
    import oc_claude_view
    asked = []
    monkeypatch.setattr(oc_doorbells.oc_backend, "seat_busy", lambda r: r["busy"])
    monkeypatch.setattr(oc_claude_view, "asked_rows",
                        lambda call, by, values: asked.append((by, values)) or [])
    for fork_kind in (kind, "fork"):
        records = [
            {"execution_id": "cc-busy", "labels": {"kind": fork_kind},
             "busy": True, "first_launched_at": 100},
            {"execution_id": "cc-idle", "labels": {"kind": fork_kind},
             "busy": False, "first_launched_at": 1},
        ]
        assert oc_doorbells.window_records(None, records, now=10000) == records
        assert asked[-1] == ("window", [9960])


def test_doorbell_started_manager_forks_keep_rearm_and_label_scope():
    import oc_doorbells
    forks = [
        {"id": f"ses_{kind}", "metadata": {"kind": kind, "forked_from": "ses_manager",
                                          "manager_session": "226"}}
        for kind in ("manager_fork", "fork")
    ]
    active = {s["id"] for s in forks}
    for managers, label_scope in ((["ses_manager"], False), ([], True)):
        found = oc_doorbells.started_sessions(
            forks, managers, {"226"}, active, set(), label_scope=label_scope)
        assert {item["session"]["id"] for item in found} == active
        assert all(item["kind"] == "fork" for item in found)
        assert {oc_doorbells.rearm(item) for item in found} == {
            f"oc.sh seat wait --fork {sid} --max 3000" for sid in active}


@pytest.mark.parametrize("kind", ["manager_fork", "conductor_fork", "seat_fork"])
def test_doorbell_programs_do_not_promote_registered_forks(kind):
    import oc_doorbells
    launcher = {"id": "ses_launcher", "metadata": {"kind": "fork", "forked_from": "ses_manager"}}
    holder = {"id": "ses_holder", "role": "conductor",
              "metadata": {"kind": "conductor", "program": "[ap:PROG01]",
                           "launched_by": "ses_launcher", "quick_program": True}}
    fork = {"id": "ses_child", "role": "conductor",
            "metadata": {"kind": kind, "program": "[ap:PROG01]", "launched_by": "ses_other"}}
    sessions = [launcher, holder, fork]
    assert oc_doorbells.launched_by(sessions) == {"ses_launcher"}
    found = oc_doorbells.started_sessions(
        sessions, ["ses_manager"], set(), {s["id"] for s in sessions}, set())
    assert {item["session"]["id"]: item["kind"] for item in found} == {
        "ses_launcher": "forklift", "ses_holder": "quick program"}
    # A fork alone must not establish the program whose successors the listing follows.
    fork["metadata"]["launched_by"] = "ses_launcher"
    assert oc_doorbells.started_sessions(
        [launcher, fork], ["ses_manager"], set(), {"ses_child"}, set()) == []


def test_doorbell_related_records_do_not_follow_a_conductor_fork(monkeypatch):
    import oc_doorbells
    asked = []

    def related(call, records, **selection):
        asked.append(selection)
        return records

    monkeypatch.setattr(oc_doorbells, "related_records", related)
    monkeypatch.setattr(oc_doorbells.oc_backend, "seat_busy", lambda r: True)
    record = {"execution_id": "cc-child", "role": "conductor", "program": "[ap:PROG01]",
              "labels": {"kind": "conductor_fork", "launched_by": "cc-launcher"}}
    assert oc_doorbells.related_claude(None, [record], [], now=10000) == [record]
    assert asked == [{"ids": []}, {"programs": []}, {"ids": []}]
    asked.clear()
    record["labels"]["kind"] = "conductor"
    oc_doorbells.related_claude(None, [record], [], now=10000)
    assert asked == [{"ids": []}, {"programs": ["[ap:PROG01]"]}, {"ids": ["cc-launcher"]}]


@pytest.mark.parametrize("kind", ["manager_fork", "conductor_fork", "seat_fork"])
def test_running_fork_kind_wins_over_inherited_agent_and_binding(kind):
    import oc_running
    session = {"id": "ses_fork", "agent": "conductor", "metadata": {"kind": kind}}
    for bindings in ({}, {"ses_fork": 1}):
        inventory = SimpleNamespace(owners=SimpleNamespace(bindings=bindings))
        assert oc_running.session_role(inventory, "ses_fork", session) == kind
        legacy = {**session, "metadata": {"kind": "fork"}}
        assert oc_running.session_role(inventory, "ses_fork", legacy) == ("conductor" if bindings else "fork")


def test_kimi_registered_forks_keep_legacy_holder_exclusion():
    import oc_kimi_seats
    for kind in ("manager_fork", "conductor_fork", "seat_fork", "fork"):
        assert not oc_kimi_seats.conductor({"agent": "conductor", "metadata": {"kind": kind}})
    assert oc_kimi_seats.conductor({"agent": "conductor", "metadata": {"kind": "conductor"}})
    assert oc_kimi_seats.conductor({"agent": "conductor"})


def test_every_literal_vocab_start_kind_is_registered_and_no_ambiguous_fork_remains():
    sk = registry()
    registered = {row.name for row in sk.list_kinds()}
    violations = []
    checked = 0
    for folder in (ROOT / "scripts", ROOT / "transcription-pane"):
        for path in folder.rglob("*.py"):
            if path.name.startswith("test_") or "tests" in path.parts or "__pycache__" in path.parts:
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and isinstance(node.func.value, ast.Name) and node.func.value.id == "vocab"
                        and node.func.attr == "Start"):
                    kind = node.args[0] if node.args else next((kw.value for kw in node.keywords if kw.arg == "kind"), None)
                    if isinstance(kind, ast.Constant) and isinstance(kind.value, str):
                        checked += 1
                        if kind.value not in registered or kind.value == "fork":
                            violations.append(f"{path.relative_to(ROOT)}:{node.lineno}: {kind.value!r}")
    assert checked > 20
    assert not violations, "\n".join(violations)


def _path_call_counts(monkeypatch):
    """Count Path.resolve()/Path.stat() calls so the /mnt/e 9P cost stays a measured contract."""
    counts = {"resolve": 0, "stat": 0}
    resolve, stat = Path.resolve, Path.stat

    def counting_resolve(self, *args, **kwargs):
        counts["resolve"] += 1
        return resolve(self, *args, **kwargs)

    def counting_stat(self, *args, **kwargs):
        counts["stat"] += 1
        return stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", counting_resolve)
    monkeypatch.setattr(Path, "stat", counting_stat)
    return counts


def test_catalog_is_one_immutable_mappingproxy_over_the_single_cache(tmp_path):
    sk = registry()
    path = catalog(tmp_path)
    first = sk.catalog(path=path)
    assert isinstance(first, MappingProxyType)
    assert sk._cache[1] is first
    with pytest.raises(TypeError):
        first["witness_trial"] = None
    with path.open("a", encoding="utf-8") as stream:
        stream.write('\n[kinds.witness_trial]\nlifetime_class = "job"\naccounting_owner = "witness"\n'
                     'description = "A temporary witness kind."\n')
    second = sk.catalog(path=path)
    assert second is not first and "witness_trial" in second
    assert sk._cache[1] is second
    with pytest.raises(TypeError):
        second["witness_trial"] = None


def test_default_path_catalog_skips_resolve_and_takes_one_stat(monkeypatch):
    sk = registry()
    warm = sk.catalog()
    counts = _path_call_counts(monkeypatch)
    assert sk.catalog() is warm
    assert counts == {"resolve": 0, "stat": 1}


def test_explicit_and_monkeypatched_paths_resolve_fresh(monkeypatch, tmp_path):
    sk = registry()
    path = catalog(tmp_path)
    counts = _path_call_counts(monkeypatch)
    sk.catalog(path=path)
    assert counts["resolve"] >= 1 and counts["stat"] >= 1
    counts.update(resolve=0, stat=0)
    monkeypatch.setattr(sk, "DEFAULT_PATH", path)
    sk.catalog()
    assert counts["resolve"] >= 1 and counts["stat"] >= 1


def test_has_trait_with_a_hoisted_catalog_takes_no_stat(monkeypatch):
    sk = registry()
    hoisted = sk.catalog()
    counts = _path_call_counts(monkeypatch)
    assert sk.has_trait("seat", "is_seat", catalog=hoisted) is True
    assert sk.has_trait("conductor", "is_work", catalog=hoisted) is False
    assert sk.has_trait(None, "is_work", catalog=hoisted) is False
    assert sk.has_trait("legacy-fork", "is_work", catalog=hoisted) is False
    assert counts == {"resolve": 0, "stat": 0}
    with pytest.raises(ValueError):
        sk.has_trait("seat", "not_a_trait", catalog=hoisted)


@pytest.mark.parametrize("members,stats", [(0, 0), (20, 1)])
def test_rules_worked_at_pays_zero_stats_when_empty_and_one_for_any_member_count(monkeypatch, members, stats):
    from engine.meta import rules
    sk = registry()
    sk.catalog()  # warm the sole cache and the deferred oc_stamp import before counting
    rows = [{"created": 100.0 + n,
             "facts": {"metadata": {"kind": "probe", "program": "[ap:PROG01]"}}}
            for n in range(members)]
    counts = _path_call_counts(monkeypatch)
    assert rules.worked_at([], rows, "[ap:PROG01]") is None
    assert counts == {"resolve": 0, "stat": stats}


def test_numeric_program_ap_core_is_a_valid_accounting_owner():
    """WO-4/F4: the bare-core gate uses `text == text.upper()`, so a digit-only six-character core stays an AP."""
    from session_kinds import _program_ap

    assert _program_ap("123456") == "[ap:123456]"
    assert _program_ap("[ap:123456]") == "[ap:123456]"
    assert _program_ap("12345a") is None
    assert _program_ap("allocator") is None
