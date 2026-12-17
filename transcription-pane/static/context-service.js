/* One Refine context service, for both devices and every caller (U31; contract C10).
 *
 * Every read a caller asks for goes to the network: this module holds no data between calls -- no
 * map or set, no storage, no timer, no page state -- so a note or a Reply that once said
 * "conversation unavailable" reads again on its next job, and context grown by new chat is never
 * served stale. The identity and the choice are copied at the call, before the first await, so a
 * caller that changes them afterwards changes nothing about the read in flight.
 *
 * A transport is (url, { signal, pin }) => the parsed JSON body. Each device injects its own:
 * the desktop's Claude transport keeps its 8 MiB cap and claudeReadError; the phone's keeps
 * request() with its existing budgets; the OpenCode journal keeps its own req; a missing one is
 * the same-origin fetch below. The service never wraps or replaces a transport's error: callers
 * read its status, code and data (the desktop's refineTargetLost, the phone's stale codes).
 *
 * Every read answers one ContextSlice: the reply's own fields, then contextSlice, identity,
 * subjectItemKey, backend, mode, budget, historyMode, turns, users, boundaries, sourceWitness,
 * proseBlocks, utf16Ends, exclusions, readAt and at.
 *
 * The per-source facts, as they stand when this service is introduced:
 * - Claude host (desktop and phone; ClaudeFacade.context): prose admitted by the server's one rule
 *   -- genuine user and assistant words, settled, body stored -- so tools, thinking, notices,
 *   metadata and still-streaming rows never enter. The witness is claude-host: target ref,
 *   execution, generation, leaf ref, file epoch and context identity. The server keeps the
 *   append-tolerant frozen-prefix check: growth while Refine thinks answers, a rewritten prefix or
 *   a new generation is refused. Prefix boundary: rows read, index revision. UTF-16 ends come from
 *   HistoryBlocks.
 * - Claude native (desktop only; ClaudeReader.context): the same route and the same one rule. Its
 *   witness is claude-native, an exact match of target ref, store, session, scope, leaf ref, file
 *   epoch and leaf uuid, with no append tolerance and no prefix boundary. UTF-16 ends from
 *   HistoryBlocks.
 * - OpenCode Manager (both devices; OpenCodeManagers.context): the one history loop under the same
 *   one rule. Its witness is opencode-manager: the target compared by the journal's `same` at call
 *   time. The reply's whole-text hash is never compared, never put in the witness and is no gate
 *   (append growth would change it). No prefix boundary; UTF-16 ends from HistoryBlocks.
 * - OpenCode session (the desktop's OpenCode-mode target; OpenCodeManagers.session_context): the
 *   same loop and admission without a Manager witness. Its witness is the session id. No prefix
 *   boundary; UTF-16 ends from HistoryBlocks.
 * - Note item and Reply turn (GET /api/item-stars/note-context, readAroundTurn): the same one rule
 *   on the server, with still-streaming rows excluded. Their witness is the item's identity only,
 *   with no read. Prefix boundary: the note's before share (80% back from the item; whole: all);
 *   its after share (20%, at most 10 KiB) is head-cropped. UTF-16 ends come from HistoryBlocks.
 * - Session note (the same route with a session key, readSessionNoteHistory): the same one rule
 *   and the whole budget before, newest turn first. Its witness is the session's identity only.
 *   UTF-16 ends come from HistoryBlocks.
 */
