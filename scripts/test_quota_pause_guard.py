"""The launch guard's weekly quota refusal, follow-up warning and tolerant window map; nothing arms a Manager check.

Also the halt text: the plain follow-up line for a weekly halt, and no five-hour coordination for the retired window.
"""
import pytest

import oc_backend as B
import oc_claude

NOW = 1_800_000_000
RESET = NOW + 3600


def frame(util7=.10, *, status="allowed", type_="seven_day", overage=False):
    return {"execution_id": "cc-x", "last_rate_limit_cursor": "x:1", "last_rate_limit_info": {
        "status": status, "rateLimitType": type_, "resetsAt": RESET, "isUsingOverage": overage,
        "unifiedWindows": {"seven_day": {"utilization": util7, "resetsAt": RESET + 86400}}}}


class Host:
    def __init__(self):
        self.calls = []

    def call(self, method, **params):
        self.calls.append((method, params))
        raise AssertionError("the guard must not call the host when records are given")


def guard(host, *, records=None, follow_up=False, out=None, role="worker", **kw):
    return B.quota_guard(host, role=role, settings=B.load_settings(config={}, environ={}),
                         records=records or [frame()], now=NOW, out=out or (lambda _: None),
                         follow_up=follow_up, **kw)


# ---------------------------------------------------------------- the guard's weekly refusal and tolerance

def test_a_high_weekly_utilization_refuses_a_new_seat_without_host_contact():
    host = Host()
    with pytest.raises(B.SeatError) as e:
        guard(host, records=[frame(.99)])
    assert e.value.exit_code == B.EXIT_QUOTA and "seven-day" in str(e.value)
    assert host.calls == []


def test_an_exhausted_weekly_frame_refuses_from_its_top_level_reset():
    # A rejected frame can have no unifiedWindows; its own status and type still refuse the new seat.
    record = {'execution_id': 'cc-x', 'last_rate_limit_info': {'status': 'rejected', 'rateLimitType': 'seven_day',
                                                               'resetsAt': RESET}}
    host = Host()
    with pytest.raises(B.SeatError) as e:
        guard(host, records=[record])
    assert e.value.exit_code == B.EXIT_QUOTA and 'seven_day' in str(e.value) and host.calls == []


def test_a_follow_up_warning_never_refuses():
    host, lines = Host(), []
    result = guard(host, records=[frame(.99)], follow_up=True, out=lines.append)
    assert result["busy_seats"] == 0 and host.calls == []
    assert any("never refused for quota" in line for line in lines)


def test_overage_still_refuses():
    host = Host()
    with pytest.raises(B.SeatError, match="overage"):
        guard(host, records=[frame(overage=True)])
    assert host.calls == []


WEEKLY = {"utilization": .40, "resetsAt": RESET + 86400}


def weekly_frame(windows, *, status="allowed", type_="seven_day"):
    return {"execution_id": "cc-x", "last_rate_limit_cursor": "x:1", "last_rate_limit_info": {
        "status": status, "rateLimitType": type_, "resetsAt": RESET + 86400, "unifiedWindows": windows}}


@pytest.mark.parametrize("windows", [
    {"seven_day": WEEKLY},                                                           # (a) only the weekly window
    {"seven_day_opus": None, "seven_day": WEEKLY},                                   # (b) null
    {"seven_day_opus": {}, "seven_day": WEEKLY},                                     # (b) empty
    {"seven_day_opus": {"utilization": None, "resetsAt": None}, "seven_day": WEEKLY},  # (b) empty figures
    {"seven_day_opus": {"utilization": "0.99", "resetsAt": "soon"}, "seven_day": WEEKLY},  # (c) not numbers
    {"seven_day_opus": {"utilization": .99, "resetsAt": NOW - 30 * 86400}, "seven_day": WEEKLY},  # (c) reset past
])
def test_without_a_live_secondary_figure_a_new_seat_starts_on_the_weekly_window(windows):
    host, lines = Host(), []
    result = guard(host, records=[weekly_frame(windows)], out=lines.append)
    assert result["busy_seats"] == 0 and host.calls == []
    assert "seven-day 40%" in lines[0] and "five-hour" not in lines[0]


@pytest.mark.parametrize("unified", ["seven_day", [{"utilization": .99}], 7])
def test_a_reshaped_window_map_reads_as_no_windows_never_a_crash(unified):
    host, lines = Host(), []
    guard(host, records=[weekly_frame(unified)], out=lines.append)
    assert host.calls == [] and "no utilization windows in the frame" in lines[0]


@pytest.mark.parametrize("type_", ["seven_day", "weekly_all", None])
def test_a_weekly_or_unknown_exhaustion_refuses_a_new_seat_but_never_arms(type_):
    host = Host()
    with pytest.raises(B.SeatError) as e:
        guard(host, records=[weekly_frame({"seven_day": WEEKLY}, status="rejected", type_=type_)])
    assert e.value.exit_code == B.EXIT_QUOTA and "exhausted" in str(e.value) and host.calls == []


# ---------------------------------------------------------------- the halt text

def test_a_weekly_halt_keeps_the_plain_no_automatic_action_line():
    text = oc_claude.quota_halt_text({"execution_id": "cc-x"},
                                     {"rate_limit_type": "seven_day", "resets_at": RESET})
    assert "Nothing resumes it automatically." in text
    assert "oc.sh claude follow-up cc-x --prompt" in text


def test_a_retired_five_hour_halt_gets_no_manager_coordination_line():
    text = oc_claude.quota_halt_text({"execution_id": "cc-x"},
                                     {"rate_limit_type": "five_hour", "resets_at": RESET})
    assert "Nothing resumes it automatically." in text
    assert "Manager coordinates five-hour recovery" not in text
