/* U23 desktop sandbox: the VM DOM, the actual desktop shell modules, the U22 fixture and its
 * observation oracles, extracted from desktop-renewal.test.cjs for the U23
 * desktop-selection tests. This file registers no tests.
 * The DOM supplies VM mechanics, not real geometry or renewal logic.
 * Optional U23 hooks expose existing references, record window messages and supply
 * protocol responses. They never replace a product handler or a model algorithm.
 * Pixel/selection geometry belongs to the actual-frame conversation-faults arms.
 */
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const H = require('./conversation-harness.cjs');
// U23 conditional bootstrap: the actual conversation-selection.js bytes when that asset exists, and
// the unchanged base shell when it does not (T12). No stub, skip or expected-failure marker.
const selectionAssetPath = path.join(__dirname,'../static/conversation-selection.js');
const selectionSource = fs.existsSync(selectionAssetPath) ? fs.readFileSync(selectionAssetPath,'utf8') : '';
const copy = value => JSON.parse(JSON.stringify(value));
const task = () => new Promise(resolve => setImmediate(resolve));
const asset = name => fs.readFileSync(path.join(__dirname,'../static',name),'utf8');
const shared = name => fs.readFileSync(path.join(__dirname,'../../chrome-extension/codenomad-session-watcher',name),'utf8');
const SOURCES = ['host-stored','host-replay','opencode','history'];

function makeSample(source, {rows = 1290, positionless = false, historyOpenCode = false} = {}) {
  const sample = H.makeScaleFixture({source,rows,seed:'u22-desktop-acceptance-v1'});
  if (historyOpenCode) {
    const old = sample.sessionKey;
    sample.sessionKey = 'opencode:ses_u22archived0001';
    sample.descriptor.key = sample.sessionKey;
    sample.descriptor.archived.key = sample.sessionKey;
    sample.descriptor.id = 'ses_u22archived0001';
    sample.viewId = 'history:' + sample.sessionKey;
    for (const event of sample.events) for (const holder of [event,...event.calls])
      if (holder.star) holder.star.key = holder.star.key.replace(old,sample.sessionKey);
  }
  for (const event of sample.events) {
    if (source === 'history') {
      event.aliases = [event.uuid];
      event.uuid = 'h_aaaaaaaaaaaa_' + event.seq;
    }
    event.rowId = event.uuid;
    event.recordRef = 'desktop_wire_' + SOURCES.indexOf(source) + '_' + event.seq;
    if (positionless) delete event.seq;
  }
  return sample;
}

