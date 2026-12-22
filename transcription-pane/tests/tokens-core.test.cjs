// 📊 Tokens' DOM-free half (static/tokens-core.js): the request a set of choices makes, the windows the presets name, how
// series stack, when a pane that follows the ledger checks it next and what its status line says, and what the snapshot
// files and the About panel say. tokens-view.html runs it in real Chrome with tokens.js.
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path');
const C=require('../static/tokens-core.js');
const {inject,getMetadata}=require('./_app_metadata_fixture.cjs');
inject();   // the real server payload, as app-metadata.js provides it to the page
const A=JSON.parse(fs.readFileSync(path.join(__dirname,'fixtures/tokens/answers.json'),'utf8'));
const T0=1800000000,H=3600;

test('subscription labels are the server\'s own family_display, read at call time',()=>{
  const MD=getMetadata(),held=globalThis.opcAppMetadata;
  try{
    assert.equal(C.familyName('claude'),MD.family_display.claude);
    assert.equal(C.familyName('openrouter'),MD.family_display.openrouter);
    globalThis.opcAppMetadata={get:()=>({family_display:{claude:'Claude · server'}})};
    assert.equal(C.familyName('claude'),'Claude · server');
    assert.equal(C.familyName('provider:unlisted'),'unlisted');            // no declaration: its own family name, never another label
    globalThis.opcAppMetadata=undefined;
    assert.throws(()=>C.familyName('claude'),TypeError);                   // unavailable metadata fails loudly when used
  }finally{globalThis.opcAppMetadata=held;}
  assert.equal(C.familyName('claude'),MD.family_display.claude);
});

test('a request is exactly the choices: window, mode, programs, split, filters, measure',()=>{
  assert.deepEqual(C.buildRequest({},{last:86400}),{schemaVersion:1,last:86400,bucket:'auto',mode:'window',programs:'all',groupBy:['program'],measure:'tokens',top:12});
  const one=C.buildRequest({programs:[{key:'[ap:FULLAA]',label:'x'}],dim:'line',dim2:'kind',noCache:true,mode:'pieces',bucket:300,filters:{kind:[{key:'audit',label:'audit'}],model:[]},hist:true,histBy:'model'},{from:T0,to:T0+H});
  assert.deepEqual(one,{schemaVersion:1,from:T0,to:T0+H,bucket:300,mode:'pieces',programs:['[ap:FULLAA]'],groupBy:['line','kind'],measure:'tokens_nocache',top:12,filters:{kind:['audit']},lines:true,hist:'model'});
  assert.equal(C.buildRequest({measure:'points',family:'glm'},{last:60}).measure,'points:glm');
  assert.equal(C.buildRequest({programs:[{key:'lane:boom',label:'Boom seats'}]},{last:60}).lines,undefined);   // a lane has no lines
  assert.equal(C.buildRequest({programs:[{key:'[ap:A]'},{key:'[ap:B]'}]},{last:60}).lines,undefined);          // one program only
  assert.deepEqual(C.buildRequest({dim:'kind',dim2:'kind'},{last:60}).groupBy,['kind']);
});

test('presets name windows: a span up to the ledger\'s edge, a local day, a Claude login\'s week',()=>{
  assert.deepEqual(C.resolvePreset('6h',T0),{last:21600});
  const today=C.resolvePreset('today',T0+5*H),yesterday=C.resolvePreset('yesterday',T0+5*H);
  assert.equal(new Date(today.from*1000).getHours(),0);assert.equal(today.to,T0+5*H);
  assert.equal(yesterday.to,today.from);assert.ok(Math.abs(yesterday.to-yesterday.from-86400)<=3600);
  assert.deepEqual(C.resolvePreset('week:third',T0,{claudeWeeks:[{account:'third',from:T0-3*86400,resetsAt:T0+4*86400}]}),{from:T0-3*86400,to:T0});
  assert.deepEqual(C.resolvePreset('week:gone',T0,{claudeWeeks:[]}),{last:86400});
  assert.deepEqual(C.compareWindow({from:T0,to:T0+H},'previous'),{from:T0-H,to:T0});
  assert.deepEqual(C.compareWindow({from:T0,to:T0+H},'week'),{from:T0-604800,to:T0+H-604800});
});

test('numbers and times are written one way',()=>{
  assert.deepEqual([950,12345,68.5e6,1.35e9,172.4e9].map(C.fmtTokens),['950','12.3 K','68.5 M','1.35 B','172.4 B']);
  assert.deepEqual([C.fmtUsd(742.57),C.fmtUsd(4.5587),C.fmtUsd(0.0707),C.fmtPoints(38.28),C.fmtPoints(0.204)],['$743','$4.56','$0.0707','38.3 pt','0.204 pt']);
  assert.deepEqual([30,60,300,900,3600,21600,86400].map(C.fmtBucket),['30 s','1 min','5 min','15 min','1 h','6 h','day']);
  assert.deepEqual([C.fmtShare(23,23),C.fmtShare(1,40),C.fmtShare(1,0)],['100%','2.5%','—']);
  assert.equal(C.fmtZulu(T0+3*H),'01-15 11:00Z');assert.equal(C.ageText(T0,T0+240),'4 min old');assert.equal(C.ageText(T0,T0+30),'just now');
  assert.deepEqual(C.niceTicks(47e6),[0,20e6,40e6,60e6]);assert.deepEqual(C.niceTicks(40e6),[0,10e6,20e6,30e6,40e6]);assert.deepEqual(C.niceTicks(0),[0]);
  const ticks=C.timeTicks(T0,T0+3*H,6);assert.ok(ticks.length>=3&&ticks.every(t=>t.at>=T0&&t.at<T0+3*H&&t.label));
});

test('series stack in order, with and without cache reads, and the buckets add up to the totals',()=>{
  const all=C.stack(A.all.series,'tokens',false),bare=C.stack(A.all.series,'tokens',true),trips=C.stack(A.all.series,'trips',false);
  const sum=list=>list.reduce((a,b)=>a+b,0);
  assert.equal(sum(all.totals),A.all.totals.tokens);assert.equal(sum(bare.totals),A.all.totals.tokensNoCache);assert.equal(sum(trips.totals),A.all.totals.trips);
  assert.equal(all.layers.length,A.all.series.length);assert.deepEqual(all.layers[1].base,all.layers[0].values);
  assert.equal(all.max,Math.max(...all.totals));
  const row=A.all.rows[0];
  assert.equal(C.rowValue(row,'tokens',true),row.tokensNoCache);assert.equal(C.rowValue(row,'trips'),row.trips);
  assert.equal(row.cost.families.claude.points,null,'v7 reports recorded value, not inferred subscription points');
  assert.equal(C.rowValue(row,'points',false,'claude'),0,'unknown points contribute nothing to the chart stack');
});

test('the colour of a stacked bar under a height: its layer, or none above the stack, off the chart or on a sliver',()=>{
  const st=C.stack(A.pivotHour.series,'tokens',false),i=st.totals.findIndex(v=>v>0),layers=st.layers.map((l,k)=>({k,base:l.base[i],own:l.values[i]})).filter(x=>x.own>0);
  assert.ok(layers.length>=2);                                              // an hour's bar of several colours
  for(const {k,base,own} of layers){assert.equal(C.hitStack(st,i,base),k);assert.equal(C.hitStack(st,i,base+own/2),k);assert.equal(C.hitStack(st,i,base+own-1e-6),k);}
  const top=st.totals[i];
  assert.equal(C.hitStack(st,i,top),-1);assert.equal(C.hitStack(st,i,top*2),-1);assert.equal(C.hitStack(st,i,-1),-1);assert.equal(C.hitStack(st,i,NaN),-1);
  assert.equal(C.hitStack(st,-1,0),-1);assert.equal(C.hitStack(st,st.totals.length,0),-1);assert.equal(C.hitStack(st,0.5,0),-1);assert.equal(C.hitStack(null,0,0),-1);
  // too thin to point at: a colour smaller than `least` gives the bar, a larger one itself
  const thin=layers.reduce((a,b)=>a.own<b.own?a:b),thick=layers.reduce((a,b)=>a.own>b.own?a:b);
  assert.equal(C.hitStack(st,i,thin.base+thin.own/2,thin.own+1),-1);assert.equal(C.hitStack(st,i,thick.base+thick.own/2,thin.own+1),thick.k);
  const empty=st.totals.findIndex(v=>v===0);if(empty>=0)assert.equal(C.hitStack(st,empty,0),-1);
});

