// [ap:BT7Y7E] non-regression 6, as Dan changed it on 2026-11-23 ([ap:09LL5Y]): the phone page opens the microphone only
// through 🎙 (dictation.js), between his two taps, and releases it at the stop. Otherwise it would compete with Wispr
// Flow for the microphone and could cut off Wispr's recording. A static check of every script the phone page and its two
// frames (Programs, View) load: no other script references getUserMedia or MediaRecorder, and dictation.js stops its
// tracks. (Its behaviour, taps to release, is tests/dictation.test.cjs.)
const {test}=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const statics=path.join(__dirname,'../static'),extension=path.join(__dirname,'../../chrome-extension/codenomad-session-watcher');
const MICROPHONE=new Set(['dictation.js']);  // the one script allowed to open it, and only on 🎙's tap
test('only 🎙 (dictation.js) in /m, /m-programs.html or /glimpse.html references getUserMedia or MediaRecorder',()=>{
  const scripts=new Set();
  for (const page of ['m.html','m-programs.html','glimpse.html'])
    for (const m of fs.readFileSync(path.join(statics,page),'utf8').matchAll(/<script[^>]*\ssrc="\/([^"?#]+)"/g)) scripts.add(m[1]);
  assert.ok(scripts.has('m.js')&&scripts.has('drafts.js')&&scripts.has('dictation.js'),'the page scripts were found: '+[...scripts].join(', '));
  for (const name of scripts) {
    const file=[path.join(statics,name),path.join(extension,name)].find(f=>fs.existsSync(f));
    if (!file) continue;  // served from another checkout (the NEXUS renderer); not this page's own code
    const text=fs.readFileSync(file,'utf8');
    if (MICROPHONE.has(name)) {
      assert.ok(/getUserMedia/.test(text)&&!/MediaRecorder/.test(text),name+' records through getUserMedia only');
      assert.ok(/getTracks\?\.\(\)[\s\S]*track\.stop\(\)/.test(text),name+' stops its tracks, releasing the microphone');
    } else assert.ok(!/getUserMedia|MediaRecorder/.test(text),name+' references the microphone');
  }
});
