"""test_context_profiles.py — the context_status profile table (plugins/context-status.ts, Manager-Session-150).

Every model declared in config/agents.toml gets its own exact-ids non-fallback row; Conductors target 70% (90% on
Grok and Neon), primary/worker pairs retain 60% / 65% (GPT 65% / 70%, Grok 90% / 90% in its 500K window, Neon 90% /
95% in its 500,000 supported window, both advisory); no row carries a token price line; Opus 5 and Opus 5.5 are told apart;
strict G7 lookup (`oc_claude.load_strict_context_profile` / `evaluate_context_guard`) resolves Neon and Sonnet 5.5
without regex or fallback.
"""
from __future__ import annotations

import subprocess
import inspect
import json
import re
import sys
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import oc_claude  # noqa: E402
import oc_common  # noqa: E402
from oc_common import context_profile, context_profiles, context_role, profile_target  # noqa: E402

AGENTS_TOML = HERE.parent / "config" / "agents.toml"


def cast_model_ids() -> set[str]:
    """Return every canonical model id declared in config/agents.toml (with any #variant stripped)."""
    data = tomllib.loads(AGENTS_TOML.read_text(encoding="utf-8"))
    agents = data.get("agents") or {}
    return {
        str(entry["model"]).split("#", 1)[0].strip()
        for entry in agents.values()
        if isinstance(entry, dict) and isinstance(entry.get("model"), str) and entry["model"].strip()
    }


def _model_lookup_forms(canonical_model: str) -> tuple[str, ...]:
    """Canonical full id, post-first-slash modelID, and bare slug (deduplicated in order)."""
    forms = [canonical_model]
    if "/" in canonical_model:
        after_provider = canonical_model.split("/", 1)[1]
        if after_provider not in forms:
            forms.append(after_provider)
        bare = canonical_model.rsplit("/", 1)[-1]
        if bare not in forms:
            forms.append(bare)
    return tuple(forms)