'use strict';
(function (root) {
  const SCHEMA = 1;

  async function defaultTransport(url, { signal } = {}) {
    const response = await fetch(url, { cache: 'no-store', credentials: 'same-origin', signal });
    let data;
    try {
      data = await response.json();
    } catch (error) {
      const failure = new Error('HTTP ' + response.status);
      failure.status = response.status;
      throw failure;
    }
    if (!response.ok) {
      const failure = new Error((data && (data.error || data.message)) || 'HTTP ' + response.status);
      failure.status = response.status;
      failure.code = data && data.status;
      failure.data = data;
      throw failure;
    }
    return data;
  }

  function utf8Bytes(text) { return new TextEncoder().encode(text).length; }

  async function programTransport(body, { signal } = {}) {
    const response = await fetch('/api/boom', { method: 'POST', cache: 'no-store', credentials: 'same-origin', signal,
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const data = await response.json();
    if (!response.ok) throw new Error(data?.error || 'HTTP ' + response.status);
    return data;
  }

  function captured(source) {
    if (!source || typeof source !== 'object') return source;
    const copy = { ...source };
    if (source.target && typeof source.target === 'object') copy.target = { ...source.target };
    return copy;
  }

  function capturedChoice(choice) {
    return choice && typeof choice === 'object'
      ? { mode: choice.mode, budgetBytes: choice.budgetBytes }
      : { mode: undefined, budgetBytes: undefined };
  }

  function slice(data, identity, mode, budgetBytes, witness) {
    const hints = Array.isArray(data.historyBoundaries) ? data.historyBoundaries : [];
    const turns = Number.isSafeInteger(data.turns) && data.turns >= 0 ? data.turns : hints.length;
    const users = Number.isSafeInteger(data.users) && data.users >= 0 ? data.users : 0;
    const readAt = Number.isSafeInteger(data.readAt) && data.readAt >= 0 ? data.readAt : Date.now();
    return {
      ...data,
      contextSlice: 1,
      identity,
      subjectItemKey: null,
      backend: identity.backend,
      mode,
      budget: mode === 'budgeted' ? budgetBytes : null,
      historyMode: mode,
      turns,
      users,
      boundaries: { before: { turns, bytes: data.bytes }, after: { turns: 0, bytes: 0 } },
      sourceWitness: witness,
      proseBlocks: hints.map(block => block?.id),
      utf16Ends: hints.map(block => block?.end),
      exclusions: data.exclusions || [],
      readAt,
      at: new Date(readAt),
    };
  }

  function noneSlice(identity) {
    const readAt = Date.now();
    return {
      contextSlice: 1,
      identity,
      subjectItemKey: null,
      backend: identity?.backend ?? null,
      mode: 'none',
      budget: null,
      text: '',
      bytes: 0,
      turns: 0,
      users: 0,
      historyMode: 'none',
      historyBoundaries: [],
      boundaries: { before: { turns: 0, bytes: 0 }, after: { turns: 0, bytes: 0 } },
      sourceWitness: { kind: 'none' },
      proseBlocks: [],
      utf16Ends: [],
      exclusions: [],
      readAt,
      at: new Date(readAt),
    };
  }

  // 'mode' is the history-mode mismatch message; 'engine' a target that names no known engine; 'identity' is every
  // other refusal.
  function claudeVerdict(data, target, targetRevision, mode, budgetBytes) {
    if (!data || typeof data !== 'object') return 'identity';
    if (data.schemaVersion === 1 && data.historyMode !== undefined && data.historyMode !== mode) return 'mode';
    // The engine is what the captured target states about itself, never a guess from the id it happens to carry.
    const expectedBackend = target?.backend === 'claude' || target?.backend === 'antigravity' ? target.backend : null;
    if (!expectedBackend) return 'engine';
    if (data.schemaVersion !== 1 || data.backend !== expectedBackend || data.status !== 'stored') return 'identity';
    if (data.targetRevision !== targetRevision) return 'identity';
    if (typeof data.text !== 'string' || data.bytes !== utf8Bytes(data.text)) return 'identity';
    if (mode === 'budgeted' && !(data.bytes <= budgetBytes)) return 'identity';
    if (data.scope !== undefined && data.scope !== 'main') return 'identity';
    if (data.targetRef !== target.targetRef) return 'identity';
    for (const key of ['turns', 'users', 'readAt']) {
      if (data[key] !== undefined && !(Number.isSafeInteger(data[key]) && data[key] >= 0)) return 'identity';
    }
    if (data.turns !== undefined && data.users !== undefined && data.users > data.turns) return 'identity';
    if (target.source === 'host') {
      if (data.source !== 'host' || data.executionId !== target.executionId || data.generation !== target.generation) return 'identity';
      for (const key of ['leafRef', 'fileEpoch', 'contextIdentity']) {
        if (typeof data[key] !== 'string' || !data[key]) return 'identity';
      }
      if (!(data.leafUuid === null || (typeof data.leafUuid === 'string' && /^[0-9a-f-]{36}$/i.test(data.leafUuid)))) return 'identity';
      for (const key of ['storeRef', 'sessionRef', 'scopeRef']) {
        if (typeof target[key] === 'string' && data[key] !== target[key]) return 'identity';
      }
    } else {
      for (const key of ['storeRef', 'sessionRef', 'scopeRef', 'leafRef', 'fileEpoch', 'leafUuid']) {
        if (data[key] !== target[key]) return 'identity';
      }
    }
    return 'ok';
  }

  function claudeWitness(target, data) {
    return target.source === 'host'
      ? { kind: 'claude-host', targetRef: data.targetRef, executionId: data.executionId, generation: data.generation,
          leafRef: data.leafRef, fileEpoch: data.fileEpoch, contextIdentity: data.contextIdentity }
      : { kind: 'claude-native', targetRef: data.targetRef, storeRef: data.storeRef, sessionRef: data.sessionRef,
          scopeRef: data.scopeRef, leafRef: data.leafRef, fileEpoch: data.fileEpoch, leafUuid: data.leafUuid };
  }

  function contextUrl(path, parts, mode, budgetBytes) {
    const query = parts.slice();
    query.push('historyMode=' + encodeURIComponent(mode));
    if (mode === 'budgeted') query.push('budgetBytes=' + encodeURIComponent(String(budgetBytes)));
    return path + '?' + query.join('&');
  }

  function opencodeRefusal() { return new Error('OpenCode Refine context identity/schema mismatch; original retained'); }

  function opencodeAccepted(data, mode) {
    return !!data && typeof data === 'object' && data.historyMode === mode && typeof data.text === 'string' &&
      data.bytes === utf8Bytes(data.text) && Array.isArray(data.historyBoundaries);
  }

  // @beacon[
  //   id=opc-conversation@opcContextService.create,
  //   slice_labels=opc-conversation,opc-pane,
  //   kind=ast,
  //   comment=One page-side Refine context service: conversation and note readers plus an additive readProgram provider for Boom questions, over injected per-device transports. Existing readers and their snapshot validation keep their own behavior. No data is held between calls; each job captures its identity and choice before the first await and answers the shared ContextSlice shape.,
  // ]
  function create(transports = {}) {
    const given = transports || {};
    const claude = typeof given.claude === 'function' ? given.claude : defaultTransport;
    const opencode = typeof given.opencode === 'function' ? given.opencode : defaultTransport;
    const note = typeof given.note === 'function' ? given.note : defaultTransport;
    const program = typeof given.program === 'function' ? given.program : programTransport;

    // @beacon[
    //   id=opc-pane@readProgramContext,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Best-effort Refine context for one Boom question: read that program through the existing Boom bridge, using its standing account and card, never the selected Manager. On a failed bridge read try the existing card route. Whole or UTF-8-budgeted text has a program-only witness; no cache, model override or change to conversation providers.,
    // ]
    async function readProgram(handle, choice, { signal } = {}) {
      const identity = { backend: 'program', handle: String(handle) }, selected = capturedChoice(choice);
      if (selected.mode === 'none') return noneSlice(identity);
      let entry = null, unavailable = null;
      try {
        const data = await program({ schemaVersion: 1, mode: 'program', handle: identity.handle, refresh: false }, { signal });
        entry = data?.entries?.find(row => row.handle === identity.handle) || null;
      } catch (error) {
        if (signal?.aborted) throw error;
        unavailable = error.message || 'program context unavailable';
      }
      let card = entry?.card;
      if (!card) {
        try {
          const core = /^\[ap:([a-z0-9]{6})\]$/i.exec(identity.handle)?.[1];
          if (core) {
            const data = await note('/api/program-cards?core=' + encodeURIComponent(core), { signal });
            card = data?.program || data?.card || null;
          }
        } catch (error) { if (signal?.aborted) throw error; }
      }
      const summary = entry?.detail?.summary, blocks = [];
      if (summary?.status === 'ready' && typeof summary.text === 'string' && summary.text.trim())
        blocks.push('Standing account' + (summary.at ? ' · written ' + new Date(summary.at).toISOString() : '') + '\n' + summary.text);
      for (const [key, label] of [['purpose', 'Purpose'], ['result', 'Result'], ['owed', 'Owed']]) {
        const part = card?.[key], words = key === 'owed' ? part?.items?.join('\n') : part?.text;
        if (words) blocks.push('Card · ' + label + '\n' + words);
      }
      let text = blocks.length ? 'Program ' + identity.handle + (entry?.title ? ' · ' + entry.title : '') + '\n\n' + blocks.join('\n\n') : '';
      const mode = selected.mode === 'budgeted' ? 'budgeted' : 'whole';
      const budget = selected.budgetBytes;
      if (mode === 'budgeted' && Number.isFinite(budget) && utf8Bytes(text) > budget) {
        let kept = '', bytes = 0;
        for (const point of text) { const n = utf8Bytes(point); if (bytes + n > budget) break; kept += point; bytes += n; }
        text = kept;
      }
      return slice({ text, bytes: utf8Bytes(text), turns: blocks.length, users: 0, historyBoundaries: [],
        unavailable: text ? null : unavailable || 'No standing account or card is available yet.' },
      identity, mode, budget, { kind: 'program', handle: identity.handle });
    }

    async function readConversation(identity, choice, { signal } = {}) {
      const source = captured(identity);
      const selected = capturedChoice(choice);
      if (selected.mode === 'none') return noneSlice(source);
      if (source && (source.backend === 'claude' || source.backend === 'antigravity')) {
        const target = source.target || {}, mode = selected.mode;
        const url = contextUrl('/api/claude/context', [
          'targetRef=' + encodeURIComponent(target.targetRef),
          'targetRevision=' + encodeURIComponent(String(source.targetRevision)),
        ], mode, selected.budgetBytes);
        const data = await claude(url, { signal });
        const verdict = claudeVerdict(data, target, source.targetRevision, mode, selected.budgetBytes);
        if (verdict === 'mode') {
          throw new Error('Claude context history mode mismatch (' + data.historyMode + ' while ' + mode + ' was requested); original retained');
        }
        if (verdict === 'engine') throw new Error('Claude context target names no engine (backend); original retained');
        if (verdict !== 'ok') throw new Error('Claude context identity/epoch/schema mismatch; original retained');
        return slice(data, source, mode, selected.budgetBytes, claudeWitness(target, data));
      }
      if (source && source.backend === 'opencode') {
        const target = source.target || {}, mode = selected.mode;
        const url = contextUrl('/api/opencode/context', [
          'id=' + encodeURIComponent(target.sessionId),
          'witness=' + encodeURIComponent(target.witness),
        ], mode, selected.budgetBytes);
        const data = await opencode(url, { signal });
        if (!opencodeAccepted(data, mode) || !root.opcOpenCodeManager.same(data.target, target)) throw opencodeRefusal();
        return slice(data, source, mode, selected.budgetBytes, { kind: 'opencode-manager', target: data.target });
      }
      if (source && source.backend === 'opencode-session') {
        const sessionId = source.sessionId, mode = selected.mode;
        const url = contextUrl('/api/opencode/context', ['id=' + encodeURIComponent(sessionId)], mode, selected.budgetBytes);
        const data = await opencode(url, { signal });
        if (!opencodeAccepted(data, mode) || data.sessionId !== sessionId) throw opencodeRefusal();
        return { ...slice(data, source, mode, selected.budgetBytes, { kind: 'opencode-session', sessionId }), sid: sessionId };
      }
      throw new Error('unknown context source');
    }

    // The note route's own two answers: a 404 with no named error is an older pane server, and a
    // 200 that is not schema 1 is refused by its own word. A slice that says `unavailable` is not
    // an error; it is answered as the slice it is, never kept.
    async function noteRead(url, signal) {
      let data;
      try {
        data = await note(url, { signal });
      } catch (error) {
        if (error && error.status === 404 && !(error.data && error.data.error)) throw new Error('this pane server is older');
        throw error;
      }
      if (!data || data.schemaVersion !== 1) throw new Error((data && data.error) || 'HTTP 200');
      return data;
    }

    // One shape for both note reads: the route's own fields, then the item's or the session's
    // identity, its before/after boundaries and its identity-only witness. The note route always
    // receives the budget bytes; it divides them into its own before and after shares.
    function noteSlice(data, identity, mode, selected, witness) {
      const hints = Array.isArray(data.historyBoundaries) ? data.historyBoundaries : [];
      return {
        ...data,
        contextSlice: 1,
        identity,
        subjectItemKey: identity.kind === 'item' ? identity.itemKey : null,
        mode,
        budget: mode === 'budgeted' ? selected.budgetBytes : null,
        boundaries: {
          before: { turns: data.historyTurns, bytes: data.historyBytes },
          after: { turns: data.afterTurns, bytes: data.afterBytes },
        },
        sourceWitness: witness,
        proseBlocks: hints.map(block => block?.id),
        utf16Ends: hints.map(block => block?.end),
        exclusions: data.unavailable ? [{ uuid: null, reason: data.unavailable }] : [],
        readAt: data.readAt,
        at: new Date(data.readAt),
      };
    }

    async function readAroundTurn(itemKey, choice, { ref = null, whole = false, surroundings = false, signal } = {}) {
      const selected = capturedChoice(choice);
      const mode = surroundings ? 'whole' : (selected.mode === 'budgeted' ? 'budgeted' : 'whole');
      const parts = ['key=' + encodeURIComponent(itemKey)];
      if (ref) parts.push('ref=' + encodeURIComponent(ref));
      if (whole) parts.push('subject=whole');
      if (surroundings) parts.push('surroundings=whole');
      parts.push('historyMode=' + encodeURIComponent(mode));
      parts.push('budgetBytes=' + encodeURIComponent(String(selected.budgetBytes)));
      const data = await noteRead('/api/item-stars/note-context?' + parts.join('&'), signal);
      const witness = { kind: 'item', itemKey, conversation: data.conversation ?? null, completeness: data.completeness ?? null };
      return noteSlice(data, { kind: 'item', itemKey, ref, whole, surroundings }, mode, selected, witness);
    }

    async function readSessionNoteHistory(sessionKey, choice, { signal } = {}) {
      const selected = capturedChoice(choice);
      const mode = selected.mode === 'budgeted' ? 'budgeted' : 'whole';
      const url = '/api/item-stars/note-context?key=' + encodeURIComponent(sessionKey) +
        '&historyMode=' + encodeURIComponent(mode) +
        '&budgetBytes=' + encodeURIComponent(String(selected.budgetBytes));
      const data = await noteRead(url, signal);
      const witness = { kind: 'session', sessionKey, conversation: data.conversation ?? null };
      return noteSlice(data, { kind: 'session', sessionKey }, mode, selected, witness);
    }

    // @beacon[
    //   id=opc-conversation@validateSnapshot,
    //   slice_labels=opc-conversation,opc-pane,
    //   kind=ast,
    //   comment=Validate each context slice by its existing source witness: Claude host reads the append-tolerant frozen pin with U11's fields and stale errors (an index still verifying the transcript is an honest, non-stale unknown, never a changed context), native Claude keeps its exact twelve-field match, and OpenCode and note identities compare without a read. No whole-text hash, completeness or availability gate, timer or stored context.,
    // ]
    async function validateSnapshot(slice, selected, { signal } = {}) {
      const witness = { ...slice?.sourceWitness }, target = captured(selected);
      if (witness.kind === 'claude-host') {
        if (!['leafRef', 'fileEpoch', 'contextIdentity'].every(key =>
          typeof witness[key] === 'string' && witness[key])) {
          throw new Error('Claude frozen context pin missing; text kept');
        }
        const query = new URLSearchParams({
          targetRef: target.targetRef, leafRef: witness.leafRef, fileEpoch: witness.fileEpoch,
        });
        let data;
        try {
          data = await claude('/api/claude/events?' + query, { signal, pin: true });
        } catch (error) {
          if (['changed-context', 'stale-generation', 'stale-epoch', 'stale'].includes(error?.code)) {
            Object.assign(error, { stale: true });
          }
          throw error;
        }
        const info = data?.targetInfo;
        if (!info || typeof info !== 'object') throw new Error('Claude frozen context witness missing; text kept');
        const changed = () => Object.assign(new Error('Claude frozen context changed; text kept'), { stale: true });
        if (!['source', 'executionId', 'generation', 'uuid', 'role'].every(key => info[key] === target[key]) ||
            (typeof target.backend === 'string' && typeof info.backend === 'string' && info.backend !== target.backend) ||
            info.scope !== (target.scope || 'main')) {
          throw changed();
        }
        // The server's index status: still verifying or indexing the transcript, its read names no pin. That is
        // an honest unknown, never a changed context, so it is not stale and nothing is retried here.
        if (['validating', 'indexing', 'source-limit'].includes(info.status)) {
          throw new Error('Claude transcript still being verified; text kept');
        }
        if (!['leafRef', 'fileEpoch', 'contextIdentity'].every(key => info[key] === witness[key])) throw changed();
        return true;
      }
      if (witness.kind === 'claude-native') {
        const query = new URLSearchParams({ targetRef: target.targetRef });
        const data = await claude('/api/claude/events?' + query, { signal, pin: true });
        const info = data?.targetInfo;
        if (!['targetRef', 'storeRef', 'sessionRef', 'scopeRef', 'leafRef', 'fileEpoch',
          'uuid', 'leafUuid', 'scope', 'source', 'executionId', 'generation'].every(key => info?.[key] === target[key])) {
          throw new Error('Claude source/path/epoch changed; original retained');
        }
        return true;
      }
      if (witness.kind === 'opencode-manager') {
        if (!root.opcOpenCodeManager.same(witness.target, target)) {
          throw Object.assign(new Error('OpenCode Manager witness changed; original retained'), { stale: true });
        }
        return true;
      }
      if (witness.kind === 'opencode-session') {
        if (witness.sessionId !== (target?.sessionId ?? target?.id)) {
          throw new Error('OpenCode context target changed; original retained');
        }
        return true;
      }
      if (witness.kind === 'item' || witness.kind === 'session') {
        const key = witness.kind === 'item' ? 'itemKey' : 'sessionKey';
        if (witness[key] !== target?.[key]) throw new Error('note context target changed; text kept');
        return true;
      }
      if (witness.kind === 'none') return true;
      throw new Error('unknown context source');
    }

    return Object.freeze({ readConversation, readAroundTurn, readSessionNoteHistory, validateSnapshot, readProgram });
  }

  root.opcContextService = Object.freeze({ create, SCHEMA });
})(globalThis);
