"""S3 leg 1: generate the three indexes from the table and the mapping (material for A12 and A13).

    python3 -I s3/scripts/build_indexes.py

term_index.{md,jsonl}   one line per KEY §3 term -> its home node (the glossary becomes the term index, ruling item 5)
sc_keyword_map.md       StageConfiguration keys the core does not define -> the node that defines each ([ap:41MA21], re-pointed)
act_index.md            act (S2a T0-T22 and the outline's other acts) -> the nodes and live pages read then
"""
import collections, json, os, re, sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
S3 = os.path.join(ROOT, 's3')
sys.path.insert(0, os.path.join(S3, 'scripts'))
from nodes import NODES, LIVE_AT_ACT  # noqa: E402

MAP = {m['id']: m for m in (json.loads(l) for l in open(os.path.join(S3, 'mapping.jsonl'), encoding='utf-8'))}
SEG = {r['id']: r for r in (json.loads(l) for l in open(os.path.join(S3, 'inputs/astra/segments.enhanced.jsonl'), encoding='utf-8'))}
KEY = open(os.path.join(ROOT, 'snapshot/03_ap-QJ37XO_key.md'), encoding='utf-8').read().split('\n')


def entry_for_line(n):
    """The mapping entry (split piece or whole row) covering KEY line n."""
    for m in MAP.values():
        if m['file'].startswith('03_') and m['lines'][0] <= n <= m['lines'][1]:
            return m
    return None


def node_label(code):
    code = code.replace('.R', '')
    return f"{code} {NODES[code]['title']} ({NODES[code]['live']})"


# ---------------------------------------------------------------- term index
# S1 rows bundle 2-5 terms, so a row's home is not every term's home: per-term homes, judged (KEY line -> node or live handle)
TERM_HOME = {75: 'A9', 76: 'A9', 77: 'A9', 78: 'A9', 79: 'A9', 80: 'live:[ap:USCX03] CONDUCTOR REPORT (read with C-HANDOFF)',
             84: 'B15', 85: 'A8', 87: 'A1', 88: 'A3', 89: 'A3', 90: 'A3', 92: 'B16', 93: 'C-FORKS', 94: 'C-FORKS',
             95: 'C-SEATBASE', 96: 'C-DISPATCH', 101: 'A3', 102: 'C-DISPATCH', 103: 'C-DISPATCH', 104: 'A3',
             111: 'C-SCMAN', 112: 'C-DISPATCH', 113: 'C-DISPATCH', 114: 'A5', 115: 'A5', 116: 'A5',
             117: 'live:[ap:OM45NJ] IMPLEMENTATION (keys: C-SCMAN)', 118: 'A13', 119: 'A5', 120: 'C-DECISION',
             125: 'live:[ap:JKO28K] AUDIT INSTRUMENT', 126: 'B15', 127: 'C-AUTHOR', 137: 'A1', 138: 'C-SCMAN'}
terms = []
for n in range(71, 145):
    line = KEY[n - 1]
    mt = re.match(r'\|\s*\*\*(.+?)\*\*\s*\|', line)
    if not mt:
        continue
    term = mt.group(1).strip()
    m = entry_for_line(n)
    homes = m['merged_into'] if m and m['merged_into'] else []
    if m and m['fate_class'] != 'merged':
        dest = m['node']                       # a unique entry that moved to its home
        basis = 'moved: unique entry'
    elif homes:
        dest = MAP[homes[0]]['node'] if homes[0] in MAP else m['node']
        basis = f'home {homes[0]}'
    else:
        dest, basis = 'A12', 'no single home in S1: defined by this term line'
    if n in TERM_HOME:
        dest, basis = TERM_HOME[n], f'per-term home (judgment; S1 row home {homes[0] if homes else "none"})'
    lab = dest if dest.startswith('live:') else node_label(dest)
    terms.append(dict(term=term, key_line=n, segment=m['id'] if m else None, home_node=dest.replace('.R', ''),
                      home=lab, basis=basis))

