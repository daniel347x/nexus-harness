// ── excerpt · packages/client/src/pty-handoff.ts lines 66–68 · upstream v2.6.6 bd15a6c ──
      source: { id: info.id, pid: info.pid, url: info.url },
      handoff,
      expiresAt: handoff?.expiresAt ?? Date.now() + 30_000,
// ── excerpt · packages/client/src/pty-handoff.ts lines 72–72 · upstream v2.6.6 bd15a6c ──
  await rename(temporary, file + ".pty-handoff").finally(() => rm(temporary, { force: true }))
// ── excerpt · packages/client/src/pty-handoff.ts lines 81–84 · upstream v2.6.6 bd15a6c ──
    record !== undefined && record.expiresAt > Date.now() && (current === undefined || same(record.source, current))
      ? record.handoff
      : undefined
  return { ...env, OPENCODE_PTY_HANDOFF: handoff == null ? undefined : JSON.stringify(handoff) }
// ── excerpt · packages/client/src/pty-handoff.ts lines 97–97 · upstream v2.6.6 bd15a6c ──
  const value: unknown = await readFile(file + ".pty-handoff", "utf8")
// ── excerpt · packages/client/src/pty-handoff.ts lines 119–119 · upstream v2.6.6 bd15a6c ──
  return left.id === right.id && left.pid === right.pid && left.url === right.url
