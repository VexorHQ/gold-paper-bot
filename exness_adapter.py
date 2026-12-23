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
import json, os, socket, sys, threading, time

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.environ.get("MT5_SERVER", "Exness-MT5Trial7")
LOGIN = os.environ.get("MT5_LOGIN", "")
SYMBOL = os.environ.get("MT5_SYMBOL", "XAUUSDm")
# Multi-pair: gold + BTC run in one adapter cycle (one MT5 connection,
# one status write) so neither overwrites the other's state/dashboard.
PAIRS = [
    {"symbol": "XAUUSDm", "state": "state.json", "market": "market.json", "prefix": "GS-"},
    {"symbol": "BTCUSDm", "state": "state_btc.json", "market": "market_btc.json", "prefix": "GB-"},
]
SESSION = os.path.join(HERE, ".exness-session.json")
STATE = os.path.join(HERE, "state.json")
EXNESS_STATUS = os.path.join(HERE, "exness.json")
MARKET = os.path.join(HERE, "market.json")
RISK_PCT = 0.005

# Daemon mode (22 Dec 2026, Junes: "perbaiki lagi" delay/akurasi):
# one persistent MT5 connection instead of reconnect+login+init every
# cycle (~7s of the ~25-35s cycle), a persistent tick listener feeding
# a cache instead of subscribe/wait/stop per capture_tick call, candle
# cache merged incrementally instead of re-fetching 1000 M1 + 1000 M5
# bars per pair per cycle, and inactive pairs (not selected, flat on
# paper AND MT5) skipped entirely. One-shot modes keep old behaviour.
DAEMON = False
_TICK_CACHE = {}          # symbol -> (receipt_ts, tick dict)
_TICK_LOCK = threading.Lock()
_CANDLE_CACHE = {}        # symbol -> {"m1": [...], "m5": [...], "ts": t}
_ACC_CACHE = {"ts": 0.0, "acc": None}
# Ghost book entries: with a persistent connection the position book
# keeps showing tickets the server already closed (close returns
# DONE / 10036 yet the ticket stays on the book for many cycles).
# One-shot mode hid this by reconnecting; the daemon must remember
# confirmed-closed tickets and filter them everywhere, or every
# cycle re-closes ghosts (~10s sync) and the dashboard shows phantom
# "layers". Recent opens likewise guard against duplicate opens
# while a just-opened leg is not on the book yet.
_GHOST_TICKETS = set()
_RECENT_OPENS = {}        # tag -> ts of successful open order
_HIST_CACHE = {"ts": 0.0, "raw": None}
# Tags ever opened successfully, persisted across daemon restarts.
# A tag is unique per paper entry/layer, so a successful open must
# NEVER be repeated: book lag >25s (and daemon restarts losing the
# in-memory guard) reopened the same tag 2-12x live (22 Dec audit:
# 186 opens, 132 unique tags). If MT5 later closes it, anti-resurrect
# closes the paper leg instead of reopening.
_OPENED_TAGS_FILE = os.path.join(HERE, ".opened-tags.json")
try:
    _OPENED_TAGS = set(json.load(open(_OPENED_TAGS_FILE)))
except Exception:
    _OPENED_TAGS = set()


def _record_opened_tag(tag):
    if tag in _OPENED_TAGS:
        return
    _OPENED_TAGS.add(tag)
    try:
        keep = sorted(_OPENED_TAGS)[-2000:]
        tmp = _OPENED_TAGS_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(keep, f)
        os.replace(tmp, _OPENED_TAGS_FILE)
    except Exception:
        pass


def clamp_sltp(side, sl, tp, tick):
    """Broker-valid SL/TP vs current tick (INVALID_SLTP 10016 live:
    profit-layer SL sat inside spread of market). Minimal clamp to
    0.06 beyond the exit-side quote; distances otherwise preserved."""
    sl, tp = round(float(sl), 2), round(float(tp), 2)
    if not tick:
        return sl, tp
    bid, ask = float(tick["bid"]), float(tick["ask"])
    if side == "long":
        sl = min(sl, round(bid - 0.06, 2))
        tp = max(tp, round(ask + 0.06, 2))
    else:
        sl = max(sl, round(ask + 0.06, 2))
        tp = min(tp, round(bid - 0.06, 2))
    return sl, tp


def live_positions(c):
    return [p for p in c.get_positions()
            if getattr(p, "ticket", None) not in _GHOST_TICKETS]


def _cache_tick(t):
    sym = getattr(t, "symbol", "")
    if not sym or not getattr(t, "bid", None):
        return
    with _TICK_LOCK:
        _TICK_CACHE[sym] = (time.time(), {
            "bid": t.bid, "ask": t.ask, "last": t.last,
            "spread": round(t.ask - t.bid, 3),
            "timestamp": t.timestamp or int(time.time())})


def cached_tick(symbol, max_age=2.5):
    with _TICK_LOCK:
        hit = _TICK_CACHE.get(symbol)
    if hit and time.time() - hit[0] <= max_age:
        return dict(hit[1])
    return None


def merge_candles(old, new, cap=1000):
    """Merge fetched bars into the cache by bar time: the forming bar
    is replaced by its fresher version, closed bars are immutable, so
    incremental fetch is exactly as accurate as a full re-fetch."""
    by_time = {int(c[0]): c for c in old or []}
    for c in new or []:
        by_time[int(c[0])] = c
    return [by_time[t] for t in sorted(by_time)][-cap:]


def pair_active(selection, symbol, paper_count, mt5_count, pending=0):
    """A pair needs feed/bot/sync when it is selected for entries, or
    when it still holds a paper/MT5 position to manage, or a queued
    replacement entry. Flat + unselected = pure delay, skip it."""
    sel = {"xau": "XAUUSDm", "btc": "BTCUSDm"}.get(selection)
    return (sel is None or sel == symbol or paper_count > 0
            or mt5_count > 0 or pending > 0)


def mt5_lock_sl(leg, price_open, spread=0.2):
    """Profit-lock SL for the MT5 leg. Paper lock is only ~0.15pt
    (0.05xATR5) beyond paper entry -- less than spread + entry
    slippage paper->MT5 -- so the lock SL landed BELOW the MT5 fill
    and a paper-profit lock closed at a real loss on MT5 (verified
    22 Dec: [sl 3618.80] net -Rp77rb). Clamp an armed lock to at
    least a small profit beyond the actual MT5 entry."""
    want = round(leg["sl"], 2)
    if not leg.get("be") or not price_open:
        return want
    # Floor above spread+slippage (team audit 22 Dec 21:40 WIB):
    # 0.10 floor sat under the 0.20 spread, so a "locked profit"
    # routinely filled as a loss. Minimum locked profit 0.35pt.
    buf = max(0.35, (spread or 0.2) * 1.75)
    if leg["side"] == "long":
        return round(max(want, price_open + buf), 2)
    return round(min(want, price_open - buf), 2)


def invisible_live_tickets(hist_raw, tags):
    """tag -> (position_id, in_deal) for legs opened on MT5 (IN deal)
    with no OUT deal yet. The position BOOK can be empty while these
    legs are live on the server (22 Dec 02:26 WIB: 4 opens DONE,
    book 0, equity frozen) — sync then never pushed the profit-lock
    SL, so profit legs stayed open on the wide original SL and only
    the minus SL ever closed them. History is the fallback truth."""
    out = {}
    closed_ids = {d.position_id for d in hist_raw or []
                  if getattr(d, "entry", "") == "OUT"}
    for d in hist_raw or []:
        tag = getattr(d, "comment", "")
        if (tag in tags and getattr(d, "entry", "") == "IN"
                and d.position_id not in closed_ids):
            out[tag] = (d.position_id, d)
    return out


def queue_replacement_for_base_close(st, reason):
    """Revert 22 Dec 2026: no replacement queue. Single-position
    method reopens only when flat, in the same cycle."""
    st["pending_next_entries"] = 0
    return False


def crossed_tp(leg, tick):
    """Exit-side quote at/past TP. Checked EVERY sync cycle, even
    when book SL/TP already equals paper: gating the check on an
    SL/TP diff left large-profit legs open when MT5 TP did not
    fire (book ghost / stale TP) — 'profit gede dibiarkan'."""
    if not tick or leg.get("tp") is None:
        return False
    d = 1 if leg["side"] == "long" else -1
    px = tick["bid"] if d > 0 else tick["ask"]
    return (px - float(leg["tp"])) * d >= 0


def verify_sltp(c, ticket, want_sl, want_tp, tries=3):
    """Read-back: True book carries wanted SL/TP, False book shows
    the ticket with different SL/TP, None ticket not on book /
    read unavailable (invisible-leg case: cannot verify, do not
    punish)."""
    seen = False
    for i in range(tries):
        try:
            book = live_positions(c)
        except Exception:
            return None
        for q in book:
            if getattr(q, "ticket", None) == ticket:
                seen = True
                if (abs((q.sl or 0) - want_sl) <= 0.011
                        and abs((q.tp or 0) - want_tp) <= 0.011):
                    return True
        if i < tries - 1:
            time.sleep(0.3)
    return False if seen else None


