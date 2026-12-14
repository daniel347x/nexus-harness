"""The program status scan, shared by the Manager App and `oc.sh seal --unsealed`.

One cache-only `node.scry` (depth 0) per program root: the daemon answers a handle from its archive files whenever
the node is not live, so archived roots need no flag, and every row says whether its record is archived (🗄️).
Notes are HTML-unescaped before parsing (some cached roots store `&quot;`). Never a write, never `include_archives`.

- `scan()` reads unsealed programs and gives each one status word: Finished · Halted · Stopped midway · Running ·
  No result recorded · Status unknown · Root unreadable, or `sealed in Workflowy · index line missing` (a root
  pointer with no seal record: the press only adds the record). Live evidence and cards come from the caller.
- `seal_notes()` reads sealed programs' seal notes (hourly in the app): a missing note on a live root is *seal
  record missing* (Ask a Manager); on an archived root, *seal record lost* (Seal again); an archived note means an
  Unseal will refuse.
- `unsealed()` discovers programs only through paginated Room.programs, never through a Library scan.
- `room_programs()` is that one paginated Room inventory, shared by the archive, export, carry-forward and
  Development-artifact readers; `program_cores()` is its core set.
- `sealed_now()` reads Room.program's canonical lifecycle for resume refusals, warnings and `oc.sh view`.
- `pause_hold()` is the one "is Dan's pause holding it?" answer for a script about to act on a program (the automatic
  seal, the old-session sweep, the daily notice's facts; U03 [ap:2UPBBM] §5.4): the typed engine store decides first
  (`ProgRecords.pause` behind the `engine_typed_migrated_at` gate), so a migrated store with no pause row asks nothing
  and an unreadable or unmigrated store fails closed; a typed pause row asks Program Core fresh, and an answer it
  cannot give counts as a pause in force.

The words read Program Core's one reading (R8 (e) of [ap:R8L9XH]), never a copy of it: `card_verdict` is
`rules.card_verdict`, `status_word` and `record_finished` are `rules.program_status` in the scan's words (with
Program Core's pause, *Paused*), `accepts` is `rules.auto_outcome` (never for a paused program).
"""
from __future__ import annotations

import asyncio
import html
import json
import re
import time

import oc_seal_ledger
from workflowy_invocation import tool_error, tool_error_code

FINISHED, HALTED, STOPPED_MIDWAY, RUNNING = 'Finished', 'Halted', 'Stopped midway', 'Running'
NO_RESULT, UNKNOWN, UNREADABLE = 'No result recorded', 'Status unknown', 'Root unreadable'
PAUSED = 'Paused'               # Dan's ⏸, Program Core's answer (U03 [ap:2UPBBM] §5.5): never Finished, never accepts
POINTER_NO_LINE = 'sealed in Workflowy · index line missing'


def unescape(note: str | None) -> str:
    return html.unescape(note or '')


def _yaml_fence_bodies(text: str) -> list[str]:
    """Bodies of genuine fenced yaml/yml/plain code blocks in ``text``."""
    bodies, open_fence, buf = [], False, []
    for line in (text or "").splitlines():
        s = line.strip()
        if not open_fence:
            if s.startswith("```"):
                info = s[3:].strip().lower()
                if info in ("", "yaml", "yml"):
                    open_fence, buf = True, []
        elif s.startswith("```"):
            bodies.append("\n".join(buf))
            open_fence, buf = False, []
        else:
            buf.append(line)
    return bodies


def _policy_profile_in_yaml(body: str) -> str | None:
    """Parse ``policy.profile`` as YAML from a fenced block, isolating the ``policy:`` mapping if a sibling section
    (such as a malformed ``quick_state:``) broke the whole block's YAML parse."""
    import yaml
    candidates = [body]
    lines = body.splitlines()
    for i, line in enumerate(lines):
        if line and not line[0].isspace() and line.lstrip().startswith("policy:"):
            end = next((j for j in range(i + 1, len(lines))
                        if lines[j] and not lines[j][0].isspace() and not lines[j].startswith("#")), len(lines))
            candidates.append("\n".join(lines[i:end]))
            break
    for chunk in candidates:
        try:
            doc = yaml.safe_load(chunk)
        except yaml.YAMLError:
            continue
        if isinstance(doc, dict):
            policy = doc.get("policy")
            if isinstance(policy, dict) and policy.get("profile") is not None:
                return str(policy.get("profile"))
    return None


