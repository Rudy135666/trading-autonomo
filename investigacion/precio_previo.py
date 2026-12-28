"""¿Cuánto cambia decidir a las 15:40 en vez de con el cierre oficial? (2016-2026, barras de 1 min SIP)

En vivo el bot calcula las señales con el precio de las 15:40 (historia oficial hasta ayer + precio de hoy
a esa hora) y manda órdenes al cierre. Aquí se reproduce eso día por día para la estrategia A y se compara
con el backtest que decide con el cierre oficial."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from investigacion.base import DATOS, RESULTADOS, Costos, bono_sintetico, cargar, con_etf, metricas, sma, tabla  # noqa: E402
from investigacion.cartera import simular  # noqa: E402
from investigacion.ronda_b import ohlc_senal, reversion_rsi, tendencia, universo  # noqa: E402
from investigacion.ronda_c import mezcla  # noqa: E402

HORA = sys.argv[1] if len(sys.argv) > 1 else "15:40"


def foto(etf: str, crudo: pd.DataFrame, ajustado: pd.DataFrame) -> pd.DataFrame:
    """Precio, máximo y mínimo hasta las 15:40 de cada día, llevados a escala ajustada."""
    todo = pd.read_parquet(DATOS / f"alpaca_1min_{etf}.parquet")
    ultimo = todo.groupby(todo.index.date)["close"].last()
    ultimo.index = pd.to_datetime(ultimo.index)
    b = todo[todo.index.strftime("%H:%M") < HORA]
    g = b.groupby(b.index.date)
    f = pd.DataFrame({"Close": g["close"].last(), "High": g["high"].max(), "Low": g["low"].min()})
    f.index = pd.to_datetime(f.index)
    # Las barras de Alpaca ya vienen ajustadas a su manera: se llevan a la escala de Yahoo con el cociente
    # de cierres del mismo día (solo cambia la escala, no la forma del día).
    factor = (ajustado["Close"].reindex(ultimo.index) / ultimo).reindex(f.index)
    return f.mul(factor, axis=0).dropna()


def ewm_rsi_estado(c: pd.Series, n: int = 2):
    a = 1 / n
    d = c.diff()
    up = d.clip(lower=0).ewm(alpha=a, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=a, adjust=False).mean()
    return up, dn


def main():
    fin = json.loads((RESULTADOS / "finalistas.json").read_text())["A"]
    d = cargar(True)
    crudo = cargar(False)
    rend, cash, spx, ndx, _ = universo(d)
    tlt = con_etf(bono_sintetico(d, 12.5, 200.0), d, "TLT")
    rend["REF"] = tlt
    rend["BIL"] = con_etf(rend["BIL"], d, "BIL")
    rend = rend.loc["1986-01-01":]
    idx = rend.index

    # Series oficiales (las mismas que usa el backtest)
    p_spx = (1 + spx).cumprod().reindex(idx).ffill()
    p_ndx = (1 + ndx).cumprod().reindex(idx).ffill()
    o_spy = ohlc_senal(d, "^GSPC", "SPY").reindex(idx).ffill()
    t_spx_of = tendencia(p_spx, 200, 0.04)
    t_ndx_of = tendencia(p_ndx, 100, 0.02)
    mr_of = reversion_rsi(o_spy)
    t_ref = tendencia((1 + tlt).cumprod().reindex(idx).ffill(), 200, 0.0)

    f_spy = foto("SPY", crudo["SPY"], d["SPY"])
    f_qqq = foto("QQQ", crudo["QQQ"], d["QQQ"])
    dias = f_spy.index.intersection(f_qqq.index).intersection(idx[idx >= "2016-01-04"])

    # Escalas: p_spx/p_ndx son índices de rendimiento total; desde 1993/1999 equivalen a SPY/QQQ ajustados.
    k_spx = (p_spx / d["SPY"]["Close"]).reindex(idx)
    k_ndx = (p_ndx / d["QQQ"]["Close"]).reindex(idx)
    sma_spx200 = sma(p_spx, 200)
    sma_ndx100 = sma(p_ndx, 100)
    c_spy = o_spy["Close"]
    sma_spy200 = sma(c_spy, 200)
    up, dn = ewm_rsi_estado(c_spy)
    r_ndx = ndx.reindex(idx)

    # Estado de la reversión (dentro, días) con la historia oficial
    ent_of = ((pd.Series(100 - 100 / (1 + up / dn.replace(0, np.nan)), index=idx) < 10) & (c_spy > sma_spy200)).to_numpy()
    sal_of = (c_spy > o_spy["High"].shift(1)).to_numpy()
    dentro_of, dias_of = np.zeros(len(idx), bool), np.zeros(len(idx), int)
    dentro, n_d = False, 0
    for t in range(len(idx)):
        if dentro:
            n_d += 1
            if (sal_of[t] or n_d >= 10) and not ent_of[t]:
                dentro = False
        elif ent_of[t]:
            dentro, n_d = True, 0
        dentro_of[t], dias_of[t] = dentro, n_d

    pos = {t: i for i, t in enumerate(idx)}
    filas = []
    for dia in dias:
        i = pos[dia]
        ps = f_spy.at[dia, "Close"] * k_spx.iloc[i]
        pq = f_qqq.at[dia, "Close"] * k_ndx.iloc[i]
        s200 = sma_spx200.iloc[i] + (ps - p_spx.iloc[i]) / 200
        q100 = sma_ndx100.iloc[i] + (pq - p_ndx.iloc[i]) / 100
        ts = 1.0 if ps > s200 * 1.04 else 0.0 if ps < s200 * 0.96 else t_spx_of.iloc[i - 1]
        tq = 1.0 if pq > q100 * 1.02 else 0.0 if pq < q100 * 0.98 else t_ndx_of.iloc[i - 1]
        rv = np.append(r_ndx.iloc[i - 19:i].to_numpy(), pq / p_ndx.iloc[i - 1] - 1)
        calma = float(np.std(rv, ddof=1) * np.sqrt(252) < 0.20)
        cs = f_spy.at[dia, "Close"]
        dlt = cs - c_spy.iloc[i - 1]
        u = 0.5 * up.iloc[i - 1] + 0.5 * max(dlt, 0)
        w_ = 0.5 * dn.iloc[i - 1] + 0.5 * max(-dlt, 0)
        rsi2 = 100 - 100 / (1 + u / w_) if w_ > 0 else 100.0
        ent = rsi2 < 10 and cs > sma_spy200.iloc[i] + (cs - c_spy.iloc[i]) / 200
        sal = cs > o_spy["High"].iloc[i - 1]
        dentro, n_d = bool(dentro_of[i - 1]), int(dias_of[i - 1])
        if dentro:
            n_d += 1
            if (sal or n_d >= 10) and not ent:
                dentro = False
        elif ent:
            dentro = True
        filas.append({"fecha": dia, "t_spx": ts, "t_ndx": tq, "calma": calma, "mr": float(dentro)})
    prev = pd.DataFrame(filas).set_index("fecha")

    def pesos_de(t_s, t_n, calma, mr):
        e_spx = (2 * t_s + mr).clip(upper=3)
        e_ndx = t_n * (2 * calma + (1 - calma) + mr)
        w = pd.DataFrame(0.0, index=t_s.index, columns=rend.columns)
        w[["SPY", "SSO", "UPRO"]] = 0.5 * mezcla(e_spx, ("SPY", "SSO", "UPRO")).to_numpy()
        w[["QQQ", "QLD", "TQQQ"]] = 0.5 * mezcla(e_ndx.clip(upper=3), ("QQQ", "QLD", "TQQQ")).to_numpy()
        libre = (1 - w.sum(axis=1)).clip(lower=0)
        tr = t_ref.reindex(t_s.index)
        w["REF"], w["BIL"] = libre * tr, libre * (1 - tr)
        return w

    vol = ndx.reindex(idx).rolling(20, min_periods=20).std() * np.sqrt(252)
    of = pd.DataFrame({"t_spx": t_spx_of, "t_ndx": t_ndx_of, "calma": (vol < 0.20).astype(float), "mr": mr_of}).loc[prev.index]
    w_of = pesos_de(of.t_spx, of.t_ndx, of.calma, of.mr)
    w_pr = pesos_de(prev.t_spx, prev.t_ndx, prev.calma, prev.mr)
    acuerdo = {c: float((of[c] == prev[c]).mean()) for c in of}
    dias_dif = int((w_of.round(6) != w_pr.round(6)).any(axis=1).sum())
    costos = Costos(capital=1000)
    r = rend.loc[prev.index]
    s_of = simular(w_of, r, cash, costos)
    s_pr = simular(w_pr, r, cash, costos)
    res = {"cierre oficial": metricas(s_of["neto"], cash, s_of["ordenes"]),
           f"precio de las {HORA}": metricas(s_pr["neto"], cash, s_pr["ordenes"])}
    t = tabla(res)
    print(t[["desde", "hasta", "CAGR", "Vol", "Sharpe", "DD", "Ordenes_anio"]].to_string())
    print("acuerdo por señal:", {k: round(v, 4) for k, v in acuerdo.items()}, "| días con pesos distintos:", dias_dif, "de", len(prev))
    t.to_csv(RESULTADOS / f"precio_{HORA.replace(':', '')}.csv")


if __name__ == "__main__":
    main()
