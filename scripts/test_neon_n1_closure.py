"""P4 rev 2.8 §6.1 N1.1 (the events cleanup [ap:AK9X3T]): the closure point, on store fixtures.

RED UNTIL N1.1 IS BUILT. These tests were written before the build (Desk-414, [ap:OZBLA5]: the host files wait for
2250HK/h2-4) so that the build starts from what a closed generation loses and what it keeps. They are not skipped and
not weakened to pass against today's code; the build runs them unchanged.

The contract, from the locked text (§6.1 N1.1 and its acceptance bullet; seam 7 of the index [ap:LV2G12] carries the
same closed-with-proof line as [binding]):

* A generation of execution E is closed with proof when E's current ``card/1`` (not ``writer.behind``) has that
  generation, ``process.state == 'absent'`` with ``absence_proved``, and ``close.state`` is not ``closing``; a
  generation below the card's generation is closed with proof too.
* When a generation is closed with proof, its ``hook`` rows, its ``hook_sha`` rows (keyed ``generation:sha256``), and
  its settled ``batch`` and ``control`` rows go, in bounded slices inside ``Host.maintain_working_store``'s 20 ms
  budget. Each slice selects by state, so a crash between deletes or a late queued hook is taken by the next slice.
* A batch still pending at the close stays until it settles. Every ``agy_events`` row stays until the forget.
  ``execution``, ``receipt``, ``native``, ``source``, ``result`` and ``call`` rows stay.
* Coverage: the execution record carries ``retired: {generations: [...], kinds: ['hook', 'hook_sha', 'batch',
  'control']}``, written by the record's own writer in the same batch as the slice's first delete for that generation;
  when the session is resident, through the live record, so its later save carries it. A generation already listed is
  never skipped while its rows remain.
* A keyed read of a retired kind for a retired generation answers ``event_not_retained`` (its named caller:
  ``_hook_emitted`` meeting a late emit acknowledgement); a reader of a removed row gets ``event_not_retained``.
* ``oc_telemetry.agy_steps`` returns the same steps before and after the closure: it reads ``hooks.bin``.

Store fixtures only: a real ``Host`` on a temporary root (inline, not serving: no socket, no ``agy`` process, no
restart), ``Path.home()`` a temporary home. Rows are written the way the host writes them (``Runtime.hook``: the raw
payload appended to the generation's ``hooks.bin``, then its ``native hook`` event, then the ``hook`` row and its
``hook_sha`` index row). Between maintenance passes the card is republished through the Runtime's own publisher, as
the live publisher does: a write to the record owes its card, and an owed card is never proof.
"""
import asyncio
import copy
import hashlib
import json
from pathlib import Path

import pytest

import oc_telemetry
from claude_headless import agy_reads
from claude_headless.agy_context import Transcript
from claude_headless.agy_delivery import canonical, sha
from claude_headless.antigravity import Native
from claude_headless.errors import EVENT_NOT_RETAINED, error_code
from claude_headless.store import Store, private_dir
from test_agy_context import model_row, record_at, source_at
from test_claude_projector_identity import close as close_host, host_in

UID = '0a1a1a1a-1a1a-4a1a-8a1a-1a1a1a1a1a1a'
OPEN_UID = '0b2b2b2b-2b2b-4b2b-8b2b-2b2b2b2b2b2b'
CONV = '0c3c3c3c-3c3c-4c3c-8c3c-3c3c3c3c3c3c'
OPEN_CONV = '0d4d4d4d-4d4d-4d4d-8d4d-4d4d4d4d4d4d'
BINDING = 'fixture-binding'
RETIRED_KINDS = ('hook', 'hook_sha', 'batch', 'control')
KEPT_KINDS = ('receipt', 'native', 'source', 'result', 'call')
PASSES = 60  # maintenance passes a test allows the closure to finish in (each pass: one 20 ms budget)


@pytest.fixture(autouse=True)
def fixture_home(tmp_path, monkeypatch):
    """Every ``~`` here is a temporary home: nothing reaches Dan's ``~/.gemini`` or host state."""
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: home))
    return home


# ---------------------------------------------------------------------------------------------------------------
# The fixture: one execution's rows, written as the host writes them, and what each generation must lose and keep.
# ---------------------------------------------------------------------------------------------------------------