function makeDOM() {
  const elements = new Map(), listeners = new Map();
  let doc, selection = null;
  class Node {
    constructor(tag = 'div', text = '') {
      this.tag = tag.toLowerCase(); this.tagName = tag.toUpperCase(); this.nodeName = this.tagName;
      this.nodeType = tag === '#text' ? 3 : 1; this.ownerDocument = doc;
      this.children = []; this.parentNode = null; this.content = text; this.dataset = {};
      this.attributes = {}; this.listeners = new Map(); this.value = ''; this.hidden = false;
      this.disabled = false; this.open = false; this.scrollTop = 0; this.clientHeight = 400;
      this.clientWidth = 800; this.clientTop = 0;
      this.style = {setProperty:(key,value) => { this.attributes[key] = value; },
        getPropertyValue:key => String(this.attributes[key] ?? ''),
        removeProperty:key => { delete this.attributes[key]; }};
      const classes = new Set();
      this.classList = {add:(...values) => values.forEach(value => classes.add(value)),
        remove:(...values) => values.forEach(value => classes.delete(value)),
        contains:value => classes.has(value),
        toggle:(value,on) => { if (on === undefined) on = !classes.has(value);
          if (on) classes.add(value); else classes.delete(value); return on; }};
      this.classes = classes;
    }
    set className(value) { this.classes.clear(); String(value).split(/\s+/).filter(Boolean).forEach(value => this.classes.add(value)); }
    get className() { return [...this.classes].join(' '); }
    set textContent(value) { this.content = String(value ?? ''); this.replaceChildren(); }
    get textContent() { return this.content + this.children.map(node => node.textContent).join(''); }
    get childNodes() { return this.children; }
    get firstChild() { return this.children[0] || null; }
    get lastChild() { return this.children.at(-1) || null; }
    get parentElement() { return this.parentNode; }
    get nextSibling() { return this.parentNode?.children[this.parentNode.children.indexOf(this) + 1] || null; }
    get previousSibling() { return this.parentNode?.children[this.parentNode.children.indexOf(this) - 1] || null; }
    append(...nodes) {
      for (let node of nodes) {
        if (typeof node === 'string') node = new Node('#text',node);
        if (node.tag === 'fragment') { this.append(...[...node.children]); continue; }
        node.remove(); node.parentNode = this; this.children.push(node);
      }
    }
    appendChild(node) { this.append(node); return node; }
    prepend(...nodes) { for (const node of [...nodes].reverse()) this.insertBefore(node,this.firstChild); }
    insertBefore(node,next) {
      node.remove(); node.parentNode = this;
      const index = next ? this.children.indexOf(next) : -1;
      this.children.splice(index < 0 ? this.children.length : index,0,node);
      return node;
    }
    replaceChildren(...nodes) { for (const node of this.children) node.parentNode = null; this.children = []; this.append(...nodes); }
    replaceWith(node) { const parent = this.parentNode; if (!parent) return; parent.insertBefore(node,this); this.remove(); }
    remove() {
      if (!this.parentNode) return;
      const parent = this.parentNode; parent.children.splice(parent.children.indexOf(this),1); this.parentNode = null;
    }
    removeChild(node) { node.remove(); return node; }
    contains(node) { for (let current = node; current; current = current.parentNode) if (current === this) return true; return false; }
    setAttribute(key,value) { this.attributes[key] = String(value); if (key === 'class') this.className = value; }
    getAttribute(key) { return this.attributes[key] ?? null; }
    hasAttribute(key) { return Object.hasOwn(this.attributes,key); }
    removeAttribute(key) { delete this.attributes[key]; }
    toggleAttribute(key,on) { if (on === undefined) on = !this.hasAttribute(key); if (on) this.setAttribute(key,''); else this.removeAttribute(key); return !!on; }
    addEventListener(type,listener) { if (!this.listeners.has(type)) this.listeners.set(type,[]); this.listeners.get(type).push(listener); }
    removeEventListener(type,listener) { this.listeners.set(type,(this.listeners.get(type) || []).filter(value => value !== listener)); }
    dispatchEvent(event) { for (const listener of this.listeners.get(event.type) || []) listener(event); return !event.defaultPrevented; }
    focus() { doc.activeElement = this; }
    blur() { if (doc.activeElement === this) doc.activeElement = null; }
    hidePopover() {}
    matches(selector) {
      return selector.split(',').some(raw => {
        const part = raw.trim();
        // The real turnAt producer finds its mounted conversation article.
        if (part === '#history-events article.history-event')
          return this.tag === 'article' && this.classList.contains('history-event') &&
            !!this.parentNode?.closest('#history-events');
        if (part.startsWith('.')) return this.classList.contains(part.slice(1));
        if (part.startsWith('#')) return this.id === part.slice(1);
        if (part.startsWith('[')) {
          const match = /^\[([^=\]]+)(?:=["']?([^"'\]]+)["']?)?\]$/.exec(part);
          return !!match && this.hasAttribute(match[1]) && (match[2] === undefined || this.getAttribute(match[1]) === match[2]);
        }
        return this.tag === part.toLowerCase();
      });
    }
    closest(selector) { for (let node = this; node; node = node.parentNode) if (node.matches(selector)) return node; return null; }
    querySelectorAll(selector) {
      const found = [];
      const walk = node => { for (const child of node.children) { if (child.matches(selector)) found.push(child); walk(child); } };
      walk(this); return found;
    }
    querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
    get offsetParent() { return this.hidden ? null : this.parentNode || doc.body; }
    get isConnected() { let root = this; while (root.parentNode) root = root.parentNode; return elements.get(root.id) === root; }
    get scrollHeight() { return this.id === 'history-viewport' ? el('history-events').children.length * 40 : 40; }
    getBoundingClientRect() {
      const top = this.parentNode?.id === 'history-events' ?
        this.parentNode.children.indexOf(this) * 40 - el('history-viewport').scrollTop : 0;
      return {top,bottom:top + 40,left:0,right:800,width:800,height:40};
    }
    getClientRects() { return this.hidden ? [] : [this.getBoundingClientRect()]; }
    scrollIntoView() {}
  }
  const el = id => {
    if (!elements.has(id)) { const node = new Node(); node.id = id; elements.set(id,node); }
    return elements.get(id);
  };
  doc = {hidden:false,activeElement:null,getElementById:el,createElement:tag => new Node(tag),
    createTextNode:text => new Node('#text',text),createDocumentFragment:() => new Node('fragment'),
    getSelection:() => selection,addEventListener:(type,listener) => listeners.set(type,listener),
    removeEventListener:type => listeners.delete(type)};
  doc.querySelectorAll = selector => [...new Set([...elements.values()].flatMap(node =>
    [...(node.matches(selector) ? [node] : []), ...node.querySelectorAll(selector)]))];
  doc.querySelector = selector => doc.querySelectorAll(selector)[0] || null;
  doc.body = el('body'); doc.documentElement = el('html');
  doc.documentElement.classList.add('hide-sidebar');
  el('oc-header').hidden = true;
  return {doc,el,Node,elements,listeners,setSelection:value => { selection = value; }};
}

