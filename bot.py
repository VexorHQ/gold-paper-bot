#!/usr/bin/env python3
"""GoldScalper paper bot — XAUUSD scalping strategy, paper only.
Data: XAUUSD spot via biquote MT5 feed (same instrument as the
TradingView OANDA:XAUUSD chart; small broker-to-broker differences remain).
AGGRESSIVE DEMO mode (Junes 17 Dec 2026): bebas buka posisi, buka
posisi saat START, pakai semua teknik/indikator sebagai
voting arah (EMA/SMA, RSI, MACD, Stochastic, Bollinger, ADX, CCI,
Williams %R, ROC, Ichimoku, Donchian, VWAP, Parabolic SAR, ATR, tren
M5). WINRATE-75 DEMO (Junes 18 Dec 2026 "gimanapun caranya harus
tercapai"): SL 5xATR5, TP 1.5xATR5, kunci profit (SL digeser ke
entry+0.1xATR5) begitu harga bergerak searah 0.2xATR5, time-exit 10 jam.
Backtest PAXG 5m Jun-Nov 2026 always-open: winrate 78.2%, PF 1.33.
RISIKO EKOR: satu SL penuh ~15 poin lot 0.05 = ~Rp1.4jt, menghapus
~20 kemenangan kunci-profit kecil; winrate tinggi BUKAN profit aman.
Revisi v2 (trigger 0.3/lock 0.2/SL cap 10) DICABUT 18 Des 21:02 WIB
atas perintah Junes "Jangan langsung terapkan" — belum di-ACC.
17 Dec 20:07 WIB Junes: "Lakukan open posisi setiap saat" dan
anti-chase dicabut. Selama START, data segar, ATR valid, dan margin
cukup, bot menganalisis arah dari voting indikator lalu langsung
membuka satu posisi setiap kali flat. Tidak ada gate anti-chase,
vote minimum, RSI, sesi, cooldown, kuota entry, atau halt entry.
STOP tetap menghentikan entry baru; posisi terbuka tetap SL/TP.
TUJUAN PROFIT (Junes 18 Dec 2026 23:35 WIB): profit sebanyak-banyaknya.
Tidak ada target/cap 20-50%, tidak ada halt/stop entry saat profit
menyentuh persentase modal berapa pun, dan tidak ada kode sengaja loss
setelah profit. Audit 18 Dec: daily_pnl_pct lama hanya dihitung, tidak
pernah dipakai sebagai gate; variabel mati itu dihapus.
State in state.json next to this file. Prints one JSON line summary.
Cron runs every 5m, so each run replays every new completed 1m bar
(entry + SL/TP/BE/time management per bar), not just the last bar."""
import json, os, sys, time, urllib.request
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
# Multi-pair (Junes 19 Dec 2026: trading BTCUSD + pair selection).
# One process per symbol; adapter runs XAUUSDm and BTCUSDm each cycle.
# Pair selection (dashboard -> pair.json: xau|btc|both, default both)
# gates ENTRY only; open positions keep SL/TP/time management.
SYMBOL = os.environ.get("BOT_SYMBOL", "XAUUSDm")
PAIR_CFG = {
    "XAUUSDm": {"contract": 100.0, "state": "state.json",
                "market": "market.json", "spread": 0.30, "label": "EMAS",
                # Gold winrate-75 levels unchanged (18 Dec 2026).
                "sl_atr5": 2.0, "tp_atr5": 0.75,
                "be_trig_atr5": 0.15, "lock_atr5": 0.08},
    "BTCUSDm": {"contract": 1.0, "state": "state_btc.json",
                "market": "market_btc.json", "spread": 6.4, "label": "BITCOIN",
                # BTC candidate applied 19 Dec 2026 on Junes ACC
                # (BTC-WINRATE75-RESEARCH.md: M1 wr 84.8% PF 1.21,
                # M5 wr 76.2% PF 1.07, both halves positive).
                # Applies to NEW BTC entries only; open position keeps
                # its stored SL/TP/lock. Observe 100 opens / max 25
                # losses on MT5 before calling it proven.
                "sl_atr5": 1.75, "tp_atr5": 0.75,
                "be_trig_atr5": 0.35, "lock_atr5": 0.15},
}
CFG = PAIR_CFG.get(SYMBOL, PAIR_CFG["XAUUSDm"])
CONTRACT = CFG["contract"]
STATE = os.path.join(HERE, CFG["state"])
PAUSE = os.path.join(HERE, "PAUSE")
CONTROL = os.path.join(HERE, "control.json")
MARKET = os.path.join(HERE, CFG["market"])
EXNESS = os.path.join(HERE, "exness.json")
ENTRY_LOG = os.path.join(HERE, "entry_conditions.jsonl")
FX = 16700.0  # USDIDR, refreshed in main()
SPREAD = CFG["spread"]
SOURCE = "biquote"
MARKET_TS = 0
RISK_PCT = 0.005
HALT_PCT = 0.10  # snapshot label only; no longer blocks always-open demo entry
PROFIT_GOAL = "maximize"  # Junes 18 Dec 2026: profit sebanyak-banyaknya
PROFIT_CAP_PCT = None     # no 20-50% (or any %) profit cap / profit halt
SL_COOLDOWN_SEC = 0  # always-open: no waiting after SL
TIME_EXIT_SEC = 10*60*60  # winrate-75 config: 10h time-exit (backtest TE600m)
# Winrate-75 distances in ATR(5m) units, per pair (see PAIR_CFG):
# gold SL2/TP0.75/trig0.15/lock0.08; BTC SL1.75/TP0.75/trig0.35/lock0.15 (tightened again 21 Dec 2026 23:39 WIB, Junes: avoid long floating; new entries only, open position keeps stored levels)
W75_SL_ATR5 = CFG["sl_atr5"]
W75_TP_ATR5 = CFG["tp_atr5"]
W75_BE_TRIG_ATR5 = CFG["be_trig_atr5"]  # favorable move arming profit lock
W75_LOCK_ATR5 = CFG["lock_atr5"]        # locked profit distance from entry
RSI_LONG_MIN, RSI_LONG_MAX = 45, 75
# Layering (Junes 21 Dec 2026): max ONE add-on leg, half the base lot,
# only for positions floating >=10 minutes (avoid stuck waiting).
# Two paths, both need margin + not near TP: (a) profit path —
# profit lock armed + favourable move >=0.4 ATR5 + vote >=4 same
# direction + M5 trend aligned, layer SL = base lock price;
# (b) stuck path — age >=10m even if lock not armed / move adverse
# / trend against (that is exactly the stuck case), layer SL =
# base SL (same stop level, bounded risk), TP = base TP.
LAYER_MAX = 1
LAYER_MOVE_ATR5 = 0.4  # scaled with TP0.75 (0.75 would equal TP)
LAYER_VOTE_MIN = 4
LAYER_LOT_FRAC = 0.5
LAYER_MIN_AGE_SEC = 600
LAYER_TP_REMAIN_ATR5 = 0.25  # scaled with TP0.75
LAYER_SL_MIN_DIST_ATR5 = 0.25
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
    """MT5-style EMA: seeded with the SMA of the first `period` values,
    then EMA_t = EMA_{t-1} + k*(v_t-EMA_{t-1}), k=2/(period+1).
    Seeding from vals[0] (old code) biased EMA200 for hundreds of bars
    when the feed only carried 300 M1 candles."""
    if not vals:
        return []
    k = 2 / (period + 1)
    res = []
    e = None
    for i, v in enumerate(vals):
        if e is None:
            if i + 1 < period:
                # Warm-up placeholder only; never used for a live vote
                # once the feed carries >=1000 bars.
                res.append(sum(vals[:i + 1]) / (i + 1))
                continue
            e = sum(vals[:period]) / period
        else:
            e = v * k + e * (1 - k)
        res.append(e)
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
            out[i] = (50.0 if gains == 0 and losses == 0 else
                      100.0 if losses == 0 else
                      100 - 100 / (1 + gains / losses))
    return out

