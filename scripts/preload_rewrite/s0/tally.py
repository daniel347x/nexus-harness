"""Tally a verdict file against the session's measured load costs: tokens and seconds per verdict, start-up only."""
import json, sys, collections
sys.path.insert(0, 'scripts')
from load_costs import costs
def tally(vpath, rawpath, verbose=False):
    v = json.load(open(vpath))
    d, loads = costs(rawpath)
    tok = collections.Counter(); sec = collections.Counter(); n = collections.Counter(); unk = []
    rows = []
    for L in loads:
        if L['phase'] != 'startup':
            continue
        h = L['handle'] if L['handle'] else L['verb']
        key = h
        if key not in v['verdicts']:
            # try alternate keys
            key = next((k for k in v['verdicts'] if k and h and k in str(h)), None)
        verdict = v['verdicts'][key][0] if key else 'unjudged'
        tok[verdict] += L['est_tokens'] or 0; sec[verdict] += L['est_seconds'] or 0; n[verdict] += 1
        rows.append((verdict, h, L['est_tokens'], L['est_seconds'], L['title'][:70]))
        if verdict == 'unjudged': unk.append(h)
    total_t = sum(tok.values()); total_s = sum(sec.values())
    return {'tokens': dict(tok), 'seconds': dict(sec), 'count': dict(n), 'total_tokens': total_t, 'total_seconds': total_s, 'unjudged': unk, 'rows': rows}
if __name__ == '__main__':
    r = tally(sys.argv[1], sys.argv[2])
    for k in ['used', 'latent', 'unused', 'unjudged']:
        if k in r['tokens']:
            print(f"{k:9} reads={r['count'][k]:3} tokens={int(r['tokens'][k]):7} ({r['tokens'][k]/r['total_tokens']:.0%})  seconds={r['seconds'][k]:6.1f} ({r['seconds'][k]/r['total_seconds']:.0%})")
    print('total start-up read tokens', int(r['total_tokens']), 'seconds', round(r['total_seconds'], 1), 'unjudged', r['unjudged'])
    if '-v' in sys.argv:
        for row in sorted(r['rows'], key=lambda x: -(x[2] or 0)): print(row)
