"""Self-test of check_node.py's matcher: each node's own source text (its carried rows, from the snapshot) must score high.
    python3 -I s3/scripts/selftest_check.py   -> s3/check_selftest.md"""
import collections, json, os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, 's3'))
from check_node import signature, norm, frozen_forms  # noqa: E402
snap = {f: open(os.path.join(ROOT, 'snapshot', f), encoding='utf-8').read().split('\n')
        for f in os.listdir(os.path.join(ROOT, 'snapshot')) if f[:2].isdigit()}
M = [json.loads(l) for l in open(os.path.join(ROOT, 's3/mapping.jsonl'), encoding='utf-8')]
R = [json.loads(l) for l in open(os.path.join(ROOT, 's3/rule_destinations.jsonl'), encoding='utf-8')]
F = [json.loads(l) for l in open(os.path.join(ROOT, 's3/frozen_destinations.jsonl'), encoding='utf-8')]
text = collections.defaultdict(list)
for m in M:
    if m['file'] in snap:
        text[m['node'].replace('.R', '')].append('\n'.join(snap[m['file']][m['lines'][0] - 1:m['lines'][1]]))
for m in M:   # a merged row's rules live at its home: add the home row's text to that node too
    pass
out = ['# check_node self-test: each node against its own source text', '',
       '| node | T1 carried/check/missing | T2 carried/check/missing | frozen present/total |', '|---|---|---|---|']
tot = collections.Counter()
for node in sorted(text):
    nd = norm('\n'.join(text[node]))
    c = collections.Counter()
    for r in R:
        if r['destination'] != node or r['tier'] not in (1, 2):
            continue
        lit, words = signature(r)
        lc = sum(1 for l in lit if norm(l) in nd) / len(lit) if lit else None
        wc = sum(1 for w in words if w in nd) / len(words) if words else 0.0
        k = 'C' if (lc is None or lc >= 0.6) and wc >= 0.45 else ('K' if (lc or 0) >= 0.3 or wc >= 0.25 else 'M')
        c[(r['tier'], k)] += 1
    fz = [f for f in F if f['destination'] == node]
    fp = sum(1 for f in fz if all(norm(x) in nd for x in frozen_forms(f['form'])))
    out.append(f"| {node} | {c[(1,'C')]}/{c[(1,'K')]}/{c[(1,'M')]} | {c[(2,'C')]}/{c[(2,'K')]}/{c[(2,'M')]} | {fp}/{len(fz)} |")
    for k in 'CKM':
        tot[(1, k)] += c[(1, k)]; tot[(2, k)] += c[(2, k)]
    tot['fp'] += fp; tot['ft'] += len(fz)
out.append(f"| **all** | {tot[(1,'C')]}/{tot[(1,'K')]}/{tot[(1,'M')]} | {tot[(2,'C')]}/{tot[(2,'K')]}/{tot[(2,'M')]} | {tot['fp']}/{tot['ft']} |")
open(os.path.join(ROOT, 's3/check_selftest.md'), 'w', encoding='utf-8').write('\n'.join(out) + '\n')
print(out[-1])
