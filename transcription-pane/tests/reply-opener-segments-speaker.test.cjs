const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { page, settle } = require('./dictation-scopes-fixture.cjs');
const { pane } = require('./pane-fixture.cjs');
const source = require('./fixtures/reply-brain-dump.cjs');

const STATIC = path.join(__dirname, '../static');
const V2_STATIC = path.join(__dirname, '../../manager-v2/static');
const readStatic = name => fs.readFileSync(path.join(STATIC, name), 'utf8');
const key = 'item:claude:sess1@seg-reply';
const input = (f, text) => { const box = f.q('textarea'); box.value = text; box.fire('input'); };
const plain = value => JSON.parse(JSON.stringify(value));
// One-pass Reply plan for fixtures/reply-brain-dump.cjs: line 1 is related words, lines 3 and 9 are
// the meta-directions (omitted), lines 5-7 are the new-topic words block.
const replyPlan = JSON.stringify({
  blocks: [
    { id: 'b1', kind: 'related', heading: 'Shipping the fix', summary: 'The Manager proposed shipping the fix.', ranges: [[1, 1]], glue: [] },
    { id: 'b2', kind: 'words', heading: 'Reading list questions', ranges: [[5, 7]], glue: [] },
  ],
  omit: [[3, 3], [9, 9]],
  feedback: null,
});
const singleTurnPlan = JSON.stringify({
  blocks: [{ id: 'b1', kind: 'related', heading: 'Topic', summary: 'Summary of the item.', ranges: [[1, 1]], glue: [] }],
  omit: [],
  feedback: null,
});
const draftLineCount = said => {
  const m = said.match(/<numbered-draft>\n([\s\S]*?)\n<\/numbered-draft>/);
  return m ? m[1].split('\n').length : 1;
};

// --------------------------------------------------------------------------- Item A1: Reply segments

test('A1: Reply records quote/dan replySegments through composer-core and composer into delivery adapters', async () => {
  const seen = [];
  const f = page({
    planText: replyPlan,
    beforeSend: context => { seen.push(context); return { acknowledged: true }; },
  });
  assert.equal(f.ctx.opcReply.open({ star: { key }, who: 'assistant', text: 'Ship the fix.' }), true);
  const c = f.ctx.opcComposer.get();
  input(f, source.source);
  await f.advance(1600); await settle(120);
  assert.equal(f.state.plans.length, 1, 'expected one one-pass Reply plan');
  assert.equal(f.q('.opc-note-save').textContent, 'Send · 2');
  f.q('.opc-note-save').click();
  await c.settled();

  assert.equal(seen.length, 1);
  const segs = seen[0].replySegments;
  assert.ok(Array.isArray(segs), 'Reply Send context must carry replySegments array');
  // replyPlan produces 1 quoted summary block (b1 related) + 1 words-only block (b2 words).
  const quotes = segs.filter(s => s.kind === 'quote');
  const dans = segs.filter(s => s.kind === 'dan');
  assert.equal(quotes.length, 1);
  assert.equal(dans.length, 2);
  assert.ok(quotes[0].text.includes('**↩ REPLY TO AN EARLIER MESSAGE.**'));
  assert.ok(quotes[0].text.includes('**Summary of what I am replying to:**'));
  assert.ok(quotes[0].text.includes('**User says:**'));
  assert.equal(dans[0].text, source.related);
  assert.equal(dans[1].text, source.words);
  for (const d of dans) {
    assert.ok(!d.text.includes('**↩ REPLY'), 'wrapper header must never enter dan segment');
    assert.ok(!d.text.includes('**User says:**'), 'User says label must never enter dan segment');
    assert.ok(!d.text.includes('---'), 'section separator must never enter dan segment');
  }

  // Verify composer-delivery.js sendBody forwards replySegments as reply_segments.
  const deliveryCtx = { console };
  deliveryCtx.globalThis = deliveryCtx;
  vm.createContext(deliveryCtx);
  vm.runInContext(readStatic('composer-delivery.js'), deliveryCtx);
  const wireBody = deliveryCtx.opcComposerDelivery.sendBody({
    to: { backend: 'claude', id: 'cc-1' },
    sendId: 'send-1',
    text: seen[0].text,
    replySegments: segs,
  });
  assert.deepEqual(wireBody.reply_segments, segs);
});

