"""Pure proof of what the native captured boundary shows for one injected result (MasterSpec rev 1 §3.5.3).

``verify_native_delivery(origin, chunks, rows, after_step)`` answers one question for one result and
one batch: after the watermark, did every range of this exact source reach the native trajectory as
complete SYSTEM_SDK USER_INPUT, exactly once, in order and byte-exact, and did an ordinary model
invocation then follow with no checkpoint in between? A retained pointer, a returned plan, hook stdout,
a cropped transcript, an assistant echo or a sampled answer never become a delivered claim here.

Pure: hashlib, json and the sibling codec only. P1 owns source continuity, record-key lookup, transcript
references, durable state and recovery; this module reads no file, waits, inserts nothing and decides
no recovery. It raises ``ValueError`` for malformed caller data (a bad origin or manifest, a
non-integer, repeated or reordered step index, two rows with one cursor, a wrong type) and otherwise
returns a proof; well-formed but insufficient evidence is a non-success dict, never an exception.

Rows are P1's normalized complete records for one verified native trajectory, supplied in native
order and never sorted here: ``{cursor, step_index, type, source, content_texts, model}`` (optional
additive typed ``payload_texts: list[str]`` is preferred when supplied; further facts on a row are
ignored). Only rows with ``step_index > after_step`` (normally ``initialNumSteps - 1``) can prove
the batch. When a row supplies typed ``payload_texts``, only exact whole-frame items in
``payload_texts`` count (no text wrapper parsing). Otherwise (the single flagged external-runtime
fallback for native ``agy`` 1.5.25, which emits no typed payload field on ``SYSTEM_SDK``
``USER_INPUT`` rows), a ``content_texts`` item counts for a range only when it is that range's
whole exact frame, or that whole frame at the payload boundary of the native USER_REQUEST wrapper
observed in the accepted captures: ``<USER_REQUEST>\\n`` + frame + ``\\n</USER_REQUEST>``, then
nothing or a ``\\n<ADDITIONAL_METADATA>\\n…\\n</ADDITIONAL_METADATA>`` tail (its text is not read,
only checked to hold no wrapper tag). A frame inside other text, inside another frame's source
data, after a mismatching outer payload, or twice-wrapped in one item is not a payload boundary.
That wrapper form is an observation, not a documented native API; unknown framing is not silently
accepted.

The proof has exactly these keys::

    state                  accepted | delivered | incomplete | unknown | compacted
    accepted               bool: every range observed once, in order, byte-exact, after the watermark
    delivered              bool: accepted, then an ordinary invocation, with no intervening checkpoint
    reason                 one stable code, listed under REASONS
    range_occurrences      [{index, start, end, count, cursors}] in chunk order; count is the number of
                           eligible payload boundaries and cursors names each, in native order
    native_order           the chunk indices in native step and content-item order, repeats included
    next_invocation        null, or {cursor, step_index, model} of the first PLANNER_RESPONSE from
                           MODEL after the last observed range (after the watermark when none is
                           observed); model stays null when the row has none. In a proof that is not
                           delivered it is diagnostic only.
    intervening_checkpoint null, or {cursor, step_index} of the first CHECKPOINT from the first
                           observed range through the candidate invocation, or through the last row
                           when no invocation exists yet
    reconstructed_bytes    length of the actual contiguous correct prefix recovered from eligible rows
    reconstructed_sha256   SHA-256 of that prefix (of empty bytes when nothing was recovered)

A CHECKPOINT row is never a consuming invocation, whatever usage it carries. A checkpoint after a
witnessed consuming invocation does not erase that proof (P1 projects current residency); a checkpoint
before the first range is not intervening for this batch (P1 owns the epoch prerequisite). A prefix
stops at the first range that is missing, repeated or out of place and never assumes bytes from a
plan. When several range problems exist the reason names the first of duplicate, missing, out of
order; ``range_occurrences`` and ``native_order`` carry the whole picture. An ordinary invocation
observed between ranges does not change the verdict: the candidate is always the first ordinary
invocation after the last observed range, and whether a batch was ever split is P1's queue and
continuity concern. A step gap is not checked here (P1 owns source continuity); a repeated or
reordered step is refused. Other origins' frames are simply not this origin's.
"""
import hashlib
import json

