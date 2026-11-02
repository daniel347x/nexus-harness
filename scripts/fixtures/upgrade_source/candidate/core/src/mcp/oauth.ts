// Verbatim v2.0.24 excerpts, e7a34f09; unrelated declarations elided.
const base: FetchLike = fetch
const share = (pending: ReturnType<FetchLike>) => pending.then((response) => response.clone() as typeof response)

const send: FetchLike = (url, init) => {
  const key = refreshKey(url, init)
  if (key === undefined) return base(url, init)
  const current = refreshes.get(key)
  if (current) return share(current)
  const pending = base(url, init).finally(() => {
    if (refreshes.get(key) === pending) refreshes.delete(key)
  })
  refreshes.set(key, pending)
  return share(pending)
}