class Neon:
    """One Neon execution in a fixture host's store. ``goes[g]`` is every row the closure of generation ``g`` takes
    (its hook, hook_sha, settled batch and control rows); ``stays`` every row it never takes (pending batches and the
    kept kinds); ``hooks[g]`` the hook rows as written, for the late-acknowledgement read."""

    def __init__(self, host, uid=UID, conv=CONV):
        self.host, self.store, self.uid, self.conv = host, host.store, uid, conv
        self.eid = 'agy-' + uid
        self.goes, self.stays, self.hooks = {}, set(), {}
        self.invocation = 0

    def run(self, generation):
        """The generation's run folder: ``‹root›/antigravity/‹host_uuid›/generation-‹g›`` (telemetry finds each
        generation's ``hooks.bin`` beside the execution root this way)."""
        return private_dir(self.store.root / 'antigravity' / self.uid / f'generation-{generation}')

    def record(self, generation, *, alive):
        """The execution record at ``generation``: closed with proof (owner gone, absence proved on owner evidence of
        this generation and run folder), or a live owner (process present)."""
        run = self.run(generation)
        witness = {'pid': 4242, 'start_ticks': '1', 'boot_id': 'fixture-boot'}
        return {'execution_id': self.eid, 'host_uuid': self.uid, 'generation': generation,
                'native_session_id': self.conv, 'state': 'closed', 'owner': 'owned' if alive else 'gone',
                'own_turn': 'idle', 'run_dir': str(run), 'process_witness': witness, 'context_epoch': 0,
                'context_binding_hash': hashlib.sha256(BINDING.encode()).hexdigest(),
                'owner_evidence': {'process_witness': witness, 'generation': generation, 'run_dir': str(run),
                                   'process_checked': True, 'process_absent': not alive, 'lock_held': False}}

    def put_record(self, generation, *, alive):
        self.store.agy_put('execution', self.uid, self.record(generation, alive=alive))

    def hook(self, generation, event, *, payload=None, goes=True):
        """One native hook exactly as ``Runtime.hook`` keeps it: the raw payload appended to the generation's
        ``hooks.bin``, then the ``native hook`` event pointing at it (offset, bytes, callback id), then the ``hook``
        row and its ``hook_sha`` index row keyed ``generation:sha256(raw)``."""
        self.invocation += 1
        payload = dict(payload or {}, hookEventName=event, conversationId=self.conv)
        payload.setdefault('invocationNum', self.invocation)
        raw = canonical(payload)
        fingerprint = sha(raw.encode())
        key = sha(canonical([generation, self.conv, 0, event, payload.get('initialNumSteps'),
                             payload.get('invocationNum'), fingerprint]).encode())
        offset = self.store.append_raw(self.run(generation) / 'hooks.bin', 'hooks', raw.encode() + b'\n')
        cursor = self.store.agy_event(self.uid, generation, 'native hook', {
            'event': event, 'offset': offset, 'bytes': len(raw.encode()) + 1, 'callback_id': key})
        response_text = canonical({})
        row = {'callback_id': key, 'instance_id': f'callback-{self.invocation}', 'raw_sha256': fingerprint,
               'generation': generation, 'event': event, 'payload': payload, 'cursor': cursor, 'state': 'observed',
               'response_text': response_text, 'response_sha256': sha(response_text.encode())}
        index_key = f'{generation}:{fingerprint}'
        with self.store.batch(defer_sync=True):
            self.store.agy_put('hook', self.uid, row, key)
            self.store.agy_put('hook_sha', self.uid, {'callback_id': key}, index_key)
        if goes:
            self.goes.setdefault(generation, set()).update({('hook', key), ('hook_sha', index_key)})
        self.hooks.setdefault(generation, []).append(row)
        return row

    def control(self, generation, rpc_id, method):
        """One ACP request with its committed response (``Native.rpc`` then ``Native.project``)."""
        self.store.agy_put('control', self.uid, {
            'rpc_id': rpc_id, 'method': method, 'request': {'jsonrpc': '2.0', 'id': rpc_id, 'method': method},
            'status': 'responded', 'generation': generation, 'offset': 0, 'bytes': 1, 'redacted_bootstrap': False,
            'possible_write': True, 'written': True, 'written_at': 1.0,
            'response': {'jsonrpc': '2.0', 'id': rpc_id, 'result': {}}, 'response_cursor': 1,
            'response_at': 1.0}, rpc_id)
        self.goes.setdefault(generation, set()).add(('control', rpc_id))

    def batch(self, generation, batch_id, state):
        """One delivery batch (``Delivery.prepare``) in ``state`` with its one result. ``delivered`` is settled and
        goes with its generation; ``prepared`` and ``emitted`` (native acceptance not yet observed) are pending and
        stay until they settle. The result row is a kept kind either way."""
        result_id = f'result-{batch_id}'
        result_state = {'delivered': 'delivered', 'prepared': 'prepared', 'emitted': 'emitted'}[state]
        response = {'injectSteps': [{'userMessage': 'fixture'}]}
        with self.store.batch(defer_sync=True):
            self.store.agy_put('result', self.uid, {
                'kind': 'result', 'result_id': result_id, 'state': result_state, 'required': False,
                'generation': generation, 'batch_id': batch_id, 'route': 'injected'}, result_id)
            self.store.agy_put('batch', self.uid, {
                'batch_id': batch_id, 'native_session_id': self.conv, 'generation': generation, 'context_epoch': 0,
                'callback': {'hookEventName': 'PreInvocation'}, 'after_step': 0, 'native_prefix': {'ok': True},
                'watermark': 1, 'result_ids': [result_id], 'response': response,
                'response_sha256': sha(canonical(response).encode()), 'state': state,
                'reason': 'fixture'}, batch_id)
        self.stays.add(('result', result_id))
        if state == 'delivered':
            self.goes.setdefault(generation, set()).add(('batch', batch_id))
        else:
            self.stays.add(('batch', batch_id))

    def kept(self, generation):
        """One row of every kind that stays until the forget, and the generation's process exit event."""
        bodies = {
            'receipt': {'kind': 'receipt', 'message_uuid': f'message-{generation}', 'generation': generation,
                        'rpc_id': f'rpc-{generation}-prompt', 'written': True, 'responded': True},
            'native': {'kind': 'native', 'generation': generation, 'native_session_id': self.conv,
                       'normalized': {'step_index': generation, 'cursor': str(generation), 'type': 'USER_INPUT'}},
            'source': {'kind': 'source', 'generation': generation},
            'call': {'kind': 'call', 'generation': generation, 'tool_call_id': f'call-{generation}'},
        }
        for kind, body in bodies.items():
            key = f'{kind}-{generation}'
            self.store.agy_put(kind, self.uid, body, key)
            self.stays.add((kind, key))
        self.store.agy_event(self.uid, generation, 'process_exit', {'exit_code': 0}, at=1_796_571_000.0 + generation)

    def seed_generation(self, generation):
        """Every kind of row a generation writes: two hooks, two answered controls, one settled and two pending
        batches, and one row of each kind that stays."""
        self.hook(generation, 'PreInvocation', payload={'initialNumSteps': 1})
        self.hook(generation, 'Stop', payload={'fullyIdle': True})
        self.control(generation, f'rpc-{generation}-new', 'session/new')
        self.control(generation, f'rpc-{generation}-prompt', 'session/prompt')
        self.batch(generation, f'batch-{generation}-delivered', 'delivered')
        self.batch(generation, f'batch-{generation}-prepared', 'prepared')
        self.batch(generation, f'batch-{generation}-emitted', 'emitted')
        self.kept(generation)

    # -- reading it back ------------------------------------------------------------------------------------------

    def rows(self):
        """Every agy_records row of this execution but the execution row: {(kind, key): body text}."""
        return {(kind, key): body for kind, key, body in self.store.db.execute(
            "SELECT kind, record_key, body FROM agy_records WHERE host_uuid=? AND kind!='execution'", (self.uid,))}

    def events(self):
        return [tuple(row) for row in self.store.db.execute(
            'SELECT seq, host_uuid, generation, time, kind, body FROM agy_events WHERE host_uuid=? ORDER BY seq',
            (self.uid,))]

    def stored(self):
        return self.store.agy_get('execution', self.uid)

    def hooks_bin(self):
        root = self.store.root / 'antigravity' / self.uid
        return {path.relative_to(root).as_posix(): path.read_bytes() for path in sorted(root.rglob('hooks.bin'))}

    def card_generation(self):
        answer = agy_reads.stored_card_answer(self.store.db, self.eid)
        return answer['card'].get('generation') if answer and isinstance(answer.get('card'), dict) else None


