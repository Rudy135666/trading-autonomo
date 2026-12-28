import numpy as np
import pandas as pd
import pytest

from sistema import portafolio as pf


@pytest.fixture
def precios():
    rng = np.random.default_rng(3)
    idx = pd.bdate_range("2016-01-01", periods=252 * 6)
    k = 6
    corr = 0.3 + 0.7 * np.eye(k)
    vol = np.array([0.15, 0.25, 0.35, 0.2, 0.1, 0.3]) / np.sqrt(252)
    cov = corr * np.outer(vol, vol)
    r = rng.multivariate_normal(np.array([0.08, 0.12, 0.15, 0.1, 0.04, 0.09]) / 252, cov, size=len(idx))
    return pd.DataFrame(100 * np.cumprod(1 + r, axis=0), index=idx, columns=list("ABCDEF"))


def test_optimizadores_respetan_limites(precios):
    mu, cov = pf.estimar(pf.rendimientos(precios))
    for m in pf.METODOS:
        w = pf.optimizar(mu, cov, m, rf=0.03, wmin=0.0, wmax=0.4)
        assert w.sum() == pytest.approx(1.0, abs=1e-6)
        assert (w >= -1e-9).all()
        if m not in ("hrp", "igual"):
            assert (w <= 0.4 + 1e-6).all(), m


def test_min_vol_y_max_sharpe_son_optimos_en_muestra(precios):
    mu, cov = pf.estimar(pf.rendimientos(precios))
    sims = pf.simular_carteras(mu, cov, n=3000, rf=0.03)
    mv = pf.resumen(pf.optimizar(mu, cov, "min_vol"), mu, cov, 0.03)
    ms = pf.resumen(pf.optimizar(mu, cov, "max_sharpe", rf=0.03), mu, cov, 0.03)
    assert mv["volatilidad"] <= sims["volatilidad"].min() + 1e-6
    assert ms["sharpe"] >= sims["sharpe"].max() - 1e-6


def test_paridad_de_riesgo_iguala_contribuciones(precios):
    mu, cov = pf.estimar(pf.rendimientos(precios))
    rc = pf.contribucion_riesgo(pf.optimizar(mu, cov, "paridad_riesgo"), cov)
    assert rc.max() - rc.min() < 0.01


def test_ledoit_wolf_es_definida_positiva(precios):
    c = pf.ledoit_wolf(pf.rendimientos(precios).to_numpy())
    assert np.all(np.linalg.eigvalsh(c) > 0)


def test_fuera_de_muestra_y_proyeccion(precios):
    oos = pf.fuera_de_muestra(precios, ["max_sharpe", "igual", "hrp"], ventana_anios=2)
    assert set(oos.columns) == {"Máximo Sharpe", "Pesos iguales", "HRP (jerárquica)"}
    assert len(oos) > 252 * 3 and oos.abs().max().max() < 0.2
    pr = pf.proyeccion(oos["Pesos iguales"], anios=3, monto=1000, n=300)
    p = pr["percentiles"]
    assert len(p) == 3 * 252 and (p[5] <= p[50]).all() and (p[50] <= p[95]).all()
    assert 0 <= pr["prob_perdida"] <= 1


def test_frontera_es_creciente(precios):
    mu, cov = pf.estimar(pf.rendimientos(precios))
    f = pf.frontera(mu, cov, puntos=8)
    assert (np.diff(f["rendimiento"]) >= -1e-6).all()
    assert (np.diff(f["volatilidad"]) >= -1e-4).all()
