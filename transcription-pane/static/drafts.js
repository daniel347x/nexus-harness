'use strict';
// Several drafts at once, desktop editor and phone page alike: ONE text box on each page, the drafts as data. A row of
// colour chips above the box, one per draft, shows each draft's colour and first words; a tap puts that draft in the box,
// ＋ opens the empty draft, ✕ deletes a draft, and press-and-hold (or right-click) opens its menu (Undo Refine / Use
// Refine result, Copy, Delete, Restore deleted). Refine, After ---, RA&S and Send stay the pages' own and act on the draft they were started
// on, so a draft refines or sends in the background while another one is in the box. Another module's chips in the same strip
// (reply.js's ↩ replies, after ＋) are pills of this strip too: the same ✕, hold and menu (mount's others), and their delete keeps
// its words in the same one Restore deleted draft slot (keepDeleted, restorer).
//
// Storage, per device and page (the pages pass their own prefix): one key per draft (PREFIX:<id>) and one index key
// (PREFIX: order, active, the last deleted draft). The set of draft keys is the truth for which drafts exist: a key the
// index does not list (another tab made it) is added back on load, so no tab can lose another's draft. Every write is
// read back; a failed write throws, and the pages keep the text visible and say so.
(function (root) {
  // A fixed sequence of colours, yellow first, chosen to stay apart on the pages' dark ground; a new draft takes the first
  // colour no open draft uses, so every draft keeps its colour until it is sent or deleted.
  const PALETTE = [
    ['yellow', '#f5c518'], ['cyan', '#22c7e8'], ['pink', '#ff5fa2'], ['green', '#3fcf6a'], ['orange', '#ff8a1f'],
    ['violet', '#9b7bff'], ['red', '#ff4d4d'], ['teal', '#14b8a6'], ['lime', '#a3e635'], ['blue', '#4c8dff'],
    ['peach', '#ffb38a'], ['magenta', '#e040fb'], ['gold', '#c9a227'], ['sky', '#7dd3fc'], ['rose', '#fb7185'],
    ['mint', '#86efac'], ['amber', '#f59e0b'], ['lavender', '#c4b5fd'], ['coral', '#ff7a5c'], ['olive', '#9aa83a'],
    ['indigo', '#818cf8'], ['salmon', '#fa8072'], ['aqua', '#5eead4'], ['silver', '#cbd5e1']];
  const MAX = PALETTE.length, HOLD_MS = 480, HOLD_SLOP = 10, SENT_MS = 2500;
  // ＋ touches no other draft: a Refine, RA&S or reply Send running in the background keeps its own draft, by id, whatever the box shows.
  const ADD_TIP = 'New draft: an empty box in the next colour. The other drafts stay as they are, and anything running in the background (a Refine, RA&S, a reply’s Send, a note being saved) carries on untouched.';
  // Persisted marks survive a reload (a Refine cut off by one says so); 'sending' and 'sent' live in this page only.
  const MARKS = new Set(['refining', 'refined', 'failed']);

  // A draft's chip label: its first words, Markdown heading marks and runs of space folded away; CSS cuts it to fit.
  function label(text) {
    const line = String(text || '').replace(/^[\s#>*-]+/, '').replace(/\s+/g, ' ').trim();
    return line ? line.slice(0, 40) : 'New';
  }
  function words(text) { const t = String(text || '').trim(); return t ? t.split(/\s+/).length : 0; }

  // @beacon[
  //   id=opc-pane@createDrafts,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Per-device main drafts over the shared immutable edit owner: current words and one Undo or parked alternate per draft. Verified successors retire their own superseded revisions; exact journal snapshots and independent foreign words stay. Load claims own versions without republishing and repairs orphaned Refine marks on reload and storage sync. Sync respects a removed durable draft instead of rewriting an idle tab's copy; actual local Refine jobs recording holds and unsaved words keep their owner. Delete hands protected words to recovery and verifies captured physical removal before settling its own memory-only tuples, so a refused physical removal keeps the visible draft persistable and a replacement blank cannot flush deleted words back. Identical copies use the same draft id, never similar words as identity. Legacy originals recovery receipt settlement colours and the one deleted slot retain their existing owners.,
  // ]
  function create({ prefix, storage = root.localStorage, page = 'page', now = () => Date.now(), tabId = null,
    random = () => root.crypto.randomUUID(), later = (fn, ms) => root.setTimeout(fn, ms),
    recoverOriginals = null, onStorageError = () => {}, isRefining = () => false } = {}) {
    const INDEX = prefix, ITEM = prefix + ':';
    const drafts = new Map(), live = new Map();  // id -> record; id -> {mark, note} for this page only
    const spokenFor = new Set();  // ids a recording began on (Leg 18): not empty for a sweep while its words are in flight
    let order = [], active = null, deleted = null, records = null;
    const listeners = new Set();
    const restorers = new Map();  // kind -> fn(payload): another strip chip's module takes its deleted entry back (reply.js)

    function read(key) { try { return storage.getItem(key); } catch (_) { return null; } }
    // Settlement must not treat a throwing read as absence. Unknown is not gone.
    function readKnown(key) {
      try { return { ok: true, value: storage.getItem(key) }; }
      catch (_) { return { ok: false, value: undefined }; }
    }
    function positivelyGone(key, value) {
      const seen = readKnown(key);
      if (!seen.ok) return false;
      return seen.value !== value;
    }
    // A version key we cannot read is unknown, not gone. The owner's enumeration swallows that throw, so settlement
    // has to notice it itself before it removes anything.
    function unreadableVersion() {
      try {
        for (let i = 0; i < storage.length; i++) {
          const key = storage.key(i);
          if (!key || !key.startsWith(ITEM) || !key.includes('~')) continue;
          if (!readKnown(key).ok) return true;
        }
      } catch (_) { return true; }
      return false;
    }
    // Own versions go through the owner's clear, once. A foreign displayed version is removed only by its exact bytes.
    // Do not retry an own clear: a one-shot delete failure must stay a failure.
    function clearVersion(recordId, owner, witness) {
      const exact = witness && typeof witness.key === 'string' ? { key: witness.key, value: witness.value } : null;
      if (!exact) return false;
      if (owner === ownerId() && recordId) return !!edits().clear(recordId, exact, { released: true });
      return removeExact(exact);
    }
    // The acknowledged version and its own earlier revisions, by the record's draft key (an extra chip's
    // facade id is not that key). A later different write is not in this line.
    function acknowledgedPast(draftId, parsed) {
      const key = parsed && typeof parsed.key === 'string' && draftIdOk(parsed.key) ? parsed.key : draftId;
      return edits().read({ includeResolved: true }).filter(entry =>
        entry.record && entry.witness && entry.record.targetKind === 'main' && entry.record.key === key &&
        entry.record.id === parsed.id && entry.record.owner === parsed.owner &&
        (entry.record.rev <= parsed.rev || entry.record.text === parsed.text));
    }
    // Identities only: which record was adopted, not its words. A newer revision of that record is a later write.
    function lineIdentity(raw) {
      if (!raw || typeof raw.id !== 'string' || !raw.id || typeof raw.owner !== 'string' || !raw.owner) return null;
      if (typeof raw.key !== 'string' || !draftIdOk(raw.key) || !Number.isSafeInteger(raw.rev)) return null;
      return { id: raw.id, owner: raw.owner, key: raw.key, rev: raw.rev };
    }
    function sourceLinesFrom(meta) {
      const raw = meta && meta.sourceLines;
      if (!Array.isArray(raw)) return [];
      return raw.map(lineIdentity).filter(Boolean);
    }
    function mergeLines(lines) {
      const merged = new Map();
      for (const line of lines) {
        const id = lineIdentity(line);
        if (!id) continue;
        const key = id.id + '\0' + id.owner + '\0' + id.key;
        const prev = merged.get(key);
        if (!prev || id.rev > prev.rev) merged.set(key, id);
      }
      return [...merged.values()];
    }
    function parseRecord(witness) {
      if (!witness || typeof witness.value !== 'string') return null;
      try {
        const parsed = JSON.parse(witness.value);
        return parsed && typeof parsed === 'object' ? parsed : null;
      } catch (_) { return null; }
    }
    // Record the displayed foreign line, and any line that version already remembered, on this facade.
    function rememberSource(d) {
      const parsed = parseRecord(d.adoptedFrom && d.adoptedFrom.witness);
      const adopted = lineIdentity(parsed);
      if (!adopted) return;
      d.sourceLines = mergeLines([adopted, ...sourceLinesFrom(parsed.meta), ...(Array.isArray(d.sourceLines) ? d.sourceLines : [])]);
    }
    function rememberedLines(d, parsed) {
      return mergeLines([...(Array.isArray(d && d.sourceLines) ? d.sourceLines : []), ...sourceLinesFrom(parsed && parsed.meta)]);
    }
    function sourceVersions(lines) {
      const wanted = mergeLines(lines || []);
      if (!wanted.length) return [];
      return edits().read({ includeResolved: true }).filter(entry => {
        if (!entry.record || !entry.witness || entry.record.targetKind !== 'main') return false;
        return wanted.some(line => entry.record.id === line.id && entry.record.owner === line.owner &&
          entry.record.key === line.key && entry.record.rev <= line.rev);
      });
    }
    function foreignDisplayedLine(d) {
      const parsed = parseRecord(d.witness || (d.adoptedFrom && d.adoptedFrom.witness));
      if (!parsed || typeof parsed.id !== 'string' || typeof parsed.owner !== 'string') return [];
      return acknowledgedPast(d.id, parsed);
    }
    // Own line, or the displayed foreign line, plus any source line adoption recorded. Never a later write.
    function settlementLine(d, id, duplicates = false) {
      const own = d.owner === ownerId() && d.recordId && !d.adoptedFrom;
      const base = own ? ownLine(id) : foreignDisplayedLine(d);
      const extra = sourceVersions(rememberedLines(d, parseRecord(d.witness || (d.adoptedFrom && d.adoptedFrom.witness))));
      const seen = new Set();
      const line = [];
      // A deliberate Delete also ends another owner's exact copy, not its independently changed words.
      // A Send receipt still settles only the versions its witness names.
      const copies = duplicates ? edits().read({ includeResolved: true }).filter(entry =>
        entry.record.targetKind === 'main' && entry.record.key === (parseRecord(d.witness)?.key || id) &&
        entry.record.text === d.text && (entry.record.original ?? null) === (d.alt?.kind === 'original' ? d.alt.text : null) &&
        (entry.record.parked ?? null) === (d.alt?.kind === 'refined' ? d.alt.text : null))
        .flatMap(entry => acknowledgedPast(id, entry.record)) : [];
      for (const entry of [...base, ...extra, ...copies]) {
        if (!entry || !entry.witness || seen.has(entry.witness.key)) continue;
        seen.add(entry.witness.key);
        line.push(entry);
      }
      return line;
    }
    // A draft whose newest version another tab wrote. Display repairs stay here until Dan's next edit.
    function foreignShown(d) {
      return !!(d && typeof d.owner === 'string' && d.owner !== ownerId());
    }
    function write(key, value) {
      storage.setItem(key, value);
      if (storage.getItem(key) !== value) throw new Error('browser storage readback failed');
    }
    function valid(d) {
      return d && d.schemaVersion === 1 && typeof d.id === 'string' && /^[0-9a-f]{8,32}$/.test(d.id) && typeof d.text === 'string' &&
        Number.isSafeInteger(d.color) && d.color >= 0 && d.color < MAX && Number.isSafeInteger(d.rev);
    }
    const draftIdOk = id => typeof id === 'string' && /^[0-9a-f]{8,32}$/.test(id);
    // Same tab across a reload (a pending receipt still names this owner); a new tab is a new owner.
    // Tests pin tabId. sessionStorage is per tab and survives reload; page is the fallback where it is absent.
    function ownerId() {
      if (tabId) return String(tabId);
      const sk = INDEX + '~tab';
      try {
        const ss = root.sessionStorage;
        if (ss) {
          let id = ss.getItem(sk);
          if (!id) { id = String(page); ss.setItem(sk, id); }
          return id;
        }
      } catch (_) { /* a private mode with no session store uses the page id */ }
      return String(page);
    }
    function legacyDraft(key, value, parsed) {
      if (!parsed || typeof parsed !== 'object' || String(key).includes('~')) return null;
      if (!valid(parsed) || key !== ITEM + parsed.id) return null;
      const alt = parsed.alt && typeof parsed.alt.text === 'string' ? parsed.alt : null;
      return {
        targetKind: 'main', key: parsed.id, id: parsed.id, text: parsed.text, base: null, keep: true,
        original: alt && alt.kind !== 'refined' ? alt.text : null,
        parked: alt && alt.kind === 'refined' ? alt.text : null,
        meta: { schemaVersion: 1, color: parsed.color, createdAt: parsed.createdAt, mark: parsed.mark || null,
          note: parsed.note || '', facadeRev: parsed.rev, writer: parsed.writer || page },
      };
    }
    function held(entry) {
      if (!entry?.witness) return false;
      if (journalHeld(entry.witness)) return true;
      const id = entry.record?.key;
      const d = drafts.get(id);
      // The one empty draft is not recoverable words, so retirement would drop it. Keep it while it is in the map;
      // sweep removes a non-active empty draft itself. During its first publish the witness is not assigned yet.
      if (!d || !empty(d)) return false;
      return !d.witness || d.witness.key === entry.witness.key;
    }
    function edits() {
      if (records) return records;
      const api = root.opcEditRecords;
      if (!api || typeof api.create !== 'function') throw new Error('edit records are unavailable');
      records = api.create({ prefix: ITEM, storage: () => storage, now, tabId: ownerId(), random, legacy: legacyDraft, referenced: held });
      return records;
    }
    function altOf(record) {
      if (typeof record.original === 'string') return { text: record.original, kind: 'original', at: record.at };
      if (typeof record.parked === 'string') return { text: record.parked, kind: 'refined', at: record.at };
      return null;
    }
    function metaOf(d) {
      const meta = { schemaVersion: 1, color: d.color, createdAt: d.createdAt, mark: d.mark || null, note: d.note || '',
        facadeRev: d.rev, writer: d.writer || page, latestTuple: d.historyReady === true };
      // Identities of a line this edit adopted. Absent on every record that did not adopt, including legacy.
      if (Array.isArray(d.sourceLines) && d.sourceLines.length) meta.sourceLines = d.sourceLines.map(line => ({ id: line.id, owner: line.owner, key: line.key, rev: line.rev }));
      return meta;
    }
    function applyResult(d, result) {
      if (!result || result.outcome === 'memoryOnly') {
        d.memoryOnly = true;
        const error = new Error('browser storage readback failed; copy the visible draft before reloading');
        onStorageError(error, { kind: 'main draft version', draftId: d.id,
          attemptedBytes: result?.record ? 2 * JSON.stringify(result.record).length : null });
        throw error;
      }
      d.recordId = result.record.id;
      d.owner = result.record.owner;
      d.witness = result.witness;
      d.updatedAt = result.record.at;
      d.memoryOnly = false;
      if (d.adoptedFrom && result.outcome === 'kept') {
        const from = d.adoptedFrom;
        d.adoptedFrom = null;
        removeExact(from.witness);
      }
      return d;
    }
    // Point 4: our version is already durable. Remove only the adopted key if its bytes are still exactly those.
    function removeLegacy(id) {
      const key = ITEM + id, raw = read(key);
      if (raw == null) return true;
      let parsed; try { parsed = JSON.parse(raw); } catch (_) { return false; }
      if (!parsed || parsed.id !== id || raw !== JSON.stringify(parsed)) return false;
      try { storage.removeItem(key); } catch (_) { return false; }
      return storage.getItem(key) === null;
    }
    function removeExact(witness) {
      if (!witness || typeof witness.key !== 'string') return false;
      try {
        if (storage.getItem(witness.key) !== witness.value) return false;
        storage.removeItem(witness.key);
        return storage.getItem(witness.key) === null;
      } catch (_) { return false; }
    }
    function publish(d) {
      d.updatedAt = now(); d.writer = page;
      if (d.adoptedFrom) rememberSource(d);
      const alt = d.alt && typeof d.alt.text === 'string' ? d.alt : null;
      const patch = {
        text: d.text, base: null,
        original: alt && alt.kind !== 'refined' ? alt.text : null,
        parked: alt && alt.kind === 'refined' ? alt.text : null,
        meta: metaOf(d),
      };
      const mine = d.recordId && d.owner === ownerId() && !d.adoptedFrom;
      const result = mine
        ? edits().transition(d.recordId, patch)
        : edits().begin({ targetKind: 'main', key: d.id, id: d.adoptedFrom ? undefined : d.id, keep: true, ...patch });
      applyResult(d, result);
      retirePast(d);
      return d;
    }
    // Send owns its exact snapshot independently of later edits. A record still naming these bytes keeps them,
    // including an old or unreadable journal. This is a read, never a journal repair, release or collection.
    function journalHeld(witness) {
      try {
        for (let i = 0; i < storage.length; i++) {
          const key = storage.key(i);
          if (!key || !/^(pane_m_v1:send:|pane_claude_send_v1|pane_(m_v1:manager|manager_v1):opencode:)/.test(key)) continue;
          const raw = storage.getItem(key);
          let record; try { record = JSON.parse(raw); } catch (_) { if (raw?.includes(witness.key)) return true; continue; }
          const held = record?.witness?.draftWitness || record?.frozen?.draftWitness || record?.draftWitness;
          if (held?.key === witness.key && held.value === witness.value) return true;
        }
      } catch (_) { return true; }
      return false;
    }
    // @beacon[
    //   id=opc-pane@retireMainDraftHistory,
    //   slice_labels=opc-pane,
    //   kind=ast,
    //   comment=Retires only superseded revisions of this main draft's own line after its current tuple is verified. Old unbounded histories first hand their longest original to the existing recovery holder. Foreign lines and exact Send snapshots stay; notes and Reply keep their existing retention.,
    // ]
    function retirePast(d) {
      if (!d.witness || d.owner !== ownerId() || !d.recordId) return;
      const current = parseRecord(d.witness), known = readKnown(d.witness.key);
      if (!current || !known.ok || known.value !== d.witness.value) return;
      const older = edits().read({ includeResolved: true }).filter(entry => entry.record.id === current.id &&
        entry.record.owner === current.owner && entry.record.rev < current.rev && entry.witness);
      if (!d.historyReady) {
        const originals = [...protectedWords(current), ...older.flatMap(entry => protectedWords(entry.record))];
        const longest = originals.reduce((best, text) => text.length > best.length ? text : best, '');
        if (longest && (typeof recoverOriginals !== 'function' || recoverOriginals([longest]) !== true)) {
          onStorageError(new Error('Older draft originals could not be saved to Last original; their stored copies were kept.'));
          return;
        }
        d.historyReady = true;
      }
      for (const entry of older) if (!journalHeld(entry.witness))
        edits().clear(entry.record.id, entry.witness, { released: true });
    }
    function persist(d) { return publish(d); }
    function persistIndex() { write(INDEX, JSON.stringify({ schemaVersion: 1, order, active, deleted })); }
    function protectedWords(record) {
      return [record?.original, record?.parked].filter(value => typeof value === 'string' && value);
    }
    function ownLine(draftId) {
      return edits().read({ includeResolved: true }).filter(entry => entry.record && entry.record.targetKind === 'main' &&
        entry.record.key === draftId && entry.record.owner === ownerId() && entry.witness);
    }
    function handOff(words, release) {
      const unique = [...new Set(words)];
      if (!unique.length) return true;
      return typeof release === 'function' && release(unique) === true;
    }
    function holdingAcknowledged(draftId, text) {
      return edits().read({ includeResolved: true }).some(entry => {
        if (!entry.record || entry.record.owner !== ownerId() || entry.record.key !== draftId) return false;
        if (entry.record.text !== text || !entry.witness) return false;
        const seen = readKnown(entry.witness.key);
        if (!seen.ok) return true;
        return seen.value === entry.witness.value;
      });
    }
    function changed(what = 'paint') { for (const fn of listeners) { try { fn(what); } catch (_) { /* a page's painter never breaks the store */ } } }
    // A sent chip still showing its ✓ no longer holds its colour: the next draft may take it at once.
    function freeColor(skip = null) {
      const used = new Set([...drafts.values()].filter(d => d.id !== skip && live.get(d.id)?.mark !== 'sent').map(d => d.color));
      for (let i = 0; i < MAX; i++) if (!used.has(i)) return i;
      return -1;
    }
    function newId() { let id; do id = String(random()).replace(/-/g, '').slice(0, 12).toLowerCase(); while (drafts.has(id) || !/^[0-9a-f]{8,32}$/.test(id)); return id; }
    function make(text = '', color = freeColor(), alt = null, allowMemory = false) {
      if (color < 0) throw new Error('All ' + MAX + ' draft colours are in use; send or delete a draft first');
      const d = { schemaVersion: 1, id: newId(), color, text, rev: 0, createdAt: now(), updatedAt: now(), alt: alt && typeof alt.text === 'string' ? { text: alt.text, kind: alt.kind === 'refined' ? 'refined' : 'original', at: now() } : null, mark: null, note: '' };
      d.historyReady = true;
      drafts.set(d.id, d); order.push(d.id);
      try { persist(d); } catch (error) { if (!allowMemory) throw error; onStorageError(error); }
      return d;
    }
    function empty(d) { return !!d && !d.text.trim() && !d.alt && !live.has(d.id) && d.mark !== 'refining' && !spokenFor.has(d.id); }
    // A recording began on this draft (Leg 18): its words are on their way, so the draft is not empty for a sweep,
    // however it looks. Held until no recording writes there any more (a pill with chunks in flight never vanishes);
    // then an empty one not in the box vanishes, as leaving any empty draft does (a recording that followed the box
    // away from a fresh pill before a word landed leaves no blank chip behind).
    function hold(id) { if (drafts.has(id) && !spokenFor.has(id)) { spokenFor.add(id); changed('paint'); } }
    function unhold(id) {
      if (!spokenFor.delete(id)) return;
      if (id !== active && empty(drafts.get(id))) { sweep(active); try { persistIndex(); } catch (_) { /* the index catches up at the next write */ } }
      changed('paint');
    }
    // Leaving an empty draft makes it vanish: the row never fills with blank chips.
    function sweep(keep) {
      for (const id of [...order]) if (id !== keep && empty(drafts.get(id))) {
        const d = drafts.get(id);
        if (d?.witness) removeExact(d.witness);
        else try { removeLegacy(id); } catch (_) { /* a stale empty key is harmless and swept next time */ }
        drafts.delete(id); order = order.filter(x => x !== id);
      }
    }

    // Load: every stored draft, in the index's order, orphans after by creation. A sync (another tab wrote) reads only:
    // writing the index back from both tabs, each with its own active draft, would bounce storage events between them.
    function facadeFrom(record, witness, id = record.key) {
      const meta = record.meta && typeof record.meta === 'object' ? record.meta : {};
      const color = Number.isSafeInteger(meta.color) && meta.color >= 0 && meta.color < MAX ? meta.color : 0;
      const facade = {
        schemaVersion: 1, id, color, text: record.text,
        rev: Number.isSafeInteger(meta.facadeRev) ? meta.facadeRev : record.rev,
        createdAt: Number.isFinite(meta.createdAt) ? meta.createdAt : record.at,
        updatedAt: record.at, alt: altOf(record), mark: meta.mark || null, note: meta.note || '',
        writer: meta.writer || page, recordId: record.id, owner: record.owner, witness: witness || null,
        historyReady: meta.latestTuple === true,
        loadedWriter: meta.writer || page, loadedAt: record.at,
        loadedRev: Number.isSafeInteger(meta.facadeRev) ? meta.facadeRev : record.rev,
      };
      const lines = sourceLinesFrom(meta);
      if (lines.length) facade.sourceLines = lines;
      return facade;
    }
    function load(legacyText = '', { write: writing = true } = {}) {
      let index = null; try { index = JSON.parse(read(INDEX) || 'null'); } catch (_) { index = null; }
      drafts.clear();
      const entries = edits().read({ includeResolved: true }).filter(entry => entry.record.targetKind === 'main' && draftIdOk(entry.record.key));
      const byId = new Map();
      for (const entry of entries) {
        const list = byId.get(entry.record.key) || [];
        list.push(entry);
        byId.set(entry.record.key, list);
      }
      for (const [id, list] of byId) {
        const mine = list.filter(entry => entry.record.owner === ownerId());
        // A line an adoption recorded is that draft's history, not a newer draft, even when its revision
        // number is higher than the adopter's new record. A later write on that line is not covered.
        const uncovered = list.filter(entry => !list.some(other => sourceLinesFrom(other.record.meta).some(line =>
          entry.record.id === line.id && entry.record.owner === line.owner && entry.record.key === line.key &&
          entry.record.rev <= line.rev)));
        const pool = mine.length ? mine : (uncovered.length ? uncovered : list);
        pool.sort((a, b) => b.record.rev - a.record.rev || b.record.at - a.record.at);
        const chosen = pool[0];
        const facade = facadeFrom(chosen.record, chosen.outcome === 'memoryOnly' ? null : chosen.witness, id);
        // Claim, don't re-key. The stored version enters this document's live map with its key unchanged, so the
        // first edit after a reload transitions it, and a receipt captured before the reload still names it. claim
        // writes nothing, so a second document that shares this owner (a duplicated tab) does not republish.
        if (chosen.record.owner === ownerId() && chosen.witness) {
          try {
            const adopted = edits().restore(chosen, { claim: true });
            if (adopted && adopted.outcome !== 'memoryOnly') applyResult(facade, adopted);
            else { facade.recordId = null; facade.adoptedFrom = { id: chosen.record.id, witness: chosen.witness }; }
          } catch (_) { facade.recordId = null; }
        } else if (chosen.witness && chosen.record.owner !== ownerId()) {
          // The displayed foreign version: an edit writes ours first, then removes these exact bytes.
          facade.recordId = null;
          facade.adoptedFrom = { id: chosen.record.id, witness: chosen.witness };
        }
        drafts.set(id, facade);
        for (const other of list) {
          if (other === chosen) continue;
          if (other.record.text === chosen.record.text && (other.record.original ?? null) === (chosen.record.original ?? null) &&
            (other.record.parked ?? null) === (chosen.record.parked ?? null)) continue;
          // This page's own older revision, and the displayed version's own earlier lineage, are history: stored,
          // protected, not a chip. A version written independently is still shown beside the draft.
          if (other.record.owner === ownerId()) continue;
          if (other.record.id === chosen.record.id && other.record.owner === chosen.record.owner) continue;
          // A line this draft adopted is the same history, even after a reload gave the adopted version a new id.
          if (sourceLinesFrom(chosen.record.meta).some(line => other.record.id === line.id && other.record.owner === line.owner &&
            other.record.key === line.key && other.record.rev <= line.rev)) continue;
          const nid = newId();
          const extra = facadeFrom(other.record, other.witness, nid);
          extra.adoptedFrom = { id: other.record.id, witness: other.witness };
          extra.recordId = null;
          drafts.set(nid, extra);
        }
      }
      const listed = Array.isArray(index?.order) ? index.order.filter(id => drafts.has(id)) : [];
      const orphans = [...drafts.keys()].filter(id => !listed.includes(id)).sort((a, b) => drafts.get(a).createdAt - drafts.get(b).createdAt);
      order = [...new Set([...listed, ...orphans])];
      deleted = index?.deleted && typeof index.deleted.text === 'string' ? index.deleted : null;
      active = drafts.has(index?.active) ? index.active : order[order.length - 1] || null;
      // A stored mark is not a running job. Read-only sync must repair it too, without rewriting a foreign line.
      for (const d of drafts.values()) if (d.mark === 'refining' && !isRefining(d.id)) {
        d.mark = 'failed'; d.note = 'Its Refine did not finish (a reload or a closed tab cut it off); the text is kept.';
        if (writing && !foreignShown(d)) { try { persist(d); } catch (_) {} }
      }
      if (!writing) return api.active();
      // Two drafts on one colour (two tabs created at once): the later one moves to a free colour.
      const seen = new Set();
      for (const id of order) {
        const d = drafts.get(id);
        if (seen.has(d.color)) {
          const c = freeColor(id);
          // A foreign facade keeps the repair in memory. Persisting it would adopt a draft another tab wrote.
          if (c >= 0) { d.color = c; if (!foreignShown(d)) { try { persist(d); } catch (_) {} } }
        }
        seen.add(d.color);
      }
      if (!drafts.size) { const d = make(String(legacyText || ''), freeColor(), null, true); active = d.id; }
      else if (writing && legacyText && ![...drafts.values()].some(d => d.text === legacyText)) {
        const here = drafts.get(active);
        if (here && !here.text) { here.text = String(legacyText); here.rev++; try { persist(here); } catch (_) { /* the page marker still holds the words */ } }
      } else if (writing && legacyText) {
        const match = [...drafts.values()].find(d => d.text === legacyText);
        if (match && drafts.get(active)?.text !== legacyText) active = match.id;
      }
      sweep(active);
      // Readable drafts remain usable even if bookkeeping cannot be written. Existing own histories can release
      // staging room on reload, but only after the current tuple and the legacy original hand-off are verified.
      for (const d of drafts.values()) retirePast(d);
      try { persistIndex(); } catch (error) { onStorageError(error, { kind: 'main draft index', key: INDEX }); }
      return api.active();
    }

    const api = {
      PALETTE, MAX, label, words,
      list: () => order.map(id => drafts.get(id)).filter(Boolean),
      get: id => drafts.get(id) || null,
      active: () => drafts.get(active) || null,
      activeId: () => active,
      colorOf: id => { const d = drafts.get(id); return d ? PALETTE[d.color][1] : null; },
      nameOf: id => { const d = drafts.get(id); return d ? PALETTE[d.color][0] : 'draft'; },
      live: id => live.get(id) || null,
      hold, unhold, heldIds: () => new Set(spokenFor),
      deleted: () => deleted,
      onChange(fn) { listeners.add(fn); return () => listeners.delete(fn); },
      load,
      // The box's text into a draft (the active one, as the page's input arrives; or another, when its Refine applies).
      // An edit ends a finished-Refine or stopped mark: the chip then shows the plain draft again.
      setText(id, text) {
        const d = drafts.get(id); if (!d) return null;
        if (d.text === text) return d;
        d.text = text; d.rev++;
        if (d.mark === 'refined' || d.mark === 'failed') { d.mark = null; d.note = ''; }
        if (live.get(id)?.mark === 'sending') live.delete(id);  // edited after Send: its receipt can no longer clear it
        persist(d); changed('text');
        return d;
      },
      // One verified write of the complete current + original + parked tuple. Refine apply, park and Undo use this
      // rather than setText then setAlt. A failed write leaves the previous durable tuple and keeps the new one here.
      transition(id, patch = {}) {
        const d = drafts.get(id); if (!d) return null;
        if (Object.hasOwn(patch, 'text') && patch.text !== d.text) {
          d.text = patch.text; d.rev++;
          if (d.mark === 'refined' || d.mark === 'failed') { d.mark = null; d.note = ''; }
          if (live.get(id)?.mark === 'sending') live.delete(id);
        }
        if (Object.hasOwn(patch, 'alt')) d.alt = patch.alt && typeof patch.alt.text === 'string' ? { text: patch.alt.text, kind: patch.alt.kind === 'refined' ? 'refined' : 'original', at: now() } : null;
        persist(d); changed('text');
        return d;
      },
      witnessOf(id) {
        const d = drafts.get(id);
        return d?.witness ? { key: d.witness.key, value: d.witness.value } : null;
      },
      switchTo(id) {
        if (!drafts.has(id) || id === active || live.get(id)?.mark === 'sent') return false;
        active = id; sweep(active); persistIndex(); changed('switch');
        return true;
      },
      // ＋: the empty draft (this one if it is empty, else an existing empty one, else a new one in the first free colour).
      openEmpty() {
        const here = drafts.get(active);
        if (empty(here)) return here;
        const blank = api.list().find(empty) || make('');
        active = blank.id; sweep(active); persistIndex(); changed('switch');
        return blank;
      },
      canAdd: () => freeColor() >= 0 || api.list().some(empty),
      // A restored text (↩ last sent, ↩ originals) becomes a draft of its own and takes the box: it never overwrites one.
      add(text) {
        const blank = api.list().find(empty);
        const d = blank || make(String(text));
        if (blank) { d.text = String(text); d.rev++; persist(d); }
        active = d.id; sweep(active); persistIndex(); changed('switch');
        return d;
      },
      // A text that goes straight to Send (the reply view's message): a draft of its own that leaves the box as it is. A stopped
      // Send leaves it on its chip with its text, as any draft.
      stage(text, alt) {
        const d = make(String(text), freeColor(), alt);
        persistIndex(); changed('paint');
        return d;
      },
      mark(id, mark, note = '') {
        const d = drafts.get(id); if (!d) return;
        if (mark === 'sending' || mark === 'sent') { live.set(id, { mark, note }); changed('mark'); return; }
        live.delete(id);
        const next = MARKS.has(mark) ? mark : null;
        if (d.mark === next && d.note === note) { changed('mark'); return; }
        d.mark = next; d.note = next ? note : '';
        try { persist(d); } catch (_) { /* a mark is display only; the text is already stored */ }
        changed('mark');
      },
      clearLive(id) { if (live.delete(id)) changed('mark'); },
      // One alternate version per draft: 'original' = its text before the last applied Refine (Undo Refine); 'refined' =
      // a Refine result that arrived after the draft was edited (Use Refine result). Both versions stay when swapped.
      setAlt(id, text, kind) {
        const d = drafts.get(id); if (!d) return;
        d.alt = typeof text === 'string' ? { text, kind: kind === 'refined' ? 'refined' : 'original', at: now() } : null;
        persist(d); changed('alt');
      },
      swapAlt(id) {
        const d = drafts.get(id); if (!d?.alt) return null;
        const current = d.text, alt = d.alt;
        d.text = alt.text; d.rev++; d.alt = { text: current, kind: alt.kind === 'original' ? 'refined' : 'original', at: now() };
        d.mark = null; d.note = '';
        persist(d); changed('text');
        return d;
      },
      // A deliberate delete keeps the text and its alternate in one slot (Restore deleted). The active draft gives the box to the
      // empty draft, never to another draft holding text. The displayed version's own line, including one another tab
      // wrote and any source line this draft adopted, goes only after those originals and parked words have reached
      // the caller's holder. No release, and no older line, keeps today's single-version delete. A holder that does
      // not stick keeps every version.
      remove(id, { keep = true, release } = {}) {
        const d = drafts.get(id); if (!d) return null;
        const line = settlementLine(d, id, true);
        // A failed publish can leave the facade's old witness while this owner holds a newer unverified tuple.
        // End those identities too, before making the empty draft can publish and flush their protected words.
        const memory = edits().read({ includeResolved: true, targetKind: 'main', key: id }).filter(entry =>
          entry.record.owner === ownerId() && !entry.witness && entry.outcome === 'memoryOnly');
        const older = line.filter(entry => !d.witness || entry.witness.key !== d.witness.key);
        let settleMemory = false;
        if (unreadableVersion()) throw new Error('browser storage would not delete the draft');
        if (older.length || memory.length) {
          const words = [...line, ...memory].flatMap(entry => protectedWords(entry.record));
          // A verified holder is required before an older original goes. No holder offered: leave those versions
          // stored (today's single-version delete still removes the current one). A holder that does not stick
          // keeps every version.
          const held = !words.length || handOff(words, release);
          if (words.length && typeof release === 'function' && !held) throw new Error('browser storage would not delete the draft');
          settleMemory = held && (typeof release === 'function' || !words.length);
          if (settleMemory) {
            for (const entry of older) {
              const gone = edits().clear(entry.record.id, entry.witness, { released: true }) || removeExact(entry.witness);
              if (!gone && !positivelyGone(entry.witness.key, entry.witness.value)) throw new Error('browser storage would not delete the draft');
            }
          }
        }
        if (d.witness) {
          const gone = d.owner === ownerId() && d.recordId
            ? (edits().clear(d.recordId, d.witness, { released: true }) || removeExact(d.witness))
            : removeExact(d.witness);
          if (!gone && !positivelyGone(d.witness.key, d.witness.value)) throw new Error('browser storage would not delete the draft');
        } else if (!removeLegacy(id)) throw new Error('browser storage would not delete the draft');
        // Keep the owner alive if the displayed physical version could not be removed.
        if (settleMemory) for (const entry of memory) {
          if (!edits().clear(entry.record.id, null, { released: true }) && edits().read(entry.record.id))
            throw new Error('browser storage would not delete the draft');
        }
        drafts.delete(id); live.delete(id); order = order.filter(x => x !== id);
        if (keep && (d.text.trim() || d.alt)) deleted = { text: d.text, alt: d.alt, color: d.color, at: now() };
        if (active === id) { active = null; const blank = api.list().find(empty) || make(''); active = blank.id; }
        persistIndex(); changed('remove');
        return d;
      },
      // Another strip chip's delete (reply.js: a ↩ reply) keeps its words in this same one slot, so Restore deleted draft brings
      // back whatever was deleted last, whatever its kind. text: its words (the menu's label, and a draft if no module takes it
      // back); name: how the menu names it; payload: its module's own record. Verified before the caller removes anything:
      // a slot that does not stick throws and the old slot stays.
      keepDeleted({ kind, name = '', text = '', payload = null } = {}) {
        if (typeof kind !== 'string' || !kind) throw new Error('a deleted entry needs its kind');
        const was = deleted;
        deleted = { text: String(text || ''), alt: null, color: was?.color ?? 0, at: now(), kind, name: String(name || ''), payload };
        try { persistIndex(); } catch (e) { deleted = was; throw e; }
        changed('remove');
        return true;
      },
      restorer(kind, fn) { if (typeof fn === 'function') restorers.set(kind, fn); else restorers.delete(kind); },
      // Back in its own colour where no other draft holds it (the empty draft gives its colour up and becomes it). Another chip's
      // entry goes back to its module (answers { kind }); one that refuses keeps the slot and throws; with no module here to take
      // it, its words become a draft as a draft's would.
      restoreDeleted() {
        if (!deleted) return null;
        if (deleted.kind) {
          const gone = deleted, fn = restorers.get(gone.kind);
          if (fn) {
            if (fn(gone.payload) !== true) throw new Error('the deleted ' + (gone.name || gone.kind) + ' could not be restored here');
            // It is back. A slot write that fails now leaves the entry for a second Restore, which its module takes as the same words.
            deleted = null; try { persistIndex(); } catch (_) { /* cleared with the next index write */ } changed('restore');
            return { kind: gone.kind };
          }
          if (!gone.text.trim()) { deleted = null; persistIndex(); changed('restore'); return null; }
          deleted = { text: gone.text, alt: null, color: gone.color, at: gone.at };
        }
        const blank = api.list().find(empty);
        const others = new Set([...drafts.values()].filter(d => d !== blank && live.get(d.id)?.mark !== 'sent').map(d => d.color));
        const color = !others.has(deleted.color) ? deleted.color : blank ? blank.color : freeColor();
        const alt = typeof deleted.alt?.text === 'string' ? deleted.alt : null;
        let d;
        if (blank) { blank.text = deleted.text; blank.alt = alt; blank.color = color; blank.rev++; persist(blank); d = blank; }
        else d = make(deleted.text, color, alt);
        deleted = null; active = d.id; sweep(active); persistIndex(); changed('switch');
        return d;
      },
      // A Send's exact receipt. The witness, not this tab's identity, names the version. Unchanged: that version and
      // its own past go, by the record's key even when the chip's id differs, and so does a source line this draft
      // adopted, but only after every original and parked word on those lines has reached the caller's holder, once.
      // A newer own version whose words differ means the draft changed: only the acknowledged version goes, and
      // the chip stays. Independently written words are not in the line. If the hand-off fails, a read is unknown, or
      // a version holding the acknowledged words remains, nothing is described as cleared. The chip shows ✓ briefly
      // when the line does clear; the box, if it showed that draft, moves to the empty draft. The optional probe
      // (Leg 9) names which failure kept the words — 'changed'/'witness' (a changed or foreign draft) or
      // 'hand-off'/'read'/'removal'/'retained' (a cleanup failure on unchanged delivered words) — without changing
      // the boolean contract for callers that pass none (app.js).
      sent(id, rev, text, witness, probe) {
        const failed = kind => { if (probe) probe.failure = kind; return false; };
        const d = drafts.get(id);
        if (!d) return false;
        const ack = witness && typeof witness.key === 'string' && typeof witness.value === 'string' ? witness : null;
        if (ack) {
          let parsed;
          try { parsed = JSON.parse(ack.value); } catch (_) { return failed('witness'); }
          if (!parsed || parsed.text !== text) return failed('witness');
          const namesDraft = parsed.key === id || parsed.id === d.recordId ||
            (d.adoptedFrom && parsed.id === d.adoptedFrom.id) || (d.witness && ack.key === d.witness.key);
          if (!namesDraft) return failed('witness');
          const ackWitness = { key: ack.key, value: ack.value };
          const changed = () => d.text !== text;
          const refuseIfStillThere = () => {
            const seen = readKnown(ack.key);
            return !seen.ok || seen.value === ack.value;
          };
          // The draft no longer stands on the acknowledged words. Remove only that version, after its own hand-off,
          // and leave the chip. A failed hand-off removes nothing.
          if (changed()) {
            if (probe) probe.failure = 'changed';
            if (!handOff(protectedWords(parsed), ack.release)) return false;
            if (!clearVersion(parsed.id, parsed.owner, ackWitness) && refuseIfStillThere()) return false;
            return false;
          }
          const own = parsed.owner === ownerId();
          const line = own ? ownLine(id) : acknowledgedPast(id, parsed);
          // A stored own version newer than the acknowledged one, with different words, is a change: keep those words.
          if (own && line.some(entry => entry.witness && entry.witness.key !== ack.key && entry.record.text !== text &&
              ((entry.record.id === parsed.id && entry.record.rev > parsed.rev) || entry.record.at > parsed.at))) {
            if (probe) probe.failure = 'changed';
            if (!handOff(protectedWords(parsed), ack.release)) return false;
            if (changed()) return false;
            if (!clearVersion(parsed.id, parsed.owner, ackWitness) && refuseIfStillThere()) return false;
            return false;
          }
          // The adopted source line rides this same clear. A later different write on that record is not in it.
          const settlement = line.slice();
          const seenKeys = new Set(settlement.map(entry => entry.witness && entry.witness.key));
          for (const entry of sourceVersions(rememberedLines(d, parsed))) {
            if (!entry.witness || seenKeys.has(entry.witness.key)) continue;
            seenKeys.add(entry.witness.key);
            settlement.push(entry);
          }
          const words = [...settlement.flatMap(entry => protectedWords(entry.record)), ...protectedWords(parsed)];
          if (!handOff(words, ack.release)) return failed('hand-off');
          if (changed()) return false;
          if (unreadableVersion()) return failed('read');
          for (const entry of settlement) {
            if (changed()) break;
            const cleared = clearVersion(entry.record.id, entry.record.owner, entry.witness);
            if (!cleared && !positivelyGone(entry.witness.key, entry.witness.value)) return failed('removal');
          }
          if (!changed()) {
            const seen = readKnown(ack.key);
            if (!seen.ok) return failed('read');
            if (seen.value === ack.value && !clearVersion(parsed.id, parsed.owner, ackWitness)) return failed('removal');
          }
          // An edit that landed during the read is kept. So is any version that still holds the acknowledged words.
          if (changed()) return false;
          if (holdingAcknowledged(id, text)) return failed('retained');
          if (!own && acknowledgedPast(id, parsed).some(entry => entry.record.text === text &&
              !positivelyGone(entry.witness.key, entry.witness.value))) return failed('retained');
          if (sourceVersions(rememberedLines(d, parsed)).some(entry => !positivelyGone(entry.witness.key, entry.witness.value))) return failed('retained');
        } else {
          if (d.rev !== rev || d.text !== text) return failed('changed');
          const words = d.alt && typeof d.alt.text === 'string' && d.alt.text ? [d.alt.text] : [];
          if (words.length && witness && typeof witness.release === 'function' && witness.release(words) !== true) return failed('hand-off');
          if (words.length && witness && typeof witness.release === 'function') { /* handed off */ }
          else if (words.length && witness && Object.hasOwn(witness, 'release')) return failed('witness');
          if (d.witness && d.owner === ownerId() && d.recordId) {
            if (!edits().clear(d.recordId, d.witness, { released: true }) && !removeExact(d.witness)) return failed('removal');
          } else if (!d.witness) {
            const key = ITEM + id, raw = read(key);
            if (!raw) return false;
            let parsed; try { parsed = JSON.parse(raw); } catch (_) { return failed('read'); }
            if (!parsed || parsed.text !== text || parsed.rev !== rev) return failed('changed');
            try { storage.removeItem(key); } catch (_) { return failed('removal'); }
            if (storage.getItem(key) !== null) return failed('removal');
          } else return failed('witness');
        }
        live.set(id, { mark: 'sent', note: '' });
        if (active === id) { const blank = api.list().find(x => x.id !== id && empty(x)) || make(''); active = blank.id; }
        persistIndex(); changed('sent');
        later(() => { drafts.delete(id); live.delete(id); order = order.filter(x => x !== id); try { persistIndex(); } catch (_) {} changed('remove'); }, SENT_MS);
        return true;
      },
      // A durable draft another tab removed stays removed, even if an idle tab showed it. Only real local work
      // or a failed save keeps absent words; a persisted refining mark is not that work.
      sync(event) {
        if (event && event.key !== null && event.key !== INDEX && !event.key?.startsWith(ITEM)) return false;
        const keepActive = active, mine = drafts.get(active) ? { ...drafts.get(active) } : null, ghosts = [...live];
        const working = api.list().filter(d => isRefining(d.id) || spokenFor.has(d.id) || d.memoryOnly || live.get(d.id)?.mark === 'sending');
        load('', { write: false });
        for (const d of working) {
          const absent = !drafts.has(d.id);
          if (absent) order.push(d.id);
          drafts.set(d.id, d);
          if (absent) { try { persist(d); } catch (_) {} }
        }
        // A still-stored active version keeps its own words through a concurrent edit, without publishing.
        if (mine?.witness && drafts.has(keepActive) && drafts.get(keepActive).text !== mine.text &&
          read(mine.witness.key) === mine.witness.value) drafts.set(keepActive, mine);
        if (drafts.has(keepActive)) active = keepActive;
        if (!drafts.has(active)) { const d = api.list().find(empty) || make('', freeColor(), null, true); active = d.id; }
        for (const [id, mark] of ghosts) if (drafts.has(id) || mark.mark === 'sent') live.set(id, mark);
        changed('sync');
        return true;
      },
    };
    return api;
  }

  // The strips mounted on this page, by row: a module that keeps chips in a strip (reply.js's ↩ replies) finds it here.
  const strips = new WeakMap();
  // How a menu names the last deleted entry: a draft by its colour, another chip's entry by the name its module gave it.
  const deletedName = gone => gone.name || PALETTE[gone.color]?.[0] || 'draft';
  const preview = text => { const t = String(text || '').trim(); return t ? t.slice(0, 160) + (t.length > 160 ? '…' : '') : ''; };

  // @beacon[
  //   id=opc-pane@mountDraftRow,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The chip row above a page's text box: one colour chip per draft (its first words, a pulse while it refines, ✨ refined, → sending, ✓ sent, ! stopped), the active chip lit, then ＋, then the chips another module keeps in this strip (others: reply.js's ↩ replies). Every chip is the same pill (makePill): a pick button and a ✕, reused by key so a repaint never moves one under a finger, with one press rule (wireChip): a tap, or a 480 ms still press or a right-click that opens the strip's one menu below the whole strip, whose opening press cannot activate an item on lift. The ✕ sits where a tap meant for the pill can land, so on a pill holding words it asks first (confirm, naming the pill; Dan 2026-12-03); the menu's Delete and the labelled button stay one step. The row scrolls the active pill into view only when the box moves to another pill, never on another repaint. A draft's menu has Undo or Use Refine result, Copy, Delete draft and Restore deleted draft; another chip's has Open, Delete and Restore deleted draft. Draft deletes use the page callback and stay disabled on a Send awaiting its receipt; another chip's tap and Delete are its module's own. The phone also has labelled Delete draft and Restore deleted draft buttons outside the sideways scroller; that Delete acts on the current draft (its border in that draft's colour, its accessible name saying which), not the last chip scrolled into view. strip(row) finds the mounted strip.,
  // ]
  function mount(row, store, { pick, add, act, menuAfter = row, activeActions = false, doc = row.ownerDocument,
    confirm = text => { const w = doc.defaultView; return typeof w?.confirm === 'function' ? w.confirm(text) : true; } }) {
    const chips = new Map(), others = new Map();  // draft id -> its pill; kind:id -> another module's pill and the item it shows
    let menu = null, openingPress = false, otherItems = [], shownActive;
    const plus = doc.createElement('button');
    plus.type = 'button'; plus.className = 'dr-add'; plus.textContent = '＋';
    plus.title = ADD_TIP;
    plus.setAttribute('aria-label', 'New draft');
    plus.addEventListener('click', () => { closeMenu(); add(); });
    row.append(plus);
    let activeDelete, restore;
    if (activeActions) {
      const bar = doc.createElement('div'); bar.className = 'dr-actions';
      activeDelete = doc.createElement('button'); activeDelete.type = 'button';
      activeDelete.className = 'dr-active-delete'; activeDelete.textContent = 'Delete draft';
      activeDelete.addEventListener('click', event => { if (!fromOpeningPress(event)) deleteDraft(store.activeId()); });
      restore = doc.createElement('button'); restore.type = 'button';
      restore.className = 'dr-restore'; restore.textContent = 'Restore deleted draft';
      restore.addEventListener('click', event => {
        if (!fromOpeningPress(event)) { closeMenu(); act('restore', store.activeId()); }
      });
      bar.append(activeDelete, restore);
      menuAfter.after(bar);
    }

    function closeMenu() { if (menu) { menu.remove(); menu = null; } }
    function fromOpeningPress(event) { return openingPress && (event.detail > 0 || event.pointerType === 'touch'); }
    function canDelete(id) {
      const mark = store.live(id)?.mark;
      return mark !== 'sending' && mark !== 'sent';
    }
    function deleteDraft(id) {
      if (!store.get(id) || !canDelete(id)) return;
      closeMenu(); act('delete', id);
    }
    // The ✕ beside a pill (Dan, 2026-12-03: it sits where a tap meant for the pill lands): a pill holding words goes only
    // after a confirmation that names it; an empty pill has nothing to lose and goes at once. The menu's Delete and the
    // labelled Delete draft button are deliberate already and stay one step.
    function confirmed(name, words) {
      const text = String(words || '').trim();
      if (!text) return true;
      return confirm('Delete the ' + name + ' (' + store.words(text) + ' words)?\n\n“' + label(text) + '…”\n\nRestore deleted draft brings back the last one deleted.') === true;
    }
    function deleteFromX(id) {
      const d = store.get(id);
      if (!d || !canDelete(id)) return;
      closeMenu();
      if (confirmed(store.nameOf(id) + ' draft', d.text.trim() || d.alt?.text)) deleteDraft(id);
    }
    function removeOtherFromX(key) {
      const it = others.get(key)?.item; if (!it) return;
      closeMenu();
      if (confirmed('↩ ' + (String(it.deleteLabel || '').replace(/^Delete\s+/i, '') || 'pill'), it.preview || it.label)) it.remove();
    }
    // The strip's one menu: a head, then its items. In the flow right under the strip, never positioned over the page: the phone's
    // keyboard shell moves and scales what is fixed or absolute, and a menu in the flow is where the finger already is on every device.
    function openShell(key, color, headText, metaText, fromHold) {
      closeMenu();
      openingPress = fromHold;
      menu = doc.createElement('div'); menu.className = 'dr-menu'; menu.dataset.id = key; menu.setAttribute('role', 'menu');
      if (color) menu.style.setProperty('--dr', color);
      const head = doc.createElement('div'); head.className = 'dr-menu-head'; head.textContent = headText;
      const meta = doc.createElement('small'); meta.textContent = metaText;
      head.append(meta); menu.append(head);
      return (text, fn, cls = '') => {
        const b = doc.createElement('button'); b.type = 'button'; b.setAttribute('role', 'menuitem'); b.textContent = text; if (cls) b.className = cls;
        b.addEventListener('click', event => {
          event.stopPropagation();
          // On the phone the new menu can move under the finger when the composer grows.
          // The click from that hold belongs to the chip, not to the item now under it.
          if (fromOpeningPress(event)) return;
          fn();
        }); menu.append(b); return b;
      };
    }
    // Every menu ends the same way: the last deleted entry, whatever its kind, then Close.
    function finishMenu(item, id) {
      const gone = store.deleted();
      if (gone) item('Restore deleted draft (' + deletedName(gone) + ' · ' + label(gone.text).slice(0, 24) + ')', () => { closeMenu(); act('restore', id); });
      item('Close', () => closeMenu());
      menuAfter.after(menu);
    }
    function openMenu(id, fromHold = false) {
      const d = store.get(id); if (!d) return;
      const item = openShell(id, store.colorOf(id), preview(d.text) || 'Empty draft',
        store.nameOf(id) + ' · ' + store.words(d.text) + ' words' + (d.note ? ' · ' + d.note : ''), fromHold);
      if (d.alt) item(d.alt.kind === 'original' ? '↶ Undo Refine (the text before it)' : '✨ Use Refine result (finished after you edited)', () => { closeMenu(); act('swap', id); });
      if (d.text.trim()) item('Copy text', () => { closeMenu(); act('copy', id); });
      item('Delete draft', () => deleteDraft(id), 'dr-danger').disabled = !canDelete(id);
      finishMenu(item, id);
    }
    // Another module's chip: its own Open and Delete, then the strip's Restore and Close, in its pill's colour.
    function openOther(key, fromHold = false) {
      const o = others.get(key); if (!o) return;
      const it = o.item, color = doc.defaultView?.getComputedStyle?.(o.pill).getPropertyValue('--dr').trim() || '';
      const item = openShell(key, color, preview(it.preview) || it.label, it.meta || '', fromHold);
      item(it.openLabel || 'Open', () => { closeMenu(); it.open(); });
      item(it.deleteLabel || 'Delete', () => { closeMenu(); it.remove(); }, 'dr-danger');
      finishMenu(item, store.activeId());
    }
    doc.addEventListener('pointerdown', event => {
      openingPress = false;
      if (menu && !menu.contains(event.target) && !event.target.closest?.('.dr-pill')) closeMenu();
    }, true);
    doc.addEventListener('keydown', event => { if (event.key === 'Escape' && menu) { closeMenu(); event.stopPropagation(); } }, true);

    // One press rule for every chip in the strip: a tap, or a still press of HOLD_MS (a right-click on the desktop) for its menu.
    function wireChip(chip, tap, hold) {
      let press = null, swallow = false;
      chip.addEventListener('pointerdown', event => {
        if (!event.isPrimary || event.button > 0) return;
        swallow = false;  // iOS may send no click after a long press: never let that swallow this new tap
        clearTimeout(press?.timer);
        press = { x: event.clientX, y: event.clientY, timer: setTimeout(() => { press = null; swallow = true; hold(true); }, HOLD_MS) };
      });
      const cancel = () => { if (press) { clearTimeout(press.timer); press = null; } };
      chip.addEventListener('pointermove', event => { if (press && Math.hypot(event.clientX - press.x, event.clientY - press.y) > HOLD_SLOP) cancel(); });
      for (const kind of ['pointerup', 'pointercancel', 'pointerleave']) chip.addEventListener(kind, cancel);
      chip.addEventListener('contextmenu', event => {
        event.preventDefault();
        const fromHold = event.pointerType === 'touch' || !!press;
        cancel(); swallow = true; hold(fromHold);
      });
      chip.addEventListener('click', event => {
        const heldClick = swallow && event.detail > 0;
        swallow = false;
        if (heldClick) { event.preventDefault(); return; }
        closeMenu(); tap();
      });
    }
    // One pill for every chip in the strip: its pick button (label and mark) and the ✕ beside it.
    function makePill(tap, hold, remove) {
      const pill = doc.createElement('span'); pill.className = 'dr-pill';
      const chip = doc.createElement('button'); chip.type = 'button'; chip.className = 'dr-chip dr-pick';
      const text = doc.createElement('span'); text.className = 'dr-label';
      const mark = doc.createElement('span'); mark.className = 'dr-mark'; mark.setAttribute('aria-hidden', 'true');
      const del = doc.createElement('button'); del.type = 'button'; del.className = 'dr-delete'; del.textContent = '✕';
      del.addEventListener('click', remove);
      chip.append(text, mark); wireChip(chip, tap, hold); pill.append(chip, del);
      return { pill, chip, text, mark, del };
    }
    // Another module's chips in this strip, after ＋ (reply.js's ↩ replies): items [{ id, label, mark, state, title, preview, meta,
    // chipClass, openLabel, deleteLabel, deleteTitle, open(), remove() }]; a kind's list replaces that module's previous one.
    function setOthers(kind, items) {
      otherItems = [...otherItems.filter(it => it.kind !== kind), ...(items || []).map(it => ({ ...it, kind }))];
      paint();
    }
    function badge(mark) { return { refining: '⟳', refined: '✨', failed: '!', sending: '→', sent: '✓' }[mark] || ''; }
    function paint() {
      const list = store.list(), ids = new Set(list.map(d => d.id)), wanted = new Map(otherItems.map(it => [it.kind + ':' + it.id, it]));
      if (menu) {
        const open = menu.dataset.id;
        if (wanted.has(open)) { /* another chip's menu stays while its chip does */ }
        else if (!ids.has(open)) closeMenu();
        else menu.querySelector('.dr-danger').disabled = !canDelete(open);
      }
      for (const [id, { pill }] of chips) if (!ids.has(id)) { pill.remove(); chips.delete(id); }
      for (const d of list) if (!chips.has(d.id)) {
        const parts = makePill(() => pick(d.id), fromHold => openMenu(d.id, fromHold), () => deleteFromX(d.id));
        parts.chip.dataset.id = d.id;
        chips.set(d.id, parts);
      }
      // Moved only when out of place: re-inserting a chip under a finger would cancel its press (and its click).
      let next = plus;
      for (const d of [...list].reverse()) { const { pill } = chips.get(d.id); if (pill.nextSibling !== next || pill.parentNode !== row) row.insertBefore(pill, next); next = pill; }
      for (const d of list) {
        const { pill, chip, text, mark: icon, del } = chips.get(d.id);
        const here = d.id === store.activeId(), mark = store.live(d.id)?.mark || d.mark || '';
        pill.style.setProperty('--dr', PALETTE[d.color][1]);
        chip.setAttribute('aria-pressed', String(here));
        chip.dataset.mark = mark;
        text.textContent = label(d.text);
        icon.textContent = badge(mark);
        const states = { refining: 'refining', refined: 'refined, not sent', failed: 'stopped', sending: 'sent, awaiting its receipt', sent: 'delivered' };
        const name = PALETTE[d.color][0] + ' draft';
        chip.title = name + (states[mark] ? ' · ' + states[mark] : '') + (d.note ? ' · ' + d.note : '') +
          (d.text.trim() ? '\n' + d.text.trim().slice(0, 200) : '') + '\nTap: show it · hold: its menu';
        chip.setAttribute('aria-label', name + ': ' + label(d.text) + (states[mark] ? ', ' + states[mark] : ''));
        del.disabled = !canDelete(d.id);
        del.hidden = mark === 'sent';
        del.setAttribute('aria-label', 'Delete ' + name + ': ' + label(d.text));
        del.title = del.disabled ? 'Send awaiting its receipt' : 'Delete ' + name;
      }
      // Another module's chips, after ＋: the same pills, in that module's order; their tap, ✕ and Delete are its own.
      for (const [key, o] of others) if (!wanted.has(key)) { o.pill.remove(); others.delete(key); }
      let after = plus;
      for (const [key, it] of wanted) {
        let o = others.get(key);
        if (!o) {
          o = makePill(() => others.get(key)?.item.open(), fromHold => openOther(key, fromHold), () => removeOtherFromX(key));
          others.set(key, o);
        }
        o.item = it;
        const cls = 'dr-chip dr-pick' + (it.chipClass ? ' ' + it.chipClass : '');
        if (o.chip.className !== cls) o.chip.className = cls;
        o.chip.dataset.mark = it.state || '';
        o.text.textContent = it.label;
        o.mark.textContent = it.mark || '';
        o.chip.title = (it.title || it.label) + '\nTap: open it · hold: its menu';
        o.chip.setAttribute('aria-label', String(it.title || it.label).split('\n')[0]);
        o.del.setAttribute('aria-label', (it.deleteLabel || 'Delete') + ': ' + it.label);
        o.del.title = it.deleteTitle || it.deleteLabel || 'Delete';
        if (o.pill.previousSibling !== after || o.pill.parentNode !== row) after.after(o.pill);
        after = o.pill;
      }
      plus.disabled = !store.canAdd();
      plus.title = plus.disabled ? 'All ' + MAX + ' draft colours are in use: send or delete a draft first' : ADD_TIP;
      const active = store.activeId();
      if (activeDelete) {
        // It deletes the draft in the box: its border wears that draft's colour, and its accessible name says which.
        activeDelete.setAttribute('aria-label', store.get(active) ? 'Delete the ' + store.nameOf(active) + ' draft, the one in the box' : 'Delete draft');
        activeDelete.disabled = !store.get(active) || !canDelete(active);
        activeDelete.title = activeDelete.disabled ? 'Send awaiting its receipt' : 'Delete the active ' + store.nameOf(active) + ' draft, the one in the box';
        activeDelete.style.setProperty('--dr', store.colorOf(active));
        restore.hidden = !store.deleted();
        restore.title = store.deleted() ? 'Bring back the last deleted (' + deletedName(store.deleted()) + ')' : '';
      }
      // The active pill comes into view when the box moves to it (a switch, ＋, a delete, Restore, a sent draft), never on a
      // repaint for anything else (a chunk landing in another pill, a mark, a hold): a pill never slides under a finger.
      const lit = chips.get(active)?.pill;
      if (lit && active !== shownActive) {
        shownActive = active;
        if (typeof lit.scrollIntoView === 'function' && row.scrollWidth > row.clientWidth) {
          const a = lit.offsetLeft, b = a + lit.offsetWidth;
          if (a < row.scrollLeft || b > row.scrollLeft + row.clientWidth) row.scrollLeft = Math.max(0, a - 24);
        }
      }
    }
    store.onChange(paint);
    paint();
    const strip = { paint, closeMenu, menuOpen: () => !!menu, others: setOthers, store };
    strips.set(row, strip);
    return strip;
  }

  root.opcDrafts = { create, mount, strip: row => strips.get(row) || null, PALETTE, label, words };
})(globalThis);
