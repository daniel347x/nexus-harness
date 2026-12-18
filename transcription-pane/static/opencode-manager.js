/* Pure OpenCode target and display helpers, shared by the desktop pane and the phone page. The one delivery path is
 * composer-delivery.js's POST /api/send and the one conversation read is GET /api/v2/sessions/<id>; this file holds
 * no journal, no browser storage, no receipt and no timer. app.js and m.js keep their own target, draft and UI
 * ownership.
 */
'use strict';
(function(root) {
  // Two OpenCode Manager targets are the same Manager when both name OpenCode and agree on the Room sessionId.
  const same=(a,b)=>!!a && !!b && a.backend === 'opencode' && b.backend === 'opencode' &&
    typeof a.sessionId === 'string' && !!a.sessionId && a.sessionId === b.sessionId;
  // The shape of one OpenCode Manager target: an explicit OpenCode backend and its canonical Room session id.
  const valid=t=>t?.backend === 'opencode' && /^ses_[A-Za-z0-9]{8,64}$/.test(t.sessionId || '');
  // One plain read against the pane server's OpenCode Manager surface. The reply's own error is raised unchanged with
  // its status and parsed body, so a caller reports the server's words instead of inventing a state.
  async function request(path,body,signal,fetcher=root.fetch.bind(root),onTransport) {
    const url='/api/opencode/'+path, options={method:body === undefined ? 'GET' : 'POST',cache:'no-store',
      ...(body === undefined ? {} : {headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})};
    if (signal) options.signal=signal;
    onTransport?.(); // all request preparation is complete; invocation is not proof of host delivery
    const response=await fetcher(url,options);
    let data;
    try { data=await response.json(); }
    catch (_) { throw new Error('The pane server answered HTTP '+response.status+' without readable JSON'); }
    if (!response.ok) { const e=new Error(data.error || 'OpenCode HTTP '+response.status); e.status=response.status; e.data=data; throw e; }
    if (data?.schemaVersion !== 1 || data.backend !== 'opencode') throw new Error('OpenCode response schema/backend mismatch');
    return data;
  }
  // @beacon[
  //   id=opc-pane@openCodeManagerValidate,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=One first-class OpenCode Manager read on demand via Room (GET /api/v2/sessions/<sid>, cache no-store): strictly requires ok=true and data.session with opencode engine and exact id (zero data.session || data fallback); same/valid compare Room sessionId with zero deleted witness.,
  // ]
  async function validate(sid, signal, fetcher = root.fetch.bind(root)) {
    const options = { method: 'GET', cache: 'no-store' };
    if (signal) options.signal = signal;
    const response = await fetcher('/api/v2/sessions/' + encodeURIComponent(sid), options);
    let data;
    try { data = await response.json(); }
    catch (_) { throw new Error('The pane server answered HTTP ' + response.status + ' without readable JSON'); }
    if (!response.ok || data?.ok !== true) {
      const e = new Error(data?.error || 'Room HTTP ' + response.status);
      e.status = response.status;
      e.data = data;
      throw e;
    }
    const sess = data.session;
    if (!sess || typeof sess !== 'object') {
      throw new Error('OpenCode Manager response missing session object');
    }
    const engine = sess.runtime || sess.engine;
    if (engine !== 'opencode' || sess.id !== sid) {
      throw new Error('OpenCode Manager identity/engine did not validate in Room');
    }
    return data;
  }
  // @beacon[
  //   id=opc-pane@openCodeManagerContext,
  //   slice_labels=opc-pane,
  //   kind=ast,
  //   comment=One Refine context read for an OpenCode Manager, through the shared context service over this transport and the existing /api/opencode/context identity checks; the context service owns the query and every reply check.,
  // ]
  async function context(target,mode='whole',budget=51200,signal) {
    return root.opcContextService.create({opencode:(url,o)=>request(url.slice('/api/opencode/'.length),undefined,o.signal)})
      .readConversation({backend:'opencode',target},{mode,budgetBytes:budget},{signal});
  }
  // Display only: one OpenCode context reading as a line. An unmeasured reading says so; nothing is filled in.
  function contextLabel(c) {
    if (!c || c.usedTokens == null) return 'OpenCode context unknown';
    return 'OpenCode context '+(c.window ? (100*c.usedTokens/c.window).toFixed(1)+'% · ' : '')+
      c.usedTokens.toLocaleString()+(c.window ? ' / '+c.window.toLocaleString() : ' · window unknown')+
      ' · '+c.basis+(c.measuredAt ? ' · as of '+new Date(c.measuredAt).toLocaleString() : '');
  }
  const api={request,same,valid,validate,context,contextLabel};
  root.opcOpenCodeManager=api;
  if (typeof module !== 'undefined') module.exports=api;
})(globalThis);
