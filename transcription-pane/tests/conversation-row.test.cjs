const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
// conversation-selection.js: not executed here (source-text assertions only)
const vm = require('node:vm');
// The page's boot loader seam: the server's own semantic-kind vocabulary (app_metadata.build_metadata), never a mirror.
const {getMetadata, inject} = require('./_app_metadata_fixture.cjs');
inject();

const root = path.join(__dirname, '../static');
const asset = path.join(root, 'conversation-row.js');
const claude = {backend:'claude', history:false};
const opencode = {backend:'opencode', history:false};
const history = {backend:'opencode', history:true};
const answer = 'Done. **Café 🌱**';
const star = {key:'item:claude:cc-A@msg_7', ref:'row-ref'};
const tool = {id:'toolu_1', block:1, callRef:'c1', name:'Read', status:'stored', inputBytes:40, outputBytes:0,
  star:{key:'item:claude:cc-A@msg_7/toolu_1', ref:'call-item-ref'}};
const wire = (patch = {}) => ({recordRef:'r7', uuid:'u7', rowId:'u7', seq:7, kind:'assistant', scope:'main',
  status:'stored', time:1763830000.5, partial:false, text:answer, textBytes:Buffer.byteLength(answer),
  semanticKind:'assistant', prose:{availability:'stored', hasProse:true}, calls:[], thinking:[], orphanResults:[], ...patch});
function projection() {
  assert.ok(fs.existsSync(asset), 'interface absent: conversation-row.js');
  const api = require(asset);
  assert.equal(typeof api.projectEvent, 'function', 'interface absent: projectEvent export');
  return api;
}
function freeze(value) {
  if (value && typeof value === 'object' && !Object.isFrozen(value)) {
    for (const entry of Object.values(value)) freeze(entry);
    Object.freeze(value);
  }
  return value;
}

test('U24: projectEvent is one pure deterministic record projection', () => {
  const {projectEvent} = projection();
  const ctx = vm.createContext({TextEncoder});
  inject(ctx);
  vm.runInContext(fs.readFileSync(asset, 'utf8'), ctx);
  assert.equal(typeof ctx.opcConversationRow?.projectEvent, 'function', 'interface absent: browser export');
  const record = freeze(wire({star:{...star}, calls:[{...tool, star:{...tool.star}}]}));
  const descriptor = freeze({...claude});
  const original = JSON.stringify(record);
  const project = () => ctx.opcConversationRow.projectEvent(record, descriptor);
  const first = project();
  ctx.opcConversationRow.projectEvent(freeze(wire({uuid:'other', rowId:'other', model:'different'})), freeze({...history}));
  const second = project();
  assert.notEqual(second, first);
  assert.deepEqual(JSON.parse(JSON.stringify(second)), JSON.parse(JSON.stringify(first)));
  assert.deepEqual(JSON.parse(JSON.stringify(second)), JSON.parse(JSON.stringify(projectEvent(record, descriptor))));
  assert.equal(JSON.stringify(record), original);
});

test('U24: genuine prose comes from C2, including prose beside calls', () => {
  const {projectEvent} = projection();
  const input = wire({star, calls:[tool]});
  const settled = projectEvent(input, claude);
  assert.equal(settled.semanticKind, 'assistant');
  assert.equal(settled.semanticSource, 'server');
  assert.deepEqual(settled.prose, {availability:'stored', hasProse:true, source:answer, bytes:Buffer.byteLength(answer)});
  assert.equal(settled.display.markdown, true);
  assert.equal(settled.display.copy, true);
  assert.equal(settled.calls, 1);
  const partial = projectEvent({...input, partial:true, star:null}, claude);
  assert.equal(partial.partial, true);
  assert.equal(partial.prose.source, answer);
  assert.equal(partial.display.markdown, false);
  assert.equal(partial.star, null);
  const user = projectEvent(wire({kind:'user', semanticKind:'user', text:'Yes.', textBytes:4}), claude);
  assert.equal(user.display.role, 'user');
  assert.equal(user.prose.source, 'Yes.');
  assert.equal(user.display.markdown, true);
  for (const text of ['', ' \t\n']) {
    const empty = projectEvent(wire({text, textBytes:Buffer.byteLength(text), prose:{availability:'stored', hasProse:false}}), claude);
    assert.equal(empty.prose.source, null);
    assert.equal(empty.display.markdown, false);
    assert.equal(empty.display.copy, false);
  }
  // Controlled double: the two field groups deliberately disagree. It tests precedence, not a server input family.
  const authoritative = projectEvent({...input, semanticKind:'meta', prose:{availability:'stored', hasProse:false}, star:null}, claude);
  assert.equal(authoritative.semanticKind, 'meta');
  assert.equal(authoritative.semanticSource, 'server');
  assert.equal(authoritative.prose.hasProse, false);
  assert.equal(authoritative.display.markdown, false);
  assert.equal(authoritative.display.copy, false);
  const unavailable = projectEvent({...input, prose:{availability:'unavailable', hasProse:true}}, claude);
  assert.equal(unavailable.prose.availability, 'unavailable');
  assert.equal(unavailable.prose.source, null, 'legacy text cannot override server body availability');
});

