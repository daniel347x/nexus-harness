// History and live readers share seen-latest.js's round ledger. No browser, archive or favorite files are touched.
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const source=fs.readFileSync(process.env.SEEN_LATEST_TEST_SOURCE || path.join(__dirname,'../static/seen-latest.js'),'utf8');
const plain=value=>JSON.parse(JSON.stringify(value));
function fixture() {
  const win={IntersectionObserver:class {observe() {}},frameElement:null};
  const doc={hidden:false,defaultView:win},viewport={ownerDocument:doc,getClientRects:()=>[{}]};
  const ctx={setTimeout,clearTimeout};vm.runInNewContext(source,ctx);
  const tracker=ctx.opcSeenLatest.create(viewport);
  const read=(items,extra={})=>tracker.rounds('conversation',items,{epoch:'archive-1',history:'claude',end:false,...extra});
  return {read,tracker,lib:ctx.opcSeenLatest};
}
const rows=spec=>spec.map((over,seq)=>({seq,uuid:'row-'+seq,time:1000+seq,kind:'assistant',text:'',calls:0,partial:false,shown:true,...over}));
const ended=s=>s.rounds.map(entry=>entry.info.receipt);
const quiet=s=>{assert.equal(s.total,0);assert.equal(s.above,0);assert.equal(s.below,0);assert.equal(s.streaming,false);assert.equal(s.live,null);assert.equal(s.first,null);assert.ok(s.rounds.every(e=>e.read===null));};  // no read store: nothing unread, never seen by being read

test('History Claude: every assistant text message is a round, including text beside calls',()=>{
  const f=fixture(),items=rows([
    {kind:'user',text:'First question'}, {text:'Working',calls:2}, {text:'First answer'},
    {kind:'user',text:'Second question'}, {text:'Not settled',partial:true}, {text:''}, {text:'Second answer'},
    {kind:'user',text:'Unanswered tail'}, {text:'Still working',calls:1}
  ]);
  const s=f.read(items,{end:true});
  assert.deepEqual(plain(ended(s)),[1,2,4,6,8]);assert.deepEqual(plain(s.rounds.map(e=>e.info.tools)),[2,0,0,0,1]);
  assert.deepEqual(plain(s.rounds.map(e=>e.info.you.map(m=>m.seq))),[[0],[],[3],[],[7]]);quiet(s);
});

test('History Claude: the next user or task closes an interrupted run, without inventing an under-way round',()=>{
  const f=fixture(),items=rows([
    {kind:'user',text:'Interrupted question'}, {text:'Interrupted work',calls:1},
    {kind:'user',text:'Recovery question'}, {text:'Recovery answer'},
    {kind:'user',text:'Another interrupted question'}, {text:'More work',calls:1},
    {kind:'task',text:'<task-notification>finished</task-notification>',shown:false}, {text:'Task answer'},
    {kind:'user',text:'[Request interrupted by user]'}, {text:'No response requested.'}
  ]);
  const s=f.read(items);
  assert.deepEqual(plain(ended(s)),[1,3,5,7,9]);assert.deepEqual(plain(s.rounds.map(e=>e.info.final)),[true,true,true,true,true]);quiet(s);
});

test('History OpenCode: stored turnEnd retains run facts, not a filter that hides intermediate messages',()=>{
  const f=fixture(),items=rows([
    {kind:'user',text:'First'}, {text:'A text-only intermediate step'},
    {kind:'user',text:'A steer inside the same round'}, {text:'Work',calls:2}, {text:'Final',turnEnd:'succeeded'},
    {kind:'synthetic',text:'OpenCode · synthetic\n<shell command="make">',shown:false},
    {text:'Interrupted work',calls:1}, {text:'',shown:false,turnEnd:'cancelled'},
    {kind:'user',text:'Last'}, {text:'Last answer',turnEnd:'succeeded'}
  ]);
  const s=f.read(items,{history:'opencode'});
  assert.deepEqual(plain(ended(s)),[1,3,4,6,9]);assert.deepEqual(plain(s.rounds.map(e=>e.info.you.map(m=>m.seq))),[[0],[2],[],[],[8]]);
  assert.equal(s.rounds[3].info.seq,6);assert.equal(s.rounds[3].info.star,null);quiet(s);
});

