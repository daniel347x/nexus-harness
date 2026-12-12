"""Workflowy-writing policy orchestration (W1-F3 §6.1.2, rev 3 C1).

This module owns the two effects that need a Workflowy write while the authoritative policy becomes a
separate ``StageConfiguration``:

* ``adopt_stage_configuration`` — the explicit ``oc.sh room policy set`` command;
* ``cleanup_superseded_root_stub`` — the shared, idempotent removal of an obsolete root ``policy:`` fence.

Nothing here names a ``meta_*`` table: the policy authority is ``prog_records(kind='program_config')``, written
through ``ProgRecords.set_program_config`` (SQLite FIRST, under ``oc_seal.program_lock``), and Workflowy holds only the
one-way mirror the same call then refreshes.  The pure resolution and the exact edit calculation live in
``engine.meta.policy``; this module is the transport layer around them.
"""
from __future__ import annotations

import json
import re

from engine.meta import policy as authority
from engine.meta import rules
from engine.prog.store import (EngineTypedNotMigrated, ProgRecords, pause_source_sha256,
                               policy_source_sha256)
from engine.room import Room
from oc_records_check import MirrorDriftConflict

import oc_seal


def _canonical(value) -> str | None:
    return rules._ap_in(value)


def _core(value) -> str | None:
    found = _canonical(value)
    return found[4:-1] if found else None


def _state_configuration(state_note: str | None) -> str | None:
    """The StageConfiguration handle a ConductorState note's own mapping names, canonical or None."""
    from engine.meta.policy import _extract_block_status
    status, parsed = _extract_block_status(state_note or "", "conductor_state")
    if status == "ok" and isinstance(parsed, dict) and isinstance(parsed.get("conductor_state"), dict):
        return _canonical(parsed["conductor_state"].get("stage_configuration"))
    return None


async def _note(wf, handle: str) -> str:
    """One exact note through the Workflowy client, or the adapter's own error."""
    _name, note = await wf.read_note(handle)
    return note or ""


def _stage_configuration_edit(note: str, handle: str) -> tuple[str, str] | None:
    """The one-line change setting ``conductor_state.stage_configuration``; None when already exact."""
    wanted = f"stage_configuration: {json.dumps(handle)}"
    lines = (note or "").splitlines(keepends=True)
    for line in lines:
        if re.match(r"^\s*stage_configuration\s*:", line):
            indent = line[:len(line) - len(line.lstrip())]
            replacement = f"{indent}{wanted}" + ("\n" if line.endswith("\n") else "")
            return (line, replacement) if line != replacement else None
    for index, line in enumerate(lines):
        if re.match(r"^conductor_state\s*:\s*$", line.rstrip("\r\n")):
            break
    else:
        return None
    indent = "  "
    replacement = f"{indent}{wanted}\n"
    return ("", replacement)


async def _edit(wf, handle: str, old: str, new: str) -> None:
    await wf.call("node", "edit", {"node_handle": handle, "note_search": old, "note_replace": new})


async def _state_handle(wf, program: str, root_note: str) -> tuple[str | None, bool]:
    """(handle, pinned): ``program_interface.state`` when pinned, else the one titled root child.

    Real ``Workflowy.children()`` rows are ``{uuid, name}``: match the title through ``oc_registry.STATE_TITLE``
    after stripping the AP-ID, then take the child's AP-ID from its name (falling back to its UUID).
    """
    from oc_archive_inventory import title
    from oc_registry import STATE_TITLE
    from oc_view import extract_yaml_block

    parsed = extract_yaml_block(root_note, "program_interface") or {}
    interface = parsed.get("program_interface") if isinstance(parsed, dict) else None
    pointer = _canonical((interface or {}).get("state")) if isinstance(interface, dict) else None
    if pointer:
        return pointer, True
    children = await wf.children(program)
    titled = [child for child in children if STATE_TITLE.match(title(child))]
    if len(titled) == 1:
        child = titled[0]
        handle = _canonical(child.get("ap_id") or child.get("name") or child.get("id")) or child.get("uuid")
        return (str(handle) if handle else None), False
    return None, False


