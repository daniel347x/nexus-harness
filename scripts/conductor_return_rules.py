#!/usr/bin/env python3
"""Pure lane-1 return-rule forms (U2 contract [ap:YTGG90] §§5.1, 6.1–6.3).

This module owns the closed fixed-evidence extraction, the `then` grammar with
its references, and ordered matching. It is pure: no engine store, no native
send, no model call and no state write. A rule executes a judgment the
Conductor already made; a rule that cannot establish its match is refused or
reported unavailable, never converted into a successful empty value.

The extraction snapshot is supplied by the caller that owns the evidence. Its
closed shape, per source:

- ``note_last_line``: ``{"note": str, "note_prompt": str?, "native": {...}}``
  — the current output note, the preserved instruction prompt prefix (excluded
  from selection) and the native phase below.
- ``native_last_line``: ``{"native": {"phase": "ended"|"running"|"unknown"|"partial",
  "messages": [str], "input_id": str?}}`` — the exact awaited episode's own
  messages, oldest first; the final message's last line is the evidence.
- ``gate_record``: ``{"gate_records": [{"target", "target_version", "fields",
  "continuation"?, "unparsed"?}], "episode": {"revision"?, "ended"?}}`` — the
  records parsed from the current output note, in note order.
- ``wait``: ``{"wait": {"status": "still running" | ...}}`` — the observation.
- ``clock``: ``{"clock": {"due": bool, "at"?}}`` — the stored instant's due state.
"""
from __future__ import annotations

import copy
import re
from datetime import datetime

from relay_piece_checks import ReturnRuleError

THEN_KEYS = {"schema_version", "waits", "rules"}
WAIT_KEYS = {"key", "target", "max_s"}
RULE_KEYS = {"id", "after", "when", "action"}
WHEN_KEYS = {"source", "equals", "record"}
ACTION_KEYS = {"kind", "socket", "start", "page"}
START_KEYS = {"command", "argv"}
TARGET_KEYS = {"kind", "session", "socket", "input_id", "series", "episode", "stop_generation"}
GATE_FIELDS = ("artifact", "target", "target_version", "baseline_version", "verdict", "above_bar",
               "below_bar", "confidence", "halt_flags", "findings", "work_order", "ledger_items")
SOURCES = ("note_last_line", "native_last_line", "gate_record", "wait", "clock")
ACTION_KINDS = ("none", "rearm", "wake", "page", "start")
# A `then` start is one of U1's socket-bound seat commands; a relay start or any
# continuation needing U1's page effects is a PAGE action instead (§6.2).
THEN_COMMANDS = ("seat.dispatch", "seat.quick", "seat.fork", "seat.resume")
TOKENS = ("$socket", "$program", "$page", "$event_session")
SHELL_ONLY = (";", "&&", "||", "|", "&", ">", ">>", "<")
HANDLE = re.compile(r"^(\[ap:[A-Za-z0-9]+\]|[0-9a-fA-F]{8}(?:[0-9a-fA-F-]{0,28}))$")
AFTER_PREFIXES = ("job:", "wait:", "rule:")


def _fail(message, *, code, field):
    raise ReturnRuleError(message, code=code, field=field)


def _mapping(value, field, allowed=None, required=()):
    if not isinstance(value, dict):
        _fail(f"{field} must be a mapping.", code="malformed_rule", field=field)
    if allowed is not None:
        unknown = sorted(str(key) for key in value if key not in allowed)
        if unknown:
            _fail(f"{field} has unknown key(s): {', '.join(unknown)}.", code="malformed_rule", field=field)
    for key in required:
        if key not in value:
            _fail(f"{field}.{key} is required.", code="malformed_rule", field=field)
    return value


def _text(value, field):
    if not isinstance(value, str) or not value.strip():
        _fail(f"{field} must be a nonempty string.", code="malformed_rule", field=field)
    return value


