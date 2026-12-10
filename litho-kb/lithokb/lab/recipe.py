"""Recipe knowledge for ILT: probes, knowledge objects, and recipe search strategies (knowledge-guided and blind).

Search space: each recipe parameter is mapped to u in [0, 1] (log scale for scale-like parameters). The composite
score of ilt.evaluate (lower is better) is the objective.

Knowledge, as effects of a recipe parameter p on a metric y (epe_mean, epe_p95, pvb, mrc, complexity):
  text        effects the formaliser extracted from the corpus, with verified quotes (sign only)
  simulation  probes on TRAIN layouts: finite differences in u around the default recipe, averaged over layouts;
              sign agreement across layouts is the confidence; the mean derivative dy/du is the magnitude
Computing with it: by the chain rule over the score's definition, dS/du_p = sum_y w_y * dy/du_p. The knowledge-guided
search moves along -dS/du (only parameters whose sign is reliable), line-searches, then refines the strongest
parameters in their known beneficial direction — no evaluation is spent on probing directions on the new layout.

Strategies compared at an equal number of simulator evaluations per test layout:
  default            the default recipe (1 evaluation)
  random             uniform random recipes in u
  coordinate         blind coordinate search: +delta then -delta per parameter, keep improvements
  transfer           the best recipe found on the TRAIN layouts, applied unchanged (knowledge = one stored recipe)
  guided[text|sim|both]  knowledge-guided search with text, simulation or both kinds of effects
"""
from __future__ import annotations

import math
import multiprocessing as mp
from functools import lru_cache

import numpy as np

from . import ilt
from . import patterns as P
from .sim import Optics, Simulator

PARAMS = ["step", "momentum", "iterations", "beta", "resist_a", "tv", "bin", "pw", "pw_defocus"]
LOG = {"step", "iterations", "beta", "resist_a"}
METRICS = ["epe_mean", "epe_p95", "pvb", "mrc", "complexity"]
OPTICS = dict(source_step=0.25)  # 16 source points: about 3x faster than 0.2, metrics within a few percent


def to_u(p, v):
    _, lo, hi = ilt.RECIPE[p]
    if p in LOG:
        return (math.log(v) - math.log(lo)) / (math.log(hi) - math.log(lo))
    return (v - lo) / (hi - lo)


def from_u(p, u):
    _, lo, hi = ilt.RECIPE[p]
    u = min(1.0, max(0.0, u))
    if p in LOG:
        return math.exp(math.log(lo) + u * (math.log(hi) - math.log(lo)))
    return lo + u * (hi - lo)


def recipe_from_u(u: dict) -> dict:
    return ilt.clip_recipe({p: from_u(p, u[p]) for p in PARAMS})


def u_from_recipe(r: dict) -> dict:
    r = ilt.clip_recipe(r)
    return {p: to_u(p, r[p]) for p in PARAMS}


def score_grad(metric_grads: dict, last_eval: dict | None = None) -> float:
    """dS/du from metric derivatives, by the chain rule over the score's definition in ilt.evaluate."""
    g = metric_grads
    cx_active = 1.0 if (last_eval is None or last_eval.get("complexity", 2.0) > 1.5) else 0.0
    return (g.get("epe_mean", 0.0) + 0.5 * g.get("epe_p95", 0.0) + 0.5 * g.get("pvb", 0.0)
            + 0.02 * g.get("mrc", 0.0) + 2.0 * cx_active * g.get("complexity", 0.0))


# ---------------------------------------------------------------- parallel evaluation
@lru_cache(maxsize=4)
def _sim():
    return Simulator(Optics(**OPTICS))


def _eval(args):
    layout, recipe = args
    t = P.LAYOUTS[layout]()
    r = ilt.run(_sim(), t, recipe)
    return {k: r[k] for k in METRICS + ["score", "seconds"]}


