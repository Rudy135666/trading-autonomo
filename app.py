"""Dashboard del sistema de trading autónomo.

    streamlit run app.py

Lee los archivos que el bot y los workflows guardan en datos/ (en Streamlit Cloud se actualizan solos con
cada commit). La pestaña Portafolio descarga precios de Yahoo en el momento.
"""
from __future__ import annotations

import base64
import json
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from sistema import backtest as sbt
from sistema import datos as sdatos
from sistema import portafolio as pf
from sistema import reportes
from sistema.config import BOT, CONFIG, DESCRIPCION, ESTRATEGIA, HISTORIA, PARAMS, UNIVERSO

st.set_page_config(page_title="Trading autónomo", page_icon="📈", layout="wide")

NY = ZoneInfo("America/New_York")
AZUL, NARANJA, AQUA, AMARILLO, VIOLETA, ROJO = "#257de0", "#f47230", "#00b894", "#f2a600", "#6a4ce2", "#ec4647"
GRIS, TEXTO2 = "#9aa3b2", "#5b6475"
SECUENCIAL = [[0, "#cce3fd"], [0.5, "#519ced"], [1, "#0e3d7e"]]
DIVERGENTE = [[0, ROJO], [0.5, "#efefef"], [1, AZUL]]


def base_layout(fig: go.Figure, alto: int = 380, **kw) -> go.Figure:
    kw.setdefault("hovermode", "x unified")
    fig.update_layout(height=alto, margin=dict(l=10, r=10, t=40, b=10), plot_bgcolor="white", paper_bgcolor="white",
                      font=dict(color="#1B2230", size=13), legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0), **kw)
    fig.update_xaxes(showgrid=False, linecolor="#d5d9e0")
    fig.update_yaxes(gridcolor="#eef0f4", zeroline=False)
    return fig


def pct(x, dec=1, signo=False):
    if x is None or (isinstance(x, float) and np.isnan(x)):
        return "—"
    return f"{x * 100:+.{dec}f} %" if signo else f"{x * 100:.{dec}f} %"


# ----------------------------------------------------------------------------------
# Carga de archivos
# ----------------------------------------------------------------------------------
@st.cache_data(ttl=300)
def leer_json(ruta: str) -> dict | None:
    p = Path(ruta)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


@st.cache_data(ttl=300)
def leer_csv(ruta: str, **kw) -> pd.DataFrame | None:
    p = Path(ruta)
    return pd.read_csv(p, **kw) if p.exists() else None


@st.cache_data(ttl=300)
def ultimo_cierre(ticker: str) -> tuple[float | None, str | None]:
    df = sdatos.leer(ticker)
    if df.empty:
        return None, None
    return float(df["Close"].iloc[-1]), df.index[-1].date().isoformat()


resumen = leer_json(str(ESTRATEGIA / "resumen.json"))
diario = leer_csv(str(ESTRATEGIA / "diario.csv"), index_col=0, parse_dates=True)
estado = leer_json(str(BOT / "estado.json"))
ultima = leer_json(str(BOT / "ultima_sesion.json"))
senal_hoy = leer_json(str(BOT / "senal_hoy.json"))
valor = leer_csv(str(BOT / "valor.csv"), parse_dates=["fecha"])
ops = leer_csv(str(BOT / "operaciones.csv"))

st.title("📈 Trading autónomo")
st.caption("Estrategia diaria en ETFs del S&P 500 y Nasdaq-100 · Interactive Brokers (cuenta de práctica) · "
           "decide a las 15:40 de Nueva York y opera al cierre")

tabs = st.tabs(["📊 Resumen", "⚡ Intradía", "🎯 Estrategia diaria", "📒 Operaciones", "💼 Portafolio", "⚙️ Sistema"])


# ----------------------------------------------------------------------------------
# 1. Resumen
# ----------------------------------------------------------------------------------
def senal_vigente() -> tuple[dict | None, str]:
    if senal_hoy and resumen and senal_hoy.get("fecha", "") >= resumen.get("ultimo_dia", ""):
        return senal_hoy, f"del bot, {senal_hoy['fecha']} {senal_hoy.get('hora', '')} NY"
    if resumen:
        return resumen["senal_al_cierre"], f"teórica con el cierre del {resumen['ultimo_dia']}"
    return None, ""


