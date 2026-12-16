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


def test_w5b2_step_two_upgrades_existing_v1_and_queries_use_both_indexes(tmp_path):
    with Store.open(tmp_path / FILE_NAME, create=True) as store:
        assert store.schema(B.SCHEMA_NAME, [B.BOOM_DDL]) == 1
        assert B.Boom.ensure(store) == 2
        assert B.Boom.ensure(store) == 2
        for column, index in (("record_id", "prog_boom_accounts_record_id"),
                              ("published_run_id", "prog_boom_accounts_published_run")):
            plan = store.read(f"EXPLAIN QUERY PLAN SELECT * FROM prog_boom_accounts INDEXED BY {index} "
                              f"WHERE program_uuid = ? AND {column} = ?", (U, "answer"))
            assert any(index in row["detail"] and "SEARCH" in row["detail"] for row in plan)
        assert store.read("SELECT version FROM engine_schema WHERE name = ?", (B.SCHEMA_NAME,))[0][0] == 2


@pytest.mark.parametrize("program", [H, H.lower(), U, U[:8], "the alias", None])
@pytest.mark.parametrize("key", ["record", "published"])
def test_w5b2_record_and_published_keys_resolve_locally(answer_lab, program, key, monkeypatch):
    lab = answer_lab
    publish(lab)
    monkeypatch.setattr(Path, "read_bytes", lambda *args: pytest.fail("metadata must not read disk"))
    with lab.store.read_snapshot() as snapshot:
        meta = B.Boom.read_account_meta(snapshot, program, key)
    assert meta["program_uuid"] == U and meta["account_key"] == "question"
    assert meta["effective_record_id"] == "record"


def test_w5b2_null_record_uses_published_run_and_its_effective_record(answer_lab):
    lab = answer_lab
    publish(lab)
    patch_row(lab, "prog_boom_accounts", "account_key", "question", record_id=None)
    meta = B.Boom.read_account_meta(lab.store, H, "published")
    assert meta["record_id"] is None and meta["effective_record_id"] == "record"
    assert B.Boom.verify_and_load_answer(meta)["record"]["runId"] == "record"


@pytest.mark.parametrize("prefix", [U[:13], U.replace("-", "")[:12]])
def test_w5b2_long_uuid_prefixes_resolve_registered_programs(answer_lab, prefix):
    publish(answer_lab)
    assert B.Boom.read_account_meta(answer_lab.store, prefix, "published")["program_uuid"] == U


def test_w5b2_actual_lookup_plan_uses_both_partial_indexes(answer_lab, monkeypatch):
    lab = answer_lab
    publish(lab)
    original = lab.store.read
    lookups = []
    def read(sql, args=()):
        if "UNION" in sql and "prog_boom_accounts" in sql:
            lookups.append((sql, args))
        return original(sql, args)
    monkeypatch.setattr(lab.store, "read", read)
    assert B.Boom.read_account_meta(lab.store, H, "published")["effective_record_id"] == "record"
    assert len(lookups) == 1
    plan = original("EXPLAIN QUERY PLAN " + lookups[0][0], lookups[0][1])
    details = "\n".join(row["detail"] for row in plan)
    assert "prog_boom_accounts_record_id" in details and "prog_boom_accounts_published_run" in details
    assert "SCAN prog_boom_accounts" not in details


@pytest.mark.parametrize("reclaimed", [False, True])
def test_w5b2_run_fallback_uses_retained_record_id(answer_lab, reclaimed):
    lab = answer_lab
    publish(lab)
    patch_row(lab, "prog_boom_accounts", "account_key", "question", published_run_id=None)
    if reclaimed:
        with lab.store.write("prog") as tx:
            tx.execute("DELETE FROM prog_boom_accounts WHERE program_uuid = ?", (U,))
    meta = B.Boom.read_account_meta(lab.store, H, "published")
    assert meta["effective_record_id"] == "record"
    assert (meta["account_row"] is None) == reclaimed
    assert lab.room.boom_answer(H, "published")["data"]["record"]["answer"] == "The verified answer.\n"


@pytest.mark.parametrize("global_lookup", [False, True])
def test_w5b2_distinct_accounts_are_ambiguous(answer_lab, global_lookup):
    lab = answer_lab
    publish(lab)
    if global_lookup:
        lab.boom.register_program(V, "[ap:W5B003]")
    publish(lab, key="second", run="second-run", record="record",
            uuid=V if global_lookup else U, handle="[ap:W5B003]" if global_lookup else H)
    result = lab.room.boom_answer(None if global_lookup else H, "record")
    assert not result["ok"] and result["error"]["code"] == "ambiguous_boom_answer_key"


