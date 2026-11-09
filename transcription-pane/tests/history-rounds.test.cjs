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

test('History Claude: settled replies without calls end rounds; tools, empty and partial replies do not',()=>{
  const f=fixture(),items=rows([
    {kind:'user',text:'First question'}, {text:'Working',calls:2}, {text:'First answer'},
    {kind:'user',text:'Second question'}, {text:'Not settled',partial:true}, {text:''}, {text:'Second answer'},
    {kind:'user',text:'Unanswered tail'}, {text:'Still working',calls:1}
  ]);
  const s=f.read(items,{end:true});
  assert.deepEqual(plain(ended(s)),[2,6]);assert.deepEqual(plain(s.rounds.map(e=>e.info.tools)),[2,0]);
  assert.deepEqual(plain(s.rounds.map(e=>e.info.you.map(m=>m.seq))),[[0],[3]]);quiet(s);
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
  assert.deepEqual(plain(ended(s)),[1,3,5,7,9]);assert.deepEqual(plain(s.rounds.map(e=>e.info.final)),[false,true,false,true,true]);quiet(s);
});

test('History OpenCode: only stored turnEnd cuts, including a tool-only or invisible ending; never user turns',()=>{
  const f=fixture(),items=rows([
    {kind:'user',text:'First'}, {text:'A text-only intermediate step'},
    {kind:'user',text:'A steer inside the same round'}, {text:'Work',calls:2}, {text:'Final',turnEnd:'succeeded'},
    {kind:'synthetic',text:'OpenCode · synthetic\n<shell command="make">',shown:false},
    {text:'Interrupted work',calls:1}, {text:'',shown:false,turnEnd:'cancelled'},
    {kind:'user',text:'Last'}, {text:'Last answer',turnEnd:'succeeded'}
  ]);
  const s=f.read(items,{history:'opencode'});
  assert.deepEqual(plain(ended(s)),[4,7,9]);assert.deepEqual(plain(s.rounds.map(e=>e.info.you.map(m=>m.seq))),[[0,2],[],[8]]);
  assert.equal(s.rounds[1].info.outcome,'cancelled');assert.equal(s.rounds[1].info.seq,6);quiet(s);
});

test('History OpenCode: a marker-less older body falls back to replies, not user-turn cuts',()=>{
  const s=fixture().read(rows([
    {kind:'user',text:'First'}, {text:'Work',calls:1}, {kind:'user',text:'Steer'},
    {text:'Still work',calls:1}, {text:'Final'}, {text:'Background answer'}
  ]),{history:'opencode'});
  assert.deepEqual(plain(ended(s)),[4,5]);assert.deepEqual(plain(s.rounds[0].info.you.map(m=>m.seq)),[0,2]);quiet(s);
});

test('History OpenCode: an earlier outline marker replaces provisional cuts and remains authoritative on repaint',()=>{
  const f=fixture(),items=rows([
    {kind:'user',text:'Opening'}, {text:'Opening answer',turnEnd:'succeeded'},
    {text:'Intermediate text, not a round end'}, {text:'Tool step',calls:1}, {text:'Final',turnEnd:'succeeded'}
  ]);
  assert.deepEqual(plain(ended(f.read(items.slice(2,3),{history:'opencode'}))),[2]);
  const outline={epoch:'archive-1',end:items.length,items};
  for(let i=0;i<3;i++) {
    const s=f.read(items.slice(2,3),{history:'opencode',outline});
    assert.deepEqual(plain(ended(s)),[1,4]);assert.deepEqual(plain(s.rounds.map(e=>e.id)),['row-1','row-4']);quiet(s);
  }
  assert.deepEqual(plain(ended(f.read(items.slice(2,3),{history:'opencode'}))),[1,4],'a window with no marker cannot resurrect a heuristic cut');
});

test('History: re-archiving starts the positional map afresh, without changing any item star',()=>{
  const f=fixture(),star={key:'claude:message:native-id',ref:'archived-native-ref'},items=rows([
    {kind:'user',text:'Question'}, {text:'Answer',star}, {kind:'user',text:'Later question'}, {text:'Later answer'}
  ]);
  assert.equal(f.read(items).rounds.length,2);
  const changed=f.read(items.slice(0,2),{epoch:'archive-2'});
  assert.equal(changed.rounds.length,1);assert.equal(changed.rounds[0].info.star,star);assert.deepEqual(star,{key:'claude:message:native-id',ref:'archived-native-ref'});quiet(changed);
});

