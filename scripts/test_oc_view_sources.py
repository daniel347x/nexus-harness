"""The other-sources index (oc_view_sources): fixtures only, no live Workflowy, usage-database or model calls."""
import asyncio
import contextlib
import hashlib
import json
import sqlite3
import subprocess
from types import SimpleNamespace
from unittest.mock import patch
from uuid import UUID

import yaml
import pytest

import oc_view_sources as V
import oc_view_story as S


NOW = 1_794_000_000
REPO = "/mnt/e/__daniel347x/__Dan_Root/__repos/sample-sandbox-prototype"

# Synthetic StageConfiguration [ap:SC0001] rev 2 fixture for entry parsing: distinct handles, paths, fields, notes
# and qualifiers covering every field shape. Comments and prose that merely mention a handle are not entries.
AIRLOCK = """\
*Prepared at seeding; accepted by Conductor -001, DECISION [ap:DC0001].*

```yaml
stage_configuration:
  program: "[ap:PR0001]"
  profile: lean
  fixtures: full
  contract:
    unit_contract: brief
    acceptance: conductor        # Example fixture note ([ap:SA0001])
  deliverables:
    - {kind: repo, location: "/mnt/e/__daniel347x/__Dan_Root/__repos/sample-sandbox-prototype"}
    - {kind: workflowy, location: "[ap:PR0001]"}
  working_directory: "/mnt/e/__daniel347x/__Dan_Root/__repos/sample-sandbox-prototype"
  orientation:
    source_map_roots: ["4ed0ab00"]   # the sample source map, read-only
    seed: null
    seed_status: approximate
  namespace_tag: {tag: null, registered: false}
  audit_bar:
    profile: practical
    bar: "[ap:YUQ0H5]"
    criterion: "Blocks only what would make a shown result untrue or unusable. Everything else goes to the Ledger."
    applies_to: [whole_unit_auditor]
  prompt_author: [implementer]
  judgment:
    effort_bias: lean
    whole_unit_progression: "One whole-program check at the end, before the release summary."
  cast:
    - {role: recon, agent: opus55-max, model: anthropic/claude-opus-5-5, variant: max}
    - {role: prompt_author, agent: opus55-xhigh, model: anthropic/claude-opus-5-5, variant: xhigh}
    - {role: implementer, agent: quick-sol61-xhigh, model: openai/gpt-6.1-sol, variant: xhigh, fallback: {agent: quick-opus55-xhigh, variant: xhigh}}
    - {role: consolidator, agent: opus55-xhigh, model: anthropic/claude-opus-5-5, variant: xhigh}
    - {role: whole_unit_auditor, agent: opus55-xhigh, model: anthropic/claude-opus-5-5, variant: xhigh}
    - {role: test_analyst, agent: quick-haiku55-high, model: anthropic/claude-haiku-5-5, variant: high}
    - {role: spine_planner, agent: opus55-xhigh, model: anthropic/claude-opus-5-5, variant: xhigh}
    - {role: support_planner, agent: opus55-xhigh, model: anthropic/claude-opus-5-5, variant: xhigh}
    - {role: helper, agent: quick-haiku55-high, variant: high, fallback: {agent: quick-sol61-medium, variant: medium}}
  role_manuals: null
  standing_tabs: []
  standing_estates:
    - {"dock": "5acedb00", roles: [recon, prompt_author], read: optional, view: headings_only, note: "The SANDBOX Dock: the sample configuration and the drafts."}
  standing_worker_clauses:
    - {handle: "[ap:GDR001]", roles: [all], load: before}
    - {handle: "[ap:XY27PH]", roles: [implementer, prompt_author], load: before}
  standing_attachments:
    - {"ref": "a909ab00", "kind": "dock", roles: [all], read: optional, note: "The SAMPLE Project Map. Level 1 for every role."}
    - {"ref": "[ap:PL0001]", "kind": "node", roles: [recon, prompt_author, whole_unit_auditor], read: required, note: "The sample plan."}
    - {"ref": "[ap:RP0001]", "kind": "node", roles: [recon, prompt_author, whole_unit_auditor], read: required, note: "The role-by-role plan."}
    - {"ref": "[ap:CA0001]", "kind": "node", roles: [recon, prompt_author], read: optional, note: "The architecture checklist."}
    - {"ref": "[ap:WP0001]", "kind": "node", roles: [recon, prompt_author, implementer], read: required, note: "The sample prototype's record."}
    - {"ref": "[ap:PP0001]", "kind": "node", roles: [recon, prompt_author], read: optional, note: "The sample configuration checklist."}
    - {"ref": "[ap:SS0001]", "kind": "node", roles: [prompt_author, whole_unit_auditor], read: optional, note: "Sections 7-8 only."}
  required_conductor_worker_clauses:
    - {handle: "[ap:H7FOFB]"}
    - {handle: "[ap:P4AH5X]", note: "the program is handed the SAMPLE Project Map"}
    - {handle: "[ap:GDR001]", note: "every sample program: the standing rule"}
    - {handle: "[ap:PXT001]", note: "the sample test protocol, should any sample test run"}
  seats:
    seat_clauses:
      - {handle: "[ap:TQPZKC]", note: "the RECON pre-pass and every fork of it", helpers: none}
  standing_inputs: ["[ap:SV0001]"]
  tests:
    protocol: "[ap:PXT001]"       # sample tests run through the configured local runner
    run_from: wsl
    cadence: conductor
  tethers: null
  context_handoff_threshold: model
  halt_policy: "default HALT · table [ap:6CKACG] · flags vocabulary there"
  accepted: {by: "Operator (example session, seed authorization [ap:SA0001]); verified and recorded by Conductor -001", at: "2026-11-15", decision: "[ap:DC0001]"}
  revision_log:
    - "rev 1 — draft at seeding [ap:SA0001]"
    - "rev 2 — accepted [ap:DC0001], 2026-11-15"
```
"""

