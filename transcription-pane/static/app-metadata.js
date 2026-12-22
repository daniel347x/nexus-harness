/* The Manager App's one page-boot metadata loader: every page reads all twelve families from ONE
   GET /api/app/metadata, caches the parsed payload for the life of the page, and exposes
   globalThis.opcAppMetadata.ready() -> Promise<payload> and .get() -> payload (which throws loudly
   before the payload exists). There is no fallback metadata here: a descriptor a page does not get
   from the server is a descriptor the page must not pretend to know.

   Ordering is the whole job. A classic <script src="app-metadata.js"> tag alone does NOT make the
   classic scripts after it wait for this page's asynchronous fetch: they would run first and read an
   empty loader. So every page keeps its downstream scripts inside ONE inert
   <template data-opc-defer> — template contents are neither executed nor fetched, and each script tag
   keeps its exact text — and this loader waits for DOMContentLoaded, awaits the one metadata request,
   then clones those scripts one at a time into the template's place as ordinary classic scripts in
   their original document order, copying src, onerror and every other attribute so a failed asset
   reports exactly as it did before. Inline blocks (the Tokens page's own choices) are cloned the same
   way, as their exact text. A script therefore only ever runs once the metadata has settled.

   The loader also adopts a host that has already provided opcAppMetadata (the Node acceptance VMs do):
   that exact object is preserved and no fetch is made, while a real page still gets its inert scripts
   activated. Without a document (Node) it installs the API and touches the network only when something
   asks for ready(). */