with tabs[0]:
    capital = float(estado["capital_inicial"]) if estado else None
    c1, c2, c3, c4 = st.columns(4)
    if estado and valor is not None and len(valor):
        v = float(valor["valor"].iloc[-1])
        c1.metric("Valor del libro", f"{v:,.2f} USD", pct(v / capital - 1, 2, True))
        c2.metric("Inicio", estado["inicio"], f"capital {capital:,.0f} USD", delta_color="off", delta_arrow="off")
    else:
        c1.metric("Valor del libro", "sin operar aún")
        c2.metric("Inicio", "pendiente")
    if ultima:
        icono = {"error": "🔴", "bloqueado por seguridad": "⛔", "pausa": "⏸️"}.get(ultima.get("estado"), "🟢")
        c3.metric("Última sesión", ultima.get("fecha", "—"), f"{icono} {ultima.get('estado', '')}", delta_color="off", delta_arrow="off")
    else:
        c3.metric("Última sesión", "—")
    sv, origen = senal_vigente()
    if sv:
        c4.metric("Exposición objetivo", f"S&P {sv['exposicion_sp500']:.1f}x · NDX {sv['exposicion_nasdaq']:.1f}x",
                  f"refugio {sv['refugio']}", delta_color="off", delta_arrow="off")

    if ultima and ultima.get("estado") in ("error", "bloqueado por seguridad"):
        st.error(f"La última sesión terminó con **{ultima['estado']}**: {ultima.get('error', '')}")

    izq, der = st.columns([3, 2])
    with izq:
        st.subheader("Resultado del bot vs. lo que esperaba el backtest")
        if estado and valor is not None and len(valor) and diario is not None:
            inicio = pd.Timestamp(estado["inicio"])
            bt = diario.loc[diario.index > inicio]
            bt = pd.concat([pd.DataFrame({"estrategia": [0.0], "spy": [0.0]}, index=[inicio]), bt[["estrategia", "spy"]]])
            fig = go.Figure()
            fig.add_scatter(x=valor["fecha"], y=valor["valor"], name="Bot (cuenta de práctica)", line=dict(color=AZUL, width=2.5))
            if len(bt):
                fig.add_scatter(x=bt.index, y=capital * (1 + bt["estrategia"]).cumprod(), name="Backtest mismo periodo",
                                line=dict(color=GRIS, width=2, dash="dot"))
                fig.add_scatter(x=bt.index, y=capital * (1 + bt["spy"]).cumprod(), name="SPY", line=dict(color=NARANJA, width=2))
            st.plotly_chart(base_layout(fig, 360, yaxis_title="USD"), width="stretch")
        else:
            st.info("El bot todavía no tiene sesiones registradas. Cuando opere, aquí verás su valor diario contra el "
                    "backtest y contra SPY.")
    with der:
        st.subheader("Cartera objetivo")
        if sv:
            st.caption(f"Señal {origen}")
            w = pd.Series(sv["pesos"]).sort_values()
            fig = go.Figure(go.Bar(x=w.values * 100, y=[f"{k} · {DESCRIPCION.get(k, '')}" for k in w.index], orientation="h",
                                   marker=dict(color=AZUL, cornerradius=4), text=[f"{x * 100:.0f} %" for x in w.values],
                                   textposition="outside", hovertemplate="%{y}: %{x:.1f} %<extra></extra>"))
            st.plotly_chart(base_layout(fig, 110 + 42 * len(w), xaxis_title="% del capital", xaxis_range=[0, 118], hovermode="closest"),
                            width="stretch")
        if estado:
            filas = []
            for s, q in estado["posiciones"].items():
                p, f = ultimo_cierre(s)
                filas.append({"ETF": s, "Acciones": q, "Precio": p, "Valor USD": round(q * p, 2) if p else None, "Al": f})
            st.markdown("**Posiciones del bot**")
            if filas:
                st.dataframe(pd.DataFrame(filas), hide_index=True, width="stretch")
            st.caption(f"Efectivo: {estado['efectivo']:,.2f} USD")


