"""Upfront immutable acceptance tests for Tail Packet 2 · AP-P3 (AT-AP05).

LOCKED contract: [ap:TYHEJP] rev 5 (§0 AP-Q2 & Preserved Policies #1–#3, §1.3 H12/H13,
§2.2 A4 + Tower Item 3, §4 AP-P3, §5 AT-AP05).
Covers:
- config/native-quick-workers.json retired (must NOT exist).
- oc_backend.native_quick_worker(agent) exact 8-key value invariants including bare
  `"model": "gemini-4-neon"` (NEVER `"antigravity/gemini-4-neon"`), exact 5-key
  `context_reference`, `launch == ["quick", "conductor"]`, `quota_note`, and valid
  `doctrine_source` verified across all caller modules (`oc_backend.backend_for`,
  `agy_launch_choice`, `oc_allocator`, `oc_allocator_compile`, `oc_seat_posture`,
  `oc_view_research`, `boom_bridge`).
- `agy_context.context_report` missing-label fallback wired to
  `model_catalog.neon_context_reference()`, setting `planning_reference.clean_recall`
  and `advisory.strong_landing_fraction` (+ advice threshold) dynamically (`L3` + Item 3).
- `claude_headless/launch.py` refuses retired effort `ultracode` (`L2`) and delegates
  model/effort validation to `model_catalog`.
- `gpt62_launch_guard.check_launch` resolves `agent_twin` from `agent_catalog.twin_agent`
  while preserving `WARNING_ONLY` semantics.
- `background_seat_policy` preserves live `origin/main @f39b16ea`/`@a726678d` policy:
  refuses standing/background/boom-finder on Neon while permitting boom gatherers/answerers
  (`MGR_TOOL.boom`, `oc_view.research`, `oc_view.answer`) AND wall-clock optimizers/Towers
  (`ANALYST.wallclock`, `ANALYST.tower`, `[ap:3GYGDH]`).
- `oc_usage_neon._call` validates against `model_catalog.neon_transcript_models()`.
- Calibrated pricing / Refine `anthropic_display_pricing` NEVER governs launch/allocator
  eligibility.
"""
from __future__ import annotations

import copy
import importlib
import json
from pathlib import Path
import sys
import uuid

import pytest

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent
PANE = REPO / "transcription-pane"
MODELS_JSON = REPO / "config" / "models.json"
AGENTS_TOML = REPO / "config" / "agents.toml"
NATIVE_QUICK_WORKERS_JSON = REPO / "config" / "native-quick-workers.json"
EXTERNAL_QUICK_DOCTRINE = "/mnt/e/__daniel347x/__Dan_Root/__repos/quick-worker/AGENTS.md"


def _ensure_paths(*paths: Path) -> None:
    for p in paths:
        s = str(p)
        if s not in sys.path:
            sys.path.insert(0, s)


def _import_catalogs():
    _ensure_paths(SCRIPTS)
    try:
        mc = importlib.import_module("model_catalog")
        ac = importlib.import_module("agent_catalog")
    except ImportError as exc:
        pytest.fail(f"missing model_catalog/agent_catalog (AP-P1/AP-P2): {exc}")
    return mc, ac


def _redirect_model_catalog(monkeypatch, mc, target: Path) -> None:
    orig_load = mc.load_catalog
    monkeypatch.setattr(mc, "load_catalog", lambda *, path=None: orig_load(path=target if path is None else path))
    for attr in dir(mc):
        val = getattr(mc, attr, None)
        if isinstance(val, Path) and val.name == "models.json":
            monkeypatch.setattr(mc, attr, target)


def _redirect_agent_catalog(monkeypatch, ac, target: Path) -> None:
    orig_load = ac.load_catalog
    monkeypatch.setattr(ac, "load_catalog", lambda *, path=None: orig_load(path=target if path is None else path))
    for attr in dir(ac):
        val = getattr(ac, attr, None)
        if isinstance(val, Path) and val.name == "agents.toml":
            monkeypatch.setattr(ac, attr, target)