def push_sltp_or_close_profit(c, symbol, leg, ticket, price_open,
                              volume, tick, tag):
    """Push paper SL/TP (incl. armed profit-lock) to an MT5 leg by
    ticket, book visibility irrelevant. If price already crossed the
    TP or the armed lock, or broker rejects the modify while the leg
    is in profit, CLOSE at market instead of leaving the profit leg
    on the wide original SL ('minus di-close, profit tidak')."""
    d = 1 if leg["side"] == "long" else -1
    want_sl = mt5_lock_sl(leg, price_open,
                          (tick or {}).get("spread", 0.2))
    want_tp = round(leg["tp"], 2)
    px = None
    if tick:
        px = tick["bid"] if d > 0 else tick["ask"]
    in_profit = bool(px and price_open
                     and (px - float(price_open)) * d > 0)
    crossed_tp_ = crossed_tp(leg, tick)
    crossed_lock = bool(px and leg.get("be")
                        and (px - want_sl) * d <= 0)
    if crossed_tp_ or crossed_lock:
        res = c.close_position(symbol, ticket, lots=volume,
                               pos_type="BUY" if d > 0 else "SELL")
        if retcode_ok(res) or getattr(res, "retcode", None) == 10036:
            _GHOST_TICKETS.add(ticket)
            return f"profit leg ditutup market {tag} (lewat TP/lock): {res}"
        return f"profit leg close GAGAL {tag}: {res}"
    # Read-back verification (team audit 22 Dec 21:40 WIB): modify
    # retcode-ok was trusted blindly, yet the book repeatedly kept
    # the wide original SL (lock existed in paper only, ~68% of
    # detailed gross loss). Verify the book actually carries the
    # wanted SL/TP, retry the modify, and if it still does not
    # stick while profit/lock is at stake, close at market.
    res = None
    for attempt in range(3):
        res = c.modify_sl_tp(symbol, ticket, sl=want_sl, tp=want_tp)
        if getattr(res, "retcode", None) == 10036:
            _GHOST_TICKETS.add(ticket)
            return f"sl/tp sync {tag}: sudah tertutup di MT5 (10036)"
        if not retcode_ok(res):
            break
        verified = verify_sltp(c, ticket, want_sl, want_tp)
        if verified is True:
            return f"SL/TP synced+verified {tag}"
        if verified is None:
            return f"SL/TP synced {tag} (read-back tak tersedia: buku kosong)"
        if attempt < 2:
            time.sleep(0.3)
    else:
        res = res  # verified mismatch after retries
    if retcode_ok(res):
        # Modify accepted but book never showed the wanted SL/TP.
        if in_profit or leg.get("be"):
            cres = c.close_position(symbol, ticket, lots=volume,
                                    pos_type="BUY" if d > 0 else "SELL")
            if retcode_ok(cres) or getattr(cres, "retcode", None) == 10036:
                _GHOST_TICKETS.add(ticket)
                return (f"modify tak terverifikasi 3x {tag}; profit/lock "
                        f"ditutup market: {cres}")
            return f"modify tak terverifikasi+close GAGAL {tag}: {cres}"
        return f"sl/tp sync FAILED {tag}: modify ok tapi buku tak berubah"
    if in_profit:
        cres = c.close_position(symbol, ticket, lots=volume,
                                pos_type="BUY" if d > 0 else "SELL")
        if retcode_ok(cres) or getattr(cres, "retcode", None) == 10036:
            _GHOST_TICKETS.add(ticket)
            return (f"modify ditolak {tag} ({res}); profit ditutup "
                    f"market: {cres}")
        return f"modify+close profit GAGAL {tag}: {res} / {cres}"
    return f"sl/tp sync FAILED {tag}: {res}"


def history_cache_ok(prev, balance, cur_tickets, cache_age):
    """Reuse cached deals while nothing closed: an OPEN adds a ticket
    but cannot change deal history, so only a disappeared ticket, a
    balance change, or a stale cache forces the slow history fetch."""
    prev_deals = prev.get("deals") or []
    prev_tickets = {d.get("ticket")
                    for d in prev.get("positions_detail") or []}
    return bool(prev_deals
                and (prev.get("history_stats") or {}).get("by_symbol")
                and all("net_profit" in d for d in prev_deals)
                and prev.get("balance") == balance
                and prev_tickets <= set(cur_tickets)
                and cache_age < 300)



def account_summary(c, tries=4):
    """get_account_summary() intermittently returns None (17 Dec 21:20 WIB:
    status snapshot froze with sync_error 'NoneType' has no 'account',
    dashboard account numbers stopped updating). Retry before failing."""
    if DAEMON and _ACC_CACHE["acc"] is not None \
            and time.time() - _ACC_CACHE["ts"] < 1.5:
        return _ACC_CACHE["acc"]
    acc = None
    for i in range(tries):
        acc = c.get_account_summary()
        if acc is not None and getattr(acc, "account", None) is not None:
            _ACC_CACHE.update(ts=time.time(), acc=acc)
            return acc
        time.sleep(0.5 * (i + 1))
    raise RuntimeError("account summary unavailable after retries")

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


def masked_login():
    """Publish-safe masked MT5 login from the local session file.
    Only the last 3 digits ever leave this machine; never token/password."""
    try:
        login = str(json.load(open(SESSION)).get("login") or "")
        return ("•••" + login[-3:]) if len(login) >= 3 else None
    except Exception:
        return None


def login_with_password(server, login, password):
    """One-time MT5 login. Password is used in memory only, never
    written to disk/log; only the mt5direct session token is saved
    (0600, gitignored). Caller must clear its password reference."""
    _patch_proxy()
    from mt5direct import MT5Client
    c = MT5Client.from_server(server)
    c.connect()
    c.login(int(login), password)
    c.save_session(SESSION)
    os.chmod(SESSION, 0o600)
    return c


def connect():
    _patch_proxy()
    from mt5direct import MT5Client
    pw = os.environ.get("MT5_PASSWORD", "")
    if pw and LOGIN:
        return login_with_password(SERVER, LOGIN, pw)
    if os.path.exists(SESSION):
        # Saved session host is None (mt5direct save_session drops it),
        # so every resume re-runs host discovery, which fails
        # intermittently (51 ServerNotFound tracebacks in ~2h of log,
        # 18 Dec 2026) and skips a whole sync cycle. Retry briefly:
        # the failure is transient DNS/proxy, next attempt succeeds.
        last = None
        for i in range(3):
            try:
                return MT5Client.resume(SESSION)
            except Exception as e:
                last = e
                time.sleep(1.0 * (i + 1))
        raise last
    raise SystemExit("no MT5_PASSWORD env and no saved session")


def info(c):
    acc = account_summary(c)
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


def retcode_ok(res):
    """MT5 trade retcodes: 10008 placed, 10009 done, 10010 partial.
    Anything else (e.g. 10036 INVALID_ORDER seen live) is a failure,
    even when no exception was raised."""
    rc = getattr(res, "retcode", None)
    return rc in (10008, 10009, 10010)

def lots_for(c, equity, dist, fx=16700.0):
    """Equity IDR; XAUUSDm 1 lot=100oz, $1 move=$100/lot=fx*100 IDR.
    Junes 17 Dec 2026 "Abaikan risk": demo entry is always allowed at
    the 0.01 min lot, even when that exceeds the 0.5% risk budget."""
    budget = equity * RISK_PCT
    try:
        lot = round(float(json.load(open(os.path.join(HERE, "lot.json")))["lot"]), 2)
        if 0.01 <= lot <= 1.00:
            return lot, budget
    except Exception:
        pass
    return 0.01, budget


def capture_tick(c, wait=3.0, symbol=None):
    symbol = symbol or SYMBOL
    """Latest MT5 tick (bid/ask) for SYMBOL, straight from Exness."""
    hit = cached_tick(symbol)
    if hit:
        return hit
    if DAEMON:
        # Persistent listener is running: poll its cache instead of
        # starting/stopping a second listener on the same client.
        deadline = time.time() + wait
        while time.time() < deadline:
            time.sleep(0.05)
            hit = cached_tick(symbol)
            if hit:
                return hit
        return cached_tick(symbol, max_age=10.0)
    ticks = []
    def on_tick(t):
        if getattr(t, "symbol", "") == symbol:
            ticks.append(t)
    try:
        c.get_symbols(); c.subscribe_by_name(symbol)
        c.on_tick(on_tick); c.start_tick_listener()
        deadline = time.time() + wait
        while time.time() < deadline and not ticks:
            time.sleep(0.1)
    except Exception:
        pass
    finally:
        try: c.stop_tick_listener()
        except Exception: pass
    if not ticks:
        return None
    t = ticks[-1]
    return {"bid": t.bid, "ask": t.ask, "last": t.last,
            "spread": round(t.ask - t.bid, 3),
            "timestamp": t.timestamp or int(time.time())}


