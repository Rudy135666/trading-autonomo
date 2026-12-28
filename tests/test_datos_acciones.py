"""La ruptura vectorizada coincide con una simulación barra por barra."""
import numpy as np
import pandas as pd

from investigacion.datos_acciones import STOPS, rasgos


def barras(dias=40, semilla=0):
    rng = np.random.default_rng(semilla)
    filas = []
    for d in pd.bdate_range("2024-01-02", periods=dias):
        p = 100 * (1 + rng.normal(0, 0.02))
        for m in list(range(240, 570, 30)) + list(range(570, 960, 5)):
            t = pd.Timestamp(d) + pd.Timedelta(minutes=m)
            o = p
            c = o * (1 + rng.normal(0, 0.004))
            h, l = max(o, c) * (1 + abs(rng.normal(0, 0.002))), min(o, c) * (1 - abs(rng.normal(0, 0.002)))
            filas.append((t, o, h, l, c, rng.integers(1000, 5000)))
            p = c
    df = pd.DataFrame(filas, columns=["t", "o", "h", "l", "c", "v"]).set_index("t")
    df.index = df.index.tz_localize("America/New_York")
    return df


def lento(dia: pd.DataFrame, nivel, lado, j0, atr, k):
    reg = dia.between_time("09:30", "15:55").reset_index(drop=True)
    entrada = None
    for j in range(j0, len(reg)):
        b = reg.iloc[j]
        if entrada is None:
            if (lado == "l" and b.h >= nivel) or (lado == "s" and b.l <= nivel):
                entrada = max(nivel, b.o) if lado == "l" else min(nivel, b.o)
                stop = entrada - k * atr if lado == "l" else entrada + k * atr
                if (lado == "l" and b.l <= stop) or (lado == "s" and b.h >= stop):
                    return (stop / entrada - 1) if lado == "l" else (1 - stop / entrada)
        else:
            if lado == "l" and b.l <= stop:
                return min(stop, b.o) / entrada - 1
            if lado == "s" and b.h >= stop:
                return 1 - max(stop, b.o) / entrada
    if entrada is None:
        return np.nan
    c = reg.iloc[-1].c
    return (c / entrada - 1) if lado == "l" else (1 - c / entrada)


def test_ruptura_igual_a_barra_por_barra():
    b = barras()
    r = rasgos("X", b).set_index("fecha")
    revisados = 0
    for fecha, fila in r.iterrows():
        if np.isnan(fila["atr"]):
            continue
        dia = b[b.index.normalize().tz_localize(None) == fecha]
        for k in STOPS:
            for lado, nivel in (("l", fila["h1"]), ("s", fila["l1"])):
                esperado = lento(dia, nivel, lado, 1, fila["atr"], k)
                obtenido = fila[f"orb5_r_{lado}_{int(k * 100):02d}"]
                assert (np.isnan(esperado) and np.isnan(obtenido)) or abs(esperado - obtenido) < 1e-5, (fecha, lado, k)
                revisados += 1
    assert revisados > 100
    assert r["pv"].notna().all() and (r["n_barras"] == 78).all()