def _handle(value, field):
    _text(value, field)
    if not HANDLE.match(value.strip()):
        _fail(f"{field} must be one exact Workflowy handle.", code="malformed_rule", field=field)
    return value.strip()


def _positive_int(value, field):
    if type(value) is not int or value <= 0:
        _fail(f"{field} must be a positive integer.", code="malformed_rule", field=field)
    return value


def _typed_value(value, field):
    if isinstance(value, bool) or value is None or isinstance(value, (str, int, float)):
        return value
    if isinstance(value, list):
        for item in value:
            if not (isinstance(item, bool) or item is None or isinstance(item, (str, int, float))):
                _fail(f"{field} holds a value that is not a JSON-compatible scalar or null.",
                      code="malformed_rule", field=field)
        return value
    _fail(f"{field} must be a JSON-compatible scalar, null or a complete list.",
          code="malformed_rule", field=field)


def _instant(value, field):
    text = _text(value, field)
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        _fail(f"{field} must be one ISO-8601 instant.", code="malformed_rule", field=field)
    if moment.tzinfo is None:
        _fail(f"{field} needs an explicit offset; no implicit local timezone is added.",
              code="malformed_rule", field=field)
    return text


def _typed_equal(expected, actual):
    """Exact, typed equality: missing and null differ, and an empty list matches
    only an actual empty list."""
    if type(expected) is not type(actual):
        return False
    if isinstance(expected, list):
        return len(expected) == len(actual) and all(_typed_equal(e, a) for e, a in zip(expected, actual))
    return expected == actual


def _last_line_outside_fences(text):
    """The last nonempty semantic line outside fences, stripped only at its ends."""
    fenced = None
    line = None
    for raw in text.splitlines():
        stripped = raw.strip()
        if stripped.startswith(("```", "~~~")):
            if fenced is None:
                fenced = stripped[:3]
            elif stripped.startswith(fenced):
                fenced = None
            continue
        if fenced is None and stripped:
            line = stripped
    return line


# @beacon[
#   id=conductor-return-rules@parse_then,
#   slice_labels=opc-basic,opc-engine,
#   kind=ast,
#   comment=Normalize the v1 then grammar with its job wait and rule references and the five action kinds; malformed syntax references or duplicate labels are refused before any effect.,
# ]
def parse_then(value: dict | None, *, jobs: list[dict]) -> dict:
    """Normalize the `then` mapping; a malformed rule or reference is refused, never guessed.

    `jobs` carries this U1 operation's own next descriptors (each with its `key`,
    and its `mode` when known). A `job:KEY` reference must name a job this
    operation starts; a `wait:KEY` reference an explicit wait; a `rule:ID`
    reference an earlier authored rule whose action produces a target.
    """
    if value is None:
        return {"schema_version": 1, "waits": [], "rules": []}
    _mapping(value, "then", THEN_KEYS, ("schema_version",))
    if value["schema_version"] != 1:
        _fail("then.schema_version must be 1.", code="malformed_rule", field="then.schema_version")
    keys = []
    for job in jobs if isinstance(jobs, list) else []:
        if not isinstance(job, dict) or "key" not in job:
            _fail("Every supplied job needs its exact key.", code="malformed_rule", field="then.jobs")
        keys.append(job["key"])
    if len(set(keys)) != len(keys):
        _fail("The supplied jobs carry duplicate keys under one operation identity.",
              code="input_conflict", field="then.jobs")
    started = {job["key"] for job in jobs
               if isinstance(job, dict) and job.get("mode", "create") != "none"}
    waits = [_wait(wait, index) for index, wait in enumerate(_rules_list(value.get("waits"), "then.waits"))]
    wait_keys = [wait["key"] for wait in waits]
    if len(set(wait_keys)) != len(wait_keys):
        _fail("then.waits carries duplicate keys under one request.", code="input_conflict", field="then.waits")
    rules, produced, seen = [], set(), set()
    for index, rule in enumerate(_rules_list(value.get("rules"), "then.rules")):
        normalized = _rule(rule, index, started=started, wait_keys=wait_keys, produced=produced)
        if normalized["id"] in seen:
            _fail(f"then.rules carries the duplicate id {normalized['id']} under one request.",
                  code="input_conflict", field=f"then.rules[{index}].id")
        seen.add(normalized["id"])
        rules.append(normalized)
        if normalized["action"]["kind"] in ("start", "page"):
            produced.add(normalized["id"])
    return {"schema_version": 1, "waits": waits, "rules": rules}


