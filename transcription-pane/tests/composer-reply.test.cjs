const test = require('node:test');
const assert = require('node:assert/strict');
const {page, settle} = require('./dictation-scopes-fixture.cjs');
const source = require('./fixtures/reply-brain-dump.cjs');
const key = 'item:claude:sess1@core-reply';
const input = (f, text) => {const box=f.q('textarea');box.value=text;box.fire('input');};
function open(f) {
  assert.equal(f.ctx.opcReply.open({star:{key},who:'assistant',text:'Ship the fix.'}),true);
  return f.ctx.opcComposer.get();
}
const blocks = c => Object.values(c.state().pills).filter(p=>p.role==='block');
const transcription = text => text.match(/<transcription>\n([\s\S]*?)\n<\/transcription>/)?.[1] || '';
const acceptBlocks = f => {const list=f.q('.opc-note-picker-list');if(list){for(const row of list.children)row.querySelector('input').checked=true;f.q('.opc-note-picker-ok').click();}};

test('Reply writer accounts for source on the real core, persists words-only blocks and sends their text alone',async()=>{
  const f=page({writerText:source.output,refineText:transcription}),c=open(f);
  input(f,source.source);f.q('.opc-note-write-full').click();await c.settled();acceptBlocks(f);
  const made=blocks(c);
  assert.equal(made.length,2);
  assert.equal(made[0].text,source.related);assert.equal(made[1].text,source.words);
  assert.equal(made[1].meta.kind,'words');
  const snapshot=JSON.parse(f.ctx.localStorage.getItem('pane_composer_v1')).snapshot;
  assert.equal(snapshot.pills.find(p=>p.id===made[1].id).text,source.words);
  assert.equal([...Array(f.ctx.localStorage.length)].map((_,i)=>f.ctx.localStorage.key(i)).some(k=>k.startsWith('test_replies_v1:')),false);
  assert.equal(f.ctx.opcReply.waiting(key),true,'the current Reply has its own pending marker');
  f.q('.opc-note-save').click();await c.settled();
  assert.equal(f.state.sends.length,1);
  const sections=f.state.sends[0].split('\n\n---\n\n');
  assert.ok(sections[0].endsWith(source.related));assert.equal(sections[1],source.words);
  assert.equal(f.ctx.opcReply.waiting(key),false);
});

test('Reply writer failure keeps the instruction and the words typed meanwhile in their actual pills',async()=>{
  let release;
  const f=page({writerText:()=>{throw Error('inert writer refusal');},beforeRefine:()=>new Promise(r=>release=r)}),c=open(f);
  input(f,'Original instruction words.');
  f.q('.opc-reply-rab-whole-short').click();await settle();
  const sourceId=c.state().order['reply:'+key].find(id=>c.state().pills[id].role==='instruction');
  input(f,'Later words while Refine waits.');
  release();await c.settled();
  assert.equal(c.state().pills[sourceId].text,'The cleaned dictated words are here.');
  assert.ok(Object.values(c.state().pills).some(p=>p.text==='Later words while Refine waits.'));
  assert.equal(f.state.sends.length,0);assert.equal(f.ctx.opcReply.waiting(key),true);
});

test('Reply close and reopen recover its current words on its own surface without an old import',()=>{
  const f=page(),c=open(f);
  input(f,'Recover these Reply words.');
  const id=c.state().shown['reply:'+key];
  f.ctx.opcReply.close();assert.equal(f.ctx.opcReply.waiting(key),true);
  assert.ok(!f.q('.opc-reply'));
  open(f);assert.equal(c.state().shown['reply:'+key],id);assert.equal(f.q('textarea').value,'Recover these Reply words.');
  const saved=JSON.parse(f.ctx.localStorage.getItem('pane_composer_v1')).snapshot;
  assert.equal(saved.pills.find(p=>p.id===id).text,'Recover these Reply words.');
});

