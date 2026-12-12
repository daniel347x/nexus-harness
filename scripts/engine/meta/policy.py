"""The one authoritative program policy: pure resolution, dry/stale-safe live reads, and the exact
superseded-root-stub edit (W1-F3 §6.1.2).

Nothing here writes anything. Workflowy-write orchestration lives in ``scripts/oc_policy.py``; the typed
``prog_records(kind='program_config')`` writer is ``ProgRecords.set_program_config``. The precedence is:

1. a quick program's root ``policy:`` block (``profile: quick``, read locally);
2. a distinct live ``ConductorState.stage_configuration`` handle (never the historical
   ``program_interface.seed.stage_configuration``);
3. the root ``policy:`` block itself (a seed stub or a deliberate root policy).

The returned policy never carries ``hold_lines``/``max_lines``: those belong to ``Room.allocator``.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import time

import yaml

STRIP_KEYS = frozenset({"hold_lines", "max_lines"})
_AP = re.compile(r"\[?ap:([A-Za-z0-9]{3,})\]?", re.IGNORECASE)


def _canonical_ap(value) -> str | None:
    """The ``[ap:CORE]`` a record's value names (a YAML list of one included), uppercased; else None."""
    found = _AP.search(str(value or ""))
    return f"[ap:{found.group(1).upper()}]" if found else None


def _core(handle: str | None) -> str | None:
    found = _canonical_ap(handle)
    return found[4:-1] if found else None


def _clean_policy(pol: dict | None) -> dict | None:
    """A deep copy of the policy without the allocator's line caps; None for anything but a mapping."""
    if not isinstance(pol, dict):
        return None
    return {key: copy.deepcopy(value) for key, value in pol.items() if key not in STRIP_KEYS}


def _policy_revision(pol: dict | None) -> str | None:
    """A short, stable fingerprint of the parsed policy (order independent, JSON-safe)."""
    if pol is None:
        return None
    body = json.dumps(pol, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]


def _extract_block_status(note: str, key: str) -> tuple[str, dict | None]:
    """The fenced (or bare) YAML block that declares ``key``: ``('ok', {key: …})``, ``('unparseable', None)``
    when it declares the key but does not parse as a mapping holding it, or ``('absent', None)``.

    This mirrors ``oc_view.extract_yaml_block_status`` without importing a view module into ``engine/meta``.
    """
    text = note or ""
    key_rx = re.compile(rf"^\s*{re.escape(key)}\s*:", flags=re.M)
    fences = re.findall(r"```(?:yaml|yml)?\s*\n(.*?)```", text, flags=re.S)
    candidates = [fence for fence in fences if key_rx.search(fence)]
    saw_key = bool(candidates)
    if not candidates:
        match = re.search(rf"^{re.escape(key)}\s*:\s*\n((?:[ \t]+.*\n?)+)", text, flags=re.M)
        if match:
            candidates = [key + ":\n" + match.group(1)]
            saw_key = True
        elif key_rx.search(text):
            saw_key = True
    for candidate in candidates:
        try:
            parsed = yaml.safe_load(candidate)
            if isinstance(parsed, dict) and key in parsed:
                return "ok", parsed
        except Exception:  # noqa: BLE001 — a malformed block is the caller's typed unparseable, never an exception
            continue
    return ("unparseable", None) if saw_key else ("absent", None)


def _quick_policy(root_note: str | None):
    """A quick program's parsed ``policy`` and ``quick_state`` (``profile: quick``), read here from the note's own
    fences: the one quick test, with no shared reader imported."""
    status, parsed = _extract_block_status(root_note or "", "policy")
    if status != "ok" or not isinstance(parsed, dict):
        return None
    pol = parsed.get("policy")
    if not isinstance(pol, dict) or str(pol.get("profile") or "").strip() != "quick":
        return None
    state = parsed.get("quick_state")
    return pol, (state if isinstance(state, dict) else {})


def _reading(*, program: str, kind: str | None, stage_config_handle: str | None, policy_source: str | None,
             policy: dict | None, superseded_root_policy: int, policy_coverage: str,
             policy_last_error: str | None, policy_as_of: float | None = None,
             policy_nodes: dict | None = None) -> dict:
    return {"program": program, "kind": kind, "stage_config_handle": stage_config_handle,
            "policy_source": policy_source, "policy": policy,
            "superseded_root_policy": int(bool(superseded_root_policy)),
            "policy_revision": _policy_revision(policy), "policy_coverage": policy_coverage,
            "policy_last_error": policy_last_error, "policy_as_of": policy_as_of,
            "policy_nodes": dict(policy_nodes or {})}


