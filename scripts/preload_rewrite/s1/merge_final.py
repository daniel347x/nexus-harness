"""S1 finishing seat: merge every group's segments into one table, apply the rubric reconciliation (each change
logged), and rebuild the duplicate groups across pages.

usage: python3 merge_final.py OUT.jsonl LOG.json IN.jsonl [IN2.jsonl ...]

Inputs are the seats' files, never edited: segments.sample.jsonl, segments.groupA.jsonl, segments.groupA2.jsonl,
segments.groupA3.jsonl, segments.groupB.jsonl and the finishing seat's base segments. The output keeps schema.md
exactly; scripts/seg_tokens.py then refills the script-owned keys and scripts/validate_final.py checks it.
Every reconciliation rule is written out in rubric_reconciliation.md; this file is its executable form.
"""
import sys, os, json, re, collections, copy
sys.path.insert(0, os.path.dirname(__file__))
from s1lib import read_jsonl, file_lines

OUT, LOG, INS = sys.argv[1], sys.argv[2], sys.argv[3:]
recs = []
for p in INS:
    recs.extend(read_jsonl(p))
S = {r['id']: r for r in recs}
assert len(S) == len(recs), 'duplicate segment id across inputs'
RULE = {ru['id']: ru for r in recs for ru in r['rules'] or []}
log = collections.defaultdict(list)

# ---------------------------------------------------------------------------------------------------------------
# 1 · rule keys: one key per rule (synonyms unified; the closure test split from the reading-set derivation)
KEY_RENAME = {
    'conductor-required-clauses-read': 'required-conductor-clauses-read',
    'required-clauses-unasked': 'required-clauses-apply-unasked',
    'estate-as-written': 'estate-transcribe-as-written',
    'prog-slice-tags': 'tag-at-creation',
    'tether-conductor-only': 'tether-receipts-conductor-only',
    'bar-selected-by-human': 'audit-bar-selected-with-human',
    'clean-room-go-floor': 'clean-room-floor',
    'seal-after-quiescence': 'seal-quiescence',
    'reopen-leading-edge-only': 'reopen-leading-edge',
    'own-row-briefs': 'briefs-own-row',
    'grandfathering-prefix-when': 'grandfathering-prefix',
    'leaf-report-definition': 'leaf-report',
    'manager-curation-lines': 'manager-curation',
    'publication-failure': 'publication-failure-halt',
    'reminder-line-after-dispatch': 'reminder-line',
    'project-map-to-every-worker': 'map-to-every-worker',
    'final-last-substantive-row': 'final-last-substantive',
    'map-refresh-retry-bound': 'map-refresh-bounded-retry',
    'post-chain-audit-choice': 'post-chain-audit',
}
CLOSURE_LINES = {'01-159-r3', '03-133-r2', '25-015-r1', '25-015-r2'}
for rid, ru in RULE.items():
    k = ru.get('key')
    if k == 'closure-test-and-reading-sets':
        new = 'closure-test' if rid in CLOSURE_LINES else 'reading-set-derivation'
        ru['key'] = new
        log['key_rename'].append([rid, k, new, 'the key held two rules: the closure verdict and the reading-set derivation'])
    elif k in KEY_RENAME:
        ru['key'] = KEY_RENAME[k]
        log['key_rename'].append([rid, k, KEY_RENAME[k], 'synonym key for the same rule'])

