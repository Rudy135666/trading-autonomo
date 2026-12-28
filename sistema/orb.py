"""Acciones en juego en vivo: ruptura del rango de apertura de 5 minutos (Zarattini y Aziz, 2023).

A las 9:35 NY, con la primera vela de 5 minutos de cada acción del universo:
1. Volumen relativo = volumen de la primera vela / su promedio de los 14 días anteriores (misma fuente: IEX).
2. Aptas: precio ≥ 5, volumen diario promedio ≥ 1 millón, ATR(14) ≥ 0.50, volumen relativo ≥ mínimo.
3. Filtro de noticias (si está activo en config/orb.json).
4. Las N con más volumen relativo: vela verde → orden stop de compra en su máximo; roja → stop de venta en
   corto en su mínimo. Cada entrada lleva su stop de protección a k × ATR.
5. Tamaño: arriesga `riesgo` del capital por operación, con tope de capital × apalancamiento / N.
Lo que siga abierto a las 15:40 se cierra con orden al cierre (MOC).
"""
from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from sistema import noticias
from sistema.broker import Orden, referencia_intradia
from sistema.config import CONFIG, DATOS

NY = ZoneInfo("America/New_York")
ARCHIVO = CONFIG / "orb.json"


@dataclass
class ParamsORB:
    activo: bool = True
    n: int = 3
    stop_atr: float = 0.10
    rvol_min: float = 1.0
    riesgo: float = 0.01
    lev_max: float = 2.0
    filtro: str = "ninguno"        # ninguno | con_noticia | tono_no_contra | tono_a_favor
    cortos: bool = True
    precio_min: float = 5.0
    vol_min: float = 1e6
    atr_min: float = 0.5

    @classmethod
    def cargar(cls, archivo: Path = ARCHIVO) -> "ParamsORB":
        if archivo.exists():
            d = json.loads(archivo.read_text(encoding="utf-8"))
            return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})
        return cls()


def base(carpeta: Path = DATOS / "intradia") -> pd.DataFrame:
    f = carpeta / "base_acciones.csv"
    if not f.exists():
        raise RuntimeError("falta datos/intradia/base_acciones.csv (la genera el workflow de datos)")
    return pd.read_csv(f).set_index("ticker")


def primera_vela(barras_5m: pd.DataFrame, hoy: date) -> dict | None:
    b = barras_5m[(barras_5m.index.date == hoy) & (barras_5m.index.strftime("%H:%M") == "09:30")]
    if b.empty:
        return None
    x = b.iloc[0]
    return {"o": float(x["o"]), "h": float(x["h"]), "l": float(x["l"]), "c": float(x["c"]), "v": float(x["v"])}


def volumen_primera_historico(barras_5m: pd.DataFrame, hoy: date, dias: int = 14) -> float | None:
    b = barras_5m[(barras_5m.index.date < hoy) & (barras_5m.index.strftime("%H:%M") == "09:30")]
    if len(b) < 10:
        return None
    return float(b["v"].iloc[-dias:].mean())


def candidatos(velas: dict[str, dict], v1_media: dict[str, float], b: pd.DataFrame, p: ParamsORB,
               notas: dict[str, dict] | None = None) -> pd.DataFrame:
    filas = []
    for s, v in velas.items():
        if s not in b.index or not v1_media.get(s):
            continue
        atr, vol, = float(b.at[s, "atr14"]), float(b.at[s, "vol_media14"])
        lado = int(np.sign(v["c"] - v["o"]))
        rvol = v["v"] / v1_media[s]
        if v["o"] < p.precio_min or vol < p.vol_min or atr < p.atr_min or rvol < p.rvol_min or lado == 0:
            continue
        if lado < 0 and not p.cortos:
            continue
        filas.append({"simbolo": s, "rvol": round(rvol, 2), "lado": lado, "nivel": v["h"] if lado > 0 else v["l"],
                      "atr": atr, "o1": v["o"], "c1": v["c"]})
    df = pd.DataFrame(filas)
    if df.empty:
        return df
    df = df.sort_values("rvol", ascending=False)
    if notas is not None:
        df["noticias"] = df["simbolo"].map(lambda s: notas.get(s, {}).get("n", 0))
        df["tono"] = df["simbolo"].map(lambda s: notas.get(s, {}).get("tono", 0.0))
        df["titular"] = df["simbolo"].map(lambda s: (notas.get(s, {}).get("titulares") or [""])[0])
        if p.filtro == "con_noticia":
            df = df[df["noticias"] > 0]
        elif p.filtro == "tono_a_favor":
            df = df[(df["noticias"] > 0) & (np.sign(df["tono"]) == df["lado"])]
        elif p.filtro == "tono_no_contra":
            df = df[(df["noticias"] == 0) | (np.sign(df["tono"]) != -df["lado"])]
    return df.head(p.n).reset_index(drop=True)


def ordenes(cand: pd.DataFrame, capital: float, p: ParamsORB, hoy: date) -> list[Orden]:
    out = []
    if cand is None or cand.empty:
        return out
    tope = capital * p.lev_max / p.n
    for _, c in cand.iterrows():
        q = min(math.floor(capital * p.riesgo / (p.stop_atr * c["atr"])), math.floor(tope / c["nivel"]))
        if q < 1:
            continue
        nivel = round(float(c["nivel"]), 2)
        stop = round(nivel - c["lado"] * p.stop_atr * c["atr"], 2)
        out.append(Orden(c["simbolo"], int(c["lado"] * q), "STP", stop=nivel, stop_perdida=stop,
                         referencia=f"{referencia_intradia(hoy)}-o-{c['simbolo']}"))
    return out


def notas_del_dia(cli, simbolos: list[str], hoy: date, ahora: datetime, sesion_previa: date) -> dict[str, dict]:
    """Titulares propios desde el cierre anterior hasta ahora (Benzinga vía Alpaca)."""
    from sistema.universo import para_alpaca
    ini = datetime.combine(sesion_previa, time(16, 0), NY)
    notas = []
    for i in range(0, len(simbolos), 40):
        lote = [para_alpaca(s) for s in simbolos[i:i + 40]]
        try:
            notas += cli.noticias(lote, ini, ahora, maximo=300)
        except Exception:  # noqa: BLE001
            continue
    for n in notas:
        n["simbolos"] = [s.replace(".", "-") for s in n.get("simbolos", [])]
    return noticias.resumen_por_simbolo(notas, simbolos)


def resumen_params(p: ParamsORB) -> dict:
    return asdict(p)
