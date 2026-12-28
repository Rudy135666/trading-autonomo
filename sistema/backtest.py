"""Backtest largo (1986 en adelante) con los mismos supuestos de la investigación.

Antes de que existiera cada ETF se usa una versión sintética: índice + dividendo aproximado, ETFs
apalancados = L × rendimiento − (L−1) × (tasa de letras + 0.6 %) − 0.9 % anual de gastos, y bonos a partir
del rendimiento a 10 años. Desde que existe el ETF real se usa el real.

Costos de IBKR Pro Tiered: 0.40 USD por orden (mínimo 0.35 + cuotas) sobre un capital fijo (conservador)
más 2 pb de medio diferencial. El efectivo suelto no gana intereses (IBKR no paga en cuentas chicas).
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from sistema import estrategia
from sistema.config import UNIVERSO

DIAS = 252
DIVIDENDO_PREVIO = {"^GSPC": 0.03, "^NDX": 0.007}
APALANCADOS = {"SSO": ("SPY", 2), "UPRO": ("SPY", 3), "QLD": ("QQQ", 2), "TQQQ": ("QQQ", 3)}


@dataclass
class Costos:
    capital: float = 1000.0
    por_orden: float = 0.40
    medio_diferencial: float = 0.0002


def _empalme(sintetico: pd.Series, real: pd.Series) -> pd.Series:
    real = real.dropna()
    if real.empty:
        return sintetico
    return pd.concat([sintetico[sintetico.index < real.index[0]], real]).sort_index()


def construir(hist: dict[str, pd.DataFrame]) -> dict:
    """hist: OHLC ajustado por ticker (sistema.datos.historia_ajustada)."""
    cash = (hist["^IRX"]["Close"].ffill() / 100 / DIAS).rename("efectivo")
    r = {}
    for etf, idx in (("SPY", "^GSPC"), ("QQQ", "^NDX")):
        r_idx = hist[idx]["Close"].pct_change() + DIVIDENDO_PREVIO[idx] / DIAS
        r[etf] = _empalme(r_idx.dropna(), hist[etf]["Close"].pct_change())
    e = cash.reindex(r["SPY"].index.union(r["QQQ"].index)).ffill().fillna(0.0)
    for etf, (base, L) in APALANCADOS.items():
        b = r[base]
        sint = L * b - (L - 1) * (e.reindex(b.index).fillna(0.0) + 0.006 / DIAS) - 0.009 / DIAS
        r[etf] = _empalme(sint, hist[etf]["Close"].pct_change() if etf in hist else pd.Series(dtype=float))
    y = hist["^TNX"]["Close"].ffill() / 100
    dy = y.diff()
    r["TLT"] = _empalme((y.shift(1) / DIAS - 12.5 * dy + 0.5 * 200.0 * dy ** 2).dropna(), hist["TLT"]["Close"].pct_change())
    r["BIL"] = _empalme((cash - 0.0014 / DIAS).dropna(), hist["BIL"]["Close"].pct_change())
    rend = pd.DataFrame(r)[UNIVERSO]
    rend = rend.loc[r["SPY"].index[0]:].dropna(subset=["SPY"])
    rend = rend.loc[: min(hist["SPY"].index[-1], hist["QQQ"].index[-1])]

    # Precio de señal del S&P en escala de rendimiento total, con OHLC del índice o de SPY
    p_spx = (1 + rend["SPY"].fillna(0.0)).cumprod()
    fuente = pd.concat([hist["^GSPC"][hist["^GSPC"].index < hist["SPY"].index[0]], hist["SPY"]])[["Open", "High", "Low", "Close"]]
    fuente = fuente[~fuente.index.duplicated(keep="last")].reindex(rend.index).ffill()
    spx = fuente.mul(p_spx / fuente["Close"], axis=0)
    ndx = (1 + rend["QQQ"].fillna(0.0)).cumprod()
    tlt = (1 + rend["TLT"].fillna(0.0)).cumprod()
    return {"rend": rend, "cash": cash, "spx": spx, "ndx": ndx, "tlt": tlt}


def simular(objetivo: pd.DataFrame, rend: pd.DataFrame, costos: Costos | None = None, tolerancia: float = 0.05) -> pd.DataFrame:
    """Opera como el bot: el día t gana su rendimiento con lo que había al cierre t-1; al cierre de t se
    opera cada activo cuyo objetivo cambió o cuyo peso real se desvió más de `tolerancia`."""
    costos = costos or Costos()
    obj = objetivo.fillna(0.0)
    r = rend.reindex(index=obj.index, columns=obj.columns).fillna(0.0).to_numpy()
    o = obj.to_numpy()
    n, k = o.shape
    w, prev = np.zeros(k), np.zeros(k)
    bruto, costo, ordenes, expo = np.zeros(n), np.zeros(n), np.zeros(n), np.zeros(n)
    fijo = costos.por_orden / costos.capital
    for t in range(n):
        if t > 0:
            pr = float(w @ r[t])
            bruto[t] = pr
            w = w * (1 + r[t]) / (1 + pr)
        dif = o[t] - w
        operar = ((np.abs(o[t] - prev) > 1e-12) & (np.abs(dif) > 1e-9)) | (np.abs(dif) > tolerancia)
        if operar.any():
            ordenes[t] = operar.sum()
            costo[t] = ordenes[t] * fijo + np.abs(dif[operar]).sum() * costos.medio_diferencial
            w = np.where(operar, o[t], w)
        prev = o[t]
        expo[t] = float(np.dot(w, [1, 2, 3, 1, 2, 3, 0, 0])) if k == 8 else w.sum()
    return pd.DataFrame({"neto": bruto - costo, "bruto": bruto, "ordenes": ordenes, "exposicion": expo}, index=obj.index)


def correr(hist: dict[str, pd.DataFrame], params: dict | None = None, costos: Costos | None = None,
           desde: str = "1986-06-01") -> dict:
    b = construir(hist)
    s = estrategia.senales(b["spx"], b["ndx"], b["tlt"], params)
    w = estrategia.pesos_desde_senales(s, params)
    sim = simular(w, b["rend"], costos)
    return {"diario": sim.loc[desde:], "pesos": w.loc[desde:], "senales": s.loc[desde:], "base": b}


# ----------------------------------------------------------------------------------
# Métricas
# ----------------------------------------------------------------------------------
def metricas(r: pd.Series, cash: pd.Series | None = None, ordenes: pd.Series | None = None) -> dict:
    r = r.dropna()
    if len(r) < 20:
        return {}
    curva = (1 + r).cumprod()
    anios = len(r) / DIAS
    cagr = curva.iloc[-1] ** (1 / anios) - 1
    exceso = r - (cash.reindex(r.index).fillna(0.0) if cash is not None else 0.0)
    dd = curva / curva.cummax() - 1
    anual = (1 + r).groupby(r.index.year).prod() - 1
    return {"desde": r.index[0].date().isoformat(), "hasta": r.index[-1].date().isoformat(),
            "cagr": float(cagr), "volatilidad": float(r.std() * np.sqrt(DIAS)),
            "sharpe": float(exceso.mean() / r.std() * np.sqrt(DIAS)) if r.std() > 0 else None,
            "caida_max": float(dd.min()), "calmar": float(cagr / abs(dd.min())) if dd.min() < 0 else None,
            "peor_anio": float(anual.min()), "mejor_anio": float(anual.max()),
            "anios_negativos": int((anual < 0).sum()), "anios": int(len(anual)),
            "ordenes_anio": float(ordenes.reindex(r.index).sum() / anios) if ordenes is not None else None}


def caidas(r: pd.Series, n: int = 5) -> list[dict]:
    curva = (1 + r.fillna(0.0)).cumprod()
    dd = curva / curva.cummax() - 1
    episodios, dentro = [], False
    for t, v in dd.items():
        if v < 0 and not dentro:
            dentro, ini, mn, tmin = True, t, v, t
        elif dentro:
            if v < mn:
                mn, tmin = v, t
            if v == 0:
                episodios.append({"inicio": ini.date().isoformat(), "fondo": tmin.date().isoformat(),
                                  "recuperado": t.date().isoformat(), "caida": float(mn)})
                dentro = False
    if dentro:
        episodios.append({"inicio": ini.date().isoformat(), "fondo": tmin.date().isoformat(), "recuperado": None, "caida": float(mn)})
    return sorted(episodios, key=lambda x: x["caida"])[:n]
