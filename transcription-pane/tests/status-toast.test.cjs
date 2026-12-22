// Focused, deterministic DOM/timer tests for the real status controller; no browser, server or transport.
// Since 2026-11-18 (Dan: "there's never been a pop-up that's been useful") no note pops up, on either page.
const {test}=require('node:test'),assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm')
const __u13Reader = fs.readFileSync(path.join(__dirname, '../static/conversation-reader.js'), 'utf8');
// conversation-selection.js: not executed here (source-text assertions only)
const source=fs.readFileSync(path.join(__dirname,'../static/status-toast.js'),'utf8');
function fixture(phone=true) {
  const observers=[],ids=new Map(),timers=new Map(),frames=[]; let now=0,serial=0;
  class Node {
    constructor(tag='div',text='') { this.tagName=tag;this._text=text;this.childNodes=[];this.dataset={};this.className='';this.attrs={};this.events={};this.hidden=false;
      this.style={setProperty(k,v){this[k]=v;}};this.rect={left:10,right:338,top:20,bottom:330,width:328,height:310};
      this.classList={contains:name=>this.className.split(/\s+/).includes(name),add:name=>{this.className+=' '+name;}}; }
    set textContent(text){this._text=String(text);this.childNodes=[];if(text)this.append(new Node('#text',String(text)));}
    get textContent(){return this.childNodes.length?this.childNodes.map(n=>n.textContent).join(''):this._text;}
    append(...children){for(const child of children){const node=typeof child==='object'?child:new Node('#text',String(child));if(node.parentNode)node.parentNode.childNodes=node.parentNode.childNodes.filter(n=>n!==node);this.childNodes.push(node);node.parentNode=this;}}
    setAttribute(k,v){this.attrs[k]=v;}
    addEventListener(k,fn){(this.events[k] ||= []).push(fn);}
    fire(k,event={}){for(const fn of this.events[k] || [])fn(event);}
    getBoundingClientRect(){return this.rect;}
     focus(){doc.activeElement=this;}
     contains(node){return node===this||this.childNodes.some(child=>child.contains(node));}
     querySelector(selector){const cls=selector.startsWith('.')?selector.slice(1):selector;
       const walk=node=>{for(const child of node.childNodes||[]){if(String(child.className).split(/\s+/).includes(cls))return child;const found=walk(child);if(found)return found;}return null;};return walk(this);}
     remove(){if(this.parentNode)this.parentNode.childNodes=this.parentNode.childNodes.filter(n=>n!==this);}
  }
  const make=id=>{const node=new Node();node.id=id;ids.set(id,node);return node;};
  const status=make(phone?'m-status':'status'),recall=make(phone?'m-status-history':'status-history'),originalParent=new Node(),body=new Node();
  originalParent.append(status);body.append(originalParent);
  const draft=make('m-draft'),more=make('m-more');make('m-conversation');make('m-draft-margin');make('m-chat-view');make('m-composer');make('m-app');
  const doc={body,activeElement:draft,getElementById:id=>ids.get(id)||null,createElement:tag=>new Node(tag),createTextNode:text=>new Node('#text',text),events:{},
    addEventListener(k,fn){(this.events[k] ||= []).push(fn);}};
  const win={innerWidth:390,innerHeight:844,visualViewport:{offsetTop:0,offsetLeft:0,height:450,width:390,addEventListener(){}},
    addEventListener(){},getComputedStyle:n=>n.computed || {paddingTop:'8px',paddingRight:'0px'},
    setTimeout(fn,ms){const id=++serial;timers.set(id,{fn,at:now+ms});return id;},clearTimeout(id){timers.delete(id);},
    requestAnimationFrame(fn){frames.push(fn);return frames.length;},
    MutationObserver:class {constructor(fn){this.fn=fn;observers.push(this);}observe(node){this.node=node;}},ResizeObserver:class {observe(){}}};
  doc.defaultView=win;
  const sandbox={document:doc};vm.runInNewContext(source,sandbox);
  const holder=body.childNodes.find(n=>n.className==='pane-status-holder'),log=body.childNodes.find(n=>n.className==='pane-status-log');
  const capture=()=>observers.find(o=>o.node===status).fn();
  const set=(text,error=false)=>{status.textContent=text;status.dataset.error=String(error);capture();};
  // A page's routine progress note: m.js notice(…,quiet) / app.js status(…,quiet) mark the same node data-toast="quiet".
  const quiet=text=>{status.textContent=text;status.dataset.error='false';status.dataset.toast='quiet';capture();delete status.dataset.toast;};
  const tick=ms=>{now+=ms;for(const [id,t] of [...timers])if(t.at<=now){timers.delete(id);t.fn();}};
  const entries=()=>log.childNodes[1].childNodes;
  // Nothing may appear over the page: the body holds only the page, the hidden holder and the closed-by-default log.
  const popups=()=>body.childNodes.filter(n=>n!==originalParent && n!==holder && n!==log).length+(holder.hidden?0:1);
  return {doc,win,status,recall,more,holder,log,draft,set,quiet,tick,capture,entries,popups,originalParent,timers,api:sandbox.opcStatusToast};
}

