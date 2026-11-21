// U17 Chain 1 W1: cold first-read failure in View. Drives the actual marks.js, view-history.js and (for Recent roots)
// glimpse.js markRoots. No browser, server or Library. Red at e062d749: a save or a card ★ whole-writes over a saved
// copy the page has not read, and a failed first view-roots read is shown as an empty ready list.
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const staticDir=path.join(__dirname,'../static');
const VIEW='view:node:ap:ROOT01',ROOT='node:ap:ROOT01',NOTE='The saved view has its own note';
const tick=()=>new Promise(resolve=>setImmediate(resolve));
async function settle(n=8){for(let i=0;i<n;i++)await tick();}
const reply=(status,data)=>({ok:status<400,status,text:async()=>JSON.stringify(data)});
const failRead={schemaVersion:1,status:'read-failure',error:'store cannot be read'};
const trail=[{id:1,handle:'[ap:ROOT01]',how:'node',name:'Root',root:true}];
const stored={entries:[...trail,{id:2,handle:'[ap:DEEP01]',how:'node',name:'Earlier saved position'}],cursor:1,note:NOTE,saved:10,noted:11,device:'desktop'};

function element(){
  return {hidden:true,dataset:{},style:{setProperty(){}},value:'',textContent:'',className:'',children:[],
    addEventListener(){},setAttribute(){},getAttribute(){return null;},before(){},append(...kids){this.children.push(...kids);},
    replaceChildren(...kids){this.children=kids;},querySelector(){return null;},querySelectorAll(){return [];},
    closest(){return null;},focus(){},setSelectionRange(){},getBoundingClientRect(){return {height:0,bottom:0};}};
}
function documentStub(){
  const nodes=new Map();
  const doc={visibilityState:'visible',hidden:false,documentElement:{dataset:{}},body:{append(){}},
    defaultView:{addEventListener(){},localStorage:{getItem(){return null;},setItem(){}}},
    createElement:element,addEventListener(){},
    getElementById(id){const key=id.startsWith('g-')?id:'g-'+id;if(!nodes.has(key))nodes.set(key,element());return nodes.get(key);}};
  return {doc,nodes};
}
function context(fetch,doc){
  const box=vm.createContext({document:doc,console,URLSearchParams,TextEncoder,fetch,Promise,JSON,Object,Map,Set,Date,Number,String,Math,Array,encodeURIComponent,
    setTimeout(){return 2;},clearTimeout(){},setInterval(){return 1;}});
  box.globalThis=box;
  box.window=box;
  box.parent=box;
  return box;
}
function read(box,file){vm.runInContext(fs.readFileSync(path.join(staticDir,file),'utf8'),box,{filename:file});}
function loadSaved({failUncached=false}={}){
  const posts=[];
  let cold=true;
  const {doc}=documentStub();
  const fetch=async(url,init={})=>{
    const u=new URL(url,'http://pane.test'),method=init.method||'GET';
    if(method==='POST'){
      const body=JSON.parse(init.body);posts.push(body);
      const set=body.set||{};
      return reply(200,{schemaVersion:1,kind:'view-saved',revision:'r2',entries:Object.fromEntries(Object.entries(set).map(([k,v])=>[k,{...v,saved:20}]))});
    }
    if(u.pathname!=='/api/marks/view-saved')return reply(404,{schemaVersion:1,status:'missing',error:'no such route'});
    if(u.searchParams.get('uncached')==='1'){
      if(failUncached)return reply(502,failRead);
      cold=false;
      return reply(200,{schemaVersion:1,kind:'view-saved',revision:'r9',entries:{[VIEW]:stored}});
    }
    if(cold)return reply(502,failRead);
    return reply(200,{schemaVersion:1,kind:'view-saved',revision:'r9',entries:{[VIEW]:stored}});
  };
  const box=context(fetch,doc);
  read(box,'marks.js');
  read(box,'view-history.js');
  const saved=box.opcMarks.kind('view-saved');
  const history=box.opcViewHistory.create({doc,storageKey:'fixture',render:async()=>{},saved,device:'phone'});
  history.state.entries=trail.map(e=>({...e}));
  history.state.cursor=0;
  return {doc,posts,saved,history};
}