# ----------------------------------------------------------------------------------
# 1b. Intradía
# ----------------------------------------------------------------------------------
with tabs[1]:
    st.caption("Momentum intradía del Nasdaq-100 (QQQM, largo o corto, decide cada media hora) y acciones en juego "
               "(ruptura del rango de apertura en acciones con volumen anormal y noticias). Todo se cierra el mismo día.")
    intra = (estado or {}).get("intradia") or {}
    res_dia = reportes.pnl_intradia(ops)
    c1, c2, c3, c4 = st.columns(4)
    if len(res_dia):
        tot = res_dia.groupby("estrategia")["resultado"].sum()
        dias_pos = (res_dia.groupby("fecha")["resultado"].sum() > 0).mean()
        c1.metric("Resultado intradía acumulado", f"{res_dia['resultado'].sum():,.2f} USD")
        c2.metric("Momentum", f"{tot.get('momentum', 0):,.2f} USD")
        c3.metric("Acciones en juego", f"{tot.get('acciones', 0):,.2f} USD")
        c4.metric("Días ganadores", pct(dias_pos, 0), f"comisiones {res_dia['comisiones'].sum():,.2f} USD", delta_color="off", delta_arrow="off")
    else:
        c1.metric("Resultado intradía acumulado", "sin operar aún")

    mo = intra.get("momentum") or {}
    izq, der = st.columns(2)
    with izq:
        st.subheader(f"Momentum del Nasdaq · {intra.get('fecha', '—')}")
        if mo.get("acciones") is not None:
            st.caption(f"Apertura QQQ {mo.get('apertura', 0):.2f} · apalancamiento {mo.get('apalancamiento', 0):.2f}x · "
                       f"{mo.get('acciones')} acciones de QQQM por operación · posición actual: "
                       f"{ {1: 'largo', -1: 'corto', 0: 'fuera'}.get(mo.get('posicion', 0)) }")
            h = pd.DataFrame(mo.get("historial", []))
            if len(h):
                fig = go.Figure()
                fig.add_scatter(x=h["hora"], y=h["precio"], name="QQQ", mode="lines+markers", line=dict(color=AZUL, width=2))
                fig.add_scatter(x=h["hora"], y=h["vwap"], name="VWAP", line=dict(color=GRIS, width=2, dash="dot"))
                st.plotly_chart(base_layout(fig, 260), width="stretch")
                h["decisión"] = h["despues"].map({1: "largo", -1: "corto", 0: "fuera"})
                st.dataframe(h[["hora", "precio", "vwap", "decisión"]], hide_index=True, width="stretch")
        else:
            st.info("Sin sesión intradía registrada todavía.")
    with der:
        orb = intra.get("orb") or {}
        st.subheader("Acciones en juego")
        cand = pd.DataFrame(orb.get("candidatos", []))
        if len(cand):
            cand["lado"] = cand["lado"].map({1: "compra", -1: "corto"})
            cols = [c for c in ["simbolo", "lado", "rvol", "nivel", "atr", "noticias", "tono", "titular"] if c in cand]
            st.caption(f"{orb.get('velas', 0)} acciones revisadas a las 9:35 · órdenes: {len(orb.get('ordenes', []))}")
            st.dataframe(cand[cols], hide_index=True, width="stretch")
        else:
            st.info("Sin acciones en juego registradas todavía.")

    if len(res_dia):
        st.subheader("Resultado por día")
        piv = res_dia.pivot_table(index="fecha", columns="estrategia", values="resultado", aggfunc="sum").fillna(0).cumsum()
        fig = go.Figure()
        for col, color in zip(piv.columns, [NARANJA, AQUA, VIOLETA]):
            fig.add_scatter(x=piv.index, y=piv[col], name=col.capitalize(), line=dict(color=color, width=2))
        st.plotly_chart(base_layout(fig, 300, yaxis_title="USD acumulados"), width="stretch")
        ps = reportes.por_simbolo(ops, "acciones")
        if len(ps):
            st.markdown("**Acciones operadas**")
            st.dataframe(ps.head(50), hide_index=True, width="stretch")

    st.subheader("Backtest intradía")
    mr = leer_csv("investigacion/resultados/momentum_ndx.csv")
    if mr is not None:
        st.markdown("**Momentum del Nasdaq** (2016-2026, barras de 1 minuto, acciones enteras y costos de IBKR; "
                    "mayo 2024 en adelante es posterior a la publicación del método)")
        st.dataframe(mr, hide_index=True, width="stretch")
    oa = leer_csv("investigacion/resultados/orb.csv")
    if oa is not None:
        st.markdown("**Acciones en juego**")
        st.dataframe(oa, hide_index=True, width="stretch")