def atr(candles, period=14):
    """Wilder ATR: seeded with the SMA of the first `period` true
    ranges, then ATR_t=(ATR_{t-1}*(period-1)+TR_t)/period (MT5 iATR).
    Old code seeded ATR with the first single TR."""
    out = [0.0] * len(candles); a = None; trs = []
    for i in range(1, len(candles)):
        hi, lo, cl = candles[i][2], candles[i][3], candles[i][4]
        pc = candles[i-1][4]
        tr = max(hi - lo, abs(hi - pc), abs(lo - pc))
        if a is None:
            trs.append(tr)
            if len(trs) < period:
                out[i] = sum(trs) / len(trs)
                continue
            a = sum(trs) / period
        else:
            a = (a * (period-1) + tr) / period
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
    # Signal EMA9 seeded on the first 9 valid MACD values (from bar 26),
    # not from bar 0 where MACD is warm-up noise.
    macd_sig = ema(macd_line[25:], 9)[-1] if len(macd_line) > 25 else macd_line[-1]
    votes["MACD"] = 1 if macd_line[-1] > macd_sig else -1
    hh, ll = max(highs[-14:]), min(lows[-14:])
    # MT5 Stochastic %K(14) with slowing 3: SMA3 of raw %K. Old code
    # used the raw unsmoothed %K, which whipsaws vs the MT5 chart.
    raw_k = []
    for j in range(max(13, len(cs) - 3), len(cs)):
        h_j = max(highs[j - 13:j + 1]); l_j = min(lows[j - 13:j + 1])
        raw_k.append(100 * (closes[j] - l_j) / (h_j - l_j) if h_j > l_j else 50.0)
    stoch = sum(raw_k) / len(raw_k) if raw_k else 50.0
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
    # True VWAP(60): typical price weighted by MT5 tick volume (candle
    # element 6 from the adapter). Old code labelled a plain SMA of
    # typical price as VWAP. Fallback to SMA only when volume absent
    # (biquote fallback candles carry no volume).
    vols = [float(c[5]) if len(c) > 5 and c[5] else 0.0 for c in cs]
    vwin = list(zip(tp_[-60:], vols[-60:]))
    vtot = sum(v for _, v in vwin)
    vwap = (sum(p * v for p, v in vwin) / vtot) if vtot > 0 else sma(tp_, 60)
    votes["VWAP"] = 1 if cl > vwap else -1
    # Parabolic SAR (Wilder, step 0.02/max 0.2) over ALL bars with the
    # standard two-bar penetration rule; old code restarted SAR 60 bars
    # ago always long, so its direction near the restart was arbitrary.
    up = closes[1] >= closes[0] if len(closes) > 1 else True
    sar = lows[0] if up else highs[0]
    ep = highs[0] if up else lows[0]
    af = 0.02
    for i in range(1, len(cs)):
        sar = sar + af * (ep - sar)
        if up:
            sar = min(sar, lows[i - 1], lows[i - 2] if i >= 2 else lows[i - 1])
            if lows[i] < sar:
                up, sar, ep, af = False, ep, lows[i], 0.02
            elif highs[i] > ep:
                ep, af = highs[i], min(af + 0.02, 0.2)
        else:
            sar = max(sar, highs[i - 1], highs[i - 2] if i >= 2 else highs[i - 1])
            if highs[i] > sar:
                up, sar, ep, af = True, ep, highs[i], 0.02
            elif lows[i] < ep:
                ep, af = lows[i], min(af + 0.02, 0.2)
    votes["ParabolicSAR"] = 1 if up else -1
    # ADX(14) Wilder: smoothed +DM/-DM/TR (seed = sum of first 14),
    # +DI/-DI, DX, then ADX = Wilder smoothing of DX. Old code summed
    # DM over the last 28 bars and reported DX as "ADX".
    period = 14
    s_tr = s_pdm = s_ndm = None
    dxs = []
    pdi = ndi = adx = 0.0
    for i in range(1, len(cs)):
        up_m, dn_m = highs[i] - highs[i-1], lows[i-1] - lows[i]
        pdm_i = up_m if up_m > dn_m and up_m > 0 else 0.0
        ndm_i = dn_m if dn_m > up_m and dn_m > 0 else 0.0
        tr_i = max(highs[i] - lows[i], abs(highs[i] - closes[i-1]),
                   abs(lows[i] - closes[i-1]))
        if s_tr is None:
            if i < period:
                s_tr = (s_tr or 0.0) + tr_i
                s_pdm = (s_pdm or 0.0) + pdm_i
                s_ndm = (s_ndm or 0.0) + ndm_i
                continue
            s_tr = (s_tr or 0.0) + tr_i
            s_pdm = (s_pdm or 0.0) + pdm_i
            s_ndm = (s_ndm or 0.0) + ndm_i
        else:
            s_tr = s_tr - s_tr / period + tr_i
            s_pdm = s_pdm - s_pdm / period + pdm_i
            s_ndm = s_ndm - s_ndm / period + ndm_i
        pdi = 100 * s_pdm / s_tr if s_tr else 0.0
        ndi = 100 * s_ndm / s_tr if s_tr else 0.0
        dxs.append(100 * abs(pdi - ndi) / (pdi + ndi) if (pdi + ndi) else 0.0)
    if len(dxs) >= period:
        adx = sum(dxs[:period]) / period
        for dx in dxs[period:]:
            adx = (adx * (period - 1) + dx) / period
    elif dxs:
        adx = sum(dxs) / len(dxs)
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
              "sar": round(sar, 3), "atr": round(atr(cs)[-1], 3),
              "bars_used": len(cs), "bar_time": int(cs[-1][0]),
              "range14": round(hh - ll, 3), "vwap": round(vwap, 2)}
    return direction, score, detail