test('U24: a custom semantic kind the server declares is accepted verbatim; an undeclared one is not', () => {
  const {projectEvent} = projection();
  const previous = globalThis.opcAppMetadata, meta = getMetadata();
  const payload = {...meta, semantic_kinds: [...meta.semantic_kinds, 'syntheticKind']};
  globalThis.opcAppMetadata = {get: () => payload, ready: async () => payload, ...payload};
  try {
    const projected = projectEvent({uuid: 'ev-1', semanticKind: 'syntheticKind', prose: {text: 'hello'}});
    assert.equal(projected.semanticKind, 'syntheticKind', 'the declared custom kind is kept verbatim');
    assert.ok(globalThis.opcConversationRow.SEMANTIC_KINDS.includes('syntheticKind'), 'the exported vocabulary follows the declaration');
    const undeclared = projectEvent({uuid: 'ev-2', kind: 'assistant', semanticKind: 'futureKind', text: 'x', textBytes: 1});
    assert.equal(undeclared.semanticKind, 'assistant', 'a kind the page was not told about is not guessed');
    assert.equal(undeclared.semanticSource, 'legacy');
  } finally { globalThis.opcAppMetadata = previous; }
});

test('U24: unavailable prose retains identity and is not empty or readable', () => {
  const {projectEvent} = projection();
  const input = wire({model:'claude-opus-5-5', effort:'high', star, calls:[tool], turnEnd:'cancelled', runId:'run-7'});
  const before = projectEvent(input, claude);
  const limited = projectEvent({...input, status:'response-limit', text:null, textBytes:9000000, bodyBytes:9000400, limitBytes:8388608,
    prose:{availability:'unavailable', hasProse:true},
    thinking:[{blockIndex:0, availability:'body-limit', streaming:false, text:'', textBytes:41}]}, claude);
  assert.deepEqual(limited.prose, {availability:'unavailable', hasProse:true, source:null, bytes:9000000});
  for (const name of ['rowId', 'uuid', 'semanticKind', 'time', 'model', 'effort', 'star', 'callItems', 'turnEnd', 'runId', 'keys'])
    assert.deepEqual(limited[name], before[name], name);
  assert.equal(limited.display.markdown, false);
  assert.equal(limited.display.copy, false);
  const unwitnessed = projectEvent(wire({text:null, textBytes:null, prose:{availability:'unavailable', hasProse:false}}), claude);
  assert.deepEqual(unwitnessed.prose, {availability:'unavailable', hasProse:false, source:null, bytes:null});
  const limitedCarrier = projectEvent(wire({text:null, textBytes:0, semanticKind:'toolCarrier', calls:[tool],
    prose:{availability:'unavailable', hasProse:false}}), claude);
  assert.equal(limitedCarrier.semanticKind, 'toolCarrier');
  assert.equal(limitedCarrier.prose.hasProse, false);
  assert.deepEqual(limitedCarrier.callItems[0].star, tool.star);
});