# ----------------------------------------------------------------------------------
# 2. Estrategia
# ----------------------------------------------------------------------------------
with tabs[2]:
    if not resumen or diario is None:
        st.warning("Aún no hay backtest calculado (lo genera el workflow de datos).")
    else:
        sv, origen = senal_vigente()
        st.subheader("Señales")
        st.caption(f"Señal {origen}")
        a, b, c, d, e = st.columns(5)
        a.metric("Tendencia S&P 500", "Dentro ✅" if sv["tendencia_sp500"] else "Fuera ⛔",
                 f"{pct(sv['distancia_sma200_sp500'], 1, True)} vs SMA 200", delta_color="off", delta_arrow="off")
        b.metric("Tendencia Nasdaq-100", "Dentro ✅" if sv["tendencia_nasdaq"] else "Fuera ⛔",
                 f"{pct(sv['distancia_sma100_nasdaq'], 1, True)} vs SMA 100", delta_color="off", delta_arrow="off")
        c.metric("Volatilidad Nasdaq 20 d", pct(sv["volatilidad_20d_nasdaq"]), "calma (2x)" if sv["nasdaq_en_calma"] else "alta (1x)",
                 delta_color="off", delta_arrow="off")
        d.metric("RSI(2) del S&P", f"{sv['rsi2_sp500']:.0f}" if sv["rsi2_sp500"] is not None else "—",
                 "reversión ACTIVA" if sv["reversion_activa"] else "entra si < 10", delta_color="off", delta_arrow="off")
        e.metric("Refugio", sv["refugio"], f"TLT {pct(sv['distancia_sma200_tlt'], 1, True)} vs SMA 200", delta_color="off", delta_arrow="off")

        with st.expander("¿Cómo funciona? (reglas completas)"):
            st.markdown(f"""
1. **Tendencia S&P 500**: si SPY (con dividendos) sube más de 4 % sobre su promedio de 200 días, se compra el S&P a 2x
   (SSO); sale si cae 4 % abajo. En medio se queda como estaba, para no operar de más.
2. **Tendencia Nasdaq-100**: igual con el promedio de 100 días y banda de 2 %. Si la volatilidad de 20 días del Nasdaq
   es menor a 20 % anual, va a 2x (QLD); si es mayor, a 1x (QQQ).
3. **Reversión a la media**: si el RSI de 2 días del S&P baja de 10 y el S&P sigue arriba de su promedio de 200 días,
   se suma +1x a ambos índices (UPRO / TQQQ) hasta que el S&P cierre arriba del máximo del día anterior o pasen 10 días.
4. **Refugio**: lo que no está en acciones va a bonos largos (TLT) si están arriba de su promedio de 200 días; si no, a
   letras del Tesoro (BIL).
5. **Pesos**: 50 % S&P / 50 % Nasdaq. Opera solo cuando cambia la señal o algo se desvía más de 5 puntos.

Reglas escogidas solo con 1986-2009 y congeladas antes de probar 2010-2026. Parámetros: `{json.dumps(PARAMS)}`
""")

        st.subheader("Backtest")
        periodo = st.radio("Periodo", ["Completo (1986-hoy)", "Validación (2010-hoy)", "Diseño (1986-2009)", "Últimos 5 años", "Este año"],
                           horizontal=True, label_visibility="collapsed")
        clave = {"Completo (1986-hoy)": "completo", "Validación (2010-hoy)": "validacion", "Diseño (1986-2009)": "diseno",
                 "Últimos 5 años": "ultimos_5_anios", "Este año": "este_anio"}[periodo]
        m = resumen["metricas"][clave]
        tramo = diario.loc[m["estrategia"]["desde"]:m["estrategia"]["hasta"]]
        k1, k2, k3, k4, k5 = st.columns(5)
        k1.metric("Rendimiento anual", pct(m["estrategia"]["cagr"]), f"SPY {pct(m['spy']['cagr'])} · QQQ {pct(m['qqq']['cagr'])}", delta_color="off", delta_arrow="off")
        k2.metric("Caída máxima", pct(m["estrategia"]["caida_max"]), f"SPY {pct(m['spy']['caida_max'])} · QQQ {pct(m['qqq']['caida_max'])}", delta_color="off", delta_arrow="off")
        k3.metric("Sharpe", f"{m['estrategia']['sharpe']:.2f}", f"SPY {m['spy']['sharpe']:.2f} · QQQ {m['qqq']['sharpe']:.2f}", delta_color="off", delta_arrow="off")
        k4.metric("Peor año", pct(m["estrategia"]["peor_anio"]), f"{m['estrategia']['anios_negativos']} de {m['estrategia']['anios']} años negativos", delta_color="off", delta_arrow="off")
        k5.metric("Órdenes por año", f"{m['estrategia']['ordenes_anio']:.0f}", "con 1,000 USD de capital", delta_color="off", delta_arrow="off")

        log_y = st.toggle("Escala logarítmica", value=clave in ("completo", "diseno", "validacion"))
        fig = go.Figure()
        for col, nombre, color in (("estrategia", "Estrategia", AZUL), ("spy", "SPY", NARANJA), ("qqq", "QQQ", AQUA)):
            fig.add_scatter(x=tramo.index, y=1000 * (1 + tramo[col]).cumprod(), name=nombre, line=dict(color=color, width=2))
        fig.update_yaxes(type="log" if log_y else "linear", title="1,000 USD invertidos", tickformat=",.0f",
                         dtick=1 if log_y else None)
        st.plotly_chart(base_layout(fig, 420), width="stretch")

        g1, g2 = st.columns(2)
        with g1:
            curva = (1 + tramo["estrategia"]).cumprod()
            dd = curva / curva.cummax() - 1
            curva_q = (1 + tramo["qqq"]).cumprod()
            fig = go.Figure()
            fig.add_scatter(x=dd.index, y=dd * 100, name="Estrategia", fill="tozeroy", line=dict(color=AZUL, width=1.5))
            fig.add_scatter(x=dd.index, y=(curva_q / curva_q.cummax() - 1) * 100, name="QQQ", line=dict(color=AQUA, width=1.5))
            st.markdown("**Caídas desde el máximo (%)**")
            st.plotly_chart(base_layout(fig, 300), width="stretch")
        with g2:
            anual = pd.DataFrame({c: (1 + tramo[c]).groupby(tramo.index.year).prod() - 1 for c in ("estrategia", "spy", "qqq")})
            fig = go.Figure()
            for col, nombre, color in (("estrategia", "Estrategia", AZUL), ("spy", "SPY", NARANJA), ("qqq", "QQQ", AQUA)):
                fig.add_bar(x=anual.index, y=anual[col] * 100, name=nombre, marker=dict(color=color, cornerradius=3))
            fig.update_layout(barmode="group", bargap=0.25, bargroupgap=0.05)
            st.markdown("**Rendimiento por año (%)**")
            st.plotly_chart(base_layout(fig, 300), width="stretch")

        with st.expander("Peores caídas y advertencias"):
            st.dataframe(pd.DataFrame(resumen["caidas_completo"]).assign(caida=lambda x: (x.caida * 100).round(1)),
                         hide_index=True, width="stretch")
            st.markdown("""
- El backtest antes de que existieran los ETFs (SSO 2006, UPRO 2009, TQQQ 2010) usa versiones sintéticas calibradas con los reales.
- Decidir a las 15:40 en vez de con el cierre restó cerca de 1 punto al año en 2016-2026 y llevó la caída máxima a −47.5 %.
- En 2010-2026 la estrategia (15.7 %) rindió menos que solo comprar QQQ (18.6 %): gana sobre todo en desplomes largos (2000-2002, 2008).
- Rendimientos pasados no garantizan los futuros. Los ETFs apalancados pueden perder mucho en días de pánico.
""")

        sr = leer_csv(str(ESTRATEGIA / "senales_recientes.csv"), index_col=0, parse_dates=True)
        if sr is not None:
            st.markdown("**Precio contra su promedio (último año y medio)**")
            fig = go.Figure()
            fig.add_scatter(x=sr.index, y=sr["spx"] / sr["spx"].iloc[-1] * 100, name="S&P 500", line=dict(color=NARANJA, width=2))
            fig.add_scatter(x=sr.index, y=sr["sma_spx"] / sr["spx"].iloc[-1] * 100, name="SMA 200 S&P", line=dict(color=NARANJA, width=1.5, dash="dot"))
            fig.add_scatter(x=sr.index, y=sr["ndx"] / sr["ndx"].iloc[-1] * 100, name="Nasdaq-100", line=dict(color=AQUA, width=2))
            fig.add_scatter(x=sr.index, y=sr["sma_ndx"] / sr["ndx"].iloc[-1] * 100, name="SMA 100 Nasdaq", line=dict(color=AQUA, width=1.5, dash="dot"))
            st.plotly_chart(base_layout(fig, 340, yaxis_title="hoy = 100"), width="stretch")


