#!/usr/bin/env python3
"""Sizes of S2b drafts against the S0 snapshot. Strips the ⟦…⟧ source-map markers before counting runtime text."""
import re, sys, glob, os, csv
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SNAP = os.path.join(os.path.dirname(ROOT), 'snapshot')
MARK = re.compile(r'\s?⟦[^⟧]*⟧')
def clean(t):
    t = MARK.sub('', t)
    t = re.sub(r'\n{3,}', '\n\n', t)
    return t
def feats(t):
    return dict(chars=len(t), bold=t.count('**')//2, handles=len(re.findall(r'\[ap:[A-Z0-9]{6}\]', t)),
                hex8=len(re.findall(r'`[0-9a-f]{8}`', t)), emoji=len(re.findall(r'[\U0001F300-\U0001FAFF☀-➿⬀-⯿]', t)))
rows = []
for f in sorted(glob.glob(os.path.join(ROOT, '*.runtime.md'))):
    base = os.path.basename(f).replace('.runtime.md', '')
    src = [p for p in glob.glob(os.path.join(SNAP, base + '.*'))]
    if not src: continue
    s = open(src[0], encoding='utf-8').read()
    r = clean(open(f, encoding='utf-8').read())
    ra = os.path.join(ROOT, base + '.rationale.md')
    rat = clean(open(ra, encoding='utf-8').read()) if os.path.exists(ra) else ''
    fs, fr = feats(s), feats(r)
    rows.append((base, fs['chars'], fr['chars'], len(rat), round(100*(1-fr['chars']/fs['chars']),1), fs['bold'], fr['bold'], fs['handles'], fr['handles'], fs['emoji'], fr['emoji']))
print('page src_chars run_chars rat_chars cut% bold(s/r) handles(s/r) emoji(s/r)')
for r in rows: print(*r)
