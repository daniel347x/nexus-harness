/* Transcription Control · OpenCode — the pane beside CodeNomad (Chrome split view).
 *
 * Dan dictates into the box (Wispr Flow types there), ✨ Refine cleans it with the open conversation as context,
 * 📤 Send posts it to the OpenCode session, and CodeNomad shows it. Which session: the CodeNomad watcher
 * extension reports the one CodeNomad has open (relayed by server.py), or Dan picks one by hand.
 *
 * Refine is the TypingMind widget's Refine, ported: the same four editable prompt parts (refine-defaults.js,
 * copied verbatim), the same dictionary protect-list, providers, thinking levels, retry and timeout rules, and
 * the SAME localStorage key names, so the widget's settings import 1:1. What changed: the context is no longer
 * hand-copied into slots; it is read from OpenCode, the newest messages first, up to the budget. Only Dan's
 * messages and the assistant's prose go in, never tool calls (Anthropic flags tool inputs sent back inside a
 * user message).
 */
'use strict';

// ---------------------------------------------------------------- settings (widget-compatible key names)
const K = {
  provider: 'refine_provider',
  think: 'refine_think_level',
  dict: 'refine_dictionary',
  totalCost: 'refine_total_cost',
  key: { anthropic: 'refine_anthropic_api_key', openrouter: 'refine_openrouter_api_key', deepinfra: 'refine_deepinfra_api_key' },
  model: { anthropic: 'refine_anthropic_model', openrouter: 'refine_openrouter_model', deepinfra: 'refine_deepinfra_model' },
  models: { anthropic: 'refine_anthropic_models_list', openrouter: 'refine_openrouter_models_list', deepinfra: 'refine_deepinfra_models_list' },
  // pane-only
  ctxKb: 'pane_context_kb',
  targetMode: 'pane_target_mode',
  lastSent: 'pane_last_sent',
  draft: 'pane_draft',
};
const IMPORTABLE = /^refine_(provider|think_level|dictionary|total_cost|system_prompt|context_preamble|transcription_preamble|final_fence|(anthropic|openrouter|deepinfra)_(api_key|model|models_list))$/;
const PROVIDERS = {
  anthropic: { label: 'Anthropic (Claude)', models: ['claude-opus-4-8', 'claude-sonnet-5', 'claude-opus-4-7', 'claude-haiku-4-5'] },
  openrouter: { label: 'OpenRouter', models: ['anthropic/claude-opus-4.8', 'anthropic/claude-sonnet-5', 'anthropic/claude-haiku-4.5'] },
  deepinfra: { label: 'DeepInfra', models: ['zai-org/GLM-5.2'] },
};
const ENDPOINT = {
  anthropic: 'https://api.anthropic.com/v1/messages',
  openrouter: 'https://openrouter.ai/api/v1/chat/completions',
  deepinfra: 'https://api.deepinfra.com/v1/openai/chat/completions',
};
const ANTHROPIC_PRICING = { opus: [5, 25, 0.5], sonnet: [3, 15, 0.3], haiku: [1, 5, 0.1] }; // $/MTok in, out, cache read
const MAX_TOKENS = 8192;
const PARTS = [
  { id: 'system', label: 'System prompt (cleanup behavior)', storage: 'refine_system_prompt', def: REFINE_DEFAULT_SYSTEM_PROMPT, requires: [] },
  { id: 'context', label: 'Context preamble (before <context>)', storage: 'refine_context_preamble', def: REFINE_DEFAULT_CONTEXT_PREAMBLE, requires: ['{{context}}'] },
  { id: 'transcription', label: 'Transcription preamble (before text)', storage: 'refine_transcription_preamble', def: REFINE_DEFAULT_TRANSCRIPTION_PREAMBLE, requires: ['{{transcription}}'] },
  { id: 'finalfence', label: 'Final instruction fence (anti-injection)', storage: 'refine_final_fence', def: REFINE_DEFAULT_FINAL_FENCE, requires: [] },
];

const $ = (id) => document.getElementById(id);
const ls = {
  get: (k, d = null) => { const v = localStorage.getItem(k); return v === null ? d : v; },
  set: (k, v) => localStorage.setItem(k, v),
  del: (k) => localStorage.removeItem(k),
};
function status(msg, kind = '') { const el = $('status'); el.textContent = msg; el.className = 'status ' + kind; }
function kb(bytes) { return (bytes / 1024).toFixed(1) + ' KB'; }
function utf8len(s) { return new TextEncoder().encode(s).length; }
function short(sid) { return sid ? sid.slice(0, 12) + '…' : ''; }

