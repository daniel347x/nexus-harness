"""Check a drafted shadow node against its share of the rule inventory.

    python3 -I s3/check_node.py --node A1 --text /path/to/draft.md [--carry carry.tsv] [--strict] [--list]

Reads s3/rule_destinations.jsonl and s3/frozen_destinations.jsonl (written by s3/scripts/map_segments.py) and reports,
for the node:
  * every tier-1 and tier-2 rule whose destination is the node: CARRIED · CHECK · MISSING;
  * every frozen grammar whose destination is the node: present verbatim or MISSING.

Matching is mechanical and transparent. A rule's signature is its literal tokens (handles, backticked literals,
quoted phrases, ALL-CAPS terms, snake_case keys) and its content words (5+ letters, not stopwords), taken from the
rule's `what` and `when`. CARRIED = a --carry quote for the rule appears in the draft, or literal coverage >= 0.6
and content coverage >= 0.45; CHECK = partial; MISSING = little or none. CHECK and MISSING are prompts to look,
not verdicts: a rule restated in other words scores low on content words. --carry takes a TSV (rule_id<TAB>exact
sentence from the draft) the drafter writes for the rules it carries in new words; the script verifies the sentence
is in the draft. --strict exits 1 when a tier-1 rule is MISSING or a frozen grammar is absent. --list prints the
node's rules and grammars as a drafting checklist.
"""
import argparse, json, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
STOP = set('''about above after again against always another anything apply because before being below between
both cannot could during either every first from have having here into itself later least never other others
otherwise rather second should since still their there these thing those through under until unless where which
while within without would yours whose what when your that this with them they then than also once only each
same such some more most must make makes made does done gets give given goes like just over very well'''.split())


def norm(s):
    s = s.replace('`', '').replace('**', '').replace('’', "'").replace('“', '"').replace('”', '"')
    return re.sub(r'\s+', ' ', s).lower()


def signature(rule):
    text = f"{rule.get('what') or ''} {rule.get('when') or ''}"
    lit = set()
    lit.update(re.findall(r'\[ap:[A-Z0-9]{6}\]', text))
    lit.update(re.findall(r'\b[0-9a-f]{8}\b', text))
    lit.update(t.strip() for t in re.findall(r'`([^`]{2,60})`', text))
    lit.update(t.strip() for t in re.findall(r'"([^"]{3,60})"', text))
    lit.update(re.findall(r'\b[A-Z][A-Z_]{2,}\b', text))
    lit.update(re.findall(r'\b[a-z]+_[a-z_]+\b', text))
    words = {w for w in re.findall(r"[a-z][a-z'-]{4,}", text.lower()) if w not in STOP}
    return {l for l in lit if l.strip()}, words


def frozen_forms(form):
    """The literal pieces of a frozen-grammar form: S1 writes alternatives with ' · ' or ' | ', describes with
    (parentheses) and marks variable parts with … / ... / ‹placeholders›; only the literal pieces must survive."""
    form = re.sub(r'\([^)]*\)', ' ', form or '')
    parts = re.split(r'\s+·\s+|\s+\|\s+|\.\.\.|…|‹[^›]*›|<[^>]*>|\bNNN\b|\bN\b', form)
    out = []
    for p in parts:
        p = p.strip().strip('`').strip().strip(',;:').strip()
        if len(p) >= 3:
            out.append(p)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--node', required=True)
    ap.add_argument('--text')
    ap.add_argument('--carry')
    ap.add_argument('--strict', action='store_true')
    ap.add_argument('--list', action='store_true')
    ap.add_argument('--rules', default=os.path.join(HERE, 'rule_destinations.jsonl'))
    ap.add_argument('--frozen', default=os.path.join(HERE, 'frozen_destinations.jsonl'))
    a = ap.parse_args()

    rules = [r for r in map(json.loads, open(a.rules, encoding='utf-8'))
             if r['destination'] == a.node and r['tier'] in (1, 2)]
    frozen = [f for f in map(json.loads, open(a.frozen, encoding='utf-8')) if f['destination'] == a.node]
    if a.list:
        print(f'# {a.node}: {sum(r["tier"] == 1 for r in rules)} tier-1, {sum(r["tier"] == 2 for r in rules)} tier-2 rules, {len(frozen)} frozen grammars')
        for r in sorted(rules, key=lambda r: (r['tier'], r['rule_id'])):
            print(f"T{r['tier']} {r['rule_id']} [{r['who']} {r['modal']}] {r['what']}" + (f" — when: {r['when']}" if r.get('when') else ''))
        for f in frozen:
            print(f"FROZEN {f['segment']} {f['type']}: {f['form']}  ({f['consumer']})")
        if not a.text:
            return 0
    if not a.text:
        ap.error('--text is required unless --list')

    draft = open(a.text, encoding='utf-8').read()
    nd = norm(draft)
    carry = {}
    if a.carry:
        for line in open(a.carry, encoding='utf-8'):
            if '\t' in line:
                rid, quote = line.rstrip('\n').split('\t', 1)
                carry[rid.strip()] = quote.strip()

    results = {'CARRIED': [], 'CHECK': [], 'MISSING': []}
    for r in rules:
        if r['rule_id'] in carry and norm(carry[r['rule_id']]) in nd:
            results['CARRIED'].append((r, 1.0, 1.0, 'carry quote'))
            continue
        lit, words = signature(r)
        lc = sum(1 for l in lit if norm(l) in nd) / len(lit) if lit else None
        wc = sum(1 for w in words if w in nd) / len(words) if words else 0.0
        if (lc is None or lc >= 0.6) and wc >= 0.45:
            k = 'CARRIED'
        elif (lc or 0) >= 0.3 or wc >= 0.25:
            k = 'CHECK'
        else:
            k = 'MISSING'
        results[k].append((r, lc, wc, ''))
    fz_missing = []
    for f in frozen:
        forms = frozen_forms(f['form'])
        absent = [x for x in forms if norm(x) not in nd]
        if forms and absent:
            fz_missing.append((f, absent))

    t1 = {k: sum(1 for r, *_ in v if r['tier'] == 1) for k, v in results.items()}
    t2 = {k: sum(1 for r, *_ in v if r['tier'] == 2) for k, v in results.items()}
    print(f"# check_node · {a.node} · {os.path.basename(a.text)}")
    print(f"tier 1: {t1['CARRIED']} carried · {t1['CHECK']} check · {t1['MISSING']} missing (of {sum(t1.values())})")
    print(f"tier 2: {t2['CARRIED']} carried · {t2['CHECK']} check · {t2['MISSING']} missing (of {sum(t2.values())})")
    print(f"frozen grammars: {len(frozen) - len(fz_missing)} present · {len(fz_missing)} with a form absent (of {len(frozen)})")
    for k in ('MISSING', 'CHECK'):
        for r, lc, wc, _ in sorted(results[k], key=lambda x: (x[0]['tier'], x[0]['rule_id'])):
            lcs = '–' if lc is None else f'{lc:.2f}'
            print(f"{k:7s} T{r['tier']} {r['rule_id']} (lit {lcs} · words {wc:.2f}) {r['what'][:150]}")
    for f, absent in fz_missing:
        print(f"FROZEN  {f['segment']} {f['type']}: absent {absent[:3]}  ({(f.get('consumer') or '')[:80]})")
    if a.strict and (t1['MISSING'] or fz_missing):
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
