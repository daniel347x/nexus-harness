"""S3 leg 1: map every segment of Astra's enhanced S1 table to exactly one outline node.

Mechanical first (mech()): the row's file, disclosure level and category, the outline's structure and the
HALT 1 ruling's structural items. Judgment second: OVERRIDES and SPLITS, each with its reason; every row whose
final placement differs from mech() is logged as an exception. Run from the development root:

    python3 -I s3/scripts/map_segments.py

Writes s3/mapping.jsonl, s3/mapping.md, s3/exceptions.md, s3/node_summary.json, s3/rule_destinations.jsonl,
s3/frozen_destinations.jsonl. Validates: every segment (or split piece) exactly once; every node known.
"""
import collections, glob, json, os, sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
S3 = os.path.join(ROOT, 's3')
sys.path.insert(0, os.path.join(S3, 'scripts'))
from nodes import NODES, ORDER  # noqa: E402

ROWS = [json.loads(l) for l in open(os.path.join(S3, 'inputs/astra/segments.enhanced.jsonl'), encoding='utf-8')]
BYID = {r['id']: r for r in ROWS}

# S2b's measured runtime trims per source page (the outline's size.py basis).
TRIM = {'01': .288, '02': .138, '03': .103, '04': .202, '05': .040, '06': .061, '07': .192, '08': .089, '09': 0, '10': 0,
        '11': .028, '12': .199, '13': .062, '14': .113, '15': .105, '16': .139, '17': .017, '18': 0, '19': 0, '20': .161,
        '21': .205, '22': .082, '23': .114, '24': .166, '25': .173, '26': .211, '27': .341, '28': .24, '29': .208,
        '30': .095, '31': .132, '32': .294, '33': .115, '34': 0, '35': .04, '36': .039, '37': .033, '38': 0, '39': 0,
        '40': 0, '41': 0, '43': 0, '44': .05, '45': .062, '46': .027}

RIDER = {'45-032', '07-204', '33-114', '33-011', '33-029', '33-136'}   # [ap:UUUIIJ], ruling item 2

# ---------------------------------------------------------------- mechanical layer
CORE_L0 = {  # level-0 category -> core node
    'role.posture': 'A2', 'startup.loading': 'A1', 'entry.routing': 'A1', 'resume.reconcile': 'A1',
    'policy.instance': 'A1', 'entry.interface': 'A9', 'entry.registry': 'A9', 'briefs-steers.briefs': 'A9',
    'human.accounts': 'A10', 'human.navigator': 'A8', 'human.report': 'A10', 'human.conversation': 'A2',
    'launch.start-wait': 'A7', 'launch.continuation': 'A8', 'clauses.routing': 'A7', 'code-context.refresh': 'A8',
    'records.grammar': 'A3', 'records.result': 'A3', 'records.program': 'A7', 'records.working-notes': 'A4a',
    'records.examples': 'A12', 'history.reading-set': 'A6', 'history.consolidation': 'A6',
    'decisions.authority': 'A5', 'decisions.record': 'A5', 'decisions.sizing': 'A8', 'decisions.consensus': 'A13',
    'verification.audit': 'A8', 'verification.spec-audit': 'A8', 'verification.closure-audit': 'A10',
    'verification.chains': 'A13', 'verification.implementation': 'A13', 'verification.tests': 'A7',
    'state.dashboard': 'A4a', 'state.context': 'A4b', 'program-shape.pieces': 'A5', 'startup.discovery': 'A13',
    'entry.seal': 'A7',
}
# level-1 categories HALT 1 / the outline keep in the core (Navigator text, ask-before-HALT, continuation,
# worker-launch mechanics, steers and questions, HUMAN-READABLE REPORTING)
CORE_L1 = {'human.navigator': 'A8', 'launch.continuation': 'A8', 'launch.start-wait': 'A7',
           'briefs-steers.steers': 'A9', 'briefs-steers.questions': 'A9', 'human.accounts': 'A10',
           'decisions.authority': 'A5'}
# INIT's own level-1/2 rows by category (INIT's sections dispersing into the outline)
INIT_L1 = {'code-context.maps': 'C-PMAP', 'startup.discovery': 'A13', 'launch.cast-failures': 'C-FAIL',
           'clauses.routing': 'A13', 'verification.bars': 'C-AUDITG', 'light-workers.quick': 'C-QUICK',
           'light-workers.author': 'C-AUTHOR', 'program-shape.test-analyst': 'A5', 'program-shape.spine': 'B15',
           'verification.chains': 'A5', 'state.handoff': 'C-HANDOFF', 'entry.registry': 'C-HANDOFF',
           'history.fidelity': 'A8'}
