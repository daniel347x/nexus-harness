process.env.TZ='America/New_York'; // local-time wording, pinned before any Date is made
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
// The usage-limit halt's one line (quota-halt.js), run without a page: the desktop banner, row markers and the phone use it.
const source=fs.readFileSync(path.join(__dirname,'../static/quota-halt.js'),'utf8');
const ctx={};vm.runInNewContext(source,ctx);
const {active,line,windowName}=ctx.opcQuotaHalt;
const NOW=Date.parse('2026-10-22T13:20:00-04:00'),at=iso=>Date.parse(iso)/1000;
const halt=(over={})=>({status:'halted',generation:2,halt_id:'h1',rate_limit_type:'five_hour',resets_at:at('2026-10-22T14:50:00-04:00'),...over});

test('a halted Manager: the window in words, the local reset time, and Send reconnects it',()=>{
  assert.equal(line(halt(),{manager:true,now:NOW}),
    '⛔ Halted: Max usage limit reached (five-hour), resets 14:50. Nothing resumes by itself. Switch accounts or wait for the reset, then Send: it reconnects on the current login.');
});

test('a halted Conductor, seat or worker: its Conductor (or the Manager) resumes it',()=>{
  assert.equal(line(halt(),{now:NOW}),'⛔ Halted: Max usage limit reached (five-hour), resets 14:50. Nothing resumes by itself; its Conductor (or the Manager) resumes it.');
});

test('a reset already passed reads "reset since"; another day adds its weekday; an unknown one says so',()=>{
  assert.match(line(halt({resets_at:at('2026-10-22T12:05:00-04:00')}),{now:NOW}),/\(five-hour\), reset since 12:05\. /);
  assert.match(line(halt({rate_limit_type:'seven_day',resets_at:at('2026-10-27T09:00:00-04:00')}),{now:NOW}),/\(weekly\), resets Tue 09:00\. /);
  assert.match(line(halt({resets_at:null}),{now:NOW}),/\(five-hour\), reset time unknown\. /);
});

test('every Claude Code window type has words; a newer one is still readable',()=>{
  assert.deepEqual(['five_hour','seven_day','seven_day_opus','seven_day_sonnet','seven_day_overage_included','overage','seven_day_fable','',null].map(windowName),
    ['five-hour','weekly','Opus weekly','Sonnet weekly','weekly','overage','weekly fable','usage','usage']);
});

test('only this generation\'s halt counts; a cleared one (null, last_quota_halt kept) shows nothing',()=>{
  assert.equal(active({quota_halt:halt()},2).halt_id,'h1');
  assert.equal(active({quota_halt:halt()},null).halt_id,'h1'); // an unknown generation still shows it
  assert.equal(active({quota_halt:halt({generation:1})},2),null); // resumed or reconnected since
  assert.equal(active({quota_halt:null,last_quota_halt:halt()},2),null);
  assert.equal(active({},2),null);assert.equal(active(null,2),null);assert.equal(active({quota_halt:'halted'},2),null);
  assert.equal(line(null),'');
});
