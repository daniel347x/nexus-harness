// Read Aloud's browser half: the request Refine's engine assembles from the read-aloud prompt parts, and the
// provider settings the player reads. Offline: the three real scripts in a Node VM, a localStorage stub, no
// page, no fetch, no provider key.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const staticDir = path.join(__dirname, '..', 'static');
const defaults = fs.readFileSync(path.join(staticDir, 'refine-defaults.js'), 'utf8');
const core = fs.readFileSync(path.join(staticDir, 'refine-core.js'), 'utf8');
const readAloud = fs.readFileSync(path.join(staticDir, 'read-aloud.js'), 'utf8');
const SEPARATOR = '\n\n---\n\n';

function storage(saved = {}) {
  const values = new Map(Object.entries(saved));
  return {
    getItem: name => (values.has(name) ? values.get(name) : null),
    setItem: (name, value) => { values.set(name, String(value)); },
    removeItem: name => { values.delete(name); },
    clear: () => values.clear(),
  };
}

function boot(saved = {}) {
  const store = storage(saved);
  const context = { btoa, localStorage: store };
  vm.createContext(context);
  vm.runInContext(defaults + '\n' + core + '\n' + readAloud, context, { filename: 'read-aloud.vm.js' });
  const parts = vm.runInContext('({system: READ_ALOUD_DEFAULT_SYSTEM_PROMPT, context: READ_ALOUD_DEFAULT_CONTEXT_PREAMBLE,'
    + ' message: READ_ALOUD_DEFAULT_MESSAGE_PREAMBLE, finalfence: READ_ALOUD_DEFAULT_FINAL_FENCE})', context);
  return { api: context.opcReadAloud, store, context, parts };
}

// Plain host objects: the VM's own prototypes must not decide a deep comparison.
function plain(value) {
  return JSON.parse(JSON.stringify(value));
}

function block(user, tag) {
  return user.match(new RegExp(`<${tag}>\\n([\\s\\S]*?)\\n</${tag}>`))?.[1] ?? null;
}

// The history the server's readers hand over: "[USER]/[ASSISTANT]" blocks joined by Refine's separator, with one
// cumulative UTF-16 end boundary per block (the leading separator belongs to the block after the first).
function historyOf(turns) {
  const history = turns.join(SEPARATOR);
  let end = 0;
  const boundaries = turns.map((turn, index) => {
    end += (index ? SEPARATOR.length : 0) + turn.length;
    return { id: 'block-' + index, end };
  });
  assert.equal(boundaries.at(-1).end, history.length);
  return { history, boundaries };
}

test('the request carries the read-aloud system prompt and the message between its tags', () => {
  const f = boot();
  const text = 'Manager said [ap:ABC123] and left /tmp/x alone.';
  const request = f.api.request({ text });
  assert.equal(request.system, f.parts.system);
  assert.equal(request.transcription, text);
  assert.equal(block(request.user, 'message'), text);
  assert.match(request.user, /\[ap:ABC123\]/);              // no dictionary was applied
  assert.doesNotMatch(request.user, /PROTECTED TERMS/);     // and none is claimed
  assert.doesNotMatch(request.user, /DRAFT BEFORE|DRAFT AFTER/);
  assert.equal(plain(request.anthropicUser).length, 1);
  assert.deepEqual(plain(request.anthropicUser), [{ type: 'text', text: request.user }]);
});

test('the user message orders the chat-history preamble, the message preamble and the final fence', () => {
  const f = boot();
  const { history, boundaries } = historyOf(['[USER]\nOld question.', '[ASSISTANT]\nOld answer.']);
  const text = 'New instruction to read.';
  const request = f.api.request({ text, speaker: 'the Conductor', history, historyBoundaries: boundaries });
  const order = ['===== CHAT HISTORY (READ-ONLY)', '<chat-history>', '</chat-history>', '===== MESSAGE TO READ ALOUD',
    '<message>', '</message>', '===== FINAL INSTRUCTION'].map(marker => request.user.indexOf(marker));
  assert.ok(order.every((at, index) => at >= 0 && (index === 0 || at > order[index - 1])), JSON.stringify(order));
  assert.equal(block(request.user, 'chat-history'), history);
  assert.equal(block(request.user, 'message'), text);
  assert.match(request.user, /written by the Conductor/);   // {{speaker}} substituted
  assert.doesNotMatch(request.user, /\{\{(speaker|message|context|transcription)\}\}/);
  assert.ok(request.user.endsWith(f.parts.finalfence));
  assert.ok(request.user.startsWith('===== CHAT HISTORY'));
});