test('Live: receipts alone still decide rounds; turnEnd and text-only intermediate steps change nothing',()=>{
  const f=fixture(),items=rows([
    {kind:'user',text:'Question'}, {text:'Intermediate text',turnEnd:'succeeded'}, {text:'Work',calls:2},
    {text:'Final answer'}, {kind:'result',receipt:{subtype:'success'},shown:false},
    {kind:'user',text:'Next question'}, {text:'Streaming work',calls:1,partial:true}
  ]);
  const s=f.read(items,{history:null,end:true});
  assert.deepEqual(plain(ended(s)),[4]);assert.equal(s.rounds[0].id,'row-4');assert.equal(s.rounds[0].info.tools,2);
  assert.equal(s.rounds[0].info.seq,3);assert.equal(s.streaming,true);assert.equal(s.live.tools,1);
  const unmanaged=fixture().read(items.slice(0,4),{history:null,end:true});
  assert.equal(unmanaged.rounds.length,0,'unmanaged live Claude transcripts remain outside History heuristics');assert.equal(unmanaged.streaming,true);
});

for(const backend of ['claude','opencode'])test('History '+backend+': round stars are exactly the native message/final-reply payloads, never tools or notices',()=>{
  const user=Object.freeze({key:backend+':native-user-id',ref:'history-user-ref'}),reply=Object.freeze({key:backend+':native-assistant-id',ref:'history-reply-ref'});
  const tool=Object.freeze({key:backend+':native-tool-id',ref:'history-tool-ref'}),notice=Object.freeze({key:'not-a-message',ref:'not-a-message-ref'});
  const s=fixture().read(rows([
    {kind:'user',text:'Dan’s message',star:user}, {kind:'synthetic',text:'OpenCode · synthetic\nnotice',star:notice,shown:false},
    {text:'Work with calls',calls:1,star:tool}, {text:'Final reply',star:reply,...(backend==='opencode'?{turnEnd:'succeeded'}:{})}
  ]),{history:backend});
  assert.equal(s.rounds.length,1);const info=s.rounds[0].info;
  assert.equal(info.star,reply);assert.equal(info.you.length,1);assert.equal(info.you[0].star,user);
  assert.deepEqual(plain([info.star,...info.you.map(m=>m.star)]),[reply,user]);quiet(s);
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

const answerStar={key:'item:claude:cc-fixture@answer',ref:'answer-ref'};
function metaRound(history, items) {
  const s=fixture().read(items,{history,end:true});
  const round=s.rounds.find(entry=>entry.info?.star===answerStar || entry.info?.readKey===answerStar.key);
  assert.ok(round,'the answer still has a round');
  assert.equal(round.info.readKey,answerStar.key,'a metadata row does not take the read key');
  assert.equal(round.info.readTime,1700);
  assert.equal(round.info.reply.star,answerStar);
  assert.equal(String(round.info.reply?.text || '').includes('unknown part'),false);
  assert.equal(s.rounds.some(entry=>String(entry.info?.reply?.text || '').includes('unknown part')),false);
  return s;
}
test('U09 live: assistant isMeta after the answer keeps the answer read key',()=>{
  metaRound(null,rows([
    {kind:'user',text:'Dan asks'},
    {text:'Genuine answer',star:answerStar,time:1700},
    {text:'OpenCode · unknown part · future\nlabelled detail',isMeta:true,originKind:'future-part',time:1800},
    {kind:'result',receipt:{subtype:'success'},shown:false}
  ]));
});
test('U09 History: metadata in the same round as a tool-ended answer does not become the reply',()=>{
  for (const history of ['claude','opencode']) metaRound(history,rows([
    {kind:'user',text:'Dan asks'},
    {text:'Genuine answer',star:answerStar,calls:1,time:1700},
    {text:'Claude isMeta record\nlabelled detail',isMeta:true,originKind:'unknown',time:1800,...(history==='opencode'?{turnEnd:'succeeded'}:{})}
  ]));
});
