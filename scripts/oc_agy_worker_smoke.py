"""Thin ordinary-seat driver for the Conductor's later bounded native qualification.

It does not implement an ACP loop, a delivery proof, a new effects ledger or a
production acceptance oracle. It retains exact ordinary command logs so the
Conductor can correlate the one worker with the host's native evidence.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import time

SCRIPTS = Path(__file__).resolve().parent
EXECUTION = re.compile(r'\bagy-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b')


def write_json(path, value):
    raw = (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode()
    temporary = path.with_suffix(path.suffix + '.new')
    temporary.write_bytes(raw)
    temporary.replace(path)


def validate_manifest(value):
    """Exact fixture/effect grants belong to the supplied manifest, not this driver."""
    required = {'operation', 'program', 'socket', 'scratch_root', 'evidence_root', 'file', 'fixture_parent',
                'large_source'}
    if not isinstance(value, dict) or not required <= value.keys():
        raise ValueError('smoke manifest must name the operation, program, socket, roots and exact fixture effects')
    for key in ('scratch_root', 'evidence_root', 'file'):
        if not isinstance(value[key], str) or not Path(value[key]).is_absolute():
            raise ValueError('smoke manifest paths must be absolute: ' + key)
    if not Path(value['file']).is_relative_to(Path(value['scratch_root'])):
        raise ValueError('assigned smoke file is outside its declared scratch root')
    if value.get('file_effect', {}).get('path') != value['file']:
        raise ValueError('smoke file must match the exact prepared file_effect.path')
    if not value.get('worker_agent') or value.get('agent') != value['worker_agent']:
        raise ValueError('smoke agent must match the exact prepared worker_agent')
    if not isinstance(value['operation'], str) or not re.fullmatch(r'[A-Za-z0-9._-]+', value['operation']):
        raise ValueError('smoke operation must be a filename-safe operation identifier')
    return value


# @beacon[
#   id=opc@agy_worker_smoke_run,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Drive only ordinary seat quick, info, socket and bounded wait from one explicit smoke manifest, retaining exact command logs and the one execution id; never start another native loop or repeat a possibly admitted launch.,
# ]
def run(manifest_path, *, invoke=None):
    source = manifest_path.read_bytes()
    manifest = validate_manifest(json.loads(source))
    evidence = Path(manifest['evidence_root'])
    evidence.mkdir(parents=True, exist_ok=True)
    state_path = evidence / (manifest['operation'] + '-driver.json')
    state = json.loads(state_path.read_text()) if state_path.exists() else {
        'manifest': str(manifest_path), 'manifest_sha256': hashlib.sha256(source).hexdigest(),
        'operation': manifest['operation'], 'commands': [], 'execution_id': None,
        'scope': 'ordinary seat command observations, not production acceptance'}
    if state['manifest_sha256'] != hashlib.sha256(source).hexdigest():
        raise ValueError('this smoke operation already has a different retained manifest')
    invoke = invoke or subprocess.run

    def command(arguments, name):
        argv = ['bash', str(SCRIPTS / 'oc.sh'), 'seat', *arguments]
        item = {'argv': argv, 'cwd': str(SCRIPTS.parent), 'started_at': time.time(), 'name': name}
        state['commands'].append(item)
        write_json(state_path, state)  # A possible quick launch must not be silently repeated.
        result = invoke(argv, cwd=SCRIPTS.parent, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        index = len(state['commands'])
        stdout, stderr = evidence / f'{index:03}-{name}.stdout.bin', evidence / f'{index:03}-{name}.stderr.bin'
        stdout.write_bytes(result.stdout)
        stderr.write_bytes(result.stderr)
        item.update(ended_at=time.time(), exit_code=result.returncode, stdout=str(stdout), stderr=str(stderr),
                    stdout_sha256=hashlib.sha256(result.stdout).hexdigest(),
                    stderr_sha256=hashlib.sha256(result.stderr).hexdigest())
        write_json(state_path, state)
        return result

    if state['execution_id'] is None:
        if any(item['name'] == 'quick' for item in state['commands']):
            raise RuntimeError('a smoke launch may already have happened; recover its exact id from retained command logs')
        args = ['quick', '--agent', manifest['agent'], '--socket', manifest['socket'],
                '--program', manifest['program'], '--no-wait', '--json']
        maps = manifest.get('maps', [])
        if maps:
            for handle in maps:
                args.extend(('--map', handle))
        else:
            args.append('--no-map')
        result = command(args, 'quick')
        from oc_receipt import read_receipt
        receipt = read_receipt(result.stdout.decode('utf-8', 'replace'))
        session = receipt.get('session') if isinstance(receipt, dict) else None
        if result.returncode != 0 or not isinstance(session, str) or not EXECUTION.fullmatch(session):
            raise RuntimeError('ordinary quick did not return one unambiguous Antigravity host id; inspect retained logs')
        state['execution_id'] = session
        write_json(state_path, state)
    execution = state['execution_id']
    command(['info', execution], 'info')
    command(['socket', manifest['socket']], 'socket')
    result = command(['wait', execution, '--max', str(manifest.get('wait_max', 540))], 'wait')
    state.update(last_wait_exit=result.returncode, observed_at=time.time())
    write_json(state_path, state)
    # The ordinary wait owns its real status and exact re-arm instructions.
    sys.stdout.buffer.write(result.stdout)
    sys.stderr.buffer.write(result.stderr)
    return result.returncode


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--manifest', type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        return run(args.manifest)
    except (OSError, ValueError, RuntimeError) as error:
        print('Antigravity smoke driver: ' + str(error), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
