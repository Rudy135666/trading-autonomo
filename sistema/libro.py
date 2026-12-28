"""Libro del bot: el capital virtual que maneja dentro de la cuenta de práctica.

La cuenta de práctica de IBKR trae alrededor de 1 millón de USD; el bot solo usa CAPITAL_USD y lleva su
propia contabilidad aquí (efectivo, acciones, operaciones y valor diario), para que el resultado sea el que
tendrías con ese capital.

Archivos en datos/bot/:
- estado.json: efectivo, posiciones, última sesión y ejecuciones ya registradas.
- operaciones.csv: cada ejecución con precio y comisión.
- valor.csv: valor del libro al cierre de cada día.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import pandas as pd

from sistema.broker import PREFIJO_INTRA, Ejecucion
from sistema.config import BOT

COLUMNAS_OPS = ["fecha", "hora", "simbolo", "accion", "estrategia", "cantidad", "precio", "importe", "comision", "id", "referencia"]


def _estrategia(ref: str) -> str:
    if not ref.startswith(PREFIJO_INTRA):
        return "diaria"
    partes = ref.split("-")
    return {"m": "momentum", "o": "acciones"}.get(partes[4] if len(partes) > 4 else "", "intradía")
COLUMNAS_VALOR = ["fecha", "valor", "efectivo", "invertido", "rend_dia", "fuente"]


@dataclass
class Libro:
    carpeta: Path
    estado: dict

    @classmethod
    def cargar(cls, capital: float, carpeta: Path = BOT, hoy: date | None = None) -> "Libro":
        carpeta.mkdir(parents=True, exist_ok=True)
        f = carpeta / "estado.json"
        if f.exists():
            estado = json.loads(f.read_text(encoding="utf-8"))
        else:
            estado = {"capital_inicial": capital, "inicio": (hoy or date.today()).isoformat(), "efectivo": capital,
                      "posiciones": {}, "ultima_sesion": None, "pesos_previos": {}, "ejecuciones": []}
        return cls(carpeta, estado)

    # --- consulta -------------------------------------------------------------------
    @property
    def efectivo(self) -> float:
        return float(self.estado["efectivo"])

    @property
    def posiciones(self) -> dict[str, int]:
        """Posiciones de la estrategia diaria (las que se quedan de noche)."""
        return {k: int(v) for k, v in self.estado["posiciones"].items() if int(v)}

    @property
    def intradia(self) -> dict[str, int]:
        """Posiciones intradía abiertas (se cierran el mismo día). Negativo = corto."""
        return {k: int(v) for k, v in self.estado.setdefault("pos_intradia", {}).items() if int(v)}

    @property
    def todas(self) -> dict[str, int]:
        t = dict(self.posiciones)
        for s, q in self.intradia.items():
            t[s] = t.get(s, 0) + q
        return {k: v for k, v in t.items() if v}

    def valor_intradia(self, precios: dict[str, float]) -> float:
        return sum(q * precios[s] for s, q in self.intradia.items())

    def valor(self, precios: dict[str, float]) -> float:
        return self.efectivo + sum(q * precios[s] for s, q in self.posiciones.items()) + self.valor_intradia(precios)

    def ya_registrada(self, id_: str) -> bool:
        return id_ in self.estado["ejecuciones"]

    # --- cambios --------------------------------------------------------------------
    def aplicar(self, x: Ejecucion, fecha: date) -> bool:
        if self.ya_registrada(x.id):
            return False
        pos = self.estado.setdefault("pos_intradia", {}) if x.referencia.startswith(PREFIJO_INTRA) else self.estado["posiciones"]
        pos[x.simbolo] = int(pos.get(x.simbolo, 0)) + x.cantidad
        if pos[x.simbolo] == 0:
            pos.pop(x.simbolo)
        importe = x.cantidad * x.precio
        self.estado["efectivo"] = round(self.efectivo - importe - x.comision, 6)
        self.estado["ejecuciones"] = (self.estado["ejecuciones"] + [x.id])[-500:]
        fila = {"fecha": fecha.isoformat(), "hora": x.hora, "simbolo": x.simbolo, "accion": "compra" if x.cantidad > 0 else "venta",
                "estrategia": _estrategia(x.referencia),
                "cantidad": abs(x.cantidad), "precio": round(x.precio, 4), "importe": round(abs(importe), 2),
                "comision": round(x.comision, 4), "id": x.id, "referencia": x.referencia}
        f = self.carpeta / "operaciones.csv"
        pd.DataFrame([fila], columns=COLUMNAS_OPS).to_csv(f, mode="a", header=not f.exists(), index=False)
        return True

    def registrar_valor(self, fecha: date, precios: dict[str, float], fuente: str) -> dict:
        f = self.carpeta / "valor.csv"
        previo = pd.read_csv(f) if f.exists() else pd.DataFrame(columns=COLUMNAS_VALOR)
        previo = previo[previo["fecha"] != fecha.isoformat()]
        v = self.valor(precios)
        base = float(previo["valor"].iloc[-1]) if len(previo) else float(self.estado["capital_inicial"])
        fila = {"fecha": fecha.isoformat(), "valor": round(v, 2), "efectivo": round(self.efectivo, 2),
                "invertido": round(v - self.efectivo, 2), "rend_dia": round(v / base - 1, 6) if base else 0.0, "fuente": fuente}
        tabla = pd.concat([previo, pd.DataFrame([fila])], ignore_index=True).sort_values("fecha")
        tabla[COLUMNAS_VALOR].to_csv(f, index=False)
        return fila

    def guardar(self) -> None:
        (self.carpeta / "estado.json").write_text(json.dumps(self.estado, indent=1, ensure_ascii=False), encoding="utf-8")
