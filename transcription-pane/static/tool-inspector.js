// On-demand tool reading: the Tool Inspector holds one call the reader clicked, and reads it from the V2 native
// route when it is clicked. Deliberate Inspect clicks, not Send's target, own this pane.
(function () {
  'use strict';
  const $ = id => document.getElementById(id);
  const panel = $('tool-inspector'), input = $('inspector-input'), output = $('inspector-output');
  const LIMIT = 16 * 1024 * 1024, SNAPSHOT_LIMIT = 8 * 1024 * 1024;
  const EMPTY_TITLE = 'No tool call selected · click a tool in the conversation';
  const pretty = { input: true, output: true };
  const readable = { input: true, output: true };
  const wrap = { input: true, output: true };
  // Block ordinals the reader switched to Source; cleared by each new deliberate Inspect.
  const sourceChoice = { input: new Set(), output: new Set() };
  const { bytes, size, SIZE_NOTE, emphasizeToolSize } = opcToolText;
  // Pretty JSON, Readable text, Markdown and the painter, shared with the phone page.
  const { snapshotViews, regionView, paint, forget, callTimeText, elapsedText, isRunningStatus } = opcToolReading;
  const sizeLabels = new WeakMap();
  let selected = null, snapshot = null, generation = 0;
  let artifactController = null, artifactSnapshot = null;
  // The held call's ONE shared recorded-diff reader (diff-view.js) and the snapshot diff it was last given.
  let diffReader = null, diffValue = null;
  // The conversation frame's item-stars client the head row's ☆ listens to (paintStar), and how to stop listening.
  let starClient = null, starUnsubscribe = null;

  async function json(url, options = {}) {
    const response = await fetch(url, { cache: 'no-store', ...options });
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
    return data;
  }

  function note(text, error = false) {
    $('inspector-note').textContent = text;
    $('inspector-note').classList.toggle('error', error);
  }
  // The call's own time (the time the conversation shows) in Eastern time, then how long it took when the
  // stored records carry its result's time. A record whose own status is open and whose result time is absent is
  // shown as unsettled with its time since the call: a stored record says what the engine stored, never that a
  // process is alive now.
  function paintTime(now = Date.now()) {
    if (!snapshot) return;
    const stamp = callTimeText(snapshot.time, NaN);
    const unsettled = isRunningStatus(snapshot.status) && snapshot.endTime == null;
    const elapsed = unsettled ? elapsedText(snapshot.time, now) : '';
    const line = stamp ? (unsettled ? stamp + (elapsed ? ' · ' + elapsed + ' since call · no result recorded' : ' · no result recorded') :
      callTimeText(snapshot.time, snapshot.endTime)) : '';
    const shown = line && '· ' + line;
    if ($('inspector-time').textContent !== shown) $('inspector-time').textContent = shown;
  }
  function render() {
    if (!snapshot) return;
    for (const kind of ['input', 'output']) {
      const view = snapshot.views[kind];
      const shown = regionView(view, snapshot[kind], pretty[kind], readable[kind], snapshot[kind + 'Bytes']);
      paint(kind === 'input' ? input : output, shown.text, shown.pieces, sourceChoice[kind]);
      const reason = view.reason;
      const caption = $('inspector-' + kind + '-label');
      const text = snapshot[kind + 'Label'] + shown.caption;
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
      $('inspector-copy-' + kind).disabled = false;
      caption.title = SIZE_NOTE;
      $('inspector-pretty-' + kind).title = pretty[kind] ? `Showing ${reason}; copy always uses original text` : 'Showing original text; copy always uses original text';
    }
    $('inspector-artifact-read').hidden = snapshot.backend !== 'claude' || !snapshot.artifactRef;
    renderDiff();
    paintTime();
  }
  // A1's normalized `diff`, exactly as the snapshot carries it, goes to the shared reader above Input/Output: mounted
  // once per held call, then updated in place (the reader keeps unchanged code, its layout choice and a live text
  // selection). A new snapshot object is the only reason to pass it again; null hides the region.
  function renderDiff() {
    const value = snapshot.diff ?? null, region = $('inspector-diff');
    if (value === diffValue) return;
    if (value === null) { clearDiff(); return; }
    diffValue = value; region.hidden = false;
    const view = globalThis.opcDiffView;
    if (!view) { region.textContent = 'Diff display unavailable (diff-view.js did not load) · Input and Output below are unchanged'; return; }
    try {
      if (diffReader) diffReader.update(value);
      else { region.textContent = ''; diffReader = view.mount(region, value, { layout: 'auto', wrap: wrap.input }); }
    } catch (error) {
      // An odd diff shape never costs the raw readers: say so in place of the diff.
      diffReader?.destroy(); diffReader = null;
      region.textContent = `Diff display unavailable: ${error.message} · Input and Output below are unchanged`;
    }
  }
  function clearDiff() {
    diffReader?.destroy(); diffReader = null; diffValue = null;
    $('inspector-diff').hidden = true; $('inspector-diff').textContent = '';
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
  //   comment=Explicit contained saved-artifact view with held call/generation guards; separate raw Copy/count never replaces the recorded result.,
  // ]
  async function readArtifact() {
    if (!selected || snapshot?.backend !== 'claude' || !snapshot.artifactRef || artifactController) return;
    const held = selected, version = generation, ref = snapshot.artifactRef;
    const controller = new AbortController(); artifactController = controller;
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
      if (artifactController === controller) artifactController = null;
    }
  }

  // Drops the held call's diff reader, artifact and text: the common start of a new held call and of the empty pane.
  function blank(title) {
    generation++; resetArtifact(); clearDiff();
    snapshot = null;
    forget(input); forget(output);
    sourceChoice.input.clear(); sourceChoice.output.clear();
    $('inspector-title').textContent = title;
    input.textContent = ''; output.textContent = ''; input.scrollTop = output.scrollTop = 0;
    input.scrollLeft = output.scrollLeft = 0;
    $('inspector-input-label').textContent = 'Input'; $('inspector-output-label').textContent = 'Output';
    sizeLabels.delete($('inspector-input-label')); sizeLabels.delete($('inspector-output-label'));
    $('inspector-time').textContent = '';
  }
  // The empty pane, as at page load: Claude mode keeps its column (empty), OpenCode mode hides an unheld inspector.
  function unhold() {
    blank(EMPTY_TITLE); selected = null;
    panel.classList.toggle('held', false);
    $('inspector-outer-divider').hidden = true;
    $('inspector-origin').textContent = ''; note('');
    $('inspector-clear').disabled = true;
    paintStar();
  }

  // The held call's server-stamped star and the client that sets it, both from the conversation frame beside this pane
  // (the frame that stamped it on the call's bar), or null: a call that frame does not show has no ☆ here.
  function heldStar() {
    if (!selected?.callRef) return null;
    try {
      const frame = $('claude-sessions-frame')?.contentWindow;
      const star = frame?.opcDesktopView?.starOf?.(selected.callRef) || null, stars = frame?.opcItemStars || null;
      return star && typeof stars?.paint === 'function' && typeof stars.set === 'function' ? { star, stars } : null;
    } catch { return null; }
  }
  // @beacon[
  //   id=opc-pane@inspectorStar,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=The head row's ☆ for the held call, left of ✕ clear: its star {key, ref} is the one the conversation frame stamped on that call's bar (sessions.js opcDesktopView.starOf, by the held callRef), set and painted through that frame's own item-stars client, so this ☆ and the bar's are one state. Repainted on every held call and on the client's changes; a call the frame does not show has no ☆.,
  // ]
  function paintStar() {
    const button = $('inspector-star'), held = heldStar();
    if ((held?.stars || null) !== starClient) {
      try { starUnsubscribe?.(); } catch { /* the old frame is gone */ }
      starClient = held?.stars || null;
      starUnsubscribe = starClient?.subscribe?.(() => paintStar()) || null;
    }
    if (!button) return;
    if (!held) { button.hidden = true; return; }
    held.stars.paint(button, held.star);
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
  $('inspector-artifact-read').onclick = readArtifact;
  $('inspector-artifact-copy').onclick = async () => {
    if (!artifactSnapshot) return;
    const version = generation;
    try { await navigator.clipboard.writeText(artifactSnapshot.text); }
    catch { if (version === generation) note('Saved-artifact clipboard unavailable; select the separate saved text manually.', true); }
  };
  // @beacon[
  //   id=opc-v2@showV2Tool,
  //   slice_labels=opc-pane,opc-v2,opc-v2-conversation,
  //   kind=ast,
  //   comment=Direct-mount V2 tool inspection entry point on desktop Tool Inspector: on the click, fetches the full input/output on demand via GET /api/v2/sessions/<id>/tools/<call_id>, refreshes #inspector-title from server-returned tool.name, paints through the existing Pretty/Readable/Wrap/Copy/Clear views, and surfaces a 503 or an unavailable body as its own visible notice. No relay, no poll and no state of its own.,
  // ]
  function showV2Tool({ sessionId, sessionTitle, runtime, turn, tool, fetchDetail } = {}) {
    if (!panel || !sessionId || !tool?.id || typeof fetchDetail !== 'function') return false;
    blank(tool.name || 'Tool inspector');
    const version = generation;
    const who = runtime === 'antigravity' ? 'Neon' : runtime === 'opencode' ? 'OpenCode' : runtime === 'claude' ? 'Claude' : 'engine not recorded';
    const held = { v2: true, backend: runtime || null, sessionId, callId: tool.id, reload: null };
    selected = held;
    panel.classList.toggle('held', true);
    $('inspector-outer-divider').hidden = false;
    $('inspector-clear').disabled = false;
    paintStar();
    $('inspector-origin').textContent = `${who} · ${sessionTitle || sessionId} · ${sessionId}\ncall ${tool.id} · on-demand V2 native read`;
    const load = async () => {
      if (version !== generation || selected !== held) return;
      note('Fetching full tool call from V2…');
      try {
        const data = await fetchDetail();
        if (version !== generation || selected !== held) return;
        const t = (data && data.tool) || {};
        if (!t.available) {
          note(t.reason || 'Native tool body unavailable.', true);
          return;
        }
        if (typeof t.name === 'string' && t.name.trim()) {
          $('inspector-title').textContent = t.name;
        }
        const inText = typeof t.input === 'string' ? t.input : '';
        const outText = typeof t.output === 'string' ? t.output : '';
        const inBytes = Number.isFinite(t.input_bytes) ? t.input_bytes : bytes(inText);
        const outBytes = Number.isFinite(t.output_bytes) ? t.output_bytes : bytes(outText);
        snapshot = {
          backend: 'v2',
          status: t.status || tool.status || 'ok',
          artifactRef: null,
          time: typeof turn?.ts === 'number' ? turn.ts : null,
          endTime: null,
          input: inText,
          inputAvailable: true,
          inputBytes: inBytes,
          inputLabel: `Input (${size(inBytes)}${t.input_truncated ? ' · truncated at 2 MB' : ''})`,
          output: outText,
          outputAvailable: true,
          outputBytes: outBytes,
          outputLabel: `Output (${size(outBytes)}${t.output_truncated ? ' · truncated at 2 MB' : ''})`,
          diff: null,
          views: snapshotViews(inText, outText),
        };
        render();
        note(`${snapshot.status} · loaded on demand from V2`);
      } catch (err) {
        if (version !== generation || selected !== held) return;
        const msg = err?.unavailable ? 'Manager App V2 unavailable (restarting?) — click refresh to retry.' : (err?.message || 'Tool fetch failed');
        note(msg, true);
      }
    };
    held.reload = load;
    void load();
    return true;
  }

  $('inspector-retry').onclick = () => {
    if (selected?.v2 && typeof selected.reload === 'function') { void selected.reload(); return; }
    note('Nothing to re-read: click a tool in the conversation to inspect it.', false);
  };
  $('inspector-clear').onclick = () => unhold();
  // One tap stars or unstars the held call, with no confirmation; the frame's client is optimistic and rolls back itself.
  if ($('inspector-star')) $('inspector-star').onclick = () => {
    const held = heldStar(); if (held) void held.stars.set(held.star, !held.stars.isStarred(held.star.key));
  };
  for (const kind of ['input', 'output']) {
    const wrapToggle = $('inspector-wrap-' + kind), region = kind === 'input' ? input : output;
    wrapToggle.checked = true;
    wrapToggle.title = kind === 'input' ?
      'Wrap long lines in Input and in the Diff above it. Off preserves line breaks and scrolls horizontally; raw Copy is unchanged.' :
      'Wrap long lines within this region. Off preserves line breaks and scrolls horizontally; raw Copy is unchanged.';
    wrapToggle.onchange = () => {
      wrap[kind] = wrapToggle.checked;
      // CSS only: no repaint/parser work, even with an active text selection.
      region.classList.toggle('inspector-nowrap', !wrap[kind]);
      if (kind === 'input') diffReader?.setWrap(wrap.input);
    };
    const toggle = $('inspector-pretty-' + kind);
    const readingToggle = $('inspector-readable-' + kind);
    readingToggle.checked = true; // ON after every page load, like Pretty JSON.
    readingToggle.title = 'Reading view, not valid JSON: decode multiline/tabbed string values once and show Markdown-looking text rendered (each block has a Rendered/Source switch). Keys and ordinary values stay JSON; raw Copy is unchanged.';
    readingToggle.onchange = () => { readable[kind] = readingToggle.checked; render(); };
    toggle.checked = true; // Page-local defaults, not persistent settings.
    toggle.onchange = () => { pretty[kind] = toggle.checked; readingToggle.disabled = !toggle.checked; render(); };
    $('inspector-copy-' + kind).onclick = async () => {
      if (!snapshot) return;
      const version = generation;
      // Always the held raw snapshot, even when presentation is pretty or repaint
      // is deferred by a text selection. Manual browser selection copies the view.
      try { await navigator.clipboard.writeText(snapshot[kind]); }
      catch { if (version === generation) note('Clipboard unavailable; turn Pretty JSON off, then select and copy the original text manually.', true); }
    };
  }
  // The held call's callRef, read-only: a handle clicked in the inspector roots View at that call's turn (app.js).
  // held(): which call the pane holds, read by the sessions frame to clear a call that belongs to another conversation.
  globalThis.opcToolInspector = Object.freeze({ heldCallRef: () => selected?.callRef || null,
    showV2Tool,
    held: () => selected && Object.freeze({ backend: selected.backend || null,
      sessionId: selected.sessionId || null, v2: !!selected.v2 }) });
  document.addEventListener('selectionchange', render);
  // The head row's elapsed time ticks once a second in place, from the held record alone: no read, no claim.
  setInterval(() => { if (!document.hidden) paintTime(); }, 1000);
})();
