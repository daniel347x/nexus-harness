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
  recovery: 'pane_originals_v1',
  outputTokens: 'pane_refine_output_tokens',
  backend: 'pane_backend_v1',
  claudeTarget: 'pane_claude_target_v1',
  nativeNoContext: 'pane_claude_no_context_v1',
  nativeReceipt: 'pane_claude_receipt_v1',
  nativeControlReceipt: 'pane_claude_control_receipt_v1',
};
const IMPORTABLE = /^refine_(provider|think_level|dictionary|total_cost|system_prompt|context_preamble|transcription_preamble|final_fence|(anthropic|openrouter|deepinfra)_(api_key|model|models_list))$/;
const PROVIDERS = {
  anthropic: { label: 'Anthropic (Claude)', models: ['claude-opus-4-8', 'claude-sonnet-5', 'claude-opus-4-7', 'claude-haiku-4-5', 'claude-opus-5-5'] },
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
const RECOVERY_LIMIT = 2 * 1024 * 1024; // serialized UTF-16 bytes; browser quota is shared with settings/draft
const RECOVERY_COUNT = 10;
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
function utf8Tail(s, maxBytes) {
  const bytes = new TextEncoder().encode(s);
  let start = Math.max(0, bytes.length - maxBytes);
  while (start < bytes.length && (bytes[start] & 0xc0) === 0x80) start++; // no split Unicode code point
  return new TextDecoder().decode(bytes.subarray(start));
}
function short(sid) { return sid ? sid.slice(0, 12) + '…' : ''; }

// @beacon[
//   id=opc-pane@retainOriginal,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Bounded browser-local recovery before Refine/Send/restore; verify persistence or block the destructive operation without cropping the original.,
// ]
function retainOriginal(text, action) {
  try {
    const old = readOriginals();
    const entry = { text, action, at: new Date().toISOString() };
    const next = [entry, ...old.filter((e) => e.text !== text)].slice(0, RECOVERY_COUNT);
    while (next.length > 1 && JSON.stringify(next).length * 2 > RECOVERY_LIMIT) next.pop();
    const encoded = JSON.stringify(next);
    if (encoded.length * 2 > RECOVERY_LIMIT) throw new Error('original exceeds the 2 MiB recovery limit; save it externally or work in smaller pieces');
    ls.set(K.recovery, encoded); // atomic setItem: a quota failure leaves the previous history intact
    if (ls.get(K.recovery) !== encoded) throw new Error('recovery write could not be verified');
    return true;
  } catch (e) {
    status('original NOT saved: ' + e.message + ' — operation blocked; text unchanged', 'err');
    return false;
  }
}
function readOriginals() {
  const entries = JSON.parse(ls.get(K.recovery, '[]'));
  if (!Array.isArray(entries) || entries.some((e) => !e || typeof e.text !== 'string' || typeof e.at !== 'string' || typeof e.action !== 'string')) {
    throw new Error('invalid recovery history; export it before clearing browser storage');
  }
  return entries;
}
async function copyText(text) {
  try { await navigator.clipboard.writeText(text); return true; } catch (e) { return false; }
}
function showRecovery() {
  try {
    const entries = readOriginals(), sel = $('recovery-select');
    sel.innerHTML = '';
    entries.forEach((e, i) => sel.add(new Option(e.at + ' · before ' + e.action + ' · ' + kb(utf8len(e.text)), String(i))));
    const preview = () => { $('recovery-text').value = entries[Number(sel.value)]?.text || ''; };
    sel.onchange = preview; preview();
    $('recovery-restore').disabled = !entries.length;
    $('recovery-restore').onclick = () => {
      if (state.refineAbort || state.sending) return status('wait for Refine/Send before restoring', 'err');
      const text = entries[Number(sel.value)]?.text;
      if (text === undefined) return;
      const box = $('transcript');
      if (box.value && box.value !== text) {
        if (!confirm('Restore this original? The current box will also be saved in recovery.')) return;
        if (!retainOriginal(box.value, 'restore')) return;
      }
      box.value = text; draftChanged(); const saved = saveDraft(); box.focus(); $('recovery-dialog').close();
      status('original restored from browser-local recovery' + (saved ? '' : ' · draft NOT saved; keep page open/save externally'), saved ? 'ok' : 'err');
    };
    $('recovery-dialog').showModal();
  } catch (e) { status('recovery unavailable: ' + e.message, 'err'); }
}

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
  backend: 'opencode', targetRevision: 0,
  draftRevision: 0, pageEpoch: globalThis.crypto?.randomUUID?.() || String(Date.now()) + '-' + Math.random(),
  claudeTarget: null, bindingRef: null, nativeArm: null,
  nativeTargetStatus: 'no target', targetValidation: 0, targetValidationAbort: null,
  targetChannel: null, editorId: null, targetActions: new Map(),
  nativeBinding: null, nativeReceipt: null, nativeBusy: false, nativePolling: false,
  nativeStorageError: '', nativeReadError: '', nativePollAfter: 0, nativeBackoff: 2000,
  activeNativeSubmission: null,
  nativeControlReceipt: null,
};

// @beacon[
//   id=opc-pane@invalidateTarget,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Monotonic target cancellation seam: explicit backend/path/target changes invalidate context and Refine without touching draft or held inspection.,
// ]
function invalidateTarget() {
  state.targetRevision++;
  state.targetValidation++;
  state.targetValidationAbort?.abort(); state.targetValidationAbort = null;
  state.ctx = null; state.bindingRef = null; state.nativeArm = null;
  if (state.refineAbort) { state.refineAbort.reason_ = 'target'; state.refineAbort.abort(); }
  $('ctx-info').textContent = '—'; $('cache-info').textContent = '—';
}

function draftChanged() {
  state.draftRevision++;
  state.nativeArm = null;
}

// @beacon[
//   id=opc-pane@freezeRefineTarget,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Freeze backend/full native main identity and target/page/draft revisions before awaits; context outages never imply deliberate no-context.,
// ]
function freezeRefineTarget() {
  return Object.freeze({backend: state.backend, targetRevision: state.targetRevision,
    draftRevision: state.draftRevision, pageEpoch: state.pageEpoch,
    noContext: state.backend === 'claude' && ls.get(K.nativeNoContext, 'false') === 'true',
    target: state.backend === 'claude' ? (state.claudeTarget ? Object.freeze({...state.claudeTarget}) : null) :
      (state.target ? Object.freeze({...state.target}) : null)});
}

function sameRefineTarget(frozen, draft = false) {
  if (state.backend !== frozen.backend || state.targetRevision !== frozen.targetRevision ||
      state.pageEpoch !== frozen.pageEpoch || (draft && state.draftRevision !== frozen.draftRevision)) return false;
  if (frozen.backend !== 'claude') return (state.target?.id || null) === (frozen.target?.id || null);
  if ((ls.get(K.nativeNoContext, 'false') === 'true') !== frozen.noContext) return false;
  const current = state.claudeTarget, original = frozen.target;
  if (!original || !current) return original === current;
  return ['targetRef','storeRef','sessionRef','scopeRef','leafRef','fileEpoch','uuid','leafUuid','scope'].every(k=>current[k] === original[k]);
}

async function revalidateRefineTarget(frozen, signal) {
  if (!sameRefineTarget(frozen, true)) throw new Error('Refine target/draft changed; original retained');
  if (frozen.backend === 'claude' && frozen.target) {
    const actual = await fetchClaudeTarget(frozen.target.targetRef, signal);
    if (!['targetRef','storeRef','sessionRef','scopeRef','leafRef','fileEpoch','uuid','leafUuid','scope'].every(k=>actual[k] === frozen.target[k])) {
      throw new Error('Claude source/path/epoch changed; original retained');
    }
  }
  if (!sameRefineTarget(frozen, true) || signal?.aborted) throw new Error('Refine canceled or target/draft changed; original retained');
}
function setBackend(backend) {
  if (!['opencode', 'claude'].includes(backend)) return;
  // Persist before changing authority: a quota failure cannot silently apply it.
  try { ls.set(K.backend, backend); }
  catch (e) { renderTarget(); return status('backend not applied: storage unavailable', 'err'); }
  invalidateTarget(); state.backend = backend; state.target = null;
  resolveTarget();
}
function targetRefValid(ref) { return typeof ref === 'string' && /^[A-Za-z0-9_-]{24,64}$/.test(ref); }
function validatedClaudeTarget(data, ref) {
  const t = data?.targetInfo;
  const refs = ['storeRef', 'sessionRef', 'scopeRef', 'leafRef', 'fileEpoch'];
  if (data?.schemaVersion !== 1 || data.backend !== 'claude' || data.targetRef !== ref ||
      !['complete', 'incomplete-tail'].includes(data.status) || !t || t.schemaVersion !== 1 || t.backend !== 'claude' ||
      t.targetRef !== ref || refs.some(k => typeof t[k] !== 'string' || !t[k] || t[k].length > 256) ||
      ['sessionRef','scopeRef','leafRef','fileEpoch'].some(k => t[k] !== data[k]) ||
      !/^[0-9a-f-]{36}$/i.test(t.uuid) || (!/^[0-9a-f-]{36}$/i.test(t.leafUuid) &&
        !(t.leafUuid === null && t.source === 'native' && data.events?.length === 0 && data.branches?.length <= 1 && data.diagnostics?.length === 0)) ||
      t.scope !== 'main' || !['native', 'windows-history'].includes(t.source) || typeof t.title !== 'string' || t.title.length > 4096) {
    throw new Error('native target identity is unavailable/mismatched; reselect');
  }
  return {schemaVersion:1, backend:'claude', targetRef:ref, ...Object.fromEntries(refs.map(k => [k,t[k]])),
    uuid:t.uuid, leafUuid:t.leafUuid, scope:'main', title:t.title, source:t.source, bindingRef:null};
}
async function fetchClaudeTarget(ref, signal) {
  const resp = await fetch('/api/claude/events?targetRef=' + encodeURIComponent(ref), {signal, cache:'no-store'});
  const text = await resp.text();
  if (utf8len(text) > 8 * 1024 * 1024) throw new Error('native target response exceeds limit');
  const data = JSON.parse(text);
  if (!resp.ok) throw new Error(data.error || ('HTTP ' + resp.status));
  return validatedClaudeTarget(data, ref); // Do not retain event/prose/tool bodies.
}

