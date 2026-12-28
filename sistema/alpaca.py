"""Cliente mínimo de la API de datos de Alpaca (gratis con una cuenta de práctica).

- Barras históricas de acciones (SIP: todo el mercado; si la cuenta no lo permite, IEX).
- Barras recientes / en tiempo real (IEX es gratis en tiempo real; SIP tiene 15 min de retraso).
- Noticias de Benzinga (históricas y del día).

Llaves: ALPACA_API_KEY y ALPACA_SECRET_KEY (secretos de GitHub). Sin llaves, todo devuelve vacío.
"""
from __future__ import annotations

import logging
import os
import time
from datetime import datetime

import pandas as pd

log = logging.getLogger(__name__)
URL = "https://data.alpaca.markets"


class Alpaca:
    def __init__(self, key: str | None = None, secret: str | None = None, pausa: float = 0.31):
        self.key = key or os.environ.get("ALPACA_API_KEY", "").strip()
        self.secret = secret or os.environ.get("ALPACA_SECRET_KEY", "").strip()
        self.pausa = pausa          # 200 llamadas por minuto en el plan gratis
        self._ultima = 0.0
        self._sesion = None
        self.feed = "sip"

    @property
    def disponible(self) -> bool:
        return bool(self.key and self.secret)

    def _get(self, ruta: str, params: dict) -> dict:
        import requests
        if self._sesion is None:
            self._sesion = requests.Session()
            self._sesion.headers.update({"APCA-API-KEY-ID": self.key, "APCA-API-SECRET-KEY": self.secret})
        for intento in range(6):
            espera = self.pausa - (time.monotonic() - self._ultima)
            if espera > 0:
                time.sleep(espera)
            self._ultima = time.monotonic()
            try:
                r = self._sesion.get(URL + ruta, params=params, timeout=60)
            except Exception as e:  # noqa: BLE001
                log.warning("Alpaca: %s (reintento %d)", e, intento + 1)
                time.sleep(5 * (intento + 1))
                continue
            if r.status_code == 429:
                time.sleep(20 * (intento + 1))
                continue
            if r.status_code >= 500:
                time.sleep(5 * (intento + 1))
                continue
            if r.status_code == 403 and params.get("feed") == "sip":
                raise PermissionError(r.text[:200])
            r.raise_for_status()
            return r.json()
        raise RuntimeError(f"Alpaca no respondió: {ruta}")

    # --- barras --------------------------------------------------------------------
    def barras(self, simbolo: str, inicio: str, fin: str, minutos: int = 5, ajuste: str = "split") -> pd.DataFrame:
        """Barras de `minutos` minutos entre inicio y fin (ISO, UTC). Índice en hora de Nueva York."""
        filas, token = [], None
        while True:
            p = {"timeframe": f"{minutos}Min", "start": inicio, "end": fin, "limit": 10000, "adjustment": ajuste,
                 "feed": self.feed}
            if token:
                p["page_token"] = token
            try:
                d = self._get(f"/v2/stocks/{simbolo}/bars", p)
            except PermissionError:
                log.warning("Alpaca: la cuenta no tiene SIP; se usa IEX")
                self.feed = "iex"
                continue
            filas += d.get("bars") or []
            token = d.get("next_page_token")
            if not token:
                break
        if not filas:
            return pd.DataFrame(columns=["o", "h", "l", "c", "v", "vw"])
        df = pd.DataFrame(filas)
        df.index = pd.to_datetime(df.pop("t"), utc=True).dt.tz_convert("America/New_York")
        if "vw" not in df:
            df["vw"] = df["c"]
        return df[["o", "h", "l", "c", "v", "vw"]].astype("float64")

    def barras_varias(self, simbolos: list[str], inicio: str, fin: str | None = None, minutos: int = 1,
                      feed: str = "iex") -> dict[str, pd.DataFrame]:
        """Barras de varios símbolos en una sola consulta (para el día en curso)."""
        out: dict[str, list] = {}
        for i in range(0, len(simbolos), 100):
            token = None
            while True:
                p = {"symbols": ",".join(simbolos[i:i + 100]), "timeframe": f"{minutos}Min", "start": inicio,
                     "limit": 10000, "feed": feed, "adjustment": "raw"}
                if fin:
                    p["end"] = fin
                if token:
                    p["page_token"] = token
                d = self._get("/v2/stocks/bars", p)
                for s, b in (d.get("bars") or {}).items():
                    out.setdefault(s, []).extend(b)
                token = d.get("next_page_token")
                if not token:
                    break
        salida = {}
        for s, b in out.items():
            df = pd.DataFrame(b)
            df.index = pd.to_datetime(df.pop("t"), utc=True).dt.tz_convert("America/New_York")
            if "vw" not in df:
                df["vw"] = df["c"]
            salida[s] = df[["o", "h", "l", "c", "v", "vw"]].astype("float64")
        return salida

    # --- noticias ------------------------------------------------------------------
    def noticias(self, simbolos: list[str], inicio: datetime | str, fin: datetime | str, maximo: int = 500) -> list[dict]:
        """Titulares de Benzinga de esos símbolos entre inicio y fin."""
        def iso(x):
            return x if isinstance(x, str) else pd.Timestamp(x).tz_convert("UTC").strftime("%Y-%m-%dT%H:%M:%SZ")
        notas, token = [], None
        while len(notas) < maximo:
            p = {"symbols": ",".join(simbolos), "start": iso(inicio), "end": iso(fin), "limit": 50, "sort": "desc",
                 "include_content": "false"}
            if token:
                p["page_token"] = token
            d = self._get("/v1beta1/news", p)
            for n in d.get("news") or []:
                notas.append({"id": n.get("id"), "fecha": n.get("created_at"), "titular": n.get("headline", ""),
                              "resumen": (n.get("summary") or "")[:400], "simbolos": n.get("symbols") or [],
                              "fuente": n.get("source", "benzinga"), "url": n.get("url", "")})
            token = d.get("next_page_token")
            if not token:
                break
        return notas
