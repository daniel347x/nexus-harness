/* U28 P3 acceptance on the actual desktop shell and shared conversation owners.
 * The VM supplies DOM mechanics and inert protocol actors, never a second model.
 * Pending/failure preserve the paused place; successful Reconnect follows newest.
 */
'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const D = require('./u23-desktop-fixture.cjs');
const {fixture, capture, copy, fresh, held, pathFor, retained, unchangedView} = D;

const phases = f => ({
  ...capture(f),
  accounting:copy(f.model.snapshot().accounting),
  reading:copy(f.model.snapshot().reading),
});
const acquisition = request => request.path === '/api/conversation/binding' ||
  /^\/api\/(?:claude|opencode|history)\/events$/.test(request.path) && !request.query.lean;
const historyReads = (f, at) => f.requests.slice(at).filter(request =>
  /^\/api\/(?:claude|opencode|history)\/events$/.test(request.path) && !request.query.lean);
const lists = (f, at) => f.requests.slice(at).filter(request =>
  request.path === '/api/claude/sessions' && request.query.role !== 'Manager' ||
  request.path === '/api/opencode/programs');

function keepPending(f, before) {
  retained(f, before);
  assert.deepEqual(copy(f.model.snapshot().coverage), before.coverage,
    'Pending Reconnect keeps the complete resident range');
  assert.deepEqual(copy(f.model.snapshot().follow), before.follow,
    'Pending Reconnect keeps the paused or Following choice');
  assert.equal(f.el('history-viewport').scrollTop, before.scroll,
    'Pending Reconnect keeps the reading place');
  assert.deepEqual(copy(f.model.snapshot().accounting), before.accounting,
    'Pending Reconnect does not discard accounted resident bytes');
}

function keepSuccess(f, before) {
  retained(f, before);
  const run = f.model.snapshot();
  assert.ok(run.coverage.lo <= before.coverage.lo && run.coverage.hi >= before.coverage.hi,
    'Successful Reconnect retains prior coverage while Latest may extend it');
  assert.equal(run.accounting.residentRows, run.order.length);
  assert.ok(run.accounting.residentBytes > 0, 'The model still accounts for the resident payloads');
}

async function heldReconnect(f, id, {match = acquisition, pending, success} = {}) {
  f.wire.plan({id, match, hold:true, ignoreAbort:true});
  const operation = f.api.reconnect();
  let completed = false;
  try {
    await f.observe(() => held(f, id), 'The actual Reconnect entered its held endpoint');
    await pending?.();
    f.wire.release(id);
    await operation;
    await f.pump(4);
    completed = true;
    await success?.();
  } finally {
    if (held(f, id)) f.wire.release(id);
    if (!completed) await operation;
  }
}

function parentPresence(f) {
  const action = f.api.state.targetAction;
  assert.ok(action, 'The existing target handoff is pending');
  f.api.targetMessage({source:f.doc.defaultView.parent, origin:f.origin, data:{
    schemaVersion:1, type:'presence', clientId:null, requestId:null,
    editorId:'u28-inert-parent', targetRevision:0,
  }});
}

function newEmptyViewer(t, f) {
  const dom = D.makeDOM();
  dom.doc.defaultView = {...f.doc.defaultView, frameElement:dom.el('claude-sessions-frame')};
  const api = f.context.opcClaudeHistory.create(dom.doc);
  const model = f.models.at(-1);
  t.after(() => model.close());
  return {api, model, dom};
}

test('U28 P3 Reconnect keeps the resident model rows nodes coverage and accounting', async t => {
  for (const source of D.SOURCES) await t.test(source, async child => {
    const f = await fixture(child, {source, rows:1290, references:true});
    const before = phases(f), model = f.model;
    assert.equal(before.rows.length, 1290, 'The full range is resident before Reconnect');
    await heldReconnect(f, 'u28-retained-' + source, {
      pending:() => keepPending(f, before),
      success:() => {
        assert.equal(f.models[0], model, 'Reconnect uses the existing model object');
        keepSuccess(f, before);
        assert.deepEqual(copy(f.model.snapshot().accounting), before.accounting,
          'Unchanged payloads retain their exact accounted byte total');
      },
    });
  });
});