// @beacon[
//   id=opc-pane@acceptClaudeTarget,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Validate one opaque history target then ACK only if action order and local TargetRevision still match; late validation cannot defeat another explicit action.,
// ]
async function acceptClaudeTarget(ref, expectedRevision, currentAction, revalidate = false) {
  if (!targetRefValid(ref) || expectedRevision !== state.targetRevision) throw new Error('target revision changed; not applied');
  state.targetValidationAbort?.abort();
  const generation = ++state.targetValidation, ctrl = new AbortController();
  state.targetValidationAbort = ctrl;
  const timeout = setTimeout(() => ctrl.abort(), 12000);
  try {
    const target = await fetchClaudeTarget(ref, ctrl.signal);
    if (ctrl.signal.aborted || generation !== state.targetValidation || expectedRevision !== state.targetRevision || !currentAction()) {
      throw new Error('newer target action won; not applied');
    }
    if (!revalidate) {
      // Write both keys before publishing authority. No saved binding or arm.
      const previous = ls.get(K.claudeTarget), oldBackend = ls.get(K.backend);
      try { ls.set(K.claudeTarget, JSON.stringify(target)); ls.set(K.backend, 'claude'); }
      catch (e) {
        try { previous === null ? ls.del(K.claudeTarget) : ls.set(K.claudeTarget, previous);
          oldBackend === null ? ls.del(K.backend) : ls.set(K.backend, oldBackend); } catch (_) {}
        throw new Error('target not applied: storage unavailable; reload revalidates');
      }
      invalidateTarget(); state.backend = 'claude'; state.target = null;
    }
    state.claudeTarget = target; state.nativeTargetStatus = 'read-only · live-unqualified';
    renderTarget(); return target;
  } finally {
    clearTimeout(timeout);
    if (state.targetValidationAbort === ctrl) state.targetValidationAbort = null;
  }
}
function targetMessage(message) { try { state.targetChannel?.postMessage(message); } catch (_) {} }
async function handleTargetMessage(event) {
  const m = event.data;
  if (!m || m.schemaVersion !== 1 || typeof m.clientId !== 'string' || m.clientId.length > 128) return;
  if (m.type === 'hello') {
    if (Object.keys(m).some(k => !['schemaVersion','type','clientId','requestId'].includes(k)) || typeof m.requestId !== 'string' || m.requestId.length > 128) return;
    return targetMessage({schemaVersion:1,type:'presence',clientId:m.clientId,requestId:m.requestId,
      editorId:state.editorId,targetRevision:state.targetRevision});
  }
  if (m.type !== 'target' || Object.keys(m).some(k => !['schemaVersion','type','clientId','editorId','actionId','actionRevision','targetRevision','targetRef'].includes(k)) ||
      m.editorId !== state.editorId || typeof m.actionId !== 'string' || !m.actionId || m.actionId.length > 128 ||
      !Number.isSafeInteger(m.actionRevision) || m.actionRevision < 1 || !Number.isSafeInteger(m.targetRevision) ||
      !targetRefValid(m.targetRef)) return;
  const ack = (applied, reason) => targetMessage({schemaVersion:1,type:'ack',clientId:m.clientId,editorId:state.editorId,
    actionId:m.actionId,actionRevision:m.actionRevision,applied,reason,targetRevision:state.targetRevision});
  const last = state.targetActions.get(m.clientId) || 0;
  if (m.actionRevision <= last) return ack(false, 'old action; not applied');
  if (!state.targetActions.has(m.clientId) && state.targetActions.size >= 32) return ack(false, 'editor client limit; reload history');
  state.targetActions.set(m.clientId, m.actionRevision);
  try {
    await acceptClaudeTarget(m.targetRef, m.targetRevision, () => state.targetActions.get(m.clientId) === m.actionRevision);
    ack(true, 'target applied; native Send requires a qualified managed conversation');
  } catch (e) { ack(false, e.message); }
}
async function initializeTargetState() {
  state.editorId = globalThis.crypto?.randomUUID?.() || ('pane-' + Date.now() + '-' + Math.random().toString(36).slice(2));
  try {
    state.backend = ls.get(K.backend, 'opencode') === 'claude' ? 'claude' : 'opencode';
    const raw = ls.get(K.claudeTarget);
    if (raw) {
      const stored = JSON.parse(raw);
      if (stored.schemaVersion !== 1 || !targetRefValid(stored.targetRef)) throw new Error('invalid saved target');
      state.nativeTargetStatus = 'revalidating saved target';
      // Stored labels/binding never become live authority, even before the await.
      await acceptClaudeTarget(stored.targetRef, state.targetRevision, () => true, true);
    }
  } catch (e) { state.nativeTargetStatus = 'blocked: ' + e.message; renderTarget(); }
  if (typeof BroadcastChannel === 'function') {
    try { state.targetChannel = new BroadcastChannel('pane-target-v1'); state.targetChannel.onmessage = handleTargetMessage; }
    catch (_) { state.nativeTargetStatus += ' · target channel unavailable'; }
  }
  renderTarget();
}