test('the same status node moves into a hidden holder; no note ever pops up, and identical polling notes are logged once',()=>{
  for (const phone of [true,false]) {
    const f=fixture(phone);assert.equal(f.status.parentNode,f.holder);assert.equal(f.originalParent.childNodes.length,0);assert.equal(f.holder.hidden,true);
    assert.equal(f.log.hidden,true);assert.equal(f.popups(),0);
    f.set('Delivered. Unchanged draft cleared; original retained.');f.set(f.status.textContent);f.tick(10000);f.set(f.status.textContent);
    assert.equal(f.entries().length,1,'an identical note is logged once');assert.match(f.status.textContent,/original retained/);
    f.set('Connecting to the selected Manager · Claude · Manager-Session-305-a');f.set('Current Manager reselected here · generation 4 · draft retained');
    assert.equal(f.entries().length,3);assert.equal(f.popups(),0,'a Manager switch note pops nothing');assert.equal(f.holder.hidden,true);
    assert.equal(f.timers.size,0,'no fade timer: nothing shows to fade');assert.equal(f.recall.dataset.error,undefined);
  }
});
test('Copy writes full message text synchronously in its click, shows pending/success/failure and never changes a draft',async()=>{
  for (const phone of [true,false]) {
    const f=fixture(phone),calls=[];let pressing=false,finish;
    f.draft.value='Keep these unsent words.';
    f.win.navigator={clipboard:{writeText:text=>{calls.push({text,pressing});return new Promise(resolve=>finish=resolve);}}};
    const text='Exact message\n<script>plain text, not markup</script> '+ 'An unabridged line. '.repeat(500);
    f.set(text);
    const entry=f.entries()[0],message=entry.childNodes.find(n=>n.className.includes('pane-status-message')),
      actions=entry.childNodes.find(n=>n.className==='pane-copy-actions'),button=actions.childNodes[0],feedback=actions.childNodes[1];
    const event={target:message,preventDefault(){},stopPropagation(){}};
    pressing=true;message.fire('click',event);pressing=false;
    assert.deepEqual(calls,[{text,pressing:true}]);assert.equal(feedback.textContent,'Copying…');
    finish();await new Promise(resolve=>setImmediate(resolve));assert.equal(feedback.textContent,'Copied');
    f.win.navigator.clipboard.writeText=()=>{throw Error('Unavailable');};
    button.fire('click',event);assert.match(feedback.textContent,/Clipboard unavailable.*Select/);
    f.win.navigator.clipboard.writeText=()=>Promise.reject(Error('Denied'));
    button.fire('click',event);await new Promise(resolve=>setImmediate(resolve));assert.match(feedback.textContent,/Clipboard unavailable.*Select/);
    assert.equal(f.draft.value,'Keep these unsent words.');assert.equal(f.doc.activeElement,f.draft);
    assert.equal(f.status.textContent,text,'feedback is beside the message, never a new status note');
  }
});
test('tap-only status copy has no button and reveals feedback only after tapping its text',async()=>{
  const f=fixture(),source=f.doc.createElement('div'),calls=[];
  source.textContent='First message unavailable: fixture reason.';
  f.win.navigator={clipboard:{writeText:text=>{calls.push(text);return Promise.resolve();}}};
  const control=f.api.copyControl(()=>source.textContent,f.doc,source,true);
  assert.equal(control.element.childNodes.length,1,'only feedback, no button');
  assert.equal(control.element.hidden,true);
  source.fire('click',{target:source,preventDefault(){},stopPropagation(){}});
  assert.deepEqual(calls,[source.textContent]);
  assert.equal(control.element.hidden,false);
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(control.element.childNodes[0].textContent,'Copied');
  f.win.navigator.clipboard.writeText=()=>{throw Error('Denied');};
  source.fire('click',{target:source,preventDefault(){},stopPropagation(){}});
  assert.match(control.element.textContent,/Clipboard unavailable.*Select/);
});
test('a native selection remains selectable, and an appended note does not scroll the selected or scrolled-up log',()=>{
  const f=fixture(),entries=f.log.childNodes[1];entries.scrollHeight=1000;entries.scrollTop=0;entries.clientHeight=100;
  f.set('First complete message.');f.recall.fire('click',{detail:1});
  const first=f.entries()[0],message=first.childNodes.find(n=>n.className.includes('pane-status-message')),text=message.childNodes[0];
  const selection={isCollapsed:false,anchorNode:text,focusNode:text};f.win.getSelection=()=>selection;
  let copied=0;f.win.navigator={clipboard:{writeText:()=>{copied++;return Promise.resolve();}}};
  message.fire('click',{target:message,preventDefault(){},stopPropagation(){}});
  assert.equal(copied,0,'selecting text does not also copy it');
  entries.scrollTop=42;f.set('A new polling note.');
  assert.equal(f.entries()[0],first);assert.equal(entries.scrollTop,42,'a new note leaves the selected reading place alone');
  selection.isCollapsed=true;f.set('Another note.');assert.equal(entries.scrollTop,42,'scrolled up is not following');
  entries.scrollTop=900;f.set('At the end, follow this note.');assert.equal(entries.scrollTop,1000,'at the end and unselected still follows arrivals');
});
test('a late clipboard completion cannot overwrite the newer attempt’s feedback',async()=>{
  const f=fixture();let oldDone;
  f.win.navigator={clipboard:{writeText:()=>new Promise(resolve=>oldDone=resolve)}};
  const control=f.api.copyControl(()=>'{the full raw record}',f.doc),feedback=control.element.childNodes[1];
  control.copy();f.win.navigator.clipboard.writeText=()=>Promise.reject(Error('Denied'));
  control.copy();await new Promise(resolve=>setImmediate(resolve));assert.match(feedback.textContent,/Clipboard unavailable/);
  oldDone();await new Promise(resolve=>setImmediate(resolve));assert.match(feedback.textContent,/Clipboard unavailable/);
});
test('the phone notice writer leaves identical text mounted while still updating its error and quiet marks',()=>{
  const m=fs.readFileSync(path.join(__dirname,'../static/m.js'),'utf8'),start=m.indexOf('  function notice('),
    body=m.slice(start,m.indexOf('\n  }',start)+4),node={dataset:{},querySelector:()=>null};
  let text='',writes=0;
  Object.defineProperty(node,'textContent',{get:()=>text,set:value=>{text=value;writes++;}});
  const ctx={$:()=>node};vm.runInNewContext(body,ctx);
  ctx.notice('A complete polling message.',false,'status',true);
  ctx.notice('A complete polling message.',false,'status',true);
  assert.equal(writes,1);assert.equal(node.dataset.toast,'quiet');
  ctx.notice('A complete polling message.',true);
  assert.equal(writes,1);assert.equal(node.dataset.error,'true');assert.equal(node.dataset.toast,undefined);
  ctx.notice('An actually changed message.');assert.equal(writes,2);
});
test('an error marks History red (and the phone ⋯) until Status messages is opened; later notes, quiet or not, never clear it',()=>{
  for (const phone of [true,false]) {
    const f=fixture(phone),marked=()=>[f.recall.dataset.error,f.more.dataset.error];
    f.set('Refining…');assert.deepEqual(marked(),[undefined,undefined]);
    f.set('Manager Send not submitted: refused · draft retained',true);
    assert.deepEqual(marked(),['true',phone?'true':undefined],'History red; on the phone ⋯ too, since Status messages lives inside it');
    assert.equal(f.popups(),0,'an error pops nothing either');assert.match(f.entries().at(-1).textContent,/^.*Error · Manager Send not submitted/);
    f.set('Settings re-checked: claude-opus-5-5 · thinking high');f.quiet('Durably accepted; awaiting exact replay ACK.');f.tick(60000);
    assert.deepEqual(marked(),['true',phone?'true':undefined],'unread: a later note never clears it');
    f.recall.fire('click',{detail:1});assert.equal(f.log.hidden,false);
    assert.deepEqual(marked(),['false',phone?'false':undefined],'opening Status messages reads it');
    f.log.childNodes[0].childNodes[1].fire('click');assert.equal(f.log.hidden,true);
    f.status.className='err';f.set('Uncertain Send; querying receipt.');assert.equal(f.recall.dataset.error,'true','a desktop .err marks it too');
  }
});
test('the full page-local safe-text log retains notes and appended thinking reminders without changing status authority',()=>{
  const f=fixture(false),long='<script>untrusted</script> '+ 'Full original retained. '.repeat(300);
  f.set(long);const warning=f.doc.createElement('span');warning.textContent='Reminder: you are currently set to max';f.status.append(warning);f.capture();
  const entries=f.entries();assert.equal(entries.length,2);assert.ok(f.log.childNodes[1].textContent.includes(long));assert.match(f.log.childNodes[1].textContent,/Reminder:/);
  f.tick(3000);f.recall.fire('click',{detail:0});assert.equal(f.log.hidden,false);assert.equal(f.status.textContent,long+warning.textContent);
  f.log.childNodes[0].childNodes[1].fire('click');assert.equal(f.log.hidden,true);
});
test('the open log covers the visible screen (keyboard up or not); a maximized draft gets no badge',()=>{
  const f=fixture();f.win.visualViewport.offsetTop=120;f.win.visualViewport.height=380;
  f.set('Ready');f.doc.body.dataset.maximized='draft';f.set('Send failed',true);assert.equal(f.popups(),0,'no badge in the thumb margin');
  f.recall.fire('click',{detail:1});assert.equal(f.log.style['--status-screen-top'],'120px');assert.equal(f.log.style['--status-screen-height'],'380px');
});
test('phone touch controls keep dictation focus; keyboard history activation has a focusable Close and restores it',()=>{
  const f=fixture();f.set('Reading context…');let prevented=false;
  f.recall.fire('pointerdown',{preventDefault(){prevented=true;}});assert.equal(prevented,true);
  f.recall.fire('click',{detail:1});assert.equal(f.doc.activeElement,f.draft);assert.equal(f.log.hidden,false);
  f.log.childNodes[0].childNodes[1].fire('click');
  f.recall.fire('click',{detail:0});assert.equal(f.doc.activeElement,f.log.childNodes[0].childNodes[1]);
  f.doc.events.keydown[0]({key:'Escape',preventDefault(){},stopImmediatePropagation(){}});
  assert.equal(f.log.hidden,true);assert.equal(f.doc.activeElement,f.draft);
});
test('desktop .err is logged as an error and the status class/text stay the page’s own (no receipt/status subject clear)',()=>{
  const f=fixture(false);f.status.className='status err';f.set('Uncertain Send; querying receipt.');f.tick(8000);
  assert.equal(f.entries().at(-1).dataset.error,'true');assert.equal(f.recall.dataset.error,'true');
  f.status.className='status ok';f.set('Delivered: exact replay ACK.');f.tick(3000);
  assert.equal(f.status.className,'status ok');assert.equal(f.status.textContent,'Delivered: exact replay ACK.');assert.equal(f.popups(),0);
});
test('quiet and plain notes alike are logged and stay in the status node, on either page; none pops up',()=>{
  for (const phone of [true,false]) {
    const f=fixture(phone);
    f.quiet('Reading this Manager’s context…');
    f.quiet('Durably accepted; awaiting exact replay ACK.');f.quiet('Delivered (exact replay ACK). Unchanged draft cleared; original retained in the journal.');
    assert.match(f.status.textContent,/^Delivered \(exact replay ACK\)/);
    const entries=f.entries().map(n=>n.textContent);
    assert.equal(entries.length,3,'each one is in Status messages');assert.ok(entries.some(t=>t.includes('Durably accepted')));
    // An error is never quiet, even with the mark left on the node.
    f.status.dataset.toast='quiet';f.set('Host refused: busy · draft kept',true);assert.equal(f.recall.dataset.error,'true');
    delete f.status.dataset.toast;
    f.quiet('Accepted by the pane; waiting for exact native evidence (this operation only).');assert.equal(f.recall.dataset.error,'true');
    f.set('Settings re-checked: claude-opus-5-5 · thinking high');assert.equal(f.entries().length,6);assert.equal(f.popups(),0);
  }
});
// Each page's own remindThinking (app.js, m.js) against the real controller: the costly-thinking reminder (xhigh/max) is
// logged with the line it sits beneath, quiet or not, and never pops up.
test('the costly-thinking reminder is logged with its line on either page, and pops nothing',()=>{
  const app=fs.readFileSync(path.join(__dirname,'../static/app.js'),'utf8'),m=fs.readFileSync(path.join(__dirname,'../static/m.js'),'utf8');
  const pages={desktop:app.slice(app.indexOf('function remindThinking(level) {'),app.indexOf('function restoreRefineButton(')),
    phone:m.slice(m.indexOf('  function remindThinking(level) {'),m.indexOf('  // The passage Refine cleans'))};
  const reminders={max:'Reminder: you are currently set to max',xhigh:'Reminder: you are currently set to extra high'};
  for (const [page,fn] of Object.entries(pages)) {
    assert.match(fn,/thinkingReminder\(level\)/,page+': its remindThinking was read');
    const f=fixture(page==='phone'),entries=f.entries;
    const element=(tag,text,cls)=>{const n=f.doc.createElement(tag);n.textContent=text;n.className=cls;return n;};
    const ctx={opcRefineCore:{thinkingReminder:level=>reminders[level] || ''},$:()=>f.status,document:f.doc,element};
    vm.runInNewContext(__u13Reader+'\n'+fn,ctx);
    const remind=level=>{ctx.remindThinking(level);f.capture();};
    f.status.dataset.toast='quiet';f.set('Refined. Full original is in Last original. Sending…');remind('max');
    assert.equal(f.status.dataset.toast,'quiet');assert.match(f.status.textContent,/Sending….*Reminder: you are currently set to max$/);
    assert.match(entries().at(-1).textContent,/Refined\.[^]*Reminder: you are currently set to max/,page+': both in Status messages');
    f.status.dataset.toast='quiet';f.set('Durably accepted; awaiting exact replay ACK.');remind('xhigh');assert.match(entries().at(-1).textContent,/extra high/);
    const count=entries().length;remind('high');
    if(page==='phone') {
      assert.doesNotMatch(f.status.textContent,/Reminder:/,'a lower level removes the phone reminder');
      assert.equal(entries().length,count+1,'the cleared reminder is logged as the status line changed');
    } else assert.equal(entries().length,count,'high or lower adds nothing');
    delete f.status.dataset.toast;f.set('Host refused: busy · draft kept',true);remind('max');
    assert.match(f.status.textContent,/^Host refused.*Reminder: you are currently set to max$/);assert.match(entries().at(-1).textContent,/^.*Error · Host refused[^]*Reminder/);
    f.set('✨ refined ✓ · original kept with the draft · clipboard unavailable');remind('max');assert.match(entries().at(-1).textContent,/clipboard unavailable[^]*Reminder/);
    assert.equal(f.popups(),0,page+': the reminder pops nothing, beneath any line');
  }
});
test('the box’s Send cue: sending while held, delivered on the receipt for a moment, never ended by a timer while waiting',()=>{
  const f=fixture(),box=f.doc.createElement('textarea'),cue=f.api.sendCue(box,f.win),state=()=>box.dataset.sendState;
  cue.sending(false);assert.equal(state(),undefined);
  cue.sending(true);assert.equal(state(),'sending');f.tick(60000);cue.sending(true);assert.equal(state(),'sending','a long wait stays on its way');
  cue.delivered();assert.equal(state(),'delivered');
  cue.sending(true);assert.equal(state(),'delivered','the Send that lit it is still in its finally: it cannot repaint sending');
  cue.sending(false);assert.equal(state(),'delivered');f.tick(1999);assert.equal(state(),'delivered');f.tick(1);assert.equal(state(),undefined);
  cue.sending(true);assert.equal(state(),'sending','the next Send shows again');cue.sending(false);assert.equal(state(),undefined,'a refused or released Send just ends');
  cue.sending(true);cue.delivered();cue.sending(false);f.tick(500);cue.sending(true);assert.equal(state(),'sending','a new Send inside the cue takes the box at once');
  f.tick(5000);assert.equal(state(),'sending','and the old cue’s timer never ends it');
});

