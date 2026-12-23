import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import bot
import exness_adapter as adapter

# Exact 23:39 levels: entry 100, atr5 10 -> SL 80 (2x), TP 107.5
# (0.75x), lock 100.8 (+0.08x), trigger 101.5 (+0.15x). Lot 0.10.
def pos(**kw):
    p = {"side": "long", "entry": 100.0, "sl": 80.0, "tp": 107.5,
         "lock_px": 100.8, "be_trig_px": 101.5, "atr5": 10.0,
         "strategy": "voting-21des-2339",
         "be": False, "units": 10.0, "contract_size": 100.0,
         "opened": 0, "layers": [], "layers_opened": 0,
         "bypass_10m_done": True, "time_exit_sec": 10**9,
         "entry_id": "0-long",
         "opened_iso": "2026-12-22T00:00:00+00:00"}
    p.update(kw); return p

def st_of(*poss):
    return {"positions": list(poss), "position": poss[0] if poss else None,
            "equity": 5000000.0, "trades": []}

class LayerGate(unittest.TestCase):
    def setUp(self):
        self._lm = bot.LAYER_MAX; bot.LAYER_MAX = 5  # gate logic unit
    def tearDown(self):
        bot.LAYER_MAX = self._lm
    def test_max_is_one_half_lot(self):
        self.assertEqual(self._lm, 1)  # exact 21 Dec 23:39
        self.assertEqual(bot.layer_lot(pos()), 0.05)          # 0.10/2
        self.assertEqual(bot.layer_lot(pos(units=5.0)), 0.02)  # 0.05/2 floor
        self.assertEqual(bot.layer_lot(pos(units=1.0)), 0.01)  # demo min

    def test_profit_path_needs_lock_vote_trend(self):
        p = pos(be=True, sl=100.8, opened=0)
        # age 600, move 4.0 = 0.4 ATR5, TP remain 3.5 = 0.35 ATR5
        ok, why = bot.layer_allowed(p, 104.0, "long", 6, "up", 600, True)
        self.assertEqual((ok, why), (True, "profit"))
        self.assertFalse(bot.layer_allowed(p, 104.0, "long", 6, "down", 600, True)[0])
        self.assertFalse(bot.layer_allowed(p, 104.0, "long", 3, "up", 600, True)[0])
        self.assertFalse(bot.layer_allowed(p, 104.0, "short", -6, "up", 600, True)[0])
        # profit path also needs floating >=10m (exact 23:39)
        self.assertFalse(bot.layer_allowed(p, 104.0, "long", 6, "up", 599, True)[0])
        # lock not armed: stuck path only, not profit
        q = pos(opened=0)
        self.assertEqual(bot.layer_allowed(q, 104.0, "long", 6, "up", 600, True),
                         (True, "stuck10m"))
        # too close to TP: no layer even locked/aligned
        self.assertFalse(bot.layer_allowed(p, 105.5, "long", 6, "up", 600, True)[0])
        # margin gate
        self.assertFalse(bot.layer_allowed(p, 104.0, "long", 6, "up", 600, False)[0])

    def test_stuck_path_10m_always_open(self):
        p = pos(opened=0)  # adverse, lock not armed
        self.assertFalse(bot.layer_allowed(p, 97.0, "long", 8, "up", 599, True)[0])
        # Junes 23 Des 22:44: confirmed reversal (vote >=8 against
        # + M15 trend against) blocks the stuck layer
        ok, why = bot.layer_allowed(p, 97.0, "short", -8, "down", 600, True)
        self.assertFalse(ok); self.assertIn("balik arah terkonfirmasi", why)
        ok, why = bot.layer_allowed(p, 97.0, "short", -12, "down", 600, True)
        self.assertFalse(ok); self.assertIn("balik arah terkonfirmasi", why)
        # weak counter-signal alone is not confirmation: stuck layer ok
        self.assertEqual(bot.layer_allowed(p, 97.0, "short", -4, "down", 600, True),
                         (True, "stuck10m"))
        # strong counter-vote without trend against: not confirmed yet
        self.assertEqual(bot.layer_allowed(p, 97.0, "short", -12, "flat", 600, True),
                         (True, "stuck10m"))
        ok, why = bot.layer_allowed(p, 97.0, "long", 8, "flat", 600, True)
        self.assertEqual((ok, why), (True, "stuck10m"))
        # hugging base SL (<0.25 ATR5 away): skip
        self.assertFalse(bot.layer_allowed(p, 82.0, "long", 8, "up", 600, True)[0])

    def test_reversal_candle_blocks_layer(self):
        # shooting star at the 15m peak against a long: no layer,
        # even though vote/trend still favour the position
        rows = [(i * 60, 100.0, 100.5, 99.5, 100.0) for i in range(20)]
        rows[-1] = (19 * 60, 100.0, 103.0, 99.8, 100.2)
        p = pos(opened=0)
        ok, why = bot.layer_allowed(p, 100.2, "long", 8, "up", 600, True,
                                    cs=rows)
        self.assertFalse(ok)
        self.assertIn("balik arah terkonfirmasi", why)
        self.assertIn("shooting star", why)
        # same position, continuation candle at peak: layer allowed
        rows[-1] = (19 * 60, 100.0, 103.0, 99.9, 102.8)
        ok, why = bot.layer_allowed(p, 102.8, "long", 8, "up", 600, True,
                                    cs=rows)
        self.assertEqual((ok, why), (True, "stuck10m"))
        # maybe_add_layer passes candles through
        rows[-1] = (19 * 60, 100.0, 103.0, 99.8, 100.2)
        st = st_of(p)
        self.assertIsNone(bot.maybe_add_layer(
            st, 100.2, "long", 8, "up", 600, True, cs=rows))
        self.assertEqual(len(p["layers"]), 0)

    def test_gap_and_lifetime_max_five(self):
        p = pos(opened=0)
        st = st_of(p)
        ev = bot.maybe_add_layer(st, 97.0, "long", 8, "up", 600, True)
        self.assertIn("layer 1/5", ev)
        # second layer blocked by 10m gap, allowed after it
        self.assertIsNone(bot.maybe_add_layer(st, 97.0, "long", 8, "up", 1199, True))
        ev = bot.maybe_add_layer(st, 97.0, "long", 8, "up", 1200, True)
        self.assertIn("layer 2/5", ev)
        for t, n in ((1800, 3), (2400, 4), (3000, 5)):
            ev = bot.maybe_add_layer(st, 97.0, "long", 8, "up", t, True)
            self.assertIn(f"layer {n}/5", ev)
        self.assertEqual([l["layer"] for l in p["layers"]], [1, 2, 3, 4, 5])
        self.assertEqual([l["lot"] for l in p["layers"]], [0.05] * 5)
        # sixth never, however long it floats
        self.assertIsNone(bot.maybe_add_layer(st, 97.0, "long", 8, "up", 99999, True))
        # layer SL/TP: stuck -> base SL / base TP, own fields present
        for l in p["layers"]:
            self.assertEqual((l["sl"], l["tp"]), (80.0, 107.5))

    def test_profit_layer_sl_is_lock_price(self):
        p = pos(be=True, sl=100.8, opened=0)
        st = st_of(p)
        ev = bot.maybe_add_layer(st, 104.0, "long", 6, "up", 600, True,
                                 entry_px=lambda side: 104.1)
        self.assertIn("(profit)", ev)
        leg = p["layers"][0]
        self.assertEqual(leg["entry"], 104.1)
        self.assertEqual((leg["sl"], leg["tp"]), (100.8, 107.5))

    def test_one_layer_per_cycle_oldest_first(self):
        a, b = pos(opened=0), pos(opened=60, entry_id="60-long",
                                  opened_iso="2026-12-22T00:01:00+00:00")
        st = st_of(a, b)
        bot.maybe_add_layer(st, 97.0, "long", 8, "up", 3600, True)
        self.assertEqual(len(a["layers"]), 1)
        self.assertEqual(len(b["layers"]), 0)  # next cycle, not burst

    def test_legacy_layer_counts_toward_max(self):
        p = pos(opened=0, layers=[{"side": "long", "layer": 1,
                                   "opened": 600, "entry": 97.0,
                                   "sl": 90.0, "tp": 103.5, "units": 5.0}])
        del p["layers_opened"]  # legacy state has no counter
        st = st_of(p)
        ev = bot.maybe_add_layer(st, 97.0, "long", 8, "up", 3600, True)
        self.assertIn("layer 2/5", ev)  # legacy layer counts toward max 5

    def test_layer_exit_no_replacement_no_refill(self):
        p = pos(opened=0)
        st = st_of(p)
        for t in (600, 1200, 1800, 2400, 3000):
            bot.maybe_add_layer(st, 97.0, "long", 8, "up", t, True)
        leg = p["layers"][0]
        bot.close_layer_leg(st, [], p, leg, 90.0, "SL", 3600)
        self.assertEqual(len(p["layers"]), 4)          # base stays open
        self.assertEqual(bot.pending_next_entries(st), 0)  # no replacement
        self.assertEqual(st["trades"][0]["reason"], "layer 1 SL")
        # quota spent: exited layer is not refilled
        self.assertIsNone(bot.maybe_add_layer(st, 97.0, "long", 8, "up", 99999, True))