test('U28 P3 Reconnect renews exact binding in place and clears refused-read state', async t => {
  for (const source of D.SOURCES) await t.test(source, async child => {
    const f = await fixture(child, {source, rows:1290});
    f.wire.plan({path:pathFor(f), status:403, reply:{schemaVersion:1,
      backend:f.data.descriptor.backend, status:'unavailable', error:'The inert source refused this read'}});
    await f.api.page(f.api.state.delta || {fromSeq:0}, 'delta');
    assert.equal(f.api.state.blocked, true, 'A real refused read established the shell block');
    const before = phases(f), oldBinding = copy(f.model.snapshot().binding);
    fresh(f);
    await heldReconnect(f, 'u28-block-' + source, {
      pending:() => keepPending(f, before),
      success:() => {
        keepSuccess(f, before);
        assert.ok(f.counts.resync > before.counts.resync,
          'Reconnect invokes the real model renewal rather than clearing by reset');
        assert.equal(f.model.snapshot().epoch, f.data.epoch);
        for (const field of ['blocked', 'blockedReason', 'resyncWarn', 'catchingUp'])
          assert.ok(!f.api.state[field], 'The renewal commit clears ' + field);
        const bindings = f.requests.slice(before.requestAt).filter(request =>
          request.path === '/api/conversation/binding');
        assert.ok(bindings.length, 'The exact binding actor was read');
        assert.ok(bindings.every(request => request.query.sessionKey === oldBinding.sessionKey &&
          request.query.projection === oldBinding.projection),
        'Every renewal addresses the same permanent conversation');
      },
    });
  });
});

test('U28 P3 successful Reconnect follows newest only after the retained renewal', async t => {
  for (const source of D.SOURCES) await t.test(source, async child => {
    const f = await fixture(child, {source, rows:1290});
    const before = phases(f);
    const event = copy(f.data.events[1280]), next = f.data.events.length;
    Object.assign(event, {seq:next, uuid:'u28-newest-' + source, rowId:'u28-newest-' + source,
      recordRef:'u28-newest-record-' + source, text:'A newer inert turn after the full range was loaded.'});
    if (event.star) event.star.key = 'item:' + f.sample.sessionKey + '@' + event.uuid;
    f.data.events.push(event);
    await heldReconnect(f, 'u28-follow-' + source, {
      pending:() => keepPending(f, before),
      success:async () => {
        f.advance();
        await f.api.poll();
        await f.pump(4);
        keepSuccess(f, before);
        assert.ok(f.counts.resync > before.counts.resync,
          'The retained renewal precedes the successful Following decision');
        assert.equal(f.model.snapshot().follow.on, true);
        assert.equal(f.model.snapshot().coverage.hi, next, 'Following reaches the actual newest turn');
      },
    });
  });
});

test('U28 P3 an auto-targeting Manager refreshes its target without reopening', async t => {
  let current;
  const inventoryPhases = [];
  const f = await fixture(t, {source:'host-stored', rows:1290, references:true,
    transport:request => {
      if (current && request.path === '/api/claude/sessions' && request.query.role !== 'Manager')
        inventoryPhases.push({resync:current.counts.resync,
          committed:current.patches.some(patch => patch.mode === 'renewal' && patch.phase === 'rows')});
      return undefined;
    }});
  f.api.u23Fixture.openManagerRow(copy(f.api.state.session));
  await f.pump(4);
  assert.equal(f.api.state.viewOnly, null, 'The existing deliberate Manager opener left view-only');
  current = f;
  const before = phases(f);
  fresh(f);
  f.data.descriptor.targetRef = 'u28_renewed_target_handle'.padEnd(32, 't');
  await f.api.reconnect();
  await f.pump(4);
  parentPresence(f);
  const handoffs = f.messages.slice(before.messageAt).filter(message => message.type === 'target');
  assert.ok(handoffs.some(message => message.targetRef === f.data.descriptor.targetRef),
    'The real frame target path offers the renewed target handle');
  const ownLists = lists(f, before.requestAt).filter(request => request.path === '/api/claude/sessions');
  assert.equal(ownLists.length, 1, 'Only the permitted target inventory refresh is performed');
  assert.ok(inventoryPhases.length && inventoryPhases.every(point =>
    point.resync > before.counts.resync && point.committed),
  'The target refresh follows the retained renewal commit');
  keepSuccess(f, before);
});

