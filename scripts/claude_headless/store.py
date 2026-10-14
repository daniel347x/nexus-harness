"""Append-only bytes + FULL-synchronous SQLite index/projections, private to the host."""
import base64
import json
import os
from pathlib import Path
import sqlite3
import time
import uuid


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def private_dir(path):
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink() or path.stat().st_uid != os.getuid():
        raise ValueError('state directory must be owned, not a symlink')
    path.chmod(0o700)
    sync_directory(path)
    sync_directory(path.parent)
    return path


def private_file(path, data):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'wb') as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    sync_directory(Path(path).parent)


# @beacon[
#   id=opc@ClaudeEventStore,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Private append-only native bytes with durable event cursors and exact send receipts.,
# ]
class Store:
    def __init__(self, root):
        self.root = private_dir(root)
        self.db = sqlite3.connect(self.root / 'host.sqlite3')
        (self.root / 'host.sqlite3').chmod(0o600)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.executescript('''
        CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE IF NOT EXISTS sessions(sid TEXT PRIMARY KEY, record TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS receipts(sid TEXT, mid TEXT, body TEXT NOT NULL,
          PRIMARY KEY(sid,mid));
        CREATE TABLE IF NOT EXISTS permissions(sid TEXT, generation INTEGER, rid TEXT,
          body TEXT NOT NULL, PRIMARY KEY(sid,generation,rid));
        CREATE TABLE IF NOT EXISTS controls(sid TEXT, rid TEXT, body TEXT NOT NULL,
          PRIMARY KEY(sid,rid));
        CREATE TABLE IF NOT EXISTS incidents(sid TEXT, rid TEXT, body TEXT NOT NULL,
          PRIMARY KEY(sid,rid));
        CREATE TABLE IF NOT EXISTS recoveries(sid TEXT, rid TEXT, body TEXT NOT NULL,
          PRIMARY KEY(sid,rid));
        CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY AUTOINCREMENT,
          sid TEXT, generation INTEGER, time REAL, kind TEXT, detail TEXT,
          stream TEXT, offset INTEGER, length INTEGER);
        ''')
        self.db.execute('INSERT OR IGNORE INTO meta VALUES (?,?)', ('identity', uuid.uuid4().hex))
        self.db.commit()
        self.identity = self.db.execute("SELECT value FROM meta WHERE key='identity'").fetchone()[0]

    def get(self, table, sid, key=None):
        if table == 'sessions':
            row = self.db.execute('SELECT record FROM sessions WHERE sid=?', (sid,)).fetchone()
        else:
            column = 'mid' if table == 'receipts' else 'rid'
            row = self.db.execute(f'SELECT body FROM {table} WHERE sid=? AND {column}=?',
                                  (sid, key)).fetchone()
        return json.loads(row[0]) if row else None

    def put(self, table, sid, body, key=None):
        data = json.dumps(body, ensure_ascii=False)
        if table == 'sessions':
            self.db.execute('INSERT OR REPLACE INTO sessions VALUES (?,?)', (sid, data))
        else:
            self.db.execute(f'INSERT OR REPLACE INTO {table} VALUES (?,?,?)', (sid, key, data))
        self.db.commit()

    def sessions(self):
        return [json.loads(row[0]) for row in self.db.execute('SELECT record FROM sessions')]

    def receipts(self, sid):
        return [json.loads(row[0]) for row in self.db.execute('SELECT body FROM receipts WHERE sid=?', (sid,))]

    def records(self, table, sid=None):
        if table not in ('incidents', 'recoveries', 'controls'):
            raise ValueError('unsupported projection table')
        sql, args = f'SELECT body FROM {table}', ()
        if sid is not None:
            sql, args = sql + ' WHERE sid=?', (sid,)
        return [json.loads(row[0]) for row in self.db.execute(sql, args)]

    def incidents(self, cursor=None, sid=None, limit=100):
        # The ONE feed uses ordinary durable cursors and therefore composes with replay/raw.
        seq = self.parse_cursor(cursor)
        limit = min(max(int(limit), 1), 500)
        sql, args = "SELECT * FROM events WHERE seq>? AND kind='incident'", [seq]
        if sid is not None:
            sql, args = sql + ' AND sid=?', args + [sid]
        rows = self.db.execute(sql + ' ORDER BY seq LIMIT ?', (*args, limit + 1)).fetchall()
        items = [{**json.loads(row['detail']), 'cursor': self.cursor(row['seq'])} for row in rows[:limit]]
        return {'incidents': items, 'cursor': items[-1]['cursor'] if items else self.cursor(seq),
                'has_more': len(rows) > limit, 'gap': False}

    def permission(self, sid, generation, rid, body=None):
        if body is not None:
            self.db.execute('INSERT INTO permissions VALUES (?,?,?,?)',
                            (sid, generation, rid, json.dumps(body, ensure_ascii=False)))
            self.db.commit()
        row = self.db.execute('SELECT body FROM permissions WHERE sid=? AND generation=? AND rid=?',
                              (sid, generation, rid)).fetchone()
        if row is None and body is None:
            # The same native request ID redelivered after resume gets its original
            # decision, not a second permission mutation in a new generation.
            row = self.db.execute('SELECT body FROM permissions WHERE sid=? AND rid=? '
                                  'ORDER BY generation DESC LIMIT 1', (sid, rid)).fetchone()
        return json.loads(row[0]) if row else None

    def path(self, sid, generation, stream):
        if stream not in ('stdout', 'stderr', 'stdin'):
            raise ValueError('invalid raw stream')
        return self.root / sid / f'g{generation:06d}' / (stream + '.bin')

    def append_bytes(self, sid, generation, stream, data):
        path = self.path(sid, generation, stream)
        fd = os.open(path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
        with os.fdopen(fd, 'ab') as f:
            offset = f.tell()
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        sync_directory(path.parent)
        return offset

    def event(self, sid, generation, kind, detail=None, stream=None, offset=None, length=None, arrival_time=None):
        cursor = self.db.execute('INSERT INTO events(sid,generation,time,kind,detail,stream,offset,length) '
            'VALUES (?,?,?,?,?,?,?,?)',
            (sid, generation, time.time() if arrival_time is None else arrival_time,
             kind, json.dumps(detail or {}, ensure_ascii=False),
             stream, offset, length))
        self.db.commit()
        return self.cursor(cursor.lastrowid)

    def cursor(self, seq):
        return f'{self.identity}:{seq}'

    def parse_cursor(self, cursor):
        if cursor is None:
            return 0
        identity, seq = cursor.split(':', 1)
        if identity != self.identity or not seq.isdigit():
            raise ValueError('foreign or invalid durable cursor')
        seq = int(seq)
        last = self.db.execute('SELECT COALESCE(MAX(seq),0) FROM events').fetchone()[0]
        if seq > last:
            raise ValueError('cursor ahead of durable log (gap)')
        return seq

    def replay(self, cursor=None, sid=None, limit=100):
        seq = self.parse_cursor(cursor)
        limit = min(max(int(limit), 1), 500)
        sql = 'SELECT * FROM events WHERE seq>?'
        args = [seq]
        if sid:
            sql += ' AND sid=?'
            args.append(sid)
        rows = self.db.execute(sql + ' ORDER BY seq LIMIT ?', (*args, limit + 1)).fetchall()
        result = []
        for row in rows[:limit]:
            item = dict(row)
            item['detail'] = json.loads(item['detail'])
            item['cursor'] = self.cursor(item.pop('seq'))
            result.append(item)
        return {'events': result, 'cursor': result[-1]['cursor'] if result else self.cursor(seq),
                'has_more': len(rows) > limit, 'gap': False}

    def raw(self, cursor, start=0, length=1024*1024):
        seq = self.parse_cursor(cursor)
        row = self.db.execute('SELECT * FROM events WHERE seq=?', (seq,)).fetchone()
        if not row or not row['stream']:
            raise ValueError('event has no raw bytes')
        start, length = int(start), min(max(int(length), 1), 4*1024*1024)
        if start < 0 or start > row['length']:
            raise ValueError('raw slice outside event')
        with self.path(row['sid'], row['generation'], row['stream']).open('rb') as f:
            f.seek(row['offset'] + start)
            data = f.read(min(length, row['length'] - start))
        if len(data) != min(length, row['length'] - start):
            raise OSError('durable raw record missing bytes')
        return {'base64': base64.b64encode(data).decode('ascii'), 'start': start,
                'next_start': start + len(data), 'total': row['length'],
                'has_more': start + len(data) < row['length']}
