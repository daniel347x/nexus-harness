"""The record verbs use Program Core's API and the existing prose flag reader."""
import json
from types import SimpleNamespace

import pytest

import oc_meta
from oc_meta import open_meta as real_open_meta
from engine.meta import records
from engine.store import Store, StoreError
from test_engine_records import typed


@pytest.fixture
def cli(monkeypatch):
    with Store.memory() as store:
        records.ensure(store)
        with store.write("meta") as tx:
            records.put(tx, [typed(), typed("[ap:OTHER]", "unknown")])
        opened = []
        def open_meta(**kw):
            opened.append(kw.get("write", False))
            return SimpleNamespace(store=store)
        monkeypatch.setattr(oc_meta, "open_meta", open_meta)
        yield store, opened


@pytest.mark.parametrize("argv", [["kind", "record", "--json"], ["--json", "kind", "[AP:record]"]])
def test_kind_json_is_the_stored_row(cli, capsys, argv):
    store, opened = cli
    assert oc_meta.main(argv) == 0
    assert json.loads(capsys.readouterr().out) == records.record(store, "record")
    assert opened == [False]


def test_kinds_and_global_unknown_list(cli, capsys):
    assert oc_meta.main(["kinds", "program", "--json"]) == 0
    assert len(json.loads(capsys.readouterr().out)) == 2
    assert oc_meta.main(["kinds", "--unknown", "--json"]) == 0
    assert [r["ap"] for r in json.loads(capsys.readouterr().out)] == ["[ap:OTHER]"]
    assert oc_meta.main(["kind", "absent", "--json"]) == 4
    assert json.loads(capsys.readouterr().out) is None


def test_retype_uses_the_shared_file_twin_and_persists_history(cli, tmp_path, capsys):
    why = tmp_path / "why.txt"
    text = "The reviewed words include $HOME, `code` and an apostrophe's literal text."
    why.write_text(text, encoding="utf-8")
    assert oc_meta.main(["retype", "record", "verdict", "--by", "Conductor", "--why-file", str(why), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["kind"] == "verdict"
    store, opened = cli
    assert opened == [True]
    # The history read still goes through its owner in tests.
    assert store.read("SELECT why FROM meta_retypes")[0]["why"] == text


def test_read_falls_back_when_store_is_unreadable_but_writer_never_claims_memory_success(monkeypatch):
    from engine.meta import Meta
    def cannot_open(*a, **k):
        raise StoreError("store unreadable")
    monkeypatch.setattr(Store, "reader", cannot_open)
    monkeypatch.setattr(Store, "open", cannot_open)
    read = real_open_meta()
    assert isinstance(read, Meta) and read.store.path is None
    read.store.close()
    with pytest.raises(StoreError, match="unreadable"):
        real_open_meta(write=True)
