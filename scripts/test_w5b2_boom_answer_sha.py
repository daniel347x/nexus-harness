"""Permanent-question checksum rejection and visible store failures without a disk fallback."""
import pytest

import engine.prog.boom as B
from engine.store import FILE_NAME
import oc_view_cache as C
import oc_view_run as R

U = "12345678-1234-4000-8000-123456789abc"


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
    monkeypatch.setattr(C, "find_question", lambda *a, **k: pytest.fail("no disk fallback"), raising=False)
    with pytest.raises(B.BoomAnswerError) as caught:
        R.show_answer("answer", root=tmp_path / "answers")
    assert caught.value.code == "store_unavailable"
