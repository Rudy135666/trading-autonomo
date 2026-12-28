"""Momentum intradía del Nasdaq-100 (Zarattini, Aziz y Barbon 2024) operando QQQ directo con margen, con
acciones enteras y costos de IBKR, para 1,000 / 5,000 / 25,000 USD. Fuera de muestra: mayo 2024 en adelante."""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from investigacion.momentum_ndx import Variante, matriz_minutos, metricas, simular  # noqa: E402

RES = Path(__file__).resolve().parent / "resultados"


def main():
    m = matriz_minutos("QQQ")
    filas, diarios = [], {}
    for cap in (1000, 5000, 25000):
        for lev in (4.0, 2.0):
            v = Variante(f"QQQ lev{lev:g} cap{cap}", capital=cap, lev_max=lev, enteras=True, deslizamiento_pb=0.2)
            r = simular(m, v)
            diarios[v.nombre] = r["neto"]
            for nombre, (a, b) in {"2016-2026": (None, None), "2016-abr2024": (None, "2024-04-30"), "may2024-2026": ("2024-05-01", None)}.items():
                x = metricas(r["neto"].loc[a:b])
                filas.append({"variante": v.nombre, "periodo": nombre, **x, "ordenes_dia": round(r["ordenes"].loc[a:b].mean(), 2)})
    t = pd.DataFrame(filas)
    pd.set_option("display.width", 220)
    print(t.to_string(index=False))
    t.to_csv(RES / "momentum_ndx.csv", index=False)
    pd.DataFrame(diarios).to_parquet(RES / "momentum_ndx_diarios.parquet")


if __name__ == "__main__":
    main()