test('U24: thinking availability survives without becoming reply prose', () => {
  const {projectEvent} = projection();
  const opaque = 'opaque thinking sentinel';
  const cases = [
    {availability:'stored', streaming:false, text:'plan', textBytes:4, readable:true},
    {availability:'stored', streaming:true, text:'', textBytes:0, readable:false},
    {availability:'stored', streaming:false, text:'', textBytes:0, readable:false},
    {availability:'omitted', streaming:false, text:opaque, textBytes:23, readable:false},
    {availability:'redacted', streaming:false, text:opaque, textBytes:null, readable:false},
    {availability:'body-limit', streaming:false, text:opaque, textBytes:55, readable:false},
    {availability:'future-availability', streaming:false, text:opaque, textBytes:null, readable:false}
  ];
  for (const [blockIndex, {readable, ...block}] of cases.entries()) {
    const result = projectEvent(wire({text:'', textBytes:0, prose:{availability:'stored', hasProse:false},
      thinking:[{blockIndex, ...block}]}), opencode);
    const [fact] = result.thinkingBlocks;
    assert.equal(fact.blockIndex, blockIndex);
    assert.equal(fact.availability, block.availability);
    assert.equal(fact.streaming, block.streaming);
    assert.equal(fact.bytes, block.textBytes);
    assert.equal(fact.readable, readable);
    assert.equal(Object.hasOwn(fact, 'text'), false);
    assert.equal(result.prose.hasProse, false);
    assert.equal(result.round.text, '', 'thinking may anchor a live round but is not its prose');
    assert.doesNotMatch(JSON.stringify(result), /opaque thinking sentinel/);
  }
  const withProse = projectEvent(wire({thinking:[{blockIndex:0, availability:'stored', streaming:false, text:'plan', textBytes:4}]}), claude);
  assert.equal(withProse.prose.source, answer);
  assert.equal(withProse.thinkingBlocks[0].readable, true);
});

test('U24: tool carriers keep native links and honest call availability', () => {
  const {projectEvent} = projection();
  const other = {...tool, id:'toolu_2', block:4, callRef:'c2', status:'not-final-fragment', inputBytes:0, outputBytes:null, star:null};
  const carrier = projectEvent(wire({text:'', textBytes:0, semanticKind:'toolCarrier', prose:{availability:'stored', hasProse:false},
    calls:[other, tool]}), claude);
  assert.equal(carrier.semanticKind, 'toolCarrier');
  assert.equal(carrier.prose.hasProse, false);
  assert.equal(carrier.round.text, '', 'a call can anchor a live round without becoming prose');
  assert.equal(carrier.display.role, 'toolCarrier');
  assert.deepEqual(carrier.callItems, [other, tool]);
  assert.deepEqual(carrier.keys, [tool.star.key]);
  const {id, block, name} = tool;
  const preview = projectEvent(wire({calls:[{id, block, name, callRef:'archive-call', previewData:{only:'a preview'}}]}), history);
  assert.equal(preview.callItems[0].inputBytes, null);
  assert.equal(preview.callItems[0].outputBytes, null);
  assert.equal(Object.hasOwn(preview.callItems[0], 'input'), false);
  assert.equal(Object.hasOwn(preview.callItems[0], 'output'), false);
});

test('U24: compact receipts keep outcome and run facts but never duplicate a reply', () => {
  const {projectEvent} = projection();
  const cases = [
    [claude, {subtype:'success', is_error:false, usage:{input_tokens:100, cache_read_input_tokens:0}, permission_denials_count:1}],
    [claude, {subtype:'error_during_execution', is_error:true, origin:{kind:'task-notification', runId:'run-7'}}],
    [opencode, {total_cost_usd:0, usage:{input_tokens:0, reasoning_tokens:7, output_tokens:null}}],
    [opencode, {}]
  ];
  for (const [descriptor, receipt] of cases) {
    const projected = projectEvent(wire({kind:'result', semanticKind:'receipt', prose:{availability:'stored', hasProse:false},
      receipt, runId:'run-7'}), descriptor);
    assert.equal(projected.result, true);
    assert.equal(projected.display.role, 'receipt');
    assert.equal(projected.display.markdown, false);
    assert.equal(projected.display.copy, false);
    assert.equal(projected.prose.source, null);
    assert.equal(projected.head, '');
    assert.equal(projected.star, null);
    assert.equal(projected.round.content, false);
    assert.deepEqual(projected.round.receipt, receipt);
    assert.equal(projected.runId, 'run-7');
  }
  const archived = projectEvent(wire({turnEnd:'interrupted'}), history);
  assert.equal(archived.round.turnEnd, 'interrupted');
  assert.equal(archived.round.receipt, null);
});