# ----------------------------------------------------------------------------------
# 3. Operaciones
# ----------------------------------------------------------------------------------
with tabs[3]:
    if ops is None or ops.empty:
        st.info("Todavía no hay operaciones registradas.")
    else:
        t1, t2, t3 = st.columns(3)
        t1.metric("Operaciones", len(ops))
        t2.metric("Comisiones pagadas", f"{ops['comision'].sum():,.2f} USD")
        t3.metric("Importe operado", f"{ops['importe'].sum():,.0f} USD")
        st.dataframe(ops.sort_values(["fecha", "hora"], ascending=False), hide_index=True, width="stretch")
    if ultima:
        with st.expander(f"Detalle de la última sesión ({ultima.get('fecha')})"):
            st.json(ultima)
    carpeta = BOT / "bitacora"
    logs = sorted(carpeta.glob("*.log"), reverse=True) if carpeta.exists() else []
    if logs:
        elegido = st.selectbox("Bitácora del día", [p.stem for p in logs])
        st.code((carpeta / f"{elegido}.log").read_text(encoding="utf-8")[-20000:], language="text")


# ----------------------------------------------------------------------------------
# 4. Portafolio
# ----------------------------------------------------------------------------------
ARCHIVO_LISTA = CONFIG / "portafolio.json"


def lista_guardada() -> list[str]:
    try:
        return json.loads(ARCHIVO_LISTA.read_text(encoding="utf-8"))["tickers"]
    except Exception:  # noqa: BLE001
        return ["AAPL", "MSFT", "NVDA"]


def guardar_lista(tickers: list[str]) -> str:
    contenido = json.dumps({"_nota": "Lista de la pestaña Portafolio.", "tickers": tickers}, indent=1, ensure_ascii=False) + "\n"
    msg = []
    try:
        ARCHIVO_LISTA.write_text(contenido, encoding="utf-8")
        msg.append("guardada en este servidor")
    except Exception as e:  # noqa: BLE001
        msg.append(f"no se pudo guardar localmente ({e})")
    token = st.secrets.get("GITHUB_TOKEN", None) if hasattr(st, "secrets") else None
    if token:
        import requests
        repo = st.secrets.get("GITHUB_REPO", "Rudy135666/trading-autonomo")
        url = f"https://api.github.com/repos/{repo}/contents/config/portafolio.json"
        h = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
        sha = requests.get(url, headers=h, timeout=20).json().get("sha")
        r = requests.put(url, headers=h, timeout=20, json={"message": "Portafolio: lista de empresas actualizada desde el dashboard",
                                                           "content": base64.b64encode(contenido.encode()).decode(), "sha": sha})
        msg.append("y en GitHub" if r.ok else f"GitHub respondió {r.status_code}")
    return "Lista " + " ".join(msg)


@st.cache_data(ttl=3600, show_spinner=False)
def precios_portafolio(tickers: tuple[str, ...], anios: int) -> pd.DataFrame:
    return pf.descargar(list(tickers), anios)


@st.cache_data(ttl=3600, show_spinner=False)
def calcular(tickers: tuple[str, ...], anios: int, wmin: float, wmax: float, rf: float, metodo_mu: str, n_sim: int, ventana: float):
    precios = precios_portafolio(tuple(sorted(set(tickers) | {"SPY"})), anios)
    if precios.empty:
        return None
    activos = [t for t in tickers if t in precios.columns and precios[t].notna().mean() > 0.8]
    sin_datos = [t for t in tickers if t not in activos]
    p = precios[activos].dropna()
    rend = p.pct_change().dropna()
    mu, cov = pf.estimar(rend, metodo_mu)
    carteras = {m: pf.optimizar(mu, cov, m, rf, wmin, wmax) for m in pf.METODOS}
    sims = pf.simular_carteras(mu, cov, n_sim, wmin, wmax, rf)
    fr = pf.frontera(mu, cov, wmin, wmax, 20)
    oos = pf.fuera_de_muestra(p, list(pf.METODOS), ventana, rf, wmin, wmax, metodo_mu)
    spy = precios["SPY"].pct_change().reindex(oos.index) if len(oos) else None
    return {"activos": activos, "sin_datos": sin_datos, "mu": mu, "cov": cov, "carteras": carteras, "sims": sims, "frontera": fr,
            "oos": oos, "spy": spy, "rend": rend, "ultimo": p.iloc[-1], "desde": p.index[0].date(), "hasta": p.index[-1].date()}


