import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ["BOT_SYMBOL"] = "XAUUSDm"
import bot, exness_adapter as ea

def test_reverted_levels():
    lv = bot.w75_levels(3620.0, 1, 2.8)
    # 21 Dec 23:39 + slow lock Junes 23 Dec: SL 2x, TP 0.75x, trig 0.40x, lock 0.25x
    assert abs((3620.0 - lv["sl"]) - 5.6) < 1e-6
    assert abs((lv["tp"] - 3620.0) - 2.1) < 1e-6
    assert abs((lv["be_trig_px"] - 3620.0) - 1.12) < 1e-6
    assert abs((lv["lock_px"] - 3620.0) - 0.70) < 1e-6

def test_fixed_lock_no_trailing_long():
    lv = bot.w75_levels(100.0, 1, 10.0)
    pos = {"side": "long", "entry": 100.0, "be": False, **lv}
    assert not bot.arm_profit_lock(pos, 103.9, 100.0)  # below trig 104.0
    assert bot.arm_profit_lock(pos, 104.0, 100.0, armed_ts=1)
    assert pos["sl"] == 102.5  # fixed lock +0.25xATR5
    assert not bot.arm_profit_lock(pos, 114.0, 110.0, armed_ts=2)
    assert pos["sl"] == 102.5  # no trailing ratchet

def test_fixed_lock_short_mirror():
    lv = bot.w75_levels(100.0, -1, 10.0)
    pos = {"side": "short", "entry": 100.0, "be": False, **lv}
    assert bot.arm_profit_lock(pos, 100.0, 96.0, armed_ts=1)
    assert pos["sl"] == 97.5
    assert not bot.arm_profit_lock(pos, 90.0, 86.0, armed_ts=2)
    assert pos["sl"] == 97.5

def test_crossed_tp_every_cycle():
    leg = {"side": "long", "tp": 3621.0}
    assert ea.crossed_tp(leg, {"bid": 3621.2, "ask": 3621.4})
    assert not ea.crossed_tp(leg, {"bid": 3620.9, "ask": 3621.1})
    leg = {"side": "short", "tp": 3619.0}
    assert ea.crossed_tp(leg, {"bid": 3618.7, "ask": 3618.9})
    assert not ea.crossed_tp(leg, {"bid": 3618.9, "ask": 3619.1})
