// 📊 Tokens' DOM-free half (static/tokens-core.js): the request a set of choices makes, the windows the presets name, how
// series stack, and what the snapshot files and the About panel say. tokens-view.html runs it in real Chrome with tokens.js.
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
