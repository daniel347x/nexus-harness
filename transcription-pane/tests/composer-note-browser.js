/* Current-core replacements for the retired note edit-record recovery runs.
 * Real modules run in independent documents with the existing inert storage and
 * provider boundaries. No page is opened outside the maintained browser runner. */
(() => {
  'use strict';
  const assets = ['refine-defaults.js', 'refine-core.js', 'refine-settings.js', 'context-service.js',
    'edit-records.js', 'structure-pass.js', 'dictation.js', 'composer-core.js', 'composer.js', 'composer-view.js', 'note-editor.js'];
  let serial = 0;
  const observations = globalThis.composerNoteObservations = { events: [], scenario: null, stage: null };
  const progress = (stage, detail = {}) => {
    observations.stage = stage; observations.events.push({ stage, ...detail });
    globalThis.composerNoteProgress?.();
  };
  const assert = (truth, message) => { if (!truth) throw new Error(message); };
  const loadedFrame = async parent => {
    progress('Creating a blank frame');
    const frame = parent.ownerDocument.createElement('iframe'), loaded = new Promise(resolve => {
      const ready = () => {
        if (frame.contentDocument?.body?.dataset.composerNoteFrame !== 'ready') return;
        frame.removeEventListener('load', ready); resolve();
      };
      frame.addEventListener('load', ready);
    });
    frame.srcdoc = '<!doctype html><body data-composer-note-frame="ready"></body>'; parent.append(frame); await loaded; return frame;
  };
  async function actor(storage, writerOnly) {
    progress('Creating the neutral actor parent', { writerOnly });
    // A neutral intermediate document has no composer. This makes the inner
    // document a standalone owner through the product's ordinary get() rule,
    // rather than borrowing the test page's composer as an application frame.
    const outer = await loadedFrame(document.body);
    outer.style.cssText = 'position:fixed;left:-2000px;width:1000px;height:800px';
    progress('Creating the actor document');
    const frame = await loadedFrame(outer.contentDocument.body), w = frame.contentWindow, d = w.document;
    const id = 'composer note actor ' + ++serial, calls = [], writes = [], saves = [], notices = [];
    progress('Connecting actor storage', { id });
    let refineEntered = null, writerEntered = null;
    const connection = storage.connect(id, change => {
      const event = new w.Event('storage');
      for (const name of ['key', 'oldValue', 'newValue']) Object.defineProperty(event, name, { value: change[name] });
      w.dispatchEvent(event);
    });
    Object.defineProperty(w, 'localStorage', { configurable: true, value: connection });
    const json = value => new w.Response(JSON.stringify(value), { headers: { 'Content-Type': 'application/json' } });
    w.fetch = (url, options = {}) => {
      if (String(url).includes('/api/item-stars/note-context')) return Promise.resolve(json({ schemaVersion: 1,
        item: 'A message from the assistant:\nInvented subject.', history: '', after: '', kind: 'message' }));
      if (String(url) === '/api/note-writer') return new Promise((resolve, reject) => {
        const request = { options, resolve: text => resolve(json({ schemaVersion: 1, text })) };
        writes.push(request); writerEntered?.(request); writerEntered = null;
        options.signal?.addEventListener('abort', () => reject(new w.DOMException('aborted', 'AbortError')), { once: true });
      });
      return Promise.reject(new Error('Unexpected inert route ' + url));
    };
    w.confirm = () => true;
    for (const file of assets) {
      progress('Loading an actor module', { id, file });
      await new Promise((resolve, reject) => {
        const script = d.createElement('script'); script.src = new URL('../static/' + file, location.href);
        script.onload = resolve; script.onerror = () => reject(new Error('Could not load ' + file)); d.body.append(script);
      });
      progress('Actor module loaded', { id, file });
    }
    const realCore = w.opcRefineCore;
    w.opcRefineCore = { ...realCore, callWithRetry: options => new Promise((resolve, reject) => {
      const request = { options, resolve }; calls.push(request); refineEntered?.(request); refineEntered = null;
      options.signal?.addEventListener('abort', () => reject(Object.assign(new Error('cancelled'), { userCanceled: true })), { once: true });
    }) };
    w.opcRefineSettings = () => ({ provider: 'anthropic', model: 'fixture', apiKey: 'inert fixture key', thinking: 'medium', historyMode: 'whole', budgetKb: 50 });
    const E = w.opcNoteEditor, c = w.opcComposer.get();
    progress('Actor composer acquired', { id, owner: c.state().owner });
    E.configure({ notify: (text, error) => notices.push({ text, error }) });
    const out = {
      w, d, c, E, calls, writes, saves, notices, connection,
      node: selector => d.querySelector(selector),
      box: () => d.querySelector('.opc-note-text'),
      pill: key => c.state().pills[c.state().shown['note:' + key]],
      saved: id => JSON.parse(connection.getItem('pane_composer_v1')).snapshot.pills.find(p => p.id === id),
      open(key, text = 'saved base', save = value => { saves.push(value); return true; }, afterSave = null) {
        return E.open({ title: 'Invented composer note', key, text,
          context: writerOnly ? { item: 'item:composer-note-subject' } : null, message: { text: 'Invented subject.' }, save, afterSave });
      },
      type(text) { const box = out.box(); box.value = text; box.dispatchEvent(new w.Event('input', { bubbles: true })); },
      tap(selector) { const node = out.node(selector); assert(node, 'The control is present: ' + selector); node.click(); },
      nextRefine: () => new Promise(resolve => { refineEntered = resolve; }),
      nextWriter: () => new Promise(resolve => { writerEntered = resolve; }),
      remove() { connection.disconnect(); outer.remove(); },
    };
    return out;
  }
  function nodeWhen(doc, selector) {
    const now = doc.querySelector(selector); if (now) return Promise.resolve(now);
    return new Promise(resolve => {
      const observer = new doc.defaultView.MutationObserver(() => {
        const node = doc.querySelector(selector); if (node) { observer.disconnect(); resolve(node); }
      });
      observer.observe(doc.body, { subtree: true, childList: true });
    });
  }
  async function originActor(hostname) {
    progress('Creating an independent origin actor', { hostname });
    // The neutral parent keeps the same-origin actor from borrowing the page
    // composer. Both actors use native origin-local storage, not makeStorage.
    const outer = await loadedFrame(document.body);
    outer.style.cssText = 'position:fixed;left:-2000px;width:1000px;height:800px';
    const frame = outer.contentDocument.createElement('iframe');
    const url = new URL('composer-note-origin.html', location.href); url.hostname = hostname;
    // postMessage uses the caller's realm as event.source. Requests must leave
    // the neutral parent itself, because the child accepts only its own parent.
    const relay = outer.contentDocument.createElement('script');
    relay.textContent = `addEventListener('message', event => {
      if (event.source !== parent || event.origin !== ${JSON.stringify(location.origin)}
          || event.data?.type !== 'composer note origin relay') return;
      document.querySelector('iframe').contentWindow.postMessage(event.data.message, ${JSON.stringify(url.origin)});
    });`;
    outer.contentDocument.body.append(relay);
    const pending = new Map(); let sequence = 0, ready;
    const started = new Promise(resolve => { ready = resolve; });
    const message = event => {
      if (event.source !== frame.contentWindow || event.origin !== url.origin) return;
      if (event.data?.type === 'composer note origin ready') { ready(event.origin); return; }
      if (event.data?.type !== 'composer note origin reply') return;
      const request = pending.get(event.data.id); if (!request) return;
      progress('Independent origin action returned', { hostname, id: event.data.id, error: event.data.error || null });
      pending.delete(event.data.id);
      if (event.data.error) request.reject(new Error(event.data.error)); else request.resolve(event.data.value);
    };
    outer.contentWindow.addEventListener('message', message);
    frame.src = url.href; outer.contentDocument.body.append(frame);
    progress('Waiting for the independent origin actor', { hostname });
    const origin = await started;
    progress('Independent origin actor ready', { origin });
    return {
      origin,
      request(action, fields = {}) {
        progress('Waiting for an independent origin action', { hostname, action });
        const id = ++sequence;
        return new Promise((resolve, reject) => {
          pending.set(id, { resolve, reject });
          outer.contentWindow.postMessage({ type: 'composer note origin relay',
            message: { type: 'composer note origin request', id, action, ...fields } }, location.origin);
        });
      },
      remove() { outer.contentWindow.removeEventListener('message', message); outer.remove(); },
    };
  }
  async function runComposerNoteRecovery(record, { writerOnly = false } = {}) {
    const originalRecord = record;
    record = (name, passed) => {
      progress('Recording a recovery result', { name, passed });
      return originalRecord(name, passed);
    };
    const H = globalThis.ConversationHarness, prefix = writerOnly ? 'Composer writer page · ' : 'Composer note page · ';
    const actors = new Set();
    const make = async storage => { const made = await actor(storage, writerOnly); actors.add(made); return made; };
    const scenario = async (name, run) => {
      observations.scenario = name; progress('Starting a recovery scenario', { name });
      try { await run(); record(prefix + name, true); }
      catch (error) { record(prefix + name + ': ' + (error.stack || error.message), false); }
      finally { for (const made of actors) made.remove(); actors.clear(); }
    };
    await scenario('reload starts no work and explicit retry keeps the captured base and retained id', async () => {
      const storage = H.makeStorage({ 'opc_note_draft_v1:legacy': 'untouched legacy bytes' }), a = await make(storage);
      let entered; const admitted = new Promise(resolve => { entered = resolve; }), key = 'session:composer-reload';
      progress('Opening the held Save note');
      a.open(key, 'original base', (text, capture) => { entered(capture); return new Promise(() => {}); });
      progress('Waiting for the first Save admission');
      a.type('Uncertain note words.'); const id = a.pill(key).id; a.tap('.opc-note-save'); const first = await admitted;
      progress('The first Save was admitted');
      assert(!a.E.isOpen() && a.saved(id).sendId === first.operationId, 'Save closed and kept its retained id before acknowledgement');
      a.remove(); actors.delete(a);
      const b = await make(storage), received = [];
      progress('Opening the restored note without starting work');
      b.open(key, 'newer fetched base', (text, capture) => { received.push(capture); return true; });
      assert(b.box().value === 'Uncertain note words.' && !received.length, 'Reload keeps words and starts no work');
      assert(b.pill(key).sendId === first.operationId && b.pill(key).meta.base === 'original base', 'Reload retains the id and original base');
      progress('Waiting for the explicit retry acknowledgement');
      b.tap('.opc-note-save'); await b.c.settled();
      progress('The explicit retry settled');
      assert(received[0].operationId === first.operationId && received[0].retry === true && received[0].base === 'original base', 'Explicit retry sends the same operation');
      assert(!b.c.state().pills[id], 'Only acknowledgement removes the submission');
      assert(storage.getItem('opc_note_draft_v1:legacy') === 'untouched legacy bytes', 'Old keys are neither imported nor changed');
    });
    await scenario('changed words get a new id without adopting a newer fetched base', async () => {
      const a = await make(H.makeStorage()), captures = [], key = 'session:composer-changed';
      a.open(key, 'original base', (text, capture) => { captures.push(capture); return false; });
      a.type('First refused words.'); a.tap('.opc-note-save'); await a.c.settled();
      a.open(key, 'newer fetched base', (text, capture) => { captures.push(capture); return true; });
      a.type('Changed retry words.'); a.tap('.opc-note-save'); await a.c.settled();
      assert(captures.length === 2 && captures[0].operationId !== captures[1].operationId, 'Changed text retires the earlier id');
      assert(captures[1].base === 'original base' && captures[1].text === 'Changed retry words.', 'The original base and changed words reach the saver');
    });
    for (const later of ['different words', 'same words', 'different key']) {
      await scenario('an earlier acknowledgement never clears a reopened window · ' + later, async () => {
        const a = await make(H.makeStorage()), key = 'session:composer-later';
        let entered, acknowledge; const admitted = new Promise(resolve => { entered = resolve; });
        a.open(key, 'original base', () => { entered(); return new Promise(resolve => { acknowledge = resolve; }); });
        a.type('Earlier submission.'); const old = a.pill(key).id; a.tap('.opc-note-save'); await admitted;
        const nextKey = later === 'different key' ? key + '-other' : key, words = later === 'same words' ? 'Earlier submission.' : 'Later independent words.';
        a.open(nextKey); a.type(words); const id = a.pill(nextKey).id, box = a.box();
        acknowledge(true); await a.c.settled();
        assert(!a.c.state().pills[old], 'The exact acknowledged pill is removed');
        assert(a.E.isOpen() && a.box() === box && box.value === words && a.saved(id).text === words, 'The later window and its words survive');
      });
    }
    await scenario('a reopened older-base Save reaches afterSave with keptBoth, never a silent overwrite', async () => {
      const a = await make(H.makeStorage()), key = 'session:composer-kept-both', versions = new Set(['original base']), after = [];
      let entered, acknowledge; const admitted = new Promise(resolve => { entered = resolve; });
      a.open(key, 'original base', text => { versions.add(text); entered(); return new Promise(resolve => { acknowledge = resolve; }); });
      a.type('Earlier canonical words.'); a.tap('.opc-note-save'); await admitted;
      a.open(key, 'original base', (text, capture) => {
        assert(capture.base === 'original base', 'The later Save sends its own older base');
        assert(versions.has('Earlier canonical words.'), 'The earlier canonical words remain in the route evidence');
        versions.add(text);
        return { ok: true, outcome: 'keptBoth', current: text, keptVersionId: 'earlier-canonical', snapshotRevision: 'revision-2' };
      }, result => after.push(result));
      a.type('Later overlapping words.'); a.tap('.opc-note-save');
      acknowledge(true); await a.c.settled();
      assert(after.length === 1 && after[0].outcome === 'keptBoth' && after[0].keptVersionId === 'earlier-canonical', 'The existing kept-both outcome reaches the host afterSave');
      assert(versions.has('Earlier canonical words.') && versions.has('Later overlapping words.'), 'Both versions remain represented');
      // This is inert route IO. The paired real Handler N2-overlap receipt
      // proves the production storage and locking half for all seven routes.
    });
    await scenario('Cancel uses one Restore slot without a question and a no-op Cancel does not replace it', async () => {
      const a = await make(H.makeStorage()), key = 'session:composer-cancel'; let confirmations = 0;
      a.w.confirm = () => { confirmations++; return true; };
      a.open(key); a.type('Abandoned words.'); const id = a.pill(key).id; a.tap('.opc-note-cancel');
      assert(confirmations === 0 && a.c.state().bin === id, 'Cancel discards without another confirmation');
      a.open(key); a.tap('.opc-note-cancel'); assert(a.c.state().bin === id, 'A no-op Cancel preserves the real Restore slot');
      a.open(key); a.tap('.opc-note-restore'); assert(a.box().value === 'Abandoned words.', 'Restore returns the exact cancelled words');
    });
    await scenario('one tab owns the words and explicit Take back reads the latest snapshot without merging', async () => {
      const storage = H.makeStorage(), a = await make(storage), key = 'session:composer-owner';
      a.open(key); a.type('First owner words.');
      const b = await make(storage); b.open(key); b.type('Latest owner words.');
      a.type('A stale edit must not replace them.');
      assert(!a.c.state().owner && a.box().readOnly, 'The old owner cannot publish stale words');
      a.tap('.opc-composer-take-back');
      assert(a.c.state().owner && a.box().value === 'Latest owner words.', 'Take back shows the latest snapshot, not a merge');
    });
    await scenario('snapshot failure keeps Refine, Undo and Save usable in the same core', async () => {
      const storage = H.makeStorage(), a = await make(storage), key = 'session:composer-quota';
      a.open(key); a.type('Exact raw words before Refine.');
      storage.fail(); const called = a.nextRefine(); a.tap('.opc-note-refine'); const request = await called;
      request.resolve({ text: 'Current refined words.' }); await a.c.settled();
      assert(a.box().value === 'Current refined words.' && a.pill(key).undo === 'Exact raw words before Refine.', 'Refine applies with its one exact Undo during storage failure');
      assert(a.node('.opc-note-local').textContent.includes('not kept locally'), 'The existing local-save failure remains visible');
      a.E.close(); a.open(key); a.tap('.opc-note-undo');
      assert(a.box().value === 'Exact raw words before Refine.', 'Close and reopen keep the in-memory Undo');
      a.tap('.opc-note-save'); await a.c.settled();
      assert(a.saves[0] === 'Exact raw words before Refine.' && !a.E.isOpen(), 'Storage failure never gates the existing saver');
    });
    await scenario('accepted storage-failure reload limitation can submit old words with a new id', async () => {
      const storage = H.makeStorage(), a = await make(storage), key = 'session:composer-lost-id', deliveries = [];
      a.open(key, 'original base', (text, capture) => { deliveries.push(capture); return true; });
      a.type('Words in the old durable snapshot.'); storage.fail();
      a.tap('.opc-note-save'); await a.c.settled();
      assert(deliveries.length === 1, 'The first Save is acknowledged while persistence fails');
      a.remove(); actors.delete(a); storage.recover();
      const b = await make(storage); b.open(key, 'original base', (text, capture) => { deliveries.push(capture); return true; });
      assert(b.box().value === 'Words in the old durable snapshot.' && !b.pill(key).sendId, 'Reload restores the old words without their lost id');
      b.tap('.opc-note-save'); await b.c.settled();
      assert(deliveries.length === 2 && deliveries[0].operationId !== deliveries[1].operationId && deliveries[0].text === deliveries[1].text,
        'The named accepted limitation allows duplicate content under a new id');
    });
    await scenario('one exact Refine Undo survives reload in the shared snapshot', async () => {
      const storage = H.makeStorage(), a = await make(storage), key = 'session:composer-undo';
      a.open(key); a.type('Exact words before the last Refine.\n ');
      const called = a.nextRefine(); a.tap('.opc-note-refine'); const request = await called;
      request.resolve({ text: 'The current refined words.' }); await a.c.settled();
      a.remove(); actors.delete(a);
      const b = await make(storage); b.open(key);
      assert(b.box().value === 'The current refined words.' && b.pill(key).undo === 'Exact words before the last Refine.\n ', 'Reload keeps the one current text and one exact Undo');
      b.tap('.opc-note-undo'); assert(b.box().value === 'Exact words before the last Refine.\n ', 'The actual Undo restores its exact preceding text');
    });
    if (writerOnly) await scenario('accepted writer text and its one exact Undo survive reload without an old version store', async () => {
      const storage = H.makeStorage(), a = await make(storage), key = 'session:composer-writer';
      a.open(key); a.type('Exact writer source words.');
      const called = a.nextWriter(); a.tap('.opc-note-write'); const request = await called;
      const picker = nodeWhen(a.d, '.opc-note-picker-ok'); request.resolve('<<<NOTE-BLOCK>>>\nAccepted writer words');
      (await picker).click(); await a.c.settled(); a.remove(); actors.delete(a);
      const b = await make(storage); b.open(key);
      assert(b.box().value === 'Accepted writer words' && b.pill(key).undo === 'Exact writer source words.', 'The core restores writer text and original');
      b.tap('.opc-note-undo'); assert(b.box().value === 'Exact writer source words.', 'Undo restores the exact original');
      assert(!Object.keys(storage.snapshot().entries).some(k => k.startsWith('opc_note_draft_v1:')), 'No old note store was written');
    });
    await scenario('desktop and phone keep independent words through Close, reload and Save on distinct browser origins', async () => {
      const key = 'session:composer-distinct-origin';
      const mount = async (hostname, sheet) => {
        const made = await originActor(hostname); actors.add(made);
        await made.request('open', { key, sheet }); return made;
      };
      let desktop = await mount('127.0.0.1', false), phone = await mount('localhost', true);
      assert(desktop.origin !== phone.origin, 'The browser reports two distinct HTTP origins');
      const desktopWords = 'Desktop origin only.\nExact trailing space. ', phoneWords = 'Phone origin only.\nDifferent trailing space. ';
      await desktop.request('type', { text: desktopWords }); await phone.request('type', { text: phoneWords });
      for (const [made, words] of [[desktop, desktopWords], [phone, phoneWords]]) {
        await made.request('close'); const reopened = await made.request('open', { key, sheet: made === phone });
        assert(reopened.text === words && reopened.stored.text === words && reopened.base === 'original base',
          'Close and reopen keep only this origin’s exact words and captured base');
        made.remove(); actors.delete(made);
      }
      desktop = await mount('127.0.0.1', false); phone = await mount('localhost', true);
      const beforeDesktop = await desktop.request('read'), beforePhone = await phone.request('read');
      assert(beforeDesktop.text === desktopWords && beforePhone.text === phoneWords && beforeDesktop.owner && beforePhone.owner,
        'Reload restores separate native snapshots and each origin still owns its own composer');
      assert(beforeDesktop.saves.length === 0 && beforePhone.saves.length === 0, 'Reload starts no Save on either origin');
      const landed = await desktop.request('save'), unaffected = await phone.request('read');
      assert(!landed.open && !landed.stored && landed.saves.length === 1 && landed.saves[0].text === desktopWords
        && landed.saves[0].capture.base === 'original base', 'Desktop acknowledgement removes only its own exact submission');
      assert(unaffected.open && unaffected.owner && unaffected.text === phoneWords && unaffected.stored.text === phoneWords
        && unaffected.saves.length === 0, 'Desktop Save neither acknowledges nor changes the phone’s unsent words');
      const phoneLanded = await phone.request('save');
      assert(!phoneLanded.open && !phoneLanded.stored && phoneLanded.saves.length === 1 && phoneLanded.saves[0].text === phoneWords
        && phoneLanded.saves[0].capture.base === 'original base', 'Phone still Saves its own exact words and base');
      await desktop.request('destroy'); await phone.request('destroy');
    });
  }
  globalThis.runComposerNoteRecovery = runComposerNoteRecovery;
})();
