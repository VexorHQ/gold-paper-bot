#!/usr/bin/env python3
"""GoldScalper paper bot — XAUUSD scalping strategy, paper only.
Data: XAUUSD spot via biquote MT5 feed (same instrument as the
TradingView OANDA:XAUUSD chart; small broker-to-broker differences remain).
AGGRESSIVE DEMO mode (Junes 17 Dec 2026): bebas buka posisi, buka
posisi saat START, pakai semua teknik/indikator sebagai
voting arah (EMA/SMA, RSI, MACD, Stochastic, Bollinger, ADX, CCI,
Williams %R, ROC, Ichimoku, Donchian, VWAP, Parabolic SAR, ATR, tren
M5). WINRATE-75 DEMO (Junes 18 Dec 2026 "gimanapun caranya harus
tercapai"): SL 2xATR5, TP 1.5xATR5, kunci profit +0.1xATR5 setelah
gerak 0.2xATR5, time-exit 10 jam. EA PINTAR V2 LIVE DEMO (Junes ACC
22 Des 2026 17:30 WIB "Oke terapkan v2", lot 0.05): emas entry baru
arah skor konsensus 7 expert + ridge (ea_v2.py, bar selesai saja),
SL 3.5xATR5, TP 4.5xATR5 adaptif rezim, trig 0.15 -> lock +0.1125,
trailing 0.55->0.25xATR5, invalidasi dini >=10m, time-exit 120m.
Posisi lama terbuka tetap level lamanya sampai tutup. BTC tidak berubah.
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
                # 21 Dec 2026 23:39 WIB method (commit b808d41f),
                # restored 22 Dec 2026 on Junes order; profit lock
                # slowed 23 Dec 2026 on Junes order ("Jangan terlalu
                # cepat pasang sl plus" -> "Terapkan lock lambat"):
                # trigger 0.15 -> 0.40, lock +0.08 -> +0.25 ATR5.
                "sl_atr5": 2.0, "tp_atr5": 0.75,
                "be_trig_atr5": 0.40, "lock_atr5": 0.25},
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
SL_COOLDOWN_SEC = 20*60  # selective ketat: cooldown 20m after a loss close
TIME_EXIT_SEC = 10*60*60  # winrate-75 config: 10h time-exit (backtest TE600m)
# Exact 21 Dec 2026 23:39 WIB distances in ATR(5m) units:
# gold SL2/TP0.75/trig0.40/lock0.25 (lock lambat, Junes 23 Dec 2026);
# BTC SL1.75/TP0.75/trig0.35/lock0.15.
# Fixed profit lock (no trailing); new entries only.
W75_SL_ATR5 = CFG["sl_atr5"]
W75_TP_ATR5 = CFG["tp_atr5"]
W75_BE_TRIG_ATR5 = CFG["be_trig_atr5"]  # favorable move arming profit lock
W75_LOCK_ATR5 = CFG["lock_atr5"]        # locked profit distance from entry
RSI_LONG_MIN, RSI_LONG_MAX = 45, 75
# Next entry (Junes 22 Dec 2026, corrected): PER POSITION — each
# position still floating >=10 minutes is ignored (NOT closed) and
# opens ONE next independent entry for itself: full lot, direction
# from the current indicator vote, its own SL/TP/profit-lock/
# time-exit. That new entry likewise earns its own bypass after
# floating >=10 minutes, and so on. Separately, an entry hitting
# TP/SL queues one replacement entry (incl. profit-lock SL and
# MT5-first hits via the adapter). Flat always opens.
NEXT_ENTRY_MIN_AGE_SEC = 600
# Parallel floor (Junes 22 Dec 2026 "terlalu sedikit" at 4 open):
# keep at least this many independent base positions open. Growth
# used to come only from the per-position 10m bypass while TP/SL
# replacements merely maintained the count, so the book sat at 4.
# Below the floor, top-up entries open in the same cycle (full lot,
# current vote direction, own SL/TP); the 10m bypass and TP/SL
# replacements still add on top of the floor. Margin cap applies.
MIN_PARALLEL_POSITIONS = 1  # revert: single position, no top-up
# Layering exact 21 Dec 2026 23:39 WIB: max ONE add-on leg, half
# the base lot (0.10 -> 0.05), only after floating >=10 minutes.
# (a) profit path — lock armed + favourable move >=0.4 ATR5 +
# vote >=4 same direction + trend aligned (gold M15); layer SL = lock price.
# (b) stuck path — age >=10m even if lock not armed / trend against;
# layer SL = base SL. Both: margin ok + TP remain >=0.25 ATR5.
LAYER_MAX = 1
LAYER_MOVE_ATR5 = 0.4
LAYER_VOTE_MIN = 4
LAYER_LOT_FRAC = 0.5
LAYER_MIN_AGE_SEC = 600
LAYER_MIN_GAP_SEC = 600        # retained duplicate guard; max is 1
LAYER_TP_REMAIN_ATR5 = 0.25
LAYER_SL_MIN_DIST_ATR5 = 0.25
RSI_SHORT_MIN, RSI_SHORT_MAX = 25, 55
# EA Pintar v2 live demo (Junes ACC 22 Dec 2026 17:30 WIB): gold new
# entries only; open legacy position keeps its stored levels. BTC off.
# Selective entry (Junes 23 Dec 2026 16:36 WIB "Coba jangan selalu
# open posisi" -> "Selective entry"; tightened 18:35 WIB
# "Perketat selective" after a flip entry 7s after a loss close;
# trend timeframe changed 18:46 WIB "Pakai trend m15 saja"):
# gold base entry only when |vote16| >= 8, M15 trend not against
# direction, price not chasing (long pos60<=0.70, short >=0.30),
# 60m move already <=2xATR5 in entry direction, the full gate has
# passed continuously for 4 minutes in the same direction, and
# 20 minutes have passed since the last loss close (SL/flip).
# Flat waits; open position keeps levels. In-sample 119 trades:
# combo n=33 PF1.64 vs all PF0.91 (not proven).
# SUPERSEDED 23 Dec 2026 21:14 WIB: Junes ordered "Open posisi
# setiap saat saja seperti sebelum nya" after selective held flat
# entries. Selective/anti-chase/cooldown/stability are OFF again;
# flat opens immediately in the voting16 direction (M15 trend is
# still one vote). Lot/SL/TP/slow lock/layer/time-exit unchanged.
SELECTIVE_ENTRY = False
# Reversal-candle gate (Junes 23 Dec 2026 21:53 WIB: "buat bot nya
# dapat membaca candle yang ingin balik arah agar tidak open di
# pucuk"): always-open stays, but a NEW gold base entry is held
# while the latest M1 candle (forming or just closed) at the
# 15-minute peak/trough shows a reversal pattern against the entry
# direction (shooting star / bearish engulfing / long-upper-wick
# rejection / evening star at the peak; hammer / bullish
# engulfing / long-lower-wick rejection / morning star at the
# trough). Self-clearing: once price pulls back off the extreme or
# a continuation candle prints, the pattern is gone and the flat
# entry opens as before. No vote/trend/pos60/cooldown/stability
# gate is re-enabled by this.
REVERSAL_CANDLE_GATE = True
REVERSAL_EXTREME_BARS = 15
# Layer reversal block (Junes 23 Dec 2026 22:44 WIB: "Kalo sinyal
# konfirmasi balik arah jangan layering", after a stuck layer opened
# at vote -12 against a long that then hit full SL): no layer leg
# (profit or stuck path) while reversal against the position is
# CONFIRMED — vote16 >=8 against the position AND M15 trend against
# it, or a reversal candle pattern against the position at the 15m
# extreme. A weak counter-signal alone still allows the stuck
# layer (always-open method unchanged); base entry unchanged.
LAYER_REVERSAL_VOTE_MIN = 8
SELECTIVE_VOTE_MIN = 8
SELECTIVE_POS60_MAX = 0.70
SELECTIVE_RET60_MAX_ATR5 = 2.0
SELECTIVE_STABLE_SEC = 4*60
SELECTIVE_COOLDOWN_SEC = SL_COOLDOWN_SEC
# Trend timeframe: gold reads trend from M15 only (Junes 23 Dec
# 2026 18:46 WIB); BTC keeps its existing M5 trend untouched.
TREND_TF = "M15" if SYMBOL == "XAUUSDm" else "M5"
EA_V2 = False  # off: exact 21 Dec 23:39 voting method restored
PAYOFF21 = False  # off: Junes chose the 23:39 voting method instead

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
    """All-techniques direction vote on completed M1 bars (+ trend:
    M15 for gold, M5 for BTC). Returns (direction, score, detail).
    +1 bullish / -1 bearish per technique; ATR/ADX measure strength,
    not direction alone."""
    closes = [c[4] for c in cs]; highs = [c[2] for c in cs]; lows = [c[3] for c in cs]
    cl = closes[-1]; votes = {}
    e20 = ema(closes, 20)[-1]; e50 = ema(closes, 50)[-1]; e200 = ema(closes, 200)[-1]
    votes["EMA20"] = 1 if cl > e20 else -1
    votes["EMA50/200"] = 1 if e50 > e200 else -1
    votes["SMA20/50"] = 1 if sma(closes, 20) > sma(closes, 50) else -1
    tr = trend_for_symbol(m5, cs[-1][0], cl)
    votes[f"Tren{TREND_TF}"] = (1 if tr == "up" else -1 if tr == "down"
                                else (1 if cl > e20 else -1))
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
            other_st = json.load(open(os.path.join(
                HERE, other_cfg["state"])))
        except Exception:
            other_st = {}
        mt5_syms = {p.get("symbol")
                    for p in ex.get("positions_detail") or []}
        # Reserve for paper legs MT5 does not hold yet (symbol absent
        # from the book): other pair (both-pair race) and own pair
        # (previous next-entries not yet mirrored). When the symbol
        # is on MT5, free_margin already reflects mirrored legs and
        # the adapter re-checks margin per leg before opening.
        for sym, cfg, pst in ((other_sym, other_cfg, other_st),
                              (SYMBOL, PAIR_CFG.get(SYMBOL, CFG), None)):
            if sym in mt5_syms:
                continue
            if pst is None:
                try:
                    pst = json.load(open(os.path.join(HERE, cfg["state"])))
                except Exception:
                    pst = {}
            for pos in all_positions(pst):
                for leg in position_legs(pos):
                    free -= (float(leg.get("units") or 0)
                             * float(leg.get("entry") or 0) * FX / lev)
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
    # Small ATR5: spread floors could push trigger beyond TP, lock
    # then never arms. Cap both inside TP distance.
    tp_dist = W75_TP_ATR5 * atr5
    trig = min(trig, 0.6 * tp_dist)
    lock = min(lock, 0.4 * tp_dist)
    return {
        "sl": entry - d * W75_SL_ATR5 * atr5,
        "tp": entry + d * W75_TP_ATR5 * atr5,
        "risk_dist": W75_SL_ATR5 * atr5,
        "atr5": round(atr5, 3),
        "be_trig_px": entry + d * trig,
        "lock_px": entry + d * lock,
        "lock_trail": max(trig - lock, 0.5 * SPREAD),
        "time_exit_sec": TIME_EXIT_SEC,
    }

def v2_levels(entry, d, atr5, regime):
    """EA Pintar v2 exit levels (shadow/backtest identical)."""
    import ea_v2
    tp_mult = ea_v2.TPM * (0.75 + 0.8 * regime)
    return {
        "sl": entry - d * ea_v2.SLM * atr5,
        "tp": entry + d * tp_mult * atr5,
        "risk_dist": ea_v2.SLM * atr5,
        "atr5": round(atr5, 3),
        "be_trig_px": entry + d * ea_v2.TRIG * atr5,
        "lock_px": entry + d * ea_v2.LOCK * atr5,
        "lock_trail": (ea_v2.TRIG - ea_v2.LOCK) * atr5,
        "time_exit_sec": ea_v2.HOLD_MIN * 60,
        "tp_mult": round(tp_mult, 3),
        "trail_mult": round(0.55 - 0.3 * regime, 3),
        "regime": round(regime, 3),
    }

def payoff21_levels(entry, d, atr5):
    """Exact 21 Dec always-open payoff exits: SL 2xATR5, TP 2R
    (=4xATR5), BE-lock after +1R (=2xATR5), time-exit 10h.
    Lock floor 0.35pt = execution fix above spread (21 Dec design
    locked at entry; MT5 gap/spread turned entry-locks into losses)."""
    dist = 2.0 * atr5
    return {"sl": entry - d * dist, "tp": entry + d * 2.0 * dist,
            "risk_dist": dist, "atr5": round(atr5, 3),
            "be_trig_px": entry + d * dist,
            "lock_px": entry + d * 0.35,
            "lock_trail": dist - 0.35,
            "time_exit_sec": 10 * 60 * 60, "tp_mult": 4.0}

def payoff21_signal(cs, m5):
    """Exact 21 Dec decide(): M15 regime EMA20/50+slope, range fade
    to 20-bar mid, breakout 20-bar momentum. Completed M1 bars
    aggregated to M15 buckets; always returns a direction."""
    buckets = {}
    for c in cs:
        k = int(c[0]) // 900 * 900
        b = buckets.get(k)
        if b is None: buckets[k] = [k, c[1], c[2], c[3], c[4]]
        else:
            b[2] = max(b[2], c[2]); b[3] = min(b[3], c[3]); b[4] = c[4]
    m15 = [buckets[k] for k in sorted(buckets)]
    # drop last bucket if incomplete (<15 M1 bars in it)
    if m15 and sum(1 for c in cs if int(c[0]) // 900 * 900 == m15[-1][0]) < 15:
        m15 = m15[:-1]
    if len(m15) < 55:
        return None
    closes = [c[4] for c in m15]; price = closes[-1]
    e20 = ema(closes, 20); e50 = ema(closes, 50)
    a5 = atr5_of(m5, 0)
    slope = (e20[-1] - e20[-11]) / a5 if a5 else 0
    hi = max(c[2] for c in m15[-20:-1]); lo = min(c[3] for c in m15[-20:-1])
    mid = (hi + lo) / 2
    if price > hi: side, regime = "long", "breakout_up"
    elif price < lo: side, regime = "short", "breakout_down"
    elif e20[-1] > e50[-1] and slope > 0.05: side, regime = "long", "trend_up"
    elif e20[-1] < e50[-1] and slope < -0.05: side, regime = "short", "trend_down"
    elif price >= mid: side, regime = "short", "range"
    else: side, regime = "long", "range"
    return {"side": side, "regime": regime, "atr5": a5,
            "score": round(slope, 4)}


def v2_signal(cs, m5, now_ts, htf=None):
    """EA v3 HTF direction: 60% M30/H1/H4 structure + 40% M5 timing,
    completed bars only. Returns dict(side, score, detail, atr5) or
    None/error if HTF data insufficient — caller must NOT fall back
    to the old short-horizon vote."""
    if len(cs) < 300 or len(m5) < 30:
        return None
    try:
        import ea_v2
        brain = ea_v2.Brain([tuple(c) for c in cs],
                            [tuple(c) for c in m5],
                            ea_v2.load_model(), indicator_vote,
                            htf={k: [tuple(c) for c in v]
                                 for k, v in (htf or {}).items()},
                            now_ts=now_ts)
        score, detail = brain.score_smooth(len(cs) - 1)
        if score is None:
            return {"error": detail.get("error", "data HTF kurang")}
        return {"side": "long" if score >= 0 else "short",
                "score": round(score, 4), "detail": detail,
                "atr5": brain.atr_at(now_ts)}
    except Exception as e:
        return {"error": str(e)[:200]}

def arm_profit_lock(pos, hi, lo, armed_ts=None):
    """Once price moves W75_BE_TRIG_ATR5 in favour, move SL to lock a
    small profit. Checked AFTER SL/TP on the same bar (conservative,
    matches backtest ordering). armed_ts records WHEN the lock armed:
    bar replay must not apply the locked SL to the part of a bar that
    happened before arming (18 Dec 19:06 WIB: lock armed live mid-bar,
    replay then filled the paper exit at that bar's open 3653.747,
    booking -Rp147.661 while MT5 closed the lock at +Rp55.110)."""
    if not pos.get("be_trig_px"):
        return False
    d = 1 if pos["side"] == "long" else -1
    trig = pos["be_trig_px"]
    extreme = hi if d > 0 else lo
    # EA v2 trailing: track favourable extreme, ratchet SL behind it
    # (floor = lock_px). Legacy positions have no trail_mult: fixed lock.
    if pos.get("trail_mult"):
        best = pos.get("best", pos["entry"])
        pos["best"] = max(best, hi) if d > 0 else min(best, lo)
    if pos.get("be") and not pos.get("trail_mult"):
        return False  # fixed lock (revert): no trailing ratchet
    if (extreme - trig) * d < 0 and not pos.get("be"):
        return False
    if pos.get("trail_mult"):
        cand = pos["best"] - d * pos["trail_mult"] * float(pos.get("atr5") or 0)
        cand = (max(cand, pos["lock_px"]) if d > 0
                else min(cand, pos["lock_px"]))
        new_sl = max(pos["sl"], cand) if d > 0 else min(pos["sl"], cand)
        changed = new_sl != pos["sl"] or not pos.get("be")
        pos["be"] = True
        pos["sl"] = new_sl
        if armed_ts is not None and pos.get("be_armed_ts") is None:
            pos["be_armed_ts"] = armed_ts
        return changed
    pos["be"] = True
    pos["sl"] = pos["lock_px"]
    if armed_ts is not None:
        pos["be_armed_ts"] = armed_ts
    return True

def exit_bar_range(d, op, hi, lo):
    """Bar OHLC are MT5 BID prices. MT5 triggers long exits on bid
    but short exits on ask (= bid + spread). Replaying a short on
    raw bid hi/lo fired paper TP one spread EARLY (MT5 TP not yet
    reached, leg left open / stale-closed at market) and paper SL
    one spread LATE (MT5 SL closed the loss first) — verified
    22 Dec 2026: 'yang rugi di-close, yang profit tidak'. Shift the
    whole bar to ask for shorts so paper and MT5 exit together."""
    if d > 0:
        return op, hi, lo
    return op + SPREAD, hi + SPREAD, lo + SPREAD

def bar_exit_winner(d, opx, sl, tp, hit_sl, hit_tp):
    """Both levels inside one bar: intrabar order is unknown, but
    the level nearer the bar open was almost certainly touched
    first. Old code always took SL, so a bar that reached TP then
    reversed to the profit-lock booked the small lock/loss and
    never the TP. Tie -> SL (conservative)."""
    if hit_sl and hit_tp:
        return "TP" if abs(tp - opx) < abs(sl - opx) else "SL"
    if hit_sl:
        return "SL"
    if hit_tp:
        return "TP"
    return None

def position_legs(pos):
    return [pos] + list(pos.get("layers") or []) if pos else []

def leg_pnl(leg, exit_px):
    d = 1 if leg["side"] == "long" else -1
    return ((exit_px - leg["entry"]) * d - SPREAD/2) * leg["units"] * float(leg.get("fx_usdidr") or FX)

def layers_opened(pos):
    """Layers ever opened on this position (lifetime quota, so a
    layer that exited on its own SL/TP is not refilled). Legacy
    positions predate the counter: derive it from the legs present."""
    try:
        n = int(pos.get("layers_opened") or 0)
    except Exception:
        n = 0
    legs = pos.get("layers") or []
    return max(n, len(legs),
               max([int(l.get("layer") or 0) for l in legs] or [0]))

def layer_lot(pos):
    """Half the BASE position's lot (not the current lot setting),
    rounded DOWN to the 0.01 step so it never exceeds half
    (base 0.05 -> 0.02, base 0.10 -> 0.05), floored at demo min."""
    base = float(pos.get("units") or 0) / float(pos.get("contract_size") or CONTRACT)
    return max(0.01, int(base * LAYER_LOT_FRAC * 100 + 1e-9) / 100)

def selective_entry_ok(cs, side, score, trend, st=None, now_ts=None,
                       atr5=None, update=True):
    """Gold selective-entry gate. Returns (ok, reason, pos60).

    With st+now_ts (live/replay entry paths) also enforces the
    20m post-loss cooldown and 4m continuous-signal stability;
    stability only accumulates while flat, so a signal that built
    up against an open position cannot flip-enter instantly."""
    if not SELECTIVE_ENTRY or SYMBOL != "XAUUSDm":
        return True, "selective off", None
    if side not in ("long", "short"):
        return False, "arah belum ada", None
    d = 1 if side == "long" else -1
    seg = cs[-60:] if cs else []
    hi = max((c[2] for c in seg), default=0); lo = min((c[3] for c in seg), default=0)
    px = cs[-1][4] if cs else 0
    pos60 = (px - lo) / (hi - lo) if hi > lo else 0.5
    base_fail = None
    if score * d < SELECTIVE_VOTE_MIN:
        base_fail = f"vote {score:+d} belum >= {SELECTIVE_VOTE_MIN} searah"
    elif trend == ("down" if d > 0 else "up"):
        base_fail = f"tren {TREND_TF} {trend} melawan {side}"
    elif d > 0 and pos60 > SELECTIVE_POS60_MAX + 1e-9:
        base_fail = f"chase puncak range pos60 {pos60:.2f} > {SELECTIVE_POS60_MAX:.2f}"
    elif d < 0 and pos60 < 1 - SELECTIVE_POS60_MAX - 1e-9:
        base_fail = f"chase dasar range pos60 {pos60:.2f} < {1 - SELECTIVE_POS60_MAX:.2f}"
    elif atr5 and atr5 > 0 and len(cs) > 60:
        ret60 = d * (px - cs[-61][4]) / atr5
        if ret60 > SELECTIVE_RET60_MAX_ATR5:
            base_fail = (f"gerak 60m sudah {ret60:.1f}xATR5 searah "
                         f"(maks {SELECTIVE_RET60_MAX_ATR5:g}x) — chase")
    if st is None or now_ts is None:
        return (base_fail is None), (base_fail or "selective lolos"), pos60
    if base_fail:
        if update:
            st.pop("selective_stable", None)
        return False, base_fail, pos60
    # Cooldown: canonical key set on loss close (bot + adapter);
    # derive from last base trade if state predates the gate.
    cooldown_until = float(st.get("cooldown_until") or 0)
    if not cooldown_until:
        for tr in reversed(st.get("trades") or []):
            if "layers" in tr and tr.get("closed"):
                try:
                    closed_ts = datetime.fromisoformat(tr["closed"]).timestamp()
                except Exception:
                    break
                if float(tr.get("pnl") or 0) < 0:
                    cooldown_until = closed_ts + SELECTIVE_COOLDOWN_SEC
                    st["cooldown_until"] = cooldown_until
                break
    # Stability tracking (flat only; a >2m observation gap resets,
    # continuity cannot be proven across downtime).
    stable_for = 0
    if update and not all_positions(st):
        cur = st.get("selective_stable") or {}
        if cur.get("side") != side or now_ts - float(cur.get("last") or 0) > 120:
            cur = {"side": side, "since": now_ts, "last": now_ts}
        else:
            cur["last"] = now_ts
        st["selective_stable"] = cur
        stable_for = now_ts - float(cur["since"])
    elif update:
        st.pop("selective_stable", None)
    if now_ts < cooldown_until:
        return False, (f"cooldown sesudah loss "
                       f"{int(cooldown_until - now_ts) // 60 + 1} mnt lagi"), pos60
    if stable_for < SELECTIVE_STABLE_SEC:
        return False, (f"sinyal stabil {int(stable_for)}/{SELECTIVE_STABLE_SEC} dtk "
                       f"({side})"), pos60
    return True, "selective lolos", pos60

def reversal_candle_gate(cs, side):
    """Gold peak/trough reversal-candle gate. Returns
    (ok, reason, pattern). ok=False only when the latest M1 candle
    sits at the 15m extreme in the entry direction AND its shape
    says price is being rejected / turning against that direction.
    Mid-range reversal candles never block (that was selective)."""
    if not REVERSAL_CANDLE_GATE or SYMBOL != "XAUUSDm":
        return True, "reversal gate off", None
    if side not in ("long", "short") or not cs or len(cs) < 16:
        return True, "data candle kurang", None
    d = 1 if side == "long" else -1
    seg = cs[-REVERSAL_EXTREME_BARS:]
    hi = max(c[2] for c in seg); lo = min(c[3] for c in seg)
    if hi <= lo:
        return True, "range datar", None
    c = cs[-1]; p = cs[-2]; p2 = cs[-3]
    _t, op, ch, clow, cl = c[:5]
    _pt, pop, ph, pl, pcl = p[:5]
    _p2t, p2op, _p2h, _p2l, p2cl = p2[:5]
    rng = ch - clow
    if rng <= 0:
        return True, "candle datar", None
    # Noise guard: a reversal shape on a candle far smaller than
    # the recent median M1 range is spread jitter, not rejection.
    ranges = sorted(x[2] - x[3] for x in cs[-20:])
    median_rng = ranges[len(ranges) // 2]
    if median_rng > 0 and rng < 0.7 * median_rng:
        return True, "candle reversal terlalu kecil (noise)", None
    body = abs(cl - op)
    upper = ch - max(op, cl)
    lower = min(op, cl) - clow
    close_pos = (cl - clow) / rng  # 0 = close at low, 1 = at high
    p_body = abs(pcl - pop); p_rng = ph - pl
    p2_body = abs(p2cl - p2op); p2_rng = _p2h - _p2l
    pattern = None
    if d > 0:
        # At the peak: this candle's high is in the top 10% of the
        # 15m range (it made / is probing the peak).
        if (ch - lo) / (hi - lo) < 0.90:
            return True, "bukan di pucuk 15m", None
        if upper >= 2 * body and upper >= 0.5 * rng and close_pos <= 0.40:
            pattern = "shooting star di pucuk"
        elif body <= 0.2 * rng and upper >= 0.6 * rng:
            pattern = "doji sumbu atas panjang di pucuk (penolakan harga)"
        elif (pcl > pop and cl < op and op >= pcl - 1e-9
              and cl <= pop + 1e-9 and body >= p_body
              and body >= 0.5 * rng):
            pattern = "bearish engulfing di pucuk"
        elif (p2cl > p2op and p2_rng > 0 and p2_body >= 0.6 * p2_rng
              and p_rng > 0 and p_body <= 0.3 * p_rng and ph >= ch - 1e-9
              and cl < op and cl < (p2op + p2cl) / 2):
            pattern = "evening star di pucuk"
    else:
        if (clow - lo) / (hi - lo) > 0.10:
            return True, "bukan di dasar 15m", None
        if lower >= 2 * body and lower >= 0.5 * rng and close_pos >= 0.60:
            pattern = "hammer di dasar"
        elif body <= 0.2 * rng and lower >= 0.6 * rng:
            pattern = "doji sumbu bawah panjang di dasar (penolakan harga)"
        elif (pcl < pop and cl > op and op <= pcl + 1e-9
              and cl >= pop - 1e-9 and body >= p_body
              and body >= 0.5 * rng):
            pattern = "bullish engulfing di dasar"
        elif (p2cl < p2op and p2_rng > 0 and p2_body >= 0.6 * p2_rng
              and p_rng > 0 and p_body <= 0.3 * p_rng and pl <= clow + 1e-9
              and cl > op and cl > (p2op + p2cl) / 2):
            pattern = "morning star di dasar"
    if pattern:
        where = "pucuk" if d > 0 else "dasar"
        return False, (f"candle reversal {pattern} — entry {side} "
                       f"ditahan, jangan open di {where}"), pattern
    return True, "tidak ada candle reversal melawan arah", None

def layer_allowed(pos, price, ind_dir, ind_score, trend, now_ts,
                  margin_free_ok, cs=None):
    """Layer gate for one position. Returns (ok, reason) with
    reason 'profit' / 'stuck10m' when allowed."""
    if not pos:
        return False, "flat"
    if layers_opened(pos) >= LAYER_MAX:
        return False, "max layer"
    legs = pos.get("layers") or []
    # Gap survives a layer closing fast: last_layer_opened persists
    # on the base, open legs alone forgot it (L2 burst after L1 died).
    last = max([float(pos.get("last_layer_opened") or 0)]
               + [float(l.get("opened") or 0) for l in legs])
    if last and now_ts - last < LAYER_MIN_GAP_SEC:
        return False, "jeda antar-layer belum 10 menit"
    d = 1 if pos["side"] == "long" else -1
    atr5 = float(pos.get("atr5") or 0)
    if atr5 <= 0:
        return False, "atr5 invalid"
    if (pos["tp"] - price) * d < LAYER_TP_REMAIN_ATR5 * atr5:
        return False, "terlalu dekat TP"
    if not margin_free_ok:
        return False, "margin layer tidak cukup"
    _opened = pos.get("opened")
    age = now_ts - float(_opened if _opened is not None else now_ts)
    if age < LAYER_MIN_AGE_SEC:
        return False, "floating belum 10 menit"
    # Confirmed reversal against the position: never add a layer
    # into a turn the signal has already confirmed (Junes 22:44).
    if SYMBOL == "XAUUSDm":
        if (ind_dir != pos["side"]
                and ind_score * d <= -LAYER_REVERSAL_VOTE_MIN
                and trend == ("down" if d > 0 else "up")):
            return False, (f"sinyal balik arah terkonfirmasi "
                           f"(vote {ind_score:+d} + tren {TREND_TF} "
                           f"melawan posisi) — layer ditahan")
        if cs:
            _rok, _rwhy, _rpat = reversal_candle_gate(cs, pos["side"])
            if not _rok:
                return False, (f"sinyal balik arah terkonfirmasi "
                               f"({_rpat}) — layer ditahan")
    move = (price - pos["entry"]) * d
    if pos.get("be") and move >= LAYER_MOVE_ATR5 * atr5:
        # Profit path: lock armed and price well in favour. Vote and
        # trend must agree; failing that, do not circumvent via the
        # stuck path in the same conditions.
        if ind_dir != pos["side"] or ind_score * d < LAYER_VOTE_MIN:
            return False, "vote tidak searah/kuat"
        if trend != ("up" if d > 0 else "down"):
            return False, f"tren {TREND_TF} tidak searah"
        if (pos["sl"] - pos["entry"]) * d <= 0:
            return False, "SL belum profit"
        # Layer SL = lock price; if market hugs it the layer dies in
        # ~1s inside spread (live: 0.217 dist vs 0.2 spread, -Rp22rb).
        lock_px = float(pos.get("lock_px") or pos["sl"])
        if (price - lock_px) * d < max(0.35, 0.12 * atr5):
            return False, "SL layer terlalu dekat harga"
        return True, "profit"
    # Selective: stuck layer must not add against current signal.
    if SELECTIVE_ENTRY and SYMBOL == "XAUUSDm":
        if ind_dir != pos["side"] or ind_score * d < LAYER_VOTE_MIN:
            return False, "selective: vote layer tidak searah/kuat"
        if trend == ("down" if d > 0 else "up"):
            return False, f"selective: tren {TREND_TF} melawan layer"
    # Stuck path: floating >=10m without (enough) favourable move —
    # layer at the base SL level so risk stays bounded; skip if
    # price is already hugging that SL (instant stop-out).
    if (price - pos["sl"]) * d < LAYER_SL_MIN_DIST_ATR5 * atr5:
        return False, "terlalu dekat SL dasar"
    return True, "stuck10m"

def maybe_add_layer(st, price, ind_dir, ind_score, trend, now_ts,
                    margin_ok_for_lot, entry_px=None, cs=None):
    """Open at most ONE layer per call (oldest eligible position
    first) so several positions ageing together cannot burst-add.
    margin_ok_for_lot: callable(lot)->bool (or a plain bool).
    Returns an event string or None."""
    for pos in sorted(all_positions(st),
                      key=lambda p: float(p.get("opened") or 0)):
        if pos.get("strategy") not in (None, "voting-21des-2339", "selective-voting16", "always-open-voting16"):
            continue  # legacy position keeps its own method/levels
        lot = layer_lot(pos)
        margin_ok = (margin_ok_for_lot(lot)
                     if callable(margin_ok_for_lot)
                     else bool(margin_ok_for_lot))
        ok, why = layer_allowed(pos, price, ind_dir, ind_score,
                                trend, now_ts, margin_ok, cs=cs)
        if not ok:
            continue
        d = 1 if pos["side"] == "long" else -1
        n = layers_opened(pos) + 1
        if any(int(l.get("layer") or 0) == n
               for l in pos.get("layers") or []):
            continue  # tag L<n> already used: never duplicate a leg
        _entry = (entry_px(pos["side"]) if callable(entry_px)
                  else entry_px)
        leg = {"symbol": SYMBOL, "contract_size": CONTRACT,
               "side": pos["side"],
               "entry": _entry if _entry is not None
                        else price + d * SPREAD / 2,
               "sl": pos["sl"],  # trailing lock SL (profit) / base SL (stuck)
               "tp": pos["tp"], "layer_reason": why,
               "units": lot * CONTRACT, "lot": lot,
               "opened": int(now_ts), "layer": n,
               "vote_score": ind_score, "fx_usdidr": FX,
               "atr5": pos.get("atr5"),
               "opened_iso": datetime.fromtimestamp(
                   now_ts, timezone.utc).isoformat(),
               "entry_id": f"{pos.get('entry_id') or pos.get('opened')}-L{n}"}
        pos.setdefault("layers", []).append(leg)
        pos["layers_opened"] = n
        pos["last_layer_opened"] = int(now_ts)
        return (f"layer {n}/{LAYER_MAX} opened {leg['side']} "
                f"lot {lot:.2f} @ {leg['entry']:.2f} "
                f"sl {leg['sl']:.2f} tp {leg['tp']:.2f} ({why}) "
                f"vote {ind_score:+d}")
    return None

def close_layer_leg(st, events, pos, leg, exit_px, reason, when_ts):
    """A layer leg exits on its OWN SL/TP: book only that leg, keep
    the base position (and other layer) open, queue NO replacement
    entry, and keep the lifetime layer quota spent."""
    pnl = leg_pnl(leg, exit_px)
    st["equity"] += pnl
    st["trades"].append({**leg, "exit": exit_px,
                         "reason": f"layer {leg.get('layer')} {reason}",
                         "pnl": round(pnl, 2),
                         "base_entry_id": pos.get("entry_id"),
                         "closed": datetime.fromtimestamp(
                             when_ts, timezone.utc).isoformat()})
    pos["layers"] = [l for l in pos.get("layers") or [] if l is not leg]
    events.append(f"closed layer {leg.get('layer')} {leg['side']} "
                  f"{reason} pnl {pnl:+.2f}")

def _position_key(p):
    # Identity of one independent entry. entry_id alone can collide
    # for two entries opened in the same second; opened_iso carries
    # microseconds for live entries, so the pair is unique per entry
    # while exact state copies (alias/duplicates) share both.
    if p.get("opened_iso"):
        return (p.get("entry_id") or f"{p.get('opened')}-{p.get('side')}",
                p["opened_iso"])
    # Legacy entries without opened_iso: exact copies share levels,
    # distinct same-second entries differ in entry/SL/TP.
    return (p.get("opened"), p.get("side"), p.get("entry"),
            p.get("sl"), p.get("tp"))

def all_positions(st):
    """All open independent entries. Normalizes legacy state:
    st['positions'] is the list, st['position'] aliases the oldest
    (dashboard/adapter compat).

    Dedupe by entry identity, NEVER by dict equality: after the
    adapter aligns the list copy's entry to the MT5 fill, the saved
    alias no longer equals it, so an equality check re-inserted the
    alias as a NEW position every cycle — each copy carried the
    legacy layer leg, and the adapter kept opening base+layer
    duplicates (GS-<opened>-2, -3, ... -11) on MT5 (22 Dec 2026)."""
    poss = st.get("positions")
    if not isinstance(poss, list):
        poss = [st["position"]] if st.get("position") else []
    seen = set(); deduped = []
    for p in poss:
        k = _position_key(p)
        if k in seen:
            continue
        seen.add(k); deduped.append(p)
    alias = st.get("position")
    if alias and _position_key(alias) not in seen:
        deduped.insert(0, alias)
    st["positions"] = deduped
    st["position"] = deduped[0] if deduped else None
    return deduped

def pending_next_entries(st):
    try:
        return max(0, int(st.get("pending_next_entries") or 0))
    except Exception:
        return 0

def _migrate_legacy_bypass(st, poss):
    """Legacy global once-flag -> per-position flag: the oldest open
    position is the one whose bypass was spent; every other open
    position still owns its own bypass."""
    if "next_entry_10m_used" not in st:
        return
    used = bool(st.pop("next_entry_10m_used"))
    if poss and not any("bypass_10m_done" in p for p in poss):
        oldest = min(poss, key=lambda p: float(p.get("opened") or 0))
        for p in poss:
            p["bypass_10m_done"] = used and p is oldest

def bypass_due_positions(st, now_ts):
    return []  # revert: no floating>=10m bypass

def next_entry_due(st, now_ts):
    """Revert 22 Dec 2026 to yesterday-night method: ONE position.
    Entry only when flat (always-open). No parallel top-up, no
    floating>=10m bypass, no queued replacement while a position
    is open — a TP/SL close makes the book flat and the same
    cycle opens the next single entry."""
    return not all_positions(st)

def consume_next_entry(st, now_ts=None):
    st["pending_next_entries"] = 0
    return "flat"

def make_position(side, entry, atr5, vote_score, opened_ts, v2=None, payoff=None):
    d = 1 if side == "long" else -1
    levels = (payoff21_levels(entry, d, atr5) if payoff else
              v2_levels(entry, d, atr5, v2["detail"]["regime"])
              if v2 else w75_levels(entry, d, atr5))
    pos = {"symbol": SYMBOL, "contract_size": CONTRACT,
            "side": side, "entry": entry,
            **levels,
            "units": lot_setting() * CONTRACT, "be": False,
            "opened": int(opened_ts), "vote_score": vote_score,
            "fx_usdidr": FX, "layers": [], "layers_opened": 0,
            "bypass_10m_done": False,
            "opened_iso": datetime.fromtimestamp(
                opened_ts, timezone.utc).isoformat(),
            "entry_id": f"{int(opened_ts)}-{side}"}
    if not payoff and not v2:
        pos.update({"strategy": "always-open-voting16",
                    "alasan": f"ALWAYS-OPEN Junes 23 Des 21:14: flat langsung open arah voting16 (tren {TREND_TF} ikut vote), tanpa gate selective/anti-chase/cooldown/stabil, hanya ditahan candle reversal di pucuk/dasar 15m; SL2xATR5 TP0,75xATR5 lock lambat +0,25 setelah 0,40 layer maks1/10mnt"})
    if payoff:
        pos.update({"strategy": "payoff-21des",
                    "alasan": f"metode 21 Des M15 {payoff['regime']} SL2xATR5 TP2R BE+1R"})
    if v2:
        det = v2["detail"]
        pos.update({
            "strategy": "ea-pintar-v3", "best": entry,
            "v2_score": v2["score"], "v2_consensus": det["consensus"],
            "v2_ridge": det["ridge"], "v2_pos60": det["pos60"],
            "v2_experts": det["experts"],
            "alasan": (f"skor HTF {v2['score']:.2f} "
                       f"(M30 {det.get('htf', {}).get('m30')} "
                       f"H1 {det.get('htf', {}).get('h1')} "
                       f"H4 {det.get('htf', {}).get('h4')} "
                       f"timingM5 {det.get('timing_m5')}) "
                       f"rezim {det['regime']:.2f} pos60 {det['pos60']}"),
        })
    return pos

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
        "trend_tf": TREND_TF, "trend": trend,
        "trend_m15": trend if TREND_TF == "M15" else None,
        "trend_m5": trend if TREND_TF == "M5" else None,
        "rsi": detail.get("rsi"), "adx": detail.get("adx"),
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
            "positions": [],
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

def m15_closes_at(m5, t, cl):
    """M15 closes as of minute bar time t, aggregated from M5 bars.

    Completed M15 buckets use the last M5 close inside the bucket;
    the forming M15 bucket close is the current minute/live close.
    M5 bars from later in the forming bucket are never read, so a
    replayed bar cannot see its own future."""
    bucket = t - t % 900
    by_bucket = {}
    for c in m5 or ():
        if c[0] < bucket:
            by_bucket[c[0] - c[0] % 900] = c[4]
    closes = [by_bucket[k] for k in sorted(by_bucket)]
    closes.append(cl)
    return closes

def trend_m15_at(m5, t, cl):
    """M15 EMA50/200 trend (same up/down/flat rule as trend_at, but
    on M15 closes: EMA50 vs EMA200, price vs EMA50, EMA50 slope
    over the last 3 M15 bars)."""
    closes = m15_closes_at(m5, t, cl)
    if len(closes) < 4:
        return "flat"
    e50, e200 = ema(closes, 50), ema(closes, 200)
    if e50[-1] > e200[-1] and closes[-1] > e50[-1] and e50[-1] > e50[-4]:
        return "up"
    if e50[-1] < e200[-1] and closes[-1] < e50[-1] and e50[-1] < e50[-4]:
        return "down"
    return "flat"

def trend_for_symbol(m5, t, cl):
    """Gold trend = M15 only (Junes 23 Dec 2026); BTC stays M5."""
    return trend_m15_at(m5, t, cl) if TREND_TF == "M15" else trend_at(m5, t, cl)

def close_position(st, events, exit_px, reason, when_ts, pos=None):
    poss = all_positions(st)
    pos = pos if pos is not None else (poss[0] if poss else None)
    if pos is None:
        return
    pnl = sum(leg_pnl(leg, exit_px) for leg in position_legs(pos))
    st["equity"] += pnl
    st["last_close_ts"] = int(when_ts)
    st["trades"].append({**pos, "exit": exit_px, "reason": reason,
                         "exit_kind": ("lock" if reason == "SL"
                                       and pos.get("be") else reason),
                         "pnl": round(pnl, 2),
                         "closed": datetime.fromtimestamp(when_ts, timezone.utc).isoformat()})
    # Always-open restored: a close never starts an entry cooldown;
    # flat reopens in the same/next cycle.
    st["cooldown_until"] = 0
    st.pop("selective_stable", None)
    # Revert: no replacement queue; flat alone reopens (same cycle).
    st["pending_next_entries"] = 0
    events.append(f"closed {pos['side']} {reason} pnl {pnl:+.2f}")
    # Remove by identity: equality could remove a different entry
    # whose dict happens to compare equal.
    st["positions"] = poss = [p for p in poss if p is not pos]
    st["position"] = poss[0] if poss else None

def process(st, cs, price, now_ts, m5=(), forming=None, forming_m5=None,
            bid=None, ask=None, htf=None):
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
    events = []; signal = "none"
    if st["last_bar"]:
        todo = [i for i, c in enumerate(cs) if c[0] > st["last_bar"]]
    else:
        todo = [len(cs) - 1] if cs else []
    for i in todo:
        t, op, hi, lo, cl = cs[i][:5]  # candle may carry tick_volume as [5]
        bar_end = t + 60
        # --- manage every open entry on this bar (not entry bar) ---
        for pos in list(all_positions(st)):
            # Only bars starting at/after entry: entry-bar hi/lo
            # includes pre-entry price and faked TP/SL/lock hits.
            if t >= float(pos["opened"]):
              d = 1 if pos["side"] == "long" else -1
              # Exit-side bar range: bid for long, ask for short.
              opx, hix, lox = exit_bar_range(d, op, hi, lo)
              # Layer legs exit on their OWN SL/TP first (base may
              # stay open). Only bars starting at/after the leg
              # opened: an earlier bar's hi/lo predates the leg and
              # must not fake a hit; the live check below covers
              # the leg's opening bar in real time.
              for leg in list(pos.get("layers") or []):
                  if t < float(leg.get("opened") or 0):
                      continue
                  l_hit_sl = lox <= leg["sl"] if d > 0 else hix >= leg["sl"]
                  l_hit_tp = hix >= leg["tp"] if d > 0 else lox <= leg["tp"]
                  l_win = bar_exit_winner(d, opx, leg["sl"], leg["tp"],
                                          l_hit_sl, l_hit_tp)
                  if l_win == "SL":
                      fill = (min(opx, leg["sl"]) if d > 0
                              else max(opx, leg["sl"]))
                      close_layer_leg(st, events, pos, leg, fill,
                                      "SL", bar_end)
                  elif l_win == "TP":
                      fill = (max(opx, leg["tp"]) if d > 0
                              else min(opx, leg["tp"]))
                      close_layer_leg(st, events, pos, leg, fill,
                                      "TP", bar_end)
              # A profit lock armed mid-bar (live tick) only governs price
              # AFTER it armed; this bar's open/low may predate arming and
              # the live-price check already adjudicated that sequence.
              # Skip SL replay for a bar that started before arming.
              lock_predates_bar = (not pos.get("be")
                                   or pos.get("be_armed_ts") is not None
                                   and t >= pos["be_armed_ts"])
              hit_sl = lock_predates_bar and (lox <= pos["sl"] if d > 0
                                              else hix >= pos["sl"])
              hit_tp = hix >= pos["tp"] if d > 0 else lox <= pos["tp"]
              win = bar_exit_winner(d, opx, pos["sl"], pos["tp"],
                                    hit_sl, hit_tp)
              if win == "SL":
                  # Gap through SL fills at the bar open, not at SL price.
                  fill = min(opx, pos["sl"]) if d > 0 else max(opx, pos["sl"])
                  close_position(st, events, fill, "SL", bar_end, pos)
              elif win == "TP":
                  fill = max(opx, pos["tp"]) if d > 0 else min(opx, pos["tp"])
                  close_position(st, events, fill, "TP", bar_end, pos)
              elif bar_end - pos["opened"] >= pos.get("time_exit_sec", 60*60):
                  close_position(st, events, cl, "time", bar_end, pos)
              if any(p is pos for p in all_positions(st)) and arm_profit_lock(pos, hix, lox, armed_ts=bar_end):
                  events.append(f"profit lock armed, sl->{pos['sl']:.2f}")
        # --- entry signal on this bar ---
        if i < 4 or bar_end < now_ts - 12 * 60:
            continue
        # Aggressive demo: momentum direction, no pullback/cross/session/
        # cooldown gates. Full indicator vote decides forced START entry
        # below; in-loop entry uses trend/EMA/RSI momentum.
        trend = trend_for_symbol(m5, t, cl)
        sig = "none"; _vs = 0; _vd_detail = {}
        if (trend == "up" or (trend == "flat" and cl > e20[i])) and cl > e20[i] and RSI_LONG_MIN <= r[i] < RSI_LONG_MAX:
            sig = "long"
        elif (trend == "down" or (trend == "flat" and cl < e20[i])) and cl < e20[i] and RSI_SHORT_MIN < r[i] <= RSI_SHORT_MAX:
            sig = "short"
        if i == todo[-1]:
            signal = sig
        if sig != "none" and next_entry_due(st, bar_end) and i >= 60:
            # M5 as of this bar only: full m5 includes the forming
            # bucket from the future relative to a replayed entry.
            _vd, _vs, _vd_detail = indicator_vote(
                cs[:i+1], [c for c in m5 if c[0] <= t])
            # Analyze direction first; indicator vote is authoritative.
            sig = _vd
        # Accuracy/no-delay: queued TP/SL replacement, 10m bypass
        # or parallel-floor top-up opens ONLY in live block (live
        # bid/ask+vote), never backdated to a replayed bar close.
        # In-loop replay entry is the flat case only.
        _sel_ok, _sel_why, _sel_pos60 = selective_entry_ok(
            cs[:i+1], sig, _vs, trend, st=st, now_ts=bar_end,
            atr5=atr5_of([c for c in m5 if c[0] <= t], a[i]),
            update=(sig != "none" and next_entry_due(st, bar_end) and i >= 60))
        _rev_ok, _rev_why, _rev_pat = reversal_candle_gate(cs[:i+1], sig)
        if (sig != "none" and _sel_ok and _rev_ok and not EA_V2 and not PAYOFF21 and next_entry_due(st, bar_end)
                and not all_positions(st)
                and pending_next_entries(st) == 0
                and not bypass_due_positions(st, bar_end)
                and a[i] > 0 and bot_enabled() and pair_enabled() and margin_ok(cl) and SOURCE.startswith("Exness") and now_ts - MARKET_TS < 45):
            d = 1 if sig == "long" else -1
            entry = cl + d * SPREAD / 2
            a5 = atr5_of([c for c in m5 if c[0] <= t], a[i])
            dist = W75_SL_ATR5 * a5
            # oz; equity IDR. Junes 17 Dec 2026 "Abaikan risk": floor at
            # 1 oz = demo min lot 0.01, even if above the 0.5% budget,
            # so paper PnL matches the demo position actually opened.
            _trigger = consume_next_entry(st, bar_end)
            new_pos = make_position(sig, entry, a5, _vs, bar_end)
            new_pos["entry_trigger"] = _trigger
            new_pos["market"] = entry_market(
                cs[:i+1], entry, a[i], _vd_detail, trend, bar_end,
                _trigger if _trigger != "flat" else "in_loop",
                sig, dist, st)
            all_positions(st).append(new_pos)
            st["position"] = all_positions(st)[0]
            record_entry(new_pos)
            st["entries_today"] += 1
            _label = {"tp_sl_hit": "next entry (hit TP/SL) ",
                      "next_entry_10m":
                      "next entry (floating>=10m per posisi) "}.get(_trigger, "")
            events.append(f"opened {_label}{sig} @ {entry:.2f} sl {new_pos['sl']:.2f} tp {new_pos['tp']:.2f} w75")
    if cs:
        st["last_bar"] = cs[-1][0]
    # --- final live-price check (between bars) ---
    # Stale/foreign feed must not adjudicate exits: MT5 SL/TP still
    # protects the real leg; paper waits for fresh Exness tick.
    _live_ok = SOURCE.startswith("Exness") and now_ts - MARKET_TS < 45
    for pos in list(all_positions(st)) if _live_ok else []:
        d = 1 if pos["side"] == "long" else -1
        # MT5 triggers long SL/TP on bid, short on ask; mid fired
        # paper closes half a spread early/late vs MT5.
        px = (bid if d > 0 else ask) or price
        # Layer legs first on their own SL/TP (same live tick, no
        # waiting for the base or the next bar).
        for leg in list(pos.get("layers") or []):
            if (px - leg["sl"]) * d <= 0:
                close_layer_leg(st, events, pos, leg, leg["sl"],
                                "SL", now_ts)
            elif (px - leg["tp"]) * d >= 0:
                close_layer_leg(st, events, pos, leg, leg["tp"],
                                "TP", now_ts)
        if (px - pos["sl"]) * d <= 0:
            close_position(st, events, pos["sl"], "SL", now_ts, pos)
        elif (px - pos["tp"]) * d >= 0:
            close_position(st, events, pos["tp"], "TP", now_ts, pos)
        elif now_ts - pos["opened"] >= pos.get("time_exit_sec", 60*60):
            close_position(st, events, px, "time", now_ts, pos)
        elif (pos.get("strategy") in ("ea-pintar-v2", "ea-pintar-v3")
              and now_ts - pos["opened"] >= 1800
              and d * (px - pos["entry"]) < 0):
            # Early invalidation v3: HTF-blend score flipped
            # against a losing position >=30m old beyond -0.35 (the old
            # -0.75 was practically unreachable) -> exit now, not ride
            # to full SL.
            _v2 = v2_signal(cs, m5, now_ts, htf)
            if _v2 and "score" in _v2 and d * _v2["score"] < -0.35:
                close_position(st, events, px, "invalidasi", now_ts, pos)
        if any(p is pos for p in all_positions(st)) and arm_profit_lock(pos, px, px,
                                              armed_ts=now_ts):
            events.append(f"profit lock armed, sl->{pos['sl']:.2f}")
    # --- OPEN ON START (aggressive demo, Junes 17 Dec 2026) ---
    # Whenever bot is START/enabled and flat with fresh data, open a
    # position immediately in the all-indicator vote direction.
    # Winrate-75 levels: gold SL 2xATR5, TP 1.5xATR5, profit lock.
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
    # Open EVERY due entry in this same cycle (22 Dec 2026 "kenapa
    # open posisinya cuma satu"): several TP/SL hits can queue
    # several replacements and several positions can earn their
    # 10m bypass together — opening only one per cycle shrank the
    # parallel count. Margin cap is cumulative: free margin must
    # cover every entry opened here, not just the first.
    _m_ok, _m_need, _m_free = margin_status(price)
    _margin_cap = (int(_m_free // _m_need)
                   if _m_ok and _m_need and _m_free is not None
                   else 999)
    _opened_now = 0
    _v2 = v2_signal(cs, m5, now_ts, htf) if EA_V2 else None
    _pay = payoff21_signal(cs, m5) if PAYOFF21 else None
    if EA_V2 and (not _v2 or "side" not in _v2):
        events.append(f"EA v2 sinyal tidak tersedia: "
                      f"{(_v2 or {}).get('error', 'data kurang')} — entry ditahan, tidak fallback voting lama")
    # v3: entry only when HTF blend and HTF sign agree — M5 timing
    # alone can no longer flip the direction against M30/H1/H4.
    _v2_stable = bool(_v2 and _v2.get("detail", {}).get("stable"))
    if EA_V2 and _v2 and "side" in _v2 and not _v2_stable and not all_positions(st):
        events.append("EA v3 HTF vs timing M5 belum searah — entry ditahan sebentar")
    _live_trend = trend_for_symbol(live_m5, live_cs[-1][0], live_cs[-1][4]) if live_cs else "flat"
    _sel_ok, _sel_why, _sel_pos60 = selective_entry_ok(
        live_cs, ind_dir, ind_score, _live_trend, st=st, now_ts=now_ts,
        atr5=atr5_of(live_m5, a_live[-1]) if a_live else None)
    st["_selective"] = {"ok": _sel_ok, "reason": _sel_why, "pos60": _sel_pos60,
                        "vote": ind_score, "trend": _live_trend, "dir": ind_dir}
    if SELECTIVE_ENTRY and not EA_V2 and not PAYOFF21 and not all_positions(st) and not _sel_ok:
        events.append(f"selective entry ditahan: {_sel_why}")
    _rev_ok, _rev_why, _rev_pat = reversal_candle_gate(live_cs, ind_dir)
    st["_reversal"] = {"ok": _rev_ok, "reason": _rev_why,
                       "pattern": _rev_pat, "dir": ind_dir}
    if not EA_V2 and not PAYOFF21 and not all_positions(st) and not _rev_ok:
        events.append(f"entry ditahan: {_rev_why}")
    entry_dir = (_pay["side"] if PAYOFF21 and _pay else
                 _v2["side"] if _v2 and "side" in _v2 and _v2_stable
                 else None if EA_V2 or PAYOFF21 else ind_dir)
    while (next_entry_due(st, now_ts) and _sel_ok and _rev_ok and _opened_now < _margin_cap
           and entry_dir in ("long", "short") and bot_enabled()
           and pair_enabled() and fresh and margin_ok(price)
           and a_live[-1] > 0 and SOURCE.startswith("Exness")
           and now_ts - MARKET_TS < 45):
        _opened_now += 1
        d = 1 if entry_dir == "long" else -1
        # Executable entry: long pays ask, short receives bid.
        entry = (ask if d > 0 else bid) or (price + d * SPREAD / 2)
        a5 = _pay["atr5"] if PAYOFF21 and _pay and _pay.get("atr5") else _v2["atr5"] if _v2 and "atr5" in _v2 else atr5_of(live_m5, a_live[-1])
        dist = (2.0 if PAYOFF21 else 3.5 if EA_V2 else W75_SL_ATR5) * a5
        _trigger = consume_next_entry(st, now_ts)
        new_pos = make_position(entry_dir, entry, a5,
                                _v2["detail"]["vote_score"] if _v2 and "detail" in _v2 else ind_score,
                                now_ts, v2=_v2 if EA_V2 else None, payoff=_pay if PAYOFF21 else None)
        # entry_id is the MT5 comment tag: two entries in the same
        # second/side collided and mirrored as one leg.
        _ids = {p.get("entry_id") for p in all_positions(st)}
        _base_id, _k = new_pos["entry_id"], 2
        while new_pos["entry_id"] in _ids:
            new_pos["entry_id"] = f"{_base_id}-{_k}"; _k += 1
        new_pos["entry_trigger"] = _trigger
        new_pos["market"] = entry_market(
            live_cs, entry, a_live[-1], ind_detail,
            trend_for_symbol(live_m5, live_cs[-1][0], live_cs[-1][4]) if live_cs else "flat",
            now_ts, _trigger if _trigger != "flat" else "open_on_start",
            entry_dir, dist, st)
        all_positions(st).append(new_pos)
        st["position"] = all_positions(st)[0]
        record_entry(new_pos)
        st["entries_today"] += 1
        signal = entry_dir
        _label = {"tp_sl_hit": "next entry (hit TP/SL) ",
                  "parallel_topup": "entry paralel (target min %d) " % MIN_PARALLEL_POSITIONS,
                  "next_entry_10m":
                  "next entry (floating>=10m per posisi) "}.get(_trigger, "")
        events.append(f"opened {_label}{entry_dir} @ {entry:.2f} sl {new_pos['sl']:.2f} tp {new_pos['tp']:.2f} "
                      + (f"payoff21 {_pay['regime']} lot {lot_setting():.2f}" if PAYOFF21 and _pay else
                         f"EA-v2 skor {_v2['score']:.2f} lot {lot_setting():.2f}" if EA_V2
                         else f"w75 vote {ind_score:+d}"))
    # Layering, SAME cycle: a profit lock armed in the live check
    # above (or a position reaching stuck>=10m, or a TP/SL hit that
    # just queued/opened its replacement) can layer in this very
    # process call — no next-cycle/next-bar delay. The adapter sync
    # that follows in the same daemon cycle mirrors the new leg.
    if all_positions(st) and bot_enabled() and pair_enabled() and fresh \
            and SOURCE.startswith("Exness"):
        _ev = maybe_add_layer(
            st, price, ind_dir, ind_score,
            trend_for_symbol(live_m5, live_cs[-1][0], live_cs[-1][4])
            if live_cs else "flat",
            now_ts,
            lambda lot: margin_status(price, lot)[0],
            entry_px=lambda side: (ask if side == "long" else bid),
            cs=live_cs)
        if _ev:
            events.append(_ev)
    # Always-open demo: no halt close/entry block. SL/TP/time-exit remain.
    floating = sum(leg_pnl(leg, price)
                   for pos in all_positions(st)
                   for leg in position_legs(pos))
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
        "trend": trend_for_symbol(live_m5, live_cs[-1][0], live_cs[-1][4]) if live_cs else "flat", "trend_tf": TREND_TF,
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
        "levels_atr5": ({"sl": 2.0, "tp": 4.0, "be_trig": 2.0, "lock": 0.35} if PAYOFF21 else
                        {"sl": 3.5, "tp": 4.5, "be_trig": 0.15, "lock": 0.1125}
                        if EA_V2 else
                        {"sl": W75_SL_ATR5, "tp": W75_TP_ATR5, "be_trig": W75_BE_TRIG_ATR5, "lock": W75_LOCK_ATR5}),
        "strategy": "payoff-21des" if PAYOFF21 else "ea-pintar-v3" if EA_V2 else "always-open-voting16",
        "selective": st.get("_selective"),
        "reversal_gate": st.get("_reversal"),
        "v2": ({"score": _pay["score"], "side": _pay["side"], "regime": _pay["regime"]}
               if PAYOFF21 and _pay else
               {"score": _v2["score"], "side": _v2["side"], **_v2["detail"]}
               if EA_V2 and _v2 and "score" in _v2 else None),
        "profit_goal": PROFIT_GOAL, "profit_cap_pct": PROFIT_CAP_PCT, "indicators": st.get("_indicators", {}), "source": SOURCE,
        "currency": "IDR", "fx_usdidr": FX,
        "risk_budget_idr": round(st["equity"]*RISK_PCT), "lot_setting": lot_setting(), "layers": sum(len(p.get("layers") or []) for p in all_positions(st)), "layer_max": LAYER_MAX, "positions_open": len(all_positions(st)), "min_parallel_positions": MIN_PARALLEL_POSITIONS, "next_entry_min_age_sec": NEXT_ENTRY_MIN_AGE_SEC, "bypass_10m_due": len(bypass_due_positions(st, now_ts)), "pending_next_entries": pending_next_entries(st), "next_entry_rule": ("Metode 21 Des payoff: 1 posisi selalu open saat flat, arah regime M15, SL 2xATR5 TP 2R BE+1R time-exit 10 jam; tanpa layer/paralel/bypass"
                            if PAYOFF21 else
                            "EA Pintar v3 HTF: 1 posisi, selalu open saat flat, arah 60% M30/H1/H4 + 40% timing M5; tanpa layer/paralel/bypass"
                            if EA_V2 else
                            f"ALWAYS-OPEN Junes 23 Des 21:14: emas lot 0,10, flat langsung open arah voting16 (tren {TREND_TF} ikut vote), tanpa gate selective/anti-chase/cooldown/stabil, hanya ditahan candle reversal di pucuk/dasar 15m; SL2/TP0,75 ATR5, lock+0,25 setelah 0,40, time-exit 10 jam"),
        "layer_rule": f"layer maks 1 leg lot 0,05 sesudah floating >=10 menit; jalur profit vote>=4 + tren {TREND_TF} searah, jalur stuck tetap layer; layer ditahan bila sinyal balik arah terkonfirmasi (vote >=8 melawan + tren {TREND_TF} melawan, atau candle reversal melawan posisi)",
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
      ("arah",(f"Arah metode 21 Des M15: {(_pay['side']).upper()} regime {_pay['regime']} slope {_pay['score']}" if PAYOFF21 and _pay else f"Arah EA Pintar v3 HTF: {(_v2['side']).upper()} skor {_v2['score']:.2f} (HTF {_v2['detail'].get('htf_score')} M30 {_v2['detail'].get('htf',{}).get('m30')} H1 {_v2['detail'].get('htf',{}).get('h1')} H4 {_v2['detail'].get('htf',{}).get('h4')}, timing M5 {_v2['detail'].get('timing_m5')}, searah {_v2['detail'].get('stable')})"
               if EA_V2 and _v2 and "score" in _v2 else
               f"Arah dianalisis dulu: {ind_dir.upper()} dari voting {ind.get('score',0):+d}/{ind.get('total',0)} indikator"),True),
      ("indikator",f"Always-open: voting {ind.get('score',0):+d}/{ind.get('total',0)}, tren {TREND_TF} {sn['trend']} ikut vote — tanpa gate selective/anti-chase/cooldown; hanya candle reversal di pucuk/dasar yang menahan entry",True),
      ("sltp",(f"Metode 21 Des payoff {SYMBOL} lot {lot_setting():.2f}: SL 2xATR5, TP 2R, BE-lock setelah +1R, time-exit 10 jam (payoff backtest BTC avg win 2,93x avg loss, wr 27%)" if PAYOFF21 else f"EA Pintar v3 HTF {SYMBOL} lot {lot_setting():.2f}: arah M30/H1/H4, SL 3,5×ATR5 + TP adaptif rezim + kunci +0,1125×ATR5 setelah gerak 0,15×ATR5 + trailing + invalidasi HTF berbalik -0,35 (≥30 mnt) + time-exit 120 mnt (risiko ekor: 1 SL penuh menghapus banyak win kecil)"
               if EA_V2 else
               f"Winrate-75 {SYMBOL}: SL {W75_SL_ATR5:g}×ATR5 + TP {W75_TP_ATR5:g}×ATR5 + kunci profit +{W75_LOCK_ATR5:g}×ATR5 setelah gerak {W75_BE_TRIG_ATR5:g}×ATR5 + time-exit 10 jam (risiko ekor: 1 SL penuh menghapus banyak win kecil)"),True),
      ("rsi",f"RSI {(r_live[-1] if r_live else 50):.1f} (candle berjalan MT5) ikut dianalisis — bukan penghalang entry",True),
      ("margin",(f"Margin cukup untuk lot {lot_setting():.2f}"
                  + (f" (butuh ±Rp{_m_need:,.0f}, free margin Rp{_m_free:,.0f})"
                     if _m_need is not None and _m_free is not None else "")
                  if _m_ok else
                  f"Margin TIDAK cukup untuk lot {lot_setting():.2f}"
                  + (f" — butuh ±Rp{_m_need:,.0f} > free margin Rp{_m_free:,.0f}; entry ditahan sampai margin bebas"
                     if _m_need is not None and _m_free is not None
                     else " — data margin basi/tidak tersedia; entry ditahan")),_m_ok),
      ("reversal",((sn.get("reversal_gate") or {}).get("reason")
                    or "Tidak ada candle reversal melawan arah"),
       bool(all_positions(st)) or (sn.get("reversal_gate") or {}).get("ok", True)),
      ("posisi",("%d posisi terbuka — tunggu tutup (SL/TP/lock/time-exit), lalu langsung open lagi"
                 % len(all_positions(st))) if all_positions(st) else "Flat — langsung open posisi arah voting",True),
      ("layer",f"Layer maks {LAYER_MAX} leg setengah lot sesudah floating >=10 menit — sekarang {sn['layers']} layer terbuka",True),
      ("kuota",f"Entry hari ini {st['entries_today']} — always-open, tanpa cooldown/kuota entry",True),
      ("tujuan","Tujuan: profit sebanyak-banyaknya — tanpa cap/halt 20–50%",True),
    ]
    sn["reasons"]=[{"k":k,"label":l,"ok":bool(o)} for k,l,o in reasons]
    sn["main_reason"]=(f"{len(all_positions(st))} posisi terbuka — entry baru hanya saat flat" if all_positions(st)
                       else next((l for k,l,o in reasons if not o),
                                 "Flat + START — always-open, posisi dibuka arah voting"))
    st.pop("_indicators", None); st.pop("_selective", None); st.pop("_reversal", None)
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
        if not all_positions(st) and st.get("currency") != "IDR":
            st["archived_trades"] = st.get("trades", [])
            st["trades"] = []; st["entries_today"] = 0
            st["equity"] = st["start_equity"] = st["day_start_equity"] = bal
            st["currency"] = "IDR"; st["rebased_at"] = now.isoformat()
        elif not all_positions(st) and abs(bal - st["start_equity"]) > 0.01 and not st["trades"]:
            st["equity"] = st["start_equity"] = st["day_start_equity"] = bal
        elif not all_positions(st) and not ex.get("positions_detail"):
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
    cs = m5 = None; price = None; forming = forming_m5 = None; bid = ask = None; htf = None
    try:
        mk = json.load(open(MARKET))
        if time.time() - mk["ts"] < 180 and mk["candles_1m"]:
            now_s = time.time()
            all1 = [tuple(c) for c in mk["candles_1m"]]
            all5 = [tuple(c) for c in mk["candles_5m"]]
            htf = {k: [tuple(c) for c in mk.get(f"candles_{k}", [])]
                   for k in ("30m", "1h", "4h")}
            htf = {"m30": htf["30m"], "h1": htf["1h"], "h4": htf["4h"]}
            cs = [c for c in all1 if c[0] + 60 <= now_s]
            forming = all1[-1] if all1 and all1[-1][0] + 60 > now_s else None
            m5 = [c for c in all5 if c[0] + 300 <= now_s]
            forming_m5 = all5[-1] if all5 and all5[-1][0] + 300 > now_s else None
            price = float(mk["price"]); bid = mk.get("bid"); ask = mk.get("ask")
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
                               bid=bid, ask=ask, htf=htf)
    tmp=STATE+".tmp"
    with open(tmp,"w") as f: json.dump(st,f)
    os.replace(tmp,STATE)
    print(json.dumps({"symbol": SYMBOL, "price": price, "source": SOURCE,
                      "equity_idr": round(st["equity"]),
                      "floating_idr": round(floating),
                      "position": st["position"]["side"] if st["position"] else None,
                      "positions_open": len(all_positions(st)),
                      "trades": len(st["trades"]), "events": events,
                      "trend": st["snapshot"]["trend"], "rsi": st["snapshot"]["rsi"]}))

if __name__ == "__main__":
    main()