POLICY = """\
⚡ Quick program. Its job is [ap:ELONRW].

```yaml
policy:
  profile: quick
  job: "[ap:ELONRW]"
  route: fresh
  map: "[ap:K8FSEV]"
  maps: ["[ap:K8FSEV]", "[ap:ECOT1S]"]
  worker: quick-opus55-max
  row: RESEARCH.measure
  fork_from: null
  continuations: 40
  authority: "Dan, Manager-Session-270 — 'just go on and make it'"

quick_state:
  state: running
```
"""


def identities(entries):
    """Each locator stands for itself: the airlock's handles are all distinct nodes."""
    return {entry["locator"]: {"identity": entry["locator"]} for entry in entries}


def test_the_airlock_stage_configuration_gives_its_23_entries_and_20_items_and_the_split_adds_the_authority():
    parsed = V.stage_entries(AIRLOCK)
    assert parsed["error"] is None and parsed["workingDirectory"] == REPO
    whole = [entry for entry in parsed["entries"] if not entry["path"].startswith("accepted.by")]
    # The census of whole-value handles and paths ([ap:JVQMDR]): 23 entries naming 20 distinct items.
    assert len(whole) == 23
    assert len(V.consolidate(whole, identities(whole))) == 20
    # The specification splits accepted.by into its handles: the seed authorization joins as entry 24, item 21.
    assert [entry["locator"] for entry in parsed["entries"] if entry["path"] == "accepted.by"] == ["[ap:SA0001]"]
    assert len(parsed["entries"]) == 24 and len(V.consolidate(parsed["entries"], identities(parsed["entries"]))) == 21
    locators = {entry["locator"] for entry in parsed["entries"]}
    # Skipped: the root itself under program:, model ids, prose (comments, halt_policy, revision_log, criterion).
    assert "[ap:6CKACG]" not in locators and "anthropic/claude-opus-5-5" not in str(parsed["entries"])
    assert sum(entry["locator"] == "[ap:PR0001]" for entry in parsed["entries"]) == 1  # the deliverable, not program:
    assert parsed["fields"][:3] == ["deliverables", "working_directory", "orientation.source_map_roots"]
    assert {"cast", "accepted.by", "accepted.decision"} <= set(parsed["fields"]) and "standing_tabs" not in parsed["fields"]
    cast = [line["text"] for line in parsed["lines"] if line["field"] == "cast"]
    assert len(cast) == 9
    assert cast[2] == "implementer → quick-sol61-xhigh · openai/gpt-6.1-sol · xhigh · fallback quick-opus55-xhigh · xhigh"
    assert cast[8] == "helper → quick-haiku55-high · high · fallback quick-sol61-medium · medium"


def test_an_item_under_two_fields_is_one_entry_naming_both_with_each_note_and_its_qualifiers():
    parsed = V.stage_entries(AIRLOCK)
    rows = V.consolidate(parsed["entries"], identities(parsed["entries"]))
    golden = next(row for row in rows if row["locator"] == "[ap:GDR001]")
    assert [field["path"] for field in golden["fields"]] == ["standing_worker_clauses[0].handle",
                                                              "required_conductor_worker_clauses[2].handle"]
    assert golden["fields"][0]["qualifiers"] == {"roles": ["all"], "load": "before"}
    assert golden["fields"][1]["note"] == "every sample program: the standing rule"
    repo = next(row for row in rows if row["kind"] == "path")
    assert repo["locator"] == REPO and [field["path"] for field in repo["fields"]] == ["deliverables[0].location",
                                                                                        "working_directory"]
    assert repo["fields"][0]["qualifiers"] == {"kind": "repo"}
    project_map = next(row for row in rows if row["locator"] == "a909ab00")
    assert project_map["fields"][0]["qualifiers"] == {"kind": "dock", "roles": ["all"], "read": "optional"}
    assert project_map["fields"][0]["note"].startswith("The SAMPLE Project Map")


def test_an_owned_item_is_marked_and_carries_no_title():
    parsed = V.stage_entries(AIRLOCK)
    titles = identities(parsed["entries"])
    titles["[ap:SV0001]"] = {"identity": "node:sky", "owned": True, "title": "should not show"}
    titles["[ap:PL0001]"] = {"identity": "short:6b37a8ba", "title": "Dan's plan", "archived": True}
    rows = V.consolidate(parsed["entries"], titles)
    sky = next(row for row in rows if row["locator"] == "[ap:SV0001]")
    assert sky["owned"] is True and sky["title"] is None
    assert V._item_text(sky) == "[ap:SV0001] · in this program's records"
    plan = next(row for row in rows if row["locator"] == "[ap:PL0001]")
    assert V._item_text(plan) == "[ap:PL0001] · 📦 archived · Dan's plan"
    unknown = next(row for row in rows if row["locator"] == "[ap:SS0001]")
    assert V._item_text(unknown) == "[ap:SS0001] · title unavailable"
    assert set(sky) == {"part", "kind", "locator", "title", "fields", "owned", "archived", "exists", "decision"}


def test_a_quick_program_policy_block_parses_its_handles_and_lines():
    parsed = V.policy_entries(POLICY)
    assert parsed["source"] == "policy" and parsed["error"] is None
    assert [(entry["path"], entry["locator"]) for entry in parsed["entries"]] == [
        ("job", "[ap:ELONRW]"), ("map", "[ap:K8FSEV]"), ("maps[0]", "[ap:K8FSEV]"), ("maps[1]", "[ap:ECOT1S]")]
    assert [(line["field"], line["text"]) for line in parsed["lines"]] == [
        ("route", "fresh"), ("worker", "quick-opus55-max"), ("row", "RESEARCH.measure"),
        ("authority", "Dan, Manager-Session-270 — 'just go on and make it'")]
    rows = V.consolidate(parsed["entries"], identities(parsed["entries"]))
    assert [row["locator"] for row in rows] == ["[ap:ELONRW]", "[ap:K8FSEV]", "[ap:ECOT1S]"]
    assert parsed["fields"] == ["job", "map", "maps", "route", "worker", "row", "authority"]