def lot_setting():
    try:
        lot = round(float(json.load(open(os.path.join(HERE, "lot.json")))["lot"]), 2)
        return lot if 0.01 <= lot <= 1.00 else 0.01
    except Exception:
        return 0.01

def pair_selection():
    try:
        v = str(json.load(open(os.path.join(HERE, "pair.json"))).get("pair", "both"))
        return v if v in ("xau", "btc", "both") else "both"
    except Exception:
        return "both"

def pair_enabled():
    sel = pair_selection()
    return sel == "both" or (sel == "xau") == (SYMBOL == "XAUUSDm")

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

def margin_status(price, lot=None):
    """(ok, need_idr, free_idr) for a new entry at the web lot.
    Display labels must use this too: the old checklist printed
    "Margin cukup" unconditionally, so main_reason claimed margin was
    fine on the exact cycles entry was held for insufficient margin
    (20 Dec 2026: BTC lot 0.25 need ~Rp2.14jt > free Rp1.76jt)."""
    try:
        ex = json.load(open(EXNESS))
        if time.time() - datetime.fromisoformat(ex["last_sync"].replace("Z","+00:00")).timestamp() > 300:
            return False, None, None  # stale margin data: do not entry blind
        lev = float(ex.get("leverage") or 100)
        need = (lot if lot is not None else lot_setting()) * CONTRACT * price * FX / lev
        if ex.get("free_margin") is None:
            return False, need, None
        free = float(ex["free_margin"])
        # BOTH-pair race (21 Dec 2026): gold and BTC bots run back to
        # back against the SAME exness.json free-margin snapshot, so
        # each could pass margin_ok alone while their combined margin
        # exceeded the account; the second MT5 order then failed and
        # left an orphan paper position. Reserve margin for the other
        # pair's paper position when MT5 does not hold it yet (when
        # MT5 does hold it, free_margin already reflects it).
        other_sym = "BTCUSDm" if SYMBOL == "XAUUSDm" else "XAUUSDm"
        other_cfg = PAIR_CFG[other_sym]
        try:
            other_pos = (json.load(open(os.path.join(
                HERE, other_cfg["state"]))).get("position"))
        except Exception:
            other_pos = None
        if other_pos:
            mt5_syms = {p.get("symbol")
                        for p in ex.get("positions_detail") or []}
            if other_sym not in mt5_syms:
                other_lot = (float(other_pos.get("units") or 0)
                             / other_cfg["contract"])
                free -= (other_lot * other_cfg["contract"]
                         * float(other_pos.get("entry") or 0) * FX / lev)
        return need <= free, need, free
    except Exception:
        return False, None, None

