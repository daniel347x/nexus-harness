// Focused, deterministic DOM/timer tests for the real toast controller; no browser, server or transport.
const {test}=require('node:test'),assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const source=fs.readFileSync(path.join(__dirname,'../static/status-toast.js'),'utf8');
function fixture(phone=true) {
  const observers=[],ids=new Map(),timers=new Map(),frames=[]; let now=0,serial=0;
  class Node {
    constructor(tag='div',text='') { this.tagName=tag;this._text=text;this.childNodes=[];this.dataset={};this.className='';this.attrs={};this.events={};this.hidden=false;
      this.style={setProperty(k,v){this[k]=v;}};this.rect={left:10,right:338,top:20,bottom:330,width:328,height:310};
      this.classList={contains:name=>this.className.split(/\s+/).includes(name)}; }
    set textContent(text){this._text=String(text);this.childNodes=[];if(text)this.append(new Node('#text',String(text)));}
    get textContent(){return this.childNodes.length?this.childNodes.map(n=>n.textContent).join(''):this._text;}
    append(...children){for(const child of children){if(child.parentNode)child.parentNode.childNodes=child.parentNode.childNodes.filter(n=>n!==child);this.childNodes.push(child);child.parentNode=this;}}
    setAttribute(k,v){this.attrs[k]=v;}
    addEventListener(k,fn){(this.events[k] ||= []).push(fn);}
    fire(k,event={}){for(const fn of this.events[k] || [])fn(event);}
    getBoundingClientRect(){return this.rect;}
    focus(){doc.activeElement=this;}
  }
  const make=id=>{const node=new Node();node.id=id;ids.set(id,node);return node;};
  const status=make(phone?'m-status':'status'),recall=make(phone?'m-status-history':'status-history'),originalParent=new Node(),body=new Node();
  originalParent.append(status);body.append(originalParent);
  const conv=make('m-conversation'),margin=make('m-draft-margin'),draft=make('m-draft');make('m-chat-view');make('m-composer');make('m-app');
  make('m-programs').hidden=true;make('m-programs-frame').rect={left:10,right:338,top:60,bottom:500,width:328,height:440};
  conv.rect={left:10,right:338,top:-400,bottom:330,width:328,height:730};
  margin.rect={left:346,right:390,top:8,bottom:360,width:44,height:352};
  const doc={body,activeElement:draft,getElementById:id=>ids.get(id)||null,createElement:tag=>new Node(tag),createTextNode:text=>new Node('#text',text),events:{},
    addEventListener(k,fn){(this.events[k] ||= []).push(fn);}};
  const win={innerWidth:390,innerHeight:844,visualViewport:{offsetTop:0,offsetLeft:0,height:450,width:390,addEventListener(){}},
    addEventListener(){},getComputedStyle:n=>n.computed || {paddingTop:'8px',paddingRight:'0px'},
    setTimeout(fn,ms){const id=++serial;timers.set(id,{fn,at:now+ms});return id;},clearTimeout(id){timers.delete(id);},
    requestAnimationFrame(fn){frames.push(fn);return frames.length;},
    MutationObserver:class {constructor(fn){this.fn=fn;observers.push(this);}observe(node){this.node=node;}},ResizeObserver:class {observe(){}}};
  doc.defaultView=win;
  const sandbox={document:doc};vm.runInNewContext(source,sandbox);
  const toast=body.childNodes.find(n=>n.className==='pane-toast'),log=body.childNodes.find(n=>n.className==='pane-status-log');
  const capture=()=>observers.find(o=>o.node===status).fn(),layout=()=>{observers.find(o=>o.node===body).fn();for(const fn of frames.splice(0))fn();};
  const set=(text,error=false)=>{status.textContent=text;status.dataset.error=String(error);capture();};
  // A page's routine progress note: m.js notice(…,quiet) / app.js status(…,quiet) mark the same node data-toast="quiet".
  const quiet=text=>{status.textContent=text;status.dataset.error='false';status.dataset.toast='quiet';capture();delete status.dataset.toast;};
  const tick=ms=>{now+=ms;for(const [id,t] of [...timers])if(t.at<=now){timers.delete(id);t.fn();}};
  return {doc,win,status,recall,toast,log,conv,margin,draft,set,quiet,tick,capture,layout,originalParent,timers,api:sandbox.opcStatusToast};
}

