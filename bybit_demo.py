"""Test guidato dell'API di Bybit Global Demo."""

import argparse
import hashlib
import hmac
import json
import re
import time
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from getpass import getpass
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4

from bybit_credentials import CredentialError, load_credentials, save_credentials

# Tutti i comandi e il listener usano questo indirizzo fisso per l’ambiente demo.
DEMO_URL = "https://api-demo.bybit.com"
RECV_WINDOW = "10000"
SAFETY_MS = 500  # firma leggermente "nel passato": Bybit rifiuta i timestamp oltre 1 s nel futuro
# Differenza tra l'ora di Bybit e quella del PC, aggiornata a ogni risposta: l'orologio del PC non conta più.
_clock = {"offset_ms": 0}


def _local_ms():
    return time.time_ns() // 1_000_000


def _learn_offset(server_ms, sent_ms, received_ms):
    """Stima lo scarto PC→Bybit usando il punto medio tra invio e ricezione."""
    if isinstance(server_ms, int) and server_ms > 0 and received_ms - sent_ms < 5000:
        _clock["offset_ms"] = server_ms - (sent_ms + received_ms) // 2
MAX_TEST_NOTIONAL = Decimal("25")
TERMINAL_STATES = {"Cancelled", "Rejected", "Filled", "PartiallyFilledCanceled", "Deactivated"}


class DemoError(Exception):
    """Segnala un problema di comunicazione, configurazione o verifica su Bybit Demo."""
    pass


class DemoAPIError(DemoError):
    """Conserva il codice restituito da Bybit insieme al messaggio leggibile."""
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class NoRedirect(HTTPRedirectHandler):
    """Blocca i reindirizzamenti HTTP per evitare che una richiesta firmata cambi destinazione."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class BybitDemo:
    """Client HTTP per richieste pubbliche e private al solo ambiente Demo."""
    def __init__(self, key, secret):
        self.key = key
        self.secret = secret.encode()
        self.opener = build_opener(NoRedirect())

    def sync_clock(self):
        """Allinea l'orario delle firme a quello del server Bybit."""
        self.request("GET", "/v5/market/time", {}, private=False)
        return _clock["offset_ms"]

    def request(self, method, path, params, *, private=True, include_meta=False, _retry=True):
        """Serializza e firma la richiesta, quindi valida la risposta e interpreta gli errori."""
        payload = urlencode(params) if method == "GET" else json.dumps(params, separators=(",", ":"))
        url = DEMO_URL + path + ("?" + payload if method == "GET" else "")
        headers = {"Accept": "application/json"}
        if method == "POST":
            headers["Content-Type"] = "application/json"
        # Firma la query o il corpo esattamente come verranno spediti.
        if private:
            timestamp = str(_local_ms() + _clock["offset_ms"] - SAFETY_MS)
            signed = (timestamp + self.key + RECV_WINDOW + payload).encode()
            headers.update({
                "X-BAPI-API-KEY": self.key,
                "X-BAPI-SIGN": hmac.new(self.secret, signed, hashlib.sha256).hexdigest(),
                "X-BAPI-TIMESTAMP": timestamp,
                "X-BAPI-RECV-WINDOW": RECV_WINDOW,
            })
        request = Request(url, data=payload.encode() if method == "POST" else None, headers=headers, method=method)
        sent = _local_ms()
        try:
            with self.opener.open(request, timeout=8) as response:
                data = json.load(response)
            if isinstance(data, dict):
                _learn_offset(data.get("time"), sent, _local_ms())
        except HTTPError as error:
            raise DemoError(f"Bybit Demo ha risposto con HTTP {error.code}.") from error
        except (URLError, OSError, ValueError) as error:
            raise DemoError("Bybit Demo non ha restituito una risposta valida.") from error

        if not isinstance(data, dict) or not isinstance(data.get("retCode"), int):
            raise DemoError("Risposta API Bybit Demo inattesa.")
        code = data["retCode"]
        if code == 10002 and private and _retry:
            # Orario rifiutato: la richiesta NON è stata eseguita. Riallinea l'orologio e riprova una volta.
            self.sync_clock()
            return self.request(method, path, params, private=private, include_meta=include_meta, _retry=False)
        if code != 0:
            hints = {
                10002: "Verifica data e ora del PC.",
                10003: "Verifica che la chiave provenga da Bybit Global in modalità Demo Trading.",
                10004: "Controlla API key e secret.",
                10005: "Controlla i permessi della chiave demo.",
                10010: "Controlla le restrizioni IP della chiave demo.",
                10001: "Controlla i parametri dell’ordine e la modalità posizione del conto demo.",
            }
            hint = hints.get(code, "")
            raise DemoAPIError(code, f"Errore API Bybit Demo {code}. {hint}".strip())
        return data if include_meta else data["result"]


