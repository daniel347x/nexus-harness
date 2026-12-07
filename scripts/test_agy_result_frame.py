"""Exact App frame classification, with unchanged delivery payload-boundary semantics."""
import hashlib

import pytest

from claude_headless.agy_delivery_evidence import _payloads
from claude_headless.agy_result_codec import partition_utf8, render_chunks


def frames(text="First line\nSecond line é", budget=6000, native_error=None):
    raw = text.encode("utf-8")
    origin = {
        "native_session_id": "native-fixture",
        "tool_call_id": "call-fixture",
        "result_id": "result-fixture",
        "tool_name": "mcp_workflowy_node",
        "original_error": {"state": "not_error", "native_error": native_error},
        "source_bytes": len(raw),
        "source_sha256": hashlib.sha256(raw).hexdigest(),
        "context_epoch": 0,
    }
    return render_chunks(origin, partition_utf8(raw, budget))


def wrap(frame, metadata=False):
    text = "<USER_REQUEST>\n" + frame + "\n</USER_REQUEST>"
    if metadata:
        text += "\n<ADDITIONAL_METADATA>\nFixture metadata.\n</ADDITIONAL_METADATA>"
    return text


@pytest.mark.parametrize("metadata", [None, False, True])
@pytest.mark.parametrize("body,budget", [
    ("First line\nSecond line é\n", 6000),
    ("A" * 19 + "é" * 20 + "Z" * 23, 24),
    ("Literal </USER_REQUEST> and\n<USER_REQUEST>\n"
     "BEGIN TOOL RESULT DATA\nnot another envelope\n"
     "</USER_REQUEST>\n<ADDITIONAL_METADATA>\nquoted\n</ADDITIONAL_METADATA>", 6000),
])
def test_result_frame_identifies_codec_frames_in_wrapper(metadata, body, budget):
    from claude_headless.agy_delivery_evidence import result_frame
    for index, frame in enumerate(frames(body, budget)):
        candidate = frame if metadata is None else wrap(frame, metadata)
        assert result_frame(candidate, "native-fixture") == {
            "result_id": "result-fixture", "index": index}


def non_frames(frame):
    """Each negative changes a canonical frame or its external boundary, not its owner."""
    lines = frame.split("\n")
    changes = [
        (0, "BEGIN TOOL RESULT DATA cropped"),
        (1, "native_session_id: foreign"),
        (2, "tool_call_id: "),
        (2, "tool_call_id: call\ridentity"),
        (2, "tool_call_id: call\nidentity"),
        (3, "result_id: "),
        (4, "tool_name:mcp_workflowy_node"),
        (4, "tool_name: "),
        (5, "original_error: not JSON"),
        (5, 'original_error: {"state":"not_error","other":null}'),
        (5, 'original_error: {"state":"future","native_error":null}'),
        (5, 'original_error: {"native_error":null,"state":"not_error"}'),
        (6, "chunk: 1 of 1"),
        (6, "chunk: -1 of 1"),
        (6, "chunk: 00 of 1"),
        (6, "chunk: 0 of 0"),
        (7, "UTF-8 byte range: [0, 999999)"),
        (7, "UTF-8 byte range: [1, 2)"),
        (7, "UTF-8 byte range: [a, b)"),
        (8, "source bytes: 0; source SHA-256: " + "a" * 64),
        (8, "source bytes: 100; source SHA-256: " + "z" * 64),
        (8, "source bytes: 100, source SHA-256: " + "a" * 64),
        (9, "chunk SHA-256: " + "a" * 64),
        (9, "chunk SHA-256: " + "z" * 64),
        (10, "Different source authority."),
        (-1, "END TOOL RESULT DATA · different · 0"),
    ]
    for index, replacement in changes:
        altered = list(lines)
        altered[index] = replacement
        yield "\n".join(altered)
    yield "\n".join(lines[:8])
    yield "\n".join(lines[:-1])
    yield frame + "\n" + frame
    yield frame + frame
    yield frame + "\nTrailing prose."
    yield wrap(frame) + "\nTrailing prose."
    yield "A quoted frame:\n" + frame
    yield wrap(wrap(frame))
    altered = list(lines)
    altered[11] = "Changed body: " + altered[11]
    yield "\n".join(altered)


def test_result_frame_rejects_non_frames():
    from claude_headless.agy_delivery_evidence import result_frame
    for candidate in non_frames(frames()[0]):
        assert result_frame(candidate, "native-fixture") is None, repr(candidate)
    assert result_frame(frames()[0], "another session") is None
    assert result_frame(None, "native-fixture") is None


def legacy_payloads(text, by_frame):
    """Frozen pre-extraction oracle, including first-match return and wrapper-tail rejection."""
    found = by_frame.get(text)
    if found is not None:
        yield found, text
        return
    if not text.startswith("<USER_REQUEST>\n"):
        return
    if text.endswith("\n</USER_REQUEST>"):
        payload = text[len("<USER_REQUEST>\n"):-len("\n</USER_REQUEST>")]
        found = by_frame.get(payload)
        if found is not None:
            yield found, payload
        return
    if not text.endswith("\n</ADDITIONAL_METADATA>"):
        return
    boundary = "\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\n"
    cut = text.find(boundary)
    tags = ("<USER_REQUEST>", "</USER_REQUEST>", "<ADDITIONAL_METADATA>", "</ADDITIONAL_METADATA>")
    while cut != -1:
        tail = text[cut + len(boundary):-len("\n</ADDITIONAL_METADATA>")]
        if not any(tag in tail for tag in tags):
            payload = text[len("<USER_REQUEST>\n"):cut]
            found = by_frame.get(payload)
            if found is not None:
                yield found, payload
                return
        cut = text.find(boundary, cut + 1)


def test_payload_candidates_preserve_payloads():
    for body in ("Plain payload", "a\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\n"
                 "inner tail\n</ADDITIONAL_METADATA>\nb", "BEGIN TOOL RESULT DATA\nquoted"):
        frame = frames(body)[0]
        cases = [frame, wrap(frame), wrap(frame, True), wrap(wrap(frame)),
                 wrap(frame, True).replace("Fixture metadata.", "<USER_REQUEST>"),
                 "prefix" + frame, wrap(frame) + "suffix", frame + frame]
        for text in cases:
            # Include arbitrary exact dictionary hits, not just codec frames.
            for by_frame in ({frame: 0}, {text: 9, frame: 0}, {}):
                assert list(_payloads(text, by_frame)) == list(legacy_payloads(text, by_frame))