test('Reply failed Send retains its id and words; retry reuses the id and exact ACK removes only that submission',async()=>{
  let fail=true;
  const seen=[],f=page({writerText:source.output,beforeSend:context=>{seen.push(context);return fail?{acknowledged:false,reason:'inert uncertain reply'}:{acknowledged:true};}}),c=open(f);
  input(f,source.source);f.q('.opc-note-write-full').click();await c.settled();acceptBlocks(f);
  f.q('.opc-note-save').click();await c.settled();
  const failed=Object.values(c.state().pills).find(p=>p.phase==='failed');
  assert.ok(failed.text.includes(source.words));assert.ok(failed.sendId);
  const retained=failed.sendId,original=failed.text;
  open(f);c.tapPill(failed.id);fail=false;f.q('.opc-note-save').click();await c.settled();
  assert.equal(seen.length,2);assert.equal(seen[1].sendId,retained);assert.equal(seen[1].text,original);
  assert.equal(c.state().pills[failed.id],undefined);
});

test('Reply RA&B through uses the same Send slot, with source-backed sections and no nested main pill',async()=>{
  const f=page({writerText:source.output,refineText:transcription}),c=open(f),main=c.state().shown.main;
  input(f,source.source);f.q('.opc-reply-rab-whole-short-send').click();await c.settled();
  assert.equal(f.state.sends.length,1);assert.equal(f.state.sends[0].split('\n\n---\n\n')[1],source.words);
  assert.equal(c.state().shown.main,main);assert.equal(c.state().pills[main].text,'');
  assert.equal(c.state().sendingNow,null);
});

test('Reply recorder continuation waits for two cleaned chunks and final structure, then writes Short once without a redundant whole Refine',async()=>{
  const f=page({refineText:transcription}),c=open(f);
  f.replyDictation('First chunk.');c.record();await c.settled();f.talk();c.pause();await c.settled();
  f.replyDictation('Second chunk.');c.resume();await c.settled();f.talk();c.pause();await c.settled();
  assert.equal(f.bodies('refine').length,2);
  c.finish({send:true});await c.settled();
  assert.equal(f.bodies('refine').length,2);
  assert.equal(f.bodies('structure').length,1);
  assert.equal(f.state.writers.length,1);assert.equal(f.state.sends.length,0);
  assert.ok(blocks(c).some(p=>p.text.includes('First chunk.')&&p.text.includes('Second chunk.')));
});

test('plain Finish on a Reply instruction never writes or Sends',async()=>{
  const f=page({refineText:transcription}),c=open(f);
  f.replyDictation('Keep this dictated instruction.');c.record();await c.settled();f.talk();c.pause();await c.settled();
  c.finish({send:false});await c.settled();
  assert.equal(f.state.writers.length,0);assert.equal(f.state.sends.length,0);
  assert.ok(instructionText(c).includes('Keep this dictated instruction.'));
});
function instructionText(c) {return Object.values(c.state().pills).find(p=>p.role==='instruction')?.text||'';}

test('a later edit of the accounted instruction is never cleared by the earlier Reply acknowledgement',async()=>{
  let acknowledge;
  const f=page({writerText:source.output,beforeSend:()=>new Promise(r=>acknowledge=r)}),c=open(f);
  input(f,source.source);f.q('.opc-note-write-full').click();await c.settled();acceptBlocks(f);
  const original=Object.values(c.state().pills).find(p=>p.role==='instruction');
  f.q('.opc-note-save').click();await settle();
  open(f);c.tapPill(original.id);input(f,'A later instruction survives.');
  acknowledge({acknowledged:true});await c.settled();
  assert.equal(c.state().pills[original.id].text,'A later instruction survives.');
  assert.equal(f.q('textarea').value,'A later instruction survives.');
  assert.equal(f.ctx.opcReply.waiting(key),true);
});

test('the waiting Reply writer Cancel control keeps source and meanwhile words and rejects a late writer completion',async()=>{
  let release;
  const f=page({writerText:source.output,beforeWriter:()=>new Promise(r=>release=r)}),c=open(f);
  input(f,source.source);f.q('.opc-note-write-full').click();await settle();
  input(f,'Meanwhile words stay on their own pill.');
  f.q('.opc-structure-cancel').click();release();await c.settled();
  assert.equal(blocks(c).length,0);assert.equal(f.state.sends.length,0);
  assert.equal(instructionText(c),source.source);
  assert.ok(Object.values(c.state().pills).some(p=>p.text==='Meanwhile words stay on their own pill.'));
});