# @beacon[
#   id=engine-meta@resolve_policy_docs,
#   slice_labels=opc-program-core,opc-room-api,
#   kind=ast,
#   comment=Resolve one program's authoritative policy purely from already-read records: quick policy first, then a distinct live StageConfiguration, then the root policy stub; strips allocator line caps, never reads seed.stage_configuration, and types every missing or unparseable source instead of falling back.,
# ]
def resolve_policy_docs(*, program_handle: str, root_note: str, kind_hint: str | None = None,
                        conductor_state_doc: dict | None = None, stage_config_handle: str | None = None,
                        stage_config_note: str | None = None,
                        stage_config_error: str | None = None) -> dict:
    """Resolve policy precedence over documents already read (no I/O): pure and total."""
    program = _canonical_ap(program_handle) or str(program_handle)
    note = root_note or ""
    quick = _quick_policy(note)
    root_status, root_doc = _extract_block_status(note, "policy")
    root_policy = root_doc.get("policy") if root_status == "ok" and isinstance(root_doc, dict) else None
    kind = "quick" if quick is not None else (kind_hint if kind_hint in ("quick", "full") else "full")
    if kind == "quick":
        raw = quick[0] if quick is not None else (root_policy if kind_hint == "quick" else None)
        pol = _clean_policy(raw)
        return _reading(program=program, kind="quick", stage_config_handle=None, policy_source="quick_policy",
                        policy=pol, superseded_root_policy=0,
                        policy_coverage="ok" if pol is not None else "stage_config_missing",
                        policy_last_error=None if pol is not None else "quick policy block missing")

    if isinstance(conductor_state_doc, dict) and isinstance(conductor_state_doc.get("conductor_state"), dict):
        conductor_state_doc = conductor_state_doc["conductor_state"]
    state = conductor_state_doc if isinstance(conductor_state_doc, dict) else {}
    raw_sc = stage_config_handle or state.get("stage_configuration")
    sc = _canonical_ap(raw_sc)
    if sc is not None and _core(sc) != _core(program):
        common = {"program": program, "kind": "full", "stage_config_handle": sc, "policy_source": "stage_config"}
        if stage_config_error:
            return _reading(**common, policy=None, superseded_root_policy=0, policy_coverage="stage_config_missing",
                            policy_last_error=str(stage_config_error))
        if stage_config_note is None:
            return _reading(**common, policy=None, superseded_root_policy=0, policy_coverage="stage_config_missing",
                            policy_last_error=f"StageConfiguration {sc} is missing")
        inner = None
        status, parsed = _extract_block_status(stage_config_note, "stage_configuration")
        if status == "ok" and isinstance(parsed, dict) and isinstance(parsed.get("stage_configuration"), dict):
            inner = parsed["stage_configuration"]
        else:
            status, parsed = _extract_block_status(stage_config_note, "policy")
            if status == "ok" and isinstance(parsed, dict) and isinstance(parsed.get("policy"), dict):
                inner = parsed["policy"]
        if inner is None:
            return _reading(**common, policy=None, superseded_root_policy=0,
                            policy_coverage="stage_config_unparseable",
                            policy_last_error=f"StageConfiguration {sc} does not parse as a YAML mapping")
        pol = _clean_policy(inner)
        return _reading(**common, policy=pol, superseded_root_policy=1 if root_status != "absent" else 0,
                        policy_coverage="ok", policy_last_error=None)

    # Case 3: no distinct StageConfiguration: the root's own policy block is the authority.
    if root_status == "ok":
        pol = _clean_policy(root_policy)
        if pol is None:
            return _reading(program=program, kind="full", stage_config_handle=None, policy_source="root_policy",
                            policy=None, superseded_root_policy=0, policy_coverage="stage_config_unparseable",
                            policy_last_error="root policy block does not parse as a YAML mapping")
        stub = bool(pol.get("seed_stub")) or (str(pol.get("profile") or "").strip() == "minimal"
                                              and pol.get("accepted") is None)
        self_handle = sc is not None and _core(sc) == _core(program)
        handle = program if (self_handle or str(pol.get("fixtures") or "").strip() == "root-note") else None
        return _reading(program=program, kind="full", stage_config_handle=handle,
                        policy_source="seed_stub" if stub else "root_policy", policy=pol,
                        superseded_root_policy=0, policy_coverage="ok", policy_last_error=None)
    if root_status == "unparseable":
        return _reading(program=program, kind="full", stage_config_handle=None, policy_source="root_policy",
                        policy=None, superseded_root_policy=0, policy_coverage="stage_config_unparseable",
                        policy_last_error="root policy block does not parse")
    return _reading(program=program, kind="full", stage_config_handle=None, policy_source=None, policy=None,
                    superseded_root_policy=0, policy_coverage="stage_config_missing",
                    policy_last_error="no StageConfiguration or root policy block found")


def _fail(program: str, coverage: str, as_of: float, error: str) -> dict:
    return _reading(program=program, kind=None, stage_config_handle=None, policy_source=None, policy=None,
                    superseded_root_policy=0, policy_coverage=coverage, policy_last_error=error,
                    policy_as_of=as_of, policy_nodes={})


