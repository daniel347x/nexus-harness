'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');

const { pane } = require('./pane-fixture.cjs');

const SID_OC = 'ses_ocmgr000001';
const SID_OC_OTHER = 'ses_ocmgr000002';
const SID_CLAUDE = 'cc-11111111-1111-4111-8111-111111111111';

const DIR_DEFAULT = '/srv/default';
const DIR_MANAGER = '/mnt/e/__daniel347x/__Dan_Root/__repos/manager-sessions';

const MODELS_REPLY_A = {
  schemaVersion: 1,
  backend: 'opencode',
  session: SID_OC,
  directory: DIR_DEFAULT,
  models: [
    {
      providerID: 'openai',
      id: 'gpt-6.1-sol',
      ref: 'openai/gpt-6.1-sol',
      name: 'GPT-6.1 Sol',
      variants: ['low', 'medium', 'high', 'xhigh'],
    },
    {
      providerID: 'openrouter',
      id: 'anthropic/claude-opus-5.5',
      ref: 'openrouter/anthropic/claude-opus-5.5',
      name: 'Claude Opus 5.5',
      variants: ['high', 'minimal'],
    },
    {
      providerID: 'openrouter',
      id: 'zai-org/glm-5.3',
      ref: 'openrouter/zai-org/glm-5.3',
      name: 'GLM 5.3',
      variants: [],
    },
  ],
};

const MODELS_REPLY_B = {
  schemaVersion: 1,
  backend: 'opencode',
  session: SID_OC_OTHER,
  directory: DIR_MANAGER,
  models: [
    {
      providerID: 'anthropic',
      id: 'claude-opus-5-5-mgr',
      ref: 'anthropic/claude-opus-5-5-mgr',
      name: 'Manager Opus 5.5',
      variants: ['medium', 'high', 'max'],
    },
    {
      providerID: 'openai',
      id: 'gpt-6.1-mgr',
      ref: 'openai/gpt-6.1-mgr',
      name: 'Manager Sol 6.1',
      variants: ['low', 'xhigh'],
    },
  ],
};

function jsonReply(body, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    text: async () => JSON.stringify(body),
    json: async () => body,
  };
}

function flush() { return new Promise(resolve => setImmediate(resolve)); }

