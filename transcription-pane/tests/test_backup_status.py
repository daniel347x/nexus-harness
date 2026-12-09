"""💾 The backup warning box's reading (backup_status.py) and its route (GET /api/backup/status).

No real oc.sh, backup or History read ever runs: a runner stands in for each child, and the route test serves a
throwaway server on an ephemeral port, never the production 9911.
"""
import scratch_settings  # noqa: F401  (a scratch Library before any pane import)
import http.client
import json
import pathlib
import sys
import threading
from http.server import ThreadingHTTPServer

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import backup_status  # noqa: E402
import server  # noqa: E402
import standing_agents  # noqa: E402

RED = {"state": "red", "problems": ["no good run for 52 min (limit 45 min)", "verify 20261129T1045Z-verify failed: B: x"],
       "checked_at": "2027-01-15T08:00:00Z", "last_success": {"finished_at": "2027-01-15T07:08:00Z"},
       "last_success_age_minutes": 52.0, "alarm": None, "verify": {"last_ok": {"finished_at": "2026-11-22T10:52:00Z"}}}
OK = {"state": "ok", "problems": [], "checked_at": "2027-01-15T08:00:00Z", "alarm": None,
      "last_success": {"finished_at": "2027-01-15T07:58:00Z"}, "last_success_age_minutes": 2.0}
DEGRADED = {"state": "degraded", "problems": [], "checked_at": "2027-01-15T08:00:00Z", "alarm": None,
            "notices": [{"code": "degraded_capture", "group": "A", "path": f"/home/x/file{i}"} for i in range(13)],
            "unaccounted": [{"path": f"/home/x/stray{i}"} for i in range(4)], "unaccounted_count": 4,
            "last_success": {"finished_at": "2027-01-15T07:53:00Z"}, "last_success_age_minutes": 999.0,
            "verify": {"last_ok": {"finished_at": "2027-01-14T10:52:00Z"}}}
HISTORY = {"status": "complete", "capture_state": "ok", "capture_age_minutes": 3.1, "settings": {"x": 1}}


class Runner:
    """Stands in for run_child: answers by verb, records every argv, cwd and timeout."""

    def __init__(self, backup=(0, OK), history=(0, HISTORY)):
        self.answers = {"backup": backup, "history": history}
        self.calls, self.lock = [], threading.Lock()

    def __call__(self, argv, cwd, timeout):
        with self.lock:
            self.calls.append((list(argv), str(cwd), timeout))
        answer = self.answers[argv[2]]
        if isinstance(answer, Exception):
            raise answer
        code, body = answer
        return code, body if isinstance(body, str) else json.dumps(body), ''


def owner(runner=None, now=None):
    clock = (lambda: now[0]) if now is not None else (lambda: 1800000000.0)
    return backup_status.BackupStatus(runner=runner or Runner(), clock=clock)


def test_fixed_argv_and_both_readings_projected():
    runner = Runner(backup=(1, RED))
    code, payload = owner(runner).status()
    assert code == 200 and payload["ok"] is True and payload["cacheHit"] is False
    assert sorted(c[0][2:] for c in runner.calls) == [["backup", "status", "--json"], ["history", "status"]]
    assert all(c[0][:2] == ["bash", str(backup_status.OC_SH)] and c[2] == 60.0 for c in runner.calls)
    backup = payload["backup"]
    assert backup["state"] == "red" and backup["problems"] == RED["problems"] and backup["lastSuccessAgeMinutes"] == 52.0
    assert backup["verifyOkAt"] == "2026-11-22T10:52:00Z"
    assert payload["history"] == {"ok": True, "captureState": "ok", "captureAgeMinutes": 3.1}
    assert "settings" not in json.dumps(payload), "only the projection, never the CLI's whole object"