// ---------------------------------------------------------------- OpenCode (through server.py's /oc proxy)
async function oc(method, path, body) {
  const resp = await fetch('/oc' + path, {
    method,
    headers: body !== undefined ? { 'Content-Type': 'application/json' } : {},
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  let parsed = null;
  try { parsed = await resp.json(); } catch (e) {}
  if (!resp.ok) {
    const msg = (parsed && (parsed.message || parsed.error)) || ('HTTP ' + resp.status);
    const err = new Error(msg); err.status = resp.status; throw err;
  }
  return parsed && typeof parsed === 'object' && 'data' in parsed ? parsed : { data: parsed };
}

// ---------------------------------------------------------------- target session
const state = {
  sessions: [],          // recent sessions for the picker
  watcher: null,         // last /api/active-session report
  target: null,          // { id, title, agent, model }
  targetSource: 'none',  // 'codenomad' | 'manual' | 'stale' | 'none'
  ctx: null,             // { sid, text, bytes, turns, at }
  refineAbort: null, refineTimeoutEnd: null,
};

async function loadSessions() {
  try {
    const r = await oc('GET', '/api/session?limit=100');
    const cutoff = Date.now() - 3 * 24 * 3600 * 1000;
    const recent = (r.data || []).filter((s) => ((s.time && (s.time.updated || s.time.created)) || 0) >= cutoff);
    recent.sort((a, b) => (b.agent === 'manager') - (a.agent === 'manager')
      || ((b.time.updated || 0) - (a.time.updated || 0)));
    state.sessions = recent;
    renderSelect();
    // Dismiss our recovered failure, but leave Send/Refine messages alone.
    if ($('status').textContent.startsWith('session list failed: ')) status('');
  } catch (e) { status('session list failed: ' + e.message, 'err'); }
}

function renderSelect() {
  const sel = $('target-select');
  const mode = ls.get(K.targetMode, 'follow');
  sel.innerHTML = '';
  const follow = new Option('↔ follow CodeNomad', 'follow');
  sel.add(follow);
  for (const s of state.sessions) {
    const tag = s.agent === 'manager' ? '🛰️ ' : '';
    sel.add(new Option(tag + (s.title || s.id) + '  · ' + short(s.id), s.id));
  }
  sel.value = [...sel.options].some((o) => o.value === mode) ? mode : 'follow';
}

async function pollWatcher() {
  if (state.polling) return;  // never overlap: a slow resolve must not stack up behind the 700 ms timer
  state.polling = true;
  try {
    try {
      const r = await fetch('/api/active-session');
      state.watcher = await r.json();
    } catch (e) { state.watcher = null; }
    await resolveTarget();
  } finally { state.polling = false; }
}

// @beacon[
//   id=opc-pane@resolveTarget,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Which session Send and Refine use: the one the CodeNomad watcher reports (green), a hand pick (amber), or the last known when the watcher goes quiet (red).,
// ]
async function resolveTarget() {
  const mode = ls.get(K.targetMode, 'follow');
  let sid = null, source = 'none';
  if (mode !== 'follow') { sid = mode; source = 'manual'; }
  else if (state.watcher && state.watcher.sessionId) {
    sid = state.watcher.sessionId;
    source = (state.watcher.age_s !== null && state.watcher.age_s < 45) ? 'codenomad' : 'stale';
  }
  const changed = !state.target || state.target.id !== sid;
  state.targetSource = source;
  if (changed) {
    state.target = sid ? { id: sid, title: (state.watcher && state.watcher.sessionId === sid && state.watcher.title) || sid } : null;
    state.ctx = null;
    if (sid) {
      try {
        const s = (await oc('GET', '/api/session/' + encodeURIComponent(sid))).data;
        // A manual pick or watcher update may have won while this GET was pending.
        if (ls.get(K.targetMode, 'follow') !== mode || state.target?.id !== sid) return;
        state.target = { id: sid, title: s.title || sid, agent: s.agent, model: s.model };
      } catch (e) { /* keep the watcher's title */ }
      refreshContext(false);
    } else {
      $('ctx-info').textContent = '—'; $('cache-info').textContent = '—';
    }
  }
  renderTarget();
}

function renderTarget() {
  const pill = $('target-pill');
  const t = state.target;
  if (!t) {
    pill.className = 'pill pill-none';
    pill.textContent = ls.get(K.targetMode, 'follow') === 'follow' ? 'no session (CodeNomad watcher silent)' : 'no session';
    return;
  }
  const cls = { codenomad: 'pill-live', manual: 'pill-manual', stale: 'pill-stale' }[state.targetSource] || 'pill-none';
  const how = { codenomad: 'following CodeNomad', manual: 'picked by hand', stale: 'CodeNomad watcher silent: last known' }[state.targetSource] || '';
  pill.className = 'pill ' + cls;
  pill.textContent = (t.agent === 'manager' ? '🛰️ ' : (t.agent ? '⚠ ' + t.agent + ' · ' : '')) + t.title;
  pill.title = t.id + '\n' + how + (t.model ? '\n' + t.model.providerID + '/' + t.model.id + (t.model.variant ? ' · ' + t.model.variant : '') : '');
}

// ---------------------------------------------------------------- context from the conversation
function messageText(m) {
  if (m.type === 'user') return (m.text || '').trim();
  if (m.type === 'assistant') {
    return (m.content || []).filter((p) => p && p.type === 'text' && p.text).map((p) => p.text).join('\n\n').trim();
  }
  return '';
}

// @beacon[
//   id=opc-pane@buildContext,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Refine's context straight from the OpenCode conversation: newest messages first up to the KB budget; only user text and assistant prose (never tool calls). Replaces the widget's ten hand-filled context slots.,
// ]
async function buildContext(sid) {
  const budget = Math.max(5, parseInt(ls.get(K.ctxKb, '50'), 10) || 50) * 1024;
  const blocks = []; let used = 0, turns = 0, users = 0, lastTokens = [];
  let path = '/api/session/' + encodeURIComponent(sid) + '/message?order=desc&limit=200';
  for (let page = 0; page < 8 && path && used < budget; page++) {
    const r = await oc('GET', path);
    for (const m of r.data || []) {
      if (m.type === 'assistant' && m.tokens && lastTokens.length < 5) lastTokens.push(m);
      const text = messageText(m);
      if (!text || used >= budget) continue;
      const label = m.type === 'user' ? '[USER]' : '[ASSISTANT]';
      let block = label + '\n' + text;
      const size = utf8len(block) + 7;
      if (used + size > budget) {
        // Keep the tail of the oldest block that only partly fits.
        const room = budget - used - utf8len(label) - 10;
        if (room < 400) { used = budget; continue; }
        block = label + '\n…' + text.slice(-room);
      }
      blocks.push(block); used += utf8len(block) + 7; turns++; if (m.type === 'user') users++;
    }
    const next = r.cursor && r.cursor.next;
    path = next ? '/api/session/' + encodeURIComponent(sid) + '/message?cursor=' + encodeURIComponent(next) + '&limit=200' : null;
  }
  return { sid, text: blocks.reverse().join('\n\n---\n\n'), bytes: used, turns, users, lastTokens, at: new Date() };
}

function renderCache(msgs) {
  const el = $('cache-info');
  if (!msgs || !msgs.length) { el.textContent = '—'; return; }
  const fmt = (n) => (n || 0).toLocaleString();
  const parts = msgs.slice(0, 5).map((m) => {
    const t = m.tokens || {}; const c = t.cache || {};
    const total = (t.input || 0) + (c.read || 0) + (c.write || 0);
    return total ? Math.round(100 * (c.read || 0) / total) + '%' : '–';
  });
  const t0 = msgs[0].tokens || {}; const c0 = t0.cache || {};
  el.textContent = 'last turn: in ' + fmt(t0.input) + ' · cache read ' + fmt(c0.read) + ' · write ' + fmt(c0.write)
    + ' · out ' + fmt(t0.output) + '   |   cached, newest first: ' + parts.join(' ');
}

async function refreshContext(announce = true) {
  const t = state.target;
  if (!t) return null;
  try {
    const ctx = await buildContext(t.id);
    if (!state.target || state.target.id !== ctx.sid) return null;
    state.ctx = ctx;
    $('ctx-info').textContent = kb(ctx.bytes) + ' · ' + ctx.turns + ' turns (' + ctx.users + ' yours) · read ' + ctx.at.toLocaleTimeString();
    renderCache(ctx.lastTokens);
    if (announce) status('context refreshed', 'ok');
    return ctx;
  } catch (e) {
    $('ctx-info').textContent = 'context failed: ' + e.message;
    return null;
  }
}

// ---------------------------------------------------------------- Refine (ported from the TypingMind widget)
function getProvider() { const p = ls.get(K.provider, 'anthropic'); return PROVIDERS[p] ? p : 'anthropic'; }
function getModels(p) {
  try { const a = JSON.parse(ls.get(K.models[p], 'null')); if (Array.isArray(a) && a.length) return a; } catch (e) {}
  return PROVIDERS[p].models.slice();
}
function getModel(p) { const m = ls.get(K.model[p]); const list = getModels(p); return m && list.includes(m) ? m : list[0]; }
function getThink() { const v = ls.get(K.think, 'medium'); return ['low', 'medium', 'high'].includes(v) ? v : 'medium'; }
function thinkClampFor(model, level) {
  const m = String(model || '').toLowerCase();
  if (/qwen/.test(m)) return level === 'high' ? 'xhigh' : level;
  if (/kimi-k3|kimi[-_.]?k[-_.]?3|glm-5[-._][3-9]|glm-[6-9]|deepseek/.test(m)) return level === 'medium' ? 'low' : level;
  return level;
}
function getPart(part) {
  let text = ls.get(part.storage);
  if (text === null) text = part.def;
  for (const req of part.requires) if (!text.includes(req)) return part.def; // a broken override never drops content
  return text;
}
function substitute(text, map) { let out = text; for (const k in map) out = out.split(k).join(map[k]); return out; }
function ensureKey(p) {
  let key = ls.get(K.key[p]);
  if (!key) {
    key = (prompt('Enter your ' + PROVIDERS[p].label + ' API key (stored in this browser only):') || '').trim();
    if (key) ls.set(K.key[p], key);
  }
  return key || null;
}
function dictTerms() { try { const a = JSON.parse(ls.get(K.dict, '[]')); return Array.isArray(a) ? a : []; } catch (e) { return []; } }
function isWordChar(ch) { return !!ch && /[A-Za-z0-9_]/.test(ch); }
function protectedBlock(text) {
  const present = [];
  for (const term of dictTerms()) {
    if (!term) continue;
    let from = 0, idx;
    while ((idx = text.indexOf(term, from)) !== -1) {
      const before = idx > 0 ? text.charAt(idx - 1) : '';
      const after = idx + term.length < text.length ? text.charAt(idx + term.length) : '';
      if (!isWordChar(before) && !isWordChar(after)) { present.push(term); break; }
      from = idx + 1;
    }
  }
  if (!present.length) return '';
  return [
    '===== PROTECTED TERMS (custom vocabulary already applied to the text below) =====',
    'These terms were applied by a personal auto-correct dictionary — a semi-smart, pre-established list',
    'of custom words/phrases set up by the user — BEFORE this text reached you. They are almost always the',
    'intended, deliberate forms. DEFAULT: reproduce each EXACTLY as written — keep its casing, spelling,',
    'and punctuation, do not split or join it, and do not "correct" it into an ordinary word or phrase.',
    'ESCAPE HATCH: that dictionary is far less intelligent than you, so it occasionally MISFIRES (applies',
    'a custom term where the surrounding context clearly shows an ordinary word was meant). If — and ONLY',
    'if — you have VERY HIGH confidence from context that a specific listed term was such a misfire, you',
    'may change it back; otherwise keep it. Bias heavily toward keeping these.',
    present.map((t) => '- ' + t).join('\n'),
    '',
  ].join('\n') + '\n';
}
function estimateAnthropicCost(model, usage) {
  if (!usage) return null;
  const m = String(model || '').toLowerCase();
  const key = Object.keys(ANTHROPIC_PRICING).find((k) => m.includes(k));
  if (!key) return null;
  const [inPer, outPer, readPer] = ANTHROPIC_PRICING[key];
  return ((usage.input_tokens || 0) * inPer + (usage.output_tokens || 0) * outPer
    + (usage.cache_read_input_tokens || 0) * readPer + (usage.cache_creation_input_tokens || 0) * inPer) / 1e6;
}

async function callOnce(p, model, apiKey, system, user, ctrl) {
  const timer = setInterval(() => {
    if (ctrl.signal.aborted) return clearInterval(timer);
    if (state.refineTimeoutEnd && Date.now() >= state.refineTimeoutEnd) { ctrl.reason_ = 'timeout'; ctrl.abort(); clearInterval(timer); }
  }, 500);
  try {
    const lvl = getThink();
    if (p === 'openrouter' || p === 'deepinfra') {
      const b = { model, messages: [{ role: 'system', content: system }, { role: 'user', content: user }], usage: { include: true } };
      if (p === 'openrouter') b.reasoning = { effort: thinkClampFor(model, lvl) }; else b.reasoning_effort = thinkClampFor(model, lvl);
      const resp = await fetch(ENDPOINT[p], {
        method: 'POST', signal: ctrl.signal,
        headers: { Authorization: 'Bearer ' + apiKey, 'Content-Type': 'application/json', 'X-Title': 'Transcription Control (OpenCode pane)' },
        body: JSON.stringify(b),
      });
      const j = await resp.json().catch(() => null);
      if (!resp.ok) { const e = new Error((j && j.error && (j.error.message || j.error)) || 'HTTP ' + resp.status); e.status = resp.status; throw e; }
      const txt = j && j.choices && j.choices[0] && j.choices[0].message && j.choices[0].message.content;
      if (!txt) throw new Error('Empty response from ' + PROVIDERS[p].label + '.');
      const cost = j.usage ? (typeof j.usage.estimated_cost === 'number' ? j.usage.estimated_cost : (typeof j.usage.cost === 'number' ? j.usage.cost : null)) : null;
      return { text: txt, cost, estimated: false };
    }
    const b = { model, max_tokens: MAX_TOKENS, system, messages: [{ role: 'user', content: user }] };
    const m = String(model).toLowerCase();
    if (/claude-3|claude-(opus|sonnet|haiku)-4-[0-5](?![0-9])/.test(m)) {
      const budget = { low: 4096, medium: 10240, high: 20480 }[lvl] || 10240;
      b.thinking = { type: 'enabled', budget_tokens: budget };
      if (!(b.max_tokens > budget)) b.max_tokens = budget + 4096;
    } else {
      b.thinking = { type: 'adaptive' };
      b.output_config = { effort: lvl };
    }
    const resp = await fetch(ENDPOINT.anthropic, {
      method: 'POST', signal: ctrl.signal,
      headers: { 'x-api-key': apiKey, 'anthropic-version': '2023-06-01', 'anthropic-dangerous-direct-browser-access': 'true', 'Content-Type': 'application/json' },
      body: JSON.stringify(b),
    });
    const j = await resp.json().catch(() => null);
    if (!resp.ok) { const e = new Error((j && j.error && (j.error.message || j.error.type)) || 'HTTP ' + resp.status); e.status = resp.status; throw e; }
    const txt = j && j.content && ((j.content.find((bk) => bk && bk.type === 'text' && bk.text)) || {}).text;
    if (!txt) throw new Error('Empty response from Anthropic.');
    return { text: txt, cost: estimateAnthropicCost(model, j.usage), estimated: true };
  } catch (err) {
    if (err && err.name === 'AbortError') {
      const e = new Error(ctrl.reason_ === 'user' ? 'Refine canceled.' : 'Refine timed out.');
      e.userCanceled = ctrl.reason_ === 'user'; e.wasAbort = ctrl.reason_ !== 'user'; throw e;
    }
    throw err;
  } finally { clearInterval(timer); }
}

async function callWithRetry(p, model, apiKey, system, user, ctrl) {
  const delays = [500, 1000, 2000, 4000, 8000];
  let networkTries = 0, lastErr = null;
  for (let attempt = 0; attempt <= delays.length; attempt++) {
    try { return await callOnce(p, model, apiKey, system, user, ctrl); } catch (err) {
      lastErr = err;
      if (err.userCanceled || err.wasAbort) throw err;
      const isNetwork = err.status === undefined;
      const transient = isNetwork || err.status === 429 || (err.status >= 500 && err.status <= 599);
      if (!transient || attempt === delays.length) throw err;
      if (isNetwork && ++networkTries > 2) throw err;
      await new Promise((res) => setTimeout(res, delays[attempt]));
      if (ctrl.signal.aborted) throw err;
    }
  }
  throw lastErr || new Error('Refine request failed');
}

function showRefineRunning(ctrl) {
  const slot = $('refine-slot');
  slot.innerHTML = '<button id="cancel-btn" class="btn btn-cancel">⏹ Cancel <span id="countdown">2:00</span></button> '
    + '<button id="plus30-btn" class="btn btn-quiet">+30s</button>';
  $('cancel-btn').onclick = () => { ctrl.reason_ = 'user'; ctrl.abort(); };
  $('plus30-btn').onclick = () => { state.refineTimeoutEnd += 30000; };
  const tick = setInterval(() => {
    const el = $('countdown');
    if (!el || !state.refineTimeoutEnd) return clearInterval(tick);
    const s = Math.max(0, Math.ceil((state.refineTimeoutEnd - Date.now()) / 1000));
    el.textContent = Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0');
    el.style.color = s <= 30 && Math.floor(Date.now() / 500) % 2 ? 'var(--red)' : '';
  }, 250);
}
function restoreRefineButton(label) {
  $('refine-slot').innerHTML = '<button id="refine-btn" class="btn btn-refine">' + (label || '✨ Refine') + '</button>';
  const b = $('refine-btn');
  b.onclick = refine;
  if (label) { b.disabled = true; setTimeout(() => { b.innerHTML = '✨ Refine'; b.disabled = false; }, 2000); }
}

// @beacon[
//   id=opc-pane@refine,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=The widget's Refine, ported: selection or everything; fresh context; the four prompt parts in anti-injection order (context, protected terms, transcription, final fence); replace in place with before/after on the clipboard.,
// ]
async function refine() {
  if (state.refineAbort) { state.refineAbort.reason_ = 'user'; state.refineAbort.abort(); return; }
  const box = $('transcript');
  const full = box.value;
  if (!full.trim()) return status('nothing to refine', 'err');
  let a = box.selectionStart, b = box.selectionEnd;
  const usingSel = a != null && b != null && b > a;
  if (!usingSel) { a = 0; b = full.length; }
  const target = full.substring(a, b);
  if (!target.trim()) return status('the selection is empty', 'err');
  navigator.clipboard.writeText(target).catch(() => {});

  const p = getProvider(), model = getModel(p);
  const apiKey = ensureKey(p);
  if (!apiKey) return;
  status('reading context…', 'info');
  const ctx = state.target ? (await refreshContext(false)) : null;
  const context = ctx ? ctx.text : '';
  const part = Object.fromEntries(PARTS.map((x) => [x.id, getPart(x)]));
  const user = (context.trim() ? substitute(part.context, { '{{context}}': context }) + '\n\n' : '')
    + protectedBlock(target) + substitute(part.transcription, { '{{transcription}}': target }) + '\n\n' + part.finalfence;

  const ctrl = new AbortController();
  state.refineAbort = ctrl;
  state.refineTimeoutEnd = Date.now() + 120000;
  box.readOnly = true; $('send-btn').disabled = true;
  showRefineRunning(ctrl);
  const t0 = Date.now();
  status('✨ refining ' + (usingSel ? 'selection' : 'everything') + ' via ' + PROVIDERS[p].label + ' · ' + model
    + (ctx ? ' · context ' + kb(ctx.bytes) : ' · no context'), 'info');
  let doneLabel = null;
  try {
    const res = await callWithRetry(p, model, apiKey, part.system, user, ctrl);
    const cleaned = (res.text || '').replace(/\s+$/, '');
    navigator.clipboard.writeText(cleaned).catch(() => {});
    showCost(res.cost, res.estimated, Date.now() - t0);
    if (usingSel && box.value.substring(a, b) !== target) {
      status('refined, but the selection changed meanwhile: result is on the clipboard', 'err');
      doneLabel = '⚠ Selection changed';
    } else {
      box.value = full.substring(0, a) + cleaned + full.substring(b);
      box.focus({ preventScroll: true });
      box.setSelectionRange(a, a + cleaned.length);
      saveDraft();
      status('✨ refined ✓', 'ok');
      doneLabel = usingSel ? '✓ Replaced selection' : '✓ Refined';
    }
  } catch (err) {
    if (err.userCanceled) { status('refine canceled', 'info'); doneLabel = '✓ Canceled'; }
    else if (err.status === 401 || err.status === 403) { ls.del(K.key[p]); status('API key rejected (' + err.status + '): cleared, refine again to re-enter it', 'err'); }
    else { status('refine failed: ' + err.message, 'err'); doneLabel = '✗ Failed'; }
  } finally {
    state.refineAbort = null; state.refineTimeoutEnd = null;
    box.readOnly = false; $('send-btn').disabled = false;
    restoreRefineButton(doneLabel);
  }
}

function showCost(cost, estimated, ms) {
  let total = parseFloat(ls.get(K.totalCost, '0')) || 0;
  if (typeof cost === 'number' && !isNaN(cost)) { total += cost; ls.set(K.totalCost, String(total)); }
  const c = typeof cost === 'number' ? (estimated ? '~$' : '$') + (cost < 0.01 ? cost.toFixed(5) : cost.toFixed(4)) : '—';
  $('cost-info').textContent = 'last: ' + c + ' · ' + (ms / 1000).toFixed(1) + 's   total: $' + total.toFixed(2);
}

// ---------------------------------------------------------------- Send (straight to OpenCode)
// @beacon[
//   id=opc-pane@send,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Send via the server's validated thinking bridge; await switch before prompt, keep draft on failure, never switch for queue/manual/stale sends. Preserves target confirmations and shortcuts.,
// ]
async function send() {
  if (state.sending) return;
  const box = $('transcript');
  const text = box.value.trim();
  if (!text) return status('nothing to send', 'err');
  if (state.refineAbort) return status('a refine is running', 'err');
  const t = state.target && { ...state.target }; // immutable target snapshot across awaits
  if (!t) return status('no session to send to: open one in CodeNomad, or pick one', 'err');
  if (state.targetSource === 'stale' && !confirm('The CodeNomad watcher has gone quiet. Send to the last known session anyway?\n\n' + t.title)) return;
  if (t.agent && t.agent !== 'manager' && !confirm('This session is not a Manager Session (agent: ' + t.agent + '). Send anyway?\n\n' + t.title)) return;
  const mode = ls.get(K.targetMode, 'follow');
  const revision = state.watcher?.revision;
  const body = { text, sessionId: t.id, targetMode: mode === 'follow' ? 'follow' : 'manual', watcherRevision: revision };
  state.sending = true;
  $('send-btn').disabled = true;
  try {
    try {
      const active = (await oc('GET', '/api/session/active')).data || {};
      if (active && typeof active === 'object' && t.id in active) {
        if (!confirm('The session is busy. Queue this message for after the current turn ends?\n\nQueued Send will NOT apply the CodeNomad thinking selector or change the current generation.')) return;
        body.delivery = 'queue';
      }
    } catch (e) { /* server rechecks busy status before any thinking switch */ }
    if (state.target?.id !== t.id || ls.get(K.targetMode, 'follow') !== mode ||
        (mode === 'follow' && state.watcher?.revision !== revision)) throw new Error('target/selection changed; check it and Send again');
    const resp = await fetch('/api/send', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const r = await resp.json();
    if (!resp.ok) throw new Error(r.error || ('HTTP ' + resp.status));
    const id = r.data && r.data.id;
    ls.set(K.lastSent, text);
    navigator.clipboard.writeText(text).catch(() => {});
    if (box.value.trim() === text) { box.value = ''; saveDraft(); } // retain edits made during Send
    status('📤 sent' + (body.delivery ? ' (queued)' : '') + ' → ' + t.title + (id ? '  ' + id : '') + ' · ' + r.thinking, 'ok');
    setTimeout(() => refreshContext(false), 1500);
  } catch (e) {
    status('send failed: ' + e.message + ' (the text is still in the box)', 'err');
  } finally { state.sending = false; $('send-btn').disabled = false; box.focus(); }
}

// ---------------------------------------------------------------- settings UI
function renderModelSelect() {
  const p = getProvider();
  $('provider-select').value = p;
  const sel = $('model-select'); sel.innerHTML = '';
  for (const m of getModels(p)) sel.add(new Option(m, m));
  sel.value = getModel(p);
  $('think-select').value = getThink();
}
function renderPart() {
  const part = PARTS.find((x) => x.id === $('part-select').value) || PARTS[0];
  $('part-text').value = getPart(part);
  $('part-note').textContent = ls.get(part.storage) === null ? 'default' : 'your override';
}
function renderDict() {
  const terms = dictTerms();
  $('dict-count').textContent = terms.length ? '(' + terms.length + ' terms)' : '(none)';
  $('dict-text').value = terms.length ? JSON.stringify(terms) : '';
}
function parseDict(v) {
  let s = (v || '').trim();
  if (!s) return [];
  if (s.includes('```')) s = s.replace(/```[a-zA-Z]*/g, '').trim();
  let parsed = null;
  try { parsed = JSON.parse(s); } catch (e) {}
  if (!Array.isArray(parsed)) { const i = s.indexOf('['), j = s.lastIndexOf(']'); if (i !== -1 && j > i) { try { parsed = JSON.parse(s.slice(i, j + 1)); } catch (e) {} } }
  const seen = new Set(), out = [];
  const add = (t) => { t = (t || '').trim(); if (t && !seen.has(t)) { seen.add(t); out.push(t); } };
  if (Array.isArray(parsed)) parsed.forEach((x) => { if (typeof x === 'string') add(x); });
  else s.split('\n').forEach((line) => {
    let t = line.trim(); if (!t || t === '[' || t === ']') return;
    if (t.endsWith(',')) t = t.slice(0, -1).trim();
    if (t.length >= 2 && t[0] === '"' && t[t.length - 1] === '"') t = t.slice(1, -1);
    add(t);
  });
  return out;
}
// DevTools' copy() returns undefined, which reads like a failure; the wrapper returns a confirmation instead
// (the count and the key NAMES, never the values, so no API key is echoed into the console).
const EXPORT_SNIPPET = "(()=>{const o=Object.fromEntries(Object.keys(localStorage).filter(k=>/^refine_(provider|think_level|dictionary|total_cost|system_prompt|context_preamble|transcription_preamble|final_fence|(anthropic|openrouter|deepinfra)_(api_key|model|models_list))$/.test(k)).map(k=>[k,localStorage.getItem(k)]));copy(JSON.stringify(o));return 'Copied '+Object.keys(o).length+' Refine settings: '+Object.keys(o).join(', ')+'. Now paste them into the pane: Refine settings > Import.'})()";

function wireSettings() {
  $('provider-select').onchange = (e) => { ls.set(K.provider, e.target.value); renderModelSelect(); };
  $('model-select').onchange = (e) => ls.set(K.model[getProvider()], e.target.value);
  $('think-select').onchange = (e) => ls.set(K.think, e.target.value);
  $('model-add').onclick = () => {
    const p = getProvider(); const m = (prompt('Model id for ' + PROVIDERS[p].label + ':') || '').trim();
    if (!m) return; const list = getModels(p); if (!list.includes(m)) list.unshift(m);
    ls.set(K.models[p], JSON.stringify(list)); ls.set(K.model[p], m); renderModelSelect();
  };
  $('model-remove').onclick = () => {
    const p = getProvider(); const m = $('model-select').value;
    const list = getModels(p).filter((x) => x !== m); if (!list.length) return status('keep at least one model', 'err');
    ls.set(K.models[p], JSON.stringify(list)); ls.del(K.model[p]); renderModelSelect();
  };
  $('key-clear').onclick = () => { const p = getProvider(); if (confirm('Clear the stored ' + PROVIDERS[p].label + ' API key?')) { ls.del(K.key[p]); status('key cleared', 'ok'); } };
  $('ctx-kb').value = ls.get(K.ctxKb, '50');
  $('ctx-kb').onchange = (e) => { ls.set(K.ctxKb, String(Math.max(5, parseInt(e.target.value, 10) || 50))); refreshContext(); };

  for (const part of PARTS) $('part-select').add(new Option(part.label, part.id));
  $('part-select').onchange = renderPart;
  $('part-save').onclick = () => {
    const part = PARTS.find((x) => x.id === $('part-select').value); const text = $('part-text').value;
    const missing = part.requires.filter((r) => !text.includes(r));
    if (missing.length) return status('the ' + part.id + ' part must keep ' + missing.join(', '), 'err');
    if (text === part.def) ls.del(part.storage); else ls.set(part.storage, text);
    renderPart(); status('prompt part saved', 'ok');
  };
  $('part-restore').onclick = () => { const part = PARTS.find((x) => x.id === $('part-select').value); ls.del(part.storage); renderPart(); status('default restored', 'ok'); };
  renderPart();

  $('dict-file').onchange = async (e) => {
    const f = e.target.files && e.target.files[0]; if (!f) return;
    const terms = parseDict(await f.text()); ls.set(K.dict, JSON.stringify(terms)); renderDict(); status('dictionary: ' + terms.length + ' terms', 'ok');
  };
  $('dict-save').onclick = () => { const terms = parseDict($('dict-text').value); ls.set(K.dict, JSON.stringify(terms)); renderDict(); status('dictionary: ' + terms.length + ' terms', 'ok'); };
  renderDict();

  $('export-snippet').textContent = EXPORT_SNIPPET;
  $('export-copy').onclick = () => navigator.clipboard.writeText(EXPORT_SNIPPET).then(() => status('snippet copied', 'ok'));
  $('import-btn').onclick = () => {
    let obj; try { obj = JSON.parse($('import-text').value); } catch (e) { return ($('import-note').textContent = 'not valid JSON'); }
    let n = 0; for (const [k, v] of Object.entries(obj || {})) if (IMPORTABLE.test(k) && typeof v === 'string') { ls.set(k, v); n++; }
    $('import-note').textContent = 'imported ' + n + ' settings'; $('import-text').value = '';
    renderModelSelect(); renderPart(); renderDict();
  };
  renderModelSelect();
}

// ---------------------------------------------------------------- wiring
let draftTimer = null;
function saveDraft() { ls.set(K.draft, $('transcript').value); }

function wire() {
  const box = $('transcript');
  box.value = ls.get(K.draft, '');
  box.addEventListener('input', () => { clearTimeout(draftTimer); draftTimer = setTimeout(saveDraft, 400); });
  $('refine-btn').onclick = refine;
  $('send-btn').onclick = send;
  $('restore-btn').onclick = () => {
    const last = ls.get(K.lastSent); if (!last) return status('nothing sent yet', 'err');
    if (box.value.trim() && !confirm('Replace what is in the box with the last sent message?')) return;
    box.value = last; saveDraft(); box.focus();
  };
  $('target-select').onchange = (e) => { ls.set(K.targetMode, e.target.value); state.target = null; resolveTarget(); };
  $('ctx-refresh').onclick = () => refreshContext(true);
  $('ctx-view').onclick = async () => {
    const ctx = state.ctx || (await refreshContext(false));
    $('ctx-pre').textContent = ctx ? ctx.text : '(no session)';
    $('ctx-dialog').showModal();
  };
  $('ctx-close').onclick = () => $('ctx-dialog').close();
  document.addEventListener('keydown', (e) => {
    const sendKey = (e.key === 'Enter' && e.ctrlKey && !e.shiftKey && !e.altKey)          // Ctrl+Enter
      || (e.key === 'Enter' && e.ctrlKey && e.altKey && e.shiftKey)                       // Ctrl+Alt+Shift+Enter (ULTIMATE ULTIMATE)
      || (e.key === 'F11' && e.shiftKey) || (e.key === 'F4' && !e.ctrlKey && !e.altKey);  // Shift+F11 (AHK) / F4
    if (sendKey) { e.preventDefault(); send(); return; }
    if (e.altKey && !e.ctrlKey && (e.key === 'r' || e.key === 'R')) { e.preventDefault(); refine(); }
  });
  wireSettings();
}

async function main() {
  wire();
  await loadSessions();
  await pollWatcher();
  status('ready', 'ok');
  setInterval(pollWatcher, 700);
  setInterval(loadSessions, 60000);
  setInterval(() => { if (state.target && !state.refineAbort) refreshContext(false); }, 30000);
  $('transcript').focus();
}
main();