from .agy_result_codec import (BEGIN, BEGIN_V2, FRAME_VERSION, SOURCE_AUTHORITY, _HEX,
                               _end_marker, _error_line, _header_v1, _header_v2,
                               _is_digest, _is_int, _validated_origin, render_chunks)

USER_REQUEST_OPEN = "<USER_REQUEST>\n"
USER_REQUEST_CLOSE = "\n</USER_REQUEST>"
ADDITIONAL_METADATA_OPEN = "\n<ADDITIONAL_METADATA>\n"
ADDITIONAL_METADATA_CLOSE = "\n</ADDITIONAL_METADATA>"
_BOUNDARY = USER_REQUEST_CLOSE + ADDITIONAL_METADATA_OPEN
_TAGS = ("<USER_REQUEST>", "</USER_REQUEST>", "<ADDITIONAL_METADATA>", "</ADDITIONAL_METADATA>")

ROW_KEYS = ("cursor", "step_index", "type", "source", "content_texts", "model")
ELIGIBLE_TYPE = "USER_INPUT"
ELIGIBLE_SOURCE = "SYSTEM_SDK"
INVOCATION_TYPE = "PLANNER_RESPONSE"
INVOCATION_SOURCE = "MODEL"
CHECKPOINT_TYPE = "CHECKPOINT"

STATES = ("accepted", "delivered", "incomplete", "unknown", "compacted")
RESULT_KEYS = ("state", "accepted", "delivered", "reason", "range_occurrences", "native_order",
               "next_invocation", "intervening_checkpoint", "reconstructed_bytes",
               "reconstructed_sha256")
EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()

REASONS = {
    "delivered":
        "Every range was observed exactly once, in order and byte-exact after the watermark, an "
        "ordinary MODEL invocation follows the last range, and no checkpoint lies between.",
    "accepted_awaiting_invocation":
        "Complete acceptance as above, but no later ordinary invocation and no later checkpoint has "
        "been observed yet.",
    "compacted_by_checkpoint":
        "Complete acceptance, then a CHECKPOINT lies from the first range through the candidate "
        "invocation (or through the last supplied row when no invocation exists yet).",
    "unknown_no_eligible_input":
        "No SYSTEM_SDK USER_INPUT row exists after the watermark: nothing at the eligible boundary "
        "was observed, which is neither success nor proof of absence.",
    "incomplete_zero_byte_source":
        "The origin has no range to inject; inline delivery is P1's tool boundary, so an empty plan "
        "never proves an injection.",
    "incomplete_duplicate_range":
        "At least one range's exact frame occurs more than once at eligible boundaries.",
    "incomplete_missing_range":
        "At least one range's exact frame was not observed at an eligible boundary (missing, cropped, "
        "normalized, changed, foreign, echoed or wrongly sourced all appear this way).",
    "incomplete_out_of_order":
        "Every range was observed exactly once, but not in index order.",
}


def _payload_candidates(text):
    """Yield the whole item, then exactly the existing native wrapper payload candidates in order."""
    yield text
    if not text.startswith(USER_REQUEST_OPEN):
        return
    if text.endswith(USER_REQUEST_CLOSE):
        yield text[len(USER_REQUEST_OPEN):-len(USER_REQUEST_CLOSE)]
        return
    if not text.endswith(ADDITIONAL_METADATA_CLOSE):
        return
    # The frame itself may contain the boundary string; only a split whose tail holds no wrapper tag
    # is the structural one, and only an exact whole frame behind it counts.
    cut = text.find(_BOUNDARY)
    while cut != -1:
        tail = text[cut + len(_BOUNDARY):-len(ADDITIONAL_METADATA_CLOSE)]
        if not any(tag in tail for tag in _TAGS):
            yield text[len(USER_REQUEST_OPEN):cut]
        cut = text.find(_BOUNDARY, cut + 1)


