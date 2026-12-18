#!/usr/bin/env python3
"""GoldScalper paper bot — XAUUSD scalping strategy, paper only.
Data: XAUUSD spot via biquote MT5 feed (same instrument as the
TradingView OANDA:XAUUSD chart; small broker-to-broker differences remain).
AGGRESSIVE DEMO mode (Junes 17 Dec 2026): bebas buka posisi, target
agresif, buka posisi saat START, pakai semua teknik/indikator sebagai
voting arah (EMA/SMA, RSI, MACD, Stochastic, Bollinger, ADX, CCI,
Williams %R, ROC, Ichimoku, Donchian, VWAP, Parabolic SAR, ATR, tren
M5). SL/TP TETAP: SL 2xATR, TP RR1.5, time-exit 60m.
18 Dec 18:49 WIB Junes: "Coba ubah aturan agar los dapat di
minimalkan". Entry kini melewati gate berbasis observasi 107 trade:
ATR minimum, anti-chase ujung range/jauh EMA20, tidak melawan tren
M5, RSI/Stochastic tidak ekstrem, vote minimum, dan cooldown sesudah
close/SL beruntun. Lot web, SL 2xATR, TP RR1.5 tidak diubah.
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
ENTRY_LOG = os.path.join(HERE, "entry_conditions.jsonl")
FX = 16700.0  # USDIDR, refreshed in main()
SPREAD = 0.30
SOURCE = "biquote"
MARKET_TS = 0
RISK_PCT = 0.005
HALT_PCT = 0.10  # snapshot label only; no longer blocks always-open demo entry
SL_COOLDOWN_SEC = 5*60
CLOSE_COOLDOWN_SEC = 2*60
SL_STREAK_COOLDOWN_SEC = 15*60
MIN_ATR = 1.75  # SL<3.5pt: win 32%, net negatif; SL>=3.5: win 57%
MAX_EMA20_DIST_ATR = 1.0
MIN_VOTE_ABS = 4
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
              "ema20": round(e20, 2), "ema50": round(e50, 2),
              "ema200": round(e200, 2), "sma20": round(sma(closes, 20), 2),
              "sma50": round(sma(closes, 50), 2),
              "macd": round(macd_line[-1], 3),
              "macd_signal": round(macd_sig, 3),
              "bb_mid": round(mid, 2), "bb_sd": round(sd, 3),
              "donchian_mid": round(don_mid, 2),
              "tenkan": round(tenkan, 2), "kijun": round(kijun, 2),
              "pdi": round(pdi, 1), "ndi": round(ndi, 1),
              "range14": round(hh - ll, 3), "vwap": round(vwap, 2)}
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
    if not os.path.exists(CONTROL):
        return True
    try:
        with open(CONTROL) as f:
            return bool(json.load(f).get("enabled", True))
    except Exception:
        return False  # corrupt control must never override a STOP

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
            return False  # stale margin data: do not entry blind
        lev = float(ex.get("leverage") or 100)
        need = lot_setting() * 100 * price * FX / lev
        if ex.get("free_margin") is None:
            return False
        return need <= float(ex["free_margin"])
    except Exception:
        return False


def _r(x, nd=3):
    try:
        return round(float(x), nd)
    except Exception:
        return None

def entry_market(cs, price, atr_val, detail, trend, ts, path, side, dist, st):
    """Snapshot kondisi market saat entry (observasi Junes 18 Des 2026:
    catat kondisi tiap entry untuk analisis penyebab loss per kondisi
    market). Murni pencatatan — TIDAK dipakai gate/strategi apa pun,
    arah/lot/SL/TP tidak berubah karenanya."""
    detail = detail or {}
    closes = [c[4] for c in cs]; highs = [c[2] for c in cs]; lows = [c[3] for c in cs]
    atr_v = float(atr_val or 0)
    def atr_units(x):
        return _r(x / atr_v, 2) if atr_v > 0 and x is not None else None
    def ret(n):
        return _r((closes[-1] - closes[-1 - n]) / atr_v, 2) if len(closes) > n and atr_v > 0 else None
    def rng(n):
        seg = cs[-n:]
        return _r((max(c[2] for c in seg) - min(c[3] for c in seg)) / atr_v, 2) if seg and atr_v > 0 else None
    streak = 0
    for i in range(len(closes) - 1, 0, -1):
        d = closes[i] - closes[i - 1]
        if d == 0:
            break
        sg = 1 if d > 0 else -1
        if streak == 0:
            streak = sg
        elif (streak > 0) == (sg > 0):
            streak += sg
        else:
            break
    last = cs[-1] if cs else (0, price, price, price, price)
    body = abs(last[4] - last[1]); last_rng = last[2] - last[3]
    hi60 = max(highs[-60:]) if highs else price
    lo60 = min(lows[-60:]) if lows else price
    wib = datetime.fromtimestamp(ts + 7 * 3600, timezone.utc)
    utc = datetime.fromtimestamp(ts, timezone.utc)
    votes = detail.get("votes") or {}
    want = 1 if side == "long" else -1
    ema20, ema50, vwap = detail.get("ema20"), detail.get("ema50"), detail.get("vwap")
    return {
        "path": path, "hour_wib": wib.hour, "weekday_wib": wib.weekday(),
        "session_utc": ("asia" if utc.hour < 7 else "london" if utc.hour < 13
                        else "new_york" if utc.hour < 20 else "late"),
        "in_session": in_session_ts(ts),
        "price": _r(price, 3), "spread": _r(SPREAD, 3),
        "spread_atr": atr_units(SPREAD),
        "atr": _r(atr_v, 3), "atr_pct": _r(100 * atr_v / price, 4) if price else None,
        "sl_dist": _r(dist, 3), "sl_atr_mult": atr_units(dist),
        "trend_m5": trend, "rsi": detail.get("rsi"), "adx": detail.get("adx"),
        "pdi": detail.get("pdi"), "ndi": detail.get("ndi"),
        "macd_hist": detail.get("macd_hist"),
        "macd_hist_atr": atr_units(detail.get("macd_hist")),
        "stochastic": detail.get("stochastic"),
        "bollinger_pct_b": detail.get("bollinger_pct_b"),
        "cci": detail.get("cci"), "williams_r": detail.get("williams_r"),
        "roc_pct": detail.get("roc_pct"),
        "ema20": ema20, "ema50": ema50, "ema200": detail.get("ema200"),
        "dist_ema20_atr": atr_units(price - ema20) if ema20 else None,
        "dist_vwap_atr": atr_units(price - vwap) if vwap else None,
        "ema20_50_gap_atr": atr_units(ema20 - ema50) if ema20 and ema50 else None,
        "vote_score": detail.get("score"), "vote_total": detail.get("total"),
        "votes_agree": sum(1 for v in votes.values() if v == want),
        "votes": votes,
        "ret_5m_atr": ret(5), "ret_15m_atr": ret(15), "ret_60m_atr": ret(60),
        "range_15m_atr": rng(15), "range_60m_atr": rng(60),
        "pos_in_60m_range": _r((price - lo60) / (hi60 - lo60), 3) if hi60 > lo60 else None,
        "close_streak": streak,
        "last_candle_body_pct": _r(100 * body / last_rng, 1) if last_rng > 0 else None,
        "lot": lot_setting(), "equity_idr": round(st.get("equity") or 0),
        "entry_no_today": (st.get("entries_today") or 0) + 1, "source": SOURCE,
    }

def record_entry(pos):
    """Append-only entry_conditions.jsonl (lokal, gitignored). Posisi
    juga membawa entry_id+market, jadi trade tertutup mewarisinya dan
    hasil bisa di-join ke kondisi entry. Gagal log tidak mengganggu
    entry/strategi."""
    try:
        rec = {"entry_id": pos.get("entry_id"),
               "opened_iso": pos.get("opened_iso"), "side": pos.get("side"),
               "entry": _r(pos.get("entry"), 3), "sl": _r(pos.get("sl"), 3),
               "tp": _r(pos.get("tp"), 3), "units": pos.get("units"),
               "vote_score": pos.get("vote_score"), "market": pos.get("market")}
        with open(ENTRY_LOG, "a") as f:
            f.write(json.dumps(rec) + "\n")
    except Exception:
        pass

def entry_gate(cs, side, price, atr_val, detail, trend, ts, st):
    """Loss-minimisation gates from observed demo trades. Returns
    (ok, blockers). Existing positions are never closed by this gate."""
    blockers = []
    detail = detail or {}
    if atr_val < MIN_ATR:
        blockers.append(f"ATR {atr_val:.2f} < {MIN_ATR:.2f} (SL terlalu sempit/noise)")
    if (side == "long" and trend == "down") or (side == "short" and trend == "up"):
        blockers.append(f"melawan tren M5 {trend}")
    score = detail.get("score") or 0
    if abs(score) < MIN_VOTE_ABS or (side == "long") != (score > 0):
        blockers.append(f"vote {score:+d} belum cukup searah")
    ema20 = detail.get("ema20")
    if ema20 and atr_val > 0:
        dist = (price - ema20) / atr_val
        if (side == "long" and dist > MAX_EMA20_DIST_ATR) or (side == "short" and dist < -MAX_EMA20_DIST_ATR):
            blockers.append(f"chase: harga {dist:+.2f} ATR dari EMA20")
    if cs:
        hi60 = max(c[2] for c in cs[-60:]); lo60 = min(c[3] for c in cs[-60:])
        if hi60 > lo60:
            pos_rng = (price - lo60) / (hi60 - lo60)
            if (side == "long" and pos_rng > 0.85) or (side == "short" and pos_rng < 0.15):
                blockers.append(f"chase: posisi {pos_rng*100:.0f}% range 60m")
    rsi_v, stoch = detail.get("rsi"), detail.get("stochastic")
    if side == "long" and ((rsi_v is not None and rsi_v >= 72) or (stoch is not None and stoch >= 92)):
        blockers.append(f"RSI/Stochastic ekstrem atas ({rsi_v}/{stoch})")
    if side == "short" and ((rsi_v is not None and rsi_v <= 28) or (stoch is not None and stoch <= 8)):
        blockers.append(f"RSI/Stochastic ekstrem bawah ({rsi_v}/{stoch})")
    if st.get("cooldown_until", 0) > ts:
        blockers.append(f"cooldown {int(st['cooldown_until']-ts)} dtk lagi")
    return not blockers, blockers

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
    pnl = ((exit_px - pos["entry"]) * d - SPREAD/2) * pos["units"] * float(pos.get("fx_usdidr") or FX)
    st["equity"] += pnl
    st["trades"].append({**pos, "exit": exit_px, "reason": reason,
                         "pnl": round(pnl, 2),
                         "closed": datetime.fromtimestamp(when_ts, timezone.utc).isoformat()})
    st["sl_streak"] = (st.get("sl_streak", 0) + 1) if reason == "SL" else 0
    st["last_close_ts"] = when_ts
    st["cooldown_until"] = when_ts + (SL_STREAK_COOLDOWN_SEC if st["sl_streak"] >= 2
                                      else SL_COOLDOWN_SEC if reason == "SL"
                                      else CLOSE_COOLDOWN_SEC)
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
        sig = "none"; _vs = 0; _vd_detail = {}
        if (trend == "up" or (trend == "flat" and cl > e20[i])) and cl > e20[i] and RSI_LONG_MIN <= r[i] < RSI_LONG_MAX:
            sig = "long"
        elif (trend == "down" or (trend == "flat" and cl < e20[i])) and cl < e20[i] and RSI_SHORT_MIN < r[i] <= RSI_SHORT_MAX:
            sig = "short"
        if i == todo[-1]:
            signal = sig
        daily_pnl_pct = (st["equity"] - st["day_start_equity"]) / st["day_start_equity"]
        if sig != "none" and not st["position"] and i >= 60:
            _vd, _vs, _vd_detail = indicator_vote(cs[:i+1], m5)
            # Analyze direction first; indicator vote is authoritative.
            sig = _vd
        gate_ok, gate_blockers = (entry_gate(cs[:i+1], sig, cl, a[i], _vd_detail, trend, bar_end, st)
                                  if sig != "none" and _vd_detail else (False, []))
        if (sig != "none" and gate_ok and not st["position"]
                and a[i] > 0 and bot_enabled() and margin_ok(cl) and SOURCE.startswith("Exness") and now_ts - MARKET_TS < 45):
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
                              "opened": bar_end, "vote_score": _vs, "fx_usdidr": FX,
                              "opened_iso": datetime.fromtimestamp(bar_end, timezone.utc).isoformat()}
            st["position"]["entry_id"] = f"{int(bar_end)}-{sig}"
            st["position"]["market"] = entry_market(
                cs[:i+1], entry, a[i], _vd_detail, trend, bar_end,
                "in_loop", sig, dist, st)
            record_entry(st["position"])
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
        elif now_ts - pos["opened"] >= TIME_EXIT_SEC:
            close_position(st, events, price, "time", now_ts)
    # --- OPEN ON START (aggressive demo, Junes 17 Dec 2026) ---
    # Whenever bot is START/enabled and flat with fresh data, open a
    # position immediately in the all-indicator vote direction.
    # SL/TP kept exactly: SL 1.5xATR, TP RR1.5.
    ind_dir, ind_score, ind_detail = indicator_vote(cs, m5) if len(cs) >= 60 else ("none", 0, {})
    st["_indicators"] = ind_detail
    daily_pnl_pct = (st["equity"] - st["day_start_equity"]) / st["day_start_equity"]
    fresh = cs and now_ts - (cs[-1][0] + 60) < 5 * 60 and now_ts - MARKET_TS < 45
    cur_trend = trend_at(m5, cs[-1][0], cs[-1][4]) if cs else "flat"
    gate_ok, gate_blockers = (entry_gate(cs, ind_dir, price, a[-1], ind_detail, cur_trend, now_ts, st)
                              if ind_dir in ("long", "short") and a else (False, ["data belum cukup"]))
    st["_gate_blockers"] = gate_blockers
    if (not st["position"] and gate_ok and ind_dir in ("long", "short") and bot_enabled() and fresh and margin_ok(price) and a[-1] > 0 and SOURCE.startswith("Exness") and now_ts - MARKET_TS < 45):
        d = 1 if ind_dir == "long" else -1
        entry = price + d * SPREAD / 2
        dist = 2.0 * a[-1]
        units = lot_setting() * 100.0
        st["position"] = {"side": ind_dir, "entry": entry,
                          "sl": entry - d * dist, "tp": entry + d * 1.5 * dist,
                          "risk_dist": dist, "units": units, "be": False,
                          "opened": int(now_ts),
                          "opened_iso": datetime.fromtimestamp(now_ts, timezone.utc).isoformat(),
                          "vote_score": ind_score, "fx_usdidr": FX}
        st["position"]["entry_id"] = f"{int(now_ts)}-{ind_dir}"
        st["position"]["market"] = entry_market(
            cs, entry, a[-1], ind_detail,
            trend_at(m5, cs[-1][0], cs[-1][4]) if cs else "flat",
            now_ts, "open_on_start", ind_dir, dist, st)
        record_entry(st["position"])
        st["entries_today"] += 1
        signal = ind_dir
        events.append(f"opened {ind_dir} @ {entry:.2f} sl {entry-d*dist:.2f} tp {entry+d*1.5*dist:.2f} vote {ind_score:+d}")
    # Always-open demo: no halt close/entry block. SL/TP/time-exit remain.
    floating = 0.0
    if st["position"]:
        p = st["position"]; d = 1 if p["side"] == "long" else -1
        floating = ((price - p["entry"]) * d - SPREAD/2) * p["units"] * float(p.get("fx_usdidr") or FX)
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
        "spread": SPREAD, "atr_needed": 0, "mode": "loss-min-demo", "gate_blockers": st.get("_gate_blockers", []), "indicators": st.get("_indicators", {}), "source": SOURCE,
        "currency": "IDR", "fx_usdidr": FX,
        "risk_budget_idr": round(st["equity"]*RISK_PCT), "lot_setting": lot_setting(),
    }
    sn=st["snapshot"]; tr=sn["trend"]; ind=sn.get("indicators",{})
    reasons=[
      ("mode","Mode minim loss: gate ATR/anti-chase/tren M5/cooldown aktif",True),
      ("gate",("Gate entry lolos" if not st.get("_gate_blockers") else "Entry ditahan: " + "; ".join(st.get("_gate_blockers", []))), not st.get("_gate_blockers")),
      ("pause","Bot START (tidak di-stop)",not sn["paused"]),
      ("arah",f"Arah dianalisis dulu: {ind_dir.upper()} dari voting {ind.get('score',0):+d}/{ind.get('total',0)} indikator",True),
      ("indikator",f"Voting semua indikator {ind.get('score',0):+d}/{ind.get('total',0)} — minimum |{MIN_VOTE_ABS}| searah",abs(ind.get('score',0))>=MIN_VOTE_ABS),
      ("sltp","SL 2×ATR + TP RR 1,5 + time-exit 60m",True),
      ("rsi",f"RSI {(r[-1] if r else 50):.1f} — entry diblokir bila ekstrem searah chase",True),
      ("margin","Margin cukup untuk lot "+f"{lot_setting():.2f}",margin_ok(price)),
      ("posisi","Posisi terbuka" if st["position"] else "Flat — menunggu gate entry lolos",True),
      ("kuota",f"Entry hari ini {st['entries_today']} — cooldown close 2m, SL 5m, 2×SL 15m",True),
    ]
    sn["reasons"]=[{"k":k,"label":l,"ok":bool(o)} for k,l,o in reasons]
    sn["main_reason"]=("Posisi terbuka, menunggu SL/TP" if st["position"]
                       else next((l for k,l,o in reasons if not o),
                                 "Flat + START — gate lolos, posisi dibuka"))
    st.pop("_indicators", None); st.pop("_gate_blockers", None)
    if len(st.get("trades", [])) > 500:
        st["trades"] = st["trades"][-500:]
    return events, floating

def main():
    global SPREAD, SOURCE, FX, MARKET_TS
    st = load_state()
    now = datetime.now(timezone.utc)
    today = datetime.fromtimestamp(time.time()+4*3600, timezone.utc).strftime("%Y-%m-%d")  # day resets 03:00 WIB
    if st["day"] != today:
        st["day"] = today; st["day_start_equity"] = st["equity"]
        st["entries_today"] = 0
    # USDIDR for IDR sizing/PnL (cache fallback in state)
    try:
        FX = float(json.load(open(EXNESS)).get("fx_usdidr_mt5") or 0) or float(st.get("fx_usdidr", 16700.0))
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
            price = float(mk["price"]); SOURCE = "Exness XAUUSDm"; MARKET_TS = mk["ts"]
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