# ---------------------------------------------------------------------------------------------------------------
# 2 · tiers: a rule's tier is the highest tier any line stating the same obligation carries (A2 decision 2;
#     rubric: when torn between 1 and 2, choose 1). Lines that only apply a rule inside a procedure keep theirs.
RAISE = {
    '15-158-r1': 'administrative-tail', '12-047-r1': 'audit-bar-selected-with-human',
    '12-240-r3': 'audit-bar-selected-with-human', '23-031-r3': 'audit-bar-selected-with-human',
    '07-007-r3': 'brief-template-never-in-socket', '03-097-r1': 'brief-template-never-in-socket',
    '04-153-r3': 'cache-refresh-once', '04-050-r2': 'child-dock-root-no-summary',
    '01-159-r3': 'closure-test', '03-133-r2': 'closure-test', '25-015-r1': 'closure-test',
    '03-111-r1': 'dial-decides-rows', '01-023-r3': 'docs-travel-with-code-workers',
    '12-237-r2': 'fixed-knobs-never-asked', '23-031-r2': 'fixed-knobs-never-asked (the line also says never ask a FIXED knob)',
    '08-037-r4': 'map-rules-into-program', '01-175-r7': 'never-bare-general', '12-066-r1': 'never-bare-general',
    '12-005-r4': 'no-human-not-autonomy', '33-124-r1': 'no-planner-at-start',
    '12-066-r9': 'outside-the-grammar (the same RECON-at-any-moment permission as 07-198-r3)',
    '44-009-r4': 'prepass-choice-yours', '33-118-r3': 'prepass-target-allowed-context',
    '15-001-r1': 'quick-program-redirect', '22-001-r2': 'required-conductor-clauses-on-seed',
    '35-020-r2': 'required-conductor-clauses-on-seed', '08-014-r1': 'required-conductor-clauses-read (group A decision 3)',
    '09-001-r2': 'roster-single-source', '10-001-r2': 'roster-single-source', '12-089-r1': 'roster-single-source',
    '12-089-r3': 'roster-single-source', '12-054-r1': 'running-prefix (the no-independent-review grant)',
    '01-207-r3': 'running-prefix-next (the overlap grant)', '31-050-r3': 'self-resume',
    '26-013-r1': 'sessions-registry-in-root', '27-109-r2': 'sized-up-residue-beside-unit (A3 decision 10)',
    '01-178-r4': 'skyview-line-in-quick-prompts', '33-118-r2': 'soft-targets-judged',
    '01-183-r3': 'test-plan-in-every-prompt', '07-222-r1': 'test-plan-in-every-prompt',
    '11-013-r2': 'test-plan-in-every-prompt', '32-024-r6': 'test-plan-in-every-prompt',
    '31-075-r3': 'todo-tether-writes', '03-079-r4': 'verdict-tag-by-conductor', '23-038-r3': 'writes-required',
    '01-168-r1': 'tag-at-creation (unified with 16-021-r3, 15-025-r1)',
    '21-013-r4': 'a HALT rule (exit 4 after two retries, then HALT): HALTs are tier 1',
    '22-036-r8': "a not-a-HALT rule ('a MISS is information, not a HALT'): hard call 7",
    # finishing-seat review of tier-2 'may' lines: explicit permissions that widen the Conductor's latitude (B6) and
    # not-owed grants (A2 3) are tier 1; small procedural options stay tier 2
    '01-175-r5': 'permission: run several workers at once (B6)', '23-034-r2': 'permission: read source freely; the no-code rule forbids writing, not reading (B6)',
    '33-071-r3': 'permission: skip the prompt author when a frontier model can obviously write the prompt (B6)',
    '44-005-r1': 'permission: a direct Conductor-written or Manager-written prompt instead of an author (B6)',
    '32-047-r1': 'permission: choose quick where the Brief leaves the choice (B6)', '15-142-r2': 'permission: edit a brief lightly (writer and ownership)',
    '46-045-r5': 'not owed: known unfinished PARTIALs or owed gates may stay when explicitly stopping (A2 3)',
    '01-082-r5': 'not owed: skip a subshelf none of whose conditions holds; never browse the human\'s shelves (A2 3)',
}
for rid, why in RAISE.items():
    ru = RULE[rid]
    if ru['tier'] != 1:
        log['tier_raise'].append([rid, ru['tier'], 1, why])
        ru['tier'] = 1
        if ru['modal'] == 'should':
            ru['modal'] = 'must'