INIT_L2 = {'human.conversation': 'C-HUMAN', 'entry.bootstrap': 'C-SEED', 'entry.routing': 'C-SEED',
           'state.handoff': 'C-HANDOFF', 'records.tethers': 'C-TETHER', 'dispatch.views': 'C-DISPATCH',
           'dispatch.ticket': 'C-DISPATCH', 'launch.manifest': 'A13', 'startup.discovery': 'A1',
           'launch.start-wait': 'A7', 'decisions.consensus': 'A8'}
FILE_DEFAULT = {'02': 'C-HUMAN', '03': 'A12', '04': 'C-ORG', '05': 'C-DISPATCH', '06': 'A14a', '07': 'C-DISPATCH',
                '08': 'B16', '09': 'B15', '10': 'B15', '11': 'B15', '12': 'C-SCMAN', '13': 'A4a', '14': 'A4b',
                '15': 'C-PIDETAIL', '16': 'A10', '17': 'A13', '18': 'A14b', '19': 'A14a', '20': 'C-BSR',
                '21': 'C-MAPREF', '22': 'C-FORKS', '23': 'C-BOOT', '24': 'C-SNAPMAP', '25': 'C-CONSOL',
                '26': 'C-PROGRAM', '27': 'C-CHAIN', '28': 'C-DECISION', '29': 'C-PMAP', '30': 'A11', '31': 'C-TODO',
                '32': 'C-QUICK', '33': 'C-UBT', '34': 'C-PPF', '35': 'C-SEATSHELF', '36': 'C-HELPERS',
                '37': 'C-RECONSHELF', '38': 'C-SEEDROUNDS', '39': 'C-FACETS', '40': 'B16', '41': 'C-FAIL',
                '43': 'C-ARTIFACTS', '44': 'C-AUTHOR', '45': 'C-TESTS', '46': 'C-SEAL'}
L1_FILE = {'02': 'A2', '05': 'A3', '13': 'A4a', '14': 'A4b', '15': 'A9', '22': 'C-FORKS'}


def fileno(r):
    return 'base' if r['file'].startswith('base/') else r['file'][:2]


