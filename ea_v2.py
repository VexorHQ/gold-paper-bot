#!/usr/bin/env python3
"""EA Pintar v2 brain (live demo, XAUUSDm, Mode A always-open).

Equal consensus of 7 experts (16-indicator vote as ONE expert, EMA9/21,
Mode-A structure/regime/anti-chase, trend, momentum, ensemble, anti-chase)
blended 75/25 with frozen ridge meta-model (ea_v2_model.json, 40m horizon,
trained on 100k M1 bars through 18 Dec 2026). Applied live demo lot 0.05
on Junes ACC 22 Dec 2026 17:30 WIB ("Oke terapkan v2"), after regime +
synthetic stress tests: v2 beat old EA in 17/17 real-data conditions but
absolute edge unproven (realistic intrabar PF ~1.04, optimistic 1.42).
Exit levels live in bot.py v2_levels(): SL 3.5xATR5, TP 3.5xATR5 scaled
by regime, trig 0.15 -> lock +0.1125xATR5, trailing 0.55->0.25xATR5,
time-exit 120m. Score uses completed bars only. vote_fn injected to
avoid circular import.

v2.1 (Junes 22 Dec 2026 19:41 WIB "Coba perbaiki" — short-horizon
signal flipped against the open BUY before TP, score +0.165 at entry
to -0.561 while invalidation threshold -0.75 never fired):
- Multi-horizon score: weighted lags 0/5/10/20 bars (0.4/0.3/0.2/0.1)
  instead of the last bar only. Backtest 100k M1 bars: sign flips
  4.81% -> 3.34% of bars; expectancy unchanged (0.232 vs 0.235 pt).
- Entry only when the smoothed sign is stable for 3 completed bars
  (brief confirmation, still always-open once stable).
- Early invalidation threshold 0.75 -> 0.50 and age 10m -> 5m: 0.75
  was practically unreachable (|score| p99 = 0.73 in backtest), so a
  flipped losing position rode to full SL. Lot/SL/TP/lock unchanged.

v2.2 (Junes 22 Dec 2026 19:59 WIB "Coba perketat lagi tp nya"):
TP base 4.5 -> 3.5xATR5 (effective 2.625-5.425xATR5 by regime, was
3.375-6.975). Sweep on 100k M1 bars, v2.1 score, 5 folds, cost
0.3pt: TPM 4.5 exp +0.208pt PF1.320 TP-hit 8/8,520; TPM 3.5 exp
+0.210pt PF1.324 TP-hit 28/8,531; TPM <=3.0 expectancy falls
(3.0: +0.199, 2.5: +0.184, 2.0: +0.174, 1.5: +0.172) because the
trailing lock, not TP, is the real exit and a nearer TP only caps
the rare runner. Cost 0.5pt also favours 3.5 (exp +0.010 vs +0.008).
Lot/SL/lock/trailing/invalidation unchanged; open position keeps
its entry levels, new entries use the tighter TP.
"""
import bisect, json, math, os

BASE = os.path.dirname(os.path.abspath(__file__))
MODEL = os.path.join(BASE, 'ea_v2_model.json')
SLM, TPM, TRIG, LOCK, HOLD_MIN, INV_BARS, INV_THR = 3.5, 3.5, 0.15, 0.1125, 120, 5, 0.50
SMOOTH_LAGS = (0, 5, 10, 20)
SMOOTH_WEIGHTS = (0.4, 0.3, 0.2, 0.1)
PERSIST_BARS = 3


def load_model():
    with open(MODEL) as f:
        return json.load(f)


def sgn(x):
    return 1 if x > 0 else -1 if x < 0 else 0


def ema(vals, p):
    k = 2 / (p + 1); out = []; e = vals[0]
    for v in vals:
        e = v * k + e * (1 - k) if out else v
        out.append(e)
    return out


def roll_mean(vals, w):
    out = []; s = 0.0
    for i, v in enumerate(vals):
        s += v
        if i >= w:
            s -= vals[i - w]
        out.append(s / min(i + 1, w))
    return out


def roll_std(vals, w):
    m = roll_mean(vals, w); m2 = roll_mean([v * v for v in vals], w)
    return [math.sqrt(max(b - a * a, 1e-12)) for a, b in zip(m, m2)]


def atr5_series(m5):
    out = []; a = None; pc = None
    for c in m5:
        tr = c[2] - c[3] if pc is None else max(c[2] - c[3], abs(c[2] - pc), abs(c[3] - pc))
        a = tr if a is None else (a * 13 + tr) / 14
        out.append(a); pc = c[4]
    return [out[max(0, i - 1)] for i in range(len(out))]  # lagged one M5 bar


