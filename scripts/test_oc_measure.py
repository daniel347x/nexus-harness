"""Measuring-script checks (oc_measure): pure functions only — no server, no daemon, no registry writes.

    python -m unittest discover -s scripts -p test_oc_measure.py -v
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_measure as M  # noqa: E402


RECON_NOTE = """## Dispatch
```yaml
role: RECON
inputs: [a, b]
```

## Report
prose

## Manifest
```text
ap [ap:S9Y9AA]
symbol reconcile_tree
```

## Notes
```text
not this one
```
"""


class ManifestText(unittest.TestCase):
    def test_takes_the_block_under_the_manifest_heading_not_the_dispatch(self):
        self.assertEqual(M.manifest_text(RECON_NOTE).strip(), "ap [ap:S9Y9AA]\nsymbol reconcile_tree")

    def test_heading_without_fence_takes_the_section(self):
        note = "## Manifest\nap [ap:X]\nsymbol f\n\n## After\nnope\n"
        self.assertEqual(M.manifest_text(note).strip(), "ap [ap:X]\nsymbol f")

    def test_no_heading_takes_first_fence_then_whole_note(self):
        self.assertEqual(M.manifest_text("x\n```\nap [ap:Y]\n```\n").strip(), "ap [ap:Y]")
        self.assertEqual(M.manifest_text("ap [ap:Z]\n").strip(), "ap [ap:Z]")


def _reg(points: list[tuple[str, int, int]]) -> dict:
    """A minimal registry: one lead base per (agent, bytes, prefix_tokens)."""
    reg: dict = {"packages": {}, "seat_bases": {}}
    for i, (agent, b, p) in enumerate(points):
        reg["packages"][f"p{i}"] = {"bytes": b, "sections": [], "warm": {f"{agent}|m": {"prefix_tokens": p}}}
        reg["seat_bases"][f"sb{i}"] = {"id": f"sb{i}", "agent": agent, "model": "m", "package": f"p{i}",
                                       "created_at": f"2026-09-26T0{i}"}
    return reg


class Calibration(unittest.TestCase):
    def test_byte_weighted_fit_over_the_agents_warmed_bases(self):
        reg = _reg([("opus55", 280_000, 126_000), ("opus55", 560_000, 226_000), ("ds41-flash", 460_000, 126_000)])
        bpt, how = M.bytes_per_token("opus55", reg)
        self.assertAlmostEqual(bpt, 840_000 / (100_000 + 200_000))
        self.assertIn("2 warmed opus55", how)

    def test_small_or_missing_prefixes_are_not_points_and_defaults_apply(self):
        reg = _reg([("ds41-flash", 700_000, 17_536)])          # a helper base's partial number: below the minimum
        bpt, how = M.bytes_per_token("ds41-flash", reg)
        self.assertEqual(bpt, 4.6)
        self.assertIn("default", how)
        self.assertEqual(M.bytes_per_token("qwen3-max", {})[0], 3.3)
        self.assertEqual(M.bytes_per_token("mystery", {})[0], 3.0)


class SymbolMap(unittest.TestCase):
    ITEMS = [("ap", "[ap:S]", ""),
             ("render", 'lightning_rod render_symbols ' + json.dumps({"root_handles": ["7834ca3d"],
                                                                      "symbols": ["a", {"symbol": "b"}]}), ""),
             ("symbol", "a", "")]

    def test_roots_and_names_come_from_the_render_symbols_line(self):
        self.assertEqual(M.map_roots(self.ITEMS), ["7834ca3d"])
        self.assertEqual(M.mapped_symbols(self.ITEMS), {"a", "b"})
        self.assertEqual(M.map_roots([("symbol", "a", "")]), [])

    def test_label_counts_symbols(self):
        self.assertEqual(M.label(*self.ITEMS[1][:2]), "lightning_rod.render_symbols (2 symbols)")


class Costs(unittest.TestCase):
    def test_cost_line_uses_the_agents_rates(self):
        line = M.cost_line(100_000, "opus55")
        self.assertIn("$0.020", line)       # 100K × $0.20/M per turn
        w = M.RATES["opus55"][1]
        self.assertIn(f"${100_000 * w / 1e6:.2f}", line)   # warm-up at the proxy TTL's write rate ($5/M at 5m, $8/M at 1h)
        self.assertIn(w, (5.0, 8.0))
        self.assertIn("no rate table", M.cost_line(1, "mystery"))


class Framing(unittest.TestCase):
    def test_body_bytes_matches_compose_normalization(self):
        self.assertEqual(M.body_bytes("\n\nab\r\ncd\n\n"), len("ab\ncd"))


if __name__ == "__main__":
    unittest.main()