def test_w5b2_miss_and_unmigrated_errors_are_typed(answer_lab):
    lab = answer_lab
    assert lab.room.boom_answer(H, "absent")["error"]["code"] == "boom_answer_not_found"
    with lab.store.write("prog") as tx:
        tx.execute("DELETE FROM prog_boom_meta")
    assert lab.room.boom_answer(H, "absent")["error"]["code"] == "boom_not_migrated"
    with pytest.raises(B.BoomNotMigrated) as caught:
        B.Boom.read_account_meta(lab.store, H, "absent")
    assert caught.value.code == "boom_not_migrated"


@pytest.mark.parametrize("failure", [StoreError("unreadable store"), __import__("sqlite3").OperationalError("bad store")])
def test_w5b2_room_store_failure_is_not_a_missing_answer(answer_lab, monkeypatch, failure):
    @contextmanager
    def unavailable():
        raise failure
        yield
    monkeypatch.setattr(answer_lab.store, "read_snapshot", unavailable)
    result = answer_lab.room.boom_answer(H, "answer")
    assert not result["ok"] and result["error"]["code"] == "store_unavailable"


@pytest.mark.parametrize("standing", [False, True])
def test_w5b2_room_verifies_content_after_snapshot_and_lock_release(answer_lab, monkeypatch, standing):
    lab = answer_lab
    meta = publish(lab, standing=standing)
    original = Path.read_bytes
    opens = []

    def off_lock(path):
        assert lab.store._read_tx is None and not lab.store._lock._is_owned()
        opens.append(str(path))
        return original(path)

    monkeypatch.setattr(Path, "read_bytes", off_lock)
    result = lab.room.boom_answer(H, "published")
    assert result["ok"]
    if standing:
        assert result["data"]["body"] == "The verified answer.\n"
        assert result["data"]["cut"] == {"nodes": {"one": "sha"}}
        assert meta["body_path"] in opens and meta["cut_path"] in opens
    else:
        assert result["data"]["record"]["answer"] == "The verified answer.\n"
        assert str(lab.cache.question_path("record")) in opens


@pytest.mark.parametrize("blob", ["body", "cut"])
@pytest.mark.parametrize("fault,code", [("missing", "blob_missing"), ("tampered", "blob_corrupt"),
                                       ("unreadable", "blob_corrupt")])
def test_w5b2_standing_blob_failures_never_return_ready(answer_lab, monkeypatch, blob, fault, code):
    lab = answer_lab
    meta = publish(lab, standing=True, key="standing")
    path = Path(meta[blob + "_path"])
    if fault == "missing":
        path.unlink()
    elif fault == "tampered":
        path.write_text("tampered", encoding="utf-8")
    else:
        original = Path.read_bytes
        def unreadable(candidate):
            if candidate == path:
                raise PermissionError("unreadable blob")
            return original(candidate)
        monkeypatch.setattr(Path, "read_bytes", unreadable)
    result = lab.room.boom_answer(H, "published")
    assert not result["ok"] and result["data"] is None and result["error"]["code"] == code
    with pytest.raises(B.BoomAnswerError) as caught:
        B.Boom.read_account_entry(lab.store, U, "standing")
    assert caught.value.code == code
    with pytest.raises(B.BoomAnswerError):
        R._entry(lab.cache, "standing")


@pytest.mark.parametrize("blob,raw", [("body", b"\xff"), ("cut", b"[]"), ("cut", b"{")])
def test_w5b2_matching_hash_does_not_admit_malformed_content(answer_lab, blob, raw):
    lab = answer_lab
    meta = publish(lab, standing=True, key="standing")
    Path(meta[blob + "_path"]).write_bytes(raw)
    patch_row(lab, "prog_boom_accounts", "account_key", "standing",
              **{blob + "_sha256": hashlib.sha256(raw).hexdigest()})
    assert lab.room.boom_answer(H, "published")["error"]["code"] == "blob_corrupt"


def test_w5b2_program_body_read_also_verifies_cut(answer_lab):
    lab = answer_lab
    meta = publish(lab, standing=True, key="standing")
    Path(meta["cut_path"]).unlink()
    result = lab.room.boom(H, body=True)
    assert not result["ok"] and result["error"]["code"] == "blob_missing"


