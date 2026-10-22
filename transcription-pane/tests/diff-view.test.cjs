const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),crypto=require('node:crypto');
const root=path.join(__dirname,'../static');
function api(source=fs.readFileSync(path.join(root,'diff-view.js'),'utf8')) {const ctx={};vm.runInNewContext(source,ctx);return ctx.opcDiffView;}
const hunk={oldStart:41,oldLines:3,newStart:61,newLines:4,lines:[' ctx','-old','+new','+extra',' tail','\\ No newline at end of file']};
test('true non-1 starts, exact characters and marker without fabricated numbers',()=>{
  const lines=api().lineModel(hunk);
  assert.deepEqual(Array.from(lines,x=>[x.old,x.next]),[[41,61],[42,null],[null,62],[null,63],[43,64],[null,null]]);
  assert.equal(lines[5].text,'\\ No newline at end of file');
  assert.equal(api().lineModel({...hunk,oldStart:0,newStart:1,lines:['+\tλ <>&']} )[0].text,'\tλ <>&');
  assert.equal(api().lineModel({...hunk,lines:[]}).length,0);
});
test('change runs pair with honest blank opposite cells',()=>{
  const a=api(),rows=a.pairLines(a.lineModel(hunk));
  assert.equal(rows[1].left.text,'old');assert.equal(rows[1].right.text,'new');
  assert.equal(rows[2].left,null);assert.equal(rows[2].right.text,'extra');
  const deleted=a.pairLines(a.lineModel({...hunk,lines:['-one','-two']}));
  assert.equal(deleted.length,2);assert.equal(deleted[1].right,null);
  assert.equal(rows.reduce((n,r)=>n+r.count,0),6);
});
test('container threshold and explicit override',()=>{
  const a=api();for(const w of [0,390,899])assert.equal(a.effectiveLayout('auto',w),'inline');
  for(const w of [900,1200])assert.equal(a.effectiveLayout('auto',w),'split');
  assert.equal(a.effectiveLayout('inline',1200),'inline');assert.equal(a.effectiveLayout('split',390),'split');
});
test('whole-side highlighting preserves multiline tokens and exact code; absent/unknown is plain',()=>{
  const a=api(),hl=require(path.join(root,'vendor/highlight.min.js'));
  assert.equal(a.languageForPath('src/foo.ts',hl),'typescript');assert.equal(a.languageForPath('foo.unknown',hl),null);
  const texts=['/* first','second */','const x = "λ";'];let calls=0;
  const spy={highlight:(...args)=>{calls++;assert.equal(args[0],texts.join('\n'));return hl.highlight(...args);}};
  const out=a.highlightSide(texts,'javascript',spy);assert.equal(calls,1);assert.equal(out.colored,true);
  assert.ok(out.lines[1].some(t=>t.classes.includes('hljs-comment')));
  assert.deepEqual(Array.from(out.lines,l=>l.map(t=>t.text).join('')),texts);
  for(const language of [null,'not-a-language'])assert.equal(a.highlightSide(texts,language,hl).colored,false);
  assert.equal(a.highlightSide(texts,'javascript',null).colored,false);
});
test('pinned common-language browser release, license and source agree',()=>{
  const hash=crypto.createHash('sha256').update(fs.readFileSync(path.join(root,'vendor/highlight.min.js'))).digest('hex');
  assert.equal(hash,'c4a399dd6f488bc97a3546e3476747b3e714c99c57b9473154c6fb8d259b9381');
  const readme=fs.readFileSync(path.join(root,'vendor/README.md'),'utf8');
  assert.ok(readme.includes(hash));assert.ok(readme.includes('highlight.js 11.11.1 (@highlightjs/cdn-assets)'));
  assert.ok(readme.includes('https://registry.npmjs.org/@highlightjs/cdn-assets/-/cdn-assets-11.11.1.tgz'));
  assert.ok(fs.statSync(path.join(root,'vendor/highlight-LICENSE')).size>100);
  const ctx={};vm.runInNewContext(fs.readFileSync(path.join(root,'vendor/highlight.min.js'),'utf8'),ctx);
  assert.equal(ctx.hljs.versionString,'11.11.1');assert.ok(ctx.hljs.getLanguage('javascript'));
});
