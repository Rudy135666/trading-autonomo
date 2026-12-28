"""Noticias: tono (léxico financiero) y tipo de catalizador de cada titular.

El léxico viene del escáner de pre-mercado anterior (frases como "raises guidance" pesan doble).
Los catalizadores se detectan por palabras clave en el titular. Ambos sirven igual con titulares
históricos (para probar si las noticias ayudan) y del día (para operar).
"""
from __future__ import annotations

import re
from collections import Counter

FRASES_POSITIVAS = [
    "beats estimates", "tops estimates", "beat estimates", "beats expectations", "tops expectations",
    "beat expectations", "raises guidance", "raised guidance", "raises outlook", "raises forecast", "lifts guidance",
    "boosts outlook", "lifts outlook", "hikes forecast", "record revenue", "record quarter", "price target raised",
    "raises price target", "raises target", "upgraded to buy", "upgrades to buy", "share buyback", "stock buyback",
    "share repurchase", "raises dividend", "dividend hike", "fda approval", "fda approves", "wins contract",
    "awarded contract", "to be acquired", "agrees to be bought", "takeover bid", "better-than-expected",
    "stronger-than-expected", "above estimates", "above expectations", "upgraded to outperform", "upgraded to overweight",
]
FRASES_NEGATIVAS = [
    "misses estimates", "missed estimates", "miss estimates", "falls short", "fell short", "below estimates",
    "cuts guidance", "lowers guidance", "lowered guidance", "cuts outlook", "lowers outlook", "slashes outlook",
    "weak guidance", "soft guidance", "cuts forecast", "lowers forecast", "price target cut", "lowers price target",
    "cuts price target", "downgraded to sell", "downgrades to sell", "job cuts", "profit warning", "guidance cut",
    "sec charges", "data breach", "worse-than-expected", "weaker-than-expected", "trading halted", "dividend cut",
    "cuts dividend", "suspends dividend", "files for bankruptcy", "below expectations", "downgraded to underperform",
    "downgraded to underweight", "downgraded to neutral", "downgraded to hold",
]
PALABRAS_POSITIVAS = {
    "surge", "surges", "soar", "soars", "soaring", "rally", "rallies", "jump", "jumps", "gain", "gains", "record",
    "beat", "beats", "upgrade", "upgrades", "upgraded", "strong", "stronger", "growth", "rebound", "rebounds",
    "boost", "boosts", "optimism", "bullish", "rise", "rises", "higher", "climb", "climbs", "recovery",
    "approval", "approved", "outperform", "expands", "expansion", "tops", "accelerates", "wins",
    "buyback", "breakthrough", "upbeat", "robust", "raises", "lifts", "pops", "spikes", "overweight",
}
PALABRAS_NEGATIVAS = {
    "plunge", "plunges", "plummet", "plummets", "crash", "crashes", "selloff", "sell-off", "slump", "slumps",
    "tumble", "tumbles", "sink", "sinks", "rout", "panic", "fear", "fears", "recession", "default", "bankruptcy",
    "downgrade", "downgrades", "downgraded", "warning", "warns", "layoffs", "slowdown", "contraction", "crisis",
    "turmoil", "collapse", "losses", "loss", "miss", "misses", "missed", "weak", "weaker", "lawsuit", "probe",
    "investigation", "sanctions", "tariff", "tariffs", "shutdown", "slide", "slides", "drop", "drops", "fall",
    "falls", "decline", "declines", "lower", "bearish", "recall", "halts", "suspends", "delay", "delays",
    "disappoints", "disappointing", "underperform", "fraud", "subpoena", "slashes", "underweight",
}

CATALIZADORES = {
    "resultados": r"\b(earnings|eps|q[1-4]\b|quarter(ly)?|results|revenue|sales (rose|fell|grew)|beats|misses|tops)\b",
    "guia": r"\b(guidance|outlook|forecast|sees (fy|q[1-4]))\b",
    "analistas": r"\b(upgrade[sd]?|downgrade[sd]?|price target|initiates?|reiterates?|maintains|overweight|underweight|outperform|underperform)\b",
    "fusiones": r"\b(acquir(e|es|ed|ing|ition)|merger|takeover|to buy|buyout|deal to|stake in)\b",
    "fda": r"\b(fda|phase (1|2|3|i|ii|iii)|trial|clinical|approval)\b",
    "emision": r"\b(offering|priced|dilut|secondary|convertible notes|at-the-market)\b",
    "legal": r"\b(lawsuit|sec |probe|investigation|subpoena|antitrust|settlement|fine[sd]?)\b",
    "directivos": r"\b(ceo|cfo|resigns|steps down|appoints|names .* (ceo|chief))\b",
    "contratos": r"\b(contract|partnership|partners with|agreement|order from|awarded)\b",
}
_CAT = {k: re.compile(v, re.I) for k, v in CATALIZADORES.items()}


def tono(texto: str) -> float:
    """De -1 (muy negativo) a +1 (muy positivo); 0 si no hay palabras con carga."""
    t = " " + (texto or "").lower() + " "
    pos = neg = 0.0
    for f in FRASES_POSITIVAS:
        if f in t:
            pos += 2
            t = t.replace(f, " ")
    for f in FRASES_NEGATIVAS:
        if f in t:
            neg += 2
            t = t.replace(f, " ")
    palabras = re.findall(r"[a-z][a-z\-]+", t)
    pos += sum(p in PALABRAS_POSITIVAS for p in palabras)
    neg += sum(p in PALABRAS_NEGATIVAS for p in palabras)
    return 0.0 if pos + neg == 0 else round((pos - neg) / (pos + neg), 3)


def catalizadores(texto: str) -> list[str]:
    return [k for k, p in _CAT.items() if p.search(texto or "")]


def resumen_por_simbolo(notas: list[dict], simbolos: list[str]) -> dict[str, dict]:
    """Por símbolo: número de titulares propios, tono promedio y catalizadores."""
    out = {s: {"n": 0, "tono": 0.0, "catalizadores": [], "titulares": []} for s in simbolos}
    acumulado = {s: [] for s in simbolos}
    tipos = {s: Counter() for s in simbolos}
    for n in notas:
        propios = [s for s in n.get("simbolos", []) if s in out]
        # Titulares que mencionan muchas empresas (resúmenes del mercado) no cuentan como catalizador propio
        if not propios or len(n.get("simbolos", [])) > 4:
            continue
        texto = f"{n.get('titular', '')}. {n.get('resumen', '')}"
        t = tono(texto)
        cats = catalizadores(n.get("titular", ""))
        for s in propios:
            out[s]["n"] += 1
            acumulado[s].append(t)
            tipos[s].update(cats)
            if len(out[s]["titulares"]) < 3:
                out[s]["titulares"].append(n.get("titular", "")[:160])
    for s in simbolos:
        if acumulado[s]:
            out[s]["tono"] = round(sum(acumulado[s]) / len(acumulado[s]), 3)
        out[s]["catalizadores"] = [k for k, _ in tipos[s].most_common()]
    return out
