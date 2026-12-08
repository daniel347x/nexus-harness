'use strict';

// The host survives when an ordinary document link navigates View's frame, including to another origin.
// Keep ONE return point in host memory, not a second history, a store or a report-link interceptor.
globalThis.opcTakeViewReturn = (() => {
  const slots = new WeakMap();
  // @beacon[
  //   id=opc-pane@mountViewFrame,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Keeps one in-memory View return point on every pagehide, including a restored browser page, and an outer title-bar Back button after frame navigation; the same controller serves both desktop hosts and the phone without reading cross-origin history or changing links.,
  // ]
  function mount(frame, button) {
    const slot = {point: null, returning: false};
    slots.set(frame, slot);
    const bar = button.closest('[data-view-back-bar]');
    const show = on => { button.hidden = !on; if (bar) bar.hidden = !on; };
    function loaded() {
      let view = null;
      try { view = frame.contentWindow?.opcGlimpseView; } catch (_) { /* the report has another origin */ }
      show(!view && !!frame.getAttribute('src'));
      if (!view) return;
      frame.contentWindow.addEventListener('pagehide', () => { slot.point = view.returnPoint(); });
    }
    button.addEventListener('click', () => {
      slot.returning = true;
      // Do not reuse the first ?handle= URL: the reader may have dug much further since then.
      frame.src = globalThis.opcSource?.frameUrl?.('/glimpse.html') ?? '/glimpse.html';
    });
    frame.addEventListener('load', loaded);
  }
  for (const button of document.querySelectorAll('[data-view-back]')) {
    const frame = document.getElementById(button.dataset.viewBack);
    if (frame) mount(frame, button);
  }
  return frame => {
    const slot = slots.get(frame);
    if (!slot?.returning) return null;
    const point = slot.point;
    slot.point = null; slot.returning = false;
    return point;
  };
})();
