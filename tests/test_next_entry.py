import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import bot
import exness_adapter as adapter

def pos(**kw):
    p = {"side": "long", "entry": 100.0, "sl": 95.0, "tp": 110.0,
         "lock_px": 100.3, "be_trig_px": 100.2, "atr5": 3.0,
         "be": False, "units": 10.0, "contract_size": 100.0,
         "opened": 0, "layers": [], "time_exit_sec": 10**9}
    p.update(kw); return p

class NextEntryGate(unittest.TestCase):
    def test_flat_due(self):
        self.assertTrue(bot.next_entry_due({"position": None}, 0))
    def test_under_10min_not_due(self):
        st = {"position": pos(opened=1000)}
        self.assertFalse(bot.next_entry_due(st, 1599))
        self.assertTrue(bot.next_entry_due(st, 1600))
    def test_10m_bypass_once_not_recurring(self):
        # bypass already spent: however long entries float, no new
        # entry from the timer — only a TP/SL hit queues one
        st = {"positions": [pos(opened=0), pos(opened=600)],
              "position": None, "next_entry_10m_used": True}
        self.assertFalse(bot.next_entry_due(st, 600 + 3600))
        st["pending_next_entries"] = 1
        self.assertTrue(bot.next_entry_due(st, 600 + 3600))
    def test_legacy_two_entries_means_bypass_spent(self):
        st = {"positions": [pos(opened=0), pos(opened=600)],
              "position": None}
        self.assertTrue(bot.next_entry_10m_used(st))
        self.assertFalse(bot.next_entry_due(st, 600 + 3600))
    def test_consume_triggers(self):
        st = {"positions": [pos(opened=0)], "position": None}
        self.assertEqual(bot.consume_next_entry(st),
                         "next_entry_10m_once")
        self.assertTrue(st["next_entry_10m_used"])
        st["pending_next_entries"] = 2
        self.assertEqual(bot.consume_next_entry(st), "tp_sl_hit")
        self.assertEqual(st["pending_next_entries"], 1)
        flat = {"positions": [], "position": None,
                "next_entry_10m_used": True}
        self.assertEqual(bot.consume_next_entry(flat), "flat")
        self.assertFalse(flat["next_entry_10m_used"])
    def test_legacy_state_normalizes(self):
        st = {"position": pos()}
        self.assertEqual(len(bot.all_positions(st)), 1)
        self.assertIs(st["position"], st["positions"][0])
    def test_close_one_keeps_other(self):
        a, b = pos(opened=0), pos(opened=600, side="short",
                                  entry=100.0, sl=105.0, tp=90.0)
        st = {"positions": [a, b], "position": a,
              "equity": 0.0, "trades": []}
        bot.close_position(st, [], 110.0, "TP", 2000, a)
        self.assertEqual(st["positions"], [b])
        self.assertIs(st["position"], b)
        self.assertGreater(st["trades"][0]["pnl"], 0)
        # TP hit queues exactly one replacement entry
        self.assertEqual(st["pending_next_entries"], 1)
    def test_time_exit_queues_no_replacement(self):
        a = pos(opened=0)
        st = {"positions": [a], "position": a,
              "equity": 0.0, "trades": []}
        bot.close_position(st, [], 100.0, "time", 2000, a)
        self.assertEqual(bot.pending_next_entries(st), 0)

