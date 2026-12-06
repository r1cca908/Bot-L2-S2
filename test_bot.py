"""Prove del ciclo del bot con un Bybit finto in memoria: nessun ordine reale, database temporaneo.  python test_bot.py"""

import tempfile
from decimal import Decimal
from pathlib import Path

import app

app.DB = Path(tempfile.mkdtemp()) / "test.sqlite3"

import motore as M  # noqa: E402
import params as P  # noqa: E402
from bybit_demo import DemoAPIError  # noqa: E402
from strategia import H2, ORA  # noqa: E402

ok = 0


def check(nome, cond):
    global ok
    print(("OK   " if cond else "FAIL ") + nome)
    assert cond, nome
    ok += 1


class FintoBybit:
    def __init__(self, prezzi, saldo="10000"):
        self.px = {s: Decimal(v) for s, v in prezzi.items()}
        self.saldo = saldo
        self.pos = {}           # simbolo -> dict
        self.ordini = []
        self.chiusure = []
        self.rifiuta_stop = False

    def request(self, method, path, params, private=True, include_meta=False):
        s = params.get("symbol")
        if path == "/v5/position/list":
            rows = [dict(r) for k, r in self.pos.items() if s in (None, k)]
            return {"list": rows, "nextPageCursor": ""}
        if path == "/v5/market/instruments-info":
            return {"list": [{"status": "Trading", "lotSizeFilter": {"qtyStep": "0.001", "minOrderQty": "0.001",
                                                                    "maxOrderQty": "1000", "minNotionalValue": "5"},
                              "priceFilter": {"tickSize": "0.1"}}]}
        if path == "/v5/market/tickers":
            return {"list": [{"lastPrice": str(self.px[s])}]}
        if path == "/v5/account/wallet-balance":
            return {"list": [{"totalEquity": self.saldo, "totalAvailableBalance": self.saldo,
                              "coin": [{"coin": "USDT", "walletBalance": self.saldo, "equity": self.saldo}]}]}
        if path == "/v5/position/set-leverage":
            return {}
        if path == "/v5/order/create":
            q = Decimal(params["qty"]); px = self.px[s]
            o = {**params, "orderStatus": "Filled", "avgPrice": str(px), "cumExecQty": str(q), "orderId": f"o{len(self.ordini)}"}
            self.ordini.append(o)
            if params.get("reduceOnly"):
                p = self.pos.pop(s)
                dr = 1 if p["side"] == "Buy" else -1
                pnl = dr * q * (px - Decimal(p["avgPrice"]))
                self.chiusure.append({"symbol": s, "orderId": o["orderId"], "closedPnl": str(pnl), "closedSize": str(q),
                                      "avgExitPrice": str(px), "updatedTime": str(app.now_ms())})
            else:
                self.pos[s] = {"symbol": s, "size": str(q), "side": params["side"], "avgPrice": str(px), "positionIdx": 0,
                               "stopLoss": "", "createdTime": "1"}
            return {"orderId": o["orderId"]}
        if path in ("/v5/order/realtime", "/v5/order/history"):
            if path == "/v5/order/realtime":
                return {"list": []}
            return {"list": [o for o in self.ordini if o["orderLinkId"] == params.get("orderLinkId")]}
        if path == "/v5/position/trading-stop":
            if self.rifiuta_stop:
                raise DemoAPIError(10001, "stop non valido")
            self.pos[s]["stopLoss"] = params["stopLoss"]
            return {}
        if path == "/v5/position/closed-pnl":
            return {"list": [c for c in self.chiusure if c["symbol"] == s]}
        raise AssertionError(f"endpoint non previsto {path}")

    def stop_scatta(self, s, px):
        p = self.pos.pop(s)
        dr = 1 if p["side"] == "Buy" else -1
        q = Decimal(p["size"])
        self.chiusure.append({"symbol": s, "orderId": "stop", "closedPnl": str(dr * q * (Decimal(px) - Decimal(p["avgPrice"]))),
                              "closedSize": str(q), "avgExitPrice": str(px), "updatedTime": str(app.now_ms())})


SEGNALI = {}


def finta_valuta(simbolo, chiusura):
    return SEGNALI.get(simbolo, {"valida": True, "segnale": 0, "atr": 100.0})


M.valuta = finta_valuta
P.SIMBOLI = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
P.MAX_POSIZIONI = 2
app.set_strategy_enabled(True)
T = 1_763_776_800_000 // H2 * H2           # una chiusura H2
cl = FintoBybit({"BTCUSDT": "50000", "ETHUSDT": "3000", "SOLUSDT": "150"})

# 1. LONG su BTC: rischio 0,5% di 10.000 = 50 USDT, stop 1,25 ATR = 125 → 0,4 BTC (nozionale 20.000 > cap 10.000 → 0,2)
SEGNALI["BTCUSDT"] = {"valida": True, "segnale": 1, "atr": 100.0}
M.ciclo(cl, T + 20_000)
p = app.posizioni()["BTCUSDT"]
check("ingresso LONG registrato", p["dir"] == 1 and Decimal(p["entry"]) == 50000)
check("cap nozionale 1×: 0,2 BTC", Decimal(p["qty"]) == Decimal("0.2"))
check("stop = entry − 1,25 ATR su Bybit", Decimal(p["sl"]) == Decimal("49875.0") and cl.pos["BTCUSDT"]["stopLoss"] == "49875.0")
check("scadenza 12 h dalla chiusura H2", p["scadenza"] == T + 12 * ORA)
check("orderLinkId legato alla H2", cl.ordini[0]["orderLinkId"] == f"l2s2-{T // 1000}-BTCUSDT")

