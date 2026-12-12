// The clickable-handle rule (static/handle-links.js findHandles) in a VM: which tokens are handles and exactly where.
// handle-links.html runs the actual module on actual pane markup in Chrome (decoration, hit-test, gestures, menu).
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const source=fs.readFileSync(path.join(__dirname,'../static/handle-links.js'),'utf8');

function api() {
  const ctx={document:{body:null,addEventListener(){}},setTimeout,clearTimeout};
  ctx.globalThis=ctx;
  require('./_app_metadata_fixture.cjs').inject(ctx);
  vm.runInNewContext(source,ctx);
  return ctx.opcHandleLinks;
}
const handles=text=>Array.from(api().findHandles(text),f=>f.handle);
const UUID='25a49a99-1dbc-4f66-9cd3-d8a9f60ec976';

test('handles: Anchor Points always, whole UUIDs, standalone 8-hex short UUIDs (digits-only included)',()=>{
  const yes=[
    ['[ap:X8TYWJ]','[ap:X8TYWJ]'],['see [ap:abc] here','[ap:abc]'],['x[ap:K7M2QF]y','[ap:K7M2QF]'],
    ['adee3c89','adee3c89'],['`adee3c89`','adee3c89'],['(adee3c89),','adee3c89'],['end adee3c89.','adee3c89'],
    ['Socket: 3f3754e2 ok','3f3754e2'],['**9e210387**','9e210387'],['"74bd1a7a"','74bd1a7a'],['[25a49a99]','25a49a99'],
    ['20261022','20261022'],['an all-digit 12345678 one','12345678'],['deadbeef','deadbeef'],
    [UUID,UUID],['root '+UUID+', then',UUID],['adee3c89\n','adee3c89'],['tree 2d10d8e0','2d10d8e0'],
  ];
  for (const [text,want] of yes) assert.deepEqual(handles(text),[want],JSON.stringify(text));
});

test('not handles: prefixes, paths, URLs, assignments, extensions, other lengths, 8-character uppercase hex, plain words',()=>{
  const no=['[ap:ab]','[ap:]','5433067','123456789','1287025a9a11',
    'a'.repeat(40),'#3fcf7aff','0x1234abcd','https://example.com/adee3c89/x','path/adee3c89','adee3c89.js','id=adee3c89',
    'sha256:adee3c89','opc-pane@adee3c89','ses_adee3c89','cc-1ebeaf49-0d70-4a64','carto-refresh-folder-da9953ab',
    'ADEE3C89','E:\\x\\adee3c89','adee3c89x','xadee3c89','adee3c89-1234','adee3c89_b','abcdefgh','database','feedback','.adee3c89',
    UUID+'.json','x'+UUID,UUID.toUpperCase()];
  for (const text of no) assert.deepEqual(handles(text),[],JSON.stringify(text));
});

test('bare six-character uppercase base36 AP cores normalize to bracketed handles, with high recall',()=>{
  const yes=['HV018A','QHUADA','DBOQI4','123456','000000','ABCDEF','RESULT'];
  for (const core of yes) {
    for (const text of [core,'see '+core+' here','`'+core+'`','('+core+'),','**'+core+'**',core+'.','['+core+']']) {
      assert.deepEqual(handles(text),['[ap:'+core+']'],JSON.stringify(text));
    }
    assert.deepEqual(handles('[ap:'+core+']'),['[ap:'+core+']'],'bracketed core is matched only once');
  }
});

test('bare AP cores keep the standalone exclusions and never match shorter, longer, lowercase or mixed-case tokens',()=>{
  const no=['HV018','HV018AA','QHUAD','QHUADAA','HV018Aword','wordHV018A','HV018A7','7HV018A',
    'HV018A_word','word_HV018A','HV018A-suffix','prefix-HV018A','ses_HV018A','cc-HV018A',
    '#HV018A','0xHV018A','/HV018A','path/HV018A','E:\\x\\HV018A','https://example.com/HV018A',
    'id=HV018A','@HV018A','opc-pane@HV018A','sha256:HV018A','.HV018A','HV018A.js',
    'hv018a','qhuada','result','Hv018A','Qhuada','12345','1234567'];
  for (const text of no) assert.deepEqual(handles(text),[],JSON.stringify(text));
});

