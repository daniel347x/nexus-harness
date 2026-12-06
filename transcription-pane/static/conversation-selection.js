/* One descriptor, one recorded-role rule and one view-id grammar shared by the desktop and
 * the phone: D1 reads the server's recorded role facts only, never a label, title, CSS class
 * or Send claim, and U22's informative merge keeps a renewed conversation's known facts.
 * The owner (createConversationSelection) allocates an intent at each press and lets only the
 * latest one publish. No DOM, storage, network, timer, message or channel. */
(function (root) {
  'use strict';
  const ROLE_FIELDS = ['role', 'displayRole', 'ocRole', 'kind'];
  const PROGRAM = /^[A-Z0-9]{6}$/;
  const AGENT_SUFFIX = '/agent-';

  function plainObject(value) {
    return !!value && typeof value === 'object' && !Array.isArray(value);
  }

  function text(value) {
    return typeof value === 'string' && value !== '' ? value : null;
  }

  /* The server's Handler._binding_descriptor grammar: projection:sessionKey:scope:leaf. */
  function viewIdOf(identity) {
    const source = plainObject(identity) ? identity : {};
    if (!text(source.projection) || !text(source.sessionKey)) return null;
    return source.projection + ':' + source.sessionKey + ':' + (source.scope || '') + ':' + (source.leaf || '');
  }

  // @beacon[
  //   id=opc-conversation@roleFactsOf,
  //   slice_labels=opc-conversation,opc-pane,
  //   kind=ast,
  //   comment=The one D1 rule for both devices: the server's recorded role facts win, then the row's recorded role fields in order; no title, label, claim, capability or CSS class decides a role. An agent id or a subagent role is a subagent, and only role manager is a Manager.,
  // ]
  function roleFactsOf(facts) {
    if (!plainObject(facts)) return {role:'unknown', provenance:null, isManager:false, isMain:false};
    const recorded = plainObject(facts.roleFacts) ? facts.roleFacts : null;
    let role = null, provenance = null;
    if (recorded && text(recorded.role) && recorded.role !== 'unknown') {
      role = recorded.role;
      provenance = typeof recorded.provenance === 'string' ? recorded.provenance : null;
    } else {
      for (const field of ROLE_FIELDS) {
        if (text(facts[field]) && facts[field] !== 'unknown') {
          role = facts[field];
          provenance = typeof facts.roleSource === 'string' ? facts.roleSource : field;
          break;
        }
      }
    }
    if (role === null) {
      role = 'unknown';
      provenance = null;
    }
    if (text(facts.agentId) || role.toLowerCase() === 'subagent') role = 'subagent';
    const scopeLabel = facts.scopeLabel;
    return {
      role,
      provenance,
      isManager: role.toLowerCase() === 'manager',
      isMain: recorded && typeof recorded.isMain === 'boolean'
        ? recorded.isMain
        : !text(facts.agentId) && (scopeLabel === undefined || scopeLabel === null || scopeLabel === 'main'),
    };
  }

  function descriptorField(descriptor, field) {
    return Object.hasOwn(descriptor, field) && descriptor[field] !== undefined ? descriptor[field] : null;
  }

  // @beacon[
  //   id=opc-conversation@describe,
  //   slice_labels=opc-conversation,opc-pane,
  //   kind=ast,
  //   comment=One six-field descriptor: a server descriptor is taken as given with its role facts recomputed, a row gets the view id of its declared identity plus its recorded role, program and display-only title and label.,
  // ]
  function describe(facts, identity = {}) {
    const source = plainObject(facts) ? facts : {};
    const given = plainObject(source.descriptor) ? source.descriptor : null;
    if (given && text(given.sessionKey)) {
      return {
        viewId: descriptorField(given, 'viewId'),
        sessionKey: given.sessionKey,
        roleFacts: roleFactsOf({roleFacts: given.roleFacts}),
        program: descriptorField(given, 'program'),
        title: descriptorField(given, 'title'),
        label: descriptorField(given, 'label'),
      };
    }
    const who = plainObject(identity) ? identity : {};
    return {
      viewId: viewIdOf(who),
      sessionKey: who.sessionKey !== undefined ? who.sessionKey : null,
      roleFacts: roleFactsOf(source),
      program: typeof source.program === 'string' && PROGRAM.test(source.program) ? source.program : null,
      title: text(source.title),
      label: text(source.label),
    };
  }

  /* The titles that say nothing new: the session key's bare id and its agent id. */
  function bareTitles(sessionKey) {
    const values = new Set();
    if (!text(sessionKey)) return values;
    let body = sessionKey;
    const marks = [['cc-', 3], ['agy-', 4], ['ses_', 4]]
      .map(([mark, width]) => [body.indexOf(mark), width])
      .filter(([at]) => at >= 0)
      .sort((a, b) => a[0] - b[0]);
    if (marks.length) body = body.slice(marks[0][0] + marks[0][1]);
    const agent = body.indexOf(AGENT_SUFFIX);
    if (agent >= 0) {
      values.add(body.slice(agent + AGENT_SUFFIX.length));
      body = body.slice(0, agent);
    }
    if (body !== '') values.add(body);
    return values;
  }

  function copyDescriptor(descriptor) {
    if (!plainObject(descriptor)) return null;
    return {
      viewId: descriptor.viewId ?? null,
      sessionKey: descriptor.sessionKey ?? null,
      roleFacts: plainObject(descriptor.roleFacts) ? {...descriptor.roleFacts} : null,
      program: descriptor.program ?? null,
      title: descriptor.title ?? null,
      label: descriptor.label ?? null,
    };
  }

  /* U22's adoptRenewal rule: only informative facts replace known ones, and another
   * conversation's descriptor is never merged in. */
  function mergeDescriptor(old, fresh) {
    if (old == null && fresh == null) return null;
    if (old == null) return copyDescriptor(fresh);
    if (fresh == null) return copyDescriptor(old);
    const left = copyDescriptor(old), right = copyDescriptor(fresh);
    if (left.sessionKey !== null && right.sessionKey !== null && left.sessionKey !== right.sessionKey) return right;
    const merged = {...left};
    const freshRole = right.roleFacts && typeof right.roleFacts.role === 'string' ? right.roleFacts.role : 'unknown';
    if (freshRole !== 'unknown') merged.roleFacts = {...right.roleFacts};
    if (right.program !== null) merged.program = right.program;
    const bare = bareTitles(left.sessionKey ?? right.sessionKey);
    if (text(right.title) && !bare.has(right.title)) merged.title = right.title;
    if (right.viewId !== null) merged.viewId = right.viewId;
    if (text(right.label)) merged.label = right.label;
    if (left.sessionKey === null && right.sessionKey !== null) merged.sessionKey = right.sessionKey;
    return merged;
  }

  // @beacon[
  //   id=opc-conversation@createConversationSelection,
  //   slice_labels=opc-conversation,opc-pane,
  //   kind=ast,
  //   comment=One selection owner per shell: every press allocates an intent before any await and every continuation checks it, including descriptor presentation before reporting attachment, so a slow lookup never republishes an older conversation. A null view id never matches the same-view step. A view or Show never chooses the composer's Send target, and a Manager choice publishes its destination and revision in the press task.,
  // ]
  function createConversationSelection({resolveBinding, present, targetOwner, itemReader = null, clock = {now: () => Date.now()}} = {}) {
    const private_ = {seq:0, intent:null, lastPressAt:0, descriptor:null, binding:null, destination:null, selectionRevision:0, attached:new Map()};

    function begin(kind, target = null) {
      const intent = {id: ++private_.seq, kind, viewId: target?.viewId ?? null, at: clock.now()};
      private_.intent = intent;
      private_.lastPressAt = intent.at;
      return intent;
    }

    function current(intent) {
      return intent != null && private_.intent === intent;
    }

    function snapshot() {
      return {intent: private_.intent, descriptor: private_.descriptor, binding: private_.binding,
        destination: private_.destination, selectionRevision: private_.selectionRevision,
        lastPressAt: private_.lastPressAt, attached: [...private_.attached.keys()]};
    }

    async function chooseView(target, {readOnly = false, intent = null, reload = false} = {}) {
      if (!intent) intent = begin(readOnly ? 'readOnly' : 'view', target);
      else if (!current(intent)) return {outcome:'superseded', intent};
      if (!reload && target.viewId != null && private_.descriptor?.viewId === target.viewId && private_.attached.has(target.viewId))
        return {outcome:'attached', intent, descriptor: private_.descriptor, same:true};
      if (target.session) {
        private_.descriptor = describe(target.facts || target.session, target);
        private_.binding = null;
        const out = await present({phase:'open', intent, target, descriptor: private_.descriptor, readOnly, reload});
        if (!current(intent)) return {outcome:'superseded', intent};
        if (private_.descriptor.roleFacts.provenance === null && text(target.projection) && text(target.sessionKey)) {
          const r = await resolveBinding({projection: target.projection, sessionKey: target.sessionKey},
            {scope: target.scope, leaf: target.leaf});
          if (!current(intent)) return {outcome:'superseded', intent};
          if (r && r.outcome === 'ok') {
            private_.descriptor = mergeDescriptor(private_.descriptor, describe({descriptor: r.descriptor}));
            await present({phase:'descriptor', intent, target, descriptor: private_.descriptor});
            if (!current(intent)) return {outcome:'superseded', intent};
          }
        }
        return {outcome: out?.outcome || 'attached', intent, descriptor: private_.descriptor};
      }
      const r = await resolveBinding({projection: target.projection, sessionKey: target.sessionKey},
        {scope: target.scope, leaf: target.leaf});
      if (!current(intent)) return {outcome:'superseded', intent};
      if (!r || r.outcome !== 'ok')
        return {outcome: r && r.outcome === 'missing' ? 'missing' : 'unavailable', intent, error: r ? r.error : null};
      private_.descriptor = mergeDescriptor(describe(target.facts || {}, target), describe({descriptor: r.descriptor}));
      private_.binding = r.binding;
      const out = await present({phase:'open', intent, target, descriptor: private_.descriptor, binding: r.binding, readOnly, reload});
      if (!current(intent)) return {outcome:'superseded', intent};
      return {outcome: out?.outcome || 'attached', intent, descriptor: private_.descriptor};
    }

    function browseReadOnly(target, options = {}) {
      return chooseView(target, {...options, readOnly:true});
    }

    async function chooseManager(target, {intent = null, reload = false} = {}) {
      if (!target || !target.session) throw new TypeError('chooseManager needs a resident session');
      if (!intent) intent = begin('manager', target);
      else if (!current(intent)) return {outcome:'superseded', intent};
      private_.selectionRevision += 1;
      private_.destination = target;
      const selectionRevision = private_.selectionRevision;
      const opening = chooseView(target, {intent, reload});
      targetOwner.choose({intent, selectionRevision, target});
      const out = await opening;
      if (current(intent) && out && out.outcome !== 'superseded') targetOwner.settle?.({intent, selectionRevision, target});
      return out;
    }

    async function showItem({pressedAt = null, viewId = null, resident = null, locate = null, open = null, land} = {}) {
      if (Number.isFinite(pressedAt) && pressedAt < private_.lastPressAt) return {outcome:'superseded'};
      const intent = begin('show', {viewId});
      const hit = resident ? resident() : null;
      if (hit) {
        const landed = await land(hit, intent);
        return current(intent) ? {outcome: landed ? 'attached' : 'missing', intent} : {outcome:'superseded', intent};
      }
      const found = locate ? await locate(intent) : null;
      if (!current(intent)) return {outcome:'superseded', intent};
      if (!found) return {outcome:'missing', intent};
      await open(found, intent);
      if (!current(intent)) return {outcome:'superseded', intent};
      const landed = await land(found, intent);
      return current(intent) ? {outcome: landed ? 'attached' : 'missing', intent} : {outcome:'superseded', intent};
    }

    async function resolveExact(target, {intent = null} = {}) {
      if (!current(intent)) return {outcome:'superseded'};
      const r = await resolveBinding({projection: target.projection, sessionKey: target.sessionKey},
        {scope: target.scope, leaf: target.leaf});
      if (!current(intent)) return {outcome:'superseded'};
      return r && r.outcome === 'ok' ? {...r, descriptor: describe({descriptor: r.descriptor})} : r;
    }

    async function renewCurrentBinding(identity, scope, {intent = null} = {}) {
      const r = await resolveBinding(identity, scope);
      if (intent != null && !current(intent)) return {...r, superseded:true};
      if (r && r.outcome === 'ok' && private_.descriptor?.sessionKey === identity.sessionKey)
        private_.descriptor = mergeDescriptor(private_.descriptor, describe({descriptor: r.descriptor}));
      return r;
    }

    function attach(viewId, model) { private_.attached.set(viewId, model); }
    function detach(viewId) { private_.attached.delete(viewId); }
    function attached(viewId) { return private_.attached.get(viewId); }

    return {begin, current, snapshot, chooseView, browseReadOnly, chooseManager, showItem, resolveExact, renewCurrentBinding,
      attach, detach, attached};
  }

  const api = {viewIdOf, roleFactsOf, describe, mergeDescriptor, createConversationSelection};
  if (typeof module === 'object' && module.exports) module.exports = api;
  root.opcConversationSelection = api;
})(typeof globalThis !== 'undefined' ? globalThis : this);
