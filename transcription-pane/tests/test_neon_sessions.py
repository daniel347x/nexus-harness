"""The title-bar counters run only their supported read-only censuses, with no deadline or cache."""
import scratch_settings  # noqa: F401
import http.client
import json
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
from http.server import ThreadingHTTPServer

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server  # noqa: E402


def quiet_payload(
    *,
    verdict="yes",
    quiet=True,
    complete=True,
    reason=None,
    processes=None,
    token_holders=None,
    comm_errors=None,
    host_fd_unread=0,
    login_file=None,
    observed_end=1800000000.0,
    source="host",
):
    return {
        "verdict": verdict,
        "quiet": quiet,
        "complete": complete,
        "reason": reason,
        "processes": [] if processes is None else processes,
        "token_holders": [] if token_holders is None else token_holders,
        "login_fd_exemptions": [],
        "not_inspected": {},
        "fd_unread": 0,
        "host_fd_unread": host_fd_unread,
        "comm_errors": [] if comm_errors is None else comm_errors,
        "login_file": (
            {"path": "/tmp/login", "exists": True, "changed_during_scan": False}
            if login_file is None else login_file
        ),
        "observed_at": {"start": observed_end - 0.1, "end": observed_end},
        "scope": {"agy_processes": "all_users", "token_holders": "uid:1000", "observation_only": True},
        "gate": None,
        "login_account": None,
        "stale": None,
        "source": source,
    }


class FakeFacade:
    def __init__(self, *, snap_health=None, snap_records=None, health_reply=None, select_cards=None,
                 health_error=None, select_errors=None):
        snapshot = None
        if snap_health is not None or snap_records is not None:
            snapshot = SimpleNamespace(health=snap_health or {}, records=snap_records or {})
        self.claude_list = SimpleNamespace(snapshot=snapshot)
        self._health_reply = health_reply
        self._select_cards = dict(select_cards or {})
        self._health_error = health_error
        self._select_errors = dict(select_errors or {})
        self.calls = []

    def _inventory_call(self, method, **params):
        self.calls.append((method, params))
        if method == "health":
            if self._health_error is not None:
                raise self._health_error
            return self._health_reply or {}
        if method == "antigravity" and params.get("operation") == "select":
            eid = params.get("value")
            if eid in self._select_errors:
                raise self._select_errors[eid]
            card = self._select_cards.get(eid)
            return {"rows": [card] if card else [], "has_more": False}
        raise AssertionError(f"unexpected host call: {method} {params}")


class FakeProgramCards:
    def __init__(self, titles=None):
        self._titles = dict(titles or {})
        self.calls = []

    def load(self, core):
        self.calls.append(core)
        title = self._titles.get(core)
        return {"title": title} if title is not None else None


@pytest.fixture
def pane():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    httpd.calls = []
    httpd.neon_code = 0
    httpd.neon_reading = quiet_payload()
    httpd.claude_reading = {"schemaVersion": 1, "ok": True, "count": 0, "readAt": 1, "sessions": []}

    def run_neon(argv, cwd, timeout):
        httpd.calls.append((argv, cwd, timeout))
        return httpd.neon_code, json.dumps(httpd.neon_reading), ""

    def run_claude(argv, cwd, timeout):
        httpd.calls.append((argv, cwd, timeout))
        return 0, json.dumps(httpd.claude_reading), ""

    httpd.neon_sessions_runner = run_neon
    httpd.claude_sessions_runner = run_claude
    worker = threading.Thread(target=httpd.serve_forever, daemon=True)
    worker.start()
    yield httpd
    httpd.shutdown()
    httpd.server_close()
    worker.join()


def request(pane, path="/api/neon/sessions", method="GET", headers=None):
    client = http.client.HTTPConnection("127.0.0.1", pane.server_port, timeout=10)
    client.request(method, path, headers=headers or {})
    response = client.getresponse()
    payload = json.loads(response.read())
    code, headers = response.status, dict(response.getheaders())
    client.close()
    return code, headers, payload


