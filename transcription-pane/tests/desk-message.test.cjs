const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const source=fs.readFileSync(path.join(__dirname,'../static/message-markdown.js'),'utf8');
const stamp=(id,changes={})=>`[desk:${id}]\nTitle: ${changes.title || 'The complete decision'}\nProgram: [ap:QJ17FX]\nOutcome: ${changes.outcome || 'decided'}\nState: ${changes.state || 'active'}\nRuling:\nAll the original words, including DR-20261203-060.\n[/desk:${id}]`;
const copy=value=>JSON.parse(JSON.stringify(value));
function setup({fetch}={}) {
  const listeners=new Map(),doc={baseURI:'http://fixture.invalid/sessions',selection:{isCollapsed:true},
    getSelection(){return this.selection;},addEventListener(name,fn){listeners.set(name,fn);},
    removeEventListener(name){listeners.delete(name);}};
  class Element {
    constructor(tag){this.tagName=tag.toUpperCase();this.children=[];this.dataset={};this.listeners={};this.ownerDocument=doc;this._text='';}
    set textContent(value){this._text=String(value);this.children=[];}
    get textContent(){return this._text+this.children.map(c=>typeof c==='string'?c:c.textContent).join('');}
    get firstChild(){return this.children[0] || {parentElement:this};}
    append(...nodes){this.children.push(...nodes);for(const n of nodes)if(typeof n==='object')n.parentNode=this;}
    replaceChildren(...nodes){this._text='';this.children=[];this.append(...nodes);this.replacements=(this.replacements || 0)+1;}
    setAttribute(name,value){this[name]=value;}
    addEventListener(name,fn){this.listeners[name]=fn;}
    contains(node){return node===this || this.children.some(c=>typeof c==='object'&&c.contains?.(node));}
  }
  doc.createElement=tag=>new Element(tag);doc.head=new Element('head');
  const win={URL,fetch,Promise,console};win.globalThis=win;win.document=doc;doc.defaultView=win;
  vm.runInNewContext(source,win);
  return {api:win.opcMessageMarkdown,node:new Element('div'),doc,win,listeners};
}
test('one identity per Desk stamp; referenced rulings are not extra lines; missing close remains linkable',()=>{
  const {api}=setup();
  const text='Desk-045 writes: '+stamp('DR-20261203-063')+'\n'+stamp('DR-20261203-064',{outcome:'to-dan'});
  assert.deepEqual(copy(api.deskMessageEntries(text)),[
    {id:'DR-20261203-063',title:'The complete decision',program:'[ap:QJ17FX]',outcome:'decided',state:'active',legacy:false},
    {id:'DR-20261203-064',title:'The complete decision',program:'[ap:QJ17FX]',outcome:'to-dan',state:'active',legacy:false}]);
  assert.equal(api.deskMessageEntries('[desk:DR-20261203-063] A cut message')[0].id,'DR-20261203-063');
  assert.equal(api.deskMessageEntries(stamp('DR-20261203-1000'))[0].id,'DR-20261203-1000','no new numeric suffix limit');
  assert.deepEqual(copy(api.deskMessageEntries('I discussed DR-20261203-063.')),[]);
});
test('compact conversation display retains exact source, sender, per-ruling info or true hand, and named cut line',()=>{
  const f=setup(),text='Desk-045 writes: '+stamp('DR-20261203-063')+'\n'+stamp('DR-20261203-064',{outcome:'to-dan'})+
    '\n'+stamp('DR-20261203-065',{outcome:'to-dan',state:'answered'})+'\n✂️ Cut at 8,000 characters: DR-20261203-066.';
  f.api.render(f.node,text,true,{desk:true});
  assert.equal(f.node.dataset.rendering,'desk');assert.equal(f.node._messageSource,text);
  assert.equal(f.node.children[0].textContent,'Desk-045 · not Dan');
  assert.deepEqual(f.node.children.slice(1,4).map(row=>row.children[0].textContent),['ℹ️','✋','ℹ️']);
  assert.equal(f.node.children[1].children[1].textContent,'The complete decision');
  assert.equal(f.node.children[1].children[2].textContent,'[ap:QJ17FX]');
  assert.equal(f.node.children[1].children[3].href,'/glimpse.html?handle=DR-20261203-063');
  assert.match(f.node.children.at(-1).textContent,/✂️ Cut at 8,000/);
  assert.doesNotMatch(f.node.textContent,/All the original words/);
  f.api.render(f.node,text,true,{desk:true});assert.equal(f.node.replacements,1,'polling keeps mounted selectable nodes');
});
test('one tap uses the existing View opener; selection and modifier gestures are not navigation',()=>{
  const f=setup(),text=stamp('DR-20261203-063');f.api.render(f.node,text,true,{desk:true});
  const link=f.node.children[1].children[3],opened=[];f.win.opcOpenInView=(...args)=>opened.push(args);
  let prevented=0;const click=changes=>link.listeners.click({button:0,preventDefault(){prevented++;},stopPropagation(){},...changes});
  click();assert.equal(opened[0][0],'DR-20261203-063');assert.equal(prevented,1);
  f.doc.selection={isCollapsed:false};click();assert.equal(opened.length,1);
  f.doc.selection={isCollapsed:true};click({ctrlKey:true});assert.equal(opened.length,1);
});
test('legacy Desk-only notices compact; Inbox urgent copies and assistant / whole-message rendering stay unchanged',()=>{
  const f=setup(),legacy='Desk-045 writes: 🃏 From Desk-045, batch B0311 (2 settled or decided without Dan):\nDone by the Desk; Dan should see (2):\n'+
    '· DR-20261203-061 · [ap:QJ17FX] question · decided: done\n· DR-20261203-062 · [ap:ABC123] another · settled: done';
  assert.deepEqual(copy(f.api.deskMessageEntries(legacy)).map(r=>r.id),['DR-20261203-061','DR-20261203-062']);
  assert.deepEqual(copy(f.api.deskMessageEntries(legacy.replace('Desk-045 writes:','Inbox-056 writes:'))),[]);
  f.api.render(f.node,stamp('DR-20261203-063'),true);
  assert.equal(f.node.dataset.rendering,'text','no conversation-only option: the complete text stays');
  assert.match(f.node.textContent,/All the original words/);
});
test('legacy pass-up labels use one shared history read and wait for a held selection',async()=>{
  let answer,reads=0;const f=setup({fetch:()=>{reads++;return new Promise(resolve=>answer=resolve);}});
  const text='Desk-045 writes: [desk:DR-20261203-063] Passed up to the Manager by the Desk.\nFull old text.\n[/desk:DR-20261203-063]';
  f.api.render(f.node,text,true,{desk:true});
  const line=f.node.children[1],title=line.children[1];
  f.doc.selection={isCollapsed:false,anchorNode:title,focusNode:title};
  answer({ok:true,text:async()=>JSON.stringify({ok:true,rulings:[{id:'DR-20261203-063',title:'The real record title',outcome:'to-manager',state:'answered',item:{program:'[ap:QJ17FX]'}}]})});
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(title.textContent,'DR-20261203-063','selected words stay mounted');
  f.doc.selection={isCollapsed:true};f.listeners.get('selectionchange')();
  assert.equal(title.textContent,'The real record title');assert.equal(line.children[2].textContent,'[ap:QJ17FX]');
  f.api.render(f.node,text+'\n',true,{desk:true});await new Promise(resolve=>setImmediate(resolve));
  assert.equal(reads,2,'each render takes its own single fresh history read');
});

test('a new stamped card that has since been answered becomes information from its current record',async()=>{
  const f=setup({fetch:async()=>({ok:true,text:async()=>JSON.stringify({ok:true,rulings:[
    {id:'DR-20261203-064',title:'The answered card',outcome:'to-dan',state:'answered',item:{program:'[ap:QJ17FX]'}}]})})});
  f.api.render(f.node,stamp('DR-20261203-064',{outcome:'to-dan'}),true,{desk:true});
  assert.equal(f.node.children[1].children[0].textContent,'✋');
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(f.node.children[1].children[0].textContent,'ℹ️');
});
