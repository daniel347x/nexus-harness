'use strict';

// @beacon[
//   id=opc-pane@statusToast,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=The phone and desktop status node with no pop-up at all (Dan, 2026-11-18: no toast, no fading note, no badge, nothing over the page). The page's existing status node moves into a hidden holder and every note, quiet or not, is logged in the page-local Status messages (header Status on the desktop, ⋯ → Status messages on the phone). An error marks History red, and on the phone the ⋯ that holds it, until Status messages is opened: the one signal, covering nothing. The pages' data-toast="quiet" mark changes nothing here any more; the text box shows a Send's state (sendCue). Existing status text/classes/subjects and receipt logic are untouched.,
// ]
function createStatusToast(node, doc = document) {
  const win=doc.defaultView, phone=node.id === 'm-status', recall=doc.getElementById(phone ? 'm-status-history' : 'status-history');
  // On the phone Status messages sits inside ⋯: the ⋯ button wears the same red mark, so an error shows with the menu shut.
  const marks=[recall, phone ? doc.getElementById('m-more') : null].filter(Boolean);
  const make=(tag,cls,text)=>{const n=doc.createElement(tag); if (cls) n.className=cls; if (text) n.textContent=text; return n;};
  const holder=make('aside','pane-status-holder');
  const log=make('section','pane-status-log'), head=make('header'), close=make('button','','Close'), entries=make('div','pane-status-entries');
  close.type='button'; holder.hidden=true;
  log.hidden=true; log.setAttribute('role','dialog'); log.setAttribute('aria-label','Status messages');
  head.append(make('strong','','Status messages · this page'),close); log.append(head,entries);
  // Move the SAME node out of the page's layout: notice()/status()/resolveStatus() and their exact text still belong to the page.
  holder.append(node); doc.body.append(holder,log);
  let last='', frame=0, priorFocus=null, movedFocus=false;
  const mark=on=>{for (const n of marks) n.dataset.error=String(on);};
  // The log covers the visible screen (keyboard up or not) only while it is open.
  function position() {
    frame=0; if (log.hidden) return;
    log.style.setProperty('--status-screen-top',(win.visualViewport?.offsetTop || 0)+'px');
    log.style.setProperty('--status-screen-height',(win.visualViewport?.height || win.innerHeight)+'px');
  }
  const schedule=()=>{if (!frame) frame=win.requestAnimationFrame(position);};
  function capture() {
    const text=[...node.childNodes].map(n=>n.textContent).join('\n'), failed=node.dataset.error === 'true' || node.classList.contains('err');
    const signature=JSON.stringify([text,failed]); if (signature === last) return;
    last=signature; if (!text.trim()) return;
    const entry=make('div','pane-status-entry'), time=make('time','',new Date().toLocaleTimeString());
    entry.dataset.error=String(failed); time.dateTime=new Date().toISOString();
    entry.append(time,doc.createTextNode((failed ? 'Error · ' : '')+text)); entries.append(entry);
    // Unread until Status messages is opened: a later note, quiet or not, never clears it.
    if (failed) mark(true);
    if (!log.hidden) entries.scrollTop=entries.scrollHeight;
  }
  function showLog(event) {
    priorFocus=doc.activeElement; log.hidden=false; position(); entries.scrollTop=entries.scrollHeight; mark(false);
    // Deliberate keyboard activation gets a focusable way back; a phone tap must not discard dictation focus/range.
    movedFocus=!phone || event?.detail === 0;
    if (movedFocus) close.focus({preventScroll:true});
  }
  function closeLog() {
    if (log.hidden) return;
    log.hidden=true; if (movedFocus) priorFocus?.focus?.({preventScroll:true});
  }
  recall?.addEventListener('click',showLog); close.addEventListener('click',closeLog);
  // Never blur the dictation box as the log is opened or closed; normal keyboard activation still works.
  for (const control of [close,recall].filter(Boolean)) control.addEventListener('pointerdown',e=>e.preventDefault());
  doc.addEventListener('keydown',e=>{if (e.key === 'Escape' && !log.hidden) { e.preventDefault(); e.stopImmediatePropagation(); closeLog(); }},true);
  new win.MutationObserver(capture).observe(node,{childList:true,subtree:true,characterData:true,attributes:true,attributeFilter:['class','data-error']});
  win.addEventListener('resize',schedule); win.visualViewport?.addEventListener('resize',schedule); win.visualViewport?.addEventListener('scroll',schedule);
  capture();
  return {showLog,closeLog};
}