def marked_quick(text: str, iface: dict | None = None) -> bool:
    """Whether a root note declares a quick program via typed ``program_interface.seed.kind`` or YAML ``policy.profile``
    inside a fenced YAML block (never raw-text regex outside YAML blocks)."""
    seed = (iface or {}).get("seed") if isinstance(iface, dict) else None
    if isinstance(seed, dict) and str(seed.get("kind") or "") == "quick":
        return True
    for body in _yaml_fence_bodies(text):
        if _policy_profile_in_yaml(body) == "quick":
            return True
    return False


# @beacon[
#   id=oc-seal-status@parse_root,
#   slice_labels=opc-basic,opc-history,
#   kind=ast,
#   comment=One root reader for status and automatic quick sealing: identity diagnostics plus Room.policy kind/policy when a program handle is supplied (catching Room errors into empty policy, else reading the note's own policy fence) and quick_state determine a supported done quick program for discovery, admission and seal alike. Promotion is never automatic completion. Registry rows are live only; a seal hydrates history separately. Never parses pause from Workflowy YAML: pause stays None because the pause authority is the typed engine store (_typed_pause_probe, then Program Core).,
# ]
def parse_root(note: str | None, *, program: str | None = None) -> dict:
    """Root identity and lifecycle, shared by pick, admission and seal.

    Every scan here reads many roots and none of them acts on rows; the rows are the root's live rows only, never a
    registry archive read from inside a parser. A caller that needs the full history (a seal checks every session)
    hydrates it with `oc_registry.read_registry` on its own open client. A missing identity is diagnostic, not an
    invitation to invent authorization. quick_candidate includes broken quick records so discovery reports them
    before admission, rather than silently dropping them or promising a seal. With a `program` handle Room.policy is
    the one kind/policy authority (cold-reading Workflowy when unindexed, with no root fallback); without one, a
    note-only caller reads the note's own `policy:` fence. `pause` is ALWAYS None: the pause authority is the typed
    engine store (``_typed_pause_probe``: an absent SQLite row is no pause, an unreadable or unmigrated store is
    unknown) and Program Core's answer (``pause_hold``, the scan), never a Workflowy YAML block."""
    from oc_common import extract_yaml_block
    import oc_records_check as records
    text = unescape(note)
    block = extract_yaml_block(text, "program_interface")
    iface = (block if isinstance(block, dict) else {}).get("program_interface")
    rows = ([row for row in iface["sessions"] if isinstance(row, dict)]
            if isinstance(iface, dict) and isinstance(iface.get("sessions"), list) else [])
    pol = None
    if program is not None:
        try:
            from engine.room import Room
            room = Room.open()
            try:
                pdata = (room.policy(program).get("data") or {})
            finally:
                room.store.close()
        except Exception:  # noqa: BLE001 — policy is unknown, never re-read from a root stub
            pdata = {}
        is_quick = (pdata.get("kind") == "quick")
        pol = pdata.get("policy") if is_quick and isinstance(pdata.get("policy"), dict) else None
    else:
        block = extract_yaml_block(text, "policy") or {}
        pol = block.get("policy") if isinstance(block.get("policy"), dict) else None
        is_quick = isinstance(pol, dict) and str(pol.get("profile") or "").strip() == "quick"
    qs = None
    if is_quick:
        block = extract_yaml_block(text, "policy") or {}
        qs = block.get("quick_state") if isinstance(block.get("quick_state"), dict) else None
        if qs is None:
            qs = (extract_yaml_block(text, "quick_state") or {}).get("quick_state")
        if not isinstance(qs, dict):
            qs = {}
    identity_error = None
    if iface is None:
        blocks = records.check_note(text, keys=["program_interface"])
        problem = records.summary(blocks)
        identity_error = (f"program_interface does not parse: {problem}" if problem else
                          "program_interface must be a mapping" if blocks else "missing program_interface block")
    first = text.lstrip().partition("\n")[0].casefold()
    promoted = ("promot" in first and "full procedure" in first) or ("[ap:qe4rxd]" in first and "governs" in first)
    broken = records.summary(records.check_note(text, keys=["policy", "quick_state"])) if not is_quick else ""
    marked = marked_quick(text, iface)
    quick_ok = bool(is_quick and isinstance(qs, dict))
    candidate = not promoted and bool((quick_ok and qs.get("state") == "done") or (marked and broken))
    quick_error = (f"quick program records do not parse: {broken}" if marked and broken else
                   identity_error if candidate else None)
    done = bool(candidate and quick_ok and not quick_error)
    return {'program': iface is not None, 'kind': 'quick' if is_quick else 'full',
            'quick_state': qs if is_quick else None, 'pointer': (iface or {}).get('seal') or None,
            'rows': rows, 'policy': pol if is_quick else None, 'identity_error': identity_error,
            'quick_candidate': candidate, 'done_quick': done,
            'quick_error': quick_error or (None if done else "the root is not a done quick program"),
            'pause': None}