# ---------------------------------------------------------------- StageConfiguration keyword map ([ap:41MA21], re-pointed to shadow nodes)
SC = [
    ('`audit_bar` (`profile` · `bar` · `criterion` · `applies_to`) and program-specific audit guidance', 'C-AUDITG', 'its frozen copy: DISPATCH SCHEMA check 12 (C-DISPATCH) · the bars: THE BARS [ap:POY55E] (live)'),
    ('`dial.*` (`none`; legacy `SessionSpec`, `whole_session_audit`, `session:`)', 'C-SCMAN', 'the recipe whose rows it decides: SPEC LINEAGE [ap:J6Q9QZ] · AUDIT [ap:72KKU5] · IMPLEMENTATION [ap:OM45NJ] (live) · CONSOLIDATION §3 (C-CONSOL) for `dial.Consolidation`'),
    ('`split_audit`', 'C-SCMAN', 'AUDIT [ap:72KKU5] §Split audit (live)'),
    ('`closure_configuration` · `late_stage_floor`', 'C-SCMAN', 'IMPLEMENTATION [ap:OM45NJ] §Stages (live) · the WHOLE_UNIT_AUDITOR roster row (B15)'),
    ('`commit_drift` (`inspect_at_newer_head` · `count_prior_go_toward_newer_head`)', 'C-DISPATCH', 'check 7 gains the conductor-logged line (ruling item 5) · IMPLEMENTATION [ap:OM45NJ] §Stages 3 (live)'),
    ('`stages` · `waypoint_contract` · `waypoint_authoring`', 'C-PROGRAM', 'PROGRAM row 4a · UNIT [ap:OQZPRN] §WAYPOINT · AUDIT INSTRUMENT [ap:JKO28K] (live)'),
    ('`bounds.consensus` · `bounds.peer_exchange`', 'C-RECIPES', 'CONSENSUS [ap:NY7YRI] (live); `bounds.chain` is in the core (the INDEX quotes it)'),
    ('`navigator` · `navigator_pause`', 'A8', 'the Navigator text is core (ruling item 1); DECISION\'s HALT table (C-DECISION)'),
    ('`role_manuals`', 'B15', 'the roster'),
    ('`standing_tabs` · `standing_estates` · `standing_attachments` · `standing_inputs`', 'C-DISPATCH', '§The four view fields · §Tab reads · §Estate reads · §Attachment reads · §Composing inputs'),
    ('`seats` (`seat_clauses` · `helpers`)', 'C-FORKS', 'with the SEATS subshelf (C-SEATSHELF)'),
    ('`tethers` (`read` · `writeback`)', 'C-TETHER', 'the catalogue (C-SCMAN) for adding one'),
    ('`handoff_policy` (every key)', 'A6', 'the core history rules; CONSOLIDATION (C-CONSOL) for the forms'),
    ('`halt_policy`', 'C-DECISION', 'the HALT table; A5 carries it in summary'),
    ('`orientation` (`source_map_roots` · `seed` · `seed_status`) · `namespace_tag`', 'C-BOOT', 'BOOTSTRAP steps 3 and 6b · PROJECT MAP §4 (C-PMAP)'),
    ('`prompt_author`', 'C-AUTHOR', ''),
    ('`profile` bundles, an absent key (its bundle\'s default), `accepted`, `revision_log`', 'C-SCMAN', 'INIT §5 step 2 (A1) says: an absent key means its bundle\'s default; a key you cannot place is in [ap:QZHOPS]'),
    ('`profile: quick`', 'C-SCMAN', '⚡ QUICK PROGRAM [ap:XUWU84] (live; out of scope)'),
]

