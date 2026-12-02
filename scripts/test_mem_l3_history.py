from types import SimpleNamespace

from memory import l3_history, manager_turns, store


def test_one_native_message_each_keeps_prose_with_tools_and_uses_independent_watermark(tmp_path):
    db = store.open_index(tmp_path / "index.sqlite3")
    conv = manager_turns.Conversation("claude:cc-fixture", "cc-fixture", "Manager-Session-352", 4000,
                                      archived_at=5000)
    reduced = [
        {"seq": 0, "id": "first", "role": "assistant", "ts": 1000,
         "text": "The Manager's first text.", "tools": [{"name": "never_index_tool", "preview": "private tool data"}]},
        {"seq": 1, "id": "second", "role": "assistant", "ts": 2000, "text": "The Manager's second text."},
        {"seq": 2, "id": "only_tools", "role": "assistant", "ts": 3000, "text": "", "tools": [{"name": "tools only"}]},
        {"seq": 3, "id": "user", "role": "user", "ts": 4000, "text": "I want my own words kept at L1."}]
    args = SimpleNamespace(store=db, full=False)
    store.set_meta(db, "l3_commit", "git-is-not-history")
    result = l3_history.ingest(args, {}, conversations=[conv], read=lambda c: reduced)
    assert result == {"sessions": 1, "messages": 2, "changed": 2, "chunks": 2, "deleted": 0}
    assert db.chunk_by_ref("h:claude:cc-fixture#first")["author"] == "manager"
    assert db.chunk_by_ref("h:claude:cc-fixture#second")["level"] == 3
    assert db.chunk_by_ref("h:claude:cc-fixture#only_tools") is None
    assert not db.execute("SELECT text FROM fts_l3 WHERE fts_l3 MATCH 'never_index_tool'").fetchall()
    assert store.get_meta(db, "l3_history_archived_at") == "5000"
    assert store.get_meta(db, "l3_commit") == "git-is-not-history"
    assert l3_history.ingest(args, {}, conversations=[conv], read=lambda c: reduced)["changed"] == 0
    db.close()


def test_archive_only_conversation_selection_reuses_the_excluded_seat_rule(tmp_path, monkeypatch):
    rows = [{"key": "claude:cc-fixture", "id": "cc-fixture", "chosen_name": "Manager-Session-352",
             "last_at": 2000, "archived_at": 3000}]
    calls = []
    def history_rows(**kwargs):
        calls.append(kwargs)
        return rows
    monkeypatch.setattr(manager_turns.l1_history, "history_rows", history_rows)
    selected, info = manager_turns.conversations(after=1000, live=False)
    assert len(selected) == 1 and selected[0].source == "history"
    assert calls == [{"bodies": False, "archive_path": None, "after": 1000}]
    assert info["reason"] == "archive-only read"