def retired_of(record):
    """The execution record's coverage, as (sorted generations, sorted kinds); fails plainly when it is absent."""
    retired = record.get('retired')
    assert isinstance(retired, dict), f'the execution record carries no retired coverage (§6.1 N1.1 clause 2): {retired!r}'
    assert isinstance(retired.get('generations'), list) and isinstance(retired.get('kinds'), list), retired
    return sorted(retired['generations']), sorted(retired['kinds'])


def without_retired(record):
    return {key: value for key, value in record.items() if key != 'retired'}


async def publish(host, *uids):
    """The Runtime's own publisher, as the live one runs between maintenance passes: an owed card is computed and
    stored (compare-and-set); a records write in between owes it again, so it is asked until it is current."""
    for uid in uids:
        for _ in range(5):
            if not agy_reads.card_owed(host.store.db, uid):
                break
            await host.antigravity.publish(uid)
        assert not agy_reads.card_owed(host.store.db, uid), f'card of {uid} still owed after publication'


async def maintain(host, *uids, passes=PASSES, until=None):
    """Run ``Host.maintain_working_store`` the way its timer does, the publisher catching up between passes, until
    ``until()`` holds or ``passes`` run out. A pass that answers ``error`` fails at once with its errors."""
    answers = []
    for _ in range(passes):
        answer = await host.maintain_working_store()
        answers.append(answer)
        assert answer.get('status') != 'error', answer
        await publish(host, *uids)
        if until is not None and until():
            break
    return answers


