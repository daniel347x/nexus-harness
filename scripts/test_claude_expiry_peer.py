"""Login-expiry recovery chooses its peer without reading the whole history (Audit 1 F3 [ap:LMESYF]; WorkOrder
[ap:NJTCZZ] item 3).

``Host.expiry_peer`` chooses, through ``accounts.recovery_peer``, from the Catalog's quota candidates with every live
session overlaid. While the Catalog builds its cards, repairs another writer's records or repairs a card whose derived
write failed, it waits for the Catalog's own readiness (``Host.catalog_built``: the Catalog's runner does the work and
the loop keeps running). The old path's whole-store inventory is never read or filled, an unfinished Catalog is never
read as "no healthy authorized peer", and the peer and the quota evidence it is chosen from are the rule's over every
record. Private homes and logins only (the default-account fixtures): never live auth, a live meter or the network.
"""
import asyncio
import json
import re
import sqlite3
import time
import types
import uuid
from pathlib import Path

import pytest

from claude_headless import accounts, syncer
from claude_headless.host import Host
from claude_headless.store import Store
from test_claude_accounts import fake_native_status, native
from test_claude_catalog_v1 import Clock, MONO, NOW, auth, builder
from test_claude_default_account import logins  # noqa: F401  (autouse: a private home with two enrolled Max logins)
from test_claude_headless_host import close

RULE = accounts.recovery_peer  # the choosing rule itself, kept before any test records its calls
WHOLE_STORE = ('cached_sessions', 'session_records', 'sessions')
"""The store's whole-history readers: the old path's inventory and the decoders that fill it."""
FRAME_KEYS = ('execution_id', 'last_rate_limit_info', 'last_rate_limit_account', 'last_rate_limit_at',
              'last_rate_limit_cursor')
"""The quota evidence the recovery hands the rule, per stored-lane frame (today's reading of a record)."""


@pytest.fixture
def peers(logins, monkeypatch):  # noqa: F811
    """personal (the login whose grant failed), work and third: enrolled Max sign-ins with live grants at the fixed
    clock and no meter reading, so their frames alone rank them."""
    home = Path.home()
    native(home, home / '.claude-third', 'third@example.test')
    registry = accounts._read(accounts.registry_path())
    registry['emails']['third'] = 'third@example.test'
    registry['directories'].append(str(home / '.claude-third'))
    accounts._write(accounts.registry_path(), registry)
    monkeypatch.setattr(accounts, 'auth_status',
                        lambda directory=None: {**fake_native_status(directory), 'apiProvider': 'firstParty'})
    monkeypatch.setenv('OC_USAGE_DB', str(home / 'no-meter.sqlite'))  # a private, empty meter: never the live one
    made = (*logins, accounts.resolve_account('third'))
    for account in made:
        accounts._write(accounts.credentials_path(account), {'claudeAiOauth': {
            'accessToken': 'synthetic access', 'refreshToken': 'synthetic refresh',
            'expiresAt': int((NOW + 8 * 3600) * 1000), 'refreshTokenExpiresAt': int((NOW + 20 * 86400) * 1000)}})
    return made


def binding(account):
    """The failed generation's credential binding, as ``Supervisor.execute`` passes it."""
    return {'label': account['label'], 'config_dir': account['config_dir'], 'identity': account['identity'],
            'mode': accounts.STORED_OAUTH}


def finished(index, *, title, at=NOW - 86_400, payload=0, **fields):
    sid = str(uuid.UUID(int=index, version=4))
    return {'native_uuid': sid, 'execution_id': 'cc-' + sid, 'generation': 1, 'state': 'exited', 'owner': 'gone',
            'role': 'worker', 'labels': {'title': title}, 'pending_message_uuids': [], 'session_directory_missing': True,
            'first_launched_at': at - 600, 'last_activity_at': at,
            **({'launch': {'retained_fixture_text': 'x' * payload}} if payload else {}), **fields}


def framed(index, account, percent, at):
    """A finished session whose last rate-limit frame says ``percent`` of ``account``'s week was used at ``at``."""
    login = {key: account.get(key) for key in ('label', 'epoch', 'identity')}
    return finished(index, title=f"{account['label']} at {percent}%", at=at, account=login,
                    last_rate_limit_account=login, last_rate_limit_generation=1, last_rate_limit_at=at,
                    last_rate_limit_cursor=f'fixture:{index}', last_rate_limit_info={
                        'status': 'allowed', 'rateLimitType': 'seven_day',
                        'unifiedWindows': {'seven_day': {'utilization': percent / 100, 'resetsAt': NOW + 86_400}}})