def card_verdict(card: dict | None) -> str | None:
    """'done' / 'halted' from a card's current Result (not superseded by a resume), else None: Program Core's rule
    (``engine.meta.rules.card_verdict`` over ``card_records``), the name kept for its callers."""
    from engine.meta import rules
    return rules.card_verdict(rules.card_records(card))


def _status(card: dict | None, live: bool | None, quick_state: str | None, pause: dict | None = None) -> str:
    """Program Core's status reading (``engine.meta.rules.program_status``) over a scan's facts: no lifecycle (these
    readers ask about a program the seal has not yet closed), Program Core's pause (``meta.program(p).pause``: paused
    while in force, UNKNOWN while it cannot be read), genuine turn liveness, the card and the root's quick_state."""
    from engine.meta import rules
    return rules.program_status(None, turn_live=live, open_legs=False, card=rules.card_records(card),
                                quick_state=quick_state, pause=pause)


def _quick_state(parsed: dict | None) -> str | None:
    if not parsed or parsed.get('kind') != 'quick':
        return None
    return str((parsed.get('quick_state') or {}).get('state') or '') or None


def status_word(parsed: dict | None, card: dict | None, live: bool | None, error: str | None = None, *,
                pause: dict | None = None) -> str:
    """Pure: the one status word, Program Core's status reading in the scan's words. Program Core's pause first
    (``pause``, its ``meta.program(p).pause``: in force → Paused, never Finished; one it cannot read → Status unknown);
    then live True wins; then the card's current Result; then quick_state (running or seeded: Stopped midway once
    known not live); full → No result. Without a pause, exactly the word before it."""
    if error == 'unreadable':
        return UNREADABLE
    program = bool(parsed and parsed.get('program'))
    status = _status(card, live, _quick_state(parsed) if program else None, pause)
    if status == 'paused':
        return PAUSED
    if pause and 'unknown' in pause:
        return UNKNOWN
    if status == 'running':
        return STOPPED_MIDWAY if live is False else RUNNING
    if status in ('done', 'halted'):
        return FINISHED if status == 'done' else HALTED
    if not program:
        return UNKNOWN
    return NO_RESULT if parsed['kind'] == 'full' else UNKNOWN


def record_finished(parsed: dict | None, card: dict | None, pause: dict | None = None) -> bool:
    """The outcome rule's "the record says finished": Program Core's status reading says done (the card's current
    Result, else a quick program's quick_state); a program Program Core reads paused (``pause`` in force) is not
    finished: Dan's word that it is not over."""
    return _status(card, None, _quick_state(parsed), pause) == 'done'


def classify_error(error) -> str:
    """unreadable (typed not_found: in no store) or transient (anything else)."""
    return 'unreadable' if tool_error_code(error) == 'not_found' else 'transient'


