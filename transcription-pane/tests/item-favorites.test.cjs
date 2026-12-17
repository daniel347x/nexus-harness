// U18: item stars use the one marks client. Fails before the facade delegates:
// a star still posts to /api/item-stars and the module still starts its own interval.
// Chain 1: a held first item-favorites read must paint the star, the note and the mounted list,
// and a lost note reply must keep received.
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const marksSource=fs.readFileSync(path.join(__dirname,'../static/marks.js'),'utf8');
const starsSource=fs.readFileSync(path.join(__dirname,'../static/item-stars.js'),'utf8');
const KEY='item:opencode:ses_abcdefgh@msg_user1';
const REF='opencode:ses_abcdefgh@0';
const ENTRY={kind:'message', excerpt:'hi', pinned_at:1, time:1, session:'opencode:ses_abcdefgh', note:'my saved note'};

function node(tag, doc) {
  const attrs={}, classes=new Set(), children=[];
  const listWrite=(parent, operation, xs=[])=>{
    if(parent?.className.split(/\s+/).includes('opc-stars-items'))
      parent.ownerDocument._listWrites.push([operation,...xs.map(x=>x.dataset?.key)]);
  };
  const detach=x=>{
    if(x.parentElement){
      listWrite(x.parentElement,'remove',[x]);
      const siblings=x.parentElement.children;
      siblings.splice(siblings.indexOf(x),1);
    }
    x.parentElement=null;
    x.isConnected=false;
  };
  const self={tagName:tag, style:{}, dataset:{}, hidden:false, textContent:'', title:'', type:'', className:'', id:'',
    isConnected:true, children, ownerDocument:doc, parentElement:null, attrs, clicks:[],
    get parentNode(){return self.parentElement;},
    get firstChild(){return children[0]??null;},
    get lastChild(){return children.at(-1)??null;},
    get nextSibling(){const siblings=self.parentNode?.children;return siblings?.[siblings.indexOf(self)+1]??null;},
    setAttribute(k,v){attrs[k]=String(v);}, getAttribute(k){return attrs[k];}, removeAttribute(k){delete attrs[k];},
    insertBefore(x,ref){
      if(ref!=null && !children.includes(ref)) throw new Error('Reference is not a child');
      if(x===ref) return x;
      const inserted=x.tagName==='#fragment'?[...x.children]:[x];
      listWrite(self,'insertBefore',inserted);
      for(const child of inserted){
        detach(child);
        children.splice(ref==null?children.length:children.indexOf(ref),0,child);
        child.parentElement=self;
        child.isConnected=self.tagName!=='#fragment' && self.isConnected;
      }
      return x;
    },
    append(...xs){for(const x of xs) if(x) self.insertBefore(x,null);},
    prepend(...xs){const ref=self.firstChild;for(const x of xs) if(x) self.insertBefore(x,ref);},
    replaceChildren(...xs){
      listWrite(self,'replaceChildren');
      while(children.length) detach(children.at(-1));
      self.append(...xs);
    },
    replaceWith(x){const parent=self.parentNode;if(parent && x!==self){parent.insertBefore(x,self);detach(self);}},
    remove(){detach(self);},
    addEventListener(type, fn){if(type==='click') self.clicks.push(fn);}, removeEventListener(){},
    querySelector(sel){return self.querySelectorAll(sel)[0]||null;},
    querySelectorAll(sel){
      const cls=String(sel).replace(/^\./,'').split('.')[0];
      const out=[];
      const walk=n=>{if(n!==self && String(n.className||'').split(/\s+/).includes(cls))out.push(n);for(const c of n.children||[])walk(c);};
      walk(self);return out;
    },
    closest(){return null;}, contains(){return false;}, matches(){return false;},
    getClientRects(){return [1];},
    getBoundingClientRect(){return {top:0,bottom:0,left:0,right:0,width:0,height:0};},
    focus(){}, showPopover(){}, hidePopover(){}, cloneNode(){return node(tag, doc);},
    classList:{add:c=>classes.add(c), remove:c=>classes.delete(c), contains:c=>classes.has(c),
      toggle(c,on){if(on===undefined? !classes.has(c):on)classes.add(c);else classes.delete(c);}}};
  Object.defineProperty(self,'clientHeight',{value:400});
  Object.defineProperty(self,'clientWidth',{value:400});
  Object.defineProperty(self,'scrollHeight',{value:400, writable:true});
  self.scrollTop=0; self.scrollLeft=0;
  return self;
}

