#!/usr/bin/env python3
"""oc_launch.py — seat a Conductor session end to end: registry reserve → fixed ignition → bind.

    oc.sh launch "[ap:PROG]" (--seeded | --resume) --model providerID/modelID [--variant high]
                                [--brief "[ap:X]" ...] --authority "[ap:Y]" [--human-present] [--name 'short name']
                                [--force] [--dry-run]

The four manual steps of fixed shape ([ap:O2QNOF] §6 · [ap:8Z49BK]):
  1. read the program root note LIVE. ONE-WRITER RULE ([ap:9R7T6U]): a row with opencode_session_id null AND
     state registered is a RESERVATION (a legacy row with an unknown id is `stopped`, never a reservation) — if the
     newest row is one (hand-reserved at seeding) it is ADOPTED (same number, no new row; its
     briefs/authority/entry_action must agree with the flags); otherwise NNN = max(number)+1 (001 when empty).
     Two reservations, or a reservation that is not the newest → OUT OF SYNC, refuse. The registry is the ONE ground truth
     sanity-glance the OpenCode session list: a top-level title already carrying `[ap:PROG]-NNN` → stop, out of sync
     refuse while a registry row's session is still busy (no second active conductor) — --force overrides
  2. write the reserved row (canonical [ap:O2QNOF] §6 keys, sid null, state registered) via node.edit; read it back — skipped when adopting
  3. compose the FIXED ignition sentence (never varied; the orientation lives in the global system prompt since Manager-Session-069):
       You are the CONDUCTOR. Read [ap:QE4RXD] and follow it. {Seeded program at|Resuming from} [ap:PROG].
       Registry session number NNN. human_present: false. Brief: [ap:X].
     A QUICK PROGRAM root (its `policy:` says `profile: quick`) gets the quick ignition instead, automatically:
       You are the CONDUCTOR. Read [ap:XUWU84] and follow it. {Quick program at|Resuming quick program at} [ap:ROOT];
       its job is [ap:JOB]. Read all three in full, in one parallel batch. Registry session number NNN. human_present: false.
  4. POST /api/session {title, agent: conductor, model} → GET verify the title, the agent AND the model (PATCH the title
     once if it differs, re-verify;
     no verify → no ignition) → prompt the ignition → confirm it by its msg_ id → bind the sid into the row with a
     dated comment
  Prints a LAUNCHED block ready to paste into the Manager's LAUNCHED AP.
  --dry-run prints every one of those (row YAML, note edit, title, ignition, model) and writes NOTHING.

A session created without a model runs on the server's default (the config's `model`, else the first text model in
the catalog): its agent does not supply one. So --model is required, always, and the readback must show it.
The session runs as the `conductor` agent (agents/agent/conductor.md, Manager-Session-149): its body replaces
OpenCode's built-in coding prompt, and ~/AGENTS.md follows it as for every worker.
An uncertain create or send is inspected and reported, never blindly retried ([ap:O2QNOF] §6).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys

from oc_common import (
    IGNITION_ROOT,
    QUICK_PAGE,
    Workflowy,
    ap_core,
    confirm_prompt,
    note_json,
    oc_create_session,
    oc_prompt,
    oc_request,
    oc_sessions,
    oc_status,
    oc_update_session,
    parse_model,
    program_short_name,
    quick_policy,
    registry_from_note,
    sessions_by_id,
    today,
)

RULE = "=" * 96
THIN = "-" * 96
CONDUCTOR_AGENT = "conductor"   # agents/agent/conductor.md: its body replaces OpenCode's coding prompt (Manager-Session-149)


# ----------------------------------------------------------------------------- registry row composition


def _sessions_block(root_note: str) -> tuple[str, str, str]:
    """Locate the `sessions:` list inside the program_interface YAML fence.
    → (text_to_replace, row_indent, existing_rows_text). `text_to_replace` is the exact substring of the note
    that spans from the `sessions:` line to the end of its list (or the bare `sessions: []` line)."""
    fences = list(re.finditer(r"```(?:yaml|yml)?\s*\n(.*?)```", root_note, flags=re.S))
    fence = next((f for f in fences if re.search(r"^\s*program_interface\s*:", f.group(1), flags=re.M)), None)
    if not fence:
        raise SystemExit("root note has no ```yaml fence containing `program_interface:` — not a seeded program root")
    block = fence.group(1)
    m = re.search(r"^([ \t]*)sessions\s*:[ \t]*(.*)$", block, flags=re.M)
    if not m:
        raise SystemExit("program_interface block has no `sessions:` key")
    base_indent = m.group(1)
    inline = m.group(2).split("#", 1)[0].strip()
    lines = block[m.start():].splitlines(keepends=True)
    head = lines[0]
    body: list[str] = []
    for ln in lines[1:]:
        if ln.strip() == "":
            body.append(ln)
            continue
        indent = len(ln) - len(ln.lstrip(" \t"))
        if indent <= len(base_indent):
            break
        body.append(ln)
    while body and body[-1].strip() == "":
        body.pop()
    existing = "".join(body)
    if inline in ("[]", "null", "~") or not existing.strip():
        row_indent = base_indent + "  "
        return head.rstrip("\n"), row_indent, ""
    first_row = next((ln for ln in body if ln.lstrip().startswith("- ")), None)
    row_indent = (first_row[: len(first_row) - len(first_row.lstrip(" \t"))]) if first_row else base_indent + "  "
    return (head + existing).rstrip("\n"), row_indent, existing


# @beacon[
#   id=auto-beacon@compose_row-x9r0,
#   role=compose_row,
#   slice_labels=opc-basic,
#   kind=ast,
# ]
def compose_row(n: int, entry_action: str, human_present: bool, authority: str, briefs: list[str], indent: str) -> str:
    """The canonical [ap:O2QNOF] §6 row: number · opencode_session_id · entry_action · human_present · authority · state · report · briefs."""
    inner = indent + "  "
    briefs_yaml = "[" + ", ".join(json.dumps(b) for b in briefs) + "]"
    return (
        f"{indent}- number: {n}\n"
        f"{inner}opencode_session_id: null   # reserved by oc_launch.py {today()}; bound after the title is verified\n"
        f"{inner}entry_action: {entry_action}\n"
        f"{inner}human_present: {'true' if human_present else 'false'}\n"
        f"{inner}authority: {json.dumps(authority)}\n"
        f"{inner}state: registered\n"
        f"{inner}report: null\n"
        f"{inner}briefs: {briefs_yaml}\n"
    )


# @beacon[
#   id=auto-beacon@compose_ignition-ecq3,
#   role=compose_ignition,
#   slice_labels=opc-basic,
#   kind=ast,
# ]
def compose_ignition(program: str, resume: bool, n: int, human_present: bool, briefs: list[str]) -> str:
    verb = "Resuming from" if resume else "Seeded program at"
    s = (f"You are the CONDUCTOR. Read {IGNITION_ROOT} and follow it. "
         f"{verb} {program}. Registry session number {n:03d}. human_present: {'true' if human_present else 'false'}.")
    if len(briefs) == 1:
        s += f" Brief: {briefs[0]}."
    elif briefs:
        s += " Briefs: " + ", ".join(briefs) + "."
    return s


# @beacon[
#   id=oc-launch@compose_quick_ignition,
#   role=compose_quick_ignition,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The ignition for a QUICK PROGRAM root (policy.profile quick): names QUICK PROGRAM [ap:XUWU84] instead of INIT, the root AND the job, so the Conductor reads all three in one parallel batch.,
# ]
def compose_quick_ignition(program: str, job: str | None, resume: bool, n: int, human_present: bool) -> str:
    """A quick program's Conductor follows QUICK PROGRAM, not INIT. The ignition names the page, the root and the job,
    so the Conductor's whole load is one parallel batch of three reads."""
    verb = "Resuming quick program at" if resume else "Quick program at"
    job_part = (f"; its job is {job}. Read all three in full, in one parallel batch" if job else "")
    return (f"You are the CONDUCTOR. Read {QUICK_PAGE} and follow it. {verb} {program}{job_part}. "
            f"Registry session number {n:03d}. human_present: {'true' if human_present else 'false'}.")


