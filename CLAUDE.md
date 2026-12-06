# CLAUDE.md · Bot L2-S2

Istruzioni per Claude Code su questo progetto. Rispondi sempre in **italiano**. Per cosa fa il bot, leggi `LEGGIMI.md`.

## Il progetto in una riga
Bot che esegue su **Bybit Demo** la strategia BTC **LONG L2 + SHORT S2** (Keltner su candele H2 UTC) della specifica
`C:\Users\ricca\OneDrive\Apps\Strategie bot\BTCUSD_SPECIFICA_COMPLETA_EA_MQL5_LONG_L2_SHORT_S2_2026-11-22.pdf`.
È il forward test della ricerca `../Dati di analisi/Ricerca L2-S2` (report `REPORT_L2_S2.md`, `multi/REPORT_MULTI.md`,
`varianti/REPORT_VARIANTI.md`).

Monete: **BTC** (strategia della specifica) + **ETH sperimentale** (`params.SPERIMENTALI`), aggiunta il 22/11/2026
su richiesta del proprietario dopo aver visto i backtest: va giudicata separatamente da BTC (SOL e BNB provate e tolte
lo stesso giorno). Una posizione per moneta (massimo 2). Numeri attesi in `Ricerca L2-S2/varianti/btc_eth.md`. Uscite della specifica: break-even e trailing sono stati provati e **non** adottati.

## Regole del proprietario (non negoziabili)
- **Solo Bybit** (bybit.com, ambiente Demo). Niente Binance né altri exchange, nemmeno come fonte dati.
- **Risultati onesti:** prima verifica sui dati veri (API della dashboard, Bybit), poi riferisci.
- **Mai inserire chiavi API, password o token.** Il proprietario lancia da solo `python bybit_demo.py configure` e
  `python telegram_notify.py configure`.
- **Non avviare né riavviare il bot dalla shell di Claude** (l'app Claude virtualizza `%LOCALAPPDATA%`). Il proprietario
  lo avvia con un doppio clic su `Avvia_L2S2.cmd`.
- **Sottoconto Demo dedicato**, mai condiviso con Offside o Let It Run. Una sola istanza.
- **Non cambiare le regole** (`strategia.CONGELATI`, `params.SIMBOLI`, `MAX_POSIZIONI`) senza richiesta esplicita: il
  forward test deve restare uguale al backtest.

## Dati e configurazione
| Cosa | Dove |
|---|---|
| Dashboard | **8003**: http://127.0.0.1:8003 |
| Database (stato, posizioni, trade, valutazioni H2, equity) | `%LOCALAPPDATA%\TradingL2S2\l2s2.sqlite3` |
| Chiave Bybit Demo (DPAPI) e Telegram | `%LOCALAPPDATA%\TradingL2S2\` |
| Telegram | messaggi con intestazione `🟦 L2-S2` |

## Conto Bybit
- Sottoconto Demo Unified, perpetual USDT in **One-Way** (`positionIdx` 0), leva 5 (solo margine: il nozionale di ogni
  trade resta ≤ 1× capitale).
- Ingresso a mercato entro 10 minuti dalla chiusura H2 (`orderLinkId` = `l2s2-<chiusura H2 in s>-<simbolo>`, così un
  riavvio non può duplicare l'ordine), poi **stop lato server** (`trading-stop`, prezzo scambiato). Se lo stop non viene
  accettato la posizione si chiude subito.
- Uscita a tempo (12 h LONG, 16 h SHORT dalla chiusura H2 del segnale) con ordine reduce-only.
- Le posizioni non aperte dal bot non vengono toccate; su quella moneta il bot non apre altro.

## Mappa del codice
- `strategia.py`: **copia identica** di `Ricerca L2-S2/motore.py` (H2 UTC, EMA/ATR/mediana, segnali, simulatore).
  Se cambia uno, va ricopiato e rifatta la parità.
- `params.py`: monete, massimo posizioni, tempi. `dati.py`: candele M5 dal feed pubblico Bybit con cache.
- `esecuzione.py`: quantità, ordini a mercato con ritentativi sicuri, stop, PnL di chiusura.
- `motore.py`: il giro ogni 15 s (`ciclo`): stop scattati → scadenze → stop mancanti → nuova H2.
- `app.py`: database e API FastAPI. `web/index.html`: dashboard.
- `bybit_demo.py`, `bybit_credentials.py`, `telegram_notify.py`: copiati da Offside (chiavi in `TradingL2S2`).

## Verifiche
```
python test_bot.py           # Bybit finto in memoria: deve dare tutti OK
python verifica_parita.py    # segnali dal feed live = segnali del backtest
```
Per controllare il bot acceso usa `Invoke-WebRequest http://127.0.0.1:8003/api/stato`.
