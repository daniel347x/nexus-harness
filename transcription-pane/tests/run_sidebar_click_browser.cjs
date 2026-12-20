// Linux Node + scripts/headless_chrome.sh CDP for a suite that needs REAL browser mouse input: a redraw between button-down
// and button-up must be shown not to swallow the click (a scripted .click() would never model the browser's target
// loss). The fixture asks with window.mouseRequest {action:'move'|'drag'|'press'|'release', x, y, token} in page pixels;
// this dispatches that real MouseEvent and sets window.mouseApplied=token. Called by run_browser_checks.py; all page
// IO is the inert fixture server, never the production pane. The empty-Manager offer also asks for native keyboard
// activation (keyRequest) and named screenshots (shotRequest), so its repaint, focus and appearance are real browser facts.
// Pill scrolling also asks for native scroll gestures (scrollRequest), including touch panning inside the shared sheets.
const fs=require('node:fs'),path=require('node:path'),{spawn}=require('node:child_process');
const [url,receipt,profile,chromePath,suite]=process.argv.slice(2),debug=8400+Math.floor(Math.random()*500);
if(typeof chromePath==='string'&&/\.exe$/i.test(chromePath))throw Error('refusing Windows browser binary '+chromePath+'; use scripts/headless_chrome.sh');
const defaultWrapper=path.resolve(typeof __dirname==='string'?__dirname:path.dirname(process.argv[1]||'.'),'../../scripts/headless_chrome.sh');
const isWrapper=typeof chromePath==='string'&&path.basename(chromePath)==='headless_chrome.sh';
const wrapper=isWrapper?chromePath:defaultWrapper;
const chromeEnv=!isWrapper&&chromePath?{...(process.env||{}),OC_CHROME_BIN:chromePath}:process.env;
const chrome=spawn('bash',[wrapper,'--full-chrome','--disable-gpu','--no-first-run','--no-default-browser-check',
  '--remote-debugging-port='+debug,
  '--window-size='+(suite.startsWith('neon-header')?'3600,1200':'1400,1000'),'about:blank'],{stdio:'ignore',env:chromeEnv});