# @beacon[
#   id=oc-policy@cleanup_superseded_root_stub,
#   slice_labels=opc-program-core,
#   kind=ast,
#   comment=The shared idempotent effect that removes only a superseded root policy fence through one exact node.edit, but only after the distinct StageConfiguration has been read and resolved as that program's live policy (coverage ok, source stage_config, superseded root stub 1); a missing, unreadable or unparseable StageConfiguration, a self-handle fixture root, a quick program or an already-clean root is a zero-write no-op.,
# ]
async def cleanup_superseded_root_stub(wf, program: str, stage_config_handle: str,
                                       *, stage_config_note: str | None = None) -> dict:
    """Remove one obsolete root ``policy:`` fence once the distinct StageConfiguration parses as the authority."""
    program = rules.program_handle(program) or str(program)
    config = _canonical(stage_config_handle)
    if config is None or _core(config) == _core(program):
        return {"program": program, "changed": False, "reason": "self_handle"}
    root_note = await _note(wf, program)
    if stage_config_note is None:
        try:
            stage_config_note = await _note(wf, config)
        except Exception as error:  # noqa: BLE001 — an unreadable authority removes nothing
            return {"program": program, "changed": False,
                    "reason": f"stage_config_unreadable: {type(error).__name__}"}
    resolved = authority.resolve_policy_docs(
        program_handle=program, root_note=root_note,
        conductor_state_doc={"stage_configuration": config}, stage_config_handle=config,
        stage_config_note=stage_config_note)
    if not (resolved.get("policy_coverage") == "ok"
            and resolved.get("policy_source") == "stage_config"
            and resolved.get("superseded_root_policy") == 1):
        return {"program": program, "changed": False,
                "reason": resolved.get("policy_last_error") or resolved.get("policy_coverage")}
    edit = authority.compute_superseded_root_stub_edit(root_note, program, config)
    if edit is None:
        return {"program": program, "changed": False}
    old, new = edit
    await _edit(wf, program, old, new)
    return {"program": program, "changed": True}


