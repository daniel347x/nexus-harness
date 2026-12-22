#!/usr/bin/env python3
"""oc.sh html: explicit report acts, retained report facts and content-preserving projections.

Open takes --program only as its home and --words handles only as Dan's words.
Reuse appends a brief and edits the first paragraph, never the writer's body.
Land checks and publishes the artifact, commits its report row, then edits only
the head and its generated human line. Cards refresh from Room without a seat.
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import sys
import time

from engine import identity
from engine.prog.cards import anchor_point
from engine.prog.reports import ReportsStore
from engine.room import Room
from engine.state import StateRefused, programs as state_programs
from engine.store import Store, StoreError
import oc_export
from oc_export_git import Repo
import oc_export_layout as L
import oc_seal
import phone_links_server
from program_cards import ProgramCards, core_of, room_data
from published_source import stable_entry
import report_taxonomy
from workflowy_invocation import tool_error, tool_error_code

NAME_CHARS = 60
TRIGGERS = ("stop", "wave", "discretion", "request", "desk")
TITLE = "🖼️ HTML report · "
WRITER_LADDER = "prose_writers"
FIRST = "**HTML report** · "
BRIEFING = "## How this page is written and landed"
NO_BRIEF = ("None was written. This is the program's own report (trigger: {trigger}). "
            "HTML REPORT [ap:JMH50D] sections 1 and 2 say what it covers and how to investigate.")
FOR_AGENT = ('For an agent: read the file itself; its source carries every diagram. '
             '`oc.sh export dir "[ap:{id}]"` prints its folder, and `curl -s {address}` gives the same source.')


class Refused(RuntimeError):
    """A named refusal; already committed report and artifact acts remain committed."""


@contextmanager
def _writable_store(store=None):
    owned = store is None
    active = Store.open() if owned else store
    try:
        yield active
    finally:
        if owned:
            active.close()


@contextmanager
def _reader_room(store=None, room=None):
    if room is not None:
        yield room
        return
    owned = store is None
    reader = Store.reader() if owned else store
    try:
        yield Room.over(reader)
    finally:
        if owned:
            reader.close()


async def _call(wf, family, verb, params):
    try:
        answer = await wf.call(family, verb, params)
    except Exception as error:
        raise oc_seal.Refusal("uncertain", f"{family}.{verb}: outcome is not known ({error})") from error
    answer = json.loads(answer) if isinstance(answer, str) else answer
    if tool_error(answer) or answer.get("success") is False:
        raise oc_seal.Refusal(tool_error_code(answer) or "operation_failed", str(tool_error(answer)))
    return answer


def _stamp(at):
    return datetime.fromtimestamp(at, L.EASTERN).strftime("%Y-%m-%d %H:%M")


def _ap(handle):
    return anchor_point(handle)


def _links(report, kind):
    return [l["target_ap"] for l in report["links"] if l["link_kind"] == kind] if report else []


def _merge(old, new):
    return list(dict.fromkeys([*old, *new]))


def _latest_brief(briefs):
    return briefs[-1] if briefs else None


def _typed_report(store, handle):
    report = ReportsStore.get_report(store, handle)
    if report is None:
        raise Refused(f"not_found: no report row for {handle}")
    return report


def _report_head(report, *, brief, human, also, address):
    writing = report["state"] in ("open", "writing")
    return dict(
        about=report["about_ref"], home=report["home_program"], human=human, also=also, address=address,
        landed=None if report["landed_at"] is None else _stamp(report["landed_at"]),
        writer=report["landed_by"],
        updated=None if report["updated_at"] is None else _stamp(report["updated_at"]),
        since=_stamp(brief["opened_at"] if brief else report["created_at"]) if writing else None,
        opened_by=None if brief is None else brief["opened_by"], trigger=report["trigger_kind"])


def first_line(head):
    if head["landed"] is None:
        return (f"{FIRST}being written since {head['since']} · opened by "
                f"{head['opened_by'] or 'writer not recorded'} · trigger: {head['trigger']}")
    line = f"{FIRST}landed {head['landed']} · written by {head['writer'] or 'writer not recorded'}"
    line += f" · trigger: {head['trigger']}"
    if head["updated"] is not None:
        line += f" · updated {head['updated']}"
    if head["since"] is not None:
        line += f" · being written since {head['since']}"
    return line


def head_block(head, *, ident, file_line):
    lines = [first_line(head)]
    if head["about"] is not None:
        lines.append(f"About → {head['about']}")
    lines.append(f"Home → {head['home'] or 'no home program'}")
    lines.extend(f"For the human → {p}" for p in head["human"])
    lines.extend(f"Also on → {p}" for p in head["also"])
    lines.extend([f"Address → {head['address']}", f"File → {file_line}",
                  FOR_AGENT.format(id=ident, address=head["address"])])
    return "\n".join(lines)


def _brief_blocks(briefs):
    blocks = []
    for b in briefs:
        header = "## Brief"
        if b["seq"] > 1:
            header += f" · {_stamp(b['opened_at'])} · opened by {b['opened_by'] or 'writer not recorded'}"
        blocks.append(header + "\n\n" + (b["brief_text"] or ""))
    return "\n\n".join(blocks)


def briefing(ident, home_core):
    lines = [BRIEFING, "",
             f'Write index.html in the folder `oc.sh export dir "[ap:{ident}]"` prints. Commit nothing yourself.',
             f"The page's head shows its name and [ap:{ident}]. Read HTML REPORT [ap:JMH50D] before writing.",
             "Read each named record of Dan's words above in full. Unnamed word gathering is not available."]
    if home_core is not None:
        lines.append(f'Read the program SkyView and records. Ask its Conductor through oc.sh ask "[ap:{home_core}]".')
    lines.extend([f'When written: oc.sh html land "[ap:{ident}]".',
                  "Its first printed line opens your own ## Result below, with what you read, asked and checked."])
    return "\n".join(lines)


def _split(note):
    head, _, rest = note.partition("\n\n")
    return head, rest


def report_line(name, ident, address):
    return f"HTML report → {name} · [ap:{ident}] · {address}"


def page_name(name):
    return TITLE + name


def _file_line(repository, folder, ident=None, *, repo_name=report_taxonomy.DEFAULT_REPO):
    return (folder.relative_to(repository) / "index.html").as_posix() + f", in {repo_name}"


async def _replace_head(wf, report_ap, new_head):
    """Locate the owned first paragraph by a simple note read and edit only those bytes."""
    note = await oc_seal.read_note(wf, report_ap)
    head, separator, _ = note.partition("\n\n")
    if not head.split("\n", 1)[0].startswith(FIRST):
        raise oc_seal.Refusal("report_head_not_found", f"report_head_not_found: {report_ap}; nothing written")
    search = head + separator
    error = await oc_seal.edit_note(wf, report_ap, search, new_head + separator)
    if error:
        raise Refused(str(error))


async def _refresh_cards(wf, programs, caller, *, cards_sync=None, store=None):
    sync = ProgramCards(store=store).sync if cards_sync is None else cards_sync
    warnings = []
    for program in dict.fromkeys(programs):
        try:
            await sync(wf, program, caller=caller)
        except Exception as error:
            warnings.append(f"⚠️ card_sync_failed: {program}: {error}")
    return warnings


# @beacon[
#   id=oc-html@open_report,
#   slice_labels=opc-html-report,opc-basic,opc-addressing,opc-cards-reports,
#   kind=ast,
#   comment=Open or reuse a tracked HTML report (--kind program|standalone required on new reports; --repo optional defaulting to nexus-data and inherited on --reuse), freezing immutable programs.folder_name via ensure_folder_name before capture, resolving Option C-lite folders via oc_export.report_folder, committing report_kind/repository/socket_ap/session_id/artifact_path at open before mkdir/mirrors, refreshing cards without a seat, and emitting oc_seat.sh quick --ladder prose_writers --key html-report:<ID>:brief:<seq>.,
# ]
async def open_report(wf, *, about, name, trigger, brief, kind=None, program=None, repo_name=None,
                      words=(), human=(), also=(), under=None, reuse=None, by=None, clock=time.time,
                      receipt_out=None, store=None, room=None, repo=None, settings=None, taxonomy=None,
                      cards_sync=None):
    name = " ".join(name.split())
    if not name or len(name) > NAME_CHARS:
        raise Refused(f"invalid_argument: name needs 1 to {NAME_CHARS} characters")
    if trigger not in TRIGGERS:
        raise Refused(f"invalid_argument: trigger must be one of {', '.join(TRIGGERS)}")
    if not brief.strip() and trigger not in ("stop", "wave"):
        raise Refused("invalid_argument: a request, discretion or Desk report needs its brief")
    caller = identity.session_identity() if by is None else by
    now = clock()
    req_program = None if program is None else _ap(program)
    report_ap = None if reuse is None else _ap(reuse)
    with _reader_room(store, room) as reader:
        prior_read = None
        if report_ap is None:
            if kind is None:
                raise Refused("invalid_argument: --kind (program|standalone) is required for new reports")
            if kind not in report_taxonomy.TRACKED_KINDS:
                try:
                    tax = taxonomy if taxonomy is not None else report_taxonomy.load_report_taxonomy()
                except ValueError as err:
                    raise Refused(str(err)) from None
                if kind in tax.repo_kinds:
                    raise Refused(
                        f"invalid_argument: --kind {kind!r} is a repository-scope report; "
                        "use oc.sh html file instead"
                    )
                raise Refused(
                    f"invalid_argument: unknown --kind {kind!r}; expected program or standalone"
                )
            if kind == "program" and req_program is None:
                raise Refused("invalid_argument: --kind program requires --program [ap:CORE]")
            if kind == "standalone":
                if req_program is not None:
                    raise Refused("invalid_argument: --kind standalone forbids --program")
                if trigger in ("stop", "wave"):
                    raise Refused(
                        f"invalid_argument: trigger {trigger!r} is a program report and cannot use --kind standalone"
                    )
            effective_kind = kind
            effective_program = req_program
            effective_repo_name = report_taxonomy.DEFAULT_REPO if repo_name is None else repo_name
            prior_repo_sql = effective_repo_name
            prior_artifact_path = None
        else:
            prior_read = room_data(reader.report(report_ap))
            prior_home = prior_read["home_program"]
            raw_prior_kind = prior_read.get("report_kind")
            prior_kind = None if raw_prior_kind in (None, "not_recorded") else raw_prior_kind
            prior_repo_raw = prior_read.get("repository")
            prior_repo = prior_repo_raw or report_taxonomy.DEFAULT_REPO
            prior_artifact_path = prior_read.get("artifact_path")
            if req_program is not None and req_program != prior_home:
                if prior_home is not None:
                    raise Refused(f"home_program_conflict: {report_ap} belongs to {prior_home}, not {req_program}")
                raise Refused(f"home_program_conflict: {report_ap} has no home program, cannot bind {req_program}")
            if kind is not None and kind != prior_kind:
                raise Refused(f"report_kind_conflict: {report_ap} has report_kind={prior_kind!r}, not {kind!r}")
            if repo_name is not None and repo_name != prior_repo:
                raise Refused(f"repository_conflict: {report_ap} belongs to {prior_repo!r}, not {repo_name!r}")
            effective_kind = prior_kind
            effective_program = prior_home
            effective_repo_name = prior_repo
            prior_repo_sql = prior_repo_raw

        if trigger in ("stop", "wave") and effective_program is None:
            raise Refused(f"invalid_argument: trigger {trigger!r} is a program report and requires --program [ap:CORE]")
        home = None if effective_program is None else room_data(reader.program(effective_program, live=False))
        if home is not None and home["lifecycle"] == "sealed":
            raise Refused(f"sealed: {effective_program}")

    parent = under or effective_program or about
    active_settings = settings
    if repo is None:
        if active_settings is None and effective_repo_name == report_taxonomy.DEFAULT_REPO:
            active_settings = oc_export.load_settings()
        try:
            repo_root = report_taxonomy.resolve_repo(
                effective_repo_name, taxonomy=taxonomy, settings=active_settings
            )
        except ValueError as err:
            raise Refused(str(err)) from None
        repo = (
            oc_export.open_repo(active_settings, create=False)
            if effective_repo_name == report_taxonomy.DEFAULT_REPO
            else Repo(repo_root)
        )
    elif effective_repo_name != report_taxonomy.DEFAULT_REPO:
        try:
            report_taxonomy.resolve_repo(effective_repo_name, taxonomy=taxonomy, settings=active_settings)
        except ValueError as err:
            raise Refused(str(err)) from None

    folder_name = None
    if effective_kind == "program":
        folder_name = home.get("folder_name")
        if folder_name is None:
            with _writable_store(store) as active:
                with active.write("state") as tx:
                    folder_name = state_programs.ensure_folder_name(
                        tx, id=effective_program, caller=caller
                    )["folder_name"]
    elif report_ap is not None and prior_artifact_path is None:
        oc_export.report_folder(repo, core_of(report_ap), report_kind=None, existing_artifact_path=None, create=False)

    quoted = []
    for handle in words:
        quoted.append(f"### {handle}\n\n" + await oc_seal.read_note(wf, handle))
    humans, also_pages = [_ap(p) for p in human], [_ap(p) for p in also]
    with _writable_store(store) as active:
        reports = ReportsStore(active, clock=clock)
        prior = None if report_ap is None else _typed_report(active, report_ap)
        humans = _merge(_links(prior, "human_page"), humans)
        also_pages = _merge(_links(prior, "also_program"), also_pages)
        if report_ap is None:
            report_ap, error = await oc_seal.capture(wf, parent, page_name(name), "")
            if error:
                raise Refused(str(error))
        ident = core_of(report_ap)
        folder = oc_export.report_folder(
            repo,
            ident,
            report_kind=effective_kind,
            folder_name=folder_name,
            existing_artifact_path=prior_artifact_path,
            now=now,
            create=False,
        )
        rel_artifact_path = (
            None
            if (prior is not None and prior_artifact_path is None)
            else (folder / "index.html").relative_to(repo.path).as_posix()
        )
        row = reports.open_report(
            report_ap, caller=caller, opened_by=caller, title=name if prior is None else prior["title"],
            home_program=effective_program, about_ref=about, trigger_kind=trigger,
            state="open" if prior is None else "writing",
            report_kind=effective_kind, repository=prior_repo_sql, artifact_path=rel_artifact_path,
            brief_text=brief.strip() or NO_BRIEF.format(trigger=trigger),
            now=now, expected_version=None if prior is None else prior["version"])
        for target in humans:
            reports.add_link(report_ap, target, caller=caller, link_kind="human_page")
        for target in also_pages:
            reports.add_link(report_ap, target, caller=caller, link_kind="also_program")
        row = _typed_report(active, report_ap)
    folder.mkdir(parents=True, exist_ok=True)
    address = phone_links_server.address(ident)
    head = head_block(_report_head(row, brief=_latest_brief(row["briefs"]), human=humans,
                                   also=also_pages, address=address),
                      ident=ident, file_line=_file_line(repo.path, folder, ident, repo_name=effective_repo_name))
    warnings = []
    try:
        if reuse is None:
            body = "\n\n".join([*quoted, _brief_blocks(row["briefs"]), briefing(ident, None if home is None else core_of(effective_program))])
            await _call(wf, "node", "edit", dict(node_handle=report_ap, note=head + "\n\n" + body, diff="none"))
        else:
            await _replace_head(wf, report_ap, head)
            tail = "\n\n".join([*quoted, _brief_blocks([row["briefs"][-1]])])
            await _call(wf, "node", "append_note", dict(node_handle=report_ap, text=tail, separator="\n\n"))
    except Exception as error:
        warnings.append(f"⚠️ report_page_write_failed: {report_ap}: {getattr(error, 'cls', '')}: {error}")
    programs = ([] if effective_program is None else [effective_program]) + also_pages
    warnings += await _refresh_cards(wf, programs, caller, cards_sync=cards_sync, store=store)
    seat_sh, oc_sh = stable_entry("scripts/oc_seat.sh", origin=__file__), stable_entry("scripts/oc.sh", origin=__file__)
    brief_seq = _latest_brief(row["briefs"])["seq"]
    start = [
        "bash", str(seat_sh), "quick",
        "--ladder", WRITER_LADDER,
        "--socket", report_ap,
        "--key", f"html-report:{ident}:brief:{brief_seq}",
    ]
    if effective_program is not None:
        start += ["--program", effective_program, "--no-map"]
    start += ["--row", "RESEARCH.explain", "--no-wait"]
    if receipt_out is not None:
        receipt_out.update(root=effective_program, socket=report_ap, report=dict(id=report_ap, folder=str(folder), start=start))
    return [f"🖼️ report {report_ap} · {row['title']} · being written", f"folder   {folder}", f"address  {address}",
            "start    " + " ".join(start), f'land     bash {oc_sh} html land "{report_ap}"', *warnings]


def check_page(folder, ident):
    errors, warnings = [], []
    index = folder / "index.html"
    if not index.is_file() or index.stat().st_size == 0:
        return [f"index.html is missing or empty in {folder}"], warnings
    big = [p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file() and p.stat().st_size > L.ARTIFACT_LIMIT]
    if big:
        errors.append("over 5 MB: " + ", ".join(big))
    text = index.read_text(encoding="utf-8", errors="replace")
    if f"[ap:{ident}]" not in text:
        errors.append(f"the page does not show its identifier [ap:{ident}]")
    if not re.search(r"<title>\s*[^<\s]", text, re.I):
        errors.append("the page has no <title>")
    if re.search("mermaid", text, re.I) and "deterministicIds" not in text:
        warnings.append("Mermaid without deterministicIds: true")
    return errors, warnings


class _LeadParser(HTMLParser):
    """Retain the first exact id="lead", tolerating unmatched and unclosed tags."""
    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root, self.stack, self.depth = None, [], 0

    def handle_starttag(self, tag, attrs):
        node = (tag, dict(attrs), [])
        if self.root is None:
            if node[1].get("id") != "lead":
                return
            self.root = node
            if tag not in self.VOID:
                self.stack, self.depth = [node], 1
        elif self.depth:
            self.stack[-1][2].append(node)
            if tag not in self.VOID:
                self.stack.append(node)
                if tag == self.root[0]:
                    self.depth += 1

    def handle_endtag(self, tag):
        if not self.depth:
            return
        if tag == self.root[0]:
            self.depth -= 1
            if not self.depth:
                self.stack = []
                return
        for at in range(len(self.stack) - 1, 0, -1):
            if self.stack[at][0] == tag:
                del self.stack[at:]
                break

    def handle_data(self, data):
        if self.depth:
            self.stack[-1][2].append(data)


_LEAD_DROP = {"script", "style", "svg", "img", "figure"}
_LEAD_BLOCKS = {"p", "div", "section", "article", "header", "footer", "aside", "main", "nav", "details", "summary",
                "table", "tr", "dl", "dt", "dd", "figcaption", "hr", "li"}


def _lead_dropped(node):
    return node[0] in _LEAD_DROP or "mermaid" in (node[1].get("class") or "").split()


def _lead_usable(nodes):
    return any(bool(n.strip()) if isinstance(n, str) else not _lead_dropped(n) and _lead_usable(n[2]) for n in nodes)


def _lead_plain(nodes):
    parts = []
    for node in nodes:
        if isinstance(node, str):
            parts.append(node)
        elif not _lead_dropped(node):
            text = _lead_plain(node[2])
            parts.append(f" {text} " if node[0] in _LEAD_BLOCKS | {"br", "pre", "ul", "ol", "td", "th"} else text)
    return "".join(parts)


def _lead_escape(text):
    return re.sub(r"([\\*_`\[\]<])", r"\\\1", re.sub(r"\s+", " ", text))


def _lead_join(parts):
    out = ""
    for part in parts:
        if out.endswith("\n"):
            part = part.lstrip(" ")
        if part.startswith("\n"):
            out = out.rstrip(" ")
        if out.endswith(" ") and part.startswith(" "):
            part = part.lstrip(" ")
        out += part
    return out


def _lead_wrap(text, before, after):
    body = text.strip()
    if not body:
        return text
    return text[:len(text) - len(text.lstrip())] + before + body + after + text[len(text.rstrip()):]


def _lead_list(node, in_link):
    tag, attrs, children = node
    start = (attrs.get("start") or "").strip()
    number = int(start) if re.fullmatch(r"[+-]?\d+", start) else 1
    parts = []
    for child in children:
        if not isinstance(child, str) and child[0] == "li" and not _lead_dropped(child):
            parts.append(_lead_render(child[2], in_link=in_link, marker=f"{number}." if tag == "ol" else "-"))
            number += 1
        else:
            content = _lead_render([child], in_link=in_link)
            if content:
                parts.append(content)
    return "\n".join(parts)


def _lead_render(nodes, *, in_link=False, inline=False, marker=None):
    blocks, buf = [], []
    def flush():
        text = _lead_join(buf)
        buf.clear()
        if not inline:
            text = re.sub(r"(?m)^( *)([#>+-]|\d+\.)",
                          lambda m: m[1] + (m[2][:-1] + r"\." if m[2].endswith(".") else "\\" + m[2]), text)
        if text.strip() or (inline and text):
            blocks.append((text, False))
    def walk(items):
        for node in items:
            if isinstance(node, str):
                buf.append(_lead_escape(node))
                continue
            tag, attrs, children = node
            if _lead_dropped(node):
                continue
            if tag == "br":
                buf.append("\n")
            elif tag in ("td", "th"):
                buf.append(" ")
                walk(children)
                buf.append(" ")
            elif tag == "code":
                text = " ".join(_lead_plain(children).split())
                if text:
                    fence = "`" * (1 + max((len(m[0]) for m in re.finditer(r"`+", text)), default=0))
                    pad = " " if text.startswith("`") or text.endswith("`") else ""
                    buf.append(f"{fence}{pad}{text}{pad}{fence}")
            elif tag in ("strong", "b", "em", "i", "a"):
                text = _lead_render(children, in_link=in_link or tag == "a", inline=True)
                if tag in ("strong", "b", "em", "i"):
                    mark = "**" if tag in ("strong", "b") else "*"
                    buf.append(_lead_wrap(text, mark, mark) if text.strip() else text)
                else:
                    url = (attrs.get("href") or "").strip()
                    if not in_link and re.match(r"^(?:https?|mailto):", url, re.I):
                        dest = f"<{url}>" if any(c in url for c in " ()") else url
                        buf.append(_lead_wrap(text if text.strip() else _lead_escape(url), "[", f"]({dest})"))
                    else:
                        buf.append(text)
            elif tag in ("ul", "ol", "blockquote", "pre") or re.fullmatch(r"h[1-6]", tag):
                flush()
                if tag in ("ul", "ol"):
                    text = _lead_list(node, in_link)
                elif tag == "pre":
                    text = _lead_render([_lead_plain(children)], in_link=in_link)
                else:
                    text = _lead_render(children, in_link=in_link)
                    if text:
                        text = "\n".join("> " + ln for ln in text.split("\n")) if tag == "blockquote" else "#### " + text
                if text:
                    blocks.append((text, tag in ("ul", "ol")))
            elif tag in _LEAD_BLOCKS:
                flush()
                walk(children)
                flush()
            else:
                walk(children)
    walk(nodes)
    flush()
    if marker is not None:
        out = marker
        for i, (text, is_list) in enumerate(blocks):
            lines = [ln for ln in text.strip(" \n").splitlines() if ln.strip()]
            if i == 0 and not is_list and lines:
                out += " " + lines.pop(0)
            out += "".join(f"\n    {ln}" for ln in lines)
        return out
    texts = [text for text, _ in blocks]
    if inline:
        if len(texts) < 2:
            return "".join(texts)
        return "\n\n".join([texts[0].rstrip(), *(t.strip() for t in texts[1:-1]), texts[-1].lstrip()])
    return "\n\n".join(t.strip(" \n") for t in texts if t.strip())


# @beacon[
#   id=oc-html@lead_markdown,
#   slice_labels=opc-html-report,opc-cards-reports,
#   kind=ast,
#   comment=Lift the first exact id="lead" into readable Markdown with lists and inline formatting; tolerate broken markup, omit diagrams and scripts, and distinguish no element from no retained text.,
# ]
def lead_markdown(html):
    parser = _LeadParser()
    parser.feed(html)
    parser.close()
    if parser.root is None:
        return None
    return _lead_render([parser.root]) if _lead_usable([parser.root]) else ""


# @beacon[
#   id=oc-html@project_human_link,
#   slice_labels=opc-cards-reports,opc-html-report,
#   kind=ast,
#   comment=Read the named human page to locate only this report's generated line, replace it or insert above Full record by exact search/replace, otherwise append; citations and all authored body bytes remain untouched and refusals stay named.,
# ]
async def _project_human_link(wf, page, line, ident):
    note = await oc_seal.read_note(wf, page)
    rows = note.split("\n")
    ending = f" · [ap:{ident}] · {phone_links_server.address(ident)}"
    hits = [ln for ln in rows if ln.startswith("HTML report → ") and ln.endswith(ending)]
    if len(hits) > 1:
        raise Refused(f"human_line_duplicate: {page}: {len(hits)} generated lines; nothing written")
    if hits:
        if hits[0] == line:
            return f"linked   For the human {page} (already)"
        error = await oc_seal.edit_note(wf, page, hits[0], line)
    else:
        full = next((ln for ln in rows if ln.startswith("Full record → ")), None)
        if full is None:
            await _call(wf, "node", "append_note", dict(node_handle=page, text=line, separator="\n\n"))
            error = ""
        else:
            error = await oc_seal.edit_note(wf, page, full, line + "\n\n" + full)
    if error:
        raise Refused(str(error))
    return f"linked   For the human {page}"


def _commit_other_repo_folder(repo: Repo, folder: Path, *, ident: str, title: str, reason: str) -> str | None:
    """Commit one tracked report folder inside a declared non-nexus-data repo (zero manifest.json writes)."""
    rel = folder.resolve().relative_to(repo.path.resolve())
    paths: list[str] = []
    for dirpath, _, filenames in os.walk(folder):
        for fname in filenames:
            full = Path(dirpath, fname)
            if not fname.endswith(".nexus-tmp") and full.stat().st_size <= L.ARTIFACT_LIMIT:
                paths.append((rel / full.relative_to(folder)).as_posix())
    with repo.foreground():
        if repo.staged():
            repo.reset_index()
        try:
            repo.add(sorted(paths))
            repo.remove([
                path for path in repo.ls_files(rel.as_posix() + "/")
                if not (repo.path / path).exists()
            ])
            if not repo.staged():
                return None
            clean_title = " ".join(str(title).split())
            clean_reason = " ".join(str(reason).split())
            return repo.commit(f"{ident} · HTML report · {clean_title}\n\nReason: {clean_reason}\n")
        except Exception:
            repo.reset_index()
            raise


# @beacon[
#   id=oc-html@land_report,
#   slice_labels=opc-html-report,opc-basic,opc-export,opc-cards-reports,
#   kind=ast,
#   comment=Land the checked artifact resolving repository and folder strictly via Room.report + report_taxonomy (falling back to artifact_dir only on historical NULL artifact_path), committing via MemoryWriter for nexus-data or Repo.foreground() for another declared repo, committing provenance through ReportsStore, then updating only the page head, cards, and generated human lines.,
# ]
async def land_report(wf, ident, *, name=None, human=(), also=(), no_commit=False, by=None,
                      clock=time.time, state_dir=None, store=None, room=None, repo=None,
                      settings=None, taxonomy=None, cards_sync=None):
    report_ap = _ap(ident)
    ident = core_of(report_ap)
    caller = identity.session_identity() if by is None else by
    now = clock()
    with _reader_room(store, room) as reader:
        report = room_data(reader.report(report_ap))
        home = None if report["home_program"] is None else room_data(
            reader.program(report["home_program"], live=False))
    opted_out = home is not None and home["export_opt_out"] == 1
    title = report["title"] if name is None else " ".join(name.split())
    if not title or len(title) > NAME_CHARS:
        raise Refused(f"invalid_argument: name needs 1 to {NAME_CHARS} characters")
    repo_name = report.get("repository") or report_taxonomy.DEFAULT_REPO
    if repo is None:
        active_settings = (
            settings
            if settings is not None
            else (oc_export.load_settings() if repo_name == report_taxonomy.DEFAULT_REPO else None)
        )
        try:
            repo_root = report_taxonomy.resolve_repo(repo_name, taxonomy=taxonomy, settings=active_settings)
        except ValueError as err:
            raise Refused(str(err)) from None
        repo = (
            oc_export.open_repo(active_settings, create=False)
            if repo_name == report_taxonomy.DEFAULT_REPO
            else Repo(repo_root)
        )
    if report.get("artifact_path"):
        try:
            folder = report_taxonomy.resolve_artifact_folder(repo.path, report["artifact_path"])
        except ValueError as err:
            raise Refused(str(err)) from None
        if not folder.is_dir():
            raise Refused(f"not_found: no report folder for {report_ap}")
    else:
        folder = oc_export.artifact_dir(repo.path, ident)
        if folder is None:
            raise Refused(f"not_found: no report folder for {report_ap}")
    errors, warnings = check_page(folder, ident)
    if errors:
        raise Refused("\n".join(errors))
    raw = (folder / "index.html").read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    markdown = lead_markdown(raw.decode("utf-8"))
    if not markdown:
        if report["trigger_kind"] == "desk":
            raise Refused("lead_not_found: a Desk report needs a usable lead")
        warnings.append("lead not recorded: no usable marked lead")
    lead = None if not markdown else json.dumps(dict(
        schema=1, markdown=markdown, chars=len(markdown), sha256=digest,
        at=datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")), ensure_ascii=False) + "\n"
    commit = None
    if opted_out or no_commit:
        if lead is None:
            (folder / "lead.json").unlink(missing_ok=True)
        else:
            repo.write((folder / "lead.json").relative_to(repo.path).as_posix(), lead.encode("utf-8"))
    elif repo_name == report_taxonomy.DEFAULT_REPO:
        from memory.gitwriter import MemoryWriter
        from memory.config import load
        memory_state = Path(load()["state_dir"]) if state_dir is None else Path(state_dir)
        writer = MemoryWriter(repo.path, memory_state)
        request = writer.submit("artifact", f"artifact:{ident}", dict(
            folder=folder.relative_to(repo.path).as_posix(), ident=ident, title=title,
            reason=f"oc.sh html land {report_ap}", lead_action="write" if lead else "remove",
            lead_bytes=lead, lead_sha256=digest if lead else None, lead_markdown=markdown))
        committed = writer.complete(request["id"])
        commit = committed["commit"]
    else:
        if lead is None:
            (folder / "lead.json").unlink(missing_ok=True)
        else:
            repo.write((folder / "lead.json").relative_to(repo.path).as_posix(), lead.encode("utf-8"))
        commit = _commit_other_repo_folder(
            repo, folder, ident=ident, title=title, reason=f"oc.sh html land {report_ap}"
        )
    humans = _merge(_links(report, "human_page"), [_ap(p) for p in human])
    also_pages = _merge(_links(report, "also_program"), [_ap(p) for p in also])
    with _writable_store(store) as active:
        ReportsStore(active, clock=clock).land_report(
            report_ap, caller=caller, landed_by=caller, title=title, artifact_path=(
                folder / "index.html").relative_to(repo.path).as_posix(), html_sha256=digest,
            links=[(p, "human_page") for p in humans] + [(p, "also_program") for p in also_pages],
            writer_result_text=None, now=now, expected_version=report["version"])
        landed = _typed_report(active, report_ap)
    address = phone_links_server.address(ident)
    line = report_line(title, ident, address)
    out = [line, *(f"⚠️ {w}" for w in warnings),
           f"commit   {commit}" if commit else "commit   none"]
    head = head_block(_report_head(landed, brief=None, human=humans, also=also_pages, address=address),
                      ident=ident, file_line=_file_line(repo.path, folder, ident, repo_name=repo_name))
    try:
        await _replace_head(wf, report_ap, head)
    except Exception as error:
        out.append(f"⚠️ report_page_write_failed: {report_ap}: {getattr(error, 'cls', '')}: {error}")
    out += await _refresh_cards(wf, ([] if home is None else [report["home_program"]]) + also_pages,
                                caller, cards_sync=cards_sync, store=store)
    for page in humans:
        try:
            out.append(await _project_human_link(wf, page, line, ident))
        except Exception as error:
            out.append(f"⚠️ human_line_write_failed: {page}: {getattr(error, 'cls', '')}: {error}")
    return out


# @beacon[
#   id=oc-html@file_report,
#   slice_labels=opc-html-report,opc-export,
#   kind=ast,
#   comment=Zero-DB, zero-Workflowy filing verb oc.sh html file for repository-scope reports (beacon_slice, etc.): resolves path via report_taxonomy, enforces strict UTF-8 and 5 MiB limit, and commits through MemoryWriter (repo_report JSON html_text) for nexus-data or Repo.foreground() for another declared repo.,
# ]
def file_report(*, kind, file_path, source=None, repo_name=report_taxonomy.DEFAULT_REPO,
                reason=None, no_commit=False, state_dir=None, settings=None, taxonomy=None,
                receipt_out=None):
    """File a repository-scope HTML report (zero engine.sqlite3 rows, zero Workflowy pages)."""
    try:
        repo_root, rel_path = report_taxonomy.resolve_repo_report_path(
            kind, file_path, repo_name=repo_name, taxonomy=taxonomy, settings=settings
        )
    except ValueError as err:
        raise Refused(str(err)) from None

    if source is None:
        target = repo_root / rel_path
        if not target.is_file():
            raise Refused(f"source_missing: {target} does not exist and --source was not provided")
        raw = target.read_bytes()
    elif source == "-":
        if hasattr(sys.stdin, "buffer"):
            raw = sys.stdin.buffer.read()
        else:
            raw = sys.stdin.read().encode("utf-8")
    else:
        src_path = Path(source)
        if not src_path.is_file():
            raise Refused(f"source_missing: {src_path}")
        raw = src_path.read_bytes()

    if not raw or len(raw) > L.ARTIFACT_LIMIT:
        raise Refused(f"invalid_argument: HTML source must be 1..{L.ARTIFACT_LIMIT} bytes, got {len(raw)}")
    try:
        html_text = raw.decode("utf-8")
    except UnicodeDecodeError as err:
        raise Refused(f"invalid_utf8: HTML source must be valid UTF-8: {err}") from None

    clean_reason = (
        " ".join(str(reason).split())
        if reason is not None and str(reason).strip()
        else f"oc.sh html file {kind} {rel_path}"
    )
    commit = None
    if no_commit:
        if source is not None:
            Repo(repo_root).write(rel_path, raw)
    elif repo_name == report_taxonomy.DEFAULT_REPO:
        from memory.gitwriter import MemoryWriter
        from memory.config import load
        memory_state = Path(load()["state_dir"]) if state_dir is None else Path(state_dir)
        writer = MemoryWriter(repo_root, memory_state)
        request = writer.submit(
            "repo_report",
            f"repo_report:{kind}:{rel_path}",
            {
                "report_kind": kind,
                "rel_path": rel_path,
                "html_text": html_text,
                "reason": clean_reason,
            },
        )
        committed = writer.complete(request["id"])
        commit = committed["commit"]
    else:
        other = Repo(repo_root)
        with other.foreground():
            if other.staged():
                other.reset_index()
            try:
                other.write(rel_path, raw)
                other.add([rel_path])
                if other.staged():
                    commit = other.commit(f"{kind} · HTML report · {rel_path}\n\nReason: {clean_reason}\n")
            except Exception:
                other.reset_index()
                raise

    full_path = repo_root / rel_path
    if receipt_out is not None:
        receipt_out.update(
            kind=kind,
            repo=repo_name,
            rel_path=rel_path,
            path=str(full_path),
            commit=commit,
            bytes=len(raw),
        )
    return [
        f"📄 repo report ({kind}) · {rel_path}, in {repo_name}",
        f"path     {full_path}",
        f"commit   {commit}" if commit else "commit   none",
    ]


def parser():
    from oc_common import prose_flag
    p = argparse.ArgumentParser(prog="oc.sh html", description=__doc__)
    sub = p.add_subparsers(dest="verb", required=True)
    opened = sub.add_parser("open")
    opened.add_argument("--about", required=True)
    opened.add_argument("--kind", default=None)
    opened.add_argument("--program")
    opened.add_argument("--repo", default=None)
    prose_flag(opened, "--name", required=True)
    opened.add_argument("--trigger", required=True, choices=TRIGGERS)
    opened.add_argument("--brief-file")
    opened.add_argument("--words", nargs="+", action="extend", default=[])
    opened.add_argument("--under")
    opened.add_argument("--reuse")
    landed = sub.add_parser("land")
    landed.add_argument("report")
    prose_flag(landed, "--name")
    landed.add_argument("--no-commit", action="store_true")
    for cmd in (opened, landed):
        cmd.add_argument("--human", action="append", default=[])
        cmd.add_argument("--also", action="append", default=[])
        cmd.add_argument("--json", action="store_true")
    filed = sub.add_parser("file")
    filed.add_argument("--kind", required=True)
    filed.add_argument("--file", dest="file_path", required=True)
    filed.add_argument("--source", default=None)
    filed.add_argument("--repo", default=report_taxonomy.DEFAULT_REPO)
    prose_flag(filed, "--reason", required=False)
    filed.add_argument("--no-commit", action="store_true")
    filed.add_argument("--json", action="store_true")
    return p


async def _run(args, receipt_out=None):
    from oc_common import read_text_source
    async with oc_seal.client() as wf:
        if args.verb == "open":
            brief = "" if args.brief_file is None else read_text_source(args.brief_file, strip=False, allow_empty=True)
            return await open_report(wf, about=args.about, name=args.name, trigger=args.trigger, brief=brief,
                                     kind=args.kind, program=args.program, repo_name=args.repo,
                                     words=args.words, under=args.under, reuse=args.reuse,
                                     human=args.human, also=args.also, receipt_out=receipt_out)
        return await land_report(wf, args.report, name=args.name, human=args.human, also=args.also,
                                 no_commit=args.no_commit)


def main(argv=None):
    import oc_receipt
    from memory.gitwriter import Queued
    args = parser().parse_args(argv)
    receipt = {}
    try:
        if args.verb == "file":
            lines = file_report(
                kind=args.kind,
                file_path=args.file_path,
                source=args.source,
                repo_name=args.repo,
                reason=args.reason,
                no_commit=args.no_commit,
                receipt_out=receipt,
            )
        else:
            lines = asyncio.run(_run(args, receipt_out=receipt))
    except Queued as error:
        print(f"queued · {error.identity}")
        if args.json:
            oc_receipt.emit_receipt("queued", request_id=error.request_id, identity=error.identity)
        return 4
    except (StoreError, StateRefused, oc_seal.Refusal, OSError, RuntimeError, ValueError) as error:
        print(f"❌ {getattr(error, 'cls', '')}: {error}", file=sys.stderr)
        if args.json:
            oc_receipt.emit_receipt("failed", error=oc_receipt.make_error(error))
        return 1
    print("\n".join(lines))
    if args.json:
        oc_receipt.emit_receipt("ok", **receipt)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
