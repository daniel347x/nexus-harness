# Raw Responses function-argument evidence

The payload proxy normally retains no provider text: `proxy/oc_payload_proxy.py`
hardcodes `FEATURES["raw_arguments"] = False` in `_load_tracked_config()` (and
`_feature_defaults()`) and passes `FEATURES.get("raw_arguments")` to
`ObservationStore` -> `RawArgumentRecorder`; no external feature-override file is
read at startup. For a specific investigation or isolated test run, opt in by
setting `FEATURES["raw_arguments"]` in `proxy/oc_payload_proxy.py` (or passing
`raw_arguments=` directly to `ObservationStore` / `RawArgumentRecorder`) to a
config dict:

```python
{
    "enabled": True,
    "sessions": ["ses_example"],
    "max_bytes": 16777216,
    "directory": "/absolute/evidence/path",
}
```

`sessions: ["*"]` selects all GPT sessions on the proxy's OpenAI Responses route.
`False` / omitted `"enabled"` is off; an empty session list selects nothing.
Restart `oc-payload-proxy.service` with `bash proxy/oc_payload_proxy.sh restart`
to enable or disable a code-level toggle; neither path restarts OpenCode. See
[server-lifecycle.md](server-lifecycle.md).

The existing relay remains the sole response reader and forwards unchanged bytes.
Its existing off-path observation worker/parser sends only function-call item
added/done and argument delta/done events to the recorder. No second response
reader, response wrapper, worker or completion owner is installed. Normal success
prints nothing. The normal usage/status files remain content-free. Capture errors
appear as `raw_argument_capture_*` observation coverage, never a delivery policy.
Token events share a buffered file handle, rather than doing filesystem metadata
operations per token. Argument/item done and capture-end flush on the observer,
not on the relay. An interrupted capture can lack its buffered tail.

`events.jsonl` and `events.jsonl.1` are a two-file ring, each at most `max_bytes`
(default 16 MiB): the total bound is twice that setting. Rotation may split a
response across the two files or evict its beginning. A single oversized record
is omitted with a coverage error, never truncated and presented as exact evidence.
The default directory is the proxy state folder's `raw-arguments/`; a diagnostic
should instead use its program's development-artifact root and list retained files.

Each row carries session, prepared call, proxy exchange/attempt, model and clocks.
Function items map provider item IDs to provider tool-call IDs; deltas preserve
their exact arrival order and whitespace. `raw_event` is the exact UTF-8 JSON data
payload delivered by the SSE parser, **not** a JSON reserialization of the event.
Decode the outer JSON, encode `raw_event` as UTF-8, and verify `raw_event_bytes`
and `raw_event_sha256`. SSE `data:` framing/line endings and HTTP compression are
not retained. The JSON payload preserves original escapes; parse it separately to
recover each argument string. Concatenated deltas, arguments-done and final
item.arguments are separate witnesses: never assume they agree.

A `capture.end` row carries the content-free parser snapshot and any exact native
message binding available then. Native events may arrive later; match the provider
tool-call ID to the saved tool part within the recorded session to identify the
message, not by timestamp proximity. Missing end rows, decoding errors or evicted
events mean incomplete evidence. No auth headers, request bodies or non-function
response text are recorded. Non-streaming responses have no argument delta events.

Once the question is settled, turn capture off, restart, and retain only the
call-specific evidence the report cites. No automatic note rewrite or space
insertion is part of this diagnostic.

## Finite production-request witnesses

When a reconstruction fails to reproduce a production response, an additional
`"requests"` sub-dict inside `FEATURES["raw_arguments"]` (passed to
`RawArgumentRecorder`) retains original request entity bytes for an unexecuted
replay:

```python
{
    "enabled": True,
    "sessions": ["*"],
    "max_bytes": 33554432,
    "directory": "/absolute/evidence/path",
    "requests": {"sessions": ["*"], "agents": ["conductor"], "max_records": 4},
}
```

This uses the existing original-body hand-off to the same worker, never a new
reader or a relay-side disk write. It is disabled unless the request selection
and positive `max_records` are supplied. Each `request-0001.json` etc. contains
an exact reversible UTF-8 request body, size/hash and exchange identity, **no
headers**. It can contain the full private conversation and tool definitions.
Each envelope is bounded by `max_bytes`, in addition to the two event-ring files;
at these settings this boot writes at most four 32 MiB request slots. Later
enabled boots replace the same slots. Lowering the configured slot count does
not delete retained evidence in higher old slots: remove those explicitly when
the investigation releases them. Turn this option off as soon as the sample is
collected. These original bytes precede the existing effort-update transform.