async function loadSessions() {
  try {
    const r = await oc('GET', '/api/session?limit=100');
    const cutoff = Date.now() - 3 * 24 * 3600 * 1000;
    const recent = (r.data || []).filter((s) => ((s.time && (s.time.updated || s.time.created)) || 0) >= cutoff);
    recent.sort((a, b) => ['manager', 'manager-gpt'].includes(b.agent) - ['manager', 'manager-gpt'].includes(a.agent)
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
    const tag = ['manager', 'manager-gpt'].includes(s.agent) ? '🛰️ ' : '';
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
    if (state.backend !== 'claude') await resolveTarget(); // cache for returning to OpenCode, never native authority
  } finally { state.polling = false; }
}

// @beacon[
//   id=opc-pane@resolveTarget,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Discriminated target owner: preserve OpenCode follow/manual/stale while native read-only target ignores watcher and old asynchronous target resolutions.,
// ]
async function resolveTarget() {
  if (state.backend === 'claude') { renderTarget(); return; }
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
    invalidateTarget();
    state.target = sid ? { id: sid, title: (state.watcher && state.watcher.sessionId === sid && state.watcher.title) || sid } : null;
    state.ctx = null;
    if (sid) {
      const targetRevision = state.targetRevision;
      try {
        const s = (await oc('GET', '/api/session/' + encodeURIComponent(sid))).data;
        // A manual pick or watcher update may have won while this GET was pending.
        if (state.backend === 'claude' || state.targetRevision !== targetRevision || ls.get(K.targetMode, 'follow') !== mode || state.target?.id !== sid) return;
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
  const native = state.backend === 'claude';
  $('backend-select').value = native ? 'claude' : 'opencode';
  $('target-select').disabled = native;
  $('send-btn').disabled = (native && !!nativeSendBlocked()) || !!state.sending || !!state.refineAbort;
  if (!state.refineAbort) $('refine-btn').disabled = native && !state.claudeTarget && ls.get(K.nativeNoContext, 'false') !== 'true';
  $('native-context-choice').hidden = !native;
  $('native-no-context').checked = ls.get(K.nativeNoContext, 'false') === 'true';
  $('backend-status').textContent = native ? 'Claude history Refine · native input ' + (nativeSendBlocked() || 'attended one-shot only') : 'OpenCode / CodeNomad';
  renderNativeDelivery();
  const pill = $('target-pill');
  if (native) {
    const t = state.claudeTarget;
    pill.className = 'pill pill-manual';
    pill.textContent = 'Claude · ' + (t ? t.title + ' · ' + t.uuid + ' · ' + t.source : 'no validated target') + ' · ' + state.nativeTargetStatus;
    pill.title = t ? [t.uuid,t.source,t.sessionRef,t.scopeRef,t.leafRef,t.fileEpoch,'TargetRevision '+state.targetRevision].join('\n') : state.nativeTargetStatus;
    if (ls.get(K.nativeNoContext, 'false') === 'true') $('ctx-info').textContent = 'Conversation context omitted by explicit choice';
    else if (!state.ctx || state.ctx.backend !== 'claude') $('ctx-info').textContent = '— · select a main history target / refresh context';
    $('cache-info').textContent = '— · native metric unavailable';
    return;
  }
  const t = state.target;
  if (!t) {
    pill.className = 'pill pill-none';
    pill.textContent = ls.get(K.targetMode, 'follow') === 'follow' ? 'OpenCode · no session (CodeNomad watcher silent)' : 'OpenCode · no session';
    return;
  }
  const cls = { codenomad: 'pill-live', manual: 'pill-manual', stale: 'pill-stale' }[state.targetSource] || 'pill-none';
  const how = { codenomad: 'following CodeNomad', manual: 'picked by hand', stale: 'CodeNomad watcher silent: last known' }[state.targetSource] || '';
  pill.className = 'pill ' + cls;
  pill.textContent = 'OpenCode · ' + (['manager', 'manager-gpt'].includes(t.agent) ? '🛰️ ' : (t.agent ? '⚠ ' + t.agent + ' · ' : '')) + t.title + ' · ' + t.id + ' · ' + how;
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
//   comment=Source-discriminated Refine context: native reader main prose with exact identity/epoch echo or preserved OpenCode budgeted prose; required native read failure never falls back to empty.,
// ]
async function buildContext(sid, signal) {
  if (sid && typeof sid === 'object' && sid.backend === 'claude') {
    const frozen = sid, t = frozen.target;
    if (!t || t.scope !== 'main') throw new Error('Claude Refine requires a validated main history target; or explicitly choose no conversation context');
    const saved = ls.get(K.ctxKb, '50');
    if (!/^\d+$/.test(saved) || Number(saved) < 5 || Number(saved) > 400) throw new Error('Claude context budget must be 5–400 KiB; saved value not changed');
    const ctrl = new AbortController(), timeout = setTimeout(()=>ctrl.abort(),12000);
    const cancel = () => ctrl.abort();
    signal?.addEventListener('abort', cancel, {once:true});
    if (signal?.aborted) ctrl.abort();
    try {
      const query = new URLSearchParams({targetRef:t.targetRef,targetRevision:String(frozen.targetRevision),budgetBytes:String(Number(saved)*1024)});
      const resp = await fetch('/api/claude/context?' + query, {signal:ctrl.signal,cache:'no-store'});
      const wire = await resp.text();
      if (ctrl.signal.aborted) throw new Error('Claude context read timed out');
      if (utf8len(wire) > 8*1024*1024) throw new Error('Claude context response exceeds limit; not cropped');
      const ctx = JSON.parse(wire);
      if (!resp.ok) throw new Error(ctx.error || 'Claude context HTTP ' + resp.status);
      if (ctx.schemaVersion !== 1 || ctx.backend !== 'claude' || ctx.status !== 'stored' ||
          ctx.targetRevision !== frozen.targetRevision || typeof ctx.text !== 'string' ||
          ctx.bytes !== utf8len(ctx.text) || ctx.bytes > Number(saved)*1024 ||
          !['targetRef','storeRef','sessionRef','scopeRef','leafRef','fileEpoch','leafUuid'].every(k=>ctx[k] === t[k]) ||
          !Number.isSafeInteger(ctx.turns) || ctx.turns < 0 || !Number.isSafeInteger(ctx.users) || ctx.users < 0 || ctx.users > ctx.turns ||
          !Number.isSafeInteger(ctx.readAt) || ctx.readAt < 0) {
        throw new Error('Claude context identity/epoch/schema mismatch; original retained');
      }
      if (!sameRefineTarget(frozen)) throw new Error('Claude context target changed; original retained');
      return {...ctx, at:new Date(ctx.readAt), lastTokens:[]};
    } finally { clearTimeout(timeout); signal?.removeEventListener('abort', cancel); }
  }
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
        block = label + '\n…' + utf8Tail(text, room);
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
  if (state.backend === 'claude') {
    const frozen = freezeRefineTarget();
    if (frozen.noContext) { state.ctx = null; renderTarget(); return null; }
    try {
      const ctx = await buildContext(frozen);
      if (!sameRefineTarget(frozen)) throw new Error('Claude context target changed');
      state.ctx = ctx;
      $('ctx-info').textContent = kb(ctx.bytes) + ' · ' + ctx.turns + ' prose turns · read ' + ctx.at.toLocaleTimeString();
      $('cache-info').textContent = '— · native metric unavailable';
      if (announce) status('Claude main-path context refreshed', 'ok');
      return ctx;
    } catch (e) {
      if (sameRefineTarget(frozen)) { state.ctx = null; $('ctx-info').textContent = 'Context blocked: ' + e.message; }
      if (announce) status('Claude context blocked: ' + e.message, 'err');
      return null; // refresh is display-only; refine calls buildContext directly and requires success
    }
  }
  const revision = state.targetRevision;
  const t = state.target;
  if (!t) return null;
  try {
    const ctx = await buildContext(t.id);
    if (state.backend === 'claude' || state.targetRevision !== revision || !state.target || state.target.id !== ctx.sid) return null;
    state.ctx = ctx;
    $('ctx-info').textContent = kb(ctx.bytes) + ' · ' + ctx.turns + ' turns (' + ctx.users + ' yours) · read ' + ctx.at.toLocaleTimeString();
    renderCache(ctx.lastTokens);
    if (announce) status('context refreshed', 'ok');
    return ctx;
  } catch (e) {
    if (state.backend === 'claude' || state.targetRevision !== revision) return null;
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
function refineOutputPolicy(p, model) {
  // Manager verified the Anthropic-direct Opus 5.5 catalogue: 1M context / 128,000 output.
  // Do not infer this allowance for aliases, routed models, or other providers/models.
  return p === 'anthropic' && model === 'claude-opus-5-5'
    ? { defaultTokens: 128000, maxTokens: 128000 }
    : { defaultTokens: MAX_TOKENS, maxTokens: 65536 };
}
function getOutputTokens(p = getProvider(), model = getModel(p)) {
  const policy = refineOutputPolicy(p, model);
  const n = Number(ls.get(K.outputTokens, String(policy.defaultTokens)));
  if (!Number.isInteger(n) || n < 1024 || n > policy.maxTokens) throw new Error('Refine output budget must be 1024–' + policy.maxTokens + ' tokens for this provider/model; reset to model default or edit the explicit override');
  return n;
}
function renderOutputSettings() {
  const p = getProvider(), policy = refineOutputPolicy(p, getModel(p));
  $('output-tokens').max = String(policy.maxTokens);
  $('output-tokens').value = ls.get(K.outputTokens, String(policy.defaultTokens));
  $('output-note').textContent = (ls.get(K.outputTokens) === null ? 'Model default: ' : 'Explicit override (preserved): ')
    + 'default ' + policy.defaultTokens + ', allowed up to ' + policy.maxTokens + ' tokens. Thinking may share this cap; fixed Claude thinking is added separately. Actual generated tokens cost money; incomplete output never replaces input.';
}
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

function incompleteResponse(reason) {
  const e = new Error('Refine output not accepted (' + reason + '). Original intact in the box/recovery. For an output limit, increase the Refine output budget deliberately or refine smaller selections.');
  e.noRetry = true; // a semantic failure is not a network error; never pay for automatic retries
  return e;
}
function responseText(p, j) {
  if (!j || j.error) throw incompleteResponse('provider error/invalid response');
  if (j.status && j.status !== 'completed') throw incompleteResponse('status ' + j.status);
  if (j.incomplete_details) throw incompleteResponse('incomplete response');
  if (p === 'anthropic') {
    if (j.stop_reason !== 'end_turn') throw incompleteResponse('stop_reason ' + (j.stop_reason || 'missing'));
    if (!Array.isArray(j.content) || j.content.some((b) => b?.type === 'refusal' || (b?.type !== 'text' && b?.type !== 'thinking' && b?.type !== 'redacted_thinking'))) {
      throw incompleteResponse('refusal/unsupported content');
    }
    const text = j.content.filter((b) => b?.type === 'text').map((b) => b.text).join('');
    if (j.content.some((b) => b?.type === 'text' && typeof b.text !== 'string') || !text.trim()) throw incompleteResponse('empty/invalid text');
    return text;
  }
  const c = j.choices?.[0];
  if (c?.finish_reason !== 'stop') throw incompleteResponse('finish_reason ' + (c?.finish_reason || 'missing'));
  // OpenRouter may expose the underlying provider stop reason in addition to its normalized one.
  if (c.native_finish_reason && !['stop', 'end_turn', 'stop_sequence', 'STOP'].includes(c.native_finish_reason)) throw incompleteResponse('native_finish_reason ' + c.native_finish_reason);
  if (c.message?.refusal || c.message?.tool_calls?.length || c.message?.function_call) throw incompleteResponse('refusal/tool response');
  const text = c.message?.content;
  if (typeof text !== 'string' || !text.trim()) throw incompleteResponse('empty/invalid text');
  return text;
}

// @beacon[
//   id=opc-pane@readAnthropicStream,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Buffer Anthropic SSE text by block index; merge cumulative usage and require terminal message_stop/end_turn, fail closed on malformed/partial/error/aborted streams without paid continuation.,
// ]
async function readAnthropicStream(resp, ctrl) {
  if (resp.headers?.get('Content-Type')?.toLowerCase().split(';')[0].trim() !== 'text/event-stream' || !resp.body?.getReader) {
    throw incompleteResponse('Anthropic streaming response unavailable');
  }
  let reader;
  try { reader = resp.body.getReader(); } catch (err) { throw incompleteResponse('unreadable Anthropic stream'); }
  const decoder = new TextDecoder('utf-8', { fatal: true });
  const blocks = new Map();
  let message = null, terminal = false, finalDelta = false;
  let line = '', afterCR = false, eventName = '', data = [];
  const checkAbort = () => { if (ctrl.signal.aborted) throw new DOMException('Aborted', 'AbortError'); };
  const mergeUsage = (usage, initial = false) => {
    if (!usage || typeof usage !== 'object' || !Number.isInteger(usage.output_tokens) || usage.output_tokens < 0 ||
        (initial && (!Number.isInteger(usage.input_tokens) || usage.input_tokens < 0))) throw incompleteResponse('missing/invalid stream usage');
    for (const k of ['input_tokens', 'output_tokens', 'cache_creation_input_tokens', 'cache_read_input_tokens']) {
      if (usage[k] !== undefined && (!Number.isInteger(usage[k]) || usage[k] < 0)) throw incompleteResponse('invalid stream token usage');
    }
    message.usage = { ...message.usage, ...usage }; // cumulative counters overwrite, never add deltas
  };
  const dispatch = () => {
    const name = eventName, raw = data.join('\n'); eventName = ''; data = [];
    if (name === 'ping') return;
    // Anthropic documents future event types; ignore unknown event names, not known malformed events.
    if (name && !['message_start', 'content_block_start', 'content_block_delta', 'content_block_stop', 'message_delta', 'message_stop', 'error', 'message'].includes(name)) return;
    if (!raw) { if (name) throw incompleteResponse('empty stream event'); return; }
    let e;
    try { e = JSON.parse(raw); } catch (err) { throw incompleteResponse('malformed stream JSON'); }
    if (!e || typeof e.type !== 'string' || (name && name !== 'message' && name !== e.type)) throw incompleteResponse('stream event type mismatch');
    if (e.type === 'error') throw incompleteResponse('stream error ' + (e.error?.type || 'unknown'));
    if (e.type === 'ping') return;
    if (!['message_start', 'content_block_start', 'content_block_delta', 'content_block_stop', 'message_delta', 'message_stop'].includes(e.type)) return;
    if (terminal) throw incompleteResponse('event after message_stop');
    if (e.type === 'message_start') {
      if (message || !e.message || e.message.role !== 'assistant' || !Array.isArray(e.message.content) || e.message.content.length) throw incompleteResponse('invalid/duplicate message_start');
      message = { ...e.message, content: [], usage: {} }; mergeUsage(e.message.usage, true); return;
    }
    if (!message) throw incompleteResponse('stream event before message_start');
    if (e.type === 'message_delta') {
      if ([...blocks.values()].some((b) => !b.stopped) || !e.delta || typeof e.delta !== 'object') throw incompleteResponse('premature/invalid message_delta');
      Object.assign(message, e.delta); mergeUsage(e.usage);
      if (e.delta.stop_reason != null) {
        if (finalDelta) throw incompleteResponse('duplicate terminal message_delta');
        finalDelta = true;
        if (e.delta.stop_reason !== 'end_turn') throw incompleteResponse('stop_reason ' + e.delta.stop_reason);
      }
      return;
    }
    if (e.type === 'message_stop') {
      if (!finalDelta || message.stop_reason !== 'end_turn' || [...blocks.values()].some((b) => !b.stopped)) throw incompleteResponse('message_stop without complete output');
      terminal = true; return;
    }
    if (finalDelta || !Number.isInteger(e.index) || e.index < 0) throw incompleteResponse('invalid stream block order/index');
    if (e.type === 'content_block_start') {
      const block = e.content_block;
      if (blocks.has(e.index) || !block || !['text', 'thinking', 'redacted_thinking'].includes(block.type) ||
          (block.type === 'text' && typeof block.text !== 'string')) throw incompleteResponse('invalid/unsupported/refusal stream block');
      // Keep text only. Thinking/signatures are validated but never accumulated into the textarea.
      blocks.set(e.index, { type: block.type, text: block.type === 'text' ? [block.text] : [], stopped: false }); return;
    }
    const block = blocks.get(e.index);
    if (!block || block.stopped) throw incompleteResponse('delta/stop for absent or closed block');
    if (e.type === 'content_block_stop') { block.stopped = true; return; }
    const delta = e.delta;
    if (block.type === 'text' && delta?.type === 'text_delta' && typeof delta.text === 'string') block.text.push(delta.text);
    else if (block.type === 'text' && delta?.type === 'citations_delta' && delta.citation) { /* not transcription text */ }
    else if (block.type === 'thinking' && ((delta?.type === 'thinking_delta' && typeof delta.thinking === 'string') ||
        (delta?.type === 'signature_delta' && typeof delta.signature === 'string'))) { /* deliberately not retained */ }
    else throw incompleteResponse('unsupported/invalid stream delta');
  };
  const onLine = (value) => {
    if (!value) { dispatch(); return; }
    if (value.startsWith(':')) return;
    const colon = value.indexOf(':'), field = colon < 0 ? value : value.slice(0, colon);
    let v = colon < 0 ? '' : value.slice(colon + 1); if (v.startsWith(' ')) v = v.slice(1);
    if (field === 'event') eventName = v; else if (field === 'data') data.push(v);
  };
  const decodeLines = (text) => {
    for (const ch of text) {
      if (afterCR) { afterCR = false; if (ch === '\n') continue; }
      if (ch === '\r' || ch === '\n') { onLine(line); line = ''; afterCR = ch === '\r'; }
      else line += ch;
    }
  };
  const cancel = () => { reader.cancel().catch(() => {}); };
  ctrl.signal.addEventListener('abort', cancel, { once: true });
  try {
    checkAbort();
    for (;;) {
      const chunk = await reader.read(); checkAbort();
      if (chunk.done) { decodeLines(decoder.decode()); break; }
      decodeLines(decoder.decode(chunk.value, { stream: true }));
    }
    if (line || eventName || data.length) throw incompleteResponse('unterminated SSE frame/EOF');
    if (!terminal) throw incompleteResponse('stream EOF before message_stop');
    const ordered = [...blocks.entries()].sort(([a], [b]) => a - b);
    if (ordered.some(([index], i) => index !== i)) throw incompleteResponse('missing stream block');
    message.content = ordered.map(([, b]) => ({ type: b.type, ...(b.type === 'text' ? { text: b.text.join('') } : {}) }));
    return message;
  } catch (err) {
    if (ctrl.signal.aborted) throw new DOMException('Aborted', 'AbortError');
    if (err.noRetry) throw err;
    // Once streaming starts, EOF/read/UTF-8 failure is not permission for a second paid generation.
    throw incompleteResponse('stream interrupted/invalid encoding');
  } finally {
    ctrl.signal.removeEventListener('abort', cancel);
    try { await reader.cancel(); } catch (err) { /* already closed/errored */ }
    reader.releaseLock();
  }
}

// @beacon[
//   id=opc-pane@callOnce,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=One model-budgeted Refine request; Anthropic SSE buffered until terminal completion, chat providers keep JSON; fail closed without automatic semantic/stream retries.,
// ]
async function callOnce(p, model, apiKey, system, user, ctrl) {
  const timer = setInterval(() => {
    if (ctrl.signal.aborted) return clearInterval(timer);
    if (state.refineTimeoutEnd && Date.now() >= state.refineTimeoutEnd) { ctrl.reason_ = 'timeout'; ctrl.abort(); clearInterval(timer); }
  }, 500);
  try {
    const lvl = getThink();
    if (p === 'openrouter' || p === 'deepinfra') {
      const b = { model, max_tokens: getOutputTokens(p, model), messages: [{ role: 'system', content: system }, { role: 'user', content: user }], usage: { include: true } };
      if (p === 'openrouter') b.reasoning = { effort: thinkClampFor(model, lvl) }; else b.reasoning_effort = thinkClampFor(model, lvl);
      const resp = await fetch(ENDPOINT[p], {
        method: 'POST', signal: ctrl.signal,
        headers: { Authorization: 'Bearer ' + apiKey, 'Content-Type': 'application/json', 'X-Title': 'Transcription Control (OpenCode pane)' },
        body: JSON.stringify(b),
      });
      const j = await resp.json().catch(() => null);
      if (!resp.ok) { const e = new Error((j && j.error && (j.error.message || j.error)) || 'HTTP ' + resp.status); e.status = resp.status; throw e; }
      if (ctrl.signal.aborted) throw new DOMException('Aborted', 'AbortError');
      const txt = responseText(p, j);
      const cost = j.usage ? (typeof j.usage.estimated_cost === 'number' ? j.usage.estimated_cost : (typeof j.usage.cost === 'number' ? j.usage.cost : null)) : null;
      return { text: txt, cost, estimated: false };
    }
    const b = { model, max_tokens: getOutputTokens(p, model), stream: true, system, messages: [{ role: 'user', content: user }] };
    const m = String(model).toLowerCase();
    if (/claude-3|claude-(opus|sonnet|haiku)-4-[0-5](?![0-9])/.test(m)) {
      const budget = { low: 4096, medium: 10240, high: 20480 }[lvl] || 10240;
      b.thinking = { type: 'enabled', budget_tokens: budget };
      b.max_tokens += budget; // reserve the selected text allowance separately from fixed thinking
    } else {
      b.thinking = { type: 'adaptive' };
      b.output_config = { effort: lvl };
    }
    const resp = await fetch(ENDPOINT.anthropic, {
      method: 'POST', signal: ctrl.signal,
      headers: { 'x-api-key': apiKey, 'anthropic-version': '2023-06-01', 'anthropic-dangerous-direct-browser-access': 'true', 'Content-Type': 'application/json' },
      body: JSON.stringify(b),
    });
    if (!resp.ok) {
      const j = await resp.json().catch(() => null);
      const e = new Error((j && j.error && (j.error.message || j.error.type)) || 'HTTP ' + resp.status); e.status = resp.status; throw e;
    }
    const j = await readAnthropicStream(resp, ctrl);
    if (ctrl.signal.aborted) throw new DOMException('Aborted', 'AbortError');
    const txt = responseText(p, j);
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
      if (err.userCanceled || err.wasAbort || err.noRetry) throw err;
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
  if (label) { b.disabled = true; setTimeout(() => { b.innerHTML = '✨ Refine'; renderTarget(); }, 2000); }
}

// @beacon[
//   id=opc-pane@refine,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Refine selection/everything with budgeted context and full-original recovery before request; replace only complete output and unchanged input, clipboard is supplemental.,
// ]
async function refine() {
  if (state.refineAbort) { state.refineAbort.reason_ = 'user'; state.refineAbort.abort(); return; }
  if (state.sending) return status('a Send is running', 'err');
  const frozen = freezeRefineTarget(), targetRevision = frozen.targetRevision;
  if (frozen.backend === 'claude' && !frozen.target && !frozen.noContext) return status('Claude Refine unavailable: select a main history target or explicitly omit context; text retained', 'err');
  const box = $('transcript');
  const full = box.value;
  if (!full.trim()) return status('nothing to refine', 'err');
  let a = box.selectionStart, b = box.selectionEnd;
  const usingSel = a != null && b != null && b > a;
  if (!usingSel) { a = 0; b = full.length; }
  const target = full.substring(a, b);
  if (!target.trim()) return status('the selection is empty', 'err');
  const p = getProvider(), model = getModel(p);
  const apiKey = ensureKey(p);
  if (!apiKey) return;
  if (!retainOriginal(full, 'Refine')) return;
  const ctrl = new AbortController();
  state.refineAbort = ctrl;
  state.refineTimeoutEnd = Date.now() + 120000;
  box.readOnly = true; $('send-btn').disabled = true;
  showRefineRunning(ctrl);
  const t0 = Date.now();
  let doneLabel = null;
  try {
    await copyText(target);
    status('reading context…', 'info');
    if (!sameRefineTarget(frozen, true)) throw new Error('Refine target/draft changed; original retained');
    const ctx = frozen.backend === 'claude' ? (frozen.noContext ? null : await buildContext(frozen, ctrl.signal)) :
      (frozen.target ? (await refreshContext(false)) : null);
    await revalidateRefineTarget(frozen, ctrl.signal);
    if (frozen.backend === 'claude' && ctx) {
      state.ctx = ctx;
      $('ctx-info').textContent = kb(ctx.bytes) + ' · ' + ctx.turns + ' prose turns · submitted context';
    }
    if (ctrl.signal.aborted) { const e = new Error('Refine canceled.'); e.userCanceled = true; throw e; }
    const context = ctx ? ctx.text : '';
    const part = Object.fromEntries(PARTS.map((x) => [x.id, getPart(x)]));
    const user = (context.trim() ? substitute(part.context, { '{{context}}': context }) + '\n\n' : '')
      + protectedBlock(target) + substitute(part.transcription, { '{{transcription}}': target }) + '\n\n' + part.finalfence;
    status('✨ refining ' + (usingSel ? 'selection' : 'everything') + ' via ' + PROVIDERS[p].label + ' · ' + model
      + ' · output cap ' + getOutputTokens(p, model) + ' tokens (thinking may share it)'
      + (ctx ? ' · context ' + kb(ctx.bytes) : frozen.backend === 'claude' ? ' · conversation context omitted by explicit choice' : ' · no context'), 'info');
    const res = await callWithRetry(p, model, apiKey, part.system, user, ctrl);
    await revalidateRefineTarget(frozen, ctrl.signal);
    const cleaned = (res.text || '').replace(/\s+$/, '');
    if (!cleaned.trim()) throw incompleteResponse('empty text');
    if (ctrl.signal.aborted) { const e = new Error('Refine canceled.'); e.userCanceled = true; throw e; }
    const copied = await copyText(cleaned);
    await revalidateRefineTarget(frozen, ctrl.signal);
    if (ctrl.signal.aborted) { const e = new Error('Refine canceled.'); e.userCanceled = true; throw e; }
    showCost(res.cost, res.estimated, Date.now() - t0);
    if (box.value !== full) {
      status('input changed meanwhile: original/result not applied' + (copied ? '; result on clipboard' : '; clipboard unavailable'), 'err');
      doneLabel = '⚠ Selection changed';
    } else {
      box.value = full.substring(0, a) + cleaned + full.substring(b); draftChanged();
      box.focus({ preventScroll: true });
      box.setSelectionRange(a, a + cleaned.length);
      const draftSaved = saveDraft();
      status('✨ refined ✓ · original in recovery' + (copied ? '' : ' · clipboard unavailable')
        + (draftSaved ? '' : ' · refined draft NOT saved; keep page open/save externally'), draftSaved ? 'ok' : 'err');
      doneLabel = usingSel ? '✓ Replaced selection' : '✓ Refined';
    }
  } catch (err) {
    if (err.userCanceled) { status('refine canceled', 'info'); doneLabel = '✓ Canceled'; }
    else if (err.status === 401 || err.status === 403) { ls.del(K.key[p]); status('API key rejected (' + err.status + '): cleared, refine again to re-enter it', 'err'); }
    else { status('refine failed: ' + err.message, 'err'); doneLabel = '✗ Failed'; }
  } finally {
    state.refineAbort = null; state.refineTimeoutEnd = null;
    box.readOnly = false; $('send-btn').disabled = state.backend === 'claude';
    restoreRefineButton(doneLabel);
    renderTarget();
  }
}

function showCost(cost, estimated, ms) {
  let total = parseFloat(ls.get(K.totalCost, '0')) || 0;
  if (typeof cost === 'number' && !isNaN(cost)) { total += cost; ls.set(K.totalCost, String(total)); }
  const c = typeof cost === 'number' ? (estimated ? '~$' : '$') + (cost < 0.01 ? cost.toFixed(5) : cost.toFixed(4)) : '—';
  $('cost-info').textContent = 'last: ' + c + ' · ' + (ms / 1000).toFixed(1) + 's   total: $' + total.toFixed(2);
}

// ---------------------------------------------------------------- Native receipt (acceptance, NEVER transport success)
function nativeUnresolved() {
  return !!state.nativeBinding?.unresolved || !!(state.nativeReceipt && !['confirmed','not-sent'].includes(state.nativeReceipt.state)) ||
    !!(state.nativeControlReceipt && !['applied','fallback','error'].includes(state.nativeControlReceipt.status));
}
function nativeSendBlocked() {
  const b = state.nativeBinding, t = state.claudeTarget;
  if (state.nativeStorageError) return 'BLOCKED · ' + state.nativeStorageError;
  if (state.nativeBusy) return 'BLOCKED · native operation in flight';
  if (nativeUnresolved()) return 'BLOCKED · unresolved native operation globally; wait / inspect / release, never resend';
  if (state.nativeReadError) return 'BLOCKED · native state unavailable';
  if (!b?.capabilities?.nativeInput || (!b.capabilities.productionQualified && b.capabilities.qualificationScope !== 'isolated-N3-attempt')) return 'BLOCKED · attended N1–N3 qualification absent';
  if (b.binding !== 'valid' || !t || t.source !== 'native' || t.uuid !== b.identity?.session) return 'BLOCKED · selected history is not the exact managed native target';
  if (b.activity !== 'idle-candidate' || b.arm !== 'none') return 'BLOCKED · native activity / arm requires revalidation';
  return '';
}
function renderNativeDelivery() {
  const b = state.nativeBinding, r = state.nativeReceipt;
  $('native-input').hidden = state.backend !== 'claude' && !nativeUnresolved();
  $('native-state').textContent = b ? 'binding ' + b.binding + ' · ownership ' + b.ownership + ' · activity ' + b.activity +
    ' · arm ' + b.arm + ' · delivery ' + b.delivery + ' · control ' + b.control : 'binding unbound · ownership released · activity unknown · arm none';
  $('native-state').title = b?.reason || state.nativeReadError;
  if (b?.capabilities?.qualificationScope === 'isolated-N3-attempt') $('native-state').textContent = 'ISOLATED N3 TEST ONLY · ' + $('native-state').textContent;
  $('native-delivery').textContent = r ? 'Delivery ' + r.deliveryId + ' · ' + r.state + ' · original target ' + r.target.uuid +
    (r.reason ? ' · ' + r.reason : '') + (r.runtimeError ? ' · ' + r.runtimeError : '') :
    (b?.unresolved ? 'Unresolved native operation ' + (b.unresolved.deliveryId || b.unresolved.requestId) + ' · inspect / wait / release; no new input' : 'No native delivery receipt');
  $('native-arm-send').disabled = state.backend !== 'claude' || !!nativeSendBlocked() || !!state.refineAbort;
  const currentButton = $('native-current-conversation');
  if (currentButton) {
    const current = b?.managedTarget;
    currentButton.hidden = !b?.capabilities?.productionQualified || !current;
    currentButton.disabled = state.backend !== 'claude' || state.nativeBusy || state.sending || !!state.refineAbort || nativeUnresolved() ||
      (state.claudeTarget?.targetRef === current?.targetRef && state.claudeTarget?.fileEpoch === current?.fileEpoch);
    currentButton.title = current ? 'Select ' + current.uuid + ' · draft retained; no Arm or input' : '';
  }
  $('native-release').disabled = !b?.bindingRef || state.nativeBusy;
  $('native-read-status').disabled = state.nativePolling || state.nativeBusy;
  $('native-recover-text').disabled = !r || !r.full || !!state.sending || !!state.refineAbort;
  $('native-blocked').textContent = nativeSendBlocked() || 'Observe exact official terminal: empty normal prompt, sole input owner. Arm & Send is a one-shot assertion, not atomic modal detection.';
  renderNativeControls();
}
function nativeProse(text) {
  // Validate BEFORE trim: a boundary CR/ESC must not disappear silently.
  if (typeof text !== 'string' || /^[\s]*[\/!]/u.test(text) || /[\x00-\x08\x0b-\x1f\x7f-\x9f]/u.test(text)) {
    throw new Error('native prose refuses / or ! prefixes and terminal controls (tab/LF allowed); text retained');
  }
  for (let i = 0; i < text.length; i++) {
    const n = text.charCodeAt(i);
    if (n >= 0xd800 && n <= 0xdbff) {
      const next = text.charCodeAt(++i);
      if (!(next >= 0xdc00 && next <= 0xdfff)) throw new Error('invalid UTF-8 prose: unpaired surrogate');
    } else if (n >= 0xdc00 && n <= 0xdfff) throw new Error('invalid UTF-8 prose: unpaired surrogate');
  }
  return text;
}
async function nativeHash(text) {
  if (!globalThis.crypto?.subtle) throw new Error('secure browser SHA256 unavailable; native input blocked');
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text));
  return Array.from(new Uint8Array(digest), n => n.toString(16).padStart(2, '0')).join('');
}
async function nativeJSON(action, body) {
  const ctrl = new AbortController(), timer = setTimeout(() => ctrl.abort(), 12000);
  try {
    const resp = await fetch('/api/claude/' + action, {method: body === undefined ? 'GET' : 'POST', signal:ctrl.signal,
      headers:body === undefined ? {} : {'Content-Type':'application/json'}, body:body === undefined ? undefined : JSON.stringify(body)});
    const raw = await resp.text();
    if (utf8len(raw) > 8 * 1024 * 1024) throw new Error('native response exceeds 8 MiB; no cropped status');
    const data = JSON.parse(raw);
    if (!resp.ok) throw Object.assign(new Error(data.error || 'native HTTP ' + resp.status),
      {nativeStatus:data.status, httpStatus:resp.status});
    if (data?.schemaVersion !== 1 || data.backend !== 'claude') throw new Error('native status schema mismatch');
    return data;
  } finally { clearTimeout(timer); }
}
function saveNativeReceipt(receipt) {
  try {
    const raw = JSON.stringify(receipt);
    if (raw.length * 2 > 4 * 1024 * 1024) throw new Error('native receipt exceeds local recovery bound; save externally');
    ls.set(K.nativeReceipt, raw);
    if (ls.get(K.nativeReceipt) !== raw) throw new Error('native receipt write not verified');
    state.nativeReceipt = receipt; return true; // never erase a different/corrupt control-receipt storage fault
  } catch (e) {
    state.nativeReceipt = receipt; state.nativeStorageError = 'receipt NOT saved: ' + e.message;
    status(state.nativeStorageError + ' · text retained; keep page open', 'err'); return false;
  }
}
function sameNativeSubmission(r) {
  const t = state.claudeTarget;
  return state.backend === 'claude' && state.pageEpoch === r.pageEpoch && state.draftRevision === r.draftRevision &&
    state.targetRevision === r.targetRevision && state.activeNativeSubmission === r.deliveryId &&
    $('transcript').value === r.full && t &&
    ['targetRef','storeRef','sessionRef','scopeRef','leafRef','fileEpoch','uuid','leafUuid','scope'].every(k => t[k] === r.target[k]);
}
function checkedNativeOutcome(data, r) {
  const i = data.identity;
  if (data.deliveryId !== r.deliveryId || data.operationHash !== r.operationHash || data.generation !== r.bindingRef ||
      !['not-sent','pending','confirmed','uncertain'].includes(data.state) || !i || i.bindingRef !== r.bindingRef ||
      i.targetRevision !== r.targetRevision || i.scope !== 'main' || i.session !== r.target.uuid ||
      ['storeRef','sessionRef','targetRef','fileEpoch'].some(k => i[k] !== r.target[k])) throw new Error('native receipt identity/hash/revision mismatch; no acceptance');
  if (data.state === 'confirmed') {
    const e = data.evidence;
    if (!e || e.generation !== r.bindingRef || e.fileEpoch !== r.target.fileEpoch || e.textHash !== r.operationHash ||
        typeof e.recordRef !== 'string' || !e.recordRef || typeof e.uuid !== 'string' || !e.uuid ||
        !Number.isInteger(e.offset) || e.offset < 0 || !/^[a-f0-9]{64}$/.test(e.hash) ||
        !Number.isInteger(e.promptSequence) || e.promptSequence < 1) throw new Error('native confirmation lacks NEW record/provenance evidence');
  }
  return data;
}
// @beacon[
//   id=opc-pane@applyNativeDelivery,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Apply ONLY identity-checked accepted receipts; pending keeps text, late confirmation preserves changed draft/page/target and never retries input or steals focus.,
// ]
async function applyNativeDelivery(data) {
  const old = state.nativeReceipt;
  checkedNativeOutcome(data, old);
  // Confirmed acceptance is durable even when a later status/response fails.
  if (old.state === 'confirmed' && data.state !== 'confirmed') throw new Error('accepted delivery cannot regress to retryable state');
  const r = {...old,state:data.state,reason:data.reason || '',evidence:data.evidence,runtimeError:data.runtimeError || null};
  if (!saveNativeReceipt(r)) return;
  if (r.state !== 'confirmed' || r.handled) { renderTarget(); return; }
  // Persist idempotent application BEFORE awaits/clear: reload must never reuse page authority.
  r.handled = true;
  if (!saveNativeReceipt(r)) return;
  let lastSaved = true;
  try { ls.set(K.lastSent, r.text); if (ls.get(K.lastSent) !== r.text) throw new Error('last-sent not verified'); }
  catch (_) { lastSaved = false; }
  const copied = await copyText(r.text);
  let draftSaved = true, cleared = false;
  if (sameNativeSubmission(r)) {
    $('transcript').value = ''; draftChanged(); cleared = true; draftSaved = saveDraft();
    try { if (ls.get(K.draft) !== '') draftSaved = false; } catch (_) { draftSaved = false; }
  }
  status('Claude accepted in original target ' + r.target.uuid + (cleared ? ' · unchanged draft cleared' : ' · current draft retained') +
    ' · original in recovery' + (lastSaved ? '' : ' · last-sent NOT saved') + (copied ? '' : ' · clipboard unavailable') +
    (draftSaved ? '' : ' · cleared draft NOT saved; reload may restore already-sent text') + (r.runtimeError ? ' · ' + r.runtimeError : ''), draftSaved ? 'ok' : 'err');
  renderTarget();
}
// @beacon[
//   id=opc-pane@pollNativeDelivery,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Read-only global native state/receipt reconciliation after reload or lost HTTP; bounded polling never repeats Arm/Send/control, even across backend/target changes.,
// ]
async function pollNativeDelivery(force = false) {
  if (state.nativePolling || state.nativeBusy || (!force && Date.now() < state.nativePollAfter)) return;
  state.nativePolling = true;
  try {
    const b = await nativeJSON('binding');
    if (!['valid','invalid','unbound'].includes(b.binding)) throw new Error('native binding state invalid');
    noteNativeConversation(b);
    state.nativeBinding = b; state.nativeReadError = '';
    if (state.nativeControlReceipt && b.controlState?.requestId === state.nativeControlReceipt.requestId) applyNativeControl(b.controlState);
    const r = state.nativeReceipt;
    if (r && r.state !== 'not-sent' && (!r.handled || force || b.activity === 'error' || ['pending','uncertain'].includes(r.state))) {
      const outcome = await nativeJSON('delivery?deliveryId=' + encodeURIComponent(r.deliveryId));
      await applyNativeDelivery(outcome);
    }
    state.nativeBackoff = 2000;
  } catch (e) {
    state.nativeReadError = e.message; state.nativeBackoff = Math.min(15000, Math.max(3000, state.nativeBackoff * 2));
    // HTTP loss/404 cannot free a possible submission or invent not-sent/accepted.
  } finally {
    state.nativePolling = false; state.nativePollAfter = Date.now() + state.nativeBackoff; renderTarget();
  }
}

function noteNativeConversation(binding) {
  const previous = state.nativeBinding;
  if (state.backend === 'claude' && previous?.identity?.session && binding.identity?.session &&
      (previous.identity.session !== binding.identity.session || previous.identity.generation !== binding.identity.generation ||
       previous.conversationRevision !== binding.conversationRevision)) {
    // Invalidate, never automatically retarget. A running Refine is cancelled so
    // old context cannot be applied in a new conversation. Draft/receipts survive.
    invalidateTarget(); state.claudeTarget = null;
    try { ls.del(K.claudeTarget); } catch (_) { /* saved old target still must revalidate on reload */ }
    state.nativeTargetStatus = 'conversation changed · Use current Claude conversation';
  }
}

// @beacon[
//   id=opc-pane@useCurrentClaudeConversation,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=One deliberate click validates the current managed conversation through the reader; preserve draft and operation receipts, cancel old context/arms, never launch, arm, resend or infer control consent.,
// ]
async function useCurrentClaudeConversation() {
  const b = state.nativeBinding, t = b?.managedTarget;
  if (state.backend !== 'claude' || !b?.capabilities?.productionQualified || !t || state.nativeBusy || state.sending || state.refineAbort || nativeUnresolved()) return;
  const revision = state.targetRevision, key = [b.identity?.generation,b.identity?.session,b.conversationRevision].join(':');
  try {
    await acceptClaudeTarget(t.targetRef, revision, () =>
      key === [state.nativeBinding?.identity?.generation,state.nativeBinding?.identity?.session,state.nativeBinding?.conversationRevision].join(':'));
    state.nativeTargetStatus = 'current managed conversation · build qualified';
    status('Current Claude conversation selected · draft retained', 'ok'); renderTarget();
  } catch (e) { status('Current Claude conversation not selected: ' + e.message, 'err'); }
}
async function initializeNativeDelivery() {
  try {
    const raw = ls.get(K.nativeReceipt);
    if (raw) {
      if (raw.length * 2 > 4 * 1024 * 1024) throw new Error('native receipt exceeds local recovery bound');
      const r = JSON.parse(raw);
      if (r?.schemaVersion !== 1 || !/^[A-Za-z0-9_-]{1,256}$/.test(r.deliveryId) || !r.target || r.target.scope !== 'main' ||
          typeof r.bindingRef !== 'string' || !r.bindingRef || typeof r.pageEpoch !== 'string' ||
          !Number.isInteger(r.draftRevision) || !Number.isInteger(r.targetRevision) || r.draftRevision < 0 || r.targetRevision < 0 ||
          ['targetRef','storeRef','sessionRef','scopeRef','leafRef','fileEpoch','uuid','leafUuid'].some(k => typeof r.target[k] !== 'string' || !r.target[k]) ||
          typeof r.full !== 'string' || typeof r.text !== 'string' || nativeProse(r.full).trim() !== r.text ||
          !['prepared','pending','uncertain','not-sent','confirmed'].includes(r.state) || typeof r.handled !== 'boolean' ||
          (r.handled && r.state !== 'confirmed') || await nativeHash(r.text) !== r.operationHash) throw new Error('native receipt corrupt; export before any recovery decision');
      state.nativeReceipt = r; // NEVER restore activeNativeSubmission, page epoch or live arm
    }
  } catch (e) { state.nativeStorageError = e.message; }
  try {
    const raw = ls.get(K.nativeControlReceipt);
    if (raw) {
      if (raw.length * 2 > 256 * 1024) throw new Error('native control receipt too large');
      const r = JSON.parse(raw);
      if (r?.schemaVersion !== 1 || !/^[A-Za-z0-9_-]{1,256}$/.test(r.requestId) || !r.target || r.target.scope !== 'main' ||
          !nativeControlValue(r.kind,r.value) || r.persistenceConsent !== true || !Number.isInteger(r.targetRevision) ||
          !Number.isInteger(r.evidenceWatermark) || !Number.isInteger(r.controlRevision) ||
          typeof r.bindingRef !== 'string' || !r.bindingRef || !['prepared','pending','applied','fallback','blocked','error'].includes(r.status) ||
          await nativeHash(JSON.stringify({kind:r.kind,persistenceConsent:true,value:r.value})) !== r.operationHash) throw new Error('native control receipt corrupt; input blocked');
      state.nativeControlReceipt = r; // status-only recovery, NEVER restore consent/arm or retype
    }
  } catch (e) { state.nativeStorageError = 'native control receipt corrupt/unavailable: ' + e.message; }
  await pollNativeDelivery(true);
}
async function releaseNativeInput(armed = state.nativeArm) {
  const b = armed?.state || state.nativeBinding;
  state.nativeArm = null;
  if (!b?.bindingRef) return;
  const wasBusy = state.nativeBusy; state.nativeBusy = true; renderTarget();
  try {
    state.nativeBinding = await nativeJSON('release',{schemaVersion:1,bindingRef:b.bindingRef,
      activityRevision:b.activityRevision,controlRevision:b.controlRevision,operationHash:armed?.operation?.operationHash || null});
    status('Input released; official terminal approval/picker only. Revalidate and Arm anew; no unresolved operation abandoned', '');
  } catch (e) {
    state.nativeReadError = 'release not established: ' + e.message;
    status(state.nativeReadError + ' · refreshing actual ownership; do not assume it', 'err');
    try { state.nativeBinding = await nativeJSON('binding'); } catch (_) { /* keep visibly unavailable */ }
  }
  finally { state.nativeBusy = wasBusy; renderTarget(); }
}
function nativeControlValue(kind, value) {
  return (kind === 'model' ? ['claude-opus-5-5','claude-sonnet-5','claude-haiku-4-5'] :
    kind === 'effort' ? ['low','medium','high','xhigh','max'] : []).includes(value);
}
function nativePersistence(kind, value) {
  if (kind === 'model') return 'Direct /model can save the USER model default; affects subsequent requests, not the running turn.';
  if (value === 'max') return state.nativeBinding?.capabilities?.maxPersistence || 'max native persistence/behavior NOT QUALIFIED; do not assume all efforts session-only.';
  return 'Direct /effort can save the PER-MODEL effort default; affects subsequent requests, not the running turn.';
}
function nativeControlSupported(kind, value) {
  const cap = state.nativeBinding?.capabilities;
  return nativeControlValue(kind,value) && cap?.nativeInput === true && (cap.productionQualified === true || cap.qualificationScope === 'isolated-N3-attempt') &&
    Array.isArray(cap.nativeControls?.[kind]) && cap.nativeControls[kind].includes(value) &&
    (value !== 'max' || typeof cap.maxPersistence === 'string' && !!cap.maxPersistence);
}
function nativeEffortNoop(kind, value) {
  return kind === 'effort' && value === state.nativeBinding?.effective?.effort;
}
function renderNativeControls() {
  const b = state.nativeBinding, r = state.nativeControlReceipt, control = b?.controlState;
  $('native-requested').textContent = 'Requested (not ACK): model ' + (b?.requested?.model || 'unknown') + ' · effort ' +
    (b?.requested?.effort || 'unknown') + (r ? ' · direct ' + r.kind + ' ' + r.value + ' · request ' + r.requestId : '');
  $('native-effective').textContent = 'Effective observed: model ' + (b?.effective?.model || 'unknown') + ' · effort ' +
    (b?.effective?.effort || 'unknown (not Default)') + ' · generation ' + (b?.identity?.generation || b?.bindingRef || 'unbound') +
    ' · evidence revision ' + (b?.evidenceRevision ?? 'unknown');
  $('native-control-state').textContent = r ? 'Direct control ' + r.status + ' · original target ' + r.target.uuid + ' · generation ' + r.bindingRef + ' · ' + (r.reason || '') +
    (r.effective ? ' · acknowledged effective ' + r.kind + ' ' + (r.effective[r.kind] || 'unknown') : ' · effective NOT acknowledged') :
    'Control ' + (control?.status || b?.control || 'none') + ' · actual account/model/build support required; candidate choices are not qualification';
  for (const kind of ['model','effort']) {
    const value = $('native-'+kind).value;
    $('native-'+kind+'-apply').disabled = state.backend !== 'claude' || !!nativeSendBlocked() || !!state.refineAbort ||
      !nativeControlSupported(kind,value) || nativeEffortNoop(kind,value) || !$('native-control-consent').checked;
    $('native-'+kind+'-support').textContent = nativeEffortNoop(kind,value) ? 'already effective; zero input (not an applied receipt)' :
      nativeControlSupported(kind,value) ? 'fixture-qualified for this binding/build' : 'unsupported / unqualified; zero input';
    $('native-'+kind+'-persistence').textContent = nativePersistence(kind,value);
  }
}
function saveNativeControl(r) {
  try {
    const raw = JSON.stringify(r);
    if (raw.length * 2 > 256 * 1024) throw new Error('native control receipt limit');
    ls.set(K.nativeControlReceipt,raw);
    if (ls.get(K.nativeControlReceipt) !== raw) throw new Error('native control receipt not verified');
    state.nativeControlReceipt = r; return true;
  } catch (e) {
    state.nativeControlReceipt = r; state.nativeStorageError = 'control receipt NOT saved: ' + e.message;
    status(state.nativeStorageError + ' · zero new input / keep page open', 'err'); return false;
  }
}
function applyNativeControl(data) {
  const r = state.nativeControlReceipt, i = data.identity;
  if (!r || data.schemaVersion !== 1 || data.backend !== 'claude' || data.requestId !== r.requestId || data.operationHash !== r.operationHash ||
      data.generation !== r.bindingRef || !['pending','applied','fallback','blocked','error'].includes(data.status) ||
      data.requested?.[r.kind] !== r.value || !i || i.bindingRef !== r.bindingRef || i.targetRevision !== r.targetRevision ||
      i.session !== r.target.uuid || i.scope !== 'main' || ['storeRef','sessionRef','targetRef','fileEpoch'].some(k=>i[k]!==r.target[k])) {
    throw new Error('native control receipt identity/hash/setting mismatch; not acknowledged');
  }
  if (['applied','fallback'].includes(data.status) && (!data.evidence || data.evidence.generation !== r.bindingRef ||
      !Number.isInteger(data.evidence.sequence) || data.evidence.sequence <= r.evidenceWatermark ||
      !Number.isInteger(data.evidenceRevision) || data.evidenceRevision <= r.controlRevision || !data.effective?.[r.kind] ||
      (data.status === 'applied') !== (data.effective[r.kind] === r.value))) throw new Error('control requires correlated effective evidence, not request echo');
  if (['applied','fallback'].includes(r.status) && !['applied','fallback'].includes(data.status)) throw new Error('acknowledged control cannot regress to pending');
  saveNativeControl({...r,status:data.status,reason:data.reason || '',effective:data.effective || null,
    evidence:data.evidence,evidenceRevision:data.evidenceRevision,persistence:data.persistence,supported:data.supported});
}
// @beacon[
//   id=opc-pane@controlNative,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Disclosed allowlisted native model/effort requests with zero-input same-effort refusal, fresh persistence consent and one-shot authority; only correlated native evidence creates an applied receipt.,
// ]
async function controlNative(kind) {
  if (!['model','effort'].includes(kind)) return status('Native control kind refused; zero input', 'err');
  const value = $('native-'+kind).value, t = state.claudeTarget && {...state.claudeTarget};
  if (nativeEffortNoop(kind,value)) return status('Effort already effective; zero input, not an applied receipt', '');
  if (state.backend !== 'claude' || nativeSendBlocked() || state.refineAbort || !nativeControlSupported(kind,value) ||
      !$('native-control-consent').checked) return status('Native control blocked / persistence consent absent; zero input', 'err');
  const freeze = {backend:state.backend,pageEpoch:state.pageEpoch,targetRevision:state.targetRevision,draftRevision:state.draftRevision};
  const current = () => state.backend === freeze.backend && state.pageEpoch === freeze.pageEpoch && state.targetRevision === freeze.targetRevision &&
    state.draftRevision === freeze.draftRevision && state.claudeTarget && t &&
    ['targetRef','storeRef','sessionRef','scopeRef','leafRef','fileEpoch','uuid','leafUuid','scope'].every(k=>state.claudeTarget[k]===t[k]) &&
    $('native-'+kind).value === value && $('native-control-consent').checked;
  let r=null,armed=null,attempted=false,armAttempted=false;
  state.nativeBusy=true;renderTarget();
  try {
    const hash = await nativeHash(JSON.stringify({kind,persistenceConsent:true,value}));
    const b = await nativeJSON('binding');state.nativeBinding=b;state.nativeReadError='';
    if (nativeEffortNoop(kind,value)) throw new Error('effort already effective; zero input, not an applied receipt');
    if (!current() || !nativeControlSupported(kind,value) || b.binding !== 'valid' || b.identity?.session !== t.uuid ||
        t.source !== 'native' || b.activity !== 'idle-candidate' || b.arm !== 'none' || b.unresolved ||
        !Number.isInteger(b.evidenceSequence) || !Number.isInteger(b.controlRevision)) throw new Error('native control identity/activity/support changed');
    const actual=await fetchClaudeTarget(t.targetRef);
    if (!current() || ['targetRef','storeRef','sessionRef','scopeRef','leafRef','fileEpoch','uuid','leafUuid','scope'].some(k=>actual[k]!==t[k])) throw new Error('native control source/revision changed');
    if (!confirm('Arm THIS ONE direct /'+kind+' '+value+' in Claude '+t.uuid+'?\n\n'+nativePersistence(kind,value)+
      '\n\nI consent to that persistent effect and am attending the normal EMPTY prompt with sole controller input ownership. Release for terminal approvals/picker; no automatic warning Enter or rollback.')) return;
    if (!current()) throw new Error('native control consent/value/target changed');
    r={schemaVersion:1,requestId:crypto.randomUUID(),kind,value,persistenceConsent:true,operationHash:hash,bindingRef:b.bindingRef,
      target:t,targetRevision:freeze.targetRevision,evidenceWatermark:b.evidenceSequence,controlRevision:b.controlRevision,
      status:'prepared',reason:'local request, no effective ACK'};
    if (!saveNativeControl(r)) return;
    armAttempted=true;
    armed=await nativeJSON('arm',{schemaVersion:1,bindingRef:b.bindingRef,targetRef:t.targetRef,targetRevision:r.targetRevision,
      activityRevision:b.activityRevision,controlRevision:b.controlRevision,operation:{kind,operationId:r.requestId,operationHash:hash},
      attendedEmptyPrompt:true,value,persistenceConsent:true});
    if (!current() || armed.operation?.kind!==kind || armed.operation.operationId!==r.requestId || armed.operation.operationHash!==hash ||
        armed.bindingRef!==b.bindingRef || armed.targetRef!==t.targetRef || armed.targetRevision!==r.targetRevision ||
        armed.controlRevision!==b.controlRevision || !Number.isInteger(armed.activityRevision) || !armed.armId) throw new Error('native control arm/consent changed');
    state.nativeArm=armed;
    if (!saveNativeControl({...r,status:'pending',reason:'command may reach native; requested is not effective'})) return;
    attempted=true;state.nativeArm=null;
    applyNativeControl(await nativeJSON('control',{schemaVersion:1,requestId:r.requestId,bindingRef:b.bindingRef,targetRef:t.targetRef,
      targetRevision:r.targetRevision,activityRevision:armed.activityRevision,controlRevision:armed.controlRevision,armId:armed.armId,
      operationHash:hash,kind,value,persistenceConsent:true}));
    status('Native control '+state.nativeControlReceipt.status+' · requested '+kind+' '+value+'; see actual effective evidence / persistence. No automatic repeat', '');
  } catch (e) {
    const refusedNoop = e.httpStatus === 409 && e.nativeStatus === 'no-op';
    if (r && !['applied','fallback'].includes(state.nativeControlReceipt?.status)) saveNativeControl({...state.nativeControlReceipt,
      status:attempted&&!refusedNoop?'blocked':'error',reason:e.message+'; no command retry'});
    status('Native control '+(attempted&&!refusedNoop?'unresolved':'not sent')+': '+e.message+' · release / inspect / read status, never repeat automatically', 'err');
  } finally {
    if (armAttempted&&!attempted) await releaseNativeInput(armed || {state:state.nativeBinding,operation:{operationHash:r.operationHash}});
    $('native-control-consent').checked=false;state.nativeArm=null;state.nativeBusy=false;renderTarget();
  }
}
// @beacon[
//   id=opc-pane@sendNative,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Existing editor native attended Arm&Send: validate untrimmed prose, verify full original and receipt before input, freeze every identity/revision; loss stays uncertain, no POST retry.,
// ]
async function sendNative() {
  if (state.nativeBusy || state.sending || state.refineAbort || nativeUnresolved() || state.nativeStorageError) {
    return status('Claude input unavailable / unresolved; text retained. Wait, inspect or release; never resend blindly', 'err');
  }
  const full = $('transcript').value, t = state.claudeTarget && {...state.claudeTarget};
  const capture = {pageEpoch:state.pageEpoch,draftRevision:state.draftRevision,targetRevision:state.targetRevision,target:t,full};
  let r = null, armed = null, attempted = false, armAttempted = false;
  try {
    nativeProse(full); const text = full.trim(); if (!text) throw new Error('nothing to send');
    if (!t || t.source !== 'native') throw new Error('Claude Send unavailable: history-only / no managed native target');
    state.nativeBusy = true; state.sending = true; renderTarget();
    const hash = await nativeHash(text);
    const b = await nativeJSON('binding'); state.nativeBinding = b; state.nativeReadError = '';
    // Busy here is ours; all other gate/identity/activity conditions still apply.
    if (!b.capabilities?.nativeInput || (!b.capabilities.productionQualified && b.capabilities.qualificationScope !== 'isolated-N3-attempt') || b.binding !== 'valid' || b.unresolved ||
        b.identity?.session !== t.uuid || b.activity !== 'idle-candidate' || b.arm !== 'none' || !b.bindingRef ||
        !Number.isInteger(b.activityRevision) || !Number.isInteger(b.controlRevision)) throw new Error('Claude Send unavailable: qualified exact empty-prompt candidate absent');
    const actual = await fetchClaudeTarget(t.targetRef);
    if (['targetRef','storeRef','sessionRef','scopeRef','leafRef','fileEpoch','uuid','leafUuid','scope'].some(k => actual[k] !== t[k])) throw new Error('native source/path/epoch changed');
    r = {schemaVersion:1,deliveryId:crypto.randomUUID(),operationHash:hash,bindingRef:b.bindingRef,...capture,
      text,state:'prepared',handled:false,reason:'prepared locally; no accepted record yet'};
    state.activeNativeSubmission = r.deliveryId;
    if (!sameNativeSubmission(r)) throw new Error('draft/page/target changed before arm');
    if (!confirm('Arm & Send THIS ONE operation to Claude ' + t.uuid + '?\n\n' + text +
      '\n\nI am attending the exact official terminal: NORMAL EMPTY prose prompt, no dialog/menu, sole controller input owner (read-only observer). A modal can still appear; this assertion is NOT atomic readiness. Release for approvals.')) return;
    if (!sameNativeSubmission(r)) throw new Error('draft/page/target changed during assertion');
    if (!retainOriginal(full, 'Claude Send')) return;
    if (!saveNativeReceipt(r)) return; // before Arm and before Send; no clipboard-only recovery
    armAttempted = true;
    armed = await nativeJSON('arm',{schemaVersion:1,bindingRef:b.bindingRef,targetRef:t.targetRef,targetRevision:r.targetRevision,
      activityRevision:b.activityRevision,controlRevision:b.controlRevision,operation:{kind:'send',operationId:r.deliveryId,operationHash:hash},attendedEmptyPrompt:true});
    const op = armed.operation;
    if (!armed.armId || op?.kind !== 'send' || op.operationId !== r.deliveryId || op.operationHash !== hash ||
        armed.bindingRef !== b.bindingRef || armed.targetRef !== t.targetRef || armed.targetRevision !== r.targetRevision ||
        !Number.isInteger(armed.activityRevision) || armed.controlRevision !== b.controlRevision) throw new Error('native Arm echo mismatch');
    state.nativeArm = armed;
    if (!sameNativeSubmission(r)) throw new Error('draft/page/target changed after Arm; arm invalidated');
    const body = {schemaVersion:1,deliveryId:r.deliveryId,bindingRef:b.bindingRef,targetRef:t.targetRef,targetRevision:r.targetRevision,
      activityRevision:armed.activityRevision,controlRevision:armed.controlRevision,armId:armed.armId,operationHash:hash,text};
    if (utf8len(JSON.stringify(body)) > 4 * 1024 * 1024) throw new Error('native Send JSON exceeds 4 MiB; zero input');
    r = {...r,state:'pending',reason:'submission may reach native; waiting for NEW accepted record'};
    if (!saveNativeReceipt(r)) return;
    attempted = true; state.nativeArm = null;
    await applyNativeDelivery(await nativeJSON('send',body)); // ONE POST, never a retry
    if (state.nativeReceipt.state !== 'confirmed') status('Claude ' + state.nativeReceipt.state + ' · full text retained; read status / inspect / release, never resend', '');
  } catch (e) {
    if (r && state.nativeReceipt?.deliveryId === r.deliveryId && state.nativeReceipt.state !== 'confirmed') {
      saveNativeReceipt({...state.nativeReceipt,state:attempted ? 'uncertain' : 'not-sent',reason:e.message});
    }
    status('Claude ' + (attempted ? 'uncertain' : 'not sent') + ': ' + e.message + ' · text retained; no automatic retry', 'err');
  } finally {
    if (armAttempted && !attempted) await releaseNativeInput(armed || {state:state.nativeBinding,operation:{operationHash:r.operationHash}});
    state.nativeArm = null; state.nativeBusy = false; state.sending = false; renderTarget();
  }
}
// ---------------------------------------------------------------- Send (straight to OpenCode)
// @beacon[
//   id=opc-pane@send,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Discriminated Send entry: preserve the OpenCode thinking/queue bridge; Claude uses attended one-shot native receipt authority and confirmed-only recovery without POST retry.,
// ]
async function send() {
  if (state.sending) return;
  if (state.backend === 'claude') return sendNative();
  const targetRevision = state.targetRevision;
  const box = $('transcript');
  const full = box.value, text = full.trim();
  if (!text) return status('nothing to send', 'err');
  if (state.refineAbort) return status('a refine is running', 'err');
  const t = state.target && { ...state.target }; // immutable target snapshot across awaits
  if (!t) return status('no session to send to: open one in CodeNomad, or pick one', 'err');
  if (state.targetSource === 'stale' && !confirm('The CodeNomad watcher has gone quiet. Send to the last known session anyway?\n\n' + t.title)) return;
  // A Manager Session runs as manager or manager-gpt (inlined: the tests lift each function out on its own).
  if (t.agent && !['manager', 'manager-gpt'].includes(t.agent) && !confirm('This session is not a Manager Session (agent: ' + t.agent + '). Send anyway?\n\n' + t.title)) return;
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
    if (state.backend === 'claude' || state.targetRevision !== targetRevision || state.target?.id !== t.id || ls.get(K.targetMode, 'follow') !== mode ||
        (mode === 'follow' && state.watcher?.revision !== revision)) throw new Error('target/selection changed; check it and Send again');
    if (!retainOriginal(full, 'Send')) return;
    const resp = await fetch('/api/send', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const r = await resp.json();
    if (!resp.ok) throw new Error(r.error || ('HTTP ' + resp.status));
    const id = r.data && r.data.id;
    let lastSaved = true;
    try { ls.set(K.lastSent, text); } catch (e) { lastSaved = false; }
    const copied = await copyText(text);
    let draftSaved = true;
    if (state.backend !== 'claude' && state.targetRevision === targetRevision && box.value.trim() === text) { box.value = ''; draftChanged(); draftSaved = saveDraft(); } // retain edits/retarget made during Send
    status('📤 sent' + (body.delivery ? ' (queued)' : '') + ' → ' + t.title + (id ? '  ' + id : '') + ' · ' + r.thinking
      + (state.backend === 'claude' || state.targetRevision !== targetRevision ? ' · target changed; current draft retained' : '')
      + ' · original in recovery' + (copied ? '' : ' · clipboard unavailable') + (lastSaved ? '' : ' · last-sent shortcut not saved')
      + (draftSaved ? '' : ' · cleared draft NOT saved (reload may restore already-sent text)'), draftSaved ? 'ok' : 'err');
    setTimeout(() => refreshContext(false), 1500);
  } catch (e) {
    status('send failed: ' + e.message + ' (the text is still in the box)', 'err');
  } finally { state.sending = false; $('send-btn').disabled = state.backend === 'claude'; box.focus(); }
}

// ---------------------------------------------------------------- settings UI
function renderModelSelect() {
  const p = getProvider();
  $('provider-select').value = p;
  const sel = $('model-select'); sel.innerHTML = '';
  for (const m of getModels(p)) sel.add(new Option(m, m));
  sel.value = getModel(p);
  $('think-select').value = getThink();
  renderOutputSettings();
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
  $('model-select').onchange = (e) => { ls.set(K.model[getProvider()], e.target.value); renderOutputSettings(); };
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
  renderOutputSettings();
  $('output-tokens').onchange = (e) => {
    const n = Number(e.target.value);
    const policy = refineOutputPolicy(getProvider(), getModel(getProvider()));
    if (!Number.isInteger(n) || n < 1024 || n > policy.maxTokens) return status('output budget must be 1024–' + policy.maxTokens + ' tokens for this provider/model', 'err');
    ls.set(K.outputTokens, String(n));
    renderOutputSettings();
  };
  $('output-reset').onclick = () => { ls.del(K.outputTokens); renderOutputSettings(); status('Refine output budget reset to this model default', 'ok'); };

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
function saveDraft() {
  try { ls.set(K.draft, $('transcript').value); return true; }
  catch (e) { status('draft NOT saved: browser storage unavailable/full; keep the page open and save text externally', 'err'); return false; }
}

// @beacon[
//   id=opc-pane@wire,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Dictation controls and global shortcuts; tool reading/copy/resize focus never sends or refines a draft.,
// ]
function wire() {
  const box = $('transcript');
  box.value = ls.get(K.draft, ''); draftChanged();
  box.addEventListener('input', () => { draftChanged(); clearTimeout(draftTimer); draftTimer = setTimeout(saveDraft, 400); });
  $('refine-btn').onclick = refine;
  $('send-btn').onclick = send;
  $('native-arm-send').onclick = sendNative;
  if ($('native-current-conversation')) $('native-current-conversation').onclick = useCurrentClaudeConversation;
  $('native-release').onclick = () => { if (!state.nativeBusy) releaseNativeInput(); };
  $('native-read-status').onclick = () => pollNativeDelivery(true);
  $('native-model-apply').onclick = () => controlNative('model');
  $('native-effort-apply').onclick = () => controlNative('effort');
  $('native-model').onchange = renderTarget;
  $('native-effort').onchange = renderTarget;
  $('native-control-consent').onchange = renderTarget;
  $('native-recover-text').onclick = () => {
    const r = state.nativeReceipt, box = $('transcript');
    if (!r || state.sending || state.refineAbort) return;
    if (box.value && !confirm('Restore the original native submission text? This does NOT resend or abandon its receipt.')) return;
    if (box.value && !retainOriginal(box.value, 'native receipt restore')) return;
    box.value = r.full; draftChanged(); saveDraft(); box.focus();
    status('Native original restored; receipt unchanged. Do not resend uncertain text', '');
  };
  $('restore-btn').onclick = () => {
    if (state.refineAbort || state.sending) return status('wait for Refine/Send before restoring', 'err');
    const last = ls.get(K.lastSent); if (!last) return status('nothing sent yet', 'err');
    if (box.value.trim() && !confirm('Replace what is in the box with the last sent message?')) return;
    if (box.value && !retainOriginal(box.value, 'last-sent restore')) return;
    box.value = last; draftChanged(); saveDraft(); box.focus();
  };
  $('recovery-btn').onclick = showRecovery;
  $('recovery-close').onclick = () => $('recovery-dialog').close();
  $('backend-select').onchange = (e) => setBackend(e.target.value);
  $('target-select').onchange = (e) => {
    if (state.backend === 'claude') return;
    ls.set(K.targetMode, e.target.value); invalidateTarget(); state.target = null; resolveTarget();
  };
  $('ctx-refresh').onclick = () => refreshContext(true);
  $('native-no-context').onchange = (e) => {
    try { ls.set(K.nativeNoContext, e.target.checked ? 'true' : 'false'); }
    catch (_) { e.target.checked = ls.get(K.nativeNoContext, 'false') === 'true'; return status('Context choice not saved; unchanged', 'err'); }
    state.ctx = null; state.nativeArm = null;
    if (state.refineAbort) { state.refineAbort.reason_ = 'context'; state.refineAbort.abort(); }
    renderTarget();
  };
  $('ctx-view').onclick = async () => {
    const ctx = state.backend === 'claude' ? await refreshContext(false) : state.ctx || (await refreshContext(false));
    $('ctx-pre').textContent = ctx ? ctx.text : state.backend === 'claude' ?
      (ls.get(K.nativeNoContext, 'false') === 'true' ? 'Conversation context omitted by explicit choice' : 'Context unavailable; required-context Refine is blocked') : '(no session)';
    $('ctx-dialog').showModal();
  };
  $('ctx-close').onclick = () => $('ctx-dialog').close();
  document.addEventListener('keydown', (e) => {
    const sendKey = (e.key === 'Enter' && e.ctrlKey && !e.shiftKey && !e.altKey)          // Ctrl+Enter
      || (e.key === 'Enter' && e.ctrlKey && e.altKey && e.shiftKey)                       // Ctrl+Alt+Shift+Enter (ULTIMATE ULTIMATE)
      || (e.key === 'F11' && e.shiftKey) || (e.key === 'F4' && !e.ctrlKey && !e.altKey);  // Shift+F11 (AHK) / F4
    // Reading/copying/resizing a tool must never submit or refine dictation.
    if ((sendKey || (e.altKey && !e.ctrlKey && /^(r|R)$/.test(e.key))) &&
        e.target?.closest?.('#tool-inspector, #inspector-outer-divider')) {
      e.preventDefault(); return;
    }
    if (sendKey) { e.preventDefault(); send(); return; }
    if (e.altKey && !e.ctrlKey && (e.key === 'r' || e.key === 'R')) { e.preventDefault(); refine(); }
  });
  wireSettings();
}

async function main() {
  wire();
  await initializeTargetState();
  await initializeNativeDelivery();
  await loadSessions();
  await pollWatcher();
  status('ready', 'ok');
  setInterval(pollWatcher, 700);
  setInterval(loadSessions, 60000);
  setInterval(() => pollNativeDelivery(), 2000);
  setInterval(() => { if (state.target && !state.refineAbort) refreshContext(false); }, 30000);
  $('transcript').focus();
}
main();
