"""S1 page calibration: per snapshot file, characters, measured GPT chars-per-token, GPT and Opus tokens.

Basis (stated once, used by every seat through seg_tokens.py):
- GPT tokens of a page = page chars / the page's measured GPT chars-per-token: the median of context growth per
  start-up node.read over TX51GJ's 467 GPT Conductor sessions (11-01..11-07), from s1/page_tokens.json
  ('opencode' 'all', used when n >= 20). Fewer than 20 GPT reads: DEFAULT_GPT_CPT, the median over the
  snapshot pages that have >= 20. The two peeks use PEEK_GPT_CPT (dock.peek reads, 535 sessions).
- Opus tokens = GPT tokens x OPUS_RATIO. Measured: INIT 1.48 (83 solo Claude reads, 2.75 chars/token),
  DISPATCH SCHEMA 1.52 (12 solo), StageConfiguration 1.54 (9 solo); the plan's range is 1.4-1.55x.
- A segment's tokens = page tokens x (segment chars / page chars) (seg_tokens.py).
Base files have no per-read measurement: DEFAULT_GPT_CPT, same Opus ratio.
"""
import json, statistics as st, os

ROOT = '/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/conductor-preload-VSDYWR'
SNAP = ROOT + '/snapshot'
PT = json.load(open(ROOT + '/s1/page_tokens.json'))
MAN = json.load(open(SNAP + '/manifest.json'))
OPUS_RATIO = 1.5
PEEK_GPT_CPT = 3.11
MIN_N = 20

def key_for(p):
    return f"[ap:{p['ap_id']}]" if p.get('ap_id') else p['uuid'][:8]

measured = {}
for p in MAN['pages']:
    rec = (PT.get(key_for(p)) or {}).get('opencode', {}).get('all')
    if rec and rec['n'] >= MIN_N and p['kind'] != 'peek':
        measured[p['file']] = (rec['med_chars_per_token'], rec['n'])
DEFAULT_GPT_CPT = round(st.median(v[0] for v in measured.values()), 3)

out = {'basis': __doc__.strip(), 'opus_ratio': OPUS_RATIO, 'default_gpt_cpt': DEFAULT_GPT_CPT,
       'peek_gpt_cpt': PEEK_GPT_CPT, 'files': {}}

def chars_of(path):
    return len(open(path, encoding='utf-8').read())

for p in MAN['pages']:
    f = p['file']
    c = chars_of(f'{SNAP}/{f}')
    if p['kind'] == 'peek':
        cpt, src = PEEK_GPT_CPT, 'peek: dock.peek context growth, 535 sessions'
    elif f in measured:
        cpt, n = measured[f]
        src = f'measured: median of {n} GPT start-up reads'
    else:
        cpt, src = DEFAULT_GPT_CPT, 'default: median chars/token of the measured snapshot pages'
    gpt = c / cpt
    out['files'][f] = {'nn': p['nn'], 'kind': p['kind'], 'chars': c, 'lines': p['lines'], 'gpt_cpt': round(cpt, 3),
                       'gpt_tokens': round(gpt), 'opus_tokens': round(gpt * OPUS_RATIO), 'basis': src}

for b in MAN['base']:
    f = b['file']
    if not f.endswith('.md') and not f.endswith('compose_ignition.py'):
        continue
    c = chars_of(f'{SNAP}/{f}')
    gpt = c / DEFAULT_GPT_CPT
    out['files'][f] = {'nn': 'base', 'kind': 'base', 'chars': c, 'lines': b['lines'], 'gpt_cpt': DEFAULT_GPT_CPT,
                       'gpt_tokens': round(gpt), 'opus_tokens': round(gpt * OPUS_RATIO),
                       'basis': 'base: default chars/token (no per-read measurement)'}

json.dump(out, open(ROOT + '/s1/page_calibration.json', 'w'), indent=1, ensure_ascii=False)
tot = {}
for f, r in out['files'].items():
    k = r['kind']
    t = tot.setdefault(k, [0, 0, 0])
    t[0] += r['chars']; t[1] += r['gpt_tokens']; t[2] += r['opus_tokens']
print('default GPT chars/token', DEFAULT_GPT_CPT, '; Opus ratio', OPUS_RATIO)
for k, t in tot.items():
    print(f'{k:16} chars {t[0]:8}  gpt {t[1]:7}  opus {t[2]:7}')
for f, r in out['files'].items():
    print(f"{f[:44]:44} {r['chars']:7} cpt {r['gpt_cpt']:5}  gpt {r['gpt_tokens']:6}  opus {r['opus_tokens']:6}  {r['basis'][:40]}")
