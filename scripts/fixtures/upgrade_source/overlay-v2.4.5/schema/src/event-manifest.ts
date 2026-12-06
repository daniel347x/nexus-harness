// ── excerpt · packages/schema/src/event-manifest.ts lines 43–43 · upstream v2.4.5 891bb1b ──
const coreDefinitions = Event.inventory(...SessionEvent.Definitions)
// ── excerpt · packages/schema/src/event-manifest.ts lines 90–90 · upstream v2.4.5 891bb1b ──
export const isServer = (event: { readonly type: string }): event is ServerEvent => Server.has(event.type)
