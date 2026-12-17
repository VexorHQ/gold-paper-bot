#!/usr/bin/env python3
"""Gold Scalper <-> Exness MT5 demo via mt5direct (pure-Python MT5
WebSocket client to {code}.exwebterm.com WSS/443). No third-party API.

Modes:
  dry   connect + login + read account/symbol/positions, no orders.
        With MT5_PASSWORD env set, saves a token session (0600, never
        the password) so later runs need no password.
  sync  mirror paper bot state.json position onto the demo account:
        open when paper opens (risk 0.5% equity target, but Junes
        17 Dec 2026: ignore the risk cap for demo — always allow the
        0.01 min lot even if it exceeds the budget), close when paper
        closes, move SL to
        breakeven when paper does. Idempotent: checks real positions
        first, comment tag GS-<opened_ts> prevents duplicates.
        Requires EXNESS_LIVE_ORDERS=1 (Junes ACC 17 Dec 2026).

VM egress is proxy-only: websocket goes through local forwarder
127.0.0.1:18080 (~/workspace/mt5-exness/proxy_fwd.py) when reachable.
"""
import json, os, socket, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.environ.get("MT5_SERVER", "Exness-MT5Trial7")
LOGIN = os.environ.get("MT5_LOGIN", "")
SYMBOL = os.environ.get("MT5_SYMBOL", "XAUUSDm")
SESSION = os.path.join(HERE, ".exness-session.json")
STATE = os.path.join(HERE, "state.json")
EXNESS_STATUS = os.path.join(HERE, "exness.json")
MARKET = os.path.join(HERE, "market.json")
RISK_PCT = 0.005


def _patch_proxy():
    try:
        s = socket.create_connection(("127.0.0.1", 18080), timeout=2)
        s.close()
    except OSError:
        return False
    from mt5direct.transport.websocket import WebSocketTransport
    orig = WebSocketTransport.open
    if getattr(orig, "_gs_proxy", False):
        return True
    import ssl, websocket
    from mt5direct.transport.websocket import parse_dtoken_cookie, enable_keepalive

    def open_proxy(self, timeout=15, cookie=None):
        sslopt = {'cert_reqs': ssl.CERT_REQUIRED} if self.verify_ssl else \
            {'cert_reqs': ssl.CERT_NONE, 'check_hostname': False}
        self._ws = websocket.WebSocket(sslopt=sslopt)
        kw = {'timeout': timeout, 'http_proxy_host': '127.0.0.1',
              'http_proxy_port': 18080, 'proxy_type': 'http'}
        if cookie:
            kw['cookie'] = cookie
        self._ws.connect(self.url, **kw)
        enable_keepalive(self._ws.sock)
        self.cookie = parse_dtoken_cookie(self._ws.getheaders()) or cookie
    open_proxy._gs_proxy = True
    WebSocketTransport.open = open_proxy
    return True


def connect():
    _patch_proxy()
    from mt5direct import MT5Client
    pw = os.environ.get("MT5_PASSWORD", "")
    if pw and LOGIN:
        c = MT5Client.from_server(SERVER)
        c.connect()
        c.login(int(LOGIN), pw)
        try:
            c.save_session(SESSION)
            os.chmod(SESSION, 0o600)
        except Exception as e:
            print("save_session failed:", e)
        return c
    if os.path.exists(SESSION):
        return MT5Client.resume(SESSION)
    raise SystemExit("no MT5_PASSWORD env and no saved session")


def info(c):
    acc = c.get_account_summary()
    out = {"server": SERVER, "balance": acc.account.balance,
           "currency": acc.account.currency, "equity": acc.equity,
           "free_margin": acc.free_margin}
    try:
        c.get_symbols()
        c.subscribe_by_name(SYMBOL)
        time.sleep(2)
        si = c.get_symbol_info(SYMBOL)[SYMBOL]
        out["symbol"] = {"name": si.name, "contract_size": si.contract_size,
                         "volume_min": si.volume_min, "digits": si.digits}
        out["last_candle_close"] = c.get_candles(SYMBOL, "M1", 1)[-1].close
    except Exception as e:
        out["symbol_error"] = str(e)
    out["positions"] = len(c.get_positions())
    return out


def lots_for(c, equity, dist, fx=16700.0):
    """Equity IDR; XAUUSDm 1 lot=100oz, $1 move=$100/lot=fx*100 IDR.
    Junes 17 Dec 2026 "Abaikan risk": demo entry is always allowed at
    the 0.01 min lot, even when that exceeds the 0.5% risk budget."""
    budget = equity * RISK_PCT
    raw = budget / (dist * 100.0 * fx)
    lots = int(raw / 0.01) * 0.01
    return round(max(lots, 0.01), 2), budget