def make_host(tmp_path):
    """A scratch Host for the closure proofs: inline row_sets projection is retired, so the Host runs its file rows
    mode; closure/retirement is a Neon-record fact and runs in maintain_working_store's shared slice regardless of
    whether the Projector child is serving."""
    return host_in(tmp_path, 'file')


def closed_execution(host, generation=2):
    """An execution whose current generation is closed with proof, every kind seeded for it."""
    neon = Neon(host)
    neon.put_record(generation, alive=False)
    neon.seed_generation(generation)
    return neon


def taken(neon, generation):
    """Whether every row the closure of ``generation`` takes is gone."""
    rows = neon.rows()
    return not any(row in rows for row in neon.goes.get(generation, ()))


# ---------------------------------------------------------------------------------------------------------------
# What a closed generation loses and what it keeps.
# ---------------------------------------------------------------------------------------------------------------

def test_closed_generation_loses_hook_hook_sha_settled_batch_and_control_and_keeps_the_rest(tmp_path):
    """§6.1 N1.1 and its acceptance bullet: after a generation's close with proof its hook, hook_sha, settled batch
    and control rows are gone and ``retired.generations`` names it; a pending batch stays; every agy_events row is
    present; execution, receipt, native, source, result and call stay; ``hooks.bin`` is untouched and
    ``oc_telemetry.agy_steps`` returns the same steps before and after."""
    host = make_host(tmp_path)

    async def scenario():
        neon = closed_execution(host)
        await publish(host, UID)
        assert agy_reads.closed_with_proof(host.store.db, UID)  # the fixture reads closed with proof
        rows_before, events_before, bins_before = neon.rows(), neon.events(), neon.hooks_bin()
        record_before = neon.stored()
        assert all(row in rows_before for row in neon.goes[2] | neon.stays)
        telemetry = {'sid': neon.eid, 'host_db': str(host.store.root / 'host.sqlite3')}
        steps_before = oc_telemetry.agy_steps(telemetry, use_cache=False)

        await maintain(host, UID, until=lambda: taken(neon, 2))

        rows_after = neon.rows()
        assert not [row for row in neon.goes[2] if row in rows_after], 'the closed generation keeps retired rows'
        for row in neon.stays:  # pending batches, and every kept kind, byte for byte
            assert rows_after.get(row) == rows_before[row], row
        assert set(rows_after) == neon.stays  # nothing else was taken, nothing appeared
        events_after = neon.events()
        assert all(event in events_after for event in events_before), 'an agy_events row went before the forget'
        assert neon.hooks_bin() == bins_before  # the telemetry path is files: untouched
        record = neon.stored()
        assert retired_of(record) == ([2], sorted(RETIRED_KINDS))
        assert without_retired(record) == without_retired(record_before)
        assert oc_telemetry.agy_steps(telemetry, use_cache=False) == steps_before

    try:
        asyncio.run(scenario())
    finally:
        close_host(host)


