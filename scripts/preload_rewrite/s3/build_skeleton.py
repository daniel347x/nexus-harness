"""Generate the shadow skeleton's ETCH payload (s3/work/skeleton_etch.json) from the mapping.
    python3 -I s3/scripts/build_skeleton.py
Every node's note holds only its source map: what goes there, by coordinates. Nodes cite each other by outline
code; the codes resolve in the 🔗 Handle map node and s3/handles.jsonl."""
import collections, json, os, sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
S3 = os.path.join(ROOT, 's3')
sys.path.insert(0, os.path.join(S3, 'scripts'))
from nodes import NODES, LIVE_AT_ACT  # noqa: E402

M = [json.loads(l) for l in open(os.path.join(S3, 'mapping.jsonl'), encoding='utf-8')]
S = json.load(open(os.path.join(S3, 'node_summary.json'), encoding='utf-8'))
FZ = collections.Counter(json.loads(l)['destination'] for l in open(os.path.join(S3, 'frozen_destinations.jsonl'), encoding='utf-8'))
DEV = '/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/conductor-preload-VSDYWR'

RULED = {  # new or changed text the ruling, the musts and the outline put on each node
    'A1': ['the model line: your ignition ends ` Your model: ‹family› (‹model id›, ‹variant›); harness: ‹Claude Code | OpenCode›.`; read the block listed for them; a model with no block reads the core alone; a missing or unknown stamp keeps today\'s frontier authority (no refusal, no demotion)',
           'Dan\'s rule, verbatim: *"if there\'s any debate, ambiguity, or confusion about any of the rules, please read the rationale to learn how better to apply it."*',
           'the read list, batched (S2a C14): call 1 INIT; call 2, one parallel batch, every other A node with the program\'s ConductorState, root note (guarded, never `max_lines: 0` on a resume: C13) and StageConfiguration; call 3 what those name (SkyView, this session\'s Briefs, required clauses\' start-time parts, the handoff\'s optional `next_reads:`)',
           'behaviour change 8: "load the full toolkit; do not economize" becomes "read the core; read each page when its act arrives"; full reads the human asks for stay pre-authorized',
           'ruling item 5: read 5 no longer names the catalogue [ap:QZHOPS] as an every-session read; §5 step 2 says an absent key means its bundle\'s default and a key you cannot place is in [ap:QZHOPS]',
           'Dan\'s map-loading wording ([ap:CAXHMP], to-do [ap:710K01] §4) wherever INIT loads a map',
           'a required conductor clause (StageConfiguration `required_conductor_worker_clauses`) binds the whole session; read the part its reading line names for the start with the batch, and its body when its act arrives (behaviour change 8)'],
    'A4a': ['the handoff block\'s schema and the lean-state duty move to C-HANDOFF (behaviour change 2; `next_reads:`, behaviour change 9); the YAML keeps naming every key a script reads (keep_writable, active_scopes)'],
    'A4b': ['behaviour change 8 (as A1)', 'at your context target, a stopping HALT or a final stop: read C-HANDOFF (Q4)'],
    'A5': ['opens: *a model with its own block reads that block instead of this section* (shape §5 S3)',
           'behaviour change 3: ask the Manager before halting wherever a rule says "HALT and ask"; HALT only what the Manager cannot settle; Dan\'s reserved decisions and the unconditional HALTs (history_invalid) unchanged',
           'behaviour change 5: sizing a chunked chain that fits within scope is the Conductor\'s call; a work order that reads as more than one chain\'s work is Dan\'s',
           '274\'s rider, verbatim or stronger: the test-analyst rule (45-032, 07-204, 33-114) and the Universal Brief Template\'s support and reshape grants (33-011, 33-029, 33-136)',
           'nothing new restricts the Conductor or makes it halt more (SkyView)'],
    'A5d': ['ruled: draft it now from [ap:U7BAYP] §4: the closed list of decisions a DeepSeek Conductor always asks about, each with its route, and a clerk\'s posture; no new DECISION fields; read instead of A5 by a DeepSeek-stamped Conductor; two DeepSeek replay episodes at S4'],
    'A6': ['the copies in INIT, DISPATCH SCHEMA and the BLOCK INDEX collapse into it (outline)', 'behaviour change 1 is NO: the closure test still runs on every child seen (X01 not adopted)'],
    'A7': ['must 1: DISPATCH SCHEMA (C-DISPATCH) before writing ANY note that carries a `dispatch:` block, a prompt author\'s `prompt_for` included; the roster and the clause table (B) in the same call as the first worker socket of any kind (Q3)',
           'behaviour change 10: GPT Conductors get the Fast-vs-ordinary Sol rule (today only in the Claude Code base, B1-223)',
           'Program Seal admission before every execution dispatch (the INDEX quotes the state table)'],
    'A8': ['behaviour change 11: a RECON whose report goes to the human is tagged #prog-human by the worker; the return check catches a miss',
           'the Navigator text stays in the core (~3K; ruling item 1)', 'after a unit that changed mapped source: one map refresh, by you (C-MAPREF for the procedure)'],
    'A9': ['seeding, registration mechanics and outside reading move to C-PIDETAIL'],
    'A11': ['must 3: stays in the core, where every Conductor, Claude included, reads it before writing a GPT worker\'s prompt; never a GPT-only block'],
    'A12': ['ruling item 5: §3\'s vocabulary becomes the term index (s3/term_index.md, 64 terms with per-term homes) joined by the policy-key map (s3/sc_keyword_map.md); the three unique entries move to their homes (C-PMAP, C-RECIPES)',
            'behaviour change 6: KEY\'s "only when choices are left to it" is updated (every worker on a mapped project gets the map by default); the entry moves to C-PMAP'],
    'A13': ['one line per page read later: what it is, the words that name it, the act that calls for it, its handle (s3/act_index.md); the outline\'s recognition sections',
            'must 2: the recipe lines quoted verbatim (DECISION, REMEDIATION CHAIN, PROGRAM SEAL): restore what S2b trimmed so quote and source match exactly',
            'ruling item 5: the catalogue leaves the "still required reads" line (17:14), with S1\'s noted line-14 inconsistency (BOOTSTRAP and SNAPSHOT MAP called unconditional)',
            'Dan\'s map-loading wording in the Code line ([ap:CAXHMP])'],
    'A14a': ['ruling item 5: changes with INIT\'s read list (06:1 calls the catalogue a bootstrap schema)'],
    'A14b': ['ruling item 5: the Toolkit root note changes with INIT\'s read list (its line 21 names the catalogue among the reads)'],
    'B15': ['outline: absorbs the role-manual shelves a780c082 685c9469 and CONDUCTOR GUIDANCE b51a72c2 (their root notes become one-line signposts at S5); still the one source of truth for roles; (unsure: each row\'s dispatch-contract half could join C-DISPATCH)'],
    'B16': ['outline: the nine columns, one row per clause with its guidance page; the FOR WORKER CLAUSES subshelf 6f1c8821 folds in (its root note becomes a signpost)'],
    'C-DISPATCH': ['ruling item 5: check 7 says what `commit_drift.inspect_at_newer_head: conductor-logged` permits', 'its roster moves to B15, its §Continuation to A8; its trigger is must 1'],
    'C-PMAP': ['behaviour change 6: every worker on a mapped project gets the Project Map by default', 'Dan\'s map-loading wording: §2.1 step 1 and §4 pass the map as `{"dock": …}` ([ap:710K01] §1–§2)', 'the glossary\'s unique PROJECT MAP · SLICE CATALOG entry lands here (03-100)'],
    'C-MAPREF': ['behaviour change 3 applies to its HALTs (ask the Manager first)'],
    'C-DECISION': ['behaviour change 4: "at 25% context, stop the turn and wait" becomes "at any context level"', 'behaviour change 5 (sizing) and 3 (ask first) in the HALT table'],
    'C-CHAIN': ['behaviour change 3 applies to its HALTs'],
    'C-SCMAN': ['ruling item 5: restatements of rules whose home is read at the same act are deleted, each key keeping its one-line definition and a pointer; the ⚖️ section moves to C-AUDITG with a pointer line left where it was; [ap:QZHOPS] and the ⚖️ title stay findable',
                '12-114 "read in full at every session start" becomes "binding every session; read as its own reading line says" (behaviour change 8)'],
    'C-AUDITG': ['ruling item 5: same title as today\'s section, with what `audit_bar` means; read at the session\'s first audit dispatch or first AMEND; the Manager reads it at every seeding (`adee3c89` line 469)'],
    'C-PIDETAIL': ['PROGRAM INTERFACE §1\'s "the StageConfiguration catalogue [ap:QZHOPS] in full" adds "with its ⚖️ child" ([ap:98R9CG])'],
    'C-FORKS': ['keeps SEATS\' AP-ID (every program lists [ap:H7FOFB] as a required conductor clause); §0–§1 are no longer read every session: the instance\'s entry binds, the reading line says when (behaviour change 8); behaviour change 3 applies to its HALTs'],
    'C-SEATBASE': ['split from SEATS (§2–§4, §5\'s base rules, §6); behaviour change 3 applies to its HALTs'],
    'C-HANDOFF': ['outline: from INIT §7–§8 and ConductorState\'s handoff: block', 'behaviour change 2: at handoff move superseded history to a separate page, keeping every key a script reads (S2a X02)', 'behaviour change 9: an optional `next_reads:` line (a hint only)', 'reads with it: CONDUCTOR REPORT [ap:USCX03] (live) and DEVELOPMENT ARTIFACTS (C-ARTIFACTS)'],
    'C-HUMAN': ['behaviour change 7: one wording for the resume offer to a human who is present', 'from INIT Freeform, Demeanor and PROCEED HERE §2, §10'],
    'C-SEED': ['from INIT §3–§4: the one fallback question, the path vocabulary, BOOTSTRAP with the human'],
    'C-RECIPES': ['the glossary\'s unique entries go to their live recipe pages at S5: LOCK · SPEC-SET AUDIT · WAYPOINT → SPEC LINEAGE [ap:J6Q9QZ], SPEC-SET AUDIT [ap:UE3F18], UNIT [ap:OQZPRN]; CONSENSUS form 1 / form 2 → CONSENSUS [ap:NY7YRI]'],
    'C-TESTS': ['the test-analyst rule is also in A5, verbatim (274\'s rider)'],
    'A3L': ['outline correction: R8\'s Ledger detail is a deferred part, so its own node (read before the first Ledger item); A3 keeps R8\'s one line'],
    'C-TETHER': ['outline correction: tether receipts fire at returns and at handoffs and belong to neither module alone'],
}


