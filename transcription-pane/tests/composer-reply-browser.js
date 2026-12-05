/* Current-owner replacements for Reply groups R1–R6, approved in [ap:C6BUZW].
 * These run after the old page's result, including its failures. They do not
 * suppress an old check or retire a group before the joint-window proof.
 *
 * A blank intermediate document holds the real editor documents. It has no
 * composer: each editor is a separate native document/owner, like a standalone
 * page, rather than a surface borrowing the parent page's composer. Native
 * localStorage and storage events are never replaced.
 */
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
  const check = (name, truth) => {
    checks.push({ name, passed: !!truth });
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
        let currentContext = context, opened, disposed = false;
        const reply = body => new w.Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } });
        w.addEventListener('storage', event => { if (event.key === KEY) events.push(event.newValue); });
        w.addEventListener('error', event => errors.push(event.message));
        w.addEventListener('unhandledrejection', event => errors.push(String(event.reason)));
        w.fetch = (url, init = {}) => {
          const u = new URL(String(url), BASE);
          if (u.pathname === '/api/item-stars/note-context') {
            reads.push(u);
            return Promise.resolve(reply(currentContext));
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
          context(value) { currentContext = value; },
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
        const source = e.shown().id, n = e.writers.rows.length;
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
    for (const passage of ['whole', 'break']) for (const mode of ['short', 'full']) {
      await test(label + ' · Reply core stages · RA&B ' + passage + ' ' + mode, async () => {
        const e = await create(layout); e.open(); e.input('Prefix.\n\n---\n\nSource words.');
        e.click('.opc-note-ras');
        const m = e.models.rows.length, n = e.writers.rows.length;
        e.click('.opc-reply-rab-' + passage + '-' + mode);
        const refine = await e.models.at(m);
        const text = passage === 'break' ? 'Source words.' : 'Prefix.\n\n---\n\nSource words.';
        check(label + ' · Reply core stages · RA&B ' + passage + ' ' + mode + ' uses its actual passage before one writer',
          JSON.stringify(refine.body).includes(text.replaceAll('\n', '\\n')) &&
          e.writers.rows.length === n && e.sends.rows.length === 0);
        refine.answer(text);
        const writer = await e.writers.at(n);
        const source = 'Prefix.\n\n---\n\nSource words.';
        check(label + ' · Reply core stages · Short, Full and every RA&B choice use their actual stage with no redundant completed cleanup · ' + passage + ' ' + mode,
          e.models.rows.length === m + 1 && e.writers.rows.length === n + 1 &&
          JSON.stringify({ system: writer.body.system, user: writer.body.user }) ===
          JSON.stringify(e.w.opcReply.blocksRequest(TURN, context, source, mode)));
        writer.answer(related('Current topic', source) + '\n' + MARK + '\n### Another topic');
        await e.c.settled();
        const pickerReachable = reachable(e, e.q('.opc-note-picker-cancel')) && reachable(e, e.q('.opc-note-block input'));
        choose(e, [0]);
        check(label + ' · Reply core stages · the current controls and picker are visible and reachable at each stage · ' + passage + ' ' + mode,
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
  }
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
      b.saved().pills.find(p => p.id === id).text === 'Newer owner words.');
    const eventsB = b.events.rows.length;
    a.click('.opc-composer-take-back'); await b.events.at(eventsB);
    check('Reply core ownership · explicit take-back reads the latest words without merging or importing',
      a.state().owner && !b.state().owner && a.box().value === 'Newer owner words.' && a.shown().id === id);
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
    b.open(); b.click('.opc-composer-take-back'); await a.events.at(at);
    b.input('Latest words in the other direction.'); a.input('Late write in the first document.');
    check('Reply core ownership · both native storage-event directions reject the former owner late write after take-back',
      !a.state().owner && b.state().owner && b.box().value === 'Latest words in the other direction.' &&
      !b.saved().pills.some(p => p.text === 'Late write in the first document.'));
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
  return { groupsPrepared: ['R1', 'R2', 'R3', 'R4', 'R5', 'R6'], legacyRetired: false };
};