@pytest.mark.parametrize("path, command, expected", [
    (
        "/api/neon/sessions",
        ["neon_switch", "quiet", "--json"],
        {"schemaVersion": 1, "ok": True, "count": 0, "sessionCount": 0, "readAt": 1800000000000, "sessions": []},
    ),
    (
        "/api/claude/open-sessions",
        ["unbog", "show", "--json"],
        {"schemaVersion": 1, "ok": True, "count": 0, "readAt": 1, "sessions": []},
    ),
])
def test_count_route_is_fresh_and_uses_the_shared_child_without_a_time_limit(pane, path, command, expected):
    code, headers, payload = request(pane, path)
    assert code == 200 and payload == expected and headers["Cache-Control"] == "no-store"
    assert "Access-Control-Allow-Origin" not in headers
    request(pane, path)
    assert len(pane.calls) == 2
    for argv, cwd, timeout in pane.calls:
        assert argv == ["bash", str(server.HERE.parent / "scripts" / "oc.sh"), *command]
        assert cwd == server.HERE.parent and timeout is None
        assert "--apply" not in argv


def test_neon_counts_distinct_sessions_processes_and_enriches_names_from_host(pane):
    pane.neon_code = 1
    pane.neon_reading = quiet_payload(
        verdict="no",
        quiet=False,
        reason="agy_processes_running",
        processes=[
            {"pid": 11, "session": "agy-one", "known": True, "owner": "host"},
            {"pid": 12, "session": "agy-one", "known": True, "owner": "host"},
            {"pid": 13, "session": "agy-two", "known": True, "owner": "host"},
            {"pid": 14, "session": "agy-three", "known": False, "owner": "outside"},
            {"pid": 15, "session": None, "known": False, "owner": "outside"},
            {"pid": 16, "session": "not an execution id", "known": False, "owner": "outside"},
        ],
    )
    facade = FakeFacade(
        snap_health={"lifecycle": {"neon": {"live": [
            {"execution_id": "agy-one", "class": "job", "owner": "owned"},
            {"execution_id": "agy-two", "class": "standing", "owner": "owned"},
        ]}}},
        snap_records={
            "agy-one": {"execution_id": "agy-one", "program": "[ap:PROG01]", "owner": "owned"},
        },
        select_cards={
            "agy-two": {"execution_id": "agy-two", "labels": {"standing_role": "WALLCLOCK_OPTIMIZER"}},
        },
    )
    cards = FakeProgramCards({"PROG01": "A program phrase"})
    pane.claude_reader = facade
    pane.program_cards = cards

    code, _, payload = request(pane)
    assert code == 200
    assert payload == {
        "schemaVersion": 1,
        "ok": True,
        "count": 6,
        "sessionCount": 5,
        "readAt": 1800000000000,
        "sessions": [
            {"pid": 11, "execution_id": "agy-one", "program": "[ap:PROG01]", "label": "A program phrase", "onHostList": True},
            {"pid": 12, "execution_id": "agy-one", "program": "[ap:PROG01]", "label": "A program phrase", "onHostList": True},
            {"pid": 13, "execution_id": "agy-two", "program": None, "label": "wall-clock once-over", "onHostList": True},
            {"pid": 14, "execution_id": "agy-three", "program": None, "label": "quick session", "onHostList": False},
            {"pid": 15, "execution_id": None, "program": None, "label": "quick session", "onHostList": False},
            {"pid": 16, "execution_id": None, "program": None, "label": "quick session", "onHostList": False},
        ],
    }
    # agy-one came from snapshot.records; agy-three was known=False (outside); only agy-two needed one keyed select.
    assert facade.calls == [("antigravity", {"operation": "select", "by": "execution_id", "value": "agy-two"})]


def test_neon_health_lifecycle_live_enriches_class_and_cold_snapshot_fallback(pane):
    pane.neon_code = 1
    pane.neon_reading = quiet_payload(
        verdict="no",
        quiet=False,
        reason="agy_processes_running",
        processes=[
            {"pid": 21, "session": "agy-mgr", "known": True, "owner": "host"},
            {"pid": 22, "session": "agy-cond", "known": None, "owner": None},
        ],
    )
    facade = FakeFacade(
        health_reply={"lifecycle": {"neon": {"live": [
            {"execution_id": "agy-mgr", "class": "manager", "owner": "owned"},
            {"execution_id": "agy-cond", "class": "conductor", "owner": "owned"},
        ]}}},
    )
    pane.claude_reader = facade

    code, _, payload = request(pane)
    assert code == 200
    assert payload["count"] == 2 and payload["sessionCount"] == 2
    assert payload["sessions"] == [
        {"pid": 21, "execution_id": "agy-mgr", "program": None, "label": "Manager", "onHostList": True},
        {"pid": 22, "execution_id": "agy-cond", "program": None, "label": "Conductor", "onHostList": True},
    ]
    assert facade.calls[0] == ("health", {})