test('fitDraft: phone ignores scrollHeight, tablet preserves autosizing, maximize owns height and follow remains intact',()=>{
  const m=fs.readFileSync(path.join(__dirname,'../static/m.js'),'utf8');
  const start=m.indexOf('  function fitDraft() {'), end=m.indexOf('\n  function haltLine(',start);
  assert.ok(start>0&&end>start,'fitDraft source is present and bounded');
  const fn=m.slice(start,end);
  const box={style:{height:'900px'},scrollHeight:2000},scroll={scrollTop:12,scrollHeight:3000};let fits=0;
  const ctx={state:{follow:true,maximized:null},v2ConvCtrl:null,compactDraft:{matches:true},$:id=>id==='draft'?box:scroll,thumbStrip:{fit(){fits++;}}};
  vm.runInNewContext(__u13Reader+'\n'+fn+'\nfitDraft();',ctx);assert.equal(box.style.height,'');assert.equal(scroll.scrollTop,3000);assert.equal(fits,1);
  ctx.compactDraft.matches=false;ctx.state.follow=false;scroll.scrollTop=123;ctx.fitDraft();assert.equal(box.style.height,'2002px');assert.equal(scroll.scrollTop,123);
  ctx.state.maximized='draft';ctx.fitDraft();assert.equal(box.style.height,'');assert.equal(fits,2);
  assert.match(m,/matchMedia\('\(max-width: 499px\), \(max-height: 499px\)'\)/);
  assert.match(m,/compactDraft.addEventListener\('change',fitDraft\)/);
});
