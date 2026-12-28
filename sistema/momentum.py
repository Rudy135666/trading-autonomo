"""Momentum intradía del Nasdaq-100 sobre QQQ (Zarattini, Aziz y Barbon, 2024), con largos y cortos.

- Zona de ruido: para cada minuto, sigma = promedio de |precio/apertura − 1| a esa hora en los 14 días
  previos. Límite superior = max(apertura, cierre de ayer) × (1 + sigma); inferior = min(...) × (1 − sigma).
- Decide a las 10:00, 10:30, ..., 15:30: arriba del superior → largo; abajo del inferior → corto.
- Salida: el largo sale si el precio cae abajo de max(superior, VWAP); el corto si sube arriba de
  min(inferior, VWAP). Todo se cierra al cierre (orden MOC). Nunca queda posición de noche.
- Tamaño: capital × min(apalancamiento máximo, 2 % / volatilidad diaria de 14 días) en acciones enteras.

Idéntico a investigacion/momentum_ndx.py (lo verifica tests/test_intradia.py).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date

import numpy as np
import pandas as pd

MINUTOS = 390
DECISIONES = list(range(29, 360, 30))      # cierre de la barra de 9:59, 10:29, ..., 15:29 → decide 10:00 ... 15:30
CIERRE = MINUTOS - 1


def minuto_del_dia(idx: pd.DatetimeIndex) -> np.ndarray:
    return (idx.hour - 9) * 60 + idx.minute - 30


def matriz_dias(barras: pd.DataFrame, minimo: int = 300) -> tuple[pd.DataFrame, pd.Series] | None:
    """Barras de 1 minuto (índice NY; columnas o, c) → cierres días × 390 (días con ≥ `minimo` barras)."""
    if barras is None or barras.empty:
        return None
    df = barras.copy()
    df["dia"] = df.index.date
    df["m"] = minuto_del_dia(df.index)
    df = df[(df["m"] >= 0) & (df["m"] < MINUTOS)]
    n = df.groupby("dia").size()
    df = df[df["dia"].isin(n[n >= minimo].index)]
    if df.empty:
        return None
    cierre = df.pivot(index="dia", columns="m", values="c").reindex(columns=range(MINUTOS)).ffill(axis=1)
    apertura = df.pivot(index="dia", columns="m", values="o").reindex(columns=range(MINUTOS)).bfill(axis=1)[0]
    return cierre, apertura


@dataclass
class Momentum:
    fecha: date
    sigma: np.ndarray
    cierre_previo: float
    vol_diaria: float
    lev_max: float = 4.0
    vol_objetivo: float = 0.02
    cortos: bool = True
    apertura: float | None = None
    posicion: int = 0
    historial: list = field(default_factory=list)

    @property
    def apalancamiento(self) -> float:
        return float(min(self.lev_max, self.vol_objetivo / self.vol_diaria)) if self.vol_diaria > 0 else 0.0

    def limites(self, t: int) -> tuple[float, float]:
        arriba = max(self.apertura, self.cierre_previo) * (1 + self.sigma[t])
        abajo = min(self.apertura, self.cierre_previo) * (1 - self.sigma[t])
        return arriba, abajo

    def decidir(self, t: int, precio: float, vwap: float) -> int:
        if self.apertura is None:
            raise RuntimeError("falta la apertura del día")
        arriba, abajo = self.limites(t)
        nuevo = self.posicion
        if self.posicion == 1 and precio < max(arriba, vwap):
            nuevo = 0
        elif self.posicion == -1 and precio > min(abajo, vwap):
            nuevo = 0
        if nuevo == 0:
            if precio > arriba:
                nuevo = 1
            elif precio < abajo and self.cortos:
                nuevo = -1
        self.historial.append({"t": t, "precio": round(precio, 4), "vwap": round(vwap, 4), "arriba": round(arriba, 4),
                               "abajo": round(abajo, 4), "antes": self.posicion, "despues": nuevo})
        self.posicion = nuevo
        return nuevo

    def acciones(self, capital: float) -> int:
        """Acciones de QQQ (enteras) para la exposición del día; se fija con la apertura."""
        return int(math.floor(capital * self.apalancamiento / self.apertura)) if self.apertura else 0


def preparar(barras_previas: pd.DataFrame, hoy: date, **kw) -> Momentum:
    """Contexto de la sesión `hoy` con barras de 1 minuto de QQQ de los días ANTERIORES (≥ 15 días completos)."""
    m = matriz_dias(barras_previas[barras_previas.index.date < hoy])
    if m is None or len(m[0]) < 15:
        raise ValueError("se necesitan al menos 15 días completos de barras de 1 minuto de QQQ")
    cierre, apertura = m
    c = cierre.to_numpy()
    mov = np.abs(c / apertura.to_numpy()[:, None] - 1)
    sigma = mov[-14:].mean(axis=0)
    cd = pd.Series(c[:, CIERRE])
    return Momentum(fecha=hoy, sigma=sigma, cierre_previo=float(c[-1, CIERRE]),
                    vol_diaria=float(cd.pct_change().iloc[-14:].std()), **kw)


def precio_y_vwap(barras_hoy: pd.DataFrame, t: int) -> tuple[float, float, float]:
    """(apertura, precio al cierre del minuto t, VWAP acumulado) con las barras de hoy (columnas o, c, v, vw)."""
    m = minuto_del_dia(barras_hoy.index)
    df = barras_hoy[(m >= 0) & (m <= t)]
    if df.empty:
        raise ValueError("no hay barras de hoy")
    vw = df["vw"].fillna(df["c"]) if "vw" in df else df["c"]
    v = df["v"].fillna(0.0)
    vwap = float((vw * v).sum() / v.sum()) if v.sum() > 0 else float(df["c"].iloc[-1])
    return float(df["o"].iloc[0]), float(df["c"].iloc[-1]), vwap