def mech(r):
    """(node, basis) from the table's columns, the outline's structure and the ruling's structural items."""
    f, L, c, i, ln = fileno(r), r['disclosure_level'], r['category'], r['id'], r['lines'][0]
    if f == 'base':
        return 'BASE', 'base prompt: measured, not changed (shape §3)'
    if i in RIDER:
        return 'A5', 'ruling item 2: 274 rider, always loaded verbatim or stronger'
    if f in ('06', '19'):
        return 'A14a', 'ruling item 5: BLOCKS root note and its peek stay in the core'
    if f == '18':
        return 'A14b', 'ruling item 5: the Toolkit Dock peek stays in the core'
    if f == '16':
        return ('A10.R' if L == 'why' else 'A10'), 'ruling item 1: HUMAN-READABLE REPORTING whole, always-on'
    if f == '30':
        return ('A11.R' if L == 'why' else 'A11'), 'ruling item 5: NOTHING FOR DAN\'S OWN GOOD in the core'
    if f == '12' and c == 'verification.program-guidance':
        return 'C-AUDITG', 'ruling item 5: the ⚖️ section, with what audit_bar means, becomes its own node'
    if f == '07' and 163 <= ln <= 207:
        return 'B15', 'outline B15: DISPATCH SCHEMA roster becomes the roster page'
    if f == '07' and 230 <= ln <= 239:
        return 'A8', 'outline: DISPATCH SCHEMA §Continuation to the core'
    if f == '25' and (9 <= ln <= 22 or 108 <= ln <= 141):
        return ('A6.R' if L == 'why' else 'A6'), 'outline A6: CONSOLIDATION §1, §4, §5'
    if f in ('09', '10', '11'):
        return 'B15', 'outline B15: the roster absorbs the role-manual shelves and CONDUCTOR GUIDANCE'
    if f in ('08', '40'):
        return 'B16', 'outline B16: the worker-clauses table'
    if f == '03' and L == 'cut':
        return 'A12', 'ruling item 5: the glossary vocabulary becomes the term index'
    if L == 'cut':
        return 'HOME', 'level cut: merged into its home'
    if L == 'why':
        base = INIT_L1.get(c) if f == '01' else FILE_DEFAULT.get(f)
        if f == '01':
            base = CORE_L0.get(c, 'A1')
        if f == '02':
            base = 'A2'
        return base + '.R', 'level why: the page\'s Rationale child'
    if L == '0':
        if f == '05':
            return 'A3', 'level 0: UNIVERSAL RULES'
        if f in ('03', '17', '13', '14', '02'):
            return {'03': 'A12', '17': 'A13', '13': 'A4a', '14': 'A4b', '02': 'A2'}[f], 'level 0: page stays core'
        if f == '15' and c in ('resume.reconcile', 'entry.routing'):
            return 'A9', 'level 0: PROGRAM INTERFACE core'
        return CORE_L0.get(c, 'A1'), f'level 0: core element for {c}'
    if L == '1':
        if f == '01':
            return INIT_L1.get(c, CORE_L1.get(c, 'A13')), f'level 1 (INIT {c}): outline element'
        if c in CORE_L1 and f not in ('28',):
            return CORE_L1[c], f'level 1 kept in the core by HALT 1 / the outline ({c})'
        if f == '28' and c == 'decisions.authority':
            return 'A5', 'level 1: ask-before-HALT kept in the core (behaviour change 3)'
        if f == '05' and c == 'records.ledger':
            return 'A3L', 'level 1: R8\'s Ledger detail moves to its act (outline A3)'
        if f == '22' and 22 <= ln <= 54:
            return 'C-SEATBASE', 'level 1: SEATS §2–§4, the manifest-base part'
        if f == '13' and c == 'state.handoff':
            return 'C-HANDOFF', 'level 1: the handoff block (outline: the Handoff module)'
        if f in L1_FILE:
            return L1_FILE[f], 'level 1: lookup on its page'
        return FILE_DEFAULT[f], 'level 1: lookup on its page (its INDEX line is the summary)'
    if L == '2':
        if f == '01':
            return INIT_L2.get(c, 'C-SEED'), f'level 2 (INIT {c}): act-time module'
        if f == '02':
            return ('A7' if c == 'dispatch.ticket' else 'C-HUMAN'), 'level 2 (PROCEED HERE)'
        if f == '13':
            return ('C-HANDOFF' if c == 'history.sealed' else 'C-BOOT'), 'level 2 (ConductorState)'
        if f == '14':
            return 'C-DISPATCH', 'level 2 (CONTEXT REGIME: a dispatch rule)'
        if f == '22':
            return 'C-SEATBASE', 'level 2: SEATS §6, the manifest grammar'
        return FILE_DEFAULT[f], 'level 2: module at its act'
    raise ValueError(i)


