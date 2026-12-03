/* P2.1: real phone actions over real C3/reader assets, with C13 wire facts only. */
(async function u29PhoneWindow() {
  'use strict';
  const F = U29Phone, H = ConversationHarness, report = F.caseRunner(F.environment([]));
  const sourceNames = ['host-stored', 'host-replay', 'opencode', 'history'];
  const pathFor = source => '/api/' + (source === 'history' ? 'history' : source === 'opencode' ? 'opencode' : 'claude') + '/events';
  const conversationRead = request => request.lane === 'read' && request.query.lean !== '1';
  const rowsAre = (snapshot, events, visibleIds) => {
    const visible = new Set(visibleIds);
    const expected = events.filter(event => visible.has(event.uuid)).map(event => event.uuid);
    return JSON.stringify(snapshot.rows.map(row => row.uuid)) === JSON.stringify(expected);
  };
  const compact = snapshot => ({modelId: snapshot.modelId, coverage: snapshot.coverage, accounting: snapshot.accounting,
    following: snapshot.following, anchor: snapshot.anchor, rows: snapshot.rows.map(row => [row.uuid, row.seq, row.nodeId]),
    errors: snapshot.errors, reads: snapshot.reads, writes: snapshot.writes});
  function append(env, source, count) {
    const data = env.data(source), first = data.events.length;
    const added = Array.from({length: count}, (_, index) => {
      const seq = first + index, uuid = 'u29_added_' + seq;
      return {...F.copy(data.events[0]), seq, uuid, rowId: uuid, recordRef: uuid + '_record',
        kind: 'assistant', text: 'Added row ' + seq + ' keeps its exact words.', calls: [], thinking: [],
        star: {key: 'item:' + data.sessionKey + '@' + uuid}, receipt: undefined, turnEnd: undefined};
    });
    env.wire.change(source, {insert: added.map((event, index) => ({at: first + index, event}))});
    data.visibleIds.push(...added.map(event => event.uuid));
    return added;
  }
  async function run(id, name, source, action, options = {}) {
    await report.run(id + (options.suffix || ''), 'P2.1', name + ' · ' + source, async () => {
      const sample = F.fixture({source, rows: options.rows ?? 1290, prose: options.prose !== false});
      options.prepare?.(sample);
      const extra = options.extra ? [F.fixture(options.extra)] : [];
      const env = F.environment([sample, ...extra]);
      const host = await F.mount(env, {id: id + '-' + source, limits: options.limits});
      try {
        await host.open(source, {manager: options.manager, firstPage: options.firstPage, jump: options.jump});
        const result = await action(host, env, sample);
        return {...result, detail: {...result.detail, fixtureSha256: await H.hashFixture(sample)}};
      } finally { await env.dispose(); }
    });
  }
  try {
    for (const source of sourceNames) for (const count of [531, 1290]) {
      await run('U29-W01', 'Cold open uses the model and the source first page, then follows the newest', source, async host => {
        const first = host.snapshot(), data = host.env.data(source);
        if (source === 'host-replay') {
          for (let tick = 0; tick < 20 && host.snapshot().coverage.hi < data.events.length - 1; tick++) await host.tick();
          await host.settle();
        }
        const after = host.snapshot(), run = host.chat()?.model?.snapshot();
        return {passed: !!run && (source === 'host-replay' ? first.coverage.lo === 0 :
          first.coverage.lo === data.events.length - 100) && after.coverage.hi === data.events.length - 1 &&
          after.coverage.atEnd && after.following,
        detail: {first: compact(first), after: compact(after)}};
      }, {rows: count, firstPage: true, suffix: '-' + source + '-' + count});
    }

    await run('U29-W02', 'A fresh never-scrolled tail keeps every prose row above 80', 'host-stored', async (host, env) => {
      const before = host.snapshot(), original = env.data('host-stored').events.slice(-100);
      const added = append(env, 'host-stored', 24);
      await host.read();
      await host.settle();
      const after = host.snapshot();
      return {passed: rowsAre(after, [...original, ...added], env.data('host-stored').visibleIds) && F.sameSurvivors(before, after) && after.following &&
        after.rows.length === 124 && after.accounting?.residentBytes <= 16 * 1024 * 1024,
      detail: {before: compact(before), after: compact(after), expectedRows: original.length + added.length}};
    });

    await run('U29-W03', 'A byte bound evicts only ends away from the reading row and Earlier can reach the unloaded range', 'host-stored', async (host, env) => {
      const initial = host.snapshot(), seq = initial.rows[Math.max(0, initial.rows.length - 8)].seq;
      await host.place(seq);
      const before = host.snapshot(), anchor = before.anchor;
      append(env, 'host-stored', 30);
      await host.read();
      await host.settle();
      const bounded = host.snapshot(), removed = host.patches.flatMap(patch => patch.remove || []).filter(row => row.reason === 'bound');
      const model = host.chat()?.model?.snapshot();
      const independentBytes = model ? model.order.reduce((sum, key) => sum + 2 * H.bytes(model.rowsById.get(key).event), 0) : null;
      const lo = bounded.coverage.lo;
      await host.earlier();
      const earlier = host.snapshot();
      const kept = model?.order.map(key => model.rowsById.get(key).seq) || [];
      return {passed: !!model && bounded.accounting.residentBytes <= 24000 && independentBytes === bounded.accounting.residentBytes &&
        removed.length > 0 && F.held(anchor, bounded.anchor) &&
        bounded.rows.some(row => row.uuid === anchor.uuid) &&
        kept.every((value, index) => index === 0 || value === kept[index - 1] + 1) &&
        earlier.coverage.lo < lo && earlier.rows.some(row => row.seq < lo),
      detail: {before: compact(before), bounded: compact(bounded), earlier: compact(earlier), removed, independentBytes}};
    }, {limits: {maxWindowBytes: 24000, pageRows: 10}});

    await run('U29-W04', 'A paused reading row more than 500 rows above the tail keeps its run while rows arrive', 'host-stored', async (host, env) => {
      await host.whole();
      await host.place(41);
      const before = host.snapshot();
      append(env, 'host-stored', 7);
      await host.read();
      await host.settle();
      const after = host.snapshot();
      return {passed: before.coverage.hi - before.anchor.seq > 500 && !before.following && !after.following &&
        F.sameSurvivors(before, after) && F.held(before.anchor, after.anchor) && after.coverage.hi === 1296,
      detail: {before: compact(before), after: compact(after)}};
    });

    await run('U29-W05-earlier', 'A byte-short Earlier page joins the missing seam including invisible records', 'host-stored', async (host, env) => {
      const before = host.snapshot();
      const rule = env.wire.plan({path: pathFor('host-stored'),
        match: request => conversationRead(request) && request.query.fromSeq !== undefined, short: 37});
      await host.earlier();
      const after = host.snapshot(), events = env.data('host-stored').events.slice(after.coverage.lo, after.coverage.hi + 1);
      return {passed: host.reads().some(request => request.rule === rule && request.reply.events.length === 37) &&
        after.coverage.lo < before.coverage.lo && rowsAre(after, events, env.data('host-stored').visibleIds) && F.sameSurvivors(before, after),
        detail: {before: compact(before), after: compact(after)}};
    }, {prose: false});
    await run('U29-W05-later', 'A byte-short Later page extends only the missing end', 'host-stored', async (host, env) => {
      const before = host.snapshot();
      const rule = env.wire.plan({path: pathFor('host-stored'),
        match: request => conversationRead(request) && (request.query.fromSeq !== undefined || request.query.cursor !== undefined), short: 37});
      await host.later();
      const after = host.snapshot(), expected = env.data('host-stored').events.slice(0, after.coverage.hi + 1);
      return {passed: host.reads().some(request => request.rule === rule && request.reply.events.length === 37) &&
        before.coverage.hi < 1289 && after.coverage.hi > before.coverage.hi &&
        rowsAre(after, expected, env.data('host-stored').visibleIds) && F.sameSurvivors(before, after), detail: {before: compact(before), after: compact(after)}};
    }, {prose: false, jump: 10});

    for (const source of sourceNames) {
      await run('U29-W06', 'First with resident row 0 reads nothing and keeps all nodes', source, async host => {
        await host.whole();
        const before = host.snapshot(), chat = host.chat(), reads = host.reads().length;
        await host.first();
        const after = host.snapshot();
        return {passed: host.chat() === chat && host.reads().length === reads && F.sameSurvivors(before, after) &&
          after.coverage.lo === 0 && after.scroll.top === 0 && !after.following,
        detail: {before: compact(before), after: compact(after)}};
      }, {suffix: '-' + source});
      await run('U29-W07', 'First bridges to row 0 without dropping the loaded run', source, async host => {
        if (source === 'host-replay') {
          await host.latest();
          // The explicit cold Show supplied a late native window, so row 0 is absent.
        }
        const before = host.snapshot(), chat = host.chat();
        await host.first();
        const after = host.snapshot();
        return {passed: before.coverage.lo > 0 && host.chat() === chat && F.sameSurvivors(before, after) && after.coverage.lo === 0 &&
          after.coverage.hi === before.coverage.hi && after.scroll.top === 0 && !after.following,
        detail: {before: compact(before), after: compact(after)}};
      }, {suffix: '-' + source, firstPage: source === 'host-replay', jump: source === 'host-replay' ? 1201 : null});
      await run('U29-W08', 'Latest extends a First window and retains every loaded row', source, async host => {
        await host.first();
        const before = host.snapshot(), chat = host.chat();
        await host.latest();
        const after = host.snapshot();
        return {passed: host.chat() === chat && F.sameSurvivors(before, after) && after.coverage.lo === 0 &&
          after.coverage.hi === 1289 && after.following && after.scroll.height - after.scroll.client - after.scroll.top < 2,
        detail: {before: compact(before), after: compact(after)}};
      }, {suffix: '-' + source});
      await run('U29-W09', 'Resident exact Show reads and marks nothing', source, async (host, env) => {
        const event = env.data(source).events.find(value => value.seq === host.snapshot().rows[8].seq);
        const before = host.snapshot(), chat = host.chat(), reads = host.reads().length, writes = host.writes().length;
        const result = await host.show(event);
        const after = host.snapshot(), row = after.rows.find(value => value.uuid === event.uuid);
        return {passed: result === true && host.chat() === chat && F.sameSurvivors(before, after) &&
          host.reads().length === reads && host.writes().length === writes && row?.flashed && !after.following &&
          before.draft === after.draft && before.target === after.target,
        detail: {before: compact(before), after: compact(after), destination: event.uuid}};
      }, {suffix: '-' + source});
      await run('U29-W10', 'Unloaded exact Show bridges the source while keeping the old nodes', source, async (host, env) => {
        const before = host.snapshot(), event = env.data(source).events[source === 'host-replay' ? 1201 : 41], chat = host.chat();
        const result = await host.show(event);
        const after = host.snapshot();
        return {passed: !before.rows.some(row => row.uuid === event.uuid) && result === true && host.chat() === chat && F.sameSurvivors(before, after) &&
          after.rows.some(row => row.uuid === event.uuid && row.flashed) && !after.following &&
          rowsAre(after, env.data(source).events.slice(after.coverage.lo, after.coverage.hi + 1), env.data(source).visibleIds),
        detail: {before: compact(before), after: compact(after), destination: event.uuid}};
      }, {suffix: '-' + source, firstPage: source === 'host-replay'});
    }

    await run('U29-W11', 'Replacement-only off-window updates mount no island while resident replacements still repaint', 'host-stored', async (host, env) => {
      const before = host.snapshot(), latest = F.copy(host.reads().findLast(request => request.reply?.events).reply);
      const absent = {...F.copy(env.data('host-stored').events[41]), text: 'OFF_WINDOW_REPLACEMENT_MUST_NOT_MOUNT'};
      const resident = {...F.copy(env.data('host-stored').events[1251]), text: 'A resident replacement keeps its original node.'};
      const rule = env.wire.plan({path: pathFor('host-stored'), match: conversationRead,
        reply: {...latest, events: [], eventUpdates: [absent, resident]}});
      await host.read();
      await host.settle();
      const after = host.snapshot(), prior = before.rows.find(row => row.uuid === resident.uuid), current = after.rows.find(row => row.uuid === resident.uuid);
      const witness = host.reads().find(request => request.rule === rule);
      return {passed: !!witness && !after.rows.some(row => row.uuid === absent.uuid) && before.coverage.lo === after.coverage.lo &&
        before.coverage.hi === after.coverage.hi && current?.text === resident.text && current.nodeId === prior.nodeId,
      detail: {before: compact(before), after: compact(after), witness: witness && {id: witness.id, query: witness.query}}};
    }, {prose: false});

    await run('U29-W12', 'Generation-qualified task marks use the two real model keys and remove independently', 'host-stored', async (host, env) => {
      const chat = host.chat(), run = chat.model?.snapshot(), marks = [...(chat.marks || [])];
      if (!run) return {passed: false, detail: {reason: 'The phone has no model and collapses the repeated task stamp', marks}};
      const keys = [1, 2].map(generation => chat.model.lookupRow('u29_task_record_' + generation)?.key);
      const initial = keys[0] !== keys[1] && keys.every(key => run.rowsById.has(key) && chat.marks.has(key));
      const removals = [];
      for (const generation of [1, 2]) {
        const data = env.data('host-stored');
        data.events = data.events.filter(event => !(event.kind === 'task' && event.generation === generation));
        data.events.forEach((event, seq) => { event.seq = seq; });
        env.wire.renew('host-stored');
        const at = host.patches.length;
        await host.finish(chat.model.resync('U29 task removal'), 'task removal through the actual model');
        await host.settle();
        const removed = host.patches.slice(at).flatMap(patch => patch.remove || []).map(row => row.rowId);
        removals.push({generation, removed, marks: [...chat.marks.keys()]});
      }
      return {passed: initial && removals[0].removed.includes(keys[0]) && !removals[0].removed.includes(keys[1]) &&
        removals[0].marks.includes(keys[1]) && !removals[1].marks.includes(keys[1]) && removals[1].removed.includes(keys[1]),
      detail: {keys, removals}};
    }, {rows: 100, prose: false, prepare(sample) {
      const replaced = sample.events.slice(21, 23).map(event => event.uuid);
      for (const generation of [1, 2]) sample.events[20 + generation] = {
        seq: 20 + generation, kind: 'task', scope: 'main', generation, uuid: 'task:u29_reused', rowId: 'task:u29_reused',
        recordRef: 'u29_task_record_' + generation, text: 'Task observation in generation ' + generation,
        calls: [], thinking: [], time: 1792400000 + generation,
      };
      sample.visibleIds = sample.visibleIds.filter(uuid => !replaced.includes(uuid));
    }});

    await run('U29-W13', 'Metadata continuation at the newest row still follows and Latest keeps the paged run', 'host-stored', async (host, env) => {
      await host.whole();
      await host.latest();
      const before = host.snapshot(), page = F.copy(host.reads().findLast(request => request.reply?.events).reply);
      const delta = page.deltaCursor;
      env.wire.plan({path: pathFor('host-stored'), match: conversationRead, reply: {...page, events: [], eventUpdates: [],
        hasMore: true, rowsAhead: false, nextCursor: 'u29_metadata_continuation', deltaCursor: delta}});
      env.wire.plan({path: pathFor('host-stored'), match: request => conversationRead(request) && request.query.cursor === 'u29_metadata_continuation',
        reply: {...page, events: [], eventUpdates: [], hasMore: false, rowsAhead: false, nextCursor: null, deltaCursor: delta}});
      await host.read();
      const during = host.snapshot();
      await host.tick();
      await host.settle();
      const chat = host.chat();
      await host.latest();
      const after = host.snapshot();
      return {passed: during.following && during.coverage.atEnd && after.following && host.chat() === chat &&
        F.sameSurvivors(before, after) && before.coverage.lo === after.coverage.lo &&
        host.reads().some(request => request.query.cursor === 'u29_metadata_continuation'),
      detail: {before: compact(before), during: compact(during), after: compact(after)}};
    });

    for (const kind of ['page', 'Show']) await run(kind === 'page' ? 'U29-W14' : 'U29-W15',
      'An old ' + kind + ' answer never paints, scrolls or flashes the newer choice', 'host-stored', async (host, env) => {
        const source = 'host-stored', event = env.data(source).events[41];
        env.wire.plan({id: 'u29_old_answer', path: pathFor(source), match: conversationRead, hold: true, ignoreAbort: true});
        const old = kind === 'page' ? host.api.readChat() : host.api.showTurn({
          session: {kind: 'manager', executionId: env.data(source).descriptor.executionId}, seq: event.seq, uuid: event.uuid,
        });
        await host.until(() => [...env.wire.pending.values()].some(value => value.request.rule === 'u29_old_answer'), 'held old answer');
        await host.open('opencode');
        const before = host.snapshot();
        env.wire.release('u29_old_answer');
        const result = await host.finish(old, 'old answer after newer choice');
        await host.advance(40);
        const after = host.snapshot();
        return {passed: after.rows.length > 0 && F.sameSurvivors(before, after) && before.scroll.top === after.scroll.top &&
          after.rows.every(row => !row.flashed) && !after.rows.some(row => row.uuid.startsWith('native_1_')) &&
          before.draft === after.draft && before.target === after.target && (kind !== 'Show' || result === false),
        detail: {before: compact(before), after: compact(after), result}};
      }, {manager: true, extra: {source: 'opencode', rows: 531, prose: true}});

    for (const identity of ['sessionRef', 'scopeRef', 'executionId', 'fileEpoch']) {
      for (const operation of ['delta', 'Earlier', 'Show']) await run('U29-W16',
        identity + ' is checked during ' + operation, 'host-stored', async (host, env) => {
          const before = host.snapshot(), page = F.copy(host.reads().findLast(request => request.reply?.events).reply);
          const destination = operation === 'Earlier' ? before.coverage.lo - 1 : 1251;
          const foreign = {...F.copy(env.data('host-stored').events[destination]), text: 'FOREIGN_PAYLOAD_MUST_NOT_PAINT'};
          const rule = env.wire.plan({path: pathFor('host-stored'), match: conversationRead, reply: {...page, [identity]: 'foreign_u29_identity',
            events: [foreign], eventUpdates: []}});
          if (operation === 'delta') await host.read();
          else if (operation === 'Earlier') await host.earlier();
          else await host.show(env.data('host-stored').events[41]);
          await host.advance(180);
          const after = host.snapshot();
          return {passed: host.reads().some(request => request.rule === rule) && !host.el('messages').textContent.includes(foreign.text) &&
            before.rows.every(row => !after.rows.some(current => current.uuid === row.uuid && current.text === foreign.text)),
          detail: {before: compact(before), after: compact(after), identity, operation}};
        }, {manager: true, suffix: '-' + identity + '-' + operation});
    }

    for (const failure of ['error', 'stall']) await run('U29-W17',
      'Latest keeps the reading point when its own drain has an ' + failure, 'host-stored', async (host, env) => {
        await host.place(41);
        const before = host.snapshot(), page = F.copy(host.reads().findLast(request => request.reply?.events).reply);
        env.wire.plan(failure === 'error' ? {path: pathFor('host-stored'), match: conversationRead, error: 'Fixture Latest read failed', status: 503} :
          {path: pathFor('host-stored'), match: conversationRead, reply: {...page, events: [], eventUpdates: [], rowsAhead: true, hasMore: true}});
        await host.finish(host.api.latest(), 'failed Latest');
        await host.advance(48);
        const after = host.snapshot();
        return {passed: F.sameSurvivors(before, after) && F.held(before.anchor, after.anchor) && !after.following,
          detail: {before: compact(before), after: compact(after), failure}};
      }, {jump: 10, suffix: '-' + failure});

    await run('U29-W17-prior-error', 'A resident newest end can follow despite an unrelated Earlier error', 'host-stored', async (host, env) => {
      env.wire.plan({path: pathFor('host-stored'), match: conversationRead, error: 'Fixture Earlier read failed', status: 503});
      await host.earlier();
      const before = host.snapshot(), reads = host.reads().length;
      await host.latest();
      const after = host.snapshot();
      return {passed: F.sameSurvivors(before, after) && after.following && after.coverage.atEnd && host.reads().length === reads,
        detail: {before: compact(before), after: compact(after)}};
    });

    await run('U29-W18', 'Earlier requested during a poll waits for the one lane and is not refused', 'host-stored', async (host, env) => {
      const before = host.snapshot();
      env.wire.plan({id: 'u29_poll_held', path: pathFor('host-stored'), match: conversationRead, hold: true, ignoreAbort: true});
      const poll = host.api.readChat();
      await host.until(() => [...env.wire.pending.values()].some(value => value.request.rule === 'u29_poll_held'), 'held poll');
      const earlier = host.earlier();
      await host.advance(32);
      env.wire.release('u29_poll_held');
      await host.finish(Promise.all([poll, earlier]), 'poll and queued Earlier');
      const after = host.snapshot();
      return {passed: after.coverage.lo < before.coverage.lo && F.sameSurvivors(before, after) &&
        !host.el('read-status').textContent.includes('refused'), detail: {before: compact(before), after: compact(after)}};
    });

    await run('U29-W19', 'Latest at the resident History end needs no delta and no read', 'history', async host => {
      const before = host.snapshot(), chat = host.chat(), reads = host.reads().length;
      await host.latest();
      const after = host.snapshot();
      return {passed: host.chat() === chat && F.sameSurvivors(before, after) && host.reads().length === reads && after.following,
        detail: {before: compact(before), after: compact(after)}};
    });
  } catch (error) {
    report.record('U29-window-fixture', 'P2.1', 'The window fixture completes its declared trace', false, {error: String(error.stack || error)});
  }
  report.finish();
})();
