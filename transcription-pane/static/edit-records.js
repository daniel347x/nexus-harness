/* C8 origin-local edit recovery. The existing draft prefix is the store: there is no index, lease or retry timer.
 * A physical version is written once. A verified successor can retire its own predecessors, never another tab's.
 * original and parked are full strings (null means absent); unique originals and unresolved results are protected,
 * including when no durable version has ever held them. Replacing that memory tuple keeps those words until a
 * verified recovery owner has them. Moving them into unverified current text, in this record or another, is not that transfer.
 * Total write failure is still not a promise that a reload can recover them.
 * A copy, restore or switch records on that edit's own tuple every version it took over: the version copied or
 * adopted, the window edit that adoption displaced, and the sets those versions already carried. The set names each
 * version by id, owner, revision and a digest of its exact stored bytes. It does not store those bytes. A deliberate
 * finish ends exactly that set and nothing outside it. A version whose stored bytes no longer match is not removed.
 * Ending evidence is written before removal, under the settling tab, never as another tab's next key. Opening never
 * settles. Absent the field, a record settles as before.
 * The editor owns UI/jobs; this module alone owns persisted note edits and their memory-only counterparts. */
(function (root) {
  'use strict';
  const uuid = () => root.crypto?.randomUUID?.() || Date.now().toString(36) + '-' + Math.random().toString(36).slice(2);
  const copy = value => value == null ? value : JSON.parse(JSON.stringify(value));
  const kinds = new Set(['main', 'note', 'replyInstruction', 'replyPill']);
  const alternate = value => value === null || typeof value === 'string';
  const words = record => [record.text, record.original, record.parked].filter(value => typeof value === 'string');
  const recoverable = record => record.text !== record.base || record.original !== null || record.parked != null;
  function valid(record) {
    return record && typeof record.id === 'string' && !!record.id && typeof record.owner === 'string' && !!record.owner &&
      kinds.has(record.targetKind) && typeof record.key === 'string' && alternate(record.base) && typeof record.text === 'string' &&
      alternate(record.original) && (record.parked === undefined || alternate(record.parked)) &&
      Number.isSafeInteger(record.rev) && record.rev >= 0 && Number.isFinite(record.at);
  }
  function rotr(value, bits) { return (value >>> bits) | (value << (32 - bits)); }
  // Identity of one exact stored string: 128 bits of SHA-256, base64url, no padding. A different string does not match.
  function byteIdentity(text) {
    const K = new Uint32Array([
      0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
      0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
      0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
      0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
      0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
      0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
      0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
      0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
    ]);
    const bytes = new TextEncoder().encode(String(text));
    const bitLen = bytes.length * 8;
    const padded = new Uint8Array(((bytes.length + 9 + 63) >> 6) << 6);
    padded.set(bytes);
    padded[bytes.length] = 0x80;
    const view = new DataView(padded.buffer);
    view.setUint32(padded.length - 8, Math.floor(bitLen / 0x100000000));
    view.setUint32(padded.length - 4, bitLen >>> 0);
    const h = new Uint32Array([0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19]);
    const w = new Uint32Array(64);
    for (let i = 0; i < padded.length; i += 64) {
      for (let t = 0; t < 16; t++) w[t] = view.getUint32(i + t * 4);
      for (let t = 16; t < 64; t++) {
        const s0 = rotr(w[t - 15], 7) ^ rotr(w[t - 15], 18) ^ (w[t - 15] >>> 3);
        const s1 = rotr(w[t - 2], 17) ^ rotr(w[t - 2], 19) ^ (w[t - 2] >>> 10);
        w[t] = (w[t - 16] + s0 + w[t - 7] + s1) >>> 0;
      }
      let a = h[0], b = h[1], c = h[2], d = h[3], e = h[4], f = h[5], g = h[6], hh = h[7];
      for (let t = 0; t < 64; t++) {
        const s1 = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25);
        const ch = (e & f) ^ (~e & g);
        const t1 = (hh + s1 + ch + K[t] + w[t]) >>> 0;
        const s0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22);
        const maj = (a & b) ^ (a & c) ^ (b & c);
        const t2 = (s0 + maj) >>> 0;
        hh = g; g = f; f = e; e = (d + t1) >>> 0; d = c; c = b; b = a; a = (t1 + t2) >>> 0;
      }
      h[0] = (h[0] + a) >>> 0; h[1] = (h[1] + b) >>> 0; h[2] = (h[2] + c) >>> 0; h[3] = (h[3] + d) >>> 0;
      h[4] = (h[4] + e) >>> 0; h[5] = (h[5] + f) >>> 0; h[6] = (h[6] + g) >>> 0; h[7] = (h[7] + hh) >>> 0;
    }
    const out = new Uint8Array(16);
    const encoded = new DataView(out.buffer);
    for (let i = 0; i < 4; i++) encoded.setUint32(i * 4, h[i]);
    const alphabet = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_';
    let identity = '';
    for (let i = 0; i < 16; i += 3) {
      const n = (out[i] << 16) | ((out[i + 1] || 0) << 8) | (out[i + 2] || 0);
      identity += alphabet[(n >>> 18) & 63] + alphabet[(n >>> 12) & 63];
      if (i + 1 < 16) identity += alphabet[(n >>> 6) & 63];
      if (i + 2 < 16) identity += alphabet[n & 63];
    }
    return identity;
  }
  const baseMark = base => byteIdentity(base == null ? '\0' : 's' + base);

  // @beacon[
  //   id=opc-pane@automaticCandidates,
  //   slice_labels=opc-pane,opc-conversation,
  //   kind=ast,
  //   comment=Automatic current-draft rule shared by Edit Note and the owner tests: newest revision per id and owner, except an unresolved revision shadowed by a higher text-equals-base revision of that same id. It does not search by note key, text, age or liveness, and it does not remove anything.,
  // ]
  function automaticCandidates(entries) {
    if (!Array.isArray(entries)) return [];
    return entries.filter(entry => {
      const record = entry && entry.record;
      if (!record) return false;
      const newerSame = entries.some(other => other && other.record && other.record.id === record.id && other.record.owner === record.owner && other.record.rev > record.rev);
      const shadowed = record.text !== record.base && entries.some(other =>
        other && other.record && other.record.id === record.id && other.record.text === other.record.base && other.record.rev > record.rev);
      return !newerSame && !shadowed;
    });
  }
  // @beacon[
  //   id=opc-pane@createEditRecords,
  //   slice_labels=opc-pane,opc-conversation,
  //   kind=ast,
  //   comment=One injected C8 edit-record owner: immutable owner/revision keys in the existing prefix, verified full tuples, prefix discovery and legacy conversion, durable-copy-first restore and exact-witness clear. An optional legacy codec replaces note-shaped discovery for another family; omitted, notes convert as before and optional meta, keep, clear's released flag and restore's claim flag stay unused. claim installs that exact stored own version into this owner's live map without writing or removing, so a reload can edit it and an exact receipt still names it; omitted, restore is unchanged. A legacy draft's editId becomes the record id when that id is free, so a restored save keeps the same identity. A copy, restore or switch stores that edit's take-over set on its own tuple as identities only: each version's id, owner, revision and a digest of its exact stored bytes, plus the sets those versions already carried. It does not store another record's bytes. A deliberate finish ends exactly that set after the adopter's durable tuple with the recovered base is verified, or, when the captured source's exact text is the base this copy now stands on, after a durable tuple standing on that note or a resolved copy with no protected words. A captured source whose key is positively absent, on that same resolved copy with no protected words, is already done and is not reported as not kept locally; an unreadable store is not that absence, and a key that still exists is not removed. It writes text-equals-base evidence under the settling tab before any removal, never another tab's next physical key. A version whose stored bytes no longer match the digest is not removed. A base moved to any other note, or unsaved words that storage did not keep, does not finish the source. Records without the field settle as before. A newer or untaken version keeps its own key. Failed persistence keeps the complete memory record and the source. A never-durable original or parked string is retained until a verified recovery owner holds those exact words. Clear never treats an unavailable read as verified removal and never deletes an arbitrary foreign version. Only owning opportunities retry. Superseded bookkeeping retires across the prefix while unique originals, parked results and other owners remain protected.,
  // ]
  function create({ prefix = 'opc_note_draft_v1:', storage = () => root.localStorage, now = () => Date.now(), tabId = uuid(), random = uuid,
    referenced = () => false, legacy = null } = {}) {
    const live = new Map(), conversions = new Map();
    const owner = String(tabId);
    const component = value => encodeURIComponent(value).replace(/~/g, '%7E');
    const physical = record => prefix + component(record.id) + '~' + component(record.owner) + '~' + record.rev;
    const store = () => typeof storage === 'function' ? storage() : storage;
    const get = key => { try { return store()?.getItem(key) ?? null; } catch (_) { return null; } };
    const outcome = state => ({ outcome: state.kept ? 'kept' : recoverable(state.record) ? 'memoryOnly' : 'unchanged', record: copy(state.record), witness: copy(state.witness) });
    const sameWitness = (a, b) => !!a && !!b && a.key === b.key && a.value === b.value;
    function keys() {
      try { const s = store(), found = []; for (let i = 0; i < s.length; i++) { const key = s.key(i); if (key?.startsWith(prefix)) found.push(key); } return found; }
      catch (_) { return []; }
    }
    function stored() {
      const found = [];
      for (const key of keys()) {
        const value = get(key);
        try {
          const record = JSON.parse(value);
          if (valid(record) && physical(record) === key) found.push({ record, witness: { key, value } });
        } catch (_) { /* Unrecognized bytes are never a cleanup candidate. */ }
      }
      return found;
    }
    // The comparison refuses a damaged witness, not a concurrent write. New protocol writers never reuse this key;
    // anything written between getItem and removeItem has its own key. Legacy bytes have the documented old-tab window.
    function remove(witness) {
      if (!witness) return false;
      try {
        const s = store();
        if (s.getItem(witness.key) !== witness.value) return false;
        s.removeItem(witness.key);
        return s.getItem(witness.key) === null;
      } catch (_) { return false; }
    }
    function retire() {
      const groups = new Map();
      for (const entry of stored()) {
        if (entry.record.owner !== owner) continue;
        if (!groups.has(entry.record.id)) groups.set(entry.record.id, []);
        groups.get(entry.record.id).push(entry);
      }
      // Only a surviving newer protected field may release an earlier full original. Current text does not: the next
      // finish can replace it. A resolved entry removed in this sweep cannot release the last original alongside it.
      for (const entries of groups.values()) {
        entries.sort((a, b) => b.record.rev - a.record.rev);
        const retained = new Set();
        let newer = false;
        for (const entry of entries) {
          const r = entry.record, protectedWords = [r.original, r.parked].filter(text => text != null);
          const eligible = !recoverable(r) || (newer && protectedWords.every(text => retained.has(text)));
          if (eligible && !referenced(entry) && remove(entry.witness)) { newer = true; continue; }
          // Current text does not release an older original or parked word. Save or Cancel can replace that text,
          // and a sole original would then be gone. Only a surviving protected field is a lasting holder.
          for (const text of [r.original, r.parked]) if (text != null) retained.add(text);
          newer = true;
        }
      }
    }
    function publish(state) {
      // Even a failed read-back may have stored the complete tuple. Never retry by rewriting that physical version.
      const record = { ...state.record, owner, rev: state.record.rev + 1, at: now() };
      state.record = record; state.kept = false; state.witness = null;
      const witness = { key: physical(record), value: JSON.stringify(record) };
      if (!record.key) return outcome(state); // A keyless editor has no stable recovery target.
      try {
        store().setItem(witness.key, witness.value);
        if (store().getItem(witness.key) !== witness.value) return outcome(state);
      } catch (_) { return outcome(state); }
      state.kept = true; state.witness = witness;
      flushProtected(record.id);
      retire();
      if (!recoverable(record) && get(witness.key) === null) { state.kept = false; state.witness = null; }
      return outcome(state);
    }
    function fresh(fields) {
      const taken = candidate => !candidate || live.has(candidate) || keys().some(key => key.startsWith(prefix + component(candidate) + '~'));
      let id = fields.id == null ? '' : String(fields.id);
      if (taken(id)) {
        do { id = String(random()); } while (taken(id));
      }
      const record = { id, owner, targetKind: fields.targetKind || 'note', key: String(fields.key ?? ''), base: fields.base ?? null,
        text: String(fields.text ?? fields.base ?? ''), original: fields.original ?? null, parked: fields.parked ?? null, rev: 0, at: now() };
      if (fields.meta && typeof fields.meta === 'object') record.meta = copy(fields.meta);
      const carried = storedSet(fields);
      if (carried) record.takenOver = carried;
      const state = { record, kept: false, witness: null };
      live.set(id, state);
      return state;
    }
    // The note family's legacy {text,base,at} shape. A supplied legacy codec replaces this for another family
    // (drafts, Reply). Omitted, notes convert exactly as before and no other family's keys are visited:
    // discovery only enumerates this prefix.
    function noteLegacy(key, value, parsed) {
      if (!parsed || typeof parsed.text !== 'string' || Object.hasOwn(parsed, 'owner')) return null;
      return { targetKind: 'note', key: key.slice(prefix.length), text: parsed.text,
        base: typeof parsed.base === 'string' ? parsed.base : null, original: typeof parsed.original === 'string' ? parsed.original : null,
        parked: typeof parsed.parked === 'string' ? parsed.parked : null,
        id: parsed.editId == null ? null : String(parsed.editId) };
    }
    // Read the legacy family before publishing any new edit. Conversion and the old-key removal are
    // separate: only a durable full copy plus the exact legacy bytes permits removal. A failing conversion stays in memory.
    function discover() {
      for (const key of keys()) {
        const value = get(key);
        let parsed;
        try { parsed = JSON.parse(value); } catch (_) { continue; }
        if (valid(parsed) && physical(parsed) === key) continue;
        if (!legacy && value === 'null') { remove({ key, value }); continue; } // The retired note editor's empty bookkeeping slot. Another family may keep those bytes.
        const fields = legacy ? legacy(key, value, parsed) : noteLegacy(key, value, parsed);
        if (!fields) continue;
        let conversion = conversions.get(key);
        if (!conversion || conversion.value !== value) {
          conversion = { value, state: fresh(fields) };
          conversions.set(key, conversion);
        }
        const state = conversion.state;
        if (!state.kept || get(state.witness?.key) !== state.witness?.value) publish(state);
        if (state.kept) remove({ key, value });
      }
      retire();
    }
    function read(selector = {}) {
      if (typeof selector === 'string') {
        const state = live.get(selector);
        return state ? outcome(state) : null;
      }
      discover();
      const found = stored().map(entry => ({ outcome: 'kept', ...entry }));
      for (const state of live.values()) {
        if (!recoverable(state.record)) continue;
        if (state.kept) {
          let value;
          try {
            value = store().getItem(state.witness.key);
            if (value === null) continue; // A positively observed removal, not a storage read failure.
          } catch (_) { value = undefined; }
          if (value !== state.witness.value) { state.kept = false; state.witness = null; }
        }
        const i = found.findIndex(entry => entry.record.id === state.record.id && entry.record.owner === owner && entry.record.rev === state.record.rev);
        if (i >= 0) found[i] = outcome(state); else found.push(outcome(state));
      }
      return found.filter(entry => (selector.includeResolved || recoverable(entry.record)) && (selector.key === undefined || entry.record.key === selector.key) &&
        (selector.targetKind === undefined || entry.record.targetKind === selector.targetKind))
        .sort((a, b) => b.record.at - a.record.at || b.record.rev - a.record.rev || a.record.id.localeCompare(b.record.id));
    }
    function begin(fields = {}) {
      discover();
      const state = fresh(fields);
      return recoverable(state.record) || fields.keep ? publish(state) : { outcome: 'unchanged', record: copy(state.record), witness: null };
    }
    const protectedWords = record => [record.original, record.parked].filter(text => text != null);
    // Another living record holds these words only in a protected field, or as current text of a verified
    // recovery owner whose witness still matches. An unverified current copy is not that transfer: Undo or
    // Recovery can put the original there, and the next input can replace every such copy.
    function heldElsewhere(text, exceptId) {
      for (const state of live.values()) {
        if (state.record.id === exceptId) continue;
        const record = state.record;
        if (record.original === text || record.parked === text) return true;
        if (record.text !== text || !state.kept || !state.witness) continue;
        if (get(state.witness.key) === state.witness.value) return true;
      }
      return stored().some(entry => entry.record.id !== exceptId && words(entry.record).includes(text));
    }
    // A never-durable tuple is the only copy of its original and parked words. Snapshot it before replacement.
    // Neither this record's next current text nor another record's unverified current text is a verified owner.
    // Only the next protected fields, another record's protected fields, or a verified recovery owner already hold those words.
    // A later successful publish verifies that snapshot; until then read() still returns it from this page's memory.
    function retainUnverified(state, next) {
      if (state.kept || state.witness) return;
      const previous = state.record;
      const carried = [next.original, next.parked].filter(text => text != null);
      const missing = protectedWords(previous).filter(text => !carried.includes(text) && !heldElsewhere(text, previous.id));
      if (!missing.length) return;
      let id;
      do { id = String(random()); } while (live.has(id) || keys().some(key => key.startsWith(prefix + component(id) + '~')));
      live.set(id, { record: { ...previous, id }, kept: false, witness: null });
    }
    let flushing = false;
    function flushProtected(exceptId) {
      if (flushing) return;
      flushing = true;
      try {
        for (const other of [...live.values()]) {
          if (other.record.id === exceptId || other.kept) continue;
          if (!protectedWords(other.record).length) continue;
          publish(other);
        }
      } finally { flushing = false; }
    }
    function transition(id, patch = {}) {
      const state = live.get(id);
      if (!state) return null;
      const fields = {};
      for (const key of ['base', 'text', 'original', 'parked']) if (Object.hasOwn(patch, key)) fields[key] = patch[key];
      const next = { ...state.record, ...fields };
      if (Object.hasOwn(patch, 'meta')) {
        if (patch.meta && typeof patch.meta === 'object') next.meta = copy(patch.meta);
        else delete next.meta;
      }
      if (!valid(next)) throw new TypeError('Invalid edit record transition');
      const metaChanged = Object.hasOwn(patch, 'meta') && JSON.stringify(next.meta ?? null) !== JSON.stringify(state.record.meta ?? null);
      const changed = metaChanged || Object.keys(fields).some(key => fields[key] !== state.record[key]);
      if (!changed && ((state.kept && get(state.witness?.key) === state.witness?.value) || !recoverable(next))) {
        retire(); return { ...outcome(state), outcome: 'unchanged' };
      }
      retainUnverified(state, next);
      state.record = next;
      return publish(state);
    }
    // Older revisions of the copied source, named at copy time by a digest of their exact bytes. Not a later search
    // for a deletion target: settlement may only consult these named revisions, and it does not remove them.
    function capturedHistory(entry) {
      if (!entry?.witness || !valid(entry.record)) return [];
      return stored().filter(item => item.witness && item.record.id === entry.record.id && item.record.owner === entry.record.owner &&
        item.record.rev < entry.record.rev && item.witness.key !== entry.witness.key)
        .map(item => ({ key: item.witness.key, value: item.witness.value }));
    }
    // One new immutable revision. Never rewrites an existing key. The caller chooses an owner the source
    // publisher does not use: this writer must not target that tab's next id/owner/revision key.
    function writeSettledEvidence(record) {
      if (!valid(record)) return null;
      const witness = { key: physical(record), value: JSON.stringify(record) };
      const current = get(witness.key);
      if (current === witness.value) return witness;
      if (current !== null) return null;
      try {
        store().setItem(witness.key, witness.value);
        if (store().getItem(witness.key) !== witness.value) return null;
      } catch (_) { return null; }
      return witness;
    }
    // After the captured latest witness is gone, an older revision kept for a unique original would become the
    // newest of that source tab and the editor would offer its stale text. Write one revision of that same edit
    // id whose text equals its base and which carries those protected words, under this settling tab. The source
    // publisher allocates only its own next revision, so the two continuations cannot share a physical key, including
    // when the source publishes after this scan and during this write. A newer source revision already stored is
    // left untouched. The captured older keys stay byte-exact.
    function settleProtectedHistory(copied) {
      const history = Array.isArray(copied.history) ? copied.history : [];
      if (!history.length) return true;
      const same = stored().filter(item => item.record.id === copied.id && item.record.owner === copied.owner);
      if (same.some(item => item.record.rev > copied.rev)) return true;
      const pending = [];
      for (const witness of history) {
        if (get(witness.key) !== witness.value) continue;
        let record;
        try { record = JSON.parse(witness.value); } catch (_) { continue; }
        if (!valid(record) || record.id !== copied.id || record.owner !== copied.owner || record.rev >= copied.rev) continue;
        if (record.text === record.base) continue;
        pending.push(record);
      }
      if (!pending.length) return true;
      const carrier = pending.reduce((chosen, record) => {
        const protectedField = record.original != null || record.parked != null;
        const chosenProtected = chosen.original != null || chosen.parked != null;
        if (protectedField !== chosenProtected) return protectedField ? record : chosen;
        return record.rev >= chosen.rev ? record : chosen;
      });
      if (carrier.original == null && carrier.parked == null) return false;
      const base = typeof carrier.base === 'string' ? carrier.base : '';
      // Keep the captured history time so this marker sorts behind the finishing tab's own later settled edit.
      // A later Save then finishes that edit, not this marker, and the source tab's next key stays untouched.
      const witness = writeSettledEvidence({
        id: copied.id, owner, targetKind: carrier.targetKind, key: carrier.key,
        base, text: base, original: carrier.original, parked: carrier.parked ?? null,
        rev: copied.rev + 1, at: carrier.at,
      });
      return !!witness && get(witness.key) === witness.value;
    }
    // Absent, empty or damaged provenance is no set. Old records therefore settle exactly as before.
    // A witnessed version is [id, owner, rev, digest, history?]. history is [rev, digest] pairs of older revisions
    // of that same id. A version with no durable bytes is a small object; its words exist only here.
    function packMark(item) {
      if (Array.isArray(item) && typeof item[0] === 'string' && typeof item[1] === 'string' && Number.isSafeInteger(item[2])) return physical({ id: item[0], owner: item[1], rev: item[2] });
      if (item && typeof item.id === 'string' && typeof item.owner === 'string' && Number.isSafeInteger(item.rev)) return physical(item);
      return null;
    }
    function storedSet(fields) {
      const raw = fields && fields.takenOver;
      if (!raw || typeof raw.mark !== 'string' || raw.mark.length !== 22 || !Array.isArray(raw.versions) || !raw.versions.length) return null;
      const versions = [];
      for (const item of raw.versions) {
        if (Array.isArray(item)) {
          if (typeof item[0] !== 'string' || !item[0] || typeof item[1] !== 'string' || !item[1] || !Number.isSafeInteger(item[2]) || typeof item[3] !== 'string' || item[3].length !== 22) return null;
          const copy = [item[0], item[1], item[2], item[3]];
          if (item.length > 4) {
            if (!Array.isArray(item[4])) return null;
            const history = [];
            for (const part of item[4]) {
              if (!Array.isArray(part) || !Number.isSafeInteger(part[0]) || typeof part[1] !== 'string' || part[1].length !== 22) return null;
              history.push([part[0], part[1]]);
            }
            if (history.length) copy.push(history);
          }
          versions.push(copy);
        } else if (item && typeof item.id === 'string' && item.id && typeof item.owner === 'string' && item.owner && Number.isSafeInteger(item.rev) && !Array.isArray(item)) {
          const copy = { id: item.id, owner: item.owner, rev: item.rev };
          if (typeof item.key === 'string') copy.key = item.key;
          if (kinds.has(item.targetKind)) copy.targetKind = item.targetKind;
          if (item.base != null) copy.base = item.base;
          if (item.original != null) copy.original = item.original;
          if (item.parked != null) copy.parked = item.parked;
          versions.push(copy);
        } else return null;
      }
      return versions.length ? { mark: raw.mark, versions } : null;
    }
    function materialize(item) {
      if (Array.isArray(item)) {
        const id = item[0], ownerId = item[1], rev = item[2], digest = item[3];
        const key = physical({ id, owner: ownerId, rev });
        const current = get(key);
        const matched = current !== null && byteIdentity(current) === digest;
        let parsed = null;
        if (matched) { try { parsed = JSON.parse(current); if (!valid(parsed)) parsed = null; } catch (_) { parsed = null; } }
        const history = [];
        if (Array.isArray(item[4])) {
          for (const part of item[4]) {
            const olderKey = physical({ id, owner: ownerId, rev: part[0] });
            const older = get(olderKey);
            if (older !== null && byteIdentity(older) === part[1]) history.push({ key: olderKey, value: older });
          }
        }
        return {
          id, owner: ownerId, rev, key: parsed && typeof parsed.key === 'string' ? parsed.key : '',
          targetKind: parsed && kinds.has(parsed.targetKind) ? parsed.targetKind : 'note',
          base: parsed ? parsed.base ?? null : null, original: parsed ? parsed.original ?? null : null,
          parked: parsed ? parsed.parked ?? null : null, witness: { key, value: matched ? current : null },
          digest, matched, history,
        };
      }
      return {
        id: item.id, owner: item.owner, rev: item.rev, key: typeof item.key === 'string' ? item.key : '',
        targetKind: kinds.has(item.targetKind) ? item.targetKind : 'note',
        base: item.base ?? null, original: item.original ?? null, parked: item.parked ?? null,
        witness: null, digest: null, matched: false, history: [],
      };
    }
    function loadSet(record) {
      const stored = storedSet(record);
      if (!stored) return null;
      const versions = stored.versions.map(materialize);
      return versions.length ? { mark: stored.mark, versions } : null;
    }
    function historyMarks(entry) {
      const marks = [];
      for (const part of capturedHistory(entry)) {
        let record;
        try { record = JSON.parse(part.value); } catch (_) { continue; }
        if (!valid(record) || physical(record) !== part.key) continue;
        marks.push([record.rev, byteIdentity(part.value)]);
      }
      return marks;
    }
    function describePacked(entry) {
      if (!entry || !valid(entry.record)) return null;
      const record = entry.record;
      const witness = entry.witness && typeof entry.witness.key === 'string' && typeof entry.witness.value === 'string' ? entry.witness : null;
      if (!witness) {
        const item = { id: record.id, owner: record.owner, rev: record.rev };
        if (typeof record.key === 'string') item.key = record.key;
        if (kinds.has(record.targetKind)) item.targetKind = record.targetKind;
        if (record.base != null) item.base = record.base;
        if (record.original != null) item.original = record.original;
        if (record.parked != null) item.parked = record.parked;
        return item;
      }
      const packed = [record.id, record.owner, record.rev, byteIdentity(witness.value)];
      const history = historyMarks(entry);
      if (history.length) packed.push(history);
      return packed;
    }
    function nestedPacks(record) {
      const stored = storedSet(record);
      return stored ? stored.versions : [];
    }
    // Captured now, from the versions in hand. Not a later search by note key, text, age or liveness.
    // The stored set is the complete list of identities. Finish does not walk another record's set to discover more.
    function captureSet(entry, displaced) {
      const versions = [];
      const seen = new Set();
      const add = item => {
        const mark = packMark(item);
        if (!item || !mark || seen.has(mark)) return;
        seen.add(mark);
        versions.push(item);
      };
      add(describePacked(entry));
      for (const item of nestedPacks(entry && entry.record)) add(item);
      const same = displaced && valid(displaced.record) && entry && valid(entry.record) && displaced.record.id === entry.record.id &&
        displaced.record.owner === entry.record.owner && displaced.record.rev === entry.record.rev;
      if (displaced && valid(displaced.record) && !same) {
        add(describePacked(displaced));
        for (const item of nestedPacks(displaced.record)) add(item);
      }
      if (!versions.length || !entry || !valid(entry.record)) return null;
      return { mark: baseMark(entry.record.base ?? null), versions };
    }
    function outsideNewer(version, setKeys) {
      const newer = item => item && item.record && item.record.id === version.id && item.record.owner === version.owner &&
        item.record.rev > version.rev && !(item.witness && setKeys.has(item.witness.key));
      return stored().some(newer) || [...live.values()].some(state => newer({ record: state.record, witness: state.witness }));
    }
    function wordsHeld(version) {
      const needed = [version.original, version.parked].filter(text => text != null);
      return !needed.length || needed.every(text => heldElsewhere(text, version.id));
    }
    // A version we must not remove still has to stop being the automatic current. Evidence carries its protected words.
    // The revision stays under this settling tab and above every in-set revision, and it does not pass an outsider.
    function shadowVersion(version, set) {
      if (!version) return true;
      const ceiling = Math.max(version.rev, ...set.filter(item => item.id === version.id).map(item => item.rev));
      const outsider = stored().find(item => item.record.id === version.id && item.record.rev > version.rev &&
        !set.some(entry => entry.witness && entry.witness.key === item.witness.key));
      if (outsider && outsider.record.rev <= ceiling) return true;
      if (stored().some(item => item.record.id === version.id && item.record.text === item.record.base && item.record.rev > ceiling)) return true;
      const base = typeof version.base === 'string' ? version.base : '';
      const witness = writeSettledEvidence({
        id: version.id, owner, targetKind: version.targetKind || 'note', key: version.key || '',
        base, text: base, original: version.original, parked: version.parked ?? null,
        rev: ceiling + 1, at: now(),
      });
      return !!witness && get(witness.key) === witness.value;
    }
    // Automatic reopen copies without consuming. The new tuple names the version it took over, plus that version's
    // own set, by identity: it does not store their bytes. Explicit Restore adopts at once: complete copy first, then
    // only that source version, and keeps the displaced window edit in the set instead of forgetting it. A later
    // finish ends that set without searching.
    function restore(source, options = {}) {
      if (options.settleCopied) return settleCopied(typeof source === 'string' ? source : source?.record?.id);
      // Optional, family-scoped. Omitted, the copy-and-maybe-consume path below is unchanged (notes never pass it).
      // claim puts this exact stored version into the live map and writes nothing, so two documents that share an
      // owner do not republish each other, and a receipt captured before a reload still names the same key.
      if (options.claim) {
        const entry = typeof source === 'string' ? null : source;
        if (!valid(entry?.record) || entry.record.owner !== owner || !entry.witness) return null;
        const current = get(entry.witness.key);
        if (current === null || current !== entry.witness.value) return null;
        const existing = live.get(entry.record.id);
        if (existing && existing.record.rev > entry.record.rev) return outcome(existing);
        if (existing && existing.record.rev === entry.record.rev && (!existing.kept || get(existing.witness?.key) === existing.witness?.value)) return outcome(existing);
        const state = { record: copy(entry.record), kept: true, witness: { key: entry.witness.key, value: current } };
        live.set(entry.record.id, state);
        return outcome(state);
      }
      const consume = options.consume !== false;
      const entry = typeof source === 'string' ? read().find(e => e.record.id === source) : source;
      if (!valid(entry?.record)) return null;
      const state = live.get(entry.record.id);
      if (state && state.record.owner === owner && state.record.rev === entry.record.rev) return outcome(state);
      const takenOver = captureSet(entry, options.displaced);
      const result = begin({ ...entry.record, takenOver });
      if (consume && result && result.outcome === 'kept' && entry.witness) remove(entry.witness);
      return result;
    }
    // End exactly the set stored on this edit. Evidence is written before any removal. Failure keeps every source
    // and does not throw. A second finish does not rediscover a set: the field is cleared only after success.
    function settleCopied(id) {
      const state = live.get(id);
      const loaded = loadSet(state && state.record);
      if (!state || !loaded) return null;
      const set = loaded.versions;
      const immediate = set[0];
      // The recovered base is the usual adopter. An equal-text open moves the copy onto the fetched note, which is the
      // captured source's exact text. That note is enough: a durable tuple standing on it, or a resolved copy with no
      // protected words. A captured source whose key is positively absent is already done on that resolved copy.
      // Any other base, and unsaved words storage did not keep, still refuse.
      const onMark = (record, witness, mark) => !!witness && get(witness.key) === witness.value && record && baseMark(record.base ?? null) === mark;
      const heldOn = mark => onMark(state.record, state.kept ? state.witness : null, mark) || stored().some(entry =>
        entry.record.id === state.record.id && entry.record.owner === owner && onMark(entry.record, entry.witness, mark));
      let recoveredText = null;
      if (immediate.matched && immediate.witness && typeof immediate.witness.value === 'string') {
        try {
          const parsed = JSON.parse(immediate.witness.value);
          if (valid(parsed)) recoveredText = parsed.text;
        } catch (_) { recoveredText = null; }
      }
      const standsOnRecovered = recoveredText !== null && recoveredText === state.record.base;
      const resolvedUnprotected = state.record.text === state.record.base && set.every(version => version.original == null && version.parked == null);
      const adopterKept = heldOn(loaded.mark) || (standsOnRecovered && (heldOn(baseMark(state.record.base ?? null)) || resolvedUnprotected));
      // The captured source's key is positively absent: another finish already ended it. A resolved copy of the
      // saved note, with no protected words on the copy or the set, is done. Do not report that as not kept locally,
      // and do not remove anything else. An unreadable store is not absence. A key that still exists is not this arm.
      let sourceGone = false;
      if (immediate.witness && typeof immediate.witness.key === 'string' && immediate.digest && !immediate.matched) {
        try { sourceGone = store().getItem(immediate.witness.key) === null; }
        catch (_) { sourceGone = false; }
      }
      if (sourceGone && resolvedUnprotected && state.record.original == null && state.record.parked == null) {
        delete state.record.takenOver;
        return outcome(state);
      }
      if (!adopterKept || (state.witness && set.some(item => item.witness && item.witness.key === state.witness.key))) {
        return { outcome: 'memoryOnly', record: copy(state.record), witness: copy(state.witness), sourceKept: true };
      }
      if (immediate.digest) {
        const current = get(immediate.witness.key);
        if (current !== null && byteIdentity(current) !== immediate.digest) { delete state.record.takenOver; return outcome(state); }
      }
      const setKeys = new Set(set.filter(item => item.witness).map(item => item.witness.key));
      const kept = { outcome: 'memoryOnly', record: copy(state.record), witness: copy(state.witness), sourceKept: true };
      for (const version of set) {
        if (!version.witness || outsideNewer(version, setKeys)) continue;
        if (!settleProtectedHistory(version)) return kept;
      }
      for (const version of set) {
        if (wordsHeld(version) || outsideNewer(version, setKeys)) continue;
        if (!shadowVersion(version, set)) return kept;
      }
      for (const version of set) {
        if (!version.witness) {
          if (wordsHeld(version) && version.owner === owner && version.id !== state.record.id) {
            const liveState = live.get(version.id);
            if (liveState && liveState.record.rev === version.rev) live.delete(version.id);
          }
          continue;
        }
        if (!wordsHeld(version)) continue;
        const current = get(version.witness.key);
        if (current !== null && byteIdentity(current) !== version.digest) continue;
        if (current !== null && !remove({ key: version.witness.key, value: current })) return kept;
        if (version.owner === owner && version.id !== state.record.id) {
          const liveState = live.get(version.id);
          if (liveState && liveState.record.rev === version.rev) live.delete(version.id);
        }
      }
      delete state.record.takenOver;
      return outcome(state);
    }
    // Explicit settlement/discard removes only the captured version. A unique full original or parked result cannot
    // disappear with it: the editor settles that tuple against the saved/base text and keeps its recovery controls.
    function clear(id, witness, options) {
      const state = live.get(id);
      let record;
      try { record = witness ? JSON.parse(witness.value) : state?.record; } catch (_) { return false; }
      if (!valid(record) || record.id !== id || record.owner !== owner || (witness && physical(record) !== witness.key)) return false;
      const successor = stored().find(e => recoverable(e.record) && e.record.id === id && e.record.owner === owner && e.record.rev > record.rev &&
        [record.original, record.parked].every(text => text == null || words(e.record).includes(text)));
      // released is the caller's verified hand-off of these exact words to an existing recovery holder.
      // Notes never pass it: a unique original or parked result still refuses, as before.
      if ((record.original !== null || record.parked != null) && !successor && !(options && options.released)) return false;
      let removed = !witness && !recoverable(record);
      if (witness) {
        try { removed = store().getItem(witness.key) === null || remove(witness); } catch (_) { removed = false; }
      }
      if (removed && state && (!witness || sameWitness(state.witness, witness) ||
        (physical(state.record) === witness.key && JSON.stringify(state.record) === witness.value))) live.delete(id);
      retire();
      return removed;
    }
    return Object.freeze({ begin, read, transition, restore, clear, automaticCandidates });
  }
  const api = Object.freeze({ create, automaticCandidates });
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.opcEditRecords = api;
})(globalThis);