function deferred() {
  let resolve, reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

function parseModelsQuerySid(url) {
  if (!url.startsWith('/api/opencode/models?')) return null;
  const params = new URLSearchParams(url.slice('/api/opencode/models?'.length));
  const keys = [...params.keys()];
  if (keys.length !== 1 || keys[0] !== 'id') return null;
  const sid = (params.get('id') || '').trim();
  return sid || null;
}

function buildRealOpenCodePane({ modelsHandler, switchHandler, roomSessions, sessionFetchHandler }) {
  const f = pane();
  // Exact index.html:168-169 initial controls: EMPTY #opencode-model and Default-only #opencode-variant.
  // ZERO manually injected model <option>s!
  f.el('opencode-model').replaceChildren();
  f.el('opencode-variant').replaceChildren(new f.ctx.Option('Default', ''));
  f.el('opencode-model-apply').disabled = false;

  const calls = [];
  f.ctx.fetch = async (url, options = {}) => {
    const parsedBody = options.body ? JSON.parse(options.body) : undefined;
    calls.push({ method: options.method || 'GET', url, body: parsedBody, signal: options.signal });
    if (url === '/api/opencode/models' || url.startsWith('/api/opencode/models?')) {
      const sid = parseModelsQuerySid(url);
      if (!sid) {
        return jsonReply({
          schemaVersion: 1,
          ok: false,
          status: 'schema',
          error: 'opencode models requires exact id query parameter',
        }, 400);
      }
      return modelsHandler(sid, options, url);
    }
    if (url === '/api/opencode/model') {
      return switchHandler(parsedBody, options);
    }
    if (url === '/api/v2/managers') {
      return jsonReply({ ok: true, available: true, managers: [] });
    }
    if (url.startsWith('/api/v2/sessions/')) {
      const sid = decodeURIComponent(url.slice('/api/v2/sessions/'.length).split('?')[0]);
      if (sessionFetchHandler) return sessionFetchHandler(sid, options);
      const sess = roomSessions.get(sid);
      if (!sess) return jsonReply({ ok: false, status: 'no_session_row', error: 'missing ' + sid }, 404);
      return jsonReply({ ok: true, session: sess, context: null, source: 'room', copy: 'live' });
    }
    throw new Error('unexpected fetch ' + url);
  };

  const extra = vm.runInContext(
    '({ loadAppModelCatalog, renderModelsFromCatalog, refreshSelectedSession, revokeManagerAuthority, selectedOpenCodeModelEntry })',
    f.ctx,
  );
  f.api.wire();
  return { f, calls, extra };
}

function openCodeManagerSession(id, overrides = {}) {
  return {
    id,
    runtime: 'opencode',
    role: 'manager',
    is_manager: true,
    seat: 'role:primary',
    holds_seat: true,
    is_primary: true,
    state: 'open',
    model: null,
    requested_model: null,
    effort: null,
    close_requested_at: null,
    title: 'OpenCode Manager ' + id,
    display_name: 'OpenCode Manager ' + id,
    ...overrides,
  };
}

for (const surface of ['opencode-effective', 'dictation-details-model']) {
  test(`Historical NULL effort is not a Default fact on #${surface}`, async () => {
    const roomSessions = new Map([
      [SID_OC, openCodeManagerSession(SID_OC, {
        requested_model: 'openai/gpt-6.1-sol',
        effort: null,
        title: 'Historical OpenCode Manager',
        display_name: 'Historical OpenCode Manager',
      })],
    ]);
    const { f, calls, extra } = buildRealOpenCodePane({
      roomSessions,
      modelsHandler: async (sid) => {
        assert.equal(sid, SID_OC);
        return jsonReply(MODELS_REPLY_A);
      },
      switchHandler: async () => { throw new Error('Historical readback must not switch models'); },
    });

    await extra.loadAppModelCatalog();
    await f.api.acceptOpenCodeManager(SID_OC);
    await flush();
    await flush();

    const text = f.el(surface).textContent;
    assert.match(text, /openai\/gpt-6\.1-sol · requested \(not engine-confirmed\)/);
    assert.doesNotMatch(text, /thinking Default/);
    assert.doesNotMatch(text, / · thinking /, 'An unrecorded effort is omitted, not inferred');
    assert.equal(f.el('dictation-details').dataset.state, 'recorded');
    assert.equal(calls.some(c => c.url === '/api/opencode/model'), false);
    assert.ok(calls.some(c => c.url === '/api/v2/sessions/' + SID_OC));
    assert.ok(calls.some(c => c.url === '/api/opencode/models?id=' + encodeURIComponent(SID_OC)));
  });
}

test('Real desktop OpenCode picker: selected-session lazy discovery from blank selects, per-model canonical variants, switch + truthful requested readback', async () => {
  const roomSessions = new Map([
    [SID_OC, openCodeManagerSession(SID_OC, { title: 'OpenCode Manager', display_name: 'OpenCode Manager' })],
  ]);

  const modelReqUrls = [];
  const switchPosts = [];
  const { f, extra } = buildRealOpenCodePane({
    roomSessions,
    modelsHandler: async (sid, _options, url) => {
      modelReqUrls.push(url);
      assert.equal(sid, SID_OC);
      return jsonReply(MODELS_REPLY_A);
    },
    switchHandler: async (body) => {
      switchPosts.push(body);
      roomSessions.set(SID_OC, {
        ...roomSessions.get(SID_OC),
        model: null,
        requested_model: body.model,
        effort: body.variant || null,
      });
      return jsonReply({
        schemaVersion: 1, ok: true, status: 'switched',
        model: body.model, effort: body.variant || null, nativeStatus: 204, result: null,
      });
    },
  });

  // Boot metadata loads real models.efforts from app_metadata.py — ZERO /api/opencode/models call yet.
  await extra.loadAppModelCatalog();
  assert.equal(modelReqUrls.length, 0, 'Page boot must NOT fetch /api/opencode/models before OpenCode Manager selection');

  // Selecting OpenCode Manager triggers non-blocking GET /api/opencode/models?id=<sid>.
  await f.api.acceptOpenCodeManager(SID_OC);
  await flush();
  await flush();

  assert.deepEqual(modelReqUrls, ['/api/opencode/models?id=' + encodeURIComponent(SID_OC)]);
  assert.equal(f.api.state.ocModelsForSid, SID_OC);
  const modelSel = f.el('opencode-model');
  const variantSel = f.el('opencode-variant');
  assert.deepEqual(
    modelSel.options.map(o => o.value),
    ['openai/gpt-6.1-sol', 'openrouter/anthropic/claude-opus-5.5', 'openrouter/zai-org/glm-5.3'],
  );

  // Selected model openai/gpt-6.1-sol has variants ['low','medium','high','xhigh'] (NOT 'max'!).
  assert.equal(modelSel.value, 'openai/gpt-6.1-sol');
  assert.deepEqual(variantSel.options.map(o => o.value), ['', 'low', 'medium', 'high', 'xhigh']);
  assert.match(f.el('opencode-effective').textContent, /Model readback unknown/);
  assert.equal(f.el('dictation-details-model').textContent, 'Model readback unknown');
  assert.equal(f.el('dictation-details').dataset.state, 'pending');

  // Firing #opencode-model onchange to openrouter/anthropic/claude-opus-5.5 filters out non-canonical 'minimal'.
  modelSel.value = 'openrouter/anthropic/claude-opus-5.5';
  assert.equal(typeof modelSel.onchange, 'function', '#opencode-model onchange must be wired');
  modelSel.onchange();
  assert.deepEqual(variantSel.options.map(o => o.value), ['', 'high']);

  // Firing onchange to zero-variant model resets #opencode-variant to Default ('') only.
  variantSel.value = 'high';
  modelSel.value = 'openrouter/zai-org/glm-5.3';
  modelSel.onchange();
  assert.deepEqual(variantSel.options.map(o => o.value), ['']);
  assert.equal(variantSel.value, '');

  // Select openai/gpt-6.1-sol + xhigh and submit via controlOpenCodeManager('model').
  modelSel.value = 'openai/gpt-6.1-sol';
  modelSel.onchange();
  variantSel.value = 'xhigh';
  await f.api.controlOpenCodeManager('model');
  await flush();

  assert.deepEqual(switchPosts[0], {
    targetRef: SID_OC,
    model: 'openai/gpt-6.1-sol',
    variant: 'xhigh',
  });
  assert.match(f.el('opencode-effective').textContent, /openai\/gpt-6\.1-sol · thinking xhigh · requested \(not engine-confirmed\)/);
  assert.equal(f.el('dictation-details-model').textContent, 'openai/gpt-6.1-sol · thinking xhigh · requested (not engine-confirmed)');
  assert.equal(f.el('dictation-details').dataset.state, 'recorded', 'Requested OpenCode state must be recorded, NEVER applied');

  // Submitting Default ('') omits variant field from POST /api/opencode/model.
  variantSel.value = '';
  await f.api.controlOpenCodeManager('model');
  await flush();
  assert.deepEqual(switchPosts[1], { targetRef: SID_OC, model: 'openai/gpt-6.1-sol' });
  assert.equal('variant' in switchPosts[1], false);
  assert.match(f.el('status').textContent, /OpenCode model switch requested: openai\/gpt-6\.1-sol · thinking Default/);
  assert.match(f.el('opencode-effective').textContent, /openai\/gpt-6\.1-sol · requested \(not engine-confirmed\)/);
  assert.equal(f.el('dictation-details-model').textContent, 'openai/gpt-6.1-sol · requested (not engine-confirmed)');
  assert.doesNotMatch(f.el('opencode-effective').textContent, / · thinking /);
  assert.doesNotMatch(f.el('dictation-details-model').textContent, / · thinking /);
  assert.equal(f.el('dictation-details').dataset.state, 'recorded');

  // Another session's late Room reply must not leak into either surface.
  f.api.state.roomSession = {
    id: SID_OC_OTHER, runtime: 'opencode', model: 'wrong/other-model', requested_model: 'wrong/other-model', effort: 'low',
  };
  f.api.renderTarget();
  f.api.paintDetailsSummary();
  assert.doesNotMatch(f.el('opencode-effective').textContent, /wrong\/other-model/);
  assert.match(f.el('opencode-effective').textContent, /openai\/gpt-6\.1-sol · requested \(not engine-confirmed\)/);
  assert.doesNotMatch(f.el('dictation-details-model').textContent, /wrong\/other-model/);
  assert.match(f.el('dictation-details-model').textContent, /openai\/gpt-6\.1-sol/);
  assert.equal(f.el('dictation-details').dataset.state, 'recorded');

  // Confirmed model readback remains distinct, with optional effort on the same Room path.
  for (const effort of [null, 'high']) {
    roomSessions.set(SID_OC, {
      ...roomSessions.get(SID_OC),
      model: 'openai/gpt-6.1-sol',
      effort,
    });
    await f.api.refreshRoomState(SID_OC);
    const expected = 'openai/gpt-6.1-sol' + (effort ? ' · thinking ' + effort : '') + ' · confirmed model';
    assert.equal(f.el('dictation-details-model').textContent, expected);
    assert.equal(f.el('opencode-effective').textContent, expected + ' · affects future calls, not a running call');
    assert.equal(f.el('dictation-details').dataset.state, 'applied');
  }
});

test('A-loaded -> adopt B while B discovery pending synchronously clears A catalog and blocks submitting A choices to B', async () => {
  const roomSessions = new Map([
    [SID_OC, openCodeManagerSession(SID_OC, { title: 'Manager A (default)' })],
    [SID_OC_OTHER, openCodeManagerSession(SID_OC_OTHER, { title: 'Manager B (manager-sessions)' })],
  ]);

  const pendingB = deferred();
  const switchPosts = [];
  const { f, extra } = buildRealOpenCodePane({
    roomSessions,
    modelsHandler: async (sid) => {
      if (sid === SID_OC) return jsonReply(MODELS_REPLY_A);
      if (sid === SID_OC_OTHER) return await pendingB.promise;
      throw new Error('unexpected sid ' + sid);
    },
    switchHandler: async (body) => {
      switchPosts.push(body);
      return jsonReply({
        schemaVersion: 1, ok: true, status: 'switched',
        model: body.model, effort: body.variant || null, nativeStatus: 204, result: null,
      });
    },
  });

  await extra.loadAppModelCatalog();
  await f.api.acceptOpenCodeManager(SID_OC);
  await flush();
  await flush();

  // Manager A's Location catalog is loaded and active.
  assert.equal(f.api.state.ocModelsForSid, SID_OC);
  assert.deepEqual(
    f.el('opencode-model').options.map(o => o.value),
    ['openai/gpt-6.1-sol', 'openrouter/anthropic/claude-opus-5.5', 'openrouter/zai-org/glm-5.3'],
  );
  assert.equal(f.el('opencode-model-apply').disabled, false);

  // Adopt Manager B while B's GET /api/opencode/models?id=SID_OC_OTHER stays pending.
  await f.api.acceptOpenCodeManager(SID_OC_OTHER);

  // IMMEDIATELY after adoption (before B resolves): A's catalog MUST be wiped from state and DOM.
  assert.equal(f.api.state.ocModels, null, 'Switching to B must synchronously clear A models');
  assert.equal(f.api.state.ocModelsForSid, null, 'Switching to B must synchronously clear ocModelsForSid');
  assert.equal(f.api.state.ocModelsLoading, true);
  assert.equal(extra.selectedOpenCodeModelEntry(), null);
  assert.deepEqual(f.el('opencode-model').options.map(o => o.text), ['Loading OpenCode models…']);
  assert.equal(f.el('opencode-model').value, '');
  assert.deepEqual(f.el('opencode-variant').options.map(o => o.value), ['']);
  assert.equal(f.el('opencode-model-apply').disabled, true, 'Apply must be disabled while B catalog is pending');

  // Even a direct programmatic controlOpenCodeManager('model') cannot submit A's choices to B while B is pending.
  await f.api.controlOpenCodeManager('model');
  assert.equal(switchPosts.length, 0, 'Must never submit A choices to B while B models are pending');

  // Now resolve B's distinct Location catalog -> B's models populate cleanly (zero A bleed).
  pendingB.resolve(jsonReply(MODELS_REPLY_B));
  await flush();
  await flush();
  assert.equal(f.api.state.ocModelsForSid, SID_OC_OTHER);
  assert.deepEqual(
    f.el('opencode-model').options.map(o => o.value),
    ['anthropic/claude-opus-5-5-mgr', 'openai/gpt-6.1-mgr'],
  );
  assert.equal(f.el('opencode-model').value, 'anthropic/claude-opus-5-5-mgr');
  assert.deepEqual(f.el('opencode-variant').options.map(o => o.value), ['', 'medium', 'high', 'max']);
  assert.equal(f.el('opencode-model-apply').disabled, false);

  // Submitting now posts Manager B's own Location model.
  f.el('opencode-variant').value = 'max';
  await f.api.controlOpenCodeManager('model');
  assert.deepEqual(switchPosts, [{
    targetRef: SID_OC_OTHER,
    model: 'anthropic/claude-opus-5-5-mgr',
    variant: 'max',
  }]);
});

test('A pending -> adopt B -> A late success, late error, and late finally never clobber or repaint B', async () => {
  const roomSessions = new Map([
    [SID_OC, openCodeManagerSession(SID_OC)],
    [SID_OC_OTHER, openCodeManagerSession(SID_OC_OTHER)],
  ]);

  // Subcase 1: A resolves LATE with success after B has already loaded.
  {
    const pendingA = deferred();
    let signalA = null;
    const { f, extra } = buildRealOpenCodePane({
      roomSessions,
      modelsHandler: async (sid, options) => {
        if (sid === SID_OC) { signalA = options.signal; return await pendingA.promise; }
        return jsonReply(MODELS_REPLY_B);
      },
      switchHandler: async () => jsonReply({ ok: true }),
    });
    await extra.loadAppModelCatalog();
    await f.api.acceptOpenCodeManager(SID_OC);
    await flush();
    assert.ok(signalA && signalA.aborted === false);

    await f.api.acceptOpenCodeManager(SID_OC_OTHER);
    assert.equal(signalA.aborted, true, 'Adopting B must abort A discovery');
    await flush();
    await flush();
    assert.equal(f.api.state.ocModelsForSid, SID_OC_OTHER);
    assert.deepEqual(f.el('opencode-model').options.map(o => o.value), ['anthropic/claude-opus-5-5-mgr', 'openai/gpt-6.1-mgr']);

    // A resolves late despite abort (simulating transport that resolved before observing abort).
    pendingA.resolve(jsonReply(MODELS_REPLY_A));
    await flush();
    await flush();
    assert.equal(f.api.state.ocModelsForSid, SID_OC_OTHER, 'Late A success must not replace B');
    assert.equal(f.api.state.ocModelsError, null);
    assert.equal(f.api.state.ocModelsLoading, false);
    assert.deepEqual(f.el('opencode-model').options.map(o => o.value), ['anthropic/claude-opus-5-5-mgr', 'openai/gpt-6.1-mgr']);
  }

  // Subcase 2: A rejects LATE with an error after B has already loaded.
  {
    const pendingA = deferred();
    const { f, extra } = buildRealOpenCodePane({
      roomSessions,
      modelsHandler: async (sid) => {
        if (sid === SID_OC) return await pendingA.promise;
        return jsonReply(MODELS_REPLY_B);
      },
      switchHandler: async () => jsonReply({ ok: true }),
    });
    await extra.loadAppModelCatalog();
    await f.api.acceptOpenCodeManager(SID_OC);
    await flush();

    await f.api.acceptOpenCodeManager(SID_OC_OTHER);
    await flush();
    await flush();
    assert.equal(f.api.state.ocModelsForSid, SID_OC_OTHER);

    pendingA.reject(new Error('late A transport failure'));
    await flush();
    await flush();
    assert.equal(f.api.state.ocModelsForSid, SID_OC_OTHER, 'Late A error must not wipe B');
    assert.equal(f.api.state.ocModelsError, null, 'Late A error must not set B error');
    assert.deepEqual(f.el('opencode-model').options.map(o => o.value), ['anthropic/claude-opus-5-5-mgr', 'openai/gpt-6.1-mgr']);
  }

  // Subcase 3: A settles LATE while B is STILL pending -> A's finally must NOT clear B's AbortController or repaint A.
  {
    const pendingA = deferred();
    const pendingB = deferred();
    const { f, extra } = buildRealOpenCodePane({
      roomSessions,
      modelsHandler: async (sid) => {
        if (sid === SID_OC) return await pendingA.promise;
        return await pendingB.promise;
      },
      switchHandler: async () => jsonReply({ ok: true }),
    });
    await extra.loadAppModelCatalog();
    await f.api.acceptOpenCodeManager(SID_OC);
    await flush();

    await f.api.acceptOpenCodeManager(SID_OC_OTHER);
    const abortForB = f.api.state.ocModelsAbort;
    assert.ok(abortForB, 'B request must hold active AbortController');

    pendingA.resolve(jsonReply(MODELS_REPLY_A));
    await flush();
    await flush();
    assert.equal(f.api.state.ocModelsAbort, abortForB, 'Late A finally must not clear B AbortController');
    assert.equal(f.api.state.ocModelsLoading, true);
    assert.equal(f.api.state.ocModelsForSid, null);
    assert.equal(f.el('opencode-model').value, '');

    pendingB.resolve(jsonReply(MODELS_REPLY_B));
    await flush();
    await flush();
    assert.equal(f.api.state.ocModelsForSid, SID_OC_OTHER);
    assert.equal(f.api.state.ocModelsAbort, null);
    assert.deepEqual(f.el('opencode-model').options.map(o => o.value), ['anthropic/claude-opus-5-5-mgr', 'openai/gpt-6.1-mgr']);
  }
});

test('Mismatched response data.session fails closed and never adopts foreign Location catalog', async () => {
  const roomSessions = new Map([
    [SID_OC_OTHER, openCodeManagerSession(SID_OC_OTHER)],
  ]);

  const { f, extra } = buildRealOpenCodePane({
    roomSessions,
    modelsHandler: async (sid) => {
      assert.equal(sid, SID_OC_OTHER);
      // Server erroneously returns Manager A's session ID & models in response to Manager B's request.
      return jsonReply(MODELS_REPLY_A, 200);
    },
    switchHandler: async () => { throw new Error('must not switch with mismatched catalog'); },
  });

  await extra.loadAppModelCatalog();
  await f.api.acceptOpenCodeManager(SID_OC_OTHER);
  await flush();
  await flush();

  assert.equal(f.api.state.ocModels, null, 'Mismatched data.session must never be stored');
  assert.equal(f.api.state.ocModelsForSid, null);
  assert.match(f.api.state.ocModelsError || '', /session mismatch/i);
  assert.equal(f.el('opencode-model').options[0].text, 'OpenCode models unavailable');
  assert.equal(f.el('opencode-model').value, '');
  assert.equal(f.el('opencode-model-apply').disabled, true);
  assert.match(f.el('opencode-observation').textContent, /OpenCode models unavailable:.*session mismatch/i);
});

test('Real desktop OpenCode picker: 404/503 unavailable recovery via same-session Refresh, 200 [], metadata error, error switch, departure clear, and late switch Room readback guard', async () => {
  const roomSessions = new Map([
    [SID_OC, openCodeManagerSession(SID_OC, { requested_model: 'openai/gpt-6.1-sol', effort: 'high' })],
    [SID_OC_OTHER, openCodeManagerSession(SID_OC_OTHER, { requested_model: 'anthropic/claude-opus-5-5-mgr', effort: 'max' })],
  ]);

  let mode = '503';
  let holdDeferred = null;
  let capturedSignal = null;
  let holdRoomReadForA = null;

  const { f, extra } = buildRealOpenCodePane({
    roomSessions,
    modelsHandler: async (sid, options) => {
      capturedSignal = options.signal;
      if (sid === SID_OC_OTHER) return jsonReply(MODELS_REPLY_B, 200);
      if (mode === '404_session') {
        return jsonReply({ schemaVersion: 1, ok: false, status: 'opencode_session_not_found', error: 'session missing' }, 404);
      }
      if (mode === '404_location') {
        return jsonReply({ schemaVersion: 1, ok: false, status: 'opencode_location_not_found', error: 'location gone' }, 404);
      }
      if (mode === '503_location') {
        return jsonReply({ schemaVersion: 1, ok: false, status: 'opencode_location_unavailable', error: 'missing location.directory' }, 503);
      }
      if (mode === '503') {
        return jsonReply({ schemaVersion: 1, ok: false, status: 'opencode_models_unavailable', error: 'daemon down' }, 503);
      }
      if (mode === 'empty') {
        return jsonReply({ schemaVersion: 1, backend: 'opencode', session: sid, directory: DIR_DEFAULT, models: [] }, 200);
      }
      if (mode === 'hold') {
        holdDeferred = deferred();
        return await holdDeferred.promise;
      }
      return jsonReply(MODELS_REPLY_A, 200);
    },
    switchHandler: async () => jsonReply({
      schemaVersion: 1, ok: false, status: 'opencode_switch_failed', error: 'Native 404 SessionNotFoundError',
    }, 404),
    sessionFetchHandler: async (sid) => {
      if (sid === SID_OC && holdRoomReadForA) {
        const d = holdRoomReadForA;
        holdRoomReadForA = null;
        return await d.promise;
      }
      const sess = roomSessions.get(sid);
      return jsonReply({ ok: true, session: sess, context: null, source: 'room', copy: 'live' });
    },
  });

  await extra.loadAppModelCatalog();
  await f.api.acceptOpenCodeManager(SID_OC);
  await flush();
  await flush();

  // 1. All rev 6 unavailable statuses render honest unavailable state and disable Apply.
  for (const [nextMode, expectedText] of [
    ['503', /daemon down/i],
    ['404_session', /session missing/i],
    ['404_location', /location gone/i],
    ['503_location', /missing location\.directory/i],
  ]) {
    mode = nextMode;
    await extra.refreshSelectedSession();
    await flush();
    await flush();
    assert.equal(f.api.state.ocModels, null);
    assert.equal(f.api.state.ocModelsForSid, null);
    assert.equal(f.el('opencode-model').options[0].text, 'OpenCode models unavailable');
    assert.equal(f.el('opencode-model').value, '');
    assert.equal(f.el('opencode-model-apply').disabled, true);
    assert.match(f.el('opencode-observation').textContent, expectedText);
  }

  // 2. Refresh state recovers on 200.
  mode = 'ok';
  await extra.refreshSelectedSession();
  await flush();
  await flush();
  assert.equal(f.api.state.ocModelsForSid, SID_OC);
  assert.equal(f.el('opencode-model').value, 'openai/gpt-6.1-sol');
  assert.equal(f.el('opencode-model-apply').disabled, false);

  // 3. Same-session Refresh keeps its own snapshot visible while loading, with Apply disabled, and refreshes on 200.
  mode = 'hold';
  const sameRefresh = extra.refreshSelectedSession();
  await flush();
  await flush();
  assert.equal(f.api.state.ocModelsLoading, true);
  assert.equal(f.api.state.ocModelsForSid, SID_OC);
  assert.equal(f.el('opencode-model').value, 'openai/gpt-6.1-sol', 'Same-session Refresh keeps its own snapshot while loading');
  assert.equal(f.el('opencode-model-apply').disabled, true, 'Apply must be disabled while Refresh is loading');
  holdDeferred.resolve(jsonReply(MODELS_REPLY_A, 200));
  await sameRefresh;
  await flush();
  await flush();
  assert.equal(f.api.state.ocModelsLoading, false);
  assert.equal(f.el('opencode-model-apply').disabled, false);

  // 4. Failed POST /api/opencode/model surfaces error visibly without claiming success.
  const resErr = await f.api.controlOpenCodeManager('model');
  assert.equal(resErr, undefined);
  assert.match(f.el('status').textContent, /OpenCode model switch failed/i);

  // 5. Legitimate 200 [] renders 'No OpenCode models available' and disables Apply.
  mode = 'empty';
  await extra.refreshSelectedSession();
  await flush();
  await flush();
  assert.equal(f.el('opencode-model').options[0].text, 'No OpenCode models available');
  assert.equal(f.el('opencode-model').value, '');
  assert.equal(f.el('opencode-model-apply').disabled, true);

  // 6. Metadata error return still renders honest Default-only variant state + notice.
  mode = 'ok';
  await extra.refreshSelectedSession();
  await flush();
  await flush();
  f.api.state.modelCatalog = null;
  f.api.state.modelCatalogError = 'metadata endpoint failed';
  extra.renderModelsFromCatalog();
  assert.deepEqual(f.el('opencode-variant').options.map(o => o.value), ['']);
  assert.match(f.el('opencode-observation').textContent, /Thinking levels unavailable/i);
  await extra.loadAppModelCatalog();

  // 7. Actual late switch Room readback for A completing after adopting B cannot adopt A or bleed into B's readback.
  const lateRoomA = deferred();
  holdRoomReadForA = lateRoomA;
  const pendingRoomA = f.api.refreshRoomState(SID_OC);
  await flush();
  await f.api.acceptOpenCodeManager(SID_OC_OTHER);
  await flush();
  await flush();
  assert.equal(f.api.state.ocManagerTarget.sessionId, SID_OC_OTHER);
  lateRoomA.resolve(jsonReply({
    ok: true,
    session: openCodeManagerSession(SID_OC, { requested_model: 'openai/gpt-6.1-sol', effort: 'low' }),
    context: null, source: 'room', copy: 'live',
  }));
  await pendingRoomA;
  await flush();
  assert.equal(f.api.state.ocManagerTarget.sessionId, SID_OC_OTHER, 'Late Room readback for A must not adopt A');
  assert.match(f.el('opencode-effective').textContent, /anthropic\/claude-opus-5-5-mgr · thinking max · requested/);
  assert.match(f.el('dictation-details-model').textContent, /anthropic\/claude-opus-5-5-mgr · thinking max · requested/);
  assert.doesNotMatch(f.el('opencode-effective').textContent, /gpt-6\.1-sol/);

  // 8. Leaving OpenCode aborts pending discovery AND synchronously clears state and DOM choices.
  await f.api.acceptOpenCodeManager(SID_OC);
  await flush();
  await flush();
  mode = 'hold';
  const pendingRefresh = extra.refreshSelectedSession();
  await flush();
  await flush();
  assert.ok(capturedSignal && capturedSignal.aborted === false, 'discovery fetch in flight');
  extra.revokeManagerAuthority();
  assert.equal(capturedSignal.aborted, true, 'leaving OpenCode must abort in-flight model discovery');
  assert.equal(f.api.state.ocModels, null, 'leaving OpenCode must clear state.ocModels');
  assert.equal(f.api.state.ocModelsForSid, null, 'leaving OpenCode must clear state.ocModelsForSid');
  assert.equal(f.el('opencode-model').value, '', 'leaving OpenCode must clear DOM model selection');
  assert.equal(f.el('opencode-model-apply').disabled, true);
  holdDeferred.resolve(jsonReply(MODELS_REPLY_A, 200));
  await pendingRefresh;
  await flush();
  assert.equal(f.api.state.ocManagerTarget, null);
  assert.equal(f.api.state.ocModels, null);
  assert.equal(f.api.state.ocModelsForSid, null);
});

test('Selecting a Claude Manager triggers ZERO /api/opencode/models fetches and clears prior OpenCode catalog', async () => {
  const roomSessions = new Map([
    [SID_OC, openCodeManagerSession(SID_OC)],
    [SID_CLAUDE, {
      id: SID_CLAUDE, runtime: 'claude', role: 'manager', is_manager: true,
      seat: 'role:primary', holds_seat: true, is_primary: true, state: 'open',
      model: 'anthropic/claude-opus-5-5', requested_model: 'anthropic/claude-opus-5-5', effort: 'high',
      close_requested_at: null, title: 'Claude Manager', display_name: 'Claude Manager',
    }],
  ]);
  const { f, calls, extra } = buildRealOpenCodePane({
    roomSessions,
    modelsHandler: async (sid) => jsonReply({ ...MODELS_REPLY_A, session: sid }, 200),
    switchHandler: async () => jsonReply({ ok: true }, 200),
  });
  await extra.loadAppModelCatalog();
  // First select Claude from clean boot -> zero /api/opencode/models calls.
  await f.api.acceptClaudeTarget(SID_CLAUDE, f.api.state.targetRevision, () => true);
  await flush();
  await flush();
  assert.equal(calls.filter(c => c.url.startsWith('/api/opencode/models')).length, 0);

  // Adopt OpenCode Manager (loads catalog), then switch back to Claude -> clears prior OpenCode catalog.
  await f.api.acceptOpenCodeManager(SID_OC);
  await flush();
  await flush();
  assert.equal(f.api.state.ocModelsForSid, SID_OC);
  const countBeforeClaude = calls.filter(c => c.url.startsWith('/api/opencode/models')).length;

  await f.api.acceptClaudeTarget(SID_CLAUDE, f.api.state.targetRevision, () => true);
  await flush();
  await flush();
  assert.equal(calls.filter(c => c.url.startsWith('/api/opencode/models')).length, countBeforeClaude);
  assert.equal(f.api.state.ocModels, null);
  assert.equal(f.api.state.ocModelsForSid, null);
  assert.equal(f.el('opencode-model').value, '');
});
