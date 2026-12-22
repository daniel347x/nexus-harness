/* Full m.html composition at top level, in its real script order, with closed in-memory IO and synthetic audio.
 * Production scripts and the Reply entry point are not rewritten or called directly. Native touches use the
 * ordinary Manager chip and V2 chat-turn Reply, then hit-test the Two-Box controls in their recording states. */
async function mobileReplyDictationFixture() {
  'use strict';
  const H = ConversationHarness, assetFetch = window.fetch.bind(window), base = new URL('../static/', location.href);
  const v2Base = new URL('../../manager-v2/static/', location.href);
  const checks = [], errors = [], observations = [], requests = [], screenshots = [], plans = [], sends = [], passes = [], trace = [], clicks = [],
    audioReplies = [], planReplies = [], source = H.makeScaleFixture({source:'host-stored',rows:18});
  const storage = H.makeStorage({refine_provider:'openrouter',refine_openrouter_api_key:'inert-fixture-only'});
  const sleep = ms => new Promise(done => setTimeout(done, ms));
  const check = (name, passed, info) => { checks.push({name,passed:!!passed,...(info===undefined?{}:{info})}); if (!passed) throw Error(name+(info===undefined?'':' · '+JSON.stringify(info))); };
  const until = async (fn, name) => {
    for (let i = 0; i < 800; i++) { if (fn()) return; await sleep(5); }
    throw Error(name + ' did not become ready.');
  };
  const asset = async name => {
    const clean = name.replace(/^\//,'');
    const url = clean.startsWith('v2/') ? new URL(clean.slice(3), v2Base) : new URL(clean, base);
    if (url.origin !== location.origin) throw Error('Fixture assets must stay on the isolated origin.');
    const response = await assetFetch(url);
    if (!response.ok) throw Error('Missing fixture asset: ' + clean);
    return response.text();
  };
  let token = 0, captured = 0, worklet = null, calls = 0, chunks = 0, holdAudio = false, releaseAudio = null,
    holdStructure = false, releaseStructure = null, holdPlan = false, releasePlan = null;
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
  const tap = async (node, holdMs = 0, { scroll = true } = {}) => {
    if (scroll) { node.scrollIntoView({block:'nearest'}); await sleep(80); }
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
    const metadataPayload = await (await assetFetch('/api/app/metadata')).json();
    const sid = source.descriptor.executionId;
    const managerTitle = source.descriptor.title || 'Manager-Session-401';
    const v2Manager = {
      id: sid, sessionId: sid, engine: 'claude', backend: 'claude',
      title: managerTitle, display_name: managerTitle, tenure_title: managerTitle,
      role: 'manager', is_manager: true, is_primary: true, holds_seat: true,
      live_state: 'idle', state: 'open', generation: source.descriptor.generation || 1,
      created_at: Math.floor(Date.now() / 1000) - 60, context: { state: 'unknown' },
    };
    const v2Turns = source.events.filter(e => e.kind === 'user' || e.kind === 'assistant').map((e, idx) => ({
      seq: idx,
      subject: 'item:claude:' + sid + '@turn_' + idx,
      item_key: 'item:claude:' + sid + '@turn_' + idx,
      role: e.kind,
      text: 'Fixture turn ' + idx + ': concise topic message.',
      ts: (e.time || 1760000000) * 1000,
      reply_source: { archived: false, title: managerTitle },
    }));
    const lastTurn = v2Turns[5] || v2Turns[1] || v2Turns[0];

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
    const deferTpl = markup.querySelector('template[data-opc-defer]');
    const deferredScripts = deferTpl ? [...deferTpl.content.querySelectorAll('script')].map(s => ({src:s.getAttribute('src'),text:s.textContent})) : [];
    if (deferTpl) deferTpl.remove();
    const topScripts = [...markup.scripts].map(s => ({src:s.getAttribute('src'),text:s.textContent})).filter(s => s.src !== '/pairing.js');
    const scripts = [...topScripts, ...deferredScripts];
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
      constructor(){worklet=this;this.port={postMessage:msg=>{
        if(msg==='flush')queueMicrotask(()=>this.port.onmessage?.({data:'done'}));
        else if(msg&&msg.type==='flush')queueMicrotask(()=>this.port.onmessage?.({data:{type:'done',id:msg.id}}));
      }};}
      connect(){} disconnect(){}
    }
    window.AudioContext = Context; window.AudioWorkletNode = Worklet;
    const json = (v, status = 200) => new Response(JSON.stringify(v), {status, headers:{'Content-Type':'application/json'}});
    window.fetch = async (input, options = {}) => {
      const url = new URL(String(input),location.href), method = options.method || 'GET', path = url.pathname;
      requests.push({path,method});
      if (path === '/api/app/metadata') return json(metadataPayload);
      if (path === '/api/v2/managers') return json({ok:true,available:true,managers:[v2Manager]});
      if (path === '/api/v2/programs') return json({ok:true,programs:[],managers:[v2Manager]});
      if (path === '/api/v2/marks') return json({ok:true,marks:{},rev:1});
      if (path === '/api/v2/rounds') return json({ok:true,rounds:[],rev:1});
      if (path === '/api/away/status' || path === '/api/away-status') return json({ok:true,away:false});
      if (path === '/api/usage') return json({schemaVersion:1,error:'inert quota'}, 403);
      if (path === '/api/claude/renewal') return json({ok:true,active:false});
      if (path === '/api/claude/accounts' || path === '/api/chatgpt/accounts') return json({ok:true,accounts:[]});
      if (path === '/api/backup/status' || path === '/api/backups/status' || path === '/api/native/status') return json({ok:true,status:'ok',warnings:[]});
      if (path === '/api/pane-activity' || path === '/api/pairing/status') return json({ok:true});
      if (path === '/api/v2/sessions/' + encodeURIComponent(sid)) return json({ok:true,session:v2Manager});
      if (path === '/api/v2/sessions/' + encodeURIComponent(sid) + '/turns') {
        return json({ok:true,engine:'claude',copy:'live',session:v2Manager,turns:v2Turns,turn_count:v2Turns.length,rev:1,reset_epoch:0});
      }
      if (path === '/api/dictation') {
        chunks++; const text=audioReplies.shift() || 'a raw dictated chunk';
        if(holdAudio)await new Promise(done=>{releaseAudio=done;});
        trace.push('chunk returned');
        return json({text,seconds:.1});
      }
      if (url.origin === 'https://openrouter.ai') {
        calls++; const body=JSON.parse(options.body), raw=body.messages.map(m=>typeof m.content==='string'?m.content:m.content.map(b=>b.text||'').join('\n')).join('\n');
        const structure=raw.includes('STRUCTURE MODE'), isPlan=raw.includes('<numbered-draft>');
        const passage=transcription(raw);
        const kind=structure?'structure':isPlan?'plan':'refine';
        passes.push({kind,passage,at:performance.now()}); trace.push(kind+' entered');
        if (structure && holdStructure) await new Promise(done=>{releaseStructure=done;});
        if (isPlan) {
          plans.push({raw,body});
          if (holdPlan) await new Promise(done=>{releasePlan=done;});
          trace.push('plan finished');
          const m = raw.match(/<numbered-draft>\n([\s\S]*?)\n<\/numbered-draft>/);
          const lineCount = m ? Math.max(1, m[1].split('\n').length) : 1;
          const reply = planReplies.shift() || JSON.stringify(
            window.__mrdModeBlocks === 2 && lineCount >= 5
              ? {blocks:[
                  {id:'b1',kind:'related',heading:'First topic',summary:'The earlier fixture topic.',ranges:[[1,3]],glue:[]},
                  {id:'b2',kind:'words',heading:'Second topic',ranges:[[5,lineCount]],glue:[]}
                ],omit:[],feedback:null}
              : {blocks:[
                  {id:'b1',kind:'related',heading:'Chosen topic',summary:'The earlier fixture topic.',ranges:[[1,lineCount]],glue:[]}
                ],omit:[],feedback:null}
          );
          return json({choices:[{finish_reason:'stop',message:{content:reply}}]});
        }
        if (structure) trace.push('structure finished');
        return json({choices:[{finish_reason:'stop',message:{
          content:structure ? '[]' : passage.startsWith('raw flow ') ? passage.replace(/^raw /,'Clean ')+'.' : 'A dictated reply chunk.'}}]});
      }
      if (path === '/api/item-stars/note-context') {
        const key = url.searchParams.get('key');
        const turn = v2Turns.find(t => t.item_key === key) || lastTurn;
        return json({schemaVersion:1,kind:'message',key:turn.item_key,item:'ASSISTANT\n'+turn.text,
          history:'[USER]\nEarlier fixture context.',after:'',historyBytes:32,historyBoundaries:[]});
      }
      if (path === '/api/send') {
        const body=JSON.parse(options.body); sends.push(body); trace.push('send');
        return json({schemaVersion:1,message:{uuid:body.messageUuid||'msg-ack-'+sends.length,accepted:true}});
      }
      throw Error('Unexpected fixture request: ' + method + ' ' + path);
    };
    for (const spec of scripts) {
      const node = document.createElement('script'); node.textContent = spec.src ? await asset(spec.src) : spec.text; document.body.append(node);
    }
    await globalThis.opcAppMetadata?.ready?.();
    check('Every actual phone page script is loaded without a substituted module list',
      scripts.some(s=>s.src==='/m.js') && scripts.some(s=>s.src==='/reply.js') && scripts.some(s=>s.src==='/block-planner.js') && scripts.some(s=>s.src==='/dictation-flow.js'));
    await until(()=>document.querySelector('#m-managers button'),'The actual Manager chip');
    await tap(document.querySelector('#m-managers button'));
    await until(()=>document.querySelector('#m-messages .v2-reply-btn'),'A V2 chat-turn Reply button');
    const pickVisibleOpener = async (preferred = null) => {
      const vp = document.querySelector('#m-messages .v2-turns-viewport');
      const conv = document.getElementById('m-conversation');
      const followBtn = document.querySelector('#m-messages .v2-conv-controls button[aria-pressed="true"]');
      if (followBtn && /Follow/i.test(followBtn.textContent)) followBtn.click();
      const all = [...document.querySelectorAll('#m-messages .v2-reply-btn')];
      const candidates = preferred && all.includes(preferred) ? [preferred, ...all.filter(b => b !== preferred)] : all;
      const maxScroll = Math.max(...[vp, conv].filter(Boolean).map(s => Math.max(0, s.scrollHeight - s.clientHeight)), 0);
      const positions = [0, 120, 260, 420, 620, 880, 1200, maxScroll];
      for (const pos of positions) {
        for (const s of [vp, conv]) { if (s && s.scrollHeight > s.clientHeight) { s.scrollTop = pos; s.dispatchEvent(new Event('scroll')); } }
        await sleep(50);
        for (const btn of candidates) {
          const r = btn.getBoundingClientRect();
          if (r.width < 10 || r.height < 10 || r.top < 0 || r.bottom > innerHeight) continue;
          const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
          if (hit && btn.contains(hit)) return btn;
        }
      }
      const maxBtn = document.getElementById('m-chat-max');
      if (maxBtn && maxBtn.getAttribute('aria-pressed') !== 'true') {
        maxBtn.click(); await sleep(120);
        for (const pos of [0, 200, 450, maxScroll]) {
          for (const s of [vp, conv]) { if (s && s.scrollHeight > s.clientHeight) { s.scrollTop = pos; s.dispatchEvent(new Event('scroll')); } }
          await sleep(50);
          for (const btn of candidates) {
            const r = btn.getBoundingClientRect();
            if (r.width < 10 || r.height < 10 || r.top < 0 || r.bottom > innerHeight) continue;
            const hit = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
            if (hit && btn.contains(hit)) return btn;
          }
        }
      }
      return candidates[0];
    };
    for (const [width,height] of [[428,748],[390,844],[375,812],[390,440]]) {
      await size(width,height);
      const maxBtn = document.getElementById('m-chat-max');
      const needMax = height <= 500 && maxBtn && maxBtn.getAttribute('aria-pressed') !== 'true';
      if (needMax) { maxBtn.click(); await sleep(120); }
      let chosen = null;
      for (const attempt of ['first open','close and reopen']) {
        const prefix = width + ' × ' + height + ' · ' + attempt;
        const btn = await pickVisibleOpener(chosen);
        chosen = btn;
        const br = btn.getBoundingClientRect();
        const hit = document.elementFromPoint(br.x + br.width/2, br.y + br.height/2);
        await tap(btn, 0, { scroll: false });
        await until(()=>document.querySelector('.opc-reply'),
          'The actual Reply view · ' + JSON.stringify({rect:[br.x,br.y,br.width,br.height].map(Math.round),hit:hit?.className||hit?.id||hit?.tagName,hasReply:!!globalThis.opcReply,isOpen:globalThis.opcReply?.isOpen?.()})); await sleep(100);
        const mic = document.querySelector('.opc-reply .opc-dictation-mic');
        check(prefix+' has one mounted shared microphone',document.querySelectorAll('.opc-reply .opc-dictation-mic').length===1);
        check(prefix+' visibly names Record and refine instead of an icon alone',mic.textContent==='🎙 Record and refine',mic.textContent);
        check(prefix+' has a visible and touch-reachable idle microphone',observe(prefix+' · idle','.opc-reply .opc-dictation-mic'));
        const side = document.querySelector('.opc-reply .opc-dictation-chunk');
        check(prefix+' hides the chunk button until recording starts',side.hidden && !measure(side).visible);
        if (width===428 && attempt==='first open') {
          check('428 × 748 starts in the clean empty Two-Box state with no removed controls',
            document.querySelector('.opc-reply textarea').value==='' &&
            document.querySelector('.opc-reply .opc-plan-pills').hidden &&
            document.querySelector('.opc-reply .opc-plan-preview').hidden &&
            !document.querySelector('.opc-reply .opc-note-ras') &&
            !document.querySelector('.opc-reply .opc-reply-full') &&
            !document.querySelector('.opc-reply .opc-note-actions').hidden);
          await tap(document.querySelector('.opc-reply-help'));
          const help = document.querySelector('.opc-reply-help-sheet');
          check('Reply Help identifies Record and refine as ElevenLabs and explains Two-Box pills and Send',
            help.textContent.includes('Record and refine') && help.textContent.includes('ElevenLabs') && help.textContent.includes('Topic pills') && help.textContent.includes('Send'));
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
        await opcComposer.get().settled();
        check(prefix+' keeps plain Finish separate from Send',sends.length===0);
        await tap(document.querySelector('.opc-reply-close'));
        check(prefix+' closes through the ordinary control',!document.querySelector('.opc-reply'));
      }
      if (needMax) await tap(maxBtn);
    }
    check('Synthetic audio reaches the actual per-chunk Refine path',chunks===8 && calls>=8);

    // Multi-chunk one-pass Two-Box dictation flows across phone widths:
    // 1) finish-send: tap 📤 while last chunk is in flight -> waits for chunk, then structure -> plan -> POST /api/send
    // 2) clean-send: idle structure -> plan produces 2 planned pills -> preview/tap -> Send delivers with ZERO extra LLM calls!
    for (const width of [428,375]) for (const mode of ['finish-send','clean-send']) {
      await size(width,748);
      const name=width+' px · '+mode, beforePlans=plans.length, beforeSends=sends.length, beforePasses=passes.length, beforeTrace=trace.length;
      const openerBtn = await pickVisibleOpener();
      await tap(openerBtn, 0, { scroll: false });
      await until(()=>document.querySelector('.opc-reply'),'Reply for '+name);
      if(document.querySelector('.opc-reply textarea').value) {
        await tap(document.querySelector('.opc-reply-delete'));
        await until(()=>document.querySelector('.opc-reply textarea')?.value==='','previous reply cleared');
      }
      const mic=document.querySelector('.opc-reply .opc-dictation-mic'),side=document.querySelector('.opc-reply .opc-dictation-chunk'),
        box=document.querySelector('.opc-reply textarea'), words=[1,2,3].map(n=>'raw flow '+name+' part '+n),
        clean=words.map(text=>text.replace(/^raw /,'Clean ')+'.');
      audioReplies.push(...words);
      let modeBlocks = 1;
      planReplies.length = 0;
      const origShift = planReplies.shift.bind(planReplies);
      const setMode = m => { modeBlocks = m === 'clean-send' ? 2 : 1; };
      setMode(mode);
      window.__mrdModeBlocks = modeBlocks;
      await tap(mic); await until(()=>mic.dataset.state==='recording',name+' records');
      const speak=()=>{const pcm=new Int16Array(16000);pcm.fill(7);worklet.port.onmessage({data:pcm});};
      for (let n=0;n<2;n++) { speak(); await tap(side); await until(()=>box.value.includes(clean[n]),name+' chunk '+(n+1)); }
      check(name+' submits multiple chunks while recording continues',mic.dataset.state==='recording');
      await tap(mic); await until(()=>mic.dataset.state==='paused',name+' pauses');
      await tap(mic); await until(()=>mic.dataset.state==='recording',name+' resumes');
      holdAudio=true; holdStructure=true; holdPlan=true; releaseAudio=releaseStructure=releasePlan=null;
      speak(); await tap(mic); await until(()=>mic.dataset.state==='paused' && releaseAudio,name+' pauses with the last chunk in flight');
      // Wait for any background plan from chunks 1-2 to settle if one started during the first pause.
      if (releaseStructure) { const fn = releaseStructure; releaseStructure = null; fn(); }
      if (releasePlan) { const fn = releasePlan; releasePlan = null; fn(); }
      await sleep(40);
      const plansBeforeFinal = plans.length;
      check(name+' keeps the continuation visible and reachable',observe(name+' · continuation','.opc-reply .opc-dictation-chunk'));
      if (mode==='finish-send') {
        await tap(side);
        check(name+' does not start the final planner or Send before the last chunk returns',plans.length===plansBeforeFinal && sends.length===beforeSends);
        holdAudio=false; releaseAudio();
        await until(()=>releaseStructure,name+' waits for final structure');
        check(name+' waits for final structure before final planner or Send',plans.length===plansBeforeFinal && sends.length===beforeSends);
        holdStructure=false; releaseStructure();
        await until(()=>releasePlan,name+' waits for block planner');
        check(name+' waits for block planner before Send',plans.length===plansBeforeFinal+1 && sends.length===beforeSends);
        holdPlan=false; releasePlan();
      } else {
        await finishOnly();
        holdAudio=false; releaseAudio();
        await until(()=>releaseStructure,name+' idle structure starts');
        holdStructure=false; releaseStructure();
        await until(()=>releasePlan,name+' idle block planner starts');
        holdPlan=false; releasePlan();
        await until(()=>document.querySelectorAll('.opc-reply .opc-plan-pill').length===2,name+' renders two planned pills');
        const pillNodes=[...document.querySelectorAll('.opc-reply .opc-plan-pill')];
        check(name+' shows two selected pills, read-only preview and Send · 2',
          pillNodes.every(n=>n.dataset.selected==='true') &&
          !document.querySelector('.opc-reply .opc-plan-preview').hidden &&
          document.querySelector('.opc-reply .opc-note-save').textContent==='Send · 2');
        await tap(pillNodes[1]);
        check(name+' tapping pill 2 previews its words',document.querySelector('.opc-reply .opc-plan-dan-words').textContent.includes(clean[2]));
        if(width===428) await screenshot('reply-stage');
        const go=document.querySelector('.opc-reply .opc-note-save');
        check(name+' exposes a visible, reachable Reply Send',measure(go).visible && measure(go).reachable);
        const passesBeforeCleanSend = passes.length;
        await tap(go);
        await until(()=>sends.length===beforeSends+1,name+' clean Send delivers');
        check(name+' clean Send makes ZERO extra LLM calls',passes.length===passesBeforeCleanSend);
      }
      await until(()=>sends.length===beforeSends+1,name+' delivers through POST /api/send');
      const ownPasses=passes.slice(beforePasses), ownTrace=trace.slice(beforeTrace), sent=sends.at(-1);
      check(name+' Refines exactly its three chunks, then runs structure before plan (no second full re-refine)',
        ownPasses.filter(p=>p.kind==='refine').length===3 &&
        ownPasses.filter(p=>p.kind==='refine').every((p,n)=>p.passage===words[n]) &&
        ownTrace.lastIndexOf('structure finished') < ownTrace.lastIndexOf('plan finished'));
      check(name+' sends the replied-to summary and byte-exact words to /api/send',
        (sent.target==='role:primary' || sent.target==='session:'+sid) &&
        sent.submitted.includes('REPLY TO AN EARLIER MESSAGE') && v2Turns.some(t => sent.submitted.includes(t.item_key)) &&
        sent.submitted.includes('Summary of what I am replying to') && clean.every(text=>sent.submitted.includes(text)));
      await until(()=>!document.querySelector('.opc-reply'),name+' closes Reply on Send');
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
    check('Only the declared inert dictation, Refine/planner and /api/send routes were written',requests.every(r=>r.method==='GET' ||
      ['/api/dictation','/api/v1/chat/completions','/api/pane-activity','/api/send'].includes(r.path)) &&
      sends.length===4 && sends.every(body=>body.submitted.includes('REPLY TO AN EARLIER MESSAGE')));
    check('The actual phone initialization and Reply actions have no JavaScript errors',errors.length===0,errors);
  } catch (error) { checks.push({name:error.stack||String(error),passed:false}); }
  const failed = checks.filter(c=>!c.passed).length, results = document.createElement('pre');
  results.id='results';results.hidden=true;
  results.textContent=JSON.stringify({checks,passed:checks.length-failed,failed,observations,errors,requests,screenshots,passes,trace,clicks,
    plans:plans.length,sends,
    evidence:'Actual top-level phone composition (m.html + V2 conversation + Two-Box Reply) and trusted Chrome touch. Synthetic source, audio and provider; not physical iPhone or keyboard proof.'},null,2);
  document.body.append(results);document.body.dataset.testPassed=String(!failed);
}
mobileReplyDictationFixture();
