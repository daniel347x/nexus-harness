// Linux Node + scripts/headless_chrome.sh CDP for real frames/native dialogs and REAL input (a trusted click places a caret;
// a scripted one does not). The page asks with window.tapAt = {x, y} (page pixels); this clicks there and sets
// window.tapped. Called by run_browser_checks.py; all page IO is the inert fixture server.
const fs=require('node:fs'),path=require('node:path'),{spawn}=require('node:child_process');
const [url,receipt,profile,chromePath,suite,observerMs]=process.argv.slice(2),debug=9400+Math.floor(Math.random()*499); // never production 9899
if(typeof chromePath==='string'&&/\.exe$/i.test(chromePath))throw Error('refusing Windows browser binary '+chromePath+'; use scripts/headless_chrome.sh');
const defaultWrapper=path.resolve(typeof __dirname==='string'?__dirname:path.dirname(process.argv[1]||'.'),'../../scripts/headless_chrome.sh');
const isWrapper=typeof chromePath==='string'&&path.basename(chromePath)==='headless_chrome.sh';
const wrapper=isWrapper?chromePath:defaultWrapper;
const chromeEnv=!isWrapper&&chromePath?{...(process.env||{}),OC_CHROME_BIN:chromePath}:process.env;
const chrome=spawn('bash',[wrapper,'--full-chrome','--disable-gpu','--no-first-run','--no-default-browser-check',
  '--remote-debugging-port='+debug,'--window-size=1400,1000','about:blank'],{stdio:'ignore',env:chromeEnv});
const sleep=ms=>new Promise(r=>setTimeout(r,ms));let ws,seq=0;const pending=new Map();
async function until(test,ms=30000){const end=Date.now()+ms;while(Date.now()<end){const value=await test();if(value)return value;await sleep(50);}throw Error('fixture observer timeout');}
function call(method,params={}){return new Promise((resolve,reject)=>{const id=++seq;pending.set(id,{resolve,reject});ws.send(JSON.stringify({id,method,params}));});}
async function evaluate(expression){const r=await call('Runtime.evaluate',{expression,returnByValue:true,awaitPromise:true});if(r.exceptionDetails)throw Error(JSON.stringify(r.exceptionDetails));return r.result.value;}
(async()=>{
  try{
    const target=await until(async()=>{try{return (await (await fetch('http://127.0.0.1:'+debug+'/json')).json()).find(t=>t.type==='page');}catch{return null;}});
    ws=new WebSocket(target.webSocketDebuggerUrl);await new Promise(r=>ws.addEventListener('open',r,{once:true}));
    ws.addEventListener('message',e=>{const x=JSON.parse(e.data),p=pending.get(x.id);if(p){pending.delete(x.id);x.error?p.reject(Error(JSON.stringify(x.error))):p.resolve(x.result);}
      if(suite==='phone-running'&&x.method==='Runtime.consoleAPICalled')fs.appendFileSync(path.join(receipt,suite+'-events.jsonl'),JSON.stringify(x.params)+'\n');});
    await call('Page.enable');await call('Runtime.enable');
    // These fixtures' draft.focus() needs a focused document to deliver the shell's native focus event.
    if(suite==='phone-manager'||suite==='item-stars'||suite==='phone-top-row')await call('Emulation.setFocusEmulationEnabled',{enabled:true});
    await call('Page.navigate',{url});
    await until(async()=>{
      if(await evaluate('document.body?.dataset.testPassed'))return true;
      const at=await evaluate('window.tapAt?JSON.stringify(window.tapAt):""');
      if(at){
        const {x,y}=JSON.parse(at);await evaluate('window.tapAt=null');
        for(const type of ['mousePressed','mouseReleased'])await call('Input.dispatchMouseEvent',{type,x,y,button:'left',buttons:type==='mousePressed'?1:0,clickCount:1});
        await evaluate('window.tapped=true');
      }
      return false;
    },Number(observerMs)||30000);
    const dom=await evaluate('document.documentElement.outerHTML'),checks=await evaluate('JSON.parse(document.getElementById("results").textContent)');
    fs.writeFileSync(path.join(receipt,suite+'.dom'),dom);
    fs.writeFileSync(path.join(receipt,suite+'.json'),JSON.stringify(checks,null,2)+'\n');
    console.log(JSON.stringify(checks));if(checks.failed!==0)process.exitCode=1;
  }catch(e){
    console.error(e.stack);process.exitCode=1;
    // A measurement that outlives the observer is not a pass, but its completed raw observations must not disappear.
    if(ws)try{
      const partial=await evaluate('({evidence:window.conversationFixtureEvidence||null,results:document.getElementById("results")?.textContent||null})');
      fs.writeFileSync(path.join(receipt,suite+'-partial.json'),JSON.stringify({error:String(e.stack||e),...partial},null,2)+'\n');
    }catch(readError){console.error('partial fixture evidence unavailable: '+readError);}
  }
  finally{try{if(ws)await call('Browser.close');}catch{}try{chrome.kill('SIGTERM');}catch{}ws?.close();}
})();
