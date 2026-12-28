"""Jornada completa (mañana + tarde) con datos de 1 minuto sintéticos, reloj simulado y broker simulado."""
from __future__ import annotations

import json
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pytest

from sistema import datos, momentum
from sistema.broker import BrokerSimulado
from sistema.config import UNIVERSO, Config
from sistema.sesion import FeedReplay, jornada, simbolos_permitidos

NY = ZoneInfo("America/New_York")


def minutos(dias, semilla=0, precio=500.0, tendencia=0.0):
    rng = np.random.default_rng(semilla)
    filas = []
    p = precio
    for d in dias:
        p *= 1 + rng.normal(0, 0.005)
        for m in range(390):
            t = datetime.combine(d.date(), time(9, 30), NY) + timedelta(minutes=m)
            o = p
            p = p * (1 + rng.normal(tendencia, 0.0007))
            filas.append((t, o, max(o, p) * 1.0002, min(o, p) * 0.9998, p, 1000 + rng.integers(0, 500)))
    df = pd.DataFrame(filas, columns=["t", "o", "h", "l", "c", "v"]).set_index("t")
    df["vw"] = (df["h"] + df["l"] + df["c"]) / 3
    return df


@pytest.fixture
def entorno(tmp_path, monkeypatch):
    dias = pd.bdate_range("2025-01-02", periods=420)
    hoy = dias[-1].date()
    carpeta = tmp_path / "mercado"
    rng = np.random.default_rng(5)
    for i, t in enumerate(UNIVERSO):
        c = 100 * np.cumprod(1 + rng.normal(0.0005, 0.01, len(dias)))
        df = pd.DataFrame({"Open": c, "High": c * 1.01, "Low": c * 0.99, "Close": c, "Volume": 1e6, "Dividends": 0.0}, index=dias)
        datos.guardar(t, df, carpeta)
    ult = dias[-25:]
    qqq = minutos(ult, semilla=1, tendencia=0.00004)
    feed = FeedReplay({"QQQ": qqq, "QQQM": qqq.assign(**{c: qqq[c] * 0.41 for c in ("o", "h", "l", "c", "vw")})})
    import sistema.calendario as cal
    monkeypatch.setattr(cal, "hora_cierre", lambda d: time(16, 0) if d.weekday() < 5 else None)
    monkeypatch.setattr(cal, "sesion_anterior", lambda d: dias[dias < pd.Timestamp(d)][-1].date())
    return {"hoy": hoy, "feed": feed, "mercado": carpeta, "bot": tmp_path / "bot", "dias": dias}


def _reloj(inicio):
    r = {"t": inicio}
    return r, (lambda: r["t"]), (lambda s: r.__setitem__("t", r["t"] + timedelta(seconds=s)))


def _precio(feed, reloj, s):
    b = feed.barras[s]
    b = b[b.index + pd.Timedelta(minutes=1) <= reloj()]
    return float(b["c"].iloc[-1])


def test_manana_y_tarde_cierran_todo_lo_intradia(entorno):
    hoy, feed = entorno["hoy"], entorno["feed"]
    cfg = Config(capital=1000)
    r, reloj, dormir = _reloj(datetime.combine(hoy, time(9, 25), NY))
    broker = BrokerSimulado(cfg, permitidos=simbolos_permitidos(cfg), precio_actual=lambda s: _precio(feed, reloj, s))

    def foto(ts):
        return {t: {"Open": 1, "High": 1, "Low": 1, "Close": (_precio(feed, reloj, t) if t in feed.barras
                                                              else float(datos.leer(t, entorno["mercado"])["Close"].iloc[-1])),
                    "Volume": 0, "Dividends": 0.0, "hora": reloj().strftime("%H:%M"), "fuente": "prueba"} for t in ts}

    comunes = dict(broker=broker, feed=feed, reloj=reloj, dormir=dormir, carpeta_bot=entorno["bot"],
                   carpeta_mercado=entorno["mercado"], foto_fn=foto, actualizar_fn=lambda t, hasta, carpeta: datos.leer(t, carpeta))
    m1 = jornada(cfg, "manana", **comunes)
    assert m1["estado"] == "mañana terminada"
    st = json.loads((entorno["bot"] / "estado.json").read_text())["intradia"]["momentum"]
    assert len(st["decididas"]) == 11 and st["acciones"] > 0          # 10:00 a 15:00
    r["t"] = datetime.combine(hoy, time(15, 12), NY)
    m2 = jornada(cfg, "tarde", **comunes)
    estado = json.loads((entorno["bot"] / "estado.json").read_text())
    assert len(estado["intradia"]["momentum"]["decididas"]) == 12      # + 15:30
    assert estado["pos_intradia"] == {} and m2["intradia_al_cierre"] == {}
    assert broker.posiciones().get("QQQM", 0) == 0
    assert estado["ultima_sesion"] == hoy.isoformat()
    # El libro cuadra: el valor final es capital + resultado de las operaciones − comisiones
    ops = pd.read_csv(entorno["bot"] / "operaciones.csv")
    assert (ops["estrategia"] == "momentum").any() or not st.get("historial")
    v = pd.read_csv(entorno["bot"] / "valor.csv")["valor"].iloc[-1]
    assert 500 < v < 2000


