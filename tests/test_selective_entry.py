import os,sys; sys.path.insert(0,os.path.join(os.path.dirname(__file__),'..'))
import bot
import pytest

@pytest.fixture(autouse=True)
def _selective_on_for_legacy_tests():
    bot.SELECTIVE_ENTRY=True
    yield
    bot.SELECTIVE_ENTRY=DEFAULT_SELECTIVE_ENTRY

# Junes 23 Dec 2026 21:14 WIB restored always-open, so selective is
# OFF by default. Legacy gate unit tests below opt back in explicitly.
DEFAULT_SELECTIVE_ENTRY = bot.SELECTIVE_ENTRY

def cs(px):
    # 60 bars range 90..110, last close px
    rows=[(i*60,100,110,90,100) for i in range(59)]
    rows.append((59*60,px,110,90,px)); return rows

def test_always_open_is_default_and_bypasses_selective_gate():
    assert DEFAULT_SELECTIVE_ENTRY is False
    bot.SELECTIVE_ENTRY = False
    try:
        st={'positions':[],'position':None,'trades':[],'cooldown_until':9999999999}
        # Counter-trend, weak vote, chase location and an old cooldown
        # timestamp must not hold a flat always-open entry.
        ok,why,_=bot.selective_entry_ok(cs(108),'long',2,'down',st=st,now_ts=1000)
        assert ok and why == 'selective off'
    finally:
        bot.SELECTIVE_ENTRY = DEFAULT_SELECTIVE_ENTRY

def test_counter_trend_blocked():
    ok,why,_=bot.selective_entry_ok(cs(100),'short',-8,'up')
    assert not ok and 'melawan' in why
def test_weak_vote_blocked():
    assert not bot.selective_entry_ok(cs(100),'long',6,'up')[0]
def test_chase_blocked():
    assert not bot.selective_entry_ok(cs(108),'long',12,'up')[0]
    assert not bot.selective_entry_ok(cs(92),'short',-12,'down')[0]
def test_pass():
    assert bot.selective_entry_ok(cs(100),'long',8,'flat')[0]
    assert bot.selective_entry_ok(cs(100),'short',-10,'down')[0]

def test_pos60_tightened():
    assert bot.selective_entry_ok(cs(104),'long',12,'up')[0]      # pos60 0.70 boundary
    assert not bot.selective_entry_ok(cs(105),'long',12,'up')[0]  # 0.75 chase (old 0.85 allowed)
    assert bot.selective_entry_ok(cs(96),'short',-12,'down')[0]   # pos60 0.30 boundary
    assert not bot.selective_entry_ok(cs(95),'short',-12,'down')[0]

def test_ret60_chase_blocked():
    rows=[(i*60,100,115,85,100) for i in range(60)]
    rows.append((60*60,105,115,85,105))  # +5 in 60m, atr5=2 -> 2.5xATR5, pos60 0.67
    ok,why,_=bot.selective_entry_ok(rows,'long',12,'up',atr5=2.0)
    assert not ok and '60m' in why
    rows[-1]=(60*60,103,115,85,103)      # +3 -> 1.5xATR5, pos60 0.60 -> lolos
    assert bot.selective_entry_ok(rows,'long',12,'up',atr5=2.0)[0]

def test_cooldown_and_stable():
    st={'positions':[],'position':None,'trades':[],'cooldown_until':2000}
    ok,why,_=bot.selective_entry_ok(cs(100),'long',12,'up',st=st,now_ts=1500)
    assert not ok and 'cooldown' in why
    # stability accumulates during cooldown, entry at cooldown end if stable>=4m
    bot.selective_entry_ok(cs(100),'long',12,'up',st=st,now_ts=1620)
    bot.selective_entry_ok(cs(100),'long',12,'up',st=st,now_ts=1740)
    bot.selective_entry_ok(cs(100),'long',12,'up',st=st,now_ts=1860)
    bot.selective_entry_ok(cs(100),'long',12,'up',st=st,now_ts=1980)
    ok,why,_=bot.selective_entry_ok(cs(100),'long',12,'up',st=st,now_ts=2000)
    assert ok, why

def test_stable_required_and_flip_resets():
    st={'positions':[],'position':None,'trades':[]}
    ok,why,_=bot.selective_entry_ok(cs(100),'long',12,'up',st=st,now_ts=1000)
    assert not ok and 'stabil' in why
    bot.selective_entry_ok(cs(100),'long',12,'up',st=st,now_ts=1120)
    ok,why,_=bot.selective_entry_ok(cs(100),'long',12,'up',st=st,now_ts=1239)
    assert not ok and 'stabil' in why
    assert bot.selective_entry_ok(cs(100),'long',12,'up',st=st,now_ts=1240)[0]
    # flip direction restarts stability from zero
    ok,why,_=bot.selective_entry_ok(cs(100),'short',-12,'down',st=st,now_ts=1300)
    assert not ok and 'stabil 0/' in why
    # weak vote clears stability
    bot.selective_entry_ok(cs(100),'short',-4,'down',st=st,now_ts=1360)
    assert 'selective_stable' not in st

def test_cooldown_derived_from_last_loss_trade():
    from datetime import datetime, timezone
    closed=datetime.fromtimestamp(1000,timezone.utc).isoformat()
    st={'positions':[],'position':None,
        'trades':[{'layers':[],'pnl':-5000,'closed':closed,'reason':'MT5-closed'}]}
    ok,why,_=bot.selective_entry_ok(cs(100),'long',12,'up',st=st,now_ts=1100)
    assert not ok and 'cooldown' in why

def _m5_series(step, n_m15=260):
    # 3 M5 bars per M15 bucket; M15 close rises/falls by step.
    rows=[]
    for b in range(n_m15):
        base=1000+b*step
        for j in range(3):
            px=base+step*(j-2)/3
            rows.append(((b*3+j)*300,px,px+0.1,px-0.1,px))
    return rows

def test_trend_m15_up_down_flat():
    up=_m5_series(1.0); t=260*900; cl=1000+260
    assert bot.trend_m15_at(up,t,cl)=='up'
    down=_m5_series(-1.0)
    assert bot.trend_m15_at(down,t,1000-260)=='down'
    flat=_m5_series(0.0)
    assert bot.trend_m15_at(flat,t,1000)=='flat'

def test_trend_m15_no_future_leak_and_gold_uses_m15():
    up=_m5_series(1.0); t=260*900
    # A crashing M5 bar later inside the forming M15 bucket must not
    # be read when evaluating at the bucket start.
    poisoned=up+[(t+600,1,1,1,1)]
    assert bot.m15_closes_at(poisoned,t,1260)==bot.m15_closes_at(up,t,1260)
    assert bot.TREND_TF=='M15'  # default symbol XAUUSDm
    assert bot.trend_for_symbol(up,t,1260)=='up'
    ok,why,_=bot.selective_entry_ok(cs(100),'short',-12,'up')
    assert not ok and 'tren M15' in why
