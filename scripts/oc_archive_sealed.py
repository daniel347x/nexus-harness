"""The interim whole-program step of archive_daily, under Dan's word [ap:XEDMKE].

Stage from the existing cache, then use the batch's one refresh as the
post-export witness. The seal lock excludes Seal and Unseal, not GUI edits
after the refresh or writes that do not take that lock.
"""
from __future__ import annotations

import asyncio
from collections import defaultdict
from contextlib import AsyncExitStack, redirect_stdout
from dataclasses import dataclass
import html
import io
import json
import os
from pathlib import Path
import re
import tempfile
import time

import anchor_ids
import manager_session_ids
import nexus_adapter
import oc_archive_cut as cut
import oc_freeze
from oc_archive_inventory import subtree_ids, unix_time
from oc_common import MANAGER_SESSIONS_DOCK
import oc_seal as seal
import oc_seal_ledger as ledger
import oc_seal_status as status
from program_cards import ProgramCards, owed_line
import record_kinds
from workflowy_invocation import ReplyTooLarge

AUTHORITY = ("Dan, Manager-Session-320, 2026-11-22 [ap:XEDMKE] — "
             "Yes, please GO on all four. We need to be archiving constantly where possible.")
QUIET_SECONDS = 2 * 24 * 60 * 60
CARRY_SLACK = 300   # seconds between carry_forward's recorded move and the modifiedAt Workflowy stamps on the moved root


def root_tag_pattern():
    """The live program-root marker from record_kinds (never a literal): the one tag a program root carries."""
    return re.compile(rf"(?<!\S)#{re.escape(record_kinds.program_root_tag())}(?=\s|$)")


def keep_entity(subject):
    """One Room mark subject in the wire key the sealed batch asks about: program:<CORE>."""
    if isinstance(subject, str) and subject.startswith("program:"):
        core = anchor_ids.ap_core(subject) or subject.split(":", 1)[1].strip()
        return f"program:{core.upper()}"
    return subject


class Hold(RuntimeError):
    """A named candidate stays live; no evidence for the requested action."""


class AgeHold(Hold):
    """The quick program is done but has not been quiet for two days yet."""


class PauseHold(Hold):
    """Dan's pause holds the done quick program (U03 [ap:2UPBBM] §6.5: in force, or Program Core could not answer):
    never sealed by age; an ordinary, quiet hold like AgeHold (the receipt's hold_kind paused)."""

    def __init__(self, message: str, since=None):
        super().__init__(message)
        self.since = since


def program_handle(core):
    return f"[ap:{core}]"


def name_of(node):
    return html.unescape(node.get("name") or "").strip()


def core_of(node):
    match = anchor_ids.leading_ap(name_of(node))
    return match[1].upper() if match else None


def title_of(node):
    return " ".join(cut.title({"name": name_of(node)}).split())


def parent_id(node):
    return node.get("parent_id", node.get("parentId"))


def protected_dock(node, seals_dock):
    title = title_of(node)
    core = core_of(node)
    return (node["id"] in (MANAGER_SESSIONS_DOCK, seals_dock) or (core and program_handle(core) == seals_dock)
            or manager_session_ids.extract_from_dock_name(title) is not None
            or title == "🔒 Seals of archived programs")


def identity(node, core, seals_dock):
    """Resolve only actual program roots, never the containing Docks."""
    if protected_dock(node, seals_dock):
        raise Hold(f"protected Dock: {title_of(node)}")
    if core_of(node) != core or not root_tag_pattern().search(name_of(node)):
        raise Hold(f"the index handle does not identify a #{record_kinds.program_root_tag()} node")


def read_export_file(path):
    """One verified export file's records document, decoded by nexus_adapter (a legacy raw document still reads)."""
    try:
        export = nexus_adapter.read_archive_export(path)
    except nexus_adapter.NexusAdapterError as error:
        raise Hold(f"the verified export cannot be read ({error})") from None
    return {"archive": export.archive, "nodes": export.nodes}