def _rules_list(value, field):
    if value is None:
        return []
    if not isinstance(value, list):
        _fail(f"{field} must be an ordered list.", code="malformed_rule", field=field)
    return value


def _wait(value, index):
    field = f"then.waits[{index}]"
    _mapping(value, field, WAIT_KEYS, ("key", "target"))
    key = _text(value["key"], field + ".key")
    target = _mapping(value["target"], field + ".target", TARGET_KEYS, ("kind",))
    kind = target["kind"]
    if kind not in ("seat", "relay", "socket"):
        _fail(f"{field}.target.kind must be seat, relay or the socket fallback.", code="malformed_rule",
              field=field + ".target.kind")
    if kind == "seat":
        _text(target.get("session"), field + ".target.session")
        if target.get("socket") is not None:
            _handle(target["socket"], field + ".target.socket")
    elif kind == "relay":
        _handle(target.get("series"), field + ".target.series")
    else:
        # A socket fallback names its socket and the observer's established episode;
        # it never invents a native session id.
        _handle(target.get("socket"), field + ".target.socket")
        if target.get("session") is not None:
            _fail(f"{field}.target is a socket fallback; it does not carry an invented session id.",
                  code="malformed_rule", field=field + ".target.session")
    if target.get("input_id") is not None:
        _text(target["input_id"], field + ".target.input_id")
    wait = {"key": key, "target": copy.deepcopy(target)}
    if value.get("max_s") is not None:
        wait["max_s"] = _positive_int(value["max_s"], field + ".max_s")
    return wait


def _after(value, field, *, started, wait_keys, produced, rule_id):
    if isinstance(value, str):
        if not value.startswith(AFTER_PREFIXES):
            _fail(f"{field} must be job:KEY, wait:KEY, rule:ID or one {{at: instant}} mapping.",
                  code="malformed_rule", field=field)
        kind, _, label = value.partition(":")
        label = label.strip()
        if not label:
            _fail(f"{field} names no label.", code="malformed_rule", field=field)
        if kind == "job":
            if label not in started:
                _fail(f"{field} names job {label}, which this operation does not start.",
                      code="missing_reference", field=field)
            return {"kind": "job", "key": label}
        if kind == "wait":
            if label not in wait_keys:
                _fail(f"{field} names wait {label}, which then.waits does not declare.",
                      code="missing_reference", field=field)
            return {"kind": "wait", "key": label}
        if label == rule_id:
            _fail(f"{field} references its own rule; a rule reference needs an earlier authored rule.",
                  code="missing_reference", field=field)
        if label not in produced:
            _fail(f"{field} names rule {label}, which no earlier authored rule produces.",
                  code="missing_reference", field=field)
        return {"kind": "rule", "id": label}
    _mapping(value, field, {"at"}, ("at",))
    return {"kind": "clock", "at": _instant(value["at"], field + ".at")}


