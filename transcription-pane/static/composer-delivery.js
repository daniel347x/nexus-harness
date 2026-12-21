/* The one phone and desktop Send adapter. The pill owns its words, its captured destination and its retained send
 * id; a Send is one POST to the pane server's /api/send, whose 200 reply is the acknowledgement. No retry, no
 * receipt loop, no browser Send journal, no duplicate text store, no guessed engine: the engine is the target's
 * own explicit backend/engine field, carried as it was captured.
 */
(function(root) {
  'use strict';
  // The engine is a fact the captured target states, never a guess from an id's shape.
  const engineOf = target => {
    if (!target || typeof target !== 'object') return null;
    const stated = typeof target.backend === 'string' && target.backend ? target.backend
      : typeof target.engine === 'string' && target.engine ? target.engine : null;
    return stated ? stated : null;
  };
  // The exact body /api/send takes. `original` is the pill's own text, `submitted` the same words as they are
  // submitted (trimmed), and the last two are facts the page records at capture — null when it recorded none,
  // never an invented value.
  function sendBody(context) {
    if (!context || typeof context !== 'object') throw new Error('A Send needs its captured pill; words stay.');
    const target = context.to;
    if (!engineOf(target)) throw new Error('The captured target names no engine; words stay.');
    if (typeof context.sendId !== 'string' || !context.sendId) throw new Error('A Send needs its retained send id; words stay.');
    if (typeof context.text !== 'string') throw new Error('A Send needs the text it carries; words stay.');
    const body = {
      target: { ...target },
      messageUuid: context.sendId,
      original: context.text,
      submitted: context.text.trim(),
      reply_segments: Array.isArray(context.replySegments) ? context.replySegments : null,
      delivery: typeof context.delivery === 'string' ? context.delivery : null,
    };
    const emergency = typeof context.emergency === 'boolean' ? context.emergency : context.to?.emergency;
    if (typeof emergency === 'boolean') body.emergency = emergency;
    return Object.freeze(body);
  }
  // @beacon[
  //   id=opc-pane@createComposerDelivery,
  //   slice_labels=opc-pane,opc-composer,opc-away,opc-app-surface,
  //   kind=ast,
  //   comment=Phone and desktop delivery for one captured pill and retained send id: one POST /api/send with captured target, original/submitted words, reply segments, native delivery and explicit emergency choice when recorded. The pill's signal and existing acknowledgement boundary stay unchanged; no retry, polling, second store or guessed engine.,
  // ]
  function create(host = {}) {
    const fetcher = typeof host.fetch === 'function' ? host.fetch : (url, options) => root.fetch(url, options);
    async function send(context) {
      const body = sendBody(context);
      const options = { method: 'POST', cache: 'no-store', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
      if (context.signal) options.signal = context.signal;
      const response = await fetcher('/api/send', options);
      let data = null;
      try { data = await response.json(); }
      catch (error) {
        throw new Error('The pane server answered HTTP ' + response.status + ' without readable JSON; the words stay.');
      }
      if (!response.ok) throw new Error((data && (data.error || data.message)) || 'Send failed: HTTP ' + response.status);
      if (root.document) root.OCAwayMode?.receivedSend(root.document, data);
      return Object.freeze({ acknowledged: true, sendId: context.sendId, reply: data });
    }
    return Object.freeze({ send, sendBody });
  }
  root.opcComposerDelivery = Object.freeze({ create, sendBody });
  if (typeof module === 'object' && module.exports) module.exports = root.opcComposerDelivery;
})(typeof globalThis !== 'undefined' ? globalThis : this);
