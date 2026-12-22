"""Committed program records and reports, plus cache-only Manager stream pages."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import subprocess
import tempfile
import time

from memory import edges, labels, retention, store
from memory import l2_sessions as pages
from oc_export_manifest import (ManifestMissingError, is_manifest_path, unit_ident_for_path,
                                validate_index_manifest, validate_unit_manifest)


ROOTS = ("programs", "reports", "docks")
BATCH_FILES = 64
BATCH_BYTES = 16 * 1024 * 1024
REPORT_ATTRIBUTION_VERSION = "1"
UNIT_RECORD_FIELDS = ("unit_id", "unit_core", "program_profile", "title", "node_uuid",
                      "created_at", "created_day_ny")
RECORD_HEADING = re.compile(r"^(#{1,6}) (?:\[ap:([A-Z0-9]{4,8})\] (.*)|(📇 Card.*))$")
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


# @beacon[
#   id=opc-memory@GitRead,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Pins one nexus-data commit for changed paths and exact blob reads; streams revision-addressed cat-file replies without a whole-batch byte copy and obtains blob sizes before bounded payload batches. Reuses scoped Git logs for dates without reading the working tree.,
# ]
class GitRead:
    """Pinned Git blobs streamed in size-aware batches, without working-tree or whole-batch copies."""

    def __init__(self, path):
        self.path = Path(path)
        self.seconds, self.bytes_read = 0.0, 0
        self.sha = self.git("rev-parse", "HEAD").strip()
        self.read_paths = []
        self._log_roots, self._log_revision, self._log_since = ROOTS, self.sha, None
        self._times = None

    def git(self, *args, binary=False, input_bytes=None):
        started = time.monotonic()
        try:
            result = subprocess.run(
                ["git", "-C", str(self.path), "-c", "core.quotepath=false", *args],
                input=input_bytes, capture_output=True)
        finally:
            self.seconds += time.monotonic() - started
        self.bytes_read += len(result.stdout)
        if result.returncode:
            raise RuntimeError(f"git {args[0]}: {result.stderr.decode('utf-8', 'replace').strip()}")
        return result.stdout if binary else result.stdout.decode("utf-8", "replace")

    def changed(self, previous=None, *, full=False, since=None, roots=ROOTS):
        self._log_roots = roots
        self._log_revision = f"{previous}..{self.sha}" if previous and not full else self.sha
        self._log_since = since if not previous and not full else None
        self._times = None
        if full:
            text = self.git("ls-tree", "-r", "-z", "--name-only", self.sha, "--", *roots)
            return sorted(set(filter(None, text.split("\0"))))
        if previous:
            if previous == self.sha:
                return []
            text = self.git("diff", "--no-renames", "--name-only", "-z", previous, self.sha, "--", *roots)
            return sorted(set(filter(None, text.split("\0"))))
        self._times = self._log_times()
        return sorted(self._times)

    def read(self, paths):
        """Read exactly these paths at the pinned SHA in one cat-file process."""
        self.read_paths.extend(paths)
        return self.read_at(self.sha, paths)

    def read_at(self, rev, paths):
        """Read one blob at a time from one cat-file process, releasing its bytes after decoding."""
        if not paths:
            return {}
        started = time.monotonic()
        files = {}
        try:
            # A file for stderr cannot fill a second pipe while stdout is being drained.
            with tempfile.TemporaryFile() as errors, subprocess.Popen(
                    ["git", "-C", str(self.path), "-c", "core.quotepath=false", "cat-file", "--batch"],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors) as process:
                try:
                    for path in paths:
                        # Request/reply pacing also avoids filling stdin behind a giant stdout reply.
                        process.stdin.write(f"{rev}:{path}\n".encode("utf-8"))
                        process.stdin.flush()
                        header = process.stdout.readline()
                        self.bytes_read += len(header)
                        if not header:
                            errors.seek(0)
                            raise RuntimeError("git cat-file: " + errors.read().decode("utf-8", "replace").strip())
                        header = header.decode("utf-8", "replace").rstrip("\n")
                        if header.endswith(" missing"):
                            files[path] = None
                            continue
                        _, kind, size = header.split()
                        size = int(size)
                        blob = process.stdout.read(size)
                        self.bytes_read += len(blob)
                        separator = process.stdout.read(1)
                        self.bytes_read += len(separator)
                        if len(blob) != size or separator != b"\n":
                            raise RuntimeError("git cat-file returned an incomplete object")
                        files[path] = blob.decode("utf-8", "replace") if kind == "blob" else None
                        del blob
                    process.stdin.close()
                    returncode = process.wait()
                except BaseException:
                    process.kill()
                    raise
                if returncode:
                    errors.seek(0)
                    raise RuntimeError("git cat-file: " + errors.read().decode("utf-8", "replace").strip())
        finally:
            self.seconds += time.monotonic() - started
        return files

    def sizes(self, paths):
        """Get pinned blob sizes without materializing their text; missing paths weigh zero."""
        if not paths:
            return {}
        text = self.git("cat-file", "--batch-check=%(objecttype) %(objectsize)",
                        input_bytes="".join(f"{self.sha}:{path}\n" for path in paths).encode("utf-8"))
        return {path: int(line.split()[1]) if line.startswith("blob ") else 0
                for path, line in zip(paths, text.splitlines(), strict=True)}

    def _log_times(self):
        """One scoped range walk supplies both path selection and file dates."""
        flags = [f"--since={self._log_since}"] if self._log_since else []
        text = self.git("log", *flags, "--format=@@%ct", "--name-only",
                        self._log_revision, "--", *self._log_roots)
        result, current = {}, 0
        for line in text.splitlines():
            if line.startswith("@@"):
                current = int(line[2:]) * 1000
            elif line and line not in result:
                result[line] = current
        return result

    def modified(self, paths):
        """Reuse first-fill dates; incremental dates walk only the changed range."""
        if not paths:
            return {}
        if self._times is None:
            self._times = self._log_times()
        return {path: self._times[path] for path in paths if path in self._times}


def first_since(args, cfg):
    value = getattr(args, "since", None) or f"{cfg.get('first_fill_days', 7)}d"
    instant = pages.date_bound(value, int(time.time() * 1000))
    return datetime.fromtimestamp(instant / 1000, timezone.utc).isoformat()


def frontmatter(text):
    """Read the export's flat identity fields, including unescaped card titles."""
    match = re.match(r"\A\ufeff?---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|$)[\r\n]*", text, re.S)
    if not match:
        return {}, text
    # oc_export_layout.card_text writes titles literally, including ": " and "#".
    # These identity fields are flat scalars, not general YAML documents.
    meta = {}
    for line in match[1].splitlines():
        key, separator, value = line.partition(":")
        if separator:
            meta[key.strip()] = value.strip()
    return meta, text[match.end():]


