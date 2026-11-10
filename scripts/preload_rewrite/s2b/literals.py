#!/usr/bin/env python3
"""Mechanical check: every backticked span, AP handle and 8-hex handle in a source page must appear in its runtime or rationale draft."""
import re, sys, os, glob
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SNAP = os.path.join(os.path.dirname(ROOT), 'snapshot')
def lits(t):
    s = set(re.findall(r'`([^`\n]+)`', t))
    s |= set(re.findall(r'\[ap:[A-Z0-9]{6}\]', t))
    s |= set(re.findall(r'(?<![0-9a-f])[0-9a-f]{8}(?![0-9a-f])', t))
    return s
for base in sys.argv[1:]:
    src = glob.glob(os.path.join(SNAP, base + '.*'))[0]
    s = open(src, encoding='utf-8').read()
    r = open(os.path.join(ROOT, base + '.runtime.md'), encoding='utf-8').read()
    ra = os.path.join(ROOT, base + '.rationale.md')
    r += open(ra, encoding='utf-8').read() if os.path.exists(ra) else ''
    miss = sorted(l for l in lits(s) if l not in r)
    print(f'== {base}: {len(lits(s))} literals, {len(miss)} missing')
    for m in miss: print('  ', m)
