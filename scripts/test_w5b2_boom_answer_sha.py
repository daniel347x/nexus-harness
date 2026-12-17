"""W5-B.2: real indexed answer metadata, off-lock verified content, and no engine-down disk fallback."""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import engine.prog.boom as B
from engine.prog import ensure
from engine.room import Room
from engine.store import FILE_NAME, Store, StoreError
import oc_view_cache as C
import oc_view_run as R

U = "12345678-1234-4000-8000-123456789abc"
H = "[ap:W5B002]"
V = "12345679-1234-4000-8000-123456789abc"


@pytest.fixture
def answer_lab(tmp_path, monkeypatch):
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "engine"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(C, "ROOT", tmp_path / "answers")
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "transcription-pane"))
    store = Store.open(tmp_path / "engine" / FILE_NAME, create=True)
    ensure(store)
    boom = B.Boom(store)
    boom.mark_migrated(at=100)
    boom.register_program(U, H, aliases=["the alias"])
    cache = C.Cache(U)
    yield SimpleNamespace(store=store, boom=boom, cache=cache, root=C.ROOT, room=Room(store), tmp=tmp_path)
    store.close()


def publish(lab, *, run="published", record="record", key="question", standing=False, uuid=U, handle=H):
    lab.boom.claim_run(program_uuid=uuid, program=handle, account_key=key, is_standing=standing,
                       record_id=record, run_id=run, mode="summary" if standing else "tools", kind="full",
                       hint=None if standing else "Why?", config_model="model", config_effort="high",
                       config_policy="policy", now=100)
    cache = C.Cache(uuid, root=lab.root)
    body_path, body_sha256 = cache.write_body_blob(run, "The verified answer.\n")
    cut_path, cut_sha256 = cache.write_cut_blob(run, {"nodes": {"one": "sha"}})
    if not standing:
        answer = "The verified answer.\n"
        digest = hashlib.sha256(answer.encode()).hexdigest()
        cache.save_question({"runId": record or run, "question": "Why?", "answer": answer,
                             "sha256": digest, "answerSha256": digest, "answer_sha256": digest})
    lab.boom.publish_account(run, body_path=body_path, body_sha256=body_sha256, cut_path=cut_path,
                             cut_sha256=cut_sha256, record_id=record, now=101)
    return B.Boom.read_account_meta(lab.store, uuid, run)


def patch_row(lab, table, key, value, **updates):
    with lab.store.write("prog") as tx:
        tx.execute(f"UPDATE {table} SET " + ", ".join(f"{name} = ?" for name in updates) + f" WHERE {key} = ?",
                   (*updates.values(), value))


def test_w5b2_cache_alone_rejects_checksum_before_returning_json(tmp_path):
    """This also runs against the pre-fix Cache: it must fail there because that reader returned tampered JSON."""
    cache = C.Cache(U, root=tmp_path)
    cache.save_question({"runId": "record", "question": "Why?", "answer": "tampered", "sha256": "0" * 64})
    with pytest.raises(Exception) as caught:
        cache.load_question("record")
    assert caught.value.code == "question_sha_mismatch"


@pytest.mark.parametrize("corrupt", [False, True])
def test_w5b2_real_missing_or_corrupt_store_fails_closed(tmp_path, monkeypatch, corrupt):
    engine = tmp_path / "engine"
    monkeypatch.setenv("OC_ENGINE_DIR", str(engine))
    if corrupt:
        engine.mkdir()
        (engine / FILE_NAME).write_bytes(b"not a SQLite database")
    monkeypatch.setattr(C, "find_question", lambda *a, **k: pytest.fail("no disk fallback"))
    with pytest.raises(B.BoomAnswerError) as caught:
        R.show_answer("answer", root=tmp_path / "answers")
    assert caught.value.code == "store_unavailable"
