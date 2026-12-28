"""Ronda C (solo diseño, 1986-2009): presupuesto de riesgo. Misma lógica de la ronda B con refugio, pero
probando (1) escala de exposición 1.0/1.25/1.5, (2) refugio IEF o TLT, (3) empujón de reversión solo en el
S&P o en ambos índices. Regla de elección fijada ANTES de correr: mayor CAGR con caída máxima mejor que
−40 % (deja margen contra el −50 % tolerable) y peor año mejor que −30 %."""
from __future__ import annotations

import itertools
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from investigacion.base import FIN_DISENO, RESULTADOS, Costos, bono_sintetico, cargar, con_etf, metricas, tabla  # noqa: E402
from investigacion.cartera import simular  # noqa: E402
from investigacion.ronda_b import ohlc_senal, reversion_rsi, tendencia, universo  # noqa: E402


def mezcla(e: pd.Series, etfs: tuple[str, str, str]) -> pd.DataFrame:
    """Exposición e (0-3) → pesos en los ETFs 1x, 2x y 3x (dos adyacentes como máximo)."""
    e = e.clip(0, 3)
    w1 = np.where(e <= 1, e, np.where(e <= 2, 2 - e, 0.0))
    w2 = np.where(e <= 1, 0.0, np.where(e <= 2, e - 1, 3 - e))
    w3 = np.where(e <= 2, 0.0, e - 2)
    return pd.DataFrame({etfs[0]: w1, etfs[1]: w2, etfs[2]: w3}, index=e.index)


def objetivo(d, rend, spx, ndx, refugio_r, escala: float, boost: str, paso: float = 0.5) -> pd.DataFrame:
    idx = rend.index
    t_spx = tendencia((1 + spx).cumprod().reindex(idx).ffill(), 200, 0.04)
    t_ndx = tendencia((1 + ndx).cumprod().reindex(idx).ffill(), 100, 0.02)
    vol = ndx.reindex(idx).rolling(20, min_periods=20).std() * np.sqrt(252)
    calma = (vol < 0.20).astype(float)
    mr = reversion_rsi(ohlc_senal(d, "^GSPC", "SPY").reindex(idx).ffill())
    e_spx = escala * (2 * t_spx + mr)
    e_ndx = escala * t_ndx * (2 * calma + 1 * (1 - calma) + (mr if boost == "ambos" else 0))
    redondo = lambda e: (np.round(e / paso) * paso).clip(0, 3)  # noqa: E731
    w = pd.DataFrame(0.0, index=idx, columns=rend.columns)
    w[["SPY", "SSO", "UPRO"]] = 0.5 * mezcla(redondo(e_spx), ("SPY", "SSO", "UPRO")).to_numpy()
    w[["QQQ", "QLD", "TQQQ"]] = 0.5 * mezcla(redondo(e_ndx), ("QQQ", "QLD", "TQQQ")).to_numpy()
    libre = (1 - w.sum(axis=1)).clip(lower=0)
    t_ref = tendencia((1 + refugio_r).cumprod().reindex(idx).ffill(), 200, 0.0)
    w["REF"] = libre * t_ref
    w["BIL"] = libre * (1 - t_ref)
    return w.round(10)


def main():
    d = cargar()
    rend, cash, spx, ndx, _ = universo(d, sintetico_hasta="siempre")
    bonos = {"IEF": con_etf(bono_sintetico(d, 7.0, 60.0), d, "IEF"), "TLT": con_etf(bono_sintetico(d, 12.5, 200.0), d, "TLT")}
    costos = Costos(capital=1000)
    res, curvas = {}, {}
    for escala, ref, boost in itertools.product([1.0, 1.25, 1.5], ["IEF", "TLT"], ["spx", "ambos"]):
        rr = rend.copy()
        rr["REF"] = bonos[ref]
        rr = rr.loc["1986-01-01":]
        w = objetivo(d, rr, spx, ndx, bonos[ref], escala, boost)
        sim = simular(w, rr, cash, costos)
        r = sim["neto"].loc["1986-06-01":FIN_DISENO]
        k = f"escala={escala} refugio={ref} empujon={boost}"
        res[k] = metricas(r, cash, sim["ordenes"])
        curvas[k] = r
    t = tabla(res)
    pd.set_option("display.width", 250)
    print(t[["CAGR", "Vol", "Sharpe", "DD", "Calmar", "Peor_anio", "Anios_neg", "Ordenes_anio"]].to_string())
    t.to_csv(RESULTADOS / "ronda_c_diseno.csv")
    ok = t[(t.DD > -40) & (t.Peor_anio > -30)].sort_values("CAGR", ascending=False)
    print("\nElegida por la regla:", ok.index[0] if len(ok) else "ninguna")


if __name__ == "__main__":
    main()