def note_for(code):
    n = NODES[code]
    rows = [m for m in M if m['node'].replace('.R', '') == code]
    s = S.get(code, {})
    live = n['live']
    head = [f"**Skeleton (S3 leg 1): this note holds only the source map.** A drafter replaces it with the page.",
            f"- Shadows: {'a new page' if live == 'new' else live}{(' · nests under ' + n['parent']) if n['parent'] else ''}",
            f"- Read: {n['trigger']}",
            f"- Rows: {s.get('rows', 0)} · today {round(s.get('tokens', 0))} → expected {round(s.get('expected', 0))} Opus "
            f"(+{round(s.get('why_tokens', 0))} rationale) · tier-1 rules {s.get('rules_t1_dest', 0)} · tier-2 {s.get('rules_t2_dest', 0)} · frozen grammars {FZ.get(code, 0)}",
            f"- Check a draft: `python3 -I s3/check_node.py --node {code} --text ‹draft›` in `{DEV}` (`--list` prints the checklist)",
            "- Codes (A1, C-DISPATCH, …) resolve in 🔗 Handle map; coordinates are `NN:lines` of S0's snapshot `snapshot/NN_….md`; S2b's drafts `s2b/NN_….runtime.md` are the starting text."]
    out = head + ['']
    if RULED.get(code):
        out += ['## Ruled or new text that lands here'] + [f'- {x}' for x in RULED[code]] + ['']
    car = [m for m in rows if m['fate_class'] in ('core', 'module') and not m['node'].endswith('.R')]
    mer = [m for m in rows if m['fate_class'] == 'merged']
    why = [m for m in rows if m['node'].endswith('.R')]
    if car:
        out.append('## Carries (by coordinates)')
        for m in car:
            j = f" — ⚑ {m['reason']}" if m['exception'] else ''
            out.append(f"- `{m['file'][:2]}:{m['lines'][0]}-{m['lines'][1]}` {m['id']} · {m['title']} ({m['tokens_opus']}){j}")
        out.append('')
    if mer:
        out.append('## Merged here (a pointer or term line only; the rule lives at its home)')
        for m in mer:
            out.append(f"- `{m['file'][:2]}:{m['lines'][0]}-{m['lines'][1]}` {m['id']} · {m['title'][:110]} → home {', '.join(m['merged_into']) or '(this node)'}")
        out.append('')
    if why:
        out.append('## To the Rationale child')
        for m in why:
            out.append(f"- `{m['file'][:2]}:{m['lines'][0]}-{m['lines'][1]}` {m['id']} · {m['title'][:110]}")
        out.append('')
    return '\n'.join(out)