# @beacon[
#   id=opc-history@oc_seal_status.read_root,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=One cache-only node.scry depth 0 of a handle, archived nodes answered automatically: name, note, parent id and archived flag; typed not_found is 'unreadable', any other failure 'transient' via workflowy_invocation.tool_error_code. No live call, no include_archives.,
# ]
async def read_root(wf, handle: str) -> dict:
    """{'name', 'note', 'parent_id', 'archived', 'error': None | 'unreadable' | 'transient', 'detail'}."""
    try:
        txt = await wf.call('node', 'scry', {'root_handle': handle, 'depth': 0, 'size_limit': 1,
                                             'allow_anchor_dock': True})
    except Exception as error:  # noqa: BLE001
        return {'error': classify_error(error), 'detail': str(error)[:300], 'archived': None}
    try:
        j = json.loads(txt)
    except (TypeError, ValueError):
        j = None
    root = j.get('root') if isinstance(j, dict) else None
    err = tool_error(j) if isinstance(j, dict) else {}
    if not isinstance(j, dict) or err or j.get('success') is False or not isinstance(root, dict):
        detail = json.dumps(err or j.get('error')) if isinstance(j, dict) else str(txt)
        return {'error': classify_error(j if isinstance(j, dict) else txt), 'detail': detail[:300], 'archived': None}
    return {'name': root.get('name') or '', 'note': root.get('note') or '', 'parent_id': root.get('parent_id'),
            'id': root.get('id'), 'archived': bool(j.get('archived') or j.get('archive_warning')),
            'error': None, 'detail': None}


def _title(name: str, core: str) -> str:
    from oc_common import program_short_name
    return program_short_name(name, f'[ap:{core}]')


# @beacon[
#   id=opc-history@oc_seal_status.scan,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Rejudge unsealed rows against cards and canonical Room execution and pause data, reusing only revision-matched Workflowy root reads. Missing roots are read with archive disclosure; a missing seal record says Finish, an effective pause says Paused and an unknown pause says Status unknown. Shared by the App and CLI; no status judgment is cached.,
# ]
async def scan(cores, wf, *, cards=None, live=None, latest=None, clock=time.time, roots=None,
               versions=None, programs=None) -> list[dict]:
    """One row per core. cards: {core: card}; live: {core: bool|None}; latest: oc_seal_ledger.latest() snapshot.
    `accepts`: an App press (auto) would seal it completed (Program Core's ``auto_outcome``), never for a program
    Program Core reads paused. `paused`: Program Core's pause while in force (since, by, via, why, ref, underlying), or
    ``{'unknown': why}`` while it cannot tell, for a program whose typed engine store holds a pause row or cannot be
    read (only such a program asks it: the index, a display reader's read); else None. ``roots``, when supplied, is the
    child's input/output cache of
    revision-matched root reads, not judgments: a missing core is read and a successful root is stamped with
    ``versions[core]`` and ``read_at``; every core still goes through the whole status calculation."""
    from engine.meta import rules
    cards, live = cards or {}, live or {}
    latest = oc_seal_ledger.latest() if latest is None else latest
    rows = []
    for core in cores:
        entry = roots.get(core) if roots is not None else None
        if entry is None:
            root = await read_root(wf, f'[ap:{core}]')
            if roots is not None and not root['error']:
                roots[core] = {'version': (versions or {}).get(core), 'root': root, 'read_at': clock()}
        else:
            root = entry['root']
        parsed = None if root['error'] else parse_root(root['note'], program=f'[ap:{core}]')
        card = cards.get(core)
        pause = None
        if programs is not None:
            pause = (programs.get(core) or {}).get('pause')
        elif parsed is not None:      # The typed store says whether Program Core has a pause to decide at all.
            state, detail = await asyncio.to_thread(_typed_pause_probe, core)
            if state == "present":
                try:
                    pause = (await program_core(core, fresh=False)).pause
                except Exception as error:  # noqa: BLE001 — its pause cannot be told: never read unpaused
                    pause = {'unknown': f'Program Core could not answer ({type(error).__name__}: {str(error)[:120]})'}
            elif state in ("unmigrated", "error"):
                pause = {'unknown': str(detail)}
        held = bool(pause and (pause.get('in_force') or 'unknown' in pause))
        word = status_word(parsed, card, live.get(core), root['error'], pause=pause)
        line = latest.get(core)
        finish = bool(parsed and parsed['pointer'] and line is None)
        rows.append({
            'core': core, 'root': f'[ap:{core}]',
            'title': (card or {}).get('title') or (_title(root['name'], core) if not root['error'] else core),
            'kind': (parsed or {}).get('kind') or (card or {}).get('kind'),
            'status': POINTER_NO_LINE if finish else word, 'word': word,
            'finished': word == FINISHED, 'finish': finish,
            'accepts': not held and rules.auto_outcome(rules.card_records(card)) == 'completed',
            'paused': pause if held else None,
            'reopened': bool(line and line.get('state') == 'reopened'),
            'archived': root['archived'], 'pointer': (parsed or {}).get('pointer'),
            'parent_id': root.get('parent_id'), 'owed': ((card or {}).get('owed') or {}).get('items') or [],
            'error': root['error'], 'detail': root['detail'], 'as_of': clock()})
    return rows


