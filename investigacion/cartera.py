"""Simulador de cartera que opera como lo hará el bot: pesos objetivo al cierre, tolerancia de
desviación, órdenes contadas una por activo y costo fijo sobre un capital constante (conservador)."""
from __future__ import annotations

import numpy as np
import pandas as pd

from investigacion.base import Costos


def simular(objetivo: pd.DataFrame, rend: pd.DataFrame, cash: pd.Series | None = None, costos: Costos | None = None,
            tolerancia: float = 0.05, cash_rinde: bool = False) -> pd.DataFrame:
    """objetivo: fracción del capital total por activo decidida al cierre de cada día.

    El día t primero gana el rendimiento de t con lo que se tenía desde el cierre t-1; al cierre de t se
    opera cada activo cuyo objetivo cambió o cuyo peso real se desvió más de `tolerancia`.
    """
    costos = costos or Costos()
    obj = objetivo.fillna(0.0)
    r = rend.reindex(index=obj.index, columns=obj.columns).fillna(0.0).to_numpy()
    o = obj.to_numpy()
    c = (cash.reindex(obj.index).ffill().fillna(0.0).to_numpy() if (cash is not None and cash_rinde)
         else np.zeros(len(obj)))
    n, k = o.shape
    w = np.zeros(k)
    prev = np.zeros(k)
    bruto = np.zeros(n)
    costo = np.zeros(n)
    ordenes = np.zeros(n)
    expo = np.zeros(n)
    fijo = costos.por_orden / costos.capital
    for t in range(n):
        if t > 0:
            pr = float(w @ r[t]) + max(0.0, 1 - w.sum()) * c[t]
            bruto[t] = pr
            w = w * (1 + r[t]) / (1 + pr)
        dif = o[t] - w
        operar = (np.abs(o[t] - prev) > 1e-12) & (np.abs(dif) > 1e-9) | (np.abs(dif) > tolerancia)
        if operar.any():
            ordenes[t] = operar.sum()
            costo[t] = ordenes[t] * fijo + np.abs(dif[operar]).sum() * costos.medio_diferencial
            w = np.where(operar, o[t], w)
        prev = o[t]
        expo[t] = w.sum()
    return pd.DataFrame({"neto": bruto - costo, "bruto": bruto, "ordenes": ordenes, "exposicion": expo}, index=obj.index)
