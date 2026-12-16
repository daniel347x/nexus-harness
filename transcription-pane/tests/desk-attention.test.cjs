const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../static/message-markdown.js'), 'utf8');
const RID = 'DR-20270115-004', copy = value => JSON.parse(JSON.stringify(value));
const stamp = attention => `[desk:${RID}]\nTitle: A readable question\nProgram: [ap:ABC123]\nOutcome: to-manager\nState: active\n${attention === null ? '' : 'Attention: ' + attention + '\n'}[/desk:${RID}]`;
function setup(fetch) {
  const doc = {getSelection: () => ({isCollapsed: true}), addEventListener() {}, removeEventListener() {}};
  class Element {
    constructor(tag) {this.tagName = tag; this.children = []; this.dataset = {}; this.ownerDocument = doc; this.textContent = '';}
    append(...nodes) {this.children.push(...nodes);}
    replaceChildren(...nodes) {this.children = nodes;}
    setAttribute(name, value) {this[name] = value;}
    addEventListener() {}
    contains(node) {return this.children.includes(node);}
  }
  doc.createElement = tag => new Element(tag); doc.head = new Element('head');
  const win = {console, fetch, Promise}; doc.defaultView = win; vm.runInNewContext(source, win);
  return {api: win.opcMessageMarkdown, doc, node: new Element('div')};
}

for (const [header, expected] of [['3 (high)', 3], ['2 (worth a look)', 2], ['7', 7], [null, undefined], ['high', undefined]]) {
  test((expected === undefined ? 'preserved green: ' : 'behavioral red: ') + 'Attention header ' + String(header), () => {
    const {api} = setup(), entry = api.deskMessageEntries(stamp(header))[0];
    if (expected === undefined) {
      assert.equal(Object.hasOwn(entry, 'attention'), false);
      assert.deepEqual(copy(entry), {id: RID, title: 'A readable question', program: '[ap:ABC123]', outcome: 'to-manager', state: 'active', legacy: false});
    } else assert.equal(entry.attention, expected);
  });
}

test('behavioral red: the ring appears only on high information and never changes its nature', () => {
  const {api, node} = setup();
  api.render(node, stamp('3 (high)'), true, {desk: true});
  const mark = node.children[1].children[0];
  assert.equal(mark.textContent, 'ℹ️'); assert.equal(mark.dataset.attention, 'high');
  assert.equal(mark.title, 'Information from the Desk: worth your attention; no decision needed');
  api.render(node, stamp('3 (high)').replace('to-manager', 'to-dan'), true, {desk: true});
  assert.equal(node.children[1].children[0].textContent, '✋');
  assert.equal(node.children[1].children[0].dataset.attention, undefined);
});

for (const [entryAttention, recordAttention, expected] of [[3, 2, undefined], [2, 3, 'high'], [3, '2', 'high']]) {
  test('behavioral red: current integer attention takes precedence and clears a stale ring ' + JSON.stringify([entryAttention, recordAttention]), async () => {
    let answer;
    const {api, node} = setup(() => new Promise(resolve => {answer = resolve;}));
    // A legacy title makes the existing label reader run; no new call-site option or fetch is needed.
    const text = stamp(String(entryAttention)).replace('Title: A readable question\n', '');
    api.render(node, text, true, {desk: true});
    const mark = node.children[1].children[0];
    assert.equal(mark.dataset.attention, entryAttention === 3 ? 'high' : undefined);
    answer({ok: true, text: async () => JSON.stringify({ok: true, rulings: [{id: RID, title: 'Current title', outcome: 'to-manager',
      state: 'answered', attention: recordAttention}]})});
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(mark.dataset.attention, expected);
    assert.equal(mark.textContent, 'ℹ️');
  });
}
