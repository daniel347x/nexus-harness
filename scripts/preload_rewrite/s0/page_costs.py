"""Per-page start-up cost across every Conductor session: frequency, chars, tokens (ctx growth), seconds;
and per-session headroom after loading. Input: ignitions_classified.json (extract_session.py --ignitions)."""
import json, collections, statistics as st, re, sys
rows = json.load(open('ignitions_classified.json'))
GPT_TARGET = 392400
def med(xs):
    xs = [x for x in xs if x is not None]
    return st.median(xs) if xs else None
TOOLKIT_REQ = {'[ap:QE4RXD]':'INIT','[ap:RDT0YE]':'PROCEED HERE','[ap:QJ37XO]':'KEY & GLOSSARY','[ap:AVALD2]':'ORG TOOLKIT','[ap:93GK36]':'UNIVERSAL RULES','5f9031b7':'BLOCKS root','[ap:Y4DHSH]':'DISPATCH SCHEMA','[ap:47K1C8]':'WORKER CLAUSES root','a780c082':'Role manuals impl shelf','685c9469':'Role manuals auth shelf','b51a72c2':'CONDUCTOR GUIDANCE shelf','[ap:5W33HC]':'BOOTSTRAP','[ap:QZHOPS]':'StageConfiguration schema','[ap:U0PDIS]':'ConductorState schema','[ap:QBMHEQ]':'SNAPSHOT MAP schema','[ap:EZ6JGQ]':'CONTEXT REGIME','[ap:O2QNOF]':'PROGRAM INTERFACE','[ap:ZLKE2H]':'HUMAN-READABLE REPORTING','[ap:93TLNH]':'BLOCK INDEX','f382b87e':'Toolkit peek'}
agg = collections.defaultdict(lambda: {'n':0,'chars':[],'tok':[],'sec':[],'title':''})
sess = []
for r in rows:
    reads = r['reads_before_first_act']
    if not reads: continue
    # group reads by message idx to apportion ctx growth and seconds
    bymsg = collections.OrderedDict()
    for h, verb, n, title, i, t, ctx in reads:
        bymsg.setdefault(i, []).append((h, verb, n, title, t, ctx))
    keys = list(bymsg)
    cat_tok = collections.Counter(); cat_sec = collections.Counter()
    for k_i, i in enumerate(keys):
        items = bymsg[i]
        ctx0 = items[0][5]; t0 = items[0][4]
        if k_i + 1 < len(keys):
            nxt = bymsg[keys[k_i+1]][0]; ctx1 = nxt[5]; t1 = nxt[4]
        else:
            ctx1 = r['ctx_at_first_act']; t1 = r['startup_s']
        growth = (ctx1 - ctx0) if (ctx1 is not None and ctx0 is not None) else None
        secs = (t1 - t0) if (t1 is not None and t0 is not None) else None
        tot = sum(x[2] for x in items) or 1
        for h, verb, n, title, t, ctx in items:
            key = h if isinstance(h, str) else str(h)
            a = agg[(key, verb)]
            a['n'] += 1; a['chars'].append(n)
            if growth is not None: a['tok'].append(growth * n / tot)
            if secs is not None: a['sec'].append(secs * n / tot)
            if not a['title']: a['title'] = re.sub(r'^\[name: not editable\] ', '', title)[:90]
            cat = TOOLKIT_REQ.get(key, 'other')
            cat = 'INIT' if cat == 'INIT' else ('toolkit-required' if cat != 'other' else 'other')
            if growth is not None: cat_tok[cat] += growth * n / tot
            if secs is not None: cat_sec[cat] += secs * n / tot
    sess.append({'sid': r['sid'], 'prog': r['prog'], 'backend': r['backend'], 'startup_s': r['startup_s'], 'ctx': r['ctx_at_first_act'],
                 'tok_init': cat_tok['INIT'], 'tok_req': cat_tok['toolkit-required'], 'tok_other': cat_tok['other'],
                 'sec_init': cat_sec['INIT'], 'sec_req': cat_sec['toolkit-required'], 'sec_other': cat_sec['other'], 'n_reads': len(reads)})
N = len(sess)
print('sessions', N)
print('\nPer page (start-up reads), sorted by total tokens across sessions:')
tab = []
for (h, verb), a in agg.items():
    tab.append((sum(a['tok']), h, verb, a))
tab.sort(reverse=True)
print(f"{'handle':14} {'verb':16} {'n':>4} {'share':>6} {'med_chars':>9} {'med_tok':>8} {'med_s':>6}  title")
lines = []
for tot, h, verb, a in tab[:70]:
    line = f"{h[:14]:14} {verb[:16]:16} {a['n']:4} {a['n']/N:6.2f} {int(med(a['chars']) or 0):9} {int(med(a['tok']) or 0):8} {(med(a['sec']) or 0):6.1f}  {a['title']}"
    print(line)
json.dump([{'handle': h, 'verb': verb, 'n': a['n'], 'share': a['n']/N, 'med_chars': med(a['chars']), 'med_tokens': med(a['tok']), 'med_seconds': med(a['sec']), 'sum_tokens': sum(a['tok']), 'sum_seconds': sum(a['sec']), 'title': a['title']} for tot, h, verb, a in tab], open('page_costs.json', 'w'), indent=1)
json.dump(sess, open('session_startup.json', 'w'), indent=1)
print('\nPer program/backend medians: startup_s, ctx_at_first_act, tok INIT/required/other, sec INIT/required/other, GPT headroom to 392,400')
g = collections.defaultdict(list)
for s in sess: g[(s['prog'], s['backend'][:6])].append(s)
for k in sorted(g):
    ss = g[k]
    hr = [GPT_TARGET - s['ctx'] for s in ss if s['ctx']] if k[1] == 'openco' else []
    over = sum(1 for x in hr if x <= 0)
    print(k, len(ss), int(med([s['startup_s'] for s in ss])), int(med([s['ctx'] for s in ss])), int(med([s['tok_init'] for s in ss])), int(med([s['tok_req'] for s in ss])), int(med([s['tok_other'] for s in ss])), round(med([s['sec_init'] for s in ss]),1), round(med([s['sec_req'] for s in ss]),1), round(med([s['sec_other'] for s in ss]),1), ('headroom med %d, <=0: %d, <50K: %d' % (med(hr), over, sum(1 for x in hr if x < 50000))) if hr else '')
