"""Capture receipts and source failure behavior, without live source discovery."""
import json
from pathlib import Path

import oc_history as history
import oc_history_settings


class EmptyRoom:
    def marks(self, **kwargs):
        return {'ok': True, 'error': None, 'items': [], 'has_more': False, 'next_cursor': None}

    # [ap:40QKKD] rev 5 §2.2/§6.5: Room.running_sessions and Room.stopped_sessions replace deleted open_sessions and parked_sessions.
    def running_sessions(self, **kwargs):
        return {'ok': True, 'error': None, 'items': [], 'has_more': False, 'next_cursor': None}

    def stopped_sessions(self, **kwargs):
        return {'ok': True, 'error': None, 'items': [], 'has_more': False, 'next_cursor': None}

    def purges_active(self, **kwargs):
        return {'ok': True, 'error': None, 'items': [], 'has_more': False, 'next_cursor': None}


class EmptyOpenCode:
    def oc_sessions(self):
        return []


def test_capture_publishes_only_its_receipt_not_images_or_sweep_state(tmp_path):
    settings = oc_history_settings.load()
    projects = tmp_path / 'projects'
    projects.mkdir()
    con = history.open_archive(settings.archive_path)
    try:
        source = history.Sources(projects, room=EmptyRoom(), opencode=EmptyOpenCode())
        result = history.capture(con, settings, sources=source)
        assert result['archived'] == 0 and result['failed'] == 0
        assert result['unresolved'] == []
        receipt = json.loads(history.meta_get(con, 'last_capture'))
        assert receipt['state'] == 'ok'
        assert history.meta_get(con, 'last_capture_at') is not None
        assert history.meta_get(con, 'last_sweep_at') is None
        assert history.meta_get(con, 'last_export_at') is None
        assert not Path(settings.export_dir).exists()
        assert not Path(settings.originals_dir).exists()
    finally:
        con.close()


def test_unreadable_native_inventory_remains_a_failure(tmp_path):
    class UnreadableOpenCode:
        def oc_sessions(self):
            raise OSError('native inventory is unavailable')

    settings = oc_history_settings.load()
    projects = tmp_path / 'projects'
    projects.mkdir()
    source = history.Sources(projects, room=EmptyRoom(), opencode=UnreadableOpenCode())
    con = history.open_archive(settings.archive_path)
    try:
        result = history.capture(con, settings, sources=source)
        assert result['failed'] == 1 and result['state'] == 'failed'
        assert result['failures'][0]['reason'] == 'native inventory is unavailable'
        assert 'gone' not in result
        assert json.loads(history.meta_get(con, 'last_capture'))['failed'] == 1
    finally:
        con.close()
