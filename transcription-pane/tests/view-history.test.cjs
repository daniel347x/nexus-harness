// View's history (static/view-history.js): its pure rules in a VM. view-history.html runs the actual page (the strip,
// the sheet, the root's pop-up, storage and reload) with the actual shared renderer.
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const source=fs.readFileSync(path.join(__dirname,'../static/view-history.js'),'utf8');
const ctx={console};ctx.globalThis=ctx;vm.createContext(ctx);vm.runInContext(source,ctx);
const H=ctx.opcViewHistory;

test('one identity per handle: an Anchor Point by its core (any case), a UUID by its first 8 hex',()=>{
  assert.equal(H.handleKey('[ap:3AAES4]'),'ap:3AAES4');
  assert.equal(H.handleKey(' [ap:3aaes4] '),'ap:3AAES4');
  assert.equal(H.handleKey('fe6e40dc'),'hex:fe6e40dc');
  assert.equal(H.handleKey('FE6E40DC-1111-4222-8333-444455556666'),'hex:fe6e40dc');
  assert.equal(H.handleKey('fe6e40dc-1111-4222-8333-444455556666'),H.handleKey('fe6e40dc'));
  for(const no of ['','[ap:]','ap:3AAES4','fe6e40d','fe6e40dcz','[ap:ABC] x',null,undefined])assert.equal(H.handleKey(no),null,String(no));
});

test('a card shows an Anchor Point as written and a whole UUID as its 8 hex',()=>{
  assert.equal(H.shortHandle('[ap:BPQUKH]'),'[ap:BPQUKH]');
  assert.equal(H.shortHandle('3f3754e2-1111-4222-8333-444455556666'),'3f3754e2');
  assert.equal(H.shortHandle('3f3754e2'),'3f3754e2');
});

test('an entry is named by the node\'s full name, tags and all: the daemon\'s first row, else the first heading',()=>{
  const md='# [ap:XGEX2E] ✅ ⚡ QUICK · Build: clickable handles #sift-programs--expand\n\n## Section\n\ntext';
  assert.equal(H.nameFrom({markdown:md}),'[ap:XGEX2E] ✅ ⚡ QUICK · Build: clickable handles #sift-programs--expand');
  assert.equal(H.nameFrom({markdown:md,rows:[{name:'Row name #tag'}]}),'Row name #tag');
  assert.equal(H.nameFrom({markdown:'plain text, no heading',rows:[]}),null);
  assert.equal(H.nameFrom({markdown:'# '+'x'.repeat(5000)}).length,H.NAME_MAX);
});

test('a position from the page around is reduced to what the cards show, bounded, and refused when empty',()=>{
  assert.equal(H.cleanPosition(null),null);
  assert.equal(H.cleanPosition({cards:[]}),null);
  const line=i=>({id:'cc-'+i,key:'s:cc-'+i,role:'Helper',handle:'[ap:SOCK01]',name:'n'.repeat(900),status:'Claude Code',extra:'dropped'});
  const pos=H.cleanPosition({kind:'socket',total:20,program:null,cards:Array.from({length:20},(_,i)=>({id:'cc-'+i,active:i===0,program:{key:'p:TREE01',core:'TREE01',title:'T',kind:'quick',count:3},
    chain:Array.from({length:12},(_,j)=>line(i+'-'+j))}))});
  assert.equal(pos.cards.length,12);
  assert.equal(pos.total,20);
  assert.equal(pos.cards[0].active,true);
  assert.equal(pos.cards[0].chain.length,8,'the deepest eight lines of a branch');
  assert.equal(pos.cards[0].chain[0].name.length,300);
  assert.equal('extra' in pos.cards[0].chain[0],false);
  assert.equal(H.cleanPosition({kind:'program',cards:[{id:'cc-1',chain:[{role:'Conductor'}]}]}).kind,'program');
});
