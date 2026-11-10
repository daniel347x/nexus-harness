import json, re, collections, statistics as st
rows = json.load(open('ignitions_classified.json'))
def med(xs): xs=[x for x in xs if x is not None]; return round(st.median(xs),1) if xs else None
def p90(xs): xs=sorted(x for x in xs if x is not None); return xs[int(0.9*(len(xs)-1))] if xs else None
print('prog backend N  median_startup_s p90  median_ctx_first_act  median_reads  median_read_chars')
g = collections.defaultdict(list)
for r in rows: g[(r['prog'], r['backend'][:6])].append(r)
for k in sorted(g):
    rs = g[k]
    print(k, len(rs), med([r['startup_s'] for r in rs]), p90([r['startup_s'] for r in rs]), med([r['ctx_at_first_act'] for r in rs]), med([len(r['reads_before_first_act']) for r in rs]), med([sum(x[2] for x in r['reads_before_first_act']) for r in rs]))
allr = rows
print('ALL', len(allr), med([r['startup_s'] for r in allr]), p90([r['startup_s'] for r in allr]), med([r['ctx_at_first_act'] for r in allr]), med([len(r['reads_before_first_act']) for r in allr]), med([sum(x[2] for x in r['reads_before_first_act']) for r in allr]))
# halt detection: ConductorState title on first read
halts = []
for r in rows:
    for h, verb, n, title, i, t, ctx in r['reads_before_first_act']:
        if 'ConductorState' in title and '·' in title:
            m = re.search(r'halt:\s*([^·]+)', title)
            hv = m.group(1).strip() if m else None
            r['cs_title'] = title
            r['halt_field'] = hv
            break
c = collections.Counter((r.get('halt_field') or 'NONE')[:30] for r in rows)
print(c.most_common(30))
json.dump(rows, open('ignitions_classified.json','w'), indent=1)