def ap_core(value):
    text = str(value or "")
    match = pages.AP.search(text)
    return match[1] if match else text or None


def _strip_frontmatter_body(text: str) -> str:
    """Strip a manifested file's header and blank lines in one slice, without parsing header fields."""
    match = re.match(r"\A\ufeff?---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|$)[\r\n]*", text, re.S)
    return text[match.end():] if match else text


def record(raw_title, text, meta, *, suffix=None, depth=1, parent=None):
    title, ap, tags = pages.identity(raw_title)
    return {"suffix": suffix, "title": title, "raw_title": raw_title, "ap": ap,
            "tags": tags, "text": text, "depth": depth, "parent": parent, "frontmatter": meta}


def _manifest_meta(unit_manifest, record_manifest, path):
    """The header-shaped metadata a manifested file's records carry; never read from the file itself."""
    if unit_manifest is None and record_manifest is None:
        return None
    meta = {
        "node": (record_manifest or {}).get("node_uuid") or (unit_manifest or {}).get("node_uuid") or "",
        "ap": ap_core((record_manifest or {}).get("ap_id") or (unit_manifest or {}).get("unit_id")) or "",
        "program": (unit_manifest or {}).get("unit_core") or "",
        "created": (record_manifest or {}).get("created_at") or (unit_manifest or {}).get("created_at") or "",
        "state": (record_manifest or {}).get("export_state") or ("live" if unit_manifest else ""),
    }
    if unit_manifest and Path(path).name in ("CARD.md", "README.md", "PROGRAM.md"):
        meta["title"] = unit_manifest.get("title") or ""
    return meta


