// A collapsed note's preview is its opening summary (seen-latest.js noteSummary): the note up to its first section break.
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const source=fs.readFileSync(path.join(__dirname,'../static/seen-latest.js'),'utf8');
const ctx={setTimeout,clearTimeout};vm.runInNewContext(source,ctx);
const summary=ctx.opcSeenLatest.noteSummary;

test('note summary: the blocks ✍️ keeps end at the first section break, whichever of ---, *** or ___ it is',()=>{
  assert.equal(summary('**Opening** summary\nline two\n\n---\n\nThe body.\n\n---\n\nMore.'),'**Opening** summary\nline two');
  assert.equal(summary('Summary.\n\n***\n\nBody.'),'Summary.');
  assert.equal(summary('Summary.\n\n___\n\nBody.'),'Summary.');
  assert.equal(summary('Summary.\n\n - - -\n\nBody.'),'Summary.');
  assert.equal(summary('Summary.\r\n\r\n---\r\n\r\nBody.'),'Summary.');
});

test('note summary: a note with no break is all summary; nothing or blank lines stay as they are',()=>{
  assert.equal(summary('One block\nwith two lines.'),'One block\nwith two lines.');
  assert.equal(summary(''),'');
  assert.equal(summary(null),'');
  assert.equal(summary('---\n\nThe words after a leading rule.\n\n---\n\nRest.'),'---\n\nThe words after a leading rule.');
});

test('note summary: a rule inside a code fence, a heading underline or four-space code is no break',()=>{
  assert.equal(summary('Intro\n\n```\n---\n```\n\nStill the summary.\n\n---\n\nBody.'),'Intro\n\n```\n---\n```\n\nStill the summary.');
  assert.equal(summary('Intro\n\n~~~~md\n***\n~~~\n~~~~\n\nAfter.\n\n***\n\nBody.'),'Intro\n\n~~~~md\n***\n~~~\n~~~~\n\nAfter.');
  assert.equal(summary('A heading\n---\nIts words.\n\n---\n\nBody.'),'A heading\n---\nIts words.');
  assert.equal(summary('Intro\n\n    ---\n\nAfter.'),'Intro\n\n    ---\n\nAfter.');
  // Under a list item or an ATX heading a line of dashes is a rule, not an underline.
  assert.equal(summary('- an item\n---\nBody.'),'- an item');
  assert.equal(summary('# Heading\n---\nBody.'),'# Heading');
});

test('note summary: a long note with no break is cut at a blank line past the length the clamp could ever show',()=>{
  const para='A long paragraph of dictated words. '.repeat(20).trim(),note=Array(12).fill(para).join('\n\n'),cut=summary(note);
  assert.ok(cut.length>2000&&cut.length<note.length&&note.startsWith(cut)&&!cut.endsWith('\n'));
  assert.equal(summary('x'.repeat(5000)),'x'.repeat(5000));
});
