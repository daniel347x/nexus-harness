// Verbatim selected statements · upstream v2.0.24 e7a34f09
const coreDefinitions = Event.inventory(...SessionEvent.Definitions)
export const isServer = (event: { readonly type: string }): event is ServerEvent => Server.has(event.type)
