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
    def setUp(self):
        self._floor = bot.MIN_PARALLEL_POSITIONS
        bot.MIN_PARALLEL_POSITIONS = 0  # isolate bypass/pending logic
    def tearDown(self):
        bot.MIN_PARALLEL_POSITIONS = self._floor
    def test_flat_due(self):
        self.assertTrue(bot.next_entry_due({"position": None}, 0))
    def test_under_10min_not_due(self):
        st = {"position": pos(opened=1000)}
        self.assertFalse(bot.next_entry_due(st, 1599))
        self.assertTrue(bot.next_entry_due(st, 1600))
    def test_bypass_per_position_not_once_total(self):
        # first position already spent its bypass; the second one
        # earns its OWN bypass once it floats >=10m
        a = pos(opened=0, bypass_10m_done=True)
        b = pos(opened=600, bypass_10m_done=False)
        st = {"positions": [a, b], "position": None}
        self.assertFalse(bot.next_entry_due(st, 1199))
        self.assertTrue(bot.next_entry_due(st, 1200))
        self.assertEqual(bot.consume_next_entry(st, 1200),
                         "next_entry_10m")
        self.assertTrue(b["bypass_10m_done"])
        # both spent: no timer entry however long they float,
        # only a TP/SL hit queues one
        self.assertFalse(bot.next_entry_due(st, 1200 + 3600))
        st["pending_next_entries"] = 1
        self.assertTrue(bot.next_entry_due(st, 1200 + 3600))
    def test_each_due_position_opens_one(self):
        a, b = pos(opened=0), pos(opened=60)
        st = {"positions": [a, b], "position": None}
        self.assertEqual(len(bot.bypass_due_positions(st, 3600)), 2)
        bot.consume_next_entry(st, 3600)
        self.assertTrue(a["bypass_10m_done"])       # oldest first
        self.assertFalse(b.get("bypass_10m_done"))  # b still due
        self.assertTrue(bot.next_entry_due(st, 3600))
        bot.consume_next_entry(st, 3600)
        self.assertFalse(bot.next_entry_due(st, 3600))
    def test_legacy_global_flag_migrates_to_oldest_only(self):
        a, b = pos(opened=0), pos(opened=600)
        st = {"positions": [a, b], "position": None,
              "next_entry_10m_used": True}
        # a spent the old once-bypass; b still owns its own
        self.assertTrue(bot.next_entry_due(st, 1200))
        self.assertTrue(a["bypass_10m_done"])
        self.assertFalse(b["bypass_10m_done"])
        self.assertNotIn("next_entry_10m_used", st)
    def test_consume_triggers(self):
        a = pos(opened=0)
        st = {"positions": [a], "position": None}
        self.assertEqual(bot.consume_next_entry(st, 600),
                         "next_entry_10m")
        self.assertTrue(a["bypass_10m_done"])
        st["pending_next_entries"] = 2
        self.assertEqual(bot.consume_next_entry(st, 600), "tp_sl_hit")
        self.assertEqual(st["pending_next_entries"], 1)
        flat = {"positions": [], "position": None,
                "next_entry_10m_used": True}
        self.assertEqual(bot.consume_next_entry(flat), "flat")
        self.assertNotIn("next_entry_10m_used", flat)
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
    def _run(self, age, extra_positions=(), state_extra=None, floor=0, **old_kw):
        cs = [(1700000000 + i * 60, 100.0, 100.5, 99.5, 100.0, 10)
              for i in range(300)]
        now = cs[-1][0] + 90
        old = pos(opened=int(now - age), **old_kw)
        poss = [old] + [pos(**{"opened": int(now - 3600),
                               "bypass_10m_done": True, **kw})
                        for kw in extra_positions]
        st = {"equity": 5000000.0, "start_equity": 5000000.0,
              "position": old, "positions": poss, "trades": [],
              "day": "", "day_start_equity": 5000000.0,
              "entries_today": 1, "cooldown_until": 0,
              "last_bar": cs[-1][0]}
        st.update(state_extra or {})
        saved = (bot.bot_enabled, bot.pair_enabled, bot.margin_ok,
                 bot.SOURCE, bot.MARKET_TS, bot.record_entry,
                 bot.MIN_PARALLEL_POSITIONS, bot.margin_status)
        bot.MIN_PARALLEL_POSITIONS = floor
        bot.margin_status = lambda price, lot=None: (True, 1.0, 1e12)
        bot.bot_enabled = lambda: True
        bot.pair_enabled = lambda: True
        bot.margin_ok = lambda price: True
        bot.SOURCE = "Exness XAUUSDm"; bot.MARKET_TS = now
        bot.record_entry = lambda p: None
        try:
            events, _ = bot.process(st, cs, 100.0, now, cs)
        finally:
            (bot.bot_enabled, bot.pair_enabled, bot.margin_ok,
             bot.SOURCE, bot.MARKET_TS, bot.record_entry,
             bot.MIN_PARALLEL_POSITIONS, bot.margin_status) = saved
        return st, events
    def test_floating_10m_opens_next_independent_entry(self):
        st, events = self._run(601)
        self.assertEqual(len(st["positions"]), 2)
        # old floating position is NOT closed
        self.assertEqual(st["trades"], [])
        self.assertTrue(st["positions"][0]["bypass_10m_done"])
        new = st["positions"][1]
        self.assertEqual(new["entry_trigger"], "next_entry_10m")
        self.assertFalse(new["bypass_10m_done"])  # owns its own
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
    def test_spent_position_no_recurring_entry_for_itself(self):
        st, _ = self._run(7200, bypass_10m_done=True)
        self.assertEqual(len(st["positions"]), 1)
        self.assertEqual(st["trades"], [])
    def test_second_position_earns_own_bypass(self):
        # old spent its bypass long ago; the newer entry floating
        # >=10m opens the next entry — not once total
        st, events = self._run(
            7200, bypass_10m_done=True,
            extra_positions=[{"bypass_10m_done": False}])
        self.assertEqual(len(st["positions"]), 3)
        self.assertEqual(st["trades"], [])  # nothing closed
        self.assertEqual(st["positions"][2]["entry_trigger"],
                         "next_entry_10m")
        self.assertTrue(st["positions"][1]["bypass_10m_done"])
    def test_tp_hit_opens_replacement_entry(self):
        # old hits TP at live price 100 while the other entry stays
        # open; exactly one independent replacement opens
        st, events = self._run(
            3600, tp=100.0,
            extra_positions=[{"sl": 50.0, "tp": 150.0,
                              "be_trig_px": 100.2}],
            bypass_10m_done=True)
        self.assertEqual([t["reason"] for t in st["trades"]], ["TP"])
        self.assertEqual(len(st["positions"]), 2)
        self.assertEqual(bot.pending_next_entries(st), 0)
        self.assertEqual(st["positions"][1]["entry_trigger"],
                         "tp_sl_hit")
        self.assertTrue(any("hit TP/SL" in e for e in events))

    def test_all_queued_replacements_open_same_cycle(self):
        # 22 Dec "kenapa open posisinya cuma satu": three TP/SL hits
        # queued three replacements; opening one per cycle shrank
        # the parallel count. All three open in ONE process call.
        st, events = self._run(
            3600, bypass_10m_done=True,
            state_extra={"pending_next_entries": 3})
        self.assertEqual(len(st["positions"]), 4)  # old + 3 new
        self.assertEqual(bot.pending_next_entries(st), 0)
        ids = [p["entry_id"] for p in st["positions"][1:]]
        self.assertEqual(len(set(ids)), 3)
        self.assertTrue(all(p["entry_trigger"] == "tp_sl_hit"
                            for p in st["positions"][1:]))

    def test_parallel_floor_tops_up_to_eight_same_cycle(self):
        # Junes 22 Dec "terlalu sedikit" at 4 open: floor 8 fills
        # the remaining slots in ONE cycle, old positions stay,
        # top-up does not spend their 10m bypass.
        st, events = self._run(
            3600, bypass_10m_done=True, floor=8,
            extra_positions=[{}, {}, {}])
        self.assertEqual(len(st["positions"]), 8)
        self.assertEqual(st["trades"], [])
        new = st["positions"][4:]
        self.assertTrue(all(p["entry_trigger"] == "parallel_topup"
                            for p in new))
        self.assertEqual(len({p["entry_id"] for p in new}), 4)
        self.assertEqual(st["snapshot"]["min_parallel_positions"], 8)
        self.assertEqual(st["snapshot"]["positions_open"], 8)
    def test_parallel_floor_default_is_eight(self):
        self.assertEqual(bot.MIN_PARALLEL_POSITIONS, 8)
        st = {"positions": [pos(opened=i, entry_id=f"{i}-long",
                                opened_iso=f"iso-{i}")
                            for i in range(4)],
              "position": None}
        self.assertTrue(bot.next_entry_due(st, 60))  # under floor
        self.assertEqual(bot.consume_next_entry(st, 60),
                         "parallel_topup")
        st["positions"] = [pos(opened=i, entry_id=f"{i}-long",
                               opened_iso=f"iso-{i}",
                               bypass_10m_done=True)
                           for i in range(8)]
        self.assertFalse(bot.next_entry_due(st, 60))  # at floor
    def test_mt5_closed_base_queues_replacement(self):
        # Adapter market-closes profit legs (crossed TP/lock); the
        # OUT deal has no '[tp' comment -> 'MT5-closed'. That used
        # to queue no replacement, leaking one parallel slot per
        # profit close until only one position remained.
        st = {"pending_next_entries": 0}
        self.assertTrue(adapter.queue_replacement_for_base_close(
            st, "MT5-closed"))
        self.assertEqual(st["pending_next_entries"], 1)
        self.assertTrue(adapter.queue_replacement_for_base_close(
            st, "TP"))
        self.assertEqual(st["pending_next_entries"], 2)
        # layer closes never queue a base replacement
        self.assertFalse(adapter.queue_replacement_for_base_close(
            st, "layer 1 SL"))
        self.assertEqual(st["pending_next_entries"], 2)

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

class TightenedSLTP(unittest.TestCase):
    def test_config(self):
        assert bot.PAIR_CFG["XAUUSDm"]["sl_atr5"] == 1.0
        assert bot.PAIR_CFG["XAUUSDm"]["tp_atr5"] == 0.35
        assert bot.PAIR_CFG["BTCUSDm"]["sl_atr5"] == 0.9
        assert bot.PAIR_CFG["BTCUSDm"]["tp_atr5"] == 0.35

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
