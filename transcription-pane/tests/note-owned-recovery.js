/* U06 behavioral discriminators. Real note-editor/refine/writer scripts in independent documents; only storage and
 * transports are fixture-owned. These also run against the legacy editor with edit-records.js still present. */
(function (root) {
  'use strict';
  const P = 'opc_note_draft_v1:';
  function entries(storage, key) {
    const found = [];
    for (let i = 0; i < storage.length; i++) {
      const physical = storage.key(i); if (!physical?.startsWith(P)) continue;
      const value = storage.getItem(physical);
      try { const record = JSON.parse(value); if (record && typeof record.text === 'string' && (record.key === key || physical === P + key)) found.push({ physical, value, record }); }
      catch (_) { /* Corrupt fixture bytes are not a recovered edit. */ }
    }
    return found.sort((a, b) => (b.record.at || 0) - (a.record.at || 0) || (b.record.rev || 0) - (a.record.rev || 0));
  }
  function latest(storage, key, unsent = true) {
    const all = entries(storage, key);
    return all.find(entry => (!unsent || entry.record.text !== entry.record.base) && !all.some(other =>
      entry.record.id && other.record.id === entry.record.id && other.record.owner === entry.record.owner && other.record.rev > entry.record.rev))?.record || null;
  }
  function clear(storage, key) { for (const entry of entries(storage, key)) storage.removeItem(entry.physical); storage.removeItem(P + key); }
  const serialized = (storage, key) => JSON.stringify(entries(storage, key).map(entry => [entry.physical, entry.value]).sort());
  root.noteRecoveryFixture = Object.freeze({ entries, latest, clear, serialized });

  async function runOwnedNoteRecovery(record, writerOnly = false) {
    const H = root.ConversationHarness, frames = new Set(), observations = [];
    const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
    const until = async (fn, label) => { for (let i = 0; i < 100; i++) { if (fn()) return; await sleep(5); } throw Error(label + ' did not settle'); };
    const assert = (condition, message) => { if (!condition) throw Error(message); };
    const scenario = async (name, run) => { try { await run(); record('U06 ' + name, true); } catch (error) { record('U06 ' + name + ': ' + error.message, false); } finally { for (const actor of [...frames]) actor.remove(); } };
    let actorId = 0;
    async function mount(storage = H.makeStorage(), sheet = false, adapterFactory = value => value) {
      const frame = document.createElement('iframe'); frame.style.cssText = 'position:fixed;left:-2000px;width:1000px;height:800px'; document.body.append(frame);
      const loaded = new Promise(resolve => frame.addEventListener('load', resolve, { once: true }));
      frame.srcdoc = '<!doctype html><body></body>'; await loaded;
      const w = frame.contentWindow, d = w.document, id = 'U06 fixture ' + (++actorId), calls = [], writes = [], saves = [];
      const connection = storage.connect(id, change => { const event = new w.Event('storage'); Object.defineProperty(event, 'key', { value: change.key }); w.dispatchEvent(event); });
      const adapter = adapterFactory(connection);
      Object.defineProperty(w, 'localStorage', { configurable: true, value: adapter });
      w.confirm = () => true;
      const json = body => new w.Response(JSON.stringify(body), { headers: { 'Content-Type': 'application/json' } });
      w.fetch = (url, options = {}) => {
        if (String(url).includes('/api/item-stars/note-context')) return Promise.resolve(json({ schemaVersion: 1, item: 'A message from the assistant:\nInvented subject.', history: '', after: '', kind: 'message' }));
        if (String(url) === '/api/note-writer') return new Promise((resolve, reject) => { writes.push({ options, resolve: text => resolve(json({ schemaVersion: 1, text })) }); options.signal?.addEventListener('abort', () => reject(new w.DOMException('aborted', 'AbortError')), { once: true }); });
        return Promise.reject(Error('Unexpected inert route ' + url));
      };
      for (const asset of ['refine-defaults.js', 'refine-core.js', 'refine-settings.js', 'context-service.js', 'edit-records.js', 'note-editor.js']) {
        if (asset === 'context-service.js') {
          try {
            const response = await fetch(new URL('../static/' + asset, location.href), { cache: 'no-store' });
            if (!response.ok) continue;
            const script = d.createElement('script');
            script.textContent = await response.text();
            d.body.append(script);
          } catch (_) {}
          continue;
        }
        await new Promise((resolve, reject) => { const script = d.createElement('script'); script.src = new URL('../static/' + asset, location.href); script.onload = resolve; script.onerror = reject; d.body.append(script); });
      }
      const core = w.opcRefineCore;
      w.opcRefineCore = { ...core, callWithRetry: options => new Promise((resolve, reject) => { calls.push({ options, resolve }); options.signal?.addEventListener('abort', () => reject(Object.assign(Error('cancelled'), { userCanceled: true })), { once: true }); }) };
      w.opcRefineSettings = () => ({ provider: 'anthropic', model: 'fixture', apiKey: 'inert fixture key', thinking: 'medium' });
      const E = w.opcNoteEditor;
      E.configure({ sheet });
      const actor = { frame, w, d, storage, adapter, E, calls, writes, saves,
        node: selector => d.querySelector(selector), box: () => d.querySelector('.opc-note-text'),
        open(key = 'session:U06', text = 'saved base', save = value => { saves.push(value); return true; }) { return E.open({ title: 'Invented U06 note', key, text, context: writerOnly ? { item: 'item:U06' } : null, message: { text: 'Invented subject.' }, save }); },
        type(text) { const box = actor.box(); box.value = text; box.dispatchEvent(new w.Event('input', { bubbles: true })); },
        tap(selector) { actor.node(selector).click(); },
        escape() { actor.box().dispatchEvent(new w.KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })); },
        remove() { connection.disconnect(); frame.remove(); frames.delete(actor); } };
      frames.add(actor); return actor;
    }
    if (!writerOnly) {
      await scenario('§7 two owners same note Save/Cancel with a held ACK', async () => {
        const storage = H.makeStorage(), A = await mount(storage), B = await mount(storage); let ack;
        A.open('session:race', 'saved base', () => new Promise(resolve => ack = resolve)); B.open('session:race');
        A.type('A submitted words'); B.type('B unsent words'); A.tap('.opc-note-save');
        B.type('B newer words while A saves'); ack(true); await sleep(5);
        assert(entries(storage, 'session:race').some(e => e.record.text === 'B newer words while A saves'), 'A Save deleted B recovery');
        A.open('session:race'); A.type('A next edit'); B.type('B words before A Cancel'); A.tap('.opc-note-cancel');
        assert(entries(storage, 'session:race').some(e => e.record.text === 'B words before A Cancel'), 'A Cancel deleted B recovery');
      });
      await scenario('§7 write precisely between witness check and deletion', async () => {
        const storage = H.makeStorage(); let B, armed = false, interleaved = false;
        const A = await mount(storage, false, adapter => ({ ...adapter, get length() { return adapter.length; }, removeItem(key) {
          if (armed && key.startsWith(P)) { armed = false; interleaved = true; B.type('B writes inside deletion schedule'); } adapter.removeItem(key);
        } }));
        B = await mount(storage); A.open('session:delete-race'); B.open('session:delete-race'); A.type('A discard'); B.type('B before interleave');
        armed = true; A.tap('.opc-note-cancel');
        assert(interleaved && entries(storage, 'session:delete-race').some(e => e.record.text === 'B writes inside deletion schedule'), 'the write at the deletion boundary was lost');
      });
      for (const action of ['Save', 'Cancel']) await scenario('§7 explicit Restore then ' + action + ' never clears the source editor newer version', async () => {
        const storage = H.makeStorage(), A = await mount(storage); A.open('session:adopt'); A.type('source version for adoption');
        const source = entries(storage, 'session:adopt')[0], B = await mount(storage); B.open('session:adopt');
        const surface = B.node('.opc-note-recovery'); assert(surface, 'no existing recovery surface exposes adoption'); surface.open = true;
        await until(() => B.node('[data-edit-record-id="' + source.record.id + '"] button'), 'explicit Restore control');
        B.node('[data-edit-record-id="' + source.record.id + '"] button').click(); A.type('source newer after adoption');
        B.tap(action === 'Save' ? '.opc-note-save' : '.opc-note-cancel'); await sleep(5);
        assert(entries(storage, 'session:adopt').some(e => e.record.text === 'source newer after adoption'), 'settlement deleted the newer source version');
      });
      await scenario('§7 legacy restore owns its old base after later input', async () => {
        const storage = H.makeStorage({ [P + 'session:legacy']: JSON.stringify({ text: 'legacy unsent', base: 'legacy original base', at: 1 }) }), A = await mount(storage);
        A.open('session:legacy', 'fresh different server note'); assert(A.box().value === 'legacy unsent', 'legacy text not restored'); A.type('edited legacy words');
        assert(latest(storage, 'session:legacy').base === 'legacy original base', 'restore silently adopted the fresh server base');
        assert(storage.getItem(P + 'session:legacy') === null, 'legacy conversion was not settled');
      });
      await scenario('§7 late Save ACK after editor replacement preserves the newer edit', async () => {
        const storage = H.makeStorage(), A = await mount(storage); let ack;
        A.open('session:replace', 'saved base', () => new Promise(resolve => ack = resolve)); A.type('submitted'); A.tap('.opc-note-save');
        A.open('session:replace'); A.type('new replacement words'); ack(true); await sleep(5);
        assert(A.box()?.value === 'new replacement words' && latest(storage, 'session:replace').text === 'new replacement words', 'late ACK settled the replacement');
      });
      await scenario('W1 ACK before input after close/reopen keeps the replacement usable', async () => {
        const storage = H.makeStorage(), A = await mount(storage); let ack; const errors = [];
        A.w.addEventListener('error', event => errors.push(String(event.message || event.error || 'error')));
        A.open('session:held', 'saved base', () => new Promise(resolve => ack = resolve));
        A.type('submitted words'); A.tap('.opc-note-save');
        const captured = entries(storage, 'session:held').find(entry => entry.record.text === 'submitted words');
        assert(captured, 'the held Save did not capture a record');
        A.escape(); A.open('session:held', 'saved base');
        assert(A.box().value === 'submitted words', 'close/reopen while Save is held lost the submitted words');
        ack(true); await sleep(5);
        assert(storage.getItem(captured.physical) === null, 'the old ACK did not settle its captured version');
        assert(A.box()?.value === 'submitted words', 'the old ACK changed the replacement before input');
        assert(A.E.isOpen() && A.box() && !A.box().readOnly && !entries(storage, 'session:held').some(entry => entry.record.text === 'submitted words' && entry.record.base !== 'submitted words'), 'the replacement holds a live record, and input after the acknowledgement is recovered');
        A.type('words dictated after the old acknowledgement');
        assert(!errors.length, 'input after the old ACK threw ' + errors.join('; '));
        assert(latest(storage, 'session:held').text === 'words dictated after the old acknowledgement', 'input after the old ACK was not recovered');
        A.escape(); A.open('session:held', 'submitted words');
        assert(A.box().value === 'words dictated after the old acknowledgement', 'close/reopen after the old ACK showed the saved note instead of the later words');
        A.tap('.opc-note-save'); await sleep(5);
        assert(A.saves.at(-1) === 'words dictated after the old acknowledgement' && !A.E.isOpen(), 'Save after the old ACK did not keep the later words');
      });
      await scenario('W2 never-durable original and parked words stay on the recovery surface through Escape and a later write', async () => {
        const storage = H.makeStorage(), A = await mount(storage);
        A.open('session:memory', 'saved base');
        storage.fail();
        A.type('First complete dictated original\n ');
        A.tap('.opc-note-refine'); await until(() => A.calls.length === 1, 'first Refine');
        A.calls[0].resolve({ text: 'R1 current words' }); await sleep(5);
        A.tap('.opc-note-refine'); await until(() => A.calls.length === 2, 'second Refine');
        A.calls[1].resolve({ text: 'R2 current words' }); await sleep(5);
        assert(A.box().value === 'R2 current words', 'the second transform did not become current');
        assert(!entries(storage, 'session:memory').length, 'a durable original existed before the failing replacement');
        A.node('.opc-note-recovery').open = true;
        await until(() => A.d.body.textContent.includes('First complete dictated original\n '), 'Recovery lost the only full original');
        A.escape(); A.open('session:memory', 'saved base');
        A.node('.opc-note-recovery').open = true;
        await until(() => A.d.body.textContent.includes('First complete dictated original\n '), 'reopen lost the only full original');
        storage.recover();
        A.type('R2 current words verified');
        await sleep(5);
        assert(entries(storage, 'session:memory').some(entry => entry.record.original === 'First complete dictated original\n ' || entry.record.text === 'First complete dictated original\n '), 'input did not verify the only full original');
      });
      const lifetimeOriginal = 'Full dictated original with alpha detail\n ';
      const lifetimeCorrected = 'Full dictated original with corrected detail\n ';
      const recoveryPreviews = actor => [...actor.d.querySelectorAll('.opc-note-recovery pre')].map(node => node.textContent);
      const openFreshRecovery = async actor => {
        const surface = actor.node('.opc-note-recovery');
        assert(surface && !surface.hidden, 'Recovery is not mounted');
        surface.open = false;
        surface.open = true;
        await until(() => recoveryPreviews(actor).length, 'newly mounted Recovery did not paint');
        return recoveryPreviews(actor);
      };
      const originalLifetime = async (name, useOriginal) => scenario(name, async () => {
        const storage = H.makeStorage(), A = await mount(storage);
        A.open('session:lifetime', 'saved base');
        storage.fail();
        A.type(lifetimeOriginal);
        A.tap('.opc-note-refine');
        await until(() => A.calls.length === 1, 'lifetime Refine');
        A.calls[0].resolve({ text: 'R1 transformed words' });
        await sleep(5);
        assert(A.box().value === 'R1 transformed words', 'the transform did not become current');
        assert(!entries(storage, 'session:lifetime').length, 'the original was durable before it was used');
        const before = await openFreshRecovery(A);
        assert(before.includes(lifetimeOriginal), 'Recovery did not expose the exact original before use');
        if (useOriginal) {
          const button = [...A.d.querySelectorAll('.opc-note-recovery button')].find(node => node.textContent === 'Use original' && node.parentElement.querySelector('pre')?.textContent === lifetimeOriginal);
          assert(button, 'Recovery has no Use original control for the exact original');
          button.click();
        } else {
          assert(A.node('.opc-note-undo') && !A.node('.opc-note-undo').hidden, 'Undo is not offered');
          A.tap('.opc-note-undo');
        }
        await sleep(5);
        assert(A.box().value === lifetimeOriginal, 'the existing control did not put the exact original into the current box');
        A.type(lifetimeCorrected);
        assert(A.box().value === lifetimeCorrected, 'the correction did not land');
        A.escape();
        A.open('session:lifetime', 'saved base');
        const after = await openFreshRecovery(A);
        assert(after.includes(lifetimeOriginal), 'Escape/reopen lost the exact full original: ' + JSON.stringify(after));
        assert(!entries(storage, 'session:lifetime').some(entry => [entry.record.text, entry.record.original, entry.record.parked].includes(lifetimeOriginal)), 'a durable owner appeared while writes were still failing');
        storage.recover();
        A.type(lifetimeCorrected + ' kept');
        await sleep(5);
        const durable = entries(storage, 'session:lifetime').find(entry => [entry.record.text, entry.record.original, entry.record.parked].includes(lifetimeOriginal));
        assert(durable && storage.getItem(durable.physical) === durable.value, 'input did not publish a verified recovery tuple holding the exact original');
        const stored = JSON.parse(durable.value);
        assert([stored.text, stored.original, stored.parked].includes(lifetimeOriginal), 'the stored witness does not hold the exact original');
      });
      await originalLifetime('W2 never-durable original survives Undo into current text, a correction, Escape and a later input', false);
      await originalLifetime('W2 never-durable original survives Recovery Use original, a correction, Escape and a later input', true);
      await scenario('W2 never-durable original survives Undo, successive Recovery use, corrections, Escape and a later input', async () => {
        const original = 'Full dictated original with alpha detail\n ';
        const firstCorrection = 'Full dictated original with corrected detail\n ';
        const secondCorrection = 'Full dictated original with second correction detail\n ';
        const storage = H.makeStorage(), A = await mount(storage);
        const buttonFor = (label, words) => [...A.d.querySelectorAll('.opc-note-recovery button')].find(node => node.textContent === label && node.parentElement.querySelector('pre')?.textContent === words);
        A.open('session:handoff', 'saved base');
        storage.fail();
        A.type(original);
        A.tap('.opc-note-refine');
        await until(() => A.calls.length === 1, 'handoff Refine');
        A.calls[0].resolve({ text: 'R1 transformed words' });
        await sleep(5);
        assert(A.box().value === 'R1 transformed words', 'the transform did not become current');
        assert(!entries(storage, 'session:handoff').length, 'the original was durable before successive Recovery use');
        await openFreshRecovery(A);
        assert(A.node('.opc-note-undo') && !A.node('.opc-note-undo').hidden, 'Undo is not offered');
        A.tap('.opc-note-undo');
        await sleep(5);
        assert(A.box().value === original, 'Undo did not put the exact original into the current box');
        await openFreshRecovery(A);
        const useOriginal = buttonFor('Use original', original);
        assert(useOriginal && !useOriginal.disabled, 'newly rendered Recovery has no Use original for the retained snapshot');
        useOriginal.click();
        await sleep(5);
        assert(A.box().value === original, 'Recovery did not use the retained original');
        A.type(firstCorrection);
        assert(A.box().value === firstCorrection, 'the first correction did not land');
        await openFreshRecovery(A);
        const restoreOther = buttonFor('Restore this edit', original);
        assert(restoreOther && !restoreOther.disabled, 'newly rendered Recovery has no Restore this edit for the other exact current copy');
        restoreOther.click();
        await sleep(5);
        assert(A.box().value === original, 'Recovery did not restore the other exact current copy');
        A.type(secondCorrection);
        assert(A.box().value === secondCorrection, 'the second correction did not land');
        A.escape();
        A.open('session:handoff', 'saved base');
        const after = await openFreshRecovery(A);
        assert(after.includes(original), 'Escape/reopen lost the exact full original: ' + JSON.stringify(after));
        assert(after.includes(firstCorrection), 'Escape/reopen lost the first correction: ' + JSON.stringify(after));
        assert(after.includes(secondCorrection) || A.box().value === secondCorrection, 'Escape/reopen lost the second correction');
        assert(!entries(storage, 'session:handoff').some(entry => [entry.record.text, entry.record.original, entry.record.parked].includes(original)), 'a durable owner appeared while writes were still failing');
        storage.recover();
        A.type(secondCorrection + ' kept');
        await sleep(5);
        const durable = entries(storage, 'session:handoff');
        const holds = (entry, text) => [entry.record.text, entry.record.original, entry.record.parked].includes(text);
        const originalOwner = durable.find(entry => holds(entry, original));
        assert(originalOwner && storage.getItem(originalOwner.physical) === originalOwner.value, 'input did not publish a verified recovery tuple holding the exact original');
        const stored = JSON.parse(originalOwner.value);
        assert([stored.text, stored.original, stored.parked].includes(original), 'the stored witness does not hold the exact original');
        assert(durable.some(entry => entry.record.text === secondCorrection + ' kept'), 'the later correction was dropped when storage returned');
        assert(durable.some(entry => holds(entry, firstCorrection)), 'the earlier correction was dropped when storage returned');
      });
      await scenario('W2 never-durable parked words stay on the recovery surface when a later write succeeds', async () => {
        const storage = H.makeStorage(), A = await mount(storage);
        A.open('session:parked', 'saved base');
        storage.fail();
        A.type('words before the parked result');
        A.tap('.opc-note-refine'); await until(() => A.calls.length === 1, 'first parked Refine');
        A.type('later words beside the first result');
        A.calls[0].resolve({ text: 'unresolved parked one' }); await sleep(5);
        assert(!entries(storage, 'session:parked').length, 'parked words were durable before replacement');
        A.tap('.opc-note-refine'); await until(() => A.calls.length === 2, 'second parked Refine');
        A.type('later words beside the second result');
        A.calls[1].resolve({ text: 'unresolved parked two' }); await sleep(5);
        storage.recover();
        A.node('.opc-note-recovery').open = true;
        await until(() => A.d.body.textContent.includes('unresolved parked one'), 'Recovery lost unresolved parked words');
        A.type('current after parked replacement');
        await sleep(5);
        assert(entries(storage, 'session:parked').some(entry => entry.record.parked === 'unresolved parked one' || entry.record.text === 'unresolved parked one' || entry.record.original === 'unresolved parked one'), 'the later write did not verify unresolved parked words');
      });
      await scenario('§7 background RA&S late ACK after replacement and another owner input', async () => {
        const storage = H.makeStorage(), A = await mount(storage), B = await mount(storage); let ack;
        A.open('session:background', 'saved base', () => new Promise(resolve => ack = resolve)); B.open('session:background');
        A.type('original before RA&S'); A.tap('.opc-note-ras'); A.tap('.opc-note-ras-refine'); await until(() => A.calls.length, 'Refine request');
        A.open('view:replacement'); A.type('other note words'); B.type('B words during background Refine');
        A.calls[0].resolve({ text: 'refined result' }); await until(() => ack, 'Save request'); B.type('B newer before background ACK'); ack(true); await sleep(5);
        assert(A.box()?.value === 'other note words', 'background result touched replacement window');
        assert(entries(storage, 'session:background').some(e => e.record.text === 'B newer before background ACK'), 'background ACK deleted another owner');
        assert(entries(storage, 'session:background').some(e => e.record.original === 'original before RA&S'), 'background settlement lost the full original');
      });
      await scenario('§7 pane reload and generation/view change retain pre-Refine original and Undo', async () => {
        const storage = H.makeStorage(), A = await mount(storage); A.open(); A.type('untrimmed original\n '); A.tap('.opc-note-refine');
        await until(() => A.calls.length, 'Refine request'); A.calls[0].resolve({ text: 'clean current words' }); await sleep(5); A.remove();
        const B = await mount(storage, true); B.open();
        assert(B.box().value === 'clean current words', 'reload lost current words');
        assert(entries(storage, 'session:U06').some(e => e.record.original === 'untrimmed original\n '), 'reload lost full original');
        assert(!B.node('.opc-note-undo').hidden, 'reload offers no original recovery control'); B.tap('.opc-note-undo');
        assert(B.box().value === 'untrimmed original\n ', 'Undo after reload lost exact original');
        B.E.close(); B.open('view:different'); B.E.close(); B.open(); assert(B.box().value === 'untrimmed original\n ', 'view change re-based recovered words');
      });
      await scenario('§7 pane reload while Refine is held keeps the pre-transform words without a pending-run fiction', async () => {
        const storage = H.makeStorage(), A = await mount(storage); A.open(); A.type('words before interrupted Refine\n '); A.tap('.opc-note-refine');
        await until(() => A.calls.length, 'held Refine request'); A.remove();
        const B = await mount(storage); B.open();
        assert(B.box().value === 'words before interrupted Refine\n ' && !B.E.pending().length && !B.box().readOnly, 'reload invented a running job or lost current words');
        assert(entries(storage, 'session:U06').some(e => e.record.original === 'words before interrupted Refine\n '), 'interrupted Refine original was memory only');
      });
      await scenario('§7 result arriving after later input parks a complete tuple through reload', async () => {
        const storage = H.makeStorage(), A = await mount(storage); A.open(); A.type('before the request'); A.tap('.opc-note-refine'); await until(() => A.calls.length, 'Refine request');
        assert(A.box().readOnly, 'U43 read-only state changed'); A.type('later input injected at the result boundary'); A.calls[0].resolve({ text: 'valid parked result' }); await sleep(5);
        assert(A.box().value === 'later input injected at the result boundary', 'result overwrote later input'); A.remove();
        const B = await mount(storage); B.open(); const recovered = latest(storage, 'session:U06');
        assert(recovered.original === 'before the request' && recovered.parked === 'valid parked result', 'reload tuple is incomplete');
        B.tap('.opc-note-undo'); assert(B.box().value === 'valid parked result', 'parked result cannot be used');
        assert(entries(storage, 'session:U06').some(e => e.record.parked === 'later input injected at the result boundary'), 'using result discarded later words');
      });
      await scenario('§7 quota/full write failure keeps memory through Escape and does not block Save', async () => {
        const storage = H.makeStorage(), A = await mount(storage); A.open(); storage.fail(); A.type('memory original'); A.tap('.opc-note-refine'); await until(() => A.calls.length, 'Refine request');
        A.calls[0].resolve({ text: 'memory current' }); await sleep(5);
        assert(/not kept locally/.test(A.d.body.textContent), 'memory-only failure is hidden'); A.escape(); A.open();
        assert(A.box().value === 'memory current' && !A.node('.opc-note-undo').hidden, 'Escape lost the complete memory record');
        A.tap('.opc-note-undo'); assert(A.box().value === 'memory original', 'memory-only original is missing');
        A.tap('.opc-note-save'); await sleep(5); assert(A.saves[0] === 'memory original' && !A.E.isOpen(), 'local failure blocked Save');
      });
      await scenario('§7 desktop and phone independent origin recovery', async () => {
        const desktop = H.makeStorage(), phone = H.makeStorage(), A = await mount(desktop), B = await mount(phone, true);
        A.open(); B.open(); A.type('desktop origin only'); B.type('phone origin only'); A.escape(); B.escape();
        A.open(); B.open(); assert(A.box().value === 'desktop origin only' && B.box().value === 'phone origin only', 'independent origins were treated as synchronized');
      });
      await scenario('§7 retirement MN1 repeated Save/Cancel/reload leaves zero eligible note residue and protects full words', async () => {
        const storage = H.makeStorage(), protectedActor = await mount(storage); protectedActor.open('session:protected'); protectedActor.type('protected full original'); protectedActor.tap('.opc-note-refine'); await until(() => protectedActor.calls.length, 'Refine request');
        protectedActor.calls[0].resolve({ text: 'protected current' }); await sleep(5); protectedActor.tap('.opc-note-save'); await sleep(5);
        for (let reopen = 0; reopen < 5; reopen++) {
          protectedActor.open('session:protected', 'protected current'); protectedActor.tap('.opc-note-save'); await sleep(1);
          assert(entries(storage, 'session:protected').length === 1, 'same-owner settled reopen accumulated duplicate original bookkeeping');
        }
        const protectedBytes = serialized(storage, 'session:protected');
        for (let cycle = 0; cycle < 5; cycle++) {
          const A = await mount(storage, cycle % 2 === 1);
          for (const kind of ['session', 'item', 'view', 'recent-root']) { const key = kind + ':cycle-' + cycle; A.open(key); A.type('settled cycle words'); A.tap('.opc-note-save'); await sleep(1); A.open(key, 'settled cycle words'); A.type('cancelled cycle words'); A.tap('.opc-note-cancel'); }
          A.remove(); const snapshot = storage.snapshot(), all = Object.entries(snapshot.entries).filter(([key]) => key.startsWith(P)).map(([, value]) => JSON.parse(value));
          const eligible = all.filter(r => r.text === r.base && r.original == null && r.parked == null);
          observations.push({ cycle, totalKeys: snapshot.keys, serializedBytes: snapshot.serializedBytes, protectedRecords: all.length - eligible.length, eligibleResolved: eligible.length });
          assert(!eligible.length && serialized(storage, 'session:protected') === protectedBytes, 'retirement pruned protected words or left resolved residue');
        }
      });
    } else {
      await scenario('§7 pre-writer original survives accepted blocks and reload with Undo', async () => {
        const storage = H.makeStorage(), A = await mount(storage); A.open(); A.type('full pre-writer words\n '); A.tap('.opc-note-write'); await until(() => A.writes.length, 'writer request');
        assert(entries(storage, 'session:U06').some(e => e.record.original === 'full pre-writer words\n '), 'pre-writer original is only in memory');
        A.writes[0].resolve('<<<NOTE-BLOCK>>>\nAccepted writer words'); await until(() => A.node('.opc-note-picker-ok'), 'writer picker'); A.tap('.opc-note-picker-ok'); A.remove();
        const B = await mount(storage); B.open(); assert(B.box().value === 'Accepted writer words' && !B.node('.opc-note-undo').hidden, 'reload lost blocks or original control');
        B.tap('.opc-note-undo'); assert(B.box().value === 'full pre-writer words\n ', 'writer original not exact after reload');
      });
      await scenario('§7 accepted writer result parks beside later input through reload', async () => {
        const storage = H.makeStorage(), A = await mount(storage); A.open(); A.type('writer starting words'); A.tap('.opc-note-write'); await until(() => A.writes.length, 'writer request');
        A.type('later writer input'); A.writes[0].resolve('<<<NOTE-BLOCK>>>\nParked writer result'); await until(() => A.node('.opc-note-picker-ok'), 'writer picker'); A.tap('.opc-note-picker-ok'); A.remove();
        const B = await mount(storage); B.open(); const recovered = latest(storage, 'session:U06');
        assert(B.box().value === 'later writer input' && recovered.original === 'writer starting words' && recovered.parked === 'Parked writer result', 'writer tuple lost later/current/original/result words');
      });
      await scenario('§7 writer quota failure remains honest and Save remains available', async () => {
        const storage = H.makeStorage(), A = await mount(storage); A.open(); storage.fail(); A.type('memory writer original'); A.tap('.opc-note-write'); await until(() => A.writes.length, 'writer request');
        A.writes[0].resolve('<<<NOTE-BLOCK>>>\nMemory writer result'); await until(() => A.node('.opc-note-picker-ok'), 'writer picker'); A.tap('.opc-note-picker-ok');
        assert(/not kept locally/.test(A.d.body.textContent), 'writer durability failure is hidden'); A.E.close(); A.open();
        assert(A.box().value === 'Memory writer result', 'writer memory result disappeared'); A.tap('.opc-note-undo'); assert(A.box().value === 'memory writer original', 'writer memory original disappeared');
        A.tap('.opc-note-save'); await sleep(5); assert(A.saves[0] === 'memory writer original' && !A.E.isOpen(), 'writer local failure blocked Save');
      });
    }
    root.u06RecoveryObservations = observations;
  }
  root.runOwnedNoteRecovery = runOwnedNoteRecovery;

  async function runProtectedSourceSettlement(record) {
    const H = root.ConversationHarness, frames = new Set();
    const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
    const until = async (fn, label) => { for (let i = 0; i < 100; i++) { if (fn()) return; await sleep(5); } throw Error(label + ' did not settle'); };
    const assert = (condition, message) => { if (!condition) throw Error(message); };
    const scenario = async (name, run) => { try { await run(); record('U06 ' + name, true); } catch (error) { record('U06 ' + name + ': ' + error.message, false); } finally { for (const actor of [...frames]) actor.remove(); } };
    let actorId = 0;
    async function mount(storage) {
      const frame = document.createElement('iframe'); frame.style.cssText = 'position:fixed;left:-2000px;width:1000px;height:800px'; document.body.append(frame);
      const loaded = new Promise(resolve => frame.addEventListener('load', resolve, { once: true }));
      frame.srcdoc = '<!doctype html><body></body>'; await loaded;
      const w = frame.contentWindow, d = w.document, id = 'U06 protected history ' + (++actorId), calls = [], saves = [];
      const connection = storage.connect(id, change => { const event = new w.Event('storage'); Object.defineProperty(event, 'key', { value: change.key }); w.dispatchEvent(event); });
      Object.defineProperty(w, 'localStorage', { configurable: true, value: connection });
      w.confirm = () => true;
      w.fetch = () => Promise.reject(Error('No live transport is permitted in this isolated fixture.'));
      for (const asset of ['refine-defaults.js', 'refine-core.js', 'refine-settings.js', 'context-service.js', 'edit-records.js', 'note-editor.js']) {
        if (asset === 'context-service.js') {
          try {
            const response = await fetch(new URL('../static/' + asset, location.href), { cache: 'no-store' });
            if (!response.ok) continue;
            const script = d.createElement('script');
            script.textContent = await response.text();
            d.body.append(script);
          } catch (_) {}
          continue;
        }
        await new Promise((resolve, reject) => { const script = d.createElement('script'); script.src = new URL('../static/' + asset, location.href); script.onload = resolve; script.onerror = reject; d.body.append(script); });
      }
      const core = w.opcRefineCore;
      w.opcRefineCore = { ...core, callWithRetry: options => new Promise((resolve, reject) => { calls.push({ options, resolve }); options.signal?.addEventListener('abort', () => reject(Object.assign(Error('cancelled'), { userCanceled: true })), { once: true }); }) };
      w.opcRefineSettings = () => ({ provider: 'anthropic', model: 'fixture', apiKey: 'inert fixture key', thinking: 'medium' });
      const E = w.opcNoteEditor;
      const actor = { w, d, E, calls, saves,
        node: selector => d.querySelector(selector), box: () => d.querySelector('.opc-note-text'),
        open(key, text) { return E.open({ title: 'Invented protected history note', key, text, save: value => { saves.push(value); return true; } }); },
        type(text) { const box = actor.box(); box.value = text; box.dispatchEvent(new w.Event('input', { bubbles: true })); },
        tap(selector) { actor.node(selector).click(); },
        escape() { actor.box().dispatchEvent(new w.KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })); },
        remove() { connection.disconnect(); frame.remove(); frames.delete(actor); } };
      frames.add(actor); return actor;
    }
    const S = 'Saved note before dictation', O = 'Exact full dictated original with an independent detail\n ';
    const R1 = 'First Refine result retaining the original', T = 'Second Refine result before the source page goes away';
    const C = 'Corrected note saved after recovery';
    for (const action of ['Save', 'Cancel']) await scenario('protected source history after two Refines does not become the next draft on ' + action, async () => {
      const storage = H.makeStorage(), key = 'session:protected-history-' + action, D1 = await mount(storage);
      D1.open(key, S); D1.type(O);
      for (const [index, result] of [R1, T].entries()) {
        D1.tap('.opc-note-refine');
        await until(() => D1.calls.length === index + 1, 'Refine request');
        D1.calls[index].resolve({ text: result });
        await until(() => D1.box().value === result && !D1.node('.opc-note-save').disabled, 'Refine result');
      }
      const before = entries(storage, key);
      const selected = before.find(entry => entry.record.text === T);
      const protectedOlder = before.find(entry => entry.record.original === O);
      assert(selected && protectedOlder && selected.record.id === protectedOlder.record.id && selected.physical !== protectedOlder.physical, 'real Refine did not leave protected history beside the latest source');
      D1.escape(); D1.remove();
      const D2 = await mount(storage); D2.open(key, S);
      assert(D2.box().value === T && !!D2.node('.opc-note-restored'), 'D2 was not offered exact T with the restored banner');
      assert(storage.getItem(selected.physical) === selected.value && storage.getItem(protectedOlder.physical) === protectedOlder.value, 'opening consumed a source revision');
      if (action === 'Save') { D2.type(C); D2.tap('.opc-note-save'); } else D2.tap('.opc-note-cancel');
      await until(() => !D2.E.isOpen(), 'Explicit settlement');
      if (action === 'Save') assert(D2.saves.at(-1) === C, 'Save did not submit C');
      else assert(!D2.saves.length, 'Cancel called the saver');
      assert(storage.getItem(selected.physical) === null, 'the selected latest witness remained');
      assert(entries(storage, key).some(entry => [entry.record.text, entry.record.original, entry.record.parked].includes(O)), 'exact O was dropped at settlement');
      const saved = action === 'Save' ? C : S;
      D2.open(key, saved);
      assert(D2.box().value === saved && !D2.node('.opc-note-restored'), 'reopen offered protected history: ' + D2.box().value);
      D2.node('.opc-note-recovery').open = true;
      await until(() => [...D2.d.querySelectorAll('.opc-note-recovery pre')].some(node => node.textContent === O), 'same-page Recovery lost exact O');
      D2.escape(); D2.remove();
      const D3 = await mount(storage); D3.open(key, saved);
      assert(D3.box().value === saved && !D3.node('.opc-note-restored'), 'new page offered protected history: ' + D3.box().value);
      D3.node('.opc-note-recovery').open = true;
      await until(() => [...D3.d.querySelectorAll('.opc-note-recovery pre')].some(node => node.textContent === O), 'newly mounted Recovery lost exact O');
      D3.tap('.opc-note-save');
      await until(() => !D3.E.isOpen(), 'Quick Save');
      assert(D3.saves.at(-1) === saved, 'quick Save submitted protected history: ' + D3.saves.at(-1));
      const after = entries(storage, key);
      const automatic = after.filter(entry => {
        const newerSame = after.some(other => other.record.id === entry.record.id && other.record.owner === entry.record.owner && other.record.rev > entry.record.rev);
        const shadowed = entry.record.text !== entry.record.base && after.some(other => other.record.id === entry.record.id && other.record.text === other.record.base && other.record.rev > entry.record.rev);
        return !newerSame && !shadowed;
      });
      assert(!automatic.some(entry => entry.record.text === R1 || entry.record.text === T), 'retained history is still an automatic current candidate');
      assert(after.some(entry => entry.record.id === protectedOlder.record.id && entry.record.owner !== protectedOlder.record.owner && entry.record.text === entry.record.base), 'finish did not leave settling-tab evidence beside the source history');
      assert(after.some(entry => [entry.record.text, entry.record.original, entry.record.parked].includes(O)), 'quick Save dropped exact O');
    });
  }
  root.runProtectedSourceSettlement = runProtectedSourceSettlement;

  async function runTakeOverSettlement(record) {
    const H = root.ConversationHarness, frames = new Set();
    const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
    const until = async (fn, label) => { for (let i = 0; i < 80; i++) { if (fn()) return; await sleep(5); } throw Error(label + ' did not settle'); };
    const assert = (condition, message) => { if (!condition) throw Error(message); };
    const scenario = async (name, run) => { try { await run(); record('U06 ' + name, true); } catch (error) { record('U06 ' + name + ': ' + error.message, false); } finally { for (const actor of [...frames]) actor.remove(); } };
    let actorId = 0;
    async function mount(storage) {
      const frame = document.createElement('iframe'); frame.style.cssText = 'position:fixed;left:-2000px;width:1000px;height:800px'; document.body.append(frame);
      const loaded = new Promise(resolve => frame.addEventListener('load', resolve, { once: true }));
      frame.srcdoc = '<!doctype html><body></body>'; await loaded;
      const w = frame.contentWindow, d = w.document, calls = [], saves = [];
      const connection = storage.connect('U06 takeover ' + (++actorId), change => { const event = new w.Event('storage'); Object.defineProperty(event, 'key', { value: change.key }); w.dispatchEvent(event); });
      Object.defineProperty(w, 'localStorage', { configurable: true, value: connection });
      w.confirm = () => true;
      w.fetch = () => Promise.reject(Error('No live transport is permitted in this isolated fixture.'));
      for (const asset of ['refine-defaults.js', 'refine-core.js', 'refine-settings.js', 'context-service.js', 'edit-records.js', 'note-editor.js']) {
        if (asset === 'context-service.js') {
          try {
            const response = await fetch(new URL('../static/' + asset, location.href), { cache: 'no-store' });
            if (!response.ok) continue;
            const script = d.createElement('script');
            script.textContent = await response.text();
            d.body.append(script);
          } catch (_) {}
          continue;
        }
        await new Promise((resolve, reject) => { const script = d.createElement('script'); script.src = new URL('../static/' + asset, location.href); script.onload = resolve; script.onerror = reject; d.body.append(script); });
      }
      const core = w.opcRefineCore;
      w.opcRefineCore = { ...core, callWithRetry: options => new Promise((resolve, reject) => { calls.push({ options, resolve }); options.signal?.addEventListener('abort', () => reject(Object.assign(Error('cancelled'), { userCanceled: true })), { once: true }); }) };
      w.opcRefineSettings = () => ({ provider: 'anthropic', model: 'fixture', apiKey: 'inert fixture key', thinking: 'medium' });
      const E = w.opcNoteEditor;
      const actor = { w, d, E, calls, saves,
        node: selector => d.querySelector(selector), box: () => d.querySelector('.opc-note-text'),
        open(key, text) { return E.open({ title: 'Invented take-over note', key, text, save: value => { saves.push(value); return true; } }); },
        type(text) { const box = actor.box(); box.value = text; box.dispatchEvent(new w.Event('input', { bubbles: true })); },
        tap(selector) { actor.node(selector).click(); },
        escape() { actor.box().dispatchEvent(new w.KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true })); },
        remove() { connection.disconnect(); frame.remove(); frames.delete(actor); } };
      frames.add(actor); return actor;
    }
    async function refine(actor, text) {
      const before = actor.calls.length;
      actor.tap('.opc-note-refine');
      await until(() => actor.calls.length === before + 1, 'Refine request');
      actor.calls[before].resolve({ text });
      await until(() => actor.box().value === text, 'Refine result');
    }
    function buttonFor(actor, label, word) {
      return [...actor.d.querySelectorAll('.opc-note-recovery button')].find(button => {
        if (button.textContent !== label) return false;
        if (word == null) return true;
        return button.parentElement?.querySelector('pre')?.textContent === word;
      });
    }
    async function clickRecovery(actor, label, word) {
      actor.node('.opc-note-recovery').open = true;
      await until(() => buttonFor(actor, label, word), 'recovery ' + label + (word == null ? '' : ' ' + JSON.stringify(word)));
      const button = buttonFor(actor, label, word);
      const details = button.closest('details'); if (details) details.open = true;
      button.click();
      await sleep(5);
    }
    function automaticTexts(actor, storage, key) {
      const found = entries(storage, key).map(entry => ({ record: entry.record }));
      return actor.w.opcEditRecords.automaticCandidates(found).filter(entry => entry.record.text !== entry.record.base).map(entry => entry.record.text);
    }
    async function expectSaved(actor, storage, key, saved, stale, kept) {
      actor.open(key, saved);
      assert(actor.box().value === saved, 'box showed ' + JSON.stringify(actor.box().value) + ' instead of ' + JSON.stringify(saved));
      assert(!actor.node('.opc-note-restored'), 'restored banner offered stale words');
      const texts = automaticTexts(actor, storage, key);
      for (const bad of stale) assert(!texts.includes(bad), 'storage still offers ' + JSON.stringify(bad));
      for (const word of kept) assert(entries(storage, key).some(entry => [entry.record.text, entry.record.original, entry.record.parked].includes(word)), 'protected word lost: ' + JSON.stringify(word));
      actor.tap('.opc-note-save');
      await until(() => !actor.E.isOpen(), 'quick Save');
      assert(actor.saves.at(-1) === saved, 'quick Save submitted ' + JSON.stringify(actor.saves.at(-1)));
    }
    const S = 'Saved note', T = 'First page unsent text', T2 = 'Middle page replacement', U = 'Live page unsent text', C = 'Corrected saved text';
    const O = 'Exact dictated original', R1 = 'First refine result', TT = 'Second refine result', PARKED = 'Parked refine result';
    async function twoHop(storage, key) {
      const d1 = await mount(storage); d1.open(key, S); d1.type(T); d1.escape(); d1.remove();
      const d2 = await mount(storage); d2.open(key, S);
      assert(d2.box().value === T && !!d2.node('.opc-note-restored'), 'middle page was not offered T');
      d2.escape(); d2.remove();
    }
    for (const action of ['Save', 'Cancel']) {
      await scenario('W1(a) two-hop pickup ends on ' + action, async () => {
        const storage = H.makeStorage(), key = 'session:w1a-' + action;
        await twoHop(storage, key);
        const d3 = await mount(storage); d3.open(key, S);
        assert(d3.box().value === T && !!d3.node('.opc-note-restored'), 'D3 was not offered T');
        if (action === 'Save') { d3.type(C); d3.tap('.opc-note-save'); } else d3.tap('.opc-note-cancel');
        await until(() => !d3.E.isOpen(), action);
        await expectSaved(d3, storage, key, action === 'Save' ? C : S, [T], []);
      });
      await scenario('W1(b) typed middle page ends on ' + action, async () => {
        const storage = H.makeStorage(), key = 'session:w1b-' + action;
        const d1 = await mount(storage); d1.open(key, S); d1.type(T); d1.escape(); d1.remove();
        const d2 = await mount(storage); d2.open(key, S); d2.type(T2); d2.escape(); d2.remove();
        const d3 = await mount(storage); d3.open(key, S);
        assert(d3.box().value === T2 && !!d3.node('.opc-note-restored'), 'D3 was not offered T2');
        if (action === 'Save') { d3.type(C); d3.tap('.opc-note-save'); } else d3.tap('.opc-note-cancel');
        await until(() => !d3.E.isOpen(), action);
        await expectSaved(d3, storage, key, action === 'Save' ? C : S, [T, T2], []);
      });
      await scenario('W2(a) Use original ends on ' + action, async () => {
        const storage = H.makeStorage(), key = 'session:w2a-' + action, a = await mount(storage);
        a.open(key, S); a.type(O); await refine(a, R1); await refine(a, TT);
        await clickRecovery(a, 'Use original', O);
        assert(a.box().value === O, 'Use original did not show O');
        if (action === 'Save') a.tap('.opc-note-save'); else a.tap('.opc-note-cancel');
        await until(() => !a.E.isOpen(), action);
        await expectSaved(a, storage, key, action === 'Save' ? O : S, [TT, R1], [O]);
      });
      await scenario('W2(c) Restore this edit ends on ' + action, async () => {
        const storage = H.makeStorage(), key = 'session:w2c-' + action, b = await mount(storage);
        b.open(key, S);
        const a = await mount(storage); a.open(key, S); a.type(O); await refine(a, R1); await refine(a, TT); a.escape(); a.remove();
        await clickRecovery(b, 'Restore this edit', TT);
        assert(b.box().value === TT, 'Restore this edit did not show T');
        if (action === 'Save') { b.type(C); b.tap('.opc-note-save'); } else b.tap('.opc-note-cancel');
        await until(() => !b.E.isOpen(), action);
        await expectSaved(b, storage, key, action === 'Save' ? C : S, [TT, R1], [O]);
      });
      await scenario('M2 Use original survives Escape and reload on ' + action, async () => {
        const storage = H.makeStorage(), key = 'session:m2-' + action, a = await mount(storage);
        a.open(key, S); a.type(O); await refine(a, R1); await refine(a, TT);
        await clickRecovery(a, 'Use original', O);
        a.escape(); a.remove();
        const again = await mount(storage); again.open(key, S);
        assert(again.box().value === O && !!again.node('.opc-note-restored'), 'reload did not offer the adopted original');
        if (action === 'Save') again.tap('.opc-note-save'); else again.tap('.opc-note-cancel');
        await until(() => !again.E.isOpen(), action);
        await expectSaved(again, storage, key, action === 'Save' ? O : S, [TT, R1], [O]);
      });
    }
    await scenario('W1(c) two live pages Save ends the draft in both', async () => {
      const storage = H.makeStorage(), key = 'session:w1c', a = await mount(storage), b = await mount(storage);
      a.open(key, S); a.type(U); a.escape(); await sleep(40);
      b.open(key, S); assert(b.box().value === U && !!b.node('.opc-note-restored'), 'B was not offered U'); b.escape(); await sleep(40);
      a.open(key, S); assert(a.box().value === U, 'A reopen was not offered U'); a.type(C); a.tap('.opc-note-save');
      await until(() => !a.E.isOpen(), 'Save');
      await expectSaved(a, storage, key, C, [U], []);
      b.open(key, C); assert(b.box().value === C && !b.node('.opc-note-restored'), 'live B still offered U');
    });
    await scenario('W2(b) later page Use original then Save', async () => {
      const storage = H.makeStorage(), key = 'session:w2b', a = await mount(storage);
      a.open(key, S); a.type(O); await refine(a, R1); await refine(a, TT); a.escape(); a.remove();
      const b = await mount(storage); b.open(key, S);
      assert(b.box().value === TT && !!b.node('.opc-note-restored'), 'B was not offered T');
      await clickRecovery(b, 'Use original', O);
      b.tap('.opc-note-save'); await until(() => !b.E.isOpen(), 'Save');
      await expectSaved(b, storage, key, O, [TT, R1], [O]);
    });
    await scenario('M1 Delete note after a two-hop pickup', async () => {
      const storage = H.makeStorage(), key = 'session:m1-delete';
      await twoHop(storage, key);
      const d3 = await mount(storage); d3.open(key, S);
      d3.tap('.opc-note-delete'); await until(() => !d3.E.isOpen(), 'Delete');
      assert(d3.saves.at(-1) === '', 'Delete did not save an empty note');
      await expectSaved(d3, storage, key, '', [T], []);
    });
    await scenario('M1 RA&S after a two-hop pickup', async () => {
      const storage = H.makeStorage(), key = 'session:m1-ras';
      await twoHop(storage, key);
      const d3 = await mount(storage); d3.open(key, S);
      d3.tap('.opc-note-ras'); d3.tap('.opc-note-ras-refine');
      await until(() => d3.calls.length, 'RA&S Refine');
      d3.calls[0].resolve({ text: C });
      await until(() => d3.saves.at(-1) === C, 'RA&S Save');
      await expectSaved(d3, storage, key, C, [T], []);
    });
    await scenario('M1 Send shortcut after a two-hop pickup', async () => {
      const storage = H.makeStorage(), key = 'session:m1-send';
      await twoHop(storage, key);
      const d3 = await mount(storage); d3.open(key, S); d3.type(C);
      d3.box().dispatchEvent(new d3.w.KeyboardEvent('keydown', { key: 'Enter', ctrlKey: true, bubbles: true, cancelable: true }));
      await until(() => !d3.E.isOpen(), 'Send shortcut');
      assert(d3.saves.at(-1) === C, 'Send shortcut did not save C');
      await expectSaved(d3, storage, key, C, [T], []);
    });
    await scenario('M3 stale own-current Use original then Save', async () => {
      const storage = H.makeStorage(), key = 'session:m3', a = await mount(storage);
      a.open(key, S); a.type(O); await refine(a, R1);
      a.node('.opc-note-recovery').open = true;
      await until(() => [...a.d.querySelectorAll('button')].some(node => node.textContent === 'Use original'), 'Use original control');
      const button = [...a.d.querySelectorAll('button')].find(node => node.textContent === 'Use original');
      a.type(R1 + ' plus a few words');
      button.click(); await sleep(5);
      assert(a.box().value === O, 'stale Use original did not show O');
      a.tap('.opc-note-save'); await until(() => !a.E.isOpen(), 'Save');
      await expectSaved(a, storage, key, O, [R1, R1 + ' plus a few words'], [O]);
    });
    await scenario('M4 Use parked result in an automatic copy then Cancel', async () => {
      const storage = H.makeStorage(), key = 'session:m4-parked', a = await mount(storage);
      a.open(key, S); a.type(O);
      const before = a.calls.length; a.tap('.opc-note-refine'); await until(() => a.calls.length === before + 1, 'parked Refine');
      a.type('words typed while Refine runs');
      a.calls[before].resolve({ text: PARKED }); await sleep(5);
      await refine(a, TT); a.escape(); a.remove();
      const b = await mount(storage); b.open(key, S);
      assert(b.box().value === TT && !!b.node('.opc-note-restored'), 'the window was not an automatic copy of T');
      b.node('.opc-note-recovery').open = true;
      await until(() => [...b.d.querySelectorAll('button')].some(node => node.textContent === 'Use parked result'), 'Use parked result control');
      [...b.d.querySelectorAll('button')].find(node => node.textContent === 'Use parked result').click();
      await sleep(5);
      assert(b.box().value === PARKED, 'Use parked result did not show the parked words');
      b.tap('.opc-note-cancel'); await until(() => !b.E.isOpen(), 'Cancel');
      await expectSaved(b, storage, key, S, [TT, 'words typed while Refine runs'], [PARKED, O]);
    });
    await scenario('M4 Restore this edit in an automatic copy then Save', async () => {
      const storage = H.makeStorage(), key = 'session:m4-restore', a = await mount(storage);
      a.open(key, S); a.type(O); await refine(a, R1); await refine(a, TT); a.escape(); a.remove();
      const b = await mount(storage); b.open(key, S);
      assert(b.box().value === TT && !!b.node('.opc-note-restored'), 'the window was not an automatic copy');
      b.node('.opc-note-recovery').open = true;
      await until(() => [...b.d.querySelectorAll('button')].some(node => node.textContent === 'Restore this edit'), 'Restore this edit control');
      const button = [...b.d.querySelectorAll('button')].find(node => node.textContent === 'Restore this edit');
      b.type('copy typing');
      button.click(); await sleep(5);
      b.type(C); b.tap('.opc-note-save'); await until(() => !b.E.isOpen(), 'Save');
      await expectSaved(b, storage, key, C, [TT, 'copy typing', R1], [O]);
    });
  }
  root.runTakeOverSettlement = runTakeOverSettlement;
})(globalThis);