class Evaluator:
    """Runs (layout, recipe) jobs; workers=0 runs them in-process (used inside the web server's job threads)."""

    def __init__(self, workers: int = 4, on_progress=None):
        self.pool = mp.get_context("fork").Pool(workers) if workers else None
        self.count = 0
        self.on_progress = on_progress

    def many(self, jobs):
        self.count += len(jobs)
        out = self.pool.map(_eval, jobs) if self.pool else [_eval(j) for j in jobs]
        if self.on_progress:
            self.on_progress(self.count)
        return out

    def close(self):
        if self.pool:
            self.pool.close()
            self.pool.join()


# ---------------------------------------------------------------- simulation probes (knowledge acquisition)
def probe(ev: Evaluator, layouts=None, base: dict | None = None, du: float = 0.12) -> dict:
    """{param: {metric: {"grad": mean dy/du, "agree": sign agreement fraction, "per_layout": [...]}}}."""
    layouts = layouts or P.TRAIN
    u0 = u_from_recipe(base or ilt.DEFAULT)
    jobs, plan = [], []
    for lay in layouts:
        jobs.append((lay, recipe_from_u(u0)))
        plan.append((lay, None, 0))
    for p in PARAMS:
        lo_room, hi_room = u0[p], 1 - u0[p]
        for sgn in (+1, -1):
            if (sgn > 0 and hi_room >= du) or (sgn < 0 and lo_room >= du):
                for lay in layouts:
                    u = dict(u0)
                    u[p] = u0[p] + sgn * du
                    jobs.append((lay, recipe_from_u(u)))
                    plan.append((lay, p, sgn))
    res = ev.many(jobs)
    base_by = {lay: r for (lay, p, s), r in zip(plan, res) if p is None}
    out = {}
    for p in PARAMS:
        rows = [(lay, s, r) for (lay, pp, s), r in zip(plan, res) if pp == p]
        out[p] = {}
        for m in METRICS:
            per = []
            for lay in layouts:
                plus = next((r for l2, s, r in rows if l2 == lay and s > 0), None)
                minus = next((r for l2, s, r in rows if l2 == lay and s < 0), None)
                b = base_by[lay]
                if plus and minus:
                    per.append((plus[m] - minus[m]) / (2 * du))
                elif plus:
                    per.append((plus[m] - b[m]) / du)
                elif minus:
                    per.append((b[m] - minus[m]) / du)
            if per:
                mean = float(np.mean(per))
                agree = float(np.mean([np.sign(x) == np.sign(mean) for x in per])) if mean else 0.0
                out[p][m] = {"grad": mean, "agree": agree, "per_layout": [float(x) for x in per]}
    return {"base": u0, "du": du, "layouts": list(layouts), "effects": out,
            "base_eval": {lay: base_by[lay] for lay in layouts}}


def knowledge_table(sim_probe: dict | None, text_effects: list[dict] | None, min_agree: float = 0.67) -> dict:
    """{param: {"dS": derivative of the score (None if unknown), "sources": [...]}} from simulation magnitudes and/or
    text signs (a text effect contributes its sign with a unit magnitude in u-space)."""
    table = {p: {"dS": None, "sources": []} for p in PARAMS}
    if sim_probe:
        for p, ms in sim_probe["effects"].items():
            grads = {m: v["grad"] for m, v in ms.items() if v["agree"] >= min_agree}
            if grads:
                table[p]["dS"] = score_grad(grads)
                table[p]["sources"].append("simulation")
    for eff in text_effects or []:
        p, m, sign = eff["param"], eff["metric"], eff["sign"]
        if p not in table or m not in METRICS:
            continue
        w = {"epe_mean": 1.0, "epe_p95": 0.5, "pvb": 0.5, "mrc": 0.02 * 100, "complexity": 2.0}[m]
        contrib = sign * w * 1.0
        if "simulation" not in table[p]["sources"]:
            table[p]["dS"] = (table[p]["dS"] or 0.0) + contrib
        if "text" not in table[p]["sources"]:
            table[p]["sources"].append("text")
    return table