# ----------------------------------------------------------------------------- main


# @beacon[
#   id=auto-beacon@run-jt7f,
#   role=run,
#   slice_labels=opc-basic,
#   kind=ast,
# ]
async def run(args: argparse.Namespace) -> int:
    program = args.program
    core = ap_core(program)
    if not core:
        raise SystemExit(f"program handle must carry an AP-ID like [ap:XXXXXX] (got '{program}')")
    if args.self_resume:
        args.resume = True  # a self-resume is always a resume
    if not (args.seeded or args.resume):
        raise SystemExit("one of --seeded | --resume | --self-resume is required")
    if not args.self_resume and not args.authority:
        raise SystemExit("--authority is required (omit it only with --self-resume, which inherits the predecessor row's)")
    if not args.self_resume and not args.model:
        raise SystemExit("--model is required (omit it only with --self-resume, which reuses the predecessor's recorded model)")
    briefs: list[str] = args.brief or []
    entry_action = "resume" if args.resume else "seeded"

    # ---- OpenCode reachable first: a launch that cannot create must not reserve a row
    try:
        sessions = oc_sessions()
    except Exception as e:  # noqa: BLE001
        raise SystemExit(f"OpenCode unavailable: {e}")
    by_id = sessions_by_id(sessions)
    status_ok, status = oc_status()

    # ---- 1. read the root LIVE; NNN = max+1
    async with Workflowy() as wf:
        root_name, root_note = await wf.read_note(program)
        iface, rows = registry_from_note(root_note)
        if iface is None:
            raise SystemExit(f"{program}: root note has no program_interface block — not a seeded program root")
        # A QUICK PROGRAM root ([ap:XUWU84]) gets the quick ignition whenever this script launches it: first session,
        # resume or self-resume alike. --quick only asserts that the root is one.
        qp = quick_policy(root_note)
        if args.quick and not qp:
            raise SystemExit(f"--quick: {program}'s root note has no `policy:` block with `profile: quick` — not a quick program")
        quick_job = (str(qp[0].get("job") or "").strip() or None) if qp else None
        numbers = [int(r.get("number") or 0) for r in rows]
        # ---- SELF-RESUME ([ap:O3EZZY], Manager-Session-031): the caller IS the running conductor of this program,
        # seating its own successor at the context threshold. "Me" = the newest row with a bound session id (one
        # active conductor per program, so the newest bound row is the caller by construction). My own session is
        # allowed to be busy (I am running this command inside my turn); any OTHER busy row still refuses. Authority,
        # briefs and model default to my row's when omitted; my row is marked stopped/handed-off after the bind.
        me: dict | None = None
        if args.self_resume:
            bound = [r for r in rows if r.get("opencode_session_id") not in (None, "", "null")]
            if not bound:
                raise SystemExit("--self-resume: no registry row has a bound session id — there is no predecessor to resume from")
            me = max(bound, key=lambda r: int(r.get("number") or 0))
            if not args.authority:
                args.authority = (me.get("authority") or "").strip() or None
                if not args.authority:
                    raise SystemExit("--self-resume: predecessor row carries no authority — pass --authority")
            if not briefs:
                mb = me.get("briefs")
                briefs = [mb] if isinstance(mb, str) and mb else [b for b in (mb or []) if b]
            if not args.model:
                sid_line = ""
                mm = re.search(rf"- number: {int(me.get('number') or 0)}\n[ \t]*opencode_session_id:[^\n]*", root_note)
                sid_line = mm.group(0) if mm else ""
                m2 = re.search(r"model (\S+/\S+?)(?: variant (\S+))?(?:\s|$)", sid_line)
                if not m2:
                    raise SystemExit("--self-resume: could not read the predecessor's model from its registry row comment — pass --model (and --variant)")
                args.model = m2.group(1)
                if not args.variant and m2.group(2):
                    args.variant = m2.group(2)
            if args.target is None:   # a target set for the predecessor travels to its successor
                c_me, s_me = oc_request("GET", f"/api/session/{me.get('opencode_session_id')}")
                t_me = ((s_me or {}).get("metadata") or {}).get("context_target") if c_me == 200 and isinstance(s_me, dict) else None
                try:
                    args.target = float(t_me) if t_me not in (None, "") else None
                except (TypeError, ValueError):
                    args.target = None
        if args.target is not None and not 0 < args.target <= 1:
            raise SystemExit(f"❌ --target {args.target}: a fraction of the window, above 0 and at most 1 (e.g. 0.40)")
        provider, model_id = parse_model(args.model)
        if not args.variant:
            print("⚠️  no --variant: this conductor gets NO thinking level, so the provider's default applies (a silent "
                  "choice, like a default model). Name one (low|medium|high|xhigh|max) unless that is obviously fine.")
        # ---- ONE-WRITER RULE ([ap:9R7T6U], Manager-Session-031): a row with opencode_session_id null AND
        # state `registered` is a RESERVATION, not a session. (A legacy row whose session ID is simply unknown is
        # `stopped` — registered from evidence, never a reservation.) If the Manager (or a human) hand-reserved the
        # next row at seeding, this command ADOPTS it — same number, no second row — instead of silently allocating
        # max+1 past it. Two reservations, or a reservation that is not the newest row, is OUT OF SYNC → refuse loudly.
        unbound = [r for r in rows
                   if r.get("opencode_session_id") in (None, "", "null")
                   and (str(r.get("state") or "registered").strip().lower() == "registered")]
        adopt: dict | None = None
        if len(unbound) > 1:
            for r in unbound:
                print(f"❌ registry row -{int(r.get('number') or 0):03d} is a reservation (opencode_session_id: null, state: registered)")
            raise SystemExit("more than one reservation — the registry is OUT OF SYNC; settle it by hand; nothing written")
        if unbound:
            r = unbound[0]
            rn = int(r.get("number") or 0)
            if rn != max(numbers):
                raise SystemExit(f"row -{rn:03d} is a reservation but is not the newest row (max is {max(numbers):03d}) — "
                                 "the registry is OUT OF SYNC; settle it by hand; nothing written")
            row_action = (r.get("entry_action") or "").strip()
            if row_action and row_action != entry_action:
                raise SystemExit(f"row -{rn:03d} was reserved as entry_action: {row_action}, but you asked for --{entry_action} — "
                                 "fix the row or the flag; nothing written")
            row_briefs = r.get("briefs")
            if isinstance(row_briefs, str):
                row_briefs = [row_briefs]
            row_briefs = [b for b in (row_briefs or []) if b]
            if briefs and row_briefs and sorted(briefs) != sorted(row_briefs):
                raise SystemExit(f"row -{rn:03d} names briefs {row_briefs} but --brief gave {briefs} — they must agree; nothing written")
            if not briefs:
                briefs = row_briefs
            row_auth = (r.get("authority") or "").strip()
            if row_auth and row_auth != args.authority:
                raise SystemExit(f"row -{rn:03d} carries authority {row_auth!r} but --authority gave {args.authority!r} — they must agree; nothing written")
            adopt = r
            n = rn
        else:
            n = (max(numbers) + 1) if numbers else 1
        title_prefix = f"[ap:{core}]-{n:03d}"
        short = args.name or program_short_name(root_name, program)
        title = f"{title_prefix} · {short}"

        clash = [s for s in sessions if not s.get("parentID") and (s.get("title") or "").startswith(title_prefix)]
        if clash:
            for s in clash:
                print(f"❌ a top-level OpenCode session already carries {title_prefix}: {s['id']}  '{s.get('title')}'")
            raise SystemExit("registry and server are OUT OF SYNC — settle it with Dan before launching; nothing written")
        busy_rows = [r for r in rows if r.get("opencode_session_id") in by_id
                     and status_ok and status.get(r["opencode_session_id"], "idle") != "idle"
                     and not (me is not None and r.get("opencode_session_id") == me.get("opencode_session_id"))]
        if busy_rows and not args.force:
            for r in busy_rows:
                print(f"❌ registry row -{int(r.get('number') or 0):03d} session {r['opencode_session_id']} is still BUSY")
            raise SystemExit("no second active conductor while the first may still be running ([ap:O2QNOF] §6) — "
                             "wait, or pass --force if you have confirmed it stopped; nothing written")

        to_replace, row_indent, existing = _sessions_block(root_note)
        if adopt is None:
            new_row = compose_row(n, entry_action, args.human_present, args.authority, briefs, row_indent)
            if not existing:
                # `sessions: []` (or bare/null) → the key line loses its inline value and gains the first row
                head_line = re.sub(r"(sessions\s*:).*$", r"\1", to_replace.splitlines()[0])
                replacement = head_line + "\n" + new_row.rstrip("\n")
            else:
                replacement = to_replace + "\n" + new_row.rstrip("\n")
            if root_note.count(to_replace) != 1:
                raise SystemExit("the `sessions:` block could not be located uniquely in the root note — edit the row by hand")
        else:
            new_row = ""
            replacement = to_replace

        if qp:
            if briefs:
                print(f"⚠️  a quick program's Conductor follows {QUICK_PAGE} and reads no brief: --brief {briefs} is not sent")
            ignition = compose_quick_ignition(program, quick_job, args.resume, n, args.human_present)
        else:
            ignition = compose_ignition(program, args.resume, n, args.human_present, briefs)
        model_ref: dict = {"providerID": provider, "id": model_id}
        if args.variant:
            model_ref["variant"] = args.variant
        create_body: dict = {"title": title, "agent": CONDUCTOR_AGENT, "model": model_ref}

        print(RULE)
        print(f"LAUNCH · {title}")
        print(f"  program: {program}  ({short})   entry_action={entry_action}   registry rows so far: {len(rows)} → "
              + (f"ADOPTING reserved row -{n:03d} (unbound; hand-reserved at seeding)" if adopt else f"new number {n:03d}"))
        print(f"  agent: {CONDUCTOR_AGENT}   model: {provider}/{model_id}" + (f"  variant={args.variant}" if args.variant else "") + f"   human_present={'true' if args.human_present else 'false'}")
        if me is not None:
            print(f"  SELF-RESUME: predecessor row -{int(me.get('number') or 0):03d} ({me.get('opencode_session_id')}) is the caller; it will be marked stopped · handed off after the bind")
        if qp:
            print(f"  authority: {args.authority}   QUICK PROGRAM: the Conductor follows {QUICK_PAGE}; job {quick_job or '(not named in policy.job)'}")
        else:
            print(f"  authority: {args.authority}   briefs: {briefs if briefs else '[] (⚠️ none — the conductor will read no brief)'}")
        print(THIN)
        if adopt is None:
            print("registry row to reserve (node.edit on the root note):")
            print(new_row.rstrip("\n"))
        else:
            print(f"registry row -{n:03d} already reserved — no new row is written; the sid will be bound into it after the title is verified")
        print(THIN)
        print("ignition (fixed sentence" + (", quick program" if qp else "") + "):")
        print(f"  {ignition}")
        print(THIN)
        print(f"title: {title!r}   POST /api/session body: {json.dumps(create_body)}")
        anchor_lines = to_replace.splitlines()
        if adopt is None:
            print(f"note edit: append after the {len(anchor_lines)}-line `sessions:` block ending "
                  f"{anchor_lines[-1].strip()!r} (unique in the root note: {'yes' if root_note.count(to_replace) == 1 else 'NO'})")
        print(THIN)
        if args.dry_run:
            print("DRY RUN — nothing written to Workflowy, no session created, nothing sent.")
            print(RULE)
            return 0

        # ---- 2. reserve the row (or adopt the existing reservation)
        if adopt is None:
            reply = await wf.call("node", "edit", {"node_handle": program, "note_search": to_replace, "note_replace": replacement})
            j = note_json(reply)
            if j and j.get("success") is False:
                raise SystemExit(f"❌ reserving the registry row failed: {json.dumps(j.get('error'))[:400]}")
        _, note_after = await wf.read_note(program)
        _, rows_after = registry_from_note(note_after)
        mine = next((r for r in rows_after if int(r.get("number") or 0) == n), None)
        if not mine:
            raise SystemExit(f"❌ row {n} not found on readback — inspect the root note before retrying; no session created")
        if mine.get("opencode_session_id") not in (None, "", "null"):
            raise SystemExit(f"❌ row -{n:03d} is already bound to {mine.get('opencode_session_id')} — someone else wrote it; no session created")
        print(f"✅ registry row -{n:03d} {'adopted' if adopt else 'reserved'} (readback ok: state={mine.get('state')}, sid={mine.get('opencode_session_id')})")

        # ---- 3. create → verify title and model
        code, created = oc_create_session(title=title, agent=CONDUCTOR_AGENT, model=model_ref,
                                          metadata={"context_target": args.target} if args.target is not None else None)
        if code != 200 or not isinstance(created, dict) or not created.get("id"):
            print(f"❌ POST /api/session → {code}: {str(created)[:300]}")
            print(f"   row -{n:03d} stays reserved with sid null — reconcile by hand (do not re-run blindly)")
            return 1
        sid = created["id"]
        print(f"CREATED {sid}  title: {created.get('title')!r}")

        def readback() -> tuple[bool, bool, dict]:
            c, g = oc_request("GET", f"/api/session/{sid}")
            g = g if (c == 200 and isinstance(g, dict) and g.get("id") == sid) else {}
            m = g.get("model") or {}
            level = None if m.get("variant") in (None, "", "default") else m.get("variant")   # no level named → "default"
            model_ok = (m.get("providerID") == provider and m.get("id") == model_id
                        and level == (args.variant or None) and g.get("agent") == CONDUCTOR_AGENT)
            return g.get("title") == title, model_ok, g

        title_ok, model_ok, got = readback()
        if not title_ok and got:
            print(f"VERIFY: title={got.get('title')!r} ≠ intended → PATCH once")
            code, _p = oc_update_session(sid, title=title)
            print(f"PATCH → {code}")
            title_ok, model_ok, got = readback()
        if not (title_ok and model_ok):
            print(f"❌ NOT VERIFIED for {sid} (title {'ok' if title_ok else 'WRONG'}, agent {got.get('agent')!r}, model {got.get('model')!r}) — not "
                  f"igniting. Row -{n:03d} reserved with sid null; the session exists, unignited.")
            return 2
        print(f"✅ VERIFY title ok: {title!r} · agent ok: {CONDUCTOR_AGENT} · model ok: {provider}/{model_id}" + (f"#{args.variant}" if args.variant else ""))

        # ---- 4. ignite → confirm → bind
        code, item = oc_prompt(sid, ignition)
        mid = item.get("id") if isinstance(item, dict) else None
        print(f"IGNITION prompt → {code}" + (f"  {mid}" if mid else f"  {str(item)[:300]}"))
        if code != 200 or not mid:
            print(f"❌ ignition not accepted. Session {sid} exists with the verified title; row -{n:03d} has sid null. Inspect before retrying.")
            return 1
        delivery, detail = confirm_prompt(sid, mid)
        landed = delivery != "missing"
        _ok, st_now = oc_status()
        st = st_now.get(sid, "idle")
        print(f"ignition {delivery}: {detail} · status: {st}")

        # the sid line may carry a trailing comment (a hand-reserved row does); match the whole line
        bind_re = re.compile(rf"- number: {n}\n([ \t]*)opencode_session_id:[ \t]*null[^\n]*")
        bind_hits = list(bind_re.finditer(note_after))
        if len(bind_hits) != 1:
            print(f"❌ could not locate row -{n:03d}'s sid line uniquely for binding ({len(bind_hits)} hits) — bind {sid} by hand")
            return 1
        bind_search = bind_hits[0].group(0)
        row_indent = bind_hits[0].group(1)[:-2] if len(bind_hits[0].group(1)) >= 2 else bind_hits[0].group(1)
        bind_replace = (f"- number: {n}\n{row_indent}  opencode_session_id: {json.dumps(sid)}   "
                        f"# bound by oc_launch.py {today()} · title and model verified by GET · ignition {delivery}"
                        f" · model {provider}/{model_id}"
                        f"{(' variant ' + args.variant) if args.variant else ''}")
        reply = await wf.call("node", "edit", {"node_handle": program, "note_search": bind_search, "note_replace": bind_replace})
        j = note_json(reply)
        if j and j.get("success") is False:
            print(f"❌ binding the sid failed: {json.dumps(j.get('error'))[:400]} — bind {sid} into row -{n:03d} by hand")
            return 1
        _, note_final = await wf.read_note(program)
        _, rows_final = registry_from_note(note_final)
        bound = next((r for r in rows_final if int(r.get("number") or 0) == n and r.get("opencode_session_id") == sid), None)
        print(("✅ bound" if bound else "❌ bind readback FAILED") + f": row -{n:03d}.opencode_session_id = {sid}")

        # ---- 5. self-resume: mark the predecessor row handed off (the caller owns its own row — [ap:O2QNOF] §3)
        if me is not None and bound:
            me_n = int(me.get("number") or 0)
            row_re = re.compile(rf"(- number: {me_n}\n(?:[ \t]+[^\n]*\n?)*?)([ \t]+)state:[^\n]*")
            mrow = row_re.search(note_final)
            if mrow and f"- number: {me_n}\n" in mrow.group(0):
                old = mrow.group(0)
                new = mrow.group(1) + mrow.group(2) + f"state: stopped     # handed off to -{n:03d} by self-resume {today()} (context threshold)"
                reply = await wf.call("node", "edit", {"node_handle": program, "note_search": old, "note_replace": new})
                j = note_json(reply)
                if j and j.get("success") is False:
                    print(f"⚠️ could not mark predecessor row -{me_n:03d} stopped: {json.dumps(j.get('error'))[:200]} — note it in ConductorState")
                else:
                    print(f"✅ predecessor row -{me_n:03d} marked stopped · handed off to -{n:03d}")
            else:
                print(f"⚠️ predecessor row -{me_n:03d} state line not found — mark it stopped by hand")

    print(RULE)
    print(f"LAUNCHED · {title}")
    print(f"  sid: {sid}   title and model verified: yes   model: {provider}/{model_id}" + (f" variant={args.variant}" if args.variant else ""))
    print(f"  registry row: -{n:03d} · {entry_action} · human_present={'true' if args.human_present else 'false'} · authority {args.authority} · briefs {briefs}")
    print(f"  ignition: {ignition}")
    print(f"  ignition {mid}: {delivery}" + ("" if landed else " ⚠️ NOT confirmed") + f" · status: {st}")
    print(f"  bound: opencode_session_id written {today()}" + ("" if bound else "  ⚠️ readback failed — check the root note"))
    print(RULE)
    return 0 if bound else 1


