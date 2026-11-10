import json, re, sys
sys.path.insert(0, '/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts')
from oc_claude_view import conversation
from oc_client import tool_output_text
from oc_common import msg_type, msg_text
for sid in sys.argv[1:]:
    try:
        msgs = conversation(sid)['messages']
    except Exception as e:
        print(json.dumps({'sid': sid, 'error': str(e)})); continue
    ph = None; seal = False; rulings = []; halts_written = 0; quick = False
    for i, m in enumerate(msgs):
        if msg_type(m) == 'assistant':
            for p in m.get('content') or []:
                if p.get('type') != 'tool': continue
                st = p.get('state') or {}
                inp = json.dumps(st.get('input'), ensure_ascii=False, default=str)
                out = tool_output_text(st) or ''
                if ph is None and re.search(r'ConductorState · v\d+', out[:300]) and '"read"' in inp:
                    mm = re.search(r'pending_halt:\s*(.+)', out)
                    ph = (mm.group(1).strip()[:120] if mm else 'absent')
                if re.search(r'Program Seal ·|seal_state:\s*sealed|PROGRAM SEAL|🔏', inp) and re.search(r'"(edit|point\.capture|etch)"', inp):
                    seal = True
                if re.search(r'HALT', inp) and re.search(r'"(edit|point\.capture|etch)"', inp):
                    halts_written += 1
        else:
            t = msg_text(m) or ''
            if i > 0 and re.search(r'Dan rules|Dan writes|rules, under', t):
                rulings.append([i, t[:160].replace('\n', ' ')])
    print(json.dumps({'sid': sid, 'pending_halt_at_start': ph, 'seal_write': seal, 'rulings': rulings[:4], 'n_rulings': len(rulings), 'halt_writes': halts_written}, ensure_ascii=False), flush=True)
