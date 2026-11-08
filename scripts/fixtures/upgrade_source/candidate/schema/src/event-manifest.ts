// ── excerpt · packages/schema/src/event-manifest.ts lines 41–41 · upstream v2.2.6 dc2ffcf ──
const coreDefinitions = Event.inventory(...SessionEvent.Definitions)
// ── excerpt · packages/schema/src/event-manifest.ts lines 85–85 · upstream v2.2.6 dc2ffcf ──
export const isServer = (event: { readonly type: string }): event is ServerEvent => Server.has(event.type)
