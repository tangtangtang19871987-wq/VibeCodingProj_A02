"""Lab programs as tasks (kc.task.TaskSpec). Each task states only what the program is: its parameters with ranges
and a one-line description of what each does in the code, its metrics, its objective and how to evaluate it.
Nothing here names a knowledge-base symbol or effect — the binding to knowledge is derived (kc.task).
"""
from __future__ import annotations

from functools import lru_cache

from ..kc.task import TaskSpec
from . import ilt
from . import patterns as P
from .sim import Optics, Simulator

FAST = dict(source_step=0.25)


@lru_cache(maxsize=32)
def _sim(**kw):
    return Simulator(Optics(**{**FAST, **kw}))


@lru_cache(maxsize=64)
def _target(name):
    return P.LAYOUTS[name]()


# ---------------------------------------------------------------- ILT recipe
_ILT_DOC = {
    "step": "gradient-descent step size of the mask optimiser",
    "momentum": "heavy-ball momentum coefficient of the mask optimiser",
    "iterations": "number of gradient iterations of the mask optimisation",
    "beta": "steepness of the sigmoid that maps mask parameters to transmission",
    "resist_a": "steepness of the sigmoid resist model used inside the optimisation",
    "tv": "weight of the total-variation regularisation term in the optimisation cost",
    "bin": "weight of the penalty that pushes mask pixels to 0 or 1",
    "pw": "weight of the defocus/dose corner images in the optimisation cost",
    "pw_defocus": "defocus distance (nm) of the corner images used in the optimisation cost",
}
_METRIC_DOC = {
    "epe_mean": "mean absolute edge placement error at nominal focus and dose (nm)",
    "epe_p95": "95th percentile of the absolute edge placement error (nm)",
    "pvb": "process variation band: mean spread of edge positions over focus and dose corners (nm)",
    "mrc": "number of mask rule violations of the binary mask",
    "complexity": "mask perimeter divided by target perimeter (mask complexity)",
}

_METRIC_UNIT = {"epe_mean": "nm", "epe_p95": "nm", "pvb": "nm", "mrc": "1", "complexity": "1"}


def _ilt_eval(layout, params):
    r = ilt.run(_sim(), _target(layout), params)
    return {k: float(r[k]) for k in _METRIC_DOC}


def ilt_task() -> TaskSpec:
    return TaskSpec(
        name="ilt_recipe", description="pixel-based inverse lithography (mask optimisation by gradient descent "
        "through an Abbe imaging model and a threshold resist); the recipe controls the optimiser and its cost terms",
        params={p: {"default": d, "low": lo, "high": hi, "doc": _ILT_DOC[p], "integer": p == "iterations",
                    "unit": "nm" if p == "pw_defocus" else "1"}
                for p, (d, lo, hi) in ilt.RECIPE.items()},
        metrics={m: {"doc": d, "unit": _METRIC_UNIT[m]} for m, d in _METRIC_DOC.items()},
        objective=ilt.score, evaluate=_ilt_eval, train=list(P.TRAIN),
        scope={"approximation": "litho-lab ArF 1.35NA annular"})


# ---------------------------------------------------------------- illumination / exposure settings (no OPC)
_OPT = {
    "na": (1.20, 0.90, 1.35, "numerical aperture of the projection lens"),
    "sigma_in": (0.60, 0.20, 0.80, "inner radius of the annular illumination in pupil units (partial coherence)"),
    "sigma_out": (0.90, 0.50, 0.98, "outer radius of the annular illumination in pupil units (partial coherence)"),
    "dose": (1.00, 0.85, 1.15, "exposure dose relative to nominal"),
}


def _opt_eval(layout, params):
    so = float(params["sigma_out"])
    si = min(float(params["sigma_in"]), so - 0.1)
    sim = _sim(na=round(float(params["na"]), 3), sigma_in=round(si, 3), sigma_out=round(so, 3))
    t = _target(layout)
    r = ilt.evaluate(sim, t, t.astype(float), dose=float(params["dose"]))
    return {k: float(r[k]) for k in ("epe_mean", "epe_p95", "pvb")}


def optics_task() -> TaskSpec:
    return TaskSpec(
        name="exposure_settings", description="choose projection-lens and illumination settings and the exposure dose "
        "for printing a layout without mask correction (Abbe imaging, annular source, threshold resist)",
        params={p: {"default": d, "low": lo, "high": hi, "doc": doc, "unit": "1"} for p, (d, lo, hi, doc) in _OPT.items()},
        metrics={m: {"doc": _METRIC_DOC[m], "unit": _METRIC_UNIT[m]} for m in ("epe_mean", "epe_p95", "pvb")},
        objective=ilt.score, evaluate=_opt_eval, train=list(P.TRAIN),
        scope={"approximation": "litho-lab ArF annular, no OPC"})


TASKS = {"ilt_recipe": ilt_task, "exposure_settings": optics_task}


# ---------------------------------------------------------------- display (Web UI): images and metrics of one run
def render(task: str, layout: str, params: dict) -> dict:
    """{target, mask, intensity (arrays), threshold, metrics, reference: {label, metrics}} for one evaluation."""
    import numpy as np
    t = _target(layout)
    spec = TASKS[task]()
    if task == "ilt_recipe":
        sim = _sim()
        res = ilt.optimise(sim, t, params)
        mask = res["mask"] > 0.5
        ev = ilt.evaluate(sim, t, res["mask"])
        ref, ref_label, extra = ilt.no_opc(sim, t), "no OPC (target as mask)", {"loss": [float(x) for x in res["loss"]]}
        I = sim.intensity(mask.astype(float))
    else:
        so = float(params["sigma_out"])
        sim = _sim(na=round(float(params["na"]), 3), sigma_in=round(min(float(params["sigma_in"]), so - 0.1), 3),
                   sigma_out=round(so, 3))
        mask = t.copy()
        ev = ilt.evaluate(sim, t, t.astype(float), dose=float(params["dose"]))
        ref, ref_label, extra = spec.evaluate(layout, spec.default()), "default settings", {}
        ref = {**ref, "score": spec.objective(ref)}
        I = sim.intensity(t.astype(float)) * float(params["dose"])
    metrics = {m: float(ev[m]) for m in spec.metrics}
    return {"target": t, "mask": np.asarray(mask), "intensity": I, "threshold": sim.optics.threshold,
            "metrics": {**metrics, "score": float(spec.objective(metrics))},
            "reference": {"label": ref_label, "metrics": {k: float(ref[k]) for k in list(spec.metrics) + ["score"]}},
            **extra}

__all__ = ["ilt_task", "optics_task", "TASKS", "render"]
