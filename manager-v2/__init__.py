"""Manager App v2: an in-process, stateless App backend.

`server.dispatch(handler, path, query)` is the only entry point. transcription-pane/server.py calls it
from its own route table inside the one attested `oc-manager-app.service` process, so V2 answers through
that handler's `_json` / `_bounded_json` and its verified door. There is no second HTTP service, no private
SQLite store, no proxy, no background follower, no cache and no saved position: every read is one live
`Room`, `MarkStore` or engine-decoder request (`claude_records`, `agy_records`, `opencode_records`), and a
fact the store does not record refuses by name.
"""