def test_an_unquoted_handle_a_windows_path_and_a_relative_path_under_the_working_directory():
    note = ("```yaml\nstage_configuration:\n  working_directory: 'E:\\__repos\\demo'\n  standing_inputs: [[ap:abc123]]\n"
            "  standing_attachments:\n    - {ref: scripts/oc_view.py, kind: file}\n    - {ref: 'uri:https://example.com/x', kind: uri}\n"
            "  tethers: [{handle: ap:QQ11ZZ, note: the to-do}]\n```\n")
    parsed = V.stage_entries(note)
    assert [(entry["path"], entry["locator"]) for entry in parsed["entries"]] == [
        ("working_directory", "/mnt/e/__repos/demo"), ("standing_inputs[0]", "[ap:ABC123]"),
        ("standing_attachments[0].ref", "/mnt/e/__repos/demo/scripts/oc_view.py"), ("tethers[0].handle", "[ap:QQ11ZZ]")]
    assert V.stage_entries("```yaml\nstage_configuration:\n  x: [unclosed\n```\n")["error"]


def member(sid, *, created, updated=None, title="", agent=None, model=None, kind=None, row=None, socket=None,
           status="idle", shows=None, parent=None, claude=None):
    metadata = {"program": "[ap:PROG01]"}
    if kind:
        metadata["kind"] = kind
    if row:
        metadata.update({"stamp_v": 1, "row": row, "launcher": "oc_seat.quick"})
    if socket:
        metadata["socket"] = socket
    session = {"id": sid, "parentID": parent, "title": title, "agent": agent,
               "model": model or {"providerID": "openai", "id": "gpt-6.1-sol", "variant": "xhigh"},
               "metadata": metadata, "time": {"created": created * 1000, "updated": (updated or created) * 1000}}
    if row:
        session["row"] = row
    if socket:
        session["socket"] = socket
    if shows is not None:
        session["shows"] = shows
    elif status is not None:
        session["status"] = status
    if claude is not None:
        session.pop("status", None)
        if shows is None:
            phase = claude.get("phase")
            busy_kinds = claude.get("busy_kinds") or []
            if phase == "done":
                session["shows"] = "done"
            elif phase == "running":
                session["shows"] = "bg-wait" if busy_kinds == ["background_tasks"] else "busy"
        session.update(backend="claude", claude=claude)
    return session


def roster(tmp_path):
    """25 Conductors (1-5 only in the registry), 40 workers, 3 helpers, one unstamped worker the usage database
    knows and one it does not."""
    registry = [{"number": number, "sessionId": f"cc-{number:08d}-0000-4000-8000-000000000000", "backend": "claude"}
                for number in range(1, 26)]
    members = [member(f"cc-{number:08d}-0000-4000-8000-000000000000", created=NOW - 100_000 + number * 100,
                      updated=NOW - 90_000, title=f"[ap:PROG01]-{number:03d} · PROGRAM · Program", agent="conductor",
                      kind="conductor", model={"providerID": "anthropic", "id": "claude-opus-5-5", "variant": "xhigh"},
                      shows="idle" if number == 25 else "ended", row="CONDUCTOR" if number % 2 else None)
               for number in range(6, 26)]
    members[-1]["time"]["updated"] = NOW * 1000  # -025 was active just now
    members += [member(f"ses_w{number:02d}", created=NOW - 200_000 + number * 10, title=f"Worker {number}",
                       agent="quick-sol61-xhigh", row="IMPL.primary", socket=f"[ap:SOCK{number:02d}]",
                       shows="busy" if number == 1 else "ended")
                for number in range(1, 41)]
    members += [member("ses_h1", created=NOW - 300_000, kind="helper", agent="quick-ds41go-flash", shows="busy", parent="ses_w40"),
                member("ses_h2", created=NOW - 290_000, kind="helper", agent="quick-ds41go-flash", shows="ended", parent="ses_w40"),
                member("ses_h3", created=NOW - 280_000, kind="helper", agent="quick-ds41go-flash", shows="ended", parent="ses_w39"),
                member("ses_read", created=NOW - 10, title="old unstamped worker", agent="quick-opus55-max", shows="idle"),
                member("ses_title", created=NOW - 5, title="[ap:PROG01] ▸ seat · [ap:SOCK99] · implementer · build it",
                       agent="build", model={"providerID": "openai", "id": "gpt-6.1-sol", "variant": "high"}, shows="idle")]
    path = tmp_path / "usage.sqlite"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE sessions (id TEXT, agent TEXT, model TEXT, thinking_level TEXT, seat_role TEXT)")
    db.execute("CREATE TABLE session_rows (session_id TEXT, row_code TEXT, seat_role TEXT)")
    db.execute("INSERT INTO sessions VALUES ('ses_read', 'quick-opus55-max', 'claude-opus-5-5', 'max', 'quick worker')")
    db.execute("INSERT INTO session_rows VALUES ('ses_read', 'RESEARCH.measure', 'quick worker')")
    db.commit()
    db.close()
    return members, registry, path


def test_sessions_list_every_live_one_the_newest_20_conductors_and_30_others_then_one_count_line(tmp_path):
    members, registry, path = roster(tmp_path)
    part = V.session_lines(members, registry, usage_db=path, program="[ap:PROG01]")
    lines = part["lines"]
    conductors = [line for line in lines if "· -0" in line]
    assert [line.rsplit("· -", 1)[1] for line in conductors] == [f"{number:03d}" for number in range(25, 5, -1)]
    workers = [line for line in lines if line.startswith("- ses_w")]
    # every live one (busy or live idle: worker 1, helper 1, the two newest sessions, -025), plus the newest
    # 30 others (the two newest sessions and workers 40-13), so worker 1 is listed whatever its age
    assert len(workers) == 29 and workers[0].startswith("- ses_w40 ") and workers[-2].startswith("- ses_w13 ")
    assert workers[-1].startswith("- ses_w01 ") and workers[-1].endswith("live busy · socket [ap:SOCK01]")
    assert not any(line.startswith(("- ses_w02 ", "- ses_w12 ")) for line in lines)
    assert lines[-2].startswith("- ses_h1 ")  # a helper while live, the oldest listed
    assert not any(line.startswith(("- ses_h2 ", "- ses_h3 ")) for line in lines)
    assert [line.split(" · ", 1)[0] for line in lines[20:22]] == ["- ses_title", "- ses_read"]
    assert part["counts"] == {"sessions": 70, "listed": 52, "notListed": 18, "conductors": 5, "helpers": 2, "others": 11}
    assert lines[-1] == ("- 18 more not listed (5 Conductors · 2 helpers · 11 other sessions): every Conductor is in the "
                         "packet's registry; `oc.sh view \"[ap:PROG01]\" --workers all` lists the workers; History keeps "
                         "the trimmed conversations.")
    assert part["rows"][-1]["kind"] == "line" and part["rows"][0]["kind"] == "session"


