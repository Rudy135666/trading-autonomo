"""Pruebas del sistema: reglas, datos, libro, candados, sesión completa con broker simulado y horario."""
from __future__ import annotations

import json
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest

from sistema import backtest, datos, estrategia, horario
from sistema.broker import BrokerSimulado, Ejecucion, ErrorSeguridad, Orden, revisar_cuenta, revisar_orden
from sistema.config import UNIVERSO, Config
from sistema.libro import Libro
from sistema.operar import calcular_senal, planear, sesion

NY = ZoneInfo("America/New_York")


# ----------------------------------------------------------------------------------
# Datos sintéticos
# ----------------------------------------------------------------------------------
def serie(n=700, inicio="2023-01-02", semilla=0, deriva=0.0004, vol=0.012, precio=100.0, dividendo_cada=63):
    rng = np.random.default_rng(semilla)
    idx = pd.bdate_range(inicio, periods=n)
    r = rng.normal(deriva, vol, n)
    c = precio * np.cumprod(1 + r)
    o = c * (1 + rng.normal(0, 0.002, n))
    h = np.maximum(o, c) * (1 + np.abs(rng.normal(0, 0.004, n)))
    lo = np.minimum(o, c) * (1 - np.abs(rng.normal(0, 0.004, n)))
    div = np.zeros(n)
    if dividendo_cada:
        div[dividendo_cada::dividendo_cada] = c[dividendo_cada::dividendo_cada] * 0.004
    return pd.DataFrame({"Open": o, "High": h, "Low": lo, "Close": c, "Volume": 1e6, "Dividends": div}, index=idx)


@pytest.fixture
def mercado(tmp_path):
    carpeta = tmp_path / "mercado"
    hist = {}
    for i, t in enumerate(UNIVERSO):
        hist[t] = serie(semilla=i, precio=[400, 90, 70, 350, 80, 60, 95, 91.5][i], vol=0.012 if t != "BIL" else 0.0003)
        datos.guardar(t, hist[t], carpeta)
    return carpeta, hist


# ----------------------------------------------------------------------------------
# Reglas
# ----------------------------------------------------------------------------------
def test_tendencia_con_banda_conserva_estado():
    p = pd.Series([100.0] * 10 + [110.0] * 3 + [100.5] * 3 + [90.0] * 3)
    e = estrategia.tendencia(p, 10, 0.04)
    assert e.iloc[11] == 1.0          # arriba de SMA × 1.04
    assert e.iloc[14] == 1.0          # dentro de la banda: sigue dentro
    assert e.iloc[-1] == 0.0          # abajo de SMA × 0.96


def test_mezcla_reparte_exposicion_en_etfs_adyacentes():
    w = estrategia.mezcla(pd.Series([0, 0.5, 1, 1.5, 2, 2.5, 3]), ("A", "B", "C"))
    expo = w["A"] + 2 * w["B"] + 3 * w["C"]
    assert np.allclose(expo, [0, 0.5, 1, 1.5, 2, 2.5, 3])
    assert (w.sum(axis=1) <= 1 + 1e-12).all()


def test_pesos_suman_uno_y_no_hay_negativos(mercado):
    _, h = mercado
    adj = {t: datos.ajustar(h[t]) for t in ("SPY", "QQQ", "TLT")}
    w = estrategia.pesos_objetivo(adj["SPY"], adj["QQQ"]["Close"], adj["TLT"]["Close"])
    assert np.allclose(w.sum(axis=1), 1.0)
    assert (w >= -1e-12).all().all()
    assert list(w.columns) == UNIVERSO


