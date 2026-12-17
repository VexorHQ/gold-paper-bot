#!/usr/bin/env python3
"""GoldScalper paper bot — XAUUSD scalping strategy, paper only.
Data: XAUUSD spot via biquote MT5 feed (same instrument as the
TradingView OANDA:XAUUSD chart; small broker-to-broker differences remain).
AGGRESSIVE DEMO mode (Junes 17 Dec 2026): bebas buka posisi, target
agresif, buka posisi saat START, pakai semua teknik/indikator sebagai
voting arah (EMA/SMA, RSI, MACD, Stochastic, Bollinger, ADX, CCI,
Williams %R, ROC, Ichimoku, Donchian, VWAP, Parabolic SAR, ATR, tren
M5). SL/TP TETAP: SL 2xATR, TP RR1.5, time-exit 20m (BE 0.8R dihapus
17 Dec: backtest candle hari itu BE membunuh pemenang yang sempat
turun dulu; anti-chase |harga-EMA20|<=1.2xATR, cooldown SL 3m).
Risk cap diabaikan untuk demo (lot minimum 0.01 selalu diizinkan),
maks 50 entry/hari, halt katastrofe -10%/hari. Gate entry longgar
(vote |score|>=2/16, RSI 45-75 long / 25-55 short, cooldown SL 1m).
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
MAX_ENTRIES = 50
HALT_PCT = 0.10
VOTE_MIN = 2          # loosened 17 Dec: was 6/16, waited too long
SL_COOLDOWN_SEC = 300  # backtest 17 Dec eve: cooldown 5m best of 3/5/10/15
EXT_MAX_ATR = 0.8      # anti-chase; backtest PAXG 45d: 0.8 >> 1.2 both halves
TIME_EXIT_SEC = 60*60  # backtest: 20m time-exit cut winners; 60m best balance
RSI_LONG_MIN, RSI_LONG_MAX = 45, 75
RSI_SHORT_MIN, RSI_SHORT_MAX = 25, 55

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

def sma(vals, period):
    return sum(vals[-period:]) / min(period, len(vals)) if vals else 0.0

def stdev(vals):
    m = sum(vals) / len(vals)
    return (sum((v - m) ** 2 for v in vals) / len(vals)) ** 0.5

def indicator_vote(cs, m5):
    """All-techniques direction vote on completed M1 bars (+M5 trend).
    Returns (direction, score, detail dict). +1 bullish / -1 bearish
    per technique; ATR/ADX measure strength, not direction alone."""
    closes = [c[4] for c in cs]; highs = [c[2] for c in cs]; lows = [c[3] for c in cs]
    cl = closes[-1]; votes = {}
    e20 = ema(closes, 20)[-1]; e50 = ema(closes, 50)[-1]; e200 = ema(closes, 200)[-1]
    votes["EMA20"] = 1 if cl > e20 else -1
    votes["EMA50/200"] = 1 if e50 > e200 else -1
    votes["SMA20/50"] = 1 if sma(closes, 20) > sma(closes, 50) else -1
    tr = trend_at(m5, cs[-1][0], cl)
    votes["TrenM5"] = 1 if tr == "up" else -1 if tr == "down" else (1 if cl > e20 else -1)
    r = rsi(closes)[-1]
    votes["RSI"] = 1 if r >= 50 else -1
    macd_line = [a - b for a, b in zip(ema(closes, 12), ema(closes, 26))]
    macd_sig = ema(macd_line, 9)[-1]
    votes["MACD"] = 1 if macd_line[-1] > macd_sig else -1
    hh, ll = max(highs[-14:]), min(lows[-14:])
    stoch = 100 * (cl - ll) / (hh - ll) if hh > ll else 50.0
    votes["Stochastic"] = 1 if stoch >= 50 else -1
    mid, sd = sma(closes, 20), stdev(closes[-20:])
    pct_b = (cl - (mid - 2 * sd)) / (4 * sd) if sd else 0.5
    votes["Bollinger"] = 1 if pct_b >= 0.5 else -1
    tp_ = [(h + l + c) / 3 for h, l, c in zip(highs, lows, closes)]
    md = sum(abs(x - sma(tp_, 20)) for x in tp_[-20:]) / 20
    cci = (tp_[-1] - sma(tp_, 20)) / (0.015 * md) if md else 0.0
    votes["CCI"] = 1 if cci >= 0 else -1
    willr = -100 * (hh - cl) / (hh - ll) if hh > ll else -50.0
    votes["WilliamsR"] = 1 if willr >= -50 else -1
    roc = 100 * (cl / closes[-11] - 1) if len(closes) > 10 and closes[-11] else 0.0
    votes["ROC"] = 1 if roc >= 0 else -1
    tenkan = (max(highs[-9:]) + min(lows[-9:])) / 2
    kijun = (max(highs[-26:]) + min(lows[-26:])) / 2
    votes["Ichimoku"] = 1 if tenkan > kijun else -1
    don_mid = (max(highs[-20:]) + min(lows[-20:])) / 2
    votes["Donchian"] = 1 if cl > don_mid else -1
    vwap = sma(tp_, 60)
    votes["VWAP"] = 1 if cl > vwap else -1
    # Parabolic SAR (simplified, last 60 bars)
    sar, ep, af, up = lows[-60], highs[-60], 0.02, True
    for h, l in zip(highs[-59:], lows[-59:]):
        sar = sar + af * (ep - sar)
        if up:
            if l < sar: up, sar, ep, af = False, ep, l, 0.02
            elif h > ep: ep, af = h, min(af + 0.02, 0.2)
        else:
            if h > sar: up, sar, ep, af = True, ep, h, 0.02
            elif l < ep: ep, af = l, min(af + 0.02, 0.2)
    votes["ParabolicSAR"] = 1 if up else -1
    # ADX strength (Wilder, simplified) — reported, votes with DI direction
    pdm = ndm = tr_sum = 0.0
    for i in range(max(1, len(cs) - 28), len(cs)):
        up_m, dn_m = highs[i] - highs[i-1], lows[i-1] - lows[i]
        pdm += up_m if up_m > dn_m and up_m > 0 else 0
        ndm += dn_m if dn_m > up_m and dn_m > 0 else 0
        tr_sum += max(highs[i] - lows[i], abs(highs[i] - closes[i-1]), abs(lows[i] - closes[i-1]))
    pdi = 100 * pdm / tr_sum if tr_sum else 0; ndi = 100 * ndm / tr_sum if tr_sum else 0
    adx = 100 * abs(pdi - ndi) / (pdi + ndi) if (pdi + ndi) else 0
    votes["ADX_DI"] = 1 if pdi >= ndi else -1
    score = sum(votes.values())
    direction = "long" if score > 0 or (score == 0 and cl >= e20) else "short"
    detail = {"votes": votes, "score": score, "total": len(votes),
              "rsi": round(r, 1), "macd_hist": round(macd_line[-1] - macd_sig, 3),
              "stochastic": round(stoch, 1), "bollinger_pct_b": round(pct_b, 2),
              "cci": round(cci, 1), "williams_r": round(willr, 1),
              "roc_pct": round(roc, 3), "adx": round(adx, 1),
              "ema20": round(e20, 2), "vwap": round(vwap, 2)}
    return direction, score, detail

def lot_setting():
    try:
        lot = round(float(json.load(open(os.path.join(HERE, "lot.json")))["lot"]), 2)
        return lot if 0.01 <= lot <= 0.10 else 0.01
    except Exception:
        return 0.01

def bot_enabled():
    if os.path.exists(PAUSE):
        return False
    try:
        with open(CONTROL) as f:
            return bool(json.load(f).get("enabled", True))
    except Exception:
        return True

def in_session_ts(ts):
    """Entry session 07-20 UTC (14:00-03:00 WIB). Backtest PAXG 45d:
    session filter was the single biggest loss reducer."""
    h = datetime.fromtimestamp(ts, timezone.utc).hour
    return 7 <= h < 20

def margin_ok(price):
    """Skip entry if estimated MT5 margin exceeds free margin, so paper
    never opens a position the demo cannot mirror (lot 0.05 needs
    ~Rp3.4jt margin). Missing/stale data = allow (old behaviour)."""
    try:
        ex = json.load(open(EXNESS))
        if time.time() - datetime.fromisoformat(ex["last_sync"].replace("Z","+00:00")).timestamp() > 300:
            return True
        lev = float(ex.get("leverage") or 100)
        need = lot_setting() * 100 * price * FX / lev
        return need <= float(ex.get("free_margin", 1e18))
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
    pnl = ((exit_px - pos["entry"]) * d - SPREAD/2) * pos["units"] * FX
    st["equity"] += pnl
    st["trades"].append({**pos, "exit": exit_px, "reason": reason,
                         "pnl": round(pnl, 2),
                         "closed": datetime.fromtimestamp(when_ts, timezone.utc).isoformat()})
    st["cooldown_until"] = when_ts + SL_COOLDOWN_SEC if reason == "SL" else 0
    events.append(f"closed {pos['side']} {reason} pnl {pnl:+.2f}")
    st["position"] = None

def process(st, cs, price, now_ts, m5=()):
    """Replay every completed 1m bar newer than st['last_bar'].
    Entries only on bars ending within 12 minutes of now (no stale
    backfill trades after downtime); position management replays all
    new bars via high/low, SL before TP when both are touched."""
    closes = [c[4] for c in cs]
    e20 = ema(closes, 20); r = rsi(closes); a = atr(cs)
    if st.get("cooldown_until", 0) > now_ts + SL_COOLDOWN_SEC:
        # State written before the gate was loosened may carry the old
        # old longer SL cooldown; cap it at last SL close + cooldown.
        cap = now_ts + SL_COOLDOWN_SEC
        for tr in reversed(st.get("trades", [])):
            if tr.get("reason") == "SL" and tr.get("closed"):
                try:
                    cap = datetime.fromisoformat(tr["closed"]).timestamp() + SL_COOLDOWN_SEC
                except Exception:
                    pass
                break
        st["cooldown_until"] = min(st["cooldown_until"], cap)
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
                # Gap through SL fills at the bar open, not at SL price.
                fill = min(op, pos["sl"]) if d > 0 else max(op, pos["sl"])
                close_position(st, events, fill, "SL", bar_end); pos = None
            elif hit_tp:
                fill = max(op, pos["tp"]) if d > 0 else min(op, pos["tp"])
                close_position(st, events, fill, "TP", bar_end); pos = None
            elif bar_end - pos["opened"] >= TIME_EXIT_SEC:
                close_position(st, events, cl, "time", bar_end); pos = None
        # --- entry signal on this bar ---
        if i < 4 or bar_end < now_ts - 12 * 60:
            continue
        # Aggressive demo: momentum direction, no pullback/cross/session/
        # cooldown gates. Full indicator vote decides forced START entry
        # below; in-loop entry uses trend/EMA/RSI momentum.
        trend = trend_at(m5, t, cl)
        sig = "none"; _vs = 0
        if (trend == "up" or (trend == "flat" and cl > e20[i])) and cl > e20[i] and RSI_LONG_MIN <= r[i] < RSI_LONG_MAX:
            sig = "long"
        elif (trend == "down" or (trend == "flat" and cl < e20[i])) and cl < e20[i] and RSI_SHORT_MIN < r[i] <= RSI_SHORT_MAX:
            sig = "short"
        if i == todo[-1]:
            signal = sig
        daily_pnl_pct = (st["equity"] - st["day_start_equity"]) / st["day_start_equity"]
        if sig != "none" and not st["position"] and i >= 60:
            _vd, _vs, _ = indicator_vote(cs[:i+1], m5)
            if _vd != sig or abs(_vs) < VOTE_MIN:
                sig = "none"
            if a[i] > 0 and abs(cl - e20[i]) > EXT_MAX_ATR * a[i]:
                sig = "none"  # anti-chase: harga sudah lari dari EMA20
        if (sig != "none" and not st["position"]
                and st["entries_today"] < MAX_ENTRIES and daily_pnl_pct > -HALT_PCT
                and a[i] > 0 and bot_enabled() and in_session_ts(bar_end) and margin_ok(cl) and bar_end >= st.get("cooldown_until",0)):
            d = 1 if sig == "long" else -1
            entry = cl + d * SPREAD / 2
            dist = 2.0 * a[i]  # wider SL: 1.5xATR was noise-stopped 6/7
            # oz; equity IDR. Junes 17 Dec 2026 "Abaikan risk": floor at
            # 1 oz = demo min lot 0.01, even if above the 0.5% budget,
            # so paper PnL matches the demo position actually opened.
            units = lot_setting() * 100.0  # oz, exactly the web lot setting
            st["position"] = {"side": sig, "entry": entry,
                              "sl": entry - d * dist, "tp": entry + d * 1.5 * dist,
                              "risk_dist": dist, "units": units, "be": False,
                              "opened": bar_end, "vote_score": _vs,
                              "opened_iso": datetime.fromtimestamp(bar_end, timezone.utc).isoformat()}
            st["entries_today"] += 1
            events.append(f"opened {sig} @ {entry:.2f} sl {entry-d*dist:.2f} tp {entry+d*1.5*dist:.2f}")
    if cs:
        st["last_bar"] = cs[-1][0]
    # --- OPEN ON START (aggressive demo, Junes 17 Dec 2026) ---
    # Whenever bot is START/enabled and flat with fresh data, open a
    # position immediately in the all-indicator vote direction.
    # SL/TP kept exactly: SL 1.5xATR, TP RR1.5.
    ind_dir, ind_score, ind_detail = indicator_vote(cs, m5) if len(cs) >= 60 else ("long", 0, {})
    st["_indicators"] = ind_detail
    daily_pnl_pct = (st["equity"] - st["day_start_equity"]) / st["day_start_equity"]
    fresh = cs and now_ts - (cs[-1][0] + 60) < 5 * 60
    extended = a[-1] > 0 and abs(price - e20[-1]) > EXT_MAX_ATR * a[-1]
    rsi_ok = (RSI_LONG_MIN <= r[-1] < RSI_LONG_MAX) if ind_dir == "long" else (RSI_SHORT_MIN < r[-1] <= RSI_SHORT_MAX)
    if (not st["position"] and bot_enabled() and fresh and in_session_ts(now_ts) and margin_ok(price) and a[-1] > 0 and not extended and rsi_ok
            and abs(ind_score) >= VOTE_MIN and now_ts >= st.get("cooldown_until",0)
            and st["entries_today"] < MAX_ENTRIES and daily_pnl_pct > -HALT_PCT):
        d = 1 if ind_dir == "long" else -1
        entry = price + d * SPREAD / 2
        dist = 2.0 * a[-1]
        units = lot_setting() * 100.0
        st["position"] = {"side": ind_dir, "entry": entry,
                          "sl": entry - d * dist, "tp": entry + d * 1.5 * dist,
                          "risk_dist": dist, "units": units, "be": False,
                          "opened": int(now_ts),
                          "opened_iso": datetime.fromtimestamp(now_ts, timezone.utc).isoformat(),
                          "vote_score": ind_score}
        st["entries_today"] += 1
        signal = ind_dir
        events.append(f"opened {ind_dir} @ {entry:.2f} sl {entry-d*dist:.2f} tp {entry+d*1.5*dist:.2f} vote {ind_score:+d}")
    # --- final live-price check (between bars) ---
    pos = st["position"]
    if pos:
        d = 1 if pos["side"] == "long" else -1
        if (price - pos["sl"]) * d <= 0:
            close_position(st, events, pos["sl"], "SL", now_ts)
        elif (price - pos["tp"]) * d >= 0:
            close_position(st, events, pos["tp"], "TP", now_ts)
        elif now_ts - pos["opened"] >= TIME_EXIT_SEC:
            close_position(st, events, price, "time", now_ts)
    # halt katastrofe 10% realized+unrealized: close + block
    if st["position"]:
        p0=st["position"]; d0=1 if p0["side"]=="long" else -1
        fl0=((price-p0["entry"])*d0-SPREAD/2)*p0["units"]*FX
        if (st["equity"]+fl0-st["day_start_equity"])/st["day_start_equity"] <= -HALT_PCT:
            close_position(st, events, price, "halt", now_ts)
    floating = 0.0
    if st["position"]:
        p = st["position"]; d = 1 if p["side"] == "long" else -1
        floating = ((price - p["entry"]) * d - SPREAD/2) * p["units"] * FX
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
        "halted": (st["equity"]+floating-st["day_start_equity"])/st["day_start_equity"] <= -HALT_PCT,
        "spread": SPREAD, "atr_needed": 0, "mode": "aggressive-demo", "indicators": st.get("_indicators", {}), "source": SOURCE,
        "currency": "IDR", "fx_usdidr": FX,
        "risk_budget_idr": round(st["equity"]*RISK_PCT), "lot_setting": lot_setting(),
    }
    sn=st["snapshot"]; tr=sn["trend"]; ind=sn.get("indicators",{})
    reasons=[
      ("mode","Mode agresif demo — bebas buka posisi",True),
      ("pause","Bot START (tidak di-stop)",not sn["paused"]),
      ("halt","Belum kena halt katastrofe 10%",not sn["halted"]),
      ("indikator",f"Voting semua indikator {ind.get('score',0):+d}/{ind.get('total',0)} (gate |score|>={VOTE_MIN})",abs(ind.get('score',0))>=VOTE_MIN),
      ("sltp","SL 2×ATR + TP RR 1,5 + time-exit 60m, anti-chase 0,8×ATR, sesi 14-03 WIB",True),
      # Actual entry blockers must be visible (17 Dec 2026: vote +16
      # but price 2.2xATR above EMA20, dashboard wrongly said
      # "posisi dibuka run berikut" while anti-chase blocked entry).
      ("antichase",f"Anti-chase: harga {abs(price-e20[-1]):.2f} dari EMA20 (batas {EXT_MAX_ATR*a[-1]:.2f})"
                   + (" — terlalu jauh, menunggu harga mendekat" if extended else " — aman"),
       not extended),
      ("rsi",f"RSI {r[-1]:.1f} untuk {ind_dir}" + ("" if rsi_ok else " — di luar zona entry"),rsi_ok),
      ("sesi","Sesi trading 14.00–03.00 WIB" + ("" if in_session_ts(now_ts) else " — di luar sesi"),
       in_session_ts(now_ts)),
      ("cooldown","Cooldown setelah SL selesai" if now_ts>=st.get("cooldown_until",0)
                  else f"Cooldown SL sampai {datetime.fromtimestamp(st['cooldown_until'],timezone.utc).strftime('%H:%M')} UTC",
       now_ts>=st.get("cooldown_until",0)),
      ("margin","Margin cukup untuk lot "+f"{lot_setting():.2f}",margin_ok(price)),
      ("posisi","Posisi terbuka" if st["position"] else "Flat — menunggu semua gate lolos",True),
      ("kuota",f"Kuota entry hari ini ({st['entries_today']}/{MAX_ENTRIES})",st["entries_today"]<MAX_ENTRIES),
    ]
    sn["reasons"]=[{"k":k,"label":l,"ok":bool(o)} for k,l,o in reasons]
    sn["main_reason"]=("Posisi terbuka, menunggu SL/TP" if st["position"]
                       else next((l for k,l,o in reasons if not o),
                                 "Flat + START — semua gate lolos, posisi dibuka run berikut"))
    st.pop("_indicators", None)
    if len(st.get("trades", [])) > 500:
        st["trades"] = st["trades"][-500:]
    return events, floating

def main():
    global SPREAD, SOURCE, FX
    st = load_state()
    now = datetime.now(timezone.utc)
    today = datetime.fromtimestamp(time.time()+4*3600, timezone.utc).strftime("%Y-%m-%d")  # day resets 03:00 WIB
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
        elif not st["position"] and ex.get("positions", 1) == 0:
            # Paper PnL drifts from MT5 fills/spread; anchor to real
            # demo balance whenever both sides are flat.
            delta = bal - st["equity"]
            if abs(delta) > 0.01:
                st["equity"] = bal
                st["day_start_equity"] += delta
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
            if mk.get("spread"):
                SPREAD = round(float(mk["spread"]), 3)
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
