// [ap:BT7Y7E] non-regression 6, as Dan changed it on 2026-11-23 ([ap:09LL5Y], Leg 2 [ap:NBTD5Y]): the phone page opens
// the microphone only through 🎙 (dictation.js), from his tap, and holds it for the page session so iOS does not announce
// every recording; it releases it when the page is hidden or goes away, when another text box takes the focus (where
// Wispr Flow may want it), when its sound ends, or after ten idle minutes. A static check of every script the phone page
// and its two frames (Programs, View) load: no other script references getUserMedia or MediaRecorder, and dictation.js
// stops its tracks. (Its behaviour, from the tap to each release, is tests/dictation.test.cjs.)
const {test}=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const statics=path.join(__dirname,'../static'),extension=path.join(__dirname,'../../chrome-extension/codenomad-session-watcher');
// conversation-selection.js: not executed here (source-text assertions only)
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
