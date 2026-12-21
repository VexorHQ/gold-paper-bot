import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import bot

class ExitBarRange(unittest.TestCase):
    def test_long_uses_bid_bar_unchanged(self):
        self.assertEqual(bot.exit_bar_range(1, 100.0, 101.0, 99.0),
                         (100.0, 101.0, 99.0))

    def test_short_shifts_bar_to_ask(self):
        # MT5 short exits trigger on ask = bid + spread. Raw bid
        # replay fired paper TP one spread early (MT5 leg left
        # open) and paper SL one spread late (MT5 loss closed
        # first) — 22 Dec 2026 complaint.
        opx, hix, lox = bot.exit_bar_range(-1, 100.0, 101.0, 99.0)
        self.assertAlmostEqual(opx, 100.0 + bot.SPREAD)
        self.assertAlmostEqual(hix, 101.0 + bot.SPREAD)
        self.assertAlmostEqual(lox, 99.0 + bot.SPREAD)

    def test_short_tp_not_hit_until_ask_reaches_it(self):
        # bid low touches TP exactly, ask low is still a spread
        # above it: MT5 has not closed, paper must not either.
        tp = 99.0
        _, _, lox = bot.exit_bar_range(-1, 100.0, 100.5, tp)
        self.assertGreater(lox, tp)
        _, _, lox2 = bot.exit_bar_range(-1, 100.0, 100.5,
                                        tp - bot.SPREAD)
        self.assertLessEqual(lox2, tp)

class BarExitWinner(unittest.TestCase):
    def test_both_hit_nearer_open_wins_tp(self):
        # bar opens in profit near TP, reaches TP, reverses to
        # lock: TP first, not the old always-SL.
        self.assertEqual(
            bot.bar_exit_winner(-1, 99.2, 100.15, 99.0, True, True),
            "TP")

    def test_both_hit_nearer_open_wins_sl(self):
        self.assertEqual(
            bot.bar_exit_winner(-1, 100.1, 100.15, 99.0, True, True),
            "SL")

    def test_single_hit_and_none(self):
        self.assertEqual(bot.bar_exit_winner(1, 100, 95, 110,
                                             True, False), "SL")
        self.assertEqual(bot.bar_exit_winner(1, 100, 95, 110,
                                             False, True), "TP")
        self.assertIsNone(bot.bar_exit_winner(1, 100, 95, 110,
                                              False, False))

if __name__ == "__main__":
    unittest.main()
