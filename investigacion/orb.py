"""Acciones en juego: ruptura del rango de apertura (Zarattini y Aziz, 2023) con noticias.

Reglas base del artículo:
- Universo: precio ≥ 5 USD, volumen diario promedio (14 d) ≥ 1 millón de acciones, ATR(14) ≥ 0.50 USD.
- "En juego": volumen relativo de la primera vela de 5 min (vs. su promedio de 14 días) ≥ 1; se toman las
  N con más volumen relativo.
- Dirección de la primera vela: verde → compra si rompe su máximo; roja → venta en corto si rompe su mínimo.
- Stop a 10 % del ATR desde la entrada; si no salta, sale al cierre.
- Tamaño: arriesga 1 % del capital por operación, con apalancamiento total máximo de 4x.

Costos de IBKR: 0.0035 USD por acción (mínimo 0.35 por orden) + 0.0003 de cuotas, y deslizamiento por lado.
Diseño: 2016-2021. Validación: 2022 en adelante (el artículo se publicó en 2023: 2024-2026 es posterior).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

DATOS = Path(__file__).resolve().parent / "datos" / "acciones"
DIAS = 252


def cargar(carpeta: Path = DATOS) -> pd.DataFrame:
    partes = [pd.read_parquet(p) for p in sorted((carpeta / "orb").glob("orb_*.parquet"))]
    df = pd.concat(partes, ignore_index=True)
    df["fecha"] = pd.to_datetime(df["fecha"])
    return preparar(df)


def preparar(df: pd.DataFrame) -> pd.DataFrame:
    df = df.sort_values(["ticker", "fecha"]).reset_index(drop=True)
    g = df.groupby("ticker", sort=False)
    df["v1_media"] = g["v1"].transform(lambda s: s.rolling(14, min_periods=10).mean().shift(1))
    df["v15_media"] = g["v15"].transform(lambda s: s.rolling(14, min_periods=10).mean().shift(1))
    df["vol_media"] = g["v"].transform(lambda s: s.rolling(14, min_periods=10).mean().shift(1))
    df["rvol"] = df["v1"] / df["v1_media"]
    df["rvol15"] = df["v15"] / df["v15_media"]
    df["gap"] = df["o"] / df["c_prev"] - 1
    df["vela"] = np.sign(df["c1"] - df["o1"])
    df["vela15"] = np.sign(df["c15"] - df["o1"])
    df["apto"] = (df["o1"] >= 5) & (df["vol_media"] >= 1e6) & (df["atr"] >= 0.5) & df["rvol"].notna()
    return df


def agregar_noticias(df: pd.DataFrame, carpeta: Path = DATOS) -> pd.DataFrame:
    """Por acción y día: titulares propios entre el cierre anterior y las 9:35, tono y catalizadores."""
    from sistema import noticias as nt
    archivos = sorted((carpeta / "noticias").glob("noticias_*.parquet"))
    if not archivos:
        df["n_noticias"] = np.nan
        return df
    n = pd.concat([pd.read_parquet(p) for p in archivos], ignore_index=True).drop_duplicates("id")
    n["simbolos"] = n["simbolos"].fillna("").str.split(",")
    n = n[n["simbolos"].map(len).between(1, 4)]               # fuera los resúmenes de mercado
    n = n.explode("simbolos").rename(columns={"simbolos": "ticker"})
    n["ticker"] = n["ticker"].str.replace(".", "-", regex=False)
    texto = n["titular"].fillna("") + ". " + n["resumen"].fillna("")
    n["tono"] = texto.map(nt.tono)
    cats = n["titular"].fillna("").map(nt.catalizadores)
    for c in nt.CATALIZADORES:
        n[f"cat_{c}"] = cats.map(lambda x, c=c: c in x)
    n["fecha"] = pd.to_datetime(n["fecha_dia"])
    agg = {"tono": "mean", "id": "count", **{f"cat_{c}": "max" for c in nt.CATALIZADORES}}
    r = n.groupby(["fecha", "ticker"]).agg(agg).rename(columns={"id": "n_noticias"}).reset_index()
    cand = pd.read_parquet(carpeta / "candidatos.parquet")[["fecha", "ticker"]]
    cand["fecha"] = pd.to_datetime(cand["fecha"])
    cand["con_datos_noticias"] = True
    out = df.merge(cand, on=["fecha", "ticker"], how="left").merge(r, on=["fecha", "ticker"], how="left")
    out["con_datos_noticias"] = out["con_datos_noticias"].fillna(False).astype(bool)
    hay = out["con_datos_noticias"]
    out.loc[hay, "n_noticias"] = out.loc[hay, "n_noticias"].fillna(0)
    out.loc[hay, "tono"] = out.loc[hay, "tono"].fillna(0.0)
    for c in nt.CATALIZADORES:
        out.loc[hay, f"cat_{c}"] = out.loc[hay, f"cat_{c}"].fillna(False).astype(bool)
    return out


@dataclass
class Regla:
    nombre: str = "base"
    n: int = 20                    # acciones por día
    orb: str = "orb5"              # orb5 u orb15
    stop: str = "10"               # 05, 10, 20, 35 (% del ATR) o "cierre" (sin stop)
    rvol_min: float = 1.0
    largos: bool = True
    cortos: bool = True
    filtro: str = "ninguno"        # ninguno | con_noticia | tono_a_favor | gap_a_favor | resultados
    riesgo: float = 0.01           # fracción del capital en riesgo por operación
    lev_max: float = 4.0
    capital: float = 1000.0
    reinvertir: bool = True
    deslizamiento_pb: float = 3.0  # por lado
    extra: dict = field(default_factory=dict)


def seleccionar(df: pd.DataFrame, r: Regla) -> pd.DataFrame:
    rv = "rvol" if r.orb == "orb5" else "rvol15"
    vela = "vela" if r.orb == "orb5" else "vela15"
    x = df[df["apto"] & (df[rv] >= r.rvol_min) & (df[vela] != 0)].copy()
    x["lado"] = x[vela].astype(int)
    if not r.largos:
        x = x[x["lado"] < 0]
    if not r.cortos:
        x = x[x["lado"] > 0]
    if r.filtro != "ninguno":
        if "con_datos_noticias" not in x:
            raise ValueError("faltan noticias")
        x = x[x["con_datos_noticias"]]
        if r.filtro == "con_noticia":
            x = x[x["n_noticias"] > 0]
        elif r.filtro == "tono_a_favor":
            x = x[(x["n_noticias"] > 0) & (np.sign(x["tono"]) == x["lado"])]
        elif r.filtro == "tono_no_contra":
            x = x[(x["n_noticias"] == 0) | (np.sign(x["tono"]) != -x["lado"])]
        elif r.filtro == "resultados":
            x = x[x["cat_resultados"].fillna(False).astype(bool)]
        elif r.filtro == "sin_noticia":
            x = x[x["n_noticias"] == 0]
    if r.filtro == "gap_a_favor":
        x = x[np.sign(x["gap"]) == x["lado"]]
    return x.sort_values(rv, ascending=False).groupby("fecha").head(r.n)


def simular(df: pd.DataFrame, r: Regla, todas_fechas: pd.DatetimeIndex | None = None) -> pd.DataFrame:
    """Rendimiento diario neto con acciones enteras y costos de IBKR."""
    sel = seleccionar(df, r)
    col_e = {1: f"{r.orb}_e_l", -1: f"{r.orb}_e_s"}
    col_r = {1: f"{r.orb}_r_l_{r.stop}", -1: f"{r.orb}_r_s_{r.stop}"}
    sel["entrada"] = np.where(sel["lado"] > 0, sel[col_e[1]], sel[col_e[-1]])
    sel["ret"] = np.where(sel["lado"] > 0, sel[col_r[1]], sel[col_r[-1]])
    k = 0.10 if r.stop == "cierre" else int(r.stop) / 100
    fechas = todas_fechas if todas_fechas is not None else pd.DatetimeIndex(sorted(df["fecha"].unique()))
    por_dia = {f: g for f, g in sel.groupby("fecha")}
    capital = r.capital
    filas = []
    for f in fechas:
        g = por_dia.get(f)
        if g is None or capital <= r.capital * 0.05:
            filas.append((f, 0.0, 0, 0.0))
            continue
        g = g[g["entrada"].notna()]               # solo las que sí rompieron el rango
        tope = r.lev_max * capital / r.n
        e = g["entrada"].to_numpy()
        q_riesgo = np.floor(r.riesgo * capital / (k * g["atr"].to_numpy()))
        q = np.minimum(q_riesgo, np.floor(tope / e))
        q = np.where(q >= 1, q, 0)
        valor = q * e
        com = np.where(q > 0, np.minimum(np.maximum(0.35, 0.0035 * q), 0.01 * valor) + 0.0003 * q, 0.0)
        pnl = valor * g["ret"].to_numpy() - 2 * com - 2 * valor * r.deslizamiento_pb / 1e4
        neto = float(pnl.sum()) / capital
        filas.append((f, neto, int((q > 0).sum()), float(valor.sum() / capital)))
        if r.reinvertir:
            capital *= 1 + neto
    return pd.DataFrame(filas, columns=["fecha", "neto", "operaciones", "exposicion"]).set_index("fecha")


def metricas(r: pd.Series) -> dict:
    r = r.dropna()
    if len(r) < 20:
        return {}
    curva = (1 + r).cumprod()
    anios = len(r) / DIAS
    dd = curva / curva.cummax() - 1
    anual = (1 + r).groupby(r.index.year).prod() - 1
    return {"CAGR": (max(curva.iloc[-1], 1e-9) ** (1 / anios) - 1) * 100, "Vol": r.std() * np.sqrt(DIAS) * 100,
            "Sharpe": r.mean() / r.std() * np.sqrt(DIAS) if r.std() > 0 else np.nan, "DD": dd.min() * 100,
            "Peor_anio": anual.min() * 100, "Dias_operando": float((r != 0).mean()) * 100}