test('no history means no chat-history block at all', () => {
  const f = boot();
  for (const history of ['', '   \n\t ']) {
    const request = f.api.request({ text: 'Only the message.', history, historyBoundaries: [{ id: 'stale', end: 1 }] });
    assert.doesNotMatch(request.user, /CHAT HISTORY|<chat-history>/);
    assert.ok(request.user.startsWith('===== MESSAGE TO READ ALOUD'));
    assert.equal(request.history, '');
    assert.equal(plain(request.anthropicUser).length, 1);
  }
  assert.equal(block(f.api.request({ text: 'Hi.' }).user, 'message'), 'Hi.');
});

test('an unknown speaker falls back to the neutral phrase instead of an empty slot', () => {
  const f = boot();
  const request = f.api.request({ text: 'Something to read.' });
  assert.match(request.user, /written by the speaker/);
});

test('the history is one Anthropic block per turn, cached on the last history turn', () => {
  const f = boot();
  const turns = ['[USER]\nOne.', '[ASSISTANT]\nTwo.', '[USER]\nThree.'];
  const { history, boundaries } = historyOf(turns);
  const request = f.api.request({ text: 'Read this.', history, historyBoundaries: boundaries });
  const blocks = plain(request.anthropicUser);
  assert.equal(blocks.length, 4);                                   // three turns + the volatile remainder
  assert.equal(blocks.map(entry => entry.text).join(''), request.user);
  assert.ok(blocks[0].text.startsWith('===== CHAT HISTORY (READ-ONLY)'));
  assert.ok(blocks[0].text.endsWith(turns[0]));
  assert.equal(blocks[1].text, SEPARATOR + turns[1]);
  assert.equal(blocks[2].text, SEPARATOR + turns[2]);
  assert.deepEqual(blocks.slice(0, 3).map(entry => entry.cache_control ? 'cached' : 'plain'),
    ['plain', 'plain', 'cached']);
  assert.deepEqual(blocks[2].cache_control, { type: 'ephemeral', ttl: '1h' });  // Refine's one-hour breakpoint
  assert.ok(blocks[3].text.startsWith('\n</chat-history>\n\n'));
  assert.ok(blocks[3].text.endsWith(f.parts.finalfence));
  assert.equal(blocks[3].cache_control, undefined);
});

test('unusable boundary metadata still splits the history at Refine separators, with no breakpoint moved', () => {
  const f = boot();
  const turns = ['[USER]\nOne.', '[ASSISTANT]\nTwo.', '[USER]\nThree.'];
  const { history } = historyOf(turns);
  for (const historyBoundaries of [undefined, [], [{ id: 'short', end: 3 }],
    historyOf(turns).boundaries.map(entry => ({ id: entry.id, end: entry.end + 40 }))]) {
    const blocks = plain(f.api.request({ text: 'x', history, historyBoundaries }).anthropicUser);
    assert.equal(blocks.length, 4);
    assert.equal(blocks[1].text, SEPARATOR + turns[1]);
    assert.equal(blocks[2].text, SEPARATOR + turns[2]);
    assert.equal(blocks[2].cache_control === undefined, false);
  }
});