def rsi_series(closes, p=14):
    out = [50.0] * len(closes); ag = al = 0.0
    for i in range(1, len(closes)):
        d = closes[i] - closes[i - 1]
        g, lo = max(d, 0), max(-d, 0)
        if i == 1:
            ag, al = g, lo
        else:
            ag = (ag * (p - 1) + g) / p; al = (al * (p - 1) + lo) / p
        out[i] = 100 - 100 / (1 + ag / max(al, 1e-9))
    return out


def adx_series(candles, p=14):
    def wilder(vals):
        out = []; s = vals[0]
        for v in vals:
            s = v if not out else (s * (p - 1) + v) / p
            out.append(s)
        return out
    pdm, mdm, trs = [], [], []
    for i, c in enumerate(candles):
        if i == 0:
            pdm.append(0); mdm.append(0); trs.append(c[2] - c[3]); continue
        up = c[2] - candles[i - 1][2]; dn = candles[i - 1][3] - c[3]
        pdm.append(up if up > dn and up > 0 else 0)
        mdm.append(dn if dn > up and dn > 0 else 0)
        pc = candles[i - 1][4]
        trs.append(max(c[2] - c[3], abs(c[2] - pc), abs(c[3] - pc)))
    sp, sm, st = wilder(pdm), wilder(mdm), wilder(trs)
    dx = []
    for a, b, t in zip(sp, sm, st):
        pdi = 100 * a / max(t, 1e-9); mdi = 100 * b / max(t, 1e-9)
        dx.append(100 * abs(pdi - mdi) / max(pdi + mdi, 1e-9))
    return wilder(dx)


