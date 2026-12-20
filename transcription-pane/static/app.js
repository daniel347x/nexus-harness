/* Transcription Control · Manager App desktop pane.
 *
 * Dan dictates into the box (Wispr Flow types there), Refine cleans it with the selected Manager's conversation as
 * context or with the chosen provider, and Send posts one explicit target through POST /api/send (role:primary by
 * default, or role:inbox, role:desk or a named session). The Managers surface is the only surface; the session
 * frame on the right selects a Manager, and every press refreshes live Room state from GET /api/v2/sessions/<sid>
 * and GET /api/v2/managers. Pre-C7 delivery journal entries stay visible read-only in the recovery banner until
 * Dan dismisses them. Refine keeps the shared settings, prompts and caption; no client deadline ends a request.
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
  lastSent: 'pane_last_sent',
  draft: 'pane_draft',
  recovery: 'pane_originals_v1',
  outputTokens: 'pane_refine_output_tokens',
  claudeTarget: 'pane_claude_target_v1',
  nativeNoContext: 'pane_claude_no_context_v1',
  managerTarget: 'pane_manager_target_v1',
  managerDraft: 'pane_manager_draft_v1',
  // display only: column widths (percent) and the details over the box
  mainSplit: 'pane_main_split_v1',
  toolSplit: 'pane_tool_split_v1',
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
    if (!globalThis.opcBrowserStorage) return localStorage.setItem(k, v);
    return opcBrowserStorage.write(localStorage, k, v);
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
// The clipboard is supplemental: a write ends by its own answer or the browser's refusal.
async function copyText(text) {
  try { await navigator.clipboard.writeText(text); return true; }
  catch (e) { return false; }
}
function showRecovery() {
  try {
    const extra=[];
    for (let i=0;i<localStorage.length;i++) { const key=localStorage.key(i); if (key?.startsWith('pane_manager_original_v1:')) extra.push(JSON.parse(ls.get(key))); }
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
        if (!retainOriginal(box.value, 'restore')) return;
      }
      box.value = text; draftChanged(); const saved = saveDraft(); box.focus(); $('recovery-dialog').close();
      status('original restored from browser-local recovery' + (saved ? '' : ' · draft NOT saved; keep page open/save externally'), saved ? 'ok' : 'err');
    };
    $('recovery-dialog').showModal();
  } catch (e) { status('recovery unavailable: ' + e.message, 'err'); }
}

// ---------------------------------------------------------------- target session
const state = {
  targetRevision: 0,
  draftRevision: 0, pageEpoch: globalThis.crypto?.randomUUID?.() || String(Date.now()) + '-' + Math.random(),
  ctx: null,             // { sid, text, bytes, turns, at }
  refineAbort: null,
  backend: 'claude',
  claudeTarget: null,
  nativeTargetStatus: 'no target', targetValidation: 0, targetValidationAbort: null,
  targetChannel: null, editorId: null, targetActions: new Map(),
  claudeTargetHint: null, claudeTargetError: null, claudeManager: null,
  claudeControlSending: false,
  pendingTarget: null, choiceEpoch: 0,
  claudeLaunch: null,
  ocManagerTarget: null, ocManager: null, ocManagerError: null,
  ocModels: null, ocModelsForSid: null, ocModelsLoading: false, ocModelsError: null, ocModelsSeq: 0, ocModelsAbort: null, ocChoicesSyncedFor: null,
  managerMove: null,
  roomSession: null, roomSessionError: null, roomManagers: null, roomManagersError: null,
  modelCatalog: null, modelCatalogError: null,
  c7LegacyKeys: [],
  refineViewMode: undefined,
};
// Several drafts (drafts.js, mounted by wire()): the box shows the active one; each Refine and Send keeps the draft it
// started on. null without drafts.js (the offline fixtures, an older page): one box, exactly as before.
let drafts = null, shownDraft = null;
// Only Reply's automatic Sends wait; each staged id has one owner until its ordinary Send returns.
const replySends = new Set(), replySendWaiters = new Set();
// Each draft's running Refine (key: its draft id): its AbortController; only Dan's explicit Cancel ends it.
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
// The Refine slot and Send's hold follow the active draft's own Refine: its ⏹ Cancel, or ✨ Refine.
function syncRefine(doneLabel = null) {
  if (!drafts) return;
  const ctrl = jobs.get(drafts.activeId()) || null;
  state.refineAbort = ctrl;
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
//   comment=Freeze the selected Manager target and press-time sendTarget (#send-target-select) with monotonic target/page/draft revisions (with drafts, also the draft, its own text revision and the persisted version's key and bytes) before awaits; context outages never imply deliberate no-context. origin=true (with drafts: a background Refine, RA&S's Send, a session-start box's Refine) marks the witness as bound to this conversation and its captured sendTarget so sameRefineTarget never asks whether it is still the selection.,
// ]
function freezeRefineTarget(id = drafts ? drafts.activeId() : null, origin = false) {
  return Object.freeze({backend: state.backend, targetRevision: state.targetRevision,
    draftRevision: state.draftRevision, pageEpoch: state.pageEpoch,
    ...(drafts ? {draftId: id, draftRev: drafts.get(id)?.rev ?? -1, draftWitness: drafts.witnessOf?.(id) || null} : {}),
    ...(origin && drafts ? {origin: true} : {}),
    noContext: state.backend === 'claude' && ls.get(K.nativeNoContext, 'false') === 'true',
    sendTarget: sendTargetValue(),
    target: state.ocManagerTarget ? Object.freeze({...state.ocManagerTarget}) : state.claudeTarget ? Object.freeze({...state.claudeTarget}) : null});
}

// Whether a frozen witness's conversation is the one selected now: a display and freshness question for an origin-bound
// job (its context line, the newest identity of the same conversation), never a reason to stop it.
function selectedNow(frozen) {
  if (!frozen || state.backend !== frozen.backend) return false;
  if (frozen.target?.backend === 'opencode' || state.ocManagerTarget) return globalThis.opcOpenCodeManager?.same(state.ocManagerTarget, frozen.target) === true;
  return !!state.claudeTarget && !!frozen.target && state.claudeTarget.executionId === frozen.target.executionId &&
    (state.claudeTarget.source === 'room' ? frozen.target.source === 'room' : state.claudeTarget.uuid === frozen.target.uuid);
}
// An origin-bound Send's witness: the conversation its job began on (the newest identity of that same conversation while it
// is still the selection, since a reconnect may have advanced its generation) and this draft as it stands now.
function originWitness(origin, id) {
  const fresh = selectedNow(origin) ? (origin.target?.backend === 'opencode' ? state.ocManagerTarget : state.claudeTarget) : null;
  return Object.freeze({...origin, origin: true, target: fresh ? Object.freeze({...fresh}) : origin.target,
    ...(drafts ? {draftId: id, draftRev: drafts.get(id)?.rev ?? -1, draftWitness: drafts.witnessOf?.(id) || null} : {})});
}
// The page, (draft) and target a frozen witness names are still as frozen. An origin-bound witness (frozen.origin: a
// background Refine, RA&S's Send, Reply's automatic Send) keeps the conversation it began on, so a later selection never
// retargets or stops it: only its page and its own draft must hold; the host judges that target itself (revalidateRefineTarget).
function sameRefineTarget(frozen, draft = false) {
  if (frozen.origin) return state.pageEpoch === frozen.pageEpoch && (!draft || draftUnchanged(frozen));
  if (state.backend !== frozen.backend || state.targetRevision !== frozen.targetRevision ||
      state.pageEpoch !== frozen.pageEpoch || (draft && !draftUnchanged(frozen))) return false;
  if (frozen.backend !== 'claude') return false;
  if ((ls.get(K.nativeNoContext, 'false') === 'true') !== frozen.noContext) return false;
  if (frozen.target?.backend === 'opencode' || state.ocManagerTarget)
    return globalThis.opcOpenCodeManager?.same(state.ocManagerTarget,frozen.target) === true;
  const current = state.claudeTarget, original = frozen.target;
  if (!original || !current) return original === current;
  if (original.source === 'room' || current.source === 'room') {
    return ['targetRef','source','backend','executionId','generation','role','scope'].every(k => current[k] === original[k]);
  }
  return ['targetRef','storeRef','sessionRef','scopeRef','leafRef','fileEpoch','uuid','leafUuid','scope','source','executionId','generation'].every(k=>current[k] === original[k]);
}

// draft false: a Refine of a box that is not the main draft (a session-start box, refineAdded) checks the target alone.
async function revalidateRefineTarget(frozen, signal, context = null, draft = true) {
  if (!sameRefineTarget(frozen, draft)) throw new Error('Refine target/draft changed; original retained');
  if (frozen.target?.backend === 'opencode' && !frozen.noContext) {
    const data = await openCodeManagerApi().validate(frozen.target.sessionId, signal);
    const actual = roomOpenCodeTargetFromSession(data, frozen.target.sessionId);
    if (!openCodeManagerApi().same(actual, frozen.target)) throw new Error('OpenCode Manager identity changed; original retained');
  } else if (frozen.backend === 'claude' && frozen.target && !frozen.noContext) {
    if (frozen.target.source === 'room') {
      const actual = await fetchClaudeTarget(frozen.target.executionId, signal);
      if (!['source','backend','executionId','generation','role','scope'].every(k => actual[k] === frozen.target[k])) {
        throw new Error('Claude source/path/epoch changed; original retained');
      }
    } else {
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
  }
  if (!sameRefineTarget(frozen, draft) || signal?.aborted) throw new Error('Refine canceled or target/draft changed; original retained');
}
function setBackend(backend) {
  if (backend !== 'claude') return status('Only the Managers surface is available','info');
  invalidateTarget(); state.backend = 'claude';
  renderTarget();
}
function targetRefValid(ref) { return typeof ref === 'string' && /^[A-Za-z0-9_-]{24,64}$/.test(ref); }
function isHostBackend(b) { return b === 'claude' || b === 'antigravity'; }
// The engine is an explicit field on a Room session row or target, never guessed from an id or label.
function engineOf(t) {
  if (!t || typeof t !== 'object') return null;
  const stated = typeof t.engine === 'string' && t.engine ? t.engine
    : typeof t.backend === 'string' && t.backend ? t.backend
    : typeof t.runtime === 'string' && t.runtime ? t.runtime : null;
  return stated || null;
}
function hostExecutionMatches(t) {
  const engine = engineOf(t);
  if (!isHostBackend(engine) || typeof t.executionId !== 'string' || !t.executionId) return false;
  if (t.source === 'room') return t.targetRef === t.executionId && targetRefValid(t.executionId);
  return typeof t.uuid === 'string' && !!t.uuid && t.executionId.endsWith(t.uuid);
}
// @beacon[
//   id=opc-pane@roomTargetFromSession,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Normalize a live GET /api/v2/sessions/<sid> Room payload into a desktop Claude/Antigravity target object (id, targetRef, executionId, role, seat, holdsSeat, isPrimary with honest null absence on archived rows, generation, lifecycle, state, process, turn, turnLive, model, capabilities).,
// ]
function roomTargetFromSession(data, sid) {
  const fail = reason => { throw new Error('Room Manager target validation failed: ' + reason + '; reselect'); };
  if (!data || typeof data !== 'object' || data.ok !== true) fail('response missing ok=true');
  const meta = data.session;
  if (!meta || typeof meta !== 'object') fail('session object missing');
  if (meta.id !== sid) fail('session identity mismatch');
  const backend = engineOf(meta);
  if (!isHostBackend(backend)) fail('recorded engine is not Claude or Antigravity');
  const archived = data.copy === 'historical' || meta.copy === 'historical' || meta.archived === true;
  const rawRole = typeof meta.role === 'string' && meta.role ? meta.role : null;
  const lowerRole = rawRole ? rawRole.toLowerCase() : '';
  const isMgr = meta.is_manager === true || lowerRole === 'manager' || lowerRole === 'manager_sub';
  const role = isMgr ? 'Manager' : rawRole;
  const generation = Number.isSafeInteger(meta.generation) && meta.generation >= 1 ? meta.generation : null;
  const closed = meta.state === 'closed' || meta.close_requested_at != null;
  const processGone = meta.process === 'gone';
  const lifecycle = closed ? 'ended' : processGone ? 'sleeping' : meta.state === 'open' ? 'live' : null;
  const canSend = !archived && isMgr && !closed && !processGone;
  const canControl = !archived && isMgr && !closed && backend === 'claude';
  const canReconnect = !archived && isMgr && meta.close_requested_at == null && processGone;
  return {
    schemaVersion: 1,
    backend,
    engine: backend,
    source: 'room',
    id: sid,
    targetRef: sid,
    executionId: sid,
    uuid: typeof meta.native_id === 'string' && meta.native_id ? meta.native_id : null,
    scope: 'main',
    title: String(meta.display_name || meta.title || meta.label || sid),
    role,
    rawRole,
    seat: typeof meta.seat === 'string' && meta.seat ? meta.seat : null,
    holdsSeat: typeof meta.holds_seat === 'boolean' ? meta.holds_seat : null,
    isPrimary: typeof meta.is_primary === 'boolean' ? meta.is_primary : null,
    generation,
    lifecycle,
    state: typeof meta.state === 'string' ? meta.state : null,
    process: meta.process ?? null,
    shows: meta.shows ?? null,
    turn: meta.turn ?? null,
    turnLive: typeof meta.turn_live === 'boolean' ? meta.turn_live : null,
    model: typeof meta.model === 'string' && meta.model ? meta.model : null,
    requestedModel: typeof meta.requested_model === 'string' && meta.requested_model ? meta.requested_model : null,
    closeRequestedAt: meta.close_requested_at ?? null,
    parkedReason: meta.parked_reason ?? null,
    closedResumable: meta.parked_reason === 'everyday' && meta.close_requested_at == null,
    park: parkBadge(meta.parked_reason, meta.close_requested_at),
    gone: false,
    archived,
    copy: archived ? 'historical' : 'live',
    bindingRef: null,
    capabilities: { nativeInput: canSend, controls: canControl, reconnect: canReconnect },
  };
}
// The stored park reason as a badge (spec [ap:8A9S5O] rev 14): idle is still open (sleeping, its process freed);
// everyday is closed for routing yet resumable while its terminal close flag is unset. Never inferred.
function parkBadge(reason, closeRequestedAt) {
  if (reason === 'idle') return 'idle · parked';
  if (reason === 'everyday') return closeRequestedAt == null ? 'closed · parked, resumable' : 'closed';
  return null;
}
function roomOpenCodeTargetFromSession(data, sid) {
  const fail = reason => { throw new Error('OpenCode Manager target validation failed: ' + reason + '; reselect'); };
  if (!data || typeof data !== 'object' || data.ok !== true) fail('response missing ok=true');
  const meta = data.session;
  if (!meta || typeof meta !== 'object') fail('session object missing');
  if (meta.id !== sid) fail('session identity mismatch');
  if (engineOf(meta) !== 'opencode') fail('recorded engine is not opencode');
  const archived = data.copy === 'historical' || meta.copy === 'historical' || meta.archived === true;
  const rawRole = typeof meta.role === 'string' && meta.role ? meta.role : null;
  const lowerRole = rawRole ? rawRole.toLowerCase() : '';
  const isMgr = meta.is_manager === true || lowerRole === 'manager' || lowerRole === 'manager_sub';
  const notMgr = meta.is_manager === false || (rawRole !== null && !isMgr);
  return {
    schemaVersion: 1,
    backend: 'opencode',
    engine: 'opencode',
    source: 'room',
    id: sid,
    sessionId: sid,
    targetRef: sid,
    title: String(meta.display_name || meta.title || meta.label || sid),
    role: isMgr ? 'Manager' : rawRole,
    rawRole,
    isManager: notMgr ? false : true,
    seat: typeof meta.seat === 'string' && meta.seat ? meta.seat : null,
    holdsSeat: typeof meta.holds_seat === 'boolean' ? meta.holds_seat : null,
    isPrimary: typeof meta.is_primary === 'boolean' ? meta.is_primary : null,
    state: typeof meta.state === 'string' ? meta.state : null,
    closeRequestedAt: meta.close_requested_at ?? null,
    archived,
    copy: archived ? 'historical' : 'live',
  };
}
function validatedClaudeTarget(data, ref) {
  if (data && typeof data === 'object' && data.ok === true && data.session && typeof data.session === 'object') {
    return roomTargetFromSession(data, ref);
  }
  const t = data?.targetInfo;
  const refs = ['storeRef', 'sessionRef', 'scopeRef', 'leafRef', 'fileEpoch'];
  const host = t?.source === 'host';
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
//   comment=One fresh Room session read (GET /api/v2/sessions/<sid>, cache no-store) for desktop Claude/Neon Manager target authority; zero retired target routes, zero cached copies and zero guessed fields.,
// ]
async function claudeTargetAuthority(sid, signal = null) {
  const opts = { cache: 'no-store', credentials: 'same-origin', ...(signal ? { signal } : {}) };
  const resp = await fetch('/api/v2/sessions/' + encodeURIComponent(sid), opts);
  const text = await resp.text();
  if (utf8len(text) > 8 * 1024 * 1024) throw new Error('native target response exceeds limit');
  let data;
  try { data = JSON.parse(text); }
  catch (_) { const err = new Error('HTTP ' + resp.status + ' from /api/v2/sessions/' + sid + ' was not JSON'); err.status = resp.status; throw err; }
  if (!resp.ok) {
    const error = new Error((data && (data.message || data.error)) || ('HTTP ' + resp.status));
    error.status = resp.status;
    error.code = (data && (data.error || data.status)) || null;
    throw error;
  }
  return data;
}
async function fetchClaudeTarget(ref, signal, pin = null, history = false) {
  // Selection and target authority: one fresh first-class GET /api/v2/sessions/<sid> read from Room.
  if (!pin && !history) return validatedClaudeTarget(await claudeTargetAuthority(ref, signal), ref);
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
  if (!a || !b || a.source !== b.source || engineOf(a) !== engineOf(b)) return false;
  if (a.source === 'room') {
    const sameIdentity = ['executionId','generation','role','scope'].every(k => a[k] === b[k]);
    if (!sameIdentity || a.capabilities?.controls !== b.capabilities?.controls) return false;
    return a.capabilities?.nativeInput === b.capabilities?.nativeInput ||
      (a.capabilities?.reconnect === true && a.lifecycle === 'sleeping' && b.capabilities?.nativeInput === true);
  }
  return a.source === 'host' &&
    ['executionId','generation','uuid','role','scope'].every(k=>a[k] === b[k]) &&
    ['nativeInput','controls'].every(k=>a.capabilities?.[k] === b.capabilities?.[k]);
}
// The server's words for a Claude target that is gone rather than busy: its handle expired (every pane-server restart
// re-issues handles), its generation moved (a host restart), or its live session ended. A replay still catching up, a
// rewritten message or an outage is not the target's fault and starts no recovery.
const CLAUDE_TARGET_LOST = new Set(['stale', 'stale-generation', 'generation', 'exit']);
// @beacon[
//   id=opc-pane@refineTargetLost,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Names a Refine (main box, session-start box or structure pass) whose Claude read met a dead host target: the Manager handle expired after a server restart or the Manager changed, returning the plain cause for its status or null when the error is not a lost target. No automatic recovery, poll or retry is started; the words stay and Dan reconnects or reselects explicitly.,
// ]
function refineTargetLost(frozen, error) {
  const t = frozen?.target;
  if (frozen?.backend !== 'claude' || frozen.noContext || !t || t.backend === 'opencode' || t.source !== 'host' || !error ||
      !(error.targetValidation === true || (error.claudeRead && error.status === 409 && CLAUDE_TARGET_LOST.has(error.code)))) return null;
  return error.code === 'stale' ? 'the Manager’s handle expired after a server restart' : 'the Manager changed (' + error.message + ')';
}
// @beacon[
//   id=opc-pane@reselectCurrentManager,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Explicit Reconnect press: one POST /api/claude/reconnect with the selected targetRef and generation under Dan's door, then a live Room state refresh; no browser polling and no automatic retry.,
// ]
async function reselectCurrentManager() {
  const t = state.ocManagerTarget || state.claudeTarget;
  if (!t) return status('No Manager selected to reconnect','err');
  const ref = targetRefOf(t);
  if (!ref) return status('Reconnect unavailable: the selected Manager names no targetRef','err');
  const generation = generationOf(t);
  if (!Number.isSafeInteger(generation)) return status('Reconnect unavailable: the selected Manager names no generation','err');
  try {
    const data = await apiJson('/api/claude/reconnect', { targetRef: ref, generation });
    status('Reconnect requested for ' + (t.title || ref) + ' · live Room state refreshed','ok');
    await refreshRoomState(ref);
    return data;
  } catch (e) {
    status('Reconnect failed: ' + apiErrorText(e), 'err');
    return null;
  }
}

function targetStatusText(target) {
  return isClaudeManager(target) ? 'Ready: sending to ' + sendTargetLabel() + ' (selected: ' + target.title + ')' :
    (target.lifecycle === 'ended' || target.lifecycle === 'sleeping') ? endedManagerText(target) :
    target.source === 'host' && target.role === 'Manager' ? 'Connecting to ' + target.title + ' · checking readiness automatically' : 'read-only history context';
}
// @beacon[
//   id=opc-pane@acceptClaudeTarget,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Validate explicit Manager target authority fresh from Room (GET /api/v2/sessions/<sid>, cache no-store) then ACK only the current target action; selecting Claude/Neon replaces an OpenCode Manager without changing drafts or recovery originals. The caller's origin ticket supplies the choice fence and expected revision; the default serves direct test calls only. Superseded validations publish nothing, and publishing clears only the choice the call began under.,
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
  try {
    let raw, target;
    try {
      raw = await claudeTargetAuthority(ref, ctrl.signal);
      target = validatedClaudeTarget(raw, ref);
    }
    catch (e) { if (!belongs() || generation !== state.targetValidation) throw supersededError(); throw e; }
    if (!belongs()) throw supersededError();
    if (revalidate && (state.claudeTargetHint?.source === 'host' || state.claudeTargetHint?.source === 'room') && !hostSessionMatches(target,state.claudeTargetHint)) {
      throw new Error('host session generation/role/capabilities changed; reselect current Manager');
    }
    if (ctrl.signal.aborted || generation !== state.targetValidation || expectedRevision !== state.targetRevision || !currentAction()) {
      const e = new Error('newer target action won; not applied'); e.superseded = true; throw e;
    }
    if (!revalidate) {
      // Write both keys before publishing authority. No saved binding or arm.
      const previous = ls.get(K.claudeTarget);
      try { ls.set(K.claudeTarget, JSON.stringify(target));
        ls.set(K.managerTarget,JSON.stringify({backend:engineOf(target) || 'claude',target,selection:globalThis.crypto?.randomUUID?.() || state.pageEpoch+'-'+Date.now()+'-'+Math.random()})); }
      catch (e) {
        try { previous === null ? ls.del(K.claudeTarget) : ls.set(K.claudeTarget, previous); } catch (_) {}
        throw new Error('target not applied: storage unavailable; reload revalidates');
      }
      invalidateTarget(); state.backend = 'claude';
    }
    state.ocManagerTarget = null; state.ocManager = null; cancelOpenCodeModelsLoad();
    if (choice && state.pendingTarget === choice) state.pendingTarget = null;
    state.claudeTarget = target; state.claudeTargetHint = target; state.claudeManager = null;
    state.claudeTargetError = null;
    if (target.source === 'room' && raw?.session && raw.session.id === ref) {
      state.roomSession = raw.session;
      state.roomSessionError = null;
    }
    state.nativeTargetStatus = targetStatusText(target);
    renderTarget(); return target;
  } finally {
    if (state.targetValidationAbort === ctrl) state.targetValidationAbort = null;
    renderTarget();
  }
}
// The previous Manager (OpenCode or Claude) stops being the Refine target, and its recovery hint goes
// with it. Drafts and recovery originals are untouched.
function revokeManagerAuthority() {
  if (!state.ocManagerTarget && !state.claudeTarget && !state.claudeTargetHint) return;
  state.ocManagerTarget = null; state.ocManager = null; state.ocManagerError = null; cancelOpenCodeModelsLoad();
  state.claudeTarget = null; state.claudeTargetHint = null; state.claudeManager = null;
  state.claudeTargetError = null;
  state.nativeTargetStatus = 'Selecting · Send waits until the newly selected Manager is confirmed';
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
    state.claudeTarget ? {backend:engineOf(state.claudeTarget), targetRef:state.claudeTarget.targetRef} : null;
}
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
    status(state.nativeTargetStatus,isClaudeManager() ? 'ok' : 'info');
    ack(true, state.nativeTargetStatus);
  } catch (e) {
    if (e?.superseded) return ack(false, e.message);
    if (pending && state.pendingTarget === pending) { pending.failed = 'Target not applied: '+e.message; state.pendingTarget = null; }
    status('Target not applied: '+e.message,'err'); ack(false, e.message);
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
  state.backend = 'claude';
  try {
    const managerSaved = JSON.parse(ls.get(K.managerTarget,'null'));
    if (managerSaved?.backend === 'opencode') {
      if (typeof managerSaved.target?.sessionId !== 'string' || !managerSaved.target.sessionId) throw new Error('invalid saved OpenCode target');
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
  } catch (e) {
    if (!e?.superseded) { state.claudeTargetError = e.message || String(e); state.nativeTargetStatus = 'target not applied: ' + state.claudeTargetError; status('Saved Manager target not revalidated: ' + state.claudeTargetError + ' · select the Manager again', 'err'); }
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
//   comment=The closed details over the box (index.html #dictation-details), two lines kept live: the selected Manager's model and thinking and whether they are applied (#claude-effective, or the selected OpenCode Manager's exact-session Room readback distinguishing engine-confirmed model 'applied' from requested_model + effort 'recorded', with Neon labelled confirmed at setup), then Send -> the active #send-target-select display label (role:primary for current primary default, <title> (<short>) for exact session targets, or any manual override). data-state on the details gives the edge its colour (green applied, amber pending/recorded or unverified). Called at every renderTarget exit and after each Manager panel repaint.,
// ]
function paintDetailsSummary() {
  const details = $('dictation-details'), line1 = $('dictation-details-model'), line2 = $('dictation-details-target');
  if (!details || !line1 || !line2) return;
  const native = state.backend === 'claude', oc = native && !!state.ocManagerTarget, panel = $('claude-manager-panel');
  const effective = native && !oc && panel?.hidden === false ? $('claude-effective') : null;
  const ocInfo = oc ? openCodeEffectiveInfo(selectedOpenCodeRoom()) : null;
  const model = oc ? ocInfo.text : effective ? String(effective.textContent || '') : 'No live Manager selected';
  const send = 'Send → ' + sendTargetLabel();
  if (line1.textContent !== model) line1.textContent = model;
  if (line2.textContent !== send) line2.textContent = send;
  line1.title = effective?.title || model; line2.title = sendTargetTitle();
  if (details.dataset) details.dataset.state = oc ? ocInfo.state : effective?.dataset?.state || '';
}

// The text box's own Send state (status-toast.js sendCue), made on first use: on while one Send is in flight.
let sendCue = null;
function sendCueFor() { return sendCue ||= globalThis.opcStatusToast?.sendCue?.($('transcript')) || null; }
// On while a Send to the selected Manager is in flight or awaits its acknowledgement: Send's own hold, less a busy Manager's
// queued steer (already where it waits, its cue lit), a Send the host withheld or cannot vouch for (nothing more is on its
// way; its red line says so) and an OpenCode conflict (an error, toasted).
function paintSendCue() {
  const cue = sendCueFor(); if (!cue) return;
  cue.sending(!!state.sending);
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
//   comment=Capture an explicit Reply Manager as the ordinary Send origin without changing the composer or running Programs selection: OpenCode validates via openCodeManagerApi().validate(row.id) and normalizes strictly from Room data.session via roomOpenCodeTargetFromSession (zero data.target/witness), Claude/Antigravity reads fetchClaudeTarget, and both stamp exact sendTarget session:<sid> on the frozen origin.,
// ]
async function replyManagerOrigin(row) {
  const origin = freezeRefineTarget(null, true);
  const engine = engineOf(row);
  if (!engine) throw new Error('Reply Manager row names no explicit engine');
  if (engine === 'opencode') {
    const data = await openCodeManagerApi().validate(row.id);
    const target = roomOpenCodeTargetFromSession(data, row.id);
    return Object.freeze({...origin, backend: 'claude', target: Object.freeze({...target}), sendTarget: replyTargetRef({ target })});
  }
  const sid = row.targetRef || row.id;
  const fetched = await fetchClaudeTarget(sid, null);
  const target = fetched.source === 'room' ? fetched : claudeEnvelope(fetched, row);
  return Object.freeze({...origin, backend: 'claude', target: Object.freeze({...target}), sendTarget: replyTargetRef({ target })});
}
function replyTargetRef(to) {
  const t = to && typeof to === 'object' ? (to.target && typeof to.target === 'object' ? to.target : to) : null;
  if (t) {
    const explicit = [t.sessionId, t.id, t.targetRef].find(v => typeof v === 'string' && v);
    if (explicit) return 'session:' + explicit;
  }
  if (to && typeof to.session === 'string' && to.session.includes(':')) {
    const id = to.session.slice(to.session.indexOf(':') + 1);
    if (id) return 'session:' + id;
  }
  return null;
}
// @beacon[
//   id=opc-pane@deliverCoreReply,
//   slice_labels=opc-pane,opc-composer,
//   kind=ast,
//   comment=Desktop Reply's thin direct adapter into retained-id delivery: resolves exact session:<id> via replyTargetRef and sends one POST /api/send with the pill's retained send id as messageUuid, original and submitted words, recorded reply_segments, and delivery, then reads live Room state once; words stay on refusal. No retry, receipt loop, journal, or engine guess.,
// ]
async function deliverCoreReply(context) {
  const target = replyTargetRef(context.to);
  if (!target) throw new Error('Reply target names no session; words stay.');
  const text = typeof context.text === 'string' ? context.text : '';
  if (typeof context.sendId !== 'string' || !context.sendId) throw new Error('Reply needs its retained send id; words stay.');
  const reply = await postSendBody({ target, messageUuid: context.sendId, original: text, submitted: text.trim(),
    reply_segments: Array.isArray(context.replySegments) ? context.replySegments : null,
    delivery: typeof context.delivery === 'string' ? context.delivery : null });
  const sid = target.slice('session:'.length);
  void refreshRoomState(sid);
  return { acknowledged: true, sendId: context.sendId, reply };
}
let desktopSendCompletion = null, replyAdmissionWired = false;
function coreSending() { return !!globalThis.opcComposer?.get?.().state?.().sendingNow; }
// @beacon[
//   id=opc-pane@wireReplyAdmission,
//   slice_labels=opc-pane,opc-composer,
//   kind=ast,
//   comment=Forward the desktop main Send synchronously with identical arguments this and result. Track its in-flight completion as the composer core's admission so a later Reply waits until the ordinary Send settles, and repaint renderTarget whenever sendingNow flips. No pending journal, no poll, no second words store or timer.,
// ]
function wireReplyAdmission() {
  if (replyAdmissionWired) return;
  const original = send;
  send = function (...args) {
    const result = original.apply(this, args);
    const completion = Promise.allSettled([result]);
    desktopSendCompletion = completion;
    completion.then(() => { if (desktopSendCompletion === completion) desktopSendCompletion = null; });
    return result;
  };
  replyAdmissionWired = true;
  const c = opcComposer.get();
  c.registerAdmission(() => desktopSendCompletion);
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
  const verdict = info && lib.judge(managerOrder(), info.targetNames || [oc ? (oc.title || state.roomSession?.display_name || state.roomSession?.title) : t.title], info.names);
  if (!verdict) return null;
  const active = drafts ? drafts.activeId() : null, draft = $('transcript').value;
  const unresolved = !!state.sending;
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
//   comment=The older-Manager banner awaits currentManagerFrame().open(info.id), verifies selection initiation/completion (state.pendingTarget or matching target id), and for an unsent draft passes explicit press-time moveTarget (role:primary when info.isPrimary===true, else session:<id>) to send(); an empty box navigates without sending. Keeps move lock, draft-change check, and focus isolation.,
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
    const opened = await currentManagerFrame()?.open(info.id);
    if (!opened) throw new Error('it could not be opened');
    if (!state.pendingTarget && sessionIdOfTarget(state.ocManagerTarget || state.claudeTarget) !== info.id) throw new Error('it could not be selected');
    if (choice.kind === 'go') return;
    if (draftText(id) !== text) throw new Error('the text changed while moving');
    const moveTarget = info.isPrimary === true ? 'role:primary' : 'session:' + info.id;
    await send(id, false, undefined, null, null, { target: moveTarget });
  } catch (e) {
    status('Not moved to Manager-Session-' + verdict.current + ': ' + e.message + ' · your words are kept', 'err');
  } finally {
    state.managerMove = null; renderOlderManager();
    if (!windowOverBox() && document.activeElement === focused) $('transcript').focus({preventScroll: true});
  }
}

function sessionIdOfTarget(t) {
  if (!t || typeof t !== 'object') return null;
  for (const key of ['sessionId', 'id', 'targetRef']) if (typeof t[key] === 'string' && t[key]) return t[key];
  return null;
}
function targetRefOf(t) {
  if (!t || typeof t !== 'object') return null;
  for (const key of ['targetRef', 'sessionId', 'id']) if (typeof t[key] === 'string' && t[key]) return t[key];
  return null;
}
function generationOf(t) {
  if (!t || typeof t !== 'object') return null;
  if (Number.isSafeInteger(t.generation)) return t.generation;
  const ref = targetRefOf(t);
  if (ref && state.roomSession && state.roomSession.id === ref && Number.isSafeInteger(state.roomSession.generation)) return state.roomSession.generation;
  return null;
}
function selectedSendableManager() {
  if (state.ocManagerTarget) {
    const t = state.ocManagerTarget;
    const id = sessionIdOfTarget(t);
    if (id && t.isManager !== false && t.closeRequestedAt == null && t.state !== 'closed' && t.archived !== true) {
      return { id, title: t.title || id, isPrimary: t.isPrimary === true };
    }
  }
  if (state.claudeTarget && (isClaudeManager(state.claudeTarget) || reconnectableManager(state.claudeTarget))) {
    const t = state.claudeTarget;
    const id = sessionIdOfTarget(t);
    if (id && t.closeRequestedAt == null && t.state !== 'closed' && t.archived !== true) {
      return { id, title: t.title || id, isPrimary: t.isPrimary === true };
    }
  }
  return null;
}
function shortSessionId(id) {
  const s = String(id || '');
  const bare = s.replace(/^(?:cc-|agy-|ses_)/, '');
  return (bare || s).slice(0, 8);
}
function sessionTargetOptionLabel(selected) {
  if (!selected || !selected.id) return 'session:';
  const title = typeof selected.title === 'string' && selected.title.trim() ? selected.title.trim() : '';
  if (!title || title === selected.id) return 'session:' + selected.id;
  return title + ' (' + shortSessionId(selected.id) + ')';
}
let lastBoundTargetSid = null, lastAutoDefault = null;
// @beacon[
//   id=opc-pane@ensureSendTargetOptions,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Populate desktop #send-target-select with role:primary, role:inbox, role:desk plus readable <title> (<short>) for selectedSendableManager() (excluding read-only/closed/archived targets): current primary defaults to role:primary (preserving handover carry), open former primary/sub-session defaults to exact session:<sid>, manual overrides stick while selection is unchanged, same-session primary demotion advances an untouched default to session:<sid>, and deselection resets stale session:* to role:primary.,
// ]
function ensureSendTargetOptions() {
  const sel = $('send-target-select'); if (!sel) return;
  const selected = selectedSendableManager();
  const sid = selected ? selected.id : null;
  const wanted = [
    { value: 'role:primary', label: 'role:primary' },
    { value: 'role:inbox', label: 'role:inbox' },
    { value: 'role:desk', label: 'role:desk' },
    ...(sid ? [{ value: 'session:' + sid, label: sessionTargetOptionLabel(selected) }] : []),
  ];
  const wantedValues = wanted.map(o => o.value);
  const autoDefault = selected ? (selected.isPrimary === true ? 'role:primary' : 'session:' + sid) : 'role:primary';
  const prevValue = sel.value;
  const hadSession = typeof prevValue === 'string' && prevValue.startsWith('session:');
  const curOpts = [...(sel.options || [])];
  const changed = curOpts.length !== wanted.length ||
    wanted.some((w, i) => curOpts[i].value !== w.value || (curOpts[i].text ?? curOpts[i].textContent ?? '') !== w.label);
  if (changed) {
    sel.replaceChildren(...wanted.map(o => new Option(o.label, o.value)));
  }
  if (sid !== lastBoundTargetSid) {
    lastBoundTargetSid = sid;
    lastAutoDefault = autoDefault;
    if (sid) sel.value = autoDefault;
    else sel.value = hadSession ? 'role:primary' : (wantedValues.includes(prevValue) ? prevValue : 'role:primary');
  } else if (sid && autoDefault !== lastAutoDefault) {
    const prevDefault = lastAutoDefault;
    lastAutoDefault = autoDefault;
    sel.value = prevValue === prevDefault ? autoDefault : (wantedValues.includes(prevValue) ? prevValue : autoDefault);
  } else {
    sel.value = wantedValues.includes(prevValue) ? prevValue : autoDefault;
  }
  if (!sel.value) sel.value = 'role:primary';
}
function sendTargetValue() {
  ensureSendTargetOptions();
  const sel = $('send-target-select');
  return sel && sel.value ? sel.value : 'role:primary';
}
function sendTargetLabel() {
  ensureSendTargetOptions();
  const sel = $('send-target-select');
  if (!sel) return 'role:primary';
  const picked = [...(sel.options || [])].find(o => o.value === sel.value);
  return (picked && (picked.text || picked.textContent)) || sel.value || 'role:primary';
}
function sendTargetTitle() {
  const v = sendTargetValue();
  return v.startsWith('session:') ? 'Explicit Send target: the selected session ' + v.slice('session:'.length) : 'Explicit Send target: ' + v;
}
function renderRoomState() {
  const node = $('room-state'); if (!node) return;
  const parts = [];
  if (state.roomSession) {
    const r = state.roomSession;
    parts.push('Room: ' + (r.id || 'not recorded') + ' · ' + (r.runtime || 'engine not recorded') + ' · ' + (r.state || 'state not recorded') +
      ' · process ' + (r.process || 'not recorded') + ' · turn ' + (r.turn || 'not recorded') +
      (r.generation != null ? ' · generation ' + r.generation : '') +
      (parkBadge(r.parked_reason, r.close_requested_at) ? ' · ' + parkBadge(r.parked_reason, r.close_requested_at) : '') +
      (r.close_requested_at != null ? ' · close requested' : ''));
  }
  if (state.roomSessionError) parts.push('Room session read failed: ' + state.roomSessionError);
  if (state.roomManagersError) parts.push('/api/v2/managers read failed: ' + state.roomManagersError);
  node.textContent = parts.join(' · ');
}
function renderTarget() {
  for (const wake of replySendWaiters) wake(); replySendWaiters.clear();
  const native = state.backend === 'claude';
  paintSendCue();
  if (globalThis.opcOlderManager) renderOlderManager();
  renderClaudeLayout(native);
  if ($('backend-select')) $('backend-select').value = 'claude';
  ensureSendTargetOptions();
  if (native && !state.pendingTarget && !state.targetValidationAbort) {
    if (state.ocManagerTarget && !state.ocManagerError) {
      state.nativeTargetStatus = 'Ready: sending to ' + sendTargetLabel() + ' (OpenCode Manager: ' + state.ocManagerTarget.title + ')';
    } else if (state.claudeTarget && isClaudeManager() && !state.claudeTargetError) {
      state.nativeTargetStatus = targetStatusText(state.claudeTarget);
    }
  }
  $('send-btn').disabled = !!(state.sending || coreSending() || state.refineAbort);
  if ($('refine-send-btn')) $('refine-send-btn').disabled = $('send-btn').disabled;
  if (!state.refineAbort) $('refine-btn').disabled = native && !state.ocManagerTarget && !state.claudeTarget && ls.get(K.nativeNoContext, 'false') !== 'true';
  $('native-context-choice').hidden = !native;
  $('native-no-context').checked = ls.get(K.nativeNoContext, 'false') === 'true';
  renderClaudeManager(); renderNewManager();
  const reselect = $('claude-reselect');
  if (reselect) {
    const t = state.ocManagerTarget || state.claudeTarget;
    reselect.hidden = !native || !state.claudeTarget || !!state.ocManagerTarget;
    reselect.disabled = !!state.sending || !!state.refineAbort || !!state.claudeControlSending;
    reselect.textContent = 'Reconnect Manager';
    reselect.title = t ? 'One POST /api/claude/reconnect for this session’s targetRef and generation, then a live Room state refresh' : '';
  }
  if ($('claude-close-btn')) $('claude-close-btn').hidden = !native || !(state.ocManagerTarget || state.claudeTarget);
  const pill = $('target-pill');
  if (native && state.ocManagerTarget) {
    const t = state.ocManagerTarget;
    pill.className = 'pill pill-manual';
    pill.textContent = 'OpenCode · Manager · ' + (state.roomSession?.display_name || state.roomSession?.title || t.title || t.sessionId);
    pill.title = [t.sessionId || 'session id not recorded', state.roomSession?.runtime || 'opencode', 'TargetRevision ' + state.targetRevision].join('\n');
    if (ls.get(K.nativeNoContext, 'false') === 'true') $('ctx-info').textContent = 'Conversation context omitted by explicit choice';
    else if (state.ctx?.backend !== 'opencode') $('ctx-info').textContent = '— · refresh OpenCode main conversation context';
    renderRoomState(); renderClaudeManager(); renderNewManager(); paintDetailsSummary(); return;
  }
  if (native) {
    const t = state.claudeTarget;
    pill.className = 'pill pill-manual';
    const ready = !!t && isClaudeManager() && !state.claudeTargetError && !state.targetValidationAbort;
    pill.textContent = t ? (engineOf(t) === 'antigravity' ? 'Neon · ' : 'Claude · ') + (t.role ? t.role + ' · ' : 'history · ') + t.title + (ready ? '' : ' · ' + state.nativeTargetStatus) : 'no Manager selected';
    pill.title = t ? [t.title + ' · ' + state.nativeTargetStatus, t.uuid, t.source, t.sessionRef, t.scopeRef, t.leafRef, t.fileEpoch, 'TargetRevision ' + state.targetRevision].join('\n') : state.nativeTargetStatus;
    if (ls.get(K.nativeNoContext, 'false') === 'true') $('ctx-info').textContent = 'Conversation context omitted by explicit choice';
    else if (!state.ctx || state.ctx.backend !== 'claude') $('ctx-info').textContent = '— · select a main Claude target / refresh context';
    renderRoomState(); paintDetailsSummary(); return;
  }
  pill.className = 'pill pill-none'; pill.textContent = 'no Manager selected';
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
//   comment=Freeze genuine Refine prose through the one context service, read fresh for this job: an OpenCode Manager through the guarded server context, and Claude or Neon through the one prose rule with its explicit engine, frozen target and revision. A Claude refusal carries its HTTP status and server word (claudeReadError), so a dead handle is recognisable (refineTargetLost).,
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
    const engine = engineOf(t);
    if (!isHostBackend(engine)) throw new Error('Claude Refine target names no explicit engine; original retained');
    if (t.source === 'room') {
      const params = new URLSearchParams({ session: t.executionId, historyMode: mode });
      if (mode === 'budgeted') params.set('budgetBytes', String(choice.budgetBytes));
      const resp = await fetch('/api/claude/context?' + params.toString(), { cache: 'no-store', credentials: 'same-origin', ...(signal ? { signal } : {}) });
      const text = await resp.text();
      if (utf8len(text) > 8 * 1024 * 1024) throw new Error('Claude context response exceeds limit; not cropped');
      let data;
      try { data = JSON.parse(text); }
      catch (_) { throw claudeReadError(resp, null, 'Claude context HTTP ' + resp.status); }
      if (!resp.ok || !data || data.ok === false) {
        throw claudeReadError(resp, data, (data && (data.error || data.message)) || ('Claude context HTTP ' + resp.status));
      }
      if (data.schemaVersion !== 1 || data.historyMode !== mode || typeof data.history !== 'string' ||
          data.historyBytes !== utf8len(data.history)) {
        throw new Error('Claude context identity/epoch/schema mismatch; original retained');
      }
      if (!sameRefineTarget(frozen)) throw new Error('Claude context target changed; original retained');
      const historyBoundaries = readHistoryBoundaries(data.historyBoundaries);
      const turns = Number.isSafeInteger(data.historyTurns) ? data.historyTurns : historyBoundaries.length;
      const users = Number.isSafeInteger(data.users) ? data.users : 0;
      const readAt = Date.now();
      return {
        text: data.history,
        bytes: data.historyBytes,
        turns,
        users,
        backend: engine,
        historyMode: mode,
        historyBoundaries,
        sourceWitness: { kind: 'room-session', executionId: t.executionId, generation: t.generation, backend: engine },
        exclusions: data.unavailable ? [{ uuid: null, reason: data.unavailable }] : [],
        readAt,
        at: new Date(readAt),
      };
    }
    try {
      const ctx = await contextService().readConversation({backend:engine, target:t, targetRevision:frozen.targetRevision}, choice, {signal});
      const historyBoundaries = readHistoryBoundaries(ctx.historyBoundaries);
      if (!sameRefineTarget(frozen)) throw new Error('Claude context target changed; original retained');
      return {...ctx, historyMode:mode, historyBoundaries, at:new Date(ctx.readAt)};
    } catch (e) {
      throw e;
    }
  }
  throw new Error('Refine context requires a selected Manager target or explicit no-conversation-context');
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
  return null;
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
  if (p === 'anthropic') return '';
  let key = ls.get(K.key[p]);
  if (!key) {
    key = (prompt('Enter your ' + providerLabel(p) + ' API key (stored in this browser only):') || '').trim();
    if (key) ls.set(K.key[p], key);
  }
  return key || null;
}
function incompleteResponse(reason) {
  return opcRefineCore.incompleteResponse(reason);
}
function responseText(p, j) {
  return opcRefineCore.responseText(p, j);
}

function refineCallOptions(p, model, apiKey, system, user, ctrl, anthropicUser) {
  return { provider: p, model, apiKey, system, user, controller: ctrl, anthropicUser, routerCache: true,
    // Preserve the PC's settings read on each existing retry, without page reads inside the core.
    get thinking() { return getThink(); }, get outputTokens() { return getOutputTokens(p, model); } };
}
async function callOnce(p, model, apiKey, system, user, ctrl, anthropicUser) {
  return opcRefineCore.callOnce(refineCallOptions(p, model, apiKey, system, user, ctrl, anthropicUser));
}

async function callWithRetry(p, model, apiKey, system, user, ctrl, anthropicUser) {
  return opcRefineCore.callWithRetry(refineCallOptions(p, model, apiKey, system, user, ctrl, anthropicUser));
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
  slot.innerHTML = '<button id="cancel-btn" class="btn btn-cancel">⏹ Cancel</button>';
  $('cancel-btn').onclick = () => { ctrl.reason_ = 'user'; ctrl.abort(); };
  paintComposerWarning();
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
}

// @beacon[
//   id=opc-pane@refine,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Desktop per-draft Refine keeps the shared settings prompts context and Manager-bound apply-or-park sequence, using Claude Max without a browser key or the unchanged keyed router. Optional forDraft carries its dictated region and doubts. Composition caret Undo frozen target checks RA&S and text recovery retain their owners; only Dan's explicit Cancel aborts; a subscription failure keeps the original and is not a rejected API key.,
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
  if (p !== 'anthropic' && !apiKey) return;
  if (!retainOriginal(full, 'Refine')) return;
  const ctrl = new AbortController(), id = frozen.draftId ?? null;
  // A draft's own clipboard copies and notes: none while the box shows another draft (Dan is working there).
  const here = () => !drafts || id === drafts.activeId(), who = () => draftWho(id);
  if (drafts) {
    // In the background, per draft: the box stays editable, and only the
    // draft on screen shows its ⏹ Cancel and holds Send (syncRefine makes it state.refineAbort).
    jobs.set(id, ctrl); drafts.mark(id, 'refining'); syncRefine();
  } else {
    state.refineAbort = ctrl;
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
    const ctx = frozen.backend === 'claude' ? (frozen.noContext ? null : await buildContext(frozen, ctrl.signal)) : null;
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
    const res = await callWithRetry(p, model, apiKey, request.system, request.user, ctrl, request.anthropicUser), think = getThink();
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
    else if (lost) { status(who() + 'Refine stopped: ' + lost + ' · reconnect or reselect the Manager, then refine again · text retained' + unsent, 'err'); doneLabel = '✗ Target lost'; }
    else if (p !== 'anthropic' && !err.claudeRead && (err.status === 401 || err.status === 403)) { ls.del(K.key[p]); status('API key rejected (' + err.status + '): cleared, refine again to re-enter it' + unsent, 'err'); }
    else { status(who() + 'refine failed: ' + err.message + unsent, 'err'); doneLabel = '✗ Failed'; }
    if (drafts && outcome !== 'cancelled') drafts.mark(id, 'failed', 'Refine stopped: ' + (lost ? lost + '; reconnect and refine again' : err.message));
  } finally {
    if (drafts) {
      jobs.delete(id); if (drafts.get(id)?.mark === 'refining') drafts.mark(id, null);
      syncRefine(here() ? doneLabel : null);
    } else {
      state.refineAbort = null;
      box.readOnly = false; $('send-btn').disabled = false;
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
    refine: (id, region, doubted) => refine(undefined, undefined, undefined, { id, ...region, doubted }),
    structure: () => structure, began: id => drafts?.hold(id), ended: id => drafts?.unhold(id),
    notice: (text, error) => status(text, error ? 'err' : 'info', null, !error),
  });
  host.append(mainDictation.controls);
}
// @beacon[
//   id=opc-pane@desktopStructure,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=The existing desktop structure lane and Send gate over the main drafts. Applied region Refines schedule idle passes and the shared microphone requests a final pass at Finish; chunk delivery excludes structure reads and apply. Requests keep the main Refine settings, parts, conversation and cost owner. Caret flash, Undo, Send-now and Cancel-send retain their existing behavior. startStructure(clock) accepts the test clock.,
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
  if (p !== 'anthropic' && !apiKey) throw new Error('no Refine key in this browser');
  const frozen = freezeRefineTarget(id, true);
  // A failed context read still runs the pass without it, as before; a dead Manager handle also starts recovery.
  const ctx = frozen.backend === 'claude' ? (frozen.noContext || !frozen.target ? null : await buildContext(frozen, signal).catch(e => { refineTargetLost(frozen, e); return null; }))
    : frozen.target ? await buildContext(frozen.target.id).catch(() => null) : null;
  const request = opcStructure.request({ parts: Object.fromEntries(PARTS.map((x) => [x.id, getPart(x)])), draft: text,
    history: ctx && ctx.text.trim() ? ctx.text : '', historyBoundaries: ctx && Array.isArray(ctx.historyBoundaries) ? ctx.historyBoundaries : [] });
  const ctrl = new AbortController();
  if (signal.aborted) ctrl.abort(); else signal.addEventListener('abort', () => ctrl.abort(), { once: true });
  const res = await callWithRetry(p, model, apiKey, request.system, request.user, ctrl, request.anthropicUser);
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
  bar.hidden = !text; $('structure-text').textContent = text || '';
  $('structure-now').hidden = !now; $('structure-now').onclick = now;
  $('structure-undo').hidden = !undo;
}
function structureApplied(id, info) {
  status(draftWho(id) + '🧱 Structure pass: ' + info.summary + (info.skipped.length ? ' (' + info.skipped.length + ' skipped)' : '') + '.', 'info', null, true);
  if (drafts && id !== drafts.activeId()) return;
  const box = $('transcript'); box.classList?.remove('structured'); void box.offsetWidth; box.classList?.add('structured');
  structureBar('🧱 ' + info.summary, { undo: true });
}
// Send (its button and keys) guards against mid-switch pendingTarget/targetValidationAbort, captures both draft id and
// #send-target-select target at press time before sendGate waits, then sends THAT draft to THAT press-time target. A second Send meanwhile is Send now.
function sendWithStructure() {
  if (state.pendingTarget || state.targetValidationAbort) return send();
  const id = drafts ? drafts.activeId() : null;
  const target = sendTargetValue();
  if (!sendGate) return send(id ?? undefined, false, undefined, null, null, { target });
  return sendGate.send(id, () => send(id ?? undefined, false, undefined, null, null, { target }));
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
  return !!t && (t.source === 'host' || t.source === 'room') && t.role === 'Manager' && hostExecutionMatches(t) &&
    Number.isSafeInteger(t.generation) && t.generation > 0 && t.capabilities?.nativeInput === true &&
    (engineOf(t) === 'antigravity' || t.capabilities?.controls === true);
}
// @beacon[
//   id=opc-pane@reconnectableManager,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=A registered Manager conversation (Claude or Antigravity) with no live process (collected = sleeping, or proved ended) whose Send reconnects it; history, other roles and ownership-unknown never qualify.,
// ]
function reconnectableManager(t = state.claudeTarget) {
  if (t?.gone === true || (t === state.claudeTarget && state.claudeManager?.gone === true)) return false;
  return !!t && (t.source === 'host' || t.source === 'room') && t.role === 'Manager' && hostExecutionMatches(t) &&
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
  if (t?.source === 'room' && t?.capabilities?.reconnect !== true) return 'This Manager is closed and read-only.';
  return 'This Manager has ended. '+(t?.successor ? 'The live Manager is '+t.successor.title+'.' :
    t?.successorUnknown === true ? SUCCESSOR_UNKNOWN_TEXT : 'No live Manager in this workspace is ready yet; the list refreshes automatically.')+' Send to it reconnects the conversation.';
}
// ---------------------------------------------------------------- OpenCode Manager (Room-backed, no browser journal)
function openCodeManagerApi() {
  return globalThis.opcOpenCodeManager;
}
// @beacon[
//   id=opc-pane@acceptOpenCodeManager,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Validates a desktop OpenCode Manager strictly from live Room GET /api/v2/sessions/<sid> data.session via openCodeManagerApi().validate(sid) and roomOpenCodeTargetFromSession(data, sid) under choice-fence and targetRevision guards (zero data.target/witness); refuses non-Manager sessions, persists Room target without witness, synchronously cancels/clears prior session models on Manager change, and triggers non-blocking selected-session GET /api/opencode/models?id=<sid> discovery after target adoption.,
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
    let data, target;
    try {
      data=await openCodeManagerApi().validate(sid,ctrl.signal);
      target=roomOpenCodeTargetFromSession(data, sid);
    }
    catch(e) { if(!belongs() || validation !== state.targetValidation) throw supersededError(); throw e; }
    if(!belongs()) throw supersededError();
    if (target.isManager === false) throw new Error('OpenCode session is not a Manager');
    if (saved && !openCodeManagerApi().same(saved,target)) throw new Error('Saved OpenCode Manager identity changed; select it deliberately');
    if (ctrl.signal.aborted || validation !== state.targetValidation || expectedRevision !== state.targetRevision || !current()) { const e=new Error('newer target action won; not applied'); e.superseded=true; throw e; }
    if (!revalidate) {
      ls.set(K.managerTarget,JSON.stringify({backend:'opencode',target,selection:crypto.randomUUID()}));
      invalidateTarget(); state.backend='claude';
      if (state.claudeLaunch) {
        if (state.claudeLaunch.opening) openingNotSent(state.claudeLaunch.opening, 'you chose an OpenCode Manager first');
        state.claudeLaunch=null;
      }
    }
    if (choice && state.pendingTarget === choice) state.pendingTarget = null;
    const prevSid = sessionIdOfTarget(state.ocManagerTarget);
    state.ocManagerTarget=target; state.ocManager=data; state.roomSession=data.session; state.roomSessionError=null; state.ocManagerError=null;
    state.claudeTarget=null; state.claudeTargetHint=null; state.claudeTargetError=null;
    state.nativeTargetStatus='Ready: sending to '+sendTargetLabel()+' (OpenCode Manager: '+target.title+')';
    if (prevSid !== sid || (state.ocModelsForSid && state.ocModelsForSid !== sid)) cancelOpenCodeModelsLoad();
    void loadOpenCodeModels(sid);
    return target;
  } finally { if (state.targetValidationAbort === ctrl) state.targetValidationAbort=null; renderTarget(); }
}
function cancelOpenCodeModelsLoad() {
  state.ocModelsSeq++;
  if (state.ocModelsAbort) {
    try { state.ocModelsAbort.abort(); } catch (_) {}
    state.ocModelsAbort = null;
  }
  state.ocModels = null;
  state.ocModelsForSid = null;
  state.ocModelsLoading = false;
  state.ocModelsError = null;
  state.ocChoicesSyncedFor = null;
  renderOpenCodeModelChoices();
}
function activeOpenCodeModels(sid = sessionIdOfTarget(state.ocManagerTarget)) {
  return (sid && state.ocModelsForSid === sid && Array.isArray(state.ocModels)) ? state.ocModels : null;
}
function selectedOpenCodeRoom() {
  const t = state.ocManagerTarget;
  if (!t) return null;
  const sid = sessionIdOfTarget(t), data = state.ocManager;
  return state.roomSession && state.roomSession.id === sid
    ? state.roomSession
    : (data?.session && data.session.id === sid ? data.session : null);
}
function openCodeCanonicalEfforts() {
  const canonical = Array.isArray(state.modelCatalog?.efforts?.canonical) ? state.modelCatalog.efforts.canonical : [];
  const labels = state.modelCatalog?.efforts?.labels && typeof state.modelCatalog.efforts.labels === 'object'
    ? state.modelCatalog.efforts.labels : {};
  return { canonical, labels };
}
function selectedOpenCodeModelEntry() {
  const openSel = $('opencode-model');
  const activeModels = activeOpenCodeModels();
  if (!openSel?.value || !activeModels) return null;
  return activeModels.find(m => m && m.ref === openSel.value) || null;
}
function renderOpenCodeVariantChoices({ initialSync = false } = {}) {
  const varSel = $('opencode-variant');
  if (!varSel) return;
  const prior = varSel.value;
  const chosen = selectedOpenCodeModelEntry();
  const { canonical, labels } = openCodeCanonicalEfforts();
  const nativeVariants = Array.isArray(chosen?.variants) ? chosen.variants : [];
  const supported = canonical.filter(level => nativeVariants.includes(level));
  varSel.replaceChildren(
    new Option('Default', ''),
    ...supported.map(level => new Option(labels[level] || level, level)),
  );
  if (!initialSync && (prior === '' || supported.includes(prior))) {
    varSel.value = prior;
    return;
  }
  const room = selectedOpenCodeRoom();
  const roomRef = room?.requested_model || room?.model || null;
  if (chosen && roomRef === chosen.ref && typeof room?.effort === 'string' && supported.includes(room.effort)) {
    varSel.value = room.effort;
  } else {
    varSel.value = '';
  }
}
function renderOpenCodeModelChoices() {
  const openSel = $('opencode-model');
  const applyBtn = $('opencode-model-apply');
  if (!openSel) {
    renderOpenCodeVariantChoices();
    return;
  }
  const sid = sessionIdOfTarget(state.ocManagerTarget);
  const activeModels = activeOpenCodeModels(sid);
  const room = selectedOpenCodeRoom();
  const sameSession = !!(sid && state.ocChoicesSyncedFor === sid);
  const prior = openSel.value;
  let initialSync = false;
  if (state.ocModelsLoading && !activeModels) {
    openSel.replaceChildren(new Option('Loading OpenCode models…', ''));
  } else if (state.ocModelsError) {
    openSel.replaceChildren(new Option('OpenCode models unavailable', ''));
  } else if (!activeModels) {
    openSel.replaceChildren(new Option('OpenCode models not loaded', ''));
  } else if (activeModels.length === 0) {
    openSel.replaceChildren(new Option('No OpenCode models available', ''));
  } else {
    const opts = activeModels.map(m => new Option(m.name && m.name !== m.id ? `${m.name} (${m.ref})` : m.ref, m.ref));
    openSel.replaceChildren(...opts);
    if (sameSession && activeModels.some(m => m.ref === prior)) {
      openSel.value = prior;
    } else {
      initialSync = true;
      const roomRef = room?.requested_model || room?.model || null;
      openSel.value = roomRef && activeModels.some(m => m.ref === roomRef) ? roomRef : activeModels[0].ref;
      if (sid) state.ocChoicesSyncedFor = sid;
    }
  }
  renderOpenCodeVariantChoices({ initialSync });
  if (applyBtn) applyBtn.disabled = state.ocModelsLoading || !activeModels || !openSel.value;
}
// @beacon[
//   id=opc-pane@loadOpenCodeModels,
//   slice_labels=opc-pane,opc-opencode-sessions,opc-app-surface,
//   kind=ast,
//   comment=On-demand stateless selected-session desktop OpenCode model discovery via opencode-manager.js::request('models?id=<sid>') (GET /api/opencode/models?id=<sid>, cache no-store): called solely on OpenCode Manager adoption and #opencode-refresh under monotonic sequence, AbortController, active-target, and response-session identity guards; binds results to ephemeral state.ocModelsForSid, clears prior session catalogs on change/departure, and populates #opencode-model and per-model canonical #opencode-variant with honest loading/unavailable/empty states.,
// ]
async function loadOpenCodeModels(targetSid = sessionIdOfTarget(state.ocManagerTarget)) {
  const sid = typeof targetSid === 'string' && targetSid ? targetSid : sessionIdOfTarget(state.ocManagerTarget);
  if (!sid || !state.ocManagerTarget || sessionIdOfTarget(state.ocManagerTarget) !== sid) return null;
  if (state.ocModelsAbort) {
    try { state.ocModelsAbort.abort(); } catch (_) {}
  }
  if (state.ocModelsForSid !== sid) {
    state.ocModels = null;
    state.ocModelsForSid = null;
    state.ocChoicesSyncedFor = null;
  }
  const seq = ++state.ocModelsSeq;
  const ctrl = new AbortController();
  state.ocModelsAbort = ctrl;
  state.ocModelsLoading = true;
  state.ocModelsError = null;
  renderOpenCodeModelChoices();
  if (state.ocManagerTarget && sessionIdOfTarget(state.ocManagerTarget) === sid) renderOpenCodeManager();
  const stillCurrent = () => (
    seq === state.ocModelsSeq
    && !ctrl.signal.aborted
    && !!state.ocManagerTarget
    && sessionIdOfTarget(state.ocManagerTarget) === sid
  );
  try {
    const data = await openCodeManagerApi().request('models?id=' + encodeURIComponent(sid), undefined, ctrl.signal);
    if (!stillCurrent()) return null;
    if (!Array.isArray(data?.models)) throw new Error('OpenCode models response missing models list');
    if (data.session !== sid) throw new Error('OpenCode models response session mismatch');
    state.ocModels = data.models;
    state.ocModelsForSid = sid;
    state.ocModelsError = null;
    state.ocModelsLoading = false;
    return data.models;
  } catch (e) {
    if (!stillCurrent()) return null;
    state.ocModels = null;
    state.ocModelsForSid = null;
    state.ocModelsError = apiErrorText(e);
    state.ocModelsLoading = false;
    return null;
  } finally {
    if (state.ocModelsAbort === ctrl) state.ocModelsAbort = null;
    if (stillCurrent()) {
      renderOpenCodeModelChoices();
      renderOpenCodeManager();
    }
  }
}
function selectedOpenCodeModel(select, variants) {
  const value = select?.value || '';
  if (!value) throw new Error('Choose a catalog model');
  return { providerID: '', id: value, ...(variants?.value ? { variant: variants.value } : {}) };
}
function openCodeModelId(selected) {
  if (!selected) return '';
  if (typeof selected === 'string') return selected;
  if (typeof selected.id === 'string' && selected.id) return selected.providerID ? selected.providerID + '/' + selected.id : selected.id;
  return '';
}
// Both selected-session surfaces use Room facts: omit unrecorded effort, never infer Default.
function openCodeEffectiveInfo(room) {
  if (room && typeof room.model === 'string' && room.model) {
    return {
      text: room.model + (room.effort ? ' · thinking ' + room.effort : '') + ' · confirmed model',
      state: 'applied',
    };
  }
  if (room && typeof room.requested_model === 'string' && room.requested_model) {
    return {
      text: room.requested_model + (room.effort ? ' · thinking ' + room.effort : '') + ' · requested (not engine-confirmed)',
      state: 'recorded',
    };
  }
  return { text: 'Model readback unknown', state: 'pending' };
}
// An OpenCode Manager's model and thinking as its Room / validation readback states them.
function openCodeEffective(model) {
  if (!model) return 'Model readback unknown';
  if (typeof model === 'string') return model + ' · recorded model';
  if (typeof model === 'object' && ('requested_model' in model || 'model' in model || 'effort' in model)) {
    return openCodeEffectiveInfo(model).text;
  }
  return model.providerID+'/'+model.id+' · thinking '+(model.variant || 'Default')+' · session readback';
}
function renderOpenCodeManager() {
  const t=state.ocManagerTarget, panel=$('opencode-manager-panel'); if (!t || !panel) return;
  const data=state.ocManager;
  const room=selectedOpenCodeRoom();
  const info=openCodeEffectiveInfo(room);
  $('opencode-effective').textContent=info.text+' · affects future calls, not a running call';
  $('opencode-context').textContent=data?.context ? opcOpenCodeManager.contextLabel(data.context) : 'OpenCode context not known';
  const busy = room?.turn_live === true ? true : room?.turn_live === false ? false : null;
  const notes = [
    busy === true ? 'Working · Send steers at the next step boundary' : busy === false ? 'Idle · Send goes directly to this Manager' : 'Activity unknown · Send remains available',
  ];
  const activeModels = activeOpenCodeModels(sessionIdOfTarget(t));
  if (state.ocManagerError) notes.push(state.ocManagerError);
  if (state.ocModelsError) notes.push('OpenCode models unavailable: ' + state.ocModelsError);
  else if (activeModels && activeModels.length === 0) notes.push('No OpenCode models available');
  else {
    const chosen = selectedOpenCodeModelEntry();
    const { canonical } = openCodeCanonicalEfforts();
    if (Array.isArray(chosen?.variants) && chosen.variants.length > 0 && canonical.length === 0) {
      notes.push('Thinking levels unavailable (app metadata missing)');
    }
  }
  $('opencode-observation').textContent = notes.join(' · ');
  const applyBtn = $('opencode-model-apply');
  if (applyBtn) applyBtn.disabled = state.ocModelsLoading || !activeModels || !$('opencode-model')?.value;
  const quick=$('claude-interrupt-now'); if (quick) { quick.hidden=false; quick.disabled=false; quick.classList?.toggle('busy',busy === true); quick.title='Interrupt this OpenCode Manager once; your draft stays'; }
  paintDetailsSummary();
}
// @beacon[
//   id=opc-pane@controlOpenCodeManager,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Desktop OpenCode model/thinking switch is one POST /api/opencode/model with explicit targetRef, native model ref, and optional selected variant (omitted on Default), then a live Room state refresh; interrupts go through POST /api/claude/control. No journal, no readback poll, no repeat, and no browser key or Refine setting is touched.,
// ]
async function controlOpenCodeManager(operation) {
  const target=state.ocManagerTarget;
  if (!target) return status('No OpenCode Manager selected','err');
  if (operation === 'interrupt') return controlClaude('interrupt');
  const ref = sessionIdOfTarget(target);
  if (!ref) return status('OpenCode model switch unavailable: selected Manager names no session','err');
  if (state.ocModelsLoading || !activeOpenCodeModels(ref)) return status('OpenCode model switch: models for the selected Manager are not loaded','err');
  let selected, model;
  try {
    selected = selectedOpenCodeModel($('opencode-model'), $('opencode-variant'));
    model = openCodeModelId(selected);
  }
  catch (e) { return status('OpenCode model switch: ' + e.message, 'err'); }
  if (!model) return status('OpenCode model switch: choose a model from the catalog first','err');
  try {
    const payload = { targetRef: ref, model, ...(selected.variant ? { variant: selected.variant } : {}) };
    const data = await apiJson('/api/opencode/model', payload);
    status('OpenCode model switch requested: ' + model + ' · thinking ' + (selected.variant || 'Default') + ' · live Room state refreshed','ok');
    await refreshRoomState(ref);
    return data;
  } catch (e) { status('OpenCode model switch failed: ' + apiErrorText(e), 'err'); }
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
//   comment=Wires the existing New Manager form in the same-origin sessions frame, including the Claude / Neon / OpenCode runtime choice, ↳ Sub-session, the default first messages, each form's own box for the words Dan adds (wireAdded: ↳'s reason, ＋'s paragraphs, with Refine, After ---, ⋯ and RA&S) and the conversation top row's compact ＋ and ↳ (the same openers, with the box under that row); launch through POST /api/launch-manager and Room state refresh stay in the editor.,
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
function launchNotSelected(chosen) {
  const launch = state.claudeLaunch;
  if (launch) newManagerStatus(launch.name+' keeps starting and stays in the list; it was not selected because you chose '+chosen+'.');
  if (launch?.opening) openingNotSent(launch.opening, 'you chose another Manager first');
  state.claudeLaunch = null;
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
  const launching = state.claudeLaunch?.phase === 'launching';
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
//   comment=Opens the existing New Manager form and reads its suggested name, typed managerSession and runtime defaults; reopening a closed box clears any stale name before the read and an already-open box refreshes an untouched previous suggestion, while preserving a name typed in that open box (including while the read is in flight). Late reads focus its name only while parent and form-document focus are unchanged and no Reply or note editor covers the page. The parallel default-first-message fill does not replace a destination edited during that read.,
// ]
async function openNewManager(here = false) {
  const form = nm('claude-new-manager-form'); if (!form || state.backend !== 'claude') return;
  const nameEl = nm('claude-new-name');
  if (form.hidden) {
    if (nameEl) nameEl.value = '';
    if (form.dataset) form.dataset.managerSession = '';
  }
  const prevSuggested = typeof state.launchDefaults?.name === 'string' ? state.launchDefaults.name : '';
  const nameBefore = nameEl ? nameEl.value : '';
  if (nm('claude-new-sub-form')) nm('claude-new-sub-form').hidden = true;
  placeNewBox('claude-new-choices-slot', here);
  form.hidden = false;
  const focused = document.activeElement, focusDocument = form.ownerDocument, formFocused = focusDocument.activeElement;
  const busy = isClaudeManager() && state.claudeManager?.liveState ? claudeBusy(state.claudeManager.liveState) : '';
  newManagerStatus(busy ? 'Note: '+state.claudeTarget.title+' is busy ('+busy+'). It keeps running; the new Manager takes over as primary and the current primary stays open as a former primary (or use ↳ Sub-session).' :
    'A fresh primary Manager conversation with today’s Manager prompt; its first message goes out when it is ready. It takes over as primary; the current primary stays open as a former primary (or use ↳ Sub-session to run alongside it).');
  void loadFirstMessages(true).catch(e => newManagerStatus('Default first messages unavailable ('+e.message+'); a launch now sends none.', true));
  try {
    const d = await claudeRequest('/api/claude/launch-defaults');
    state.launchDefaults = d;
    if (nameEl && nameEl.value === nameBefore && (!nameBefore || (prevSuggested && nameBefore === prevSuggested))) {
      nameEl.value = typeof d.name === 'string' ? d.name : '';
      if (form.dataset) form.dataset.managerSession = typeof d.managerSession === 'string' ? d.managerSession : '';
    } else if (form.dataset && !form.dataset.managerSession && typeof d.managerSession === 'string') {
      form.dataset.managerSession = d.managerSession;
    }
    const defaults = nativeLaunchDefaults(nm('manager-new-runtime')?.value === 'antigravity' ? 'antigravity' : 'claude');
    if (typeof defaults.model === 'string' && !nm('claude-new-model').dataset?.chosen) nm('claude-new-model').value = defaults.model;
    if (typeof defaults.effort === 'string' && !nm('claude-new-effort').dataset?.chosen) nm('claude-new-effort').value = defaults.effort;
  } catch (e) { if (!nameEl?.value) newManagerStatus('Suggested name unavailable ('+e.message+'); type one, e.g. Manager-Session-183.'); }
  if ((nm('manager-new-runtime')?.value || 'claude') !== 'claude') await newManagerRuntime();
  if (!windowOverBox() && document.activeElement === focused && focusDocument.activeElement === formFocused) nameEl?.focus?.();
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
  const catalog = state.modelCatalog || globalThis.opcModelDescriptors?.state?.models || null;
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
//   comment=Populates desktop New Manager Claude and Antigravity model suggestions and defaults from the App's /api/claude/launch-defaults read or the live catalog in opcModelDescriptors.state.models (nativeLaunchDefaults); every Neon model label reads confirmed at setup, when neither answered the inputs stay freely editable, the datalist keeps no invented suggestion and only the typed value is used.,
// ]
function applyNativeRuntimeChoices(runtime) {
  const modelEl = nm('claude-new-model'), effortEl = nm('claude-new-effort'), listEl = nm('claude-new-models');
  const d = nativeLaunchDefaults(runtime);
  if (listEl && typeof listEl.replaceChildren === 'function' && typeof listEl.ownerDocument?.createElement === 'function') {
    listEl.replaceChildren(...d.models.map(m => { const o = listEl.ownerDocument.createElement('option'); o.value = m; o.textContent = runtime === 'antigravity' ? m + ' · confirmed at setup' : m; return o; }));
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
//   comment=New Manager and sub-session share the runtime picker (Claude, Neon/Antigravity, OpenCode); switching between Claude and Neon updates suggested native model/thinking choices from the one app metadata catalog, and OpenCode shows what POST /api/launch-manager uses without any network read or browser timer. Model and thinking survive re-reads and the current Manager is untouched.,
// ]
async function newManagerRuntime() {
  const runtime = nm('manager-new-runtime')?.value || 'claude';
  const openCode = runtime === 'opencode';
  renderNewManager();
  for (const id of ['claude-new-model','claude-new-effort']) { const label=nm(id)?.closest?.('label'); if (label) label.hidden=openCode; }
  if (nm('opencode-new-settings')) nm('opencode-new-settings').hidden=!openCode;
  if (!openCode) {
    applyNativeRuntimeChoices(runtime);
    if (runtime === 'antigravity') newManagerStatus('Neon (Antigravity) · native Manager (idle Send; runtime controls off) · model choices confirmed at setup · close any live primary Manager first (or use ↳ Sub-session).');
    return true;
  }
  newManagerStatus('OpenCode launch uses POST /api/launch-manager with the runtime chosen here; model choices are not recorded in app metadata.');
  return true;
}
// @beacon[
//   id=opc-pane@launchNewManager,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=New Manager launch closes the New Manager or ↳ box and sends one POST /api/launch-manager with explicit engine/model/effort, non-empty name, and non-empty rendered opening (for both primary and ↳ launches, delivered once as M1 with zero follow-up POST /api/send), forwarding original and quote/dan reply_segments whenever Dan supplied his own words so L1 records only Dan's words; ↳ carries the form's captured Room primary seat_number as given.subSessionOf, never digits parsed from a display name or suggested managerSession. Accepted primary launches clear claude-new-name and dataset.managerSession so the next open takes the fresh Room suggestion; refusals keep the form's name and opening Sendable and refresh live Room state; no timer, journal or client retry.,
// ]
async function launchNewManager(given={}) {
  const runtime = nm('manager-new-runtime')?.value || 'claude';
  try { await globalThis.opcModelDescriptors?.ready?.(); } catch (e) { /* metadata failure is reported below as models not known */ }
  if (state.claudeLaunch?.phase === 'launching') return false;
  const form = given.form || nm('claude-new-manager-form');
  const openCode = runtime === 'opencode';
  const defaults = openCode ? { model: null, effort: null } : nativeLaunchDefaults(runtime);
  const name = String(given.name ?? nm('claude-new-name').value ?? '').trim();
  const model = openCode ? String(nm('opencode-new-model')?.value || '').trim() : (String(nm('claude-new-model')?.value || '').trim() || defaults.model || '');
  const effort = openCode ? String(nm('opencode-new-variant')?.value || '').trim() : (String(nm('claude-new-effort')?.value || '').trim() || defaults.effort || '');
  const subSessionOf = given.subSessionOf ?? null;
  if ((given.managerSession || subSessionOf !== null) && (!Number.isInteger(subSessionOf) || subSessionOf <= 0)) {
    if (form) form.hidden=false;
    newManagerStatus('Room reports no primary seat number: open ↳ Sub-session again; nothing was launched.', true);
    return false;
  }
  if (!name) { if (form) form.hidden=false; newManagerStatus('Type a name first, e.g. Manager-Session-183.', true); return false; }
  if (!openCode && !state.modelCatalog && !globalThis.opcModelDescriptors?.state?.models) { if (form) form.hidden=false; newManagerStatus('models not known: GET /api/app/metadata did not answer; nothing was launched.', true); return false; }
  if (!openCode && !model) { if (form) form.hidden=false; newManagerStatus('Nothing started: no model is typed and the model catalog answered no launch defaults · type the model and effort here, or Retry the catalog in Refine settings.', true); return false; }
  if (!globalThis.crypto?.randomUUID) { if (form) form.hidden=false; newManagerStatus('This browser cannot allocate an operation id; nothing was launched.', true); return false; }
  const operationId = crypto.randomUUID();
  if (form) form.hidden = true;
  if (state.claudeLaunch?.opening) openingNotSent(state.claudeLaunch.opening, 'another launch took its place');
  const launch = { operationId, name, model, effort, engine: runtime, phase: 'launching' };
  state.claudeLaunch = launch; renderNewManager();
  const openingParts = 'opening' in given
    ? { text: given.opening, original: typeof given.original === 'string' && given.original.trim() ? given.original : null,
        replySegments: Array.isArray(given.replySegments) ? given.replySegments : null }
    : await newManagerOpeningParts(name);
  const rawOpening = openingParts.text;
  const opening = typeof rawOpening === 'string' && rawOpening.trim() ? rawOpening : null;
  const original = opening && typeof openingParts.original === 'string' && openingParts.original.trim() ? openingParts.original : null;
  const replySegments = original && Array.isArray(openingParts.replySegments) ? openingParts.replySegments : null;
  if (opening) launch.opening = opening;
  const previous = state.claudeTarget?.title || null;
  newManagerStatus('Launching ' + name + ' …' + (subSessionOf !== null
    ? (previous ? ' ' + previous + ' keeps running untouched.' : '')
    : ' It takes over as primary; the current primary stays open as a former primary.'));
  try {
    const body = {
      operationId,
      engine: runtime,
      ...(model ? { model } : {}),
      ...(effort ? { effort } : {}),
      ...(name ? { name } : {}),
      ...(opening ? { opening } : {}),
      ...(original ? { original } : {}),
      ...(replySegments ? { reply_segments: replySegments } : {}),
      ...(subSessionOf !== null ? { subSessionOf } : {}),
    };
    const data = await apiJson('/api/launch-manager', body);
    const sid = data.sid || data.session_id || data.session?.id || data.result?.sid || data.result?.session_id || data.id || null;
    if (subSessionOf === null) {
      if (nm('claude-new-name')) nm('claude-new-name').value = '';
      if (form?.dataset) form.dataset.managerSession = '';
    }
    launch.phase = 'waiting';
    newManagerStatus(name + ' launched' + (sid ? ' · session ' + sid + (opening ? ' · first message sent' : '') : ' · the reply named no session id; check Manager Sessions') + '. Your draft is kept.');
    notifySessions({ type: 'host-launch' });
    await refreshRoomState(sid);
    state.claudeLaunch = null;
    renderTarget();
    return true;
  } catch (e) {
    launch.phase = 'failed';
    if (form) form.hidden = false;
    if (opening) openingNotSent(opening, 'the launch was refused');
    state.claudeLaunch = null;
    newManagerStatus('New Manager not launched: ' + apiErrorText(e) + ' · your draft and current target are kept.', true);
    notifySessions({ type: 'host-launch' });
    await refreshRoomState(null);
    renderTarget();
    return false;
  }
}
// The order's helpers (manager-order.js): the sessions frame's copy, which also lists the Managers.
function managerOrder() {
  try { return $('claude-sessions-frame')?.contentWindow?.opcManagerOrder || globalThis.opcManagerOrder || null; }
  catch (_) { return globalThis.opcManagerOrder || null; }
}
// Dan's default first messages (GET/POST /api/claude/first-messages): one saved copy for desktop and phone, read
// fresh (cache: no-store) for every launch; a failed read surfaces visibly on the launch, never as stale RAM.
async function loadFirstMessages(fill = false) {
  const managerBox = fill ? nm('claude-first-manager') : null, subBox = fill ? nm('claude-first-sub') : null;
  const managerBefore = managerBox ? managerBox.value : undefined, subBefore = subBox ? subBox.value : undefined;
  const data = await claudeRequest('/api/claude/first-messages');
  if (typeof data?.manager !== 'string' || typeof data.subSession !== 'string') throw new Error('first-message reply schema invalid');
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
    nm('claude-first-manager').value = data.manager; nm('claude-first-sub').value = data.subSession;
    newManagerStatus(restore ? 'Default first messages restored.' : 'Default first messages saved, for the desktop and the phone.');
  } catch (e) { newManagerStatus('Default first messages not saved: '+e.message, true); }
}
// A ＋ New Manager launch's first message: the saved default with its number filled in, unless the form's
// checkbox is off, then Dan's own paragraphs from the box under it (firstOpening; empty: the default alone, as
// before; unticked or unavailable: the paragraphs alone). Unavailable: the launch goes ahead without one, and says so.
async function newManagerOpeningParts(name) {
  const added = nm('claude-new-manager-added')?.value || '';
  let text = '';
  if (nm('claude-new-opening')?.checked !== false) {
    try {
      const order = managerOrder(); if (!order?.opening) throw new Error('manager-order.js is not loaded');
      text = order.opening((await loadFirstMessages()).manager, name);
    } catch (e) { newManagerStatus('First message unavailable ('+e.message+'); '+name+' starts '+(added.trim() ? 'with your paragraphs alone.' : 'without one.'), true); }
  }
  const parts = firstOpeningParts(text, added);
  return parts.text.trim() ? parts : { text: null, original: null, replySegments: null };
}
async function newManagerOpening(name) {
  return (await newManagerOpeningParts(name)).text;
}
// The first message with the words Dan added in the form's own box (manager-order.js firstMessage, one rule for both pages).
function firstOpening(text, added, sub = false) {
  const order = managerOrder();
  if (order?.firstMessage) return order.firstMessage(text, added, sub);
  return added.trim() ? (text.trim() ? text.replace(/\s+$/, '') + '\n\n' : '') + added.trim() : text;
}
function firstOpeningParts(text, added, sub = false) {
  const order = managerOrder();
  if (order?.firstMessageParts) return order.firstMessageParts(text, added, sub);
  const combined = firstOpening(text, added, sub), words = String(added ?? '').trim(), quote = String(text ?? '').trim();
  if (!words) return { text: combined, original: null, replySegments: null };
  return { text: combined, original: combined, replySegments: quote ? [{ kind: 'quote', text: quote }, { kind: 'dan', text: words }] : null };
}
// @beacon[
//   id=opc-pane@openNewSub,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=↳ Sub-session reads GET /api/v2/managers and binds its form to primary_seat_number from Room, including a closed latest primary; manager-order.js nextSub only suggests a display letter. Missing Room metadata is visible with no title fallback. The saved first message and reason retain typed edits and focus across late reads; the shared runtime/model/thinking controls and crisis OpenCode path stay available.,
// ]
async function openNewSub(here = false) {
  const form = nm('claude-new-sub-form'); if (!form || state.backend !== 'claude') return;
  const previousName = form.dataset.name;
  const box = nm('claude-new-sub-text'), before = box.value;
  form.dataset.name = ''; form.dataset.managerSession = ''; form.dataset.subSessionOf = '';
  if (nm('claude-new-manager-form')) nm('claude-new-manager-form').hidden = true;
  placeNewBox('claude-new-sub-choices-slot', here);
  form.hidden = false;
  const focused = document.activeElement, focusDocument = form.ownerDocument, formFocused = focusDocument.activeElement;
  let data;
  try { data = await apiJson('/api/v2/managers'); }
  catch (e) { return newManagerStatus('Sub-session primary read failed: '+apiErrorText(e), true); }
  const subSessionOf = data.primary_seat_number;
  if (!Number.isInteger(subSessionOf) || subSessionOf <= 0) {
    nm('claude-new-sub-title').textContent = 'New sub-session';
    return newManagerStatus('Room reports no primary seat number: nothing to start a sub-session of.', true);
  }
  const names = data.managers.map(row => [row.manager_session, row.title, row.display_name]);
  const suggestion = managerOrder()?.nextSub?.([...names, ['Manager-Session-'+subSessionOf]]);
  if (!suggestion) return newManagerStatus('No suggested sub-session letter is available; check manager-order.js and the listed names.', true);
  const number = String(subSessionOf).padStart(3, '0'), id = number+'-'+suggestion.letter;
  const next = {id, parent:'Manager-Session-'+number, name:'Manager-Session-'+id};
  nm('claude-new-sub-title').textContent = 'Sub-session '+next.id+' of '+next.parent;
  const fillOpening = previousName !== next.name || !box.value.trim();
  let keptNewerOpening = false;
  if (fillOpening) {
    try {
      const opening = managerOrder().opening((await loadFirstMessages()).subSession, next.name);
      if (box.value === before) box.value = opening; else keptNewerOpening = true;
    }
    catch (e) { return newManagerStatus('Sub-session first message unavailable: '+e.message, true); }
  }
  form.dataset.name = next.name; form.dataset.managerSession = next.id; form.dataset.subSessionOf = String(subSessionOf);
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
//   comment=Launches the named sub-session with the form's captured Room primary seat number through New Manager's selected runtime; the template box and dedicated reason box travel together with their composition-time quote/dan split for L1 (empty reason stays app_notice). Acceptance clears both boxes and captured metadata; refusal reopens them without replacing Dan's other draft.,
// ]
async function launchNewSub() {
  const form = nm('claude-new-sub-form'), name = form?.dataset?.name, managerSession = form?.dataset?.managerSession || undefined, reason = nm('claude-new-sub-added');
  const parts = firstOpeningParts(nm('claude-new-sub-text')?.value || '', reason?.value || '', true);
  const text = parts.text;
  if (!name) return newManagerStatus('Open ↳ Sub-session again: no sub-session is named yet.', true);
  if (!text.trim()) return newManagerStatus('The first message is empty; nothing was started.', true);
  const subSessionOf = Number(form.dataset.subSessionOf);
  if (await launchNewManager({name, opening:text, original:parts.original, replySegments:parts.replySegments, form, managerSession, subSessionOf}) && form.hidden) {
    nm('claude-new-sub-text').value = ''; form.dataset.name = ''; form.dataset.managerSession = ''; form.dataset.subSessionOf = '';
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
//   comment=Session-start Refine and structure use the shared Claude subscription route without a browser key, or the existing keyed routers. Model selection prompts, origin-bound context checks, Undo, Originals, apply-or-park and second-press Cancel remain unchanged; only Dan's explicit Cancel aborts. Subscription failures keep the words without API-key handling; chained RA&S starts nothing on a stop. Dictated regions keep their doubts and caret; first messages and the main draft stay untouched.,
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
  if (p !== 'anthropic' && !apiKey) return stop('Refine needs its key (⚙ Refine settings under the main box) · your words are kept.');
  if (!structureMode && !retainOriginal(full, 'Refine of ' + host.what)) return stop('Your words could not be kept in ↩ Originals (browser storage), so Refine did not run · they stay in the box.');
  const ctrl = new AbortController(), lead = chained ? 'Refine & ' + host.start + ' · ' : '', stopped = chained ? 'Refine & ' + host.start + ' stopped · ' : '';
  if (signal) { if (signal.aborted) ctrl.abort(); else signal.addEventListener('abort', () => ctrl.abort(), {once: true}); }
  if (!structureMode) { addedRuns.set(which, {ctrl, mode, chained}); renderNewManager(); }
  const what = region && !structureMode ? 'the dictated chunk' : sinceBreak ? 'the part after the last break line (---, ... or …)' : usingSel ? 'the selection' : host.what;
  const doubt = region && doubted ? opcRefineCore.doubtedWords(target, doubted) : '';
  let outcome = 'failed';
  try {
    newManagerStatus(structureMode ? '🧱 Structuring ' + host.what + '…' : lead + 'Refining ' + what + '… reading its context');
    const ctx = frozen.backend === 'claude' ? (frozen.noContext ? null : await buildContext(frozen, ctrl.signal)) : null;
    await revalidateRefineTarget(frozen, ctrl.signal, ctx, false);
    if (ctrl.signal.aborted) throw Object.assign(new Error('Refine canceled.'), {userCanceled: true});
    if (structureMode) {
      // This box's structure pass: the same parts, history and checks, then STRUCTURE MODE's request. Its raw result is
      // the lane's (it applies the edits and owns Undo), so the box and ⋯ are untouched here.
      const request = opcStructure.request({parts: Object.fromEntries(PARTS.map((x) => [x.id, getPart(x)])), draft: full,
        history: ctx && ctx.text.trim() ? ctx.text : '', historyBoundaries: ctx && Array.isArray(ctx.historyBoundaries) ? ctx.historyBoundaries : []});
      const res = await callWithRetry(p, model, apiKey, request.system, request.user, ctrl, request.anthropicUser);
      if (ctrl.signal.aborted) throw Object.assign(new Error('Structure pass canceled.'), {userCanceled: true});
      addedSpent(res);
      return res;
    }
    const request = addedRequest(full, a, b, usingSel, ctx, doubt);
    newManagerStatus(lead + 'Refining ' + what + ' via ' + providerLabel(p) + ' · ' + model +
      (ctx ? ' · with ' + (frozen.target?.title ? frozen.target.title + '’s' : 'its') + ' conversation, ' + kb(ctx.bytes) : ' · without conversation context'));
    const res = await callWithRetry(p, model, apiKey, request.system, request.user, ctrl, request.anthropicUser), think = getThink();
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
    else if (lost) newManagerStatus(stopped + 'Refine stopped: ' + lost + ' · reconnect or reselect the Manager, then refine again · your words are kept' + (chained ? '. Nothing started.' : '.'), true);
    else if (p !== 'anthropic' && !err.claudeRead && (err.status === 401 || err.status === 403)) { ls.del(K.key[p]); newManagerStatus(stopped + 'API key rejected (' + err.status + '): cleared; Refine again to enter it · your words are kept' + (chained ? '. Nothing started.' : '.'), true); }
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
//   comment=RA&S of a session-start box: its menu's Refine, then Send (passage 'refine') or After ---, then Send ('break') runs refineAdded chained and, only when that Refine applied its result, the form's own launch (↳: launchNewSub; ＋: launchNewManagerBox), which starts the new sub-session or Manager with the first message and the refined words; never the main box's Send or the composer's selected conversation. Refine's stops start nothing; a launch held meanwhile (another launch, a Send or the main box's Refine) starts nothing and says so.,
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
// One plain same-origin JSON read or write against the App's own routes: no abort budget, no timer,
// cache no-store, the server's own error word and message preserved on failure.
async function claudeRequest(url, body) {
  const options = { method: body === undefined ? 'GET' : 'POST', cache: 'no-store', credentials: 'same-origin' };
  if (body !== undefined) { options.headers = { 'Content-Type': 'application/json' }; options.body = JSON.stringify(body); }
  const resp = await fetch(url, options);
  const wire = await resp.text();
  if (utf8len(wire) > 8 * 1024 * 1024) throw new Error('response exceeds observation limit');
  let data;
  try { data = JSON.parse(wire); }
  catch (e) { const err = new Error('HTTP ' + resp.status + ' from ' + url + ' was not JSON'); err.status = resp.status; throw err; }
  if (!resp.ok) { const error = new Error(data.message || data.error || ('HTTP ' + resp.status)); error.status = resp.status; error.code = data.error || null; throw error; }
  return data;
}
function claudeEnvelope(data, t) {
  const expectedBackend = engineOf(t);
  const reason = !data || data.schemaVersion !== 1 || data.backend !== expectedBackend ? 'response schema/backend mismatch' :
    data.targetRef !== t.targetRef ? 'target reference changed' : data.executionId !== t.executionId ? 'execution ID changed' :
    data.generation !== t.generation ? 'host generation changed from '+t.generation+' to '+String(data.generation) : data.uuid !== t.uuid ? 'session UUID changed' : null;
  if (reason) { const error = new Error('native response validation failed: '+reason+'; draft retained'); error.targetValidation = true; throw error; }
  return data;
}

// @beacon[
//   id=opc-pane@claudeBusy,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Display-only reading of the host's own-turn rule for the Manager controls: background agents/tasks and subagent permission prompts never count as busy; own turns/retries/unknown state give a plain reason. Send itself goes straight to Mail.send through POST /api/send and never consults this line.,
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
//   id=opc-pane@renderClaudeManager,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=The selected Manager controls dispatch by runtime with Room-backed readback; a Neon (Antigravity) model label always states confirmed at setup, and OpenCode renders on-demand native model/variant choices and truthful requested-vs-confirmed readback. Controls send interrupt, apply_effort or resume_model through controlClaude and the OpenCode model/thinking switch through controlOpenCodeManager; Close session is always visible when a session is selected; each repaint repaints the details' closed line (paintDetailsSummary). No journal, release or poll state remains.,
// ]
function renderClaudeManager() {
  if ($('opencode-manager-panel')) $('opencode-manager-panel').hidden = !(state.backend === 'claude' && state.ocManagerTarget);
  if (state.backend === 'claude' && state.ocManagerTarget) {
    $('claude-manager-panel').hidden = true;
    if ($('claude-incidents')) $('claude-incidents').hidden = true;
    if ($('claude-close-btn')) $('claude-close-btn').hidden = false;
    renderOpenCodeManager(); paintDetailsSummary(); return;
  }
  const panel = $('claude-manager-panel'); if (!panel) return;
  const manager = state.backend === 'claude' && isClaudeManager();
  panel.hidden = state.backend !== 'claude' || !manager;
  if ($('claude-close-btn')) $('claude-close-btn').hidden = !(state.claudeTarget || state.ocManagerTarget);
  const observed = manager && state.claudeManager?.targetRef === state.claudeTarget.targetRef ? state.claudeManager : null;
  const isAgy = manager && engineOf(state.claudeTarget) === 'antigravity';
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
  const unverified = !verified && s?.settings_unverified === true && !s.settings_mismatch && !observed?.error;
  const choicesFor = manager ? state.claudeTarget.executionId+'/'+state.claudeTarget.generation : null;
  if (verified) {
    const model = $('claude-model'), effort = $('claude-effort'), previous = state.claudeAppliedChoices;
    const fresh = state.claudeChoicesFor !== choicesFor || !previous;
    const pending = state.claudeControlSending;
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
    Object.assign(state.claudeAppliedChoices,{model:applied.model,effort:applied.effort});
  }
  const targetRef = targetRefOf(state.claudeTarget);
  const room = state.roomSession && targetRef && state.roomSession.id === targetRef ? state.roomSession : null;
  const roomModel = room ? (room.requested_model || room.model || null) : (state.claudeTarget?.requestedModel || state.claudeTarget?.model || null);
  const modelText = (applied?.model || roomModel || 'Model unknown') + (isAgy ? ' · confirmed at setup' : '');
  const roomBacked = manager && state.claudeTarget?.source === 'room' && !observed;
  $('claude-effective').textContent = !manager ? 'View-only target' :
    roomBacked ? modelText + ' · thinking not known · ' + (isAgy ? 'idle Send only' : 'Room') :
    modelText+' · thinking '+(applied?.effort || 'unknown')+' · '+(verified ? (isAgy ? 'applied · idle Send only' : 'applied') : unverified ? '⚠ settings unverified' : 'pending');
  if ($('claude-effective').dataset) $('claude-effective').dataset.state = verified ? 'applied' : unverified ? 'unverified' : roomBacked ? 'recorded' : 'pending';
  $('claude-effective').title = isAgy ? 'Neon (Antigravity) Manager: idle Send is available; live runtime controls (model/thinking/interrupt) are not supported. Model confirmed at setup.' :
    roomBacked ? 'Recorded Manager state from Room (GET /api/v2/sessions/<sid>); Room does not carry live effective thinking readback.' :
    verified ? 'Native effective model and thinking level verified by applied settings readback.' :
    unverified ? 'Settings unverified: the host could not confirm this Manager’s model and thinking level ('+
      (typeof s.settings_unverified_disclosure === 'string' ? s.settings_unverified_disclosure : 'no usable readback')+'). Send still goes through.' :
    'Pending / unverified. Values, if present, are the last effective readback, not the requested selection; Send authority remains host-checked.';
  renderClaudeIncidents(manager && !observed?.error ? observed?.openIncidents : null);
  const blocked = !manager || !!state.targetValidationAbort || !!state.pendingTarget || !!state.claudeTargetError || !!state.sending || !!state.claudeControlSending || !!state.refineAbort;
  for (const id of ['claude-model-apply','claude-effort-apply']) if ($(id)) $(id).disabled = !hasControls || blocked || claudeBusy(s);
  const quick = $('claude-interrupt-now');
  if (quick) { quick.hidden = !hasControls; quick.disabled = !hasControls || blocked;
    quick.classList?.toggle('busy', !!(hasControls && s && claudeBusy(s)));
    quick.title = s && claudeBusy(s) ? 'Stop the Manager’s current turn ('+claudeBusy(s)+'). Your draft stays.' : 'Stop the Manager’s current turn, if it is working. Your draft stays.'; }
  if ($('claude-model')) $('claude-model').disabled = !hasControls; if ($('claude-effort')) $('claude-effort').disabled = !hasControls;
  paintDetailsSummary();
}
// The Manager's open incidents (escalations addressed to Dan), shown read-only.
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
    row.append(text); box.append(row);
  }
}
// @beacon[
//   id=opc-pane@controlClaude,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Explicit Manager controls (interrupt, apply_effort, resume_model) are one POST /api/claude/control with the selected targetRef, generation, operation and its explicit value, then a live Room state refresh. In-place model control is deleted; the model change is resume_model. No confirmation dialog, journal, repeat or client deadline.,
// ]
async function controlClaude(operation,value) {
  if (state.backend === 'claude' && state.ocManagerTarget && operation === 'model') return controlOpenCodeManager('model');
  if (!['interrupt','apply_effort','resume_model'].includes(operation)) return status('Unknown Manager control: ' + operation, 'err');
  const t = state.ocManagerTarget || state.claudeTarget;
  if (!t) return status('No Manager selected for control','err');
  const ref = targetRefOf(t);
  if (!ref) return status('Control unavailable: selected Manager names no targetRef','err');
  const generation = generationOf(t);
  if (!Number.isSafeInteger(generation)) return status('Control unavailable: selected Manager names no generation','err');
  if (state.sending || state.refineAbort || state.claudeControlSending) return status('Manager control not sent: a Send, Refine or control is in flight','err');
  const body = { targetRef: ref, generation, operation };
  if (operation === 'resume_model') { const model = typeof value === 'string' ? value.trim() : ''; if (!model) return status('Choose a model from the catalog first','err'); body.model = model; }
  if (operation === 'apply_effort') { const effort = typeof value === 'string' ? value.trim() : ''; if (!effort) return status('Choose a thinking level first','err'); body.effort = effort; }
  if (operation === 'interrupt') body.reason = 'Explicit pane operator Interrupt';
  state.claudeControlSending = true; renderTarget();
  try {
    const data = await apiJson('/api/claude/control', body);
    status('Manager control ' + operation + ' requested · live Room state refreshed','ok');
    await refreshRoomState(ref);
    return data;
  } catch (e) {
    status('Manager control ' + operation + ' failed: ' + apiErrorText(e),'err');
  } finally { state.claudeControlSending = false; renderTarget(); }
}

// @beacon[
//   id=opc-pane@send,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Ordinary Send of one draft by id: one POST /api/send with a client-minted messageUuid, original/submitted words, reply_segments null, and delivery queue only when explicitly queued; keeps words on failure, clears only an unchanged sent draft, refreshes Room state once, and never retries. Refuses visibly while state.pendingTarget or state.targetValidationAbort is active without an explicit press-time target or origin; resolves origin.sendTarget (RA&S/Reply), pressed.target (Structure-Send/Move), or synchronous sendTargetValue().,
// ]
async function send(which, automatic = false, chainFocus, origin = null, replyCurrent = null, pressed = null) {
  const chained = chainFocus !== undefined;
  let focused = chained ? chainFocus : document.activeElement;
  const bound = !!(origin && drafts), waits = automatic || bound;
  if (waits && (!drafts || !drafts.get(which))) return { reason: 'the staged draft no longer exists' };
  const draftId = drafts ? (typeof which === 'string' && drafts.get(which) ? which : drafts.activeId()) : null;
  if (replySends.has(draftId)) return;
  if (waits) replySends.add(draftId);
  try {
    let full = draftText(draftId) ?? '', text = full.trim();
    if (!text) return sendStopped('nothing to send');
    if (state.refineAbort && (!drafts || draftId === drafts.activeId())) return sendStopped('a Refine is still running on this draft');
    if (state.sending) {
      if (!waits) return sendStopped('another Send was in flight; wait for it to settle');
      while (state.sending) await new Promise(wake => replySendWaiters.add(wake));
      full = draftText(draftId) ?? ''; text = full.trim();
      if (!text) return sendStopped('nothing to send');
      if (replyCurrent && !replyCurrent()) return { reason: 'the Reply choice changed; words stay' };
    }
    if (!origin && !(pressed && typeof pressed.target === 'string' && pressed.target) && (state.pendingTarget || state.targetValidationAbort)) {
      return sendStopped('Selecting · wait for the newly selected Manager to confirm', 'err');
    }
    const target = origin ? (origin.sendTarget || replyTargetRef({ target: origin.target }))
      : (pressed && typeof pressed.target === 'string' && pressed.target ? pressed.target : sendTargetValue());
    if (!target) return sendStopped('missing_target: choose a Send target', 'err');
    if (!retainOriginal(full, 'Send')) return { reason: 'the original could not be saved to Recovery; see Status messages for details' };
    let draftSavedAtSend = true;
    if (!drafts || draftId === drafts.activeId()) { clearTimeout(draftTimer); draftSavedAtSend = saveDraft(); }
    const messageUuid = globalThis.crypto?.randomUUID?.();
    if (!messageUuid) return sendStopped('secure message UUID unavailable');
    const frozenDraft = freezeRefineTarget(draftId);
    state.sending = true; renderTarget();
    if (!automatic && !chained) focused = document.activeElement;
    try {
      const reply = await postSendBody({ target, messageUuid, original: full, submitted: text, reply_segments: null,
        delivery: pressed && pressed.delivery === 'queue' ? 'queue' : null });
      sendCueDelivered();
      let lastSaved = true;
      try { ls.set(K.lastSent, text); } catch (e) { lastSaved = false; }
      const copied = await copyText(text);
      let draftSaved = draftSavedAtSend, storedChanged = false;
      if (draftSaved && draftText(draftId) === full && (!drafts || draftUnchanged(frozenDraft))) {
        try { if (!clearSentDraft(frozenDraft, full)) storedChanged = true; }
        catch (_) { draftSaved = false; }
      }
      const id = reply?.message?.id || reply?.message?.key || messageUuid;
      status('📤 sent → ' + target + (pressed && pressed.delivery === 'queue' ? ' (queued)' : '') + (id ? '  ' + id : '') + ' · original in recovery'
        + (copied ? '' : ' · clipboard unavailable') + (lastSaved ? '' : ' · last-sent shortcut not saved')
        + (storedChanged ? ' · stored draft changed; draft retained' : '')
        + (draftSaved ? '' : ' · draft NOT cleared: cleared draft could not be persisted/read back'), draftSaved ? 'ok' : 'err');
      const sid = target.startsWith('session:') ? target.slice('session:'.length) : null;
      await refreshRoomState(sid);
      return { reason: null, messageUuid };
    } catch (e) {
      const why = apiErrorText(e);
      status('send failed: ' + why + ' (the text is still in the box)', 'err');
      return { reason: why, uncertain: false };
    } finally {
      state.sending = false; renderTarget();
      if (!windowOverBox() && document.activeElement === focused) $('transcript')?.focus?.();
    }
  } finally { if (waits) replySends.delete(draftId); }
}

// @beacon[
//   id=opc-pane@refineAndSend,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Desktop RA&S (✨📤 beside Send; its menu, setRasMenu, picks the passage): runs refine('send', passage) and, only when applied, calls send() on that draft after any structure pass (sendGate: Send now, ✕ Cancel send) passing chainFocus.origin carrying the press-time sendTarget frozen before Refine began. Refine's checks are the only stops, keeping the focus witness captured when Refine started.,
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
  $('key-clear').hidden = p === 'anthropic';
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
  $('key-clear').onclick = () => { const p = getProvider(); ls.del(K.key[p]); status('key cleared', 'ok'); };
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
// Managers mode puts View in its own pane right of the conversation; the fallback opens it as a sheet over this pane.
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
//   comment=Scores the active Neon account's weekly quota risk for the desktop login chip: requires a non-pooled reading the server marks ok with a deterministic future weekly reset, computes week-average pace b=U/E and shortfall s=(H-T)/H so late-week safe use and brief spikes stay quiet, ramps glow from 60% used when shortfall>0, pulses at >=90% used with s>=0.5, shows the recorded observed_at verbatim, and never compares client wall clock for freshness. Hover text carries weekly room, reset, pace run-out, 5h window, or why unknown/stale/erroring.,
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
  const observedLabel = observed !== null ? 'observed ' + fmtStamp(observed) : 'observed time not recorded';
  // Glow is gated solely on the server's recorded ok/stale/observation_state fields; no client TTL compares wall clock.
  const stale = target.stale === true || target.status === 'stale' || obsState === 'historical' || target.ok !== true;
  if (stale) {
    const why = (target.error ? target.error + ' · ' : '') + observedLabel;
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
    observedLabel,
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
  sync();
  return sync;
}

// ---------------------------------------------------------------- Destination 2 routes, Room state, models and C7 recovery
function apiErrorText(e) {
  if (!e) return 'request failed';
  const message = e.message || String(e);
  const code = e.code && !String(message).startsWith(e.code) ? e.code + ': ' : '';
  return (e.status ? 'HTTP ' + e.status + ' · ' : '') + code + message;
}
async function apiJson(url, body) {
  const options = { method: body === undefined ? 'GET' : 'POST', cache: 'no-store', credentials: 'same-origin' };
  if (body !== undefined) { options.headers = { 'Content-Type': 'application/json' }; options.body = JSON.stringify(body); }
  let response;
  try { response = await fetch(url, options); }
  catch (e) { const err = new Error('network error: ' + (e.message || String(e))); err.code = 'network_error'; throw err; }
  let text = '';
  try { text = await response.text(); }
  catch (e) { const err = new Error('could not read the answer from ' + url + ': ' + (e.message || String(e))); err.code = 'read_failed'; throw err; }
  let data = null;
  if (text) {
    try { data = JSON.parse(text); }
    catch (e) { const err = new Error('HTTP ' + response.status + ' from ' + url + ' was not JSON: ' + text.slice(0, 200)); err.status = response.status; err.code = 'invalid_json'; throw err; }
  }
  if (!response.ok) {
    const code = data && (data.error || data.code) || null;
    const message = data && (data.message || data.error) || ('HTTP ' + response.status);
    const err = new Error(message); err.status = response.status; err.code = code; err.data = data; throw err;
  }
  if (data === null) { const err = new Error('The server answered HTTP ' + response.status + ' from ' + url + ' without readable JSON'); err.status = response.status; err.code = 'invalid_json'; throw err; }
  return data;
}
// The one Send body builder: an explicit target string, the client-minted messageUuid, original/submitted words,
// reply_segments and delivery queue only when explicitly queued. 400 missing_target and 403 dan_door_required keep
// their server code and surface visibly through apiErrorText.
async function postSendBody(body) {
  if (!body || typeof body !== 'object') throw new Error('Send body missing');
  const target = typeof body.target === 'string' ? body.target : '';
  if (!target) { const err = new Error('explicit target required'); err.status = 400; err.code = 'missing_target'; throw err; }
  if (typeof body.messageUuid !== 'string' || !body.messageUuid) { const err = new Error('messageUuid required'); err.status = 400; err.code = 'missing_message_uuid'; throw err; }
  if (typeof body.submitted !== 'string') { const err = new Error('submitted must be a string'); err.status = 400; err.code = 'schema'; throw err; }
  const payload = { target, messageUuid: body.messageUuid,
    original: typeof body.original === 'string' ? body.original : null,
    submitted: body.submitted,
    reply_segments: Array.isArray(body.reply_segments) ? body.reply_segments : null };
  if (body.delivery === 'queue') payload.delivery = 'queue';
  return apiJson('/api/send', payload);
}
async function refreshRoomState(sid = null) {
  const errors = [];
  if (sid) {
    try {
      const data = await apiJson('/api/v2/sessions/' + encodeURIComponent(sid));
      state.roomSession = data.session || null;
      state.roomSessionError = null;
      if (state.claudeTarget?.source === 'room' && state.claudeTarget.executionId === sid &&
          !state.pendingTarget && !state.targetValidationAbort && data.ok === true && data.session?.id === sid) {
        const refreshed = roomTargetFromSession(data, sid);
        state.claudeTarget = refreshed;
        state.claudeTargetHint = refreshed;
        state.nativeTargetStatus = targetStatusText(refreshed);
      }
      if (state.ocManagerTarget && sessionIdOfTarget(state.ocManagerTarget) === sid &&
          !state.pendingTarget && !state.targetValidationAbort && data.ok === true && data.session?.id === sid) {
        const refreshed = roomOpenCodeTargetFromSession(data, sid);
        state.ocManagerTarget = refreshed;
        state.ocManager = data;
        state.ocManagerError = null;
        state.nativeTargetStatus = 'Ready: sending to ' + sendTargetLabel() + ' (OpenCode Manager: ' + refreshed.title + ')';
      }
    }
    catch (e) { state.roomSessionError = apiErrorText(e); errors.push('session ' + sid + ': ' + state.roomSessionError); }
  }
  try { const data = await apiJson('/api/v2/managers'); state.roomManagers = Array.isArray(data.managers) ? data.managers : []; state.roomManagersError = null; }
  catch (e) { state.roomManagersError = apiErrorText(e); errors.push('/api/v2/managers: ' + state.roomManagersError); }
  if (errors.length) status('Room state refresh failed: ' + errors.join(' · '), 'err');
  renderRoomState();
  if (!state.sending) renderTarget();
  return { ok: errors.length === 0, errors };
}
async function refreshSelectedSession() {
  const sid = sessionIdOfTarget(state.ocManagerTarget || state.claudeTarget);
  if (!sid) return status('No session selected to refresh','info');
  const res = await refreshRoomState(sid);
  if (state.ocManagerTarget && sessionIdOfTarget(state.ocManagerTarget) === sid &&
      !state.pendingTarget && !state.targetValidationAbort) {
    void loadOpenCodeModels(sid);
    try {
      const data = await openCodeManagerApi().validate(sid);
      if (state.ocManagerTarget && sessionIdOfTarget(state.ocManagerTarget) === sid &&
          !state.pendingTarget && !state.targetValidationAbort) {
        const refreshed = roomOpenCodeTargetFromSession(data, sid);
        state.ocManagerTarget = refreshed;
        state.ocManager = data;
        state.roomSession = data.session;
        state.ocManagerError = null;
        state.nativeTargetStatus = 'Ready: sending to ' + sendTargetLabel() + ' (OpenCode Manager: ' + refreshed.title + ')';
      }
    }
    catch (e) { state.ocManagerError = apiErrorText(e); }
    renderTarget();
  }
  return res;
}
// Dan's Close session press: one POST /api/session/close with {targetRef}; no confirmation dialog, no retry, then live Room state.
async function closeSession() {
  const t = state.ocManagerTarget || state.claudeTarget;
  if (!t) return status('No session selected to close','err');
  const ref = targetRefOf(t);
  if (!ref) return status('Close unavailable: the selected session names no targetRef','err');
  try {
    const data = await apiJson('/api/session/close', { targetRef: ref });
    status(data.status === 'already_closed' ? 'Session already closed: ' + ref : 'Close requested for ' + ref + ' · live Room state refreshed', 'ok');
    await refreshRoomState(ref);
    return data;
  } catch (e) {
    status('Close session failed: ' + apiErrorText(e), 'err');
    return null;
  }
}
// Pre-C7 legacy delivery keys are detected only by their recorded prefix families; unsent drafts and originals never match.
function legacyDeliveryKeys() {
  const keys = [];
  try {
    for (let i = 0; i < localStorage.length; i++) {
      const k = localStorage.key(i);
      if (typeof k !== 'string') continue;
      if (k.startsWith('pane_claude_') && (k.includes('_journal_') || k.endsWith('_send_v1') || k.endsWith('_control_v1') || k.endsWith('_launch_v1') || k.endsWith('_account_switch_v1') || k.includes('_send_v1:') || k.includes('_control_v1:') || k.includes('_launch_v1:') || k.includes('_account_switch_v1:'))) keys.push(k);
      else if (k.startsWith('pane_manager_v1:') && k.includes(':opencode:')) keys.push(k);
      else if (k.startsWith('pane_m_v1:') && (k.includes(':send:') || k.includes(':control') || k.includes(':composer-launch') || k.includes(':composer-operations') || k.includes(':manager:opencode'))) keys.push(k);
    }
  } catch (e) { status('Pre-C7 recovery scan failed: ' + e.message, 'err'); }
  return keys.sort();
}
function renderC7RecoveryBanner() {
  const banner = $('c7-recovery-banner'), text = $('c7-recovery-text');
  if (!banner || !text) return;
  const keys = legacyDeliveryKeys();
  state.c7LegacyKeys = keys;
  if (!keys.length) { banner.hidden = true; text.textContent = ''; return; }
  const rows = keys.map(k => k + '\n' + (ls.get(k) ?? ''));
  text.textContent = 'These pre-C7 delivery entries stay read-only here until Dan clicks Dismiss; nothing is sent or resent, and unsent drafts and originals are never touched.\n\n' + rows.join('\n\n');
  banner.hidden = false;
}
function dismissC7RecoveryBanner() {
  const keys = Array.isArray(state.c7LegacyKeys) && state.c7LegacyKeys.length ? state.c7LegacyKeys.slice() : legacyDeliveryKeys();
  try { for (const k of keys) localStorage.removeItem(k); }
  catch (e) { return status('Pre-C7 recovery entries not removed: ' + e.message, 'err'); }
  state.c7LegacyKeys = [];
  const banner = $('c7-recovery-banner'), text = $('c7-recovery-text');
  if (text) text.textContent = '';
  if (banner) banner.hidden = true;
  status(keys.length ? 'Removed ' + keys.length + ' pre-C7 delivery entr' + (keys.length === 1 ? 'y' : 'ies') + ' from this browser · drafts and originals untouched' : 'No pre-C7 delivery entries to remove','ok');
}
function claudeModelEntries(models) {
  const claude = models?.claude_max || {};
  const raw = Array.isArray(claude.note_writer?.options) && claude.note_writer.options.length ? claude.note_writer.options
    : (Array.isArray(claude.launch_suggestions) && claude.launch_suggestions.length ? claude.launch_suggestions
      : (Array.isArray(claude.models) ? claude.models : (claude.models && typeof claude.models === 'object' ? Object.keys(claude.models) : [])));
  return raw.map(e => typeof e === 'string' ? { id: e, label: e } : { id: e?.id, label: e?.label || e?.id })
    .filter(e => typeof e.id === 'string' && e.id);
}
function renderModelsFromCatalog() {
  const select = $('claude-model'), effortSel = $('claude-effort'), statusEl = $('claude-models-status');
  if (!select || !effortSel) return;
  const models = state.modelCatalog;
  if (state.modelCatalogError || !models) {
    const why = state.modelCatalogError || 'metadata not loaded';
    select.replaceChildren(new Option('models not known', ''));
    effortSel.replaceChildren(new Option('models not known', ''));
    if (statusEl) statusEl.textContent = 'models not known (' + why + ')';
    renderOpenCodeVariantChoices();
    if (state.ocManagerTarget) renderOpenCodeManager();
    return;
  }
  const entries = claudeModelEntries(models);
  if (entries.length) {
    const keep = select.value;
    select.replaceChildren(...entries.map(e => new Option(e.label, e.id)));
    if (entries.some(e => e.id === keep)) select.value = keep;
    else { const def = models.claude_max?.launch_default?.model; if (def && entries.some(e => e.id === def)) select.value = def; }
    if (statusEl) statusEl.textContent = '';
  } else {
    select.replaceChildren(new Option('models not known', ''));
    if (statusEl) statusEl.textContent = 'models not known (app metadata lists no Claude models)';
  }
  const efforts = Array.isArray(models.efforts?.canonical) ? models.efforts.canonical : [];
  const labels = models.efforts?.labels || {};
  if (efforts.length) {
    const keep = effortSel.value;
    effortSel.replaceChildren(...efforts.map(level => new Option(labels[level] || level, level)));
    if (efforts.includes(keep)) effortSel.value = keep;
    else { const def = models.claude_max?.launch_default?.effort; if (def && efforts.includes(def)) effortSel.value = def; }
  } else effortSel.replaceChildren(new Option('models not known', ''));
  renderOpenCodeVariantChoices();
  if (state.ocManagerTarget) renderOpenCodeManager();
}
async function loadAppModelCatalog() {
  try {
    const meta = globalThis.opcAppMetadata;
    let payload = null;
    if (meta && typeof meta.ready === 'function') payload = await meta.ready();
    else if (meta && typeof meta.get === 'function') payload = meta.get();
    else if (meta && typeof meta === 'object') payload = meta;
    if (!payload || typeof payload !== 'object') throw new Error('GET /api/app/metadata returned no payload');
    const models = payload.models || payload.model_catalog || (payload.claude_max || payload.efforts ? payload : null);
    const catalog = models && typeof models === 'object' && models.model_catalog ? models.model_catalog : models;
    if (!catalog || typeof catalog !== 'object') throw new Error('GET /api/app/metadata carries no models catalog');
    state.modelCatalog = catalog;
    state.modelCatalogError = null;
  } catch (e) {
    state.modelCatalog = null;
    state.modelCatalogError = e.message || String(e);
    status('models not known: ' + state.modelCatalogError, 'err');
  }
  renderModelsFromCatalog();
  if (!state.modelCatalogError) renderTarget();
}

// @beacon[
//   id=opc-pane@wire,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=The desktop main drafts controls recovery and shortcuts surround shared core Reply. Drafts read actual per-draft Refine jobs so storage sync preserves real work but not an orphaned mark. The header keeps Pair device, Neon login copy, its cached quota glow and independent on-click Neon and Claude counts with stale replies rejected. Reply keeps its Programs lookup and shortcuts while open; Reply delivery is one explicit POST /api/send. The pre-C7 recovery banner is wired read-only with Dismiss; main RA&S and dictation stay unchanged.,
// ]
function wire() {
  const box = $('transcript');
  if ($('pair-device-btn')) $('pair-device-btn').onclick = () => {
    if (globalThis.opcPairing?.openPairingModal) globalThis.opcPairing.openPairingModal();
    else status('Pairing unavailable: pairing.js did not load','err');
  };
  if ($('c7-recovery-dismiss')) $('c7-recovery-dismiss').onclick = dismissC7RecoveryBanner;
  renderC7RecoveryBanner();
  box.value = ls.get(K.draft, ''); draftChanged();
  // The drafts: the old single draft becomes the first (yellow) one; the box shows the active draft as it was left.
  if (globalThis.opcDrafts && typeof document.createElement === 'function' && $('drafts')) {
    try {
      drafts = opcDrafts.create({prefix: 'pane_drafts_v1', page: state.pageEpoch, isRefining: id => jobs.has(id)});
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
  if (globalThis.opcReply) wireReplyAdmission();
  globalThis.opcReply?.configure({ host: {
    target() {
      const oc = state.ocManagerTarget, t = state.claudeTarget;
      if (oc) return { session: 'opencode:' + (sessionIdOfTarget(oc) || ''), name: oc.title || 'the Manager' };
      if (!t) return null;
      const sid = sessionIdOfTarget(t);
      return sid ? { session: engineOf(t) + ':' + sid, name: t.title || 'the Manager' } : null;
    },
    // The selected target frozen as a chain's origin (with drafts): its Send then goes there whatever is selected later.
    origin() { return drafts ? freezeRefineTarget(null, true) : null; },
    managerPair(session) {
      const [backend, id] = session.split(':', 2);
      return currentManagerFrame()?.read(backend === 'opencode' ? {sessionId:id} : {executionId:id}, true);
    },
    managerOrigin: replyManagerOrigin,
    deliver(context) {
      return deliverCoreReply(context);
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
    if (box.value && box.value !== last && !retainOriginal(box.value, 'last-sent restore')) return;
    box.value = last; draftChanged(); saveDraft(); box.focus();
  };
  $('recovery-btn').onclick = showRecovery;
  // The details over the box: closed by default, open or closed as it was left in this browser.
  const details = $('dictation-details');
  if (details) {
    details.open = ls.get(K.dictationDetailsOpen, 'false') === 'true';
    details.addEventListener?.('toggle', () => { try { ls.set(K.dictationDetailsOpen, String(details.open)); } catch (_) { /* display preference only */ } });
  }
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
  async function readParkedSessions(request) {  // the App's parked view: GET /api/sessions/parked (Room.parked_sessions)
    const summary = $('parked-session-summary'), list = $('parked-session-list');
    if (!summary || !list) return;
    summary.textContent = 'Checking parked sessions…';
    list.replaceChildren();
    try {
      const response = await fetch('/api/sessions/parked', {cache: 'no-store'});
      const reading = await response.json();
      if (request !== sessionCountRequest) return;
      if (!response.ok || reading.schemaVersion !== 1 || !Array.isArray(reading.sessions) || reading.sessions.length !== reading.count)
        throw Error(reading.error || 'The parked reading was not complete');
      const idle = reading.sessions.filter(row => row.parked_reason === 'idle').length;
      summary.textContent = `${reading.count} parked sessions (${idle} idle, ${reading.count - idle} everyday)`;
      for (const row of reading.sessions) {
        const item = document.createElement('li');
        item.textContent = (row.program ? row.program + ' · ' : '') + (row.label || row.id) + ' · ' + row.id + ' · ' + row.engine +
          ' · ' + parkBadge(row.parked_reason, row.close_requested_at) + (row.process ? ' · process ' + row.process : '');
        list.append(item);
      }
    } catch (error) {
      if (request !== sessionCountRequest) return;
      summary.textContent = 'Parked sessions unavailable: ' + (error.message || 'the read did not finish');
    }
  }
  if ($('neon-open-check')) $('neon-open-check').onclick = () => {
    const request = ++sessionCountRequest;
    void readParkedSessions(request);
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
  $('claude-reselect').onclick = reselectCurrentManager;
  if ($('claude-close-btn')) $('claude-close-btn').onclick = () => void closeSession();
  if ($('send-target-select')) $('send-target-select').onchange = () => renderTarget();
  wireNewManager(); $('claude-sessions-frame')?.addEventListener?.('load', () => { wireNewManager(); renderTarget(); });
  $('claude-model-apply').onclick = () => controlClaude('resume_model',$('claude-model').value);
  $('claude-effort-apply').onclick = () => controlClaude('apply_effort',$('claude-effort').value);
  if ($('claude-interrupt-now')) $('claude-interrupt-now').onclick = () => controlClaude('interrupt');
  if ($('opencode-model')) $('opencode-model').onchange = () => { renderOpenCodeVariantChoices(); renderOpenCodeManager(); };
  if ($('opencode-model-apply')) $('opencode-model-apply').onclick=()=>controlOpenCodeManager('model');
  if ($('opencode-refresh')) $('opencode-refresh').onclick=()=>void refreshSelectedSession();
  globalThis.addEventListener?.('storage',e=>{ if (e.key === K.managerDraft) draftChanged(); });
  document.addEventListener('visibilitychange', () => { if (!document.hidden) { const sid = sessionIdOfTarget(state.ocManagerTarget || state.claudeTarget); if (sid) void refreshRoomState(sid); } });
  globalThis.addEventListener?.('online', () => { const sid = sessionIdOfTarget(state.ocManagerTarget || state.claudeTarget); if (sid) void refreshRoomState(sid); });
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
//   id=opc-pane@app_main,
//   slice_labels=opc-pane,
//   kind=ast,
//   comment=Starts the desktop editor: wires controls and the read-only pre-C7 recovery banner, loads the one app metadata model catalog for the dynamic selectors (models not known shown visibly on failure), validates any saved target once, and focuses the main draft only if no Reply or note editor covers it and focus has not moved since startup. No polling interval, no browser lease, no journal and no client deadline.,
// ]
async function main() {
  const focused = document.activeElement;
  wire();
  await loadAppModelCatalog();
  await initializeTargetState();
  if (state.claudeTargetError) status('Manager target: ' + state.claudeTargetError, 'err');
  else status(state.nativeTargetStatus, state.claudeTarget || state.ocManagerTarget ? 'ok' : '');
  if (!windowOverBox() && document.activeElement === focused) $('transcript').focus();
}
main();