with tabs[4]:
    st.subheader("Simulador de portafolios")
    st.caption("Agrega empresas, simula miles de carteras y compara métodos. El mejor método se elige por cómo le habría ido "
               "fuera de muestra (optimizando cada trimestre solo con los años anteriores), no por el pasado que ya vio.")
    if "lista" not in st.session_state:
        st.session_state.lista = lista_guardada()
    l1, l2, l3 = st.columns([3, 2, 1])
    nuevos = l2.text_input("Agregar empresas (tickers separados por coma)", placeholder="ej. TSLA, AMD, BRK-B, WALMEX.MX")
    if l2.button("Agregar", width="stretch") and nuevos.strip():
        for t in [x.strip().upper() for x in nuevos.replace(";", ",").split(",") if x.strip()]:
            if t not in st.session_state.lista:
                st.session_state.lista.append(t)
        st.rerun()
    elegidos = l1.multiselect("Empresas en el análisis", st.session_state.lista, default=st.session_state.lista)
    if l3.button("💾 Guardar lista", width="stretch"):
        st.session_state.lista = elegidos
        st.success(guardar_lista(elegidos))

    with st.form("parametros"):
        f1, f2, f3, f4 = st.columns(4)
        anios = f1.select_slider("Años de historia", [3, 5, 7, 10, 15], value=10)
        wmax = f2.slider("Peso máximo por empresa", 5, 100, 30, step=5, format="%d %%") / 100
        wmin = f3.slider("Peso mínimo por empresa", 0, 10, 0, format="%d %%") / 100
        irx, _ = ultimo_cierre("^IRX")
        rf = f4.number_input("Tasa libre de riesgo anual (%)", 0.0, 15.0, round(irx, 2) if irx else 4.0, 0.25) / 100
        g1, g2, g3, g4 = st.columns(4)
        metodo_mu = g1.selectbox("Rendimiento esperado", ["contraido", "historico"],
                                 format_func=lambda x: "Contraído al promedio (más robusto)" if x == "contraido" else "Histórico puro")
        n_sim = g2.select_slider("Carteras simuladas", [1000, 5000, 10000, 20000], value=10000)
        monto = g3.number_input("Monto a invertir (USD)", 100.0, 10_000_000.0, 1000.0, 100.0)
        horizonte = g4.select_slider("Horizonte de proyección (años)", [1, 2, 3, 5, 10], value=5)
        listo = st.form_submit_button("Calcular", type="primary", width="stretch")

    if listo or st.session_state.get("calculado"):
        st.session_state.calculado = True
        if len(elegidos) < 2:
            st.warning("Elige al menos 2 empresas.")
        else:
            with st.spinner("Descargando precios y optimizando..."):
                res = calcular(tuple(elegidos), anios, wmin, wmax, rf, metodo_mu, n_sim, 3.0 if anios >= 5 else 2.0)
            if res is None or len(res["activos"]) < 2:
                st.error("No se pudieron descargar precios suficientes de Yahoo. Revisa los tickers.")
            else:
                if res["sin_datos"]:
                    st.warning(f"Sin historia suficiente, se omiten: {', '.join(res['sin_datos'])}")
                if wmax * len(res["activos"]) < 1:
                    st.info(f"Con {len(res['activos'])} empresas el peso máximo efectivo sube a {100 / len(res['activos']):.0f} %.")
                mu, cov, carteras = res["mu"], res["cov"], res["carteras"]
                st.caption(f"Datos del {res['desde']} al {res['hasta']} · {len(res['activos'])} empresas")

                # Comparación de métodos
                filas = []
                oos = res["oos"]
                for m, nombre in pf.METODOS.items():
                    en = pf.resumen(carteras[m], mu, cov, rf)
                    fila = {"Método": nombre, "Rend. esperado": en["rendimiento"], "Volatilidad": en["volatilidad"], "Sharpe esperado": en["sharpe"]}
                    if len(oos):
                        mo = sbt.metricas(oos[nombre])
                        fila.update({"Anual fuera de muestra": mo["cagr"], "Caída máx. f. de m.": mo["caida_max"],
                                     "Sharpe f. de m.": (oos[nombre].mean() * 252 - rf) / (oos[nombre].std() * np.sqrt(252))})
                    filas.append(fila)
                tabla = pd.DataFrame(filas)
                mejor = tabla.sort_values("Sharpe f. de m." if len(oos) else "Sharpe esperado", ascending=False)["Método"].iloc[0]
                clave_mejor = {v: k for k, v in pf.METODOS.items()}[mejor]
                st.success(f"**Recomendado: {mejor}** — el mejor Sharpe fuera de muestra"
                           f"{' (rebalanceando cada trimestre desde ' + str(oos.index[0].date()) + ')' if len(oos) else ''}.")
                vista = tabla.copy()
                for c in vista.columns:
                    if c in ("Sharpe esperado", "Sharpe f. de m."):
                        vista[c] = vista[c].map(lambda x: f"{x:.2f}")
                    elif c != "Método":
                        vista[c] = vista[c].map(lambda x: pct(x))
                st.dataframe(vista, hide_index=True, width="stretch")

                # Nube de carteras y frontera
                sims = res["sims"]
                fig = go.Figure()
                fig.add_scatter(x=sims["volatilidad"] * 100, y=sims["rendimiento"] * 100, mode="markers", name="Carteras al azar",
                                marker=dict(size=4, color=sims["sharpe"], colorscale=SECUENCIAL, showscale=True,
                                            colorbar=dict(title="Sharpe", thickness=12), opacity=0.6),
                                hovertemplate="Vol %{x:.1f} % · Rend %{y:.1f} %<extra></extra>")
                fr = res["frontera"]
                fig.add_scatter(x=fr["volatilidad"] * 100, y=fr["rendimiento"] * 100, mode="lines", name="Frontera eficiente",
                                line=dict(color="#1B2230", width=2))
                simbolos = {"max_sharpe": "star", "min_vol": "diamond", "paridad_riesgo": "square", "hrp": "triangle-up", "igual": "circle"}
                colores = {"max_sharpe": NARANJA, "min_vol": AQUA, "paridad_riesgo": AMARILLO, "hrp": VIOLETA, "igual": GRIS}
                for m, nombre in pf.METODOS.items():
                    en = pf.resumen(carteras[m], mu, cov, rf)
                    fig.add_scatter(x=[en["volatilidad"] * 100], y=[en["rendimiento"] * 100], mode="markers", name=nombre,
                                    marker=dict(size=15, symbol=simbolos[m], color=colores[m], line=dict(color="white", width=2)))
                vol_a = np.sqrt(np.diag(cov)) * 100
                fig.add_scatter(x=vol_a, y=mu.values * 100, mode="markers+text", text=list(mu.index), textposition="top center",
                                name="Empresas", marker=dict(size=8, color="#5b6475"), textfont=dict(size=11, color=TEXTO2))
                fig.update_xaxes(title="Volatilidad anual (%)")
                fig.update_yaxes(title="Rendimiento esperado anual (%)")
                st.plotly_chart(base_layout(fig, 520, hovermode="closest"), width="stretch")

                # Cartera elegida
                st.subheader("Cartera")
                nombres = list(pf.METODOS.values())
                sel = st.selectbox("Ver cartera", nombres, index=nombres.index(mejor))
                clave_sel = {v: k for k, v in pf.METODOS.items()}[sel]
                w = carteras[clave_sel].sort_values(ascending=False)
                w = w[w > 0.0005]
                rc = pf.contribucion_riesgo(w, cov)
                p1, p2 = st.columns(2)
                with p1:
                    fig = go.Figure()
                    fig.add_bar(y=w.index[::-1], x=w.values[::-1] * 100, orientation="h", name="Peso", marker=dict(color=AZUL, cornerradius=4))
                    fig.add_bar(y=rc.index[::-1], x=rc.reindex(w.index).values[::-1] * 100, orientation="h", name="Aporte al riesgo",
                                marker=dict(color=NARANJA, cornerradius=4))
                    fig.update_layout(barmode="group", bargap=0.3)
                    fig.update_xaxes(title="%")
                    st.plotly_chart(base_layout(fig, 60 + 34 * len(w), hovermode="y unified"), width="stretch")
                with p2:
                    precios_hoy = res["ultimo"]
                    asign = pd.DataFrame({"Peso": w, "USD": w * monto, "Precio": precios_hoy.reindex(w.index)})
                    asign["Acciones (enteras)"] = np.floor(asign["USD"] / asign["Precio"]).astype(int)
                    asign["Sobrante USD"] = asign["USD"] - asign["Acciones (enteras)"] * asign["Precio"]
                    vista = asign.copy()
                    vista["Peso"] = vista["Peso"].map(lambda x: pct(x))
                    st.dataframe(vista.round(2), width="stretch")
                    en = pf.resumen(carteras[clave_sel], mu, cov, rf)
                    st.caption(f"Esperado: {pct(en['rendimiento'])} al año con volatilidad de {pct(en['volatilidad'])} "
                               f"(Sharpe {en['sharpe']:.2f}). Sobrante total sin invertir: {asign['Sobrante USD'].sum():,.2f} USD "
                               "(si tu broker permite fracciones, puedes invertirlo).")

                # Fuera de muestra
                if len(oos):
                    st.subheader("¿Cómo le habría ido a cada método? (fuera de muestra)")
                    fig = go.Figure()
                    paleta = {"Máximo Sharpe": NARANJA, "Mínima volatilidad": AQUA, "Paridad de riesgo": AMARILLO,
                              "HRP (jerárquica)": VIOLETA, "Pesos iguales": GRIS}
                    for col in oos.columns:
                        fig.add_scatter(x=oos.index, y=monto * (1 + oos[col]).cumprod(), name=col,
                                        line=dict(color=paleta.get(col, AZUL), width=3 if col == mejor else 1.8))
                    if res["spy"] is not None:
                        fig.add_scatter(x=oos.index, y=monto * (1 + res["spy"].fillna(0)).cumprod(), name="SPY",
                                        line=dict(color="#1B2230", width=1.5, dash="dot"))
                    fig.update_yaxes(title="USD")
                    st.plotly_chart(base_layout(fig, 420), width="stretch")

                # Proyección
                st.subheader(f"Proyección a {horizonte} años ({sel})")
                r_cart = res["rend"][w.index] @ w
                pr = pf.proyeccion(r_cart, horizonte, monto, n=2000)
                pc = pr["percentiles"]
                fig = go.Figure()
                fig.add_scatter(x=pc.index, y=pc[95], line=dict(width=0), showlegend=False, hoverinfo="skip")
                fig.add_scatter(x=pc.index, y=pc[5], fill="tonexty", fillcolor="rgba(37,125,224,0.12)", line=dict(width=0),
                                name="90 % de los escenarios")
                fig.add_scatter(x=pc.index, y=pc[75], line=dict(width=0), showlegend=False, hoverinfo="skip")
                fig.add_scatter(x=pc.index, y=pc[25], fill="tonexty", fillcolor="rgba(37,125,224,0.28)", line=dict(width=0),
                                name="50 % de los escenarios")
                fig.add_scatter(x=pc.index, y=pc[50], name="Escenario mediano", line=dict(color=AZUL, width=2.5))
                fig.update_xaxes(title="Años")
                fig.update_yaxes(title="USD")
                st.plotly_chart(base_layout(fig, 380), width="stretch")
                q1, q2, q3, q4 = st.columns(4)
                q1.metric("Escenario mediano", f"{pr['final'][50]:,.0f} USD", pct(pr["cagr_mediano"], 1, True) + " al año")
                q2.metric("Escenario malo (5 %)", f"{pr['final'][5]:,.0f} USD")
                q3.metric("Escenario bueno (95 %)", f"{pr['final'][95]:,.0f} USD")
                q4.metric("Probabilidad de perder", pct(pr["prob_perdida"], 0))
                st.caption("Remuestreo de bloques de 20 días de la historia de esta cartera. Supone que el futuro se parece al pasado, "
                           "que casi nunca es cierto: tómalo como un rango de referencia, no como un pronóstico.")

                with st.expander("Correlaciones"):
                    corr = res["rend"].corr()
                    fig = go.Figure(go.Heatmap(z=corr.values, x=corr.columns, y=corr.index, zmin=-1, zmax=1, colorscale=DIVERGENTE,
                                               text=np.round(corr.values, 2), texttemplate="%{text}", xgap=2, ygap=2))
                    st.plotly_chart(base_layout(fig, 60 + 32 * len(corr), hovermode="closest"), width="stretch")
                st.caption("Esto es una herramienta de análisis, no una recomendación de inversión.")


