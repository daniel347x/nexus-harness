/* Shared U31 fixture utilities, never a substitute context service or page owner. */
(function(root) {
  'use strict';
  const checks=[],base=new URL('../static/',location.href);
  const safe=text=>text.replace(/<\/script/gi,'<\\/script');
  async function read(name,optional=false) {
    const response=await fetch(new URL(name,base));
    if(optional && response.status===404)return '';
    if(!response.ok)throw new Error('Fixture asset could not be read: '+name);
    return response.text();
  }
  async function sources(names) {
    return Promise.all(names.map(name=>read(name,name==='context-service.js')));
  }
  function install(texts) {
    for(const source of texts)if(source) {
      const script=document.createElement('script');script.textContent=source;document.head.append(script);
    }
  }
  function check(name,ok) {
    checks.push({name,passed:!!ok});
    if(!ok)throw new Error(name);
  }
  async function scenario(name,body) {
    const before=checks.length;
    try {await body();}
    catch(error) {
      if(checks.length===before || checks.at(-1).passed)checks.push({name:name+': '+error.message,passed:false});
    }
  }
  async function until(predicate,label) {
    for(let n=0;n<200;n++) {
      if(predicate())return;
      await new Promise(resolve=>setTimeout(resolve,10));
    }
    throw new Error('Fixture did not settle: '+label);
  }
  function done(extra={}) {
    root.testResults={passed:checks.filter(c=>c.passed).length,failed:checks.filter(c=>!c.passed).length,checks,...extra};
    document.body.dataset.testPassed=String(root.testResults.failed===0);
    document.getElementById('results').textContent=JSON.stringify(root.testResults,null,2);
  }
  const userText=body=>{
    const content=body.messages.at(-1).content;
    return typeof content==='string'?content:content.map(part=>part.text||'').join('');
  };
  root.u31Test={base,safe,read,sources,install,check,scenario,until,done,userText,
    json:(body,status=200)=>new Response(JSON.stringify(body),{status,headers:{'Content-Type':'application/json'}})};
})(globalThis);
