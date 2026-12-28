"""Datos para la investigación intradía de acciones (corre en GitHub Actions con las llaves de Alpaca).

Pasos:
- universo: componentes del S&P 500 y Nasdaq-100.
- barras:   barras de 5 minutos (SIP) desde 2016 de cada acción → por acción y día: primera vela, rango de
            15 min, pre-mercado, OHLC del día, ATR de 14 días y el resultado de la ruptura del rango de
            apertura (largo y corto) con varios stops. Solo se guarda el resumen por día, no las barras.
- noticias: titulares de Benzinga (Alpaca) entre el cierre anterior y las 9:35 para las 40 acciones con
            más volumen relativo en la primera vela de cada día.

    python -m investigacion.datos_acciones --paso todo --salida salida/
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sistema import universo as suniverso  # noqa: E402
from sistema.alpaca import Alpaca  # noqa: E402

INICIO = "2016-01-01T00:00:00Z"
STOPS = (0.05, 0.10, 0.20, 0.35)          # múltiplos del ATR de 14 días
BARRAS_DIA = 78                            # 9:30 a 15:55, barras de 5 min


# ----------------------------------------------------------------------------------
# Rasgos por día
# ----------------------------------------------------------------------------------
def matrices(b: pd.DataFrame):
    """Barras de 5 min (índice NY) → matrices días × 78 del horario regular y datos de pre-mercado."""
    minutos = b.index.hour * 60 + b.index.minute
    dia = b.index.normalize().tz_localize(None)
    reg = (minutos >= 570) & (minutos < 960)
    pre = (minutos >= 240) & (minutos < 570)
    r = b[reg].copy()
    r["j"] = ((minutos[reg] - 570) // 5).astype(int)
    r["dia"] = dia[reg]
    dias = pd.Index(sorted(r["dia"].unique()))
    pos = dias.get_indexer(r["dia"])
    out = {}
    for col in ("o", "h", "l", "c", "v"):
        m = np.full((len(dias), BARRAS_DIA), np.nan)
        m[pos, r["j"].to_numpy()] = r[col].to_numpy()
        out[col] = m
    p = b[pre]
    pdias = dia[pre]
    pv = p["v"].groupby(pdias).sum().reindex(dias)
    pc = p["c"].groupby(pdias).last().reindex(dias)
    return dias, out, pv.to_numpy(), pc.to_numpy()


def _primera(mascara: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    hay = mascara.any(axis=1)
    return hay, np.where(hay, mascara.argmax(axis=1), -1)


def ruptura(M: dict, nivel_l: np.ndarray, nivel_s: np.ndarray, j0: int, atr: np.ndarray, cierre: np.ndarray) -> dict:
    """Entrada con orden stop al romper el nivel (después de la barra j0-1); stop a k×ATR; si no salta el
    stop, sale al cierre. Si la barra de entrada también toca el stop se asume que salió (conservador)."""
    O, H, L = M["o"], M["h"], M["l"]
    n = len(O)
    cols = np.arange(BARRAS_DIA)[None, :]
    filas = np.arange(n)
    res = {}
    for lado, nivel in (("l", nivel_l), ("s", nivel_s)):
        toca = (H >= nivel[:, None]) if lado == "l" else (L <= nivel[:, None])
        toca &= cols >= j0
        toca &= ~np.isnan(H)
        hay, jt = _primera(toca)
        o_t = O[filas, np.clip(jt, 0, None)]
        entrada = np.fmax(nivel, o_t) if lado == "l" else np.fmin(nivel, o_t)
        entrada = np.where(hay, entrada, np.nan)
        res[f"t_{lado}"] = np.where(hay, jt, -1).astype(np.int16)
        res[f"e_{lado}"] = entrada.astype(np.float32)
        despues = cols >= jt[:, None]
        for k in STOPS:
            stop = entrada - k * atr if lado == "l" else entrada + k * atr
            golpe = ((L <= stop[:, None]) if lado == "l" else (H >= stop[:, None])) & despues & hay[:, None]
            golpe &= ~np.isnan(L)
            hs, js = _primera(golpe)
            o_s = O[filas, np.clip(js, 0, None)]
            salida_stop = np.where(js == jt, stop, np.fmin(stop, o_s) if lado == "l" else np.fmax(stop, o_s))
            salida = np.where(hs, salida_stop, cierre)
            r = (salida / entrada - 1) if lado == "l" else (1 - salida / entrada)
            res[f"r_{lado}_{int(k * 100):02d}"] = np.where(hay, r, np.nan).astype(np.float32)
        r_c = (cierre / entrada - 1) if lado == "l" else (1 - cierre / entrada)
        res[f"r_{lado}_cierre"] = np.where(hay, r_c, np.nan).astype(np.float32)
    return res


def rasgos(ticker: str, b: pd.DataFrame) -> pd.DataFrame:
    if b.empty:
        return pd.DataFrame()
    dias, M, pv, pc = matrices(b)
    O, H, L, C, V = M["o"], M["h"], M["l"], M["c"], M["v"]
    ultimo = BARRAS_DIA - 1 - np.argmax(~np.isnan(C[:, ::-1]), axis=1)
    cierre = C[np.arange(len(C)), ultimo]
    with np.errstate(all="ignore"):
        d = pd.DataFrame({"o": O[:, 0], "h": np.nanmax(H, axis=1), "l": np.nanmin(L, axis=1), "c": cierre,
                          "v": np.nansum(V, axis=1)}, index=dias)
    prev = d["c"].shift(1)
    tr = pd.concat([d["h"] - d["l"], (d["h"] - prev).abs(), (d["l"] - prev).abs()], axis=1).max(axis=1)
    atr = tr.rolling(14, min_periods=10).mean().shift(1).to_numpy()
    with np.errstate(all="ignore"):
        base = {"o1": O[:, 0], "h1": H[:, 0], "l1": L[:, 0], "c1": C[:, 0], "v1": V[:, 0],
                "h15": np.nanmax(H[:, :3], axis=1), "l15": np.nanmin(L[:, :3], axis=1), "c15": C[:, 2],
                "v15": np.nansum(V[:, :3], axis=1), "c30": C[:, 5], "c60": C[:, 11],
                "o": d["o"].to_numpy(), "h": d["h"].to_numpy(), "l": d["l"].to_numpy(), "c": cierre, "v": d["v"].to_numpy(),
                "pv": pv, "pc": pc, "atr": atr, "c_prev": prev.to_numpy(), "n_barras": (~np.isnan(C)).sum(axis=1)}
    out = pd.DataFrame(base, index=dias)
    for nombre, (nl, ns, j0) in {"orb5": (base["h1"], base["l1"], 1), "orb15": (base["h15"], base["l15"], 3)}.items():
        for k, v in ruptura(M, nl, ns, j0, atr, cierre).items():
            out[f"{nombre}_{k}"] = v
    out = out[~np.isnan(out["o1"])]
    out.insert(0, "ticker", ticker)
    out.index.name = "fecha"
    flot = out.select_dtypes("float64").columns
    out[flot] = out[flot].astype(np.float32)
    return out.reset_index()


# ----------------------------------------------------------------------------------
# Pasos
# ----------------------------------------------------------------------------------
def paso_universo(salida: Path) -> pd.DataFrame:
    u = suniverso.descargar()
    u.to_csv(salida / "universo.csv", index=False)
    print(f"[universo] {len(u)} acciones")
    return u


def paso_barras(salida: Path, cli: Alpaca, fin: str) -> None:
    u = pd.read_csv(salida / "universo.csv")
    tmp = salida / "orb_tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    for i, t in enumerate(u["ticker"]):
        f = tmp / f"{t}.parquet"
        if f.exists():
            continue
        try:
            b = cli.barras(suniverso.para_alpaca(t), INICIO, fin, minutos=5, ajuste="split")
            r = rasgos(t, b)
            if len(r):
                r.to_parquet(f, index=False)
            print(f"[barras] {i + 1}/{len(u)} {t}: {len(b)} barras, {len(r)} días ({(time.time() - t0) / 60:.0f} min)", flush=True)
        except Exception as e:  # noqa: BLE001
            print(f"[barras] {t}: error {e}", flush=True)
            if "401" in str(e) or "403" in str(e):
                raise SystemExit("Alpaca rechazó las llaves (401/403): revisa ALPACA_API_KEY y ALPACA_SECRET_KEY")
    partes = [pd.read_parquet(p) for p in sorted(tmp.glob("*.parquet"))]
    todo = pd.concat(partes, ignore_index=True)
    todo["anio"] = pd.to_datetime(todo["fecha"]).dt.year
    destino = salida / "orb"
    destino.mkdir(exist_ok=True)
    for anio, g in todo.groupby("anio"):
        g.drop(columns="anio").to_parquet(destino / f"orb_{anio}.parquet", index=False, compression="zstd")
    (salida / "orb" / "fuente.json").write_text(json.dumps({"feed": cli.feed, "acciones": int(todo["ticker"].nunique()),
                                                             "filas": int(len(todo)), "fin": fin}, indent=1))
    import shutil
    shutil.rmtree(tmp)
    print(f"[barras] listo: {len(todo)} filas, {todo['ticker'].nunique()} acciones, feed {cli.feed}")


def candidatos(salida: Path, n: int = 40) -> pd.DataFrame:
    df = pd.concat([pd.read_parquet(p, columns=["fecha", "ticker", "v1", "o1", "atr"]) for p in sorted((salida / "orb").glob("orb_*.parquet"))])
    df = df.sort_values(["ticker", "fecha"])
    df["v1_media"] = df.groupby("ticker")["v1"].transform(lambda s: s.rolling(14, min_periods=10).mean().shift(1))
    df["rvol"] = df["v1"] / df["v1_media"]
    df = df[(df["o1"] >= 5) & (df["atr"] >= 0.5) & df["rvol"].notna()]
    return df.sort_values("rvol", ascending=False).groupby("fecha").head(n)


def paso_noticias(salida: Path, cli: Alpaca) -> None:
    cand = candidatos(salida)
    fechas = sorted(cand["fecha"].unique())
    todas_fechas = sorted(pd.concat([pd.read_parquet(p, columns=["fecha"]) for p in (salida / "orb").glob("orb_*.parquet")])["fecha"].unique())
    previa = {f: todas_fechas[i - 1] for i, f in enumerate(todas_fechas) if i > 0}
    destino = salida / "noticias"
    destino.mkdir(exist_ok=True)
    hechas = set()
    previas = sorted(destino.glob("noticias_*.parquet"))
    if previas:
        hechas = set(pd.concat([pd.read_parquet(p, columns=["fecha_dia"]) for p in previas])["fecha_dia"].unique())
    lote, t0 = [], time.time()
    for i, f in enumerate(fechas):
        if f not in previa or f in hechas:
            continue
        sims = [suniverso.para_alpaca(t) for t in cand.loc[cand["fecha"] == f, "ticker"]]
        ini = pd.Timestamp(previa[f]).tz_localize("America/New_York") + pd.Timedelta(hours=16)
        fin = pd.Timestamp(f).tz_localize("America/New_York") + pd.Timedelta(hours=9, minutes=35)
        try:
            notas = cli.noticias(sims, ini, fin, maximo=400)
        except Exception as e:  # noqa: BLE001
            print(f"[noticias] {f}: error {e}", flush=True)
            continue
        for nt in notas:
            lote.append({"fecha_dia": f, "id": nt["id"], "fecha": nt["fecha"], "titular": nt["titular"], "resumen": nt["resumen"],
                         "simbolos": ",".join(nt["simbolos"])})
        if (i + 1) % 100 == 0:
            print(f"[noticias] {i + 1}/{len(fechas)} días, {len(lote)} titulares nuevos ({(time.time() - t0) / 60:.0f} min)", flush=True)
        if len(lote) >= 50000:
            pd.DataFrame(lote).to_parquet(destino / f"noticias_{len(list(destino.glob('*.parquet'))):03d}.parquet", index=False)
            lote = []
    if lote:
        pd.DataFrame(lote).to_parquet(destino / f"noticias_{len(list(destino.glob('*.parquet'))):03d}.parquet", index=False)
    cand.to_parquet(salida / "candidatos.parquet", index=False)
    print("[noticias] listo")


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--paso", choices=["universo", "barras", "noticias", "todo"], default="todo")
    a.add_argument("--salida", default="salida")
    a.add_argument("--fin", default=pd.Timestamp.now(tz="UTC").normalize().strftime("%Y-%m-%dT%H:%M:%SZ"))
    args = a.parse_args()
    salida = Path(args.salida)
    salida.mkdir(parents=True, exist_ok=True)
    cli = Alpaca()
    if args.paso in ("universo", "todo") or not (salida / "universo.csv").exists():
        paso_universo(salida)
    if args.paso in ("barras", "noticias", "todo") and not cli.disponible:
        raise SystemExit("Faltan ALPACA_API_KEY / ALPACA_SECRET_KEY")
    if args.paso in ("barras", "todo") and not (salida / "orb" / "fuente.json").exists():
        paso_barras(salida, cli, args.fin)
    if args.paso in ("noticias", "todo"):
        paso_noticias(salida, cli)


if __name__ == "__main__":
    main()
