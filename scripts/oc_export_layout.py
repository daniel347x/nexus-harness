#!/usr/bin/env python3
"""nexus-data's layout: where a program, a Dock, a record and an artifact live, and what each file says.

Pure functions only (no Workflowy, no Git, no disk), so the contract in plan.html §4 can be read and tested here:

    programs/‹yyyy›/‹mm›/[quick/]‹dd›--‹AP›--‹first title›/      a program's folder (the root's creation day, Eastern)
      CARD.md                                                   the 📇 card as of the commit
      PROGRAM.md                                                a book: the whole program, while under 256 KiB
      README.md + ‹created›--‹AP or uuid8›--‹first title›.md     chapters: one file per record; a Dock is a folder
      artifacts/‹AP›/‹file›                                     diagrams and reports, named for the page they belong to
    docks/‹AP›--‹name›/                                         a Dock tagged #git--nexus, by the same file rule
    reports/‹yyyy›/‹mm›/‹AP›/                                   a report on a page in no program and no tagged Dock

Names are fixed at birth: the export finds a folder or a file again by the AP-ID (or the first 8 hex of the UUID)
inside its name, never by recomputing the name from today's title. An HTML report's folder is named by the report's
own Anchor Point and found again by that name wherever its program's folder has moved (artifact_globs), which is how
its address, …:8505/r/‹AP›/, holds no path.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import html
import re
import unicodedata
from zoneinfo import ZoneInfo

import nexus_vocab
import record_kinds

EASTERN = ZoneInfo("America/New_York")
CAP_BYTES = 256 * 1024          # a book while the whole program renders under this; chapters above (one way)
QUIET_SECONDS = 120             # a program is committed after two quiet minutes ...
MAX_WAIT_SECONDS = 900          # ... or fifteen at most
TITLE_CUT = 32                  # a program's or a record's first title in a name
DOCK_CUT = 20                   # a Dock's name in a folder name
PATH_LIMIT = 250                # a whole Windows path; a file's title is cut further past it (Windows allows 259)
ARTIFACT_LIMIT = 5 * 1024 * 1024  # over this an artifact is not committed: a pointer, the file stays in the Library
OPT_OUT_TAG = "git--none"       # on a program root: not exported
DOCK_TAG = "git--nexus"         # on a Dock: exported, after its first `oc.sh export now`
ROOT_TAG: str = record_kinds.program_root_tag()
CARD_TAG: str = record_kinds.tags_for("card")[0]
FROZEN_TAG = "frozen"
CARD_FOOTER = "Kept by oc.sh card · a hand edit shows the next time the card is opened."

AP_LEAD = re.compile(r"^\s*\[ap:([A-Za-z0-9]{3,})\]\s*")
AP_ANY = re.compile(r"\[ap:([A-Za-z0-9]{3,})\]")
TRAILING_TAGS = re.compile(r"(?:\s+#[\w-]+)+\s*$")
TAG = re.compile(r"(?:^|\s)#([\w-]+)(?=\s|$)")
TITLE_PREFIX = re.compile(r"^(?:quick\s+)?program\s*[·:]\s*", re.I)
SPLIT_TITLE = re.compile(r"\s+[·—–]\s+|:\s+|\s+-{1,2}\s+")
IDENT_TOKEN = re.compile(r"--([A-Z0-9]{6}|[0-9a-f]{8})(?:--|\.md$|$)")


# ----------------------------------------------------------------------------- names and tags

def name_text(name: str | None) -> str:
    return html.unescape(name or "").strip()


def ap_of(name: str | None) -> str | None:
    """The node's own AP-ID (the leading [ap:…] of its name), upper case, else None."""
    match = AP_LEAD.match(name_text(name))
    return match[1].upper() if match else None


def tags_of(name: str | None) -> list[str]:
    """The trailing tag region of a name, without '#', in order."""
    text = name_text(name)
    match = TRAILING_TAGS.search(text)
    return [t for t in TAG.findall(match.group(0))] if match else []


def has_tag(name: str | None, tag: str) -> bool:
    return tag in tags_of(name)


def plain_title(name: str | None) -> str:
    """The title a person reads: no AP-ID, no trailing tags."""
    text = AP_LEAD.sub("", name_text(name))
    return TRAILING_TAGS.sub("", text).strip()


