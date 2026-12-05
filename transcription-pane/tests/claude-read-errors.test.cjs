// The three shipped browser transports, with inert IO and their existing timers.
const {test}=require('node:test'),assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const read=name=>fs.readFileSync(path.join(__dirname,'../static',name),'utf8');
const sources=[
  ['Programs',read('sessions.js'),'async function pageTransport','    async function json'],
  ['Desktop',read('app.js'),'async function claudeRequest','// @beacon['],
  ['Phone',read('m.js'),'async function request(url','  // Where a conversation'],
];
for(const [name,source,start,end] of sources)test(name+' abort names the App, not the Claude host',async()=>{
  const at=source.indexOf(start),body=source.slice(at,source.indexOf(end,at+start.length));
  let fire,signal;
  const context={AbortController,reader:false,PANE_TAB_ID:'fixture-page',state:{page:'fixture-page'},snapshot:()=>({limits:{pageBytes:Infinity}}),
    setTimeout(fn,ms){assert.equal(ms,12000);fire=fn;return 1;},clearTimeout(){},
    fetch:async(url,options)=>new Promise((resolve,reject)=>{
      signal=options.signal;signal.addEventListener('abort',()=>reject(Object.assign(new Error('aborted'),{name:'AbortError'})),{once:true});
    })};
  vm.runInNewContext(body+'\nglobalThis.transport='+(name==='Programs'?'pageTransport':name==='Desktop'?'claudeRequest':'request')+';',context);
  const pending=context.transport('/api/claude/sessions');fire();
  await assert.rejects(pending,error=>error.name==='AbortError' && error.message==='the App did not answer in 12 s');
  assert.equal(signal.aborted,true);
});
test('phone Manager errors distinguish App slowness from a host gap and retain the last rows',async()=>{
  const source=read('m.js'),at=source.indexOf('async function phoneLoadManagers()');
  let now=100000,error=null;const notices=[];
  const context={state:{managers:[]},ocApi:null,URLSearchParams,Date:class extends Date{static now(){return now;}},
    request:async()=>{if(error)throw new Error(error);return {sessions:[{executionId:'cc-fixture',role:'Manager'}],hasMore:false};},
    registered:row=>row.role==='Manager',renderList(){},notice:value=>notices.push(value),rememberClaudeNames(){},
    backendOf:row=>row.backend,mid:row=>row.executionId,managerOrder:()=>0,
    clockTime:value=>typeof value==='number'?new Date(value*1000).toTimeString().slice(0,8):''};
  vm.runInNewContext(source.slice(at,source.indexOf('  // The exact manager state',at))+'\nglobalThis.load=phoneLoadManagers;',context);
  await context.load();assert.equal(context.state.managers.length,1);
  now=110000;error='Claude host not answering; retained history is independent';await context.load();
  assert.equal(context.state.managers.length,1);
  assert.match(context.state.claudeListError,/Claude host not answering since \d\d:\d\d:\d\d \(a restart takes about 10 s\) · showing the list as of \d\d:\d\d:\d\d/);
  now=120000;error='the App did not answer in 12 s';await context.load();
  assert.match(notices.at(-1),/the App did not answer in 12 s/);
  assert.doesNotMatch(notices.at(-1),/host (?:down|not answering|unavailable)/);
});