// How long the box's delivered cue stays (about the draft chip's ✓).
const SEND_DONE_MS=2000;
// @beacon[
//   id=opc-pane@sendCue,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=The text box's own Send state, shown on the box in place of the routine Send toasts (phone and desktop): data-send-state="sending" while the page's Send to the selected Manager is in flight or awaits its acknowledgement (the page repaints it from its own Send hold), "delivered" for SEND_DONE_MS once a receipt handler observes the Send delivered or queued for a busy Manager, then nothing; a timer only ever ends the delivered cue, never the waiting. The Send that lit "delivered" cannot repaint it as sending; its hold dropping re-arms the cue for the next Send. The look is status-toast.css: a background layer inside the border, never the draft ring or its refining pulse.,
// ]
function createSendCue(box, win=box.ownerDocument?.defaultView || globalThis) {
  let shown='', timer=0, settled=false;
  const paint=value=>{ shown=value; if (value) box.dataset.sendState=value; else delete box.dataset.sendState; };
  return {
    sending(on) {
      if (!on) { settled=false; if (shown === 'sending') paint(''); return; }
      if (settled || shown === 'sending') return;
      win.clearTimeout(timer); timer=0; paint('sending');
    },
    delivered() {
      win.clearTimeout(timer); settled=true; paint('delivered');
      timer=win.setTimeout(()=>{ timer=0; if (shown === 'delivered') paint(''); },SEND_DONE_MS);
    },
    state: ()=>shown,
  };
}

// @beacon[
//   id=opc-pane@confirmHeldSend,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Presentation-only held-Send explanation shared by desktop and phone: exact identity, plain-language unconfirmed-delivery reason plus receipt detail, local-release consequences, then Dan's I checked disposition or Keep waiting. Native modal focus/Escape and thumb-sized buttons; no timer, transport, receipt mutation or ordinary-Send confirmation.,
// ]
function confirmHeldSend({identity,reason}, doc=document) {
  const dialog=doc.createElement('dialog'); dialog.className='pane-held-send-dialog';
  const title=doc.createElement('h2'), who=doc.createElement('p'), why=doc.createElement('p'), consequence=doc.createElement('p'), actions=doc.createElement('div');
  title.id='pane-held-send-title'; title.textContent='Release held Send?';
  who.textContent=identity; why.textContent='Why it is held: delivery of this exact message is not yet confirmed. '+reason;
  consequence.id='pane-held-send-consequence';
  consequence.textContent='Check the conversation to see whether this message arrived. Release removes only this browser’s hold: it does not cancel host work or resend this message. The exact original and any receipts stay retained. Your next deliberate Send is a new message.';
  const keep=doc.createElement('button'), release=doc.createElement('button');
  keep.type=release.type='button'; keep.textContent='Keep waiting'; release.textContent='I checked — release it';
  keep.onclick=()=>dialog.close(''); release.onclick=()=>dialog.close('release');
  actions.append(keep,release); dialog.append(title,who,why,consequence,actions);
  dialog.setAttribute('aria-labelledby',title.id); dialog.setAttribute('aria-describedby',consequence.id);
  return new Promise(resolve=>{
    dialog.addEventListener('close',()=>{ const checked=dialog.returnValue === 'release'; dialog.remove(); resolve(checked); },{once:true});
    // Send shortcuts belong to this dialog while it is open, never to the draft underneath it.
    dialog.addEventListener('keydown',event=>event.stopPropagation());
    doc.body.append(dialog); dialog.showModal(); keep.focus({preventScroll:true});
  });
}

globalThis.opcStatusToast={create:createStatusToast,sendCue:createSendCue,confirmHeldSend};
const paneStatus=document.getElementById('m-status') || document.getElementById('status');
if (paneStatus) createStatusToast(paneStatus);
