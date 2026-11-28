"""The seams line R1 plugs into (contract R1 [ap:8QQOSQ] R1.10, clarification [ap:BQKQDF] item 69): a second kind of
child of the fork parent (reader.child), the rows-readiness hook of a held rows_changed (catalog.set_rows_ready), an
extra database the Reader's watcher follows (ReaderLink.watch_file), and the per-statement cut on any read
connection (reader.StatementBudget).
"""
import json
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys

import pytest

from claude_headless import catalog, reader

DRIVER = r'''
import asyncio, json, os, signal, sys, time
sys.path.insert(0, sys.argv[1])
from claude_headless import reader
from claude_headless.host import Host

def echo_child(sock, config):
    sock.send(json.dumps({'op': 'ready', 'pid': os.getpid(), 'said': config.get('say')}).encode())
    while True:
        data = sock.recv(65536)
        if not data:
            return
        sock.send(data)

async def auth():
    return {'loggedIn': True, 'authMethod': 'claude.ai', 'apiProvider': 'firstParty', 'subscriptionType': 'max'}

def builder(run_dir, **kwargs):
    raise AssertionError('no session')

forker = reader.fork_parent(mode='off')
root = sys.argv[2]
host = Host(root + '/state', root + '/h.sock', launch_builder=builder, auth_check=auth)
heard = []
link = reader.child(host, 'echo', '__main__:echo_child', comm='claude-echo', config=lambda: {'say': 'hi'},
                    on_message=heard.append)

def stat(pid):
    text = open(f'/proc/{pid}/stat').read()
    return text[text.rfind(')') + 2:].split()

async def until(check, seconds=20):
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline
        await asyncio.sleep(.02)

async def run():
    task = asyncio.create_task(host.serve())
    await until(lambda: link.state == 'serving')
    first = link.pid
    out = {'forker': forker, 'first': first, 'comm': open(f'/proc/{first}/comm').read().strip(),
           'parent': int(stat(first)[1]), 'said': heard[0].get('said')}
    assert link.send(b'{"echo": 1}')
    await until(lambda: {'echo': 1} in heard)
    out['echoed'] = True
    out['fds'] = sorted(int(n) for n in os.listdir(f'/proc/{first}/fd'))
    os.kill(first, signal.SIGKILL)
    await until(lambda: link.restarts == 1 and link.state == 'serving')
    out['second'] = link.pid
    out['health'] = (await host.dispatch({'method': 'health', 'params': {}}))['reader']['children']
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    await until(lambda: not os.path.exists(f'/proc/{link.pid}') or stat(link.pid)[0] == 'Z', 5)
    print(json.dumps(out), flush=True)

asyncio.run(run())
os._exit(0)
'''


def test_a_second_child_of_the_fork_parent_lives_and_restarts_like_the_reader(tmp_path):
    scripts = str(Path(__file__).resolve().parent)
    done = subprocess.run([sys.executable, '-c', DRIVER, scripts, str(tmp_path)], capture_output=True, text=True,
                          timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]
    out = json.loads(done.stdout.strip().splitlines()[-1])
    assert out['comm'] == 'claude-echo' and out['parent'] == out['forker'] and out['said'] == 'hi'
    assert out['echoed'] and out['second'] != out['first']
    assert len(out['fds']) == 4 and out['fds'][:3] == [0, 1, 2]  # stdio and its own socket: nothing else inherited
    assert out['health']['echo'] == {'state': 'serving', 'pid': out['second'], 'restarts': 1}


def test_child_needs_a_fork_parent_and_a_short_comm():
    class Bare:
        reader = None
    assert reader.child(Bare(), 'x', 'm:f', comm='x') is None   # an in-process core: no child, nothing attached


def test_the_rows_readiness_hook_and_its_default(tmp_path):
    db = sqlite3.connect(tmp_path / 'rows.sqlite3')
    db.execute('CREATE TABLE rows(sid TEXT, scope TEXT, seq INTEGER, changed INTEGER)')
    db.execute("INSERT INTO rows VALUES ('a', 'main', 5, 9)")
    params = {'execution_id': 'cc-a', 'since_changed': 3}
    assert catalog.hold_ready(db, 'rows_changed', params, 3)       # today's read
    asked, stand_in = [], object()
    catalog.set_rows_ready(lambda store, params_, since: asked.append((store, params_, since)) or False)
    try:
        assert catalog.hold_ready(db, 'rows_changed', params, 3)      # no store given: today's read
        assert not catalog.hold_ready(db, 'rows_changed', params, 3, store=stand_in)
        assert asked == [(stand_in, params, 3)]                      # item 72b: the worker's store stand-in
    finally:
        catalog.set_rows_ready(None)
    assert catalog.hold_ready(db, 'rows_changed', params, 3)


def test_the_watcher_follows_an_extra_database(tmp_path):
    extra = tmp_path / 'rows.sqlite3'
    core, ours = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    try:
        watcher = reader._Reader(ours, {'root': str(tmp_path), 'watch': [str(extra)]})
        assert watcher._extra_moved() and not watcher._extra_moved()   # absent: one look, then quiet
        writer = sqlite3.connect(extra)
        writer.execute('PRAGMA journal_mode=WAL')
        writer.execute('CREATE TABLE t(x)')
        writer.commit()
        assert watcher._extra_moved() and not watcher._extra_moved()   # it appeared
        writer.execute('INSERT INTO t VALUES (1)')
        writer.commit()
        assert watcher._extra_moved() and not watcher._extra_moved()   # it committed
        writer.close()
    finally:
        core.close()
        ours.close()


def test_the_statement_budget_cuts_any_read_connection():
    db = sqlite3.connect(':memory:', autocommit=True)
    budget = reader.StatementBudget(db)
    budget.arm()
    assert db.execute('SELECT 1').fetchone() == (1,)
    with pytest.raises(reader.StatementCut):
        try:
            db.execute('WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 50000000) '
                       'SELECT count(*) FROM n').fetchone()
        except sqlite3.OperationalError as error:
            budget.check(error)
            raise
    budget.arm()
    assert db.execute('SELECT 2').fetchone() == (2,)                   # the next statement has its own count
