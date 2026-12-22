/* Shared desktop/phone away surface. The emergency checkbox is a deliberate Send choice,
 * independent of away status availability. It stores no away, count, presence or delivery fact.
 */
(function (root) {
  'use strict';
  const controllers = new WeakMap();
  const POLL_MS = 60000;
  const errorText = value => {
    if (typeof value === 'string') return value;
    if (value?.error && typeof value.error === 'object')
      return [value.error.code, value.error.message].filter(Boolean).join(': ') || JSON.stringify(value.error);
    return [value?.code || value?.status, value?.message || value?.error].filter(Boolean).join(': ') || 'The reading is unavailable';
  };
  const countText = value => Number.isInteger(value) && value >= 0 ? String(value) : 'not known';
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
  // @beacon[
  //   id=opc-pane@takeEmergency,
  //   slice_labels=opc-away,opc-app-surface,
  //   kind=ast,
  //   comment=The one-time rule both pages share: read the emergency choice for the message being sent and switch it off. Its change event lets the page repaint (the phone's lit menu button). A read that sends nothing uses captureEmergency and leaves the choice on.,
  // ]
  function takeEmergency(doc) {
    const emergency = captureEmergency(doc);
    if (emergency) {
      const choice = doc.querySelector('[data-away-emergency]');
      choice.checked = false;
      choice.dispatchEvent(new Event('change', { bubbles: true }));
    }
    return emergency;
  }
  function controlRequest(action, data, requestId) {
    if (!data || !['not_holding','holding','catching_up'].includes(data.mode))
      throw new Error('Away status unavailable; read the current status before changing it.');
    if (action === 'retry') {
      const pending = data.record;
      if (!pending || typeof pending.operation !== 'string' || !pending.operation ||
          !Number.isInteger(data.revision) || data.revision < 1)
        throw new Error('Retry needs a pending release and the current control revision.');
      return {url:'/api/away/retry',body:{operation:pending.operation,expectedRevision:data.revision}};
    }
    if (!['hold','release'].includes(action)) throw new Error('Unknown away action');
    if (typeof requestId !== 'string' || !requestId) throw new Error('A request UUID is unavailable');
    return {url:'/api/away/set',body:{hold:action === 'hold',requestId}};
  }
  // @beacon[
  //   id=opc-pane@sendSummary,
  //   slice_labels=opc-away,opc-app-surface,
  //   kind=ast,
  //   comment=Render only the Send reply's committed M-id and actual release receipt, after-report disposition ('goes to the Manager right after your report') or named error. A failed release never becomes an uncommitted Send, and accepted control is never report completion.,
  // ]
  function sendSummary(reply) {
    const release = reply?.release;
    if (!release) return '';
    const id = reply?.message?.id ?? 'not known';
    if (release.ok !== true) return 'Mail M-' + id + ' committed; release failed: ' + errorText(release);
    if (release.disposition === 'after_release')
      return 'Mail M-' + id + ' is committed and goes to the Manager right after your report.';
    if (release.disposition === 'batch_pending') return 'Mail M-' + id + ' is waiting for an existing batch report.';
    if (release.disposition === 'held_during_catch_up')
      return 'Mail M-' + id + ' is held until the current report passes; it was not added to that batch.';
    let text = 'Mail M-' + id + ' committed; release accepted';
    if (release.control?.revision != null) text += ' at control revision ' + release.control.revision;
    if (release.status?.ok === false) text += '; later status unavailable: ' + errorText(release.status);
    return text + '.';
  }
  function receivedSend(doc, reply) {
    controllers.get(doc)?.noteSend(reply);
  }
  // @beacon[
  //   id=opc-pane@readingView,
  //   slice_labels=opc-away,opc-app-surface,
  //   kind=ast,
  //   comment=Present the single product status envelope without reconstructing hold, writer or recovery facts. Shows the pending-release line in any mode when record is non-null (switching wording once Dan's report has passed); shared counts remain distinct; unit, writer and report diagnostics retain their labelled envelopes, exact errors and per-input sources.,
  // ]
  function readingView(answer) {
    if (!answer || answer.ok !== true) throw new Error(String(errorText(answer)));
    const data = answer.data;
    if (!data || !['not_holding', 'holding', 'catching_up'].includes(data.mode))
      throw new Error('The away mode was not recorded');
    const title = data.mode === 'holding' ? 'Holding · ' + countText(data.held_count)
      : data.mode === 'catching_up' ? 'Catching up' : 'Not holding';
    const lines = ['Control revision: ' + (data.revision ?? 'not recorded')];
    if (data.record) {
      lines.push(data.record.dan_report?.state === 'passed'
        ? 'Still coming from the last release: the full record (' + countText(data.record.member_count) + ' messages).'
        : 'Still coming from the last release: your report and the full record (' + countText(data.record.member_count) + ' messages).');
    }
    if (data.mode === 'catching_up') {
      lines.push('Active batch: ' + countText(data.member_count) + ' messages through M-' + (data.through ?? 'not known'),
        'Arrivals since release: ' + countText(data.arrived_since_release),
        'Pending batch aliases: ' + countText(data.pending_batch_aliases));
    }
    const diagnostics = [
      ['Unit · oc-catch-up.service', data.unit],
      ['Writers · job:oc-catch-up', data.writers],
      ['Report · Mail state', data.report_message],
    ].map(([source, reading]) => source + '\n' + (reading == null ? 'Not recorded' : JSON.stringify(reading, null, 2)));
    if (data.unit?.ok === true && data.unit.exec_main_code === '1' &&
        data.unit.exec_main_status === '2')
      lines.push('Unit exit status 2: terminal PARTIAL for this invocation.');
    return {title, lines, diagnostics};
  }
  // @beacon[
  //   id=opc-pane@mountAwayMode,
  //   slice_labels=opc-away,opc-app-surface,
  //   kind=ast,
  //   comment=One desktop/phone controller through OCTitleBarItem.mount (desktop: the title-bar button and its overlay; /m: the Mail hold item of the top ⋯ menu, labelled with the current state, and its pop-up; nothing of it sits on the phone page): shared mode/count/diagnostic reads on mount, actions, visibility and one visible-page 60-second cadence; offers Release when holding and Hold in both other modes, plus revision-CAS Retry beside it whenever record names a pending release. Preserve act receipts and failures, never infer a mode, and keep phone warnings and emergency choice independent.,
  // ]
  function mountAwayMode(doc, {fetchStatus, postAction, every = (fn, ms) => setInterval(fn, ms)} = {}) {
    if (controllers.has(doc)) return controllers.get(doc);
    const shared = root.OCTitleBarItem || (typeof require === 'function' ? require('./titlebar-item.js') : null);
    const item = shared?.mount(doc, {key:'away-mode',closedText:'Mail hold ▾',openText:'Mail hold ▴',
      closedTitle:'Show Manager Mail hold status',openTitle:'Hide Manager Mail hold status',label:'Manager Mail hold status',
      sheetTrigger:'[data-away-open]'});
    if (!item) return null;
    const read = fetchStatus || (async () => {
      const response = await root.fetch('/api/away/status', {cache:'no-store',credentials:'same-origin'});
      const answer = await response.json();
      if (!response.ok && answer?.ok !== false) throw new Error('HTTP ' + response.status);
      return answer;
    });
    const write = postAction || (async (url, body) => {
      const response = await root.fetch(url, {method:'POST',cache:'no-store',credentials:'same-origin',
        headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
      const answer = await response.json();
      if (!response.ok) {
        const error = new Error(String(errorText(answer)));
        error.refused = response.status < 500;
        throw error;
      }
      return answer;
    });
    let sequence = 0, caption = 'Away status unavailable', current = null, notice = '';
    const paintCaption = () => {
      if (item.setCaption) item.setCaption(caption);
      else if (item.trigger) item.trigger.textContent = caption +
        (item.trigger.getAttribute('aria-expanded') === 'true' ? ' ▴' : ' ▾');
    };
    item.trigger?.addEventListener('click', paintCaption);
    function paint(view) {
      caption = view.title;
      const row = doc.createElement('div');
      row.className = 'away-reading';
      row.setAttribute('data-away-reading', '');
      row.style.cssText = 'white-space:normal;overflow-wrap:anywhere;';
      const heading = doc.createElement('strong');
      heading.className = 'away-reading-title';
      heading.textContent = view.title;
      row.append(heading);
      for (const text of view.lines) {
        const line = doc.createElement('div');
        line.className = 'away-reading-line';
        line.textContent = text;
        row.append(line);
      }
      if (notice) {
        const result = doc.createElement('div');
        result.className = 'away-reading-notice';
        result.setAttribute('data-away-action-result','');
        result.textContent = notice;
        row.append(result);
      }
      if (current) {
        const actions = doc.createElement('div');
        actions.className = 'away-reading-actions';
        actions.style.cssText = 'display:flex;gap:6px;flex-wrap:wrap;';
        const names = [current.mode === 'holding' ? 'release' : 'hold'];
        if (current.record && typeof current.record.operation === 'string' && current.record.operation &&
            Number.isInteger(current.revision) && current.revision > 0)
          names.push('retry');
        for (const name of names) {
          const button = doc.createElement('button');
          button.type = 'button';
          button.className = 'away-action-btn';
          button.textContent = {hold:'Hold',release:'Release',retry:'Retry'}[name];
          button.setAttribute('data-away-action',name);
          button.addEventListener('click', () => { void act(name); });
          actions.append(button);
        }
        row.append(actions);
      }
      if (view.diagnostics.length) {
        const details = doc.createElement('details'), summary = doc.createElement('summary'), body = doc.createElement('pre');
        details.className = 'away-reading-details';
        summary.textContent = 'Source details';
        body.style.cssText = 'white-space:pre-wrap;overflow-wrap:anywhere;max-height:240px;overflow:auto;';
        body.textContent = view.diagnostics.join('\n\n');
        details.append(summary, body);
        row.append(details);
      }
      item.show(row);
      paintCaption();
    }
    async function poll() {
      const own = ++sequence;
      try {
        const answer = await read();
        if (own === sequence) {
          const view = readingView(answer);
          current = answer.data;
          paint(view);
        }
      } catch (error) {
        if (own === sequence) {
          current = null;
          paint({title:'Away status unavailable',lines:[String(error.message || error)],diagnostics:[]});
        }
      }
    }
    // @beacon[
    //   id=opc-pane@mountAwayMode.act,
    //   slice_labels=opc-away,opc-app-surface,
    //   kind=ast,
    //   comment=Send one explicit Hold/Release or genuine Retry using the latest successful shared operation/revision reading. Preserve the committed control receipt separately from a later status failure, show exact refusals or unknown replies, then read status once; never start a unit, retry automatically or declare report completion.,
    // ]
    async function act(name) {
      let request;
      try {
        request = controlRequest(name, current, name === 'retry' ? null : root.crypto?.randomUUID?.());
      } catch (error) {
        notice = 'Action not sent: ' + String(error.message || error);
        await poll();
        return;
      }
      try {
        const answer = await write(request.url, request.body);
        if (answer?.ok !== true) throw new Error(String(errorText(answer)));
        notice = answer.control?.revision != null
          ? 'Accepted control revision ' + answer.control.revision + '; this is not report completion.'
          : 'No new control row; the current status is shown below.';
        if (answer.status?.ok === false) notice += ' Later status unavailable: ' + errorText(answer.status);
      } catch (error) {
        notice = (error.refused ? 'Action refused: ' : 'Action reply not known: ') + String(error.message || error);
      }
      await poll();
    }
    function noteSend(reply) {
      notice = sendSummary(reply);
      void poll();
    }
    const controller = {...item,poll,act,noteSend};
    controllers.set(doc,controller);
    void poll();
    every(() => { if (doc.hidden !== true) return poll(); },POLL_MS);
    doc.addEventListener('visibilitychange', () => { if (doc.hidden !== true) void poll(); });
    return controller;
  }
  root.OCAwayMode = Object.freeze({ captureEmergency, takeEmergency, controlRequest, sendSummary, receivedSend, readingView, mountAwayMode, POLL_MS });
  if (typeof module === 'object' && module.exports) module.exports = root.OCAwayMode;
  else if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => mountAwayMode(document));
    else mountAwayMode(document);
  }
})(typeof window !== 'undefined' ? window : globalThis);