async function fixture(t, options = {}) {
  options.onPhase?.('constructing the isolated desktop fixture');
  const source = options.source || 'host-stored', sample = makeSample(source,options);
  if (options.scope && options.scope !== 'main') {
    sample.descriptor.scopes.push({label:options.scope,scopeRef:sample.descriptor.scopeRef + '_named'});
    sample.descriptor.scopeRef += '_named';
    for (const event of sample.events) event.scope = options.scope;
  }
  options.prepare?.(sample);
  const peer = makeSample(source === 'host-replay' ? 'host-stored' : 'host-replay',{rows:220});
  const dom = makeDOM(), {doc,el} = dom;
  let time = 1792400000000;
  const wire = H.makeReader({fixtures:[sample,peer],clock:{now:() => time}});
  const data = wire.datasets.get(source), requests = [], messages = [], timers = new Map();
  const models = [], configs = [], patches = [], transforms = [], errors = [], counts = {open:0,close:0,resync:0};
  const viewListeners = new Map();
  let timerId = 0, inventory = 'normal';
  const parent = {postMessage:message => messages.push(copy(message))};
  const origin = wire.origin;
  const frameElement = el('claude-sessions-frame');
  doc.defaultView = {frameElement,parent,location:{origin},origin,
    addEventListener(type, callback) {
      if (!viewListeners.has(type)) viewListeners.set(type, []);
      viewListeners.get(type).push(callback);
    },requestAnimationFrame:callback => { queueMicrotask(() => callback(time)); return 0; }};
  const fetch = async (input,opts = {}) => {
    const url = new URL(String(input),origin), record = {path:url.pathname,query:Object.fromEntries(url.searchParams),
      method:opts.method || 'GET',body:opts.body ? JSON.parse(opts.body) : null};
    requests.push(record);
    options.onPhase?.('wire request issued',{path:record.path,query:record.query});
    try {
      let response = options.transport ? await options.transport(record,input,opts) : undefined;
      const list = /\/(?:sessions|programs)$/.test(record.path);
      if (response !== undefined) { /* An explicit inert protocol actor supplied this response. */ }
      else if (list && inventory === 'unavailable') response = new Response(JSON.stringify({schemaVersion:1,
        backend:record.path.includes('opencode') ? 'opencode' : 'claude',status:'unavailable',
        error:'Fixture sidebar inventory is unavailable',sessions:[]}),{status:503});
      else if (list && inventory === 'misleading') response = new Response(JSON.stringify({schemaVersion:1,
        backend:record.path.includes('opencode') ? 'opencode' : 'claude',status:'complete',hasMore:false,
        sessions:record.path.includes('claude') ? [copy(peer.descriptor)] : []}));
      else if (record.path === '/api/history/trimmed' || record.path === '/api/program-cards/progress')
        response = new Response(JSON.stringify({schemaVersion:1,status:'missing',error:'Fixture endpoint is unavailable'}),{status:404});
      else response = await wire.actor('desktop','u22-desktop').fetch(input,opts);
      let text = await response.text(), reply;
      try { reply = JSON.parse(text); } catch (_) { reply = null; }
      for (const transform of transforms) {
        const changed = transform(record,reply);
        if (changed !== undefined) { reply = changed; text = JSON.stringify(changed); }
      }
      record.status = response.status; record.reply = reply; record.delivered = true;
      options.onPhase?.('wire reply delivered',{path:record.path,status:response.status,rows:reply?.events?.length});
      return new Response(text,{status:response.status});
    } catch (error) {
      record.error = String(error.message || error);
      if (/FixtureProtocolError|unmodelled fixture route/.test(record.error)) errors.push(record);
      throw error;
    }
  };
  const context = {TextEncoder,TextDecoder,AbortController,URL,URLSearchParams,Response,queueMicrotask,
    Date:class extends Date { static now() { return time; } },
    performance:{now:() => time},fetch,
    setTimeout:(callback,ms = 0) => {
      if (ms === 0) { queueMicrotask(callback); return 0; }
      timers.set(++timerId,callback); return timerId;
    },clearTimeout:id => timers.delete(id),
    setInterval:() => 0,clearInterval(){},
    requestAnimationFrame:callback => { queueMicrotask(() => callback(time)); return 0; },
    cancelAnimationFrame(){},
    BroadcastChannel:class { postMessage(message) { messages.push(copy(message)); } close() {} }};
  const sharedCode = ['conversation-reader.js','conversation-row.js','conversation.js','conversation-rounds.js']
    .map(asset).join('\n');
  vm.runInNewContext(sharedCode,context,{filename:'actual conversation modules'});
  const factory = context.opcConversation;
  context.opcConversation = {...factory,createConversation(config) {
    configs.push(config);
    const real = factory.createConversation(config);
    models.push(real); real.subscribe(patch => patches.push(patch));
    const observed = {...real,
      open(...args) { counts.open++; return real.open(...args); },
      close(...args) { counts.close++; return real.close(...args); }};
    if (typeof real.resync === 'function') observed.resync = (...args) => { counts.resync++; return real.resync(...args); };
    return observed;
  }};
  let shellSource = asset('sessions.js');
  if (options.references) {
    const seam = 'wire();return {list,browse';
    assert.equal(shellSource.split(seam).length, 2, 'The existing desktop export seam is unique');
    shellSource = shellSource.replace(seam,
      'wire();return {u23Fixture:{descriptorOf,historyOpen,historySession,claudeOpen,openManagerRow,' +
      'selection:()=>typeof selection === "undefined" ? null : selection},list,browse');
  }
  vm.runInNewContext(shared('tool-record-text.js') + '\n' + shared('tool-preview-core.js') + '\n' +
    asset('tool-reading.js') + '\n' + (selectionSource ? selectionSource + '\n' : '') +
    asset('conversation-presenter.js') + '\n' + shellSource,
    context,{filename:'actual desktop shell and presenter'});
  context.document = doc;
  if (options.itemStars)
    vm.runInNewContext(asset('marks.js') + '\n' + asset('item-stars.js'), context,
      {filename:'actual marks and item-stars clients'});
  options.beforeCreate?.(context, dom);
  options.onPhase?.('constructing the actual desktop shell');
  const api = context.opcClaudeHistory.create(doc);
  options.onPhase?.('the actual desktop shell was constructed');
  const f = {api,context,model:models[0],models,configs,patches,counts,wire,data,sample,peer,dom,el,doc,requests,messages,viewListeners,
    transforms,errors,timers,origin,onPhase:options.onPhase,
    now:() => time,advance:(ms = 30001) => { time += ms; },
    inventory:value => { inventory = value; },
    pump:async (n = 12) => { for (let i = 0; i < n; i++) await task(); }};
  f.observe = async (predicate,label) => {
    for (let i = 0; i < 1500; i++) {
      assertFixture(f);
      if (predicate()) return;
      await task();
    }
    assert.fail('Fixture observation did not settle: ' + label);
  };
  const row = source === 'opencode' ? api.openCodeSession(copy(sample.descriptor)) : copy(sample.descriptor);
  options.onPhase?.('awaiting the actual initial browse');
  await api.browse(row,options.scope ? row.scopes.find(scope => scope.label === options.scope) : null,null,{readOnly:true});
  options.onPhase?.('the actual initial browse settled');
  if (options.full !== false && !options.positionless) { await api.toFirst(); await api.latest(); }
  api.setFollow(false,{byScroll:true}); el('history-viewport').scrollTop = 400;
  await f.pump();
  options.onPhase?.('the isolated desktop fixture settled');
  assert.equal(f.model.snapshot().lastError,null,'The VM fixture must open valid source rows');
  assert.ok(f.model.snapshot().order.length,'The actual desktop model must have resident rows');
  t.after(async () => {
    f.model.close();
    for (const {request} of [...wire.pending.values()]) wire.release(request.id,{fail:'Fixture cleanup'});
    await f.pump(3); timers.clear(); assertFixture(f);
  });
  return f;
}