def test_session_lines_carry_row_label_agent_or_model_liveness_and_the_title_fallback(tmp_path):
    members, registry, path = roster(tmp_path)
    lines = {line.split(" · ", 1)[0][2:]: line for line in V.session_lines(members, registry, usage_db=path)["lines"]}
    assert lines["cc-00000025-0000-4000-8000-000000000000"] == (
        "- cc-00000025-0000-4000-8000-000000000000 · CONDUCTOR · claude-opus-5-5#xhigh · live idle · -025")
    assert lines["ses_w40"] == "- ses_w40 · IMPL.primary · quick-sol61-xhigh · ended · socket [ap:SOCK40]"
    assert lines["ses_read"] == "- ses_read · RESEARCH.measure · quick-opus55-max · live idle"
    assert lines["ses_title"] == "- ses_title · not recorded · gpt-6.1-sol#high · live idle"
    unknown = member("ses_x", created=NOW, title="no role here", status=None)
    assert V.session_lines([unknown], [])["lines"] == ["- ses_x · not recorded · gpt-6.1-sol#xhigh · not known"]
    busy = member("cc-1", created=NOW, shows="busy")
    waiting = member("cc-2", created=NOW, shows="bg-wait")
    states = {line.split(" · ", 1)[0][2:]: line.rsplit(" · ", 1)[1] for line in V.session_lines([busy, waiting], [])["lines"]}
    assert states == {"cc-1": "live busy", "cc-2": "live idle"}


def test_registry_conductors_missing_from_the_snapshot_are_trimmed_and_the_database_names_them(tmp_path):
    registry = [{"number": 3, "sessionId": "ses_gone"}]
    path = tmp_path / "usage.sqlite"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE sessions (id TEXT, agent TEXT, model TEXT, thinking_level TEXT, seat_role TEXT)")
    db.execute("CREATE TABLE session_rows (session_id TEXT, row_code TEXT, seat_role TEXT)")
    db.execute("INSERT INTO sessions VALUES ('ses_gone', 'conductor', 'gpt-6.1-sol', 'xhigh', 'Conductor')")
    db.commit()
    db.close()
    assert V.session_lines([], registry, usage_db=path)["lines"] == [
        "- ses_gone · Conductor · gpt-6.1-sol#xhigh · trimmed · -003"]
    assert V.session_lines([], registry, usage_db=tmp_path / "missing.sqlite")["lines"] == [
        "- ses_gone · conductor · model unknown · trimmed · -003"]


def decision(number, core, title, text):
    return {"id": f"dec-{number}", "handle": f"[ap:{core}]", "title": title, "text": text, "class": "decision"}


def test_decision_references_filter_by_ownership_and_known_items_deduplicate_in_history_order():
    items = [decision(1, "DEC001", "DECISION · accepted · on [ap:OWN001]",
                      "Prose names [ap:OUT001] and our own [ap:OWN001].\n```yaml\ninputs: ['[ap:OUT002]', '[ap:SKY001]']\n```"),
             decision(2, "DEC002", "DECISION · later", "Again [ap:OUT001], then [ap:OUT003] and an alias 1eca1c3d of OUT002.")]
    identities = {"[ap:OUT001]": "short:aaaa0001", "[ap:OUT002]": "short:1eca1c3d", "1eca1c3d": "short:1eca1c3d",
                  "[ap:OUT003]": "short:aaaa0003", "[ap:OWN001]": "node:own", "[ap:SKY001]": "node:sky"}
    references = V.decision_references(items, owned={"node:own"}, known={"node:sky"}, identify=identities.get)
    assert [(ref["locator"], ref["decision"]["handle"]) for ref in references] == [
        ("[ap:OUT001]", "[ap:DEC001]"), ("[ap:OUT002]", "[ap:DEC001]"), ("[ap:OUT003]", "[ap:DEC002]")]
    # a known item (Part A, the SkyView, a current Brief) is dropped like an owned one
    assert V.decision_references(items, owned={"node:own"}, known={"short:aaaa0001", "node:sky"},
                                 identify=identities.get)[0]["locator"] == "[ap:OUT002]"


def test_decision_references_keep_paths_and_skip_bare_filenames_and_unresolved_uuid_shaped_strings():
    text = ("Commit d09bf3e1 on tree 15041b9f; session 2c9b1f42-1111-4222-8333-444455556666 (gone); edited "
            "`scripts/oc_view_sources.py` and README.md, wrote E:\\scratch\\out\\a.json and /mnt/c/tmp/run/log.txt:12; "
            "RESULT and SELECT are words; [ap:GONE99] was deleted.")
    references = V.decision_references([decision(1, "DEC001", "DECISION", text)], owned=set(), known=set(),
                                       base="/mnt/e/repo")
    assert [(ref["locator"], ref["kind"]) for ref in references] == [
        ("/mnt/e/repo/scripts/oc_view_sources.py", "path"), ("/mnt/e/scratch/out/a.json", "path"),
        ("/mnt/c/tmp/run/log.txt", "path"), ("[ap:GONE99]", "handle")]
    found = V._decision_candidates(text)
    assert ("d09bf3e1", "short") in found and ("[ap:RESULT]", "bare") in found  # candidates, skipped unresolved


# ---------------------------------------------------------------------------------------------- the whole index


def uid(number):
    return str(UUID(int=number))


def node(number, core, title, note="", *, parent=1, tags=()):
    return {"id": uid(number), "name": f"[ap:{core}] {title}" + "".join(" #" + tag for tag in tags),
            "parent_id": uid(parent) if parent is not None else None, "note": note,
            "created_at": NOW - 5000 + number, "modified_at": NOW - 1000, "completed": False}


