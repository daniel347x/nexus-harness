/* Transcription Control · OpenCode — the pane beside CodeNomad (Chrome split view).
 *
 * Dan dictates into the box (Wispr Flow types there), ✨ Refine cleans it with the open conversation as context,
 * 📤 Send posts it to the OpenCode session, and CodeNomad shows it. Which session: the CodeNomad watcher
 * extension reports the one CodeNomad has open (relayed by server.py), or Dan picks one by hand.
 *
 * Refine is the TypingMind widget's Refine, ported: the same four editable prompt parts (refine-defaults.js,
 * copied verbatim), the same providers, thinking levels, retry and timeout rules, and
 * the SAME localStorage key names, so the widget's settings import 1:1. What changed: the context is no longer
 * hand-copied into slots; it is read from OpenCode, the newest messages first, up to the budget. Only Dan's
 * messages and the assistant's prose go in, never tool calls (Anthropic flags tool inputs sent back inside a
 * user message).
 */
'use strict';

// ---------------------------------------------------------------- settings (widget-compatible key names)
// Storage adapter for the one resolver (refine-settings.js): the page's own localStorage
// through the injected Web Storage shape the resolver reads.
const settingsStorage = { getItem: (k) => ls.get(k), setItem: (k, v) => ls.set(k, v), removeItem: (k) => ls.del(k) };
// One resolver, one table: every setting below resolves through opcRefineResolver.
const refineResolved = () => opcRefineResolver.resolveRefineSettings(settingsStorage, 'app');
const K = {
  provider: 'refine_provider',
  think: 'refine_think_level',
  totalCost: 'refine_total_cost',
  key: { anthropic: 'refine_anthropic_api_key', openrouter: 'refine_openrouter_api_key', deepinfra: 'refine_deepinfra_api_key' },
  model: { anthropic: 'refine_anthropic_model', openrouter: 'refine_openrouter_model', deepinfra: 'refine_deepinfra_model' },
  models: { anthropic: 'refine_anthropic_models_list', openrouter: 'refine_openrouter_models_list', deepinfra: 'refine_deepinfra_models_list' },
  // pane-only
  ctxKb: 'pane_context_kb',
  // Shared with the phone: 'whole' (default) sends all earlier prose; 'budgeted' keeps the configured byte budget.
  historyMode: 'refine_history_mode',
  targetMode: 'pane_target_mode',
  lastSent: 'pane_last_sent',
  draft: 'pane_draft',
  recovery: 'pane_originals_v1',
  outputTokens: 'pane_refine_output_tokens',
  backend: 'pane_backend_v1',
  claudeTarget: 'pane_claude_target_v1',
  nativeNoContext: 'pane_claude_no_context_v1',
  claudeSend: 'pane_claude_send_v1',
  claudeControl: 'pane_claude_control_v1',
  claudeLaunch: 'pane_claude_launch_v1',
  managerTarget: 'pane_manager_target_v1',
  managerDraft: 'pane_manager_draft_v1',
  // A bad journal's export-and-clear: the exported copy (when it fits) and the recorded disposition.
  claudeJournalQuarantine: 'pane_claude_journal_quarantine_v1',
  claudeJournalDisposition: 'pane_claude_journal_disposition_v1',
  // display only: Claude-mode column widths (percent), the Running section's height and the details over the box
  mainSplit: 'pane_main_split_v1',
  toolSplit: 'pane_tool_split_v1',
  runningSplit: 'pane_running_split_v1', // the Running section's height, percent of the dictation column
  dictationDetailsOpen: 'pane_dictation_details_open_v1', // 'true' opens the details over the box (closed by default)
  hiddenPanes: 'pane_hidden_panes_v1', // the header's pane toggles: JSON list of the hidden original panes
  viewPane: 'pane_view_pane_v1', // 📄 View's own toggle: 'shown', else hidden (a layout saved before it has none)
  roundsPane: 'pane_rounds_pane_v1', // Rounds' own toggle: hidden unless shown, like View
  usageOpen: 'pane_usage_open_v1', // the header's Usage: 'true' shows the account widgets
  tokensPane: 'pane_tokens_pane_v1', // 📊 Tokens' own toggle: 'shown' docks the band, else hidden (View's rule)
  tokensSplit: 'pane_tokens_split_v1', // the docked Tokens band's height, percent of the window
};
// The one provider/model table lives in refine-settings.js (opcRefineResolver.PROVIDERS), read live at
// every use: until the model catalog settles the resolver answers {} and the label falls back to the
// provider id itself, so this page keeps no parse-time snapshot and no second default table.
function providerLabel(p) { return opcRefineResolver.PROVIDERS?.[p]?.label || p || 'provider'; }
function paintModelCatalogHint(host) {
  const descriptor = globalThis.opcModelDescriptors?.state;
  if (!host?.querySelector || !host.append || !host.ownerDocument?.createElement) return;
  let hint = host.querySelector('.model-catalog-status');
  if (descriptor?.status === 'ready') { hint?.remove(); return; }
  if (!hint) { hint = host.ownerDocument.createElement('span'); hint.className = 'model-catalog-status dim'; host.append(hint); }
  hint.textContent = descriptor?.status === 'loading' ? ' Loading model catalog…'
    : ' Model catalog unavailable (' + (descriptor?.error || '/api/app/metadata') + ') · saved selections remain usable. ';
  if (descriptor?.status !== 'loading') {
    const button = host.ownerDocument.createElement('button'); button.type = 'button'; button.textContent = 'Retry';
    button.onclick = event => { event?.stopPropagation?.(); void globalThis.opcModelDescriptors.retry(); };
    hint.append(button);
  }
}
const RECOVERY_LIMIT = 2 * 1024 * 1024; // serialized UTF-16 bytes; browser quota is shared with settings/draft
const RECOVERY_COUNT = 10;
// Selection Refine sends the rest of the edit box whole: each side (draft before / after the selection)
// is cropped only past this UTF-8 ceiling, keeping the text nearest the selection. Separate from, and
// never shared with, the configured chat-history budget.
const REFINE_DRAFT_LIMIT = 256 * 1024;
const PARTS = [
  { id: 'system', label: 'System prompt (cleanup behavior)', storage: 'refine_system_prompt', def: REFINE_DEFAULT_SYSTEM_PROMPT, requires: [] },
  { id: 'context', label: 'Chat-history preamble (before <chat-history>)', storage: 'refine_context_preamble', def: REFINE_DEFAULT_CONTEXT_PREAMBLE, requires: ['{{context}}'] },
  { id: 'transcription', label: 'Transcription preamble (before text)', storage: 'refine_transcription_preamble', def: REFINE_DEFAULT_TRANSCRIPTION_PREAMBLE, requires: ['{{transcription}}'] },
  { id: 'finalfence', label: 'Final instruction fence (anti-injection)', storage: 'refine_final_fence', def: REFINE_DEFAULT_FINAL_FENCE, requires: [] },
];
// The 📜 Prompt editor lists Refine's four parts, then Read Aloud's four (refine-defaults.js READ_ALOUD_PARTS), edited,
// saved and restored the same way; Refine's request reads only its own four (PARTS).
const PROMPT_PARTS = [...PARTS, ...READ_ALOUD_PARTS];

const $ = (id) => document.getElementById(id);
// A reply view or an Edit Note window keeps the focus, and with it the dictation: over this page, or a session's note in the sessions frame.
function windowOverBox() {
  if (globalThis.opcReply?.isOpen?.() || globalThis.opcNoteEditor?.isOpen?.()) return true;
  try { return !!$('claude-sessions-frame')?.contentWindow?.opcNoteEditor?.isOpen?.(); } catch (_) { return false; }
}
const ls = {
  get: (k, d = null) => { const v = localStorage.getItem(k); return v === null ? d : v; },
  set: (k, v) => {
    if(!globalThis.opcBrowserStorage) return localStorage.setItem(k,v);
    return opcBrowserStorage.write(localStorage,k,v,keep=>{
      pruneClaudeJournals({all:true,keep});
      ocManagerJournal?.prune?.({all:true,keep});
    });
  },
  del: (k) => localStorage.removeItem(k),
};
// @beacon[
//   id=opc-pane@paneStatusSubjects,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=One status line with receipt-owned subjects as before: resolveStatus replaces only its own uncertainty. Identical polling text keeps its node intact. Every changed note goes to the shared stable Status messages log with full-text tap or Copy and inline feedback never a pop-up. Error and quiet marks and all Send control and draft policies stay unchanged.,
// ]
// `subject` ties an uncertain line to the operation it is about ('send:<uuid>', 'control:<id>').
// Any newer line clears the tie, so evidence only ever replaces the line it is about.
// `quiet` marks a routine Refine/Send progress note (data-toast="quiet"). No line pops up, quiet or not: all go to Status
// messages, and the text box shows a Send's state (sendCue). An error is never quiet.
let statusSubject = null;
function status(msg, kind = '', subject = null, quiet = false) {
  const el = $('status'); if (el.textContent !== msg) el.textContent = msg;
  el.className = 'status ' + kind; statusSubject = subject;
  el.dataset.toast = quiet && kind !== 'err' ? 'quiet' : '';
}
// The per-attempt reason, not a read of the shared status line.
function sendStopped(reason, kind = 'err', subject = null) {
  status(reason, kind, subject);
  return { reason };
}
// `keep` leaves the line tied to its subject when the evidence is partial (accepted, not yet acknowledged).
function resolveStatus(subject, msg, kind = 'ok', keep = false, quiet = false) { if (subject && statusSubject === subject) status(msg, kind, keep ? subject : null, quiet); }
// Shared-module failures land on the page's own status surface (Dan, 2026-11-21: no floating toast anywhere): a marks
// write failure or the marks-unavailable condition here; note-editor's background RA&S outcomes configure themselves.
globalThis.opcMarksNote = (text, error) => status(text, error ? 'err' : '');
if (globalThis.opcNoteEditor?.configure) globalThis.opcNoteEditor.configure({ notify: (text, error) => status(text, error ? 'err' : '') });
function kb(bytes) { return (bytes / 1024).toFixed(1) + ' KB'; }
function utf8len(s) { return new TextEncoder().encode(s).length; }
function utf8Tail(s, maxBytes) {
  const bytes = new TextEncoder().encode(s);
  let start = Math.max(0, bytes.length - maxBytes);
  while (start < bytes.length && (bytes[start] & 0xc0) === 0x80) start++; // no split Unicode code point
  return new TextDecoder().decode(bytes.subarray(start));
}
function utf8Head(s, maxBytes) {
  const bytes = new TextEncoder().encode(s);
  let end = Math.min(bytes.length, maxBytes);
  while (end > 0 && end < bytes.length && (bytes[end] & 0xc0) === 0x80) end--; // no split Unicode code point
  return new TextDecoder().decode(bytes.subarray(0, end));
}
function short(sid) { return sid ? sid.slice(0, 12) + '…' : ''; }

// @beacon[
//   id=opc-pane@retainOriginal,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Browser-local full-original recovery: what was submitted (Send) in the bounded 10-entry / 2 MiB list. With drafts (drafts.js) a Refine's original stays with its own draft instead (its one alternate version: Undo Refine), so nothing before Refine is copied here and no unbounded OpenCode slot is made; without drafts (one box) the old before-Refine/Send/restore copies, OpenCode Managers' uncapped per-original slots included, are unchanged.,
// ]
function retainOriginal(text, action) {
  if (drafts && action === 'Refine') return true;  // the draft itself keeps it until the result applies, then as its Undo Refine
  try {
    if (!drafts && state.backend === 'claude' && state.ocManagerTarget) {
      const raw = JSON.stringify({text,action,at:new Date().toISOString()}), key = 'pane_manager_original_v1:'+crypto.randomUUID();
      ls.set(key,raw); if (ls.get(key) !== raw) throw new Error('original write readback failed');
      return true;
    }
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
// The clipboard is supplemental: a write the browser never settles (no focus, a pending
// permission prompt) gives up after 2.5 seconds instead of holding Refine or Send.
const CLIPBOARD_MS = 2500;
async function copyText(text) {
  let timer;
  try {
    return await Promise.race([navigator.clipboard.writeText(text).then(() => true),
      new Promise((resolve) => { timer = setTimeout(() => resolve(false), CLIPBOARD_MS); })]);
  } catch (e) { return false; } finally { clearTimeout(timer); }
}
function showRecovery() {
  try {
    const extra=[];
    for (let i=0;i<localStorage.length;i++) { const key=localStorage.key(i); if (key?.startsWith('pane_manager_original_v1:')) extra.push(JSON.parse(ls.get(key))); }
    if (globalThis.opcOpenCodeManager) for (const op of openCodeManagerApi().entries('send')) extra.push({text:op.intent.original,action:'OpenCode Send '+op.operationId,at:new Date(op.createdAt).toISOString()});
    // Each open draft's one alternate version: its text before its last Refine, or a Refine result it did not take.
    if (drafts) for (const d of drafts.list()) if (d.alt) extra.push({text:d.alt.text,action:(d.alt.kind === 'original' ? 'Refine' : 'using it (a Refine result not applied)')+' · '+drafts.nameOf(d.id)+' draft',at:new Date(d.alt.at || Date.now()).toISOString()});
    const entries = [...extra.reverse(),...readOriginals()], sel = $('recovery-select');
    sel.innerHTML = '';
    entries.forEach((e, i) => sel.add(new Option(e.at + ' · before ' + e.action + ' · ' + kb(utf8len(e.text)), String(i))));
    const preview = () => { $('recovery-text').value = entries[Number(sel.value)]?.text || ''; };
    sel.onchange = preview; preview();
    $('recovery-restore').disabled = !entries.length;
    $('recovery-restore').onclick = () => {
      const text = entries[Number(sel.value)]?.text;
      if (text === undefined) return;
      // With drafts a restored original becomes a draft of its own: no draft is ever overwritten.
      if (drafts) {
        try { drafts.add(text); showActiveDraft(); $('recovery-dialog').close(); status('original restored as a draft of its own', 'ok'); }
        catch (e) { status('not restored: ' + e.message, 'err'); }
        return;
      }
      if (state.refineAbort || state.sending) return status('wait for Refine/Send before restoring', 'err');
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
  claudeTarget: null,
  nativeTargetStatus: 'no target', targetValidation: 0, targetValidationAbort: null,
  targetChannel: null, editorId: null, targetActions: new Map(),
  claudeTargetHint: null, claudeTargetError: null, claudeReselect: null, claudeSuccessor: null, claudeRecoveryRevision: 0,
  claudeManager: null, claudeSend: null, claudeControl: null, claudeJournalError: null,
  claudeObserving: false, claudeControlSending: false,
  composerCardWatched: false, claudeCardId: null, claudeReceiptsTimer: null,
  claudeSends: new Map(), claudeControls: new Map(), claudeRecovering: false, pendingTarget: null, choiceEpoch: 0, launchFences: new Map(),
  claudeLaunch: null,
  ocManagerTarget: null, ocManager: null, ocManagerCatalog: null, ocManagerObserving: false, ocManagerError: null,
  managerMove: null,
};
// Several drafts (drafts.js, mounted by wire()): the box shows the active one; each Refine and Send keeps the draft it
// started on. null without drafts.js (the offline fixtures, an older page): one box, exactly as before.
let drafts = null, shownDraft = null;
// Only Reply's automatic Sends wait; each staged id has one owner until its ordinary Send returns.
const replySends = new Set(), replySendWaiters = new Set();
// Each draft's running Refine (key: its draft id): its AbortController, with its own deadline as ctrl.end.
const jobs = new Map();
function draftText(id) { return !drafts || id === drafts.activeId() ? $('transcript').value : drafts.get(id)?.text ?? null; }
// A frozen witness's draft unchanged: its own revision with drafts, else the page's draft revision as before.
function draftUnchanged(frozen) {
  return drafts && frozen.draftId ? drafts.get(frozen.draftId)?.rev === frozen.draftRev : state.draftRevision === frozen.draftRevision;
}
// A finished plain Refine waits for the keyboard's composition to commit, or for its own Cancel.
function waitForDraftComposition(box, signal) {
  return new Promise(resolve => {
    const done = () => {
      box.removeEventListener('compositionend', done); signal.removeEventListener('abort', done); resolve();
    };
    box.addEventListener('compositionend', done, { once: true });
    signal.addEventListener('abort', done, { once: true });
    if (signal.aborted) done();
  });
}
function draftWho(id) {
  if (!drafts || id === drafts.activeId() || drafts.list().length < 2) return '';
  const name = drafts.nameOf(id); return name[0].toUpperCase() + name.slice(1) + ' draft · ';
}
// The active draft into the box (a chip, ＋, a delete, a sent draft, Undo Refine, a restore, another tab's change).
function showActiveDraft() {
  if (!drafts) return;
  const d = drafts.active(), box = $('transcript');
  if (shownDraft !== d.id || box.value !== d.text) {
    clearTimeout(draftTimer); shownDraft = d.id;
    box.value = d.text; draftChanged(); saveDraft();
    box.setSelectionRange(d.text.length, d.text.length); box.scrollTop = box.scrollHeight;
  }
  syncRefine();
}
// The box wears the active draft's colour, flashing while that draft refines.
function paintDraftBox() {
  if (!drafts) return;
  const box = $('transcript'), d = drafts.active(); if (!d) return;
  box.style.setProperty('--dr-box', drafts.colorOf(d.id)); box.dataset.draftColor = drafts.nameOf(d.id);
  box.dataset.draftRefining = String(jobs.has(d.id));
}
// The Refine slot and Send's hold follow the active draft's own Refine: its Cancel / +30s, or ✨ Refine.
function syncRefine(doneLabel = null) {
  if (!drafts) return;
  const ctrl = jobs.get(drafts.activeId()) || null;
  state.refineAbort = ctrl; state.refineTimeoutEnd = ctrl?.end ?? null;
  if (ctrl) showRefineRunning(ctrl); else if ($('cancel-btn') || doneLabel) restoreRefineButton(doneLabel);
  paintDraftBox(); renderTarget();
}
// @beacon[
//   id=opc-pane@switchDraft,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Desktop draft chips: a tap (or ＋, id null: the empty draft) puts that draft in the box; a Refine or Send keeps running on the draft it started on, so switching never cancels or redirects one.,
// ]
function switchDraft(id) {
  if (!drafts) return;
  if (id === null) { try { drafts.openEmpty(); } catch (e) { return status(e.message, 'err'); } }
  else if (!drafts.switchTo(id)) return;
  showActiveDraft(); $('transcript').focus();
}
// A Send's exact receipt clears the draft it sent, by id, wherever the box is now; only that draft unchanged since the Send.
// Without drafts: the saved draft, then the box, as before.
function clearSentDraft(frozen, original) {
  if (drafts && frozen?.draftId) {
    const id = frozen.draftId;
    if (id === drafts.activeId() && $('transcript').value !== original) return false;
    const witness = { ...(frozen.draftWitness || {}), release: words => words.every(text => retainOriginal(text, 'Send')) };
    if (!frozen.draftWitness) { delete witness.key; delete witness.value; }
    if (!drafts.sent(id, frozen.draftRev, original, witness)) return false;
    showActiveDraft();
    return true;
  }
  if (!clearSavedDraft(original)) return false;
  $('transcript').value = ''; draftChanged(); clearTimeout(draftTimer);
  return true;
}
// A chip's menu handles swap, copy and restore; the menu and ✕ share the same delete action.
async function draftAction(kind, id) {
  try {
    if (kind === 'swap') {
      if (jobs.has(id)) return status('this draft is refining; wait for it or cancel it first · text kept', 'err');
      const d = drafts.swapAlt(id); showActiveDraft();
      status(d?.alt?.kind === 'refined' ? 'Undo Refine: the text before it is back; the refined text is one click away in the same menu' : 'the refined text is in the draft; the text before it stays in the same menu', 'ok');
    } else if (kind === 'copy') {
      status(await copyText(drafts.get(id)?.text || '') ? 'draft copied' : 'clipboard unavailable', 'ok');
    } else if (kind === 'delete') {
      const ctrl = jobs.get(id); if (ctrl) { ctrl.reason_ = 'user'; ctrl.abort(); }
      drafts.remove(id, { release: words => words.every(text => retainOriginal(text, 'Send')) }); showActiveDraft();
      status(drafts.deleted() ? 'draft deleted · hold (or right-click) a draft chip → Restore deleted draft recovers the last deleted draft with words' : 'draft deleted', 'ok');
    } else if (kind === 'restore') {
      const back = drafts.restoreDeleted(); showActiveDraft();  // a deleted ↩ reply goes back to Reply (reply.js restore), not into the box
      status(back?.kind === 'reply' ? 'deleted reply restored: its ↩ chip is back after ＋' : 'deleted draft restored', 'ok');
    }
  } catch (e) { status('draft not changed: ' + e.message, 'err'); }
}

// @beacon[
//   id=opc-pane@invalidateTarget,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Monotonic target cancellation seam: explicit backend/path/target changes invalidate context and validation without touching draft or held inspection. With drafts every background Refine (jobs) keeps the conversation it began on and carries on (origin-bound, freezeRefineTarget); only the one-box page without drafts still cancels its read-only Refine.,
// ]
function invalidateTarget() {
  state.targetRevision++;
  state.targetValidation++;
  state.targetValidationAbort?.abort(); state.targetValidationAbort = null;
  state.ctx = null;
  if (state.refineAbort && !drafts) { state.refineAbort.reason_ = 'target'; state.refineAbort.abort(); }
  $('ctx-info').textContent = '—';
}

function draftChanged() {
  state.draftRevision++;
  // The box's text into its draft at once (its own revision is the Refine/Send witness); the page's saved draft stays debounced.
  if (drafts && shownDraft === drafts.activeId()) {
    try { drafts.setText(drafts.activeId(), $('transcript').value); }
    catch (e) { status('draft NOT saved: browser storage unavailable/full; keep the page open and save text externally', 'err'); }
  }
}

// @beacon[
//   id=opc-pane@freezeRefineTarget,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Freeze the selected backend-qualified Manager or legacy target with monotonic target/page/draft revisions (with drafts, also the draft, its own text revision and the persisted version's key and bytes) before awaits; context outages never imply deliberate no-context. origin=true (with drafts: a background Refine, RA&S's Send, a session-start box's Refine) marks the witness as bound to this conversation: sameRefineTarget then never asks whether it is still the selection. An old journal without that version witness still clears once.,
// ]
function freezeRefineTarget(id = drafts ? drafts.activeId() : null, origin = false) {
  return Object.freeze({backend: state.backend, targetRevision: state.targetRevision,
    draftRevision: state.draftRevision, pageEpoch: state.pageEpoch,
    ...(drafts ? {draftId: id, draftRev: drafts.get(id)?.rev ?? -1, draftWitness: drafts.witnessOf?.(id) || null} : {}),
    ...(origin && drafts ? {origin: true} : {}),
    noContext: state.backend === 'claude' && ls.get(K.nativeNoContext, 'false') === 'true',
    target: state.backend === 'claude' ? (state.ocManagerTarget ? Object.freeze({...state.ocManagerTarget}) : state.claudeTarget ? Object.freeze({...state.claudeTarget}) : null) :
      (state.target ? Object.freeze({...state.target}) : null)});
}

// Whether a frozen witness's conversation is the one selected now: a display and freshness question for an origin-bound
// job (its context line, the newest identity of the same conversation), never a reason to stop it.
function selectedNow(frozen) {
  if (!frozen || state.backend !== frozen.backend) return false;
  if (frozen.backend !== 'claude') return !!frozen.target && state.target?.id === frozen.target.id;
  if (frozen.target?.backend === 'opencode' || state.ocManagerTarget) return globalThis.opcOpenCodeManager?.same(state.ocManagerTarget, frozen.target) === true;
  return !!state.claudeTarget && !!frozen.target && state.claudeTarget.executionId === frozen.target.executionId && state.claudeTarget.uuid === frozen.target.uuid;
}
// An origin-bound Send's witness: the conversation its job began on (the newest identity of that same conversation while it
// is still the selection, since a reconnect may have advanced its generation) and this draft as it stands now.
function originWitness(origin, id) {
  const fresh = selectedNow(origin) ? (origin.backend !== 'claude' ? state.target : origin.target?.backend === 'opencode' ? state.ocManagerTarget : state.claudeTarget) : null;
  return Object.freeze({...origin, origin: true, target: fresh ? Object.freeze({...fresh}) : origin.target,
    ...(drafts ? {draftId: id, draftRev: drafts.get(id)?.rev ?? -1, draftWitness: drafts.witnessOf?.(id) || null} : {})});
}
// That origin conversation's own Send still in flight or unresolved, as the selected one's is for an ordinary Send.
function originPending(frozen) {
  if (frozen.backend !== 'claude' || !frozen.target) return null;
  if (frozen.target.backend === 'opencode') return openCodeManagerApi().pending(frozen.target);
  return !reconnectableManager(frozen.target) && pendingConversationSend(frozen.target);
}
// The page, (draft) and target a frozen witness names are still as frozen. An origin-bound witness (frozen.origin: a
// background Refine, RA&S's Send, Reply's automatic Send) keeps the conversation it began on, so a later selection never
// retargets or stops it: only its page and its own draft must hold; the host judges that target itself (revalidateRefineTarget).
function sameRefineTarget(frozen, draft = false) {
  if (frozen.origin) return state.pageEpoch === frozen.pageEpoch && (!draft || draftUnchanged(frozen));
  if (state.backend !== frozen.backend || state.targetRevision !== frozen.targetRevision ||
      state.pageEpoch !== frozen.pageEpoch || (draft && !draftUnchanged(frozen))) return false;
  if (frozen.backend !== 'claude') return (state.target?.id || null) === (frozen.target?.id || null);
  if ((ls.get(K.nativeNoContext, 'false') === 'true') !== frozen.noContext) return false;
  if (frozen.target?.backend === 'opencode' || state.ocManagerTarget)
    return globalThis.opcOpenCodeManager?.same(state.ocManagerTarget,frozen.target) === true;
  const current = state.claudeTarget, original = frozen.target;
  if (!original || !current) return original === current;
  return ['targetRef','storeRef','sessionRef','scopeRef','leafRef','fileEpoch','uuid','leafUuid','scope','source','executionId','generation'].every(k=>current[k] === original[k]);
}

// draft false: a Refine of a box that is not the main draft (a session-start box, refineAdded) checks the target alone.
async function revalidateRefineTarget(frozen, signal, context = null, draft = true) {
  if (!sameRefineTarget(frozen, draft)) throw new Error('Refine target/draft changed; original retained');
  if (frozen.target?.backend === 'opencode' && !frozen.noContext) {
    const actual=await openCodeManagerApi().validate(frozen.target.sessionId,signal);
    if (!openCodeManagerApi().same(actual.target,frozen.target)) throw new Error('OpenCode Manager witness changed; original retained');
  } else if (frozen.backend === 'claude' && frozen.target && !frozen.noContext) {
    const host = frozen.target.source === 'host';
    // A host pin is the server's to judge: its pinned read refuses only a message Refine read being
    // rewritten, so a live turn moving on is fine. leafUuid is not compared: the frozen path's last
    // row may be the reply still in flight, which takes a record UUID as each of its blocks lands.
    if (context) {
      try {
        await contextService().validateSnapshot(context, frozen.target, {signal});
      } catch (error) {
        if (error?.message === 'Claude frozen context changed; text kept') throw new Error('Claude source/path/epoch changed; original retained');
        throw error;
      }
    } else {
      const actual = await fetchClaudeTarget(frozen.target.targetRef, signal, null, !host);
      if (host ? !['source','executionId','generation','uuid','role','scope'].every(k=>actual[k] === frozen.target[k]) :
          !['targetRef','storeRef','sessionRef','scopeRef','leafRef','fileEpoch','uuid','leafUuid','scope','source','executionId','generation'].every(k=>actual[k] === frozen.target[k])) {
        throw new Error('Claude source/path/epoch changed; original retained');
      }
    }
  }
  if (!sameRefineTarget(frozen, draft) || signal?.aborted) throw new Error('Refine canceled or target/draft changed; original retained');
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
function isHostBackend(b) { return b === 'claude' || b === 'antigravity'; }
function hostBackendOf(t) {
  return t?.backend === 'antigravity' || (typeof t?.executionId === 'string' && t.executionId.startsWith('agy-'))
    ? 'antigravity' : 'claude';
}
function hostExecutionMatches(t) {
  return !!t && typeof t.uuid === 'string' && t.executionId === (hostBackendOf(t) === 'antigravity' ? 'agy-' : 'cc-') + t.uuid;
}
function validatedClaudeTarget(data, ref) {
  const t = data?.targetInfo;
  const refs = ['storeRef', 'sessionRef', 'scopeRef', 'leafRef', 'fileEpoch'];
  const host = t?.source === 'host';
  // A host target's authority read (GET /api/claude/target) answers from its registry state alone: its
  // history fields stay null, and Refine's frozen pin is minted and checked by its own history reads.
  const authority = host && data?.status === 'authority', unread = authority ? ['leafRef','fileEpoch'] : [];
  const fail = reason => { throw new Error('Claude target validation failed: '+reason+'; reselect'); };
  if (data?.schemaVersion !== 1 || !isHostBackend(data.backend)) fail('response schema/backend mismatch');
  if (data.targetRef !== ref) fail('target reference changed');
  if (!authority && !(host ? ['complete','indexing','index-limit'] : ['complete','incomplete-tail']).includes(data.status)) fail('history status '+String(data.status || 'unavailable'));
  if (!t || t.schemaVersion !== 1 || t.backend !== data.backend) fail('target metadata missing or invalid');
  if (t.targetRef !== ref) fail('metadata target reference changed');
  for (const k of refs) if (unread.includes(k) ? t[k] !== null : typeof t[k] !== 'string' || !t[k] || t[k].length > 256) fail(k+' missing or invalid');
  for (const k of ['sessionRef','scopeRef','leafRef','fileEpoch']) if (!unread.includes(k) && t[k] !== data[k]) fail(k+' response mismatch');
  if (!/^[0-9a-f-]{36}$/i.test(t.uuid)) fail('session UUID invalid');
  if (authority ? t.leafUuid !== null || t.contextIdentity !== null || t.status !== 'authority' :
      !/^[0-9a-f-]{36}$/i.test(t.leafUuid) && !(t.leafUuid === null &&
      (host || (t.source === 'native' && data.events?.length === 0 && data.branches?.length <= 1 && data.diagnostics?.length === 0)))) fail('history leaf identity invalid');
  if (t.scope !== 'main') fail('only the main conversation can be targeted');
  if (!['native','windows-history','host'].includes(t.source)) fail('unsupported source '+String(t.source));
  if (typeof t.title !== 'string' || t.title.length > 4096) fail('title metadata invalid');
  if (host) {
    const isAgy = t.backend === 'antigravity';
    if (!hostExecutionMatches(t)) fail('host execution ID mismatch');
    if (!Number.isSafeInteger(t.generation) || t.generation < 1) fail('host generation invalid');
    if (!['Manager','conductor','worker','helper','base'].includes(t.role)) fail('host role invalid');
    if (typeof t.capabilities?.nativeInput !== 'boolean' || typeof t.capabilities?.controls !== 'boolean' ||
        (isAgy ? t.capabilities.controls !== false : t.capabilities.nativeInput !== t.capabilities.controls) ||
        (t.role !== 'Manager' && (t.capabilities.nativeInput || t.capabilities.controls))) fail('host role/capabilities mismatch');
  }
  return {schemaVersion:1, backend:t.backend, targetRef:ref, ...Object.fromEntries(refs.map(k => [k,t[k]])),
     uuid:t.uuid, leafUuid:t.leafUuid, scope:'main', title:t.title, source:t.source, bindingRef:null,
        ...(host ? {executionId:t.executionId,generation:t.generation,role:t.role,cwd:t.cwd,lifecycle:t.lifecycle,successor:t.successor,
          ...(t.successorUnknown === true ? {successorUnknown:true} : {}),contextIdentity:t.contextIdentity,capabilities:{...t.capabilities},
          reconnectBlocked:typeof t.reconnectBlocked === 'string' && t.reconnectBlocked ? t.reconnectBlocked.slice(0,800) : null} : {})};
}
// @beacon[
//   id=opc-pane@claudeTargetAuthority,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=One GET of a host target's or row's authority from its registry state (GET /api/claude/target), never a page of history, so a slow history never decides whether Dan can Send; a native history target or an older pane server answers through the history read as before.,
// ]
async function claudeTargetAuthority(params, signal = null, budgetMs = 12000) {
  // An HTTP observation budget only: aborting it changes nothing on the host.
  const ctrl = new AbortController(), timer = setTimeout(() => ctrl.abort(), budgetMs), cancel = () => ctrl.abort();
  signal?.addEventListener('abort', cancel, {once:true});
  if (signal?.aborted) ctrl.abort();
  try {
    for (const route of ['/api/claude/target?', '/api/claude/events?']) {
      const resp = await fetch(route + new URLSearchParams(params), {signal:ctrl.signal, cache:'no-store'});
      const text = await resp.text();
      if (utf8len(text) > 8 * 1024 * 1024) throw new Error('native target response exceeds limit');
      const data = JSON.parse(text);
      if (resp.ok) return data; // callers keep the target fields only, never event/prose/tool bodies
      // A native history target, or a pane server that predates the authority read: its history read.
      if (route === '/api/claude/target?' && ['history-target','missing'].includes(data?.status)) continue;
      const error = new Error(data.message || data.error || ('HTTP ' + resp.status)); error.status = resp.status; throw error;
    }
  } finally { clearTimeout(timer); signal?.removeEventListener('abort', cancel); }
}
async function fetchClaudeTarget(ref, signal, pin = null, history = false) {
  // Selection and Send authority: the host's registry state alone. Only a Refine pin (or a known native
  // history target) needs the history read, whose frozen-path checks are exactly as before.
  if (!pin && !history) return validatedClaudeTarget(await claudeTargetAuthority({targetRef:ref}, signal), ref);
  const query = new URLSearchParams({targetRef:ref,...(pin ? {leafRef:pin.leafRef,fileEpoch:pin.fileEpoch} : {})});
  const resp = await fetch('/api/claude/events?' + query, {signal, cache:'no-store'});
  const text = await resp.text();
  if (utf8len(text) > 8 * 1024 * 1024) throw new Error('native target response exceeds limit');
  const data = JSON.parse(text);
  if (!resp.ok) throw claudeReadError(resp, data, data.message || data.error || ('HTTP ' + resp.status));
  return validatedClaudeTarget(data, ref); // Do not retain event/prose/tool bodies.
}
// A Claude read's refusal with its HTTP status and the server's own status word (409 'stale': a handle this pane
// server no longer knows, as after its restart), so a Refine can recognise a dead target (refineTargetLost).
// claudeRead keeps it apart from a provider's refusal: a Claude 401/403 never clears the Refine key.
function claudeReadError(resp, data, message) {
  return Object.assign(new Error(message), {status: resp.status, code: typeof data?.status === 'string' ? data.status : null, claudeRead: true});
}

function hostSessionMatches(a, b) {
  return a?.source === 'host' && b?.source === 'host' && hostBackendOf(a) === hostBackendOf(b) &&
    ['executionId','generation','uuid','role','scope'].every(k=>a[k] === b[k]) &&
    ['nativeInput','controls'].every(k=>a.capabilities?.[k] === b.capabilities?.[k]);
}
// @beacon[
//   id=opc-pane@currentManagerRow,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Recovery's rediscovery of the same registered Manager (Claude or Antigravity; blockClaudeTarget, recoverClaudeTarget, reselectCurrentManager): one exact executionId row read (details=0&native=0, from the App's store or one indexed host read), never a list walk, returning its ready row, or its collected/ended row as a reconnectable target; otherwise null, offering the row's advertised same-workspace successor.,
// ]
async function currentManagerRow(hint, current) {
  if (hint?.source !== 'host' || hint.role !== 'Manager' || !hostExecutionMatches(hint)) return null;
  // One exact row, never the week's list: the App answers this from its store or one indexed host read.
  const data = await claudeRequest('/api/claude/sessions?details=0&native=0&executionId='+encodeURIComponent(hint.executionId));
  if (!current()) return null;
  if (data?.schemaVersion !== 1 || data.backend !== 'claude' || !Array.isArray(data.sessions)) throw new Error('Manager inventory schema invalid');
  const row = data.sessions.find(r=>r.source === 'host' && r.executionId === hint.executionId);
  if (!row) return null;
  const isAgy = hostBackendOf(row) === 'antigravity';
  const ready = row.role === 'Manager' && hostExecutionMatches(row) && row.uuid === hint.uuid && row.state === 'ready' &&
    row.capabilities?.nativeInput === true && (isAgy || row.capabilities?.controls === true) &&
    Number.isSafeInteger(row.generation) && row.generation > 0 &&
    targetRefValid(row.sessionRef) && targetRefValid(row.scopes?.find(s=>s.label==='main')?.scopeRef) ? row : null;
  // The same conversation, collected or proved ended, stays selectable: its row is
  // a reconnectable Send target (Send reconnects it), never a silent other Manager.
  const reconnectable = !ready && row.role === 'Manager' && row.uuid === hint.uuid &&
    (row.lifecycle === 'sleeping' || row.lifecycle === 'ended') && row.capabilities?.reconnect === true &&
    Number.isSafeInteger(row.generation) && row.generation > 0 &&
    targetRefValid(row.sessionRef) && targetRefValid(row.scopes?.find(s=>s.label==='main')?.scopeRef) ? row : null;
  // The successor the host advertises on this row (kept current by the store); its own executionId read
  // happens only when reselect actually uses it, never a list walk.
  if (current()) state.claudeSuccessor = ready || reconnectable ? null : row.successor || null;
  return ready || reconnectable || null;
}
// @beacon[
//   id=opc-pane@blockClaudeTarget,
//   slice_labels=opc-pane,
//   kind=ast,
   //   comment=Retain draft and receipts while automatically rediscovering the same registered Manager; a successor is offered but never silently targeted.,
// ]
async function blockClaudeTarget(error) {
  const reason = error.message || String(error), revision = state.targetRevision, recovery = ++state.claudeRecoveryRevision;
  state.claudeTargetError = reason; state.claudeReselect = null;
  const host = (state.claudeTargetHint || state.claudeTarget)?.source === 'host';
  state.nativeTargetStatus = (host ? 'Reconnecting: ' : 'blocked: ')+reason;
  status((host ? 'Checking this Manager again · draft retained: ' : 'Claude target blocked: ')+reason,host ? 'info' : 'err'); renderTarget();
  const current = () => state.targetRevision === revision && state.claudeRecoveryRevision === recovery && state.claudeTargetError === reason;
  scheduleClaudeReceipts();
  try {
    const row = await currentManagerRow(state.claudeTargetHint || state.claudeTarget,current);
    if (current()) { state.claudeReselect = row; renderTarget(); }
  } catch (_) { /* Keep original precise failure; outage is not Send authority. */ }
}
// @beacon[
//   id=opc-pane@recoverClaudeTarget,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Revalidate saved or temporarily unavailable same-execution authority without resending; a collected/ended registered Manager rebinds as a reconnectable Send target, a new generation cancels frozen work and old receipts stay query-only. A pending choice prevents recovery; the caller's origin ticket holds its choice fence and expected revision across every recovery read, so a newer choice or publication ends this continuation quietly.,
// ]
async function recoverClaudeTarget(ticket = choiceTicket(state.targetRevision)) {
  const hint = state.claudeTargetHint || state.claudeTarget;
  if (state.claudeRecovering || state.pendingTarget || state.targetValidationAbort || state.sending || state.refineAbort || state.claudeControlSending ||
      state.backend !== 'claude' || hint?.source !== 'host' || hint.role !== 'Manager') return;
  state.claudeRecovering = true;
  const recovery = state.claudeRecoveryRevision;
  const current = () => state.backend === 'claude' && ticket.revision === state.targetRevision && recovery === state.claudeRecoveryRevision && fenceHolds(ticket);
  try {
    const row = await currentManagerRow(hint,current);
    if (!current()) return;
    if (!row) { state.claudeReselect = null; return; }
    // Already the same conversation's reconnectable target (collected/ended): nothing to
    // rediscover — no repeated replay read and no target churn on the poll cadence.
    if (!state.claudeTargetError && reconnectableManager(state.claudeTarget) &&
        state.claudeTarget.executionId === row.executionId && state.claudeTarget.generation === row.generation) return;
    // The row's authority from its registry state, never a page of its history.
    const data = await claudeTargetAuthority({sessionRef:row.sessionRef,scopeRef:row.scopes.find(s=>s.label==='main').scopeRef});
    if (!current()) return;
    const target = validatedClaudeTarget(data,data.targetRef);
    if (target.executionId !== hint.executionId || target.uuid !== hint.uuid || target.generation !== row.generation || target.role !== 'Manager') throw new Error('Manager changed during reconnect');
    await acceptClaudeTarget(target.targetRef,ticket.revision,current,false,ticket);
    status(state.nativeTargetStatus,isClaudeManager(state.claudeTarget) ? 'ok' : 'info');
  } catch (_) { /* Next modest poll retries discovery. No execution or blind resend. */ }
  finally { state.claudeRecovering = false; }
}
// The server's words for a Claude target that is gone rather than busy: its handle expired (every pane-server restart
// re-issues handles), its generation moved (a host restart), or its live session ended. A replay still catching up, a
// rewritten message or an outage is not the target's fault and starts no recovery.
const CLAUDE_TARGET_LOST = new Set(['stale', 'stale-generation', 'generation', 'exit']);
// @beacon[
//   id=opc-pane@refineTargetLost,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=A Refine (main box, session-start box or structure pass) whose Claude read met a dead host target starts the recovery a failed Send starts: blockClaudeTarget, then recoverClaudeTarget at once rather than at the next poll (never awaited, so the Refine's own finally runs first). Re-reading the selected target at the loss mints the recovery's origin ticket; both continuations carry it so a newer choice or publication ends recovery. Only the selection's own target is blocked, once; it never retries the Refine and returns the plain cause for its status, or null when the error is not a lost target.,
// ]
function refineTargetLost(frozen, error) {
  const t = frozen?.target;
  if (frozen?.backend !== 'claude' || frozen.noContext || !t || t.backend === 'opencode' || t.source !== 'host' || !error ||
      !(error.targetValidation === true || (error.claudeRead && error.status === 409 && CLAUDE_TARGET_LOST.has(error.code)))) return null;
  if (selectedNow(frozen) && state.claudeTarget?.targetRef === t.targetRef) {
    const ticket = choiceTicket(state.targetRevision);
    if (!state.claudeTargetError) void blockClaudeTarget(error).then(() => recoverClaudeTarget(ticket));
    else setTimeout(() => recoverClaudeTarget(ticket), 0);
  }
  return error.code === 'stale' ? 'the Manager’s handle expired after a server restart' : 'the Manager changed (' + error.message + ')';
}
// @beacon[
//   id=opc-pane@reselectCurrentManager,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Explicitly validate the same Manager (live, or its collected/ended conversation for reconnect-on-Send) or its advertised same-workspace successor; drafts and old-generation receipts stay separate and no process is launched. The press's origin ticket carries its choice fence and expected revision across inventory, authority and validation reads, ending displaced reselect quietly with no target block or status line.,
// ]
async function reselectCurrentManager() {
  const ticket = choiceTicket(state.targetRevision);
  if ((!state.claudeReselect && !state.claudeSuccessor) || state.sending || state.refineAbort || state.claudeControlSending) return;
  const hint = state.claudeSuccessor || state.claudeTargetHint || state.claudeTarget, recovery = ++state.claudeRecoveryRevision;
  const current = () => state.backend === 'claude' && state.targetRevision === ticket.revision && state.claudeRecoveryRevision === recovery && fenceHolds(ticket);
  try {
    const row = await currentManagerRow(hint,current);
    if (!current()) return;
    if (!row) throw new Error('the same Manager is no longer ready; select it after explicit launch/resume');
    const scope = row.scopes.find(s=>s.label === 'main');
    const data = await claudeTargetAuthority({sessionRef:row.sessionRef,scopeRef:scope.scopeRef});
    if (!current()) return;
    const target = validatedClaudeTarget(data,data.targetRef);
    const selectable = isClaudeManager(target) || reconnectableManager(target);
    if (!selectable || target.executionId !== hint.executionId || target.generation !== row.generation) throw new Error('Manager identity changed during reselect; not applied');
    await acceptClaudeTarget(target.targetRef,ticket.revision,current,false,ticket);
    status(isClaudeManager(target) ? 'Current Manager reselected here · generation '+target.generation+' · draft retained' : state.nativeTargetStatus,isClaudeManager(target) ? 'ok' : 'info');
  } catch (e) { if (!e?.superseded && current()) await blockClaudeTarget(e); }
}

// @beacon[
//   id=opc-pane@acceptClaudeTarget,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Validate explicit target authority (a host target from its registry state alone, never a history page; a native history target through its history read) then ACK only the current target action; selecting Claude replaces an OpenCode Manager without changing its drafts or journal, and retains native legacy recovery keys. The caller's origin ticket supplies the choice fence and expected revision; the default serves direct test calls only. Superseded validations publish nothing, and publishing clears only the choice the call began under.,
// ]
async function acceptClaudeTarget(ref, expectedRevision, currentAction, revalidate = false, fence = choiceTicket(expectedRevision)) {
  const {choice, epoch} = fence, mine = {backend:'claude', targetRef: ref};
  const belongs = () => state.choiceEpoch === epoch && state.pendingTarget === choice && (!choice || sameIntent(choice.target, mine));
  if (!belongs()) throw supersededError();
  if (!targetRefValid(ref) || expectedRevision !== state.targetRevision) throw new Error('target revision changed; not applied');
  state.targetValidationAbort?.abort();
  const generation = ++state.targetValidation, ctrl = new AbortController();
  state.targetValidationAbort = ctrl;
  renderTarget();
  const timeout = setTimeout(() => ctrl.abort(), 12000);
  try {
    let target;
    try { target = await fetchClaudeTarget(ref, ctrl.signal); }
    catch (e) { if (!belongs() || generation !== state.targetValidation) throw supersededError(); throw e; }
    if (!belongs()) throw supersededError();
    if (revalidate && state.claudeTargetHint?.source === 'host' && !hostSessionMatches(target,state.claudeTargetHint)) {
      throw new Error('host session generation/role/capabilities changed; reselect current Manager');
    }
    if (ctrl.signal.aborted || generation !== state.targetValidation || expectedRevision !== state.targetRevision || !currentAction()) {
      const e = new Error('newer target action won; not applied'); e.superseded = true; throw e;
    }
    if (!revalidate) {
      // Write both keys before publishing authority. No saved binding or arm.
      const previous = ls.get(K.claudeTarget), oldBackend = ls.get(K.backend);
      try { ls.set(K.claudeTarget, JSON.stringify(target)); ls.set(K.backend, 'claude');
        ls.set(K.managerTarget,JSON.stringify({backend:'claude',target,selection:globalThis.crypto?.randomUUID?.() || state.pageEpoch+'-'+Date.now()+'-'+Math.random()})); }
      catch (e) {
        try { previous === null ? ls.del(K.claudeTarget) : ls.set(K.claudeTarget, previous);
          oldBackend === null ? ls.del(K.backend) : ls.set(K.backend, oldBackend); } catch (_) {}
        throw new Error('target not applied: storage unavailable; reload revalidates');
      }
      invalidateTarget(); state.backend = 'claude'; state.target = null;
    }
    state.ocManagerTarget = null; state.ocManager = null; state.ocManagerCatalog = null;
    if (choice && state.pendingTarget === choice) state.pendingTarget = null;
    state.claudeTarget = target; state.claudeTargetHint = target; state.claudeManager = null;
    state.claudeTargetError = null; state.claudeReselect = null; state.claudeSuccessor = null; state.claudeRecoveryRevision++;
    selectClaudeJournals(target);
    state.nativeTargetStatus = isClaudeManager(target) ? 'Ready: sending to '+target.title :
      (target.lifecycle === 'ended' || target.lifecycle === 'sleeping') ? endedManagerText(target) :
      target.source === 'host' && target.role === 'Manager' ? 'Connecting to '+target.title+' · checking readiness automatically' : 'read-only history context';
    syncComposerCardWatch();
    renderTarget(); return target;
  } finally {
    clearTimeout(timeout);
    if (state.targetValidationAbort === ctrl) state.targetValidationAbort = null;
    renderTarget();
  }
}
// The previous Manager (OpenCode or Claude) stops being the Send/Refine target, and its recovery hint goes
// with it so a poll cannot quietly reselect it. Drafts, journals and receipts are untouched.
function revokeManagerAuthority() {
  if (!state.ocManagerTarget && !state.claudeTarget && !state.claudeTargetHint) return;
  state.ocManagerTarget = null; state.ocManager = null; state.ocManagerCatalog = null; state.ocManagerError = null;
  state.claudeTarget = null; state.claudeTargetHint = null; state.claudeManager = null;
  state.claudeReselect = null; state.claudeSuccessor = null; state.claudeTargetError = null; state.claudeRecoveryRevision++;
  state.nativeTargetStatus = 'Selecting · Send waits until the newly selected Manager is confirmed';
  syncComposerCardWatch();
  renderTarget();
}
// @beacon[
//   id=opc-pane@opcTargetIntent,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=The sessions frame's synchronous Manager-choice bridge: validates the caller's clientId, selectionRevision and backend-qualified target, records or withdraws the one pending choice in memory and advances its epoch so every earlier publishing owner stays fenced after withdrawal. A choice different from authorityIntent retires the previous Manager's Send authority; never fetches, stores, ACKs, changes targetRevision or grants authority.,
// ]
function opcTargetIntent(intent) {
  const {clientId, selectionRevision, target} = intent && typeof intent === 'object' ? intent : {};
  try {
    if (typeof clientId !== 'string' || !clientId || clientId.length > 128 ||
        !Number.isSafeInteger(selectionRevision) || selectionRevision < 1) return false;
    const pending = state.pendingTarget;
    if (pending && pending.clientId === clientId && pending.selectionRevision !== null && pending.selectionRevision > selectionRevision) return false;
    if (target === null) {
      if (!pending || pending.clientId !== clientId || pending.selectionRevision !== selectionRevision) return false;
      pending.failed = 'Target not applied: the selected Manager did not validate';
      state.pendingTarget = null; state.choiceEpoch += 1;
      state.nativeTargetStatus = pending.failed; renderTarget();
      return true;
    }
    const recorded = target && typeof target === 'object' ? (isHostBackend(target.backend) && targetRefValid(target.targetRef) ? {backend:target.backend, targetRef:target.targetRef} :
      target.backend === 'opencode' && /^ses_[A-Za-z0-9]{8,64}$/.test(target.sessionId || '') ? {backend:'opencode', sessionId:target.sessionId} : null) : null;
    if (!recorded) return false;
    state.pendingTarget = {clientId, selectionRevision, target:recorded, failed:null, retry:null};
    state.choiceEpoch += 1;
    if (!sameIntent(authorityIntent(), recorded)) revokeManagerAuthority();
    renderTarget();
    return true;
  } catch (_) { return false; }
}
globalThis.opcTargetIntent = opcTargetIntent;
function sameIntent(a, b) {
  if (!a || !b) return false;
  if (a.backend === 'opencode' || b.backend === 'opencode') return a.backend === b.backend && a.sessionId === b.sessionId;
  return isHostBackend(a.backend) && isHostBackend(b.backend) && a.targetRef === b.targetRef;
}
function supersededError() {
  const e = new Error('a newer Manager choice won; not applied'); e.superseded = true; return e;
}
function choiceTicket(revision) { return {choice: state.pendingTarget, epoch: state.choiceEpoch, revision}; }
function fenceHolds(fence) { return state.choiceEpoch === fence.epoch && state.pendingTarget === fence.choice; }
function authorityIntent() {
  return state.ocManagerTarget ? {backend:'opencode', sessionId:state.ocManagerTarget.sessionId} :
    state.claudeTarget ? {backend:hostBackendOf(state.claudeTarget), targetRef:state.claudeTarget.targetRef} : null;
}
function launchFence(key, begun) { state.launchFences.set(key, begun); return begun; }
function launchChosenAway(key, own) {
  const fence = state.launchFences.get(key), pending = state.pendingTarget;
  if (state.choiceEpoch === fence.epoch && (!pending || pending === fence.choice)) return false;
  return !sameIntent(pending ? pending.target : authorityIntent(), own);
}
function launchTicket(key, own) { return launchChosenAway(key, own) ? null : choiceTicket(state.targetRevision); }
async function handleTargetMessage(event) {
  const m = event.data;
  if (!m || m.schemaVersion !== 1 || typeof m.clientId !== 'string' || m.clientId.length > 128) return;
  const direct = event.source && event.source === $('claude-sessions-frame')?.contentWindow && event.origin === (globalThis.origin || globalThis.location?.origin);
  // BroadcastChannel is discovery only. Only this page's actual same-origin
  // iframe can apply a target; a standalone viewer or another tab cannot.
  if (event.source && !direct) return;
  const reply = message => { try { direct ? event.source.postMessage(message,event.origin) : state.targetChannel?.postMessage(message); } catch (_) {} };
  if (m.type === 'hello') {
    if (Object.keys(m).some(k => !['schemaVersion','type','clientId','requestId'].includes(k)) || typeof m.requestId !== 'string' || m.requestId.length > 128) return;
    return reply({schemaVersion:1,type:'presence',clientId:m.clientId,requestId:m.requestId,
      editorId:state.editorId,targetRevision:state.targetRevision});
  }
  if (!direct || m.type !== 'target' || Object.keys(m).some(k => !['schemaVersion','type','clientId','editorId','actionId','actionRevision','targetRevision','targetRef','automatic','backend','sessionId'].includes(k)) ||
      m.editorId !== state.editorId || typeof m.actionId !== 'string' || !m.actionId || m.actionId.length > 128 ||
      !Number.isSafeInteger(m.actionRevision) || m.actionRevision < 1 || !Number.isSafeInteger(m.targetRevision) ||
      (m.automatic !== undefined && typeof m.automatic !== 'boolean') ||
       !(m.backend === 'opencode' ? /^ses_[A-Za-z0-9]{8,64}$/.test(m.sessionId || '') : targetRefValid(m.targetRef))) return;
  const ack = (applied, reason, pending=false) => reply({schemaVersion:1,type:'ack',clientId:m.clientId,editorId:state.editorId,
    actionId:m.actionId,actionRevision:m.actionRevision,applied,reason,targetRevision:state.targetRevision,...(pending?{pending:true}:{})});
  const last = state.targetActions.get(m.clientId) || 0;
  if (m.actionRevision <= last) return ack(false, 'old action; not applied');
  if (!state.targetActions.has(m.clientId) && state.targetActions.size >= 32) return ack(false, 'editor client limit; reload history');
  state.targetActions.set(m.clientId, m.actionRevision);
  // A target message records the choice it carries when its target revision still matches (E6), and a newer
  // choice of another Manager refuses an older one before any validation or ACK.
  const intended = m.backend === 'opencode' ? {backend:'opencode', sessionId:m.sessionId} :
    {backend:m.backend === 'antigravity' ? 'antigravity' : 'claude', targetRef:m.targetRef};
  let pending = state.pendingTarget, recorded = false;
  if (pending && !sameIntent(pending.target, intended)) {
    if (pending.selectionRevision !== null && !pending.failed) return ack(false, 'a newer Manager choice won; not applied');
    pending = null; // a failed or bridge-less choice is replaced by this newer target action
  }
  if (!pending && m.targetRevision === state.targetRevision) { pending = {clientId:m.clientId, selectionRevision:null, target:intended, failed:null, retry:null}; recorded = true; }
  if (pending) { pending.failed = null; pending.retry = null; }
  state.pendingTarget = pending;
  if (recorded) state.choiceEpoch += 1;
  draftChanged(); // A deliberate target action invalidates an older ACK even before its validation GET returns.
  // Selecting a different Manager revokes the previous one's Send authority now, in both runtimes:
  // a selection that fails or times out leaves no target, never the old one behind the row on screen.
  // (A request carrying an outdated target revision is refused below and revokes nothing.)
  if (m.targetRevision === state.targetRevision &&
      !(m.backend === 'opencode' ? state.ocManagerTarget?.sessionId === m.sessionId :
        !state.ocManagerTarget && state.claudeTarget?.targetRef === m.targetRef)) revokeManagerAuthority();
  const ticket = choiceTicket(m.targetRevision), current = () => state.targetActions.get(m.clientId) === m.actionRevision && state.targetRevision === m.targetRevision && fenceHolds(ticket);
  try {
    if (m.backend === 'opencode') {
      const opening = state.claudeLaunch?.opening;
      await acceptOpenCodeManager(m.sessionId,ticket.revision,()=>state.targetActions.get(m.clientId) === m.actionRevision,false,null,ticket);
      if (!opening) status(state.nativeTargetStatus,'ok'); ack(true,state.nativeTargetStatus); return;
    }
    await acceptClaudeTarget(m.targetRef, ticket.revision, () => state.targetActions.get(m.clientId) === m.actionRevision, false, ticket);
    if (state.claudeLaunch && state.claudeTarget?.uuid !== state.claudeLaunch.uuid) {
      // Dan chose another target while a New Manager was starting: his choice wins.
      launchNotSelected(state.claudeTarget.title);
    } else status(state.nativeTargetStatus,isClaudeManager() ? 'ok' : 'info');
    ack(true, state.nativeTargetStatus);
  } catch (e) {
    if (e?.superseded) return ack(false, e.message);
    if (m.automatic && m.backend !== 'opencode' && current() && pending && state.pendingTarget === pending) {
      pending.failed = 'Connecting · checking the selected Manager again; draft retained';
      pending.retry = {ref:m.targetRef, revision:m.targetRevision, ticket, current, ack};
      state.nativeTargetStatus = pending.failed;
      status(state.nativeTargetStatus,'info'); ack(false,state.nativeTargetStatus,true);
    } else {
      if (pending && state.pendingTarget === pending) { pending.failed = 'Target not applied: '+e.message; state.pendingTarget = null; }
      status('Target not applied: '+e.message,'err'); ack(false, e.message);
    }
  } finally { renderTarget(); }
}
async function initializeTargetState() {
  const start = choiceTicket(state.targetRevision);
  state.editorId = globalThis.crypto?.randomUUID?.() || ('pane-' + Date.now() + '-' + Math.random().toString(36).slice(2));
  globalThis.addEventListener?.('message',handleTargetMessage);
  // The editor's one start-up presence answers a hello that was posted before this listener existed (E3); the
  // frame takes it exactly as another presence and posts its target on it. Never on BroadcastChannel.
  try { $('claude-sessions-frame')?.contentWindow?.postMessage({schemaVersion:1,type:'presence',clientId:null,requestId:null,editorId:state.editorId,targetRevision:state.targetRevision},globalThis.origin || globalThis.location?.origin); } catch (_) {}
  if (typeof BroadcastChannel === 'function') {
    try { state.targetChannel = new BroadcastChannel('pane-target-v1'); state.targetChannel.onmessage = handleTargetMessage; }
    catch (_) { /* integrated direct relay still works */ }
  }
  try { if (globalThis.opcOpenCodeManager) for (const r of openCodeManagerApi().entries('launch')) launchFence(r.operationId, start); } catch (_) { /* an unreadable journal: the launch observer reads it the same way and reports it */ }
  // Restore only the earlier page's watch, before a launch in this page can replace it.
  restoreLaunch(start);
  try {
    state.backend = ls.get(K.backend, 'opencode') === 'claude' ? 'claude' : 'opencode';
    const managerSaved = JSON.parse(ls.get(K.managerTarget,'null'));
    if (managerSaved?.backend === 'opencode') {
      await acceptOpenCodeManager(managerSaved.target.sessionId,start.revision,()=>true,true,managerSaved.target,start);
      renderTarget(); return;
    }
    const raw = ls.get(K.claudeTarget);
    if (raw) {
      const stored = JSON.parse(raw);
      if (stored.schemaVersion !== 1 || !targetRefValid(stored.targetRef)) throw new Error('invalid saved target');
      state.claudeTargetHint = stored; // recovery hint only, never Send authority
      state.nativeTargetStatus = 'revalidating saved target';
      // Stored labels/binding never become live authority, even before the await.
      await acceptClaudeTarget(stored.targetRef, start.revision, () => true, true, start);
    }
  } catch (e) { if (e?.superseded) { /* discarded: a newer choice owns the target */ } else { await blockClaudeTarget(e); await recoverClaudeTarget(start); } }
  renderTarget();
}

async function loadSessions() {
  if (state.backend === 'claude') return;
  try {
    const r = await oc('GET', '/api/session?limit=100');
    const cutoff = Date.now() - 3 * 24 * 3600 * 1000;
    const recent = (r.data || []).filter((s) => ((s.time && (s.time.updated || s.time.created)) || 0) >= cutoff);
    recent.sort((a, b) => ['manager', 'manager-gpt'].includes(b.agent) - ['manager', 'manager-gpt'].includes(a.agent)
      || ((b.time.updated || 0) - (a.time.updated || 0)));
    state.sessions = recent;
    renderSelect();
    // Dismiss our recovered failure, but leave Send/Refine messages alone.
    if (state.backend !== 'claude' && $('status').textContent.startsWith('session list failed: ')) status('');
  } catch (e) { if (state.backend !== 'claude') status('session list failed: ' + e.message, 'err'); }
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
  if (state.backend === 'claude') return;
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
//   comment=Discriminated target owner: the integrated Manager surface selects validated Claude or OpenCode authority independently of the preserved legacy follow/manual/stale watcher adapter.,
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
      $('ctx-info').textContent = '—';
    }
  }
  renderTarget();
}

// @beacon[
//   id=opc-pane@renderClaudeLayout,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Lazy same-origin sessions embed in Claude mode; retain dictation/inspector and iframe scroll on switches with no OpenCode layout or transport changes; redraws the header pane toggles (paneToggles).,
// ]
function renderClaudeLayout(native) {
  // Read the inspector's reading positions before any layout change: a reader inside a
  // container that stops rendering loses them.
  const readers = ['inspector-input', 'inspector-output'].map(id => $(id)), kept = readers.map(r => [r?.scrollTop, r?.scrollLeft]);
  document.body?.classList?.toggle('claude-mode', native);
  const viewer = $('claude-viewer'), frame = $('claude-sessions-frame');
  if (viewer) viewer.hidden = !native;
  if (native && frame && !frame.getAttribute?.('src')) frame.setAttribute?.('src', globalThis.opcSource?.frameUrl?.('/sessions?embedded=1') ?? '/sessions?embedded=1');
  if (placeToolInspector(native)) readers.forEach((r, i) => { if (r) { r.scrollTop = kept[i][0] || 0; r.scrollLeft = kept[i][1] || 0; } });
  paneToggles();
}
const PANES = ['dictation', 'tool', 'sidebar', 'conversation', 'rounds', 'view'];
// The panes added later keep their own key, hidden unless it says shown, so a layout saved before them is unchanged.
const OWN_KEY_PANES = {view: 'viewPane', rounds: 'roundsPane'};
// @beacon[
//   id=opc-pane@paneToggles,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=The header's six remembered pane toggles mark visibility without remounting; the browser keeps hidden panes' mounted scrollers without capture or replay. Programs tells opcSidebar.shown its on-screen state; opcDesktopView.changed resumes View and updates the unified Rounds pane (V2 by default, absorbing the deprecated desktop Starred panel). View and Rounds have hidden-unless-shown keys. In OpenCode mode only View opens its sheet.,
// ]
function paneToggles(flip = null, show = null) {
  let stored = null; try { stored = JSON.parse(ls.get(K.hiddenPanes, '[]')); } catch (_) { /* unreadable: every pane shown */ }
  let hidden = PANES.filter(pane => OWN_KEY_PANES[pane] ? ls.get(K[OWN_KEY_PANES[pane]], 'hidden') !== 'shown' : Array.isArray(stored) && stored.includes(pane));
  const native = !!document.body?.classList?.contains?.('claude-mode');
  let inner = null; try { inner = $('claude-sessions-frame')?.contentDocument || null; } catch (_) { /* not same-origin yet */ }
  if (native && PANES.includes(flip) && (show === null ? true : show === hidden.includes(flip))) {
    const hide = !hidden.includes(flip);
    hidden = hide ? [...hidden, flip] : hidden.filter(pane => pane !== flip);
    try { if (OWN_KEY_PANES[flip]) ls.set(K[OWN_KEY_PANES[flip]], hide ? 'hidden' : 'shown'); else ls.set(K.hiddenPanes, JSON.stringify(hidden.filter(pane => !OWN_KEY_PANES[pane]))); } catch (_) { /* display preference only */ }
  }
  for (const pane of PANES) document.body?.classList?.toggle('hide-' + pane, hidden.includes(pane));
  for (const pane of ['sidebar', 'conversation']) inner?.documentElement?.classList?.toggle('hide-' + pane, hidden.includes(pane));
  // View and Rounds are marked where they are shown (a sessions page on its own keeps them hidden).
  inner?.documentElement?.classList?.toggle('view-on', native && !hidden.includes('view'));
  inner?.documentElement?.classList?.toggle('rounds-on', native && !hidden.includes('rounds'));
  for (const button of document.querySelectorAll?.('[data-pane-toggle]') || []) {
    const pane = button.dataset.paneToggle, sheet = pane === 'view' && !native; // OpenCode mode: 📄 View opens View's sheet
    button.dataset.title ??= button.title;
    button.title = native ? button.dataset.title : sheet ? 'View over this pane, with Close (OpenCode mode); dictation stays as it is' : 'Pane toggles apply to the Managers (Claude) surface';
    button.disabled = !native && !sheet; button.setAttribute('aria-pressed', String(!sheet && !hidden.includes(pane)));
  }
  try { const frame=$('claude-sessions-frame')?.contentWindow;frame?.opcSidebar?.shown?.(native && !hidden.includes('sidebar'));frame?.opcDesktopView?.changed?.(); } catch (_) { /* not loaded yet: its load redraws */ }
}
// The sessions frame shows a pane the toggles hid ('view' for a handle opened in View, 'rounds' for Rounds,
// 'conversation' for a Show in conversation from either), so the toggle and the saved layout follow.
globalThis.opcRevealPane = pane => paneToggles(pane, true);
// @beacon[
//   id=opc-pane@usageToggle,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=The header's Usage button: shows or hides the account widgets after it (#account-usage: the Claude and GPT accounts, as a group), collapsed by default and remembered in this browser. Hiding is visual only: the widgets keep polling and switching underneath, and a Claude switch in progress marks the button (style.css, #claude-account data-busy).,
// ]
function usageToggle(flip = false) {
  const button = $('usage-toggle'), group = $('account-usage');
  if (!button || !group) return;
  let open = ls.get(K.usageOpen, 'false') === 'true';
  if (flip) { open = !open; try { ls.set(K.usageOpen, String(open)); } catch (_) { /* display preference only */ } }
  group.hidden = !open; button.setAttribute?.('aria-pressed', String(open));
}
// @beacon[
//   id=opc-pane@tokensDock,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=The header's 📊 Tokens button: shows or hides the Tokens band docked across the bottom under every pane (index.html #tokens-dock with its bar #tokens-divider; style.css body.tokens-docked), in either mode. Hidden unless its own key says shown and remembered in this browser, as View's toggle is; its height is the bar's (columnDivider, axis y). The /tokens page loads in its frame on the first showing (live: it follows the ledger by itself while the band shows, as its own refresh choice says, and asks nothing while the band is off or the tab is away) and is kept; a showing tells it so, and it reads again at once if its last check is over five minutes old. Not one of paneToggles' panes: it remounts nothing, tells the sessions frame nothing and takes no focus or key.,
// ]
function tokensDock(flip = false) {
  const button = $('tokens-open'), dock = $('tokens-dock'), divider = $('tokens-divider'), frame = $('tokens-frame');
  if (!button || !dock || !frame) return;
  let on = ls.get(K.tokensPane, 'hidden') === 'shown';
  if (flip) { on = !on; try { ls.set(K.tokensPane, on ? 'shown' : 'hidden'); } catch (_) { /* display preference only */ } }
  if (on && !frame.getAttribute?.('src')) frame.setAttribute?.('src', globalThis.opcSource?.frameUrl?.('/tokens.html?embedded=1&live=1') ?? '/tokens.html?embedded=1&live=1');
  dock.hidden = !on; if (divider) divider.hidden = !on;
  document.body?.classList?.toggle('tokens-docked', on);
  button.setAttribute?.('aria-pressed', String(on));
  if (on) { try { frame.contentWindow?.opcTokensView?.shown?.(); } catch (_) { /* not loaded yet: it reads by itself */ } }
}
// @beacon[
//   id=opc-pane@placeToolInspector,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Claude mode gives the held tool inspector its own full-height column right of the transcription column; OpenCode mode puts it back under dictation. Same node moved, reader scroll kept.,
// ]
function placeToolInspector(native) {
  const inspector = $('tool-inspector'), home = native ? $('tool-column') : $('work-area');
  if (!inspector || typeof home?.append !== 'function' || inspector.parentNode === home) return false;
  home.append(inspector);
  return true;
}
// @beacon[
//   id=opc-pane@columnDivider,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Draggable divider (pointer capture, arrow keys, Home/End) writing one percent size within its own bounds to a CSS variable, remembered in this browser. The two vertical column dividers set a width; CSS pixel floors keep the editor and Tool visible even below the old outer 20 percent limit. With axis y it is the horizontal bar over the docked Tokens band and sets a height (Up/Down keys; percent of the container's content height): a drag or key starts from the size its pane really has on screen and saves that, so the CSS floors that stop the band never leave a dead stretch in the bar's travel. Only the CSS variable changes: the frames resize as with any window resize.,
// ]
function columnDivider(divider, container, property, key, initial, minimum, maximum, fromRight = false, {axis = 'x', pane = null} = {}) {
  if (!divider?.addEventListener || typeof container?.style?.setProperty !== 'function') return;
  const y = axis === 'y', dragClass = y ? 'row-dragging' : 'column-dragging';
  // The length a percent is of: the container's width, or for a height its content box (what a percent flex-basis resolves on).
  const extent = () => {
    const box = container.getBoundingClientRect();
    if (!y) return box.width;
    const style = globalThis.getComputedStyle?.(container);
    return box.height - (parseFloat(style?.paddingTop) || 0) - (parseFloat(style?.paddingBottom) || 0);
  };
  // What the pane really measures now, as a percent (a CSS floor may hold it away from the saved one); null: not on screen.
  const onScreen = () => {
    const size = pane?.getBoundingClientRect?.()[y ? 'height' : 'width'], whole = size ? extent() : 0;
    return whole > 0 ? size / whole * 100 : null;
  };
  let percentage = Number(ls.get(key, String(initial))), dragging = null;
  const apply = (value, save = false) => {
    percentage = Math.max(minimum, Math.min(maximum, Number.isFinite(value) ? value : initial));
    container.style.setProperty(property, percentage + '%');
    divider.setAttribute?.('aria-valuenow', String(Math.round(percentage)));
    if (save) try { ls.set(key, String(Math.round(percentage * 10) / 10)); } catch (_) { /* display preference only */ }
  };
  divider.setAttribute?.('aria-valuemin', String(minimum)); divider.setAttribute?.('aria-valuemax', String(maximum));
  apply(percentage);
  const finish = () => { if (!dragging) return; dragging = null; divider.classList?.remove('dragging'); document.body?.classList?.remove(dragClass); apply(onScreen() ?? percentage, true); };
  divider.addEventListener('pointerdown', event => {
    if (event.button !== 0) return;
    event.preventDefault(); divider.focus?.(); try { divider.setPointerCapture?.(event.pointerId); } catch (_) { /* synthetic or ended pointer: drag still works inside the divider */ }
    dragging = { id: event.pointerId, at: y ? event.clientY : event.clientX, percentage: onScreen() ?? percentage };
    divider.classList?.add('dragging'); document.body?.classList?.add(dragClass);
  });
  divider.addEventListener('pointermove', event => {
    if (!dragging || dragging.id !== event.pointerId) return;
    const whole = extent();
    if (whole) apply(dragging.percentage + ((y ? event.clientY : event.clientX) - dragging.at) / whole * 100 * (fromRight ? -1 : 1));
  });
  divider.addEventListener('pointerup', finish); divider.addEventListener('pointercancel', finish);
  divider.addEventListener('lostpointercapture', finish);
  divider.addEventListener('keydown', event => {
    const step = (fromRight ? -1 : 1) * 2, [back, forward] = y ? ['ArrowUp', 'ArrowDown'] : ['ArrowLeft', 'ArrowRight'];
    if (event.key === back || event.key === forward) { event.preventDefault(); apply((onScreen() ?? percentage) + (event.key === back ? -step : step), true); }
    else if (event.key === 'Home' || event.key === 'End') { event.preventDefault(); apply(event.key === 'Home' ? minimum : maximum, true); }
  });
}
// @beacon[
//   id=opc-pane@paintDetailsSummary,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=The closed details over the box (index.html #dictation-details), two lines kept live: the selected Manager's model and thinking and whether they are applied, word for word its status line inside (#claude-effective, or an OpenCode Manager's session readback), then Send → the target pill's words. data-state on the details gives the edge its colour (green applied, amber pending or unverified). Called at every renderTarget exit and after each Manager panel repaint.,
// ]
function paintDetailsSummary() {
  const details = $('dictation-details'), line1 = $('dictation-details-model'), line2 = $('dictation-details-target');
  if (!details || !line1 || !line2) return;
  const native = state.backend === 'claude', oc = native && !!state.ocManagerTarget, panel = $('claude-manager-panel');
  const effective = native && !oc && panel?.hidden === false ? $('claude-effective') : null, pill = $('target-pill');
  const model = oc ? openCodeEffective(state.ocManager?.model) : effective ? String(effective.textContent || '') :
    native ? 'No live Manager selected' : 'OpenCode / CodeNomad (legacy)';
  const send = 'Send → ' + String(pill?.textContent || 'no session');
  if (line1.textContent !== model) line1.textContent = model;
  if (line2.textContent !== send) line2.textContent = send;
  line1.title = effective?.title || model; line2.title = pill?.title || send;
  if (details.dataset) details.dataset.state = oc ? (state.ocManager?.model ? 'applied' : 'pending') : effective?.dataset?.state || '';
}

// The text box's own Send state (status-toast.js sendCue), made on first use. A Manager target only: the legacy CodeNomad
// Send keeps its toast and has no receipt to follow.
let sendCue = null;
function sendCueFor() { return sendCue ||= globalThis.opcStatusToast?.sendCue?.($('transcript')) || null; }
// On while a Send to the selected Manager is in flight or awaits its acknowledgement: Send's own hold, less a busy Manager's
// queued steer (already where it waits, its cue lit), a Send the host withheld or cannot vouch for (nothing more is on its
// way; its red line says so) and an OpenCode conflict (an error, toasted).
function paintSendCue() {
  const cue = sendCueFor(); if (!cue) return;
  let on = false;
  if (state.backend === 'claude') {
    on = !!state.sending;
    if (!on && state.ocManagerTarget) {
      try { const r = openCodeManagerApi().pending(state.ocManagerTarget); on = !!r && r.receipt?.state !== 'conflict'; } catch (_) { /* no journal: no cue */ }
    } else if (!on) {
      const op = pendingConversationSend();
      on = !!op && !reconnectableManager() && !undeliveredSend(op) && !(op.steer && op.receipt?.queued && !op.uncertain && !op.receipt?.cancelled);
    }
  }
  cue.sending(on);
}
function sendCueDelivered() { sendCueFor()?.delivered(); }

// ---------------------------------------------------------------- The banner on an older Manager (older-manager.js)
// The sessions frame answers for the current Manager: Programs' own order, across both backends.
function currentManagerFrame() {
  try { return $('claude-sessions-frame')?.contentWindow?.opcCurrentManager || null; } catch (_) { return null; }
}
// @beacon[
//   id=opc-pane@replyManagerOrigin,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Capture an explicit Reply Manager as the ordinary Send origin. Reuse the same target authority readers and the exact Claude identity envelope; never run a Programs row's selection or change the composer.,
// ]
async function replyManagerOrigin(row) {
  const origin = freezeRefineTarget(null, true);
  const target = row.backend === 'opencode' ? (await openCodeManagerApi().validate(row.id)).target :
    claudeEnvelope(await fetchClaudeTarget(row.targetRef, null), row);
  return Object.freeze({...origin, backend: 'claude', target: Object.freeze({...target})});
}
// @beacon[
//   id=opc-pane@deliverCoreReply,
//   slice_labels=opc-pane,opc-composer,
//   kind=ast,
//   comment=Desktop Reply's thin direct adapter into the same retained-id delivery as the phone. Reuse existing native readiness reconnect validation transport and busy-steer rules without staging a legacy draft or editing the desktop main Send owners, adopting the page's accepted reconnected/reissued identity for the same Manager when targetRef lifecycle or sessionRef transitioned while preserving same-targetRef live captured generations and server-drift rejection. Only the Reply core pill and its exact acknowledgement own clearing; captured work never follows later selection.,
// ]
function deliverCoreReply(context) {
  const current = () => {
    const c = opcComposer.get(), p = c.state().pills[context.pill];
    if (!c.state().owner || context.signal.aborted || !p || p.sendId !== context.sendId || p.text !== context.text)
      throw new Error('This Reply job no longer owns its pill; words stay.');
  };
  const transport = opcComposerDelivery.create({
    busy: claudeBusy,
    async claudeReady(t, job) {
      current();
      const accepted = state.claudeTarget;
      if (accepted && accepted.executionId === t.executionId && accepted.uuid === t.uuid &&
          Number(accepted.generation) >= Number(t.generation) &&
          (accepted.targetRef !== t.targetRef ||
           accepted.lifecycle !== t.lifecycle || accepted.sessionRef !== t.sessionRef)) {
        t = { ...t, targetRef: accepted.targetRef, generation: accepted.generation, lifecycle: accepted.lifecycle,
          capabilities: accepted.capabilities, ...(accepted.sessionRef ? { sessionRef: accepted.sessionRef } : {}) };
      }
      if (!isClaudeManager(t) && reconnectableManager(t)) {
        const record = validateReconnect(await claudeRequest('/api/claude/reconnect', claudeIdentity(t), null), t);
        current();
        const ready = await awaitReconnectedManager(t, record, current);
        t = await fetchClaudeTarget(ready.targetRef, null);
        current();
      }
      const data = await claudeStateThroughGap(t, current); current();
      const isAgy = hostBackendOf(t) === 'antigravity';
      const busy = claudeBusy(data.liveState), blocked = !isAgy && busy && claudeSteerBlock(data.liveState, t);
      if (blocked) throw new Error('The Manager is busy: ' + busy + '. Nothing was queued.');
      return { ...t, liveState: data.liveState };
    },
    async claudeRequest(path, body) { current(); const data = await claudeRequest(path, body); current(); return data; },
    claudeReceipt(op, data) { claudeEnvelope(data, op.target); return opcComposerDelivery.claudeAcknowledgement(op, data); },
    async openCodeReady(t) { current(); const data = await openCodeManagerApi().validate(t.sessionId); current(); return data; },
    openCodeRequest: (path, body) => opcOpenCodeManager.request(path, body),
  });
  return transport.send(context);
}
let desktopSendCompletion = null, replyAdmissionWired = false;
function coreSending() { return !!globalThis.opcComposer?.get?.().state?.().sendingNow; }
// @beacon[
//   id=opc-pane@wireReplyAdmission,
//   slice_labels=opc-pane,opc-composer,
//   kind=ast,
//   comment=Forward desktop main Send and the OpenCode first message synchronously with identical arguments this and result. Track their in-flight completion and any unresolved durable main Send (pendingConversationSend or openCodeManagerApi().pending, exempting a confirmed queued Claude steer as paintSendCue and composer-delivery do) so the core keeps a later Reply Waiting until delivery or release settles on the ordinary renderTarget repaint; a first message also releases when its checked release clears state.sending. Also repaint renderTarget whenever the core's sendingNow flips so Send and Refine-and-Send stay disabled while a core Reply owns the page Send slot. No main words owner transport or timer changes.,
// ]
function wireReplyAdmission() {
  if (replyAdmissionWired) return;
  const track = (result, released) => {
    const settled = Promise.allSettled(desktopSendCompletion ? [desktopSendCompletion, result] : [result]);
    const completion = released ? Promise.race([settled, released]) : settled;
    desktopSendCompletion = completion;
    completion.then(() => { if (desktopSendCompletion === completion) desktopSendCompletion = null; });
  };
  const original = send, opening = sendOpeningOpenCode;
  send = function (...args) {
    const result = original.apply(this, args);
    track(result);
    return result;
  };
  sendOpeningOpenCode = function (...args) {
    const result = opening.apply(this, args);
    // A checked release retires the first message's page Send before its HTTP settles; the repaint after it wakes this.
    track(result, (async () => { while (state.sending) await new Promise(wake => replySendWaiters.add(wake)); })());
    return result;
  };
  replyAdmissionWired = true;
  const c = opcComposer.get();
  c.registerAdmission(() => {
    if (desktopSendCompletion) return desktopSendCompletion;
    let prior = null;
    try {
      prior = state.backend === 'claude' && state.ocManagerTarget
        ? openCodeManagerApi()?.pending?.(state.ocManagerTarget)
        : state.backend === 'claude' && state.claudeTarget && !reconnectableManager(state.claudeTarget) && typeof pendingConversationSend === 'function'
          ? pendingConversationSend(state.claudeTarget) : null;
    } catch (_) { prior = null; }
    // A confirmed queued steer already waits at the Manager (paintSendCue's own exemption, app.js:1163);
    // a later Reply steers behind it. An accepted-but-unacknowledged Send still holds the slot.
    if (prior && prior.steer && prior.receipt?.queued && !prior.uncertain && !prior.receipt?.cancelled) prior = null;
    return prior ? new Promise(wake => replySendWaiters.add(wake)) : null;
  });
  let coreWasSending = !!c.state().sendingNow;
  c.subscribe(s => {
    const busy = !!s.sendingNow;
    if (busy !== coreWasSending) { coreWasSending = busy; if (typeof renderTarget === 'function') renderTarget(); }
  });
}

let lastCurrentManager = null;
// @beacon[
//   id=opc-pane@olderManagerView,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=The older-Manager banner's read-only facts follow the validated Send target rather than the viewed conversation. The current Manager comes from the sessions frame; Programs on History keeps the last warning without a button. Pending Send Refine control or selection offers nothing; otherwise only the unsent draft or navigation is offered and delivered-message text is never read.,
// ]
function olderManagerView() {
  const lib = globalThis.opcOlderManager, oc = state.ocManagerTarget, t = state.claudeTarget;
  if (!lib || state.backend !== 'claude' || (!oc && !isClaudeManager() && !reconnectableManager())) return null;
  const read = currentManagerFrame()?.read(oc ? {sessionId: oc.sessionId} : {executionId: t.executionId}) || null;
  if (read) lastCurrentManager = read;
  const info = read || (lastCurrentManager && {...lastCurrentManager, sendable: false, targetNames: null});
  const verdict = info && lib.judge(managerOrder(), info.targetNames || [oc ? state.ocManager?.title : t.title], info.names);
  if (!verdict) return null;
  const active = drafts ? drafts.activeId() : null, draft = $('transcript').value;
  let unresolved = true;
  try {
    unresolved = !!(oc ? openCodeManagerApi().pending(oc) : pendingConversationSend(t));
  } catch (_) { /* an unreadable journal offers nothing; its own warning stands */ }
  const busy = unresolved || !!(state.sending || state.refineAbort || jobs.size || state.claudeControlSending || state.targetValidationAbort || state.pendingTarget || drafts?.live(active)?.mark === 'sending');
  return {verdict, info, choice: lib.offer({draft, busy})};
}
function renderOlderManager() {
  globalThis.opcReply?.refreshDestination?.();
  const lib = globalThis.opcOlderManager, node = $('older-manager');
  if (!lib || !node) return;
  // Under this width the full names take more lines than the warning is worth; the numbers say it.
  const compact = ($('dictation-area')?.clientWidth || 0) < 420;
  if (state.managerMove) { lib.paint(node, lib.words(state.managerMove, null, {compact, moving: true})); return; }
  const view = olderManagerView();
  lib.paint(node, view && lib.words(view.verdict, view.info.sendable ? view.choice : null, {compact}));
}
// @beacon[
//   id=opc-pane@moveToCurrentManager,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=The older-Manager banner selects the current Manager through its row's openCurrentManager path, whose own deliberate choice retires the older target for new Sends at once through the frame's bridge; nothing is revoked or awaited here. It says so when that press left no pending choice, then calls ordinary send() only for the unsent draft, which waits for the pending choice; an empty box navigates without sending or staging anything. The existing move lock and draft-change check remain; completion leaves Reply note hosts and newer focused controls alone.,
// ]
async function moveToCurrentManager() {
  const view = state.managerMove ? null : olderManagerView();
  if (!view?.choice || !view.info.sendable) return;
  const {choice, info, verdict} = view;
  const id = drafts ? drafts.activeId() : null;
  state.managerMove = verdict; renderOlderManager();
  const focused = document.activeElement; // after the moving button's own synchronous disable/blur
  try {
    const text = choice.kind === 'go' ? null : draftText(id);
    if (!currentManagerFrame()?.open(info.id)) throw new Error('it could not be opened');
    if (!state.pendingTarget) throw new Error('it could not be selected');
    if (choice.kind === 'go') return;
    if (draftText(id) !== text) throw new Error('the text changed while moving');
    await send(id);
  } catch (e) {
    status('Not moved to Manager-Session-' + verdict.current + ': ' + e.message + ' · your words are kept', 'err');
  } finally {
    state.managerMove = null; renderOlderManager();
    if (!windowOverBox() && document.activeElement === focused) $('transcript').focus({preventScroll: true});
  }
}

function renderTarget() {
  for (const wake of replySendWaiters) wake(); replySendWaiters.clear();
  const native = state.backend === 'claude';
  // A healthy pending choice is the destination Send will wait for, so only its own failure disables Send.
  const choosing = !!state.pendingTarget && !state.pendingTarget.failed;
  paintSendCue();
  if (globalThis.opcOlderManager) renderOlderManager();
  renderClaudeLayout(native);
  $('backend-select').value = native ? 'claude' : 'opencode';
  $('target-select').disabled = native;
  if (native && state.ocManagerTarget) {
    const t=state.ocManagerTarget, api=openCodeManagerApi(); let pending=null;
    try { pending=api.pending(t); } catch (e) { state.ocManagerError=e.message; }
    $('send-btn').disabled=!!(state.sending || coreSending() || state.refineAbort || (!choosing && state.targetValidationAbort) || pending);
    if ($('refine-send-btn')) $('refine-send-btn').disabled=$('send-btn').disabled;  // Refine and Send is a Send: available when Send is
    if (!state.refineAbort) $('refine-btn').disabled=!!state.targetValidationAbort && ls.get(K.nativeNoContext,'false') !== 'true';
    $('native-context-choice').hidden=false; $('native-no-context').checked=ls.get(K.nativeNoContext,'false') === 'true';
    $('claude-reselect').hidden=true;
    const pill=$('target-pill'); pill.className='pill pill-manual';
    pill.textContent='OpenCode · Manager · '+(state.ocManager?.title || t.sessionId);
    pill.title=t.sessionId+'\n'+(state.ocManager?.directory || '')+'\nTargetRevision '+state.targetRevision;
    if (ls.get(K.nativeNoContext,'false') === 'true') $('ctx-info').textContent='Conversation context omitted by explicit choice';
    else if (state.ctx?.backend !== 'opencode') $('ctx-info').textContent='— · refresh OpenCode main conversation context';
    renderClaudeManager(); renderNewManager(); paintDetailsSummary(); return;
  }
  $('send-btn').disabled = !!(!!state.sending || coreSending() || !!state.refineAbort ||
   (native && ((!choosing && ((!isClaudeManager() && !reconnectableManager()) || !!state.targetValidationAbort || !!state.claudeTargetError || (pendingConversationSend() && !reconnectableManager()))) || !!state.pendingTarget?.failed || !!state.claudeJournalError || !!state.claudeControlSending)));
  if ($('refine-send-btn')) $('refine-send-btn').disabled = $('send-btn').disabled;  // Refine and Send is a Send: available when Send is
  if (!state.refineAbort) $('refine-btn').disabled = native && (!state.claudeTarget || !!state.targetValidationAbort || !!state.pendingTarget) && ls.get(K.nativeNoContext, 'false') !== 'true';
  $('native-context-choice').hidden = !native;
  $('native-no-context').checked = ls.get(K.nativeNoContext, 'false') === 'true';
  renderClaudeManager(); renderNewManager();
  const reselect = $('claude-reselect');
  if (reselect) { reselect.hidden = !native || (!state.claudeReselect && !state.claudeSuccessor); reselect.disabled = !!state.sending || !!state.refineAbort || !!state.claudeControlSending;
    reselect.textContent = state.claudeSuccessor ? 'Select live Manager: '+state.claudeSuccessor.title : 'Reconnect to selected Manager'; }
  const pill = $('target-pill');
  if (native) {
    const t = state.claudeTarget;
    pill.className = 'pill pill-manual';
    // Round 9a: name only (the UUID and source are on hover); the status text shows only while
    // it is not plain "Ready", which the title bar's status already says.
    const ready = !!t && isClaudeManager() && !state.claudeTargetError && !state.targetValidationAbort;
    pill.textContent = 'Claude · ' + (t ? (t.role ? t.role + ' · ' : 'history · ') + t.title : 'no validated target') + (ready ? '' : ' · ' + state.nativeTargetStatus);
    pill.title = t ? [t.title + ' · ' + state.nativeTargetStatus,t.uuid,t.source,t.sessionRef,t.scopeRef,t.leafRef,t.fileEpoch,'TargetRevision '+state.targetRevision].join('\n') : state.nativeTargetStatus;
    if (ls.get(K.nativeNoContext, 'false') === 'true') $('ctx-info').textContent = 'Conversation context omitted by explicit choice';
    else if (!state.ctx || state.ctx.backend !== 'claude') $('ctx-info').textContent = '— · select a main Claude target / refresh context';
    paintDetailsSummary(); return;
  }
  const t = state.target;
  if (!t) {
    pill.className = 'pill pill-none';
    // A fresh report with no session is not silence: either none is open, or CodeNomad's page
    // changed under the watcher's selectors (read on 0.20.1). Say so rather than "silent".
    const reporting = state.watcher && state.watcher.age_s !== null && state.watcher.age_s < 45;
    pill.textContent = ls.get(K.targetMode, 'follow') !== 'follow' ? 'OpenCode · no session' :
      reporting ? 'OpenCode · no session (the CodeNomad watcher sees none it recognises; if one is open, CodeNomad may have changed)' :
      'OpenCode · no session (CodeNomad watcher silent)';
    paintDetailsSummary(); return;
  }
  const cls = { codenomad: 'pill-live', manual: 'pill-manual', stale: 'pill-stale' }[state.targetSource] || 'pill-none';
  const how = { codenomad: 'following CodeNomad', manual: 'picked by hand', stale: 'CodeNomad watcher silent: last known' }[state.targetSource] || '';
  pill.className = 'pill ' + cls;
  pill.textContent = 'OpenCode · ' + (['manager', 'manager-gpt'].includes(t.agent) ? '🛰️ ' : (t.agent ? '⚠ ' + t.agent + ' · ' : '')) + t.title + ' · ' + t.id + ' · ' + how;
  pill.title = t.id + '\n' + how + (t.model ? '\n' + t.model.providerID + '/' + t.model.id + (t.model.variant ? ' · ' + t.model.variant : '') : '');
  paintDetailsSummary();
}

// ---------------------------------------------------------------- context from the conversation
// The shared setting: whole conversation unless Budgeted history was explicitly chosen. Any other stored value
// (an old or invalid one) reads as the default rather than blocking Refine. One resolver, one rule.
function refineHistoryMode() { return refineResolved().historyMode; }
// Optional cache-placement metadata, not conversation authority. The core validates end offsets
// and falls back to text-only partitioning if they are missing/malformed; the text still Refines.
function readHistoryBoundaries(value) { return Array.isArray(value) ? value : []; }
// One page-side context service, made on first use. It holds transports only: every read it is asked
// for goes to the network, so context grown by new chat, or a conversation that once answered
// "unavailable", is read fresh for each job.
let contextServiceInstance = null;
function contextService() {
  return contextServiceInstance || (contextServiceInstance = opcContextService.create({claude: desktopClaudeTransport}));
}
// The desktop's Claude transport: today's two Claude reads in one function. A context read keeps its
// 8 MiB cap and its claudeReadError (status, the server's status word and the body); a pin read also
// answers the validated target the desktop compares, exactly as fetchClaudeTarget did.
async function desktopClaudeTransport(url, {signal, pin} = {}) {
  const resp = await fetch(url, {signal, cache:'no-store'});
  const text = await resp.text();
  if (utf8len(text) > 8*1024*1024) throw new Error(pin ? 'native target response exceeds limit' : 'Claude context response exceeds limit; not cropped');
  const data = JSON.parse(text);
  if (!resp.ok) throw claudeReadError(resp, data, pin ? (data.message || data.error || 'HTTP ' + resp.status) : (data.error || 'Claude context HTTP ' + resp.status));
  return pin ? {...data, targetInfo:validatedClaudeTarget(data, new URLSearchParams(String(url).split('?')[1] || '').get('targetRef'))} : data;
}

// @beacon[
//   id=opc-pane@buildContext,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Freeze genuine Refine prose through the one context service, read fresh for this job: an OpenCode Manager through the guarded server context, a legacy OpenCode-mode session through the plain server history loop, and Claude through the one prose rule with its frozen target and revision. A Claude refusal carries its HTTP status and server word (claudeReadError), so a dead handle is recognisable (refineTargetLost).,
// ]
async function buildContext(sid, signal) {
  const mode = refineHistoryMode();
  // resolved 5–400 KiB; an invalid saved value runs with the shared default and is marked
  const choice = {mode, budgetBytes: refineResolved().budget * 1024};
  if (sid?.target?.backend === 'opencode') {
    const ctx=await openCodeManagerApi().context(sid.target,mode,choice.budgetBytes,signal);
    if (!sameRefineTarget(sid)) throw new Error('OpenCode context target changed; original retained');
    return ctx;
  }
  if (sid && typeof sid === 'object' && sid.backend === 'claude') {
    const frozen = sid, t = frozen.target;
    if (!t || t.scope !== 'main') throw new Error('Claude Refine requires a validated main history target; or explicitly choose no conversation context');
    // A whole long Manager conversation can take longer than 12 s to read; past the budget the read says so,
    // never a raw browser abort ("signal is aborted without reason" / "Fetch is aborted").
    const READ_MS = 60000, timedOut = () => new Error('Claude context read timed out after ' + READ_MS / 1000 + ' s (a very long conversation or a busy host); original retained');
    const ctrl = new AbortController(), timeout = setTimeout(()=>ctrl.abort(),READ_MS);
    const cancel = () => ctrl.abort();
    signal?.addEventListener('abort', cancel, {once:true});
    if (signal?.aborted) ctrl.abort();
    try {
      const ctx = await contextService().readConversation({backend:hostBackendOf(t), target:t, targetRevision:frozen.targetRevision}, choice, {signal:ctrl.signal});
      if (ctrl.signal.aborted) throw timedOut();
      const historyBoundaries = readHistoryBoundaries(ctx.historyBoundaries);
      if (!sameRefineTarget(frozen)) throw new Error('Claude context target changed; original retained');
      return {...ctx, historyMode:mode, historyBoundaries, at:new Date(ctx.readAt)};
    } catch (e) {
      if (ctrl.signal.aborted && !signal?.aborted && e?.name === 'AbortError') throw timedOut();
      throw e;
    } finally { clearTimeout(timeout); signal?.removeEventListener('abort', cancel); }
  }
  // The legacy OpenCode-mode target: a plain-session form of the same server history loop.
  return contextService().readConversation({backend:'opencode-session', sessionId:sid}, choice);
}

// Rows a replay diagnostic kept out of the context: named on the context line, never silent.
function replayExclusions(ctx) {
  const n = Array.isArray(ctx?.exclusions) ? ctx.exclusions.filter(e => e?.kind === 'replay_diagnostic').length : 0;
  return n ? ' · ' + n + ' left out (replay diagnostic)' : '';
}
async function refreshContext(announce = true) {
  if (state.backend === 'claude') {
    const frozen = freezeRefineTarget();
    if (frozen.noContext) { state.ctx = null; renderTarget(); return null; }
    try {
      const ctx = await buildContext(frozen);
      if (!sameRefineTarget(frozen)) throw new Error('Claude context target changed');
      state.ctx = ctx;
      $('ctx-info').textContent = kb(ctx.bytes) + ' · ' + ctx.turns + ' prose turns · read ' + ctx.at.toLocaleTimeString() + replayExclusions(ctx);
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
    if (announce) status('context refreshed', 'ok');
    return ctx;
  } catch (e) {
    if (state.backend === 'claude' || state.targetRevision !== revision) return null;
    $('ctx-info').textContent = 'context failed: ' + e.message;
    return null;
  }
}

// ---------------------------------------------------------------- Refine (ported from the TypingMind widget)
// Thin delegates to the one resolver (refine-settings.js): no local default table, fallback
// or validity rule remains in this page. An invalid saved value resolves to the shared
// default and is marked in the resolver's invalidFields (shown where it is edited, in
// What Refine sends, and in the outcome line) — never a throw or a refusal.
function getProvider() { return refineResolved().provider; }
function getModels(p) { return opcRefineResolver.catalogueFor(settingsStorage, p).catalogue; }
function getModel(p) { return opcRefineResolver.modelFor(settingsStorage, p).model; }
function getThink() { return opcRefineResolver.thinkingFor(settingsStorage).thinking; }
function paintComposerWarning(level = getThink()) {
  opcRefineCore.thinkingWarning(level, $('refine-btn'), $('ras-refine'), $('ras-break'));
  opcRefineCore.thinkingWarning(state.refineAbort ? '' : level, $('refine-send-btn'));
}
// The higher levels think longer before the first word: give them a longer initial Refine deadline (+30s still adds).
function refineDeadlineMs(level = getThink()) { return { xhigh: 240000, max: 360000 }[level] || 120000; }
function refineOutputPolicy(p, model) {
  return opcRefineCore.refineOutputPolicy(p, model);
}
// The saved cap when it is valid for this provider/model; otherwise the model's own
// default (marked invalid by the resolver, never a throw — the old refusal is gone).
function getOutputTokens(p = getProvider(), model = getModel(p)) {
  return opcRefineResolver.outputTokensFor(settingsStorage, p, model).outputTokens;
}
function renderOutputSettings() {
  const p = getProvider(), model = getModel(p), policy = refineOutputPolicy(p, model);
  const resolved = opcRefineResolver.outputTokensFor(settingsStorage, p, model);
  const el = $('output-tokens'), saved = ls.get(K.outputTokens);
  if (policy) {
    el.max = String(policy.maxTokens);
    el.value = saved === null ? String(policy.defaultTokens) : saved;
    $('output-note').textContent = (saved === null ? 'Model default: ' : 'Explicit override (preserved): ')
      + 'default ' + policy.defaultTokens + ', allowed up to ' + policy.maxTokens + ' tokens. Thinking may share this cap; fixed Claude thinking is added separately. Actual generated tokens cost money; incomplete output never replaces input.'
      + (resolved.invalid ? ' ⚠ ' + resolved.invalid : '');
    return;
  }
  // No catalog: no invented cap and no upper clamp. The field stays freely editable; a typed whole number
  // of 1024 or more is saved verbatim and reaches the provider unchanged once the catalog answers again.
  if (typeof el.removeAttribute === 'function') el.removeAttribute('max');
  el.value = saved === null ? '' : saved;
  $('output-note').textContent = 'No catalog default or ceiling is known: a saved whole number of 1024 or more is used unchanged, including while the catalog is unavailable.'
    + (resolved.invalid ? ' ⚠ ' + resolved.invalid : '');
  paintModelCatalogHint($('output-note'));
}
function thinkClampFor(model, level) {
  return opcRefineCore.thinkClampFor(model, level);
}
function getPart(part) {
  return opcRefineResolver.readPart(settingsStorage, part).text;
}
function substitute(text, map) { let out = text; for (const k in map) out = out.split(k).join(map[k]); return out; }
function refineSelectionContext(full, start, end) {
  // The unsent draft around a selection: everything before it and everything after it, never mixed
  // with chat history. Whitespace-only sides are omitted; each side is cropped only past
  // REFINE_DRAFT_LIMIT, keeping the end nearest the selection (before: its tail; after: its head).
  const prefix = full.substring(0, start), suffix = full.substring(end);
  let draftBefore = prefix.trim() ? prefix : '', draftAfter = suffix.trim() ? suffix : '';
  if (utf8len(draftBefore) > REFINE_DRAFT_LIMIT) draftBefore = '…' + utf8Tail(draftBefore, REFINE_DRAFT_LIMIT - utf8len('…'));
  if (utf8len(draftAfter) > REFINE_DRAFT_LIMIT) draftAfter = utf8Head(draftAfter, REFINE_DRAFT_LIMIT - utf8len('…')) + '…';
  return { draftBefore, draftAfter };
}
// The shared passage rule (opcRefineCore.passage) in this page's shape.
function passageOf(box, afterBreak) {
  const p = opcRefineCore.passage(box.value, box.selectionStart, box.selectionEnd, afterBreak);
  return { full: p.original, a: p.start, b: p.end, usingSel: p.usingSelection, ...(p.sinceBreak ? { sinceBreak: true } : {}), target: p.transcription };
}
// The passage Refine cleans: the box's selection, or the whole box when nothing is selected.
function refineSelection(box) { return passageOf(box, false); }
// RA&S's After --- uses opcRefineCore.passage with afterBreak, as the phone does.
function breakSelection(box) { return passageOf(box, true); }
// @beacon[
//   id=opc-pane@refineRequest,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=The one desktop Refine request assembly and preview through opcRefineCore.buildRequest. The optional doubt block is supplied only by an ElevenLabs dictated region; ordinary typed and Wispr requests retain their exact bytes and saved parts. History boundaries and draft surroundings stay unchanged.,
// ]
function refineRequest(full, a, b, usingSel, ctx, doubt = '') {
  const history = ctx && ctx.text.trim() ? ctx.text : '';
  // Chat history (already sent) and the unsent draft around a selection are separate read-only blocks.
  const { draftBefore, draftAfter } = usingSel ? refineSelectionContext(full, a, b) : { draftBefore: '', draftAfter: '' };
  const part = Object.fromEntries(PARTS.map((x) => [x.id, getPart(x)]));
  // Boundaries describe the history blocks (UTF-16 ends in history); they are empty whenever no history is sent.
  const historyBoundaries = history && Array.isArray(ctx?.historyBoundaries) ? ctx.historyBoundaries : [];
  return opcRefineCore.buildRequest({ transcription: full.substring(a, b), parts: part, history, historyBoundaries,
    draftBefore, draftAfter, ...(doubt ? { between: [{ text: doubt }] } : {}) });
}
function ensureKey(p) {
  let key = ls.get(K.key[p]);
  if (!key) {
    key = (prompt('Enter your ' + providerLabel(p) + ' API key (stored in this browser only):') || '').trim();
    if (key) ls.set(K.key[p], key);
  }
  return key || null;
}
function estimateAnthropicCost(model, usage) {
  return opcRefineCore.estimateAnthropicCost(model, usage);
}

function incompleteResponse(reason) {
  return opcRefineCore.incompleteResponse(reason);
}
function responseText(p, j) {
  return opcRefineCore.responseText(p, j);
}

async function readAnthropicStream(resp, ctrl) {
  return opcRefineCore.readAnthropicStream(resp, ctrl);
}

function refineCallOptions(p, model, apiKey, system, user, ctrl, anthropicUser, cacheKey) {
  return { provider: p, model, apiKey, system, user, controller: ctrl, anthropicUser, cacheKey, routerCache: true,
    // Preserve the PC's settings read on each existing retry, without page reads inside the core.
    get thinking() { return getThink(); }, get outputTokens() { return getOutputTokens(p, model); },
    deadline: () => ctrl?.end ?? state.refineTimeoutEnd };  // a draft's Refine keeps its own deadline (+30s included)
}
async function callOnce(p, model, apiKey, system, user, ctrl, anthropicUser, cacheKey) {
  return opcRefineCore.callOnce(refineCallOptions(p, model, apiKey, system, user, ctrl, anthropicUser, cacheKey));
}

async function callWithRetry(p, model, apiKey, system, user, ctrl, anthropicUser, cacheKey) {
  return opcRefineCore.callWithRetry(refineCallOptions(p, model, apiKey, system, user, ctrl, anthropicUser, cacheKey));
}
// A stable key per logical Refine target (never targetRef or host generation), so an Anthropic prompt cache
// survives a generation resume; a deliberate no-context Refine has its own key.
function refineCacheKey(frozen) {
  if (frozen.noContext) return 'no-context';
  if (frozen.target?.backend === 'opencode') return 'opencode:'+frozen.target.sessionId;
  if (frozen.backend === 'claude') { const t = frozen.target; return t ? hostBackendOf(t) + ':' + (t.executionId || t.uuid) : 'no-context'; }
  return frozen.target?.id ? 'opencode:' + frozen.target.id : 'no-context';
}

// @beacon[
//   id=opc-pane@opcRefineSettings,
//   slice_labels=opc-pane,
//   kind=span,
//   comment=This editor's Refine settings for Read Aloud in the conversation frame (sessions.js → read-aloud.js) and the note/reply engine: a thin delegate to the one resolver (opcRefineResolver.resolveRefineSettings) that adds only this page's API key, so the same persisted values give the same effective provider, model, thinking, output cap, history mode and budget on every surface; an invalid saved value arrives already resolved to the shared default, with invalidFields for the caller to state.,
// ]
globalThis.opcRefineSettings = () => {
  const r = refineResolved(), p = r.provider;
  return { provider: p, model: r.model, apiKey: ls.get(K.key[p]) || '', thinking: r.thinking,
    outputTokens: r.outputTokens, historyMode: r.historyMode, budgetKb: r.budget,
    invalidFields: r.invalidFields, provenance: r.provenance };
};
// @beacon-close[
//   id=opc-pane@opcRefineSettings,
// ]

function showRefineRunning(ctrl) {
  const slot = $('refine-slot');
  slot.innerHTML = '<button id="cancel-btn" class="btn btn-cancel">⏹ Cancel <span id="countdown">' + Math.floor(refineDeadlineMs() / 60000) + ':00</span></button> '
    + '<button id="plus30-btn" class="btn btn-quiet">+30s</button>';
  $('cancel-btn').onclick = () => { ctrl.reason_ = 'user'; ctrl.abort(); };
  $('plus30-btn').onclick = () => { if (ctrl.end) ctrl.end += 30000; state.refineTimeoutEnd += 30000; };
  paintComposerWarning();
  const tick = setInterval(() => {
    const el = $('countdown'), end = ctrl.end ?? state.refineTimeoutEnd;
    if (!el || !end || (ctrl.end && state.refineAbort !== ctrl)) return clearInterval(tick);
    const s = Math.max(0, Math.ceil((end - Date.now()) / 1000));
    el.textContent = Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0');
    el.style.color = s <= 30 && Math.floor(Date.now() / 500) % 2 ? 'var(--red)' : '';
  }, 250);
}
// Beneath a completed Refine's status line, at xhigh or max: the red reminder of that costly level; the next status replaces it.
function remindThinking(level) {
  const text = opcRefineCore.thinkingReminder(level), el = $('status');
  if (!text || typeof el.append !== 'function') return;
  // It goes the way of its line: under a quiet refined note, Status messages only (no toast); under a caveat or an error, in its toast.
  const line = document.createElement('span'); line.className = 'think-warn'; line.textContent = text; el.append(line);
}
function restoreRefineButton(label) {
  $('refine-slot').innerHTML = '<button id="refine-btn" class="btn btn-refine">' + (label || '✨ Refine') + '</button>';
  const b = $('refine-btn');
  b.onclick = refine;
  paintComposerWarning();
  if (label) { b.disabled = true; setTimeout(() => { b.innerHTML = '✨ Refine'; renderTarget(); }, 2000); }
}

// @beacon[
//   id=opc-pane@refine,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Desktop per-draft Refine waits for the shared model descriptor before resolving saved or catalog settings, then keeps the existing Manager-bound apply-or-park sequence. Optional forDraft names a captured dictated draft and exact region; only its Scribe doubt and echoed markers are processed. Exact-passage matching composition caret Undo deadlines target checks RA&S and the no-drafts fallback retain their owners. Dictated regions use the same jobs recovery and structure lane; missing metadata never blocks unrelated controls.,
// ]
async function refine(mode, passage, chainFocus, forDraft = null) {
  // RA&S passes 'send' and its passage (a click passes its event, Alt+R nothing): a stop then adds that nothing was sent.
  const chained = mode === 'send', unsent = chained ? ' · Refine & Send: nothing sent' : '';
  if (state.refineAbort) { state.refineAbort.reason_ = 'user'; state.refineAbort.abort(); return 'cancelled'; }
  // The catalog's own answer decides this Refine's model and output policy: a click waits for it rather than
  // reading an unhydrated resolver. A second click meanwhile still reads as Cancel, never as a second job.
  await globalThis.opcModelDescriptors?.ready?.();
  if (state.refineAbort) { state.refineAbort.reason_ = 'user'; state.refineAbort.abort(); return 'cancelled'; }
  if (state.sending) return status('a Send is running', 'err');
  if (state.backend === 'claude' && (state.targetValidationAbort || state.pendingTarget) && ls.get(K.nativeNoContext,'false') !== 'true') return status('Connecting to the selected Manager · original retained','info');
  // With drafts this job is bound to the conversation selected now: a later selection never retargets or stops it.
  const frozen = freezeRefineTarget(forDraft ? forDraft.id : undefined, true), targetRevision = frozen.targetRevision;
  if (frozen.backend === 'claude' && !frozen.target && !frozen.noContext) return status('Claude Refine unavailable: select a main history target or explicitly omit context; text retained', 'err');
  const box = $('transcript');
  const { full, a, b, usingSel, target, sinceBreak } = forDraft
    ? { full: forDraft.value, a: forDraft.start, b: forDraft.end, usingSel: forDraft.start > 0 || forDraft.end < forDraft.value.length,
      target: forDraft.value.slice(forDraft.start, forDraft.end) }
    : chained && passage === 'break' ? breakSelection(box) : refineSelection(box);
  const doubt = forDraft ? opcRefineCore.doubtedWords(target, forDraft.doubted) : '';
  if (!full.trim()) return status('nothing to refine' + unsent, 'err');
  if (!target.trim()) return status((sinceBreak ? 'nothing after the last break line (---, ... or …)' : 'the selection is empty') + unsent, 'err');
  const p = getProvider(), model = getModel(p);
  if (!model) return status('Refine unavailable: no model is saved for ' + providerLabel(p) + ' and the model catalog (/api/app/metadata) has not answered · Retry the catalog in Refine settings, or type a model there; text kept' + unsent, 'err');
  const apiKey = ensureKey(p);
  if (!apiKey) return;
  if (!retainOriginal(full, 'Refine')) return;
  const ctrl = new AbortController(), id = frozen.draftId ?? null;
  // A draft's own clipboard copies and notes: none while the box shows another draft (Dan is working there).
  const here = () => !drafts || id === drafts.activeId(), who = () => draftWho(id);
  if (drafts) {
    // In the background, per draft: the box stays editable, and only the
    // draft on screen shows its Cancel / +30s and holds Send (syncRefine makes it state.refineAbort).
    ctrl.end = Date.now() + refineDeadlineMs();
    jobs.set(id, ctrl); drafts.mark(id, 'refining'); syncRefine();
  } else {
    state.refineAbort = ctrl;
    state.refineTimeoutEnd = Date.now() + refineDeadlineMs();
    box.readOnly = true; $('send-btn').disabled = true;
    showRefineRunning(ctrl);
  }
  const focused = document.activeElement; // replacing the Refine button may itself have blurred it
  if (chainFocus) { chainFocus.element = focused; chainFocus.origin = frozen; } // RA&S's later Send keeps this witness and goes to this origin
  const t0 = Date.now();
  let doneLabel = null, outcome = 'failed';
  try {
    if (here()) await copyText(target);
    if (here()) status('reading context…', 'info', null, true);
    if (!sameRefineTarget(frozen, chained)) throw new Error('Refine target/draft changed; original retained');
    // The legacy session's context: its own read once it is no longer the one on screen (refreshContext reads the current one).
    const ctx = frozen.backend === 'claude' ? (frozen.noContext ? null : await buildContext(frozen, ctrl.signal)) :
      !frozen.target ? null : !frozen.origin || state.target?.id === frozen.target.id ? await refreshContext(false) :
      await buildContext(frozen.target.id).catch(() => null);
    await revalidateRefineTarget(frozen, ctrl.signal, ctx, chained);
    if (frozen.backend === 'claude' && ctx && selectedNow(frozen)) {
      state.ctx = ctx;
      $('ctx-info').textContent = kb(ctx.bytes) + ' · ' + ctx.turns + ' prose turns · ' + (usingSel ? 'conversation context read' : 'submitted context') + replayExclusions(ctx);
    }
    if (ctrl.signal.aborted) { const e = new Error('Refine canceled.'); e.userCanceled = true; throw e; }
    const request = refineRequest(full, a, b, usingSel, ctx, doubt);
    const { history, draftBefore, draftAfter } = request;
    // The one invalid-value policy stated in the outcome: substitutions the resolver made
    // (settings lines only, away from the focus/apply witnesses of this function).
    const substitutions = opcRefineResolver.substitutionNote(refineResolved());
    status(who() + '✨ refining ' + (sinceBreak ? 'after the last break line (---, ... or …)' : usingSel ? 'selection' : 'everything') + ' via ' + providerLabel(p) + ' · ' + model
      + ' · output cap ' + (getOutputTokens(p, model) ?? 'provider default') + ' tokens (thinking may share it)'
      + (usingSel ? ' · chat history ' + kb(utf8len(history)) + ' · draft before ' + kb(utf8len(draftBefore)) + ' · after ' + kb(utf8len(draftAfter))
        + (frozen.noContext ? ' · conversation context omitted by explicit choice' : '') :
        (ctx ? ' · context ' + kb(ctx.bytes) : frozen.backend === 'claude' ? ' · conversation context omitted by explicit choice' : ' · no context'))
      + (substitutions ? ' · ' + substitutions : ''), 'info', null, true);
    const res = await callWithRetry(p, model, apiKey, request.system, request.user, ctrl, request.anthropicUser, refineCacheKey(frozen)), think = getThink();
    const edited = () => !draftUnchanged(frozen) || draftText(id) !== full;
    const cleaned = opcRefineCore.unmarkDoubted((res.text || '').replace(/\s+$/, ''), doubt, target);
    if (!cleaned.trim()) throw incompleteResponse('empty text');
    if (ctrl.signal.aborted) { const e = new Error('Refine canceled.'); e.userCanceled = true; throw e; }
    const copied = here() ? await copyText(cleaned) : false;
    const orig = full.substring(a, b);
    // Match verbatim, including whitespace, and count overlapping occurrences too. Short snippets still park.
    const matchIn = text => {
      if (chained || typeof text !== 'string' || orig.trim().length < 80 || (orig.match(/\S+/g) || []).length < 12) return -1;
      const at = text.indexOf(orig);
      return at < 0 || text.indexOf(orig, at + 1) !== -1 ? -1 : at;
    };
    let targetValid = false;
    do {
      while (!chained && here() && state.draftComposing && !ctrl.signal.aborted) await waitForDraftComposition(box, ctrl.signal);
      if (edited() && matchIn(draftText(id)) < 0) break;  // today's park, including every edited RA&S
      try {
        // The target/pin must still hold, but the draft may change during this read. Re-read it only after all awaits.
        await revalidateRefineTarget(frozen, ctrl.signal, ctx, false);
        targetValid = true;
      } catch (err) {
        if (!edited()) throw err;
        targetValid = false;  // a stale target/pin or unavailable check never blesses an edited result
      }
    } while (targetValid && !chained && here() && state.draftComposing && !ctrl.signal.aborted);
    if (ctrl.signal.aborted) { const e = new Error('Refine canceled.'); e.userCanceled = true; throw e; }
    showCost(res.cost, res.estimated, Date.now() - t0, res.cache);
    // No await from this current-text read through replacement and storage: a Wispr paste cannot slip between them.
    const before = draftText(id), changed = edited();
    const at = changed && targetValid && sameRefineTarget(frozen) ? matchIn(before) : -1;
    let next = full.substring(0, a) + cleaned + full.substring(b);
    if (changed && at < 0) {
      // The passage cannot be applied: keep the edits and today's complete parked result.
      let parked = false;
      if (drafts?.get(id)) try { drafts.transition(id, { alt: { text: next, kind: 'refined' } }); drafts.mark(id, 'failed', 'Refine finished after an edit: its result is in the menu'); parked = true; } catch (_) {}
      status(who() + 'input changed meanwhile: original/result not applied' + (copied ? '; result on clipboard' : here() ? '; clipboard unavailable' : '')
        + (parked ? '; the result waits in the draft’s menu (hold its chip): Use Refine result' : '') + unsent, 'err');
      remindThinking(think);
      doneLabel = '⚠ Selection changed'; outcome = 'discarded';
    } else {
      let draftSaved = true;
      if (changed) next = before.substring(0, at) + cleaned + before.substring(at + orig.length);
      if (here()) {
        if (changed) {
          const { selectionStart, selectionEnd, selectionDirection, scrollTop, scrollLeft } = box, end = at + orig.length;
          const map = pos => pos <= at ? pos : pos >= end ? pos + cleaned.length - orig.length : at + cleaned.length;
          box.setRangeText(cleaned, at, end, 'preserve');
          // Native 'preserve' may select the replacement for a caret inside it. Both inside endpoints go to its end.
          box.setSelectionRange(map(selectionStart), map(selectionEnd), selectionDirection);
          box.scrollTop = scrollTop; box.scrollLeft = scrollLeft;
        } else if (forDraft) {
          opcDictationFlow.keepCaret(box, full, next, a, b);
        } else {
          box.value = next;
          if (!windowOverBox() && document.activeElement === focused) box.focus({ preventScroll: true });
          box.setSelectionRange(a, a + cleaned.length);
        }
        state.draftRevision++;
        draftSaved = saveDraft();
      }
      if (drafts) try { drafts.transition(id, { text: next, alt: { text: before, kind: 'original' } }); drafts.mark(id, chained ? null : 'refined'); } catch (_) { draftSaved = false; }
      status(who() + '✨ refined ✓' + (changed ? ' · result landed; your later edits were kept' : '') + ' · original ' + (drafts ? 'kept with the draft (hold its chip: Undo Refine)' : 'in recovery') + (copied || !here() ? '' : ' · clipboard unavailable')
        + (draftSaved ? '' : ' · refined draft NOT saved; keep page open/save externally'), draftSaved ? 'ok' : 'err', null, draftSaved && (copied || !here()));
      remindThinking(think);
      doneLabel = sinceBreak ? '✓ Refined after ---' : usingSel ? '✓ Replaced selection' : '✓ Refined'; outcome = 'applied';
    }
  } catch (err) {
    // A dead Manager handle (a server restart) starts recovery; the text stays and Dan runs Refine again, never automatically.
    const lost = err.userCanceled ? null : refineTargetLost(frozen, err);
    if (err.userCanceled) { status(who() + 'refine canceled' + unsent, 'info'); doneLabel = '✓ Canceled'; outcome = 'cancelled'; }
    else if (lost) { status(who() + 'Refine stopped: ' + lost + ' · reconnecting to it now · Refine again in a moment · text retained' + unsent, 'err'); doneLabel = '⟳ Reconnecting'; }
    else if (!err.claudeRead && (err.status === 401 || err.status === 403)) { ls.del(K.key[p]); status('API key rejected (' + err.status + '): cleared, refine again to re-enter it' + unsent, 'err'); }
    else { status(who() + 'refine failed: ' + err.message + unsent, 'err'); doneLabel = '✗ Failed'; }
    if (drafts && outcome !== 'cancelled') drafts.mark(id, 'failed', 'Refine stopped: ' + (lost ? lost + '; Refine again in a moment' : err.message));
  } finally {
    if (drafts) {
      jobs.delete(id); if (drafts.get(id)?.mark === 'refining') drafts.mark(id, null);
      syncRefine(here() ? doneLabel : null);
    } else {
      state.refineAbort = null; state.refineTimeoutEnd = null;
      box.readOnly = false; $('send-btn').disabled = state.backend === 'claude';
      restoreRefineButton(doneLabel);
      renderTarget();
    }
    // 🧱 A region Refine (a selection, or After ---) that applied: a structure pass follows once that draft is quiet
    // (desktopStructure); a whole-box Refine has already seen everything, so it triggers none.
    if (outcome === 'applied' && (usingSel || sinceBreak)) structure?.landed(id);
  }
  return outcome;
}

// 🧱 The desktop structure pass (startStructure) and the wait before a Send (sendGate).
let structure = null, sendGate = null, mainDictation = null;
// @beacon[
//   id=opc-pane@desktopDictation,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Add the shared microphone flow beside the desktop's existing Wispr input. Its captured draft id and region go to the optional forDraft seam on the ordinary Refine job; the existing text recovery and structure lane own all results. Finish runs a final pass only and never invokes Send. Draft holds last only while audio chunks drain.,
// ]
function startDictation() {
  const host = $('desktop-dictation');
  if (!host || !globalThis.opcDictationFlow || !globalThis.opcDictation?.create || mainDictation) return;
  mainDictation = opcDictationFlow.create({
    id: () => drafts ? drafts.activeId() : null, text: draftText,
    box: id => !drafts || id === drafts.activeId() ? $('transcript') : null,
    write: (id, text) => structureWrite(id, text, pos => pos),
    busy: id => jobs.has(id) || !!state.refineAbort || !!state.sending,
    refine: (id, region, doubted) => paneActivity('refine', () => refine(undefined, undefined, undefined, { id, ...region, doubted }))(),
    structure: () => structure, began: id => drafts?.hold(id), ended: id => drafts?.unhold(id),
    notice: (text, error) => status(text, error ? 'err' : 'info', null, !error),
  });
  host.append(mainDictation.controls);
}
// @beacon[
//   id=opc-pane@desktopStructure,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=The existing desktop structure lane and Send gate over the main drafts. Applied region Refines schedule idle passes and the shared microphone requests a final pass at Finish; chunk delivery excludes structure reads and apply. Requests keep the main Refine settings parts conversation deadline and cost owner. Caret flash Undo Send-now and Cancel-send retain their existing behavior. startStructure(clock) accepts the test clock.,
// ]
function startStructure(clock = {}) {
  structure = globalThis.opcStructure && globalThis.opcRefineCore ? opcStructure.lane({ active: () => drafts ? drafts.activeId() : null,
    text: draftText, busy: structureBusy, write: structureWrite, request: structureRequest, applied: structureApplied,
    say: (text, error) => status(text, error ? 'err' : 'info', null, !error), ...clock }) : null;
  sendGate = structure ? opcStructure.gate({ lane: structure, bar: structureBar, say: text => status(text, 'info', null, true),
    boxId: () => drafts ? drafts.activeId() : null,
    show: pending => { const x = $('structure-cancel'); if (x) x.hidden = !pending; }, ...clock }) : null;
}
function structureBusy(id) {
  return mainDictation?.busy(id) || jobs.has(id) || (!drafts && !!state.refineAbort) || !!state.sending || replySends.has(id) || drafts?.get(id)?.mark === 'sending';
}
async function structureRequest(id, text, signal) {
  await globalThis.opcModelDescriptors?.ready?.();
  const p = getProvider(), model = getModel(p), apiKey = ls.get(K.key[p]) || '';
  if (!model) throw new Error('Structure pass unavailable: no model is saved and the model catalog (/api/app/metadata) has not answered · Retry the catalog in Refine settings');
  if (!apiKey) throw new Error('no Refine key in this browser');
  const frozen = freezeRefineTarget(id, true);
  // A failed context read still runs the pass without it, as before; a dead Manager handle also starts recovery.
  const ctx = frozen.backend === 'claude' ? (frozen.noContext || !frozen.target ? null : await buildContext(frozen, signal).catch(e => { refineTargetLost(frozen, e); return null; }))
    : frozen.target ? await buildContext(frozen.target.id).catch(() => null) : null;
  const request = opcStructure.request({ parts: Object.fromEntries(PARTS.map((x) => [x.id, getPart(x)])), draft: text,
    history: ctx && ctx.text.trim() ? ctx.text : '', historyBoundaries: ctx && Array.isArray(ctx.historyBoundaries) ? ctx.historyBoundaries : [] });
  const ctrl = new AbortController(); ctrl.end = Date.now() + refineDeadlineMs();
  if (signal.aborted) ctrl.abort(); else signal.addEventListener('abort', () => ctrl.abort(), { once: true });
  const res = await callWithRetry(p, model, apiKey, request.system, request.user, ctrl, request.anthropicUser, 'structure:' + refineCacheKey(frozen));
  globalThis.opcRefineTotal?.add(res?.cost);
  return res;
}
// Applied edits keep the caret and selection; a box scrolled to its end stays there. A draft not on screen takes its text.
function structureWrite(id, text, map) {
  if (drafts && id !== drafts.activeId()) { drafts.setText(id, text); return; }
  const box = $('transcript'), a = box.selectionStart, b = box.selectionEnd, end = box.scrollHeight - box.clientHeight - box.scrollTop < 2, top = box.scrollTop;
  box.value = text; draftChanged(); saveDraft();
  if (map) box.setSelectionRange(map(a), map(b)); else box.setSelectionRange(text.length, text.length);
  box.scrollTop = end ? box.scrollHeight : top;
}
// #structure, between the box and the buttons: a Send's wait (~N s, Send now, ✕ Cancel send) or what a pass changed (↶).
function structureBar(text, { now = null, undo = false } = {}) {
  const bar = $('structure'); if (!bar) return;
  clearTimeout(structureBar.timer);
  bar.hidden = !text; $('structure-text').textContent = text || '';
  $('structure-now').hidden = !now; $('structure-now').onclick = now;
  $('structure-undo').hidden = !undo;
  if (undo) structureBar.timer = setTimeout(() => structureBar(''), 60000);
}
function structureApplied(id, info) {
  status(draftWho(id) + '🧱 Structure pass: ' + info.summary + (info.skipped.length ? ' (' + info.skipped.length + ' skipped)' : '') + '.', 'info', null, true);
  if (drafts && id !== drafts.activeId()) return;
  const box = $('transcript'); box.classList?.remove('structured'); void box.offsetWidth; box.classList?.add('structured');
  setTimeout(() => box.classList?.remove('structured'), 1600);
  structureBar('🧱 ' + info.summary, { undo: true });
}
// Send (its button and keys) waits for a pass running on its draft, then sends THAT draft by id (a draft switched to during
// the wait is not the one sent); its Manager is fixed here at the press with its draft. A second Send meanwhile is Send now.
function sendWithStructure() {
  const id = drafts ? drafts.activeId() : null;
  if (!sendGate) return send();
  const press = pressBinding();
  return sendGate.send(id, () => send(id ?? undefined, false, undefined, null, null, press));
}

// The core formats the provider's own reported cache tokens; routers report none, and undefined adds nothing.
function refineCacheSummary(cache) {
  return typeof opcRefineCore.cacheSummary === 'function' ? (opcRefineCore.cacheSummary(cache) || '') : '';
}
// The grand total under the Refine tab (K.totalCost, in #cost-info): every billed Refine call adds its cost once, the main
// box's through showCost, the Reply view's and the note windows' through opcRefineTotal.add (note-editor.js spent; a
// session note's window in the sessions frame reaches it as its parent's). The line keeps the main box's last call.
let costLast = '';
function addRefineTotal(cost) {
  let total = parseFloat(ls.get(K.totalCost, '0')) || 0;
  if (typeof cost === 'number' && !isNaN(cost)) { total += cost; ls.set(K.totalCost, String(total)); }
  return total;
}
function paintCostInfo(total) {
  if ($('cost-info')) $('cost-info').textContent = (costLast ? costLast + '   ' : '') + 'total: $' + total.toFixed(2);
}
function showCost(cost, estimated, ms, cache) {
  const total = addRefineTotal(cost);
  const c = typeof cost === 'number' ? (estimated ? '~$' : '$') + (cost < 0.01 ? cost.toFixed(5) : cost.toFixed(4)) : '—';
  const cacheLine = refineCacheSummary(cache);
  costLast = 'last: ' + c + ' · ' + (ms / 1000).toFixed(1) + 's' + (cacheLine ? ' · ' + cacheLine : '');
  paintCostInfo(total);
}
globalThis.opcRefineTotal = Object.freeze({ add(cost) { if (typeof cost === 'number' && !isNaN(cost)) paintCostInfo(addRefineTotal(cost)); } });

// @beacon[
//   id=opc-pane@showRefineView,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Read the current whole/budgeted context as Refine would (not an older cached selection), then show chat/draft surroundings or the exact Full prompt from refineRequest; open at the end and send nothing. If Reply or either note host covers the page when that read finishes, the native modal is not published, so its implicit focus cannot take the newer editor. Uncovered View still opens, including a missing context.,
// ]
async function showRefineView() {
  const ctx = await refreshContext(false);
  const noContext = state.backend === 'claude' && ls.get(K.nativeNoContext, 'false') === 'true';
  const missing = state.backend === 'claude' ? (noContext ? 'Conversation context omitted by explicit choice' : 'Context unavailable; required-context Refine is blocked') : '(no session)';
  const { full, a, b, usingSel, target } = refineSelection($('transcript'));
  const request = refineRequest(full, a, b, usingSel, ctx), p = getProvider();
  // showModal inerts the page and focuses the close button. An editor chosen while this read waited must keep the next words.
  if (windowOverBox()) return;
  $('ctx-dialog').showModal(); // Escape closes a modal dialog natively.
  opcRefineView.render($('ctx-body'), {
    mode: state.refineViewMode, history: ctx ? ctx.text : null, historyNote: missing,
    historyDetail: ctx ? ctx.turns + (state.backend === 'claude' ? ' prose turns' : ' turns (' + ctx.users + ' yours)') + ' · read ' + ctx.at.toLocaleTimeString() + replayExclusions(ctx) : '',
    usingSelection: usingSel, draftBefore: request.draftBefore, draftAfter: request.draftAfter,
    // A required context that could not be read blocks Refine, so there is no prompt to show.
    request: state.backend === 'claude' && !ctx && !noContext ? null : request, promptNote: missing,
    promptDetail: providerLabel(p) + ' · ' + getModel(p) + ' · thinking ' + getThink() + (target.trim() ? '' : ' · nothing to refine yet')
      + (() => { const note = opcRefineResolver.substitutionNote(refineResolved()); return note ? ' · ' + note : ''; })(),
  }, { historyId: 'ctx-pre', onMode: (mode) => { state.refineViewMode = mode; } });
}

// ---------------------------------------------------------------- Native Manager (separate from OpenCode)
function isClaudeManager(t = state.claudeTarget) {
  return !!t && t.source === 'host' && t.role === 'Manager' && hostExecutionMatches(t) &&
    Number.isSafeInteger(t.generation) && t.generation > 0 && t.capabilities?.nativeInput === true &&
    (hostBackendOf(t) === 'antigravity' || t.capabilities?.controls === true);
}
// @beacon[
//   id=opc-pane@reconnectableManager,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=A registered Manager conversation (Claude or Antigravity) with no live process (collected = sleeping, or proved ended) whose Send reconnects it; history, other roles and ownership-unknown never qualify.,
// ]
function reconnectableManager(t = state.claudeTarget) {
  if (t?.gone === true || (t === state.claudeTarget && state.claudeManager?.gone === true)) return false;
  return !!t && t.source === 'host' && t.role === 'Manager' && hostExecutionMatches(t) &&
    Number.isSafeInteger(t.generation) && t.generation > 0 &&
    (t.lifecycle === 'sleeping' || t.lifecycle === 'ended') && t.capabilities?.reconnect === true;
}
// The host answered but its Manager list did not in time (targetInfo.successorUnknown, [ap:BQKQDF] 116(a)): said only
// when no successor is named, and never as "no live Manager".
const SUCCESSOR_UNKNOWN_TEXT = 'The Claude host did not answer its Manager list in time (the list may still be building, or the host is slow), so the live Manager cannot be named yet; the list refreshes automatically.';
function sleepingManagerText(t) {
  return 'This Manager is sleeping (reconnects on Send).' +
    (t?.successor ? ' The live Manager is '+t.successor.title+'.' : t?.successorUnknown === true ? ' '+SUCCESSOR_UNKNOWN_TEXT : '');
}
function endedManagerText(t) {
  if (t?.gone === true) {
    return 'This Manager is gone (its records were forgotten); Send cannot resume it.' +
      (t?.successor ? ' The live Manager is '+t.successor.title+'.' : '');
  }
  if (t?.closedResumable === true) {
    return 'This Manager is closed · resumable (reconnects on Send).' +
      (t?.successor ? ' The live Manager is '+t.successor.title+'.' : t?.successorUnknown === true ? ' '+SUCCESSOR_UNKNOWN_TEXT : '');
  }
  // The host's own reason, in plain words, when Send cannot reconnect this conversation.
  if (t?.capabilities?.reconnect !== true && typeof t?.reconnectBlocked === 'string' && t.reconnectBlocked)
    return 'This Manager has ended and Send cannot reconnect it: '+t.reconnectBlocked+(t?.successor ? ' The live Manager is '+t.successor.title+'.' : '');
  if (t?.lifecycle === 'sleeping') return sleepingManagerText(t);
  return 'This Manager has ended. '+(t?.successor ? 'The live Manager is '+t.successor.title+'.' :
    t?.successorUnknown === true ? SUCCESSOR_UNKNOWN_TEXT : 'No live Manager in this workspace is ready yet; the list refreshes automatically.')+' Send to it reconnects the conversation.';
}
// ---------------------------------------------------------------- OpenCode Manager device adapter (the same editor/viewer)
let ocManagerJournal = null;
function openCodeManagerApi() {
  return ocManagerJournal ||= opcOpenCodeManager.create({prefix:'pane_manager_v1',reclaim:keep=>pruneClaudeJournals({all:true,keep})});
}
// @beacon[
//   id=opc-pane@acceptOpenCodeManager,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=GET-only root-Manager validation by full OpenCode id and server creation/directory witness, independent of inventory age; retarget revisions and direct-frame action order win, returning an older native launch's unsent opening to a draft before clearing its watch. The caller's origin ticket supplies the choice fence and expected revision; the default serves direct test calls only. Superseded validations publish nothing, and publishing clears only the choice the call began under.,
// ]
async function acceptOpenCodeManager(sid, expectedRevision=state.targetRevision, current=()=>true, revalidate=false, saved=null, fence=choiceTicket(expectedRevision)) {
  const {choice, epoch}=fence, mine={backend:'opencode', sessionId:sid};
  const belongs=()=>state.choiceEpoch === epoch && state.pendingTarget === choice && (!choice || sameIntent(choice.target, mine));
  if(!belongs()) throw supersededError();
  if (expectedRevision !== state.targetRevision) throw new Error('target revision changed; not applied');
  state.targetValidationAbort?.abort();
  const ctrl=new AbortController(), validation=++state.targetValidation;
  state.targetValidationAbort=ctrl; renderTarget();
  try {
    let data;
    try { data=await openCodeManagerApi().validate(sid,ctrl.signal); }
    catch(e) { if(!belongs() || validation !== state.targetValidation) throw supersededError(); throw e; }
    if(!belongs()) throw supersededError();
    if (saved && !openCodeManagerApi().same(saved,data.target)) throw new Error('Saved OpenCode Manager witness changed; select it deliberately');
    if (ctrl.signal.aborted || validation !== state.targetValidation || expectedRevision !== state.targetRevision || !current()) { const e=new Error('newer target action won; not applied'); e.superseded=true; throw e; }
    if (!revalidate) {
      ls.set(K.managerTarget,JSON.stringify({backend:'opencode',target:data.target,selection:crypto.randomUUID()}));
      ls.set(K.backend,'claude'); invalidateTarget(); state.backend='claude'; state.target=null;
      if (state.claudeLaunch) {
        if (state.claudeLaunch.opening) openingNotSent(state.claudeLaunch.opening, 'you chose an OpenCode Manager first');
        state.claudeLaunch=null; saveLaunch(null);
      } // explicit runtime selection wins over an older native launch
    }
    if (choice && state.pendingTarget === choice) state.pendingTarget = null;
    state.ocManagerTarget=data.target; state.ocManager=data; state.ocManagerError=null; state.ocManagerCatalog=null;
    state.claudeTargetError=null;
    state.nativeTargetStatus='Ready: sending directly to OpenCode Manager '+data.title;
    void loadOpenCodeManagerCatalog(data.target);
    return data.target;
  } finally { if (state.targetValidationAbort === ctrl) state.targetValidationAbort=null; renderTarget(); }
}
async function loadOpenCodeManagerCatalog(target=state.ocManagerTarget) {
  if (!target) return;
  try {
    const data=await openCodeManagerApi().request('manager-models?'+new URLSearchParams({id:target.sessionId}));
    if (openCodeManagerApi().same(target,state.ocManagerTarget)) { state.ocManagerCatalog=data.models; renderOpenCodeManager(true); }
  } catch (e) { if (openCodeManagerApi().same(target,state.ocManagerTarget)) state.ocManagerError='Model catalog: '+e.message; }
}
// @beacon[
//   id=opc-pane@fillOpenCodeModels,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Desktop launch and existing Manager model choices use the shared filter subscription labels and saved/recent order while keeping provider/model option values and catalog thinking levels; saved thinking is restored only when choosing its model.,
// ]
function fillOpenCodeModels(select, variants, catalog, model=null) {
  if (!select || !variants) return;
  const key=m=>m.providerID+'/'+m.id;
  const chosen=model ? key(model) : select.value;
  const picker=globalThis.opcModelPicker?.mount(select,{
    changed:()=>fillOpenCodeModels(select,variants,select.id === 'opencode-new-model' ? state.ocLaunchCatalog : state.ocManagerCatalog),
  });
  if (picker && variants.dataset.pickerWired !== '1') {
    variants.addEventListener('change',()=>picker.hold()); variants.dataset.pickerWired='1';
  }
  if (catalog && picker) picker.update(catalog,model);
  else if (catalog) {
    select.replaceChildren(...catalog.map(m=>new Option(key(m)+(m.name && m.name !== m.id ? ' · '+m.name : ''),key(m))));
    if ([...select.options].some(o=>o.value === chosen)) select.value=chosen;
  }
  const hit=(catalog || []).find(m=>key(m) === select.value), previous=variants.value;
  if (picker && !hit) return;  // Filtering is not a new thinking choice.
  const levels=Array.isArray(hit?.variants) ? hit.variants : Object.keys(hit?.variants || {});
  variants.replaceChildren(new Option('Default',''),...levels.map(v=>new Option(v,v)));
  const saved=select.dataset?.variantModel !== select.value || picker?.canDefault() ? picker?.preferredVariant() : null;
  variants.value=model && key(model) === select.value ? model.variant || '' : saved ?? (levels.includes(previous) ? previous : '');
  if (select.dataset) select.dataset.variantModel=select.value;
}
function selectedOpenCodeModel(select,variants) {
  const value=select?.value || '', slash=value.indexOf('/');
  if (slash<1) throw new Error('Choose a catalog model');
  return {providerID:value.slice(0,slash),id:value.slice(slash+1),...(variants?.value ? {variant:variants.value} : {})};
}
// An OpenCode Manager's model and thinking as its session reads them back: its status line, and the closed details' first line.
function openCodeEffective(model) {
  return model ? model.providerID+'/'+model.id+' · thinking '+(model.variant || 'Default')+' · session readback' : 'Model readback unknown';
}
function renderOpenCodeManager(fresh=false) {
  const t=state.ocManagerTarget, panel=$('opencode-manager-panel'); if (!t || !panel) return;
  const data=state.ocManager, model=data?.model;
  $('opencode-effective').textContent=openCodeEffective(model)+' · affects future calls, not a running call';
  $('opencode-context').textContent=opcOpenCodeManager.contextLabel(data?.context);
  $('opencode-observation').textContent=(data?.busy === true ? 'Working · Send steers at the next step boundary' : data?.busy === false ? 'Idle · Send goes directly to this Manager' : 'Activity unknown · Send remains available')+
    (state.ocManagerError ? ' · '+state.ocManagerError : '');
  const quick=$('claude-interrupt-now'); if (quick) { quick.hidden=false; quick.disabled=false; quick.classList?.toggle('busy',data?.busy === true); quick.title='Interrupt this OpenCode Manager once; your draft stays'; }
  const choices=t.sessionId+'/'+t.witness;
  if (state.ocManagerCatalog && (fresh || $('opencode-model').dataset.target !== choices)) {
    fillOpenCodeModels($('opencode-model'),$('opencode-variant'),state.ocManagerCatalog,model);
    $('opencode-model').dataset.target=choices;
  }
  let pending=null; try { pending=openCodeManagerApi().pending(t); } catch (e) { state.ocManagerError=e.message; }
  $('opencode-send-release').hidden=state.backend !== 'claude' || !pending; $('opencode-send-release').disabled=false;
  paintDetailsSummary();
}
// @beacon[
//   id=opc-pane@releaseOpenCodeSend,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Explains the exact held OpenCode operation and durably releases it, retiring only its matching page-local in-flight Send owner before repaint wakes Reply. The HTTP observation may remain outstanding; originals/receipts remain without cancellation or resend.,
// ]
async function releaseOpenCodeSend() {
  const api=openCodeManagerApi(), op=api.pending(state.ocManagerTarget); if (!op) return;
  if (!await opcStatusToast.confirmHeldSend({identity:'OpenCode · '+(state.ocManager?.title || op.intent.target.sessionId)+
      ' · '+op.intent.target.sessionId+' · operation '+op.operationId+(op.nativeId ? ' · message '+op.nativeId : ''),
      reason:op.error || op.receipt?.detail || op.receipt?.state || 'Delivery receipt unresolved.'})) return;
  try {
    api.release(op);
    if (state.sending?.operationId === op.operationId) state.sending=false;
    status('OpenCode local Send hold released after your check · original and receipts retained; never resent; host work is not cancelled','info'); renderTarget();
  }
  catch (e) { status('Release not recorded: '+e.message+' · original retained','err'); }
}
// @beacon[
//   id=opc-pane@applyOpenCodeSendReceipt,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Exact native pending/delivered evidence clears only the unchanged desktop page/target/draft and persisted markers (with drafts: its own id/revision; an origin-bound Send's draft whatever is selected now); never after checked release, local non-send or reload. Originals and old-target evidence stay, no second Send. Exact evidence lights the cue; a cleared draft stays quiet and a sent-but-kept draft toasts.,
// ]
function applyOpenCodeSendReceipt(record) {
  const api=openCodeManagerApi();
  if (record.releasedAt || record.notSent || !api.acknowledged(record) || record.handledAck) return record;
  if (api.same(record.intent.target,state.ocManagerTarget)) sendCueDelivered();
  const original=record.intent.original, frozen=record.frozen;
  let note='Exact '+record.receipt.state+' receipt · original retained';
  // With drafts the sent draft's own revision is the witness (a switch rewrites the page's saved-draft marker); an origin-bound
  // Send's draft clears by that identity whatever is selected now.
  const unchanged=frozen && sameRefineTarget(frozen,true) && draftText(frozen.draftId) === original &&
    (frozen.origin || record.savedTarget === ls.get(K.managerTarget)) && (drafts && frozen.draftId ? true : record.savedDraft === ls.get(K.managerDraft));
  if (unchanged && !record.draftSaveFailed) {
    try {
      ls.set(K.lastSent,record.intent.submitted);
      if (clearSentDraft(frozen,original)) note+=' · unchanged draft cleared';
      else note+=' · stored draft changed; kept';
    } catch (e) { note+=' · draft kept: '+e.message; }
  } else note+=' · draft/page/target changed; retained draft WAS sent, do not resend';
  if (drafts && frozen?.draftId && !/draft cleared/.test(note)) drafts.clearLive(frozen.draftId);
  record=api.save({...record,handledAck:true,note});
  if (api.same(record.intent.target,state.ocManagerTarget) && frozen?.targetRevision === state.targetRevision)
    status('OpenCode '+note,'ok','opencode:'+record.operationId,/draft cleared/.test(note));
  return record;
}
// @beacon[
//   id=opc-pane@sendOpenCodeManager,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Desktop OpenCode Send validates the captured Manager and draft before one journal and execute. Release and exact receipts still own clearing. Return a stop or unconfirmed delivery to the staged Reply without retrying.,
// ]
async function sendOpenCodeManager(id=drafts ? drafts.activeId() : null, origin=null, replyCurrent=null) {
  const api=openCodeManagerApi(), original=draftText(id) ?? '';
  if (!original.trim()) return sendStopped('nothing to send');
  if (state.refineAbort && (!drafts || id === drafts.activeId())) return sendStopped('a Refine is still running on this draft');
  if (state.sending) return sendStopped('another Send was in flight; wait for it to settle');
  if (state.targetValidationAbort && (!origin || selectedNow(origin))) return sendStopped('the selected Manager is still connecting','info');
  const frozen=origin || freezeRefineTarget(id), target=frozen.target;
  let prior;
  try { prior=api.pending(target); }
  catch (e) { return sendStopped('OpenCode recovery: '+e.message+' · draft kept; nothing sent'); }
  if (prior) {
    try {
      prior=await api.poll(prior); applyOpenCodeSendReceipt(prior);
      if (api.pending(target)) return sendStopped('the earlier OpenCode Send is unresolved; query its receipt or use I checked — release it','info');
    } catch (e) { return sendStopped('could not check the earlier OpenCode Send: '+e.message); }
  }
  // The page's saved draft is the box's; a draft sent from the background is already stored as itself.
  let draftSaved=true; if (!drafts || id === drafts.activeId()) { clearTimeout(draftTimer); draftSaved=saveDraft(); }
  const flight={operationId:null}; state.sending=flight; renderTarget();
  let executing=false, record;
  try {
    const observed=await api.validate(target.sessionId);
    if (!api.same(observed.target,target) || !sameRefineTarget(frozen,true) || draftText(id) !== original || replyCurrent && !replyCurrent()) throw new Error('Manager or draft changed; nothing sent');
    record=await api.begin('send',{target,original,submitted:original.trim(),delivery:'steer'},
      {frozen,savedTarget:ls.get(K.managerTarget),savedDraft:ls.get(K.managerDraft),draftSaveFailed:!draftSaved});
    flight.operationId=record.operationId;
    if (!sameRefineTarget(frozen,true) || draftText(id) !== original || replyCurrent && !replyCurrent()) throw new Error('Manager or draft changed before POST; not sent');
    drafts?.mark(id,'sending'); renderTarget();
    executing=true;
    const result=await api.execute(record);
    if (result.releasedAt) return;
    if (result.notSent) { drafts?.mark(id,'failed','Not sent: '+result.notSent.reason); return sendStopped(draftWho(id)+'OpenCode not sent: '+result.notSent.reason+' · draft and original retained'); }
    if (api.acknowledged(result)) applyOpenCodeSendReceipt(result);
    // Accepted or prepared is waiting for its evidence (the box shows it on its way); anything else is Dan's to see.
    else status(draftWho(id)+'OpenCode Send '+(result.receipt?.state || 'uncertain')+' · full original retained; querying this id only','info','opencode:'+result.operationId,
      ['accepted','prepared'].includes(result.receipt?.state));
    if (['failed','conflict','uncertain'].includes(result.receipt?.state) || !result.receipt && result.phase === 'uncertain')
      return { reason: result.error || result.receipt?.detail || 'OpenCode did not confirm delivery', uncertain: true };
  } catch (e) {
    if (!executing) {
      if (record) try { record=api.notSent(record,e.message); } catch (_) { /* keep the original journal and visible words */ }
      if (record?.releasedAt || state.sending !== flight) return;
      drafts?.mark(id,'failed','OpenCode not sent: '+e.message);
    }
    if (state.sending !== flight) return;
    status(draftWho(id)+'OpenCode '+(!executing ? 'not sent: ' : 'Send: ')+e.message+' · draft retained; original kept in any saved intent','err');
    return { reason: e.message, uncertain: executing };
  }
  finally { if (state.sending === flight) state.sending=false; renderTarget(); }
}
// @beacon[
//   id=opc-pane@controlOpenCodeManager,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Desktop OpenCode model/variant and Interrupt intents use persisted caller records and one native POST, including while busy; setters verify session readback, uncertain interrupts never repeat, and controls never change Refine settings or drafts.,
// ]
async function controlOpenCodeManager(operation) {
  const api=openCodeManagerApi(), target=state.ocManagerTarget, revision=state.targetRevision;
  if (!target) return;
  const op=operation === 'interrupt' ? 'interrupt' : 'set_model';
  try {
    const model=op === 'interrupt' ? null : selectedOpenCodeModel($('opencode-model'),$('opencode-variant'));
    const record=await api.begin('control',{target,operation:op,model},{targetRevision:revision});
    if (revision !== state.targetRevision || !api.same(target,state.ocManagerTarget)) { api.release(record); return status('Target changed; control not submitted','info'); }
    const result=await api.execute(record);
    status('OpenCode '+op+' · '+(result.receipt?.state || 'uncertain')+' · '+(result.receipt?.detail || 'readback pending; never automatically repeated'),'info');
    await pollOpenCodeManager();
    if (op !== 'interrupt') { state.ocManagerCatalog=null; await loadOpenCodeManagerCatalog(target); }
  } catch (e) { status('OpenCode control: '+e.message+' · intent retained, never automatically repeated','err'); }
}
// @beacon[
//   id=opc-pane@pollOpenCodeManager,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Desktop OpenCode observation reconciles saved intents query-only through the same receipt handler. The selected Manager gets its usual context/settings read; an origin-bound Send keeps observing its own receipt even with a Claude Manager selected. Exact late evidence may clear only its own unchanged draft.,
// ]
async function pollOpenCodeManager() {
  if (state.ocManagerObserving || !globalThis.opcOpenCodeManager) return;
  const api=openCodeManagerApi(), target=state.backend === 'claude' ? state.ocManagerTarget : null;
  let records;
  try {
    records=target ? api.entries() : api.entries('send').filter(r=>r.frozen?.origin && !r.handledAck);
  } catch (e) { if (target) state.ocManagerError=e.message; return; }
  if (!target && !records.length) return;
  state.ocManagerObserving=true;
  try {
    if (target) {
      try { const data=await api.validate(target.sessionId); if (api.same(target,state.ocManagerTarget) && api.same(target,data.target)) { state.ocManager=data; state.ocManagerError=null; } }
      catch (e) { if (api.same(target,state.ocManagerTarget)) state.ocManagerError=e.message; }
    }
    for (const record of records) {
      if (record.notSent || record.releasedAt || ['failed','conflict','completed','created','applied'].includes(record.receipt?.state)) continue;
      const result=await api.poll(record);
      if (result.kind === 'send') applyOpenCodeSendReceipt(result);
    }
    if (target) await adoptOpenCodeLaunch();
  } catch (e) { if (target) state.ocManagerError=e.message;
  } finally { state.ocManagerObserving=false; renderTarget(); }
}
// ---------------------------------------------------------------- New Manager (the escape hatch)
// ＋ New Manager sits at the top of the conversation view's session list, always visible: its
// controls are the same-origin sessions frame's DOM, driven from here like the rest of the editor.
function nm(id) {
  const own = $(id); if (own) return own;
  try { return $('claude-sessions-frame')?.contentDocument?.getElementById?.(id) || null; } catch (_) { return null; }
}
// @beacon[
//   id=opc-pane@wireNewManager,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Wires the existing New Manager form in the same-origin sessions frame, including native Claude or catalog-backed OpenCode runtime/model/persona choices, ↳ Sub-session, the default first messages, each form's own box for the words Dan adds (wireAdded: ↳'s reason, ＋'s paragraphs, with Refine, After ---, ⋯ and RA&S) and the conversation top row's compact ＋ and ↳ (the same openers, with the box under that row); launch and target adoption stay in the editor.,
// ]
function wireNewManager() {
  const button = nm('claude-new-manager'); if (!button || button.dataset?.wired === '1') return;
  if (button.dataset) button.dataset.wired = '1';
  button.onclick = () => void openNewManager();
  if (nm('claude-new-launch')) nm('claude-new-launch').onclick = () => void launchNewManagerBox();
  if (nm('claude-new-cancel')) nm('claude-new-cancel').onclick = () => closeNewBox('claude-new-manager-form');
  if (nm('claude-new-sub')) nm('claude-new-sub').onclick = () => void openNewSub();
  if (nm('claude-new-sub-send')) nm('claude-new-sub-send').onclick = () => void launchNewSub();
  if (nm('claude-new-sub-cancel')) nm('claude-new-sub-cancel').onclick = () => closeNewBox('claude-new-sub-form');
  if (nm('history-new-manager')) nm('history-new-manager').onclick = () => newBoxHere('claude-new-manager-form', openNewManager);
  if (nm('history-new-sub')) nm('history-new-sub').onclick = () => newBoxHere('claude-new-sub-form', openNewSub);
  if (nm('claude-new-status')) nm('claude-new-status').onclick = newStatusDone;
  if (nm('claude-first-save')) nm('claude-first-save').onclick = () => void saveFirstMessages(false);
  if (nm('claude-first-restore')) nm('claude-first-restore').onclick = () => void saveFirstMessages(true);
  if (nm('manager-new-runtime')) nm('manager-new-runtime').onchange = () => void newManagerRuntime();
  if (nm('opencode-new-model')) nm('opencode-new-model').onchange = () => fillOpenCodeModels(nm('opencode-new-model'),nm('opencode-new-variant'),state.ocLaunchCatalog);
  for (const id of ['claude-new-model','claude-new-effort']) if (nm(id)) nm(id).onchange = nm(id).oninput = e => { if (e.target.dataset) e.target.dataset.chosen = '1'; };
  if (nm('claude-new-name')) nm('claude-new-name').addEventListener('keydown', e => { if (e.key === 'Enter' && !e.ctrlKey) { e.preventDefault(); e.stopPropagation?.(); void launchNewManagerBox(); } });
  wireAdded();
  renderNewManager();
}
function newManagerStatus(text, error = false) {
  const node = nm('claude-new-status'); if (!node) return;
  node.textContent = text || ''; if (node.dataset) node.dataset.state = error ? 'error' : 'info';
}
// Under the conversation's top row the box's status line lasts until its work is done (Close, the launch adopted, or its
// own ✕); nothing else would clear it from over the conversation. In Programs it stays, as ever.
function newStatusDone() {
  if (nm('history-new-slot')?.contains?.(nm('claude-new-status'))) newManagerStatus('');
}
function closeNewBox(formId) {
  nm(formId).hidden = true;
  newStatusDone();
}
// The top row's ＋ and ↳: Programs' own opener with the box under the row; a second click on the one open there closes it.
function newBoxHere(formId, open) {
  const form = nm(formId);
  if (!form?.hidden && nm('history-new-slot')?.contains?.(form)) closeNewBox(formId); else void open(true);
}
function saveLaunch(launch) {
  try { if (launch) ls.set(K.claudeLaunch, JSON.stringify({uuid:launch.uuid,name:launch.name,started:launch.started,phase:launch.phase,
    ...(launch.backend === 'antigravity' ? {backend:'antigravity'} : {}),
    ...(typeof launch.opening === 'string' ? {opening:launch.opening} : {})}));
    else ls.del(K.claudeLaunch); } catch (_) { /* cosmetic resume only; the inventory still shows the row */ }
}
function launchNotSelected(chosen) {
  const launch = state.claudeLaunch;
  newManagerStatus(launch.name+' keeps starting and stays in the list; it was not selected because you chose '+chosen+'.');
  if (launch.opening) openingNotSent(launch.opening, 'you chose another Manager first');
  state.claudeLaunch = null; saveLaunch(null);
}
function restoreLaunch(begun = {choice: null, epoch: 0}) {
  try {
    const saved = JSON.parse(ls.get(K.claudeLaunch, 'null'));
    if (saved && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(saved.uuid || '') &&
        typeof saved.name === 'string' && ['launching','waiting'].includes(saved.phase)) {
      state.claudeLaunch = {...saved, phase:'waiting', ...(typeof saved.opening === 'string' ? {} : {opening:undefined})};
      launchFence(saved.uuid, begun);
    }
    else if (saved) { if (typeof saved.opening === 'string') openingNotSent(saved.opening, 'the saved launch watch ended'); saveLaunch(null); }
  } catch (_) { saveLaunch(null); }
}
function notifySessions(message) {
  try { const frame = $('claude-sessions-frame'); frame?.contentWindow?.postMessage?.({schemaVersion:1,...message}, globalThis.location?.origin || '*'); }
  catch (_) { /* the list also refreshes on its own cadence */ }
}
function renderNewManager() {
  const row = nm('claude-new-manager-row'); if (!row) return;
  row.hidden = state.backend !== 'claude';
  if (nm('history-new')) nm('history-new').hidden = row.hidden;
  for (const id of ['history-new-manager','history-new-sub']) if (nm(id)) nm(id).disabled = state.claudeLaunch?.phase === 'launching';
  const launching = nm('manager-new-runtime')?.value === 'opencode' ? state.ocLaunching : state.claudeLaunch?.phase === 'launching';
  if (nm('claude-new-manager')) nm('claude-new-manager').disabled = state.claudeLaunch?.phase === 'launching';
  // A form's launch (its Send) also waits while its own added box refines, as the main box's Send waits for its Refine.
  if (nm('claude-new-launch')) nm('claude-new-launch').disabled = launching || !!state.sending || !!state.refineAbort || addedRuns.has('manager');
  if (nm('claude-new-sub')) nm('claude-new-sub').disabled = state.claudeLaunch?.phase === 'launching';
  if (nm('claude-new-sub-send')) nm('claude-new-sub-send').disabled = launching || !!state.sending || !!state.refineAbort || addedRuns.has('sub');
  for (const which of Object.keys(ADDED)) paintAdded(which);
}
// @beacon[
//   id=opc-pane@placeNewBox,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=The one New Manager box is moved, never copied: #claude-new-box (both forms and the status line) goes to the Programs header, or under the conversation's top row when opened from there (here), and ＋ New Manager and ↳ Sub-session's ONE set of runtime/model/thinking controls goes into the form being opened, so a sub-session offers exactly New Manager's choices. Every id, handler and draft travels with it; one box is open at a time, and opening from either place fetches it, so it is never left in a hidden pane.,
// ]
function placeNewBox(choicesSlot, here = false) {
  for (const [id, slotId] of [['claude-new-box', here ? 'history-new-slot' : 'claude-new-manager-row'], ['manager-new-choices', choicesSlot]]) {
    const node = nm(id), slot = nm(slotId);
    if (node && typeof slot?.appendChild === 'function' && node.parentNode !== slot) slot.appendChild(node);
  }
}
// @beacon[
//   id=opc-pane@openNewManager,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Opens the existing New Manager form and reads its suggested name, typed managerSession and runtime defaults; late reads focus its name only while parent and form-document focus are unchanged and no Reply or note editor covers the page. The parallel default-first-message fill does not replace a destination edited during that read.,
// ]
async function openNewManager(here = false) {
  const form = nm('claude-new-manager-form'); if (!form || state.backend !== 'claude') return;
  if (nm('claude-new-sub-form')) nm('claude-new-sub-form').hidden = true;
  placeNewBox('claude-new-choices-slot', here);
  form.hidden = false;
  const focused = document.activeElement, focusDocument = form.ownerDocument, formFocused = focusDocument.activeElement;
  const busy = isClaudeManager() && state.claudeManager?.liveState ? claudeBusy(state.claudeManager.liveState) : '';
  newManagerStatus(busy ? 'Note: '+state.claudeTarget.title+' is busy ('+busy+'). It keeps running; the new Manager is a separate conversation.' :
    'A fresh conversation with today’s Manager prompt; its first message goes out when it is ready. The current Manager keeps running untouched.');
  void loadFirstMessages(true).catch(e => newManagerStatus('Default first messages unavailable ('+e.message+'); a launch now sends none.', true));
  try {
    const d = await claudeRequest('/api/claude/launch-defaults');
    state.launchDefaults = d;
    if (!nm('claude-new-name').value) {
      nm('claude-new-name').value = typeof d.name === 'string' ? d.name : '';
      if (form.dataset) form.dataset.managerSession = typeof d.managerSession === 'string' ? d.managerSession : '';
    } else if (form.dataset && !form.dataset.managerSession && typeof d.managerSession === 'string') {
      form.dataset.managerSession = d.managerSession;
    }
    const defaults = nativeLaunchDefaults(nm('manager-new-runtime')?.value === 'antigravity' ? 'antigravity' : 'claude');
    if (typeof defaults.model === 'string' && !nm('claude-new-model').dataset?.chosen) nm('claude-new-model').value = defaults.model;
    if (typeof defaults.effort === 'string' && !nm('claude-new-effort').dataset?.chosen) nm('claude-new-effort').value = defaults.effort;
  } catch (e) { if (!nm('claude-new-name').value) newManagerStatus('Suggested name unavailable ('+e.message+'); type one, e.g. Manager-Session-183.'); }
  if ((nm('manager-new-runtime')?.value || 'claude') !== 'claude') await newManagerRuntime();
  if (!windowOverBox() && document.activeElement === focused && focusDocument.activeElement === formFocused) nm('claude-new-name').focus?.();
}
// @beacon[
//   id=opc-pane@nativeLaunchDefaults,
//   slice_labels=opc-agents-prompts,
//   kind=ast,
//   comment=The New Manager form's one launch-defaults read: the App's own /api/claude/launch-defaults when it answered, else the live model catalog's projection (opcModelDescriptors.state.models claude_max or antigravity slice); null model, null effort and empty lists when neither answered, so nothing invents a model id, an effort or a suggestion.,
// ]
function nativeLaunchDefaults(runtime) {
  const agy = runtime === 'antigravity';
  const app = state.launchDefaults || null, fromApp = app ? (agy ? app.antigravity || null : app) : null;
  const catalog = globalThis.opcModelDescriptors?.state?.models || null;
  const block = catalog ? (agy ? catalog.antigravity || null : catalog.claude_max || null) : null;
  const models = Array.isArray(fromApp?.models) && fromApp.models.length ? fromApp.models.filter(m => typeof m === 'string')
    : agy ? (block?.models && typeof block.models === 'object' ? Object.keys(block.models) : [])
      : (Array.isArray(block?.launch_suggestions) ? block.launch_suggestions.map(s => typeof s === 'string' ? s : s?.id).filter(Boolean) : []);
  const efforts = Array.isArray(fromApp?.efforts) && fromApp.efforts.length ? fromApp.efforts.filter(e => typeof e === 'string')
    : agy ? (Array.isArray(block?.models?.[block?.launch_default?.model]?.efforts) ? block.models[block.launch_default.model].efforts : [])
      : (Array.isArray(catalog?.efforts?.canonical) ? catalog.efforts.canonical : []);
  return { model: (typeof fromApp?.model === 'string' && fromApp.model) || block?.launch_default?.model || null,
    effort: (typeof fromApp?.effort === 'string' && fromApp.effort) || block?.launch_default?.effort || null, models, efforts };
}
// @beacon[
//   id=opc-pane@applyNativeRuntimeChoices,
//   slice_labels=opc-agents-prompts,
//   kind=ast,
//   comment=Populates desktop New Manager Claude and Antigravity model suggestions and defaults from the App's /api/claude/launch-defaults read or the live catalog in opcModelDescriptors.state.models (nativeLaunchDefaults); when neither answered the inputs stay freely editable, the datalist keeps no invented suggestion and only the typed value is used.,
// ]
function applyNativeRuntimeChoices(runtime) {
  const modelEl = nm('claude-new-model'), effortEl = nm('claude-new-effort'), listEl = nm('claude-new-models');
  const d = nativeLaunchDefaults(runtime);
  if (listEl && typeof listEl.replaceChildren === 'function' && typeof listEl.ownerDocument?.createElement === 'function') {
    listEl.replaceChildren(...d.models.map(m => { const o = listEl.ownerDocument.createElement('option'); o.value = m; o.textContent = m; return o; }));
  }
  if (modelEl && modelEl.dataset?.runtime !== runtime) {
    if (modelEl.dataset) { modelEl.dataset.runtime = runtime; delete modelEl.dataset.chosen; }
    if (d.model) modelEl.value = d.model;  // no default: the typed value stays, never a guessed id
  } else if (modelEl && !modelEl.value.trim() && !modelEl.dataset?.chosen && d.model) modelEl.value = d.model;
  if (effortEl && effortEl.dataset?.runtime !== runtime) {
    if (effortEl.dataset) { effortEl.dataset.runtime = runtime; delete effortEl.dataset.chosen; }
    if (d.effort) effortEl.value = d.effort;
  } else if (effortEl && !effortEl.value.trim() && !effortEl.dataset?.chosen && d.effort) effortEl.value = d.effort;
  paintModelCatalogHint(nm('claude-new-manager-form'));
}
// @beacon[
//   id=opc-pane@newManagerRuntime,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=New Manager and sub-session share the runtime picker (Claude, Neon/Antigravity, OpenCode); switching between Claude and Neon updates suggested native model/thinking choices, while an OpenCode catalog read shows its loading line at once and gets a 12 s App-observation signal whose timeout says the App did not answer, never that OpenCode is down. Model and thinking survive re-reads, MCP status stays informational and the current Manager is untouched.,
// ]
async function newManagerRuntime() {
  const runtime = nm('manager-new-runtime')?.value || 'claude';
  const openCode = runtime === 'opencode';
  renderNewManager();
  for (const id of ['claude-new-model','claude-new-effort']) { const label=nm(id)?.closest?.('label'); if (label) label.hidden=openCode; }
  if (nm('opencode-new-settings')) nm('opencode-new-settings').hidden=!openCode;
  if (!openCode) {
    applyNativeRuntimeChoices(runtime);
    if (runtime === 'antigravity') newManagerStatus('Neon (Antigravity) · native Manager (idle Send; runtime controls off) · the current Manager keeps running untouched.');
    return true;
  }
  newManagerStatus('Loading OpenCode models…');
  // The browser's own 12 s budget on this GET: an abort is the App not answering, not an OpenCode failure.
  const ctrl=new AbortController(), timer=setTimeout(()=>ctrl.abort(),12000);
  try {
    const data=await openCodeManagerApi().request('launch-defaults',undefined,ctrl.signal); state.ocLaunchCatalog=data.models;
    fillOpenCodeModels(nm('opencode-new-model'),nm('opencode-new-variant'),data.models);
    const agent=nm('opencode-new-agent'), previous=agent?.value;
    agent?.replaceChildren(...data.agents.map(a=>new Option(a,a)));
    if (agent && data.agents.includes(previous)) agent.value=previous;
    newManagerStatus('OpenCode · explicit catalog model · MCP '+(data.mcp ? data.mcp.map(m=>(m.name || m.id)+': '+m.status).join(', ') : 'state unknown (not a launch gate)'));
    return true;
  } catch (e) {
    newManagerStatus(ctrl.signal.aborted ? 'OpenCode catalog: the App did not answer in 12 s' : 'OpenCode catalog: '+e.message,true);
    return false;
  } finally { clearTimeout(timer); }
}
// @beacon[
//   id=opc-pane@launchOpenCodeManager,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Desktop OpenCode launch closes its New Manager or ↳ Sub-session box before preparation and journals its first message before one create; its origin ticket and selection witnesses begin at the click before the opening read and follow the operation into the launch decision. Forwards any typed managerSession from launch-defaults or ↳ into begin('launch', ...) without parsing display names. A created receipt remembers the chosen model/thinking without holding adoption; refusals reopen and lost replies only query the same launch. given = {name, opening, form, managerSession} from ↳.,
// ]
async function launchOpenCodeManager(given={}) {
  if (state.ocLaunching) return false;
  const form = given.form || nm('claude-new-manager-form');
  state.ocLaunching=true; renderNewManager();
  try {
    const name=String(given.name ?? nm('claude-new-name').value ?? '').trim(),
      managerSession=String(('managerSession' in given ? given.managerSession : form?.dataset?.managerSession) || '').trim() || undefined;
    if (!name) throw new Error('Type a name first');
    const model=selectedOpenCodeModel(nm('opencode-new-model'),nm('opencode-new-variant'));
    if (form) form.hidden=true;
    const ticket=choiceTicket(state.targetRevision), launchSelection=ls.get(K.managerTarget), launchRevision=ticket.revision;
    const opening=given.opening ?? await newManagerOpening(name);
    const record=await openCodeManagerApi().begin('launch',{name,agent:nm('opencode-new-agent').value,model,...(managerSession ? {managerSession} : {})},
      {launchSelection,launchRevision,launchPage:state.pageEpoch,...(opening ? {opening} : {})});
    launchFence(record.operationId, ticket);
    const result=await openCodeManagerApi().execute(record);
    newManagerStatus('OpenCode '+name+' · '+(result.receipt?.state || 'uncertain')+(opening ? ' · its first message goes out once it is selected' : ' · nothing sent'));
    if (['failed','conflict'].includes(result.receipt?.state)) { if (form) form.hidden=false; return false; }
    await adoptOpenCodeLaunch(result);
    return true;
  } catch (e) { if (form) form.hidden=false; newManagerStatus('OpenCode launch: '+e.message+' · saved intents are query-only; current target and draft kept',true); return false; }
  finally { state.ocLaunching=false; renderTarget(); }
}
// @beacon[
//   id=opc-pane@adoptOpenCodeLaunch,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Query-only desktop OpenCode launch recovery remembers a created model/thinking once then adopts that exact session unless a newer selection won. Restored watches keep the page start ticket and this page's launches keep their click ticket; only another page's new record mints one at first sight before receipt reads. The launch decision takes a fresh ticket only after ruling out a newer choice of another Manager, pending or withdrawn; a displaced watch returns its opening once. Missing receipts retire observation with creation unknown; never repeats create. Adoption uses the one Send route and a superseded GET writes no status line.,
// ]
async function adoptOpenCodeLaunch(given=null) {
  if (!globalThis.opcOpenCodeManager || state.ocAdopting) return;
  state.ocAdopting=true;
  const api=openCodeManagerApi();
  try {
  const records = given ? [given] : api.entries('launch');
  for (const record of records) if (record?.operationId && !state.launchFences.has(record.operationId)) launchFence(record.operationId, choiceTicket(state.targetRevision));
  for (let record of records) {
    if (record.adopted || record.releasedAt) continue;
    if (!api.acknowledged(record)) record=await api.poll(record);
    if (record.adopted || record.releasedAt) continue; // another tab may have disposed it during the read
    if (record.receiptMissingAt && !api.acknowledged(record)) {
      api.save({...record,adopted:true});
      const why='the pane launch receipt is missing; creation is unknown. Check Manager Sessions before sending';
      if (record.opening) openingNotSent(record.opening,why,'info','Saved first message');
      else status('OpenCode launch receipt missing · stopped checking this saved launch; creation is unknown. Check Manager Sessions before starting another.','info');
      continue;
    }
    if (['failed','conflict'].includes(record.receipt?.state)) {
      if (record.opening) openingNotSent(record.opening, 'the OpenCode launch failed');
      api.save({...record,adopted:true}); continue;
    }
    if (!api.acknowledged(record) || record.receipt.state !== 'created') continue;
    if (!record.modelChoiceRemembered) {
      globalThis.opcModelPicker?.remember(record.intent.model);
      record={...record,modelChoiceRemembered:true}; api.save(record);
    }
    let ticket = null;
    if (record.launchSelection !== ls.get(K.managerTarget) ||
        record.launchPage === state.pageEpoch && record.launchRevision !== state.targetRevision ||
        !(ticket = launchTicket(record.operationId, {backend:'opencode', sessionId:record.nativeId}))) {
      if (record.opening) openingNotSent(record.opening, 'you chose another Manager first');
      api.save({...record,adopted:true,notSelected:'A newer deliberate target selection won'}); continue;
    }
    if (state.sending || state.refineAbort || state.targetValidationAbort) continue;
    await acceptOpenCodeManager(record.nativeId,ticket.revision,()=>record.launchSelection === ls.get(K.managerTarget),false,null,ticket);
    api.save({...record,adopted:true});
    if (nm('claude-new-manager-form')) {
      nm('claude-new-manager-form').hidden=true;
      if (nm('claude-new-manager-form').dataset) nm('claude-new-manager-form').dataset.managerSession='';
    }
    notifySessions({type:'browse-opencode',sessionId:record.nativeId});
    newStatusDone();
    const opening=typeof record.opening === 'string' && record.opening.trim() ? record.opening : null;
    status('OpenCode Manager '+record.intent.name+' created and selected · '+(opening ? 'sending its first message' : 'no opening turn')+'; your draft is kept','ok');
    if (opening) void sendOpeningOpenCode(record.nativeId,opening);
  }
  } catch (e) { if (!e?.superseded) newManagerStatus('OpenCode launch observation: '+e.message+' · no intent repeated',true); }
  finally { state.ocAdopting=false; }
}
// @beacon[
//   id=opc-pane@launchNewManager,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Closes the New Manager or ↳ box synchronously and records its origin ticket with the launch watch before any opening or POST await; persists its UUID and opening before the POST so reload observes it even without a reply. Forwards any typed managerSession from launch-defaults or ↳ into POST /api/claude/launch-manager without parsing display names. Replacing or refusing a launch hands its opening back; a waiting launch keeps it for the launch decision's fenced adoption and the one Send route. given = {name, opening, form, managerSession} from ↳.,
// ]
async function launchNewManager(given={}) {
  const runtime = nm('manager-new-runtime')?.value || 'claude';
  if (runtime === 'opencode') return launchOpenCodeManager(given);
  // A New Manager click waits for the catalog's own answer, so the launch reads real defaults or none at all.
  await globalThis.opcModelDescriptors?.ready?.();
  if (state.claudeLaunch?.phase === 'launching') return false;
  const launchBackend = runtime === 'antigravity' ? 'antigravity' : 'claude';
  const expectedPrefix = launchBackend === 'antigravity' ? 'agy-' : 'cc-';
  const form = given.form || nm('claude-new-manager-form');
  // Free entry: any model the host's own launch rule accepts (a new release needs no pane change).
  const defaults = nativeLaunchDefaults(runtime);
  const name = String(given.name ?? nm('claude-new-name').value ?? '').trim(),
    model = String(nm('claude-new-model').value || '').trim() || defaults.model || '',
    effort = String(nm('claude-new-effort').value || '').trim() || defaults.effort || '',
    managerSession = String(('managerSession' in given ? given.managerSession : form?.dataset?.managerSession) || '').trim() || undefined;
  if (!name) { if (form) form.hidden=false; newManagerStatus('Type a name first, e.g. Manager-Session-183.', true); return false; }
  if (!model) { if (form) form.hidden=false; newManagerStatus('Nothing started: no model is typed and the model catalog (/api/app/metadata) answered no launch defaults · type the model and effort here, or Retry the catalog in Refine settings.', true); return false; }
  if (!globalThis.crypto?.randomUUID) { if (form) form.hidden=false; newManagerStatus('This browser cannot allocate a session UUID; nothing was launched.', true); return false; }
  const launch = {uuid:crypto.randomUUID(), backend:launchBackend, name, model, effort, phase:'launching', started:Date.now()};
  if (form) form.hidden=true;
  if (state.claudeLaunch?.opening) openingNotSent(state.claudeLaunch.opening, 'another launch took its place');
  state.claudeLaunch = launch; launchFence(launch.uuid, choiceTicket(state.targetRevision)); renderNewManager();
  const opening = given.opening ?? await newManagerOpening(name);
  if (opening) launch.opening = opening;
  saveLaunch(launch);
  const previous = isClaudeManager() ? state.claudeTarget.title : null;
  newManagerStatus('Launching '+name+' …'+(previous ? ' '+previous+' keeps running untouched.' : ''));
  try {
    const data = await claudeRequest('/api/claude/launch-manager',
      {schemaVersion:1,backend:launchBackend,nativeUuid:launch.uuid,name,model,effort,...(managerSession ? {managerSession} : {})}, null);
    if (data.uuid !== launch.uuid || data.executionId !== expectedPrefix+launch.uuid) throw new Error('the launch answered a different session; nothing selected');
    launch.phase = 'waiting';
    newManagerStatus(name+' launched'+(data.hostStarted ? ' (the Claude host was not running, so it was started first)' : '')+
      ' · starting up; it becomes the Send target automatically when ready'+(opening ? ' and its first message goes out then' : '')+'. Your draft is kept.');
  } catch (e) {
    if (e.status === 502 || e.name === 'AbortError') {
      // The request may be with the host already; the browser UUID makes a repeat harmless.
      launch.phase = 'waiting';
      newManagerStatus('No reply yet ('+e.message+'). If the launch went through, '+name+' appears in the list and is selected automatically.');
    } else {
      launch.phase = 'failed';
      if (form) form.hidden=false;
      newManagerStatus('New Manager not launched: '+e.message+' · nothing changed; your draft and current target are kept.', true);
    }
  }
  if (state.claudeLaunch === launch) {
    if (launch.phase !== 'waiting' && launch.opening) openingNotSent(launch.opening, 'the launch was refused');
    saveLaunch(launch.phase === 'waiting' ? launch : null); if (launch.phase !== 'waiting') state.claudeLaunch = null;
  }
  notifySessions({type:'host-launch'});
  renderTarget();
  if (launch.phase === 'waiting') void adoptLaunchedManager();
  return launch.phase === 'waiting';
}
// The order's helpers (manager-order.js): the sessions frame's copy, which also lists the Managers.
function managerOrder() {
  try { return $('claude-sessions-frame')?.contentWindow?.opcManagerOrder || globalThis.opcManagerOrder || null; }
  catch (_) { return globalThis.opcManagerOrder || null; }
}
// Dan's default first messages (GET/POST /api/claude/first-messages): one saved copy for desktop and phone, read
// fresh for every launch (the last good copy if that read fails); fill puts them in the form's editor.
async function loadFirstMessages(fill = false) {
  const managerBox = fill ? nm('claude-first-manager') : null, subBox = fill ? nm('claude-first-sub') : null;
  const managerBefore = managerBox ? managerBox.value : undefined, subBefore = subBox ? subBox.value : undefined;
  let data;
  try { data = await claudeRequest('/api/claude/first-messages'); }
  catch (e) { if (state.firstMessages && !fill) return state.firstMessages; throw e; }
  if (typeof data?.manager !== 'string' || typeof data.subSession !== 'string') throw new Error('first-message reply schema invalid');
  state.firstMessages = data;
  // Untouched during this read, including a reopen, still receives the saved default. Words typed meanwhile stay, caret included.
  if (managerBox && managerBox.value === managerBefore) managerBox.value = data.manager;
  if (subBox && subBox.value === subBefore) subBox.value = data.subSession;
  return data;
}
async function saveFirstMessages(restore) {
  try {
    const body = restore ? {manager:'', subSession:''} : {manager:nm('claude-first-manager').value, subSession:nm('claude-first-sub').value};
    const data = await claudeRequest('/api/claude/first-messages', {schemaVersion:1, backend:'claude', ...body});
    if (typeof data?.manager !== 'string' || typeof data.subSession !== 'string') throw new Error('first-message reply schema invalid');
    state.firstMessages = data; nm('claude-first-manager').value = data.manager; nm('claude-first-sub').value = data.subSession;
    newManagerStatus(restore ? 'Default first messages restored.' : 'Default first messages saved, for the desktop and the phone.');
  } catch (e) { newManagerStatus('Default first messages not saved: '+e.message, true); }
}
// A ＋ New Manager launch's first message: the saved default with its number filled in, unless the form's
// checkbox is off, then Dan's own paragraphs from the box under it (firstOpening; empty: the default alone, as
// before; unticked or unavailable: the paragraphs alone). Unavailable: the launch goes ahead without one, and says so.
async function newManagerOpening(name) {
  const added = nm('claude-new-manager-added')?.value || '';
  let text = '';
  if (nm('claude-new-opening')?.checked !== false) {
    try {
      const order = managerOrder(); if (!order?.opening) throw new Error('manager-order.js is not loaded');
      text = order.opening((await loadFirstMessages()).manager, name);
    } catch (e) { newManagerStatus('First message unavailable ('+e.message+'); '+name+' starts '+(added.trim() ? 'with your paragraphs alone.' : 'without one.'), true); }
  }
  const opening = firstOpening(text, added);
  return opening.trim() ? opening : null;
}
// The first message with the words Dan added in the form's own box (manager-order.js firstMessage, one rule for both pages).
function firstOpening(text, added, sub = false) {
  const order = managerOrder();
  if (order?.firstMessage) return order.firstMessage(text, added, sub);
  return added.trim() ? (text.trim() ? text.replace(/\s+$/, '') + '\n\n' : '') + added.trim() : text;
}
// @beacon[
//   id=opc-pane@openNewSub,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=↳ Sub-session: names the next sub-session of the newest primary in the sidebar's Manager Sessions (manager-order.js nextSub) and opens its first-message box, the saved default with number and letter filled in, and the reason's own box (focused, with Refine, After ---, ⋯ and RA&S: refineAdded), under ＋ New Manager's own runtime/model/thinking controls (moved into the box; default Native Claude, so a crisis sub-session can be OpenCode/GPT with the Claude host down); reopening keeps Dan's text and choices. An empty or new-name check from before the first-message read does not replace words typed during that read, or move the caret that edit chose. Late defaults leave a newer parent or form-document focus and any open Reply/note editor alone. Untouched opening still fills as before; the focus goes to the reason's box (a page without it: the end of the opening). here = opened from the conversation's top row, the box under that row (placeNewBox).,
// ]
async function openNewSub(here = false) {
  const form = nm('claude-new-sub-form'); if (!form || state.backend !== 'claude') return;
  let names = [];
  try { names = $('claude-sessions-frame')?.contentWindow?.opcSidebar?.managerNames?.() || []; } catch (_) { /* no list yet */ }
  const next = managerOrder()?.nextSub?.(names);
  if (nm('claude-new-manager-form')) nm('claude-new-manager-form').hidden = true;
  placeNewBox('claude-new-sub-choices-slot', here);
  form.hidden = false;
  const focused = document.activeElement, focusDocument = form.ownerDocument, formFocused = focusDocument.activeElement;
  if (!next) {
    nm('claude-new-sub-title').textContent = 'New sub-session'; form.dataset.name = ''; form.dataset.managerSession = '';
    return newManagerStatus(names.some(n => managerOrder()?.parse?.(...n)) ? 'The newest Manager-Session has no letter left after z.' :
      'No numbered Manager-Session in the list yet: nothing to start a sub-session of.', true);
  }
  nm('claude-new-sub-title').textContent = 'Sub-session '+next.id+' of '+next.parent;
  const box = nm('claude-new-sub-text');
  const fillOpening = form.dataset.name !== next.name || !box.value.trim();
  let keptNewerOpening = false;
  if (fillOpening) {
    const before = box.value;
    try {
      const opening = managerOrder().opening((await loadFirstMessages()).subSession, next.name);
      if (box.value === before) box.value = opening; else keptNewerOpening = true;
    }
    catch (e) { return newManagerStatus('Sub-session first message unavailable: '+e.message, true); }
  }
  form.dataset.name = next.name; form.dataset.managerSession = next.id || '';
  if (!keptNewerOpening && !windowOverBox() && document.activeElement === focused && focusDocument.activeElement === formFocused) {
    // Dan dictates the reason into its own box (a page without it: at the end of the first message, as before).
    const words = nm('claude-new-sub-added') || box;
    words.focus?.(); try { words.setSelectionRange(words.value.length, words.value.length); } catch (_) { /* focus is enough */ }
  }
  // Non-Claude runtime already chosen (this page load): refresh its fields/catalog; a failed read keeps its own status in view.
  if ((nm('manager-new-runtime')?.value || 'claude') !== 'claude' && !await newManagerRuntime()) return;
  newManagerStatus('Say the reason in its own box (Refine, After --- and RA&S work there as in the main box), choose the runtime, model and thinking, then Send: it starts '+next.name+' with the first message and your reason after it.');
}
// @beacon[
//   id=opc-pane@launchNewSub,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Launches the named sub-session through New Manager's selected runtime with this box as the synchronous close/refusal-reopen owner; its first message is the (editable) opening with the reason from its own box after the colon (firstOpening; an empty reason box: the opening exactly as before). The launch journal owns that text while waiting, and every unsent exit hands it back to a Sendable draft without replacing Dan's other draft; an accepted launch empties both boxes, a refusal keeps them.,
// ]
async function launchNewSub() {
  const form = nm('claude-new-sub-form'), name = form?.dataset?.name, managerSession = form?.dataset?.managerSession || undefined, reason = nm('claude-new-sub-added');
  const text = firstOpening(nm('claude-new-sub-text')?.value || '', reason?.value || '', true);
  if (!name) return newManagerStatus('Open ↳ Sub-session again: no sub-session is named yet.', true);
  if (!text.trim()) return newManagerStatus('The first message is empty; nothing was started.', true);
  if (await launchNewManager({name, opening:text, form, managerSession}) && form.hidden) {
    nm('claude-new-sub-text').value = ''; form.dataset.name = ''; form.dataset.managerSession = '';
    if (reason) { reason.value = ''; addedAlt.delete('sub'); paintAdded('sub'); }
  }
}
// ＋ New Manager's Launch & select (and Enter in its name): the ordinary launch; once accepted, Dan's paragraphs went with
// its first message, so their box empties (a refusal reopens the form with them kept).
async function launchNewManagerBox() {
  const launched = await launchNewManager(), box = nm('claude-new-manager-added');
  if (launched && nm('claude-new-manager-form')?.hidden && box) { box.value = ''; addedAlt.delete('manager'); paintAdded('manager'); }
  return launched;
}
// ---- The words Dan adds when he starts a session: ↳'s reason and ＋'s paragraphs, each in its own box under the first
// message, with the main box's Refine, After ---, ⋯ (📄 Paste MD, ↶ Undo Refine) and RA&S; the form's own launch is its
// Send. One more ordinary host of the same Refine: the shared passage rule (passageOf), this editor's frozen target, its
// context read and checks (buildContext, revalidateRefineTarget without the main draft), refineRequest and the page's
// callWithRetry, as refine() uses them. The first message itself never goes to Refine. Ids: ‹prefix›-added, -refine, …
const ADDED = Object.freeze({
  sub: Object.freeze({prefix: 'claude-new-sub', send: 'claude-new-sub-send', what: 'the reason', start: 'Send', launch: () => launchNewSub(), close: 'claude-new-sub-cancel'}),
  manager: Object.freeze({prefix: 'claude-new-manager', send: 'claude-new-launch', what: 'your paragraphs', start: 'Launch', launch: () => launchNewManagerBox(), close: 'claude-new-cancel'}),
});
// Each box's running Refine ({ctrl, mode, chained}) and its one other version ({text, kind}: 'original' = before its last
// applied Refine, ⋯ → Undo Refine; 'refined' = a result that came after an edit, or the refined text after Undo: Use Refine result).
const addedRuns = new Map(), addedAlt = new Map();
// Each box's one 🎙 chunk-and-structure adapter (dictation-flow.js) and its one structure lane ({doc, flow}): chunks append
// to this box and Refine their own passage, and every Finish structures the whole box; nothing here sends or launches.
const addedFlows = new Map(), addedLanes = new Map();
function addedNode(which, part) { return nm(ADDED[which].prefix + '-' + part); }
function setAddedMenu(which, open = null) {
  for (const name of ['more', 'ras']) {
    const menu = addedNode(which, name + '-menu'); if (menu) menu.hidden = open !== name;
    addedNode(which, name)?.setAttribute?.('aria-expanded', String(open === name));
  }
}
// Its buttons follow its own run, as the main box's do: the pressed Refine or After --- reads Cancel, RA&S reads Cancel
// while its chain refines, and otherwise RA&S shares the form's launch hold (renderNewManager) exactly as Send's.
function paintAddedWarning(which, level = getThink()) {
  const run = addedRuns.get(which);
  if (!addedNode(which, 'added')) return;
  const warn = (part, cancelling) => opcRefineCore.thinkingWarning(cancelling ? '' : level, addedNode(which, part));
  warn('refine', run && !run.chained && run.mode === 'refine');
  warn('after', run && !run.chained && run.mode === 'break');
  warn('ras', run?.chained);
  opcRefineCore.thinkingWarning(level, addedNode(which, 'ras-refine'), addedNode(which, 'ras-break'));
}
function paintAdded(which) {
  if (!addedNode(which, 'added')) return;
  const run = addedRuns.get(which), alt = addedAlt.get(which), held = !!nm(ADDED[which].send)?.disabled;
  for (const [part, mode, label] of [['refine', 'refine', 'Refine'], ['after', 'break', 'After ---']]) {
    const button = addedNode(which, part); if (!button) continue;
    const mine = !!run && !run.chained && run.mode === mode;
    button.textContent = mine ? 'Cancel' : label; button.disabled = !!run && !mine;
  }
  const ras = addedNode(which, 'ras');
  if (ras) { ras.textContent = run?.chained ? 'Cancel' : 'RA&S'; ras.disabled = run ? !run.chained : held; }
  const undo = addedNode(which, 'undo');
  if (undo) { undo.hidden = !alt; undo.textContent = alt?.kind === 'refined' ? '✨ Use Refine result' : '↶ Undo Refine'; undo.disabled = !!run; }
  if (run) setAddedMenu(which);
  paintAddedWarning(which);
}
// The billed call's cost onto the editor's grand total and its words for the status line (note-editor.js spent, shared with
// the note windows and Reply); without that module, the total alone.
function addedSpent(res) {
  const shared = globalThis.opcNoteEditor?.engine?.spent;
  if (typeof shared === 'function') return shared(res);
  globalThis.opcRefineTotal?.add(res?.cost);
  return '';
}
// The added box's own Refine request: the main box's assembly (refineRequest) exactly as it was, plus, for a 🎙 chunk, the
// one shared DOUBTED WORDS block (opcRefineCore.doubtedWords) as buildRequest's `between` (after the history, never
// cached); without doubt the request is refineRequest's own.
function addedRequest(full, a, b, usingSel, ctx, doubt = '') {
  return refineRequest(full, a, b, usingSel, ctx, doubt);
}
// A dictated chunk is an exact region of the box the adapter just wrote, never the caret or selection.
function addedPassage(region) {
  const p = opcRefineCore.passage(region.value, region.start, region.end);
  return {full: p.original, a: p.start, b: p.end, usingSel: p.usingSelection, target: p.transcription};
}
// The box's one write: a chunk lands as text; a structure pass keeps the caret and selection as the main box's pass does.
function addedWrite(which, text, map) {
  const box = addedNode(which, 'added'); if (!box) return;
  if (!map) { box.value = text; return; }
  const a = box.selectionStart, b = box.selectionEnd, end = box.scrollHeight - box.clientHeight - box.scrollTop < 2, top = box.scrollTop;
  box.value = text;
  try { box.setSelectionRange(map(a), map(b)); box.scrollTop = end ? box.scrollHeight : top; } catch (_) { /* not focusable */ }
}
function addedStructureLane(which) {
  const held = addedLanes.get(which); if (held) return held;
  if (!globalThis.opcStructure || !globalThis.opcRefineCore) return null;
  const lane = opcStructure.lane({
    active: () => which,
    enabled: () => !nm(ADDED[which].prefix + '-form')?.hidden,
    text: () => { const box = addedNode(which, 'added'); return box ? box.value : null; },
    busy: () => !!addedFlows.get(which)?.flow.busy(which) || addedRuns.has(which) || !!nm(ADDED[which].send)?.disabled,
    write: (id, text, map) => addedWrite(which, text, map),
    request: (id, text, signal) => refineAdded(which, 'structure', false, {value: text, start: 0, end: text.length}, null, signal),
    say: (text, error) => newManagerStatus(text, error),
  });
  addedLanes.set(which, lane);
  return lane;
}
// @beacon[
//   id=opc-pane@addedFlow,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Mount the one chunk-and-structure adapter (dictation-flow.js opcDictationFlow.create) on a session-start box: this box's id text write and box, its own Refine busy, refineAdded for the chunk's exact region and Scribe doubt, and addedStructureLane (one opcStructure.lane over this box's text alone) for every finish. Plain Finish only: no finish action here, so nothing is sent or launched; the form's own Send/Launch and its Close (which stops capture) stay unchanged.,
// ]
function addedFlow(which) {
  const box = addedNode(which, 'added');
  if (!box || !globalThis.opcDictationFlow || !globalThis.opcDictation) return null;
  const held = addedFlows.get(which);
  if (held && held.doc === box.ownerDocument) return held.flow;
  if (held) void held.flow.destroy?.();  // the sessions frame reloaded: its old document's controls are done
  const flow = opcDictationFlow.create({
    doc: box.ownerDocument,
    id: () => which,
    text: () => { const live = addedNode(which, 'added'); return live ? live.value : null; },
    write: (id, text, map) => addedWrite(which, text, map),
    box: () => addedNode(which, 'added'),
    busy: () => addedRuns.has(which),
    refine: (id, region, doubted) => refineAdded(which, 'refine', false, region, doubted),
    structure: () => addedStructureLane(which),
    notice: (text, error) => newManagerStatus(text, error),
  });
  addedFlows.set(which, {doc: box.ownerDocument, flow});
  flow.guard(nm(ADDED[which].send));
  return flow;
}
// @beacon[
//   id=opc-pane@refineAdded,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Session-start Refine for a sub-session reason or New Manager paragraphs waits for model descriptors before resolving a live or saved selection; missing defaults refuse on the form's own line. Existing shared passage rules frozen origin-bound target context revalidation deadlines cost accounting and second-press Cancel remain. Complete results apply only to unchanged words with Undo and Originals, else park for Use Refine result. Chained RA&S says nothing started on a stop. Dictated regions carry only their Scribe doubts and keep the caret; structure mode uses the same target through its own addedStructureLane and returns the provider result without editing the box. The first message main draft jobs and Send remain untouched.,
// ]
async function refineAdded(which, mode = 'refine', chained = false, region = null, doubted = null, signal = null) {
  const host = ADDED[which], box = addedNode(which, 'added'); if (!host || !box) return 'refused';
  const structureMode = mode === 'structure';
  const running = addedRuns.get(which);
  if (running && !structureMode) { running.ctrl.reason_ = 'user'; running.ctrl.abort(); return 'cancelled'; }
  // The catalog's own answer decides this Refine's model: a click waits for it rather than an unhydrated resolver.
  await globalThis.opcModelDescriptors?.ready?.();
  const pressed = addedRuns.get(which);
  if (pressed && !structureMode) { pressed.ctrl.reason_ = 'user'; pressed.ctrl.abort(); return 'cancelled'; }
  const stop = (text, error = true) => {
    if (structureMode) throw new Error(text);  // the structure lane's own report; never the form's Refine status
    newManagerStatus((chained ? 'Refine & ' + host.start + ' stopped · ' : '') + text + (chained ? ' Nothing started.' : ''), error); return 'refused';
  };
  if (state.backend === 'claude' && (state.targetValidationAbort || state.pendingTarget) && ls.get(K.nativeNoContext, 'false') !== 'true')
    return stop('Connecting to the selected Manager; try again in a moment · your words are kept.', false);
  // Bound to the Manager selected now (its conversation is the context), as the main box's background Refine is.
  const frozen = freezeRefineTarget(undefined, true);
  if (frozen.backend === 'claude' && !frozen.target && !frozen.noContext)
    return stop('Refine reads the selected Manager’s conversation as its context: select a Manager, or tick Refine without conversation context · your words are kept.');
  // A 🎙 chunk is an exact region of the box it just wrote; anything else is the shared passage rule (caret or selection).
  const passage = region ? addedPassage(region) : passageOf(box, mode === 'break');
  const {full, a, b, usingSel, target, sinceBreak} = passage;
  if (!full.trim()) return stop('Nothing to Refine yet.', chained);
  if (!target.trim()) return stop((sinceBreak ? 'Nothing after the last break line (---, ... or …)' : 'The selection is empty') + '; your words are kept.');
  const p = getProvider(), model = getModel(p);
  if (!model) return stop('Refine unavailable: no model is saved and the model catalog (/api/app/metadata) has not answered · Retry the catalog in Refine settings, or type a model there; your words are kept.');
  const apiKey = structureMode ? (ls.get(K.key[p]) || '') : ensureKey(p);
  const substitutions = opcRefineResolver.substitutionNote(refineResolved());
  const stated = text => substitutions ? text + ' · ' + substitutions : text;
  if (!apiKey) return stop('Refine needs its key (⚙ Refine settings under the main box) · your words are kept.');
  if (!structureMode && !retainOriginal(full, 'Refine of ' + host.what)) return stop('Your words could not be kept in ↩ Originals (browser storage), so Refine did not run · they stay in the box.');
  const ctrl = new AbortController(), lead = chained ? 'Refine & ' + host.start + ' · ' : '', stopped = chained ? 'Refine & ' + host.start + ' stopped · ' : '';
  ctrl.end = Date.now() + refineDeadlineMs();
  if (signal) { if (signal.aborted) ctrl.abort(); else signal.addEventListener('abort', () => ctrl.abort(), {once: true}); }
  if (!structureMode) { addedRuns.set(which, {ctrl, mode, chained}); renderNewManager(); }
  const what = region && !structureMode ? 'the dictated chunk' : sinceBreak ? 'the part after the last break line (---, ... or …)' : usingSel ? 'the selection' : host.what;
  const doubt = region && doubted ? opcRefineCore.doubtedWords(target, doubted) : '';
  let outcome = 'failed';
  try {
    newManagerStatus(structureMode ? '🧱 Structuring ' + host.what + '…' : lead + 'Refining ' + what + '… reading its context');
    const ctx = frozen.backend === 'claude' ? (frozen.noContext ? null : await buildContext(frozen, ctrl.signal)) :
      !frozen.target ? null : !frozen.origin || state.target?.id === frozen.target.id ? await refreshContext(false) :
      await buildContext(frozen.target.id).catch(() => null);
    await revalidateRefineTarget(frozen, ctrl.signal, ctx, false);
    if (ctrl.signal.aborted) throw Object.assign(new Error('Refine canceled.'), {userCanceled: true});
    if (structureMode) {
      // This box's structure pass: the same parts, history and checks, then STRUCTURE MODE's request. Its raw result is
      // the lane's (it applies the edits and owns Undo), so the box and ⋯ are untouched here.
      const request = opcStructure.request({parts: Object.fromEntries(PARTS.map((x) => [x.id, getPart(x)])), draft: full,
        history: ctx && ctx.text.trim() ? ctx.text : '', historyBoundaries: ctx && Array.isArray(ctx.historyBoundaries) ? ctx.historyBoundaries : []});
      const res = await callWithRetry(p, model, apiKey, request.system, request.user, ctrl, request.anthropicUser, 'structure:' + refineCacheKey(frozen));
      if (ctrl.signal.aborted) throw Object.assign(new Error('Structure pass canceled.'), {userCanceled: true});
      addedSpent(res);
      return res;
    }
    const request = addedRequest(full, a, b, usingSel, ctx, doubt);
    newManagerStatus(lead + 'Refining ' + what + ' via ' + providerLabel(p) + ' · ' + model +
      (ctx ? ' · with ' + (frozen.target?.title ? frozen.target.title + '’s' : 'its') + ' conversation, ' + kb(ctx.bytes) : ' · without conversation context'));
    const res = await callWithRetry(p, model, apiKey, request.system, request.user, ctrl, request.anthropicUser, refineCacheKey(frozen)), think = getThink();
    if (ctrl.signal.aborted) throw Object.assign(new Error('Refine canceled.'), {userCanceled: true});
    await revalidateRefineTarget(frozen, ctrl.signal, ctx, false);
    const cleaned = opcRefineCore.unmarkDoubted((res.text || '').replace(/\s+$/, ''), doubt, target);
    if (!cleaned.trim()) throw incompleteResponse('empty text');
    const paid = addedSpent(res), next = full.substring(0, a) + cleaned + full.substring(b);
    if (box.value !== full) {
      // Edited while it ran: the edits stay, and the finished result waits in ⋯.
      addedAlt.set(which, {text: next, kind: 'refined'});
      newManagerStatus(stated(stopped + 'Refined, but ' + host.what + ' changed meanwhile: your edits stay, and the result waits in ⋯ → Use Refine result' + paid + (chained ? '. Nothing started.' : '.')), true);
      outcome = 'discarded';
    } else {
      if (region) {
        // A dictated chunk: typing may have moved the caret while it ran, so the caret is kept and the result never selected.
        if (globalThis.opcDictationFlow?.keepCaret) opcDictationFlow.keepCaret(box, full, next, a, b); else box.value = next;
      } else {
        box.value = next;
        try { if (b === full.length || sinceBreak) box.setSelectionRange(next.length, next.length); else box.setSelectionRange(a, a + cleaned.length); } catch (_) { /* not focusable */ }
      }
      addedAlt.set(which, {text: full, kind: 'original'});
      newManagerStatus(stated(lead + '✨ Refined ' + what + paid + (chained ? ' · starting…' : ' · ⋯ → Undo Refine puts back your words; ' + host.start + ' when ready.')));
      outcome = 'applied';
    }
    const warn = opcRefineCore.thinkingReminder(think), line = nm('claude-new-status');
    if (warn && typeof line?.ownerDocument?.createElement === 'function') { const note = line.ownerDocument.createElement('span'); note.className = 'think-warn'; note.textContent = warn; line.append(note); }
  } catch (err) {
    if (structureMode) throw err;  // the lane owns that report and the box
    const lost = err.userCanceled || ctrl.signal.aborted ? null : refineTargetLost(frozen, err);
    if (err.userCanceled || ctrl.signal.aborted) { newManagerStatus(lead + 'Refine cancelled · your words are kept' + (chained ? '. Nothing started.' : '.')); outcome = 'cancelled'; }
    else if (lost) newManagerStatus(stopped + 'Refine stopped: ' + lost + ' · reconnecting to it now · Refine again in a moment · your words are kept' + (chained ? '. Nothing started.' : '.'), true);
    else if (!err.claudeRead && (err.status === 401 || err.status === 403)) { ls.del(K.key[p]); newManagerStatus(stopped + 'API key rejected (' + err.status + '): cleared; Refine again to enter it · your words are kept' + (chained ? '. Nothing started.' : '.'), true); }
    else newManagerStatus(stated(stopped + 'Refine failed: ' + err.message + ' · your words are kept' + (chained ? '. Nothing started.' : '.')), true);
  } finally {
    if (!structureMode) { addedRuns.delete(which); renderNewManager(); }
  }
  return outcome;
}
// @beacon[
//   id=opc-pane@refineAddedAndSend,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=RA&S of a session-start box: its menu's Refine, then Send (passage 'refine') or After ---, then Send ('break') runs refineAdded chained and, only when that Refine applied its result, the form's own launch (↳: launchNewSub; ＋: launchNewManagerBox), which starts the new sub-session or Manager with the first message and the refined words; never the main box's Send or the composer's selected conversation. Refine's stops start nothing; a launch held meanwhile (another launch, a Send or the main box's Refine) starts nothing and says so. One pane-activity lease spans both steps.,
// ]
async function refineAddedAndSend(which, passage = 'refine') {
  if (await refineAdded(which, passage, true) !== 'applied') return;
  if (nm(ADDED[which].send)?.disabled) return newManagerStatus('Refined; nothing started: another launch, Send or Refine holds ' + ADDED[which].start + ' · press it once that is done.', true);
  return ADDED[which].launch();
}
// ⋯ → Undo Refine or Use Refine result: the box and its other version change places, as a draft chip's menu swaps them.
function swapAdded(which) {
  const box = addedNode(which, 'added'), alt = addedAlt.get(which);
  if (!box || !alt || addedRuns.has(which)) return;
  addedAlt.set(which, {text: box.value, kind: alt.kind === 'original' ? 'refined' : 'original'});
  box.value = alt.text; paintAdded(which);
  newManagerStatus(alt.kind === 'original' ? 'Undo Refine: your words from before it are back; ⋯ → Use Refine result brings the refined text back.' : 'The refined text is back; ⋯ → Undo Refine puts back your words.');
}
// The main box's shortcuts, heard in this box (the sessions frame's own keys never reach the editor's): Alt+R Refine,
// Ctrl+Alt+Shift+R RA&S's Refine, then Send, Ctrl+Enter / Ctrl+Alt+Shift+Enter / Shift+F11 / F4 the form's Send; Escape closes its pop-up.
function addedKey(which, e) {
  const sendKey = (e.key === 'Enter' && e.ctrlKey && !e.shiftKey && !e.altKey) || (e.key === 'Enter' && e.ctrlKey && e.altKey && e.shiftKey)
    || (e.key === 'F11' && e.shiftKey) || (e.key === 'F4' && !e.ctrlKey && !e.altKey);
  const rasKey = e.ctrlKey && e.altKey && e.shiftKey && !e.metaKey && (e.code === 'KeyR' || /^(r|R)$/.test(e.key));
  const refineKey = e.altKey && !e.ctrlKey && /^(r|R)$/.test(e.key);
  if (e.key === 'Escape' && [addedNode(which, 'more-menu'), addedNode(which, 'ras-menu')].some(m => m && !m.hidden)) { e.preventDefault(); e.stopPropagation?.(); return setAddedMenu(which); }
  if (!sendKey && !rasKey && !refineKey) return;
  e.preventDefault(); e.stopPropagation?.();
  if (sendKey) { const send = nm(ADDED[which].send); if (send && !send.disabled) send.click(); }
  else if (rasKey) { setAddedMenu(which); if (!addedNode(which, 'ras')?.disabled && !addedRuns.has(which)) void refineAddedAndSend(which, 'refine'); }
  else void refineAdded(which, 'refine');
}
// The two boxes' buttons, menus and keys (wireNewManager, once per sessions-frame load). A press on them never takes the
// focus from the box, so dictation keeps landing there.
function wireAdded() {
  for (const which of Object.keys(ADDED)) {
    const node = part => addedNode(which, part), box = node('added'); if (!box) continue;
    for (const part of ['refine', 'after', 'more', 'ras', 'ras-refine', 'ras-break', 'paste', 'undo']) node(part)?.addEventListener?.('pointerdown', e => e.preventDefault());
    if (node('refine')) node('refine').onclick = () => void refineAdded(which, 'refine');
    if (node('after')) node('after').onclick = () => void refineAdded(which, 'break');
    if (node('more')) node('more').onclick = () => setAddedMenu(which, node('more-menu')?.hidden === false ? null : 'more');
    if (node('ras')) node('ras').onclick = () => addedRuns.get(which)?.chained ? void refineAdded(which) : setAddedMenu(which, node('ras-menu')?.hidden === false ? null : 'ras');
    for (const [part, passage] of [['ras-refine', 'refine'], ['ras-break', 'break']]) if (node(part)) node(part).onclick = () => {
      setAddedMenu(which); if (!node('ras')?.disabled && !addedRuns.has(which)) void refineAddedAndSend(which, passage);
    };
    if (node('paste')) node('paste').onclick = () => { setAddedMenu(which);
      return typeof opcPasteMarkdown === 'object' ? opcPasteMarkdown.paste(box, {status: (text, kind) => newManagerStatus(text, kind === 'err')}) : newManagerStatus('📄 Paste MD is unavailable: reload the page', true); };
    if (node('undo')) node('undo').onclick = () => { setAddedMenu(which); swapAdded(which); };
    box.addEventListener('keydown', e => addedKey(which, e));
    // A press anywhere else in the frame closes this box's pop-up.
    box.ownerDocument?.addEventListener?.('pointerdown', e => {
      if ([node('more-menu'), node('ras-menu')].some(m => m && !m.hidden) && !e.target?.closest?.('#' + ADDED[which].prefix + '-more, #' + ADDED[which].prefix + '-more-menu, #' + ADDED[which].prefix + '-ras, #' + ADDED[which].prefix + '-ras-menu')) setAddedMenu(which);
    }, true);
    paintAdded(which);
    // 🎙 This box's own recorder (dictation-flow.js addedFlow): its mic, ⏎ and finish menu sit beside the box. A chunk
    // appends here and Refines its own passage, and Finish structures this box; Send/Launch stay the form's own, and its
    // Close stops capture (the last chunk still lands and is structured).
    const flow = addedFlow(which);
    if (flow?.controls && flow.controls.parentNode !== box.parentNode) box.parentNode?.insertBefore(flow.controls, box.nextSibling);
    const cancel = nm(ADDED[which].close);
    if (cancel) cancel.addEventListener?.('click', () => { void addedFlow(which)?.close(); });
  }
}
// A first message that could not go out: a Sendable draft, never over Dan's existing words.
function openingNotSent(text, why, kind='err', label='First message not sent') {
  const box = $('transcript'), placed = !box.value.trim();
  let where;
  if (placed) { box.value = text; draftChanged(); saveDraft(); where = 'it is in the text box: press Send'; }
  else {
    if (drafts) try { const d = drafts.stage(text); where = 'it is on the '+drafts.nameOf(d.id)+' draft chip: select it and press Send; your draft is kept'; } catch (_) { /* keep it visible below */ }
    if (!where) {
      const sub = nm('claude-new-sub-text'); sub.value = sub.value && sub.value !== text ? sub.value+'\n\n'+text : text;
      const form = nm('claude-new-sub-form');
      if (!form.dataset.name) form.dataset.name = state.claudeLaunch?.name || state.claudeTarget?.title || '';
      form.hidden = false;
      where = 'it is in the reopened ↳ Sub-session box; your draft is kept';
    }
  }
  status(label+': '+why+' · '+where,kind);
}
// @beacon[
//   id=opc-pane@sendOpening,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=The first message of a ＋ New Manager / ↳ launch explicitly begins a new UUID in the native journal slot before one host Send of the given text, never the draft. Its ACK clears nothing; uncertainty is query-only and refusal returns Sendable words on a separate chip when needed.,
// ]
async function sendOpening(t, text) {
  if (!isClaudeManager(t) || state.sending || state.refineAbort || state.claudeControlSending || state.claudeJournalError || pendingConversationSend(t))
    return openingNotSent(text, 'the Manager was not free for it');
  state.sending = true; renderTarget();
  let op;
  try {
    op = {schemaVersion:1,target:t,messageUuid:crypto.randomUUID(),original:text,submitted:text.trim(),at:Date.now(),
      frozen:freezeRefineTarget(),acknowledged:false,uncertain:true,opening:true,handledAck:true};
    saveClaudeJournal(K.claudeSend,op,true); state.claudeSend = op;
    const result = await claudeRequest('/api/claude/send',{...claudeIdentity(t),messageUuid:op.messageUuid,original:op.original,submitted:op.submitted});
    applyClaudeSendReceipt(op,result);
    status('First message sent to '+t.title+' · '+(op.acknowledged ? 'exact replay acknowledged' : op.receipt?.durable ? 'durably accepted' :
      'acceptance uncertain; querying same UUID only'),op.receipt?.durable ? 'ok' : 'err',op.acknowledged ? null : 'send:'+op.messageUuid);
  } catch (e) {
    if (op) {
      op.refused = [400,403,404,405,409,413].includes(e.status); op.uncertain = !op.refused; op.error = e.message;
      op.note = op.refused ? 'server refused the first message' : 'response uncertain; querying same UUID only, never resend';
      try { saveClaudeJournal(K.claudeSend,op); } catch (_) { /* the visible status says what happened */ }
    }
    if (!op || op.refused) openingNotSent(text, e.message);
    else status('First message uncertain: '+e.message+' · querying its receipt only, never resent','err','send:'+op.messageUuid);
  } finally { state.sending = false; renderTarget(); }
}
// @beacon[
//   id=opc-pane@sendOpeningOpenCode,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=The adopted OpenCode Manager's first message owns one journaled Send and an operation-qualified local flight, never the main draft. Checked release retires its flight before HTTP settles; late evidence stays in that journal without replacing a later Send's progress or owner. Its ACK clears nothing.,
// ]
async function sendOpeningOpenCode(sessionId, text) {
  const api = openCodeManagerApi(), target = state.ocManagerTarget;
  if (target?.sessionId !== sessionId || state.sending || state.refineAbort) return openingNotSent(text, 'the new Manager was not the free Send target');
  const flight={operationId:null}; state.sending=flight; renderTarget();
  try {
    const record = await api.begin('send',{target,original:text,submitted:text.trim(),delivery:'steer'},{opening:true,handledAck:true});
    flight.operationId=record.operationId;
    const result = await api.execute(record);
    if (result.releasedAt || state.sending !== flight) return; // execute retained A's exact evidence; A no longer owns page progress.
    status('First message '+(api.acknowledged(result) ? 'delivered' : (result.receipt?.state || 'uncertain')+' · querying this id only, never resent'),
      api.acknowledged(result) ? 'ok' : 'info','opencode:'+result.operationId);
  } catch (e) { if (state.sending === flight) openingNotSent(text, e.message); }
  finally { if (state.sending === flight) state.sending=false; renderTarget(); }
}
// @beacon[
//   id=opc-pane@launchedManagerRow,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=One exact uuid row read for a pane-launched Manager, from the App's store or one indexed host read; null while it does not exist yet. Never a list walk.,
// ]
async function launchedManagerRow(uuid) {
  const data = await claudeRequest('/api/claude/sessions?details=0&native=0&uuid='+encodeURIComponent(uuid));
  if (data?.schemaVersion !== 1 || data.backend !== 'claude' || !Array.isArray(data.sessions)) throw new Error('session inventory schema invalid');
  return data.sessions.find(r => r.source === 'host' && r.uuid === uuid) || null;
}
// @beacon[
//   id=opc-pane@adoptLaunchedManager,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Selects a pane-launched Manager once ready through ordinary target validation, shows it in the conversation pane and hands its opening to the one journaled Send. The launch decision checks the watch's click or page-start ticket after inventory and authority reads, then passes its fresh ticket into validation. A newer choice of another Manager, pending or withdrawn, settles the launch not selected and returns its opening; its own Manager's standing choice permits adoption. Missing or failed rows return the text too; the top-row launch status goes once adopted.,
// ]
async function adoptLaunchedManager() {
  const launch = state.claudeLaunch;
  if (!launch || launch.phase !== 'waiting' || launch.adopting || state.backend !== 'claude') return;
  if (state.sending || state.refineAbort || state.claudeControlSending || state.targetValidationAbort) return; // next poll
  launch.adopting = true;
  try {
    const row = await launchedManagerRow(launch.uuid);
    if (state.claudeLaunch !== launch) return;
    if (!row) {
      if (Date.now() - launch.started > 10 * 60 * 1000) {
        if (launch.opening) openingNotSent(launch.opening, launch.name+' did not appear in the session list');
        state.claudeLaunch = null; saveLaunch(null);
        newManagerStatus(launch.name+' did not appear in the session list; check: bash scripts/claude_host.sh call list', true); }
      return;
    }
    if (row.lifecycle === 'ended' || ['launch_failed','launch_blocked','exited','setup_failed','setup failed'].includes(row.state)) {
      if (launch.opening) openingNotSent(launch.opening, launch.name+' did not start ('+String(row.state)+')');
      state.claudeLaunch = null; saveLaunch(null);
      return newManagerStatus(launch.name+' did not start ('+String(row.state)+'). The host’s incidents for it say why; your draft and target are unchanged.', true);
    }
    if (row.capabilities?.nativeInput !== true) { newManagerStatus(launch.name+' is starting ('+String(row.state)+') · it is selected automatically when ready.'); return; }
    const scope = row.scopes?.find(s => s.label === 'main');
    if (!targetRefValid(row.sessionRef) || !targetRefValid(scope?.scopeRef)) return;
    const data = await claudeTargetAuthority({sessionRef:row.sessionRef,scopeRef:scope.scopeRef});
    if (state.claudeLaunch !== launch) return;
    const target = validatedClaudeTarget(data, data.targetRef);
    if (!isClaudeManager(target) || target.uuid !== launch.uuid) return;
    const ticket = launchTicket(launch.uuid, {backend:hostBackendOf(target), targetRef:target.targetRef}); if (!ticket) return launchNotSelected('another Manager');
    const previous = isClaudeManager() && state.claudeTarget.uuid !== launch.uuid ? state.claudeTarget.title : null;
    await acceptClaudeTarget(target.targetRef, ticket.revision, () => state.claudeLaunch === launch, false, ticket);
    status('Ready: sending to '+launch.name+(previous ? ' · '+previous+' keeps running and stays in the list' : ''),'ok');
    newManagerStatus(launch.name+' is ready and selected for Send'+(launch.opening ? '; its first message is going out.' : '.'));
    if (nm('claude-new-manager-form')) {
      nm('claude-new-manager-form').hidden = true;
      if (nm('claude-new-manager-form').dataset) nm('claude-new-manager-form').dataset.managerSession = '';
    }
    if (nm('claude-new-name')) nm('claude-new-name').value = '';
    notifySessions({type:'browse-session', uuid:launch.uuid});
    newStatusDone();
    if (launch.opening) {
      if (state.claudeTarget?.uuid === launch.uuid) void sendOpening(state.claudeTarget, launch.opening);
      else openingNotSent(launch.opening, 'you chose another Manager first');
    }
    // Send journals (or hands back) synchronously before its first await; reload never repeats it.
    state.claudeLaunch = null; saveLaunch(null);
  } catch (e) { launch.lastError = e.message; /* the next poll tries again; nothing launched or sent */ }
  finally { launch.adopting = false; renderTarget(); }
}
function claudeOperationKey(t) { return t?.executionId+'/'+t?.generation; }
function journalMap(key) { return key === K.claudeSend ? state.claudeSends : state.claudeControls; }
function rememberClaudeJournals() {
  if (state.claudeSend?.target) {
    const slot=claudeOperationKey(state.claudeSend.target);
    // The map owns the current UUID in this slot; an older continuation cannot reselect itself.
    if (!state.claudeSends.has(slot)) state.claudeSends.set(slot,state.claudeSend);
    state.claudeSend=state.claudeSends.get(slot);
  }
  if (state.claudeControl?.target) state.claudeControls.set(claudeOperationKey(state.claudeControl.target),state.claudeControl);
}
function selectClaudeJournals(t) {
  rememberClaudeJournals();
  const key = claudeOperationKey(t);
  state.claudeSend = state.claudeSends.get(key) || null;
  state.claudeControl = state.claudeControls.get(key) || null;
}
function pendingClaudeControl() { return !!state.claudeControl && currentClaudeOperation(state.claudeControl) && !state.claudeControl.refused && !state.claudeControl.settled; }
// @beacon[
//   id=opc-pane@pendingConversationSend,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=The same conversation's unresolved Send, any generation: the current generation is unresolved until its exact replay ACK, an earlier one until its exact durable receipt has been queried — never a blind new-UUID repeat; a different conversation's journal stays independent.,
// ]
function pendingConversationSend(t = state.claudeTarget) {
  if (!t?.executionId) return null;
  rememberClaudeJournals();
  for (const candidate of state.claudeSends.values()) {
    // A Send Dan released after checking it ("I checked, release it") no longer holds the conversation.
    if (!candidate || candidate.refused || candidate.released || candidate.target?.executionId !== t.executionId) continue;
    // A native result for that exact UUID settles it too: an echo that never matched byte for byte
    // (no replay ACK) must not hold every later Send forever once its turn has completed.
    // A steer an interrupt dropped from Claude's queue is settled too (never delivered, never resent).
    if (candidate.target.generation === t.generation ? !(candidate.acknowledged || candidate.receipt?.completed === true ||
        candidate.receipt?.cancelled === true) : candidate.receipt?.durable !== true) return candidate;
  }
  return null;
}
// Every held conversation has its way out beside Send, without an age threshold.
function stuckClaudeSend(t = state.claudeTarget) { return pendingConversationSend(t); }
// @beacon[
//   id=opc-pane@releaseClaudeSend,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Explains the exact held UUID and records its checked local release against the latest stored entry; an ACK or newer Send during the explanation stays current. Originals and receipt evidence remain, without host cancellation or resend.,
// ]
async function releaseClaudeSend() {
  let op = stuckClaudeSend();
  if (!op) return status('No unresolved Send holds this conversation','info');
  if (!await opcStatusToast.confirmHeldSend({identity:'Claude · '+op.target.title+' · '+op.target.executionId+
      ' / g'+op.target.generation+' · message '+op.messageUuid,reason:op.note || 'Delivery receipt unresolved.'})) return;
  // The explanation names A, not its reusable execution/generation slot. If A settled and
  // Reply B now owns that slot, A needs no further disposition and B must remain untouched.
  try {
    const latest=readClaudeJournals(K.claudeSend).get(claudeOperationKey(op.target));
    if (latest && latest.messageUuid !== op.messageUuid) { saveClaudeJournal(K.claudeSend,op); renderTarget(); return; }
    op={...op,...latest};
    op.released = {at:new Date().toISOString(), by:'operator', note:op.note || null};
    op.note = (op.note ? op.note+' · ' : '')+'released by Dan after checking (never resent)';
    if (!saveClaudeJournal(K.claudeSend, op)) { renderTarget(); return; }
  }
  catch (e) { return status('Release not recorded: '+e.message+' · the Send still holds; save the original externally','err'); }
  status('Released the local hold for message '+op.messageUuid.slice(0,8)+' · original and receipts retained; never resent; host work is not cancelled','ok');
  renderTarget();
}
function claudeJournalKeys() {
  // Every stored journal key (index and per-generation slots), read straight from storage.
  const keys = new Set([K.claudeSend, K.claudeControl]);
  try { for (let i = 0; i < localStorage.length; i++) { const k = localStorage.key(i);
    if (typeof k === 'string' && [K.claudeSend, K.claudeControl].some(p => k.startsWith(p+':'))) keys.add(k); } }
  catch (_) { /* index keys only */ }
  return [...keys].filter(k => ls.get(k) !== null);
}
// @beacon[
//   id=opc-pane@exportClearClaudeJournal,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Way out of an unreadable Send/control journal: export every journal key (a downloaded file, plus a quarantined copy when storage allows), record the disposition, then clear it so Send and controls open; never clears without a recoverable copy.,
// ]
function exportClearClaudeJournal() {
  if (!state.claudeJournalError) return;
  const keys = claudeJournalKeys(), stamp = new Date().toISOString();
  const text = JSON.stringify({schemaVersion:1, exportedAt:stamp, reason:state.claudeJournalError,
    entries:Object.fromEntries(keys.map(k => [k, ls.get(k)]))}, null, 1);
  if (!confirm('Export and clear the pane’s Send/control recovery journal?\n\n'+state.claudeJournalError+'\n\n'+
      'Its '+keys.length+' stored entries (originals included) are downloaded as a file first, and kept in this browser too when there is room. '+
      'Nothing is resent; Send and the controls open afterwards.')) return;
  let downloaded = false, quarantined = null;
  try {
    const a = document.createElement('a'); a.href = URL.createObjectURL(new Blob([text], {type:'application/json'}));
    a.download = 'pane-claude-journal-'+stamp.replace(/[:.]/g,'-')+'.json'; a.click(); downloaded = true;
    setTimeout(() => URL.revokeObjectURL(a.href), 60000);
  } catch (_) { /* the quarantined copy below must then hold it */ }
  try { const key = K.claudeJournalQuarantine+':'+stamp; ls.set(key, text); if (ls.get(key) === text) quarantined = key; }
  catch (_) { /* storage full: the downloaded file is the copy */ }
  if (!downloaded && !quarantined) return status('Journal NOT cleared: neither a download nor a stored copy was possible · save the browser storage first','err');
  const disposition = {at:stamp, reason:state.claudeJournalError, keys, downloaded, quarantined};
  try { ls.set(K.claudeJournalDisposition, JSON.stringify(disposition)); } catch (_) { /* the export itself names the reason */ }
  for (const k of keys) ls.del(k);
  state.claudeJournalError = null; state.claudeSends.clear(); state.claudeControls.clear();
  state.claudeSend = null; state.claudeControl = null;
  initializeClaudeJournal();
  if (!state.claudeJournalError) status('Recovery journal exported'+(downloaded ? ' (downloaded)' : '')+(quarantined ? ' and kept as '+quarantined : '')+
    ' and cleared · Send and controls are open; nothing was resent','ok');
  renderTarget();
}
function claudeIdentity(t) {
  return {schemaVersion:1,backend:hostBackendOf(t),targetRef:t.targetRef,executionId:t.executionId,generation:t.generation};
}
function claudeQuery(t, extra = {}) {
  const {schemaVersion,backend,...identity} = claudeIdentity(t);
  return new URLSearchParams({...identity,...extra}).toString();
}
function claudeEnvelope(data, t) {
  const expectedBackend = hostBackendOf(t);
  const reason = !data || data.schemaVersion !== 1 || data.backend !== expectedBackend ? 'response schema/backend mismatch' :
    data.targetRef !== t.targetRef ? 'target reference changed' : data.executionId !== t.executionId ? 'execution ID changed' :
    data.generation !== t.generation ? 'host generation changed from '+t.generation+' to '+String(data.generation) : data.uuid !== t.uuid ? 'session UUID changed' : null;
  if (reason) { const error = new Error('native response validation failed: '+reason+'; draft retained'); error.targetValidation = true; throw error; }
  return data;
}
// One page-local diagnostics id, never stored, shared with sessions.js and m.js when they load first.
const PANE_TAB_ID = globalThis.opcPaneTabId ??= (globalThis.crypto?.randomUUID?.() || 'pane-' + Date.now() + '-' + Math.random().toString(36).slice(2));
async function claudeRequest(url, body, budgetMs = 12000, onTransport) {
  // This is only an HTTP observation budget. Aborting it cannot cancel an accepted host operation.
  // null sets no browser timer: an unjournaled required POST the server waits out a host restart for.
  const ctrl = new AbortController(), timer = budgetMs === null ? null : setTimeout(()=>ctrl.abort(),budgetMs);
  try {
    const headers = {...(url.startsWith('/api/claude/sessions') ? {'X-Pane-Tab':PANE_TAB_ID} : {}),
      ...(body === undefined ? {} : {'Content-Type':'application/json'})};
    const transport = fetch.bind(globalThis), options = {method:body === undefined ? 'GET' : 'POST',cache:'no-store',signal:ctrl.signal,
      ...(Object.keys(headers).length ? {headers} : {}), ...(body === undefined ? {} : {body:JSON.stringify(body)})};
    // Preparation (including serialization) can throw without invoking transport. Once invoked,
    // even a synchronous fetch failure is possibly posted, never evidence the host received it.
    onTransport?.();
    const resp = await transport(url, options);
    const wire = await resp.text();
    if (utf8len(wire) > 8*1024*1024) throw new Error('native response exceeds observation limit');
    const data = JSON.parse(wire);
    if (!resp.ok) { const error = new Error(data.message || data.error || ('HTTP '+resp.status)); error.status = resp.status; throw error; }
    return data;
  } catch(e) {
    if(ctrl.signal.aborted && budgetMs!==null)throw Object.assign(new Error('the App did not answer in '+budgetMs/1000+' s'),{name:'AbortError'});
    throw e;
  } finally { clearTimeout(timer); }
}
// @beacon[
//   id=opc-pane@claudeStateThroughGap,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=The read-only preflight of a required Send or control: waits only while conversation-reader classifyGap says the host cannot answer, with no elapsed cutoff, and check throws the moment the draft or target moves. The wait stays here; no POST ever comes through here.,
// ]
async function claudeStateThroughGap(t, check) {
  for (;;) {
    check();
    try { return claudeEnvelope(await claudeRequest('/api/claude/state?'+claudeQuery(t)),t); }
    catch (e) { if (!globalThis.opcConversationReader.classifyGap(Object.assign(e, {httpStatus: e.httpStatus ?? e.status})).wait) throw e; }
    status('Waiting for the Claude host · nothing sent yet · changing the target cancels this','info');
    await new Promise(resolve => setTimeout(resolve, 2000));
  }
}
function readClaudeJournals(key) {
  const raw = ls.get(key); if (!raw) return new Map();
  const saved = JSON.parse(raw), id = key === K.claudeSend ? 'messageUuid' : 'requestId';
  const operations = saved.schemaVersion === 2 ? (() => {
    if (!Array.isArray(saved.slots) || new Set(saved.slots).size !== saved.slots.length || saved.slots.some(s=>typeof s !== 'string' || !/^(?:cc|agy)-[0-9a-f-]{36}\/[1-9][0-9]*$/.test(s))) throw new Error('invalid native journal references; preserve storage');
    return saved.slots.map(slot=>{const op=JSON.parse(ls.get(key+':'+slot,'null'));if(!op || claudeOperationKey(op.target)!==slot)throw new Error('native journal reference missing or changed; preserve storage');return op;});
  })() : [saved];
  // A slot written by another tab while finished references were being retired is still authoritative even if
  // its index update has not landed. Discover physical slots too, so cleanup can never hide that new pending Send.
  const known=new Set(operations.map(op=>claudeOperationKey(op.target)));
  for(let i=0;i<localStorage.length;i++) {
    const name=localStorage.key(i);if(!name?.startsWith(key+':'))continue;
    const slot=name.slice(key.length+1);if(known.has(slot))continue;
    const op=JSON.parse(ls.get(name,'null'));
    if(!op || claudeOperationKey(op.target)!==slot)throw new Error('native journal slot missing or changed; preserve storage');
    operations.push(op);known.add(slot);
  }
  for (const op of operations) {
    const t = op.target;
    if (op.schemaVersion !== 1 || !t || !isClaudeManager(t) || !targetRefValid(t.targetRef) ||
        !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(op[id] || '') ||
        (key === K.claudeSend && (typeof op.original !== 'string' || typeof op.submitted !== 'string' || !op.submitted || !op.frozen)) ||
        (key === K.claudeControl && !['set_model','apply_effort','interrupt'].includes(op.operation))) {
      throw new Error('invalid saved native operation; preserve storage and inspect receipts before Send');
    }
  }
  return new Map(operations.map(op=>[claudeOperationKey(op.target),op]));
}
// @beacon[
//   id=opc-pane@pruneClaudeJournals,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Budgets finished desktop generation slots to 512 KiB and 50 records per journal family. Writes the smaller reference index before removing exact unchanged slots, retaining unresolved operations and unhandled ACKs; quota recovery frees finished slots oldest first without touching drafts or originals.,
// ]
function pruneClaudeJournals({all=false,keep=null}={}) {
  const budget=globalThis.opcBrowserStorage;if(!budget) return;
  for(const key of [K.claudeSend,K.claudeControl]) {
    const stored=readClaudeJournals(key),finished=[];
    for(const [slot,op] of stored) {
      const name=key+':'+slot,raw=localStorage.getItem(name);
      if(!raw) continue; // Legacy inline records are migrated by their owner.
      if(key===K.claudeSend && (op.acknowledged || op.receipt?.acknowledged || op.steer && op.receipt?.queued) && !op.handledAck) continue;
      const done=key===K.claudeSend ? op.refused || op.released ||
        op.handledAck && op.receipt?.acknowledged && !op.uncertain ||
        op.receipt?.completed || op.receipt?.cancelled : op.refused || op.settled;
      if(done) finished.push({key:name,raw,at:Number.isFinite(op.at)?op.at:0,slot});
    }
    const remove=budget.expired(finished,{all,keep}).filter(entry=>localStorage.getItem(entry.key)===entry.raw);
    if(!remove.length) continue;
    const removed=new Set(remove.map(entry=>entry.slot));
    const index=JSON.stringify({schemaVersion:2,slots:[...stored.keys()].filter(slot=>!removed.has(slot))});
    // Direct writes avoid a recursive quota-recovery attempt. A smaller index must stick before any slot leaves.
    localStorage.setItem(key,index);
    if(localStorage.getItem(key)!==index) throw new Error('native journal cleanup index readback failed');
    for(const entry of remove) {
      if(localStorage.getItem(entry.key)!==entry.raw) continue;
      localStorage.removeItem(entry.key);journalMap(key).delete(entry.slot);
      if(key===K.claudeSend && claudeOperationKey(state.claudeSend?.target)===entry.slot) state.claudeSend=null;
      if(key===K.claudeControl && claudeOperationKey(state.claudeControl?.target)===entry.slot) state.claudeControl=null;
    }
  }
}
// @beacon[
//   id=opc-pane@saveClaudeJournal,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Saves/readbacks execution/generation journals and merged reference inventories, with a byte budget for finished history and one finished-slot cleanup and retry on quota failure. Only a new Send may replace a slot's UUID; stale updates adopt the current slot instead. Same-UUID checked release and handled ACK survive later writers in storage and the selected local map; unresolved slots and unhandled ACKs never collect.,
// ]
function saveClaudeJournal(key, value, newSend=false) {
  const budget=globalThis.opcBrowserStorage,keep=key+':'+claudeOperationKey(value.target);
  const writeExact=(name,text)=>{
    try {
      localStorage.setItem(name,text);
      if(localStorage.getItem(name)!==text) throw new Error('native journal write readback failed');
    } catch(error) { error.storageWrite=true;throw error; }
  };
  const persist=()=>{
    const slot = claudeOperationKey(value.target), storageKey = key+':'+slot;
    pruneClaudeJournals({keep:storageKey});
    const map = journalMap(key), stored = readClaudeJournals(key);
    if (key === K.claudeSend) {
      const prior=stored.get(slot) || map.get(slot);
      if (prior && prior.messageUuid !== value.messageUuid && !newSend) {
        map.set(slot,prior);
        if (claudeOperationKey(state.claudeSend?.target) === slot) state.claudeSend=prior;
        return null; // An already-settled older UUID need not displace the newer recovery entry.
      }
      if (prior?.messageUuid === value.messageUuid) Object.assign(value,
        prior.released ? {released:prior.released} : {}, prior.handledAck ? {handledAck:true} : {});
    }
    const encoded = JSON.stringify(value);
    if (encoded.length*2 + (!value.receipt ? 16384 : 0) > 4*1024*1024) throw new Error('native operation journal exceeds browser recovery bound; save externally');
    const merged = new Map([...map,...stored]); // Fresh stored dispositions win over a stale page's map.
    const slots = [...new Set([...merged.keys(),slot])];
    const index = JSON.stringify({schemaVersion:2,slots});
    if (index.length*2 > 4*1024*1024) throw new Error('native journal reference index exceeds recovery bound; preserve storage');
    // Migrate legacy entries before replacing their reference index. A failed
    // migration leaves the old v1 recovery record in place and prevents the POST.
    for (const [oldSlot,old] of merged) if (oldSlot !== slot && ls.get(key+':'+oldSlot) === null) writeExact(key+':'+oldSlot,JSON.stringify(old));
    writeExact(storageKey,encoded);writeExact(key,index);
    map.set(slot,value);
    if (key === K.claudeSend && claudeOperationKey(state.claudeSend?.target) === slot) state.claudeSend=value;
    return value;
  };
  try { return persist(); }
  catch(error) {
    if(budget?.quota(error)) {
      try {
        pruneClaudeJournals({all:true,keep});ocManagerJournal?.prune?.({all:true,keep});
        return persist(); // Rebuild references after collection; never republish an index naming removed slots.
      } catch(retry) { throw budget.failure(localStorage,retry); }
    }
    throw budget && error.storageWrite ? budget.failure(localStorage,error) : error;
  }
}
function initializeClaudeJournal() {
  try {
    pruneClaudeJournals();
    for (const [key,field] of [[K.claudeSend,'claudeSend'],[K.claudeControl,'claudeControl']]) {
      for (const op of readClaudeJournals(key).values()) {
      const t = op.target;
      // Saved flags are not fresh receipt evidence. Never clear a restored draft from an old page.
      // Older v1 receipts duplicated the text. Keep its exact operation texts once.
      if (field === 'claudeSend' && op.receipt) { delete op.receipt.original; delete op.receipt.submitted; }
      const restored = {...op, ...(field === 'claudeSend' ? {acknowledged:false} : {})};
      journalMap(key).set(claudeOperationKey(t),restored); state[field] = restored;
      }
    }
  } catch (e) { state.claudeJournalError = e.message; status('native recovery blocked: '+e.message,'err'); }
}
function currentClaudeOperation(op) {
  return state.backend === 'claude' && !!state.claudeTarget && !!op?.target &&
    state.claudeTarget.executionId === op.target.executionId && state.claudeTarget.generation === op.target.generation;
}
// @beacon[
//   id=opc-pane@claudeBusy,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Send gate mirrors the host's own-turn rule: background agents/tasks and subagent permission prompts never block; own turns/retries/unknown state give a plain reason without claiming another device's pending message belongs to this browser.,
// ]
function claudeBusy(s) {
  if (!s) return '';
  if (s.backend === 'antigravity') {
    return s.pending_message_uuids?.length ? 'the Neon Manager is still answering a previous message' :
      s.own_turn === 'running' || s.active_response || s.phase === 'running' ? 'the Neon Manager is working on its own turn' :
      s.own_turn === 'starting' || s.phase === 'starting' || s.ready === false ? 'the Neon Manager is still starting' :
      s.wake_pending === true ? 'the Neon Manager has a pending wake' : '';
  }
  // Only the Manager's OWN turn blocks. Native session_state stays 'running' while
  // background agents/tasks work after the primary result; primary_turn_open === false
  // (host witness: the primary result closed the turn) tells the two apart. Without that
  // witness (older host) the conservative rule stays. A subagent's own permission prompt
  // (agent_id) is not the Manager's dialog.
  const native = s.native_session_state, closed = s.primary_turn_open === false;
  const known = native === 'idle' || native === 'running' || native === 'requires_action';
  const ownPermission = s.pending_native_requests && typeof s.pending_native_requests === 'object' &&
    Object.values(s.pending_native_requests).some(r => !r || typeof r !== 'object' || typeof r.agent_id !== 'string');
  // A scheduled automatic recovery is no turn: Dan's Send replaces its `continue` (the host
  // cancels it), and only a recovery already sending is refused, by the host itself.
  return s.pending_message_uuids?.length ? 'the Manager is still answering a previous message' :
    s.native_retry_active ? 'Claude Code is retrying a failed request' :
    native === 'requires_action' && !closed ? 'the Manager is waiting for a permission answer' :
    native === 'running' && !closed ? 'the Manager is working on its own turn' :
    s.native_state_required === true && !known ? 'the Manager’s current state is not known yet' :
    Number(s.native_queued_turns) > 0 ? 'Claude Code still holds a queued message' :
    ownPermission ? 'the Manager is waiting for a permission answer' : '';
}
// @beacon[
//   id=opc-pane@claudeSteerBlock,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Send while a Claude Manager is busy is a host steer (Claude Code hands it to the Manager at its next tool step, a native retry in its turn included); Neon (Antigravity) admission is decided at attempt time by the host's only_if_idle gate rather than blocked up front in the browser, while steer stays Claude-only.,
// ]
function claudeSteerBlock(s, t = state.claudeTarget) {
  if (!s) return 'the Manager’s state is not known yet';
  // Neon (Antigravity) admission is decided at attempt time by the host's only_if_idle gate;
  // steer stays Claude-only. A native retry inside a Claude Manager's turn is no blocker:
  // Claude Code holds the steer through it. Neither is a scheduled recovery: the host decides
  // (supersede, or "sending right now").
  return '';
}
// @beacon[
//   id=opc-pane@renderClaudeManager,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=The selected Manager controls dispatch by runtime with their existing readback owners; every unresolved Send exposes an enabled explanatory release button beside Send immediately, and a Claude Manager's open incidents and the journal-export way out show by themselves outside the details over the box. Each repaint repaints the details' closed line (paintDetailsSummary). No identity or control policy is shared across runtimes.,
// ]
function renderClaudeManager() {
  // These live outside the runtime panels (beside Send, or over the box): a target/backend switch hides the other runtime's too.
  if ($('claude-send-release')) $('claude-send-release').hidden=true;
  if ($('opencode-send-release')) $('opencode-send-release').hidden=true;
  if ($('opencode-manager-panel')) $('opencode-manager-panel').hidden=!(state.backend === 'claude' && state.ocManagerTarget);
  if (state.backend === 'claude' && state.ocManagerTarget) {
    $('claude-manager-panel').hidden=true;
    for (const id of ['claude-incidents','claude-way-out']) if ($(id)) $(id).hidden=true;
    renderOpenCodeManager(); paintDetailsSummary(); return;
  }
  const panel = $('claude-manager-panel'); if (!panel) return;
  const manager = state.backend === 'claude' && isClaudeManager();
  panel.hidden = state.backend !== 'claude' || (!manager && !state.claudeJournalError);
  const observed = manager && state.claudeManager?.targetRef === state.claudeTarget.targetRef ? state.claudeManager : null;
  const isAgy = manager && hostBackendOf(state.claudeTarget) === 'antigravity';
  const hasControls = manager && state.claudeTarget?.capabilities?.controls === true;
  const s = observed?.liveState;
  const applied = isAgy
    ? (s?.choices?.verified ? {model: s.actual_model || s.choices.model || s.model, effort: s.actual_effort || s.choices.effort || s.effort}
      : s?.model ? {model: s.model, effort: s.effort} : null)
    : s?.controls_effective;
  const verified = isAgy
    ? (s?.choices?.verified === true && typeof applied?.model === 'string' && !!applied.model && !observed?.error)
    : (!!applied && typeof applied.model === 'string' && !!applied.model && typeof applied.effort === 'string' && !!applied.effort &&
      s.setting_control_state === 'applied' && !s.setting_control_pending && !s.settings_mismatch && !observed?.error);
  // The host could not confirm the model/thinking level, but nothing names a different one: Send
  // goes through, and the pane says so plainly (a positive mismatch still blocks, host-side).
  const unverified = !verified && s?.settings_unverified === true && !s.settings_mismatch && !observed?.error;
  const choicesFor = manager ? state.claudeTarget.executionId+'/'+state.claudeTarget.generation : null;
  if (verified) {
    const model = $('claude-model'), effort = $('claude-effort'), previous = state.claudeAppliedChoices;
    const fresh = state.claudeChoicesFor !== choicesFor || !previous;
    // Compare against the last choices WE populated, not against a moving readback:
    // a deferred poll/control must not turn an idle, old display into a local edit.
    const pending = state.claudeControlSending || pendingClaudeControl();
    // A now-applied local selection is no longer dirty. Reconcile each field so
    // applying a model can also follow an effort changed by that native switch.
    if (!fresh && !pending) {
      if (model.value === applied.model) previous.choiceModel = applied.model;
      if (effort.value === applied.effort) previous.choiceEffort = applied.effort;
    }
    const dirty = !fresh && (model.value !== previous.choiceModel || effort.value !== previous.choiceEffort);
    if (fresh || !pending && !dirty) {
      if (model.options && ![...model.options].some(o=>o.value === applied.model)) model.add(new Option(applied.model,applied.model));
      model.value = applied.model; effort.value = applied.effort;
      state.claudeChoicesFor = choicesFor;
      state.claudeAppliedChoices = {choiceModel:applied.model,choiceEffort:applied.effort};
    }
    // Keep the last verified pair even when a local choice/control prevents following it.
    Object.assign(state.claudeAppliedChoices,{model:applied.model,effort:applied.effort});
  }
  $('claude-effective').textContent = state.claudeJournalError ? 'RECOVERY BLOCKED · '+state.claudeJournalError : !manager ? 'View-only target' :
    (applied?.model || 'Model unknown')+' · thinking '+(applied?.effort || 'unknown')+' · '+(verified ? (isAgy ? 'applied · idle Send only' : 'applied') : unverified ? '⚠ settings unverified' : 'pending');
  if ($('claude-effective').dataset) $('claude-effective').dataset.state = verified ? 'applied' : unverified ? 'unverified' : 'pending';
  $('claude-effective').title = isAgy ? 'Neon (Antigravity) Manager: idle Send is available; live runtime controls (model/thinking/interrupt) are not supported.' :
    verified ? 'Native effective model and thinking level verified by applied settings readback.' :
    unverified ? 'Settings unverified: the host could not confirm this Manager’s model and thinking level ('+
      (typeof s.settings_unverified_disclosure === 'string' ? s.settings_unverified_disclosure : 'no usable readback')+'). Send still goes through; press Re-check settings to verify.' :
    'Pending / unverified. Values, if present, are the last effective readback, not the requested selection; Send authority remains host-checked.';
  renderClaudeIncidents(manager && !observed?.error ? observed?.openIncidents : null);
  // The ways out, always in view while they apply: a Send whose receipt never resolved, a bad journal.
  const stuck = state.backend === 'claude' && !state.claudeJournalError ? stuckClaudeSend() : null;
  const release = $('claude-send-release'), exporter = $('claude-journal-export'), wayOut = $('claude-way-out');
  if (release) { release.hidden = !stuck; release.disabled = false; }
  if (exporter) exporter.hidden = !state.claudeJournalError;
  if (wayOut) wayOut.hidden = state.backend !== 'claude' || (!stuck && !state.claudeJournalError);
  if ($('claude-way-out-text')) $('claude-way-out-text').textContent = state.claudeJournalError ?
    'This browser’s Send/control journal cannot be read, so Send and the controls wait: export it (originals included) and clear it.' :
    stuck ? 'Send waits for message '+stuck.messageUuid.slice(0,8)+' ('+(stuck.note || 'receipt unresolved')+'). Check the conversation, then release it; it is never resent.' : '';
  const blocked = !manager || !!state.targetValidationAbort || !!state.pendingTarget || !!state.claudeTargetError || !!state.claudeJournalError || !!state.sending || !!state.claudeControlSending || !!state.refineAbort;
  const pendingControl = pendingClaudeControl();
  for (const id of ['claude-model-apply','claude-effort-apply']) $(id).disabled = !hasControls || blocked || !!pendingControl || claudeBusy(s);
  if ($('claude-settings-recheck')) $('claude-settings-recheck').disabled = !hasControls || blocked;
  // The visible Interrupt beside Send: shown for a live Manager target with runtime controls, lit while its own turn runs.
  const quick = $('claude-interrupt-now');
  if (quick) { quick.hidden = !hasControls; quick.disabled = !hasControls || blocked || !!pendingControl;
    quick.classList?.toggle('busy', !!(hasControls && s && claudeBusy(s)));
    quick.title = s && claudeBusy(s) ? 'Stop the Manager’s current turn ('+claudeBusy(s)+'). Your draft stays.' : 'Stop the Manager’s current turn, if it is working. Your draft stays.'; }
  $('claude-model').disabled = !hasControls; $('claude-effort').disabled = !hasControls;
  paintDetailsSummary();
}
// The Manager's open incidents (escalations addressed to Dan), each with its way out: Resolve.
function renderClaudeIncidents(items) {
  const box = $('claude-incidents'); if (!box) return;
  const list = Array.isArray(items) ? items.filter(i => i && typeof i.incidentId === 'string') : [];
  const signature = JSON.stringify(list.map(i => [i.incidentId, i.category, i.summary]));
  box.hidden = !list.length;
  if (state.claudeIncidentsSignature === signature) return;
  state.claudeIncidentsSignature = signature;
  if (typeof box.replaceChildren !== 'function') { box.textContent = list.map(i => '⚠ '+i.category+(i.summary ? ' · '+i.summary : '')).join('\n'); return; }
  box.replaceChildren();
  for (const item of list) {
    const row = document.createElement('div'); row.className = 'incident';
    const when = typeof item.time === 'number' ? new Date(item.time*1000).toLocaleString('en-US',{month:'short',day:'numeric',hour:'numeric',minute:'2-digit'}) : 'time unknown';
    const text = document.createElement('span'); text.className = 'incident-text';
    text.textContent = '⚠ '+String(item.category || 'incident').replace(/_/g,' ')+' · '+when+(item.summary ? ' · '+item.summary : '');
    const button = document.createElement('button'); button.className = 'mini'; button.type = 'button'; button.textContent = 'Resolve…';
    button.title = 'Record your disposition on this incident (the host keeps it) and close it. Nothing is sent to the Manager.';
    button.onclick = () => void resolveClaudeIncident(item.incidentId);
    row.append(text, button); box.append(row);
  }
}
// @beacon[
//   id=opc-pane@resolveClaudeIncident,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=The incidents panel's Resolve: Dan's typed disposition goes to the host's own resolve_incident verb (POST /api/claude/resolve-incident) for one open incident of the targeted Manager; recorded on the incident, never a Send or a native control. No browser timer: the server waits out a host gap and bounds the reply.,
// ]
async function resolveClaudeIncident(incidentId) {
  const t = state.claudeTarget && {...state.claudeTarget};
  if (!t?.executionId || typeof incidentId !== 'string') return;
  const item = (state.claudeManager?.openIncidents || []).find(i => i.incidentId === incidentId);
  const disposition = prompt('Resolve this incident ('+String(item?.category || 'incident').replace(/_/g,' ')+')?\n\n'+(item?.summary || '')+
    '\n\nYour disposition is recorded on it by the Claude host; nothing is sent to the Manager.', 'Checked by Dan in the pane');
  if (disposition === null) return;
  if (!disposition.trim()) return status('Incident not resolved: a disposition is required','err');
  try {
    claudeEnvelope(await claudeRequest('/api/claude/resolve-incident',{...claudeIdentity(t),incidentId,disposition:disposition.trim()},null),t);
    status('Incident resolved ('+String(item?.category || incidentId.slice(0,8)).replace(/_/g,' ')+'): your disposition is recorded; nothing was sent','ok');
  } catch (e) { status('Incident not resolved: '+e.message,'err'); }
  finally { await pollClaudeManager(); }
}
// The host's own answer that a Send did not, or may not, reach the Manager (item 108): 'withheld' when it wrote nothing to it
// (a host crash or a storage failure stopped it; it is never sent later), 'uncertain' when it may have arrived and the host
// cannot tell. Read from the host's receipt, never op.uncertain, which a lost reply or a failed observation also sets.
// Neither is ever resent; the hold stays until Release held Send….
function undeliveredSend(op) {
  const r = op?.receipt;
  return !r || op.acknowledged || r.acknowledged || r.completed || r.cancelled ? '' :
    r.withheld ? 'withheld' : (r.status === 'uncertain' || r.status === 'consumption_unknown') ? 'uncertain' : '';
}
function undeliveredLine(op) {
  const id = 'message '+op.messageUuid.slice(0,8);
  return undeliveredSend(op) === 'withheld' ?
    'Not delivered: '+id+' never reached the Manager (the host withheld it) and was not resent · Release held Send…, then send it again · draft retained' :
    'May not have reached the Manager: '+id+' (the host cannot tell) was not resent · check the conversation; if it is not there, Release held Send…, then send it again · draft retained';
}
function applyClaudeSendReceipt(op, data) {
  claudeEnvelope(data, op.target);
  const r = data.receipt;
  if (!r) { op.uncertain = true; op.note = 'receipt not found yet; query only, never resend'; return; }
  if (r.execution_id !== op.target.executionId || r.generation !== op.target.generation || r.message_uuid !== op.messageUuid ||
      r.original !== op.original || r.submitted !== op.submitted || r.durable !== true) throw new Error('native exact receipt mismatch; never clear/retry');
  // Exact strings were just compared to the immutable journal, not stored again.
  op.receipt = {receiptRef:op.messageUuid,durable:true,acknowledged:r.acknowledged === true,
    accepted:r.accepted === true,consumed:r.consumed === true,responded:r.responded === true,
    started:r.started === true,completed:r.completed === true,uncertain:r.uncertain === true,
    queued:r.queued === true,delivered:r.delivered === true,cancelled:r.cancelled === true,withheld:r.withheld === true,
    status:typeof r.status === 'string' ? r.status.slice(0,128) : null};
  op.acknowledged = r.acknowledged === true; op.uncertain = r.uncertain === true || r.status === 'uncertain' || r.status === 'consumption_unknown';
  // A steer's echo is its delivery: the Manager received it at its next tool step.
  const queued = op.steer && !op.acknowledged && op.receipt.queued && !op.uncertain && !op.receipt.cancelled;
  const undelivered = undeliveredSend(op);
  op.note = op.acknowledged ? (op.steer ? 'delivered (exact replay ACK)' : 'exact replay ACK') :
    op.receipt.cancelled ? 'cancelled before delivery (an interrupt dropped it); never resent' :
    undelivered === 'withheld' ? 'not delivered: the host withheld it, so nothing reached the Manager; never resent · Release held Send…, then send it again' :
    undelivered ? 'may not have reached the Manager: the host cannot tell; never resent' :
    queued ? 'queued: Claude Code hands it to the Manager at its next tool step' : 'durably accepted; awaiting exact replay ACK';
  // A response already in flight may finish after Dan released the local hold. Keep its exact
  // evidence, but release is never permission for that old response to clear the draft.
  if (!saveClaudeJournal(K.claudeSend, op)) return;
  if (op.released) { op.note += ' · local hold released by Dan; original retained, never resent'; saveClaudeJournal(K.claudeSend,op); return; }
  // Durable acceptance is confirming evidence: an "uncertain" line about this Send gives way. Waiting and queued are routine
  // (quiet: Status messages, no toast; the box shows the Send on its way). The host's withheld or uncertain answer is an error.
  if (!op.acknowledged) resolveStatus('send:'+op.messageUuid, undelivered ? undeliveredLine(op) : queued ?
    'Queued for the Manager: it lands at its next tool step (one long-running command delays it until that command ends) · not resent' :
    'Manager Send accepted by the host (durable receipt); awaiting its replay ACK · draft retained', undelivered ? 'err' : 'ok', true,
    !undelivered && !op.uncertain && !op.receipt.cancelled && !op.receipt.completed);
  // A queued steer is held by Claude Code itself, so its unchanged draft clears now; a plain
  // Send's draft still waits for the exact replay ACK.
  if ((op.acknowledged || queued) && !op.handledAck) {
    // Delivered (or queued where the busy Manager takes it): the box's cue, for the Manager it is showing.
    if (state.backend === 'claude' && !state.ocManagerTarget && state.claudeTarget?.executionId === op.target.executionId) sendCueDelivered();
    let saved = true; try { ls.set(K.lastSent,op.submitted); } catch (_) { saved = false; }
    const unchanged = !op.draftSaveFailed && sameRefineTarget(op.frozen,true) && draftText(op.frozen?.draftId) === op.original;
    if (saved && unchanged) {
      // Persist the cleared draft BEFORE clearing the visible editor. Quota failure preserves it. With drafts the sent
      // draft goes (by id; its key deleted, then its chip), wherever the box is now.
      let cleared;
      try { cleared = clearSentDraft(op.frozen, op.original); }
      catch (e) { op.note += ' · draft NOT cleared: '+e.message; saveClaudeJournal(K.claudeSend,op); return; }
      if (cleared) op.note += ' · unchanged draft cleared; original retained';
      else op.note += ' · stored draft changed; draft retained';
    } else op.note += !saved ? ' · last-sent NOT saved; draft retained' : op.draftSaveFailed ?
      ' · draft NOT saved at Send; draft retained' : ' · draft/page/target changed; draft retained';
    if (drafts && op.frozen?.draftId && !/draft cleared/.test(op.note)) drafts.clearLive(op.frozen.draftId);
    op.handledAck = true; saveClaudeJournal(K.claudeSend,op);
    // Supplemental clipboard work cannot delay the exact draft/target check or steal focus.
    copyText(op.submitted);
  }
  // Delivered with its draft cleared is routine; a retained draft that WAS sent is Dan's to see.
  if (op.acknowledged) resolveStatus('send:'+op.messageUuid, (op.steer ? 'Delivered to the busy Manager at its next tool step: message ' :
    'Manager Send delivered: the host acknowledged message ')+op.messageUuid.slice(0,8)+' · '+
    (/unchanged draft cleared/.test(op.note || '') ? 'the sent draft was cleared (↩ last sent restores it)' : 'the retained draft WAS sent — do not resend it'), 'ok', false,
    /unchanged draft cleared/.test(op.note || ''));
}

// Held /api/cards bridge (P3 §5 W2.3): the desktop sessions frame owns the page's one parked /api/cards
// request and pushes selected Manager card updates here, replacing the composer's 2 s state poll clock.
function applyClaudeCard(card, cardState) {
  if (state.backend !== 'claude' || state.ocManagerTarget) return;
  const t = state.claudeTarget;
  if (!t || t.source !== 'host' || !card || card.id !== t.executionId) return;
  if (!cardState || typeof cardState !== 'object') return;
  const next = {
    schemaVersion: 1,
    backend: hostBackendOf(t),
    targetRef: t.targetRef,
    executionId: t.executionId,
    generation: cardState.generation ?? t.generation,
    source: 'host',
    role: cardState.role || t.role,
    phase: cardState.phase ?? null,
    reasons: Array.isArray(cardState.reasons) ? cardState.reasons : [],
    closedResumable: cardState.closedResumable === true,
    gone: cardState.gone === true,
    lifecycle: cardState.lifecycle ?? t.lifecycle,
    state: cardState.state ?? t.state,
    liveState: cardState.liveState ?? null,
    capabilities: cardState.capabilities ?? t.capabilities,
    openIncidents: Array.isArray(cardState.openIncidents) ? cardState.openIncidents : [],
  };
  state.claudeManager = next;
  if (cardState.generation == null || cardState.generation === t.generation) {
    state.claudeTarget = {
      ...t,
      lifecycle: next.lifecycle,
      state: next.state,
      capabilities: next.capabilities,
      phase: next.phase,
      closedResumable: next.closedResumable,
      gone: next.gone,
    };
    if (next.gone || next.closedResumable) state.nativeTargetStatus = endedManagerText(state.claudeTarget);
  }
  renderTarget();
}
function syncComposerCardWatch() {
  let bridge = null;
  try { bridge = $('claude-sessions-frame')?.contentWindow?.opcDesktopView?.watchComposer || null; } catch (_) { bridge = null; }
  const id = state.backend === 'claude' && !state.ocManagerTarget && state.claudeTarget?.source === 'host' &&
    typeof state.claudeTarget.executionId === 'string' && state.claudeTarget.executionId ? state.claudeTarget.executionId : null;
  if (typeof bridge === 'function') {
    state.composerCardWatched = !!id;
    state.claudeCardId = id;
    try { bridge(id, (card, cardState) => applyClaudeCard(card, cardState)); } catch (_) { state.composerCardWatched = false; }
  } else {
    state.composerCardWatched = false;
    state.claudeCardId = null;
  }
}
function hasPendingClaudeWork() {
  const usingOpenCode = state.backend === 'claude' && !!state.ocManagerTarget;
  if (usingOpenCode) return true;
  if (state.pendingTarget?.retry) return true;
  if (state.claudeLaunch?.phase === 'waiting') return true;
  if (state.backend === 'claude' && !state.pendingTarget && state.claudeTargetError) return true;
  if (state.backend === 'claude' && !state.pendingTarget && !state.composerCardWatched &&
      !isClaudeManager() && (state.claudeTargetHint || state.claudeTarget)?.role === 'Manager') return true;
  for (const op of state.claudeSends.values()) {
    if (op && !op.refused && !op.released && !op.receipt?.cancelled && (!op.receipt?.completed || !op.acknowledged)) return true;
  }
  for (const control of state.claudeControls.values()) {
    if (control && !control.refused && (!control.settled ||
        (control.operation === 'interrupt' && control.receipt?.settlement?.settled !== true))) return true;
  }
  return false;
}
function scheduleClaudeReceipts() {
  clearTimeout(state.claudeReceiptsTimer);
  state.claudeReceiptsTimer = null;
  if (!hasPendingClaudeWork()) return;
  state.claudeReceiptsTimer = setTimeout(() => {
    state.claudeReceiptsTimer = null;
    void pollClaudeManager({fromClock: true});
  }, 2000);
}

// @beacon[
//   id=opc-pane@pollClaudeManager,
//   slice_labels=opc-pane,opc-host-callers,
//   kind=ast,
//   comment=Reconcile unresolved durable Send or control receipts, pending launches and broken-target recovery; the 2 s composer state clock is retired in favor of the desktop page's held /api/cards watch (syncComposerCardWatch / applyClaudeCard), so an idle selected Manager never polls /api/claude/state. Schedules a 2 s receipt timer only while unresolved work remains.,
// ]
async function pollClaudeManager(opts = {}) {
  const ticket = choiceTicket(state.targetRevision);
  await adoptOpenCodeLaunch();
  if (globalThis.opcOpenCodeManager) await pollOpenCodeManager();
  const usingOpenCode = state.backend === 'claude' && !!state.ocManagerTarget;
  if (state.claudeObserving) return;
  state.claudeObserving = true;
  try {
    const choice = !usingOpenCode && state.pendingTarget?.retry ? state.pendingTarget : null;
    if (choice && !state.targetValidationAbort && !state.sending && !state.refineAbort && !state.claudeControlSending) {
      if (!choice.retry.current()) { if (state.pendingTarget === choice) state.pendingTarget = null; }
      else try {
        await acceptClaudeTarget(choice.retry.ref,choice.retry.revision,choice.retry.current,false,choice.retry.ticket);
        status(state.nativeTargetStatus,'ok'); choice.retry.ack(true,state.nativeTargetStatus);
      } catch (_) { /* Retry only target validation, never an intent. */ }
    }
    if (!usingOpenCode && state.claudeLaunch?.phase === 'waiting') await adoptLaunchedManager();
    if (!usingOpenCode && !state.pendingTarget && state.backend === 'claude' &&
        (state.claudeTargetError || (!state.composerCardWatched && !isClaudeManager() && (state.claudeTargetHint || state.claudeTarget)?.role === 'Manager'))) await recoverClaudeTarget(ticket);
    const t = !usingOpenCode && !opts?.fromClock && !state.composerCardWatched && state.backend === 'claude' && isClaudeManager() && !state.claudeTargetError ? {...state.claudeTarget} : null;
    if (t) {
      try {
        const data = claudeEnvelope(await claudeRequest('/api/claude/state?'+claudeQuery(t)),t);
        if (state.backend === 'claude' && state.claudeTarget?.targetRef === t.targetRef && state.claudeTarget.generation === t.generation) state.claudeManager = data;
      } catch (e) {
        if (state.backend === 'claude' && state.claudeTarget?.targetRef === t.targetRef) {
          state.claudeManager = {targetRef:t.targetRef,error:e.message};
          if (e.targetValidation || [400,403,404,409].includes(e.status)) await blockClaudeTarget(e);
        }
      }
    }
    rememberClaudeJournals();
    for (const op of state.claudeSends.values()) {
    if (usingOpenCode && !op?.frozen?.origin) continue;
    if (op && !op.refused && !op.released && !op.receipt?.cancelled && (!op.receipt?.completed || !op.acknowledged)) {
      try { applyClaudeSendReceipt(op,await claudeRequest('/api/claude/receipt?'+claudeQuery(op.target,{messageUuid:op.messageUuid}))); }
      catch (e) { op.uncertain = true; op.note = 'receipt observation failed: '+e.message+'; query only, never resend';
        try { saveClaudeJournal(K.claudeSend,op); } catch (_) { /* Preserve existing recovery and visible words. */ } }
    }
    }
    for (const control of state.claudeControls.values()) {
    if (usingOpenCode) break;
    if (control && !control.refused && (!control.settled ||
        control.operation === 'interrupt' && control.receipt?.settlement?.settled !== true)) {
      try {
        const data = claudeEnvelope(await claudeRequest('/api/claude/control-receipt?'+claudeQuery(control.target,{requestId:control.requestId})),control.target);
        applyClaudeControlReceipt(control,data.controlReceipt);
      } catch (e) { control.error = 'receipt observation failed: '+e.message+'; no repeat control'; }
    }
    }
  } finally { state.claudeObserving = false; renderTarget(); scheduleClaudeReceipts(); }
}

// @beacon[
//   id=opc-pane@validateReconnect,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Binds one reconnect reply to the exact execution/UUID and the expected old generation, allowing the host to answer a newer current generation; anything else refuses before a Send.,
// ]
function validateReconnect(data, t) {
  const fail = reason => { throw new Error('reconnect response invalid: '+reason+'; message not sent'); };
  if (!data || data.schemaVersion !== 1 || data.backend !== hostBackendOf(t)) fail('response schema/backend mismatch');
  if (data.executionId !== t.executionId) fail('execution ID changed');
  if (data.uuid !== t.uuid) fail('session UUID changed');
  if (data.role !== 'Manager') fail('role is not a Manager');
  if (data.previousGeneration !== t.generation) fail('expected generation mismatch');
  if (!Number.isSafeInteger(data.generation) || data.generation < t.generation) fail('host generation regressed');
  if (!targetRefValid(data.targetRef)) fail('fresh target reference missing');
  return data;
}
// @beacon[
//   id=opc-pane@awaitReconnectedManager,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Observes the resumed generation until writable, waiting through host-gap state reads; every await keeps the frozen original selection guard, so a retarget or edit cancels. The existing readiness watch never queues input or kills native work.,
// ]
async function awaitReconnectedManager(t, record, exact) {
  const live = {...t, targetRef:record.targetRef, generation:record.generation, lifecycle:record.lifecycle,
    state:record.state, capabilities:{...t.capabilities, ...record.capabilities}};
  const ceiling = Date.now() + 10 * 60 * 1000; // observation ceiling only; the new native process keeps starting
  for (;;) {
    exact();
    const data = await claudeStateThroughGap(live, exact);
    const observed = {...live, lifecycle:data.lifecycle, state:data.state,
      capabilities:{...live.capabilities, ...(data.capabilities || {})}};
    if (isClaudeManager(observed)) return observed;
    if (observed.lifecycle === 'ended' || observed.lifecycle === 'sleeping')
      throw new Error('reconnect left the conversation without a live process ('+String(data.state)+'); message not sent');
    if (Date.now() >= ceiling)
      throw new Error('reconnect is still initializing; the conversation keeps starting — Send again when the Manager is ready');
    await new Promise(resolve => setTimeout(resolve, 2000));
  }
}

// @beacon[
//   id=opc-pane@sendClaude,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Manager Send journals the full original and one UUID before one POST; sleeping targets reconnect, busy Claude turns steer, and the host's only_if_idle gate decides Neon admission at attempt time (never steer:true, displaying the host's refusal generically). The Send press's origin ticket supplies both reconnect rebinds with its choice fence and expected revision, so a newer choice or publication ends the older rebind with the words kept. Bound Sends keep their Manager and any explicit Reply choice guard; existing transport and receipt witnesses distinguish non-send from unconfirmed delivery.,
// ]
async function sendClaude(id = drafts ? drafts.activeId() : null, origin = null, replyCurrent = null) {
  const ticket = choiceTicket(state.targetRevision);
  // away: an origin-bound Send whose Manager is no longer the selection; the selection's own state is not its business.
  const away = !!origin && !selectedNow(origin);
  if (!away && state.targetValidationAbort) return sendStopped('Connecting to the selected Manager · draft retained','info');
  const selected = origin ? origin.target : state.claudeTarget;
  if (selected?.lifecycle === 'ended' && !reconnectableManager(selected)) return sendStopped(endedManagerText(selected),'info');
  if (selected?.source === 'host' && selected.role === 'Manager' && !isClaudeManager(selected) && !reconnectableManager(selected)) return sendStopped('Connecting · readiness is checked automatically; draft retained','info');
  if (!away && state.claudeTargetError) return sendStopped('Claude Send blocked: '+state.claudeTargetError);
  if (!isClaudeManager(selected) && !reconnectableManager(selected)) return sendStopped('Claude Send unavailable: only a registered Manager is writable; this target is view-only');
  if (state.claudeJournalError) return sendStopped('native Send blocked: '+state.claudeJournalError);
  if ((state.refineAbort && (!drafts || id === drafts.activeId())) || state.claudeControlSending) return sendStopped('wait for Refine/control; draft retained');
  let prior = pendingConversationSend(selected);
  if (prior && !reconnectableManager(selected)) {
    status('previous Send on this conversation pending/uncertain; checking its exact receipt, never resending; draft retained','err','send:'+prior.messageUuid);
    await pollClaudeManager();
    prior = pendingConversationSend(selected);
    if (prior?.steer && prior.receipt?.queued && !prior.uncertain && !prior.receipt?.cancelled)
      return sendStopped('Your previous message is queued for the Manager, not delivered yet: it lands at its next tool step. Send this one once it is delivered · draft kept','info','send:'+prior.messageUuid);
    if (prior) {    // still unresolved: never a blind new UUID, but always a way through
      renderTarget();
      if (!stuckClaudeSend(selected))
        return sendStopped('Your previous message '+prior.messageUuid.slice(0,8)+' is still awaiting its delivery confirmation; Send this one once it is confirmed · draft kept','info','send:'+prior.messageUuid);
      return sendStopped('Not sent — your previous message '+prior.messageUuid.slice(0,8)+' to this conversation has no confirmed delivery yet ('+
        (prior.note || 'receipt unresolved')+'). Look at the conversation: if you know whether it arrived, press “I checked — release it” and Send again. It is never resent; your draft is kept.','err','send:'+prior.messageUuid);
    }
  }
  const full = draftText(id) ?? '', text = full.trim();
  if (!text) return sendStopped('nothing to send');
  // Send can return a queued steer before the ordinary 400 ms input debounce.
  // Flush our deliberate edit now, never at ACK over another tab's newer text. A draft sent from the background (RA&S)
  // is already stored as itself; the page's saved draft stays the box's.
  let draftSaved = true; if (!drafts || id === drafts.activeId()) { clearTimeout(draftTimer); draftSaved = saveDraft(); }
  const frozen = origin || freezeRefineTarget(id);
  state.sending = true; renderTarget();
  let op, posted = false;
  try {
    let t = frozen.target, rebound = false, rebindRevision = null;
    // The frozen selection must survive every await until the deliberate rebind; the
    // rebind then advances the target revision, and that new exact revision (not "any")
    // is the witness every later guard requires, so an away/back retarget cancels too.
    const original = () => {
      if (!sameRefineTarget(frozen,true) || draftText(id) !== full || replyCurrent && !replyCurrent())
        throw new Error('target/draft changed; check it and Send again');
    };
    const reboundExact = () => {
      if (origin) return original(); // bound to its conversation, not to the selection
      if (state.backend !== 'claude' || state.pageEpoch !== frozen.pageEpoch || !draftUnchanged(frozen) ||
          draftText(id) !== full || state.targetRevision !== rebindRevision ||
          state.claudeTarget?.targetRef !== t.targetRef || state.claudeTarget?.generation !== t.generation)
        throw new Error('target/draft changed after reconnect; message not sent');
    };
    if (!isClaudeManager(t)) {
      // Send to a sleeping/ended conversation reconnects it first. The reconnect is
      // idempotent, carries no message and is never a resend; the message below is one
      // new journaled Send to the rebounded generation.
      status('Reconnecting to '+t.title+' …','info',null,true);
      let record;
      try { record = validateReconnect(await claudeRequest('/api/claude/reconnect', claudeIdentity(t), null), t); }
      catch (e) {
        // A refused reconnect is not a broken target: the status line says the host's exact reason (below).
        if (e.status === 409) e.reconnectRefused = true;
        throw e;
      }
      original();
      const ready = await awaitReconnectedManager(t, record, original);
      original();
      // An origin-bound Send validates the reconnected generation without selecting it (Dan's selection stays his),
      // unless that conversation is still the selection, which then takes the new generation as ever.
      t = origin ? (selectedNow(origin) ? await acceptClaudeTarget(ready.targetRef, ticket.revision, () => { original(); return true; }, false, ticket) :
        await fetchClaudeTarget(ready.targetRef, null)) :
        await acceptClaudeTarget(ready.targetRef, ticket.revision, () => { original(); return true; }, false, ticket);
      rebindRevision = state.targetRevision;
      if (!isClaudeManager(t) || t.executionId !== frozen.target.executionId || t.uuid !== frozen.target.uuid ||
          t.generation !== ready.generation) throw new Error('reconnected generation did not validate; message not sent');
      rebound = true;
      // An earlier Send on this conversation (any generation) is never repeated by a new
      // UUID until it has been reconciled: the generation the pane was sitting on needs
      // its exact replay ACK, an earlier one its exact durable receipt. The reconnect
      // above may be what lets the native replay acknowledge it.
      const earlier = pendingConversationSend(frozen.target);
      if (earlier) {
        const sameGeneration = earlier.target.generation === frozen.target.generation;
        const resolved = () => sameGeneration ? earlier.acknowledged === true : earlier.receipt?.durable === true;
        if (!resolved()) await pollClaudeManager();
        if (!resolved())
          throw new Error('the earlier Send '+earlier.messageUuid+' on this conversation is not reconciled yet (its exact '+(sameGeneration ? 'replay ACK' : 'durable receipt')+' is still missing); the conversation was reconnected, the new message was not sent — inspect its receipt, then Send again');
      }
    }
    const data = await claudeStateThroughGap(t, rebound ? reboundExact : original);
    if (!origin || selectedNow(origin)) state.claudeManager = data;
    const isAgy = hostBackendOf(t) === 'antigravity';
    const busy = claudeBusy(data.liveState), blocked = !isAgy && busy && claudeSteerBlock(data.liveState, t);
    if (blocked) return sendStopped('The Manager is busy: '+busy+'. Nothing was queued. Send again when it finishes, or press ■ Interrupt (next to Send) to stop it.');
    // Busy with its own turn: for Claude the message goes now as a host steer; for Neon, the host's
    // attempt-time only_if_idle gate decides admission and steer stays Claude-only.
    const steer = !isAgy && !!busy;
    if (!retainOriginal(full,'Claude Send')) return { reason: 'the original could not be saved to Recovery; see Status messages for details' };
    if (!globalThis.crypto?.randomUUID) throw new Error('secure message UUID unavailable');
    // A reconnected Send freezes the *rebound* authority last, so an exact ACK may clear
    // the unchanged draft exactly as an ordinary live Send does.
    op = {schemaVersion:1,target:t,messageUuid:crypto.randomUUID(),original:full,submitted:text,at:Date.now(),
      frozen:rebound ? (origin ? Object.freeze({...frozen,target:t}) : freezeRefineTarget(id)) : frozen,acknowledged:false,uncertain:true,
      ...(!draftSaved ? {draftSaveFailed:true} : {}),...(steer ? {steer:true} : {})};
    // The selected Manager's slot shows its own Send; a Send to another conversation keeps its own slot (journalMap).
    saveClaudeJournal(K.claudeSend,op,true); if (!origin || selectedNow(origin)) state.claudeSend = op;
    // No awaits between the final revision check, journal readback and single semantic POST.
    (rebound ? reboundExact : original)();
    drafts?.mark(id, 'sending');
    renderTarget();
    const result = await claudeRequest('/api/claude/send',{...claudeIdentity(t),messageUuid:op.messageUuid,original:full,submitted:text,...(steer ? {steer:true} : {})},12000,()=>{ posted = true; });
    applyClaudeSendReceipt(op,result);
    if (op.released) return;
    // Settings the host could not confirm never stop a Send; the receipt line says so.
    const warned = data.liveState?.settings_unverified === true && !data.liveState?.settings_mismatch ?
      ' · ⚠ settings unverified: the host could not confirm the model/thinking level (Send went through)' : '';
    // Routine (quiet, the box shows it): durably accepted, queued or delivered with its draft cleared. A warning, an uncertain
    // reply or a delivered Send whose draft was kept toasts.
    const kept = op.handledAck && !/unchanged draft cleared/.test(op.note || ''), undelivered = undeliveredSend(op);
    status(undelivered ? undeliveredLine(op) : (steer ? (op.acknowledged ? 'Delivered to the busy Manager at its next tool step' : op.receipt?.durable ?
      'Queued for the busy Manager: it lands at its next tool step (one long-running command delays it until that command ends); draft kept until it is queued' :
      'acceptance uncertain; querying same UUID only') :
      'Manager Send receipt: '+(op.acknowledged ? 'exact replay acknowledged' : op.receipt?.durable ?
      'durably accepted; draft kept until exact replay ACK' : 'acceptance uncertain; querying same UUID only'))+warned,!undelivered && op.receipt?.durable ? 'ok' : 'err',
      op.acknowledged ? null : 'send:'+op.messageUuid,
      !undelivered && !!op.receipt?.durable && !warned && !kept && !op.uncertain && !op.receipt.cancelled && (op.acknowledged || !op.receipt.completed));
    if (!op.acknowledged && op.receipt?.cancelled) return { reason: 'the host reports this message was cancelled before delivery' };
    if (!op.acknowledged && (op.uncertain || op.receipt?.completed || undelivered))
      return { reason: 'the host did not confirm delivery of message '+op.messageUuid.slice(0,8), uncertain: true };
  } catch (e) {
    if (op) {
      op.notSent = !posted;
      op.refused = !posted || [400,403,404,405,409,413].includes(e.status); op.uncertain = !op.refused; op.error = e.message;
      op.note = !posted ? 'Not sent before transport: '+e.message+' · draft and original retained' :
        op.refused ? 'server refused; draft retained' : 'response uncertain; querying same UUID only, never resend';
      try { if (!saveClaudeJournal(K.claudeSend,op) || op.released) return; } catch (_) {}
    }
    if (!op || op.refused) drafts?.mark(id, 'failed', 'Not sent: ' + e.message);  // an uncertain reply stays → until its receipt
    if (e.reconnectRefused) status('Not sent — Claude would not reconnect '+(selected?.title || 'this Manager')+': '+e.message+
      (/New Manager/.test(e.message) ? '' : ' Way out: ＋ New Manager starts a fresh conversation (this one stays in the list).')+' Your draft is kept.','err');
    else status((op ? 'Manager Send '+(op.refused ? 'not submitted' : 'uncertain') : 'Manager Send not submitted')+': '+e.message+' · draft retained','err',
      op && !op.refused ? 'send:'+op.messageUuid : null);
    // Only the selection's own failure blocks the selection; a Send to another conversation says so and keeps its draft.
    if (!op && !e.reconnectRefused && (!origin || selectedNow(origin)) && (e.targetValidation || [400,403,404,409].includes(e.status))) await blockClaudeTarget(e);
    return { reason: e.message, uncertain: posted && !op?.refused };
  } finally { state.sending = false; renderTarget(); }
}
// @beacon[
//   id=opc-pane@recheckClaudeSettings,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=The way out of a stale settings hold: one read-only native get_settings readback; a matching applied model/thinking clears the gate, anything else is shown in plain words. Nothing is set or sent.,
// ]
async function recheckClaudeSettings() {
  if (!isClaudeManager() || state.claudeTarget?.capabilities?.controls !== true || state.claudeControlSending) return;
  const t = {...state.claudeTarget};
  state.claudeControlSending = true; renderTarget();
  try {
    const data = claudeEnvelope(await claudeRequest('/api/claude/control',{...claudeIdentity(t),requestId:crypto.randomUUID(),operation:'get_settings'}),t);
    const r = data.settingsReadback || {};
    status(r.applied ? 'Settings re-checked: '+(r.model || 'model unknown')+' · thinking '+(r.effort || 'unknown')+
      (r.blocks_send ? ' · still held: '+((r.gate && r.gate.disclosure) || 'apply the model/thinking you want') : ' · verified, Send is open') :
      'Settings re-check did not verify: '+(r.disclosure || r.state || 'no readback')+' · apply the model/thinking you want, or try again', r.applied && !r.blocks_send ? 'ok' : 'err');
  } catch (e) { status('Settings re-check failed: '+e.message+' · nothing was changed','err'); }
  finally { state.claudeControlSending = false; await pollClaudeManager(); }
}
function applyClaudeControlReceipt(op,r) {
  if (!r) { op.error = 'receipt not found yet; query only'; return; }
  if (r.request_id !== op.requestId || r.generation !== op.target.generation) throw new Error('native control receipt mismatch');
  op.receipt = r;
  // A setter's reply still awaits readback. Uncertain keeps the operation pinned/queryable.
  // For interrupt, replied ends the control request, not the turn/background work.
  op.settled = r.applied === true || ['refused','failed','unverified','mismatch','mismatched','unsupported','superseded'].includes(r.state) ||
    (op.operation === 'interrupt' && r.state === 'replied');
  op.error = null; saveClaudeJournal(K.claudeControl,op);
  if (op.settled) resolveStatus('control:'+op.requestId, 'native control '+op.operation+' receipt: '+(r.applied === true ? 'applied and verified' : String(r.state || 'settled')), r.applied === true || op.operation === 'interrupt' ? 'ok' : 'info');
}

// @beacon[
//   id=opc-pane@controlClaude,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Explicit Manager-only native controls with persisted caller IDs and applied readback; lost replies reconcile without repeat controls or Refine/default mutation. Its state preflight waits out a host gap (claudeStateThroughGap); a POST is never repeated.,
// ]
async function controlClaude(operation,value) {
  if (state.backend === 'claude' && state.ocManagerTarget) return controlOpenCodeManager(operation,value);
  if (state.targetValidationAbort || state.pendingTarget) return status('Connecting to the selected Manager · control not submitted','info');
  if (state.claudeTarget?.source === 'host' && state.claudeTarget.role === 'Manager' && state.claudeTarget.lifecycle !== 'ended' && !isClaudeManager()) return status('Connecting · readiness is checked automatically; control not submitted','info');
  if (state.claudeTargetError) return status('native control blocked: '+state.claudeTargetError,'err');
  if (state.backend !== 'claude' || !isClaudeManager()) return status('native controls unavailable: view-only target','err');
  if (state.claudeTarget?.capabilities?.controls !== true) return status('native controls are not supported for this Neon Manager; idle Send remains available','info');
  if (state.sending || state.refineAbort || state.claudeControlSending || state.claudeJournalError) return status('native control blocked; draft retained','err');
  if (pendingClaudeControl()) return status('previous control pending/uncertain; refresh its receipt, never repeat','err');
  if (!['set_model','apply_effort','interrupt'].includes(operation)) return;
  if (operation === 'interrupt' && !confirm('Stop the Manager’s current turn? Anything a tool already did stays done (nothing is rolled back). Your draft stays in the box; nothing is sent.')) return;
  const frozen = freezeRefineTarget(), t = frozen.target;
  let op;
  state.claudeControlSending = true; renderTarget();
  try {
    const unmoved = () => { if (!sameRefineTarget(frozen)) throw new Error('target changed; control not submitted'); };
    const data = await claudeStateThroughGap(t, unmoved);
    unmoved();
    if (operation !== 'interrupt' && claudeBusy(data.liveState)) throw new Error('the Manager is busy ('+claudeBusy(data.liveState)+'); try again when it finishes, or press ■ Interrupt');
    if (!globalThis.crypto?.randomUUID) throw new Error('secure control UUID unavailable');
    op = {schemaVersion:1,target:t,requestId:crypto.randomUUID(),operation,...(value ? {value} : {}),settled:false};
    saveClaudeJournal(K.claudeControl,op); state.claudeControl = op;
    const result = claudeEnvelope(await claudeRequest('/api/claude/control',{...claudeIdentity(t),requestId:op.requestId,operation,
      ...(operation === 'set_model' ? {model:value} : operation === 'apply_effort' ? {effort:value} : {reason:'Explicit pane operator Interrupt'})}),t);
    applyClaudeControlReceipt(op,result.controlReceipt);
    status('native control '+(op.receipt?.applied === true ? 'applied and verified' : 'pending; inspect native receipt/effective readback'),'info',
      op.settled ? null : 'control:'+op.requestId);
  } catch (e) {
    if (op) { op.refused = [400,403,404,405,409,413].includes(e.status); op.error = e.message; try { saveClaudeJournal(K.claudeControl,op); } catch (_) {} }
    status('native control '+(op && !op.refused ? 'uncertain — query only' : 'not submitted')+': '+e.message,'err',op && !op.refused ? 'control:'+op.requestId : null);
    if (!op && (e.targetValidation || [400,403,404,409].includes(e.status))) await blockClaudeTarget(e);
  } finally { state.claudeControlSending = false; renderTarget(); }
}

// ---------------------------------------------------------------- Send (OpenCode path preserved)
// One destination per Send, captured before an entry's own wait. A failed pending choice stays failed for this press,
// even if an automatic retry later validates that Manager; a same-Manager reselect may finish the existing wait.
function pressBinding() {
  const choice = state.pendingTarget, press = {target: choice ? choice.target : authorityIntent(), failed: null, watching: null};
  if (choice) void watchPress(press);
  return press;
}
function watchPress(press) {
  return press.watching ||= (async () => {
    for (let choice; !press.failed && (choice = state.pendingTarget) && sameIntent(choice.target, press.target); ) {
      if (!choice.failed) await new Promise(wake => replySendWaiters.add(wake));
      if (choice.failed) press.failed = choice.failed;
    }
  })().finally(() => { press.watching = null; });
}
function pressStop(press) {
  if (press.failed) return {reason: 'Not sent: the selected Manager is not confirmed (' + press.failed + ') · draft retained'};
  const now = authorityIntent();
  if (state.pendingTarget || (press.target ? !sameIntent(now, press.target) : !!now))
    return {reason: 'The Manager choice changed; check it and Send again · draft retained'};
  return null;
}
// Return stops without writing them, so send() speaks after validation's own Ready line.
async function awaitPendingChoice(draftId, press) {
  const full = draftText(draftId), choice = state.pendingTarget;
  if (!press.failed && sameIntent(choice.target, press.target)) {
    if (!choice.failed) status('Waiting for the selected Manager to be confirmed; this Send goes there · draft retained', 'info');
    await watchPress(press);
  }
  const stop = pressStop(press);
  if (stop) return stop;
  if (draftText(draftId) !== full) return {reason: 'The draft changed while the Manager was being confirmed; Send again · draft retained'};
  return null;
}
// @beacon[
//   id=opc-pane@send,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Ordinary Send of one draft by id through the Claude, integrated OpenCode and legacy adapters. Its Manager is fixed at the press with its draft (sendWithStructure takes the press before the structure gate's wait, else this call does); before dispatch it stops with its words kept when its bound choice failed (even if a retry later validates that Manager), or when a choice is still pending or another Manager holds authority. A Send whose pressed Manager is again the newest validated choice goes there once. It waits on the existing target waiters for a pending choice's validation and writes any stop last. Bound Sends and automatic Replies keep their own binding and guards; journals, receipts and legacy focus return are unchanged.,
// ]
async function send(which, automatic = false, chainFocus, origin = null, replyCurrent = null, pressed = null) {
  const chained = chainFocus !== undefined;
  let focused = chained ? chainFocus : document.activeElement;
  // An origin (RA&S's Refine witness, Reply's chain at → Send) binds this Send to the conversation its job began on: a later
  // selection never retargets or stops it, and it waits for a Send in flight or unresolved there as Reply's automatic Send does.
  const bound = !!(origin && drafts), waits = automatic || bound;
  if (waits && (!drafts || !drafts.get(which))) return { reason: 'the staged draft no longer exists' }; // never fall back to the main box
  // A click or a key passes its event: the draft is then the box's; RA&S passes the id of the draft it refined.
  const draftId = drafts ? (typeof which === 'string' && drafts.get(which) ? which : drafts.activeId()) : null;
  if (replySends.has(draftId)) return;
  const press = waits ? null : pressed || (state.pendingTarget ? pressBinding() : null), choosing = !!press && !!state.pendingTarget;
  if (waits) replySends.add(draftId);
  if (choosing) replySends.add(draftId);
  try {
  let witness = bound ? originWitness(origin, draftId) : null;
  const refused = automatic || replyCurrent ? 'Reply not sent: ' : 'Refine & Send: not sent: ';
  if (waits) {
    const frozen=witness || freezeRefineTarget(draftId), full=draftText(draftId), actions=JSON.stringify([...state.targetActions]);
    const selected=()=>state.backend === 'claude' ? state.ocManagerTarget || state.claudeTarget : state.target;
    const sameConversation=t=>frozen.target?.backend === 'opencode' ? globalThis.opcOpenCodeManager?.same(t,frozen.target) :
      frozen.backend === 'claude' ? t?.executionId === frozen.target?.executionId && t?.uuid === frozen.target?.uuid : t?.id === frozen.target?.id;
    let announced=false;
    try {
      for (;;) {
        const t=selected();
        // This is ordinary Send's preflight wait. Same-Manager reconnect is not a choice of another Manager; a bound Send
        // asks only that its own draft is unchanged, never what is selected now.
        if (bound ? !sameRefineTarget(frozen,true) || draftText(draftId) !== full || replyCurrent && !replyCurrent() :
            state.backend !== frozen.backend || state.pageEpoch !== frozen.pageEpoch || !draftUnchanged(frozen) || draftText(draftId) !== full ||
            !sameConversation(t) || JSON.stringify([...state.targetActions]) !== actions) throw new Error('target/draft changed; check it and Send again');
        // A bound Send reads its conversation's newest identity each time (a Send it waits for may reconnect it).
        const prior=bound ? originPending(originWitness(origin,draftId)) : state.backend !== 'claude' ? null : state.ocManagerTarget ? openCodeManagerApi().pending(t) :
          !reconnectableManager(t) && pendingConversationSend(t);
        if (!state.sending && !prior) break;
        if (!announced) {
          const note=automatic ? 'Reply waiting for the earlier Send; it sends automatically once that settles.' :
            'Refined; waiting for the earlier Send, then it sends by itself to '+(frozen.target?.title || 'its Manager')+'.';
          drafts.mark(draftId,'refined',note); status(draftWho(draftId)+note,'info',null,true); announced=true;
        }
        await new Promise(wake=>replySendWaiters.add(wake));
      }
    } catch (e) { drafts.mark(draftId,'failed',refused+e.message); status(draftWho(draftId)+refused+e.message,'err'); return { reason: e.message }; }
  }
  if (press) { const stop = choosing ? await awaitPendingChoice(draftId, press) : pressStop(press); if (stop) return sendStopped(stop.reason, 'info'); }
  if (state.sending) {
    const reason = 'another Send was in flight; wait for it to settle';
    if (drafts && draftId !== drafts.activeId()) status(draftWho(draftId)+'Not sent: '+reason,'err');
    return { reason };
  }
  if (bound) witness = originWitness(origin, draftId); // after the wait: its conversation's newest identity, its draft as verified
  if (witness?.backend === 'claude') return await (witness.target?.backend === 'opencode' ? sendOpenCodeManager(draftId, witness, replyCurrent) : sendClaude(draftId, witness, replyCurrent));
  if (!bound && state.backend === 'claude' && state.ocManagerTarget) return await sendOpenCodeManager(draftId);
  if (!bound && state.backend === 'claude') return await sendClaude(draftId);
  const targetRevision = state.targetRevision;
  const box = $('transcript'), frozenDraft = witness || freezeRefineTarget(draftId);
  const full = draftText(draftId) ?? '', text = full.trim();
  if (!text) return sendStopped('nothing to send');
  if (state.refineAbort && (!drafts || draftId === drafts.activeId())) return sendStopped('a Refine is still running on this draft');
  // immutable target snapshot across awaits; a bound Send's is the session its job began on
  const t = witness ? witness.target && {...witness.target} : state.target && { ...state.target };
  if (!t) return sendStopped('no session to send to: open one in CodeNomad, or pick one');
  if (!witness && state.targetSource === 'stale' && !confirm('The CodeNomad watcher has gone quiet. Send to the last known session anyway?\n\n' + t.title)) return { reason: 'Send to the last known session was cancelled' };
  // A Manager Session runs as manager or manager-gpt (inlined: the tests lift each function out on its own).
  if (t.agent && !['manager', 'manager-gpt'].includes(t.agent) && !confirm('This session is not a Manager Session (agent: ' + t.agent + '). Send anyway?\n\n' + t.title)) return { reason: 'Send to a non-Manager session was cancelled' };
  // A bound Send names its session (manual), so the watcher's current choice cannot redirect it.
  const mode = witness ? 'manual' : ls.get(K.targetMode, 'follow');
  const revision = state.watcher?.revision;
  const body = { text, sessionId: t.id, targetMode: mode === 'follow' ? 'follow' : 'manual', watcherRevision: revision };
  let draftSavedAtSend = true; if (!drafts || draftId === drafts.activeId()) { clearTimeout(draftTimer); draftSavedAtSend = saveDraft(); }
  state.sending = true;
  $('send-btn').disabled = true;
  if (!automatic && !chained) focused = document.activeElement; // ordinary Send has not awaited yet; its disable may blur the button
  let posted = false;
  try {
    try {
      const active = (await oc('GET', '/api/session/active')).data || {};
      if (active && typeof active === 'object' && t.id in active) {
        if (!confirm('The session is busy. Queue this message for after the current turn ends?\n\nQueued Send will NOT apply the CodeNomad thinking selector or change the current generation.')) return { reason: 'queuing this message for the busy session was cancelled' };
        body.delivery = 'queue';
      }
    } catch (e) { /* server rechecks busy status before any thinking switch */ }
    if (witness ? !sameRefineTarget(witness, true) || draftText(draftId) !== full :
        state.backend === 'claude' || state.targetRevision !== targetRevision || state.target?.id !== t.id || ls.get(K.targetMode, 'follow') !== mode ||
        (mode === 'follow' && state.watcher?.revision !== revision)) throw new Error('target/selection changed; check it and Send again');
    if (!retainOriginal(full, 'Send')) return { reason: 'the original could not be saved to Recovery; see Status messages for details' };
    posted = true;
    const resp = await fetch('/api/send', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const r = await resp.json();
    if (!resp.ok) throw new Error(r.error || ('HTTP ' + resp.status));
    const id = r.data && r.data.id;
    let lastSaved = true;
    try { ls.set(K.lastSent, text); } catch (e) { lastSaved = false; }
    const copied = await copyText(text);
    let draftSaved = draftSavedAtSend, storedChanged = false;
    // A bound Send's draft clears by its own identity, whatever is selected now.
    const moved = !witness && (state.backend === 'claude' || state.targetRevision !== targetRevision);
    if (draftSaved && !moved && draftText(draftId) === full && (!drafts || draftUnchanged(frozenDraft))) {
      try {
        if (!clearSentDraft(frozenDraft, full)) storedChanged = true;
      } catch (_) { draftSaved = false; }
    } // retain edits/retarget or another tab's saved text during Send
    status('📤 sent' + (body.delivery ? ' (queued)' : '') + ' → ' + t.title + (id ? '  ' + id : '') + ' · ' + r.thinking
      + (moved ? ' · target changed; current draft retained' : '')
      + ' · original in recovery' + (copied ? '' : ' · clipboard unavailable') + (lastSaved ? '' : ' · last-sent shortcut not saved')
      + (storedChanged ? ' · stored draft changed; draft retained' : '')
      + (draftSaved ? '' : ' · draft NOT cleared: cleared draft could not be persisted/read back'), draftSaved ? 'ok' : 'err');
    setTimeout(() => refreshContext(false), 1500);
  } catch (e) {
    status('send failed: ' + e.message + ' (the text is still in the box)', 'err');
    return { reason: e.message, uncertain: posted };
  } finally { state.sending = false; $('send-btn').disabled = state.backend === 'claude'; if (!windowOverBox() && document.activeElement === focused) box.focus(); }
  } finally { if (waits || choosing) replySends.delete(draftId); }
}

// @beacon[
//   id=opc-pane@refineAndSend,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Desktop RA&S (✨📤 beside Send; its menu, setRasMenu, picks the passage): one refine('send', passage) of 'refine' (the selection or everything) or 'break' (After ---'s: the selection, else the text after the last --- line, else everything) and, only when it applied its result, the ordinary send() of THAT draft whole (by id, even after the box moved to another draft) to the Manager its Refine began on (refine's origin witness; waiting for a Send in flight there, never stopped or retargeted by another selection), dispatched as Send always is (native Claude, an OpenCode Manager, or the legacy adapter with its own existing prompts), after a 🧱 structure pass running on that draft (sendGate: Send now, ✕ Cancel send). Refine's own checks are the only stops, its status then adding that nothing was sent; no confirmation of its own. One send lease spans both steps; the button follows Send's availability (renderTarget). The following Send keeps the focus witness captured when Refine started, so a field chosen while Refine waited is not treated as Send's own unchanged permission.,
// ]
async function refineAndSend(passage) {
  // The draft it began on is the one it sends, even after the box moved to another draft meanwhile, to the conversation it
  // began on, even after another was selected meanwhile (chainFocus.origin, refine's frozen witness).
  const id = drafts ? drafts.activeId() : undefined;
  const chainFocus = {};
  if (await refine('send', passage, chainFocus) !== 'applied') return;
  // Its Send waits for a structure pass running on that draft, as Send does (sendGate: Send now, ✕ Cancel send).
  const go = () => send(id, false, chainFocus.element, chainFocus.origin);
  await (sendGate ? sendGate.send(id ?? null, go) : go());
}
// RA&S's pop-up, the phone's kind: a click on RA&S opens its two choices (while a Refine runs that click cancels it, as
// before); a choice runs refineAndSend at once if RA&S is available, as the button itself would. A click outside, Escape
// or RA&S again closes it. One of the two menus under the box at a time.
function setRasMenu(open) {
  $('ras-menu').hidden = !open; $('refine-send-btn').setAttribute?.('aria-expanded', String(open));
  if (open && $('more-menu')) setMoreMenu(false);
}
// One RA&S choice, from its menu item or (Refine, then Send) Ctrl+Alt+Shift+R: the menu closes, and it runs only while RA&S is
// available (Send's own hold), exactly as the item's click.
function rasChoice(passage) {
  setRasMenu(false);
  if (!$('refine-send-btn').disabled) return refineAndSend(passage);
}
// ⋯ under the box, the same kind of pop-up (the phone's ⋯): 📄 Paste MD, 🗨 Teams break, ↩ last sent, ↩ originals and
// ■ Interrupt, each its own button with its own handler and visibility rule. A choice, a click outside, Escape or ⋯ again
// closes it.
function setMoreMenu(open) {
  $('more-menu').hidden = !open; $('more-btn').setAttribute?.('aria-expanded', String(open));
  if (open && $('ras-menu')) setRasMenu(false);
}

// ---------------------------------------------------------------- settings UI
function renderModelSelect() {
  const p = getProvider();
  const providers = opcRefineResolver.PROVIDERS;
  if (Object.keys(providers).length && typeof $('provider-select').replaceChildren === 'function')
    $('provider-select').replaceChildren(...Object.entries(providers).map(([key, row]) => new Option(row.label, key)));
  $('provider-select').value = p;
  const sel = $('model-select'); sel.innerHTML = '';
  const models = getModels(p) || [], current = getModel(p);  // [] until the catalog answers: no second default table
  for (const m of models) sel.add(new Option(m, m));
  if (current && !models.includes(current)) sel.add(new Option(current, current)); // an override outside the catalogue stays visible and selectable
  sel.value = current || '';
  const thinking = getThink(), levels = [...opcRefineCore.THINK_LEVELS];
  if (thinking && !levels.includes(thinking)) levels.push(thinking);
  if (typeof $('think-select').replaceChildren === 'function')
    $('think-select').replaceChildren(...levels.map(level => new Option(globalThis.opcModelDescriptors?.models?.efforts.labels[level] || level, level)));
  $('think-select').value = thinking || '';
  renderOutputSettings();
}
function renderPart() {
  const part = PROMPT_PARTS.find((x) => x.id === $('part-select').value) || PROMPT_PARTS[0];
  $('part-text').value = getPart(part);
  $('part-note').textContent = ls.get(part.storage) === null ? 'default' : 'your override';
  const broken = opcRefineResolver.readPart(settingsStorage, part).invalid;
  if (broken) $('part-note').textContent += ' ⚠ invalid (a required placeholder is missing); the default is used until it is fixed';
}

function wireSettings() {
  $('provider-select').onchange = (e) => { ls.set(K.provider, e.target.value); renderModelSelect(); };
  $('model-select').onchange = (e) => { ls.set(K.model[getProvider()], e.target.value); renderOutputSettings(); };
  const paintThinking = () => {
    const level = getThink();
    $('think-select').value = level;
    paintComposerWarning(level);
    for (const which of Object.keys(ADDED)) paintAddedWarning(which, level);
  };
  opcRefineCore.watchThinkingWarning(paintThinking);
  const thinkingChanged = () => {
    opcRefineCore.thinkingChanged();
    try { opcRefineCore.thinkingChanged($('claude-sessions-frame')?.contentWindow || null); }
    catch (_) { /* no same-origin frame */ }
  };
  $('think-select').onchange = (e) => { ls.set(K.think, e.target.value); thinkingChanged(); };
  $('model-add').onclick = () => {
    const p = getProvider(); const m = (prompt('Model id for ' + providerLabel(p) + ':') || '').trim();
    if (!m) return; const list = getModels(p) || []; if (!list.includes(m)) list.unshift(m);
    ls.set(K.models[p], JSON.stringify(list)); ls.set(K.model[p], m); renderModelSelect();
  };
  $('model-remove').onclick = () => {
    const p = getProvider(); const m = $('model-select').value;
    const list = (getModels(p) || []).filter((x) => x !== m); if (!list.length) return status('keep at least one model', 'err');
    ls.set(K.models[p], JSON.stringify(list)); ls.del(K.model[p]); renderModelSelect();
  };
  $('key-clear').onclick = () => { const p = getProvider(); if (confirm('Clear the stored ' + providerLabel(p) + ' API key?')) { ls.del(K.key[p]); status('key cleared', 'ok'); } };
  $('history-mode').value = refineHistoryMode();
  $('history-mode').onchange = (e) => {
    ls.set(K.historyMode, e.target.value === 'budgeted' ? 'budgeted' : 'whole'); // one click back to the whole conversation
    e.target.value = refineHistoryMode();
    state.ctx = null;
    refreshContext();
  };
  $('ctx-kb').value = ls.get(K.ctxKb, '50');
  $('ctx-kb').onchange = (e) => {
    ls.set(K.ctxKb, String(e.target.value).trim());  // saved as typed; resolution marks an invalid value and runs the default
    const invalid = opcRefineResolver.budgetFor(settingsStorage).invalid;
    if (invalid) status('⚠ ' + invalid, 'err');
    if (refineHistoryMode() === 'budgeted') refreshContext(); // the budget only shapes a budgeted read
  };
  renderOutputSettings();
  $('output-tokens').onchange = (e) => {
    const n = Number(e.target.value);
    const policy = refineOutputPolicy(getProvider(), getModel(getProvider()));
    if (!Number.isInteger(n) || n < 1024) return status('output budget must be a whole number of at least 1024 tokens', 'err');
    if (policy && n > policy.maxTokens) return status('output budget must be 1024–' + policy.maxTokens + ' tokens for this provider/model', 'err');
    ls.set(K.outputTokens, String(n));
    renderOutputSettings();
  };
  $('output-reset').onclick = () => { ls.del(K.outputTokens); renderOutputSettings(); status(refineOutputPolicy(getProvider(), getModel(getProvider())) ? 'Refine output budget reset to this model default' : 'Refine output budget cleared · no model default is known while the model catalog (/api/app/metadata) is unavailable', 'ok'); };

  for (const part of PROMPT_PARTS) $('part-select').add(new Option(part.label, part.id));
  $('part-select').onchange = renderPart;
  $('part-save').onclick = () => {
    const part = PROMPT_PARTS.find((x) => x.id === $('part-select').value); const text = $('part-text').value;
    const missing = part.requires.filter((r) => !text.includes(r));
    if (missing.length) return status('the ' + part.id + ' part must keep ' + missing.join(', '), 'err');
    if (text === part.def) ls.del(part.storage); else ls.set(part.storage, text);
    renderPart(); status('prompt part saved', 'ok');
  };
  $('part-restore').onclick = () => { const part = PROMPT_PARTS.find((x) => x.id === $('part-select').value); ls.del(part.storage); renderPart(); status('default restored', 'ok'); };
  renderPart();
  renderModelSelect();
  paintThinking();
  // The catalog may settle after this page's first paint: repaint the Refine pickers, output settings,
  // thinking warnings and the New Manager suggestion list when it does (before that, the live getters
  // answer their empty shapes).
  globalThis.opcModelDescriptors?.subscribe?.(() => {
    renderModelSelect(); paintThinking();
    applyNativeRuntimeChoices(nm('manager-new-runtime')?.value || 'claude');
  });
}

// ---------------------------------------------------------------- wiring
let draftTimer = null;
function clearSavedDraft(original) {
  if (ls.get(K.draft) !== original) return false;
  ls.set(K.draft,'');
  if (ls.get(K.draft) !== '') throw new Error('draft clear readback failed');
  return true;
}
function saveDraft() {
  try { ls.set(K.draft, $('transcript').value);
    if (K.managerDraft) ls.set(K.managerDraft,JSON.stringify({page:state.pageEpoch,revision:state.draftRevision,token:globalThis.crypto?.randomUUID?.() || Math.random()}));
    return true; }
  catch (e) { status('draft NOT saved: browser storage unavailable/full; keep the page open and save text externally', 'err'); return false; }
}

// ---- View on the desktop, never a new tab: a handle clicked in this page (the inspector, the editor) opens View in its
// own pane right of the conversation in Claude mode (the sessions frame's opcDesktopView, which shows that pane), and in
// OpenCode mode (CodeNomad's split, no conversation column), like the header's 📄 View there, as a sheet over this pane.
// @beacon[
//   id=opc-pane@desktopOpenInView,
//   slice_labels=opc-pane,opc-view,
//   kind=ast,
//   comment=Routes desktop View to the sessions pane or lazy OpenCode sheet with unchanged handle and history ownership; sheet visibility and late frame loads notify the shared shown seam from current host state rather than capturing a render or status request.,
// ]
function desktopOpenInView(handle = null, origin = null) {
  if (document.body?.classList?.contains('claude-mode')) {
    const frame = $('claude-sessions-frame');
    const go = () => {
      let view = null; try { view = frame?.contentWindow?.opcDesktopView || null; } catch (_) { return false; }
      if (!view) return false;
      if (handle) view.open(handle, origin || { from: 'outside' }); else view.show('view');
      return true;
    };
    if (!go()) frame?.addEventListener?.('load', go, { once: true });
    return;
  }
  const sheet = $('view-sheet'), frame = $('desktop-view-frame');
  if (!sheet || !frame?.setAttribute) return;
  const view = () => { try { return frame.contentWindow?.opcGlimpseView || null; } catch (_) { return null; } };
  if (!frame._opcRefreshVisibility) {
    frame._opcRefreshVisibility = true;
    frame.addEventListener('load', () => view()?.shown?.(!sheet.hidden));
  }
  const open = () => void view()?.openHandle(handle, 'node', origin || { from: 'outside' });
  if (!frame.getAttribute('src')) {
    const query = new URLSearchParams(handle ? { handle } : {});
    if (handle) for (const key of ['from', 'where']) if (typeof origin?.[key] === 'string' && origin[key]) query.set(key, origin[key]);
    const viewUrl = '/glimpse.html' + (handle ? '?' + query : '');
    frame.setAttribute('src', globalThis.opcSource?.frameUrl?.(viewUrl) ?? viewUrl);
  } else if (handle) { if (view()) open(); else frame.addEventListener('load', open, { once: true }); }
  else if (sheet.hidden) void view()?.resume?.();
  sheet.hidden = false;
  view()?.shown?.(true);
}
function closeViewSheet() {
  const sheet = $('view-sheet'); if (!sheet || sheet.hidden) return;
  sheet.hidden = true;
  try { $('desktop-view-frame')?.contentWindow?.opcGlimpseView?.shown?.(false); } catch (_) { /* not loaded */ }
  $('transcript')?.focus?.();
}
// Where a handle clicked in this page came from, for View's root widget: in the inspector, the held call's
// conversation turn when the sessions frame knows it (opcDesktopView.turnOf), so View roots there as for a handle
// clicked in the conversation, with Show in conversation; otherwise "tapped in the inspector" or "in the editor".
function inspectorTurn() {
  if (!document.body?.classList?.contains('claude-mode')) return null;
  try {
    const callRef = globalThis.opcToolInspector?.heldCallRef?.();
    return callRef ? $('claude-sessions-frame')?.contentWindow?.opcDesktopView?.turnOf?.(callRef) || null : null;
  } catch (_) { return null; }
}
globalThis.opcOpenInView = (handle, context) => {
  const inspector = !!context?.node?.closest?.('#tool-inspector'), turn = inspector ? inspectorTurn() : null;
  desktopOpenInView(handle, { from: 'outside', where: inspector ? 'the inspector' : 'the editor', ...(turn ? { turn } : {}) });
};

// @beacon[
//   id=opc-pane@neonLoginRisk,
//   slice_labels=opc-pane,opc-neon-usage,
//   kind=ast,
//   comment=Scores the active Neon account's weekly quota risk for the desktop login chip: requires a current non-pooled reading with a deterministic future weekly reset, computes week-average pace b=U/E and shortfall s=(H-T)/H so late-week safe use and brief spikes stay quiet, ramps glow from 60% used when shortfall>0, pulses at >=90% used with s>=0.5, and builds the hover text (weekly room, reset, pace run-out, 5h window, or why unknown/stale/erroring).,
// ]
function neonLoginRisk(neon, now) {
  const clamp = (x, lo, hi) => Math.max(lo, Math.min(hi, x));
  const copyHint = 'Click to copy agy acp --login (paste in a WSL terminal)';
  const fmtPct = p => Math.abs(p - Math.round(p)) < 0.05 ? Math.round(p) + '%' : p.toFixed(1) + '%';
  const fmtSpan = sec => {
    const mins = Math.max(0, Math.round(sec / 60));
    if (mins < 60) return mins + 'm';
    if (mins < 1440) {
      const h = Math.floor(mins / 60), m = mins % 60;
      return m ? h + 'h ' + m + 'm' : h + 'h';
    }
    const d = Math.floor(mins / 1440), h = Math.floor((mins % 1440) / 60);
    return h ? d + 'd ' + h + 'h' : d + 'd';
  };
  const fmtStamp = sec => {
    try { return new Date(sec * 1000).toLocaleString([], { weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }); }
    catch (_) { return ''; }
  };
  const fmtAgo = sec => !Number.isFinite(sec) ? 'age unknown' : sec < 45 ? 'just now' :
    sec < 3600 ? Math.round(sec / 60) + ' min old' : (Math.round(sec / 360) / 10) + ' h old';
  const quiet = (reason, detail, account = null) => ({
    glow: 0, pulse: false, reason, account, title: detail + '\n' + copyHint,
  });

  if (!neon || typeof neon !== 'object') {
    return quiet('unknown', 'Neon quota: unknown (no Neon reading from pane server) · no glow');
  }
  const accounts = Array.isArray(neon.accounts) ? neon.accounts : [];
  const nextRead = sec => Number.isFinite(sec)
    ? ' · next read ' + (sec > now ? fmtStamp(sec) + ' (in ' + fmtSpan(sec - now) + ')' : 'due now') : '';
  const batchNext = Number.isFinite(neon.next_read_at) ? neon.next_read_at : null;
  if (neon.error && !accounts.length) {
    return quiet('error', 'Neon quota: meter error (' + neon.error + ')' + nextRead(batchNext) + ' · no glow');
  }
  if (!accounts.length) {
    return quiet(neon.refreshing ? 'waiting' : 'unknown',
      (neon.refreshing ? 'Neon quota: reading cached quota…' : 'Neon quota: unknown (no Neon account reading yet)') +
      nextRead(batchNext) + ' · no glow');
  }
  const isPooled = row => row.id === 'neon:host' ||
    row.provider_data?.measurement === 'pooled_estimate' ||
    row.provider_data?.observation_state === 'pooled';
  const named = accounts.filter(r => r && typeof r === 'object' && !isPooled(r));
  let target = named.find(r => r.account?.active === true) || null;
  if (!target) {
    // Only use a sole non-pooled account when no explicit active/inactive declarations exist.
    const hasInactive = named.some(r => r.account?.active === false);
    if (!hasInactive && named.length === 1) target = named[0];
  }
  if (!target) {
    return quiet('unknown', 'Neon quota: active signed-in account unknown' + nextRead(batchNext) + ' · no glow');
  }
  const label = String(target.account?.label || target.account?.identity || target.id || 'Neon');
  const pd = target.provider_data && typeof target.provider_data === 'object' ? target.provider_data : {};
  const nextAt = Number.isFinite(pd.next_read_at) ? pd.next_read_at : batchNext;
  if (neon.error) {
    return quiet('error', 'Neon (' + label + '): meter error (' + neon.error + ')' + nextRead(nextAt) + ' · no glow', label);
  }
  const measurement = pd.measurement;
  const obsState = pd.observation_state;
  if (obsState === 'missing' || measurement === 'unknown' || measurement === 'pooled_estimate') {
    return quiet('unknown', 'Neon (' + label + '): room unknown (' + (target.error || 'no observation yet') + ')' +
      nextRead(nextAt) + ' · no glow', label);
  }
  const observed = Number.isFinite(target.observed_at) ? target.observed_at : null;
  const maxAge = measurement === 'manual' ? 900 : 3600;
  const age = observed !== null && now >= observed ? now - observed
    : (Number.isFinite(target.age_seconds) ? target.age_seconds : null);
  const stale = target.stale === true || target.status === 'stale' || obsState === 'historical' ||
    target.ok !== true || (age !== null && age > maxAge);
  if (stale) {
    const why = target.error ? fmtAgo(age) + ', ' + target.error : fmtAgo(age);
    return quiet('stale', 'Neon (' + label + '): reading stale (' + why + ')' + nextRead(nextAt) + ' · no glow', label);
  }
  const windows = (Array.isArray(target.windows) ? target.windows : []).filter(w => w && typeof w === 'object');
  const expired = new Set(Array.isArray(pd.expired_windows) ? pd.expired_windows.map(String) : []);
  const weekly = windows.find(w => w.kind === 'weekly' || w.id === 'weekly');
  if (!weekly) {
    return quiet('unknown', 'Neon (' + label + '): weekly window unknown' + nextRead(nextAt) + ' · no glow', label);
  }
  const weeklyReset = Number.isFinite(weekly.resets_at) && weekly.resets_at > 0 && weekly.reset_semantics !== 'unknown'
    ? weekly.resets_at : null;
  if (weeklyReset === null) {
    return quiet('unknown', 'Neon (' + label + '): weekly reset time unknown' + nextRead(nextAt) + ' · no glow', label);
  }
  if (expired.has(String(weekly.id || '')) || expired.has('weekly') || weeklyReset <= now) {
    return quiet('reset-passed', 'Neon (' + label + '): weekly reset passed — waiting for new reading' +
      nextRead(nextAt) + ' · no glow', label);
  }
  const pctOf = w => {
    if (!w || typeof w !== 'object') return null;
    if (Number.isFinite(w.percent_used)) return clamp(w.percent_used, 0, 100);
    if (w.unit === 'percent' && Number.isFinite(w.used)) return clamp(w.used, 0, 100);
    if (w.unit === 'percent' && Number.isFinite(w.remaining)) return clamp(100 - w.remaining, 0, 100);
    return null;
  };
  const usedPct = pctOf(weekly);
  if (usedPct === null) {
    return quiet('unknown', 'Neon (' + label + '): weekly usage unknown' + nextRead(nextAt) + ' · no glow', label);
  }
  const leftPct = 100 - usedPct;
  const U = usedPct / 100;
  const weekHours = Number.isFinite(weekly.seconds) && weekly.seconds > 0 ? weekly.seconds / 3600 : 168;
  const H = (weeklyReset - now) / 3600;
  const E = Math.max(1 / 60, weekHours - H);
  const b = U > 0 ? U / E : 0;
  const T = U >= 1 ? 0 : (b > 0 ? (1 - U) / b : Infinity);
  const s = clamp((H - T) / H, 0, 1);
  const glow = U < 0.60 || s <= 0 ? 0 : clamp(s * (0.85 + 0.35 * clamp((U - 0.60) / 0.40, 0, 1)), 0, 1);
  const pulse = U >= 0.90 && s >= 0.5;

  const lines = [
    'Neon (' + label + ') weekly: ' + fmtPct(leftPct) + ' left (' + fmtPct(usedPct) + ' used) · resets ' +
      fmtStamp(weeklyReset) + ' (in ' + fmtSpan(H * 3600) + ')',
    U >= 1
      ? 'At current pace: weekly quota exhausted before reset'
      : !Number.isFinite(T)
        ? 'At current pace: no weekly burn yet — reaches reset'
        : T >= H
          ? 'At current pace: reaches reset (would run out in ~' + fmtSpan(T * 3600) + ', after reset)'
          : 'At current pace: runs out ~' + fmtStamp(now + T * 3600) + ' (in ~' + fmtSpan(T * 3600) +
            ', ' + fmtSpan((H - T) * 3600) + ' before reset)',
  ];
  const shortWin = windows.find(w => w.kind === 'rolling_5h' || w.id === '5h' || w.id === 'five_hour');
  if (shortWin) {
    const shortReset = Number.isFinite(shortWin.resets_at) && shortWin.resets_at > 0 ? shortWin.resets_at : null;
    const shortExpired = expired.has(String(shortWin.id || '')) || expired.has('5h') ||
      (shortReset !== null && shortReset <= now);
    const shortUsed = shortExpired ? null : pctOf(shortWin);
    if (shortExpired) lines.push('5h window: reset passed — new reading needed');
    else if (shortUsed !== null) {
      lines.push('5h window: ' + fmtPct(100 - shortUsed) + ' left' +
        (shortReset !== null ? ' · resets ' + fmtStamp(shortReset) + ' (in ' + fmtSpan(shortReset - now) + ')' : ''));
    }
  }
  lines.push(copyHint);
  return {
    glow, pulse, reason: glow > 0 ? (pulse ? 'pulse' : 'warn') : 'ok', account: label,
    usedPct, leftPct, hoursToReset: H, hoursToEmpty: T, shortfall: s, title: lines.join('\n'),
  };
}

function paintNeonLoginChip(button, neon, now, waitingDetail) {
  if (!button) return null;
  const risk = waitingDetail
    ? { glow: 0, pulse: false, reason: 'waiting', title: waitingDetail + '\nClick to copy agy acp --login (paste in a WSL terminal)' }
    : neonLoginRisk(neon, now);
  button.dataset.neonGlow = risk.glow > 0 ? 'true' : 'false';
  button.dataset.neonPulse = risk.pulse ? 'true' : 'false';
  button.dataset.neonReason = risk.reason;
  if (risk.glow > 0) button.style.setProperty('--neon-glow', risk.glow.toFixed(3));
  else button.style.removeProperty('--neon-glow');
  button.title = risk.title;
  return risk;
}

function wireNeonLoginChip() {
  const button = $('neon-login-copy');
  if (!button) return null;
  const sync = () => {
    const account = window.OCAccounts?.get?.($('claude-account'))?.state;
    let newest = null;
    if (account?.quotas) {
      for (const data of account.quotas.values()) {
        if (!newest || (data.receivedAt || 0) > (newest.receivedAt || 0)) newest = data;
      }
    }
    if (!newest) {
      const err = account?.quotaErrors?.size ? account.quotaErrors.values().next().value : account?.error;
      const detail = err ? 'Neon quota: unavailable (' + err + ') · no glow'
        : 'Neon quota: waiting for cached reading · no glow';
      return paintNeonLoginChip(button, null, Date.now() / 1000, detail);
    }
    const now = Number.isFinite(newest.now)
      ? newest.now + Math.max(0, (Date.now() - newest.receivedAt) / 1000) : Date.now() / 1000;
    return paintNeonLoginChip(button, newest.neon, now);
  };
  if (typeof MutationObserver === 'function') {
    const observer = new MutationObserver(sync);
    const rows = document.querySelector('[data-neon-rows]');
    const block = document.querySelector('[data-neon-accounts]');
    if (rows) observer.observe(rows, { childList: true });
    if (block) observer.observe(block, { attributes: true, attributeFilter: ['data-stale'] });
  }
  setInterval(sync, 30000);
  sync();
  return sync;
}

// @beacon[
//   id=opc-pane@wire,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=The desktop main drafts controls recovery and shortcuts surround shared core Reply. The header keeps plain Neon login copy plus its existing cached quota glow; its unchanged count-button slot reads Neon and Claude concurrently only on click, with independent results in one popover and stale replies rejected. Neon groups live execution ids with unidentified processes separate; raw process count alone decides sign-in. Claude reads the host's open inventory. Failures show unavailable, never zero. Reply keeps its Programs lookup and owns shortcuts while open; Manager delivery uses its retained-id adapter. Only non-Manager OpenCode transfers use the legacy owner; main RA&S and dictation stay unchanged.,
// ]
function wire() {
  const box = $('transcript');
  box.value = ls.get(K.draft, ''); draftChanged();
  // The drafts: the old single draft becomes the first (yellow) one; the box shows the active draft as it was left.
  if (globalThis.opcDrafts && typeof document.createElement === 'function' && $('drafts')) {
    try {
      drafts = opcDrafts.create({prefix: 'pane_drafts_v1', page: state.pageEpoch});
      const d = drafts.load(box.value); shownDraft = d.id;
      if (box.value !== d.text) { box.value = d.text; draftChanged(); saveDraft(); }
      opcDrafts.mount($('drafts'), drafts, {pick: switchDraft, add: () => switchDraft(null), act: (kind, id) => void draftAction(kind, id)});
      drafts.onChange(what => { if (what === 'sync' && drafts.activeId() !== shownDraft) showActiveDraft(); else paintDraftBox(); });
      drafts.onChange(renderOlderManager);
      globalThis.addEventListener?.('storage', e => drafts?.sync(e));
      paintDraftBox();
    } catch (e) { drafts = null; $('drafts').hidden = true; status('drafts unavailable (' + e.message + '); the box keeps one draft as before', 'err'); }
  } else if ($('drafts')) $('drafts').hidden = true;
  // Shared Reply uses the page core, with direct Manager delivery and its own kept pills.
  // Only non-Manager OpenCode follow/manual hands over to the deferred desktop owner.
  if (globalThis.opcReply) wireReplyAdmission();
  globalThis.opcReply?.configure({ host: {
    target() {
      const oc = state.ocManagerTarget, t = state.claudeTarget;
      if (state.backend === 'claude' && oc) return { session: 'opencode:' + oc.sessionId, name: oc.title || 'the Manager' };
      if (state.backend === 'claude') return t ? { session: 'claude:' + t.executionId, name: t.title || 'the Manager' } : null;
      return state.target ? { session: 'opencode:' + state.target.id, name: state.target.title || 'the session' } : null;
    },
    // The selected target frozen as a chain's origin (with drafts): its Send then goes there whatever is selected later.
    origin() { return drafts ? freezeRefineTarget(null, true) : null; },
    managerPair(session) {
      const [backend, id] = session.split(':', 2);
      return currentManagerFrame()?.read(backend === 'opencode' ? {sessionId:id} : {executionId:id}, true);
    },
    managerOrigin: replyManagerOrigin,
    deliver(context) {
      const origin=context.to, target=origin.target || origin;
      if (origin.backend === 'claude' || !origin.target) return deliverCoreReply({...context,to:target});
      // Explicit day-3 exception: non-Manager OpenCode follow/manual words transfer
      // once to the existing desktop owner. This is acceptance of the handoff,
      // not a retained-id delivery claim for the text-only legacy transport.
      const text=context.text, automatic=true, originals=null, replyCurrent=null;
      if (!drafts) throw new Error('drafts are unavailable on this page');
      const alt = originals && originals.length ? { text: originals.join('\n\n'), kind: 'original' } : null;
      const d = drafts.stage(text, alt);
      // Said once as its chip appears: it is its own draft, sent by id, so the box, ＋ and dictation cannot touch it (drafts.stage).
      status('↩ Reply sending by itself from its ' + drafts.nameOf(d.id) + ' chip · the box is untouched: keep dictating, ＋ is safe', 'info');
      void send(d.id,automatic,undefined,origin,replyCurrent);
      return {acknowledged:true,handedOver:true,sendId:context.sendId};
    },
    focus() { box.focus({ preventScroll: true }); } } });
  if (drafts) globalThis.opcReply?.shelf?.($('drafts'));
  box.addEventListener('compositionstart', () => { state.draftComposing = true; });
  box.addEventListener('compositionend', () => { state.draftComposing = false; });
  box.addEventListener('input', () => { draftChanged(); clearTimeout(draftTimer); draftTimer = setTimeout(saveDraft, 400); renderOlderManager(); });
  $('refine-btn').onclick = refine;
  // 🧱 The structure pass (desktopStructure): Send waits for a pass running on its draft; #structure's ↶ and ✕ Cancel send.
  startStructure();
  startDictation();
  $('send-btn').onclick = () => sendWithStructure();
  if ($('structure-undo')) $('structure-undo').onclick = () => {
    if (!structure?.undo(drafts ? drafts.activeId() : null)) status('🧱 ↶ no longer applies: the draft changed above what the pass edited.', 'err');
    structureBar('');
  };
  if ($('structure-cancel')) $('structure-cancel').onclick = () => void sendGate?.cancel();
  if ($('older-manager-move')) $('older-manager-move').onclick = () => void moveToCurrentManager();
  if ($('refine-send-btn')) {
    $('refine-send-btn').onclick = () => state.refineAbort ? refineAndSend() : setRasMenu($('ras-menu').hidden);
    for (const [id, passage] of [['ras-refine', 'refine'], ['ras-break', 'break']]) $(id).onclick = () => rasChoice(passage);
  }
  if ($('more-btn')) {
    $('more-btn').onclick = () => setMoreMenu($('more-menu').hidden);
    $('more-menu').addEventListener('click', () => setMoreMenu(false), true);  // a choice closes it, then runs as its button always did
    $('paste-md-btn').onclick = () => typeof opcPasteMarkdown === 'object' ? opcPasteMarkdown.paste(box, { status })
      : status('📄 Paste MD is unavailable: reload the page', 'err');
  }
  document.addEventListener('pointerdown', (e) => {
    const outside = (menu) => !e.target?.closest?.(menu);
    if ($('ras-menu')?.hidden === false && outside('#ras-menu, #refine-send-btn')) setRasMenu(false);
    if ($('more-menu')?.hidden === false && outside('#more-menu, #more-btn')) setMoreMenu(false);
  }, true);
  $('restore-btn').onclick = () => {
    const last = ls.get(K.lastSent);
    if (drafts) {  // a draft of its own, so no draft (and no running Refine or Send) is touched
      if (!last) return status('nothing sent yet', 'err');
      try { drafts.add(last); showActiveDraft(); status('last sent message restored as a draft of its own', 'ok'); } catch (e) { status('not restored: ' + e.message, 'err'); }
      return;
    }
    if (state.refineAbort || state.sending) return status('wait for Refine/Send before restoring', 'err');
    if (!last) return status('nothing sent yet', 'err');
    if (box.value.trim() && !confirm('Replace what is in the box with the last sent message?')) return;
    if (box.value && !retainOriginal(box.value, 'last-sent restore')) return;
    box.value = last; draftChanged(); saveDraft(); box.focus();
  };
  $('recovery-btn').onclick = showRecovery;
  // The details over the box: closed by default, open or closed as it was left in this browser.
  const details = $('dictation-details');
  if (details) {
    details.open = ls.get(K.dictationDetailsOpen, 'false') === 'true';
    details.addEventListener?.('toggle', () => { try { ls.set(K.dictationDetailsOpen, String(details.open)); } catch (_) { /* display preference only */ } });
  }
  // The Running section's height: the bar under it (dragged down, the section grows; the box below takes what is left).
  columnDivider($('running-divider'), $('editor-main'), '--running-split', K.runningSplit, 16, 4, 60, false, {axis: 'y', pane: $('running-pane')});
  columnDivider($('main-divider'), $('pane-layout'), '--main-split', K.mainSplit, 40, 0, 80);
  columnDivider($('tool-divider'), $('pane-editor'), '--tool-split', K.toolSplit, 45, 20, 85, true);
  for (const button of document.querySelectorAll?.('[data-pane-toggle]') || []) button.onclick = () =>
    button.dataset.paneToggle === 'view' && !document.body?.classList?.contains('claude-mode') ? desktopOpenInView() : paneToggles(button.dataset.paneToggle);
  $('claude-sessions-frame')?.addEventListener?.('load', () => paneToggles()); // a (re)loaded sessions page gets its hide-*/view-on marks again
  if ($('usage-toggle')) { $('usage-toggle').onclick = () => usageToggle(true); usageToggle(); }
  if ($('neon-login-copy')) {
    $('neon-login-copy').onclick = async () => {  // the header's Neon sign-in command, copied for a WSL terminal
      const command = $('neon-login-copy').dataset.copy;
      const copied = await copyText(command);
      status(copied ? 'copied: ' + command + ' · paste it in a WSL terminal' : 'clipboard unavailable: type ' + command + ' in a WSL terminal', copied ? 'ok' : 'err');
    };
    wireNeonLoginChip();
  }
  let sessionCountRequest = 0;
  if ($('neon-open-check')) $('neon-open-check').onclick = () => {
    const request = ++sessionCountRequest;
    return Promise.all([
      ['Neon', 'neon', '/api/neon/sessions'], ['Claude', 'claude', '/api/claude/open-sessions'],
    ].map(async ([backend, id, url]) => {
      const neon = backend === 'Neon';
      const summary = $(id + '-session-summary'), list = $(id + '-session-list'), checked = $(id + '-session-checked');
      summary.textContent = `Checking ${backend} sessions…`;
      checked.textContent = 'Waiting for a fresh census. Neon login copy stays available.';
      list.replaceChildren();
      try {
        // Deliberate reading: no timeout, polling, cached zero, or dependency on the copy button.
        const response = await fetch(url, {cache: 'no-store'});
        const reading = await response.json();
        if (request !== sessionCountRequest) return;
        const count = neon ? reading.sessionCount : reading.count;
        if (!response.ok || reading.schemaVersion !== 1 || reading.ok !== true ||
            !Number.isInteger(count) || count < 0 || !Number.isInteger(reading.count) || reading.count < 0 ||
            !Array.isArray(reading.sessions) || reading.sessions.length !== reading.count ||
            !reading.sessions.every(row => row && typeof row.label === 'string' &&
              (neon ? Number.isInteger(row.pid) && row.pid > 0 &&
                (row.execution_id == null || typeof row.execution_id === 'string') : typeof row.execution_id === 'string')))
          throw Error(reading.error || 'The census did not return a complete reading');
        const groups = new Map();
        for (const row of reading.sessions) {
          const key = row.execution_id || row.pid;
          if (!groups.has(key)) groups.set(key, {...row, pids: []});
          if (row.pid) groups.get(key).pids.push(row.pid);
        }
        if (groups.size !== count) throw Error('The census session identities are incomplete');
        const asOf = reading.readAt ? 'Checked ' + new Date(reading.readAt).toLocaleTimeString() : 'Fresh reading';
        summary.textContent = `${count} ${backend} sessions open` +
          (neon ? `: ${reading.count === 0 ? 'safe to sign in' : 'not safe to sign in'}` : '');
        checked.textContent = asOf + (neon ? ` · ${reading.count} native agy processes` :
          ' · Host sessions not proved closed; unknown ownership is labelled below.');
        for (const session of groups.values()) {
          const item = document.createElement('li');
          item.textContent = (session.program ? session.program + ' · ' : '') + session.label +
            ' · ' + (session.execution_id || 'execution id unavailable; counted separately') +
            (session.pids.length ? ' · PID' + (session.pids.length === 1 ? ' ' : 's ') + session.pids.join(', ') : '') +
            (neon && session.onHostList === false ? ' · not on the host’s list' : '') +
            (session.namingError ? ' · ' + session.namingError : '') +
            (!neon && session.owner ? ' · owner ' + session.owner : '');
          list.append(item);
        }
      } catch (error) {
        if (request !== sessionCountRequest) return;
        summary.textContent = `${backend} session count unavailable`;
        checked.textContent = error.message || 'The census did not finish. Click the count button to try again.';
        status(summary.textContent + ': ' + checked.textContent, 'err');
      }
    }));
  };
  // 📊 Tokens docks under every pane; its bar is the band's top edge, so dragging it up makes the band taller (fromRight).
  columnDivider($('tokens-divider'), document.body, '--tokens-split', K.tokensSplit, 40, 10, 85, true, {axis: 'y', pane: $('tokens-dock')});
  if ($('tokens-open')) { $('tokens-open').onclick = () => tokensDock(true); tokensDock(); }
  $('recovery-close').onclick = () => $('recovery-dialog').close();
  $('backend-select').onchange = (e) => setBackend(e.target.value);
  if ($('claude-settings-recheck')) $('claude-settings-recheck').onclick = () => void recheckClaudeSettings();
  $('claude-reselect').onclick = reselectCurrentManager;
  wireNewManager(); $('claude-sessions-frame')?.addEventListener?.('load', () => { wireNewManager(); syncComposerCardWatch(); });
  $('claude-model-apply').onclick = () => controlClaude('set_model',$('claude-model').value);
  $('claude-effort-apply').onclick = () => controlClaude('apply_effort',$('claude-effort').value);
  if ($('claude-interrupt-now')) $('claude-interrupt-now').onclick = () => controlClaude('interrupt');
  if ($('claude-send-release')) $('claude-send-release').onclick = () => releaseClaudeSend();
  if ($('claude-journal-export')) $('claude-journal-export').onclick = () => exportClearClaudeJournal();
  if ($('opencode-model')) $('opencode-model').onchange=()=>fillOpenCodeModels($('opencode-model'),$('opencode-variant'),state.ocManagerCatalog);
  if ($('opencode-model-apply')) $('opencode-model-apply').onclick=()=>controlOpenCodeManager('set_model');
  if ($('opencode-refresh')) $('opencode-refresh').onclick=()=>pollOpenCodeManager();
  if ($('opencode-send-release')) $('opencode-send-release').onclick=()=>void releaseOpenCodeSend();
  globalThis.addEventListener?.('storage',e=>{ if (e.key === K.managerDraft) draftChanged(); });
  $('target-select').onchange = (e) => {
    if (state.backend === 'claude') return;
    ls.set(K.targetMode, e.target.value); invalidateTarget(); state.target = null; resolveTarget();
  };
  $('ctx-refresh').onclick = () => refreshContext(true);
  $('native-no-context').onchange = (e) => {
    try { ls.set(K.nativeNoContext, e.target.checked ? 'true' : 'false'); }
    catch (_) { e.target.checked = ls.get(K.nativeNoContext, 'false') === 'true'; return status('Context choice not saved; unchanged', 'err'); }
    state.ctx = null;
    if (state.refineAbort) { state.refineAbort.reason_ = 'context'; state.refineAbort.abort(); }
    for (const ctrl of jobs.values()) { ctrl.reason_ = 'context'; ctrl.abort(); }
    renderTarget();
  };
  $('ctx-view').onclick = showRefineView;
  $('ctx-close').onclick = () => $('ctx-dialog').close();
  if ($('view-sheet-close')) $('view-sheet-close').onclick = closeViewSheet;
  document.addEventListener('keydown', (e) => {
    const sendKey = (e.key === 'Enter' && e.ctrlKey && !e.shiftKey && !e.altKey)          // Ctrl+Enter
      || (e.key === 'Enter' && e.ctrlKey && e.altKey && e.shiftKey)                       // Ctrl+Alt+Shift+Enter (ULTIMATE ULTIMATE)
      || (e.key === 'F11' && e.shiftKey) || (e.key === 'F4' && !e.ctrlKey && !e.altKey);  // Shift+F11 (AHK) / F4
    const refineKey = e.altKey && !e.ctrlKey && /^(r|R)$/.test(e.key);  // Alt+R (Alt+Shift+R and Caps Lock's Alt+R too)
    // Ctrl+Alt+Shift+R: RA&S's Refine, then Send. Not Alt+Shift+R: Chrome hands an extension's command its key before the
    // page (Obsidian Web Clipper's reader holds Alt+Shift+R in Dan's profile), and no extension may take a Ctrl+Alt key.
    const rasKey = e.ctrlKey && e.altKey && e.shiftKey && !e.metaKey && (e.code === 'KeyR' || /^(r|R)$/.test(e.key));
    const teamsKey = e.ctrlKey && !e.shiftKey && !e.altKey && !e.metaKey && /^(m|M)$/.test(e.key);
    // The reply view owns the screen: this page's shortcuts are its, and nothing below this line, now or later, reaches the box it covers.
    // The RA&S key is its ✨ Refine there, as Alt+R (its RA&B and its pills' RA&S each offer several choices).
    if (globalThis.opcReply?.isOpen?.()) {
      if (sendKey || refineKey || rasKey) { e.preventDefault(); globalThis.opcReply.shortcut(refineKey || rasKey ? 'refine' : 'go'); }
      return;
    }
    // An Edit Note window hears its own keys first (note-editor.js; the RA&S key is its ✨ Refine); none reaches the box it covers.
    if (rasKey && windowOverBox()) { e.preventDefault(); return; }
    if (e.key === 'Escape' && $('view-sheet')?.hidden === false) { e.preventDefault(); closeViewSheet(); return; }
    if (e.key === 'Escape' && $('ras-menu')?.hidden === false) { e.preventDefault(); setRasMenu(false); return; }
    if (e.key === 'Escape' && $('more-menu')?.hidden === false) { e.preventDefault(); setMoreMenu(false); return; }
    // Ctrl+M anywhere on this page opens the Teams break for the box (in the box itself teams-break.js has already opened it),
    // never for a box a Reply or Edit Note window covers.
    if (teamsKey && !e.defaultPrevented && typeof opcTeamsBreak === 'object' && !windowOverBox()) {
      e.preventDefault(); if ($('more-menu')) setMoreMenu(false); opcTeamsBreak.open($('transcript')); return;
    }
    // Reading/copying/resizing a tool must never submit or refine dictation.
    if ((sendKey || refineKey || rasKey) && e.target?.closest?.('#tool-inspector, #inspector-outer-divider')) {
      e.preventDefault(); return;
    }
    if (sendKey) { e.preventDefault(); sendWithStructure(); return; }
    if (rasKey) { e.preventDefault(); rasChoice('refine'); return; }
    if (refineKey) { e.preventDefault(); refine(); }
  });
  wireSettings();
}

// @beacon[
//   id=opc-pane@paneActivityLease,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Holds a lease on the pane server while Send, Refine, a Manager control, a launch or an incident resolve runs (the server cannot see a Refine's provider call or a Send from journal to receipt), so start.sh restart waits for a quiet moment; leases expire if the tab closes.,
// ]
function paneActivity(kind, work) {
  return async function (...args) {
    // Fire-and-forget beacons: never a delay before the work, never a failure of it.
    const beacon = globalThis.navigator?.sendBeacon?.bind(globalThis.navigator);
    if (typeof beacon !== 'function' || typeof Blob !== 'function') return work.apply(this, args);
    const id = globalThis.crypto?.randomUUID?.() || 'activity-'+Date.now()+'-'+Math.random().toString(36).slice(2);
    const post = active => { try { beacon('/api/pane-activity', new Blob([JSON.stringify({schemaVersion:1, id, kind, active})], {type:'text/plain'})); }
      catch (_) { /* best effort: the restart gate also sees the server's own requests */ } };
    post(true);
    const renew = setInterval(() => post(true), 60000);
    try { return await work.apply(this, args); } finally { clearInterval(renew); post(false); }
  };
}
send = paneActivity('send', send);
refine = paneActivity('refine', refine);
refineAndSend = paneActivity('send', refineAndSend);  // one lease across its Refine and its Send
controlClaude = paneActivity('control', controlClaude);
controlOpenCodeManager = paneActivity('control', controlOpenCodeManager);
recheckClaudeSettings = paneActivity('control', recheckClaudeSettings);
launchNewManager = paneActivity('launch', launchNewManager);
refineAdded = paneActivity('refine', refineAdded);
refineAddedAndSend = paneActivity('launch', refineAddedAndSend);  // one lease across its Refine and its launch
sendOpening = paneActivity('send', sendOpening);
sendOpeningOpenCode = paneActivity('send', sendOpeningOpenCode);
moveToCurrentManager = paneActivity('send', moveToCurrentManager);
resolveClaudeIncident = paneActivity('resolve', resolveClaudeIncident);

// @beacon[
//   id=opc-pane@main,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Starts the desktop editor and existing target recovery and polling. After saved-target validation, focuses the main draft only if no Reply or local/framed note covers it and focus has not moved since startup; no extra wait or focus owner.,
// ]
async function main() {
  const focused = document.activeElement;
  wire();
  initializeClaudeJournal();
  await initializeTargetState();
  // Native recovery/polling must never wait for unrelated OpenCode services.
  if (state.claudeJournalError) status('native recovery blocked: '+state.claudeJournalError,'err');
  else if (!state.claudeTargetError) status(state.backend === 'claude' ? state.nativeTargetStatus : 'ready', 'ok');
  setInterval(pollWatcher, 700);
  setInterval(loadSessions, 60000);
  syncComposerCardWatch();
  if (hasPendingClaudeWork()) void pollClaudeManager({fromClock: true});
  setInterval(() => { if (state.target && !state.refineAbort) refreshContext(false); }, 30000);
  if (!windowOverBox() && document.activeElement === focused) $('transcript').focus();
  // Also allow a cold OpenCode page to switch to Claude while that service is
  // unavailable: all native timers are already running, and these are independent.
  if (state.backend !== 'claude') { void loadSessions(); void pollWatcher(); }
}
main();