# ---------------------------------------------------------------------------------------------------------------
# 3 · read claims: a page-level read claim is carried by every segment it covers (sample 21-*, group B decision 3,
#     A3 decision 4); group A leg 1 had set it on the claim-bearing span only.
RC = {
    '02': {'claim': 'every-session', 'cite': "line 3: 'READ THIS BEFORE THE TOOLKIT' (the page-level claim)"},
    '14': {'claim': 'every-session', 'cite': "line 3: 'Required conductor read (INIT §2, read 5b)' (the page-level claim)"},
}
for r in recs:
    nn = r['file'][:2]
    if nn in RC and r['read_claim'] is None:
        r['read_claim'] = dict(RC[nn])
        log['read_claim'].append([r['id'], None, 'every-session', 'page-level claim carried to every covered segment'])

# ---------------------------------------------------------------------------------------------------------------
# 4 · duplicate groups: slugs unified; each slug linked to the rule keys that state its rule; members added from
#     the seats' hand-over lists and from every segment carrying a linked key; status by one reading.
SLUG_RENAME = {
    'conductor-required-clauses-read': 'required-conductor-clauses-read',
    'required-conductor-clauses-every-session': 'required-conductor-clauses-read',
    'required-clauses-unasked': 'required-clauses-apply-unasked',
    'prog-slice-tags': 'tag-at-creation', 'prog-tags-at-creation': 'tag-at-creation',
    'tether-conductor-only': 'tether-receipts-conductor-only',
    'final-last-substantive-row': 'final-last-substantive',
    'map-refresh-retry-bound': 'map-refresh-bounded-retry',
    'project-map-to-every-worker': 'map-to-every-worker',
    'reminder-line-after-dispatch': 'reminder-line',
    'clause-guidance-first': 'clause-guidance-before-first-dispatch',
    'slice-catalog-clause': 'slice-catalog-clause-unasked',
    'direct-worker-steers': 'direct-worker-steers-legitimate',
}
LINK = {  # slug -> extra keys stating the same rule (beyond the key of the same name)
    'soft-targets': ['soft-targets-judged', 'soft-targets-not-stop', 'soft-targets-recon'],
    'sizing': ['sizing-every-amend', 'sizing-halt'],
    'post-chain-audit': ['audit-after-every-chain'],
    'briefs-own-row': ['earlier-briefs-history'],
    'seal-quiescence': [],
    'transient-failure-procedure': ['transient-read-first', 'transient-retry-ladder'],
    'workers-never-refresh': [],
}
# hand-over lists of the seats (A2 and A3 Results), as segment ids
HANDOVER = [
    ('final-last-substantive', ['05-053', '03-128', '12-147', '01-159']),
    ('reading-set-derivation', ['03-133', '05-043', '07-153', '01-159']),
    ('reading-set-never-stored', ['13-046', '03-133']),
    ('running-prefix', ['01-207', '01-181', '12-054', '33-108', '34-007']),
    ('covers-by-handle', ['12-147', '03-128', '07-194']),
    ('reopen-leading-edge', ['03-128', '12-147']),
    ('not-invalid-list', ['28-058', '03-133', '01-150']),
    ('reviewed-like-a-spec', ['03-128', '01-219']),
    ('earlier-record-dock', ['01-159', '13-005', '13-036']),
    ('housekeeping-forms', ['12-147', '04-050']),
    ('tags-never-break-seal', ['12-147']),
    ('independent-units-selection', ['07-153']), ('flatten-select', ['07-153']),
    ('activity-rows', ['05-005']), ('spec-lock-own-handoff', ['05-005']), ('leaf-report', ['03-128']),
    ('synthesize-source-set', ['07-194']), ('dial-decides-rows', ['03-111']), ('unit-session-vocabulary', ['03-071']),
    ('one-destination-list', ['12-227', '23-035']), ('internal-produce-ap', ['12-227', '23-035']),
    ('three-regions', ['05-005']), ('post-chain-audit', ['12-062']), ('chain-scope-rule', ['03-101', '28-052']),
    ('prefix-covers-not-position', ['03-128']), ('efficiency-close', ['15-158']),
    ('derivative-not-authority', ['15-162']), ('navigator-account-child', ['07-200']),
    ('human-account-own-child', ['16-021', '16-034', '16-042', '01-226', '28-007', '03-079', '05-081', '07-220']),
    ('seal-admission', ['46-037', '17-059', '01-112', '07-208', '01-146', '01-166', '13-048', '15-007', '15-089', '23-001']),
    ('soft-targets', ['17-086', '17-026', '03-106', '01-192', '01-215', '28-050', '12-058', '12-062', '33-118']),
    ('verbatim-decision', ['28-010', '28-018', '28-035', '28-039']),
    ('transient-failure-procedure', ['01-194']),
]
HOMES = {  # named homes (the seats' hand-overs and the defining pages)
    'seal-admission': '46-037', 'human-account-own-child': '16-021', 'three-regions': '05-005',
    'final-last-substantive': '25-013', 'reading-set-derivation': '25-108', 'reading-set-never-stored': '25-017',
    'closure-test': '25-015', 'covers-by-handle': '25-029', 'reopen-leading-edge': '25-089',
    'prefix-covers-not-position': None, 'post-chain-audit': '27-029', 'soft-targets': '27-040',
}
for r in recs:
    for d in r['duplicate'] or []:
        g = d['group'][4:]
        if g in SLUG_RENAME:
            log['slug_rename'].append([r['id'], g, SLUG_RENAME[g]])
            d['group'] = 'dup:' + SLUG_RENAME[g]
    # one entry per group per segment
    seen, keep = set(), []
    for d in r['duplicate'] or []:
        if d['group'] not in seen:
            seen.add(d['group'])
            keep.append(d)
    r['duplicate'] = keep

