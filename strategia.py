"""Motore della strategia BTC LONG L2 + SHORT S2 (specifica v1.0 del 22/11/2026). Solo numpy.

Pipeline:  m5 -> aggrega_h2() -> indicatori() -> segnali() -> simula() -> metriche()
Le stesse funzioni serviranno al bot live, così backtest e live calcolano i segnali nello stesso modo.
"""

from dataclasses import dataclass, replace

import numpy as np

M5 = 300_000
H2 = 7_200_000
ORA = 3_600_000


@dataclass(frozen=True)
class Parametri:
    ema: int = 20
    atr: int = 14
    k: float = 2.5
    hv_lookback: int = 120
    hv_factor: float = 1.10
    sl_long: float = 1.25
    sl_short: float = 1.50
    ore_long: int = 12
    ore_short: int = 16
    rischio_long: float = 0.005
    rischio_short: float = 0.005
    cap_nozionale: float = 1.0
    long_attivo: bool = True
    short_attivo: bool = True
    storia_short: int = 30      # barre H2 senza buchi richieste per lo SHORT (EMA/ATR affidabili)
    warmup: int = 200           # barre H2 con dati prima del primo segnale


CONGELATI = Parametri()


# ---------------------------------------------------------------- H2 UTC
def aggrega_h2(m5):
    """Griglia H2 completa dal primo all'ultimo blocco. Ritorna dict con t_open (ms), O,H,L,C (nan se vuota), n (barre M5)."""
    t = m5[:, 0].astype(np.int64)
    k = t // H2
    chiavi, ini, cnt = np.unique(k, return_index=True, return_counts=True)
    fin = ini + cnt - 1
    g0, g1 = chiavi[0], chiavi[-1]
    N = int(g1 - g0 + 1)
    pos = (chiavi - g0).astype(np.int64)
    out = {f: np.full(N, np.nan) for f in "OHLC"}
    out["O"][pos] = m5[ini, 1]
    out["H"][pos] = np.maximum.reduceat(m5[:, 2], ini)
    out["L"][pos] = np.minimum.reduceat(m5[:, 3], ini)
    out["C"][pos] = m5[fin, 4]
    n = np.zeros(N, dtype=np.int64)
    n[pos] = cnt
    out["n"] = n
    out["t"] = (np.arange(N, dtype=np.int64) + g0) * H2
    return out


# ---------------------------------------------------------------- indicatori
def ema(x, n):
    a = 2.0 / (n + 1)
    y = np.empty_like(x)
    y[0] = x[0]
    for i in range(1, len(x)):
        y[i] = a * x[i] + (1 - a) * y[i - 1]
    return y


def atr_wilder(Hh, Ll, Cc, n):
    tr = np.full(len(Cc), np.nan)
    pc = Cc[:-1]
    tr[1:] = np.maximum(Hh[1:] - Ll[1:], np.maximum(np.abs(Hh[1:] - pc), np.abs(Ll[1:] - pc)))
    a = np.full(len(Cc), np.nan)
    if len(Cc) <= n:
        return a
    a[n] = tr[1:n + 1].mean()
    for i in range(n + 1, len(Cc)):
        a[i] = ((n - 1) * a[i - 1] + tr[i]) / n
    return a


def mediana_mobile(x, n):
    out = np.full(len(x), np.nan)
    if len(x) >= n:
        w = np.lib.stride_tricks.sliding_window_view(x, n)
        out[n - 1:] = np.median(w, axis=1)
    return out


def indicatori(h, P=CONGELATI):
    """EMA/ATR calcolati sulle sole H2 con dati (come farebbe una piattaforma che salta le barre mancanti),
    poi riportati sulla griglia. La mediana rv usa le ultime hv_lookback H2 della griglia, che devono essere tutte complete."""
    N = len(h["C"])
    pres = h["n"] > 0
    idx = np.flatnonzero(pres)
    e = np.full(N, np.nan); a = np.full(N, np.nan)
    e[idx] = ema(h["C"][idx], P.ema)
    a[idx] = atr_wilder(h["H"][idx], h["L"][idx], h["C"][idx], P.atr)
    ordine = np.full(N, -1); ordine[idx] = np.arange(len(idx))
    rv = a / h["C"]
    valida = h["n"] == 24
    rv_ok = np.where(valida & np.isfinite(rv), rv, np.nan)
    med = mediana_mobile(rv_ok, P.hv_lookback)          # nan se nella finestra c'è una H2 incompleta/mancante
    # finestre senza buchi per lo SHORT
    cs = np.concatenate([[0], np.cumsum(~pres)])
    w = P.storia_short
    buchi = np.full(N, 1)
    buchi[w - 1:] = cs[w:] - cs[:-w]
    return {"ema": e, "atr": a, "rv": rv, "med": med, "valida": valida,
            "storia_ok_short": buchi == 0, "warm": ordine >= P.warmup}