def test_neon_local_fallback_preserves_counts_without_host_calls_or_false_unmatched(pane):
    pane.neon_code = 1
    pane.neon_reading = quiet_payload(
        verdict="no",
        quiet=False,
        reason="agy_processes_running",
        source="local",
        processes=[
            {"pid": 31, "session": "agy-local", "known": None, "owner": None},
            {"pid": 32, "session": None, "known": None, "owner": "outside"},
        ],
    )
    facade = FakeFacade()
    pane.claude_reader = facade

    code, _, payload = request(pane)
    assert code == 200
    assert facade.calls == []
    assert payload["count"] == 2 and payload["sessionCount"] == 2
    assert payload["sessions"] == [
        {
            "pid": 31,
            "execution_id": "agy-local",
            "program": None,
            "label": "quick session",
            "onHostList": None,
            "namingError": "Host names unavailable",
        },
        {
            "pid": 32,
            "execution_id": None,
            "program": None,
            "label": "quick session",
            "onHostList": False,
        },
    ]


def test_neon_host_naming_failure_never_hides_completed_process_count(pane):
    pane.neon_code = 1
    pane.neon_reading = quiet_payload(
        verdict="no",
        quiet=False,
        reason="agy_processes_running",
        processes=[
            {"pid": 41, "session": "agy-a", "known": True, "owner": "host"},
            {"pid": 42, "session": "agy-a", "known": True, "owner": "host"},
        ],
    )
    facade = FakeFacade(
        snap_health={},
        select_errors={"agy-a": RuntimeError("select boom")},
    )
    pane.claude_reader = facade

    code, _, payload = request(pane)
    assert code == 200
    assert payload["count"] == 2 and payload["sessionCount"] == 1
    assert all(row["onHostList"] is True and "Session name unavailable" in row["namingError"]
               for row in payload["sessions"])
    assert len(facade.calls) == 1


def test_neon_login_holder_or_file_change_without_agy_processes_never_claims_safe(pane):
    pane.neon_code = 1
    pane.neon_reading = quiet_payload(
        verdict="no",
        quiet=False,
        reason="login_file_held",
        processes=[],
        token_holders=[{"pid": 300, "comm": "python3", "user": "daniel347x"}],
    )
    code, _, payload = request(pane)
    assert code == 502 and payload["ok"] is False and "count" not in payload
    assert "Not safe to sign in" in payload["error"] and "PID 300 (python3)" in payload["error"]

    pane.neon_reading = quiet_payload(
        verdict="no",
        quiet=False,
        reason="login_file_changed",
        processes=[],
        login_file={"path": "/tmp/login", "exists": True, "changed_during_scan": True},
    )
    code, _, payload = request(pane)
    assert code == 502 and payload["ok"] is False and "count" not in payload
    assert "Not safe to sign in" in payload["error"] and "changed during scan" in payload["error"]


def test_claude_counts_distinct_sessions_not_shared_process_ids(pane):
    pane.claude_reading = {"schemaVersion": 1, "ok": True, "count": 2, "readAt": 1, "sessions": [
        {"execution_id": "cc-one", "label": "An idle worker", "pid": 12, "owner": "host"},
        {"execution_id": "cc-two", "label": "An uncertain owner", "pid": 12, "owner": "unknown"}]}
    assert request(pane, "/api/claude/open-sessions")[2] == pane.claude_reading