test('History OpenCode: a marker-less older body falls back to replies, not user-turn cuts',()=>{
  const s=fixture().read(rows([
    {kind:'user',text:'First'}, {text:'Work',calls:1}, {kind:'user',text:'Steer'},
    {text:'Still work',calls:1}, {text:'Final'}, {text:'Background answer'}
  ]),{history:'opencode'});
  assert.deepEqual(plain(ended(s)),[1,3,4,5]);assert.deepEqual(plain(s.rounds.map(e=>e.info.you.map(m=>m.seq))),[[0],[2],[],[]]);quiet(s);
});

test('History OpenCode: an earlier outline marker never removes a visible message on repaint',()=>{
  const f=fixture(),items=rows([
    {kind:'user',text:'Opening'}, {text:'Opening answer',turnEnd:'succeeded'},
    {text:'Intermediate text, its own round'}, {text:'Text beside a tool',calls:1}, {text:'Final',turnEnd:'succeeded'}
  ]);
  assert.deepEqual(plain(ended(f.read(items.slice(2,3),{history:'opencode'}))),[2]);
  const outline={epoch:'archive-1',end:items.length,items};
  for(let i=0;i<3;i++) {
    const s=f.read(items.slice(2,3),{history:'opencode',outline});
    assert.deepEqual(plain(ended(s)),[1,2,3,4]);assert.deepEqual(plain(s.rounds.map(e=>e.id)),['row-1','row-2','row-3','row-4']);quiet(s);
  }
  assert.deepEqual(plain(ended(f.read(items.slice(2,3),{history:'opencode'}))),[1,2,3,4],'the ledger retains every message outside the resident window');
});

test('History: re-archiving starts the positional map afresh, without changing any item star',()=>{
  const f=fixture(),star={key:'claude:message:native-id',ref:'archived-native-ref'},items=rows([
    {kind:'user',text:'Question'}, {text:'Answer',star}, {kind:'user',text:'Later question'}, {text:'Later answer'}
  ]);
  assert.equal(f.read(items).rounds.length,2);
  const changed=f.read(items.slice(0,2),{epoch:'archive-2'});
  assert.equal(changed.rounds.length,1);assert.equal(changed.rounds[0].info.star,star);assert.deepEqual(star,{key:'claude:message:native-id',ref:'archived-native-ref'});quiet(changed);
});

test('Live: each settled message is a round before the receipt; a partial message remains under way',()=>{
  const f=fixture(),items=rows([
    {kind:'user',text:'Question'}, {text:'Intermediate text',turnEnd:'succeeded'}, {text:'Work',calls:2},
    {text:'Final answer'}, {kind:'result',receipt:{subtype:'success'},shown:false},
    {kind:'user',text:'Next question'}, {text:'Streaming work',calls:1,partial:true}
  ]);
  const s=f.read(items,{history:null,end:true});
  assert.deepEqual(plain(ended(s)),[1,2,3]);assert.equal(s.rounds[0].id,'row-1');assert.equal(s.rounds[1].info.tools,2);
  assert.equal(s.rounds[2].info.seq,3);assert.equal(s.streaming,true);assert.equal(s.live.tools,1);
  const unmanaged=fixture().read(items.slice(0,4),{history:null,end:true});
  assert.equal(unmanaged.rounds.length,3,'stored messages do not wait for a whole-turn receipt');assert.equal(unmanaged.streaming,false);
});

