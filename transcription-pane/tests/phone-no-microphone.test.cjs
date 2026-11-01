// [ap:BT7Y7E] non-regression 6: the phone page never opens the microphone. On an iPhone it would compete with Wispr Flow for
// it and could cut off Wispr's recording; the page shows no recording indicator either. A static check of every script the
// phone page and its two frames (Programs, View) load.
const {test}=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const statics=path.join(__dirname,'../static'),extension=path.join(__dirname,'../../chrome-extension/codenomad-session-watcher');
test('no script /m, /m-programs.html or /glimpse.html loads references getUserMedia or MediaRecorder',()=>{
  const scripts=new Set();
  for (const page of ['m.html','m-programs.html','glimpse.html'])
    for (const m of fs.readFileSync(path.join(statics,page),'utf8').matchAll(/<script[^>]*\ssrc="\/([^"?#]+)"/g)) scripts.add(m[1]);
  assert.ok(scripts.has('m.js')&&scripts.has('drafts.js'),'the page scripts were found: '+[...scripts].join(', '));
  for (const name of scripts) {
    const file=[path.join(statics,name),path.join(extension,name)].find(f=>fs.existsSync(f));
    if (!file) continue;  // served from another checkout (the NEXUS renderer); not this page's own code
    const text=fs.readFileSync(file,'utf8');
    assert.ok(!/getUserMedia|MediaRecorder/.test(text),name+' references the microphone');
  }
});