def _payloads(text, by_frame):
    """Yield (index, payload) for the frame this content item carries at a payload boundary, if any."""
    for payload in _payload_candidates(text):
        found = by_frame.get(payload)
        if found is not None:
            yield found, payload
            return


# @beacon[
#   id=opc-manager@result_frame,
#   slice_labels=opc-manager,opc-conversation,
#   kind=ast,
#   comment=Classify a whole session-bound v1 or v2 codec frame for display folding by canonical envelope and byte length plus the full v1 chunk digest or 64-bit v2 prefix; this is not original-backed delivery proof, and an unrecognized frame stays visible.,
# ]
def result_frame(text, native_session_id):
    """Classify one whole codec frame at the existing payload boundary, without reading delivery state.

    Both versions require the canonical envelope and exact byte length. V1 checks its full
    chunk digest; v2 checks only a 64-bit display prefix, not original identity or delivery.
    Embedded markers are data. Failed candidates leave the original text visible.
    """
    if not isinstance(text, str):
        return None
    for payload in _payload_candidates(text):
        try:
            if payload.startswith(BEGIN_V2 + "\n"):
                line0, line1, rest = payload.split("\n", 2)
                body, marker = rest.rsplit("\n", 1)
                meta = json.loads(line1)
                if not isinstance(meta, dict) or set(meta) != {"s", "c", "r", "t", "e", "i", "n", "b", "h"}:
                    continue
                index, count, bounds, prefix = meta["i"], meta["n"], meta["b"], meta["h"]
                if (not _is_int(index) or not _is_int(count) or not isinstance(bounds, list)
                        or len(bounds) != 3 or not all(_is_int(value) for value in bounds)
                        or not isinstance(prefix, str) or len(prefix) != 16
                        or not all(char in _HEX for char in prefix)):
                    continue
                start, end, source_bytes = bounds
                origin = _validated_origin({
                    "native_session_id": meta["s"], "tool_call_id": meta["c"],
                    "result_id": meta["r"], "tool_name": meta["t"], "original_error": meta["e"],
                    # Shape validation only: no authoritative source digest occurs in a v2 frame.
                    "source_bytes": source_bytes, "source_sha256": "0" * 64, "context_epoch": 0,
                })
                if (origin["native_session_id"] != native_session_id or not 0 <= index < count
                        or not 0 <= start < end <= source_bytes):
                    continue
                chunk = {"index": index, "start": start, "end": end, "sha256": prefix + "0" * 48}
                if (line0 + "\n" + line1 != _header_v2(origin, chunk, count)
                        or marker != _end_marker(origin["result_id"], index)):
                    continue
                raw = body.encode("utf-8")
                if len(raw) == end - start and hashlib.sha256(raw).hexdigest()[:16] == prefix:
                    return {"result_id": origin["result_id"], "index": index}
                continue
            lines = payload.split("\n", 11)
            if len(lines) != 12 or lines[0] != BEGIN or lines[10] != SOURCE_AUTHORITY:
                continue
            header = "\n".join(lines[:11])
            body, marker = lines[11].rsplit("\n", 1)

            def field(index, prefix):
                if not lines[index].startswith(prefix):
                    raise ValueError("not a codec header field")
                return lines[index][len(prefix):]

            index, count = map(int, field(6, "chunk: ").split(" of "))
            start, end = map(int, field(7, "UTF-8 byte range: [")[:-1].split(", "))
            source_bytes, source_sha = field(8, "source bytes: ").split("; source SHA-256: ")
            origin = _validated_origin({
                "native_session_id": field(1, "native_session_id: "),
                "tool_call_id": field(2, "tool_call_id: "),
                "result_id": field(3, "result_id: "),
                "tool_name": field(4, "tool_name: "),
                "original_error": json.loads(field(5, "original_error: ")),
                "source_bytes": int(source_bytes), "source_sha256": source_sha, "context_epoch": 0,
            })
            chunk_sha = field(9, "chunk SHA-256: ")
            if (origin["native_session_id"] != native_session_id or not 0 <= index < count
                    or not 0 <= start < end <= origin["source_bytes"] or not _is_digest(chunk_sha)):
                continue
            chunk = {"index": index, "start": start, "end": end, "sha256": chunk_sha}
            if (header != _header_v1(origin, _error_line(origin["original_error"]), chunk, count)
                    or marker != _end_marker(origin["result_id"], index)):
                continue
            raw = body.encode("utf-8")
            if len(raw) == end - start and hashlib.sha256(raw).hexdigest() == chunk_sha:
                return {"result_id": origin["result_id"], "index": index}
        except (ValueError, KeyError, TypeError, UnicodeError):
            continue
    return None


