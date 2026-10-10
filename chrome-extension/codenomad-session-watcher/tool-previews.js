// Read-only CodeNomad 0.20.1 tool arguments. No message edits or native control handlers.
(function () {
  'use strict';
  const ROW = '.tool-call[data-instance-id][data-session-id][data-message-id][data-part-id]';
  const cache = new Map();
  const LIVE_INTERVAL = 2000, RETRY_INTERVAL = 15000, MAX_CACHE = 120, MAX_PREVIEW = 1200;
  let timer = null, activeReads = 0;

  function identity(row) {
    const ids = ['instanceId', 'sessionId', 'messageId'].map(name => row.dataset[name]);
    return ids.every(Boolean) ? { key: JSON.stringify(ids), ids } : null;
  }

  function cropString(value) {
    const characters = Array.from(value);
    return characters.length > 128 ? characters.slice(0, 64).join('') + '…' + characters.slice(-64).join('') : value;
  }

  // @beacon[
  //   id=auto-beacon@preview-opc-tools,
  //   role=preview,
  //   slice_labels=opc-codenomad-tools,
  //   kind=ast,
  //   comment=Preview-only Workflowy params ordering and Unicode string crops; original inputs stay untouched.,
  // ]
  function preview(input, toolName) {
    if (input === undefined) return '';
    let display = input;
    const workflowy = /(?:^|[.:/_-])workflowy[.:/_-]+(?:node|anchor|beacon|glimpse|lightning_rod|slice_group|system|tag)$/i.test(toolName || '');
    if (workflowy && input && typeof input === 'object' && !Array.isArray(input)) {
      // Only the immediate params object is reordered. Measure before cropping; ties retain order.
      const params = input.params;
      display = { ...(Object.hasOwn(input, 'verb') ? { verb: input.verb } : {}), ...input };
      if (params && typeof params === 'object' && !Array.isArray(params)) {
        const entries = Object.entries(params).map(([key, value], index) => ({ key, value, index,
          length: Array.from(JSON.stringify(value) ?? '').length }));
        entries.sort((a, b) => a.length - b.length || a.index - b.index);
        display.params = Object.fromEntries(entries.map(({ key, value }) => [key, value]));
      }
    }
    // A stringify replacer crops string values at any depth, without sorting nested objects or
    // mutating the original input. Code points preserve emoji/surrogate pairs at both crop edges.
    const text = JSON.stringify(display, (_, value) => typeof value === 'string' ? cropString(value) : value);
    if (!text) return '';
    const characters = Array.from(text.replace(/\s+/g, ' '));
    return characters.slice(0, MAX_PREVIEW).join('') + (characters.length > MAX_PREVIEW ? '…' : '');
  }

  // @beacon[
  //   id=auto-beacon@readMessage-opc-tools,
  //   role=readMessage,
  //   slice_labels=opc-codenomad-tools,
  //   kind=ast,
  //   comment=One authenticated same-origin GET per message; retain original inputs and bounded previews, never output.,
  // ]
  async function readMessage(entry) {
    entry.loading = true;
    activeReads++;
    try {
      const [instance, session, message] = entry.ids.map(encodeURIComponent);
      const response = await fetch(`/workspaces/${instance}/instance/api/session/${session}/message/${message}`, {
        credentials: 'include', cache: 'no-store', signal: AbortSignal.timeout(10000),
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const envelope = await response.json();
      // The pinned OpenCode V2 client unwraps the response's data field.
      const record = envelope.data;
      if (record?.id !== entry.ids[2] || !Array.isArray(record.content)) throw new Error('Unexpected message record');
      const parts = new Map();
      for (const part of record.content) {
        if (part.type !== 'tool' || !part.id) continue;
        const state = part.state;
        // The pinned SDK streams serialized JSON starting at input: ""; only `called`
        // replaces it with the final input. Display text alone cannot establish readiness.
        const pending = state?.status === 'streaming' || state?.status === 'pending';
        parts.set(part.id, {
          input: state?.input, pending, text: pending ? '' : preview(state?.input, part.name),
        });
      }
      entry.parts = parts;
      entry.complete = !!record.time?.completed;
      entry.failed = false;
      entry.nextRead = Date.now() + LIVE_INTERVAL;
    } catch {
      // Authentication/offline failures never fall back to scraped, potentially cropped input.
      entry.failed = true;
      entry.nextRead = Date.now() + RETRY_INTERVAL;
    } finally {
      entry.loading = false;
      activeReads--;
      schedule();
    }
  }

  function annotate(row, entry) {
    const summary = row.querySelector('.tool-call-header-toggle .tool-call-summary');
    if (!summary) return;
    let label = summary.querySelector('.opc-tool-argument-preview');
    if (!label) {
      label = document.createElement('span');
      label.className = 'opc-tool-argument-preview';
      summary.insertBefore(label, summary.querySelector('.tool-call-header-status'));
    }
    const text = entry.parts.get(row.dataset.partId)?.text || (entry.failed ? 'arguments unavailable' : '');
    if (label.textContent !== text) label.textContent = text;
    label.hidden = !text;
    label.setAttribute('aria-label', text ? `Tool arguments: ${text}` : 'Tool arguments loading');
    if (!summary.classList.contains('opc-tool-preview-summary')) summary.classList.add('opc-tool-preview-summary');
  }

  // @beacon[
  //   id=auto-beacon@scan-opc-tools,
  //   role=scan,
  //   slice_labels=opc-codenomad-tools,
  //   kind=ast,
  //   comment=Associate all tool families by record identity; deduplicate reads and survive native rerenders.,
  // ]
  function scan() {
    timer = null;
    if (document.hidden) return;
    const groups = new Map();
    for (const row of document.querySelectorAll(ROW)) {
      if (!row.getClientRects().length) continue;
      const id = identity(row);
      if (!id) continue;
      if (!groups.has(id.key)) groups.set(id.key, { ids: id.ids, rows: [] });
      groups.get(id.key).rows.push(row);
    }
    const now = Date.now();
    for (const [key, group] of groups) {
      let entry = cache.get(key);
      if (!entry) {
        entry = { ids: group.ids, parts: new Map(), nextRead: 0, loading: false, complete: false, failed: false };
        cache.set(key, entry);
      }
      entry.lastSeen = now;
      for (const row of group.rows) annotate(row, entry);
      // Running calls already have final inputs. Re-read only for new parts or pending input,
      // not to repeatedly download completed outputs while their assistant message is live.
      const missing = group.rows.some(row => {
        const part = entry.parts.get(row.dataset.partId);
        return !part || (!entry.complete && (part.pending || part.input === undefined));
      });
      if (activeReads < 3 && !entry.loading && now >= entry.nextRead && (missing || entry.failed)) {
        void readMessage(entry);
      }
    }
    // Keep mounted messages to avoid cache-eviction/request churn in long conversations.
    if (cache.size > MAX_CACHE) {
      const inactive = [...cache].filter(([key, entry]) => !groups.has(key) && !entry.loading)
        .sort((a, b) => a[1].lastSeen - b[1].lastSeen);
      for (const [key] of inactive) {
        if (cache.size <= MAX_CACHE) break;
        cache.delete(key);
      }
    }
  }

  function schedule() {
    if (timer === null) timer = setTimeout(scan, 120);
  }

  new MutationObserver(schedule).observe(document.documentElement, {
    subtree: true, childList: true, attributes: true,
    attributeFilter: ['data-instance-id', 'data-session-id', 'data-message-id', 'data-part-id', 'class'],
  });
  document.addEventListener('visibilitychange', schedule);
  setInterval(schedule, LIVE_INTERVAL);
  schedule();
})();