test('A1: Reply failed Send retains exact replySegments across reload and retry; post-join edit invalidates quote segments', async () => {
  const store = new Map();
  let fail = true;
  const seen = [];
  const f1 = page({
    storage: store,
    planText: replyPlan,
    beforeSend: context => {
      seen.push(context);
      return fail ? { acknowledged: false, reason: 'network down' } : { acknowledged: true };
    },
  });
  assert.equal(f1.ctx.opcReply.open({ star: { key }, who: 'assistant', text: 'Ship the fix.' }), true);
  const c1 = f1.ctx.opcComposer.get();
  input(f1, source.source);
  await f1.advance(1600); await settle(120);
  f1.q('.opc-note-save').click();
  await c1.settled();
  assert.equal(seen.length, 1);
  const firstSegs = seen[0].replySegments;
  assert.ok(Array.isArray(firstSegs) && firstSegs.length === 3);
  await c1.destroy();

  // Reload from snapshot and retry -> exact same replySegments & sendId.
  fail = false;
  const retrySeen = [];
  const f2 = page({
    storage: store,
    beforeSend: context => { retrySeen.push(context); return { acknowledged: true }; },
  });
  assert.equal(f2.ctx.opcReply.open({ star: { key }, who: 'assistant', text: 'Ship the fix.' }), true);
  const c2 = f2.ctx.opcComposer.get();
  const failed = Object.values(c2.state().pills).find(p => p.phase === 'failed');
  assert.ok(failed);
  c2.tapPill(failed.id);
  f2.q('.opc-note-save').click();
  await c2.settled();
  assert.equal(retrySeen.length, 1);
  assert.deepEqual(plain(retrySeen[0].replySegments), plain(firstSegs));

  // Post-join edit on a failed quoted Reply pill invalidates the frozen payload; the fresh plan
  // decides the new segments (a words-only plan carries none — never a stale quote).
  const editedSeen = [];
  let failOnce = true;
  const f3 = page({
    planText: (body, said) => said.includes('Added after failure.')
      ? JSON.stringify({ blocks: [{ id: 'b1', kind: 'words', heading: 'Edited after failure', ranges: [[1, draftLineCount(said)]], glue: [] }], omit: [], feedback: null })
      : replyPlan,
    beforeSend: context => {
      editedSeen.push(context);
      if (failOnce) { failOnce = false; return { acknowledged: false, reason: 'retry later' }; }
      return { acknowledged: true };
    },
  });
  assert.equal(f3.ctx.opcReply.open({ star: { key }, who: 'assistant', text: 'Ship the fix.' }), true);
  const c3 = f3.ctx.opcComposer.get();
  input(f3, source.source);
  await f3.advance(1600); await settle(120);
  f3.q('.opc-note-save').click();
  await c3.settled();
  const failed3 = Object.values(c3.state().pills).find(p => p.phase === 'failed');
  assert.ok(failed3.meta.submittedPayload, 'the failed quoted Send froze its submitted payload');
  const firstFailId = failed3.sendId;
  c3.type(failed3.id, failed3.text + '\n\nAdded after failure.');
  const edited = c3.state().pills[failed3.id];
  assert.equal(edited.meta.submittedPayload, undefined, 'edit invalidated the frozen payload');
  assert.equal(edited.sendId, null, 'edit invalidated the retained send id');
  c3.send(failed3.id);
  await c3.settled();
  assert.equal(editedSeen.length, 2);
  assert.equal(f3.state.plans.length, 2, 'the edited Send ran a fresh plan');
  assert.notEqual(editedSeen[1].sendId, firstFailId, 'the edited Send uses a new send id');
  assert.equal(editedSeen[1].replySegments, null, 'a words-only fresh plan carries no quote segments');
  assert.ok(!editedSeen[1].text.includes('**↩ REPLY TO AN EARLIER MESSAGE.**'), 'stale quote segments leaked after edit');
  assert.ok(editedSeen[1].text.includes('Added after failure.'));
});

