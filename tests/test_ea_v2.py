import json, os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
os.environ['BOT_SYMBOL'] = 'XAUUSDm'
import bot, ea_v2

def test_v2_levels():
    lv = bot.v2_levels(3600.0, 1, 4.0, 1.0)
    assert abs(lv['sl'] - (3600 - 14)) < 1e-9
    assert abs(lv['tp'] - (3600 + 4.5 * 1.55 * 4)) < 1e-9
    assert lv['time_exit_sec'] == 7200 and lv['trail_mult'] == 0.25
    lv0 = bot.v2_levels(3600.0, -1, 4.0, 0.0)
    assert abs(lv0['tp'] - (3600 - 4.5 * 0.75 * 4)) < 1e-9
    assert lv0['trail_mult'] == 0.55

def test_make_position_v2_lot():
    v2 = {'score': -0.5, 'detail': {'regime': 0.5, 'consensus': -0.6,
          'ridge': 0.01, 'pos60': 0.3, 'vote_score': -6, 'experts': {}}}
    pos = bot.make_position('short', 3600.0, 4.0, -6, 1700000000, v2=v2)
    assert pos['strategy'] == 'ea-pintar-v2' and pos['best'] == 3600.0
    assert pos['units'] == bot.lot_setting() * 100

def test_trailing_ratchet():
    v2 = {'score': 0.5, 'detail': {'regime': 1.0, 'consensus': 0.6,
          'ridge': 0.01, 'pos60': 0.7, 'vote_score': 6, 'experts': {}}}
    pos = bot.make_position('long', 3600.0, 4.0, 6, 1700000000, v2=v2)
    assert bot.arm_profit_lock(pos, 3601.0, 3599.0, armed_ts=1)
    assert abs(pos['sl'] - 3600.45) < 1e-9  # lock floor
    bot.arm_profit_lock(pos, 3610.0, 3605.0, armed_ts=2)
    assert abs(pos['sl'] - 3609.0) < 1e-9  # best - 0.25*atr5
    bot.arm_profit_lock(pos, 3606.0, 3600.0, armed_ts=3)
    assert abs(pos['sl'] - 3609.0) < 1e-9  # never loosens

def test_legacy_fixed_lock():
    pos = bot.make_position('long', 3600.0, 4.0, 6, 1700000000)
    assert 'strategy' not in pos
    bot.arm_profit_lock(pos, 3605.0, 3599.0, armed_ts=1)
    sl = pos['sl']
    assert not bot.arm_profit_lock(pos, 3620.0, 3610.0, armed_ts=2)
    assert pos['sl'] == sl

def test_v2_signal_real_market():
    mk = json.load(open(os.path.join(bot.HERE, 'market.json')))
    now = int(time.time())
    cs = [tuple(c) for c in mk['candles_1m'] if c[0] + 60 <= now]
    m5 = [tuple(c) for c in mk['candles_5m'] if c[0] + 300 <= now]
    if len(cs) < 300:
        return
    sig = bot.v2_signal(cs, m5, now)
    assert sig and sig['side'] in ('long', 'short') and sig['atr5'] > 0

def test_v21_constants_reachable():
    # Old -0.75 was practically unreachable; v2.1 fires at -0.50, age 5m.
    assert ea_v2.INV_THR == 0.50 and ea_v2.INV_BARS == 5
    assert ea_v2.SMOOTH_LAGS == (0, 5, 10, 20)
    assert abs(sum(ea_v2.SMOOTH_WEIGHTS) - 1.0) < 1e-9
    assert ea_v2.PERSIST_BARS == 3

def test_v21_score_smooth_real_market():
    mk = json.load(open(os.path.join(bot.HERE, 'market.json')))
    now = int(time.time())
    cs = [tuple(c) for c in mk['candles_1m'] if c[0] + 60 <= now]
    m5 = [tuple(c) for c in mk['candles_5m'] if c[0] + 300 <= now]
    if len(cs) < 300:
        return
    sig = bot.v2_signal(cs, m5, now)
    det = sig['detail']
    assert det['version'] == 'v2.1' and 'raw_score' in det
    assert set(det['lag_scores']) == {'0', '5', '10', '20'}
    expect = sum(w * det['lag_scores'][str(l)] for l, w in
                 zip(ea_v2.SMOOTH_LAGS, ea_v2.SMOOTH_WEIGHTS))
    assert abs(sig['score'] - expect) < 0.01
    assert isinstance(det['stable'], bool)