def airlock_packet():
    interface = {"seed": {"skyview": {"handle": "[ap:SV0001]"}, "stage_configuration": {"handle": "[ap:SC0001]"}},
                 "sessions": [{"number": 1, "execution": {"backend": "claude", "id": "cc-11adeaf6-1280-4c40-98d3-dbcd756aa5db"},
                               "briefs": ["[ap:BR0001]"]}]}
    root_note = "```yaml\n" + yaml.safe_dump({"program_interface": interface}, sort_keys=False) + "```\n"
    rows = [node(1, "PR0001", "PROGRAM · Sample sandbox proof", root_note, parent=None),
            node(2, "SV0001", "🔭 SkyView · airlock", "Dan wants a working demonstration.", tags=["prog-skyview--expand"]),
            node(3, "BR0001", "Brief · RECON first", "The Brief."),
            node(4, "SC0001", "⚙️ StageConfiguration · airlock", AIRLOCK),
            node(5, "DC0001", "⚖️ DECISION · StageConfiguration ACCEPTED · on [ap:SC0001]",
                 "Seed verified; the RECON follows [ap:8ANYJC] and [ap:DDXU5A]; our SkyView [ap:SV0001]; the plan [ap:PL0001].",
                 tags=["prog-decision--expand"]),
            node(6, "DC0002", "⚖️ DECISION · three routes · on [ap:SK0001]",
                 "```yaml\nevidence: ['[ap:DDXU5A]', '[ap:FUQ5BQ]']\n```\nScratch at `/mnt/c/tmp/dbn-airlock/recon`; ruling [ap:DC0003].",
                 tags=["prog-decision--expand"]),
            node(7, "DC0003", "⚖️ DECISION · budget raised", "Dan ruled.", tags=["prog-decision--expand"]),
            node(8, "SK0001", "⚖️ DISPATCHED · RECON pre-pass", "The RECON's socket.")]
    return S.select_sources(rows, interface)


TITLES = {"YUQ0H5": "⚖️ CANONICAL — THE PRACTICAL BAR " + "x" * 250, "GDR001": "📋 Worker Clause · STANDING RULE",
          "XY27PH": "🚧 Worker Clause · NOTHING FOR DAN'S OWN GOOD", "PL0001": "💡 Sample plan",
          "RP0001": "⚡ QUICK · Leg 2 · The plan", "CA0001": "⚡ QUICK · Architecture checklist",
          "WP0001": "⚖️ RESULT · sample prototype", "PP0001": "📄 Sample configuration",
          "H7FOFB": "📦 Worker Clause · SEATS THROUGH THE PACKAGE MANAGER", "P4AH5X": "🗺️ Worker Clause · PROJECT MAP",
          "PXT001": "🧪 RUNNING THE SAMPLE TESTS", "TQPZKC": "🔓 Worker Clause · UNMETERED SEAT",
          "SA0001": "🚜 Forklift · Sample sandbox proof", "8ANYJC": "🔎 Worker Clause · RECON REPORT",
          "DDXU5A": "✅ CAST — the registered agent files", "FUQ5BQ": "🔱 Worker Clause · BEACON SLICE READS"}
SHORTS = {"a909ab00": "🗺️ SAMPLE project map", "5acedb00": "🧱 DATA BENCH", "4ed0ab00": "Source map: Sample Demo Repo"}


def short(core):
    return hashlib.sha256(core.encode()).hexdigest()[:8]


class IndexWF:
    """Answers the index's reads: ancestors (the Workflowy root, or an archive check), the batched render, read_note."""
    def __init__(self, archived=("8ANYJC",), unresolved=("SS0001",)):
        self.calls = []
        self.archived, self.unresolved = set(archived), set(unresolved)

    async def call(self, family, verb, params):
        self.calls.append((family, verb, json.loads(json.dumps(params))))
        if (family, verb) == ("node", "ancestors") and params.get("detail") == "full":
            return json.dumps({"success": True, "rows": [{"id": "b49affa1-3930-95e3-b2fe-ad9b881285e2"}, {"id": uid(1)}]})
        if (family, verb) == ("node", "ancestors"):
            core = next((core for core in TITLES if short(core) == params["node_handle"]), None)
            return ("⚠️⚠️⚠️ ARCHIVED NODE: NOT IN WORKFLOWY.\n" if core in self.archived else "") + "Key: ⚓ Dock\n# ⦿ Root"
        if (family, verb) == ("node", "resolve"):
            return {"success": True, "match_count": int(params["node_handle"] in SHORTS)}
        if (family, verb) == ("lightning_rod", "render_nodes"):
            assert params["root_handles"] == ["b49affa1-3930-95e3-b2fe-ad9b881285e2"] and params["include_archives"]
            lines, missing = ["# [b49affa1] 🗡️ Workflowy Root ▸16 · desc:9 · self:22B · tree:1MiB", ""], []
            for symbol in params["symbols"]:
                core = symbol[4:-1] if symbol.startswith("[ap:") else None
                if core in TITLES and core not in self.unresolved:
                    mark = "📦 " if core in self.archived else ""
                    lines += [f"## [{short(core)}] [ap:{core}] {mark}{TITLES[core]} #pct ▸0 · desc:0 · self:1KiB · tree:1KiB", ""]
                elif symbol in SHORTS:
                    lines += [f"### [{symbol}] {SHORTS[symbol]} #wfy-ns--fav ▸2 · desc:3 · self:1KiB · tree:9KiB", ""]
                else:
                    missing.append(symbol)
            if missing:
                lines += ["## ⚠️ Unresolved / ambiguous symbols", "", "### Unresolved (no match found)", ""]
                lines += [f"- `{symbol}`" for symbol in missing]
            return "\n".join(lines)
        raise AssertionError((family, verb, params))

    async def read_note(self, handle):
        raise AssertionError("the packet carries the StageConfiguration whole")


