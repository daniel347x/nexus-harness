// Linux Node + scripts/headless_chrome.sh CDP for a REAL phone/tablet layout: Emulation.setDeviceMetricsOverride (390×844,
// 744×1133, rotated 844×390) and touch emulation, with focus enabled so a synthetic focus behaves like the real page.
// The fixture asks for a layout with window.deviceRequest {width, height, mobile}; this applies it and resolves the
// page's deviceRequest handshake (mobile defaults true; mobile:false gives a desktop layout). window.tapAt asks for a trusted mouse click (or kind:'touch' tap) at a fixed point (the browser's own
// focus/blur and hit-testing, not element.click); count:2 repeats at the same point, and holdMs holds the last touch.
// window.wheelAt {x, y, deltaX=0, deltaY, count, interval} asks for that many trusted
// wheel events; window.gestureAt {x, y, yDistance, steps, interval} for a trusted touch drag released while still moving,
// which flings on (Chrome's own compositor momentum). window.touchDownAt {x, y} puts a trusted finger down and keeps it
// there until the page sets window.touchUpAt (true), which lifts it in place: what the page models meanwhile (a keyboard
// hiding) happens during the press. window.keyRequest {key,code,virtual,token} asks for a native key down/up.
// Optional window.screenshotRequest {name,token} captures a fixture-held state and acknowledges screenshotApplied.
// The fixture waits for this handshake before changing state; JSON geometry and hit tests remain the assertions,
// not an assumption about the headless surface's timing. Called by run_browser_checks.py; all page IO is inert.
const fs=require('node:fs'),path=require('node:path'),{spawn}=require('node:child_process');
const [url,receipt,profile,chromePath,suite]=process.argv.slice(2),debug=10000+Math.floor(Math.random()*400); // never production 9911/9899
if(typeof chromePath==='string'&&/\.exe$/i.test(chromePath))throw Error('refusing Windows browser binary '+chromePath+'; use scripts/headless_chrome.sh');
const defaultWrapper=path.resolve(typeof __dirname==='string'?__dirname:path.dirname(process.argv[1]||'.'),'../../scripts/headless_chrome.sh');
const isWrapper=typeof chromePath==='string'&&path.basename(chromePath)==='headless_chrome.sh';
const wrapper=isWrapper?chromePath:defaultWrapper;
const chromeEnv=!isWrapper&&chromePath?{...(process.env||{}),OC_CHROME_BIN:chromePath}:process.env;
const chrome=spawn('bash',[wrapper,'--full-chrome','--disable-gpu','--no-first-run','--no-default-browser-check',
  '--remote-debugging-port='+debug,'--window-size=1400,1000','about:blank'],{stdio:'ignore',env:chromeEnv});
const sleep=ms=>new Promise(r=>setTimeout(r,ms));let ws,seq=0;const pending=new Map();
async function until(test){const end=Date.now()+30000;while(Date.now()<end){const value=await test();if(value)return value;await sleep(50);}throw Error('fixture observer timeout');}
function call(method,params={}){return new Promise((resolve,reject)=>{const id=++seq;pending.set(id,{resolve,reject});ws.send(JSON.stringify({id,method,params}));});}
async function evaluate(expression){const r=await call('Runtime.evaluate',{expression,awaitPromise:true,returnByValue:true});if(r.exceptionDetails)throw Error(JSON.stringify(r.exceptionDetails));return r.result?.value;}
const metrics=(width,height,mobile=true)=>({width,height,deviceScaleFactor:2,mobile,screenWidth:width,screenHeight:height,
  screenOrientation:{type:width>=height?'landscapePrimary':'portraitPrimary',angle:width>=height?90:0}});
