/* The one browser semantic row projection (C2 → C5). App metadata supplies its vocabulary; no DOM, storage, network or clock. */
(function (root) {
  'use strict';
  // The server's semantic-kind vocabulary (app_metadata.semantic_kinds), read at call time; this file keeps no copy of it.
  const meta = () => (typeof globalThis.opcAppMetadata?.get === 'function' ? globalThis.opcAppMetadata.get() : globalThis.opcAppMetadata);
  const semanticKinds = () => meta().semantic_kinds;

  // A line-for-line mirror of conversation_rows.semantic_kind, for rows from before U12 (lean, History, old envelopes).
  function legacySemanticKind(r) {
    const kind = typeof r.kind === 'string' && r.kind ? r.kind : 'unknown';
    if (kind === 'user' || kind === 'assistant') {
      if (r.isMeta === true) return 'meta';
      let empty = Number.isSafeInteger(r.textBytes) && r.textBytes <= 0 && (r.text == null || !String(r.text).trim());
      if (!empty && typeof r.text === 'string' && !Number.isSafeInteger(r.textBytes)) empty = r.text === '';
      return empty && Array.isArray(r.calls) && r.calls.length ? 'toolCarrier' : kind;
    }
    if (kind === 'task' || kind === 'system' || kind === 'shell') return kind;
    if (kind === 'result') return 'receipt';
    if (['synthetic','attachment','metadata','replay','diagnostic'].includes(kind)) return 'meta';
    return 'unknown';
  }

  // A mirror of conversation_rows.has_genuine_prose: unavailable genuine prose is still prose.
  function legacyHasProse(r) {
    if ((r.kind !== 'user' && r.kind !== 'assistant') || r.isMeta === true) return false;
    if (typeof r.text === 'string') return !!r.text.trim();
    return r.text == null && Number.isSafeInteger(r.textBytes) && r.textBytes > 0;
  }

  // OpenCode display facts for the classifier: what an unusual row is (labelled, never hidden), and the quiet
  // one-line marker of a block with nothing readable (empty, encrypted-only or still-loading reasoning; a
  // started step with no part yet), which a later readable body replaces in place under the same key.
  function ocFacts(r, calls) {
    const blocks = Array.isArray(r.thinking) ? r.thinking : [], readable = b => b?.availability === 'stored' && typeof b.text === 'string' && b.text.length > 0;
    const prose = typeof r.text === 'string' && !!r.text.trim();
    let quiet = null;
    if (r.kind === 'assistant' && !calls && blocks.length && !prose && !blocks.some(readable))
      quiet = blocks.some(b => b?.availability === 'redacted') || r.originKind === 'encrypted-reasoning' ? 'Thinking · encrypted; no readable text' :
        blocks.some(b => b?.streaming === true) ? 'Thinking · loading' : blocks.some(b => b?.availability === 'omitted') ? 'Thinking · omitted' :
        blocks.some(b => b?.availability === 'body-limit') ? 'Thinking · too large to show (body-limit)' : 'Thinking · empty';
    else if (r.kind === 'assistant' && r.originKind === 'assistant-empty' && !calls && !blocks.length) quiet = 'Step started · no content recorded' + (r.partial === true ? ' yet' : '');
    const known = {synthetic:'synthetic message',system:'system message',skill:'skill',shell:'shell'};
    const what = r.status === 'response-limit' ? String(r.kind) + ' · too large to show here' :
      Object.hasOwn(known, r.kind) ? known[r.kind] :
      r.kind === 'assistant' && r.originKind === 'future-part' ? 'unknown part · ' + r.originKind :
      r.kind === 'assistant' && r.originKind === 'tool' ? 'tool · not inspectable (no unique part id)' :
      r.kind === 'assistant' && r.isMeta === true ? String(r.originKind || 'recorded detail') :
      !['user','assistant','result','task'].includes(r.kind) ? 'unknown message type · ' + String(r.kind) : null;
    return {quiet, what, origin:typeof r.originKind === 'string' ? r.originKind : null};
  }

  // @beacon[
  //   id=opc-conversation@projectEvent,
  //   slice_labels=opc-conversation,opc-pane,opc-app-surface,
  //   kind=ast,
  //   comment=The one pure browser row projection: a server-declared semanticKind (opcAppMetadata.semantic_kinds) and typed prose verbatim when present, a line-for-line mirror of conversation_rows otherwise; today's desktop facts plus prose/thinking/call availability, live item and call stars, display policy (folding empty tool-result user and metadata frames silently) and round facts; no DOM, storage or network.,
  // ]
  function projectEvent(record, descriptor = {}) {
    const result = record.kind === 'result';
    const calls = Array.isArray(record.calls) ? record.calls.length : 0;
    const orphans = Array.isArray(record.orphanResults) ? record.orphanResults.length : 0;
    const thinking = result ? 0 : Array.isArray(record.thinking) ? record.thinking.length : 0;
    const empty = record.kind === 'task' || (!result && record.partial !== true && typeof record.text === 'string' && !record.text.trim() && !calls && !thinking && !orphans);
    const tail = result ? undefined : typeof record.textEnd === 'string' ? record.textEnd
      : typeof record.text === 'string' && (record.text.length > 2000 || descriptor.history === true && record.text.length === 2000) ? record.text.slice(-600) : undefined;
    const facts = {
      kind:record.kind, result, empty, partial:record.partial === true, calls, thinking,
      text:!result && (typeof record.text !== 'string' || !!record.text.trim()),
      toolResults:Number.isSafeInteger(record.toolResults) ? record.toolResults : null,
      oc:descriptor.backend === 'opencode' ? ocFacts(record, calls) : null,
      uuid:typeof record.uuid === 'string' && record.uuid ? record.uuid : null, time:record.time,
      head:typeof record.text === 'string' && !result ? record.text.slice(0, 2000) : '', tail,
      receipt:result ? record.receipt || {} : null, turnEnd:typeof record.turnEnd === 'string' ? record.turnEnd : null, runId:typeof record.runId === 'string' ? record.runId : null,
      star:record.star && typeof record.star === 'object' ? record.star : null,
      ...(record.isMeta === true ? {isMeta:true} : {}), ...(typeof record.originKind === 'string' ? {originKind:record.originKind} : {}),
      keys:[record.star?.key, ...(Array.isArray(record.calls) ? record.calls.map(call => call?.star?.key) : [])].filter(key => typeof key === 'string'),
    };
    // The declared vocabulary is the server's: a record's semanticKind is accepted only when the page was told that
    // kind exists, and its typed prose only when the kind, availability and hasProse fact are all present.
    const declared = typeof record.semanticKind === 'string' && semanticKinds().includes(record.semanticKind);
    const server = declared && record.prose && typeof record.prose === 'object'
      && (record.prose.availability === 'stored' || record.prose.availability === 'unavailable') && typeof record.prose.hasProse === 'boolean';
    const semanticKind = declared ? record.semanticKind : legacySemanticKind(record);
    const availability = server ? record.prose.availability : typeof record.text === 'string' ? 'stored' : 'unavailable';
    const hasProse = server ? record.prose.hasProse : legacyHasProse(record);
    const prosaic = (semanticKind === 'user' || semanticKind === 'assistant') && hasProse && availability === 'stored';
    const thinkingBlocks = (result ? [] : Array.isArray(record.thinking) ? record.thinking : []).filter(b => b && typeof b === 'object').map(b => ({
      blockIndex:b.blockIndex,
      availability:typeof b.availability === 'string' ? b.availability : 'unknown',
      streaming:b.streaming === true,
      bytes:Number.isSafeInteger(b.textBytes) ? b.textBytes : null,
      readable:b.availability === 'stored' && typeof b.text === 'string' && b.text.length > 0,
    }));
    const callItems = (Array.isArray(record.calls) ? record.calls : []).filter(c => c && typeof c === 'object').map(c => ({
      id:typeof c.id === 'string' ? c.id : null,
      block:Number.isSafeInteger(c.block) ? c.block : null,
      callRef:typeof c.callRef === 'string' ? c.callRef : null,
      name:typeof c.name === 'string' ? c.name : null,
      status:typeof c.status === 'string' ? c.status : null,
      star:c.star && typeof c.star === 'object' ? c.star : null,
      inputBytes:Number.isSafeInteger(c.inputBytes) ? c.inputBytes : null,
      outputBytes:Number.isSafeInteger(c.outputBytes) ? c.outputBytes : null,
    }));
    const display = {
      markdown:prosaic && record.partial !== true,
      copy:!result && prosaic && typeof record.text === 'string' && !!record.text.trim(),
      silent:empty && ((record.kind === 'user' && facts.toolResults !== 0) || (record.kind === 'metadata' && facts.toolResults > 0)),
      role:empty ? 'flag' : result ? 'receipt' :
        semanticKind === 'user' ? 'user' : semanticKind === 'meta' ? 'meta' : semanticKind === 'toolCarrier' ? 'toolCarrier' :
        semanticKind === 'assistant' ? 'assistant' : semanticKind === 'task' ? 'task' : 'other',
    };
    // Rounds text: role-shaped metadata (isMeta on a user or assistant row) is blank, so it never becomes a message, reply or read key; native notices (synthetic, system, skill, shell, task) keep their head for the wake label.
    const round = {
      kind:facts.kind, uuid:facts.uuid, time:facts.time, text:facts.isMeta === true && (facts.kind === 'user' || facts.kind === 'assistant') ? '' : facts.head, partial:facts.partial,
      calls:facts.calls, receipt:facts.receipt, turnEnd:facts.turnEnd, runId:facts.runId, star:facts.star, keys:facts.keys,
      ...(facts.isMeta === true ? {isMeta:true} : {}), ...(typeof facts.originKind === 'string' ? {originKind:facts.originKind} : {}),
      ...(facts.tail !== undefined ? {end:facts.tail} : {}),
      content:!facts.empty && !!(facts.kind === 'user' ? facts.text : facts.kind === 'assistant'),
    };
    return {...facts,
      rowId:typeof record.rowId === 'string' && record.rowId ? record.rowId : facts.uuid,
      aliases:Array.isArray(record.aliases) ? record.aliases.filter(alias => typeof alias === 'string') : [],
      semanticKind, semanticSource:server ? 'server' : 'legacy',
      prose:{availability, hasProse, source:availability === 'stored' && hasProse && typeof record.text === 'string' ? record.text : null,
        bytes:Number.isSafeInteger(record.textBytes) ? record.textBytes : null},
      thinkingBlocks, callItems,
      model:typeof record.model === 'string' ? record.model : null, effort:typeof record.effort === 'string' ? record.effort : null,
      display, round,
    };
  }

  // SEMANTIC_KINDS stays only as a dynamic view of the server's declaration for legacy callers; nothing here keeps a list.
  const api = Object.freeze({projectEvent, get SEMANTIC_KINDS() { return semanticKinds(); }});
  if (typeof module === 'object' && module.exports) module.exports = api;
  root.opcConversationRow = api;
})(typeof globalThis !== 'undefined' ? globalThis : this);
