/* The phone main box's Refine/structure adapter. The page supplies its existing
 * settings/context/pin/request owners; the composer alone owns words and work.
 * Delivery is a separate retained-id adapter; these ports never own words.
 */
(function (root) {
  'use strict';
  const clone = value => value == null ? value : JSON.parse(JSON.stringify(value));

  // @beacon[
  //   id=opc-pane@createPhoneComposerAdapter,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=The phone composer's Refine and final-structure ports use existing settings context pin and provider owners. The core job's signal carries Cancel through context pins and inference; launch jobs carry their captured context Manager separately from launch settings. Structure delegates before parsing operations. No words store DOM write selection or Send owner.,
  // ]
  function createPhoneComposerAdapter(host, { refine = root.opcRefineCore, structure = root.opcStructure } = {}) {
    const call = host.call || (options => refine.callWithRetry(options));
    async function request(context) {
      const settings = host.resolve(), target = clone(host.refineTarget ? host.refineTarget(context) : context.to || host.target());
      const omit = host.noContext(), key = host.key(settings.provider);
      // These are the same page owners phoneRefine already uses. They are ports,
      // not replacement context readers or a second target/selection mechanism.
      const history = omit ? null : await host.context(target, settings, context);
      const native = target && (target.backend === 'claude' || target.backend === 'antigravity' || target.source === 'host');
      if (!omit && native) await host.validatePin(target, history, context);
      const doubt = refine.doubtedWords(context.job.passage, context.doubted);
      const parts = host.parts(settings);
      const payload = host.refineRequest(context.job.region, history?.text || '', host.boundaries(history), parts, doubt);
      const result = await call({ provider: settings.provider, model: settings.model, apiKey: key,
        thinking: settings.thinking, outputTokens: settings.outputTokens, system: payload.system,
        user: payload.user, anthropicUser: payload.anthropicUser, routerCache: true,
        cacheKey: omit ? 'no-context' : target?.backend === 'opencode'
          ? 'opencode:' + target.sessionId
          : (target?.backend === 'antigravity' ? 'antigravity:' : 'claude:') + (target?.executionId || target?.uuid), signal: context.signal });
      if (context.signal?.aborted) throw new Error('Refine cancelled');
      if (!omit && native) await host.validatePin(target, history, context);
      host.completed?.(result, settings, 'refine');
      return refine.unmarkDoubted(result.text.replace(/\s+$/, ''), doubt, context.job.passage);
    }
    async function finalStructure(context) {
      const target = clone(host.refineTarget ? host.refineTarget(context) : context.to || host.target());
      // Preserve structureRequest's existing context policy rather than introducing
      // a second reader or adding the ordinary Refine's pin gates to structure.
      const result = await host.structureRequest(context.pill, context.text, context.signal, { target });
      const ops = structure.parseOps(result.text);
      if (!ops) throw new Error('The structure answer was not a list of edits; words stay.');
      return ops;
    }
    return Object.freeze({
      refine: request,
      structure: finalStructure,
    });
  }
  root.opcPhoneComposer = Object.freeze({ create: createPhoneComposerAdapter });
  if (typeof module === 'object' && module.exports) module.exports = root.opcPhoneComposer;
})(typeof globalThis !== 'undefined' ? globalThis : this);
