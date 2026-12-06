"""Candele M5 dei perpetual USDT dal feed pubblico di Bybit (lo stesso usato nel backtest), con cache in memoria."""

import json
import threading
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import numpy as np

import params as P
from strategia import H2, M5

BASE = "https://api.bybit.com"
_cache = {}
_lock = threading.Lock()


class DatiError(Exception):
    pass


def get(path, params):
    ultimo = None
    for tentativo in range(4):
        try:
            req = Request(BASE + path + "?" + urlencode(params),
                          headers={"Accept": "application/json", "User-Agent": "l2s2-bot"})
            with urlopen(req, timeout=15) as r:
                data = json.load(r)
            if data.get("retCode") == 0:
                return data["result"]
            ultimo = data.get("retMsg")
        except (OSError, ValueError) as e:
            ultimo = type(e).__name__
        time.sleep(1.5 * (tentativo + 1))
    raise DatiError(f"dati Bybit non disponibili ({ultimo})")


def _scarica(simbolo, da, a):
    """Barre M5 con apertura in [da, a)."""
    righe = {}
    for s in range(da, a, 1000 * M5):
        e = min(s + 1000 * M5, a) - 1
        r = get("/v5/market/kline", {"category": "linear", "symbol": simbolo, "interval": "5",
                                     "start": s, "end": e, "limit": 1000})
        for k in r["list"]:
            t = int(k[0])
            if da <= t < a:
                righe[t] = [float(x) for x in k[1:5]]
    return np.array([[t] + righe[t] + [1.0] for t in sorted(righe)], dtype=float).reshape(-1, 6)


def candele(simbolo, chiusura_ms):
    """M5 chiuse prima di chiusura_ms (multiplo di 2 ore), con almeno STORIA_H2 blocchi H2 di storia."""
    inizio = chiusura_ms - P.STORIA_H2 * H2
    with _lock:
        c = _cache.get(simbolo)
    if c is None or len(c) == 0 or c[0, 0] > inizio:
        c = _scarica(simbolo, inizio, chiusura_ms)
    else:
        ultimo = int(c[-1, 0])
        # riscarico l'ultima ora: una barra letta mentre era ancora aperta viene sostituita
        da = max(ultimo - 12 * M5, int(c[0, 0]))
        nuove = _scarica(simbolo, da, chiusura_ms)
        c = np.concatenate([c[c[:, 0] < da], nuove])
    c = c[c[:, 0] >= inizio]
    with _lock:
        _cache[simbolo] = c
    return c[c[:, 0] < chiusura_ms]