# ---------------------------------------------------------------- act -> pages
ACTS = collections.OrderedDict([
    ('T0', 'Session start, any situation'), ('T1', 'Every resume reconciliation'),
    ('T2', 'Seed acceptance, bootstrap, adoption or a bare ignition'),
    ('T3', "Before writing the session's first worker socket of any kind"),
    ('T4', 'Before writing any note that carries a `dispatch:` block (prompt_for included)'),
    ('T5', 'Before the first prompt for a worker that reads or changes a repository; when handed a map'),
    ('T6', 'Before the first prompt for a GPT worker (any Conductor, any model)'),
    ('T7', 'Before the first oc_seat fork, forklift, resume or lead dispatch, or a follow-up to a seat'),
    ('T8', 'Before a DECISION that amends StageConfiguration'),
    ('T9', 'Before a SELECT, a CONSOLIDATION socket or PREFIX, a fidelity audit, an acceptance flip, a reopen, a history_invalid question'),
    ('T10', "Before the session's first DECISION, first verdict return or first HALT question"),
    ('T11', 'A consequential return, before calibrating; a Navigator\'s return'),
    ('T12', 'Before the first audit dispatch, AMEND verdict or Ledger item'),
    ('T13', 'Before running the map refresh after a unit that changed mapped source'),
    ('T14', 'Before the first prompt of a program with a `tests:` block; at a long wait with new test history'),
    ('T15', 'Before the first prompt-author job'),
    ('T16', 'Before the first dispatch that carries a tab, estate or attachment (estate validation also at seed)'),
    ('T17', 'A dispatch dies for a provider or transport reason; a 429'),
    ('T18', 'A return advances a tether; a chain or round count to judge; a worker\'s question; a planner'),
    ('T19', "The session's first 🗣️ For the human"),
    ('T20', 'Context target, a stopping HALT or a final stop'),
    ('T21', 'human_present: true, or the human speaking directly'),
    ('T22', 'A record or recipe uses a term the session cannot place'),
    ('A', 'A seal request, or a seal exists'), ('E', 'A Brief names a program shape; a recipe\'s first use'),
    ('M', 'Before changing the Toolkit itself'), ('Q', "A quick program's promotion"),
])
WHERE_IN_CORE = {  # acts whose rule is in the core itself (no module read)
    'T6': 'A11 (core): §2 for whoever writes a GPT worker\'s prompt; §1 written into the prompt',
    'T11': 'A8 (core): the Navigator text',
    'T14': 'A5 (core): the test-analyst rule (274 rider); C-TESTS for the plan',
    'T18': 'A5 (core): soft chain targets; A9 (core): a worker\'s question; B15 for planners',
    'T19': 'A10 (core): HUMAN-READABLE REPORTING',
    'T22': 'A12 (core): the term index',
}
by_act = collections.defaultdict(list)
for code, n in NODES.items():
    for a in n['acts']:
        if n['level'] != 0 or a not in ('T0',):
            by_act[a].append(code)

# ---------------------------------------------------------------- write
with open(os.path.join(S3, 'term_index.jsonl'), 'w', encoding='utf-8') as fh:
    for t in terms:
        fh.write(json.dumps(t, ensure_ascii=False) + '\n')
md = ['# Term index · generated (material for A12 · KEY & TERM INDEX)', '',
      f'{len(terms)} terms from KEY §3 (`03_…key.md:71-144`), each → the node that defines it after the rewrite. '
      'Ruling item 5: the vocabulary becomes this index; the three unique entries move to their homes. '
      'The drafter writes one line per term: `TERM → page (handle)`, the shadow handle until S5.', '']
for t in terms:
    md.append(f"- **{t['term']}** → {t['home']} · *{t['basis']}* (KEY:{t['key_line']}, {t['segment']})")
open(os.path.join(S3, 'term_index.md'), 'w', encoding='utf-8').write('\n'.join(md) + '\n')

md = ['# StageConfiguration keyword map · keys the core does not define → the node that defines each', '',
      'Started from [ap:41MA21] (18 entries), re-pointed to the shadow nodes by the mapping. Keys the core defines '
      '(program, fixtures, contract, deliverables, working_directory, autonomy and its grants, judgment, running_prefix, '
      'cast and fallback, standing_worker_clauses, required_conductor_worker_clauses, tests, context_handoff_threshold) are left out. '
      'It joins the term index in A12 (one index for words; [ap:98R9CG]).', '', '| key | defined in | also |', '|---|---|---|']
for k, code, also in SC:
    md.append(f'| {k} | {node_label(code)} | {also} |')
open(os.path.join(S3, 'sc_keyword_map.md'), 'w', encoding='utf-8').write('\n'.join(md) + '\n')

md = ['# Act → pages index · generated (material for A13 · INDEX)', '',
      "From S2a's trigger index (T0–T22; incidence and first call in `s2a/trigger_index.md`) and the outline's act groups. "
      'Shadow nodes by code; live pages the shadow does not rewrite by handle.', '', '| act | read then | in the core already |', '|---|---|---|']
for a, desc in ACTS.items():
    nodes = ', '.join(f"{c} {NODES[c]['title']}" for c in by_act.get(a, []) if NODES[c]['level'] != 0) or ('the core batch (A1–A14)' if a in ('T0', 'T1') else '—')
    md.append(f'| **{a}** {desc} | {nodes} | {WHERE_IN_CORE.get(a, "")} |')
md += ['', '## Live pages read at an act (cited by live handle; not rewritten)', '']
md += [f'- {k} — {v}' for k, v in LIVE_AT_ACT.items()]
open(os.path.join(S3, 'act_index.md'), 'w', encoding='utf-8').write('\n'.join(md) + '\n')

print(f'terms {len(terms)}; sc keys {len(SC)}; acts {len(ACTS)}')
print(collections.Counter(t['home_node'] for t in terms).most_common())