def index_members():
    return [member("cc-11adeaf6-1280-4c40-98d3-dbcd756aa5db", created=NOW - 100, title="[ap:PR0001]-001 · PROGRAM",
                   agent="conductor", kind="conductor", model={"providerID": "anthropic", "id": "claude-opus-5-5", "variant": "xhigh"},
                   claude={"phase": "done", "reasons": []}, row="CONDUCTOR"),
            member("ses_impl", created=NOW - 50, agent="quick-sol61-xhigh", row="IMPL.primary", socket="[ap:UOHDPH]", status="busy")]


def room_policies(answers):
    """A Room stand-in for Part A: ``Room.program(handle)`` & ``Room.program_kind(handle)`` answer from ``answers``."""
    class FakeRoom:
        store = SimpleNamespace(close=lambda: None)

        def program(self, handle, *, live=False):
            return {"ok": True, "data": answers.get(handle, {})}

        def program_kind(self, handle):
            row = answers.get(handle, {})
            return {"ok": True, "data": {"kind": row.get("kind")} if row.get("kind") else {}}

        def policy(self, handle):
            return {"ok": True, "data": answers.get(handle, {})}

    @contextlib.contextmanager
    def entered():
        with patch("engine.room.Room.open", classmethod(lambda cls: FakeRoom())):
            yield
    return entered()


AIRLOCK_POLICY = {"[ap:PR0001]": {"kind": "full", "stage_config_handle": "[ap:SC0001]"}}


def build(wf=None, packet=None, policies=None):
    wf = wf or IndexWF()
    with room_policies(policies or {}):
        return asyncio.run(V.other_sources(packet or airlock_packet(), wf=wf, members=index_members(),
                                           usage_db=None)), wf


def test_the_references_block_holds_part_a_and_the_curated_decisions_and_the_index_only_part_b():
    result, wf = build(policies=AIRLOCK_POLICY)
    text, block = result["text"], result["references"]["text"]
    assert text.startswith("### Other sources\n") and "\n#### B · The program's sessions\n" in text
    assert "#### A ·" not in text and "#### C" not in text and V.DECISIONS_HEAD not in text  # never listed twice
    assert block.startswith(V.REFERENCES_HEAD + "\n\n" + V.REFERENCES_INTRO + "\n\n")
    assert "\n#### A · What its StageConfiguration names · [ap:SC0001]\n" in block
    assert "\n" + V.DECISIONS_HEAD + "\n\n" + V.decisions_head_line() + "\n" in block
    assert block.count("- `cast`: the agent, model and level each role runs on") == 1
    assert "- [ap:SV0001] · in this program's records\n  - `standing_inputs`" in block
    assert "- [ap:GDR001] · 📋 Worker Clause · STANDING RULE\n  - `standing_worker_clauses` (roles: all · load: before)\n" \
           "  - `required_conductor_worker_clauses`: every sample program: the standing rule" in block
    assert f"- `{REPO}` · sample-sandbox-prototype · " in block
    assert "- [ap:SS0001] · title unavailable" in block
    # a live title that begins with 📦 keeps it; an archived one is marked and loses the archive's own 📦
    assert "- [ap:H7FOFB] · 📦 Worker Clause · SEATS THROUGH THE PACKAGE MANAGER" in block
    assert '- DECISION [ap:DC0001] "' in block and "→ [ap:8ANYJC], [ap:DDXU5A]\n" in block
    assert "→ [ap:FUQ5BQ], `/mnt/c/tmp/dbn-airlock/recon`" in block
    assert "- cc-11adeaf6-1280-4c40-98d3-dbcd756aa5db · CONDUCTOR · claude-opus-5-5#xhigh · live idle · -001" in text
    assert "- ses_impl · IMPL.primary · quick-sol61-xhigh · live busy · socket [ap:UOHDPH]" in text
    measure = result["measure"]
    assert measure["characters"] == len(text) and measure["estimatedTokens"] == -(-len(text) * 10 // 22)
    assert measure["items"] == {"B": 2} and set(measure["parts"]) == {"B"}
    assert result["references"]["measure"]["items"] == {"A": 21, "decisions": 2, "references": 4}
    assert result["references"]["measure"]["characters"] == len(block)
    assert {row["part"] for row in result["entries"]} == {"A", "B", "C"}
    assert all(set(row) == {"part", "kind", "locator", "title", "fields", "owned", "archived", "exists", "decision"}
               for row in result["entries"])
    # one batched render (plus the root and one archive check per 📦 title); nothing re-reads the StageConfiguration
    verbs = [(family, verb) for family, verb, _ in wf.calls]
    assert verbs.count(("lightning_rod", "render_nodes")) == 1 and verbs.count(("node", "ancestors")) == 3


def test_the_standing_gatherer_s_references_block_is_the_tool_mode_block_byte_for_byte():
    tool, _ = build(policies=AIRLOCK_POLICY)
    with room_policies(AIRLOCK_POLICY):
        alone = asyncio.run(V.references(airlock_packet(), wf=IndexWF(), packet_path="/x/deterministic-packet.txt"))
    assert alone["text"].replace("the packet file, /x/deterministic-packet.txt", "the packet file") == \
        tool["references"]["text"]
    assert alone["entries"] == tool["references"]["entries"] and alone["decisions"] == tool["references"]["decisions"]


def test_part_c_names_only_outside_references_first_decision_first_with_paths():
    result, _ = build()
    part_c = [row for row in result["entries"] if row["part"] == "C"]
    assert [(row["locator"], row["decision"]["handle"]) for row in part_c] == [
        ("[ap:8ANYJC]", "[ap:DC0001]"), ("[ap:DDXU5A]", "[ap:DC0001]"), ("[ap:FUQ5BQ]", "[ap:DC0002]"),
        ("/mnt/c/tmp/dbn-airlock/recon", "[ap:DC0002]")]
    # owned (the SkyView, the DECISION [ap:DC0003], the RECON socket, the StageConfiguration) and Part A's
    # ([ap:PL0001]) are not repeated


def test_the_index_is_byte_identical_for_the_same_inputs_and_titles_are_cropped_at_180():
    first, _ = build(policies=AIRLOCK_POLICY)
    second, _ = build(policies=AIRLOCK_POLICY)
    assert first["text"] == second["text"] and first["entries"] == second["entries"]
    bar = next(row for row in first["entries"] if row["locator"] == "[ap:YUQ0H5]")
    assert len(bar["title"]) == 180 and bar["title"].endswith("…")
    assert all(len(row["title"]) <= 180 for row in first["entries"] if row["title"])
    long = "⚖️ DECISION · " + "y" * 300
    assert len(V._crop(long)) == 180


def test_a_failed_title_read_leaves_handles_and_a_note_never_an_exception():
    class Broken(IndexWF):
        async def call(self, family, verb, params):
            if family == "lightning_rod":
                return json.dumps({"success": False, "error": {"message": "daemon restarting"}})
            return await super().call(family, verb, params)
    result, _ = build(Broken(), policies=AIRLOCK_POLICY)
    assert "- [ap:GDR001] · title unavailable" in result["references"]["text"]
    assert result["references"]["text"].rstrip().endswith("render_nodes failed (RuntimeError: daemon restarting).")


def commit_repo(tmp_path):
    """One fresh Git repository with one commit: (the repository, its full commit hash)."""
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()
    git("init", "-q")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "test")
    (repo / "one.txt").write_text("one\n")
    git("add", "one.txt")
    git("commit", "-q", "-m", "one")
    return repo, git("rev-parse", "HEAD")


