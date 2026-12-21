#!/usr/bin/env python3
"""Regression tests: BOTH-pair bugs + indicator accuracy (21 Dec 2026).

Run: python3 -m unittest discover -s tests -v
No MT5 connection, no orders: pure functions + temp files only.
"""
import json
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import bot


def candles(closes, vol=10):
    out = []
    for i, c in enumerate(closes):
        out.append((1700000000 + i * 60, c, c + 1.0, c - 1.0, c, vol))
    return out


class IndicatorFormulas(unittest.TestCase):
    def test_ema_seeded_with_sma(self):
        vals = [float(i) for i in range(1, 41)]
        e = bot.ema(vals, 20)
        self.assertAlmostEqual(e[19], sum(vals[:20]) / 20)
        k = 2 / 21
        expect = e[19]
        for v in vals[20:]:
            expect = v * k + expect * (1 - k)
        self.assertAlmostEqual(e[-1], expect)

    def test_atr_wilder_seed(self):
        cs = candles([100.0] * 30)  # TR = 2 every bar
        self.assertAlmostEqual(bot.atr(cs)[-1], 2.0)

    def test_rsi_flat_is_50(self):
        self.assertEqual(bot.rsi([100.0] * 30)[-1], 50.0)

    def test_vwap_uses_tick_volume(self):
        # 60 bars: first 59 typical price 100 vol 1, last TP 200 vol 59
        cs = []
        for i in range(60):
            px = 200.0 if i == 59 else 100.0
            vol = 59 if i == 59 else 1
            cs.append((1700000000 + i * 60, px, px, px, px, vol))
        # pad to >=60 with flat history before the window
        cs = candles([100.0] * 200) + cs
        _, _, det = bot.indicator_vote(cs, cs)
        # VWAP(60) = (59*100 + 59*200) / (59+59) = 150, not SMA 101.67
        self.assertAlmostEqual(det["vwap"], 150.0, places=2)

    def test_adx_is_smoothed_not_dx(self):
        # Steady uptrend: +DI >> -DI, ADX high but below DX ceiling.
        cs = candles([100.0 + i * 0.5 for i in range(300)])
        _, _, det = bot.indicator_vote(cs, cs)
        self.assertGreater(det["pdi"], det["ndi"])
        self.assertGreater(det["adx"], 20)
        self.assertLessEqual(det["adx"], 100)

    def test_forming_bar_changes_vote_basis(self):
        closes = [100.0 + (i % 7) * 0.1 for i in range(300)]
        cs = candles(closes)
        st = {"equity": 5000000.0, "start_equity": 5000000.0,
              "position": {"side": "long", "entry": 100.0, "sl": 90.0,
                           "tp": 110.0, "units": 1.0, "opened": 1,
                           "time_exit_sec": 10 ** 9},
              "trades": [], "day": "", "day_start_equity": 5000000.0,
              "entries_today": 0, "cooldown_until": 0,
              # replay path must accept 6-element candles with volume
              "last_bar": cs[-3][0]}
        now = cs[-1][0] + 90
        forming = (cs[-1][0] + 60, 100.0, 130.0, 99.0, 129.0, 50)
        bot.process(st, cs, 129.0, now, cs, forming=forming,
                    forming_m5=None, bid=129.0)
        ind = st["snapshot"]["indicators"]
        self.assertTrue(ind["forming_bar"])
        self.assertEqual(ind["bar_time"], forming[0])
        self.assertEqual(ind["bars_used"], len(cs) + 1)


class BothPairMargin(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = (bot.HERE, bot.EXNESS, bot.FX, bot.SYMBOL, bot.CONTRACT)
        bot.HERE = self.tmp.name
        bot.EXNESS = os.path.join(self.tmp.name, "exness.json")
        bot.FX = 18000.0
        bot.SYMBOL = "BTCUSDm"
        bot.CONTRACT = 1.0
        with open(os.path.join(self.tmp.name, "lot.json"), "w") as f:
            json.dump({"lot": 0.25}, f)

    def tearDown(self):
        (bot.HERE, bot.EXNESS, bot.FX, bot.SYMBOL,
         bot.CONTRACT) = self.old
        self.tmp.cleanup()

    def _write(self, free, positions_detail, other_pos):
        with open(bot.EXNESS, "w") as f:
            json.dump({"last_sync": time.strftime(
                "%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "leverage": 100, "free_margin": free,
                "positions_detail": positions_detail}, f)
        with open(os.path.join(self.tmp.name, "state.json"), "w") as f:
            json.dump({"position": other_pos}, f)

    def test_other_pair_paper_position_reserves_margin(self):
        # BTC 0.25 @45000 needs 0.25*45000*18000/100 = Rp2,025,000.
        # Gold paper 0.25 lot (units 25) @3650 not yet on MT5 reserves
        # 25*3650*18000/100 = Rp16,425,000. Free Rp3jt passes alone,
        # must FAIL once the gold reservation is counted.
        gold = {"side": "long", "entry": 3650.0, "units": 25.0}
        self._write(3_000_000, [], gold)
        ok, need, free = bot.margin_status(45000.0)
        self.assertFalse(ok)
        self.assertLess(free, need)

    def test_no_double_count_when_other_on_mt5(self):
        gold = {"side": "long", "entry": 3650.0, "units": 25.0}
        self._write(3_000_000, [{"symbol": "XAUUSDm"}], gold)
        ok, need, free = bot.margin_status(45000.0)
        self.assertTrue(ok)  # free margin already reflects gold


if __name__ == "__main__":
    unittest.main()