def evidence(peers):
    """The fixed quota fixtures, in table order. Third's week is used up, and so it was for work's older frame; work's
    newest frame, written last, leaves it 30% used. Over every record the rule picks work. Read before that frame has
    its card, every login looks used up (a repair, a failed card) or unknown (a first build), and the answer differs."""
    _, work, third = peers
    return ([framed(0xF001, third, 100, NOW - 600), framed(0xF002, work, 100, NOW - 3000)],
            [framed(0xF003, work, 30, NOW - 60)])


def bare_write(root, records):
    """Records written with no Catalog hook: a bare Store, as an older host or a store from before the cards."""
    store = Store(root)
    with store.batch():
        for record in records:
            store.put('sessions', record['native_uuid'], record)
    store.db.close()


def open_host(root):
    return Host(root, root.parent / 'expiry.sock', launch_builder=builder, auth_check=auth,
                clock=Clock(NOW), monotonic=Clock(MONO))


def shut(host):
    if getattr(host, 'syncer', None) is not None:
        host.syncer.close()  # a group run's clean end: the next host on this store starts clean
    close(host)


def window_host(root, peers, window, *, history=600, extra=()):
    """A host whose Catalog does not serve yet, over the same records: ``first_build`` (no card yet), ``repair`` (an
    older writer wrote work's newest frame after this store's last host run) or ``stale`` (work's newest frame
    committed, its card write failed)."""
    early, late = evidence(peers)
    old = [finished(index + 1, title=f'history {index}', payload=2000) for index in range(history)]
    if window == 'first_build':
        bare_write(root, early + old + list(extra) + late)
        return open_host(root)
    bare_write(root, early + old + list(extra))
    host = open_host(root)
    assert host.catalog.run_pending(budget=60)  # every card built: this host's Catalog serves
    if window == 'repair':
        shut(host)
        bare_write(root, late)  # another writer: its record has no card
        return open_host(root)

    def failing(*args, **kwargs):
        raise sqlite3.OperationalError('fixture: one derived card write fails')

    host.catalog.stage_record = failing
    try:
        for record in late:
            host.store.put('sessions', record['native_uuid'], record)  # committed; its card is stale
    finally:
        del host.catalog.stage_record
    return host


def forbid_whole_store(monkeypatch):
    def forbidden(name):
        def read(*args, **kwargs):
            pytest.fail(f'login-expiry recovery read the whole history (Store.{name})')
        return read
    for name in WHOLE_STORE:
        monkeypatch.setattr(Store, name, forbidden(name))


def every_record(root):
    """Every stored record, read straight from the table (the oracle's own read, never the host's)."""
    with sqlite3.connect(root / 'host.sqlite3') as db:
        return [json.loads(text) for (text,) in db.execute('SELECT record FROM sessions ORDER BY rowid')]


def frames_of(rows):
    """The quota evidence today's rule reads from these rows: each stored-lane frame, canonical JSON, sorted."""
    return sorted(json.dumps({key: row.get(key) for key in FRAME_KEYS}, sort_keys=True) for row in rows
                  if row.get('last_rate_limit_info')
                  and (row.get('credential_binding') or {}).get('mode') != accounts.ANNUAL_OAUTH)


def choose(host, failed, rows):
    """The selection rule over these rows, as the host asks it (the same clock and expiry lookup)."""
    return RULE(failed, [json.loads(frame) for frame in frames_of(rows)], now=NOW,
                expiry_lookup=lambda bound: accounts.known_login_expiry(bound, root=host.root))


def label(peer):
    return None if peer is None else peer['label']


def recording(monkeypatch):
    """Record the quota evidence each recovery hands the real rule."""
    handed = []

    def rule(failed, frames, **kwargs):
        handed.append(sorted(json.dumps(frame, sort_keys=True) for frame in frames))
        return RULE(failed, frames, **kwargs)

    monkeypatch.setattr(accounts, 'recovery_peer', rule)
    return handed


