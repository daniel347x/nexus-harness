// The View page controller (static/glimpse.js) in a VM with a small fake DOM, a recording B2 transport and a
// recording stand-in for the extension's GlimpseMd: the requests it sends, what it paints, what it copies, and what it
// never does (cache refresh unasked, a second renderer, an old reply over a new choice). glimpse-view.html runs the
// actual page with the actual shared renderer.
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const root=path.join(__dirname,'../static');
const source=fs.readFileSync(path.join(root,'glimpse.js'),'utf8');
const pageHtml=fs.readFileSync(path.join(root,'glimpse.html'),'utf8');

class El {
  constructor(id,tag='div'){this.id=id;this.tag=tag;this.value='';this.checked=false;this.hidden=false;this.disabled=false;this.open=true;this._text='';this._html='';
    this.dataset={};this.style={};this.children=[];this.attrs={};this.events={};this.scrollTop=0;this.scrollLeft=0;this.clientHeight=400;
    this.classList={add(){},remove(){},contains:()=>false};}
  get textContent(){return this._text+this.children.map(c=>c.textContent||'').join('');}
  set textContent(t){this._text=String(t);this.children=[];}
  get innerHTML(){return this._html;} set innerHTML(h){this._html=String(h);this.children=[];}
  get firstChild(){return this.children[0]||null;}
  get options(){return this.children;}
  append(...nodes){for(const n of nodes){if(n.fragment)this.children.push(...n.children);else this.children.push(n);}}
  replaceChildren(...nodes){this.children=[];this._text='';this.append(...nodes);}
  remove(){}
  setAttribute(k,v){this.attrs[k]=String(v);} getAttribute(k){return this.attrs[k]??null;} hasAttribute(k){return k in this.attrs;}
  addEventListener(type,fn){(this.events[type]??=[]).push(fn);}
  fire(type,extra={}){for(const fn of this.events[type]||[])fn({type,target:this,preventDefault(){},shiftKey:false,...extra});}
  click(){this.fire('click');}
  querySelector(sel){return sel==='.g-seg'?(this.seg??=new El(this.id+'-seg')):null;}
  querySelectorAll(){return [];}
  getBoundingClientRect(){return {top:0,left:0,width:100,height:20,bottom:20,right:100};}
  closest(){return null;} select(){}
}

