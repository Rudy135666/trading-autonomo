"""Simulación de acciones en juego con datos sintéticos: corre, respeta límites y cobra comisiones."""
import numpy as np
import pandas as pd

from investigacion.datos_acciones import rasgos
from investigacion.orb import Regla, preparar, seleccionar, simular
from tests.test_datos_acciones import barras


def _datos():
    partes = []
    for i, t in enumerate(["AAA", "BBB", "CCC", "DDD"]):
        b = barras(dias=60, semilla=i)
        b["v"] *= 300
        partes.append(rasgos(t, b))
    df = pd.concat(partes, ignore_index=True)
    df["fecha"] = pd.to_datetime(df["fecha"])
    return preparar(df)


def test_seleccion_y_simulacion():
    df = _datos()
    r = Regla(n=2, capital=1000, rvol_min=0.0)
    sel = seleccionar(df, r)
    assert sel.groupby("fecha").size().max() <= 2
    assert set(sel["lado"].unique()) <= {1, -1}
    sim = simular(df, r)
    assert len(sim) == df["fecha"].nunique()
    assert (sim["exposicion"] <= 4.0 + 1e-9).all()
    assert sim["operaciones"].sum() > 0
    sin_costos = simular(df, Regla(n=2, capital=1e7, rvol_min=0.0, deslizamiento_pb=0.0))
    assert sin_costos["neto"].sum() > sim["neto"].sum() - 1   # con más capital los costos pesan menos
