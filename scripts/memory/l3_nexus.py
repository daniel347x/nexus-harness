"""Committed program records and reports, plus cache-only Manager stream pages."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from html.parser import HTMLParser
import io
import json
from pathlib import Path
import re
import subprocess
import time

from memory import edges, labels, retention, store
from memory import l2_sessions as pages
import record_kinds
from oc_export_manifest import (ManifestMissingError, is_manifest_path, unit_ident_for_path,
                                validate_index_manifest, validate_unit_manifest)


ROOTS = ("programs", "reports", "docks")
RECORD_HEADING = re.compile(r"^(#{1,6}) (?:\[ap:([A-Z0-9]{4,8})\] (.*)|(📇 Card.*))$")
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


# @beacon[
#   id=opc-memory@GitRead,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Pins one nexus-data commit for changed-path selection and exact blob reads; reuses the first-fill log for file dates and limits incremental metadata walks to the changed commit range without reading the working tree.,
# ]
class GitRead:
    """One pinned Git snapshot, read only; no working-tree enumeration."""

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
                input=input_bytes, capture_output=True, timeout=600)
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
        if not paths:
            return {}
        self.read_paths.extend(paths)
        raw = self.git("cat-file", "--batch", binary=True,
                       input_bytes="".join(f"{self.sha}:{path}\n" for path in paths).encode("utf-8"))
        stream, files = io.BytesIO(raw), {}
        for path in paths:
            header = stream.readline().decode("utf-8", "replace").rstrip("\n")
            if header.endswith(" missing"):
                files[path] = None
                continue
            _, kind, size = header.split()
            size = int(size)
            blob = stream.read(size)
            if stream.read(1) != b"\n":
                raise RuntimeError("git cat-file returned an incomplete object")
            files[path] = blob.decode("utf-8", "replace") if kind == "blob" else None
        return files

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
    match = re.match(r"\A\ufeff?---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|$)", text, re.S)
    if not match:
        return {}, text
    # oc_export_layout.card_text writes titles literally, including ": " and "#".
    # These identity fields are flat scalars, not general YAML documents.
    meta = {}
    for line in match[1].splitlines():
        key, separator, value = line.partition(":")
        if separator:
            meta[key.strip()] = value.strip()
    return meta, text[match.end():].lstrip("\r\n")


def ap_core(value):
    text = str(value or "")
    match = pages.AP.search(text)
    return match[1] if match else text or None


def _strip_frontmatter_body(text: str) -> str:
    """A file's body without a leading `--- … ---` block, read without `frontmatter()` (a manifested file)."""
    match = re.match(r"\A\ufeff?---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|$)", text, re.S)
    return text[match.end():].lstrip("\r\n") if match else text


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