# @beacon[
#   id=opc-memory@l3_split_records,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Splits books at AP-ID or Card headings outside code fences and Desk stamps with ROOT CARD and parent keys; chapters stay one record and card titles retain the export's literal punctuation. A manifested file takes its metadata from the manifest (manifest_meta) and never reads the file's own header as schema.,
# ]
def split_records(text, path="PROGRAM.md", *, manifest_meta: dict | None = None):
    """Return ordered record dictionaries; only PROGRAM.md is a book."""
    if manifest_meta is None:
        meta, body = frontmatter(text)
    else:
        meta, body = dict(manifest_meta), _strip_frontmatter_body(text)
    if Path(path).name != "PROGRAM.md":
        heading = re.search(r"(?m)^#{1,6} (.*)$", body)
        raw_title = (meta.get("title") if Path(path).name == "CARD.md" else None) or (
            heading[1] if heading else meta.get("title") or Path(path).stem)
        result = record(raw_title, body, meta)
        result["ap"] = result["ap"] or ap_core(meta.get("ap"))
        return [result]
    lines, boundaries, fence, offset = body.splitlines(keepends=True), [], None, 0
    stamp = None
    for line in lines:
        bare = line.rstrip("\r\n")
        marker = FENCE.match(bare)
        if fence:
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and not marker[2].strip():
                fence = None
        elif marker:
            fence = marker[1]
        elif stamp is None:
            match = RECORD_HEADING.match(bare)
            if match:
                boundaries.append((offset, match))
        if stamp is not None:
            if f"[/desk:{stamp}]" in bare or not bare.strip():
                stamp = None
        else:
            opening = edges._STAMP_OPEN.search(bare)
            if opening and f"[/desk:{opening[1]}]" not in bare[opening.end():]:
                stamp = opening[1]
        offset += len(line)
    root_core = ap_core(meta.get("program") or meta.get("ap"))
    result, stack = [], []
    prefix = body[:boundaries[0][0]] if boundaries else body
    if not boundaries or boundaries[0][1][2] != root_core:
        root_title = meta.get("title") or (f"[ap:{root_core}] Program" if root_core else "Program")
        root = record(root_title, prefix, meta, suffix="ROOT", depth=0)
        root["ap"] = root_core
        result.append(root)
        stack.append((0, "ROOT"))
        prefix = ""
    for index, (start, match) in enumerate(boundaries):
        depth, core = len(match[1]), match[2]
        raw_title = f"[ap:{core}] {match[3]}" if core else match[4]
        suffix = "ROOT" if core and core == root_core else "CARD" if (
            match[4] or (match[3] or "").startswith("📇 Card")) else core
        end = boundaries[index + 1][0] if index + 1 < len(boundaries) else len(body)
        while stack and stack[-1][0] >= depth:
            stack.pop()
        parent = stack[-1][1] if stack and suffix != "ROOT" else None
        result.append(record(raw_title, prefix + body[start:end], meta, suffix=suffix,
                             depth=depth, parent=parent))
        prefix = ""
        stack.append((depth, suffix))
    return result