MAN = {p['file'][:2]: p['title'] for p in json.load(open(os.path.join(ROOT, 'snapshot/manifest.json'), encoding='utf-8'))['pages']}
TITLE_FILE = {'A1': '01', 'A2': '02', 'A3': '05', 'A4a': '13', 'A4b': '14', 'A9': '15', 'A10': '16', 'A11': '30', 'A12': '03',
              'A13': '17', 'A14a': '06', 'B16': '08', 'C-QUICK': '32', 'C-DISPATCH': '07', 'C-AUTHOR': '44', 'C-FORKS': '22',
              'C-SEATSHELF': '35', 'C-SNAPMAP': '24', 'C-HELPERS': '36', 'C-RECONSHELF': '37', 'C-PMAP': '29', 'C-BSR': '20',
              'C-MAPREF': '21', 'C-TESTS': '45', 'C-DECISION': '28', 'C-CHAIN': '27', 'C-CONSOL': '25', 'C-BOOT': '23',
              'C-PROGRAM': '26', 'C-SCMAN': '12', 'C-ORG': '04', 'C-TODO': '31', 'C-SEEDROUNDS': '38', 'C-FACETS': '39',
              'C-SEAL': '46', 'C-ARTIFACTS': '43', 'C-FAIL': '41'}
DOCK_ROOTS = {'A14a', 'C-SEATSHELF', 'C-HELPERS', 'C-RECONSHELF', 'C-SEEDROUNDS', 'C-FACETS'}


