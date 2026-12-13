// ── excerpt · packages/core/src/session/instruction-state.ts lines 107–126 · upstream v2.5.1 d98c6c1 ──
export const initialize = Effect.fn("InstructionState.initialize")(function* (
  db: DatabaseService,
  sessionID: SessionSchema.ID,
  seq: number,
  values: Instructions.Values,
  folded?: { readonly throughSeq: number; readonly current: Instructions.Values },
) {
  yield* db
    .insert(InstructionStateTable)
    .values({
      session_id: sessionID,
      epoch_start: seq,
      through_seq: folded?.throughSeq ?? seq,
      initial_values: values,
      current_values: folded?.current ?? values,
    })
    .onConflictDoNothing()
    .run()
    .pipe(Effect.orDie)
})
// ── excerpt · packages/core/src/session/instruction-state.ts lines 176–207 · upstream v2.5.1 d98c6c1 ──
export const at = Effect.fn("InstructionState.at")(function* (
  db: DatabaseService,
  sessionID: SessionSchema.ID,
  seq: number,
) {
  const state = yield* find(db, sessionID)
  if (!state || seq < state.epoch_start) return undefined
  const epoch = { epochStart: state.epoch_start, initial: state.initial_values }
  if (seq >= state.through_seq) return { ...epoch, throughSeq: state.through_seq, current: state.current_values }
  const notices = yield* db
    .select({ seq: SessionMessageTable.seq, data: SessionMessageTable.data })
    .from(SessionMessageTable)
    .where(
      and(
        eq(SessionMessageTable.session_id, sessionID),
        eq(SessionMessageTable.type, "system"),
        gte(SessionMessageTable.seq, state.epoch_start),
        lte(SessionMessageTable.seq, seq),
        sql`json_extract(${SessionMessageTable.data}, '$.metadata.notice') = 'instructions'`,
      ),
    )
    .orderBy(asc(SessionMessageTable.seq))
    .all()
    .pipe(Effect.orDie)
  const deltas = notices.map((notice) => decodeDelta(notice.data.metadata?.instructionDelta))
  if (!deltas.every(Option.isSome)) return undefined
  return {
    ...epoch,
    throughSeq: notices.at(-1)?.seq ?? state.epoch_start,
    current: deltas.reduce((values, delta) => Instructions.applyHashDelta(values, delta.value), state.initial_values),
  }
})
// ── excerpt · packages/core/src/session/instruction-state.ts lines 212–221 · upstream v2.5.1 d98c6c1 ──
export const initial = Effect.fn("InstructionState.initial")(function* (
  db: DatabaseService,
  sessionID: SessionSchema.ID,
  instructions: Instructions.List,
) {
  const state = yield* find(db, sessionID)
  if (!state) return yield* Effect.die(new Error(`Instruction state not found during assembly: ${sessionID}`))
  const blobs = yield* loadBlobs(db, Object.values(state.initial_values))
  return Instructions.renderInitial(instructions, dereference(state.initial_values, blobs))
})
