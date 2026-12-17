#!/usr/bin/env python3
"""LoopbackGold paper bot — XAUUSD scalping strategy, paper only.
Data: Coinbase PAXG-USD 1m (tokenized gold proxy, not broker XAUUSD feed).
Mirrors LoopbackGoldScalper.mq5 v1.01: M5 EMA50/200 trend, M1 RSI pullback
cross 50 + close vs EMA20, SL 1.5xATR, TP RR1.5, breakeven 1R, time-exit
45m, risk 0.5% equity/trade, spread assumption 0.30, session 07-20 UTC,
max 8 entries/day, daily halt -2%, cooldown 15m after loss. No real orders.
State in state.json next to this file. Prints one JSON line summary.
Cron runs every 5m, so each run replays every new completed 1m bar
(entry + SL/TP/BE/time management per bar), not just the last bar."""
import json, os, sys, time, urllib.request
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, "state.json")
SPREAD = 0.30
RISK_PCT = 0.005

def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())

def candles_1m(n=1500):
    out, end = [], int(time.time())
    while len(out) < n:
        start = end - 300 * 60
        fmt = lambda t: datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        rows = fetch(f"https://api.exchange.coinbase.com/products/PAXG-USD/candles"
                     f"?granularity=60&start={fmt(start)}&end={fmt(end)}")
        if not rows: break
        out += rows
        end = start
    seen = {}
    for t, lo, hi, op, cl, vol in out:
        seen[t] = (t, op, hi, lo, cl)
    return [seen[t] for t in sorted(seen)][-n:]

def ema(vals, period):
    k = 2 / (period + 1); e = vals[0]; res = [e]
    for v in vals[1:]:
        e = v * k + e * (1 - k); res.append(e)
    return res

def rsi(closes, period=14):
    gains = losses = 0.0; out = [50.0] * len(closes)
    for i in range(1, len(closes)):
        d = closes[i] - closes[i-1]
        if i <= period:
            gains += max(d, 0); losses += max(-d, 0)
            if i == period:
                gains /= period; losses /= period
        else:
            gains = (gains * (period-1) + max(d, 0)) / period
            losses = (losses * (period-1) + max(-d, 0)) / period
        if i >= period:
            out[i] = 100.0 if losses == 0 else 100 - 100 / (1 + gains / losses)
    return out

def atr(candles, period=14):
    out = [0.0] * len(candles); a = None
    for i in range(1, len(candles)):
        _, _, hi, lo, cl = candles[i]; pc = candles[i-1][4]
        tr = max(hi - lo, abs(hi - pc), abs(lo - pc))
        a = tr if a is None else (a * (period-1) + tr) / period
        out[i] = a
    return out

def load_state():
    if os.path.exists(STATE):
        with open(STATE) as f: return json.load(f)
    return {"equity": 1000.0, "start_equity": 1000.0, "position": None,
            "trades": [], "day": "", "day_start_equity": 1000.0,
            "entries_today": 0, "cooldown_until": 0, "last_bar": 0,
            "started": datetime.now(timezone.utc).isoformat()}


def trend_at(cs, i):
    """M5 EMA50/200 trend as of minute bar i (forming M5 bucket close =
    that minute's close), matching what a 1-minute check would have seen."""
    m5 = {}
    for t, op, hi, lo, cl in cs[:i + 1]:
        m5[t - t % 300] = cl
    m5c = [m5[t] for t in sorted(m5)]
    if len(m5c) < 4:
        return "flat"
    e50, e200 = ema(m5c, 50), ema(m5c, 200)
    if e50[-1] > e200[-1] and m5c[-1] > e50[-1] and e50[-1] > e50[-4]:
        return "up"
    if e50[-1] < e200[-1] and m5c[-1] < e50[-1] and e50[-1] < e50[-4]:
        return "down"
    return "flat"

def close_position(st, events, exit_px, reason, when_ts):
    pos = st["position"]; d = 1 if pos["side"] == "long" else -1
    pnl = (exit_px - pos["entry"]) * d * pos["units"] - SPREAD * pos["units"]
    st["equity"] += pnl
    st["trades"].append({**pos, "exit": exit_px, "reason": reason,
                         "pnl": round(pnl, 2),
                         "closed": datetime.fromtimestamp(when_ts, timezone.utc).isoformat()})
    if pnl < 0:
        st["cooldown_until"] = when_ts + 15 * 60
    events.append(f"closed {pos['side']} {reason} pnl {pnl:+.2f}")
    st["position"] = None