def title(code):
    """Existing pages keep their live titles (trailing #tags dropped: a shadow copy must not join the live slices or Docks)."""
    if code == 'A14b':
        return '🧭 Program Conductor Toolkit (root note)'
    f = TITLE_FILE.get(code)
    if not f:
        return NODES[code]['title']
    t = ' '.join(w for w in MAN[f].split() if not w.startswith('#'))
    return t + (' (root note)' if code in DOCK_ROOTS else '')


def page(code, children=()):
    kids = list(children) + [dict(name='Rationale', note=f"Placeholder (S3 leg 1). The why of {NODES[code]['title']}, under the page's own headings: read it when a rule is debated, ambiguous or confusing (Dan's rule, verbatim in INIT).")]
    return dict(name=title(code), note=note_for(code), children=kids)


A_GROUP = dict(name='A · Always read (the core)', note=(
    'Read at every start: call 1 INIT; call 2, one parallel batch, every other page here with the program\'s ConductorState, root note (guarded) and StageConfiguration; call 3 what those name. '
    'A6 · 📚 History you may inherit lives under CONSOLIDATION (group C), its eventual live parent; A5, A7, A8 and the Seed, Human-present, Handoff and Tether modules live under INIT.'),
    children=[
        page('A1', [page('A5', [page('A5d')]), page('A7'), page('A8'), page('C-SEED'), page('C-HUMAN'), page('C-HANDOFF'), page('C-TETHER')]),
        page('A2'), page('A3', [page('A3L')]), page('A4a'), page('A4b'), page('A9', [page('C-PIDETAIL')]), page('A10'),
        page('A11'), page('A12'), page('A13'), page('A14a'), page('A14b')])
