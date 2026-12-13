// ── excerpt · packages/schema/src/event-manifest.ts lines 44–44 · upstream v2.5.1 d98c6c1 ──
const coreDefinitions = Event.inventory(...SessionEvent.Definitions)
// ── excerpt · packages/schema/src/event-manifest.ts lines 92–92 · upstream v2.5.1 d98c6c1 ──
export const isServer = (event: { readonly type: string }): event is ServerEvent => Server.has(event.type)
