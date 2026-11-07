"""Offline only: the duration parser and the refusal path; nothing sleeps."""
import pytest

import oc_timer


@pytest.mark.parametrize("text,seconds", [
    ("90", 90), ("90s", 90), ("30m", 1800), ("1h", 3600), ("1h30m", 5400), ("1h0m30s", 3630),
    ("2h", 7200), (" 5S ", 5), ("120m", 7200),
])
def test_parse_duration_accepts(text, seconds):
    assert oc_timer.parse_duration(text) == seconds


@pytest.mark.parametrize("text", ["", "abc", "1d", "30 m", "m", "1.5h", "-5", "0", "0s", "30m1h"])
def test_parse_duration_rejects(text):
    with pytest.raises(ValueError):
        oc_timer.parse_duration(text)


@pytest.mark.parametrize("text", ["2h1s", "3h", "121m", "7201"])
def test_parse_duration_refuses_over_ceiling(text):
    with pytest.raises(ValueError, match="re-arm"):
        oc_timer.parse_duration(text)


def test_main_refuses_without_sleeping(monkeypatch, capsys):
    monkeypatch.setattr(oc_timer.time, "sleep", lambda s: pytest.fail("slept"))
    assert oc_timer.main(["3h"]) == 2
    assert "2-hour" in capsys.readouterr().err


def test_main_prints_one_line(monkeypatch, capsys):
    slept = []
    monkeypatch.setattr(oc_timer.time, "sleep", slept.append)
    assert oc_timer.main(["1h30m", "--label", "MCI check"]) == 0
    out = capsys.readouterr().out.strip().splitlines()
    assert slept == [5400] and len(out) == 1
    assert out[0].startswith("⏰ timer 1h30m elapsed · MCI check · ")


def test_watch_registers_inside_actual_timer_and_publishes_wake(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(oc_timer, 'coverage_call', lambda action, **kw: calls.append((action, kw)) or {'registered': True})
    monkeypatch.setattr(oc_timer.time, 'time', lambda: 1000)
    monkeypatch.setattr(oc_timer.time, 'sleep', lambda s: calls.append(('sleep', s)))
    assert oc_timer.main(['10m', '--watch', '--session', '300-a', '--page', '[ap:PAGE]']) == 0
    assert [c[0] for c in calls] == ['arm', 'sleep', 'wake']
    assert calls[0][1]['next_wake_at'] == 1600 and calls[0][1]['last_check_at'] == 1000
    assert calls[0][1]['timer']['witness']


def test_primary_check_in_is_opt_in_not_label_magic(monkeypatch, capsys):
    monkeypatch.setattr(oc_timer.time, 'sleep', lambda s: None)
    monkeypatch.setattr(oc_timer, 'coverage_instruction', lambda: 'Coverage instruction: current truth')
    assert oc_timer.main(['45m', '--label', 'program check-in']) == 0
    assert 'Coverage instruction' not in capsys.readouterr().out
    assert oc_timer.main(['45m', '--check-in']) == 0
    assert 'Coverage instruction: current truth' in capsys.readouterr().out


@pytest.mark.parametrize('covering,phrase', [(True, 'stop ONLY your own'), (False, 'check programs')])
def test_check_in_instruction_follows_coverage(monkeypatch, covering, phrase):
    import oc_managers
    async def state():
        return {'watch': {'covering': covering, 'health': 'covering' if covering else 'overdue'}}
    monkeypatch.setattr(oc_managers, 'manager_state', state)
    assert phrase in oc_timer.coverage_instruction()


def test_stand_down_or_ack_does_not_sleep_or_signal(monkeypatch):
    calls = []
    monkeypatch.setattr(oc_timer.time, 'sleep', lambda s: pytest.fail('slept'))
    monkeypatch.setattr(oc_timer, 'coverage_call', lambda action, **kw: calls.append((action, kw)) or
                        {'registered': True, 'acknowledged': True})
    assert oc_timer.main(['--watch-stop', '--session', '300-a', '--page', '[ap:PAGE]']) == 0
    assert oc_timer.main(['--coverage-ack', '4']) == 0
    assert [c[0] for c in calls] == ['stop', 'ack']