B_GROUP = dict(name='B · The first-worker batch', note="Read in the same call as the session's first worker socket of any kind (ruling, Q3), with QUICK WORKER guidance when that socket is a quick worker's.",
               children=[page('B15'), page('B16')])
C_CODES = ['C-QUICK', 'C-DISPATCH', 'C-AUTHOR', 'C-FORKS', 'C-SEATSHELF', 'C-SNAPMAP', 'C-HELPERS', 'C-RECONSHELF', 'C-PMAP',
           'C-BSR', 'C-MAPREF', 'C-TESTS', 'C-DECISION', 'C-CHAIN', 'C-CONSOL', 'C-RECIPES', 'C-BOOT', 'C-PROGRAM', 'C-SCMAN',
           'C-ORG', 'C-TODO', 'C-SEEDROUNDS', 'C-FACETS', 'C-SEAL', 'C-ARTIFACTS', 'C-FAIL', 'C-MAINT']
CHILDREN = {'C-FORKS': ['C-SEATBASE'], 'C-CONSOL': ['A6'], 'C-SCMAN': ['C-AUDITG']}
live_lines = '\n'.join(f'- {k} — {v}' for k, v in LIVE_AT_ACT.items())
C_GROUP = dict(name='C · Read at its act', note=(
    'Each page is reached through its INDEX line (A13) and read when its act comes; a session reads only its own acts\' pages.\n\n'
    'Read live, not rewritten (cited by live handle): UNIVERSAL BRIEF TEMPLATE [ap:CDRDBM] and PRE-PASS AND FORKS [ap:EVN89Y] (Dan\'s own Brief Templates; their rider lines are quoted in A5), and:\n' + live_lines),
    children=[page(c, [page(k) for k in CHILDREN.get(c, [])]) for c in C_CODES])
ROOTNODE = dict(name='🧭 Shadow Toolkit · candidate (S3)', note=(
    'The shadow candidate of the rewritten Program Conductor Toolkit, built from Dan\'s Outline v1 [ap:IADTLB] under the HALT 1 ruling [ap:H9PBWE]. '
    'Leg 1 laid the skeleton: one node per outline node, each note its source map. Nothing here is live until Dan\'s HALT 2 ruling. '
    'The mapping per node: 📋 Mapping per outline node (beside this node). Files: `' + DEV + '/s3/`.'),
    children=[dict(name='🔗 Handle map · outline code → shadow node → live page', note='Filled after creation (s3/handles.jsonl).'), A_GROUP, B_GROUP, C_GROUP])

os.makedirs(os.path.join(S3, 'work'), exist_ok=True)
json.dump([ROOTNODE], open(os.path.join(S3, 'work/skeleton_etch.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)


def count(n):
    return 1 + sum(count(c) for c in n.get('children', []))


print('nodes', count(ROOTNODE), 'bytes', os.path.getsize(os.path.join(S3, 'work/skeleton_etch.json')))
