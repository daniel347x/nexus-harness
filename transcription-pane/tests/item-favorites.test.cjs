// U18: item stars use the one marks client. Fails before the facade delegates:
// a star still posts to /api/item-stars and the module still starts its own interval.
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const marksSource=fs.readFileSync(path.join(__dirname,'../static/marks.js'),'utf8');
const starsSource=fs.readFileSync(path.join(__dirname,'../static/item-stars.js'),'utf8');
const KEY='item:opencode:ses_abcdefgh@msg_user1';

function load() {
  const requests=[];
  let intervals=0;
  const listeners={};
  const doc={
    visibilityState:'visible', body:{append(){}},
    createElement:()=>({style:{}, dataset:{}, setAttribute(){}, append(){}, hidden:true, classList:{add(){}, remove(){}}}),
    addEventListener(type, fn){ (listeners[type]||(listeners[type]=[])).push(fn); },
    removeEventListener(){},
  };
  const context={
    console, setTimeout, clearTimeout, Promise, URL, URLSearchParams, JSON, Map, Set, WeakMap, WeakSet, Object, Array,
    document: doc,
    setInterval(fn, ms){ intervals++; return intervals; },
    clearInterval(){},
    fetch: async (url, init={}) => {
      const u=new URL(url, 'http://pane.test');
      const method=init.method || 'GET';
      const body=init.body ? JSON.parse(init.body) : null;
      requests.push({method, url:u.pathname+u.search, body});
      const empty={schemaVersion:1, kind:'item-favorites', revision:'1-2', entries:{}, retainedNotes:{}, retainedNoted:{}};
      const listed={...empty, revision:'2-3', entries:{[KEY]:{kind:'message', excerpt:'hi', starred:true, pinned_at:1, note: body?.set?.[KEY]?.text || ''}}};
      if (method==='GET') return {ok:true, status:200, text:async()=>JSON.stringify(empty)};
      return {ok:true, status:200, text:async()=>JSON.stringify({...listed, outcome:'unchanged', current: body?.set?.[KEY]?.text || '', snapshotRevision:'2-3'})};
    },
  };
  context.globalThis=context;
  vm.createContext(context);
  vm.runInContext(marksSource, context, {filename:'marks.js'});
  vm.runInContext(starsSource, context, {filename:'item-stars.js'});
  return {context, requests, intervals:()=>intervals};
}

test('U18 star and note use the one marks transport, with no second cadence', async () => {
  const {context, requests, intervals}=load();
  await new Promise(resolve => setImmediate(resolve));
  const before=requests.length;
  const star=context.opcItemStars.set({key:KEY, ref:'opencode:ses_abcdefgh@0'}, true);
  const note=context.opcItemStars.saveNote(KEY, 'a note after the star');
  await star;
  await note;
  const posts=requests.slice(before).filter(row => row.method==='POST');
  assert.ok(posts.length>=2, 'star then note each post');
  assert.ok(posts.every(row => row.url.startsWith('/api/marks/item-favorites')), JSON.stringify(posts));
  assert.equal(posts.filter(row => row.url.startsWith('/api/item-stars')).length, 0);
  assert.equal(intervals(), 1, 'one cadence, the marks client\'s');
  assert.equal(posts[0].body.key, KEY);
  assert.equal(posts[0].body.starred, true);
  assert.equal(posts[1].body.key, KEY);
  assert.ok('text' in posts[1].body || 'note' in posts[1].body);
});
