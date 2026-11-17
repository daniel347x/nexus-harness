"""Fill the script-owned keys of S1 segment records: chars, tokens {opus, gpt, basis}, load_today; expand the
"model": "all" shorthand; order keys as schema.md. Never edits judgment keys.

usage: python3 seg_tokens.py IN.jsonl [IN2.jsonl ...] -o OUT.jsonl
"""
import sys, json, argparse
sys.path.insert(0, __import__('os').path.dirname(__file__))
from s1lib import *

ap = argparse.ArgumentParser()
ap.add_argument('inputs', nargs='+')
ap.add_argument('-o', '--out', required=True)
a = ap.parse_args()

cal = calibration()
cache = {}
recs = []
for path in a.inputs:
    recs.extend(read_jsonl(path))

def load_today(f, kind, s, e):
    if kind == 'base':
        return 'base'
    if kind == 'peek':
        return 'peek'
    if kind == 'always':
        return 'always'
    if kind == 'always_partial':
        if in_ranges(s, e, STARTUP_SECTIONS.get(f, [])):
            return 'always'
        if overlaps(s, e, STARTUP_SECTIONS.get(f, [])):
            return 'always-mixed'  # a segment straddling a startup-section boundary: split it
        return 'always-partial-extra'
    if kind == 'conditional':
        if in_ranges(s, e, NAMED_SECTIONS.get(f, [])):
            return 'conditional-named-section'
        return 'conditional'
    return kind

out = []
for r in sorted(recs, key=lambda r: (r['file'], r['lines'][0])):
    f = r['file']
    c = cal['files'].get(f)
    if c is None:
        raise SystemExit(f"{r.get('id')}: unknown file {f}")
    lines = cache.setdefault(f, file_lines(f))
    s, e = r['lines']
    ch = span_chars(lines, s, e)
    share = ch / c['chars'] if c['chars'] else 0
    r['chars'] = ch
    r['tokens'] = {'opus': round(c['opus_tokens'] * share), 'gpt': round(c['gpt_tokens'] * share),
                   'basis': f"page share {share:.4f} of {f.split('/')[-1][:2]}: GPT {c['gpt_tokens']} "
                            f"({c['chars']} chars / {c['gpt_cpt']} c/t, {c['basis'].split(':')[0]}), Opus = GPT x {cal['opus_ratio']}"}
    r['load_today'] = load_today(f, c['kind'], s, e)
    r['model'] = expand_model(r.get('model'))
    for k in KEYS:
        r.setdefault(k, None)
    out.append({k: r[k] for k in KEYS})

with open(a.out, 'w', encoding='utf-8') as fh:
    for r in out:
        fh.write(json.dumps(r, ensure_ascii=False) + '\n')
print(f'{len(out)} segments → {a.out}')
