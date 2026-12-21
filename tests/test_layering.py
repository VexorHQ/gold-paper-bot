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
    def test_no_lock_no_layer(self): self.assertFalse(self.ok(pos(be=False)))
    def test_no_averaging_down(self): self.assertFalse(self.ok(pos(), price=99.0))
    def test_move_too_small(self): self.assertFalse(self.ok(pos(), price=101.0))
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
    def test_short_layer(self):
        p = pos(side="short", sl=99.7, tp=95.5, lock_px=99.7)
        self.assertTrue(self.ok(p, price=97.5, d="short", score=-6, trend="down"))

if __name__ == "__main__":
    unittest.main()

class TightenedSLTP(unittest.TestCase):
 def test_config(self):
    assert bot.PAIR_CFG["XAUUSDm"]["sl_atr5"] == 3.0
    assert bot.PAIR_CFG["XAUUSDm"]["tp_atr5"] == 1.0
    assert bot.PAIR_CFG["BTCUSDm"]["sl_atr5"] == 2.5
    assert bot.PAIR_CFG["BTCUSDm"]["tp_atr5"] == 1.0