def is_dock(name: str | None, *, vocab: nexus_vocab.DockVocabulary | None = None) -> bool:
    """An Anchor Dock: a trailing tag of a Dock base, bare or with an active (local/favorite) postfix.

    ``--deprecated`` and every unknown postfix are Dock-family tags but never Dock identity.
    """
    return nexus_vocab.is_dock_name(name, vocab)


def is_program_root(name: str | None) -> bool:
    return has_tag(name, ROOT_TAG)


def is_unit_root(name: str | None, *, vocab: nexus_vocab.DockVocabulary | None = None) -> bool:
    """A root the export keeps as its own folder: a program root, or a Dock tagged #git--nexus."""
    return is_program_root(name) or (is_dock(name, vocab=vocab) and has_tag(name, DOCK_TAG))


def holds_unit(node: "Node", *, vocab: nexus_vocab.DockVocabulary | None = None) -> bool:
    """Does anything beneath this node keep its own folder? Then the node is never a book (no copy twice)."""
    vocabulary = vocab if vocab is not None else nexus_vocab.load_dock_vocabulary()
    return any(is_unit_root(child.name, vocab=vocabulary) or holds_unit(child, vocab=vocabulary)
               for child in node.children)


def is_frozen(name: str | None) -> bool:
    return has_tag(name, FROZEN_TAG)


def short_title(name: str | None) -> str:
    """A program's label for its folder: no emoji run, no 'PROGRAM ·' prefix, the part before the first
    ' · ', ': ' or ' — ' when that part says enough."""
    text = re.sub(r"^[^\w\[(]+", "", plain_title(name))
    text = TITLE_PREFIX.sub("", text).strip()
    head = SPLIT_TITLE.split(text, maxsplit=1)[0].strip()
    return head if len(head) >= 8 else text


def slug(text: str, cut: int) -> str:
    """Lower-case ASCII words joined by '-', at most `cut` characters, never ending in '-'."""
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode("ascii").lower()
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return text[:cut].rstrip("-") if cut > 0 else ""


def ident(node_id: str, name: str | None) -> str:
    """The token a name is found by: the AP-ID, else the first 8 hex of the UUID."""
    return ap_of(name) or node_id.replace("-", "")[:8].lower()


def ident_in(entry: str) -> str | None:
    """The AP-ID or uuid8 inside a folder or file name made by this module, else None."""
    match = IDENT_TOKEN.search(entry)
    return match[1] if match else None


# ----------------------------------------------------------------------------- time

def eastern(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, timezone.utc).astimezone(EASTERN)