# ----------------------------------------------------------------------------------
# 5. Sistema
# ----------------------------------------------------------------------------------
with tabs[5]:
    st.subheader("Estado de los datos")
    filas = []
    for t in HISTORIA:
        p, f = ultimo_cierre(t)
        filas.append({"Serie": t, "Descripción": DESCRIPCION.get(t, ""), "Último día": f, "Último cierre": p})
    st.dataframe(pd.DataFrame(filas), hide_index=True, width="stretch")
    if resumen:
        st.caption(f"Backtest recalculado: {resumen['actualizado']}")
    st.subheader("Cómo corre solo")
    st.markdown("""
- **Operar** (`.github/workflows/operar.yml`): cada día hábil por la tarde. Revisa el calendario de NYSE, levanta IB Gateway
  con tu cuenta de práctica, decide a las 15:40 NY (14:40 CDMX en invierno) y manda órdenes al cierre. En días de cierre
  anticipado (13:00) decide a las 12:40.
- **Datos** (`datos.yml`): después del cierre: precios, backtest, calendario y valuación del libro.
- **Prueba de conexión** (`conexion.yml`): a mano, en cualquier momento; no manda órdenes.
- **Pausar el bot**: en GitHub → Settings → Secrets and variables → Actions → *Variables*, crea `BOT_PAUSA` = `SI`.
  Para reanudar, bórrala. También puedes desactivar el workflow en la pestaña Actions.
- **Candados**: solo opera cuentas de práctica (DU…), solo los 8 ETFs del universo y nunca compra más que el capital asignado.
""")
    if estado:
        with st.expander("Estado interno del bot (estado.json)"):
            st.json({k: v for k, v in estado.items() if k != "ejecuciones"})
    st.caption(f"Universo: {', '.join(UNIVERSO)} · Hora de esta página: {datetime.now(NY):%Y-%m-%d %H:%M} NY")