const sleep=ms=>new Promise(r=>setTimeout(r,ms));let ws,seq=0;const pending=new Map();
async function until(test){const end=Date.now()+30000;while(Date.now()<end){const value=await test();if(value)return value;await sleep(50);}throw Error('fixture observer timeout');}
function call(method,params={}){return new Promise((resolve,reject)=>{const id=++seq;pending.set(id,{resolve,reject});ws.send(JSON.stringify({id,method,params}));});}
async function evaluate(expression){const r=await call('Runtime.evaluate',{expression,awaitPromise:true,returnByValue:true});if(r.exceptionDetails)throw Error(JSON.stringify(r.exceptionDetails));return r.result?.value;}
async function mouse({action,x,y}){
  if(action==='move')return call('Input.dispatchMouseEvent',{type:'mouseMoved',x,y,button:'none',buttons:0});
  if(action==='drag')return call('Input.dispatchMouseEvent',{type:'mouseMoved',x,y,button:'left',buttons:1});
  if(action==='press')return call('Input.dispatchMouseEvent',{type:'mousePressed',x,y,button:'left',buttons:1,clickCount:1});
  if(action==='release')return call('Input.dispatchMouseEvent',{type:'mouseReleased',x,y,button:'left',buttons:0,clickCount:1});
  throw Error('unknown mouse action '+action);
}
(async()=>{
  let finished=false;
  try{
    const target=await until(async()=>{try{return (await (await fetch('http://127.0.0.1:'+debug+'/json')).json()).find(t=>t.type==='page');}catch{return null;}});
    ws=new WebSocket(target.webSocketDebuggerUrl);await new Promise(r=>ws.addEventListener('open',r,{once:true}));
    ws.addEventListener('message',e=>{const x=JSON.parse(e.data),p=pending.get(x.id);if(p){pending.delete(x.id);x.error?p.reject(Error(JSON.stringify(x.error))):p.resolve(x.result);}});
    await call('Page.enable');await call('Runtime.enable');await call('Page.navigate',{url});
    const deadline=Date.now()+90000;
    while(Date.now()<deadline){
      if(await evaluate('document.body?.dataset.testPassed')==='true')break;
      if(await evaluate('document.body?.dataset.testPassed')==='false'&&await evaluate('(document.getElementById("results")?.textContent||"").length>2'))break;
      const input=await evaluate('window.inputRequest?JSON.stringify(window.inputRequest):""');
      if(input){
        const {touch,token}=JSON.parse(input);
        await call('Emulation.setTouchEmulationEnabled',{enabled:touch});
        await evaluate('window.inputRequest=null;window.inputApplied='+JSON.stringify(token));
      }
      const request=await evaluate('window.mouseRequest?JSON.stringify(window.mouseRequest):""');
      if(request){
        const {action,x,y,token}=JSON.parse(request);
        await mouse({action,x,y});
        await evaluate('window.mouseRequest=null;window.mouseApplied='+JSON.stringify(token));
      }
      const key=await evaluate('window.keyRequest?JSON.stringify(window.keyRequest):""');
      const scroll=await evaluate('window.scrollRequest?JSON.stringify(window.scrollRequest):""');
      if(scroll){
        const {token,...gesture}=JSON.parse(scroll);
        await call('Emulation.setTouchEmulationEnabled',{enabled:gesture.gestureSourceType==='touch'});
        if(gesture.gestureSourceType==='touch'){
          const {x,y,xDistance=0,yDistance=0}=gesture;
          await call('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[{x,y,id:1}]});
          for(let i=1;i<=12;i++){
            await sleep(16);
            await call('Input.dispatchTouchEvent',{type:'touchMove',touchPoints:[{x:x+xDistance*i/12,y:y+yDistance*i/12,id:1}]});
          }
          await call('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]});
        }else await call('Input.synthesizeScrollGesture',gesture);
        await evaluate('window.scrollRequest=null;window.scrollApplied='+JSON.stringify(token));
      }
      if(key){
        const {key:word,code,token}=JSON.parse(key),virtual=word==='Tab'?9:word==='Enter'?13:word==='Escape'?27:32;
        await call('Input.dispatchKeyEvent',{type:'keyDown',key:word,code,windowsVirtualKeyCode:virtual,...(['Tab','Escape'].includes(word)?{}:{text:word==='Enter'?'\r':' '})});
        await call('Input.dispatchKeyEvent',{type:'keyUp',key:word,code,windowsVirtualKeyCode:virtual});
        await evaluate('window.keyRequest=null;window.keyApplied='+JSON.stringify(token));
      }
      const shot=await evaluate('window.shotRequest?JSON.stringify(window.shotRequest):""');
      if(shot){
        const {name,token}=JSON.parse(shot);
        if(!/^[a-z0-9-]+$/.test(name))throw Error('invalid fixture screenshot name');
        const image=await call('Page.captureScreenshot',{format:'png'});
        fs.writeFileSync(path.join(receipt,suite+'-'+name+'.png'),Buffer.from(image.data,'base64'));
        await evaluate('window.shotRequest=null;window.shotApplied='+JSON.stringify(token));
      }
      await sleep(30);
    }
    const dom=await evaluate('document.documentElement.outerHTML'),checks=JSON.parse(await evaluate('document.getElementById("results")?.textContent||"{}"'));
    fs.writeFileSync(path.join(receipt,suite+'.dom'),dom);
    fs.writeFileSync(path.join(receipt,suite+'.json'),JSON.stringify(checks,null,2)+'\n');
    console.log(JSON.stringify(checks));finished=true;
    if(checks.failed!==0)process.exitCode=1;
  }catch(e){
    console.error(e.stack);
    try{
      fs.writeFileSync(path.join(receipt,suite+'.json'),(await evaluate('document.getElementById("results")?.textContent||"{}"'))+'\n');
      fs.writeFileSync(path.join(receipt,suite+'.dom'),await evaluate('document.documentElement.outerHTML'));
    }catch(_){}
    process.exitCode=1;
  }finally{
    if(!finished)console.error('sidebar mouse driver did not see a finished fixture');
    try{if(ws)await call('Browser.close');}catch{}try{chrome.kill('SIGTERM');}catch{}ws?.close();
  }
})();
