"""Start-up tokens and seconds by bucket, per program and backend (median per session, and share of the session's load)."""
import json, re, collections, statistics as st
rows = json.load(open('ignitions_classified.json'))
REQ = {'[ap:RDT0YE]','[ap:QJ37XO]','[ap:AVALD2]','[ap:93GK36]','5f9031b7','[ap:Y4DHSH]','[ap:47K1C8]','a780c082','685c9469','b51a72c2','[ap:5W33HC]','[ap:QZHOPS]','[ap:U0PDIS]','[ap:QBMHEQ]','[ap:EZ6JGQ]','[ap:O2QNOF]','[ap:ZLKE2H]','[ap:93TLNH]','f382b87e'}
def bucket(h, verb, title):
    h = h if isinstance(h, str) else ''
    t = title or ''
    if h == '[ap:QE4RXD]': return '1 INIT'
    if h in REQ: return '2 INIT section 2 reads'
    if re.search(r'Worker Clause ·|Conductor guidance ·|subshelf|AUDIENCE: CONDUCTOR · Brief Template|PARALLEL PROGRAMS|HOW TO RUN THE TESTS|RUNNING THE MEALPLAN TESTS|TESTS AND THE TEST ANALYST', t): return '3 conductor clauses + guidance'
    if re.search(r'\] Block · |Role manual ·|^Block · ', t): return '4 block recipes + manuals'
    if re.search(r'project map|SLICE CATALOG|ESTATE ·|AGENT INSTRUCTIONS|README|Dashboard Anatomy|SESSION-INIT PROMPT|CARTOGRAPHER|The Manager App|operating guide|docs', t, re.I) or verb in ('glimpse.run', 'glimpse.estate', 'anchor.dock.render') or 'file.' in verb: return '5 maps, catalogs, docs'
    return '6 program records + other'
agg = collections.defaultdict(lambda: collections.defaultdict(list))
for r in rows:
    reads = r['reads_before_first_act']
    if not reads: continue
    bymsg = collections.OrderedDict()
    for x in reads: bymsg.setdefault(x[4], []).append(x)
    keys = list(bymsg)
    tok = collections.Counter(); sec = collections.Counter(); cnt = collections.Counter()
    for k, i in enumerate(keys):
        items = bymsg[i]; ctx0 = items[0][6]; t0 = items[0][5]
        if k + 1 < len(keys): ctx1 = bymsg[keys[k+1]][0][6]; t1 = bymsg[keys[k+1]][0][5]
        else: ctx1 = r['ctx_at_first_act']; t1 = r['startup_s']
        g = (ctx1 - ctx0) if (ctx1 and ctx0) else 0; s = (t1 - t0) if (t1 is not None and t0 is not None) else 0
        tot = sum(x[2] for x in items) or 1
        for x in items:
            b = bucket(x[0], x[1], re.sub(r'^\[name: not editable\] ', '', x[3]))
            tok[b] += g * x[2] / tot; sec[b] += s * x[2] / tot; cnt[b] += 1
    T = sum(tok.values()) or 1
    key = ('GPT' if r['backend'] == 'opencode' else 'Claude', r['prog'])
    for b in set(list(tok) + ['1 INIT','2 INIT section 2 reads','3 conductor clauses + guidance','4 block recipes + manuals','5 maps, catalogs, docs','6 program records + other']):
        agg[key][b].append((tok[b], sec[b], cnt[b], tok[b] / T))
    agg[(key[0], 'ALL')]
    for b in tok: pass
    for b in set(list(tok) + ['1 INIT','2 INIT section 2 reads','3 conductor clauses + guidance','4 block recipes + manuals','5 maps, catalogs, docs','6 program records + other']):
        agg[(key[0], 'ALL')][b].append((tok[b], sec[b], cnt[b], tok[b] / T))
out = {}
for key in sorted(agg):
    print('==', key, 'sessions', len(next(iter(agg[key].values()))))
    for b in sorted(agg[key]):
        v = agg[key][b]
        print(f"  {b:34} med tokens {int(st.median([a for a, s, c, f in v])):7}  mean {int(sum(a for a, s, c, f in v)/len(v)):7}  med s {st.median([s for a, s, c, f in v]):6.1f}  med reads {st.median([c for a, s, c, f in v]):4}  mean share {sum(f for a, s, c, f in v)/len(v):.0%}")
        out[f'{key[0]}/{key[1]}/{b}'] = {'median_tokens': st.median([a for a, s, c, f in v]), 'mean_tokens': sum(a for a, s, c, f in v) / len(v), 'median_seconds': st.median([s for a, s, c, f in v]), 'median_reads': st.median([c for a, s, c, f in v]), 'mean_share': sum(f for a, s, c, f in v) / len(v)}
json.dump(out, open('buckets.json', 'w'), indent=1)
