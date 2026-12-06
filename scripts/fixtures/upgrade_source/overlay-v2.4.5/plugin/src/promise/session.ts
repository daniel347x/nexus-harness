// ── excerpt · packages/plugin/src/promise/session.ts lines 84–91 · upstream v2.4.5 891bb1b ──
export interface SessionModelRequest {
  readonly sessionID: Session.ID
  readonly agent: Agent.ID
  readonly model: Model.Ref
  readonly kind: SessionRequestKind
  baseURL?: string
  headers: Record<string, string>
}
// ── excerpt · packages/plugin/src/promise/session.ts lines 108–108 · upstream v2.4.5 891bb1b ──
  response: Response
// ── excerpt · packages/plugin/src/promise/session.ts lines 216–216 · upstream v2.4.5 891bb1b ──
  readonly "model.request": SessionModelRequest
// ── excerpt · packages/plugin/src/promise/session.ts lines 226–246 · upstream v2.4.5 891bb1b ──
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
