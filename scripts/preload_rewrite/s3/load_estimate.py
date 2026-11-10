"""Expected startup load per situation x backend after the rewrite (basis stated in the output).
    python3 -I s3/scripts/load_estimate.py  -> s3/load_estimate.md"""
import json, os
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
S = json.load(open(os.path.join(ROOT, 's3/node_summary.json'), encoding='utf-8'))
CORE = ['A1', 'A2', 'A3', 'A4a', 'A4b', 'A5', 'A6', 'A7', 'A8', 'A9', 'A10', 'A11', 'A12', 'A13', 'A14a', 'A14b']
NEW = {'A13': 2600, 'A12': 600, 'A1': 250, 'A5': 200, 'A7': 100}   # INDEX lines, term lines, model + rationale-rule + absent-key lines, ruled wording
DEEPSEEK = 3000
exp = lambda n: S[n]['expected'] + NEW.get(n, 0)
core = sum(exp(n) for n in CORE)
today_core_text = sum(S[n]['tokens'] for n in CORE)
B = exp('B15') + exp('B16')
SEED = sum(exp(n) for n in ('C-SEED', 'C-BOOT', 'C-PROGRAM', 'C-SCMAN', 'C-UBT', 'C-ORG', 'C-PIDETAIL'))
HALT = exp('C-DECISION')
BASE = {'Claude Code Opus': 14220, 'OpenCode GPT': 11026}       # Astra: base + ignition, Opus-equivalent
TODAY = {'self-resume': 218400, 'HALT resume': 228600, 'seed': 234400}   # S1: Toolkit text loaded per situation (Opus)
rows = []
for sit, extra in (('self-resume', 0), ('HALT resume', HALT), ('seed', SEED)):
    for be, base in BASE.items():
        new = core + extra + base
        old = TODAY[sit] + base
        div = 1.5 if be.startswith('OpenCode') else 1.0
        rows.append((sit, be, round(old / div), round(new / div), 1 - new / old))
out = ['# Expected startup load after the rewrite, per situation × backend', '',
       '**Basis.** Opus tokens are S1\'s page-calibrated shares; GPT = Opus / 1.5 (S1\'s measured 1.48–1.54). *Expected* = each mapped row\'s '
       'share minus S2b\'s measured trim of its page, minus half of each accidental restatement inside the core, plus new text '
       f'({sum(NEW.values())} tokens: INDEX lines, term-index lines, the model line, Dan\'s rationale rule, the ruled wordings). '
       'Base prompts and ignition (Astra: Claude Code 14,220; OpenCode 11,026 Opus-equivalent) are unchanged and included. '
       '*Today* is S1\'s per-situation Toolkit load plus the same base. Program state (root note, StageConfiguration instance, '
       'ConductorState, Briefs, SkyView, maps) is outside both and unchanged here; the guarded root read (S2a C13) and lean '
       'ConductorState (behaviour change 2) cut it further and are not counted. A first-worker batch (B15 + B16, '
       f'{round(B)} expected) is read in the same call as the first worker socket in most sessions; it is not startup load.', '',
       f'- core today\'s text (rows mapped to A1–A14): {round(today_core_text)} Opus; expected after the rewrite: **{round(core)}** Opus '
       f'({round(core / 1.5)} GPT); a DeepSeek-stamped Conductor reads A5d (~{DEEPSEEK}) instead of A5 ({round(exp("A5"))}).',
       f'- HALT resume adds DECISION ({round(HALT)}); a seed adds the seed set ({round(SEED)}): Seed module, BOOTSTRAP, PROGRAM, the catalogue, the Brief Template, the ORGANIZATIONAL TOOLKIT, PROGRAM INTERFACE detail.', '',
       '| situation | backend | today | expected | cut |', '|---|---|---:|---:|---:|']
for sit, be, old, new, cut in rows:
    out.append(f'| {sit} | {be} | {old:,} | {new:,} | {cut:.0%} |')
open(os.path.join(ROOT, 's3/load_estimate.md'), 'w', encoding='utf-8').write('\n'.join(out) + '\n')
print('\n'.join(out[-8:]))
print('core', round(core), 'today core text', round(today_core_text), 'B', round(B), 'seed set', round(SEED), 'halt', round(HALT))