def _when(value, field, *, after):
    _mapping(value, field, WHEN_KEYS, ("source",))
    source = value["source"]
    if source not in SOURCES:
        _fail(f"{field}.source must be one of {', '.join(SOURCES)}.", code="malformed_rule", field=field + ".source")
    equals = value.get("equals")
    when = {"source": source}
    if source in ("note_last_line", "native_last_line"):
        when["equals"] = _text(equals, field + ".equals")
    elif source == "gate_record":
        record = _mapping(value.get("record"), field + ".record", {"target", "target_version"},
                          ("target", "target_version"))
        _handle(record["target"], field + ".record.target")
        _text(record["target_version"], field + ".record.target_version")
        equals = _mapping(equals, field + ".equals", set(GATE_FIELDS))
        if not equals:
            _fail(f"{field}.equals must be a nonempty mapping of typed equalities.", code="malformed_rule",
                  field=field + ".equals")
        for name, expected in equals.items():
            _typed_value(expected, f"{field}.equals.{name}")
        when["equals"] = copy.deepcopy(equals)
        when["record"] = {"target": record["target"], "target_version": record["target_version"]}
    if source == "wait":
        if equals != "still running":
            _fail(f"{field}.equals must be still running for the wait source.", code="malformed_rule",
                  field=field + ".equals")
        when["equals"] = "still running"
    elif source == "clock":
        if equals != "due":
            _fail(f"{field}.equals must be due for the clock source.", code="malformed_rule",
                  field=field + ".equals")
        if after["kind"] != "clock":
            _fail(f"{field}: the clock source needs after.at, the scheduled instant.", code="malformed_rule",
                  field=field)
        when["equals"] = "due"
    return when


def _action(value, field):
    _mapping(value, field, ACTION_KEYS, ("kind",))
    kind = value["kind"]
    if kind not in ACTION_KINDS:
        _fail(f"{field}.kind must be one of {', '.join(ACTION_KINDS)}.", code="malformed_rule", field=field + ".kind")
    action = {"kind": kind}
    if kind == "page":
        _handle(value.get("page"), field + ".page")
        action["page"] = value["page"].strip()
    elif kind == "start":
        _handle(value.get("socket"), field + ".socket")
        start = _mapping(value.get("start"), field + ".start", START_KEYS, ("command", "argv"))
        command = start["command"]
        if command not in THEN_COMMANDS:
            _fail(f"{field}.start.command must be one of {', '.join(THEN_COMMANDS)}; a relay start or any "
                  "continuation needing U1's page effects uses a page action.",
                  code="malformed_rule", field=field + ".start.command")
        argv = start["argv"]
        if not isinstance(argv, list) or not all(isinstance(token, str) for token in argv):
            _fail(f"{field}.start.argv must be a list of strings.", code="malformed_rule",
                  field=field + ".start.argv")
        _start_tokens(argv, command, field + ".start.argv")
        action["socket"] = value["socket"].strip()
        action["start"] = {"command": command, "argv": list(argv)}
    return action


FORBIDDEN_FLAGS = ("--self", "--fork-self", "--force", "--forklift", "--doorbell", "--check-only")


def _start_tokens(argv, command, field):
    """Whole-token references only; no shell evaluation or other interpolation."""
    base_values = set()
    for index, token in enumerate(argv):
        if token == "--base" and index + 1 < len(argv):
            base_values.add(index + 1)
        elif token.startswith("--base="):
            base_values.add(index)
    for index, token in enumerate(argv):
        if token in SHELL_ONLY or token.startswith("$(") or "`" in token:
            _fail(f"{field} holds shell text ({token}); the grammar has no shell evaluation.",
                  code="malformed_rule", field=field)
        if token.split("=", 1)[0] in FORBIDDEN_FLAGS:
            _fail(f"{field} holds {token.split('=', 1)[0]}; it is never fork --self, a Manager "
                  f"fork or a force bypass.", code="malformed_rule", field=field)
        if token == "$event_session":
            if command != "seat.fork" or index not in base_values:
                _fail("$event_session may occupy only the --base value of a prepared seat.fork.",
                      code="missing_reference", field=field)
        elif token == "--base=$event_session" and command != "seat.fork":
            _fail("$event_session may occupy only the --base value of a prepared seat.fork.",
                  code="missing_reference", field=field)
        elif token.startswith("$") and token not in ("$socket", "$program", "$page"):
            _fail(f"{field} holds an unknown whole-token reference ({token}).", code="missing_reference",
                  field=field)