def test_a_good_reading_answers_again_for_45_s_and_a_failed_read_is_answered_never_kept():
    now = [1800000000.0]
    runner = Runner()
    reader = owner(runner, now)
    assert reader.status()[1]["cacheHit"] is False
    now[0] += 44
    assert reader.status()[1]["cacheHit"] is True and len(runner.calls) == 2
    now[0] += 2
    runner.answers["backup"] = (None, "")  # a child stopped after its 60 s
    code, failed = reader.status()
    assert code == 200 and failed["ok"] is False and "no exit: stopped" in failed["backup"]["error"]
    assert reader.status()[1]["cacheHit"] is False, "a failed read is never kept"
    runner.answers["backup"] = (2, "usage: oc_backup.py")
    assert reader.status()[1]["backup"]["error"].startswith("oc.sh backup status --json gave output that is not")
    runner.answers["backup"] = RuntimeError("no bash")
    assert reader.status()[1]["ok"] is False


def test_history_failing_never_fails_the_backup_reading():
    payload = owner(Runner(history=(2, "usage: oc_history.py"))).status()[1]
    assert payload["ok"] is True and payload["history"]["ok"] is False


def test_degraded_is_a_reading_with_notices_capped_and_unaccounted_counted_live_age_recomputed():
    runner = Runner(backup=(0, DEGRADED))
    payload = owner(runner).status()[1]
    assert payload["ok"] is True
    backup = payload["backup"]
    assert backup["state"] == "degraded" and backup["problems"] == []
    assert len(backup["notices"]) == 12 and backup["notices"][0]["code"] == "degraded_capture"
    assert backup["unaccountedCount"] == 4
    # 07:53Z against the fixed clock at 08:00:00Z: seven minutes live, never the stored 999.
    assert backup["lastSuccessAgeMinutes"] == pytest.approx(7.0)
    assert backup["lastSuccessAt"] == "2027-01-15T07:53:00Z"
    assert backup["verifyOkAt"] == "2027-01-14T10:52:00Z"


@pytest.mark.parametrize("last_success", [{}, {"finished_at": ""}, {"finished_at": "not a timestamp"},
                                          {"finished_at": None}])
def test_a_missing_or_unparseable_last_success_time_is_no_age(last_success):
    payload = owner(Runner(backup=(0, {**OK, "last_success": last_success}))).status()[1]
    assert payload["backup"]["ok"] is True and payload["backup"]["lastSuccessAgeMinutes"] is None


def test_unaccounted_falls_back_to_zero_when_absent_or_unreadable():
    for broken in ({}, {"unaccounted_count": "many"}, {"unaccounted_count": None}):
        payload = owner(Runner(backup=(0, {**OK, **broken}))).status()[1]
        assert payload["backup"]["unaccountedCount"] == 0, broken


def test_the_reader_uses_the_bounded_child_runner():
    reader = backup_status.BackupStatus()
    assert reader.runner is standing_agents.run_child and reader.child_seconds == 60.0
    assert isinstance(server._backup, backup_status.BackupStatus) and (backup_status.REPO / "scripts/oc.sh").is_file()


@pytest.fixture
def pane():
    httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
    httpd.backup_status = owner(Runner(backup=(1, RED)))
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd
    httpd.shutdown()
    httpd.server_close()
    thread.join()


def request(httpd, path='/api/backup/status', method='GET', headers=()):
    connection = http.client.HTTPConnection('127.0.0.1', httpd.server_port, timeout=10)
    connection.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    if 'Host' not in dict(headers):
        connection.putheader('Host', f'127.0.0.1:{httpd.server_port}')
    for key, value in headers:
        connection.putheader(key, value)
    connection.endheaders()
    response = connection.getresponse()
    raw = response.read()
    code = response.status
    connection.close()
    return code, json.loads(raw)


def test_route_answers_the_reading_and_refuses_methods_queries_preflight_and_foreign_origins(pane):
    code, payload = request(pane)
    assert code == 200 and payload["backup"]["state"] == "red" and payload["cacheHit"] is False
    for path, method, want in (('/api/backup/status', 'POST', 405), ('/api/backup/status?refresh=1', 'GET', 400),
                               ('/api/backup/status', 'OPTIONS', 403)):
        got, body = request(pane, path, method)
        assert got == want and body["ok"] is False, (path, method, got, body)
    for extra in ([('Origin', 'http://foreign.invalid')], [('Sec-Fetch-Site', 'cross-site')], [('Host', 'evil.example')]):
        assert request(pane, headers=extra)[0] == 403, extra
    assert len(pane.backup_status.runner.calls) == 2, "only the one good read ran a child pair"
