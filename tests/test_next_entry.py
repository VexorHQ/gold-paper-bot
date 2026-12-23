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

class RevertSinglePosition(unittest.TestCase):
    """22 Dec 2026 Junes: kembali ke metode tadi malam."""
    def test_flat_due_open_position_not_due(self):
        self.assertTrue(bot.next_entry_due({"position": None}, 0))
        st = {"positions": [pos(opened=0)], "position": None,
              "pending_next_entries": 9}
        # floating hours + queued hits: still no second entry
        self.assertFalse(bot.next_entry_due(st, 99999))
        self.assertEqual(bot.bypass_due_positions(st, 99999), [])
    def test_no_parallel_layer_max_one(self):
        self.assertEqual(bot.MIN_PARALLEL_POSITIONS, 1)
        self.assertEqual(bot.LAYER_MAX, 1)  # exact 21 Dec 23:39
    def test_close_queues_no_replacement(self):
        a = pos(opened=0)
        st = {"positions": [a], "position": a, "equity": 0.0,
              "trades": [], "pending_next_entries": 5}
        bot.close_position(st, [], 110.0, "TP", 2000, a)
        self.assertEqual(st["pending_next_entries"], 0)
        self.assertTrue(bot.next_entry_due(st, 2000))  # flat reopens
    def test_adapter_close_queues_nothing(self):
        st = {"pending_next_entries": 3}
        self.assertFalse(adapter.queue_replacement_for_base_close(st, "TP"))
        self.assertEqual(st["pending_next_entries"], 0)
    def test_legacy_state_normalizes(self):
        st = {"position": pos()}
        self.assertEqual(len(bot.all_positions(st)), 1)
        self.assertIs(st["position"], st["positions"][0])

class AliasDedupe(unittest.TestCase):
    def test_alias_after_fill_alignment_not_reinserted(self):
        # 22 Dec 2026: adapter shifted the list copy to the MT5 fill,
        # the saved alias kept the pre-fill entry, dict equality
        # failed and the alias was re-inserted as a new position
        # every cycle, each copy re-opening base+legacy layer on MT5.
        import copy
        listed = pos(opened=111, entry=3629.857, entry_id="111-long",
                     opened_iso="2026-12-21T14:53:30.128015+00:00",
                     layers=[{"side": "long", "layer": 1,
                              "opened": 222, "entry": 3623.853}])
        alias = copy.deepcopy(listed)
        alias["entry"] = 3631.267  # pre-alignment alias
        st = {"positions": [listed, copy.deepcopy(listed),
                            copy.deepcopy(listed)],
              "position": alias}
        poss = bot.all_positions(st)
        self.assertEqual(len(poss), 1)
        self.assertIs(st["position"], listed)
        # repeated normalization stays at one (no growth per cycle)
        self.assertEqual(len(bot.all_positions(st)), 1)
        rows = adapter.paper_legs(st)
        self.assertEqual([t for _, _, t, _ in rows],
                         ["GS-111", "GS-111-L1"])
    def test_same_second_distinct_entries_kept(self):
        a = pos(opened=111, entry_id="111-long",
                opened_iso="2026-12-21T14:53:30.100000+00:00")
        b = pos(opened=111, entry_id="111-long",
                opened_iso="2026-12-21T14:53:30.900000+00:00")
        st = {"positions": [a, b], "position": a}
        self.assertEqual(len(bot.all_positions(st)), 2)

class AdapterLegs(unittest.TestCase):
    def test_tags_per_entry_plus_legacy_layer(self):
        a = pos(opened=111, layers=[{"side": "long", "layer": 1}])
        b = pos(opened=711)
        rows = adapter.paper_legs({"positions": [a, b], "position": a})
        self.assertEqual([t for _, _, t, _ in rows],
                         ["GS-111", "GS-111-L1", "GS-711"])
        self.assertEqual([base for _, _, _, base in rows],
                         [True, False, True])