test('U28 P3 failed Reconnect renewal keeps rows and does not force Following', async t => {
  for (const source of D.SOURCES) await t.test(source, async child => {
    for (const fault of ['failed page', 'missing binding', 'unavailable binding'])
      await child.test(fault, async cell => {
        const f = await fixture(cell, {source, rows:1290});
        const before = phases(f);
        if (fault === 'failed page') {
          f.wire.plan({path:pathFor(f), status:503, reply:{schemaVersion:1,
            backend:f.data.descriptor.backend, status:'unavailable',
            error:'The inert renewal page failed'}});
        } else {
          const outcome = fault === 'missing binding' ? 'missing' : 'unavailable';
          f.wire.plan({path:'/api/conversation/binding', status:outcome === 'missing' ? 404 : 503,
            reply:D.bindingFailure(outcome, 'The inert exact renewal is ' + outcome)});
        }
        await f.api.reconnect();
        await f.pump(4);
        keepPending(f, before);
        assert.equal(f.model.snapshot().follow.on, false, 'Failed renewal never forces Following');
        assert.doesNotMatch(f.el('sessions-notice').textContent, /^Reconnected:/,
          'Failure is not announced as a successful Reconnect');
        assert.ok(f.model.snapshot().renewal?.lastError ||
          /Reconnect.*(?:failed|not available)/i.test(f.el('sessions-notice').textContent),
        'The existing renewal status or notice gives the failure');
      });
  });
});

test('U28 P3 a later family or Programs choice wins every Reconnect await', async t => {
  for (const entry of ['family', 'Programs']) for (const boundary of ['acquisition', 'page'])
    await t.test(entry + ' during ' + boundary, async child => {
      const f = await fixture(child, {source:'host-stored', rows:1290, references:true});
      const match = boundary === 'page' ? request => request.path === pathFor(f) && !request.query.lean : acquisition;
      f.wire.plan({id:'u28-departed', match, hold:true, ignoreAbort:true});
      const operation = f.api.reconnect();
      try {
        await f.observe(() => held(f, 'u28-departed'), 'The old Reconnect is genuinely awaiting IO');
        if (entry === 'family') f.api.u23Fixture.openManagerRow(copy(f.peer.descriptor));
        else {
          f.api.state.inventory = [copy(f.sample.descriptor), copy(f.peer.descriptor)];
          f.api.inventory();
          const row = f.doc.querySelectorAll('.session-open').find(node =>
            String(node.dataset.anchor).includes(f.peer.descriptor.executionId || f.peer.descriptor.uuid));
          const chip = row?.closest('.session-item')?.querySelector('.session-conversation');
          assert.equal(typeof chip?.onclick, 'function', 'The actual Programs conversation control is mounted');
          chip.onclick({stopPropagation(){}});
        }
        await f.observe(() => f.api.state.session?.sessionRef === f.peer.descriptor.sessionRef &&
          !f.model.snapshot().loading, 'The newer choice has opened B');
        await f.pump(4);
        const chosen = capture(f), version = f.model.snapshot().version;
        const notice = f.el('sessions-notice').textContent;
        f.wire.release('u28-departed');
        await operation;
        await f.pump(4);
        unchangedView(f, chosen, version);
        assert.equal(f.el('sessions-notice').textContent, notice,
          'A departed Reconnect cannot publish its notice over B');
      } finally {
        if (held(f, 'u28-departed')) f.wire.release('u28-departed');
        await operation;
      }
    });
});

test('U28 P3 a later scope of the same native transcript wins', async t => {
  for (const boundary of ['acquisition', 'page']) await t.test(boundary, async child => {
    const f = await fixture(child, {source:'host-replay', scope:'named branch',
      rows:1290, references:true});
    f.transforms.push((request, data) => {
      if (request.path !== pathFor(f) || !data?.events) return;
      const scope = f.data.descriptor.scopes.find(item => item.scopeRef === request.query.scopeRef);
      return {...data, scopeRef:request.query.scopeRef,
        events:data.events.map(event => ({...event, scope:scope?.label || 'main'}))};
    });
    const match = boundary === 'page' ? request => request.path === pathFor(f) && !request.query.lean : acquisition;
    f.wire.plan({id:'u28-old-scope', match, hold:true, ignoreAbort:true});
    const operation = f.api.reconnect();
    try {
      await f.observe(() => held(f, 'u28-old-scope'), 'The native Reconnect awaits its old scope');
      const main = f.api.state.session.scopes.find(scope => scope.label === 'main');
      await f.api.browse(f.api.state.session, main, null, {readOnly:true});
      f.api.setFollow(false, {byScroll:true});
      const chosen = capture(f), version = f.model.snapshot().version;
      f.wire.release('u28-old-scope');
      await operation;
      await f.pump(4);
      assert.equal(f.api.state.scope.label, 'main');
      unchangedView(f, chosen, version);
    } finally {
      if (held(f, 'u28-old-scope')) f.wire.release('u28-old-scope');
      await operation;
    }
  });
});