def test_at_ap05_native_quick_workers_retired_and_value_invariants_preserved():
    """AT-AP05 (A4 + Item 3): config/native-quick-workers.json is deleted; native_quick_worker(agent)
    returns exact 8 keys with bare 'gemini-4-neon', exact 5-key context_reference, and valid
    doctrine_source, propagating cleanly without double-prefixing across every caller module."""
    mc, ac = _import_catalogs()
    assert not NATIVE_QUICK_WORKERS_JSON.exists(), (
        f"AP-Q2 violation: {NATIVE_QUICK_WORKERS_JSON} must be deleted in AP-P3"
    )

    _ensure_paths(SCRIPTS, PANE)
    import oc_backend
    import oc_allocator
    import oc_allocator_compile
    import oc_seat_posture
    import oc_view_research

    assert not hasattr(oc_backend, "NATIVE_QUICK_WORKERS"), "oc_backend.NATIVE_QUICK_WORKERS constant must be deleted"
    assert not hasattr(oc_backend, "AGENT_DIR"), "oc_backend.AGENT_DIR constant must be deleted"

    expected_keys = {
        "backend",
        "model",
        "effort",
        "family",
        "launch",
        "quota_note",
        "doctrine_source",
        "context_reference",
    }
    expected_ctx_keys = {
        "planning_reference",
        "first_checkpoint",
        "source",
        "preparation_fraction",
        "strong_landing_fraction",
    }
    expected_ref = mc.neon_context_reference("gemini-4-neon")
    assert set(expected_ref.keys()) == expected_ctx_keys

    # H21 (before AP-P7 / prompt_slots.toml) keeps external quick-worker/AGENTS.md;
    # H22 (AP-P7) switches doctrine_source to the managed runtime quick-worker file.
    h22_active = (REPO / "config" / "prompt_slots.toml").is_file() and not (REPO / "agents" / "AGENTS.md").exists()

    for alias, effort in (("quick-neon-xhigh", "xhigh"), ("quick-neon-high", "high")):
        entry = oc_backend.native_quick_worker(alias)
        assert isinstance(entry, dict), f"native_quick_worker({alias!r}) returned {entry!r}"
        assert set(entry.keys()) == expected_keys, f"{alias} keys mismatch: {set(entry.keys())}"
        assert entry["backend"] == "antigravity"
        assert entry["model"] == "gemini-4-neon", (
            f"A4/Item 3 violation: model must be bare 'gemini-4-neon', got {entry['model']!r}"
        )
        assert entry["effort"] == effort
        assert entry["family"] == "neon"
        assert entry["launch"] == ["quick", "conductor"]
        assert isinstance(entry["quota_note"], str) and entry["quota_note"].strip()
        assert set(entry["context_reference"].keys()) == expected_ctx_keys
        assert entry["context_reference"] == expected_ref
        if not h22_active:
            assert entry["doctrine_source"] == EXTERNAL_QUICK_DOCTRINE, (
                f"A4 violation during H21: doctrine_source must be {EXTERNAL_QUICK_DOCTRINE!r}, got {entry['doctrine_source']!r}"
            )
        else:
            assert entry["doctrine_source"].endswith("quick-worker/AGENTS.md")

    # End-to-end caller propagation with ZERO double-prefixing (`antigravity/antigravity/...`)
    assert oc_backend.backend_for("quick-neon-xhigh") == "antigravity"
    assert oc_backend.backend_for("antigravity/gemini-4-neon#xhigh") == "antigravity"

    choice = oc_backend.agy_launch_choice("gemini-4-neon", "xhigh")
    assert choice["model"] == "gemini-4-neon"
    assert choice["model_ref"] == "antigravity/gemini-4-neon#xhigh"
    assert choice["agent"] == "quick-neon-xhigh"

    agents = oc_allocator.Agents()
    assert agents.model("quick-neon-xhigh", "at-ap05") == "antigravity/gemini-4-neon"

    seat_cat = oc_allocator_compile.SeatCatalog()
    route = seat_cat.route("quick-neon-xhigh")
    assert route["model"] == "antigravity/gemini-4-neon"
    assert route["seat"] == "gemini-4-neon@xhigh"
    assert route["pool"] == "neon"

    assert oc_seat_posture.model_of_agent("quick-neon-xhigh") == "antigravity/gemini-4-neon#xhigh"
    assert oc_view_research._registered_quick("quick-neon-xhigh") is True