// --------------------------------------------------------------------------- Item A2: Reply speaker from sender

test('A2: Reply names the real sender on non-Dan user turns instead of "my message"', async () => {
  const cases = [
    {
      name: 'Dan App turn',
      openArgs: { who: 'user', sender: 'app:oc-manager-app', speaker: 'You' },
      expectTitle: /your message/,
      expectBody: /This follows up on my message/,
      forbidBody: /the message from/,
    },
    {
      name: 'Desk message (user role, Desk sender)',
      openArgs: { who: 'user', sender: 'cc-desk-1', senderLabel: 'Desk-12', speaker: 'You' },
      expectTitle: /Desk-12’s message/,
      expectBody: /This answers the message from Desk-12/,
      forbidBody: /my message|your message|following up on/,
    },
    {
      name: 'Watch/job message (user role, job sender)',
      openArgs: { who: 'user', sender: 'job:oc-check-in', speaker: 'You' },
      expectTitle: /job:oc-check-in’s message/,
      expectBody: /This answers the message from job:oc-check-in/,
      forbidBody: /my message|your message|following up on/,
    },
    {
      name: 'Unrecorded sender on user turn',
      openArgs: { who: 'user', sender: 'not recorded', speaker: 'You' },
      expectTitle: /an earlier message/,
      expectBody: /This answers an earlier message \(sender not recorded\)/,
      forbidBody: /my message|your message|following up on/,
    },
  ];

  for (const tc of cases) {
    const sent = [];
    const f = page({
      planText: singleTurnPlan,
      beforeSend: context => { sent.push(context); return { acknowledged: true }; },
    });
    const turnKey = 'item:claude:sess1@' + tc.name.replace(/\W+/g, '-');
    assert.equal(f.ctx.opcReply.open({ star: { key: turnKey }, text: 'Original body', ...tc.openArgs }), true, tc.name);
    const titleText = f.q('.opc-note-title').textContent;
    assert.match(titleText, tc.expectTitle, `${tc.name}: title was ${titleText}`);
    const c = f.ctx.opcComposer.get();
    input(f, 'Check this.');
    await f.advance(1600); await settle(120);
    f.q('.opc-note-save').click();
    await c.settled();
    assert.equal(sent.length, 1, tc.name);
    assert.match(sent[0].text, tc.expectBody, `${tc.name}: text was ${sent[0].text}`);
    assert.doesNotMatch(sent[0].text, tc.forbidBody, `${tc.name}: text was ${sent[0].text}`);
  }
});

// --------------------------------------------------------------------------- Item B: New Manager opener split