for(const backend of ['claude','opencode'])test('History '+backend+': each round keeps its own native message star, including prose beside calls',()=>{
  const user=Object.freeze({key:backend+':native-user-id',ref:'history-user-ref'}),reply=Object.freeze({key:backend+':native-assistant-id',ref:'history-reply-ref'});
  const working=Object.freeze({key:backend+':native-working-message-id',ref:'history-working-ref'}),notice=Object.freeze({key:'not-a-message',ref:'not-a-message-ref'});
  const s=fixture().read(rows([
    {kind:'user',text:'Dan’s message',star:user}, {kind:'synthetic',text:'OpenCode · synthetic\nnotice',star:notice,shown:false},
    {text:'Work with calls',calls:1,star:working}, {text:'Final reply',star:reply,...(backend==='opencode'?{turnEnd:'succeeded'}:{})}
  ]),{history:backend});
  assert.equal(s.rounds.length,2);const [first,last]=s.rounds.map(e=>e.info);
  assert.equal(first.star,working);assert.equal(last.star,reply);assert.equal(first.you.length,1);assert.equal(first.you[0].star,user);
  assert.equal(last.you.length,0);assert.deepEqual(plain([first.star,last.star,first.you[0].star]),[working,reply,user]);quiet(s);
});

test('History Claude: raw task-notification summaries label the wake without a receipt or a second task store',()=>{
  const items=rows([
    {kind:'task',text:'<task-notification>\n<task-id>task-1</task-id>\n<summary>Background command &quot;archive check&quot; completed (exit code 0)</summary>\n</task-notification>',shown:false},
    {text:'Task reply'}
  ]);
  const s=fixture().read(items);
  assert.equal(s.rounds.length,1);assert.deepEqual(plain(s.rounds[0].info.wake),{icon:'⚙',kind:'task',label:'archive check'});
  assert.equal(s.rounds[0].info.you.length,0);quiet(s);
});

test('History OpenCode: stored notice labels reuse the existing shell/timer and subagent wake labels',()=>{
  const s=fixture().read(rows([
    {kind:'synthetic',text:'OpenCode · synthetic\n<shell command="bash /work/oc.sh timer --label &quot;year end&quot;">',shown:false},
    {text:'Timer reply',turnEnd:'succeeded'},
    {kind:'synthetic',text:'OpenCode · synthetic\n<subagent description="Archive &amp; review">',shown:false},
    {text:'Worker reply',turnEnd:'succeeded'}
  ]),{history:'opencode'});
  assert.deepEqual(plain(s.rounds.map(e=>e.info.wake)),[{icon:'⏱',kind:'shell',label:'year end'},{icon:'🤖',kind:'subagent',label:'Archive & review'}]);quiet(s);
});

test('Live: task wake labels still use receipt origins and the live labelled task rows, not History XML',()=>{
  const make=text=>fixture().read(rows([
    {kind:'task',runId:'task-1',text,shown:false}, {text:'Task reply'},
    {kind:'result',receipt:{origin:{kind:'task-notification',runId:'task-1'},subtype:'success'},shown:false}
  ]),{history:null});
  assert.deepEqual(plain(make('description: Live task\nsummary: completed').rounds[0].info.wake),{icon:'⚙',kind:'task',label:'Live task'});
  assert.deepEqual(plain(make('<summary>Background command &quot;archive check&quot; completed</summary>').rounds[0].info.wake),{icon:'⚙',kind:'task',label:'Background command'});
});

for(const history of [null,'claude','opencode'])test('Message rounds '+(history || 'live')+': long text beside calls and a one-word reply each have independent widgets and read keys',()=>{
  const f=fixture(),long=Object.freeze({key:'item:conversation@long',ref:'long-ref'}),short=Object.freeze({key:'item:conversation@short',ref:'short-ref'});
  const items=rows([
    {kind:'user',text:'Give me the answer, then save it.'},
    {text:'Here is the important answer.\n\n'+'A useful paragraph with the actual findings. '.repeat(80)+'The answer ends here.',calls:1,star:long},
    {text:'',calls:2}, {text:'',thinking:true}, {text:' \n\t'},
    {text:'Unknown part metadata, not assistant prose',isMeta:true,star:{key:'item:conversation@meta'}},
    {text:'Saved.',star:short,...(history==='opencode'?{turnEnd:'succeeded'}:{})},
    ...(history?[]:[{kind:'result',shown:false,receipt:{subtype:'success'}}])
  ]);
  const reads={available:true,isRead:key=>key!==long.key},s=f.read(items,{history,reads,end:true});
  assert.equal(s.rounds.length,2);assert.equal(s.total,1);assert.equal(s.first,long.key);
  assert.deepEqual(plain(s.rounds.map(e=>[e.id,e.info.seq,e.info.uuid,e.info.star,e.info.readKey,e.read])),[
    [long.key,1,'row-1',long,long.key,false],[short.key,6,'row-6',short,short.key,true]
  ]);
  assert.equal(s.rounds[0].info.reply.tail.endsWith('The answer ends here.'),true);
  assert.equal(s.rounds[1].info.reply.head,'Saved.');assert.equal(s.rounds.every(e=>e.info.final),true);
  assert.equal(f.lib.unread(items,{history,reads}),s.total);
  assert.deepEqual(plain(s.rounds.flatMap(e=>e.info.you.map(m=>m.seq))),[0]);
});

