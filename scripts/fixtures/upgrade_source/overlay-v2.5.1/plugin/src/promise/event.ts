// ── excerpt · packages/plugin/src/promise/event.ts lines 7–10 · upstream v2.5.1 d98c6c1 ──
export interface EventDomain {
  readonly subscribe: <Type extends EventType = EventType>(
    options?: SubscribeOptions<Type>,
  ) => AsyncIterable<SelectedEvent<OpenCodeEvent, Type>>
