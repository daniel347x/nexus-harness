"""The login counter groups native session identities; raw process counts still decide sign-in."""
import json
from pathlib import Path

import pytest

import oc_neon_close as nc

EID = "agy-00000000-0000-4000-8000-000000000001"
OTHER = "agy-00000000-0000-4000-8000-000000000002"


def process(root, pid, argv, eid=None):
    folder = root / str(pid)
    folder.mkdir()
    (folder / "cmdline").write_bytes(b"\0".join(word.encode() for word in argv) + b"\0")
    environment = b"PRIVATE_TOKEN=never expose this\0"
    if eid:
        environment += ("AGY_CONTEXT_EXECUTION_ID=" + eid).encode() + b"\0"
    (folder / "environ").write_bytes(environment)
    return folder


class Host:
    health = {"antigravity_operations": ["select"]}

    def __init__(self, cards):
        self.cards, self.calls = cards, []

    def call(self, method, **params):
        self.calls.append((method, params))
        assert method == "antigravity" and params["operation"] == "select"
        assert params["by"] == "execution_id"
        value = self.cards.get(params["value"])
        return {"rows": [value] if value else [], "has_more": False}


class Programs:
    def __init__(self):
        self.calls = []

    def load(self, core):
        self.calls.append(core)
        return {"title": "The actual program phrase"}


def test_exact_argv_zero_excludes_shell_mentions_prefixes_and_closed_files(tmp_path):
    process(tmp_path, 10, ["agy", "acp"])
    process(tmp_path, 11, ["/home/user/bin/agy", "acp"])
    process(tmp_path, 12, ["/usr/bin/bash", "-c", "agy acp; echo /bin/agy"])
    process(tmp_path, 13, ["python3", "/some/agy"])
    process(tmp_path, 14, ["agy-worker"])
    process(tmp_path, 15, ["/some/agy-old"])
    process(tmp_path, 16, ["AGY"])
    process(tmp_path, 17, [""])  # An empty kernel/zombie command line holds no login.
    (tmp_path / "retained-history.json").write_text('{"owner": "owned"}')
    result = nc.open_sessions(proc=tmp_path, connect=lambda **_: pytest.fail("no execution ID needs the host"),
                              clock=lambda: 1800000000)
    assert result["ok"] is True and result["count"] == 2
    assert result["readAt"] == 1800000000000
    assert [row["pid"] for row in result["sessions"]] == [10, 11]
    assert all(row["label"] == "quick session" and row["onHostList"] is False for row in result["sessions"])
    assert "PRIVATE_TOKEN" not in json.dumps(result) and "never expose" not in json.dumps(result)
    assert "argv" not in json.dumps(result)


def test_zero_needs_no_host_health_inventory_or_history(tmp_path):
    def no_host(**_):
        pytest.fail("zero must not depend on a host or stored conversations")
    assert nc.open_sessions(proc=tmp_path, connect=no_host)["count"] == 0
    assert nc.open_sessions(proc=tmp_path, connect=no_host)["sessions"] == []


def test_unreadable_process_table_is_unavailable_never_zero(tmp_path, monkeypatch):
    def fail(_):
        raise PermissionError("private process table")
    monkeypatch.setattr(nc, "process_rows", fail)
    result = nc.open_sessions(proc=tmp_path)
    assert result["ok"] is False and "count" not in result and "unavailable" in result["error"]


def test_program_name_is_a_keyed_card_read_and_a_local_phrase(tmp_path):
    process(tmp_path, 10, ["agy", "acp"], EID)
    process(tmp_path, 11, ["/bin/agy", "acp"], EID)
    host = Host({EID: {"execution_id": EID, "program": "[ap:PROG01]", "owner": "gone"}})
    programs = Programs()
    result = nc.open_sessions(proc=tmp_path, connect=lambda **_: host, programs=programs)
    assert result["count"] == 2  # Stored gone cannot erase either live process.
    assert result["sessionCount"] == 1
    assert len(host.calls) == 1  # Two PIDs, one exact stored identity; never list or changes.
    assert all(row["program"] == "[ap:PROG01]" and row["label"] == "The actual program phrase"
               and row["onHostList"] is True for row in result["sessions"])
    assert programs.calls == ["PROG01", "PROG01"]


@pytest.mark.parametrize("role, label", [
    ("inbox", "inbox"), ("desk", "Desk"), ("allocator", "allocator"), ("engine", "engine"),
    ("WALLCLOCK_OPTIMIZER", "wall-clock once-over"), ("optimizer", "optimizer"),
])
def test_explicit_standing_roles_do_not_need_a_program(tmp_path, role, label):
    process(tmp_path, 10, ["agy", "acp"], EID)
    host = Host({EID: {"execution_id": EID, "labels": {"standing_role": role}}})
    result = nc.open_sessions(proc=tmp_path, connect=lambda **_: host)
    assert result["sessions"][0]["program"] is None and result["sessions"][0]["label"] == label


