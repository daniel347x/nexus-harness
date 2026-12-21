/* Shared desktop/phone away surface. The emergency checkbox is a deliberate Send choice,
 * independent of away status availability. It stores no away, count, presence or delivery fact.
 */
(function (root) {
  'use strict';
  // @beacon[
  //   id=opc-pane@captureEmergency,
  //   slice_labels=opc-away,opc-app-surface,
  //   kind=ast,
  //   comment=Read the page's explicit emergency Send checkbox at capture time on desktop and phone. No status read is required and no browser-local away authority or persistence is created.,
  // ]
  function captureEmergency(doc) {
    const choice = doc.querySelector('[data-away-emergency]');
    return choice ? choice.checked === true : undefined;
  }
  root.OCAwayMode = Object.freeze({ captureEmergency });
  if (typeof module === 'object' && module.exports) module.exports = root.OCAwayMode;
})(typeof window !== 'undefined' ? window : globalThis);
