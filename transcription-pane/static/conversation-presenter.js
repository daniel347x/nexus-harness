/* The one conversation row presenter (U25 C5): keyed mount, upsert, paint and dispose of a row view, and the
   reply's end room. Device work and desktop state arrive only through the factory's host, item facade, Reply opener
   and rounds adapters; the module reads no geometry and moves no focus. */
(function (root) {
  'use strict';
  // The server's semantic-kind vocabulary (app_metadata.semantic_kinds), read at call time; this file keeps no copy of it.
  const meta = () => (typeof globalThis.opcAppMetadata?.get === 'function' ? globalThis.opcAppMetadata.get() : globalThis.opcAppMetadata);
  const semanticKinds = () => meta().semantic_kinds;
  const RAIL_SLOTS = Object.freeze(['reply','speak','read','note','star','more']);
  function emptySlots(){return Object.freeze(Object.fromEntries(RAIL_SLOTS.map(name=>{const slot=element('span',undefined,'opc-rail-slot opc-rail-empty');slot.setAttribute('aria-hidden','true');return [name,slot];})));}
  function railOf(controls,empty){const rail=element('span',undefined,'opc-rail');RAIL_SLOTS.forEach((name,i)=>{const control=controls[i];if(control)control.classList.add('opc-rail-slot');rail.append(control || empty[name]);});return rail;}
  function setSlot(rail,empty,name,control){const have=rail?.children[RAIL_SLOTS.indexOf(name)],want=control || empty?.[name];if(have && want && have!==want)have.replaceWith(want);}
  const projectEvent = (...a) => globalThis.opcConversationRow.projectEvent(...a);
  const CALL_STATUS = Object.freeze({'not-final-fragment':'streaming (not-final fragment)',streaming:'streaming',stored:'stored',error:'error','pending-or-missing':'pending-or-missing',ambiguous:'ambiguous'});
  const ref = value => typeof value === 'string' && /^[A-Za-z0-9_-]{1,256}$/.test(value);
  const shortModel=model=>typeof model==='string' && model?model.split('/').at(-1):null;
    function modelName(id) {
      if(typeof id!=='string' || !id)return null;
      const cap=s=>s.charAt(0).toUpperCase()+s.slice(1);
      let m=/^claude-([a-z]+)-(\d+)(?:-(\d{1,2}))?(?:-\d{8})?$/.exec(id);
      if(m)return cap(m[1])+' '+m[2]+(m[3]!==undefined?'.'+m[3]:'');
      m=/^claude-(\d+)(?:-(\d{1,2}))?-([a-z]+)(?:-\d{8})?$/.exec(id);
      return m?cap(m[3])+' '+m[1]+(m[2]!==undefined?'.'+m[2]:''):id;
    }
  function text(node,value) {if(node.textContent!==value)node.textContent=value;}
    function pressable(node,action) {
      node.setAttribute('role','button');node.setAttribute('tabindex','0');
      node.onclick=event=>{event?.stopPropagation?.();action();};
      node.onkeydown=event=>{if(event.key==='Enter'||event.key===' '){event.preventDefault?.();event.stopPropagation?.();action();}};
    }
    function clock(seconds) {
      if(typeof seconds!=='number' || !Number.isFinite(seconds) || seconds<=0)return '';
      const d=new Date(seconds*1000),hms=d.toTimeString().slice(0,8);
      return d.toDateString()===new Date(Date.now()).toDateString()?hms:d.toLocaleDateString('en-US',{month:'short',day:'numeric'})+' '+hms.slice(0,5);
    }
    function fullTime(seconds,{timeOnly=false,timeZone}={}) {
      if(typeof seconds!=='number' || !Number.isFinite(seconds) || seconds<=0)return '';
      try {
        const parts={};for(const p of new Intl.DateTimeFormat('en-US',{weekday:'short',month:'short',day:'numeric',year:'numeric',hour:'numeric',minute:'2-digit',hour12:true,timeZoneName:'short',...(timeZone?{timeZone}:{})}).formatToParts(new Date(seconds*1000)))parts[p.type]=p.value;
        const day=Number(parts.day),suffix=day%100>=11&&day%100<=13?'th':['th','st','nd','rd'][day%10]||'th';
        const zone=String(parts.timeZoneName || '').replace(/^([ECMP])[SD]T$/,'$1T');
        const time=parts.hour+':'+parts.minute+' '+String(parts.dayPeriod || '').toUpperCase()+(zone?' '+zone:'');
        return timeOnly?time:`${parts.weekday}, ${parts.month} ${day}${suffix}, ${parts.year} ${time}`;
      } catch(_) {return clock(seconds);}
    }
  const warnings = new Set();
  function warn(field) { if(!warnings.has(field)){warnings.add(field);globalThis.console?.warn?.('History display metadata unavailable: '+field);} }
  function listField(value,field) {if(value==null)return [];if(Array.isArray(value))return value;warn(field);return [];}
  function count(value,field) {if(value==null)return null;if(Number.isSafeInteger(value)&&value>=0)return value;warn(field);return null;}
  function callStatus(value) {if(Object.hasOwn(CALL_STATUS,value))return CALL_STATUS[value];warn('call status');return 'unknown';}
  function element(tag, text, cls) { const node = document.createElement(tag); if (text !== undefined) node.textContent=text; if(cls)node.className=cls; return node; }
  // Q2 call-view protection (U25 §6/§14): the host's selected(node) rule (sessions.js 5897-5902), scoped to one node; no layout read.
  function within(node,child){for(let at=child;at;at=at.parentNode)if(at===node)return true;return false;}
  function holdsSelection(node){
    const selection=node?.ownerDocument?.getSelection?.();if(!node || !selection || selection.isCollapsed || !selection.rangeCount)return false;
    if(within(node,selection.anchorNode)||within(node,selection.focusNode))return true;
    for(let i=0;i<selection.rangeCount;i++)try{if(selection.getRangeAt(i).intersectsNode(node))return true;}catch(_){/* detached range */}
    return false;
  }
  function holdsFocus(node){return !!node && within(node,node.ownerDocument?.activeElement);}
  function speakable(event) {return typeof event?.uuid==='string' && /^[A-Za-z0-9_.:-]{1,200}$/.test(event.uuid) && !!globalThis.opcReadAloud;}
  function replyView(){try{return globalThis.parent!==globalThis && globalThis.parent?.opcReply?.open?globalThis.parent.opcReply:null;}catch(_){return null;}}
    function paintReply(row){if(!row.reply)return;const on=!!row.starData,waiting=String(on && !!replyView()?.waiting(row.starData.key));
      const end=on && row.speakEvent?.kind==='assistant',was=row.replyEnd?!row.replyEnd.hidden:false;
      row.reply.hidden=!on;row.reply.dataset.waiting=waiting;
      if(row.replyEnd){row.replyEnd.hidden=!end;if(row.replyEnd.dataset.waiting!==waiting)row.replyEnd.dataset.waiting=waiting;}
      // The room moves only when this control's own visibility changed (or a re-render replaced it), never on every poll.
      if(row.replyEnd && (was!==end || !row.readRoom?.isConnected))placeReadEnd(row);}
  function paintCallReply(call){if(!call.reply)return;const on=!!call.star?.key;call.reply.hidden=!on;call.reply.dataset.waiting=String(on && !!replyView()?.waiting(call.star.key));}
    function turnModel(event,oc) {
      if(oc) {
        if(event?.kind!=='assistant')return null;
        const model=typeof event.model==='string' && event.model?event.model:null,variant=typeof event.effort==='string' && event.effort?event.effort:null;
        if(!model && !variant)return null;
        return {text:'('+(model?shortModel(model):'model not recorded')+(variant?' · '+variant:'')+')',
          title:'Recorded on this OpenCode block: '+(model || 'model not recorded')+(variant?' · variant '+variant:' · no variant recorded')+(typeof event.agent==='string' && event.agent?' · agent '+event.agent:'')};
      }
      const name=event?.kind==='assistant'?modelName(event.model):null;if(!name)return null;
      const level=typeof event.effort==='string' && event.effort?event.effort:null;
      return {text:'('+name+(level?' · '+level:'')+')',
        title:'Recorded on this message: '+event.model+(level?' · thinking '+level:' · no thinking level recorded for it')};
    }
    function resultMarker(event,oc) {
      const receipt=event.receipt || {},parts=[receipt.origin?.kind==='task-notification'?'Background result':'End of turn'];
      const outcome=typeof receipt.subtype==='string'&&receipt.subtype?receipt.subtype:receipt.is_error===true?'error':receipt.is_error===false?'completed':'outcome unknown';
      parts.push(outcome);
      if(receipt.is_error===true && outcome!=='error')parts.push('error receipt');
      if(typeof receipt.total_cost_usd==='number'&&Number.isFinite(receipt.total_cost_usd)&&receipt.total_cost_usd>=0)
        parts.push('list-price estimate $'+receipt.total_cost_usd.toFixed(4)+' (not billed spend)');
      else if(oc)parts.push('cost —');
      const usage=[];
      for(const [key,label]of [['input_tokens','input'],['output_tokens','output'],['reasoning_tokens','reasoning'],['cache_read_input_tokens','cache read'],['cache_creation_input_tokens','cache write']]) {
        const n=receipt.usage?.[key];if(Number.isSafeInteger(n)&&n>=0)usage.push(label+' '+n.toLocaleString('en-US'));else if(oc)usage.push(label+' —');
      }
      if(usage.length)parts.push((oc?'tokens (last step): ':'tokens: ')+usage.join(', '));
      if(Array.isArray(receipt.permission_denials))parts.push('permission denials '+receipt.permission_denials.length);
      else if(Number.isSafeInteger(receipt.permission_denials_count)&&receipt.permission_denials_count>=0)parts.push('permission denials '+receipt.permission_denials_count);
      return parts.join(' · ');
    }
    function warnThinking(event) {
      const blocks=listField(event.thinking,'thinking');
      for(const b of blocks)if(!['stored','omitted','redacted','body-limit'].includes(b.availability) || typeof b.streaming!=='boolean' ||
        (b.availability==='stored'&&typeof b.text!=='string'))warn('thinking display metadata');
    }
    function flag(row,event,ctx) {
      if(!row.flag){const summary=element('summary');summary.append(element('span','⚑','flag-mark'),element('span'));row.flag=element('details',undefined,'event-flag');row.flag.append(summary,element('dl'));row.node.append(row.flag);}
      // A server-typed task object (description, summary, task_id, status) says what a task row is; its words are never
      // re-read as key: value prose. The OpenCode shape is a task only while the server still declares that kind.
      const oc=ctx.backend==='opencode',task=event.kind==='task'&&event.task&&typeof event.task==='object'?event.task:null,
        ocTask=oc && event.kind==='task' && semanticKinds().includes('task');
      const kind=ocTask?(task?.description || task?.summary || task?.task_id || 'OpenCode · '+(event.originKind || 'task'))+(task?.status?' · '+task.status:'')
        : oc && event.kind==='user'?'user message · no text recorded'
        : event.kind==='task'?'task · '+(task?.description || task?.summary || task?.task_id || 'native task')+(task?.status?' · '+task.status:'')
        : event.kind==='user'?(event.isMeta===true?'meta message':typeof event.originKind==='string'&&event.originKind?event.originKind.replace(/[-_]/g,' '):
        event.toolResults>0?'tool result record':'user record without prose'):String(event.kind)+(event.status&&!['metadata','stored'].includes(event.status)?' · '+event.status:'');
      text(row.flag.children[0].children[1],(event.kind==='task'?'':'event · ')+kind+(fullTime(event.time)?' · '+fullTime(event.time):''));
      const list=document.createDocumentFragment();
      for(const [name,value] of [['kind',event.kind],['status',event.status],['time',fullTime(event.time)],['uuid',event.uuid],['scope',event.scope],['tool results',oc?null:event.toolResults],
        ['detail',event.kind==='task'?event.text:null],['task id',task?.task_id],['task status',task?.status],['model',oc?event.model:null],['agent',oc?event.agent:null],
        ['meta',event.isMeta],['origin',event.originKind],['text bytes',event.textBytes],['replays',event.replays],['provenance',event.provenance]]) {
        if(value===undefined || value===null || value==='' || value===false || (name==='replays'&&value===0))continue;
        list.append(element('dt',name),element('dd',String(value)));
      }
      row.flag.children[1].replaceChildren(list);
    }
    function placeReadEnd(row) {
      const room=row.readRoom;if(!room)return;
      const readOn=!!row.readEnd && !row.readEnd.hidden,replyOn=!!row.replyEnd&&!row.replyEnd.hidden;
      if(!readOn && !replyOn){if(room.parentNode)room.remove();return;}
      if(room.dataset.read!==String(readOn))room.dataset.read=String(readOn);
      if(room.dataset.reply!==String(replyOn))room.dataset.reply=String(replyOn);
      const host=readEndHost(row.prose),at=host || row.prose,block=!host;
      if(room.classList.contains('event-read-block')!==block)room.classList.toggle('event-read-block',block);
      if(at.lastChild!==room)at.append(room);
    }
    // Where the reply's last line of text ends: down the last children (blank text and the room itself skipped), the block
    // whose last content is inline (the prose itself for plain text); null when a code block, table, board or rule ends it.
    function readEndHost(prose) {
      for(let host=prose;;) {
        let last=host.lastChild;
        while(last && (last.nodeType===3?!last.data.trim():last.nodeType!==1 || last.classList.contains('event-read-room')))last=last.previousSibling;
        if(!last)return host===prose?null:host;
        if(last.nodeType===3 || /^(A|B|BR|CODE|DEL|EM|I|S|SPAN|STRONG)$/.test(last.tagName))return host;
        if(/^(P|H[1-6])$/.test(last.tagName))return last;
        if(!/^(UL|OL|LI|BLOCKQUOTE)$/.test(last.tagName))return null;
        host=last;
      }
    }
  // @beacon[
  //   id=opc-conversation@conversationPresenter,
  //   slice_labels=opc-conversation,opc-pane,opc-app-surface,
  //   kind=ast,
   //   comment=The one keyed conversation-row painter for the desktop viewer and phone Programs (phone Chat joins at U30): createConversationPresenter takes host, itemActions, replyOpener and rounds and returns mountRow, upsertRow, paintRow and disposeView. Final user Desk messages use the shared compact ruling links; stored words and source Copy stay unchanged. Every head keeps its fixed six-slot rail. While selected, only the held words thinking call preview and focused leaving call wait; facts and controls follow current records. It reads no geometry and moves no focus.,
  // ]
  function createConversationPresenter({host, itemActions, replyOpener, rounds}) {
    const views = new Map();
    const disposed = new WeakSet();
    let replyWatch = null;
    // @beacon[
    //   id=opc-pane@messageCopyButtons,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Copy buttons on each rendered code block, copying its text; a message's own Markdown source is Copy text in its ⋯, and the head has no ⧉.,
    // ]
    function codeCopies(prose) {
      for(const pre of prose.querySelectorAll?.('pre') || []) {
        if(pre.parentNode?.classList?.contains('code-wrap'))continue;
        const wrap=element('div',undefined,'code-wrap'),button=element('span','⧉','code-copy');
        button.title='Copy this code block';button.setAttribute('aria-label','Copy code block');
        pressable(button,()=>host.clipboard.copy(button,pre.textContent));
        pre.replaceWith(wrap);wrap.append(pre,button);
      }
    }
    // Row Read Aloud reads the CURRENT exact row source (host.reader.rowSource; Q2), never held DOM; no source, no speech.
    async function speakCurrent(row){let text=null;try{text=await host.reader.rowSource(row);}catch(_){text=null;}if(typeof text==='string' && !disposed.has(row))host.reader.speak(row,'text',text);}
    function paintReadSlot(row) {
      if(!row || disposed.has(row))return;
      const entry=rounds.readOf(row);
      // Presentation only, from the same marks the controls already use. Never invent a read state for a non-Manager.
      if(typeof entry?.read==='boolean') {
        const value=String(entry.read);if(row.node.dataset.messageRead!==value)row.node.dataset.messageRead=value;
      } else delete row.node.dataset.messageRead;
      row.node.toggleAttribute('data-message-starred',row.speakEvent?.kind==='assistant' && row.speakEvent.isMeta!==true &&
        !!row.copySource && !!row.starData && itemActions?.isStarred?.(row.starData.key)===true);
      const dot=row.read;if(!dot)return;
      const on=!!entry,before=row.readOn;
      const title=entry?.read?'Read: click to mark this round unread':'Unread: click to mark this round read';
      for(const each of row.readEnd?[dot,row.readEnd]:[dot]) {
        if(each.hidden===on)each.hidden=!on;if(!on)continue;
        text(each,entry.read?'○':'●');each.dataset.read=String(entry.read);each.setAttribute('aria-pressed',String(entry.read));
        if(each.title!==title){each.title=title;each.setAttribute('aria-label',title);}
      }
      setSlot(row.railNode,row.empty,'read',on && row.star?dot:null);
      row.readOn=on;
      // The room moves only when this circle's own state changed (or a re-render replaced it), never on every recount.
      if(before!==on || !row.readRoom?.isConnected)placeReadEnd(row);
    }
    function paintRow(row,event,epoch) {
      if(disposed.has(row))return;
      const ctx=host.context();
      warnThinking(event);
      // Q2, the one held-row rule: `event` is the PAINTED payload (record.rendered); `cur` is the CURRENT model event.
      // Head, rail states, note line, tool bars and facts follow `cur`; body visibility and prose/thinking DOM follow `event`.
      const cur=row.record?.event ?? event,curEpoch=row.record?.deferred?.epoch ?? epoch;
      const f=projectEvent(event,ctx.descriptor),cf=cur===event?f:projectEvent(cur,ctx.descriptor);
      // A held repaint: adoptFacts paints the model's record.rendered (event) while record.event (cur) is newer; only then do call views Dan is using keep their painted DOM.
      const held=cur!==event;
      const node=row.node,oc=ctx.backend==='opencode',hist=ctx.archived;
      // A readable time where the UUID used to be; the UUID stays on hover only.
      const when=fullTime(cur.time),odd=cur.status && !['stored','metadata'].includes(cur.status)?cur.status:'';
      text(row.meta,[when || 'time unknown',odd].filter(Boolean).join(' · '));
      row.meta.title=(when?'Recorded '+new Date(cur.time*1000).toLocaleString('en-US')+'\n':'')+'Record UUID '+(cur.uuid || cur.recordRef);
      row.turnModel=turnModel(cur,oc);if(row.model)row.model.title=row.turnModel?.title || ''; // shown by classify on Claude blocks
      const result=event.kind==='result';node.classList.toggle('end-of-turn',result);
      if(result) {
        // Native result.result repeats the final answer. Keep its raw receipt in
        // the backend, but never mount it as a second reply in the conversation.
        text(row.prose,'');row.prose.remove();
        if(!row.result){row.result=element('div',undefined,'result-marker');node.append(row.result);}
        text(row.result,resultMarker(event,oc));
      } else {
        if(row.result){row.result.remove();row.result=null;}
        if(row.prose.parentNode!==node)node.append(row.prose);
        const source=typeof event.text==='string'?event.text:`Stored body unavailable · ${event.status} · ${event.bodyBytes ?? event.textBytes ?? 'unknown'} bytes`;
        // Display-only Markdown on final genuine prose. Thinking and tool bodies
        // retain their separate safe-text/inspector paths; partial replies stay text.
        // OpenCode's labelled meta rows (an unknown part, a malformed tool) keep their recorded text as plain text.
        const markdown=f.display.markdown;
        if(globalThis.opcMessageMarkdown)opcMessageMarkdown.render(row.prose,source,markdown,{desk:event.kind==='user' && event.partial!==true && event.isMeta!==true});
        else text(row.prose,source); // complete safe text if a local asset fails to load
        codeCopies(row.prose);
      }
      // The block's copy button copies the message alone, as its own Markdown source:
      // never thinking, tool input or output (those live in their own blocks/inspector).
      row.copySource=f.display.copy?event.text:null;
      if(row.direct)row.direct.hidden=row.copySource===null;
      // Read aloud the current message once it is final (current facts; the click reads host.reader.rowSource).
      const copyNow=cf.display.copy?cur.text:null;
      row.speak.hidden=copyNow===null || cur.partial===true || !speakable(cur);
      // ☆ the row's own server-stamped star (none while it streams, on a receipt, a flag or thinking alone): repainted
      // here because a row gains its star, and fresh refs, in place.
      row.starData=!result && cur.star?cur.star:null;if(row.star)itemActions?.paint?.(row.star,row.starData);
      if(row.more)itemActions?.paint?.(row.more,row.starData);
      if(row.note)itemActions?.paintNote?.(row.note);
      if(row.addNote)itemActions?.paintNote?.(row.addNote);
      paintReply(row);
      const thinking=[];
      for(const b of result?[]:listField(event.thinking,'thinking')) {
        let block=row.thinking.find(x=>x.blockIndex===b.blockIndex);
        if(!block) {
          const details=element('details',undefined,'event-thinking'),summary=element('summary'),body=element('pre',undefined,'thinking-text');
          // OpenCode stores the reasoning itself, not a generated summary.
          const note=element('span',undefined,'thinking-note');summary.append(element('span',oc?'Thinking':'Thinking summary','thinking-name'),note);
          // 🔊 reads this thinking aloud; its press never opens or closes the disclosure.
          const speak=element('span','🔊','thinking-speak');speak.title='Read this thinking aloud (rewritten for listening)';
          speak.setAttribute('role','button');speak.setAttribute('tabindex','0');speak.setAttribute('aria-label','Read thinking aloud');summary.append(speak);
          host.reader.speakWarn(speak);
          // An empty disclosure has nothing to open: keep it a quiet one-line marker.
          summary.onclick=e=>{if(details.classList.contains('thinking-empty'))e?.preventDefault?.();};
          details.open=host.disclosure.thinkingOpen(b);details.append(summary,body);block={node:details,summary,note,body,speak,blockIndex:b.blockIndex};
          const say=e=>{e?.preventDefault?.();e?.stopPropagation?.();host.reader.speak(row,'thinking:'+block.blockIndex,block.text);};
          speak.onclick=say;speak.onkeydown=e=>{if(e.key==='Enter'||e.key===' ')say(e);};
        }
        // Absent or not-yet-arrived thinking is a small dim parenthetical, never an alarm.
        const stored=b.availability==='stored'&&typeof b.text==='string',hasText=stored&&b.text.length>0;
        const notes={omitted:'(omitted)',redacted:'(redacted)','body-limit':'(too large to show · body-limit)'};
        text(block.note,stored?(b.streaming?(hasText?'(streaming)':'(loading)'):(hasText?'':'(empty)')):(notes[b.availability] || '(availability unknown)'));
        text(block.body,hasText?b.text:stored || notes[b.availability]?'':'Summary availability unknown.');
        block.event=event;block.text=hasText?b.text:'';block.speak.hidden=!hasText || b.streaming===true || !speakable(event);
        block.node.classList.toggle('thinking-empty',!hasText && (stored || !!notes[b.availability]));
        thinking.push(block);
      }
      for(const block of row.thinking)if(!thinking.includes(block))block.node.remove();
      // Insert only new blocks. Mounted disclosures, including their open state and
      // selected text, survive streamed and final replacements under the same key.
      for(let i=0;i<thinking.length;i++)if(thinking[i].node.parentNode!==node) {
        const next=thinking.slice(i+1).find(b=>b.node.parentNode===node)?.node || row.prose;
        if(node.insertBefore)node.insertBefore(thinking[i].node,next);else node.append(thinking[i].node);
      }
      row.thinking=thinking;
      const calls=[];
      for(const c of cur.calls || []) {
        if(!ref(c.callRef) || !Number.isSafeInteger(c.block))throw new Error('invalid call witness');
        const key=JSON.stringify([ctx.sessionRef,ctx.scopeRef,curEpoch,cur.recordRef,c.block,c.id,c.callRef]);
        let call=row.calls.find(x=>x.id===c.id && x.block===c.block);
        if(!call){
          const button=element('button',undefined,'tool-bar');button.type='button';
          // How long it took (or its elapsed time while it runs), then its stored input and output sizes.
          const sizes=element('span',undefined,'tool-sizes');
          const time=element('span',undefined,'tool-time');
          sizes.append(time,element('span',undefined,'tool-size'),element('span',undefined,'tool-size'));
          button.append(element('span',undefined,'tool-title'),element('span',undefined,'tool-preview'),sizes);
          const made={node:button,time,star:null};call=made;
          // ☆ beside the bar, never inside it: the whole bar is the Inspect target, so bar and ☆ share one line
          // (call.line); without item-stars.js the bar stands alone, as it always did.
          // 📝 between the bar and its ☆ while the call is starred with no note yet (item-stars.js noteButton); before them ↩, a reply to this
          // call (reply.js, in the editor page around this frame), on hover as the ☆ is, gold while it has a reply waiting, no star needed (paintCallReply).
          const starNode=itemActions?.button?.(()=>made.star,'opc-star tool-star');
          const noteHint=()=>({kind:'call',tool:made.name,status:made.status,time:made.startMs?made.startMs/1000:row.speakEvent?.time ?? null,excerpt:button.children[1]?.textContent || ''});
          if(starNode){made.starNode=starNode;made.addNote=itemActions?.noteButton?.(()=>made.star,noteHint,'opc-item-note-add tool-note-add') || null;
            made.reply=replyView()?element('span','↩','tool-reply'):null;
            // ↩ to this call: the bar line's ↩ and its ⋯'s ↩ Reply, one handler.
            const replyToCall=()=>{if(made.star)replyView()?.open({star:made.star,archived:ctx.archived,who:'call',tool:made.name || '',speaker:row.role.textContent,
              time:made.startMs?made.startMs/1000:row.speakEvent?.time ?? null,title:ctx.title || '',text:'',excerpt:button.children[1]?.textContent || ''});};
            if(made.reply){made.reply.title='Reply to this tool call: say what you are answering, and the Manager gets it with a summary of this call';made.reply.setAttribute('aria-label','Reply to this tool call');
              made.reply.hidden=true;pressable(made.reply,replyToCall);}
            // ⋯ this call's actions (item-stars.js itemMenu: the ★ list's own menu), after its ☆ at the line's right end, on hover as the ☆.
            made.more=itemActions?.itemMenu?.(()=>made.star,noteHint,{className:'tool-more',reply:made.reply?replyToCall:null}) || null;
            made.empty=emptySlots();made.rail=railOf([made.reply,null,null,made.addNote,starNode,made.more],made.empty);made.line=element('div',undefined,'tool-line');made.line.append(button,made.rail);}
          // The call's note on its own line under the bar, outside the Inspect target (a starred or retained call's).
          made.note=itemActions?.noteLine?.(()=>made.star,noteHint,'tool-note') || null;
        }
        const button=call.node;Object.assign(call,{key,id:c.id,block:c.block,callRef:c.callRef,name:c.name,status:c.status,
          startMs:Number.isFinite(c.time)&&c.time>0?c.time*1000:null,endMs:Number.isFinite(c.resultTime)?c.resultTime*1000:null,star:c.star || null});
        if(call.starNode)itemActions?.paint?.(call.starNode,call.star);
        if(call.more)itemActions?.paint?.(call.more,call.star);
        if(call.note)itemActions?.paintNote?.(call.note);
        if(call.addNote)itemActions?.paintNote?.(call.addNote);
        paintCallReply(call);
        const status=callStatus(c.status);
        button.setAttribute('aria-label','Inspect '+c.name+' · '+status);
        text(button.children[0],`${c.name} · ${status}`);
        const previewSignature=JSON.stringify([c.name,c.previewData]);
        // A preview whose words hold the selection keeps its painted text node through a held repaint; previewSignature stays painted, so release writes the newest (Q2).
        if(call.previewSignature!==previewSignature && !(held && holdsSelection(button.children[1]))){text(button.children[1],opcToolPreview.preview(c.previewData,c.name,{descriptor:true}));call.previewSignature=previewSignature;}
        // Its stored total time now; markRunning replaces it with a ticking elapsed time while it runs.
        host.tools.time(call);
        for(const [i,name,value] of [[1,'In',c.inputBytes],[2,'Out',c.outputBytes]]) {
          const caption=button.children[2].children[i],known=count(value,name+' bytes');caption.hidden=hist; // the archive keeps a preview, no input or output
          text(caption,name+' stored: '+opcToolText.size(known));
          caption.title='KiB = 1024 UTF-8 bytes of retained raw Copy, not tokens or lost originals';opcToolText.emphasizeToolSize(caption,known);
          // The shared gradient stays; the top of the scale (100 KiB+, 200 KiB+) is lifted further here.
          const tier=known!=null&&known>=200*1024?'huge':known!=null&&known>=100*1024?'large':'';if((caption.dataset.tier||'')!==tier)caption.dataset.tier=tier;
        }
        host.tools.bind(call,{key,callRef:c.callRef,block:c.block,id:c.id,epoch:curEpoch,recordRef:cur.recordRef,
          name:c.name,status:c.status,messageId:c.messageId,partIndex:c.partIndex,childSessionId:c.childSessionId,childKey:c.childKey});
        calls.push(call);
      }
      // Keep existing tools in place. New/removed tools are the only structural edits;
      // host partial/final reconciliation retains block order and call identity.
      // A retiring call view that holds the focus or the selection stays mounted through a held repaint, and in row.calls so the model's removesFocusedTool hold sees it; the release paint removes it (Q2).
      const kept=[];
      for(const call of row.calls)if(!calls.includes(call)){
        if(held && [call.line || call.node,call.note,call.child].some(part=>holdsFocus(part) || holdsSelection(part))){kept.push(call);continue;}
        (call.line || call.node).remove();call.note?.remove();call.child?.remove();
      }
      const callNodes=calls.flatMap(call=>[call.line || call.node,...(call.note?[call.note]:[]),...(call.child?[call.child]:[])]);
      for(let i=0;i<callNodes.length;i++)if(callNodes[i].parentNode!==node) {
        const next=callNodes.slice(i+1).find(n=>n.parentNode===node) || row.orphan || null;
        if(node.insertBefore)node.insertBefore(callNodes[i],next);else node.append(callNodes[i]);
      }
      // An OpenCode shell MESSAGE is tool-styled (and kept by Tools only) but has no call to inspect.
      row.calls=kept.length?calls.concat(kept):calls;node.classList.toggle('has-tools',!!row.calls.length || (oc && event.kind==='shell'));node.classList.toggle('oc-shell',oc && event.kind==='shell');
      const orphans=listField(cur.orphanResults,'orphanResults'),orphan=orphans.length?'Orphan tool results: '+orphans.join(', '):'';
      if(orphan){if(!row.orphan){row.orphan=element('p');node.append(row.orphan);}text(row.orphan,orphan);}
      else if(row.orphan){row.orphan.remove();row.orphan=null;}
      // Facts for the turn classifier and the rounds, from the one projection (conversation-row.js); a record with nothing to read becomes a flag.
      row.facts=cf;row.factsSignature=row.signature;
      // the flag is body visibility: painted facts, so held words never vanish before release (CV-236 F3)
      if(f.empty)flag(row,event,ctx);else if(row.flag){row.flag.remove();row.flag=null;}
    }
    function mountRow(record,epoch) {
      const live=views.get(record.key)?.deref();
      if(live && !disposed.has(live) && live.node.isConnected)return live;
      watchReplies();
      const row={node:element('article',undefined,'history-event'),label:element('div',undefined,'event-label'),prose:element('div',undefined,'event-prose'),thinking:[],calls:[],starData:null,
        record,get speakEvent(){return record.rendered;},get event(){return row.record.event;}};
      for(const key of ['key','seq','time','signature','deferred','size','identity'])
        Object.defineProperty(row,key,{get:()=>record[key]});
      if(host.geometry?.touch)row.node.classList.add('opc-touch');
      row.role=element('span',undefined,'event-role');row.meta=element('span',undefined,'event-meta');row.model=element('span',undefined,'event-model');
      row.speak=element('span','🔊','event-speak');row.speak.title='Read this message aloud: rewritten for listening, then spoken (a second click replays the saved reading)';
      row.speak.setAttribute('aria-label','Read message aloud');pressable(row.speak,()=>void speakCurrent(row));
      host.reader.speakWarn(row.speak);
      // ↩ reply to this turn (reply.js, in the editor page around this frame): on hover, gold while it has a reply waiting; no star needed.
      row.reply=replyView()?element('span','↩','event-reply'):null;
      if(row.reply){row.reply.title='Reply to this message: say what you are answering, and the Manager gets it with a summary of this turn';row.reply.setAttribute('aria-label','Reply to this message');
        row.reply.hidden=true;pressable(row.reply,()=>replyOpener(row));}
      row.label.append(row.role,row.model,row.meta);
      // ☆ after the date, at the far right where every tool bar's ☆ also sits: one column of stars down the conversation;
      // 📝 just before it while the message is starred with no note yet, so the ★ never moves.
      const noteHint=()=>({kind:'message',role:row.speakEvent?.kind==='user'?'user':'assistant',text:row.copySource || '',time:row.speakEvent?.time ?? null});
      row.star=itemActions?.button?.(()=>row.starData,'opc-star event-star') || null;
      row.addNote=row.star && itemActions?.noteButton?.(()=>row.starData,noteHint,'opc-item-note-add event-note-add') || null;
      // ● read/unread on a Manager's finished reply (paintRead), just before 📝/☆ so the ★ column never moves; its twin at
      // the reply's bottom right (row.readEnd in its room row.readRoom, placed by placeReadEnd): the same round, state and click.
      const readDot=className=>{const dot=element('button','',className);dot.type='button';dot.hidden=true;
        dot.addEventListener('click',event=>{event.preventDefault();event.stopPropagation();rounds.toggle(row);});return dot;};
      row.read=globalThis.opcMarks?readDot('opc-read event-read'):null;
      row.readEnd=row.read && row.star?readDot('opc-read event-read event-read-end'):null;
      // Its ↩ twin at the end of the reply, just left of the ●: an assistant message is answered where Dan finished reading
      // it, through the head's own open (replyOpener) and gold waiting state (paintReply), with the ● or alone where that
      // round has no circle.
      row.replyEnd=row.reply?element('span','↩','event-reply event-reply-end'):null;
      if(row.replyEnd){row.replyEnd.title=row.reply.title;row.replyEnd.setAttribute('aria-label','Reply to this message');
        row.replyEnd.hidden=true;pressable(row.replyEnd,()=>replyOpener(row));}
      // One room ends the reply's last line of text, holding both bottom controls: ↩ left, ● right.
      row.readRoom=(row.readEnd || row.replyEnd)?element('span',undefined,'event-read-room'):null;
      if(row.readRoom)row.readRoom.append(...(row.replyEnd?[row.replyEnd]:[]),...(row.readEnd?[row.readEnd]:[]));
      // ⋯ this message's actions (item-stars.js itemMenu: the ★ list's own menu), after the ☆ at the label's upper right, on
      // hover as the ☆; its ↩ Reply is the label's own (replyOpener).
      row.more=!host.clipboard?.direct && row.star && itemActions?.itemMenu?.(()=>row.starData,noteHint,{className:'event-more',reply:row.reply?()=>replyOpener(row):null,copyText:()=>host.reader.rowSource(row)}) || null;
      row.direct=null;
      if(host.clipboard?.direct){row.direct=element('button','⧉','opc-direct-copy');row.direct.type='button';row.direct.title='Copy this message (Markdown source; no thinking or tools)';row.direct.setAttribute('aria-label','Copy message');
        row.direct.addEventListener('click',event=>{event.preventDefault();event.stopPropagation();if(row.copySource!==null)host.clipboard.copy(row.direct,row.copySource);});}
      if(row.read)row.read.classList.add('opc-rail-slot');
      row.empty=emptySlots();row.railNode=railOf([row.reply,row.speak,null,row.addNote,row.star,row.direct || row.more],row.empty);row.label.append(row.railNode);
      // The message's note, under its label (thinking blocks go in before the prose, so after it).
      row.note=itemActions?.noteLine?.(()=>row.starData,noteHint,'event-note') || null;
      row.rail={get reply(){return row.reply;},get speak(){return row.speak;},get read(){return row.read;},get note(){return row.addNote;},get star(){return row.star;},get more(){return row.direct || row.more;}};
      row.node.append(row.label,...(row.note?[row.note]:[]),row.prose);paintRow(row,record.rendered,epoch);
      row.factsSignature=record.signature;row.presenter=Object.freeze({paintReadSlot:()=>paintReadSlot(row)});
      views.set(record.key,new WeakRef(row));return row;
    }
    function watchReplies(){if(replyWatch)return;const view=replyView();if(!view)return;replyWatch=view.subscribe(()=>{for(const [key,entry] of views){const row=entry.deref();if(!row || disposed.has(row) || !row.node.isConnected){views.delete(key);continue;}paintReply(row);for(const call of row.calls || [])paintCallReply(call);}});globalThis.addEventListener('pagehide',()=>replyWatch?.());}
    function upsertRow(row,record) {
      if(disposed.has(row) || !record)return false;
      row.record=record;   // always the model's record for this key (defensive: a re-keyed row may bring another object)
      if(row.factsSignature===record.signature)return false;
      row.facts=projectEvent(record.event,host.context().descriptor);
      row.factsSignature=record.signature;
      return true;
    }
    function disposeView(row) {
      if(!row)return;
      disposed.add(row);
      row.node.remove();
      const entry=views.get(row.key),live=entry?.deref();
      if(live===row)views.delete(row.key);
    }
    return Object.freeze({mountRow, upsertRow, paintRow, disposeView});
  }
  const api = Object.freeze({createConversationPresenter, placeReadEnd, readEndHost, RAIL_SLOTS});
  if (typeof module === 'object' && module.exports) module.exports = api;
  root.opcConversationPresenter = api;
})(typeof globalThis !== 'undefined' ? globalThis : this);
