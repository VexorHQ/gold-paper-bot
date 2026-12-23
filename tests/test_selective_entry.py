import bot

def cs(px):
    # 60 bars range 90..110, last close px
    rows=[(i*60,100,110,90,100) for i in range(59)]
    rows.append((59*60,px,110,90,px)); return rows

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