def test_a_generation_below_the_cards_generation_is_closed_while_the_current_one_runs(tmp_path):
    """A generation below the card's generation is closed with proof (a resume starts only after checked owner
    absence): its rows go while the current generation runs, and the current generation's rows all stay."""
    host = make_host(tmp_path)

    async def scenario():
        neon = Neon(host)
        neon.put_record(1, alive=False)
        neon.seed_generation(1)
        neon.put_record(2, alive=True)  # resumed: generation 2 has a live owner
        neon.seed_generation(2)
        await publish(host, UID)
        assert neon.card_generation() == 2 and not agy_reads.closed_with_proof(host.store.db, UID)
        rows_before, events_before = neon.rows(), neon.events()

        await maintain(host, UID, until=lambda: taken(neon, 1))

        rows_after = neon.rows()
        assert not [row for row in neon.goes[1] if row in rows_after], 'generation 1 is closed with proof'
        for row in neon.goes[2] | neon.stays:  # the running generation loses nothing; nothing kept goes
            assert rows_after.get(row) == rows_before[row], row
        assert all(event in neon.events() for event in events_before)
        assert retired_of(neon.stored()) == ([1], sorted(RETIRED_KINDS))

    try:
        asyncio.run(scenario())
    finally:
        close_host(host)


def test_an_open_generation_loses_nothing(tmp_path):
    """The closure point is a fact on the card, not an age: a generation whose process is present keeps every row,
    and its record gains no coverage."""
    host = make_host(tmp_path)

    async def scenario():
        neon = Neon(host)
        neon.put_record(1, alive=True)
        neon.seed_generation(1)
        await publish(host, UID)
        assert not agy_reads.closed_with_proof(host.store.db, UID)
        rows_before, record_before = neon.rows(), neon.stored()

        await maintain(host, UID, passes=5)

        assert neon.rows() == rows_before
        assert 'retired' not in neon.stored() and neon.stored() == record_before

    try:
        asyncio.run(scenario())
    finally:
        close_host(host)


def test_resident_session_carries_retired_through_its_own_save(tmp_path):
    """When the session is resident the slice mutates the live in-memory record and saves it through the session's
    own save, so the resumed session's later save carries ``retired`` instead of erasing it."""
    host = make_host(tmp_path)

    async def scenario():
        neon = Neon(host)
        neon.put_record(1, alive=False)
        neon.seed_generation(1)
        neon.put_record(2, alive=True)
        neon.seed_generation(2)
        live = neon.stored()
        session = Native(host.antigravity, live, BINDING, None)
        host.antigravity.sessions[UID] = session
        await publish(host, UID)
        assert neon.card_generation() == 2

        await maintain(host, UID, until=lambda: taken(neon, 1))

        assert taken(neon, 1)
        assert host.antigravity.sessions[UID] is session and session.record is live  # the live record, mutated
        assert retired_of(live) == ([1], sorted(RETIRED_KINDS))
        assert retired_of(neon.stored()) == ([1], sorted(RETIRED_KINDS))
        # The resumed session's next ordinary save writes its whole record: the coverage survives it.
        live['own_turn'] = 'running'
        session.save()
        stored = neon.stored()
        assert stored['own_turn'] == 'running'
        assert retired_of(stored) == ([1], sorted(RETIRED_KINDS))

    try:
        asyncio.run(scenario())
    finally:
        close_host(host)


# ---------------------------------------------------------------------------------------------------------------
# Selection by state: a pending batch, a crash between deletes, a late queued hook.
# ---------------------------------------------------------------------------------------------------------------

def test_pending_batch_stays_until_it_settles_then_the_next_slice_takes_it(tmp_path):
    """A batch still pending at the close (an operator's forced close or a crash can leave one) stays; once it
    settles, the next slice finds it by state and takes it. The coverage names the generation once."""
    host = make_host(tmp_path)

    async def scenario():
        neon = closed_execution(host)
        await publish(host, UID)
        await maintain(host, UID, until=lambda: taken(neon, 2))
        assert taken(neon, 2)
        pending = ('batch', 'batch-2-prepared')
        assert pending in neon.rows()

        batch = neon.store.agy_get('batch', UID, 'batch-2-prepared')
        batch.update(state='delivered', reason='fixture: settled after the close')  # Delivery.reconcile's write
        neon.store.agy_put('batch', UID, batch, 'batch-2-prepared')
        await publish(host, UID)
        await maintain(host, UID, until=lambda: pending not in neon.rows())

        rows = neon.rows()
        assert pending not in rows
        assert ('batch', 'batch-2-emitted') in rows  # still pending: still kept
        assert ('result', 'result-batch-2-prepared') in rows  # results are a kept kind
        assert retired_of(neon.stored()) == ([2], sorted(RETIRED_KINDS))

    try:
        asyncio.run(scenario())
    finally:
        close_host(host)


