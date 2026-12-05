/* Full m.html composition at top level, in its real script order, with closed in-memory IO and synthetic audio.
 * Production scripts and the Reply entry point are not rewritten or called directly. Native touches use the
 * ordinary Manager chip and chat-turn Reply, then hit-test the controls in their recording states. */
async function mobileReplyDictationFixture() {
  'use strict';
  const H = ConversationHarness, assetFetch = window.fetch.bind(window), base = new URL('../static/', location.href);
  const shared = new URL('../../chrome-extension/codenomad-session-watcher/', base);
  const checks = [], errors = [], observations = [], requests = [], screenshots = [], writers = [], sends = [], passes = [], trace = [], clicks = [],
    audioReplies = [], writerReplies = [], source = H.makeScaleFixture({source:'host-stored',rows:18});
  const transport = H.makeReader({fixtures:[source]}).actor('phone','reply-visibility');
  const storage = H.makeStorage({refine_provider:'openrouter',refine_openrouter_api_key:'inert-fixture-only'});
  const sleep = ms => new Promise(done => setTimeout(done, ms));
  const check = (name, passed) => { checks.push({name,passed:!!passed}); if (!passed) throw Error(name); };
  const until = async (fn, name) => {
    for (let i = 0; i < 800; i++) { if (fn()) return; await sleep(5); }
    throw Error(name + ' did not become ready.');
  };
  const asset = async name => {
    const clean = name.replace(/^\//,''), url = new URL(clean,
      ['tool-record-text.js','tool-preview-core.js'].includes(clean) ? shared : base);
    if (url.origin !== location.origin) throw Error('Fixture assets must stay on the isolated origin.');
    const response = await assetFetch(url);
    if (!response.ok) throw Error('Missing fixture asset: ' + clean);
    return response.text();
  };
  let token = 0, captured = 0, worklet = null, calls = 0, chunks = 0, holdAudio = false, releaseAudio = null,
    holdStructure = false, releaseStructure = null;
  const transcription = text => {
    let best = null;
    for (const m of text.matchAll(/<transcription>/g)) {
      const end = text.indexOf('</transcription>',m.index); if(end<0)continue;
      const span=end-m.index, value=text.slice(m.index+15,end).trim();
      if(!best||span<best.span)best={span,value};
    }
    return best?.value ?? '';
  };
  const ask = async (key, value, response) => {
    window[key] = value; await until(response, 'Native device action'); window[key] = null;
  };
  const size = async (width, height) => {
    const current = ++token;
    await ask('deviceRequest', {width,height,mobile:true,token:current}, () => window.deviceApplied === current);
    await sleep(120);
  };
  const tap = async (node, holdMs = 0) => {
    node.scrollIntoView({block:'nearest'}); await sleep(80);
    const r = node.getBoundingClientRect(); window.tapped = false;
    await ask('tapAt', {x:r.x+r.width/2,y:r.y+r.height/2,kind:'touch',holdMs}, () => window.tapped);
    await new Promise(requestAnimationFrame); await new Promise(requestAnimationFrame);
  };
  const finishOnly = async () => {
    await tap(document.querySelector('.opc-reply .opc-dictation-chunk'),650);
    await until(()=>!document.querySelector('.opc-reply .opc-dictation-menu').hidden,'The existing finish menu');
    await tap(document.querySelector('.opc-reply .opc-dictation-finish'));
    await until(()=>document.querySelector('.opc-reply .opc-dictation-mic').dataset.state==='idle','Plain Finish');
  };
  const screenshot = async state => {
    const current = ++token, name = 'reply-428-' + state;
    await ask('screenshotRequest', {name,token:current}, () => window.screenshotApplied === current);
    screenshots.push(name + '.png');
  };
  const measure = node => {
    if (!node) return {exists:false,visible:false,reachable:false};
    const r = node.getBoundingClientRect(), s = getComputedStyle(node), vv = visualViewport;
    const b = {left:vv?.offsetLeft||0,top:vv?.offsetTop||0,
      right:(vv?.offsetLeft||0)+(vv?.width||innerWidth),bottom:(vv?.offsetTop||0)+(vv?.height||innerHeight)};
    let visible = !node.hidden && s.display !== 'none' && s.visibility === 'visible' && Number(s.opacity) > 0 &&
      r.width >= 40 && r.height >= 34 && r.left >= b.left && r.top >= b.top && r.right <= b.right+1 && r.bottom <= b.bottom+1;
    const clipped = [];
    for (let p = node.parentElement; p; p = p.parentElement) {
      const style = getComputedStyle(p), box = p.getBoundingClientRect();
      if (style.display === 'none' || style.visibility === 'hidden' || p.hidden) visible = false;
      if (/(hidden|clip|scroll|auto)/.test(style.overflowY) && (r.top < box.top-1 || r.bottom > box.bottom+1)) clipped.push(p.className);
      if (/(hidden|clip|scroll|auto)/.test(style.overflowX) && (r.left < box.left-1 || r.right > box.right+1)) clipped.push(p.className);
    }
    return {exists:true,visible:visible&&!clipped.length,
      reachable:node.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)),
      width:r.width,height:r.height,x:r.x,y:r.y,clipped,display:s.display};
  };
  const observe = (name, selector) => {
    const m = measure(document.querySelector(selector)); observations.push({name,...m}); return m.visible && m.reachable;
  };
  try {
    check('The fixture does not run on the production pane origin', !['9911','9899'].includes(location.port));
    check('The trusted device driver is present', window.nativeTouchDriver === true);
    addEventListener('error', event => errors.push(event.message));
    addEventListener('unhandledrejection', event => errors.push(String(event.reason?.stack || event.reason)));
    document.addEventListener('click',event=>{
      const button=event.target.closest?.('.opc-reply button');
      if(button) {
        const row={at:performance.now(),trusted:event.isTrusted,detail:event.detail,control:button.className,text:button.textContent,
          recording:document.querySelector('.opc-reply .opc-dictation-mic')?.dataset.state};
        clicks.push(row);queueMicrotask(()=>{row.prevented=event.defaultPrevented;});
      }
    },true);
    const markup = new DOMParser().parseFromString(await asset('m.html'), 'text/html');
    const scripts = [...markup.scripts].map(s => ({src:s.getAttribute('src'),text:s.textContent}));
    for (const s of [...markup.scripts]) s.remove();
    for (const link of [...markup.querySelectorAll('link')]) {
      if (link.rel === 'stylesheet') {
        const style = markup.createElement('style'); style.textContent = await asset(link.getAttribute('href')); link.replaceWith(style);
      } else link.remove();
    }
    const baseTag = markup.createElement('base'); baseTag.href = base.href; markup.head.prepend(baseTag);
    document.documentElement.innerHTML = markup.documentElement.innerHTML;
    Object.defineProperty(window,'localStorage',{configurable:true,value:storage});
    Object.defineProperty(window,'sessionStorage',{configurable:true,value:H.makeStorage()});
    Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:async()=>{},readText:async()=>''}});
    Object.defineProperty(navigator,'mediaDevices',{configurable:true,value:{getUserMedia:async()=>{
      captured++;
      const track = {readyState:'live',muted:false,stop(){this.readyState='ended';},addEventListener(){}};
      return {getTracks:()=>[track],getAudioTracks:()=>[track]};
    }}});
    class Context {
      constructor(){this.state='running';this.destination={};this.audioWorklet={addModule:async()=>{}};}
      resume(){return Promise.resolve();} close(){this.state='closed';return Promise.resolve();}
      createMediaStreamSource(){return {connect(){},disconnect(){}};}
      createGain(){return {gain:{value:1},connect(){},disconnect(){}};}
    }
    class Worklet {
      constructor(){worklet=this;this.port={postMessage:word=>{if(word==='flush')queueMicrotask(()=>this.port.onmessage?.({data:'done'}));}};}
      connect(){} disconnect(){}
    }
    window.AudioContext = Context; window.AudioWorkletNode = Worklet;
    window.fetch = async (input, options = {}) => {
      const url = new URL(String(input),location.href), method = options.method || 'GET'; requests.push({path:url.pathname,method});
      if (url.pathname === '/api/dictation') {
        chunks++; const text=audioReplies.shift() || 'a raw dictated chunk';
        if(holdAudio)await new Promise(done=>{releaseAudio=done;});
        trace.push('chunk returned');
        return new Response(JSON.stringify({text,seconds:.1}));
      }
      if (url.origin === 'https://openrouter.ai') {
        calls++; const body=JSON.parse(options.body), raw=body.messages.map(m=>typeof m.content==='string'?m.content:m.content.map(b=>b.text||'').join('\n')).join('\n'),
          structure=raw.includes('STRUCTURE MODE'), passage=transcription(raw);
        passes.push({kind:structure?'structure':'refine',passage,at:performance.now(),...(structure?{}:{stack:new Error('Refine request origin').stack})}); trace.push(structure?'structure entered':'refine');
        if(structure && holdStructure)await new Promise(done=>{releaseStructure=done;});
        if(structure)trace.push('structure finished');
        return new Response(JSON.stringify({choices:[{finish_reason:'stop',message:{
          content:structure ? '[]' : passage.startsWith('raw flow ') ? passage.replace(/^raw /,'Clean ')+'.' : 'A dictated reply chunk.'}}]}));
      }
      if (url.pathname === '/api/item-stars/note-context') {
        const event=source.events.find(e=>e.star?.key===url.searchParams.get('key')) || source.events.at(-1);
        return new Response(JSON.stringify({schemaVersion:1,kind:'message',key:event.star.key,item:'ASSISTANT\n'+event.text,
          history:'[USER]\nEarlier fixture context.',after:'',historyBytes:32,historyBoundaries:[]}));
      }
      if (url.pathname === '/api/note-writer') {
        const body=JSON.parse(options.body); writers.push(body); trace.push('writer');
        return new Response(JSON.stringify({schemaVersion:1,text:writerReplies.shift() ||
          '<<<NOTE-BLOCK>>>\n### Fixture topic\nThe earlier fixture topic.\n<<<REPLY-DRAFT>>>\nMy drafted fixture reply.'}));
      }
      if (url.pathname === '/api/claude/send') {
        const body=JSON.parse(options.body); sends.push(body); trace.push('send');
        return transport.fetch(input,options); // The existing inert reader validates exact target witnesses and duplicate POSTs.
      }
      if (url.pathname === '/api/pane-activity') return new Response('{}');
      if (method !== 'GET') throw Error('Unexpected fixture mutation: ' + url.pathname);
      return transport.fetch(input,options);
    };
    for (const spec of scripts) {
      const node = document.createElement('script'); node.textContent = spec.src ? await asset(spec.src) : spec.text; document.body.append(node);
    }
    check('Every actual phone page script is loaded without a substituted module list',
      scripts.some(s=>s.src==='/m.js') && scripts.some(s=>s.src==='/reply.js') && scripts.some(s=>s.src==='/dictation-flow.js'));
    await until(()=>document.querySelector('#m-managers button'),'The actual Manager chip');
    await tap(document.querySelector('#m-managers button'));
    await until(()=>document.querySelector('.m-head .m-reply:not([hidden])'),'A chat-turn Reply button');
    const rows = document.querySelectorAll('.m-head .m-reply:not([hidden])'), opener = rows[rows.length-1];
    for (const [width,height] of [[428,748],[390,844],[375,812],[390,440]]) {
      await size(width,height);
      for (const attempt of ['first open','close and reopen']) {
        const prefix = width + ' × ' + height + ' · ' + attempt; await tap(opener);
        await until(()=>document.querySelector('.opc-reply'),'The actual Reply view'); await sleep(100);
        const mic = document.querySelector('.opc-reply .opc-dictation-mic');
        check(prefix+' has one mounted shared microphone',document.querySelectorAll('.opc-reply .opc-dictation-mic').length===1);
        check(prefix+' visibly names Record instead of an icon alone',mic.textContent==='🎙 Record');
        check(prefix+' has a visible and touch-reachable idle microphone',observe(prefix+' · idle','.opc-reply .opc-dictation-mic'));
        const side = document.querySelector('.opc-reply .opc-dictation-chunk');
        check(prefix+' hides the chunk button until recording starts',side.hidden && !measure(side).visible);
        if (width===428 && attempt==='first open') {
          check('428 × 748 starts in the photographed ordinary empty instruction state',
            document.querySelector('.opc-reply textarea').value==='' &&
            (()=>{const s=opcComposer.get().state();return Object.values(s.pills).some(p=>p.id===s.shown[p.box]&&p.box.startsWith('reply:')&&p.role==='instruction'&&p.phase==='writing'&&p.text==='');})() &&
            !document.querySelector('.opc-reply .opc-note-actions').hidden);
          await tap(document.querySelector('.opc-reply-help'));
          const help = document.querySelector('.opc-reply-help-sheet');
          check('Reply Help identifies Record as ElevenLabs, separate from Wispr',
            help.textContent.includes('🎙 Record') && help.textContent.includes('ElevenLabs') && help.textContent.includes('Wispr'));
          await tap(help);
          await screenshot('idle');
        }
        await tap(mic); await until(()=>mic.dataset.state==='recording','Synthetic microphone capture');
        check(prefix+' starts the shared recorder through its visible button',captured>0);
        check(prefix+' keeps both recording controls visible and reachable',
          observe(prefix+' · recording microphone','.opc-reply .opc-dictation-mic') && observe(prefix+' · chunk','.opc-reply .opc-dictation-chunk'));
        check(prefix+' shows the chunk action while recording',!side.hidden && side.textContent==='⏎');
        const box = document.querySelector('.opc-reply textarea'), before = box.value.length, pcm = new Int16Array(16000);
        pcm.fill(7); worklet.port.onmessage({data:pcm});
        if (width===428 && attempt==='first open') await screenshot('recording');
        await tap(document.querySelector('.opc-reply .opc-dictation-chunk'));
        await until(()=>box.value.length>before && box.value.endsWith('A dictated reply chunk.'),'The ordinary Reply chunk Refine');
        check(prefix+' keeps its text box writable',!box.readOnly);
        await tap(mic); await until(()=>mic.dataset.state==='paused','Pause');
        check(prefix+' keeps Resume and Finish visible and reachable',
          observe(prefix+' · resume','.opc-reply .opc-dictation-mic') && observe(prefix+' · finish','.opc-reply .opc-dictation-chunk'));
        check(prefix+' reuses the main Paused and hold: finish interface',mic.textContent==='▶' && !side.hidden && side.textContent==='📤' &&
          getComputedStyle(mic,'::before').content.includes('PAUSED') && getComputedStyle(side,'::after').content.includes('hold: finish'));
        if (width===428 && attempt==='first open') await screenshot('paused');
        await finishOnly();
        check(prefix+' keeps plain Finish separate from stage continuation',writers.length===0 && sends.length===0);
        await tap(document.querySelector('.opc-reply-close'));
        check(prefix+' closes through the ordinary control',!document.querySelector('.opc-reply'));
      }
    }
    check('Synthetic audio reaches the actual per-chunk Refine path',chunks===8 && calls>=8);
    for (const width of [428,375]) for (const action of ['continue','full','rab-short','rab-full']) {
      await size(width,748);
      const name=width+' px · '+action, beforeWriters=writers.length, beforeSends=sends.length, beforePasses=passes.length, beforeTrace=trace.length;
      let opener=[...document.querySelectorAll('.m-head .m-reply:not([hidden])')].at(-1); await tap(opener);
      await until(()=>document.querySelector('.opc-reply'),'Reply for '+name);
      // The visibility matrix deliberately kept its draft. Start this distinct clean-instruction case through the
      // ordinary Delete action, never by clearing storage or replacing Reply's owner.
      if(document.querySelector('.opc-reply textarea').value || document.querySelector('.opc-reply-pill')) {
        // Delete pill ([ap:JJ8FHR]) keeps this Reply open on its fresh empty instruction pill; the deleted pill is in the bin.
        const before=opcComposer.get().state(),shownBefore=new Set(Object.values(before.shown));
        await tap(document.querySelector('.opc-reply-delete'));
        await until(()=>{const s=opcComposer.get().state(),p=s.bin&&s.pills[s.bin];
          return document.querySelector('.opc-reply textarea')?.value===''&&!document.querySelector('.opc-reply-pill')&&
            !!p&&s.bin!==before.bin&&shownBefore.has(s.bin)&&p.box.startsWith('reply:')&&!(s.order[p.box]||[]).includes(s.bin);},'The previous fixture reply pill is deleted');
      }
      const mic=document.querySelector('.opc-reply .opc-dictation-mic'),side=document.querySelector('.opc-reply .opc-dictation-chunk'),
        box=document.querySelector('.opc-reply textarea'), words=[1,2,3].map(n=>'raw flow '+name+' part '+n),
        clean=words.map(text=>text.replace(/^raw /,'Clean ')+'.');
      audioReplies.push(...words);
      // The writer's drafts are exact, contiguous quotations of the captured instruction (the three cleaned chunks), never invented
      // wording: the app builds each pill from that source, so a fictional draft would (correctly) be refused as unattributable.
      const spoken=clean.join('\n\n');
      const block=(heading,draft)=>'<<<NOTE-BLOCK>>>\n### '+heading+'\nThe earlier fixture topic.\n<<<REPLY-DRAFT>>>\n'+JSON.stringify([draft]);
      writerReplies.push(action==='rab-full' ? block('First topic',clean[0]+'\n\n'+clean[1])+'\n'+block('Second topic',clean[2])
        : block('Chosen topic',spoken));
      await tap(mic); await until(()=>mic.dataset.state==='recording',name+' records');
      const speak=()=>{const pcm=new Int16Array(16000);pcm.fill(7);worklet.port.onmessage({data:pcm});};
      for (let n=0;n<2;n++) { speak(); await tap(side); await until(()=>box.value.includes(clean[n]),name+' chunk '+(n+1)); }
      check(name+' submits multiple chunks while recording continues',mic.dataset.state==='recording');
      await tap(mic); await until(()=>mic.dataset.state==='paused',name+' pauses');
      await tap(mic); await until(()=>mic.dataset.state==='recording',name+' resumes');
      holdAudio=true; holdStructure=true; releaseAudio=releaseStructure=null;
      speak(); await tap(mic); await until(()=>mic.dataset.state==='paused' && releaseAudio,name+' pauses with the last chunk in flight');
      check(name+' keeps the continuation visible and reachable',observe(name+' · continuation','.opc-reply .opc-dictation-chunk'));
      const s0=opcComposer.get().state(),replyBox0=Object.keys(s0.order).find(b=>b.startsWith('reply:')&&(s0.order[b]||[]).includes(s0.shown[b])&&Object.values(s0.pills).some(p=>p.id===s0.shown[b]&&p.role==='instruction')),instructionId=replyBox0?s0.shown[replyBox0]:undefined;
      if(action==='continue')await tap(side);
      else if(action==='full')await tap(document.querySelector('.opc-reply-full'));
      else {
        await tap(document.querySelector('.opc-reply .opc-note-ras'));
        await tap(document.querySelector('.opc-reply-rab-whole-'+(action==='rab-full'?'full':'short')));
      }
      check(name+' does not start the writer or Send before the last chunk returns',writers.length===beforeWriters && sends.length===beforeSends);
      holdAudio=false; releaseAudio();
      await until(()=>releaseStructure,name+' waits for required final structure');
      const frozenInstruction=instructionId&&opcComposer.get().state().pills[instructionId];
      check(name+' waits for the final structure result before its existing action',writers.length===beforeWriters && sends.length===beforeSends && !!frozenInstruction && clean.every(text=>frozenInstruction.text.includes(text)));
      holdStructure=false; releaseStructure();
      await until(()=>writers.length===beforeWriters+1,name+' enters its existing block writer');
      await until(()=>document.querySelector('.opc-reply-pill') || document.querySelector('.opc-note-picker'),name+' receives blocks');
      const ownPasses=passes.slice(beforePasses),writer=writers.at(-1),ownTrace=trace.slice(beforeTrace),full=action==='full'||action==='rab-full';
      check(name+' Refines exactly its three chunks, not the already-refined whole instruction',
        ownPasses.filter(p=>p.kind==='refine').length===3 && ownPasses.filter(p=>p.kind==='refine').every((p,n)=>p.passage===words[n]));
      check(name+' keeps the requested Short or Full writer and the exact replied-to turn',
        writer.system.endsWith(NOTE_WRITER_SHORT_ADDITION)===!full && clean.every(text=>writer.user.includes(text)) &&
        writer.user.includes(source.events.at(-1).text) && ownTrace.indexOf('structure finished')<ownTrace.indexOf('writer'));
      const picker=document.querySelector('.opc-note-picker');
      if(picker) {
        check(name+' keeps block selection controls visible and reachable',measure(picker.querySelector('.opc-note-picker-ok')).visible || picker.querySelector('.opc-note-picker-ok').disabled);
        for(const tick of picker.querySelectorAll('.opc-note-block input'))await tap(tick);
        check(name+' enables the existing picker OK after selection',measure(picker.querySelector('.opc-note-picker-ok')).visible && measure(picker.querySelector('.opc-note-picker-ok')).reachable);
        await tap(picker.querySelector('.opc-note-picker-ok'));
        const pills=document.querySelectorAll('.opc-reply-pill');
        for(const pill of pills)await tap(pill); // Accept the existing unread writer drafts, without manufacturing a Send selection.
      }
      const go=document.querySelector('.opc-reply .opc-note-save');
      await until(()=>go.textContent.startsWith('Send')&&!go.disabled,name+' offers Reply Send');
      check(name+' exposes a visible, reachable Reply Send rather than an unexplained Finish',measure(go).visible && measure(go).reachable);
      if(width===428 && action==='continue')await screenshot('reply-stage');
      if(width===375 && action==='continue') {
        const topicMic=document.querySelector('.opc-reply .opc-dictation-mic'),topicSide=document.querySelector('.opc-reply .opc-dictation-chunk'),
          topicRaw='raw flow topic addendum',topicClean='Clean flow topic addendum.';
        audioReplies.push(topicRaw);
        await tap(topicMic); await until(()=>topicMic.dataset.state==='recording','Topic-pillar recording starts');
        speak(); await tap(topicMic);
        await until(()=>topicMic.dataset.state==='paused' && document.querySelector('.opc-reply textarea').value.includes(topicClean),'The topic chunk is refined');
        holdStructure=true;releaseStructure=null;
        await tap(topicSide); await until(()=>releaseStructure,'Topic Send waits for final structure');
        check('375 px · a topic recorder continuation waits before ordinary Reply Send',sends.length===beforeSends);
        holdStructure=false;releaseStructure();
      } else await tap(go);
      await until(()=>sends.length===beforeSends+1,name+' uses the ordinary Reply Send transport');
      const sent=sends.at(-1);
      check(name+' sends the replied-to block and drafted words to the witnessed Manager, never plain chat',
        sent.executionId===source.descriptor.executionId && sent.targetRef===source.descriptor.targetRef &&
        sent.submitted.includes('REPLY TO AN EARLIER MESSAGE') && sent.submitted.includes(source.events.at(-1).star.key) &&
        sent.submitted.includes('Summary of what I am replying to') && clean.every(text=>sent.submitted.includes(text)));
      await until(()=>!document.querySelector('.opc-reply'),name+' completes the existing Reply stage');
    }
    for (const width of [428,375]) {
      await size(width,748);
      for (const [openerId,formId,closeId] of [
        ['m-new','m-new-form','m-new-close'],['m-new-sub','m-sub-form','m-sub-close']]) {
        await tap(document.getElementById('m-chat-more'));
        await tap(document.getElementById(openerId));
        const form = document.getElementById(formId);
        await until(()=>!form.hidden,formId+' opens');
        const mic = form.querySelector('.opc-dictation-mic');
        mic.scrollIntoView({block:'nearest'}); await sleep(80);
        check(width+' px · '+formId+' shares the visible Record label without wrapping or clipping',
          mic.textContent==='🎙 Record' && mic.title.includes('ElevenLabs') && measure(mic).visible &&
          measure(mic).reachable && mic.scrollWidth<=mic.clientWidth+1 &&
          form.querySelector('.opc-dictation-chunk').hidden);
        await tap(document.getElementById(closeId));
      }
    }
    check('Only the declared inert dictation, writer and Reply Send routes were written',requests.every(r=>r.method==='GET' ||
      ['/api/dictation','/api/v1/chat/completions','/api/pane-activity','/api/note-writer','/api/claude/send'].includes(r.path)) &&
      sends.length===8 && sends.every(body=>body.submitted.includes('REPLY TO AN EARLIER MESSAGE')));
    check('The actual phone initialization and Reply actions have no JavaScript errors',errors.length===0);
  } catch (error) { checks.push({name:error.stack||String(error),passed:false}); }
  const failed = checks.filter(c=>!c.passed).length, results = document.createElement('pre');
  results.id='results';results.hidden=true;
  results.textContent=JSON.stringify({checks,passed:checks.length-failed,failed,observations,errors,requests,screenshots,passes,trace,clicks,
    writers:writers.map(body=>({short:body.system.endsWith(NOTE_WRITER_SHORT_ADDITION),user:body.user})),sends,
    evidence:'Actual top-level phone composition and trusted Chrome touch. Synthetic source, audio and provider; not physical iPhone or keyboard proof.'},null,2);
  document.body.append(results);document.body.dataset.testPassed=String(!failed);
}
mobileReplyDictationFixture();