def absent_token(repo, *candidates):
    """The first 8-hex candidate this repository's object database does not resolve (a non-object token)."""
    for token in candidates:
        if subprocess.run(["git", "-C", str(repo), "cat-file", "-e", token], capture_output=True).returncode:
            return token
    raise AssertionError("every candidate names a Git object")


def test_render_symbols_drop_non_nodes_but_keep_a_known_handle_even_when_it_collides(tmp_path):
    _repo, commit = commit_repo(tmp_path)
    short = commit[:8]
    symbols = [short, "034b939d", "a909ab00", "[ap:ABC123]"]
    # A known node survives its collision with a commit; non-Git hex noise is filtered too.
    assert asyncio.run(V._render_symbols(IndexWF(), symbols, {short.lower()})) == [short, "a909ab00", "[ap:ABC123]"]
    assert asyncio.run(V._render_symbols(IndexWF(), symbols, set())) == ["a909ab00", "[ap:ABC123]"]


def test_a_real_node_unknown_to_the_packet_survives_a_git_collision(tmp_path, monkeypatch):
    repo, commit = commit_repo(tmp_path)
    token = commit[:8]
    monkeypatch.setitem(SHORTS, token, "A real outside node")
    assert asyncio.run(V._render_symbols(IndexWF(), [token], set())) == [token]


def test_a_failed_collision_check_keeps_the_handle(tmp_path):
    repo, commit = commit_repo(tmp_path)
    token = commit[:8]

    class Unavailable:
        async def call(self, *_args):
            raise RuntimeError("Daemon unavailable")

    assert asyncio.run(V._render_symbols(Unavailable(), [token], set())) == [token]


def test_an_ambiguous_real_node_prefix_survives():
    class Ambiguous:
        async def call(self, *_args):
            return {"success": True, "match_count": 2, "candidates": [{"uuid": "one"}, {"uuid": "two"}]}

    assert asyncio.run(V._render_symbols(Ambiguous(), ["deadbeef"], set())) == ["deadbeef"]


def test_a_decision_s_commit_hash_never_reaches_the_render_batch_and_a_real_short_handle_does(tmp_path, monkeypatch):
    repo, commit = commit_repo(tmp_path)
    tree = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD^{tree}"], check=True,
                          capture_output=True, text=True).stdout.strip()
    handle = absent_token(repo, "b00b1dea", "cafef00d", "f005ba11", "deadc0de")
    monkeypatch.setitem(SHORTS, handle, "📄 an outside node")  # the render resolves it, as a live 8-hex handle
    packet = airlock_packet()
    packet["items"].append({"id": "dec-commit", "handle": "[ap:DEC900]", "class": "decision", "section": "history",
                            "title": "⚖️ DECISION · commit evidence",
                            "text": f"Commit {commit[:8]} on tree {tree[:8]}; the node {handle} is the reference."})
    result, wf = build(packet=packet)
    batches = [params["symbols"] for family, verb, params in wf.calls
               if (family, verb) == ("lightning_rod", "render_nodes")]
    assert batches and all(commit[:8] not in batch and tree[:8] not in batch for batch in batches)
    assert any(handle in batch for batch in batches)
    block = result["references"]["text"]
    assert commit[:8] not in block and tree[:8] not in block and f"→ {handle}" in block


def test_parse_render_matches_ap_handles_hex_segments_and_full_uuids_and_skips_unresolved():
    text = ("⚠️⚠️⚠️ ARCHIVED NODE: NOT IN WORKFLOWY.\n# [b49affa1] 🗡️ Workflowy Root ▸16 · desc:9 · self:22B · tree:1MiB\n"
            "## [289782c6] 🛰️ Project Maps #wfy-ns--fav ▸6 · desc:69 · self:2.2KiB · tree:141.4KiB\n"
            "### [a909ab00] [ap:PXM001] 🗺️ SAMPLE project map #wfy-ns--fav ▸10 · desc:30 · self:11.9KiB · tree:53.1KiB\n"
            "#### [9d5be018] [ap:MII8BC] 📦 🔧 PROGRAM · earlier record #wfy-ns--local ▸12 · desc:68 · self:642B · tree:959.9KiB\n"
            "# [4ed0ab00] Source map: Sample Demo Repo\n\n**E:\\__repos\\samplemealplan**\n\n"
            "## ⚠️ Unresolved / ambiguous symbols\n\n### Unresolved (no match found)\n\n- `[ap:ZZZZZ9]`\n- `deadbeef`\n")
    found = V.parse_render(text, ["[ap:PXM001]", "a909ab00", "9d5be018-a2bc-4471-b6d4-aa7e02475a7f", "4ed0ab00",
                                  "[ap:ZZZZZ9]", "deadbeef"])
    assert found["[ap:PXM001]"]["title"] == "🗺️ SAMPLE project map" and found["a909ab00"]["short"] == "a909ab00"
    assert found["9d5be018-a2bc-4471-b6d4-aa7e02475a7f"]["marked"] is True
    assert found["4ed0ab00"]["title"] == "Source map: Sample Demo Repo"
    assert "[ap:ZZZZZ9]" not in found and "deadbeef" not in found


