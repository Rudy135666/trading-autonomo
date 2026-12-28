"""Conexión con Interactive Brokers (IB Gateway) y un broker simulado para pruebas.

Candados (no se pueden desactivar desde una orden):
- Solo opera cuentas de práctica (empiezan con "DU") salvo que DINERO_REAL=SI. Y con DINERO_REAL=SI se
  niega a operar una cuenta de práctica, para que nadie crea que opera dinero real cuando no es así.
- Solo símbolos permitidos: los ETFs de la estrategia diaria, QQQM y las acciones del universo.
- Estrategia diaria (referencia "ta-"): ninguna compra vale más de 1.5 veces el capital.
- Intradía (referencia "ti-"): ninguna orden vale más que el capital × apalancamiento máximo, y los
  cortos solo si CORTOS no es "NO".
"""
from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass, field
from datetime import date, datetime

from sistema.config import UNIVERSO, Config

log = logging.getLogger(__name__)
PREFIJO = "ta-"            # estrategia diaria
PREFIJO_INTRA = "ti-"      # intradía
TIPOS = ("MOC", "LMT", "MKT", "STP")


class ErrorSeguridad(RuntimeError):
    pass


@dataclass
class Orden:
    simbolo: str
    cantidad: int            # positiva compra, negativa vende
    tipo: str                # MOC, LMT, MKT o STP
    limite: float | None = None
    referencia: str = ""
    stop: float | None = None          # precio de activación (STP)
    stop_perdida: float | None = None  # orden hija de protección (stop) para una entrada STP

    @property
    def accion(self) -> str:
        return "BUY" if self.cantidad > 0 else "SELL"

    @property
    def intradia(self) -> bool:
        return self.referencia.startswith(PREFIJO_INTRA)


@dataclass
class Ejecucion:
    id: str
    simbolo: str
    cantidad: int            # con signo
    precio: float
    comision: float
    hora: str
    referencia: str


@dataclass
class Envio:
    orden: Orden
    estado: str = "enviada"
    mensaje: str = ""
    ejecuciones: list[Ejecucion] = field(default_factory=list)


def revisar_cuenta(cuenta: str, cfg: Config) -> None:
    practica = cuenta.upper().startswith("DU")
    if not practica and not cfg.dinero_real:
        raise ErrorSeguridad(f"La cuenta {cuenta[:2]}*** no es de práctica y DINERO_REAL no está en SI: no se opera.")
    if practica and cfg.dinero_real:
        raise ErrorSeguridad("DINERO_REAL=SI pero la cuenta conectada es de práctica: revisa la configuración.")


def revisar_orden(o: Orden, precio: float, cfg: Config, permitidos: set[str] | None = None) -> None:
    permitidos = permitidos if permitidos is not None else set(UNIVERSO)
    if o.simbolo not in permitidos:
        raise ErrorSeguridad(f"{o.simbolo} no está entre los símbolos permitidos")
    if o.cantidad == 0:
        raise ErrorSeguridad("orden sin cantidad")
    if o.tipo not in TIPOS:
        raise ErrorSeguridad(f"tipo de orden no permitido: {o.tipo}")
    valor = abs(o.cantidad) * precio
    if o.intradia:
        if valor > cfg.capital * cfg.lev_intradia_max * 1.05 + 50:
            raise ErrorSeguridad(f"orden intradía de {o.simbolo} por {valor:,.0f} USD excede capital × {cfg.lev_intradia_max:g}")
    else:
        if o.simbolo not in UNIVERSO:
            raise ErrorSeguridad(f"la estrategia diaria no opera {o.simbolo}")
        if o.cantidad > 0 and valor > cfg.capital * 1.5 + 50:
            raise ErrorSeguridad(f"compra de {o.simbolo} por {valor:,.0f} USD excede el capital asignado")


def revisar_corto(o: Orden, posicion_actual: int, cfg: Config) -> None:
    if not cfg.cortos and posicion_actual + o.cantidad < 0:
        raise ErrorSeguridad(f"la orden dejaría a {o.simbolo} en corto y CORTOS=NO")