class ReportText(HTMLParser):
    """Block-aware report text; scripts, styles and SVG never become prose."""

    BLOCKS = {"p", "li", "td", "th", "pre", "blockquote", "div", "section", "article",
              "header", "footer", "tr", "table", "ul", "ol"}
    DROP = {"script", "style", "svg"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts, self.buf, self.suppressed = [], [], []
        self.heading = None
        self.heading_tag = None
        self.mermaid = False
        self.title = ""

    def flush(self):
        text = "".join(self.buf).strip()
        self.buf = []
        if text:
            self.parts.append({"text": text, "heading": self.heading, "mermaid": self.mermaid})

    def handle_starttag(self, tag, attrs):
        if self.suppressed:
            if tag in self.DROP:
                self.suppressed.append(tag)
            return
        if tag in self.DROP:
            self.suppressed.append(tag)
            return
        if re.fullmatch(r"h[1-6]", tag):
            self.flush()
            self.heading_tag = tag
        elif tag in self.BLOCKS:
            self.flush()
            if tag == "pre":
                self.mermaid = "mermaid" in dict(attrs).get("class", "").split()
        elif tag == "br":
            self.buf.append("\n")

    def handle_endtag(self, tag):
        if self.suppressed:
            if tag == self.suppressed[-1]:
                self.suppressed.pop()
            return
        if tag == self.heading_tag:
            heading = "".join(self.buf).strip()
            self.buf = []
            self.heading, self.heading_tag = heading, None
            if not self.title:
                self.title = heading
        elif tag in self.BLOCKS:
            self.flush()
            if tag == "pre":
                self.mermaid = False

    def handle_data(self, data):
        if not self.suppressed:
            self.buf.append(data)

    def markdown(self):
        self.flush()
        parts, previous = [], None
        for item in self.parts:
            if item["heading"] and item["heading"] != previous:
                parts.append("## " + item["heading"])
                previous = item["heading"]
            parts.append("```mermaid\n" + item["text"] + "\n```" if item["mermaid"] else item["text"])
        return "\n\n".join(parts)


def _structural_kind(path: str, suffix: str = "") -> str:
    """Structural filename classification only: CARD.md, README.md/ROOT, HTML reports, else page."""
    norm = str(path or "").replace("\\", "/")
    name = norm.rsplit("/", 1)[-1]
    lower = norm.casefold()
    if name == "CARD.md":
        return "card"
    if name == "README.md" or suffix == "ROOT":
        return "root"
    if lower.startswith("reports/") and lower.endswith((".html", ".htm")):
        return "html-report"
    if re.search(r"(?:^|/)artifacts/[^/]+/index\.html$", lower):
        return "html-report"
    return "page"


# @beacon[
#   id=opc-memory@l3_document,
#   slice_labels=opc-memory-time,
#   kind=ast,
#   comment=Builds current L3 Git record text using structural filenames only (card, root, html-report, page) with zero title/tag kind or path-based program inference: Room-backed HTML reports take program, event_ts (landed_at/created_at), report_ap, and report_kind from report_row; Markdown and unrowed legacy artifacts use unit/record manifests (PROGRAM.md preserves program creation date basis).,
# ]
def document(db, path, item, modified, program_title=None, *, unit_manifest=None,
             record_manifest=None, report_row=None):
    meta = dict(item["frontmatter"])
    if report_row is not None:
        program = report_row.get("home_program")
        export_state = None
        raw_created = report_row.get("landed_at") or report_row.get("created_at")
    else:
        program = unit_manifest["unit_id"] if unit_manifest else None
        export_state = (record_manifest["export_state"] if record_manifest
                        else ("live" if unit_manifest else meta.get("state")))
        if record_manifest is not None:
            raw_created = record_manifest.get("created_at")
        elif unit_manifest is not None:
            raw_created = (unit_manifest.get("created_day_ny") if Path(path).name == "CARD.md"
                           else unit_manifest.get("created_at"))
        else:
            raw_created = meta.get("created")
    key = "nx:" + path + ("#" + item["suffix"] if item["suffix"] else "")
    # CARD.md records the program's Eastern calendar day, not UTC midnight.
    created = (int(datetime.fromisoformat(raw_created).replace(tzinfo=labels.NY).timestamp() * 1000)
               if isinstance(raw_created, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw_created)
               else pages.timestamp(raw_created)) or modified
    kind = _structural_kind(path, item["suffix"])
    meta.update({"tags": item["tags"], "program_created": created})
    if report_row is not None:
        meta.update({
            "report_ap": report_row.get("report_ap"),
            "report_kind": report_row.get("report_kind"),
        })
    elif unit_manifest is not None or record_manifest is not None:
        meta.update({
            "unit_core": unit_manifest["unit_core"] if unit_manifest else None,
            "unit_id": unit_manifest["unit_id"] if unit_manifest else None,
            "program_profile": unit_manifest["program_profile"] if unit_manifest else None,
            "node_uuid": (record_manifest["node_uuid"] if record_manifest
                          else unit_manifest["node_uuid"] if unit_manifest else None),
            "export_state": export_state,
        })
    if Path(path).name == "PROGRAM.md":
        meta["date_basis"] = "program-created"
    author = "program-agent"
    doc = {"key": key, "level": 3, "author": author, "kind": kind,
           "title": item["title"], "program": program, "ap": item["ap"],
           "path": path, "event_ts": created, "modified_ts": modified,
           "export_state": export_state if export_state in ("live", "frozen") else None,
           "meta_json": meta}
    context = (f"Program {program or '(none)'} {program_title or ''} · {kind} · "
               f"{'[ap:' + item['ap'] + ']' if item['ap'] else ''} {item['title']} · "
               f"{datetime.fromtimestamp(created / 1000, labels.NY):%Y-%m-%d}")
    built = pages.verified_page(db, doc, item["text"], context, classify=pages.paragraph_class)
    if item.get("parent"):
        built[2].append({"src": key, "rel": "child_of", "dst": "nx:" + path + "#" + item["parent"],
                         "src_level": 3, "dst_level": 3, "how": "mechanical"})
        built = pages.finish_doc({k: v for k, v in built[0].items()
                                  if k not in ("content_sha", "page_sha")}, built[1], built[2])
    return built


def delete_path(db, path, retained=(), *, level=3, keys=None):
    """Reconcile vanished records using prefetched keys, or one indexed standalone path read."""
    if keys is None:
        keys = [row[0] for row in db.execute(
            "SELECT key FROM docs WHERE level=? AND path=?", (level, path))]
    retained = set(retained)
    gone = [key for key in keys if key not in retained]
    for key in gone:
        store.delete_doc(db, key)
    return len(gone)


# @beacon[
#   id=opc-memory@l3_stream_roots,
#   slice_labels=opc-memory,opc-memory-time,
#   kind=ast,
#   comment=Indexes current Residue Field Notes Board and sub-session pages at their page or subtree modification date excluding Room program roots by canonical AP core or UUID without tag inspection; expired and unchanged pages skip rendering and verification.,
# ]
async def stream_roots(args, cfg, *, wf=None, room=None):
    """Read only the configured root pages, excluding Room program roots cleanly."""
    if wf is None:
        from oc_common import WorkflowyHTTP
        async with WorkflowyHTTP() as connection:
            return await stream_roots(args, cfg, wf=connection, room=room)
    source = pages.MemorySource(wf)
    db = args.store
    now = int(getattr(args, "now_ms", None) or time.time() * 1000)
    counts = {"stream_documents": 0, "stream_pages": 0, "stream_unchanged": 0,
              "stream_deleted": 0, "missing_roots": 0}
    owned_room = None
    if room is None:
        from engine.room import Room
        room = owned_room = Room.open(cfg.get("engine_store_path") if isinstance(cfg, dict) else None)
    try:
        program_cores, program_uuids = pages.room_program_roots(room)

        async def index_page(row, kind, terrain, *, alone=False):
            if pages.is_room_program(row, program_cores, program_uuids):
                key = "wf:" + row["id"]
                old = db.execute("SELECT level FROM docs WHERE key=?", (key,)).fetchone()
                if old and old["level"] == 3:
                    store.delete_doc(db, key)
                    counts["stream_deleted"] += 1
                return
            counts["stream_pages"] += 1
            modified = pages.record_time(row) if alone else terrain.modified(row["id"])
            if retention.is_expired(3, modified, modified, now, cfg, admission=True):
                counts["stream_expired_skipped"] = counts.get("stream_expired_skipped", 0) + 1
                return
            if pages.unchanged(db, {**row, "modifiedAt": modified}, full=getattr(args, "full", False)):
                counts["stream_unchanged"] += 1
                return
            records = [row] if alone else list(terrain.subtree(row["id"]))
            title, text, meta = pages.render_page(
                records, row["id"], program_cores=program_cores, program_uuids=program_uuids)
            meta["stream_root"] = kind
            modified = meta["modified_ts"]
            doc = {"key": "wf:" + row["id"], "level": 3, "author": "manager", "kind": kind,
                   "title": title, "ap": meta["ap"], "event_ts": modified,
                   "modified_ts": modified, "meta_json": meta}
            built = pages.verified_page(db, doc, text, f"{kind} · {title} · modified "
                                        f"{datetime.fromtimestamp(modified / 1000, labels.NY):%Y-%m-%d}",
                                        classify=pages.paragraph_class)
            if pages.write_doc(db, built):
                counts["stream_documents"] += 1
            else:
                counts["stream_unchanged"] += 1

        for kind, handle in cfg.get("stream_roots", {}).items():
            terrain = await pages.snapshot(source, handle)
            if terrain is None:
                counts["missing_roots"] += 1
                continue
            root = terrain.root
            if kind in {"residue", "board"}:
                await index_page(root, kind, terrain, alone=True)
            elif kind == "field-notes":
                await index_page(root, kind, terrain, alone=True)
                for row in terrain.children[root["id"]]:
                    await index_page(row, kind, terrain)
            else:
                for row in terrain.children[root["id"]]:
                    await index_page(row, kind, terrain)
        counts.update(stream_source_bytes=source.bytes_read, stream_daemon_calls=source.calls,
                      stream_daemon_seconds=round(source.seconds, 3))
        return counts
    finally:
        if owned_room is not None:
            owned_room.store.close()


def _in_artifacts_dir(norm: str) -> bool:
    return "/artifacts/" in f"/{norm}"


def _record_path(path: str) -> bool:
    """An L3 record source: HTML reports or Markdown outside /artifacts/, never a manifest."""
    if is_manifest_path(path):
        return False
    if _structural_kind(path) == "html-report":
        return True
    norm = str(path or "").replace("\\", "/").casefold()
    return norm.endswith(".md") and not _in_artifacts_dir(norm)


def _unit_markdown_paths(unit_manifest, indexed_paths=()):
    """All manifest-named and prefetched indexed Markdown paths (excluding /artifacts/*.md) for a full unit refresh."""
    named = [unit_manifest.get(name) for name in ("card_path", "book_path", "index_path")]
    named.extend(record.get("path") for record in unit_manifest.get("records") or ())
    named.extend(indexed_paths)
    return sorted({
        str(path) for path in named
        if path
        and str(path).endswith(".md")
        and not is_manifest_path(str(path))
        and not _in_artifacts_dir(str(path).replace("\\", "/").casefold())
    })


def _manifest_changed_paths(old, new, indexed_paths=()):
    """Ignore timestamp-only noise; refresh changed record entries or the whole affected unit."""
    if old is None or any(old.get(field) != new.get(field) for field in UNIT_RECORD_FIELDS):
        paths = set(_unit_markdown_paths(new, indexed_paths)) | (
            set(_unit_markdown_paths(old)) if old else set())
        # HTML reports use the same unit metadata in document/context as Markdown records.
        paths.update(path for path in indexed_paths if _record_path(path))
        for unit in (old, new):
            for artifact in (unit or {}).get("artifacts") or ():
                paths.update(f"{artifact['repo_dir']}/{name}" for name in artifact.get("files") or ()
                             if _record_path(f"{artifact['repo_dir']}/{name}"))
        return paths
    before = {r["path"]: {k: v for k, v in r.items() if k != "updated_at"}
              for r in old.get("records") or ()}
    after = {r["path"]: {k: v for k, v in r.items() if k != "updated_at"}
             for r in new.get("records") or ()}
    paths = {path for path in before.keys() | after.keys() if before.get(path) != after.get(path)}
    for field in ("card_path", "book_path", "index_path"):
        if old.get(field) != new.get(field):
            paths.update(path for path in (old.get(field), new.get(field)) if path)
    return paths


def _path_batches(paths, sizes, groups=None):
    """Bound aggregate payloads by count and bytes, keeping unit groups separate.

    An indivisible blob larger than the byte budget travels alone, never refused or truncated.
    """
    batch, total, group = [], 0, None
    for path in paths:
        current = groups[path] if groups is not None else None
        size = sizes.get(path, 0)
        if batch and (current != group or len(batch) >= BATCH_FILES or total + size > BATCH_BYTES):
            yield batch
            batch, total = [], 0
        batch.append(path)
        total += size
        group = current
    if batch:
        yield batch


def _manifest_added(reader, previous):
    """True when the root manifest exists at the pinned commit but not at the previous one (a backfill commit)."""
    if not previous or previous == reader.sha:
        return False
    return not reader.git("ls-tree", "--name-only", previous, "--", "manifest.json").strip()


def _is_html_path(path: str) -> bool:
    return str(path or "").lower().endswith((".html", ".htm"))


def _room_reports_by_path(room) -> dict[str, dict]:
    """Page Room.reports(limit=200) until has_more is false; key nexus-data rows by exact artifact_path."""
    by_path: dict[str, dict] = {}
    cursor = None
    while True:
        page = pages._check_room(
            room.reports(limit=200, cursor=cursor, include_briefs=False),
            "reports",
        )
        for item in page.get("items") or ():
            if not isinstance(item, dict):
                continue
            if (item.get("repository") or "nexus-data") != "nexus-data":
                continue
            art_path = item.get("artifact_path")
            if isinstance(art_path, str) and art_path:
                by_path.setdefault(art_path, item)
        if not page.get("has_more"):
            break
        nxt = page.get("next_cursor")
        if not nxt or nxt == cursor:
            raise RuntimeError("room_reports_cursor_stalled")
        cursor = nxt
    return by_path


# @beacon[
#   id=opc-memory@l3_ingest,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Reads manifest-authoritative L3 records at one pinned commit, matching advertised unit manifests strictly by exact index["units"] folder (units_by_folder, ignoring nested non-unit manifest.json files) and failing closed without root or advertised unit manifests (excluding artifacts/ Markdown attachments while keeping HTML reports and program Markdown). Attributes HTML reports from paged Room.reports (until has_more is false, cursor-stall checked) by exact artifact_path (repository in None/"nexus-data", failing closed on Room errors), seeds program titles from docs/index["units"]/units_by_core, and runs a one-time source_watermarks HTML re-projection (report_attribution_version) before publishing watermarks. Reconciles unit-grouped 64-file / 16 MiB batches with one explicit commit each; oversized blobs travel alone and source text is released before chunks are written. Sets the Git watermark and the re-projection mark together, only after every batch and the Manager streams succeed, so an interrupted run keeps its completed batches and resumes without claiming full coverage.,
# ]
def ingest(args, cfg, *, wf=None, repo=None, room=None):
    """Stream resumable L3 batches with early text release and heap trim; publish only complete coverage."""
    db = args.store
    now = int(getattr(args, "now_ms", None) or time.time() * 1000)
    reader = repo or GitRead(cfg["nexus_data"])
    previous = (store.get_watermark(db, "l3_nexus") or {}).get("cursor_text")
    raw_index = reader.read(["manifest.json"]).get("manifest.json")
    if raw_index is None:
        raise ManifestMissingError("Root manifest.json is missing at HEAD.")
    index = validate_index_manifest(json.loads(raw_index))
    changed = reader.changed(previous, full=getattr(args, "full", False),
                              since=first_since(args, cfg) if not previous else None)
    indexed_modified = {row[0]: row[1] for row in db.execute(
        "SELECT path, MAX(modified_ts) FROM docs WHERE level=3 AND path IS NOT NULL GROUP BY path")}
    indexed_keys = {}
    for row in db.execute("SELECT path, key FROM docs WHERE level=3 AND path IS NOT NULL"):
        indexed_keys.setdefault(row[0], []).append(row[1])
    indexed_units = {}
    for path in indexed_keys:
        indexed_units.setdefault(unit_ident_for_path(index, path), []).append(path)
    paths = sorted({path for path in changed if _record_path(path)})
    report_reproject = (
        (store.get_source_watermark(db, "l3_nexus", "report_attribution_version") or {}).get("signature")
        != REPORT_ATTRIBUTION_VERSION
    )
    reproject_paths = (
        {path for path in indexed_keys if _is_html_path(path) and _record_path(path)}
        if report_reproject else set()
    )
    if reproject_paths:
        paths = sorted(set(paths) | reproject_paths)
    folders = {}
    for path in paths:
        core = unit_ident_for_path(index, path)
        if core:
            folders[core] = str((index.get("units") or {}).get(core, {}).get("folder") or "")
    units_by_folder = {}
    for core, entry in (index.get("units") or {}).items():
        folder = str((entry or {}).get("folder") or "").rstrip("/")
        if folder:
            units_by_folder[folder] = core
    advertised = {}
    for path in changed:
        if path == "manifest.json" or not is_manifest_path(path):
            continue
        folder = path[: -len("/manifest.json")]
        core = units_by_folder.get(folder)
        if core:
            advertised[folder] = core
    if _manifest_added(reader, previous):
        for folder, core in units_by_folder.items():
            advertised.setdefault(folder, core)
    manifest_paths = [f"{folder}/manifest.json" for folder
                      in sorted(set(folders.values()) | set(advertised)) if folder]
    manifest_cores = {f"{folder}/manifest.json": core for core, folder in folders.items() if folder}
    manifest_cores.update({f"{folder}/manifest.json": core for folder, core in advertised.items()})
    units_by_core, records_by_path, expanded = {}, {}, {}
    for batch in _path_batches(manifest_paths, reader.sizes(manifest_paths)):
        raw_units = reader.read(batch)
        for path in batch:
            raw = raw_units.pop(path)
            if raw is None:
                raise ManifestMissingError(f"{path} is missing.")
            units_by_core[manifest_cores[path]] = validate_unit_manifest(json.loads(raw))
            del raw
        del raw_units
    old_units = reader.read_at(previous, [f"{folder}/manifest.json" for folder in sorted(advertised)]) \
        if previous and advertised else {}
    for folder, core in sorted(advertised.items()):
        unit_manifest = units_by_core[core]
        old_raw = old_units.pop(f"{folder}/manifest.json", None)
        old_manifest = validate_unit_manifest(json.loads(old_raw)) if old_raw is not None else None
        stamp = reader.modified([f"{folder}/manifest.json"]).get(f"{folder}/manifest.json") or now
        for path in _manifest_changed_paths(old_manifest, unit_manifest, indexed_units.get(core, ())):
            expanded.setdefault(path, stamp)
        del old_raw, old_manifest
    del old_units
    for unit_manifest in units_by_core.values():
        for record_entry in unit_manifest.get("records") or ():
            records_by_path[record_entry["path"]] = record_entry
    paths = {path for path in set(paths) | set(expanded) if _record_path(path)}
    groups = {path: unit_ident_for_path(index, path) or "" for path in paths}
    paths = sorted(paths, key=lambda path: (groups[path], path))
    modified = reader.modified(paths)
    for path, stamp in expanded.items():
        if not modified.get(path):
            modified[path] = int(indexed_modified.get(path) or 0) or stamp
    for path in reproject_paths:
        if not modified.get(path):
            modified[path] = int(indexed_modified.get(path) or 0) or now
    counts = {"files": len(paths), "documents": 0, "unchanged": 0, "deleted": 0,
              "commit": reader.sha}
    titles = {row["program"]: row["title"] for row in db.execute(
        "SELECT program,title FROM docs WHERE level=3 AND kind='root' AND program IS NOT NULL")}
    titles.update({
        entry["unit_id"]: entry["title"]
        for entry in (index.get("units") or {}).values()
        if isinstance(entry, dict) and entry.get("unit_id") and entry.get("title")
    })
    titles.update({unit["unit_id"]: unit.get("title") for unit in units_by_core.values() if unit.get("unit_id")})
    owned_room = None
    active_room = room

    def _get_room():
        nonlocal owned_room, active_room
        if active_room is None:
            from engine.room import Room
            active_room = owned_room = Room.open(
                cfg.get("engine_store_path") if isinstance(cfg, dict) else None
            )
        return active_room

    try:
        reports_by_path = (
            _room_reports_by_path(_get_room())
            if any(_is_html_path(path) for path in paths)
            else {}
        )
        sizes = reader.sizes(paths)
        for batch in _path_batches(paths, sizes, groups):
            files = reader.read(batch)
            # Enclose the first upsert's savepoint as well as edges.copy_of in this batch transaction.
            if not db.in_transaction:
                db.execute("BEGIN")
            try:
                for path in batch:
                    text = files.pop(path)
                    unit_manifest = units_by_core.get(groups[path])
                    record_manifest = records_by_path.get(path)
                    report_row = None
                    program = unit_manifest["unit_id"] if unit_manifest else None
                    items = []
                    if text is not None:
                        if _is_html_path(path):
                            parser = ReportText()
                            parser.feed(text)
                            parser.close()
                            ident = Path(path).parent.name
                            report_row = reports_by_path.get(path)
                            if report_row is not None:
                                program = report_row.get("home_program")
                                ap = ap_core(report_row.get("report_ap")) or ident
                                item = record(parser.title or report_row.get("title") or ident,
                                              parser.markdown(), {})
                                item["ap"] = ap
                            else:
                                item = record(parser.title or ident, parser.markdown(), {})
                                item["ap"] = ident
                            items = [item]
                            del parser
                        else:
                            items = split_records(
                                text, path, manifest_meta=_manifest_meta(unit_manifest, record_manifest, path))
                    del text
                    retained = []
                    for item in items:
                        built = document(db, path, item, modified.get(path, 0), titles.get(program),
                                         unit_manifest=unit_manifest, record_manifest=record_manifest,
                                         report_row=report_row)
                        del item["text"]
                        if retention.is_expired(3, built[0]["event_ts"], built[0].get("modified_ts"),
                                                now, cfg, admission=True):
                            counts["expired_skipped"] = counts.get("expired_skipped", 0) + 1
                            continue
                        retained.append(built[0]["key"])
                        if pages.write_doc(db, built):
                            counts["documents"] += 1
                        else:
                            counts["unchanged"] += 1
                    counts["deleted"] += delete_path(db, path, retained, keys=indexed_keys.get(path, ()))
                    # Do not carry the last parsed record or chunk payload into the next read batch.
                    del items
                    item = built = None
                del files
                db.commit()
                if sum(sizes.get(path, 0) for path in batch) >= 4 * 1024 * 1024:
                    store.trim_heap()
            except BaseException:
                db.rollback()
                raise
        counts.update(asyncio.run(stream_roots(args, cfg, wf=wf, room=active_room)))
        counts.update(git_seconds=round(reader.seconds, 3), git_bytes=reader.bytes_read)
        if previous != reader.sha:
            store.set_watermark(db, "l3_nexus", cursor_text=reader.sha)
        if report_reproject:
            store.set_source_watermark(
                db, "l3_nexus", "report_attribution_version", signature=REPORT_ATTRIBUTION_VERSION,
            )
        db.commit()
        return counts
    finally:
        if owned_room is not None:
            owned_room.store.close()