test('one colour of one bar by the second dimension, largest first; summed over the bars it is the pivot\'s own cells',()=>{
  assert.equal(C.splitIndex(A.all),null);assert.equal(C.splitIndex({pivot:{split:null,splitNote:'too many'}}),null);assert.equal(C.segmentRows(A.all,null,'x',0,'tokens',false),null);
  for(const answer of [A.pivotHour,A.pivot,A.pivotNames]){
    const index=C.splitIndex(answer),P=answer.pivot,cells=new Map(P.cells.map(c=>[c.row+'|'+c.column,c]));
    for(const [measure,noCache,cellValue] of [['tokens',false,c=>c.tokens],['tokens',true,c=>c.tokensNoCache],['trips',false,c=>c.trips]]){
      const st=C.stack(answer.series,measure,noCache),sums=new Map();
      st.layers.forEach(layer=>{for(let i=0;i<answer.bucket.count;i++){
        const part=C.segmentRows(answer,index,layer.series.key,i,measure,noCache);
        if(!(layer.values[i]>0)){assert.equal(part,null);continue;}
        assert.equal(part.total,layer.values[i]);                          // the pop-up's bottom half adds up to the colour it splits
        assert.deepEqual(part.rows.map(r=>r.value),part.rows.map(r=>r.value).sort((a,b)=>b-a));assert.ok(part.rows.every(r=>r.value>0&&r.label));
        for(const r of part.rows)sums.set(layer.series.key+'|'+r.key,(sums.get(layer.series.key+'|'+r.key)||0)+r.value);
      }});
      // honest: over the whole window each series' split is the pivot table's own cell
      for(const [key,total] of sums)assert.equal(total,cellValue(cells.get(key)),key+' '+measure);
      assert.equal([...sums.keys()].length,P.cells.filter(c=>cellValue(c)>0).length);
    }
  }
  // what the rows say: the pivot's own column names, what is missing under its own name, and the columns beyond the kept ones as one row
  const index=C.splitIndex(A.pivotHour),st=C.stack(A.pivotHour.series,'tokens',false),i=st.totals.indexOf(st.max),big=st.layers.reduce((a,b)=>a.values[i]>b.values[i]?a:b);
  const rows=C.segmentRows(A.pivotHour,index,big.series.key,i,'tokens',false).rows,names=new Map(A.pivotHour.pivot.columns.map(c=>[c.key,c]));
  assert.ok(rows.every(r=>names.get(r.key).label===r.label&&names.get(r.key).tag===r.tag));
  // a column the pivot table folds away is named by the split itself: a bar's largest part may be none of the window's largest
  const beyond={pivot:{folded:3,columns:[{key:'a',label:'Alpha',detail:null,tag:'value'}],split:{more:[{key:'z',label:'Zulu',detail:'[ap:ZULU00]',tag:'value'}],series:{s:[[0,0,1,100,40,0.5,2],[0,1,2,900,100,1.5,6],[1,0,1,7,0,0,0]]}}}},bi=C.splitIndex(beyond);
  assert.deepEqual(C.segmentRows(beyond,bi,'s',0,'tokens',false),{total:1000,rows:[{key:'z',label:'Zulu',detail:'[ap:ZULU00]',tag:'value',value:900},{key:'a',label:'Alpha',detail:null,tag:'value',value:100}]});
  assert.deepEqual(C.segmentRows({pivot:{columns:beyond.pivot.columns,split:{series:beyond.pivot.split.series}}},bi,'s',0,'tokens',false).rows[0],{key:'~other',label:'other',detail:null,tag:'other',value:900});   // a column no one names is still counted
  assert.deepEqual(C.segmentRows(beyond,bi,'s',0,'tokens',true).rows.map(r=>r.value),[800,60]);assert.deepEqual(C.segmentRows(beyond,bi,'s',0,'trips',false).rows.map(r=>r.value),[2,1]);
  assert.deepEqual(C.segmentRows(beyond,bi,'s',0,'usd',false).rows.map(r=>r.value),[1.5,0.5]);assert.deepEqual(C.segmentRows(beyond,bi,'s',0,'points',false).rows.map(r=>r.value),[6,2]);
  assert.equal(C.segmentRows(beyond,bi,'s',1,'usd',false),null);assert.equal(C.segmentRows(beyond,bi,'s',2,'tokens',false),null);assert.equal(C.segmentRows(beyond,bi,'none',0,'tokens',false),null);
});

test('special rows keep their own colours: what is missing never borrows a series colour',()=>{
  const colors=C.colorMap(A.full.series),byTag=tag=>A.full.series.filter(s=>s.tag===tag).map(s=>colors.get(s.key));
  assert.deepEqual([...new Set(byTag('missing'))],[C.TAG_COLORS.missing]);assert.deepEqual(byTag('whole'),[C.TAG_COLORS.whole]);
  assert.deepEqual(byTag('several'),[]);assert.ok(byTag('value').every(c=>C.PALETTE.includes(c)));
});

test('a pivot column whose name is over 16 characters gets a short code read off its words; shorter names stay whole',()=>{
  const col=(label,detail=null,tag='value')=>({key:label,label,detail,tag}),codes=labels=>C.columnCodes(labels.map(l=>col(l))).map(k=>k.code);
  assert.equal(C.CODE_LIMIT,16);
  // exactly 16 characters is shown whole; 17 is coded
  assert.deepEqual(codes(['The full fixture','The quick fixture','helper','claude-fable-5-2']),[null,'TQF',null,null]);
  // program titles: the initials of the name before the colon, small lowercase words left out, capped at five characters
  assert.deepEqual(codes(['Conversation view: a deep audit and respecification, desktop and phone',
    'Claude login expiry: year-long tokens, recovery, blazing warnings','Wispr Flow on the iPhone: dictate with the screen visible again',
    "A/B replay: would 'code changes allowed anywhere' have stopped the live-resume hint?",'Relay-series instrument: the state table',
    'Verdict deciders and findings auditors beyond Claude and GPT: a bake-off','Archiving: the daily timer back, pile-up alerts',
    'Model A/B at the 11:42 cut: the study worker','Manager conversations','Forks and forklifts']),
    ['CV','CLE','WFI','ABR','RSI','VDFAB','ARCH','MAB11','MC','FF']);
  // models and session types: digits are kept, punctuation separates words
  assert.deepEqual(codes(['deepseek-v4.1-flash','claude-sonnet-5-5','google/gemini-4-carbon','google/gemini-4-neon','EXPERIMENT_SUBJECT.trial','HELPER.Research and analysis']),
    ['DV41F','CS55','GG4C','GG4N','EST','HRA']);
  // two columns that would read the same are numbered in column order, and a code never repeats a name shown whole
  assert.deepEqual(codes(['Claude · personal','ChatGPT · personal','Claude Manager conversation','Claude Manager conversation','Claude Manager conversation']),['CP','CP2','CMC','CMC2','CMC3']);
  assert.deepEqual(codes(['CV','Conversation view: one','Conversation view: two']),[null,'CV2','CV3']);
  assert.deepEqual(codes(['·····················','—————————————————————']),['?','?2']);
  // the same columns always give the same codes, and nothing is mutated
  const columns=[col('The quick fixture','[ap:QUICKA]'),col('Boom seats'),col('Ollama · account unknown',null,'missing')],before=JSON.stringify(columns);
  assert.deepEqual(C.columnCodes(columns),C.columnCodes(columns));assert.equal(JSON.stringify(columns),before);
  // every entry carries the whole name, and the hover text adds the detail
  assert.deepEqual(C.columnCodes(columns),[{code:'TQF',full:'The quick fixture',title:'The quick fixture · [ap:QUICKA]'},
    {code:null,full:'Boom seats',title:'Boom seats'},{code:'OAU',full:'Ollama · account unknown',title:'Ollama · account unknown'}]);
  assert.deepEqual(C.columnCodes([col('a name of twenty chars')],30).map(k=>k.code),[null]);   // the limit is the caller's to move
  // the fixture's own pivots: subscriptions stay whole, program names are coded
  assert.deepEqual(C.columnCodes(A.pivot.pivot.columns).map(k=>k.code),A.pivot.pivot.columns.map(()=>null));
  const named=C.columnCodes(A.pivotNames.pivot.columns);
  assert.deepEqual(named.filter(k=>k.code).map(k=>[k.code,k.full]).sort(),[['MC','Manager conversations'],['TQF','The quick fixture']]);
  assert.ok(named.some(k=>k.code===null&&k.full==='The full fixture'&&k.title==='The full fixture · [ap:FULLAA]'));
});