# @beacon[
#   id=opc-history@oc_seal_status.seal_notes,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=The hourly seal-note check over sealed programs: read each seal record's seal note (else the root pointer's) and its root; ok, missing (live root: Ask a Manager) or lost (archived root: Seal again), and whether the note is archived so an Unseal will refuse.,
# ]
async def seal_notes(entries: dict, wf, *, clock=time.time) -> list[dict]:
    """entries: oc_seal_ledger.read(). One row per core: {core, seal, state: ok|missing|lost|unknown, note_archived}."""
    rows = []
    for core, entry in entries.items():
        root = await read_root(wf, f'[ap:{core}]')
        seal = entry.get('seal') or (parse_root(root['note'], program=f'[ap:{core}]')['pointer']
                                     if not root['error'] else None)
        note = await read_root(wf, seal) if seal else {'error': 'unreadable', 'archived': None}
        if not note['error']:
            sealed = _seal_state(note['note'])
            state = 'ok' if sealed in ('sealed', 'reopened') else 'unknown'
        elif note['error'] == 'transient' or root['error'] == 'transient':
            state = 'unknown'
        else:
            state = 'lost' if root['archived'] or root['error'] == 'unreadable' else 'missing'
        rows.append({'core': core, 'seal': seal, 'state': state, 'note_archived': note.get('archived'),
                     'root_archived': root.get('archived'), 'as_of': clock()})
    return rows


def _seal_block(note: str) -> dict:
    """The note's fenced ``program_seal`` block ({} when it carries none)."""
    from oc_common import extract_yaml_block
    block = (extract_yaml_block(unescape(note), 'program_seal') or {}).get('program_seal')
    return block if isinstance(block, dict) else {}


def _seal_state(note: str) -> str | None:
    return _seal_block(note).get('state')


# @beacon[
#   id=opc-history@oc_seal_status.sealed_now,
#   slice_labels=opc-history,opc-engine,
#   kind=ast,
#   comment=Read the current seal lifecycle through fresh Room.program; unread Workflowy coverage, unknown status or an error remains unknown, never open. Preserve stopped and completed outcomes and pointer uncertainty without another seal reader.,
# ]
async def sealed_now(core: str, root_note: str | None, read_note) -> tuple[str, str]:
    """Return Room's seal reading; legacy note arguments no longer create a second acquisition path."""
    try:
        view = await program_core(core, fresh=True)
    except Exception as error:  # An unavailable Room answer never proves open.
        return 'unknown', f'Room could not answer the seal lifecycle ({str(error)[:120]})'
    life = view.lifecycle
    if life.get('sealed'):
        return 'sealed', f"sealed {life['sealed']} ({life.get('seal') or 'no handle'})"
    problems = life.get('problems') or []
    if problems:
        return 'unknown', '; '.join(problems)
    return 'open', 'Room reads the program unsealed'