test('W1a cold save keeps an existing saved note',async()=>{
  const {doc,posts,saved,history}=loadSaved();
  await settle();
  assert.equal(saved.available,false);
  assert.equal(saved.status(),'unavailable');
  const item=doc.getElementById('g-menu-save');
  assert.equal(item.hidden,false,'⋯ Save this view stays present');
  assert.equal(doc.getElementById('g-menu-save-label').textContent,'Save this view');
  const ok=await history.saved.save();
  assert.equal(ok,true);
  assert.equal(posts.length,1);
  assert.equal(posts[0].set[VIEW].whole,true);
  assert.equal(posts[0].set[VIEW].note,NOTE,'a whole write must not drop the saved note');
});

test('W1b cold card star does not replace an existing saved copy',async()=>{
  const {posts,saved,history}=loadSaved();
  await settle();
  assert.equal(saved.available,false);
  const ok=await history.saved.star(ROOT);
  assert.equal(ok,true);
  assert.equal(posts.length,0,'a card ★ on a root that is already saved does not replace it');
  assert.equal(saved.get(VIEW).note,NOTE);
});

test('W1 saved panel says unavailable, not none',async()=>{
  const {doc,saved,history}=loadSaved();
  await settle();
  assert.equal(saved.status(),'unavailable');
  history.saved.show('saved');
  doc.getElementById('g-roots-panel').hidden=false;
  history.paint();
  const line=doc.getElementById('g-roots-status').textContent;
  assert.doesNotMatch(line,/No saved views yet/);
  assert.match(line,/unavailable/);
  for(const id of ['saved-open','menu-saved','empty-saved'])assert.equal(doc.getElementById('g-'+id).hidden,false,id+' stays present');
});

test('W1 a failed recovery read still saves, with no refusal',async()=>{
  const {posts,history}=loadSaved({failUncached:true});
  await settle();
  const ok=await history.saved.save();
  assert.equal(ok,true);
  assert.equal(posts.length,1);
  assert.equal(posts[0].set[VIEW].whole,true);
  assert.equal(posts[0].set[VIEW].note,'');
});

test('W1c a failed first view-roots read is unavailable, then a later poll shows the list',async()=>{
  let release;const gate=new Promise(done=>{release=done;});
  let gets=0;
  const card={root:{handle:'[ap:ROOT01]',how:'node',name:'Root'},count:1,cursor:0,note:'kept'};
  const list=()=>reply(200,{schemaVersion:1,kind:'view-roots',revision:'r2',limit:30,limits:[10,30],notedMax:null,entries:{[VIEW]:card}});
  const fetch=async url=>{
    const u=new URL(url,'http://pane.test');
    if(u.pathname!=='/api/marks/view-roots')return reply(404,{schemaVersion:1,status:'missing',error:'no such route'});
    if(++gets===1){await gate;return reply(502,failRead);}
    return list();
  };
  const {doc}=documentStub();
  const box=context(fetch,doc);
  box.window={parent:box,matchMedia(){return {matches:false};},localStorage:{getItem(){return null;},setItem(){}},addEventListener(){}};
  box.document.documentElement={dataset:{}};
  read(box,'marks.js');
  read(box,'view-history.js');
  const source=fs.readFileSync(path.join(staticDir,'glimpse.js'),'utf8');
  assert.match(source,/const rootsStore = rootsKind \? markRoots\(rootsKind\) : legacyRoots;/);
  const held=source
    .replace('const rootsStore = rootsKind ? markRoots(rootsKind) : legacyRoots;','const rootsStore = rootsKind ? markRoots(rootsKind) : legacyRoots; globalThis.__u17Roots = rootsStore;')
    .replace('glimpseView.start();','');
  vm.runInContext(held,box,{filename:'glimpse.js'});
  const history=box.opcViewHistory.create({doc,storageKey:'fixture',render:async()=>{},roots:box.__u17Roots,device:'phone'});
  release();
  await settle();
  assert.equal(history.outer.status,'error','a never-read failure is not a ready empty list');
  assert.equal(history.outer.list.length,0);
  assert.equal(doc.getElementById('g-roots-count').textContent,'⚠');
  assert.equal(doc.getElementById('g-empty-roots').hidden,false,'the empty View keeps the Recent-roots door');
  doc.getElementById('g-roots-panel').hidden=false;
  history.paint();
  assert.doesNotMatch(doc.getElementById('g-roots-status').textContent,/No roots yet/);
  await box.opcMarks.kind('view-roots').refresh();
  await settle();
  assert.equal(history.outer.status,'ready');
  assert.equal(history.outer.list.length,1);
  assert.equal(history.outer.list[0].key,ROOT);
});
