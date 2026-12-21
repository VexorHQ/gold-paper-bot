import os, sys, types
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import exness_adapter as ea

class Res:
    def __init__(self, rc): self.retcode = rc
    def __repr__(self): return f"Res({self.retcode})"

class FakeC:
    def __init__(self, modify_rc=10009):
        self.modify_rc = modify_rc; self.calls = []
    def modify_sl_tp(self, symbol, ticket, sl=0, tp=0):
        self.calls.append(("modify", ticket, sl, tp)); return Res(self.modify_rc)
    def close_position(self, symbol, ticket, lots=None, pos_type="BUY"):
        self.calls.append(("close", ticket, lots, pos_type)); return Res(10009)

def leg(be=True):
    return {"side": "short", "entry": 3617.94, "sl": 3617.79,
            "tp": 3616.99, "be": be}

def test_invisible_live_tickets():
    mk = lambda tag, pid, entry: types.SimpleNamespace(
        comment=tag, position_id=pid, entry=entry, price=3617.9, volume=0.1)
    hist = [mk("GS-1", 111, "IN"), mk("GS-2", 222, "IN"),
            mk("", 222, "OUT"), mk("GS-3", 333, "IN")]
    out = ea.invisible_live_tickets(hist, {"GS-1", "GS-2"})
    assert set(out) == {"GS-1"} and out["GS-1"][0] == 111

def test_crossed_lock_closes_profit_market():
    c = FakeC()
    tick = {"bid": 3617.70, "ask": 3617.90, "spread": 0.2}
    msg = ea.push_sltp_or_close_profit(c, "XAUUSDm", leg(), 111,
                                       3617.94, 0.1, tick, "GS-1")
    assert c.calls and c.calls[0][0] == "close", (msg, c.calls)

def test_modify_rejected_in_profit_closes_market():
    c = FakeC(modify_rc=10016)
    tick = {"bid": 3617.40, "ask": 3617.60, "spread": 0.2}
    msg = ea.push_sltp_or_close_profit(c, "XAUUSDm", leg(), 111,
                                       3617.94, 0.1, tick, "GS-1")
    assert [x[0] for x in c.calls] == ["modify", "close"], (msg, c.calls)

def test_modify_ok_no_close():
    c = FakeC()
    tick = {"bid": 3617.40, "ask": 3617.60, "spread": 0.2}
    ea.push_sltp_or_close_profit(c, "XAUUSDm", leg(), 111,
                                 3617.94, 0.1, tick, "GS-1")
    assert [x[0] for x in c.calls] == ["modify"]
    # lock SL pushed is in profit vs fill (short: below entry)
    assert c.calls[0][2] < 3617.94

def test_no_per_cycle_book_reseed():
    src = open(os.path.join(os.path.dirname(__file__), "..",
                            "exness_adapter.py")).read()
    sync_body = src.split("def sync(")[1].split("def _run_bot")[0]
    assert "c.init_trading" not in sync_body
