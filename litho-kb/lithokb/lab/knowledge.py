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




# ---------------------------------------------------------------- knowledge for recipe tuning, from the store
# the interface between the ILT code and the knowledge system: recipe parameters and metrics as symbols
BINDING_SYMBOLS = {
    "ilt_tv": {"kind": "weight", "label": "weight of the total-variation (manufacturability) regulariser",
               "aliases": ["TV regularization", "total variation weight"]},
    "ilt_bin": {"kind": "weight", "label": "weight of the binarisation penalty", "aliases": ["binarization weight"]},
    "ilt_pw": {"kind": "weight", "label": "weight of the process-window term in the ILT cost",
               "aliases": ["process window weight"]},
    "ilt_iterations": {"kind": "count", "label": "number of ILT iterations", "aliases": ["ILT iterations"]},
    "learning_rate": {"kind": "ratio", "label": "optimisation step size / learning rate", "aliases": ["learning rate", "step size"]},
    "momentum_term": {"kind": "ratio", "label": "momentum term of the optimiser", "aliases": ["momentum"]},
    "m_pvb": {"kind": "length", "label": "process variation band", "aliases": ["PV band", "PVB"]},
    "m_mrc": {"kind": "count", "label": "mask rule violations", "aliases": ["mask rule violations", "MRC violations"]},
    "m_complexity": {"kind": "ratio", "label": "mask complexity", "aliases": ["mask complexity"]},
}
TEXT_PARAM_SYMS = {"tv": {"ilt_tv", "reg_weight"}, "step": {"learning_rate", "ilt_step"}, "momentum": {"momentum_term"},
                   "iterations": {"ilt_iterations"}, "bin": {"ilt_bin"}, "pw": {"ilt_pw"}}
TEXT_METRIC_SYMS = {"epe_mean": {"EPE", "max_EPE"}, "epe_p95": {"EPE", "max_EPE"}, "pvb": {"m_pvb"},
                    "mrc": {"m_mrc"}, "complexity": {"m_complexity"}}


def ensure_binding(kb) -> list[str]:
    """Register the binding symbols the knowledge base lacks (validated like any vocabulary addition)."""
    from ..kc.registry import Registry, add
    reg = Registry.load(kb)
    added = []
    for name, spec in BINDING_SYMBOLS.items():
        if name in reg.symbols:
            continue
        spec = dict(spec, aliases=[a for a in spec["aliases"] if reg.resolve(a) in (None, name)])
        try:
            add(kb, "symbols", name, spec)
            added.append(name)
        except ValueError:
            pass
        reg = Registry.load(kb)
    return added


def text_effects(objs: list[dict]) -> tuple[list[dict], list[str]]:
    """Recipe effects from corpus objects (not measured ones): direct, one intermediate symbol (sign product),
    and trade-offs (conflicts_with) — computed, with the derivation of each."""
    objs = [o for o in objs if o["kind"] == "effect" and o.get("status") != "rejected" and o.get("source") != "measured"]
    sign = {"increases": 1, "decreases": -1}
    direct, conflicts, src = {}, set(), {}
    for o in objs:
        a, b = o["args"][0], o["args"][1]
        if o["predicate"] in sign and not o.get("negated"):
            direct[(a, b)] = sign[o["predicate"]]
            src[(a, b)] = o["id"]
        if o["predicate"] == "conflicts_with":
            conflicts |= {(a, b), (b, a)}
            src[(a, b)] = src[(b, a)] = o["id"]
    out, why = [], []
    for p, psyms in TEXT_PARAM_SYMS.items():
        for m, msyms in TEXT_METRIC_SYMS.items():
            s, how = None, None
            for ps in psyms:
                for ms in msyms:
                    if (ps, ms) in direct:
                        s, how = direct[(ps, ms)], [src[(ps, ms)]]
                    else:
                        for (x1, x2), s1 in direct.items():
                            if x1 == ps and (x2, ms) in direct:
                                s, how = s1 * direct[(x2, ms)], [src[(x1, x2)], src[(x2, ms)]]
                    if s is None:
                        for (x1, x2), s1 in direct.items():
                            if x1 == ps and (x2, ms) in conflicts and s1 < 0:
                                s, how = 1, [src[(x1, x2)], src[(x2, ms)]]
            if s is not None:
                out.append({"param": p, "metric": m, "sign": s, "from": how})
                why.append(f"{p} -> {m}: {'+' if s > 0 else '-'}")
    return out, why


def table_from_objects(objs: list[dict], use_text: bool = True, use_measured: bool = True) -> dict:
    """The knowledge table of recipe.knowledge_table, built from the store: measured effects (magnitudes) and
    corpus effects (signs). Returns {"table", "measured", "text"} for display."""
    from . import recipe as RC
    inv_p = {v: k for k, v in PARAM_SYMBOL.items()}
    inv_m = {v: k for k, v in METRIC_SYMBOL.items()}
    probe = {"effects": {}}
    measured = []
    if use_measured:
        for o in objs:
            if o.get("source") != "measured" or o.get("status") == "rejected":
                continue
            p, m = inv_p.get(o["args"][0]), inv_m.get(o["args"][1])
            pr = (o.get("evidence") or [{}])[0].get("probe") or {}
            if p and m:
                probe["effects"].setdefault(p, {})[m] = {"grad": float(o.get("elasticity_u", pr.get("grad", 0.0))),
                                                         "agree": float(pr.get("agree", 1.0))}
                measured.append({"param": p, "metric": m, "grad": probe["effects"][p][m]["grad"],
                                 "agree": probe["effects"][p][m]["agree"], "id": o["id"]})
    tfx = text_effects(objs)[0] if use_text else []
    table = RC.knowledge_table(probe if measured else None, tfx)
    return {"table": table, "measured": measured, "text": tfx}


__all__ += ["ensure_binding", "text_effects", "table_from_objects", "BINDING_SYMBOLS"]
