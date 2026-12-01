/* C13 fixture transport, scheduler, trace and observer. No conversation/paging/rounds implementation.
 * The same bytes load as CommonJS in Node and a classic script in the browser fixture. */
(function(root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.ConversationHarness = Object.freeze(api);
})(globalThis, function() {
  'use strict';
  const clone = value => value === undefined ? undefined : JSON.parse(JSON.stringify(value));
  const bytes = value => new TextEncoder().encode(typeof value === 'string' ? value : JSON.stringify(value)).length;
  const SOURCES = Object.freeze(['host-stored', 'host-replay', 'opencode', 'history']);
  const ITEM_FAVORITES = '/api/marks/item-favorites';
  const OTHER_MARK_KINDS = new Set(['round-reads', 'view-saved', 'model-choices', 'stars', 'showcase',
    'bookmarks', 'session-notes', 'view-roots']);
  const BASE_TIME = 1792400000;
  // Fixture wire encoding only; production item_keys remains the key/ref authority.
  const itemRef=(backend,address,seq)=>{
    const text=JSON.stringify([backend,address,seq]);
    const encoded=typeof Buffer==='function'?Buffer.from(text,'utf8').toString('base64'):btoa(text);
    return 'r1.'+encoded.replace(/\+/g,'-').replace(/\//g,'_').replace(/=+$/,'');
  };
  // Fixture wire encoding for Refine's frozen-context pin (execution, generation, epoch, boundary, revision),
  // the same tuple claude_live.py mints into leafRef/contextIdentity; decodable so a pin read can re-derive it.
  const tokenOf=value=>{
    const text=JSON.stringify(value);
    const encoded=typeof Buffer==='function'?Buffer.from(text,'utf8').toString('base64'):btoa(text);
    return encoded.replace(/\+/g,'-').replace(/\//g,'_').replace(/=+$/,'');
  };
  const tokenJson=ref=>{
    try {
      const b64=String(ref).replace(/-/g,'+').replace(/_/g,'/');
      const text=typeof Buffer==='function'?Buffer.from(b64,'base64').toString('utf8'):atob(b64);
      return JSON.parse(text);
    } catch (_) { return null; }
  };

  // @beacon[
  //   id=opc-pane-tests@makeClock,
  //   slice_labels=opc-pane,opc-conversation,
  //   kind=ast,
  //   comment=Deterministic fixture-only timers and Date/performance with ordered microtask checkpoints; advancing time never invokes a real host or changes production cadence.,
  // ]
  function makeClock({now = BASE_TIME * 1000} = {}) {
    let at = now, next = 0;
    const jobs = new Map(), log = [];
    const schedule = (fn, ms = 0, repeat = null, args = []) => {
      const id = ++next;
      jobs.set(id, {id, at: at + Math.max(0, Number(ms) || 0), repeat, fn, args});
      return id;
    };
    class FixtureDate extends Date {
      constructor(...args) { super(...(args.length ? args : [at])); }
      static now() { return at; }
    }
    return {
      Date: FixtureDate, performance: {now: () => at - now}, now: () => at, log,
      setTimeout: (fn, ms, ...args) => schedule(fn, ms, null, args),
      clearTimeout: id => jobs.delete(id),
      setInterval: (fn, ms, ...args) => schedule(fn, ms, Math.max(1, Number(ms) || 1), args),
      clearInterval: id => jobs.delete(id),
      requestAnimationFrame: fn => schedule(() => fn(at - now), 16),
      cancelAnimationFrame: id => jobs.delete(id),
      pending: () => [...jobs.values()].map(({id, at, repeat}) => ({id, at, repeat})),
      async advance(ms) {
        if (!Number.isFinite(ms) || ms < 0) throw Error('fixture clock advance must be nonnegative');
        const end = at + ms;
        for (;;) {
          await Promise.resolve();
          const job = [...jobs.values()].filter(j => j.at <= end).sort((a,b) => a.at-b.at || a.id-b.id)[0];
          if (!job) break;
          at = job.at; jobs.delete(job.id);
          if (job.repeat !== null) jobs.set(job.id, {...job, at: at + job.repeat});
          log.push({id: job.id, at}); job.fn(...job.args);
          await Promise.resolve();
        }
        at = end;
        await Promise.resolve();
      }
    };
  }

  // @beacon[
  //   id=opc-pane-tests@makeScaleFixture,
  //   slice_labels=opc-pane,opc-conversation,
  //   kind=ast,
  //   comment=Builds invented native-shaped rows and per-source identities at measured accounting sizes with independent cold-page oracles: native transcript starts at zero and the other readers default to the tail. Supplies data not a renderer or paging model.,
  // ]
  function makeScaleFixture({source = 'host-stored', rows = 531, accountedBytes, seed = 'conversation-u01-v1'} = {}) {
    if (!SOURCES.includes(source)) throw Error('unknown fixture source: ' + source);
    if (!Number.isSafeInteger(rows) || rows < 1) throw Error('fixture rows must be positive');
    const number = SOURCES.indexOf(source) + 1;
    const uuid = String(number).repeat(8) + '-' + String(number).repeat(4) + '-4' + String(number).repeat(3) + '-8' + String(number).repeat(3) + '-' + String(number).repeat(12);
    const sid = 'ses_fixture' + String(number).repeat(12);
    const sessionKey = source === 'opencode' ? 'opencode:' + sid : 'claude:cc-' + uuid;
    const backend = source === 'history' ? 'history' : source === 'opencode' ? 'opencode' : 'claude';
    const sessionRef = source === 'opencode' ? sid : 'fixture_session_' + number;
    const scopeRef = source === 'opencode' ? 'main' : 'fixture_scope_' + number;
    const descriptor = {backend, source: source === 'history' ? 'history' : source === 'opencode' ? 'opencode' : source === 'host-replay' ? 'windows-history' : 'host',
      sessionRef, scopeRef, uuid, title: 'Manager-Session-901 · ' + source, sessionLabel: 'Manager-Session-901',
      role: 'Manager', displayRole: 'manager', scope:'main', generation: 1, scopes: [{label:'main', scopeRef}],
      createdAt: BASE_TIME - rows, cwd: '/fixture/conversation', lifecycle: source === 'history' ? 'ended' : 'live',
      capabilities: {history:true, nativeInput:source === 'host-stored', controls:source === 'host-stored', subagents:false}};
    if (source === 'host-stored') Object.assign(descriptor, {executionId:'cc-' + uuid, targetRef:('fixture_target_' + number).padEnd(32,'t'), storeRef:('fixture_store_' + number).padEnd(32,'s')});
    if (source === 'opencode') Object.assign(descriptor, {id:sid, kind:'worker', manager:false,role:'worker',displayRole:'worker',title:'Fixture OpenCode worker',sessionLabel:null});
    if (source === 'history') Object.assign(descriptor, {storeRef:'history', key:sessionKey, archived:{key:sessionKey, archivedAt:BASE_TIME, prunedAt:null}});
    const events = Array.from({length:rows}, (_,seq) => {
      const slot = seq % 10, kind = slot === 0 ? 'user' : slot === 8 ? 'system' : slot === 9 ? 'result' : 'assistant';
      const native = (backend === 'opencode' ? 'msg_' : 'native_') + number + '_' + seq;
      const text = slot === 4 || slot === 9 ? '' : slot === 8 ? 'Recorded metadata after the answer; not assistant prose.' :
        (kind === 'user' ? 'Dan asks' : 'The Manager answers') + ' about fixture topic ' + seq + '.\n\nA concrete fact, **Markdown**, Unicode 🌱 and exact retained words.';
      const event = {uuid:native, recordRef:'record_' + number + '_' + seq, seq, scope:'main', kind, status:'stored',
        text, textBytes:bytes(text), time:BASE_TIME + seq, partial:false, calls:[], thinking:[], isMeta:slot === 8,
        originKind:kind, model:kind === 'assistant' ? 'claude-opus-5-5' : null, effort:null};
      const ref=itemRef(backend,source==='history'?[sessionKey]:source==='opencode'?[sid]:[sessionRef,scopeRef],seq);
      if ((kind === 'assistant' || kind === 'user') && text.trim()) event.star = {key:'item:' + sessionKey + '@' + native, ref};
      if (slot === 4) event.calls = [{id:'tool_' + number + '_' + seq, block:0, callRef:'call_' + number + '_' + seq,
        name:'Read', status:'stored', previewData:null, inputBytes:80, outputBytes:240,
        star:{key:'item:' + sessionKey + '@' + native + '/tool_' + number + '_' + seq, ref}}];
      if (slot === 2) event.thinking = [{blockIndex:0, availability:'stored', streaming:false, text:'Considering the fixture evidence, not live input.'}];
      if (slot === 9) event.receipt = {status:'completed', is_error:false, uuid:'receipt_' + number + '_' + seq};
      if (slot === 7 && source === 'history') event.turnEnd = 'completed';
      return event;
    });
    // Size the prose, not a hidden padding sidecar. Each source's 2× UTF-8 row-JSON sum is reported exactly.
    if (accountedBytes !== undefined) {
      const prose = events.filter(e => e.text && !e.isMeta), current = events.reduce((n,e) => n + 2*bytes(e), 0);
      let remaining = Math.max(0, Math.floor((accountedBytes-current)/2));
      const words = ' The measured conversation keeps this specific example available for later reading.';
      for (let i=0; i<prose.length; i++) {
        const count = Math.floor(remaining/(prose.length-i));
        prose[i].text += words.repeat(Math.ceil(count/words.length)).slice(0,count);
        prose[i].textBytes = bytes(prose[i].text); remaining -= count;
      }
    }
    // Explicit fixture oracle: slots 8/9 are metadata/boundaries, not mounted phone prose.
    // This is the declared input case, not a copy of either presenter's classifier or paging loop.
    const cold=source==='host-replay'?events.slice(0,100):events.slice(-100),word=cold.find(e=>e.seq%10<8&&e.seq%10!==4),
      oracles={cold:{desktop:cold.map(e=>e.uuid),phone:cold.filter(e=>e.seq%10<8).map(e=>e.uuid),
        words:{[word.uuid]:word.text},paintedContains:{[word.uuid]:'fixture topic '+word.seq+'.'},lo:cold[0].seq,hi:cold.at(-1).seq}};
    return {schemaVersion:1, seed, source, viewId:source + ':' + sessionKey, sessionKey, descriptor,oracles,
      epoch:'fixture_epoch_' + number + '_1', revision:1, events,
      accountedBytes:events.reduce((n,e) => n + 2*bytes(e),0), requestedAccountedBytes:accountedBytes ?? null};
  }

  async function hashText(text) {
    const data = new TextEncoder().encode(text);
    if (globalThis.crypto?.subtle) return [...new Uint8Array(await crypto.subtle.digest('SHA-256', data))].map(n=>n.toString(16).padStart(2,'0')).join('');
    return require('node:crypto').createHash('sha256').update(data).digest('hex');
  }

  function hashFixture(value) {
    return hashText(JSON.stringify(value));
  }

  async function makeLibraryFixture({count = 3000, fixture = makeScaleFixture(), longNoteEvery = 250} = {}) {
    const body = {schemaVersion:1, kind:'message', text:'An invented saved answer.\n\nExact original evidence 🌱.', availability:'full'};
    const hash = await hashFixture(body), entries = {};
    const bodies={[hash]:body};
    for (let i=0; i<count; i++) {
      const event=fixture.events[i],key = event?.star?.key || 'item:' + fixture.sessionKey + '@saved_' + i;
      const evidence=event?.star?{schemaVersion:1,kind:'message',text:event.text,availability:'full'}:body,
        bodyHash=event?.star?await hashFixture(evidence):hash;
      bodies[bodyHash]=evidence;
      entries[key] = {kind:'message', role:event?.star?event.kind:i%5 ? 'assistant' : 'user', session:fixture.sessionKey,
        pinned_at:BASE_TIME+i, time:BASE_TIME+i, starred:i%7 !== 0, availability:'full', hash:bodyHash,
        note:i%longNoteEvery === 0 ? ('### A long kept note ' + i + '\n' + 'Exact note words, not a summary. '.repeat(450)) : 'A note for topic ' + i + '.',
        noted:BASE_TIME+i, label:{title:fixture.descriptor.title, role:fixture.descriptor.role, managerSession:fixture.descriptor.role==='Manager'?'901':null}};
    }
    return {schemaVersion:1, entries, bodies};
  }

  function makeStorage(initial = {}) {
    const data = new Map(Object.entries(initial)), log = [], listeners = new Map(), held = new Map(), notifications = [];
    let failure = null;
    const notify=(owner,change)=>{for(const [id,fn]of listeners)if(id!==owner){
      const deliver=()=>{notifications.push({recipient:id,...clone(change)});fn(clone(change));};
      if(held.has(id))held.get(id).push(deliver);else queueMicrotask(deliver);
    }};
    const set=(key,value,owner)=>{if(failure)throw new Error(failure);key=String(key);value=String(value);const oldValue=data.get(key) ?? null;
      data.set(key,value);log.push({type:'set',key,value,owner:owner || null});if(oldValue!==value)notify(owner,{key,oldValue,newValue:value});};
    const remove=(key,owner)=>{if(failure)throw new Error(failure);key=String(key);const oldValue=data.get(key) ?? null;
      data.delete(key);log.push({type:'remove',key,owner:owner || null});if(oldValue!==null)notify(owner,{key,oldValue,newValue:null});};
    const api={data, log, get length() { return data.size; }, key:i=>[...data.keys()][i] ?? null,
      getItem:key=>data.get(String(key)) ?? null,
      setItem:(key,value)=>set(key,value,null), removeItem:key=>remove(key,null),
      connect(id,onChange) { listeners.set(id,onChange);return {get length(){return data.size;},key:api.key,getItem:api.getItem,
        setItem:(key,value)=>set(key,value,id),removeItem:key=>remove(key,id),disconnect:()=>listeners.delete(id)}; },
      holdEvents(id) { if(held.has(id))throw Error('fixture storage actor already held');held.set(id,[]); },
      releaseEvents(id) { if(!held.has(id))throw Error('fixture storage actor not held');const queue=held.get(id);held.delete(id);for(const deliver of queue)queueMicrotask(deliver); },
      fail(message = 'fixture quota exceeded') { failure = message; }, recover() { failure = null; },
      snapshot() { return {entries:Object.fromEntries(data), keys:data.size, serializedBytes:bytes([...data]), writes:clone(log),notifications:clone(notifications),heldRecipients:[...held.keys()]}; }};
    return api;
  }

  // Finite C2 fixture projection only. Keep this wire shape aligned with
  // Handler._binding_reply/_binding_descriptor and the four binding builders.
  // Lifecycle, capabilities, targetRef and storeRef are not binding reply facts.
  function makeBindingReply(fixture, {projection, sessionKey, scope = 'main', leaf = null} = {}) {
    const row = fixture.descriptor, native = projection === 'native', oc = projection === 'opencode';
    const role = native || oc ? 'unknown' : typeof row.role === 'string' ? row.role : 'unknown';
    const rawProgram = native ? null : row.program ?? row.lineage?.program;
    const program = typeof rawProgram === 'string' && /^(?:program:)?[A-Z0-9]{6}$/.test(rawProgram) ?
      rawProgram.replace(/^program:/, '') : null;
    const scopeRef = oc ? 'main' : row.scopes?.find(item => item.label === scope)?.scopeRef ?? row.scopeRef;
    const binding = {projection, sessionKey, sessionRef:oc ? row.id || row.sessionRef : row.sessionRef,
      scopeRef, fileEpoch:projection === 'history' ? fixture.epoch ?? row.fileEpoch ?? null : null, leaf};
    if (projection === 'host') Object.assign(binding, {executionId:row.executionId, generation:row.generation});
    return {schemaVersion:1, backend:'conversation', outcome:'ok', status:'ok', error:null,
      descriptor:{viewId:projection + ':' + sessionKey + ':' + scope + ':' + (leaf || ''), sessionKey,
        roleFacts:{role, provenance:native ? 'native' : oc ? 'opencode' : row.roleSource || (projection === 'history' ? 'archive' : 'host'),
          isManager:role.toLowerCase() === 'manager', isMain:scope === 'main'},
        program, title:typeof row.title === 'string' ? row.title : null,
        label:typeof row.title === 'string' ? row.title : null},
      binding};
  }

  // @beacon[
  //   id=opc-pane-tests@makeReader,
  //   slice_labels=opc-pane,opc-conversation,
  //   kind=ast,
  //   comment=Isolated in-memory Library and four protocol readers plus the finite exact-binding wire reply. Native transcript zero-start and other readers tail-start defaults remain. Request-time snapshots can be held with selected abort-ignoring faults or lost after commit. Unknown routes raise a named fixture error and nonfixture origins never fall through to network.,
  // ]
  function makeReader({fixtures = SOURCES.map(source=>makeScaleFixture({source})), clock = {now:()=>Date.now()},
      origin = 'http://127.0.0.1:18001', library = {schemaVersion:1,entries:{},bodies:{}}} = {}) {
    const base = new URL(origin);
    // The headless runner uses loopback; an explicitly hosted isolated phone fixture may use its private HTTPS origin.
    // Both still have a closed in-memory transport: no absolute request can leave this one supplied origin.
    if (!['http:','https:'].includes(base.protocol) || ['9911','9899'].includes(base.port)) throw Error('fixture origin required');
    const datasets = new Map(fixtures.map(f=>[f.source,clone(f)])), requests = [], rules = [], pending = new Map(), cursors = new Map(), mutations = [], receipts = [];
    const marks = new Map(), itemEntries = clone(library.entries), bodies = clone(library.bodies), sends = new Map();
    const noteEvidence = new Map();
    let sequence = 0, cursorId = 0, itemRevision = 0;
    const env = (backend,data) => ({schemaVersion:1,backend,...data});
    const response = (data,status=200) => ({data,status});
    const stamp = () => typeof clock.now === 'function' ? clock.now() : clock.Date.now();
    const cursor = (f,at,kind) => { const key='fixture_cursor_' + (++cursorId); cursors.set(key,{source:f.source,epoch:f.epoch,at,kind}); return key; };
    const matchRule = (r,request) => (!r.host || r.host === request.host) && (!r.tab || r.tab === request.tab) && (!r.lane || r.lane === request.lane) &&
      (!r.source || r.source === request.source) && (!r.path || r.path === request.path) && (!r.lean || request.query.lean === '1') &&
      (!r.match || (typeof r.match === 'function' ? r.match(request) : request.url.includes(r.match)));
    const find = (path,q) => !/^\/api\/(?:history|opencode|claude)\//.test(path)?null:[...datasets.values()].find(f => path.startsWith('/api/history/') ? f.source === 'history' && (!q.key || q.key === f.sessionKey) :
      path.startsWith('/api/opencode/') ? f.source === 'opencode' && (!q.id || q.id === f.descriptor.sessionRef) :
      ['host-stored','host-replay'].includes(f.source) && (!q.sessionRef || q.sessionRef === f.descriptor.sessionRef) && (!q.executionId || q.executionId === f.descriptor.executionId));
    const itemRoute = (request, shared) => {
      const {method,query:q,body} = request;
      const failure = (status,code,error) => response({schemaVersion:1,status:code,error},status);
      if (method==='GET' && q.key && q.versions==='1') {
        const current=itemEntries[q.key]?.note || '', evidence=clone(noteEvidence.get(q.key) || []),
          snapshotRevision=String(itemRevision), words=new Set([current]);
        for (const {attempts} of evidence) for (const attempt of attempts)
          for (const text of Object.values(attempt)) words.add(text);
        return Promise.all([...words].map(async text=>({id:await hashText(text),text}))).then(versions=>
          response({schemaVersion:1,kind:'item',entityKey:q.key,current,snapshotRevision,versionCount:versions.length,versions,evidence}));
      }
      if (method==='GET' && !shared && q.key) {
        const entry=itemEntries[q.key];
        return entry ? response({schemaVersion:1,key:q.key,starred:!!entry.starred,entry:clone(entry),body:clone(bodies[entry.hash])}) :
          failure(404,'missing','fixture item missing');
      }
      if (method==='GET' && shared && !q.key && q.uncached!=='1' && q.rev===String(itemRevision))
        return response({schemaVersion:1,kind:'item-favorites',revision:String(itemRevision),unchanged:true});

      let result, kept, writeReply={};
      if (method==='POST') {
        let {key,schemaVersion,...command}=body || {};
        if (shared && schemaVersion!==1) return failure(400,'schema','item-favorites takes schemaVersion 1');
        if (shared && Object.hasOwn(command,'set')) {
          const setters=command.set && typeof command.set==='object' && !Array.isArray(command.set) ? Object.entries(command.set) : [];
          if (setters.length!==1) return failure(400,'schema','item-favorites writes one key at a time');
          [[key,command]]=setters;
          if (!command || typeof command!=='object' || Array.isArray(command)) return failure(400,'schema','an item command is an object');
        }
        const entry=Object.hasOwn(itemEntries,key) ? itemEntries[key] : null;
        if (!entry) return failure(404,'missing','fixture item missing');
        const before=entry.note || '', wasStarred=entry.starred,
          modern=Object.hasOwn(command,'text'), legacy=Object.hasOwn(command,'note'), star=Object.hasOwn(command,'starred');
        let words=modern ? command.text : command.note, base=command.base;
        if ((modern || legacy) && typeof words!=='string') return failure(400,'schema','fixture note text must be a string');
        if (shared) {
          const fields=Object.keys(command), only=(...allowed)=>fields.every(field=>allowed.includes(field));
          const valid=star ? (
            command.starred===true && (fields.length===1 || typeof command.ref==='string' && only('starred','ref','label')) ||
            command.starred===false && only('starred','ref','note') && (!legacy || words==='')) :
            modern!==legacy && only('text','note','base','operationId','retry') &&
              (!Object.hasOwn(command,'base') || typeof base==='string') &&
              (!Object.hasOwn(command,'operationId') || typeof command.operationId==='string' && command.operationId.length>0) &&
              (!Object.hasOwn(command,'retry') || typeof command.retry==='boolean');
          if (!valid) return failure(400,'schema','invalid item-favorites command');
        }
        if (modern || legacy) {
          if (shared && legacy) {
            words=words.replace(/\r\n?/g,'\n').trim();
            base=base?.replace(/\r\n?/g,'\n').trim();
          }
          let outcome='applied';
          // The scheduled conflicts replace overlapping words (or omit a base). This is not a line-merge oracle.
          if (shared && words!==before && base!==before) {
            outcome='keptBoth';
            kept=command.retry ? command.text ?? command.note : before;
            const operationId=command.operationId || 'fixture-note-'+request.id;
            const evidence=noteEvidence.get(key) || [];
            let record=evidence.find(record=>record.operationId===operationId);
            if (!record) evidence.push(record={schemaVersion:1,kind:'item',entityKey:key,operationId,attempts:[]});
            const attempt={submitted:command.text ?? command.note,...(command.base===undefined ? {} : {base:command.base}),
              ...(command.retry ? {} : {displaced:before})};
            if (!record.attempts.some(prior=>JSON.stringify(prior)===JSON.stringify(attempt))) record.attempts.push(attempt);
            noteEvidence.set(key,evidence);
            if (command.retry) words=before;
          }
          if (words!==before) {
            if (words) { entry.note=words; entry.noted=stamp()/1000; }
            else { delete entry.note; delete entry.noted; }
          }
          result={outcome,current:words};
        }
        if (star) entry.starred=command.starred;
        if (entry.starred!==wasStarred || (entry.note || '')!==before) itemRevision++;
        mutations.push({request:request.id,kind:'item',key,body:clone(body),committed:clone(entry)});
        writeReply={key,entry:star && command.starred || !shared && !star ? clone(entry) : null,
          ...(star && command.starred ? {saved:wasStarred ? 'existing' : 'restored'} : {})};
      } else if (method!=='GET') return failure(405,'method','item stars are GET or POST only');

      // Freeze the reply at commit, before hashing a kept version or scheduling delivery.
      const entries={}, stars={}, retainedNotes={}, retainedNoted={};
      for (const [key,entry] of Object.entries(itemEntries)) {
        if (!shared || entry.starred || entry.note) entries[key]=clone(entry);
        if (entry.starred && !shared) stars[key]=entries[key];
        if (!entry.starred && (entry.note || !shared)) {
          retainedNotes[key]=entry.note || '';
          if (entry.note) {
            retainedNoted[key]={...entries[key]};
            if (shared) delete retainedNoted[key].starred;
          }
        }
      }
      const reply={schemaVersion:1,revision:String(itemRevision),entries,retainedNotes,retainedNoted,
        ...(shared ? {kind:'item-favorites'} : {stars}),...writeReply};
      if (!result) return response(reply);
      result.snapshotRevision=reply.revision;
      const acknowledge=()=>{request.noteSave=result;return response({...reply,...result});};
      if (kept===undefined) return acknowledge();
      return hashText(kept).then(id=>{result.keptVersionId=id;return acknowledge();});
    };
    const protocol = (request,rule) => {
      const {path,query:q,method,body} = request, f = request.source && datasets.get(request.source);
      if (path === '/api/conversation/binding') {
        if (method !== 'GET') return response({schemaVersion:1,backend:'conversation',outcome:'unavailable',
          status:'method',error:'read-only binding fixture',descriptor:null,binding:null},405);
        const source = [...datasets.values()].find(sample => sample.sessionKey === q.sessionKey &&
          (q.projection === 'history' ? sample.source === 'history' :
            q.projection === 'opencode' ? sample.source === 'opencode' :
              q.projection === 'native' ? sample.source === 'host-replay' : sample.source === 'host-stored'));
        if (!source) return response({schemaVersion:1,backend:'conversation',outcome:'missing',status:'missing',
          error:'fixture exact identity is missing',descriptor:null,binding:null},404);
        return response(makeBindingReply(source,q));
      }
      if (path === '/api/claude/context') {
        // Refine's frozen context read (claude_live.py context@3256): freezes the eligible prose, mints the
        // leaf/fileEpoch/contextIdentity pin over this read's own tuple, and answers 'stored'.
        const host=f || [...datasets.values()].find(x=>x.source==='host-stored');
        const d=host?.descriptor;
        if (!d || d.backend !== 'claude' || q.targetRef !== d.targetRef)
          return response(env('claude',{status:'stale',error:'host handle expired; reselect'}),409);
        const prose=host.events.filter(e=>e.text&&!e.isMeta&&(e.kind==='user'||e.kind==='assistant'));
        const text=prose.map(e=>'['+(e.kind==='user'?'USER':'ASSISTANT')+']\n'+e.text).join('\n\n');
        const tuple=[d.executionId,d.generation,host.epoch,host.events.length,host.revision];
        return response(env('claude',{targetRef:q.targetRef,targetRevision:Number(q.targetRevision),storeRef:d.storeRef,
          sessionRef:d.sessionRef,scopeRef:d.scopeRef,leafRef:'leaf.'+tokenOf(tuple),fileEpoch:host.epoch,leafUuid:null,
          indexRevision:host.revision,executionId:d.executionId,generation:d.generation,source:'host',rowSource:'host',
          authority:'live',archived:false,contextIdentity:'ctx.'+tokenOf(tuple),text,bytes:bytes(text),
          turns:prose.length,users:prose.filter(e=>e.kind==='user').length,historyMode:q.historyMode||'budgeted',
          historyBoundaries:[],readAt:Math.floor(stamp()/1000),exclusions:[],status:'stored'}));
      }
      if (/^\/api\/(?:claude|opencode|history)\/events$/.test(path)) {
        if (!f) return response(env(path.includes('history')?'history':path.includes('opencode')?'opencode':'claude',{status:'missing',error:'fixture conversation missing'}),404);
        const d=f.descriptor;
        if (q.targetRef) {
          // A host targetRef read is the session's authority plus Refine's optional frozen pin, never mixed
          // with session/scope (claude_live.py events@2447, _get_target@1840, target_info@2866): the pin's
          // tuple is re-derived from the leaf token, so append-only growth keeps the identity while a replaced
          // generation or epoch refuses with the real codes, and a handle a restart re-issued answers 409 stale.
          if (q.sessionRef || q.scopeRef) return response(env(d.backend,{status:'schema',error:'mixed addressing forms'}),400);
          if (d.backend !== 'claude' || q.targetRef !== d.targetRef)
            return response(env('claude',{status:'stale',error:'host handle expired; reselect'}),409);
          let tuple=null;
          if (q.leafRef) {
            tuple=tokenJson(String(q.leafRef).replace(/^leaf\./,''));
            if (!tuple || tuple[0] !== d.executionId)
              return response(env('claude',{status:'stale-epoch',error:'host frozen path identity changed; reselect'}),409);
            if (tuple[1] !== d.generation)
              return response(env('claude',{status:'stale-generation',error:'host process generation replaced; reselect'}),409);
            if (String(tuple[2]) !== f.epoch)
              return response(env('claude',{status:'stale-epoch',error:'host epoch changed; reselect'}),409);
          }
          if (q.fileEpoch && q.fileEpoch !== f.epoch)
            return response(env('claude',{status:'stale-epoch',error:'host epoch changed; reselect'}),409);
          const tail=Math.max(0,f.events.length-100), events=clone(f.events.slice(tail));
          const info={schemaVersion:1,backend:'claude',source:d.source,role:d.role,uuid:d.uuid,scope:'main',
            executionId:d.executionId,generation:d.generation,targetRef:q.targetRef,storeRef:d.storeRef,
            sessionRef:d.sessionRef,scopeRef:d.scopeRef,fileEpoch:f.epoch,leafUuid:null,title:d.title,
            cwd:d.cwd,capabilities:d.capabilities,lifecycle:d.lifecycle,
            ...(tuple?{leafRef:q.leafRef,contextIdentity:'ctx.'+tokenOf(tuple)}:{})};
          return response(env('claude',{...info,events,eventUpdates:[],summaryUpdates:[],branches:[],traces:[],diagnostics:[],
            change:'snapshot',hasMore:false,nextCursor:null,deltaCursor:cursor(f,f.events.length,'delta'),rowsAhead:false,
            liveState:{native_session_state:'idle',primary_turn_open:false},busy:false,targetInfo:info}));
        }
        if (q.fileEpoch && q.fileEpoch !== f.epoch) return response(env(d.backend,{status:'stale-epoch',error:'fixture epoch renewed'}),409);
        const c=q.cursor && cursors.get(q.cursor);
        if (q.cursor && (!c || c.source !== f.source || c.epoch !== f.epoch)) return response(env(d.backend,{status:'stale',error:'fixture cursor renewed'}),409);
        const at=c ? c.at : q.fromSeq !== undefined ? Number(q.fromSeq) : f.source==='host-replay'?0:Math.max(0,f.events.length-100);
        if (!Number.isSafeInteger(at) || at<0) throw Error('invalid fixture position');
        // A protocol page is a slice of fixture records. The actual presenters alone decide what to retain/read next.
        const end=Math.min(f.events.length,at+(rule.short ?? 100)), events=clone(f.events.slice(at,end));
        for(const event of events)for(const holder of [event,...(event.calls || [])])if(holder.star)
          holder.star.ref=itemRef(d.backend,f.source==='history'?[f.sessionKey]:f.source==='opencode'?[d.sessionRef]:[d.sessionRef,d.scopeRef],event.seq);
        const more=end<f.events.length;
        const data=env(d.backend,{source:d.source,sessionRef:d.sessionRef,scopeRef:d.scopeRef,fileEpoch:f.epoch,
          ...(d.executionId?{executionId:d.executionId,generation:d.generation,role:d.role,uuid:d.uuid}:{}),
          targetRef:d.targetRef ?? null,leafRef:null,events,eventUpdates:[],summaryUpdates:[],branches:[],traces:[],diagnostics:[],
          status:rule.partial?'indexing':'complete',change:c?.kind === 'delta'?'append':'snapshot',
          hasMore:more,nextCursor:more?cursor(f,end,'forward'):null,deltaCursor:f.source === 'history'?null:cursor(f,end,'delta'),rowsAhead:more,
          liveState:{native_session_state:'idle',primary_turn_open:false},busy:false});
        if (q.lean === '1') data.lean=true;
        return response(data);
      }
      if (path === '/api/claude/sessions') return response(env('claude',{sessions:[...datasets.values()].filter(x=>x.descriptor.backend==='claude' && (!q.role || x.source==='host-stored')).map(x=>clone(x.descriptor)),status:'complete',hasMore:false}));
      if (path === '/api/opencode/programs') return response(env('opencode',{sessions:[...datasets.values()].filter(x=>x.source==='opencode').map(x=>clone(x.descriptor)),status:'complete',observedAt:stamp()/1000}));
      if (path === '/api/claude/state' || path === '/api/claude/target') {
        const t=[...datasets.values()].find(x=>x.source==='host-stored')?.descriptor;
        if(q.targetRef&&q.targetRef!==t?.targetRef)return response(env('claude',{status:'stale',error:'fixture target witness missing'}),409);
        if(path==='/api/claude/target'){
          const targetInfo={schemaVersion:1,...clone(t),status:'authority',leafRef:null,fileEpoch:null,leafUuid:null,contextIdentity:null};
          return response(env('claude',{...clone(t),status:'authority',leafRef:null,fileEpoch:null,leafUuid:null,contextIdentity:null,targetInfo}));
        }
        return response(env('claude',{...clone(t),status:'ready',targetInfo:clone(t),liveState:{native_session_state:'idle',primary_turn_open:false},pendingReceipts:[],incidents:[]}));
      }
      if (path === '/api/claude/send' || path === '/api/claude/receipt') {
        const t=[...datasets.values()].find(x=>x.source==='host-stored')?.descriptor;
        if(method==='POST'){
          if(body.executionId!==t?.executionId||body.generation!==t?.generation||body.targetRef!==t?.targetRef)
            return response(env('claude',{status:'target-mismatch',error:'fixture Send witness mismatch'}),409);
          if(sends.has(body.messageUuid))throw Error('fixture observed a repeated Send POST');
          sends.set(body.messageUuid,{execution_id:t.executionId,generation:t.generation,message_uuid:body.messageUuid,
            original:body.original,submitted:body.submitted,durable:true,acknowledged:true,status:'acknowledged'});
          mutations.push({request:request.id,kind:'inert-send',body:clone(body),committed:clone(sends.get(body.messageUuid))});
        }
        return response(env('claude',{...clone(t),receipt:clone(sends.get(body?.messageUuid || q.messageUuid))}));
      }
      if (path === '/api/claude/subagents') return response(env('claude',{sessions:[],hasMore:false,status:'complete'}));
      if (path === '/api/claude/turns') return response(env('claude',{uuid:q.uuid,turnFacts:null}));
      if (path === '/api/opencode/activity') return response(env('opencode',{active:[],sessions:[],status:'complete',observedAt:stamp()/1000}));
      if (path === '/api/telemetry') return response(env('telemetry',{status:'unavailable',error:'fixture telemetry unavailable',sessions:{}}),503);
      if (path === '/api/tool-selection') return response({epoch:'fixture_mail',revision:0,selection:null});
      if (path===ITEM_FAVORITES || path==='/api/item-stars') return itemRoute(request,path===ITEM_FAVORITES);
      if (path.startsWith('/api/marks/')) {
        const kind=path.slice('/api/marks/'.length), of=q.of || '',
          session=q.session ?? body?.session ?? (of.startsWith('item:')?of.slice(5,of.lastIndexOf('@')):''), key=kind+':'+session;
        if (!OTHER_MARK_KINDS.has(kind)) return response({schemaVersion:1,status:'missing',error:'no such mark kind'},404);
        const doc=marks.get(key) || {entries:{},revision:0};
        if (method==='POST') {
          for (const [item,value] of Object.entries(body.set || body.entries || {})) {
            if (value===null) delete doc.entries[item];
            else doc.entries[item]=kind==='round-reads'?{read:value,at:stamp()/1000}:value;
          }
          doc.revision++; marks.set(key,doc); mutations.push({request:request.id,kind,session,body:clone(body),committed:clone(doc)});
        }
        return response({schemaVersion:1,kind,session,entries:clone(doc.entries),reads:clone(doc.entries),since:0,revision:String(doc.revision),available:true,unchanged:false});
      }
      if (path === '/api/item-stars/body') { const entry=itemEntries[q.key]; return entry && bodies[entry.hash] ? response({schemaVersion:1,...clone(bodies[entry.hash])}) : response({schemaVersion:1,error:'fixture body missing'},404); }
      if (path === '/api/item-stars/resolve') {
        const f=[...datasets.values()].find(f=>f.events.some(e=>e.star?.key===q.key || e.calls?.some(c=>c.star?.key===q.key)));
        if(!f)return response({schemaVersion:1,key:q.key,available:false,complete:true,seq:null,live:null,history:null});
        const d=f.descriptor,row=f.events.find(e=>e.star?.key===q.key || e.calls?.some(c=>c.star?.key===q.key)),
          address=f.source==='history'?[f.sessionKey]:f.source==='opencode'?[d.sessionRef]:[d.sessionRef,d.scopeRef];
        if(q.reader){const reader=JSON.parse(q.reader),same=reader.backend===d.backend&&JSON.stringify(reader.address)===JSON.stringify(address);
          return response({schemaVersion:1,key:q.key,session:f.sessionKey,reader,seq:same?row.seq:null,available:same,complete:same,fileEpoch:f.epoch});}
        return response({schemaVersion:1,key:q.key,session:f.sessionKey,seq:null,
          live:f.source==='history'?null:f.source==='opencode'?{backend:'opencode',id:d.sessionRef}:{backend:'claude',executionId:d.executionId || null,uuid:d.uuid,agentId:null,verified:false},
          history:f.source==='history'?{key:f.sessionKey,sessionRef:d.sessionRef,scopeRef:d.scopeRef,title:d.title}:null});
      }
      if (path === '/api/item-stars/note-context') return response({schemaVersion:1,error:'fixture context intentionally unavailable'},503);
      if (path === '/__fixture__/refine') return response({choices:[{finish_reason:'stop',message:{content:'Refined fixture note — complete inert response.'}}]});
      if (path === '/api/claude/accounts' || path === '/api/chatgpt/accounts') return response({schemaVersion:1,available:false,error:'fixture account unavailable'},503);
      if (path === '/api/program-cards') return response({schemaVersion:1,groups:[],card_cores:[],as_of:stamp()/1000});
      if (path === '/api/opencode/manager') return response(env('opencode',{status:'view-only',error:'fixture OpenCode reader is not a Send target'}),403);
      if (path === '/api/pins') return response({schemaVersion:1,pins:{}});
      if (path === '/api/showcase') return response({schemaVersion:1,showcase:{}});
      if (path === '/api/bookmarks') return response({schemaVersion:1,bookmarks:{}});
      if (path === '/api/session-notes') return response({schemaVersion:1,notes:{}});
      if (path === '/api/usage') return response({schemaVersion:1,error:'fixture usage unavailable'},403);
      const error = Error('FixtureProtocolError: No live transport permitted; unmodelled fixture route: ' + path);
      error.name = 'FixtureProtocolError';
      throw error;
    };
    const api = {
      origin:base.origin,datasets,requests,mutations,receipts,pending,library:{entries:itemEntries,bodies},marks,
      plan(rule) { const r={...rule,id:rule.id || 'rule_' + (rules.length+1)}; rules.push(r); return r.id; },
      async fetch(input,options={},actor={}) {
        const u=new URL(String(input),base), method=String(options.method || 'GET').toUpperCase();
        if (u.origin !== base.origin || ['9911','9899'].includes(u.port)) throw Error('No live transport permitted: ' + u.origin);
        const q=Object.fromEntries(u.searchParams),f=find(u.pathname,q);
        const request={id:'request_' + (++sequence),host:actor.host || 'fixture',tab:actor.tab || 'one',url:u.pathname+u.search,
          path:u.pathname,query:q,method,body:options.body?JSON.parse(options.body):null,at:stamp(),source:f?.source ?? null,
          lane:method==='POST'?'ack':u.pathname.endsWith('/events')?'read':/\/sessions$|\/programs$/.test(u.pathname)?'inventory':/\/state$|\/target$/.test(u.pathname)?'validation':'auxiliary'};
        requests.push(request);
        const ri=rules.findIndex(r=>matchRule(r,request)),rule=ri<0?{}:rules.splice(ri,1)[0]; request.rule=rule.id ?? null;
        let result;
        try {
          result=rule.reply !== undefined ? response(clone(rule.reply),rule.status || 200) : protocol(request,rule);
          if (result instanceof Promise) result=await result;
          if (rule.rawText !== undefined) result={...result,rawText:String(rule.rawText)};
        }
        catch(error) { request.error=error.message; throw error; }
        if (rule.status) result.status=rule.status;
        if (rule.error) result=response({schemaVersion:1,backend:f?.descriptor.backend || 'claude',status:'unavailable',error:rule.error},rule.status || 503);
        if (rule.hold || rule.fail) return new Promise((resolve,reject)=>{
          const send = override => {
            pending.delete(request.id);
            if (rule.fail || override?.fail) { request.error=override?.fail || rule.fail; request.deliveredAt=stamp(); reject(new Error(request.error)); return; }
            const payload=override?.reply === undefined?result:response(clone(override.reply),override.status || 200);
            request.status=payload.status; request.deliveredAt=stamp(); request.reply=clone(payload.data);
            receipts.push({request:request.id,status:payload.status,at:stamp()}); resolve(new Response(payload.rawText ?? JSON.stringify(payload.data),{status:payload.status}));
          };
          pending.set(request.id,{request,send});
          if (rule.fail && !rule.hold) send();
          if (!rule.ignoreAbort) options.signal?.addEventListener('abort',()=>{pending.delete(request.id);request.error='AbortError';reject(new DOMException('fixture request aborted','AbortError'));},{once:true});
        });
        request.status=result.status; request.deliveredAt=stamp(); request.reply=clone(result.data);
        receipts.push({request:request.id,status:result.status,at:stamp()});
        return new Response(result.rawText ?? JSON.stringify(result.data),{status:result.status});
      },
      actor(host,tab='one') { return {fetch:(input,options)=>api.fetch(input,options,{host,tab})}; },
      release(id,override) { const p=pending.get(id) || [...pending.values()].find(x=>x.request.rule === id); if (!p) throw Error('held fixture request missing: '+id); p.send(override); },
      renew(source,{epoch,generation}={}) {
        const f=datasets.get(source); if (!f) throw Error('fixture source missing');
        f.revision++; f.epoch=epoch || 'fixture_epoch_'+source.replaceAll('-','_')+'_'+f.revision;
        if (generation !== undefined) f.descriptor.generation=generation;
        return clone({source,epoch:f.epoch,generation:f.descriptor.generation,revision:f.revision});
      },
      restart(source) {
        // A pane-server restart (README@164): every handle is re-issued. Same execution and process
        // generation — the host keeps the sessions — but a fresh targetRef the old pins cannot name.
        const f=datasets.get(source); if (!f) throw Error('fixture source missing');
        f.revision++; f.descriptor.targetRef=('fixture_target_restart_'+f.revision).padEnd(32,'r');
        return clone({source,targetRef:f.descriptor.targetRef,generation:f.descriptor.generation,epoch:f.epoch});
      },
      change(source,{insert=[],remove=[],finalize=[]}={}) {
        const f=datasets.get(source); if (!f) throw Error('fixture source missing');
        f.events=f.events.filter(e=>!remove.includes(e.uuid));
        for (const update of finalize) { const e=f.events.find(e=>e.uuid===update.uuid); if (!e) throw Error('fixture finalized row missing'); Object.assign(e,clone(update),{partial:false}); }
        for (const {at,event} of insert) f.events.splice(at,0,clone(event));
        f.events.forEach((e,seq)=>e.seq=seq); f.revision++;
        return {source,revision:f.revision,rowIds:f.events.map(e=>e.uuid)};
      }
    };
    return api;
  }

  const same = (a,b) => JSON.stringify(a) === JSON.stringify(b);
  // @beacon[
  //   id=opc-pane-tests@observePresenter,
  //   slice_labels=opc-pane,opc-conversation,
  //   kind=ast,
  //   comment=Records actual presenter snapshots and compares explicit trace oracles for rows words coverage commands focus and receipts; it cannot fill missing rows or turn unavailable into empty success.,
  // ]
  function observePresenter(presenter, expected = {}) {
    const snapshot=presenter.snapshot(), checks=[];
    const check=(name,actual,wanted)=>checks.push({name,passed:same(actual,wanted),actual:clone(actual),expected:clone(wanted)});
    if (!snapshot || !Array.isArray(snapshot.rows)) throw Error('presenter observation requires actual rows');
    for (const [key,value] of Object.entries(expected)) {
      if (key==='rowIds') check(key,snapshot.rows.map(r=>r.rowId),value);
      else if (key==='containsRows') for (const id of value) check('contains:'+id,snapshot.rows.some(r=>r.rowId===id),true);
      else if (key==='words') for (const [id,text] of Object.entries(value)) check('words:'+id,snapshot.rows.find(r=>r.rowId===id)?.sourceText,text);
      else if (key==='paintedContains') for (const [id,text] of Object.entries(value)) check('painted:'+id,snapshot.rows.find(r=>r.rowId===id)?.paintedText?.includes(text) ?? false,true);
      else if (key==='coverage') for (const [field,wanted] of Object.entries(value)) check('coverage:'+field,snapshot.coverage?.[field],wanted);
      else check(key,snapshot[key],value);
    }
    if (snapshot.status==='empty' && snapshot.error) check('error-is-not-empty',snapshot.status,'unavailable');
    const ids=snapshot.rows.map(r=>r.rowId);
    check('unique-observed-row-identities',new Set(ids).size,ids.length);
    if(snapshot.rows.some(r=>r.connected!==undefined))check('observed-rows-are-mounted',snapshot.rows.every(r=>r.connected===true),true);
    return {actor:presenter.id,snapshot,checks,passed:checks.every(c=>c.passed)};
  }

  // @beacon[
  //   id=opc-pane-tests@runTrace,
  //   slice_labels=opc-pane,opc-conversation,
  //   kind=ast,
  //   comment=One action dispatcher for actual desktop and phone adapters plus fixture fault schedules; nonawaited operations permit genuine held-request interleavings and baseline probes remain distinct from passing checks.,
  // ]
  async function runTrace({trace,presenters,reader,clock} = {}) {
    const observations=[],dispatches=[],operations=new Map(),probes=[];
    const started={requests:reader?.requests.length || 0,mutations:reader?.mutations.length || 0,receipts:reader?.receipts.length || 0};
    for (let index=0; index<trace.length; index++) {
      const action=trace[index], actors=presenters.filter(p=>!action.actors || action.actors.includes(p.id));
      if (action.type==='plan') reader.plan(action.rule);
      else if (action.type==='release') reader.release(action.id,action.override);
      else if (action.type==='advance') await clock.advance(action.ms);
      else if (action.type==='renew') reader.renew(action.source,action.value);
      else if (action.type==='change') reader.change(action.source,action.value);
      else if (action.type==='join') {
        if(!operations.has(action.id))throw Error('trace operation missing: '+action.id);
        const result=await operations.get(action.id);operations.delete(action.id);
        if(result.error&&!action.expectError)throw Error(result.error);
        if(action.expectError&&!result.error)throw Error('expected trace operation error missing: '+action.id);
      }
      else if (action.type!=='observe') {
        const operation=Promise.all(actors.map(async actor=>{
          dispatches.push({index,actor:actor.id,action:clone(action),at:clock?.now?.() ?? Date.now()});
          return actor.dispatch(action);
        }));
        // Attach the rejection handler immediately; a deliberately held failure must not become an unhandled rejection.
        if (action.await===false) { const tracked=operation.then(value=>({value}),error=>({error:String(error.stack || error)})); operations.set(action.id || 'action_'+index,tracked); }
        else await operation;
      }
      if (action.expect || action.type==='observe') for (const actor of actors) {
        const expected=action.expect?.[actor.id] || action.expect?.all || {}, observation=observePresenter(actor,expected);
        observations.push({index,...observation});
        if (action.probe) probes.push({id:action.probe,actor:actor.id,met:observation.passed,checks:observation.checks});
      }
    }
    return {schemaVersion:1,dispatches,observations,probes,pendingOperations:[...operations.keys()],
      passed:observations.filter(o=>!trace[o.index].probe).every(o=>o.passed),
      requests:clone(reader?.requests.slice(started.requests) || []),mutations:clone(reader?.mutations.slice(started.mutations) || []),receipts:clone(reader?.receipts.slice(started.receipts) || [])};
  }
  return {SOURCES,ITEM_FAVORITES,makeClock,makeReader,makeBindingReply,runTrace,observePresenter,makeScaleFixture,makeLibraryFixture,makeStorage,hashFixture,bytes};
});
