import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ["BOT_SYMBOL"] = "XAUUSDm"
import bot, exness_adapter as ea

def test_lock_not_tiny():
    lv = bot.w75_levels(3620.0, 1, 2.8)
    # trig 0.18 / lock 0.10 ATR5: not the old 0.07/0.03 tiny exit
    assert lv["be_trig_px"] - 3620.0 > 0.45
    assert lv["lock_px"] - 3620.0 > 0.25
    assert lv["lock_px"] < lv["be_trig_px"] < lv["tp"]

def test_trailing_long_ratchets_up_never_down():
    lv = bot.w75_levels(100.0, 1, 10.0)
    pos = {"side": "long", "entry": 100.0, "be": False, **lv}
    assert not bot.arm_profit_lock(pos, 100.5, 100.0)  # below trig
    assert bot.arm_profit_lock(pos, 102.0, 100.0, armed_ts=1)
    sl1 = pos["sl"]; assert sl1 > pos["entry"] + 1.0  # trails extreme
    assert not bot.arm_profit_lock(pos, 101.0, 100.5, armed_ts=2)
    assert pos["sl"] == sl1  # never loosens
    assert bot.arm_profit_lock(pos, 103.0, 102.0, armed_ts=3)
    assert pos["sl"] > sl1 and pos["sl"] < pos["tp"]

def test_trailing_short_mirror():
    lv = bot.w75_levels(100.0, -1, 10.0)
    pos = {"side": "short", "entry": 100.0, "be": False, **lv}
    assert bot.arm_profit_lock(pos, 100.0, 98.0, armed_ts=1)
    assert pos["sl"] < 99.0
    sl1 = pos["sl"]
    assert not bot.arm_profit_lock(pos, 99.5, 99.0, armed_ts=2)
    assert pos["sl"] == sl1

def test_crossed_tp_every_cycle():
    leg = {"side": "long", "tp": 3621.0}
    assert ea.crossed_tp(leg, {"bid": 3621.2, "ask": 3621.4})
    assert not ea.crossed_tp(leg, {"bid": 3620.9, "ask": 3621.1})
    leg = {"side": "short", "tp": 3619.0}
    assert ea.crossed_tp(leg, {"bid": 3618.7, "ask": 3618.9})
    assert not ea.crossed_tp(leg, {"bid": 3618.9, "ask": 3619.1})