def test_senal_en_vivo_es_igual_a_la_del_backtest(mercado):
    """La señal que calcula el bot con historia hasta ayer + foto de hoy es la misma que la del backtest
    para ese día (si la foto fuera el cierre)."""
    _, h = mercado
    adj = {t: datos.ajustar(h[t]) for t in ("SPY", "QQQ", "TLT")}
    w_bt = estrategia.pesos_objetivo(adj["SPY"], adj["QQQ"]["Close"], adj["TLT"]["Close"])
    for k in (300, 450, 520, 699):
        hoy = h["SPY"].index[k].date()
        foto = {t: h[t].iloc[k].to_dict() for t in ("SPY", "QQQ", "TLT")}
        w_vivo, _, _ = calcular_senal(h, foto, hoy)
        assert np.allclose(w_vivo.to_numpy(), w_bt.iloc[k].to_numpy(), atol=1e-9), hoy


# ----------------------------------------------------------------------------------
# Datos
# ----------------------------------------------------------------------------------
def test_ajuste_por_dividendos_igual_al_metodo_de_yahoo():
    df = serie(n=300)
    adj = datos.ajustar(df)
    # Yahoo: el día ex, el cierre previo se multiplica por (1 − dividendo / cierre previo)
    r_total = df["Close"] / (df["Close"].shift(1) - df["Dividends"]) - 1
    assert np.allclose(adj["Close"].pct_change().iloc[1:], r_total.iloc[1:], atol=1e-12)
    assert adj["Close"].iloc[-1] == pytest.approx(df["Close"].iloc[-1])


def test_actualizar_agrega_dias_y_detecta_splits(tmp_path):
    completo = serie(n=200)
    llamadas = []

    def falsa(ticker, inicio=None, periodo=None):
        llamadas.append(inicio or periodo)
        return completo if inicio is None else completo[completo.index >= pd.Timestamp(inicio)]

    datos.guardar("X", completo.iloc[:150], tmp_path)
    df = datos.actualizar("X", carpeta=tmp_path, descarga=falsa)
    assert len(df) == 200 and llamadas[-1] != "max"
    partido = completo.copy()
    partido[["Open", "High", "Low", "Close"]] /= 2     # split 2:1 retroactivo

    def falsa2(ticker, inicio=None, periodo=None):
        llamadas.append(inicio or periodo)
        return partido if inicio is None else partido[partido.index >= pd.Timestamp(inicio)]

    df = datos.actualizar("X", carpeta=tmp_path, descarga=falsa2)
    assert llamadas[-1] == "max" and df["Close"].iloc[0] == pytest.approx(partido["Close"].iloc[0], rel=1e-5)


# ----------------------------------------------------------------------------------
# Candados y libro
# ----------------------------------------------------------------------------------
def test_candados_de_cuenta_y_orden():
    cfg = Config(capital=1000)
    revisar_cuenta("DU123456", cfg)
    with pytest.raises(ErrorSeguridad):
        revisar_cuenta("U1234567", cfg)
    with pytest.raises(ErrorSeguridad):
        revisar_cuenta("DU123456", Config(capital=1000, dinero_real=True))
    with pytest.raises(ErrorSeguridad):
        revisar_orden(Orden("AAPL", 1, "MOC"), 200, cfg)
    with pytest.raises(ErrorSeguridad):
        revisar_orden(Orden("TQQQ", 100, "MOC"), 60, cfg)       # 6,000 USD con capital de 1,000
    with pytest.raises(ErrorSeguridad):
        revisar_orden(Orden("SPY", 1, "TRAIL"), 400, cfg)


def test_libro_registra_una_sola_vez(tmp_path):
    lib = Libro.cargar(1000, tmp_path, date(2026, 1, 5))
    x = Ejecucion("e1", "SSO", 5, 90.0, 0.35, "16:00", "ta-2026-01-05-SSO")
    assert lib.aplicar(x, date(2026, 1, 5)) and not lib.aplicar(x, date(2026, 1, 5))
    assert lib.posiciones == {"SSO": 5}
    assert lib.efectivo == pytest.approx(1000 - 450 - 0.35)
    assert lib.valor({"SSO": 100.0}) == pytest.approx(1049.65)