# ---------------------------------------------------------------- strategies (one test layout, budget B evaluations)
def s_default(ev, layout, budget):
    r = ev.many([(layout, dict(ilt.DEFAULT))])[0]
    return {"best": r["score"], "recipe": dict(ilt.DEFAULT), "trace": [r["score"]]}


def s_transfer(ev, layout, budget, recipe):
    r = ev.many([(layout, recipe)])[0]
    return {"best": r["score"], "recipe": recipe, "trace": [r["score"]]}


def s_random(ev, layout, budget, seed=0):
    rng = np.random.default_rng(seed)
    cands = [recipe_from_u({p: float(rng.random()) for p in PARAMS}) for _ in range(budget)]
    res = ev.many([(layout, c) for c in cands])
    sc = [r["score"] for r in res]
    i = int(np.argmin(sc))
    return {"best": sc[i], "recipe": cands[i], "trace": list(np.minimum.accumulate(sc))}


def s_coordinate(ev, layout, budget, start=None, delta=0.25):
    u = u_from_recipe(start or ilt.DEFAULT)
    best = ev.many([(layout, recipe_from_u(u))])[0]["score"]
    trace, used, k = [best], 1, 0
    order = list(PARAMS)
    while used < budget:
        p = order[k % len(order)]
        k += 1
        for sgn in (+1, -1):
            if used >= budget:
                break
            cand = dict(u)
            cand[p] = min(1.0, max(0.0, u[p] + sgn * delta))
            if cand[p] == u[p]:
                continue
            s = ev.many([(layout, recipe_from_u(cand))])[0]["score"]
            used += 1
            if s < best:
                best, u = s, cand
                trace.append(best)
                break
            trace.append(best)
        if k % len(order) == 0:
            delta *= 0.5
    return {"best": best, "recipe": recipe_from_u(u), "trace": trace}


def s_guided(ev, layout, budget, table, start=None, alphas=(0.15, 0.3, 0.5, 0.8)):
    """Knowledge-guided: line search along -dS/du (parameters with known effects), then refine the strongest
    parameters only in their beneficial direction."""
    u0 = u_from_recipe(start or ilt.DEFAULT)
    known = {p: v["dS"] for p, v in table.items() if v["dS"] not in (None, 0.0)}
    if not known:
        return s_default(ev, layout, budget)
    scale = max(abs(x) for x in known.values())
    d = {p: -known.get(p, 0.0) / scale for p in PARAMS}
    pts = [dict(u0)] + [{p: min(1.0, max(0.0, u0[p] + a * d[p])) for p in PARAMS} for a in alphas]
    pts = pts[:max(1, min(len(pts), budget))]
    res = ev.many([(layout, recipe_from_u(x)) for x in pts])
    sc = [r["score"] for r in res]
    i = int(np.argmin(sc))
    best, u = sc[i], pts[i]
    trace = list(np.minimum.accumulate(sc))
    used = len(pts)
    strongest = sorted(known, key=lambda p: -abs(known[p]))
    step = 0.15
    k = 0
    while used < budget and strongest:
        p = strongest[k % len(strongest)]
        k += 1
        cand = dict(u)
        cand[p] = min(1.0, max(0.0, u[p] - math.copysign(step, known[p])))
        if cand[p] == u[p]:
            if k > 3 * len(strongest):
                break
            continue
        s = ev.many([(layout, recipe_from_u(cand))])[0]["score"]
        used += 1
        if s < best:
            best, u = s, cand
        trace.append(best)
        if k % len(strongest) == 0:
            step *= 0.6
    return {"best": best, "recipe": recipe_from_u(u), "trace": trace}


__all__ = ["PARAMS", "METRICS", "Evaluator", "probe", "knowledge_table", "s_default", "s_random", "s_coordinate",
           "s_guided", "s_transfer", "recipe_from_u", "u_from_recipe", "score_grad"]
