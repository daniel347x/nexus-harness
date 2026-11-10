"""Validate an S1 segment JSONL against schema.md and the rubric's vocabularies.

usage: python3 validate.py FILE.jsonl [--complete FILE_NAME ...]
  --complete: snapshot file names whose segments must tile the whole file (1..N, no gap, no overlap).
Exit 1 on any error; warnings (new trigger ids, unusual patterns) do not fail.
"""
import sys, re, argparse, collections
sys.path.insert(0, __import__('os').path.dirname(__file__))
from s1lib import *

ap = argparse.ArgumentParser()
ap.add_argument('path')
ap.add_argument('--complete', nargs='*', default=[])
a = ap.parse_args()

recs = read_jsonl(a.path)
errs, warns = [], []
E = lambda r, m: errs.append(f"{r.get('id')}: {m}")
W = lambda r, m: warns.append(f"{r.get('id')}: {m}")
cal = calibration()

def trig_ok(r, v, where):
    if v == 'always':
        return
    if not isinstance(v, str) or not v.startswith('trigger:'):
        E(r, f'{where}: {v!r} is not always / trigger:‹act›')
    elif v[8:] not in TRIGGERS:
        W(r, f'{where}: new trigger id {v[8:]!r} (add it to the rubric vocabulary at the merge)')

ids = collections.Counter(r.get('id') for r in recs)
for i, n in ids.items():
    if n > 1:
        errs.append(f'{i}: duplicate id')

for r in recs:
    for k in KEYS:
        if k not in r:
            E(r, f'missing key {k}')
    f = r.get('file')
    if f not in cal['files']:
        E(r, f'unknown file {f}'); continue
    s, e = r['lines']
    nlines = len(file_lines(f))
    if not (1 <= s <= e <= nlines):
        E(r, f'lines {s}-{e} outside 1..{nlines}')
    want = (BASE_IDS.get(f) or f[:2]) + f'-{s:03d}'
    if r['id'] != want:
        E(r, f'id should be {want} (file prefix + start line)')
    if r['topic'] not in TOPICS:
        E(r, f'topic {r["topic"]!r}')
    for t in r['topics_secondary'] or []:
        if t not in TOPICS: E(r, f'secondary topic {t!r}')
        if t == r['topic']: E(r, 'home topic repeated in topics_secondary')
    if len(r['topics_secondary'] or []) > 3:
        E(r, 'more than 3 secondary topics')
    if r['kind'] not in KINDS:
        E(r, f'kind {r["kind"]!r}')
    if not isinstance(r['rationale_inside'], bool):
        E(r, 'rationale_inside must be bool')
    trig_ok(r, r['needed_when'], 'needed_when')
    for v in r['needed_when_also'] or []:
        trig_ok(r, v, 'needed_when_also')
    if r['needed_when_basis'] not in ('explicit', 'implied'):
        E(r, 'needed_when_basis')
    if r['needed_when_basis'] == 'explicit' and not r['needed_when_cite']:
        E(r, 'explicit needed_when without needed_when_cite')
    rc = r['read_claim']
    if rc is not None:
        if not isinstance(rc, dict) or 'claim' not in rc or 'cite' not in rc:
            E(r, 'read_claim must be null or {claim, cite}')
        elif rc['claim'] != 'every-session':
            trig_ok(r, rc['claim'], 'read_claim')
    for v in r['discovery'] or []:
        trig_ok(r, v, 'discovery')
    if not r['readers'] or any(x not in READERS for x in r['readers']):
        E(r, f'readers {r["readers"]!r}')
    m = r['model']
    if m == 'all':
        m = expand_model(m)
    try:
        nonall = False
        for ax in ('self', 'dispatch'):
            t, x = m[ax]['targets'], m[ax]['exclusive']
            if t == 'all':
                if x: E(r, f'model.{ax}: exclusive true with targets all')
            else:
                nonall = True
                if not t or any(v not in MODEL_TARGETS for v in t): E(r, f'model.{ax}.targets {t!r}')
        if nonall and not r['model_note']:
            E(r, 'model_note required when an axis is not all')
    except Exception:
        E(r, 'model must be "all" or {self:{targets,exclusive}, dispatch:{targets,exclusive}}')
    if r['authority'] not in AUTHORITY:
        E(r, f'authority {r["authority"]!r}')
    if r['authority'] != 'neither' and not r['authority_note']:
        E(r, 'authority_note required unless neither')
    for d in r['duplicate'] or []:
        if not str(d.get('group', '')).startswith('dup:'): E(r, f'duplicate group {d.get("group")!r}')
        if d.get('status') not in DUP_STATUS: E(r, f'duplicate status {d.get("status")!r}')
        if d.get('role') not in DUP_ROLE: E(r, f'duplicate role {d.get("role")!r}')
        if d.get('status') == 'deliberate' and not d.get('why'): E(r, 'deliberate duplicate without why')
    for fz in r['frozen'] or []:
        if fz.get('type') not in FROZEN_TYPES: E(r, f'frozen type {fz.get("type")!r}')
        if not fz.get('form') or not fz.get('consumer'): E(r, 'frozen needs form and consumer')
        ln = fz.get('line')
        if not isinstance(ln, int) or not (s <= ln <= e): E(r, f'frozen line {ln} outside the segment')
    if not isinstance(r['worker_obligation'], bool):
        E(r, 'worker_obligation must be bool')
    if r['support_duty'] is not None and r['support_duty'] not in SUPPORT_DUTIES:
        E(r, f'support_duty {r["support_duty"]!r}')
    rules = r['rules'] or []
    if r['kind'] in NORMATIVE_KINDS and not rules:
        W(r, f'kind {r["kind"]} with no rules (fine only for non-normative text; say so in notes)')
    for j, ru in enumerate(rules, 1):
        if ru.get('id') != f"{r['id']}-r{j}":
            E(r, f"rule {j} id should be {r['id']}-r{j}")
        if ru.get('tier') not in (1, 2, 3): E(r, f'rule {j} tier')
        who = ru.get('who', '')
        if not (who in WHO_FIXED or re.fullmatch(r'W:[A-Za-z_]+', who or '')): E(r, f'rule {j} who {who!r}')
        if ru.get('modal') not in MODALS: E(r, f'rule {j} modal')
        if ru.get('modal') == 'should' and ru.get('tier') != 3: E(r, f'rule {j}: should only at tier 3')
        if not ru.get('what') or not ru.get('when'): E(r, f'rule {j} needs what and when')
        if ru.get('model'):
            try:
                for ax in ('self', 'dispatch'):
                    ru['model'][ax]['targets']
            except Exception:
                E(r, f'rule {j} model object malformed')

by_file = collections.defaultdict(list)
for r in recs:
    by_file[r['file']].append(tuple(r['lines']))
for f, spans in by_file.items():
    spans.sort()
    for (s1, e1), (s2, e2) in zip(spans, spans[1:]):
        if s2 <= e1:
            errs.append(f'{f}: overlap {s1}-{e1} / {s2}-{e2}')
for f in a.complete:
    spans = sorted(by_file.get(f, []))
    n = len(file_lines(f))
    pos = 1
    for s, e in spans:
        if s != pos:
            errs.append(f'{f}: gap {pos}-{s - 1}')
        pos = e + 1
    if pos != n + 1:
        errs.append(f'{f}: not covered to the end ({pos}..{n})')

for w in warns:
    print('WARN', w)
for x in errs:
    print('ERROR', x)
print(f'{len(recs)} segments, {len(errs)} errors, {len(warns)} warnings')
sys.exit(1 if errs else 0)