def main() -> None:
    ap = argparse.ArgumentParser(description="seat a Conductor session: reserve registry row → create → verify → ignite → bind")
    ap.add_argument("program", help="program root handle, e.g. [ap:Y3DWY2]")
    mode = ap.add_mutually_exclusive_group(required=False)
    mode.add_argument("--seeded", action="store_true", help="first session of a seeded program: 'Seeded program at [ap:PROG]'")
    mode.add_argument("--resume", action="store_true", help="a successor session: 'Resuming from [ap:PROG]'")
    ap.add_argument("--brief", action="append", default=[], help="brief AP the session reads at start (repeatable)")
    ap.add_argument("--authority", help="launch/ruling reference for the registry row, e.g. [ap:BECYMO] (required unless --self-resume)")
    ap.add_argument("--model", help="providerID/modelID, e.g. openrouter/deepseek/deepseek-v4.1-flash — REQUIRED unless --self-resume (no default model, ever)")
    ap.add_argument("--self-resume", action="store_true",
                    help="the caller IS this program's running conductor seating its own successor at the context threshold: "
                         "implies --resume; the newest bound row is the caller and may be busy; authority/briefs/model default to that row's; "
                         "the caller's row is marked stopped · handed off after the bind ([ap:QE4RXD] §7)")
    ap.add_argument("--variant", choices=("low", "medium", "high", "xhigh", "max"),
                    help="the conductor's THINKING LEVEL for every turn — name it on every launch, exactly as --model is named "
                         "(--self-resume carries the predecessor row's). Omitted: no level is sent, so the provider default "
                         "applies (the conductor runs with no agent file) and a warning is printed")
    ap.add_argument("--target", type=float,
                    help="the conductor's context target as a fraction of its window (e.g. 0.40), stamped on the session; its "
                         "context_status (called with no arguments) uses it instead of the model's handoff. Omitted: the "
                         "model's profile (--self-resume carries the predecessor's, if it had one)")
    ap.add_argument("--quick", action="store_true",
                    help="assert the root is a QUICK PROGRAM (policy.profile quick); such a root gets the quick ignition "
                         f"(Read {QUICK_PAGE} …, root and job named) with or without this flag")
    ap.add_argument("--human-present", action="store_true", help="record human_present: true (default false)")
    ap.add_argument("--name", help="short program name for the title '[ap:PROG]-NNN · name' (default: derived from the root title)")
    ap.add_argument("--force", action="store_true", help="launch even though a registry row's session is still busy")
    ap.add_argument("--dry-run", action="store_true", help="print row, edit, title, ignition and model; write nothing")
    args = ap.parse_args()
    sys.exit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
