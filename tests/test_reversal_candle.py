import os,sys; sys.path.insert(0,os.path.join(os.path.dirname(__file__),'..'))
import bot

# Junes 23 Dec 2026 21:53 WIB: read the candle that wants to reverse
# so the bot does not open at the peak. Always-open stays; only a
# reversal pattern at the 15m extreme against entry direction holds.

def base(n=20, px=100.0):
    # calm candles, range 1.0, around px
    return [(i*60, px, px+0.5, px-0.5, px) for i in range(n)]

def test_shooting_star_at_peak_blocks_long():
    rows=base()
    rows[-1]=(19*60, 100.0, 103.0, 99.8, 100.2)  # long upper wick, close low in range
    ok,why,pat=bot.reversal_candle_gate(rows,'long')
    assert not ok and 'shooting star' in pat and 'pucuk' in why

def test_bearish_engulfing_at_peak_blocks_long():
    rows=base()
    rows[-2]=(18*60, 100.0, 101.2, 99.9, 101.0)   # bullish body 100->101
    rows[-1]=(19*60, 101.1, 101.3, 99.7, 99.9)    # bearish engulfs it
    ok,why,pat=bot.reversal_candle_gate(rows,'long')
    assert not ok and 'engulfing' in pat

def test_long_upper_doji_at_peak_blocks_long():
    rows=base()
    rows[-1]=(19*60, 100.4, 103.0, 100.0, 100.5)  # tiny body, huge upper wick
    ok,why,pat=bot.reversal_candle_gate(rows,'long')
    assert not ok and pat  # shooting star / doji rejection, either label

def test_evening_star_at_peak_blocks_long():
    rows=base()
    rows[-3]=(17*60, 99.0, 101.1, 98.9, 101.0)    # strong bullish
    rows[-2]=(18*60, 101.2, 101.6, 101.0, 101.3)  # small body at peak
    rows[-1]=(19*60, 101.2, 101.4, 99.6, 99.8)    # bearish below midpoint 100
    ok,why,pat=bot.reversal_candle_gate(rows,'long')
    assert not ok and pat

def test_hammer_at_trough_blocks_short():
    rows=base()
    rows[-1]=(19*60, 100.0, 100.2, 97.0, 99.8)    # long lower wick, close high
    ok,why,pat=bot.reversal_candle_gate(rows,'short')
    assert not ok and 'hammer' in pat and 'dasar' in why

def test_bullish_engulfing_at_trough_blocks_short():
    rows=base()
    rows[-2]=(18*60, 100.0, 100.1, 98.8, 99.0)    # bearish body 100->99
    rows[-1]=(19*60, 98.9, 100.3, 98.7, 100.1)    # bullish engulfs it
    ok,why,pat=bot.reversal_candle_gate(rows,'short')
    assert not ok and 'engulfing' in pat

def test_continuation_candle_at_peak_does_not_block():
    rows=base()
    rows[-1]=(19*60, 100.0, 103.0, 99.9, 102.8)   # strong bullish close at high
    ok,why,pat=bot.reversal_candle_gate(rows,'long')
    assert ok and pat is None

def test_reversal_shape_mid_range_does_not_block():
    rows=base()
    rows[10]=(10*60, 100.0, 110.0, 90.0, 100.0)   # wide range earlier
    rows[-1]=(19*60, 100.0, 101.5, 99.9, 100.1)   # shooting-star shape, mid-range
    ok,why,pat=bot.reversal_candle_gate(rows,'long')
    assert ok and 'pucuk' in why

def test_pullback_clears_gate():
    rows=base()
    rows[-2]=(18*60, 100.0, 103.0, 99.8, 100.2)   # shooting star at peak
    rows[-1]=(19*60, 100.2, 100.4, 99.6, 99.8)    # pulled back, no longer at peak
    ok,why,pat=bot.reversal_candle_gate(rows,'long')
    assert ok

def test_tiny_noise_candle_does_not_block():
    rows=[(i*60,100.0,101.0,99.0,100.0) for i in range(20)]  # range 2.0
    rows[-1]=(19*60, 100.9, 101.2, 100.85, 100.92)            # tiny wick candle at peak
    ok,why,pat=bot.reversal_candle_gate(rows,'long')
    assert ok

def test_gate_is_only_blocker_always_open_unchanged():
    assert bot.REVERSAL_CANDLE_GATE is True
    # weak vote / counter-trend / chase location still pass selective
    # (test_selective_entry flips the flag at import; set it here)
    _old=bot.SELECTIVE_ENTRY; bot.SELECTIVE_ENTRY=False
    try:
        st={'positions':[],'position':None,'trades':[]}
        ok,why,_=bot.selective_entry_ok(base(),'long',2,'down',st=st,now_ts=1000)
        assert ok and why=='selective off'
    finally:
        bot.SELECTIVE_ENTRY=_old
