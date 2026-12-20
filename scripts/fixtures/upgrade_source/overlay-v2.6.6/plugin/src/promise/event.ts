// ── excerpt · packages/plugin/src/promise/event.ts lines 7–10 · upstream v2.6.6 bd15a6c ──
export interface EventDomain {
  readonly subscribe: <Type extends EventType = EventType>(
    options?: SubscribeOptions<Type>,
  ) => AsyncIterable<SelectedEvent<OpenCodeEvent, Type>>
