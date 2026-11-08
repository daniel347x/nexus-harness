// ── excerpt · packages/plugin/src/promise/session.ts lines 68–75 · upstream v2.2.6 dc2ffcf ──
export interface SessionModelRequest {
  readonly sessionID: Session.ID
  readonly agent: Agent.ID
  readonly model: Model.Ref
  readonly kind: SessionRequestKind
  baseURL?: string
  headers: Record<string, string>
}
// ── excerpt · packages/plugin/src/promise/session.ts lines 91–91 · upstream v2.2.6 dc2ffcf ──
  response: Response
// ── excerpt · packages/plugin/src/promise/session.ts lines 191–191 · upstream v2.2.6 dc2ffcf ──
  readonly "model.request": SessionModelRequest
// ── excerpt · packages/plugin/src/promise/session.ts lines 201–220 · upstream v2.2.6 dc2ffcf ──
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
> &
  Pick<ExperimentalSessionApi, "wait" | "instructions"> & {
    readonly hook: ModelHooks<SessionHooks>