# ---------------------------------------------------------------- judgment layer
# id -> (node, reason[, fate]) ; fate None = derived from the node
OVERRIDES = {
    '01-122': ('A1', 'entry-time fact read with the human_present flag; the outline\'s sizing keeps it in INIT (dedupe with A2 §9 and A5 "no-human is not autonomy" while drafting)'),
    '01-139': ('A1', 'same: where the conversation goes at the start is entry classification'),
    '01-158': ('A1', 'resume step 2 (StageConfiguration via its pointer); it also carries the ruled absent-key line (ruling item 5)'),
    '01-159': ('A1', 'resume step 3 (inspect each scope by tool) stays a resume step; the closure test it runs is A6\'s. X01 ruled NO: unchanged'),
    '01-168': ('A7', 'tag-at-creation fires whenever the Conductor creates a node, chiefly sockets: "tag what you create" (A7); the tag family itself is A9\'s'),
    '01-206': ('A8', 'step 5b of the return loop (apply the routing row)'),
    '01-207': ('A8', 'step 6 of the return loop; the state duty itself is A4a\'s'),
    '01-208': ('A8', 'step 7 of the return loop every return runs (recipe → roster → agent → node); Astra level 2'),
    '01-214': ('A8', 'a row of the one routing table (A8); the owed-FINAL rule itself is A6\'s'),
    '01-224': ('A8.R', 'a worked example of A8\'s routing table: examples go to the Rationale child'),
    '03-021': ('A5', 'authority statement (L1 C/H rows, the editorial carve-out, the one standing exception) gathered into the one authority section (shape §5 S3); KEY keeps the marks'),
    '03-023': ('A12.R', 'example rows of the writer marks: examples go to the Rationale child'),
    '03-067': ('A13', 'a read trigger (the convention page [ap:2NP68Q] before writing an example): an INDEX line'),
    '03-100': ('C-PMAP', 'one of the glossary\'s three unique entries: moves to its home (ruling item 5); behaviour change 6 updates its "only when choices are left to it"'),
    '03-121': ('C-RECIPES', 'unique glossary entries LOCK · SPEC-SET AUDIT · WAYPOINT: move to their recipe pages (ruling item 5)'),
    '03-135': ('C-RECIPES', 'unique glossary entry CONSENSUS form 1 / form 2: moves to the CONSENSUS recipe (ruling item 5)'),
    '07-217': ('C-DISPATCH', 'check 8 is a dispatch-field check; the authority rule it applies is A5\'s'),
    '07-220': ('A8', 'check 11 is a return check (the 🗣️ child); behaviour change 11 lands here'),
    '07-223': ('C-DISPATCH', 'check 14 is a dispatch check; the HOW-never-WHAT rule itself is A9\'s'),
    '08-014': ('A7', 'the duty "read every REQUIRED-for-conductor clause whose condition holds" stays in the core (S2a C06 keep_core 08:10-20); the table moves to B16'),
    '08-015': ('A7', 'the duty "REQUIRED-for-worker clauses go in unasked" stays in the core (S2a C06 keep_core)'),
    '08-068': ('C-MAINT', 'Toolkit maintenance (adding a worker clause)'),
    '11-009': ('C-MAINT', 'Toolkit maintenance (what a guidance page holds)'),
    '11-011': ('C-MAINT', 'Toolkit maintenance (adding a guidance page)'),
    '11-023': ('B16', 'the per-clause guidance subshelf pointer belongs with the clause table'),
    '40-009': ('C-MAINT', 'Toolkit maintenance (adding a clause guidance page)'),
    '12-127': ('C-TESTS', 'the tests key\'s detail is needed when composing a test plan: merged into TESTS guidance (read at the same act); the catalogue keeps its one line', 'merged', ['45-026']),
    '12-117': ('C-SEATSHELF', 'the seats key\'s routing rule is stated by the SEATS subshelf (35-007), read at the first seat; the catalogue keeps its one line', 'merged', ['35-007']),
    '01-187': ('A3L', 'restates R8 (Ledger), whose detail moves to its act', 'merged', ['05-061']),
    '01-204': ('A3L', 'restates R8 (Ledger), whose detail moves to its act', 'merged', ['05-061']),
    '15-001': ('A1', 'restates INIT\'s quick-program redirect (01-001)', 'merged', ['01-001']),
    '12-263': ('C-SCMAN', 'the quick-program redirect is stated in the core by 01-001 (same duplicate group); the catalogue paragraph is read at a quick program\'s promotion (ruling item 5)'),
    '13-036': ('C-HANDOFF', 'the archive-cut keys (keep_writable, active_scopes) matter when ConductorState is pruned, which behaviour change 2 puts at the handoff; the YAML (A4a) keeps naming them'),
    '14-013': ('C-DISPATCH', 'restates check 9 (no context numbers in a dispatch)', 'merged', ['07-218']),
    '15-150': ('A9', '"workers never read briefs" binds every prompt, quick ones included; 140 tokens'),
    '17-069': ('A6', 'outline A6: the BLOCK INDEX\'s CONSOLIDATION quotes collapse into A6, which is core'),
    '17-072': ('A6', 'outline A6: the BLOCK INDEX\'s CONSOLIDATION quotes collapse into A6'),
    '17-092': ('A6', 'outline A6: the UNIT-row handoff quote (owed at CERTIFIED) collapses into A6'),
    '25-118': ('A6.R', 'two worked snapshots of §4: examples go to the Rationale child'),
    '26-001': ('C-PROGRAM', 'PROGRAM\'s title and vocabulary; the vocabulary\'s core home is PROGRAM INTERFACE\'s (15-005)'),
    '26-013': ('C-PROGRAM', 'PROGRAM\'s restatement of the interface rule whose home (A9) is core'),
    '28-049': ('C-DECISION', 'one row of the full HALT table, read at the first verdict return, DECISION or HALT question, where a consensus disagreement surfaces; A5 carries the table in summary'),
    '30-009': ('A11', 'kept in the runtime against the outline\'s sizing: §1 is read by GPT workers themselves, and its "why you, by name" is part of the warning that counters their failure'),
    '33-142': ('A5', 'the reshape grant\'s reporting duty (which pieces ran, changed and why), carried with the rider verbatim'),
    '46-037': ('C-SEAL', 'the Admission state table is quoted verbatim in the INDEX (17-059) as today; its home page stays at its act'),
}

