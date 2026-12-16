"""Real-boundary proofs for scripts/claude_records.py::read_tail_records."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import claude_records as cr  # noqa: E402


def test_read_tail_records_empty_and_small_file_reach_start(tmp_path: Path) -> None:
    empty = tmp_path / "empty.jsonl"
    empty.write_bytes(b"")
    assert cr.read_tail_records(empty, max_bytes=1024) == ([], 0, 0, True)

    small = tmp_path / "small.jsonl"
    rows = [
        {"uuid": "u-1", "type": "user", "message": {"content": "first"}},
        {"uuid": "u-2", "type": "assistant", "message": {"id": "m-1", "content": [{"type": "text", "text": "second"}]}},
    ]
    raw = ("\n".join(json.dumps(r) for r in rows) + "\n").encode("utf-8")
    small.write_bytes(raw)

    got, used, size, reached_start = cr.read_tail_records(small, max_bytes=4096, chunk_bytes=32)
    assert got == rows
    assert (used, size, reached_start) == (len(raw), len(raw), True)


def test_read_tail_records_bounded_multi_chunk_skips_split_leading_line_and_earlier_bytes(tmp_path: Path) -> None:
    path = tmp_path / "large.jsonl"
    # Deliberately invalid JSON at the start of the file proves read_tail_records never reads before the tail window.
    head = b"{not-json-at-bof\n" + (b'{"uuid":"old","pad":"' + b"a" * 500 + b'"}\n') * 30
    mid = json.dumps({"uuid": "u-mid", "text": "é" * 80}, ensure_ascii=False).encode("utf-8") + b"\n"
    tail_a = json.dumps({"uuid": "u-tail-a", "text": "alpha"}).encode("utf-8") + b"\n"
    tail_b = json.dumps({"uuid": "u-tail-b", "text": "omega"}).encode("utf-8") + b"\n"
    full = head + mid + tail_a + tail_b
    path.write_bytes(full)

    # Cut strictly inside the multi-byte UTF-8 line `mid`: split leading line is dropped cleanly without UTF-8 error.
    cut_inside_mid = len(tail_a) + len(tail_b) + 17
    records, used, size, reached_start = cr.read_tail_records(path, max_bytes=cut_inside_mid, chunk_bytes=37)
    assert [r["uuid"] for r in records] == ["u-tail-a", "u-tail-b"]
    assert used == cut_inside_mid
    assert size == len(full)
    assert reached_start is False

    # Exact boundary right after a newline keeps both complete lines.
    exact_two = len(tail_a) + len(tail_b)
    records2, used2, size2, reached_start2 = cr.read_tail_records(path, max_bytes=exact_two, chunk_bytes=29)
    assert [r["uuid"] for r in records2] == ["u-tail-a", "u-tail-b"]
    assert (used2, size2, reached_start2) == (exact_two, len(full), False)

    # Window smaller than the final line returns zero complete records without falsely failing JSON decode.
    tiny = len(tail_b) - 5
    records3, used3, size3, reached_start3 = cr.read_tail_records(path, max_bytes=tiny, chunk_bytes=8)
    assert records3 == []
    assert (used3, size3, reached_start3) == (tiny, len(full), False)


def test_read_tail_records_loud_errors_on_corrupt_tail_missing_and_invalid_args(tmp_path: Path) -> None:
    corrupt_small = tmp_path / "corrupt_small.jsonl"
    corrupt_small.write_text('{"uuid":"u-1"}\n{broken\n', encoding="utf-8")
    with pytest.raises(cr.ClaudeReadError) as caught_small:
        cr.read_tail_records(corrupt_small, max_bytes=4096)
    assert caught_small.value.code == "read_failed"
    assert caught_small.value.path == str(corrupt_small)
    assert caught_small.value.line == 2

    corrupt_tail = tmp_path / "corrupt_tail.jsonl"
    prefix = (b'{"uuid":"ok","pad":"' + b"x" * 200 + b'"}\n') * 5
    corrupt_tail.write_bytes(prefix + b'{"uuid":"good"}\n[1, 2, 3]\n')
    with pytest.raises(cr.ClaudeReadError) as caught_non_obj:
        cr.read_tail_records(corrupt_tail, max_bytes=100, chunk_bytes=32)
    assert caught_non_obj.value.code == "read_failed"
    assert caught_non_obj.value.line is None

    bad_utf8 = tmp_path / "bad_utf8.jsonl"
    bad_utf8.write_bytes(prefix + b'{"uuid":"good"}\n\xff\xfe\n')
    with pytest.raises(cr.ClaudeReadError) as caught_utf8:
        cr.read_tail_records(bad_utf8, max_bytes=100, chunk_bytes=32)
    assert caught_utf8.value.code == "read_failed"

    for bad_path in (None, "", "   ", tmp_path / "missing.jsonl", tmp_path):
        with pytest.raises(cr.CopyUnavailableError) as caught_unavail:
            cr.read_tail_records(bad_path, max_bytes=1024)
        assert caught_unavail.value.code == "copy_unavailable"

    small = tmp_path / "ok.jsonl"
    small.write_text('{"uuid":"u-1"}\n', encoding="utf-8")
    for bad_max in (0, -1, True, False, 1.5, "64"):
        with pytest.raises(ValueError):
            cr.read_tail_records(small, max_bytes=bad_max)  # type: ignore[arg-type]
    for bad_chunk in (0, -5, True, False, 2.5, "32"):
        with pytest.raises(ValueError):
            cr.read_tail_records(small, max_bytes=64, chunk_bytes=bad_chunk)  # type: ignore[arg-type]