def segnali(h, ind, P=CONGELATI):
    """Ritorna direzione per ogni H2 della griglia: +1 LONG, -1 SHORT, 0 nulla. Disuguaglianze strette."""
    O, C = h["O"], h["C"]
    e, a, rv, med = ind["ema"], ind["atr"], ind["rv"], ind["med"]
    ok = ind["valida"] & ind["warm"] & np.isfinite(a) & np.isfinite(e)
    with np.errstate(invalid="ignore"):
        long_ok = ok & np.isfinite(med) & (C > e + P.k * a) & (rv > P.hv_factor * med)
        prev_valida = np.concatenate([[False], ind["valida"][:-1]])
        O1 = np.concatenate([[np.nan], O[:-1]]); C1 = np.concatenate([[np.nan], C[:-1]])
        short_ok = (ok & prev_valida & ind["storia_ok_short"] & (C < e - P.k * a) & (C < O) & (C1 > O1))
    d = np.zeros(len(C), dtype=np.int8)
    if P.short_attivo:
        d[short_ok] = -1
    if P.long_attivo:
        d[long_ok] = 1      # priorità LONG come nello pseudocodice (in pratica mai insieme)
    return d


# ---------------------------------------------------------------- simulazione
@dataclass
class Costi:
    per_lato: float = 0.00075     # taker 0,055% + slippage 0,02%
    funding: bool = True