def margin_ok(price):
    """Skip entry if estimated MT5 margin exceeds free margin, so paper
    never opens a position the demo cannot mirror (lot 0.05 needs
    ~Rp3.4jt margin)."""
    return margin_status(price)[0]


def _r(x, nd=3):
    try:
        return round(float(x), nd)
    except Exception:
        return None

def atr5_of(m5, fallback_atr1):
    """ATR on 5m candles; winrate-75 distances were backtested in ATR5
    units (median ~3.0 poin vs ATR1 ~1.2). Fallback scales ATR1."""
    if m5 and len(m5) >= 15:
        v = atr(list(m5))[-1]
        if v and v > 0:
            return v
    return (fallback_atr1 or 0) * 2.5

def w75_levels(entry, d, atr5):
    # BTC spread (~6.4) exceeds 0.1xATR5 lock: floor lock above half
    # spread so locked profit stays positive after spread; trigger
    # stays beyond lock. Gold unchanged (0.1ATR5 > 0.75xspread).
    lock = max(W75_LOCK_ATR5 * atr5, 0.75 * SPREAD)
    trig = max(W75_BE_TRIG_ATR5 * atr5, lock + 0.5 * SPREAD)
    return {
        "sl": entry - d * W75_SL_ATR5 * atr5,
        "tp": entry + d * W75_TP_ATR5 * atr5,
        "risk_dist": W75_SL_ATR5 * atr5,
        "atr5": round(atr5, 3),
        "be_trig_px": entry + d * trig,
        "lock_px": entry + d * lock,
        "time_exit_sec": TIME_EXIT_SEC,
    }

def arm_profit_lock(pos, hi, lo, armed_ts=None):
    """Once price moves W75_BE_TRIG_ATR5 in favour, move SL to lock a
    small profit. Checked AFTER SL/TP on the same bar (conservative,
    matches backtest ordering). armed_ts records WHEN the lock armed:
    bar replay must not apply the locked SL to the part of a bar that
    happened before arming (18 Dec 19:06 WIB: lock armed live mid-bar,
    replay then filled the paper exit at that bar's open 3653.747,
    booking -Rp147.661 while MT5 closed the lock at +Rp55.110)."""
    if pos.get("be") or not pos.get("be_trig_px"):
        return False
    d = 1 if pos["side"] == "long" else -1
    trig = pos["be_trig_px"]
    if (d > 0 and hi >= trig) or (d < 0 and lo <= trig):
        pos["be"] = True
        pos["sl"] = pos["lock_px"]
        if armed_ts is not None:
            pos["be_armed_ts"] = armed_ts
        return True
    return False

def position_legs(pos):
    return [pos] + list(pos.get("layers") or []) if pos else []

def leg_pnl(leg, exit_px):
    d = 1 if leg["side"] == "long" else -1
    return ((exit_px - leg["entry"]) * d - SPREAD/2) * leg["units"] * float(leg.get("fx_usdidr") or FX)

def layer_lot(pos):
    base = float(pos.get("units") or 0) / float(pos.get("contract_size") or CONTRACT)
    return round(max(0.01, min(0.50, base * LAYER_LOT_FRAC)), 2)

def layer_allowed(pos, price, ind_dir, ind_score, trend, now_ts, margin_free_ok):
    """Layer gate: position floating >=10m. Returns (ok, reason)."""
    if not pos: return False, "flat"
    if len(pos.get("layers") or []) >= LAYER_MAX: return False, "max layer"
    age = now_ts - float(pos["opened"] if pos.get("opened") is not None else now_ts)
    if age < LAYER_MIN_AGE_SEC: return False, "floating belum 10 menit"
    d = 1 if pos["side"] == "long" else -1
    atr5 = float(pos.get("atr5") or 0)
    if atr5 <= 0: return False, "atr5 invalid"
    if (pos["tp"] - price) * d < LAYER_TP_REMAIN_ATR5 * atr5: return False, "terlalu dekat TP"
    if not margin_free_ok: return False, "margin layer tidak cukup"
    move = (price - pos["entry"]) * d
    if pos.get("be") and move >= LAYER_MOVE_ATR5 * atr5:
        if ind_dir != pos["side"] or ind_score * d < LAYER_VOTE_MIN: return False, "vote tidak searah/kuat"
        if trend != ("up" if d > 0 else "down"): return False, "tren M5 tidak searah"
        # Profit path: base SL must already lock profit.
        if (pos["sl"] - pos["entry"]) * d <= 0: return False, "SL belum profit"
        return True, "profit"
    # Stuck path: floating >=10m without lock/move — layer at same
    # base SL level so risk stays bounded; skip if price already
    # hugging that SL (layer would stop out immediately).
    if (price - pos["sl"]) * d < LAYER_SL_MIN_DIST_ATR5 * atr5:
        return False, "terlalu dekat SL dasar"
    return True, "stuck10m"

