"""Ciclo del bot L2-S2: ogni 15 secondi gestisce stop e scadenze; a ogni chiusura H2 UTC valuta i segnali.

Ordine delle operazioni in ogni giro (come nel backtest):
1. posizioni chiuse su Bybit dallo stop lato server → registrate;
2. uscite a tempo scadute (12 h LONG, 16 h SHORT) → chiusura a mercato;
3. controllo che ogni posizione abbia lo stop su Bybit;
4. nuova H2 chiusa → segnali nell'ordine di params.SIMBOLI, ingresso a mercato, stop subito dopo.
"""

import asyncio
import time
import traceback
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

import app
import dati
import esecuzione as X
import params as P
import strategia as ST
from bybit_credentials import CredentialError
from bybit_demo import DemoError, account_snapshot, saved_demo_client
from strategia import H2, ORA

C = ST.CONGELATI


def hhmm(ms):
    return time.strftime("%d/%m %H:%M", time.gmtime(ms / 1000))


def fmt(x, n=2):
    return f"{float(x):,.{n}f}".replace(",", "X").replace(".", ",").replace("X", ".")


# --- segnali -----------------------------------------------------------------------------------------

def valuta(simbolo, chiusura):
    """Indicatori e segnale della H2 che termina a `chiusura` (ms UTC, multiplo di 2 ore)."""
    m5 = dati.candele(simbolo, chiusura)
    if len(m5) == 0:
        raise dati.DatiError(f"nessuna candela per {simbolo}")
    h = ST.aggrega_h2(m5)
    ind = ST.indicatori(h, C)
    d = ST.segnali(h, ind, C)
    i = len(h["t"]) - 1
    if int(h["t"][i]) != chiusura - H2:
        return {"valida": False, "segnale": 0, "nota": "ultima H2 non disponibile"}
    f = lambda a: None if a is None or a != a else round(float(a), 8)
    e, a = ind["ema"][i], ind["atr"][i]
    return {"valida": bool(ind["valida"][i]), "barre": int(h["n"][i]), "open": f(h["O"][i]), "close": f(h["C"][i]),
            "ema": f(e), "atr": f(a), "banda_su": f(e + C.k * a), "banda_giu": f(e - C.k * a),
            "rv": f(ind["rv"][i]), "med120": f(ind["med"][i]),
            "prec_verde": bool(i > 0 and h["C"][i - 1] > h["O"][i - 1]), "segnale": int(d[i])}


def anteprima():
    ts = app.now_ms() // H2 * H2
    out = {"h2": ts, "simboli": {}}
    for s in P.SIMBOLI:
        try:
            out["simboli"][s] = valuta(s, ts)
        except dati.DatiError as e:
            out["simboli"][s] = {"errore": str(e)}
    return out


# --- ordini --------------------------------------------------------------------------------------------

def nome_dir(d):
    return "LONG" if d > 0 else "SHORT"


def apri(client, simbolo, v, ts):
    """Ingresso a mercato + stop lato server. Restituisce il testo dell'esito."""
    gest = app.posizioni()
    if simbolo in gest or X.posizione_simbolo(client, simbolo) is not None:
        return "segnale perso: posizione già aperta su questa moneta"
    if len(gest) >= P.MAX_POSIZIONI:
        return f"segnale perso: già {len(gest)} posizioni aperte (massimo {P.MAX_POSIZIONI})"
    dr = v["segnale"]
    mult = C.sl_long if dr > 0 else C.sl_short
    rischio = C.rischio_long if dr > 0 else C.rischio_short
    atr = Decimal(str(v["atr"]))
    wallet = account_snapshot(client)
    capitale = min(Decimal(wallet["usdt_wallet"] or "0"), Decimal(app.get_setting("capitale_max", str(P.CAPITALE_DEFAULT))))
    if capitale <= 0:
        return "saltato: saldo USDT nullo"
    f = X.filtri(client, simbolo)
    px = X.prezzo(client, simbolo)
    qty, ok = X.quantita(capitale, rischio, Decimal(str(mult)) * atr, px, f)
    if not ok:
        return f"saltato: quantità {qty} sotto il minimo Bybit (il rischio non viene aumentato)"
    X.imposta_leva(client, simbolo)
    link = f"{P.LINK_PREFIX}-{ts // 1000}-{simbolo}"[:36]
    st = X.invia(client, simbolo, "Buy" if dr > 0 else "Sell", qty, link)
    if not st or st["orderStatus"] != "Filled" or Decimal(st.get("cumExecQty") or "0") <= 0:
        esito = "non confermato" if not st else st["orderStatus"]
        app.add_event("alert", f"⚠️ Ingresso {nome_dir(dr)} {simbolo} non eseguito (stato {esito}). Controlla su Bybit.")
        return f"ordine non eseguito ({esito})"
    entry = Decimal(st["avgPrice"])
    qty = Decimal(st["cumExecQty"])
    sl = X.arrotonda(entry - dr * Decimal(str(mult)) * atr, f["tick"], ROUND_FLOOR if dr > 0 else ROUND_CEILING)
    p = {"simbolo": simbolo, "dir": dr, "qty": qty, "entry": entry, "sl": sl, "atr": float(atr), "t_segnale": ts,
         "t_ingresso": app.now_ms(), "scadenza": ts + (C.ore_long if dr > 0 else C.ore_short) * ORA, "link": link,
         "rischio_usdt": qty * abs(entry - sl)}
    app.apri_posizione(p)              # registrata subito: un crash qui non lascia posizioni orfane
    if not X.imposta_stop(client, simbolo, sl):
        app.add_event("alert", f"⚠️ {simbolo}: stop a {sl} non accettato da Bybit (prezzo già oltre?). Chiudo subito.")
        chiudi(client, p, "stop non impostabile")
        return "aperto e chiuso subito: stop non impostabile"
    app.add_event("trade", f"{'🟢' if dr > 0 else '🔴'} {nome_dir(dr)} {simbolo} · {qty} a {fmt(entry, 4)}\n"
                           f"Stop {fmt(sl, 4)} ({mult} ATR) · uscita a tempo {hhmm(p['scadenza'])} UTC\n"
                           f"Rischio {fmt(p['rischio_usdt'])} USDT ({rischio * 100:.2f}% di {fmt(capitale, 0)})")
    return f"aperto {nome_dir(dr)} {qty} a {entry}, stop {sl}"


