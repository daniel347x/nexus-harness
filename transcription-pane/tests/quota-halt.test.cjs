process.env.TZ='America/New_York'; // local-time wording, pinned before any Date is made
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
// The usage-limit halt's one line (quota-halt.js), run without a page: the desktop banner, row markers and the phone use it.
const source=fs.readFileSync(path.join(__dirname,'../static/quota-halt.js'),'utf8');
const ctx={};vm.runInNewContext(source,ctx);
const {active,line,windowName}=ctx.opcQuotaHalt;
const NOW=Date.parse('2026-10-22T13:20:00-04:00'),at=iso=>Date.parse(iso)/1000;
const halt=(over={})=>({status:'halted',generation:2,halt_id:'h1',rate_limit_type:'seven_day',resets_at:at('2026-10-22T14:50:00-04:00'),...over});

test('a halted Manager: the window in words, the local reset time, and Send reconnects it',()=>{
  assert.equal(line(halt(),{manager:true,now:NOW}),
    '⛔ Halted: Max usage limit reached (weekly), resets 14:50. Nothing resumes by itself. Switch accounts or wait for the reset, then Send: it reconnects on the current login.');
});

test('a halted Conductor, seat or worker: its Conductor (or the Manager) resumes it',()=>{
  assert.equal(line(halt(),{now:NOW}),'⛔ Halted: Max usage limit reached (weekly), resets 14:50. Nothing resumes by itself; its Conductor (or the Manager) resumes it.');
});

test('a reset already passed reads "reset since"; another day adds its weekday; an unknown one says so',()=>{
  assert.match(line(halt({resets_at:at('2026-10-22T12:05:00-04:00')}),{now:NOW}),/\(weekly\), reset since 12:05\. /);
  assert.match(line(halt({rate_limit_type:'seven_day',resets_at:at('2026-10-27T09:00:00-04:00')}),{now:NOW}),/\(weekly\), resets Tue 09:00\. /);
  assert.match(line(halt({resets_at:null}),{now:NOW}),/\(weekly\), reset time unknown\. /);
});

test('every Claude Code window type has words; a newer one is still readable',()=>{
  assert.deepEqual(['seven_day','seven_day_opus','seven_day_sonnet','seven_day_overage_included','overage','seven_day_fable','',null].map(windowName),
    ['weekly','Opus weekly','Sonnet weekly','weekly','overage','weekly fable','usage','usage']);
});

test('only this generation\'s halt counts; a cleared one (null, last_quota_halt kept) shows nothing',()=>{
  assert.equal(active({quota_halt:halt()},2).halt_id,'h1');
  assert.equal(active({quota_halt:halt()},null).halt_id,'h1'); // an unknown generation still shows it
  assert.equal(active({quota_halt:halt({generation:1})},2),null); // resumed or reconnected since
  assert.equal(active({quota_halt:null,last_quota_halt:halt()},2),null);
  assert.equal(active({},2),null);assert.equal(active(null,2),null);assert.equal(active({quota_halt:'halted'},2),null);
  assert.equal(line(null),'');
});

test('retired quota-check metadata never attaches or changes weekly halt advice',()=>{
  assert.deepEqual(Object.keys(ctx.opcQuotaHalt).sort(),['active','line','windowName']);
  for(const status of ['scheduled','preparing','sending','sent','delivery_problem','deferred_by_operator','cancelled_by_operator']) {
    const metadata={status,resets_at:halt().resets_at,due_at:halt().resets_at+300,message_uuid:'notice-1'};
    const live={quota_halt:halt(),quota_recovery_check:metadata},before=JSON.stringify(live);
    const projected=active(live,2);
    assert.equal(projected.recoveryCheck,undefined);
    assert.equal(line(projected,{manager:true,now:NOW}),line(halt(),{manager:true,now:NOW}));
    assert.equal(line({...halt(),recoveryCheck:metadata},{now:NOW}),line(halt(),{now:NOW}));
    assert.equal(JSON.stringify(live),before,'rendering never mutates host observations');
    assert.equal(active({quota_halt:null,quota_recovery_check:metadata},2),null);
  }
});

test('the halt projection is an independent copy without mutating the shared read',()=>{
  const live={quota_halt:halt()},before=JSON.stringify(live),projected=active(live,2);
  assert.deepEqual(Object.keys(projected),Object.keys(halt()));
  assert.equal(projected.resets_at,halt().resets_at);
  projected.status='changed';
  assert.equal(JSON.stringify(live),before);
});
