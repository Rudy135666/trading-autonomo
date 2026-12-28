"""Precios diarios: descarga de Yahoo, almacenamiento en CSV (solo se agregan días) y ajuste por dividendos.

En los CSV se guarda el precio tal como cotizó (ajustado solo por splits) y el dividendo de cada día. El
ajuste por dividendos se calcula aquí, siempre igual, para que el historial guardado no cambie cada vez
que Yahoo recalcula sus precios ajustados (así git solo guarda las filas nuevas)."""
from __future__ import annotations

import logging
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from sistema.config import MERCADO

NY = ZoneInfo("America/New_York")
COLUMNAS = ["Open", "High", "Low", "Close", "Volume", "Dividends"]
log = logging.getLogger(__name__)


def archivo(ticker: str, carpeta: Path = MERCADO) -> Path:
    return carpeta / f"{ticker.replace('^', 'IDX_')}.csv"


def leer(ticker: str, carpeta: Path = MERCADO) -> pd.DataFrame:
    f = archivo(ticker, carpeta)
    if not f.exists():
        return pd.DataFrame(columns=COLUMNAS, dtype=float)
    df = pd.read_csv(f, index_col=0, parse_dates=True)
    df.index.name = "fecha"
    return df[COLUMNAS].astype(float)


def guardar(ticker: str, df: pd.DataFrame, carpeta: Path = MERCADO) -> None:
    carpeta.mkdir(parents=True, exist_ok=True)
    df = df[COLUMNAS].copy()
    df.index = pd.to_datetime(df.index).strftime("%Y-%m-%d")
    df.index.name = "fecha"
    df.to_csv(archivo(ticker, carpeta), float_format="%.6g")


def _yahoo(ticker: str, inicio: str | None = None, periodo: str | None = None) -> pd.DataFrame:
    import yfinance as yf
    t = yf.Ticker(ticker)
    df = t.history(start=inicio, period=None if inicio else (periodo or "max"), auto_adjust=False, actions=True)
    if df is None or df.empty:
        return pd.DataFrame(columns=COLUMNAS, dtype=float)
    df.index = pd.to_datetime(df.index).tz_localize(None).normalize()
    if "Dividends" not in df:
        df["Dividends"] = 0.0
    df = df[~df.index.duplicated(keep="last")]
    return df[COLUMNAS].astype(float)


def actualizar(ticker: str, hasta: date | None = None, carpeta: Path = MERCADO, descarga=_yahoo) -> pd.DataFrame:
    """Agrega los días nuevos al CSV. Si los días que se traslapan no coinciden (un split, una
    corrección de Yahoo), vuelve a bajar todo el historial. `hasta` excluye ese día y los siguientes
    (en vivo se excluye el día en curso porque aún no cierra)."""
    viejo = leer(ticker, carpeta)
    if len(viejo) > 30:
        nuevo = descarga(ticker, inicio=(viejo.index[-10] - timedelta(days=1)).strftime("%Y-%m-%d"))
        comun = viejo.index.intersection(nuevo.index)
        if len(comun) and not np.allclose(viejo.loc[comun, "Close"], nuevo.loc[comun, "Close"], rtol=2e-3):
            log.warning("%s: el historial cambió (¿split?); se descarga completo", ticker)
            df = descarga(ticker, periodo="max")
        else:
            df = pd.concat([viejo, nuevo[nuevo.index > viejo.index[-1]]])
    else:
        df = descarga(ticker, periodo="max")
    if hasta is not None:
        df = df[df.index < pd.Timestamp(hasta)]
    df = df.dropna(subset=["Close"])
    df = df[df["Close"] > 0]
    guardar(ticker, df, carpeta)
    return df


def ajustar(df: pd.DataFrame) -> pd.DataFrame:
    """OHLC ajustado por dividendos (mismo método que Yahoo: antes de cada fecha ex se multiplica por
    1 − dividendo / cierre previo). El último día queda igual al precio cotizado."""
    if df.empty:
        return df.copy()
    c = df["Close"]
    div = df["Dividends"].fillna(0.0)
    f = (1 - div / c.shift(1)).fillna(1.0)
    factor = f[::-1].cumprod()[::-1].shift(-1).fillna(1.0)
    out = df[["Open", "High", "Low", "Close"]].mul(factor, axis=0)
    out["Volume"] = df["Volume"]
    return out


def historia_ajustada(tickers, carpeta: Path = MERCADO) -> dict[str, pd.DataFrame]:
    return {t: ajustar(leer(t, carpeta)) for t in tickers}


# ----------------------------------------------------------------------------------
# Precio en vivo (minutos antes del cierre)
# ----------------------------------------------------------------------------------
def foto_yahoo(tickers: list[str], ahora: datetime | None = None, max_retraso_min: int = 6) -> dict[str, dict]:
    """Precio actual, máximo, mínimo y apertura del día con barras de 1 minuto de Yahoo, y el dividendo
    si hoy es fecha ex. Rechaza precios con más de `max_retraso_min` minutos de antigüedad."""
    import yfinance as yf
    ahora = ahora or datetime.now(NY)
    hoy = ahora.date()
    salida = {}
    for t in tickers:
        try:
            b = yf.Ticker(t).history(period="1d", interval="1m", auto_adjust=False, prepost=False)
            if b is None or b.empty:
                raise ValueError("sin barras")
            b.index = b.index.tz_convert(NY)
            b = b[b.index.date == hoy]
            if b.empty:
                raise ValueError("sin barras de hoy")
            ultimo = b.index[-1]
            retraso = (ahora - ultimo.to_pydatetime()).total_seconds() / 60
            if retraso > max_retraso_min:
                raise ValueError(f"precio viejo ({retraso:.0f} min)")
            d = yf.Ticker(t).history(period="5d", auto_adjust=False, actions=True)
            d.index = pd.to_datetime(d.index).tz_localize(None).normalize()
            div = float(d["Dividends"].get(pd.Timestamp(hoy), 0.0)) if "Dividends" in d else 0.0
            salida[t] = {"Open": float(b["Open"].iloc[0]), "High": float(b["High"].max()),
                         "Low": float(b["Low"].min()), "Close": float(b["Close"].iloc[-1]),
                         "Volume": float(b["Volume"].sum()), "Dividends": div,
                         "hora": ultimo.strftime("%H:%M"), "fuente": "yahoo"}
        except Exception as e:  # noqa: BLE001
            log.warning("Yahoo no dio precio en vivo de %s: %s", t, e)
    return salida


def con_hoy(hist: pd.DataFrame, foto: dict | None, hoy: date) -> pd.DataFrame:
    """Historial crudo hasta ayer + la fila de hoy armada con la foto de las 15:40."""
    h = hist[hist.index < pd.Timestamp(hoy)]
    if not foto:
        return h
    fila = pd.DataFrame([{k: foto.get(k, 0.0) for k in COLUMNAS}], index=[pd.Timestamp(hoy)])
    return pd.concat([h, fila])