def _rule(value, index, *, started, wait_keys, produced):
    field = f"then.rules[{index}]"
    _mapping(value, field, RULE_KEYS, ("id", "after", "when", "action"))
    identifier = _text(value["id"], field + ".id")
    after = _after(value["after"], field + ".after", started=started, wait_keys=wait_keys,
                   produced=produced, rule_id=identifier)
    when = _when(value["when"], field + ".when", after=after)
    action = _action(value["action"], field + ".action")
    if when["source"] == "wait" and action["kind"] != "rearm":
        _fail(f"{field}: the wait source's only action is rearm on that same target.", code="malformed_rule",
              field=field + ".action.kind")
    return {"id": identifier, "after": after, "when": when, "action": action}


def _unavailable(source, reason):
    return {"available": False, "source": source, "reason": reason}


def _native_ended(native: dict) -> bool:
    """Whether the awaited episode's native phase is an ended one, by the return lanes' one vocabulary.

    A current snapshot carries the class itself (``ended``); a stored snapshot from before the migration carries the
    bare phase, so ``done``, ``attention`` and ``gone`` all read ended through ``seat_turn.ended_class`` — never
    unknown, and never a separate ``failed`` phase."""
    import seat_turn
    return seat_turn.ended_class(native.get("raw_phase") or native.get("phase")) == "ended"


# @beacon[
#   id=conductor-return-rules@extract_outcome,
#   slice_labels=opc-basic,opc-engine,
#   kind=ast,
#   comment=Read only the fixed evidence a rule asks for from the awaited episode; the ended class comes from seat_turn.ended_class over the raw or stored phase (gone is ended, never unknown), absence fences PARTIAL stale messages, and ambiguous records report unavailable never a successful empty value.,
# ]
def extract_outcome(snapshot: dict, selector: dict) -> dict:
    """Extract one source's fixed evidence; never invent a successful empty value."""
    if not isinstance(snapshot, dict):
        _fail("The evidence snapshot must be a mapping.", code="unavailable_outcome", field="snapshot")
    if not isinstance(selector, dict) or selector.get("source") not in SOURCES:
        _fail("The selector names no closed evidence source.", code="malformed_rule", field="when.source")
    source = selector["source"]
    native = snapshot.get("native") if isinstance(snapshot.get("native"), dict) else {}
    if source in ("note_last_line", "native_last_line"):
        # A native phase must establish that the awaited episode ended before
        # either last-line source is used; PARTIAL and running are not ended.
        if not _native_ended(native):
            return _unavailable(source, f"The awaited episode has not ended (native phase "
                                        f"{native.get('phase') or 'unobserved'}); its final line is not clean evidence.")
        if source == "note_last_line":
            note = snapshot.get("note")
            if not isinstance(note, str) or not note.strip():
                return _unavailable(source, "The current output note is absent; no final line can be selected.")
            body = note
            prompt = snapshot.get("note_prompt")
            if isinstance(prompt, str) and prompt.strip() and body.startswith(prompt):
                body = body[len(prompt):]
            line = _last_line_outside_fences(body)
            if line is None:
                return _unavailable(source, "The current output note has no selectable final line outside its fences.")
            return {"available": True, "source": source, "value": line,
                    "witnesses": {"value": line, "native_phase": native.get("phase")}}
        messages = native.get("messages")
        if not isinstance(messages, list) or not messages:
            return _unavailable(source, "The awaited episode holds no native messages; there is no final message.")
        final = messages[-1]
        if not isinstance(final, str) or not final.strip():
            return _unavailable(source, "The final native message of the awaited episode is empty.")
        line = _last_line_outside_fences(final)
        if line is None:
            return _unavailable(source, "The final native message has no selectable last line outside its fences.")
        return {"available": True, "source": source, "value": line,
                "witnesses": {"value": line, "native_phase": native.get("phase"),
                              "input_id": native.get("input_id")}}
    if source == "gate_record":
        return _gate_record(snapshot, selector)
    if source == "wait":
        wait = snapshot.get("wait") if isinstance(snapshot.get("wait"), dict) else {}
        if wait.get("status") != "still running":
            return _unavailable(source, f"The wait observation is {wait.get('status') or 'absent'}, "
                                        f"not still running.")
        return {"available": True, "source": source, "value": "still running",
                "witnesses": {"status": wait.get("status")}}
    clock = snapshot.get("clock") if isinstance(snapshot.get("clock"), dict) else {}
    if not clock.get("due"):
        return _unavailable(source, "The scheduled instant is not due.")
    return {"available": True, "source": source, "value": "due",
            "witnesses": {"at": clock.get("at") or selector.get("at")}}


