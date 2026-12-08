"""Trenches preset — 5-minute volume floor lowered $1,000 -> $300
(James, 2026-12-08: "lower it to $300", after being told the preset
already enforced a $1,000 floor).

The floor is a change to TRENCHES_RULES' own explicit buy_filter
dict — the shared BUY_FILTER_DEFAULT ($1,000) is untouched, so
Clyde/Scanner/Gnat keep $5,000, Rex keeps the $1,000 default, and
Middy keeps its turnover ratio. All six filter keys must be stated
on the Trenches dict: validate_ruleset() fills any MISSING key
from the default, so omitting min_volume_5m_usd would silently
reintroduce the $1,000 floor.

Note: this lowers the floor — more coins qualify, it does not add
a gate. Existing Trenches bots keep the $1,000 floor in their
stored rules_json until deleted and recreated.
"""

import copy
import unittest

from tradingbot.rules import (clyde_ruleset, gnat_ruleset, middy_ruleset,
                              rex_ruleset, scanner_ruleset, summarize_rules,
                              trenches_ruleset, validate_ruleset)
from tradingbot.scanner import BUY_FILTER_DEFAULT, passes_buy_filter


def _entry(volume_m5=5000, buys=40, sells=10):
    return {"mint": "MINTA", "symbol": "MINTA", "name": "MINTA",
            "price_usd": 0.01, "change_5m_pct": 6.0,
            "change_1h_pct": 25.0, "change_6h_pct": None,
            "change_24h_pct": None, "liquidity_usd": 1000,
            "market_cap_usd": None,
            "dex_id": "pumpfun", "pair_address": "pairMINTA",
            "pair_created_at": 0,
            "volume_m5_usd": volume_m5, "volume_h1_usd": 12000,
            "txns_m5_buys": buys, "txns_m5_sells": sells}


class TestTrenchesVolume300(unittest.TestCase):
    def test_trenches_floor_is_300_other_keys_unchanged(self):
        bf = trenches_ruleset()["buy_filter"]
        self.assertEqual(bf["min_volume_5m_usd"], 300.0)
        # The other five keys are exactly the shared default today.
        self.assertEqual(bf["require_buy_dominance"], True)
        self.assertEqual(bf["min_signal_pct"], 5.0)
        self.assertEqual(bf["min_market_cap_usd"], 0.0)
        self.assertEqual(bf["max_market_cap_usd"], 0.0)
        self.assertEqual(bf["min_turnover_ratio"], 0.0)
        self.assertEqual(set(bf), set(BUY_FILTER_DEFAULT))

    def test_other_presets_floors_unchanged(self):
        # Shared default untouched — Rex inherits it.
        self.assertEqual(BUY_FILTER_DEFAULT["min_volume_5m_usd"], 1000.0)
        self.assertEqual(
            clyde_ruleset()["buy_filter"]["min_volume_5m_usd"], 5000.0)
        self.assertEqual(
            scanner_ruleset()["buy_filter"]["min_volume_5m_usd"], 5000.0)
        self.assertEqual(
            gnat_ruleset()["buy_filter"]["min_volume_5m_usd"], 5000.0)
        self.assertEqual(
            rex_ruleset()["buy_filter"]["min_volume_5m_usd"], 1000.0)
        middy_bf = middy_ruleset()["buy_filter"]
        self.assertEqual(middy_bf["min_volume_5m_usd"], 0.0)
        self.assertEqual(middy_bf["min_turnover_ratio"], 0.01)

    def test_validator_round_trip_keeps_300(self):
        cleaned, err = validate_ruleset(trenches_ruleset())
        self.assertIsNone(err)
        self.assertEqual(
            cleaned["buy_filter"]["min_volume_5m_usd"], 300.0)
        # A stored bot copy (what creation deep-copies into
        # rules_json) validates back to $300 too — the $1,000
        # default must not silently reappear.
        stored = copy.deepcopy(trenches_ruleset())
        cleaned, err = validate_ruleset(stored)
        self.assertIsNone(err)
        self.assertEqual(
            cleaned["buy_filter"]["min_volume_5m_usd"], 300.0)

    def test_skip_reason_names_300_minimum(self):
        bf = trenches_ruleset()["buy_filter"]
        ok, why = passes_buy_filter(_entry(volume_m5=250), bf, 6.0)
        self.assertFalse(ok)
        self.assertIn("$300", why)
        self.assertIn("$250", why)
        # Just under the floor still fails; exactly at it passes
        # the volume check (buys beat sells, signal 6% >= 5%).
        ok, _why = passes_buy_filter(_entry(volume_m5=299), bf, 6.0)
        self.assertFalse(ok)
        ok, why = passes_buy_filter(_entry(volume_m5=300), bf, 6.0)
        self.assertTrue(ok, why)
        # A coin in the newly-qualifying $300-$999 band passes.
        ok, why = passes_buy_filter(_entry(volume_m5=850), bf, 6.0)
        self.assertTrue(ok, why)

    def test_summary_prints_300(self):
        summary = summarize_rules(trenches_ruleset())
        self.assertIn("$300", summary)
        self.assertNotIn("$1,000", summary)


if __name__ == "__main__":
    unittest.main()