def maybe_add_layer(st, price, ind_dir, ind_score, trend, now_ts, margin_free_ok):
    pos = st.get("position")
    ok, why = layer_allowed(pos, price, ind_dir, ind_score, trend, now_ts, margin_free_ok)
    if not ok: return None
    d = 1 if pos["side"] == "long" else -1
    lot = layer_lot(pos)
    leg = {"symbol": SYMBOL, "contract_size": CONTRACT, "side": pos["side"],
           "entry": price + d * SPREAD / 2,
           "sl": pos["lock_px"] if why == "profit" else pos["sl"],
           "layer_reason": why,
           "tp": pos["tp"], "units": lot * CONTRACT, "lot": lot,
           "opened": int(now_ts), "layer": len(pos.get("layers") or []) + 1,
           "vote_score": ind_score, "fx_usdidr": FX, "atr5": pos.get("atr5"),
           "opened_iso": datetime.fromtimestamp(now_ts, timezone.utc).isoformat()}
    pos.setdefault("layers", []).append(leg)
    return f"layer {leg['layer']} opened {leg['side']} lot {lot:.2f} @ {leg['entry']:.2f} sl {leg['sl']:.2f} tp {leg['tp']:.2f} vote {ind_score:+d}"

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
        "symbol": SYMBOL, "path": path, "hour_wib": wib.hour, "weekday_wib": wib.weekday(),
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
    pos = st["position"]
    pnl = sum(leg_pnl(leg, exit_px) for leg in position_legs(pos))
    st["equity"] += pnl
    st["trades"].append({**pos, "exit": exit_px, "reason": reason,
                         "pnl": round(pnl, 2),
                         "closed": datetime.fromtimestamp(when_ts, timezone.utc).isoformat()})
    st["cooldown_until"] = when_ts + SL_COOLDOWN_SEC if reason == "SL" else 0
    events.append(f"closed {pos['side']} {reason} pnl {pnl:+.2f}")
    st["position"] = None