# id -> list of (suffix, (a, b), node, reason, fate or None, rule-ids for this piece or None)
SPLITS = {
    '01-009': [('a', (9, 12), 'A13', 'Project Maps heading and heads-up: the INDEX\'s Code recognition line (with Dan\'s map-loading wording [ap:CAXHMP])', None, []),
               ('b', (13, 13), 'C-PMAP', 'what a Project Map is: restates PROJECT MAP §1 (29-011)', 'merged', []),
               ('c', (14, 22), 'A13', 'the three "you are handed a map" conditions stay recognition cues in the core (INDEX Code line)', None, None)],
    '03-083': [('a', (83, 83), 'C-AUDITG', 'what audit_bar means moves with the ⚖️ section (ruling item 5)', None, None),
               ('b', (84, 85), 'A12', 'AUDIT CHALLENGE REVIEWER and STEERING · navigator_pause: term-index lines; definitions live in B15 (07-192) and A8 (01-066)', 'merged', [])],
    '22-104': [('a', (104, 108), 'C-SEATBASE', 'manifest-base rules (§5 first part)', None, None),
               ('b', (109, 113), 'C-FORKS', 'shared seat operations (helpers are not yours; copy ids; busy is not hung): every seat and fork', None, None)],
}
SPLIT_RULES = {  # rule id -> piece suffix, where a split row's rules divide
    '03-083': {'a': ('audit', 'bar', 'practical', 'existing'), 'b': ('challenge', 'navigator_pause', 'steering', 'Steer')},
    '22-104': {'a': ('base', 'create', 'snapshot', 'manifest'), 'b': ('helper', 'id', 'curl', 'busy', 'proxy', 'seat stays', 'follow-up')},
}

# ---------------------------------------------------------------- snapshot lines (for split token shares)
SNAP = {}
for p in glob.glob(os.path.join(ROOT, 'snapshot', '*')):
    if os.path.isfile(p):
        SNAP[os.path.basename(p)] = open(p, encoding='utf-8').read().split('\n')


def piece_share(r, a, b):
    lines = SNAP[r['file']]
    tot = sum(len(lines[k - 1]) + 1 for k in range(r['lines'][0], r['lines'][1] + 1))
    part = sum(len(lines[k - 1]) + 1 for k in range(a, b + 1))
    return part / tot if tot else 0


def homes_of(r):
    """Home segment ids of the row's duplicate groups (excluding itself), in group order."""
    out = []
    for d in r['evidence'].get('duplicate_homes') or []:
        for h in d.get('home') or []:
            if h != r['id'] and h in BYID and h not in out:
                out.append(h)
    return out


def sc_merge_home(r):
    """Ruling item 5: a StageConfiguration manual restatement whose home is outside the manual."""
    if fileno(r) != '12' or r['disclosure_level'] == '0':
        return None
    roles = [d.get('role') for d in (r.get('duplicate') or [])]
    if not roles or 'home' in roles:
        return None
    outside = [h for h in homes_of(r) if not h.startswith('12-')]
    core = [h for h in outside if NODES.get(mech(BYID[h])[0].replace('.R', ''), {}).get('level') == 0]
    return (core or outside or [None])[0]


# ---------------------------------------------------------------- build
def fate_of(node, explicit=None):
    if explicit:
        return explicit
    if node.endswith('.R'):
        return 'rationale'
    if node == 'BASE':
        return 'untouched'
    lvl = NODES[node]['level']
    if lvl == 0:
        return 'core'
    if node in ('C-UBT', 'C-PPF'):
        return 'module (live page, unchanged)'
    return 'module'