def test_crash_between_deletes_and_a_late_queued_hook_are_taken_by_the_next_slice(tmp_path):
    """Each slice selects by state, never by the coverage list: rows left by a crash after a generation's first
    delete (``retired`` already names it) are still taken, and so is a hook queued before the close and written after
    it. Its event and its ``hooks.bin`` bytes stay; the generation is listed once."""
    host = make_host(tmp_path)

    async def scenario():
        neon = closed_execution(host)
        # The state a crash leaves after the first slice's commit: the coverage written, rows remaining.
        record = neon.stored()
        record['retired'] = {'generations': [2], 'kinds': list(RETIRED_KINDS)}
        neon.store.agy_put('execution', UID, record)
        await publish(host, UID)
        assert agy_reads.closed_with_proof(host.store.db, UID)

        await maintain(host, UID, until=lambda: taken(neon, 2))
        assert taken(neon, 2), 'a generation already listed in retired was skipped while its rows remained'
        assert retired_of(neon.stored()) == ([2], sorted(RETIRED_KINDS))

        # A late queued hook of the closed generation, written after the closure (Runtime.hook binds the current
        # generation, so it is admitted): the next slice takes its rows; its event and bytes stay.
        late = neon.hook(2, 'PostInvocation', payload={'late': True})
        late_event = neon.events()[-1]
        bins = neon.hooks_bin()
        await publish(host, UID)
        await maintain(host, UID, until=lambda: taken(neon, 2))

        assert taken(neon, 2), 'the late hook of a closed generation was not taken by the next slice'
        assert ('hook', late['callback_id']) not in neon.rows()
        assert late_event in neon.events() and neon.hooks_bin() == bins
        assert retired_of(neon.stored()) == ([2], sorted(RETIRED_KINDS))

    try:
        asyncio.run(scenario())
    finally:
        close_host(host)


# ---------------------------------------------------------------------------------------------------------------
# The budget and the coverage's transaction.
# ---------------------------------------------------------------------------------------------------------------

def test_closure_slice_runs_inside_the_passes_budget_never_after_it(tmp_path):
    """The slices run inside ``Host.maintain_working_store``'s 20 ms budget: a pass whose budget is already spent
    when the slice's turn comes deletes nothing and writes no coverage; the next passes, with time, finish the job."""
    host = make_host(tmp_path)

    async def scenario():
        neon = closed_execution(host)
        await publish(host, UID)
        rows_before, record_before = neon.rows(), neon.stored()
        real = host.monotonic
        reads = []

        def spent():  # the pass reads its start, then every later reading is past the deadline
            reads.append(1)
            return 0.0 if len(reads) == 1 else 1e9
        host.monotonic = spent
        try:
            answer = await host.maintain_working_store()
        finally:
            host.monotonic = real
        assert answer.get('status') != 'error', answer
        assert neon.rows() == rows_before and neon.stored() == record_before

        await maintain(host, UID, until=lambda: taken(neon, 2))
        assert taken(neon, 2)
        assert retired_of(neon.stored()) == ([2], sorted(RETIRED_KINDS))

    try:
        asyncio.run(scenario())
    finally:
        close_host(host)


def test_coverage_is_written_in_the_same_transaction_as_the_first_delete(tmp_path, monkeypatch):
    """``retired`` is written by the record's own writer in the same batch as the slice's first delete for that
    generation: when that write fails, the delete rolls back with it, so no row is ever gone without its coverage."""
    host = make_host(tmp_path)
    fired = []
    original = Store._agy_write_batch

    def failing(self, items):
        from claude_headless import host_enums
        for item in items:
            item = item if isinstance(item, host_enums.AgyEncodedPut) else host_enums.AgyEncodedPut(*item)
            if item.kind == 'execution' and item.host_uuid == UID and '"retired"' in item.text:
                fired.append(item.key)
                raise OSError('fixture: the coverage write fails')
        return original(self, items)

    async def scenario():
        neon = closed_execution(host)
        await publish(host, UID)
        rows_before = neon.rows()
        monkeypatch.setattr(Store, '_agy_write_batch', failing)
        try:
            for _ in range(PASSES):
                await host.maintain_working_store()  # its own error answer is expected here
                if fired:
                    break
        finally:
            monkeypatch.setattr(Store, '_agy_write_batch', original)
        assert fired, 'the coverage was not written through the record writer (Store._agy_write_batch) in any pass'
        assert neon.rows() == rows_before, 'rows of the generation went in a transaction whose coverage failed'
        assert 'retired' not in neon.stored()

        await publish(host, UID)
        await maintain(host, UID, until=lambda: taken(neon, 2))
        assert taken(neon, 2) and retired_of(neon.stored()) == ([2], sorted(RETIRED_KINDS))

    try:
        asyncio.run(scenario())
    finally:
        close_host(host)


