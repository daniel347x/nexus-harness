"""💾 The WSL backup's warning box: the backup owner's live answer, read at every request.

    GET /api/backup/status    {schemaVersion, ok, readAt, backup {ok, state, problems, …}, history {ok, captureState, …}}

server.Handler._backup_status_route → BackupStatus.status() → `bash scripts/oc.sh backup status
--json` and `bash scripts/oc.sh history status`, each read synchronously in the request (the child
finishes by its own answer or a transport error; there is no cache, no reuse and no cutoff). The answer
is a projection of the CLI's own status (its three-state verdict, its own problem sentences, notices and
unaccounted count, a few ages computed live, and the recorded onset facts the page measures its 5-minute
rule against): nothing is stored.

Every problem is a ``{text, startedAt}`` entry read from a structured red fact and its own recorded
timestamp: a failed run's or failed ``wsl-backup-*`` unit's ``finished_at``/``exited_at``, a passed
``backup-due:‹key›:‹n›`` ring's ``passed_at``, a latched alarm's ``raised_at``, a failed verify or
Library run's ``finished_at``, or History's own capture time. A structured red answer that recorded no
timestamp carries ``startedAt: null`` and the page shows it immediately; the CLI's own problem sentences
travel beside them as ``problemTexts`` for display and never decide a state or an onset. History's
``'never'`` capture state is quiet: it is not a warning.
"""
from __future__ import annotations

import datetime
import json
from pathlib import Path
import time

import standing_agents

REPO = Path(__file__).resolve().parents[1]
OC_SH = REPO / 'scripts' / 'oc.sh'
SCHEMA = 1
CAPTURE_STALE_MINUTES = 45  # History's own 15-minute capture counts stale after three missed passes
CAPTURE_WORDS = ('ok', 'failed', 'stale', 'never')


def _tail(text):
    return ' '.join((text or '').split())[-300:]


def _count(value):
    """The CLI's own count; anything but a non-negative int is not recorded, never a made-up zero."""
    return value if type(value) is int and value >= 0 else None


def _stamp(value):
    """A recorded onset timestamp (an ISO string); anything else is not a timestamp and never a proxy."""
    return isinstance(value, str) and bool(value.strip())