async def program_core(core: str, *, fresh: bool):
    """Read Room on a thread; reject failed or unknown coverage before seal and pause presentation."""
    from engine.room import Room
    from types import SimpleNamespace
    def read():
        room = Room.open()
        try:
            return room.program(f'[ap:{core}]', fresh=fresh)
        finally:
            room.store.close()
    answer = await asyncio.to_thread(read)
    data = answer.get('data')
    error = answer.get('error') or {}
    workflowy = (answer.get('coverage') or {}).get('workflowy')
    if (answer.get('ok') is not True or error or
            isinstance(data, dict) and data.get('status') == 'UNKNOWN' or
            fresh and workflowy in ('silent', 'stale', 'unknown', 'not_offered')):
        pause_problem = (data.get('pause') or {}).get('unknown') if isinstance(data, dict) else None
        why = error.get('message') or (f'its pause block {pause_problem}' if pause_problem else None) or (
            f'Workflowy coverage is {workflowy}' if fresh and workflowy in
            ('silent', 'stale', 'unknown', 'not_offered') else 'Room program status or coverage is unknown')
        raise RuntimeError(why)
    if not isinstance(data, dict) or 'lifecycle' not in data or 'pause' not in data:
        raise RuntimeError('Room program lifecycle is unavailable')
    return SimpleNamespace(**data)


def _typed_pause_probe(core: str) -> tuple[str, str | None]:
    """Whether the typed engine store holds this program's pause row, read fail-closed (W6-Engine-Typed).

    → ``("present" | "absent", None)``; ``("unmigrated", why)`` while ``prog_meta['engine_typed_migrated_at']`` is
    unset; ``("error", why)`` when the store cannot be opened or read at all. Workflowy is never read: once the
    cutover gate is stamped the typed ``ProgRecords.pause`` row is the one pause authority, and no row is a clean
    "no pause", never a fallback to a note."""
    try:
        from engine.prog import ProgRecords
        from engine.store import Store
        reader = Store.reader()
        try:
            if ProgRecords.engine_typed_migrated_at(reader) is None:
                return ("unmigrated", "engine_typed cutover pending (prog_meta['engine_typed_migrated_at'] unset)")
            if ProgRecords.pause(reader, f"[ap:{core}]") is not None:
                return ("present", None)
            return ("absent", None)
        finally:
            reader.close()
    except Exception as error:  # noqa: BLE001 — an unreadable store is unknown, never "unpaused"
        return ("error", f"engine store unreadable ({type(error).__name__}: {str(error)[:120]})")


# @beacon[
#   id=oc-seal-status@pause_hold,
#   slice_labels=opc-history,opc-engine,
#   kind=ast,
#   comment=Determine whether Dan's pause holds a program before acting (automatic seal admission and lock recheck, quick_evidence, old-session sweep, daily full-program row): the typed engine store decides first (ProgRecords.pause behind prog_meta['engine_typed_migrated_at']); a readable migrated store with no pause row answers None without asking Program Core, an unreadable or unmigrated store fails closed, and a typed pause row asks Program Core fresh (in force -> paused; ended/lifted -> None; error counts as in force). Never decides a pause from Workflowy note YAML.,
# ]
async def pause_hold(core: str, note: str | None) -> dict | None:
    """→ None: the typed engine store is readable, past the cutover gate and holds no pause row for this program
    (Program Core is not asked), or Program Core reads the pause ended (unpaused, sealed, resumed or worked since);
    else ``{'since': epoch seconds or None, 'why': words}`` (``why`` begins 'paused'): a pause in force, or one the
    store or Program Core cannot answer for, which counts as in force. ``note`` is accepted for its callers and never
    parsed for a pause."""
    state, detail = await asyncio.to_thread(_typed_pause_probe, core)
    if state == "absent":
        return None
    if state in ("unmigrated", "error"):
        return {'since': None, 'by': None, 'confirmed': False,
                'why': 'paused as far as can be told: ' + str(detail)}
    from program_cards import since_day
    try:
        pause = (await program_core(core, fresh=True)).pause or {}
        why = (f"its pause block {pause['unknown']}" if 'unknown' in pause else   # rules' problem follows those words
               'Program Core read no pause despite a typed pause row in SQLite')
    except Exception as error:  # noqa: BLE001 — no answer: the pause counts as in force (§5.4)
        pause, why = {}, f'Program Core could not answer ({type(error).__name__}: {str(error)[:120]})'
    if pause.get('in_force'):
        return {'since': pause.get('since'), 'by': pause.get('by') or 'Dan', 'confirmed': True,
                'why': 'paused since ' + since_day(pause.get('since'))}
    if pause.get('in_force') is False:
        return None
    return {'since': None, 'by': None, 'confirmed': False, 'why': 'paused as far as can be told: ' + why}


