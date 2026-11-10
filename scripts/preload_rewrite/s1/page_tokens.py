"""S1 token calibration: per page and backend, context growth per start-up read (tokens) against
characters read, from TX51GJ's ignitions_classified.json (553 Conductor sessions, 11-01..11-07).
Read-only on the source. Output: s1/page_tokens.json + a table on stdout.

Basis: context growth between a read's message and the next message (the same apportionment as
TX51GJ's page_costs.py), split by backend: opencode = GPT Conductors, claude = Claude Opus Conductors.
'solo' rows are messages that held only that read (no apportionment); 'all' includes batched reads,
apportioned by characters."""
import json, collections, statistics as st, sys

SRC = '/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/program-time-recon/B/ignitions_classified.json'
OUT = '/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/conductor-preload-VSDYWR/s1/page_tokens.json'

rows = json.load(open(SRC))
agg = collections.defaultdict(lambda: {'solo': [], 'all': []})
for r in rows:
    be = r['backend']
    reads = r['reads_before_first_act'] or []
    bymsg = collections.OrderedDict()
    for h, verb, n, title, i, t, ctx in reads:
        bymsg.setdefault(i, []).append((h, verb, n, ctx))
    keys = list(bymsg)
    for k_i, i in enumerate(keys):
        items = bymsg[i]
        ctx0 = items[0][3]
        ctx1 = bymsg[keys[k_i + 1]][0][3] if k_i + 1 < len(keys) else r['ctx_at_first_act']
        if ctx0 is None or ctx1 is None:
            continue
        growth = ctx1 - ctx0
        tot = sum(x[2] for x in items) or 1
        for h, verb, n, ctx in items:
            if verb != 'node.read':
                continue
            a = agg[(str(h), be)]
            a['all'].append((n, growth * n / tot))
            if len(items) == 1:
                a['solo'].append((n, growth))

def summ(pairs):
    if not pairs:
        return None
    ratios = [c / t for c, t in pairs if t > 0]
    return {'n': len(pairs), 'med_chars': st.median(c for c, _ in pairs), 'med_tokens': st.median(t for _, t in pairs),
            'med_chars_per_token': st.median(ratios) if ratios else None}

out = {}
handles = sorted({h for h, _ in agg})
for h in handles:
    rec = {}
    for be in ('opencode', 'claude'):
        a = agg.get((h, be))
        if a:
            rec[be] = {'solo': summ(a['solo']), 'all': summ(a['all'])}
    out[h] = rec
json.dump(out, open(OUT, 'w'), indent=1)

want = sys.argv[1:] or None
print(f"{'handle':14} {'gpt n':>5} {'gpt c/t':>7} {'gpt tok':>8} | {'cl n':>4} {'cl c/t':>6} {'cl tok':>7} {'cl solo n':>9} {'cl solo c/t':>11} | opus/gpt")
for h in handles:
    if want and h not in want:
        continue
    rec = out[h]
    g = (rec.get('opencode') or {}).get('all')
    gs = (rec.get('opencode') or {}).get('solo')
    c = (rec.get('claude') or {}).get('all')
    cs = (rec.get('claude') or {}).get('solo')
    if not g or g['n'] < 20:
        continue
    gr = (gs or g)['med_chars_per_token']
    cr = (cs or c)['med_chars_per_token'] if c else None
    print(f"{h[:14]:14} {g['n']:5} {gr:7.2f} {g['med_tokens']:8.0f} | {(c or {}).get('n', 0):4} {(c or {}).get('med_chars_per_token') or 0:6.2f} {(c or {}).get('med_tokens') or 0:7.0f} {(cs or {}).get('n', 0):9} {(cs or {}).get('med_chars_per_token') or 0:11.2f} | {(gr / cr) if cr else 0:5.2f}")
