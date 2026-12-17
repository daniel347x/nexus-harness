"""The conftest guard on the live engine store (to-do [ap:FK7VH3]; the 12-12 incident [ap:JI5TJ6]): no test opens the
account's live engine.sqlite3 by any path, URI or OC_ENGINE_DIR; the refusal comes before SQLite opens the file, it is
never a silent redirect, and a test that swallows it still fails. Nothing here opens the real live store: the real path
is only ever named to the audit event, and the real connections go to a stand-in under tmp_path."""
import os
from pathlib import Path
import sqlite3
import sys

import pytest

import conftest
from engine import store as stores
from engine.room import Room


def test_the_guard_names_the_live_store_as_the_store_module_does():
    assert conftest._LIVE_ENGINE_STORE == stores._canonical_live_path()
    assert conftest._LIVE_ENGINE_STORE.name == "engine.sqlite3"


@pytest.mark.parametrize("form", ["str", "bytes", "pathlike", "uri", "uri_read_only"])
def test_every_form_naming_the_real_live_store_is_refused_and_recorded(form):
    live = conftest._LIVE_ENGINE_STORE
    database = {"str": str(live), "bytes": os.fsencode(str(live)), "pathlike": live,
                "uri": live.as_uri(), "uri_read_only": f"{live.as_uri()}?mode=ro"}[form]
    before = len(conftest._LIVE_ENGINE_STORE_OPENS)
    with pytest.raises(conftest.LiveEngineStoreRefused, match="live_engine_store_refused_in_test"):
        sys.audit("sqlite3.connect", database)   # the event sqlite3.connect raises before it opens anything
    assert conftest._LIVE_ENGINE_STORE_OPENS[before:] == [(os.environ["PYTEST_CURRENT_TEST"], str(live))]
    del conftest._LIVE_ENGINE_STORE_OPENS[before:]   # acknowledged here, so this test's teardown passes


def test_with_oc_engine_dir_unset_the_engine_s_own_openers_are_refused_never_redirected(tmp_path, monkeypatch):
    """The incident's path: OC_ENGINE_DIR unset, so default_path() is the live store. A stand-in under tmp_path plays
    the live store (the guard's path, patched), so a broken guard could open nothing real."""
    state = tmp_path / "state"
    stand_in = state / "opencode-companion" / "engine" / "engine.sqlite3"
    stand_in.parent.mkdir(parents=True)
    stand_in.touch()   # an empty file is an empty SQLite database; Store.reader() wants an existing file
    monkeypatch.delenv("OC_ENGINE_DIR")
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    assert conftest._LIVE_ENGINE_STORE == stores._canonical_live_path()
    monkeypatch.setattr(conftest, "_LIVE_ENGINE_STORE", stand_in.resolve())
    assert stores.default_path() == stand_in
    before = len(conftest._LIVE_ENGINE_STORE_OPENS)
    with pytest.raises(conftest.LiveEngineStoreRefused):
        stores.Store.reader()   # read-only: Store.open()'s own live check does not cover it
    with pytest.raises(conftest.LiveEngineStoreRefused):
        stores.Store.open()   # passes the store's own check (it names the real account path), refused here
    with pytest.raises(conftest.LiveEngineStoreRefused):
        sqlite3.connect(stand_in)   # an ad-hoc connection
    with pytest.raises(conftest.LiveEngineStoreRefused):
        Room.open()   # the real Room reader reaches the same audit hook before SQLite opens it
    assert [path for _, path in conftest._LIVE_ENGINE_STORE_OPENS[before:]] == [str(stand_in.resolve())] * 4
    del conftest._LIVE_ENGINE_STORE_OPENS[before:]
    assert stand_in.stat().st_size == 0
    stand_in_files = {p.name for p in stand_in.parent.iterdir()}
    assert "engine.sqlite3" in stand_in_files
    assert stand_in_files <= {"engine.sqlite3", "engine.sqlite3.maintenance.lock"}
    assert not any(name.endswith(("-wal", "-shm")) for name in stand_in_files)   # no -wal, no -shm
    with stores.Store.open(tmp_path / "private" / "engine.sqlite3", create=True) as private:   # a private store opens as ever
        assert private.read("PRAGMA journal_mode")[0][0] == "wal"


def test_private_engine_directory_is_in_force():
    assert os.environ.get("OC_ENGINE_DIR")
    expected = Path(os.environ["OC_ENGINE_DIR"]) / stores.FILE_NAME
    assert stores.default_path() == expected
    assert expected.resolve() != stores._canonical_live_path()
    with stores.Store.open(create=True) as private:
        assert private.path.resolve() == expected.resolve()
    room = Room.open()
    try:
        assert room.store.path.resolve() == expected.resolve()
    finally:
        room.store.close()
    assert conftest._LIVE_ENGINE_STORE_OPENS == []


def test_a_swallowed_refusal_still_fails_the_test():
    before = len(conftest._LIVE_ENGINE_STORE_OPENS)
    try:
        sys.audit("sqlite3.connect", str(conftest._LIVE_ENGINE_STORE))
    except conftest.LiveEngineStoreRefused:
        pass   # what code under test does when it catches every error
    with pytest.raises(pytest.fail.Exception, match="tried to open the live engine store"):
        conftest._fail_on_live_engine_store_opens(before)   # what _no_live_engine_store_open runs at teardown
    assert conftest._LIVE_ENGINE_STORE_OPENS[before:] == []


def test_memory_and_private_databases_are_not_refused(tmp_path):
    for database, uri in ((":memory:", False), ("file::memory:?cache=shared", True),
                          (f"file:{tmp_path / 'm.db'}?mode=memory", True), (tmp_path / "private.sqlite3", False)):
        sqlite3.connect(database, uri=uri).close()
    assert conftest._LIVE_ENGINE_STORE_OPENS == []