function load(options={}) {
  const requests=[];
  let intervals=0;
  const held=[];
  let released=false;
  let mode=options.reads||'empty';
  const doc=node('document', null);
  doc.ownerDocument=doc;
  doc._listWrites=[];
  doc.visibilityState='visible';
  doc.body=node('body', doc);
  doc.documentElement=node('html', doc);
  doc.createElement=tag=>tag==='#fragment'?Object.assign(node('#fragment', doc),{tagName:'#fragment'}):node(tag, doc);
  doc.createTextNode=t=>({textContent:t, ownerDocument:doc});
  doc.createDocumentFragment=()=>doc.createElement('#fragment');
  doc.addEventListener=()=>{};
  doc.removeEventListener=()=>{};
  doc.querySelector=()=>null;
  doc.querySelectorAll=()=>[];
  doc.getSelection=()=>null;
  doc.defaultView=null;
  const context={
    console, setTimeout, clearTimeout, Promise, URL, URLSearchParams, JSON, Map, Set, WeakMap, WeakSet, Object, Array,
    Number, String, Boolean, Math, Date, Error, TypeError, RegExp, Symbol, queueMicrotask,
    requestAnimationFrame:fn=>setTimeout(fn, 0), cancelAnimationFrame:clearTimeout,
    performance:{now:()=>0}, navigator:{}, crypto:globalThis.crypto,
    localStorage:{getItem:()=>null, setItem(){}, removeItem(){}},
    document:doc,
    setInterval(fn, ms){intervals++;return intervals;},
    clearInterval(){},
    addEventListener(){}, removeEventListener(){},
    fetch:async (url, init={})=>{
      const u=new URL(url, 'http://pane.test');
      const method=init.method||'GET';
      const body=init.body?JSON.parse(init.body):null;
      requests.push({method, url:u.pathname+u.search, body});
      if(method==='POST' && options.dropNote && body && (Object.hasOwn(body,'text') || body.set)){
        options.committed=body;
        throw new TypeError('Failed to fetch');
      }
      if(method==='POST' && options.httpFailNote && body && (Object.hasOwn(body,'text') || body.set)){
        return {ok:false, status:502, text:async()=>JSON.stringify({error:'rejected'})};
      }
      if(method==='GET' && u.pathname.startsWith('/api/marks/item-favorites')){
        if(options.read) return options.read(u);
        if(options.holdFirst && !released) return new Promise(resolve=>held.push(resolve));
        return readReply(mode, u);
      }
      if(method==='GET') return {ok:true, status:200, text:async()=>JSON.stringify(emptyDoc())};
      const text=body?.text || body?.set?.[KEY]?.text || '';
      const listed={...emptyDoc(), revision:'2-3', entries:{[KEY]:{kind:'message', excerpt:'hi', starred:true, pinned_at:1, note:text}}};
      return {ok:true, status:200, text:async()=>JSON.stringify({...listed, outcome:'unchanged', current:text, snapshotRevision:'2-3'})};
    },
  };
  context.globalThis=context;
  require('./_app_metadata_fixture.cjs').inject(context);
  context.window=context;
  context.parent=context;
  doc.defaultView=context;
  vm.createContext(context);
  vm.runInContext(marksSource, context, {filename:'marks.js'});
  vm.runInContext(starsSource, context, {filename:'item-stars.js'});
  function readReply(which, u){
    if(which==='fail') return {ok:false, status:502, text:async()=>JSON.stringify({error:'unavailable'})};
    const rev=u.searchParams.get('rev');
    if(which==='starred' && rev==='5-6' && !options.repeatFull){
      return {ok:true, status:200, text:async()=>JSON.stringify({schemaVersion:1, kind:'item-favorites', revision:'5-6', unchanged:true})};
    }
    const data=which==='starred'?starredDoc():emptyDoc();
    return {ok:true, status:200, text:async()=>JSON.stringify(data)};
  }
  return {context, requests, intervals:()=>intervals, doc,
    release(which='starred'){released=true; mode=which; const answer=readReply(which, new URL('http://pane.test/api/marks/item-favorites'));
      for(const resolve of held.splice(0)) resolve(answer);},
    repeatFull(){options.repeatFull=true;}};
}
function emptyDoc(){return {schemaVersion:1, kind:'item-favorites', revision:'1-2', entries:{}, retainedNotes:{}, retainedNoted:{}};}
function starredDoc(){
  return {schemaVersion:1, kind:'item-favorites', revision:'5-6', entries:{[KEY]:{...ENTRY, starred:true}}, retainedNotes:{}, retainedNoted:{}};
}
function favoriteKey(n){return 'item:opencode:ses_abcdefgh@msg_'+String(n).padStart(5,'0');}
function favoritePage(revision, first, count, nextAfter=null, noted=false){
  const entries=Object.fromEntries(Array.from({length:count},(_,n)=>[favoriteKey(first+n),
    {kind:'message',excerpt:'Saved item '+(first+n),pinned_at:first+n,starred:!noted,...(noted?{note:'A retained note'}:{})}]));
  return {schemaVersion:1,kind:'item-favorites',revision,nextAfter,entries,
    retainedNotes:noted?Object.fromEntries(Object.keys(entries).map(key=>[key,'A retained note'])):{},
    retainedNoted:noted?Object.fromEntries(Object.entries(entries).map(([key,{starred,...entry}])=>[key,entry])):{}};
}
function wire(data,status=200){return {ok:status===200,status,text:async()=>JSON.stringify(data)};}
const settle=()=>new Promise(resolve=>setTimeout(resolve, 40));
function find(root, cls){
  const walk=n=>{if(String(n.className||'').split(/\s+/).includes(cls))return n;for(const c of n.children||[]){const h=walk(c);if(h)return h;}return null;};
  return walk(root);
}