def drive(host, failed):
    """One recovery asked while the Catalog does not serve, with the Catalog's own runner (and, under group sync, the
    Syncer's own serve part) and a loop task that beats every millisecond; then one asked once it serves. The
    recovery is asked before the runner starts, so it begins waiting while nothing is ready, and every step of the
    Catalog's work is counted with the task that ran it."""
    async def body():
        runner = next(part for part in host.serve_parts if type(part).__name__ == '_Runner')
        group = getattr(host, 'syncer', None)
        if group is not None:
            await group.start()  # group sync's own cycles, as Host.serve starts them (first)
        beats, steps = [], []
        real_step = host.catalog.step

        def step(*args, **kwargs):
            steps.append(asyncio.current_task())
            return real_step(*args, **kwargs)

        async def heartbeat():
            while True:
                beats.append((time.monotonic(), host.catalog.ready))
                await asyncio.sleep(0.001)

        host.catalog.step = step
        beating = asyncio.ensure_future(heartbeat())
        asked = asyncio.ensure_future(host.expiry_peer(failed))
        await runner.start()  # the Catalog's own background work, as Host.serve starts it
        started = time.monotonic()
        try:
            before = await asyncio.wait_for(asked, 120)
            ended = time.monotonic()
            assert host.catalog.serving()
            after = await host.expiry_peer(failed)
            return types.SimpleNamespace(before=before, after=after, runner=runner.task, steps=steps,
                                         asked=asked, beats=[b for b in beats if started <= b[0] <= ended])
        finally:
            beating.cancel()
            await asyncio.gather(beating, return_exceptions=True)
            await runner.stop()
            del host.catalog.step
            if group is not None:
                group.close()
    return asyncio.run(body())


def test_login_expiry_during_a_first_build_never_fills_the_history_inventory(tmp_path, monkeypatch):
    """Audit 1 F3's reproduction ([ap:LMESYF]), the inventory's readers forbidden: 5,400 retained records of 12,000
    retained characters each, a first build owed, no quota frame."""
    root = tmp_path / 'state'
    bare_write(root, [finished(index + 1, title=f'Audit fixture {index}', at=NOW - 10, payload=12_000)
                      for index in range(5400)])
    host = open_host(root)
    try:
        assert not host.catalog.ready and host.store.inventory is None
        forbid_whole_store(monkeypatch)
        seen = []
        monkeypatch.setattr(accounts, 'recovery_peer', lambda failed, frames, **kwargs: seen.append(len(frames)))
        assert asyncio.run(host.expiry_peer({'label': 'fixture'})) is None
        assert seen == [0] and host.catalog.serving() and host.store.inventory is None
    finally:
        close(host)


@pytest.fixture(params=['inline', 'group'])
def sync(request):
    """Each host this test opens starts in this sync mode (line R2's scratch-host override)."""
    previous = syncer.start_override(request.param)
    yield request.param
    syncer.start_override(previous)


@pytest.mark.parametrize('window', ['first_build', 'repair', 'stale'])
def test_the_recovery_waits_for_the_catalogs_runner_and_chooses_as_the_rule_over_every_record(
        tmp_path, monkeypatch, peers, window, sync):
    failed = binding(peers[0])
    root = tmp_path / 'state'
    host = window_host(root, peers, window)
    try:
        assert (host.syncer is not None) == (sync == 'group')
        assert not host.catalog.serving() and host.store.inventory is None
        forbid_whole_store(monkeypatch)
        stored = every_record(root)
        rule = choose(host, failed, stored)
        early = choose(host, failed, host.catalog.answer('quota', {})['stored'])  # the cards as they stand now
        assert label(rule) == 'work' and label(early) == ('third' if window == 'first_build' else None)
        handed = recording(monkeypatch)
        run = drive(host, failed)
        assert run.before == run.after == rule  # asked before readiness and after: the rule's peer, never `early`
        assert handed == [frames_of(stored)] * 2  # the same evidence both times: every record's frames
        assert run.steps and all(task is run.runner for task in run.steps)  # the Catalog's runner did the work
        assert any(not ready for _, ready in run.beats) and len(run.beats) >= 3  # the loop ran on while it waited
        assert host.store.inventory is None
    finally:
        shut(host)


def test_live_sessions_overlay_the_candidates_before_and_after_readiness(tmp_path, monkeypatch, peers):
    failed, third = binding(peers[0]), peers[2]
    root = tmp_path / 'state'
    stored_copy = framed(0xF004, third, 100, NOW - 900)
    host = window_host(root, peers, 'first_build', extra=[stored_copy])
    live = framed(0xF004, third, 20, NOW - 30)  # third's newest frame, held only in this core's memory so far
    host.sessions[live['native_uuid']] = types.SimpleNamespace(record=live, settled_since=None,
                                                               collection_in_progress=False)
    try:
        forbid_whole_store(monkeypatch)
        stored = every_record(root)
        overlaid = {row['native_uuid']: row for row in stored}
        overlaid[live['native_uuid']] = live
        rule = choose(host, failed, overlaid.values())
        assert label(rule) == 'third' and label(choose(host, failed, stored)) == 'work'  # the overlay decides
        handed = recording(monkeypatch)
        run = drive(host, failed)
        assert run.before == run.after == rule and handed == [frames_of(overlaid.values())] * 2
        assert host.store.inventory is None
    finally:
        host.sessions.clear()
        close(host)


