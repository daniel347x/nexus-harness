"""Merge helper session files (sessions/NAME.json, page_use_first_pass) and lead verdicts (verdicts/NAME.json) with the
deterministic load costs (raw/NAME.json via load_costs.py). Lead verdicts override helper verdicts per handle.
Writes agg/NAME.json and prints a per-session tally."""
import json, sys, os, glob, collections
sys.path.insert(0, 'scripts')
from load_costs import costs
os.makedirs('agg', exist_ok=True)
def norm(h):
    return (h or '').strip()
def load_verdicts(name):
    v = {}
    src = {}
    hp = f'sessions/{name}.json'
    if os.path.exists(hp):
        try:
            hj = json.load(open(hp))
        except Exception as e:
            print('BAD JSON', hp, e); hj = {}
        for row in hj.get('page_use_first_pass', []) or []:
            h = norm(row.get('handle'))
            if h: v[h] = (row.get('verdict'), row.get('why')); src[h] = 'helper'
    lp = f'verdicts/{name}.json'
    if os.path.exists(lp):
        for h, (vv, why) in json.load(open(lp))['verdicts'].items():
            v[norm(h)] = (vv, why); src[norm(h)] = 'lead'
    return v, src
def run(name):
    v, src = load_verdicts(name)
    d, loads = costs(f'raw/{name}.json')
    tok = collections.Counter(); sec = collections.Counter(); n = collections.Counter(); rows = []
    for L in loads:
        if L['phase'] != 'startup': continue
        h = norm(L['handle'] if L['handle'] else L['verb'])
        verdict, why = v.get(h, (None, None))
        if verdict is None:
            k = next((k for k in v if k and h and (k in h or h in k)), None)
            verdict, why = v.get(k, ('unjudged', None))
        verdict = (verdict or 'unjudged').split()[0].strip(' ,;:').lower()
        if verdict not in ('used', 'latent', 'unused'): verdict = 'unjudged'
        tok[verdict] += L['est_tokens'] or 0; sec[verdict] += L['est_seconds'] or 0; n[verdict] += 1
        rows.append({'idx': L['idx'], 'handle': h, 'title': L['title'], 'out_chars': L['out_chars'], 'est_tokens': L['est_tokens'], 'est_seconds': L['est_seconds'], 'verdict': verdict, 'why': why, 'judge': src.get(h, 'helper?')})
    T = sum(tok.values()) or 1; S = sum(sec.values()) or 1
    first = next((m for m in d['messages'] if m['idx'] == d['first_act_idx']), None)
    out = {'name': name, 'sid': d['sid'], 'first_act_idx': d['first_act_idx'], 'ctx_at_first_act': first.get('ctx_in') if first else None,
           'startup_s': round((first['created'] - d['messages'][0]['created']) / 1000, 1) if first else None,
           'tokens': dict(tok), 'seconds': dict(sec), 'count': dict(n), 'total_tokens': T, 'total_seconds': S, 'rows': rows}
    json.dump(out, open(f'agg/{name}.json', 'w'), indent=1, ensure_ascii=False)
    def pc(k): return f"{int(tok.get(k,0)):7} {tok.get(k,0)/T:4.0%} {sec.get(k,0):6.1f}s"
    print(f"{name:12} start {out['startup_s']:6}s ctx {out['ctx_at_first_act']} | used {pc('used')} | latent {pc('latent')} | unused {pc('unused')} | unjudged {pc('unjudged')} n={n.get('unjudged',0)}")
    return out
if __name__ == '__main__':
    names = sys.argv[1:] or sorted(set(os.path.basename(p)[:-5] for p in glob.glob('sessions/*.json') + glob.glob('verdicts/*.json')))
    for nm in names:
        if os.path.exists(f'raw/{nm}.json'): run(nm)
