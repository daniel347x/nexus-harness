// ── excerpt · packages/ai/src/route/protocol.ts lines 143–158 · upstream v2.6.6 bd15a6c ──
export const withNative = <Body>(
  protocol: Pick<Protocol<Body, unknown, unknown, unknown>, "nativeKeys" | "nativeField">,
  request: LLMRequest,
  body: Body,
): Body => {
  const unknown = Object.fromEntries(
    Object.entries(request.native ?? {}).filter(
      ([key, value]) => value !== undefined && !protocol.nativeKeys.includes(key),
    ),
  )
  if (Object.keys(unknown).length === 0) return body
  const record = body as Record<string, unknown>
  const field = protocol.nativeField
  if (field === undefined) return mergeJsonRecords(unknown, record) as Body
  return { ...record, [field]: mergeJsonRecords(unknown, record[field] as Record<string, unknown> | undefined) } as Body
}