def iso_utc(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ----------------------------------------------------------------------------- folders and files

# @beacon[
#   id=oc-export-layout@program_folder,
#   slice_labels=opc-export,
#   kind=ast,
#   comment=A program's folder: programs/yyyy/mm/[quick/]dd--AP--first title, the root's creation day in Eastern time (the Programs list's first date); read once, found afterwards by its AP-ID.,
# ]
def program_folder(created: float, core: str, name: str, quick: bool) -> str:
    """programs/‹yyyy›/‹mm›/[quick/]‹dd›--‹AP›--‹first title›: the root's creation day in Eastern time."""
    day = eastern(created)
    leaf = f"{day:%d}--{core}--{slug(short_title(name), TITLE_CUT) or 'program'}"
    return "/".join(["programs", f"{day:%Y}", f"{day:%m}", *(["quick"] if quick else []), leaf])


def promoted_folder(folder: str) -> str:
    """The same folder out of quick/: the one move a program makes in its life."""
    parts = folder.split("/")
    if len(parts) != 5 or parts[3] != "quick":
        raise ValueError(f"not a quick program folder: {folder}")
    return "/".join(parts[:3] + parts[4:])


def is_quick_folder(folder: str) -> bool:
    parts = folder.split("/")
    return len(parts) == 5 and parts[0] == "programs" and parts[3] == "quick"


def dock_folder(core: str, name: str) -> str:
    """docks/‹AP›--‹name›: a Dock is a standing thing, so no date folder."""
    return f"docks/{core}--{slug(plain_title(name), DOCK_CUT) or 'dock'}"


def subfolder_name(node_id: str, name: str) -> str:
    """A Dock inside a program or Dock: ‹name›--‹AP or uuid8›."""
    words = slug(re.sub(r"^[^\w]+", "", plain_title(name)), DOCK_CUT) or "dock"
    return f"{words}--{ident(node_id, name)}"


def artifact_globs(token: str) -> tuple[str, ...]:
    """The patterns, relative to the repository, under which the artifact folder named `token` may sit: a full
    program's, a quick program's, a tagged Dock's, or reports/ for a page in no unit."""
    return (f"programs/*/*/*/artifacts/{token}", f"programs/*/*/quick/*/artifacts/{token}",
            f"docks/*/artifacts/{token}", f"reports/*/*/{token}")


# @beacon[
#   id=oc-export-layout@record_file_name,
#   slice_labels=opc-export,
#   kind=ast,
#   comment=A record's file name, fixed at birth: created yyyymmdd-hhmm (Eastern), the AP-ID or uuid8, the first title cut at 32 and cut further whenever the whole Windows path would pass 250.,
# ]
def record_file_name(created: float, node_id: str, name: str, *, parent_path: str, repo_windows: str,
                     limit: int = PATH_LIMIT) -> str:
    """‹created yyyymmdd-hhmm, Eastern›--‹AP or uuid8›--‹first title›.md, the title cut further (to nothing at worst)
    whenever the whole Windows path would pass `limit`."""
    stamp = f"{eastern(created):%Y%m%d-%H%M}"
    token = ident(node_id, name)
    words = slug(re.sub(r"^[^\w]+", "", plain_title(name)), TITLE_CUT)
    prefix = f"{repo_windows.rstrip(chr(92))}\\{parent_path.replace('/', chr(92))}\\"
    while True:
        file = f"{stamp}--{token}--{words}.md" if words else f"{stamp}--{token}.md"
        if len(prefix) + len(file) <= limit or not words:
            return file
        words = words[:max(0, len(words) - (len(prefix) + len(file) - limit))].rstrip("-")


def windows_path(path: str) -> str:
    """/mnt/e/x/y → E:\\x\\y; anything else unchanged."""
    match = re.match(r"^/mnt/([a-zA-Z])(/.*)?$", path)
    if not match:
        return path
    return f"{match[1].upper()}:" + (match[2] or "\\").replace("/", "\\")


# ----------------------------------------------------------------------------- the tree

@dataclass
class Node:
    id: str
    name: str
    note: str
    parent_id: str | None
    priority: int
    created: float
    modified: float
    completed: bool
    children: list["Node"] = field(default_factory=list)

    @property
    def title(self) -> str:
        return plain_title(self.name)


def build_tree(records: list[dict], root_id: str) -> tuple[Node, dict[str, Node]]:
    """node.export's raw records → (root, {id: Node}); children in Workflowy's order (priority)."""
    nodes = {}
    for row in records:
        nodes[row["id"]] = Node(
            id=row["id"], name=row.get("name") or row.get("nm") or "", note=row.get("note") or row.get("no") or "",
            parent_id=row.get("parent_id") or row.get("parentId"), priority=int(row.get("priority") or 0),
            created=float(row.get("createdAt") or row.get("created") or 0),
            modified=float(row.get("modifiedAt") or row.get("modified") or 0),
            completed=bool(row.get("completed") or row.get("completedAt") or row.get("cp")))
    if root_id not in nodes:
        raise ValueError(f"the records do not hold the root {root_id}")
    for node in nodes.values():
        if node.id != root_id and node.parent_id in nodes:
            nodes[node.parent_id].children.append(node)
    for node in nodes.values():
        node.children.sort(key=lambda n: (n.priority, n.created, n.id))
    return nodes[root_id], nodes


def visible_bytes(node: Node) -> int:
    """The UTF-8 size of the names and notes the composer would render (completed subtrees left out): a render is
    never smaller than about this, so far past the cap a program is chapters without a trial render."""
    total = len(node.name.encode("utf-8")) + len(node.note.encode("utf-8"))
    return total + sum(visible_bytes(child) for child in node.children if not child.completed)


@dataclass
class Placement:
    """Where every visible node of a unit lands under chapters: records as files, Docks as folders."""
    records: dict[str, tuple[str, Node]] = field(default_factory=dict)   # record id → (folder path, node)
    folders: dict[str, tuple[str, Node]] = field(default_factory=dict)   # Dock id → (folder path, node)
    owner: dict[str, str] = field(default_factory=dict)                  # any visible node id → its record or Dock
    card: Node | None = None


# @beacon[
#   id=oc-export-layout@place,
#   slice_labels=opc-export,
#   kind=ast,
#   comment=The file rule under chapters: each direct child of the root, or of a Dock inside it, is a file with everything beneath it; a Dock is a folder; a nested program root stays its own program; the card is CARD.md; completed nodes get no file. Also maps every visible node to its owning record for the journal. One Dock-vocabulary snapshot is hoisted per walk (optional vocab), so no node re-reads it.,
# ]
def place(root: Node, unit_folder: str, existing_dirs: dict[str, str] | None = None, *,
          vocab: nexus_vocab.DockVocabulary | None = None) -> Placement:
    """The file rule under chapters: each direct child of the root, or of a Dock inside it, is a file with everything
    beneath it; a Dock is a folder; a program root inside stays its own program; the card is CARD.md. Completed
    nodes are not rendered by the composer, so they get no file. `existing_dirs` maps a Dock's ident to the folder
    name it was born with. `vocab` is the one Dock-vocabulary snapshot for the walk (default: the configured file)."""
    vocabulary = vocab if vocab is not None else nexus_vocab.load_dock_vocabulary()
    existing_dirs = existing_dirs or {}
    out = Placement()
    out.folders[root.id] = (unit_folder, root)
    out.owner[root.id] = root.id

    def claim(node: Node, owner: str):
        out.owner[node.id] = owner
        for child in node.children:
            if not child.completed:
                claim(child, owner)

    def walk(folder_node: Node, folder: str, top: bool):
        for child in folder_node.children:
            if child.completed:
                continue
            if top and folder_node is root and has_tag(child.name, CARD_TAG) and out.card is None:
                out.card = child
                claim(child, child.id)
                continue
            if is_unit_root(child.name, vocab=vocabulary):
                continue  # a program, or a Dock tagged #git--nexus, inside stays its own folder
            if is_dock(child.name, vocab=vocabulary):
                sub = existing_dirs.get(ident(child.id, child.name)) or subfolder_name(child.id, child.name)
                path = f"{folder}/{sub}"
                out.folders[child.id] = (path, child)
                out.owner[child.id] = child.id
                walk(child, path, False)
            else:
                out.records[child.id] = (folder, child)
                claim(child, child.id)

    walk(root, unit_folder, True)
    return out


def record_owner(path_ids: list[str], placement: Placement) -> str | None:
    """The record (or Dock folder) a journaled change belongs to: the deepest known owner on its ancestor path."""
    for node_id in reversed(path_ids):
        if node_id in placement.owner:
            return placement.owner[node_id]
    return None


# ----------------------------------------------------------------------------- what each file says

def header(node_id: str, ap: str | None, program: str, created: float, state: str) -> str:
    """The identity header: which node a file is. Nothing that changes when the content does not."""
    return (f"---\nnode: {node_id}\nap: {ap or ''}\nprogram: {program}\ncreated: {iso_utc(created)}\n"
            f"state: {state}\n---\n\n")


def parse_header(text: str) -> dict:
    """The header's fields of a file this module wrote, else {}."""
    if not text.startswith("---\n"):
        return {}
    end = text.find("\n---\n", 4)
    if end < 0:
        return {}
    fields = {}
    for line in text[4:end].splitlines():
        key, sep, value = line.partition(":")
        if sep:
            fields[key.strip()] = value.strip()
    return fields


def with_header(head: str, body: str) -> bytes:
    """Header + body + exactly one final newline (the composer writes none)."""
    return (head + body.rstrip("\n") + "\n").encode("utf-8")


def card_text(core: str, title: str, kind: str, created: float, root_id: str, card_note: str | None) -> bytes:
    """CARD.md: five identity lines, then the card's parts as they stand (Purpose to Owed, Reports included). No
    notes, no stars."""
    head = (f"---\nprogram: {core}\ntitle: {title}\nkind: {kind}\ncreated: {eastern(created):%Y-%m-%d}\n"
            f"node: {root_id}\n---\n\n")
    body = "\n".join(line for line in html.unescape(card_note or "").strip().splitlines()
                     if line.strip() != CARD_FOOTER).strip()
    return (head + (body or "*(no card yet)*") + "\n").encode("utf-8")


def index_text(title: str, note_markdown: str, entries: list[dict], artifacts: list[str]) -> str:
    """The README body under chapters: the root (or Dock) note as rendered, then every record in Workflowy's order
    with its current title and marks, then files no longer in Workflowy, then the artifacts."""
    lines = [note_markdown.rstrip("\n"), "", "## Index", ""]
    live = [e for e in entries if not e.get("gone")]
    gone = [e for e in entries if e.get("gone")]
    for entry in live:
        marks = [m for m in (entry.get("folder") and "folder", entry.get("frozen") and "frozen") if m]
        lines.append(f"- [{md_link_text(entry['title'])}](<{entry['path']}>)" + (f" · {' · '.join(marks)}" if marks else ""))
    if not live:
        lines.append("- (none)")
    if gone:
        lines += ["", "### No longer in Workflowy here", ""]
        for entry in gone:
            lines.append(f"- [{md_link_text(entry['title'])}](<{entry['path']}>)" + (f" · {entry['why']}" if entry.get("why") else ""))
    if artifacts:
        lines += ["", "## Artifacts", ""] + [f"- [{a}](<{a}>)" for a in artifacts]
    return "\n".join(lines)


def md_link_text(text: str) -> str:
    return (text or "").replace("[", "(").replace("]", ")").replace("\n", " ").strip() or "(untitled)"


def starred_text(rows: list[dict]) -> str:
    """STARRED.md: Dan's ★ starred and 📌 pinned programs, newest first by first date, each linked to its folder."""
    lines = ["# Starred and pinned programs", "",
             "Rebuilt by the nightly sweep from the Manager App's marks (★ starred, 📌 pinned). Newest first.", ""]
    for row in rows:
        marks = "".join(m for m, on in (("★", row.get("starred")), ("📌", row.get("pinned"))) if on)
        lines.append(f"- {marks} {row['date']} · [{md_link_text(row['title'])}](<{row['folder']}/>) · {row['core']}")
    if not rows:
        lines.append("(none)")
    return "\n".join(lines) + "\n"


REPO_README_WRITERS_LINE = (
    "make. Written only by `oc.sh export` (opencode-companion, `scripts/oc_export.py`) and, under `memory/` only, "
    "by `oc.sh mem` and `oc.sh desk` (Dan's memory: claims, rulings, horizon); nobody edits it by hand"
)

REPO_README = f"""# nexus-data

A readable history, in Git, of every program Dan's agents run in Workflowy, with the diagrams and reports they
{REPO_README_WRITERS_LINE}
except under `artifacts/` and `reports/`. It is never mapped by Cartographer (`.nexusignore`). It is a copy to
read and to go back in time with, not a restore: the JSON archives in the Manager Library restore.

## Layout

    programs/‹yyyy›/‹mm›/[quick/]‹dd›--‹AP›--‹first title›/   one folder per program, by the day its root was created (Eastern)
      CARD.md          the program's 📇 card as of each commit
      PROGRAM.md       a small program, whole (a book, under 256 KiB)
      README.md        a larger program: the root note and an index of its records (chapters)
      ‹created›--‹AP›--‹first title›.md   one file per record; a Dock inside is a folder
      artifacts/‹AP›/  diagrams and reports, under the page they belong to
    docks/‹AP›--‹name›/   Anchor Docks tagged #git--nexus
    reports/‹yyyy›/‹mm›/‹AP›/  reports on pages in no program
    STARRED.md          the ★ starred and 📌 pinned programs

Names never change once written; a quick program's folder moves out of `quick/` once, if it is promoted, in a
commit of its own. A page that leaves Workflowy for an archive keeps its file.

An HTML report's folder is named by the report's own Anchor Point (`artifacts/‹AP›/index.html`, or
`reports/‹yyyy›/‹mm›/‹AP›/index.html`): `oc.sh export dir "[ap:‹AP›]"` finds it by that name, and the phone-links
server answers it at `…:8505/r/‹AP›/`, so neither a promotion nor an archive breaks a link.

## Reading it

- A program as of a moment: `git show ‹commit›:programs/…/CARD.md` or `git log -- programs/…/`.
- Every commit is one program; its message says why (`Reason:`) and how far the write journal is covered
  (`Journal-Through:`).

Documentation: `docs/nexus-data.md` in opencode-companion, and the Engine Room page NEXUS DATA in Workflowy.
"""

NEXUSIGNORE = "# nexus-data is never mapped by Cartographer: a mapped copy would write in both directions.\n*\n"
GITATTRIBUTES = "# No line-ending conversion: files are stored exactly as the export writes them (LF).\n* -text\n"
