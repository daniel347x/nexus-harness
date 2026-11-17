"""Working room after loading and the handoffs a smaller start-up load would avoid (fluid model).
Inputs: A5/conductor_sessions.jsonl (start-up-end and handoff context per Conductor). Output: room_model.json + table."""
import json, statistics as st, collections, datetime
A5 = '/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/program-time-recon/A5/'
rows = [json.loads(l) for l in open(A5 + 'conductor_sessions.jsonl')]
hand = {}
import csv
for h in csv.DictReader(open(A5 + 'handoffs.csv')):
    hand[h['predecessor_id']] = h
def med(x):
    x = [v for v in x if v is not None]
    return st.median(x) if x else None
lo = datetime.datetime(2026, 11, 6, 20, 0, tzinfo=datetime.timezone.utc).timestamp() * 1000   # overlap window 15:00 EST 11-06
hi = datetime.datetime(2026, 11, 7, 21, 15, tzinfo=datetime.timezone.utc).timestamp() * 1000  # 16:15 EST 11-07
out = {}
print('prog backend | N_all N_window | B_med frac | H_med frac | ctx-triggered(>=0.44*) | room W med | handoffs/day | cut 50K: share avoided, per day | cut 100K | cut 150K')
for prog in ['GRC9YD', '6MU3WV', 'SWSMP1', '0T4L06', 'ZN65YR']:
    for be in ['opencode', 'claude']:
        rs = [r for r in rows if r['program'] == prog and (r['backend'] or 'opencode') == be]
        if not rs: continue
        win = [r for r in rs if lo <= r['start_ms'] <= hi]
        B = [r['context_at_startup_end'] for r in rs if r['context_at_startup_end']]
        Wn = [r['context_window_tokens'] for r in rs if r.get('context_window_tokens')]
        wnd = med(Wn) or (872000 if be == 'opencode' else 1000000)
        H = [r['context_at_handoff'] for r in rs if r['context_at_handoff']]
        pairs = [(r['context_at_startup_end'], r['context_at_handoff']) for r in rs if r['context_at_startup_end'] and r['context_at_handoff']]
        thr = 0.44 if be == 'opencode' else None
        trig = [p for p in pairs if thr and p[1] / wnd >= thr] if thr else pairs
        C = [h - b for b, h in pairs]
        Ct = [h - b for b, h in trig]
        hours = (hi - lo) / 3600000
        perday = len(win) / hours * 24
        res = {'N_all': len(rs), 'N_window': len(win), 'B_med': med(B), 'B_frac': (med(B) or 0) / wnd, 'H_med': med(H), 'H_frac': (med(H) or 0) / wnd,
               'n_pairs': len(pairs), 'n_ctx_triggered': len(trig), 'room_med': med(C), 'room_mean': (sum(C) / len(C)) if C else None, 'room_trig_mean': (sum(Ct) / len(Ct)) if Ct else None,
               'conductors_per_day_window': perday, 'window_tokens': wnd}
        cuts = {}
        for cut in (50000, 100000, 150000):
            if Ct:
                mC = sum(Ct) / len(Ct)
                share_trig = len(trig) / max(1, len(pairs))
                avoided = share_trig * cut / (mC + cut)
                cuts[cut] = {'share_avoided': avoided, 'per_day_avoided': avoided * perday}
        res['cuts'] = cuts
        out[f'{prog}/{be}'] = res
        cs = ' | '.join(f"{v['share_avoided']:.0%}, {v['per_day_avoided']:.1f}" for k, v in sorted(cuts.items()))
        print(f"{prog} {be[:6]} | {len(rs)} {len(win)} | {int(med(B) or 0)} {res['B_frac']:.0%} | {int(med(H) or 0)} {res['H_frac']:.0%} | {len(trig)}/{len(pairs)} | {int(med(C) or 0)} | {perday:.0f} | {cs}")
json.dump(out, open('room_model.json', 'w'), indent=1)