def records_of(payload, root_id):
    """The raw record dictionary; reject a short, duplicate or disconnected tree."""
    if isinstance(payload, dict) and "archive" in payload:
        try:
            rows = nexus_adapter.parse_archive_export(payload).nodes
        except nexus_adapter.NexusAdapterError as error:
            raise Hold(f"the export cannot be decoded ({error})") from None
    else:
        rows = payload.get("nodes") if isinstance(payload, dict) else None
    if payload.get("error") or payload.get("success") is False or not isinstance(rows, list):
        raise Hold("no complete subtree records returned")
    records = {row["id"]: row for row in rows}
    children = defaultdict(list)
    for key, row in records.items():
        children[parent_id(row)].append(key)
    if (root_id not in records or parent_id(records[root_id]) in records or len(records) != len(rows)
            or len(set(subtree_ids(root_id, children))) != len(records)):
        raise Hold("subtree records are missing, duplicated or disconnected")
    return records


async def cached_records(wf, root_id):
    """Read the same raw representation that node.export writes, with no refresh."""
    try:
        data = json.loads(await wf.call("node", "export", {"node_handle": root_id}))
    except ReplyTooLarge:
        # Large roots need not fit inside an MCP response. Keep this temporary
        # file in a subdirectory, outside the archive catalog's file scan.
        library = Path(cut.oc_history_settings.load().library_dir) / "workflowy"
        with tempfile.TemporaryDirectory(dir=library, prefix=".sealed-witness-") as folder:
            local = Path(folder) / "witness.json"
            target = cut.workflowy_folder() / local.parent.name / local.name
            ack = await write_export(wf, root_id, target, local)
            data = read_export_file(local)
            if len(data.get("nodes", ())) != ack["node_count"]:
                raise Hold("the subtree witness file and its receipt disagree")
    return records_of(data, root_id)


def newest_modified(records):
    clocks = [unix_time(row.get("modifiedAt") or row.get("modified_at") or row.get("modified"))
              for row in records.values()]
    newest = max((value for value in clocks if value is not None), default=None)
    if newest is None:
        raise Hold("the subtree has no modification clock")
    return newest