test('offsets and several handles in one text, in order',()=>{
  const text='Read [ap:X8TYWJ] then 9e210387 and '+UUID+'.';
  const found=Array.from(api().findHandles(text),f=>({...f}));
  assert.deepEqual(found.map(f=>f.handle),['[ap:X8TYWJ]','9e210387',UUID]);
  for (const f of found) assert.equal(text.slice(f.start,f.end),f.handle);
});

test('bare cores keep six-character text offsets alongside unchanged AP, UUID and 8-hex matches',()=>{
  const text='HV018A [ap:QHUADA] DBOQI4 9e210387 '+UUID+' 123456 RESULT';
  const found=Array.from(api().findHandles(text),f=>({...f}));
  const tokens=['HV018A','[ap:QHUADA]','DBOQI4','9e210387',UUID,'123456','RESULT'];
  assert.deepEqual(found.map(f=>f.handle),['[ap:HV018A]','[ap:QHUADA]','[ap:DBOQI4]','9e210387',UUID,'[ap:123456]','[ap:RESULT]']);
  let from=0;
  tokens.forEach((token,i)=>{
    const start=text.indexOf(token,from),end=start+token.length;
    assert.deepEqual(found[i],{handle:found[i].handle,start,end});
    assert.equal(text.slice(found[i].start,found[i].end),token);
    from=end;
  });
});

test('loads without a page: no decoration, no listeners, the API frozen',()=>{
  const a=api();
  assert.equal(a.stats().decorated,false);
  assert.ok(Object.isFrozen(a));
  assert.equal(a.HOLD_MS<500,true);
});

test('Desk ids stay whole anywhere in a conversation, including replies, stamps and recorded paths',()=>{
  for (const text of ['DR-20261203-063','I read DR-20261203-063.','[desk:DR-20261203-063]',
    '[/desk:DR-20261203-063]','memory/rulings/DR-20261203-063.md','ruling:DR-20261203-063']) {
    assert.deepEqual(handles(text),['DR-20261203-063'],text);
    const found=api().findHandles(text)[0];
    assert.equal(text.slice(found.start,found.end),'DR-20261203-063');
  }
  for (const id of ['DR-20261203-1000','DR-20261203-123456789']) assert.deepEqual(handles(id),[id],'metadata accepts an unbounded sequence of at least three digits');
  for (const text of ['DR-20261203-06','DR-20261203-','prefixDR-20261203-063','DR-20261203-063-extra'])
    assert.deepEqual(handles(text),[],text);
  assert.deepEqual(handles('DR-20261203-063 [ap:QJ17FX] DR-20261203-060'),['DR-20261203-063','[ap:QJ17FX]','DR-20261203-060']);
});

test('handle grammars are read dynamically, with capture groups isolated from bare AP normalization',()=>{
  const ctx={};
  const metadata={identities:{anchor:{inline_pattern:'\\[custom:([A-Za-z]+)\\]'},memory:{patterns:{DR:'^RULING-([0-9]{4,})$'}}}};
  ctx.opcAppMetadata={get:()=>metadata};
  vm.runInNewContext(source,ctx);
  const found=text=>Array.from(ctx.opcHandleLinks.findHandles(text),f=>f.handle);
  assert.deepEqual(found('[custom:Example] RULING-1234 ABC123'),['[custom:Example]','RULING-1234','[ap:ABC123]']);
  metadata.identities.memory.patterns.DR='^DECISION-[0-9]{5,}$';
  assert.deepEqual(found('RULING-1234 DECISION-12345'),['DECISION-12345']);
});
