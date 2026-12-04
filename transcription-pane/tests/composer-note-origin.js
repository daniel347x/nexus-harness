/* Isolated browser fixture only. Real note/core modules and native localStorage;
 * inert acknowledged saver, no provider, audio, production pane or driver hook. */
(() => {
  'use strict';
  const E = globalThis.opcNoteEditor, c = globalThis.opcComposer.get(), saves = [];
  let key = null, id = null;
  const read = () => {
    const state = c.state(), pill = state.pills[state.shown['note:' + key]];
    const stored = JSON.parse(localStorage.getItem('pane_composer_v1')).snapshot.pills.find(p => p.id === id);
    return { origin: location.origin, open: E.isOpen(), owner: state.owner,
      text: document.querySelector('.opc-note-text')?.value ?? null, base: pill?.meta.base ?? null,
      stored: stored || null, saves };
  };
  async function act(request) {
    switch (request.action) {
      case 'open':
        key = request.key; E.configure({ sheet: request.sheet });
        E.open({ title: 'Independent origin note', key, text: 'original base',
          save: (text, capture) => { saves.push({ text, capture }); return true; } });
        id = c.state().shown['note:' + key]; break;
      case 'type': {
        const box = document.querySelector('.opc-note-text');
        box.value = request.text; box.dispatchEvent(new Event('input', { bubbles: true })); break;
      }
      case 'close': E.close(); break;
      case 'save': document.querySelector('.opc-note-save').click(); await c.settled(); break;
      case 'read': break;
      case 'destroy': E.close(); await c.destroy(); break;
      default: throw new Error('Unknown origin fixture action: ' + request.action);
    }
    return read();
  }
  addEventListener('message', async event => {
    if (event.source !== parent || event.data?.type !== 'composer note origin request') return;
    const reply = { type: 'composer note origin reply', id: event.data.id };
    try { reply.value = await act(event.data); } catch (error) { reply.error = error.stack || error.message; }
    parent.postMessage(reply, event.origin);
  });
  parent.postMessage({ type: 'composer note origin ready' }, '*');
})();