test('U18 star and note use the one marks transport, with no second cadence', async () => {
  const {context, requests, intervals}=load();
  await new Promise(resolve => setImmediate(resolve));
  const before=requests.length;
  const star=context.opcItemStars.set({key:KEY, ref:REF}, true);
  const note=context.opcItemStars.saveNote(KEY, 'a note after the star');
  await star;
  await note;
  const posts=requests.slice(before).filter(row => row.method==='POST');
  assert.ok(posts.length>=2, 'star then note each post');
  assert.ok(posts.every(row => row.url.startsWith('/api/marks/item-favorites')), JSON.stringify(posts));
  assert.equal(posts.filter(row => row.url.startsWith('/api/item-stars')).length, 0);
  assert.equal(intervals(), 1, 'one cadence, the marks client\'s');
  assert.equal(posts[0].body.key, KEY);
  assert.equal(posts[0].body.starred, true);
  assert.equal(posts[1].body.key, KEY);
  assert.ok('text' in posts[1].body || 'note' in posts[1].body);
});

test('W2.4 item favourites assemble every page and retained note before one adoption',async()=>{
  const loaded=load({read:url=>{
    const after=url.searchParams.get('after'),rev=url.searchParams.get('rev');
    if(!after && rev==='favorites.1')return wire({schemaVersion:1,kind:'item-favorites',revision:rev,unchanged:true});
    if(!after)return wire(favoritePage('favorites.1',0,200,favoriteKey(199)));
    assert.equal(rev,'favorites.1');
    return wire(after===favoriteKey(199)?favoritePage('favorites.1',200,200,favoriteKey(399)):
      favoritePage('favorites.1',400,48,favoriteKey(447)));
  }});
  // The last page carries retained notes, not a second index or a different read lane.
  let last=0;
  const original=loaded.context.fetch;
  loaded.context.fetch=async(url,init)=>{
    const u=new URL(url,'http://pane.test');
    if(u.searchParams.get('after')===favoriteKey(447)){last++;return wire(favoritePage('favorites.1',448,3,null,true));}
    return original(url,init);
  };
  const kind=loaded.context.opcMarks.kind('item-favorites'),heard=[];
  kind.subscribe(()=>heard.push(kind.keys().length));
  await settle();
  assert.equal(kind.keys().length,451);
  assert.equal(kind.meta().retainedNotes[favoriteKey(450)],'A retained note');
  assert.equal(loaded.context.opcItemStars.noteOf(favoriteKey(450)),'A retained note');
  assert.deepEqual(heard,[451]);
  assert.equal(last,1);
  const count=loaded.requests.length;
  await loaded.context.opcItemStars.refresh();
  assert.equal(loaded.requests.length,count+1);
  assert.equal(new URL(loaded.requests.at(-1).url,'http://pane.test').searchParams.get('rev'),'favorites.1');
  assert.equal(heard.length,1,'unchanged keeps the complete document without another notification');
  assert.equal(loaded.intervals(),1);
});