@pytest.mark.parametrize("exit_code, reading", [
    # verdict=unknown / incomplete scans never become zero
    (2, quiet_payload(verdict="unknown", quiet=None, complete=False, reason="proc_hidepid:2")),
    (2, quiet_payload(verdict="unknown", quiet=None, complete=False, reason="comm_unreadable")),
    (2, quiet_payload(verdict="unknown", quiet=None, complete=False, reason="fd_unreadable", host_fd_unread=1)),
    # verdict=yes inconsistencies
    (1, quiet_payload(verdict="yes", quiet=True, complete=True)),
    (0, quiet_payload(verdict="yes", quiet=False, complete=True)),
    (0, quiet_payload(verdict="yes", quiet=True, complete=False)),
    (0, quiet_payload(verdict="yes", quiet=True, complete=True, processes=[{"pid": 12}])),
    (0, quiet_payload(verdict="yes", quiet=True, complete=True, token_holders=[{"pid": 12, "comm": "x"}])),
    (0, quiet_payload(verdict="yes", quiet=True, complete=True,
                      login_file={"path": "/tmp/login", "exists": True, "changed_during_scan": True})),
    # verdict=no inconsistencies and malformed process rows
    (0, quiet_payload(verdict="no", quiet=False, processes=[{"pid": 12}])),
    (1, quiet_payload(verdict="no", quiet=True, processes=[{"pid": 12}])),
    (1, quiet_payload(verdict="no", quiet=False, processes=[])),
    (1, quiet_payload(verdict="no", quiet=False, complete=False, processes=[{"pid": 12}],
                      comm_errors=[{"pid": 99, "error": "PermissionError"}])),
    (1, quiet_payload(verdict="no", quiet=False, complete=False, processes=[{"pid": 12}], host_fd_unread=0)),
    (1, quiet_payload(verdict="no", quiet=False, processes=[{"pid": False}])),
    (1, quiet_payload(verdict="no", quiet=False, processes=[{"pid": 0}])),
    (1, quiet_payload(verdict="no", quiet=False, processes=[{"pid": 1, "session": "agy-one"},
                                                            {"pid": 1, "session": "agy-one"}])),
    # missing / bogus verdict
    (0, {"complete": True, "processes": []}),
])
def test_incomplete_reading_is_unavailable_never_a_zero(pane, exit_code, reading):
    pane.neon_code = exit_code
    pane.neon_reading = reading
    code, _, payload = request(pane)
    assert code == 502 and payload["ok"] is False and "count" not in payload


def test_unknown_reason_does_not_leak_untrusted_text(pane):
    pane.neon_code = 2
    pane.neon_reading = quiet_payload(
        verdict="unknown", quiet=None, complete=False, reason="PRIVATE_TOKEN=super secret value",
    )
    code, _, payload = request(pane)
    assert code == 502 and payload["ok"] is False and "PRIVATE_TOKEN" not in json.dumps(payload)


@pytest.mark.parametrize("reading", [
    {"schemaVersion": 1, "ok": True, "count": False, "sessions": []},
    {"schemaVersion": 1, "ok": True, "count": 1, "sessions": []},
    {"schemaVersion": 1, "ok": True, "count": 1, "sessions": [{"execution_id": "cc-one"}]},
    {"schemaVersion": 1, "ok": True, "count": 2, "sessions": [
        {"execution_id": "cc-one", "label": "worker"}, {"execution_id": "cc-one", "label": "worker"}]},
])
def test_incomplete_claude_reading_is_unavailable(pane, reading):
    pane.claude_reading = reading
    code, _, payload = request(pane, "/api/claude/open-sessions")
    assert code == 502 and payload["ok"] is False and "count" not in payload


@pytest.mark.parametrize("path, runner", [
    ("/api/neon/sessions", "neon_sessions_runner"), ("/api/claude/open-sessions", "claude_sessions_runner"),
])
def test_census_failure_and_bad_output_do_not_leak_child_text_or_claim_zero(pane, path, runner):
    setattr(pane, runner, lambda *_, **__: (1, "PRIVATE_TOKEN=not a reading", "private stderr"))
    code, _, payload = request(pane, path)
    assert code == 502 and "count" not in payload and "PRIVATE_TOKEN" not in json.dumps(payload)
    setattr(pane, runner, lambda *_, **__: (1, json.dumps({"schemaVersion": 1, "ok": False, "error": "Census unavailable"}), ""))
    assert request(pane, path)[2]["ok"] is False

    def cannot_run(*_, **__):
        raise OSError("PRIVATE_TOKEN")

    setattr(pane, runner, cannot_run)
    assert "could not run" in request(pane, path)[2]["error"]


@pytest.mark.parametrize("path", ["/api/neon/sessions", "/api/claude/open-sessions"])
def test_origin_method_and_query_checks_happen_before_any_census(pane, path):
    assert request(pane, path, method="POST")[0] == 405
    assert request(pane, path + "?apply=1")[0] == 400
    assert request(pane, path, headers={"Origin": "http://foreign.invalid"})[0] == 403
    assert request(pane, path, headers={"Sec-Fetch-Site": "cross-site"})[0] == 403
    assert request(pane, path, headers={"Host": "foreign.invalid"})[0] == 403
    assert pane.calls == []


