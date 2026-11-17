/* C8 origin-local edit recovery. The existing draft prefix is the store: there is no index, lease or retry timer.
 * A physical version is written once. A verified successor can retire its own predecessors, never another tab's.
 * original and parked are full strings (null means absent); unique originals and unresolved results are protected,
 * including when no durable version has ever held them. Replacing that memory tuple keeps those words until a
 * verified recovery owner has them. Moving them into unverified current text, in this record or another, is not that transfer.
 * Total write failure is still not a promise that a reload can recover them.
 * A copy, restore or switch records on that edit's own tuple every version it took over: the version copied or
 * adopted, the window edit that adoption displaced, and the sets those versions already carried. A deliberate finish
 * ends exactly that set and nothing outside it. Ending evidence is written before removal, under the settling tab,
 * never as another tab's next key. Opening never settles. Absent the field, a record settles as before.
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
  //   comment=One injected C8 edit-record owner: immutable owner/revision keys in the existing prefix, verified full tuples, prefix discovery and legacy conversion, durable-copy-first restore and exact-witness clear. A copy, restore or switch stores that edit's take-over set on its own tuple: the version copied or adopted, the window edit that adoption displaced, and the sets those versions already carried. A deliberate finish ends exactly that set after the adopter's durable tuple with the recovered base is verified, writing text-equals-base evidence under the settling tab before any removal, never another tab's next physical key. Records without the field settle as before. A newer or untaken version keeps its own key. Failed persistence keeps the complete memory record and the source. A never-durable original or parked string is retained until a verified recovery owner holds those exact words. Clear never treats an unavailable read as verified removal and never deletes an arbitrary foreign version. Only owning opportunities retry. Superseded bookkeeping retires across the prefix while unique originals, parked results and other owners remain protected.,
  // ]
  function create({ prefix = 'opc_note_draft_v1:', storage = () => root.localStorage, now = () => Date.now(), tabId = uuid(), random = uuid,
    referenced = () => false } = {}) {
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
      let id;
      do { id = String(random()); } while (live.has(id) || keys().some(key => key.startsWith(prefix + component(id) + '~')));
      const record = { id, owner, targetKind: fields.targetKind || 'note', key: String(fields.key ?? ''), base: fields.base ?? null,
        text: String(fields.text ?? fields.base ?? ''), original: fields.original ?? null, parked: fields.parked ?? null, rev: 0, at: now() };
      const carried = takenOverList(fields);
      if (carried.length) record.takenOver = carried;
      const state = { record, kept: false, witness: null };
      live.set(id, state);
      return state;
    }
    // Read the legacy {text,base,at} family before publishing any new edit. Conversion and the old-key removal are
    // separate: only a durable full copy plus the exact legacy bytes permits removal. A failing conversion stays in memory.
    function discover() {
      for (const key of keys()) {
        const value = get(key);
        let legacy;
        try { legacy = JSON.parse(value); } catch (_) { continue; }
        if (valid(legacy) && physical(legacy) === key) continue;
        if (value === 'null') { remove({ key, value }); continue; } // The retired editor's empty bookkeeping slot.
        if (!legacy || typeof legacy.text !== 'string' || Object.hasOwn(legacy, 'owner')) continue;
        let conversion = conversions.get(key);
        if (!conversion || conversion.value !== value) {
          conversion = { value, state: fresh({ targetKind: 'note', key: key.slice(prefix.length), text: legacy.text,
            base: typeof legacy.base === 'string' ? legacy.base : null, original: typeof legacy.original === 'string' ? legacy.original : null,
            parked: typeof legacy.parked === 'string' ? legacy.parked : null }) };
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
      return found.filter(entry => recoverable(entry.record) && (selector.key === undefined || entry.record.key === selector.key) &&
        (selector.targetKind === undefined || entry.record.targetKind === selector.targetKind))
        .sort((a, b) => b.record.at - a.record.at || b.record.rev - a.record.rev || a.record.id.localeCompare(b.record.id));
    }
    function begin(fields = {}) {
      discover();
      const state = fresh(fields);
      return recoverable(state.record) ? publish(state) : { outcome: 'unchanged', record: copy(state.record), witness: null };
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
      if (!valid(next)) throw new TypeError('Invalid edit record transition');
      const changed = Object.keys(fields).some(key => fields[key] !== state.record[key]);
      if (!changed && ((state.kept && get(state.witness?.key) === state.witness?.value) || !recoverable(next))) {
        retire(); return { ...outcome(state), outcome: 'unchanged' };
      }
      retainUnverified(state, next);
      state.record = next;
      return publish(state);
    }
    // Older revisions of the copied source, captured with their exact bytes at copy time. Not a later search
    // for a deletion target: settlement may only consult these witnesses, and it does not remove them.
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
    function takenOverList(record) {
      if (!record || !Array.isArray(record.takenOver)) return [];
      const out = [];
      for (const item of record.takenOver) {
        if (!item || typeof item.id !== 'string' || !item.id || typeof item.owner !== 'string' || !item.owner || !Number.isSafeInteger(item.rev)) continue;
        const witness = item.witness && typeof item.witness.key === 'string' && typeof item.witness.value === 'string'
          ? { key: item.witness.key, value: item.witness.value } : null;
        const history = Array.isArray(item.history) ? item.history.filter(part => part && typeof part.key === 'string' && typeof part.value === 'string')
          .map(part => ({ key: part.key, value: part.value })) : [];
        out.push({
          id: item.id, owner: item.owner, rev: item.rev, key: typeof item.key === 'string' ? item.key : '',
          targetKind: kinds.has(item.targetKind) ? item.targetKind : 'note',
          base: item.base ?? null, original: item.original ?? null, parked: item.parked ?? null, witness, history,
        });
      }
      return out;
    }
    function describeVersion(entry) {
      if (!entry || !valid(entry.record)) return null;
      const witness = entry.witness && typeof entry.witness.key === 'string' && typeof entry.witness.value === 'string'
        ? { key: entry.witness.key, value: entry.witness.value } : null;
      return {
        id: entry.record.id, owner: entry.record.owner, rev: entry.record.rev, key: entry.record.key,
        targetKind: entry.record.targetKind, base: entry.record.base, original: entry.record.original,
        parked: entry.record.parked ?? null, witness, history: witness ? capturedHistory(entry) : [],
      };
    }
    // Captured now, from the versions in hand. Not a later search by note key, text, age or liveness.
    function captureSet(entry, displaced) {
      const set = [];
      const seen = new Set();
      const add = item => {
        if (!item) return;
        const mark = item.witness ? item.witness.key : item.id + '~' + item.owner + '~' + item.rev;
        if (seen.has(mark)) return;
        seen.add(mark);
        set.push(item);
      };
      add(describeVersion(entry));
      for (const item of takenOverList(entry && entry.record)) add(item);
      const same = displaced && valid(displaced.record) && displaced.record.id === entry.record.id &&
        displaced.record.owner === entry.record.owner && displaced.record.rev === entry.record.rev;
      if (displaced && valid(displaced.record) && !same) {
        add(describeVersion(displaced));
        for (const item of takenOverList(displaced.record)) add(item);
      }
      return set;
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
    // Automatic reopen copies without consuming, and the new tuple names the version it took over plus that version's
    // own set. Explicit Restore adopts at once: complete copy first, then only that source version, and keeps the
    // displaced window edit in the set instead of forgetting it. A later finish ends that set without searching.
    function restore(source, options = {}) {
      if (options.settleCopied) return settleCopied(typeof source === 'string' ? source : source?.record?.id);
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
      const set = takenOverList(state && state.record);
      if (!state || !set.length) return null;
      const immediate = set[0];
      const durableBase = (record, witness) => !!witness && get(witness.key) === witness.value && record && record.base === immediate.base;
      const adopterKept = durableBase(state.record, state.kept ? state.witness : null) || stored().some(entry =>
        entry.record.id === state.record.id && entry.record.owner === owner && durableBase(entry.record, entry.witness));
      if (!adopterKept || (state.witness && set.some(item => item.witness && item.witness.key === state.witness.key))) {
        return { outcome: 'memoryOnly', record: copy(state.record), witness: copy(state.witness), sourceKept: true };
      }
      if (immediate.witness) {
        const current = get(immediate.witness.key);
        if (current !== null && current !== immediate.witness.value) { delete state.record.takenOver; return outcome(state); }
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
        if (current !== null && current !== version.witness.value) continue;
        if (current !== null && !remove(version.witness)) return kept;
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
    function clear(id, witness) {
      const state = live.get(id);
      let record;
      try { record = witness ? JSON.parse(witness.value) : state?.record; } catch (_) { return false; }
      if (!valid(record) || record.id !== id || record.owner !== owner || (witness && physical(record) !== witness.key)) return false;
      const successor = stored().find(e => recoverable(e.record) && e.record.id === id && e.record.owner === owner && e.record.rev > record.rev &&
        [record.original, record.parked].every(text => text == null || words(e.record).includes(text)));
      if ((record.original !== null || record.parked != null) && !successor) return false;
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
