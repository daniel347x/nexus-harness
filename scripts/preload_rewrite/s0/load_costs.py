"""Every read in one raw session extract with its own cost: est_tokens (ctx growth to the next model call, split by
out_chars among reads of the same message) and est_seconds (the message's wall time to the next message, split the same
way). usage: load_costs.py raw/NAME.json [--json]"""
import json, sys
def costs(path):
    d = json.load(open(path))
    msgs = [m for m in d['messages'] if m['type'] == 'assistant' or m.get('tools')]
    allm = d['messages']
    t0 = allm[0]['created']
    out = []
    # next assistant message with ctx for growth
    asst = [m for m in allm if m['type'] == 'assistant' and m.get('ctx_in') is not None]
    for k, m in enumerate(asst):
        reads = [t for t in m.get('tools', []) if t['kind'] == 'read']
        if not reads:
            continue
        nxt = asst[k + 1] if k + 1 < len(asst) else None
        growth = (nxt['ctx_in'] - m['ctx_in']) if nxt else None
        secs = ((nxt['created'] - m['created']) / 1000) if nxt else None
        tot = sum(t['out_chars'] for t in reads) or 1
        for t in reads:
            out.append({'idx': m['idx'], 't_rel_s': round((m['created'] - t0) / 1000, 1), 'phase': 'startup' if (d['first_act_idx'] is None or m['idx'] < d['first_act_idx']) else 'later',
                        'family': t['family'], 'verb': t.get('verb'), 'handle': t.get('handle'), 'title': (t.get('out_head') or '').split('\n')[0].replace('[name: not editable] ', '')[:100],
                        'out_chars': t['out_chars'], 'est_tokens': round(growth * t['out_chars'] / tot) if growth is not None else None,
                        'est_seconds': round(secs * t['out_chars'] / tot, 1) if secs is not None else None})
    return d, out
if __name__ == '__main__':
    d, out = costs(sys.argv[1])
    if '--json' in sys.argv:
        print(json.dumps(out, ensure_ascii=False, indent=1)); sys.exit()
    for r in out:
        print(f"#{r['idx']:<4} {r['phase']:7} +{r['t_rel_s']:6.0f}s {r['family']}.{r['verb']:<12} {str(r['handle'])[:16]:16} chars={r['out_chars']:7} tok={r['est_tokens']} s={r['est_seconds']} | {r['title'][:80]}")