def _gate_record(snapshot, selector):
    source = "gate_record"
    records = snapshot.get("gate_records")
    if not isinstance(records, list):
        return _unavailable(source, "No gate records are present for the awaited episode.")
    record = selector.get("record") or {}
    target, version = record.get("target"), record.get("target_version")
    for entry in records:
        if isinstance(entry, dict) and entry.get("target") == target and entry.get("unparsed"):
            return _unavailable(source, "The named gate record block is unreadable.")
    candidates = [entry for entry in records if isinstance(entry, dict)
                  and entry.get("target") == target and entry.get("target_version") == version]
    if not candidates:
        return _unavailable(source, f"No gate record matches {target} at {version}.")
    if len(candidates) > 1:
        return _unavailable(source, f"Multiple gate records match {target} at {version}; "
                                    f"the current record is ambiguous.")
    chosen = candidates[0]
    position = records.index(chosen)
    if any(isinstance(entry, dict) and entry.get("continuation") for entry in records[position + 1:]):
        return _unavailable(source, "A later Continuation supersedes the named gate record.")
    episode = snapshot.get("episode") if isinstance(snapshot.get("episode"), dict) else {}
    revision = episode.get("revision")
    if revision is not None and chosen.get("target_version") != revision:
        return _unavailable(source, f"The named record is for {chosen.get('target_version')}, not the awaited "
                                    f"revision {revision}.")
    fields = chosen.get("fields")
    if not isinstance(fields, dict):
        return _unavailable(source, "The named gate record carries no readable fields.")
    equals = selector.get("equals") or {}
    missing = [name for name in equals if name not in fields]
    if missing:
        return _unavailable(source, f"The current gate record is missing the requested field(s): "
                                    f"{', '.join(missing)}.")
    return {"available": True, "source": source, "fields": {name: fields[name] for name in equals},
            "witnesses": {"target": target, "target_version": version}}


def _matches(when, outcome):
    source = when["source"]
    if source != outcome.get("source"):
        return False
    if source in ("note_last_line", "native_last_line", "wait", "clock"):
        return when["equals"] == outcome.get("value")
    fields = outcome.get("fields") or {}
    return all(name in fields and _typed_equal(expected, fields[name])
               for name, expected in when["equals"].items())


# @beacon[
#   id=conductor-return-rules@match_rule,
#   slice_labels=opc-basic,opc-engine,
#   kind=ast,
#   comment=Return the first authored match with its ledger of every other matching id; no match or an unavailable source matches nothing and names lane 2 with its reason.,
# ]
def match_rule(rules: list[dict], outcome: dict) -> dict | None:
    """The first authored match wins; an unavailable outcome matches no rule."""
    if not isinstance(outcome, dict) or "available" not in outcome:
        _fail("The outcome is not an extraction result.", code="unavailable_outcome", field="outcome")
    if not outcome.get("available"):
        return None
    chosen, matched_ids = None, []
    for rule in rules:
        when = rule.get("when") if isinstance(rule, dict) else None
        if not isinstance(when, dict) or not _matches(when, outcome):
            continue
        if chosen is None:
            chosen = rule
        matched_ids.append(rule["id"])
    if chosen is None:
        return None
    return {"rule": copy.deepcopy(chosen), "matched_ids": matched_ids, "source": outcome.get("source")}


