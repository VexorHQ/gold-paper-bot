import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ["BOT_SYMBOL"] = "XAUUSDm"
import bot, exness_adapter as ea

def test_reverted_levels():
    lv = bot.w75_levels(3620.0, 1, 2.8)
    # Exact 21 Dec 23:39: SL 2x, TP 0.75x, trig 0.15x, lock 0.08x
    assert abs((3620.0 - lv["sl"]) - 5.6) < 1e-6
    assert abs((lv["tp"] - 3620.0) - 2.1) < 1e-6
    assert abs((lv["be_trig_px"] - 3620.0) - 0.42) < 1e-6
    assert abs((lv["lock_px"] - 3620.0) - 0.225) < 1e-6  # spread floor

def test_fixed_lock_no_trailing_long():
    lv = bot.w75_levels(100.0, 1, 10.0)
    pos = {"side": "long", "entry": 100.0, "be": False, **lv}
    assert not bot.arm_profit_lock(pos, 101.4, 100.0)  # below trig 101.5
    assert bot.arm_profit_lock(pos, 101.5, 100.0, armed_ts=1)
    assert pos["sl"] == 100.8  # fixed lock +0.08xATR5
    assert not bot.arm_profit_lock(pos, 114.0, 110.0, armed_ts=2)
    assert pos["sl"] == 100.8  # no trailing ratchet

def test_fixed_lock_short_mirror():
    lv = bot.w75_levels(100.0, -1, 10.0)
    pos = {"side": "short", "entry": 100.0, "be": False, **lv}
    assert bot.arm_profit_lock(pos, 100.0, 98.5, armed_ts=1)
    assert pos["sl"] == 99.2
    assert not bot.arm_profit_lock(pos, 90.0, 86.0, armed_ts=2)
    assert pos["sl"] == 99.2

def test_crossed_tp_every_cycle():
    leg = {"side": "long", "tp": 3621.0}
    assert ea.crossed_tp(leg, {"bid": 3621.2, "ask": 3621.4})
    assert not ea.crossed_tp(leg, {"bid": 3620.9, "ask": 3621.1})
    leg = {"side": "short", "tp": 3619.0}
    assert ea.crossed_tp(leg, {"bid": 3618.7, "ask": 3618.9})
    assert not ea.crossed_tp(leg, {"bid": 3618.9, "ask": 3619.1})
