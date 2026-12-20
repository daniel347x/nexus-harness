// ── excerpt · packages/server/src/location.ts lines 73–86 · upstream v2.6.6 bd15a6c ──
export function requestRef(
  request: HttpServerRequest.HttpServerRequest,
  fallback = process.cwd(),
): Location.Ref {
  const query = new URL(request.url, "http://localhost").searchParams;
  const directory =
    query.get("location[directory]") ||
    (request.headers["x-opencode-directory"]
      ? decode(request.headers["x-opencode-directory"])
      : fallback);
  return Location.Ref.make({
    directory: AbsolutePath.make(directory),
  });
}
// ── excerpt · packages/server/src/location.ts lines 96–110 · upstream v2.6.6 bd15a6c ──
export const layer = Layer.effect(
  LocationMiddleware,
  Effect.gen(function* () {
    const locations = yield* LocationServiceMap.Service;
    return LocationMiddleware.of((effect) =>
      Effect.gen(function* () {
        const request = yield* HttpServerRequest.HttpServerRequest;
        return yield* effect.pipe(
          Effect.provide(locations.get(requestRef(request))),
          locationErrors,
        );
      }),
    );
  }),
);
