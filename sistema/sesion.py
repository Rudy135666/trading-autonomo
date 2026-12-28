"""Jornada completa del bot: intradía (momentum del Nasdaq y acciones en juego) + estrategia diaria.

GitHub corta los trabajos a las 6 horas, así que el día se reparte en dos corridas:
- mañana (9:25 → ~15:01 NY): prepara el día, opera el momentum de 10:00 a 15:00 y las acciones en juego.
- tarde (~15:12 → 16:05 NY): decisión de las 15:30, a las 15:40 cierra todo lo intradía con órdenes al
  cierre (MOC) y corre la estrategia diaria; espera las ejecuciones y registra el día.
Lo que queda abierto entre corridas vive en IBKR (posiciones y stops) y en datos/bot/estado.json.

    python -m sistema.sesion --fase manana
    python -m sistema.sesion --fase tarde
    python -m sistema.sesion --fase completa --simulado     (todo el día con broker simulado)
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import time as _time
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from sistema import avisos, calendario, datos, momentum, operar
from sistema import orb as sorb
from sistema.broker import (PREFIJO_INTRA, BrokerIBKR, BrokerSimulado, ErrorSeguridad, Orden, referencia_intradia)
from sistema.config import BOT, CONFIG, MERCADO, UNIVERSO, Config
from sistema.libro import Libro

NY = ZoneInfo("America/New_York")
log = logging.getLogger("bot")
FIN_MANANA = time(15, 1)          # la corrida de la mañana termina después de la decisión de las 15:00


def simbolos_permitidos(cfg: Config) -> set[str]:
    s = set(UNIVERSO) | {cfg.momentum_simbolo}
    f = CONFIG / "universo.csv"
    if f.exists():
        s |= set(pd.read_csv(f)["ticker"].astype(str))
    return s


def hora_de(hoy: date, minuto: int) -> datetime:
    """Momento en que termina la barra del minuto `minuto` (0 = 9:30)."""
    return datetime.combine(hoy, time(9, 30), NY) + timedelta(minutes=minuto + 1)


# ----------------------------------------------------------------------------------
# Datos en vivo
# ----------------------------------------------------------------------------------
class FeedAlpaca:
    """Barras de 1 minuto: historia (SIP, días anteriores) y del día (IEX, tiempo real gratis)."""

    def __init__(self):
        from sistema.alpaca import Alpaca
        self.cli = Alpaca()
        if not self.cli.disponible:
            raise RuntimeError("Faltan ALPACA_API_KEY / ALPACA_SECRET_KEY para los datos intradía")

    def historia_1m(self, simbolo: str, hoy: date, dias: int = 35) -> pd.DataFrame:
        ini = pd.Timestamp(hoy - timedelta(days=dias)).tz_localize(NY).tz_convert("UTC").strftime("%Y-%m-%dT%H:%M:%SZ")
        fin = pd.Timestamp(hoy).tz_localize(NY).tz_convert("UTC").strftime("%Y-%m-%dT%H:%M:%SZ")
        return self.cli.barras(simbolo, ini, fin, minutos=1, ajuste="split")

    def hoy_1m(self, simbolos: list[str], hoy: date, hasta: datetime) -> dict[str, pd.DataFrame]:
        ini = datetime.combine(hoy, time(9, 30), NY).astimezone(ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:%M:%SZ")
        b = self.cli.barras_varias(simbolos, ini, minutos=1, feed="iex")
        return {s: df[df.index + pd.Timedelta(minutes=1) <= hasta] for s, df in b.items()}

    def _5m(self, simbolos, ini: datetime, fin: datetime | None) -> dict[str, pd.DataFrame]:
        from sistema.universo import para_alpaca
        mapa = {para_alpaca(s): s for s in simbolos}
        u = lambda x: x.astimezone(ZoneInfo("UTC")).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
        b = self.cli.barras_varias(list(mapa), u(ini), u(fin) if fin else None, minutos=5, feed="iex")
        return {mapa.get(k, k): v for k, v in b.items()}

    def historia_5m(self, simbolos: list[str], hoy: date, dias: int = 25) -> dict[str, pd.DataFrame]:
        """Solo la primera vela (9:30-9:35) de los días anteriores, que es lo que usa el volumen relativo."""
        out: dict[str, list] = {}
        d = hoy - timedelta(days=dias)
        while d < hoy:
            if d.weekday() < 5:
                ini = datetime.combine(d, time(9, 30), NY)
                for s, df in self._5m(simbolos, ini, ini + timedelta(minutes=5)).items():
                    out.setdefault(s, []).append(df)
            d += timedelta(days=1)
        return {s: pd.concat(v) for s, v in out.items()}

    def hoy_5m(self, simbolos: list[str], hoy: date, hasta: datetime) -> dict[str, pd.DataFrame]:
        b = self._5m(simbolos, datetime.combine(hoy, time(9, 30), NY), None)
        return {s: df[df.index + pd.Timedelta(minutes=5) <= hasta] for s, df in b.items()}


class FeedReplay:
    """Repite barras históricas de 1 minuto como si fueran en vivo (pruebas y simulaciones)."""

    def __init__(self, barras: dict[str, pd.DataFrame], barras5: dict[str, pd.DataFrame] | None = None):
        self.barras = barras
        self.barras5 = barras5 or {}

    def historia_1m(self, simbolo: str, hoy: date, dias: int = 35) -> pd.DataFrame:
        b = self.barras[simbolo]
        return b[(b.index.date < hoy) & (b.index.date >= hoy - timedelta(days=dias))]

    def hoy_1m(self, simbolos: list[str], hoy: date, hasta: datetime) -> dict[str, pd.DataFrame]:
        out = {}
        for s in simbolos:
            b = self.barras[s]
            b = b[b.index.date == hoy]
            out[s] = b[b.index + pd.Timedelta(minutes=1) <= hasta]
        return out

    def historia_5m(self, simbolos, hoy, dias=25):
        return {s: b[(b.index.date < hoy)] for s, b in self.barras5.items() if s in simbolos}

    def hoy_5m(self, simbolos, hoy, hasta):
        return {s: b[(b.index.date == hoy) & (b.index + pd.Timedelta(minutes=5) <= hasta)] for s, b in self.barras5.items() if s in simbolos}


# ----------------------------------------------------------------------------------
# Jornada
# ----------------------------------------------------------------------------------
@dataclass
class Contexto:
    cfg: Config
    broker: object
    feed: object
    libro: Libro
    hoy: date
    cierre: datetime
    reloj: object
    dormir: object
    estado: dict

    def esperar_hasta(self, t: datetime) -> None:
        falta = (t - self.reloj()).total_seconds()
        if falta > 0:
            self.dormir(falta)

    def aplicar_ejecuciones(self) -> int:
        n = 0
        for x in self.broker.ejecuciones():
            if self.libro.aplicar(x, self.hoy):
                n += 1
                log.info("Ejecutada: %s %+d @ %.2f (%s)", x.simbolo, x.cantidad, x.precio, x.referencia)
        return n

    def guardar(self) -> None:
        self.libro.estado["intradia"] = self.estado
        self.libro.guardar()


def _precio_ultimo(barras: dict[str, pd.DataFrame], s: str) -> float | None:
    b = barras.get(s)
    return float(b["c"].iloc[-1]) if b is not None and len(b) else None


def preparar_momentum(ctx: Contexto) -> momentum.Momentum | None:
    cfg, st = ctx.cfg, ctx.estado.setdefault("momentum", {})
    try:
        m = momentum.preparar(ctx.feed.historia_1m("QQQ", ctx.hoy), ctx.hoy, lev_max=cfg.momentum_lev_max, cortos=cfg.cortos)
    except Exception as e:  # noqa: BLE001
        log.error("Momentum sin historia suficiente: %s", e)
        return None
    m.posicion = int(st.get("posicion", 0))
    if st.get("apertura"):
        m.apertura = float(st["apertura"])
    return m


def fijar_apertura(ctx: Contexto, m: momentum.Momentum) -> None:
    """Con la primera barra del día: apertura de QQQ y acciones de QQQM para todo el día."""
    st = ctx.estado["momentum"]
    if st.get("acciones") is not None and m.apertura:
        return
    ctx.esperar_hasta(hora_de(ctx.hoy, 0) + timedelta(seconds=8))
    b = ctx.feed.hoy_1m(["QQQ", ctx.cfg.momentum_simbolo], ctx.hoy, ctx.reloj())
    if b.get("QQQ") is None or b["QQQ"].empty or b.get(ctx.cfg.momentum_simbolo) is None or b[ctx.cfg.momentum_simbolo].empty:
        raise RuntimeError("sin barras de apertura de QQQ/QQQM")
    m.apertura = float(b["QQQ"]["o"].iloc[0])
    p = float(b[ctx.cfg.momentum_simbolo]["o"].iloc[0])
    capital = ctx.libro.valor(precios_libro(ctx.libro, b)) * ctx.cfg.momentum_peso
    q = int(capital * m.apalancamiento // p)
    st.update({"apertura": m.apertura, "acciones": q, "precio_apertura": p, "apalancamiento": round(m.apalancamiento, 3),
               "sigma_15_30": round(float(m.sigma[359]), 5)})
    log.info("Momentum: apertura QQQ %.2f, apalancamiento %.2f, %d acciones de %s (%.2f c/u)", m.apertura,
             m.apalancamiento, q, ctx.cfg.momentum_simbolo, p)
    ctx.guardar()


def precios_libro(libro: Libro, barras: dict[str, pd.DataFrame] | None = None) -> dict[str, float]:
    """Precio para valuar cada posición: barra del día si la hay; si no, último cierre guardado."""
    out = {}
    for s in libro.todas:
        p = _precio_ultimo(barras or {}, s)
        if p is None:
            df = datos.leer(s)
            p = float(df["Close"].iloc[-1]) if len(df) else 0.0
        out[s] = p
    return out


def decidir_momentum(ctx: Contexto, m: momentum.Momentum, t: int) -> None:
    st = ctx.estado["momentum"]
    hechas = st.setdefault("decididas", [])
    if t in hechas:
        return
    ctx.esperar_hasta(hora_de(ctx.hoy, t) + timedelta(seconds=8))
    ctx.aplicar_ejecuciones()
    sim = ctx.cfg.momentum_simbolo
    b = ctx.feed.hoy_1m(["QQQ", sim], ctx.hoy, ctx.reloj())
    _, precio, vwap = momentum.precio_y_vwap(b["QQQ"], t)
    antes = m.posicion
    nuevo = m.decidir(t, precio, vwap)
    objetivo = nuevo * int(st.get("acciones") or 0)
    actual = ctx.libro.intradia.get(sim, 0)
    hora = hora_de(ctx.hoy, t).strftime("%H:%M")
    log.info("Momentum %s: QQQ %.2f, VWAP %.2f, límites %.2f / %.2f → %s", hora, precio, vwap,
             *m.limites(t), {1: "largo", -1: "corto", 0: "fuera"}[nuevo])
    if objetivo != actual:
        p = _precio_ultimo(b, sim) or float(st.get("precio_apertura"))
        o = Orden(sim, objetivo - actual, "MKT", referencia=f"{referencia_intradia(ctx.hoy)}-m-{t:03d}")
        for e in ctx.broker.enviar([o], {sim: p}):
            log.info("Orden MKT %s %d %s → %s %s", o.accion, abs(o.cantidad), sim, e.estado, e.mensaje)
        for _ in range(12):
            if ctx.aplicar_ejecuciones() or ctx.libro.intradia.get(sim, 0) == objetivo:
                break
            ctx.dormir(5)
    hechas.append(t)
    st["posicion"] = nuevo
    st.setdefault("historial", []).append({"hora": hora, "precio": round(precio, 2), "vwap": round(vwap, 2), "antes": antes, "despues": nuevo})
    ctx.guardar()


def preparar_orb(ctx: Contexto) -> tuple[sorb.ParamsORB, pd.DataFrame, dict] | None:
    p = sorb.ParamsORB.cargar()
    if not p.activo or ctx.estado.get("orb", {}).get("enviado"):
        return None
    p.cortos = p.cortos and ctx.cfg.cortos
    try:
        b = sorb.base()
        simbolos = [s for s in b.index if s in simbolos_permitidos(ctx.cfg) and s not in UNIVERSO]
        hist = ctx.feed.historia_5m(simbolos, ctx.hoy)
        v1 = {s: sorb.volumen_primera_historico(df, ctx.hoy) for s, df in hist.items()}
        log.info("Acciones en juego: historia de %d acciones lista", sum(1 for x in v1.values() if x))
        return p, b, v1
    except Exception as e:  # noqa: BLE001
        log.error("Acciones en juego: no se pudo preparar (%s); hoy no se operan", e)
        return None


def abrir_orb(ctx: Contexto, prep) -> None:
    p, b, v1 = prep
    ctx.esperar_hasta(datetime.combine(ctx.hoy, time(9, 35, 8), NY))
    simbolos = [s for s, x in v1.items() if x]
    hoy5 = ctx.feed.hoy_5m(simbolos, ctx.hoy, ctx.reloj())
    velas = {s: v for s, df in hoy5.items() if (v := sorb.primera_vela(df, ctx.hoy))}
    notas = None
    if p.filtro != "ninguno" and hasattr(ctx.feed, "cli"):
        previos = sorb.candidatos(velas, v1, b, sorb.ParamsORB(**{**sorb.resumen_params(p), "n": p.n * 4, "filtro": "ninguno"}))
        notas = sorb.notas_del_dia(ctx.feed.cli, previos["simbolo"].tolist() if len(previos) else [], ctx.hoy, ctx.reloj(),
                                   calendario.sesion_anterior(ctx.hoy))
    cand = sorb.candidatos(velas, v1, b, p, notas)
    capital = ctx.libro.valor(precios_libro(ctx.libro))
    ords = sorb.ordenes(cand, capital, p, ctx.hoy)
    st = ctx.estado.setdefault("orb", {})
    st.update({"enviado": True, "velas": len(velas), "candidatos": cand.round(4).to_dict("records") if len(cand) else [],
               "ordenes": [{"simbolo": o.simbolo, "cantidad": o.cantidad, "entrada": o.stop, "stop": o.stop_perdida} for o in ords]})
    if ords and not ctx.cfg.pausa:
        for e in ctx.broker.enviar(ords, {o.simbolo: o.stop for o in ords}):
            o = e.orden
            log.info("Acciones en juego: %s %d %s con stop de entrada %.2f y protección %.2f → %s %s", o.accion, abs(o.cantidad),
                     o.simbolo, o.stop, o.stop_perdida, e.estado, e.mensaje)
    else:
        log.info("Acciones en juego: sin órdenes (%d velas, %d candidatas)", len(velas), len(cand))
    ctx.guardar()


def cerrar_intradia(ctx: Contexto) -> list[Orden]:
    """Cancela stops/entradas pendientes y manda MOC para todo lo intradía abierto."""
    ref = referencia_intradia(ctx.hoy)
    n = ctx.broker.cancelar(ref)
    if n:
        log.info("Canceladas %d órdenes intradía pendientes", n)
    ctx.aplicar_ejecuciones()
    abiertas = ctx.libro.intradia
    if not abiertas:
        return []
    b = ctx.feed.hoy_1m(list(abiertas), ctx.hoy, ctx.reloj())
    precios = precios_libro(ctx.libro, b)
    ordenes = [Orden(s, -q, "MOC", referencia=f"{ref}-{'m' if s == ctx.cfg.momentum_simbolo else 'o'}-cierre-{s}")
               for s, q in abiertas.items()]
    for e in ctx.broker.enviar(ordenes, precios):
        log.info("Cierre intradía MOC %s %d %s → %s", e.orden.accion, abs(e.orden.cantidad), e.orden.simbolo, e.estado)
    ctx.estado["cierre_enviado"] = True
    ctx.guardar()
    return ordenes


def jornada(cfg: Config, fase: str, broker=None, feed=None, reloj=None, dormir=_time.sleep, carpeta_bot: Path = BOT,
            carpeta_mercado: Path | None = None, foto_fn=datos.foto_yahoo, actualizar_fn=datos.actualizar) -> dict:
    reloj = reloj or (lambda: datetime.now(NY))
    hoy = reloj().date()
    cierre_t = calendario.hora_cierre(hoy)
    if cierre_t is None:
        log.info("Hoy %s no hay sesión en NYSE.", hoy)
        return {"fecha": hoy.isoformat(), "fase": fase, "estado": "sin sesión"}
    cierre = datetime.combine(hoy, cierre_t, NY)
    libro = Libro.cargar(cfg.capital, carpeta_bot, hoy)
    st = libro.estado.get("intradia") or {}
    if st.get("fecha") != hoy.isoformat():
        st = {"fecha": hoy.isoformat(), "momentum": {}}
    permitidos = simbolos_permitidos(cfg)
    broker = broker or BrokerIBKR(cfg, permitidos)
    ctx = Contexto(cfg, broker, feed, libro, hoy, cierre, reloj, dormir, st)
    resumen = {"fecha": hoy.isoformat(), "fase": fase, "inicio": reloj().strftime("%H:%M:%S")}
    corto = cierre_t < time(16, 0)
    intradia = cfg.intradia and not corto and feed is not None
    if cfg.intradia and corto:
        log.info("Cierre anticipado: hoy no se opera intradía.")
    try:
        if fase in ("manana", "completa") and intradia:
            ctx.esperar_hasta(datetime.combine(hoy, time(9, 27), NY))
            resumen["cuenta"] = broker.conectar()[:4] + "***"
            ctx.aplicar_ejecuciones()
            m = preparar_momentum(ctx)
            prep_orb = preparar_orb(ctx)
            if m is not None and not cfg.pausa:
                fijar_apertura(ctx, m)
            if prep_orb is not None and reloj() < datetime.combine(hoy, time(10, 30), NY):
                abrir_orb(ctx, prep_orb)
            if m is not None and not cfg.pausa:
                limite = FIN_MANANA if fase == "manana" else time(16, 0)
                for t in momentum.DECISIONES:
                    if hora_de(hoy, t).time() > limite:
                        break
                    if reloj() > hora_de(hoy, t) + timedelta(minutes=10):
                        continue            # decisión vieja (la corrida empezó tarde)
                    decidir_momentum(ctx, m, t)
            resumen["momentum"] = {k: v for k, v in ctx.estado.get("momentum", {}).items() if k != "historial"}
            resumen["acciones_en_juego"] = ctx.estado.get("orb", {}).get("ordenes", [])
            if fase == "manana":
                return {**resumen, "estado": "mañana terminada", "intradia": libro.intradia}
        if fase in ("tarde", "completa"):
            if fase == "tarde" and intradia:
                resumen["cuenta"] = broker.conectar()[:4] + "***"
                ctx.aplicar_ejecuciones()
                m = preparar_momentum(ctx)
                if m is not None and not cfg.pausa:
                    if m.apertura is None or ctx.estado["momentum"].get("acciones") is None:
                        fijar_apertura(ctx, m)
                    for t in momentum.DECISIONES:
                        if hora_de(hoy, t).time() > FIN_MANANA and reloj() <= hora_de(hoy, t) + timedelta(minutes=10):
                            decidir_momentum(ctx, m, t)
            elif fase == "tarde":
                resumen["cuenta"] = broker.conectar()[:4] + "***"
            ctx.esperar_hasta(cierre - timedelta(minutes=cfg.minutos_antes_cierre))
            if libro.intradia or ctx.estado.get("momentum", {}).get("decididas") or ctx.estado.get("orb", {}).get("ordenes"):
                cerrar_intradia(ctx)
            r = operar.sesion(cfg, "normal" if not isinstance(broker, BrokerSimulado) else "simulado", broker=broker,
                              reloj=reloj, dormir=dormir, foto_fn=foto_fn, actualizar_fn=actualizar_fn, carpeta_bot=carpeta_bot,
                              carpeta_mercado=carpeta_mercado, esperar_hora=True, libro=libro, cerrar_broker=False)
            ctx.guardar()
            return {**resumen, **r, "fase": fase, "intradia_al_cierre": libro.intradia}
        return {**resumen, "estado": "nada que hacer"}
    finally:
        ctx.guardar()
        broker.desconectar()


def main() -> int:
    a = argparse.ArgumentParser(description=__doc__)
    a.add_argument("--fase", choices=["manana", "tarde", "completa"], required=True)
    a.add_argument("--simulado", action="store_true")
    args = a.parse_args()
    hoy = datetime.now(NY).date()
    carpeta = BOT if not args.simulado else BOT.parent / "simulado"
    operar.bitacora(hoy, carpeta)
    cfg = Config.cargar()
    try:
        feed = FeedAlpaca() if cfg.intradia else None
    except Exception as e:  # noqa: BLE001
        log.error("Sin datos intradía (%s): hoy solo corre la estrategia diaria.", e)
        feed = None
    broker = BrokerSimulado(cfg, permitidos=simbolos_permitidos(cfg)) if args.simulado else None
    try:
        r = jornada(cfg, args.fase, broker=broker, feed=feed, carpeta_bot=carpeta)
    except ErrorSeguridad as e:
        log.error("CANDADO DE SEGURIDAD: %s", e)
        operar._guardar_json("ultima_sesion.json", {"fecha": hoy.isoformat(), "fase": args.fase, "estado": "bloqueado por seguridad",
                                                    "error": str(e)}, carpeta)
        avisos.avisar(f"⛔ Bot bloqueado por seguridad: {e}")
        return 2
    except Exception as e:  # noqa: BLE001
        log.exception("Error en la jornada: %s", e)
        operar._guardar_json("ultima_sesion.json", {"fecha": hoy.isoformat(), "fase": args.fase, "estado": "error", "error": str(e)}, carpeta)
        avisos.avisar(f"⚠️ Error en la jornada ({args.fase}): {e}")
        return 1
    r["fin"] = datetime.now(NY).strftime("%H:%M:%S")
    operar._guardar_json("ultima_sesion.json" if args.fase != "manana" else "ultima_manana.json", r, carpeta)
    if args.fase != "manana":
        avisos.avisar(avisos.resumen_sesion(r))
    log.info("Fin de la fase %s: %s", args.fase, r.get("estado"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
