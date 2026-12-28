"""Trabajo de después del cierre (lo corre GitHub Actions cada día hábil y los sábados):

1. Agrega los precios del día a datos/mercado/ (Yahoo).
2. Regenera el calendario de respaldo (config/calendario_nyse.json).
3. Recalcula el backtest completo y la señal teórica → datos/estrategia/.
4. Valúa el libro del bot con los cierres oficiales → datos/bot/valor.csv.

    python -m sistema.diario
"""
from __future__ import annotations

import json
import logging
import sys
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pandas as pd

from sistema import backtest, calendario, datos, estrategia
from sistema.config import BOT, ESTRATEGIA, HISTORIA, UNIVERSO, Config
from sistema.libro import Libro

NY = ZoneInfo("America/New_York")
log = logging.getLogger("diario")
PERIODOS = {"diseno": ("1986-06-01", "2009-12-31"), "validacion": ("2010-03-01", None), "completo": ("1986-06-01", None),
            "ultimos_5_anios": (None, None), "este_anio": (None, None)}


def actualizar_mercado(hoy: date) -> dict[str, str]:
    ahora = datetime.now(NY)
    cierre = calendario.hora_cierre(hoy)
    # Solo se guarda el día de hoy si ya cerró (y pasaron 20 min para que Yahoo tenga el cierre final)
    terminado = cierre is None or ahora.time() >= (datetime.combine(hoy, cierre) + pd.Timedelta(minutes=20)).time()
    hasta = None if terminado else hoy
    estado = {}
    for t in HISTORIA:
        try:
            df = datos.actualizar(t, hasta=hasta)
            estado[t] = df.index[-1].date().isoformat()
        except Exception as e:  # noqa: BLE001
            log.error("No se pudo actualizar %s: %s", t, e)
            estado[t] = f"error: {e}"
    return estado


def recalcular_estrategia() -> dict:
    hist = datos.historia_ajustada(HISTORIA)
    res = backtest.correr(hist, costos=backtest.Costos(capital=Config.cargar().capital))
    d, w, s = res["diario"], res["pesos"], res["senales"]
    cash = res["base"]["cash"]
    ESTRATEGIA.mkdir(parents=True, exist_ok=True)
    base = res["base"]["rend"].loc[d.index]
    tabla = pd.DataFrame({"estrategia": d["neto"].round(8), "ordenes": d["ordenes"].astype(int), "exposicion": d["exposicion"].round(4),
                          "spy": base["SPY"].round(8), "qqq": base["QQQ"].round(8)})
    tabla = tabla.join(w.round(4))
    tabla.index.name = "fecha"
    tabla.to_csv(ESTRATEGIA / "diario.csv", date_format="%Y-%m-%d")
    fin = d.index[-1]
    metr = {}
    for k, (a, b) in PERIODOS.items():
        if k == "ultimos_5_anios":
            a = (fin - pd.DateOffset(years=5)).strftime("%Y-%m-%d")
        if k == "este_anio":
            a = f"{fin.year}-01-01"
        sl = slice(a, b)
        metr[k] = {"estrategia": backtest.metricas(d["neto"].loc[sl], cash, d["ordenes"]),
                   "spy": backtest.metricas(base["SPY"].loc[sl], cash), "qqq": backtest.metricas(base["QQQ"].loc[sl], cash)}
    anual = pd.DataFrame({c: (1 + tabla[c]).groupby(tabla.index.year).prod() - 1 for c in ("estrategia", "spy", "qqq")})
    anual.index.name = "anio"
    anual.round(5).to_csv(ESTRATEGIA / "anual.csv")
    ultima = estrategia.explicar(s.iloc[-1], w.iloc[-1])
    salida = {"actualizado": datetime.now(NY).strftime("%Y-%m-%d %H:%M NY"), "ultimo_dia": fin.date().isoformat(),
              "metricas": metr, "caidas": backtest.caidas(d["neto"].loc["2010-03-01":], 6),
              "caidas_completo": backtest.caidas(d["neto"], 6), "senal_al_cierre": ultima}
    (ESTRATEGIA / "resumen.json").write_text(json.dumps(salida, indent=1, ensure_ascii=False, default=str), encoding="utf-8")
    hist_senal = s[["tendencia_spx", "tendencia_ndx", "calma_ndx", "reversion", "refugio_tlt", "rsi2_spx", "vol_ndx", "spx", "sma_spx", "ndx", "sma_ndx", "tlt", "sma_tlt"]]
    hist_senal.iloc[-400:].round(4).to_csv(ESTRATEGIA / "senales_recientes.csv", date_format="%Y-%m-%d")
    return salida


