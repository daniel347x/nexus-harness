// Memory-only selected-call reader. Deliberate Inspect clicks, not Send's target, own this state.
(function () {
  'use strict';
  const $ = id => document.getElementById(id);
  const panel = $('tool-inspector'), input = $('inspector-input'), output = $('inspector-output');
  const LIMIT = 16 * 1024 * 1024, SNAPSHOT_LIMIT = 8 * 1024 * 1024;
  let cursor = null, selected = null, snapshot = null, generation = 0;
  let polling = false, nextRead = 0, failures = 0, terminal = false, disconnected = false;
  let recordController = null, collapsed = false;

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
    return data;
  }

  function note(text, error = false) {
    $('inspector-note').textContent = text;
    $('inspector-note').classList.toggle('error', error);
  }
  function format(value, rawString = false) {
    return rawString && typeof value === 'string' ? value : JSON.stringify(value, null, 2);
  }
  function readerSelecting(element) {
    const range = document.getSelection();
    return range && !range.isCollapsed && (element.contains(range.anchorNode) || element.contains(range.focusNode));
  }
  function paint(element, text) {
    if (element.textContent === text || readerSelecting(element)) return;
    const top = element.scrollTop, left = element.scrollLeft;
    element.textContent = text; // Tool text is untrusted. Never HTML or the native rich renderer.
    element.scrollTop = top; element.scrollLeft = left;
  }
  function render() {
    if (!snapshot) return;
    paint(input, snapshot.input); paint(output, snapshot.output);
    $('inspector-input-label').textContent = snapshot.inputLabel;
    $('inspector-output-label').textContent = snapshot.outputLabel;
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
    generation++; recordController?.abort();
    selected = { epoch: mail.epoch, revision: mail.revision, ...mail.selection };
    snapshot = null; terminal = false; disconnected = false; failures = 0; nextRead = 0;
    panel.hidden = false;
    $('inspector-outer-divider').hidden = collapsed;
    $('inspector-title').textContent = selected.toolName || selected.association?.toolName || 'Tool inspector';
    $('inspector-origin').textContent = `${selected.sessionTitle || 'Session'} · ${selected.sessionId}\n${selected.workspaceName || 'Workspace'} · ${selected.origin} · ${selected.instanceId}\nmessage ${selected.messageId} · part ${selected.partId}`;
    input.textContent = ''; output.textContent = ''; input.scrollTop = output.scrollTop = 0;
    input.scrollLeft = output.scrollLeft = 0;
    $('inspector-input-label').textContent = 'Input'; $('inspector-output-label').textContent = 'Output';
    note('Reading selected stored call…'); // Incoming selections never focus an element.
  }

  // @beacon[
  //   id=opc-pane@readInspection,
  //   slice_labels=opc-pane,opc-codenomad-tools,
  //   kind=ast,
  //   comment=Read the selected call's raw V2 content blocks; one in-flight read, stale rejection, bounded snapshots, live backoff and terminal stop.,
  // ]
  async function readInspection() {
    if (!selected || disconnected || terminal || Date.now() < nextRead || recordController) return;
    const held = selected, version = generation;
    const controller = new AbortController(); recordController = controller;
    const timeout = setTimeout(() => controller.abort(), 12000);
    try {
      const data = await json(`/api/tool-record?epoch=${encodeURIComponent(held.epoch)}&revision=${held.revision}`, { signal: controller.signal });
      if (version !== generation || selected !== held) return;
      if (data.epoch !== held.epoch || data.revision !== held.revision ||
          data.part?.id !== held.partId || data.part?.type !== 'tool') throw new Error('Selected tool association changed');
      const state = data.part.state || {}, status = state.status || 'unknown';
      const pending = status === 'streaming' || status === 'pending';
      const hasInput = Object.hasOwn(state, 'input'), hasContent = Object.hasOwn(state, 'content');
      const hasOutput = hasContent || Object.hasOwn(state, 'output');
      const hasError = Object.hasOwn(state, 'error');
      const inputText = hasInput ? format(state.input) : '(input not available)';
      // OpenCode V2 stores tool results as content blocks. CodeNomad's normalized
      // display model (and legacy records) may instead expose an output field.
      const storedOutput = hasContent ? (Array.isArray(state.content)
        ? state.content.map(block => block?.type === 'text' && typeof block.text === 'string'
          ? block.text : format(block)).join('\n\n')
        : state.content) : state.output;
      let outputText = hasOutput ? format(storedOutput, true) : '(output not available)';
      if (hasError) outputText = `Error:\n${format(state.error, true)}` + (hasOutput ? `\n\nAvailable output:\n${outputText}` : '');
      if (new TextEncoder().encode(inputText + outputText).length > SNAPSHOT_LIMIT) throw new Error('Selected input/output exceeds the 8 MiB snapshot limit; nothing cropped');
      snapshot = { input: inputText, output: outputText,
        inputLabel: pending ? `Input · ${status} fragment (not final)` : hasInput ? 'Input · stored' : 'Input · missing',
        outputLabel: hasError ? 'Output · error' : !hasOutput ? `Output · ${pending || status === 'running' ? 'pending' : 'missing'}`
          : storedOutput === '' ? (hasContent ? 'Output · empty content' : 'Output · empty string') : 'Output · stored' };
      terminal = ['completed', 'error', 'cancelled', 'aborted'].includes(status) || !!data.messageCompleted;
      failures = 0; nextRead = Date.now() + 2000;
      render();
      note(`${status}${data.messageCompleted && !['completed', 'error'].includes(status) ? ' · message ended' : ''} · stored snapshot ${new Date(data.fetchedAt || Date.now()).toLocaleTimeString()}${terminal ? ' · automatic refresh stopped' : ''}`);
    } catch (error) {
      if (version !== generation || selected !== held) return;
      failures++; nextRead = Date.now() + Math.min(15000, 3000 * 2 ** Math.min(failures - 1, 3));
      terminal = [404, 409, 413].includes(error.status);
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
    generation++; recordController?.abort(); selected = null; snapshot = null;
    panel.hidden = true; $('inspector-outer-divider').hidden = true;
    input.textContent = ''; output.textContent = '';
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
  $('inspector-retry').onclick = () => { terminal = false; nextRead = 0; failures = 0; void pollInspection(); };
  $('inspector-collapse').onclick = () => {
    collapsed = !collapsed; panel.classList.toggle('collapsed', collapsed);
    $('inspector-outer-divider').hidden = collapsed;
    $('inspector-collapse').textContent = collapsed ? 'expand' : 'collapse';
    $('inspector-collapse').setAttribute('aria-expanded', String(!collapsed));
  };
  for (const kind of ['input', 'output']) $('inspector-copy-' + kind).onclick = async () => {
    if (!snapshot) return;
    const version = generation;
    // Copy what the reader currently sees; painting may be deferred while text is selected.
    try { await navigator.clipboard.writeText((kind === 'input' ? input : output).textContent); }
    catch { if (version === generation) note('Clipboard unavailable; select and copy the text manually.', true); }
  };
  document.addEventListener('selectionchange', render);
  document.addEventListener('visibilitychange', () => { void pollInspection(); });
  setInterval(() => { void pollInspection(); }, 700);
  void pollInspection();
})();