// One page load: elements by id, a transport whose replies the test controls, and a GlimpseMd stand-in.
function page({narrow=true,embedded=false,shared=true,assetFailures=[],catalog}={}) {
  const els=new Map(),el=id=>{if(!els.has(id))els.set(id,new El(id,/dock|group|sort|direction/.test(id)?'select':'div'));return els.get(id);};
  el('g-sort').value='none';el('g-direction').value='desc';el('g-direction').hidden=true;
  const log={fetches:[],renders:[],clipboard:[],toHtml:[],marked:0,compile:[]},pending=[];
  let renderReply=body=>({status:200,body:{schemaVersion:1,markdown:'# Doc for '+JSON.stringify(body.value)+'\n',bytes:42,renderedAt:'2026-10-22T07:42:10Z',request:body}});
  const respond=(status,body)=>({ok:status>=200&&status<300,status,json:async()=>body});
  const fetch=async(url,options={})=>{
    log.fetches.push([String(url),options.method||'GET']);
    if(url==='/api/glimpse/catalog')return catalog?respond(...catalog):respond(200,{schemaVersion:1,docks:[{handle:'[ap:DOCK01]',name:'⭐ Pane Views Dock'}],groups:[{handle:'grp-1',name:'opc pane'}],errors:[]});
    if(url==='/api/glimpse/render'){const body=JSON.parse(options.body);log.renders.push(body);
      const reply=await renderReply(body);if(reply==='defer')return new Promise(resolve=>pending.push(r=>resolve(respond(r.status,r.body))));return respond(reply.status,reply.body);}
    if(url==='/api/glimpse/cache-refresh')return respond(200,{schemaVersion:1,attemptedAt:'a',completedAt:'2026-10-22T07:50:03Z'});
    if(String(url).startsWith('/nexus-md/'))return respond(404,{schemaVersion:1,status:'request',error:'Missing NEXUS asset glimpse-md-render.js in checkout /x; set nexus_checkout in ~/.config/opencode-companion/pane-glimpse.json, then restart pane'});
    throw new Error('unexpected request '+url);
  };
  const GlimpseMd=Object.freeze({
    toHtml:(md,opts)=>{log.toHtml.push({md,opts:{...opts}});if(opts.view==='source'&&opts.onSearchState)opts.onSearchState(opts.findRegex?{count:3,current:0}:{count:0,current:-1});
      return (opts.view==='source'?'<pre class="glimpse-md-preview-plain">':'<section data-shared>')+md+(opts.view==='source'?'</pre>':'</section>');},
    compileSourceSearch:q=>{log.compile.push(q);return q.includes('"')&&q.split('"').length%2===0?{ok:false,error:'unbalanced quotes'}:{ok:true,regex:q.trim()?new RegExp(q.trim(),'gi'):null};},
    sourceHtml:()=>{throw new Error('the page goes through toHtml');},escapeHtml:t=>t});
  const document={getElementById:el,createElement:tag=>new El(null,tag),createDocumentFragment:()=>Object.assign(new El(null),{fragment:true}),
    body:new El('body'),execCommand:()=>false};
  const win={document,fetch,console,setTimeout,clearTimeout,performance,Promise,JSON,Number,Math,Date,Object,String,Array,RegExp,Error,Set,Map,
    navigator:{clipboard:{writeText:t=>{log.clipboard.push(t);return Promise.resolve();}}},
    matchMedia:()=>({matches:narrow}),glimpseAssetFailures:[...assetFailures],
    marked:{parse:()=>{log.marked++;return '<p>pane marked</p>';}},...(shared?{GlimpseMd}:{})};
  win.window=win;win.globalThis=win;win.parent=embedded?{}:win;
  vm.runInNewContext(source,win);
  return {api:win.opcGlimpseView,el,log,win,pending,setReply:f=>{renderReply=f;},
    settle:()=>new Promise(r=>setTimeout(r,5)),
    pick:(id,i)=>{el('g-'+id).value=String(i);el('g-'+id).fire('change');}};
}
const flush=()=>new Promise(r=>setTimeout(r,5));

test('cold start: one catalog read, nothing rendered, no cache refresh; full names listed',async()=>{
  const p=page();await flush();
  assert.deepEqual(p.log.fetches,[['/api/glimpse/catalog','GET']]);
  assert.deepEqual(p.el('g-dock').children.map(o=>o.textContent),['Choose a Dock…','⭐ Pane Views Dock']);
  assert.deepEqual(p.el('g-group').children.map(o=>o.textContent),['Choose a slice group…','opc pane']);
  assert.equal(p.el('g-catalog-status').textContent,'1 favorite Docks · 1 slice groups');
});

test('exact B2 requests: a phone Dock is compact; a node renders its body; desktop opens full',async()=>{
  const p=page();await flush();
  p.pick('dock',1-1);await flush();
  assert.equal(JSON.stringify(p.log.renders.at(-1)),'{"kind":"parcel","value":{"dock":"[ap:DOCK01]"},"options":{"headings_only":true}}');
  p.pick('group',0);await flush();
  assert.equal(JSON.stringify(p.log.renders.at(-1)),'{"kind":"parcel","value":{"group":"grp-1"},"options":{"headings_only":true}}');
  p.el('g-handle').value=' [ap:C3Q9NM] ';p.el('g-handle-form').fire('submit');await flush();
  assert.equal(JSON.stringify(p.log.renders.at(-1)),'{"kind":"parcel","value":{"node":"[ap:C3Q9NM]"},"options":{"headings_only":false}}');
  const seg=p.el('g-handle-form').querySelector('.g-seg');
  seg.fire('click',{target:{closest:()=>({dataset:{how:'subtree'}})}});p.el('g-handle-form').fire('submit');await flush();
  assert.equal(JSON.stringify(p.log.renders.at(-1)),'{"kind":"parcel","value":{"subtree":"[ap:C3Q9NM]"},"options":{"headings_only":true}}');
  const desk=page({narrow:false});await flush();desk.pick('dock',0);await flush();
  assert.equal(desk.log.renders.at(-1).options.headings_only,false);
  const framed=page({narrow:false,embedded:true});await flush();framed.pick('dock',0);await flush();
  assert.equal(framed.log.renders.at(-1).options.headings_only,true,'inside /m the page is a phone page');
});