def saved_demo_client():
    """Crea un client con le chiavi già protette sul PC."""
    return BybitDemo(*load_credentials())


def account_snapshot(client):
    """Estrae equity e saldi dal portafoglio Unified per la dashboard e il calcolo del rischio."""
    result = client.request("GET", "/v5/account/wallet-balance", {"accountType": "UNIFIED"})
    accounts = result["list"]
    if not accounts:
        raise DemoError("Bybit Demo non ha restituito il portafoglio Unified.")
    account = accounts[0]
    assets = account["coin"]
    usdt = next((asset for asset in assets if asset["coin"] == "USDT"), {})
    equity = account.get("totalEquity")
    # Se manca il totale, ricostruiscilo solo quando ogni asset ha un valore in dollari.
    if equity in (None, ""):
        values = [asset.get("usdValue") for asset in assets]
        equity = str(sum((Decimal(value) for value in values), Decimal(0))) if all(
            value not in (None, "") for value in values
        ) else None
    available = account.get("totalAvailableBalance") or None
    if available is None and usdt:  # margine isolato: Bybit lascia vuoti i totali del conto
        field = lambda name: Decimal(usdt.get(name) or "0")
        available = str(field("walletBalance") - field("totalPositionIM") - field("totalOrderIM") - field("locked"))
    return {
        "equity_usd": equity,
        "usdt_wallet": usdt.get("walletBalance") or "0",
        "usdt_equity": usdt.get("equity") or None,
        "available_usd": available,
        "assets": [{"coin": asset["coin"], "equity": asset.get("equity") or None,
                    "usd_value": asset.get("usdValue") or None} for asset in assets],
    }


def list_demo_records(client, path):
    """Legge tutte le pagine degli ordini o delle posizioni USDT."""
    return list_demo_pages(client, path, {"category": "linear", "settleCoin": "USDT", "limit": 50})


def list_demo_pages(client, path, params):
    """Segue i cursori di Bybit e rileva eventuali ripetizioni."""
    params = params.copy()
    records = []
    seen_cursors = set()
    while True:
        result = client.request("GET", path, params)
        records.extend(result["list"])
        cursor = result.get("nextPageCursor")
        if not cursor:
            return records
        if cursor in seen_cursors:
            raise DemoError("Paginazione Bybit Demo non valida.")
        seen_cursors.add(cursor)
        params["cursor"] = cursor


def closed_demo_trades(client):
    """Legge le chiusure USDT ancora disponibili nella finestra Demo degli ultimi sette giorni."""
    params = {"category": "linear", "limit": 100}
    rows = list_demo_pages(client, "/v5/position/closed-pnl", params)
    return [{**row, "closed_at": int(row.get("updatedTime") or row["createdTime"])} for row in rows
            if row.get("orderId") and row["symbol"].endswith("USDT") and Decimal(row.get("closedSize") or "0") > 0]


