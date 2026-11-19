// One catalog presentation for Manager launches and existing Manager controls. Model ids and
// thinking variants remain the real OpenCode catalog's; labels never change the execution route.
(function (root) {
  'use strict';
  const mounted = new WeakMap(), RECENTS = 12;
  const PLANS = Object.freeze({
    openai: 'ChatGPT subscription',
    'kimi-code-plan-global': 'Kimi Code subscription',
    'zai-coding-plan': 'z.ai GLM subscription',
    xai: 'Grok subscription',
    'opencode-go': 'OpenCode Go subscription',
    'ollama-cloud': 'Ollama Cloud subscription',
    commandcode: 'Command Code subscription',
    opendesign: 'Open Design subscription',
  });
  const key = model => model ? model.providerID + '/' + model.id : '';
  const markKey = model => 'model:' + key(model);
  const label = model => (model.name || model.id) + ' · ' +
    (PLANS[model.providerID] ? PLANS[model.providerID] + ' · ' : model.providerID === 'openrouter' ? 'API / cash · ' : '') +
    model.providerID;
  const levels = model => Array.isArray(model?.variants) ? model.variants.map(v => typeof v === 'string' ? v : v.id) :
    Object.keys(model?.variants || {});

  // @beacon[
  //   id=opc-pane@modelPickerRows,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=Pure catalog ordering and case-insensitive provider model and subscription-label filtering: saved then twelve recent models then ChatGPT and other subscription providers then the remaining providers; original indexes and ids never change and future catalog releases are admitted automatically.,
  // ]
  function rows(models, entries = {}, query = '') {
    const words = query.trim().toLocaleLowerCase().split(/\s+/).filter(Boolean);
    const all = (models || []).map((model, index) => ({model, index, key: key(model), label: label(model),
      mark: entries[markKey(model)] || {}}));
    const recent = new Set(all.filter(r => r.mark.usedAt > 0)
      .sort((a, b) => b.mark.usedAt - a.mark.usedAt || a.key.localeCompare(b.key)).slice(0, RECENTS).map(r => r.key));
    for (const row of all) {
      row.rank = row.mark.pinned ? 0 : recent.has(row.key) ? 1 : row.model.providerID === 'openai' ? 2 :
        PLANS[row.model.providerID] ? 3 : 4;
      row.group = row.rank === 0 ? '★ Saved models' : row.rank === 1 ? 'Recent models' :
        PLANS[row.model.providerID] || row.model.providerID;
    }
    return all.filter(r => words.every(word => (r.key + ' ' + r.label).toLocaleLowerCase().includes(word)))
      .sort((a, b) => a.rank - b.rank ||
        (a.rank === 1 ? b.mark.usedAt - a.mark.usedAt : 0) ||
        (a.rank >= 3 ? a.model.providerID.localeCompare(b.model.providerID) : 0) ||
        // New subscription GPT releases precede older ones, without a model allowlist.
        (a.model.providerID === 'openai' && b.model.providerID === 'openai' ?
          b.model.id.localeCompare(a.model.id, undefined, {numeric: true}) :
          a.label.localeCompare(b.label, undefined, {numeric: true})) || a.key.localeCompare(b.key));
  }
  function sharedStore() { return root.opcMarks?.kind('model-choices') || null; }
  function remember(model) {
    if (!model?.providerID || !model.id) return;
    // Preference failures never hold a launch or change its receipt.
    try { void sharedStore()?.set(markKey(model), {used: true, ...(model.variant ? {variant: model.variant} : {})}); }
    catch (error) { console.warn('Model history was not saved', error); }
  }

  // @beacon[
  //   id=opc-pane@mountModelPicker,
  //   slice_labels=opc-pane,opc-marks,
  //   kind=ast,
  //   comment=Mounts a filter and permanent save button around an existing native model select on phone or desktop; the marks layer shares pins last uses and thinking choices across devices. Reordering preserves original option values and explicit picks; filtering never silently selects a different model or changes thinking.,
  // ]
  function mount(select, {optionValue = (model) => key(model), changed = () => {}, store = sharedStore()} = {}) {
    if (!select) return null;
    if (mounted.has(select)) return mounted.get(select);
    const doc = select.ownerDocument, parent = select.parentNode;
    const tools = doc.createElement('div'), filter = doc.createElement('input'), save = doc.createElement('button');
    const count = doc.createElement('small');
    tools.className = 'oc-model-tools'; count.className = 'oc-model-count';
    filter.type = 'search'; filter.id = select.id + '-filter';
    filter.placeholder = 'Filter: GPT, Sol, subscription, provider…';
    filter.autocomplete = 'off'; filter.setAttribute('aria-label', 'Filter OpenCode models');
    filter.title = 'Filter by provider, model name or subscription route. A route label does not guarantee model entitlement on every login.';
    save.type = 'button'; save.id = select.id + '-save';
    tools.append(filter, save); parent.insertBefore(tools, select); parent.insertBefore(count, select.nextSibling);
    let models = [], chosen = '', explicit = false, interacted = false, error = '', signature = '';
    const entries = () => store?.entries() || {};
    const selected = () => models.find((m, i) => String(optionValue(m, i)) === select.value) || null;
    function paint(keepSelection = true) {
      const listed = rows(models, entries(), filter.value), previous = selected();
      if (keepSelection && previous) chosen = key(previous);
      if (!explicit && !interacted && !filter.value) chosen = listed[0]?.key || '';
      if (!chosen && !filter.value) chosen = listed[0]?.key || '';
      const next = JSON.stringify(listed.map(r => [r.key, r.group, r.label])) + '#' + chosen;
      if (next !== signature) {
        select.replaceChildren();
        let group = null, groupName = '';
        const chosenVisible = listed.some(r => r.key === chosen);
        if (!chosenVisible) {
          const empty = doc.createElement('option'); empty.value = '';
          empty.textContent = listed.length ? 'Choose a matching model' : 'No models match this filter';
          select.append(empty);
        }
        for (const row of listed) {
          if (row.group !== groupName) {
            group = doc.createElement('optgroup'); group.label = groupName = row.group; select.append(group);
          }
          const option = doc.createElement('option'); option.value = String(optionValue(row.model, row.index));
          option.textContent = row.label; option.dataset.key = row.key; group.append(option);
        }
        const hit = listed.find(r => r.key === chosen);
        select.value = hit ? String(optionValue(hit.model, hit.index)) : '';
        signature = next;
      }
      const model = selected(), pinned = !!(model && entries()[markKey(model)]?.pinned);
      save.textContent = pinned ? '★ Saved' : '☆ Save';
      save.setAttribute('aria-pressed', String(pinned)); save.disabled = !model;
      save.title = pinned ? 'Remove this model from Saved models' : 'Keep this model at the top permanently';
      count.textContent = error || listed.length + ' models' + (filter.value ? ' match' : ' · saved and recent first');
    }
    filter.addEventListener('input', () => { interacted = true; signature = ''; paint(); changed({filter: true}); });
    filter.addEventListener('keydown', event => { if (event.key === 'Enter') event.preventDefault(); });
    select.addEventListener('change', () => {
      interacted = true; chosen = key(selected()); error = ''; paint();
    }, true);
    save.addEventListener('click', async () => {
      const model = selected(); if (!model) return;
      interacted = true;
      if (!store) { error = 'Saving models needs the pane server update.'; paint(); return; }
      const ok = await store.set(markKey(model), {pinned: !entries()[markKey(model)]?.pinned});
      error = ok ? '' : 'Model was not saved: ' + (store.error?.() || 'pane server update or connection needed');
      paint();
    });
    store?.subscribe(() => {
      const before = select.value; paint();
      // A cold shared preference can choose the recent default before any deliberate interaction.
      if (before !== select.value || (!explicit && !interacted)) changed({default: true});
    });
    const api = {
      update(nextModels, model = null) {
        const current = selected();
        if (!model && current && key(current) !== chosen) { chosen = key(current); interacted = true; }
        models = nextModels || [];
        if (model) { chosen = key(model); explicit = true; }
        paint(false);
      },
      preferredVariant() {
        const model = selected(), entry = model && entries()[markKey(model)], variant = entry?.variant;
        if (!entry || !('usedAt' in entry)) return null;
        return !variant ? '' : levels(model).includes(variant) ? variant : null;
      },
      resetFilter() { filter.value = ''; signature = ''; paint(); },
      hold() { interacted = true; },
      canDefault: () => !explicit && !interacted,
      selected, filter, save, count,
    };
    mounted.set(select, api);
    return api;
  }
  const api = {rows, key, label, levels, mount, get: select => mounted.get(select), remember, PLANS};
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  root.opcModelPicker = api;
})(typeof window !== 'undefined' ? window : globalThis);
