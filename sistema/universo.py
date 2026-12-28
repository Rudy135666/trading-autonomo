"""Universo de acciones: componentes del S&P 500 y del Nasdaq-100 (Wikipedia), guardados en config/universo.csv.

Se refresca con el workflow de datos. Si Wikipedia falla se usa el archivo guardado.
"""
from __future__ import annotations

import io
import re
from datetime import datetime

import pandas as pd

from sistema.config import CONFIG

ARCHIVO = CONFIG / "universo.csv"
URL_SP500 = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
URLS_NDX = ["https://en.wikipedia.org/wiki/List_of_NASDAQ-100_companies", "https://en.wikipedia.org/wiki/Nasdaq-100",
            "https://en.wikipedia.org/wiki/List_of_Nasdaq-100_companies"]
ENCABEZADOS = {"User-Agent": "trading-autonomo/1.0 (https://github.com/Rudy135666/trading-autonomo; uso personal)"}


def normalizar(t: str) -> str:
    """BRK.B → BRK-B (Yahoo). Alpaca e IBKR usan BRK.B: ver para_alpaca()."""
    return str(t).strip().upper().replace(".", "-").replace("/", "-")


def para_alpaca(t: str) -> str:
    return t.replace("-", ".")


def para_ibkr(t: str) -> str:
    return t.replace("-", " ")


def _tablas(url: str) -> list[pd.DataFrame]:
    import requests
    r = requests.get(url, headers=ENCABEZADOS, timeout=30)
    r.raise_for_status()
    tablas = pd.read_html(io.StringIO(r.text))
    for t in tablas:
        if isinstance(t.columns, pd.MultiIndex):
            t.columns = [str(c[-1]) for c in t.columns]
        t.columns = [re.sub(r"\[.*?\]", "", str(c)).strip() for c in t.columns]
    return tablas


def _extraer(tablas, n_min, n_max) -> pd.DataFrame:
    for t in tablas:
        cols = {c.lower(): c for c in t.columns}
        tic = next((cols[c] for c in ("symbol", "ticker", "ticker symbol", "trading symbol") if c in cols), None)
        nom = next((cols[c] for c in ("security", "company", "company name", "name") if c in cols), None)
        if tic is None or nom is None or not (n_min <= len(t) <= n_max):
            continue
        sec = next((cols[c] for c in ("gics sector", "sector", "icb industry", "industry") if c in cols), None)
        df = pd.DataFrame({"ticker": t[tic].map(normalizar), "nombre": t[nom].astype(str).str.strip(),
                           "sector": t[sec].astype(str).str.strip() if sec else ""})
        return df[df["ticker"].str.match(r"^[A-Z][A-Z0-9\-]{0,6}$")].reset_index(drop=True)
    raise ValueError("no se encontró la tabla de componentes")


def descargar() -> pd.DataFrame:
    sp = _extraer(_tablas(URL_SP500), 450, 560)
    ndx = None
    for url in URLS_NDX:
        try:
            ndx = _extraer(_tablas(url), 95, 110)
            break
        except Exception as e:  # noqa: BLE001
            print(f"[universo] Nasdaq-100 no está en {url}: {str(e)[:200]}")
            continue
    base = pd.concat([sp, ndx if ndx is not None else sp.iloc[0:0]]).drop_duplicates("ticker")
    base["sp500"] = base["ticker"].isin(set(sp["ticker"]))
    base["nasdaq100"] = base["ticker"].isin(set(ndx["ticker"])) if ndx is not None else False
    base["actualizado"] = datetime.utcnow().strftime("%Y-%m-%d")
    return base.sort_values("ticker").reset_index(drop=True)


def cargar(refrescar: bool = False) -> pd.DataFrame:
    if refrescar or not ARCHIVO.exists():
        try:
            u = descargar()
            ARCHIVO.parent.mkdir(parents=True, exist_ok=True)
            u.to_csv(ARCHIVO, index=False)
            return u
        except Exception:  # noqa: BLE001
            if not ARCHIVO.exists():
                raise
    return pd.read_csv(ARCHIVO)
