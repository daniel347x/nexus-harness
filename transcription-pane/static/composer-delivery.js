/* The real phone Send adapters. The pill owns its words, captured destination and
 * retained id; the existing servers own their durable native receipt mechanisms.
 * No browser Send journal, duplicate text store, content deduplication or retry prompt.
 */
(function(root) {
  'use strict';
  const backend = t => t?.backend === 'opencode' || t?.source === 'opencode' ? 'opencode' :
    t?.backend === 'antigravity' || (typeof t?.executionId === 'string' && t.executionId.startsWith('agy-')) ? 'antigravity' : 'claude';
  const identity = t => ({schemaVersion:1,backend:backend(t) === 'antigravity' ? 'antigravity' : 'claude',targetRef:t.targetRef,executionId:t.executionId,generation:t.generation});
  const query = (t, extra={}) => { const {schemaVersion,backend,...fields}=identity(t); return new URLSearchParams({...fields,...extra}); };
  // The six exact receipt fields and safe queued-steer rule are phoneApplyReceipt's
  // existing rules, re-homed without its removed delivered-but-uncleared record.
  function claudeAcknowledgement(op,data) {
    const r=data.receipt;
    if (!r) return {acknowledged:false};
    if (r.execution_id !== op.target.executionId || r.generation !== op.target.generation || r.message_uuid !== op.messageUuid ||
        r.original !== op.original || r.submitted !== op.submitted || r.durable !== true)
      throw new Error('Exact receipt mismatch; never clear or resend');
    const isAgy=backend(op.target) === 'antigravity';
    const queued=!isAgy && op.steer && r.queued === true && r.uncertain !== true && r.status !== 'uncertain' && r.cancelled !== true;
    const acknowledged=r.acknowledged === true || !!queued;
    if (!acknowledged && (r.cancelled || r.withheld || r.uncertain || r.status === 'uncertain' || r.status === 'consumption_unknown' || r.completed))
      throw new Error('The host did not acknowledge delivery; words and the send id stay.');
    return {acknowledged,queued:!!queued};
  }
  // @beacon[
  //   id=opc-pane@createComposerDelivery,
  //   slice_labels=opc-pane,opc-composer,
  //   kind=ast,
  //   comment=Phone delivery for one captured pill and retained send id. Claude and Antigravity (Neon) share messageUuid, readiness and exact ACK rules (Antigravity stays idle-Send only, never mid-turn steer); OpenCode preserves initial validation and any known creation witness then uses the same operationId native-id owner and exact receipt matcher. Pending evidence only polls the same id; failure keeps words in the core. No browser Send journal or selector is created.,
  // ]
  function create(host, {opencode=root.opcOpenCodeManager} = {}) {
    const pause = host.delay || (ms => new Promise(resolve=>setTimeout(resolve,ms)));
    async function claudeSend(context) {
      const target=await host.claudeReady(context.to,context);
      if (target.executionId !== context.to.executionId || target.uuid !== context.to.uuid)
        throw new Error('Readiness resolved a different Manager; words stay.');
      const isAgy=backend(target) === 'antigravity';
      const op={target,messageUuid:context.sendId,original:context.text,submitted:context.text.trim(),steer:!isAgy && !!host.busy(target.liveState)};
      const body={...identity(target),messageUuid:op.messageUuid,original:op.original,submitted:op.submitted,...(op.steer ? {steer:true} : {})};
      let data=await host.claudeRequest('/api/claude/send',body,context);
      for (;;) {
        const receipt=host.claudeReceipt ? host.claudeReceipt(op,data) : claudeAcknowledgement(op,data);
        if (receipt.acknowledged) return {...receipt,sendId:context.sendId};
        await pause(2000);
        data=await host.claudeRequest('/api/claude/receipt?'+query(target,{messageUuid:context.sendId}),undefined,context);
      }
    }
    async function openCodeSend(context) {
      const resolved=await host.openCodeReady(context.to,context), target=resolved.target || resolved;
      if (!opencode.valid(target) || target.sessionId !== context.to.sessionId ||
          context.to.witness && target.witness !== context.to.witness)
        throw new Error('OpenCode Manager creation/directory witness changed; words stay.');
      const intent={schemaVersion:1,backend:'opencode',operationId:context.sendId,kind:'send',target,
        original:context.text,submitted:context.text.trim(),delivery:'steer'};
      const record={operationId:context.sendId,kind:'send',intent};
      let data=opencode.verify(record,await host.openCodeRequest('intent',intent));
      record.nativeId=data.nativeId;
      const ack=answer=>{
        opencode.verify(record,answer);
        const observed={...record,receipt:{...answer,intentRef:context.sendId}};
        return host.openCodeReceipt ? host.openCodeReceipt(observed) : opencode.acknowledged(observed);
      };
      // Repeating prepare returns the saved receipt first. The server also claims
      // execute durably before its sole native POST; the operation id never changes.
      if (ack(data)) return {acknowledged:true,sendId:context.sendId};
      data=await host.openCodeRequest('send',{schemaVersion:1,backend:'opencode',operationId:context.sendId});
      for (;;) {
        if (ack(data)) return {acknowledged:true,sendId:context.sendId};
        if (['failed','conflict','uncertain'].includes(data.state))
          throw new Error(data.detail || 'OpenCode did not acknowledge delivery; words and the send id stay.');
        await pause(2000);
        data=await host.openCodeRequest('receipt?'+new URLSearchParams({operationId:context.sendId}));
      }
    }
    return Object.freeze({send:context=>backend(context.to) === 'opencode' ? openCodeSend(context) : claudeSend(context),
      claudeSend,openCodeSend});
  }
  root.opcComposerDelivery=Object.freeze({create,claudeAcknowledgement});
  if (typeof module === 'object' && module.exports) module.exports=root.opcComposerDelivery;
})(typeof globalThis !== 'undefined' ? globalThis : this);