test('the refresh choices, the smallest question a check asks and the pace of the builds',()=>{
  assert.deepEqual(C.REFRESH.map(r=>r[0]),['auto','60','300','900','off']);
  assert.deepEqual(['auto',60,'300','15 min',undefined,null,'off'].map(C.refreshChoice),['auto','60','300','auto','auto','auto','off']);
  assert.deepEqual(C.PROBE,{schemaVersion:1,last:60,bucket:'auto',mode:'window',programs:'all',groupBy:['family'],measure:'tokens',top:1});
  assert.equal(C.ON_SHOW,300);
  // the pace: measured when the route gives it, else the timer's nominal period, else unknown
  assert.equal(C.pace({buildSeconds:930.4,buildMinutes:15}),930.4);assert.equal(C.pace({buildSeconds:null,buildMinutes:15}),900);
  assert.equal(C.pace({buildMinutes:15}),900);assert.equal(C.pace({}),null);assert.equal(C.pace(null),null);
  assert.equal(C.dueAt({builtAt:T0+30,buildSeconds:930}),T0+960);assert.equal(C.dueAt({builtAt:null,buildMinutes:15}),null);assert.equal(C.dueAt({builtAt:T0}),null);
  assert.deepEqual([900,930,927.6,60].map(C.fmtPace),['15 min','15.5 min','15.5 min','1 min']);
});

test('when the next check comes: auto around the moment a build is due, an interval as chosen, off never, a failure a minute later',()=>{
  const due=T0+930,auto=(checked,tried)=>C.nextCheck('auto',{checked,tried,due})-T0;      // the next build is due 930 s after T0
  assert.equal(auto(T0),60);assert.equal(auto(T0+600),660);                                // every minute between builds
  assert.equal(auto(T0+900),940);assert.equal(auto(T0+939),940);                           // then the moment the build should be there: due + 10 s
  assert.equal(auto(T0+940),960);assert.equal(auto(T0+1220),1240);                         // due and not here: every 20 s …
  assert.equal(auto(T0+1240),1300);                                                        // … for five minutes, then every minute again
  assert.equal(C.nextCheck('auto',{checked:T0,due:null}),T0+60);                           // no build recorded: every minute
  for(const [choice,seconds] of [['60',60],['300',300],['900',900]])assert.equal(C.nextCheck(choice,{checked:T0,due}),T0+seconds);
  assert.equal(C.nextCheck('300',{checked:T0+900,due}),T0+1200);                           // an interval does not hurry at the due moment
  assert.equal(C.nextCheck('off',{checked:T0,due}),null);
  assert.equal(C.nextCheck('auto',{checked:undefined,due}),null);                          // nothing read yet
  // a check or read that failed is tried again a minute later, whatever the choice; one that answered is not held back
  assert.equal(auto(T0+940,T0+960),1020);assert.equal(C.nextCheck('900',{checked:T0,tried:T0+900,due}),T0+960);
  assert.equal(C.nextCheck('300',{checked:T0,tried:T0+10,due}),T0+300);assert.equal(auto(T0+100,T0+100),160);
  assert.equal(C.nextCheck('weekly',{checked:T0,due:null}),T0+60);                         // an unknown choice is auto
});

test('the status line says the ledger\'s edge, its age and when the next build is due; past that moment, that one was due',()=>{
  const a={asOf:T0,builtAt:T0+30,buildSeconds:930},due=T0+960,clock=t=>C.fmtClock(t,{date:false});
  assert.deepEqual(C.ledgerWords(a,T0+240,true),[['tk-asof','Ledger through '+C.fmtClock(T0)+' · 4 min old'],['tk-dim tk-due',' · next build due ≈ '+clock(due)]]);
  assert.deepEqual(C.ledgerWords(a,due+59,true)[1],['tk-dim tk-due',' · next build due ≈ '+clock(due)]);
  assert.deepEqual(C.ledgerWords(a,due+60,true)[1],['tk-warn tk-due',' · a newer build was due at '+clock(due)]);
  assert.deepEqual(C.ledgerWords(a,due+60,false)[1],['tk-warn tk-due',' · a newer build was due at '+clock(due)+': ↻']);   // nothing follows the ledger here: ↻ reads it
  assert.equal(C.ledgerWords({asOf:T0,builtAt:null,buildMinutes:15},T0+3000,false).length,1);                              // no build recorded: no due moment is claimed
  assert.deepEqual(C.ledgerWords({asOf:T0,builtAt:T0+30,buildMinutes:15},T0+240,true)[1],['tk-dim tk-due',' · next build due ≈ '+clock(T0+930)]);   // a route that does not measure: the nominal period
});

test('what the last look found is said as it was: the view read or the ledger only checked, a new build or none',()=>{
  const at=C.fmtClock(T0+7,{date:false,seconds:true});
  assert.deepEqual(C.lookWords({at:T0+7,read:true,news:null}),['tk-dim tk-look',' · read '+at]);
  assert.deepEqual(C.lookWords({at:T0+7,read:true,news:true}),['tk-new tk-look',' · read '+at+': a new build']);
  assert.deepEqual(C.lookWords({at:T0+7,read:true,news:false}),['tk-dim tk-look',' · read '+at+': no newer build']);
  assert.deepEqual(C.lookWords({at:T0+7,read:false,news:false}),['tk-dim tk-look',' · checked '+at+': no newer build']);
  assert.equal(C.refreshTitle('auto',{buildSeconds:930}),'Refresh: auto. While this pane shows, it checks the ledger every minute, and every 20 s once a build is due, and reads the view again when a new build has landed. A build lands about every 15.5 min; nothing newer exists in between.');
  assert.equal(C.refreshTitle('300',{buildMinutes:15}),'Refresh: every 5 min. While this pane shows, it checks the ledger that often, and reads the view again when a new build has landed. A build lands about every 15 min; nothing newer exists in between.');
  assert.equal(C.refreshTitle('60',null),'Refresh: every 1 min. While this pane shows, it checks the ledger that often, and reads the view again when a new build has landed.');
  assert.equal(C.refreshTitle('off',null),'Refresh: off. The view is read when you press ↻, and when it is shown again after more than 5 min.');
});

