"""Optimización de portafolios para la pestaña Portafolio del dashboard.

- Estimación: rendimientos diarios ajustados; covarianza con contracción de Ledoit-Wolf (más estable que
  la muestral) y rendimiento esperado histórico o "contraído" hacia el promedio de todos los activos.
- Carteras: máximo Sharpe, mínima volatilidad, paridad de riesgo (cada activo aporta el mismo riesgo),
  HRP (paridad de riesgo jerárquica de López de Prado) y pesos iguales.
- Simulación Monte Carlo de miles de carteras al azar y frontera eficiente.
- Prueba fuera de muestra: cada trimestre se optimiza solo con los años anteriores y se mantiene la cartera
  hasta el siguiente trimestre. Es la forma honesta de ver qué método habría funcionado.
- Proyección: remuestreo por bloques de los rendimientos diarios para ver un rango de resultados posibles.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from scipy.cluster.hierarchy import linkage, leaves_list
from scipy.optimize import minimize
from scipy.spatial.distance import squareform

DIAS = 252
METODOS = {"max_sharpe": "Máximo Sharpe", "min_vol": "Mínima volatilidad", "paridad_riesgo": "Paridad de riesgo",
           "hrp": "HRP (jerárquica)", "igual": "Pesos iguales"}


# ----------------------------------------------------------------------------------
# Datos
# ----------------------------------------------------------------------------------
def descargar(tickers: list[str], anios: int = 10) -> pd.DataFrame:
    """Cierres ajustados por dividendos y splits (Yahoo)."""
    import yfinance as yf
    df = yf.download(sorted(set(tickers)), period=f"{anios}y", auto_adjust=True, progress=False, threads=True)
    if df is None or df.empty:
        return pd.DataFrame()
    precios = df["Close"] if isinstance(df.columns, pd.MultiIndex) else df[["Close"]].rename(columns={"Close": tickers[0]})
    precios.index = pd.to_datetime(precios.index).tz_localize(None)
    return precios.dropna(how="all")


def rendimientos(precios: pd.DataFrame, min_historia: float = 0.8) -> pd.DataFrame:
    """Rendimientos diarios; quita activos con poca historia y luego días con datos faltantes."""
    p = precios.loc[:, precios.notna().mean() >= min_historia]
    return p.pct_change(fill_method=None).dropna(how="any")


# ----------------------------------------------------------------------------------
# Estimación
# ----------------------------------------------------------------------------------
def ledoit_wolf(x: np.ndarray) -> np.ndarray:
    """Covarianza contraída hacia una identidad escalada (Ledoit y Wolf, 2004)."""
    n, p = x.shape
    x = x - x.mean(axis=0)
    s = x.T @ x / n
    mu = np.trace(s) / p
    f = mu * np.eye(p)
    d2 = np.sum((s - f) ** 2) / p
    b2 = sum(np.sum((np.outer(r, r) - s) ** 2) for r in x) / (n ** 2 * p)
    delta = min(1.0, b2 / d2) if d2 > 0 else 1.0
    return delta * f + (1 - delta) * s


def estimar(rend: pd.DataFrame, metodo_mu: str = "contraido", contraccion: float = 0.5) -> tuple[pd.Series, pd.DataFrame]:
    cov = pd.DataFrame(ledoit_wolf(rend.to_numpy()) * DIAS, index=rend.columns, columns=rend.columns)
    hist = rend.mean() * DIAS
    mu = hist if metodo_mu == "historico" else (1 - contraccion) * hist + contraccion * hist.mean()
    return mu, cov


# ----------------------------------------------------------------------------------
# Optimización
# ----------------------------------------------------------------------------------
def _limites(n: int, wmin: float, wmax: float):
    wmax = max(wmax, 1.0 / n + 1e-9)
    wmin = min(wmin, 1.0 / n)
    return [(wmin, wmax)] * n


def _resolver(fun, n, wmin, wmax, extra=None, inicios=4, semilla=0):
    rng = np.random.default_rng(semilla)
    restr = [{"type": "eq", "fun": lambda w: w.sum() - 1}] + (extra or [])
    mejor = None
    for k in range(inicios):
        w0 = np.full(n, 1 / n) if k == 0 else rng.dirichlet(np.ones(n))
        r = minimize(fun, w0, method="SLSQP", bounds=_limites(n, wmin, wmax), constraints=restr,
                     options={"maxiter": 500, "ftol": 1e-12})
        if r.success and (mejor is None or r.fun < mejor.fun):
            mejor = r
    if mejor is None:
        return np.full(n, 1 / n)
    w = np.clip(mejor.x, 0, None)
    return w / w.sum()


def hrp(cov: pd.DataFrame) -> np.ndarray:
    c = cov.to_numpy()
    sd = np.sqrt(np.diag(c))
    corr = np.clip(c / np.outer(sd, sd), -1, 1)
    dist = np.sqrt(np.clip((1 - corr) / 2, 0, None))
    np.fill_diagonal(dist, 0)
    orden = leaves_list(linkage(squareform(dist, checks=False), method="single"))
    w = np.ones(len(c))
    grupos = [list(orden)]
    while grupos:
        grupos = [g[i:j] for g in grupos for i, j in ((0, len(g) // 2), (len(g) // 2, len(g))) if len(g) > 1]
        for k in range(0, len(grupos), 2):
            a, b = grupos[k], grupos[k + 1]
            va, vb = (_var_grupo(c, g) for g in (a, b))
            alfa = 1 - va / (va + vb)
            w[a] *= alfa
            w[b] *= 1 - alfa
    return w / w.sum()


def _var_grupo(c: np.ndarray, g: list[int]) -> float:
    sub = c[np.ix_(g, g)]
    iv = 1 / np.diag(sub)
    iv /= iv.sum()
    return float(iv @ sub @ iv)


def optimizar(mu: pd.Series, cov: pd.DataFrame, metodo: str, rf: float = 0.04, wmin: float = 0.0, wmax: float = 1.0) -> pd.Series:
    n = len(mu)
    m, s = mu.to_numpy(), cov.to_numpy()
    if metodo == "igual" or n == 1:
        w = np.full(n, 1 / n)
    elif metodo == "min_vol":
        w = _resolver(lambda w: w @ s @ w, n, wmin, wmax)
    elif metodo == "max_sharpe":
        w = _resolver(lambda w: -(w @ m - rf) / np.sqrt(max(w @ s @ w, 1e-12)), n, wmin, wmax)
    elif metodo == "paridad_riesgo":
        def f(w):
            rc = w * (s @ w)
            return float(np.sum((rc - rc.mean()) ** 2)) * 1e4
        w = _resolver(f, n, max(wmin, 1e-4), wmax)
    elif metodo == "hrp":
        w = hrp(cov)
    else:
        raise ValueError(metodo)
    return pd.Series(w, index=mu.index)


def objetivo_volatilidad(mu, cov, vol_obj: float, wmin=0.0, wmax=1.0) -> pd.Series:
    """Máximo rendimiento esperado con volatilidad ≤ vol_obj."""
    m, s = mu.to_numpy(), cov.to_numpy()
    extra = [{"type": "ineq", "fun": lambda w: vol_obj ** 2 - w @ s @ w}]
    return pd.Series(_resolver(lambda w: -(w @ m), len(mu), wmin, wmax, extra), index=mu.index)


def frontera(mu: pd.Series, cov: pd.DataFrame, wmin=0.0, wmax=1.0, puntos: int = 25) -> pd.DataFrame:
    m, s = mu.to_numpy(), cov.to_numpy()
    w_min = optimizar(mu, cov, "min_vol", wmin=wmin, wmax=wmax).to_numpy()
    r_lo = float(w_min @ m)
    w_hi = _resolver(lambda w: -(w @ m), len(m), wmin, wmax)
    r_hi = float(w_hi @ m)
    filas = []
    for r_obj in np.linspace(r_lo, r_hi, puntos):
        extra = [{"type": "eq", "fun": lambda w, r=r_obj: w @ m - r}]
        w = _resolver(lambda w: w @ s @ w, len(m), wmin, wmax, extra, inicios=2)
        filas.append({"rendimiento": float(w @ m), "volatilidad": float(np.sqrt(w @ s @ w))})
    return pd.DataFrame(filas)


def simular_carteras(mu: pd.Series, cov: pd.DataFrame, n: int = 10000, wmin=0.0, wmax=1.0, rf=0.04, semilla=1) -> pd.DataFrame:
    """Carteras al azar que respetan los límites de peso."""
    rng = np.random.default_rng(semilla)
    k = len(mu)
    wmax = max(wmax, 1 / k)
    w = rng.dirichlet(np.ones(k) * 0.7, size=n * 3)
    for _ in range(20):
        w = np.clip(w, wmin, wmax)
        w /= w.sum(axis=1, keepdims=True)
    ok = (w.max(axis=1) <= wmax + 1e-6) & (w.min(axis=1) >= wmin - 1e-6)
    w = w[ok][:n]
    m, s = mu.to_numpy(), cov.to_numpy()
    ret = w @ m
    vol = np.sqrt(np.einsum("ij,jk,ik->i", w, s, w))
    df = pd.DataFrame(w, columns=mu.index)
    df["rendimiento"], df["volatilidad"] = ret, vol
    df["sharpe"] = (ret - rf) / vol
    return df


def resumen(w: pd.Series, mu: pd.Series, cov: pd.DataFrame, rf: float) -> dict:
    s = cov.loc[w.index, w.index].to_numpy()
    v = float(np.sqrt(w @ s @ w))
    r = float(w @ mu.loc[w.index])
    return {"rendimiento": r, "volatilidad": v, "sharpe": (r - rf) / v if v > 0 else None}


def contribucion_riesgo(w: pd.Series, cov: pd.DataFrame) -> pd.Series:
    s = cov.loc[w.index, w.index].to_numpy()
    rc = w.to_numpy() * (s @ w.to_numpy())
    return pd.Series(rc / rc.sum(), index=w.index)


# ----------------------------------------------------------------------------------
# Prueba fuera de muestra y proyección
# ----------------------------------------------------------------------------------
def fuera_de_muestra(precios: pd.DataFrame, metodos: list[str], ventana_anios: float = 3, rf: float = 0.04,
                     wmin=0.0, wmax=1.0, metodo_mu="contraido", costo: float = 0.0005) -> pd.DataFrame:
    """Rendimiento diario de cada método rebalanceando cada trimestre con la historia previa solamente."""
    rend = rendimientos(precios)
    if len(rend) < DIAS * ventana_anios + 60:
        return pd.DataFrame()
    fechas = rend.index
    inicio = fechas[int(DIAS * ventana_anios)]
    cortes = [d for d in pd.Series(fechas, index=fechas).resample("QE").last() if d >= inicio]
    salida = {}
    for met in metodos:
        r_m = pd.Series(0.0, index=fechas[fechas > cortes[0]])
        w_actual = None
        for i, corte in enumerate(cortes):
            hist = rend.loc[:corte].iloc[-int(DIAS * ventana_anios):]
            mu, cov = estimar(hist, metodo_mu)
            w = optimizar(mu, cov, met, rf, wmin, wmax).to_numpy()
            fin = cortes[i + 1] if i + 1 < len(cortes) else fechas[-1]
            tramo = rend.loc[(rend.index > corte) & (rend.index <= fin)]
            if tramo.empty:
                continue
            giro = np.abs(w - w_actual).sum() if w_actual is not None else 1.0
            valor = np.cumprod(1 + tramo.to_numpy(), axis=0) * w   # cada activo deriva sin rebalancear
            total = valor.sum(axis=1)
            r = np.empty(len(tramo))
            r[0] = total[0] - 1
            r[1:] = total[1:] / total[:-1] - 1
            r[0] -= giro * costo
            r_m.loc[tramo.index] = r
            w_actual = valor[-1] / total[-1]
        salida[METODOS.get(met, met)] = r_m
    return pd.DataFrame(salida)


def proyeccion(r_diarios: pd.Series, anios: int, monto: float, n: int = 2000, bloque: int = 20, semilla: int = 7) -> dict:
    """Remuestreo por bloques de 20 días de los rendimientos históricos de la cartera."""
    r = r_diarios.dropna().to_numpy()
    rng = np.random.default_rng(semilla)
    h = anios * DIAS
    nb = int(np.ceil(h / bloque))
    inicios = rng.integers(0, max(1, len(r) - bloque), size=(n, nb))
    caminos = np.stack([np.concatenate([r[s:s + bloque] for s in fila])[:h] for fila in inicios])
    valor = monto * np.cumprod(1 + caminos, axis=1)
    pct = {p: np.percentile(valor, p, axis=0) for p in (5, 25, 50, 75, 95)}
    final = valor[:, -1]
    return {"percentiles": pd.DataFrame(pct, index=np.arange(1, h + 1) / DIAS),
            "final": {p: float(np.percentile(final, p)) for p in (5, 25, 50, 75, 95)},
            "prob_perdida": float((final < monto).mean()),
            "cagr_mediano": float((np.median(final) / monto) ** (1 / anios) - 1)}