@pytest.mark.parametrize("field", ["sha256", "answerSha256", "answer_sha256"])
def test_w5b2_question_checksum_mismatches_fail_in_all_shared_readers(answer_lab, field):
    lab = answer_lab
    publish(lab)
    path = lab.cache.question_path("record")
    record = json.loads(path.read_text())
    record[field] = "0" * 64
    path.write_text(json.dumps(record), encoding="utf-8")
    result = lab.room.boom_answer(H, "published")
    assert result["error"]["code"] == "question_sha_mismatch"
    with pytest.raises(B.BoomAnswerError) as caught:
        lab.cache.load_question("record")
    assert caught.value.code == "question_sha_mismatch"
    with pytest.raises(B.BoomAnswerError):
        lab.cache.questions()
    history = lab.room.boom(H, include_questions=True)["data"]["questions"]
    assert history[0]["error"] == "checksum_mismatch"


@pytest.mark.parametrize("fault,code", [("missing", "blob_missing"), ("json", "blob_corrupt"),
                                       ("shape", "blob_corrupt"), ("fields", "blob_corrupt")])
def test_w5b2_question_missing_or_corrupt_json_fails_closed(answer_lab, fault, code):
    lab = answer_lab
    publish(lab)
    path = lab.cache.question_path("record")
    if fault == "missing":
        path.unlink()
    else:
        path.write_text({"json": "{", "shape": "[]", "fields": '{"answer": "missing fields"}'}[fault])
    result = lab.room.boom_answer(H, "published")
    assert not result["ok"] and result["error"]["code"] == code


def test_w5b2_legacy_question_without_checksum_is_still_valid(answer_lab):
    lab = answer_lab
    publish(lab)
    record = {"runId": "record", "question": "Legacy?", "answer": "Legacy answer", "sha256": "",
              "answerSha256": None}
    lab.cache.save_question(record)
    assert lab.room.boom_answer(H, "published")["data"]["record"]["answer"] == "Legacy answer"


def test_w5b2_cache_alone_rejects_checksum_before_returning_json(tmp_path):
    """This also runs against the pre-fix Cache: it must fail there because that reader returned tampered JSON."""
    cache = C.Cache(U, root=tmp_path)
    cache.save_question({"runId": "record", "question": "Why?", "answer": "tampered", "sha256": "0" * 64})
    with pytest.raises(Exception) as caught:
        cache.load_question("record")
    assert caught.value.code == "question_sha_mismatch"


def test_w5b2_cli_entry_alone_rejects_damaged_body(answer_lab):
    """No new read helper is used to set up this pre-fix-sensitive LG-186 regression."""
    lab = answer_lab
    lab.boom.claim_run(program_uuid=U, program=H, account_key="standing", is_standing=True, run_id="damaged",
                       mode="summary", kind="full", config_model="model", config_effort="high",
                       config_policy="policy")
    path, digest = lab.cache.write_body_blob("damaged", "verified")
    lab.boom.publish_account("damaged", body_path=path, body_sha256=digest)
    Path(path).write_text("tampered", encoding="utf-8")
    with pytest.raises(Exception) as caught:
        R._entry(lab.cache, "standing")
    assert caught.value.code == "blob_corrupt"


def test_w5b2_sql_read_helpers_keep_gate_and_recovery_semantics(answer_lab):
    lab = answer_lab
    publish(lab)
    assert B.Boom.account_published_run(lab.store, U, "question") == "published"
    assert B.Boom.read_run(lab.store, "published")["record_id"] == "record"
    assert len(B.Boom.read_program_accounts(lab.store, U)) == 1
    assert len(B.Boom.list_recent_runs(lab.store, U, "question")) == 1
    patch_row(lab, "prog_boom_runs", "run_id", "published", writer_state="completed", publication_state="pending",
              generation_sha256="draft", state="generated")
    args = dict(config_model="model", config_effort="high", config_policy="policy")
    assert B.Boom.has_recoverable_publish(lab.store, U, "question", **args) == "full"
    assert B.Boom.has_recoverable_publish(lab.store, U, "question", **{**args, "config_model": "other"}) is None
    assert B.Boom.has_recoverable_publish(lab.store, U, "question", **{**args, "config_model": "other"},
                                        refresh=True) == "full"
    assert B.Boom.has_recoverable_publish(lab.store, U, "question", **args, no_chinese=True) is None
    with lab.store.write("prog") as tx:
        tx.execute("DELETE FROM prog_boom_meta")
    with pytest.raises(B.BoomNotMigrated):
        B.Boom.read_account_entry(lab.store, U, "question", verify_blobs=False)


