// ── excerpt · packages/ai/src/route/transport/http.ts lines 42–47 · upstream v2.5.1 d98c6c1 ──
      headers: Headers.fromInput({
        ...input.headers?.({ request: input.request }),
        ...input.request.http?.headers,
      }),
    })
    return { url, jsonBody: body.jsonBody, bodyText: body.bodyText, headers }
