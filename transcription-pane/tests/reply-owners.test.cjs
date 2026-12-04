// [ap:JJ8FHR]: replace retired per-owner Reply versions with the accepted
// single snapshot, one writable owner and one pill in the Restore slot.
const test=require('node:test');
const assert=require('node:assert/strict');
const {page}=require('./dictation-scopes-fixture.cjs');
const KEY='item:claude:sess1@ownership',BOX='reply:'+KEY;
const output='<<<NOTE-BLOCK>>>\n<<<REPLY-WORDS>>>\n### Own words\n<<<REPLY-DRAFT>>>\n["Initial source."]';
function tab(storage,sheet){
  const f=page({storage,writerText:output});
  f.ctx.opcReply.configure({sheet});
  const c=f.ctx.opcComposer.get();
  const open=()=>f.ctx.opcReply.open({star:{key:KEY},who:'assistant',text:'The turn being answered.'});
  const input=text=>{f.q('textarea').value=text;f.q('textarea').fire('input');};
  const source=()=>Object.values(c.state().pills).find(p=>p.box===BOX&&p.role==='instruction');
  const block=()=>c.state().order[BOX]?.map(id=>c.state().pills[id]).find(p=>p.role==='block');
  return {...f,c,open,input,source,block,close:()=>f.ctx.opcReply.close()};
}
async function writeA(storage,sheet){
  const f=tab(storage,sheet);f.open();f.input('Initial source.');
  f.q('.opc-note-save').click();await f.c.settled();
  f.input('Old reply A');f.c.tapPill(f.source().id);f.input('Old instruction A');f.close();return f;
}
async function writeB(storage,sheet){
  const old=await writeA(storage,sheet),f=tab(storage,sheet);f.open();
  f.c.tapPill(f.source().id);f.input('New instruction B');
  f.c.tapPill(f.block().id);f.input('New reply B');f.close();return {old,f};
}
const snapshot=storage=>JSON.parse(storage.get('pane_composer_v1')).snapshot;
for(const [name,sheet] of [['desktop',false],['phone',true]]){
  test('Reply core reload ends on the newest instruction and block words, '+name,async()=>{
    const store=new Map();await writeB(store,sheet);
    const f=tab(store,sheet);f.open();
    assert.equal(f.source().text,'New instruction B');assert.equal(f.block().text,'New reply B');
    f.c.tapPill(f.block().id);f.input('Third reply C');f.close();
    const next=tab(store,sheet);next.open();
    assert.equal(next.source().text,'New instruction B');assert.equal(next.block().text,'Third reply C');
  });
  test('Reply Delete pill and Restore keep that pill’s newest words and every other Reply pill, '+name,async()=>{
    const store=new Map();await writeB(store,sheet);
    const f=tab(store,sheet);f.open();const block=f.block(),source=f.source();
    f.c.tapPill(block.id);f.q('.opc-reply-delete').click();
    assert.equal(f.c.state().bin,block.id);assert.equal(f.c.state().pills[block.id].text,'New reply B');
    assert.equal(f.c.state().order[BOX].includes(block.id),false);
    assert.equal(f.c.state().pills[source.id].text,'New instruction B');
    f.c.restore();assert.equal(f.q('textarea').value,'New reply B');f.close();
    const next=tab(store,sheet);next.open();
    assert.equal(next.block().text,'New reply B');assert.equal(next.source().text,'New instruction B');
  });
  test('Reply emptied current words never resurrect after one or two reloads; the one bin is not another current version, '+name,async()=>{
    for(const reloads of [1,2]){
      const store=new Map();await writeB(store,sheet);
      const f=tab(store,sheet);f.open();f.c.tapPill(f.block().id);f.q('.opc-reply-delete').click();
      f.c.tapPill(f.source().id);f.input('');f.close();
      for(let n=0;n<reloads;n++){const next=tab(store,sheet);assert.equal(next.ctx.opcReply.waiting(KEY),false);next.open();assert.equal(next.q('textarea').value,'');next.close();}
      const saved=snapshot(store);assert.ok(saved.bin);
      assert.equal(saved.pills.find(p=>p.id===saved.bin).text,'New reply B');
      assert.ok(saved.order[BOX].every(id=>!saved.pills.find(p=>p.id===id).text));
    }
  });
  test('Reply stale tab refuses rather than publishing a reverted foreign version; take-back reads the latest snapshot, '+name,async()=>{
    const store=new Map(),{old}=await writeB(store,sheet),before=store.get('pane_composer_v1');
    const refused=old.c.type(old.source().id,'An obsolete write must not win.');
    assert.match(refused.refused,/another tab/);assert.equal(store.get('pane_composer_v1'),before);
    old.c.takeBack();old.open();
    assert.equal(old.source().text,'New instruction B');assert.equal(old.block().text,'New reply B');
    assert.ok(!old.source().text.includes('obsolete'));
  });
  test('Reply Restore contains only the actual last deleted pill, never an older owner’s hidden version, '+name,async()=>{
    const store=new Map();await writeB(store,sheet);
    const f=tab(store,sheet);f.open();const first=f.block().id,last=f.source().id;
    f.c.dispatch({type:'delete',pill:first,confirmed:true});f.c.dispatch({type:'delete',pill:last,confirmed:true});
    assert.equal(f.c.state().pills[first],undefined);assert.equal(f.c.state().bin,last);
    f.c.restore();assert.equal(f.q('textarea').value,'New instruction B');
    assert.equal(f.c.state().pills[first],undefined);
  });
  test('Reply two live pages have one writable owner and explicit take-back, never a text merge or old import, '+name,async()=>{
    const store=new Map([['pane_replies_v1:old','old desktop words untouched'],['pane_m_v1:replies:old','old phone words untouched']]);
    const a=await writeA(store,sheet),b=tab(store,sheet);b.open();
    assert.ok(a.c.type(a.source().id,'from A').refused);
    b.c.tapPill(b.source().id);b.input('from B');
    a.c.takeBack();a.open();a.c.tapPill(a.source().id);
    assert.equal(a.q('textarea').value,'from B');a.input('from A after take-back');
    assert.ok(b.c.type(b.source().id,'stale B').refused);
    assert.equal(a.source().text,'from A after take-back');
    assert.equal(store.get('pane_replies_v1:old'),'old desktop words untouched');
    assert.equal(store.get('pane_m_v1:replies:old'),'old phone words untouched');
  });
}