def record_bytes(records):
    return sum(len(json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
               for row in records.values())


def comparable(records):
    """Compare API fields, not the aliases added by local Workflowy cache patches."""
    aliases = {"nm", "no", "ch", "children", "cp", "completed_flag", "created", "modified", "parentId"}
    return {ident: {**{key: value for key, value in row.items() if key not in aliases},
                    "parent_id": parent_id(row), "name": row.get("name", row.get("nm")) or "",
                    "note": row.get("note", row.get("no")) or "",
                    "completed": bool(row.get("completed") or row.get("completedAt") or row.get("cp")),
                    "completedAt": row.get("completedAt")}
            for ident, row in records.items()}


def nested_roots(records, root_id, seals_dock):
    """Find program roots by their actual tags, at every depth, including completed nodes."""
    nested = {}
    for ident, row in records.items():
        if ident == root_id:
            continue
        if protected_dock(row, seals_dock):
            raise Hold(f"contains a protected Dock: {title_of(row)}")
        if root_tag_pattern().search(name_of(row)):
            core = core_of(row)
            if not core or core in nested:
                raise Hold(f"cannot identify nested program: {title_of(row)}")
            nested[core] = row
    return nested


async def quiet(wf, core, note):
    rows = await seal.registry_history(wf, program_handle(core))
    clear, _, blockers = await asyncio.to_thread(seal.quiescence, rows, program_handle(core))
    if not clear:
        raise Hold("; ".join(blockers))


async def check_sealed(wf, core, root, records):
    state, why = await status.sealed_now(core, root.get("note"), wf.read_note)
    if state != "sealed":
        raise Hold(f"not sealed now: {why}")
    parsed = status.parse_root(root.get("note"))
    if not parsed["program"]:
        raise Hold("the program registry is not readable")
    # Unseal edits the note before appending the index line. A failed append
    # must not let an older index entry override a visible reopened seal.
    for row in records.values():
        if parent_id(row) == root["id"]:
            block = seal.seal_block(row.get("note") or "")
            if block and block.get("program") == program_handle(core) and block.get("state") != "sealed":
                raise Hold(f"the seal note says {block.get('state')}, not sealed")


def done_quick(note):
    """Compatibility policy view for carry_forward's follow-up lookup, not seal admission.

    The shared reader owns the lifecycle test. Keep the older caller's policy-only return, including hand-made
    roots whose identity needs repair; archive_batch, quick_evidence and run_seal use done_quick from parse_root.
    """
    parsed = status.parse_root(note)
    return parsed["policy"] if parsed["quick_candidate"] else None


def owed_followups(records, root_id, job):
    job_id = next((ident for ident, row in records.items()
                   if job == ident or (core_of(row) and job == program_handle(core_of(row)))), None)
    if job_id is None or job_id == root_id:
        raise Hold("the quick job is not readable in this subtree; cannot check its follow-ups")

    cited = {core for row in records.values()
             if parent_id(row) == root_id and re.match(r"^(?:⚖️?\s*)?DECISION\b", title_of(row))
             for ap in anchor_ids.find_ap_citations(name_of(row) + "\n" + status.unescape(row.get("note")))
             if (core := anchor_ids.ap_core(ap))}
    return [name_of(row) for row in records.values() if parent_id(row) == job_id
            and title_of(row).startswith("↪ Follow-up") and core_of(row) not in cited]


def carry_dir():
    """carry_forward's receipts (oc_carry_forward.receipt_dir, not imported: carry_forward imports this module)."""
    return cut.ledger_path().parent / "carry"


def _clock(value):
    try:
        return unix_time(value)
    except (TypeError, ValueError, OverflowError):
        return None


def carry_moves(folder=None):
    """{root id: [(moved_at, the root's modifiedAt before that move)]} from carry_forward's apply receipts. A receipt
    written before carry_forward recorded both clocks contributes nothing; an unreadable one is skipped."""
    moves = defaultdict(list)
    for path in sorted((folder or carry_dir()).glob("carry-*Z.json")):   # apply receipts; a dry run's ends -dry.json
        try:
            rows = json.loads(path.read_text(encoding="utf-8")).get("moves") or ()
        except (OSError, ValueError, AttributeError):
            continue
        for row in rows:
            if isinstance(row, dict) and row.get("outcome") == "moved":
                moved, before = _clock(row.get("moved_at")), _clock(row.get("modified_before"))
                if moved is not None and before is not None:
                    moves[row.get("id")].append((moved, before))
    return moves


def quiet_clock(changed, moves):
    """The root's own clock with each carry_forward move peeled off, newest first: Workflowy stamps a moved node's
    modifiedAt, and a move is not program activity. A clock beyond a move's slack (an edit after it) stands."""
    for moved, before in sorted(moves or (), reverse=True):
        if changed is not None and abs(changed - moved) <= CARRY_SLACK:
            changed = before
    return changed


async def quick_evidence(wf, core, root_id, seals_dock, now, moves=None):
    """Recheck the shared done-quick reading live, then Dan's pause, the clock and cached follow-ups.
    Only a known young clock is an ordinary age hold; Dan's pause (oc_seal_status.pause_hold: the typed engine store
    decides first, and only a program whose store holds a pause row asks Program Core fresh) is an ordinary pause hold,
    never sealed by age.
    moves (carry_moves) take a carry_forward move off the clock: the root keeps the quiet time it had before."""
    live = json.loads(await wf.call("node", "read", {"node_handle": root_id, "as_raw_node": False}))
    if live.get("id") != root_id or live.get("archived") or live.get("archive_warning"):
        raise Hold("the live quick root could not be read")
    identity(live, core, seals_dock)
    parsed = status.parse_root(live.get("note"))
    if not parsed["done_quick"]:
        raise Hold(parsed["quick_error"])
    paused = await status.pause_hold(core, live.get("note"))
    if paused:
        raise PauseHold(f"{paused['why']}: not sealed by age", paused["since"])
    changed = unix_time(live.get("modifiedAt") or live.get("createdAt"))
    changed = quiet_clock(changed, (carry_moves() if moves is None else moves).get(root_id))
    line = ledger.latest().get(core)
    if line and line.get("state") == "reopened" and changed is not None:
        changed = max(changed, line["at"] / 1000)
    if changed is None:
        raise Hold("the live quick root has no readable modification clock")
    if now - changed < QUIET_SECONDS:
        raise AgeHold("the root has not been quiet for two days")
    records = await cached_records(wf, root_id)
    owed = owed_followups(records, root_id, parsed["policy"].get("job"))
    if owed:
        raise Hold("follow-up still owed: " + "; ".join(owed))
    for nested, row in nested_roots(records, root_id, seals_dock).items():
        await check_sealed(wf, nested, row, records)
    return live, records


async def self_seal(wf, core, root, row, *, apply, seals_dock, now, card, moves=None):
    """Use the ordinary seal owner; record its exact refusal before propagating it to the batch."""
    if not apply:
        live, records = await quick_evidence(wf, core, root["id"], seals_dock, now, moves)
        await quiet(wf, core, live["note"])
        row.update(outcome="would_seal", bytes=record_bytes(records), nodes=len(records))
        return

    args = seal.parser().parse_args([core, "--authority", AUTHORITY, "--outcome", "auto"])
    args.core, args.via = core, "daily"  # Internal route, never an App press or a clear-star request.
    reply = seal.Reply("seal", core, args.via, False)

    async def recheck(_root):
        await quick_evidence(wf, core, root["id"], seals_dock, time.time(), moves)

    try:
        with redirect_stdout(io.StringIO()):
            try:
                await seal.run_seal(args, reply, workflowy=wf, check_root=recheck)
            except seal.Paused as error:     # its own lock recheck: Dan's pause holds it, a quiet hold like the age's
                reply.refuse(error)
                raise PauseHold(error.message, error.hold.get("since")) from error
            except seal.Refusal as error:
                reply.refuse(error)
                raise
            except Hold as error:
                reply.refuse(seal.Refusal("conflict", str(error)))
                raise
            except Exception as error:
                reply.refuse(seal.unexpected(error, reply))
                raise
    finally:
        row["seal_reply"] = reply.data
    if reply.data["placement"] != "root" or not reply.data["ok"]:
        raise Hold(reply.data["message"] or "the seal was not confirmed under the live root")
    row.update(outcome="sealed", seal_outcome=reply.data["outcome"],
               owed=((card or {}).get("owed") or {}).get("items") or [])


async def write_export(wf, root_id, target, local, *, archive_name=None):
    """The daemon owns archive format and verification; the expected file must be visible here."""
    if os.path.lexists(local):
        raise Hold(f"{local.name} already exists; never overwritten")
    params = {"node_handle": root_id, "output_file": str(target)}
    if archive_name is not None:
        params["archive_name"] = archive_name
    ack = await cut.jcall(wf, "node", "export", params)
    if (ack.get("verified") is not True or type(ack.get("node_count")) is not int
            or ack.get("node_id") != root_id or not local.is_file()
            or ack.get("bytes_written") != local.stat().st_size):
        raise Hold("the export was not verified for this root and file")
    return ack


@dataclass
class Staged:
    row: dict
    path: Path | None
    records: dict
    locks: AsyncExitStack

    def discard(self):
        """Keep a verified file if deletion was attempted; its reply may have been lost."""
        if self.path is not None and self.row["outcome"] not in ("archived", "exported_not_deleted"):
            path, self.path = self.path, None
            try:
                path.unlink(missing_ok=True)
            except OSError as error:
                self.row["why"] = f"{self.row.get('why', '')}; could not remove own export: {error}"


async def stage(wf, core, root, row, *, apply, locks, claimed, seals_dock):
    root_id = root["id"]
    identity(root, core, seals_dock)
    records = await cached_records(wf, root_id)
    root = records[root_id]
    identity(root, core, seals_dock)
    nested = nested_roots(records, root_id, seals_dock)
    members = {core: root, **nested}
    if set(members) & claimed:
        raise Hold("an overlapping sealed subtree is already staged; retry next run")
    for member, node in members.items():
        if apply and member != core:
            await locks.enter_async_context(seal.program_lock(member))
        try:
            await check_sealed(wf, member, node, records)
            await quiet(wf, member, node.get("note"))
        except (Hold, seal.Refusal) as error:
            prefix = f"nested program {title_of(node)} {program_handle(member)}: " if member != core else ""
            raise Hold(prefix + str(error)) from error
    row.update(nodes=len(records), bytes=record_bytes(records), newest_modified=newest_modified(records))
    if not apply:
        row["outcome"] = "would_archive"
        return None
    name, target, local = cut.archive_target({"title": row["title"], "ap_id": row["program"], "uuid": root_id}, None)
    row["file"] = str(target)
    staged = Staged(row, local, records, locks)
    installed = False
    try:
        # node.export can replace a file. Give it a private path in the
        # archive folder and install by linking without replacing anything.
        with tempfile.TemporaryDirectory(dir=local.parent, prefix=".sealed-export-") as folder:
            temporary = Path(folder) / local.name
            ack = await write_export(wf, root_id, target.parent / temporary.parent.name / local.name,
                                     temporary, archive_name=name)
            if ack["node_count"] != len(records):
                raise Hold(f"exported {ack['node_count']} nodes; expected {len(records)}")
            exported = records_of(read_export_file(temporary), root_id)
            if exported != records:
                raise Hold("the verified file differs from the pre-export read")
            os.link(temporary, local)
            installed = True
        row.update(outcome="staged", bytes_written=ack["bytes_written"], nodes_sha256=ack.get("nodes_sha256"))
        claimed.update(members)
        return staged
    except BaseException:
        if installed:
            local.unlink(missing_ok=True)
        raise


# @beacon[
#   id=oc-archive-sealed@commit_staged,
#   slice_labels=opc-archive,
#   kind=ast,
#   comment=After the batch's one witness refresh, each staged sealed root leaves Workflowy only if its refreshed subtree still equals the export (count, newest change, records), its seal still reads back, and every frozen root inside answers equal to freeze.verify; then oc_freeze.archive_delete (with the verified export when frozen roots are inside). Anything else holds it live; an account-level write refusal stops the rest of the batch.,
# ]
async def commit_staged(wf, staged, refresh):
    refused = None
    for item in staged:
        row = item.row
        try:
            if refused:
                raise Hold(f"account writes refused earlier in this batch: {refused}")
            if refresh.get("deduplicated"):
                raise Hold("cache refresh joined an earlier download; no post-export witness")
            records = await cached_records(wf, row["id"])
            if (len(records) != row["nodes"] or newest_modified(records) != row["newest_modified"]
                    or comparable(records) != comparable(item.records)):
                raise Hold("the refreshed subtree differs from the export; retry next run")
            await check_sealed(wf, row["core"], records[row["id"]], records)
            frozen = oc_freeze.marked_ids(records)  # §4.8: a subtree holding a frozen root goes only verified
            if frozen:
                try:
                    await oc_freeze.check_frozen(wf, frozen)
                except oc_freeze.ArchiveRefused as error:
                    raise Hold(f"{error}; nothing deleted") from None
            row["outcome"] = "exported_not_deleted"
            ack = await oc_freeze.archive_delete(wf, row["id"], export=row["file"] if frozen else None)
            detail = ack.get("detail", ack)
            if not isinstance(detail, dict) or detail.get("deleted_id") != row["id"]:
                raise Hold("the delete receipt does not name this root")
            row["outcome"] = "archived"
        except Exception as error:
            row["why"] = error_line(error)
            if row["outcome"] == "staged":
                row["outcome"] = "held" if isinstance(error, Hold) else "failed"
            elif seal.write_class(error) == "account":
                refused = row["why"]
        finally:
            item.discard()
            await item.locks.aclose()


def error_line(error):
    return " ".join(str(error).split())[:500] or type(error).__name__


def print_rows(rows, *, states=None):
    for row in rows:
        out = row["outcome"].replace("_", " ")
        detail = row.get("why")
        if not detail and row.get("file") and row["outcome"] == "archived":
            file = re.split(r"[/\\]", row["file"])[-1]
            detail = f"{row['nodes']} nodes → {file} ({(states or {}).get(file, 'catalog state unknown')})"
        elif not detail and row.get("nodes"):
            detail = f"{row['nodes']} nodes, {row['bytes'] / 1e6:.3f} MB"
        if row.get("seal_outcome") and row["outcome"] in ("sealed", "would_seal"):
            out += f" ({row['seal_outcome']})"
        if row.get("owed"):
            detail = (detail + " · " if detail else "") + "Card Owed: " + "; ".join(owed_line(i) for i in row["owed"])
        print(f"🗄️ {row['title']} {row['program']} · {out}" + (f": {detail}" if detail else ""), flush=True)


# @beacon[
#   id=oc-archive-sealed@keep_marks,
#   slice_labels=opc-archive,opc-room-api,
#   kind=ast,
#   comment=The active Keep marks through Room.marks(kind="keep") only, paged to the last page and keyed by program:<CORE> so either the bracketed or the bare entity form answers. An unmigrated store or a refused page raises instead of returning an empty set, so the batch never seals around a Keep it could not see.,
# ]
def keep_marks():
    """{program:<CORE>: {'mark': 'keep'}} from Room.marks only; an unreadable or unmigrated store fails closed."""
    import oc_meta
    from engine.mark import MarkMigrationPendingError
    marks, cursor = {}, None
    try:
        with oc_meta.open_room() as room:
            while True:
                page = room.marks(kind="keep", limit=500, cursor=cursor)
                error = page.get("error") if isinstance(page, dict) else None
                code = error.get("code") if isinstance(error, dict) else error
                if page.get("ok") is not True:
                    raise Hold(f"the Keep marks cannot be read ({code or 'no answer'})")
                for row in page.get("items") or ():
                    subject = row.get("subject") if isinstance(row, dict) else None
                    if isinstance(subject, str):
                        marks[keep_entity(subject)] = {"mark": "keep"}
                if not page.get("has_more"):
                    break
                cursor = page.get("next_cursor")
    except (Hold, MarkMigrationPendingError):
        raise
    except Exception as error:  # noqa: BLE001 — cannot see the Keeps is a hold, never an empty set
        raise Hold(f"the Keep marks cannot be read ({error_line(error)})") from None
    return marks


def row_for(core, root):
    return {"core": core, "program": program_handle(core), "title": title_of(root) or "Program",
            "id": root.get("id")}


async def selected_cores(wf, handles):
    if not handles:
        return None
    cores = set()
    for handle in handles:
        core = anchor_ids.ap_core(handle)
        if core:
            cores.add(core)
        elif (root := await status.read_root(wf, handle)) and (core := core_of(root)):
            cores.add(core)
    return cores


# @beacon[
#   id=oc-archive-sealed@archive_batch,
#   slice_labels=opc-basic,opc-history,opc-archive,
#   kind=ast,
#   comment=The daily run's whole-program step: for each open quick program, self-seal it when its records say done, it has been quiet two days and it carries no Keep (Room.marks, read before any automatic seal) or pause (each a named hold); then stage every sealed program root (a verified export into the Library's workflowy folder, decoded by nexus_adapter) and hand export_pending the post-refresh pass (commit_staged: compare, freeze.verify, archive_delete). Seal refusals stay exact; a dry run writes no Workflowy page.,
# ]
async def archive_batch(wf, args, export_pending):
    """Report seals and archives using the shared root reader, with specific record, Keep and quiet-age holds."""
    if args.export_only:
        cuts, states = await export_pending(wf, args.apply)
        return {"archives": cuts, "archive_states": states, "sealed_summary": ""}

    settings = cut.oc_history_settings.load()
    selected = await selected_cores(wf, args.program)
    known = (await status.program_cores()) if selected is None else selected
    entries = ledger.read()
    open_cores = sorted(known - entries.keys())
    cards = ProgramCards().all(open_cores)
    marks = keep_marks()
    moves = carry_moves()
    limit = args.limit
    seals, heads, staged, previews, new, failed_seals = [], [], [], [], [], set()
    account_refusal = False
    for core in open_cores:
        if limit is not None and len(new) + len(previews) >= limit:
            break
        root = await status.read_root(wf, program_handle(core))
        if root["error"] == "transient":
            seals.append({**row_for(core, root), "outcome": "root_read_failed", "why": root["detail"]})
        if root["error"] or root["archived"]:
            continue
        parsed = status.parse_root(root.get("note"))
        if not parsed["quick_candidate"]:
            continue
        row = row_for(core, root)
        seals.append(row)
        card = cards.get(core)
        owes = ((card or {}).get("owed") or {}).get("items") or []
        row.update(owed=owes, seal_outcome="completed" if status.card_verdict(card) == "done" and not owes else "stopped")
        try:
            if (marks.get(f"program:{core}") or {}).get("mark") == "keep":
                row["hold_kind"] = "keep"
                raise Hold("explicit Keep mark; no automatic seal")
            if not parsed["done_quick"]:
                raise Hold(parsed["quick_error"])
            async with AsyncExitStack() as locks:
                if args.apply:
                    await locks.enter_async_context(seal.program_lock(core))
                await self_seal(wf, core, root, row, apply=args.apply, seals_dock=settings.seals_dock,
                                now=time.time(), card=card, moves=moves)
            if args.apply:
                new.append(core)
            else:
                previews.append({**row, "outcome": "would_archive"})
        except Exception as error:
            row.update(outcome="held" if isinstance(error, Hold) else "seal_failed", why=error_line(error))
            if isinstance(error, AgeHold):
                row["hold_kind"] = "age"
            elif isinstance(error, PauseHold):   # Dan's pause: quiet, like the age hold (oc_archive_alerts.notice_class)
                row.update(hold_kind="paused", paused={"since": error.since})
            failed_seals.add(core)
            if isinstance(error, seal.Refusal) and error.cls == "account":
                account_refusal = True
                break
    print_rows(seals)

    entries = ledger.read()  # Newly sealed programs join this very run.
    candidates = [] if account_refusal else new + sorted(entries.keys() - set(new) - failed_seals,
                                                         key=lambda core: (-entries[core]["sealed_at"], core))
    claimed = set()
    heads.extend(previews)
    planned = len(previews)
    async with AsyncExitStack() as cleanup:
        for core in candidates:
            if selected is not None and core not in selected:
                continue
            if limit is not None and planned >= limit:
                break
            # A successful seal changed the root; never stage its pre-seal read.
            root = await status.read_root(wf, program_handle(core))
            if root["archived"] or root["error"] == "unreadable":
                continue
            row = row_for(core, root)
            heads.append(row)
            try:
                if root["error"]:
                    raise Hold(root["detail"])
                if core in claimed:
                    row.update(outcome="included", why="inside another staged sealed program")
                    continue
                async with AsyncExitStack() as locks:
                    if args.apply:
                        await locks.enter_async_context(seal.program_lock(core))
                    item = await stage(wf, core, root, row, apply=args.apply, locks=locks,
                                       claimed=claimed, seals_dock=settings.seals_dock)
                    if item:
                        item.locks = locks.pop_all()
                        cleanup.push_async_callback(item.locks.aclose)
                        cleanup.callback(item.discard)
                        staged.append(item)
                planned += 1
            except Exception as error:
                row.update(outcome="held" if isinstance(error, Hold) else "export_failed", why=error_line(error))

        async def after_refresh(refresh):
            await commit_staged(wf, staged, refresh)

        cuts, states = ([], {}) if account_refusal else await export_pending(
            wf, args.apply, include_cuts=not args.sealed_only, after_refresh=after_refresh if staged else None)
        if cuts and cuts[0]["outcome"] == "refresh_failed":
            for item in staged:
                item.row.update(outcome="held", why="cache refresh failed: " + cuts[0]["error"])
    print_rows(heads, states=states)
    targets = [r for r in heads if r["outcome"] == ("archived" if args.apply else "would_archive")]
    sealed = sum(r["outcome"] == ("sealed" if args.apply else "would_seal") for r in seals)
    paused = sum(r.get("hold_kind") == "paused" for r in seals)
    summary = (f"{'sealed' if args.apply else 'would seal'} {sealed} done quick programs · "
               + (f"{paused} paused by Dan, not sealed by age · " if paused else "")
               + f"{'archived' if args.apply else 'would archive'} {len(targets)} sealed programs "
               f"({sum(r['bytes'] for r in targets) / 1e6:.3f} MB) · ")
    return {"archives": cuts, "archive_states": states, "quick_seals": seals, "sealed_programs": heads,
            "sealed_summary": summary}