test('U24: task meta system shell and typed unknown records remain labelled facts', () => {
  const {projectEvent, SEMANTIC_KINDS} = projection();
  assert.deepEqual([...SEMANTIC_KINDS].sort(), ['assistant','meta','receipt','shell','system','task','toolCarrier','unknown','user'].sort());
  assert.deepEqual([...SEMANTIC_KINDS], getMetadata().semantic_kinds, 'the export is the server’s declared vocabulary, read at call time');
  for (const [kind, semanticKind, originKind] of [['task','task','task-notification'], ['assistant','meta','future-part'],
    ['user','meta','replay'], ['synthetic','meta','synthetic'], ['system','system','system'], ['shell','shell','shell'],
    ['future-message','unknown','future-message']]) {
    const detail = projectEvent(wire({kind, semanticKind, originKind, status:'future-status', isMeta:true,
      prose:{availability:'stored', hasProse:false}}), opencode);
    assert.equal(detail.semanticKind, semanticKind);
    assert.equal(detail.kind, kind);
    assert.equal(detail.originKind, originKind);
    assert.equal(detail.display.markdown, false);
    assert.equal(detail.display.copy, false);
    assert.equal(detail.prose.source, null);
    assert.equal(detail.star, null);
    assert.deepEqual(detail.callItems, []);
  }
  // The producer ships these as prose today. Keep its facts and the old empty-step caption independently.
  const emptyStep = projectEvent(wire({originKind:'assistant-empty', text:'Assistant empty step · no content recorded',
    textBytes:Buffer.byteLength('Assistant empty step · no content recorded')}), opencode);
  assert.equal(emptyStep.semanticKind, 'assistant');
  assert.equal(emptyStep.prose.hasProse, true);
  assert.equal(emptyStep.oc.quiet, 'Step started · no content recorded');
  const unavailableNotice = 'OpenCode · text unavailable\n{}';
  const notice = projectEvent(wire({text:unavailableNotice, textBytes:Buffer.byteLength(unavailableNotice)}), opencode);
  assert.equal(notice.semanticSource, 'server');
  assert.equal(notice.semanticKind, 'assistant');
  assert.equal(notice.prose.hasProse, true);
  assert.equal(notice.prose.source, unavailableNotice);
});