(async()=>{
  let finished=false;
  try{
    const target=await until(async()=>{try{return (await (await fetch('http://127.0.0.1:'+debug+'/json')).json()).find(t=>t.type==='page');}catch{return null;}});
    ws=new WebSocket(target.webSocketDebuggerUrl);await new Promise(r=>ws.addEventListener('open',r,{once:true}));
    ws.addEventListener('message',e=>{const x=JSON.parse(e.data),p=pending.get(x.id);if(p){pending.delete(x.id);x.error?p.reject(Error(JSON.stringify(x.error))):p.resolve(x.result);}});
    await call('Page.enable');await call('Runtime.enable');
    try{await call('Emulation.setFocusEmulationEnabled',{enabled:true});}catch(e){console.error('focus emulation unavailable: '+e.message);}
    await call('Emulation.setDeviceMetricsOverride',metrics(390,844));
    await call('Emulation.setTouchEmulationEnabled',{enabled:true,maxTouchPoints:5});
    await call('Page.addScriptToEvaluateOnNewDocument',{source:'window.nativeTapDriver=true;window.nativeTouchDriver=true;window.nativeWheelDriver=true;window.nativeGestureDriver=true;window.nativePressDriver=true;'});
    await call('Page.navigate',{url});
    const deadline=Date.now()+90000;
    while(Date.now()<deadline){
      if(await evaluate('document.body?.dataset.testPassed||""')==='true'){break;}
      if(await evaluate('document.body?.dataset.testPassed==="false"')){
        const failed=await evaluate(`(document.getElementById('results')?.textContent||'').length>2`);
        if(failed)break;
      }
      const request=await evaluate('window.deviceRequest?JSON.stringify(window.deviceRequest):""');
      if(request){
        const {width,height,mobile=true,token}=JSON.parse(request);
        await call('Emulation.setDeviceMetricsOverride',metrics(width,height,mobile));
        await sleep(120);
        await evaluate('window.deviceRequest=null;window.deviceApplied='+JSON.stringify(token));
      }
      const tap=await evaluate('window.tapAt?JSON.stringify(window.tapAt):""');
      if(tap){
        const {x,y,kind,count=1,holdMs=0}=JSON.parse(tap);await evaluate('window.tapAt=null');
        for(let clickCount=1;clickCount<=count;clickCount++){
          if(clickCount>1)await sleep(80);
          if(kind==='touch'){
            await call('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[{x,y,id:1}]});
            if(clickCount===count && holdMs)await sleep(holdMs);
            await call('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]});
          }else for(const type of ['mousePressed','mouseReleased'])await call('Input.dispatchMouseEvent',{
            type,x,y,button:'left',buttons:type==='mousePressed'?1:0,clickCount});
        }
        await evaluate('window.tapped=true');
      }
      const screenshot=await evaluate('window.screenshotRequest?JSON.stringify(window.screenshotRequest):""');
      if(screenshot){
        const {name,token}=JSON.parse(screenshot);
        if(!/^[a-z0-9-]+$/.test(name))throw Error('Invalid fixture screenshot name');
        const image=await call('Page.captureScreenshot',{format:'png',captureBeyondViewport:false});
        fs.writeFileSync(path.join(receipt,name+'.png'),Buffer.from(image.data,'base64'));
        await evaluate('window.screenshotRequest=null;window.screenshotApplied='+JSON.stringify(token));
      }
      const key=await evaluate('window.keyRequest?JSON.stringify(window.keyRequest):""');
      if(key){
        const {key:word,code,virtual,token}=JSON.parse(key);
        for(const type of ['keyDown','keyUp'])await call('Input.dispatchKeyEvent',{type,key:word,code,windowsVirtualKeyCode:virtual});
        await evaluate('window.keyRequest=null;window.keyApplied='+JSON.stringify(token));
      }
      const down=await evaluate('window.touchDownAt?JSON.stringify(window.touchDownAt):""');
      if(down){
        const {x,y}=JSON.parse(down);await evaluate('window.touchDownAt=null');
        await call('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[{x,y,id:1}]});
        await evaluate('window.touchedDown=true');
      }
      if(await evaluate('window.touchUpAt===true')){
        await evaluate('window.touchUpAt=null');await call('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]});
        await evaluate('window.touchedUp=true');
      }
      const wheel=await evaluate('window.wheelAt?JSON.stringify(window.wheelAt):""');
      if(wheel){
        const {x,y,deltaX=0,deltaY,count,interval}=JSON.parse(wheel);await evaluate('window.wheelAt=null');
        for(let i=0;i<count;i++){await call('Input.dispatchMouseEvent',{type:'mouseWheel',x,y,deltaX,deltaY});await sleep(interval);}
        await evaluate('window.wheeled=true');
      }
      const gesture=await evaluate('window.gestureAt?JSON.stringify(window.gestureAt):""');
      if(gesture){
        // A finger dragging yDistance px down the screen in steps, released while still moving: Chrome flings on by itself.
        const {x,y,yDistance,steps=12,interval=8}=JSON.parse(gesture);await evaluate('window.gestureAt=null');
        await call('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[{x,y,id:1}]});
        for(let i=1;i<=steps;i++){await sleep(interval);await call('Input.dispatchTouchEvent',{type:'touchMove',touchPoints:[{x,y:y+yDistance*i/steps,id:1}]});}
        await call('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]});
        await evaluate('window.gestured=true');
      }
      await sleep(40);
    }
    const dom=await evaluate('document.documentElement.outerHTML');
    const raw=await evaluate('document.getElementById("results")?.textContent||"{}"');
    const checks=JSON.parse(raw);
    fs.writeFileSync(path.join(receipt,suite+'.dom'),dom);
    fs.writeFileSync(path.join(receipt,suite+'.json'),JSON.stringify(checks,null,2)+'\n');
    console.log(JSON.stringify(checks));finished=true;
    if(checks.failed!==0)process.exitCode=1;
  }catch(e){
    console.error(e.stack);
    try{
      const raw=await evaluate('document.getElementById("results")?.textContent||"{}"');
      fs.writeFileSync(path.join(receipt,suite+'.json'),raw+'\n');
      fs.writeFileSync(path.join(receipt,suite+'.dom'),await evaluate('document.documentElement.outerHTML'));
    }catch(_){}
    process.exitCode=1;
  }finally{
    if(!finished)console.error('phone-device driver did not see a finished fixture');
    try{if(ws)await call('Browser.close');}catch{}try{chrome.kill('SIGTERM');}catch{}ws?.close();
  }
})();
