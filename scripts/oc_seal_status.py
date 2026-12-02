"""The program status scan, shared by the Manager App and `oc.sh seal --unsealed`.

One cache-only `node.scry` (depth 0) per program root: the daemon answers a handle from its archive files whenever
the node is not live, so archived roots need no flag, and every row says whether its record is archived (🗄️).
Notes are HTML-unescaped before parsing (some cached roots store `&quot;`). Never a write, never `include_archives`.

- `scan()` reads unsealed programs and gives each one status word: Finished · Halted · Stopped midway · Running ·
  No result recorded · Status unknown · Root unreadable, or `sealed in Workflowy · index line missing` (a root
  pointer with no index line: the press only adds the line). Live evidence and cards come from the caller.
- `seal_notes()` reads sealed programs' seal notes (hourly in the app): a missing note on a live root is *seal
  record missing* (Ask a Manager); on an archived root, *seal record lost* (Seal again); an archived note means an
  Unseal will refuse.
- `sealed_now()` is the one "is it sealed now?" answer for resume refusals, warnings and `oc.sh view`: the index
  (reopened cores dropped) or, failing that, the note the root pointer names saying `state: sealed`.
"""
from __future__ import annotations

import asyncio
import html
import json
import re
import time

import oc_seal_ledger

FINISHED, HALTED, STOPPED_MIDWAY, RUNNING = 'Finished', 'Halted', 'Stopped midway', 'Running'
NO_RESULT, UNKNOWN, UNREADABLE = 'No result recorded', 'Status unknown', 'Root unreadable'
POINTER_NO_LINE = 'sealed in Workflowy · index line missing'
NOT_FOUND = 'did not resolve'   # the daemon's words for a handle in neither Workflowy nor any archive


def unescape(note: str | None) -> str:
    return html.unescape(note or '')


# @beacon[
#   id=oc-seal-status@parse_root,
#   slice_labels=opc-basic,opc-history,
#   kind=ast,
#   comment=One pure root reader for status and automatic quick sealing: identity diagnostics plus policy and quick_state determine a supported done quick program for discovery admission and seal alike. Promotion is never automatic completion. Registry rows are live only; a seal hydrates history separately.,
# ]
def parse_root(note: str | None) -> dict:
    """Pure root identity and lifecycle, shared by pick, admission and seal.

    Every scan here reads many roots and none of them acts on rows; the rows are the root's live rows only, never a
    registry archive read from inside a parser. A caller that needs the full history (a seal checks every session)
    hydrates it with `oc_registry.read_registry` on its own open client. A missing identity is diagnostic, not an
    invitation to invent authorization. quick_candidate includes broken quick records so discovery reports them
    before admission, rather than silently dropping them or promising a seal."""
    from oc_common import quick_policy, registry_from_note
    import oc_records_check as records
    text = unescape(note)
    iface, rows = registry_from_note(text, history=False)
    quick = quick_policy(text)
    identity_error = None
    if iface is None:
        blocks = records.check_note(text, keys=["program_interface"])
        problem = records.summary(blocks)
        identity_error = (f"program_interface does not parse: {problem}" if problem else
                          "program_interface must be a mapping" if blocks else "missing program_interface block")
    first = text.lstrip().partition("\n")[0].casefold()
    promoted = ("promot" in first and "full procedure" in first) or ("[ap:qe4rxd]" in first and "governs" in first)
    broken = records.summary(records.check_note(text, keys=["policy", "quick_state"])) if not quick else ""
    marked = bool(re.search(r"^\s*profile\s*:\s*quick\b", text, re.M))
    candidate = not promoted and bool((quick and quick[1].get("state") == "done") or (marked and broken))
    quick_error = (f"quick program records do not parse: {broken}" if marked and broken else
                   identity_error if candidate else None)
    done = bool(candidate and quick and not quick_error)
    return {'program': iface is not None, 'kind': 'quick' if quick else 'full',
            'quick_state': quick[1] if quick else None, 'pointer': (iface or {}).get('seal') or None,
            'rows': rows, 'policy': quick[0] if quick else None, 'identity_error': identity_error,
            'quick_candidate': candidate, 'done_quick': done,
            'quick_error': quick_error or (None if done else "the root is not a done quick program")}