class ContextProfiles(unittest.TestCase):
    def test_mocked_plugin_behavior(self):
        """Execute the actual TypeScript plugin with Node's built-in type stripping and test runner."""
        result = subprocess.run(
            ["node", "--test", str(HERE / "test_context_status.mjs")],
            cwd=HERE.parent, capture_output=True, text=True, encoding="utf-8", timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_block_parses_and_ends_with_the_fallback(self):
        rows = context_profiles()
        self.assertGreater(len(rows), 5)
        self.assertTrue(rows[-1].get("fallback"))
        self.assertEqual(sum(1 for r in rows if r.get("fallback")), 1)
        for r in rows:
            if r.get("handoff_tokens") or r.get("land_by_tokens"):
                self.assertTrue(0 < r["handoff_tokens"] < r["land_by_tokens"], r["name"])
            else:
                self.assertTrue(0 < r["handoff"] <= 1 and 0 < r["land_by"] <= 1, r["name"])

    def test_every_cast_model_has_its_own_row(self):
        models = cast_model_ids()
        self.assertTrue(models, "config/agents.toml must declare CAST models")
        rows = context_profiles()
        seen_ids: dict[str, str] = {}
        for row in rows:
            if row.get("fallback"):
                continue
            for item in row.get("ids") or ():
                key = str(item).strip().casefold()
                self.assertNotIn(
                    key,
                    seen_ids,
                    f"duplicate exact id {item!r} in {row['name']!r} and {seen_ids.get(key)!r}",
                )
                seen_ids[key] = row["name"]

        for canonical in sorted(models):
            for mid in _model_lookup_forms(canonical):
                with self.subTest(canonical=canonical, model=mid):
                    self.assertIn(
                        mid.casefold(),
                        seen_ids,
                        f"{mid} (from {canonical}) must match an explicit exact id, not only regex",
                    )
                    prof = context_profile(mid)
                    self.assertFalse(prof.get("fallback"), f"{mid} falls into the fallback row")
                    strict = oc_claude.load_strict_context_profile(mid)
                    self.assertIsNotNone(strict, f"{mid} returned None from load_strict_context_profile")
                    self.assertFalse(strict.get("fallback"), f"{mid} matched fallback in load_strict_context_profile")

    def test_strict_g7_resolves_neon_and_sonnet_without_fallback(self):
        for neon_id in ("gemini-4-neon", "antigravity/gemini-4-neon"):
            prof = oc_claude.load_strict_context_profile(neon_id)
            self.assertIsNotNone(prof, neon_id)
            self.assertFalse(prof.get("fallback"), neon_id)
            self.assertEqual(prof["window"], 500000)
            self.assertIn("refuse", prof)
            self.assertIsNone(prof["refuse"])
            for text in ("498,303", "544,628", "not the window"):
                self.assertIn(text, prof["note"])
            self.assertEqual((prof["conductor"], prof["handoff"], prof["land_by"]), (0.9, 0.9, 0.95))

        for sonnet_id in (
            "claude-sonnet-5-5",
            "claude-sonnet-5.5",
            "anthropic/claude-sonnet-5-5",
            "anthropic/claude-sonnet-5.5",
        ):
            prof = oc_claude.load_strict_context_profile(sonnet_id)
            self.assertIsNotNone(prof, sonnet_id)
            self.assertFalse(prof.get("fallback"), sonnet_id)
            self.assertEqual((prof["conductor"], prof["handoff"], prof["land_by"]), (0.7, 0.6, 0.65))

        neon_warn = oc_claude.evaluate_context_guard(
            {
                "model": "antigravity/gemini-4-neon",
                "role": "worker",
                "context_tokens": 455_000,
                "context_window": 1_048_576,
                "context_at": 1797354000.0,
                "context_target": None,
            }
        )
        self.assertEqual(neon_warn["state"], "warn")
        self.assertEqual(neon_warn["effective_window"], 500000)
        self.assertEqual((neon_warn["handoff"], neon_warn["land_by"]), (0.9, 0.95))

        neon_refuse = oc_claude.evaluate_context_guard(
            {
                "model": "antigravity/gemini-4-neon",
                "role": "worker",
                "context_tokens": 475_000,
                "context_window": 1_048_576,
                "context_at": 1797354000.0,
                "context_target": None,
            }
        )
        self.assertEqual(neon_refuse["state"], "warn")
        self.assertEqual(neon_refuse["effective_window"], 500000)
        self.assertEqual(neon_refuse["crossed_line"], 0.95)
        self.assertIsNone(neon_refuse["refusal_line"])
        self.assertEqual(neon_refuse["reason"], "land_by_crossed")

        neon_conductor_refuse = oc_claude.evaluate_context_guard(
            {
                "model": "antigravity/gemini-4-neon",
                "role": "conductor",
                "context_tokens": 455_000,
                "context_window": 1_048_576,
                "context_at": 1797354000.0,
                "context_target": None,
            }
        )
        self.assertEqual(neon_conductor_refuse["state"], "warn")
        self.assertEqual(neon_conductor_refuse["effective_window"], 500000)
        self.assertEqual(neon_conductor_refuse["crossed_line"], 0.9)
        self.assertIsNone(neon_conductor_refuse["refusal_line"])

        sonnet_warn = oc_claude.evaluate_context_guard(
            {
                "model": "anthropic/claude-sonnet-5-5",
                "role": "worker",
                "context_tokens": 620_000,
                "context_window": 1_000_000,
                "context_at": 1797354000.0,
                "context_target": None,
            }
        )
        self.assertEqual(sonnet_warn["state"], "warn")

        sonnet_refuse = oc_claude.evaluate_context_guard(
            {
                "model": "anthropic/claude-sonnet-5-5",
                "role": "worker",
                "context_tokens": 660_000,
                "context_window": 1_000_000,
                "context_at": 1797354000.0,
                "context_target": None,
            }
        )
        self.assertEqual(sonnet_refuse["state"], "refuse")

    def test_each_model_uses_its_advisory_target_pair(self):
        for r in context_profiles():
            with self.subTest(row=r["name"]):
                for key in ("price_line", "handoff_tokens", "land_by_tokens"):
                    self.assertNotIn(key, r, "no model-specific token line: targets are shares of the real window")
                if r["match"] == "grok-4":
                    self.assertEqual((r["handoff"], r["land_by"], r["window"]), (0.9, 0.9, 500000))
                elif r["match"] == "gemini-4-neon":
                    self.assertEqual((r["handoff"], r["land_by"], r["window"]), (0.9, 0.95, 500000))
                elif r["match"].startswith("gpt-"):
                    self.assertEqual((r["handoff"], r["land_by"]), (0.65, 0.70))
                else:
                    self.assertEqual((r["handoff"], r["land_by"]), (0.60, 0.65))
                self.assertEqual(r["conductor"], max(0.70, r["handoff"]))
                self.assertEqual(profile_target(r, 1_000_000, role="conductor"), r["conductor"])

    def test_optional_conductor_field_defaults_without_changing_other_roles(self):
        for handoff in (0.60, 0.65, 0.90):
            prof = {"handoff": handoff, "land_by": 0.65}
            self.assertEqual(profile_target(prof, 1_000_000, role="conductor"), max(0.70, handoff))
            self.assertEqual(profile_target(prof, 1_000_000, role="primary"), handoff)
            self.assertEqual(profile_target(prof, 1_000_000, role="worker"), 0.65)
        self.assertEqual(profile_target({"handoff_tokens": 800000}, 1_000_000, role="conductor"), 0.8)
        self.assertEqual(profile_target({"conductor": 0.75}, 1_000_000, role="conductor"), 0.75)

    def test_context_role_uses_native_and_opencode_identity_not_titles(self):
        for session, expected in [
            ({"role": "conductor"}, "conductor"), ({"role": "Manager"}, "primary"),
            ({"role": "worker"}, "worker"), ({"role": "helper"}, "worker"), ({"role": "base"}, "worker"),
            ({"metadata": {"kind": "conductor"}}, "conductor"), ({"agent": "conductor"}, "conductor"),
            ({"agent": "manager"}, "primary"), ({"title": "[ap:PROG]-001 Conductor"}, "primary"),
            ({"agent": "conductor", "metadata": {"kind": "seat"}}, "worker"),
            ({"agent": "conductor", "parentID": "ses_parent"}, "worker"),
        ]:
            self.assertEqual(context_role(session), expected)

    def test_gpt_uses_the_real_window(self):
        for mid in ("gpt-6-astra", "gpt-6.1-sol", "openai/gpt-6.1-sol", "gpt-6.1-sol-fast", "gpt-6-luna"):
            p = context_profile(mid)
            self.assertFalse(p.get("fallback"), mid)
            self.assertNotIn("window", p, "the plan's 872K is a config limit, never a number in the table")
            self.assertNotIn("note", p)
            self.assertAlmostEqual(profile_target(p, 872000, worker=False), 0.65)
            self.assertAlmostEqual(profile_target(p, 872000, worker=True), 0.70)
        self.assertAlmostEqual(profile_target(context_profile("claude-opus-5-5"), 872000), 0.65)
        self.assertAlmostEqual(profile_target(context_profile("claude-opus-5-5"), 1_000_000, worker=False), 0.60)

    def test_opus_versions_are_told_apart(self):
        for mid in ("claude-opus-5-6", "claude-opus-5.6", "anthropic/claude-opus-5-6",
                    "anthropic/claude-opus-5.6", "openrouter/anthropic/claude-opus-5.6"):
            self.assertEqual(context_profile(mid)["name"], "Claude Opus 5.6")
        opus5 = next(p for p in context_profiles() if p["name"] == "Claude Opus 5")
        for mid in ("claude-opus-5-6", "claude-opus-5.6", "claude-opus-5-5", "claude-opus-5.5"):
            self.assertIsNone(re.search(opus5["match"], mid))
        self.assertEqual(context_profile("claude-opus-5-5")["name"], "Claude Opus 5.5")
        self.assertEqual(context_profile("anthropic/claude-opus-5.5")["name"], "Claude Opus 5.5")
        self.assertEqual(context_profile("claude-opus-5")["name"], "Claude Opus 5")

    def test_unknown_model_gets_the_fallback(self):
        self.assertTrue(context_profile("some-new-model-9").get("fallback"))

def _row(*, model="antigravity/gemini-4-neon", role="worker", used=400000,
         window=1048576, target=None, engine="antigravity"):
    return {
        "model": model, "role": role, "engine": engine,
        "context_tokens": used, "context_window": window,
        "context_at": 1797354000.0, "context_target": target,
    }


def test_only_the_null_refuse_row_changes_refusal_authority():
    for row in context_profiles():
        assert "refuse" in row
        if row["name"] == "Gemini 4 Neon":
            assert row["refuse"] is None
        else:
            assert not isinstance(row["refuse"], bool)
            assert 0 < row["refuse"] <= 1
            assert row["refuse"] == row["land_by"]


def test_catalog_and_native_projection_load_without_a_second_context_authority():
    import agent_catalog
    import model_catalog

    models = model_catalog.antigravity_models()
    assert models["gemini-4-neon"]["label"]
    assert set(models["gemini-4-neon"]) == {
        "label", "family", "efforts", "transcript_model_format",
        "include_bare_transcript_model", "quota_note",
    }
    projection = agent_catalog.native_quick_workers_projection()
    assert projection
    for row in projection.values():
        assert set(row) == {
            "backend", "model", "effort", "family", "launch", "quota_note",
        }


@pytest.mark.parametrize("role,used,target,crossed,land_by", [
    ("worker", 475000, None, 0.95, 0.95),
    ("conductor", 455000, None, 0.9, 0.95),
    ("conductor", 475000, None, 0.95, 0.95),
    ("worker", 500000, None, 0.95, 0.95),
    ("conductor", 500000, None, 0.95, 0.95),
    ("worker", 350000, 0.6, 0.6, 0.6),
    ("conductor", 425000, 0.8, 0.8, 0.95),
    ("manager", 475000, 0.99, 0.95, 0.95),
])
def test_null_refuse_is_advice_for_every_role(role, used, target, crossed, land_by):
    reading = oc_claude.evaluate_context_guard(_row(role=role, used=used, target=target))
    assert reading["state"] == "warn"
    assert reading["effective_window"] == 500000
    assert reading["refuse"] is None and reading["refusal_line"] is None
    assert reading["crossed_line"] == crossed
    assert reading["land_by"] == land_by
    assert reading["reason"] == ("land_by_crossed" if crossed == land_by else "handoff_line_crossed")


@pytest.mark.parametrize("role,used,target,state,line", [
    ("conductor", 660000, None, "ok", None),
    ("conductor", 700000, None, "refuse", 0.7),
    ("worker", 660000, None, "refuse", 0.65),
    ("worker", 550000, 0.5, "refuse", 0.5),
    ("manager", 660000, 0.6, "refuse", 0.65),
    ("manager", 720000, 0.75, "ok", None),
])
def test_numeric_refuse_preserves_sonnet_role_composition(role, used, target, state, line):
    reading = oc_claude.evaluate_context_guard(_row(
        model="anthropic/claude-sonnet-5-5", engine="claude",
        role=role, used=used, window=1000000, target=target))
    assert reading["state"] == state
    assert reading["crossed_line"] == line
    assert reading["refuse"] == 0.65


@pytest.mark.parametrize("value", [True, False, 0, -0.1, 1.01, "0.9"])
def test_invalid_refuse_is_rejected_by_all_three_loaders(tmp_path, monkeypatch, value):
    data = json.loads(oc_claude.CONTEXT_PROFILES_PATH.read_text(encoding="utf-8"))
    data["profiles"][0]["refuse"] = value
    source = tmp_path / "context_profiles.json"
    source.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(oc_common, "CONTEXT_PROFILE_FILE", source)
    with pytest.raises((RuntimeError, ValueError), match="refuse"):
        context_profiles()
    with pytest.raises(ValueError, match="refuse"):
        oc_claude.load_strict_context_profile(data["profiles"][0]["ids"][0], profiles_path=source)

    # Execute the actual TypeScript loader under a real, private bound source root.
    import shutil
    root = tmp_path / "bound"
    (root / "plugins").mkdir(parents=True)
    (root / "config").mkdir()
    for name in ("companion-schema.ts", "source-context.ts"):
        shutil.copyfile(HERE.parent / "plugins" / name, root / "plugins" / name)
    shutil.copyfile(source, root / "config" / "context_profiles.json")
    (root / ".published-source.json").write_text(json.dumps({
        "schema": 1, "repository": "opencode-companion", "remote": "origin",
        "branch": "main", "commit": "a" * 40, "tree": "b" * 40,
        "root": str(root), "checkout": str(HERE.parent), "mode": "checkout_local",
    }), encoding="utf-8")
    probe = root / "probe.mjs"
    probe.write_text(
        'import { loadContextProfiles } from "./plugins/companion-schema.ts";\n'
        'try { loadContextProfiles(); process.exitCode = 2; }\n'
        'catch (error) { if (!error.message.includes("refuse")) throw error; }\n',
        encoding="utf-8")
    result = subprocess.run(["node", str(probe)], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("omit", [False, True])
def test_null_or_absent_refuse_never_inherits_land_by(tmp_path, omit):
    profile = {"name": "Synthetic policy", "ids": ["synthetic"], "window": 1000,
               "conductor": 0.7, "handoff": 0.6, "land_by": 0.8}
    if not omit:
        profile["refuse"] = None
    source = tmp_path / "profiles.json"
    source.write_text(json.dumps({"schema": "context-profiles/1", "profiles": [profile]}))
    for role in ("conductor", *oc_claude._WORKER_ROLES, "manager", "manager_sub",
                 "standing", "primary", "inbox", "desk", "allocator"):
        reading = oc_claude.evaluate_context_guard(
            _row(model="synthetic", role=role, used=1000, window=1000, target=0.5),
            profiles_path=source)
        assert reading["state"] == "warn"
        assert reading["refuse"] is None and reading["refusal_line"] is None


@pytest.mark.parametrize("row", [
    {}, _row(used=None), _row(model="unknown"),
    {"engine": "opencode"}, {"engine": "opencode", "live_context": {"state": "not_known"}},
])
def test_every_reading_has_policy_provenance_and_refusal_keys(row):
    reading = oc_claude.evaluate_context_guard(row)
    assert reading["state"] == "not_known"
    for key in ("refuse", "refusal_line", "profile_window", "profile_name"):
        assert key in reading
    assert reading["refusal_line"] is None


def test_one_formatter_lookup_preserves_raw_profile_window_below_the_min():
    with patch.object(oc_claude, "load_strict_context_profile",
                      wraps=oc_claude.load_strict_context_profile) as lookup:
        result = oc_claude.format_context_status(_row(window=400000, used=100000))
    assert lookup.call_count == 1
    assert "load_strict_context_profile(" not in inspect.getsource(oc_claude.format_context_status)
    assert result["profile_window"] == 500000
    assert result["profile_name"] == "Gemini 4 Neon"
    assert result["effective_window"] == 400000
    assert result["supported_window"] == 500000
    assert result["recorded_window"] == 400000
    assert result["source"] == "Gemini 4 Neon"
    assert "supported window 500,000 (Gemini 4 Neon)" in result["text"]


def test_formatter_labels_distinct_sizes_without_claiming_a_true_window():
    result = oc_claude.format_context_status(_row())
    assert result["recorded_window"] == 1048576
    assert result["effective_window"] == result["supported_window"] == 500000
    assert "supported window 500,000" in result["text"]
    assert "recorded engine size 1,048,576" in result["text"]
    assert "true window" not in result["text"]
    equal = oc_claude.format_context_status(_row(window=500000))
    assert equal["text"].count("500,000") == 1
    assert "recorded engine size" not in equal["text"]
    unknown = oc_claude.format_context_status(_row(used=None))
    assert unknown["text"].startswith("context: not known (")
    assert "500,000" not in unknown["text"]


def test_opencode_formatter_keeps_the_live_denominator_not_the_profile_window():
    row = _row(engine="opencode")
    row["live_context"] = {
        "state": "measured", "tokens": 400000, "window": 1048576,
        "model": row["model"], "measured_at": 1797354000.0,
        "window_source": "limit.context",
    }
    result = oc_claude.format_context_status(row)
    assert result["profile_window"] == 500000
    assert result["effective_window"] == result["supported_window"] == 1048576
    assert result["recorded_window"] == 1048576
    assert result["source"] != "Gemini 4 Neon"


@pytest.mark.parametrize("engine,model,used,guard_state,line", [
    ("antigravity", "antigravity/gemini-4-neon", 455000, "warn", 0.9),
    ("antigravity", "antigravity/gemini-4-neon", 475000, "warn", 0.95),
    ("claude", "anthropic/claude-sonnet-5-5", 700000, "refuse", 0.7),
    ("claude", "anthropic/claude-sonnet-5-5", 100000, "ok", None),
])
def test_model_visible_json_keeps_measurement_state_and_adds_guard_advice(
        tmp_path, engine, model, used, guard_state, line):
    import hashlib
    import _test_u3_host_fixture
    import claude_context_mcp as adapter
    import agy_context_mcp
    from engine.room import Room
    from test_u23_c1a_host_and_mcp import _seed_row

    store = _test_u3_host_fixture.open_union_engine_store(tmp_path / "engine.sqlite3")
    try:
        token = "private-context-policy-test-binding"
        recorded = 1048576 if engine == "antigravity" else 1000000
        sid = _seed_row(store, tmp_path, engine=engine, model=model, role="conductor",
                        context_tokens=used, context_window=recorded, context_at=123.5,
                        context_target=None, binding_sha256=hashlib.sha256(token.encode()).hexdigest())
        prefix = "AGY" if engine == "antigravity" else "CC"
        env = adapter.context_binding_from_env({
            f"{prefix}_CONTEXT_EXECUTION_ID": sid,
            f"{prefix}_CONTEXT_GENERATION": "1", f"{prefix}_CONTEXT_BINDING": token,
        }, engine=engine)
        handle = agy_context_mcp.handle if engine == "antigravity" else adapter.handle_message
        report = handle({
            "id": "context", "method": "tools/call",
            "params": {"name": "context_status", "arguments": {}},
        }, env, room=Room(store))["result"]["structuredContent"]
        assert report["state"] == "ok"
        assert report["context_window"] == report["recorded_engine_size"] == recorded
        assert report["context_target"] is None
        assert report["guard_state"] == guard_state
        assert report["crossed_line"] == line
        if engine == "antigravity":
            assert report["supported_window"] == 500000
            assert report["supported_window_source"] == "Gemini 4 Neon"
            assert report["refusal_line"] is None and report["refuse"] is None
            assert report["handoff"] == 0.9 and report["land_by"] == 0.95
            assert "advice, not a refusal" in report["text"]
            assert "past its refusal" not in report["text"]
            if line == 0.95:
                assert "strong-landing line" in report["text"]
        elif guard_state == "refuse":
            assert "refusal line (70%)" in report["text"]
            assert "advice, not a refusal" not in report["text"]
    finally:
        store.close()


if __name__ == "__main__":
    unittest.main()