test('Message rounds live: settlement, later calls, a closing reply and its receipt never replace the earlier message',()=>{
  const f=fixture(),items=rows([{kind:'user',text:'Question'},{text:'Answer while it streams',partial:true}]);
  let s=f.read(items,{history:null,end:true});assert.equal(s.rounds.length,0);assert.equal(s.live.reply.uuid,'row-1');
  items[1]={...items[1],partial:false,star:{key:'item:conversation@first',ref:'first-ref'}};
  s=f.read(items,{history:null,end:true});const first=s.rounds[0];assert.equal(first.id,items[1].star.key);assert.equal(s.live,null);
  items.push(...rows([{text:'',calls:1},{text:'Done.',star:{key:'item:conversation@last',ref:'last-ref'}}]).map((r,i)=>({...r,seq:i+2,uuid:'row-'+(i+2)})));
  s=f.read(items,{history:null,end:true});assert.equal(s.rounds.length,2);assert.equal(s.rounds[0],first);
  items.push({seq:4,uuid:'receipt',kind:'result',shown:false,receipt:{subtype:'success'}});
  s=f.read(items,{history:null,end:true});assert.equal(s.rounds.length,2);assert.equal(s.rounds[0],first);
  assert.equal(first.info.star,items[1].star);assert.equal(first.info.uuid,'row-1');assert.equal(s.rounds[1].info.uuid,'row-3');
});

test('Message rounds: textless completed calls, thinking and whitespace never invent an assistant reply',()=>{
  const f=fixture(),items=rows([{kind:'user',text:'Question'},{text:'',calls:2},{text:'',thinking:true},{text:' \t\n'},
    {kind:'result',shown:false,receipt:{subtype:'success'}}]);
  const s=f.read(items,{history:null,end:true});assert.equal(s.rounds.every(e=>!e.info.reply && !e.info.readKey && !e.info.star),true);
  assert.equal(s.streaming,false);assert.deepEqual(plain(s.rounds.flatMap(e=>e.info.you.map(m=>m.seq))),[0]);
});

test('Message rounds live: native block replacements keep one item identity and never retain a stale completed copy',()=>{
  const f=fixture(),star={key:'item:conversation@native-message',ref:'message-ref'},items=rows([
    {kind:'user',text:'Question'},{text:'The text block has landed',star}
  ]);
  const read=()=>f.read(items,{history:null,end:true,reads:{available:true,isRead:()=>false}});
  let s=read();const first=s.rounds[0];assert.equal(first.id,star.key);assert.equal(s.total,1);
  items[1]={...items[1],uuid:'final-tool-block',calls:1};s=read();
  assert.equal(s.rounds.length,1);assert.equal(s.rounds[0],first);assert.equal(first.info.uuid,'final-tool-block');
  items[1]={...items[1],partial:true,star:null};s=read();
  assert.equal(s.rounds.length,0);assert.equal(s.total,0);assert.equal(s.live.reply.uuid,'final-tool-block');
  items[1]={...items[1],uuid:'settled-message',partial:false,star};s=read();
  assert.equal(s.rounds.length,1);assert.equal(s.rounds[0].id,star.key);assert.equal(s.total,1);
});

