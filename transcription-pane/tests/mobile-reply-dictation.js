/* Full m.html composition at top level, in its real script order, with closed in-memory IO and synthetic audio.
 * Production scripts and the Reply entry point are not rewritten or called directly. Native touches use the
 * ordinary Manager chip and chat-turn Reply, then hit-test the controls in their recording states. */
async function mobileReplyDictationFixture() {
  'use strict';
  const H = ConversationHarness, assetFetch = window.fetch.bind(window), base = new URL('../static/', location.href);
  const shared = new URL('../../chrome-extension/codenomad-session-watcher/', base);
  const checks = [], errors = [], observations = [], requests = [], screenshots = [], source = H.makeScaleFixture({source:'host-stored',rows:18});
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
  let token = 0, captured = 0, worklet = null, calls = 0, chunks = 0;
  const ask = async (key, value, response) => {
    window[key] = value; await until(response, 'Native device action'); window[key] = null;
  };
  const size = async (width, height) => {
    const current = ++token;
    await ask('deviceRequest', {width,height,mobile:true,token:current}, () => window.deviceApplied === current);
    await sleep(120);
  };
  const tap = async node => {
    node.scrollIntoView({block:'nearest'}); await sleep(80);
    const r = node.getBoundingClientRect(); window.tapped = false;
    await ask('tapAt', {x:r.x+r.width/2,y:r.y+r.height/2,kind:'touch'}, () => window.tapped);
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
      if (url.pathname === '/api/dictation') { chunks++; return new Response(JSON.stringify({text:'a raw dictated chunk',seconds:.1})); }
      if (url.origin === 'https://openrouter.ai') {
        calls++;
        return new Response(JSON.stringify({choices:[{finish_reason:'stop',message:{
          content:String(options.body).includes('STRUCTURE MODE') ? '[]' : 'A dictated reply chunk.'}}]}));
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
            document.querySelector('.opc-reply textarea').dataset.holding==='false' &&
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
        check(prefix+' shows plain Finish while paused',mic.textContent==='▶' && !side.hidden && side.textContent==='■' && side.title.startsWith('Finish:'));
        if (width===428 && attempt==='first open') await screenshot('paused');
        await tap(document.querySelector('.opc-reply .opc-dictation-chunk')); await until(()=>mic.dataset.state==='idle','Plain Finish');
        await tap(document.querySelector('.opc-reply-close'));
        check(prefix+' closes through the ordinary control',!document.querySelector('.opc-reply'));
      }
    }
    check('Synthetic audio reaches the actual per-chunk Refine path',chunks===8 && calls>=8);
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
    check('No Send, launch, mark or note write was attempted',requests.every(r=>r.method==='GET' ||
      r.path==='/api/dictation' || r.path==='/api/v1/chat/completions' || r.path==='/api/pane-activity'));
    check('The actual phone initialization and Reply actions have no JavaScript errors',errors.length===0);
  } catch (error) { checks.push({name:error.stack||String(error),passed:false}); }
  const failed = checks.filter(c=>!c.passed).length, results = document.createElement('pre');
  results.id='results';results.hidden=true;
  results.textContent=JSON.stringify({checks,passed:checks.length-failed,failed,observations,errors,requests,screenshots,
    evidence:'Actual top-level phone composition and trusted Chrome touch. Synthetic source, audio and provider; not physical iPhone or keyboard proof.'},null,2);
  document.body.append(results);document.body.dataset.testPassed=String(!failed);
}
mobileReplyDictationFixture();