def registra_chiusura(p, motivo, res):
    pnl, uscita = res if res else (None, None)
    r = app.chiudi_posizione(p, app.now_ms(), uscita, motivo, pnl)
    icona = "⚪" if pnl is None else ("✅" if pnl > 0 else "❌")
    testo_pnl = "PnL non ancora disponibile da Bybit" if pnl is None else \
        f"PnL {'+' if pnl > 0 else ''}{fmt(pnl)} USDT ({r:+.2f} R)"
    app.add_event("trade", f"{icona} Chiuso {nome_dir(p['dir'])} {p['simbolo']} · {motivo}\n"
                           f"Ingresso {fmt(p['entry'], 4)} → uscita {'—' if uscita is None else fmt(uscita, 4)} · {testo_pnl}")


def chiudi(client, p, motivo):
    """Chiusura reduce-only a mercato. True se la posizione risulta chiusa."""
    pos = X.posizione_simbolo(client, p["simbolo"])
    if pos is None:
        registra_chiusura(p, "stop (lato Bybit)", X.pnl_chiusura(client, p["simbolo"], p["t_ingresso"]))
        return True
    if (pos["side"] == "Buy") != (int(p["dir"]) > 0):
        app.add_event("alert", f"⚠️ {p['simbolo']}: la posizione su Bybit è nel verso opposto a quella del bot. Non la tocco.")
        return False
    link = f"{P.LINK_PREFIX}-{p['simbolo']}-x-{app.now_ms() // 1000}"[:36]
    st = X.invia(client, p["simbolo"], "Sell" if int(p["dir"]) > 0 else "Buy", Decimal(pos["size"]), link, reduce=True)
    if not st or st["orderStatus"] != "Filled":
        app.add_event("alert", f"⚠️ Chiusura {p['simbolo']} ({motivo}) non confermata: riprovo tra 15 secondi.")
        return False
    registra_chiusura(p, motivo, X.pnl_chiusura(client, p["simbolo"], p["t_ingresso"], order_id=st.get("orderId")))
    return True


def chiudi_tutte(motivo, client=None):
    client = client or saved_demo_client()
    esiti = []
    for s, p in app.posizioni().items():
        esiti.append(f"• {s}: {'chiusa' if chiudi(client, p, motivo) else 'NON chiusa, controlla su Bybit'}")
    return esiti or ["nessuna posizione del bot aperta"]


# --- giro --------------------------------------------------------------------------------------------

