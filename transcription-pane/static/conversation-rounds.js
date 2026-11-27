/* The one Rounds owner of a conversation view (C6 → C5): its membership is the model's resident rows as round items from
   their C2 facts, its reads the round-reads store the conversation watches, its ledger the shared engine's. The desktop
   viewer and both Programs shells feed it, and nothing else does. Pure: no DOM, timer, storage or request of its own. */
(function (root) {
  'use strict';
  // The row projection, read lazily: the browser's loaded conversation-row.js, else the module beside this file.
  const project = () => root.opcConversationRow?.projectEvent || (typeof require === 'function' ? require('./conversation-row.js').projectEvent : null);

  // @beacon[
  //   id=opc-conversation@toRoundItem,
  //   slice_labels=opc-rounds,opc-conversation,
  //   kind=ast,
  //   comment=One projected row as the rounds read it: C2 facts (semanticKind, hasProse, keys, star), never a DOM node; a mounted node rides along only for geometry.,
  // ]
  function toRoundItem(row, {node = null, outline = false} = {}) {
    const r = row.round;
    return {seq: row.seq, rowId: row.rowId, uuid: r.uuid, kind: r.kind, time: r.time,
      semanticKind: row.semanticKind, hasProse: row.prose?.hasProse === true,
      text: r.text, ...(r.end !== undefined ? {end: r.end} : outline && r.text.length >= 2000 ? {end: null} : {}),
      partial: r.partial, calls: r.calls, receipt: r.receipt, turnEnd: r.turnEnd, runId: r.runId, star: r.star, keys: r.keys,
      ...(r.isMeta === true ? {isMeta: true} : {}), ...(typeof r.originKind === 'string' ? {originKind: r.originKind} : {}),
      node: r.content && node || null, shown: r.content};
  }

  // @beacon[
  //   id=opc-conversation@createConversationRounds,
  //   slice_labels=opc-rounds,opc-conversation,
  //   kind=ast,
  //   comment=The one Rounds owner of a conversation view (C6): the model's resident rows as round items from facts, the round-reads store it watches, the shared engine's ledger over them; desktop viewer and both Programs shells.,
  // ]
  function createConversationRounds({model = null, descriptor = () => null, marks = () => null, host = {}, itemReader = null} = {}) {
    // itemReader is C6's later command inlet; U26 reads nothing through it.
    const facts = new Map();   // rowId → {signature, projection, item}: each resident row projected once per version
    let list = null, dirty = true, cleared = false, watched = null, watchKey = null;
    const off = typeof model?.subscribe === 'function' ? model.subscribe(patch => {
      if (patch.phase === 'rows' || patch.phase === 'repaint' || patch.phase === 'close') { dirty = true; cleared = false; }
    }) : null;
    function items() {
      const d = descriptor();
      if (!model || !d || cleared) return null;
      if (list && !dirty) return list;
      const {order, rowsById} = model.snapshot(), projection = d.projection.backend + ':' + !!d.projection.history;
      const next = [], kept = new Set();
      for (const id of order) {
        const record = rowsById.get(id);
        if (!record) continue;
        let known = facts.get(id);
        if (!known || known.signature !== record.signature || known.projection !== projection) {
          known = {signature: record.signature, projection, item: toRoundItem({...project()(record.event, d.projection), seq: record.seq})};
          facts.set(id, known);
        }
        kept.add(id);
        const item = known.item;
        // A displayed message's node is the host's, looked up when the engine reads it (after the page mounted it).
        next.push(item.shown ? Object.defineProperty({...item}, 'node', {enumerable: true, configurable: true,
          get: () => host.nodeOf?.(id) || null}) : item);
      }
      for (const id of [...facts.keys()]) if (!kept.has(id)) facts.delete(id);
      list = next; dirty = false;
      return list;
    }
    function reads() {
      const store = marks(), d = descriptor();
      if (!store) return null;
      const current = d?.manager ? items() : null;
      // The first stamped key is found once per membership array, so a repeated pass reads no item here either.
      if (current !== watched) { watched = current; watchKey = (current || []).find(item => typeof item.star?.key === 'string')?.star.key || null; }
      const key = current ? watchKey : null;
      store.watch(key || null);
      return key && !store.gone?.() && (store.available || store.status?.() === 'unavailable') ? store : null;
    }
    function outlineView() { return null; }   // P44: the current key's outline view
    function rounds() {
      const d = descriptor(), current = items(), tracker = host.tracker?.();
      if (!d || !current || !tracker) return null;
      const store = reads(), run = model.snapshot();
      return tracker.rounds(d.key.join('|'), current, {epoch: run.epoch, end: run.coverage.atEnd && !d.archive,
        history: d.archive, outline: outlineView(), tasks: host.tasks?.() || [], reads: store});
    }
    return Object.freeze({items, reads, rounds, reset() { cleared = true; }, dispose() { off?.(); }});
  }

  const api = Object.freeze({createConversationRounds, toRoundItem});
  if (typeof module === 'object' && module.exports) module.exports = api;
  root.opcConversationRounds = api;
})(typeof globalThis !== 'undefined' ? globalThis : this);
