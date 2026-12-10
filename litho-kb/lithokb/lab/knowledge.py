"""Simulation probes as knowledge objects, and the check of text knowledge against measured knowledge.

A probe result (recipe.probe) becomes effect objects in the knowledge system: increases/decreases(parameter symbol,
metric symbol) with evidence of kind "simulation" (simulator settings, layouts, the derivative and the sign
agreement across layouts) — measured, reproducible, and validated by the same gate as text evidence. The same
effects stated in the corpus can then be compared: agree, contradict, or text-only (not measurable here).
"""
from __future__ import annotations


from .sim import Optics

PARAM_SYMBOL = {"tv": "ilt_tv", "bin": "ilt_bin", "pw": "ilt_pw", "iterations": "ilt_iterations",
                "step": "learning_rate", "momentum": "momentum_term"}
METRIC_SYMBOL = {"epe_mean": "EPE", "pvb": "m_pvb", "mrc": "m_mrc", "complexity": "m_complexity"}


def probe_objects(probe: dict, optics: dict, min_agree: float = 0.67) -> list[dict]:
    out = []
    for p, ms in probe["effects"].items():
        if p not in PARAM_SYMBOL:
            continue
        for m, v in ms.items():
            if m not in METRIC_SYMBOL or v["agree"] < min_agree or not v["grad"]:
                continue
            out.append({"kind": "effect", "predicate": "increases" if v["grad"] > 0 else "decreases",
                        "args": [PARAM_SYMBOL[p], METRIC_SYMBOL[m]], "source": "measured",
                        "scope": {"approximation": "litho-lab ArF 1.35NA annular"},
                        "elasticity_u": v["grad"],
                        "evidence": [{"kind": "simulation", "probe": {
                            "simulator": {**Optics().__dict__, **optics}, "layouts": probe["layouts"],
                            "parameter": p, "metric": m, "du": probe["du"], "grad": v["grad"], "agree": v["agree"],
                            "per_layout": v["per_layout"]}}]})
    return out


SAME = {"reg_weight": "ilt_tv", "max_EPE": "EPE"}  # corpus symbol -> the code-side symbol it denotes here


def compare(text_effects: list[dict], measured: list[dict], same: dict | None = None) -> dict:
    """Text claims vs measured effects on the same (cause, effect) pair; also two-step text chains
    (a -> x -> b, sign product) when the measured pair is a -> b."""
    same = {**SAME, **(same or {})}
    norm = lambda a: same.get(a, a)  # noqa: E731
    msign = {tuple(o["args"]): (1 if o["predicate"] == "increases" else -1) for o in measured}
    direct = {}
    for o in text_effects:
        if o["predicate"] in ("increases", "decreases") and not o.get("negated"):
            direct[(norm(o["args"][0]), norm(o["args"][1]))] = 1 if o["predicate"] == "increases" else -1
    chained = {}
    for (a, x), s1 in direct.items():
        for (x2, b), s2 in direct.items():
            if x2 == x and a != b and (a, b) not in direct:
                chained[(a, b)] = (s1 * s2, x)
    text_effects = [dict(o, args=[norm(o["args"][0]), norm(o["args"][1])]) for o in text_effects]
    for (a, b), (sg, x) in chained.items():
        if (a, b) in msign:
            text_effects.append({"predicate": "increases" if sg > 0 else "decreases", "args": [a, b], "via": x})
    agree, contradict, untested = [], [], []
    for o in text_effects:
        if o["predicate"] not in ("increases", "decreases") or o.get("negated"):
            continue
        s = 1 if o["predicate"] == "increases" else -1
        k = tuple(o["args"])
        label = f"{o['predicate']}({', '.join(k)})" + (f" [chain via {o['via']}]" if o.get("via") else "")
        if k in msign:
            (agree if msign[k] == s else contradict).append(label)
        else:
            untested.append(f"{o['predicate']}({', '.join(k)})")
    return {"agree": agree, "contradict": contradict, "untested": untested}


__all__ = ["probe_objects", "compare", "PARAM_SYMBOL", "METRIC_SYMBOL", "SAME"]


