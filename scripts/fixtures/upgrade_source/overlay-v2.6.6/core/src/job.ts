// ── excerpt · packages/core/src/job.ts lines 405–469 · upstream v2.6.6 bd15a6c ──
  const settle = Effect.fnUntraced(function* (id: string, active: Active, exit: Exit.Exit<string, unknown>) {
    // A held job's successful run stays open across idle turns. Wait for the hold to clear (report
    // acknowledged or cancellation) before this generation can settle or mark the job completed.
    if (Exit.isSuccess(exit)) {
      const held = yield* SynchronizedRef.get(state.jobs).pipe(
        Effect.map((jobs) => {
          const job = jobs.get(id)
          return job?.scope === active.scope ? job.held : active.held
        }),
      )
      if (held) yield* Deferred.await(held)
    }
    const completed_at = yield* Clock.currentTimeMillis
    const status: Exclude<Status, "running"> = Exit.isSuccess(exit)
      ? "completed"
      : Cause.hasInterruptsOnly(exit.cause)
        ? "cancelled"
        : "error"
    const output = Exit.isSuccess(exit) ? exit.value : undefined
    const error = Exit.isFailure(exit) ? errorText(exit.cause) : undefined
    const terminal = (job: Active): Active => ({
      ...job,
      blockingSessions: new Map<SessionSchema.ID, number>(),
      info: {
        ...job.info,
        status,
        completed_at,
        ...(output !== undefined ? { output } : {}),
        ...(error !== undefined ? { error } : {}),
      },
    })
    const result = yield* SynchronizedRef.modifyEffect(
      state.jobs,
      Effect.fnUntraced(function* (jobs): Effect.fn.Return<readonly [FinishResult, Map<string, Active>]> {
        const job = jobs.get(id)
        // Teardown (this registry closing) is not a terminal outcome: leave the job and its durable row running for
        // the next server. The scope's own finalizer interrupts its observers. A cancel has already settled the job
        // as cancelled before interrupting its work.
        if (status === "cancelled" && active.scope.state._tag === "Closed") return [{}, jobs]
        // A newer generation may already have replaced this one in the registry. Its waiters still
        // need their deferred resolved and its scope closed, so never drop the settlement on the floor.
        if (!job || job.scope !== active.scope) {
          return [{ info: snapshot(terminal(active)), done: active.done, scope: active.scope }, jobs]
        }
        if (job.info.status !== "running") return [{ info: snapshot(job) }, jobs]
        const next = terminal(job)
        if (job.consumed) {
          const remaining = new Map(jobs)
          remaining.delete(id)
          return [{ info: snapshot(next), done: job.done, scope: job.scope }, remaining]
        }
        // A consumed job's notification row is gone; persisting here would resurrect it.
        // A settling generation's row belongs to the settlement commit; leaving it alone keeps
        // conflict-retained markers and late settlements consistent.
        if (status !== "cancelled" && !job.settling && !job.consumed) yield* persistBackground(next)
        return [{ info: snapshot(next), done: job.done, scope: job.scope }, new Map(jobs).set(id, next)]
      }),
    )
    if (result.info && result.done) yield* Deferred.succeed(result.done, result.info)
    if (result.done && result.info) yield* updated(listed(result.info, active.recovery))
    if (result.scope) {
      yield* Scope.close(result.scope, Exit.void).pipe(Effect.forkIn(state.scope, { startImmediately: true }))
    }
    return result.info
  })
