"""History reuses canonical telemetry membership within one run, never across captures."""
from types import SimpleNamespace
import sys

import oc_history as history


def test_program_membership_is_read_once_without_replacing_session_calculations(monkeypatch):
    reads, calculations, inventories = [], [], []
    current = {'revision': 1}

    class Inventory:
        con = None

        def __init__(self):
            inventories.append(self)

        def program(self, core):
            reads.append((self, core))
            return [{'revision': current['revision'], 'program': core}]

    def pane_session(inv, sid):
        calculations.append(sid)
        members = inv.program('[ap:ABC123]')
        # The real per-session calculation asks for earlier members; the unit
        # calculation also uses this same Inventory and canonical program reader.
        assert inv.program('[ap:ABC123]') is members
        return {'sid': sid, 'revision': members[0]['revision']}

    def pane_program(inv, core, use_cache, memo):
        assert use_cache is True
        return {'program': core, 'revision': inv.program(core)[0]['revision']}

    monkeypatch.setitem(sys.modules, 'oc_telemetry', SimpleNamespace(
        Inventory=Inventory, pane_session=pane_session, pane_program=pane_program,
        mark_live=lambda entry, now: {**entry, 'live_at': now}))
    monkeypatch.setattr(history, 'now_ms', lambda: 1234)
    metrics = history.Metrics()
    first = history.Telemetry(metrics)
    try:
        assert first.session('ses_one') == {'sid': 'ses_one', 'revision': 1, 'live_at': 1234}
        current['revision'] = 2
        assert first.session('ses_two') == {'sid': 'ses_two', 'revision': 1, 'live_at': 1234}
        assert first.program('ABC123') == {'program': '[ap:ABC123]', 'revision': 1}
        assert reads == [(inventories[0], '[ap:ABC123]')]
        assert calculations == ['ses_one', 'ses_two']
        assert not metrics.telemetry_errors
    finally:
        first.close()

    second = history.Telemetry(history.Metrics())
    try:
        assert second.session('ses_three') == {'sid': 'ses_three', 'revision': 2, 'live_at': 1234}
        assert reads == [(inventories[0], '[ap:ABC123]'), (inventories[1], '[ap:ABC123]')]
    finally:
        second.close()


def test_program_failures_are_not_cached_or_converted_to_empty_membership(monkeypatch):
    reads = []

    class Inventory:
        con = None

        def program(self, core):
            reads.append(core)
            if len(reads) == 1:
                raise RuntimeError('Room membership is temporarily unavailable')
            return [{'sid': 'ses_one'}]

    monkeypatch.setitem(sys.modules, 'oc_telemetry', SimpleNamespace(
        Inventory=Inventory,
        pane_session=lambda inv, sid: {'sid': inv.program('[ap:ABC123]')[0]['sid']},
        mark_live=lambda entry, now: entry))
    metrics = history.Metrics()
    telemetry = history.Telemetry(metrics)
    try:
        assert telemetry.session('ses_one') is None
        assert metrics.telemetry_errors == [
            {'key': 'ses_one', 'error': 'Room membership is temporarily unavailable'}]
        assert telemetry.session('ses_one') == {'sid': 'ses_one'}
        assert reads == ['[ap:ABC123]', '[ap:ABC123]']
    finally:
        telemetry.close()