def test_session_role_can_name_the_once_over_without_a_program():
    assert nc.session_name({"labels": {"session_role": "WALLCLOCK_OPTIMIZER"}}, None) == (None, "wall-clock once-over")
    assert nc.session_name({"labels": {"row": "ANALYST.wallclock", "kind": "seat"}}, None) == (None, "wall-clock once-over")
    assert nc.session_name({"labels": {"row": "MGR_TOOL.inbox"}}, None) == (None, "inbox")
    assert nc.session_name({"labels": {"kind": "desk", "memory_role": "desk"}}, None) == (None, "Desk")
    assert nc.session_name({"title": "Fix the inbox code", "role": "worker"}, None) == (None, "quick session")


def test_process_missing_from_host_list_is_still_counted(tmp_path):
    process(tmp_path, 10, ["agy", "acp"], OTHER)
    host = Host({})
    result = nc.open_sessions(proc=tmp_path, connect=lambda **_: host)
    assert result["count"] == 1 and result["sessions"][0]["onHostList"] is False
    assert result["sessions"][0]["label"] == "quick session"


def test_host_down_cannot_change_the_count_or_claim_an_unmatched_record(tmp_path):
    process(tmp_path, 10, ["agy", "acp"], EID)
    def down(**_):
        raise OSError("not connected")
    result = nc.open_sessions(proc=tmp_path, connect=down)
    assert result["ok"] is True and result["count"] == 1
    assert result["sessions"][0]["onHostList"] is None
    assert "Host names unavailable" in result["sessions"][0]["namingError"]


def test_unexpected_name_reader_failure_cannot_hide_a_completed_count(tmp_path):
    process(tmp_path, 10, ["agy", "acp"], EID)
    class BrokenHost(Host):
        def call(self, *_args, **_kwargs):
            raise RuntimeError("a name reader failed")
    result = nc.open_sessions(proc=tmp_path, connect=lambda **_: BrokenHost({}))
    assert result["ok"] is True and result["count"] == 1
    assert result["sessions"][0]["pid"] == 10
    assert "Session name unavailable" in result["sessions"][0]["namingError"]


def test_missing_environment_does_not_hide_a_native_process(tmp_path):
    folder = process(tmp_path, 10, ["/bin/agy", "acp"])
    (folder / "environ").unlink()
    assert nc.open_sessions(proc=tmp_path)["count"] == 1


def test_session_count_groups_ids_but_each_unidentified_process_stays_visible(tmp_path):
    process(tmp_path, 10, ["agy", "acp"], EID)
    process(tmp_path, 11, ["/bin/agy", "acp"], EID)
    process(tmp_path, 12, ["agy", "acp"], OTHER)
    process(tmp_path, 13, ["agy", "acp"])
    missing = process(tmp_path, 14, ["agy", "acp"], EID)
    (missing / "environ").unlink()
    process(tmp_path, 15, ["agy", "acp"], "not an execution id")
    result = nc.open_sessions(proc=tmp_path, with_names=False)
    assert result["count"] == 6 and result["sessionCount"] == 5
    assert len(result["sessions"]) == 6
    assert sum(row["execution_id"] is None for row in result["sessions"]) == 3


def test_session_zero_is_independent_of_retained_host_records(tmp_path):
    result = nc.open_sessions(proc=tmp_path, connect=lambda **_: pytest.fail("no host needed"))
    assert result["count"] == 0 and result["sessionCount"] == 0


def test_waiter_command_lines_reuse_the_process_reader(tmp_path, monkeypatch):
    rows = [{"pid": 10, "argv": ["bash", "oc_seat.sh", "wait", EID]},
            {"pid": 11, "argv": ["agy", "acp"]},
            {"pid": 12, "argv": ["python3", "oc_neon_close.py", "--open"]}]
    calls = []
    def read(proc):
        calls.append(proc)
        return rows
    monkeypatch.setattr(nc, "process_rows", read)
    assert nc.process_lines(tmp_path) == ["bash oc_seat.sh wait " + EID]
    assert calls == [tmp_path]


def test_open_json_cli_never_enters_the_close_path_or_writes_a_close_log(tmp_path, monkeypatch, capsys):
    reading = {"schemaVersion": 1, "ok": True, "count": 0, "readAt": 1, "sessions": []}
    monkeypatch.setattr(nc, "open_sessions", lambda: reading)
    monkeypatch.setattr(nc, "STATE_DIR", tmp_path / "must not be created")
    assert nc.main(["--open", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == reading
    assert not nc.STATE_DIR.exists()
    with pytest.raises(SystemExit) as refused:
        nc.main(["--open", "--apply", "--json"])
    assert refused.value.code == 2 and not nc.STATE_DIR.exists()


def test_open_failure_cli_does_not_emit_a_zero(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(nc, "open_sessions", lambda: {"schemaVersion": 1, "ok": False, "error": "count unavailable"})
    assert nc.main(["--open", "--json"]) == 1
    assert "count" not in json.loads(capsys.readouterr().out)