test('the spec box sends Parcel or Estate as chosen, never guessed; odd specs pass through as typed',async()=>{
  const p=page();await flush();const seg=p.el('g-spec-box').querySelector('.g-seg'),as=kind=>seg.fire('click',{target:{closest:()=>({dataset:{kind}})}});
  p.el('g-spec').value='{"symbols":["glimpseStart"],"root":"25a49a99"}';p.el('g-spec-render').click();await flush();
  assert.equal(JSON.stringify(p.log.renders.at(-1)),'{"kind":"parcel","value":{"symbols":["glimpseStart"],"root":"25a49a99"},"options":{"headings_only":false}}');
  p.el('g-spec').value='opc · pane slice group';p.el('g-spec-render').click();await flush();
  assert.equal(JSON.stringify(p.log.renders.at(-1)),'{"kind":"parcel","value":"opc · pane slice group","options":{"headings_only":true}}');
  as('estate');p.el('g-spec').value='[ap:ESTATE1]';p.el('g-spec-render').click();await flush();
  assert.equal(JSON.stringify(p.log.renders.at(-1)),'{"kind":"estate","value":"[ap:ESTATE1]","options":{"headings_only":true}}');
  as('parcel');p.el('g-spec').value='{"node": oops';p.el('g-spec-render').click();await flush();
  assert.equal(p.log.renders.at(-1).value,'{"node": oops');
});

test('options: sort with direction only for a date sort, recent; Full clears headings-only and recent',async()=>{
  const p=page();await flush();p.pick('dock',0);await flush();
  p.el('g-sort').value='created';p.el('g-sort').fire('change');await flush();
  assert.equal(JSON.stringify(p.log.renders.at(-1).options),'{"headings_only":true,"sort_by":"created","sort_direction":"desc"}');
  assert.equal(p.el('g-direction').hidden,false);
  p.el('g-recent').value='1w';p.el('g-recent').fire('change');await flush();
  assert.equal(p.log.renders.at(-1).options.recent,'1w');
  assert.equal(p.el('g-compact').hidden,false);
  assert.equal(p.el('g-compact-text').textContent,'Compact view: headings only · recent 1w, not the whole document.');
  p.el('g-full').click();await flush();
  assert.equal(JSON.stringify(p.log.renders.at(-1).options),'{"headings_only":false,"sort_by":"created","sort_direction":"desc"}');
  assert.equal(p.el('g-compact').hidden,true);
  assert.match(p.el('g-asof').textContent,/ · full · by created, newest first · /);
});

test('Refresh re-sends the current request exactly; only the Refresh cache button refreshes the cache, once per tap',async()=>{
  const p=page();await flush();p.pick('dock',0);await flush();
  const before=JSON.stringify(p.log.renders.at(-1));
  p.el('g-refresh').click();await flush();p.el('g-full').click();await flush();p.el('g-source').click();p.el('g-rendered').click();
  assert.equal(JSON.stringify(p.log.renders[1]),before);
  assert.equal(p.log.fetches.filter(([u])=>u==='/api/glimpse/cache-refresh').length,0);
  p.el('g-cache').click();await flush();
  assert.equal(p.log.fetches.filter(([u])=>u==='/api/glimpse/cache-refresh').length,1);
  assert.match(p.el('g-note').textContent,/^Cache refreshed at .+ · tap Refresh to render from it$/);
  assert.equal(p.log.renders.length,3,'no render rides on the cache refresh');
});