def test_at_ap05_agy_context_missing_label_fallback_reads_model_catalog(tmp_path, monkeypatch):
    """AT-AP05 (L3 + [ap:5T3QAF] #1 + Item 3): agy_context.context_report missing-label fallback
    reads model_catalog.neon_context_reference(), driving planning_reference.tokens, clean_recall,
    first_checkpoint, source, advisory.target_fraction, strong_landing_fraction, and advice threshold."""
    mc, _ = _import_catalogs()
    assert MODELS_JSON.is_file(), f"missing {MODELS_JSON}"
    data = json.loads(MODELS_JSON.read_text(encoding="utf-8"))
    synth = copy.deepcopy(data)
    synth["antigravity"]["models"]["gemini-4-neon"]["context_reference"] = {
        "planning_reference": 612345,
        "first_checkpoint": 654321,
        "source": "[ap:SYNTH0] section 9",
        "preparation_fraction": 0.85,
        "strong_landing_fraction": 0.92,
    }
    synth_path = tmp_path / "models.json"
    synth_path.write_text(json.dumps(synth, indent=2), encoding="utf-8")
    _redirect_model_catalog(monkeypatch, mc, synth_path)

    _ensure_paths(SCRIPTS)
    from claude_headless.agy_context import Transcript, context_report
    from claude_headless.agy_delivery import Delivery
    from claude_headless.store import Store, private_dir

    store = Store(tmp_path / "store")
    try:
        sid = str(uuid.uuid4())
        native = str(uuid.uuid4())
        run_dir = private_dir(tmp_path / "runs" / sid)
        # Deliberately omit labels['native_context_reference'] and record['context_target']
        record = {
            "host_uuid": sid,
            "execution_id": "agy-" + sid,
            "generation": 1,
            "native_session_id": native,
            "run_dir": str(run_dir),
            "model": "gemini-4-neon",
            "effort": "xhigh",
            "owner": "owned",
            "durability": "verified",
            "context_epoch": 0,
            "choices": {"verified": True, "native_model_id": "gemini-4-neon-xhigh"},
            "hook_coverage": {"state": "observed", "counts": {}},
            "reported_window": 1048576,
            "reported_window_cursor": "fixture usage update",
            "labels": {},
        }
        # Occupancy = 570_000 -> >= 612_345 * 0.92 (563_357.4) so strong-landing threshold fires
        # while < 612_345 * 0.95 (581_727.75), proving the 0.92 catalog fraction drives advice too!
        root = tmp_path / "native" / native
        tpath = root / ".system_generated/logs/transcript_full.jsonl"
        tpath.parent.mkdir(parents=True, exist_ok=True)
        rows = [
            {"step_index": 0, "status": "DONE", "source": "USER_EXPLICIT", "type": "USER_INPUT", "content": "hi"},
            {
                "step_index": 1,
                "status": "DONE",
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-neon-xhigh",
                "input_tokens": 500_000,
                "cache_read_tokens": 70_000,
                "output_tokens": 100,
                "created_at": "2026-12-11T12:00:00Z",
                "content": "ok",
            },
        ]
        tpath.write_bytes(b"".join((json.dumps(r) + "\n").encode("utf-8") for r in rows))
        Transcript(store, record).observe({
            "conversationId": native,
            "artifactDirectoryPath": str(root),
            "transcriptPath": str(tpath),
            "modelName": "gemini-4-neon-xhigh",
        })
        report = context_report(store, record, Delivery(store, record))
    finally:
        store.db.close()

    pr = report["planning_reference"]
    adv = report["advisory"]
    assert pr["tokens"] == 612345
    assert pr["clean_recall"] == 612345
    assert pr["first_checkpoint"] == 654321
    assert pr["source"] == "[ap:SYNTH0] section 9"
    assert adv["target_fraction"] == pytest.approx(0.85)
    assert adv["preparation_fraction"] == pytest.approx(0.85)
    assert adv["strong_landing_fraction"] == pytest.approx(0.92)
    assert "strong" in adv["advice"].lower() or "land" in adv["advice"].lower(), (
        f"advice did not trigger at catalog strong_landing_fraction 0.92: {adv!r}"
    )


def test_at_ap05_claude_launch_refuses_ultracode_and_uses_model_catalog():
    """AT-AP05 (L2): claude_headless/launch.py drops retired `ultracode` from EFFORT_LEVELS
    and validates models & efforts via model_catalog."""
    mc, _ = _import_catalogs()
    _ensure_paths(SCRIPTS)
    from claude_headless import launch

    assert "ultracode" not in launch.EFFORT_LEVELS
    assert tuple(launch.EFFORT_LEVELS) == tuple(mc.canonical_efforts())
    assert tuple(launch.MAX_MODEL_FAMILIES) == tuple(mc.claude_max_families())

    with pytest.raises(ValueError):
        launch._validated_effort("ultracode")
    for level in ("low", "medium", "high", "xhigh", "max"):
        assert launch._validated_effort(level) == level
    assert launch._validated_model("claude-opus-5-5") == "claude-opus-5-5"
    assert launch._validated_model("fable") == "fable"
    with pytest.raises(ValueError):
        launch._validated_model("openai/gpt-6.1-sol")