def _node_id(node: dict | None) -> str | None:
    """A records read's node UUID (``id``; a child listing's ``uuid`` as a fallback), or None."""
    value = (node or {}).get("id") or (node or {}).get("uuid")
    return str(value) if value else None


def _read_node(port, handle: str) -> dict | None:
    """One record through the records adapter: its socket read, else its root read (tests may hold either)."""
    reader = getattr(port, "socket", None)
    if reader is not None:
        found = reader(handle)
        if found is not None:
            return found
    return port.root(handle)


# @beacon[
#   id=engine-meta@fresh_policy,
#   slice_labels=opc-program-core,opc-room-api,
#   kind=ast,
#   comment=Read a program's policy from live records now, strictly read-only: root, its ConductorState pointer, and a distinct StageConfiguration; a transport failure reads workflowy_unreadable rather than falling back to a cached stub or the historical seed pointer, and a successful read returns the resolved state/stage-config node UUIDs for the keeper's targeted refresh.,
# ]
def fresh_policy(records_port, program_handle: str, *, root: dict | None = None,
                 now: float | None = None) -> dict:
    """Live, read-only policy resolution: never writes SQLite or Workflowy, never reads ``seed.stage_configuration``."""
    as_of = time.time() if now is None else float(now)
    program = _canonical_ap(program_handle) or str(program_handle)
    if root is None:
        try:
            root = records_port.root(program)
        except Exception as error:  # noqa: BLE001 — an unreadable source is typed coverage, never an exception
            return _fail(program, "workflowy_unreadable", as_of, f"{type(error).__name__}: {error}")
    if root is None:
        return _fail(program, "stage_config_missing", as_of, f"program root {program} is missing")
    note = root.get("note") or ""
    quick = _quick_policy(note)
    status, parsed = _extract_block_status(note, "program_interface")
    interface = parsed.get("program_interface") if status == "ok" and isinstance(parsed, dict) else None
    state_handle = _canonical_ap(interface.get("state")) if isinstance(interface, dict) else None
    conductor_state = None
    state_node = None
    if quick is None and state_handle:
        try:
            state_node = _read_node(records_port, state_handle)
        except Exception as error:  # noqa: BLE001
            return _fail(program, "workflowy_unreadable", as_of, f"{type(error).__name__}: {error}")
        if state_node is not None:
            status, parsed = _extract_block_status(state_node.get("note") or "", "conductor_state")
            if status == "ok" and isinstance(parsed, dict) and isinstance(parsed.get("conductor_state"), dict):
                conductor_state = parsed["conductor_state"]
    state = conductor_state if isinstance(conductor_state, dict) else {}
    sc = _canonical_ap(state.get("stage_configuration"))
    stage_config_note = None
    config_node = None
    if sc is not None and _core(sc) != _core(program):
        try:
            config_node = _read_node(records_port, sc)
        except Exception as error:  # noqa: BLE001
            return _fail(program, "workflowy_unreadable", as_of, f"{type(error).__name__}: {error}")
        if config_node is not None:
            stage_config_note = config_node.get("note") or ""
    resolved = resolve_policy_docs(program_handle=program, root_note=note,
                                   conductor_state_doc=conductor_state, stage_config_handle=sc,
                                   stage_config_note=stage_config_note, stage_config_error=None)
    resolved["policy_as_of"] = as_of
    # The keeper refreshes a cached policy when the journal names either node, even outside the root's own subtree.
    resolved["policy_nodes"] = {"state": _node_id(state_node), "stage_config": _node_id(config_node)}
    return resolved


# @beacon[
#   id=engine-meta@compute_superseded_root_stub_edit,
#   slice_labels=opc-program-core,
#   kind=ast,
#   comment=The exact single-block edit that removes one superseded root policy fence: never for a quick program or a self-handle fixture root, never touching the program interface (seed included), its pause record or prose, and None once there is no stub left to remove.,
# ]
def compute_superseded_root_stub_edit(root_note: str, program_handle: str,
                                      stage_config_handle: str) -> tuple[str, str] | None:
    """(exact search, replacement) removing only the superseded root ``policy:`` fence, or None."""
    program = _canonical_ap(program_handle) or str(program_handle)
    sc = _canonical_ap(stage_config_handle)
    if not sc or _core(sc) == _core(program):
        return None
    if _quick_policy(root_note) is not None:
        return None
    text = root_note or ""
    for match in re.finditer(r"```(?:yaml|yml)?[ \t]*\n(.*?)```", text, flags=re.S):
        try:
            parsed = yaml.safe_load(match.group(1))
        except Exception:  # noqa: BLE001 — another malformed block is not this edit's business
            continue
        if not isinstance(parsed, dict) or "policy" not in parsed:
            continue
        if "program_interface" in parsed:
            continue
        if not isinstance(parsed.get("policy"), dict):
            continue
        block = match.group(0)
        if text[match.end():match.end() + 2] == "\n\n":
            return block + "\n\n", ""
        if text[match.end():match.end() + 1] == "\n":
            return block + "\n", ""
        return block, ""
    return None
