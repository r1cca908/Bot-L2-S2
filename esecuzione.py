"""Ordini su Bybit Demo (perpetual USDT, modalità One-Way): ingresso a mercato, stop lato server, chiusura a mercato."""

import time
from decimal import ROUND_FLOOR, Decimal

import params as P
import strategia
from bybit_demo import DemoAPIError, DemoError, list_demo_records


def d(x):
    return Decimal(str(x))


def posizioni_bybit(client):
    """Posizioni aperte: simbolo → riga Bybit (size, side, avgPrice, stopLoss...)."""
    out = {}
    for row in list_demo_records(client, "/v5/position/list"):
        if d(row.get("size") or "0") > 0:
            if int(row.get("positionIdx", 0)) != 0:
                raise DemoError("Il conto è in modalità Hedge: il bot richiede One-Way sui perpetual USDT.")
            out[row["symbol"]] = row
    return out


def posizione_simbolo(client, simbolo):
    for row in client.request("GET", "/v5/position/list", {"category": "linear", "symbol": simbolo})["list"]:
        if d(row.get("size") or "0") > 0:
            return row
    return None


def filtri(client, simbolo):
    ins = client.request("GET", "/v5/market/instruments-info", {"category": "linear", "symbol": simbolo},
                         private=False)["list"]
    if not ins or ins[0]["status"] != "Trading":
        raise DemoError(f"{simbolo} non negoziabile su Bybit Demo.")
    lot, pf = ins[0]["lotSizeFilter"], ins[0]["priceFilter"]
    return {"qty_step": d(lot["qtyStep"]), "min_qty": d(lot["minOrderQty"]), "max_qty": d(lot.get("maxMktOrderQty") or lot["maxOrderQty"]),
            "min_notional": d(lot.get("minNotionalValue") or "0"), "tick": d(pf["tickSize"])}


def prezzo(client, simbolo):
    t = client.request("GET", "/v5/market/tickers", {"category": "linear", "symbol": simbolo}, private=False)["list"]
    return d(t[0]["lastPrice"])


def arrotonda(x, passo, verso=ROUND_FLOOR):
    return (d(x) / passo).to_integral_value(rounding=verso) * passo


def quantita(capitale, rischio, dist, px, f):
    """Quantità che rischia al massimo `rischio` del capitale, nozionale ≤ cap × capitale. Mai arrotondata in su."""
    q = min(d(rischio) * capitale / d(dist), d(strategia.CONGELATI.cap_nozionale) * capitale / px)
    q = min(arrotonda(q, f["qty_step"]), f["max_qty"])
    ok = q >= f["min_qty"] and q * px >= f["min_notional"]
    return q, ok


def imposta_leva(client, simbolo):
    try:
        client.request("POST", "/v5/position/set-leverage", {"category": "linear", "symbol": simbolo,
                                                              "buyLeverage": str(P.LEVA), "sellLeverage": str(P.LEVA)})
    except DemoAPIError as e:
        if e.code != 110043:          # leva già impostata
            raise


def stato_ordine(client, ref):
    for endpoint in ("/v5/order/realtime", "/v5/order/history"):
        rows = client.request("GET", endpoint, ref)["list"]
        if rows:
            return rows[0]
    return None


def invia(client, simbolo, side, qty, link, reduce=False, tentativi=3, pausa=2.0):
    """Ordine a mercato con orderLinkId fisso: dopo un errore di rete controllo se è arrivato e ritento con lo
    stesso id, così Bybit non può creare un doppione. Restituisce lo stato finale letto da Bybit (o None)."""
    payload = {"category": "linear", "symbol": simbolo, "side": side, "orderType": "Market",
               "qty": format(qty, "f"), "positionIdx": 0, "orderLinkId": link}
    if reduce:
        payload["reduceOnly"] = True
    ref = {"category": "linear", "symbol": simbolo, "orderLinkId": link}
    incerto = False
    for k in range(tentativi):
        try:
            client.request("POST", "/v5/order/create", payload)
            break
        except DemoAPIError:
            if incerto:
                try:
                    if stato_ordine(client, ref) is not None:
                        break
                except DemoError:
                    pass
            raise
        except DemoError:
            incerto = True
            if k == tentativi - 1:
                raise
            time.sleep(pausa)
            try:
                if stato_ordine(client, ref) is not None:
                    break
            except DemoError:
                pass
    for _ in range(10):
        st = stato_ordine(client, ref)
        if st and st["orderStatus"] in ("Filled", "Cancelled", "Rejected", "PartiallyFilledCanceled"):
            return st
        time.sleep(0.6)
    return None


def imposta_stop(client, simbolo, sl, tentativi=3):
    """Stop loss lato server sull'intera posizione (prezzo scambiato). True se Bybit lo conferma."""
    for _ in range(tentativi):
        try:
            client.request("POST", "/v5/position/trading-stop", {
                "category": "linear", "symbol": simbolo, "tpslMode": "Full", "positionIdx": 0,
                "stopLoss": format(sl, "f"), "slTriggerBy": "LastPrice", "slOrderType": "Market"})
        except DemoAPIError as e:
            if e.code != 34040:       # "not modified": lo stop c'è già con questo prezzo
                time.sleep(1)
                continue
        except DemoError:
            time.sleep(1)
            continue
        pos = posizione_simbolo(client, simbolo)
        if pos and pos.get("stopLoss") and d(pos["stopLoss"]) == d(sl):
            return True
        time.sleep(1)
    return False


def pnl_chiusura(client, simbolo, dopo_ms, order_id=None, tentativi=8):
    """PnL realizzato da Bybit (commissioni incluse, funding escluso) e prezzo medio di uscita delle chiusure
    successive a dopo_ms (o del solo ordine order_id). None se Bybit non lo riporta entro qualche secondo."""
    for _ in range(tentativi):
        rows = client.request("GET", "/v5/position/closed-pnl", {"category": "linear", "symbol": simbolo, "limit": 50})["list"]
        sel = [r for r in rows if (r.get("orderId") == order_id if order_id else int(r.get("updatedTime") or 0) >= dopo_ms)]
        if sel:
            pnl = sum((d(r.get("closedPnl") or "0") for r in sel), Decimal(0))
            q = sum((d(r.get("closedSize") or "0") for r in sel), Decimal(0))
            px = (sum((d(r.get("avgExitPrice") or "0") * d(r.get("closedSize") or "0") for r in sel), Decimal(0)) / q) if q else None
            return pnl, px
        time.sleep(0.7)
    return None