# ---------------------------------------------------------------------------------------------------------------
# The reader of a removed row: a typed answer, never a crash.
# ---------------------------------------------------------------------------------------------------------------

def outcome(call):
    """A reader's outcome without judging it: ``('answer', value)`` or ``('error', exception)``."""
    try:
        return 'answer', call()
    except Exception as error:  # noqa: BLE001 -- judged by the caller
        return 'error', error


async def outcome_of(awaitable):
    try:
        return 'answer', await awaitable
    except Exception as error:  # noqa: BLE001 -- judged by the caller
        return 'error', error


def is_not_retained(result):
    """``answers event_not_retained``: the coded error the wire returns as ``{code: 'event_not_retained'}``, or an
    answer carrying that code. Any other exception is a crash; any other answer is not the typed answer."""
    kind, value = result
    if kind == 'error':
        assert error_code(value) == EVENT_NOT_RETAINED, f'a crash, not a typed answer: {type(value).__name__}: {value}'
        return
    assert isinstance(value, dict) and EVENT_NOT_RETAINED in (value.get('code'), value.get('reason')), value
    assert value.get('emitted') is not True, value


def test_late_emit_acknowledgement_for_a_retired_generation_answers_event_not_retained(tmp_path):
    """The one keyed reader of a retired kind: ``_hook_emitted`` meeting a late emit acknowledgement for a hook of a
    retired generation answers ``event_not_retained`` and writes nothing. A generation still open keeps today's
    answers: an owned hook is emitted, an unknown callback is not owned (no typed retirement claim)."""
    host = make_host(tmp_path)

    async def scenario():
        neon = closed_execution(host)
        hook = neon.hooks[2][0]
        other = Neon(host, OPEN_UID, OPEN_CONV)
        other.put_record(1, alive=True)
        open_hook = other.hook(1, 'PreInvocation', payload={'initialNumSteps': 1})
        await publish(host, UID, OPEN_UID)
        await maintain(host, UID, OPEN_UID, until=lambda: taken(neon, 2))
        assert taken(neon, 2)

        runtime = host.antigravity
        rows, record = neon.rows(), neon.stored()
        acknowledgement = {'execution_id': neon.eid, 'generation': 2, 'binding': BINDING,
                           'callback_id': hook['callback_id'], 'instance_id': hook['instance_id'],
                           'response_sha256': hook['response_sha256']}
        is_not_retained(await outcome_of(runtime.dispatch('_hook_emitted', **acknowledgement)))
        assert neon.rows() == rows and neon.stored() == record  # nothing written for a retired hook

        # The open generation: today's answers, unchanged.
        emitted = await runtime.dispatch('_hook_emitted', execution_id=other.eid, generation=1, binding=BINDING,
                                         callback_id=open_hook['callback_id'], instance_id=open_hook['instance_id'],
                                         response_sha256=open_hook['response_sha256'])
        assert emitted == {'emitted': True, 'native_acceptance': False}
        unknown = await runtime.dispatch('_hook_emitted', execution_id=other.eid, generation=1, binding=BINDING,
                                         callback_id='not-a-retained-callback', instance_id='nobody',
                                         response_sha256=open_hook['response_sha256'])
        assert unknown.get('emitted') is False and EVENT_NOT_RETAINED not in (unknown.get('code'), unknown.get('reason'))

    try:
        asyncio.run(scenario())
    finally:
        close_host(host)


STAMP = '2026-12-07T06:00:00Z'