test('B: manager-order firstMessageParts and desktop launchNewManager split template from Dan words', async () => {
  const orderCtx = {};
  orderCtx.globalThis = orderCtx;
  vm.createContext(orderCtx);
  vm.runInContext(readStatic('manager-order.js'), orderCtx);
  const { firstMessageParts } = orderCtx.opcManagerOrder;
  assert.equal(typeof firstMessageParts, 'function', 'opcManagerOrder.firstMessageParts must exist');

  // 1. Template + Dan words
  const both = firstMessageParts('Greetings! Manager-Session-442.', 'Focus on memory first.');
  assert.equal(both.text, 'Greetings! Manager-Session-442.\n\nFocus on memory first.');
  assert.equal(both.original, both.text);
  assert.deepEqual(plain(both.replySegments), [
    { kind: 'quote', text: 'Greetings! Manager-Session-442.' },
    { kind: 'dan', text: 'Focus on memory first.' },
  ]);

  // 2. Template only -> no original, no segments (stays app_notice)
  const tplOnly = firstMessageParts('Greetings! Manager-Session-442.', '');
  assert.equal(tplOnly.text, 'Greetings! Manager-Session-442.');
  assert.equal(tplOnly.original, null);
  assert.equal(tplOnly.replySegments, null);

  // 3. Dan words only (checkbox off) -> original set, replySegments null
  const danOnly = firstMessageParts('', 'Only my own words.');
  assert.equal(danOnly.text, 'Only my own words.');
  assert.equal(danOnly.original, 'Only my own words.');
  assert.equal(danOnly.replySegments, null);

  // 4. Desktop app.js launchNewManagerBox sends original + reply_segments when added words exist
  const f = pane();
  vm.runInContext(readStatic('manager-order.js'), f.ctx);
  vm.runInContext('Object.assign(this.api,{openNewManager,launchNewManagerBox,openNewSub,launchNewSub})', f.ctx);
  f.api.state.backend = 'claude';
  const launches = [];
  const resp = data => ({ ok: true, status: 200, text: async () => JSON.stringify(data) });
  f.el('claude-sessions-frame').contentWindow = {
    postMessage() {},
    opcManagerOrder: f.ctx.opcManagerOrder,
    opcSidebar: { managerNames: () => [['Manager-Session-442', 'Manager-Session-442']] },
  };
  f.ctx.fetch = async (url, options) => {
    const body = options?.body && JSON.parse(options.body);
    if (url === '/api/claude/launch-defaults') {
      return resp({
        schemaVersion: 1, backend: 'claude', name: 'Manager-Session-443',
        model: 'claude-opus-5-5', effort: 'xhigh',
        models: ['claude-opus-5-5'], efforts: ['high', 'xhigh'],
      });
    }
    if (url === '/api/claude/first-messages') {
      return resp({
        schemaVersion: 1, backend: 'claude',
        manager: 'Greetings · Manager-Session-{N}.',
        subSession: 'Sub {N}-{letter}.\n\nReason: ',
      });
    }
    if (url === '/api/launch-manager') {
      launches.push(body);
      return resp({ schemaVersion: 1, ok: true, sid: 'cc-new-443' });
    }
    if (url.startsWith('/api/v2/sessions/')) return resp({ schemaVersion: 1, session: { id: 'cc-new-443' } });
    if (url === '/api/v2/managers') {
      return resp({ schemaVersion: 1, primary_seat_number: 443, sub_session_labels: [], managers: [{ manager_session: '443', title: 'Manager-Session-443' }] });
    }
    throw new Error('unexpected fetch ' + url);
  };

  await f.api.openNewManager();
  f.el('claude-new-manager-added').value = 'My dictated opening priorities.';
  assert.equal(await f.api.launchNewManagerBox(), true);
  assert.equal(launches.length, 1);
  assert.equal(launches[0].opening, 'Greetings · Manager-Session-443.\n\nMy dictated opening priorities.');
  assert.equal(launches[0].original, launches[0].opening);
  assert.deepEqual(plain(launches[0].reply_segments), [
    { kind: 'quote', text: 'Greetings · Manager-Session-443.' },
    { kind: 'dan', text: 'My dictated opening priorities.' },
  ]);

  // Sub-session launch with added reason also sends quote/dan split
  await f.api.openNewSub();
  f.el('claude-new-sub-added').value = 'Check backup timer.';
  await f.api.launchNewSub();
  assert.equal(launches.length, 2);
  assert.equal(launches[1].subSessionOf, 443);
  assert.equal(launches[1].original, launches[1].opening);
  assert.deepEqual(plain(launches[1].reply_segments), [
    { kind: 'quote', text: 'Sub 443-a.\n\nReason:' },
    { kind: 'dan', text: 'Check backup timer.' },
  ]);

  // Template-only launch sends no original and no reply_segments
  await f.api.openNewManager();
  f.el('claude-new-manager-added').value = '';
  assert.equal(await f.api.launchNewManagerBox(), true);
  assert.equal(launches.length, 3);
  assert.equal('original' in launches[2], false);
  assert.equal('reply_segments' in launches[2], false);
});

