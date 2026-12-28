"""Avisos por Telegram (opcional). Si no existen TELEGRAM_TOKEN y TELEGRAM_CHAT_ID, no hace nada."""
from __future__ import annotations

import logging
import os

log = logging.getLogger(__name__)


def avisar(texto: str) -> bool:
    token, chat = os.environ.get("TELEGRAM_TOKEN", "").strip(), os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat or not texto:
        return False
    try:
        import requests
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage", data={"chat_id": chat, "text": texto[:4000]}, timeout=15)
        return r.ok
    except Exception as e:  # noqa: BLE001
        log.warning("No se pudo mandar el aviso de Telegram: %s", e)
        return False


def resumen_sesion(r: dict) -> str:
    s = r.get("senal", {})
    lineas = [f"🤖 Bot {r.get('fecha')}: {r.get('estado')}"]
    if s:
        lineas.append(f"S&P {s.get('exposicion_sp500')}x · Nasdaq {s.get('exposicion_nasdaq')}x · refugio {s.get('refugio')}")
    for o in r.get("ordenes", []):
        lineas.append(f"{'Compra' if o['cantidad'] > 0 else 'Venta'} {abs(o['cantidad'])} {o['simbolo']} ({o['tipo']})")
    if r.get("valor"):
        lineas.append(f"Valor del libro: {r['valor']['valor']:,.2f} USD")
    return "\n".join(lineas)