class NextEntryProcess(unittest.TestCase):
    def _run(self, age, extra_positions=(), state_extra=None, **old_kw):
        cs = [(1700000000 + i * 60, 100.0, 100.5, 99.5, 100.0, 10)
              for i in range(300)]
        now = cs[-1][0] + 90
        old = pos(opened=int(now - age), **old_kw)
        poss = [old] + [pos(opened=int(now - 3600), **kw)
                        for kw in extra_positions]
        st = {"equity": 5000000.0, "start_equity": 5000000.0,
              "position": old, "positions": poss, "trades": [],
              "day": "", "day_start_equity": 5000000.0,
              "entries_today": 1, "cooldown_until": 0,
              "last_bar": cs[-1][0]}
        st.update(state_extra or {})
        saved = (bot.bot_enabled, bot.pair_enabled, bot.margin_ok,
                 bot.SOURCE, bot.MARKET_TS, bot.record_entry)
        bot.bot_enabled = lambda: True
        bot.pair_enabled = lambda: True
        bot.margin_ok = lambda price: True
        bot.SOURCE = "Exness XAUUSDm"; bot.MARKET_TS = now
        bot.record_entry = lambda p: None
        try:
            events, _ = bot.process(st, cs, 100.0, now, cs)
        finally:
            (bot.bot_enabled, bot.pair_enabled, bot.margin_ok,
             bot.SOURCE, bot.MARKET_TS, bot.record_entry) = saved
        return st, events
    def test_floating_10m_opens_next_independent_entry(self):
        st, events = self._run(601)
        self.assertEqual(len(st["positions"]), 2)
        # old floating position is NOT closed
        self.assertEqual(st["trades"], [])
        self.assertTrue(st["next_entry_10m_used"])
        new = st["positions"][1]
        self.assertEqual(new["entry_trigger"], "next_entry_10m_once")
        self.assertEqual(new["layers"], [])          # bukan layer
        self.assertEqual(new["units"], bot.lot_setting() * bot.CONTRACT)
        self.assertNotEqual(new["entry_id"],
                            st["positions"][0].get("entry_id"))
        d = 1 if new["side"] == "long" else -1
        self.assertLess((new["sl"] - new["entry"]) * d, 0)   # SL sendiri
        self.assertGreater((new["tp"] - new["entry"]) * d, 0)  # TP sendiri
        self.assertTrue(any("next entry" in e for e in events))
    def test_floating_under_10m_no_next_entry(self):
        st, _ = self._run(599)
        self.assertEqual(len(st["positions"]), 1)
    def test_after_bypass_floating_long_no_recurring_entry(self):
        st, _ = self._run(7200,
                          state_extra={"next_entry_10m_used": True})
        self.assertEqual(len(st["positions"]), 1)
        self.assertEqual(st["trades"], [])
    def test_tp_hit_opens_replacement_entry(self):
        # old hits TP at live price 100 while the other entry stays
        # open; exactly one independent replacement opens
        st, events = self._run(
            3600, tp=100.0,
            extra_positions=[{"sl": 50.0, "tp": 150.0,
                              "be_trig_px": 100.2}],
            state_extra={"next_entry_10m_used": True})
        self.assertEqual([t["reason"] for t in st["trades"]], ["TP"])
        self.assertEqual(len(st["positions"]), 2)
        self.assertEqual(bot.pending_next_entries(st), 0)
        self.assertEqual(st["positions"][1]["entry_trigger"],
                         "tp_sl_hit")
        self.assertTrue(any("hit TP/SL" in e for e in events))

class AdapterLegs(unittest.TestCase):
    def test_tags_per_entry_plus_legacy_layer(self):
        a = pos(opened=111, layers=[{"side": "long", "layer": 1}])
        b = pos(opened=711)
        rows = adapter.paper_legs({"positions": [a, b], "position": a})
        self.assertEqual([t for _, _, t, _ in rows],
                         ["GS-111", "GS-111-L1", "GS-711"])
        self.assertEqual([base for _, _, _, base in rows],
                         [True, False, True])

class TightenedSLTP(unittest.TestCase):
    def test_config(self):
        assert bot.PAIR_CFG["XAUUSDm"]["sl_atr5"] == 1.5
        assert bot.PAIR_CFG["XAUUSDm"]["tp_atr5"] == 0.5
        assert bot.PAIR_CFG["BTCUSDm"]["sl_atr5"] == 1.25
        assert bot.PAIR_CFG["BTCUSDm"]["tp_atr5"] == 0.5

if __name__ == "__main__":
    unittest.main()