function assertFixture(f) {
  assert.deepEqual(f.errors.map(record => ({path:record.path,error:record.error})),[],
    'FixtureProtocolError: the desktop test reached an unmodelled wire route');
}

function capture(f) {
  const run = f.model.snapshot();
  return {modelId:run.modelId,viewId:run.viewId,binding:structuredClone(run.binding),epoch:run.epoch,
    coverage:structuredClone(run.coverage),follow:structuredClone(run.follow),counts:{...f.counts},
    requestAt:f.requests.length,patchAt:f.patches.length,messageAt:f.messages.length,
    scroll:f.el('history-viewport').scrollTop,
    rows:Array.from(run.order,key => {
      const row = f.model.lookupRow(key);
      return {key,rowId:row.event.rowId,seq:row.seq,node:f.api.state.rows.get(key)?.node,text:row.event.text};
    })};
}

function fresh(f, change, {generation} = {}) {
  f.wire.renew(f.sample.source,{generation});
  if (f.data.descriptor.backend === 'claude') {
    f.data.descriptor.sessionRef += '_fresh';
    f.data.descriptor.scopeRef += '_fresh';
    f.data.descriptor.scopes = f.data.descriptor.scopes.map(scope => ({...scope,scopeRef:scope.scopeRef + '_fresh'}));
  }
  change?.(f.data.events);
  f.data.events.forEach((event,seq) => {
    if (Object.hasOwn(event,'seq')) event.seq = seq;
    event.recordRef = 'desktop_fresh_' + f.data.revision + '_' + seq;
  });
}