def _parse(value):
    """One recorded UTC timestamp as datetime; None when absent or not a timezone-bearing ISO stamp."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        stamp = datetime.datetime.fromisoformat(value.strip().replace('Z', '+00:00'))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=datetime.timezone.utc)
    return stamp


def _iso(stamp):
    return stamp.astimezone(datetime.timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')


def _consecutive(miss):
    """The recorded consecutive-miss count of one repository, or 1 when the record carries no count."""
    value = miss.get('consecutive') if isinstance(miss, dict) else None
    return value if type(value) is int and value >= 1 else 1


def _run_text(run):
    """One failed run's display words, built from the run record's own fields (never matched prose)."""
    label = run.get('tier') or run.get('job') or 'backup'
    text = f"the last {label} run finished {run.get('outcome')}"
    detail = run.get('error')
    if not isinstance(detail, str) or not detail:
        failures = run.get('failures')
        detail = failures[0] if isinstance(failures, list) and failures and isinstance(failures[0], str) else None
    return f'{text}: {detail}'[:400] if detail else text


def _problems(data):
    """The warning entries, read straight from the structured red facts and their recorded timestamps.

    Each entry's ``startedAt`` is the fact's own recorded time (a failed run's or unit's ``exited_at``,
    an alarm's ``raised_at``, a failed verify or Library run's ``finished_at``, a passed due ring's
    ``passed_at``) or ``None`` when the structured red answer recorded none. The CLI's own problem
    sentences are carried separately as ``problemTexts`` for display and never decide a state or an onset.
    When the owner's verdict is red but no structured fact names a red row, one immediate entry carries
    that verdict (the owner's first sentence as its text, ``startedAt`` null).
    """
    units = data.get('units') if isinstance(data.get('units'), dict) else {}
    due = data.get('due') if isinstance(data.get('due'), dict) else {}
    alarms = data.get('alarms') if isinstance(data.get('alarms'), dict) else {}
    verify = data.get('verify') if isinstance(data.get('verify'), dict) else {}
    library = data.get('library') if isinstance(data.get('library'), dict) else {}
    groups = data.get('groups') if isinstance(data.get('groups'), dict) else {}
    rows = []
    last_run = data.get('last_run') if isinstance(data.get('last_run'), dict) else None
    if last_run is not None and last_run.get('outcome') in ('failed', 'alarm'):
        finished = last_run.get('finished_at')
        rows.append({'text': _run_text(last_run), 'startedAt': finished if _stamp(finished) else None})
    for name in sorted(units):
        unit = units[name]
        if not isinstance(unit, dict):
            continue
        result = unit.get('result')
        if result in (None, '', 'success', 'unknown'):
            continue
        exited = unit.get('exited_at')
        rows.append({'text': f'{name}: last result {result}',
                     'startedAt': exited if _stamp(exited) else None})
    for domain in sorted(alarms):
        entry = alarms[domain]
        if not isinstance(entry, dict):
            continue
        raised = entry.get('raised_at')
        detail = entry.get('detail')
        text = f'alarm latched on domain {domain}' + (f': {detail}' if isinstance(detail, str) and detail else '')
        rows.append({'text': text[:400], 'startedAt': raised if _stamp(raised) else None})
    failed = verify.get('last_failed')
    if isinstance(failed, dict):
        scope = failed.get('scope') or failed.get('verify')
        text = f'a verify of {scope} failed' if isinstance(scope, str) and scope else 'a verify failed'
        finished = failed.get('finished_at')
        rows.append({'text': text, 'startedAt': finished if _stamp(finished) else None})
    lib = library.get('last_run')
    if isinstance(lib, dict) and lib.get('outcome') in ('failed', 'alarm'):
        set_name = lib.get('set')
        text = (f'the last Library run ({set_name}) finished {lib.get("outcome")}'
                if isinstance(set_name, str) and set_name else f"the last Library run finished {lib.get('outcome')}")
        finished = lib.get('finished_at')
        rows.append({'text': text, 'startedAt': finished if _stamp(finished) else None})
    for key in sorted(due):
        ring = due[key]
        if isinstance(ring, dict) and _stamp(ring.get('passed_at')):
            rows.append({'text': f'the {key} backup deadline passed at {ring["passed_at"]} with no renewal recorded',
                         'startedAt': ring['passed_at']})
    for gname in sorted(groups):
        group = groups[gname]
        missed = group.get('missed_repositories') if isinstance(group, dict) else None
        if not isinstance(missed, dict):
            continue
        triggered = [source for source, miss in missed.items() if _consecutive(miss) >= 2]
        if triggered:
            finished = group.get('finished_at')
            rows.append({'text': f'K missed {len(triggered)} repositories on at least two consecutive runs',
                         'startedAt': finished if _stamp(finished) else None})
    texts = [str(raw)[:400] for raw in (data.get('problems') or [])]
    if data.get('state') == 'red' and not rows:
        rows.append({'text': texts[0] if texts else 'the backup reports a problem', 'startedAt': None})
    return rows, texts


# @beacon[
#   id=opc-pane@BackupStatus,
#   slice_labels=opc-pane,opc-backup,
#   kind=ast,
#   comment=GET /api/backup/status's owner, for the 💾 backup warning box: reads `oc.sh backup status --json` and `oc.sh history status` synchronously at every request (no cache, TTL, worker thread or cutoff) and answers the owner's own three-state verdict. Every warning entry is built from a structured red fact by its own fields, never by matching the CLI prose: a failed run's or failed wsl-backup unit's finished_at/exited_at, a passed due ring's passed_at, a latched alarm's raised_at, a failed verify or Library run's finished_at, and History's failed/stale capture time; a structured red answer with no recorded timestamp is startedAt null and immediate, History's never is quiet, and the CLI's own sentences travel as problemTexts for display only.,
# ]
class BackupStatus:
    def __init__(self, *, runner=None, clock=None, oc_sh=OC_SH, cwd=REPO):
        self.runner = runner or standing_agents.run_child
        self.clock = clock or time.time
        self.oc_sh, self.cwd = Path(oc_sh), Path(cwd)

    def status(self):
        """(HTTP code, payload): the live backup and History readings, projected."""
        return 200, self._read()

    def _read(self):
        backup = self._backup()
        history = self._history()
        if backup.get('ok') is True and history.get('ok') is True and history['captureState'] in ('failed', 'stale'):
            backup['problems'].append({'text': self._history_text(history),
                                       'startedAt': history.get('startedAt')})
        return {'schemaVersion': SCHEMA, 'ok': backup.get('ok') is True,
                'readAt': int(self.clock() * 1000), 'backup': backup, 'history': history}

    @staticmethod
    def _history_text(history):
        age = history.get('captureAgeMinutes')
        suffix = f' (last {round(age)} min ago)' if isinstance(age, (int, float)) else ''
        return f"History's 15-minute capture is {history['captureState']}{suffix}: oc.sh history status"

    def _child(self, args):
        try:
            code, out, err = self.runner(['bash', str(self.oc_sh), *args], self.cwd)
        except Exception as error:  # noqa: BLE001 - a child that could not run is a failed read, answered by name
            return None, None, '', f'{type(error).__name__}: {error}'
        text = (out or '').strip()
        try:
            data = json.loads(text) if text else None
        except ValueError:
            data = None
        return code, data, text, err

    def _age_minutes(self, value):
        """Live minutes from an immutable UTC timestamp; None when it is missing or cannot be parsed."""
        stamp = _parse(value)
        if stamp is None:
            return None
        return (datetime.datetime.fromtimestamp(self.clock(), datetime.timezone.utc) - stamp).total_seconds() / 60.0

    def _backup(self):
        code, data, text, err = self._child(['backup', 'status', '--json'])
        if code in (0, 1) and isinstance(data, dict) and data.get('state') in ('ok', 'degraded', 'red'):
            verify = data.get('verify') if isinstance(data.get('verify'), dict) else {}
            good = verify.get('last_ok') if isinstance(verify.get('last_ok'), dict) else {}
            last = data.get('last_success') if isinstance(data.get('last_success'), dict) else {}
            units = data.get('units') if isinstance(data.get('units'), dict) else {}
            due = data.get('due') if isinstance(data.get('due'), dict) else {}
            problems, problem_texts = _problems(data)
            return {'ok': True, 'state': data['state'],
                    'problems': problems,
                    'problemTexts': problem_texts,
                    'notices': list(data.get('notices') or [])[:12],
                    'unaccountedCount': _count(data.get('unaccounted_count')),
                    'lastSuccessAt': last.get('finished_at'),
                    'lastSuccessAgeMinutes': self._age_minutes(last.get('finished_at')),
                    'alarm': data.get('alarm') if isinstance(data.get('alarm'), bool) else None,
                    'verifyOkAt': good.get('finished_at'), 'checkedAt': data.get('checked_at'),
                    'due': due or None,
                    'units': {name: {'result': unit.get('result'), 'startedAt': unit.get('started_at'),
                                     'exitedAt': unit.get('exited_at')}
                              for name, unit in units.items() if isinstance(unit, dict)}}
        what = 'no output' if not text else 'output that is not its status JSON'
        return {'ok': False, 'exit': code, 'error': f'oc.sh backup status --json gave {what} '
                f"({'no exit: stopped' if code is None else f'exit {code}'})" + (f': {_tail(err)}' if _tail(err) else '')}

    def _history(self):
        code, data, text, err = self._child(['history', 'status'])
        if code == 0 and isinstance(data, dict) and data.get('capture_state') in CAPTURE_WORDS:
            state = data['capture_state']
            last = data.get('last_capture_at')
            started = None
            if state == 'stale':
                capture = _parse(last)
                if capture is not None:
                    started = _iso(capture + datetime.timedelta(minutes=CAPTURE_STALE_MINUTES))
            elif state == 'failed' and _stamp(last):
                started = last
            return {'ok': True, 'captureState': state, 'captureAgeMinutes': data.get('capture_age_minutes'),
                    'lastCaptureAt': last, 'startedAt': started}
        what = 'no output' if not text else 'output without capture_state'
        return {'ok': False, 'exit': code, 'error': f'oc.sh history status gave {what} '
                f"({'no exit: stopped' if code is None else f'exit {code}'})" + (f': {_tail(err)}' if _tail(err) else '')}