def test_a_quick_program_index_takes_part_a_from_its_policy_block():
    rows = [{"id": uid(1), "name": "[ap:PROG01] ⚡ QUICK PROGRAM · job", "parent_id": None, "note": POLICY,
             "created_at": NOW, "modified_at": NOW, "completed": False}]
    packet = S.select_sources(rows, {})

    class Quiet(IndexWF):
        async def call(self, family, verb, params):
            if family == "lightning_rod":
                return "# [b49affa1] 🗡️ Workflowy Root\n\n## ⚠️ Unresolved / ambiguous symbols\n\n" + "\n".join(
                    f"- `{symbol}`" for symbol in params["symbols"])
            return await super().call(family, verb, params)
    with room_policies({"[ap:PROG01]": {"kind": "quick"}}):
        result = asyncio.run(V.other_sources(packet, wf=Quiet(), members=[], usage_db=None))
    block = result["references"]["text"]
    assert "#### A · What its root note's `policy:` block names (this quick program's StageConfiguration)" in block
    assert "- `route`:\n  - fresh" in block and "- `job`: the job" in block
    assert "- No sessions are known for this program." in result["text"]


def test_walk_keeps_a_slice_group_name_and_a_tags_root_parcel_as_written():
    note = ("```yaml\nstage_configuration:\n  standing_estates:\n    - group: CARTOGRAPHER DOCS\n      note: the docs\n"
            "    - tags: [opc-boom, opc-basic]\n      root: 25a49a99\n      read: headings\n"
            "    - dock: '[ap:DOCK01]'\n```\n")
    parsed = V.stage_entries(note)
    rows = [(entry["kind"], entry["locator"]) for entry in parsed["entries"]]
    assert rows == [("group", "CARTOGRAPHER DOCS"), ("parcel", '{"tags": ["opc-boom", "opc-basic"], "root": "25a49a99"}'),
                    ("handle", "[ap:DOCK01]")]  # the parcel's root is not a second entry
    assert parsed["entries"][1]["qualifiers"] == {"read": "headings"} and parsed["entries"][0]["note"] == "the docs"
    group = {"kind": "group", "locator": "CARTOGRAPHER DOCS"}
    parcel = {"kind": "parcel", "locator": rows[1][1]}
    assert V._item_text(group) == "slice group `CARTOGRAPHER DOCS`"
    assert V._item_text(parcel) == 'parcel `{"tags": ["opc-boom", "opc-basic"], "root": "25a49a99"}`'


def test_curated_decisions_keep_only_references_the_packet_neither_carries_nor_names():
    ids = {n: f"{n}{n}{n}{n}{n}{n}{n}{n}-0000-4000-8000-00000000000{n}" for n in (1, 2, 3, 9)}
    items = [{"id": ids[1], "handle": "[ap:PROG01]", "title": "Program", "class": "program", "section": "overlays",
              "text": "Named elsewhere: [ap:NAMED1]."},
             {"id": ids[2], "handle": "[ap:DEC001]", "title": "⚖️ DECISION · one", "class": "decision",
              "section": "history", "text": "Uses [ap:NAMED1], [ap:NEW001], [ap:PROG01], [ap:OMIT01] and `/mnt/e/x/y.py`."},
             {"id": ids[3], "handle": "[ap:DEC002]", "title": "⚖️ DECISION · two", "class": "decision",
              "section": "history", "text": "Again [ap:NEW001]; and [ap:LISTED]."}]
    owned = {"[ap:PROG01]": ids[1], "[ap:DEC001]": ids[2], "[ap:DEC002]": ids[3], "[ap:OMIT01]": ids[9]}

    def identify(locator):
        return "path:" + locator if "/" in locator else "node:" + owned[locator] if locator in owned else None

    def forms(identity):
        if isinstance(identity, tuple):
            return {identity[1]}
        kind, _, value = identity.partition(":")
        if kind == "node":
            return {value, value[:8]} | {handle for handle, uuid in owned.items() if uuid == value}
        return {value}

    entries = V.curated_decisions({"items": items}, identify=identify, forms=forms, known={"[ap:LISTED]"})
    assert [(entry["decision"]["handle"], [ref["locator"] for ref in entry["references"]]) for entry in entries] == [
        ("[ap:DEC001]", ["[ap:NEW001]", "[ap:OMIT01]", "/mnt/e/x/y.py"])]  # rendered, named, listed and repeats gone
    text = V._decisions_text(entries, "/p/deterministic-packet.txt", 2)
    assert '- DECISION [ap:DEC001] "⚖️ DECISION · one" → [ap:NEW001], [ap:OMIT01], `/mnt/e/x/y.py`' in text
    assert "with `rg -n` in the packet file, /p/deterministic-packet.txt." in text


def test_parse_render_prefers_structured_payload_before_markdown_heading():
    structured = {"nodes": [{"id": "a909ab00-0000-4000-8000-000000000001", "ap_id": "[ap:PXM001]", "title": "Map"}],
                  "unresolved": ["[ap:ZZZZZ9]"], "ambiguous": ["deadbeef"]}
    found = V.parse_render(structured, ["[ap:PXM001]", "[ap:ZZZZZ9]", "deadbeef"])
    assert list(found) == ["[ap:PXM001]"]
    assert found["[ap:PXM001]"]["title"] == "Map"
    assert V.parse_render(json.dumps(structured), ["[ap:PXM001]", "[ap:ZZZZZ9]", "deadbeef"]) == found
@pytest.mark.parametrize("phase", ["attention", "done"])
def test_lg19_terminal_work_does_not_fall_through_to_live_busy(phase):
    assert V._liveness({"id": "ses_attention1", "status": phase}) == "live idle"
    answer = V.session_lines([{"id": "ses_attention1", "status": phase}], [])
    assert answer["rows"][0]["fields"][0]["qualifiers"]["liveness"] == "live idle"
    assert all("live busy" not in line for line in answer["lines"])

