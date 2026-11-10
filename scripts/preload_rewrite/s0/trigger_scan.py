"""Per Conductor session: which acts (triggers) fired after loading. Read-only; one JSON line per session."""
import json, re, sys
sys.path.insert(0, '/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts')
from oc_claude_view import conversation
from oc_client import tool_output_text
from oc_common import msg_type
def fam(n): return (n or '').replace('mcp__workflowy__', 'workflowy_').replace('workflowy_', '')
for sid in sys.argv[1:]:
    try:
        msgs = conversation(sid)['messages']
    except Exception as e:
        print(json.dumps({'sid': sid, 'error': str(e)})); continue
    c = {k: 0 for k in ['socket_dispatched_full', 'socket_dispatched_quickprompt', 'seat_dispatch', 'seat_quick', 'seat_fork', 'seat_forklift', 'wait', 'self_resume', 'decision', 'stageconfig_edit', 'consolidation_socket', 'audit_socket', 'navigator', 'halt_write', 'human_account', 'conductor_report', 'result_by_conductor', 'git_merge', 'tests_run', 'map_refresh', 'ledger_edit', 'ask_manager', 'steer', 'prompt_author_socket', 'recipe_read_later', 'worker_clause_read_later']}
    recipes_later = []
    first_act = None
    for i, m in enumerate(msgs):
        if msg_type(m) != 'assistant': continue
        for p in m.get('content') or []:
            if p.get('type') != 'tool': continue
            st = p.get('state') or {}
            inp = st.get('input') if isinstance(st.get('input'), dict) else {}
            s = json.dumps(st.get('input'), ensure_ascii=False, default=str)
            f = fam(p.get('name')); verb = inp.get('verb') if isinstance(inp, dict) else None
            params = inp.get('params') if isinstance(inp.get('params'), dict) else {}
            name = str(params.get('name') or '')
            content = str(params.get('content') or params.get('note') or params.get('text') or '')
            tags = params.get('tags') or []
            is_write = (f in ('node', 'anchor', 'tag') and verb not in (None, 'read', 'search', 'scry', 'ancestors', 'resolve', 'describe', 'dock.peek', 'dock.render', 'dock.list', 'point.read', 'point.resolve', 'dock.get_description', 'search')) or f in ('shell', 'bash', 'Bash', 'edit', 'write', 'Edit', 'Write')
            cmd = str(inp.get('command') or '') if isinstance(inp, dict) else ''
            if is_write and first_act is None and not re.search(r'oc_seat\.sh\s+wait|^\s*(cat|ls|head|tail|grep|git (log|status|diff))', cmd):
                first_act = i
            if f == 'anchor' and verb == 'point.capture':
                if 'DISPATCHED' in name:
                    if re.search(r'^\s*dispatch:|```yaml\s*\n\s*dispatch:|\bagent:\s|working_directory:', content, re.M): c['socket_dispatched_full'] += 1
                    else: c['socket_dispatched_quickprompt'] += 1
                    if 'CONSOLIDATION' in name: c['consolidation_socket'] += 1
                    if 'AUDIT' in name.upper(): c['audit_socket'] += 1
                    if 'PROMPT' in name.upper(): c['prompt_author_socket'] += 1
                elif re.search(r'⚡ QUICK|QUICK ·', name):
                    c['socket_dispatched_quickprompt'] += 1
                if 'DECISION' in name: c['decision'] += 1
                if 'Conductor Report' in name: c['conductor_report'] += 1
                if re.search(r'RESULT', name) and 'DISPATCHED' not in name: c['result_by_conductor'] += 1
                if 'prog-human' in json.dumps(tags): c['human_account'] += 1
                if 'prog-navigator' in json.dumps(tags) or 'Navigator' in name: c['navigator'] += 1
                if re.search(r'AUDIT', name.upper()) and 'DISPATCHED' not in name: c['audit_socket'] += 1
            if f == 'anchor' and verb == 'dock.create' and re.search(r'audit', name, re.I): c['audit_socket'] += 1
            if f == 'node' and verb in ('edit', 'append_note', 'prepend_note'):
                h = str(params.get('node_handle') or '')
                if 'StageConfiguration' in name or re.search(r'stage_configuration|StageConfiguration', s) and 'rev' in name: c['stageconfig_edit'] += 1
                if 'Ledger' in name: c['ledger_edit'] += 1
                if re.search(r'pending_halt:\s*\{', s): c['halt_write'] += 1
            if f in ('shell', 'bash', 'Bash'):
                if re.search(r'oc_seat\.sh\s+dispatch', cmd): c['seat_dispatch'] += 1
                if re.search(r'oc_seat\.sh\s+quick', cmd): c['seat_quick'] += 1
                if re.search(r'oc_seat\.sh\s+fork\b', cmd): c['seat_fork'] += 1
                if re.search(r'forklift', cmd): c['seat_forklift'] += 1
                if re.search(r'oc_seat\.sh\s+wait', cmd): c['wait'] += 1
                if re.search(r'oc_self_resume', cmd): c['self_resume'] += 1
                if re.search(r'git (-C \S+ )?merge', cmd): c['git_merge'] += 1
                if re.search(r'run_tests\.py|pytest|npm (run )?test|vitest|playwright', cmd): c['tests_run'] += 1
                if re.search(r'steer --manager|--asks', cmd): c['ask_manager'] += 1
                elif re.search(r'oc\.sh\s+steer|oc_steer', cmd): c['steer'] += 1
            if f == 'beacon' and verb == 'map.refresh': c['map_refresh'] += 1
            if f == 'node' and verb == 'read' and first_act is not None:
                out = (tool_output_text(st) or '')[:200]
                if re.search(r'\] Block · ', out): recipes_later.append(re.findall(r'Block · ([A-Z /&-]+)', out)[:1])
                if re.search(r'Worker Clause ·|Conductor guidance ·', out): c['worker_clause_read_later'] += 1
    c['recipe_read_later'] = len(recipes_later)
    print(json.dumps({'sid': sid, 'n': len(msgs), 'first_act': first_act, 'counts': c, 'recipes_later': [r[0].strip() if r else '' for r in recipes_later]}, ensure_ascii=False), flush=True)
