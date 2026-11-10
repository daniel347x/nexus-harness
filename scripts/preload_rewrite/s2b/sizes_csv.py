#!/usr/bin/env python3
"""sizes.csv: source vs runtime vs rationale, chars and estimated tokens on two named bases.
Opus basis: plain text at 2.88 chars/token, calibrated so INIT's source (103,107 chars) equals its measured
context growth per Read (~36.9K tokens, Read line prefixes removed), plus measured per-feature costs:
bold pair 3.3, handle 6.5, emoji 1.8 (S2b paired-read measurements, style.md).
GPT basis (no GPT run or tokenizer this week): plain text at Opus/1.47 (the plan's measured 1.4-1.55x page ratio),
features at the DeepSeek V4.1 proxy costs measured by helper [ap:KHDEWO]: bold pair 1.5, handle 7.9, emoji 2.8.
⟦…⟧ source-map markers are stripped before counting."""
import re, glob, os, csv
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SNAP = os.path.join(os.path.dirname(ROOT), 'snapshot')
MARK = re.compile(r'\s?⟦[^⟧]*⟧')
EMO = re.compile('[\U0001F300-\U0001FAFF☀-➿⬀-⯿][️‍]?')
HAND = re.compile(r'\[ap:[A-Z0-9]{6}\]')
def clean(t): return re.sub(r'\n{3,}', '\n\n', MARK.sub('', t))
def est(t):
    b = t.count('**')//2; h = len(HAND.findall(t)); e = len(EMO.findall(t))
    feat_chars = 4*b + 11*h + sum(len(m) for m in EMO.findall(t))
    plain = max(0, len(t) - feat_chars)
    opus = plain/2.88 + 3.3*b + 6.5*h + 1.8*e
    gpt = plain/(2.88*1.47) + 1.5*b + 7.9*h + 2.8*e
    return round(opus), round(gpt)
rows = []; tot = [0]*9
for f in sorted(glob.glob(os.path.join(ROOT, '*.runtime.md'))):
    base = os.path.basename(f)[:-len('.runtime.md')]
    s = open(glob.glob(os.path.join(SNAP, base + '.*'))[0], encoding='utf-8').read()
    r = clean(open(f, encoding='utf-8').read())
    rp = os.path.join(ROOT, base + '.rationale.md')
    ra = clean(open(rp, encoding='utf-8').read()) if os.path.exists(rp) else ''
    so, sg = est(s); ro, rg = est(r); ao, ag = est(ra)
    vals = [len(s), len(r), len(ra), so, ro, ao, sg, rg, ag]
    tot = [a+b for a, b in zip(tot, vals)]
    rows.append([base] + vals + [round(100*(1-len(r)/len(s)),1), round(100*(1-ro/so),1), round(100*(1-rg/sg),1)])
hdr = ['page','src_chars','runtime_chars','rationale_chars','src_tok_opus','runtime_tok_opus','rationale_tok_opus','src_tok_gpt','runtime_tok_gpt','rationale_tok_gpt','runtime_cut_chars_pct','runtime_cut_opus_pct','runtime_cut_gpt_pct']
rows.append(['TOTAL (drafted pages)'] + tot + [round(100*(1-tot[1]/tot[0]),1), round(100*(1-tot[4]/tot[3]),1), round(100*(1-tot[7]/tot[6]),1)])
with open(os.path.join(ROOT, 'sizes.csv'), 'w', newline='', encoding='utf-8') as fh:
    w = csv.writer(fh); w.writerow(hdr); w.writerows(rows)
for r in [hdr] + rows: print(','.join(str(x) for x in r))