def comision_ibkr(cantidad: int, precio: float, cfg: Config) -> float:
    """IBKR Pro Tiered: 0.0035 USD por acción, mínimo 0.35, máximo 1 % del valor; más cuotas (~0.0003/acción)."""
    q = abs(cantidad)
    base = min(max(cfg.comision_min, cfg.comision_accion * q), 0.01 * q * precio)
    return round(base + 0.0003 * q, 4)


class BrokerSimulado:
    """Broker de pruebas. MKT se llena al precio que dé `precio_actual`; STP cuando `revisar_stops` ve que el
    precio cruzó; MOC con `llenar(cierres)`."""

    def __init__(self, cfg: Config, posiciones: dict[str, int] | None = None, cuenta: str = "DU0000000",
                 precio_actual=None, permitidos: set[str] | None = None):
        self.cfg = cfg
        self.cuenta = cuenta
        self.permitidos = permitidos
        self._pos = dict(posiciones or {})
        self._pendientes: list[Envio] = []
        self._ejecuciones: list[Ejecucion] = []
        self._n = 0
        self.precio_actual = precio_actual
        self.hora = "16:00"

    def conectar(self) -> str:
        revisar_cuenta(self.cuenta, self.cfg)
        return self.cuenta

    def posiciones(self) -> dict[str, int]:
        return {k: v for k, v in self._pos.items() if v}

    def ordenes_de_hoy(self, ref: str) -> list[str]:
        return [e.orden.referencia for e in self._pendientes if e.orden.referencia.startswith(ref)] + \
               [x.referencia for x in self._ejecuciones if x.referencia.startswith(ref)]

    def ejecuciones(self) -> list[Ejecucion]:
        return list(self._ejecuciones)

    def _ejecutar(self, o: Orden, p: float) -> Ejecucion:
        self._n += 1
        x = Ejecucion(f"sim-{o.referencia or o.simbolo}-{self._n}", o.simbolo, o.cantidad, p,
                      comision_ibkr(o.cantidad, p, self.cfg), self.hora, o.referencia)
        self._pos[o.simbolo] = self._pos.get(o.simbolo, 0) + o.cantidad
        self._ejecuciones.append(x)
        return x

    def enviar(self, ordenes: list[Orden], precios: dict[str, float]) -> list[Envio]:
        envios = []
        for o in ordenes:
            revisar_orden(o, precios[o.simbolo], self.cfg, self.permitidos)
            revisar_corto(o, self._pos.get(o.simbolo, 0), self.cfg)
            e = Envio(o)
            if o.tipo == "MKT" and self.precio_actual is not None:
                e.ejecuciones, e.estado = [self._ejecutar(o, self.precio_actual(o.simbolo))], "Filled"
            else:
                self._pendientes.append(e)
            envios.append(e)
        return envios

    def revisar_stops(self, maximos: dict[str, float], minimos: dict[str, float]) -> None:
        """Llena órdenes STP cuyo precio de activación quedó dentro del rango de la barra."""
        siguen = []
        for e in self._pendientes:
            o = e.orden
            if o.tipo == "STP" and o.simbolo in maximos:
                if (o.cantidad > 0 and maximos[o.simbolo] >= o.stop) or (o.cantidad < 0 and minimos[o.simbolo] <= o.stop):
                    e.ejecuciones, e.estado = [self._ejecutar(o, o.stop)], "Filled"
                    if o.stop_perdida:
                        hija = Orden(o.simbolo, -o.cantidad, "STP", referencia=o.referencia + "-sl", stop=o.stop_perdida)
                        siguen.append(Envio(hija))
                    continue
            siguen.append(e)
        self._pendientes = siguen

    def cancelar(self, prefijo: str) -> int:
        antes = len(self._pendientes)
        self._pendientes = [e for e in self._pendientes if not e.orden.referencia.startswith(prefijo)]
        return antes - len(self._pendientes)

    def llenar(self, cierres: dict[str, float], hora: str = "16:00") -> None:
        self.hora = hora
        siguen = []
        for e in self._pendientes:
            if e.orden.tipo in ("MOC", "LMT"):
                e.ejecuciones, e.estado = [self._ejecutar(e.orden, cierres[e.orden.simbolo])], "Filled"
            else:
                siguen.append(e)
        self._pendientes = [e for e in siguen if e.orden.tipo != "STP"]   # los stops vencen al cierre

    def esperar(self, envios: list[Envio], hasta: datetime, reloj=None) -> list[Envio]:
        return envios

    def precio(self, simbolo: str) -> float | None:
        return self.precio_actual(simbolo) if self.precio_actual else None

    def desconectar(self) -> None:
        pass


