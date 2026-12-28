"""¿Le toca operar a esta corrida? Solo usa la biblioteca estándar de Python (corre antes de instalar nada).

GitHub Actions dispara el workflow varias veces por la tarde (sus horarios están en UTC y se retrasan).
Este script decide con la hora de Nueva York:
- toca=si si hoy hay sesión, falta poco para la hora de decisión (cierre − 20 min) y todavía no se operó.
- espera: segundos que conviene esperar antes de arrancar IB Gateway (arranca ~7 min antes de decidir).

Uso: python3 sistema/horario.py [--forzar]   (escribe toca= y espera= en $GITHUB_OUTPUT si existe)
"""
from __future__ import annotations

import json
import os
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

RAIZ = Path(__file__).resolve().parents[1]
NY = ZoneInfo("America/New_York")
MIN_ANTES_DECISION = 20      # decide a cierre − 20 min
VENTANA_PREVIA = 40          # acepta corridas que lleguen hasta 40 min antes de decidir
ULTIMO_MINUTO = 4            # después de cierre − 4 min ya no se intenta
ARRANQUE_GATEWAY = 7         # minutos antes de decidir en que se levanta IB Gateway


def cierre_de(d: date) -> time | None:
    f = RAIZ / "config" / "calendario_nyse.json"
    cal = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {"festivos": [], "cierres_13h": []}
    if d.weekday() >= 5 or d.isoformat() in cal["festivos"]:
        return None
    return time(13, 0) if d.isoformat() in cal["cierres_13h"] else time(16, 0)


def ya_operado(d: date) -> bool:
    f = RAIZ / "datos" / "bot" / "estado.json"
    if not f.exists():
        return False
    return json.loads(f.read_text(encoding="utf-8")).get("ultima_sesion") == d.isoformat()


def decidir(ahora: datetime) -> tuple[bool, int, str]:
    hoy = ahora.date()
    c = cierre_de(hoy)
    if c is None:
        return False, 0, "hoy no hay sesión en NYSE"
    cierre = datetime.combine(hoy, c, NY)
    decision = cierre - timedelta(minutes=MIN_ANTES_DECISION)
    if ahora < decision - timedelta(minutes=VENTANA_PREVIA):
        return False, 0, f"temprano: decide a las {decision:%H:%M} NY (otra corrida lo hará)"
    if ahora > cierre - timedelta(minutes=ULTIMO_MINUTO):
        return False, 0, "tarde: el mercado está por cerrar o ya cerró"
    if ya_operado(hoy):
        return False, 0, "ya se operó hoy"
    espera = max(0, int((decision - timedelta(minutes=ARRANQUE_GATEWAY) - ahora).total_seconds()))
    return True, espera, f"toca operar: decide a las {decision:%H:%M} NY"


def main() -> None:
    ahora = datetime.now(NY)
    toca, espera, motivo = decidir(ahora)
    if "--forzar" in sys.argv:
        toca, espera, motivo = True, 0, "forzado a mano"
    print(f"{ahora:%Y-%m-%d %H:%M} NY → {motivo}")
    salida = os.environ.get("GITHUB_OUTPUT")
    if salida:
        with open(salida, "a", encoding="utf-8") as f:
            f.write(f"toca={'si' if toca else 'no'}\nespera={espera}\n")


if __name__ == "__main__":
    main()
