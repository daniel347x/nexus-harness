"""Private-store tests for the V4 unauthored-Mail session_turns maintenance act."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
import zlib

import pytest

from engine.room import Room
from engine.state import schema as state_schema
from engine.store import Store
from memory import l1_history, store as mem_store
import oc_history as h
import oc_history_settings

DEC_2026_MS = 1797200000000  # 2026-12-13 UTC


def _open_room(tmp_path: Path):
    eng = Store.open(tmp_path / 'engine.sqlite3', create=True)
    state_schema.ensure(eng)
    return eng, Room.over(eng)


def _insert_message(
    eng: Store,
    *,
    key: str,
    passed_to: str,
    native_id: str | None,
    state: str = 'passed',
    sender: str | None = None,
    author_kind: str | None = None,
    kind: str = 'notice',
    to: str = 'role:primary',
    created_at: float = 1797200000.0,
) -> int:
    with eng.write('state') as tx:
        cur = tx.execute(
            'INSERT INTO messages '
            '(key, kind, sender, "to", body, wake, delivery, created_at, state, '
            ' passed_to, native_id, claims, author_kind) '
            'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
            (
                key,
                kind,
                sender,
                to,
                'delivered body',
                'now',
                'queue',
                created_at,
                state,
                passed_to,
                native_id,
                1,
                author_kind,
            ),
        )
        return int(cur.lastrowid)


def _insert_v4_session(
    con,
    *,
    sid: str,
    turns: list[dict],
    turn_rows: list[tuple[int, str | None, str, str, str]],
    role: str = 'manager',
    archive_version: int = 4,
    created_at: int = DEC_2026_MS,
    archived_at: int = 1797250000000,
    chosen_name: str = 'Manager-Session-419',
) -> str:
    key = 'claude:' + sid
    raw = h.compact(turns).encode('utf-8')
    compressed = zlib.compress(raw, 6)
    row = dict.fromkeys(h.SESSION_COLUMNS)
    row.update(
        key=key,
        unit_key='session:' + key,
        backend='claude',
        id=sid,
        native_uuid=sid.removeprefix('cc-'),
        kind='manager-session' if role == 'manager' else 'session',
        role=role,
        title=chosen_name,
        chosen_name=chosen_name,
        created_at=created_at,
        first_at=created_at,
        last_at=created_at + 1000,
        models_json='[]',
        levels_json='[]',
        turns=len(turns),
        turn_facts_json='{}',
        source_json='{}',
        raw_bytes=len(raw),
        witness=h.compact({'kind': 'claude-transcript', 'ino': 1, 'mtime_ns': 1, 'size': len(raw), 'last_uuid': 'u-last'}),
        body_sha256=h.hashlib.sha256(raw).hexdigest(),
        body_bytes=len(compressed),
        archived_at=archived_at,
        archive_version=archive_version,
        is_subagent=0,
    )
    con.execute('BEGIN IMMEDIATE')
    try:
        h._upsert(con, 'sessions', h.SESSION_COLUMNS, row)
        h._upsert(con, 'bodies', ('key', 'codec', 'body'), {'key': key, 'codec': 'zlib-json', 'body': compressed})
        h._upsert(
            con,
            'units',
            h.UNIT_COLUMNS,
            {
                'unit_key': row['unit_key'],
                'kind': 'session',
                'program_core': None,
                'first_at': created_at,
                'last_at': created_at + 1000,
                'sessions': 1,
                'cost_usd': None,
                'backends_json': '["claude"]',
                'sealed_at': None,
                'seal': None,
                'telemetry_json': None,
                'archived_at': archived_at,
            },
        )
        for seq, turn_id, t_role, author_kind, text in turn_rows:
            segs = json.dumps([{'kind': 'said', 'start': 0, 'end': len(text), 'item_key': None}])
            con.execute(
                f"INSERT INTO session_turns ({','.join(h.TURN_COLUMNS)}) VALUES (?,?,?,?,?,?,?,?)",
                (key, seq, turn_id, t_role, created_at + seq * 1000, 'mail', author_kind, segs),
            )
        con.commit()
    except BaseException:
        con.rollback()
        raise
    return key


def _turn_author(con, key: str, seq: int) -> str:
    return con.execute(
        'SELECT author_kind FROM session_turns WHERE key=? AND seq=?',
        (key, seq),
    ).fetchone()[0]


def test_exact_match_changes_row_advances_archived_at_and_marks_period_stale(tmp_path):
    settings = oc_history_settings.load()
    eng, room = _open_room(tmp_path)
    con = h.open_archive(settings.archive_path)
    try:
        sid = 'cc-11111111-2222-4333-8444-555555555501'
        t0 = {'seq': 0, 'role': 'user', 'ts': DEC_2026_MS, 'text': 'Desk ruling notice.', 'id': 'u-passed'}
        t1 = {'seq': 1, 'role': 'user', 'ts': DEC_2026_MS + 1000, 'text': 'Handover review required.', 'id': 'u-unknown'}
        key = _insert_v4_session(
            con,
            sid=sid,
            turns=[t0, t1],
            turn_rows=[
                (0, 'u-passed', 'user', 'dan', t0['text']),
                (1, 'u-unknown', 'user', 'dan', t1['text']),
            ],
            archived_at=1797250000000,
        )
        _insert_message(eng, key='m-passed', passed_to=sid, native_id='u-passed', state='passed')
        _insert_message(eng, key='m-unknown', passed_to=sid, native_id='u-unknown', state='not known')
        body_before = con.execute('SELECT body FROM bodies WHERE key=?', (key,)).fetchone()[0]

        dry = h.clear_unauthored_mail_turns(con, settings, room=room)
        assert dry['dry_run'] is True
        assert dry['sessions_matched'] == 1
        assert dry['rows_matched'] == 2
        assert dry['rows_updated'] == 0
        assert dry['periods'] == ['2026-12']
        assert dry['stale_periods_marked'] == []
        assert _turn_author(con, key, 0) == 'dan'
        assert _turn_author(con, key, 1) == 'dan'
        assert con.execute('SELECT archived_at FROM sessions WHERE key=?', (key,)).fetchone()[0] == 1797250000000
        assert h.meta_get(con, 'export_stale_periods') is None

        applied = h.clear_unauthored_mail_turns(con, settings, room=room, apply=True)
        assert applied['dry_run'] is False
        assert applied['sessions_matched'] == 1
        assert applied['rows_matched'] == 2
        assert applied['rows_updated'] == 2
        assert applied['stale_periods_marked'] == ['2026-12']
        assert _turn_author(con, key, 0) == 'unknown_legacy'
        assert _turn_author(con, key, 1) == 'unknown_legacy'
        new_archived = con.execute('SELECT archived_at FROM sessions WHERE key=?', (key,)).fetchone()[0]
        assert new_archived > 1797250000000
        assert json.loads(h.meta_get(con, 'export_stale_periods')) == ['2026-12']
        assert con.execute('SELECT body FROM bodies WHERE key=?', (key,)).fetchone()[0] == body_before

        exp = h.export_archive(con, settings, month='2026-12')
        assert [item['period'] for item in exp['exported']] == ['2026-12']
        rebuilt_path = tmp_path / 'rebuilt.sqlite3'
        h.rebuild(settings.export_dir, rebuilt_path)
        rebuilt = h.open_archive(rebuilt_path, readonly=True)
        try:
            assert _turn_author(rebuilt, key, 0) == 'unknown_legacy'
            assert _turn_author(rebuilt, key, 1) == 'unknown_legacy'
        finally:
            rebuilt.close()
    finally:
        con.close()
        eng.close()


def test_mail_row_with_sender_or_author_kind_is_left_alone(tmp_path):
    settings = oc_history_settings.load()
    eng, room = _open_room(tmp_path)
    con = h.open_archive(settings.archive_path)
    try:
        sid = 'cc-11111111-2222-4333-8444-555555555502'
        turns = [
            {'seq': 0, 'role': 'user', 'ts': DEC_2026_MS, 'text': 'Sender present.', 'id': 'u-sender'},
            {'seq': 1, 'role': 'user', 'ts': DEC_2026_MS + 1000, 'text': 'Author kind present.', 'id': 'u-author'},
            {'seq': 2, 'role': 'user', 'ts': DEC_2026_MS + 2000, 'text': 'Both present.', 'id': 'u-both'},
        ]
        key = _insert_v4_session(
            con,
            sid=sid,
            turns=turns,
            turn_rows=[(t['seq'], t['id'], 'user', 'dan', t['text']) for t in turns],
            archived_at=1797250000000,
        )
        _insert_message(eng, key='m-1', passed_to=sid, native_id='u-sender', sender='app:oc-manager-app', author_kind=None)
        _insert_message(eng, key='m-2', passed_to=sid, native_id='u-author', sender=None, author_kind='dan_app')
        _insert_message(eng, key='m-3', passed_to=sid, native_id='u-both', sender='app:oc-manager-app', author_kind='dan_app')

        result = h.clear_unauthored_mail_turns(con, settings, room=room, apply=True)
        assert result['rows_matched'] == 0
        assert result['rows_updated'] == 0
        assert result['sessions_matched'] == 0
        assert result['stale_periods_marked'] == []
        for seq in (0, 1, 2):
            assert _turn_author(con, key, seq) == 'dan'
        assert con.execute('SELECT archived_at FROM sessions WHERE key=?', (key,)).fetchone()[0] == 1797250000000
        assert h.meta_get(con, 'export_stale_periods') is None
    finally:
        con.close()
        eng.close()


def test_rows_without_exact_mail_match_are_left_alone(tmp_path):
    settings = oc_history_settings.load()
    eng, room = _open_room(tmp_path)
    con = h.open_archive(settings.archive_path)
    try:
        sid = 'cc-11111111-2222-4333-8444-555555555503'
        other_sid = 'cc-11111111-2222-4333-8444-555555555599'
        worker_sid = 'cc-11111111-2222-4333-8444-555555555504'
        v5_sid = 'cc-11111111-2222-4333-8444-555555555505'
        turns = [
            {'seq': 0, 'role': 'user', 'ts': DEC_2026_MS, 'text': 'Dan typed directly.', 'id': 'u-no-mail'},
            {'seq': 1, 'role': 'user', 'ts': DEC_2026_MS + 1000, 'text': 'Same id in other session.', 'id': 'u-other-session'},
            {'seq': 2, 'role': 'user', 'ts': DEC_2026_MS + 2000, 'text': 'Returned mail row.', 'id': 'u-returned'},
            {'seq': 3, 'role': 'user', 'ts': DEC_2026_MS + 3000, 'text': 'Relayed Dan words.', 'id': 'u-relayed'},
        ]
        key = _insert_v4_session(
            con,
            sid=sid,
            turns=turns,
            turn_rows=[
                (0, 'u-no-mail', 'user', 'dan', turns[0]['text']),
                (1, 'u-other-session', 'user', 'dan', turns[1]['text']),
                (2, 'u-returned', 'user', 'dan', turns[2]['text']),
                (3, 'u-relayed', 'user', 'relayed_dan', turns[3]['text']),
            ],
            archived_at=1797250000000,
        )
        worker_key = _insert_v4_session(
            con,
            sid=worker_sid,
            turns=[{'seq': 0, 'role': 'user', 'ts': DEC_2026_MS, 'text': 'Worker turn.', 'id': 'u-worker'}],
            turn_rows=[(0, 'u-worker', 'user', 'dan', 'Worker turn.')],
            role='worker',
            archived_at=1797250000000,
        )
        v5_key = _insert_v4_session(
            con,
            sid=v5_sid,
            turns=[{'seq': 0, 'role': 'user', 'ts': DEC_2026_MS, 'text': 'V5 turn.', 'id': 'u-v5'}],
            turn_rows=[(0, 'u-v5', 'user', 'dan', 'V5 turn.')],
            archive_version=5,
            archived_at=1797250000000,
        )
        _insert_message(eng, key='m-other', passed_to=other_sid, native_id='u-other-session', state='passed')
        _insert_message(eng, key='m-ret', passed_to=sid, native_id='u-returned', state='returned')
        _insert_message(eng, key='m-relayed', passed_to=sid, native_id='u-relayed', state='passed')
        _insert_message(eng, key='m-worker', passed_to=worker_sid, native_id='u-worker', state='passed')
        _insert_message(eng, key='m-v5', passed_to=v5_sid, native_id='u-v5', state='passed')

        result = h.clear_unauthored_mail_turns(con, settings, room=room, apply=True)
        assert result['rows_matched'] == 0
        assert result['rows_updated'] == 0
        assert _turn_author(con, key, 0) == 'dan'
        assert _turn_author(con, key, 1) == 'dan'
        assert _turn_author(con, key, 2) == 'dan'
        assert _turn_author(con, key, 3) == 'relayed_dan'
        assert _turn_author(con, worker_key, 0) == 'dan'
        assert _turn_author(con, v5_key, 0) == 'dan'
        assert con.execute('SELECT archived_at FROM sessions WHERE key=?', (key,)).fetchone()[0] == 1797250000000
    finally:
        con.close()
        eng.close()


def test_second_apply_changes_nothing(tmp_path):
    settings = oc_history_settings.load()
    eng, room = _open_room(tmp_path)
    con = h.open_archive(settings.archive_path)
    try:
        sid = 'cc-11111111-2222-4333-8444-555555555506'
        turn = {'seq': 0, 'role': 'user', 'ts': DEC_2026_MS, 'text': 'One agent notice.', 'id': 'u-once'}
        key = _insert_v4_session(
            con,
            sid=sid,
            turns=[turn],
            turn_rows=[(0, 'u-once', 'user', 'dan', turn['text'])],
            archived_at=1797250000000,
        )
        _insert_message(eng, key='m-once', passed_to=sid, native_id='u-once', state='passed')

        first = h.clear_unauthored_mail_turns(con, settings, room=room, apply=True)
        assert first['rows_updated'] == 1
        archived_after_first = con.execute('SELECT archived_at FROM sessions WHERE key=?', (key,)).fetchone()[0]
        h.meta_set(con, 'export_stale_periods', '[]')

        second = h.clear_unauthored_mail_turns(con, settings, room=room, apply=True)
        assert second['rows_matched'] == 0
        assert second['rows_updated'] == 0
        assert second['sessions_matched'] == 0
        assert second['stale_periods_marked'] == []
        assert con.execute('SELECT archived_at FROM sessions WHERE key=?', (key,)).fetchone()[0] == archived_after_first
        assert json.loads(h.meta_get(con, 'export_stale_periods')) == []
    finally:
        con.close()
        eng.close()


def test_ordinary_ingest_after_apply_drops_matched_doc_and_keeps_dan_turns(tmp_path):
    settings = oc_history_settings.load()
    eng, room = _open_room(tmp_path)
    con = h.open_archive(settings.archive_path)
    idx = mem_store.open_index(tmp_path / 'index.sqlite3')
    try:
        sid = 'cc-11111111-2222-4333-8444-555555555507'
        turns = [
            {'seq': 0, 'role': 'user', 'ts': DEC_2026_MS, 'text': 'Definitely proceed with the first plan.', 'id': 'u-dan-1'},
            {'seq': 1, 'role': 'user', 'ts': DEC_2026_MS + 1000, 'text': 'Handover review required for M-1.', 'id': 'u-agent'},
            {'seq': 2, 'role': 'user', 'ts': DEC_2026_MS + 2000, 'text': 'Keep my second decision untouched.', 'id': 'u-dan-2'},
        ]
        key = _insert_v4_session(
            con,
            sid=sid,
            turns=turns,
            turn_rows=[(t['seq'], t['id'], 'user', 'dan', t['text']) for t in turns],
            archived_at=1797250000000,
        )
        _insert_message(eng, key='m-agent', passed_to=sid, native_id='u-agent', state='passed')
        _insert_message(
            eng,
            key='m-dan-2',
            passed_to=sid,
            native_id='u-dan-2',
            state='passed',
            sender='app:oc-manager-app',
            author_kind='dan_app',
        )

        before = l1_history.ingest(
            SimpleNamespace(store=idx, full=False),
            {},
            archive_path=settings.archive_path,
            messages=[],
        )
        assert before['kept'] == 3
        keys_before = {r[0] for r in idx.execute('SELECT key FROM docs WHERE level=1').fetchall()}
        assert keys_before == {f'h:{key}#u-dan-1', f'h:{key}#u-agent', f'h:{key}#u-dan-2'}

        applied = h.clear_unauthored_mail_turns(con, settings, room=room, apply=True)
        assert applied['rows_updated'] == 1

        after = l1_history.ingest(
            SimpleNamespace(store=idx, full=False),
            {},
            archive_path=settings.archive_path,
            messages=[],
        )
        assert after['sessions'] == 1
        assert after['deleted'] == 1
        keys_after = {r[0] for r in idx.execute('SELECT key FROM docs WHERE level=1').fetchall()}
        assert keys_after == {f'h:{key}#u-dan-1', f'h:{key}#u-dan-2'}
        assert f'h:{key}#u-agent' not in keys_after
    finally:
        idx.close()
        con.close()
        eng.close()


def test_cli_dry_run_default_locks_and_room_pagination(tmp_path, monkeypatch, capsys):
    settings = oc_history_settings.load()
    eng, room = _open_room(tmp_path)
    con = h.open_archive(settings.archive_path)
    try:
        sid = 'cc-11111111-2222-4333-8444-555555555508'
        turn = {'seq': 0, 'role': 'user', 'ts': DEC_2026_MS, 'text': 'Notice on second Mail page.', 'id': 'u-page-2'}
        key = _insert_v4_session(
            con,
            sid=sid,
            turns=[turn],
            turn_rows=[(0, 'u-page-2', 'user', 'dan', turn['text'])],
            archived_at=1797250000000,
        )
        # Insert >500 messages so the target row sits on page 2 of Room.messages(limit=500).
        with eng.write('state') as tx:
            for i in range(505):
                tx.execute(
                    'INSERT INTO messages '
                    '(key, kind, sender, "to", body, wake, delivery, created_at, state, '
                    ' passed_to, native_id, claims, author_kind) '
                    'VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)',
                    (
                        f'm-filler-{i}',
                        'notice',
                        'app:oc-manager-app',
                        'role:primary',
                        'filler',
                        'now',
                        'queue',
                        1797200000.0 + i,
                        'passed',
                        sid,
                        f'u-filler-{i}',
                        1,
                        'dan_app',
                    ),
                )
        _insert_message(eng, key='m-page-2', passed_to=sid, native_id='u-page-2', state='passed')

        # Lock enforcement for apply; dry-run never acquires locks.
        with h.history_lock(settings, 'capture'):
            dry_locked = h.clear_unauthored_mail_turns(con, settings, room=room, apply=False)
            assert dry_locked['rows_matched'] == 1 and dry_locked['rows_updated'] == 0
            with pytest.raises(h.HistoryBusy):
                h.clear_unauthored_mail_turns(con, settings, room=room, apply=True)

        with h.history_session_locks(settings, [key], 'restore'):
            with pytest.raises(h.HistoryBusy):
                h.clear_unauthored_mail_turns(con, settings, room=room, apply=True)
            assert _turn_author(con, key, 0) == 'dan'

        con.close()
        con = None

        monkeypatch.setattr('engine.room.Room.open', classmethod(lambda cls, path=None: Room.over(eng)))
        monkeypatch.setattr(eng, 'close', lambda: None)

        rc_default = h.main(['clear-unauthored-mail-turns'])
        assert rc_default == 0
        payload_default = json.loads(capsys.readouterr().out)
        assert payload_default['dry_run'] is True
        assert payload_default['rows_matched'] == 1
        assert payload_default['rows_updated'] == 0

        rc_apply = h.main(['clear-unauthored-mail-turns', '--apply'])
        assert rc_apply == 0
        payload_apply = json.loads(capsys.readouterr().out)
        assert payload_apply['dry_run'] is False
        assert payload_apply['rows_updated'] == 1

        check = h.open_archive(settings.archive_path, readonly=True)
        try:
            assert _turn_author(check, key, 0) == 'unknown_legacy'
        finally:
            check.close()
    finally:
        if con is not None:
            con.close()
        Store.close(eng)
