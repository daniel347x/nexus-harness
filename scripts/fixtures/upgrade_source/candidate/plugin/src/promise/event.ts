// ── excerpt · packages/plugin/src/promise/event.ts lines 6–9 · upstream v2.2.6 dc2ffcf ──
export interface EventDomain {
  readonly subscribe: <Type extends EventType = EventType>(
    options?: SubscribeOptions<Type>,
  ) => AsyncIterable<SelectedEvent<OpenCodeEvent, Type>>
