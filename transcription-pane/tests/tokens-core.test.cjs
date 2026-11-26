// 📊 Tokens' DOM-free half (static/tokens-core.js): the request a set of choices makes, the windows the presets name, how
// series stack, when a pane that follows the ledger checks it next and what its status line says, and what the snapshot
// files and the About panel say. tokens-view.html runs it in real Chrome with tokens.js.
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path');
const C=require('../static/tokens-core.js');
const A=JSON.parse(fs.readFileSync(path.join(__dirname,'fixtures/tokens/answers.json'),'utf8'));
const T0=1800000000,H=3600;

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
  assert.equal(C.rowValue(row,'points',false,'claude'),row.cost.families.claude.points);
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
  assert.deepEqual(byTag('several'),[C.TAG_COLORS.several]);assert.ok(byTag('value').every(c=>C.PALETTE.includes(c)));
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
  assert.match(caption[2],/^Ledger through 01-15 11:00Z \(build\) · line rules l1$/);
  assert.match(C.caption(A.pieces,{programs:'all'})[1],/whole pieces/);
  assert.equal(C.selectionText(A.full,{programs:[{key:'[ap:FULLAA]',label:'The full fixture'}],filters:{kind:[{key:'audit',label:'audit'}]}}),'The full fixture · kind: audit');
  const said=C.honesty(A.all).join('\n');
  assert.match(said,/same rule as oc\.sh view --usage/);assert.match(said,/1 had no recorded start/);assert.match(said,/1 ran over 15 minutes/);
  assert.match(said,/Claude counts its thinking inside its output/);assert.match(said,/1 round trips have unknown usage .* and 1 have neither an API price nor GLM credits/);
  assert.match(said,/A subscription without a rate shows dollars or credits, never points/);assert.match(said,/neither is guessed into a line/);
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
  assert.equal(table.length,3+1+A.full.rows.length+1);assert.ok(table.some(l=>/^unplaced,no unit named,missing,/.test(l)));assert.ok(table.some(l=>/^program-wide,/.test(l)));
  assert.equal(C.fileStem(A.all,state),'tokens_20270115T0800Z_20270115T1100Z_all-programs');
  assert.equal(C.fileStem(A.pieces,{programs:[{key:'[ap:FULLAA]',label:'The full fixture'}]}),'tokens_20270115T1000Z_20270115T1100Z_pieces_The-full-fixture');
});
