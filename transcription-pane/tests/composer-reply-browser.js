/* Current-owner replacements for Reply groups R1–R6 and retained R7 parity,
 * approved in [ap:C6BUZW]. The frozen-edit ordering case is [ap:T6G78E].
 * Legacy Reply store registrations in reply.html (328 checks) were retired
 * under [ap:BSLQH1] and Conversation view's acceptance (~16:10Z 2026-12-05).
 *
 * A blank intermediate document holds the real editor documents. It has no
 * composer: each editor is a separate native document/owner, like a standalone
 * page, rather than a surface borrowing the parent page's composer. Native
 * localStorage and storage events are never replaced.
 */
// [ap:HMTXHN], amended by [ap:IV0RH4]: a native event can wake its recorder
// before the shell's later listener runs. Observe the public owner transition,
// without a timer; the page's existing collection horizon bounds a missing one.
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
  const KEY = 'pane_composer_v1', OLD = 'pane_replies_v1:grouped-proof';
  const MARK = '<<<NOTE-BLOCK>>>', DRAFT = '<<<REPLY-DRAFT>>>', OMIT = '<<<REPLY-INSTRUCTIONS>>>';
  const BREAK = '\n\n---\n\n', TURN = 'item:opencode:ses_grouped_reply@message';
  const target = { session: 'opencode:ses_grouped_reply', name: 'Manager-Session-244' };
  const context = {
    schemaVersion: 1, key: TURN, kind: 'message',
    item: 'A message from the assistant:\nThe retry bug is fixed. Pricing is open.',
    history: '[USER]\nWhere are we?', historyBoundaries: [{ id: 'u', end: 19 }],
    historyBytes: 20480, after: '[USER]\nThanks.', afterBytes: 2048, unavailable: null,
  };
  const files = [
    'vendor/marked.umd.js', 'vendor/purify.min.js', 'message-markdown.js',
    'refine-defaults.js', 'refine-core.js', 'refine-settings.js', 'context-service.js',
    'drafts.js', 'edit-records.js', 'note-editor.js', 'structure-pass.js', 'dictation.js',
    'composer-core.js', 'composer.js', 'composer-view.js', 'composer-delivery.js', 'reply.js',
  ];
  const styles = ['drafts.css', 'note-editor.css', 'reply.css', 'dictation-flow.css'];
  const related = (heading, source) => MARK + '\n### ' + heading + '\n' + DRAFT + '\n' + JSON.stringify([source]);
  const direction = source => MARK + '\n' + OMIT + '\n' + JSON.stringify([source]);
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
  // No composer or word store lives in this wrapper. Its children are actual
  // documents with independent module globals and native storage-event delivery.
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
        const models = observable(), writers = observable(), sends = observable(), reads = [];
        const events = observable(), errors = [], notices = [], releaseSends = [];
        let delivery = async () => ({ acknowledged: true, handedOver: true });
        let currentContext = context, contextStatus = 200, opened, disposed = false;
        const reply = body => new w.Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } });
        w.addEventListener('storage', event => { if (event.key === KEY) events.push(event.newValue); });
        w.addEventListener('error', event => errors.push(event.message));
        w.addEventListener('unhandledrejection', event => errors.push(String(event.reason)));
        w.fetch = (url, init = {}) => {
          const u = new URL(String(url), BASE);
          if (u.pathname === '/api/item-stars/note-context') {
            reads.push(u);
            return Promise.resolve(new w.Response(JSON.stringify(currentContext), {
              status: contextStatus, headers: {'Content-Type': 'application/json'},
            }));
          }
          if (u.pathname === '/api/note-writer' || u.host === 'openrouter.ai') {
            return new Promise((resolve, reject) => {
              const row = {
                body: JSON.parse(init.body), signal: init.signal,
                answer: (text, usage) => resolve(reply(u.pathname === '/api/note-writer'
                  ? { schemaVersion: 1, text }
                  : { choices: [{ finish_reason: 'stop', message: { content: text } }], ...(usage ? { usage } : {}) })),
                refuse: message => resolve(new w.Response(JSON.stringify(u.pathname === '/api/note-writer'
                  ? { schemaVersion: 1, error: message }
                  : { error: { message } }), { status: 409 })),
              };
              init.signal?.addEventListener('abort', () => reject(new w.DOMException('aborted', 'AbortError')), { once: true });
              (u.pathname === '/api/note-writer' ? writers : models).push(row);
            });
          }
          return Promise.reject(new Error('No live IO: ' + u));
        };
        for (const [name, value] of Object.entries({
          refine_provider: 'openrouter', refine_openrouter_api_key: 'inert',
          refine_openrouter_model: 'anthropic/claude-opus-5.5', refine_think_level: 'medium',
          refine_note_writer_thinking: 'medium',
        })) w.localStorage.setItem(name, value);
        w.opcNoteEditor.configure({ notify: (text, error) => notices.push({ text, error }) });
        w.opcReply.configure({ sheet, host: {
          target: () => target, origin: () => target,
          deliver: value => { sends.push(value); return delivery(value); },
        } });
        const c = w.opcComposer.get(), q = selector => d.querySelector('.opc-reply ' + selector);
        const editor = {
          w, d, frame, c, models, writers, sends, reads, events, errors, notices, q,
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
          click(selector) {
            const button = typeof selector === 'string' ? q(selector) : selector;
            if (!button) throw new Error('Missing actual control: ' + selector);
            button.click();
          },
          pick(id) { editor.click(q('[data-id="' + id + '"]')); },
          context(value) { currentContext = value; contextStatus = 200; },
          contextFailure(status, value) { contextStatus = status; currentContext = value; },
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
            // A held Send is released by its own scenario before disposal.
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
  async function write(e, source, output, mode = 'short') {
    e.input(source);
    const n = e.writers.rows.length;
    e.click(mode === 'full' ? '.opc-reply-full' : '.opc-note-save');
    (await e.writers.at(n)).answer(output);
    await e.c.settled();
  }
  function choose(e, chosen) {
    const inputs = e.all('.opc-note-block input');
    for (let i = 0; i < inputs.length; i++) if (inputs[i].checked !== chosen.includes(i)) inputs[i].click();
    e.click('.opc-note-picker-ok');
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
      const id = e.shown().id, n = e.models.rows.length;
      e.click('.opc-note-refine'); (await e.models.at(n)).answer('Clean current Reply words.');
      await e.c.settled(); e.close();
      const saved = e.saved().pills.find(p => p.id === id);
      check(label + ' · Reply core persistence · current words and the one complete Undo are in the one snapshot',
        saved.text === 'Clean current Reply words.' && saved.undo === 'Raw current Reply words.');
      await e.dispose();
      const next = await owner.editor(layout); next.open();
      check(label + ' · Reply core persistence · old Reply bytes remain untouched and are not imported; current words and Undo survive reload',
        before.every(([key, bytes]) => localStorage.getItem(key) === bytes) && next.shown().id === id &&
        next.box().value === saved.text && next.shown().undo === saved.undo &&
        !Object.values(next.state().pills).some(p => p.text.includes('exact old words')) &&
        next.models.rows.length === 0 && next.writers.rows.length === 0 && next.sends.rows.length === 0);
      next.click('.opc-note-undo');
      check(label + ' · Reply core persistence · restored Undo is the original whole text and Redo returns the clean text',
        next.box().value === 'Raw current Reply words.' && (next.click('.opc-note-undo'), next.box().value === saved.text));
    });
    await test(label + ' · Reply core persistence · block metadata', async () => {
      const owner = await wrapper(); resetSnapshot();
      const e = await owner.editor(layout); e.open();
      await write(e, 'First exact words. Second exact words.',
        related('First topic', 'First exact words.') + '\n' + related('Second topic', 'Second exact words.'));
      choose(e, [0]);
      const blocks = e.pills().filter(p => p.role === 'block'), shown = e.shown().id;
      const metadata = JSON.stringify(blocks.map(p => [p.id, p.text, p.meta]));
      await e.dispose();
      const next = await owner.editor(layout); next.open();
      check(label + ' · Reply core persistence · current source metadata selected pill and unread choices survive a fresh document',
        next.shown().id === shown && metadata === JSON.stringify(next.pills().filter(p => p.role === 'block').map(p => [p.id, p.text, p.meta])) &&
        next.pill(blocks[1].id).meta.unread === true && next.pill(blocks[1].id).meta.ticked === false &&
        next.pills().some(p => p.role === 'instruction' && p.text === 'First exact words. Second exact words.') &&
        next.sends.rows.length === 0 && next.writers.rows.length === 0 && next.models.rows.length === 0);
    });

    for (const mode of ['short', 'full']) {
      await test(label + ' · Reply core stages · direct ' + mode, async () => {
        const e = await create(layout); e.open(); e.input('Captured source words.');
        const source = e.shown().id, n = e.writers.rows.length, reads = e.reads.length;
        e.click(mode === 'full' ? '.opc-reply-full' : '.opc-note-save');
        const call = await e.writers.at(n);
        e.input('Words typed while the writer runs.');
        const later = e.shown().id;
        check(label + ' · Reply core stages · captured instruction reaches the one requested writer; meanwhile words stay on their own pill · ' + mode,
          source !== later && e.pill(source).text === 'Captured source words.' &&
          e.pill(later).text === 'Words typed while the writer runs.' &&
          call.body.user.includes('<existing-note>\nCaptured source words.\n</existing-note>') &&
          !call.body.user.includes('Words typed while the writer runs.') && e.writers.rows.length === n + 1 &&
           e.models.rows.length === 0 && e.sends.rows.length === 0);
        check(label + ' · Reply core context and source · direct ' + mode + ' keeps its literal prompt mode and independent context read',
          e.reads.length === reads + 1 &&
          (mode === 'short' ? call.body.system.endsWith(REPLY_WRITER_SYSTEM_ADDITION + NOTE_WRITER_SHORT_ADDITION) &&
            call.body.user.endsWith('\n\n' + NOTE_WRITER_SHORT_REMINDER)
            : !call.body.system.includes('SHORT SUMMARIES') && !call.body.user.includes('SHORT SUMMARIES')));
        e.close(); e.reopen(); e.click('.dr-add'); e.input('Later words after reopening.');
        check(label + ' · Reply core stages · Close and reopen keep the source frozen and later words writable · ' + mode,
          !call.signal.aborted && e.pill(source).phase === 'waiting' && e.shown().id !== source &&
          e.box().readOnly === false && e.shown().text === 'Later words after reopening.' &&
          e.pill(later).text === 'Words typed while the writer runs.');
        call.answer(related('Captured topic', 'Captured source words.'));
        await e.c.settled();
        check(label + ' · Reply core stages · ' + mode + ' the late writer answer never overwrites either later pill',
          e.pill(later).text === 'Words typed while the writer runs.' &&
          e.pills().some(p => p.text === 'Later words after reopening.') &&
           e.pills().some(p => p.role === 'block' && p.text === 'Captured source words.') && e.sends.rows.length === 0);
      });
    }
    for (const passage of ['whole', 'break']) for (const mode of ['short', 'full']) for (const shape of ['breaks', 'selection', 'no break', 'fenced break']) {
      const suffix = passage + ' ' + mode + (shape === 'breaks' ? '' : ' · ' + shape);
      await test(label + ' · Reply core stages · RA&B ' + suffix, async () => {
        const original = shape === 'no break' ? 'Before SELECTED after'
          : shape === 'fenced break' ? 'PREFIX\n\n---\n\nFINAL\n```\n---\n```'
            : 'PREFIX\n\n---\n\nBefore SELECTED after\n\n---\n\nFINAL DICTATION';
        const start = shape === 'selection' ? original.indexOf('SELECTED') : 0;
        const end = shape === 'selection' ? start + 8 : 0;
        const from = shape === 'selection' ? start : passage === 'break' && shape === 'breaks' ? original.indexOf('FINAL DICTATION')
          : passage === 'break' && shape === 'fenced break' ? original.indexOf('FINAL') : 0;
        const to = shape === 'selection' ? end : original.length;
        const e = await create(layout); e.open(); e.input(original);
        e.box().focus(); e.box().setSelectionRange(start, end);
        e.click('.opc-note-ras');
        const m = e.models.rows.length, n = e.writers.rows.length;
        e.click('.opc-reply-rab-' + passage + '-' + mode);
        const refine = await e.models.at(m);
        const text = original.slice(from, to), request = e.w.opcReply.request();
        check(label + ' · Reply core stages · RA&B ' + suffix + ' uses its exact actual passage and surroundings before one writer',
          request.transcription === text && request.draftBefore === original.slice(0, from) && request.draftAfter === original.slice(to) &&
          JSON.stringify(refine.body).includes(text.replaceAll('\n', '\\n')) &&
          e.writers.rows.length === n && e.sends.rows.length === 0);
        refine.answer('CLEANED');
        const writer = await e.writers.at(n);
        const source = original.slice(0, from) + 'CLEANED' + original.slice(to);
        check(label + ' · Reply core stages · Short, Full and every RA&B choice use their actual stage with no redundant completed cleanup · ' + suffix,
          e.models.rows.length === m + 1 && e.writers.rows.length === n + 1 &&
          JSON.stringify({ system: writer.body.system, user: writer.body.user }) ===
          JSON.stringify(e.w.opcReply.blocksRequest(TURN, context, source, mode)));
        writer.answer(related('Current topic', source) + '\n' + MARK + '\n### Another topic');
        await e.c.settled();
        const pickerReachable = reachable(e, e.q('.opc-note-picker-cancel')) && reachable(e, e.q('.opc-note-block input'));
        choose(e, [0]);
        check(label + ' · Reply core stages · the current controls and picker are visible and reachable at each stage · ' + suffix,
          pickerReachable && reachable(e, e.q('.opc-note-save')) && reachable(e, e.q('.opc-note-refine')) &&
          e.pills().some(p => p.role === 'block' && p.text === source) && e.sends.rows.length === 0);
      });
    }
    for (const passage of ['whole', 'break']) for (const mode of ['short', 'full']) {
      await test(label + ' · Reply core stages · through ' + passage + ' ' + mode, async () => {
        const e = await create(layout); e.open(); e.input('Exact words for the Manager.');
        const id = e.shown().id;
        e.click('.opc-note-ras'); e.click('.opc-reply-rab-' + passage + '-' + mode + '-send');
        const refine = await e.models.at(0);
        check(label + ' · Reply core stages · through closes at admission without starting the writer or Send early · ' + passage + ' ' + mode,
          !e.w.opcReply.isOpen() && e.pill(id).phase === 'waiting' && e.writers.rows.length === 0 && e.sends.rows.length === 0);
        refine.answer('Exact words for the Manager.');
        const writer = await e.writers.at(0);
        check(label + ' · Reply core stages · the requested writer follows the last Refine exactly once · ' + passage + ' ' + mode,
          e.models.rows.length === 1 && e.writers.rows.length === 1 && e.sends.rows.length === 0 &&
          JSON.stringify({ system: writer.body.system, user: writer.body.user }) ===
          JSON.stringify(e.w.opcReply.blocksRequest(TURN, context, 'Exact words for the Manager.', mode)));
        writer.answer(related('Requested topic', 'Exact words for the Manager.'));
        await e.c.settled();
        check(label + ' · Reply core stages · through joins the source-backed section once only after the writer completes · ' + passage + ' ' + mode,
          e.sends.rows.length === 1 && e.sends.rows[0].text.endsWith('Exact words for the Manager.') &&
          !e.pill(id) && !e.w.opcReply.waiting(TURN) && !e.w.opcReply.isOpen());
      });
    }
    for (const stop of ['meanwhile words', 'blank block']) {
      await test(label + ' · Reply core stages · through stops for ' + stop, async () => {
        const e = await create(layout); e.open(); e.input('Accounted source words.');
        e.click('.opc-note-ras'); e.click('.opc-reply-rab-whole-short-send');
        (await e.models.at(0)).answer('Accounted source words.');
        const writer = await e.writers.at(0);
        if (stop === 'meanwhile words') { e.reopen(); e.input('Later words not in the captured request.'); e.close(); }
        writer.answer(related('Answered topic', 'Accounted source words.') + (stop === 'blank block' ? '\n' + MARK + '\n### Unanswered topic' : ''));
        await e.c.settled();
        check(label + ' · Reply core stages · a gap or meanwhile words stops automatic Send and stays recoverable · ' + stop,
          e.sends.rows.length === 0 && e.pills().some(p => p.role === 'block' && p.text === 'Accounted source words.') &&
          (stop === 'blank block' ? e.pills().some(p => p.role === 'block' && !p.text && p.meta.summary === '### Unanswered topic')
            : e.pills().some(p => p.text === 'Later words not in the captured request.')));
        check(label + ' · Reply core stages · a closed stopped chain reports its actual reason on the existing host status without a toast · ' + stop,
          e.notices.some(row => row.text.includes('RA&B → Send stopped')) && !e.d.querySelector('.opc-note-toast'));
      });
    }
    await test(label + ' · Reply core stages · Cancel', async () => {
      const e = await create(layout); e.open(); e.input('Keep captured source.');
      e.click('.opc-note-save'); const writer = await e.writers.at(0), source = e.pills().find(p => p.role === 'instruction').id;
      e.input('Keep meanwhile words.'); const later = e.shown().id;
      e.click('.opc-structure-cancel');
      writer.answer(related('Late answer', 'Keep captured source.'));
      await e.c.settled();
      check(label + ' · Reply core stages · Cancel stops that writer and continuation; an identical late answer clears no words and sends nothing',
        writer.signal.aborted && e.pill(source).text === 'Keep captured source.' &&
        e.pill(later).text === 'Keep meanwhile words.' && !e.pills().some(p => p.role === 'block') &&
        e.sends.rows.length === 0);
    });
    await test(label + ' · Reply core work · edited result', async () => {
      const e = await create(layout); e.open(); e.input('Original words.');
      const id = e.shown().id; e.click('.opc-note-refine'); const call = await e.models.at(0);
      e.input('Original words with a later edit.'); e.click('.dr-add'); e.input('Separate later words.');
      const later = e.shown().id; call.answer('Stale cleaned answer.'); await e.c.settled();
      check(label + ' · Reply core work · edited result drops with original and later words kept, no parked copy and no Send',
        e.pill(id).text === 'Original words with a later edit.' && e.pill(later).text === 'Separate later words.' &&
        !JSON.stringify(e.saved()).includes('Stale cleaned answer.') && e.sends.rows.length === 0);
    });
    await test(label + ' · Reply core work · passage', async () => {
      const e = await create(layout); e.open(); e.input('Before SELECTED after\n\n---\n\nTail words.');
      const original = e.box().value, from = original.indexOf('SELECTED');
      e.box().focus(); e.box().setSelectionRange(from, from + 8);
      e.click('.opc-note-refine'); const selection = await e.models.at(0);
      selection.answer('CHOSEN'); await e.c.settled();
      const first = original.replace('SELECTED', 'CHOSEN');
      e.box().setSelectionRange(0, 0); e.click('.opc-note-after'); const tail = await e.models.at(1);
      check(label + ' · Reply core work · selection and After-break requests retain exact prefix and suffix context',
        e.w.opcReply.request().draftBefore === 'Before CHOSEN after\n\n---\n\n' &&
        e.w.opcReply.request().transcription === 'Tail words.');
      tail.answer('Clean tail.'); await e.c.settled();
      check(label + ' · Reply core work · applied selection and After-break passage preserve surrounding text and one reloadable Undo',
        e.box().value === first.replace('Tail words.', 'Clean tail.') && e.shown().undo === first &&
        e.saved().pills.find(p => p.id === e.shown().id).undo === first && e.sends.rows.length === 0);
    });
    await test(label + ' · Reply core Send · partial', async () => {
      const e = await create(layout); e.open();
      await write(e, 'First words. Second words.',
        related('First', 'First words.') + '\n' + related('Second', 'Second words.') + '\n' + MARK + '\n### Unanswered');
      choose(e, [0]);
      const source = e.pills().find(p => p.role === 'instruction'), made = e.pills().filter(p => p.role === 'block');
      const acknowledge = e.holdSend();
      e.click('.opc-note-save'); const sent = await e.sends.at(0);
      e.reopen(); e.pick(source.id); e.input('Later instruction must stay.');
      e.click('.dr-add'); e.input('Later meanwhile words must stay.');
      acknowledge({ acknowledged: true, handedOver: true }); await e.c.settled();
      check(label + ' · Reply core Send · chosen read sections join once while unchosen and blank blocks stay recoverable',
        e.sends.rows.length === 1 && sent.text.endsWith('First words.') && !sent.text.includes('Second words.') &&
        e.pill(made[1].id).text === 'Second words.' && e.pill(made[2].id).text === '' &&
        e.pill(made[2].id).meta.summary === '### Unanswered');
      check(label + ' · Reply core Send · an earlier ACK never clears later instruction or meanwhile words',
        e.pill(source.id).text === 'Later instruction must stay.' &&
        e.pills().some(p => p.text === 'Later meanwhile words must stay.') &&
        !e.pill(made[0].id) && e.box().value === 'Later meanwhile words must stay.');
    });
    await test(label + ' · Reply core Delete and reload', async () => {
      const owner = await wrapper(); resetSnapshot();
      const e = await owner.editor(layout); e.open(); e.input('Delete exactly this pill.');
      const id = e.shown().id;
      await write(e, 'Delete exactly this pill.', related('Kept block', 'Delete exactly this pill.'));
      const block = e.pills().find(p => p.role === 'block');
      e.pick(id);
      let prompts = 0;
      e.w.confirm = () => { prompts++; return false; };
      e.click(e.q('[data-id="' + id + '"]').parentNode.querySelector('.dr-delete'));
      check(label + ' · Reply core Delete and reload · No refuses the one pill confirmation and keeps exact words',
        prompts === 1 && e.pill(id).text === 'Delete exactly this pill.');
      e.w.confirm = () => { prompts++; return true; };
      e.click(e.q('[data-id="' + id + '"]').parentNode.querySelector('.dr-delete'));
      check(label + ' · Reply core Delete and reload · confirmed deletion removes only that pill into the single bin',
        prompts === 2 && !e.state().order['reply:' + TURN].includes(id) && e.state().bin === id &&
        e.pill(id).text === 'Delete exactly this pill.' && e.pill(block.id).text === block.text);
      e.click('.dr-restore');
      check(label + ' · Reply core Delete and reload · Restore returns only the deleted pill with exact words',
        e.shown().id === id && e.box().value === 'Delete exactly this pill.' && !e.state().bin);
      e.click('.opc-reply-delete');
      check(label + ' · Reply core Delete and reload · labelled direct Delete adds no confirmation',
        prompts === 2 && !e.state().order['reply:' + TURN].includes(id) && e.state().bin === id &&
        e.pill(id).text === 'Delete exactly this pill.');
      await e.dispose();
      const next = await owner.editor(layout); next.open();
      check(label + ' · Reply core Delete and reload · a fresh document never resurrects the deleted pill',
        !next.state().order['reply:' + TURN].includes(id) && next.shown().id !== id && next.pill(block.id).text === block.text &&
        next.state().bin === id && next.pill(id).text === 'Delete exactly this pill.' &&
        next.models.rows.length === 0 && next.writers.rows.length === 0 && next.sends.rows.length === 0);
    });
    await test(label + ' · Reply core context and source', async () => {
      const e = await create(layout);
      for (const [key, value] of Object.entries({
        refine_system_prompt: 'SAVED SYSTEM',
        refine_context_preamble: 'SAVED HISTORY\n<chat-history>\n{{context}}\n</chat-history>',
        refine_transcription_preamble: 'SAVED TRANSCRIPTION\n<transcription>\n{{transcription}}\n</transcription>',
        refine_final_fence: 'SAVED FINAL FENCE',
        refine_dictionary: '["NEXUS","not present"]',
      })) e.w.localStorage.setItem(key, value);
      for (const who of ['assistant', 'user', 'call']) for (const mode of ['Refine', 'After ---', 'RA&S Refine', 'RA&S After ---']) for (const selected of [false, true]) {
        const name = label + ' · Reply core context and source · ' + who + ' / ' + mode + ' / ' + (selected ? 'selection' : 'no selection');
        const key = TURN + '-' + who + '-' + mode.replaceAll(' ', '-') + '-' + selected;
        const history = '[USER]\nHISTORY FIRST ' + who + '\n\n---\n\n[ASSISTANT]\nHISTORY LAST ' + who;
        const item = who === 'call' ? 'A tool call: Bash · error\nSummary: command: context-proof\n\nInput:\nCALL INPUT\n\nOutput:\nCALL OUTPUT'
          : 'A message from the ' + (who === 'user' ? 'user' : 'assistant') + ':\nWHOLE TURN ' + who;
        const after = '[USER]\nCHAT AFTER FIRST\n\n---\n\n[ASSISTANT]\nCHAT AFTER LAST';
        const summary = '### BLOCK SUMMARY\nThe block for ' + who;
        const text = 'PREFIX BEFORE BREAK\n\n---\n\nBefore the selection: NEXUS target, then AFTER SELECTION\n\n---\n\nFINAL NEXUS DICTATION';
        e.context({ ...context, key, kind: who === 'call' ? 'call' : 'message', item, history,
          historyBoundaries: [{ id: 'u', end: history.indexOf('\n\n---') }, { id: 'a', end: history.length }], after });
        e.open(key, { who, ...(who === 'call' ? { tool: 'Bash' } : {}) });
        const source = 'OLD ' + text;
        await write(e, source, MARK + '\n' + summary + '\n' + DRAFT + '\n' + JSON.stringify([source]));
        // This is an ordinary edit to a generated pill, not an injected stored
        // record or a private cleanliness flag. It requires a new real Refine.
        e.input(text); e.box().focus();
        const start = text.indexOf('NEXUS target'), end = start + 'NEXUS target'.length;
        e.box().setSelectionRange(selected ? start : 0, selected ? end : 0);
        const n = e.models.rows.length, sent = e.sends.rows.length, readsBefore = e.reads.length;
        check(name + ' · Refine and After --- remain visible and enabled on a current block',
          !e.q('.opc-note-refine').disabled && !e.q('.opc-note-after').disabled &&
          e.q('.opc-note-refine').getBoundingClientRect().height > 0 && e.q('.opc-note-after').getBoundingClientRect().height > 0);
        if (mode.startsWith('RA&S')) {
          e.click('.opc-note-ras');
          check(name + ' · opening the RA&S menu starts no provider or Send',
            !e.q('.opc-note-ras-menu').hidden && e.models.rows.length === n && e.sends.rows.length === sent);
          e.click(mode === 'RA&S Refine' ? '.opc-note-ras-refine' : '.opc-note-ras-break');
        } else e.click(mode === 'Refine' ? '.opc-note-refine' : '.opc-note-after');
        const row = await e.models.at(n), request = e.w.opcReply.request();
        const cut = selected ? start : mode.includes('After ---') ? text.indexOf('FINAL NEXUS DICTATION') : 0;
        const to = selected ? end : text.length, transcription = text.slice(cut, to), before = text.slice(0, cut), suffix = text.slice(to);
        const content = row.body.messages.find(m => m.role === 'user').content;
        const provider = typeof content === 'string' ? content : content.map(b => b.text).join('');
        const system = row.body.messages[0].content;
        const providerSystem = typeof system === 'string' ? system : system.map(b => b.text).join('');
        check(name + ' · the captured request equals both actual provider representations including the landed emoji grant',
          request.user === provider && request.anthropicUser.map(b => b.text).join('') === provider &&
          request.system === providerSystem && request.system.startsWith('SAVED SYSTEM\n\n'));
        check(name + ' · every conversation piece whole turn summary prefix suffix and saved prompt part stays exact',
          request.history === history && request.draftBefore === before && request.draftAfter === suffix &&
          request.transcription === transcription &&
          provider.includes('<chat-history>\n' + history + '\n</chat-history>') &&
          provider.includes('<replied-turn>\n' + item + '\n</replied-turn>') &&
          provider.includes('<chat-after>\n' + after + '\n</chat-after>') &&
          provider.includes('<replying-to>\n' + summary + '\n</replying-to>') &&
          (!before || provider.includes('<draft-before>\n' + before + '\n</draft-before>')) &&
          (!suffix || provider.includes('<draft-after>\n' + suffix + '\n</draft-after>')) &&
          provider.includes('<transcription>\n' + transcription + '\n</transcription>') &&
          provider.includes('SAVED HISTORY') && provider.includes('SAVED TRANSCRIPTION') &&
          provider.endsWith('SAVED FINAL FENCE') && !provider.includes('PROTECTED TERMS'));
        check(name + ' · the source pieces retain their reading order and their exact own turn query',
          provider.indexOf(history) < provider.indexOf(item) && provider.indexOf(item) < provider.indexOf(after) &&
          provider.indexOf(after) < provider.indexOf('<replying-to>') &&
          provider.indexOf('<replying-to>') < provider.indexOf('<transcription>') &&
          (!suffix || provider.indexOf('</transcription>') < provider.indexOf('<draft-after>')) &&
          e.reads.length === readsBefore + 1 &&
          e.reads.at(-1).searchParams.get('key') === key && e.reads.at(-1).searchParams.get('ref') === 'r.grouped' &&
          e.reads.at(-1).searchParams.get('subject') === 'whole' && e.reads.at(-1).searchParams.get('historyMode') === 'whole');
        row.answer('CLEANED'); await e.c.settled();
        check(name + ' · only the exact passage applies or the complete captured section is sent once',
          mode.startsWith('RA&S') ? e.sends.rows.length === sent + 1 && e.sends.rows.at(-1).text.endsWith(text.slice(0, cut) + 'CLEANED' + text.slice(to))
            : e.box().value === text.slice(0, cut) + 'CLEANED' + text.slice(to));
        e.close();
      }
    });
    await test(label + ' · Reply core cost and failures', async () => {
      const e = await create(layout), paid = [];
      e.w.opcRefineTotal = { add: cost => paid.push(cost) };
      e.open(); e.input('Billed source words.');
      e.click('.opc-note-refine');
      (await e.models.at(0)).answer('Clean billed source words.', {
        cost: 0.0031, prompt_tokens_details: { cached_tokens: 900, cache_write_tokens: 0 },
      });
      await e.c.settled();
      check(label + ' · Reply core cost and failures · one billed provider call accounts once and shows its exact cost and cache counts',
        JSON.stringify(paid) === '[0.0031]' && e.box().value === 'Clean billed source words.' &&
        e.q('.opc-note-status').textContent.endsWith(') · $0.00310 · cache: read 900 · wrote 0.') &&
        e.sends.rows.length === 0);
      e.input('Keep the refused source words.'); e.click('.opc-note-refine');
      (await e.models.at(1)).refuse('refine failed'); await e.c.settled();
      check(label + ' · Reply core cost and failures · the real provider refusal keeps exact words and stops work without a Send or toast',
        e.box().value === 'Keep the refused source words.' && e.shown().note.includes('refine failed') &&
        e.sends.rows.length === 0 && !e.d.querySelector('.opc-note-toast') && paid.length === 1);
    });
    await test(label + ' · Reply core controls and layout · first paint and live tips', async () => {
      const e = await create(layout);
      e.open();
      const q = e.q, box = e.box(), rect = node => node.getBoundingClientRect();
      check(label + ' · Reply core controls and layout · it opens at once empty focused fixed and titled over the text box',
        box.value === '' && e.d.activeElement === box && e.w.getComputedStyle(e.d.querySelector('.opc-reply')).position === 'fixed' &&
        q('.opc-note-title').textContent.startsWith('↩ Replying to Manager’s reply'));
      check(label + ' · Reply core controls and layout · Refine After --- RA&B Full and Short retain their order and message',
        q('.opc-note-refine').textContent === 'Refine' && q('.opc-note-after').textContent === 'After ---' &&
        q('.opc-note-ras').textContent === 'RA&B' && q('.opc-reply-full').textContent === '✍️ Full' &&
        q('.opc-note-save').textContent === '✍️ Short' && q('.opc-note-end').lastElementChild === q('.opc-note-save') &&
        q('.opc-reply-full').nextElementSibling === q('.opc-note-save') && q('.opc-reply-card').hidden &&
        q('.opc-msg-text').textContent.includes('The retry bug is fixed.') && !e.w.opcReply.waiting(TURN));
      const initial = e.shown();
      check(label + ' · Reply core controls and layout · the one empty instruction is selected and no words-only waiting record exists',
        e.pills().length === 1 && initial.role === 'instruction' &&
        e.all('.opc-reply-pills .dr-pick').length === 1 &&
        q('[data-id="' + initial.id + '"]').getAttribute('aria-pressed') === 'true' &&
        e.w.opcReply.keys().length === 0);
      for (const [key, value] of [['refine_think_level', 'xhigh'], ['refine_note_writer_thinking', 'max']]) {
        e.w.localStorage.setItem(key, value);
        e.w.dispatchEvent(new e.w.StorageEvent('storage', {key, newValue: value}));
      }
      check(label + ' · Reply core controls and layout · Refine warnings are orange and writers and all eight chain choices are red',
        q('.opc-note-refine').dataset.refineWarning === 'orange' && q('.opc-note-after').dataset.refineWarning === 'orange' &&
        ['.opc-note-save', '.opc-reply-full', '.opc-note-ras'].every(s => q(s).dataset.refineWarning === 'red') &&
        e.all('.opc-reply-rab-row button').length === 8 &&
        e.all('.opc-reply-rab-row button').every(n => n.dataset.refineWarning === 'red'));
      for (const key of ['refine_think_level', 'refine_note_writer_thinking']) {
        e.w.localStorage.setItem(key, 'medium');
        e.w.dispatchEvent(new e.w.StorageEvent('storage', {key, newValue: 'medium'}));
      }
      check(label + ' · Reply core controls and layout · changing either setting updates the open controls without disabling work',
        !q('[data-refine-warning]') && !q('.opc-note-refine').disabled && !q('.opc-note-save').disabled);
      check(label + ' · Reply core controls and layout · instruction descriptions keep passage rules source context and the four actual writers',
        /instruction you will give Claude/.test(q('.opc-note-refine').title) &&
        /nothing goes to that agent until ✍️ Short or ✍️ Full/i.test(q('.opc-note-refine').title) &&
        /the turn and its conversation go as context/i.test(q('.opc-note-refine').title) &&
        q('.opc-note-after').title.includes('after the last break line (---, ... or …) or the selection') &&
        ['Refine → Short blocks', 'Refine → Full blocks', 'After --- → Short blocks', 'After --- → Full blocks',
          'complete instruction with only that passage replaced'].every(t => q('.opc-note-ras').title.includes(t)) &&
        /SHORT summary blocks/.test(q('.opc-note-save').title) && /FULL summary blocks/.test(q('.opc-reply-full').title) &&
        /what you want to ask/.test(q('.opc-note-refine').title) &&
        /Claude drafts your words for that block/.test(q('.opc-note-save').title) &&
        /its box stays empty/.test(q('.opc-note-save').title));
      e.input('PREFIX\n\n---\n\nraw tail'); e.click('.opc-note-after');
      const call = await e.models.at(0);
      const request = e.w.opcReply.request(), query = e.reads.at(-1);
      check(label + ' · Reply core context and source · instruction After --- uses its own key and ref without a star or NOTE MODE',
        query.searchParams.get('key') === TURN && query.searchParams.get('ref') === 'r.grouped' &&
        !query.searchParams.has('star') && request.transcription === 'raw tail' &&
        request.draftBefore === 'PREFIX\n\n---\n\n' && request.user.includes('his INSTRUCTION') &&
        !request.user.includes('NOTE MODE'));
      check(label + ' · Reply core controls and layout · the Refine button waits and After --- reads Cancel with its real stop description',
        q('.opc-note-refine').disabled && q('.opc-note-after').textContent === 'Cancel' &&
        /^Stop this Refine/.test(q('.opc-note-after').title));
      call.answer('Clean tail.'); await e.c.settled();
      check(label + ' · Reply core controls and layout · successful After --- replaces only its passage and exposes the one Undo',
        e.box().value === 'PREFIX\n\n---\n\nClean tail.' && !q('.opc-note-undo').hidden);
      e.click('.opc-note-undo');
      check(label + ' · Reply core controls and layout · Undo and Redo labels and descriptions follow the actual swap both ways',
        e.box().value.endsWith('raw tail') && q('.opc-note-undo').textContent === 'Redo' &&
        /refined text back/.test(q('.opc-note-undo').title) &&
        (e.click('.opc-note-undo'), e.box().value.endsWith('Clean tail.')) &&
        q('.opc-note-undo').textContent === 'Undo' && /from before the last Refine/.test(q('.opc-note-undo').title));
      if (!layout.sheet) {
        const panel = rect(q('.opc-note-panel')), message = rect(q('.opc-msg')), text = rect(box);
        check(label + ' · Reply core controls and layout · the desktop panel keeps the larger message beside the box and no phone help button',
          panel.width >= Math.min(1500, e.w.innerWidth - 40) && message.right <= text.left &&
          message.width > text.width && message.height >= panel.height * .9 && !q('.opc-msg-grow') && !q('.opc-reply-help'));
      }
    });
    await test(label + ' · Reply core controls and layout · picker headings and read marks', async () => {
      const e = await create(layout); e.open();
      await write(e, 'First words. Third words. Fourth words.',
        related('First heading', 'First words.') + '\n' + MARK + '\n### Unanswered heading\nNo answer yet.' +
        '\n' + related('Third heading', 'Third words.') + '\n' + related('Fourth heading', 'Fourth words.'));
      const rows = e.all('.opc-note-block');
      check(label + ' · Reply core controls and layout · no block is preselected and OK is disabled at zero related choices',
        e.q('.opc-note-picker-ok').disabled && e.q('.opc-note-picker-ok').textContent === 'OK · 0 of 4');
      check(label + ' · Reply core controls and layout · draft previews sit under real summary headings while a blank block has no preview',
        rows.length === 4 && rows[0].querySelector('.opc-reply-block-draft').textContent === '✎ First words.' &&
        !rows[1].querySelector('.opc-reply-block-draft') &&
        rows[2].querySelector('.opc-reply-block-draft').textContent === '✎ Third words.' &&
        rows[0].querySelector('.opc-note-block-text').firstElementChild.tagName === 'H3' &&
        !rows[0].querySelector('.opc-note-block-text').textContent.includes('First words.') &&
        e.w.getComputedStyle(rows[0].querySelector('.opc-reply-block-draft')).fontSize !==
          e.w.getComputedStyle(rows[0].querySelector('.opc-note-block-text')).fontSize);
      check(label + ' · Reply core controls and layout · the picker keeps desktop message space and the phone panel host',
        e.q('.opc-note-picker').parentNode === e.q(layout.sheet ? '.opc-note-panel' : '.opc-note-work'));
      choose(e, [0, 1, 2, 3]);
      const blocks = e.pills().filter(p => p.role === 'block'), chip = n => e.q('[data-id="' + blocks[n].id + '"]');
      check(label + ' · Reply core controls and layout · OK restores focus and only the read draft counts for Send',
        e.d.activeElement === e.box() && e.box().value === 'First words.' && e.q('.opc-note-save').textContent === 'Send · 1' &&
        chip(0).querySelector('.dr-mark').textContent === '✓' && chip(1).querySelector('.dr-mark').textContent === '' &&
        chip(2).querySelector('.dr-mark').textContent === '✎' && chip(3).querySelector('.dr-mark').textContent === '✎' &&
        e.box().dataset.ring === 'true');
      check(label + ' · Reply core controls and layout · heading labels tooltips and rendered summaries never include the draft',
        chip(0).querySelector('.dr-label').textContent === 'First heading' &&
        chip(0).title === 'First heading' && e.q('.opc-reply-summary').firstElementChild.tagName === 'H3' &&
        !e.q('.opc-reply-summary').textContent.includes('First words.'));
      const styled = e.q('.opc-reply-summary');
      check(label + ' · Reply core controls and layout · a real heading is drawn larger than its summary body',
        parseFloat(e.w.getComputedStyle(styled.firstElementChild).fontSize) >
          parseFloat(e.w.getComputedStyle(styled).fontSize));
      e.pick(blocks[1].id);
      check(label + ' · Reply core controls and layout · a blank block stays empty with the tick disabled and keeps other read choices',
        e.box().value === '' && e.q('.opc-reply-tick input').disabled && e.q('.opc-note-save').textContent === 'Send · 1');
      e.pick(blocks[2].id);
      check(label + ' · Reply core controls and layout · opening a draft ticks it once and removes its unread mark',
        e.box().value === 'Third words.' && chip(2).querySelector('.dr-mark').textContent === '✓' &&
        e.q('.opc-note-save').textContent === 'Send · 2' && !e.pill(blocks[2].id).meta.unread);
      e.click('.opc-reply-tick input'); e.pick(blocks[0].id); e.pick(blocks[2].id);
      check(label + ' · Reply core controls and layout · an explicitly unchecked read draft stays held back after switching pills',
        !e.q('.opc-reply-tick input').checked && e.q('.opc-note-save').textContent === 'Send · 1');
      e.pick(blocks[0].id); e.click('.opc-note-save'); await e.c.settled();
      check(label + ' · Reply core controls and layout · Send takes only the read checked draft and leaves unseen and unanswered blocks',
        e.sends.rows.length === 1 && e.sends.rows[0].text.endsWith('First words.') &&
        !e.sends.rows[0].text.includes('Third words.') && !e.sends.rows[0].text.includes('Fourth words.') &&
        !e.pill(blocks[0].id) && e.pill(blocks[1].id).meta.summary.includes('Unanswered heading') &&
        e.pill(blocks[2].id).text === 'Third words.' && e.pill(blocks[3].id).meta.unread);
    });
    await test(label + ' · Reply core controls and layout · menu and help', async () => {
      const e = await create(layout); e.open(); e.input('Summarize both topics.');
      e.click('.opc-note-ras');
      const q = e.q, visible = () => e.all('.opc-reply-rab-row').filter(n => !n.hidden);
      check(label + ' · Reply core controls and layout · RA&B opens four labelled rows each with its adjacent Send and accessible menu state',
        visible().length === 4 && visible().every(row => row.children.length === 2 &&
          row.children[1].textContent === '→ Send' && row.children[1].previousElementSibling === row.children[0]) &&
        q('.opc-note-ras').getAttribute('aria-haspopup') === 'menu' && q('.opc-note-ras').getAttribute('aria-expanded') === 'true' &&
        /^Refine → Short blocks → Send: the same, then Send with no further tap/.test(visible()[0].children[1].title) &&
        e.models.rows.length === 0 && e.writers.rows.length === 0);
      e.click('.opc-note-ras');
      check(label + ' · Reply core controls and layout · tapping RA&B again closes only its menu',
        q('.opc-note-ras-menu').hidden && e.w.opcReply.isOpen() && e.models.rows.length === 0);
      e.click('.opc-note-ras');
      e.box().dispatchEvent(new e.w.KeyboardEvent('keydown', {key: 'Escape', bubbles: true, cancelable: true}));
      check(label + ' · Reply core controls and layout · Escape closes only the RA&B menu',
        q('.opc-note-ras-menu').hidden && e.w.opcReply.isOpen());
      e.click('.opc-note-ras');
      e.box().dispatchEvent(new e.w.PointerEvent('pointerdown', {bubbles: true}));
      check(label + ' · Reply core controls and layout · an ordinary press elsewhere closes only the RA&B menu',
        q('.opc-note-ras-menu').hidden && e.w.opcReply.isOpen());
      if (layout.sheet) {
        const before = e.box().getBoundingClientRect().height;
        e.click('.opc-reply-help');
        const help = q('.opc-reply-help-sheet'), list = [...help.querySelectorAll('dt')].map(n => n.textContent);
        check(label + ' · Reply core controls and layout · phone help lists current live descriptions main action first without taking focus or box space',
          help.dataset.step === 'instruction' && list[0] === '✍️ Short' && list.includes('✍️ Full') &&
          list.includes('RA&B') && list.includes('Delete pill') && list.includes('⤢') &&
          help.textContent.includes(q('.opc-note-refine').title) && help.textContent.includes(q('.opc-note-ras').title) &&
          e.d.activeElement === e.box() && e.box().getBoundingClientRect().height === before);
        e.input('Words while reading help.');
        check(label + ' · Reply core controls and layout · input closes only help and keeps exact current words',
          !q('.opc-reply-help-sheet') && e.box().value === 'Words while reading help.' && e.w.opcReply.isOpen());
        e.click('.opc-reply-help');
        e.box().dispatchEvent(new e.w.KeyboardEvent('keydown', {key: 'Escape', bubbles: true, cancelable: true}));
        check(label + ' · Reply core controls and layout · Escape closes help without closing Reply',
          !q('.opc-reply-help-sheet') && e.w.opcReply.isOpen());
      } else {
        const refine = q('.opc-note-refine');
        for (const type of ['pointerdown', 'pointerup']) refine.dispatchEvent(new e.w.PointerEvent(type, {
          bubbles: true, cancelable: true, pointerType: 'touch', isPrimary: true, pointerId: 7, clientX: 10, clientY: 10,
        }));
        check(label + ' · Reply core controls and layout · desktop lift alone starts no work',
          e.models.rows.length === 0);
        refine.click(); const call = await e.models.at(0); call.answer('Summarize both topics.'); await e.c.settled();
        check(label + ' · Reply core controls and layout · the desktop native click remains the one activation',
          e.models.rows.length === 1 && e.box().value === 'Summarize both topics.');
      }
    });
    if (layout.sheet) await test(label + ' · Reply core controls and layout · keyboard and lift parity', async () => {
      const e = await create(layout);
      const up = height => Object.defineProperty(e.w.visualViewport, 'height', {configurable: true, get: () => height});
      const press = node => {
        const event = new e.w.PointerEvent('pointerdown', {bubbles: true, cancelable: true, pointerType: 'touch', isPrimary: true});
        node.dispatchEvent(event); return event.defaultPrevented;
      };
      const touch = (node, {dx = 0, cancel = false} = {}) => {
        const r = node.getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
        const event = (type, extra = {}) => node.dispatchEvent(new e.w.PointerEvent(type, {
          bubbles: true, cancelable: true, pointerType: 'touch', isPrimary: true, pointerId: 7, clientX: x, clientY: y, ...extra,
        }));
        event('pointerdown'); event(cancel ? 'pointercancel' : 'pointerup', {clientX: x + dx});
      };
      up(e.w.innerHeight - 300);
      e.open();
      await write(e, 'First words. Second words.', related('First heading', 'First words.') + '\n' + related('Second heading', 'Second words.'));
      const ticks = e.all('.opc-note-block input'), rows = e.all('.opc-note-block');
      check(label + ' · Reply core controls and layout · keyboard-up presses on a checkbox row or sheet preserve textarea focus',
        press(ticks[0]) && press(rows[0]) && press(e.q('.opc-note-picker')) && e.d.activeElement === e.box());
      touch(ticks[0]);
      check(label + ' · Reply core controls and layout · touch toggles on lift without a click and the late click toggles nothing twice',
        ticks[0].checked && (ticks[0].click(), ticks[0].checked) && e.d.activeElement === e.box());
      touch(ticks[0]);
      check(label + ' · Reply core controls and layout · a second tap unticks once',
        !ticks[0].checked);
      touch(ticks[0], {dx: 40}); touch(ticks[0], {cancel: true});
      check(label + ' · Reply core controls and layout · slop and cancelled pointer touches activate nothing',
        !ticks[0].checked);
      touch(rows[1]); touch(rows[0].querySelector('.opc-reply-block-draft'));
      check(label + ' · Reply core controls and layout · row and draft-preview taps select their own blocks once',
        ticks[0].checked && ticks[1].checked && e.d.activeElement === e.box());
      touch(e.q('.opc-note-picker .opc-reply-help'));
      check(label + ' · Reply core controls and layout · picker help is above the picker with its actual OK and Cancel descriptions',
        e.q('.opc-reply-help-sheet').dataset.step === 'picker' &&
        [...e.q('.opc-reply-help-sheet').querySelectorAll('dt')].map(n => n.textContent).join('|') === 'OK · 2 of 2|Cancel' &&
        +e.w.getComputedStyle(e.q('.opc-reply-help-sheet')).zIndex > +e.w.getComputedStyle(e.q('.opc-note-picker')).zIndex &&
        e.d.activeElement === e.box());
      touch(e.q('.opc-reply-help-sheet'), {dx: 40});
      check(label + ' · Reply core controls and layout · a panned help sheet stays open',
        !!e.q('.opc-reply-help-sheet'));
      touch(e.q('.opc-reply-help-sheet'));
      touch(e.q('.opc-note-picker-ok'));
      const blocks = e.pills().filter(p => p.role === 'block');
      check(label + ' · Reply core controls and layout · OK acts on lift and returns focus with first draft shown and second unread',
        !e.q('.opc-note-picker') && e.d.activeElement === e.box() && e.box().value === 'First words.' &&
        e.pill(blocks[1].id).meta.unread && e.q('.opc-note-save').textContent === 'Send · 1');
      touch(e.q('[data-id="' + blocks[1].id + '"]')); e.q('[data-id="' + blocks[1].id + '"]').click();
      check(label + ' · Reply core controls and layout · a waiting pill opens on lift once with focus and its read tick',
        e.box().value === 'Second words.' && e.d.activeElement === e.box() && e.q('.opc-note-save').textContent === 'Send · 2');
      touch(e.q('.opc-reply-tick'));
      const checked = e.q('.opc-reply-tick input').checked;
      e.q('.opc-reply-tick input').click();
      check(label + ' · Reply core controls and layout · a pill tick acts on lift and its late click is swallowed',
        checked === false && e.q('.opc-reply-tick input').checked === false);
      const count = e.models.rows.length;
      touch(e.q('.opc-note-refine')); const refine = await e.models.at(count);
      e.q('.opc-note-refine').click();
      check(label + ' · Reply core controls and layout · Refine starts once and its follow-up click cannot cancel it',
        e.models.rows.length === count + 1 && !refine.signal.aborted && e.q('.opc-note-refine').textContent === 'Cancel');
      refine.answer('Second words.'); await e.c.settled();
      up(e.w.innerHeight);
      const tick = e.q('.opc-reply-tick input'), was = tick.checked;
      check(label + ' · Reply core controls and layout · keyboard-down pointer presses retain their native default',
        !press(e.q('.opc-reply-tick')));
      touch(e.q('.opc-reply-tick'));
      check(label + ' · Reply core controls and layout · keyboard-down lift does nothing and its native click stands',
        tick.checked === was && (tick.click(), tick.checked !== was));
    });
    await test(label + ' · Reply core context and source · writer shapes', async () => {
      const e = await create(layout); e.open();
      const E = e.w.opcNoteEditor.engine, asked = e.w.opcReply.blocksRequest(TURN, context, '', 'full');
      const note = E.writerRequest({context: {item: TURN}}, {item: 'x'}, '');
      const fill = text => text.replaceAll('{{block_mark}}', MARK).replaceAll('{{subject}}', 'x')
        .replaceAll('{{existing_rule}}', NOTE_WRITER_EXISTING_RULES.empty);
      check(label + ' · Reply core context and source · the source-backed prompt still asks for exact passages headings and explicit directions only',
        asked.system.includes('EVERY content block opens with its own heading') &&
        asked.user.includes(MARK + '\n### A few words naming the first topic\nThe first block\'s text.') &&
        asked.system.includes('SOURCE PASSAGES, NOT REWRITTEN TEXT') && /VERBATIM/.test(asked.system) &&
        /Never invent a question/.test(asked.system) &&
        asked.user.includes('with no instruction from him: one block per topic of the whole subject, and no drafts') &&
        REPLY_MODE_INSTRUCTION.includes('his INSTRUCTION') && /All of his own words stay VERBATIM/.test(REPLY_MODE_INSTRUCTION));
      check(label + ' · Reply core context and source · Reply adds nothing to the note writer prompt',
        !note.system.includes(DRAFT) && !note.user.includes(DRAFT) &&
        note.system === fill(NOTE_WRITER_SYSTEM_PROMPT) &&
        note.user === [NOTE_WRITER_ITEM_PREAMBLE, NOTE_WRITER_TASK].map(fill).join('\n\n'));
      const shapes = [
        ['nothing after the marker', MARK + '\nThe summary.\n' + DRAFT, 'The summary.', '', ''],
        ['only spaces after it', MARK + '\nThe summary.\n' + DRAFT + '\n   \n', 'The summary.', '', ''],
        ['his words on the marker line', MARK + '\nThe summary.\n' + DRAFT + ' His words.', 'The summary.', 'His words.', 'His words.'],
        ['marker at the end of a summary line', MARK + '\nThe summary. ' + DRAFT + '\nHis words.', 'The summary.', 'His words.', 'His words.'],
        ['marker inside a line', MARK + '\nThe summary. ' + DRAFT + ' His words.', 'The summary.', 'His words.', 'His words.'],
        ['no block marker', 'The summary.\n' + DRAFT + '\nHis words.', 'The summary.', 'His words.', 'His words.'],
        ['spaces around marker', MARK + '\nThe summary.\n  ' + DRAFT + '  \nHis words.', 'The summary.', 'His words.', 'His words.'],
        ['a mentioned marker in backticks', '### The marker\nLines of `' + DRAFT + '` split a block.', '### The marker\nLines of `' + DRAFT + '` split a block.', '', ''],
      ];
      for (const [name, output, summary, draft, source] of shapes) {
        e.close(); e.open(TURN + '-shape-' + shapes.findIndex(row => row[0] === name));
        await write(e, source, output);
        const block = e.pills().find(p => p.role === 'block');
        check(label + ' · Reply core context and source · malformed ' + name + ' keeps the summary whole and draft exact',
          block.meta.summary === summary && block.text === draft &&
          !e.w.opcReply.section(e.w.opcReply.reply(e.state().boxes[block.box].meta.key), {...block, ...block.meta, text: 'x'}, target).includes('His words.'));
      }
      const second = 'His words. More words.';
      e.close(); e.open(TURN + '-second-marker');
      await write(e, second, MARK + '\nThe summary.\n' + DRAFT + '\nHis words.\n' + DRAFT + '\nMore words.');
      const block = e.pills().find(p => p.role === 'block');
      check(label + ' · Reply core context and source · a second marker cannot claim source and every original word stays in a words-only block',
        e.pills().filter(p => p.role === 'block').length === 1 && block.meta.kind === 'words' &&
        block.text === second && e.box().value === second && e.sends.rows.length === 0);
      const reasoning = '<thinking_mode>\nPrivate reasoning, never source.\n</thinking_mode>';
      e.close(); e.open(TURN + '-unusable-attribution');
      await write(e, 'Keep every exact source word.', MARK + '\n### Topic\nSummary.\n' + DRAFT + '\n' + reasoning);
      const kept = e.pills().find(p => p.role === 'block');
      check(label + ' · Reply core context and source · an unusable or reasoning-only attribution keeps all source words and never sends or stores reasoning',
        kept.meta.kind === 'words' && kept.text === 'Keep every exact source word.' &&
        !JSON.stringify(e.saved()).includes('Private reasoning') && e.sends.rows.length === 0);
    });
    await test(label + ' · Reply core controls and layout · the message in view', async () => {
      const e = await create(layout), long = '## Heading\n\nThe **whole** message.\n\n' +
        'Words to scroll through. '.repeat(400) + '\n\nThe very end.';
      const real = e.w.opcMessageMarkdown, rect = node => node.getBoundingClientRect();
      let draws = 0;
      e.w.opcMessageMarkdown = {render(...args) {draws++; return real.render(...args);}};
      e.open(TURN + '-message', {text: long});
      const q = e.q, message = q('.opc-msg'), shown = q('.opc-msg-text'), box = e.box();
      check(label + ' · Reply core controls and layout · the whole message renders from the row without a context read or old excerpt',
        e.reads.length === 0 && shown.dataset.rendering === 'markdown' &&
        shown.querySelector('h2')?.textContent === 'Heading' && shown.textContent.includes('The very end.') && !q('.opc-reply-turn'));
      e.input('First exact words. Second exact words.');
      check(label + ' · Reply core controls and layout · typing never redraws the message',
        draws === 1);
      if (layout.sheet) {
        const press = new e.w.PointerEvent('pointerdown', {bubbles: true, cancelable: true, pointerType: 'touch', isPrimary: true});
        Object.defineProperty(e.w.visualViewport, 'height', {configurable: true, get: () => e.w.innerHeight - 300});
        shown.dispatchEvent(press);
        check(label + ' · Reply core controls and layout · the phone message stays above the box and a keyboard-up reading press keeps focus',
          rect(message).bottom <= rect(box).top && press.defaultPrevented && e.d.activeElement === box &&
          !q('.opc-note-work') && !q('.opc-reply-turn') && q('.opc-msg-grow').textContent === '⤢');
        e.click('.opc-msg-grow');
        check(label + ' · Reply core controls and layout · grow preserves exact words and leaves Close and help reachable',
          q('.opc-note-panel').dataset.message === 'large' &&
          box.value === 'First exact words. Second exact words.' && e.d.activeElement === box &&
          reachable(e, q('.opc-reply-close')) && reachable(e, q('.opc-reply-help')));
        e.click('.opc-msg-grow');
        check(label + ' · Reply core controls and layout · shrink restores the reading area without moving or clearing words',
          q('.opc-note-panel').dataset.message === 'small' && box.value === 'First exact words. Second exact words.');
      }
      await write(e, 'First exact words. Second exact words.',
        related('First topic', 'First exact words.') + '\n' + related('Second topic', 'Second exact words.'));
      check(label + ' · Reply core controls and layout · the picker uses the working side on desktop or the complete phone panel',
        q('.opc-note-picker').parentNode === q(layout.sheet ? '.opc-note-panel' : '.opc-note-work') &&
        (layout.sheet || message.contains(e.d.elementFromPoint(rect(message).left + 40, rect(message).top + 40))));
      choose(e, [0, 1]);
      const blocks = e.pills().filter(p => p.role === 'block');
      check(label + ' · Reply core controls and layout · the rendered summary stays separate from the whole original message',
        (layout.sheet ? message.contains(q('.opc-reply-summary')) : q('.opc-reply-card').contains(q('.opc-reply-summary'))) &&
        shown.textContent.includes('The very end.') && q('.opc-reply-summary').textContent.includes('First topic'));
      q('.opc-msg-body').scrollTop = 200; e.pick(blocks[1].id);
      check(label + ' · Reply core controls and layout · switching blocks reads the new summary and message from the top',
        q('.opc-msg-body').scrollTop === 0 && q('.opc-reply-summary').textContent.includes('Second topic'));
      if (layout.sheet) {
        e.click('.opc-reply-help');
        check(label + ' · Reply core controls and layout · block help explains draft marks and the message grow control with its live description',
          q('.opc-reply-help-sheet').dataset.step === 'pill' &&
          q('.opc-reply-help-sheet').textContent.includes('✎ on a pill is a draft of your words') &&
          q('.opc-reply-help-sheet').textContent.includes('once you have opened a draft') &&
          q('.opc-reply-help-sheet').textContent.includes('A larger view of this message'));
      }
    });
    await test(label + ' · Reply core context and source · whole turn and limits', async () => {
      const e = await create(layout), middle = 'THE-MIDDLE-TOPIC-HE-NAMED';
      const whole = 'A message from the assistant:\n' + 'H'.repeat(24 * 1024) + '\n' + middle + '\n' + 'T'.repeat(24 * 1024);
      e.context({...context, item: whole, availability: 'full'});
      e.open(); e.input('The middle topic.'); e.click('.opc-note-refine');
      const refine = await e.models.at(0);
      check(label + ' · Reply core context and source · the whole turn including its middle reaches Refine',
        e.reads.at(-1).searchParams.get('subject') === 'whole' &&
        JSON.stringify(refine.body).includes(middle) && !JSON.stringify(refine.body).includes('left out'));
      refine.answer('The middle topic.'); await e.c.settled();
      e.click('.opc-note-save'); const writer = await e.writers.at(0);
      check(label + ' · Reply core context and source · the same whole turn reaches the writer explicitly whole',
        writer.body.user.includes(middle) && writer.body.user.includes('Dan is replying to, whole') &&
        !writer.body.user.includes('left out'));
      writer.answer(related('Middle topic', 'The middle topic.')); await e.c.settled();
      e.close(); e.open(TURN + '-huge'); e.input('Kept huge-turn instruction.');
      e.context({...context, item: 'x'.repeat(8 * 1024 * 1024), availability: 'full'});
      const n = e.writers.rows.length;
      e.click('.opc-note-save'); await e.c.settled();
      check(label + ' · Reply core context and source · the existing 8 MiB refusal keeps words says why and names its existing alternative',
        e.writers.rows.length === n && e.pills().some(p => p.text === 'Kept huge-turn instruction.') &&
        e.q('.opc-note-status').dataset.error === 'true' &&
        /over the 8 MiB one call can take; choose Budgeted history/.test(e.q('.opc-note-status').textContent));
      e.close(); e.open(TURN + '-partial'); e.context({...context, availability: 'oversize'});
      e.click('.opc-note-save'); const partial = await e.writers.at(n);
      check(label + ' · Reply core context and source · a reader-limited turn is disclosed while its actual writer runs',
        /only part of this turn could be read/.test(e.q('.opc-note-status').textContent));
      partial.answer(MARK + '\n### One available topic'); await e.c.settled();
    });
    await test(label + ' · Reply core context and source · fallback read and per-kind writer', async () => {
      const e = await create(layout); e.contextFailure(404, {error: 'no saved item for that key'}); e.open();
      e.click('.opc-note-save'); const fallback = await e.writers.at(0);
      check(label + ' · Reply core context and source · a blank instruction and old 404 reader use the actual row text after one own writer read',
        fallback.body.user.includes('with no instruction from him') && fallback.body.user.includes('The retry bug is fixed. Pricing is open.') &&
        e.reads.length === 1 && e.models.rows.length === 0 && e.sends.rows.length === 0);
      fallback.refuse('a Claude account switch is in progress'); await e.c.settled();
      check(label + ' · Reply core cost and failures · a real writer refusal keeps its source and the visible red reason',
        !!e.box() && e.q('.opc-note-status').dataset.error === 'true' &&
        e.q('.opc-note-status').textContent.includes('a Claude account switch is in progress') && e.sends.rows.length === 0);
      const callKey = TURN + '/call';
      const callContext = {...context, key: callKey, kind: 'call',
        item: 'A tool call: Bash · error\nSummary: command: pytest -q\n\nInput:\n{"command":"pytest -q"}\n\nOutput:\n2 failed, 10 passed',
        history: '[USER]\nRun the tests.', after: '[ASSISTANT]\nTwo failed.'};
      e.context(callContext); e.close(); e.open(callKey, {who: 'call', tool: 'Bash', text: '', excerpt: 'command: pytest -q'});
      const message = e.q('.opc-msg');
      if (message.dataset.state === 'reading') await new Promise(resolve => {
        const observer = new e.w.MutationObserver(() => {if (message.dataset.state !== 'reading') {observer.disconnect(); resolve();}});
        observer.observe(message, {attributes: true});
      });
      check(label + ' · Reply core context and source · a tool call is titled by its tool and shown as exact call text with its own instruction wording',
        e.q('.opc-note-title').textContent.startsWith('↩ Replying to the Bash tool call') &&
        e.q('.opc-msg-text').dataset.rendering === 'call' && e.q('.opc-msg-text').textContent.includes('2 failed, 10 passed') &&
        /about this call/.test(e.box().placeholder) && /exactly one for a tool call/.test(e.q('.opc-note-save').title));
      e.input('Is this flaky?'); e.click('.opc-note-save'); const writer = await e.writers.at(1);
      check(label + ' · Reply core context and source · Short on a call retains the exact own-kind body input output and one-block request',
        JSON.stringify({system: writer.body.system, user: writer.body.user}) ===
          JSON.stringify(e.w.opcReply.blocksRequest(callKey, callContext, 'Is this flaky?', 'short', 'call')) &&
        writer.body.system.includes('THIS TIME THE TURN IS A TOOL CALL') &&
        writer.body.user.startsWith("===== THE TOOL CALL'S INPUT") && !writer.body.user.includes('Run the tests.') &&
        !writer.body.user.includes('Two failed.') && writer.body.user.includes('===== ONE TOOL CALL SUMMARY =====') &&
        /^Claude is writing a short block \(Opus 5\.5 · medium\) with the call’s input and output, /.test(e.q('.opc-note-status').textContent));
      writer.answer(related('Two tests failed', 'Is this flaky?') + '\n' + MARK + '\n### The rest\n10 passed.');
      await e.c.settled();
      const block = e.pills().find(p => p.role === 'block');
      check(label + ' · Reply core context and source · related call summaries join in order into one block and never absorb source words',
        e.pills().filter(p => p.role === 'block').length === 1 && !e.q('.opc-note-picker') &&
        block.meta.summary === '### Two tests failed\n\n### The rest\n10 passed.' &&
        block.text === 'Is this flaky?' && /^One short block/.test(e.q('.opc-note-status').textContent));
      const expected = e.w.opcReply.section(e.w.opcReply.reply(callKey), {...block, ...block.meta}, target);
      e.click('.opc-note-save'); await e.c.settled();
      check(label + ' · Reply core context and source · a call Send names the exact tool item id and quoted heading',
        e.sends.rows.length === 1 && e.sends.rows[0].text === expected &&
        expected.startsWith('**↩ REPLY TO AN EARLIER TOOL CALL.** This answers your `Bash` tool call of ') &&
        expected.includes('Its input began: “command: pytest -q”') && expected.includes('Turn id: `' + callKey + '`') &&
        expected.includes('> ### Two tests failed') && expected.endsWith('**User says:**\n\nIs this flaky?'));
      const userKey = TURN + '-user', userContext = {...context, key: userKey, item: 'A message from the user:\nShould we ship Friday?'};
      e.context(userContext); e.close(); e.open(userKey, {who: 'user', sender: 'app:oc-manager-app', speaker: 'You', text: 'Should we ship Friday?'});
      e.click('.opc-note-save'); const userWriter = await e.writers.at(2);
      check(label + ' · Reply core context and source · his own message keeps its title placeholder and exact own-kind writer request',
        e.q('.opc-note-title').textContent.startsWith('↩ Replying to your message') &&
        userWriter.body.system.includes("THIS TIME THE TURN IS DAN'S OWN MESSAGE") &&
        userWriter.body.user.includes('<conversation>') &&
        JSON.stringify({system: userWriter.body.system, user: userWriter.body.user}) ===
          JSON.stringify(e.w.opcReply.blocksRequest(userKey, userContext, '', 'short', 'user')));
      userWriter.answer(MARK + '\n### Shipping Friday\nDan asked whether to ship Friday.'); await e.c.settled();
      e.input('Yes, Friday.'); e.click('.opc-note-save'); await e.c.settled();
      check(label + ' · Reply core context and source · Send follows up on his own message with its exact source summary and words',
        e.sends.rows.length === 2 && e.sends.rows[1].text.startsWith('**↩ REPLY TO AN EARLIER MESSAGE.** This follows up on my message of ') &&
        e.sends.rows[1].text.includes('It began: “Should we ship Friday?”') &&
        e.sends.rows[1].text.endsWith('**Summary of what I am following up on:**\n\n> ### Shipping Friday\n> Dan asked whether to ship Friday.\n\n**User says:**\n\nYes, Friday.'));
    });
    await test(label + ' · Reply core controls and layout · independent message read', async () => {
      const e = await create(layout);
      const waitForMessage = async node => {
        if (node.dataset.state !== 'reading') return;
        await new Promise(resolve => {
          const observer = new e.w.MutationObserver(() => {if (node.dataset.state !== 'reading') {observer.disconnect(); resolve();}});
          observer.observe(node, {attributes: true});
        });
      };
      e.open(TURN + '-message-read', {text: ''});
      let message = e.q('.opc-msg');
      check(label + ' · Reply core controls and layout · without row text the message reads independently while the box is already focused',
        message.dataset.state === 'reading' && e.d.activeElement === e.box());
      await waitForMessage(message);
      const query = e.reads[0];
      check(label + ' · Reply core controls and layout · the independent message uses its own exact key ref whole subject and smallest display budget',
        e.reads.length === 1 && query.searchParams.get('key') === TURN + '-message-read' &&
        query.searchParams.get('ref') === 'r.grouped' && query.searchParams.get('subject') === 'whole' &&
        query.searchParams.get('budgetBytes') === '5120' &&
        e.q('.opc-msg-text').textContent.includes('The retry bug is fixed.') &&
        !e.q('.opc-msg-text').textContent.includes('A message from'));
      e.close(); e.reopen();
      check(label + ' · Reply core controls and layout · reopening uses only the existing page message memory and makes no second display read',
        e.reads.length === 1 && e.q('.opc-msg').dataset.state === 'shown');
      e.close(); e.contextFailure(409, {schemaVersion: 1, error: 'the item could not be read again'});
      e.open(TURN + '-message-unavailable', {text: '', excerpt: 'It began like this'});
      message = e.q('.opc-msg'); await waitForMessage(message);
      check(label + ' · Reply core controls and layout · an unreadable message states the exact reader reason and its kept excerpt',
        message.dataset.state === 'failed' &&
        /can’t be shown here: the item could not be read again/.test(e.q('.opc-msg-said').textContent) &&
        e.q('.opc-msg-text').textContent.includes('It began: “It began like this”'));
      e.input('Still my exact current words.');
      check(label + ' · Reply core controls and layout · a failed display read never stops input or removes its snapshot words',
        e.d.activeElement === e.box() && e.shown().text === 'Still my exact current words.' &&
        e.saved().pills.find(p => p.id === e.shown().id).text === 'Still my exact current words.' &&
        e.models.rows.length === 0 && e.writers.rows.length === 0 && e.sends.rows.length === 0);
    });
    await test(label + ' · Reply core controls and layout · pill switching and Plus', async () => {
      const e = await create(layout); e.open();
      await write(e, 'First words. Second words.', related('First topic', 'First words.') + '\n' + related('Second topic', 'Second words.'));
      choose(e, [0, 1]);
      const blocks = e.pills().filter(p => p.role === 'block');
      e.input('one SELECTED three'); e.box().focus(); e.box().setSelectionRange(4, 12);
      e.click('.opc-note-refine'); const call = await e.models.at(0);
      e.pick(blocks[1].id); e.input('other current words'); e.box().setSelectionRange(1, 5);
      check(label + ' · Reply core ordering · switching pills during Refine keeps the running chip and the other exact box and summary',
        e.q('[data-id="' + blocks[0].id + '"]').dataset.mark === 'refining' && !call.signal.aborted &&
        e.box().value === 'other current words' && e.q('.opc-reply-summary').textContent.includes('Second topic'));
      call.answer('CHOSEN'); await e.c.settled();
      check(label + ' · Reply core ordering · the hidden result lands only on its original pill and never changes the front box',
        e.pill(blocks[0].id).text === 'one CHOSEN three' && e.box().value === 'other current words');
      e.pick(blocks[0].id);
      check(label + ' · Reply core controls and layout · a background result selects only its applied passage when shown again',
        e.box().selectionStart === 4 && e.box().selectionEnd === 10);
      e.box().setSelectionRange(2, 5); e.pick(blocks[1].id);
      check(label + ' · Reply core controls and layout · each pill retains its own numeric selection both ways',
        e.box().selectionStart === 1 && e.box().selectionEnd === 5 &&
        (e.pick(blocks[0].id), e.box().selectionStart === 2 && e.box().selectionEnd === 5));
      const source = e.pills().find(p => p.role === 'instruction');
      e.click('.dr-add');
      const next = e.shown();
      check(label + ' · Reply core controls and layout · Plus returns to an empty new instruction and both writers while previous source and blocks stay',
        next.role === 'instruction' && next.id !== source.id && e.box().value === '' &&
        e.q('.opc-note-save').textContent === '✍️ Short' && !e.q('.opc-reply-full').hidden &&
        e.pill(source.id).text === 'First words. Second words.' &&
        e.pill(blocks[0].id).text === 'one CHOSEN three' && e.pill(blocks[1].id).text === 'other current words');
      e.input('The next instruction.');
      e.box().dispatchEvent(new e.w.KeyboardEvent('keydown', {key: 'Enter', ctrlKey: true, bubbles: true, cancelable: true}));
      const writer = await e.writers.at(1);
      check(label + ' · Reply core stages · Ctrl Enter uses Short for the newly shown instruction without remembering another mode',
        writer.body.system.endsWith(NOTE_WRITER_SHORT_ADDITION) && writer.body.user.endsWith(NOTE_WRITER_SHORT_REMINDER) &&
        writer.body.user.includes('<existing-note>\nThe next instruction.\n</existing-note>'));
      writer.answer(related('Next topic', 'The next instruction.')); await e.c.settled();
      check(label + ' · Reply core stages · a lone Short block opens directly without another picker and names its completed mode',
        !e.q('.opc-note-picker') && /^One short block, in \d+ s/.test(e.q('.opc-note-status').textContent) &&
        e.box().value === 'The next instruction.' && e.q('.opc-reply-full').hidden);
    });
    for (const cancel of [false, true]) await test(label + ' · Reply core ordering · parallel RA&S ' + (cancel ? 'public Cancel' : 'fresh words'), async () => {
      const e = await create(layout), posts = [], transportCalls = observable(), deliveries = new Set();
      const transportTarget = {session: 'claude:cc_parallel_manager', name: 'Manager-Session-244'};
      const captured = {backend: 'claude', targetRef: 'r.parallel-manager', executionId: 'parallel-manager',
        uuid: 'parallel-manager-uuid', generation: 1, liveState: 'ready'};
      let acknowledge, stopTransport;
      const adapter = e.w.opcComposerDelivery.create({
        claudeReady: async value => value, busy: () => false,
        claudeRequest: async (route, body) => {
          if (route !== '/api/claude/send' || !body) throw new Error('Unexpected inert transport route: ' + route);
          posts.push({route, body});
          transportCalls.push({route, body});
          deliveries.add(body.messageUuid);
          return new Promise((resolve, reject) => { stopTransport = () => reject(new Error('Unfinished inert transport cleanup'));
            acknowledge = () => resolve({receipt: {
            execution_id: body.executionId, generation: body.generation, message_uuid: body.messageUuid,
            original: body.original, submitted: body.submitted, durable: true, acknowledged: true,
          }}); });
        },
      });
      e.w.opcReply.configure({host: {target: () => transportTarget, origin: () => captured,
        deliver: value => {e.sends.push(value); return adapter.send(value);}}});
      try {
      e.open();
      await write(e, 'First captured words. Second captured words.',
        related('First', 'First captured words.') + '\n' + related('Second', 'Second captured words.'));
      choose(e, [0, 1]);
      const blocks = e.pills().filter(p => p.role === 'block');
      for (const block of blocks) {e.pick(block.id); e.input(block.text + ' edited before admission.');}
      e.pick(blocks[0].id); e.box().setSelectionRange(0, 0);
      e.click('.opc-note-ras'); e.click('.opc-note-ras-refine');
      const first = await e.models.at(0), second = await e.models.at(1);
      check(label + ' · Reply core ordering · both captured Refines start in parallel and Send waits for both · ' + (cancel ? 'Cancel' : 'complete'),
        e.models.rows.length === 2 && e.sends.rows.length === 0 && posts.length === 0 &&
        !first.signal.aborted && !second.signal.aborted);
      first.answer(blocks[0].text + ' edited before admission.');
      e.reopen();
      // The first list can settle independently; the other actual provider
      // request remains held, so no Send can be admitted yet.
      await new Promise(resolve => {
        if (!e.pill(blocks[0].id).work.some(j => j.kind === 'refine')) return resolve();
        const stop = e.c.subscribe(s => {
          if (s.pills[blocks[0].id].work.some(j => j.kind === 'refine')) return;
          stop(); resolve();
        });
      });
      e.pick(blocks[0].id);
      check(label + ' · Reply core ordering · the captured submission stays read-only while the second Refine waits',
        e.box().readOnly && e.pill(blocks[0].id).phase === 'waiting');
      e.click('.dr-add'); e.input('Fresh words while the second Refine waits.');
      const fresh = e.shown().id;
      check(label + ' · Reply core ordering · a new writable pill keeps later typing visibly outside the frozen submission',
        !blocks.some(p => p.id === fresh) && e.box().value === 'Fresh words while the second Refine waits.' &&
        e.pill(fresh).phase === 'writing' && !e.pill(fresh).meta?.submitted &&
        e.sends.rows.length === 0 && posts.length === 0);
      if (cancel) e.click('.opc-structure-cancel');
      second.answer(blocks[1].text + ' edited before admission.');
      if (cancel) {
        await e.c.settled();
        check(label + ' · Reply core ordering · public Cancel before the second Refine lands prevents Send and late removal while keeping every word',
          posts.length === 0 && e.sends.rows.length === 0 &&
          e.pill(blocks[0].id).text === blocks[0].text + ' edited before admission.' &&
          e.pill(blocks[1].id).text === blocks[1].text + ' edited before admission.' &&
          e.pill(fresh).text === 'Fresh words while the second Refine waits.' &&
          e.box().value === 'Fresh words while the second Refine waits.');
      } else {
        const sent = await e.sends.at(0);
        await transportCalls.at(0);
        const expected = blocks.map(p => e.w.opcReply.section(e.w.opcReply.reply(TURN),
          {...p, ...p.meta, text: p.text + ' edited before admission.'}, transportTarget)).join(BREAK);
        check(label + ' · Reply core ordering · captured original sections Send exactly once after both Refines while fresh words remain outside it',
          posts.length === 1 && e.sends.rows.length === 1 && sent.text === expected &&
          posts[0].body.original === expected && posts[0].body.messageUuid === sent.sendId &&
          posts[0].body.executionId === captured.executionId && deliveries.size === 1 &&
          !sent.text.includes('Fresh words while') && e.pill(fresh).text === 'Fresh words while the second Refine waits.');
        acknowledge(); await e.c.settled();
        check(label + ' · Reply core ordering · the exact earlier ACK clears only its submission and keeps fresh words byte-identical',
          !e.pill(blocks[0].id) && !e.pill(blocks[1].id) && posts.length === 1 && deliveries.size === 1 &&
          e.pill(fresh).text === 'Fresh words while the second Refine waits.' &&
          e.box().value === 'Fresh words while the second Refine waits.');
      }
      } finally {
        stopTransport?.();
      }
    });
  }
  const ownershipDetails = (...editors) => editors.map(e => ({
    owner: e.state().owner, shown: {...e.state().shown},
    current: e.pills().map(p => ({id: p.id, text: p.text})),
    saved: e.saved().pills.map(p => ({id: p.id, text: p.text})),
    textarea: {value: e.box()?.value, readOnly: e.box()?.readOnly},
    takeBack: !!e.q('.opc-composer-take-back'),
    pillControls: e.pills().map(p => ({id: p.id, exists: !!e.q('[data-id="' + p.id + '"]')})),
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
    const a = await owner.editor(); a.open();
    await write(a, 'Send these words only once.', related('Once', 'Send these words only once.'));
    const block = a.pills().find(p => p.role === 'block'), at = a.events.rows.length;
    const b = await owner.editor(); b.open(); await a.events.at(at);
    b.click('.opc-note-save'); await b.c.settled();
    const saved = localStorage.getItem(KEY);
    a.click('.opc-note-save'); await a.c.settled();
    check('Reply core ownership · an already sent pill cannot be sent again by a stale native document',
      b.sends.rows.length === 1 && a.sends.rows.length === 0 && !a.state().owner &&
        !b.state().pills[block.id] && localStorage.getItem(KEY) === saved);
  });
  await test('Reply core ownership · a stale same-task pill switch never mixes words', async () => {
    const owner = await wrapper(); resetSnapshot();
    const a = await owner.editor(); a.open();
    await write(a, 'First distinct words. Second distinct words.',
      related('First', 'First distinct words.') + '\n' + related('Second', 'Second distinct words.'));
    choose(a, [0, 1]);
    const blocks = a.pills().filter(p => p.role === 'block'), at = a.events.rows.length;
    const b = await owner.editor(); b.open(); await a.events.at(at);
    b.pick(blocks[0].id); b.input('Newest words in the first pill only.');
    // No await lets the former owner's storage callback run between the edit
    // and this stale switch. Public events still cannot publish that stale view.
    a.pick(blocks[1].id); a.close();
    check('Reply core ownership · a stale same-task switch and Close cannot mix the owner’s two distinct block texts',
      b.pill(blocks[0].id).text === 'Newest words in the first pill only.' &&
      b.pill(blocks[1].id).text === 'Second distinct words.' &&
      b.saved().pills.find(p => p.id === blocks[0].id).text === 'Newest words in the first pill only.' &&
      b.saved().pills.find(p => p.id === blocks[1].id).text === 'Second distinct words.', () => ownershipDetails(a, b));
    a.reopen(); const event = b.events.rows.length;
    a.click('.opc-composer-take-back'); await b.events.at(event); await ownerLost(b);
    a.pick(blocks[1].id);
    check('Reply core ownership · take-back reads each latest block separately rather than importing or merging stale words',
      a.box().value === 'Second distinct words.' &&
      (a.pick(blocks[0].id), a.box().value === 'Newest words in the first pill only.'));
  });
  await test('Reply core Send · reload during unacknowledged Send', async () => {
    const owner = await wrapper(); resetSnapshot();
    const e = await owner.editor(); e.open();
    await write(e, 'Retain these exact Send words.', related('Retained', 'Retain these exact Send words.'));
    const oldAck = e.holdSend();
    e.click('.opc-note-save'); const initial = await e.sends.at(0);
    const pill = e.pills().find(p => p.phase === 'sending'), exact = { id: pill.id, text: pill.text, sendId: pill.sendId, to: JSON.stringify(pill.to) };
    // A new native document loads the durable Sending snapshot. The old document
    // stays alive only to deliver its deliberately late, old-owner callback.
    const next = await owner.editor(); next.open();
    check('Reply core Send · reload during an unacknowledged Send keeps exact words id and destination and starts no second POST',
      next.pill(exact.id).phase === 'failed' && next.pill(exact.id).text === exact.text &&
      next.pill(exact.id).sendId === exact.sendId && JSON.stringify(next.pill(exact.id).to) === exact.to &&
      next.sends.rows.length === 0 && next.writers.rows.length === 0 && next.models.rows.length === 0);
    oldAck({ acknowledged: true, handedOver: true }); await e.c.settled();
    check('Reply core Send · an old document late ACK cannot clear the new owner submission',
      next.pill(exact.id).text === exact.text && next.pill(exact.id).sendId === exact.sendId);
    const acknowledge = next.holdSend();
    next.pick(exact.id); next.click('.opc-note-save'); const retried = await next.sends.at(0);
    next.reopen(); next.click('.dr-add'); next.input('Later words after the reload retry.');
    acknowledge({ acknowledged: true, handedOver: true }); await next.c.settled();
    check('Reply core Send · explicit retained-id retry receives the late ACK and removes only that submission',
      retried.sendId === initial.sendId && retried.text === exact.text && JSON.stringify(retried.to) === JSON.stringify(initial.to) &&
      !next.pill(exact.id) && next.sends.rows.length === 1 &&
      next.pills().some(p => p.text === 'Later words after the reload retry.'));
  });
  return { groupsPrepared: ['R1', 'R2', 'R3', 'R4', 'R5', 'R6'], legacyRetired: true };
};
