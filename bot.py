#!/usr/bin/env python3
"""GoldScalper paper bot — XAUUSD scalping strategy, paper only.
Data: XAUUSD spot via biquote MT5 feed (same instrument as the
TradingView OANDA:XAUUSD chart; small broker-to-broker differences remain).
Mirrors GoldScalper.mq5 v1.01: M5 EMA50/200 trend, M1 RSI pullback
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
PAUSE = os.path.join(HERE, "PAUSE")
CONTROL = os.path.join(HERE, "control.json")
MARKET = os.path.join(HERE, "market.json")
EXNESS = os.path.join(HERE, "exness.json")
FX = 16700.0  # USDIDR, refreshed in main()
SPREAD = 0.30
SOURCE = "biquote"
RISK_PCT = 0.005

def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())

def _bars(interval, limit):
    d = fetch(f"https://biquote.io/api/XAUUSD/ohlc?interval={interval}&limit={limit}")
    out = []
    for b in d.get("bars", []):
        t = int(datetime.strptime(b["openTime"], "%Y-%m-%dT%H:%M:%SZ")
                .replace(tzinfo=timezone.utc).timestamp())
        out.append((t, float(b["open"]), float(b["high"]),
                    float(b["low"]), float(b["close"])))
    return sorted(out)

def candles_1m(n=300):
    return _bars("1m", n)[-n:]

def candles_5m(n=288):
    return _bars("5m", n)[-n:]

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

def bot_enabled():
    if os.path.exists(PAUSE):
        return False
    try:
        with open(CONTROL) as f:
            return bool(json.load(f).get("enabled", True))
    except Exception:
        return True

def load_state():
    if os.path.exists(STATE):
        with open(STATE) as f: return json.load(f)
    return {"equity": 1000.0, "start_equity": 1000.0, "position": None,
            "trades": [], "day": "", "day_start_equity": 1000.0,
            "entries_today": 0, "cooldown_until": 0, "last_bar": 0,
            "started": datetime.now(timezone.utc).isoformat()}


def trend_at(m5, t, cl):
    """M5 EMA50/200 trend as of minute bar time t (forming M5 bucket
    close = that minute's close)."""
    closes = [c[4] for c in m5 if c[0] <= t - t % 300]
    if closes:
        closes[-1] = cl
    if len(closes) < 4:
        return "flat"
    e50, e200 = ema(closes, 50), ema(closes, 200)
    if e50[-1] > e200[-1] and closes[-1] > e50[-1] and e50[-1] > e50[-4]:
        return "up"
    if e50[-1] < e200[-1] and closes[-1] < e50[-1] and e50[-1] < e50[-4]:
        return "down"
    return "flat"

def close_position(st, events, exit_px, reason, when_ts):
    pos = st["position"]; d = 1 if pos["side"] == "long" else -1
    pnl = ((exit_px - pos["entry"]) * d - SPREAD) * pos["units"] * FX
    st["equity"] += pnl
    st["trades"].append({**pos, "exit": exit_px, "reason": reason,
                         "pnl": round(pnl, 2),
                         "closed": datetime.fromtimestamp(when_ts, timezone.utc).isoformat()})
    if pnl < 0:
        st["cooldown_until"] = when_ts + 15 * 60
    events.append(f"closed {pos['side']} {reason} pnl {pnl:+.2f}")
    st["position"] = None

def process(st, cs, price, now_ts, m5=()):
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
        trend = trend_at(m5, t, cl)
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
                and bar_end >= st["cooldown_until"] and a[i] > 0 and bot_enabled()
                and SPREAD <= 0.35 * a[i]):
            d = 1 if sig == "long" else -1
            entry = cl + d * SPREAD / 2
            dist = 1.5 * a[i]
            # oz; equity IDR. Junes 17 Dec 2026 "Abaikan risk": floor at
            # 1 oz = demo min lot 0.01, even if above the 0.5% budget,
            # so paper PnL matches the demo position actually opened.
            units = max(1.0, (st["equity"] * RISK_PCT) / (dist * FX))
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
    # halt 2% realized+unrealized: close + block
    if st["position"]:
        p0=st["position"]; d0=1 if p0["side"]=="long" else -1
        fl0=((price-p0["entry"])*d0-SPREAD)*p0["units"]*FX
        if (st["equity"]+fl0-st["day_start_equity"])/st["day_start_equity"] <= -0.02:
            close_position(st, events, price, "halt", now_ts)
    floating = 0.0
    if st["position"]:
        p = st["position"]; d = 1 if p["side"] == "long" else -1
        floating = ((price - p["entry"]) * d - SPREAD) * p["units"] * FX
    now = datetime.fromtimestamp(now_ts, timezone.utc)
    st["snapshot"] = {
        "time": now.isoformat(), "price": price,
        "trend": trend_at(m5, cs[-1][0], cs[-1][4]) if cs else "flat",
        "rsi": round(r[-1], 1) if r else 50.0,
        "atr": round(a[-1], 2) if a else 0.0,
        "ema20": round(e20[-1], 2) if e20 else price,
        "signal": signal,
        "in_session": 7 <= now.hour < 20 and not (now.weekday() == 4 and now.hour >= 18),
        "floating": round(floating, 2),
        "candles": [[c[0], c[1], c[2], c[3], c[4]] for c in cs[-120:]],
        "paused": not bot_enabled(),
        "enabled": bot_enabled(),
        "entries_today": st["entries_today"],
        "day_pnl_pct": round((st["equity"]+floating-st["day_start_equity"])/st["day_start_equity"]*100,2),
        "halted": (st["equity"]+floating-st["day_start_equity"])/st["day_start_equity"] <= -0.02,
        "spread": SPREAD, "atr_needed": round(SPREAD/0.35,2), "source": SOURCE,
        "currency": "IDR", "fx_usdidr": FX,
        "risk_budget_idr": round(st["equity"]*RISK_PCT),
    }
    sn=st["snapshot"]; tr=sn["trend"]
    pull = any(r[j]<=40 for j in range(max(0,len(r)-4),len(r)-1)) if tr=="up" else any(r[j]>=60 for j in range(max(0,len(r)-4),len(r)-1)) if tr=="down" else False
    cross = (r[-2]<50<=r[-1]) if tr=="up" and len(r)>1 else (r[-2]>50>=r[-1]) if tr=="down" and len(r)>1 else False
    reasons=[
      ("sesi","Sesi 14.00–03.00 WIB",sn["in_session"]),
      ("pause","Bot START (tidak di-stop)",not sn["paused"]),
      ("halt","Belum kena halt rugi 2%",not sn["halted"]),
      ("spread",f"Volatilitas ATR {sn["atr"]} (perlu ≥ {sn["atr_needed"]})",SPREAD<=0.35*(a[-1] if a else 0)),
      ("tren",f"Tren M5 jelas ({tr.upper()})",tr!="flat"),
      ("pullback","RSI pullback terbentuk",pull),
      ("cross","RSI cross 50 searah tren",cross),
      ("posisi","Tidak ada posisi terbuka",st["position"] is None),
      ("kuota",f"Kuota entry hari ini ({st['entries_today']}/8)",st["entries_today"]<8),
    ]
    sn["reasons"]=[{"k":k,"label":l,"ok":bool(o)} for k,l,o in reasons]
    sn["main_reason"]=next((l for k,l,o in reasons if not o),"Semua syarat lolos — menunggu bar selesai berikutnya")
    return events, floating