test('W2.4 item favourites restart the assembly when a page names a new revision',async()=>{
  let reads=0;
  const loaded=load({read:()=>wire(++reads===1?favoritePage('favorites.1',0,1,favoriteKey(0)):
    reads===2?favoritePage('favorites.2',10,1,favoriteKey(10)):favoritePage('favorites.2',11,1))});
  await settle();
  const kind=loaded.context.opcMarks.kind('item-favorites');
  assert.deepEqual([...kind.keys()],[favoriteKey(10),favoriteKey(11)]);
  assert.equal(loaded.requests.length,3);
});

test('W2.4 item favourites keep the last complete list when page two fails',async()=>{
  let changed=false;
  const loaded=load({read:url=>!changed?wire(starredDoc()):
    url.searchParams.has('after')?wire({error:'The next page is unavailable'},502):wire(favoritePage('favorites.2',0,1,favoriteKey(0)))});
  await settle();
  const kind=loaded.context.opcMarks.kind('item-favorites');
  assert.equal(kind.has(KEY),true);
  changed=true;await loaded.context.opcItemStars.refresh();
  assert.equal(kind.has(KEY),true);
  assert.equal(kind.has(favoriteKey(0)),false);
  assert.equal(kind.status(),'error');
  assert.equal(kind.gone(),false);
});

test('W2.4 item favourites fence out a superseded page walk',async()=>{
  let release,reads=0;
  const loaded=load({read:url=>{
    reads++;
    if(reads===1)return wire(favoritePage('favorites.1',0,1,favoriteKey(0)));
    if(url.searchParams.has('after'))return new Promise(resolve=>{release=()=>resolve(wire(favoritePage('favorites.1',1,1)));});
    return wire(starredDoc());
  }});
  await settle();
  assert.equal(typeof release,'function');
  await loaded.context.opcItemStars.refresh();
  const kind=loaded.context.opcMarks.kind('item-favorites');
  assert.equal(kind.has(KEY),true);
  release();await settle();
  assert.deepEqual([...kind.keys()],[KEY]);
  assert.equal(kind.has(favoriteKey(0)),false);
});

test('W2.4 item favourites keep a write reply newer than an unfinished page walk',async()=>{
  let release;
  const loaded=load({read:url=>url.searchParams.has('after')?
    new Promise(resolve=>{release=()=>resolve(wire(favoritePage('favorites.1',1,1)));}):
    wire(favoritePage('favorites.1',0,1,favoriteKey(0)))});
  await settle();
  assert.equal(typeof release,'function');
  await loaded.context.opcItemStars.set({key:KEY,ref:REF},true);
  release();await settle();
  const kind=loaded.context.opcMarks.kind('item-favorites');
  assert.equal(kind.has(KEY),true);
  assert.equal(kind.has(favoriteKey(0)),false);
  assert.equal(kind.has(favoriteKey(1)),false);
});

test('WO-1 held first read paints the star, the note and the mounted list once, and an unchanged read does not rebuild it', async () => {
  const loaded=load({holdFirst:true});
  const {context, requests, doc}=loaded;
  const stars=context.opcItemStars;
  const heard=[];
  stars.subscribe(keys=>heard.push([...keys]));
  const button=stars.button(()=>({key:KEY, ref:REF}));
  const line=stars.noteLine(()=>({key:KEY, ref:REF}));
  const host=doc.createElement('div');
  assert.equal(stars.openList({host, scope:'all'}), true);
  await settle();
  const before=doc._listWrites.length;
  assert.equal(button.textContent, '☆');
  loaded.release('starred');
  await settle();
  assert.equal(button.textContent, '★', 'drawn ☆ becomes ★ once the first read answers');
  assert.equal(button.getAttribute('aria-pressed'), 'true');
  assert.equal(line.hidden, false, 'the note line is shown');
  assert.equal(stars.isStarred(KEY), true);
  assert.equal(stars.noteOf(KEY), 'my saved note');
  assert.equal(heard.length, 1, 'one subscriber call for the first read');
  assert.deepEqual(heard[0], [KEY]);
  const items=find(host, 'opc-stars-items');
  assert.ok(items && [...items.children].some(row=>row.dataset.key===KEY), 'mounted list shows the row');
  assert.deepEqual(doc._listWrites.slice(before), [['insertBefore', KEY]], 'the answering read inserts exactly one keyed row');
  const empty=find(host, 'opc-stars-empty');
  assert.equal(empty.hidden, true, 'empty hint is not shown after a non-empty first read');
  const painted=doc._listWrites.length;
  const heardAt=heard.length;
  await stars.refresh();
  await settle();
  assert.equal(heard.length, heardAt, 'an unchanged poll does not notify again');
  assert.equal(doc._listWrites.length, painted, 'an unchanged poll does not write to the open row list');
  loaded.repeatFull();
  await stars.refresh();
  await settle();
  assert.equal(heard.length, heardAt, 'a same-content read does not notify subscribers');
  assert.equal(doc._listWrites.length, painted, 'a same-content read does not write to the open row list');
  const posted=requests.length;
  assert.equal(button.textContent, '★', 'the press is sent because the button shows ★');
  for(const fn of button.clicks) fn({preventDefault(){}, stopPropagation(){}});
  await settle();
  const press=requests.slice(posted).filter(row=>row.method==='POST');
  assert.equal(press[0] && press[0].body.starred, false);
  assert.equal(await stars.ready, true);
});

