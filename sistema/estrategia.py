"""Reglas de la estrategia. Funciones puras: las usan igual el backtest, el bot y el dashboard.

Decisión con el precio de cada día (en vivo: el de las 15:40) y orden al cierre del mismo día.

1. Tendencia S&P 500: precio total (SPY ajustado) contra su SMA 200 con banda de 4 %: entra al pasar
   SMA×1.04, sale al caer bajo SMA×0.96; en medio conserva el estado anterior.
2. Tendencia Nasdaq-100: lo mismo con SMA 100 y banda de 2 %. Exposición 2x si la volatilidad de 20 días
   es menor a 20 % anual; si no, 1x.
3. Reversión a la media: RSI(2) del S&P < 10 con el S&P arriba de su SMA 200 → +1x al S&P y al Nasdaq
   (si su tendencia está activa) hasta que el S&P cierre arriba del máximo de ayer o pasen 10 días.
4. Lo que no está en acciones: TLT si TLT está arriba de su SMA 200; si no, BIL.
5. 50 % S&P / 50 % Nasdaq. La exposición se redondea a 0.5x y se arma con los ETFs 1x/2x/3x adyacentes
   (por ejemplo 2.5x = mitad SSO, mitad UPRO).
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from sistema.config import PARAMS, UNIVERSO


def sma(p: pd.Series, n: int) -> pd.Series:
    return p.rolling(n, min_periods=n).mean()


def rsi(p: pd.Series, n: int = 2) -> pd.Series:
    d = p.diff()
    sube = d.clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    baja = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    return 100 - 100 / (1 + sube / baja.replace(0, np.nan))


def tendencia(precio: pd.Series, n: int, banda: float) -> pd.Series:
    s = sma(precio, n)
    e = pd.Series(np.nan, index=precio.index)
    e[precio > s * (1 + banda)] = 1.0
    e[precio < s * (1 - banda)] = 0.0
    e[s.isna()] = 0.0
    return e.ffill().fillna(0.0)


def reversion(close: pd.Series, high: pd.Series, umbral: float, n_filtro: int, max_dias: int) -> pd.Series:
    ent = ((rsi(close, 2) < umbral) & (close > sma(close, n_filtro))).to_numpy()
    sal = (close > high.shift(1)).to_numpy()
    pos = np.zeros(len(close))
    dentro, dias = False, 0
    for t in range(len(close)):
        if dentro:
            dias += 1
            if (sal[t] or dias >= max_dias) and not ent[t]:
                dentro = False
        elif ent[t]:
            dentro, dias = True, 0
        pos[t] = 1.0 if dentro else 0.0
    return pd.Series(pos, index=close.index)


def mezcla(e: pd.Series, etfs: tuple[str, str, str]) -> pd.DataFrame:
    """Exposición e (0-3) → pesos en ETFs 1x, 2x y 3x (dos adyacentes como máximo)."""
    e = e.clip(0, 3)
    w1 = np.where(e <= 1, e, np.where(e <= 2, 2 - e, 0.0))
    w2 = np.where(e <= 1, 0.0, np.where(e <= 2, e - 1, 3 - e))
    w3 = np.where(e <= 2, 0.0, e - 2)
    return pd.DataFrame({etfs[0]: w1, etfs[1]: w2, etfs[2]: w3}, index=e.index)


def senales(spx: pd.DataFrame, ndx: pd.Series, refugio: pd.Series, params: dict | None = None) -> pd.DataFrame:
    """Estados diarios de cada regla.

    spx: OHLC del S&P 500 en escala de rendimiento total (SPY ajustado). Usa Close y High.
    ndx: cierre del Nasdaq-100 en rendimiento total (QQQ ajustado).
    refugio: cierre de TLT ajustado.
    """
    p = {**PARAMS, **(params or {})}
    idx = spx.index
    ndx = ndx.reindex(idx).ffill()
    refugio = refugio.reindex(idx).ffill()
    c = spx["Close"]
    vol = ndx.pct_change().rolling(p["n_vol"], min_periods=p["n_vol"]).std() * np.sqrt(252)
    return pd.DataFrame({
        "tendencia_spx": tendencia(c, p["n_spx"], p["banda_spx"]),
        "tendencia_ndx": tendencia(ndx, p["n_ndx"], p["banda_ndx"]),
        "calma_ndx": (vol < p["vol_max_ndx"]).astype(float),
        "reversion": reversion(c, spx["High"], p["rsi_umbral"], p["n_filtro"], p["max_dias"]),
        "refugio_tlt": tendencia(refugio, p["n_refugio"], 0.0),
        "vol_ndx": vol,
        "rsi2_spx": rsi(c, 2),
        "sma_spx": sma(c, p["n_spx"]),
        "sma_ndx": sma(ndx, p["n_ndx"]),
        "sma_tlt": sma(refugio, p["n_refugio"]),
        "spx": c, "ndx": ndx, "tlt": refugio,
    }, index=idx)


def pesos_desde_senales(s: pd.DataFrame, params: dict | None = None) -> pd.DataFrame:
    p = {**PARAMS, **(params or {})}
    mr = s["reversion"]
    t_s, t_n, calma = s["tendencia_spx"], s["tendencia_ndx"], s["calma_ndx"]
    e_spx = 2 * t_s + mr
    e_ndx = t_n * (2 * calma + (1 - calma) + (mr if p["empujon"] == "ambos" else 0))
    redondo = lambda e: (np.round(e / p["paso"]) * p["paso"]).clip(0, 3)  # noqa: E731
    a = p["peso_spx"]
    w = pd.DataFrame(0.0, index=s.index, columns=UNIVERSO)
    w[["SPY", "SSO", "UPRO"]] = a * mezcla(redondo(e_spx), ("SPY", "SSO", "UPRO")).to_numpy()
    w[["QQQ", "QLD", "TQQQ"]] = (1 - a) * mezcla(redondo(e_ndx), ("QQQ", "QLD", "TQQQ")).to_numpy()
    libre = (1 - w.sum(axis=1)).clip(lower=0)
    w["TLT"] = libre * s["refugio_tlt"]
    w["BIL"] = libre * (1 - s["refugio_tlt"])
    return w.round(10)


def pesos_objetivo(spx: pd.DataFrame, ndx: pd.Series, refugio: pd.Series, params: dict | None = None) -> pd.DataFrame:
    return pesos_desde_senales(senales(spx, ndx, refugio, params), params)


def explicar(s: pd.Series, w: pd.Series) -> dict:
    """Resumen legible de la señal de un día (última fila de senales() y pesos)."""
    def dist(a, b):
        return None if pd.isna(a) or pd.isna(b) or b == 0 else round(float(a / b - 1), 4)
    expo_spx = float(w["SPY"] + 2 * w["SSO"] + 3 * w["UPRO"]) / PARAMS["peso_spx"]
    expo_ndx = float(w["QQQ"] + 2 * w["QLD"] + 3 * w["TQQQ"]) / (1 - PARAMS["peso_spx"])
    return {
        "tendencia_sp500": bool(s["tendencia_spx"]), "distancia_sma200_sp500": dist(s["spx"], s["sma_spx"]),
        "tendencia_nasdaq": bool(s["tendencia_ndx"]), "distancia_sma100_nasdaq": dist(s["ndx"], s["sma_ndx"]),
        "volatilidad_20d_nasdaq": None if pd.isna(s["vol_ndx"]) else round(float(s["vol_ndx"]), 4),
        "nasdaq_en_calma": bool(s["calma_ndx"]),
        "rsi2_sp500": None if pd.isna(s["rsi2_spx"]) else round(float(s["rsi2_spx"]), 2),
        "reversion_activa": bool(s["reversion"]),
        "refugio": "TLT" if s["refugio_tlt"] else "BIL", "distancia_sma200_tlt": dist(s["tlt"], s["sma_tlt"]),
        "exposicion_sp500": round(expo_spx, 2), "exposicion_nasdaq": round(expo_ndx, 2),
        "pesos": {k: round(float(v), 4) for k, v in w.items() if v > 1e-9},
    }