test('U28 P3 no shown conversation opens the newest listed Manager under its intent', async t => {
  const f = await fixture(t, {source:'host-stored', rows:1290});
  const empty = newEmptyViewer(t, f);
  assert.equal(empty.api.state.session, null);
  assert.equal(empty.model.snapshot().binding, null);
  await empty.api.list();
  const at = f.requests.length;
  await empty.api.reconnect();
  await f.pump(4);
  assert.equal(empty.api.state.session.executionId, f.sample.descriptor.executionId);
  assert.equal(empty.model.snapshot().follow.on, true);
  assert.ok(lists(f, at).length >= 1 && lists(f, at).length <= 2,
    'The unchanged-stamp branch performs its existing inventory read and at most one retry');
  const later = newEmptyViewer(t, f);
  f.wire.plan({id:'u28-empty-old-list', path:'/api/claude/sessions',
    match:request => request.query.role !== 'Manager', hold:true, ignoreAbort:true});
  const operation = later.api.reconnect();
  try {
    await f.observe(() => held(f, 'u28-empty-old-list'), 'The empty-view Reconnect reached its real list');
    await later.api.browse(copy(f.peer.descriptor), null, null, {readOnly:true});
    const id = later.model.snapshot().viewId, nodes = [...later.api.state.rows.values()].map(row => row.node);
    f.wire.release('u28-empty-old-list');
    await operation;
    assert.equal(later.model.snapshot().viewId, id);
    assert.deepEqual([...later.api.state.rows.values()].map(row => row.node), nodes);
  } finally {
    if (held(f, 'u28-empty-old-list')) f.wire.release('u28-empty-old-list');
    await operation;
  }
});

test('U28 P3 shown conversation, model never bound, is reopened under its intent', async t => {
  // T13 disposition, Q&A [ap:YVD9O2]: use the same selected-but-unbound
  // fixture state as claude-live-sessions.test.cjs:126–139. A refused first page
  // is distinct: replaceBinding binds before that read. This guard does not
  // specify or test Reconnect of a bound-but-empty model.
  for (const source of D.SOURCES) await t.test(source, async child => {
    const f = await fixture(child, {source, rows:1290});
    const empty = newEmptyViewer(child, f);
    const row = source === 'opencode' ? empty.api.openCodeSession(copy(f.sample.descriptor)) :
      copy(f.sample.descriptor);
    empty.api.state.session = row;
    empty.api.state.scope = row.scopes[0];
    empty.api.state.viewOnly = empty.api.identityOf(row);
    assert.equal(empty.model.snapshot().binding, null,
      'The fixture names a shown conversation but has never opened its model');
    assert.equal(empty.model.snapshot().order.length, 0);
    fresh(f);
    const opens = f.counts.open;
    await empty.api.reconnect();
    await f.pump(4);
    assert.ok(empty.model.snapshot().binding, 'Reconnect opens this previously unbound model');
    assert.equal(f.counts.open, opens + 1, 'The unbound recovery branch performs one open');
    assert.ok(empty.model.snapshot().order.length, 'Its first actual page is readable');
    assert.equal(empty.api.conversationKey(), f.sample.sessionKey);
    if (source === 'host-stored' || source === 'host-replay')
      assert.equal(empty.api.state.session.sessionRef, f.data.descriptor.sessionRef,
        'The selected unbound Claude view reacquires its own exact handles');
  });
});

