// ── excerpt · packages/core/src/session/execution.ts lines 301–348 · upstream v2.6.6 bd15a6c ──
      settled: (sessionID, exit, reason) =>
        reportLifecycle(
          sessionID,
          Effect.gen(function* () {
            const outcome = terminal(exit, reason)
            if (outcome.type === "interrupted" && outcome.reason === "shutdown") {
              subagentReport.clear(sessionID)
              // Shutdown keeps the claim and the running Job row for restart continuity.
              yield* bus.publish(SessionEvent.Execution.Interrupted, { sessionID, reason: "shutdown" })
              return
            }
            // Claim the Job generation before cancelling it so the settlement commit owns its outbox row.
            const settlement = yield* subagentReport.prepare(sessionID, outcome)
            if (outcome.type === "interrupted") yield* jobs.cancel(sessionID)
            const publish: Effect.Effect<unknown> = publishTerminal(bus, sessionID, outcome, settlement.commit)
            // A claimed Job skips its own persistence. If both publications roll back, save
            // the idle summary, claim release and outbox together without the event.
            const fallback = Effect.fnUntraced(function* (error: unknown) {
              yield* Effect.logError("Failed to publish subagent terminal event", { sessionID, error })
              const time = yield* Clock.currentTimeMillis
              yield* db
                .transaction(
                  () =>
                    SessionProjector.setIdle(db, sessionID, { outcome: outcome.type, time }).pipe(
                      Effect.andThen(settlement.commit),
                    ),
                  { behavior: "immediate" },
                )
                .pipe(Effect.orDie)
            })
            yield* settlement.mode === "background"
              ? publish.pipe(
                  Effect.catchDefect(() => publish.pipe(Effect.delay("100 millis"))),
                  Effect.catchDefect(fallback),
                )
              : publish
            // Post-commit delivery is best effort: a retained outbox marker is recovered on the
            // next restart, and a delivery defect must not fail the settled hook.
            yield* settlement.deliver.pipe(
              Effect.ignoreCause({ log: "Error", message: "Subagent report delivery failed" }),
            )
          }),
        ),
    })
    holder.coordinator = coordinator

    interruption = coordinator.interruption
    return Service.of({
// ── excerpt · packages/core/src/session/execution.ts lines 403–414 · upstream v2.6.6 bd15a6c ──
function publishTerminal(
  bus: Bus.Interface,
  sessionID: SessionSchema.ID,
  outcome: ReturnType<typeof terminal>,
  commit: (seq: number) => Effect.Effect<void>,
) {
  if (outcome.type === "succeeded") return bus.publish(SessionEvent.Execution.Succeeded, { sessionID }, { commit })
  if (outcome.type === "interrupted") {
    return bus.publish(SessionEvent.Execution.Interrupted, { sessionID, reason: outcome.reason }, { commit })
  }
  return bus.publish(SessionEvent.Execution.Failed, { sessionID, error: outcome.error }, { commit })
}