def _row_payloads(row, by_frame):
    """Typed-first payload reader: exact frames from optional `payload_texts`, else the flagged wrapper fallback."""
    typed = row.get("payload_texts")
    if typed is not None:
        for content_position, text in enumerate(typed):
            found = by_frame.get(text)
            if found is not None:
                yield content_position, found, text
        return
    # Flagged external-runtime fallback: native agy 1.5.25 emits no typed payload field on SYSTEM_SDK USER_INPUT rows.
    for content_position, text in enumerate(row["content_texts"]):
        for index, payload in _payloads(text, by_frame):
            yield content_position, index, payload


def _validated_rows(rows):
    if not isinstance(rows, list):
        raise ValueError("rows must be a list of normalized native records")
    seen_cursors, previous = set(), None
    for position, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ValueError(f"row {position} must be a dict")
        missing = [key for key in ROW_KEYS if key not in row]
        if missing:
            raise ValueError(f"row {position} lacks " + ", ".join(missing))
        if not isinstance(row["cursor"], str):
            raise ValueError(f"row {position} cursor must be a string")
        if not _is_int(row["step_index"]):
            raise ValueError(f"row {position} needs an integer step_index")
        if not isinstance(row["type"], str) or not isinstance(row["source"], str):
            raise ValueError(f"row {position} needs string type and source")
        if not isinstance(row["content_texts"], list) or not all(
                isinstance(text, str) for text in row["content_texts"]):
            raise ValueError(f"row {position} content_texts must be a list of strings")
        if "payload_texts" in row and row["payload_texts"] is not None:
            if not isinstance(row["payload_texts"], list) or not all(
                    isinstance(text, str) for text in row["payload_texts"]):
                raise ValueError(f"row {position} payload_texts must be a list of strings or null")
        if row["model"] is not None and not isinstance(row["model"], str):
            raise ValueError(f"row {position} model must be a string or null")
        if previous is not None and row["step_index"] <= previous:
            raise ValueError(f"row {position} repeats or reorders native step {row['step_index']}; "
                             "supply the trajectory in native order")
        if row["cursor"] in seen_cursors:
            raise ValueError(f"row {position} repeats the cursor of another row")
        seen_cursors.add(row["cursor"])
        previous = row["step_index"]
    return rows


def _invocation(row):
    return {"cursor": row["cursor"], "step_index": row["step_index"], "model": row["model"]}


# @beacon[
#   id=opc@agy_delivery_evidence.verify_native_delivery,
#   slice_labels=opc-basic,opc-neon-host,
#   kind=ast,
#   comment=Pure exact-range delivery proof over normalized native rows after a watermark for version=2 or legacy version=1 frames; prefer typed payloads with a flagged USER_REQUEST wrapper fallback, distinguish acceptance from a later consuming invocation, and retain checkpoint and recovered-prefix evidence.,
# ]
def verify_native_delivery(origin: dict, chunks: list[dict], rows: list[dict], after_step: int,
                           *, version: int = FRAME_VERSION) -> dict:
    """Prove exact v2 or legacy v1 delivery with full hashes; never reads, waits or writes."""
    frames = render_chunks(origin, chunks, version=version)  # validates full origin and manifest hashes
    if not _is_int(after_step):
        raise ValueError("after_step must be an integer native step index")
    rows = _validated_rows(rows)
    by_frame = {frame: index for index, frame in enumerate(frames)}
    occurrences = []  # (row position, content position, chunk index, payload text) in native order
    eligible = 0
    for position, row in enumerate(rows):
        if (row["step_index"] <= after_step or row["type"] != ELIGIBLE_TYPE
                or row["source"] != ELIGIBLE_SOURCE):
            continue
        eligible += 1
        for content_position, index, payload in _row_payloads(row, by_frame):
            occurrences.append((position, content_position, index, payload))

    return _proof(origin, chunks, rows, after_step, occurrences, eligible)