// --------------------------------------------------------------------------- Item C: Markdown rendering

test('C: V2 markdown renders H1 heading cleanly after [M-<id>] + blank line', () => {
  const mdCtx = {};
  mdCtx.globalThis = mdCtx;
  vm.createContext(mdCtx);
  vm.runInContext(fs.readFileSync(path.join(V2_STATIC, 'markdown.js'), 'utf8'), mdCtx);
  const broken = mdCtx.v2RenderMarkdown('[M-11677] # Important Heading\n\nBody');
  assert.ok(!broken.includes('<h1>'), 'inline [M-n] # Heading failed to render as h1');
  const fixed = mdCtx.v2RenderMarkdown('[M-11677]\n\n# Important Heading\n\nBody');
  assert.equal(fixed, '<p>[M-11677]</p><h1>Important Heading</h1><p>Body</p>');
});

// --------------------------------------------------------------------------- Remediation 1 & 2 (ECRB13)

test('ECRB13 F1: firstMessageParts deletes defaultOpening prefix reconstruction; desktop sub-session keeps empty reason as app_notice', async () => {
  const orderCtx = {};
  orderCtx.globalThis = orderCtx;
  vm.createContext(orderCtx);
  vm.runInContext(readStatic('manager-order.js'), orderCtx);
  const { firstMessageParts } = orderCtx.opcManagerOrder;

  // Even if a caller passes a 4th arg, prefix-matching and mixed-textarea promotion are gone.
  const directAppend = firstMessageParts('Sub 443-a.\n\nReason: typed directly', '', true, 'Sub 443-a.\n\nReason: ');
  assert.equal(directAppend.text, 'Sub 443-a.\n\nReason: typed directly');
  assert.equal(directAppend.original, null);
  assert.equal(directAppend.replySegments, null);

  const replacedTpl = firstMessageParts('Completely rewritten template', '', true, 'Sub 443-a.\n\nReason: ');
  assert.equal(replacedTpl.text, 'Completely rewritten template');
  assert.equal(replacedTpl.original, null);
  assert.equal(replacedTpl.replySegments, null);

  // Desktop openNewSub/launchNewSub: no form.dataset.defaultOpening side copy; empty reason stays app_notice.
  const f = pane();
  vm.runInContext(readStatic('manager-order.js'), f.ctx);
  vm.runInContext('Object.assign(this.api,{openNewSub,launchNewSub})', f.ctx);
  f.api.state.backend = 'claude';
  const launches = [];
  const resp = data => ({ ok: true, status: 200, text: async () => JSON.stringify(data) });
  f.el('claude-sessions-frame').contentWindow = {
    postMessage() {},
    opcManagerOrder: f.ctx.opcManagerOrder,
    opcSidebar: { managerNames: () => [['Manager-Session-443', 'Manager-Session-443']] },
  };
  f.ctx.fetch = async (url, options) => {
    const body = options?.body && JSON.parse(options.body);
    if (url === '/api/claude/first-messages') {
      return resp({
        schemaVersion: 1, backend: 'claude',
        manager: 'Greetings · Manager-Session-{N}.',
        subSession: 'Sub {N}-{letter}.\n\nReason: ',
      });
    }
    if (url === '/api/launch-manager') {
      launches.push(body);
      return resp({ schemaVersion: 1, ok: true, sid: 'cc-sub-443a' });
    }
    if (url.startsWith('/api/v2/sessions/')) return resp({ schemaVersion: 1, session: { id: 'cc-sub-443a' } });
    if (url === '/api/v2/managers') {
      return resp({ schemaVersion: 1, primary_seat_number: 443, sub_session_labels: [], managers: [{ manager_session: '443', title: 'Manager-Session-443' }] });
    }
    throw new Error('unexpected fetch ' + url);
  };

  await f.api.openNewSub();
  assert.equal(f.el('claude-new-sub-form').dataset.defaultOpening, undefined, 'no defaultOpening side copy on sub form');
  // Direct hand edit in template box with empty dedicated reason box -> omits original/reply_segments (stays app_notice).
  f.el('claude-new-sub-text').value = 'Sub 443-a.\n\nReason: edited directly in template box';
  f.el('claude-new-sub-added').value = '';
  await f.api.launchNewSub();
  assert.equal(launches.length, 1);
  assert.equal(launches[0].opening, 'Sub 443-a.\n\nReason: edited directly in template box');
  assert.equal('original' in launches[0], false);
  assert.equal('reply_segments' in launches[0], false);

  // Ordinary path with dedicated reason box still sends quote/dan split.
  await f.api.openNewSub();
  f.el('claude-new-sub-added').value = 'Investigate timer';
  await f.api.launchNewSub();
  assert.equal(launches.length, 2);
  assert.equal(launches[1].original, launches[1].opening);
  assert.deepEqual(plain(launches[1].reply_segments), [
    { kind: 'quote', text: 'Sub 443-a.\n\nReason:' },
    { kind: 'dan', text: 'Investigate timer' },
  ]);
});

