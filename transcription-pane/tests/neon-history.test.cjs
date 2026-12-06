const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const source=fs.readFileSync(path.join(__dirname,'../static/sessions.js'),'utf8');

test('Neon History retains its native backend without granting a live target',()=>{
  const body=source.match(/function historySession\(row\) \{[\s\S]*?\n    \}/)?.[0];
  assert.ok(body,'The existing History conversation owner is present.');
  const context=vm.createContext({state:{tree:{byId:new Map()}}});
  vm.runInContext(body+';globalThis.build=historySession;',context);
  const key='antigravity:agy-11111111-2222-4333-8444-555555555555';
  const row={backend:'antigravity',executionId:key.split(':')[1],archived:{key},
    title:'Neon Manager',role:'Manager',lineage:{program:'ABC123'},
    targetRef:'A stale live handle',manager:{live:true},managerClaim:{live:true}};
  const result=context.build(row);
  assert.equal(result.backend,'history');
  assert.equal(result.archivedBackend,'antigravity');
  assert.equal(result.key,key);
  assert.equal(result.program,'ABC123');
  assert.equal(result.targetRef,null);
  assert.equal(result.manager,null);
  assert.equal(result.managerClaim,null);
});
