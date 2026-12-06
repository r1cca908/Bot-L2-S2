"""Parità segnali bot ↔ backtest: il bot scarica le candele dal feed pubblico Bybit come farebbe dal vivo e calcola
EMA/ATR/mediana/segnali su una finestra di STORIA_H2; il backtest li calcola sull'intera storia salvata in
Ricerca L2-S2. Sulle H2 in comune segnali e indicatori devono coincidere.  python verifica_parita.py"""

import sys
from pathlib import Path

import numpy as np

import dati
import params as P
import strategia as ST
from strategia import H2

RICERCA = Path(__file__).resolve().parent.parent / "Dati di analisi" / "Ricerca L2-S2"
FILE = {"BTCUSDT": RICERCA / "dati" / "m5.npy"}
FILE.update({p.name.split("_")[0]: p for p in (RICERCA / "multi" / "dati").glob("*_m5.npy")})


def segnali_completi(m5):
    h = ST.aggrega_h2(m5)
    ind = ST.indicatori(h)
    return h, ind, ST.segnali(h, ind)


def main():
    simboli = [s for s in P.SIMBOLI if s in FILE] or ["BTCUSDT"]
    errori = 0
    for s in simboli:
        ref = np.load(FILE[s])
        fine = int(ref[-1, 0]) // H2 * H2              # ultima chiusura H2 completa nei dati salvati
        live = dati.candele(s, fine)
        hb, ib, db = segnali_completi(ref)
        hl, il, dl = segnali_completi(live)
        comuni = np.intersect1d(hb["t"], hl["t"][P.STORIA_H2 // 4:])   # salta il riscaldamento della finestra live
        ib_i = np.searchsorted(hb["t"], comuni); il_i = np.searchsorted(hl["t"], comuni)
        diff_seg = int((db[ib_i] != dl[il_i]).sum())
        err_atr = float(np.nanmax(np.abs(ib["atr"][ib_i] / il["atr"][il_i] - 1)))
        err_ema = float(np.nanmax(np.abs(ib["ema"][ib_i] / il["ema"][il_i] - 1)))
        prezzi_diversi = int((hb["C"][ib_i] != hl["C"][il_i]).sum())
        n_seg = int((db[ib_i] != 0).sum())
        esito = diff_seg == 0 and prezzi_diversi == 0 and err_atr < 1e-6 and err_ema < 1e-9
        errori += not esito
        print(f"{'OK  ' if esito else 'FAIL'} {s}: {len(comuni)} H2 in comune, {n_seg} segnali nel backtest, "
              f"segnali diversi {diff_seg}, close diversi {prezzi_diversi}, scarto max ATR {err_atr:.1e}, EMA {err_ema:.1e}")
    return 1 if errori else 0


if __name__ == "__main__":
    sys.exit(main())