def card_verdict(card: dict | None) -> str | None:
    """'done' / 'halted' from a card's current Result (not superseded by a resume), else None."""
    result = (card or {}).get('result') or {}
    resumed = (card or {}).get('resumed_at')
    if not result or (resumed is not None and result.get('at', 0) < resumed):
        return None
    return result.get('state') if result.get('state') in ('done', 'halted') else None


def status_word(parsed: dict | None, card: dict | None, live: bool | None, error: str | None = None) -> str:
    """Pure: the one status word. live True wins; then the card's Result; then quick_state; full → No result."""
    if error == 'unreadable':
        return UNREADABLE
    if live is True:
        return RUNNING
    verdict = card_verdict(card)
    if verdict:
        return FINISHED if verdict == 'done' else HALTED
    if parsed is None or not parsed.get('program'):
        return UNKNOWN
    if parsed['kind'] == 'full':
        return NO_RESULT
    state = str((parsed.get('quick_state') or {}).get('state') or '')
    if state == 'done':
        return FINISHED
    if state == 'halted':
        return HALTED
    if state in ('running', 'seeded'):
        return STOPPED_MIDWAY if live is False else RUNNING
    return UNKNOWN


def record_finished(parsed: dict | None, card: dict | None) -> bool:
    """The outcome rule's "the record says finished": the card's current Result says done, else quick_state done."""
    verdict = card_verdict(card)
    if verdict:
        return verdict == 'done'
    return bool(parsed and parsed.get('kind') == 'quick'
                and str((parsed.get('quick_state') or {}).get('state') or '') == 'done')


def classify_error(text: str) -> str:
    """unreadable (in no store) or transient (anything else)."""
    return 'unreadable' if NOT_FOUND in str(text) else 'transient'


# @beacon[
#   id=opc-history@oc_seal_status.read_root,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=One cache-only node.scry depth 0 of a handle, archived nodes answered automatically: name, note, parent id and archived flag; a handle in no store is 'unreadable', any other failure 'transient'. No live call, no include_archives.,
# ]
async def read_root(wf, handle: str) -> dict:
    """{'name', 'note', 'parent_id', 'archived', 'error': None | 'unreadable' | 'transient', 'detail'}."""
    try:
        txt = await wf.call('node', 'scry', {'root_handle': handle, 'depth': 0, 'size_limit': 1,
                                             'allow_anchor_dock': True})
    except Exception as error:  # noqa: BLE001
        return {'error': classify_error(str(error)), 'detail': str(error)[:300], 'archived': None}
    try:
        j = json.loads(txt)
    except (TypeError, ValueError):
        j = None
    root = j.get('root') if isinstance(j, dict) else None
    if not isinstance(j, dict) or j.get('error') or j.get('success') is False or not isinstance(root, dict):
        detail = json.dumps((j or {}).get('error')) if isinstance(j, dict) else str(txt)
        return {'error': classify_error(detail), 'detail': detail[:300], 'archived': None}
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
#   comment=The status scan over unsealed programs: one cached root read each (archived roots answered automatically, 🗄️ recorded), notes unescaped, joined with the caller's live evidence and cards into one status word, finished flag and as-of; a root pointer with no index line says Finish. Shared by the Manager App and oc.sh seal --unsealed.,
# ]
async def scan(cores, wf, *, cards=None, live=None, latest=None, clock=time.time) -> list[dict]:
    """One row per core. cards: {core: card}; live: {core: bool|None}; latest: oc_seal_ledger.latest() snapshot."""
    cards, live = cards or {}, live or {}
    latest = oc_seal_ledger.latest() if latest is None else latest
    rows = []
    for core in cores:
        root = await read_root(wf, f'[ap:{core}]')
        parsed = None if root['error'] else parse_root(root['note'])
        card = cards.get(core)
        word = status_word(parsed, card, live.get(core), root['error'])
        line = latest.get(core)
        finish = bool(parsed and parsed['pointer'] and line is None)
        rows.append({
            'core': core, 'root': f'[ap:{core}]',
            'title': (card or {}).get('title') or (_title(root['name'], core) if not root['error'] else core),
            'kind': (parsed or {}).get('kind') or (card or {}).get('kind'),
            'status': POINTER_NO_LINE if finish else word, 'word': word,
            'finished': word == FINISHED, 'finish': finish,
            'accepts': card_verdict(card) == 'done' and not ((card or {}).get('owed') or {}).get('items'),
            'reopened': bool(line and line.get('state') == 'reopened'),
            'archived': root['archived'], 'pointer': (parsed or {}).get('pointer'),
            'parent_id': root.get('parent_id'), 'owed': ((card or {}).get('owed') or {}).get('items') or [],
            'error': root['error'], 'detail': root['detail'], 'as_of': clock()})
    return rows


