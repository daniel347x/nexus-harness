// ── excerpt · packages/ai/src/route/transport/http.ts lines 59–64 · upstream v2.2.6 dc2ffcf ──
      headers: Headers.fromInput({
        ...input.headers?.({ request: input.request }),
        ...input.request.headers,
      }),
    })
    return { url, jsonBody: body.jsonBody, bodyText: body.bodyText, headers }
