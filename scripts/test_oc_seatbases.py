#!/usr/bin/env python3
"""Seat-base size view checks (oc_seatbases): pure, no server, no registry writes, no Workflowy.
Run: python -B -m unittest discover -s scripts -p test_oc_seatbases.py -v
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_seatbases as SB

REG = {
    "packages": {
        "p1": {"bytes": 409600, "est_tokens": 102400, "sections": [{}, {}, {}],
               "warm": {"opus55|anthropic/claude-opus-5-5": {"prefix_tokens": 137000, "hits": 5, "misses": 1,
                                                              "last_warm": {"cost": 0.8512}}}},
        "p2": {"bytes": 204800, "est_tokens": 51200, "sections": [{}],
               "warm": {"ds41-flash|openrouter/deepseek/deepseek-v4.1-flash": {"prefix_tokens": 70000}}},
        "p3": {"bytes": 1000, "est_tokens": 250, "sections": [], "warm": {}},
    },
    "seat_bases": {
        "sb-lead": {"id": "sb-lead", "role": "lead", "label": "pass 1", "program": "[ap:032L7I]", "agent": "opus55",
                    "model": "anthropic/claude-opus-5-5", "package": "p1", "created_at": "2026-09-26 04:30:00",
                    "lease": {"active": True}},
        "sb-help": {"id": "sb-help", "role": "helper", "label": "pass 1-helpers", "program": "[ap:032l7i]",
                    "agent": "ds41-flash", "model": "openrouter/deepseek/deepseek-v4.1-flash", "package": "p2",
                    "helper_of_base": "sb-lead", "created_at": "2026-09-26 04:40:00"},
        "sb-other": {"id": "sb-other", "program": "[ap:P9AXOT]", "agent": "opus55", "model": "anthropic/claude-opus-5-5",
                     "package": "p3", "created_at": "2026-09-25 11:47:56", "rebuilds": [{}]},
    },
}


class SeatBaseView(unittest.TestCase):
    def test_rows_filter_by_program_case_insensitively(self):
        rs = SB.rows("[ap:032L7I]", reg=REG)
        self.assertEqual([r["id"] for r in rs], ["sb-lead", "sb-help"])
        self.assertEqual(len(SB.rows(None, reg=REG)), 3)

    def test_sizes_come_from_the_package_and_its_warm_entry(self):
        lead, helper = SB.rows("[ap:032L7I]", reg=REG)
        self.assertEqual((lead["bytes"], lead["est_tokens"], lead["prefix_tokens"], lead["sections"]), (409600, 102400, 137000, 3))
        self.assertEqual((lead["hits"], lead["misses"], lead["warm_cost"], lead["lease"]), (5, 1, 0.8512, True))
        self.assertEqual((helper["role"], helper["lead_base"], helper["prefix_tokens"]), ("helper", "sb-lead", 70000))

    def test_unwarmed_base_shows_unknown_prefix(self):
        (other,) = SB.rows("[ap:P9AXOT]", reg=REG)
        self.assertIsNone(other["prefix_tokens"])
        self.assertIn("| ? |", SB.table([other])[2])

    def test_table_and_summary(self):
        rs = SB.rows("[ap:032L7I]", reg=REG)
        t = SB.table(rs)
        self.assertEqual(len(t), 2 + len(rs) + 2)              # header, rule, one row each, blank, legend
        self.assertIn("400.0 KB · 3 sections", t[2])
        self.assertIn("137,000", t[2])
        self.assertIn("$0.85", t[2])
        self.assertIn("helper of sb-lead", t[3])
        self.assertEqual(SB.summary(rs), "🪑 Seat bases · 2 (1 lead · 1 helper) · largest warm prefix 137,000 tokens")
        self.assertEqual(SB.table([]), [])

    def test_missing_or_broken_registry_is_empty_not_an_error(self):
        with tempfile.TemporaryDirectory() as d:
            bad = Path(d) / "registry.json"
            self.assertIsNone(SB.load(bad))
            bad.write_text("{ half-written", encoding="utf-8")
            self.assertIsNone(SB.load(bad))
        self.assertEqual(SB.rows(None, reg={}), [])

    def test_breakdown_shares_the_measured_prefix_by_bytes(self):
        reg = {"packages": {"p": {"bytes": 300_000, "sections": [
                    {"kind": "symbol", "handle": "big_fn", "bytes": 200_000},
                    {"kind": "ap", "handle": "[ap:X]", "bytes": 60_000},
                    {"kind": "render", "handle": 'lightning_rod.render_symbols {"root_handles": ["r"], "symbols": ["a", "b", "c"]}', "bytes": 40_000}],
                    "warm": {"opus55|m": {"prefix_tokens": 126_000}}}},
               "seat_bases": {"sb": {"id": "sb", "program": "[ap:P]", "agent": "opus55", "model": "m", "package": "p"}}}
        (r,) = SB.rows("[ap:P]", reg=reg)
        tpb, how = SB.tokens_per_byte(r)                        # (126,000 - 26,000) / 300,000
        self.assertAlmostEqual(tpb, 1 / 3)
        self.assertIn("measured prefix 126,000", how)
        b = SB.breakdown(r)
        self.assertIn("symbol 195.3 KB (67%)", b[0])
        self.assertIn("| 1 | symbol | `big_fn` | 195.3 KB | ≈66.7K | 66.7% |", b)
        self.assertIn("`lightning_rod.render_symbols (3 symbols)`", b[6])
        top1 = SB.breakdown(r, top=1)
        self.assertIn("| … | | 2 more resources | 97.7 KB | ≈33.3K | 33.3% |", top1)

    def test_breakdown_of_an_unwarmed_base_uses_the_ratio(self):
        r = {"id": "sb", "label": "", "bytes": 2800, "prefix_tokens": None,
             "section_list": [{"kind": "ap", "handle": "[ap:X]", "bytes": 2800}]}
        tpb, how = SB.tokens_per_byte(r)
        self.assertAlmostEqual(tpb, 1 / SB.BYTES_PER_TOKEN)
        self.assertIn("not warmed yet", how)
        self.assertIn("≈1.0K", SB.breakdown(r)[4])


if __name__ == "__main__":
    unittest.main()
