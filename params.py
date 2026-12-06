"""Parametri del bot L2-S2. Le regole della strategia stanno in strategia.CONGELATI e non si toccano:
il forward test deve restare identico al backtest (Ricerca L2-S2)."""

# Monete in ordine di precedenza (a parità di orario si apre prima la moneta più in alto).
# BTC è la strategia della specifica. ETH è SPERIMENTALE: aggiunta su richiesta del proprietario il 22/11/2026 dopo
# che il paniere di 9 altcoin era stato bocciato (Ricerca L2-S2/multi/REPORT_MULTI.md); scelta dopo aver visto i
# risultati, va giudicata a parte nel forward test. SOL e BNB sono state tolte lo stesso giorno.
SIMBOLI = ["BTCUSDT", "ETHUSDT"]
SPERIMENTALI = {"ETHUSDT"}

MAX_POSIZIONI = 2              # una posizione per moneta
CAPITALE_DEFAULT = 10_000      # USDT usati al massimo per il calcolo del rischio (modificabile dalla dashboard)
LEVA = 5                       # solo margine: il nozionale di ogni trade resta ≤ 1× capitale
STORIA_H2 = 1000               # H2 di storia scaricate per gli indicatori (EMA/ATR convergono, mediana 120)
RITARDO_S = 15                 # secondi dopo la chiusura H2 prima di leggere le candele
FINESTRA_INGRESSO_S = 600      # oltre 10 minuti dalla chiusura H2 il segnale è scaduto: niente ingresso tardivo
LINK_PREFIX = "l2s2"
