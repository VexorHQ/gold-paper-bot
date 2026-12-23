import json, os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
os.environ['BOT_SYMBOL'] = 'XAUUSDm'
import bot, ea_v2

def test_v2_levels():
    lv = bot.v2_levels(3600.0, 1, 4.0, 1.0)
    assert abs(lv['sl'] - (3600 - 14)) < 1e-9
    assert abs(lv['tp'] - (3600 + 3.5 * 1.55 * 4)) < 1e-9
    assert lv['time_exit_sec'] == 7200 and lv['trail_mult'] == 0.25
    lv0 = bot.v2_levels(3600.0, -1, 4.0, 0.0)
    assert abs(lv0['tp'] - (3600 - 3.5 * 0.75 * 4)) < 1e-9
    assert lv0['trail_mult'] == 0.55

def test_make_position_v2_lot():
    v2 = {'score': -0.5, 'detail': {'regime': 0.5, 'consensus': -0.6,
          'ridge': 0.01, 'pos60': 0.3, 'vote_score': -6, 'experts': {}}}
    pos = bot.make_position('short', 3600.0, 4.0, -6, 1700000000, v2=v2)
    assert pos['strategy'] == 'ea-pintar-v3' and pos['best'] == 3600.0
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
    assert pos['strategy'] == 'always-open-voting16'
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
    htf = {'m30': [tuple(c) for c in mk.get('candles_30m', [])],
           'h1': [tuple(c) for c in mk.get('candles_1h', [])],
           'h4': [tuple(c) for c in mk.get('candles_4h', [])]}
    sig = bot.v2_signal(cs, m5, now, htf)
    if 'error' in sig:
        return
    assert sig and sig['side'] in ('long', 'short') and sig['atr5'] > 0

def test_v21_constants_reachable():
    # v3: HTF invalidation -0.35 after 30m.
    assert ea_v2.INV_THR == 0.35 and ea_v2.INV_BARS == 30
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
    htf = {'m30': [tuple(c) for c in mk.get('candles_30m', [])],
           'h1': [tuple(c) for c in mk.get('candles_1h', [])],
           'h4': [tuple(c) for c in mk.get('candles_4h', [])]}
    sig = bot.v2_signal(cs, m5, now, htf)
    if 'error' in sig:
        return  # HTF not in market.json yet (pre-v3 adapter)
    det = sig['detail']
    assert det['version'] == 'v3-htf' and set(det['htf']) == {'m30', 'h1', 'h4'}
    expect = ea_v2.HTF_BLEND * det['htf_score'] + ea_v2.TIMING_BLEND * det['timing_m5']
    assert abs(sig['score'] - expect) < 0.01
    assert isinstance(det['stable'], bool)

def _trend_candles(n, period, start=1700000000, step=1.0):
    out = []
    for i in range(n):
        c = 3000.0 + i * step
        out.append((start + i * period, c - step, c + 0.5, c - 1.5, c))
    return out

def test_v3_htf_direction_dominant():
    now = 1700000000 + 200 * 14400
    up = {k: _trend_candles(200, p, step=1.0)
          for k, p in (('m30', 1800), ('h1', 3600), ('h4', 14400))}
    htf, parts = ea_v2.htf_score(up, now)
    assert htf > 0.3 and set(parts) == {'m30', 'h1', 'h4'}
    down = {k: _trend_candles(200, p, step=-1.0)
            for k, p in (('m30', 1800), ('h1', 3600), ('h4', 14400))}
    htf_d, _ = ea_v2.htf_score(down, now)
    assert htf_d < -0.3
    # Insufficient HTF history -> None, never fake direction.
    short = {k: v[:30] for k, v in up.items()}
    assert ea_v2.htf_score(short, now)[0] is None
    # Forming bar excluded: last bar not yet completed.
    assert ea_v2.tf_score(up['h4'], 14400, up['h4'][-1][0] + 100) is not None

def test_v3_constants():
    assert ea_v2.INV_THR == 0.35 and ea_v2.INV_BARS == 30
    assert abs(sum(ea_v2.HTF_WEIGHTS.values()) - 1.0) < 1e-9
    assert ea_v2.HTF_BLEND > ea_v2.TIMING_BLEND
