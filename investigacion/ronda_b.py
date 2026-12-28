"""Ronda B (solo diseño, 1986-2009): combinar tendencia (F5 congelada en la investigación anterior) con
reversión a la media del S&P 500 y un refugio en bonos.

Piezas (decisión al cierre, orden al cierre):
- Tendencia S&P 500: SMA 200 con banda 4 % (F1). Tendencia Nasdaq-100: SMA 100, banda 2 %, baja a 1x si la
  volatilidad de 20 días ≥ 20 % (F4).
- Reversión S&P 500 (Connors): RSI(2) < 10 con el precio arriba de su SMA 200; sale al cerrar arriba del
  máximo de ayer o a los 10 días. Se usa como "empujón": la exposición al S&P sube 1x mientras dura.
- Fuera de tendencia: efectivo sin intereses, letras (BIL) o bonos a 7-10 años (IEF) si van en tendencia.
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from investigacion.base import (FIN_DISENO, RESULTADOS, Costos, apalancado, bono_sintetico, cargar, con_etf,  # noqa: E402
                                efectivo, metricas, rsi, sma, tabla, total_indice)
from investigacion.cartera import simular  # noqa: E402


def tendencia(precio: pd.Series, n: int, banda: float) -> pd.Series:
    s = sma(precio, n)
    e = pd.Series(np.nan, index=precio.index)
    e[precio > s * (1 + banda)] = 1.0
    e[precio < s * (1 - banda)] = 0.0
    e[s.isna()] = 0.0
    return e.ffill().fillna(0.0)


def reversion_rsi(ohlc: pd.DataFrame, umbral: float = 10, n_filtro: int = 200, max_dias: int = 10) -> pd.Series:
    c, h = ohlc["Close"], ohlc["High"]
    ent = ((rsi(c, 2) < umbral) & (c > sma(c, n_filtro))).to_numpy()
    sal = (c > h.shift(1)).to_numpy()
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


def ohlc_senal(d, indice: str, etf: str) -> pd.DataFrame:
    """OHLC del índice antes de que exista el ETF y del ETF (ajustado) después."""
    e = d[etf][["Open", "High", "Low", "Close"]]
    i = d[indice][["Open", "High", "Low", "Close"]]
    return pd.concat([i[i.index < e.index[0]], e])


def universo(d, sintetico_hasta: str | None = None):
    """Rendimientos diarios de los instrumentos. Con sintetico_hasta=None, ETF real cuando existe."""
    cash = efectivo(d)
    spx = total_indice(d, "^GSPC", "SPY", 0.03)
    ndx = total_indice(d, "^NDX", "QQQ", 0.007)
    ief = con_etf(bono_sintetico(d, 7.0, 60.0), d, "IEF")
    sint = {"SPY": spx, "SSO": apalancado(spx, 2, cash), "UPRO": apalancado(spx, 3, cash),
            "QQQ": ndx, "QLD": apalancado(ndx, 2, cash), "TQQQ": apalancado(ndx, 3, cash),
            "IEF": ief, "BIL": cash - 0.0014 / 252}
    rend = {}
    for k, s in sint.items():
        if k in ("SPY", "QQQ", "IEF", "BIL") or sintetico_hasta == "siempre":
            rend[k] = s
        else:
            rend[k] = con_etf(s, d, k)
    return pd.DataFrame(rend), cash, spx, ndx, ief


def pesos(d, rend, spx, ndx, ief, empujon: bool, refugio: str, peso_spx: float = 0.5) -> pd.DataFrame:
    idx = rend.index
    p_spx = (1 + spx).cumprod().reindex(idx).ffill()
    p_ndx = (1 + ndx).cumprod().reindex(idx).ffill()
    t_spx = tendencia(p_spx, 200, 0.04)
    t_ndx = tendencia(p_ndx, 100, 0.02)
    vol = ndx.reindex(idx).rolling(20, min_periods=20).std() * np.sqrt(252)
    calma = (vol < 0.20).astype(float)
    mr = reversion_rsi(ohlc_senal(d, "^GSPC", "SPY").reindex(idx).ffill()) if empujon else pd.Series(0.0, index=idx)
    e_spx = (2 * t_spx + mr).clip(upper=3)
    w = pd.DataFrame(0.0, index=idx, columns=rend.columns)
    a, b = peso_spx, 1 - peso_spx
    w["SPY"] = a * (e_spx == 1)
    w["SSO"] = a * (e_spx == 2)
    w["UPRO"] = a * (e_spx == 3)
    w["QLD"] = b * t_ndx * calma
    w["QQQ"] = b * t_ndx * (1 - calma)
    libre = 1 - w.sum(axis=1)
    if refugio == "bil":
        w["BIL"] = libre
    elif refugio == "ief":
        t_ief = tendencia((1 + ief).cumprod().reindex(idx).ffill(), 200, 0.0)
        w["IEF"] = libre * t_ief
        w["BIL"] = libre * (1 - t_ief)
    return w.round(10)


def main():
    d = cargar()
    rend, cash, spx, ndx, ief = universo(d, sintetico_hasta="siempre")
    rend = rend.loc["1986-01-01":]
    costos = Costos(capital=1000)
    res, curvas = {}, {}
    for empujon in (False, True):
        for refugio in ("cero", "bil", "ief"):
            w = pesos(d, rend, spx, ndx, ief, empujon, refugio)
            sim = simular(w, rend, cash, costos)
            r = sim["neto"].loc["1986-06-01":FIN_DISENO]
            nombre = f"{'tendencia+reversion' if empujon else 'tendencia'} | refugio={refugio}"
            res[nombre] = {**metricas(r, cash, sim["ordenes"]), "expo_media": sim["exposicion"].loc[r.index].mean()}
            curvas[nombre] = r
    res["SPY comprar y mantener"] = metricas(spx.loc["1986-06-01":FIN_DISENO], cash)
    res["QQQ comprar y mantener"] = metricas(ndx.loc["1986-06-01":FIN_DISENO], cash)
    pd.set_option("display.width", 250)
    t = tabla(res)
    print(t[["CAGR", "Vol", "Sharpe", "DD", "Calmar", "Peor_anio", "Anios_neg", "Ordenes_anio"]].to_string())
    t.to_csv(RESULTADOS / "ronda_b_diseno.csv")
    anual = pd.DataFrame({k: (1 + v).groupby(v.index.year).prod() - 1 for k, v in curvas.items()})
    print((anual * 100).round(1).to_string())


if __name__ == "__main__":
    main()
