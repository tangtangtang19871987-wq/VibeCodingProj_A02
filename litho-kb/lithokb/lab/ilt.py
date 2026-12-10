"""Pixel-based inverse lithography (ILT) driven by a *recipe*, and its evaluation.

Mask parametrisation m = sigmoid(beta * theta); loss on the resist image Z = sigmoid(a (I - t)):

  L = (1 - pw) * mean((Z_nom - T)^2) + pw * mean_c mean((Z_c - T)^2)       process corners c: defocus +-z, dose +-3 %
      + tv * mean(|grad m|) + bin * mean(m (1 - m))

Gradient by the adjoint of the imaging model (sim.grad_mask), normalised gradient steps with momentum.

The recipe (what an OPC/ILT engineer tunes) — name: (default, low, high):
  step        normalised step size                      (1.0, 0.05, 8)
  momentum    heavy-ball momentum                       (0.0, 0.0, 0.95)
  iterations  number of iterations                      (40, 5, 200)
  beta        mask sigmoid steepness                    (4.0, 1, 12)
  resist_a    resist sigmoid steepness used in the loss (30, 5, 120)
  tv          total-variation weight (manufacturability) (0.0, 0, 0.5)
  bin         binarisation weight                       (0.0, 0, 1.0)
  pw          process-window weight                     (0.0, 0, 1.0)
  pw_defocus  defocus of the corners used in the loss, nm (40, 10, 80)

Evaluation uses the BINARISED mask (m > 0.5): EPE (mean |EPE|, 95th percentile), PV band over defocus +-40 nm x
dose +-3 %, mask-rule violations and complexity, combined into one score (lower is better).
"""
from __future__ import annotations

import time

import numpy as np

from . import metrics as MX
from .sim import Simulator

RECIPE = {"step": (1.0, 0.05, 8.0), "momentum": (0.0, 0.0, 0.95), "iterations": (40, 5, 200), "beta": (4.0, 1.0, 12.0),
          "resist_a": (30.0, 5.0, 120.0), "tv": (0.0, 0.0, 0.5), "bin": (0.0, 0.0, 1.0), "pw": (0.0, 0.0, 1.0),
          "pw_defocus": (40.0, 10.0, 80.0)}
DEFAULT = {k: v[0] for k, v in RECIPE.items()}
EVAL_DEFOCUS, EVAL_DOSE = 40.0, 0.03


def clip_recipe(r: dict) -> dict:
    out = dict(DEFAULT)
    for k, v in (r or {}).items():
        if k in RECIPE:
            lo, hi = RECIPE[k][1], RECIPE[k][2]
            out[k] = float(min(hi, max(lo, float(v))))
    out["iterations"] = int(round(out["iterations"]))
    return out


def _tv(m):
    dx = np.roll(m, -1, 1) - m
    dy = np.roll(m, -1, 0) - m
    s = np.sqrt(dx * dx + dy * dy + 1e-6)
    val = s.mean()
    gx, gy = dx / s, dy / s
    g = -(gx + gy) + np.roll(gx, 1, 1) + np.roll(gy, 1, 0)
    return val, g / m.size


def optimise(sim: Simulator, target: np.ndarray, recipe: dict) -> dict:
    r = clip_recipe(recipe)
    T = target.astype(float)
    theta = (2.0 * T - 1.0) * 1.0
    v = np.zeros_like(theta)
    t0, thr = time.time(), sim.optics.threshold
    corners = [(r["pw_defocus"], 1.0), (-r["pw_defocus"], 1.0), (0.0, 1.0 - EVAL_DOSE), (0.0, 1.0 + EVAL_DOSE)] \
        if r["pw"] > 0 else []
    hist = []
    for _ in range(r["iterations"]):
        m = 1.0 / (1.0 + np.exp(-r["beta"] * theta))
        gm = np.zeros_like(m)
        loss = 0.0
        planes = [(0.0, 1.0, 1.0 - r["pw"])] + [(z, dose, r["pw"] / len(corners)) for z, dose in corners]
        cache = {}
        for z, dose, wgt in planes:
            if wgt <= 0:
                continue
            if z not in cache:
                cache[z] = sim.intensity(m, z, 1.0, return_fields=True)
            I0, E = cache[z]
            I = I0 * dose
            Z = 1.0 / (1.0 + np.exp(-r["resist_a"] * (I - thr)))
            diff = Z - T
            loss += wgt * float((diff ** 2).mean())
            G = wgt * 2.0 * diff * r["resist_a"] * Z * (1.0 - Z) / diff.size
            gm += sim.grad_mask(G, E, z, dose)
        if r["tv"] > 0:
            val, g = _tv(m)
            loss += r["tv"] * val
            gm += r["tv"] * g
        if r["bin"] > 0:
            loss += r["bin"] * float((m * (1 - m)).mean())
            gm += r["bin"] * (1 - 2 * m) / m.size
        g = gm * r["beta"] * m * (1 - m)
        v = r["momentum"] * v - r["step"] * g / (np.abs(g).max() + 1e-12)
        theta = theta + v
        hist.append(loss)
    m = 1.0 / (1.0 + np.exp(-r["beta"] * theta))
    return {"mask": m, "recipe": r, "loss": hist, "seconds": time.time() - t0}


def score(m: dict) -> float:
    """The composite objective (lower is better): EPE at nominal, its tail, process-variation band, mask-rule
    violations and excess mask complexity."""
    return (m["epe_mean"] + 0.5 * m["epe_p95"] + 0.5 * m["pvb"] + 2.0 * m.get("mrc", 0.0) / 100.0
            + 2.0 * max(0.0, m.get("complexity", 1.0) - 1.5))


def evaluate(sim: Simulator, target: np.ndarray, mask_cont: np.ndarray, pts=None, dose: float = 1.0) -> dict:
    o = sim.optics
    mask = mask_cont > 0.5
    pts = MX.edge_points(target, o.px) if pts is None else pts
    I0 = sim.intensity(mask.astype(float), 0.0) * dose
    e0 = MX.epe(I0, pts, o.threshold, o.px)
    corner_epes = [e0]
    for z in (-EVAL_DEFOCUS, EVAL_DEFOCUS):
        Iz = sim.intensity(mask.astype(float), z) * dose
        for dd in (1.0 - EVAL_DOSE, 1.0 + EVAL_DOSE):
            corner_epes.append(MX.epe(Iz * dd, pts, o.threshold, o.px))
    ce = np.array(corner_epes)
    pvb = float((ce.max(0) - ce.min(0)).mean())
    mrc = MX.mrc_violations(mask)
    cx = MX.perimeter(mask, o.px) / max(1.0, MX.perimeter(target, o.px))
    em, e95 = float(np.abs(e0).mean()), float(np.percentile(np.abs(e0), 95))
    m = {"epe_mean": em, "epe_p95": e95, "pvb": pvb, "mrc": mrc, "complexity": cx}
    return {**m, "score": score(m), "points": len(pts)}


def run(sim: Simulator, target: np.ndarray, recipe: dict) -> dict:
    res = optimise(sim, target, recipe)
    ev = evaluate(sim, target, res["mask"])
    return {**ev, "seconds": res["seconds"], "recipe": res["recipe"], "final_loss": res["loss"][-1] if res["loss"] else None}


def no_opc(sim: Simulator, target: np.ndarray) -> dict:
    """The target itself as the mask (no correction): the reference every recipe should beat."""
    return evaluate(sim, target, target.astype(float))


__all__ = ["score", "RECIPE", "DEFAULT", "optimise", "evaluate", "run", "no_opc", "clip_recipe"]