test('the caption and About say the window, mode, bucket, as-of and what the ledger cannot say',()=>{
  const caption=C.caption(A.all,{programs:'all',filters:{}});
  assert.equal(caption.length,3);assert.match(caption[0],/^Tokens · all programs$/);
  assert.match(caption[1],/\(01-15 08:00Z → 01-15 11:00Z, 3\.0 h\) · in the window · 30 s buckets$/);
  assert.equal(A.all.rules,'l2','the golden answer uses the v7 line rules');
  assert.equal(caption[2],'Ledger through 01-15 11:00Z (build) · line rules '+A.all.rules);
  assert.match(C.caption(A.pieces,{programs:'all'})[1],/whole pieces/);
  assert.equal(C.selectionText(A.full,{programs:[{key:'[ap:FULLAA]',label:'The full fixture'}],filters:{kind:[{key:'audit',label:'audit'}]}}),'The full fixture · kind: audit');
  const said=C.honesty(A.all).join('\n');
  assert.match(said,/same rule as oc\.sh view --usage/);assert.match(said,/1 had no recorded start/);assert.match(said,/1 ran over 15 minutes/);
  assert.match(said,/Claude counts its thinking inside its output/);assert.match(said,/1 round trips have unknown usage .* and 1 have neither an API price nor GLM credits/);
  assert.deepEqual(A.all.rates,{},'v7 does not manufacture subscription point rates');
  assert.match(said,/No meter readings calibrate this window’s end, so nothing is shown in points/);assert.match(said,/neither is guessed into a line/);
  assert.match(C.honesty(A.pieces).join('\n'),/never a whole program\. \d+ round trips \(.*\) are from before the window/);
  assert.match(C.honesty({...A.all,linesAvailable:false,linesNote:'this ledger has no line labels (no session_lines table)',rates:{}}).join('\n'),/nothing is shown in points[\s\S]*Lines are not shown: this ledger has no line labels/);
});