test('ECRB13 F2a: absent/empty sender on user-role turns (including previously-starred items) fails closed to not recorded', async () => {
  for (const [label, senderArg] of [
    ['omitted sender', {}],
    ['undefined sender', { sender: undefined }],
    ['null sender', { sender: null }],
    ['empty sender', { sender: '' }],
    ['whitespace sender', { sender: '   ' }],
  ]) {
    const sent = [];
    const f = page({
      item: 'A message from the user:\n[desk:DR-20261217-001] Desk ruling.',
      planText: singleTurnPlan,
      beforeSend: context => { sent.push(context); return { acknowledged: true }; },
    });
    const turnKey = 'item:claude:sess1@absent-' + label.replace(/\W+/g, '-');
    assert.equal(
      f.ctx.opcReply.open({ star: { key: turnKey }, who: 'user', speaker: 'You', text: 'Desk body', ...senderArg }),
      true,
      label
    );
    assert.equal(f.ctx.opcReply.reply(turnKey).turn.sender, 'not recorded', label);
    assert.match(f.q('.opc-note-title').textContent, /an earlier message/, label);
    assert.doesNotMatch(f.q('.opc-note-title').textContent, /your message/, label);
    const c = f.ctx.opcComposer.get();
    input(f, 'Acknowledged.');
    await f.advance(1600); await settle(120);
    f.q('.opc-note-save').click();
    await c.settled();
    assert.equal(sent.length, 1, label);
    assert.match(sent[0].text, /This answers an earlier message \(sender not recorded\)/, label);
    assert.doesNotMatch(sent[0].text, /my message|your message|following up on/, label);
  }

  // Task notification (sender: 'not recorded', senderLabel: 'task notification') renders task notification label.
  {
    const sent = [];
    const f = page({
      item: 'A message from the user:\n<task-notification>done</task-notification>',
      planText: singleTurnPlan,
      beforeSend: context => { sent.push(context); return { acknowledged: true }; },
    });
    const turnKey = 'item:claude:sess1@task-notif';
    assert.equal(
      f.ctx.opcReply.open({
        star: { key: turnKey }, who: 'user', sender: 'not recorded', senderLabel: 'task notification',
        speaker: 'You', text: '<task-notification>done</task-notification>',
      }),
      true
    );
    assert.match(f.q('.opc-note-title').textContent, /task notification’s message/);
    const c = f.ctx.opcComposer.get();
    input(f, 'Noted.');
    await f.advance(1600); await settle(120);
    f.q('.opc-note-save').click();
    await c.settled();
    assert.match(sent[0].text, /This answers the message from task notification/);
    assert.doesNotMatch(sent[0].text, /my message|your message|following up on/);
  }

  // Previously-starred user-role entry without sender opened through real item-stars.js itemMenu -> replyTo.
  {
    const f = page({
      item: 'A message from the user:\nOld starred Desk message.',
    });
    const starKey = 'item:claude:sess1@old-star-no-sender';
    f.document.defaultView = f.ctx.window;
    f.document.documentElement = { clientWidth: 1200 };
    const rawCreate = f.document.createElement;
    f.document.createElement = tag => {
      const n = rawCreate(tag);
      n.isConnected = false;
      n.matches = sel => sel === ':popover-open' ? !!n._popoverOpen : sel.split(',').some(s => n.tagName === s.trim().toUpperCase());
      n.showPopover = () => { n._popoverOpen = true; };
      n.hidePopover = () => { n._popoverOpen = false; };
      Object.defineProperty(n, 'parentElement', { get() { return n.parentNode; } });
      const rawAppend = n.append;
      n.append = (...kids) => { rawAppend.call(n, ...kids); for (const k of kids) if (k && typeof k === 'object') k.isConnected = true; };
      return n;
    };
    let loaded = false;
    const subs = [];
    f.ctx.opcMarks = {
      kind(name) {
        assert.equal(name, 'item-favorites');
        return {
          writesUsable: () => loaded,
          listKnown: () => loaded,
          gone: () => false,
          status: () => loaded ? 'ready' : 'loading',
          subscribe: fn => { subs.push(fn); return () => {}; },
          entries: () => loaded ? ({
            [starKey]: {
              kind: 'message', role: 'user', backend: 'claude',
              label: { title: 'Manager-Session-440' },
              excerpt: 'Old starred Desk message.',
              time: 1797500000,
            },
          }) : {},
          meta: () => ({}),
        };
      },
    };
    vm.runInContext(readStatic('item-stars.js'), f.ctx);
    loaded = true;
    for (const fn of subs) fn();
    const article = f.document.createElement('article');
    f.document.body.append(article);
    const btn = f.ctx.opcItemStars.itemMenu(() => ({ key: starKey }), () => ({ text: 'Old starred Desk message.' }));
    article.append(btn);
    btn.click();
    const panel = article.querySelector('.opc-item-menu');
    assert.ok(panel, 'itemMenu creates popover panel');
    const replyBtn = panel.querySelector('.opc-stars-menu-reply');
    assert.ok(replyBtn, 'itemMenu exposes Reply button');
    replyBtn.click();
    assert.equal(f.ctx.opcReply.isOpen(), true);
    assert.equal(f.ctx.opcReply.reply(starKey).turn.sender, 'not recorded');
    assert.match(f.q('.opc-note-title').textContent, /an earlier message/);
    assert.doesNotMatch(f.q('.opc-note-title').textContent, /your message/);
  }
});