class LayerAdapterTags(unittest.TestCase):
    def test_unique_tags_l1_l2(self):
        a = pos(opened=111, layers=[{"side": "long", "layer": 1},
                                    {"side": "long", "layer": 2}])
        rows = adapter.paper_legs({"positions": [a], "position": a})
        self.assertEqual([t for _, _, t, _ in rows],
                         ["GS-111", "GS-111-L1", "GS-111-L2"])
    def test_duplicate_layer_numbers_still_unique(self):
        a = pos(opened=111, layers=[{"side": "long", "layer": 1},
                                    {"side": "long", "layer": 1}])
        tags = [t for _, _, t, _ in
                adapter.paper_legs({"positions": [a], "position": a})]
        self.assertEqual(len(tags), len(set(tags)))

class LayerProcessSameCycle(unittest.TestCase):
    def _run(self, poss, price=100.0):
        cs = [(1700000000 + i * 60, 100.0, 100.5, 99.5, 100.0, 10)
              for i in range(300)]
        now = cs[-1][0] + 90
        for p in poss:  # opened relative to now
            p["opened"] = int(now - p.pop("age", 0))
            for l in p.get("layers") or []:
                l["opened"] = int(now - l.pop("age", 0))
        st = {"equity": 5000000.0, "start_equity": 5000000.0,
              "position": poss[0], "positions": poss, "trades": [],
              "day": "", "day_start_equity": 5000000.0,
              "entries_today": 1, "cooldown_until": 0,
              "last_bar": cs[-1][0]}
        saved = (bot.bot_enabled, bot.pair_enabled, bot.margin_ok,
                 bot.margin_status, bot.SOURCE, bot.MARKET_TS,
                 bot.record_entry, bot.MIN_PARALLEL_POSITIONS)
        bot.MIN_PARALLEL_POSITIONS = 0  # isolate layer/bypass logic
        bot.bot_enabled = lambda: True
        bot.pair_enabled = lambda: True
        bot.margin_ok = lambda price: True
        bot.margin_status = lambda price, lot=None: (True, 1.0, 1e9)
        bot.SOURCE = "Exness XAUUSDm"; bot.MARKET_TS = now
        bot.record_entry = lambda p: None
        try:
            events, _ = bot.process(st, cs, price, now, cs,
                                    bid=price - 0.1, ask=price + 0.1)
        finally:
            (bot.bot_enabled, bot.pair_enabled, bot.margin_ok,
             bot.margin_status, bot.SOURCE, bot.MARKET_TS,
             bot.record_entry, bot.MIN_PARALLEL_POSITIONS) = saved
        return st, events

    def test_stuck_layer_after_10m_no_bypass(self):
        old = pos(age=601, bypass_10m_done=False)
        st, events = self._run([old], price=97.0)
        self.assertEqual(len(st["positions"]), 1)  # no bypass entry
        self.assertEqual(len(old["layers"]), 1)    # always-open: stuck layer after 10m
        self.assertEqual(st["snapshot"]["layer_max"], 1)
        self.assertEqual(st["snapshot"]["layers"], 1)
        self.assertEqual(st["snapshot"]["strategy"], "always-open-voting16")

    def test_layer_sl_exit_live_base_stays_no_replacement(self):
        leg = {"side": "long", "layer": 1, "age": 3600, "entry": 98.0,
               "sl": 96.0, "tp": 107.5, "units": 5.0,
               "contract_size": 100.0}
        old = pos(age=7200, layers=[leg], layers_opened=1)
        # bid 95.9 hits layer SL 96, base SL 80 untouched; quota
        # max 1 already spent, so no replacement layer.
        st, events = self._run([old], price=96.0)
        self.assertIn(old, st["positions"])
        self.assertTrue(any("closed layer 1" in e for e in events))
        self.assertEqual(bot.pending_next_entries(st), 0)

if __name__ == "__main__":
    unittest.main()