test('same status node and full text survive fading; identical polling notes do not renew or reopen it',()=>{
  const f=fixture();assert.equal(f.status.parentNode,f.toast);assert.equal(f.originalParent.childNodes.length,0);
  f.set('Delivered. Unchanged draft cleared; original retained.');assert.equal(f.toast.dataset.visible,'true');
  f.tick(2000);f.set(f.status.textContent);f.tick(1000);assert.equal(f.toast.dataset.visible,'false');
  assert.match(f.status.textContent,/original retained/);f.set(f.status.textContent);assert.equal(f.toast.dataset.visible,'false');
  assert.equal(f.log.childNodes[1].childNodes.length,1);
});
test('errors cancel an older expiry and stay until dismissed or replaced, not overwritten by a stale timer',()=>{
  const f=fixture();f.set('Refining…');f.tick(2500);f.set('Provider failed; draft kept.',true);f.tick(10000);
  assert.equal(f.toast.dataset.error,'true');assert.equal(f.toast.dataset.visible,'true');assert.equal(f.recall.dataset.error,'true');
  f.toast.childNodes[2].fire('click');assert.equal(f.toast.dataset.visible,'false');assert.match(f.status.textContent,/draft kept/);
  f.set('Provider failed; draft kept.',true);assert.equal(f.toast.dataset.visible,'false');
  f.set('Sent successfully');assert.equal(f.toast.dataset.error,'false');f.tick(3000);assert.equal(f.toast.dataset.visible,'false');
});
test('the full page-local safe-text log retains notes and appended thinking reminders without changing status authority',()=>{
  const f=fixture(false),long='<script>untrusted</script> '+ 'Full original retained. '.repeat(300);
  f.set(long);const warning=f.doc.createElement('span');warning.textContent='Reminder: you are currently set to max';f.status.append(warning);f.capture();
  const entries=f.log.childNodes[1];assert.equal(entries.childNodes.length,2);assert.ok(entries.textContent.includes(long));assert.match(entries.textContent,/Reminder:/);
  f.tick(3000);f.recall.fire('click',{detail:0});assert.equal(f.log.hidden,false);assert.equal(f.status.textContent,long+warning.textContent);
  f.log.childNodes[0].childNodes[1].fire('click');assert.equal(f.log.hidden,true);
});
test('phone toast uses only the visible panel (the conversation, or another view\'s panel); maximized draft badge lives in its non-editable margin',()=>{
  const f=fixture();f.set('Ready');assert.equal(f.toast.style['--toast-top'],'8px');assert.equal(f.toast.style['--toast-left'],'18px');
  assert.equal(f.toast.style['--toast-width'],'312px');assert.equal(f.toast.style.maxHeight,'318px');
  f.doc.body.dataset.maximized='draft';f.layout();assert.equal(f.toast.dataset.compact,'true');
  assert.equal(f.toast.style['--toast-width'],'34px');assert.equal(f.toast.style['--toast-left'],'351px');assert.equal(f.toast.childNodes[1].textContent,'i');
  f.set('Send failed',true);assert.equal(f.toast.childNodes[1].textContent,'!');
  // Another view: the composer sits under it, so its notes show over that view's visible panel (here Programs' frame).
  f.doc.body.dataset.maximized='';f.doc.getElementById('m-chat-view').hidden=true;f.doc.getElementById('m-programs').hidden=false;f.layout();
  assert.notEqual(f.toast.style.display,'none');assert.equal(f.toast.dataset.compact,'false');assert.equal(f.toast.style['--toast-top'],'68px');
  assert.equal(f.toast.style['--toast-left'],'18px');assert.equal(f.toast.style['--toast-width'],'312px');assert.equal(f.toast.style.maxHeight,'378px');
});
test('phone touch controls keep dictation focus; keyboard history activation has a focusable Close and restores it',()=>{
  const f=fixture();f.set('Reading context…');let prevented=false;
  f.toast.childNodes[1].fire('pointerdown',{preventDefault(){prevented=true;}});assert.equal(prevented,true);
  f.toast.childNodes[1].fire('click',{detail:1});assert.equal(f.doc.activeElement,f.draft);assert.equal(f.log.hidden,false);
  f.log.childNodes[0].childNodes[1].fire('click');
  f.recall.fire('click',{detail:0});assert.equal(f.doc.activeElement,f.log.childNodes[0].childNodes[1]);
  f.doc.events.keydown[0]({key:'Escape',preventDefault(){},stopImmediatePropagation(){}});
  assert.equal(f.log.hidden,true);assert.equal(f.doc.activeElement,f.draft);
});
test('safe-area placement reuses the shell top inset and excludes the margin right inset from the badge target',()=>{
  const f=fixture();f.doc.getElementById('m-app').computed={paddingTop:'47px'};
  f.set('Not under the notch');assert.equal(f.toast.style['--toast-top'],'47px');assert.equal(f.toast.style.maxHeight,'279px');
  f.margin.rect={left:302,right:390,top:8,bottom:360,width:88,height:352};f.margin.computed={paddingRight:'44px'};
  f.doc.body.dataset.maximized='draft';f.layout();assert.equal(f.toast.style['--toast-top'],'47px');
  assert.equal(f.toast.style['--toast-left'],'307px');assert.equal(f.toast.style['--toast-width'],'34px');
});
test('desktop .err is sticky and fading is presentation only, never a receipt/status subject clear',()=>{
  const f=fixture(false);f.status.className='status err';f.set('Uncertain Send; querying receipt.');f.tick(8000);
  assert.equal(f.toast.dataset.visible,'true');assert.equal(f.toast.dataset.error,'true');
  f.status.className='status ok';f.set('Delivered: exact replay ACK.');f.tick(3000);
  assert.equal(f.toast.dataset.visible,'false');assert.equal(f.status.className,'status ok');assert.equal(f.status.textContent,'Delivered: exact replay ACK.');
});
test('a quiet routine note is logged and stays in the status node but never toasts, on either page; errors still toast',()=>{
  for (const phone of [true,false]) {
    const f=fixture(phone);
    f.quiet('Reading this Manager’s context…');
    assert.equal(f.toast.dataset.visible,'false','a quiet progress note raises no toast');
    f.quiet('Durably accepted; awaiting exact replay ACK.');f.quiet('Delivered (exact replay ACK). Unchanged draft cleared; original retained in the journal.');
    assert.equal(f.toast.dataset.visible,'false');assert.match(f.status.textContent,/^Delivered \(exact replay ACK\)/);
    const entries=f.log.childNodes[1].childNodes.map(n=>n.textContent);
    assert.equal(entries.length,3,'each one is in Status messages');assert.ok(entries.some(t=>t.includes('Durably accepted')));
    // An error is never quiet, even with the mark left on the node.
    f.status.dataset.toast='quiet';f.set('Host refused: busy · draft kept',true);
    assert.equal(f.toast.dataset.visible,'true');assert.equal(f.toast.dataset.error,'true');assert.equal(f.recall.dataset.error,'true');
    delete f.status.dataset.toast;
    // A quiet note after it hides the toast (its text left the node) but leaves History red: the error is unread in the log.
    f.quiet('Accepted by the pane; waiting for exact native evidence (this operation only).');
    assert.equal(f.toast.dataset.visible,'false');assert.equal(f.recall.dataset.error,'true');
    // A plain note still toasts as before (the costly-thinking reminder beneath a quiet note: the next test).
    f.set('Settings re-checked: claude-opus-5-5 · thinking high');assert.equal(f.toast.dataset.visible,'true');f.tick(3000);
  }
});
// Each page's own remindThinking (app.js, m.js) against the real controller: the costly-thinking reminder (xhigh/max) goes the
// way of its line. Beneath a quiet Refined or Send note (every Refine and RA&S at Dan's max) it is logged with it and pops
// nothing; beneath an error or a caveat it is in that note's toast. Before, it cleared the quiet mark and always toasted.
test('the costly-thinking reminder: quiet beneath a quiet note, in the toast of an error or a caveat, on either page',()=>{
  const app=fs.readFileSync(path.join(__dirname,'../static/app.js'),'utf8'),m=fs.readFileSync(path.join(__dirname,'../static/m.js'),'utf8');
  const pages={desktop:app.slice(app.indexOf('function remindThinking(level) {'),app.indexOf('function restoreRefineButton(')),
    phone:m.slice(m.indexOf('  function remindThinking(level) {'),m.indexOf('  // The passage Refine cleans'))};
  const reminders={max:'Reminder: you are currently set to max',xhigh:'Reminder: you are currently set to extra high'};
  for (const [page,fn] of Object.entries(pages)) {
    assert.match(fn,/thinkingReminder\(level\)/,page+': its remindThinking was read');
    const f=fixture(page==='phone'),entries=()=>f.log.childNodes[1].childNodes;
    const element=(tag,text,cls)=>{const n=f.doc.createElement(tag);n.textContent=text;n.className=cls;return n;};
    const ctx={opcRefineCore:{thinkingReminder:level=>reminders[level] || ''},$:()=>f.status,document:f.doc,element};
    vm.runInNewContext(fn,ctx);
    const remind=level=>{ctx.remindThinking(level);f.capture();};
    f.status.dataset.toast='quiet';f.set('Refined. Full original is in Last original. Sending…');remind('max');
    assert.equal(f.toast.dataset.visible,'false',page+': beneath a quiet Refined note the reminder pops no toast');
    assert.equal(f.status.dataset.toast,'quiet');assert.match(f.status.textContent,/Sending….*Reminder: you are currently set to max$/);
    assert.match(entries().at(-1).textContent,/Refined\.[^]*Reminder: you are currently set to max/,page+': both in Status messages');
    f.status.dataset.toast='quiet';f.set('Durably accepted; awaiting exact replay ACK.');remind('xhigh');
    assert.equal(f.toast.dataset.visible,'false',page+': beneath a quiet Send note too');assert.match(entries().at(-1).textContent,/extra high/);
    const count=entries().length;remind('high');assert.equal(entries().length,count,'high or lower adds nothing');
    // Beneath an error: in that error's toast, sticky and red.
    delete f.status.dataset.toast;f.set('Host refused: busy · draft kept',true);remind('max');
    assert.equal(f.toast.dataset.visible,'true');assert.equal(f.toast.dataset.error,'true');
    assert.match(f.status.textContent,/^Host refused.*Reminder: you are currently set to max$/);f.tick(10000);assert.equal(f.toast.dataset.visible,'true');
    f.toast.childNodes[2].fire('click');
    // Beneath a caveat that toasts (not an error): in its toast as well.
    f.set('✨ refined ✓ · original kept with the draft · clipboard unavailable');remind('max');
    assert.equal(f.toast.dataset.visible,'true',page+': beneath a caveat the reminder shows in its toast');assert.equal(f.toast.dataset.error,'false');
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
  const fn=m.slice(m.indexOf('  function fitDraft() {'),m.indexOf('  function retainOriginal('));
  const box={style:{height:'900px'},scrollHeight:2000},scroll={scrollTop:12,scrollHeight:3000};let fits=0;
  const ctx={state:{follow:true,maximized:null},compactDraft:{matches:true},$:id=>id==='draft'?box:scroll,thumbStrip:{fit(){fits++;}}};
  vm.runInNewContext(fn+'\nfitDraft();',ctx);assert.equal(box.style.height,'');assert.equal(scroll.scrollTop,3000);assert.equal(fits,1);
  ctx.compactDraft.matches=false;ctx.state.follow=false;scroll.scrollTop=123;ctx.fitDraft();assert.equal(box.style.height,'2002px');assert.equal(scroll.scrollTop,123);
  ctx.state.maximized='draft';ctx.fitDraft();assert.equal(box.style.height,'');assert.equal(fits,2);
  assert.match(m,/matchMedia\('\(max-width: 499px\), \(max-height: 499px\)'\)/);
  assert.match(m,/compactDraft.addEventListener\('change',fitDraft\)/);
});
