/* The warning on a Manager that is not the current one, desktop and phone alike: the Manager a Send would reach is older
   than the newest Manager in the one Manager order (manager-order.js), so a bar right above the text box says so, naming
   both, with one tap to carry the words across. A warning, never a refusal: Send to the older Manager is untouched.
   The pages keep everything they already own (the target, the drafts, Send and its journal, the selection path); this
   file decides only what the bar says and offers, and paints it. */
(() => {
  'use strict';
  // How long a delivered Send still counts as "just sent", and how many moved Sends a device remembers.
  const JUST_SENT_MS = 30 * 60 * 1000, PREVIEW_CHARS = 48, KEEP = 40;
  // hereNames, currentNames: the names each Manager is known by (manager-order.js parse). {here, current} (each its short
  // index, '246' or '246-a') when the current Manager's number is higher, else null.
  // @beacon[
  //   id=opc-pane@olderManagerJudge,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Whether the Manager a Send would reach is older than the current one: only a higher Manager-Session number counts, so the current Manager and every sub-session of its primary (247-a under 247) get no banner, a sub-session of an older primary (246-a) does, and a name with no number is never judged.,
  // ]
  function judge(order, hereNames, currentNames) {
    const here = order?.parse?.(...(hereNames || [])), current = order?.parse?.(...(currentNames || []));
    if (!here || !current || current.index <= here.index) return null;
    return {here: order.index(...hereNames), current: order.index(...currentNames)};
  }
  // What the one tap does now. draft: the box's text; busy: a Send, Refine, control or selection is on its way, whose
  // outcome decides; sent: this Manager's newest Send on this device {id, text, at, delivered}; moved: the Sends already
  // carried across. {kind:'draft'}, {kind:'sent', id, text}, {kind:'go'} (nothing to carry, one tap to move on) or null.
  // @beacon[
  //   id=opc-pane@olderManagerOffer,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Picks what the banner's one tap carries: nothing while anything is on its way (a Send's text stays in its draft until its receipt, so offering it would send it twice), the box's unsent text first, else the text just sent to this Manager while that is unambiguous (delivered, this device's newest Send to it, under JUST_SENT_MS old, not carried across before), else simply going to the current Manager.,
  // ]
  function offer({draft, busy, sent, moved, now = Date.now()}) {
    if (busy) return null;
    if (String(draft ?? '').trim()) return {kind: 'draft'};
    const age = now - sent?.at;
    if (sent?.delivered && String(sent.text ?? '').trim() && !moved?.has(sent.id) && age >= -60000 && age <= JUST_SENT_MS)
      return {kind: 'sent', id: sent.id, text: sent.text};
    return {kind: 'go'};
  }
  function preview(text) {
    const flat = String(text).trim().replace(/\s+/g, ' ');
    return flat.length > PREVIEW_CHARS ? flat.slice(0, PREVIEW_CHARS - 1).trimEnd() + '…' : flat;
  }
  // The bar's words: {line, note, button, title, disabled}. choice: offer's answer (null: no button); moving: the tap is
  // on its way; compact: the short numbers, for the phone and a narrow dictation column.
  function words({here, current}, choice, {compact = false, moving = false} = {}) {
    const name = index => compact ? index : 'Manager-Session-' + index, long = index => 'Manager-Session-' + index;
    const line = 'Send goes to ' + name(here) + '. The current Manager is ' + name(current) + '.';
    if (moving) return {line, note: '', button: 'Moving to ' + current + '…', title: '', disabled: true};
    if (!choice) return {line, note: '', button: null, title: '', disabled: false};
    if (choice.kind === 'sent') return {line, note: 'Just sent: “' + preview(choice.text) + '”. ' + here + ' keeps it.', button: 'Send it to ' + current + ' too',
      title: 'Selects ' + long(current) + ' and sends what you just sent there as well. This undoes nothing: ' + long(here) + ' already has it and may be acting on it.', disabled: false};
    if (choice.kind === 'draft') return {line, note: '', button: 'Send to ' + current,
      title: 'Selects ' + long(current) + ' and sends this draft there, by the ordinary Send. Nothing goes to ' + long(here) + '.', disabled: false};
    return {line, note: '', button: 'Go to ' + current, title: 'Selects ' + long(current) + ' for Send and Refine. Nothing is sent.', disabled: false};
  }
  // Paints the bar from words() (null hides it), touching it only when something changed: the button under a press stays
  // the same node, and a clock's repaint moves nothing. Answers whether it changed, so the phone can refit around it.
  function paint(node, view) {
    const signature = view ? JSON.stringify(view) : '';
    if ((node.dataset.signature || '') === signature) return false;
    node.dataset.signature = signature; node.hidden = !view;
    if (!view) return true;
    const button = node.querySelector('button'), note = node.querySelector('.older-note');
    node.querySelector('.older-line').textContent = view.line;
    note.textContent = view.note; note.hidden = !view.note;
    button.hidden = !view.button; button.textContent = view.button || ''; button.title = view.title; button.disabled = view.disabled;
    return true;
  }
  // The Sends already carried across, by their journal ids: remembered on this device, so a reload never offers one again.
  function movedStore(read, write) {
    let saved = [];
    try { saved = JSON.parse(read() || '[]'); } catch (_) { /* a damaged list only forgets */ }
    const ids = new Set(Array.isArray(saved) ? saved : []);
    return {has: id => ids.has(id), add(id) {
      ids.add(id);
      try { write(JSON.stringify([...ids].slice(-KEEP))); } catch (_) { /* this page still remembers it */ }
    }};
  }
  globalThis.opcOlderManager = Object.freeze({judge, offer, words, paint, movedStore, JUST_SENT_MS});
})();