test('U24: identity role model effort and time come only from the record and descriptor', () => {
  const {projectEvent} = projection();
  const descriptor = {...claude, model:'current model', title:'Manager', canSend:true};
  const record = wire({model:'recorded-model', effort:'high', aliases:['native-id'], star});
  const row = projectEvent(record, descriptor);
  assert.equal(row.rowId, 'u7');
  assert.deepEqual(row.aliases, ['native-id']);
  assert.equal(row.model, 'recorded-model');
  assert.equal(row.effort, 'high');
  assert.equal(row.time, 1763830000.5);
  assert.deepEqual(row.star, star);
  const renewed = projectEvent({...record, recordRef:'renewed', star:{...star, ref:'renewed-item'}}, claude);
  assert.equal(renewed.rowId, row.rowId);
  assert.deepEqual(renewed.star, {key:star.key, ref:'renewed-item'});
  const archive = projectEvent({kind:'assistant', uuid:'h_fixture_7', recordRef:'h_fixture_7', text:'No native id'}, history);
  assert.equal(archive.rowId, 'h_fixture_7');
  assert.equal(archive.semanticSource, 'legacy');
  assert.equal(archive.semanticKind, 'assistant');
  assert.deepEqual(archive.aliases, []);
  assert.equal(archive.star, null);
  assert.equal(archive.receipt, null);
  assert.equal(archive.turnEnd, null);
  const lean = projectEvent({seq:7, uuid:'u7', recordRef:'r7', kind:'assistant', status:'stored', text:'x'.repeat(2000),
    textBytes:3000, textEnd:'tail from the reader', calls:[{id:tool.id, block:tool.block, name:tool.name, star:tool.star}], star}, claude);
  assert.equal(lean.semanticSource, 'legacy');
  assert.equal(lean.rowId, 'u7');
  assert.equal(lean.model, null);
  assert.equal(lean.effort, null);
  assert.equal(lean.head, 'x'.repeat(2000));
  assert.equal(lean.tail, 'tail from the reader');
  assert.deepEqual(lean.keys, [star.key, tool.star.key]);
  assert.equal(lean.callItems[0].callRef, null);
  assert.equal(lean.callItems[0].status, null);
  const noTail = projectEvent({seq:8, uuid:'u8', recordRef:'r8', kind:'assistant', text:'x'.repeat(2000), textBytes:3000}, claude);
  assert.equal(noTail.round.end, undefined, 'an older outline cannot reconstruct a missing tail');
  const old = projectEvent({kind:'user', text:null, textBytes:123}, claude);
  assert.deepEqual(old.prose, {availability:'unavailable', hasProse:true, source:null, bytes:123});
  assert.equal(old.semanticSource, 'legacy');
  const whitespace = projectEvent({kind:'assistant', text:' \t', textBytes:2, calls:[tool]}, claude);
  assert.equal(whitespace.semanticKind, 'assistant');
  assert.equal(whitespace.prose.hasProse, false);
  assert.equal(projectEvent({kind:'assistant', text:'', textBytes:0, calls:[tool]}, claude).semanticKind, 'toolCarrier');
});