def process(st, cs, price, now_ts, m5=(), forming=None, forming_m5=None,
            bid=None):
    """Replay every completed 1m bar newer than st['last_bar'].
    Entries only on bars ending within 12 minutes of now (no stale
    backfill trades after downtime); position management replays all
    new bars via high/low, SL before TP when both are touched.
    `forming`/`forming_m5` are the still-open MT5 candles: the live
    indicator vote and snapshot include them updated to the live bid,
    exactly like the MT5 chart. Old code voted on completed bars
    only, so the vote lagged the chart by up to a minute (21 Dec:
    BTC vote -14 completed-only vs -8 with the forming bar)."""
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
    st["cooldown_until"] = 0
    events = []; signal = "none"
    if st["last_bar"]:
        todo = [i for i, c in enumerate(cs) if c[0] > st["last_bar"]]
    else:
        todo = [len(cs) - 1] if cs else []
    for i in todo:
        t, op, hi, lo, cl = cs[i][:5]  # candle may carry tick_volume as [5]
        bar_end = t + 60
        pos = st["position"]
        # --- manage open position on this bar (not the entry bar) ---
        if pos and bar_end > pos["opened"]:
            d = 1 if pos["side"] == "long" else -1
            # A profit lock armed mid-bar (live tick) only governs price
            # AFTER it armed; this bar's open/low may predate arming and
            # the live-price check already adjudicated that sequence.
            # Skip SL replay for a bar that started before arming.
            lock_predates_bar = (not pos.get("be")
                                 or pos.get("be_armed_ts") is not None
                                 and t >= pos["be_armed_ts"])
            hit_sl = lock_predates_bar and (lo <= pos["sl"] if d > 0
                                            else hi >= pos["sl"])
            hit_tp = hi >= pos["tp"] if d > 0 else lo <= pos["tp"]
            if hit_sl:
                # Gap through SL fills at the bar open, not at SL price.
                fill = min(op, pos["sl"]) if d > 0 else max(op, pos["sl"])
                close_position(st, events, fill, "SL", bar_end); pos = None
            elif hit_tp:
                fill = max(op, pos["tp"]) if d > 0 else min(op, pos["tp"])
                close_position(st, events, fill, "TP", bar_end); pos = None
            elif bar_end - pos["opened"] >= pos.get("time_exit_sec", 60*60):
                close_position(st, events, cl, "time", bar_end); pos = None
            if pos and arm_profit_lock(pos, hi, lo, armed_ts=bar_end):
                events.append(f"profit lock armed, sl->{pos['sl']:.2f}")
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
        if sig != "none" and not st["position"] and i >= 60:
            # M5 as of this bar only: full m5 includes the forming
            # bucket from the future relative to a replayed entry.
            _vd, _vs, _vd_detail = indicator_vote(
                cs[:i+1], [c for c in m5 if c[0] <= t])
            # Analyze direction first; indicator vote is authoritative.
            sig = _vd
        if (sig != "none" and not st["position"]
                and a[i] > 0 and bot_enabled() and pair_enabled() and margin_ok(cl) and SOURCE.startswith("Exness") and now_ts - MARKET_TS < 45):
            d = 1 if sig == "long" else -1
            entry = cl + d * SPREAD / 2
            a5 = atr5_of([c for c in m5 if c[0] <= t], a[i])
            dist = W75_SL_ATR5 * a5
            # oz; equity IDR. Junes 17 Dec 2026 "Abaikan risk": floor at
            # 1 oz = demo min lot 0.01, even if above the 0.5% budget,
            # so paper PnL matches the demo position actually opened.
            units = lot_setting() * CONTRACT  # exactly the web lot setting
            st["position"] = {"symbol": SYMBOL, "contract_size": CONTRACT,
                              "side": sig, "entry": entry,
                              **w75_levels(entry, d, a5),
                              "units": units, "be": False,
                              "opened": bar_end, "vote_score": _vs, "fx_usdidr": FX,
                              "opened_iso": datetime.fromtimestamp(bar_end, timezone.utc).isoformat()}
            st["position"]["entry_id"] = f"{int(bar_end)}-{sig}"
            st["position"]["market"] = entry_market(
                cs[:i+1], entry, a[i], _vd_detail, trend, bar_end,
                "in_loop", sig, dist, st)
            record_entry(st["position"])
            st["entries_today"] += 1
            events.append(f"opened {sig} @ {entry:.2f} sl {st['position']['sl']:.2f} tp {st['position']['tp']:.2f} w75")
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
        elif now_ts - pos["opened"] >= pos.get("time_exit_sec", 60*60):
            close_position(st, events, price, "time", now_ts)
        if st["position"] and arm_profit_lock(st["position"], price, price,
                                              armed_ts=now_ts):
            events.append(f"profit lock armed, sl->{st['position']['sl']:.2f}")
    # --- OPEN ON START (aggressive demo, Junes 17 Dec 2026) ---
    # Whenever bot is START/enabled and flat with fresh data, open a
    # position immediately in the all-indicator vote direction.
    # Winrate-75 levels: SL 5xATR5, TP 1.5xATR5, profit lock.
    # Live series = completed bars + forming MT5 candle updated to the
    # live bid (MT5 candles are bid OHLC; `price` here is mid). This is
    # what the MT5 chart indicators show right now.
    live_bid = bid if bid else price
    live_cs = list(cs)
    if forming and (not live_cs or forming[0] > live_cs[-1][0]):
        f = list(forming)
        f[2] = max(f[2], live_bid); f[3] = min(f[3], live_bid); f[4] = live_bid
        live_cs.append(tuple(f))
    live_m5 = list(m5)
    if forming_m5 and (not live_m5 or forming_m5[0] > live_m5[-1][0]):
        f = list(forming_m5)
        f[2] = max(f[2], live_bid); f[3] = min(f[3], live_bid); f[4] = live_bid
        live_m5.append(tuple(f))
    elif live_m5 and forming_m5 and forming_m5[0] == live_m5[-1][0]:
        f = list(live_m5[-1])
        f[2] = max(f[2], live_bid); f[3] = min(f[3], live_bid); f[4] = live_bid
        live_m5[-1] = tuple(f)
    a_live = atr(live_cs) if live_cs else a
    r_live = rsi([c[4] for c in live_cs]) if live_cs else r
    e20_live = ema([c[4] for c in live_cs], 20) if live_cs else e20
    ind_dir, ind_score, ind_detail = (indicator_vote(live_cs, live_m5)
                                      if len(live_cs) >= 60 else ("none", 0, {}))
    ind_detail = {**ind_detail, "forming_bar": bool(
        forming and live_cs and live_cs[-1][0] == forming[0]),
        "basis": "MT5 bid OHLC + forming bar @ live bid"}
    st["_indicators"] = ind_detail
    fresh = cs and now_ts - (cs[-1][0] + 60) < 5 * 60 and now_ts - MARKET_TS < 45
    rsi_ok = True  # RSI is analyzed in the vote, not an entry blocker
    if (not st["position"] and ind_dir in ("long", "short") and bot_enabled() and pair_enabled() and fresh and margin_ok(price) and a_live[-1] > 0 and SOURCE.startswith("Exness") and now_ts - MARKET_TS < 45):
        d = 1 if ind_dir == "long" else -1
        entry = price + d * SPREAD / 2
        a5 = atr5_of(live_m5, a_live[-1])
        dist = W75_SL_ATR5 * a5
        units = lot_setting() * CONTRACT
        st["position"] = {"symbol": SYMBOL, "contract_size": CONTRACT,
                          "side": ind_dir, "entry": entry,
                          **w75_levels(entry, d, a5),
                          "units": units, "be": False,
                          "opened": int(now_ts),
                          "opened_iso": datetime.fromtimestamp(now_ts, timezone.utc).isoformat(),
                          "vote_score": ind_score, "fx_usdidr": FX}
        st["position"]["entry_id"] = f"{int(now_ts)}-{ind_dir}"
        st["position"]["market"] = entry_market(
            live_cs, entry, a_live[-1], ind_detail,
            trend_at(live_m5, live_cs[-1][0], live_cs[-1][4]) if live_cs else "flat",
            now_ts, "open_on_start", ind_dir, dist, st)
        record_entry(st["position"])
        st["entries_today"] += 1
        signal = ind_dir
        events.append(f"opened {ind_dir} @ {entry:.2f} sl {st['position']['sl']:.2f} tp {st['position']['tp']:.2f} w75 vote {ind_score:+d}")
    # Layering: one half-lot add-on only under strict gate above.
    if st["position"] and bot_enabled() and pair_enabled() and fresh:
        _lot = layer_lot(st["position"])
        _ev = maybe_add_layer(st, price, ind_dir, ind_score,
                              trend_at(live_m5, live_cs[-1][0], live_cs[-1][4]) if live_cs else "flat",
                              now_ts, margin_status(price, _lot)[0])
        if _ev: events.append(_ev)
    # Always-open demo: no halt close/entry block. SL/TP/time-exit remain.
    floating = 0.0
    if st["position"]:
        floating = sum(leg_pnl(leg, price) for leg in position_legs(st["position"]))
    now = datetime.fromtimestamp(now_ts, timezone.utc)
    # Data freshness for display: on weekends the last gold candle can be
    # ~40h old while snapshot time is brand new, so price/RSI/vote looked
    # live when they were computed from stale candles (20 Dec 2026).
    candle_ts = int(cs[-1][0]) if cs else 0
    data_age = max(0, int(now_ts - (candle_ts + 60))) if candle_ts else None
    market_fresh = bool(cs) and data_age is not None and data_age < 5 * 60 \
        and now_ts - MARKET_TS < 45
    # day_start_equity can be corrupted by re-anchoring (BTC reached
    # -Rp39.9jt, printing day_pnl_pct -113% / halted=true). Never divide
    # by a non-positive anchor; aggressive demo has no halt at all.
    day_anchor = st.get("day_start_equity") or 0
    day_pnl_pct = (round((st["equity"]+floating-day_anchor)/day_anchor*100, 2)
                   if day_anchor > 0 else None)
    st["snapshot"] = {
        "time": now.isoformat(), "price": price, "bid": live_bid,
        "trend": trend_at(live_m5, live_cs[-1][0], live_cs[-1][4]) if live_cs else "flat",
        "rsi": round(r_live[-1], 1) if r_live else 50.0,
        "atr": round(a_live[-1], 3) if a_live else 0.0,
        "ema20": round(e20_live[-1], 2) if e20_live else price,
        "signal": signal,
        "in_session": market_fresh and 7 <= now.hour < 20 and not (now.weekday() == 4 and now.hour >= 18),
        "market_fresh": market_fresh, "data_age_sec": data_age,
        "candle_ts": candle_ts, "market_ts": int(MARKET_TS or 0),
        "floating": round(floating, 2),
        "candles": [[c[0], c[1], c[2], c[3], c[4]] for c in live_cs[-120:]],
        "paused": not bot_enabled(),
        "enabled": bot_enabled(),
        "entries_today": st["entries_today"],
        "day_pnl_pct": day_pnl_pct,
        "halted": False,
        "spread": SPREAD if market_fresh else None,
        "atr_needed": 0, "mode": "aggressive-demo", "symbol": SYMBOL, "contract_size": CONTRACT, "pair_selection": pair_selection(),
        "levels_atr5": {"sl": W75_SL_ATR5, "tp": W75_TP_ATR5, "be_trig": W75_BE_TRIG_ATR5, "lock": W75_LOCK_ATR5},
        "profit_goal": PROFIT_GOAL, "profit_cap_pct": PROFIT_CAP_PCT, "indicators": st.get("_indicators", {}), "source": SOURCE,
        "currency": "IDR", "fx_usdidr": FX,
        "risk_budget_idr": round(st["equity"]*RISK_PCT), "lot_setting": lot_setting(), "layers": len((st["position"] or {}).get("layers") or []), "layer_max": LAYER_MAX,
    }
    sn=st["snapshot"]; tr=sn["trend"]; ind=sn.get("indicators",{})
    _sel = pair_selection(); _pair_ok = pair_enabled()
    _m_ok, _m_need, _m_free = margin_status(price)
    _age_txt = ("—" if data_age is None else
                f"{data_age//3600} jam {(data_age%3600)//60} mnt" if data_age >= 3600
                else f"{data_age//60} mnt {data_age%60} dtk")
    reasons=[
      ("mode",(f"Pair {SYMBOL} aktif (pilihan: {_sel}) — selalu open posisi, anti-chase dicabut"
               if _pair_ok else
               f"Pair {SYMBOL} TIDAK dipilih (pilihan aktif: {_sel}) — entry baru {SYMBOL} ditahan, posisi lama tetap SL/TP"),_pair_ok),
      ("pause","Bot START (tidak di-stop)",not sn["paused"]),
      ("data",(f"Data {SYMBOL} segar (candle terakhir {_age_txt} lalu)"
               if market_fresh else
               f"Data {SYMBOL} BASI — candle terakhir {_age_txt} lalu (pasar tutup/feed berhenti); harga & indikator bukan live, entry ditahan"),market_fresh),
      ("arah",f"Arah dianalisis dulu: {ind_dir.upper()} dari voting {ind.get('score',0):+d}/{ind.get('total',0)} indikator",True),
      ("indikator",f"Voting semua indikator {ind.get('score',0):+d}/{ind.get('total',0)} — tanpa gate minimum",True),
      ("sltp",f"Winrate-75 {SYMBOL}: SL {W75_SL_ATR5:g}×ATR5 + TP {W75_TP_ATR5:g}×ATR5 + kunci profit +{W75_LOCK_ATR5:g}×ATR5 setelah gerak {W75_BE_TRIG_ATR5:g}×ATR5 + time-exit 10 jam (risiko ekor: 1 SL penuh menghapus banyak win kecil)",True),
      ("rsi",f"RSI {(r_live[-1] if r_live else 50):.1f} (candle berjalan MT5) ikut dianalisis — bukan penghalang entry",True),
      ("margin",(f"Margin cukup untuk lot {lot_setting():.2f}"
                  + (f" (butuh ±Rp{_m_need:,.0f}, free margin Rp{_m_free:,.0f})"
                     if _m_need is not None and _m_free is not None else "")
                  if _m_ok else
                  f"Margin TIDAK cukup untuk lot {lot_setting():.2f}"
                  + (f" — butuh ±Rp{_m_need:,.0f} > free margin Rp{_m_free:,.0f}; entry ditahan sampai margin bebas"
                     if _m_need is not None and _m_free is not None
                     else " — data margin basi/tidak tersedia; entry ditahan")),_m_ok),
      ("posisi",("Posisi terbuka + %d layer (maks %d, floating >=10m + tren+vote searah)" % (len(st["position"].get("layers") or []), LAYER_MAX)) if st["position"] else "Flat — langsung open posisi run ini",True),
      ("kuota",f"Entry hari ini {st['entries_today']} — tanpa kuota/cooldown/sesi",True),
      ("tujuan","Tujuan: profit sebanyak-banyaknya — tanpa cap/halt 20–50%",True),
    ]
    sn["reasons"]=[{"k":k,"label":l,"ok":bool(o)} for k,l,o in reasons]
    sn["main_reason"]=("Posisi terbuka, menunggu SL/TP" if st["position"]
                       else next((l for k,l,o in reasons if not o),
                                 "Flat + START — arah dianalisis, posisi langsung dibuka"))
    st.pop("_indicators", None)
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
        elif not st["position"] and not ex.get("positions_detail"):
            # Paper PnL drifts from MT5 fills/spread; anchor to real
            # demo balance only when ALL pairs are flat on MT5. Old
            # check looked at this symbol only, so in BOTH mode a flat
            # gold bot re-anchored equity/day-anchor to the full
            # balance while a BTC position was still open (and vice
            # versa), corrupting both paper equities. Guard the day
            # anchor: repeated deltas drove BTC day_start_equity to
            # -Rp39.9jt (day_pnl_pct -113%, halted=true on display).
            delta = bal - st["equity"]
            if abs(delta) > 0.01:
                st["equity"] = bal
                anchor = (st.get("day_start_equity") or 0) + delta
                st["day_start_equity"] = anchor if 0 < anchor <= bal * 5 else bal
        if not (st.get("day_start_equity") or 0) > 0:
            st["day_start_equity"] = st.get("equity") or bal
    except Exception:
        pass
    # Primary data: latest Exness candles; fallback biquote (gold only).
    # Completed bars drive replay/management; the forming bar + live
    # bid drive the indicator vote, like the MT5 chart.
    cs = m5 = None; price = None; forming = forming_m5 = None; bid = None
    try:
        mk = json.load(open(MARKET))
        if time.time() - mk["ts"] < 180 and mk["candles_1m"]:
            now_s = time.time()
            all1 = [tuple(c) for c in mk["candles_1m"]]
            all5 = [tuple(c) for c in mk["candles_5m"]]
            cs = [c for c in all1 if c[0] + 60 <= now_s]
            forming = all1[-1] if all1 and all1[-1][0] + 60 > now_s else None
            m5 = [c for c in all5 if c[0] + 300 <= now_s]
            forming_m5 = all5[-1] if all5 and all5[-1][0] + 300 > now_s else None
            price = float(mk["price"]); bid = mk.get("bid")
            SOURCE = f"Exness {SYMBOL}"; MARKET_TS = mk["ts"]
            if mk.get("spread"):
                SPREAD = round(float(mk["spread"]), 3)
    except Exception:
        pass
    if cs is None and SYMBOL != "XAUUSDm":
        print(json.dumps({"symbol": SYMBOL, "error": "no fresh Exness market data; no entry"}))
        return
    if cs is None:
        tick = fetch("https://biquote.io/api/XAUUSD")
        price = float(tick["mid"])
        if tick.get("spread"):
            SPREAD = round(float(tick["spread"]), 2)
        cs = [c for c in candles_1m() if c[0] + 60 <= time.time()]
        m5 = candles_5m(); SOURCE = "biquote (fallback)"
    events, floating = process(st, cs, price, time.time(), m5,
                               forming=forming, forming_m5=forming_m5,
                               bid=bid)
    tmp=STATE+".tmp"
    with open(tmp,"w") as f: json.dump(st,f)
    os.replace(tmp,STATE)
    print(json.dumps({"symbol": SYMBOL, "price": price, "source": SOURCE,
                      "equity_idr": round(st["equity"]),
                      "floating_idr": round(floating),
                      "position": st["position"]["side"] if st["position"] else None,
                      "trades": len(st["trades"]), "events": events,
                      "trend": st["snapshot"]["trend"], "rsi": st["snapshot"]["rsi"]}))

if __name__ == "__main__":
    main()