test('a saved part overrides its default', () => {
  const f = boot({ refine_read_aloud_system_prompt: 'CUSTOM SPOKEN-WORD SYSTEM PROMPT',
    refine_read_aloud_message_preamble: '===== CUSTOM MESSAGE =====\n<message>\n{{message}}\n</message>' });
  const parts = f.api.parts();
  assert.deepEqual(Object.keys(parts).sort(), ['read_aloud_context', 'read_aloud_finalfence', 'read_aloud_message',
    'read_aloud_system']);
  assert.equal(parts.read_aloud_system, 'CUSTOM SPOKEN-WORD SYSTEM PROMPT');
  assert.equal(parts.read_aloud_message, '===== CUSTOM MESSAGE =====\n<message>\n{{message}}\n</message>');
  assert.equal(parts.read_aloud_context, f.parts.context);      // untouched parts keep their defaults
  assert.equal(parts.read_aloud_finalfence, f.parts.finalfence);
  const request = f.api.request({ text: 'Read me out.' });
  assert.equal(request.system, 'CUSTOM SPOKEN-WORD SYSTEM PROMPT');
  assert.match(request.user, /===== CUSTOM MESSAGE =====/);
  assert.equal(block(request.user, 'message'), 'Read me out.');
});

test('a saved part that lost its required placeholder falls back to the default', () => {
  const f = boot({ refine_read_aloud_message_preamble: 'a message with no slot',
    refine_read_aloud_context_preamble: 'history with no slot' });
  const parts = f.api.parts();
  assert.equal(parts.read_aloud_message, f.parts.message);
  assert.equal(parts.read_aloud_context, f.parts.context);
  const request = f.api.request({ text: 'Still readable.', history: 'Old turn.' });
  assert.equal(block(request.user, 'message'), 'Still readable.');
  assert.equal(block(request.user, 'chat-history'), 'Old turn.');
});

test('ownSettings starts from the phone defaults: Anthropic, claude-opus-5-5, medium thinking, whole history', () => {
  const f = boot();
  assert.deepEqual(plain(f.api.ownSettings()), { provider: 'anthropic', model: 'claude-opus-5-5', apiKey: '',
    thinking: 'medium', outputTokens: null, historyMode: 'whole', budgetKb: 50 });
});

test('ownSettings follows the saved Refine keys and refuses an unknown provider or thinking level', () => {
  const f = boot({ refine_provider: 'openrouter', refine_openrouter_api_key: 'offline-fixture-not-a-key',
    refine_openrouter_model: 'anthropic/claude-opus-5.5', refine_think_level: 'extreme',
    refine_history_mode: 'budgeted' });
  const settings = plain(f.api.ownSettings());
  assert.equal(settings.provider, 'openrouter');
  assert.equal(settings.model, 'anthropic/claude-opus-5.5');
  assert.equal(settings.apiKey, 'offline-fixture-not-a-key');
  assert.equal(settings.thinking, 'medium');       // 'extreme' is not one of Refine's levels
  assert.equal(settings.historyMode, 'budgeted');
  assert.equal(boot({ refine_provider: 'no-such-provider' }).api.ownSettings().provider, 'anthropic');
  assert.equal(boot({ refine_history_mode: 'recent' }).api.ownSettings().historyMode, 'whole');
});

test('the first saved model is the fallback when no model is chosen', () => {
  const listed = boot({ refine_provider: 'deepinfra', refine_deepinfra_models_list: '["first/model","second/model"]' });
  assert.equal(listed.api.ownSettings().model, 'first/model');
  const empty = boot({ refine_provider: 'deepinfra', refine_deepinfra_models_list: '[]' });
  assert.equal(empty.api.ownSettings().model, 'zai-org/GLM-5.2');   // the built-in default
  const broken = boot({ refine_provider: 'deepinfra', refine_deepinfra_models_list: 'not json' });
  assert.equal(broken.api.ownSettings().model, 'zai-org/GLM-5.2');
});

test('an item key carries the backend, conversation, message and part, defaulting to text', () => {
  const f = boot();
  assert.deepEqual(plain(f.api.itemKey({ backend: 'claude', conversation: 'conv-1', message: 'msg-1' })),
    { backend: 'claude', conversation: 'conv-1', message: 'msg-1', part: 'text' });
  assert.deepEqual(plain(f.api.itemKey({ backend: 'opencode', conversation: 'ses_1', message: 'msg_2',
    part: 'thinking:2' })), { backend: 'opencode', conversation: 'ses_1', message: 'msg_2', part: 'thinking:2' });
});