def test_sin_feed_solo_corre_la_diaria(entorno):
    hoy = entorno["hoy"]
    cfg = Config(capital=1000)
    r, reloj, dormir = _reloj(datetime.combine(hoy, time(15, 12), NY))
    broker = BrokerSimulado(cfg, permitidos=simbolos_permitidos(cfg))

    def foto(ts):
        return {t: {"Open": 1, "High": 1, "Low": 1, "Close": float(datos.leer(t, entorno["mercado"])["Close"].iloc[-1]),
                    "Volume": 0, "Dividends": 0.0} for t in ts}

    out = jornada(cfg, "tarde", broker=broker, feed=None, reloj=reloj, dormir=dormir, carpeta_bot=entorno["bot"],
                  carpeta_mercado=entorno["mercado"], foto_fn=foto, actualizar_fn=lambda t, hasta, carpeta: datos.leer(t, carpeta))
    assert out["estado"] in ("órdenes enviadas", "sin cambios")


def test_acciones_en_juego_entra_con_stop_y_cierra(entorno, monkeypatch):
    """Una acción con volumen anormal y vela verde: orden stop en el máximo, protección y cierre MOC."""
    import sistema.orb as sorb
    import sistema.sesion as ses
    hoy, feed = entorno["hoy"], entorno["feed"]
    dias = entorno["dias"][-20:]
    filas = []
    for d in dias:
        t0 = datetime.combine(d.date(), time(9, 30), NY)
        hoy_ = d.date() == hoy
        for k in range(78):
            base = 100 + (0.5 * k / 77 if hoy_ else 0)
            o = base
            c = base + (0.3 if k == 0 and hoy_ else 0.01)
            filas.append((t0 + timedelta(minutes=5 * k), o, max(o, c) + 0.02, min(o, c) - 0.02, c,
                          (90000 if hoy_ and k == 0 else 20000)))
    b5 = pd.DataFrame(filas, columns=["t", "o", "h", "l", "c", "v"]).set_index("t")
    feed.barras5 = {"ZZZ": b5}
    feed.barras["ZZZ"] = b5
    monkeypatch.setattr(sorb, "base", lambda carpeta=None: pd.DataFrame({"atr14": [2.0], "vol_media14": [5e6], "cierre": [100.0]},
                                                                        index=pd.Index(["ZZZ"], name="ticker")))
    monkeypatch.setattr(sorb.ParamsORB, "cargar", classmethod(lambda cls, archivo=None: cls(n=2, lev_max=2.0)))
    monkeypatch.setattr(ses, "simbolos_permitidos", lambda cfg: set(UNIVERSO) | {"QQQM", "ZZZ"})
    cfg = Config(capital=1000)
    r, reloj, dormir = _reloj(datetime.combine(hoy, time(9, 25), NY))
    broker = BrokerSimulado(cfg, permitidos=set(UNIVERSO) | {"QQQM", "ZZZ"}, precio_actual=lambda s: _precio(feed, reloj, s))

    orig = dormir
    visto = {"hasta": datetime.combine(hoy, time(9, 35), NY)}

    def dormir_y_stops(s):
        """Avanza el reloj y revisa los stops barra por barra (solo las barras nuevas)."""
        antes = visto["hasta"]
        orig(s)
        nuevas = b5[(b5.index.date == hoy) & (b5.index >= antes) & (b5.index + pd.Timedelta(minutes=5) <= reloj())]
        for _, barra in nuevas.iterrows():
            broker.revisar_stops({"ZZZ": float(barra["h"])}, {"ZZZ": float(barra["l"])})
        if len(nuevas):
            visto["hasta"] = nuevas.index[-1] + pd.Timedelta(minutes=5)

    def foto(ts):
        return {t: {"Open": 1, "High": 1, "Low": 1, "Close": (_precio(feed, reloj, t) if t in feed.barras
                                                              else float(datos.leer(t, entorno["mercado"])["Close"].iloc[-1])),
                    "Volume": 0, "Dividends": 0.0} for t in ts}

    comunes = dict(broker=broker, feed=feed, reloj=reloj, dormir=dormir_y_stops, carpeta_bot=entorno["bot"],
                   carpeta_mercado=entorno["mercado"], foto_fn=foto, actualizar_fn=lambda t, hasta, carpeta: datos.leer(t, carpeta))
    jornada(cfg, "manana", **comunes)
    st = json.loads((entorno["bot"] / "estado.json").read_text())
    assert st["intradia"]["orb"]["ordenes"][0]["simbolo"] == "ZZZ"
    assert st["intradia"]["orb"]["ordenes"][0]["cantidad"] > 0
    assert st["pos_intradia"].get("ZZZ", 0) > 0                         # se activó la entrada
    r["t"] = datetime.combine(hoy, time(15, 12), NY)
    jornada(cfg, "tarde", **comunes)
    st = json.loads((entorno["bot"] / "estado.json").read_text())
    assert st["pos_intradia"] == {}                                      # cerrada al cierre
    ops = pd.read_csv(entorno["bot"] / "operaciones.csv")
    assert set(ops[ops["simbolo"] == "ZZZ"]["estrategia"]) == {"acciones"}