def tool_execution(host, tmp_path):
    """Generation 1 with two committed tool steps (native rows in the kept order, as ``Transcript.observe`` admits
    them) and each step's PreToolUse and PostToolUse hooks written as ``Runtime.hook`` writes them; then closed with
    proof."""
    neon = Neon(host)
    record = record_at(tmp_path, native=CONV)
    record.update(neon.record(1, alive=True), model=record['model'], choices=record['choices'])
    host.store.agy_put('execution', UID, record)
    calls = {2: {'id': 'native-call-2', 'name': 'mcp_workflowy_node',
                 'args': {'verb': 'read', 'params': {'node_handle': 'fixture record', 'limit': 8}}},
             3: {'id': 'native-call-3', 'name': 'run_command',
                 'args': {'CommandLine': 'printf fixture', 'Cwd': '/fixture workspace'}}}
    rows = [
        {'step_index': 0, 'status': 'DONE', 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT',
         'content': '<USER_REQUEST>\nInspect the fixture.\n</USER_REQUEST>', 'created_at': STAMP},
        model_row(1, content='Calling two tools.', created_at=STAMP,
                  tool_calls=[{'name': call['name'], 'args': call['args']} for call in calls.values()]),
        {'step_index': 2, 'status': 'DONE', 'type': 'GENERIC', 'source': 'MODEL', 'content': 'Node output.',
         'created_at': STAMP},
        {'step_index': 3, 'status': 'DONE', 'type': 'GENERIC', 'source': 'MODEL', 'content': 'Command output.',
         'created_at': STAMP},
        model_row(4, content='Done.', created_at=STAMP),
    ]
    observed = Transcript(host.store, record).observe(source_at(tmp_path, record, rows))
    assert observed['ok'] and observed['last_step'] == 4, observed
    for step, call in calls.items():
        for event in ('PreToolUse', 'PostToolUse'):
            neon.hook(1, event, payload={'stepIdx': step, 'toolCall': copy.deepcopy(call),
                                         **({'result': 'Fixture callback result.'} if event == 'PostToolUse' else {})})
    record = neon.stored()
    record.update(neon.record(1, alive=False), model=record['model'], choices=record['choices'])
    host.store.agy_put('execution', UID, record)
    return neon, calls


def test_app_tool_step_of_a_retired_generation_keeps_its_evidence_or_says_event_not_retained(tmp_path):
    """The acceptance bullet's last clause, on the Manager App's Neon tool-step reader: ``agy_reads.events_page``
    (the conversation page) and ``agy_reads.tool_step_read`` (the Inspect snapshot) name each tool step, give its
    native call id and canonical original arguments from that step's own generation's PreToolUse/PostToolUse hook
    rows (``agy_reads._step_evidence``, added by 6dba59ab on 12-07, after the locked text's reader inventory was
    verified at 404b7d5c). After the closure those rows are gone. The reader of a removed row gets
    ``event_not_retained``: so each step either still reads the same evidence (from ``hooks.bin`` through the kept
    ``native hook`` events, as telemetry does) or says ``event_not_retained``; it never silently reads
    ``unknown tool``. The page itself still answers: its rows are retained."""
    host = make_host(tmp_path)

    async def scenario():
        neon, calls = tool_execution(host, tmp_path)
        await publish(host, UID)
        assert agy_reads.closed_with_proof(host.store.db, UID)
        db = host.store.db

        def page():
            return {row['step_index']: row for row in agy_reads.events_page(db, neon.eid)['rows'] if row['calls']}

        def snapshot(step):
            return agy_reads.tool_step_read(db, neon.eid, native_session_id=CONV, step_index=step, block=0)

        before = page()
        assert sorted(before) == sorted(calls)
        for step, call in calls.items():  # today the hooks enrich each step
            assert before[step]['calls'][0]['name'] == call['name']
            assert before[step]['calls'][0]['nativeCallId'] == call['id']
        snapshots = {step: snapshot(step) for step in calls}

        await maintain(host, UID, until=lambda: taken(neon, 1))
        assert taken(neon, 1)  # the locked closure took the tool hooks

        after = page()
        assert sorted(after) == sorted(calls)
        for step in calls:
            row = after[step]
            assert row['calls'] == before[step]['calls'] or EVENT_NOT_RETAINED in json.dumps(row), (
                f'step {step} silently lost its hook evidence: {row["calls"]}')
            kind, value = outcome(lambda: snapshot(step))
            if kind == 'error':
                assert error_code(value) == EVENT_NOT_RETAINED, f'a crash, not a typed answer: {value!r}'
            else:
                assert value == snapshots[step] or EVENT_NOT_RETAINED in json.dumps(value), (
                    f'step {step} snapshot silently lost its hook evidence: {value["call"]}')

    try:
        asyncio.run(scenario())
    finally:
        close_host(host)