# @beacon[
#   id=oc-seal-status@session_star_counts,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Compute per-program session star counts by joining SessionPins().all() (session: keys) against read-only archive.sqlite3.sessions (program_core IS NOT NULL), swallowing all store or archive exceptions into an empty dict.,
# ]
def session_star_counts(cores) -> dict[str, int]:
    """{core: how many of its conversations carry a session ★} from the star store and History's session keys.
    A session ★ does not hold trimming, so Seal all's preview names these (gap 2)."""
    import oc_history_settings
    try:
        from oc_pins import SessionPins
        starred = {key[len('session:'):] for key in SessionPins().all() if key.startswith('session:')}
    except Exception:  # noqa: BLE001
        return {}
    if not starred:
        return {}
    counts: dict[str, int] = {}
    try:
        import oc_history
        con = oc_history.open_archive(oc_history_settings.load().archive_path, readonly=True)
        try:
            wanted = set(cores)
            for key, core in con.execute('SELECT key, program_core FROM sessions WHERE program_core IS NOT NULL'):
                if core in wanted and key in starred:
                    counts[core] = counts.get(core, 0) + 1
        finally:
            con.close()
    except Exception:  # noqa: BLE001 — no archive: no counts, never a failure
        return {}
    return counts


async def ancestors_of(wf, parent_id: str | None, memo: dict, limit: int = 12) -> list[str]:
    """Ancestor ids, nearest first, by cached depth-0 reads (memoized; archived parents answered too)."""
    chain = []
    while parent_id and len(chain) < limit:
        chain.append(parent_id)
        if parent_id not in memo:
            node = await read_root(wf, parent_id)
            memo[parent_id] = None if node['error'] else node.get('parent_id')
        parent_id = memo[parent_id]
    return chain


# @beacon[
#   id=opc-history@oc_seal_status.room_programs,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Every program row Room's index holds, read one page at a time (limit 100, following its cursors) and refusing loudly on an error or unreadable typed coverage; the one canonical membership read behind unsealed and the archive, export, carry-forward and Development-artifact readers, with no Library, History or card fallback.,
# ]
async def room_programs(*, include_sealed: bool = False) -> dict[str, dict]:
    """{core: Room programs row} from every page of Room.programs; unreadable Room refuses.

    ``include_sealed`` keeps sealed programs in the inventory (the export's nightly sweep); the status and seal
    readers take the default, unsealed listing.
    """
    from engine.room import Room

    def read_programs():
        room = Room.open()
        try:
            rows, cursor = {}, None
            while True:
                page = room.programs(limit=100, cursor=cursor, index_only=True,
                                     include_sealed=include_sealed)
                if (page.get('ok') is not True or page.get('error')
                        or page.get('coverage', {}).get('store') not in (None, 'ok')
                        or page.get('coverage', {}).get('index') in ('absent', 'silent', 'unknown')):
                    raise RuntimeError((page.get('error') or {}).get('message')
                                       or 'Room program inventory is unavailable')
                for row in page.get('items') or []:
                    core = row['program'].removeprefix('[ap:').removesuffix(']')
                    rows[core] = row
                if not page.get('has_more'):
                    return rows
                cursor = page['next_cursor']
        finally:
            room.store.close()

    return await asyncio.to_thread(read_programs)


async def program_cores(*, include_sealed: bool = False) -> set[str]:
    """Every known program core, from the one paginated Room inventory read."""
    return set(await room_programs(include_sealed=include_sealed))