def test_real_oc_neon_switch_quiet_wire_format_projects_for_yes_no_holder_and_unknown(
    pane, tmp_path, monkeypatch
):
    """Exercise the real oc_neon_switch quiet --json + census.agy_processes wire format against /api/neon/sessions."""
    from contextlib import redirect_stdout
    import io
    import os
    import oc_neon_switch
    from claude_headless import census

    real_agy_processes = census.agy_processes
    login = tmp_path / "antigravity-oauth-token"
    login.write_text("{}", encoding="utf-8")

    def write_proc(root, pid, *, comm, eid=None, fds=None):
        entry = root / str(pid)
        fd_dir = entry / "fd"
        fd_dir.mkdir(parents=True, exist_ok=True)
        uid = os.geteuid()
        (entry / "comm").write_text(comm + "\n", encoding="utf-8")
        (entry / "stat").write_text(
            f"{pid} ({comm}) S 1 {pid} {pid} 0 -1 0 0 0 0 0 0 0 0 0 20 0 1 0 12345 0 0\n",
            encoding="utf-8",
        )
        (entry / "status").write_text(f"Name:\t{comm}\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n", encoding="utf-8")
        if eid is not None:
            (entry / "environ").write_bytes(f"AGY_CONTEXT_EXECUTION_ID={eid}\0".encode("utf-8"))
        for fd_num, target in (fds or {}).items():
            os.symlink(target, fd_dir / str(fd_num))

    def run_switch_on(proc_root):
        monkeypatch.setattr(
            oc_neon_switch.census, "agy_processes",
            lambda: real_agy_processes(proc_root=proc_root, login_path=login),
        )
        monkeypatch.setattr(
            oc_neon_switch.antigravity, "login_account",
            lambda: {"identity": None, "label": "neon:unknown"},
        )

        def runner(_argv, _cwd, timeout=None):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = oc_neon_switch.main(["quiet", "--json", "--timeout", "0"])
            return rc, buf.getvalue(), ""

        pane.neon_sessions_runner = runner
        return request(pane)

    # 1. Quiet machine -> 200 with 0 sessions / 0 processes (safe to sign in).
    proc_yes = tmp_path / "proc_yes"
    proc_yes.mkdir()
    (proc_yes / "mounts").write_text("proc /proc proc rw,relatime 0 0\n", encoding="utf-8")
    write_proc(proc_yes, 100, comm="python3")
    code, _, payload = run_switch_on(proc_yes)
    assert code == 200 and payload["ok"] is True and payload["count"] == 0 and payload["sessionCount"] == 0
    assert payload["sessions"] == []

    # 2. Live agy processes (two sharing one eid + one unidentified) -> 200 with exact counts.
    proc_no = tmp_path / "proc_no"
    proc_no.mkdir()
    (proc_no / "mounts").write_text("proc /proc proc rw,relatime 0 0\n", encoding="utf-8")
    eid = "agy-00000000-0000-4000-8000-000000000001"
    write_proc(proc_no, 201, comm="agy", eid=eid)
    write_proc(proc_no, 202, comm="agy", eid=eid)
    write_proc(proc_no, 203, comm="agy")
    code, _, payload = run_switch_on(proc_no)
    assert code == 200 and payload["ok"] is True and payload["count"] == 3 and payload["sessionCount"] == 2
    by_pid = {row["pid"]: row for row in payload["sessions"]}
    assert by_pid[201]["execution_id"] == eid and by_pid[201]["onHostList"] is None
    assert by_pid[202]["execution_id"] == eid and by_pid[203]["execution_id"] is None
    assert by_pid[203]["onHostList"] is False

    # 3. Login token held open with zero agy processes -> 502, never safe.
    proc_holder = tmp_path / "proc_holder"
    proc_holder.mkdir()
    (proc_holder / "mounts").write_text("proc /proc proc rw,relatime 0 0\n", encoding="utf-8")
    write_proc(proc_holder, 301, comm="python3", fds={"7": str(login)})
    code, _, payload = run_switch_on(proc_holder)
    assert code == 502 and payload["ok"] is False and "count" not in payload
    assert "Not safe to sign in" in payload["error"] and "PID 301 (python3)" in payload["error"]

    # 4. hidepid /proc -> verdict unknown -> 502, never zero.
    proc_unk = tmp_path / "proc_unk"
    proc_unk.mkdir()
    (proc_unk / "mounts").write_text("proc /proc proc rw,hidepid=2 0 0\n", encoding="utf-8")
    code, _, payload = run_switch_on(proc_unk)
    assert code == 502 and payload["ok"] is False and "count" not in payload
    assert "proc_hidepid" in payload["error"]

