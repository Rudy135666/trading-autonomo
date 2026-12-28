"""Datos y herramientas de la investigación.

Reglas para no engañarnos:
- La decisión se toma con el cierre del día t y gana el rendimiento del día t+1 (orden al cierre, MOC,
  calculando la señal minutos antes). Usar el rendimiento del mismo día que se decide vería el futuro
  y el motor lo bloquea.
- Diseño: hasta 2009. Validación: 2010 en adelante, con ETFs reales. Las reglas se congelan antes de
  mirar la validación.
- Costos de IBKR Pro Tiered: 0.35 USD mínimo por orden + cuotas (~0.40) y medio diferencial.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

DATOS = Path(__file__).resolve().parent / "datos"
RESULTADOS = Path(__file__).resolve().parent / "resultados"
DIAS = 252
FIN_DISENO = "2009-12-31"


def cargar(ajustado: bool = True) -> dict[str, pd.DataFrame]:
    df = pd.read_parquet(DATOS / f"diarios_{'ajustado' if ajustado else 'crudo'}.parquet")
    salida = {}
    for t, g in df.groupby("ticker"):
        g = g.drop(columns="ticker").sort_index()
        g.index = pd.to_datetime(g.index).tz_localize(None).normalize()
        salida[t] = g[~g.index.duplicated()].astype(float)
    return salida


def efectivo(d) -> pd.Series:
    return (d["^IRX"]["Close"].ffill() / 100 / DIAS).rename("efectivo")


def total_indice(d, indice: str, etf: str, dividendo: float) -> pd.Series:
    """Rendimiento total diario: el ETF ajustado desde que existe; antes, el índice + dividendo aproximado."""
    r_idx = d[indice]["Close"].pct_change() + dividendo / DIAS
    r_etf = d[etf]["Close"].pct_change()
    inicio = r_etf.dropna().index[0]
    return pd.concat([r_idx[r_idx.index < inicio], r_etf[r_etf.index >= inicio]]).dropna().rename(etf)


def bono_sintetico(d, duracion: float, convexidad: float) -> pd.Series:
    """Bono a partir del rendimiento a 10 años (^TNX): cupón − duración × Δy + ½ convexidad × Δy²."""
    y = d["^TNX"]["Close"].ffill() / 100
    dy = y.diff()
    return (y.shift(1) / DIAS - duracion * dy + 0.5 * convexidad * dy ** 2).dropna()


def con_etf(sintetico: pd.Series, d, etf: str) -> pd.Series:
    r = d[etf]["Close"].pct_change().dropna()
    return pd.concat([sintetico[sintetico.index < r.index[0]], r]).rename(etf)


def apalancado(r: pd.Series, L: float, cash: pd.Series, gasto: float = 0.009, diferencial: float = 0.006) -> pd.Series:
    """ETF apalancado sintético (calibrado antes contra TQQQ, QLD, UPRO y SSO)."""
    e = cash.reindex(r.index).ffill().fillna(0.0)
    return (L * r - (L - 1) * (e + diferencial / DIAS) - gasto / DIAS).rename(f"{r.name}x{L:g}")


def real_o_sintetico(sintetico: pd.Series, d, etf: str) -> pd.Series:
    """Serie sintética antes de que exista el ETF real y el ETF real después."""
    return con_etf(sintetico, d, etf)


@dataclass
class Costos:
    capital: float = 1000.0
    por_orden: float = 0.40
    medio_diferencial: float = 0.0002


def backtest(pesos: pd.DataFrame, rend: pd.DataFrame, cash: pd.Series | None = None, costos: Costos | None = None,
             retraso: int = 1, cash_rinde: bool = True) -> pd.DataFrame:
    """pesos: decisión al cierre de cada día. Lo que no suma 1 queda en efectivo."""
    if retraso < 1:
        raise ValueError("retraso < 1 vería el futuro")
    costos = costos or Costos()
    rend = rend.reindex(index=pesos.index, columns=pesos.columns)
    w = pesos.shift(retraso).fillna(0.0)
    resto = 1 - w.sum(axis=1)
    e = cash.reindex(w.index).ffill().fillna(0.0) if (cash is not None and cash_rinde) else 0.0
    bruto = (w * rend.fillna(0.0)).sum(axis=1) + resto.clip(lower=0) * e
    cambio = w.diff().abs()
    cambio.iloc[0] = w.iloc[0].abs()
    ordenes = (cambio > 1e-9).sum(axis=1)
    costo = ordenes * costos.por_orden / costos.capital + cambio.sum(axis=1) * costos.medio_diferencial
    return pd.DataFrame({"neto": bruto - costo, "bruto": bruto, "ordenes": ordenes, "exposicion": w.sum(axis=1)})


def metricas(r: pd.Series, cash: pd.Series | None = None, ordenes: pd.Series | None = None) -> dict:
    r = r.dropna()
    if len(r) < 60:
        return {}
    curva = (1 + r).cumprod()
    anios = len(r) / DIAS
    cagr = curva.iloc[-1] ** (1 / anios) - 1
    exceso = r - (cash.reindex(r.index).fillna(0.0) if cash is not None else 0.0)
    dd = curva / curva.cummax() - 1
    anual = (1 + r).groupby(r.index.year).prod() - 1
    return {"desde": r.index[0].date().isoformat(), "hasta": r.index[-1].date().isoformat(),
            "CAGR": cagr, "Vol": r.std() * np.sqrt(DIAS), "Sharpe": exceso.mean() / r.std() * np.sqrt(DIAS),
            "DD": dd.min(), "Calmar": cagr / abs(dd.min()) if dd.min() < 0 else np.nan, "Peor_anio": anual.min(),
            "Anios_neg": int((anual < 0).sum()),
            "Ordenes_anio": float(ordenes.reindex(r.index).sum() / anios) if ordenes is not None else np.nan}


def tabla(res: dict[str, dict]) -> pd.DataFrame:
    t = pd.DataFrame(res).T
    for c in ("CAGR", "Vol", "DD", "Peor_anio"):
        if c in t:
            t[c] = (t[c].astype(float) * 100).round(1)
    for c in ("Sharpe", "Calmar", "Ordenes_anio"):
        if c in t:
            t[c] = t[c].astype(float).round(2)
    return t


def sma(p: pd.Series, n: int) -> pd.Series:
    return p.rolling(n, min_periods=n).mean()


def rsi(p: pd.Series, n: int = 2) -> pd.Series:
    d = p.diff()
    sube = d.clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    baja = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    return 100 - 100 / (1 + sube / baja.replace(0, np.nan))


def ibs(ohlc: pd.DataFrame) -> pd.Series:
    rango = (ohlc["High"] - ohlc["Low"]).replace(0, np.nan)
    return ((ohlc["Close"] - ohlc["Low"]) / rango).clip(0, 1)
