// ── excerpt · packages/ai/src/route/send.ts lines 34–40 · upstream v2.6.6 bd15a6c ──
      headers: Headers.fromInput({ ...input.headers?.({ request: input.request }), ...input.request.http?.headers }),
    })
    return { url, jsonBody: body.jsonBody, bodyText: body.bodyText, headers }
  })

export const prepareJson = <Body>(input: TransportPrepareInput<Body>) =>
  jsonParts(input).pipe(
