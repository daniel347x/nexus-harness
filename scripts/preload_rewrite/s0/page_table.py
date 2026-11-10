"""Page x situation table from agg/*.json (helper first pass + lead verdicts + measured costs).
Lead rules (applied uniformly, overriding helpers) for pages whose use is settled by the session's own acts:
  the program root / its peek count as 'used' when the session edited its registry row (every session does).
Output: page_table.md and page_table.json."""
import json, glob, collections, statistics as st, re, os
SIT = {'GRC9YD-001': 'seed', '0T4L06-001': 'seed', 'YNHMK6-001': 'seed',
       'GRC9YD-065': 'resume-GPT', 'SWSMP1-260': 'resume-GPT', 'SWSMP1-286': 'resume-GPT', '6MU3WV-090': 'resume-GPT', 'ZN65YR-063': 'resume-GPT', '0T4L06-038': 'resume-GPT',
       'SWSMP1-117': 'resume-Claude', 'GRC9YD-005': 'resume-Claude',
       'GRC9YD-015': 'halt-resume', '6MU3WV-008': 'halt-resume', '0T4L06-006': 'halt-resume', 'R242LX-001': 'quick'}
COLS = ['seed', 'resume-GPT', 'resume-Claude', 'halt-resume', 'quick']
ROOTS = {'[ap:GRC9YD]', '[ap:0T4L06]', '[ap:SWSMP1]', '[ap:6MU3WV]', '[ap:ZN65YR]', '[ap:YNHMK6]', '[ap:R242LX]'}
NAMES = {'[ap:QE4RXD]': 'INIT', '[ap:RDT0YE]': 'PROCEED HERE', '[ap:QJ37XO]': 'KEY & GLOSSARY', '[ap:AVALD2]': 'ORGANIZATIONAL TOOLKIT', '[ap:93GK36]': 'UNIVERSAL RULES', '5f9031b7': 'BLOCKS root note + peek', '[ap:Y4DHSH]': 'DISPATCH SCHEMA', '[ap:47K1C8]': 'WORKER CLAUSES root', 'a780c082': 'role-manual shelf (impl)', '685c9469': 'role-manual shelf (auth)', 'b51a72c2': 'CONDUCTOR GUIDANCE shelf', '[ap:5W33HC]': 'BOOTSTRAP', '[ap:QZHOPS]': 'StageConfiguration schema', '[ap:U0PDIS]': 'ConductorState schema', '[ap:EZ6JGQ]': 'CONTEXT REGIME', '[ap:O2QNOF]': 'PROGRAM INTERFACE', '[ap:ZLKE2H]': 'HUMAN-READABLE REPORTING', '[ap:93TLNH]': 'BLOCK INDEX', 'f382b87e': 'Toolkit peek', '[ap:XUWU84]': 'QUICK PROGRAM',
         '[ap:VL689Q]': 'CONSOLIDATION recipe', '[ap:6CKACG]': 'DECISION recipe', '[ap:XJNC7N]': 'RESULT recipe', '[ap:H7FOFB]': 'SEATS THROUGH PACKAGE MANAGER', '2570856e': 'SEATS subshelf', '[ap:P4AH5X]': 'PROJECT MAP clause', '[ap:J01J2M]': 'MAP REFRESH clause', '[ap:XY27PH]': 'NOTHING FOR DAN\'S OWN GOOD', '[ap:J0IM65]': '  its guidance', '[ap:FUQ5BQ]': 'BEACON SLICE READS', '[ap:KP29P7]': 'DEVELOPMENT ARTIFACTS', '[ap:8TRTVQ]': 'PARALLEL PROGRAMS', '[ap:CDRDBM]': 'UNIVERSAL BRIEF TEMPLATE', '[ap:9SMN82]': 'QUICK WORKER guidance', '[ap:JTD9I2]': 'TESTS AND TEST ANALYST guidance', '6f1c8821': 'FOR WORKER CLAUSES subshelf', '[ap:8O1NBW]': 'HOW TO RUN THE TESTS (NEXUS)', '[ap:PXT001]': 'RUNNING THE MEALPLAN TESTS',
         '[ap:K8FSEV]': 'Project Map render: OPENCODE-COMPANION', '[ap:ECOT1S]': 'Project Map render: NEXUS', '[ap:PXM001]': 'Project Map render: MEALPLAN', '74bd1a7a': 'Slice Catalog OPENCODE-COMPANION', '573828a0': 'Slice Catalog NEXUS', '[ap:LDBMXC]': 'operating guide (AGENT INSTRUCTIONS)', 'f1ce2b0d': 'MEALPLAN Dashboard Anatomy'}
