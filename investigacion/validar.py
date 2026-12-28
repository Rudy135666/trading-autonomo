"""Validación (se corre una vez, con las reglas congeladas en resultados/finalistas.json):
2010-2026 con ETFs reales (SSO, UPRO, QLD, TQQQ, TLT, BIL) y costos de 1,000 USD. También el periodo
completo y una prueba de estrés ejecutando un día tarde."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from investigacion.base import RESULTADOS, Costos, bono_sintetico, cargar, con_etf, metricas, tabla  # noqa: E402
from investigacion.cartera import simular  # noqa: E402
from investigacion.ronda_b import universo  # noqa: E402
from investigacion.ronda_c import objetivo  # noqa: E402


def correr(d, fin: dict, real: bool, costos: Costos, retraso: int = 0):
    rend, cash, spx, ndx, _ = universo(d, sintetico_hasta=None if real else "siempre")
    tlt = con_etf(bono_sintetico(d, 12.5, 200.0), d, "TLT")
    rend["REF"] = tlt
    if real:
        rend["BIL"] = con_etf(rend["BIL"], d, "BIL")
    rend = rend.loc["1986-01-01":]
    w = objetivo(d, rend, spx, ndx, tlt, fin["escala"], fin["empujon"])
    if retraso:
        w = w.shift(retraso).fillna(0.0)
    return simular(w, rend, cash, costos), cash, spx, ndx, w


def main():
    fins = json.loads((RESULTADOS / "finalistas.json").read_text())
    d = cargar()
    costos = Costos(capital=1000)
    res, curvas = {}, {}
    for k in ("A", "B"):
        sim, cash, spx, ndx, w = correr(d, fins[k], real=True, costos=costos)
        for nombre, (a, b) in {"validacion 2010-03..2026": ("2010-03-01", None), "completo 1986-06..2026": ("1986-06-01", None),
                               "2016..2026": ("2016-01-01", None), "2022..2026": ("2022-01-01", None)}.items():
            r = sim["neto"].loc[a:b]
            res[f"{k} {nombre}"] = metricas(r, cash, sim["ordenes"])
        curvas[k] = sim["neto"]
        tarde, *_ = correr(d, fins[k], real=True, costos=costos, retraso=1)
        res[f"{k} validacion, un dia tarde"] = metricas(tarde["neto"].loc["2010-03-01":], cash, tarde["ordenes"])
        sint, *_ = correr(d, fins[k], real=False, costos=costos)
        res[f"{k} validacion, ETFs sinteticos"] = metricas(sint["neto"].loc["2010-03-01":], cash, sint["ordenes"])
        if k == "A":
            w.to_parquet(RESULTADOS / "pesos_A.parquet")
    for nombre, s in {"SPY": spx, "QQQ": ndx}.items():
        res[f"{nombre} comprar y mantener 2010-03..2026"] = metricas(s.loc["2010-03-01":], cash)
        res[f"{nombre} comprar y mantener 1986-06..2026"] = metricas(s.loc["1986-06-01":], cash)
    t = tabla(res)
    pd.set_option("display.width", 250)
    print(t[["desde", "hasta", "CAGR", "Vol", "Sharpe", "DD", "Calmar", "Peor_anio", "Anios_neg", "Ordenes_anio"]].to_string())
    t.to_csv(RESULTADOS / "validacion.csv")
    anual = pd.DataFrame({k: (1 + v).groupby(v.index.year).prod() - 1 for k, v in curvas.items()})
    anual["SPY"] = (1 + spx).groupby(spx.index.year).prod() - 1
    anual["QQQ"] = (1 + ndx).groupby(ndx.index.year).prod() - 1
    anual = anual.loc[1987:]
    anual.to_csv(RESULTADOS / "anual.csv")
    print((anual.loc[2008:] * 100).round(1).to_string())
    pd.DataFrame(curvas).to_parquet(RESULTADOS / "diarios_finalistas.parquet")


if __name__ == "__main__":
    main()