def test_planear_redondea_respeta_efectivo_y_tolerancia(tmp_path):
    cfg = Config(capital=1000)
    lib = Libro.cargar(1000, tmp_path)
    precios = {"SSO": 90.0, "QLD": 80.0, "TLT": 95.0}
    pesos = {"SSO": 0.5, "QLD": 0.5}
    ords, _ = planear(pesos, lib, precios, cfg, {}, "ta-x")
    q = {o.simbolo: o.cantidad for o in ords}
    assert q == {"SSO": 5, "QLD": 6}
    assert sum(q[s] * precios[s] * 1.01 for s in q) <= 1000
    # Mismo objetivo y desviación pequeña: no se opera
    lib.estado["posiciones"] = {"SSO": 5, "QLD": 6}
    lib.estado["efectivo"] = 1000 - 450 - 480
    ords, _ = planear(pesos, lib, precios, cfg, pesos, "ta-x")
    assert ords == []
    # Desviación grande (el SSO subió mucho): se rebalancea
    ords, _ = planear(pesos, lib, {**precios, "SSO": 180.0}, cfg, pesos, "ta-x")
    assert any(o.simbolo == "SSO" and o.cantidad < 0 for o in ords)


# ----------------------------------------------------------------------------------
# Sesión completa con broker simulado
# ----------------------------------------------------------------------------------
def _sesion(mercado, tmp_path, k, cfg=None, broker=None, modo="simulado"):
    carpeta, h = mercado
    hoy = h["SPY"].index[k].date()
    reloj_t = [datetime.combine(hoy, time(15, 41), NY)]
    foto = {t: {**h[t].iloc[k].to_dict(), "hora": "15:40", "fuente": "prueba"} for t in UNIVERSO}
    cfg = cfg or Config(capital=1000)
    import sistema.calendario as cal
    orig_h, orig_a = cal.hora_cierre, cal.sesion_anterior
    cal.hora_cierre = lambda d: time(16, 0) if d.weekday() < 5 else None
    cal.sesion_anterior = lambda d: h["SPY"].index[h["SPY"].index < pd.Timestamp(d)][-1].date()
    try:
        return sesion(cfg, modo, broker=broker, reloj=lambda: reloj_t[0], dormir=lambda s: None,
                      foto_fn=lambda ts: {t: foto[t] for t in ts}, actualizar_fn=lambda t, hasta, carpeta: datos.leer(t, carpeta),
                      carpeta_bot=tmp_path / "bot", carpeta_mercado=carpeta)
    finally:
        cal.hora_cierre, cal.sesion_anterior = orig_h, orig_a


def test_sesion_simulada_completa_y_no_repite(mercado, tmp_path):
    r = _sesion(mercado, tmp_path, 500)
    assert r["estado"] in ("órdenes enviadas", "sin cambios")
    estado = json.loads((tmp_path / "bot" / "estado.json").read_text())
    assert estado["ultima_sesion"] == r["fecha"]
    # el libro quedó invertido según los pesos objetivo (salvo redondeo)
    if r["ordenes"]:
        assert estado["posiciones"]
        assert (tmp_path / "bot" / "operaciones.csv").exists()
        assert estado["efectivo"] >= -1.0
    assert _sesion(mercado, tmp_path, 500)["estado"] == "ya operado"


def test_varios_dias_sin_desviarse_del_capital(mercado, tmp_path):
    for k in range(480, 520):
        _sesion(mercado, tmp_path, k)
    v = pd.read_csv(tmp_path / "bot" / "valor.csv")
    assert len(v) == 40 and v["valor"].between(500, 2000).all()
    assert json.loads((tmp_path / "bot" / "estado.json").read_text())["efectivo"] > -5


def test_pausa_no_envia(mercado, tmp_path):
    r = _sesion(mercado, tmp_path, 500, cfg=Config(capital=1000, pausa=True))
    assert r["estado"] == "pausa"
    assert not (tmp_path / "bot" / "operaciones.csv").exists()


