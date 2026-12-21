/* Current single-pill One-Pass Reply browser checks for reply.html: R1 persistence, R2 one speaking-box pill,
 * R3 structure+plan Send, R4 clean Send and pill selection, R5 ownership/take-back, R6 reload retention,
 * R7 messageView and context. A blank intermediate document holds the real Reply documents; native
 * localStorage and storage events are never replaced. */
function ownerLost(editor) {
  return new Promise(resolve => {
    let done = false, stop = null;
    stop = editor.c.subscribe(state => {
      if (state.owner) return;
      done = true; stop?.(); resolve();
    });
    if (done) stop();
  });
}
globalThis.runComposerReplyBrowser = async function runComposerReplyBrowser(checks) {
  'use strict';
  const BASE = new URL('../static/', location.href);
  const KEY = 'pane_composer_v1', OLD = 'pane_replies_v1:grouped-proof', TURN = 'item:opencode:ses_grouped_reply@message';
  const target = { session: 'opencode:ses_grouped_reply', name: 'Manager-Session-244' };
  const context = {
    schemaVersion: 1, key: TURN, kind: 'message',
    item: 'A message from the assistant:\nThe retry bug is fixed. Pricing is open.',
    history: '[USER]\nWhere are we?', historyBoundaries: [{ id: 'u', end: 19 }],
    historyBytes: 20480, after: '[USER]\nThanks.', afterBytes: 2048,
  };
  const metadataPayload = await (await fetch('/api/app/metadata')).json();
  const files = [
    'app-metadata.js', 'vendor/marked.umd.js', 'vendor/purify.min.js', 'message-markdown.js',
    'refine-defaults.js', 'refine-core.js', 'refine-settings.js', 'context-service.js', 'edit-records.js',
    'structure-pass.js', 'block-planner.js', 'dictation.js', 'composer-core.js', 'composer.js',
    'composer-view.js', 'composer-delivery.js', 'note-editor.js', 'reply.js',
  ];
  const styles = ['note-editor.css', 'reply.css', 'dictation-flow.css'];
  const plan = blocks => JSON.stringify({blocks, omit: [], feedback: null});
  const check = (name, truth, details) => {
    checks.push({ name, passed: !!truth, ...(!truth && details ? {details: details()} : {}) });
    if (!truth) throw new Error(name);
  };
  const roots = [];
  const test = async (name, run) => {
    try { await run(); }
    catch (error) {
      if (checks.at(-1)?.name !== error.message)
        checks.push({ name: name + ' · threw: ' + error.message, passed: false });
    } finally {
      while (roots.length) {
        const root = roots.pop();
        try { await root.dispose(); }
        catch (error) { checks.push({ name: name + ' · cleanup threw: ' + error.message, passed: false }); }
        checks.push({ name: name + ' · no uncaught page or promise error', passed: root.errors().length === 0,
          ...(root.errors().length ? { errors: root.errors() } : {}) });
      }
    }
  };
  function observable() {
    const rows = [], waiters = [];
    return {
      rows,
      push(value) {
        rows.push(value);
        for (const wake of waiters.splice(0)) wake();
      },
      async at(n) {
        while (rows.length <= n) await new Promise(resolve => waiters.push(resolve));
        return rows[n];
      },
    };
  }
  async function wrapper() {
    const node = document.createElement('iframe');
    node.title = 'Independent Reply documents';
    node.style.cssText = 'display:block;width:100%;height:1100px;border:0';
    const loaded = new Promise(resolve => node.addEventListener('load', resolve, { once: true }));
    node.srcdoc = '<!doctype html><meta charset="utf-8"><title>Reply document container</title>';
    document.body.append(node); await loaded;
    const editors = [];
    const api = {
      async editor({ sheet = false, width = sheet ? 428 : 1400 } = {}) {
        const frame = node.contentDocument.createElement('iframe');
        frame.title = 'Current Reply · ' + (sheet ? width + ' px' : 'desktop');
        frame.style.cssText = 'display:block;border:0;width:' + width + 'px;height:748px';
        const loaded = new Promise(resolve => frame.addEventListener('load', resolve, { once: true }));
        frame.srcdoc = '<!doctype html><meta charset="utf-8"><base href="' + BASE.href + '">' +
          '<title>Current shared Reply with inert IO</title>' +
          styles.map(name => '<link rel="stylesheet" href="' + name + '">').join('') +
          files.map(name => '<script src="' + name + '"><\/script>').join('');
        node.contentDocument.body.append(frame); await loaded;
        const w = frame.contentWindow, d = frame.contentDocument;
        const models = observable(), sends = observable(), reads = [];
        const events = observable(), errors = [], notices = [], releaseSends = [];
        let delivery = async () => ({ acknowledged: true, handedOver: true });
        let currentContext = context, contextStatus = 200, opened, disposed = false;
        const reply = (body, status = 200) => new w.Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
        w.addEventListener('storage', event => { if (event.key === KEY) events.push(event.newValue); });
        w.addEventListener('error', event => errors.push(event.message));
        w.addEventListener('unhandledrejection', event => errors.push(String(event.reason)));
        w.fetch = (url, init = {}) => {
          const u = new URL(String(url), BASE);
          if (u.pathname === '/api/item-stars/note-context') {
            reads.push(u);
            return Promise.resolve(reply(currentContext, contextStatus));
          }
          if (u.pathname === '/api/app/metadata') return Promise.resolve(reply(metadataPayload));
          if (u.host === 'openrouter.ai') {
            return new Promise((resolve, reject) => {
              const row = {
                body: JSON.parse(init.body), signal: init.signal,
                answer: (text, usage) => resolve(reply({ choices: [{ finish_reason: 'stop', message: { content: text } }], ...(usage ? { usage } : {}) })),
                refuse: message => resolve(reply({ error: { message } }, 409)),
              };
              init.signal?.addEventListener('abort', () => reject(new w.DOMException('aborted', 'AbortError')), { once: true });
              models.push(row);
            });
          }
          return Promise.reject(new Error('No live IO: ' + u));
        };
        for (const [name, value] of Object.entries({
          refine_provider: 'openrouter', refine_openrouter_api_key: 'inert',
          refine_openrouter_model: 'anthropic/claude-opus-5.5', refine_think_level: 'medium',
        })) w.localStorage.setItem(name, value);
        await w.opcAppMetadata?.ready?.();
        w.opcNoteEditor.configure({ notify: (text, error) => notices.push({ text, error }) });
        w.opcReply.configure({ sheet, host: {
          target: () => target, origin: () => target,
          deliver: value => { sends.push(value); return delivery(value); },
        } });
        const c = w.opcComposer.get(), q = selector => d.querySelector('.opc-reply ' + selector);
        const editor = {
          w, d, frame, c, models, sends, reads, events, errors, notices, q,
          all: selector => [...d.querySelectorAll('.opc-reply ' + selector)],
          box: () => q('textarea'),
          state: () => c.state(),
          saved: () => JSON.parse(w.localStorage.getItem(KEY)).snapshot,
          pill: id => c.state().pills[id],
          shown: () => c.state().pills[c.state().shown['reply:' + opened.star.key]],
          pills: () => (c.state().order['reply:' + opened.star.key] || []).map(id => c.state().pills[id]),
          open(key = TURN, extra = {}) {
            opened = { star: { key, ref: 'r.grouped' }, who: 'assistant', speaker: 'Manager',
              title: 'Manager-Session-244', time: 1790000000,
              text: 'The retry bug is fixed. Pricing is open.', ...extra };
            return w.opcReply.open(opened);
          },
          reopen: () => w.opcReply.open(opened),
          input(text) { const box = editor.box(); box.value = text; box.dispatchEvent(new w.Event('input', { bubbles: true })); },
          key(init) { (d.activeElement || editor.box()).dispatchEvent(new w.KeyboardEvent('keydown', { key: '', altKey: false, bubbles: true, cancelable: true, ...init })); },
          click(selector) {
            const button = typeof selector === 'string' ? q(selector) : selector;
            if (!button) throw new Error('Missing actual control: ' + selector);
            button.click();
          },
          context(value) { currentContext = value; contextStatus = 200; },
          deliver(fn) { delivery = fn; },
          holdSend() {
            let finish;
            delivery = () => new Promise(resolve => { finish = resolve; });
            const release = value => finish?.(value);
            releaseSends.push(release);
            return release;
          },
          close: () => w.opcReply.close(),
          async dispose() {
            if (disposed) return;
            disposed = true;
            editor.close();
            for (const release of releaseSends) release({ acknowledged: false, reason: 'Unfinished fixture cleanup, not delivery.' });
            for (const p of Object.values(c.state().pills)) {
              if (p.phase === 'waiting') c.cancelSend(p.id);
              if (c.state().pills[p.id]?.work[0]?.kind === 'refine') c.cancelRefine(p.id);
            }
            await c.destroy();
            frame.remove();
          },
        };
        editors.push(editor);
        return editor;
      },
      errors: () => editors.flatMap(editor => editor.errors),
      async dispose() { for (const editor of editors.reverse()) await editor.dispose(); node.remove(); },
    };
    roots.push(api);
    return api;
  }
  function resetSnapshot() { localStorage.removeItem(KEY); }
  async function create(options) { resetSnapshot(); return (await wrapper()).editor(options); }
  async function answerPlan(e, base, blocks, structure = '[]') {
    (await e.models.at(base)).answer(structure);
    (await e.models.at(base + 1)).answer(plan(blocks));
    await e.c.settled();
    await new Promise(resolve => setTimeout(resolve, 10));
  }
  const reachable = (e, node) => {
    if (!node) return false;
    const r = node.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
    const hit = e.d.elementFromPoint(x, y);
    return r.width > 0 && r.height > 0 && r.left >= 0 && r.top >= 0 &&
      r.right <= e.w.innerWidth && r.bottom <= e.w.innerHeight &&
      (hit === node || node.contains(hit));
  };
  const layouts = [{ sheet: false }, { sheet: true, width: 428 }, { sheet: true, width: 375 }];
  for (const layout of layouts) {
    const label = layout.sheet ? layout.width + ' px' : 'desktop';
    await test(label + ' · Reply core persistence', async () => {
      localStorage.setItem(OLD, '{"legacy":"exact old words, not an import"}');
      localStorage.setItem(OLD + '~foreign', '{"legacy":"a foreign old version, also untouched"}');
      localStorage.setItem(OLD + ':damaged', '{ incomplete old words, never decoded');
      const oldKeys = [OLD, OLD + '~foreign', OLD + ':damaged'];
      const before = oldKeys.map(key => [key, localStorage.getItem(key)]), owner = await wrapper();
      resetSnapshot();
      const e = await owner.editor(layout);
      e.open(); e.input('Raw current Reply words.');
      const id = e.shown().id;
      e.key({ key: 'r', altKey: true });
      (await e.models.at(0)).answer('Clean current Reply words.');
      await answerPlan(e, 1, [{ id: 'b1', kind: 'words', heading: 'Direct', ranges: [[1, 1]], glue: [] }]);
      e.close();
      const saved = e.saved().pills.find(p => p.id === id);
      check(label + ' · Reply core persistence · current words and the one complete Undo are in the one snapshot',
        saved.text === 'Clean current Reply words.' && saved.undo === 'Raw current Reply words.');
      await e.dispose();
      const next = await owner.editor(layout); next.open();
      check(label + ' · Reply core persistence · old Reply bytes remain untouched and are not imported; current words and Undo survive reload',
        before.every(([key, bytes]) => localStorage.getItem(key) === bytes) && next.shown().id === id &&
        next.box().value === saved.text && next.shown().undo === saved.undo &&
        !Object.values(next.state().pills).some(p => p.text.includes('exact old words')) &&
        next.models.rows.length === 0 && next.sends.rows.length === 0);
      next.click('.opc-note-undo');
      check(label + ' · Reply core persistence · restored Undo is the original whole text and Redo returns the clean text',
        next.box().value === 'Raw current Reply words.' && (next.click('.opc-note-undo'), next.box().value === saved.text));
    });
    await test(label + ' · Reply core stages · one-pass Send', async () => {
      const e = await create(layout); e.open();
      e.input('First exact words.\nSecond exact words.');
      e.click('.opc-note-save');
      check(label + ' · Reply core stages · Send closes the view at once and starts the structure pass', !e.w.opcReply.isOpen() && e.sends.rows.length === 0);
      const structure = await e.models.at(0);
      check(label + ' · Reply core stages · structure runs first, then the block planner gets the numbered draft',
        JSON.stringify(structure.body).includes('STRUCTURE MODE'));
      structure.answer('[]');
      const planner = await e.models.at(1);
      check(label + ' · Reply core stages · the planner request carries the exact draft, turn and history',
        JSON.stringify(planner.body).includes('numbered-draft') && JSON.stringify(planner.body).includes('1 | First exact words.') &&
        JSON.stringify(planner.body).includes('2 | Second exact words.') && JSON.stringify(planner.body).includes('The retry bug is fixed. Pricing is open.') &&
        JSON.stringify(planner.body).includes('Where are we?'));
      planner.answer(plan([
        { id: 'b1', kind: 'related', heading: 'First', summary: 'First summary.', ranges: [[1, 1]], glue: [] },
        { id: 'b2', kind: 'related', heading: 'Second', summary: 'Second summary.', ranges: [[2, 2]], glue: [] },
      ]));
      const sent = await e.sends.at(0);
      await e.c.settled(); await new Promise(resolve => setTimeout(resolve, 10));
      check(label + ' · Reply core stages · one Send carries both quote summaries and Dan’s exact words in order',
        e.sends.rows.length === 1 && sent.text.includes('> ### First\n> First summary.') && sent.text.includes('> ### Second\n> Second summary.') &&
        sent.text.includes('**User says:**\n\nFirst exact words.') && sent.text.includes('**User says:**\n\nSecond exact words.') &&
        sent.replySegments.filter(s => s.kind === 'quote').length === 2 && sent.replySegments.filter(s => s.kind === 'dan').length === 2 &&
        e.models.rows.length === 2 && Object.keys(e.state().pills).every(id => e.state().pills[id].box === 'main'));
    });
    await test(label + ' · Reply core stages · planned pills, preview and clean Send', async () => {
      const e = await create(layout); e.open();
      e.input('First topic sentence.\nSecond topic sentence.');
      e.c.planTrigger(e.shown().id);
      await answerPlan(e, 0, [
        { id: 'b1', kind: 'related', heading: 'First', summary: 'First summary.', ranges: [[1, 1]], glue: [] },
        { id: 'b2', kind: 'words', heading: 'Second', ranges: [[2, 2]], glue: [] },
      ]);
      const pills = e.all('.opc-plan-pill');
      check(label + ' · Reply core stages · two planned pills are selected by default and Send counts both',
        pills.length === 2 && pills[0].dataset.selected === 'true' && pills[1].dataset.selected === 'true' &&
        e.q('.opc-note-save').textContent === 'Send · 2' && e.q('.opc-plan-preview-title').textContent === 'First' &&
        e.q('.opc-plan-dan-words').textContent === 'First topic sentence.' && reachable(e, e.q('.opc-note-save')));
      pills[1].dispatchEvent(new e.w.MouseEvent('contextmenu', { bubbles: true, cancelable: true }));
      check(label + ' · Reply core stages · excluding a pill updates the Send count', pills[1].dataset.selected === 'false' && e.q('.opc-note-save').textContent === 'Send · 1');
      const callsBefore = e.models.rows.length;
      e.click('.opc-note-save');
      const sent = await e.sends.at(0);
      await e.c.settled(); await new Promise(resolve => setTimeout(resolve, 10));
      check(label + ' · Reply core stages · clean Send goes at once with zero extra model calls and only the included pill',
        e.models.rows.length === callsBefore && e.sends.rows.length === 1 &&
        sent.text.includes('> ### First\n> First summary.') && sent.text.includes('First topic sentence.') && !sent.text.includes('Second topic sentence.'));
    });
    await test(label + ' · Reply core context and source', async () => {
      const e = await create(layout);
      const history = '[USER]\nHISTORY FIRST\n\n---\n\n[ASSISTANT]\nHISTORY LAST';
      const item = 'A message from the assistant:\nWHOLE TURN ASSISTANT';
      const after = '[USER]\nCHAT AFTER LAST';
      const key = TURN + '-ctx';
      e.context({ ...context, key, item, history, historyBoundaries: [{ id: 'u', end: 26 }], after });
      e.open(key);
      e.input('Refine my words.');
      e.key({ key: 'r', altKey: true });
      const refine = await e.models.at(0);
      const req = e.w.opcReply.request(), query = e.reads.at(-1);
      check(label + ' · Reply core context and source · Refine reads the turn query and sends the exact history, turn and after pieces',
        query.searchParams.get('key') === key && query.searchParams.get('ref') === 'r.grouped' && query.searchParams.get('subject') === 'whole' &&
        req.history === history && req.draftBefore === '' && req.draftAfter === '' && req.transcription === 'Refine my words.' &&
        JSON.stringify(refine.body).includes('Refine my words.') && JSON.stringify(refine.body).includes('WHOLE TURN ASSISTANT') && JSON.stringify(refine.body).includes('CHAT AFTER LAST'));
      refine.answer('CLEANED');
      await answerPlan(e, 1, [{ id: 'b1', kind: 'words', heading: 'Direct', ranges: [[1, 1]], glue: [] }]);
      check(label + ' · Reply core context and source · the Refine result lands in the speaking box', e.box().value === 'CLEANED');
      e.close();
      const callKey = TURN + '-call';
      e.context({ ...context, key: callKey, kind: 'call',
        item: 'A tool call: Bash · error\nSummary: command: pytest -q\n\nInput:\n{"command":"pytest -q"}\n\nOutput:\n2 failed, 10 passed' });
      e.open(callKey, { who: 'call', tool: 'Bash', text: '', excerpt: 'command: pytest -q' });
      check(label + ' · Reply core context and source · a tool call is titled by its tool and asks its own placeholder',
        e.q('.opc-note-title').textContent.startsWith('↩ Replying to the Bash tool call') && /about this tool call/.test(e.box().placeholder));
      e.input('Is this flaky?');
      e.click('.opc-note-save');
      const callStructure = await e.models.at(3);
      callStructure.answer('[]');
      const callPlan = await e.models.at(4);
      check(label + ' · Reply core context and source · the call plan uses its exact call input and output pieces',
        JSON.stringify(callPlan.body).includes('pytest -q') && JSON.stringify(callPlan.body).includes('2 failed, 10 passed') &&
        JSON.stringify(callPlan.body).includes('Is this flaky?'));
      callPlan.answer(plan([{ id: 'b1', kind: 'related', heading: 'Flaky', summary: 'Two tests failed.', ranges: [[1, 1]], glue: [] }]));
      await e.sends.at(0); await e.c.settled();
      check(label + ' · Reply core context and source · the tool-call Send names the exact turn id', e.sends.rows[0].text.includes('Turn id: `' + callKey + '`') && e.sends.rows[0].text.includes('> ### Flaky\n> Two tests failed.') && e.sends.rows[0].text.includes('Is this flaky?'));
    });
    await test(label + ' · Reply core controls and layout', async () => {
      const e = await create(layout), long = '## Heading\n\nThe **whole** message.\n\nWords to scroll through. '.repeat(20) + '\n\nThe very end.';
      e.open(TURN + '-message', { text: long });
      const box = e.box(), visible = [...e.all('.opc-note-actions .opc-note-button')].filter(b => b.offsetParent && !b.hidden);
      check(label + ' · Reply core controls and layout · it opens focused with only Record and refine and Send, no deleted Reply controls',
        e.d.activeElement === box && e.q('.opc-note-title').textContent.startsWith('↩ Replying to Manager’s reply') &&
        visible.length === 2 && visible[0].textContent === '🎙 Record and refine' && visible[1] === e.q('.opc-note-save') && e.q('.opc-note-save').textContent === 'Send' &&
        ['.opc-note-refine', '.opc-note-after', '.opc-note-ras', '.opc-reply-full', '.opc-note-picker', '.opc-reply-tick', '.opc-reply-rab-row', '.opc-reply-pill', '.opc-reply-card'].every(s => !e.q(s)) &&
        !!e.q('.opc-plan-pills') && !!e.q('.opc-plan-preview') && reachable(e, e.q('.opc-note-save')));
      check(label + ' · Reply core controls and layout · the whole message renders beside/above the box from the row without a context read',
        e.reads.length === 0 && e.q('.opc-msg-text').dataset.rendering === 'markdown' &&
        e.q('.opc-msg-text').querySelector('h2')?.textContent === 'Heading' && e.q('.opc-msg-text').textContent.includes('The very end.'));
      e.input('Words in the box.');
      check(label + ' · Reply core controls and layout · typing keeps the exact words and never redraws the message',
        box.value === 'Words in the box.' && e.q('.opc-msg-text').textContent.includes('The very end.'));
      if (layout.sheet) {
        check(label + ' · Reply core controls and layout · the phone keeps the message grow control and help button reachable',
          e.q('.opc-msg-grow').textContent === '⤢' && reachable(e, e.q('.opc-reply-close')) && reachable(e, e.q('.opc-reply-help')) && box.value === 'Words in the box.');
        e.click('.opc-reply-help');
        const list = [...e.q('.opc-reply-help-sheet').querySelectorAll('dt')].map(n => n.textContent);
        check(label + ' · Reply core controls and layout · phone help explains the one-pass controls without taking focus or box space',
          list[0] === '🎙 Record and refine' && list.includes('Topic pills') && list.includes('Send') &&
          e.d.activeElement === box && e.q('.opc-reply-help-sheet'));
        e.input('Words while reading help.');
        check(label + ' · Reply core controls and layout · input closes only help and keeps the exact words', !e.q('.opc-reply-help-sheet') && box.value === 'Words while reading help.' && e.w.opcReply.isOpen());
      } else {
        const panel = e.q('.opc-note-panel').getBoundingClientRect(), message = e.q('.opc-msg').getBoundingClientRect(), text = box.getBoundingClientRect();
        check(label + ' · Reply core controls and layout · the desktop panel keeps the message beside the box and no phone help button',
          panel.width >= Math.min(1500, e.w.innerWidth - 40) && message.right <= text.left && message.width > text.width && !e.q('.opc-msg-grow') && !e.q('.opc-reply-help'));
      }
    });
  }
  const ownershipDetails = (...editors) => editors.map(e => ({
    owner: e.state().owner, shown: { ...e.state().shown },
    current: e.pills().map(p => ({ id: p.id, text: p.text })),
    saved: e.saved().pills.map(p => ({ id: p.id, text: p.text })),
    textarea: { value: e.box()?.value, readOnly: e.box()?.readOnly },
    takeBack: !!e.q('.opc-composer-take-back'),
  }));
  await test('Reply core ownership · native documents', async () => {
    const owner = await wrapper(); resetSnapshot();
    const a = await owner.editor({ sheet: true }); a.open(); a.input('First owner words.');
    const id = a.shown().id, eventsA = a.events.rows.length;
    const b = await owner.editor({ sheet: true }); b.open();
    await a.events.at(eventsA);
    b.input('Newer owner words.'); a.input('Stale attempted overwrite.');
    check('Reply core ownership · the other real document owns the words and stale input cannot overwrite it',
      !a.state().owner && a.box().readOnly && !a.q('.opc-composer-take-back').hidden &&
      b.state().owner && b.pill(id).text === 'Newer owner words.' &&
      b.saved().pills.find(p => p.id === id).text === 'Newer owner words.', () => ownershipDetails(a, b));
    const eventsB = b.events.rows.length;
    a.click('.opc-composer-take-back'); await b.events.at(eventsB); await ownerLost(b);
    check('Reply core ownership · explicit take-back reads the latest words without merging or importing',
      a.state().owner && !b.state().owner && a.box().value === 'Newer owner words.' && a.shown().id === id, () => ownershipDetails(a, b));
    a.input('Newest words after take-back.'); b.input('Former owner late attempted write.');
    const before = localStorage.getItem(KEY);
    b.close();
    check('Reply core ownership · former owner late input and Close cannot rewrite the owner words',
      a.pill(id).text === 'Newest words after take-back.' &&
      localStorage.getItem(KEY) === before && !localStorage.getItem(KEY).includes('Former owner late attempted write.'));
    a.click('.opc-reply-delete');
    b.open(); b.click('.opc-reply-delete'); b.close();
    check('Reply core ownership · non-owner closing or clearing never rewrites owner words or resurrects a deleted pill',
      !a.state().order['reply:' + TURN].includes(id) && a.state().bin === id &&
      a.pill(id).text === 'Newest words after take-back.');
    const at = a.events.rows.length;
    b.open(); b.click('.opc-composer-take-back'); await a.events.at(at); await ownerLost(a);
    b.input('Latest words in the other direction.'); a.input('Late write in the first document.');
    check('Reply core ownership · both native storage-event directions reject the former owner late write after take-back',
      !a.state().owner && b.state().owner && b.box().value === 'Latest words in the other direction.' &&
      !b.saved().pills.some(p => p.text === 'Late write in the first document.'), () => ownershipDetails(a, b));
  });
  await test('Reply core ownership · stale Send', async () => {
    const owner = await wrapper(); resetSnapshot();
    const a = await owner.editor(); a.open(); a.input('Send these words only once.');
    a.c.planTrigger(a.shown().id);
    await answerPlan(a, 0, [{ id: 'b1', kind: 'words', heading: 'Once', ranges: [[1, 1]], glue: [] }]);
    const at = a.events.rows.length;
    const b = await owner.editor(); b.open(); await a.events.at(at);
    a.click('.opc-note-save'); await a.c.settled(); await new Promise(resolve => setTimeout(resolve, 10));
    check('Reply core ownership · the former owner cannot Send the pill after the newer document took ownership',
      a.sends.rows.length === 0 && !a.state().owner && b.state().owner);
    b.click('.opc-note-save');
    const sent = await b.sends.at(0); await b.c.settled(); await new Promise(resolve => setTimeout(resolve, 10));
    check('Reply core ownership · the owner sends the clean planned pill once and removes it from the one snapshot',
      a.sends.rows.length === 0 && b.sends.rows.length === 1 && sent.text.includes('Send these words only once.') &&
      !Object.values(b.state().pills).some(p => p.box === 'reply:' + TURN) &&
      JSON.parse(localStorage.getItem(KEY)).snapshot.pills.every(p => p.box !== 'reply:' + TURN));
  });
  await test('Reply core Send · reload during unacknowledged Send', async () => {
    const owner = await wrapper(); resetSnapshot();
    const e = await owner.editor(); e.open(); e.input('Retain these exact Send words.');
    const oldAck = e.holdSend();
    e.click('.opc-note-save');
    (await e.models.at(0)).answer('[]');
    (await e.models.at(1)).answer(plan([{ id: 'b1', kind: 'words', heading: 'Retained', ranges: [[1, 1]], glue: [] }]));
    const initial = await e.sends.at(0);
    const pill = Object.values(e.state().pills).find(p => p.box === 'reply:' + TURN && p.phase === 'sending');
    const exact = { id: pill.id, text: pill.text, sendId: pill.sendId, to: JSON.stringify(pill.to) };
    const next = await owner.editor(); next.open();
    check('Reply core Send · reload during an unacknowledged Send keeps exact words id and destination and starts no second POST',
      next.pill(exact.id).phase === 'failed' && next.pill(exact.id).text === exact.text &&
      next.pill(exact.id).sendId === exact.sendId && JSON.stringify(next.pill(exact.id).to) === exact.to &&
      next.sends.rows.length === 0 && next.models.rows.length === 0);
    oldAck({ acknowledged: true, handedOver: true }); await e.c.settled();
    check('Reply core Send · an old document late ACK cannot clear the new owner submission',
      next.pill(exact.id).text === exact.text && next.pill(exact.id).sendId === exact.sendId);
    const acknowledge = next.holdSend();
    next.click('.opc-note-save');
    const retried = await next.sends.at(0);
    acknowledge({ acknowledged: true, handedOver: true }); await next.c.settled();
    check('Reply core Send · explicit retained-id retry reuses the exact id, words and destination and removes only that submission',
      retried.sendId === initial.sendId && retried.text === exact.text && JSON.stringify(retried.to) === JSON.stringify(initial.to) &&
      !next.pill(exact.id) && next.sends.rows.length === 1 && next.models.rows.length === 0);
  });
  return { groupsPrepared: ['R1', 'R2', 'R3', 'R4', 'R5', 'R6', 'R7'], legacyRetired: true };
};