entries = []
for r in ROWS:
    pieces = SPLITS.get(r['id'])
    if pieces:
        for suf, (a, b), node, reason, fate, ruleids in pieces:
            entries.append(dict(src=r, id=r['id'] + suf, parent_id=r['id'], lines=[a, b],
                                share=piece_share(r, a, b), node=node, fate_x=fate, reason=reason,
                                mech_node=mech(r)[0], mech_basis=mech(r)[1], split=True,
                                merged_into=['29-011'] if r['id'] + suf == '01-009b' else []))
        continue
    node, basis = mech(r)
    e = dict(src=r, id=r['id'], parent_id=None, lines=list(r['lines']), share=1.0, node=node, fate_x=None,
             reason=None, mech_node=node, mech_basis=basis, split=False)
    if r['id'] in OVERRIDES:
        ov = OVERRIDES[r['id']]
        e['node'], e['reason'] = ov[0], ov[1]
        if len(ov) > 2:
            e['fate_x'] = ov[2]
        if len(ov) > 3:
            e['merged_into'] = ov[3]
    entries.append(e)

# second pass: cut rows -> their home's node; StageConfiguration restatements -> their home's node
final_node = {e['id']: e['node'] for e in entries}
for e in entries:
    r = e['src']
    if e['node'] == 'HOME':
        hs = homes_of(r)
        e['merged_into'] = hs[:1]
        e['node'] = final_node.get(hs[0], 'A13') if hs else 'A13'
        e['fate_x'] = 'merged'
        e['mech_node'] = e['node']
        e['mech_basis'] = f"level cut: merged into its home {hs[0] if hs else '(no home: INDEX line)'}"
    elif not e['split'] and r['id'] not in OVERRIDES and e['mech_basis'].startswith('level') and sc_merge_home(r):
        h = sc_merge_home(r)
        hn = final_node.get(h)
        if hn and not hn.startswith('C-SCMAN'):
            e['node'] = e['mech_node'] = hn
            e['fate_x'] = 'merged'
            e['merged_into'] = [h]
            e['mech_basis'] = f'ruling item 5: a catalogue restatement whose home {h} is read at the same act; the key keeps one line'
    if fileno(r) == '03' and r['disclosure_level'] == 'cut' and not e['split']:
        e['fate_x'] = 'merged'
        e['merged_into'] = homes_of(r)
    final_node[e['id']] = e['node']

# ---------------------------------------------------------------- validate
seen = collections.Counter(e['parent_id'] or e['id'] for e in entries if not e['split'])
pieces = collections.Counter(e['parent_id'] for e in entries if e['split'])
errors = []
for r in ROWS:
    n = seen.get(r['id'], 0) + (1 if pieces.get(r['id']) else 0)
    if n != 1:
        errors.append(f'{r["id"]}: mapped {n} times')
for e in entries:
    base = e['node'][:-2] if e['node'].endswith('.R') else e['node']
    if base not in NODES:
        errors.append(f'{e["id"]}: unknown node {e["node"]}')
for pid, ps in SPLITS.items():
    r = BYID[pid]
    cov = sorted(k for _, (a, b), *_ in ps for k in range(a, b + 1))
    if cov != list(range(r['lines'][0], r['lines'][1] + 1)):
        errors.append(f'{pid}: split pieces do not tile {r["lines"]}')
if errors:
    print('\n'.join(errors))
    sys.exit(1)


# ---------------------------------------------------------------- outputs
def tok(e):
    return e['src']['tokens']['opus'] * e['share']


def expected(e):
    f = fileno(e['src'])
    fate = fate_of(e['node'], e['fate_x'])
    if fate == 'merged':
        return 15.0 if e['node'] == 'A12' else 0.0   # a term-index line, or nothing
    if f == 'base':
        return tok(e)
    return tok(e) * (1 - TRIM.get(f, 0))


# within-core restatement estimate (the outline's basis): half of every non-largest accidental duplicate in a core node
core_entries = [e for e in entries if NODES.get(e['node'], {}).get('level') == 0 and fate_of(e['node'], e['fate_x']) == 'core']
groups = collections.defaultdict(list)
for e in core_entries:
    for d in e['src'].get('duplicate') or []:
        if d.get('status') == 'accidental':
            groups[d['group']].append(e)
dedup = collections.Counter()
seen_ids = set()
for g, es in groups.items():
    if len(es) < 2:
        continue
    es = sorted(es, key=lambda x: -tok(x))
    for x in es[1:]:
        if x['id'] in seen_ids:
            continue
        seen_ids.add(x['id'])
        dedup[x['id']] = 0.5 * tok(x)

