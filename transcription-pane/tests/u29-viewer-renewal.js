/* P4.1: the existing source acquisition, with the phone's real model and painter. */
(async function u29ViewerRenewal() {
  'use strict';
  const F = U29Phone, H = ConversationHarness, report = F.caseRunner(F.environment([]));
  const compact = snapshot => ({modelId: snapshot.modelId, coverage: snapshot.coverage, epoch: snapshot.epoch,
    following: snapshot.following, anchor: snapshot.anchor, rows: snapshot.rows.map(row => [row.uuid, row.seq, row.nodeId]),
    draft: snapshot.draft, target: snapshot.target, selected: snapshot.selected, writes: snapshot.writes, errors: snapshot.errors});

  async function setup(id, source, variant = '') {
    const viewer = F.fixture({source, rows: 1290});
    if (source === 'host-stored') Object.assign(viewer.descriptor, {
      role: 'worker', displayRole: 'worker', title: 'A viewed host worker',
    });
    const managerSource = source === 'host-stored' ? 'opencode' : 'host-stored';
    const manager = F.fixture({source: managerSource, rows: 30, manager: true});
    if (variant === 'subagent') {
      viewer.descriptor.role = 'subagent';
      viewer.descriptor.parentUuid = manager.descriptor.uuid;
      viewer.descriptor.agentId = 'u29_agent';
      viewer.sessionKey = manager.sessionKey + '/agent-u29_agent';
    }
    const env = F.environment([viewer, manager]);
    if (managerSource === 'opencode') env.routes.set('/api/opencode/manager', q => ({
      schemaVersion: 1, backend: 'opencode', status: 'ready', id: q.id,
      target: {backend: 'opencode', sessionId: q.id, witness: 'b'.repeat(64)},
      capabilities: {send: true, context: true, control: true}, busy: false,
    }));
    if (variant === 'subagent') env.routes.set('/api/claude/subagents', () => ({
      schemaVersion: 1, backend: 'claude', status: 'complete', sessions: [F.copy(env.data(source).descriptor)], hasMore: false,
    }));
    const host = await F.mount(env, {id});
    await host.open(managerSource, {manager: true});
    await host.open(source);
    return {env, host, viewer, manager, source};
  }

  async function run(id, source, name, variant = '') {
    await report.run(id + (variant ? '-' + variant : ''), 'P4.1', name, async () => {
      const {env, host, viewer} = await setup(id + variant, source, variant);
      try {
        if (source === 'history') {
          for (let press = 0; press < 6; press++) await host.earlier();
          await host.place(641);
        } else {
          await host.whole();
          await host.place(41);
        }
        let before = host.snapshot();
        const chat = host.chat(), oldNodes = [...chat.rows.values()].map(row => row.node);
        const gap = F.serviceGap(host, {
          handles: source === 'host-stored' || source === 'host-replay',
          trigger: source === 'history' ? 'earlier' : 'read',
        });
        // History discovers its changed epoch on the requested missing-end page.
        // That user's scroll, not the pre-scroll viewport, is the held reading point.
        if (source === 'history') before = host.snapshot();
        const during = await F.heldGap(host, gap), heldNodes = oldNodes.every(element => element.isConnected);
        const after = await F.completeGap(host, gap), noBlank = !host.mutations.slice(gap.mutationsAt).some(value => value.type === 'empty');
        return {passed: heldNodes && noBlank && host.chat() === chat && F.sameSurvivors(before, after) &&
          F.held(before.anchor, after.anchor) && !after.following &&
          before.selected === after.selected && before.target === after.target && before.draft === after.draft &&
          before.writes === after.writes && (source !== 'history' || chat.model?.snapshot().delta === null),
        detail: {before: compact(before), held: compact(during), after: compact(after), heldNodes, noBlank,
          reads: host.reads().slice(gap.readsAt).map(request => ({id: request.id, query: request.query, status: request.status})),
          fixtureSha256: await H.hashFixture(viewer)}};
      } catch (error) {
        const viewing = host.api.state.viewing;
        return {passed: false, detail: {error: String(error.stack || error),
          viewing: viewing && {source: viewing.source, uuid: viewing.uuid, parentUuid: viewing.parentUuid,
            agentId: viewing.agentId, sessionRef: viewing.sessionRef, retryAt: viewing.retryAt},
          status: host.el('read-status').textContent,
          requests: env.wire.requests.slice(-30).map(request => ({
            path: request.path, query: request.query, status: request.status, error: request.error,
          }))}};
      } finally { await env.dispose(); }
    });
  }

  async function unavailable() {
    await report.run('U29-V05', 'P4.1', 'An unlisted Claude viewer keeps its model and rows while the existing 10 s acquisition retry runs', async () => {
      const {env, host} = await setup('unlisted-viewer', 'host-stored');
      try {
        await host.whole();
        await host.place(41);
        const before = host.snapshot(), chat = host.chat(), oldNodes = [...chat.rows.values()].map(row => row.node);
        const at = env.wire.requests.length;
        env.routes.set('/api/claude/sessions', q => q.role ? null : ({
          schemaVersion: 1, backend: 'claude', status: 'complete', sessions: [], hasMore: false,
        }));
        env.wire.renew('host-stored');
        await host.read();
        await host.until(() => host.api.state.viewing.retryAt > host.clock.Date.now(), 'the existing unlisted-viewer retry is scheduled');
        const failed = host.snapshot(), retryAt = host.api.state.viewing.retryAt;
        const scans = () => env.wire.requests.slice(at).filter(request =>
          request.path === '/api/claude/sessions' && !request.query.role);
        const firstScans = scans().length;
        const retryDelay = retryAt - scans()[0].at;
        await host.advance(Math.max(0, retryAt - host.clock.Date.now() - 1));
        const paced = scans().length === firstScans;
        const held = host.chat() === chat && oldNodes.every(element => element.isConnected) && F.sameSurvivors(before, host.snapshot());
        env.routes.delete('/api/claude/sessions');
        await host.advance(1);
        await host.tick();
        await host.until(() => host.chat()?.loaded && host.chat()?.fileEpoch === env.data('host-stored').epoch &&
          !host.chat()?.model?.snapshot().renewal && !host.chat()?.swap && !host.chat()?.paintDue,
        'the same listed viewer repairs', {ticks: true});
        const after = host.snapshot();
        return {passed: firstScans > 0 && retryDelay >= 10000 && retryDelay < 11000 &&
          paced && held && host.chat() === chat && F.sameSurvivors(before, after) &&
          F.held(before.anchor, after.anchor) && !after.following &&
          before.target === after.target && before.draft === after.draft && scans().length > firstScans,
        detail: {before: compact(before), unavailable: compact(failed), after: compact(after),
          paced, held, retryAt, retryDelay, firstScans, scans: scans().map(request => ({at: request.at, query: request.query}))}};
      } finally { await env.dispose(); }
    });
  }

  try {
    await run('U29-V01', 'opencode', 'An OpenCode viewer index renewal keeps every loaded survivor and its anchor');
    await run('U29-V02', 'history', 'A re-archived History epoch repairs the loaded range without a blank or a live delta');
    await run('U29-V03', 'host-stored', 'A host Claude viewer keeps its rows while the existing acquisition reissues handles');
    await run('U29-V04', 'host-replay', 'A native transcript viewer renews its loaded range in place', 'native');
    await run('U29-V04', 'host-replay', 'A native subagent viewer renews through its parent and agent identity', 'subagent');
    await unavailable();
  } catch (error) {
    report.record('U29-viewer-fixture', 'P4.1', 'The viewer fixture completes its declared trace', false, {error: String(error.stack || error)});
  }
  report.finish();
})();