def test_at_ap05_gpt62_guard_and_background_seat_policy_and_neon_usage(tmp_path, monkeypatch, capsys):
    """AT-AP05: gpt62_launch_guard resolves agent_twin from agents.toml (WARNING_ONLY intact);
    background_seat_policy preserves live @f39b16ea/@a726678d policy (refuses standing/background/
    boom-finder on Neon, permits boom gatherers/answerers AND ANALYST.wallclock/ANALYST.tower);
    oc_usage_neon._call uses model_catalog.neon_transcript_models()."""
    mc, ac = _import_catalogs()
    _ensure_paths(SCRIPTS)
    import gpt62_launch_guard as g62
    import background_seat_policy as bsp
    import oc_usage_neon as oun

    # 1. gpt62_launch_guard resolves twin_agent from agents.toml (custom synthetic twin witness)
    assert g62.WARNING_ONLY is True
    raw_agents = AGENTS_TOML.read_text(encoding="utf-8")
    synth_toml = tmp_path / "agents_gpt62.toml"
    synth_toml.write_text(
        raw_agents
        + '\n[agents.custom-banned-62]\nmode = "subagent"\nbackend = "opencode"\ninstall_in_opencode = true\n'
        'model = "openai/gpt-6.2-sol"\neffort = "high"\npermission_profile = "worker"\n'
        'body_template = "quick_worker"\nstatus = "not_for_use"\nstatus_reason = "banned"\n'
        'twin_agent = "quick-sol61-high"\ndescription = "[NOT FOR USE] synth"\n',
        encoding="utf-8",
    )
    _redirect_agent_catalog(monkeypatch, ac, synth_toml)
    g62.check_launch("openai/gpt-6.2-sol#high", agent="custom-banned-62", allow_gpt62=False, environ={})
    out = capsys.readouterr().out
    assert "(agent quick-sol61-high)" in out, f"gpt62_launch_guard did not resolve twin_agent from catalog: {out!r}"

    # 2. background_seat_policy preserves live @f39b16ea / @a726678d policy ([ap:3GYGDH])
    for forbidden_kwargs in (
        {"agent": "quick-neon-xhigh", "standing_role": "inbox"},
        {"agent": "quick-neon-xhigh", "role": "boom finder"},
        {"agent": "quick-neon-xhigh", "row": "MGR_TOOL.inbox"},
        {"agent": "quick-neon-xhigh", "launcher": "oc_standing.watch"},
    ):
        with pytest.raises(ValueError, match="Neon is forbidden"):
            bsp.check_launch(**forbidden_kwargs)

    # Permitted on Neon per @f39b16ea / @a726678d ([ap:3GYGDH]):
    for allowed_kwargs in (
        {"agent": "quick-neon-xhigh", "row": "MGR_TOOL.boom"},
        {"agent": "quick-neon-xhigh", "launcher": "oc_view.research"},
        {"agent": "quick-neon-xhigh", "launcher": "oc_view.answer"},
        {"agent": "quick-neon-xhigh", "row": "ANALYST.wallclock"},
        {"agent": "quick-neon-xhigh", "row": "ANALYST.tower"},
        {"agent": "quick-neon-xhigh", "standing_role": "conductor"},
    ):
        bsp.check_launch(**allowed_kwargs)

    # 3. oc_usage_neon._call validates against model_catalog.neon_transcript_models()
    assert not hasattr(oun, "MODELS"), "oc_usage_neon.MODELS must be deleted"
    good_row = {
        "type": "PLANNER_RESPONSE",
        "source": "MODEL",
        "status": "DONE",
        "model": "gemini-4-neon-xhigh",
        "step_index": 1,
        "created_at": "2026-12-11T12:00:00Z",
        "input_tokens": 100,
        "cache_read_tokens": 0,
        "output_tokens": 10,
    }
    assert oun._call(good_row, "nat-1")["model"] == "gemini-4-neon-xhigh"
    bad_row = {**good_row, "model": "gemini-4-neon-bogus"}
    with pytest.raises(Exception):
        oun._call(bad_row, "nat-1")


def test_at_ap05_refine_display_pricing_does_not_govern_launch_or_allocator_eligibility(tmp_path, monkeypatch):
    """AT-AP05 (Preserved Policy #1): mutating models.json:refine.anthropic_display_pricing does NOT
    alter launch eligibility or allocator routing."""
    mc, _ = _import_catalogs()
    _ensure_paths(SCRIPTS)
    import oc_backend
    import oc_allocator
    import oc_allocator_compile

    before_backend = oc_backend.backend_for("quick-opus55-max")
    before_choice = oc_backend.claude_launch_choice("quick-opus55-max")
    before_alloc = oc_allocator.Agents().model("quick-opus55-max", "pricing-check")
    before_route = oc_allocator_compile.SeatCatalog().route("quick-opus55-max")

    data = json.loads(MODELS_JSON.read_text(encoding="utf-8"))
    mutated = copy.deepcopy(data)
    mutated["refine"]["anthropic_display_pricing"]["exact"]["claude-opus-5-5"] = [99999.0, 99999.0, 99999.0]
    p = tmp_path / "models_priced.json"
    p.write_text(json.dumps(mutated), encoding="utf-8")
    _redirect_model_catalog(monkeypatch, mc, p)

    assert oc_backend.backend_for("quick-opus55-max") == before_backend
    assert oc_backend.claude_launch_choice("quick-opus55-max") == before_choice
    assert oc_allocator.Agents().model("quick-opus55-max", "pricing-check") == before_alloc
    assert oc_allocator_compile.SeatCatalog().route("quick-opus55-max") == before_route