test('WO-1 a cold 502 shows Starred list unavailable without the empty hint, and a warm failure keeps the last good rows', async () => {
  const cold=load({holdFirst:true});
  const host=cold.doc.createElement('div');
  assert.equal(cold.context.opcItemStars.openList({host, scope:'all'}), true);
  await settle();
  cold.release('fail');
  await settle();
  const unavailable=find(host, 'opc-stars-unavailable');
  const empty=find(host, 'opc-stars-empty');
  assert.ok(unavailable && !unavailable.hidden && unavailable.getAttribute('role')==='status' &&
    unavailable.textContent==='Starred list unavailable', 'cold 502 shows Starred list unavailable');
  assert.equal(empty.hidden, true, 'the empty hint is not shown beside Starred list unavailable');
  assert.equal(await cold.context.opcItemStars.ready, true, 'ready stays true on a cold failure');

  const warm=load({holdFirst:true});
  const host2=warm.doc.createElement('div');
  assert.equal(warm.context.opcItemStars.openList({host:host2, scope:'all'}), true);
  await settle();
  warm.release('starred');
  await settle();
  const items2=find(host2, 'opc-stars-items');
  assert.ok([...items2.children].some(row=>row.dataset.key===KEY), 'rows are shown before the warm failure');
  warm.modeFail=true;
  // The next read is a warm 502. load()'s mode is already 'starred'; flip it by releasing is spent, so answer the next GET as 502 via the fetch closure.
  // Re-bind is not available. Use a second option path: the starred mode's later GET with uncached or a fresh fail flag on the loader.
  const next=warm.requests.length;
  const original=warm.context.fetch;
  warm.context.fetch=async (url, init)=>{
    const u=new URL(url, 'http://pane.test');
    if((init?.method||'GET')==='GET' && u.pathname.startsWith('/api/marks/item-favorites')){
      warm.requests.push({method:'GET', url:u.pathname+u.search});
      return {ok:false, status:502, text:async()=>JSON.stringify({error:'unavailable'})};
    }
    return original(url, init);
  };
  await warm.context.opcItemStars.refresh();
  await settle();
  assert.ok([...items2.children].some(row=>row.dataset.key===KEY), 'a warm failure keeps the last good rows');
  assert.equal([...items2.children].some(row=>row.textContent==='Starred list unavailable'), false, 'a warm failure does not replace the rows with the unavailable line');
  assert.ok(warm.requests.length>next);
});

test('WO-2 a lost note reply rejects with received false, and an HTTP reply with received true', async () => {
  const dropped=load({dropNote:true});
  await settle();
  await assert.rejects(dropped.context.opcItemStars.saveNote(KEY, {text:'phone retry words', base:'', operationId:'op-lost', retry:false}),
    error=>{assert.equal(error.received, false, 'a reply that never arrived has received false');return true;});
  assert.ok(dropped.requests.some(row=>row.method==='POST' && row.body && row.body.operationId==='op-lost'), 'the dropped reply was committed by the fake store');

  const http=load({httpFailNote:true});
  await settle();
  await assert.rejects(http.context.opcItemStars.saveNote(KEY, {text:'rejected words', base:'', operationId:'op-http', retry:false}),
    error=>{assert.equal(error.received, true, 'an HTTP reply has received true');return true;});
});
