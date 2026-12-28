"""Cálculos para el dashboard a partir de las operaciones registradas."""
from __future__ import annotations

import numpy as np
import pandas as pd


def pnl_intradia(ops: pd.DataFrame | None) -> pd.DataFrame:
    """Resultado realizado por día y estrategia intradía (las intradía abren y cierran el mismo día)."""
    if ops is None or ops.empty or "estrategia" not in ops:
        return pd.DataFrame(columns=["fecha", "estrategia", "resultado", "comisiones", "operaciones"])
    x = ops[ops["estrategia"] != "diaria"].copy()
    if x.empty:
        return pd.DataFrame(columns=["fecha", "estrategia", "resultado", "comisiones", "operaciones"])
    signo = np.where(x["accion"] == "compra", -1.0, 1.0)
    x["flujo"] = signo * x["cantidad"] * x["precio"] - x["comision"]
    g = x.groupby(["fecha", "estrategia"])
    out = pd.DataFrame({"resultado": g["flujo"].sum(), "comisiones": g["comision"].sum(),
                        "operaciones": g.size()}).reset_index()
    return out


def por_simbolo(ops: pd.DataFrame | None, estrategia: str) -> pd.DataFrame:
    """Resultado de cada acción operada (para acciones en juego)."""
    if ops is None or ops.empty:
        return pd.DataFrame()
    x = ops[ops["estrategia"] == estrategia].copy()
    if x.empty:
        return pd.DataFrame()
    signo = np.where(x["accion"] == "compra", -1.0, 1.0)
    x["flujo"] = signo * x["cantidad"] * x["precio"] - x["comision"]
    entrada = x.sort_values("hora").groupby(["fecha", "simbolo"]).first()
    out = x.groupby(["fecha", "simbolo"]).agg(resultado=("flujo", "sum"), ordenes=("flujo", "size")).join(
        entrada[["accion", "precio"]].rename(columns={"accion": "lado", "precio": "entrada"}))
    out["lado"] = out["lado"].map({"compra": "largo", "venta": "corto"})
    return out.reset_index().sort_values("fecha", ascending=False)
