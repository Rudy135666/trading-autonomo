"""Configuración del sistema. Todo lo que cambia el comportamiento está aquí o en variables de entorno.

Variables de entorno (en GitHub: Settings → Secrets and variables → Actions):
- IBKR_USUARIO / IBKR_CLAVE (secretos): usuario y contraseña de la cuenta de PRÁCTICA. Los usa el
  contenedor de IB Gateway; el código de Python nunca los lee.
- CAPITAL_USD (variable): capital virtual que maneja el bot dentro de la cuenta de práctica. 1000 por defecto.
- BOT_PAUSA (variable): "SI" para que el bot no mande órdenes (sigue calculando y registrando señales).
- INTRADIA (variable): "NO" apaga el trading intradía (queda solo la estrategia diaria).
- CORTOS (variable): "NO" para operar solo compras (cuenta de efectivo).
- DINERO_REAL (variable): "SI" solo el día que se decida operar dinero real. Sin eso, el bot se niega a
  operar cualquier cuenta que no sea de práctica (las de práctica empiezan con "DU").
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[1]
DATOS = RAIZ / "datos"
MERCADO = DATOS / "mercado"
BOT = DATOS / "bot"
ESTRATEGIA = DATOS / "estrategia"
CONFIG = RAIZ / "config"

# ETFs que puede operar el bot (todos listados en EE. UU.)
UNIVERSO = ["SPY", "SSO", "UPRO", "QQQ", "QLD", "TQQQ", "TLT", "BIL"]
# Series que se descargan para señales y backtest largo
HISTORIA = UNIVERSO + ["^GSPC", "^NDX", "^TNX", "^IRX"]

DESCRIPCION = {
    "SPY": "S&P 500 1x", "SSO": "S&P 500 2x", "UPRO": "S&P 500 3x",
    "QQQ": "Nasdaq-100 1x", "QLD": "Nasdaq-100 2x", "TQQQ": "Nasdaq-100 3x",
    "TLT": "Bonos del Tesoro 20+ años", "BIL": "Letras del Tesoro 1-3 meses",
}

# Reglas congeladas el 28-dic-2026 con datos de 1986-2009 (investigacion/resultados/finalistas.json, "A").
PARAMS = {
    "n_spx": 200, "banda_spx": 0.04,          # tendencia S&P 500
    "n_ndx": 100, "banda_ndx": 0.02,          # tendencia Nasdaq-100
    "vol_max_ndx": 0.20, "n_vol": 20,         # 2x en calma, 1x con volatilidad alta
    "rsi_umbral": 10.0, "n_filtro": 200, "max_dias": 10,  # reversión a la media (RSI de 2 días)
    "empujon": "ambos",                       # la reversión suma +1x al S&P y al Nasdaq
    "n_refugio": 200,                         # TLT si va arriba de su SMA 200; si no, BIL
    "peso_spx": 0.5, "paso": 0.5,             # 50/50; exposición redondeada a 0.5x
}


@dataclass
class Config:
    capital: float = 1000.0
    tolerancia: float = 0.05                  # desviación que obliga a rebalancear (fracción del capital)
    minutos_antes_cierre: int = 20            # decide a las 15:40 en un día normal
    corte_moc_min: int = 13                   # después de cierre-13 min ya no se manda MOC (NYSE corta a las 15:50)
    corte_mkt_min: int = 3                    # entre cierre-13 y cierre-3 se manda orden límite agresiva
    host: str = "127.0.0.1"
    puerto: int = 4002                        # IB Gateway, cuenta de práctica
    client_id: int = 23
    dinero_real: bool = False
    pausa: bool = False
    comision_min: float = 0.35
    comision_accion: float = 0.0035
    datos: Path = field(default_factory=lambda: DATOS)
    # Intradía (cuenta de margen; en la de práctica siempre lo es)
    intradia: bool = True                     # INTRADIA=NO lo apaga
    cortos: bool = True                       # CORTOS=NO: solo compras
    lev_intradia_max: float = 4.0             # exposición intradía máxima = capital × esto
    momentum_simbolo: str = "QQQM"            # se opera QQQM (mismo índice que QQQ, precio más bajo)
    momentum_lev_max: float = 4.0
    momentum_peso: float = 1.0                # fracción del capital que usa el momentum como base

    @classmethod
    def cargar(cls) -> "Config":
        c = cls()
        if os.environ.get("CAPITAL_USD", "").strip():
            c.capital = float(os.environ["CAPITAL_USD"])
        c.dinero_real = os.environ.get("DINERO_REAL", "").strip().upper() == "SI"
        c.pausa = os.environ.get("BOT_PAUSA", "").strip().upper() == "SI" or (BOT / "PAUSA").exists()
        c.intradia = os.environ.get("INTRADIA", "").strip().upper() != "NO"
        c.cortos = os.environ.get("CORTOS", "").strip().upper() != "NO"
        if os.environ.get("IB_PUERTO", "").strip():
            c.puerto = int(os.environ["IB_PUERTO"])
        if c.capital <= 0:
            raise ValueError("CAPITAL_USD debe ser positivo")
        return c
