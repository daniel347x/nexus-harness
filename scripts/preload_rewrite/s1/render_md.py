"""Generated Markdown view of an S1 segment JSONL (never hand-edited), plus the breakdowns.

usage: python3 render_md.py FILE.jsonl -o OUT.md
"""
import sys, json, argparse, collections
sys.path.insert(0, __import__('os').path.dirname(__file__))
from s1lib import *

ap = argparse.ArgumentParser()
ap.add_argument('path')
ap.add_argument('-o', '--out', required=True)
a = ap.parse_args()
recs = read_jsonl(a.path)

def ax(m, k):
    t = m[k]['targets']
    return 'all' if t == 'all' else ','.join(t) + (' (excl)' if m[k]['exclusive'] else '')

L = [f'# S1 segment table · generated from `{a.path.split("/")[-1]}`', '',
     f'{len(recs)} segments · {sum(len(r["rules"] or []) for r in recs)} rule lines. Tokens: page-calibrated character shares (Opus = GPT × 1.5).', '']

def table(title, key):
    agg = collections.defaultdict(lambda: [0, 0, 0])
    for r in recs:
        k = key(r)
        for kk in (k if isinstance(k, list) else [k]):
            agg[kk][0] += 1; agg[kk][1] += r['tokens']['opus']; agg[kk][2] += r['tokens']['gpt']
    L.extend([f'## By {title}', '', f'| {title} | segments | Opus tokens | GPT tokens |', '|---|---:|---:|---:|'])
    for k, (n, o, g) in sorted(agg.items(), key=lambda kv: -kv[1][1]):
        L.append(f'| {k} | {n} | {o} | {g} |')
    L.append('')

table('home topic', lambda r: r['topic'])
table('kind', lambda r: r['kind'])
table('needed-when', lambda r: r['needed_when'])
table('load today', lambda r: r['load_today'])
table('reader', lambda r: r['readers'])
table('model (self axis)', lambda r: ax(r['model'], 'self'))
table('model (dispatch axis)', lambda r: ax(r['model'], 'dispatch'))
table('support duty', lambda r: r['support_duty'] or '—')
table('authority', lambda r: r['authority'])

tiers = collections.Counter(ru['tier'] for r in recs for ru in r['rules'] or [])
L.extend(['## Rule lines by tier', '', ' · '.join(f'tier {t}: {n}' for t, n in sorted(tiers.items())), ''])

groups = collections.defaultdict(list)
for r in recs:
    for d in r['duplicate'] or []:
        groups[d['group']].append((r['id'], d['status'], d['role'], d.get('why')))
L.extend(['## Duplicate groups', '', '| group | members (id · status · role) |', '|---|---|'])
for g, ms in sorted(groups.items()):
    L.append(f'| `{g}` | ' + '<br>'.join(f'{i} · {s} · {ro}' + (f' — {w}' if w else '') for i, s, ro, w in ms) + ' |')
L.append('')

L.extend(['## Frozen grammars', '', '| id | type | form | consumer |', '|---|---|---|---|'])
for r in recs:
    for fz in r['frozen'] or []:
        L.append(f"| {r['id']} | {fz['type']} | `{fz['form'].replace('|', '¦')}` | {fz['consumer'].replace('|', '¦')} |")
L.append('')

L.append('## Segments')
for r in recs:
    m = r['model']
    L.extend(['', f"### {r['id']} · `{r['file']}:{r['lines'][0]}-{r['lines'][1]}` · {r['title']}", '',
              f"- **topic** {r['topic']}" + (f" (+ {', '.join(r['topics_secondary'])})" if r['topics_secondary'] else '') +
              f" · **kind** {r['kind']}" + (' (rationale inside)' if r['rationale_inside'] else '') +
              f" · **tokens** Opus {r['tokens']['opus']} / GPT {r['tokens']['gpt']} · **load today** {r['load_today']}",
              f"- **needed** {r['needed_when']} ({r['needed_when_basis']}" + (f": {r['needed_when_cite']}" if r['needed_when_cite'] else '') + ')' +
              (f" · also {', '.join(r['needed_when_also'])}" if r['needed_when_also'] else '') +
              (f" · **read claim** {r['read_claim']['claim']}" if r['read_claim'] else '') +
              (f" · **discovery** {', '.join(r['discovery'])}" if r['discovery'] else ''),
              f"- **readers** {', '.join(r['readers'])} · **model** self {ax(m, 'self')} · dispatch {ax(m, 'dispatch')}" +
              (f" ({r['model_note']})" if r['model_note'] else '') +
              f" · **authority** {r['authority']}" + (f" ({r['authority_note']})" if r['authority_note'] else '') +
              (' · **worker obligation**' if r['worker_obligation'] else '') +
              (f" · **support duty** {r['support_duty']}" if r['support_duty'] else '')])
    if r['duplicate']:
        L.append('- **duplicate** ' + '; '.join(f"{d['group']} {d['status']} {d['role']}" for d in r['duplicate']))
    if r['frozen']:
        L.append('- **frozen** ' + '; '.join(f"{fz['type']} `{fz['form']}` ← {fz['consumer']}" for fz in r['frozen']))
    for ru in r['rules'] or []:
        L.append(f"  - T{ru['tier']} · {ru['who']} · {ru['modal']} · {ru['what']} · *{ru['when']}*" +
                 (f" `[{ru['key']}]`" if ru.get('key') else ''))
    if r['notes']:
        L.append(f"- *note:* {r['notes']}")
open(a.out, 'w', encoding='utf-8').write('\n'.join(L) + '\n')
print(f'wrote {a.out}')
