const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm'),crypto=require('node:crypto');
const root=path.join(__dirname,'../static');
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
