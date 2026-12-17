const test=require('node:test'),assert=require('node:assert/strict');
const {pane}=require('./pane-fixture.cjs');
const ref=c=>c.repeat(32),a='11111111-1111-4111-8111-111111111111',b='22222222-2222-4222-8222-222222222222';
const target=(uuid=a,c='T',generation=1)=>({schemaVersion:1,backend:'claude',targetRef:ref(c),storeRef:ref('S'),sessionRef:ref(c.toLowerCase()),scopeRef:ref('M'),
  leafRef:ref('L'),fileEpoch:ref('E'),uuid,leafUuid:null,scope:'main',source:'host',title:uuid===a?'Old Manager':'New Manager',cwd:'/private/workspace',lifecycle:'live',
  executionId:'cc-'+uuid,generation,role:'Manager',capabilities:{nativeInput:true,controls:true}});
const response=(data,status=200)=>({ok:status<400,status,text:async()=>JSON.stringify(data)});
test('explicit no-context Refine never validates a stale existing target',async()=>{
  const f=pane({response:{schemaVersion:1,text:'refined'}});f.api.state.backend='claude';f.api.state.claudeTarget=target();f.storage.set(f.api.K.nativeNoContext,'true');f.box.value='original';
  await f.api.refine();assert.equal(f.box.value,'refined');assert.ok(f.requests.every(([url])=>url==='/api/note-writer'||url.startsWith('https://')));
});
test('ended Manager supplies fully witnessed archived Refine context through the pinned history read',async()=>{
  const f=pane({response:{schemaVersion:1,text:'cleaned with old context'}}),t={...target(),lifecycle:'ended',archived:true,capabilities:{nativeInput:false,controls:false},successor:{title:'New Manager',executionId:'cc-'+b}};
  f.api.state.backend='claude';f.api.state.claudeTarget=t;f.box.value='original';const provider=f.ctx.fetch,calls=[];
  f.ctx.fetch=async(url,options)=>{calls.push(url);if(url==='/api/note-writer'||url.startsWith('https://'))return provider(url,options);
    if(url.startsWith('/api/claude/context?'))return response({...t,status:'stored',contextIdentity:ref('C'),targetRevision:0,text:'[ASSISTANT]\narchived prose',bytes:26,turns:1,users:0,readAt:100});
    if(/^\/api\/claude\/(events|target)\?/.test(url))return response({schemaVersion:1,backend:'claude',targetRef:t.targetRef,status:'complete',storeRef:t.storeRef,sessionRef:t.sessionRef,scopeRef:t.scopeRef,leafRef:t.leafRef,fileEpoch:t.fileEpoch,uuid:t.uuid,executionId:t.executionId,generation:t.generation,events:[],branches:[],diagnostics:[],
      targetInfo:{...t,contextIdentity:ref('C')}});throw new Error('must not contact native writer: '+url);};
  assert.equal(f.api.reconnectableManager(t),false);
  await f.api.refine();assert.equal(f.box.value,'cleaned with old context');assert.ok(calls.some(u=>u.startsWith('/api/claude/context?')));assert.ok(calls.some(u=>u==='/api/note-writer'));assert.ok(calls.every(u=>!u.includes('/api/send')&&!u.includes('/control')));
});