# @beacon[
#   id=conductor-return-rules@compile_then_start,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Compile one then start through U1 compile_start with the real owner parsers; the returning event session reaches only a prepared seat fork base and no other token interpolates.,
# ]
def compile_then_start(rule: dict, *, refs: dict) -> dict:
    """Compile one start action's argv through U1's `compile_start`.

    `$socket` is the action's own prepared socket; `$program` and `$page` come
    from `refs`; `$event_session` is the established returning pre-pass id and
    may occupy only the `--base` value of `seat.fork`.
    """
    action = _mapping(copy.deepcopy(rule.get("action")), "action", ACTION_KEYS, ("kind",))
    if action["kind"] != "start":
        _fail("Only a start action compiles an argv.", code="malformed_rule", field="action.kind")
    socket = action["socket"]
    start = action["start"]
    argv, command = list(start["argv"]), start["command"]
    base_values = set()
    for index, token in enumerate(argv):
        if token == "--base" and index + 1 < len(argv):
            base_values.add(index + 1)
        elif token.startswith("--base="):
            base_values.add(index)
    replaced = []
    for index, token in enumerate(argv):
        if token == "$socket":
            token = socket
        elif token in ("$program", "$page"):
            if token[1:] not in refs:
                _fail(f"{token} is not available in this request.", code="missing_reference",
                      field="action.start.argv")
            token = refs[token[1:]]
        elif token in ("$event_session", "--base=$event_session"):
            if command != "seat.fork" or (token == "$event_session" and index not in base_values):
                _fail("$event_session may occupy only the --base value of a prepared seat.fork.",
                      code="missing_reference", field="action.start.argv")
            if not refs.get("event_session"):
                _fail("The established returning pre-pass id is not available.", code="missing_reference",
                      field="action.start.argv")
            token = ("--base=" if token == "--base=$event_session" else "") + refs["event_session"]
        elif token.startswith("$"):
            _fail(f"{token} is not a whole-token reference of this grammar.", code="missing_reference",
                  field="action.start.argv")
        replaced.append(token)
    from conductor_bookkeeping import compile_start
    return compile_start({"command": command, "argv": replaced},
                         {"socket": socket, "program": refs.get("program"), "page": refs.get("page")})


# @beacon[
#   id=conductor-return-rules@return_loop_adopted,
#   slice_labels=opc-basic,opc-engine,
#   kind=ast,
#   comment=The return loop's one adoption rule (U2 §6.3, ruled 53GJN0), called by U1's step (BookkeepingRuntime.return_loop_enabled) and U3's fork lane (conductor_forks.adoption) alike: adopted only when the program's own policy mapping says return_loop: adopted AND the existing stage-2 switch has it live (opted_in true, off false, read as booleans). A missing or unreadable field, an unknown switch or a non-boolean reading is not adopted, with no refusal or warning; the switch alone never adopts. Pure: the callers read the policy and the switch.,
# ]
def return_loop_adopted(policy, switch) -> bool:
    """Whether a program has adopted the return loop (U2 contract §6.3; ruled [ap:53GJN0]): its own policy mapping
    says ``return_loop: adopted`` (any case, surrounding space ignored) AND ``return_loop_live(switch)``. ``switch``
    is the engine's switch reading for the program: ``Switchboard.switch`` itself or ``oc.sh switchboard
    return-status``'s ``switch`` field, which carries the same ``opted_in`` and ``off``."""
    field = policy.get("return_loop") if isinstance(policy, dict) else None
    return isinstance(field, str) and field.strip().lower() == "adopted" and return_loop_live(switch)


def return_loop_live(switch) -> bool:
    """The rule's switch half, alone never an adoption: the program is opted in and the Switchboard is on for it
    (stage 2 live), both read as booleans; anything else (None, a missing key, a non-boolean) is not live. A caller may
    test it first to skip the policy read for a program not in stage 2."""
    return isinstance(switch, dict) and switch.get("opted_in") is True and switch.get("off") is False