test('the snapshot files: bucket by series, every row with the total, and a name that says the window',()=>{
  const state={programs:'all',filters:{},measure:'tokens'};
  const lines=C.csvTimeline(A.all,state).trim().split('\n');
  assert.equal(lines.length,5+A.all.bucket.count);assert.match(lines[3],/^# measure: tokens$/);
  assert.equal(lines[4].split(',').length,3+A.all.series.length);
  const total=lines.slice(5).reduce((sum,line)=>sum+line.split(',').slice(-A.all.series.length).reduce((a,b)=>a+Number(b),0),0);
  assert.equal(total,A.all.totals.tokens);
  const table=C.csvBreakdown(A.full,{programs:[{key:'[ap:FULLAA]',label:'The full fixture'}]}).trim().split('\n');
  assert.equal(table.length,3+1+A.full.rows.length+1);assert.ok(table.some(l=>/^unplaced,not recorded,missing,/.test(l)));assert.ok(table.some(l=>/^program-wide,/.test(l)));
  assert.equal(C.fileStem(A.all,state),'tokens_20270115T0800Z_20270115T1100Z_all-programs');
  assert.equal(C.fileStem(A.pieces,{programs:[{key:'[ap:FULLAA]',label:'The full fixture'}]}),'tokens_20270115T1000Z_20270115T1100Z_pieces_The-full-fixture');
});

// ---- subscription burn: where a window lands (the arithmetic behind the ribbon, the shade and the strip)
const B=JSON.parse(fs.readFileSync(path.join(__dirname,'fixtures/tokens/burn.json'),'utf8'));
const WEEK=604800,EVEN=100/(WEEK/900);            // a week's even pace: points per 15 minutes
// A burn of one pill with one window: periods are [from, usedAtStart, resetsAt, {seconds from t0: [metered, provisional, outside]}].
function burnOf(periods,{seconds=WEEK,t0=T0-86400,asOf=T0+7*86400,cell=900,model=null,stale=false,readAt=null}={}){
  const window={id:'w',label:'weekly',seconds,step:1,estimated:false,rate:null,pending:null,reading:{at:readAt??asOf,used:0,resetsAt:periods[periods.length-1][2],stale},
    periods:periods.map(([from,usedAtStart,resetsAt,cells])=>({from,usedAtStart,resetsAt,cells:Object.entries(cells).map(([at,v])=>[(Number(at)-t0)/cell,...v]).sort((a,b)=>a[0]-b[0])}))};
  const burn={asOf,cell,step:60,t0,count:Math.ceil((asOf-t0)/cell),lead:86400/cell,offset:-18000,over:100,cold:70,staleAfter:900,
    pills:[{key:'p',family:'claude',account:'personal',labels:['personal'],name:'Claude personal',model,plan:null,trips:1,unpriced:0,windows:[window]}],merged:[],skipped:[]};
  const index=C.burnIndex(burn);
  return {burn,index,entry:index.pills[0],w:index.pills[0].windows[0]};
}
const near=(a,b,eps=1e-6)=>assert.ok(Math.abs(a-b)<=eps,a+' is not '+b);

test('the number is where the window lands: Dan\'s 532% at a window\'s start, and one tenth left with ten times the pace is on track',()=>{
  const fresh=burnOf([[T0,0,T0+WEEK,{[T0]:[5.32*EVEN,0,0]}]]),j=C.burnJudge(fresh.index,fresh.w,T0,T0+900);
  near(j.lands,532);near(j.used,0);assert.equal(j.left,WEEK);assert.equal(C.fmtLands(j.lands),'→ 532%');
  const judged=C.pillJudge(fresh.index,fresh.entry,T0,T0+900);
  assert.equal(judged.over,true);assert.deepEqual(C.pillWords(judged),{text:'→ 532%',mark:'▲'});
  const late=T0+WEEK-WEEK/10,tenth=burnOf([[T0,0,T0+WEEK,{[late]:[10*EVEN,0,0]}]]),k=C.pillJudge(tenth.index,tenth.entry,late,late+900);
  near(k.lands,100);assert.equal(k.over,false);assert.equal(C.burnAlpha(k.lands),0);     // right on track: no shading
  const used=burnOf([[T0,40,T0+WEEK,{[T0]:[1,0,0],[late]:[10*EVEN,0,0]}]]),m=C.burnJudge(used.index,used.w,late,late+900);
  near(m.used,41);near(m.lands,141);                                // what was used before the stretch counts: the same pace now overruns
});

test('a stretch as long as the window is a share, never a landing; the newest stretch is judged on the part that has passed',()=>{
  const five=burnOf([[T0,0,T0+18000,{[T0]:[10,0,0],[T0+3600]:[20,0,0]}]],{seconds:18000}),j=C.pillJudge(five.index,five.entry,T0,T0+21600);
  assert.equal(j.lands,null);near(j.share,30/21600*18000);assert.equal(j.over,false);assert.equal(C.pillWords(j).text,'25% of a 5h');
  const hour=C.burnJudge(five.index,five.w,T0,T0+3600);near(hour.lands,0+10/3600*18000);          // inside the window: a landing again
  const now=burnOf([[T0,0,T0+WEEK,{[T0]:[1,0,0]}]],{asOf:T0+300}),part=C.burnJudge(now.index,now.w,T0,T0+900);
  near(part.rate,1/300);near(part.lands,1/300*WEEK);                // five minutes have passed, not fifteen
  assert.equal(C.burnJudge(now.index,now.w,T0+900,T0+1800),null);   // nothing of this stretch has happened yet
  assert.equal(C.burnJudge(now.index,now.w,T0-3*86400,T0-2*86400),null);   // before the first reading: not judged
});

test('a stretch that holds a reset is judged in its two parts, the worse one given; a part under a third is ignored',()=>{
  const reset=T0+1800,two=burnOf([[T0-3600,90,reset,{[T0]:[2,0,0]}],[reset,0,reset+WEEK,{[T0]:[1,0,0],[T0+3600]:[0.5,0,0]}]],{cell:3600});
  const j=C.burnJudge(two.index,two.w,T0,T0+3600);
  assert.equal(j.parts,2);near(j.total.burn,3);                     // 2 points before the reset, 1 after, one cell shared by both periods
  near(j.used,0);near(j.burn,1);near(j.lands,1/1800*WEEK);          // the new period's half lands worse than the old one's (90 + 2 at its reset)
  const old=C.burnJudge(two.index,two.w,T0-3600,T0);near(old.used,90);
  const sliver=burnOf([[T0-3600,90,T0+600,{[T0]:[9,0,0]}],[T0+600,0,T0+600+WEEK,{[T0]:[0.1,0,0]}]],{cell:3600}),s=C.burnJudge(sliver.index,sliver.w,T0,T0+3600);
  near(s.used,0);near(s.burn,0.1);                                  // the ten minutes before the reset are under a third: ignored
});

test('too slow is judged on the last day\'s pace, at a stretch\'s end, and only where the meter was read',()=>{
  const cells={};for(let n=0;n<24;n++)cells[T0+n*3600]=[0.5,0,0];                     // 12 points in the day before T0 + 24 h
  const slow=burnOf([[T0,30,T0+3*86400,cells]],{t0:T0,asOf:T0+2*86400}),at=T0+86400;
  const cold=C.burnCold(slow.index,slow.w,at,900);
  near(cold.used,42);near(cold.lands,42+12/86400*(2*86400));assert.equal(cold.cold,true);          // 66: under 70
  assert.equal(C.burnCold(slow.index,slow.w,at-3600,900),null);     // under a day of readings before it
  const fresh=burnOf([[T0+20*3600,30,T0+3*86400,{[T0+22*3600]:[0.5,0,0]}]],{t0:T0,asOf:T0+2*86400});
  assert.equal(C.burnCold(fresh.index,fresh.w,at,900),null);        // a meter first read four hours before: its day's pace is not known, so not "unused"
  assert.equal(C.burnCold(slow.index,slow.w,T0+2*86400,WEEK),null);  // a week's stretch needs a week before it
  const quiet=C.pillJudge(slow.index,slow.entry,at,at+900);         // an idle quarter-hour is not "too slow": the day decides
  assert.equal(quiet.burning,false);assert.equal(quiet.cold.cold,true);assert.deepEqual(C.pillWords(quiet),{text:'→ 65%',mark:'▼'});   // its slow number: the day's landing
  const stale=burnOf([[T0,30,T0+3*86400,cells]],{t0:T0,asOf:T0+2*86400,readAt:T0+86400,stale:true});
  assert.equal(C.burnCold(stale.index,stale.w,T0+86400+7200,900),null);
  const fable=burnOf([[T0,30,T0+3*86400,cells]],{t0:T0,asOf:T0+2*86400,model:'Fable'});
  assert.equal(C.pillJudge(fable.index,fable.entry,at,at+900).cold,null);   // a model's own room is not wasted money
});

test('the granularity: auto on a day, a week and a month; a choice finer than the server\'s cells falls back; off draws nothing',()=>{
  assert.equal(C.burnAuto(300,900,86400),900);assert.equal(C.burnAuto(3600,900,7*86400),3600);assert.equal(C.burnAuto(21600,3600,30*86400),21600);
  assert.equal(C.burnAuto(60,900,3*86400),3600);assert.equal(C.burnAuto(86400,21600,400*86400),604800);   // at most 200 buckets
  assert.deepEqual(C.burnPlan('auto',B.day),{choice:'auto',size:900,auto:900,refused:{},fallback:false});
  assert.deepEqual(C.burnPlan('86400',B.day),{choice:'86400',size:86400,auto:900,refused:{},fallback:false});
  assert.deepEqual(C.burnPlan('900',B.wide),{choice:'900',size:21600,auto:21600,refused:{900:'15 min needs a view of 8 days or less'},fallback:true});
  assert.equal(C.burnPlan('off',B.day).size,0);assert.equal(C.burnPlan('nonsense',B.day).choice,'auto');
  assert.equal(C.burnPlan('auto',A.all).size,0);                    // an answer without burn: nothing to draw
  assert.deepEqual(C.buildRequest({},{last:86400},{burn:true}),{schemaVersion:1,last:86400,bucket:'auto',mode:'window',programs:'all',groupBy:['program'],measure:'tokens',top:12,burn:true});
});

test('buckets sit on New York\'s clock, weeks from Monday; the shade is a ramp; colours are fixed by account',()=>{
  const burn=B.day.burn,day=C.burnStart(burn,86400,T0),week=C.burnStart(burn,WEEK,T0);
  assert.equal(new Date(day*1000).toISOString(),'2027-01-15T05:00:00.000Z');          // midnight in New York
  assert.equal(new Date(week*1000).toISOString(),'2027-01-11T05:00:00.000Z');assert.equal(new Date(week*1000).getUTCDay(),1);
  assert.deepEqual(C.burnBuckets(burn,21600,T0,T0+3*H+1).map(b=>(b.from-T0)/H),[-3,3]);   // 05:00 and 11:00 UTC: 00:00 and 06:00 there
  assert.equal(C.burnBuckets(burn,900,T0,T0+3*H).length,12);
  assert.equal(C.burnAlpha(100),0);near(C.burnAlpha(300),0.08+0.34*Math.log10(3));near(C.burnAlpha(1000),0.42);near(C.burnAlpha(5000),0.42);
  assert.ok(C.burnAlpha(101)>0.08&&C.burnAlpha(101)<0.09);assert.equal(C.burnAlpha(100.4),0);assert.equal(C.burnOver(100.4),false);assert.equal(C.burnOver(100.6),true);
  const colors=burn.pills.map(p=>C.burnColor(p,burn.pills));
  assert.deepEqual(colors.slice(0,4),['#ff8a3d','#b48cff','#ffc08a','#2fd39a']);         // Claude personal, its Fable, Claude work, ChatGPT
  assert.equal(new Set(colors).size,colors.length);
});

test('a pill\'s words on the fixture: the worse window, provisional, a balance, no meter, and what About says',()=>{
  const a=B.day,ix=C.burnIndex(a.burn),by=Object.fromEntries(ix.pills.map(e=>[e.pill.key,e])),bucket=n=>[T0+n*900,T0+(n+1)*900];
  const words=(key,n)=>C.pillWords(C.pillJudge(ix,by[key],...(n===undefined?[T0,a.window.to]:bucket(n))));
  assert.deepEqual(words('claude:personal'),{text:'→ 214%',mark:'▲'});assert.deepEqual(words('claude:personal/fable',0),{text:'→ 25%',mark:''});
  assert.deepEqual(words('claude:work'),{text:'→ 5%',mark:'▼'});
  const young=C.burnIndex(burnOf([[T0,10,T0+6*86400,{[T0]:[0,0.2,0]}]]).burn);assert.deepEqual(C.pillWords(C.pillJudge(young,young.pills[0],T0,T0+900)),{text:'~→ 125%',mark:'▲'});   // over half provisional
  const chat=C.pillJudge(ix,by['chatgpt:work'],...bucket(2));       // an hour's worth of a point with its reset five hours off: on track
  assert.equal(chat.over,false);assert.ok(chat.lands>41&&chat.lands<100&&chat.burn>0);
  const glm=C.pillJudge(ix,by.glm,...bucket(1));assert.equal(glm.short,false);assert.equal(glm.window.id,'weekly');assert.equal(C.pillWords(glm).text,'→ 30%');   // its week lands worse than its five hours
  const tight=burnOf([[T0,10,T0+6*86400,{[T0]:[0.2,0,0]}]]),five={...tight.burn.pills[0].windows[0],id:'5h',label:'five-hour',seconds:18000,periods:[{from:T0,usedAtStart:80,resetsAt:T0+7200,cells:[[96,10,0,0]]}]};
  tight.burn.pills[0].windows.unshift(five);const both=C.burnIndex(tight.burn),short=C.pillJudge(both,both.pills[0],T0,T0+900);
  assert.equal(short.short,true);near(short.lands,80+10/900*7200);assert.deepEqual(C.pillWords(short),{text:'5h → 160%',mark:'▲'});   // the short window is the worse one: tagged
  assert.deepEqual(words('openrouter',7),{text:'$5.36/h · 3.1 d left',mark:''});assert.deepEqual(words('openrouter',0),{text:'',mark:''});   // a cent smeared over a day is no burn
  assert.deepEqual(words('go',3),{text:'$2.56/h',mark:''});assert.equal(C.pillJudge(ix,by.go,...bucket(3)).kind,'usd');
  assert.deepEqual(words('grok'),{text:'',mark:''});assert.equal(C.pillJudge(ix,by.grok,T0,a.window.to).stale,true);   // not read for two hours: no slow verdict
  const kimi=C.pillJudge(ix,by.kimi,...bucket(4));assert.equal(kimi.over,true);near(kimi.outside,kimi.burn);         // the meter's own movement, none of our calls
  const title=C.pillTitle(ix,by['claude:personal'],T0,a.window.to);
  assert.match(title,/weekly: 27\.0% used · resets in 3\.9 d · this view burned 6\.04 points, → 214%/);          // a login: its meter alone, and never "outside the ledger"
  assert.match(title,/Nothing records which login a call used/);assert.doesNotMatch(title,/outside the ledger|round trip/);
  const single=C.pillTitle(ix,by.kimi,T0,a.window.to);assert.match(single,/\(1\.51 outside the ledger\)/);assert.doesNotMatch(single,/which login/);
  assert.match(C.pillTitle(ix,by.go,T0,a.window.to),/No meter reading since Jan 1\d \d\d:00: list-price dollars only, never a percent/);
  const about=C.honesty(a).join('\n');
  assert.match(about,/The meter says how much/);assert.match(about,/No meter reading in this span: Go/);assert.match(about,/Meter not read near the view’s edge: Grok/);
  assert.match(about,/Nothing records which login a call used/);assert.doesNotMatch(about,/match no login/);assert.ok(!C.DIMENSIONS.some(d=>d[0]==='account')&&!('account' in C.NEXT));
  assert.match(about,/Merged: zai default \+ main as main/);assert.match(about,/Left out: kimi main monthly:code \(the same meter as monthly\)/);
  assert.ok(!C.honesty(A.all).some(line=>/Subscription burn/.test(line)));
});

// ---- the meter now: the line under each pill
test('a moment on New York\'s clock is written compactly as ET, EST or EDT as the date falls, on both sides of a clock change',()=>{
  const at=(...ymdhm)=>Date.UTC(...ymdhm)/1000;                          // month from 0
  assert.equal(C.fmtET(at(2026,10,28,8,14)),'2026-11-28 03:14 ET');      // Dan's own example: winter, five hours behind UTC
  assert.equal(C.fmtET(at(2026,6,4,16,30)),'2026-07-04 12:30 ET');       // summer, four hours behind
  assert.equal(C.fmtET(at(2027,2,14,6,59)),'2027-03-14 01:59 ET');assert.equal(C.fmtET(at(2027,2,14,7,0)),'2027-03-14 03:00 ET');     // clocks go forward: 01:59 EST, then 03:00 EDT
  assert.equal(C.fmtET(at(2026,10,1,5,59)),'2026-11-01 01:59 ET');assert.equal(C.fmtET(at(2026,10,1,6,0)),'2026-11-01 01:00 ET');     // and back: 01:59 EDT, then 01:00 EST
  assert.equal(C.fmtET(at(2026,10,1,6,0)+86400*7),'2026-11-08 01:00 ET');                                                             // a week of seconds across no change is the same hour
  assert.equal(C.fmtET(at(2027,2,13,7,0)+86400),'2027-03-14 03:00 ET');                                                               // a day of seconds across the change is an hour later on the clock
  assert.equal(C.fmtET(at(2026,11,31,5,0)),'2026-12-31 00:00 ET');assert.equal(C.fmtET(at(2027,0,1,4,59)),'2026-12-31 23:59 ET');     // midnight is 00:00; the year turns on New York's clock
  assert.equal(C.fmtET(at(2026,10,28,8,14),{year:false}),'11-28 03:14 ET');                                                           // the line's own compact form
  assert.equal(C.fmtET(T0+3*H,{date:false}),'06:00 ET');assert.equal(C.fmtET(null),'—');assert.equal(C.fmtET(NaN),'—');
});

test('the window a line speaks of is the one that binds: of those longer than five hours, the furthest used',()=>{
  const w=(id,seconds,used)=>({id,label:id,seconds,used});
  assert.equal(C.meterWindow([w('5h',18000,99),w('weekly',WEEK,26.4)]).id,'weekly');                                // never the five-hour one beside a longer one
  assert.equal(C.meterWindow([w('5h',18000,0),w('weekly',WEEK,84.59),w('monthly',2592000,61.14)]).id,'weekly');     // a week nearer its end than its month
  assert.equal(C.meterWindow([w('5h',18000,0),w('weekly',WEEK,12),w('monthly',2592000,61.14)]).id,'monthly');
  assert.equal(C.meterWindow([w('5h',18000,0),w('weekly',WEEK,0),w('monthly',2592000,0)]).id,'monthly');            // equally used: the longer
  assert.equal(C.meterWindow([w('5h',18000,12)]).id,'5h');                                                          // alone, the five-hour one is all there is
  assert.equal(C.meterWindow([]),null);assert.equal(C.meterWindow(undefined),null);assert.equal(C.meterWindow([{id:'x',seconds:WEEK,used:null}]),null);
  assert.deepEqual([18000,86400,WEEK,2592000,2678400].map(seconds=>C.windowWords({seconds})),['the five hours','the day','the week','the month','the month']);
  assert.equal(C.windowWords({seconds:null,label:'pool',id:'p'}),'its pool window');
});

test('the line under a pill is the meter itself, now: what is used of its window and when it resets, in Eastern time; an old reading, a balance and no meter say so',()=>{
  // Formatter-only values from the legacy chart fixture. Production saved clocks are proved in usage-truth.test.cjs.
  const source=B.day.burn,burn={...source,pills:source.pills.map(({now,...p})=>({...p,now:C.pillNow(source,p,source.edge)}))};
  const by=Object.fromEntries(burn.pills.map(p=>[p.key,p])),NOW=T0+3*H+240,say=(pill,now=NOW,b=burn)=>C.meterWords(b,pill,now,B.day.asOf),line=(key,now)=>say(by[key],now);
  assert.equal(burn.edge,T0+3*H);
  assert.deepEqual(line('claude:personal').parts,[['tk-pnow','27% of the week'],['tk-pdim',' · 01-19 03:00 ET']]);
  assert.deepEqual([line('claude:personal').text,line('claude:personal').state],['27% of the week · 01-19 03:00 ET','ok']);
  assert.equal(line('claude:personal/fable').text,'5% of the week · 01-19 03:00 ET');             // Fable's own weekly meter
  assert.equal(line('claude:work').text,'5% of the week · 01-17 03:00 ET');
  assert.equal(line('chatgpt:work').text,'43% of the week · 01-15 09:00 ET');
  assert.equal(line('kimi').text,'53% of the month · 01-28 03:00 ET');                             // 52.8 on the meter: a whole percent on the line
  assert.equal(line('glm').text,'26% of the week · 01-18 21:00 ET');                               // its week, never its five hours
  assert.deepEqual([line('grok').text,line('grok').state],['13% of the week 2.1 h ago · 01-18 11:00 ET','old']);   // not read for two hours: it says how old
  assert.equal(line('grok',NOW+3600).text,'13% of the week 3.1 h ago · 01-18 11:00 ET');           // only an old reading's age moves, with the clock
  assert.equal(line('claude:personal',NOW+3600).text,line('claude:personal').text);
  assert.deepEqual([line('openrouter').text,line('openrouter').state],['$400 left · no reset','ok']);   // a cash balance: what is left, never a percent
  assert.deepEqual([line('go').text,line('go').state],['no meter since 01-12 03:00 ET','none']);   // no meter reading: said, never a percent
  assert.ok(!/%/.test(line('go').text+line('openrouter').text));
  // its own explanation says it all in words: every window of the meter, whole dates, then the two meanings side by side
  const title=line('claude:personal').title;
  assert.match(title,/^Claude personal now · the meter at the ledger’s edge \(06:00 ET\) · Max\nweekly: 27\.0% used · read 06:00 ET · resets 2027-01-19 03:00 ET, in 3\.9 d\n/);
  assert.match(title,/This line is the meter itself, now: .* It is the same in every view and under the pointer\.\nThe pill’s own number is another thing: → N% is where that window would land if the pace of this view, or of the bar you point at, kept up to its reset\.$/);
  assert.match(line('glm').title,/\n5h: 0\.00% used · read 06:00 ET · resets 2027-01-15 10:00 ET, in 3\.9 h\nweekly: 26\.4% used · read 06:00 ET · resets 2027-01-18 21:00 ET, in 3\.6 d · the one on the line\n/);
  assert.match(line('grok').title,/weekly: 13\.0% used · read 04:00 ET, 2\.1 h ago · resets/);assert.match(line('go').title,/^Go now: no meter reading since 2027-01-12 03:00 ET \(3\.1 d ago\)\. Its calls show as list-price dollars only, never a percent\.$/);
  assert.match(line('openrouter').title,/prepaid credit: \$400 left · read 06:00 ET · a cash balance has no window and no reset, so no percent\nThis line is the balance itself, now\./);
  // every case the fixture does not hold
  const pill=(now,extra={})=>({key:'x',name:'X',plan:null,windows:[],now,...extra}),win=(over={})=>({id:'weekly',label:'weekly',seconds:WEEK,unit:'percent',limit:100,model:null,estimated:false,at:NOW-120,used:30,resetsAt:NOW+3*86400,stale:false,...over});
  assert.equal(say(pill({windows:[win({estimated:true,used:84.59})]})).text,'85% of the week (est.) · 01-18 06:04 ET');                      // a ledger estimate says it is one
  assert.match(say(pill({windows:[win({estimated:true})]})).title,/weekly: 30\.0% used \(an estimate: our own calls at list prices\) · read/);
  assert.equal(say(pill({windows:[win({used:0.01})]})).text,'<1% of the week · 01-18 06:04 ET');assert.equal(say(pill({windows:[win({used:0})]})).text,'0% of the week · 01-18 06:04 ET');
  assert.equal(say(pill({windows:[win({used:104.2})]})).text,'104% of the week · 01-18 06:04 ET');
  assert.equal(say(pill({windows:[win({resetsAt:NOW+3*86400-31})]})).text,'30% of the week · 01-18 06:03 ET');      // a reset is written to the nearest minute:
  assert.equal(say(pill({windows:[win({resetsAt:NOW+3*86400-29})]})).text,'30% of the week · 01-18 06:04 ET');      // a meter's 10:59:59 is 11:00
  assert.equal(say(pill({windows:[win({resetsAt:NOW+320*86400})]})).text,'30% of the week · 2027-12-01 06:04 ET'); // most of a year away: with its year
  assert.equal(say(pill({windows:[win({resetsAt:null})]})).text,'30% of the week · no reset time');                 // a window nobody has opened
  assert.equal(say(pill({windows:[win({id:'5h',seconds:18000,used:90}),win({used:84.59,estimated:true}),win({id:'monthly',seconds:2592000,used:61.14,estimated:true})]})).text,'85% of the week (est.) · 01-18 06:04 ET');
  const passed=say(pill({windows:[win({at:NOW-300,resetsAt:NOW-60})]}));                                           // its reset has passed since the reading: old, whatever its age
  assert.deepEqual([passed.text,passed.state],['30% of the week 5 min ago · has reset since','old']);assert.match(passed.title,/its reset \(2027-01-15 06:03 ET\) has passed since/);
  assert.equal(say(pill({windows:[win({at:NOW-5*H,stale:true,used:51.25,seconds:2592000,id:'monthly'})]})).text,'51% of the month 5.0 h ago · 01-18 06:04 ET');
  const cash=say(pill({balance:{id:'credits',label:'prepaid credit',kind:'prepaid',at:NOW-7200,remaining:216.11,stale:true}}));
  assert.deepEqual([cash.text,cash.state],['$216 left 2.0 h ago · no reset','old']);assert.equal(say(pill({balance:{id:'credits',at:NOW-60,remaining:42.5,stale:false}})).text,'$42.50 left · no reset');
  assert.deepEqual([say(pill({since:null})).text,say(pill({since:null})).state],['no meter reading','none']);
  assert.equal(say(pill({since:NOW-400*86400})).text,'no meter since 2025-12-11 06:04 ET');
  const split=say(pill({split:['Claude personal','Fable personal','Claude work']},{name:'Claude'}));               // a family with no meter in an earlier view, read per login now
  assert.deepEqual([split.text,split.state],['now metered as 3 pills','none']);assert.match(split.title,/Now it is read as Claude personal, Fable personal, Claude work: a view that ends now shows them\./);
  // a server that does not send `now` yet: a view ending at the edge reads the same from the pills' own readings; an earlier view cannot know
  const bare={...burn,edge:undefined,pills:burn.pills.map(({now,...rest})=>rest)};
  assert.deepEqual(bare.pills.map(p=>C.meterWords(bare,p,NOW,B.day.asOf).text),burn.pills.map(p=>say(p).text));
  assert.deepEqual(C.pillNow(bare,bare.pills[0],B.day.asOf),burn.pills[0].now);assert.deepEqual(C.pillNow(bare,bare.pills.find(p=>p.key==='go'),B.day.asOf),{since:T0-72*H});
  const dayOld={...bare.pills.find(p=>p.key==='grok')};dayOld.windows=dayOld.windows.map(w=>({...w,reading:{...w.reading,at:T0+3*H-86401}}));
  assert.deepEqual(C.pillNow(bare,dayOld,B.day.asOf),{since:T0+3*H-86401});                                        // read over a day before the edge: since when, never that percent
  const earlier={...bare,asOf:B.day.asOf-3600},unknown=C.meterWords(earlier,earlier.pills[0],NOW,B.day.asOf);
  assert.deepEqual([unknown.text,unknown.state],['needs a pane-server restart','unknown']);assert.equal(C.pillNow(earlier,earlier.pills[0],B.day.asOf),null);
  assert.equal(C.meterWords({...burn,asOf:B.day.asOf-3600},burn.pills[0],NOW,B.day.asOf).text,line('claude:personal').text);   // with `now`, an earlier view says the same
  // the two meanings are said where the ribbon explains itself: its key, its ⓘ and About, and the pill's own tooltip
  assert.equal(C.BURN_KEY,'→ N%: where a subscription’s window lands at this pace · under each pill: what is used now, and when it resets (ET)');
  assert.match(C.burnAbout(burn).join('\n'),/Under each pill: the meter itself, now\. .* It is the reading at the ledger’s edge, the same whatever window, stretch or bar is in view\. The pill’s → N% is where that window lands at a pace, and does change with them\./);
  const ix=C.burnIndex(burn);assert.match(C.pillTitle(ix,ix.pills[0],T0,B.day.window.to),/\nThe line under the pill is another thing: the meter itself, now\.$/);
});

test('C10 edge-only enrolled pills with empty in-span series format truthfully without crashing or borrowing pill.now; numeric zero stays a reading',()=>{
  const asOf=T0+3*H,NOW=asOf+240,from=T0,to=asOf;
  const edgeWindowPill={key:'neon:personal',family:'neon',account:'neon:personal',labels:['neon:personal','personal'],name:'Neon personal',model:null,plan:null,trips:0,unpriced:0,
    windows:[
      {id:'5h',label:'5h',seconds:18000,unit:'percent',limit:null,scope:null,model:null,estimated:false,
        reading:{at:null,used:null,resetsAt:null,stale:true},step:null,rate:null,pending:null,periods:[]},
      {id:'weekly',label:'weekly',seconds:WEEK,unit:'percent',limit:null,scope:null,model:null,estimated:false,
        reading:{at:null,used:null,resetsAt:null,stale:true},step:null,rate:null,pending:null,periods:[]},
    ],
    now:{windows:[
      {id:'5h',label:'5h',seconds:18000,unit:'percent',limit:null,model:null,estimated:false,used:16.4,resetsAt:NOW+3600,at:NOW-200,observedAt:null,lastSampledAt:NOW-200,saved:true,stale:true},
      {id:'weekly',label:'weekly',seconds:WEEK,unit:'percent',limit:null,model:null,estimated:false,used:95.6,resetsAt:NOW+3*86400,at:NOW-200,observedAt:null,lastSampledAt:NOW-200,saved:true,stale:true},
    ]}};
  const edgeBalancePill={key:'openrouter:main',family:'openrouter',account:'openrouter:main',labels:['openrouter:main','main'],name:'OpenRouter',model:null,plan:null,trips:0,unpriced:0,
    windows:[],
    balance:{id:'credits',label:'prepaid credit',kind:'prepaid',unit:'usd',
      reading:{at:null,remaining:null,stale:true},step:null,rate:null,pending:null,periods:[],topUps:[]},
    now:{balance:{id:'credits',label:'prepaid credit',kind:'prepaid',remaining:238.66,at:NOW-200,observedAt:null,lastSampledAt:NOW-200,saved:true,stale:true}}};
  const zeroWindowPill={key:'claude:zero',family:'claude',account:'claude:zero',labels:['zero'],name:'Claude zero',model:null,plan:null,trips:0,unpriced:0,
    windows:[{id:'weekly',label:'weekly',seconds:WEEK,unit:'percent',limit:100,scope:null,model:null,estimated:false,
      reading:{at:asOf,used:0,resetsAt:asOf+WEEK,stale:false},step:null,rate:null,pending:null,periods:[]}],
    now:{windows:[{id:'weekly',label:'weekly',seconds:WEEK,unit:'percent',limit:100,model:null,estimated:false,used:0,resetsAt:asOf+WEEK,at:asOf,observedAt:asOf,lastSampledAt:asOf,saved:true,stale:false}]}};
  const zeroBalancePill={key:'openrouter:zero',family:'openrouter',account:'openrouter:zero',labels:['zero'],name:'OpenRouter zero',model:null,plan:null,trips:0,unpriced:0,
    windows:[],
    balance:{id:'credits',label:'prepaid credit',kind:'prepaid',unit:'usd',
      reading:{at:asOf,remaining:0,stale:false},step:null,rate:null,pending:null,periods:[],topUps:[]},
    now:{balance:{id:'credits',label:'prepaid credit',kind:'prepaid',remaining:0,at:asOf,observedAt:asOf,lastSampledAt:asOf,saved:true,stale:false}}};
  const burn={asOf,edge:asOf,cell:900,step:60,t0:T0-86400,count:108,lead:96,offset:-18000,over:100,cold:70,staleAfter:900,
    pills:[edgeWindowPill,edgeBalancePill,zeroWindowPill,zeroBalancePill],merged:[],skipped:[]};
  const ix=C.burnIndex(burn),by=Object.fromEntries(ix.pills.map(e=>[e.pill.key,e]));

  const winTitle=C.pillTitle(ix,by['neon:personal'],from,to);
  assert.match(winTitle,/5h: no meter reading in this view/);
  assert.match(winTitle,/weekly: no meter reading in this view/);
  assert.doesNotMatch(winTitle,/—% used|before the view’s edge|no burn in this view|95\.6|16\.4/);
  assert.match(winTitle,/\nThe line under the pill is another thing: the meter itself, now\.$/);

  const balTitle=C.pillTitle(ix,by['openrouter:main'],from,to);
  assert.match(balTitle,/prepaid credit: no meter reading in this view · no window, so no percent and no shade/);
  assert.doesNotMatch(balTitle,/— left|before the view’s edge|238|239/);

  const zeroWinTitle=C.pillTitle(ix,by['claude:zero'],from,to);
  assert.match(zeroWinTitle,/weekly: 0\.00% used/);
  assert.doesNotMatch(zeroWinTitle,/no meter reading in this view/);

  const zeroBalTitle=C.pillTitle(ix,by['openrouter:zero'],from,to);
  assert.match(zeroBalTitle,/prepaid credit: \$0\.0000 left/);
  assert.doesNotMatch(zeroBalTitle,/no meter reading in this view/);

  const winJudged=C.pillJudge(ix,by['neon:personal'],from,to);
  assert.equal(winJudged.kind,'window');assert.equal(winJudged.none,true);assert.equal(winJudged.over,false);assert.equal(winJudged.cold,null);assert.equal(winJudged.stale,true);
  assert.deepEqual(C.pillWords(winJudged),{text:'',mark:''});

  const balJudged=C.pillJudge(ix,by['openrouter:main'],from,to);
  assert.equal(balJudged.kind,'balance');assert.equal(balJudged.burning,false);assert.equal(balJudged.daysLeft,null);assert.equal(balJudged.stale,true);
  assert.deepEqual(C.pillWords(balJudged),{text:'',mark:''});

  const winMeter=C.meterWords(burn,edgeWindowPill,NOW,asOf);
  assert.match(winMeter.text,/96% of the week.*saved/);assert.match(winMeter.title,/saved · sampled/);
  assert.equal(edgeWindowPill.windows[1].reading.used,null);assert.deepEqual(edgeWindowPill.windows[1].periods,[]);

  const balMeter=C.meterWords(burn,edgeBalancePill,NOW,asOf);
  assert.match(balMeter.text,/\$239 left/);assert.match(balMeter.title,/saved · sampled/);
  assert.equal(edgeBalancePill.balance.reading.remaining,null);assert.deepEqual(edgeBalancePill.balance.periods,[]);
});
