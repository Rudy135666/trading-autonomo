"""El módulo en vivo del momentum del Nasdaq toma las mismas decisiones que el backtest de la investigación.

Usa las barras de 1 minuto de QQQ de investigacion/datos (no se suben a GitHub: en CI se omite)."""
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from sistema import momentum

DATOS = Path(__file__).resolve().parents[1] / "investigacion" / "datos" / "alpaca_1min_QQQ.parquet"
pytestmark = pytest.mark.skipif(not DATOS.exists(), reason="sin datos de investigación")


def test_decisiones_iguales_al_backtest():
    from investigacion.momentum_ndx import Variante, matriz_minutos, simular
    m = matriz_minutos("QQQ")
    v = Variante("x", capital=100_000, lev_max=4.0, reinvertir=False, por_accion=0.0, minimo_orden=0.0,
                 deslizamiento_accion=0.0)
    bt = simular(m, v)["bruto"]
    crudo = pd.read_parquet(DATOS)
    crudo.index = pd.to_datetime(crudo.index)
    b = crudo.rename(columns={"open": "o", "high": "h", "low": "l", "close": "c", "volume": "v", "vwap": "vw"})
    dias = [d for d in bt.index if d.year in (2019, 2022, 2025)][::7]
    revisados = 0
    for d in dias:
        hoy = d.date()
        previas = b[(b.index.date < hoy) & (b.index.date >= hoy - pd.Timedelta(days=45))]
        mo = momentum.preparar(previas, hoy, lev_max=4.0)
        hoyb = b[b.index.date == hoy]
        mo.apertura = float(hoyb["o"].iloc[0])
        unidades = 100_000 * mo.apalancamiento / mo.apertura
        pnl, pos, entrada = 0.0, 0, 0.0
        cierres = momentum.matriz_dias(hoyb, minimo=1)[0].to_numpy()[0]
        for t in momentum.DECISIONES:
            _, precio, vwap = momentum.precio_y_vwap(hoyb, t)
            nuevo = mo.decidir(t, precio, vwap)
            if nuevo != pos:
                if pos:
                    pnl += pos * unidades * (cierres[t] - entrada)
                if nuevo:
                    entrada = cierres[t]
                pos = nuevo
        if pos:
            pnl += pos * unidades * (cierres[momentum.CIERRE] - entrada)
        assert pnl / 100_000 == pytest.approx(bt.loc[d], abs=2e-6), hoy
        revisados += 1
    assert revisados > 50
