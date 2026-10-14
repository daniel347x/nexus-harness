// Memory-only selected-call reader. Deliberate Inspect clicks, not Send's target, own this state.
(function () {
  'use strict';
  const $ = id => document.getElementById(id);
  const panel = $('tool-inspector'), input = $('inspector-input'), output = $('inspector-output');
  const LIMIT = 16 * 1024 * 1024, SNAPSHOT_LIMIT = 8 * 1024 * 1024;
  // Formatting is optional: large/deep/token-dense text stays complete and raw.
  const FORMAT_LIMIT = 1024 * 1024, FORMAT_DEPTH = 128, FORMAT_TOKENS = 100000;
  const pretty = { input: true, output: true };
  const readable = { input: false, output: false };
  const wrap = { input: true, output: true };
  const { rawMembers, toolSnapshotText, bytes, size, SIZE_NOTE, emphasizeToolSize } = opcToolText;
  const painted = new WeakMap();
  const sizeLabels = new WeakMap();
  let cursor = null, selected = null, snapshot = null, generation = 0;
  let polling = false, nextRead = 0, failures = 0, terminal = false, disconnected = false;
  let recordController = null, collapsed = false, artifactController = null, artifactSnapshot = null;

  async function json(url, options = {}) {
    const response = await fetch(url, { cache: 'no-store', ...options,
      signal: options.signal || AbortSignal.timeout(12000) });
    // The server already bounds upstream reads; also bound retained browser response bytes.
    const reader = response.body.getReader();
    const decoder = new TextDecoder(); let text = '', bytes = 0;
    try {
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        bytes += value.byteLength;
        if (bytes > LIMIT) throw new Error('Tool response exceeds the 16 MiB read limit; nothing cropped');
        text += decoder.decode(value, { stream: true });
      }
      text += decoder.decode();
    } catch (error) { await reader.cancel().catch(() => {}); throw error; }
    finally { reader.releaseLock(); }
    const data = JSON.parse(text);
    if (!response.ok) {
      const error = new Error(data.error || `HTTP ${response.status}`);
      error.status = response.status; throw error;
    }
    if (url.startsWith('/api/tool-record') && data.backend !== 'claude') {
      // JSON.parse is for envelope/provenance only. Never stringify its rounded
      // numeric tool values: retain the validated wire lexemes for presentation.
      const part = rawMembers(text).get('part');
      const state = part && rawMembers(part).get('state');
      data.rawState = state ? rawMembers(state) : new Map();
    }
    return data;
  }

  function note(text, error = false) {
    $('inspector-note').textContent = text;
    $('inspector-note').classList.toggle('error', error);
  }
  // @beacon[
  //   id=opc-pane@prettyJSON,
  //   slice_labels=opc-pane,opc-codenomad-tools,
  //   kind=ast,
  //   comment=Bounded lossless JSON plus opt-in document-value blocks: one-layer string decoding only; preserve keys/numbers/duplicates/order/suffix and immutable raw Copy.,
  // ]
  function prettyJSON(raw, budget) {
    const unchanged = reason => ({ text: raw, reason });
    if (raw.length > FORMAT_LIMIT) return unchanged('format limit');
    // One lexical pass finds tokens and the first balanced container boundary.
    // Validate that completed value once, never a series of guessed prefixes.
    const tokens = []; let i = 0, depth = 0, end = 0, lastEnd = 0;
    while (/[\x20\t\r\n]/.test(raw[i] || '\0')) i++;
    const start = i, container = raw[i] === '{' || raw[i] === '[';
    while (i < raw.length) {
      const c = raw[i];
      if (/[\x20\t\r\n]/.test(c)) { i++; continue; }
      const begin = i;
      if (c === '"') {
        i++; let closed = false;
        while (i < raw.length) {
          if (raw[i] === '\\') i += 2;
          else if (raw[i++] === '"') { closed = true; break; }
        }
        if (!closed) return unchanged('non-JSON');
      } else if ('{}[],:'.includes(c)) i++;
      else { while (i < raw.length && !/[\x20\t\r\n{}\[\],:"]/.test(raw[i])) i++; }
      tokens.push(raw.slice(begin, i));
      lastEnd = i;
      if (tokens.length > FORMAT_TOKENS) return unchanged('format limit');
      if (c === '{' || c === '[') { if (++depth > FORMAT_DEPTH) return unchanged('format limit'); }
      else if (c === '}' || c === ']') {
        depth--;
        if (container && depth === 0) { end = i; break; }
      }
    }
    if (!end) end = tokens.length ? lastEnd : raw.length;
    try { JSON.parse(raw.slice(start, end)); } catch { return unchanged('non-JSON'); }
    // Scalars are accepted only as whole content. Containers may carry an exact
    // prose suffix; no searching for JSON in the middle or at the end of text.
    const suffix = raw.slice(end);
    const mixed = /[^\x20\t\r\n]/.test(suffix);
    if (mixed && !container) return unchanged('non-JSON');
    // Concatenated containers / unmatched JSON delimiters are ambiguous rather
    // than prose. Conservatively leave them untouched (no second-prefix search).
    if (mixed && /^[\x20\t\r\n]*[{}\[\],:"]/.test(suffix)) return unchanged('non-JSON');
    if (mixed) {
      try { JSON.parse(suffix); return unchanged('non-JSON'); }
      catch { /* Non-JSON prose, not a second concatenated JSON value. */ }
    }
    const chunks = [raw.slice(0, start)], pieces = [], stack = [];
    let level = 0, length = chunks[0].length, documents = 0, plain = [chunks[0]];
    const append = chunk => { chunks.push(chunk); length += chunk.length; return length <= budget; };
    const flush = () => { const text = plain.join(''); if (text) pieces.push({ text }); plain = []; };
    const newline = () => '\n' + '  '.repeat(level);
    for (let n = 0; n < tokens.length; n++) {
      const token = tokens[n]; let chunk = token;
      if (token === '{' || token === '[') { stack.push({ type: token, index: 0 }); level++; if (tokens[n + 1] !== '}' && tokens[n + 1] !== ']') chunk += newline(); }
      else if (token === '}' || token === ']') { stack.pop(); level--; if (tokens[n - 1] !== '{' && tokens[n - 1] !== '[') chunk = newline() + token; }
      else if (token === ',') { if (stack.at(-1)?.type === '[') stack.at(-1).index++; chunk += newline(); }
      else if (token === ':') chunk += ' ';
      if (!append(chunk)) return unchanged('format limit');
      // Keys remain their original JSON tokens. Decode exactly ONE value layer;
      // a decoded literal backslash+n is not another invitation to unescape.
      const decoded = token.startsWith('"') && tokens[n + 1] !== ':' ? JSON.parse(token) : null;
      if (decoded !== null && /[\r\n\t]/.test(decoded)) {
        flush(); documents++;
        pieces.push({ text: decoded, document: true, index: stack.at(-1)?.type === '[' ? stack.at(-1).index : null });
      } else plain.push(chunk);
    }
    if (!append(suffix)) return unchanged('format limit');
    plain.push(suffix); flush();
    const text = chunks.join('');
    if (bytes(text) > budget) return unchanged('format limit');
    // Limit DOM work as well as text bytes. Keep ordinary Pretty JSON intact if
    // the optional document view is too costly; never drop an individual value.
    const readingBytes = pieces.reduce((total, piece) => total + bytes(piece.text) + (piece.index != null ? bytes(`[${piece.index}]\n`) : 0), 0);
    const readingLimit = documents > 2000 || readingBytes > budget;
    return { text, reason: mixed ? 'JSON + text' : 'JSON', pieces: readingLimit ? null : pieces,
      documents, readingLimit, displayBytes: Math.max(bytes(text), readingLimit ? 0 : readingBytes) };
  }
  function readerSelecting(element) {
    const range = document.getSelection();
    return range && !range.isCollapsed && (element.contains(range.anchorNode) || element.contains(range.focusNode));
  }
  function paint(element, text, pieces = null) {
    const previous = painted.get(element);
    if ((previous?.text === text && !!previous?.pieces === !!pieces) || readerSelecting(element)) return;
    const top = element.scrollTop, left = element.scrollLeft;
    if (pieces) {
      const fragment = document.createDocumentFragment();
      for (const piece of pieces) {
        if (!piece.document) fragment.append(document.createTextNode(piece.text));
        else {
          const block = document.createElement('span'); block.className = 'inspector-document';
          if (piece.index != null) {
            const index = document.createElement('span'); index.className = 'inspector-document-index';
            index.textContent = `[${piece.index}]\n`; block.append(index);
            block.setAttribute('aria-label', `Document text at array index ${piece.index}`);
          }
          block.append(document.createTextNode(piece.text)); fragment.append(block);
        }
      }
      element.replaceChildren(fragment);
    } else element.textContent = text; // Untrusted plain text only, never HTML.
    painted.set(element, { text, pieces });
    element.scrollTop = top; element.scrollLeft = left;
  }
  function render() {
    if (!snapshot) return;
    for (const kind of ['input', 'output']) {
      const view = snapshot.views[kind], reading = pretty[kind] && readable[kind];
      paint(kind === 'input' ? input : output, pretty[kind] ? view.text : snapshot[kind], reading && view.documents && view.pieces || null);
      const reason = view.reason;
      const caption = $('inspector-' + kind + '-label');
      const text = snapshot[kind + 'Label'] +
        (pretty[kind] && reason === 'format limit' ? ' · raw (format limit)' : '') +
        (reading ? view.readingLimit ? ' · Pretty JSON (reading limit)' : view.documents ? ' · reading view (not JSON)' : reason === 'non-JSON' ? ' · raw (not JSON)' : reason === 'format limit' ? ' · reading unavailable' : ' · no document strings' : '');
      if (caption.textContent !== text) {
        const count = snapshot[kind + 'Bytes'], formatted = size(count), start = count == null ? -1 : text.indexOf(formatted);
        if (start < 0) { caption.textContent = text; sizeLabels.delete(caption); }
        else {
          const label = document.createElement('span'); label.className = 'inspector-size';
          label.textContent = formatted; sizeLabels.set(caption, label);
          caption.replaceChildren(document.createTextNode(text.slice(0, start)), label, document.createTextNode(text.slice(start + formatted.length)));
        }
      }
      if (sizeLabels.has(caption)) emphasizeToolSize(sizeLabels.get(caption), snapshot[kind + 'Bytes']);
      $('inspector-copy-' + kind).disabled = snapshot.backend === 'claude' && !snapshot[kind + 'Available'];
      caption.title = SIZE_NOTE;
      $('inspector-pretty-' + kind).title = pretty[kind] ? `Showing ${reason}; copy always uses original text` : 'Showing original text; copy always uses original text';
    }
    $('inspector-artifact-read').hidden = snapshot.backend !== 'claude' || !snapshot.artifactRef;
  }

  function sameNativeIdentity(a, b) {
    const keys = ['storeRef', 'sessionRef', 'scopeRef', 'leafRef', 'recordRef', 'sessionUuid', 'scope',
      'leafUuid', 'recordUuid', 'recordHash', 'blockIndex', 'callId', 'callRef', 'fileEpoch'];
    return !!a && !!b && Object.keys(a).length === keys.length && Object.keys(b).length === keys.length &&
      keys.every(key => Object.hasOwn(a, key) && Object.hasOwn(b, key) && a[key] === b[key]);
  }

  function nativeSnapshot(data, held) {
    const raw = data.snapshot;
    const host = held.source === 'host', provenance = host ? 'host-durable-feed' : 'recorded-jsonl';
    if (data.schemaVersion !== 1 || data.backend !== 'claude' || data.selection?.backend !== 'claude' ||
        !sameNativeIdentity(data.identity, held.identity) || !sameNativeIdentity(data.selection.identity, held.identity) ||
        !raw || raw.schemaVersion !== 1 || raw.backend !== 'claude' || raw.callRef !== held.callRef ||
        raw.fileEpoch !== held.fileEpoch || data.provenance !== provenance || raw.provenance !== provenance ||
        (host && (typeof raw.live !== 'boolean' || typeof raw.terminal !== 'boolean' || typeof raw.inputFinal !== 'boolean'))) {
      throw Object.assign(new Error('Selected native source/identity changed'), { status: 409 });
    }
    const result = { backend: 'claude', status: raw.status, artifactRef: raw.artifactRef,
      live:host && raw.live, terminal:!host || raw.terminal };
    for (const kind of ['input', 'output']) {
      const available = raw[kind + 'Availability'] === 'stored', count = raw[kind + 'Bytes'];
      if (available ? typeof raw[kind] !== 'string' || !Number.isSafeInteger(count) || count < 0 || bytes(raw[kind]) !== count :
          raw[kind] !== null || count !== null) {
        throw Object.assign(new Error('Invalid native raw snapshot availability/count'), { status: 409 });
      }
      result[kind] = available ? raw[kind] : '';
      result[kind + 'Available'] = available;
      result[kind + 'Bytes'] = count;
      result[kind + 'Label'] = available ? `${kind === 'input' ? 'Input' : 'Output'} stored (${size(count)})` :
        `${kind === 'input' ? 'Input' : 'Output'} · ${raw[kind + 'Availability'] || 'unavailable'} · —`;
      if (host && kind === 'input' && available && !raw.inputFinal) result.inputLabel += ' · not-final fragment';
    }
    return result;
  }

  function resetArtifact() {
    artifactController?.abort(); artifactSnapshot = null;
    $('inspector-artifact').hidden = true; $('inspector-artifact-read').hidden = true;
    $('inspector-artifact-text').textContent = ''; $('inspector-artifact-copy').disabled = true;
  }

  // @beacon[
  //   id=opc-pane@readArtifact,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Explicit contained saved-artifact view with held call/epoch/generation guards; separate raw Copy/count never replaces the recorded result.,
  // ]
  async function readArtifact() {
    if (!selected || snapshot?.backend !== 'claude' || !snapshot.artifactRef || artifactController) return;
    const held = selected, version = generation, ref = snapshot.artifactRef;
    const controller = new AbortController(); artifactController = controller;
    const timeout = setTimeout(() => controller.abort(), 12000);
    try {
      const query = new URLSearchParams({ artifactRef: ref, callRef: held.callRef, fileEpoch: held.fileEpoch });
      const data = await json('/api/claude/artifact?' + query, { signal: controller.signal });
      if (version !== generation || selected !== held) return;
      if (data.schemaVersion !== 1 || data.backend !== 'claude' || data.artifactRef !== ref ||
          data.callRef !== held.callRef || data.fileEpoch !== held.fileEpoch || data.availability !== 'stored' ||
          !['full', 'limited'].includes(data.completeness) || typeof data.text !== 'string' ||
          data.bytes !== bytes(data.text) || data.bytes > SNAPSHOT_LIMIT) throw new Error('Saved artifact witness/count changed');
      artifactSnapshot = { text: data.text, bytes: data.bytes };
      $('inspector-artifact-label').textContent = `Saved ${data.completeness} artifact (${size(data.bytes)}) · recorded result unchanged`;
      paint($('inspector-artifact-text'), data.text);
      $('inspector-artifact').hidden = false; $('inspector-artifact').open = true;
      $('inspector-artifact-copy').disabled = false;
    } catch (error) {
      if (version === generation && selected === held) note(`Saved artifact unavailable: ${error.message} · recorded result retained`, true);
    } finally {
      clearTimeout(timeout); if (artifactController === controller) artifactController = null;
    }
  }

  // @beacon[
  //   id=opc-pane@selectInspection,
  //   slice_labels=opc-pane,opc-codenomad-tools,
  //   kind=ast,
  //   comment=Independent epoch/revision cursor: only deliberate Inspect selections replace the held call; close and stale reads cannot resurrect it.,
  // ]
  function selectInspection(mail) {
    const key = `${mail.epoch}:${mail.revision}`;
    if (cursor === key) return;
    cursor = key;
    if (!mail.selection) {
      if (selected) {
        generation++; recordController?.abort(); disconnected = true;
        note('Selection relay cleared or restarted. Last snapshot retained; click Inspect again to reconnect.', true);
      }
      return;
    }
    generation++; recordController?.abort(); resetArtifact();
    selected = { epoch: mail.epoch, revision: mail.revision, ...mail.selection };
    snapshot = null; terminal = false; disconnected = false; failures = 0; nextRead = 0;
    painted.delete(input); painted.delete(output);
    panel.hidden = false;
    $('inspector-outer-divider').hidden = collapsed;
    $('inspector-title').textContent = selected.toolName || selected.association?.toolName || 'Tool inspector';
    $('inspector-origin').textContent = selected.backend === 'claude' ?
      `Claude · ${selected.sessionTitle || 'Session'} · ${selected.identity?.sessionUuid}\n${selected.workspaceName} · ${selected.source} · read-only\n${selected.identity?.scope} · record ${selected.identity?.recordUuid} · block ${selected.identity?.blockIndex} · call ${selected.identity?.callId}` :
      `OpenCode · ${selected.sessionTitle || 'Session'} · ${selected.sessionId}\n${selected.workspaceName || 'Workspace'} · ${selected.origin} · ${selected.instanceId}\nmessage ${selected.messageId} · part ${selected.partId}`;
    input.textContent = ''; output.textContent = ''; input.scrollTop = output.scrollTop = 0;
    input.scrollLeft = output.scrollLeft = 0;
    $('inspector-input-label').textContent = 'Input'; $('inspector-output-label').textContent = 'Output';
    sizeLabels.delete($('inspector-input-label')); sizeLabels.delete($('inspector-output-label'));
    note('Reading selected stored call…'); // Incoming selections never focus an element.
  }

  // @beacon[
  //   id=opc-pane@readInspection,
  //   slice_labels=opc-pane,opc-codenomad-tools,
  //   kind=ast,
  //   comment=Read exact raw snapshots/shared UTF-8 sizes with bounded cached views; only explicit host-live selected calls poll through partial/final, history and settled calls stop.,
  // ]
  async function readInspection() {
    if (!selected || disconnected || terminal || Date.now() < nextRead || recordController) return;
    const held = selected, version = generation;
    const controller = new AbortController(); recordController = controller;
    const timeout = setTimeout(() => controller.abort(), 12000);
    try {
      const data = await json(`/api/tool-record?epoch=${encodeURIComponent(held.epoch)}&revision=${held.revision}`, { signal: controller.signal });
      if (version !== generation || selected !== held) return;
      if (data.epoch !== held.epoch || data.revision !== held.revision) throw Object.assign(new Error('Selected tool epoch/revision changed'), {status:409});
      const native = held.backend === 'claude';
      if (!native && (data.backend === 'claude' || data.part?.id !== held.partId || data.part?.type !== 'tool'))
        throw Object.assign(new Error('Selected tool association changed'), {status:409});
      const rawSnapshot = native ? nativeSnapshot(data, held) : toolSnapshotText(data.part.state || {}, data.rawState), status = rawSnapshot.status;
      const inputText = rawSnapshot.input, outputText = rawSnapshot.output;
      if (new TextEncoder().encode(inputText + outputText).length > SNAPSHOT_LIMIT) throw new Error('Selected input/output exceeds the 8 MiB snapshot limit; nothing cropped');
      // Budget for the largest combination of independent ON/OFF states. Optional
      // expansion never makes an otherwise-readable raw snapshot unavailable.
      const rawInputBytes = new TextEncoder().encode(inputText).length;
      const rawOutputBytes = new TextEncoder().encode(outputText).length;
      const inputView = prettyJSON(inputText, SNAPSHOT_LIMIT - rawOutputBytes);
      const outputView = prettyJSON(outputText, SNAPSHOT_LIMIT - Math.max(rawInputBytes, inputView.displayBytes || bytes(inputView.text)));
      snapshot = { ...rawSnapshot, views: { input: inputView, output: outputView } };
      // Only explicit host projection permits polling a selected live call.
      // Missing transcript output never implies native activity; history stops.
      terminal = native ? (!rawSnapshot.live || rawSnapshot.terminal) :
        ['completed', 'error', 'cancelled', 'aborted'].includes(status) || !!data.messageCompleted;
      failures = 0; nextRead = Date.now() + 2000;
      render();
      note(`${status}${data.messageCompleted && !['completed', 'error'].includes(status) ? ' · message ended' : ''} · stored snapshot ${new Date(data.fetchedAt || Date.now()).toLocaleTimeString()}${terminal ? ' · automatic refresh stopped' : ''}`);
    } catch (error) {
      if (version !== generation || selected !== held) return;
      failures++; nextRead = Date.now() + Math.min(15000, 3000 * 2 ** Math.min(failures - 1, 3));
      terminal = [400, 403, 404, 409, 413].includes(error.status);
      note(`${error.message || 'Read timed out'}${snapshot ? ' · last successful snapshot retained' : ''} · ${held.sourceError ? 'click Inspect again to recheck the source' : 'refresh to retry'}${terminal ? ' · automatic refresh stopped' : ''}`, true);
    } finally {
      clearTimeout(timeout);
      if (recordController === controller) recordController = null;
    }
  }

  async function pollInspection() {
    if (polling || document.hidden) return;
    polling = true;
    try {
      const mail = await json('/api/tool-selection');
      if (typeof mail.epoch !== 'string' || !Number.isInteger(mail.revision)) throw new Error('Invalid selection relay');
      selectInspection(mail);
      render();
      await readInspection();
    } catch (error) {
      if (selected) note(`Selection relay unavailable: ${error.message} · held call retained`, true);
    } finally { polling = false; }
  }
  async function closeInspection() {
    const held = selected;
    generation++; recordController?.abort(); resetArtifact(); selected = null; snapshot = null;
    panel.hidden = true; $('inspector-outer-divider').hidden = true;
    input.textContent = ''; output.textContent = '';
    painted.delete(input); painted.delete(output);
    if (!held) return;
    // Compare-and-clear cannot erase a click that arrived after this one.
    try {
      await json('/api/tool-selection/clear', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ epoch: held.epoch, revision: held.revision }) });
    } catch { /* Local consumed cursor still prevents reopening the old revision. */ }
  }

  function resize(divider, container, property, initial, minimum, maximum) {
    let percentage = initial, dragging = null;
    const apply = value => {
      percentage = Math.max(minimum, Math.min(maximum, value));
      container.style.setProperty(property, `${percentage}%`);
      divider.setAttribute('aria-valuemin', minimum); divider.setAttribute('aria-valuemax', maximum);
      divider.setAttribute('aria-valuenow', Math.round(percentage));
    };
    apply(initial);
    divider.addEventListener('pointerdown', event => {
      if (event.button !== 0) return;
      event.preventDefault(); divider.focus(); divider.setPointerCapture(event.pointerId);
      dragging = { id: event.pointerId, y: event.clientY, percentage };
    });
    divider.addEventListener('pointermove', event => {
      if (!dragging || dragging.id !== event.pointerId) return;
      const height = container.getBoundingClientRect().height;
      if (height) apply(dragging.percentage + (event.clientY - dragging.y) / height * 100 * (property === '--inspector-height' ? -1 : 1));
    });
    const finish = () => { dragging = null; };
    divider.addEventListener('pointerup', finish); divider.addEventListener('pointercancel', finish);
    divider.addEventListener('lostpointercapture', finish);
    divider.addEventListener('keydown', event => {
      const direction = property === '--inspector-height' ? -1 : 1;
      if (event.key === 'ArrowUp' || event.key === 'ArrowDown') {
        event.preventDefault(); apply(percentage + (event.key === 'ArrowUp' ? -5 : 5) * direction);
      } else if (event.key === 'Home' || event.key === 'End') {
        event.preventDefault(); apply(event.key === 'Home' ? minimum : maximum);
      }
    });
  }
  resize($('inspector-divider'), $('inspector-content'), '--inspector-input-height', 45, 15, 85);
  resize($('inspector-outer-divider'), $('work-area'), '--inspector-height', 55, 25, 70);
  $('inspector-close').onclick = closeInspection;
  $('inspector-artifact-read').onclick = readArtifact;
  $('inspector-artifact-copy').onclick = async () => {
    if (!artifactSnapshot) return;
    const version = generation;
    try { await navigator.clipboard.writeText(artifactSnapshot.text); }
    catch { if (version === generation) note('Saved-artifact clipboard unavailable; select the separate saved text manually.', true); }
  };
  $('inspector-retry').onclick = () => { terminal = false; nextRead = 0; failures = 0; void pollInspection(); };
  $('inspector-collapse').onclick = () => {
    collapsed = !collapsed; panel.classList.toggle('collapsed', collapsed);
    $('inspector-outer-divider').hidden = collapsed;
    $('inspector-collapse').textContent = collapsed ? 'expand' : 'collapse';
    $('inspector-collapse').setAttribute('aria-expanded', String(!collapsed));
  };
  for (const kind of ['input', 'output']) {
    const wrapToggle = $('inspector-wrap-' + kind), region = kind === 'input' ? input : output;
    wrapToggle.checked = true;
    wrapToggle.title = 'Wrap long lines within this region. Off preserves line breaks and scrolls horizontally; raw Copy is unchanged.';
    wrapToggle.onchange = () => {
      wrap[kind] = wrapToggle.checked;
      // CSS only: no repaint/parser work, even with an active text selection.
      region.classList.toggle('inspector-nowrap', !wrap[kind]);
    };
    const toggle = $('inspector-pretty-' + kind);
    const readingToggle = $('inspector-readable-' + kind);
    readingToggle.checked = false;
    readingToggle.title = 'Reading view, not valid JSON: decode multiline/tabbed string values once. Keys and ordinary values stay JSON; raw Copy is unchanged.';
    readingToggle.onchange = () => { readable[kind] = readingToggle.checked; render(); };
    toggle.checked = true; // Page-local defaults, not persistent settings.
    toggle.onchange = () => { pretty[kind] = toggle.checked; readingToggle.disabled = !toggle.checked; render(); };
    $('inspector-copy-' + kind).onclick = async () => {
      if (!snapshot || snapshot.backend === 'claude' && !snapshot[kind + 'Available']) return;
      const version = generation;
      // Always the held raw snapshot, even when presentation is pretty or repaint
      // is deferred by a text selection. Manual browser selection copies the view.
      try { await navigator.clipboard.writeText(snapshot[kind]); }
      catch { if (version === generation) note('Clipboard unavailable; turn Pretty JSON off, then select and copy the original text manually.', true); }
    };
  }
  document.addEventListener('selectionchange', render);
  document.addEventListener('visibilitychange', () => { void pollInspection(); });
  setInterval(() => { void pollInspection(); }, 700);
  void pollInspection();
})();
