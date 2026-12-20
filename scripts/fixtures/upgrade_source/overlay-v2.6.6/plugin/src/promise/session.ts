// ── excerpt · packages/plugin/src/promise/session.ts lines 85–92 · upstream v2.6.6 bd15a6c ──
export interface SessionModelRequest {
  readonly sessionID: Session.ID
  readonly agent: Agent.ID
  readonly model: Model.Ref
  readonly kind: SessionRequestKind
  baseURL?: string
  headers: Record<string, string>
}
// ── excerpt · packages/plugin/src/promise/session.ts lines 109–109 · upstream v2.6.6 bd15a6c ──
  response: Response
// ── excerpt · packages/plugin/src/promise/session.ts lines 231–231 · upstream v2.6.6 bd15a6c ──
  readonly "model.request": SessionModelRequest
// ── excerpt · packages/plugin/src/promise/session.ts lines 242–262 · upstream v2.6.6 bd15a6c ──
export type SessionDomain = Pick<
  SessionApi,
  | "list"
  | "create"
  | "get"
  | "remove"
  | "switchAgent"
  | "switchModel"
  | "prompt"
  | "generate"
  | "command"
  | "compact"
  | "synthetic"
  | "interrupt"
  | "update"
  | "move"
  | "context"
  | "form"
> &
  Pick<ExperimentalSessionApi, "wait" | "instructions"> & {
    readonly hook: ModelHooks<SessionHooks>
