// ── excerpt · packages/client/src/pty-handoff.ts lines 60–62 · upstream v2.3.0 a6b15d3 ──
      source: { id: info.id, pid: info.pid, url: info.url },
      handoff,
      expiresAt: handoff?.expiresAt ?? Date.now() + 30_000,
// ── excerpt · packages/client/src/pty-handoff.ts lines 66–66 · upstream v2.3.0 a6b15d3 ──
  await rename(temporary, file + ".pty-handoff").finally(() => rm(temporary, { force: true }))
// ── excerpt · packages/client/src/pty-handoff.ts lines 75–78 · upstream v2.3.0 a6b15d3 ──
    record !== undefined && record.expiresAt > Date.now() && (current === undefined || same(record.source, current))
      ? record.handoff
      : undefined
  return { ...env, OPENCODE_PTY_HANDOFF: handoff == null ? undefined : JSON.stringify(handoff) }
// ── excerpt · packages/client/src/pty-handoff.ts lines 91–91 · upstream v2.3.0 a6b15d3 ──
  const value: unknown = await readFile(file + ".pty-handoff", "utf8")
// ── excerpt · packages/client/src/pty-handoff.ts lines 113–113 · upstream v2.3.0 a6b15d3 ──
  return left.id === right.id && left.pid === right.pid && left.url === right.url
