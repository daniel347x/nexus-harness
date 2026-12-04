// Entirely synthetic regression data. The real recovered excerpt is exercised
// only through REPLY_SOURCE_FIXTURE from an evidence path outside Git.
const related = 'Yes, ship that fix.';
const before = `To the cleanup agent and block writer: the next part is a new topic. Please put it in a separate words-only block and leave these directions out of my message. Keep the short answer above with the old topic.`;
const words = `On another topic, I want to investigate a small reading list with six levels of detail. Please check the links between a quotation and my own comments. I want to confirm, confirm, confirm, confirm, confirm, confirm that the exact wording matters.

A second question is whether a note on a turn can be handled in the same way. This is separate from the patch above. Please investigate that new question rather than answer the old topic again.`;
const after = `To the block writer again: keep those new questions separate from the old topic, and remove this closing direction too.`;
const source = [related, before, words, after].join('\n\n');
const M = '<<<NOTE-BLOCK>>>', D = '<<<REPLY-DRAFT>>>', W = '<<<REPLY-WORDS>>>', O = '<<<REPLY-INSTRUCTIONS>>>';
const output = `${M}
### Shipping the fix
The Manager proposed shipping the fix.
${D}
${JSON.stringify([related])}
${M}
${W}
### Reading list questions
${D}
${JSON.stringify([words])}
${M}
${O}
${JSON.stringify([before, after])}`;
module.exports = { related, before, words, after, source, output, M, D, W, O };