out = []
for e in entries:
    r = e['src']
    fate = fate_of(e['node'], e['fate_x'])
    acts = [a['id'] for a in r['evidence'].get('acts') or []]
    cuts = sorted({c['cut_id'] for c in r['evidence'].get('s2a_cuts') or []})
    t1 = sum(1 for x in r.get('rules') or [] if x['tier'] == 1)
    t2 = sum(1 for x in r.get('rules') or [] if x['tier'] == 2)
    rec = dict(id=e['id'], parent=e['parent_id'], file=r['file'], lines=e['lines'], title=r['title'],
               tokens_opus=round(tok(e)), expected_opus=round(max(0.0, expected(e) - dedup.get(e['id'], 0))),
               node=e['node'], fate=fate if fate not in ('module', 'module (live page, unchanged)') else f"{fate} · {NODES[e['node'].replace('.R', '')]['trigger']}",
               fate_class=fate.split(' ')[0], merged_into=e.get('merged_into') or [],
               reason=e['reason'] or e['mech_basis'], basis='judgment' if (e['reason'] and not e['split']) or e['split'] else 'mechanical',
               mech_node=e['mech_node'], exception=(e['node'] != e['mech_node']) or e['split'],
               astra_level=r['disclosure_level'], category=r['category'], needed_when=r['needed_when'],
               s2a_cuts=cuts, acts=acts, tier1=t1, tier2=t2, confidence=r['confidence'],
               split_note=r.get('split_note'))
    out.append(rec)

with open(os.path.join(S3, 'mapping.jsonl'), 'w', encoding='utf-8') as fh:
    for rec in out:
        fh.write(json.dumps(rec, ensure_ascii=False) + '\n')

# rule -> destination and frozen grammar -> destination
rd = open(os.path.join(S3, 'rule_destinations.jsonl'), 'w', encoding='utf-8')
fd = open(os.path.join(S3, 'frozen_destinations.jsonl'), 'w', encoding='utf-8')
by_parent = collections.defaultdict(list)
for e in entries:
    by_parent[e['parent_id'] or e['id']].append(e)
nrule = collections.Counter()
for r in ROWS:
    es = by_parent[r['id']]
    for x in r.get('rules') or []:
        e = es[0]
        if len(es) > 1:   # split row: route the rule to the piece whose words it uses
            words = SPLIT_RULES.get(r['id'], {})
            text = (x.get('what', '') + ' ' + (x.get('when') or '')).lower()
            best = None
            for suf, keys in words.items():
                if any(k.lower() in text for k in keys):
                    best = suf
                    break
            if best is None:
                best = es[-1]['id'][-1] if r['id'] == '01-009' else es[0]['id'][-1]
            e = [p for p in es if p['id'].endswith(best)][0]
        fate = fate_of(e['node'], e['fate_x'])
        dest = e['node']
        homes = []
        if fate == 'merged':
            homes = e.get('merged_into') or homes_of(r)
            dest = final_node.get(homes[0], e['node']) if homes else e['node']
        rec = dict(rule_id=x['id'], tier=x['tier'], who=x.get('who'), modal=x.get('modal'), what=x.get('what'),
                   when=x.get('when'), key=x.get('key'), segment=e['id'], segment_node=e['node'], fate=fate,
                   destination=dest, via=homes[:1])
        nrule[(x['tier'], dest)] += 1
        rd.write(json.dumps(rec, ensure_ascii=False) + '\n')
    for fz in r.get('frozen') or []:
        e = es[0]
        if len(es) > 1 and fz.get('line'):
            e = [p for p in es if p['lines'][0] <= fz['line'] <= p['lines'][1]][0]
        fate = fate_of(e['node'], e['fate_x'])
        dest = e['node']
        if fate == 'merged':
            homes = e.get('merged_into') or homes_of(r)
            dest = final_node.get(homes[0], e['node']) if homes else e['node']
        fd.write(json.dumps(dict(form=fz.get('form'), type=fz.get('type'), consumer=fz.get('consumer'),
                                 segment=e['id'], line=fz.get('line'), destination=dest), ensure_ascii=False) + '\n')
rd.close()
fd.close()

