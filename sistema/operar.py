"""Sesión diaria del bot. La corre GitHub Actions minutos antes del cierre, con IB Gateway ya levantado.

    python -m sistema.operar              # sesión normal: espera a la hora de decisión, opera y registra
    python -m sistema.operar --revisar    # conecta, calcula señal y órdenes, NO envía nada
    python -m sistema.operar --simulado   # todo igual pero con un broker simulado (sin IBKR)
    python -m sistema.operar --ahora      # no espera a la hora de decisión (pruebas)

Pasos: (1) actualiza precios hasta ayer, (2) a las 15:40 toma la foto de precios, (3) calcula la señal,
(4) concilia el libro con IBKR, (5) manda órdenes al cierre (MOC), (6) espera las ejecuciones y registra.
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import sys
import time as _time
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from sistema import avisos, calendario, datos, estrategia
from sistema.broker import BrokerIBKR, BrokerSimulado, ErrorSeguridad, Orden, comision_ibkr, precio_limite, referencia
from sistema.config import BOT, UNIVERSO, Config
from sistema.libro import Libro

NY = ZoneInfo("America/New_York")
MX = ZoneInfo("America/Mexico_City")
SENAL = ["SPY", "QQQ", "TLT"]
log = logging.getLogger("bot")


# ----------------------------------------------------------------------------------
# Bitácora
# ----------------------------------------------------------------------------------
class _Formato(logging.Formatter):
    def format(self, r):
        t = datetime.fromtimestamp(r.created, NY)
        return f"{t:%H:%M:%S} NY ({t.astimezone(MX):%H:%M} CDMX) {r.levelname:<7} {r.getMessage()}"


def bitacora(hoy: date, carpeta: Path = BOT) -> None:
    (carpeta / "bitacora").mkdir(parents=True, exist_ok=True)
    raiz = logging.getLogger()
    raiz.setLevel(logging.INFO)
    for h in list(raiz.handlers):
        raiz.removeHandler(h)
    for h in (logging.FileHandler(carpeta / "bitacora" / f"{hoy.isoformat()}.log", encoding="utf-8"), logging.StreamHandler(sys.stdout)):
        h.setFormatter(_Formato())
        raiz.addHandler(h)
    for ruidoso in ("ib_async", "yfinance", "urllib3", "peewee"):
        logging.getLogger(ruidoso).setLevel(logging.WARNING)


# ----------------------------------------------------------------------------------
# Plan de órdenes
# ----------------------------------------------------------------------------------
def planear(pesos: dict[str, float], libro: Libro, precios: dict[str, float], cfg: Config,
            previos: dict[str, float], ref: str, extra_valor: float = 0.0) -> tuple[list[Orden], dict]:
    """Acciones enteras: objetivo = piso(peso × valor / precio). Se opera un ETF si su peso objetivo cambió
    o si se desvió más de la tolerancia (igual que el backtest). Las compras se recortan si no alcanza el
    efectivo (con 1 % de colchón por si el precio sube hacia el cierre)."""
    pos = libro.posiciones
    # extra_valor: lo intradía abierto, que se cierra al mismo cierre (su valor vuelve al efectivo)
    valor = libro.efectivo + extra_valor + sum(q * precios[s] for s, q in pos.items())
    detalle = {"valor": round(valor, 2), "efectivo": round(libro.efectivo + extra_valor, 2), "lineas": []}
    deltas = {}
    for s in UNIVERSO:
        w = float(pesos.get(s, 0.0))
        q = pos.get(s, 0)
        if w <= 0 and q == 0:
            continue
        p = precios.get(s)
        if not p:
            raise RuntimeError(f"sin precio de {s}")
        deseado = math.floor(w * valor / p) if w > 0 else 0
        cambio = abs(w - float(previos.get(s, -1.0))) > 1e-9
        desvio = abs(q * p / valor - w) > cfg.tolerancia if valor > 0 else True
        if deseado != q and (cambio or desvio or w == 0):
            deltas[s] = deseado - q
        detalle["lineas"].append({"simbolo": s, "peso": round(w, 4), "actual": q, "objetivo": deseado, "precio": round(p, 2)})
    ventas = sum(-d * precios[s] * 0.99 - comision_ibkr(d, precios[s], cfg) for s, d in deltas.items() if d < 0)
    compras = {s: d for s, d in deltas.items() if d > 0}
    costo = sum(d * precios[s] * 1.01 + comision_ibkr(d, precios[s], cfg) for s, d in compras.items())
    disponible = libro.efectivo + extra_valor + ventas
    if compras and costo > disponible:
        f = max(0.0, disponible) / costo
        for s in compras:
            deltas[s] = math.floor(compras[s] * f)
        detalle["recorte_compras"] = round(f, 4)
    ordenes = [Orden(s, d, "MOC", referencia=f"{ref}-{s}") for s, d in deltas.items() if d != 0]
    ordenes.sort(key=lambda o: o.cantidad)   # ventas primero
    return ordenes, detalle


# ----------------------------------------------------------------------------------
# Sesión
# ----------------------------------------------------------------------------------
def _guardar_json(nombre: str, contenido: dict, carpeta: Path = BOT) -> None:
    carpeta.mkdir(parents=True, exist_ok=True)
    (carpeta / nombre).write_text(json.dumps(contenido, indent=1, ensure_ascii=False, default=str), encoding="utf-8")


def preparar_historia(hoy: date, carpeta_mercado: Path, actualizar=datos.actualizar) -> dict[str, pd.DataFrame]:
    """Precios crudos hasta ayer. Si Yahoo falla se usa lo guardado, pero debe llegar a la sesión anterior."""
    previa = calendario.sesion_anterior(hoy)
    hist = {}
    for t in UNIVERSO:
        try:
            hist[t] = actualizar(t, hasta=hoy, carpeta=carpeta_mercado)
        except Exception as e:  # noqa: BLE001
            log.warning("No se pudo actualizar %s (%s); uso lo guardado", t, e)
            hist[t] = datos.leer(t, carpeta_mercado)
        hist[t] = hist[t][hist[t].index < pd.Timestamp(hoy)]
    for t in SENAL:
        ultimo = hist[t].index[-1].date() if len(hist[t]) else None
        if ultimo != previa:
            raise RuntimeError(f"historia de {t} incompleta: último día {ultimo}, se esperaba {previa}")
    return hist


def calcular_senal(hist: dict[str, pd.DataFrame], foto: dict[str, dict], hoy: date) -> tuple[pd.Series, dict, pd.DataFrame]:
    faltan = [t for t in SENAL if t not in foto]
    if faltan:
        raise RuntimeError(f"sin precio en vivo de {faltan}: no se puede calcular la señal")
    spx = datos.ajustar(datos.con_hoy(hist["SPY"], foto["SPY"], hoy))
    ndx = datos.ajustar(datos.con_hoy(hist["QQQ"], foto["QQQ"], hoy))["Close"]
    tlt = datos.ajustar(datos.con_hoy(hist["TLT"], foto["TLT"], hoy))["Close"]
    s = estrategia.senales(spx, ndx, tlt)
    w = estrategia.pesos_desde_senales(s)
    return w.iloc[-1], estrategia.explicar(s.iloc[-1], w.iloc[-1]), s


def sesion(cfg: Config, modo: str = "normal", broker=None, reloj=None, dormir=_time.sleep, foto_fn=datos.foto_yahoo,
           actualizar_fn=datos.actualizar, carpeta_bot: Path = BOT, carpeta_mercado: Path | None = None,
           esperar_hora: bool = True, libro: Libro | None = None, cerrar_broker: bool = True) -> dict:
    reloj = reloj or (lambda: datetime.now(NY))
    carpeta_mercado = carpeta_mercado or datos.MERCADO
    ahora = reloj()
    hoy = ahora.date()
    resumen = {"fecha": hoy.isoformat(), "modo": modo, "inicio": ahora.strftime("%H:%M:%S"), "estado": "iniciada"}
    cierre_t = calendario.hora_cierre(hoy)
    if cierre_t is None:
        log.info("Hoy %s no hay sesión en NYSE.", hoy)
        return {**resumen, "estado": "sin sesión"}
    cierre = datetime.combine(hoy, cierre_t, NY)
    decision = cierre - timedelta(minutes=cfg.minutos_antes_cierre)
    libro = libro or Libro.cargar(cfg.capital, carpeta_bot, hoy)
    if modo != "revisar" and libro.estado.get("ultima_sesion") == hoy.isoformat():
        log.info("Ya se operó hoy; nada que hacer.")
        return {**resumen, "estado": "ya operado"}
    log.info("Sesión %s (%s). Capital del bot: %.2f USD. Cierre %s NY, decisión %s NY.", hoy, modo, cfg.capital,
             cierre.strftime("%H:%M"), decision.strftime("%H:%M"))

    hist = preparar_historia(hoy, carpeta_mercado, actualizar_fn)
    log.info("Historia lista hasta %s.", hist["SPY"].index[-1].date())

    if esperar_hora and reloj() < decision:
        faltan = (decision - reloj()).total_seconds()
        if faltan > 3600:
            raise RuntimeError(f"Faltan {faltan / 60:.0f} min para la hora de decisión ({decision:%H:%M} NY). "
                               "Corre en modo revisar o entre las 15:00 y las 15:50 NY.")
        log.info("Espero %.0f s hasta la hora de decisión.", faltan)
        dormir(max(0.0, faltan))

    broker = broker or (BrokerSimulado(cfg, posiciones=libro.todas) if modo == "simulado" else BrokerIBKR(cfg))
    cuenta = broker.conectar()
    resumen["cuenta"] = cuenta[:4] + "***"
    try:
        intra = libro.intradia
        foto = foto_fn(UNIVERSO + [s for s in intra if s not in UNIVERSO])
        for t in UNIVERSO + [s for s in intra if s not in UNIVERSO]:
            if t not in foto:
                p = broker.precio(t)
                if p:
                    foto[t] = {"Open": p, "High": p, "Low": p, "Close": p, "Volume": 0.0, "Dividends": 0.0,
                               "hora": reloj().strftime("%H:%M"), "fuente": "ibkr (15 min de retraso)"}
        precios = {t: float(f["Close"]) for t, f in foto.items()}
        resumen["precios"] = {t: {"precio": round(p, 2), "hora": foto[t].get("hora"), "fuente": foto[t].get("fuente")} for t, p in precios.items()}

        w, detalle, _ = calcular_senal(hist, foto, hoy)
        resumen["senal"] = detalle
        log.info("Señal: S&P %.1fx, Nasdaq %.1fx, refugio %s, reversión %s. Pesos %s", detalle["exposicion_sp500"],
                 detalle["exposicion_nasdaq"], detalle["refugio"], "sí" if detalle["reversion_activa"] else "no", detalle["pesos"])
        _guardar_json("senal_hoy.json" if modo != "revisar" else "senal_revision.json",
                      {"fecha": hoy.isoformat(), "hora": reloj().strftime("%H:%M"), **detalle}, carpeta_bot)

        # Ejecuciones que falten de corridas anteriores (por ejemplo si una se cayó antes de registrar)
        for x in broker.ejecuciones():
            if not x.referencia.startswith(referencia(hoy)) and libro.aplicar(x, hoy):
                log.warning("Ejecución pendiente registrada: %s %+d @ %.2f", x.simbolo, x.cantidad, x.precio)
        real = broker.posiciones()
        if real != libro.todas:
            log.warning("Posiciones distintas. Libro: %s | IBKR: %s", libro.todas, real)
            resumen["aviso_posiciones"] = {"libro": libro.todas, "ibkr": real}
        extra = 0.0
        for s_, q_ in libro.intradia.items():
            if s_ in precios:
                extra += q_ * precios[s_]
            else:
                log.warning("Sin precio de %s (intradía abierto); se valúa en cero para el plan", s_)

        ref = referencia(hoy)
        ya = broker.ordenes_de_hoy(ref)
        ordenes, plan = planear(w.to_dict(), libro, precios, cfg, libro.estado.get("pesos_previos", {}), ref, extra)
        resumen["plan"] = plan
        resumen["ordenes"] = [{"simbolo": o.simbolo, "cantidad": o.cantidad, "tipo": o.tipo} for o in ordenes]
        if ya:
            log.warning("Ya hay órdenes de hoy en IBKR (%s): no se envían otra vez.", ", ".join(sorted(set(ya))))
            ordenes, envios = [], []
            resumen["estado"] = "órdenes ya enviadas"
        elif modo == "revisar":
            log.info("Modo revisar: órdenes que se mandarían: %s", resumen["ordenes"] or "ninguna")
            return {**resumen, "estado": "revisado (sin enviar)"}
        elif cfg.pausa:
            log.warning("BOT EN PAUSA: no se envían órdenes. Plan: %s", resumen["ordenes"] or "ninguna")
            libro.estado["ultima_sesion"] = hoy.isoformat()
            libro.guardar()
            return {**resumen, "estado": "pausa"}

        if ordenes:
            t = reloj()
            if t <= cierre - timedelta(minutes=cfg.corte_moc_min):
                tipo = "MOC"
            elif t <= cierre - timedelta(minutes=cfg.corte_mkt_min):
                tipo = "LMT"
            else:
                raise RuntimeError("Demasiado tarde para mandar órdenes hoy")
            for o in ordenes:
                o.tipo = tipo
                if tipo == "LMT":
                    o.limite = precio_limite(precios[o.simbolo], o.cantidad)
            envios = broker.enviar(ordenes, precios)
            for e in envios:
                log.info("Orden %s %s %d %s → %s %s", e.orden.tipo, e.orden.accion, abs(e.orden.cantidad), e.orden.simbolo, e.estado, e.mensaje)
            resumen["estado"] = "órdenes enviadas"
        elif not ya:
            log.info("Sin cambios: no hay órdenes que mandar.")
            envios = []
            resumen["estado"] = "sin cambios"
        libro.estado["ultima_sesion"] = hoy.isoformat()
        libro.estado["pesos_previos"] = {k: round(float(v), 10) for k, v in w.items()}
        libro.guardar()

        if ordenes or ya or libro.intradia:
            limite = cierre + timedelta(minutes=4)
            if isinstance(broker, BrokerSimulado):
                broker.llenar(precios)
            envios = broker.esperar(envios, limite)
            resumen["envios"] = [{"simbolo": e.orden.simbolo, "cantidad": e.orden.cantidad, "estado": e.estado, "mensaje": e.mensaje}
                                 for e in envios]
        nuevas = 0
        for x in broker.ejecuciones():
            if libro.aplicar(x, hoy):
                nuevas += 1
                precios[x.simbolo] = x.precio
                log.info("Ejecutada: %s %+d @ %.2f (comisión %.2f)", x.simbolo, x.cantidad, x.precio, x.comision)
        if ordenes and nuevas < len(ordenes):
            log.warning("Se ejecutaron %d de %d órdenes; las faltantes se reconcilian en la próxima corrida.", nuevas, len(ordenes))
        libro.guardar()
        fila = libro.registrar_valor(hoy, {s: precios.get(s, 0.0) for s in libro.todas}, "bot (precio de ejecución o 15:40)")
        resumen["valor"] = fila
        resumen["posiciones"] = libro.posiciones
        resumen["efectivo"] = round(libro.efectivo, 2)
        log.info("Libro: valor %.2f USD, efectivo %.2f, posiciones %s", fila["valor"], libro.efectivo, libro.posiciones)
        return resumen
    finally:
        if cerrar_broker:
            broker.desconectar()


def probar_conexion(cfg: Config) -> dict:
    """Solo conecta y lee la cuenta: no calcula señal ni manda nada. Sirve en cualquier día y hora."""
    b = BrokerIBKR(cfg)
    try:
        cuenta = b.conectar()
        r = {"cuenta": cuenta[:4] + "***", "practica": cuenta.upper().startswith("DU"), "resumen": b.resumen_cuenta(),
             "posiciones_del_universo": b.posiciones(), "contratos": {}}
        for t in UNIVERSO:
            try:
                c = b._contrato(t)
                r["contratos"][t] = f"ok ({c.primaryExchange or c.exchange})"
            except Exception as e:  # noqa: BLE001
                r["contratos"][t] = f"error: {e}"
        r["precio_spy_retrasado"] = b.precio("SPY")
        log.info("Conexión OK: %s", json.dumps(r, ensure_ascii=False, default=str))
        return r
    finally:
        b.desconectar()


def main() -> int:
    a = argparse.ArgumentParser(description=__doc__)
    a.add_argument("--conexion", action="store_true", help="solo prueba la conexión con IBKR")
    a.add_argument("--revisar", action="store_true", help="no envía órdenes")
    a.add_argument("--simulado", action="store_true", help="broker simulado, sin IBKR")
    a.add_argument("--ahora", action="store_true", help="no espera a la hora de decisión")
    args = a.parse_args()
    modo = "revisar" if args.revisar else "simulado" if args.simulado else "normal"
    hoy = datetime.now(NY).date()
    carpeta = BOT if modo != "simulado" else BOT.parent / "simulado"
    bitacora(hoy, carpeta)
    cfg = Config.cargar()
    if args.conexion:
        try:
            probar_conexion(cfg)
            return 0
        except Exception as e:  # noqa: BLE001
            log.error("La prueba de conexión falló: %s", e)
            return 1
    try:
        r = sesion(cfg, modo, esperar_hora=not args.ahora, carpeta_bot=carpeta)
    except ErrorSeguridad as e:
        log.error("CANDADO DE SEGURIDAD: %s", e)
        r = {"fecha": hoy.isoformat(), "modo": modo, "estado": "bloqueado por seguridad", "error": str(e)}
        _guardar_json("ultima_sesion.json", r, carpeta)
        avisos.avisar(f"⛔ Bot bloqueado por seguridad: {e}")
        return 2
    except Exception as e:  # noqa: BLE001
        log.exception("Error en la sesión: %s", e)
        r = {"fecha": hoy.isoformat(), "modo": modo, "estado": "error", "error": str(e)}
        _guardar_json("ultima_sesion.json", r, carpeta)
        avisos.avisar(f"⚠️ Error en la sesión del bot: {e}")
        return 1
    r["fin"] = datetime.now(NY).strftime("%H:%M:%S")
    if modo != "revisar":
        _guardar_json("ultima_sesion.json", r, carpeta)
    avisos.avisar(avisos.resumen_sesion(r))
    log.info("Fin: %s", r.get("estado"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
