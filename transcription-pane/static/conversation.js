/* The resident conversation run. The host supplies geometry and transport, not row state. */
(function (root) {
  'use strict';
  const DEFAULT_LIMITS = Object.freeze({pageRows:100, pageBytes:8 * 1024 * 1024,
    maxWindowBytes:16 * 1024 * 1024, maxResidentRows:null, checkpoints:256});
  const HELD_LIMIT = 'history view limit while text/focus is held; release selection then reload, last view retained';
  const ref = value => typeof value === 'string' && /^[A-Za-z0-9_-]{1,256}$/.test(value);
  const bytes = text => 2 * new TextEncoder().encode(text).length;
  const position = event => Number.isSafeInteger(event.seq) ? event.seq : null;
  const cursorKey = cursor => typeof cursor === 'object' ? JSON.stringify(cursor) : cursor;
  const yieldTurn = () => new Promise(resolve => root.setTimeout(resolve, 0));
  const now = () => Date.now();
  let nextModelId = 0;

  // @beacon[
  //   id=opc-conversation@createConversation,
  //   slice_labels=opc-conversation,opc-pane,
  //   kind=ast,
  //   comment=Owns one contiguous resident run with exact row and item lookup, accounted payloads, page checkpoints, one publishing job, model-scoped navigation intents and the one in-place binding renewal. First, Latest and Show extend the same run. Geometry and wire decoding stay outside.,
  // ]
  function createConversation({reader, limits:overrides, clock = {now}, schedule = yieldTurn, anchorHost = {}}) {
    const limits = Object.freeze({...DEFAULT_LIMITS, ...overrides});
    const modelId = ++nextModelId;
    const rowsById = new Map(), aliases = new Map(), identities = new Map(), items = new Map(), order = [], pages = [];
    const listeners = new Set();
    let version = 0, bindingRevision = 0, navSeq = 0, binding = null, viewId = null, epoch = null, job = null;
    let used = 0, heldBytes = 0, pageAt = -1, next = null, delta = null, indexingContinuation = null;
    let rowsAhead = null, dropped = false, tailEvicted = false, startKnown = false, earlierEvicted = false, newestKnown = null;
    let follow = Object.freeze({on:true, paused:false, selection:false});
    let observation = null, lastError = null, status = 'closed', reading = null;
    let renewalWork = null, renewalSeq = 0;

    const lookupRow = id => rowsById.get(id) || rowsById.get(aliases.get(id));
    function lookupItem(key) {
      let first;
      for (const id of items.get(key) || []) {
        const row = rowsById.get(id);
        if (!first || (row.seq ?? Infinity) < (first.seq ?? Infinity)) first = row;
      }
      return first;
    }
    const navigationWitness = () => Object.freeze({modelId, navSeq});
    const beginNavigation = () => { navSeq++; return navigationWitness(); };
    const isCurrentNavigation = intent => intent?.modelId === modelId && intent.navSeq === navSeq;
    const subscribe = listener => { listeners.add(listener); return () => listeners.delete(listener); };
    function coverage() {
      const lo = rowsById.get(order[0])?.seq ?? null, hi = rowsById.get(order.at(-1))?.seq ?? null;
      const atStart = lo === 0 || (lo === null && startKnown && !earlierEvicted);
      return {lo, hi, atStart, atEnd:!tailEvicted && newestKnown === false,
        earlierKnown:lo > 0 || earlierEvicted, newerKnown:tailEvicted || dropped || newestKnown === true};
    }
    function accounting() { return {residentBytes:used, heldBytes, residentRows:order.length}; }
    function renewalSnapshot() {
      const work = renewalWork;
      return work ? Object.freeze({oldBinding:work.oldBinding, desiredCoverage:work.desired,
        checkedCoverage:work.checked, lastError:work.lastError}) : null;
    }
    function snapshot() {
      // These are the owner's live collections; consumers must only read them.
      return {modelId, viewId, version, bindingRevision, binding, rowsById, order, pages, pageAt, aliases, identities,
        next, delta, indexingContinuation, rowsAhead, dropped, tailEvicted, epoch, limits, coverage:coverage(),
        accounting:accounting(), follow, reading, observation, status, lastError, loading:!!job, loadingMode:job?.mode ?? null,
        renewal:renewalSnapshot()};
    }
    function publish(detail = {}) {
      const patch = {modelId, viewId, version:++version, bindingRevision, prepend:[], append:[], upsert:[], remove:[],
        aliases:[], coverage:coverage(), accounting:accounting(), follow, observation, status, ...detail};
      for (const listener of listeners) listener(patch);
    }
    function setFollow(on, paused = false, selection = false) {
      follow = Object.freeze({on:!!on, paused:!!paused, selection:!!selection});
    }
    function rememberReading(point) { reading = point; }
    function invalidate() {
      bindingRevision++;
      navSeq++;
      const previous = job;
      job = null;
      previous?.controller.abort();
      previous?.finish();
    }
    function clearContinuations() {
      epoch = next = delta = indexingContinuation = null;
      pages.length = 0;
      pageAt = -1;
      lastError = null;
    }
    function close() {
      cancelRenewal();
      invalidate();
      const previousView = viewId, remove = order.map(rowId => ({rowId, reason:'close'}));
      rowsById.clear(); aliases.clear(); identities.clear(); items.clear(); order.length = 0;
      clearContinuations();
      binding = viewId = rowsAhead = newestKnown = observation = reading = null;
      tailEvicted = dropped = startKnown = earlierEvicted = false;
      used = heldBytes = 0;
      status = 'closed';
      publish({phase:'close', viewId:previousView, remove});
    }
    function replaceBinding(value) {
      cancelRenewal();
      invalidate();
      clearContinuations();
      binding = Object.freeze({...value});
      status = order.length ? 'ready' : 'loading';
    }
    function open({at = 'latest', binding: value, viewId: identity, navIntent} = {}) {
      cancelRenewal();
      if (binding) close();
      replaceBinding(value);
      viewId = identity ?? binding.viewId ?? binding.sessionKey ?? binding.sessionRef ?? null;
      epoch = binding.fileEpoch ?? binding.epoch ?? null;
      return readPage(typeof at === 'number' ? {fromSeq:at} : at === 'first' ? {fromSeq:0} : typeof at === 'object' ? at : null,
        'initial', null, {navIntent});
    }
    function taskGeneration(event) {
      return event.kind === 'task' && Number.isSafeInteger(event.generation) && event.generation >= 1 ? event.generation : null;
    }
    function identityIn(event, scopeRef) {
      if (typeof event.uuid !== 'string' || !event.uuid) return null;
      const identity = [event.scope ?? scopeRef, event.uuid];
      // Native task IDs are generation local; replayed prose UUIDs are not.
      const generation = taskGeneration(event);
      if (generation !== null) identity.push(generation);
      return JSON.stringify(identity);
    }
    function eventIdentity(event) { return identityIn(event, binding?.scopeRef); }
    function names(event) {
      // The host stamps rowId with the native task UUID, which can recur in another generation.
      // Keep that stamp on the event, but never index it as a canonical key or bare alias.
      const sharedStamp = taskGeneration(event) !== null && typeof event.uuid === 'string' && event.uuid.startsWith('task:') ? event.uuid : null;
      const usable = id => typeof id === 'string' && id && id !== sharedStamp;
      return {own:[event.rowId, event.recordRef].filter(usable),
        alternate:Array.isArray(event.aliases) ? event.aliases.filter(usable) : []};
    }
    function itemKeys(event) {
      return [event.item?.key, event.star?.key, ...(event.calls || []).map(call => call.item?.key || call.star?.key)].filter(Boolean);
    }
    function unindex(row) {
      for (const id of row.aliases) if (aliases.get(id) === row.key) aliases.delete(id);
      for (const key of row.items) {
        const carriers = items.get(key);
        if (!carriers) continue;
        carriers.delete(row.key);
        if (!carriers.size) items.delete(key);
      }
      if (row.identity && identities.get(row.identity) === row.key) identities.delete(row.identity);
    }
    function index(row) {
      for (const id of row.aliases) {
        // An alternate name can remain a lookup hint, but it cannot shadow an exact name.
        if (id !== row.key && (row.ownNames.includes(id) || !lookupRow(id)?.ownNames.includes(id)))
          aliases.set(id, row.key);
      }
      for (const key of row.items) {
        if (!items.has(key)) items.set(key, new Set());
        items.get(key).add(row.key);
      }
      if (row.identity) identities.set(row.identity, row.key);
    }
    function validate(event) {
      if (!event || !ref(event.recordRef ?? event.rowId) || !Array.isArray(event.calls || [])) throw new Error('invalid event identity schema');
      const calls = event.calls || [];
      if (calls.some((call, i) => !call || !ref(call.callRef) || !Number.isSafeInteger(call.block) || call.block < 0 ||
        typeof call.id !== 'string' || calls.findIndex(other => other?.id === call.id && other?.block === call.block) !== i))
        throw new Error('invalid call witness identity schema');
      const thinking = Array.isArray(event.thinking) ? event.thinking : [];
      if (thinking.some((block, i) => !block || !Number.isSafeInteger(block.blockIndex) || block.blockIndex < 0 ||
        thinking.findIndex(other => other?.blockIndex === block.blockIndex) !== i)) throw new Error('invalid thinking summary identity schema');
    }
    function placeNew(fresh, mode) {
      if (!fresh.length || fresh.some(row => row.seq === null) ||
        (order.length && (rowsById.get(order[0]).seq === null || rowsById.get(order.at(-1)).seq === null)))
        return mode === 'older' ? {head:fresh, tail:[], missed:false} : {head:[], tail:fresh, missed:false};
      const bySeq = new Map(fresh.map(row => [row.seq, row])), head = [], tail = [];
      let lo = order.length ? rowsById.get(order[0]).seq : Math.min(...bySeq.keys()), hi = order.length ? rowsById.get(order.at(-1)).seq : lo - 1;
      while (bySeq.has(hi + 1)) tail.push(bySeq.get(++hi));
      while (bySeq.has(lo - 1)) head.push(bySeq.get(--lo));
      return {head:head.reverse(), tail, missed:fresh.some(row => row.seq > hi)};
    }
    function trim({head, tail, planned, saved, destination, bytes: total, grew}) {
      let lo = 0, hi = head.length + order.length + tail.length - 1, paused = false;
      const remove = [], removed = new Set();
      const rowAt = i => i < head.length ? head[i] : i < head.length + order.length ?
        (planned.get(order[i - head.length]) || rowsById.get(order[i - head.length])) : tail[i - head.length - order.length];
      const protects = (row, side) => {
        if (row.key === (destination?.rowId ?? destination?.key)) return true;
        if (follow.on && !paused)
          return side === 'head' ? !!anchorHost.selected?.(row.key) : grew !== 'older' || !!anchorHost.protected?.(row.key);
        return (!destination && row.key === (saved?.rowId ?? saved?.key)) || !!anchorHost.protected?.(row.key);
      };
      while (total > limits.maxWindowBytes || (limits.maxResidentRows !== null && hi - lo + 1 > limits.maxResidentRows)) {
        const first = rowAt(lo), last = rowAt(hi);
        const sides = destination?.edge === 'head' || (destination?.edge !== 'tail' && grew === 'older') ?
          ['tail','head'] : ['head','tail'];
        let side = sides.find(end => !protects(end === 'head' ? first : last, end));
        if (!side && follow.on && anchorHost.selected?.(first.key)) {
          paused = true;
          side = sides.find(end => !protects(end === 'head' ? first : last, end));
        }
        if (!side) throw new Error(HELD_LIMIT);
        const row = side === 'head' ? rowAt(lo++) : rowAt(hi--);
        total -= row.size;
        remove.push({rowId:row.key, reason:'bound', side});
        removed.add(row.key);
      }
      return {remove, removed, paused};
    }

    // @beacon[
    //   id=opc-conversation@reconcileRun,
    //   slice_labels=opc-conversation,opc-pane,
    //   kind=ast,
    //   comment=Plans row identities and replacements before committing contiguous ends and byte charges. Alternate names cannot merge split History turns and reused native task stamps stay generation qualified; an own name that resolves to two residents is refused before any commit. A current navigation can anchor eviction toward its destination; otherwise a remembered reading point backs up missing geometry. Deferred paint stays charged; replacements cannot insert off-window rows.,
    // ]
    function reconcile(events, mode, atEpoch = epoch, {checkpoint = null, cursor = null, replacements = [], summaries = [], navIntent, readingAnchor, destination, beforePublish, result, startedAt} = {}) {
      const saved = readingAnchor ?? anchorHost.capture?.();
      const planned = new Map(), stagedOwnNames = new Map(), stagedIdentities = new Map(), fresh = new Map();
      const rebound = new Set(), aliasesChanged = [];
      function find(event, {own, alternate} = names(event), identity = eventIdentity(event)) {
        // Two residents answering to one own name are a crossed identity: refuse before any commit.
        const hits = [];
        for (const id of own) {
          const row = stagedOwnNames.get(id) || lookupRow(id);
          if (row?.ownNames.includes(id) && !hits.includes(row)) hits.push(row);
        }
        if (hits.length > 1) throw Object.assign(new Error('conflicting event identity; reload/reselect'), {code:409});
        if (hits.length === 1) return hits[0];
        for (const id of alternate) {
          const row = stagedOwnNames.get(id) || lookupRow(id);
          if (row?.ownNames.includes(id)) return row;
        }
        return stagedIdentities.get(identity) || rowsById.get(identities.get(identity));
      }
      function stage(event, only) {
        const eventNames = names(event), incoming = eventIdentity(event);
        const found = find(event, eventNames, incoming);
        if (only && !found) return;
        validate(event);
        const key = found?.key ?? eventNames.own[0];
        const old = rowsById.get(key), prior = planned.get(key) || fresh.get(key) || old;
        const identity = incoming || prior?.identity || null;
        const collision = stagedIdentities.get(identity) || rowsById.get(identities.get(identity));
        if (identity && collision && collision.key !== key) throw Object.assign(new Error('conflicting event identity; reload/reselect'), {code:409});
        const signature = JSON.stringify(event), same = signature === prior?.signature;
        const held = !!old && (same ? !!prior.deferred : !!anchorHost.defer?.(key, event));
        const size = same ? prior.bodyBytes : bytes(signature);
        const holding = held ? old.heldBytes || old.bodyBytes : 0;
        const row = {key, event, rendered:held ? old.rendered : event, renderedEpoch:held ? old.renderedEpoch : atEpoch,
          signature, identity, seq:prior?.seq ?? position(event), time:event.time,
          from:prior ? prior.from : cursor,
          page:prior?.page || checkpoint,
          ownNames:[...new Set([...(prior?.ownNames || []), ...eventNames.own])],
          aliases:[...new Set([...(prior?.aliases || []), ...eventNames.own, ...eventNames.alternate])], items:itemKeys(event),
          deferred:held ? {event, epoch:atEpoch} : null, bodyBytes:size, heldBytes:holding, size:size + holding,
          paint:!old || (signature !== old.signature && !held) || (!!old.deferred && !held)};
        if (held) {
          let protectedBytes = 0;
          for (const other of rowsById.values()) if (other !== old && anchorHost.protected?.(other.key))
            protectedBytes += (planned.get(other.key) || other).size;
          if (row.size + protectedBytes > limits.maxWindowBytes) throw new Error(HELD_LIMIT);
        }
        for (const id of row.ownNames) stagedOwnNames.set(id, row);
        if (identity) stagedIdentities.set(identity, row);
        (old ? planned : fresh).set(key, row);
        if (old) rebound.add(key);
      }
      for (const event of events) stage(event, mode === 'summary');
      for (const event of replacements) stage(event, true);
      for (const summary of summaries) {
        if (!summary || typeof summary !== 'object') { anchorHost.warn?.('summary update'); continue; }
        if (Array.isArray(summary.calls)) { stage(summary, true); continue; }
        const found = find(summary), row = found && (planned.get(found.key) || fresh.get(found.key) || found);
        if (!row?.event.calls?.some(call => call.id === summary.id && call.block === summary.block)) continue;
        const event = JSON.parse(row.signature), entry = event.calls.find(call => call.id === summary.id && call.block === summary.block);
        anchorHost.callStatus?.(summary.status);
        entry.status = summary.status;
        const count = summary.outputBytes;
        entry.outputBytes = Number.isSafeInteger(count) && count >= 0 ? count : null;
        if (count != null && entry.outputBytes === null) anchorHost.warn?.('outputBytes');
        for (const name of ['previewData','inputBytes','time','resultTime']) if (Object.hasOwn(summary, name)) entry[name] = summary[name];
        stage(event, true);
      }
      const {head, tail, missed} = placeNew([...fresh.values()], mode);
      const total = used + [...head, ...tail].reduce((sum, row) => sum + row.size, 0) +
        [...planned.values()].reduce((sum, row) => sum + row.size - rowsById.get(row.key).size, 0);
      const {remove, removed, paused} = trim({head, tail, planned, saved:saved ?? reading,
        destination:destination?.([...head, ...tail]) ?? readingAnchor,
        bytes:total, grew:head.length && !tail.length ? 'older' : 'newer'});
      const entering = [...head, ...tail].filter(row => !removed.has(row.key));
      const keptHead = head.filter(row => !removed.has(row.key)), keptTail = tail.filter(row => !removed.has(row.key));
      const upsert = [], paint = [];
      if (paused) setFollow(false, true, true);
      for (const {rowId, side} of remove) {
        const row = rowsById.get(rowId);
        if (row) {
          unindex(row); rowsById.delete(rowId); used -= row.size; heldBytes -= row.heldBytes;
        }
        if (side === 'head') earlierEvicted = true;
        else tailEvicted = true;
      }
      if (removed.size) {
        while (removed.has(order[0])) order.shift();
        while (removed.has(order.at(-1))) order.pop();
      }
      for (const row of [...planned.values(), ...entering]) {
        if (removed.has(row.key)) continue;
        const old = rowsById.get(row.key);
        if (old) {
          unindex(old); used -= old.size; heldBytes -= old.heldBytes;
          if (old.signature !== row.signature) upsert.push(row.event);
        }
        if (row.paint && old) paint.push(row.key);
        if (old) Object.assign(old, row);
        else rowsById.set(row.key, row);
        index(row); used += row.size; heldBytes += row.heldBytes;
        for (const alias of row.aliases) if (alias !== row.key) aliasesChanged.push({alias, rowId:row.key});
      }
      for (let i = keptHead.length - 1; i >= 0; i--) order.unshift(keptHead[i].key);
      for (const row of keptTail) order.push(row.key);
      dropped = missed || remove.some(row => row.side === 'tail');
      if (dropped) reachUnloadedTail(cursor);
      beforePublish?.();
      publish({phase:'rows', mode, epoch:atEpoch, navIntent, prepend:keptHead.map(row => row.event),
        append:keptTail.map(row => row.event), upsert, remove:remove.filter(row => !fresh.has(row.rowId)),
        aliases:aliasesChanged.filter(({alias, rowId}) => aliases.get(alias) === rowId),
        anchorAction:saved == null ? undefined : {type:'restore', anchor:saved}, rebound:[...rebound], paint,
        head:keptHead.map(row => row.key), tail:keptTail.map(row => row.key), result, startedAt});
      return entering.length;
    }
    function reachUnloadedTail(cursor) {
      const end = rowsById.get(order.at(-1));
      const page = end?.page;
      // At a complete checkpoint use its forward continuation. Inside a page,
      // replay its witness if available, otherwise request the next position.
      next = (end?.seq != null && page?.hi === end.seq ? page.next : end?.from) ??
        (epoch && end?.seq != null ? {fromSeq:end.seq + 1} : cursor ?? next);
      rowsAhead = true;
      indexingContinuation = null;
    }
    function flushRepaints() {
      const saved = anchorHost.capture?.(), paint = [];
      for (const row of rowsById.values()) {
        if (!row.deferred || anchorHost.defer?.(row.key, row.event)) continue;
        used -= row.heldBytes; heldBytes -= row.heldBytes;
        row.renderedEpoch = row.deferred.epoch;
        row.size = row.bodyBytes; row.heldBytes = 0; row.deferred = null; row.rendered = row.event; paint.push(row.key);
      }
      if (paint.length) publish({phase:'repaint', paint, epoch, anchorAction:{type:'restore', anchor:saved}});
    }

    function desiredCoverage() {
      const firstKey = order[0] ?? null, lastKey = order.length ? order.at(-1) : null;
      return {lo:firstKey == null ? null : rowsById.get(firstKey)?.seq ?? null,
        hi:lastKey == null ? null : rowsById.get(lastKey)?.seq ?? null,
        rows:order.length, firstKey, lastKey};
    }
    function settleRenewal(work) {
      const resolve = work.resolve;
      work.resolve = null;
      resolve?.();
    }
    function cancelRenewal() {
      const work = renewalWork;
      if (!work) return;
      renewalWork = null;
      work.attemptId++;
      work.running = false;
      work.controller?.abort();
      settleRenewal(work);
    }
    function failRenewal(work, attempt, error) {
      if (renewalWork !== work || work.attemptId !== attempt) return;
      // A failed attempt stays visible with its last error; it never touches the model's own error.
      work.lastError = error instanceof Error ? error : new Error(String(error));
      work.running = false;
      publish({phase:'renewal', mode:'renewal', renewal:renewalSnapshot()});
      settleRenewal(work);
    }
    function startAttempt(work) {
      const attempt = ++renewalSeq;
      work.attemptId = attempt;
      work.running = true;
      work.checked = null;
      work.desired = desiredCoverage();
      work.controller = new AbortController();
      work.promise = new Promise(resolve => { work.resolve = resolve; });
      publish({phase:'renewal', mode:'renewal', renewal:renewalSnapshot()});
      void runRenewal(work, attempt);
    }
    function restartRenewal(work) {
      const settle = work.resolve;
      work.attemptId++;
      work.controller?.abort();
      startAttempt(work);
      // A joiner of the superseded attempt waits for its replacement.
      settle?.(work.promise);
    }

    // @beacon[
    //   id=opc-conversation@resync,
    //   slice_labels=opc-conversation,opc-pane,
    //   kind=ast,
    //   comment=Renews the current binding inside the same model through the reader's exact binding route and stable row identities. A resident is located by its own names; then its aliases; then its generation-qualified identity (scope + uuid + task generation; the identity reconcile keys on); then the positional kind/UUID fast path for a row with no usable stable name (no rowId or only the excluded task stamp). Two answering residents or positions are the existing 409. Unlocated residents extend the contiguous traversal to find relocated survivors; removal requires absence from the whole fresh source. A page hole or the old order proves nothing. A failed or stalled repair keeps every last-good row readable and pending for the next call; a newer gap supersedes it. Never a newest-page read and never a second repair owner. The one commit carries every page result its attempt read, in read order (pageResults; result stays the last page's for its single-valued facts); a pending, failed, cancelled or superseded attempt publishes none.,
    // ]
    function resync(reason) {
      if (!binding) return Promise.resolve();
      if (renewalWork?.running) return renewalWork.promise;
      if (renewalWork) { startAttempt(renewalWork); return renewalWork.promise; }
      const work = {oldBinding:binding, desired:desiredCoverage(), checked:null, lastError:null,
        attemptId:0, running:false, promise:null, controller:null, resolve:null};
      renewalWork = work;
      startAttempt(work);
      return work.promise;
    }

    async function runRenewal(work, attempt) {
      let ended = false;
      const live = () => renewalWork === work && work.attemptId === attempt;
      const stop = () => ended || !live();
      const fail = error => {
        if (stop()) return;
        ended = true;
        failRenewal(work, attempt, error);
      };
      try {
        await attemptRenewal(work, attempt, {live, stop, fail});
      } catch (error) {
        fail(error);
      }

      async function attemptRenewal(work, attempt, owner) {
        const {live, stop, fail} = owner;
        // a. Position-less residents have no address to reread from.
        const residentList = order.map(key => rowsById.get(key));
        const orderAtStart = [...order];
        const orderChanged = () => order.length !== orderAtStart.length ||
          order.some((key, index) => key !== orderAtStart[index]);
        if (residentList.some(row => !row || !Number.isSafeInteger(row.seq)))
          return fail(Object.assign(new Error('the rows on screen carry no positions'), {positionless:true}));
        const base = work.oldBinding;
        // b. The exact identity; never the session list.
        const identity = {projection:base.projection, sessionKey:base.sessionKey};
        const scope = {scope:base.scope || 'main'};
        if (!base.projection || !base.sessionKey || typeof reader.resolveBinding !== 'function')
          return fail(new Error('no exact identity for renewal'));
        let answer;
        try {
          answer = await reader.resolveBinding(identity, scope);
        } catch (error) {
          return fail(error instanceof Error ? error : new Error(String(error)));
        }
        if (stop()) return;
        if (!answer || answer.outcome !== 'ok')
          return fail(Object.assign(new Error((answer && answer.error) || (answer && answer.outcome) || 'binding read failed'),
            {outcome:answer && answer.outcome}));
        if (orderChanged()) return restartRenewal(work);
        const b = answer.binding || {};
        // c. Fresh handles in the same view; host facts travel to the shell separately.
        const fresh = Object.freeze({...base,
          sessionRef:b.sessionRef ?? base.sessionRef,
          scopeRef:b.scopeRef ?? base.scopeRef,
          ...(Object.hasOwn(base, 'executionId') && b.executionId != null && {executionId:b.executionId}),
          ...(Object.hasOwn(base, 'leafRef') && {leafRef:b.leaf ?? null})});
        const hostFacts = {executionId:b.executionId ?? null,
          generation:Number.isSafeInteger(b.generation) ? b.generation : null};
        let attemptEpoch = b.fileEpoch ?? null;
        const descriptor = answer.descriptor ?? null;

        const stopJob = () => {
          const previous = job;
          job = null;
          previous?.controller.abort();
          previous?.finish();
        };

        // d. One ordinary read lane: a page on the fresh handles, checked as a page.
        const knownPositions = new Set(), bySeq = new Map(), located = new Map(), matchedBySeq = new Map();
        const ownIndex = new Map(), ranges = [], usedCursors = new Set();
        let anchorSeq = null, endSeq = null, lastPage = null;
        const pageResults = []; // every page this attempt read, in read order; the one commit carries them all (lastPage stays the last)
        for (const row of residentList) for (const id of row.ownNames) {
          if (!ownIndex.has(id)) ownIndex.set(id, new Set());
          ownIndex.get(id).add(row.key);
        }
        // The generation-qualified identity reconcile.find keys on, in the old binding's scope namespace:
        // a reissued scopeRef must not change a scope-less event's identity.
        const identityIndex = new Map();
        for (const row of residentList) {
          const id = identityIn(row.event, base.scopeRef);
          if (!id) continue;
          if (!identityIndex.has(id)) identityIndex.set(id, new Set());
          identityIndex.get(id).add(row.key);
        }
        // A resident with no usable stable own name: no rowId, or only the excluded task stamp.
        const positionalOnly = row => row.event.rowId == null || !names(row.event).own.includes(row.event.rowId);
        const stalled = () => Object.assign(new Error('the repair read did not advance'), {stalled:true});
        const unproven = () => Object.assign(new Error('repair did not reach proof'), {unproven:true});
        const conflict = () => Object.assign(new Error('conflicting event identity; reload/reselect'), {code:409});
        const checkedRange = () => {
          const chain = anchorSeq == null ? null : ranges.find(range => range.lo <= anchorSeq && anchorSeq <= range.hi);
          return chain ? {lo:chain.lo, hi:chain.hi, located:located.size} : null;
        };
        const exhausted = () => endSeq !== null && checkedRange()?.hi === endSeq;
        const noteRange = (lo, hi) => {
          ranges.push({lo, hi});
          ranges.sort((left, right) => left.lo - right.lo || left.hi - right.hi);
          const merged = [];
          for (const range of ranges) {
            const last = merged.at(-1);
            if (last && range.lo <= last.hi + 1) last.hi = Math.max(last.hi, range.hi);
            else merged.push({...range});
          }
          ranges.length = 0;
          ranges.push(...merged);
        };
        const matchEvent = event => {
          const eventNames = names(event), ownHits = new Set();
          for (const id of eventNames.own) for (const key of ownIndex.get(id) || []) ownHits.add(key);
          if (ownHits.size > 1) throw conflict();
          let key = ownHits.size === 1 ? [...ownHits][0] : null;
          if (!key) {
            const alternateHits = new Set();
            for (const id of eventNames.alternate) for (const hit of ownIndex.get(id) || []) alternateHits.add(hit);
            if (alternateHits.size > 1) throw conflict();
            if (alternateHits.size === 1) key = [...alternateHits][0];
          }
          if (!key) {
            const identity = identityIn(event, base.scopeRef), identityHits = identity ? identityIndex.get(identity) : null;
            if (identityHits && identityHits.size > 1) throw conflict();
            if (identityHits && identityHits.size === 1) key = [...identityHits][0];
          }
          if (!key) for (const row of residentList) {
            // The contract's positional kind/UUID fast path, for a resident with no usable stable name.
            if (!positionalOnly(row)) continue;
            if (row.seq === event.seq && row.event.kind === event.kind &&
              (!row.event.uuid || !event.uuid || row.event.uuid === event.uuid) &&
              taskGeneration(row.event) === taskGeneration(event)) { key = row.key; break; }
          }
          if (!key) return null;
          if (located.has(key)) throw conflict();
          located.set(key, event);
          matchedBySeq.set(event.seq, key);
          return key;
        };
        const readFresh = async (cursor, range) => {
          if (!live()) return null;
          const startedAt = clock.now();
          let result;
          try {
            result = await reader.read({binding:{...fresh, generation:undefined, fileEpoch:attemptEpoch},
              viewId, cursor, range, purpose:'renewal', signal:work.controller.signal, limits});
          } catch (error) {
            if (ended || !live()) return null;
            fail(error instanceof Error ? error : new Error(String(error)));
            return null;
          }
          if (ended || !live()) return null;
          if (!result || result.outcome !== 'ok') {
            const message = (result && result.error && (result.error.message || result.error)) || (result && result.outcome) || 'read failed';
            fail(Object.assign(new Error(message), {outcome:result && result.outcome}));
            return null;
          }
          const actual = result.actualView || {};
          for (const field of ['backend', 'source', 'sessionRef', 'scopeRef'])
            if (fresh[field] && actual[field] != null && actual[field] !== fresh[field]) {
              fail(changedBinding('response identity does not match the open conversation'));
              return null;
            }
          const observed = result.epoch ?? actual.fileEpoch ?? null;
          if (attemptEpoch && observed !== attemptEpoch) {
            fail(changedBinding('response identity does not match the open conversation'));
            return null;
          }
          if (!attemptEpoch) attemptEpoch = observed;
          if (['indexing','validating'].includes(result.processObservation?.status)) {
            fail(Object.assign(new Error('the pane server is still loading this conversation'), {resyncWait:true}));
            return null;
          }
          const events = result.rows || [];
          for (const event of events) {
            if (!Number.isSafeInteger(event?.seq)) { fail(new Error('a source row came back without its position')); return null; }
            try { validate(event); } catch (error) { fail(error); return null; }
          }
          lastPage = {result, events, startedAt};
          pageResults.push(result);
          return lastPage;
        };

        if (!residentList.length) {
          const page = await readFresh(null, {fromSeq:0});
          if (stop() || !page) return;
          if (orderChanged()) return restartRenewal(work);
          stopJob();
          binding = fresh; epoch = attemptEpoch; pages.length = 0; pageAt = -1;
          tailEvicted = dropped = earlierEvicted = false;
          lastError = null;
          if (!page.events.length) {
            const result = page.result, raw = result.envelope;
            startKnown = result.coverage.atStart === true;
            next = result.coverage.atEnd ? null : result.forwardCursor;
            delta = result.deltaCursor ?? null;
            indexingContinuation = result.metadataContinuation ?? null;
            rowsAhead = typeof raw?.rowsAhead === 'boolean' ? raw.rowsAhead : raw ? null : result.coverage.newerKnown;
            newestKnown = result.coverage.newerKnown;
            if (newestKnown === false) tailEvicted = false;
          } else {
            next = {fromSeq:0}; delta = indexingContinuation = null;
            rowsAhead = newestKnown = true; startKnown = false;
          }
          renewalWork = null; status = 'ready';
          publish({phase:'rows', mode:'renewal', epoch:attemptEpoch, prepend:[], append:[], upsert:[], remove:[],
            aliases:[], rebound:[], paint:[], head:[], tail:[], order:[...order], inserted:[], binding, descriptor, hostFacts,
            result:lastPage.result, pageResults:[...pageResults], startedAt:lastPage.startedAt});
          return settleRenewal(work);
        }

        const note = page => {
          let added = 0;
          for (const event of page.events) {
            if (knownPositions.has(event.seq)) { bySeq.set(event.seq, event); continue; }
            knownPositions.add(event.seq);
            added++;
            bySeq.set(event.seq, event);
            matchEvent(event);
          }
          const positions = [...new Set(page.events.map(event => event.seq))].sort((left, right) => left - right);
          for (let index = 0; index < positions.length;) {
            const lo = positions[index];
            let hi = lo;
            while (++index < positions.length && positions[index] === hi + 1) hi = positions[index];
            noteRange(lo, hi);
          }
          work.checked = checkedRange();
          publish({phase:'renewal', mode:'renewal', renewal:renewalSnapshot()});
          return added;
        };

        // e. Forward from the old low edge, following that traversal's own cursors.
        let forwardLast = null, forwardAtEnd = false;
        const noteForward = page => {
          forwardAtEnd = page.result.coverage.atEnd === true;
          if (forwardAtEnd) endSeq = page.events.length ?
            Math.max(...page.events.map(event => event.seq)) : checkedRange()?.hi ?? null;
          const added = note(page);
          forwardLast = page;
          return added;
        };
        let page = await readFresh(null, {fromSeq:work.desired.lo});
        if (stop() || !page) return;
        if (page.events.length) anchorSeq = Math.min(...page.events.map(event => event.seq));
        for (;;) {
          const added = noteForward(page);
          if (stop()) return;
          if (located.has(work.desired.lastKey)) break;
          if (forwardAtEnd || !page.result.forwardCursor) break;
          if (!added) return fail(stalled());
          const cursor = page.result.forwardCursor, mark = cursorKey(cursor);
          if (usedCursors.has(mark)) return fail(stalled());
          usedCursors.add(mark);
          page = await readFresh(cursor, null);
          if (stop() || !page) return;
        }

        // Extend the earlier edge with the same inner traversal in phases 2 and 3b.
        const extendEarlier = async () => {
          const target = checkedRange().lo;
          let step = {fromSeq:Math.max(0, target - limits.pageRows)}, reached = false;
          for (;;) {
            if (stop()) return;
            const mark = cursorKey(step);
            if (usedCursors.has(mark)) return fail(stalled());
            usedCursors.add(mark);
            const earlier = await readFresh(step.cursor ?? null, step.fromSeq != null ? {fromSeq:step.fromSeq} : null);
            if (stop() || !earlier) return;
            const added = note(earlier);
            if (stop()) return;
            if (!added) return fail(stalled());
            const hi = earlier.events.length ? Math.max(...earlier.events.map(event => event.seq)) : null;
            if (hi != null && hi >= target - 1) { reached = true; break; }
            if (earlier.result.coverage.atEnd || !earlier.result.forwardCursor) break;
            step = {cursor:earlier.result.forwardCursor};
          }
          const after = checkedRange();
          if (!reached || !after || after.lo >= target) return fail(stalled());
        };

        // f. Earlier edge: a resident before the first located resident that the forward run never reached.
        while (!stop()) {
          const chain = checkedRange();
          if (!chain || chain.lo <= 0) break;
          const firstLocatedIndex = orderAtStart.findIndex(key => located.has(key));
          const unlocatedHead = firstLocatedIndex > 0 &&
            orderAtStart.slice(0, firstLocatedIndex).some(key => !located.has(key));
          if (!unlocatedHead) break;
          await extendEarlier();
        }
        if (stop()) return;

        // Relocation: an old-order bracket is not absence. Continue forward, then down to the source start.
        while (located.size < residentList.length && !exhausted() && forwardLast.result.forwardCursor) {
          const cursor = forwardLast.result.forwardCursor, mark = cursorKey(cursor);
          if (usedCursors.has(mark)) return fail(stalled());
          usedCursors.add(mark);
          page = await readFresh(cursor, null);
          if (stop() || !page) return;
          const added = noteForward(page);
          if (stop()) return;
          if (located.size === residentList.length || exhausted() || !page.result.forwardCursor) break;
          if (!added) return fail(stalled());
        }
        while (!stop() && located.size < residentList.length && checkedRange()?.lo > 0)
          await extendEarlier();
        if (stop()) return;

        // The run itself must be the one this attempt matched against.
        if (orderChanged()) return restartRenewal(work);

        // g/h. The span and the removal proof, before anything is mutated.
        const chain = checkedRange();
        const locatedSeqs = [...located.values()].map(event => event.seq);
        if (!locatedSeqs.length || !chain) return fail(unproven());
        const firstLocated = Math.min(...locatedSeqs), lastLocated = Math.max(...locatedSeqs);
        const spanHi = lastLocated;
        const spanLo = work.desired.lo === 0 && chain.lo === 0 ? 0 : firstLocated;
        if (chain.lo > spanLo || chain.hi < spanHi) return fail(unproven());
        for (let seq = spanLo; seq <= spanHi; seq++) if (!bySeq.has(seq)) return fail(unproven());
        const removed = [];
        for (let index = 0; index < orderAtStart.length; index++) {
          const key = orderAtStart[index];
          if (located.has(key)) continue;
          if (chain.lo !== 0 || !exhausted()) return fail(unproven());
          removed.push(key);
        }
        const removedSet = new Set(removed), kept = new Set(orderAtStart.filter(key => !removedSet.has(key)));
        const committedIdentities = new Map();
        for (const [key, event] of located) {
          const identity = identityIn(event, fresh.scopeRef);
          if (!identity) continue;
          if (committedIdentities.has(identity)) return fail(conflict());
          committedIdentities.set(identity, key);
        }
        const spanKeys = [], insertedEvents = [], seenInserted = new Set();
        for (let seq = spanLo; seq <= spanHi; seq++) {
          const event = bySeq.get(seq), matched = matchedBySeq.get(seq);
          if (matched) { spanKeys.push(matched); continue; }
          const eventNames = names(event), key = eventNames.own[0];
          if (!key) return fail(new Error('a fresh row carries no stable name'));
          if (kept.has(key) || seenInserted.has(key) || spanKeys.includes(key)) return fail(conflict());
          const identity = identityIn(event, fresh.scopeRef);
          if (identity && committedIdentities.has(identity)) return fail(conflict());
          if (identity) committedIdentities.set(identity, key);
          seenInserted.add(key);
          spanKeys.push(key);
          insertedEvents.push({key, event});
        }

        // The commit: rebuilt matched rows keep their record objects; nothing is re-created.
        const nextRows = new Map(), upsert = [], paint = [], rebound = [];
        for (const [key, event] of located) {
          const old = rowsById.get(key), eventNames = names(event);
          const signature = JSON.stringify(event), same = signature === old.signature;
          const held = same ? !!old.deferred : !!anchorHost.defer?.(key, event);
          const size = same ? old.bodyBytes : bytes(signature);
          const holding = held ? old.heldBytes || old.bodyBytes : 0;
          const row = {key, event, rendered:held ? old.rendered : event,
            renderedEpoch:held ? old.renderedEpoch : attemptEpoch,
            signature, identity:identityIn(event, fresh.scopeRef) || old.identity, seq:event.seq, time:event.time,
            from:null, page:null,
            ownNames:[...new Set([old.key, ...eventNames.own])],
            aliases:[...new Set([...eventNames.own, ...eventNames.alternate])],
            items:itemKeys(event),
            deferred:held ? {event, epoch:attemptEpoch} : null,
            bodyBytes:size, heldBytes:holding, size:size + holding,
            paint:(signature !== old.signature && !held) || (!!old.deferred && !held)};
          if (held) {
            let protectedBytes = 0;
            for (const other of rowsById.values()) if (other !== old && anchorHost.protected?.(other.key))
              protectedBytes += other.size;
            if (row.size + protectedBytes > limits.maxWindowBytes) throw new Error(HELD_LIMIT);
          }
          nextRows.set(key, row);
          rebound.push(key);
          if (signature !== old.signature) upsert.push(event);
          if (row.paint) paint.push(key);
        }
        for (const {key, event} of insertedEvents) {
          const eventNames = names(event), signature = JSON.stringify(event);
          nextRows.set(key, {key, event, rendered:event, renderedEpoch:attemptEpoch, signature,
            identity:identityIn(event, fresh.scopeRef), seq:event.seq, time:event.time, from:null, page:null,
            ownNames:[...eventNames.own], aliases:[...new Set([...eventNames.own, ...eventNames.alternate])],
            items:itemKeys(event), deferred:null, bodyBytes:bytes(signature), heldBytes:0,
            size:bytes(signature), paint:false});
        }

        if (stop()) return;
        if (orderChanged()) return restartRenewal(work);

        // The anchor and the reading point move to the nearest surviving neighbour when theirs left.
        const nearest = id => {
          const at = orderAtStart.indexOf(id);
          if (at < 0) return null;
          for (let index = at + 1; index < orderAtStart.length; index++)
            if (!removedSet.has(orderAtStart[index])) return orderAtStart[index];
          for (let index = at - 1; index >= 0; index--)
            if (!removedSet.has(orderAtStart[index])) return orderAtStart[index];
          return null;
        };
        let anchor = anchorHost.capture?.() ?? null, saved = anchor;
        if (anchor) {
          const id = anchor.key ?? anchor.rowId;
          const neighbour = removedSet.has(id) ? nearest(id) : null;
          if (neighbour) anchor = {...anchor, key:neighbour, replacedFrom:id};
        }
        if (reading) {
          const id = reading.key ?? reading.rowId;
          const neighbour = removedSet.has(id) ? nearest(id) : null;
          if (neighbour) reading = {...reading, key:neighbour, replacedFrom:id};
        }

        // Apply.
        stopJob();
        for (const row of residentList) unindex(row);
        for (const key of removed) rowsById.delete(key);
        order.length = 0;
        order.push(...spanKeys);
        for (const [key, row] of nextRows) {
          const old = rowsById.get(key);
          if (old) Object.assign(old, row);
          else rowsById.set(key, row);
        }
        used = heldBytes = 0;
        for (const key of order) {
          const row = rowsById.get(key);
          index(row);
          used += row.size;
          heldBytes += row.heldBytes;
        }

        // Continuations and the binding.
        binding = fresh;
        epoch = attemptEpoch;
        lastError = null;
        pages.length = 0; pageAt = -1;
        tailEvicted = dropped = false;
        startKnown = spanLo === 0;
        earlierEvicted = spanLo > 0;
        if (forwardLast && forwardLast.events.length && forwardLast.events.at(-1).seq === spanHi) {
          next = forwardAtEnd ? null : forwardLast.result.forwardCursor;
          delta = forwardLast.result.deltaCursor ?? null;
          indexingContinuation = forwardLast.result.metadataContinuation ?? null;
          const envelopeRowsAhead = forwardLast.result.envelope?.rowsAhead;
          rowsAhead = typeof envelopeRowsAhead === 'boolean' ? envelopeRowsAhead : forwardLast.result.coverage.newerKnown;
          newestKnown = forwardLast.result.coverage.newerKnown;
        } else {
          next = {fromSeq:spanHi + 1};
          delta = null; indexingContinuation = null;
          rowsAhead = true; newestKnown = true;
        }
        renewalWork = null;
        status = 'ready';
        publish({phase:'rows', mode:'renewal', epoch:attemptEpoch, prepend:[], append:[], upsert,
          remove:removed.map(rowId => ({rowId, reason:'sourceRemoved'})), aliases:[], rebound, paint,
          head:[], tail:[], order:[...order], inserted:insertedEvents.map(entry => entry.key), binding, descriptor,
          hostFacts, result:lastPage.result, pageResults:[...pageResults], startedAt:lastPage.startedAt,
          anchorAction:saved ? {type:'restore', anchor} : undefined});
        settleRenewal(work);
      }
    }

    function checkpointAt(checkpoint, bookmark) {
      if (bookmark === 'prepend') { pages.unshift(checkpoint); pageAt = 0; }
      else if (bookmark !== null) pageAt = bookmark;
      else { pages.splice(pageAt + 1); pages.push(checkpoint); pageAt = pages.length - 1; }
      if (pages.length > limits.checkpoints) {
        if (bookmark === 'prepend') pages.pop();
        else { pages.shift(); pageAt--; }
      }
    }
    function changedBinding(message) {
      return Object.assign(new Error(message), {outcome:'changedBinding', code:409, status:'stale-epoch'});
    }

    // @beacon[
    //   id=opc-conversation@readRunPage,
    //   slice_labels=opc-conversation,opc-pane,
    //   kind=ast,
    //   comment=Reads one normalized page on the captured binding and epoch, then settles its waiters. An old intent may extend the same run without publishing its destination. Errors belong to this read, and leave last good rows and coverage readable; a changed binding observed while a renewal attempt is running hands that second gap to the one renewal owner.,
    // ]
    async function readPage(cursor = null, mode = 'forward', bookmark = null, {navIntent, readingAnchor, destination, onPage, onError} = {}) {
      if (!binding) return 0;
      if (job) return null;
      const controller = new AbortController();
      const token = {controller, revision:bindingRevision, mode};
      token.done = new Promise(resolve => { token.finish = resolve; });
      // A renewal attempt running now owns a second service gap observed by this read.
      const renewalAtStart = renewalWork?.attemptId ?? null;
      // A new generation is an observation, not by itself a different view or epoch.
      const expected = {...binding, generation:undefined, fileEpoch:epoch};
      const range = typeof cursor === 'object' && cursor ? cursor : null;
      const startedAt = clock.now(), current = () => job === token && bindingRevision === token.revision;
      job = token;
      lastError = null;
      status = 'loading';
      try {
        publish({phase:'loading', mode, startedAt, navIntent});
        if (!current()) return 0;
        const result = await reader.read({binding:expected, viewId, cursor:range ? null : cursor, range,
          purpose:mode, signal:controller.signal, limits});
        if (!current()) return 0;
        if (result.outcome !== 'ok') throw Object.assign(new Error(result.error?.message || result.error || result.outcome), {outcome:result.outcome});
        const actual = result.actualView || {}, observedEpoch = result.epoch ?? actual.fileEpoch ?? null;
        for (const field of ['backend', 'source', 'sessionRef', 'scopeRef'])
          if (expected[field] && actual[field] != null && actual[field] !== expected[field])
            throw changedBinding('response identity does not match the open conversation');
        if (epoch && observedEpoch !== epoch) throw changedBinding('response identity does not match the open conversation');
        const raw = result.envelope;
        if (result.residentReplacements?.length > 100 || result.residentReplacements?.some(event => !event || !ref(event.recordRef ?? event.rowId)))
          throw new Error('invalid live event update schema');
        if (raw?.indexingContinuation != null && (binding.projection !== 'host' || !ref(raw.indexingContinuation) ||
          raw.status !== 'indexing' || !raw.hasMore || raw.indexingContinuation !== raw.nextCursor)) throw new Error('invalid indexing continuation schema');
        const nextCursor = result.coverage.atEnd ? null : result.forwardCursor;
        const checkpoint = {cursor, next:nextCursor, epoch:observedEpoch,
          lo:position(result.rows[0] || {}), hi:position(result.rows.at(-1) || {})};
        onPage?.(checkpoint);
        const tag = mode === 'delta' ? null : typeof bookmark === 'number' ? pages[bookmark] || checkpoint : checkpoint;
        return reconcile(result.rows, mode, observedEpoch, {
          checkpoint:tag, cursor, replacements:result.residentReplacements, summaries:result.summaryUpdates, readingAnchor,
          destination:isCurrentNavigation(navIntent) ? destination : undefined, navIntent, result, startedAt,
          beforePublish() {
            epoch = observedEpoch;
            if (mode !== 'delta') checkpointAt(checkpoint, bookmark);
            if (result.coverage.atStart && (!result.rows.length || rowsById.get(order[0])?.seq === 0)) startKnown = true;
            if (dropped) reachUnloadedTail(cursor ?? nextCursor);
            else if (mode !== 'older') {
              next = nextCursor;
              delta = result.deltaCursor ?? null;
              indexingContinuation = result.metadataContinuation ?? null;
              rowsAhead = typeof raw?.rowsAhead === 'boolean' ? raw.rowsAhead : raw ? null : result.coverage.newerKnown;
              newestKnown = result.coverage.newerKnown;
              if (newestKnown === false) tailEvicted = false;
            }
            observation = {actualView:actual, revision:result.revision, process:result.processObservation, sourceProgress:result.sourceProgress};
            status = result.processObservation?.status === 'indexing' ? 'partial' : 'ready';
          },
        });
      } catch (error) {
        if (current()) {
          // A second service gap observed by an ordinary read belongs to the running renewal.
          if (renewalAtStart != null && renewalWork && renewalWork.running && renewalWork.attemptId === renewalAtStart &&
            error?.outcome === 'changedBinding') restartRenewal(renewalWork);
          onError?.(error);
          lastError = error; status = 'unavailable';
          publish({phase:'error', mode, startedAt, error, navIntent});
        }
        return 0;
      } finally {
        try {
          if (current()) {
            job = null;
            publish({phase:'idle', mode, navIntent});
          }
        } finally {
          token.finish();
        }
      }
    }
    function readPermission(options) {
      const revision = bindingRevision;
      return () => bindingRevision === revision && (options.active?.() ?? true);
    }
    async function readStep(cursor, mode, bookmark, options) {
      while (options.current()) {
        const checked = options.beforeRead?.();
        if (checked) return checked;
        if (!job) break;
        await job.done;
      }
      if (!options.current()) return {count:0};
      let error, page;
      const count = await readPage(cursor, mode, bookmark, {...options,
        onPage:checkpoint => { page = checkpoint; }, onError:e => { error = e; }});
      return {count, error, page};
    }
    function stalled(mode, options) {
      status = 'partial';
      publish({phase:'stalled', mode, navIntent:options.navIntent});
      options.onStalled?.();
      return {outcome:'unavailable'};
    }
    // @beacon[
    //   id=opc-conversation@pageEarlier,
    //   slice_labels=opc-conversation,opc-pane,
    //   kind=ast,
    //   comment=Extends the earlier edge on the shared lane. It follows byte-short continuations to the seam and can keep extending until an existing ribbon search finds its destination.,
    // ]
    async function pageEarlier(options = {}) {
      return (await walk('head', {...options, current:readPermission(options)})).count;
    }
    // @beacon[
    //   id=opc-conversation@pageLater,
    //   slice_labels=opc-conversation,opc-pane,
    //   kind=ast,
    //   comment=Extends the later edge or drains forward metadata on the same publishing lane. Metadata exhaustion follows its own continuation, not the separate fact that the newest row is resident.,
    // ]
    async function pageLater(options = {}) {
      return (await walk('tail', {...options, current:readPermission(options)})).count;
    }
    async function extendEarlier(lo, options) {
      const first = rowsById.get(order[0]), at = pages.indexOf(first?.page);
      const done = step => !options.current() || step.error || step.stop || step.restart || coverage().lo < lo ||
        // Once a post-hit page reaches the seam, lack of head progress is a
        // stall, not a byte-short page whose forward cursor we should follow.
        (options.headTarget && (coverage().lo > lo ||
          (step.page?.lo != null && step.page.lo < lo && step.page.hi >= lo - 1)));
      // Reuse a checkpoint only if it can actually contain rows before the seam.
      if (at >= 0 && first.page.lo < lo) {
        const step = await readStep(first.page.cursor, 'older', at, options);
        if (done(step)) return step;
      }
      if (!(lo > 0 && epoch)) return {};
      const seen = new Set();
      let cursor = {fromSeq:Math.max(0, lo - limits.pageRows)};
      while (cursor && options.current() && !seen.has(cursorKey(cursor))) {
        seen.add(cursorKey(cursor));
        const step = await readStep(cursor, 'older', 'prepend', options);
        if (done(step)) return step;
        cursor = step.page?.next;
      }
      return {};
    }
    async function walk(edge, options) {
      const {current, until, headTarget, needsEarlier, drain, indexing, mode = edge === 'head' ? 'older' : 'forward'} = options;
      const probe = () => {
        if (headTarget) {
          const row = headTarget(), {atStart, earlierKnown} = coverage();
          if (!row) return {outcome:'missing'};
          if (atStart || !earlierKnown || !needsEarlier(row)) return {outcome:'landed', row};
        } else {
          // A miss during the exact search means keep looking.
          const row = until?.();
          if (row) return {outcome:'landed', row};
        }
      };
      const seen = new Set();
      let count = 0;
      while (binding && current()) {
        // Probe before parking: a resident destination is free even during another read.
        const stop = probe();
        if (stop) return {...stop, count};
        const before = coverage();
        if (edge === 'head' ? before.atStart : options.toEnd && before.atEnd && !next)
          return {outcome:'exhausted', count};
        if (options.canRead?.() === false) return {outcome:'unavailable', count};
        if (job) { await job.done; continue; }
        const checkedVersion = version;
        const readOptions = needsEarlier ? {...options, beforeRead:() => {
          // A checkpoint, short page or parked read may have changed the
          // published target or head. Never start a read on that old decision.
          const stop = version !== checkedVersion && probe();
          if (stop) return {stop};
          if (options.canRead?.() === false) return {stop:{outcome:'unavailable'}};
          if (edge === 'head' && coverage().lo !== before.lo) return {restart:true};
        }} : options;
        let step;
        if (edge === 'head') {
          step = await extendEarlier(before.lo, readOptions);
        } else {
          let cursor = indexing ? indexingContinuation : next;
          if (!cursor && !indexing && (tailEvicted || dropped) && epoch && before.hi != null)
            cursor = {fromSeq:before.hi + 1};
          if (!cursor) {
            const exhausted = indexing || before.atEnd;
            return {...(exhausted ? {outcome:'exhausted'} : stalled(mode, options)), count};
          }
          const mark = cursorKey(cursor);
          if (seen.has(mark)) return {...stalled(mode, options), count};
          seen.add(mark);
          step = await readStep(cursor, mode, null, readOptions);
        }
        if (!current()) break;
        if (step.error) return {outcome:'unavailable', count, error:step.error};
        if (step.stop) return {...step.stop, count};
        if (step.restart) continue;
        const after = coverage();
        const progress = edge === 'head' ? after.lo != null && (before.lo == null || after.lo < before.lo) :
          after.hi != null && (before.hi == null || after.hi > before.hi);
        if (progress) count += step.count || 0;
        const found = headTarget ? headTarget() : until?.();
        if (headTarget && !found) return {outcome:'missing', count};
        if (headTarget && !progress) return {...stalled(mode, options), count};
        if (headTarget && after.atStart) return {outcome:'landed', row:found, count};
        if (headTarget) { await schedule(0); continue; }
        if (found) return {outcome:'landed', row:found, count};
        if (progress && !drain && !until) return {outcome:'advanced', count};
        if (edge === 'head' && !progress) return {...stalled(mode, options), count};
        if (drain || until) await schedule(0);
      }
      return {outcome:'superseded', count:0};
    }

    function navigation(intent, options) {
      const allowed = readPermission(options);
      const current = () => isCurrentNavigation(intent) && allowed();
      return {...options, current, navIntent:intent};
    }
    function atPosition(seq) {
      const lo = coverage().lo;
      const row = lo == null ? undefined : rowsById.get(order[seq - lo]);
      return row?.seq === seq ? row : undefined;
    }
    function toward(edge, matches) {
      return rows => ({edge, rowId:rows.find(matches)?.key});
    }

    // @beacon[
    //   id=opc-conversation@first,
    //   slice_labels=opc-conversation,opc-pane,
    //   kind=ast,
    //   comment=Pauses for the exact first row and extends the earlier edge if row zero is not already resident. The host places the viewport only for the current intent.,
    // ]
    async function first(intent = beginNavigation(), options = {}) {
      const nav = navigation(intent, options);
      if (!nav.current()) return {outcome:'superseded', navIntent:intent};
      setFollow(false, true);
      const result = await walk('head', {...nav, until:() => atPosition(0), destination:toward('head', row => row.seq === 0)});
      if (!nav.current()) return {outcome:'superseded', navIntent:intent};
      return result.outcome === 'exhausted' ? {...result, outcome:'landed', row:null, navIntent:intent} : {...result, navIntent:intent};
    }

    // @beacon[
    //   id=opc-conversation@latest,
    //   slice_labels=opc-conversation,opc-pane,
    //   kind=ast,
    //   comment=Extends the resident run to the actual newest row, then follows. A resident end is free, including History without delta. Only this drain can fail or stall this landing.,
    // ]
    async function latest(intent, options = {}) {
      intent ??= options.automatic ? navigationWitness() : beginNavigation();
      const nav = navigation(intent, options);
      const result = await walk('tail', {...nav, drain:true, toEnd:true, mode:'latest', destination:toward('tail', () => false)});
      if (!nav.current()) return {outcome:'superseded', navIntent:intent};
      if (result.outcome !== 'exhausted') return {...result, navIntent:intent};
      setFollow(true);
      return {...result, outcome:'landed', row:rowsById.get(order.at(-1)), navIntent:intent};
    }

    // @beacon[
    //   id=opc-conversation@ensureRow,
    //   slice_labels=opc-conversation,opc-pane,
    //   kind=ast,
    //   comment=Finds the exact row or earliest resident item carrier. A hint chooses the search direction, not the landing. For a Show that was not resident at entry, a synchronous host probe can continue directly at the head under the same intent, protecting the current exact destination.,
    // ]
    async function ensureRow({rowId, itemKey, seqHint, epoch:wantedEpoch}, intent = beginNavigation(), options = {}) {
      const nav = navigation(intent, options);
      const exactPosition = typeof rowId === 'object' && rowId !== null ? rowId.seq : null;
      const atEpoch = wantedEpoch ?? epoch;
      const current = () => nav.current() && (atEpoch == null || epoch === atEpoch);
      const matches = row => itemKey ? row.items.includes(itemKey) : exactPosition !== null ?
        row.seq === exactPosition : row.key === rowId || row.ownNames.includes(rowId) || row.event.uuid === rowId;
      const until = () => {
        if (itemKey) return lookupItem(itemKey);
        if (exactPosition !== null) return atPosition(exactPosition);
        const row = lookupRow(rowId);
        if (row && matches(row)) return row;
        const hinted = atPosition(seqHint);
        return hinted && matches(hinted) ? hinted : undefined;
      };
      if (!nav.current()) return {outcome:'superseded', navIntent:intent};
      if (!current()) return {outcome:'unavailable', navIntent:intent};
      if (!itemKey && !rowId) return {outcome:'missing', navIntent:intent};
      setFollow(false, true);
      const {lo, hi} = coverage(), hint = exactPosition ?? seqHint;
      const firstEdge = hint < lo || (hint <= hi && hint - lo < hi - hint) ? 'head' : 'tail';
      const edges = exactPosition !== null ? [firstEdge] : [firstEdge, firstEdge === 'head' ? 'tail' : 'head'];
      // Only the Show host knows residency before its own cross-view open.
      const {needsEarlier} = options;
      let result;
      for (const edge of edges) {
        result = await walk(edge, {...nav, current, until, drain:true, toEnd:true, destination:toward(edge, matches)});
        if (!nav.current()) return {outcome:'superseded', navIntent:intent};
        if (!current()) return {outcome:'unavailable', navIntent:intent};
        if (result.outcome !== 'exhausted') break;
      }
      if (result.outcome === 'exhausted') return {outcome:'missing', navIntent:intent};
      if (result.outcome !== 'landed' || !needsEarlier) return {...result, navIntent:intent};

      const hitEpoch = epoch, stillCurrent = () => current() && epoch === hitEpoch;
      const head = await walk('head', {...nav, current:stillCurrent,
        headTarget:until, destination:entering => {
          let row = until();
          // The eviction seam exposes joining rows, not staged resident
          // replacements. Pick the earliest exact item among those visible
          // candidates; the next step resolves the actual published lookup.
          if (itemKey && row) for (const candidate of entering)
            if (matches(candidate) && (candidate.seq ?? Infinity) < (row.seq ?? Infinity)) row = candidate;
          return {edge:'head', rowId:row?.key};
        }});
      if (!nav.current()) return {outcome:'superseded', navIntent:intent};
      if (!stillCurrent()) return {outcome:'unavailable', navIntent:intent};
      const row = until();
      if (!row) return {outcome:'missing', navIntent:intent};
      return {...head, count:result.count + head.count, ...(head.outcome === 'landed' && {row}), navIntent:intent};
    }

    return {open, close, pageEarlier, pageLater, first, latest, ensureRow, lookupRow, lookupItem, snapshot, subscribe,
      readPage, reconcile, flushRepaints, replaceBinding, setFollow, rememberReading, beginNavigation, isCurrentNavigation,
      resync};
  }

  const api = {createConversation, DEFAULT_LIMITS};
  if (typeof module === 'object' && module.exports) module.exports = api;
  root.opcConversation = api;
})(typeof globalThis !== 'undefined' ? globalThis : this);
