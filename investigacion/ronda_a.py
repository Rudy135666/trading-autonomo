"""Ronda A (solo periodo de diseño, 1986-2009): reversión a la media en índices.

Reglas estándar de la literatura (IBS, RSI de 2 días, mínimo de 5 días), con y sin filtro de tendencia,
y varias salidas. Se mide sin apalancar para ver si la ventaja existe; luego con 2x y 3x sintéticos.
"""
from __future__ import annotations

import itertools
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from investigacion.base import (FIN_DISENO, RESULTADOS, Costos, apalancado, backtest, cargar, efectivo, ibs,  # noqa: E402
                                metricas, rsi, sma, tabla, total_indice)


def reversion(ohlc: pd.DataFrame, entrada: str, salida: str, filtro: str, max_dias: int) -> pd.Series:
    c, h = ohlc["Close"], ohlc["High"]
    i, r2 = ibs(ohlc), rsi(c, 2)
    ent = {"ibs20": i < 0.2, "rsi10": r2 < 10, "min5": c < c.shift(1).rolling(5).min(),
           "ibs25_baja": (i < 0.25) & (c < c.shift(1))}[entrada]
    sal = {"sobre_max_ayer": c > h.shift(1), "rsi70": r2 > 70, "ibs80": i > 0.8, "sobre_sma5": c > sma(c, 5)}[salida]
    filt = {"sin": pd.Series(True, index=c.index), "sma200": c > sma(c, 200)}[filtro]
    ent = (ent & filt).to_numpy()
    sal = sal.to_numpy()
    pos = np.zeros(len(c))
    dentro, dias = False, 0
    for t in range(len(c)):
        if dentro:
            dias += 1
            if (sal[t] or dias >= max_dias) and not ent[t]:
                dentro = False
        elif ent[t]:
            dentro, dias = True, 0
        pos[t] = 1.0 if dentro else 0.0
    return pd.Series(pos, index=c.index)


def main():
    d = cargar()
    cash = efectivo(d)
    rend = {"NDX": total_indice(d, "^NDX", "QQQ", 0.007), "SPX": total_indice(d, "^GSPC", "SPY", 0.03)}
    ohlc = {"NDX": d["^NDX"], "SPX": d["^GSPC"]}
    filas = []
    costos = Costos(capital=1000)
    for idx in ("NDX", "SPX"):
        o = ohlc[idx].loc[:FIN_DISENO]
        r = rend[idx].loc[:FIN_DISENO]
        inicio = "1987-01-01" if idx == "NDX" else "1986-01-01"
        for e, s, f, m in itertools.product(["ibs20", "rsi10", "min5", "ibs25_baja"],
                                             ["sobre_max_ayer", "rsi70", "ibs80", "sobre_sma5"],
                                             ["sin", "sma200"], [5, 10]):
            pos = reversion(o, e, s, f, m).loc[inicio:]
            for L in (1, 2, 3):
                rr = r if L == 1 else apalancado(r, L, cash)
                bt = backtest(pos.to_frame("x"), rr.to_frame("x"), cash, costos, cash_rinde=False)
                mt = metricas(bt["neto"], cash, bt["ordenes"])
                filas.append({"indice": idx, "entrada": e, "salida": s, "filtro": f, "max_dias": m, "L": L,
                              "exposicion": pos.mean(), **mt})
        bh = metricas(r.loc[inicio:], cash)
        filas.append({"indice": idx, "entrada": "comprar_y_mantener", "L": 1, "exposicion": 1.0, **bh})
    t = pd.DataFrame(filas)
    RESULTADOS.mkdir(exist_ok=True)
    t.to_csv(RESULTADOS / "ronda_a_diseno.csv", index=False)
    pd.set_option("display.width", 220)
    for idx in ("NDX", "SPX"):
        x = t[(t.indice == idx) & (t.L == 1)].sort_values("Sharpe", ascending=False)
        print(f"\n=== {idx} sin apalancar, 1986/87-2009 (mejores 15 por Sharpe) ===")
        print(tabla(x.set_index(["entrada", "salida", "filtro", "max_dias"])[["exposicion", "CAGR", "Vol", "Sharpe", "DD", "Peor_anio", "Ordenes_anio"]].head(15).to_dict("index")))
        print(t[(t.indice == idx) & (t.entrada == "comprar_y_mantener")][["CAGR", "Sharpe", "DD"]])


if __name__ == "__main__":
    main()
