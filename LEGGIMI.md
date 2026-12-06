# Bot L2-S2 · LEGGIMI

## In breve
- **Monete:** BTC, più ETH come **sperimentale** (aggiunta dopo aver visto i backtest; in dashboard ha l'etichetta
  gialla e un riepilogo separato).
- **Cosa fa:** ogni 2 ore (00:00, 02:00, … UTC) guarda l'ultima candela da 2 ore di ciascuna moneta.
  - **LONG** se il prezzo chiude sopra la media EMA20 + 2,5 ATR **e** la volatilità è più alta del solito.
  - **SHORT** se chiude sotto EMA20 − 2,5 ATR con una candela rossa dopo una verde.
- **Ogni trade:** rischio 0,5% del saldo, stop subito su Bybit (1,25 ATR per i LONG, 1,5 ATR per gli SHORT),
  nessun take profit. Si esce dopo 12 ore (LONG) o 16 ore (SHORT) se lo stop non è scattato prima.
- **Limiti:** una posizione per moneta (al massimo 2 insieme). Un segnale che arriva mentre la moneta è già impegnata
  si perde: non viene recuperato dopo. Niente break-even né trailing (provati, non migliorano).
- **Dove:** Bybit **Demo**, in un sottoconto dedicato. Dashboard su http://127.0.0.1:8003.
- **Cosa aspettarsi:**
  - solo BTC (2018–2026): circa 45 trade l'anno, +5,7% annuo, drawdown −5%;
  - BTC + ETH (2021–2026): circa 82 trade l'anno, +7,7% annuo, drawdown −11,4%. Sono numeri ottimisti, perché ETH è
    stata scelta dopo aver visto i risultati.
  - Meno della metà dei trade vince: il risultato dipende da pochi trade molto buoni. Anni piatti sono normali.

## Primo avvio
1. Su Bybit crea un **sottoconto Demo nuovo**, in modalità **One-Way**, con una chiave API (lettura + trading derivati).
2. In questa cartella apri PowerShell e lancia tu:
   ```
   python bybit_demo.py configure
   ```
   Facoltativo, per le notifiche sul telefono: `python telegram_notify.py configure`.
3. Doppio clic su `Avvia_L2S2.cmd`. Il bot parte **in pausa**.
4. Apri http://127.0.0.1:8003, controlla con "Anteprima segnali" che legga i dati, poi premi **Attiva strategia**.

## Comandi della dashboard
- **Attiva / Metti in pausa:** in pausa non apre nuovi trade, ma continua a gestire stop e uscite di quelli aperti.
- **Capitale massimo:** tetto del saldo usato per calcolare il rischio.
- **Chiudi tutto e pausa:** chiude a mercato le posizioni del bot.

## Se il PC si spegne
Lo stop resta su Bybit e protegge la posizione. Al riavvio il bot riprende le uscite a tempo scadute. Non recupera i
segnali delle candele chiuse più di 10 minuti prima: entrare in ritardo darebbe un trade diverso da quello del backtest.