# @beacon[
#   id=opc-history@oc_seal_status.seal_notes,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=The hourly seal-note check over sealed programs: read each index line's seal note (else the root pointer's) and its root; ok, missing (live root: Ask a Manager) or lost (archived root: Seal again), and whether the note is archived so an Unseal will refuse.,
# ]
async def seal_notes(entries: dict, wf, *, clock=time.time) -> list[dict]:
    """entries: oc_seal_ledger.read(). One row per core: {core, seal, state: ok|missing|lost|unknown, note_archived}."""
    rows = []
    for core, entry in entries.items():
        root = await read_root(wf, f'[ap:{core}]')
        seal = entry.get('seal') or (parse_root(root['note'])['pointer'] if not root['error'] else None)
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


def _seal_state(note: str) -> str | None:
    from oc_common import extract_yaml_block
    block = extract_yaml_block(unescape(note), 'program_seal') or {}
    return (block.get('program_seal') or {}).get('state')


# @beacon[
#   id=opc-history@oc_seal_status.sealed_now,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Is the program sealed now? The index (reopened cores dropped) says so, or the root pointer's note says state sealed; a pointer whose note cannot be read is unknown. The seal's state, never the pointer's presence, so a reopened program can always resume. Used by resume refusals, seat warnings and oc.sh view.,
# ]
async def sealed_now(core: str, root_note: str | None, read_note) -> tuple[str, str]:
    """→ ('sealed' | 'open' | 'unknown', why). read_note(handle) → (name, note), e.g. Workflowy.read_note."""
    entry = oc_seal_ledger.read().get(core)
    if entry:
        return 'sealed', f"sealed {entry.get('outcome', 'completed')} in the seal index ({entry.get('seal') or 'no handle'})"
    pointer = parse_root(root_note)['pointer'] if root_note else None
    if not pointer:
        return 'open', 'no index line and no root pointer'
    try:
        _, note = await read_note(pointer)
    except Exception as error:  # noqa: BLE001
        return 'unknown', f'the root points at seal {pointer}, which could not be read ({str(error)[:120]})'
    state = _seal_state(note)
    if state == 'sealed':
        return 'sealed', f'the root points at seal {pointer}, which says state: sealed'
    return 'open', f'the root points at seal {pointer}, which says state: {state}'


def known_cores() -> set[str]:
    """Every program core the Library knows: History's program units, program ★ and cards."""
    import re
    import oc_history_settings
    cores: set[str] = set()
    settings = oc_history_settings.load()
    try:
        import oc_history
        con = oc_history.open_archive(settings.archive_path, readonly=True)
        try:
            cores |= {row[0] for row in con.execute(
                "SELECT DISTINCT program_core FROM units WHERE kind='program' AND program_core IS NOT NULL")}
        finally:
            con.close()
    except Exception:  # noqa: BLE001 — an absent archive leaves stars and cards
        pass
    try:
        from oc_pins import SessionPins
        cores |= {key.split(':', 1)[1] for key in SessionPins().all() if key.startswith('program:')}
    except Exception:  # noqa: BLE001
        pass
    try:
        from program_cards import ProgramCards
        cores |= set(ProgramCards().all())
    except Exception:  # noqa: BLE001
        pass
    return {core for core in cores if isinstance(core, str) and re.fullmatch(r'[A-Z0-9]{6}', core)}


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
#   id=opc-history@oc_seal_status.unsealed,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=oc.sh seal --unsealed: every program the Library knows minus the sealed index, scanned for status, each row with its session ★ count (Seal all's preview); --under keeps roots beneath the given handles (resolved by cached reads) and warns when the seals Dock sits beneath one, since an export would take every archived program's seal with it.,
# ]
async def unsealed(wf, under=(), *, seals_dock=None) -> dict:
    """The listing's JSON: {schema, action: list, ok, as_of, programs, warnings}."""
    from program_cards import ProgramCards
    cores = sorted(known_cores() - set(oc_seal_ledger.read()))
    cards = ProgramCards().all(cores)
    rows = await scan(cores, wf, cards=cards)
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
    return {'schema': 1, 'action': 'list', 'ok': True, 'as_of': time.time(), 'programs': rows,
            'warnings': warnings}
