"""B1–B4: the independent 🔖 shape only, no routes, trimming or Cards."""
import scratch_settings
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts'))
from bookmarks import Bookmarks
from oc_history_settings import load
from oc_pins import SessionPins
from showcase import Showcase


@pytest.fixture
def settings(tmp_path, monkeypatch):
    config = tmp_path / 'history.json'
    config.write_text(json.dumps({key: str(tmp_path / value) for key, value in (
        ('library_dir', 'library'), ('lock_dir', 'locks'),
        ('archive_path', 'archive.sqlite3'), ('export_dir', 'exports'))}))
    monkeypatch.setenv('OC_SESSION_HISTORY_CONFIG', str(config))
    return load()


def test_b1_file_lock_payload_and_idempotence(settings):
    store = Bookmarks(clock=lambda: 12.5)
    assert store.path == Path(settings.mark_path('bookmarks'))
    assert store.lock_path == Path(settings.mark_lock('bookmarks'))
    assert store.all() == {} and store.get('program:ABC123') is None
    store.set('program:ABC123')
    store.clock = lambda: 99
    before = store.path.read_bytes()
    store.set('program:ABC123')
    assert store.path.read_bytes() == before
    assert json.loads(before) == {'schemaVersion': 1, 'bookmarks': {'program:ABC123': {'pinned_at': 12.5}}}
    assert not list(Path(settings.library_dir).rglob('*.lock'))
    assert Bookmarks(Path(settings.library_dir) / 'other.json').lock_path == store.lock_path


@pytest.mark.parametrize('key', [None, '', 'ABC123', 'program:abc123', 'program:TOOLONG',
                               'session:opencode:ses_1234', 'program:ABC12!'])
def test_b2_only_program_keys(settings, key):
    store = Bookmarks()
    with pytest.raises(ValueError):
        store.set(key)
    with pytest.raises(ValueError):
        store.get(key)
    assert not store.path.exists()


def test_b3_unset_deletes_outright(settings):
    store = Bookmarks(clock=lambda: 1)
    store.set('program:ABC123')
    store.set('program:ABC123', False)
    assert json.loads(store.path.read_text()) == {'schemaVersion': 1, 'bookmarks': {}}
    store.clock = lambda: 2
    store.set('program:ABC123')
    assert store.get('program:ABC123') == {'pinned_at': 2}


def test_b4_stars_and_showcase_are_byte_identical(settings):
    stars, showcase, bookmarks = SessionPins(), Showcase(), Bookmarks()
    stars.set('program:STAR01')
    showcase.set('program:SHOW01')
    before = stars.path.read_bytes(), showcase.path.read_bytes()
    bookmarks.set('program:BOOK01')
    bookmarks.set('program:BOOK01', False)
    assert (stars.path.read_bytes(), showcase.path.read_bytes()) == before