# node summary
summ = collections.OrderedDict((n, collections.Counter()) for n in ORDER)
summ_src = collections.defaultdict(lambda: collections.Counter())
for rec in out:
    n = rec['node'].replace('.R', '')
    key = 'R' if rec['node'].endswith('.R') else rec['fate_class']
    summ[n]['rows'] += 1
    summ[n][f'rows_{key}'] += 1
    summ[n]['tokens'] += rec['tokens_opus']
    summ[n]['expected'] += rec['expected_opus'] if key != 'R' else 0
    summ[n]['why_tokens'] += rec['tokens_opus'] if key == 'R' else 0
    summ[n]['tier1'] += rec['tier1']
    summ[n]['tier2'] += rec['tier2']
    summ[n]['exceptions'] += 1 if rec['exception'] else 0
    summ_src[n][rec['file'][:2] if not rec['file'].startswith('base') else 'base'] += rec['tokens_opus']
json.dump({n: dict(c, sources=dict(summ_src[n]), title=NODES[n]['title'], live=NODES[n]['live'],
                   trigger=NODES[n]['trigger'], level=NODES[n]['level'],
                   rules_t1_dest=nrule[(1, n)], rules_t2_dest=nrule[(2, n)])
           for n, c in summ.items()}, open(os.path.join(S3, 'node_summary.json'), 'w', encoding='utf-8'), ensure_ascii=False, indent=1)

# Markdown views
md = ['# S3 mapping · every segment → one outline node', '',
      f'Generated by `s3/scripts/map_segments.py` from `s3/inputs/astra/segments.enhanced.jsonl` ({len(ROWS)} segments; '
      f'{len(out)} entries after {len(SPLITS)} splits). Tokens are S1\'s Opus shares; *expected* subtracts S2b\'s measured '
      'trim of the source page and half of each accidental restatement inside the core (the outline\'s basis); a merged row expects 0 '
      '(a term-index line, 15).', '']
for n in ORDER:
    rows = [x for x in out if x['node'].replace('.R', '') == n]
    if not rows:
        continue
    c = summ[n]
    md.append(f"## {n} · {NODES[n]['title']} · {NODES[n]['live']}")
    md.append(f"*{NODES[n]['trigger']}* · {c['rows']} rows · {round(c['tokens'])} → {round(c['expected'])} Opus "
              f"(+{round(c['why_tokens'])} rationale) · tier 1 {c['tier1']} · tier 2 {c['tier2']}")
    md.append('')
    md.append('| id | lines | Opus → exp | fate | why here |')
    md.append('|---|---|---|---|---|')
    for x in rows:
        mk = ' ⚑' if x['exception'] else ''
        md.append(f"| {x['id']}{mk} | {x['file'][:2]}:{x['lines'][0]}-{x['lines'][1]} | {x['tokens_opus']} → {x['expected_opus']} | "
                  f"{x['fate'][:60]}{(' → ' + ','.join(x['merged_into'])) if x['merged_into'] else ''} | {x['reason'][:150]} |")
    md.append('')
open(os.path.join(S3, 'mapping.md'), 'w', encoding='utf-8').write('\n'.join(md))

ex = ['# S3 mapping · the exceptions (judgment), each with its reason', '',
      'Every row whose node differs from the mechanical proposal, and every split piece. `mech` is what the columns and the '
      'outline\'s structural rules proposed.', '', '| id | mech → final | fate | reason |', '|---|---|---|---|']
for x in out:
    if x['exception']:
        ex.append(f"| {x['id']} | {x['mech_node']} → {x['node']} | {x['fate_class']} | {x['reason']} |")
open(os.path.join(S3, 'exceptions.md'), 'w', encoding='utf-8').write('\n'.join(ex) + '\n')

# console summary
print(f'entries {len(out)} (segments {len(ROWS)}, split pieces {sum(len(v) for v in SPLITS.values())}); errors 0')
print('fates', dict(collections.Counter(x['fate_class'] for x in out)))
print('exceptions', sum(1 for x in out if x['exception']))
tot = collections.Counter()
for n in ORDER:
    c = summ[n]
    if c['rows']:
        print(f"{n:13s} rows {c['rows']:3d}  tok {round(c['tokens']):6d} -> exp {round(c['expected']):6d}  why {round(c['why_tokens']):5d}  t1 {c['tier1']:3d} t2 {c['tier2']:3d}  exc {c['exceptions']}")
        lv = NODES[n]['level']
        tot[(lv, 'tok')] += c['tokens']
        tot[(lv, 'exp')] += c['expected']
for lv in (0, 1, 2, 'base'):
    print('level', lv, round(tot[(lv, 'tok')]), '->', round(tot[(lv, 'exp')]))