def simula(m5, h, ind, d, P=CONGELATI, costi=Costi(), funding=None, capitale=10_000.0, curva=False):
    """Motore a eventi su M5. Ritorna lista di trade (dict) e, se curva=True, l'equity MTM ai close M5."""
    t = m5[:, 0].astype(np.int64)
    o, hi, lo, c = m5[:, 1], m5[:, 2], m5[:, 3], m5[:, 4]
    nT = len(t)
    ft = funding[:, 0].astype(np.int64) if funding is not None else np.zeros(0, np.int64)
    fr = funding[:, 1] if funding is not None else np.zeros(0)
    E = capitale
    libero_da = np.iinfo(np.int64).min
    trades, punti_t, punti_e = [], [], []
    saltati = {"m5_mancante": 0, "occupato": 0, "fine_dati": 0, "stop_invalido": 0}
    for i in np.flatnonzero(d):
        dr = int(d[i])
        ts = int(h["t"][i] + H2)                      # chiusura H2 = istante del segnale
        if ts < libero_da:
            saltati["occupato"] += 1
            continue
        j = int(np.searchsorted(t, ts))
        if j >= nT or t[j] != ts:
            saltati["m5_mancante"] += 1
            continue
        entry = o[j]
        atr = ind["atr"][i]
        mult = P.sl_long if dr > 0 else P.sl_short
        sl = entry - dr * mult * atr
        dist = abs(entry - sl)
        if not dist > 0:
            saltati["stop_invalido"] += 1
            continue
        ore = P.ore_long if dr > 0 else P.ore_short
        tend = ts + ore * ORA
        jend = int(np.searchsorted(t, tend))
        if dr > 0:
            colpito = np.flatnonzero(lo[j:jend] <= sl)
        else:
            colpito = np.flatnonzero(hi[j:jend] >= sl)
        if len(colpito):
            kx = j + int(colpito[0])
            uscita = min(o[kx], sl) if dr > 0 else max(o[kx], sl)
            t_usc = int(t[kx]); motivo = "stop"
            libero_da = t_usc + 1                     # nessun rientro sulla stessa barra
            fine_mtm = kx - 1
        else:
            if jend >= nT:
                saltati["fine_dati"] += 1
                break
            kx = jend
            uscita = o[jend]; t_usc = int(t[jend]); motivo = "tempo"
            libero_da = t_usc                          # l'uscita a tempo si processa prima del nuovo segnale
            fine_mtm = jend - 1
        rischio = P.rischio_long if dr > 0 else P.rischio_short
        qty = min(rischio * E / dist, P.cap_nozionale * E / entry)
        lordo = dr * qty * (uscita - entry)
        comm = costi.per_lato * qty * (entry + uscita)
        fund = 0.0
        if costi.funding and len(ft):
            a0 = np.searchsorted(ft, ts, side="right")
            a1 = np.searchsorted(ft, t_usc, side="right" if motivo == "stop" else "left")
            for q in range(a0, a1):
                jj = min(int(np.searchsorted(t, ft[q])), nT - 1)
                fund += dr * qty * o[jj] * fr[q]       # long paga se tasso > 0
        netto = lordo - comm - fund
        R = netto / (qty * dist)
        if curva:
            seg = c[j:fine_mtm + 1] if fine_mtm >= j else c[j:j]
            punti_t.append(t[j:j + len(seg)] + M5)
            punti_e.append(E + dr * qty * (seg - entry) - costi.per_lato * qty * entry)
        trades.append({"i": int(i), "dir": dr, "t_in": ts, "t_out": t_usc, "entry": entry, "uscita": uscita,
                       "sl": sl, "atr": atr, "qty": qty, "E_in": E, "lordo": lordo, "comm": comm, "fund": fund,
                       "netto": netto, "R": R, "R_lordo": lordo / (qty * dist), "motivo": motivo,
                       "cap": qty * entry >= P.cap_nozionale * E * (1 - 1e-12)})
        E += netto
        if curva:
            punti_t.append(np.array([t_usc])); punti_e.append(np.array([E]))
    out = {"trades": trades, "saltati": saltati, "E_fin": E, "capitale": capitale}
    if curva:
        out["curva_t"] = np.concatenate(punti_t) if punti_t else np.zeros(0)
        out["curva_e"] = np.concatenate(punti_e) if punti_e else np.zeros(0)
    return out


def esegui(m5, P=CONGELATI, costi=Costi(), funding=None, h=None, curva=False):
    h = aggrega_h2(m5) if h is None else h
    ind = indicatori(h, P)
    d = segnali(h, ind, P)
    return simula(m5, h, ind, d, P, costi, funding, curva=curva)


# ---------------------------------------------------------------- metriche
def max_dd(e, e0):
    e = np.concatenate([[e0], e])
    picco = np.maximum.accumulate(e)
    return float(np.min(e / picco - 1)) if len(e) else 0.0


def metriche(trades, capitale=10_000.0, curva_e=None, anni=None):
    if not trades:
        return {"n": 0}
    R = np.array([x["R"] for x in trades])
    rend = np.array([x["netto"] / x["E_in"] for x in trades])
    pos, neg = R[R > 0].sum(), -R[R < 0].sum()
    n = len(R)
    tot = float(np.prod(1 + rend) - 1)
    m = {"n": n, "vinc": float((R > 0).mean()), "R_medio": float(R.mean()),
         "t": float(R.mean() / (R.std(ddof=1) / np.sqrt(n))) if n > 1 else np.nan,
         "PF": float(pos / neg) if neg > 0 else np.inf, "rend": tot,
         "R_lordo": float(np.mean([x["R_lordo"] for x in trades]))}
    if anni:
        m["CAGR"] = (1 + tot) ** (1 / anni) - 1
    if curva_e is not None:
        m["DD"] = max_dd(curva_e, capitale)
    else:   # DD sul capitale realizzato trade per trade
        m["DD"] = max_dd(capitale * np.cumprod(1 + rend), capitale)
    return m


def bootstrap_ic(R, n_rip=10_000, seme=1):
    rng = np.random.default_rng(seme)
    R = np.asarray(R)
    medie = R[rng.integers(0, len(R), (n_rip, len(R)))].mean(axis=1)
    return float(np.percentile(medie, 2.5)), float(np.percentile(medie, 97.5))