test('Message rounds: repeated native message keys count once in both the ledger and the Programs unread count',()=>{
  const f=fixture(),star={key:'item:conversation@same-message'},items=rows([
    {text:'An earlier representation',time:100,star},{text:'The latest representation',time:200,star},
    {kind:'result',shown:false,receipt:{subtype:'success'}}
  ]),reads={available:true,isRead:(key,time)=>time<150};
  const s=f.read(items,{history:null,end:true,reads});
  assert.equal(s.rounds.length,1);assert.equal(s.total,1);assert.equal(f.lib.unread(items,{reads}),s.total);
});

test('Conversation controls: one shared read-reply index includes text beside tools without defining new rounds',()=>{
  const f=fixture(),withTools={key:'item:conversation@tools-message'},ordinary={key:'item:conversation@ordinary-message'},items=rows([
    {kind:'user',text:'Question'},{text:'An answer beside a call',calls:1,star:withTools},
    {text:'',calls:1},{text:'An ordinary answer',star:ordinary},{kind:'result',shown:false,receipt:{subtype:'success'}}
  ]),reads={available:true,isRead:key=>key===ordinary.key};
  const s=f.read(items,{history:null,end:true,reads}),index=f.lib.readReplies(s);
  assert.deepEqual([...index.keys()],[withTools.key,ordinary.key]);
  assert.equal(index.get(withTools.key),s.rounds[0]);assert.equal(index.get(withTools.key).read,false);
  assert.equal(index.get(ordinary.key),s.rounds[1]);assert.equal(index.get(ordinary.key).read,true);
  assert.equal(f.lib.readReplies(f.read(items,{history:null,end:true})).size,0,'a conversation without read state gains no read controls');
  assert.equal(f.lib.readReplies(null).size,0);assert.equal(s.rounds.length,2);
});

// Message-model restatement of U09's two cases. The metadata row is never an entry, a reply or a read key;
// the answer's entry keeps its key and time; unread counts ignore the metadata row.
const answerStar={key:'item:claude:cc-fixture@answer',ref:'answer-ref'};
function metaKept(history, items) {
  const reads={available:true,isRead:()=>false},s=fixture().read(items,{history,end:true,reads});
  assert.equal(s.rounds.length,1,'a metadata row is never an entry');
  const entry=s.rounds[0];
  assert.equal(entry.id,answerStar.key);
  assert.equal(entry.info.readKey,answerStar.key,'a metadata row does not take the read key');
  assert.equal(entry.info.readTime,1700,'the answer keeps its time');
  assert.equal(entry.info.star,answerStar);
  assert.equal(entry.info.reply.star,answerStar);
  assert.equal(entry.info.reply.head,'Genuine answer');
  assert.equal(s.rounds.some(e=>String(e.info?.reply?.head || '').includes('unknown part') || String(e.info?.reply?.head || '').includes('labelled detail')),false);
  assert.equal(s.total,1,'unread counts the answer and ignores the metadata row');
  assert.equal(fixture().lib.unread(items,{history,reads}),1);
  assert.deepEqual([...fixture().lib.readReplies(s).keys()],[answerStar.key],'a metadata row gains no read control');
  return s;
}
test('U09 live: assistant isMeta after the answer is not an entry and the answer keeps its read key',()=>{
  metaKept(null,rows([
    {kind:'user',text:'Dan asks'},
    {text:'Genuine answer',star:answerStar,time:1700},
    {text:'OpenCode · unknown part · future\nlabelled detail',isMeta:true,originKind:'future-part',time:1800},
    {kind:'result',receipt:{subtype:'success'},shown:false}
  ]));
});
test('U09 History: metadata beside a tool-ended answer is not an entry, a reply or a read key',()=>{
  for (const history of ['claude','opencode']) metaKept(history,rows([
    {kind:'user',text:'Dan asks'},
    {text:'Genuine answer',star:answerStar,calls:1,time:1700},
    {text:'Claude isMeta record\nlabelled detail',isMeta:true,originKind:'unknown',time:1800,...(history==='opencode'?{turnEnd:'succeeded'}:{})}
  ]));
});