# @beacon[
#   id=opc-memory@l3_document,
#   slice_labels=opc-memory-time,
#   kind=ast,
#   comment=Builds current L3 Git record text from the unit and record manifests (program, export state, node identity and creation; a manifested file's own header is never read as schema), projecting a manifested record_kind through H05 record_kinds.retrieval_kind_of so docs.kind stays inside the locked L3 vocabulary while meta keeps the raw kind, falling back to the direct unit's frontmatter only for an unmanifested file; book records inherit program creation and keep the file modification time separately.,
# ]
def document(db, path, item, modified, program_title=None, *, unit_manifest=None, record_manifest=None):
    meta = dict(item["frontmatter"])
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
               if raw_created and re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw_created)
               else pages.timestamp(raw_created)) or modified
    if record_manifest is not None:
        kind = (record_kinds.retrieval_kind_of(record_manifest["record_kind"])
                or labels.kind_of_title(item["raw_title"], item["tags"], path))
    elif Path(path).name == "CARD.md":
        kind = "card"
    elif Path(path).name == "README.md" or item["suffix"] == "ROOT":
        kind = "root"
    else:
        kind = labels.kind_of_title(item["raw_title"], item["tags"], path)
    if item["suffix"] == "ROOT" and kind == "other":
        kind = "root"
    meta.update({"tags": item["tags"], "program_created": created})
    if unit_manifest is not None or record_manifest is not None:
        meta.update({
            "unit_core": unit_manifest["unit_core"] if unit_manifest else None,
            "unit_id": unit_manifest["unit_id"] if unit_manifest else None,
            "program_profile": unit_manifest["program_profile"] if unit_manifest else None,
            "node_uuid": (record_manifest["node_uuid"] if record_manifest
                          else unit_manifest["node_uuid"] if unit_manifest else None),
            "record_kind": record_manifest["record_kind"] if record_manifest else kind,
            "export_state": export_state,
        })
    if Path(path).name == "PROGRAM.md":
        meta["date_basis"] = "program-created"
    author = "manager" if re.search(r"Manager-Session-\d{3,4}(?:-[a-z])? writes", item["title"]) or (
        "🚜" in item["title"]) else "program-agent"
    doc = {"key": key, "level": 3, "author": author, "kind": kind,
           "title": item["title"], "program": program, "ap": item["ap"],
           "path": path, "event_ts": created, "modified_ts": modified,
           "export_state": meta.get("state") if meta.get("state") in ("live", "frozen") else None,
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


def delete_path(db, path, retained=(), *, level=3):
    gone = [row[0] for row in db.execute("SELECT key FROM docs WHERE level=? AND path=?", (level, path))
            if row[0] not in retained]
    for key in gone:
        store.delete_doc(db, key)
    return len(gone)


# @beacon[
#   id=opc-memory@l3_stream_roots,
#   slice_labels=opc-memory,opc-memory-time,
#   kind=ast,
#   comment=Indexes current Residue Field Notes Board and sub-session pages at their page or subtree modification date without per-line dates; expired and unchanged pages skip rendering and verification.,
# ]
async def stream_roots(args, cfg, *, wf=None):
    """Read only the configured root pages, with retention and modified-time skips."""
    if wf is None:
        from oc_common import WorkflowyHTTP
        async with WorkflowyHTTP() as connection:
            return await stream_roots(args, cfg, wf=connection)
    source = pages.MemorySource(wf)
    db = args.store
    now = int(getattr(args, "now_ms", None) or time.time() * 1000)
    counts = {"stream_documents": 0, "stream_pages": 0, "stream_unchanged": 0,
              "stream_deleted": 0, "missing_roots": 0}

    async def index_page(row, kind, terrain, *, alone=False):
        if "#prog-root" in pages.plain(row.get("name")).split():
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
        title, text, meta = pages.render_page(records, row["id"])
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


def _record_path(path: str) -> bool:
    """An L3 record source: Markdown or an HTML report, never a manifest."""
    return not is_manifest_path(path) and (
        path.endswith(".md") or labels.kind_of_title("", path=path) == "html-report")


def _unit_markdown_paths(db, unit_manifest, folder):
    """Every Markdown path one unit's manifest — or its already-indexed L3 docs — names under `folder`; a
    removed or renamed record is re-read (and so reconciled) by this one list."""
    named = [unit_manifest.get(name) for name in ("card_path", "book_path", "index_path")]
    named.extend(record.get("path") for record in unit_manifest.get("records") or ())
    named.extend(row[0] for row in db.execute(
        "SELECT DISTINCT path FROM docs WHERE level=3 AND substr(path, 1, ?) = ?",
        (len(folder) + 1, folder + "/")))
    return sorted({str(path) for path in named
                   if path and str(path).endswith(".md") and not is_manifest_path(str(path))})


def _manifest_added(reader, previous):
    """True when the root manifest exists at the pinned commit but not at the previous one (a backfill commit)."""
    if not previous or previous == reader.sha:
        return False
    return not reader.git("ls-tree", "--name-only", previous, "--", "manifest.json").strip()


# @beacon[
#   id=opc-memory@l3_ingest,
#   slice_labels=opc-memory,
#   kind=ast,
#   comment=Reads changed program Markdown and HTML reports at one pinned Git commit with shared scoped logs for paths and dates, skipping sources past L3's retention window, replacing vanished records and verifying relays; reads the root manifest.json first (a missing one raises ManifestMissingError naming manifest-backfill), takes unit/record identity from <unit>/manifest.json blobs at the same commit and raises ManifestMissingError for an advertised folder without one instead of a live frontmatter fallback, never indexes a manifest.json, and partitions cache-only Manager stream exports and unchanged pages. A changed unit manifest, or a root manifest added since the previous commit, expands that unit's card, book, index, records and indexed doc paths into this run with a non-zero modification date, so a manifest-only commit refreshes L3's metadata without admitting the manifest itself.,
# ]
def ingest(args, cfg, *, wf=None, repo=None):
    db = args.store
    now = int(getattr(args, "now_ms", None) or time.time() * 1000)
    reader = repo or GitRead(cfg["nexus_data"])
    previous = (store.get_watermark(db, "l3_nexus") or {}).get("cursor_text")
    raw_index = reader.read(["manifest.json"]).get("manifest.json")
    if raw_index is None:
        raise ManifestMissingError(
            "Root manifest.json is missing at HEAD; run `oc.sh export manifest-backfill` first.")
    index = validate_index_manifest(json.loads(raw_index))
    changed = reader.changed(previous, full=getattr(args, "full", False),
                             since=first_since(args, cfg) if not previous else None)
    paths = sorted({path for path in changed if _record_path(path)})
    folders = {}
    for path in paths:
        core = unit_ident_for_path(index, path)
        if core:
            folders[core] = str((index.get("units") or {}).get(core, {}).get("folder") or "")
    advertised = {}
    for path in changed:
        if path == "manifest.json" or not is_manifest_path(path):
            continue
        folder = path[: -len("/manifest.json")]
        core = unit_ident_for_path(index, folder)
        if core:
            advertised[folder] = core
    if _manifest_added(reader, previous):
        for core, entry in (index.get("units") or {}).items():
            folder = str((entry or {}).get("folder") or "")
            if folder:
                advertised.setdefault(folder, core)
    raw_units = reader.read([f"{folder}/manifest.json" for folder
                             in sorted(set(folders.values()) | set(advertised)) if folder])
    units_by_core, records_by_path, expanded = {}, {}, {}
    for core, folder in folders.items():
        raw = raw_units.get(f"{folder}/manifest.json")
        if raw is None:
            raise ManifestMissingError(
                f"{folder}/manifest.json is missing; run `oc.sh export manifest-backfill` first.")
        units_by_core[core] = validate_unit_manifest(json.loads(raw))
    for folder, core in sorted(advertised.items()):
        raw = raw_units.get(f"{folder}/manifest.json")
        if raw is None:
            raise ManifestMissingError(
                f"{folder}/manifest.json is missing; run `oc.sh export manifest-backfill` first.")
        unit_manifest = units_by_core.get(core) or validate_unit_manifest(json.loads(raw))
        units_by_core[core] = unit_manifest
        stamp = reader.modified([f"{folder}/manifest.json"]).get(f"{folder}/manifest.json") or now
        for path in _unit_markdown_paths(db, unit_manifest, folder):
            expanded.setdefault(path, stamp)
    for unit_manifest in units_by_core.values():
        for record_entry in unit_manifest.get("records") or ():
            records_by_path[record_entry["path"]] = record_entry
    paths = sorted({path for path in set(paths) | set(expanded) if _record_path(path)})
    files = reader.read(paths)
    modified = reader.modified([path for path, text in files.items() if text is not None])
    for path, stamp in expanded.items():
        if not modified.get(path):
            stored = db.execute("SELECT MAX(modified_ts) FROM docs WHERE level=3 AND path=?", (path,)).fetchone()[0]
            modified[path] = int(stored or 0) or stamp
    counts = {"files": len(paths), "documents": 0, "unchanged": 0, "deleted": 0,
              "commit": reader.sha}
    parsed = {}
    titles = {row["program"]: row["title"] for row in db.execute(
        "SELECT program,title FROM docs WHERE level=3 AND kind='root' AND program IS NOT NULL")}
    for path, text in files.items():
        if text is None:
            continue
        core = unit_ident_for_path(index, path)
        unit_manifest = units_by_core.get(core) if core else None
        record_manifest = records_by_path.get(path)
        if path.endswith(".html"):
            parser = ReportText()
            parser.feed(text)
            parser.close()
            body = parser.markdown()
            ident = Path(path).parent.name
            item = record(parser.title or ident, body, {})
            item["ap"] = ident
            parsed[path] = [item]
        else:
            parsed[path] = split_records(
                text, path, manifest_meta=_manifest_meta(unit_manifest, record_manifest, path))
        if unit_manifest and unit_manifest.get("unit_id"):
            titles.setdefault(unit_manifest["unit_id"], unit_manifest.get("title"))
    for path, text in files.items():
        retained = []
        file_mod = modified.get(path, 0)
        core = unit_ident_for_path(index, path)
        unit_manifest = units_by_core.get(core) if core else None
        record_manifest = records_by_path.get(path)
        program = unit_manifest["unit_id"] if unit_manifest else None
        for item in parsed.get(path, []):
            built = document(db, path, item, file_mod, titles.get(program),
                             unit_manifest=unit_manifest, record_manifest=record_manifest)
            if retention.is_expired(3, built[0]["event_ts"], built[0].get("modified_ts"), now, cfg, admission=True):
                counts["expired_skipped"] = counts.get("expired_skipped", 0) + 1
                continue
            retained.append(built[0]["key"])
            if pages.write_doc(db, built):
                counts["documents"] += 1
            else:
                counts["unchanged"] += 1
        counts["deleted"] += delete_path(db, path, retained)
    counts.update(asyncio.run(stream_roots(args, cfg, wf=wf)))
    counts.update(git_seconds=round(reader.seconds, 3), git_bytes=reader.bytes_read)
    if previous != reader.sha:
        store.set_watermark(db, "l3_nexus", cursor_text=reader.sha)
    db.commit()
    return counts