def process(st, cs, price, now_ts):
    """Replay every completed 1m bar newer than st['last_bar'].
    Entries only on bars ending within 12 minutes of now (no stale
    backfill trades after downtime); position management replays all
    new bars via high/low, SL before TP when both are touched."""
    closes = [c[4] for c in cs]
    e20 = ema(closes, 20); r = rsi(closes); a = atr(cs)
    events = []; signal = "none"
    if st["last_bar"]:
        todo = [i for i, c in enumerate(cs) if c[0] > st["last_bar"]]
    else:
        todo = [len(cs) - 1] if cs else []
    for i in todo:
        t, op, hi, lo, cl = cs[i]
        bar_end = t + 60
        pos = st["position"]
        # --- manage open position on this bar (not the entry bar) ---
        if pos and bar_end > pos["opened"]:
            d = 1 if pos["side"] == "long" else -1
            hit_sl = lo <= pos["sl"] if d > 0 else hi >= pos["sl"]
            hit_tp = hi >= pos["tp"] if d > 0 else lo <= pos["tp"]
            if hit_sl:
                close_position(st, events, pos["sl"], "SL", bar_end); pos = None
            elif hit_tp:
                close_position(st, events, pos["tp"], "TP", bar_end); pos = None
            elif bar_end - pos["opened"] >= 45 * 60:
                close_position(st, events, cl, "time", bar_end); pos = None
            elif not pos["be"] and ((hi - pos["entry"]) if d > 0 else (pos["entry"] - lo)) >= pos["risk_dist"]:
                pos["sl"] = pos["entry"]; pos["be"] = True
                events.append("breakeven")
        # --- entry signal on this bar ---
        if i < 4 or bar_end < now_ts - 12 * 60:
            continue
        dt = datetime.fromtimestamp(t, timezone.utc)
        in_session = 7 <= dt.hour < 20 and not (dt.weekday() == 4 and dt.hour >= 18)
        trend = trend_at(cs, i)
        pull_long = any(r[j] <= 40 for j in range(i - 3, i))
        pull_short = any(r[j] >= 60 for j in range(i - 3, i))
        cross_up = r[i - 1] < 50 <= r[i] < 70
        cross_dn = r[i - 1] > 50 >= r[i] > 30
        near = abs(cl - e20[i]) <= a[i]
        sig = "none"
        if trend == "up" and pull_long and cross_up and cl > e20[i] and cl > op and near:
            sig = "long"
        elif trend == "down" and pull_short and cross_dn and cl < e20[i] and cl < op and near:
            sig = "short"
        if i == todo[-1]:
            signal = sig
        daily_pnl_pct = (st["equity"] - st["day_start_equity"]) / st["day_start_equity"]
        if (sig != "none" and not st["position"] and in_session
                and st["entries_today"] < 8 and daily_pnl_pct > -0.02
                and bar_end >= st["cooldown_until"] and a[i] > 0
                and SPREAD <= 0.35 * a[i]):
            d = 1 if sig == "long" else -1
            entry = cl + d * SPREAD / 2
            dist = 1.5 * a[i]
            units = (st["equity"] * RISK_PCT) / dist
            st["position"] = {"side": sig, "entry": entry,
                              "sl": entry - d * dist, "tp": entry + d * 1.5 * dist,
                              "risk_dist": dist, "units": units, "be": False,
                              "opened": bar_end,
                              "opened_iso": datetime.fromtimestamp(bar_end, timezone.utc).isoformat()}
            st["entries_today"] += 1
            events.append(f"opened {sig} @ {entry:.2f} sl {entry-d*dist:.2f} tp {entry+d*1.5*dist:.2f}")
    if cs:
        st["last_bar"] = cs[-1][0]
    # --- final live-price check (between bars) ---
    pos = st["position"]
    if pos:
        d = 1 if pos["side"] == "long" else -1
        if (price - pos["sl"]) * d <= 0:
            close_position(st, events, pos["sl"], "SL", now_ts)
        elif (price - pos["tp"]) * d >= 0:
            close_position(st, events, pos["tp"], "TP", now_ts)
        elif now_ts - pos["opened"] >= 45 * 60:
            close_position(st, events, price, "time", now_ts)
    floating = 0.0
    if st["position"]:
        p = st["position"]; d = 1 if p["side"] == "long" else -1
        floating = (price - p["entry"]) * d * p["units"] - SPREAD * p["units"]
    now = datetime.fromtimestamp(now_ts, timezone.utc)
    st["snapshot"] = {
        "time": now.isoformat(), "price": price,
        "trend": trend_at(cs, len(cs) - 1) if cs else "flat",
        "rsi": round(r[-1], 1) if r else 50.0,
        "atr": round(a[-1], 2) if a else 0.0,
        "ema20": round(e20[-1], 2) if e20 else price,
        "signal": signal,
        "in_session": 7 <= now.hour < 20 and not (now.weekday() == 4 and now.hour >= 18),
        "floating": round(floating, 2),
        "candles": [[c[0], c[1], c[2], c[3], c[4]] for c in cs[-120:]],
    }
    return events, floating

def main():
    st = load_state()
    now = datetime.now(timezone.utc)
    today = now.strftime("%Y-%m-%d")
    if st["day"] != today:
        st["day"] = today; st["day_start_equity"] = st["equity"]
        st["entries_today"] = 0
    tick = fetch("https://api.exchange.coinbase.com/products/PAXG-USD/ticker")
    price = float(tick["price"])
    cs = candles_1m()
    cs = [c for c in cs if c[0] + 60 <= time.time()]
    events, floating = process(st, cs, price, time.time())
    with open(STATE, "w") as f: json.dump(st, f)
    print(json.dumps({"price": price, "equity": round(st["equity"], 2),
                      "floating": round(floating, 2),
                      "position": st["position"]["side"] if st["position"] else None,
                      "trades": len(st["trades"]), "events": events,
                      "trend": st["snapshot"]["trend"], "rsi": st["snapshot"]["rsi"]}))

if __name__ == "__main__":
    main()
