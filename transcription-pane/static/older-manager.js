/* The warning on a Manager that is not the current one, desktop and phone alike: the Manager a Send would reach is older
   than the newest Manager in the one Manager order (manager-order.js), so a bar right above the text box says so, naming
   both, with one tap to go to the current Manager, sending only an unsent draft. Send to the older Manager is untouched.
   The pages keep everything they already own (the target, the drafts, Send and its journal, the selection path); this
   file decides only what the bar says and offers, and paints it. */
(() => {
  'use strict';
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
  // outcome decides. {kind:'draft'}, {kind:'go'} (nothing to carry, one tap to move on) or null.
  // Delivered messages are not input: an empty box always means navigation only.
  // @beacon[
  //   id=opc-pane@olderManagerOffer,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Picks the banner's one tap: nothing while a Send Refine control or selection is on its way; the box's unsent draft goes by ordinary Send; an empty box only goes to the current Manager and never carries a delivered message.,
  // ]
  function offer({draft, busy}) {
    if (busy) return null;
    if (String(draft ?? '').trim()) return {kind: 'draft'};
    return {kind: 'go'};
  }
  // The bar's words: {line, button, title, disabled}. choice: offer's answer (null: no button); moving: the tap is
  // on its way; compact: the short numbers, for the phone and a narrow dictation column.
  function words({here, current}, choice, {compact = false, moving = false} = {}) {
    const name = index => compact ? index : 'Manager-Session-' + index, long = index => 'Manager-Session-' + index;
    const line = 'Send goes to ' + name(here) + '. The current Manager is ' + name(current) + '.';
    if (moving) return {line, button: 'Moving to ' + current + '…', title: '', disabled: true};
    if (!choice) return {line, button: null, title: '', disabled: false};
    if (choice.kind === 'draft') return {line, button: 'Send to ' + current,
      title: 'Selects ' + long(current) + ' and sends this draft there, by the ordinary Send. Nothing goes to ' + long(here) + '.', disabled: false};
    return {line, button: 'Go to ' + current, title: 'Selects ' + long(current) + ' for Send and Refine. Nothing is sent.', disabled: false};
  }
  // Paints the bar from words() (null hides it), touching it only when something changed: the button under a press stays
  // the same node, and a clock's repaint moves nothing. Answers whether it changed, so the phone can refit around it.
  function paint(node, view) {
    const signature = view ? JSON.stringify(view) : '';
    if ((node.dataset.signature || '') === signature) return false;
    node.dataset.signature = signature; node.hidden = !view;
    if (!view) return true;
    const button = node.querySelector('button');
    node.querySelector('.older-line').textContent = view.line;
    button.hidden = !view.button; button.textContent = view.button || ''; button.title = view.title; button.disabled = view.disabled;
    return true;
  }
  globalThis.opcOlderManager = Object.freeze({judge, offer, words, paint});
})();