def write_status(c, result):
    """Publish-safe demo status for dashboard. Never credentials/tokens."""
    try:
        acc = c.get_account_summary()
        positions = c.get_positions()
        status = {
            "connected": True,
            "server": SERVER,
            "symbol": SYMBOL,
            "balance": acc.account.balance,
            "equity": acc.equity,
            "free_margin": acc.free_margin,
            "currency": acc.account.currency,
            "positions": len(positions),
            "last_sync": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "mode": result.get("mode"),
            "events": result.get("events", []),
        }
    except Exception as e:
        status = {
            "connected": False,
            "server": SERVER,
            "symbol": SYMBOL,
            "last_sync": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "mode": result.get("mode"),
            "events": result.get("events", []),
            "error": str(e)[:200],
        }
    tmp = EXNESS_STATUS + ".tmp"
    with open(tmp, "w") as f:
        json.dump(status, f)
    os.replace(tmp, EXNESS_STATUS)
    return status


def feed(c):
    """Latest Exness data -> market.json (bot signal source) + status."""
    c.get_symbols(); c.subscribe_by_name(SYMBOL); time.sleep(2)
    def conv(cs): return [[int(x.time), x.open, x.high, x.low, x.close] for x in cs]
    m1 = conv(c.get_candles(SYMBOL, "M1", 300))
    m5 = conv(c.get_candles(SYMBOL, "M5", 288))
    acc = c.get_account_summary()
    data = {"ts": int(time.time()), "source": "Exness XAUUSDm",
            "price": m1[-1][4] if m1 else None, "candles_1m": m1,
            "candles_5m": m5, "balance": acc.account.balance,
            "equity": acc.equity, "currency": acc.account.currency}
    tmp = MARKET + ".tmp"
    with open(tmp, "w") as f: json.dump(data, f)
    os.replace(tmp, MARKET)
    return {"mode": "feed", "price": data["price"],
            "balance": data["balance"], "bars_1m": len(m1)}


def sync(c):
    if os.environ.get("EXNESS_LIVE_ORDERS") != "1":
        return {"mode": "sync-blocked", "reason": "EXNESS_LIVE_ORDERS != 1"}
    with open(STATE) as f:
        st = json.load(f)
    paper = st.get("position")
    real = [p for p in c.get_positions()
            if SYMBOL in str(getattr(p, "symbol", "")) or SYMBOL in str(p)]
    events = []
    if paper and not real:
        dist = paper["risk_dist"]
        lots, budget = lots_for(c, st["equity"], dist, st.get("fx_usdidr", 16700.0))
        tag = f"GS-{int(paper['opened'])}"
        fn = c.buy if paper["side"] == "long" else c.sell
        res = fn(SYMBOL, lots, sl=round(paper["sl"], 2),
                 tp=round(paper["tp"], 2), comment=tag)
        events.append(f"opened demo {paper['side']} {lots} lot sl {paper['sl']:.2f} tp {paper['tp']:.2f} (risk cap ignored per Junes, budget Rp{budget:,.0f}): {res}")
    elif paper and real:
        p = real[0]
        if paper.get("be"):
            try:
                c.modify_sl_tp(SYMBOL, p.ticket, sl=round(paper["sl"], 2),
                               tp=round(paper["tp"], 2))
                events.append("breakeven SL synced")
            except Exception as e:
                events.append(f"be sync failed: {e}")
        else:
            events.append("demo position already open, in sync")
    elif not paper and real:
        for p in real:
            res = c.close_position(SYMBOL, p.ticket,
                                   pos_type=getattr(p, "type", "BUY") or "BUY")
            events.append(f"closed demo ticket {p.ticket}: {res}")
    else:
        events.append("flat both sides")
    return {"mode": "sync-live-demo", "events": events,
            "paper_position": paper["side"] if paper else None,
            "real_positions": len(real)}


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "dry"
    c = connect()
    try:
        c.init_trading()
    except Exception as e:
        print("init_trading:", e)
    if mode == "all":
        import subprocess
        f = feed(c)
        bot = subprocess.run([sys.executable, os.path.join(HERE, "bot.py")],
                             capture_output=True, text=True, timeout=60)
        result = sync(c)
        result["feed"] = f; result["bot"] = bot.stdout.strip()[-300:]
        result["status"] = write_status(c, result)
        print(json.dumps(result, default=str))
    elif mode == "feed":
        result = feed(c); write_status(c, {"mode": "feed", "events": ["data Exness terbaru"]})
        print(json.dumps(result, default=str))
    elif mode == "sync":
        result = sync(c)
        result["status"] = write_status(c, result)
        print(json.dumps(result, default=str))
    else:
        result = {"mode": "dry", **info(c)}
        write_status(c, {"mode": "dry", "events": ["dry-run connected"]})
        print(json.dumps(result, default=str))
    try:
        c.logout()
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
