'use strict';

// 📊 Tokens' way in on /m (the desktop docks the same page as a band instead: app.js tokensDock): a [data-tokens-open]
// button shows the one sheet (#tokens-sheet: the /tokens page in a frame, loaded on the first opening and kept),
// [data-tokens-close] or Escape hides it. Nothing else on the page changes: drafts, the Send target and the views stay as they are.
(() => {
  const sheet = document.getElementById('tokens-sheet'), frame = sheet?.querySelector('iframe');
  if (!sheet || !frame) return;
  function show(on) {
    if (on && !frame.getAttribute('src')) frame.setAttribute('src', globalThis.opcSource?.frameUrl?.('/tokens.html?embedded=1') ?? '/tokens.html?embedded=1');
    sheet.hidden = !on;
    for (const button of document.querySelectorAll('[data-tokens-open]')) button.setAttribute('aria-pressed', String(on));
    if (on) { try { frame.contentWindow?.opcTokensView?.shown?.(); } catch (_) { /* not loaded yet: it reads by itself */ } }
  }
  document.addEventListener('click', event => {
    const target = event.target?.closest?.('[data-tokens-open], [data-tokens-close]');
    if (target) show(target.hasAttribute('data-tokens-open') ? sheet.hidden : false);
  });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !sheet.hidden) { event.preventDefault(); event.stopPropagation(); show(false); }
  }, true);
  globalThis.opcTokensSheet = {show, shown: () => !sheet.hidden};
})();
