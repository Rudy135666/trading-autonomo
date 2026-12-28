"""Calendario de la Bolsa de Nueva York: días hábiles, festivos y cierres anticipados (13:00).

Fuente principal: exchange_calendars (XNYS). Respaldo: config/calendario_nyse.json, que se regenera solo
cada día con el workflow de datos (`python -m sistema.calendario --exportar`). El respaldo lo usa
sistema/horario.py, que corre sin dependencias al inicio de cada workflow.
"""
from __future__ import annotations

import argparse
import json
from datetime import date, datetime, time, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

from sistema.config import CONFIG

NY = ZoneInfo("America/New_York")
RESPALDO = CONFIG / "calendario_nyse.json"


@lru_cache(maxsize=1)
def _xnys():
    try:
        import exchange_calendars as xc
        return xc.get_calendar("XNYS")
    except Exception:  # noqa: BLE001
        return None


@lru_cache(maxsize=1)
def _respaldo() -> dict:
    if RESPALDO.exists():
        return json.loads(RESPALDO.read_text(encoding="utf-8"))
    return {"festivos": [], "cierres_13h": []}


def es_habil(d: date) -> bool:
    cal = _xnys()
    if cal is not None and cal.first_session.date() <= d <= cal.last_session.date():
        return bool(cal.is_session(d.isoformat()))
    return d.weekday() < 5 and d.isoformat() not in _respaldo()["festivos"]


def hora_cierre(d: date) -> time | None:
    """Hora de cierre en Nueva York, o None si no hay sesión."""
    if not es_habil(d):
        return None
    cal = _xnys()
    if cal is not None and cal.first_session.date() <= d <= cal.last_session.date():
        cierre = cal.session_close(d.isoformat()).tz_convert(NY)
        return cierre.time().replace(second=0, microsecond=0)
    return time(13, 0) if d.isoformat() in _respaldo()["cierres_13h"] else time(16, 0)


def sesion_anterior(d: date) -> date:
    x = d - timedelta(days=1)
    while not es_habil(x):
        x -= timedelta(days=1)
    return x


def ahora_ny() -> datetime:
    return datetime.now(NY)


def exportar(desde: int, hasta: int) -> dict:
    cal = _xnys()
    if cal is None:
        raise RuntimeError("exchange_calendars no está instalado")
    festivos, cortos = [], []
    d = date(desde, 1, 1)
    while d <= date(hasta, 12, 31):
        if d.weekday() < 5:
            if not es_habil(d):
                festivos.append(d.isoformat())
            elif hora_cierre(d) != time(16, 0):
                cortos.append(d.isoformat())
        d += timedelta(days=1)
    datos = {"_nota": "Generado con exchange_calendars (XNYS). Respaldo para sistema/horario.py.",
             "festivos": festivos, "cierres_13h": cortos}
    RESPALDO.parent.mkdir(parents=True, exist_ok=True)
    RESPALDO.write_text(json.dumps(datos, indent=1), encoding="utf-8")
    return datos


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("--exportar", action="store_true")
    args = a.parse_args()
    if args.exportar:
        hoy = date.today()
        r = exportar(hoy.year - 1, hoy.year + 4)
        print(f"{len(r['festivos'])} festivos y {len(r['cierres_13h'])} cierres anticipados guardados en {RESPALDO}")
