// ── excerpt · packages/plugin/src/promise/session.ts lines 85–92 · upstream v2.5.1 d98c6c1 ──
export interface SessionModelRequest {
  readonly sessionID: Session.ID
  readonly agent: Agent.ID
  readonly model: Model.Ref
  readonly kind: SessionRequestKind
  baseURL?: string
  headers: Record<string, string>
}
// ── excerpt · packages/plugin/src/promise/session.ts lines 109–109 · upstream v2.5.1 d98c6c1 ──
  response: Response
// ── excerpt · packages/plugin/src/promise/session.ts lines 217–217 · upstream v2.5.1 d98c6c1 ──
  readonly "model.request": SessionModelRequest
// ── excerpt · packages/plugin/src/promise/session.ts lines 227–247 · upstream v2.5.1 d98c6c1 ──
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
