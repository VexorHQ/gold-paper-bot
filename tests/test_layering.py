import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import bot

def pos(**kw):
    p = {"side": "long", "entry": 100.0, "sl": 100.3, "tp": 104.5,
         "lock_px": 100.3, "atr5": 3.0, "be": True, "units": 10.0,
         "contract_size": 100.0, "opened": 0, "layers": []}
    p.update(kw); return p

class LayerGate(unittest.TestCase):
    def ok(self, p, price=102.5, d="long", score=6, trend="up", now=1000, m=True):
        return bot.layer_allowed(p, price, d, score, trend, now, m)[0]
    def test_allowed(self): self.assertTrue(self.ok(pos()))
    def test_under_10min_no_layer(self):
        self.assertFalse(self.ok(pos(), now=599))
        self.assertTrue(self.ok(pos(), now=600))
    def test_stuck_10m_no_lock_layers(self):
        # floating >=10m, lock not armed, small/adverse move: layer
        # allowed (stuck path) if vote+trend still aligned.
        p = pos(be=False, sl=91.0)  # base SL 3xATR5 below entry
        self.assertTrue(self.ok(p, price=100.5))
        self.assertTrue(self.ok(p, price=99.0))
    def test_stuck_near_base_sl_no_layer(self):
        p = pos(be=False, sl=91.0)
        self.assertFalse(self.ok(p, price=91.5))  # <0.25 ATR5 to SL
    def test_stuck_vote_opposite_still_layers(self):
        # stuck case is usually trend-against; age>=10m is the trigger
        p = pos(be=False, sl=91.0)
        self.assertTrue(self.ok(p, price=99.0, d="short", score=-6))
        self.assertTrue(self.ok(p, price=99.0, trend="down"))
    def test_near_tp(self): self.assertFalse(self.ok(pos(), price=104.0))
    def test_vote_weak_or_opposite(self):
        self.assertFalse(self.ok(pos(), score=3))
        self.assertFalse(self.ok(pos(), d="short", score=-6))
    def test_trend_must_align(self): self.assertFalse(self.ok(pos(), trend="flat"))
    def test_margin_required(self): self.assertFalse(self.ok(pos(), m=False))
    def test_max_one_layer(self):
        st = {"position": pos()}
        ev = bot.maybe_add_layer(st, 102.5, "long", 6, "up", 1000, True)
        self.assertIn("layer 1", ev)
        self.assertEqual(len(st["position"]["layers"]), 1)
        self.assertIsNone(bot.maybe_add_layer(st, 103.0, "long", 8, "up", 2000, True))
    def test_layer_half_lot_and_levels(self):
        st = {"position": pos()}
        bot.maybe_add_layer(st, 102.5, "long", 6, "up", 1000, True)
        leg = st["position"]["layers"][0]
        self.assertEqual(leg["lot"], 0.05)          # half of 0.10 base
        self.assertEqual(leg["sl"], 100.3)           # base lock price
        self.assertEqual(leg["tp"], 104.5)           # base TP
    def test_close_pnl_includes_layer(self):
        st = {"position": pos(), "equity": 0.0, "trades": []}
        bot.maybe_add_layer(st, 102.5, "long", 6, "up", 1000, True)
        bot.close_position(st, [], 104.5, "TP", 2000)
        self.assertIsNone(st["position"])
        self.assertGreater(st["trades"][0]["pnl"], 0)
        self.assertEqual(len(st["trades"][0]["layers"]), 1)
    def test_stuck_layer_levels(self):
        st = {"position": pos(be=False, sl=91.0)}
        ev = bot.maybe_add_layer(st, 99.0, "long", 6, "up", 1000, True)
        self.assertIn("layer 1", ev)
        leg = st["position"]["layers"][0]
        self.assertEqual(leg["lot"], 0.05)
        self.assertEqual(leg["sl"], 91.0)      # base SL level
        self.assertEqual(leg["tp"], 104.5)     # base TP
        self.assertEqual(leg["layer_reason"], "stuck10m")
    def test_short_layer(self):
        p = pos(side="short", sl=99.7, tp=95.5, lock_px=99.7)
        self.assertTrue(self.ok(p, price=97.5, d="short", score=-6, trend="down"))

if __name__ == "__main__":
    unittest.main()

class TightenedSLTP(unittest.TestCase):
 def test_config(self):
    assert bot.PAIR_CFG["XAUUSDm"]["sl_atr5"] == 2.0
    assert bot.PAIR_CFG["XAUUSDm"]["tp_atr5"] == 0.75
    assert bot.PAIR_CFG["BTCUSDm"]["sl_atr5"] == 1.75
    assert bot.PAIR_CFG["BTCUSDm"]["tp_atr5"] == 0.75