test('ECRB13 F2b: readTurn isolates Reply block planner from subjectKind USER_HEAD regex on non-Dan and unrecorded turns', async () => {
  const probe = page();
  const USER_ADDITION = vm.runInContext('BLOCK_PLANNER_USER_TURN_ADDITION.reply', probe.ctx);
  const CALL_ADDITION = vm.runInContext('BLOCK_PLANNER_CALL_ADDITION', probe.ctx);
  assert.match(USER_ADDITION, /THE TURN IS DAN'S OWN MESSAGE/);
  assert.match(CALL_ADDITION, /AT MOST ONE RELATED BLOCK/);

  // Non-Dan and unrecorded user-role turns with realistic note_context.py:107 'A message from the user:' header
  // MUST NOT receive BLOCK_PLANNER_USER_TURN_ADDITION.
  const nonDanCases = [
    ['Desk turn', { who: 'user', sender: 'cc-desk-1', senderLabel: 'Desk-12', speaker: 'You' }],
    ['watch/job turn', { who: 'user', sender: 'job:oc-check-in', speaker: 'You' }],
    ['task notification', { who: 'user', sender: 'not recorded', senderLabel: 'task notification', speaker: 'You' }],
    ['explicit unrecorded', { who: 'user', sender: 'not recorded', speaker: 'You' }],
    ['absent sender', { who: 'user', speaker: 'You' }],
  ];
  for (const [name, openArgs] of nonDanCases) {
    const f = page({
      item: 'A message from the user:\n[desk:DR-20261217-001] Desk ruling body.',
      planText: singleTurnPlan,
    });
    const turnKey = 'item:claude:sess1@writer-' + name.replace(/\W+/g, '-');
    assert.equal(f.ctx.opcReply.open({ star: { key: turnKey }, text: 'Desk body', ...openArgs }), true, name);
    input(f, 'Follow up.');
    await f.advance(1600); await settle(120);
    assert.equal(f.state.plans.length, 1, name);
    assert.equal(
      f.state.plans[0].system.includes(USER_ADDITION),
      false,
      `${name} must NOT receive BLOCK_PLANNER_USER_TURN_ADDITION`
    );
    assert.equal(f.state.plans[0].system.includes(CALL_ADDITION), false, name);
  }

  // Positive control 1: explicit Dan App sender MUST receive BLOCK_PLANNER_USER_TURN_ADDITION.reply.
  {
    const f = page({
      item: 'A message from the user:\nShould we ship Friday?',
      planText: singleTurnPlan,
    });
    const turnKey = 'item:claude:sess1@writer-dan';
    assert.equal(
      f.ctx.opcReply.open({ star: { key: turnKey }, who: 'user', sender: 'app:oc-manager-app', speaker: 'You', text: 'Should we ship Friday?' }),
      true
    );
    input(f, 'Yes, Friday.');
    await f.advance(1600); await settle(120);
    assert.equal(f.state.plans.length, 1);
    assert.equal(f.state.plans[0].system.includes(USER_ADDITION), true, 'explicit Dan sender receives BLOCK_PLANNER_USER_TURN_ADDITION');
  }

  // Positive control 2: tool call (both who === 'call' and data.kind === 'call') receives BLOCK_PLANNER_CALL_ADDITION.
  for (const [label, opts, openArgs] of [
    ['who call', { kind: 'call', item: 'A tool call: Bash · ok\n\nInput:\n{"cmd":"ls"}\n\nOutput:\nok' }, { who: 'call', tool: 'Bash' }],
    ['data kind call', { kind: 'call', item: 'A tool call: Bash · ok\n\nInput:\n{"cmd":"ls"}\n\nOutput:\nok' }, { who: 'assistant' }],
  ]) {
    const f = page({
      ...opts,
      planText: singleTurnPlan,
    });
    const turnKey = 'item:claude:sess1@writer-' + label.replace(/\W+/g, '-');
    assert.equal(f.ctx.opcReply.open({ star: { key: turnKey }, text: 'Tool call', ...openArgs }), true, label);
    input(f, 'Check exit code.');
    await f.advance(1600); await settle(120);
    assert.equal(f.state.plans.length, 1, label);
    assert.equal(f.state.plans[0].system.includes(CALL_ADDITION), true, label);
    assert.equal(f.state.plans[0].system.includes(USER_ADDITION), false, label);
  }

  // Positive control 3: assistant turn receives neither addition.
  {
    const f = page({
      item: 'A message from the assistant:\nShipped the build.',
      planText: singleTurnPlan,
    });
    const turnKey = 'item:claude:sess1@writer-assistant';
    assert.equal(f.ctx.opcReply.open({ star: { key: turnKey }, who: 'assistant', text: 'Shipped the build.' }), true);
    input(f, 'Thanks.');
    await f.advance(1600); await settle(120);
    assert.equal(f.state.plans.length, 1);
    assert.equal(f.state.plans[0].system.includes(USER_ADDITION), false);
    assert.equal(f.state.plans[0].system.includes(CALL_ADDITION), false);
  }
});
