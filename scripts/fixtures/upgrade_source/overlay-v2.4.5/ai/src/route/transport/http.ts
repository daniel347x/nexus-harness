// ── excerpt · packages/ai/src/route/transport/http.ts lines 49–54 · upstream v2.4.5 891bb1b ──
      headers: Headers.fromInput({
        ...input.headers?.({ request: input.request }),
        ...input.request.http?.headers,
      }),
    })
    return { url, jsonBody: body.jsonBody, bodyText: body.bodyText, headers }
