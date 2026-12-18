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


def test_paid_embedding_failure_is_an_ingest_failure_after_keyword_progress(ingest_env, monkeypatch):
    args, cfg = ingest_env
    args.no_embed = False
    from test_mem_embed import FakeClient, add
    add(args.store)
    class Unavailable(FakeClient):
        def embed(self, pages, **kwargs):
            if pages[0][0].startswith("A synthetic"):
                return super().embed(pages, **kwargs)
            raise embed.EmbeddingError("503", status=503)
    monkeypatch.setattr(embed, "make_client", lambda *args: Unavailable())
    ordinary_lazy = oc_mem.lazy
    monkeypatch.setattr(oc_mem, "lazy", lambda module, name:
        embed.embed_pending if (module, name) == ("embed", "embed_pending")
        else ordinary_lazy(module, name))
    assert oc_mem.cmd_ingest(args, cfg) == oc_mem.INGEST_FAILED
    record = last_log(cfg)
    assert record["levels"]["1"]["documents"] == 1
    assert record["levels"]["2"]["documents"] == 1
    assert record["embed"]["exit_code"] == 1
    assert record["embed"]["remaining_selected"] == 2
    assert record["exit_code"] == oc_mem.INGEST_FAILED


def test_ingest_default_levels_do_not_require_unbuilt_levels(ingest_env, monkeypatch):
    args, cfg = ingest_env
    args.levels = None
    monkeypatch.setattr(oc_mem, "lazy", lambda *names: None)
    assert oc_mem.cmd_ingest(args, cfg) == oc_mem.INGEST_SUCCESS
    record = last_log(cfg)
    assert record["exit_code"] == oc_mem.INGEST_SUCCESS
    assert record["missing_levels"] == [2, 3, 4, 5]


def test_ingest_unit_lock_skip_neither_publishes_nor_clears_a_fault(tmp_path):
    """WO-4: systemd accepts only the lock skip; ExecStopPost leaves fault history untouched."""
    import oc_engine
    from engine import identity
    from engine.state import schema as state_schema
    from engine.store import Store
    from engine.supervision import schema as supervision_schema

    unit = Path(__file__).parent / "systemd/oc-mem-ingest.service"
    success_codes = next(line.split("=", 1)[1] for line in unit.read_text().splitlines()
                         if line.startswith("SuccessExitStatus="))
    assert success_codes.split() == [str(oc_mem.INGEST_LOCK_HELD)]
    assert str(oc_mem.INGEST_FAILED) not in success_codes.split()
    cgroup = tmp_path / "cgroup"
    cgroup.write_text("0::/system.slice/oc-mem-ingest.service\n")
    namespace = tmp_path / "cgroup-namespace"
    namespace.symlink_to(identity.INIT_CGROUP_NS)

    with Store.memory() as private:
        state_schema.ensure(private)
        supervision_schema.ensure(private)

        def stopped(result, code):
            return oc_engine.stopped(private, env={
                "SERVICE_RESULT": result, "EXIT_CODE": "exited", "EXIT_STATUS": str(code),
                "INVOCATION_ID": f"private-ingest-{result}-{code}",
            }, cgroup_file=cgroup, ns_link=namespace)

        before = list(private.db.iterdump())
        assert stopped("success", oc_mem.INGEST_LOCK_HELD)["action"] == "noop"
        assert list(private.db.iterdump()) == before
        # A real failure still opens a fault; a later lock skip must not clear it.
        assert stopped("exit-code", oc_mem.INGEST_FAILED)["action"] == "fault"
        fault_state = list(private.db.iterdump())
        assert fault_state != before
        assert stopped("success", oc_mem.INGEST_LOCK_HELD)["action"] == "noop"
        assert list(private.db.iterdump()) == fault_state