def gestisci_aperte(client, now):
    pos = X.posizioni_bybit(client)
    gest = app.posizioni()
    for s in pos:
        if s in P.SIMBOLI and s not in gest and app.get_setting(f"avvisato:{s}") != pos[s].get("createdTime"):
            app.set_setting(f"avvisato:{s}", pos[s].get("createdTime"))
            app.add_event("alert", f"⚠️ Su {s} c'è una posizione che il bot non ha registrato (aperta a mano o ingresso "
                                   "interrotto). Non la gestisco e non apro altro su questa moneta: chiudila o gestiscila tu.")
    for s, p in gest.items():
        p = {**p, "dir": int(p["dir"]), "qty": Decimal(p["qty"]), "entry": Decimal(p["entry"]), "sl": Decimal(p["sl"]),
             "rischio_usdt": Decimal(p["rischio_usdt"])}
        if s not in pos:
            registra_chiusura(p, "stop (lato Bybit)", X.pnl_chiusura(client, s, p["t_ingresso"]))
        elif now >= p["scadenza"]:
            chiudi(client, p, f"uscita a tempo ({C.ore_long if p['dir'] > 0 else C.ore_short} h)")
        elif not pos[s].get("stopLoss") or Decimal(pos[s]["stopLoss"] or "0") == 0:
            ok = X.imposta_stop(client, s, p["sl"])
            app.add_event("alert", f"{'🔧' if ok else '⚠️'} {s}: stop mancante su Bybit, "
                                   f"{'reimpostato' if ok else 'NON reimpostato'} a {p['sl']}.")


def elabora_h2(client, ts, armato):
    fatti = app.valutazioni_di(ts)
    errori = 0
    righe = []
    for s in P.SIMBOLI:
        if s in fatti:
            continue
        try:
            v = valuta(s, ts)
        except dati.DatiError as e:
            errori += 1
            app.strategy_heartbeat(f"Dati {s} non disponibili ({e}): riprovo.")
            continue
        if not v.get("valida"):
            v["azione"] = "H2 incompleta: nessun segnale"
        elif v["segnale"] == 0:
            v["azione"] = "nessun segnale"
        elif not armato:
            v["azione"] = "segnale ignorato: strategia in pausa"
        else:
            try:
                v["azione"] = apri(client, s, v, ts)
            except DemoError as e:
                v["azione"] = f"errore Bybit: {e}"
                app.add_event("alert", f"⚠️ Ingresso {nome_dir(v['segnale'])} {s} non riuscito: {e}")
        if v.get("segnale"):
            righe.append(f"{s} {nome_dir(v['segnale'])}: {v['azione']}")
        app.salva_valutazione(ts, s, v)
    if errori == 0:
        app.set_setting("ultima_h2", ts)
        if righe:
            app.add_event("run", f"📊 H2 chiusa alle {hhmm(ts)} UTC · segnali:\n" + "\n".join(righe))
    return errori


def ciclo(client, now):
    armato = bool(app.strategy_armed_since())
    gestisci_aperte(client, now)
    ts = now // H2 * H2
    ultima = int(app.get_setting("ultima_h2", "0"))
    if ts <= ultima or now < ts + P.RITARDO_S * 1000:
        return "In attesa della prossima chiusura H2 (" + hhmm(ts + H2) + " UTC)."
    if now - ts > P.FINESTRA_INGRESSO_S * 1000:
        app.set_setting("ultima_h2", ts)
        if armato and ultima:
            app.add_event("alert", f"⏭️ H2 delle {hhmm(ts)} UTC non elaborata entro 10 minuti (bot fermo o dati assenti): "
                                   "eventuali segnali persi, come previsto dalla specifica.")
        return "H2 saltata: troppo tardi per entrare."
    errori = elabora_h2(client, ts, armato)
    return f"H2 delle {hhmm(ts)} elaborata." if errori == 0 else f"H2 delle {hhmm(ts)}: dati mancanti per {errori} monete, riprovo."


async def run_strategy(shutdown):
    ultimo_msg = None
    problema_dal = None
    while not shutdown.is_set():
        try:
            now = app.now_ms()
            client = saved_demo_client()
            msg = await asyncio.to_thread(ciclo, client, now)
            if not app.strategy_armed_since():
                msg = "Strategia in pausa: nessun nuovo ingresso (posizioni aperte gestite). " + msg
            if now // 60_000 % 15 == 0:
                await asyncio.to_thread(app.registra_equity)
            if problema_dal is not None:
                app.add_event("alert", f"✅ Accesso a Bybit ripristinato dopo {(app.now_ms() - problema_dal) // 60_000} min.")
                problema_dal = None
                ultimo_msg = None
        except (DemoError, CredentialError, dati.DatiError, OSError, KeyError, ValueError, ArithmeticError) as e:
            msg = f"Errore: {e}. Riprovo tra 15 secondi."
            if problema_dal is None:
                problema_dal = app.now_ms()
            if str(e) != ultimo_msg:
                app.add_event("alert", f"⚠️ {msg}")
                ultimo_msg = str(e)
            traceback.print_exc()
        app.strategy_heartbeat(msg)
        try:
            await asyncio.wait_for(shutdown.wait(), timeout=15)
        except asyncio.TimeoutError:
            pass