class Method2339SLTP(unittest.TestCase):
    def test_config(self):
        # 21 Dec 2026 23:39 WIB method + slow lock Junes 23 Dec 2026
        assert bot.PAIR_CFG["XAUUSDm"]["sl_atr5"] == 2.0
        assert bot.PAIR_CFG["XAUUSDm"]["tp_atr5"] == 0.75
        assert bot.PAIR_CFG["XAUUSDm"]["be_trig_atr5"] == 0.40
        assert bot.PAIR_CFG["XAUUSDm"]["lock_atr5"] == 0.25
        assert bot.PAIR_CFG["BTCUSDm"]["sl_atr5"] == 1.75
        assert bot.PAIR_CFG["BTCUSDm"]["tp_atr5"] == 0.75
        assert bot.PAIR_CFG["BTCUSDm"]["be_trig_atr5"] == 0.35
        assert bot.PAIR_CFG["BTCUSDm"]["lock_atr5"] == 0.15
        assert bot.PAYOFF21 is False and bot.EA_V2 is False
        assert bot.SELECTIVE_ENTRY is False  # always-open restored 23 Dec 21:14 WIB
        assert bot.TIME_EXIT_SEC == 10 * 60 * 60
        pos = bot.make_position("long", 3600.0, 4.0, 8, 1700000000)
        assert pos["strategy"] == "always-open-voting16"
        assert pos["sl"] == 3592.0 and pos["tp"] == 3603.0
        assert abs(pos["be_trig_px"] - 3601.6) < 1e-9
        assert abs(pos["lock_px"] - 3601.0) < 1e-9

if __name__ == "__main__":
    unittest.main()

class DaemonHelpers(unittest.TestCase):
    def test_merge_candles_refreshes_forming_bar(self):
        old = [[100, 1, 2, 0.5, 1.5, 10], [160, 1.5, 2, 1, 1.2, 5]]
        new = [[160, 1.5, 2.5, 1, 2.4, 9], [220, 2.4, 3, 2, 2.8, 3]]
        merged = adapter.merge_candles(old, new)
        self.assertEqual([c[0] for c in merged], [100, 160, 220])
        self.assertEqual(merged[1][4], 2.4)   # forming bar refreshed
        self.assertEqual(merged[0][4], 1.5)   # closed bar untouched
        self.assertEqual(len(adapter.merge_candles(
            [[i, 0, 0, 0, 0, 0] for i in range(1005)], [])), 1000)
    def test_pair_active_skips_flat_unselected(self):
        self.assertTrue(adapter.pair_active("xau", "XAUUSDm", 0, 0))
        self.assertFalse(adapter.pair_active("xau", "BTCUSDm", 0, 0))
        # positions still managed even when pair unselected
        self.assertTrue(adapter.pair_active("xau", "BTCUSDm", 1, 0))
        self.assertTrue(adapter.pair_active("xau", "BTCUSDm", 0, 1))
        self.assertTrue(adapter.pair_active("xau", "BTCUSDm", 0, 0, 1))
        self.assertTrue(adapter.pair_active("both", "BTCUSDm", 0, 0))
    def test_history_cache_reuse_on_open_not_close(self):
        prev = {"deals": [{"net_profit": 1.0}],
                "history_stats": {"by_symbol": {"XAUUSDm": {}}},
                "balance": 100.0,
                "positions_detail": [{"ticket": 1}, {"ticket": 2}]}
        # open adds ticket 3: history unchanged, reuse
        self.assertTrue(adapter.history_cache_ok(prev, 100.0, [1, 2, 3], 10))
        # close removes ticket 2 / balance moves: refetch
        self.assertFalse(adapter.history_cache_ok(prev, 100.0, [1], 10))
        self.assertFalse(adapter.history_cache_ok(prev, 101.0, [1, 2], 10))
        self.assertFalse(adapter.history_cache_ok(prev, 100.0, [1, 2], 999))
    def test_lock_sl_never_below_mt5_entry(self):
        leg = {"side": "long", "sl": 3618.80, "be": True}
        # paper lock below MT5 fill 3619.26 -> clamped to profit
        self.assertGreater(adapter.mt5_lock_sl(leg, 3619.26, 0.2), 3619.26)
        leg = {"side": "short", "sl": 3620.10, "be": True}
        self.assertLess(adapter.mt5_lock_sl(leg, 3619.50, 0.2), 3619.50)
        # unarmed initial SL untouched
        leg = {"side": "long", "sl": 3614.0, "be": False}
        self.assertEqual(adapter.mt5_lock_sl(leg, 3619.26, 0.2), 3614.0)