def measure(base, peers, monkeypatch, history):
    """One recovery during a first build of ``history`` retained records with the Catalog's runner: the statements
    and record decodes its own steps ran, what the store kept, and the peer."""
    base.mkdir(parents=True, exist_ok=True)
    root = base / 'state'
    host = window_host(root, peers, 'first_build', history=history)
    failed = binding(peers[0])
    statements, decoded = [], []
    real_decode = Store.decode_session

    def mine():
        try:
            return asyncio.current_task() is current['asked']
        except RuntimeError:  # no loop in this thread (the rule runs off the loop): not a step of the recovery's
            return False

    def decode(raw):
        if mine():
            decoded.append(raw)
        return real_decode(raw)

    def traced(sql):
        if mine():
            statements.append(re.sub(r"'[^']*'|-?\d+(\.\d+)?(e[+-]?\d+)?", '?', ' '.join(sql.split())))

    current = {'asked': None}
    monkeypatch.setattr(Store, 'decode_session', staticmethod(decode))

    async def body():
        runner = next(part for part in host.serve_parts if type(part).__name__ == '_Runner')
        current['asked'] = asked = asyncio.ensure_future(host.expiry_peer(failed))
        host.store.db.set_trace_callback(traced)
        await runner.start()
        try:
            return await asyncio.wait_for(asked, 120)
        finally:
            host.store.db.set_trace_callback(None)
            await runner.stop()
    try:
        peer = asyncio.run(body())
        return {'statements': statements, 'decoded': len(decoded), 'inventory': host.store.inventory,
                'kept': len(host.store.session_cache), 'peer': label(peer)}
    finally:
        monkeypatch.setattr(Store, 'decode_session', staticmethod(real_decode))
        close(host)


def test_retained_history_changes_neither_this_paths_reads_nor_what_it_keeps(tmp_path, monkeypatch, peers):
    """The same answer at 40 and 1,200 retained records, from the same reads: the recovery's own steps run the same
    statements and decode only the quota candidates, and nothing is kept in memory."""
    small, large = (measure(tmp_path / f'history-{n}', peers, monkeypatch, n) for n in (40, 1200))
    print(json.dumps({'statements': len(small['statements']), 'decoded': small['decoded']}))
    assert small == large
    assert small['peer'] == 'work' and small['inventory'] is None and small['kept'] == 0
    assert small['decoded'] == 3  # the three frame records the quota candidates name, whatever the history


def test_a_catalog_held_not_serving_keeps_the_recovery_waiting_never_on_the_old_path(tmp_path, monkeypatch, peers):
    """Nothing owed and still not ready (line A's oracle comparison holds a Catalog so): the recovery waits for it
    to serve and never answers from the whole store or from cards it cannot vouch for."""
    failed = binding(peers[0])
    root = tmp_path / 'state'
    host = window_host(root, peers, 'repair')
    try:
        assert host.catalog.run_pending(budget=60)
        forbid_whole_store(monkeypatch)
        host.catalog.ready = False

        async def body():
            asked = asyncio.ensure_future(host.expiry_peer(failed))
            await asyncio.sleep(0.3)
            assert not asked.done()  # still waiting: no answer from the old path
            host.catalog.ready = True
            return await asyncio.wait_for(asked, 30)
        assert asyncio.run(body()) == choose(host, failed, every_record(root))
        assert host.store.inventory is None
    finally:
        close(host)


def test_a_host_stopping_mid_build_never_reads_the_whole_store(tmp_path, monkeypatch, peers):
    """A host that starts stopping while the Catalog builds refuses, as ``Host.catalog_built`` refuses a v1 list
    then (its launch would refuse the resume as well); it never reads the whole store instead."""
    host = window_host(tmp_path / 'state', peers, 'first_build', history=40)
    try:
        forbid_whole_store(monkeypatch)
        host.stopping = True
        with pytest.raises(RuntimeError, match='host stopping'):
            asyncio.run(host.expiry_peer(binding(peers[0])))
        assert host.store.inventory is None
    finally:
        host.stopping = False
        close(host)