def position_detail(p):
    return {"ticket": p.ticket, "symbol": p.symbol, "type": p.type,
            "volume": p.volume, "price_open": p.price_open,
            "price_current": p.price_current, "sl": p.sl, "tp": p.tp,
            "profit": p.profit, "margin": 0.0,
            "contract_size": getattr(p, "contract_size", 100),
            "time_open": p.time_open, "comment": p.comment}


def fetch_history(c, tries=3):
    """Deal history with retry. The FIRST get_history() after a candles
    request in the same connection returns an empty list (verified
    17 Dec 2026: feed -> hist 0 deals, immediate retry -> 63 deals).
    That one bug blanked the dashboard history AND broke the sync
    anti-resurrect check, reopening closed trades (same GS tag opened
    2-3x, two opposite positions)."""
    hist = None
    for i in range(tries):
        try:
            hist = c.get_history()
        except Exception:
            hist = None
        raw = hist[0] if isinstance(hist, tuple) else hist
        if raw:
            return hist
        if i < tries - 1:
            time.sleep(0.3)
    return hist


def build_history(raw_deals):
    """One row per closed POSITION, net profit/loss for the position.

    Two ways the raw OUT deals mislead (Junes 17 Dec 2026, first
    "history inaccurate", then "yang tidak akurat jumlah profit/los
    nya"):
    1. An OUT deal's action is the CLOSING side (a closed SELL shows
       as BUY) and its price is the close price — type/open price/
       open time must come from the IN deal of the same position_id.
    2. A position closed in stages has several OUT deals (verified
       live: one SELL 0.05 closed as 5x 0.01 chunks, one BUY 0.03 as
       0.01+0.02). One row per OUT deal showed each chunk's partial
       profit as if it were the position's result, so the amounts
       disagreed with the position P/L in MT5. Aggregate all OUT
       deals of a position_id: net_profit = sum of OUT profits,
       volume = sum of OUT volumes, close price = volume-weighted
       average. Sum of all rows' net_profit + deposits == balance
       exactly (no hidden commission/swap fields on this account:
       verified 5,000,000 - 1,067,285.21 = 3,932,714.79 balance).
    """
    by_pos = {}
    for d in raw_deals:
        if not getattr(d, "position_id", 0):
            continue  # balance/deposit deals, not positions
        by_pos.setdefault(d.position_id, []).append(d)
    rows = []
    for position_id, deals in by_pos.items():
        ins = [d for d in deals if getattr(d, "entry", "") == "IN"]
        outs = sorted((d for d in deals
                       if getattr(d, "entry", "") == "OUT"),
                      key=lambda x: x.time)
        if not outs:
            continue  # still open
        last_out = outs[-1]
        open_vol = sum(d.volume for d in ins)
        close_vol = sum(d.volume for d in outs)
        pos_type = ins[0].action if ins else (
            "SELL" if last_out.action == "BUY" else "BUY")
        open_price = (sum(d.price * d.volume for d in ins) / open_vol
                      if ins and open_vol else
                      getattr(last_out, "price_position", 0) or None)
        net_profit = round(sum(
            d.profit + (getattr(d, "commission", 0) or 0)
            + (getattr(d, "swap", 0) or 0) for d in outs), 2)
        rows.append({
            "deal": last_out.deal, "symbol": last_out.symbol,
            "position_id": position_id,
            "type": pos_type, "action": last_out.action,
            "open_time": min(d.time for d in ins) if ins else None,
            "open_price": open_price,
            "time": last_out.time,
            "price": (sum(d.price * d.volume for d in outs) / close_vol
                      if close_vol else last_out.price),
            "volume": round(close_vol, 2),
            "open_volume": round(open_vol, 2),
            "partial": bool(open_vol and close_vol < open_vol - 1e-9),
            "close_deals": len(outs),
            "profit": net_profit, "net_profit": net_profit,
            "sl": last_out.sl, "tp": last_out.tp,
            "comment": last_out.comment,
        })
    return sorted(rows, key=lambda x: x["time"])


def _stats_for(rows):
    """Full closed-position stats for one symbol's rows (asc by time)."""
    wins = [r for r in rows if r["net_profit"] > 0]
    losses = [r for r in rows if r["net_profit"] < 0]
    streak_type = None
    streak = 0
    for r in reversed(rows):
        t = "WIN" if r["net_profit"] > 0 else "LOSS" if r["net_profit"] < 0 else "BE"
        if streak_type is None:
            streak_type = t
        if t != streak_type:
            break
        streak += 1
    return {
        "count": len(rows),
        "total_profit": round(sum(r["net_profit"] for r in rows), 2),
        "wins": len(wins), "losses": len(losses),
        "gross_win": round(sum(r["net_profit"] for r in wins), 2),
        "gross_loss": round(sum(r["net_profit"] for r in losses), 2),
        "best": max((r["net_profit"] for r in rows), default=None),
        "worst": min((r["net_profit"] for r in rows), default=None),
        "net_buy": round(sum(r["net_profit"] for r in rows if r["type"] == "BUY"), 2),
        "net_sell": round(sum(r["net_profit"] for r in rows if r["type"] == "SELL"), 2),
        "streak_count": streak, "streak_type": streak_type,
    }


def history_stats(all_rows):
    """Combined headline + per-symbol stats. Gold and BTC must never
    be mixed (Junes 20 Dec 2026): dashboard renders by_symbol."""
    by_symbol = {}
    for sym in sorted({r["symbol"] for r in all_rows}):
        by_symbol[sym] = _stats_for([r for r in all_rows if r["symbol"] == sym])
    stats = _stats_for(all_rows)
    stats["by_symbol"] = by_symbol
    return stats


def account_equity(balance, credit, floating):
    """MT5 equity identity: balance + credit + floating P/L.

    acc.equity from the account summary can lag the position book
    around a close/open (22 Dec 2026 15:28 WIB: equity Rp3.291.881
    published next to balance Rp3.363.168 + floating +Rp231.817,
    a Rp303.104 gap on the web). Deriving equity from the same
    balance/floating snapshot being published keeps the three
    numbers mutually consistent in every frame.
    """
    return round((balance or 0) + (credit or 0) + (floating or 0), 2)


def stale_status(prev, error, now_ms=None):
    """Last good MT5 snapshot, explicitly marked stale.

    last_sync/sync_seq deliberately stay at the last successful sync:
    advancing them would make old balance/equity/positions look fresh
    (22 Dec 2026 web-accuracy complaint). sync_error_at lets the web
    accept this same-sync error update and stop tick extrapolation.
    """
    out = dict(prev or {})
    now_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    out["sync_error"] = str(error)[:200]
    out["sync_error_at"] = now_ms
    out["status_attempted_at"] = now_ms
    return out


# Async latest-only dashboard publish (22 Dec 2026, Junes: "pastikan
# tidak ada delay"): the MQTT publish used to block the trading cycle
# for 1-3.6s. A worker thread publishes immediately; if a newer
# snapshot arrives mid-publish it replaces the queued one, so the web
# never receives snapshots out of order or older than necessary.
_DASH_Q = {"status": None, "thread": None}
_DASH_LOCK = threading.Lock()
_DASH_EVENT = threading.Event()

def _dash_worker():
    while True:
        _DASH_EVENT.wait()
        with _DASH_LOCK:
            status, _DASH_Q["status"] = _DASH_Q["status"], None
            if status is None:
                _DASH_EVENT.clear()
                continue
        try:
            def slim(state_file):
                st = json.load(open(os.path.join(HERE, state_file)))
                snap = dict(st.get("snapshot") or {})
                snap.pop("candles", None)
                out = {k: st.get(k) for k in
                       ("equity", "position", "positions",
                        "entries_today", "day")}
                out["snapshot"] = snap
                return out
            import mqtt_control
            mqtt_control.publish_json(
                {"state": slim("state.json"),
                 "state_btc": slim("state_btc.json"),
                 "exness": status, "published_at": int(time.time())})
        except Exception:
            pass

def publish_dashboard(status):
    """Stream dashboard payload over MQTT retained (async, latest-only).

    Called for stale snapshots too: silently keeping the previous
    retained payload made the web extrapolate floating/equity from an
    old position book with no sync-error warning.
    """
    with _DASH_LOCK:
        _DASH_Q["status"] = status
        if _DASH_Q["thread"] is None or not _DASH_Q["thread"].is_alive():
            _DASH_Q["thread"] = threading.Thread(
                target=_dash_worker, daemon=True)
            _DASH_Q["thread"].start()
    _DASH_EVENT.set()


