/* P3.1: one real phone host, one real C3 repair owner, invented service changes. */
(async function u29PhoneRenewal() {
  'use strict';
  const F = U29Phone, H = ConversationHarness, report = F.caseRunner(F.environment([]));
  const geometryOnly = new URLSearchParams(location.search).get('case') === 'geometry';
  const positions = ['early', 'middle', 'newest', 'first'];
  const compact = snapshot => ({modelId: snapshot.modelId, coverage: snapshot.coverage, epoch: snapshot.epoch,
    following: snapshot.following, anchor: snapshot.anchor, rows: snapshot.rows.map(row => [row.uuid, row.seq, row.nodeId]),
    marks: snapshot.marks.map(mark => [mark.uuid, mark.seq, mark.key]), reads: snapshot.reads, writes: snapshot.writes,
    draft: snapshot.draft, focus: snapshot.focus, errors: snapshot.errors});
  const pathFor = source => '/api/' + (source === 'opencode' ? 'opencode' : 'claude') + '/events';
  async function position(host, where) {
    await host.whole();
    if (where === 'newest') await host.latest();
    else if (where === 'first') await host.first();
    else await host.place(where === 'early' ? 41 : 641);
  }
  function retainedMarks(before, after, removed) {
    const absent = new Set(removed), names = new Set(after.marks.map(mark => mark.uuid));
    return before.marks.filter(mark => !absent.has(mark.uuid)).every(mark => names.has(mark.uuid));
  }
  function upward(reads, epoch, low) {
    const fresh = reads.filter(request => request.status === 200 && request.reply?.fileEpoch === epoch);
    if (!fresh.length || fresh[0].query.fromSeq === undefined || Number(fresh[0].query.fromSeq) > low) return false;
    let last = Number(fresh[0].query.fromSeq);
    for (const request of fresh.slice(1)) {
      if (request.query.fromSeq !== undefined) {
        const value = Number(request.query.fromSeq);
        if (value < last) return false;
        last = value;
      } else if (!request.query.cursor) return false;
    }
    return true;
  }
  async function run(id, name, where, gapOptions = {}, options = {}) {
    await report.run(id + '-' + where, 'P3.1/' + (where === 'early' ? 'RP1' : where === 'middle' ? 'RP2' : where === 'newest' ? 'RP3' : 'RP4'),
      name + ' · ' + where, async () => {
        const source = options.source || 'host-stored';
        const sample = F.fixture({source, manager: true, rows: 1290});
        options.prepare?.(sample);
        const env = F.environment([sample]);
        if (options.rowSource) env.pageFacts.set(source, {rowSource: options.rowSource});
        if (source === 'opencode') env.routes.set('/api/opencode/manager', q => ({
          schemaVersion: 1, backend: 'opencode', status: 'ready', id: q.id,
          target: {backend: 'opencode', sessionId: q.id, witness: 'a'.repeat(64)},
          capabilities: {send: true, control: true, context: true}, busy: false,
        }));
        const host = await F.mount(env, {id: id + '-' + where});
        try {
          await host.open(source, {manager: true});
          await position(host, where);
          const before = host.snapshot(), chat = host.chat();
          const beforeNodes = new Map([...chat.rows.values()].map(row => [row.event.uuid, row.node]));
          const removed = [], changed = [], expectedWords = {};
          const original = gapOptions.transform;
          const gap = F.serviceGap(host, {...gapOptions, transform(data) {
            const mutation = original?.(data) || {};
            removed.push(...(mutation.removed || []));
            changed.push(...(mutation.changed || []));
            Object.assign(expectedWords, mutation.words || {});
          }});
          const during = await F.heldGap(host, gap);
          // Node references, not text matching, witness the no-clear-before-commit interval.
          const heldNodes = before.rows.every(row => beforeNodes.get(row.uuid)?.isConnected);
          const after = await F.completeGap(host, gap);
          const reads = host.reads().slice(gap.readsAt), sourceGone = removed.every(uuid => !after.rows.some(row => row.uuid === uuid));
          const exactWords = Object.entries(expectedWords).every(([uuid, text]) =>
            after.rows.some(row => row.uuid === uuid && row.text === text));
          const expectedRemoved = before.modelRows?.filter(row => removed.includes(row.uuid)).map(row => row.key) || [];
          const actualRemoved = host.patches.filter(patch => patch.mode === 'renewal').flatMap(patch => patch.remove || []);
          const honestRemovals = !removed.length || expectedRemoved.length === removed.length &&
            expectedRemoved.every(key => actualRemoved.some(row => row.rowId === key && row.reason === 'sourceRemoved')) &&
            actualRemoved.every(row => expectedRemoved.includes(row.rowId) && row.reason === 'sourceRemoved');
          const same = host.chat() === chat && F.sameSurvivors(before, after, removed, changed) &&
            retainedMarks(before, after, removed);
          const place = removed.includes(before.anchor?.uuid) ?
            after.anchor?.uuid === env.data(source).events[0]?.uuid &&
              Math.abs(after.anchor.y - before.anchor.y) <= 2 :
            where === 'newest' ? after.following && after.scroll.height - after.scroll.client - after.scroll.top < 2 :
              !after.following && F.held(before.anchor, after.anchor);
          const nothingRemovedBefore = host.removals.slice(gap.removalsAt).every(value =>
            !before.rows.some(row => row.nodeId === value.nodeId && !removed.includes(row.uuid)));
          const noBlank = !host.mutations.slice(gap.mutationsAt).some(value => value.type === 'empty') && after.emptyFrames === before.emptyFrames;
          return {passed: heldNodes && same && sourceGone && exactWords && honestRemovals && place && nothingRemovedBefore && noBlank &&
            upward(reads, gap.epoch, before.coverage.lo) &&
            before.draft === after.draft && before.target === after.target && before.writes === after.writes,
          detail: {before: compact(before), held: compact(during), after: compact(after), removed, changed,
            heldNodes, same, place, noBlank, exactWords, expectedWords, honestRemovals, actualRemoved,
            reads: reads.map(request => ({id: request.id, query: request.query, status: request.status})),
            fixtureSha256: await H.hashFixture(sample)}};
        } finally { await env.dispose(); }
      });
  }
  async function interrupted(id, partial) {
    await report.run(id, 'P3.1', partial ? 'Partial repair keeps the old readable run and retries at the next tick' :
      'A failed repair keeps the old readable run and retries at the next tick', async () => {
        const env = F.environment([F.fixture({rows: 1290})]), host = await F.mount(env, {id});
        try {
          await host.open('host-stored', {manager: true});
          await position(host, 'early');
          const before = host.snapshot(), chat = host.chat(), gap = F.serviceGap(host);
          await F.heldGap(host, gap);
          env.wire.plan({id: 'u29_mid_repair_fault', path: gap.path,
            match: request => request.query.lean !== '1' && !!request.query.cursor && request.query.fileEpoch === gap.epoch,
            ...(partial ? {partial: true} : {error: 'Fixture read failed during repair', status: 503})});
          env.wire.release(gap.gate);
          await host.finish(gap.task, 'repair entry');
          await host.until(() => env.wire.requests.some(request => request.rule === 'u29_mid_repair_fault' && request.deliveredAt !== undefined),
            'the scheduled mid-repair fault');
          await host.advance(32);
          const failed = host.snapshot(), pending = !!chat.model?.snapshot().renewal;
          const at = host.reads().length;
          await host.tick();
          await host.until(() => host.chat()?.fileEpoch === gap.epoch && host.chat()?.loaded &&
            !host.chat()?.model?.snapshot().renewal && !host.chat()?.swap && !host.chat()?.paintDue,
          'the next tick repairs the same run', {ticks: true});
          const after = host.snapshot(), retry = host.reads().slice(at);
          return {passed: pending && host.chat() === chat && F.sameSurvivors(before, failed) &&
            F.sameSurvivors(before, after) && F.held(before.anchor, failed.anchor) && F.held(before.anchor, after.anchor) &&
            !failed.following && !after.following && retry.length > 0 &&
            !host.mutations.slice(gap.mutationsAt).some(value => value.type === 'empty'),
          detail: {before: compact(before), failed: compact(failed), after: compact(after), pending,
            retry: retry.map(request => ({id: request.id, at: request.at, query: request.query, status: request.status}))}};
        } finally { await env.dispose(); }
      });
  }

  async function twoInstances() {
    await report.run('U29-R12', 'P3.1/RP1/RP2', 'Two phone instances renew their own ranges and anchors independently', async () => {
      const env = F.environment([F.fixture({rows: 1290})]);
      const a = await F.mount(env, {id: 'renewal-A'}), b = await F.mount(env, {id: 'renewal-B'});
      try {
        await a.open('host-stored', {manager: true});
        await b.open('host-stored', {manager: true});
        await position(a, 'early');
        await position(b, 'middle');
        const beforeA = a.snapshot(), beforeB = b.snapshot(), chatA = a.chat(), chatB = b.chat();
        const gap = F.serviceGap(a);
        await F.heldGap(a, gap);
        // The two actual read lanes see the same renewed server, but only A's reply is held.
        const taskB = b.api.readChat();
        await b.finish(taskB, 'B observes the service gap');
        await b.until(() => b.chat()?.fileEpoch === gap.epoch && !b.chat()?.model?.snapshot().renewal &&
          !b.chat()?.swap && !b.chat()?.paintDue, 'B repairs independently', {ticks: true});
        const doneB = b.snapshot(), heldA = a.snapshot();
        const afterA = await F.completeGap(a, gap), afterB = b.snapshot();
        return {passed: chatA !== chatB && a.chat() === chatA && b.chat() === chatB &&
          F.sameSurvivors(beforeA, heldA) && F.sameSurvivors(beforeA, afterA) &&
          F.sameSurvivors(beforeB, doneB) && F.sameSurvivors(doneB, afterB) &&
          F.held(beforeA.anchor, afterA.anchor) && F.held(beforeB.anchor, afterB.anchor) &&
          !afterA.following && !afterB.following,
        detail: {beforeA: compact(beforeA), heldA: compact(heldA), afterA: compact(afterA),
          beforeB: compact(beforeB), doneB: compact(doneB), afterB: compact(afterB)}};
      } finally { await env.dispose(); }
    });
  }

  async function backgroundSend() {
    await report.run('U29-R13', 'P3.1/RP1', 'Background RA&S during renewal preserves another draft and the reading anchor', async () => {
      const env = F.environment([F.fixture({rows: 1290})]);
      const storage = H.makeStorage({refine_provider: 'openrouter', refine_openrouter_api_key: 'inert-fixture-only',
        refine_openrouter_model: 'anthropic/claude-opus-5.5'});
      const host = await F.mount(env, {id: 'background-ras', storage});
      try {
        await host.open('host-stored', {manager: true});
        await position(host, 'early');
        const before = host.snapshot(), gap = F.serviceGap(host, {handles: true});
        await F.heldGap(host, gap);
        const input = text => {
          host.el('draft').value = text;
          host.el('draft').dispatchEvent(new host.w.InputEvent('input', {bubbles: true, inputType: 'insertText', data: text}));
        };
        const composer = host.w.opcComposer.get();
        const draftA = composer.state().shown.main;
        input('Draft A is intentionally refined and sent during this repair.');
        env.wire.plan({id: 'u29_refine_held', path: '/__fixture__/refine', hold: true});
        const sending = host.api.refineSend();
        Promise.resolve(sending).catch(error => host.errors.push(String(error.stack || error)));
        await host.until(() => [...env.wire.pending.values()].some(value => value.request.rule === 'u29_refine_held'), 'inert Refine is held');
        composer.plus('main');
        input('Draft B keeps these exact newly dictated words while A sends.');
        host.el('draft').setSelectionRange(8, 12);
        const active = composer.state().shown.main, target = host.api.state.target.executionId;
        env.wire.release('u29_refine_held');
        await host.finish(sending, 'the intended background Send');
        const committed = env.wire.mutations.filter(value => value.kind === 'inert-send');
        const after = await F.completeGap(host, gap), sends = host.writes().filter(request => request.path === '/api/claude/send');
        await host.until(() => !composer.state().pills[draftA], 'the sent draft A leaving after its ✓ chip');
        return {passed: sends.length === 1 && committed.length === 1 && sends[0].body.executionId === target &&
          host.el('draft').value === 'Draft B keeps these exact newly dictated words while A sends.' &&
          composer.state().shown.main === active && !composer.state().pills[draftA] &&
          host.el('draft').selectionStart === 8 && host.el('draft').selectionEnd === 12 &&
          F.sameSurvivors(before, after) && F.held(before.anchor, after.anchor) && !after.following &&
          !host.writes().some(request => request.path === '/api/marks/round-reads'),
        detail: {before: compact(before), after: compact(after), active, draftA, sends: F.copy(sends),
          journals: storage.snapshot()}};
      } finally { await env.dispose(); }
    });
  }

  async function pausedRenewalSend() {
    await report.run('U29-R16', 'P3.1/T17', 'A Send beyond the old newest key arrives during a paused renewal without Following or losing the reading place', async () => {
      const sample = F.fixture({rows: 1290}), env = F.environment([sample]);
      const host = await F.mount(env, {id: 'paused-renewal-send'});
      const firstStates = [];
      let observer;
      try {
        await host.open('host-stored', {manager: true});
        await host.whole();
        // Each ten-record fixture turn ends with its reply in slot 7. Read the
        // previous turn's reply, one turn above the newest, with its head clipped.
        const readingRow = env.data('host-stored').events[1277];
        await host.place(readingRow.seq);
        const before = host.snapshot(), chat = host.chat(), oldNewest = before.coverage.hi;
        const nodes = [...chat.rows.values()].map(row => row.node), first = host.el('first');
        const firstState = phase => firstStates.push({phase, pressed: first.getAttribute('aria-pressed')});
        firstState('paused');
        observer = new host.w.MutationObserver(records => {
          for (const record of records) firstStates.push({phase: 'attribute', before: record.oldValue,
            pressed: first.getAttribute('aria-pressed')});
        });
        observer.observe(first, {attributes: true, attributeOldValue: true, attributeFilter: ['aria-pressed']});
        if (before.following || !before.coverage.atEnd || oldNewest !== 1289 || before.anchor?.uuid !== readingRow.uuid)
          throw Error('The paused reading row must be one turn above the resident newest turn');
        const gap = F.serviceGap(host);
        const during = await F.heldGap(host, gap);
        // The real inert Send commits while the first fresh repair answer is
        // held. Its normal wire receipt is held too, not replaced by a mock.
        const ack = env.wire.plan({id: 'u29_r16_send_ack', path: '/api/claude/send', tab: host.id, hold: true});
        const words = 'This message arrives beyond the old newest key while I keep reading the previous turn.';
        host.el('draft').value = words;
        host.el('draft').dispatchEvent(new host.w.InputEvent('input', {bubbles: true, inputType: 'insertText', data: words}));
        const sending = host.api.send();
        Promise.resolve(sending).catch(error => host.errors.push(String(error.stack || error)));
        await host.until(() => [...env.wire.pending.values()].some(value => value.request.rule === ack), 'the inert Send commits before its ACK');
        const commits = env.wire.mutations.filter(value => value.kind === 'inert-send');
        const commit = commits[0], data = env.data('host-stored');
        if (commits.length !== 1 || commit.body.submitted !== words || data.events.length !== oldNewest + 1)
          throw Error('The fixture must publish exactly the intended Send after the old newest key');
        const uuid = 'u29_sent_' + commit.body.messageUuid;
        const sentRow = {...F.copy(data.events.find(event => event.kind === 'user')), uuid, rowId: uuid,
          recordRef: 'u29_sent_record', seq: oldNewest + 1, text: words, textBytes: H.bytes(words),
          time: data.events.at(-1).time + 1, star: {key: 'item:' + data.sessionKey + '@' + uuid}};
        env.wire.change('host-stored', {insert: [{at: data.events.length, event: sentRow}]});
        env.wire.release(ack);
        await host.finish(sending, 'the intended Send receipt');
        const heldNodes = nodes.every(node => node.isConnected);
        firstState('Send committed while repair is held');
        const repaired = await F.completeGap(host, gap);
        firstState('renewal published');
        const arrived = () => host.snapshot().rows.some(row => row.uuid === uuid && row.text === words);
        const ticks = [];
        for (let tick = 1; tick <= 4 && !arrived(); tick++) {
          await host.tick();
          await host.advance(32);
          ticks.push({tick, arrived: arrived(), following: host.api.state.follow, anchor: host.anchor()});
          firstState('tick ' + tick);
        }
        const after = host.snapshot(), sameChat = host.chat() === chat, sameNodes = F.sameSurvivors(before, after);
        const place = !after.following && F.held(before.anchor, after.anchor, 2);
        const notPressed = firstStates.every(value => value.pressed !== 'true' && value.before !== 'true');
        const staleEpoch = host.reads().slice(gap.readsAt).some(request =>
          request.status === 409 && request.reply?.status === 'stale-epoch');
        return {passed: staleEpoch && heldNodes && arrived() && sameChat && sameNodes && place && notPressed &&
          ticks.every(value => !value.following),
        detail: {before: compact(before), held: compact(during), repaired: compact(repaired), after: compact(after),
          oldNewest, sentRow: F.copy(sentRow), commit: F.copy(commit), ticks, firstStates,
          staleEpoch, heldNodes, arrived: arrived(), sameChat, sameNodes, place, notPressed,
          reads: host.reads().slice(gap.readsAt).map(request => ({id: request.id, query: request.query,
            status: request.status, replyEpoch: request.reply?.fileEpoch})),
          fixtureSha256: await H.hashFixture(sample)}};
      } finally { observer?.disconnect(); await env.dispose(); }
    });
  }

  async function geometry() {
    await report.run('U29-R14', 'P3.1/RP1', 'Renewal facts publish during a moving finger but the clipped keyboard/width anchor paints at stillness', async () => {
      window.deviceRequest = {width: 390, height: 844, mobile: true, token: 'u29-renewal-geometry'};
      for (let turn = 0; turn < 300 && window.deviceApplied !== 'u29-renewal-geometry'; turn++) await F.sleep(10);
      if (window.deviceApplied !== 'u29-renewal-geometry') throw Error('The phone device driver did not apply its metrics');
      const env = F.environment([F.fixture({rows: 1290})]), host = await F.mount(env, {id: 'renewal-geometry', geometry: true});
      try {
        await host.open('host-stored', {manager: true});
        await position(host, 'early');
        host.el('draft').focus();
        host.viewport(460, 384);
        await host.advance(220);
        await host.place(41);
        const before = host.snapshot(), heldId = before.anchor.uuid;
        const updated = env.data('host-stored').events.find(event => event.uuid === heldId);
        updated.text += ' A renewed sentence remains below the held reading point.';
        const freshText = updated.text, gap = F.serviceGap(host, {handles: true});
        await F.heldGap(host, gap);
        const box = host.el('conversation'), frames = [], at = performance.now();
        let released = false, publishedWhileMoving = false, paintedWhileMoving = false, lastMove = 0;
        box.addEventListener('touchmove', event => {
          if (!event.isTrusted) return;
          lastMove = performance.now();
          if (!released) { released = true; env.wire.release(gap.gate); }
        }, {passive: true});
        const sample = () => {
          const model = host.chat()?.model?.lookupRow(heldId), painted = [...host.chat()?.rows.values() || []].find(row => row.event.uuid === heldId);
          const moving = lastMove > 0 && performance.now() - lastMove < 140;
          if (moving && model?.rendered.text === freshText) {
            publishedWhileMoving = true;
            if (painted?.event.text === freshText) paintedWhileMoving = true;
          }
          frames.push({ms: performance.now() - at, moving, modelFresh: model?.rendered.text === freshText,
            paintedFresh: painted?.event.text === freshText, scrollTop: box.scrollTop});
          if (performance.now() - at < 1400) requestAnimationFrame(sample);
        };
        requestAnimationFrame(sample);
        const rect = box.getBoundingClientRect(), frame = host.frame.getBoundingClientRect();
        const visibleTop = Math.max(0, rect.top, host.el('page').getBoundingClientRect().top);
        const localX = Math.max(rect.left + 30, 50), localY = visibleTop + 60 + host.w.visualViewport.offsetTop;
        const hit = host.d.elementFromPoint(localX, localY);
        if (!box.contains(hit)) throw Error('The trusted gesture must hit the conversation: ' +
          JSON.stringify({localX, localY, hit: hit?.id || hit?.className, box: rect.toJSON()}));
        window.gestured = false;
        window.gestureAt = {x: Math.round(frame.left + localX),
          y: Math.round(frame.top + localY), yDistance: 150, steps: 14, interval: 16};
        for (let turn = 0; turn < 500 && !window.gestured; turn++) await F.sleep(5);
        if (!released) throw Error('The trusted moving finger did not reach the real conversation');
        await host.until(() => host.chat()?.fileEpoch === gap.epoch && !host.chat()?.model?.snapshot().renewal &&
          !host.chat()?.swap && !host.chat()?.paintDue, 'the still-scroll renewal paint');
        const after = host.snapshot(), afterFinger = host.anchor();
        await host.until(() => host.clock.performance.now() - host.api.state.scrollMoved >= 500, 'the shell width stillness');
        const widthStill = host.snapshot();
        if (!F.held(afterFinger, widthStill.anchor, 8)) throw Error('The reading place moved while waiting for the shell width stillness');
        host.frame.style.width = '428px';
        host.viewport(460, 384);
        await host.advance(250);
        const wider = host.snapshot();
        host.viewport(844, 0);
        await host.advance(250);
        const keyboardDown = host.snapshot();
        return {passed: publishedWhileMoving && !paintedWhileMoving && F.sameSurvivors(before, after, [], [heldId]) &&
          !after.following && F.held(afterFinger, wider.anchor, 8) && F.held(wider.anchor, keyboardDown.anchor, 8) &&
          before.target === keyboardDown.target && before.draft === keyboardDown.draft &&
          !host.writes().some(request => request.path === '/api/marks/round-reads'),
        detail: {before: compact(before), after: compact(after), widthStill: compact(widthStill), wider: compact(wider), keyboardDown: compact(keyboardDown),
          publishedWhileMoving, paintedWhileMoving, frames}};
      } finally { await env.dispose(); }
    });
  }

  try {
    if (geometryOnly) await geometry();
    else {
      await run('U29-R01', 'A 1,290-record early-anchor restart retains every survivor and reads upward, not from a tail search', 'early',
        {handles: true, sameEpoch: true});
      for (const where of positions.slice(1)) await run('U29-R02', 'A pane-server reset renews the same loaded conversation', where,
        {handles: true, sameEpoch: true});
      for (const where of positions) {
        await run('U29-R03', 'Stored rows fall back to raw replay without losing the load', where, {rowSource: 'fallback',
          transform(data) { for (const event of data.events) { event.recordRef = 'u29_fallback_' + event.seq; delete event.rowId; } }});
        await run('U29-R04', 'Raw replay returns to stored rows without losing the load', where, {rowSource: 'host',
          transform(data) { for (const event of data.events) { event.recordRef = 'u29_restored_' + event.seq; event.rowId = event.uuid; } }},
        {rowSource: 'fallback', prepare(sample) { for (const event of sample.events) { event.recordRef = 'u29_raw_' + event.seq; delete event.rowId; } }});
        await run('U29-R05', 'A new generation on the same Manager renews its existing model', where,
          {generation: 2, handles: true, sameEpoch: true, trigger: 'inventory'});
        await run('U29-R06', 'An epoch-only change keeps all surviving rows and the anchor', where);
        await run('U29-R08', 'Source deletion removes only the rows proved absent', where, {transform(data) {
          const removed = data.events.filter(event => [211, 212, 833].includes(event.seq)).map(event => event.uuid);
          data.events = data.events.filter(event => !removed.includes(event.uuid));
          data.events.forEach((event, seq) => { event.seq = seq; });
          return {removed};
        }});
        await run('U29-R09', 'Inserted and finalized rows preserve every unchanged survivor node', where, {transform(data) {
          const changed = data.events[22].uuid;
          data.events[22].text = 'The finalized source words stay in their existing row.';
          data.events[22].partial = false;
          const inserted = {...F.copy(data.events[21]), uuid: 'u29_inserted', rowId: 'u29_inserted',
            recordRef: 'u29_inserted_record', text: 'A genuinely inserted source row.',
            star: {key: 'item:' + data.sessionKey + '@u29_inserted'}};
          data.events.splice(211, 0, inserted);
          data.events.forEach((event, seq) => { event.seq = seq; });
          return {changed: [changed], words: {[changed]: data.events.find(event => event.uuid === changed).text,
            u29_inserted: inserted.text}};
        }}, {prepare(sample) {
          sample.events[22].partial = true;
          sample.events[22].text = 'The provisional source words are still being written.';
        }});
      }
      await run('U29-R07', 'A deleted early anchor restores at its unambiguous nearest surviving semantic part', 'early', {transform(data) {
        const removed = data.events.slice(0, 42).map(event => event.uuid);
        data.events = data.events.slice(42);
        data.events.forEach((event, seq) => { event.seq = seq; });
        return {removed};
      }});
      await interrupted('U29-R10', true);
      await interrupted('U29-R11', false);
      await twoInstances();
      await backgroundSend();
      await run('U29-R15', 'An OpenCode Manager renews the same index window and composer', 'middle', {}, {source: 'opencode'});
      await pausedRenewalSend();
    }
  } catch (error) {
    report.record('U29-renewal-fixture', 'P3.1', 'The renewal fixture completes its declared trace', false, {error: String(error.stack || error)});
  }
  report.finish();
})();
