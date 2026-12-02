/* The one Rounds owner of a conversation view (C6 → C5): its membership is the model's resident rows as round items from
   their C2 facts, its reads the round-reads store the conversation watches, its ledger the shared engine's. The desktop
    viewer and both Programs shells feed it, and nothing else does. Mark all read captures the tap boundary and writes
    through the existing round-reads client, with truthful discovery status and receipt-based late Undo until submitted
     writes settle. Jump, Whole and listening share one display press; only a current successful jump closes the pop-up.
     Listening captures native facts before text awaits and consumes the live ledger through one rounds playlist.
     No DOM, timer, storage or request of its own. */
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
  //   comment=The one Rounds owner of a conversation view (C6): model membership and incremental shared-engine ledger, round-reads client and boundary Mark all read with late Undo (known keys in the tap turn then serial older discovery, completion retained once discovery finishes even after leaving, captured receipts restored and Undo offered until submitted writes settle and through its final close window); one display press for frozen-target jump, Whole, Read Aloud and Play unread, captured native listening facts and one live rounds playlist with a legacy next delegate, current successful pop-up close and requested pop-up row refocus only; desktop viewer and both Programs shells; contiguous outline coverage of one projection and epoch with ordinary fallback and retained progress on failure, certified totals and a Programs row's count; empty indexing or validating pages stay partial and resume at the next existing start or refresh.,
  // ]
  function createConversationRounds({model = null, descriptor = () => null, marks = () => null, host = {}, itemReader = null} = {}) {
    // itemReader is C6's later command inlet; U26 reads nothing through it.
    const facts = new Map();   // rowId → {signature, projection, item}: each resident row projected once per version
    let list = null, dirty = true, cleared = false, watched = null, watchKey = null;
    let orderFacts = null, positions = new Map(), sent = null, seam = null, placeable = true;
    const changed = new Set(), removed = new Map();
    const outlines = new Map(), outlineState = new WeakMap();
    let lastLedger = null, lastLedgerKey = null, operationId = 0, presses = 0;
    const running = new Set(), operationState = new WeakMap();
    let patches = 0, totalKey = null, latestTotal = null, latestReads = false, retainedTotal = null, latestCoverage = null;
    const count = {value: null, partial: true, refreshing: false, unsupported: false,
      sig: undefined, revision: null, counted: null, reads: null, peekAt: null, failedAt: null};
    const off = typeof model?.subscribe === 'function' ? model.subscribe(patch => {
      if (patch.phase !== 'rows' && patch.phase !== 'repaint' && patch.phase !== 'close') return;
      dirty = true; cleared = false; patches++;
      if (patch.phase === 'close') placeable = false;
      // The patch is the change signal. No element comparison discovers a seam.
      for (const id of [...(patch.head || []), ...(patch.tail || []), ...(patch.paint || []), ...(patch.rebound || [])]) changed.add(id);
      for (const row of [...(patch.prepend || []), ...(patch.append || []), ...(patch.upsert || [])])
        changed.add(row.rowId || row.recordRef || row.uuid);
      for (const row of patch.remove || []) {
        if (row.side !== 'head' && row.side !== 'tail') placeable = false;
        removed.set(row.rowId, row.side);
      }
    }) : null;
    function items() {
      const d = descriptor();
      if (!model || !d || cleared) return null;
      if (list && !dirty) return list;
      const {order, rowsById} = model.snapshot(), projection = d.projection.backend + ':' + !!d.projection.history;
      const previous = list, next = [], kept = new Set(), nextPositions = new Map(), stretches = [];
      let usable = !!previous && sent === previous && placeable, oldAt = 0, newAt = 0, priorSeq;
      const bounds = {ascending: true, lowest: Infinity, highest: -Infinity};
      for (const id of order) {
        const record = rowsById.get(id);
        if (!record) continue;
        let known = facts.get(id);
        const revised = !known || known.signature !== record.signature || known.projection !== projection || known.seq !== record.seq;
        if (revised) {
          known = {signature: record.signature, projection, seq: record.seq,
            item: toRoundItem({...project()(record.event, d.projection), seq: record.seq})};
          facts.set(id, known);
        }
        const oldIndex = positions.get(id), touched = changed.has(id);
        if (oldIndex === undefined && !touched || revised && !touched) usable = false;
        if (oldIndex !== undefined && !touched) {
          if (oldIndex < oldAt) usable = false;
          if (oldIndex !== oldAt || next.length !== newAt)
            stretches.push({start: newAt, end: next.length, oldStart: oldAt, oldEnd: oldIndex});
          oldAt = oldIndex + 1; newAt = next.length + 1;
        }
        nextPositions.set(id, next.length);
        const seq = record.seq;
        if (!Number.isSafeInteger(seq) || next.length && !(seq > priorSeq)) bounds.ascending = false;
        if (Number.isSafeInteger(seq)) { bounds.lowest = Math.min(bounds.lowest, seq); bounds.highest = Math.max(bounds.highest, seq); }
        priorSeq = seq;
        kept.add(id);
        const item = known.item;
        // A displayed message's node is the host's, looked up when the engine reads it (after the page mounted it).
        next.push(item.shown ? Object.defineProperty({...item}, 'node', {enumerable: true, configurable: true,
          get: () => host.nodeOf?.(id) || null}) : item);
      }
      if (previous && (oldAt !== previous.length || newAt !== next.length))
        stretches.push({start: newAt, end: next.length, oldStart: oldAt, oldEnd: previous.length});
      // Only edge evictions can be located without inventing an interior removal contract.
      for (const [id, side] of removed) {
        const at = positions.get(id);
        if (at === undefined || kept.has(id)) continue;
        const edge = side === 'head' ? stretches[0] : stretches.at(-1);
        if (!edge || (side === 'head' ? edge.oldStart !== 0 : edge.oldEnd !== previous?.length) ||
          at < edge.oldStart || at >= edge.oldEnd) usable = false;
      }
      for (const id of [...facts.keys()]) if (!kept.has(id)) facts.delete(id);
      seam = usable ? {previous, stretches, head: stretches[0]?.start ?? next.length,
        tail: stretches.length ? next.length - stretches.at(-1).end : 0, bounds} : null;
      orderFacts = bounds; positions = nextPositions;
      changed.clear(); removed.clear(); placeable = true;
      list = next; dirty = false;
      return list;
    }
    function bounds() { return items() === null ? null : orderFacts; }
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
    function outline() {
      const d = descriptor();
      selectTotalKey(d);
      return d ? outlines.get(d.key.join('|')) || null : null;
    }
    function outlineView() { return outline()?.view || null; }
    function remember(o) {
      outlines.delete(o.key); outlines.set(o.key, o);
      while (outlines.size > 8) outlines.delete(outlines.keys().next().value);
      return o;
    }
    function newOutline(key, epoch) {
      const o = {key, epoch, end: 0, items: [], view: null, reading: false, ready: false,
        complete: false, tried: false, failed: false, unsupported: false,
        state: 'reading', completeThrough: 0, error: null};
      outlineState.set(o, {patch: -1, pending: false, restart: false, held: false});
      return remember(o);
    }
    // Both consumers join the same contiguous rows. Only Programs learns an epoch from its first valid page;
    // the viewer already knows its epoch and supplies the changing resident-head target.
    async function walk(o, d, {current, keepGoing, target, learnEpoch = false, notify = false}) {
      const status = outlineState.get(o);
      o.reading = true; o.state = 'reading'; o.complete = false; status.pending = true;
      let grew = false, failed = false, held = false;
      try {
        while (current() && keepGoing() && o.end < target()) {
          const lean = !d.archive && !o.unsupported;
          let page;
          try {
            page = await host.readPage({fromSeq: o.end, ...(o.epoch != null ? {fileEpoch: o.epoch} : {}), lean});
          } catch (error) {
            if (!current()) return false;
            if (lean && error?.code === 400) { o.unsupported = true; o.state = 'unsupported'; continue; }
            throw error;
          }
          if (!current()) return false;
          if (learnEpoch && o.epoch != null && page?.fileEpoch !== o.epoch) {
            status.restart = true;
            throw new Error('The conversation was rewritten');
          }
          if (!host.validPage?.(page, o.epoch)) throw new Error('Invalid conversation outline page');
          if (learnEpoch && o.epoch == null) o.epoch = page.fileEpoch;
          const rows = page.events.filter(e => Number.isSafeInteger(e?.seq) && e.seq >= o.end)
            .sort((a, b) => a.seq - b.seq);
          for (const event of rows) {
            if (event.seq < o.end) continue;  // a repeated position never joins twice
            if (event.seq !== o.end) throw new Error('Missing conversation outline position ' + o.end);
            o.items.push(toRoundItem({...project()(event, d.projection), seq: event.seq}, {outline: true}));
            o.end = event.seq + 1; grew = true;
          }
          if (!rows.length) {
            held = page.rowsAhead === true || page.status === 'indexing' || page.status === 'validating';
            if (!held) o.complete = true;
            break;
          }
          if ((page.rowsAhead ?? page.hasMore) === false) { o.complete = true; break; }
        }
      } catch (error) {
        if (!current()) return false;
        failed = true; o.failed = true; o.error = error;
      } finally {
        status.pending = false;
        if (current()) {
          o.reading = false; o.tried = true; status.patch = patches; status.held = held;
          if (!failed) { o.failed = false; o.error = null; }
          o.ready = o.ready || o.complete || o.end >= target();
          o.state = failed ? 'failed' : o.complete || o.end >= target() ? 'completeThrough' :
            o.unsupported ? 'unsupported' : 'reading';
          if (o.state === 'completeThrough') o.completeThrough = o.end;
          if (grew) o.view = {epoch: o.epoch, end: o.end, items: o.items.slice()};
          if (notify) host.changed?.(grew);
        }
      }
      return !failed && current();
    }
    async function start({background = false} = {}) {
      const d = descriptor(), currentItems = items(), epoch = host.epoch?.();
      selectTotalKey(d);
      if (!model || !d || !currentItems?.length || epoch == null) return;
      const key = d.key.join('|');
      let o = outlines.get(key);
      if (!o || o.epoch !== epoch) o = newOutline(key, epoch);
      else remember(o);
      const status = outlineState.get(o);
      // An abandoned key's held reply cannot touch its public record; a later visit can resume it.
      if (o.reading && !status.pending) o.reading = false;
      if (o.reading || o.complete && (d.archive || status.patch === patches) ||
        background && (o.failed || status.held && status.patch === patches)) return;
      const target = () => host.outlineEnd?.() ?? Infinity;
      if (o.end >= target()) {
        const changed = !o.ready;
        o.ready = true; o.state = 'completeThrough'; o.completeThrough = o.end;
        if (changed) host.changed?.(false);
        return;
      }
      const projection = d.projection.backend + ':' + !!d.projection.history;
      const current = () => {
        const now = descriptor();
        return !!now && now.key.join('|') === key && host.epoch?.() === epoch && outlines.get(key) === o &&
          now.projection.backend + ':' + !!now.projection.history === projection;
      };
      await walk(o, d, {current, keepGoing: () => background || !!host.keepReading?.(), target, notify: true});
    }
    function selectTotalKey(d) {
      const key = d ? d.key.join('|') : null;
      if (key !== totalKey) {
        totalKey = key; latestTotal = null; latestReads = false; retainedTotal = null; latestCoverage = null;
      }
    }
    function viewerComplete() {
      const o = outline();
      // Coverage belongs to the count, not just the outline: an outline can advance between ledger passes.
      // Reference checks certify the last pass without reading items or forcing another regroup.
      return !!o && o.epoch === host.epoch?.() && o.state === 'completeThrough' && !!latestCoverage &&
        !dirty && !cleared && latestCoverage.items === list && latestCoverage.view === o.view &&
        latestCoverage.epoch === o.epoch && latestCoverage.epoch === model.snapshot().epoch;
    }
    function rounds() {
      const d = descriptor(), current = items(), tracker = host.tracker?.();
      selectTotalKey(d);
      if (!d || !current || !tracker) return null;
      const store = reads(), run = model.snapshot();
      if (store && !d.archive) start({background: true});
      const view = outlineView();
      const change = seam; seam = null; sent = current;
      const ledger = tracker.rounds(d.key.join('|'), current, {epoch: run.epoch, end: run.coverage.atEnd && !d.archive,
        history: d.archive, outline: view, tasks: host.tasks?.() || [], reads: store, seam: change, membership: current});
      latestReads = !!store; latestTotal = ledger.total;
      latestCoverage = {items: current, view, epoch: run.epoch};
      if (viewerComplete()) retainedTotal = latestTotal;
      lastLedger = ledger; lastLedgerKey = d.key.join('|');
      for (const op of running) pump(op, ledger);
      return ledger;
    }
    // Only read-key identity survives an epoch or binding renewal. When the boundary has gone, raw reply time
    // is the fallback; a missing time is never evidence that an entry preceded the tap.
    function discoveryKeys(op, ledger) {
      if (!ledger || lastLedgerKey !== op.key) return [];
      const rows = ledger.rounds, at = rows.findIndex(entry => entry.info.readKey === op.witness.boundaryReadKey);
      return (at >= 0 ? rows.slice(0, at + 1) : rows.filter(entry =>
        entry.info.readTime != null && op.witness.boundaryReadTime != null &&
        entry.info.readTime <= op.witness.boundaryReadTime))
        .filter(entry => entry.read === false && typeof entry.info.readKey === 'string' && !op.sent.has(entry.info.readKey))
        .map(entry => entry.info.readKey);
    }
    function updateOffer(op) {
      const state = operationState.get(op);
      if (op.undoing) return;
      const endings = {
        outline: ' · older rounds could not be read; tap again later',
        left: ' · stopped when you left this conversation; tap again there for the rest',
        rejected: ' · ' + op.rejected + ' were not saved; tap again for the rest',
        boundary: ' · the newest round you saw is gone; tap again for the rest',
      };
      const text = 'Marked ' + op.marked + ' read' +
        (op.status === 'running' ? state.discovered ? '' : ' · finding older rounds…' : endings[op.reason] || '') +
        (op.uncertain ? ' (completion uncertain)' : '');
      // Leaving or outline failure stops discovery, not writes already submitted to the marks client's lane.
      const settled = op.status !== 'running' && !op.chunks.some(chunk => chunk.state === 'inFlight');
      if (state.offer) state.offer.say(text, {settled});
      else if (!state.offered && op.chunks.some(chunk => chunk.receipt?.chunks.some(part =>
        part.state === 'confirmed' || part.state === 'uncertain'))) {
        state.offered = true;
        state.offer = host.offerUndo?.(op.button, {text, undo: () => op.undo(), settled}) || null;
      }
    }
    function advance(op, settling = false) {
      const state = operationState.get(op), inFlight = op.chunks.some(chunk => chunk.state === 'inFlight');
      const was = op.status, discovered = state.discovered;
      if (op.status === 'running') {
        const key = descriptor()?.key.join('|'), store = key === op.key ? reads() : null;
        const o = key === op.key ? outline() : null;
        // Discovery can finish before the submitted writes. Remember that fact while this conversation is watched:
        // later leaving, outline failure or boundary removal cannot make already complete discovery partial.
        if (!state.discovered && key === op.key && (!store || store.session() === op.witness.sessionKey) &&
          o?.state === 'completeThrough' && lastLedgerKey === op.key && lastLedger &&
          (typeof op.witness.boundaryReadTime === 'number' ||
            lastLedger.rounds.some(entry => entry.info.readKey === op.witness.boundaryReadKey)) &&
          !discoveryKeys(op, lastLedger).length) state.discovered = true;
        if (state.discovered) {
          if (!inFlight) {
            op.status = op.rejected ? 'stopped' : 'done'; op.reason = op.rejected ? 'rejected' : null;
          }
        } else if (key !== op.key || store && store.session() !== op.witness.sessionKey) {
          op.status = 'stopped'; op.reason = 'left';
        } else if (o?.state === 'failed') {
          op.status = 'stopped'; op.reason = 'outline';
        } else if (!inFlight && lastLedgerKey === op.key && lastLedger &&
          !lastLedger.rounds.some(entry => entry.info.readKey === op.witness.boundaryReadKey) &&
          op.witness.boundaryReadTime == null) {
          op.status = 'stopped'; op.reason = 'boundary';
        }
      }
      if (op.status !== 'running') {
        running.delete(op);
        // An Undo owns its completion barrier, including compensations created by a later receipt.
        if (!inFlight && !op.undoing) state.resolve({marked: op.marked, status: op.status, reason: op.reason});
      }
      if ((was !== op.status || discovered !== state.discovered) && !settling) updateOffer(op);
    }
    function sendChunk(op, store, keys, discovering = false) {
      const state = operationState.get(op);
      if (discovering) state.discovering = true;
      for (const key of keys) op.sent.add(key);
      const chunk = {keys, promise: null, receipt: null, state: 'inFlight'};
      op.chunks.push(chunk);
      // Issue the setter now, not from a promise callback: it captures the watched session synchronously.
      // Register the in-flight chunk first: the client's optimistic notification can synchronously pump the owner.
      const promise = chunk.promise = store.setMany(Object.fromEntries(keys.map(key => [key, true])));
      const settled = () => {
        if (discovering) state.discovering = false;
        advance(op, true);
        // Decide the ending before the first offer: a final known chunk starts with the settled text.
        updateOffer(op);
        pump(op, lastLedger);
      };
      chunk.after = promise.then(receipt => {
        chunk.receipt = receipt;
        const parts = receipt?.chunks || [];
        op.marked += parts.filter(part => part.state === 'confirmed').reduce((n, part) => n + part.keys.length, 0);
        op.uncertain ||= parts.some(part => part.state === 'uncertain');
        op.rejected += receipt ? parts.filter(part => part.state === 'rejected').reduce((n, part) => n + part.keys.length, 0) : keys.length;
        chunk.state = parts.some(part => part.state === 'uncertain') ? 'uncertain' :
          !receipt || parts.some(part => part.state === 'rejected') ? 'rejected' : 'confirmed';
        settled();
        if (op.undoing && parts.some(part => part.state === 'confirmed' || part.state === 'uncertain'))
          return chunk.compensation = store.undo(receipt);
      }, () => {
        chunk.state = 'rejected'; op.rejected += keys.length;
        settled();
      });
    }
    function pump(op, ledger) {
      advance(op);
      if (op.undoing || op.status !== 'running' || operationState.get(op).discovering) return;
      const store = reads();
      if (!store || store.session() !== op.witness.sessionKey) return;
      const keys = discoveryKeys(op, ledger).slice(0, 2000); // marks.js BATCH (not exported).
      if (keys.length) sendChunk(op, store, keys, true);
      advance(op);
    }
    // @beacon[
    //   id=opc-conversation@undoMarkAllRead,
    //   slice_labels=opc-rounds,opc-conversation,
    //   kind=ast,
    //   comment=Stops discovery and restores every confirmed or uncertain receipt to its captured session; late receipts compensate on settlement, and the same Undo promise and operation completion wait for every write-back.,
    // ]
    function undoMarkAllRead(op) {
      if (op.undoPromise) return op.undoPromise;
      const state = operationState.get(op);
      op.undoing = true; op.status = 'stopped'; op.reason = 'undone';
      running.delete(op);
      state.offer?.close();
      for (const chunk of op.chunks) {
        if (!chunk.compensation && chunk.receipt?.chunks.some(part => part.state === 'confirmed' || part.state === 'uncertain'))
          chunk.compensation = state.store.undo(chunk.receipt);
      }
      op.undoPromise = Promise.all(op.chunks.map(chunk => chunk.after))
        .then(() => Promise.all(op.chunks.map(chunk => chunk.compensation))).then(() => undefined);
      op.undoPromise.then(() => state.resolve({marked: op.marked, status: op.status, reason: op.reason}));
      return op.undoPromise;
    }
    // @beacon[
    //   id=opc-conversation@markAllRead,
    //   slice_labels=opc-rounds,opc-conversation,
    //   kind=ast,
    //   comment=Captures the ledger's newest read-key boundary and session at the tap; submits every known unread key synchronously in marks-client batches then discovers older keys serially through that boundary, retains complete discovery while writes settle even after leaving, and offers one inline late Undo with no outline wait.,
    // ]
    function markAllRead({button = null} = {}) {
      const store = reads(), d = descriptor(), ledger = lastLedger;
      if (!store || !d || !ledger || lastLedgerKey !== d.key.join('|')) return null;
      const key = d.key.join('|'), existing = [...running].find(op => op.key === key);
      if (existing) return existing;
      const boundary = ledger.rounds.findLast(entry => typeof entry.info.readKey === 'string');
      if (!boundary) return null;
      const witness = {sessionKey: store.session(), boundaryReadKey: boundary.info.readKey,
        boundaryReadTime: boundary.info.readTime ?? null};
      const keys = ledger.rounds.filter(entry => entry.read === false && typeof entry.info.readKey === 'string')
        .map(entry => entry.info.readKey);
      let resolve;
      const done = new Promise(yes => { resolve = yes; });
      const op = {id: 'u27-op-' + (++operationId), witness, key, chunks: [], sent: new Set(keys),
        status: 'running', reason: null, marked: 0, uncertain: false, rejected: 0, button, done,
        undoing: false, undoPromise: null, undo: () => undoMarkAllRead(op)};
      operationState.set(op, {resolve, discovering: false, discovered: false, store, offer: null, offered: false});
      running.add(op);
      // marks.js BATCH is 2000 and is not exported. Submit ALL known groups in this synchronous tap turn:
      // deferring even a later group would let a watch change drop its keys.
      for (let at = 0; at < keys.length; at += 2000) sendChunk(op, store, keys.slice(at, at + 2000));
      pump(op, ledger);
      return op;
    }
    // Display intent is separate from mark completion; Mark all read neither takes nor cancels a press.
    function press() { return {n: ++presses, key: descriptor()?.key.join('|') ?? null, epoch: host.epoch?.() ?? null}; }
    function isCurrent(p) { return p.n === presses && descriptor()?.key.join('|') === p.key; }
    async function land(frozen, id, p) {
      host.rememberOpened?.(id);
      const landed = await host.show(frozen);
      if (landed === true && isCurrent(p)) host.closePopup();
    }
    // @beacon[
    //   id=opc-conversation@jump,
    //   slice_labels=opc-rounds,opc-conversation,
    //   kind=ast,
    //   comment=Freezes the ledger reply or supplied message row under one display press; the host lands it without marking, and only its still-current successful landing closes the pop-up.,
    // ]
    function jump({id, message = null, item = null}) {
      const p = press(), entry = lastLedger?.rounds.find(entry => entry.id === id);
      const at = message || (id === 'live' ? lastLedger?.live : entry?.info.reply) || item;
      if (!at) return Promise.resolve();
      return land({seq: at.seq, uuid: at.uuid, epoch: p.epoch}, id, p);
    }
    // @beacon[
    //   id=opc-conversation@readWhole,
    //   slice_labels=opc-rounds,opc-conversation,
    //   kind=ast,
    //   comment=Opens the host's existing whole-message reader synchronously from one display press; requested refocus returns only to a connected pop-up row, never to the docked pane.,
    // ]
    function readWhole({item, li = null}) {
      const p = press();
      host.readWhole({item, text: host.wholeText(item, p),
        onClose: ({refocus} = {}) => { if (refocus && host.popup?.() && li?.isConnected) host.focusRow(li); }});
    }
    const openable = entry => typeof entry.info.reply?.uuid === 'string' && /^[A-Za-z0-9_.:-]{1,200}$/.test(entry.info.reply.uuid);
    const listenTarget = reply => ({...reply, kind: 'assistant', part: 'text'});
    // @beacon[
    //   id=opc-conversation@captureListen,
    //   slice_labels=opc-rounds,opc-conversation,
    //   kind=ast,
    //   comment=Captures the page's native identity, item and read keys, context-before, raw time and base spec synchronously; joining awaited words reads no page facts and adds the one live rounds playlist only for a stored text round.,
    // ]
    function captureListen(target) {
      const base = host.specOf(target, ''), key = descriptor()?.key.join('|') ?? null;
      const store = reads(), entry = lastLedgerKey === key ? root.opcSeenLatest?.roundOf?.(lastLedger, {uuid: target.uuid}) : null;
      const time = typeof base.time === 'number' ? base.time : null;
      const native = {key: {backend: base.backend, conversation: base.conversation, message: base.message, part: target.part || 'text'},
        itemKey: entry?.info.reply?.star?.key ?? target.star?.key ?? null, readKey: entry?.info.readKey ?? null,
        contextQuery: base.contextQuery ? {...base.contextQuery, before: base.contextQuery.before ?? base.message} : null, time};
      const id = entry?.id, hasPlaylist = native.key.part === 'text' && !!store && !!entry;
      return text => {
        const spec = {...base, text, native, time};
        if (hasPlaylist) spec.playlist = roundsPlaylist({key, id, native, spec});
        return spec;
      };
    }
    // @beacon[
    //   id=opc-conversation@roundsPlaylist,
    //   slice_labels=opc-rounds,opc-conversation,
    //   kind=ast,
    //   comment=One rounds playlist over live membership and marks with frozen reading identity: prepare captures before text and has no display intent, go marks only the current read key when asked and checks its press before open and landing; lead-ins retain raw time and unread-below facts.,
    // ]
    function roundsPlaylist({key, id, native, spec}) {
      const current = () => {
        if (descriptor()?.key.join('|') !== key || lastLedgerKey !== key) return null;
        const store = reads(), ledger = lastLedger, entry = ledger?.rounds.find(entry => entry.id === id);
        return store && entry ? {store, ledger, entry} : null;
      };
      const nextOf = at => at && root.opcSeenLatest.nextUnread(at.ledger, id, openable);
      return {
        kind: 'rounds',
        state() {
          const at = current(); if (!at) return null;
          const found = nextOf(at), more = Math.max(0, at.ledger.total - (at.entry.read === false ? 1 : 0));
          return {position: null, count: null, previous: false, next: !!found, more,
            upcoming: found ? {backend: native.key.backend, conversation: native.key.conversation,
              message: found.entry.info.reply.uuid, part: 'text'} : null,
            labels: {previous: null, next: more > 0 ? 'Next unread · ' + more + ' more' : 'No more unread', markNext: '✓ Read & next'}};
        },
        async prepare() {
          const found = nextOf(current()); if (!found) return null;
          const reply = listenTarget(found.entry.info.reply), join = captureListen(reply);
          const text = await host.wholeText(reply);
          if (descriptor()?.key.join('|') !== key) return null;
          return join(text);
        },
        async go({direction, mark, open}) {
          if (direction !== 'next') return null;
          const g = press(), at = current();
          if (!at) throw new Error('this round is no longer in the conversation on screen');
          const marked = mark && at.entry.read === false;
          if (marked) void at.store.set(at.entry.info.readKey, true);
          const found = nextOf(at);
          if (!found) return (marked ? '✓ Marked read · ' : '') + 'All read';
          const reply = listenTarget(found.entry.info.reply), join = captureListen(reply);
          const text = await host.wholeText(reply, g);
          if (!isCurrent(g)) return '';
          const next = join(text);
          const notice = [marked && '✓ Marked the last one read',
            found.wrapped && 'No more after this one: going back to the oldest unread'].filter(Boolean).join(' · ');
          if (open(next, notice) && isCurrent(g))
            void land({seq: reply.seq, uuid: reply.uuid, epoch: g.epoch}, found.entry.id, g);
          return '';
        },
        leadIn(next) {
          const nextKey = next.native?.key || {backend: next.backend, conversation: next.conversation,
            message: next.message, part: next.part || 'text'};
          const same = ['backend', 'conversation', 'message', 'part'].every(field => nextKey[field] === native.key[field]) &&
            next.text === spec.text;
          const entry = root.opcSeenLatest?.roundOf?.(lastLedger, {uuid: nextKey.message});
          return {time: next.time, conversation: null, document: null, modifiedAt: null, section: null,
            transition: same ? 'start' : next.time < spec.time ? 'wrapped' : 'next',
            below: entry ? root.opcSeenLatest.unreadBelow(lastLedger, entry.id) : null};
        },
      };
    }
    function readAloudSpec(target, text) { return captureListen(target)(text); }
    // Shared by direct listening and Play unread so each command takes exactly one display press.
    async function listen(target, p) {
      const join = captureListen(target);
      if (typeof target.text === 'string') { host.open(join(target.text)); return; }
      const text = await host.wholeText(target, p);
      if (!isCurrent(p)) return;
      host.open(join(text));
    }
    // @beacon[
    //   id=opc-conversation@readAloud,
    //   slice_labels=opc-rounds,opc-conversation,
    //   kind=ast,
    //   comment=One display press opens exact supplied words synchronously or captures native facts before awaiting whole text; a newer press or conversation suppresses late publication without marking.,
    // ]
    function readAloud(target) { return listen(target, press()); }
    // @beacon[
    //   id=opc-conversation@playUnread,
    //   slice_labels=opc-rounds,opc-conversation,
    //   kind=ast,
    //   comment=Opens the earliest unread openable reply in ledger order under one display press, independent of the shown star filter; no unread reply opens and writes nothing, and late text cannot publish into a newer intent.,
    // ]
    function playUnread() {
      const p = press(), entry = lastLedger?.rounds.find(entry => entry.read === false && openable(entry));
      if (!entry) return false;
      return listen(listenTarget(entry.info.reply), p);
    }
    // Compatibility only: both shapes consume the same live playlist and the same single-key mark command.
    function readAloudNext(target) {
      const spec = readAloudSpec(target, ''), playlist = spec.playlist;
      const id = root.opcSeenLatest?.roundOf?.(lastLedger, {uuid: spec.native.key.message})?.id;
      return {
        state() {
          const s = playlist?.state(); if (!s) return null;
          const entry = lastLedger.rounds.find(entry => entry.id === id);
          return {read: entry.read, next: s.next, upcoming: s.upcoming?.message ?? null, more: s.more,
            below: root.opcSeenLatest.unreadBelow(lastLedger, entry.id)};
        },
        prepare: () => playlist?.prepare() ?? null,
        go: ({markCurrent = false, open} = {}) => playlist?.go({direction: 'next', mark: markCurrent, open}) ?? null,
        leadIn: next => playlist?.leadIn(next) ?? null,
      };
    }
    function total() {
      const d = descriptor();
      selectTotalKey(d);
      if (!d) return {key: null, complete: false, unread: null, reads: false};
      if (!model) return {key: d.key, complete: typeof count.value === 'number' && !count.partial,
        unread: count.value, reads: true};
      const complete = viewerComplete();
      if (complete) retainedTotal = latestTotal;
      return {key: d.key, complete, unread: complete ? latestTotal : retainedTotal, reads: latestReads};
    }
    function due({sig, now = Date.now()} = {}) {
      return !count.refreshing && !count.unsupported && (count.failedAt == null || now - count.failedAt >= 30000) &&
        (count.sig !== sig || count.partial || count.peekAt == null || now - count.peekAt >= 10000);
    }
    async function refresh({sig, activity, epoch = null} = {}) {
      const d = descriptor();
      if (model || !d || count.refreshing || count.unsupported) return;
      const store = marks(), engine = root.opcSeenLatest?.unread;
      if (typeof store?.peek !== 'function' || typeof engine !== 'function') {
        const changed = count.value !== null;
        count.unsupported = true; count.value = null;
        if (changed) host.changed?.();
        return;
      }
      count.refreshing = true;
      const before = count.value;
      try {
        const peek = await store.peek(d.key[0], count.revision);
        count.peekAt = Date.now();
        if (peek?.unsupported) { count.unsupported = true; count.value = null; return; }
        if (!peek) throw new Error('Round reads peek failed');
        if (!peek.unchanged) { count.revision = peek.revision; count.reads = peek; }
        if (!count.reads) throw new Error('Round reads document is unavailable');
        if (count.sig === sig && count.counted === count.revision && !count.partial) return;
        if (!count.reads.marked && Number.isFinite(count.reads.since) && Number.isFinite(activity) && activity < count.reads.since) {
          count.value = 0;
        } else {
          const key = d.key.join('|');
          let o = outlines.get(key);
          if (!o || outlineState.get(o).restart || epoch != null && o.epoch != null && epoch !== o.epoch)
            o = newOutline(key, null);
          else remember(o);
          // Re-read the round under way and settling rows, keeping only the prefix through the last receipt.
          const kept = o.items.findLastIndex(item => item.kind === 'result');
          o.items = o.items.slice(0, kept + 1); o.end = kept >= 0 ? o.items[kept].seq + 1 : 0;
          const current = () => descriptor()?.key.join('|') === key && outlines.get(key) === o;
          const success = await walk(o, d, {current, keepGoing: () => true, target: () => Infinity, learnEpoch: true});
          if (!success) throw o.error || new Error('Conversation outline read failed');
          if (!o.complete) { count.partial = true; count.failedAt = null; return; }
          count.value = engine(o.items, {reads: count.reads});
        }
        count.sig = sig; count.counted = count.revision; count.partial = false; count.failedAt = null;
      } catch (_) {
        // A failed read never replaces a complete count, even if it added outline rows before failing.
        count.failedAt = Date.now();
      } finally {
        count.refreshing = false;
        if (count.value !== before) host.changed?.();
      }
    }
    return Object.freeze({items, bounds, reads, rounds, start, outline, outlineView, outlines, total, due, refresh, markAllRead, jump, readWhole,
      readAloud, playUnread, readAloudSpec, readAloudNext,
      reset() { cleared = true; sent = seam = null; placeable = false; }, dispose() { off?.(); }});
  }

  const api = Object.freeze({createConversationRounds, toRoundItem});
  if (typeof module === 'object' && module.exports) module.exports = api;
  root.opcConversationRounds = api;
})(typeof globalThis !== 'undefined' ? globalThis : this);
