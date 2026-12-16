"""The ingest owner's exit contract, using only private tmp_path state and index."""
from argparse import Namespace
import fcntl
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_mem
from memory import embed, l1_history, spaces, store


@pytest.fixture
def ingest_env(tmp_path, monkeypatch):
    cfg = {
        "state_dir": str(tmp_path / "state"),
        "cache_dir": str(tmp_path / "cache"),
        "index_path": str(tmp_path / "index.sqlite3"),
        "l6_docks": [],
    }
    db = store.open_index(cfg["index_path"])
    args = Namespace(store=db, levels=[1, 2], l6_dock=[], no_embed=True)
    monkeypatch.setattr(l1_history, "ingest", lambda args, cfg: {"documents": 1})
    monkeypatch.setattr(oc_mem, "lazy", lambda *names: lambda args, cfg: {"documents": 1})
    monkeypatch.setattr(embed, "observe_documents", lambda *args, **kwargs: None)
    monkeypatch.setattr(spaces, "configured_space", lambda cfg: None)
    yield args, cfg
    db.close()


def last_log(cfg):
    return json.loads((Path(cfg["state_dir"]) / "ingest.log").read_text().splitlines()[-1])


def test_ingest_lock_held_declares_and_logs_its_code(ingest_env):
    args, cfg = ingest_env
    state = Path(cfg["state_dir"])
    state.mkdir()
    with (state / "ingest.lock").open("a") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert oc_mem.cmd_ingest(args, cfg) == oc_mem.INGEST_LOCK_HELD
    record = last_log(cfg)
    assert record["exit_code"] == oc_mem.INGEST_LOCK_HELD
    assert record["skipped"] is True
    assert record["levels"] == {}


def test_ingest_explicit_unbuilt_only_declares_and_logs_its_code(ingest_env, monkeypatch):
    args, cfg = ingest_env
    monkeypatch.setattr(oc_mem, "lazy", lambda *names: None)
    assert oc_mem.cmd_ingest(args, cfg) == oc_mem.INGEST_UNBUILT_ONLY
    record = last_log(cfg)
    assert record["exit_code"] == oc_mem.INGEST_UNBUILT_ONLY
    assert record["levels"]["1"] == {"documents": 1}
    assert record["missing_levels"] == [2]


@pytest.mark.parametrize("raises", [False, True], ids=["nonzero-level", "errored-level"])
def test_ingest_failure_wins_over_unbuilt_levels(ingest_env, monkeypatch, raises):
    args, cfg = ingest_env
    args.levels = [2, 4]

    def failing_level(args, cfg):
        if raises:
            raise RuntimeError("Fixture reader failure")
        return 9

    monkeypatch.setattr(
        oc_mem, "lazy",
        lambda module, name: failing_level if module == "l2_sessions" else None,
    )
    assert oc_mem.cmd_ingest(args, cfg) == oc_mem.INGEST_FAILED
    record = last_log(cfg)
    assert record["exit_code"] == oc_mem.INGEST_FAILED
    assert record["missing_levels"] == [4]
    if raises:
        assert record["levels"]["2"]["error"] == "RuntimeError: Fixture reader failure"
    else:
        assert record["levels"]["2"]["exit_code"] == 9


def test_ingest_success_declares_and_logs_its_code(ingest_env):
    args, cfg = ingest_env
    assert oc_mem.cmd_ingest(args, cfg) == oc_mem.INGEST_SUCCESS
    record = last_log(cfg)
    assert record["exit_code"] == oc_mem.INGEST_SUCCESS
    assert record["missing_levels"] == []
    assert set(record["levels"]) == {"1", "2"}


def test_ingest_default_levels_do_not_require_unbuilt_levels(ingest_env, monkeypatch):
    args, cfg = ingest_env
    args.levels = None
    monkeypatch.setattr(oc_mem, "lazy", lambda *names: None)
    assert oc_mem.cmd_ingest(args, cfg) == oc_mem.INGEST_SUCCESS
    record = last_log(cfg)
    assert record["exit_code"] == oc_mem.INGEST_SUCCESS
    assert record["missing_levels"] == [2, 3, 4, 5]