class Brain:
    def __init__(self, candles, m5, model, vote_fn):
        self.cs = candles; self.m5 = m5; self.model = model
        self.vote_fn = vote_fn
        self.o = [c[1] for c in candles]; self.h = [c[2] for c in candles]
        self.l = [c[3] for c in candles]; self.c = [c[4] for c in candles]
        self.e5, self.e9, self.e21 = ema(self.c, 5), ema(self.c, 9), ema(self.c, 21)
        self.e50, self.e200, self.e750 = ema(self.c, 50), ema(self.c, 200), ema(self.c, 750)
        self.rsi = rsi_series(self.c); self.adx = adx_series(candles)
        a5 = atr5_series(m5); self.m5ts = [c[0] for c in m5]; self.a5 = a5
        self.atr = [self.atr_at(c[0]) for c in candles]
        am, asd = roll_mean(self.atr, 1000), roll_std(self.atr, 1000)
        self.atr_z = [(a - m) / max(s, .01) for a, m, s in zip(self.atr, am, asd)]
        self._vote_cache = {}

    def atr_at(self, ts):
        i = bisect.bisect_right(self.m5ts, ts - 300) - 1
        return max(self.a5[max(0, i)], 0.1)

    def pos(self, i, w):
        hi = max(self.h[max(0, i - w):i]) if i else self.h[0]
        lo = min(self.l[max(0, i - w):i]) if i else self.l[0]
        return (self.c[i] - lo) / max(hi - lo, 1e-9)

    def vote_sign(self, i):
        if i not in self._vote_cache:
            direction, score, _ = self.vote_fn(
                [tuple(c) for c in self.cs[:i + 1]],
                [tuple(c) for c in self.m5])
            self._vote_cache[i] = (1 if direction == 'long' else -1, score)
        return self._vote_cache[i]

    def score(self, i):
        """Causal score at completed bar i. Returns (score, detail)."""
        A = max(self.atr[i], 0.1); c = self.c
        ret = lambda w: (c[i] - c[i - w]) / A if i >= w else 0.0
        r5, r15, r60 = ret(5), ret(15), ret(60)
        slope50 = (self.e50[i] - self.e50[i - 30]) / A if i >= 30 else 0.0
        slope200 = (self.e200[i] - self.e200[i - 120]) / A if i >= 120 else 0.0
        p20, p60, p240 = self.pos(i, 20), self.pos(i, 60), self.pos(i, 240)
        def z(w):
            seg = c[max(0, i - w + 1):i + 1]
            m = sum(seg) / len(seg)
            sd = math.sqrt(sum((v - m) ** 2 for v in seg) / len(seg))
            return (c[i] - m) / max(sd, 0.1)
        z60, z240 = z(60), z(240)
        mode_a = (1.2 * sgn(self.e21[i] - self.e50[i]) + sgn(self.e50[i] - self.e200[i])
                  + 0.8 * math.tanh(slope50) + 0.7 * math.tanh(r15 / 1.5))
        if p60 > 0.85:
            mode_a -= 1.6 * (p60 - 0.85) / 0.15
        elif p60 < 0.15:
            mode_a += 1.6 * (0.15 - p60) / 0.15
        else:
            mode_a += 0.4 * (p60 - 0.5) * 2
        trend = (math.tanh((self.e9[i] - self.e21[i]) / A)
                 + 1.2 * math.tanh((self.e21[i] - self.e50[i]) / A)
                 + math.tanh((self.e50[i] - self.e200[i]) / A)
                 + 0.7 * math.tanh(slope50) + 0.5 * math.tanh(slope200))
        momentum = 0.8 * math.tanh(r5 / 1.2) + 0.8 * math.tanh(r15 / 2) + 0.5 * math.tanh(r60 / 4)
        meanrev = (-1.1 * math.tanh(z60 / 1.5) - 0.7 * math.tanh(z240 / 2)
                   - 2.4 * (p60 - 0.5) - 0.5 * math.tanh((self.rsi[i] - 50) / 18))
        pullback = trend - 0.45 * math.tanh(z60 / 2)
        pullback += (-1.3 * max(p60 - 0.65, 0) / 0.35 if trend > 0
                     else 1.3 * max(0.35 - p60, 0) / 0.35)
        regime = min(max((self.adx[i] - 18) / 18, 0), 1)
        contextual = (0.25 + 0.75 * regime) * trend + (1 - regime) * meanrev + 0.35 * momentum
        ensemble = 0.45 * trend + 0.25 * mode_a + 0.2 * momentum + 0.25 * pullback + 0.15 * contextual
        anti = ensemble
        if p60 > 0.85:
            anti -= 2.2 * (p60 - 0.85) / 0.15
        elif p60 < 0.15:
            anti += 2.2 * (0.15 - p60) / 0.15
        vote, vote_score = self.vote_sign(i)
        experts = {
            'vote16': float(vote),
            'ema9_21': float(sgn(self.e9[i] - self.e21[i])),
            'modeA': math.tanh(mode_a / 2),
            'trend': math.tanh(trend / 2),
            'momentum': math.tanh(momentum / 2),
            'ensemble': math.tanh(ensemble / 2),
            'anti_chase': math.tanh(anti / 2),
        }
        consensus = sum(experts.values()) / len(experts)
        feats = [
            math.tanh((self.e9[i] - self.e21[i]) / A), math.tanh((self.e21[i] - self.e50[i]) / A),
            math.tanh((self.e50[i] - self.e200[i]) / A), math.tanh((self.e200[i] - self.e750[i]) / A),
            math.tanh(slope50), math.tanh(slope200), math.tanh(r5 / 1.5),
            math.tanh(r15 / 2.5), math.tanh(r60 / 5), p20 - .5, p60 - .5, p240 - .5,
            math.tanh(z60 / 2), math.tanh(z240 / 2), (self.rsi[i] - 50) / 50,
            min(max((self.adx[i] - 25) / 25, -1), 1), math.tanh(self.atr_z[i] / 2),
            math.tanh((self.c[i] - self.o[i]) / A), math.tanh(((self.h[i] - self.l[i]) / A - 1) / 2),
            math.tanh((c[i] - self.e50[i]) / A / 2), math.tanh((c[i] - self.e200[i]) / A / 3),
        ]
        m = self.model
        ridge = m['ym'] + sum(w * (f - mu) / sd for w, f, mu, sd in zip(m['w'], feats, m['mu'], m['sd']))
        score = 0.75 * consensus + 0.25 * math.tanh(ridge * 3)
        detail = {'experts': {k: round(v, 3) for k, v in experts.items()},
                  'vote_score': vote_score, 'consensus': round(consensus, 3),
                  'ridge': round(ridge, 4), 'regime': round(regime, 3),
                  'adx': round(self.adx[i], 1), 'pos60': round(p60, 3),
                  'atr5': round(A, 3)}
        return score, detail



    def score_smooth(self, i):
        """v2.1 multi-horizon score at completed bar i.

        Weighted lags 0/5/10/20 bars so one short-horizon bar cannot
        flip the direction alone. Returns (score, detail); detail adds
        raw_score (last bar), lag_scores, and stable = smoothed sign
        identical for the last PERSIST_BARS completed bars."""
        raw, detail = self.score(i)
        lags = {}
        smoothed = 0.0
        for lag, w in zip(SMOOTH_LAGS, SMOOTH_WEIGHTS):
            s = raw if lag == 0 else self.score(max(i - lag, 0))[0]
            lags[str(lag)] = round(s, 4)
            smoothed += w * s
        # Stability of the smoothed sign over recent completed bars.
        signs = []
        for k in range(PERSIST_BARS):
            j = i - k
            if j < 0:
                break
            s = sum(w * self.score(max(j - lag, 0))[0]
                    for lag, w in zip(SMOOTH_LAGS, SMOOTH_WEIGHTS))
            signs.append(sgn(s))
        detail = dict(detail)
        detail['raw_score'] = round(raw, 4)
        detail['lag_scores'] = lags
        detail['stable'] = bool(signs) and len(set(signs)) == 1 and signs[0] != 0
        detail['version'] = 'v2.2'
        return smoothed, detail
