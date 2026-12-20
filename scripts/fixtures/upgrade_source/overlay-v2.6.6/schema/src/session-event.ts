// ── excerpt · packages/schema/src/session-event.ts lines 29–38 · upstream v2.6.6 bd15a6c ──
const Base = {
  sessionID: SessionID,
}

const options = {
  durable: {
    aggregate: "sessionID",
    version: 1,
  },
} as const
// ── excerpt · packages/schema/src/session-event.ts lines 248–263 · upstream v2.6.6 bd15a6c ──
  export const Succeeded = Event.durable({ type: "session.execution.succeeded", ...options, schema: Base })
  export type Succeeded = typeof Succeeded.Type

  export const Failed = Event.durable({
    type: "session.execution.failed",
    ...options,
    schema: { ...Base, error: SessionError.Error },
  })
  export type Failed = typeof Failed.Type

  export const Interrupted = Event.durable({
    type: "session.execution.interrupted",
    ...options,
    schema: { ...Base, reason: Schema.Literals(["user", "shutdown", "superseded", "inactivity"]) },
  })
  export type Interrupted = typeof Interrupted.Type
// ── excerpt · packages/schema/src/session-event.ts lines 335–348 · upstream v2.6.6 bd15a6c ──
    type: "session.step.started",
    ...options,
    schema: {
      ...Base,
      assistantMessageID: SessionMessage.ID,
      agent: Agent.ID,
      model: Model.Ref,
      credentialID: SessionMessage.Assistant.fields.credentialID,
      snapshot: Snapshot.ID.pipe(optional),
      /** Request dispatch time, before waiting for provider output. */
      started: NonNegativeInt,
    },
  })
  export type Started = typeof Started.Type
// ── excerpt · packages/schema/src/session-event.ts lines 363–405 · upstream v2.6.6 bd15a6c ──
    type: "session.step.streamed",
    ...options,
    schema: {
      ...Base,
      assistantMessageID: SessionMessage.ID,
    },
  })
  export type Streamed = typeof Streamed.Type

  export const Ended = Event.durable({
    type: "session.step.ended",
    ...options,
    schema: {
      ...Base,
      assistantMessageID: SessionMessage.ID,
      finish: FinishReason,
      rawFinish: Schema.String.pipe(optional),
      native: SessionMessage.Native.pipe(optional),
      cost: Money.USD,
      tokens: TokenUsage.Info,
      snapshot: Snapshot.ID.pipe(optional),
      files: Schema.Array(RelativePath).pipe(optional),
    },
  })
  export type Ended = typeof Ended.Type

  export const Failed = Event.durable({
    type: "session.step.failed",
    ...options,
    schema: {
      ...Base,
      assistantMessageID: SessionMessage.ID,
      error: SessionError.Error,
      finish: Schema.Literals(["content-filter"]).pipe(optional),
      rawFinish: Schema.String.pipe(optional),
      native: SessionMessage.Native.pipe(optional),
      cost: Money.USD.pipe(optional),
      tokens: TokenUsage.Info.pipe(optional),
      snapshot: Snapshot.ID.pipe(optional),
      files: Schema.Array(RelativePath).pipe(optional),
    },
  })
  export type Failed = typeof Failed.Type
// ── excerpt · packages/schema/src/session-event.ts lines 433–443 · upstream v2.6.6 bd15a6c ──
    type: "session.text.ended",
    ...options,
    schema: {
      ...Base,
      assistantMessageID: SessionMessage.ID,
      ordinal: NonNegativeInt,
      text: Schema.String,
      native: SessionMessage.Native.pipe(optional),
    },
  })
  export type Ended = typeof Ended.Type
// ── excerpt · packages/schema/src/session-event.ts lines 448–457 · upstream v2.6.6 bd15a6c ──
    type: "session.reasoning.started",
    ...options,
    schema: {
      ...Base,
      assistantMessageID: SessionMessage.ID,
      ordinal: NonNegativeInt,
      native: SessionMessage.Native.pipe(optional),
    },
  })
  export type Started = typeof Started.Type
// ── excerpt · packages/schema/src/session-event.ts lines 472–482 · upstream v2.6.6 bd15a6c ──
    type: "session.reasoning.ended",
    ...options,
    schema: {
      ...Base,
      assistantMessageID: SessionMessage.ID,
      ordinal: NonNegativeInt,
      text: Schema.String,
      native: SessionMessage.Native.pipe(optional),
    },
  })
  export type Ended = typeof Ended.Type
// ── excerpt · packages/schema/src/session-event.ts lines 486–501 · upstream v2.6.6 bd15a6c ──
  const ToolBase = {
    ...Base,
    assistantMessageID: SessionMessage.ID,
    id: Schema.String,
  }

  export namespace Input {
    export const Started = Event.durable({
      type: "session.tool.input.started",
      ...options,
      schema: {
        ...ToolBase,
        name: Schema.String,
      },
    })
    export type Started = typeof Started.Type
// ── excerpt · packages/schema/src/session-event.ts lines 525–534 · upstream v2.6.6 bd15a6c ──
    type: "session.tool.called",
    ...options,
    schema: {
      ...ToolBase,
      input: Schema.Record(Schema.String, Schema.Unknown),
      executed: Schema.Boolean,
      native: SessionMessage.Native.pipe(optional),
    },
  })
  export type Called = typeof Called.Type
// ── excerpt · packages/schema/src/session-event.ts lines 562–575 · upstream v2.6.6 bd15a6c ──
    type: "session.tool.success",
    durable: {
      aggregate: "sessionID",
      version: 2,
    },
    schema: {
      ...ToolBase,
      content: Schema.NonEmptyArray(Content),
      metadata: Schema.Record(Schema.String, Schema.Json).pipe(optional),
      executed: Schema.Boolean,
      native: SessionMessage.Native.pipe(optional),
    },
  })
  export type Success = typeof Success.Type
// ── excerpt · packages/schema/src/session-event.ts lines 583–610 · upstream v2.6.6 bd15a6c ──
    type: "session.tool.failed",
    durable: {
      aggregate: "sessionID",
      version: 2,
    },
    schema: {
      ...ToolBase,
      error: SessionError.Error,
      content: Schema.NonEmptyArray(Content).pipe(optional),
      metadata: Schema.Record(Schema.String, Schema.Json).pipe(optional),
      executed: Schema.Boolean,
      native: SessionMessage.Native.pipe(optional),
    },
  })
  export type Failed = typeof Failed.Type
}

export const RetryScheduled = Event.durable({
  type: "session.retry.scheduled",
  ...options,
  schema: {
    ...Base,
    assistantMessageID: SessionMessage.ID,
    attempt: PositiveInt,
    at: NonNegativeInt,
    error: SessionError.Error,
  },
})