test('a new page restores the Reply pending marker and exact words-only blocks on their own surface, and starts no work',async()=>{
  const store=new Map(),first=page({storage:store,writerText:source.output}),c=open(first);
  input(first,source.source);first.q('.opc-note-write-full').click();await c.settled();acceptBlocks(first);
  first.ctx.opcReply.close();await c.destroy();
  const next=page({storage:store}),restored=next.ctx.opcComposer.get();
  assert.equal(next.ctx.opcReply.waiting(key),true);
  assert.equal(next.state.writers.length,0);assert.equal(next.state.sends.length,0);
  open(next);
  assert.ok(blocks(restored).some(p=>p.meta.kind==='words'&&p.text===source.words));
  assert.equal(next.q('textarea').value,source.related);
  next.q('.opc-note-save').click();await restored.settled();
  assert.equal(next.state.sends.length,1);assert.equal(next.state.sends[0].split('\n\n---\n\n')[1],source.words);
});

test('a rejected Reply chunk keeps edited words visible and downgrades that Finish without writer or Send',async()=>{
  let release;
  const f=page({refineText:transcription,beforeRefine:()=>new Promise(r=>release=r)}),c=open(f);
  f.replyDictation('Chunk words.');c.record();await c.settled();f.talk();c.pause();await settle();
  input(f,'Words edited while the chunk was refining.');c.finish({send:true});release();await c.settled();
  assert.equal(f.state.writers.length,0);assert.equal(f.state.sends.length,0);
  assert.equal(f.q('textarea').value,'Words edited while the chunk was refining.',JSON.stringify(c.state()));
  assert.equal(Object.values(c.state().pills).some(p=>p.alt?.parked),false);
});

test('a partial Reply acknowledgement keeps the unchosen block and its source; reopening never relabels its words as an instruction',async()=>{
  const f=page({writerText:source.output}),c=open(f);
  input(f,source.source);f.q('.opc-note-write-full').click();await c.settled();
  const rows=f.q('.opc-note-picker-list').children;
  rows[0].querySelector('input').checked=true;rows[1].querySelector('input').checked=false;
  f.q('.opc-note-picker-ok').click();
  const original=Object.values(c.state().pills).find(p=>p.role==='instruction'),kept=blocks(c).find(p=>p.meta.kind==='words');
  f.q('.opc-note-save').click();await c.settled();
  assert.equal(f.state.sends.length,1);assert.equal(c.state().pills[kept.id].text,source.words);
  assert.equal(c.state().pills[original.id].text,source.source);
  open(f);assert.equal(c.state().pills[kept.id].role,'block');assert.equal(f.q('textarea').value,source.words);
  f.q('.opc-reply-tick').querySelector('input').checked=true;f.q('.opc-reply-tick').querySelector('input').fire('change');
  f.q('.opc-note-save').click();await c.settled();
  assert.equal(f.state.sends[1],source.words);assert.equal(f.ctx.opcReply.waiting(key),false);
});

test('Reply After --- keeps Cancel on the pressed control and preserves words after cancellation',async()=>{
  let release;
  const f=page({beforeRefine:()=>new Promise(resolve=>{release=resolve;})}),c=open(f);
  input(f,'Keep the prefix.\n\n---\n\nTail words.');
  const id=c.state().shown['reply:'+key],original=c.state().pills[id].text;
  f.q('.opc-note-after').click();await settle();
  assert.equal(f.q('.opc-note-after').textContent,'Cancel');
  assert.equal(f.q('.opc-note-after').disabled,false);
  assert.equal(f.q('.opc-note-refine').disabled,true);
  f.q('.opc-note-after').click();
  release();await c.settled();
  assert.equal(c.state().pills[id].text,original);
  assert.equal(f.q('textarea').value,original);
  assert.equal(f.q('.opc-note-after').textContent,'After ---');
  assert.equal(f.q('.opc-note-refine').disabled,false);
  assert.equal(f.state.sends.length,0);
});