test('U24: projected answer keeps its read witness past metadata and receipt', () => {
  const asset = path.join(__dirname, '../static/conversation-row.js');
  assert.ok(fs.existsSync(asset), 'interface absent: conversation-row.js');
  const {projectEvent} = require(asset);
  assert.equal(typeof projectEvent, 'function', 'interface absent: projectEvent export');
  const reads = {available:true, isRead:() => false};
  const realAnswer = 'Genuine answer 🌱';
  const key = 'item:claude:cc-fixture@projected-answer';
  const stamp = {key, ref:'projected-ref'};
  const call = {block:1, id:'toolu_read', callRef:'call-read', name:'Read', status:'stored'};
  const user = {kind:'user', semanticKind:'user', text:'Question', time:1600};
  const metadata = [
    {kind:'assistant', isMeta:true, semanticKind:'meta', originKind:'future-part', text:'**Recorded detail**', time:1800},
    {kind:'user', isMeta:true, semanticKind:'meta', originKind:'replay', text:'**Replay detail**', time:1900}
  ];
  const receipt = {subtype:'success', is_error:false};
  const end = {kind:'result', semanticKind:'receipt', text:realAnswer, time:2000, receipt};
  function project(input, backend, history, outline = false) {
    return input.map(({text, kind, semanticKind, isMeta, originKind, ...event}, seq) => {
      const hasProse = (semanticKind === 'user' || semanticKind === 'assistant') && !!text;
      const names = {uuid:'u24-row-'+seq, recordRef:'r24-'+seq, seq, kind, isMeta, text, textBytes:Buffer.byteLength(text)};
      const facts = projectEvent(outline ? {...names, ...event,
        calls:event.calls?.map(({id, block, name, star})=>({id, block, name, star}))} :
        {...names, ...event, rowId:names.uuid, semanticKind, originKind, prose:{availability:'stored', hasProse}}, {backend, history});
      return {...facts.round, seq, shown:facts.round.content};
    });
  }
  const partial = {kind:'assistant', semanticKind:'assistant', text:'Genuine', partial:true, time:1699, calls:[call]};
  const final = {...partial, partial:false, text:realAnswer, time:1700, star:stamp};
  const live = fixture();
  const liveOptions = {history:null, end:true, reads};
  let state = live.read(project([user, partial], 'claude', false), liveOptions);
  assert.equal(state.rounds.length, 0);
  assert.equal(state.live.reply.uuid, 'u24-row-1');
  const liveItems = project([user, final, ...metadata, end], 'claude', false);
  state = live.read(liveItems, liveOptions);
  assert.deepEqual(plain(state.rounds.map(e=>[e.info.readKey, e.info.readTime, e.info.reply.head])), [[key, 1700, realAnswer]]);
  assert.deepEqual(plain(state.rounds.flatMap(e=>e.info.you.map(m=>m.seq))), [0]);
  assert.deepEqual(liveItems.at(-1).receipt, receipt);
  assert.equal(liveItems.at(-1).star, null);
  assert.equal(live.lib.unread(liveItems, {reads}), 1);
  for (const backend of ['claude', 'opencode']) for (const marker of [null, 'succeeded']) {
    const earlier = {...final,text:'An earlier genuine reply',time:1650,star:{key:'item:claude:cc-fixture@earlier',ref:'earlier-ref'}};
    const archived = [user, earlier, {...final, ...(marker ? {turnEnd:marker} : {})}, ...metadata];
    const full = project(archived, backend, true);
    const lean = project(archived, backend, true, true); // Compare the read facts, not History transport support for lean.
    for (const items of [full, lean]) {
      const view = fixture().read(items, {history:backend, end:true, reads});
      assert.deepEqual(plain(view.rounds.map(e=>[e.info.readKey, e.info.readTime])), [[earlier.star.key, 1650], [key, 1700]]);
      assert.deepEqual(plain(view.rounds.flatMap(e=>e.info.you.map(m=>m.seq))), [0]);
      assert.equal(items[2].turnEnd, marker);
      assert.equal(items.some(item=>item.kind==='result' || item.receipt), false);
    }
  }
});

