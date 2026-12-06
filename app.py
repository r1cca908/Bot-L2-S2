"""Dashboard e database del bot L2-S2 (Keltner H2, forward test su Bybit Demo)."""

import asyncio
import json
import os
import sqlite3
import time
from contextlib import asynccontextmanager, closing
from decimal import Decimal, InvalidOperation
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import params as P

ROOT = Path(__file__).resolve().parent
DB = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "TradingL2S2" / "l2s2.sqlite3"
PORT = 8003


def now_ms():
    return time.time_ns() // 1_000_000


def connect():
    DB.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB, timeout=10)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS strategy_state (id INTEGER PRIMARY KEY CHECK (id = 1), armed_ms INTEGER NOT NULL,
                                                   heartbeat_ms INTEGER NOT NULL, message TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS engine_events (id INTEGER PRIMARY KEY AUTOINCREMENT, created_ms INTEGER NOT NULL,
                                                  kind TEXT NOT NULL, message TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS valutazioni (h2 INTEGER NOT NULL, simbolo TEXT NOT NULL, dettaglio TEXT NOT NULL,
                                                PRIMARY KEY (h2, simbolo));
        CREATE TABLE IF NOT EXISTS posizioni (simbolo TEXT PRIMARY KEY, dir INTEGER NOT NULL, qty TEXT NOT NULL,
                                              entry TEXT NOT NULL, sl TEXT NOT NULL, atr REAL NOT NULL,
                                              t_segnale INTEGER NOT NULL, t_ingresso INTEGER NOT NULL,
                                              scadenza INTEGER NOT NULL, link TEXT NOT NULL, rischio_usdt TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS trade (id INTEGER PRIMARY KEY AUTOINCREMENT, simbolo TEXT NOT NULL, dir INTEGER NOT NULL,
                                          qty TEXT NOT NULL, entry TEXT NOT NULL, sl TEXT NOT NULL, t_segnale INTEGER NOT NULL,
                                          t_ingresso INTEGER NOT NULL, t_uscita INTEGER NOT NULL, uscita TEXT,
                                          motivo TEXT NOT NULL, pnl TEXT, rischio_usdt TEXT NOT NULL, r REAL);
        CREATE TABLE IF NOT EXISTS equity (minute INTEGER PRIMARY KEY, equity TEXT NOT NULL);
    """)
    return db


# --- impostazioni, stato, eventi ------------------------------------------------------------------

def get_setting(key, default=None):
    with closing(connect()) as db:
        row = db.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
    return row[0] if row else default


def set_setting(key, value):
    with closing(connect()) as db, db:
        db.execute("INSERT OR REPLACE INTO app_settings VALUES (?, ?)", (key, str(value)))


def set_strategy_enabled(enabled):
    with closing(connect()) as db, db:
        db.execute("""INSERT INTO strategy_state VALUES (1, ?, 0, '')
                      ON CONFLICT(id) DO UPDATE SET armed_ms = excluded.armed_ms""", (now_ms() if enabled else 0,))


def strategy_armed_since():
    with closing(connect()) as db:
        row = db.execute("SELECT armed_ms FROM strategy_state WHERE id = 1").fetchone()
    return row[0] if row else 0


def strategy_heartbeat(message):
    with closing(connect()) as db, db:
        db.execute("""INSERT INTO strategy_state VALUES (1, 0, ?, ?)
                      ON CONFLICT(id) DO UPDATE SET heartbeat_ms = excluded.heartbeat_ms, message = excluded.message""",
                   (now_ms(), message))


def add_event(kind, message):
    with closing(connect()) as db, db:
        db.execute("INSERT INTO engine_events (created_ms, kind, message) VALUES (?, ?, ?)", (now_ms(), kind, message))


# --- valutazioni, posizioni, trade ----------------------------------------------------------------

def salva_valutazione(h2, simbolo, dettaglio):
    with closing(connect()) as db, db:
        db.execute("INSERT OR REPLACE INTO valutazioni VALUES (?, ?, ?)", (h2, simbolo, json.dumps(dettaglio, default=str)))
        db.execute("DELETE FROM valutazioni WHERE h2 < ?", (h2 - 90 * 86_400_000,))


def valutazioni_di(h2):
    with closing(connect()) as db:
        return {s: json.loads(t) for s, t in db.execute("SELECT simbolo, dettaglio FROM valutazioni WHERE h2 = ?", (h2,))}


COLONNE_POS = ("simbolo", "dir", "qty", "entry", "sl", "atr", "t_segnale", "t_ingresso", "scadenza", "link", "rischio_usdt")


def posizioni():
    with closing(connect()) as db:
        return {r[0]: dict(zip(COLONNE_POS, r)) for r in db.execute(f"SELECT {', '.join(COLONNE_POS)} FROM posizioni")}


def apri_posizione(p):
    with closing(connect()) as db, db:
        db.execute(f"INSERT OR REPLACE INTO posizioni VALUES ({', '.join('?' * len(COLONNE_POS))})",
                   tuple(str(p[c]) if c in ("qty", "entry", "sl", "rischio_usdt") else p[c] for c in COLONNE_POS))


def chiudi_posizione(p, t_uscita, uscita, motivo, pnl):
    r = None
    try:
        if pnl is not None and Decimal(p["rischio_usdt"]) > 0:
            r = float(Decimal(str(pnl)) / Decimal(p["rischio_usdt"]))
    except InvalidOperation:
        r = None
    with closing(connect()) as db, db:
        db.execute("INSERT INTO trade (simbolo, dir, qty, entry, sl, t_segnale, t_ingresso, t_uscita, uscita, motivo, pnl, "
                   "rischio_usdt, r) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                   (p["simbolo"], p["dir"], str(p["qty"]), str(p["entry"]), str(p["sl"]), p["t_segnale"], p["t_ingresso"],
                    t_uscita, None if uscita is None else str(uscita), motivo, None if pnl is None else str(pnl),
                    str(p["rischio_usdt"]), r))
        db.execute("DELETE FROM posizioni WHERE simbolo = ?", (p["simbolo"],))
    return r


def registra_equity(wallet=None):
    from bybit_demo import account_snapshot, saved_demo_client
    try:
        eq = Decimal((wallet or account_snapshot(saved_demo_client()))["equity_usd"] or "")
    except Exception:
        return
    if not eq.is_finite():
        return
    minute = now_ms() // 60_000
    with closing(connect()) as db, db:
        db.execute("INSERT OR IGNORE INTO equity VALUES (?, ?)", (minute, str(eq)))


# --- applicazione web -----------------------------------------------------------------------------

@asynccontextmanager
async def lifespan(_app):
    from motore import run_strategy
    from telegram_notify import run_notifications

    if strategy_armed_since():
        add_event("alert", "🔄 Bot riavviato: strategia ATTIVA. Scadenze e stop delle posizioni aperte ripresi dal database; "
                           "i segnali H2 chiusi da più di 10 minuti non vengono recuperati.")
    else:
        add_event("alert", "🔄 Bot avviato: strategia IN PAUSA, nessun nuovo ingresso finché non la attivi dalla dashboard. "
                           "Le posizioni aperte restano gestite (stop lato Bybit, uscite a tempo).")
    shutdown = asyncio.Event()
    tasks = [asyncio.create_task(run_strategy(shutdown)), asyncio.create_task(run_notifications(shutdown))]
    try:
        yield
    finally:
        shutdown.set()
        await asyncio.gather(*tasks)


app = FastAPI(title="L2-S2 · Bybit Demo", lifespan=lifespan)


@app.middleware("http")
async def no_cache(request, call_next):
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/ui/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.get("/")
def home():
    return FileResponse(ROOT / "web" / "index.html")


class Toggle(BaseModel):
    enabled: bool


class Impostazioni(BaseModel):
    capitale_max: float = Field(gt=50, le=1_000_000)


@app.get("/api/stato")
def stato():
    import strategia
    with closing(connect()) as db:
        st = db.execute("SELECT armed_ms, heartbeat_ms, message FROM strategy_state WHERE id = 1").fetchone()
        events = db.execute("SELECT created_ms, kind, message FROM engine_events ORDER BY id DESC LIMIT 50").fetchall()
        trades = db.execute("SELECT simbolo, dir, qty, entry, sl, t_ingresso, t_uscita, uscita, motivo, pnl, r FROM trade "
                            "ORDER BY id DESC LIMIT 200").fetchall()
        ultima = db.execute("SELECT MAX(h2) FROM valutazioni").fetchone()[0]
        n_tot, r_tot = db.execute("SELECT COUNT(*), COALESCE(SUM(r), 0) FROM trade WHERE r IS NOT NULL").fetchone()
        per_moneta = db.execute("SELECT simbolo, COUNT(*), COALESCE(SUM(r), 0), COALESCE(SUM(CAST(pnl AS REAL)), 0), "
                                "SUM(r > 0) FROM trade WHERE r IS NOT NULL GROUP BY simbolo").fetchall()
    armed, hb, msg = st or (0, 0, "")
    C = strategia.CONGELATI
    return {
        "enabled": bool(armed), "online": 0 <= now_ms() - hb < 120_000, "message": msg, "now": now_ms(),
        "capitale_max": float(get_setting("capitale_max", P.CAPITALE_DEFAULT)),
        "simboli": P.SIMBOLI, "max_posizioni": P.MAX_POSIZIONI,
        "posizioni": list(posizioni().values()),
        "ultima_h2": ultima, "valutazioni": valutazioni_di(ultima) if ultima else {},
        "trade": [dict(zip(("simbolo", "dir", "qty", "entry", "sl", "t_ingresso", "t_uscita", "uscita", "motivo", "pnl", "r"), t))
                  for t in trades],
        "riepilogo": {"trade": n_tot, "somma_r": r_tot},
        "sperimentali": sorted(P.SPERIMENTALI),
        "per_moneta": [{"simbolo": s, "trade": n, "somma_r": r, "pnl": p, "vincenti": v or 0} for s, n, r, p, v in per_moneta],
        "eventi": [{"t": t, "kind": k, "msg": m} for t, k, m in events],
        "regole": {"k": C.k, "hv": C.hv_factor, "sl_long": C.sl_long, "sl_short": C.sl_short, "ore_long": C.ore_long,
                   "ore_short": C.ore_short, "rischio_long": C.rischio_long, "rischio_short": C.rischio_short,
                   "cap": C.cap_nozionale},
    }


@app.get("/api/bybit/demo")
def demo_account():
    from bybit_credentials import CredentialError
    from bybit_demo import DemoError, account_snapshot, list_demo_records, saved_demo_client
    try:
        client = saved_demo_client()
        wallet = account_snapshot(client)
        positions = [r for r in list_demo_records(client, "/v5/position/list") if Decimal(r.get("size") or "0") > 0]
    except (DemoError, CredentialError, OSError, KeyError, IndexError, ArithmeticError) as error:
        raise HTTPException(503, detail=str(error) if isinstance(error, (DemoError, CredentialError))
                            else "Risposta inattesa da Bybit Demo.") from error
    registra_equity(wallet)
    return {"wallet": wallet, "positions": positions}


@app.get("/api/bybit/demo/equity")
def demo_equity_history(days: int = Query(30, ge=1, le=365)):
    start = now_ms() // 60_000 - days * 1440
    step = max(1, days * 1440 // 240)
    with closing(connect()) as db:
        rows = db.execute("""SELECT minute, equity FROM equity WHERE minute IN (
                SELECT MAX(minute) FROM equity WHERE minute >= ? GROUP BY minute / ?) ORDER BY minute""",
                          (start, step)).fetchall()
    return {"points": [[m * 60_000, v] for m, v in rows]}


@app.put("/api/strategia")
def cambia_strategia(t: Toggle):
    if bool(strategy_armed_since()) != t.enabled:
        set_strategy_enabled(t.enabled)
        add_event("alert", "▶️ Strategia attivata: nuovi ingressi alla prossima chiusura H2." if t.enabled else
                  "⏸️ Strategia in pausa: nessun nuovo ingresso. Le posizioni aperte restano gestite (stop e scadenza).")
    return stato()


@app.put("/api/impostazioni")
def impostazioni(i: Impostazioni):
    set_setting("capitale_max", i.capitale_max)
    add_event("alert", f"Capitale massimo per il rischio: {i.capitale_max:.0f} USDT (dal prossimo ingresso).")
    return stato()


@app.post("/api/anteprima")
async def anteprima():
    """Segnali dell'ultima H2 chiusa, senza inviare ordini."""
    import motore
    try:
        return await asyncio.to_thread(motore.anteprima)
    except Exception as e:  # noqa: BLE001 - la dashboard mostra il messaggio
        raise HTTPException(503, detail=str(e)) from e


@app.post("/api/chiudi-tutto")
async def chiudi_tutto():
    """Chiude a mercato le posizioni del bot e mette in pausa."""
    import motore
    set_strategy_enabled(False)
    try:
        esiti = await asyncio.to_thread(motore.chiudi_tutte, "chiusura manuale")
    except Exception as e:  # noqa: BLE001
        raise HTTPException(503, detail=str(e)) from e
    add_event("alert", "🛑 Chiusura manuale di tutte le posizioni del bot. Strategia in pausa.\n" + "\n".join(esiti))
    return stato()


app.mount("/ui", StaticFiles(directory=ROOT / "web"), name="ui")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app:app", host="127.0.0.1", port=PORT)