# @beacon[
#   id=opc-history@oc_seal_status.unsealed,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=List unsealed programs from every page of Room.programs, carrying canonical execution, pause, lifecycle and revision into scan(). Cards, stars and Workflowy roots remain presentation inputs, not alternate inventories. Optional root_cache (pane/seal-roots.json) caches depth-0 Workflowy reads by Room version under --changed-since MARK, swallowing unreadable MARK/cache errors into a full scan; unreadable Room inventory fails explicitly without a Library or Meta fallback.,
# ]
async def unsealed(wf, under=(), *, seals_dock=None, changed_since=None, root_cache=None) -> dict:
    """The listing's JSON: {schema, action: list, ok, as_of, programs, warnings}.

    Room alone supplies membership, work state, pause and revision. The optional MARK is the opaque
    base64 JSON {core: version} map. Only root reads live in the root cache, never judgments; a missing
    or changed version is read again. Failure to read Room propagates to the CLI's existing failed-list
    envelope, rather than silently discovering programs from History, stars or local cards.
    """
    from program_cards import ProgramCards

    programs = await room_programs()
    cores = sorted(programs)
    live = {core: row.get('turn_live') for core, row in programs.items()}
    cards = ProgramCards().all(cores)
    revision = changed_since is not None or root_cache is not None
    versions, roots = None, None
    if revision:
        import base64
        from pathlib import Path
        versions = {core: row['version'] for core, row in programs.items()
                    if type(row.get('version')) is int}
        roots = {}
        if changed_since is not None and root_cache is not None and versions is not None:
            try:
                prior = json.loads(base64.urlsafe_b64decode(changed_since.encode('ascii')))
                if not isinstance(prior, dict) or any(type(value) is not int for value in prior.values()):
                    raise ValueError('The MARK is not a program version map')
                held = json.loads(Path(root_cache).read_text(encoding='utf-8'))
                if not isinstance(held, dict):
                    raise ValueError('The root cache is not a mapping')
                for entry in held.values():
                    if (not isinstance(entry, dict) or not {'version', 'root', 'read_at'} <= entry.keys()
                            or (entry['version'] is not None and type(entry['version']) is not int)
                            or not isinstance(entry['read_at'], (int, float))
                            or not isinstance(entry['root'], dict)
                            or not {'error', 'detail', 'archived'} <= entry['root'].keys()
                            or entry['root']['error'] is not None
                            or not isinstance(entry['root'].get('name'), str)
                            or not isinstance(entry['root'].get('note'), str)):
                        raise ValueError('The root cache has an unreadable entry')
                roots = {core: held[core] for core in cores
                         if core in held and core in versions and prior.get(core) == versions[core]
                         and held[core]['version'] == versions[core]}
            except (OSError, ValueError, TypeError, AttributeError):  # unreadable MARK or file means a full scan
                roots = {}
    if revision:
        rows = await scan(cores, wf, cards=cards, live=live, programs=programs,
                          roots=roots, versions=versions, clock=time.time)
    else:
        rows = await scan(cores, wf, cards=cards, live=live, programs=programs)
    if root_cache is not None:
        import os
        import tempfile

        path = Path(root_cache)
        path.parent.mkdir(parents=True, exist_ok=True)
        staged = None
        try:
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                             prefix=f'.{path.name}.', suffix='.tmp', delete=False) as stream:
                staged = Path(stream.name)
                json.dump(roots, stream, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
                stream.write('\n')
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(staged, path)
        finally:
            if staged is not None:
                staged.unlink(missing_ok=True)
    stars = session_star_counts(cores)
    for row in rows:
        row['session_stars'] = stars.get(row['core'], 0)
    warnings = []
    if under:
        memo: dict = {}
        targets = set()
        for handle in under:
            node = await read_root(wf, handle)
            if node['error']:
                warnings.append(f'--under {handle}: not readable ({node["error"]}); ignored')
            else:
                targets.add(node['id'])
        kept = []
        for row in rows:
            chain = await ancestors_of(wf, row.get('parent_id'), memo)
            if targets & set(chain):
                kept.append(row)
        rows = kept
        if seals_dock:
            dock = await read_root(wf, seals_dock)
            chain = [dock.get('id')] + await ancestors_of(wf, dock.get('parent_id'), memo) if not dock['error'] else []
            if targets & set(chain):
                warnings.append('⚠️ the 🔒 Seals of archived programs Dock is inside this export: exporting it would '
                                'archive every seal of an archived program with it. Move it out first, or export '
                                'around it.')
    answer = {'schema': 1, 'action': 'list', 'ok': True, 'as_of': time.time(), 'programs': rows,
              'warnings': warnings}
    if revision:
        answer['changed_since'] = (base64.urlsafe_b64encode(
            json.dumps(versions, sort_keys=True, separators=(',', ':')).encode('utf-8')).decode('ascii')
            if versions is not None else None)
    return answer
