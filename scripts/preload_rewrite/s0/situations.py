import json, re, collections, statistics
idx = {r['sid']: r for r in json.load(open('conductors_index.json'))}
rows = [json.loads(l) for l in open('ignitions.jsonl') if l.strip()]
def sit(ig):
    s = ig or ''
    if re.search(r'Quick program at|Resuming quick program', s): return 'quick'
    if re.search(r'\bseal\b', s, re.I): return 'seal'
    if re.search(r'Seeded program at', s): return 'seed'
    if re.search(r'HALT|halt|rules?:|ruling', s): return 'halt-resume?'
    if re.search(r'Resuming from', s): return 'resume'
    return 'other'
out = []
for r in rows:
    m = idx.get(r['sid'], {})
    r['prog'] = m.get('prog'); r['title'] = m.get('title'); r['backend'] = m.get('backend') or 'opencode'; r['start'] = m.get('start')
    r['situation'] = sit(r.get('ignition'))
    out.append(r)
c = collections.Counter((r['situation'], r['backend']) for r in out)
for k, v in sorted(c.items()): print(k, v)
json.dump(out, open('ignitions_classified.json', 'w'), indent=1)
for s in ['quick', 'seal', 'seed', 'halt-resume?', 'other']:
    print('=====', s)
    for r in out:
        if r['situation'] == s:
            print(r['prog'], r['backend'][:6], r['sid'], r.get('startup_s'), r.get('ctx_at_first_act'), len(r.get('reads_before_first_act') or []), '|', (r.get('ignition') or '')[:300].replace('\n', ' '))