test('U28 P3 shown conversation, first page refused, is reopened under its intent', async t => {
  // T14: drive a real open through the same 403 wire as the refused-read renewal
  // test. The first read fails after open has bound the model, before any rows land.
  for (const source of D.SOURCES) await t.test(source, async child => {
    const f = await fixture(child, {source, rows:1290, references:true});
    async function refusedViewer() {
      const empty = newEmptyViewer(child, f);
      const viewer = {...f, ...empty, doc:empty.dom.doc, el:empty.dom.el};
      const row = source === 'opencode' ? viewer.api.openCodeSession(copy(f.data.descriptor)) :
        copy(f.data.descriptor);
      const at = f.requests.length;
      f.wire.plan({path:pathFor(f), match:request => !request.query.lean, status:403,
        reply:{schemaVersion:1, backend:f.data.descriptor.backend, status:'unavailable',
          error:'The inert source refused this first page'}});
      await viewer.api.browse(row, null, null, {readOnly:true});
      await f.pump(4);
      assert.equal(historyReads(f, at)[0]?.status, 403, 'The real open receives a refused first page');
      assert.ok(viewer.model.snapshot().binding, 'The refused first page leaves the model bound');
      assert.equal(viewer.model.snapshot().binding.sessionKey, f.sample.sessionKey);
      assert.equal(viewer.model.snapshot().order.length, 0, 'No row landed before the first-page refusal');
      assert.equal(viewer.api.conversationKey(), f.sample.sessionKey, 'That conversation is still shown');
      return viewer;
    }

    const viewer = await refusedViewer();
    const selection = viewer.api.u23Fixture.selection(), opens = f.counts.open;
    fresh(f);
    const operation = viewer.api.reconnect(), intent = selection.snapshot().intent;
    assert.equal(intent.kind, 'reconnect', 'Reconnect takes its intent before its first await');
    await operation;
    await f.pump(4);
    assert.equal(f.counts.open, opens + 1, 'Reconnect reopens the bound but empty model');
    const newest = f.data.events.at(-1);
    // Native replay opens at the start and reaches newest through ordinary Following
    // polls. Do not call Latest here: that would conceal a missing Reconnect landing.
    for (let page = 0; page < f.data.events.length &&
      viewer.model.snapshot().coverage.hi < newest.seq; page++) {
      f.advance();
      await viewer.api.poll();
      await f.pump(2);
    }
    const run = viewer.model.snapshot(), last = viewer.model.lookupRow(run.order.at(-1));
    assert.equal(selection.snapshot().intent, intent, 'The reopen carries the original Reconnect intent');
    assert.ok(selection.current(intent), 'The successful Reconnect still owns its landing');
    assert.equal(run.binding.sessionKey, f.sample.sessionKey, 'Recovery keeps the exact conversation');
    assert.equal(run.coverage.hi, newest.seq, 'Recovery reaches the newest turn');
    assert.equal(last?.event.rowId, newest.rowId, 'The newest turn is actually resident');
    assert.ok(viewer.api.state.rows.get(last.key)?.node, 'The newest turn is mounted by the real presenter');
    assert.equal(run.follow.on, true, 'Successful recovery follows the newest turn');

    const boundaries = source === 'host-stored' || source === 'host-replay' ?
      ['acquisition', 'page'] : ['page'];
    for (const boundary of boundaries) await child.test('later choice during ' + boundary, async () => {
      const later = await refusedViewer(), owner = later.api.u23Fixture.selection();
      const id = 'u28-empty-departed-' + source + '-' + boundary;
      const match = boundary === 'page' ?
        request => request.path === pathFor(f) && !request.query.lean : acquisition;
      f.wire.plan({id, match, hold:true, ignoreAbort:true});
      const reconnect = later.api.reconnect(), oldIntent = owner.snapshot().intent;
      try {
        await f.observe(() => held(f, id), 'The empty-view Reconnect reached its held ' + boundary);
        assert.equal(oldIntent.kind, 'reconnect');
        later.api.u23Fixture.openManagerRow(copy(f.peer.descriptor));
        await f.observe(() => later.model.snapshot().binding?.sessionKey === f.peer.sessionKey &&
          later.model.snapshot().order.length && !later.model.snapshot().loading,
        'The later family choice has opened its own conversation');
        await f.pump(4);
        later.api.setFollow(false, {byScroll:true});
        later.el('history-viewport').scrollTop = 240;
        const chosen = capture(later), version = later.model.snapshot().version;
        const chosenIntent = owner.snapshot().intent, notice = later.el('sessions-notice').textContent;
        assert.ok(!owner.current(oldIntent), 'The newer press supersedes the recovery intent');
        f.wire.release(id);
        await reconnect;
        await f.pump(4);
        assert.equal(owner.snapshot().intent, chosenIntent, 'The late recovery cannot replace the newer intent');
        unchangedView(later, chosen, version);
        assert.equal(later.el('sessions-notice').textContent, notice,
          'The late recovery cannot publish its notice over the newer choice');
      } finally {
        if (held(f, id)) f.wire.release(id);
        await reconnect;
      }
    });
  });
});