// @beacon[
//   id=opc-pane@opcAppMetadata,
//   slice_labels=opc-app-surface,opc-pane,opc-marks,
//   kind=ast,
//   comment=The one page-boot metadata loader: adopts an injected opcAppMetadata untouched, otherwise performs the single GET /api/app/metadata, caches it, exposes fail-loud get()/ready() plus scriptsReady() (the promise settled once data-opc-defer template scripts finish loading or failing), and clones inert template scripts sequentially so no consumer runs before the payload settles.,
// ]
function installAppMetadata(global) {
  'use strict';
  const ENDPOINT = '/api/app/metadata';
  const DEFER_ATTRIBUTE = 'data-opc-defer';
  const BOOT_FLAG = '__opcAppMetadataBooted';
  let scriptsBooted = null;

  function copyDeferredScript(script, doc, parent, anchor) {
    return new Promise(resolve => {
      let settled = false;
      const finish = () => {
        if (settled) return;
        settled = true;
        resolve();
      };
      const clone = doc.createElement('script');
      for (const attribute of Array.from(script.attributes || [])) {
        if (attribute.name === DEFER_ATTRIBUTE) continue;
        clone.setAttribute(attribute.name, attribute.value);
      }
      if (script.getAttribute('src')) {
        // A classic script; its own onerror/onload attribute handlers were copied and fire on the clone.
        clone.addEventListener('load', finish);
        clone.addEventListener('error', finish);
        parent.insertBefore(clone, anchor);
      } else {
        // An inline block runs its exact text now, in place, and is already finished when insertion returns.
        clone.text = script.text;
        parent.insertBefore(clone, anchor);
        finish();
      }
    });
  }

  // One inert <template data-opc-defer> per page; its contents were never fetched or run. The clones take
  // the template's place in the document, one at a time, so their original order is the order they run in.
  async function activateDeferredScripts(doc) {
    for (const template of Array.from(doc.querySelectorAll(`template[${DEFER_ATTRIBUTE}]`))) {
      const parent = template.parentNode;
      const anchor = template.nextSibling;
      if (!parent || !template.content || typeof template.content.querySelectorAll !== 'function') continue;
      for (const script of Array.from(template.content.querySelectorAll('script'))) {
        await copyDeferredScript(script, doc, parent, anchor);
      }
    }
  }

  // Wait for the document to finish parsing, settle the metadata (a failed request still releases the
  // page's own scripts, which then report the missing metadata loudly at their first get()), and clone
  // the page's inert scripts one at a time in their original order. Returns the single boot promise
  // exposed as opcAppMetadata.scriptsReady(), settled when the last deferred script has loaded or failed.
  function bootMetadataScripts(settleMetadata) {
    if (scriptsBooted) return scriptsBooted;
    const doc = global.document;
    if (!doc || typeof doc.querySelectorAll !== 'function' || typeof doc.createElement !== 'function') {
      scriptsBooted = Promise.resolve();
      return scriptsBooted;
    }
    if (global[BOOT_FLAG]) {
      scriptsBooted = Promise.resolve();
      return scriptsBooted;
    }
    global[BOOT_FLAG] = true;
    scriptsBooted = new Promise(resolve => {
      const run = () => {
        Promise.resolve().then(settleMetadata).catch(() => null)
          .then(() => activateDeferredScripts(doc))
          .catch(() => null)
          .then(() => resolve());
      };
      if (doc.readyState === 'loading') doc.addEventListener('DOMContentLoaded', run, {once: true});
      else run();
    });
    return scriptsBooted;
  }

  function scriptsReady() {
    return scriptsBooted || Promise.resolve();
  }

  // A host that injected opcAppMetadata owns metadata here (Node acceptance VMs, an embedding page):
  // preserve that exact object and never fetch, so injected values are what every consumer reads.
  const injected = global.opcAppMetadata;
  if (injected && typeof injected === 'object') {
    bootMetadataScripts(() => injected.ready());
    try {
      if (typeof injected.get !== 'function') Object.defineProperty(injected, 'get', {configurable: true, value: () => injected});
      if (typeof injected.ready !== 'function') Object.defineProperty(injected, 'ready', {configurable: true, value: () => Promise.resolve(injected)});
      if (typeof injected.scriptsReady !== 'function') Object.defineProperty(injected, 'scriptsReady', {configurable: true, value: scriptsReady});
    } catch (_) { /* a frozen injected authority stays exactly as it was given */ }
    if (typeof module !== 'undefined' && module.exports) module.exports = injected;
    return injected;
  }

  let payload = null;
  let failure = null;
  let request = null;

  const api = {ready, get, scriptsReady, endpoint: ENDPOINT};
  global.opcAppMetadata = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;

  // One request for the life of the page; later callers share it. The payload also lands as direct
  // properties (api.marks, …) so a consumer written against an injected payload object reads the same.
  function start() {
    if (payload) return Promise.resolve(payload);
    if (failure) return Promise.reject(failure);
    if (request) return request;
    request = Promise.resolve()
      .then(() => {
        if (typeof global.fetch !== 'function') throw new Error(`This page cannot read app metadata: fetch is unavailable (needed for ${ENDPOINT}).`);
        return global.fetch(ENDPOINT, {headers: {Accept: 'application/json'}, cache: 'no-cache'});
      })
      .then(response => {
        if (!response || !response.ok) {
          const status = response && response.status ? ` HTTP ${response.status}` : ' with no response';
          throw new Error(`The app metadata request failed${status} (${ENDPOINT}).`);
        }
        return response.json();
      })
      .then(data => {
        if (!data || typeof data !== 'object' || Array.isArray(data)) {
          throw new Error(`The app metadata response is not an object (${ENDPOINT}).`);
        }
        payload = data;
        for (const key of Object.keys(data)) if (!(key in api)) api[key] = data[key];
        return payload;
      })
      .catch(error => {
        failure = error instanceof Error ? error : new Error(String(error));
        throw failure;
      });
    // The page boot below handles a failed request; a page that never asks for ready() is not an unhandled rejection.
    request.catch(() => {});
    return request;
  }

  function ready() {
    return start();
  }

  function get() {
    if (payload) return payload;
    if (failure) throw new Error(`App metadata is unavailable: ${failure.message}`);
    throw new Error('App metadata is not ready yet: await opcAppMetadata.ready() before reading it '
      + `(the page boot loader has not finished the one GET ${ENDPOINT}).`);
  }

  if (typeof global.document !== 'undefined') {
    // Page boot: the request goes out now, beside the parse, and the waiting scripts follow DOMContentLoaded.
    start().catch(() => {});
    bootMetadataScripts(start);
  }
  return api;
}

installAppMetadata(typeof globalThis !== 'undefined' ? globalThis : this);