function pathFor(f) { return '/api/' + (f.sample.source === 'history' ? 'history' : f.sample.source === 'opencode' ? 'opencode' : 'claude') + '/events'; }
function held(f,id) { return [...f.wire.pending.values()].find(value => value.request.rule === id); }
function fire(f,promise) { Promise.resolve(promise).catch(error => { if (/FixtureProtocolError/.test(String(error))) f.errors.push({path:'async',error:String(error)}); }); }

async function gap(f, configure) {
  f.wire.plan({id:'initial-service-gap',path:pathFor(f),lane:'read',status:409,
    reply:{schemaVersion:1,backend:f.data.descriptor.backend,status:'stale-epoch',
      error:'Fixture handles or source epoch were renewed'}});
  configure?.();
  f.onPhase?.('awaiting the ordinary refused service-gap page');
  await f.api.page(f.api.state.delta || {fromSeq:f.model.snapshot().coverage.lo},'delta');
  f.onPhase?.('the ordinary service-gap page settled');
  fire(f,f.api.resync());
  f.onPhase?.('the actual shell renewal was started');
  await f.pump();
  f.onPhase?.('the service-gap observation pump settled');
}

async function complete(f) {
  await f.observe(() => {
    const run = f.model.snapshot();
    // B has no renewal field. That absence is tested independently by A01/A23;
    // this observer lets the paired shell probe reach B's destructive fallback.
    return !run.loading && run.epoch === f.data.epoch &&
      (!Object.hasOwn(run,'renewal') || run.renewal === null);
  },'the actual shell has settled on the fresh source');
  await f.pump(2);
}

function retained(f,before,removed = []) {
  const gone = new Set(removed), run = f.model.snapshot();
  assert.equal(run.modelId,before.modelId);
  assert.equal(run.viewId,before.viewId);
  for (const prior of before.rows) {
    if (gone.has(prior.rowId)) continue;
    const row = f.model.lookupRow(prior.rowId);
    assert.ok(row,'Surviving row is still resident: ' + prior.rowId);
    assert.equal(row.key,prior.key,'Surviving model key is unchanged');
    assert.ok(f.api.state.rows.get(row.key)?.node === prior.node,'Surviving mounted node is unchanged');
  }
  assert.equal(f.counts.close,before.counts.close,'Renewal never calls model.close');
  assert.equal(f.counts.open,before.counts.open,'Renewal never calls model.open');
  assert.ok(!f.patches.slice(before.patchAt).some(patch => patch.phase === 'close' ||
    patch.remove.some(row => row.reason === 'close')),'Renewal never publishes a close');
}

function noTail(f,before) {
  const reads = f.requests.slice(before.requestAt).filter(record => record.path === pathFor(f) &&
    record.status === 200);
  assert.ok(reads.length,'Fresh source pages actually reached the model');
  assert.ok(reads.every(record => record.query.fromSeq !== undefined || record.query.cursor),
    'Renewal never substitutes a newest-page read');
}

