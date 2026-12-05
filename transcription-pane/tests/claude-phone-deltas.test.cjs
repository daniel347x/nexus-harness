// The real phone loader and exact finder with inert IO. No browser, server or conversation presenter.
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const source=fs.readFileSync(path.join(__dirname,'../static/m.js'),'utf8');
function body(name,next){
  const start=source.indexOf('  async function '+name+'(');
  assert.ok(start>=0,name);
  return source.slice(start,source.indexOf(next,start));
}
const loader=body('phoneLoadManagers','  // The exact manager state');
const finder=body('findClaudeSession','  async function observeState');
const manager=n=>({backend:'claude',source:'host',role:'Manager',executionId:'cc-'+n,uuid:String(n),
  generation:1,title:'Manager '+n,scopes:[{label:'main',scopeRef:'scope-'+n}]});
const answer=(rows,extra={})=>({sessions:rows,hasMore:false,version:'fixture.1',delta:false,status:'complete',
  host:{state:'ok',rowsAsOf:100},...extra});
function fixture(transport){
  const queries=[],notices=[];let now=100000,paints=0;
  const state={managers:[],nextList:0,claudeListVersion:null,ocManagersNext:0,listBusy:false};
  const context={state,URLSearchParams,Map,Set,Date:class extends Date{static now(){return now;}},
    request:async url=>{queries.push(new URLSearchParams(url.split('?')[1]));return transport(url,queries.at(-1));},
    registered:r=>r?.source==='host' && r.role==='Manager',
    backendOf:r=>r.backend || 'claude',mid:r=>r.executionId || r.id,managerOrder:(a,b)=>a.title.localeCompare(b.title),
    renderList:()=>paints++,notice:(text,error)=>notices.push({text,error}),rememberClaudeNames(){},
    ocApi:null,bindManager(){},bindOpenCode(){},adoptOcLaunched(){},adoptLaunched(){},
    clockTime:value=>new Date(value*1000).toTimeString().slice(0,8),
    conversationReader:()=>({resolveBinding:async(identity,scope)=>{
      context.bindingCalls.push({identity,scope});return context.bindingReply;
    }}),bindingCalls:[],bindingReply:{outcome:'missing'}};
  vm.runInNewContext(loader+'\n'+finder+'\nglobalThis.api={load:phoneLoadManagers,find:findClaudeSession};',context);
  return {...context,state,queries,notices,context,setNow:value=>now=value,paints:()=>paints};
}
test('phone Manager deltas replace by executionId, remove departed rows and never restart a complete list in steady state',async()=>{
  let reply=answer([manager(1),manager(2)]);
  const f=fixture(()=>reply);
  await f.api.load();
  assert.equal(f.queries[0].has('since'),false);
  reply=answer([{...manager(2),title:'Renamed'}],{delta:true,removed:['cc-1'],version:'fixture.2'});
  f.setNow(103000);await f.api.load();
  assert.equal(f.queries[1].get('since'),'fixture.1');
  assert.deepEqual([...f.state.managers].map(r=>r.executionId),['cc-2']);
  assert.equal(f.state.managers[0].title,'Renamed');
  assert.equal(f.state.nextList,106000);
  reply=answer([],{delta:true,removed:[],version:'fixture.3'});
  await f.api.load();
  assert.equal(f.queries[2].get('since'),'fixture.2');
  assert.equal(f.state.managers.length,1);
});
test('phone foreign-token full answers use only cursor after the first page and commit the final version',async()=>{
  const f=fixture((url,q)=>q.has('cursor')?answer([manager(3)],{version:'new-app.2'}):
    q.has('since')?answer([manager(2)],{version:undefined,hasMore:true,nextCursor:'page-2'}):answer([manager(1)]));
  await f.api.load();await f.api.load();
  assert.equal(f.queries[1].get('since'),'fixture.1');
  assert.equal(f.queries[2].get('cursor'),'page-2');
  assert.equal(f.queries[2].has('since'),false);
  assert.deepEqual([...f.state.managers].map(r=>r.executionId),['cc-2','cc-3']);
  assert.equal(f.state.claudeListVersion,'new-app.2');
});
test('phone expired cursors do not retry, clear their token and restart at the next poll',async()=>{
  let fail=false;
  const f=fixture((url,q)=>{
    if(fail && q.has('cursor'))throw Object.assign(new Error('expired cursor'),{status:409});
    return fail?answer([manager(2)],{hasMore:true,nextCursor:'page-2'}):answer([manager(1)]);
  });
  await f.api.load();fail=true;await f.api.load();
  assert.equal(f.queries.length,3,'one failed continuation, no immediate restart');
  assert.equal(f.state.claudeListVersion,null);
  assert.deepEqual([...f.state.managers].map(row=>row.executionId),['cc-1'],'an incomplete full answer never replaces the last complete list');
  assert.equal(f.state.nextList,103000);
  fail=false;f.setNow(f.state.nextList);await f.api.load();
  assert.equal(f.queries[3].has('since'),false);
  assert.equal(f.queries[3].has('cursor'),false);
});
test('phone host states use rule 13 and App failures never invent a host outage',async()=>{
  let reply=answer([manager(1)]);
  const f=fixture(()=>{if(reply instanceof Error)throw reply;return reply;});
  await f.api.load();
  const at=f.clockTime(100),since=f.clockTime(101);
  for(const [state,text] of [
    ['not-answering','Claude host not answering since '+since+' (a restart takes about 10 s) · showing the list as of '+at],
    ['filling','re-reading the Claude list · showing the list as of '+at],
    ['stalled',"list as of "+at+" · the App's reader is behind"]]){
    reply=answer([],{delta:true,removed:[],host:{state,rowsAsOf:100,since:101}});
    await f.api.load();
    assert.equal(f.notices.at(-1).text,text);
    assert.equal(f.state.managers.length,1);
  }
  reply=new Error('the App did not answer in 12 s');
  await f.api.load();
  assert.match(f.state.claudeListError,/the App did not answer in 12 s/);
  assert.doesNotMatch(f.state.claudeListError,/host not answering/);
});
test('phone one-row finder uses executionId or uuid and native UUIDs use exact binding without a whole-list walk',async()=>{
  let reply=answer([manager(2)]);
  const f=fixture(()=>reply);
  assert.equal((await f.api.find({executionId:'cc-2',uuid:'2'})).executionId,'cc-2');
  assert.equal(f.queries[0].get('executionId'),'cc-2');
  reply=answer([]);
  f.context.bindingReply={outcome:'ok',binding:{sessionRef:'native-row',scopeRef:'native-main'},
    descriptor:{roleFacts:{role:'unknown',provenance:'native'}}};
  const row=await f.api.find({uuid:'native-uuid',source:'linux-history'});
  assert.equal(f.queries[1].get('uuid'),'native-uuid');
  assert.equal(row.sessionRef,'native-row');
  assert.equal(f.bindingCalls[0].identity.projection,'native');
  assert.equal(f.bindingCalls[0].identity.sessionKey,'claude:cc-native-uuid');
  assert.equal(f.queries.length,2);
});
test('an explicitly opened native transcript keeps its source even when the same UUID has a host twin',async()=>{
  const f=fixture(()=>answer([manager(2)]));
  f.context.bindingReply={outcome:'ok',binding:{sessionRef:'native-twin',scopeRef:'native-main'},
    descriptor:{roleFacts:{role:'unknown',provenance:'native'}}};
  const row=await f.api.find({uuid:'2',source:'linux-history'});
  assert.equal(row.sessionRef,'native-twin');
  assert.equal(row.source,'linux-history');
  assert.equal(f.queries.length,1);
  assert.equal(f.bindingCalls.length,1);
});
test('phone list transport shares one page-local tab header across full, delta and one-row reads, not POSTs',async()=>{
  const requests=[];
  const context={AbortController,URLSearchParams,state:{page:'fixture-page'},reader:null,setTimeout:()=>1,clearTimeout(){},
    envelope(){},conversationReader:()=>({classifyTransport:()=>({outcome:'ok'})}),
    fetch:async(url,options)=>{requests.push({url,options});return {ok:true,status:200,text:async()=>JSON.stringify(answer([]))};}};
  vm.runInNewContext(body('request','  // Where a conversation')+'\nglobalThis.api=request;',context);
  for(const url of ['/api/claude/sessions?role=Manager','/api/claude/sessions?role=Manager&since=fixture.1','/api/claude/sessions?uuid=one'])
    await context.api(url);
  assert.deepEqual(requests.map(r=>r.options.headers?.['X-Pane-Tab']),['fixture-page','fixture-page','fixture-page']);
  await context.api('/api/claude/send',{text:'Unchanged Send'});
  assert.equal(requests.at(-1).options.headers['X-Pane-Tab'],undefined);
  assert.equal(requests.at(-1).options.headers['Content-Type'],'application/json');
});