test('the newest choice wins: an older reply arriving later is dropped',async()=>{
  const p=page();await flush();
  p.setReply(body=>body.value.dock?'defer':{status:200,body:{schemaVersion:1,markdown:'# newest\n',bytes:10,renderedAt:'2026-10-22T07:43:00Z',request:body}});
  p.pick('dock',0);await flush();
  p.el('g-handle').value='[ap:NEWEST]';p.el('g-handle-form').fire('submit');await flush();
  assert.equal(p.api.state.held.markdown,'# newest\n');
  p.pending[0]({status:200,body:{schemaVersion:1,markdown:'# old dock\n',bytes:11,renderedAt:'2026-10-22T07:42:00Z',request:p.log.renders[0]}});await flush();
  assert.equal(p.api.state.held.markdown,'# newest\n');
  assert.equal(p.api.state.held.label,'Node · [ap:NEWEST]');
  assert.match(p.el('g-asof').textContent,/^Node · \[ap:NEWEST\] · Rendered at /);
});

test('as-of is the render time with the applied options; a failure keeps the last document, labelled last successful',async()=>{
  const p=page();await flush();p.el('g-handle').value='3f3754e2';p.el('g-handle-form').fire('submit');await flush();
  assert.match(p.el('g-asof').textContent,/^Node · 3f3754e2 · Rendered at .+ · daemon cache snapshot · full · 42 bytes$/);
  assert.equal(p.el('g-asof').dataset.last,'false');
  const held=p.api.state.held;
  p.setReply(()=>({status:502,body:{schemaVersion:1,status:'daemon',error:'Open a Workflowy tab with the NEXUS extension on the PC; groups/Docks/symbols need its settings. Raw node/subtree works without it. no tab'}}));
  p.pick('dock',0);await flush();
  assert.equal(p.api.state.held,held);
  assert.match(p.el('g-asof').textContent,/^Last successful: Node · 3f3754e2 · Rendered at /);
  assert.equal(p.el('g-asof').dataset.last,'true');
  assert.equal(p.el('g-error').hidden,false);
  assert.match(p.el('g-error').textContent,/^⚠ Dock · ⭐ Pane Views Dock · Open a Workflowy tab/);
  p.el('g-copy').click();await flush();
  assert.equal(p.log.clipboard.at(-1),held.markdown);
});

test('painting is the shared GlimpseMd output, assigned as returned; never the page\'s marked; Copy MD is the whole held Markdown',async()=>{
  const p=page();await flush();
  const big='# Big\n\n'+'A paragraph of the document.\n\n'.repeat(5000);
  p.setReply(body=>({status:200,body:{schemaVersion:1,markdown:big,bytes:big.length,renderedAt:'2026-10-22T07:44:00Z',request:body}}));
  p.el('g-handle').value='[ap:BIG]';p.el('g-handle-form').fire('submit');await flush();
  const call=p.log.toHtml.at(-1);
  assert.equal(call.md,big);
  assert.equal(call.opts.view,'rendered');assert.equal(call.opts.contentFormat,'markdown');
  assert.equal(p.api.state.painted,'<section data-shared>'+big+'</section>');
  assert.equal(p.log.marked,0,'no second Markdown renderer');
  p.el('g-copy').click();await flush();
  assert.equal(p.log.clipboard.at(-1),big);
  assert.notEqual(p.log.clipboard.at(-1),p.el('g-doc').textContent);
});

test('Source and find use the shared compiler and the shared count/current; Rendered find switches to Source; no request',async()=>{
  const p=page();await flush();p.el('g-handle').value='[ap:X]';p.el('g-handle-form').fire('submit');await flush();
  const renders=p.log.renders.length;
  p.el('g-find').value='doc';p.el('g-find').fire('input');
  assert.deepEqual(p.log.compile.at(-1),'doc');
  assert.equal(p.api.state.view,'source');
  assert.equal(p.log.toHtml.at(-1).opts.view,'source');
  assert.equal(String(p.log.toHtml.at(-1).opts.findRegex),'/doc/gi');
  assert.equal(p.el('g-count').textContent,'1 / 3');
  p.el('g-find').value='"open';p.el('g-find').fire('input');
  assert.equal(p.el('g-count').textContent,'unbalanced quotes');
  assert.equal(p.el('g-count').dataset.error,'true');
  p.el('g-rendered').click();
  assert.equal(p.log.toHtml.at(-1).opts.view,'rendered');
  assert.equal(p.log.renders.length,renders);
});