PAGE_AP = {}
for r in recs:
    m = re.match(r'\d\d_ap-([A-Z0-9]{6})_', r['file'])
    if m:
        PAGE_AP[r['file']] = m.group(1)

def seg_text(r):
    return ' '.join([r['title'] or '', r['notes'] or ''] + [ru['what'] + ' ' + ru['when'] for ru in r['rules'] or []])

ALWAYS = {'always', 'always-partial-extra', 'always-mixed', 'peek'}
def is_always(r):
    return r['load_today'] in ALWAYS

def who_set(r, keys):
    return {ru['who'].split(':')[0] for ru in r['rules'] or [] if ru.get('key') in keys}

# verbatim homes in CONSOLIDATION, DECISION, REMEDIATION CHAIN and PROGRAM SEAL: match the Index's quoted lines
def quoted_lines(r):
    out = []
    for ln in file_lines(r['file'])[r['lines'][0] - 1:r['lines'][1]]:
        t = re.sub(r'^\s*>\s?', '', ln).strip()
        t = re.sub(r'[*_`]', '', t)
        if len(t) > 60:
            out.append(t)
    return out

def find_home_segments(page_prefix, chunks):
    files = [f for f in {r['file'] for r in recs} if f.startswith(page_prefix)]
    hits = set()
    for f in files:
        lines = [re.sub(r'[*_`]', '', x) for x in file_lines(f)]
        for c in chunks:
            probe = c[len(c) // 3: len(c) // 3 + 45]
            for i, ln in enumerate(lines, 1):
                if probe in ln:
                    for r in recs:
                        if r['file'] == f and r['lines'][0] <= i <= r['lines'][1]:
                            hits.add(r['id'])
    return hits

VERB_PAGE = {'verbatim-consolidation': '25_', 'verbatim-decision': '28_', 'verbatim-remediation-chain': '27_',
             'verbatim-program-seal': '46_'}
for g, pref in VERB_PAGE.items():
    chunks = []
    for r in recs:
        if r['file'].startswith('17_') and any(d['group'] == 'dup:' + g for d in r['duplicate']):
            chunks.extend(quoted_lines(r))
    for sid in sorted(find_home_segments(pref, chunks)):
        HANDOVER.append((g, [sid]))
        log['verbatim_home'].append([g, sid])

# build membership: slug members + hand-overs + segments carrying a linked key
members = collections.defaultdict(dict)   # group -> {seg id: entry}
for r in recs:
    for d in r['duplicate']:
        members[d['group'][4:]][r['id']] = d
keyseg = collections.defaultdict(set)
for r in recs:
    for ru in r['rules'] or []:
        if ru.get('key'):
            keyseg[ru['key']].add(r['id'])
group_keys = {}
for g in list(members):
    ks = set(LINK.get(g, []))
    if g in keyseg:
        ks.add(g)
    group_keys[g] = ks
# key-only groups: a key stated in two or more segments with no group already covering all of them
for k, segs in keyseg.items():
    if len(segs) < 2 or k in members:
        continue
    if any(k in ks for ks in group_keys.values()):
        continue
    covering = [g for g, m in members.items() if segs <= set(m)]
    if covering:
        group_keys[covering[0]].add(k)
        log['key_to_existing_group'].append([k, covering[0]])
        continue
    members[k] = {}
    group_keys[k] = {k}
    log['new_group_from_key'].append([k, sorted(segs)])

added = collections.defaultdict(list)
for g, ks in group_keys.items():
    for k in ks:
        for sid in keyseg.get(k, ()):
            if sid not in members[g]:
                added[g].append(sid)
for g, sids in HANDOVER:
    if g not in members:
        members[g] = {}
        group_keys.setdefault(g, set())
    for sid in sids:
        if sid in S and sid not in members[g] and sid not in added[g]:
            added[g].append(sid)

HOME_BASIS = {}
# homes: a named home, else the member whose page the others cite, else peers
def choose_home(g, ids):
    cur = [i for i, d in members[g].items() if d and d.get('role') == 'home']
    if HOMES.get(g) and HOMES[g] in S:
        HOME_BASIS[g] = 'named by a seat hand-over or the defining page'
        return HOMES[g]
    if cur:
        HOME_BASIS[g] = 'marked by the classifying seat'
        return cur[0]
    cnt = collections.Counter()
    for i in ids:
        ap = PAGE_AP.get(S[i]['file'])
        if not ap:
            continue
        cnt[i] = sum(1 for j in ids if j != i and S[j]['file'] != S[i]['file'] and ap in seg_text(S[j]))
    best = [i for i, c in cnt.items() if c and c == max(cnt.values())]
    if best:
        HOME_BASIS[g] = 'merge: the member whose page the other members cite'
        return sorted(best, key=lambda i: (-len([ru for ru in S[i]['rules'] or [] if ru.get('key') in group_keys.get(g, set())]), i))[0]
    return None

BASE_WHY = 'base prompt every agent of this harness loads (outside the Toolkit, measured only) restates the Toolkit rule'
VERB_WHY = 'the BLOCK INDEX quotes recipe text verbatim on purpose (its lines 12 and 57): the quoted lines bind at every dispatch'

def status_for(sid, home, g):
    r = S[sid]
    if r['file'].startswith('17_') and 55 <= r['lines'][0] <= 98:
        return 'deliberate', VERB_WHY
    if r['file'].startswith('base/'):
        return 'deliberate', BASE_WHY
    if g.startswith('catalogue-'):
        if home and not is_always(S[home]):
            return 'deliberate', 'catalogue row at the point of choice; its page is read only at its own trigger'
        return 'accidental', None
    ks = group_keys.get(g, set())
    if home and home != sid:
        h = S[home]
        mw, hw = who_set(r, ks), who_set(h, ks)
        if mw and hw and not (mw & hw):
            return 'deliberate', f"states the rule for a different reader ({'/'.join(sorted(mw))}; home: {'/'.join(sorted(hw))})"
        ap = PAGE_AP.get(h['file'])
        if is_always(r) and not is_always(h) and ap and ap in seg_text(r):
            return 'deliberate', f'point-of-use restatement citing its conditional home [ap:{ap}]'
    return 'accidental', None

final_groups = {}
for g in sorted(set(members) | set(added)):
    ids = list(members[g]) + added[g]
    if len(ids) < 2 and not g.startswith(('catalogue-', 'verbatim-')):
        final_groups[g] = ids
        continue
    home = choose_home(g, ids)
    for sid in ids:
        r = S[sid]
        entry = members[g].get(sid)
        if entry is None:
            st, why = status_for(sid, home, g)
            role = 'home' if sid == home else ('copy' if home else 'peer')
            entry = {'group': 'dup:' + g, 'status': st, 'why': why, 'role': role}
            if sid == home:
                entry['status'], entry['why'] = 'accidental', None
            r['duplicate'].append(entry)
            log['member_added'].append([g, sid, entry['role'], entry['status']])
        else:
            want = 'home' if sid == home else ('copy' if home else entry['role'])
            if home and entry['role'] != want and not (entry['role'] == 'home' and g.startswith('verbatim-')):
                log['role_change'].append([g, sid, entry['role'], want])
                entry['role'] = want
            if not home and entry['role'] == 'copy':
                log['role_change'].append([g, sid, 'copy', 'peer (no home designated or found)'])
                entry['role'] = 'peer'
    final_groups[g] = ids

# the reconciled status reading applied to the seats' own entries (clear-cut cases only)
RELABEL = [
    ('01-226', 'human-account-own-child', 'both copies are in every startup load for the same reader (group A decision 2); the calibration\'s label predates it'),
    ('08-034', 'catalogue-beacon-slice-reads', 'the clause page is itself read at every start (REQUIRED, read once per session): the row and its page load together'),
    ('08-036', 'catalogue-map-refresh', 'MAP REFRESH is read at every start (its startup sections; node.read loads the rest): the row and its page load together'),
    ('08-036', 'one-map-refresh-per-unit', 'same: the catalogue row and MAP REFRESH load together'),
    ('08-036', 'map-refresh-bounded-retry', 'same: the catalogue row and MAP REFRESH load together'),
    ('35-020', 'catalogue-seats', 'the subshelf row and SEATS in full are read at the same trigger (the first seats)'),
]
for sid, g, why in RELABEL:
    for d in S[sid]['duplicate']:
        if d['group'] == 'dup:' + g and d['status'] == 'deliberate':
            d['status'], d['why'] = 'accidental', None
            log['status_relabel'].append([sid, g, 'deliberate', 'accidental', why])

# support duty: the same kind of segment tagged alike across seats (the roster rows of the support roles are
# tagged on group A's page; the fan-out clause rows match PRISM and FAN_IN's parallelization tag)
DUTY = {
    '07-194': ('consolidator', "the CONSOLIDATOR roster row, like the PROMPT_AUTHOR, NAVIGATOR, TEST_ANALYST and planner rows (07-199, 07-200, 07-204, 07-205/206)"),
    '08-035': ('parallelization', 'the Candidate-in-a-Fan-out clause row: the fan-out machinery PRISM and FAN_IN (07-201, 07-202) carry'),
    '08-056': ('parallelization', 'the FAN FACETS subshelf row: same fan-out machinery'),
    '38-001': ('parallelization', 'SEED ROUNDS: a seed round is a fan-out / fan-in round'),
    '38-007': ('parallelization', 'SEED ROUNDS table: the clauses of a fan-out round'),
    '39-001': ('parallelization', 'FAN FACETS: one facet per fan-out candidate'),
    '39-007': ('parallelization', 'FAN FACETS table: the facets of a fan-out round'),
}
for sid, (duty, why) in DUTY.items():
    if S[sid]['support_duty'] != duty:
        log['support_duty'].append([sid, S[sid]['support_duty'], duty, why])
        S[sid]['support_duty'] = duty

# ---------------------------------------------------------------------------------------------------------------
for r in recs:
    r['duplicate'].sort(key=lambda d: d['group'])
with open(OUT, 'w', encoding='utf-8') as fh:
    for r in sorted(recs, key=lambda r: (r['file'], r['lines'][0])):
        fh.write(json.dumps(r, ensure_ascii=False) + '\n')
json.dump({'groups': {g: sorted(v) for g, v in final_groups.items()}, 'home_basis': HOME_BASIS,
           'group_keys': {g: sorted(v) for g, v in group_keys.items()}, 'log': log},
          open(LOG, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
print(len(recs), 'segments ->', OUT)
for k, v in log.items():
    print(f'{k}: {len(v)}')
