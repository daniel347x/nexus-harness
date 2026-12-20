// ── excerpt · packages/schema/src/event-manifest.ts lines 45–45 · upstream v2.6.6 bd15a6c ──
const coreDefinitions = Event.inventory(...SessionEvent.Definitions)
// ── excerpt · packages/schema/src/event-manifest.ts lines 94–94 · upstream v2.6.6 bd15a6c ──
export const isServer = (event: { readonly type: string }): event is ServerEvent => Server.has(event.type)