def cat(h, title):
    if h in ROOTS: return 'program root (note / peek)'
    if re.search(r'ConductorState · v', title or ''): return 'program ConductorState'
    if re.search(r'StageConfiguration · ', title or '') and h != '[ap:QZHOPS]': return 'program StageConfiguration'
    if re.search(r'📨 Brief ·', title or ''): return 'program Brief'
    if re.search(r'SkyView', title or ''): return 'program SkyView'
    return NAMES.get(h)
cells = collections.defaultdict(lambda: collections.defaultdict(list))
pop = {r['handle']: r for r in json.load(open('page_costs.json')) if r['verb'] in ('node.read',)}
for f in sorted(glob.glob('agg/*.json')):
    a = json.load(open(f)); name = a['name']; s = SIT.get(name)
    if not s: continue
    seen = {}
    for r in a['rows']:
        key = cat(r['handle'], r['title'])
        if not key: continue
        v = r['verdict']
        if key == 'program root (note / peek)': v = 'used'   # lead rule: every session edits its registry row from it
        # merge repeated reads of the same page in one session: best verdict, summed cost
        if key in seen:
            prev = seen[key]; prev['tok'] += r['est_tokens'] or 0; prev['sec'] += r['est_seconds'] or 0
            order = {'used': 0, 'latent': 1, 'unused': 2, 'unjudged': 3}
            if order[v] < order[prev['v']]: prev['v'] = v
        else:
            seen[key] = {'v': v, 'tok': r['est_tokens'] or 0, 'sec': r['est_seconds'] or 0}
    for key, x in seen.items():
        cells[key][s].append((x['v'], x['tok'], x['sec'], name))
order = list(dict.fromkeys([cat(h, '') or n for h, n in NAMES.items()] + ['program root (note / peek)', 'program ConductorState', 'program StageConfiguration', 'program Brief', 'program SkyView']))
lines = ['| Page | ' + ' | '.join(COLS) + ' | median GPT tokens · s |', '|---|' + '---|' * len(COLS) + '---|']
out = {}
for key in order:
    if key not in cells: continue
    row = [key]
    alltok = []; allsec = []
    for c in COLS:
        xs = cells[key].get(c, [])
        if not xs: row.append('·'); continue
        cnt = collections.Counter(v for v, *_ in xs)
        row.append(' '.join(f"{ {'used':'U','latent':'L','unused':'N','unjudged':'?'}[k]}{cnt[k]}" for k in ['used', 'latent', 'unused', 'unjudged'] if cnt.get(k)))
        if c in ('resume-GPT', 'halt-resume'): alltok += [t for v, t, s_, n in xs]; allsec += [s_ for v, t, s_, n in xs]
    mt = int(st.median(alltok)) if alltok else None; ms = round(st.median(allsec), 1) if allsec else None
    row.append(f"{mt if mt is not None else '·'} · {ms if ms is not None else '·'}")
    lines.append('| ' + ' | '.join(row) + ' |')
    out[key] = {c: cells[key].get(c, []) for c in COLS}
open('page_table.md', 'w').write('\n'.join(lines) + '\n')
json.dump(out, open('page_table.json', 'w'), indent=1)
print('\n'.join(lines))
