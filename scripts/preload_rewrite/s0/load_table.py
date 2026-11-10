import json, sys
d = json.load(open(sys.argv[1]))
msgs = d['messages']
t0 = msgs[0]['created']
fa = d['first_act_idx']
print('first_act_idx', fa, 'n', d['n_messages'])
prev_ctx = None
for r in msgs:
    if 'tools' not in r and r['type'] != 'assistant':
        continue
    ctx = r.get('ctx_in')
    for t in r.get('tools', []):
        mark = 'A' if t['kind']=='act' else ('W' if t['kind']=='wait' else ('R' if t['kind']=='read' else 'm'))
        head = (t.get('out_head') or '').split('\n')[0][:110]
        print(f"#{r['idx']:<3} +{(r['created']-t0)/1000:6.0f}s ctx_in={ctx} {mark} {t['family']}.{t.get('verb')} {str(t.get('handle'))[:40]} out={t['out_chars']} | {head}")
    if not r.get('tools'):
        print(f"#{r['idx']:<3} +{(r['created']-t0)/1000:6.0f}s ctx_in={ctx} (no tool) {r.get('text','')[:100]!r}")
    if len(sys.argv) > 2 and r['idx'] >= int(sys.argv[2]):
        break
