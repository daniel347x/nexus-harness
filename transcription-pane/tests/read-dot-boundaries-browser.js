/* U25 P5.71–P5.73. Adapted from the membership arm at 888de828.
 * Actual pages and C13 transport; no global geometry or text setter instrumentation. */
(async () => {
  'use strict';
  const checks = [], evidence = {sources: [], cases: [], environment: {
    userAgent: navigator.userAgent, devicePixelRatio, scale: visualViewport.scale,
  }};
  const record = (name, passed, detail) => checks.push({name, passed: !!passed, detail});
  const hash = async value => [...new Uint8Array(await crypto.subtle.digest('SHA-256',
    new TextEncoder().encode(value)))].map(byte => byte.toString(16).padStart(2, '0')).join('');
  const read = async name => {
    const response = await fetch(name);
    if (!response.ok) throw Error('Fixture asset missing: ' + name);
    const value = await response.text();
    evidence.sources.push({name, sha256: await hash(value)});
    return value;
  };
  const between = (text, start, end) => {
    const a = text.indexOf(start), b = text.indexOf(end, a + start.length);
    if (a < 0 || b < 0) throw Error('Fixture selection seam changed: ' + start);
    return text.slice(a, b);
  };
  const tail = " keeps the reading place and head boxes when a row's ● is first painted";

  async function membershipBoundary() {
    const harness = await read('conversation-harness-browser.js');
    const prefix = between(harness, "  'use strict';", '  async function measureConversationWindow()');
    const mounting = between(harness, '  async function mountConversationShell(',
      '\n  // @beacon[\n  //   id=opc-pane-tests@checkMessageDoubleTap,');
    // Keep the original helper's non-strict evaluation boundary. The actual
    // helper is reused, not reimplemented or made stricter by this wrapper.
    const run = new Function('runBoundary', 'return (async()=>{\n' + prefix + mounting +
      '\nreturn runBoundary({H,mountConversationShell,errors});\n})();');
    await run(async ({H, mountConversationShell, errors}) => {
      const selectedSource = new URLSearchParams(location.search).get('source');
      for (const source of ['host-stored', 'history'].filter(value => !selectedSource || value === selectedSource)) {
        const data = H.makeScaleFixture({source, rows: 244, seed: 'p210-independent-held-pages'});
        Object.assign(data.descriptor, {realRole: 'manager', host: {role: 'manager'}});
        for (const event of data.events) {
          if (event.kind === 'assistant' && event.text) Object.assign(event,
            {semanticKind: 'assistant', prose: {availability: 'stored', hasProse: true}});
          if (event.kind === 'user') Object.assign(event,
            {semanticKind: 'user', prose: {availability: 'stored', hasProse: true}});
        }
        data.events[185].text = Array.from({length: 45}, (_, i) =>
          'Held paragraph ' + i + '. These selected words remain in the same native range.').join('\n\n');
        data.events[185].textBytes = H.bytes(data.events[185].text);
        const reader = H.makeReader({fixtures: [data], origin: location.origin});
        const markKey = 'round-reads:' + data.sessionKey;
        reader.marks.set(markKey, {revision: 7, entries: {
          [data.events[185].star.key]: {read: true, at: 1},
          [data.events[181].star.key]: {read: false, at: 2},
        }});
        const heldOutlines = ['provisional-outline', 'current-outline'];
        if (source === 'host-stored') for (const name of heldOutlines) reader.plan({id: name,
          path: '/api/claude/events', lean: true, hold: true});
        const actor = await mountConversationShell({device: 'desktop', id: 'first-membership-' + source, reader});
        const detail = {source, pages: [], fixture: await H.hashFixture(data),
          observation: 'Resident head rectangles are sampled before and after each older page. A forwarding readReplies wrapper also snapshots newly mounted heads before the late recount first paints their dots. No native getter, setter, scheduler or scroll method is patched.'};
        evidence.cases.push(detail);
        let restoreReplies;
        try {
          await actor.dispatch({type: 'open', source});
          await actor.dispatch({type: 'markRefresh'});
          const {w, d, api} = actor, viewport = d.getElementById('history-viewport');
          const host = d.getElementById('history-events'), row = api.state.rows.get(data.events[185].recordRef);
          const line = row.prose.querySelectorAll('p')[10], selection = w.getSelection(), range = d.createRange();
          const frames = async () => { for (let i = 0; i < 2; i++) await new Promise(resolve => w.requestAnimationFrame(resolve)); };
          api.setFollow(false, {byScroll: true});
          viewport.scrollTop += line.getBoundingClientRect().top -
            (viewport.getBoundingClientRect().top + viewport.clientHeight / 2);
          viewport.dispatchEvent(new w.Event('scroll'));
          await frames();
          range.setStart(line.firstChild, 5); range.setEnd(line.firstChild, 25);
          selection.removeAllRanges(); selection.addRange(range);
          d.dispatchEvent(new w.Event('selectionchange'));
          const words = selection.toString(), before = line.getBoundingClientRect().top;
          const nativeRange = selection.getRangeAt(0), anchorNode = selection.anchorNode;
          const markBefore = JSON.stringify([...reader.marks]), postsBefore = reader.requests.filter(q => q.method === 'POST').length;
          const outline = () => [...(api.state.outlines?.values() || [])].map(o => ({
            reading: !!o.reading, failed: !!o.failed, end: o.end, hasView: !!o.view,
          }));
          detail.initial = {before, coverage: api.conversationSnapshot().coverage,
            roundsShown: !!api.state.roundsShown, outline: outline(), readKeyCount: api.state.readKeys?.size,
            words, marks: JSON.parse(markBefore)};
          const prepared = !selection.isCollapsed && !api.state.roundsShown &&
            !api.state.readKeys?.has(data.events[137].star.key) &&
            w.opcMarks.kind('round-reads').explicit(data.events[185].star.key)?.read === true &&
            (source === 'history' ? !api.state.outlines?.size : outline().some(o => o.reading));
          record('U25 first-learned prerequisite · ' + source, prepared, detail.initial);
          if (!prepared) throw Error('The first-learned fixture did not hold the current outline.');
          // Page insertion deliberately moves old rows in document coordinates.
          // The head oracle compares each box in its own row coordinate system,
          // while the selected paragraph is compared in viewport coordinates.
          const rect = (node, root) => {
            const r = node.getBoundingClientRect(), p = root.getBoundingClientRect();
            return {left: r.left - p.left, top: r.top - p.top, width: r.width, height: r.height};
          };
          const heads = () => [...api.state.rows.values()].map(view => ({
            key: view.key, node: view.node, label: view.label, dot: view.rail?.read || view.read,
            hadDot: !!(view.rail?.read || view.read) && !(view.rail?.read || view.read).hidden &&
              ['●', '○'].includes((view.rail?.read || view.read).textContent),
            boxes: [view.label, ...view.label.querySelectorAll('.opc-rail-slot')].map(n => rect(n, view.node)),
          }));
          // Newly inserted rows did not exist at the pre-page snapshot. Capture
          // their actual mounted heads at the existing pure read-key projection,
          // before its result is adopted and paintReads runs. Forward exactly
          // once, preserving both this and the result; no callback trace is an oracle.
          let pageHeads = null;
          const seen = w.opcSeenLatest;
          w.opcSeenLatest = Object.freeze({...seen, readReplies(...args) {
            if (pageHeads) for (const snapshot of heads())
              if (!pageHeads.has(snapshot.key)) pageHeads.set(snapshot.key, snapshot);
            return seen.readReplies.apply(this, args);
          }});
          restoreReplies = () => { w.opcSeenLatest = seen; };
          const pages = source === 'host-stored' ? [
            ['U25 P5.72 a live outline still reading' + tail, false],
            ['U25 P5.73 a live outline that failed' + tail, true],
          ] : [['U25 P5.71 History before its Rounds list opens' + tail, false]];
          for (const [name, failed] of pages) {
            if (failed) {
              for (const id of heldOutlines) reader.release(id, {fail: 'The fixture outline read failed.'});
              await frames();
            }
            const boundaryReady = source === 'history' ? !api.state.outlines?.size :
              failed ? outline().some(o => o.failed && !o.reading && o.end === 0 && !o.hasView) :
                outline().some(o => o.reading && !o.hasView);
            if (!boundaryReady) throw Error('The current outline no longer matches the scheduled boundary.');
            const previous = [...host.children], lo = api.conversationSnapshot().coverage.lo;
            pageHeads = new Map(heads().map(snapshot => [snapshot.key, snapshot]));
            await api.loadOlder(); await frames();
            const headBefore = [...pageHeads.values()]; pageHeads = null;
            const after = [...host.children], now = line.getBoundingClientRect().top;
            const retained = previous.every((node, index) => node.isConnected &&
              (index === 0 || after.indexOf(previous[index - 1]) < after.indexOf(node)));
            const statePreserved = row.node.isConnected && api.state.rows.get(data.events[185].recordRef) === row &&
              retained && !api.state.follow && !selection.isCollapsed && selection.toString() === words &&
              selection.getRangeAt(0) === nativeRange && selection.anchorNode === anchorNode &&
              selection.anchorOffset === 5 && selection.focusOffset === 25 &&
              JSON.stringify([...reader.marks]) === markBefore &&
              reader.requests.filter(q => q.method === 'POST').length === postsBefore;
            const headChanges = headBefore.map(old => {
              const view = api.state.rows.get(old.key);
              const boxes = view && [view.label, ...view.label.querySelectorAll('.opc-rail-slot')].map(n => rect(n, view.node));
              const dot = view?.rail?.read || view?.read;
              return {key: old.key, firstPainted: !old.hadDot && !!dot && !dot.hidden && ['●', '○'].includes(dot.textContent),
                sameNode: view?.node === old.node && view?.label === old.label,
                before: old.boxes, after: boxes, equal: JSON.stringify(old.boxes) === JSON.stringify(boxes)};
            });
            const firstPainted = headChanges.filter(h => h.firstPainted);
            const page = {before, after: now, movement: now - before, statePreserved,
              previousLo: lo, coverage: api.conversationSnapshot().coverage, outline: outline(),
              roundsShown: !!api.state.roundsShown, words: selection.toString(),
              postDelta: reader.requests.filter(q => q.method === 'POST').length - postsBefore,
              readKeyCount: api.state.readKeys?.size, firstPainted: firstPainted.length, headChanges};
            detail.pages.push(page);
            // Both the first-painted census and every resident head are checked:
            // a no-dot page or a replaced row cannot provide a vacuous geometry pass.
            record(name, now === before && statePreserved && page.coverage.lo < lo &&
              !page.roundsShown && firstPainted.length > 0 &&
              headChanges.every(h => h.sameNode && h.equal), page);
          }
          detail.requests = reader.requests;
          detail.errors = [...errors];
          record('U25 first-learned actual-page errors · ' + source, errors.length === 0, {errors});
        } finally {
          restoreReplies?.();
          actor.dispose();
        }
      }
    });
  }
  try {
    await membershipBoundary();
  } catch (error) {
    record('U25 first-learned fixture failed', false, {failureKind: 'fixture failure', error: String(error.stack || error)});
  } finally {
    window.testResults = {passed: checks.filter(c => c.passed).length,
      failed: checks.filter(c => !c.passed).length, checks, evidence};
    document.body.dataset.testPassed = String(testResults.failed === 0 && checks.length > 0);
    document.getElementById('results').textContent = JSON.stringify(testResults, null, 2);
  }
})();
