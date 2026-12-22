import os,sys
sys.path.insert(0,os.path.join(os.path.dirname(__file__),'..'))
os.environ['BOT_SYMBOL']='XAUUSDm'
import bot
def test_levels_exact():
    lv=bot.payoff21_levels(3600.0,1,4.0)
    assert lv['sl']==3592.0 and lv['tp']==3616.0
    assert lv['be_trig_px']==3608.0 and lv['time_exit_sec']==36000
    lv=bot.payoff21_levels(3600.0,-1,4.0)
    assert lv['sl']==3608.0 and lv['tp']==3584.0 and lv['be_trig_px']==3592.0
def test_position_strategy():
    pos=bot.make_position('long',3600.0,4.0,0,1700000000,payoff={'regime':'trend_up'})
    assert pos['strategy']=='payoff-21des' and 'trail_mult' not in pos
