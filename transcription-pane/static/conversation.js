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
  //   comment=Owns one contiguous resident run with row and item lookup, accounted payloads, page checkpoints, read fences and versioned patches. Geometry and wire decoding stay outside.,
  // ]
  function createConversation({reader, limits:overrides, clock = {now}, schedule = yieldTurn, anchorHost = {}}) {
    const limits = Object.freeze({...DEFAULT_LIMITS, ...overrides});
    const modelId = ++nextModelId;
    const rowsById = new Map(), aliases = new Map(), identities = new Map(), items = new Map(), order = [], pages = [];
    const listeners = new Set();
    let version = 0, bindingRevision = 0, binding = null, viewId = null, epoch = null, job = null;
    let used = 0, heldBytes = 0, pageAt = -1, next = null, delta = null, indexingContinuation = null;
    let rowsAhead = null, dropped = false, tailEvicted = false, startKnown = false, earlierEvicted = false, newestKnown = null;
    let follow = Object.freeze({on:true, paused:false, selection:false});
    let observation = null, lastError = null, status = 'closed', reading = null;

    const lookupRow = id => rowsById.get(id) || rowsById.get(aliases.get(id));
    const lookupItem = key => rowsById.get(items.get(key));
    const subscribe = listener => { listeners.add(listener); return () => listeners.delete(listener); };
    function coverage() {
      const lo = rowsById.get(order[0])?.seq ?? null, hi = rowsById.get(order.at(-1))?.seq ?? null;
      const atStart = lo === 0 || (lo === null && startKnown && !earlierEvicted);
      return {lo, hi, atStart, atEnd:!tailEvicted && newestKnown === false,
        earlierKnown:lo > 0 || earlierEvicted, newerKnown:tailEvicted || dropped || newestKnown === true};
    }
    function accounting() { return {residentBytes:used, heldBytes, residentRows:order.length}; }
    function snapshot() {
      // These are the owner's live collections; consumers must only read them.
      return {modelId, viewId, version, bindingRevision, binding, rowsById, order, pages, pageAt, aliases, identities,
        next, delta, indexingContinuation, rowsAhead, dropped, tailEvicted, epoch, limits, coverage:coverage(),
        accounting:accounting(), follow, reading, observation, status, lastError, loading:!!job, loadingMode:job?.mode ?? null};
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
      const previous = job;
      job = null;
      previous?.controller.abort();
    }
    function clearContinuations() {
      epoch = next = delta = indexingContinuation = null;
      pages.length = 0;
      pageAt = -1;
      lastError = null;
    }
    function close() {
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
      invalidate();
      clearContinuations();
      binding = Object.freeze({...value});
      status = order.length ? 'ready' : 'loading';
    }
    function open({at = 'latest', binding: value, viewId: identity, navIntent} = {}) {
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
    function eventIdentity(event) {
      if (typeof event.uuid !== 'string' || !event.uuid) return null;
      const identity = [event.scope ?? binding?.scopeRef, event.uuid];
      // Native task IDs are generation local; replayed prose UUIDs are not.
      const generation = taskGeneration(event);
      if (generation !== null) identity.push(generation);
      return JSON.stringify(identity);
    }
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
      for (const key of row.items) if (items.get(key) === row.key) items.delete(key);
      if (row.identity && identities.get(row.identity) === row.key) identities.delete(row.identity);
    }
    function index(row) {
      for (const id of row.aliases) {
        // An alternate name can remain a lookup hint, but it cannot shadow an exact name.
        if (id !== row.key && (row.ownNames.includes(id) || !lookupRow(id)?.ownNames.includes(id)))
          aliases.set(id, row.key);
      }
      for (const key of row.items) items.set(key, row.key);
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
        return row.key === (saved?.rowId ?? saved?.key) || !!anchorHost.protected?.(row.key);
      };
      while (total > limits.maxWindowBytes || (limits.maxResidentRows !== null && hi - lo + 1 > limits.maxResidentRows)) {
        const first = rowAt(lo), last = rowAt(hi);
        const sides = grew === 'older' ? ['tail','head'] : ['head','tail'];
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
    //   comment=Plans row identities and replacements before committing contiguous ends and byte charges. An exact name or scoped UUID can identify a row; an alternate name can link to an established exact name but a shared alternate alone cannot merge split History turns. Native tasks keep generation-qualified identity without indexing a reused UUID stamp. Deferred paint stays charged; replacements cannot insert off-window rows.,
    // ]
    function reconcile(events, mode, atEpoch = epoch, {checkpoint = null, cursor = null, replacements = [], summaries = [], adoption = null, navIntent, readingAnchor, beforePublish, result, startedAt} = {}) {
      const saved = readingAnchor ?? anchorHost.capture?.();
      const planned = new Map(), stagedOwnNames = new Map(), stagedIdentities = new Map(), fresh = new Map();
      const adopted = new Map((adoption?.matches || []).map(({row, event}) => [event.recordRef, row]));
      const rebound = new Set(), aliasesChanged = [];
      function find(event, {own, alternate} = names(event), identity = eventIdentity(event)) {
        const match = adopted.get(event.recordRef);
        if (match) return match;
        for (const id of [...own, ...alternate]) {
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
          from:adopted.has(event.recordRef) ? cursor : prior ? prior.from : cursor,
          page:adopted.has(event.recordRef) ? checkpoint : prior?.page || checkpoint,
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
      const {remove, removed, paused} = trim({head, tail, planned, saved, destination:readingAnchor,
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
        head:keptHead.map(row => row.key), tail:keptTail.map(row => row.key), covered:adoption?.covered, result, startedAt});
      return entering.length;
    }
    function reachUnloadedTail(cursor) {
      const end = rowsById.get(order.at(-1));
      const resume = end?.from ?? cursor ?? next;
      next = resume ?? (epoch && end?.seq != null ? {fromSeq:end.seq + 1} : null);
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

    // Transitional positional witness for U22. It proposes matches; reconcile owns publication.
    function adopt(events, cursor) {
      const mismatch = message => Object.assign(new Error(message), {resyncMismatch:true});
      const bySeq = new Map([...rowsById.values()].map(row => [row.seq, row])), matches = [];
      let covered = -1;
      for (const event of events) {
        if (!event || !ref(event.recordRef) || position(event) === null) throw mismatch('a row came back without its position');
        const row = bySeq.get(event.seq), identity = eventIdentity(event);
        if (!row) {
          if (identity && identities.has(identity)) throw mismatch('a message on screen moved to row ' + event.seq);
        } else {
          if (row.event.kind !== event.kind || (row.event.uuid && event.uuid && row.event.uuid !== event.uuid))
            throw mismatch('row ' + event.seq + ' is a different message now');
          matches.push({row, event});
        }
        covered = Math.max(covered, event.seq);
      }
      return {matches, cursor, covered};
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
    //   comment=Reads one normalized page on the captured binding and epoch; stale jobs never publish. The accepted page updates one run and its continuations, or leaves the last good rows and coverage readable.,
    // ]
    async function readPage(cursor = null, mode = 'forward', bookmark = null, {navIntent, readingAnchor} = {}) {
      if (!binding) return 0;
      if (job) return null;
      const controller = new AbortController();
      const token = {controller, revision:bindingRevision, mode};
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
        const raw = result.envelope, resyncing = mode === 'resync';
        if (resyncing && ['indexing','validating'].includes(result.processObservation?.status))
          throw Object.assign(new Error('the pane server is still loading this conversation'), {resyncWait:true});
        if (result.residentReplacements?.length > 100 || result.residentReplacements?.some(event => !event || !ref(event.recordRef ?? event.rowId)))
          throw new Error('invalid live event update schema');
        if (raw?.indexingContinuation != null && (binding.projection !== 'host' || !ref(raw.indexingContinuation) ||
          raw.status !== 'indexing' || !raw.hasMore || raw.indexingContinuation !== raw.nextCursor)) throw new Error('invalid indexing continuation schema');
        const nextCursor = result.coverage.atEnd ? null : result.forwardCursor;
        const checkpoint = {cursor, next:nextCursor, epoch:observedEpoch};
        const tag = mode === 'delta' ? null : typeof bookmark === 'number' ? pages[bookmark] || checkpoint : checkpoint;
        const adoption = resyncing ? adopt(result.rows, cursor) : null;
        return reconcile(result.rows, resyncing ? 'forward' : mode, observedEpoch, {
          checkpoint:tag, cursor, replacements:result.residentReplacements, summaries:result.summaryUpdates, adoption, readingAnchor, navIntent, result, startedAt,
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
          lastError = error; status = 'unavailable';
          publish({phase:'error', mode, startedAt, error, navIntent});
        }
        return 0;
      } finally {
        if (current()) {
          job = null;
          publish({phase:'idle', mode, navIntent});
        }
      }
    }
    async function whenIdle(cursor, mode, bookmark, options) {
      const revision = bindingRevision;
      // Keep the desktop's existing wait on a competing read. No second publishing job.
      for (let i = 0; i < 400 && revision === bindingRevision; i++) {
        const added = await readPage(cursor, mode, bookmark, options);
        if (added !== null) return revision === bindingRevision ? added : 0;
        await schedule(i < 20 ? 0 : 25);
      }
      return 0;
    }
    // @beacon[
    //   id=opc-conversation@pageEarlier,
    //   slice_labels=opc-conversation,opc-pane,
    //   kind=ast,
    //   comment=Extends the earlier edge through its checkpoints or an epoch-qualified position, following short pages until they reach the run.,
    // ]
    async function pageEarlier(options = {}) {
      if (!binding || coverage().atStart) return 0;
      const revision = bindingRevision;
      const current = () => bindingRevision === revision && (options.active?.() ?? true);
      let oldest = pageAt;
      for (const key of order) {
        const at = pages.indexOf(rowsById.get(key)?.page);
        if (at >= 0) { oldest = at; break; }
      }
      for (let at = oldest; at >= 0 && current(); at--) {
        const added = await whenIdle(pages[at].cursor, 'older', at, options);
        if (!current()) return 0;
        if (added || coverage().atStart || lastError) return added;
      }
      const lo = coverage().lo;
      if (lo > 0 && epoch) {
        // Qualified positions reach where the checkpoints do not. If a short page
        // stops before the seam, drive its continuation without changing the live tail.
        for (const step of [limits.pageRows, 25, 1]) {
          const added = await whenIdle({fromSeq:Math.max(0, lo - step)}, 'older', 'prepend', options);
          if (!current()) return 0;
          if (added || lastError) return added;
          const seen = new Set();
          let cursor = pages[0]?.next;
          while (cursor && !seen.has(cursor) && current()) {
            seen.add(cursor);
            const bridged = await whenIdle(cursor, 'older', 'prepend', options);
            if (!current()) return 0;
            if (bridged || lastError) return bridged;
            cursor = pages[0]?.next;
          }
        }
      }
      return 0;
    }
    // @beacon[
    //   id=opc-conversation@pageLater,
    //   slice_labels=opc-conversation,opc-pane,
    //   kind=ast,
    //   comment=Extends the later edge and drains metadata through the same publishing job, until the requested edge or a continuation that cannot advance.,
    // ]
    async function pageLater({drain = false, indexing = false, mode = 'forward', active, ...options} = {}) {
      const revision = bindingRevision, continuation = () => indexing ? indexingContinuation : next;
      const seen = new Set();
      let added = 0;
      while (bindingRevision === revision && (active?.() ?? true)) {
        const cursor = continuation(), mark = cursorKey(cursor);
        if (!cursor || seen.has(mark)) break;
        seen.add(mark);
        added += await whenIdle(cursor, mode, null, options);
        if (bindingRevision !== revision || lastError || (!drain && added)) break;
        if (continuation() && seen.has(cursorKey(continuation()))) {
          status = 'partial';
          publish({phase:'stalled', mode, navIntent:options.navIntent});
          options.onStalled?.();
          break;
        }
        if (drain && (indexing || continuation())) await schedule(0);
      }
      return bindingRevision === revision ? added : 0;
    }
    return {open, close, pageEarlier, pageLater, lookupRow, lookupItem, snapshot, subscribe,
      readPage, whenIdle, reconcile, flushRepaints, replaceBinding, setFollow, rememberReading};
  }

  const api = {createConversation, DEFAULT_LIMITS};
  if (typeof module === 'object' && module.exports) module.exports = api;
  root.opcConversation = api;
})(typeof globalThis !== 'undefined' ? globalThis : this);
