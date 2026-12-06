"""Collega una chat privata e invia gli eventi del bot L2-S2 (Keltner H2)."""

import asyncio
import getpass
import json
import re
import secrets
import sqlite3
import sys
import time
from contextlib import closing
from decimal import InvalidOperation
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import app
from bybit_credentials import protect

try:
    # Usa i certificati di Windows: funziona anche con antivirus che ispezionano le connessioni HTTPS.
    import ssl

    import truststore
    SSL_CONTEXT = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
except ImportError:
    SSL_CONTEXT = None


INTESTAZIONE = "🟦 L2-S2 · Keltner H2\n━━━━━━━━━━━━\n"


class TelegramError(ValueError):
    """Segnala un problema senza riportare l'URL che contiene il token."""


def telegram_call(token, method, **params):
    """Chiama Telegram con un timeout indipendente dal motore di trading."""
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
        raise TelegramError("Formato del token Telegram non valido.")
    request = Request(f"https://api.telegram.org/bot{token}/{method}",
                      data=json.dumps(params).encode(), headers={"Content-Type": "application/json"})
    try:
        with urlopen(request, timeout=8, context=SSL_CONTEXT) as response:
            data = json.load(response)
    except HTTPError as error:
        raise TelegramError(f"Telegram {method}: HTTP {error.code}.") from None
    except URLError as error:
        # Il motivo (DNS, certificato, firewall...) non contiene l'URL con il token.
        raise TelegramError(f"Telegram {method}: servizio non raggiungibile ({error.reason}).") from None
    except (OSError, ValueError) as error:
        raise TelegramError(f"Telegram {method}: servizio non raggiungibile o risposta illeggibile "
                            f"({type(error).__name__}).") from None
    if not data.get("ok"):
        raise TelegramError(f"Telegram {method}: richiesta respinta.")
    return data["result"]


def config_path():
    """Tiene le credenziali fuori dalla cartella estratta, accanto al database."""
    return app.DB.with_name("telegram-notifiche.dpapi")


def configure():
    """Verifica che l'utente controlli la chat privata prima di salvarne l'ID."""
    token = getpass.getpass("Token del bot Telegram (@BotFather): ").strip()
    username = telegram_call(token, "getMe")["username"]
    code = secrets.token_urlsafe(24)
    print(f"Apri https://t.me/{username}?start={code} sul telefono e premi Avvia.")
    input("Dopo aver premuto Avvia, premi Invio qui. ")
    offset = 0
    while True:
        updates = telegram_call(token, "getUpdates", offset=offset, allowed_updates=["message"], timeout=0)
        if not updates:
            raise TelegramError("Chat privata non trovata. Ripeti configure e premi Avvia dal nuovo link.")
        for update in updates:
            message = update.get("message", {})
            chat = message.get("chat", {})
            if chat.get("type") == "private" and message.get("text") == f"/start {code}":
                save_config(token, chat["id"])
                print("Telegram collegato. Riceverai ingressi, uscite e avvisi del bot L2-S2.")
                return
        offset = updates[-1]["update_id"] + 1


def save_config(token, chat_id):
    """Sostituisce il file soltanto dopo aver scritto i dati cifrati con Windows DPAPI."""
    path = config_path()
    encrypted = protect(json.dumps([token, chat_id, time.time_ns() // 1_000_000]).encode())
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        handle.write(encrypted)
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def deliver_notifications():
    """Invia gli eventi in sospeso e registra la consegna solo dopo la risposta di Telegram."""
    try:
        encrypted = config_path().read_bytes()
    except FileNotFoundError:
        return
    token, chat_id, enabled_ms = json.loads(protect(encrypted, decrypt=True))
    with closing(app.connect()) as db:
        db.execute("CREATE TABLE IF NOT EXISTS telegram_delivery (event_key TEXT PRIMARY KEY)")
        delivered = {row[0] for row in db.execute("SELECT event_key FROM telegram_delivery")}
        events = db.execute("SELECT id, message FROM engine_events WHERE created_ms >= ? ORDER BY id",
                            (enabled_ms,)).fetchall()
        # Intestazione in prima riga: si legge già nell'anteprima della notifica e distingue i bot nella stessa chat.
        pending = [(f"event:{event_id}", INTESTAZIONE + message) for event_id, message in events
                   if f"event:{event_id}" not in delivered]
        for key, message in pending:
            telegram_call(token, "sendMessage", chat_id=chat_id, text=message)
            with db:
                db.execute("INSERT OR IGNORE INTO telegram_delivery VALUES (?)", (key,))


async def run_notifications(shutdown):
    """Controlla le notifiche ogni 15 secondi senza rallentare il motore."""
    previous_error = None
    while not shutdown.is_set():
        try:
            await asyncio.to_thread(deliver_notifications)
            previous_error = None
        except (OSError, ValueError, TypeError, KeyError, sqlite3.Error, InvalidOperation) as error:
            # Non riportare dati di configurazione o risposte grezze nel terminale.
            message = str(error) if isinstance(error, TelegramError) else "Controlla la configurazione Telegram e il database."
            if message != previous_error:
                print(f"Notifiche Telegram: {message}", flush=True)
                previous_error = message
        try:
            await asyncio.wait_for(shutdown.wait(), timeout=15)
        except asyncio.TimeoutError:
            pass


if __name__ == "__main__":
    if sys.argv[1:] != ["configure"]:
        sys.exit("Uso: python telegram_notify.py configure")
    try:
        configure()
    except (OSError, ValueError, KeyError, EOFError, KeyboardInterrupt) as error:
        sys.exit(str(error) if isinstance(error, TelegramError) else "Configurazione interrotta o salvataggio Windows non riuscito.")