def base_acciones(hoy: date) -> int:
    """Para acciones en juego: ATR(14), volumen promedio (14 d) y último cierre de cada acción del universo."""
    import yfinance as yf
    from sistema import universo
    from sistema.config import DATOS
    refrescar = hoy.weekday() == 5 or not universo.ARCHIVO.exists()
    u = universo.cargar(refrescar=refrescar)
    tick = u["ticker"].astype(str).tolist()
    df = yf.download(tick, period="3mo", auto_adjust=False, progress=False, threads=True, group_by="column")
    if df is None or df.empty:
        raise RuntimeError("Yahoo no devolvió precios del universo")
    h, l, c, v = df["High"], df["Low"], df["Close"], df["Volume"]
    prev = c.shift(1)
    tr = pd.concat([(h - l), (h - prev).abs(), (l - prev).abs()]).groupby(level=0).max()
    base = pd.DataFrame({"atr14": tr.rolling(14, min_periods=10).mean().iloc[-1], "vol_media14": v.rolling(14, min_periods=10).mean().iloc[-1],
                         "cierre": c.ffill().iloc[-1], "fecha": c.index[-1].date().isoformat()})
    base.index.name = "ticker"
    base = base.dropna(subset=["atr14", "cierre"]).round(4)
    (DATOS / "intradia").mkdir(parents=True, exist_ok=True)
    base.to_csv(DATOS / "intradia" / "base_acciones.csv")
    return len(base)


def valuar_libro(hoy: date) -> dict | None:
    if not (BOT / "estado.json").exists() or calendario.hora_cierre(hoy) is None:
        return None
    libro = Libro.cargar(Config.cargar().capital)
    precios = {}
    for s in libro.posiciones:
        df = datos.leer(s)
        if df.empty or df.index[-1].date() != hoy:
            log.warning("Sin cierre oficial de %s para hoy; no se valúa el libro", s)
            return None
        precios[s] = float(df["Close"].iloc[-1])
    return libro.registrar_valor(hoy, precios, "cierre oficial")


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s", stream=sys.stdout)
    hoy = datetime.now(NY).date()
    try:
        r = calendario.exportar(hoy.year - 1, hoy.year + 4)
        log.info("Calendario: %d festivos, %d cierres anticipados", len(r["festivos"]), len(r["cierres_13h"]))
    except Exception as e:  # noqa: BLE001
        log.warning("No se regeneró el calendario: %s", e)
    estado = actualizar_mercado(hoy)
    errores = [t for t, v in estado.items() if v.startswith("error")]
    log.info("Mercado: %s", estado)
    if any(t in errores for t in UNIVERSO + ["^IRX", "^TNX", "^GSPC", "^NDX"]):
        log.error("Faltan series: %s", errores)
    salida = recalcular_estrategia()
    m = salida["metricas"]["completo"]["estrategia"]
    log.info("Backtest al %s: CAGR %.1f %%, caída máx %.1f %%", salida["ultimo_dia"], 100 * m["cagr"], 100 * m["caida_max"])
    v = valuar_libro(hoy)
    if v:
        log.info("Libro valuado al cierre: %s", v)
    try:
        log.info("Base de acciones: %d acciones", base_acciones(hoy))
    except Exception as e:  # noqa: BLE001
        log.error("No se actualizó la base de acciones: %s", e)
    return 1 if errores else 0


if __name__ == "__main__":
    sys.exit(main())