class BrokerIBKR:
    def __init__(self, cfg: Config, permitidos: set[str] | None = None):
        from ib_async import IB
        self.cfg = cfg
        self.permitidos = permitidos if permitidos is not None else set(UNIVERSO)
        self.ib = IB()
        self.cuenta = ""
        self._contratos = {}
        self._trades = []

    def conectar(self, intentos: int = 24, pausa: float = 10.0) -> str:
        """IB Gateway tarda 1-2 minutos en entrar después de arrancar: reintenta hasta ~4 minutos."""
        ultimo = None
        for i in range(intentos):
            try:
                self.ib.connect(self.cfg.host, self.cfg.puerto, clientId=self.cfg.client_id, timeout=20)
                cuentas = self.ib.managedAccounts()
                if not cuentas:
                    raise RuntimeError("IB Gateway no reporta cuentas")
                self.cuenta = cuentas[0]
                revisar_cuenta(self.cuenta, self.cfg)
                log.info("Conectado a IBKR, cuenta %s***", self.cuenta[:4])
                return self.cuenta
            except ErrorSeguridad:
                self.desconectar()
                raise
            except Exception as e:  # noqa: BLE001
                ultimo = e
                self.desconectar()
                log.info("IB Gateway aún no responde (intento %d): %s", i + 1, e)
                time.sleep(pausa)
        raise ConnectionError(f"No se pudo conectar a IB Gateway: {ultimo}")

    def _contrato(self, simbolo: str):
        from ib_async import Stock
        if simbolo not in self._contratos:
            c = Stock(simbolo.replace("-", " "), "SMART", "USD")
            q = self.ib.qualifyContracts(c)
            if not q or q[0] is None:
                raise RuntimeError(f"IBKR no reconoce {simbolo}")
            self._contratos[simbolo] = q[0]
        return self._contratos[simbolo]

    def posiciones(self) -> dict[str, int]:
        out = {}
        for p in self.ib.positions(self.cuenta):
            s = p.contract.symbol.replace(" ", "-")
            if p.contract.secType == "STK" and s in self.permitidos and p.position:
                out[s] = int(round(p.position))
        return out

    def resumen_cuenta(self) -> dict:
        tags = {"NetLiquidation", "TotalCashValue", "AvailableFunds", "AccountType", "BuyingPower"}
        return {v.tag: v.value for v in self.ib.accountSummary(self.cuenta) if v.tag in tags and v.currency in ("USD", "")}

    def ordenes_de_hoy(self, ref: str) -> list[str]:
        self.ib.reqAllOpenOrders()
        self.ib.sleep(1)
        abiertas = [t.order.orderRef for t in self.ib.openTrades() if (t.order.orderRef or "").startswith(ref)]
        hechas = [f.execution.orderRef for f in self.ib.reqExecutions() if (f.execution.orderRef or "").startswith(ref)]
        return abiertas + hechas

    def ejecuciones(self) -> list[Ejecucion]:
        out = []
        for f in self.ib.reqExecutions():
            x = f.execution
            ref = x.orderRef or ""
            s = f.contract.symbol.replace(" ", "-")
            if not ref.startswith((PREFIJO, PREFIJO_INTRA)) or s not in self.permitidos:
                continue
            signo = 1 if x.side.upper() in ("BOT", "BUY") else -1
            com = f.commissionReport.commission if f.commissionReport and 0 <= f.commissionReport.commission < 1e8 else 0.0
            out.append(Ejecucion(x.execId, s, signo * int(round(x.shares)), float(x.price), float(com),
                                 x.time.strftime("%H:%M:%S") if x.time else "", ref))
        return out

    def enviar(self, ordenes: list[Orden], precios: dict[str, float]) -> list[Envio]:
        from ib_async import Order
        envios, nuevos = [], []
        actuales = self.posiciones()
        for o in ordenes:
            revisar_orden(o, precios[o.simbolo], self.cfg, self.permitidos)
            revisar_corto(o, actuales.get(o.simbolo, 0), self.cfg)
            c = self._contrato(o.simbolo)
            orden = Order(action=o.accion, totalQuantity=abs(o.cantidad), orderType=o.tipo, tif="DAY",
                          orderRef=o.referencia, account=self.cuenta, outsideRth=False)
            if o.tipo == "LMT":
                orden.lmtPrice = o.limite
            if o.tipo == "STP":
                orden.auxPrice = o.stop
            if o.stop_perdida:
                orden.transmit = False
                padre = self.ib.placeOrder(c, orden)
                hija = Order(action="SELL" if o.cantidad > 0 else "BUY", totalQuantity=abs(o.cantidad), orderType="STP",
                             auxPrice=o.stop_perdida, parentId=padre.order.orderId, tif="DAY", transmit=True,
                             orderRef=o.referencia + "-sl", account=self.cuenta)
                self.ib.placeOrder(c, hija)
                t = padre
            else:
                t = self.ib.placeOrder(c, orden)
            self._trades.append((t, o))
            nuevos.append(t)
            envios.append(Envio(o))
        self.ib.sleep(2)
        for t, e in zip(nuevos, envios):
            e.estado = t.orderStatus.status or "enviada"
            e.mensaje = "; ".join(x.message for x in t.log if x.message)[:300]
        return envios

    def cancelar(self, prefijo: str) -> int:
        self.ib.reqAllOpenOrders()
        self.ib.sleep(1)
        n = 0
        for t in self.ib.openTrades():
            if (t.order.orderRef or "").startswith(prefijo):
                self.ib.cancelOrder(t.order)
                n += 1
        if n:
            self.ib.sleep(2)
        return n

    def esperar(self, envios: list[Envio], hasta: datetime, reloj=None) -> list[Envio]:
        """Espera a que las órdenes se llenen (las MOC se llenan al cierre) o hasta `hasta`."""
        reloj = reloj or datetime.now
        propias = [(t, o) for t, o in self._trades if any(e.orden is o for e in envios)]
        while reloj(hasta.tzinfo) < hasta:
            # Sin órdenes propias en esta corrida (las mandó una anterior): se espera hasta `hasta`.
            if propias and all(t.isDone() for t, _ in propias):
                break
            self.ib.sleep(5)
        for t, o in propias:
            for e in envios:
                if e.orden is o:
                    e.estado = t.orderStatus.status
                    e.mensaje = "; ".join(x.message for x in t.log if x.message)[:300]
        return envios

    def precio(self, simbolo: str) -> float | None:
        """Precio con retraso de 15 min (sin suscripción de datos). Solo de respaldo."""
        try:
            self.ib.reqMarketDataType(3)
            t = self.ib.reqMktData(self._contrato(simbolo), "", True, False)
            self.ib.sleep(3)
            p = t.last if t.last == t.last and t.last else t.close
            return float(p) if p and p == p and p > 0 else None
        except Exception as e:  # noqa: BLE001
            log.warning("IBKR no dio precio de %s: %s", simbolo, e)
            return None

    def desconectar(self) -> None:
        try:
            if self.ib.isConnected():
                self.ib.disconnect()
        except Exception:  # noqa: BLE001
            pass


def referencia(hoy: date) -> str:
    return f"{PREFIJO}{hoy.isoformat()}"


def referencia_intradia(hoy: date) -> str:
    return f"{PREFIJO_INTRA}{hoy.isoformat()}"


def precio_limite(precio: float, cantidad: int, margen: float = 0.003) -> float:
    """Límite agresivo para órdenes tardías: 0.3 % arriba (compra) o abajo (venta) del precio actual."""
    p = precio * (1 + margen) if cantidad > 0 else precio * (1 - margen)
    return math.floor(p * 100 + 0.5) / 100
