import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import bot, exness_adapter as ea

def test_clamp_sltp_short_inside_spread():
    tick = {"bid": 3617.75, "ask": 3617.95, "spread": 0.2}
    sl, tp = ea.clamp_sltp("short", 3617.80, 3617.70, tick)
    assert sl >= 3618.01 and tp <= 3617.69

def test_clamp_sltp_long():
    tick = {"bid": 3617.75, "ask": 3617.95, "spread": 0.2}
    sl, tp = ea.clamp_sltp("long", 3617.90, 3617.85, tick)
    assert sl <= 3617.69 and tp >= 3618.01

def test_clamp_no_tick_unchanged():
    assert ea.clamp_sltp("short", 3620.1, 3616.2, None) == (3620.1, 3616.2)

def _pos(**kw):
    p = {"side": "short", "entry": 3620.0, "sl": 3619.8, "tp": 3616.0,
         "lock_px": 3619.8, "be": True, "atr5": 3.0, "opened": 0,
         "layers": [], "layers_opened": 1, "units": 10,
         "contract_size": 100}
    p.update(kw); return p

def test_layer_profit_sl_too_close_blocked(monkeypatch):
    monkeypatch.setattr(bot, "LAYER_MAX", 5)
    # price 3619.6, lock 3619.8: distance 0.2 < max(.35,.36)
    ok, why = bot.layer_allowed(_pos(), 3619.6, "short", -14, "down",
                                100000, True)
    assert not ok and "dekat" in why

def test_layer_gap_survives_closed_layer(monkeypatch):
    monkeypatch.setattr(bot, "LAYER_MAX", 5)
    p = _pos(last_layer_opened=99900)
    ok, why = bot.layer_allowed(p, 3618.0, "short", -14, "down",
                                100000, True)
    assert not ok and "jeda" in why

def test_lock_trigger_inside_tp_small_atr():
    lv = bot.w75_levels(3620.0, -1, 1.0)
    assert abs(lv["be_trig_px"] - 3620.0) < abs(lv["tp"] - 3620.0)
    assert abs(lv["lock_px"] - 3620.0) < abs(lv["be_trig_px"] - 3620.0)
