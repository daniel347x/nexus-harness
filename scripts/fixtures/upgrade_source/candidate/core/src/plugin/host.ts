// Verbatim excerpt · upstream v2.0.24 e7a34f09
    event: {
      subscribe: () =>
        bus
          .subscribe()
          .pipe(
            Stream.filter(
              (event): event is EventManifest.ServerEvent | RpcEvent =>
                EventManifest.isServer(event) || isRpcEvent(event),
            ),
          ),
    },
    experimental: {