def check_balance(client):
    """Verifica il collegamento e mostra i saldi del conto Demo nel terminale."""
    result = client.request("GET", "/v5/account/wallet-balance", {"accountType": "UNIFIED", "coin": "USDT"})
    accounts = result["list"]
    if not accounts:
        raise DemoError("Bybit Demo non ha restituito il portafoglio Unified.")
    coins = accounts[0]["coin"]
    usdt = next((coin for coin in coins if coin["coin"] == "USDT"), None)
    print("Connessione riuscita: Bybit Global Demo.")
    if usdt is None:
        print("Saldo USDT demo non presente nel portafoglio.")
    else:
        print(f"Saldo del portafoglio demo: {usdt['walletBalance']} USDT.")
    if accounts[0].get("totalEquity") not in (None, ""):
        print(f"Equity complessiva demo: {accounts[0]['totalEquity']} USD.")


def instrument_for_entry(client, symbol):
    """Verifica che il contratto sia negoziabile e che il simbolo sia libero per un nuovo ingresso."""
    params = {"category": "linear", "symbol": symbol}
    instruments = client.request("GET", "/v5/market/instruments-info", params, private=False)["list"]
    if not instruments:
        raise DemoError(f"Strumento demo {symbol} non trovato.")
    instrument = instruments[0]
    if (instrument["contractType"], instrument["settleCoin"], instrument["status"]) != (
        "LinearPerpetual", "USDT", "Trading"
    ):
        raise DemoError("L’invio richiede un perpetual USDT attivo.")
    # Verifica posizioni e ordini sul contratto prima di autorizzare un altro ingresso.
    positions = client.request("GET", "/v5/position/list", params)["list"]
    if any(Decimal(row["size"]) > 0 for row in positions):
        raise DemoError(f"Hai già una posizione demo su {symbol}. L’ingresso automatico è stato saltato.")
    if positions and not any(row["positionIdx"] == 0 for row in positions):
        raise DemoError("L’invio richiede un simbolo demo in modalità One-Way.")
    orders = client.request("GET", "/v5/order/realtime", params)["list"]
    if orders:
        raise DemoError(f"Hai già ordini demo aperti su {symbol}. L’ingresso automatico è stato saltato.")

    return instrument


def plan_test_order(client, symbol):
    """Costruisce un piccolo ordine limite di prova rispettando tick e quantità minime."""
    params = {"category": "linear", "symbol": symbol}
    instrument = instrument_for_entry(client, symbol)
    ticker = client.request("GET", "/v5/market/tickers", params, private=False)["list"][0]
    tick = Decimal(instrument["priceFilter"]["tickSize"])
    bid = Decimal(ticker["bid1Price"])
    if not bid.is_finite() or bid <= 0:
        raise DemoError("Prezzo denaro demo non disponibile.")
    price = (bid * Decimal("0.99") / tick).to_integral_value(rounding=ROUND_FLOOR) * tick
    if price <= 0 or price < Decimal(instrument["priceFilter"]["minPrice"]):
        raise DemoError("Il prezzo limite calcolato è fuori dal range del simbolo.")
    lot = instrument["lotSizeFilter"]
    step = Decimal(lot["qtyStep"])
    minimum = max(Decimal(lot["minOrderQty"]), Decimal(lot["minNotionalValue"]) / price)
    quantity = (minimum / step).to_integral_value(rounding=ROUND_CEILING) * step
    if not 0 < price * quantity <= MAX_TEST_NOTIONAL:
        raise DemoError("L'ordine minimo supera il limite di prova di 25 USDT. Scegli un altro simbolo.")
    return {
        **params, "side": "Buy", "orderType": "Limit", "timeInForce": "PostOnly", "positionIdx": 0,
        "price": format(price, "f"), "qty": format(quantity, "f"), "orderLinkId": "td-" + uuid4().hex,
    }


def order_status(client, reference):
    """Cerca il riferimento tra gli ordini correnti e poi nello storico."""
    for endpoint in ("/v5/order/realtime", "/v5/order/history"):
        orders = client.request("GET", endpoint, reference)["list"]
        if orders:
            return orders[0]
    return None