# 2. stessa H2 rielaborata (riavvio): nessun doppione
M.ciclo(cl, T + 40_000)
check("H2 già elaborata: nessun nuovo ordine", len(cl.ordini) == 1)

# 3. H2 successiva: BTC ancora aperto → segnale perso; ETH SHORT entra; SOL oltre il limite di 2 → perso
T2 = T + H2
SEGNALI.update({"BTCUSDT": {"valida": True, "segnale": -1, "atr": 100.0},
                "ETHUSDT": {"valida": True, "segnale": -1, "atr": 20.0},
                "SOLUSDT": {"valida": True, "segnale": 1, "atr": 2.0}})
M.ciclo(cl, T2 + 20_000)
v = app.valutazioni_di(T2)
check("segnale con moneta occupata perso", "già aperta" in v["BTCUSDT"]["azione"])
e = app.posizioni()["ETHUSDT"]
check("SHORT ETH: qty da rischio 0,5% (50/30 = 1,666)", e["dir"] == -1 and Decimal(e["qty"]) == Decimal("1.666"))
check("stop SHORT = entry + 1,5 ATR arrotondato in su", Decimal(e["sl"]) == Decimal("3030.0"))
check("scadenza SHORT 16 h", e["scadenza"] == T2 + 16 * ORA)
check("limite posizioni: SOL perso", "massimo 2" in v["SOLUSDT"]["azione"] and "SOLUSDT" not in app.posizioni())

# 4. stop scattato lato Bybit su ETH → registrato con PnL e R
cl.stop_scatta("ETHUSDT", "3030")
M.ciclo(cl, T2 + 60_000)
check("stop lato Bybit registrato", "ETHUSDT" not in app.posizioni())
import sqlite3  # noqa: E402
from contextlib import closing  # noqa: E402

with closing(app.connect()) as db:
    tr = db.execute("SELECT simbolo, motivo, pnl, r FROM trade").fetchall()
check("trade ETH: −1 R", tr[0][0] == "ETHUSDT" and "stop" in tr[0][1] and abs(tr[0][3] + 1) < 1e-9)

# 5. uscita a tempo BTC alle T+12h, processata prima del segnale della stessa H2
SEGNALI = {"BTCUSDT": {"valida": True, "segnale": 1, "atr": 100.0}}
cl.px["BTCUSDT"] = Decimal("51000")
Ts = T + 12 * ORA
M.ciclo(cl, Ts + 20_000)
with closing(app.connect()) as db:
    tr = db.execute("SELECT simbolo, motivo, pnl FROM trade ORDER BY id").fetchall()
check("uscita a tempo BTC con PnL +200", tr[-1][0] == "BTCUSDT" and "tempo" in tr[-1][1] and Decimal(tr[-1][2]) == 200)
check("nuovo LONG BTC alla stessa chiusura H2", app.posizioni()["BTCUSDT"]["t_segnale"] == Ts)

# 6. segnale oltre la finestra di 10 minuti: niente ingresso
SEGNALI = {"SOLUSDT": {"valida": True, "segnale": 1, "atr": 2.0}}
n = len(cl.ordini)
M.ciclo(cl, Ts + H2 + 11 * 60_000)
check("H2 troppo vecchia: nessun ordine", len(cl.ordini) == n and "SOLUSDT" not in app.posizioni())

# 7. stop rifiutato → chiusura immediata
esiti = M.chiudi_tutte("pulizia", cl)
check("chiudi tutto: BTC chiuso", "BTCUSDT" not in cl.pos and not app.posizioni() and "chiusa" in esiti[0])
cl.rifiuta_stop = True
SEGNALI = {"SOLUSDT": {"valida": True, "segnale": 1, "atr": 2.0}}
T7 = Ts + 2 * H2
M.ciclo(cl, T7 + 20_000)
check("stop non impostabile → posizione chiusa", "SOLUSDT" not in cl.pos and "SOLUSDT" not in app.posizioni())
cl.rifiuta_stop = False

# 8. quantità sotto il minimo → salta senza alzare il rischio
cl.saldo = "1"
SEGNALI = {"BTCUSDT": {"valida": True, "segnale": 1, "atr": 100.0}}
n = len(cl.ordini)
M.ciclo(cl, T7 + H2 + 20_000)
check("sotto il minimo Bybit: saltato", len(cl.ordini) == n and "minimo" in app.valutazioni_di(T7 + H2)["BTCUSDT"]["azione"])

# 9. strategia in pausa: valuta ma non apre
cl.saldo = "10000"
app.set_strategy_enabled(False)
M.ciclo(cl, T7 + 2 * H2 + 20_000)
check("in pausa: nessun ingresso", "pausa" in app.valutazioni_di(T7 + 2 * H2)["BTCUSDT"]["azione"])

# 10. posizione estranea su una moneta del bot: avviso e nessun ingresso
app.set_strategy_enabled(True)
cl.pos["ETHUSDT"] = {"symbol": "ETHUSDT", "size": "1", "side": "Buy", "avgPrice": "3000", "positionIdx": 0, "stopLoss": "",
                     "createdTime": "99"}
SEGNALI = {"ETHUSDT": {"valida": True, "segnale": 1, "atr": 20.0}}
n = len(cl.ordini)
M.ciclo(cl, T7 + 3 * H2 + 20_000)
check("posizione estranea: non tocca e non apre", len(cl.ordini) == n and cl.pos["ETHUSDT"]["size"] == "1")

print(f"\n{ok} controlli superati")