def test_no_reenvia_si_ya_hay_ordenes_de_hoy(mercado, tmp_path):
    _, h = mercado
    hoy = h["SPY"].index[500].date()
    b = BrokerSimulado(Config(capital=1000))
    b.enviar([Orden("SSO", 1, "MOC", referencia=f"ta-{hoy.isoformat()}-SSO")], {"SSO": 90.0})
    r = _sesion(mercado, tmp_path, 500, broker=b)
    assert r["estado"] == "órdenes ya enviadas"


def test_cuenta_real_bloqueada(mercado, tmp_path):
    with pytest.raises(ErrorSeguridad):
        _sesion(mercado, tmp_path, 500, broker=BrokerSimulado(Config(capital=1000), cuenta="U9999999"))


# ----------------------------------------------------------------------------------
# Horario (sin dependencias)
# ----------------------------------------------------------------------------------
@pytest.mark.parametrize("hora,toca", [(time(14, 30), False), (time(15, 5), True), (time(15, 35), True),
                                       (time(15, 57), False), (time(16, 30), False)])
def test_horario_dia_normal(hora, toca, monkeypatch):
    monkeypatch.setattr(horario, "cierre_de", lambda d: time(16, 0))
    monkeypatch.setattr(horario, "ya_operado", lambda d: False)
    assert horario.decidir(datetime.combine(date(2026, 3, 10), hora, NY))[0] is toca


def test_horario_cierre_anticipado_festivo_y_ya_operado(monkeypatch):
    monkeypatch.setattr(horario, "cierre_de", lambda d: time(13, 0))
    monkeypatch.setattr(horario, "ya_operado", lambda d: False)
    assert horario.decidir(datetime.combine(date(2026, 11, 27), time(12, 15), NY))[0]
    assert not horario.decidir(datetime.combine(date(2026, 11, 27), time(15, 15), NY))[0]
    monkeypatch.setattr(horario, "cierre_de", lambda d: None)
    assert not horario.decidir(datetime.combine(date(2026, 12, 25), time(15, 15), NY))[0]
    monkeypatch.setattr(horario, "cierre_de", lambda d: time(16, 0))
    monkeypatch.setattr(horario, "ya_operado", lambda d: True)
    assert not horario.decidir(datetime.combine(date(2026, 3, 10), time(15, 15), NY))[0]


def test_espera_para_arrancar_gateway(monkeypatch):
    monkeypatch.setattr(horario, "cierre_de", lambda d: time(16, 0))
    monkeypatch.setattr(horario, "ya_operado", lambda d: False)
    toca, espera, _ = horario.decidir(datetime.combine(date(2026, 3, 10), time(15, 13), NY))
    assert toca and espera == 11 * 60     # arranca IB Gateway a las 15:24 (decisión de las 15:30)


# ----------------------------------------------------------------------------------
# Backtest
# ----------------------------------------------------------------------------------
def test_simulador_sin_operar_no_cobra_y_sigue_al_activo():
    idx = pd.bdate_range("2024-01-01", periods=50)
    r = pd.DataFrame({t: 0.001 for t in UNIVERSO}, index=idx)
    w = pd.DataFrame(0.0, index=idx, columns=UNIVERSO)
    w["SPY"] = 1.0
    sim = backtest.simular(w, r, backtest.Costos(1000))
    assert sim["ordenes"].sum() == 1
    assert sim["neto"].iloc[1:].sum() == pytest.approx(0.001 * 49)


def test_horario_manana(monkeypatch):
    monkeypatch.setattr(horario, "cierre_de", lambda d: time(16, 0))
    monkeypatch.setattr(horario, "manana_hecha", lambda d: False)
    toca, espera, _ = horario.decidir_manana(datetime.combine(date(2026, 3, 10), time(9, 12), NY))
    assert toca and espera == 6 * 60
    assert not horario.decidir_manana(datetime.combine(date(2026, 3, 10), time(15, 0), NY))[0]
    monkeypatch.setattr(horario, "cierre_de", lambda d: time(13, 0))
    assert not horario.decidir_manana(datetime.combine(date(2026, 11, 27), time(9, 12), NY))[0]
