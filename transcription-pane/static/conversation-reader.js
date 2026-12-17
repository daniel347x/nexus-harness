/* One page-result normalizer for desktop and phone. It maps each source envelope
 * to the shared reader result and classifies transport and gap facts once.
 * It does not page, retain, select or Send. Rows pass through; semantic facts
 * stay the server's. A null History delta is not a rebind and not "not at end". */
(function (root) {
  'use strict';
  const CHANGED = new Set(['stale', 'stale-epoch', 'stale-generation', 'gap', 'reload-required', 'changed-index', 'generation', 'target-mismatch', 'view-only', 'exit']);
  const OUTCOMES = new Set(['ok', 'unavailable', 'changedBinding', 'missing']);
  const PROGRAM = /^[A-Z0-9]{6}$/;
  const PROGRAM_PREFIX = /^program:([A-Z0-9]{6})$/;

  function readError(outcome, message, extra) {
    const error = new Error(message || outcome);
    error.name = 'ConversationReadError';
    error.outcome = outcome;
    if (extra) Object.assign(error, extra);
    return error;
  }

  function knownProgram(value) {
    if (typeof value !== 'string') return null;
    if (PROGRAM.test(value)) return value;
    const prefixed = PROGRAM_PREFIX.exec(value);
    return prefixed ? prefixed[1] : null;
  }

  function roleFactsOf(data) {
    const recorded = typeof data.role === 'string' && data.role ? data.role : 'unknown';
    const provenance = typeof data.roleSource === 'string' ? data.roleSource : (typeof data.source === 'string' ? data.source : null);
    return {role: recorded, provenance, isManager: recorded.toLowerCase() === 'manager', isMain: data.isMain === true};
  }

  function plainObject(value) {
    return !!value && typeof value === 'object' && !Array.isArray(value);
  }

  // @beacon[
  //   id=opc-conversation@classifyTransport,
  //   slice_labels=opc-conversation,opc-pane,
  //   kind=ast,
  //   comment=One status classification for both shells: HTTP status plus the server status, never the swapped code/status fields. The same reply is ok, unavailable, changedBinding or missing on both devices.,
  // ]
  function classifyTransport(httpStatus, body) {
    const http = Number.isInteger(httpStatus) ? httpStatus : 0;
    if (body != null && !plainObject(body)) return {outcome: 'unavailable', httpStatus: http, serverStatus: null, error: 'invalid protocol data'};
    const serverStatus = plainObject(body) && typeof body.status === 'string' ? body.status : null;
    const error = plainObject(body) && typeof (body.error || body.message) === 'string' ? (body.error || body.message) : null;
    let outcome = 'unavailable';
    if (serverStatus === 'missing' || http === 404) outcome = 'missing';
    else if (CHANGED.has(serverStatus)) outcome = 'changedBinding';
    else if (http >= 200 && http < 300) outcome = 'ok';
    return {outcome, httpStatus: http, serverStatus, error};
  }

  // @beacon[
  //   id=opc-conversation@classifyGap,
  //   slice_labels=opc-conversation,opc-pane,
  //   kind=ast,
  //   comment=The shared gap fact for both Send preflights: wait only while the host cannot answer (HTTP 502/503 or an aborted read). The wait loop stays in the shell.,
  // ]
  function classifyGap(error) {
    if (!plainObject(error)) return {wait: false, outcome: 'unavailable'};
    const http = Number.isInteger(error.httpStatus) ? error.httpStatus : error.status;
    const aborted = error.name === 'AbortError';
    const down = http === 502 || http === 503;  // the App sends its 502s as 503 (Cloudflare swallows 502)
    return {wait: down || aborted === true, outcome: typeof error.outcome === 'string' ? error.outcome : (down || aborted ? 'unavailable' : null)};
  }

  function mismatch(expected, data) {
    if (!expected) return false;
    if (expected.backend && data.backend !== expected.backend) return true;
    if (expected.source && data.source !== expected.source) return true;
    if (expected.sessionRef && data.sessionRef !== expected.sessionRef) return true;
    if (expected.scopeRef && data.scopeRef !== expected.scopeRef) return true;
    if (expected.epoch && data.fileEpoch !== expected.epoch) return true;
    if (expected.executionId && data.executionId !== expected.executionId) return true;
    if (Number.isSafeInteger(expected.generation) && data.generation !== expected.generation) return true;
    if (expected.targetRef && data.targetRef !== expected.targetRef) return true;
    if (expected.leafRef && data.leafRef !== expected.leafRef) return true;
    return false;
  }

  function newerKnown(data) {
    // History's rowsAhead is always 0; it is not a live-tail count. Forward exhaustion is hasMore.
    if (data.backend === 'history' || data.source === 'history') return data.hasMore === true;
    if (typeof data.rowsAhead === 'boolean') return data.rowsAhead;
    if (typeof data.rowsAhead === 'number') return data.rowsAhead > 0;
    return data.hasMore === true;
  }

  function atStart(data, expected) {
    if (expected && expected.fromSeq === 0) return true;
    if (Array.isArray(data.events) && data.events.some(event => event && event.seq === 0)) return true;
    return Array.isArray(data.events) && data.events.length === 0 && data.hasMore === false && !(expected && Number.isSafeInteger(expected.fromSeq));
  }

  // @beacon[
  //   id=opc-conversation@normalizePage,
  //   slice_labels=opc-conversation,opc-pane,
  //   kind=ast,
  //   comment=Maps one host, native, OpenCode or History page to the shared reader result. atEnd is forward exhaustion; a null History delta is neither "not at end" nor a rebind. Invalid protocol data throws unavailable and carries no rows. A non-array eventUpdates is the live-update schema error. A foreign binding or epoch is changedBinding, never applied.,
  // ]
  function normalizePage(data, expected) {
    const want = expected || {};
    if (!plainObject(data) || data.schemaVersion !== 1 || typeof data.backend !== 'string') throw readError('unavailable', 'invalid protocol data');
    if (data.events !== undefined && !Array.isArray(data.events)) throw readError('unavailable', 'invalid protocol data');
    if (data.eventUpdates !== undefined && !Array.isArray(data.eventUpdates)) throw readError('unavailable', 'invalid live event update schema');
    if (data.summaryUpdates !== undefined && !Array.isArray(data.summaryUpdates)) throw readError('unavailable', 'invalid protocol data');
    if (want.page && !Array.isArray(data.events)) throw readError('unavailable', 'invalid protocol data');
    if (want.page && data.events.length > 100) throw readError('unavailable', 'invalid protocol data');
    if (want.page && typeof data.hasMore !== 'boolean') throw readError('unavailable', 'invalid protocol data');
    if (want.page && data.hasMore && !/^[A-Za-z0-9_-]{1,256}$/.test(data.nextCursor || '')) throw readError('unavailable', 'invalid protocol data');
    if (data.fileEpoch != null && !/^[A-Za-z0-9_-]{1,256}$/.test(data.fileEpoch)) throw readError('unavailable', 'invalid protocol data');
    if (typeof data.status === 'string' && CHANGED.has(data.status)) throw readError('changedBinding', data.error || data.status, {serverStatus: data.status});
    if (mismatch(want, data)) throw readError('changedBinding', 'response identity does not match the open conversation');
    const epoch = typeof data.fileEpoch === 'string' ? data.fileEpoch : null;
    const actualView = {backend: data.backend, source: typeof data.source === 'string' ? data.source : null,
      sessionRef: typeof data.sessionRef === 'string' ? data.sessionRef : null, scopeRef: typeof data.scopeRef === 'string' ? data.scopeRef : null,
      fileEpoch: epoch, targetRef: typeof data.targetRef === 'string' ? data.targetRef : null, leafRef: typeof data.leafRef === 'string' ? data.leafRef : null,
      executionId: typeof data.executionId === 'string' ? data.executionId : null, generation: Number.isSafeInteger(data.generation) ? data.generation : null};
    return {outcome: 'ok', actualView, binding: {sessionRef: actualView.sessionRef, scopeRef: actualView.scopeRef, fileEpoch: epoch,
        targetRef: actualView.targetRef, leafRef: actualView.leafRef, executionId: actualView.executionId, generation: actualView.generation},
      epoch, revision: Number.isSafeInteger(data.indexRevision) ? data.indexRevision : (Number.isSafeInteger(data.snapshotRevision) ? data.snapshotRevision : null),
      rows: Array.isArray(data.events) ? data.events : [], residentReplacements: Array.isArray(data.eventUpdates) ? data.eventUpdates : [],
      summaryUpdates: Array.isArray(data.summaryUpdates) ? data.summaryUpdates : [],
      coverage: {atStart: atStart(data, want), atEnd: data.hasMore === false, newerKnown: newerKnown(data)},
      forwardCursor: typeof data.nextCursor === 'string' ? data.nextCursor : null, deltaCursor: typeof data.deltaCursor === 'string' ? data.deltaCursor : null,
      metadataContinuation: typeof data.indexingContinuation === 'string' ? data.indexingContinuation : null,
      roleFacts: roleFactsOf(data), program: knownProgram(data.program),
      processObservation: {status: typeof data.status === 'string' ? data.status : null, change: typeof data.change === 'string' ? data.change : null,
        busy: data.busy === true, rowsUnreadable: data.rowsUnreadable === true, observedAt: typeof data.observedAt === 'number' ? data.observedAt : null},
      sourceProgress: plainObject(data.sourceProgress) ? data.sourceProgress : null, notices: Array.isArray(data.diagnostics) ? data.diagnostics : [],
      fromSeq: Number.isSafeInteger(want.fromSeq) ? {fromSeq: want.fromSeq, sessionRef: actualView.sessionRef, scopeRef: actualView.scopeRef, epoch} : null};
  }

  function isTerminalHistory(page) {
    return !!page && page.outcome === 'ok' && (page.actualView?.source === 'history' || page.actualView?.backend === 'history') &&
      page.coverage?.atEnd === true && page.deltaCursor == null && page.metadataContinuation == null;
  }

  function acceptDescriptor(descriptor) {
    if (!plainObject(descriptor) || typeof descriptor.sessionKey !== 'string' || !descriptor.sessionKey) return null;
    const facts = plainObject(descriptor.roleFacts) ? descriptor.roleFacts : {};
    const role = typeof facts.role === 'string' && facts.role ? facts.role : 'unknown';
    return {viewId: typeof descriptor.viewId === 'string' ? descriptor.viewId : null, sessionKey: descriptor.sessionKey,
      roleFacts: {role, provenance: typeof facts.provenance === 'string' ? facts.provenance : null, isManager: role.toLowerCase() === 'manager', isMain: facts.isMain === true},
      program: knownProgram(descriptor.program), title: typeof descriptor.title === 'string' ? descriptor.title : null,
      label: typeof descriptor.label === 'string' ? descriptor.label : null};
  }

  function failed(outcome, error) {
    return {outcome, descriptor: null, binding: null, error: error || outcome};
  }

  // @beacon[
  //   id=opc-conversation@resolveBinding,
  //   slice_labels=opc-conversation,opc-pane,
  //   kind=ast,
  //   comment=One finite read of GET /api/conversation/binding for a declared projection and permanent identity. Returns ok, unavailable, changedBinding or missing. A failed or unreadable reply is never an empty success.,
  // ]
  async function resolveBinding(identity, scope, options) {
    const fetch = options && options.fetch || root.fetch;
    if (!plainObject(identity) || typeof identity.projection !== 'string' || typeof identity.sessionKey !== 'string' || typeof fetch !== 'function') return failed('unavailable', 'invalid binding request');
    const query = new URLSearchParams({projection: identity.projection, sessionKey: identity.sessionKey});
    if (scope && typeof scope.scope === 'string') query.set('scope', scope.scope);
    if (scope && typeof scope.leaf === 'string') query.set('leaf', scope.leaf);
    let response, text;
    try {
      response = await fetch('/api/conversation/binding?' + query, {cache: 'no-store', signal: options && options.signal});
      text = await response.text();
    } catch (error) {
      return failed('unavailable', error && error.message || 'binding read failed');
    }
    let data;
    try { data = JSON.parse(text); } catch (_) { return failed('unavailable', 'invalid protocol data'); }
    if (!plainObject(data) || data.schemaVersion !== 1 || data.backend !== 'conversation' || !OUTCOMES.has(data.outcome)) return failed('unavailable', 'invalid protocol data');
    if (data.outcome !== 'ok') return failed(data.outcome, typeof data.error === 'string' ? data.error : data.outcome);
    if (!(response.status >= 200 && response.status < 300)) return failed('unavailable', 'binding outcome disagreed with HTTP status');
    const descriptor = acceptDescriptor(data.descriptor);
    if (!descriptor || !plainObject(data.binding)) return failed('unavailable', 'invalid protocol data');
    return {outcome: 'ok', descriptor, binding: data.binding, error: null};
  }

  function pageUrl(binding, {cursor, range} = {}) {
    let path, query;
    if (binding.backend === 'opencode' && typeof binding.sessionRef === 'string') {
      path = '/api/opencode/events'; query = new URLSearchParams({id: binding.sessionRef});
    } else if (binding.backend === 'history' && typeof (binding.key || binding.sessionKey) === 'string') {
      path = '/api/history/events'; query = new URLSearchParams({key: binding.key || binding.sessionKey});
    } else if (typeof binding.sessionRef === 'string' && typeof binding.scopeRef === 'string') {
      path = '/api/claude/events'; query = new URLSearchParams({sessionRef: binding.sessionRef, scopeRef: binding.scopeRef});
    } else return null;
    if (binding.fileEpoch) query.set('fileEpoch', binding.fileEpoch);
    if (range) query.set('fromSeq', String(range.fromSeq));
    else if (cursor) query.set('cursor', cursor);
    else if (path === '/api/claude/events' && binding.leafRef) query.set('leafRef', binding.leafRef);
    return path + '?' + query;
  }

  // @beacon[
  //   id=opc-conversation@createConversationReader,
  //   slice_labels=opc-conversation,opc-pane,
  //   kind=ast,
  //   comment=Fetches and normalizes one declared page or resolves one identity. Desktop supplies its existing bounded text transport; the conversation model owns continuation and publication.,
  // ]
  function createConversationReader(options) {
    const transport = options && options.fetch || root.fetch;
    return {normalizePage, resolveBinding: (identity, scope) => resolveBinding(identity, scope, {fetch: transport, signal: options && options.signal}), classifyTransport, classifyGap, isTerminalHistory,
      async read(request) {
        const binding = request && request.binding || {};
        const url = request && request.url || binding.url || pageUrl(binding, request);
        if (typeof url !== 'string' || typeof transport !== 'function') throw readError('unavailable', 'invalid read request');
        const response = await transport(url, {cache: 'no-store', signal: request.signal});
        const text = await response.text();
        let data;
        try { data = JSON.parse(text); } catch (_) { throw readError('unavailable', 'invalid protocol data'); }
        const classified = classifyTransport(response.status, data);
        if (classified.outcome !== 'ok') throw readError(classified.outcome, classified.error || (classified.httpStatus >= 400 ? 'HTTP ' + classified.httpStatus : classified.serverStatus || classified.outcome),
          {httpStatus: classified.httpStatus, serverStatus: classified.serverStatus, code:classified.httpStatus, status:classified.serverStatus});
        if (options?.includeEnvelope && binding.backend && data && data.backend !== binding.backend) throw readError('unavailable', 'wrong history schema/backend');
        const page = normalizePage(data, {backend: binding.backend, source: binding.source, sessionRef: binding.sessionRef, scopeRef: binding.scopeRef,
          epoch: binding.fileEpoch || binding.epoch, executionId: binding.executionId, generation: binding.generation,
          fromSeq: request.range && request.range.fromSeq, page: true});
        return options?.includeEnvelope ? {...page, envelope:data} : page;
      }};
  }

  const api = {createConversationReader, normalizePage, resolveBinding, classifyTransport, classifyGap, isTerminalHistory, pageUrl};
  if (typeof module === 'object' && module.exports) module.exports = api;
  root.opcConversationReader = api;
})(typeof globalThis !== 'undefined' ? globalThis : this);