def main():
    global SPREAD, SOURCE, FX
    st = load_state()
    now = datetime.now(timezone.utc)
    today = datetime.fromtimestamp(time.time()-20*3600, timezone.utc).strftime("%Y-%m-%d")
    if st["day"] != today:
        st["day"] = today; st["day_start_equity"] = st["equity"]
        st["entries_today"] = 0
    # USDIDR for IDR sizing/PnL (cache fallback in state)
    try:
        FX = float(fetch("https://open.er-api.com/v6/latest/USD")["rates"]["IDR"])
        st["fx_usdidr"] = FX
    except Exception:
        FX = float(st.get("fx_usdidr", 16700.0))
    # Rebase capital to latest demo balance (Junes changed 500k -> 5,000,000)
    try:
        ex = json.load(open(EXNESS))
        bal = float(ex["balance"])
        if not st["position"] and st.get("currency") != "IDR":
            st["archived_trades"] = st.get("trades", [])
            st["trades"] = []; st["entries_today"] = 0
            st["equity"] = st["start_equity"] = st["day_start_equity"] = bal
            st["currency"] = "IDR"; st["rebased_at"] = now.isoformat()
        elif not st["position"] and abs(bal - st["start_equity"]) > 0.01 and not st["trades"]:
            st["equity"] = st["start_equity"] = st["day_start_equity"] = bal
    except Exception:
        pass
    # Primary data: latest Exness XAUUSDm candles; fallback biquote
    cs = m5 = None; price = None
    try:
        mk = json.load(open(MARKET))
        if time.time() - mk["ts"] < 180 and mk["candles_1m"]:
            cs = [tuple(c) for c in mk["candles_1m"] if c[0] + 60 <= time.time()]
            m5 = [tuple(c) for c in mk["candles_5m"]]
            price = float(mk["price"]); SOURCE = "Exness XAUUSDm"
    except Exception:
        pass
    if cs is None:
        tick = fetch("https://biquote.io/api/XAUUSD")
        price = float(tick["mid"])
        if tick.get("spread"):
            SPREAD = round(float(tick["spread"]), 2)
        cs = [c for c in candles_1m() if c[0] + 60 <= time.time()]
        m5 = candles_5m(); SOURCE = "biquote (fallback)"
    events, floating = process(st, cs, price, time.time(), m5)
    tmp=STATE+".tmp"
    with open(tmp,"w") as f: json.dump(st,f)
    os.replace(tmp,STATE)
    print(json.dumps({"price": price, "source": SOURCE,
                      "equity_idr": round(st["equity"]),
                      "floating_idr": round(floating),
                      "position": st["position"]["side"] if st["position"] else None,
                      "trades": len(st["trades"]), "events": events,
                      "trend": st["snapshot"]["trend"], "rsi": st["snapshot"]["rsi"]}))

if __name__ == "__main__":
    main()