def _proof(origin, chunks, rows, after_step, occurrences, eligible):
    """Assemble the ten-key proof from the occurrences observed at eligible payload boundaries."""
    counts = [0] * len(chunks)
    cursors = [[] for _ in chunks]
    for position, _, index, _ in occurrences:
        counts[index] += 1
        cursors[index].append(rows[position]["cursor"])

    # The longest leading run of ranges each observed exactly once and in order, taken from the rows.
    recovered = bytearray()
    ranges = 0
    for _, _, index, payload in occurrences:
        chunk = chunks[index]
        if index != ranges or counts[index] != 1:
            break
        text_end = len(payload) - len(_end_marker(origin["result_id"], index)) - 1
        body = payload[text_end - len(chunk["text"]):text_end]
        data = body.encode("utf-8")
        if len(data) != chunk["end"] - chunk["start"] or hashlib.sha256(data).hexdigest() != chunk["sha256"]:
            break
        recovered.extend(data)
        ranges += 1

    last_step = rows[occurrences[-1][0]]["step_index"] if occurrences else after_step
    invocation_row = next((row for row in rows if row["step_index"] > last_step
                           and row["type"] == INVOCATION_TYPE and row["source"] == INVOCATION_SOURCE),
                          None)
    checkpoint_row = None
    if occurrences:
        first_step = rows[occurrences[0][0]]["step_index"]
        limit = invocation_row["step_index"] if invocation_row else rows[-1]["step_index"]
        checkpoint_row = next((row for row in rows if first_step <= row["step_index"] <= limit
                               and row["type"] == CHECKPOINT_TYPE), None)

    complete = ranges == len(chunks) > 0
    if not chunks:
        state, reason, accepted = "incomplete", "incomplete_zero_byte_source", False
    elif not eligible:
        state, reason, accepted = "unknown", "unknown_no_eligible_input", False
    elif complete and checkpoint_row is not None:
        state, reason, accepted = "compacted", "compacted_by_checkpoint", True
    elif complete and invocation_row is not None:
        state, reason, accepted = "delivered", "delivered", True
    elif complete:
        state, reason, accepted = "accepted", "accepted_awaiting_invocation", True
    elif any(count > 1 for count in counts):
        state, reason, accepted = "incomplete", "incomplete_duplicate_range", False
    elif any(count == 0 for count in counts):
        state, reason, accepted = "incomplete", "incomplete_missing_range", False
    else:
        state, reason, accepted = "incomplete", "incomplete_out_of_order", False

    return {
        "state": state,
        "accepted": accepted,
        "delivered": state == "delivered",
        "reason": reason,
        "range_occurrences": [{"index": chunk["index"], "start": chunk["start"], "end": chunk["end"],
                               "count": counts[position], "cursors": cursors[position]}
                              for position, chunk in enumerate(chunks)],
        "native_order": [index for _, _, index, _ in occurrences],
        "next_invocation": _invocation(invocation_row) if invocation_row else None,
        "intervening_checkpoint": ({"cursor": checkpoint_row["cursor"],
                                    "step_index": checkpoint_row["step_index"]}
                                   if checkpoint_row else None),
        "reconstructed_bytes": len(recovered),
        "reconstructed_sha256": hashlib.sha256(recovered).hexdigest(),
    }
