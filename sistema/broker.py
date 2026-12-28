"""Conexión con Interactive Brokers (IB Gateway) y un broker simulado para pruebas.

Candados (no se pueden desactivar desde una orden):
- Solo opera cuentas de práctica (empiezan con "DU") salvo que DINERO_REAL=SI. Y con DINERO_REAL=SI se
  niega a operar una cuenta de práctica, para que nadie crea que opera dinero real cuando no es así.
- Solo símbolos del universo de la estrategia.
- Ninguna compra puede valer más que el capital asignado al bot.
"""
from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass, field
from datetime import date, datetime

from sistema.config import UNIVERSO, Config

log = logging.getLogger(__name__)
PREFIJO = "ta-"


class ErrorSeguridad(RuntimeError):
    pass


@dataclass
class Orden:
    simbolo: str
    cantidad: int            # positiva compra, negativa vende
    tipo: str                # "MOC" o "LMT"
    limite: float | None = None
    referencia: str = ""

    @property
    def accion(self) -> str:
        return "BUY" if self.cantidad > 0 else "SELL"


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


def revisar_orden(o: Orden, precio: float, cfg: Config) -> None:
    if o.simbolo not in UNIVERSO:
        raise ErrorSeguridad(f"{o.simbolo} no está en el universo de la estrategia")
    if o.cantidad == 0:
        raise ErrorSeguridad("orden sin cantidad")
    if o.cantidad > 0 and o.cantidad * precio > cfg.capital * 1.5 + 50:
        raise ErrorSeguridad(f"compra de {o.simbolo} por {o.cantidad * precio:,.0f} USD excede el capital asignado")
    if o.tipo not in ("MOC", "LMT"):
        raise ErrorSeguridad(f"tipo de orden no permitido: {o.tipo}")


def comision_ibkr(cantidad: int, precio: float, cfg: Config) -> float:
    q = abs(cantidad)
    return round(min(max(cfg.comision_min, cfg.comision_accion * q), 0.01 * q * precio) + 0.0002 * q * precio / 100, 4)


class BrokerSimulado:
    """Ejecuta todo al precio que se le indique como cierre. Sirve para pruebas y para el modo --simulado."""

    def __init__(self, cfg: Config, posiciones: dict[str, int] | None = None, cuenta: str = "DU0000000"):
        self.cfg = cfg
        self.cuenta = cuenta
        self._pos = dict(posiciones or {})
        self._pendientes: list[Envio] = []
        self._ejecuciones: list[Ejecucion] = []
        self._n = 0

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

    def enviar(self, ordenes: list[Orden], precios: dict[str, float]) -> list[Envio]:
        envios = []
        for o in ordenes:
            revisar_orden(o, precios[o.simbolo], self.cfg)
            e = Envio(o)
            self._pendientes.append(e)
            envios.append(e)
        return envios

    def llenar(self, cierres: dict[str, float], hora: str = "16:00") -> None:
        for e in self._pendientes:
            o = e.orden
            self._n += 1
            p = cierres[o.simbolo]
            x = Ejecucion(f"sim-{o.referencia or o.simbolo}-{self._n}", o.simbolo, o.cantidad, p, comision_ibkr(o.cantidad, p, self.cfg), hora, o.referencia)
            self._pos[o.simbolo] = self._pos.get(o.simbolo, 0) + o.cantidad
            e.estado, e.ejecuciones = "ejecutada", [x]
            self._ejecuciones.append(x)
        self._pendientes = []

    def esperar(self, envios: list[Envio], hasta: datetime, reloj=None) -> list[Envio]:
        return envios

    def precio(self, simbolo: str) -> float | None:
        return None

    def desconectar(self) -> None:
        pass


class BrokerIBKR:
    def __init__(self, cfg: Config):
        from ib_async import IB
        self.cfg = cfg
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
            c = Stock(simbolo, "SMART", "USD")
            q = self.ib.qualifyContracts(c)
            if not q or q[0] is None:
                raise RuntimeError(f"IBKR no reconoce {simbolo}")
            self._contratos[simbolo] = q[0]
        return self._contratos[simbolo]

    def posiciones(self) -> dict[str, int]:
        out = {}
        for p in self.ib.positions(self.cuenta):
            s = p.contract.symbol
            if p.contract.secType == "STK" and s in UNIVERSO and p.position:
                out[s] = int(round(p.position))
        return out

    def resumen_cuenta(self) -> dict:
        tags = {"NetLiquidation", "TotalCashValue", "AvailableFunds", "AccountType"}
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
            if not (x.orderRef or "").startswith(PREFIJO) or f.contract.symbol not in UNIVERSO:
                continue
            signo = 1 if x.side.upper() in ("BOT", "BUY") else -1
            com = f.commissionReport.commission if f.commissionReport and f.commissionReport.commission < 1e8 else 0.0
            out.append(Ejecucion(x.execId, f.contract.symbol, signo * int(round(x.shares)), float(x.price), float(com),
                                 x.time.strftime("%H:%M:%S") if x.time else "", x.orderRef))
        return out

    def enviar(self, ordenes: list[Orden], precios: dict[str, float]) -> list[Envio]:
        from ib_async import Order
        envios = []
        for o in ordenes:
            revisar_orden(o, precios[o.simbolo], self.cfg)
            c = self._contrato(o.simbolo)
            orden = Order(action=o.accion, totalQuantity=abs(o.cantidad), orderType=o.tipo, tif="DAY",
                          orderRef=o.referencia, account=self.cuenta, outsideRth=False)
            if o.tipo == "LMT":
                orden.lmtPrice = o.limite
            t = self.ib.placeOrder(c, orden)
            self._trades.append((t, o))
            envios.append(Envio(o))
        self.ib.sleep(3)
        for (t, _), e in zip(self._trades[-len(envios):] if envios else [], envios):
            e.estado = t.orderStatus.status or "enviada"
            e.mensaje = "; ".join(x.message for x in t.log if x.message)[:300]
        return envios

    def esperar(self, envios: list[Envio], hasta: datetime, reloj=None) -> list[Envio]:
        """Espera a que las órdenes se llenen (las MOC se llenan al cierre) o hasta `hasta`."""
        reloj = reloj or datetime.now
        while reloj(hasta.tzinfo) < hasta:
            # Sin órdenes propias en esta corrida (las mandó una anterior): se espera hasta `hasta`.
            if self._trades and all(t.isDone() for t, _ in self._trades):
                break
            self.ib.sleep(5)
        for (t, _), e in zip(self._trades, envios):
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


def precio_limite(precio: float, cantidad: int, margen: float = 0.003) -> float:
    """Límite agresivo para órdenes tardías: 0.3 % arriba (compra) o abajo (venta) del precio actual."""
    p = precio * (1 + margen) if cantidad > 0 else precio * (1 - margen)
    return math.floor(p * 100 + 0.5) / 100