@pytest.mark.parametrize("program", [H, None])
def test_w5b2_show_answer_uses_room_only(answer_lab, monkeypatch, capsys, program):
    lab = answer_lab
    publish(lab)
    monkeypatch.setattr(C, "find_question", lambda *a, **k: pytest.fail("no disk fallback"))
    monkeypatch.setattr(R, "canonical_program", lambda *a, **k: pytest.fail("no identity fallback"))
    assert R.show_answer("published", program=program, root=lab.root, json_mode=True) == 0
    assert json.loads(capsys.readouterr().out)["runId"] == "record"
    assert R.show_answer("not-found", program=program, root=lab.root) == 1
    assert "No stored answer" in capsys.readouterr().out


def test_w5b2_show_answer_missing_store_and_migration_fail_without_disk_fallback(answer_lab, monkeypatch):
    lab = answer_lab
    monkeypatch.setattr(C, "find_question", lambda *a, **k: pytest.fail("no disk fallback"))
    with lab.store.write("prog") as tx:
        tx.execute("DELETE FROM prog_boom_meta")
    with pytest.raises(B.BoomNotMigrated):
        R.show_answer("question", root=lab.root)
    @contextmanager
    def unavailable():
        raise StoreError("missing engine store")
        yield
    monkeypatch.setattr(R, "_room", unavailable)
    with pytest.raises(B.BoomAnswerError) as caught:
        R.show_answer("question", root=lab.root)
    assert caught.value.code == "store_unavailable"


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


def test_w5b2_bridge_verification_is_outside_fake_hub_lock(answer_lab, monkeypatch):
    import boom_bridge as bridge
    lab = answer_lab
    publish(lab)
    held = False
    calls = []
    class Hub:
        def boom_migrated(self):
            calls.append("migrated")
            return True
        def boom_program(self, handle):
            calls.append("program")
            return lab.room.boom(handle), {"ok": True, "data": {}}
        def boom_questions(self, handle):
            calls.append("questions")
            return lab.room.boom(handle, include_questions=True)
        def boom_run(self, operation):
            calls.append("run")
            return lab.room.boom_run(operation)
        def boom_answer_meta(self, handle, key):
            nonlocal held
            held = True
            try:
                with lab.store.read_snapshot() as snapshot:
                    return B.Boom.read_account_meta(snapshot, handle, key)
            finally:
                held = False
    monkeypatch.setattr(bridge.pane_room, "open_room", lambda: pytest.fail("injected Hub must own all reads"),
                        raising=False)
    monkeypatch.setattr(bridge.pane_room, "store_identity", lambda: None)
    original = B.Boom.verify_and_load_answer
    def off_lock(meta):
        assert not held and lab.store._read_tx is None
        calls.append("verify")
        return original(meta)
    monkeypatch.setattr(B.Boom, "verify_and_load_answer", off_lock)
    app = bridge.BoomBridge(hub=Hub())
    assert app.answer({"schemaVersion": 1, "mode": "answer", "handle": H, "run": "published"})[0] == 200
    assert app._program(H)["status"] == "ok"
    assert app._questions(H)["status"] == "ok"
    assert app._read_operation_row("published")["ok"]
    assert calls == ["migrated", "verify", "program", "questions", "run"]


@pytest.mark.parametrize("code,status", [
    ("boom_not_migrated", 503), ("boom_answer_not_found", 404), ("ambiguous_boom_answer_key", 409),
    ("blob_missing", 502), ("blob_corrupt", 502), ("question_sha_mismatch", 502), ("store_unavailable", 503),
])
def test_w5b2_bridge_typed_errors_keep_their_http_status(answer_lab, code, status):
    import boom_bridge as bridge
    class Hub:
        def boom_answer_meta(self, *args):
            if code == "boom_not_migrated":
                raise B.BoomNotMigrated("pending")
            raise B.BoomAnswerError(code, "The stored answer failed.")
    with pytest.raises(bridge.BoomError) as caught:
        bridge.BoomBridge(hub=Hub())._answer_record(H, "published")
    assert caught.value.code == status
