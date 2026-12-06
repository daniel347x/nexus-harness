// ── excerpt · packages/plugin/src/promise/event.ts lines 7–10 · upstream v2.4.5 891bb1b ──
export interface EventDomain {
  readonly subscribe: <Type extends EventType = EventType>(
    options?: SubscribeOptions<Type>,
  ) => AsyncIterable<SelectedEvent<OpenCodeEvent, Type>>