# @beacon[
#   id=oc-policy@adopt_stage_configuration,
#   slice_labels=opc-program-core,opc-room-api,
#   kind=ast,
#   comment=The hold-fenced explicit policy adoption, all live Workflowy reads and writes under oc_seal.program_lock: refuse a quick program, a self-handle, an unmigrated store (EngineTypedNotMigrated) or any non-stage_config resolution with zero writes; while engine_typed_verified_at is NULL refuse fail-closed (MirrorDriftConflict) when the live external policy or pause digest drifted from the cutover baseline; commit ProgRecords.set_program_config FIRST, then rewrite only the ConductorState pointer, the optional state pointer and the superseded root stub one-way, recording the mirror digest -- never a SQLite rollback on a mirror failure and never a Workflowy-authority fallback.,
# ]
async def adopt_stage_configuration(store, wf, program: str, stage_config_handle: str, *,
                                    caller: str | None = None) -> dict:
    """Adopt one distinct live StageConfiguration for a program the caller holds."""
    from engine.meta import calling_session

    program = rules.program_handle(program) or str(program)
    config = _canonical(stage_config_handle)
    if config is None:
        raise ValueError("expected a StageConfiguration [ap:CORE] handle")
    if _core(config) == _core(program):
        raise ValueError(f"{config} is the program root; adoption requires a distinct StageConfiguration [ap:SC]")
    caller = caller or calling_session()
    if not caller:
        raise PermissionError("policy adoption needs a calling Conductor session")
    held = Room.over(store).holds(f"program:{program}", session=caller, index_only=True)
    if ((held.get("data") or {}).get("ok")) is not True:
        refusal = (held.get("data") or {}).get("refusal") or (held.get("error") or {}).get("message")
        raise PermissionError(f"the caller does not hold program {program}: {refusal or 'refused'}")

    prog = ProgRecords(store)
    async with oc_seal.program_lock(_core(program), oc_seal.LOCK_SECONDS):
        ProgRecords.ensure(store)
        if ProgRecords.engine_typed_migrated_at(store) is None:
            raise EngineTypedNotMigrated(
                "engine_typed cutover pending (prog_meta['engine_typed_migrated_at'] unset); nothing written")

        root_note = await _note(wf, program)
        if authority.resolve_policy_docs(program_handle=program, root_note=root_note).get("kind") == "quick":
            raise RuntimeError(f"{program} is a quick program: it has no separate StageConfiguration policy")
        state_handle, pinned = await _state_handle(wf, program, root_note)
        if not state_handle:
            raise RuntimeError(f"program {program} has no single ConductorState")
        state_note = await _note(wf, state_handle)
        try:
            config_note = await _note(wf, config)
        except Exception as error:  # noqa: BLE001 — a missing/unreadable authority is a refusal, never a fallback
            raise RuntimeError(f"StageConfiguration {config} could not be read: {error}") from error
        resolved = authority.resolve_policy_docs(
            program_handle=program, root_note=root_note,
            conductor_state_doc={"stage_configuration": config}, stage_config_handle=config,
            stage_config_note=config_note)
        if resolved.get("policy_coverage") != "ok":
            raise RuntimeError(resolved.get("policy_last_error") or
                               f"StageConfiguration {config} is not authoritative")
        if resolved.get("kind") == "quick":
            raise RuntimeError(f"{program} is a quick program: it has no separate StageConfiguration policy")
        if _core(config) != _core(program) and resolved.get("policy_source") != "stage_config":
            raise RuntimeError(f"StageConfiguration {config} did not resolve as the program's stage_config source")

        # The external digests the cutover baseline pinned, from the ALREADY-READ live notes.
        existing_sc = _state_configuration(state_note)
        if existing_sc == config:
            existing_sc_note = config_note
        elif existing_sc:
            existing_sc_note = await _note(wf, existing_sc)
        else:
            existing_sc_note = None
        live_policy_sha = policy_source_sha256(root_note, state_note, existing_sc, existing_sc_note)
        live_pause_sha = pause_source_sha256(root_note)
        verified_at = ProgRecords.engine_typed_verified_at(store)
        cutover = ProgRecords.cutover_digests(store).get(program) or {}
        if verified_at is None and (
                ("policy_sha256" in cutover and live_policy_sha != cutover["policy_sha256"])
                or ("pause_sha256" in cutover and live_pause_sha != cutover["pause_sha256"])):
            raise MirrorDriftConflict(
                f"{program}'s external Workflowy policy or pause record drifted from the typed cutover baseline "
                "before --verify; run `oc.sh room typed-migrate --verify` / `--adopt-late-external`. Nothing written.")

        # SQLite FIRST: the one authority commits before any Workflowy edit.
        saved = prog.set_program_config(
            program, kind=resolved["kind"], stage_config_handle=config,
            policy_source=resolved["policy_source"], policy=resolved["policy"],
            superseded_root_policy=int(resolved.get("superseded_root_policy") or 0))

        cleanup: dict = {"program": program, "changed": False, "reason": "mirror_skipped"}
        mirror_warning = None
        last_sha = ProgRecords.mirror_digest(store, program, "program_config")
        if verified_at is not None and last_sha is not None and live_policy_sha != last_sha:
            mirror_warning = ("MirrorDriftConflict: Workflowy policy sources diverged from the last mirrored "
                              "digest; SQLite truth kept and the external witness preserved")
        else:
            try:
                new_state_note = state_note
                edit = _stage_configuration_edit(state_note, config)
                if edit is not None:
                    old, new = edit
                    if old:
                        await _edit(wf, state_handle, old, new)
                        new_state_note = state_note.replace(old, new, 1)
                    else:   # no stage_configuration line yet: insert it inside the conductor_state mapping
                        anchor = next((line for line in state_note.splitlines(keepends=True)
                                       if re.match(r"^conductor_state\s*:\s*$", line.rstrip("\r\n"))), None)
                        if anchor is None:
                            raise RuntimeError(f"ConductorState {state_handle} has no conductor_state mapping")
                        await _edit(wf, state_handle, anchor, anchor + new)
                        new_state_note = state_note.replace(anchor, anchor + new, 1)
                if not pinned:
                    from oc_registry import _state_edit
                    pointer = _state_edit(root_note, state_handle)
                    if pointer is not None:
                        await _edit(wf, program, *pointer)
                cleanup = await cleanup_superseded_root_stub(wf, program, config, stage_config_note=config_note)
                try:
                    mirror_sha = policy_source_sha256(await _note(wf, program), await _note(wf, state_handle),
                                                      config, config_note)
                except Exception:  # noqa: BLE001 — a read-back failure never invents a digest
                    mirror_sha = policy_source_sha256(root_note, new_state_note, config, config_note)
                prog.set_mirror_digest(program, "program_config", mirror_sha)
            except Exception as error:  # noqa: BLE001 — FM-3: SQLite truth stands, the external witness is kept
                mirror_warning = (f"SQLite policy committed; Workflowy mirror failed: "
                                  f"{type(error).__name__}: {' '.join(str(error).split())[:200]}")
        return {"program": program, "stage_config_handle": config,
                "policy_source": saved.body["policy_source"], "policy": saved.body["policy"],
                "version": saved.version, "cleanup": cleanup,
                **({"mirror_warning": mirror_warning} if mirror_warning else {})}
