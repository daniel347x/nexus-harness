"""Append-only SQLite store for Manager App v2 (3 tables: sessions, turns, cursors; no programs table)."""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import re
import sqlite3
import tempfile
import time
import zlib
from pathlib import Path
from typing import Any

DEFAULT_STATE_DIR = Path.home() / ".local/state/opencode-companion/manager-v2"
DEFAULT_DB_PATH = DEFAULT_STATE_DIR / "v2.sqlite3"
DEFAULT_ARCHIVE_DIR = Path("/mnt/e/__daniel347x/__Files/ManagerLibrary/manager-v2")
THINKING_COMPRESS_THRESHOLD = 512

_UUID_RE = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
_ID_PATTERNS = (
    re.compile(rf"\b(cc-{_UUID_RE})\b"),
    re.compile(rf"\b(agy-{_UUID_RE})\b"),
    re.compile(r"\b(ses_[A-Za-z0-9]{8,64})\b"),
    re.compile(rf"\b(agy-native:{_UUID_RE})\b"),
    re.compile(rf"\b({_UUID_RE})\b"),
)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY,
  runtime TEXT NOT NULL CHECK(runtime IN ('claude','opencode','antigravity')),
  native_id TEXT NOT NULL,
  source_path TEXT,
  program TEXT,
  role TEXT,
  kind TEXT,
  socket TEXT,
  parent_id TEXT,
  title TEXT,
  state TEXT,
  model TEXT,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL,
  turn_count INTEGER NOT NULL DEFAULT 0,
  rev INTEGER NOT NULL DEFAULT 0,
  archived_at INTEGER,
  pruned_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_sessions_updated ON sessions(updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_sessions_program ON sessions(program, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_sessions_runtime_native ON sessions(runtime, native_id);

CREATE TABLE IF NOT EXISTS turns (
  session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  seq INTEGER NOT NULL,
  native_turn_id TEXT,
  role TEXT NOT NULL CHECK(role IN ('user','assistant','system')),
  ts INTEGER NOT NULL,
  text TEXT NOT NULL DEFAULT '',
  thinking TEXT,
  thinking_z BLOB,
  tools_json TEXT,
  model TEXT,
  input_tokens INTEGER,
  output_tokens INTEGER,
  cache_read_tokens INTEGER,
  PRIMARY KEY (session_id, seq)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_turns_native ON turns(session_id, native_turn_id)
  WHERE native_turn_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS cursors (
  source TEXT PRIMARY KEY,
  value_json TEXT NOT NULL,
  updated_at INTEGER NOT NULL
);
"""


def now_ms() -> int:
    return int(time.time() * 1000)


def extract_session_id(raw: str | None) -> str | None:
    """Extract canonical cc-<uuid>, ses_<id>, agy-<uuid>, or agy-native:<uuid> from raw text or a v1 summary."""
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    for idx, pat in enumerate(_ID_PATTERNS):
        m = pat.search(text)
        if m:
            found = m.group(1)
            if idx == 4:  # bare UUID -> Claude canonical id
                return "cc-" + found.lower()
            if found.startswith(("cc-", "agy-", "agy-native:")):
                prefix, rest = found.split("-", 1) if not found.startswith("agy-native:") else ("agy-native", found[11:])
                return f"{prefix}:{rest.lower()}" if prefix == "agy-native" else f"{prefix}-{rest.lower()}"
            return found
    return None


def encode_thinking(text: str | None) -> tuple[str | None, bytes | None]:
    """Store thinking plain when <=512 UTF-8 bytes, else zlib-compressed in thinking_z."""
    if not text:
        return None, None
    raw = text.encode("utf-8")
    if len(raw) <= THINKING_COMPRESS_THRESHOLD:
        return text, None
    return None, zlib.compress(raw, level=6)


def decode_thinking(plain: str | None, blob: bytes | None) -> str | None:
    """Return full UTF-8 thinking text from either plain or zlib-compressed column."""
    if blob is not None:
        return zlib.decompress(blob).decode("utf-8", errors="replace")
    return plain if plain else None


# @beacon[
#   id=opc-v2@open_rw,
#   slice_labels=opc-v2,opc-v2-store,
#   kind=ast,
#   comment=Opens the sole read-write SQLite connection for Manager App v2 with WAL, incremental auto_vacuum, foreign_keys, and the 3-table append-only schema (sessions, turns, cursors; no stored programs table).,
# ]
def open_rw(db_path: Path | str = DEFAULT_DB_PATH) -> sqlite3.Connection:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA auto_vacuum=INCREMENTAL")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA temp_store=MEMORY")
    conn.executescript(SCHEMA_SQL)
    conn.commit()
    return conn


# @beacon[
#   id=opc-v2@open_ro,
#   slice_labels=opc-v2,opc-v2-store,
#   kind=ast,
#   comment=Opens the sole serialized read-only SQLite connection for Manager App v2 (mode=ro, query_only=ON).,
# ]
def open_ro(db_path: Path | str = DEFAULT_DB_PATH) -> sqlite3.Connection:
    path = Path(db_path)
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA query_only=ON")
    conn.execute("PRAGMA temp_store=MEMORY")
    return conn


def get_cursor(conn: sqlite3.Connection, source: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT value_json FROM cursors WHERE source = ?", (source,)).fetchone()
    if row is None:
        return None
    try:
        data = json.loads(row["value_json"])
        return data if isinstance(data, dict) else None
    except ValueError:
        return None


def set_cursor(conn: sqlite3.Connection, source: str, value: dict[str, Any], ts_ms: int | None = None) -> None:
    conn.execute(
        "INSERT INTO cursors(source, value_json, updated_at) VALUES(?, ?, ?) "
        "ON CONFLICT(source) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
        (source, json.dumps(value, separators=(",", ":")), ts_ms if ts_ms is not None else now_ms()),
    )


def upsert_session(
    conn: sqlite3.Connection,
    *,
    sid: str,
    runtime: str,
    native_id: str,
    source_path: str | None = None,
    program: str | None = None,
    role: str | None = None,
    kind: str | None = None,
    socket: str | None = None,
    parent_id: str | None = None,
    title: str | None = None,
    state: str | None = None,
    model: str | None = None,
    created_at: int | None = None,
    updated_at: int | None = None,
) -> bool:
    """Insert or update session metadata without clobbering existing fields with None. Returns True if modified."""
    ts = now_ms()
    created = int(created_at or updated_at or ts)
    updated = int(updated_at or created)
    existing = conn.execute(
        "SELECT source_path, program, role, kind, socket, parent_id, title, state, model, created_at, updated_at "
        "FROM sessions WHERE id = ?",
        (sid,),
    ).fetchone()
    if existing is None:
        conn.execute(
            "INSERT INTO sessions(id, runtime, native_id, source_path, program, role, kind, socket, parent_id, "
            "title, state, model, created_at, updated_at, turn_count, rev) "
            "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 1)",
            (sid, runtime, native_id, source_path, program, role, kind, socket, parent_id, title, state, model, created, updated),
        )
        return True
    merged = {
        "source_path": source_path if source_path is not None else existing["source_path"],
        "program": program if program is not None else existing["program"],
        "role": role if role is not None else existing["role"],
        "kind": kind if kind is not None else existing["kind"],
        "socket": socket if socket is not None else existing["socket"],
        "parent_id": parent_id if parent_id is not None else existing["parent_id"],
        "title": title if title is not None else existing["title"],
        "state": state if state is not None else existing["state"],
        "model": model if model is not None else existing["model"],
        "created_at": min(existing["created_at"], created) if existing["created_at"] else created,
        "updated_at": max(existing["updated_at"], updated),
    }
    changed = any(merged[k] != existing[k] for k in merged)
    if not changed:
        return False
    conn.execute(
        "UPDATE sessions SET source_path=?, program=?, role=?, kind=?, socket=?, parent_id=?, "
        "title=?, state=?, model=?, created_at=?, updated_at=?, rev=rev+1 WHERE id=?",
        (
            merged["source_path"], merged["program"], merged["role"], merged["kind"],
            merged["socket"], merged["parent_id"], merged["title"], merged["state"],
            merged["model"], merged["created_at"], merged["updated_at"], sid,
        ),
    )
    return True


def upsert_turn(
    conn: sqlite3.Connection,
    *,
    session_id: str,
    role: str,
    ts: int,
    text: str = "",
    thinking: str | None = None,
    tools: list[dict[str, Any]] | None = None,
    native_turn_id: str | None = None,
    model: str | None = None,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    cache_read_tokens: int | None = None,
    merge_existing: bool = False,
) -> tuple[int, bool]:
    """Append a turn or update an existing turn matched by native_turn_id. Returns (seq, changed)."""
    tools_json = json.dumps(tools, separators=(",", ":")) if tools else None
    existing = None
    if native_turn_id is not None:
        existing = conn.execute(
            "SELECT seq, role, ts, text, thinking, thinking_z, tools_json, model, "
            "input_tokens, output_tokens, cache_read_tokens FROM turns "
            "WHERE session_id = ? AND native_turn_id = ?",
            (session_id, native_turn_id),
        ).fetchone()

    if existing is not None:
        if merge_existing:
            new_text = _join_chunks(existing["text"], text)
            old_think = decode_thinking(existing["thinking"], existing["thinking_z"])
            new_think = _join_chunks(old_think or "", thinking or "") or None
            old_tools = json.loads(existing["tools_json"]) if existing["tools_json"] else []
            merged_tools = _merge_tools(old_tools, tools or [])
            new_tools_json = json.dumps(merged_tools, separators=(",", ":")) if merged_tools else None
            new_model = model or existing["model"]
            new_in = input_tokens if input_tokens is not None else existing["input_tokens"]
            new_out = output_tokens if output_tokens is not None else existing["output_tokens"]
            new_cache = cache_read_tokens if cache_read_tokens is not None else existing["cache_read_tokens"]
            new_ts = max(existing["ts"], ts)
        else:
            new_text = text
            new_think = thinking or None
            new_tools_json = tools_json
            new_model = model or existing["model"]
            new_in = input_tokens if input_tokens is not None else existing["input_tokens"]
            new_out = output_tokens if output_tokens is not None else existing["output_tokens"]
            new_cache = cache_read_tokens if cache_read_tokens is not None else existing["cache_read_tokens"]
            new_ts = existing["ts"] or ts

        old_think_decoded = decode_thinking(existing["thinking"], existing["thinking_z"])
        if (
            new_text == existing["text"]
            and new_think == old_think_decoded
            and new_tools_json == existing["tools_json"]
            and new_model == existing["model"]
            and new_in == existing["input_tokens"]
            and new_out == existing["output_tokens"]
            and new_cache == existing["cache_read_tokens"]
        ):
            return int(existing["seq"]), False

        t_plain, t_blob = encode_thinking(new_think)
        conn.execute(
            "UPDATE turns SET ts=?, text=?, thinking=?, thinking_z=?, tools_json=?, model=?, "
            "input_tokens=?, output_tokens=?, cache_read_tokens=? WHERE session_id=? AND seq=?",
            (new_ts, new_text, t_plain, t_blob, new_tools_json, new_model, new_in, new_out, new_cache, session_id, existing["seq"]),
        )
        conn.execute(
            "UPDATE sessions SET rev=rev+1, updated_at=MAX(updated_at, ?), model=COALESCE(?, model) WHERE id=?",
            (new_ts, new_model, session_id),
        )
        return int(existing["seq"]), True

    row = conn.execute("SELECT COALESCE(MAX(seq), -1) + 1 AS next_seq FROM turns WHERE session_id = ?", (session_id,)).fetchone()
    seq = int(row["next_seq"])
    t_plain, t_blob = encode_thinking(thinking)
    conn.execute(
        "INSERT INTO turns(session_id, seq, native_turn_id, role, ts, text, thinking, thinking_z, "
        "tools_json, model, input_tokens, output_tokens, cache_read_tokens) "
        "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (session_id, seq, native_turn_id, role, ts, text, t_plain, t_blob, tools_json, model, input_tokens, output_tokens, cache_read_tokens),
    )
    conn.execute(
        "UPDATE sessions SET turn_count=turn_count+1, rev=rev+1, updated_at=MAX(updated_at, ?), "
        "model=COALESCE(?, model) WHERE id=?",
        (ts, model, session_id),
    )
    return seq, True


def patch_tool_result(
    conn: sqlite3.Connection,
    session_id: str,
    call_id: str,
    *,
    status: str,
    out_preview: str,
    out_bytes: int,
    result_offset: int | None = None,
    btrd_offset: int | None = None,
    search_limit: int = 80,
) -> int | None:
    """Attach a tool result preview/offset onto the matching compacted tool call. Returns patched seq or None."""
    rows = conn.execute(
        "SELECT seq, tools_json FROM turns WHERE session_id = ? AND tools_json IS NOT NULL "
        "ORDER BY seq DESC LIMIT ?",
        (session_id, search_limit),
    ).fetchall()
    for row in rows:
        tools = json.loads(row["tools_json"])
        changed = False
        for tool in tools:
            if tool.get("id") != call_id:
                continue
            tool["status"] = status
            if btrd_offset is not None:
                ref = tool.setdefault("ref", {})
                offsets = ref.setdefault("btrd_offsets", [])
                if btrd_offset not in offsets:
                    offsets.append(btrd_offset)
                prev_bytes = int(tool.get("out_bytes") or 0)
                if not tool.get("out_preview") or "retained, not yet delivered" in tool.get("out_preview", ""):
                    tool["out_preview"] = out_preview
                tool["out_bytes"] = max(prev_bytes, out_bytes) if prev_bytes < out_bytes else prev_bytes + out_bytes
            else:
                tool["out_preview"] = out_preview
                tool["out_bytes"] = out_bytes
                if result_offset is not None:
                    tool.setdefault("ref", {})["result_offset"] = result_offset
            changed = True
            break
        if changed:
            conn.execute(
                "UPDATE turns SET tools_json = ? WHERE session_id = ? AND seq = ?",
                (json.dumps(tools, separators=(",", ":")), session_id, row["seq"]),
            )
            conn.execute("UPDATE sessions SET rev = rev + 1 WHERE id = ?", (session_id,))
            return int(row["seq"])
    return None


def _join_chunks(existing: str, incoming: str) -> str:
    if not incoming:
        return existing
    if not existing:
        return incoming
    if incoming in existing:
        return existing
    sep = "\n\n" if not existing.endswith("\n") and not incoming.startswith("\n") else ""
    return existing + sep + incoming


def _merge_tools(existing: list[dict[str, Any]], incoming: list[dict[str, Any]]) -> list[dict[str, Any]]:
    by_id = {t.get("id"): idx for idx, t in enumerate(existing) if t.get("id")}
    out = list(existing)
    for item in incoming:
        tid = item.get("id")
        if tid and tid in by_id:
            merged = dict(out[by_id[tid]])
            for k, v in item.items():
                if v is not None and (k != "out_preview" or v):
                    merged[k] = v
            out[by_id[tid]] = merged
        else:
            if tid:
                by_id[tid] = len(out)
            out.append(item)
    return out


# @beacon[
#   id=opc-v2@prune_old_sessions,
#   slice_labels=opc-v2,opc-v2-store,
#   kind=ast,
#   comment=Daily pruning pass owned by the sole writer: exports closed sessions older than max_age_days (preserving full thinking) to monthly v2-YYYY-MM.jsonl.gz with read-back SHA-256 verification before atomic batched deletes of sessions (cascading turns) and their matching cursors rows plus incremental_vacuum.,
# ]
def prune_old_sessions(
    conn: sqlite3.Connection,
    *,
    archive_dir: Path | str = DEFAULT_ARCHIVE_DIR,
    max_age_days: int = 30,
    current_ms: int | None = None,
    batch_size: int = 50,
    protected_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Export closed sessions older than max_age_days to verified monthly jsonl.gz, then atomically delete sessions and cursors."""
    now = current_ms if current_ms is not None else now_ms()
    cutoff = now - int(max_age_days * 86_400_000)
    protected = protected_ids or set()
    rows = conn.execute(
        "SELECT * FROM sessions WHERE updated_at < ? AND COALESCE(state, '') NOT IN ('open', 'starting') "
        "ORDER BY updated_at ASC",
        (cutoff,),
    ).fetchall()
    candidates = [dict(r) for r in rows if r["id"] not in protected]
    if not candidates:
        return {"pruned": 0, "pruned_ids": [], "pruned_sessions": [], "archived_files": [], "cutoff_ms": cutoff}

    dest_dir = Path(archive_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    by_month: dict[str, list[dict[str, Any]]] = {}
    for sess in candidates:
        month = time.strftime("%Y-%m", time.gmtime(max(0, sess["updated_at"]) / 1000.0))
        by_month.setdefault(month, []).append(sess)

    verified_sessions: list[dict[str, Any]] = []
    archived_files: list[str] = []
    for month, group in sorted(by_month.items()):
        target = dest_dir / f"v2-{month}.jsonl.gz"
        existing_lines: list[bytes] = []
        existing_sids: set[str] = set()
        if target.is_file():
            with gzip.open(target, "rb") as fh:
                for raw_line in fh:
                    if not raw_line.strip():
                        continue
                    existing_lines.append(raw_line)
                    try:
                        existing_sids.add(json.loads(raw_line).get("session", {}).get("id", ""))
                    except ValueError:
                        pass

        new_lines: list[bytes] = []
        group_ids: list[str] = []
        for sess in group:
            group_ids.append(sess["id"])
            if sess["id"] in existing_sids:
                continue
            turn_rows = conn.execute(
                "SELECT seq, native_turn_id, role, ts, text, thinking, thinking_z, tools_json, "
                "model, input_tokens, output_tokens, cache_read_tokens FROM turns "
                "WHERE session_id = ? ORDER BY seq ASC",
                (sess["id"],),
            ).fetchall()
            turns = []
            for tr in turn_rows:
                turns.append({
                    "seq": tr["seq"],
                    "native_turn_id": tr["native_turn_id"],
                    "role": tr["role"],
                    "ts": tr["ts"],
                    "text": tr["text"],
                    "thinking": decode_thinking(tr["thinking"], tr["thinking_z"]),
                    "tools": json.loads(tr["tools_json"]) if tr["tools_json"] else [],
                    "model": tr["model"],
                    "input_tokens": tr["input_tokens"],
                    "output_tokens": tr["output_tokens"],
                    "cache_read_tokens": tr["cache_read_tokens"],
                })
            rec = {"schema": 1, "exported_at": now, "session": sess, "turns": turns}
            new_lines.append((json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"))

        all_lines = existing_lines + new_lines
        expected_hash = hashlib.sha256(b"".join(all_lines)).hexdigest()
        fd, tmp_name = tempfile.mkstemp(prefix=f".v2-{month}-", suffix=".jsonl.gz.tmp", dir=str(dest_dir))
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            with gzip.open(tmp_path, "wb", compresslevel=6) as fh:
                for line in all_lines:
                    fh.write(line)
            # Read-back verification before replacing target or deleting from SQLite.
            readback = hashlib.sha256()
            parsed_ids: set[str] = set()
            with gzip.open(tmp_path, "rb") as fh:
                for line in fh:
                    readback.update(line)
                    obj = json.loads(line)
                    sid_val = obj.get("session", {}).get("id")
                    if sid_val:
                        parsed_ids.add(sid_val)
            if readback.hexdigest() != expected_hash or not set(group_ids).issubset(parsed_ids):
                raise IOError(f"archive read-back verification failed for {target}")
            os.replace(tmp_path, target)
            archived_files.append(str(target))
            verified_sessions.extend(group)
        except Exception:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    # Atomic batched deletes of sessions (ON DELETE CASCADE removes turns) + matching cursors + incremental_vacuum.
    deleted = 0
    pruned_meta: list[dict[str, Any]] = []
    for i in range(0, len(verified_sessions), batch_size):
        chunk = verified_sessions[i : i + batch_size]
        chunk_ids = [s["id"] for s in chunk]
        placeholders = ",".join("?" for _ in chunk_ids)
        conn.execute(f"DELETE FROM sessions WHERE id IN ({placeholders})", chunk_ids)
        cursor_keys: list[str] = []
        for s in chunk:
            rt = str(s.get("runtime") or "")
            sp = s.get("source_path")
            nat = s.get("native_id")
            if rt == "claude" and isinstance(sp, str) and sp:
                cursor_keys.append(f"claude:{sp}")
                try:
                    rp = os.path.realpath(sp)
                    if rp != sp:
                        cursor_keys.append(f"claude:{rp}")
                except OSError:
                    pass
            elif rt == "antigravity" and isinstance(nat, str) and nat:
                cursor_keys.append(f"agy:{nat}")
            pruned_meta.append({
                "id": s["id"],
                "runtime": rt,
                "native_id": nat,
                "source_path": sp,
            })
        if cursor_keys:
            uniq_keys = list(dict.fromkeys(cursor_keys))
            cph = ",".join("?" for _ in uniq_keys)
            conn.execute(f"DELETE FROM cursors WHERE source IN ({cph})", uniq_keys)
        conn.commit()
        deleted += len(chunk_ids)
    conn.execute("PRAGMA incremental_vacuum(200)")
    conn.commit()
    return {
        "pruned": deleted,
        "pruned_ids": [s["id"] for s in pruned_meta],
        "pruned_sessions": pruned_meta,
        "archived_files": archived_files,
        "cutoff_ms": cutoff,
    }