test('a catalog failure is a line, not a blocker; a pasted node still renders',async()=>{
  const p=page({catalog:[502,{schemaVersion:1,status:'daemon',error:'daemon unreachable'}]});await flush();
  assert.equal(p.el('g-catalog-errors').textContent,'Catalog: daemon unreachable');
  assert.match(p.el('g-catalog-status').textContent,/a pasted handle still works/);
  p.el('g-handle').value='3f3754e2';p.el('g-handle-form').fire('submit');await flush();
  assert.equal(p.api.state.held.label,'Node · 3f3754e2');
  const partial=page({catalog:[200,{schemaVersion:1,docks:[{handle:'d',name:'D'}],groups:[],errors:[{source:'groups',error:'Open a Workflowy tab … no tab'}]}]});await flush();
  assert.equal(partial.el('g-catalog-errors').textContent,'Slice groups unavailable: Open a Workflowy tab … no tab');
  assert.equal(partial.el('g-dock').children.length,2);
});

test('a missing shared renderer is named with the setting and the pane\'s diagnostic; nothing substitutes for it',async()=>{
  const p=page({shared:false,assetFailures:['/nexus-md/glimpse-md-render.js']});await flush();await flush();
  assert.equal(p.el('g-assets').hidden,false);
  assert.match(p.el('g-assets').textContent,/did not all load: \/nexus-md\/glimpse-md-render\.js\./);
  assert.match(p.el('g-assets').textContent,/pane-glimpse\.json/);
  assert.match(p.el('g-assets').textContent,/Missing NEXUS asset glimpse-md-render\.js in checkout \/x/);
  p.el('g-handle').value='3f3754e2';p.el('g-handle-form').fire('submit');await flush();
  assert.match(p.el('g-doc').textContent,/^Cannot paint: the shared renderer did not load/);
  assert.equal(p.log.marked,0);
  assert.ok(p.api.state.held.markdown.startsWith('# Doc'));
});

test('glimpse.html: only the extension\'s shared renderer, no frame/sanitizer; glare follower only when embedded',()=>{
  assert.doesNotMatch(pageHtml,/vendor\/marked|purify|message-markdown|<iframe|sandbox|Content-Security-Policy/i);
  const head=pageHtml.match(/<script>([\s\S]*?)<\/script>/)[1];
  assert.ok(pageHtml.indexOf(head)<pageHtml.indexOf('/glare.js'),'the follower mark is set before glare.js runs');
  for(const [embedded,expected] of [[false,false],[true,true]]){
    const attrs={},doc={documentElement:{setAttribute:(k)=>{attrs[k]=true;}}},ctx={document:doc};ctx.window=ctx;ctx.window.parent=embedded?{}:ctx;
    vm.runInNewContext(head,ctx);assert.equal(!!attrs['data-glare-follow'],expected);
  }
});

test('/m View is the whole page in one lazy, unsandboxed frame; the desktop opens it in a new tab',()=>{
  const m=fs.readFileSync(path.join(root,'m.html'),'utf8'),frame=m.match(/<iframe id="m-glimpse-frame"[^>]*>/)?.[0];
  assert.ok(frame,'the /m View frame exists');
  assert.doesNotMatch(frame,/sandbox|src=|srcdoc/,'unsandboxed, and loaded only on the first tap');
  assert.match(m,/<button id="m-view-glimpse" type="button" aria-pressed="false"[^>]*>View<\/button>/);
  const js=fs.readFileSync(path.join(root,'m.js'),'utf8');
  assert.match(js,/if \(!frame\.getAttribute\('src'\)\) frame\.src='\/glimpse\.html';/);
  assert.match(js,/state\.view === 'programs' \|\| state\.view === 'glimpse'\) \{ await pollReceipts\(\); pollControls\(\); return; \}/);
  const index=fs.readFileSync(path.join(root,'index.html'),'utf8'),link=index.match(/<a id="glimpse-link"[^>]*>/)?.[0];
  assert.match(link,/href="\/glimpse\.html"/);assert.match(link,/target="_blank"/);
});
