"""Réplica de "Beat the Market: An Effective Intraday Momentum Strategy for S&P500 ETF (SPY)"
(Zarattini, Aziz y Barbon, 2024) con barras de 1 minuto de Alpaca, más variantes operables en una cuenta
de efectivo de IBKR con 1,000 USD.

Reglas (parámetros del artículo, sin ajustar):
- Zona de ruido: para cada minuto del día, sigma = promedio de |precio/apertura − 1| a esa misma hora en
  los 14 días anteriores. Límite superior = max(apertura, cierre de ayer) × (1 + sigma); inferior =
  min(apertura, cierre de ayer) × (1 − sigma).
- Solo se revisa a las HH:00 y HH:30 (de 10:00 a 15:30). Arriba del límite superior → compra; abajo
  del inferior → venta en corto.
- Salida (stop móvil): largo si el precio cae abajo de max(límite superior, VWAP); corto si sube arriba
  de min(límite inferior, VWAP). Todo se cierra al final del día (no se queda nada de noche).
- Tamaño: capital × min(4, 2 % / volatilidad diaria de 14 días) / apertura.
- Costos: 0.0035 USD por acción (mínimo por orden) y 0.001 USD por acción de deslizamiento.

El artículo usó 2007-2024; aquí hay datos de 2016 a 2026. Lo posterior a abril de 2024 es
fuera de muestra real (después de publicado).

Uso: python -m investigacion.intradia
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

DATOS = Path(__file__).resolve().parent / "datos"
SALIDA = Path(__file__).resolve().parent / "resultados"
MINUTOS = 390
DECISIONES = list(range(29, 360, 30))
# Las barras vienen ajustadas por splits (TQQQ en 2016 aparece a ~4 USD aunque cotizaba a ~100). Para
# contar acciones y cobrar comisiones por acción se usa un precio típico de cada ETF, no el ajustado.
PRECIO_TIPICO = {"TQQQ": 60.0, "SQQQ": 25.0, "SPXL": 90.0, "SPXS": 15.0, "UPRO": 70.0, "SPXU": 15.0}        # índice de la barra cuyo cierre es el precio a las 10:00, 10:30, ..., 15:30
CIERRE = MINUTOS - 1


def matriz_minutos(ticker: str) -> dict:
    """Barras de 1 minuto → matrices días × 390 minutos (cierre, VWAP acumulado) y datos diarios."""
    df = pd.read_parquet(DATOS / f"alpaca_1min_{ticker}.parquet")
    df.index = pd.to_datetime(df.index)
    df["dia"] = df.index.date
    df["minuto"] = (df.index.hour - 9) * 60 + df.index.minute - 30
    df = df[(df["minuto"] >= 0) & (df["minuto"] < MINUTOS)]
    conteo = df.groupby("dia").size()
    dias_ok = conteo[conteo >= 300].index           # descarta días cortos o con huecos grandes (medias sesiones)
    df = df[df["dia"].isin(dias_ok)]
    cierre = df.pivot(index="dia", columns="minuto", values="close").reindex(columns=range(MINUTOS)).ffill(axis=1)
    apertura_min = df.pivot(index="dia", columns="minuto", values="open").reindex(columns=range(MINUTOS))
    vol = df.pivot(index="dia", columns="minuto", values="volume").reindex(columns=range(MINUTOS)).fillna(0.0)
    vwap_b = df.pivot(index="dia", columns="minuto", values="vwap").reindex(columns=range(MINUTOS))
    vwap_b = vwap_b.fillna(cierre)
    apertura = apertura_min.bfill(axis=1).iloc[:, 0]
    cum_pv = (vwap_b * vol).cumsum(axis=1)
    cum_v = vol.cumsum(axis=1).replace(0, np.nan)
    vwap = (cum_pv / cum_v).fillna(cierre)
    return {"dias": pd.to_datetime(cierre.index), "cierre": cierre.to_numpy(), "apertura": apertura.to_numpy(),
            "vwap": vwap.to_numpy()}


def precios_etf(ticker: str, dias: pd.DatetimeIndex) -> np.ndarray:
    """Precio real de un ETF (barras de 5 min) a las horas de decisión y al cierre: matriz días × 390,
    llena solo en los minutos que se usan (el cierre de la barra de 5 min que termina a esa hora)."""
    df = pd.read_parquet(DATOS / f"alpaca_5min_{ticker}.parquet")
    df.index = pd.to_datetime(df.index)
    df["dia"] = pd.to_datetime(df.index.date)
    df["k"] = ((df.index.hour - 9) * 60 + df.index.minute - 30) // 5
    tabla = df.pivot_table(index="dia", columns="k", values="close").reindex(index=dias, columns=range(78)).ffill(axis=1)
    salida = np.full((len(dias), MINUTOS), np.nan)
    for t in DECISIONES + [CIERRE]:
        salida[:, t] = tabla[(t + 1) // 5 - 1].to_numpy()
    return salida


@dataclass
class Variante:
    nombre: str
    cortos: bool = True
    lev_max: float = 4.0
    vol_objetivo: float = 0.02
    multiplicador: float = 1.0        # 3.0 = operar con ETF de 3x (SPXL/SPXU) en lugar de SPY
    capital: float = 100_000.0
    por_accion: float = 0.0035
    minimo_orden: float = 0.35
    deslizamiento_pb: float = 0.0     # deslizamiento extra en puntos base del valor operado (ETFs apalancados)
    deslizamiento_accion: float = 0.001
    reinvertir: bool = True
    etf_largo: str | None = None      # con precios reales: ETF de 3x para los largos (p. ej. TQQQ)
    etf_corto: str | None = None      # y el inverso de 3x para los cortos (p. ej. SQQQ)
    max_entradas: int = 99            # cuenta de efectivo: 1 = no reentrar el mismo día (dinero sin liquidar)
    enteras: bool = False             # acciones enteras (IBKR sin fracciones)
    escala: float = 1.0               # precio del instrumento / precio de QQQ (QQQM ≈ 0.41)
    extra: dict = field(default_factory=dict)


def simular(m: dict, v: Variante) -> pd.DataFrame:
    """Rendimiento diario neto de una variante."""
    dias, C, O, W = m["dias"], m["cierre"], m["apertura"], m["vwap"]
    n = len(dias)
    reales = v.etf_largo is not None
    if reales:
        PL, PC = precios_etf(v.etf_largo, dias), precios_etf(v.etf_corto, dias)
    cierre_dia = C[:, CIERRE]
    previo = np.r_[np.nan, cierre_dia[:-1]]
    mov = np.abs(C / O[:, None] - 1)
    sigma = pd.DataFrame(mov).rolling(14, min_periods=14).mean().shift(1).to_numpy()
    r_dia = pd.Series(cierre_dia).pct_change()
    vol_d = r_dia.rolling(14, min_periods=14).std().shift(1).to_numpy()
    capital, inicial = v.capital, v.capital
    filas = []
    for i in range(n):
        if np.isnan(sigma[i, DECISIONES[0]]) or np.isnan(previo[i]) or np.isnan(vol_d[i]) or vol_d[i] == 0:
            continue
        if reales and (np.isnan(PL[i, DECISIONES]).any() or np.isnan(PC[i, DECISIONES]).any()):
            continue
        if capital < 0.05 * inicial:                    # ruina: se deja de operar
            filas.append((dias[i], 0.0, 0.0, 0, 0.0, 0, 0))
            continue
        lev = min(v.lev_max, v.vol_objetivo / vol_d[i])
        arriba = max(O[i], previo[i]) * (1 + sigma[i])
        abajo = min(O[i], previo[i]) * (1 - sigma[i])
        exposicion = capital * lev                      # USD de exposición al índice
        unidades = exposicion / O[i]                    # acciones de SPY/QQQ equivalentes
        if v.enteras:
            unidades = float(np.floor(unidades / v.escala)) * v.escala
            if unidades < v.escala:                            # no alcanza para una acción: no se opera ese día
                filas.append((dias[i], 0.0, 0.0, 0, lev, 0, 0))
                continue
        pos, pnl, ordenes, costo, entradas, volteos = 0, 0.0, 0, 0.0, 0, 0
        entrada, acciones = 0.0, 0.0

        def precio_inst(posicion: int, t: int) -> float:
            if not reales:
                return C[i, t]
            return PL[i, t] if posicion == 1 else PC[i, t]

        def abrir(posicion: int, t: int):
            p = precio_inst(posicion, t)
            if reales:
                q = (exposicion / v.multiplicador) / p      # acciones del ETF de 3x
            else:
                q = unidades / v.multiplicador if v.multiplicador > 1 else unidades
            return p, q

        def costo_orden(q: float, p: float, posicion: int = 1) -> float:
            valor = q * p
            if reales:                                   # acciones reales al precio típico del ETF
                q = valor / PRECIO_TIPICO[v.etf_largo if posicion == 1 else v.etf_corto]
            elif v.escala != 1.0:
                q = q / v.escala                             # acciones del instrumento (p. ej. QQQM)
            return max(v.minimo_orden, v.por_accion * q) + v.deslizamiento_accion * q + v.deslizamiento_pb / 1e4 * valor

        def cerrar(posicion: int, t: int) -> float:
            if reales:
                return acciones * (precio_inst(posicion, t) - entrada)      # siempre "compra" del ETF
            return posicion * unidades * (C[i, t] - entrada)

        for t in DECISIONES:
            p_idx = C[i, t]
            nuevo = pos
            if pos == 1 and p_idx < max(arriba[t], W[i, t]):
                nuevo = 0
            elif pos == -1 and p_idx > min(abajo[t], W[i, t]):
                nuevo = 0
            if nuevo == 0 and entradas < v.max_entradas:
                if p_idx > arriba[t]:
                    nuevo = 1
                elif p_idx < abajo[t] and v.cortos:
                    nuevo = -1
            if nuevo != pos:
                if pos != 0:
                    pnl += cerrar(pos, t)
                    costo += costo_orden(acciones, precio_inst(pos, t), pos)
                    ordenes += 1
                if nuevo != 0:
                    entrada, acciones = abrir(nuevo, t)
                    if not reales and v.multiplicador == 1:
                        acciones = unidades
                    costo += costo_orden(acciones, entrada, nuevo)
                    ordenes += 1
                    entradas += 1
                    volteos += int(pos != 0)
                pos = nuevo
        if pos != 0:
            pnl += cerrar(pos, CIERRE)
            costo += costo_orden(acciones, precio_inst(pos, CIERRE), pos)
            ordenes += 1
        neto = max(-1.0, (pnl - costo) / capital)
        filas.append((dias[i], neto, pnl / capital, ordenes, lev, entradas, volteos))
        if v.reinvertir:
            capital *= 1 + neto
    return pd.DataFrame(filas, columns=["fecha", "neto", "bruto", "ordenes", "lev", "entradas", "volteos"]).set_index("fecha")


def metricas(r: pd.Series) -> dict:
    r = r.dropna()
    curva = (1 + r).cumprod()
    anios = len(r) / 252
    dd = curva / curva.cummax() - 1
    anual = (1 + r).groupby(r.index.year).prod() - 1
    return {"desde": str(r.index[0].date()), "hasta": str(r.index[-1].date()),
            "CAGR": round((max(curva.iloc[-1], 0) ** (1 / anios) - 1) * 100, 1),
            "Sharpe": round(r.mean() / r.std() * np.sqrt(252), 2) if r.std() > 0 else None,
            "Caida_max": round(dd.min() * 100, 1), "Peor_anio": round(anual.min() * 100, 1),
            "Dias_con_operacion": round(float((r != 0).mean()) * 100, 0)}


def variantes(t: str) -> list[Variante]:
    largo, corto = {"SPY": ("SPXL", "SPXS"), "QQQ": ("TQQQ", "SQQQ")}[t]
    efectivo = dict(lev_max=3.0, multiplicador=3.0, minimo_orden=0.40, deslizamiento_pb=1.0)
    return [
        Variante("Artículo: largo/corto, hasta 4x, 100 mil USD"),
        Variante("Solo largos, hasta 4x, 100 mil USD", cortos=False),
        Variante(f"{largo}/{corto} reales, hasta 3x, 1,000 USD", capital=1000, etf_largo=largo, etf_corto=corto, **efectivo),
        Variante(f"{largo}/{corto} reales, hasta 3x, 5,000 USD", capital=5000, etf_largo=largo, etf_corto=corto, **efectivo),
        Variante(f"{largo}/{corto} reales, hasta 3x, 10,000 USD", capital=10_000, etf_largo=largo, etf_corto=corto, **efectivo),
        Variante(f"{largo}/{corto} reales, hasta 3x, 25,000 USD", capital=25_000, etf_largo=largo, etf_corto=corto, **efectivo),
        Variante(f"{largo} real solo largos (sin inverso), hasta 3x, 10,000 USD", capital=10_000, cortos=False,
                 etf_largo=largo, etf_corto=corto, **efectivo),
        Variante(f"{t} solo largos, 1x, 1,000 USD", cortos=False, lev_max=1.0, capital=1000, minimo_orden=0.40),
    ]


def main(tickers=("SPY", "QQQ")):
    SALIDA.mkdir(exist_ok=True)
    resultados, diarios = {}, {}
    for t in tickers:
        ruta = DATOS / f"alpaca_1min_{t}.parquet"
        if not ruta.exists():
            print(f"Falta {ruta.name}")
            continue
        m = matriz_minutos(t)
        print(f"{t}: {len(m['dias'])} días ({m['dias'][0].date()} a {m['dias'][-1].date()})")
        for v in variantes(t):
            bt = simular(m, v)
            clave = f"{t} | {v.nombre}"
            diarios[clave] = bt["neto"]
            resultados[clave + " | completo"] = metricas(bt["neto"])
            resultados[clave + " | hasta abr-2024 (periodo del artículo)"] = metricas(bt["neto"].loc[:"2024-04-30"])
            resultados[clave + " | may-2024 en adelante (fuera de muestra)"] = metricas(bt["neto"].loc["2024-05-01":])
            resultados[clave + " | uso"] = {"ordenes_dia": round(float(bt["ordenes"].mean()), 2),
                                           "dias_con_volteo_%": round(float((bt["volteos"] > 0).mean()) * 100, 1),
                                           "dias_con_2+_entradas_%": round(float((bt["entradas"] > 1).mean()) * 100, 1)}
    t = pd.DataFrame(resultados).T
    t.to_csv(SALIDA / "intradia.csv")
    pd.DataFrame(diarios).to_parquet(SALIDA / "intradia_diarios.parquet")
    pd.set_option("display.width", 250, "display.max_colwidth", 120)
    print(t.to_string())


if __name__ == "__main__":
    main()