function currentOrder(f) {
  const rows = Array.from(f.model.snapshot().order,key => f.model.lookupRow(key));
  for (let i = 0; i < rows.length; i++) {
    const row = rows[i], event = f.data.events.find(event => event.rowId === row.event.rowId);
    assert.ok(event,'Every committed resident is in the checked source');
    assert.equal(row.seq,event.seq);
    assert.equal(row.event.recordRef,event.recordRef);
    if (i) assert.equal(row.seq,rows[i - 1].seq + 1,'Mounted rows form one contiguous run');
  }
}

function diagnose(t,f,before) {
  const run = f.model.snapshot();
  t.diagnostic(JSON.stringify({modelId:run.modelId,viewId:run.viewId,coverage:run.coverage,
    originalRows:before.rows.length,residentRows:run.order.length,
    survivingNodes:before.rows.filter(prior => {
      const row = f.model.lookupRow(prior.rowId);
      return row?.key === prior.key && f.api.state.rows.get(row.key)?.node === prior.node;
    }).length,publicCalls:{open:f.counts.open - before.counts.open,close:f.counts.close - before.counts.close,
      resync:f.counts.resync - before.counts.resync},
    requests:f.requests.slice(before.requestAt).map(record => ({path:record.path,query:record.query,
      method:record.method,status:record.status,error:record.error})),
    parentMessages:f.messages.slice(before.messageAt).map(message => message.type)}));
}

function holdNext(f,id,extra = {}) {
  f.wire.plan({id,path:pathFor(f),lane:'read',match:request => !!request.query.cursor,
    hold:true,ignoreAbort:true,...extra});
}

function pendingRenewal(f) {
  const run = f.model.snapshot();
  if (Object.hasOwn(run,'renewal')) {
    assert.ok(run.renewal,'An incomplete renewal remains observable');
    for (const field of ['oldBinding','desiredCoverage','checkedCoverage','lastError'])
      assert.ok(Object.hasOwn(run.renewal,field),'Renewal progress carries ' + field);
  }
}

function noCompletion(f) {
  assert.doesNotMatch(f.el('history-status').textContent + '\n' + f.el('sessions-notice').textContent,
    /nothing lost or doubled|rows on screen were checked|Resynced after|Reloaded .*nothing was lost/i,
    'Incomplete checked coverage is not a completed repair');
}

function retainedSpan(f,before) {
  const run = f.model.snapshot();
  // The fresh prefix may change forward knowledge, not the retained resident span.
  assert.deepEqual([run.coverage.lo,run.coverage.hi],[before.coverage.lo,before.coverage.hi]);
  assert.deepEqual(structuredClone(run.follow),before.follow);
  assert.equal(f.el('history-viewport').scrollTop,before.scroll);
}

async function retryAtPoll(f) {
  f.advance();
  await f.api.poll();
  await f.pump();
}

const projectionOf = source => source === 'host-stored' ? 'host' : source === 'host-replay' ? 'native' : source;
const bindingFailure = (outcome,error) => ({schemaVersion:1,backend:'conversation',outcome,
  status:outcome === 'changedBinding' ? 'stale-epoch' : outcome,error,descriptor:null,binding:null});
const bindingReads = (f,before) => f.requests.slice(before.requestAt).filter(record => record.path === '/api/conversation/binding');

function unchangedView(f,before,version) {
  const run = f.model.snapshot();
  assert.equal(run.version,version,'A departed reply publishes no model patch');
  assert.deepEqual(structuredClone(run.binding),before.binding);
  assert.deepEqual(structuredClone(run.coverage),before.coverage);
  retained(f,before); retainedSpan(f,before);
  assert.ok(!f.messages.slice(before.messageAt).some(message => /target|use-target/.test(message.type || '')),
    'A departed continuation cannot retarget the parent editor');
}

function residentShow(f,index) {
  const run = f.model.snapshot(), row = f.model.lookupRow(run.order[index]), s = f.api.state.session;
  return {session:{kind:'viewer',title:s.title,descriptor:{backend:s.backend || 'claude',identity:run.viewId,
    source:s.source,uuid:s.uuid,executionId:s.executionId,scopeLabel:f.api.state.scope.label}},
    seq:row.seq,uuid:row.event.uuid,readOnly:true};
}

module.exports = {copy,task,asset,shared,SOURCES,selectionAssetPath,selectionSource,makeSample,makeDOM,
  fixture,assertFixture,capture,fresh,pathFor,held,fire,gap,complete,retained,noTail,currentOrder,diagnose,
  holdNext,pendingRenewal,noCompletion,retainedSpan,retryAtPoll,unchangedView,residentShow,
  projectionOf,bindingFailure,bindingReads};