def reconcile_order(client, reference):
    """Controlla lo stato finale e prova ad annullare l’ordine di test finché serve."""
    cancel_accepted = False
    for _ in range(6):
        try:
            status = order_status(client, reference)
            if status and status["orderStatus"] in TERMINAL_STATES:
                return status
        except DemoError:
            pass
        if not cancel_accepted:
            try:
                client.request("POST", "/v5/order/cancel", reference)
                cancel_accepted = True
            except DemoError:
                pass
        time.sleep(0.7)
    return None


def test_order(client, symbol):
    """Invia l’ordine di prova, tenta l’annullamento e controlla eventuali eseguiti."""
    payload = plan_test_order(client, symbol)
    reference = {key: payload[key] for key in ("category", "symbol", "orderLinkId")}
    print(f"Ordine di prova Demo: Buy PostOnly {payload['qty']} {symbol} a {payload['price']} USDT.")
    print(f"Riferimento ordine: {reference['orderLinkId']}", flush=True)
    try:
        client.request("POST", "/v5/order/create", payload)
    except DemoAPIError as error:
        if error.code in {10001, 10002, 10003, 10004, 10005, 10010, 110007}:
            raise
        print(error)
    except DemoError as error:
        print(error)
    except KeyboardInterrupt:
        print("Invio interrotto. Verifico comunque se l’ordine è arrivato.")
    else:
        print("Richiesta ricevuta da Bybit Demo. Verifico lo stato e annullo l'ordine.")
    final = reconcile_order(client, reference)
    if final is None:
        raise DemoError("Stato finale non confermato. Verifica in Bybit Demo il riferimento sopra prima di riprovare.")
    executed = Decimal(final["cumExecQty"])
    print(f"Stato finale: {final['orderStatus']}. Quantità eseguita: {executed}.")
    if executed > 0:
        raise DemoError("La prova ha avuto un eseguito demo. Controlla la posizione in Bybit Demo.")
    if final["orderStatus"] == "Rejected":
        raise DemoError("Bybit Demo ha rifiutato l'ordine di prova.")


def read_demo_credentials():
    """Richiede chiave e segreto nel terminale nascondendo l’input."""
    key = getpass("API Key Bybit Demo: ").strip()
    secret = getpass("API Secret Bybit Demo: ").strip()
    if not key or not secret:
        raise DemoError("Servono API Key e API Secret dell'account demo.")
    return BybitDemo(key, secret)


def main():
    """Interpreta i comandi configure, check e test-order e gestisce gli errori per il terminale."""
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("configure", help="Verifica e salva le chiavi Demo protette da Windows.")
    commands.add_parser("check", help="Verifica il collegamento e legge il saldo demo.")
    order = commands.add_parser("test-order", help="Invia e annulla un ordine limite di prova su Bybit Demo.")
    order.add_argument("--symbol", default="BNBUSDT", type=str.upper)
    args = parser.parse_args()
    if args.command == "test-order" and not re.fullmatch(r"[A-Z0-9]{1,20}USDT", args.symbol):
        parser.error("Indica un simbolo USDT, ad esempio BNBUSDT.")
    try:
        if args.command == "configure":
            client = read_demo_credentials()
            check_balance(client)
            save_credentials(client.key, client.secret.decode())
            print("Chiavi Bybit Demo salvate e protette da Windows.")
            return
        client = saved_demo_client()
        if args.command == "check":
            check_balance(client)
        else:
            test_order(client, args.symbol)
    except (DemoError, CredentialError, OSError, KeyError, IndexError, ArithmeticError) as error:
        message = str(error) if isinstance(error, (DemoError, CredentialError)) else "Dati inattesi nella risposta di Bybit Demo."
        parser.exit(1, message + "\n")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        raise SystemExit("\nProva interrotta.")
