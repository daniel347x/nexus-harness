'use strict';
// The Manager-list order (static/manager-order.js), run without a page: the desktop Manager Sessions, the phone
// Programs pane and the /m chip strip all sort with it. The sidebar's own use is in opencode-manager-target.test.cjs,
// the chip strip's in phone-opencode-managers.test.cjs.
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const source=fs.readFileSync(path.join(__dirname,'../static/manager-order.js'),'utf8');
const ctx={};vm.createContext(ctx);vm.runInContext(source,ctx);
const order=ctx.opcManagerOrder;
const plain=v=>JSON.parse(JSON.stringify(v));

test('the parser reads every Manager-Session name form in Dan\'s real data, and nothing else',()=>{
  assert.deepEqual(plain(order.parse('Manager-Session-218')),{index:218,sub:''});
  assert.deepEqual(plain(order.parse('Manager-Session-217-d')),{index:217,sub:'d'});
  assert.deepEqual(plain(order.parse('xxx-Manager-Session-184')),{index:184,sub:''});
  assert.deepEqual(plain(order.parse('Manager-Session-168 Anchor Dock instructions')),{index:168,sub:''});
  assert.deepEqual(plain(order.parse('Manager Session 157-a Setup')),{index:157,sub:'a'});
  assert.deepEqual(plain(order.parse('Manager-Session-1000-b')),{index:1000,sub:'b'},'no three-digit assumption');
  assert.deepEqual(plain(order.parse('Manager-Session-217-description')),{index:217,sub:''},'a word after the number is not a sub-session');
  assert.equal(order.parse('f8c6f542-789f-48db-9447-1a7ca3ac01bc'),null);
  assert.equal(order.parse('Manager-20261013-184158-1c819d'),null);
  assert.equal(order.parse(null,undefined,''),null);
  // The first name that parses wins: an old Claude row's label when its title is only a UUID.
  assert.deepEqual(plain(order.parse('Manager-Session-182','f8c6f542-789f-48db-9447-1a7ca3ac01bc')),{index:182,sub:''});
  assert.deepEqual(plain(order.parse(null,'Manager-Session-181')),{index:181,sub:''});
});

test('open first, then index highest first, sub-sessions newest letter first above their primary, backends mixed',()=>{
  const row=(id,name,{open=false,created=0,backend='claude'}={})=>({id,backend,open,names:[name],created});
  const rows=[
    row('c-216','Manager-Session-216',{created:50}),
    row('o-216-a','Manager-Session-216-a',{backend:'opencode',created:51}),
    row('c-218','Manager-Session-218',{open:true,created:80}),
    row('c-1000','Manager-Session-1000',{created:1}),
    row('o-217-e','Manager-Session-217-e',{backend:'opencode',created:70}),
    row('c-217-a','Manager-Session-217-a',{created:61}),
    row('o-216-b','Manager-Session-216-b',{backend:'opencode',created:52}),
    row('c-217','Manager-Session-217',{open:true,created:60}),
    row('c-uuid-new','a4dfde44-748a-488c-9f8c-d46bad861f04',{created:90}),
    row('c-218-a','Manager-Session-218-a',{open:true,created:81}),
    row('c-uuid-old','c9ea532e-6086-4a3d-ae09-c402189e7d30',{created:10}),
    row('c-217-d','Manager-Session-217-d',{open:true,created:66}),
    row('o-217-d','Manager-Session-217-d',{backend:'opencode',created:67}),
    row('o-157-a','Manager Session 157-a Setup',{backend:'opencode',created:5}),
    row('c-218-b','Manager-Session-218-b',{created:82}),
  ];
  const sorted=[...rows].sort(order.compare).map(r=>r.id);
  assert.deepEqual(sorted,[
    // open block: index, sub-sessions above their primary
    'c-218-a','c-218','c-217-d','c-217',
    // the rest, both backends together; the same name on two backends: newest created first
    'c-1000','c-218-b','o-217-e','o-217-d','c-217-a','o-216-b','o-216-a','c-216','o-157-a',
    // no number: bottom of the block, newest first
    'c-uuid-new','c-uuid-old']);
  assert.deepEqual([...rows].reverse().sort(order.compare).map(r=>r.id),sorted,'the order does not depend on the input order');
});

test('a sub-session sits directly above its own primary, the highest letter first (two letters after z)',()=>{
  const names=['Manager-Session-218','Manager-Session-218-a','Manager-Session-218-c','Manager-Session-218-b','Manager-Session-219','Manager-Session-218-aa','Manager-Session-218-z'];
  const sorted=names.map((n,i)=>({names:[n],id:String(i)})).sort(order.compare).map(r=>r.names[0]);
  assert.deepEqual(sorted,['Manager-Session-219','Manager-Session-218-aa','Manager-Session-218-z','Manager-Session-218-c','Manager-Session-218-b','Manager-Session-218-a','Manager-Session-218']);
});