def write_status(c, result):
    """Publish-safe MT5 account truth for dashboard. Never credentials.
    Every number here is read from the Exness MT5 account itself —
    the dashboard must not recompute equity/floating from paper state."""
    try:
        # Refresh the position book before publishing: push frames are
        # missed while feed/bot/sync run, so a just-closed ticket was
        # still published as open (21 Dec 2026 gold stale-close event
        # next to the same ticket in positions_detail).
        if not DAEMON:
            try:
                c.init_trading()
            except Exception:
                pass
        acc = account_summary(c)
        positions = live_positions(c)
        # mt5direct mis-parses leverage (offset 93 -> 2000000000) and so
        # reports margin 0 / free_margin = equity, which disagrees with
        # MT5. Real leverage sits at raw offset 111 (verified: 100).
        # Margin = notional x USDIDR / leverage, with USDIDR derived
        # from the server's own position profit per $1 move.
        leverage = acc.account.leverage
        if not leverage or leverage > 10000:
            try:
                import struct
                leverage = struct.unpack_from("<I", acc.account.raw.payload, 111)[0]
            except Exception:
                leverage = 0
        fx = None
        # Server-derived FX: pick the position with the largest price move.
        # Profit includes swap/commission, so deriving FX from a tiny move
        # (diff ~0.01) badly distorts the rate used for tick deltas/margin.
        best = None
        for pos in positions:
            diff = (pos.price_current - pos.price_open) * (1 if pos.type == "BUY" else -1)
            weight = abs(diff * pos.volume * pos.contract_size)
            if abs(diff) > 0.05 and pos.profit and (best is None or weight > best[0]):
                best = (weight, abs(pos.profit / (diff * pos.volume * pos.contract_size)))
        if best:
            fx = best[1]
        if not fx:
            try:
                fx = float(json.load(open(STATE)).get("fx_usdidr") or 0) or None
            except Exception:
                fx = None
        margin = 0.0
        if leverage and fx:
            margin = sum(pos.volume * pos.contract_size * pos.price_current
                         * fx / leverage for pos in positions)
        # One consistent snapshot: capture the MT5 tick first, then align
        # each position's current price/profit to that exact tick, so
        # price, floating and equity on the dashboard never disagree.
        ticks = {pr["symbol"]: capture_tick(c, wait=1.2, symbol=pr["symbol"])
                 for pr in PAIRS}
        tick = ticks.get("XAUUSDm")
        pos_detail = [position_detail(p) for p in positions]
        if fx:
            for pd_ in pos_detail:
                tk = ticks.get(pd_["symbol"])
                if not tk:
                    continue
                cur = tk["bid"] if pd_["type"] == "BUY" else tk["ask"]
                sign = 1 if pd_["type"] == "BUY" else -1
                pd_["profit"] = round(pd_["profit"] + sign * (cur - pd_["price_current"])
                                      * pd_["volume"] * pd_.get("contract_size", 100) * fx, 2)
                pd_["price_current"] = cur
        floating = sum(pd_["profit"] for pd_ in pos_detail)
        # Equity from the published balance/credit/floating snapshot
        # itself (see account_equity): acc.equity lags the book
        # around close/open and made the web internally inconsistent.
        equity = account_equity(acc.account.balance, acc.account.credit,
                                floating)
        if leverage and fx:
            for pd_ in pos_detail:
                pd_["margin"] = round(pd_["volume"] * pd_.get("contract_size", 100)
                                       * pd_["price_current"] * fx / leverage, 2)
            margin = sum(pd_["margin"] for pd_ in pos_detail)
        free_margin = equity - margin
        margin_level = (equity / margin * 100) if margin > 0 else 0.0
        deals = []
        hist_stats = None
        prev_status = {}
        try:
            prev_status = json.load(open(EXNESS_STATUS))
        except Exception:
            pass
        # History is slow and rarely changes: reuse cached deals unless
        # the position tickets changed (a close/open happened) or the
        # deals themselves are older than 5 minutes. Age must come from
        # deals_fetched_at, NOT the status file mtime: this file is
        # rewritten every cycle, so mtime age never expires and an
        # empty deals list was cached forever (dashboard history blank
        # while MT5 had 30 closed deals, 17 Dec 2026).
        prev_deals = prev_status.get("deals") or []
        deals_fetched_at = prev_status.get("deals_fetched_at") or 0
        cache_age = time.time() - deals_fetched_at if deals_fetched_at else 9999
        cur_tickets = sorted(p.ticket for p in positions)
        if history_cache_ok(prev_status, acc.account.balance,
                            cur_tickets, cache_age):
            deals = prev_deals
            hist = None
        else:
            hist = fetch_history(c)
        if hist is not None:
            try:
                raw_deals = hist[0] if isinstance(hist, tuple) else hist
                all_rows = build_history(raw_deals)
                # Last 100 PER SYMBOL: a combined cap lets BTC rows push
                # gold history (and vice versa) out of the table.
                fetched = []
                for sym in sorted({r["symbol"] for r in all_rows}):
                    fetched += [r for r in all_rows
                                if r["symbol"] == sym][-100:]
                fetched.sort(key=lambda r: r["time"])
                hist_stats = history_stats(all_rows)
                # An empty/failed fetch must never wipe a good cache.
                if fetched:
                    deals = fetched
                    deals_fetched_at = int(time.time())
                else:
                    deals = prev_deals
            except Exception:
                deals = prev_deals
        elif not deals:
            deals = prev_deals
        status = {
            "connected": True,
            "server": SERVER,
            "account_login_masked": masked_login(),
            "auth_method": "session_token",
            "symbol": " + ".join(pr["symbol"] for pr in PAIRS),
            "symbols": [pr["symbol"] for pr in PAIRS],
            "balance": acc.account.balance,
            "credit": acc.account.credit,
            "equity": round(equity,2),
            "profit": round(floating,2),
            "margin": round(margin, 2),
            "free_margin": round(free_margin, 2),
            "margin_level": round(margin_level, 2),
            "leverage": leverage,
            "fx_usdidr_mt5": round(fx, 2) if fx else None,
            "currency": acc.account.currency,
            "positions": len(positions),
            "positions_detail": pos_detail,
            "deals": deals,
            # Deals list is capped at last 100/symbol while stats cover
            # all history; dashboard labels the truncation from this.
            "deals_shown": {sym: sum(1 for d in deals if d.get("symbol") == sym)
                            for sym in ("XAUUSDm", "BTCUSDm")},
            "deals_total": {sym: ((hist_stats or prev_status.get("history_stats") or {})
                                  .get("by_symbol", {}).get(sym, {}).get("count"))
                            for sym in ("XAUUSDm", "BTCUSDm")},
            "history_total_profit": (hist_stats or prev_status.get("history_stats") or {}).get(
                "total_profit",
                round(sum(d.get("net_profit", d.get("profit", 0)) for d in deals), 2)),
            "history_stats": hist_stats or prev_status.get("history_stats"),
            "deals_fetched_at": deals_fetched_at,
            "tick": tick, "ticks": ticks,
            "last_sync": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "sync_seq": int(time.time() * 1000),
            "status_attempted_at": int(time.time() * 1000),
            "sync_error": None,
            "sync_error_at": None,
            "mode": result.get("mode"),
            "events": result.get("events", []),
        }
    except Exception as e:
        # Never overwrite last good MT5 snapshot with nulls.
        try:
            prev = json.load(open(EXNESS_STATUS))
            if prev.get("connected") and prev.get("balance") is not None:
                prev = stale_status(prev, e)
                prev["events"] = result.get("events", [])
                tmp = EXNESS_STATUS + ".tmp"
                with open(tmp, "w") as f:
                    json.dump(prev, f)
                os.replace(tmp, EXNESS_STATUS)
                publish_dashboard(prev)
                return prev
        except Exception:
            pass
        status = {
            "connected": False,
            "server": SERVER,
            "account_login_masked": masked_login(),
            "auth_method": "session_token",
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
    # Stream straight to the dashboard over MQTT retained: GitHub raw
    # CDN cache + Pages made the page lag ~1 minute behind MT5.
    publish_dashboard(status)
    return status


def feed(c, symbol=None, market_file=None):
    """Latest Exness data -> market file (bot signal source) + status."""
    symbol = symbol or SYMBOL
    market_path = os.path.join(HERE, market_file) if market_file else MARKET
    if not DAEMON:
        c.get_symbols(); c.subscribe_by_name(symbol); time.sleep(0.3)
    # 1000 bars + tick volume: EMA200/ADX/SAR warm-up and true VWAP.
    # Old 300 M1 bars biased EMA200 and discarded tick_volume, so the
    # bot's "VWAP" was an unweighted SMA (21 Dec 2026 indicator fix).
    # Daemon: full 1000-bar fetch once, then merge only the last few
    # bars per cycle (forming bar refreshed, closed bars immutable).
    def conv(cs): return [[int(x.time), x.open, x.high, x.low, x.close,
                           int(getattr(x, "tick_volume", 0) or 0)] for x in cs]
    cache = _CANDLE_CACHE.get(symbol) if DAEMON else None
    # HTF candles for EA v3 direction (M30/H1/H4 structure, Junes
    # 22 Dec 2026: short-horizon signal flipped before TP). 300 bars
    # each so EMA50 is real on H4; merged incrementally like M1/M5.
    if cache and time.time() - cache["ts"] < 180 and len(cache["m1"]) >= 900:
        m1 = merge_candles(cache["m1"], conv(c.get_candles(symbol, "M1", 4)))
        m5 = merge_candles(cache["m5"], conv(c.get_candles(symbol, "M5", 3)))
        # HTF direction uses completed M30/H1/H4 bars only, so fetching
        # them every ~4s cycle was pure delay (3 extra MT5 round trips
        # per cycle, 22 Dec 2026). Refresh at most once a minute; a
        # newly completed HTF bar is picked up within 60s.
        if cache.get("htf_ts") and time.time() - cache["htf_ts"] < 60 \
                and all(cache.get(tf) for tf in ("m30", "h1", "h4")):
            htf = {tf: cache[tf] for tf in ("m30", "h1", "h4")}
            htf_ts = cache["htf_ts"]
        else:
            htf = {tf: merge_candles(cache.get(tf) or
                                     conv(c.get_candles(symbol, tf.upper(), 300)),
                                     conv(c.get_candles(symbol, tf.upper(), 2)),
                                     cap=300)
                   for tf in ("m30", "h1", "h4")}
            htf_ts = time.time()
    else:
        m1 = conv(c.get_candles(symbol, "M1", 1000))
        m5 = conv(c.get_candles(symbol, "M5", 1000))
        htf = {tf: conv(c.get_candles(symbol, tf.upper(), 300))
               for tf in ("m30", "h1", "h4")}
        htf_ts = time.time()
    if DAEMON:
        _CANDLE_CACHE[symbol] = {"m1": m1, "m5": m5, **htf,
                                 "ts": time.time(), "htf_ts": htf_ts}
    acc = account_summary(c)
    tick = capture_tick(c, wait=1.0, symbol=symbol)
    data = {"ts": int(time.time()), "source": f"Exness {symbol}", "symbol": symbol,
            "price": ((tick["bid"] + tick["ask"]) / 2 if tick
                      else (m1[-1][4] if m1 else None)),
            "spread": tick["spread"] if tick else None,
            "bid": tick["bid"] if tick else None,
            "ask": tick["ask"] if tick else None, "candles_1m": m1,
            "candles_5m": m5, "candles_30m": htf["m30"],
            "candles_1h": htf["h1"], "candles_4h": htf["h4"],
            "balance": acc.account.balance,
            "equity": acc.equity, "currency": acc.account.currency}
    tmp = market_path + ".tmp"
    with open(tmp, "w") as f: json.dump(data, f)
    os.replace(tmp, market_path)
    return {"mode": "feed", "symbol": symbol, "price": data["price"],
            "balance": data["balance"], "bars_1m": len(m1)}


def _paper_key(p):
    if p.get("opened_iso"):
        return (p.get("entry_id") or f"{p.get('opened')}-{p.get('side')}",
                p["opened_iso"])
    return (p.get("opened"), p.get("side"), p.get("entry"),
            p.get("sl"), p.get("tp"))

def paper_positions(st):
    """Open paper entries, deduped by entry identity (entry_id +
    opened_iso), never dict equality. The saved `position` alias
    stops equalling the list copy once entry alignment shifts the
    list copy to the MT5 fill; the old equality check then treated
    the alias as another entry every cycle and sync kept opening
    base+legacy-layer duplicates GS-<opened>-2/-3/... on MT5
    (22 Dec 2026). Normalizes st in place so any state write from
    sync persists the cleaned list."""
    poss = st.get("positions")
    if not isinstance(poss, list):
        poss = [st["position"]] if st.get("position") else []
    seen = set(); deduped = []
    for p in poss:
        k = _paper_key(p)
        if k in seen:
            continue
        seen.add(k); deduped.append(p)
    alias = st.get("position")
    if alias and _paper_key(alias) not in seen:
        deduped.insert(0, alias)
    st["positions"] = deduped
    st["position"] = deduped[0] if deduped else None
    return deduped

def paper_legs(st, prefix="GS-"):
    """(position, leg, tag, is_base) for every independent entry,
    plus its layer legs (max 2, half base lot). Tag GS-<opened>
    per entry (compat with live MT5 comments), GS-<opened>-L1/L2
    per layer; duplicate opened seconds or duplicate layer numbers
    in state get a suffix so every leg tag stays unique and the
    matched-tag dict can never collapse two legs into one."""
    out = []
    seen = {}
    used = set()
    for pos in paper_positions(st):
        tag = f"{prefix}{int(pos['opened'])}"
        if tag in seen:
            seen[tag] += 1
            tag = f"{tag}-{seen[tag]}"
        else:
            seen[tag] = 1
        out.append((pos, pos, tag, True))
        used.add(tag)
        for i, leg in enumerate(pos.get("layers") or []):
            ltag = f"{tag}-L{leg.get('layer', i + 1)}"
            if ltag in used:
                ltag = f"{ltag}-{i + 1}"
            used.add(ltag)
            out.append((pos, leg, ltag, False))
    return out

def sync(c, symbol=None, state_file=None, prefix="GS-"):
    symbol = symbol or SYMBOL
    state_path = os.path.join(HERE, state_file) if state_file else STATE
    if os.environ.get("EXNESS_LIVE_ORDERS") != "1":
        return {"mode": "sync-blocked", "reason": "EXNESS_LIVE_ORDERS != 1"}
    with open(state_path) as f:
        st = json.load(f)
    papers = paper_positions(st)
    paper = papers[0] if papers else None
    # NEVER re-seed the book per cycle: init_trading() replaces the
    # push-maintained book with a fresh parse, and live 22 Dec 02:26
    # WIB that parse came back EMPTY while 4 legs were live (opens
    # DONE, book 0, equity frozen) — every cycle wiped the book, so
    # matched legs vanished, profit-lock SL was never pushed, and
    # only the wide original SL closed (minus) legs. The library
    # seeds once at connect; get_positions() pumps pending pushes.
    real = [p for p in live_positions(c) if getattr(p, "symbol", "") == symbol]
    gs = [p for p in real if str(getattr(p, "comment", "")).startswith(prefix)]
    # Next-entry (22 Dec 2026): floating>=10m opens a new independent
    # entry ONCE (old position stays open); thereafter a new entry
    # only after a TP/SL hit. Every entry mirrored with its own tag
    # GS-<opened>; layer legs GS-<opened>-L1/L2, mirrored in
    # this same sync cycle the bot opened them (no extra delay).
    # Anything else on this symbol is stale and closed
    # (anti-duplicate, 17 Dec rule).
    leg_rows = paper_legs(st, prefix)
    legs = [leg for _, leg, _, _ in leg_rows]
    leg_tags = [tag for _, _, tag, _ in leg_rows]
    matched = {}  # tag -> real position
    for lt, leg in zip(leg_tags, legs):
        m = [p for p in gs if p.comment == lt and p not in matched.values()]
        if not m:
            want = "BUY" if leg["side"] == "long" else "SELL"
            m = [p for p in real if p not in matched.values()
                 and p.type == want
                 and abs((p.sl or 0) - round(leg["sl"], 2)) < 0.05
                 and abs((p.tp or 0) - round(leg["tp"], 2)) < 0.05
                 and abs(float(getattr(p, "volume", 0) or 0)
                         - float(leg.get("units", 0))
                         / float(leg.get("contract_size") or 100.0)) < 0.005]
        if m:
            matched[lt] = m[0]
    matching = list(matched.values())
    stale = [p for p in real if p not in matching]
    events = []
    stale_failed = False
    stale_closed = 0
    for p in stale:
        try:
            # lots MUST be the full position volume: mt5direct defaults
            # lots=None to 0.01, which nibbled a 0.25-lot BTC position
            # closed 0.01/cycle (75 partial closes, 20 Dec 2026) and
            # blocked new entries via anti-duplicate the whole time.
            res = c.close_position(symbol, p.ticket, lots=p.volume,
                                   pos_type=p.type or "BUY")
            if getattr(res, "retcode", None) == 10036:
                _GHOST_TICKETS.add(p.ticket)
                stale_closed += 1
                events.append(f"stale {p.ticket} already closed on "
                              f"MT5 (10036), book was stale")
                continue
            if DAEMON and retcode_ok(res):
                # Server confirmed the close; the book lagging behind
                # must not block the replacement entry this cycle.
                _GHOST_TICKETS.add(p.ticket)
                stale_closed += 1
                events.append(f"closed stale demo ticket {p.ticket} "
                              f"({p.comment}): {res}")
                continue
            # Close is async: retcode ok but the position can still be
            # on the book for ~60-90s (seen 18 Dec 2026: new position
            # opened while the time-exit position was still closing,
            # 3 overlaps, double margin). Wait for it to actually
            # disappear; if it does not, skip opening this cycle.
            still = [p]
            for _ in range(4):
                still = [q for q in live_positions(c) if q.ticket == p.ticket]
                if not still:
                    break
                time.sleep(0.3 if DAEMON else 1.0)
            if still:
                stale_failed = True
                events.append(f"stale close FAILED {p.ticket}: {res}")
            else:
                stale_closed += 1
                events.append(f"closed stale demo ticket {p.ticket} ({p.comment}): {res}")
        except Exception as e:
            stale_failed = True
            events.append(f"stale close failed {p.ticket}: {e}")
    # Sync SL/TP of every matched leg FIRST, unconditionally. This used
    # to live in an elif after the open-missing-leg branch, so whenever
    # a leg was missing (e.g. a fresh layer not yet mirrored) the base
    # leg's profit-lock SL was never pushed to MT5 that cycle — the
    # lock existed in paper only (observed 21 Dec 2026, 4 losses).
    if paper:
        # Align paper entry to the actual MT5 fill once per leg:
        # paper entry is the decision tick, MT5 fill seconds later
        # can differ by more than the whole profit-lock distance.
        # Shift entry/lock/trigger/SL/TP by the fill diff so paper
        # and MT5 describe the same trade (distances preserved).
        _aligned = False
        for lt, leg in zip(leg_tags, legs):
            p = matched.get(lt)
            if not p or leg.get("mt5_entry_synced") or leg.get("be"):
                continue
            diff = round(float(p.price_open) - float(leg["entry"]), 3)
            if abs(diff) > 0.01:
                for k in ("entry", "sl", "tp", "lock_px", "be_trig_px"):
                    if leg.get(k) is not None:
                        leg[k] = round(leg[k] + diff, 3)
                events.append(f"entry disamakan ke fill MT5 {lt} "
                              f"({diff:+.2f})")
                _aligned = True
            leg["mt5_entry_synced"] = True
            _aligned = True
        if _aligned:
            tmp = state_path + ".tmp"
            with open(tmp, "w") as f:
                json.dump(st, f)
            os.replace(tmp, state_path)
        for lt, leg in zip(leg_tags, legs):
            p = matched.get(lt)
            if not p:
                continue
            _tk = cached_tick(symbol, max_age=2.5) or capture_tick(c, wait=1.5, symbol=symbol)
            want_sl = mt5_lock_sl(leg, getattr(p, "price_open", 0),
                                  (_tk or {}).get("spread", 0.2))
            if (abs((p.sl or 0) - want_sl) > 0.005
                    or abs((p.tp or 0) - round(leg["tp"], 2)) > 0.005
                    or crossed_tp(leg, _tk)):
                try:
                    events.append(push_sltp_or_close_profit(
                        c, symbol, leg, p.ticket,
                        getattr(p, "price_open", 0),
                        getattr(p, "volume", 0.01), _tk, lt))
                except Exception as e:
                    events.append(f"sl/tp sync failed {lt}: {e}")
    if paper and len(matched) < len(legs) and stale_failed:
        events.append("skip open: stale position still open (anti-duplicate)")
    elif paper and len(matched) < len(legs):
        # If MT5 already closed a missing entry (SL/TP hit there
        # first), reopening it would resurrect a dead trade. Check
        # deal history per entry; close only that paper position.
        tick = (capture_tick(c, wait=2.5, symbol=symbol)
                or capture_tick(c, wait=2.5, symbol=symbol))
        hist_raw = []
        if DAEMON and _HIST_CACHE["raw"] is not None \
                and time.time() - _HIST_CACHE["ts"] < 8:
            hist_raw = _HIST_CACHE["raw"]
        else:
            try:
                hist = fetch_history(c)
                hist_raw = hist[0] if isinstance(hist, tuple) else (hist or [])
                _HIST_CACHE.update(ts=time.time(), raw=hist_raw)
            except Exception:
                pass
        # Legs live on MT5 but invisible in the book: push SL/TP
        # (armed profit-lock included) by ticket from history IN
        # deals. Without this they ride the wide original SL and
        # only minus ever closes them (22 Dec 02:26 WIB).
        _invis = invisible_live_tickets(
            hist_raw, {t for t in leg_tags if t not in matched})
        _ticket_dirty = False
        for pos, leg, tag, is_base in leg_rows:
            if tag not in _invis:
                continue
            _ticket, _in = _invis[tag]
            if leg.get("mt5_ticket") != _ticket:
                leg["mt5_ticket"] = _ticket
                _ticket_dirty = True
            try:
                events.append(push_sltp_or_close_profit(
                    c, symbol, leg, _ticket,
                    getattr(_in, "price", leg.get("entry")),
                    getattr(_in, "volume", 0.01), tick, tag)
                    + " (buku MT5 kosong, via history)")
            except Exception as e:
                events.append(f"sl/tp invisible-leg failed {tag}: {e}")
        if _ticket_dirty:
            tmp = state_path + ".tmp"
            with open(tmp, "w") as f:
                json.dump(st, f)
            os.replace(tmp, state_path)
        closed_any = False
        for pos, leg, tag, is_base in leg_rows:
            if tag in matched:
                continue
            if not is_base:
                # Layer hit SL/TP on MT5 first: reconcile paper leg
                # (was phantom forever, PnL double-counted at base
                # close). Book deal exit/PnL, no replacement.
                _ids = {d.position_id for d in hist_raw
                        if getattr(d, "comment", "") == tag
                        and getattr(d, "entry", "") == "IN"}
                _out = [d for d in hist_raw
                        if getattr(d, "entry", "") == "OUT"
                        and d.position_id in _ids]
                if _out:
                    _vol = sum(d.volume for d in _out) or 1
                    _exit = sum(d.price * d.volume for d in _out) / _vol
                    _pnl = round(sum(d.profit for d in _out), 2)
                    _cm = str(getattr(_out[-1], "comment", "") or "")
                    _reason = ("SL" if "[sl" in _cm else
                               "TP" if "[tp" in _cm else "MT5-closed")
                    st["trades"] = (st.get("trades") or []) + [
                        {**leg, "exit": _exit,
                         "reason": f"layer {leg.get('layer')} {_reason}",
                         "pnl": _pnl,
                         "closed": time.strftime(
                             "%Y-%m-%dT%H:%M:%S+00:00",
                             time.gmtime(_out[-1].time))}]
                    st["equity"] = round(st.get("equity", 0) + _pnl, 2)
                    pos["layers"] = [l for l in pos.get("layers") or []
                                     if l is not leg]
                    closed_any = True
                    events.append(f"MT5/paper closed layer {tag} "
                                  f"({_reason} @ {_exit:.3f}, "
                                  f"pnl Rp{_pnl:,.0f})")
                continue
            pos_tags = [t for pp, _, t, _ in leg_rows if pp is pos]
            # OUT deals carry '[sl ...]'/'[tp ...]' comments, not the
            # GS tag — match by position_id of the tagged IN deal.
            tagged_ids = {d.position_id for d in hist_raw
                          if getattr(d, "comment", "") in pos_tags
                          and getattr(d, "symbol", symbol) == symbol
                          and getattr(d, "entry", "") == "IN"}
            out_deals = [d for d in hist_raw
                         if getattr(d, "entry", "") == "OUT"
                         and d.position_id in tagged_ids]
            base_ids = {d.position_id for d in hist_raw
                        if getattr(d, "comment", "") == tag
                        and getattr(d, "symbol", symbol) == symbol
                        and getattr(d, "entry", "") == "IN"}
            base_out = [d for d in out_deals if d.position_id in base_ids]
            beyond = False
            if tick:
                # Exit side: long triggers on bid, short on ask.
                px = tick["bid"] if pos["side"] == "long" else tick["ask"]
                beyond = (px <= pos["sl"] or px >= pos["tp"]) if pos["side"] == "long" \
                    else (px >= pos["sl"] or px <= pos["tp"])
                # Never-mirrored leg (no IN deal, never opened):
                # beyond-close would book a phantom + replacement.
                if not base_ids and tag not in _OPENED_TAGS:
                    beyond = False
            if base_out:
                vol = sum(d.volume for d in base_out) or 1
                exit_px = sum(d.price * d.volume for d in base_out) / vol
                pnl = round(sum(d.profit for d in out_deals), 2)
                comment = str(getattr(base_out[-1], "comment", "") or "")
                reason = ("SL" if "[sl" in comment else
                          "TP" if "[tp" in comment else "MT5-closed")
                closed_ts = base_out[-1].time
            elif beyond:
                # Paper thinks it is open, MT5 flat for this entry,
                # price already through SL/TP: close paper at the
                # crossed level (all its legs) instead of deadlock.
                d = 1 if pos["side"] == "long" else -1
                px = tick["bid"] if d > 0 else tick["ask"]
                hit_tp = (px >= pos["tp"]) if d > 0 else (px <= pos["tp"])
                exit_px = pos["tp"] if hit_tp else pos["sl"]
                reason = "TP" if hit_tp else "SL"
                fx = float(pos.get("fx_usdidr") or st.get("fx_usdidr") or 16700)
                pnl = round(sum(((exit_px - lg["entry"]) * d)
                                * lg["units"] * fx
                                for lg in [pos] + list(pos.get("layers") or [])), 2)
                closed_ts = time.time()
            else:
                continue
            trade = dict(pos)
            trade.update({"exit": exit_px, "reason": reason, "pnl": pnl,
                          "closed": time.strftime(
                              "%Y-%m-%dT%H:%M:%S+00:00",
                              time.gmtime(closed_ts))})
            st["trades"] = (st.get("trades") or []) + [trade]
            st["equity"] = round(st.get("equity", 0) + pnl, 2)
            # MT5 closed this base first (TP/SL hit, or adapter
            # market-closed the profit): queue one replacement,
            # same as a paper-side hit in bot.close_position.
            queue_replacement_for_base_close(st, reason)
            # Selective ketat (Junes 23 Des): loss close on MT5
            # (SL/flip sync) starts the same 20m entry cooldown
            # bot.close_position sets paper-side; win clears it.
            st["cooldown_until"] = closed_ts + 20*60 if pnl < 0 else 0
            st.pop("selective_stable", None)
            papers = [pp for pp in papers if pp is not pos]
            closed_any = True
            events.append(
                f"MT5/paper closed {tag} ({reason} @ {exit_px:.3f}, "
                f"pnl Rp{pnl:,.0f}); entry berikutnya jalan terus "
                f"(anti-resurrect)")
        if closed_any:
            st["positions"] = papers
            st["position"] = papers[0] if papers else None
            tmp = state_path + ".tmp"
            with open(tmp, "w") as f:
                json.dump(st, f)
            os.replace(tmp, state_path)
            return {"mode": "sync-live-demo", "events": events,
                    "paper_position": papers[0]["side"] if papers else None,
                    "paper_positions": len(papers),
                    "real_positions": len(real)}
        # Open each missing leg (entry and/or layer) this cycle.
        budget = st["equity"] * RISK_PCT
        if not tick:
            events.append("skip open: no MT5 tick to validate SL/TP")
            return {"mode": "sync-live-demo", "events": events,
                    "paper_position": paper["side"],
                    "paper_positions": len(papers),
                    "real_positions": len(real)}
        for lt, leg in zip(leg_tags, legs):
            if lt in matched:
                continue
            if lt in _OPENED_TAGS:
                events.append(f"skip reopen {lt}: sudah pernah dibuka, "
                              f"menunggu buku MT5/anti-resurrect")
                continue
            if DAEMON and time.time() - _RECENT_OPENS.get(lt, 0) < 600:
                events.append(f"skip reopen {lt}: baru dibuka, "
                              f"menunggu buku MT5")
                continue
            # Already opened on MT5 (IN deal exists) or closed there:
            # never open the same tag twice / resurrect a closed leg.
            try:
                _raw = hist_raw
                _ids = {d.position_id for d in _raw if getattr(d, "comment", "") == lt and getattr(d, "entry", "") == "IN"}
                if _ids:
                    _record_opened_tag(lt)
                    events.append(f"skip reopen {lt}: leg sudah ada/"
                                  f"tertutup di MT5")
                    continue
            except Exception:
                pass
            lots = round(min(1.00, max(0.01, float(leg.get("units", 1)) / float(leg.get("contract_size") or 100.0))), 2)
            try:
                acc = account_summary(c)
                lev = acc.account.leverage
                if not lev or lev > 10000:
                    import struct
                    lev = struct.unpack_from("<I", acc.account.raw.payload, 111)[0]
                fx_m = float(leg.get("fx_usdidr") or st.get("fx_usdidr") or 16700)
                used = sum(p.volume * p.contract_size * p.price_current
                           * fx_m / lev for p in live_positions(c))
                need_m = (lots * float(leg.get("contract_size") or 100.0)
                          * ((tick["bid"] + tick["ask"]) / 2) * fx_m / lev)
                if need_m > acc.equity - used:
                    events.append(f"skip open {lt}: margin tidak cukup lot {lots}")
                    continue
            except Exception as e:
                events.append(f"skip open {lt}: margin check gagal {e}")
                continue
            fn = c.buy if leg["side"] == "long" else c.sell
            open_sl, open_tp = clamp_sltp(
                leg["side"],
                mt5_lock_sl(leg, leg.get("entry"),
                            (tick or {}).get("spread", 0.2)),
                leg["tp"], tick)
            try:
                res = fn(symbol, lots, sl=open_sl, tp=open_tp, comment=lt)
            except Exception as e:
                # Order may have reached server: record tag so next
                # cycle cannot duplicate it; book/history reconciles.
                _record_opened_tag(lt)
                events.append(f"open demo ERROR {lt}: {e}")
                continue
            if retcode_ok(res):
                _RECENT_OPENS[lt] = time.time()
                _record_opened_tag(lt)
                # Ticket from the order result itself: the book may
                # never show this leg, ticket is how its lock/TP
                # still gets pushed/closed later.
                if getattr(res, "order", None):
                    leg["mt5_ticket"] = res.order
                    tmp = state_path + ".tmp"
                    with open(tmp, "w") as f:
                        json.dump(st, f)
                    os.replace(tmp, state_path)
            opened = []
            for _ in range(6):
                opened = [q for q in live_positions(c)
                          if getattr(q, "symbol", "") == symbol
                          and str(getattr(q, "comment", "")) == lt]
                if opened:
                    break
                time.sleep(0.2 if DAEMON else 0.5)
            if opened:
                _record_opened_tag(lt)
                # Broker can drop SL/TP from a market order: verify the
                # leg on the book actually carries them, fix at once.
                q = opened[0]
                # Armed lock mirrored late: clamp to a real profit
                # beyond the MT5 fill, same as the sync path —
                # raw paper lock can sit below the fill and close
                # a profit as a loss.
                want_sl = mt5_lock_sl(leg, getattr(q, "price_open", 0),
                                      (tick or {}).get("spread", 0.2))
                if abs((q.sl or 0) - want_sl) > 0.005 or abs((q.tp or 0) - round(leg["tp"], 2)) > 0.005:
                    try:
                        events.append(push_sltp_or_close_profit(
                            c, symbol, leg, q.ticket,
                            getattr(q, "price_open", 0),
                            getattr(q, "volume", lots), tick, lt)
                            + " (sesudah open, terverifikasi)")
                    except Exception as e:
                        events.append(f"SL/TP sesudah open GAGAL {lt}: {e}")
            if opened or retcode_ok(res):
                events.append(f"opened demo {leg['side']} {lots} lot {lt} sl {leg['sl']:.2f} tp {leg['tp']:.2f}: {res}")
            else:
                events.append(f"open demo FAILED {lt}: {res}")
    elif paper and matching:
        events.append("demo position(s) already open, SL/TP synced above")
    elif not paper:
        # Truthful event: the old line claimed "closed" even when every
        # close had just failed MARKET_CLOSED (weekend gold orphan).
        if not stale:
            events.append("flat both sides")
        elif stale_failed:
            events.append("paper flat, stale demo position(s) STILL OPEN "
                          "— close failed, retry next cycle")
        else:
            events.append(f"paper flat, {stale_closed} stale demo "
                          "position(s) closed")
    return {"mode": "sync-live-demo", "events": events,
            "paper_position": paper["side"] if paper else None,
            "paper_positions": len(papers),
            "real_positions": len(real)}



def _run_bot(symbol):
    import subprocess
    try:
        bot = subprocess.run(
            [sys.executable, os.path.join(HERE, "bot.py")],
            capture_output=True, text=True, timeout=60,
            env={**os.environ, "BOT_SYMBOL": symbol})
        out = (bot.stdout or "").strip()[-300:]
        if bot.returncode != 0:
            out = "BOT ERROR rc=%s %s" % (
                bot.returncode, (bot.stderr or bot.stdout or "")[-300:])
        return out
    except Exception as e:
        return "BOT ERROR %s" % e


def active_pairs(c):
    """Pairs needing feed/bot/sync this cycle (see pair_active)."""
    try:
        selection = str(json.load(open(os.path.join(
            HERE, "pair.json"))).get("pair", "both")).lower()
    except Exception:
        selection = "both"
    try:
        real = live_positions(c)
    except Exception:
        real = []
    out = []
    for pr in PAIRS:
        paper_n = pending = 0
        try:
            st = json.load(open(os.path.join(HERE, pr["state"])))
            paper_n = len(paper_positions(st))
            pending = int(st.get("pending_next_entries") or 0)
        except Exception:
            pass
        mt5_n = sum(1 for p in real
                    if getattr(p, "symbol", "") == pr["symbol"])
        if pair_active(selection, pr["symbol"], paper_n, mt5_n, pending):
            out.append(pr)
    return out or PAIRS[:1]


def run_cycle(c, t0=None, timing=None):
    """One feed -> bot -> sync -> status cycle over active pairs."""
    t0 = t0 or time.time()
    timing = timing if timing is not None else {}
    pairs = active_pairs(c)
    feeds, bots, syncs = {}, {}, {}
    for pr in pairs:
        try:
            feeds[pr["symbol"]] = feed(c, pr["symbol"], pr["market"])
        except Exception as e:
            feeds[pr["symbol"]] = {"error": str(e)[:200]}
    timing["feed"] = round(time.time() - t0, 2)
    for pr in pairs:
        bots[pr["symbol"]] = _run_bot(pr["symbol"])
    timing["bot"] = round(time.time() - t0, 2)
    events = []
    for pr in pairs:
        try:
            r = sync(c, pr["symbol"], pr["state"], pr["prefix"])
        except Exception as e:
            r = {"mode": "sync-error",
                 "events": [f"{pr['symbol']} sync error: {e}"]}
        syncs[pr["symbol"]] = r
        events += [f"[{pr['symbol']}] {e}" for e in r.get("events", [])]
    # NO-DELAY replacement (Junes 22 Dec 2026): a TP/SL hit found by
    # sync() only QUEUES pending_next_entries; open the replacement in
    # THIS cycle: fresh feed -> bot -> sync mirror. Cap rounds so
    # instant hits cannot loop forever; stop when pending does not
    # decrease (margin/fresh gate held the entry).
    for _round in range(3):
        due = []
        for pr in pairs:
            try:
                _st = json.load(open(os.path.join(HERE, pr["state"])))
                if int(_st.get("pending_next_entries") or 0) > 0:
                    due.append(pr)
            except Exception:
                pass
        if not due:
            break
        before = {}
        for pr in due:
            try:
                before[pr["symbol"]] = int(json.load(open(
                    os.path.join(HERE, pr["state"]))).get(
                    "pending_next_entries") or 0)
            except Exception:
                before[pr["symbol"]] = 0
            try:
                feeds[pr["symbol"]] = feed(c, pr["symbol"], pr["market"])
                bots[pr["symbol"]] = _run_bot(pr["symbol"])
                r = sync(c, pr["symbol"], pr["state"], pr["prefix"])
                syncs[pr["symbol"]] = r
                events += [f"[{pr['symbol']}] {e}"
                           for e in r.get("events", [])]
            except Exception as e:
                events.append(f"[{pr['symbol']}] fast replacement "
                              f"error: {e}")
        after = 0
        for pr in due:
            try:
                after += int(json.load(open(os.path.join(
                    HERE, pr["state"]))).get(
                    "pending_next_entries") or 0)
            except Exception:
                pass
        if after >= sum(before.values()):
            break
    timing["sync"] = round(time.time() - t0, 2)
    result = {"mode": "sync-live-demo", "events": events,
              "feed": feeds, "bot": bots, "syncs": syncs}
    stt = write_status(c, result)
    timing["status"] = round(time.time() - t0, 2)
    print(json.dumps({"mode": result.get("mode"),
                      "events": result.get("events", []),
                      "bot": result.get("bot"),
                      "balance": stt.get("balance"),
                      "equity": stt.get("equity"),
                      "last_sync": stt.get("last_sync"),
                      "sync_error": stt.get("sync_error"),
                      "positions": stt.get("positions"),
                      "timing_s": timing}, default=str), flush=True)
    return stt


def daemon():
    """Persistent cycle loop on ONE MT5 connection. Exits after
    DAEMON_MAX_SEC (default 25m, session refresh) or when bot/adapter
    code changes on disk; run_all/cron relaunches it. Reconnects with
    backoff on connection failure; a failed cycle never opens paper
    without MT5 mirror (same rule as one-shot)."""
    global DAEMON
    DAEMON = True
    max_sec = float(os.environ.get("DAEMON_MAX_SEC", "1500"))
    deadline = time.time() + max_sec
    code_files = [os.path.join(HERE, f)
                  for f in ("exness_adapter.py", "bot.py", "ea_v2.py",
                      "ea_v2_model.json", "mqtt_control.py")]
    mtimes = {f: os.path.getmtime(f) for f in code_files}
    failures = 0
    # Cycle watchdog (22 Dec 2026, Junes: "pastikan tidak ada delay"):
    # when the MT5 socket drops, mt5direct's auto-reconnect can block
    # a cycle for 30s+ (worst observed gap 637s) while the web keeps
    # showing the last snapshot as if live. Mark the snapshot stale
    # after 10s so the web labels it basi, and exit after 25s --
    # run_all relaunches in 2s and a fresh connect takes ~3.5s, far
    # faster than waiting out the library reconnect. Opened-tag
    # persistence + next-cycle reconciliation guard against duplicate
    # opens if the exit lands mid-sync.
    _cycle = {"start": time.time(), "stale_sent": False}
    def _watchdog():
        while True:
            time.sleep(1)
            age = time.time() - _cycle["start"]
            if age > 10 and not _cycle["stale_sent"]:
                _cycle["stale_sent"] = True
                try:
                    prev = json.load(open(EXNESS_STATUS))
                    if prev.get("connected"):
                        publish_dashboard(stale_status(
                            prev, "MT5 reconnecting — snapshot basi"))
                except Exception:
                    pass
            if age > float(os.environ.get("DAEMON_CYCLE_MAX_SEC", "25")):
                print(json.dumps({"daemon": "cycle watchdog exit",
                                  "cycle_age_s": round(age, 1)}),
                      flush=True)
                os._exit(75)
    threading.Thread(target=_watchdog, daemon=True).start()
    while time.time() < deadline:
        c = None
        try:
            t0 = time.time()
            c = connect()
            print(json.dumps({"daemon": "connected",
                              "connect_s": round(time.time() - t0, 2)}),
                  flush=True)
            try:
                c.init_trading()
            except Exception as e:
                print("init_trading:", e, flush=True)
            # ONE variadic subscribe + persistent tick listener.
            try:
                c.get_symbols()
                c.subscribe_by_name(*[pr["symbol"] for pr in PAIRS])
                c.on_tick(_cache_tick)
                c.start_tick_listener()
            except Exception as e:
                print("tick listener:", e, flush=True)
            failures = 0
            while time.time() < deadline:
                if any(os.path.getmtime(f) != mtimes[f]
                       for f in code_files):
                    print(json.dumps({"daemon": "code changed, exit"}),
                          flush=True)
                    return 0
                ct0 = time.time()
                _cycle.update(start=ct0, stale_sent=False)
                run_cycle(c, ct0, {})
                _cycle.update(start=time.time(), stale_sent=False)
                # Back-to-back cycles: a TP/SL hit is seen within one
                # short cycle and its replacement opens in that same
                # cycle. Small pause avoids hammering the server.
                time.sleep(0.5)
        except Exception as e:
            failures += 1
            print(json.dumps({"daemon": "error", "failures": failures,
                              "error": str(e)[:300]}), flush=True)
            if failures >= 5:
                return 1
            time.sleep(min(3 * failures, 15))
        finally:
            if c is not None:
                try:
                    c.stop_tick_listener()
                except Exception:
                    pass
                try:
                    c.logout()
                except Exception:
                    pass
    print(json.dumps({"daemon": "max lifetime, exit"}), flush=True)
    return 0


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "dry"
    if mode == "daemon":
        return daemon()
    t0 = time.time(); timing = {}
    c = connect(); timing["connect"] = round(time.time() - t0, 2)
    try:
        return _main(c, mode, t0, timing)
    except Exception as e:
        try:
            write_status(c, {"mode": mode, "events": ["error: %s" % str(e)[:200]]})
        except Exception:
            pass
        print(json.dumps({"mode": mode, "error": str(e)[:300]}))
        return 1
    finally:
        try:
            c.logout()
        except Exception:
            pass

def _main(c, mode, t0, timing):
    try:
        c.init_trading()
    except Exception as e:
        print("init_trading:", e)
    timing["init"] = round(time.time() - t0, 2)
    if mode == "all":
        run_cycle(c, t0, timing)
    elif mode == "feed":
        result = feed(c); write_status(c, {"mode": "feed", "events": ["data Exness terbaru"]})
        print(json.dumps(result, default=str))
    elif mode == "sync":
        result = sync(c)
        write_status(c, result)
        print(json.dumps(result, default=str))
    else:
        result = {"mode": "dry", **info(c)}
        write_status(c, {"mode": "dry", "events": ["dry-run connected"]})
        print(json.dumps(result, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