test('U24: desktop patch and every facts feed use the one projection', async t => {
  const sessions = fs.readFileSync(path.join(root, 'sessions.js'), 'utf8');
  const html = fs.readFileSync(path.join(root, 'sessions.html'), 'utf8');
  await t.test('no old desktop semantic body or held Rounds fallback', () => {
    assert.ok(!/\b(?:previousTools|function\s+(?:rowFacts|ocRowFacts))\b|record\.deferred\s*\?\s*rowFacts\b/.test(sessions),
      'structural red: old desktop semantic bodies or held Rounds fallback remain');
  });
  await t.test('the four actual desktop call edges', () => {
    const presenterFile = path.join(root, 'conversation-presenter.js');
    assert.ok(fs.existsSync(presenterFile), 'interface absent: conversation-presenter.js');
    const presenter = fs.readFileSync(presenterFile, 'utf8');
    const owners = (source, expression) => {
      const definitions = [...source.matchAll(/^[ \t]*(?:async\s+)?function\s+(\w+)\(/gm)];
      return [...source.matchAll(expression)].map(call => definitions.findLast(def => def.index < call.index)?.[1]).sort();
    };
    const body = (source, name) => {
      const start = new RegExp(`^([ \\t]*)function ${name}\\([^\\n]*`, 'm').exec(source);
      assert.ok(start, 'interface absent: ' + name);
      if (/}\s*$/.test(start[0])) return start[0].trim();
      const rest = source.slice(start.index + start[0].length);
      const end = new RegExp(`^${start[1]}}`, 'm').exec(rest);
      assert.ok(end, 'function boundary absent: ' + name);
      return source.slice(start.index, start.index + start[0].length + end.index + end[0].length).trim();
    };
    const compact = source => source.replace(/\/\*[\s\S]*?\*\/|\/\/[^\n]*/g, '').replace(/\s+/g, '');
    const update = compact(body(sessions, 'updateRow')), adopt = compact(body(sessions, 'adoptFacts'));
    const paint = compact(body(presenter, 'paintRow')), upsert = compact(body(presenter, 'upsertRow'));
    const actual = {
      outlines: owners(sessions, /(?<![\w$.])projectEvent\s*\(/g),
      presenter: owners(presenter, /(?<![\w$.])projectEvent\s*\(/g),
      updateDelegate: update === compact('function updateRow(row,event,epoch) { return desktopPresenter().paintRow(row,event,epoch); }'),
      heldDelegates: adopt.includes('if(row&&record&&desktopPresenter().upsertRow(row,record))desktopPresenter().paintRow(row,record.rendered,record.renderedEpoch);'),
      desktopFactory: compact(body(sessions, 'desktopPresenter')).includes('returncommonPresenter||(commonPresenter=globalThis.opcConversationPresenter.createConversationPresenter('),
      sharedProjection: compact(presenter).includes('constprojectEvent=(...a)=>globalThis.opcConversationRow.projectEvent(...a);') &&
        [...presenter.matchAll(/\bopcConversationRow\.projectEvent\s*\(/g)].length === 1,
      paintFacts: paint.includes('constf=projectEvent(event,ctx.descriptor),cf=cur===event?f:projectEvent(cur,ctx.descriptor);') && paint.includes('row.facts=cf;'),
      upsertFacts: upsert.includes('row.facts=projectEvent(record.event,host.context().descriptor);'),
      factsWriters: owners(presenter, /\brow\.facts\s*=(?!=)/g),
      desktopFactsWriters: owners(sessions, /\brow\.facts\s*=(?!=)/g),
      factoryMethods: /return\s+Object\.freeze\(\{mountRow,\s*upsertRow,\s*paintRow,\s*disposeView\}\);/.test(presenter),
      browserFactory: /const api = Object\.freeze\(\{createConversationPresenter,/.test(presenter) && /root\.opcConversationPresenter = api;/.test(presenter),
      parallelProjection: /\b(?:rowFacts|ocRowFacts)\s*\(/.test(presenter),
    };
    assert.deepEqual(actual, {
      outlines:[], presenter:['paintRow','paintRow','upsertRow'],
      updateDelegate:true, heldDelegates:true, desktopFactory:true, sharedProjection:true,
      paintFacts:true, upsertFacts:true, factsWriters:['paintRow','upsertRow'], desktopFactsWriters:[],
      factoryMethods:true, browserFactory:true, parallelProjection:false,
    },
      'structural red: projection must feed the active row, held update and both outlines');
  });
  await t.test('the actual desktop call edges and the Rounds owner use the one projection', () => {
    const definitions = [...sessions.matchAll(/^\s*(?:async\s+)?function\s+(\w+)\(/gm)];
    const callers = [...sessions.matchAll(/\bprojectEvent\s*\(/g)].map(call => definitions.findLast(def => def.index < call.index)?.[1]);
    const ownerPath = path.join(root, 'conversation-rounds.js');
    assert.ok(fs.existsSync(ownerPath),
      'interface absent: conversation-rounds.js; owner projection proof is unexecuted; current desktop callers: ' + callers.sort().join(', '));
    assert.deepEqual(callers.sort(), [],
      'structural red: the active and held row use the projection; historyOutline and unreadOutline must delegate or leave');
    const owner = fs.readFileSync(ownerPath, 'utf8');
    const ownerDefinitions = [...owner.matchAll(/^\s*(?:async\s+)?function\s+(\w+)\(/gm)];
    const ownerCallers = [...owner.matchAll(/\bproject\(\)\s*\(/g)].map(call => ownerDefinitions.findLast(def => def.index < call.index)?.[1]);
    assert.deepEqual(ownerCallers.sort(), ['items','walk'],
      'the resident membership and the shared outline walk use exactly the Rounds owner projection call sites');
    assert.match(owner, /opcConversationRow\?\.projectEvent[\s\S]*?require\(['"]\.\/conversation-row\.js['"]\)\.projectEvent/,
      "the Rounds owner's lazy projection is conversation-row.js projectEvent, not a second semantic body");
  });
  await t.test('facts are adopted before painting the accepted patch', () => {
    assert.match(sessions, /\badoptFacts\(patch\);\s*presentRun\(patch\)/, 'structural red: accepted patch is painted without adopting facts first');
  });
  await t.test('production desktop markup loads the projector', () => {
    assert.equal([...html.matchAll(/<script\b[^>]*\bsrc=["']\/conversation-row\.js["']/g)].length, 1,
      'structural red: actual desktop markup must load one projection asset');
    assert.ok(html.indexOf('/conversation-row.js') < html.indexOf('/conversation-reader.js'));
  });
});