function projectedRound(event, seq, backend, history = false) {
  const {projectEvent} = require('../static/conversation-row.js');
  const {round, rowId, semanticKind, prose} = projectEvent(event, {backend, history});
  return {...round, seq, rowId, semanticKind, hasProse: prose.hasProse, shown: round.content};
}

test('P4.8 final genuine prose and text beside calls keep distinct stamped replies', () => {
  const {makeScaleFixture} = require('./conversation-harness.cjs');
  const [ask, withWords, closing,, tool,,,,, receipt] = makeScaleFixture({source:'host-stored', rows:10}).events;
  // A call can still be gathering input; it has no call stamp yet. The message's
  // own stamp comes from the unchanged fixture wire item.
  const beside = {...withWords, calls:[{...tool.calls[0], status:'not-final-fragment', star:undefined}]};
  const done = {...closing, text:'Saved.', textBytes:6};
  const details = {...tool, text:'', textBytes:0};
  const reads = {available:true, isRead:key=>key===closing.star.key};
  for (const history of [null, 'claude', 'opencode']) {
    const events = [ask, beside, details, {...done, ...(history==='opencode' ? {turnEnd:'succeeded'} : {})}, ask];
    if (!history) events.push(receipt);
    const f = fixture(), s = f.read(events.map((e,i)=>projectedRound(e,i,history || 'claude',!!history)), {history, reads, end:true});
    const represented = s.rounds.filter(e=>e.info.readKey);
    assert.deepEqual(plain(represented.map(e=>[e.info.readKey,e.info.readTime,e.read])),
      [[withWords.star.key,withWords.time,false],[closing.star.key,closing.time,true]]);
    assert.equal(s.total,1);
    assert.ok(represented[0].info.tools > 0);
    assert.equal(represented[1].info.reply.head,'Saved.');
    assert.ok(s.rounds.filter(e=>!e.info.readKey).every(e=>!e.info.reply));
  }
});

test('P4.12 MN9 metadata after an answer does not change its key', () => {
  const {events} = require('./opencode-conversation-events.json');
  const answer = events[17], notice = events[9];
  const f=fixture(), reads={available:true,isRead:()=>false};
  const rows=[answer,notice,events[18]].map((e,i)=>projectedRound(e,i,'opencode'));
  const s=f.read(rows,{history:null,reads});
  assert.equal(s.rounds.length,1);
  assert.deepEqual([...f.lib.readReplies(s).keys()],[answer.star.key]);
  assert.equal(s.rounds[0].info.readTime,answer.time);
  assert.equal(s.rounds[0].info.you.length,0);
});

test('P4.14 native live shell and skill wakes are named', () => {
  const {events} = require('./opencode-conversation-events.json');
  const reply = events[17], reads = {available:true,isRead:()=>false};
  const actual = [events[12],events[11]].map(notice => {
    const s = fixture().read([notice,reply].map((e,i)=>projectedRound(e,i,'opencode')), {history:null, reads, end:true});
    assert.deepEqual(plain(s.rounds.map(e=>e.info.readKey)),[reply.star.key]);
    assert.equal(s.rounds[0].info.you.length,0);
    return s.rounds[0].info.wake?.label || '';
  });
  assert.deepEqual({shell: /printf hello/.test(actual[0]), skill: /Review skill|skill-id/.test(actual[1])},
    {shell:true,skill:true}, `the native wakes identify the command and skill: ${JSON.stringify(actual)}`);
});

test('P4.15 MN9 History names its wake without a receipt or live read', () => {
  const {makeScaleFixture} = require('./conversation-harness.cjs');
  const [first,reply] = makeScaleFixture({source:'history',rows:2}).events;
  const notice={...first,kind:'task',star:undefined,text:'<task-notification><summary>Background command &quot;archive check&quot; completed</summary></task-notification>'};
  const s=fixture().read([notice,reply].map((e,i)=>projectedRound(e,i,'claude',true)), {history:'claude',end:false});
  assert.equal(s.streaming,false);
  assert.equal(s.live,null);
  assert.equal(s.rounds[0].info.wake?.label,'archive check');
  assert.equal(s.rounds[0].info.readKey,reply.star.key);
});
